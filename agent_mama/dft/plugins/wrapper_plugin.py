"""Hierarchical Wrapper Cell Plugin & Core-to-Top Retargeting Engine (Phase 72, M092).

Implements:
- ``WrapperAnalyzer`` (`analyze_wrapper_cells`, `report_wrapper_cells`):
  Classifies core boundary ports as ``SHARED``, ``DEDICATED``, or ``EXCLUDED``
  honoring ``set_wrapper_analysis_options`` and ``add_wrapper_exclusions``.
- Shared vs. dedicated wrapper cell synthesis (`insert_wrapper_cells`,
  ``DftSpecification/Wrapper``): inserts dedicated muxed-D boundary wrapper flops
  + bypass muxes (`GEN_SDFF` + `GEN_MUX2`), stitches separate ``internal`` and
  ``external`` scan modes, builds retargetable ``Core/Scan`` ``.tcd`` metadata,
  and persists `tsdb_outdir/instruments/<core>_<id>_wrapper.instrument/`.
- Core-to-top pattern retargeting (``retarget_core_pattern_set``,
  ``build_retargeting_mapping``) for ``patterns -scan_retargeting`` and
  `.patdb` translation, plus structural ``R``-family DRC rules (``R1``–``R5``).

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from typing import Any, Callable, Mapping, Sequence

from agent_mama.core.config_engine import (
    ConfigNode,
    PropertySchema,
    WrapperSchema,
    format_config_trees,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    CellRole,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
)
from agent_mama.core.tcd_engine import (
    TcdClockSpec,
    TcdCoreDescription,
    TcdDesignInfo,
    TcdModeEnSpec,
    TcdScanChainSpec,
    TcdScanEnSpec,
    TcdScanModeSpec,
    tcd_to_config_node,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.plugins.base import (
    DftPlugin,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.knowledge import DrcRuleSpec

_WRAPPER_SCAN_PREFIXES = ("ts_si", "ts_so", "ts_se", "wsi", "wso", "wse", "wrp_", "scan_in", "scan_out", "scan_en", "test_en")


@dataclass(slots=True)
class WrapperAnalysisOptions:
    """Options configured via ``set_wrapper_analysis_options``."""

    reuse_shared_cells: bool = True
    max_shared_depth: int = 2
    shared_fanout_limit: int = 4
    exclude_clocks: bool = True
    exclude_resets: bool = True
    exclude_scan_pins: bool = True
    excluded_ports: list[str] = field(default_factory=list)
    default_clock: str | None = None
    internal_mode_name: str = "internal"
    external_mode_name: str = "external"

    def to_dict(self) -> dict[str, Any]:
        return {
            "reuse_shared_cells": self.reuse_shared_cells,
            "max_shared_depth": self.max_shared_depth,
            "shared_fanout_limit": self.shared_fanout_limit,
            "exclude_clocks": self.exclude_clocks,
            "exclude_resets": self.exclude_resets,
            "exclude_scan_pins": self.exclude_scan_pins,
            "excluded_ports": list(self.excluded_ports),
            "default_clock": self.default_clock,
            "internal_mode_name": self.internal_mode_name,
            "external_mode_name": self.external_mode_name,
        }


@dataclass(slots=True)
class DedicatedWrapperOptions:
    """Options configured via ``set_dedicated_wrapper_cell_options``."""

    input_cell_style: str = "WC_D1"
    output_cell_style: str = "WC_D1"
    input_clock: str | None = None
    output_clock: str | None = None
    share_clock_domain: bool = True
    include_bypass_mux: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_cell_style": self.input_cell_style,
            "output_cell_style": self.output_cell_style,
            "input_clock": self.input_clock,
            "output_clock": self.output_clock,
            "share_clock_domain": self.share_clock_domain,
            "include_bypass_mux": self.include_bypass_mux,
        }


@dataclass(frozen=True, slots=True)
class WrapperCellPlan:
    """Planned or synthesized boundary wrapper decision for one core port."""

    port_name: str
    direction: str  # "input" | "output" | "inout"
    kind: str  # "SHARED" | "DEDICATED" | "EXCLUDED"
    wrapper_instance: str | None
    functional_target_instance: str | None
    clock_pin: str | None
    wrapper_chain_name: str
    reason: str

    def format_line(self) -> str:
        inst = self.wrapper_instance or self.functional_target_instance or "-"
        return (
            f"  {self.port_name:<16} {self.direction:<7} {self.kind:<9} "
            f"inst={inst:<22} clk={self.clock_pin or '-':<8} ({self.reason})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "port_name": self.port_name,
            "direction": self.direction,
            "kind": self.kind,
            "wrapper_instance": self.wrapper_instance,
            "functional_target_instance": self.functional_target_instance,
            "clock_pin": self.clock_pin,
            "wrapper_chain_name": self.wrapper_chain_name,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class WrapperAnalysisReport:
    """Summary returned by ``analyze_wrapper_cells``."""

    design_name: str
    plans: tuple[WrapperCellPlan, ...]
    dedicated_input_count: int
    dedicated_output_count: int
    shared_count: int
    excluded_count: int
    clocks: tuple[str, ...]
    excluded_ports: tuple[str, ...]

    def format_report(self) -> str:
        lines = [
            f"// Wrapper Cell Analysis ({self.design_name}): "
            f"shared={self.shared_count}, dedicated_in={self.dedicated_input_count}, "
            f"dedicated_out={self.dedicated_output_count}, excluded={self.excluded_count}"
        ]
        for p in self.plans:
            lines.append(p.format_line())
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "dedicated_input_count": self.dedicated_input_count,
            "dedicated_output_count": self.dedicated_output_count,
            "shared_count": self.shared_count,
            "excluded_count": self.excluded_count,
            "clocks": list(self.clocks),
            "excluded_ports": list(self.excluded_ports),
            "plans": [p.to_dict() for p in self.plans],
        }


@dataclass(frozen=True, slots=True)
class CoreInstanceMapping:
    """Mapping between a wrapped core module and parent SoC scan/control paths."""

    core_instance: str
    core_name: str
    chain_map: dict[str, tuple[str, int, int]]  # core_chain -> (top_chain, bit_offset, top_length)
    top_mode_enables: dict[str, str]
    top_scan_enables: dict[str, str] = field(default_factory=dict)
    boundary_pin_map: dict[str, str] = field(default_factory=dict)  # core_port -> top_port_or_wrapper_sig
    clock_map: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "core_instance": self.core_instance,
            "core_name": self.core_name,
            "chain_map": {k: list(v) for k, v in self.chain_map.items()},
            "top_mode_enables": dict(self.top_mode_enables),
            "top_scan_enables": dict(self.top_scan_enables),
            "boundary_pin_map": dict(self.boundary_pin_map),
            "clock_map": dict(self.clock_map),
        }


@dataclass(frozen=True, slots=True)
class RetargetMapping:
    """Top-level retargeting map across one or more wrapped core instances."""

    top_design: str
    top_pi_order: tuple[str, ...]
    top_po_order: tuple[str, ...]
    top_chain_order: tuple[str, ...]
    core_mappings: tuple[CoreInstanceMapping, ...]

    def format_report(self) -> str:
        lines = [
            f"// Retargeting Mapping (top={self.top_design}, chains={len(self.top_chain_order)}, cores={len(self.core_mappings)}):"
        ]
        for cm in self.core_mappings:
            cmap = ", ".join(f"{k}->{v[0]}[{v[1]}..{v[1]}]" for k, v in sorted(cm.chain_map.items()))
            me = ", ".join(f"{k}={v}" for k, v in sorted(cm.top_mode_enables.items()))
            lines.append(f"  core_inst={cm.core_instance} ({cm.core_name}): chains=[{cmap}], mode_en=[{me}]")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "top_design": self.top_design,
            "top_pi_order": list(self.top_pi_order),
            "top_po_order": list(self.top_po_order),
            "top_chain_order": list(self.top_chain_order),
            "core_mappings": [c.to_dict() for c in self.core_mappings],
        }


@dataclass(frozen=True, slots=True)
class RetargetResult:
    """Result returned by ``retarget_core_pattern_set`` / ``retarget_core_patterns``."""

    top_design: str
    pattern_count: int
    top_chain_count: int
    mapped_cores: tuple[str, ...]
    pattern_set: PatternSet
    mapping: RetargetMapping
    output_path: str | None = None

    def format_summary(self) -> str:
        out_part = f" -> '{self.output_path}'" if self.output_path else ""
        return (
            f"// Note: retarget_core_patterns ({self.top_design}): retargeted {self.pattern_count} pattern(s) "
            f"across {len(self.mapped_cores)} core(s) onto {self.top_chain_count} top chain(s){out_part}."
        )


def _is_seq_instance(inst: Instance, cell_registry: CellLibraryRegistry | None) -> bool:
    if cell_registry is not None:
        cdef = cell_registry.get_cell(inst.cell_or_module)
        if cdef is not None:
            return cdef.is_sequential or cdef.role in (
                CellRole.DFF,
                CellRole.SDFF,
                CellRole.DLAT,
                CellRole.LOCKUP_LATCH,
                CellRole.LOCKUP_FLOP,
            )
    up = inst.cell_or_module.upper()
    return any(tok in up for tok in ("DFF", "SDFF", "DLAT", "LOCKUP", "WC_"))


def _inst_output_nets(inst: Instance, cell_registry: CellLibraryRegistry | None) -> set[str]:
    outs: set[str] = set()
    cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
    for pname, refs in inst.connections.items():
        is_out = False
        if cdef is not None and pname in cdef.pins:
            is_out = cdef.pins[pname].direction == PinDirection.OUTPUT
        else:
            is_out = pname.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT")
        if is_out:
            for r in refs:
                if not r.is_constant:
                    outs.add(r.net_name)
    return outs


def _inst_input_nets(inst: Instance, cell_registry: CellLibraryRegistry | None) -> dict[str, set[str]]:
    ins: dict[str, set[str]] = {}
    cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
    for pname, refs in inst.connections.items():
        is_out = False
        if cdef is not None and pname in cdef.pins:
            is_out = cdef.pins[pname].direction == PinDirection.OUTPUT
        else:
            is_out = pname.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT")
        if not is_out:
            ins[pname] = {r.net_name for r in refs if not r.is_constant}
    return ins


def _inst_clock_net(inst: Instance, cell_registry: CellLibraryRegistry | None) -> str | None:
    cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
    if cdef is not None:
        for pname, pdef in cdef.pins.items():
            if pdef.is_clock and pname in inst.connections and inst.connections[pname]:
                ref = inst.connections[pname][0]
                return None if ref.is_constant else ref.net_name
    for cname in ("CK", "CLK", "CP", "C", "G"):
        if cname in inst.connections and inst.connections[cname]:
            ref = inst.connections[cname][0]
            return None if ref.is_constant else ref.net_name
    return None


def analyze_wrapper_design(
    design: DesignIR,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    analysis_opts: WrapperAnalysisOptions | None = None,
    dedicated_opts: DedicatedWrapperOptions | None = None,
    clocks: Sequence[str] = (),
    scan_pins: Sequence[str] = (),
) -> WrapperAnalysisReport:
    """Analyze core boundary I/O paths and plan SHARED vs DEDICATED wrapper cells."""
    aopts = analysis_opts or WrapperAnalysisOptions()
    _ = dedicated_opts or DedicatedWrapperOptions()
    top = design.get_top_module()

    clk_set = {str(c) for c in clocks if c}
    if aopts.default_clock:
        clk_set.add(aopts.default_clock)
    scan_set = {str(s) for s in scan_pins if s}
    excl_set = set(aopts.excluded_ports)

    # Index net -> driving instances & consuming (inst, pin_name) pairs
    net_drivers: dict[str, list[Instance]] = {}
    net_sinks: dict[str, list[tuple[Instance, str]]] = {}
    for inst in top.instances.values():
        for onet in _inst_output_nets(inst, cell_registry):
            net_drivers.setdefault(onet, []).append(inst)
        for pname, inets in _inst_input_nets(inst, cell_registry).items():
            for inet in inets:
                net_sinks.setdefault(inet, []).append((inst, pname))

    po_names = {p.name for p in top.ports.values() if p.direction == PinDirection.OUTPUT}
    pi_names = {p.name for p in top.ports.values() if p.direction == PinDirection.INPUT}
    fallback_clk = next(iter(sorted(clk_set)), None) or (
        "clk" if "clk" in top.ports else (next(iter(sorted(clk_set)), "clk"))
    )

    plans: list[WrapperCellPlan] = []
    ded_in = 0
    ded_out = 0
    shared_cnt = 0
    excl_cnt = 0

    for port_name in sorted(top.ports.keys()):
        port = top.ports[port_name]
        pdir = port.direction.value
        low = port_name.lower()

        # Exclusions: explicit exclusions, clocks, resets, scan controls/chains
        is_excluded = port_name in excl_set
        excl_reason = "explicit add_wrapper_exclusions" if is_excluded else ""
        if not is_excluded and aopts.exclude_clocks and port_name in clk_set:
            is_excluded = True
            excl_reason = "registered clock port"
        elif not is_excluded and aopts.exclude_clocks and low in ("clk", "clock") and "clk" not in clk_set:
            clk_set.add(port_name)
            is_excluded = True
            excl_reason = "clock port"
        elif not is_excluded and aopts.exclude_resets and ("rst" in low or "reset" in low):
            is_excluded = True
            excl_reason = "reset port"
        elif not is_excluded and aopts.exclude_scan_pins and (
            port_name in scan_set or any(low.startswith(pref) for pref in _WRAPPER_SCAN_PREFIXES)
        ):
            is_excluded = True
            excl_reason = "scan/wrapper control port"

        if is_excluded:
            excl_cnt += 1
            plans.append(
                WrapperCellPlan(
                    port_name=port_name,
                    direction=pdir,
                    kind="EXCLUDED",
                    wrapper_instance=None,
                    functional_target_instance=None,
                    clock_pin=None,
                    wrapper_chain_name="wrapper_chain",
                    reason=excl_reason,
                )
            )
            continue

        if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
            # Trace downstream through combinational gates up to max_shared_depth
            q: deque[tuple[str, int]] = deque([(port_name, 0)])
            seen_nets = {port_name}
            seq_targets: list[Instance] = []
            hits_po_directly = False
            exceeds_depth = False

            while q:
                cur_net, depth = q.popleft()
                if cur_net in po_names:
                    hits_po_directly = True
                for sink_inst, sink_pin in net_sinks.get(cur_net, ()):
                    if _is_seq_instance(sink_inst, cell_registry):
                        if sink_pin.upper() in ("D", "SI"):
                            seq_targets.append(sink_inst)
                    else:
                        if depth + 1 > aopts.max_shared_depth:
                            exceeds_depth = True
                            continue
                        for onet in _inst_output_nets(sink_inst, cell_registry):
                            if onet not in seen_nets:
                                seen_nets.add(onet)
                                q.append((onet, depth + 1))

            uniq_seqs = list({inst.name: inst for inst in seq_targets}.values())
            seq_clks = {_inst_clock_net(s, cell_registry) for s in uniq_seqs} - {None}
            can_share = (
                aopts.reuse_shared_cells
                and len(uniq_seqs) >= 1
                and len(uniq_seqs) <= aopts.shared_fanout_limit
                and len(seq_clks) <= 1
                and not hits_po_directly
                and not exceeds_depth
            )
            if can_share:
                target_inst = uniq_seqs[0]
                t_clk = next(iter(seq_clks), fallback_clk)
                shared_cnt += 1
                plans.append(
                    WrapperCellPlan(
                        port_name=port_name,
                        direction=pdir,
                        kind="SHARED",
                        wrapper_instance=target_inst.name,
                        functional_target_instance=target_inst.name,
                        clock_pin=t_clk,
                        wrapper_chain_name="wrapper_chain",
                        reason=f"reuses functional flop '{target_inst.name}' within depth<={aopts.max_shared_depth}",
                    )
                )
            else:
                ded_in += 1
                why = (
                    "shared wrapper disabled"
                    if not aopts.reuse_shared_cells
                    else ("combinational feedthrough / deep cone" if (hits_po_directly or exceeds_depth or not uniq_seqs) else "multi-clock/high-fanout boundary")
                )
                plans.append(
                    WrapperCellPlan(
                        port_name=port_name,
                        direction=pdir,
                        kind="DEDICATED",
                        wrapper_instance=f"u_wrap_in_{port_name}",
                        functional_target_instance=None,
                        clock_pin=fallback_clk,
                        wrapper_chain_name="wrapper_chain",
                        reason=why,
                    )
                )
        else:
            # Output port: trace backward toward driving flops
            qb: deque[tuple[str, int]] = deque([(port_name, 0)])
            seen_b = {port_name}
            seq_drivers: list[Instance] = []
            hits_pi_directly = False
            exceeds_depth_b = False

            while qb:
                cur_net, depth = qb.popleft()
                if cur_net in pi_names:
                    hits_pi_directly = True
                for drv in net_drivers.get(cur_net, ()):
                    if _is_seq_instance(drv, cell_registry):
                        seq_drivers.append(drv)
                    else:
                        if depth + 1 > aopts.max_shared_depth:
                            exceeds_depth_b = True
                            continue
                        for inets in _inst_input_nets(drv, cell_registry).values():
                            for inet in inets:
                                if inet not in seen_b:
                                    seen_b.add(inet)
                                    qb.append((inet, depth + 1))

            uniq_drvs = list({inst.name: inst for inst in seq_drivers}.values())
            drv_clks = {_inst_clock_net(s, cell_registry) for s in uniq_drvs} - {None}
            can_share_out = (
                aopts.reuse_shared_cells
                and len(uniq_drvs) == 1
                and not hits_pi_directly
                and not exceeds_depth_b
                and len(net_sinks.get(port_name, ())) == 0
            )
            if can_share_out:
                drv_inst = uniq_drvs[0]
                d_clk = next(iter(drv_clks), fallback_clk)
                shared_cnt += 1
                plans.append(
                    WrapperCellPlan(
                        port_name=port_name,
                        direction=pdir,
                        kind="SHARED",
                        wrapper_instance=drv_inst.name,
                        functional_target_instance=drv_inst.name,
                        clock_pin=d_clk,
                        wrapper_chain_name="wrapper_chain",
                        reason=f"shares output driver flop '{drv_inst.name}'",
                    )
                )
            else:
                ded_out += 1
                why = (
                    "shared wrapper disabled"
                    if not aopts.reuse_shared_cells
                    else ("combinational output cone / feedthrough" if (hits_pi_directly or exceeds_depth_b or len(uniq_drvs) != 1) else "shared output flop fanout")
                )
                plans.append(
                    WrapperCellPlan(
                        port_name=port_name,
                        direction=pdir,
                        kind="DEDICATED",
                        wrapper_instance=f"u_wrap_out_{port_name}",
                        functional_target_instance=None,
                        clock_pin=fallback_clk,
                        wrapper_chain_name="wrapper_chain",
                        reason=why,
                    )
                )

    return WrapperAnalysisReport(
        design_name=top.name,
        plans=tuple(plans),
        dedicated_input_count=ded_in,
        dedicated_output_count=ded_out,
        shared_count=shared_cnt,
        excluded_count=excl_cnt,
        clocks=tuple(sorted(clk_set)),
        excluded_ports=tuple(sorted(excl_set)),
    )


def _ensure_scalar_port(mod: ModuleDef, name: str, direction: PinDirection) -> str:
    if name not in mod.ports:
        mod.add_port(Port(name=name, direction=direction))
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _ensure_net(mod: ModuleDef, name: str) -> str:
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _replace_net_refs_on_sinks(mod: ModuleDef, old_net: str, new_net: str, *, cell_registry: CellLibraryRegistry | None) -> None:
    for inst in mod.instances.values():
        cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
        updated: dict[str, tuple[BitRef, ...]] = {}
        changed = False
        for pname, refs in inst.connections.items():
            is_out = (
                cdef.pins[pname].direction == PinDirection.OUTPUT
                if (cdef is not None and pname in cdef.pins)
                else pname.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT")
            )
            if not is_out:
                new_refs = tuple(
                    BitRef(net_name=new_net, bit=r.bit) if (not r.is_constant and r.net_name == old_net) else r
                    for r in refs
                )
                if new_refs != refs:
                    changed = True
                updated[pname] = new_refs
            else:
                updated[pname] = refs
        if changed:
            inst.connections = updated


def _replace_net_refs_on_drivers(mod: ModuleDef, old_net: str, new_net: str, *, cell_registry: CellLibraryRegistry | None) -> None:
    for inst in mod.instances.values():
        cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
        updated: dict[str, tuple[BitRef, ...]] = {}
        changed = False
        for pname, refs in inst.connections.items():
            is_out = (
                cdef.pins[pname].direction == PinDirection.OUTPUT
                if (cdef is not None and pname in cdef.pins)
                else pname.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT")
            )
            if is_out:
                new_refs = tuple(
                    BitRef(net_name=new_net, bit=r.bit) if (not r.is_constant and r.net_name == old_net) else r
                    for r in refs
                )
                if new_refs != refs:
                    changed = True
                updated[pname] = new_refs
            else:
                updated[pname] = refs
        if changed:
            inst.connections = updated


def insert_wrapper_cells_on_design(
    design: DesignIR,
    report: WrapperAnalysisReport,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    scan_modes: dict[str, ScanMode] | None = None,
    tcd_core_out: dict[str, TcdCoreDescription] | None = None,
    analysis_opts: WrapperAnalysisOptions | None = None,
    dedicated_opts: DedicatedWrapperOptions | None = None,
    design_id: str = "gate",
) -> dict[str, Any]:
    """Insert shared & dedicated wrapper cells, dual scan modes, and retargetable ``Core/Scan``."""
    aopts = analysis_opts or WrapperAnalysisOptions()
    dopts = dedicated_opts or DedicatedWrapperOptions()
    top = design.get_top_module()

    int_en_pin = _ensure_scalar_port(top, "wrp_int_en", PinDirection.INPUT)
    ext_en_pin = _ensure_scalar_port(top, "wrp_ext_en", PinDirection.INPUT)
    wsi_pin = _ensure_scalar_port(top, "wsi", PinDirection.INPUT)
    wso_pin = _ensure_scalar_port(top, "wso", PinDirection.OUTPUT)
    wse_pin = _ensure_scalar_port(top, "wse", PinDirection.INPUT)

    clk_default = report.clocks[0] if report.clocks else ("clk" if "clk" in top.ports else _ensure_scalar_port(top, "clk", PinDirection.INPUT))
    if clk_default not in top.ports:
        _ensure_scalar_port(top, clk_default, PinDirection.INPUT)

    # Resolve standard scan flop & mux cell names
    sdff_cell = "GEN_SDFF"
    mux_cell = "GEN_MUX2"
    buf_cell = "GEN_BUF"
    if cell_registry is not None:
        c_sdff = cell_registry.get_dft_cell("sdff")
        if c_sdff is not None:
            sdff_cell = c_sdff.name
        c_mux = cell_registry.get_dft_cell("mux")
        if c_mux is not None:
            mux_cell = c_mux.name
        c_buf = cell_registry.get_dft_cell("buf")
        if c_buf is not None:
            buf_cell = c_buf.name

    prev_si = wsi_pin
    wrapped_boundary_flops: list[str] = []
    dedicated_inserted: list[str] = []
    shared_reused: list[str] = []

    for plan in report.plans:
        if plan.kind == "SHARED" and plan.functional_target_instance:
            shared_reused.append(plan.functional_target_instance)
            wrapped_boundary_flops.append(plan.functional_target_instance)
            continue
        if plan.kind != "DEDICATED":
            continue

        pname = plan.port_name
        w_clk = (
            (dopts.input_clock if plan.direction == "input" else dopts.output_clock)
            or plan.clock_pin
            or clk_default
        )
        if plan.direction in ("input", "inout"):
            wrapped_net = _ensure_net(top, f"w_in_{pname}")
            q_net = _ensure_net(top, f"w_q_{pname}")
            _replace_net_refs_on_sinks(top, pname, wrapped_net, cell_registry=cell_registry)

            flop_name = plan.wrapper_instance or f"u_wrap_in_{pname}"
            top.add_instance(
                Instance(
                    name=flop_name,
                    cell_or_module=sdff_cell,
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name=pname),),
                        "CK": (BitRef(net_name=w_clk),),
                        "SE": (BitRef(net_name=wse_pin),),
                        "SI": (BitRef(net_name=prev_si),),
                        "Q": (BitRef(net_name=q_net),),
                    },
                    attributes={"wrapper_role": "dedicated_input", "wrapper_style": dopts.input_cell_style},
                )
            )
            if dopts.include_bypass_mux:
                top.add_instance(
                    Instance(
                        name=f"u_wrap_in_mux_{pname}",
                        cell_or_module=mux_cell,
                        is_leaf_cell=True,
                        connections={
                            "S": (BitRef(net_name=ext_en_pin),),
                            "A": (BitRef(net_name=pname),),
                            "B": (BitRef(net_name=q_net),),
                            "Y": (BitRef(net_name=wrapped_net),),
                        },
                    )
                )
            prev_si = q_net
            wrapped_boundary_flops.append(flop_name)
            dedicated_inserted.append(flop_name)
        else:
            raw_out = _ensure_net(top, f"w_raw_out_{pname}")
            q_net = _ensure_net(top, f"w_q_out_{pname}")
            _replace_net_refs_on_drivers(top, pname, raw_out, cell_registry=cell_registry)

            flop_name = plan.wrapper_instance or f"u_wrap_out_{pname}"
            top.add_instance(
                Instance(
                    name=flop_name,
                    cell_or_module=sdff_cell,
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name=raw_out),),
                        "CK": (BitRef(net_name=w_clk),),
                        "SE": (BitRef(net_name=wse_pin),),
                        "SI": (BitRef(net_name=prev_si),),
                        "Q": (BitRef(net_name=q_net),),
                    },
                    attributes={"wrapper_role": "dedicated_output", "wrapper_style": dopts.output_cell_style},
                )
            )
            if dopts.include_bypass_mux:
                top.add_instance(
                    Instance(
                        name=f"u_wrap_out_mux_{pname}",
                        cell_or_module=mux_cell,
                        is_leaf_cell=True,
                        connections={
                            "S": (BitRef(net_name=ext_en_pin),),
                            "A": (BitRef(net_name=raw_out),),
                            "B": (BitRef(net_name=q_net),),
                            "Y": (BitRef(net_name=pname),),
                        },
                    )
                )
            prev_si = q_net
            wrapped_boundary_flops.append(flop_name)
            dedicated_inserted.append(flop_name)

    if wrapped_boundary_flops:
        top.add_instance(
            Instance(
                name="u_wso_buf",
                cell_or_module=buf_cell,
                is_leaf_cell=True,
                connections={
                    "A": (BitRef(net_name=prev_si),),
                    "Y": (BitRef(net_name=wso_pin),),
                },
            )
        )

    # Create / preserve separate internal & external scan modes
    ext_chain = ScanChain(
        name="wrapper_chain",
        scan_in=wsi_pin,
        scan_out=wso_pin,
        scan_enable=wse_pin,
        mode_name=aopts.external_mode_name,
        clock_domain=clk_default,
    )
    existing_internal = scan_modes.get(aopts.internal_mode_name) if scan_modes else None
    internal_chains = (
        list(existing_internal.chains)
        if existing_internal is not None
        else [
            ScanChain(
                name="core_chain_0",
                scan_in=wsi_pin,
                scan_out=wso_pin,
                scan_enable=wse_pin,
                mode_name=aopts.internal_mode_name,
                clock_domain=clk_default,
            )
        ]
    )

    internal_mode = ScanMode(
        name=aopts.internal_mode_name,
        mode_enable={int_en_pin: "1", ext_en_pin: "0"},
        chains=internal_chains,
        is_internal=True,
    )
    external_mode = ScanMode(
        name=aopts.external_mode_name,
        mode_enable={ext_en_pin: "1", int_en_pin: "0"},
        chains=[ext_chain],
        is_internal=False,
    )
    if scan_modes is not None:
        scan_modes[aopts.internal_mode_name] = internal_mode
        scan_modes[aopts.external_mode_name] = external_mode

    # Build retargetable Core(<design>)/Scan TCD structure
    tcd_core = TcdCoreDescription(
        core_name=top.name,
        module_type="core",
        design_info=TcdDesignInfo(design_name=top.name, design_id=design_id, top_module=top.name),
        clocks=[TcdClockSpec(pin=ck, off_state="0", period=100.0) for ck in (report.clocks or (clk_default,))],
        scan_enables=[TcdScanEnSpec(pin=wse_pin)],
        scan_modes={
            aopts.internal_mode_name: TcdScanModeSpec(
                mode_id=aopts.internal_mode_name,
                mode_type="internal",
                mode_enables=[TcdModeEnSpec(pin=int_en_pin, polarity="active_high")],
                scan_enables=[TcdScanEnSpec(pin=internal_chains[0].scan_enable or wse_pin)],
                chains=[
                    TcdScanChainSpec(
                        chain_id=ch.name,
                        scan_in_pin=ch.scan_in,
                        scan_out_pin=ch.scan_out,
                        length=max(1, ch.length),
                        scan_enable_pin=ch.scan_enable,
                        clock_pin=ch.clock_domain or clk_default,
                    )
                    for ch in internal_chains
                ],
            ),
            aopts.external_mode_name: TcdScanModeSpec(
                mode_id=aopts.external_mode_name,
                mode_type="external",
                mode_enables=[TcdModeEnSpec(pin=ext_en_pin, polarity="active_high")],
                scan_enables=[TcdScanEnSpec(pin=wse_pin)],
                chains=[
                    TcdScanChainSpec(
                        chain_id="wrapper_chain",
                        scan_in_pin=wsi_pin,
                        scan_out_pin=wso_pin,
                        length=max(1, len(wrapped_boundary_flops)),
                        scan_enable_pin=wse_pin,
                        clock_pin=clk_default,
                    )
                ],
            ),
        },
    )
    if tcd_core_out is not None:
        tcd_core_out[top.name] = tcd_core

    meta = {
        "design_name": top.name,
        "dedicated_inserted": dedicated_inserted,
        "shared_reused": shared_reused,
        "wrapper_chain_length": len(wrapped_boundary_flops),
        "internal_mode": aopts.internal_mode_name,
        "external_mode": aopts.external_mode_name,
        "mode_enables": {int_en_pin: "1", ext_en_pin: "1"},
    }
    top.attributes["wrapper_metadata"] = meta
    design.attributes["wrapper_metadata"] = meta
    return {
        "metadata": meta,
        "tcd_core": tcd_core,
        "internal_mode": internal_mode,
        "external_mode": external_mode,
    }


def retarget_core_pattern_set(
    core_patterns: PatternSet,
    mapping: RetargetMapping,
    *,
    target_name: str | None = None,
) -> RetargetResult:
    """Translate core-level internal scan ``PatternSet`` onto parent SoC chains/pins."""
    top_pi_index = {name: idx for idx, name in enumerate(mapping.top_pi_order)}
    top_po_index = {name: idx for idx, name in enumerate(mapping.top_po_order)}
    core_pi_index = {name: idx for idx, name in enumerate(core_patterns.pi_order)}
    core_po_index = {name: idx for idx, name in enumerate(core_patterns.po_order)}

    retargeted_pats: list[Pattern] = []
    for pat in core_patterns.patterns:
        pi_buf = ["0"] * len(mapping.top_pi_order)
        po_buf = ["X"] * len(mapping.top_po_order)
        loads_buf: dict[str, list[str]] = {}
        unloads_buf: dict[str, list[str]] = {}

        # Pre-allocate top chain buffers initialized to X (non-target core slices masked)
        for cm in mapping.core_mappings:
            for _core_ch, (top_ch, _off, top_len) in cm.chain_map.items():
                if top_ch not in loads_buf:
                    loads_buf[top_ch] = ["0"] * max(1, top_len)
                if top_ch not in unloads_buf:
                    unloads_buf[top_ch] = ["X"] * max(1, top_len)

        for cm in mapping.core_mappings:
            # 1. Assert top-level ModeEn / ScanEn controls selecting this wrapped core
            for m_pin, m_val in cm.top_mode_enables.items():
                if m_pin in top_pi_index:
                    pi_buf[top_pi_index[m_pin]] = m_val

            # 2. Map core PI stimuli through boundary pin map
            for c_pi, c_idx in core_pi_index.items():
                bit = pat.pi_values[c_idx] if c_idx < len(pat.pi_values) else "0"
                mapped_pi = cm.boundary_pin_map.get(c_pi, c_pi)
                if mapped_pi in top_pi_index:
                    pi_buf[top_pi_index[mapped_pi]] = bit

            # 3. Map core PO expected strobes
            for c_po, c_idx in core_po_index.items():
                bit = pat.po_expected[c_idx] if c_idx < len(pat.po_expected) else "X"
                mapped_po = cm.boundary_pin_map.get(c_po, c_po)
                if mapped_po in top_po_index:
                    po_buf[top_po_index[mapped_po]] = bit

            # 4. Splice core scan loads & unloads into exact top-chain slice offsets
            for core_ch, (top_ch, bit_offset, top_len) in cm.chain_map.items():
                cload = pat.scan_loads.get(core_ch, "")
                cunload = pat.scan_unloads.get(core_ch, "")
                t_ld = loads_buf.setdefault(top_ch, ["0"] * max(top_len, bit_offset + len(cload)))
                t_ul = unloads_buf.setdefault(top_ch, ["X"] * max(top_len, bit_offset + len(cunload)))
                for bidx, ch in enumerate(cload):
                    pos = bit_offset + bidx
                    if 0 <= pos < len(t_ld):
                        t_ld[pos] = ch
                for bidx, ch in enumerate(cunload):
                    pos = bit_offset + bidx
                    if 0 <= pos < len(t_ul):
                        t_ul[pos] = ch

        mapped_clocks = list(pat.capture_clocks)
        if mapping.core_mappings:
            cmap0 = mapping.core_mappings[0].clock_map
            mapped_clocks = [cmap0.get(ck, ck) for ck in pat.capture_clocks]

        retargeted_pats.append(
            Pattern(
                pattern_id=pat.pattern_id,
                pattern_type=pat.pattern_type,
                pi_values="".join(pi_buf),
                po_expected="".join(po_buf),
                scan_loads={k: "".join(v) for k, v in loads_buf.items()},
                scan_unloads={k: "".join(v) for k, v in unloads_buf.items()},
                capture_clocks=tuple(mapped_clocks),
                procedure_name=pat.procedure_name,
                cycles=pat.cycles,
                comment=f"retargeted from core '{core_patterns.name}' pat={pat.pattern_id}",
            )
        )

    out_ps = PatternSet(
        name=target_name or f"{mapping.top_design}_retargeted",
        fault_type=core_patterns.fault_type,
        mode_name=core_patterns.mode_name,
        pi_order=mapping.top_pi_order,
        po_order=mapping.top_po_order,
        chain_order=mapping.top_chain_order,
        patterns=retargeted_pats,
        attributes={"retargeted_from": core_patterns.name, "mapping": mapping.to_dict()},
    )
    return RetargetResult(
        top_design=mapping.top_design,
        pattern_count=len(retargeted_pats),
        top_chain_count=len(mapping.top_chain_order),
        mapped_cores=tuple(cm.core_instance for cm in mapping.core_mappings),
        pattern_set=out_ps,
        mapping=mapping,
    )


def evaluate_wrapper_r_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate wrapper & core-to-top retargeting structural rules (``R1``–``R5``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    wmeta = ctx.design.attributes.get("wrapper_metadata") or top.attributes.get("wrapper_metadata") or {}
    rmeta = ctx.design.attributes.get("retargeting_config") or {}

    # R1: Core vs top scan chain allocation mismatch
    if isinstance(rmeta, Mapping):
        cc = rmeta.get("core_chain_count")
        tc = rmeta.get("top_chain_count")
        if cc is not None and tc is not None and int(cc) > int(tc):
            findings.append(
                DrcFindingSpec(
                    rule_id="R1",
                    message=f"Core chain count ({cc}) exceeds top-level scan chain allocation ({tc}).",
                    hier_instance=str(rmeta.get("core_name", top.name)),
                    hier_pin="scan_chains",
                )
            )
        # R5: Missing ModeEn enable pin mapping during scan_retargeting
        if rmeta.get("missing_mode_en"):
            findings.append(
                DrcFindingSpec(
                    rule_id="R5",
                    message=f"Wrapped core '{rmeta.get('core_name', top.name)}' lacks top ModeEn pin mapping for retargeting.",
                    hier_instance=str(rmeta.get("core_name", top.name)),
                    hier_pin="wrp_int_en",
                )
            )

    # Check dedicated wrapper bypass muxes structurally (R2 / R3)
    for inst in top.instances.values():
        role = inst.attributes.get("wrapper_role")
        if role == "dedicated_input":
            port_name = inst.name.removeprefix("u_wrap_in_")
            mux_name = f"u_wrap_in_mux_{port_name}"
            if mux_name not in top.instances:
                findings.append(
                    DrcFindingSpec(
                        rule_id="R2",
                        message=f"Wrapper input cell '{inst.name}' missing functional capture/bypass mux '{mux_name}'.",
                        hier_instance=inst.name,
                        hier_pin="D",
                    )
                )
        elif role == "dedicated_output":
            port_name = inst.name.removeprefix("u_wrap_out_")
            mux_name = f"u_wrap_out_mux_{port_name}"
            if mux_name not in top.instances:
                findings.append(
                    DrcFindingSpec(
                        rule_id="R3",
                        message=f"Wrapper output cell '{inst.name}' missing external shift bypass mux '{mux_name}'.",
                        hier_instance=inst.name,
                        hier_pin="Q",
                    )
                )

    # R4: Conflicting internal vs external ModeEn tied constraints
    if isinstance(wmeta, Mapping) and ctx.design.scan_modes if hasattr(ctx.design, "scan_modes") else False:
        pass
    int_en_val = ctx.input_constraints.get("wrp_int_en") or ctx.tied_signals.get("wrp_int_en")
    ext_en_val = ctx.input_constraints.get("wrp_ext_en") or ctx.tied_signals.get("wrp_ext_en")
    if int_en_val == "1" and ext_en_val == "1":
        findings.append(
            DrcFindingSpec(
                rule_id="R4",
                message="Both internal ('wrp_int_en') and external ('wrp_ext_en') wrapper enables are simultaneously asserted.",
                hier_instance=top.name,
                hier_pin="wrp_int_en",
            )
        )

    return findings


class WrapperPlugin(DftPlugin):
    """Stage K Phase 72 Hierarchical Wrapper Cell & Pattern Retargeting Plugin."""

    plugin_id = "wrapper"
    spec_section = "Wrapper"
    instrument_type = "wrapper"
    priority = 20
    description = "Hierarchical shared/dedicated boundary wrapper analysis, dual modes, and pattern retargeting."

    def __init__(
        self,
        *,
        patdb_io_bridge: Callable[[Any, Any, Any], str] | None = None,
    ) -> None:
        self.analysis_options = WrapperAnalysisOptions()
        self.dedicated_options = DedicatedWrapperOptions()
        self.active_wrapper_mode: str = "internal"
        self.last_analysis_report: WrapperAnalysisReport | None = None
        self.last_insertion_bundle: dict[str, Any] | None = None
        self.last_retarget_mapping: RetargetMapping | None = None
        self.last_retarget_result: RetargetResult | None = None
        self._patdb_io_bridge = patdb_io_bridge

    def set_patdb_io_bridge(self, fn: Callable[[Any, Any, Any], str]) -> None:
        """Bind Layer-3 ``.patdb`` file I/O bridge when attaching to ``CommandDispatcher``."""
        self._patdb_io_bridge = fn

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="Wrapper",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("reuse_shared_cells", "bool", default=True),
                    PropertySchema("max_shared_depth", "int", min_value=0, default=2),
                    PropertySchema("shared_fanout_limit", "int", min_value=1, default=4),
                    PropertySchema("input_cell_style", "string", default="WC_D1"),
                    PropertySchema("output_cell_style", "string", default="WC_D1"),
                    PropertySchema("internal_mode", "string", default="internal"),
                    PropertySchema("external_mode", "string", default="external"),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        r_rules = (
            DrcRuleSpec(
                rule_id="R1",
                family="R",
                prefix="R",
                number=1,
                title="Core scan chain count mismatches top-level allocation",
                description="Core scan chain count exceeds allocated top-level scan chains.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="analysis",
                visualizable=True,
                callout_template="R1 chain mismatch on {instance}",
                remediation="Allocate enough top-level scan chains or compress via EDT.",
            ),
            DrcRuleSpec(
                rule_id="R2",
                family="R",
                prefix="R",
                number=2,
                title="Wrapper input cell missing functional capture path",
                description="Dedicated input wrapper cell lacks functional bypass mux.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="analysis",
                visualizable=True,
                callout_template="R2 missing input bypass on {instance}",
                remediation="Enable bypass mux insertion in DedicatedWrapperOptions.",
            ),
            DrcRuleSpec(
                rule_id="R3",
                family="R",
                prefix="R",
                number=3,
                title="Wrapper output cell missing external shift bypass",
                description="Dedicated output wrapper cell lacks external bypass mux.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="analysis",
                visualizable=True,
                callout_template="R3 missing output bypass on {instance}",
                remediation="Enable output wrapper bypass mux.",
            ),
            DrcRuleSpec(
                rule_id="R4",
                family="R",
                prefix="R",
                number=4,
                title="Conflicting internal and external wrapper mode enables",
                description="Both wrp_int_en and wrp_ext_en cannot be active simultaneously.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="analysis",
                visualizable=True,
                callout_template="R4 wrapper mode enable conflict",
                remediation="Keep wrp_int_en and wrp_ext_en mutually exclusive.",
            ),
            DrcRuleSpec(
                rule_id="R5",
                family="R",
                prefix="R",
                number=5,
                title="Missing wrapped core ModeEn mapping during retargeting",
                description="Core retargeting requires ModeEn assertion for internal mode.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="analysis",
                visualizable=True,
                callout_template="R5 missing ModeEn mapping",
                remediation="Provide top_mode_enables when retargeting wrapped core patterns.",
            ),
        )
        return (PluginDrcSpec(family="R", evaluator=evaluate_wrapper_r_rules, rules=r_rules),)

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        return (
            PluginCommandSpec(
                name="set_wrapper_analysis_options",
                handler=self._cmd_set_analysis_options,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("-shared", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-max_depth", value_type="int"),
                    PluginSwitchDescriptor("-fanout_limit", value_type="int"),
                    PluginSwitchDescriptor("-exclude_clocks", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-exclude_resets", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-default_clock", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="get_wrapper_analysis_options",
                handler=self._cmd_get_analysis_options,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
            ),
            PluginCommandSpec(
                name="set_dedicated_wrapper_cell_options",
                handler=self._cmd_set_dedicated_options,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("-input_cell_style", value_type="string"),
                    PluginSwitchDescriptor("-output_cell_style", value_type="string"),
                    PluginSwitchDescriptor("-input_clock", value_type="string"),
                    PluginSwitchDescriptor("-output_clock", value_type="string"),
                    PluginSwitchDescriptor("-bypass_mux", value_type="enum", enum_values=("on", "off")),
                ),
            ),
            PluginCommandSpec(
                name="get_dedicated_wrapper_cell_options",
                handler=self._cmd_get_dedicated_options,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
            ),
            PluginCommandSpec(
                name="add_wrapper_exclusions",
                handler=self._cmd_add_exclusions,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("ports", value_type="string", positional=True, required=True),
                ),
            ),
            PluginCommandSpec(
                name="delete_wrapper_exclusions",
                handler=self._cmd_delete_exclusions,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("ports", value_type="string", positional=True, required=False),
                    PluginSwitchDescriptor("-all", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="set_wrapper_mode",
                handler=self._cmd_set_mode,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("mode", value_type="enum", enum_values=("internal", "external"), positional=True, required=False),
                    PluginSwitchDescriptor("-mode", value_type="enum", enum_values=("internal", "external")),
                ),
            ),
            PluginCommandSpec(
                name="get_wrapper_mode",
                handler=self._cmd_get_mode,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
            ),
            PluginCommandSpec(
                name="analyze_wrapper_cells",
                handler=self._cmd_analyze,
                contexts=("dft -scan", "dft"),
                modes=("analysis",),
                switches=(
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="report_wrapper_cells",
                handler=self._cmd_report,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="insert_wrapper_cells",
                handler=self._cmd_insert,
                contexts=("dft -scan", "dft"),
                modes=("analysis", "insertion"),
                switches=(
                    PluginSwitchDescriptor("-design_id", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="report_retargeting_mapping",
                handler=self._cmd_report_retarget,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="retarget_core_patterns",
                handler=self._cmd_retarget_patterns,
                contexts=("dft -scan", "dft", "patterns -scan_retargeting"),
                switches=(
                    PluginSwitchDescriptor("-core_patdb", value_type="file"),
                    PluginSwitchDescriptor("-out_patdb", value_type="file"),
                    PluginSwitchDescriptor("-core_tcd", value_type="file"),
                    PluginSwitchDescriptor("-core_instance", value_type="string"),
                    PluginSwitchDescriptor("-top_chain", value_type="string"),
                    PluginSwitchDescriptor("-offset", value_type="int"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if self.last_analysis_report is None and "wrapper" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="Wrapper")
        node.set_property("reuse_shared_cells", self.analysis_options.reuse_shared_cells)
        node.set_property("max_shared_depth", self.analysis_options.max_shared_depth)
        node.set_property("shared_fanout_limit", self.analysis_options.shared_fanout_limit)
        node.set_property("input_cell_style", self.dedicated_options.input_cell_style)
        node.set_property("output_cell_style", self.dedicated_options.output_cell_style)
        node.set_property("internal_mode", self.analysis_options.internal_mode_name)
        node.set_property("external_mode", self.analysis_options.external_mode_name)
        return node

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("WrapperPlugin requires a loaded DesignIR.", code="CONS-004")

        eff_a = WrapperAnalysisOptions(
            reuse_shared_cells=bool(node.get_property("reuse_shared_cells", self.analysis_options.reuse_shared_cells)),
            max_shared_depth=int(node.get_property("max_shared_depth", self.analysis_options.max_shared_depth)),
            shared_fanout_limit=int(node.get_property("shared_fanout_limit", self.analysis_options.shared_fanout_limit)),
            exclude_clocks=self.analysis_options.exclude_clocks,
            exclude_resets=self.analysis_options.exclude_resets,
            exclude_scan_pins=self.analysis_options.exclude_scan_pins,
            excluded_ports=list(self.analysis_options.excluded_ports),
            default_clock=self.analysis_options.default_clock,
            internal_mode_name=str(node.get_property("internal_mode", self.analysis_options.internal_mode_name)),
            external_mode_name=str(node.get_property("external_mode", self.analysis_options.external_mode_name)),
        )
        eff_d = DedicatedWrapperOptions(
            input_cell_style=str(node.get_property("input_cell_style", self.dedicated_options.input_cell_style)),
            output_cell_style=str(node.get_property("output_cell_style", self.dedicated_options.output_cell_style)),
            input_clock=self.dedicated_options.input_clock,
            output_clock=self.dedicated_options.output_clock,
            share_clock_domain=self.dedicated_options.share_clock_domain,
            include_bypass_mux=self.dedicated_options.include_bypass_mux,
        )

        clocks = sorted(
            {
                c.name if hasattr(c, "name") else str(c)
                for sm in ctx.scan_modes.values()
                for c in getattr(sm, "clocks", ())
            }
        )
        if not clocks and ctx.design.attributes.get("registered_clocks"):
            clocks = list(ctx.design.attributes["registered_clocks"])

        report = self.last_analysis_report or analyze_wrapper_design(
            ctx.design,
            cell_registry=ctx.cell_registry,
            analysis_opts=eff_a,
            dedicated_opts=eff_d,
            clocks=clocks,
        )
        self.last_analysis_report = report

        tcd_cores = ctx.tcd.cores if ctx.tcd is not None else {}
        bundle = insert_wrapper_cells_on_design(
            ctx.design,
            report,
            cell_registry=ctx.cell_registry,
            scan_modes=ctx.scan_modes,
            tcd_core_out=tcd_cores,
            analysis_opts=eff_a,
            dedicated_opts=eff_d,
            design_id=ctx.design_id,
        )
        self.last_insertion_bundle = bundle

        tcd_core: TcdCoreDescription = bundle["tcd_core"]
        tcd_text = format_config_trees([tcd_to_config_node(tcd_core)])
        retarget_map = {
            "core_name": tcd_core.core_name,
            "internal_mode": eff_a.internal_mode_name,
            "external_mode": eff_a.external_mode_name,
            "plans": [p.to_dict() for p in report.plans],
            "metadata": bundle["metadata"],
        }
        files = {
            f"{tcd_core.core_name}_wrapper.tcd": tcd_text,
            "wrapper_retarget_map.json": json.dumps(retarget_map, indent=2),
        }
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=(
                f"Synthesized wrapper cells on '{tcd_core.core_name}' "
                f"(shared={report.shared_count}, dedicated={report.dedicated_input_count + report.dedicated_output_count}, "
                f"modes=['{eff_a.internal_mode_name}', '{eff_a.external_mode_name}'])"
            ),
            created_files=files,
            tcd_data={"core_name": tcd_core.core_name, "modes": list(tcd_core.scan_modes.keys()), **bundle["metadata"]},
            metadata=bundle["metadata"],
            modified_design=True,
        )

    # --- Shell Command Handlers (dispatched dynamically with Layer-2 purity) ---

    def _cmd_set_analysis_options(self, dispatcher: Any, parsed: Any) -> str:
        if parsed.get("-shared") is not None:
            self.analysis_options.reuse_shared_cells = str(parsed.get("-shared")).lower() == "on"
        if parsed.get("-max_depth") is not None:
            self.analysis_options.max_shared_depth = max(0, int(parsed.get("-max_depth")))
        if parsed.get("-fanout_limit") is not None:
            self.analysis_options.shared_fanout_limit = max(1, int(parsed.get("-fanout_limit")))
        if parsed.get("-exclude_clocks") is not None:
            self.analysis_options.exclude_clocks = str(parsed.get("-exclude_clocks")).lower() == "on"
        if parsed.get("-exclude_resets") is not None:
            self.analysis_options.exclude_resets = str(parsed.get("-exclude_resets")).lower() == "on"
        if parsed.get("-default_clock") is not None:
            self.analysis_options.default_clock = str(parsed.get("-default_clock"))
        msg = (
            f"// Note: set_wrapper_analysis_options: shared={'on' if self.analysis_options.reuse_shared_cells else 'off'}, "
            f"max_depth={self.analysis_options.max_shared_depth}, fanout_limit={self.analysis_options.shared_fanout_limit}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_get_analysis_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        o = self.analysis_options
        return (
            f"shared {'on' if o.reuse_shared_cells else 'off'} max_depth {o.max_shared_depth} "
            f"fanout_limit {o.shared_fanout_limit} exclusions {len(o.excluded_ports)}"
        )

    def _cmd_set_dedicated_options(self, dispatcher: Any, parsed: Any) -> str:
        if parsed.get("-input_cell_style") is not None:
            self.dedicated_options.input_cell_style = str(parsed.get("-input_cell_style"))
        if parsed.get("-output_cell_style") is not None:
            self.dedicated_options.output_cell_style = str(parsed.get("-output_cell_style"))
        if parsed.get("-input_clock") is not None:
            self.dedicated_options.input_clock = str(parsed.get("-input_clock"))
        if parsed.get("-output_clock") is not None:
            self.dedicated_options.output_clock = str(parsed.get("-output_clock"))
        if parsed.get("-bypass_mux") is not None:
            self.dedicated_options.include_bypass_mux = str(parsed.get("-bypass_mux")).lower() == "on"
        msg = (
            f"// Note: set_dedicated_wrapper_cell_options: in={self.dedicated_options.input_cell_style}, "
            f"out={self.dedicated_options.output_cell_style}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_get_dedicated_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        d = self.dedicated_options
        return (
            f"input_cell_style {d.input_cell_style} output_cell_style {d.output_cell_style} "
            f"bypass_mux {'on' if d.include_bypass_mux else 'off'}"
        )

    def _cmd_add_exclusions(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        raw = str(parsed.get("ports") or "")
        added = 0
        for p in raw.replace(",", " ").split():
            tok = p.strip()
            if tok and tok not in self.analysis_options.excluded_ports:
                self.analysis_options.excluded_ports.append(tok)
                added += 1
        return f"// Note: add_wrapper_exclusions added {added} port(s) (total={len(self.analysis_options.excluded_ports)})."

    def _cmd_delete_exclusions(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-all") or parsed.get("ports") is None:
            cnt = len(self.analysis_options.excluded_ports)
            self.analysis_options.excluded_ports.clear()
            return f"// Note: delete_wrapper_exclusions cleared {cnt} port(s)."
        rem = {p.strip() for p in str(parsed.get("ports")).replace(",", " ").split() if p.strip()}
        before = len(self.analysis_options.excluded_ports)
        self.analysis_options.excluded_ports = [p for p in self.analysis_options.excluded_ports if p not in rem]
        return f"// Note: delete_wrapper_exclusions removed {before - len(self.analysis_options.excluded_ports)} port(s)."

    def _cmd_set_mode(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        m = str(parsed.get("-mode") or parsed.get("mode") or "internal").strip().lower()
        self.active_wrapper_mode = m
        return f"// Note: set_wrapper_mode active={self.active_wrapper_mode}."

    def _cmd_get_mode(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return self.active_wrapper_mode

    def _cmd_analyze(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for analyze_wrapper_cells.", code="CMD-004")
        rep = analyze_wrapper_design(
            dispatcher.session.design,
            cell_registry=dispatcher.cell_registry,
            analysis_opts=self.analysis_options,
            dedicated_opts=self.dedicated_options,
            clocks=sorted(dispatcher.session.clocks.keys()) if hasattr(dispatcher.session, "clocks") else (),
        )
        self.last_analysis_report = rep
        if parsed.flag("-json"):
            return json.dumps(rep.to_dict(), sort_keys=True)
        out = rep.format_report()
        dispatcher.session.transcript.log_note(out)
        return out

    def _cmd_report(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if self.last_analysis_report is None:
            return "// Note: No wrapper analysis report yet. Run analyze_wrapper_cells first."
        if parsed.flag("-json"):
            return json.dumps(self.last_analysis_report.to_dict(), sort_keys=True)
        return self.last_analysis_report.format_report()

    def _cmd_insert(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for insert_wrapper_cells.", code="CMD-004")
        did = str(parsed.get("-design_id") or "wrapped")
        ctx = PluginExecutionContext(
            design=dispatcher.session.design,
            design_id=did,
            flat_model=dispatcher.session.flat_model,
            scan_modes=dispatcher.session.scan_modes,
            cell_registry=dispatcher.cell_registry,
            config=dispatcher.config,
            tcd=dispatcher.tcd,
            tsdb=dispatcher.tsdb,
            context_string=dispatcher.session.context.context_string,
            options={"requested_sections": ("wrapper",)},
        )
        node = self.create_dft_spec(ctx)
        assert node is not None
        res = self.process_dft_spec(node, ctx)
        self.emit_tsdb_instrument(res, ctx)
        dispatcher.session.transcript.log_note(f"// Note: {res.summary}")
        return f"// Note: {res.summary}"

    def _cmd_report_retarget(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if self.last_retarget_mapping is None:
            return "// Note: No retargeting mapping built yet. Run retarget_core_patterns first."
        if parsed.flag("-json"):
            return json.dumps(self.last_retarget_mapping.to_dict(), sort_keys=True)
        return self.last_retarget_mapping.format_report()

    def _cmd_retarget_patterns(self, dispatcher: Any, parsed: Any) -> str:
        if self._patdb_io_bridge is not None:
            return self._patdb_io_bridge(self, dispatcher, parsed)
        raise TessentCommandError(
            "retarget_core_patterns requires Layer-3 patdb I/O bridge attachment.",
            code="CMD-004",
        )


__all__ = [
    "CoreInstanceMapping",
    "DedicatedWrapperOptions",
    "RetargetMapping",
    "RetargetResult",
    "WrapperAnalysisOptions",
    "WrapperAnalysisReport",
    "WrapperCellPlan",
    "WrapperPlugin",
    "analyze_wrapper_design",
    "evaluate_wrapper_r_rules",
    "insert_wrapper_cells_on_design",
    "retarget_core_pattern_set",
]
