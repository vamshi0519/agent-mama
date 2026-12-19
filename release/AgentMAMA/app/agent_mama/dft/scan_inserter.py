"""Stage G Scan Mode, Chain Family & Constraint Planner (Phase 46, M058).

Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_scan``, ``drc_rules_trace``).
Must not import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    BitRef,
    CellDef,
    CellRole,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ScanChain,
    ScanElement,
    ScanMode,
)
from agent_mama.core.procfile_engine import format_procfile, generate_procfile_from_design
from agent_mama.core.scandef_param import ScanDefManager
from agent_mama.core.tcd_engine import TcdManager
from agent_mama.core.verilog_writer import WriteDesignOptions, decompile_design
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.drc_rules_scan import ScanElementClassifier, ScannabilityReport
from agent_mama.dft.drc_rules_trace import (
    ScanChainTracer,
    ScanSegmentSpec,
    _eval_4val_comb,
    _resolve_gate_id,
    _strip_bus,
    _trace_through_buffers,
)
from agent_mama.dft.testability_fixer import (
    _ensure_signal_in_module,
    _ensure_top_input_port,
    _lookup_instance_in_design,
    _resolve_mux_cell,
)
from agent_mama.errors import TessentCommandError


MAX_SCAN_MODES: int = 64
VALID_CLOCK_EDGE_POLICIES: frozenset[str] = frozenset({"mixed", "posedge", "negedge"})
VALID_LOCKUP_CELL_TYPES: frozenset[str] = frozenset({"latch", "flop"})
VALID_PIPELINE_EDGES: frozenset[str] = frozenset({"posedge", "negedge"})


# =============================================================================
# Phase 46 Configuration & Planning Models
# =============================================================================


@dataclass(slots=True)
class ScanInsertionOptions:
    """Global scan chain planning & stitching constraints (``set_scan_insertion_options``)."""

    chain_count: int | None = None
    chain_length: int | None = None
    single_clock_domain_chains: bool = False
    single_clock_edge_chains: bool = False
    single_power_domain_chains: bool = False
    single_cluster_chains: bool = False
    single_class_chains: bool = False
    single_attribute_set_chains: bool = False
    order_falling_before_rising: bool = True
    preserve_segments: bool = True
    clock_edge_policy: str = "mixed"  # mixed | posedge | negedge

    def __post_init__(self) -> None:
        if self.chain_count is not None and self.chain_count < 1:
            raise TessentCommandError(
                f"Invalid -chain_count '{self.chain_count}'; must be >= 1.",
                code="CMD-005",
            )
        if self.chain_length is not None and self.chain_length < 1:
            raise TessentCommandError(
                f"Invalid -chain_length '{self.chain_length}'; must be >= 1.",
                code="CMD-005",
            )
        pol = self.clock_edge_policy.strip().lower()
        if pol not in VALID_CLOCK_EDGE_POLICIES:
            raise TessentCommandError(
                f"Invalid -clock_edge_policy '{self.clock_edge_policy}'; allowed: {sorted(VALID_CLOCK_EDGE_POLICIES)}.",
                code="CMD-005",
            )
        self.clock_edge_policy = pol

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanChainFamilySpec:
    """Named scan chain family with independent count/length/pin/splitting rules."""

    name: str
    chain_count: int | None = None
    chain_length: int | None = None
    si_template: str | None = None
    so_template: str | None = None
    scan_enable: str | None = None
    filter_pattern: str | None = None
    single_clock_domain_chains: bool | None = None
    single_clock_edge_chains: bool | None = None
    single_power_domain_chains: bool | None = None
    single_cluster_chains: bool | None = None
    single_class_chains: bool | None = None
    single_attribute_set_chains: bool | None = None

    def __post_init__(self) -> None:
        if self.chain_count is not None and self.chain_count < 1:
            raise TessentCommandError(
                f"Invalid chain_count '{self.chain_count}' for family '{self.name}'.",
                code="CMD-005",
            )
        if self.chain_length is not None and self.chain_length < 1:
            raise TessentCommandError(
                f"Invalid chain_length '{self.chain_length}' for family '{self.name}'.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanEnableSpec:
    """Global scan-enable configuration (``set_scan_enable``)."""

    signal_name: str = "ts_se"
    active_polarity: str = "1"  # "1" | "0"

    def __post_init__(self) -> None:
        pol = str(self.active_polarity).strip()
        if pol not in ("0", "1"):
            raise TessentCommandError(
                f"Invalid scan_enable polarity '{self.active_polarity}'; expected 0 or 1.",
                code="CMD-005",
            )
        self.active_polarity = pol

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanSignalTemplates:
    """Naming templates for synthesized scan ports/nets (``set_scan_signals``)."""

    scan_in_prefix: str = "ts_si"
    scan_out_prefix: str = "ts_so"
    lockup_prefix: str = "ts_lockup"
    clock_prefix: str = "ts_clk"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ScanPinMapping:
    """Explicit top-level SI/SO pin assignment for a scan chain (``set_scan_pins``)."""

    chain_key: str
    scan_in: str | None = None
    scan_out: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LockupOptions:
    """Lockup cell insertion rules across domain/edge crossings (``set_lockup_options``)."""

    insert_lockups: bool = True
    lockup_cell_type: str = "latch"  # latch | flop
    clock_domain_lockup: bool = True
    edge_lockup: bool = True

    def __post_init__(self) -> None:
        ct = self.lockup_cell_type.strip().lower()
        if ct not in VALID_LOCKUP_CELL_TYPES:
            raise TessentCommandError(
                f"Invalid lockup cell type '{self.lockup_cell_type}'; allowed: {sorted(VALID_LOCKUP_CELL_TYPES)}.",
                code="CMD-005",
            )
        self.lockup_cell_type = ct

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SiPipeliningOptions:
    """SI/SO pipeline stage configuration (``set_si_pipelining``)."""

    si_stages: int = 0
    so_stages: int = 0
    pipeline_type: str = "posedge"  # posedge | negedge

    def __post_init__(self) -> None:
        if self.si_stages < 0 or self.so_stages < 0:
            raise TessentCommandError("SI/SO pipeline stages must be >= 0.", code="CMD-005")
        pt = self.pipeline_type.strip().lower()
        if pt not in VALID_PIPELINE_EDGES:
            raise TessentCommandError(
                f"Invalid pipeline_type '{self.pipeline_type}'; allowed: {sorted(VALID_PIPELINE_EDGES)}.",
                code="CMD-005",
            )
        self.pipeline_type = pt

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MultibitScanOptions:
    """Multi-bit flop tray stitching options (``set_multibit_scan_options``)."""

    enabled: bool = True
    internal_stitch: bool = True
    split_multibit: bool = False
    max_tray_bits: int = 8

    def __post_init__(self) -> None:
        if self.max_tray_bits < 1:
            raise TessentCommandError("Invalid -max_tray_bits; must be >= 1.", code="CMD-005")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class VirtualChainElement:
    """Ordered member inside a planned virtual scan chain."""

    gate_id: int
    hier_instance: str
    cell_name: str
    clock_domain: str
    clock_edge: str
    power_domain: str | None = None
    cluster: str | None = None
    scan_class: str | None = None
    attribute_set: str | None = None
    segment_name: str | None = None
    lockup_after: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class VirtualChainSpec:
    """Planned virtual scan chain ready for preview or Phase 47 stitching."""

    name: str
    mode_name: str
    family_name: str
    scan_in: str
    scan_out: str
    scan_enable: str
    elements: list[VirtualChainElement] = field(default_factory=list)
    clock_domains: tuple[str, ...] = ()
    clock_edges: tuple[str, ...] = ()
    power_domains: tuple[str, ...] = ()
    predicted_lockups: int = 0
    split_key: str = ""
    is_preserved: bool = False

    @property
    def length(self) -> int:
        return len(self.elements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode_name": self.mode_name,
            "family_name": self.family_name,
            "scan_in": self.scan_in,
            "scan_out": self.scan_out,
            "scan_enable": self.scan_enable,
            "length": self.length,
            "clock_domains": list(self.clock_domains),
            "clock_edges": list(self.clock_edges),
            "power_domains": list(self.power_domains),
            "predicted_lockups": self.predicted_lockups,
            "split_key": self.split_key,
            "is_preserved": self.is_preserved,
            "elements": [e.to_dict() for e in self.elements],
        }


@dataclass(slots=True)
class VirtualScanModePlan:
    """Per-mode planned chains."""

    mode_name: str
    is_internal: bool = True
    chains: list[VirtualChainSpec] = field(default_factory=list)


@dataclass(slots=True)
class ScanPlanReport:
    """Complete virtual chain allocation report produced by ``analyze_scan_chains``."""

    design_name: str
    total_scannable: int = 0
    total_non_scannable: int = 0
    total_segments: int = 0
    mode_plans: dict[str, VirtualScanModePlan] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def all_chains(self) -> list[VirtualChainSpec]:
        out: list[VirtualChainSpec] = []
        for mp in self.mode_plans.values():
            out.extend(mp.chains)
        return out

    def format_chains_report(self, target_chain: str | None = None, *, verbose: bool = False) -> str:
        chains = self.all_chains
        if target_chain:
            chains = [c for c in chains if c.name == target_chain]
        if not chains:
            return "// No planned scan chains available."
        lines = [
            f"// Planned Scan Chains ({len(chains)} chain(s) across {len(self.mode_plans)} mode(s), "
            f"scannable={self.total_scannable}, non_scannable={self.total_non_scannable}):"
        ]
        for ch in chains:
            clks = ",".join(ch.clock_domains) or "<none>"
            edges = ",".join(ch.clock_edges) or "<none>"
            pwrs = ",".join(ch.power_domains)
            pwr_part = f" pwr={pwrs}" if pwrs else ""
            status = "PRESERVED" if ch.is_preserved else "PLANNED"
            lines.append(
                f"  Chain {ch.name} (mode={ch.mode_name}, family={ch.family_name}): "
                f"len={ch.length} SI={ch.scan_in} SO={ch.scan_out} SE={ch.scan_enable} "
                f"clks={clks} edges={edges}{pwr_part} lockups={ch.predicted_lockups} status={status}"
            )
            if verbose:
                seq = " -> ".join(
                    f"{e.hier_instance}({e.clock_domain}/{e.clock_edge})" + (" [LOCKUP]" if e.lockup_after else "")
                    for e in ch.elements
                )
                lines.append(f"    order: {ch.scan_in} -> {seq} -> {ch.scan_out}")
        return "\n".join(lines)

    def format_scan_volume_report(self, *, pattern_count: int = 100) -> str:
        chains = self.all_chains
        if not chains:
            return "// Scan Volume: 0 planned/traced scan cells."
        max_len = max(c.length for c in chains)
        total_flops = sum(c.length for c in chains)
        total_lockups = sum(c.predicted_lockups for c in chains)
        total_shift_cycles = max_len * max(1, pattern_count)
        return (
            f"// Scan Volume Estimate:\n"
            f"  chains={len(chains)} total_scan_cells={total_flops} non_scan={self.total_non_scannable}\n"
            f"  max_chain_length={max_len} min_chain_length={min(c.length for c in chains)} "
            f"predicted_lockups={total_lockups}\n"
            f"  est_shift_cycles_per_pattern={max_len} est_total_cycles({pattern_count}_pats)={total_shift_cycles}"
        )


# =============================================================================
# Allocation Units & Planning Engine (Non-Mutating)
# =============================================================================


@dataclass(slots=True)
class _AllocUnit:
    elements: list[VirtualChainElement]
    split_key: tuple[str | None, ...]
    clock_domain: str
    clock_edge: str
    sort_name: str
    is_segment: bool = False

    @property
    def length(self) -> int:
        return len(self.elements)


class ScanChainPlanner:
    """Computes non-mutating virtual scan chain partitions across modes and families."""

    def __init__(
        self,
        *,
        options: ScanInsertionOptions | None = None,
        scan_enable: ScanEnableSpec | None = None,
        signal_templates: ScanSignalTemplates | None = None,
        lockup_options: LockupOptions | None = None,
        si_pipelining: SiPipeliningOptions | None = None,
        multibit_options: MultibitScanOptions | None = None,
    ) -> None:
        self.options = options or ScanInsertionOptions()
        self.scan_enable = scan_enable or ScanEnableSpec()
        self.signal_templates = signal_templates or ScanSignalTemplates()
        self.lockup_options = lockup_options or LockupOptions()
        self.si_pipelining = si_pipelining or SiPipeliningOptions()
        self.multibit_options = multibit_options or MultibitScanOptions()
        self.families: dict[str, ScanChainFamilySpec] = {}
        self.scan_pins: dict[str, ScanPinMapping] = {}

    def register_mode(
        self,
        scan_modes: dict[str, ScanMode],
        mode_name: str,
        *,
        enable_pin: str | None = None,
        enable_polarity: str = "1",
        is_internal: bool = True,
        chain_families: Sequence[str] = (),
        edt_instance: str | None = None,
    ) -> ScanMode:
        """Register or update a :class:`ScanMode`, enforcing the 64-mode capacity limit."""
        if mode_name not in scan_modes and len(scan_modes) >= MAX_SCAN_MODES:
            raise TessentCommandError(
                f"Cannot create scan mode '{mode_name}': maximum of {MAX_SCAN_MODES} scan modes exceeded.",
                code="CMD-018",
            )
        enable_map = {enable_pin: str(enable_polarity)} if enable_pin else {}
        fams = tuple(dict.fromkeys(str(f) for f in chain_families)) if chain_families else ("default",)
        existing = scan_modes.get(mode_name)
        mode = ScanMode(
            name=mode_name,
            mode_enable=enable_map,
            chains=list(existing.chains) if existing else [],
            chain_families=fams,
            is_internal=is_internal,
            edt_instance=edt_instance,
        )
        scan_modes[mode_name] = mode
        return mode

    def plan(
        self,
        ctx: DrcContext,
        *,
        segments: Mapping[str, ScanSegmentSpec] | None = None,
        scannability: ScannabilityReport | None = None,
    ) -> ScanPlanReport:
        """Allocate virtual balanced scan chains without mutating ``ctx.design``."""
        fm = ctx.flat_model
        design = ctx.design
        design_name = fm.design_name if fm else (design.top_module if design else "<none>")
        cls_rep = scannability or ScanElementClassifier().classify(ctx)
        report = ScanPlanReport(
            design_name=design_name,
            total_scannable=len(cls_rep.scannable_elements),
            total_non_scannable=len(cls_rep.non_scannable_elements),
        )
        if fm is None or design is None:
            return report

        # Discover pre-existing traced scan chains (incremental insertion support)
        preserved_by_mode, covered_gids, covered_insts = _discover_preexisting_chains(
            ctx, cls_rep=cls_rep, seg_map=dict(segments or {})
        )

        candidates = [
            el
            for el in cls_rep.scannable_elements
            if not el.is_non_scannable
            and el.scan_role != "lockup"
            and el.gate_id not in covered_gids
            and el.hier_instance not in covered_insts
        ]
        if not self.multibit_options.enabled:
            mb_insts = {el.hier_instance for el in cls_rep.multibit_cells}
            candidates = [el for el in candidates if el.hier_instance not in mb_insts]
        inst_attrs = _collect_extended_instance_attrs(design)
        seg_map = dict(segments or {})
        report.total_segments = len(seg_map)

        # Resolve target scan modes (default single "internal" mode if none defined yet)
        if ctx.scan_modes:
            target_modes = dict(ctx.scan_modes)
        else:
            target_modes = {"internal": ScanMode(name="internal", chain_families=tuple(self.families.keys()) or ("default",))}

        for mode_name, mode in target_modes.items():
            mode_plan = VirtualScanModePlan(mode_name=mode_name, is_internal=mode.is_internal)
            pre_specs = preserved_by_mode.get(mode_name, [])
            mode_plan.chains.extend(pre_specs)
            used_names = {c.name for c in pre_specs}
            fam_names = list(mode.chain_families) if mode.chain_families else (list(self.families.keys()) or ["default"])

            # Filter elements per family if custom families declare filter_pattern
            assigned_to_custom: set[int] = set()
            family_slices: list[tuple[str, ScanChainFamilySpec | None, list[ScanElement]]] = []
            for fn in fam_names:
                fam_spec = self.families.get(fn)
                if fam_spec is not None and fam_spec.filter_pattern:
                    matched = [
                        el for el in candidates if fam_spec.filter_pattern in el.hier_instance
                    ]
                    assigned_to_custom.update(el.gate_id for el in matched)
                    family_slices.append((fn, fam_spec, matched))
                elif fn == "default":
                    family_slices.append((fn, fam_spec, []))
                else:
                    family_slices.append((fn, fam_spec, list(candidates)))

            # Remaining un-assigned candidates fall into 'default' (or all if single default family)
            rem = [el for el in candidates if el.gate_id not in assigned_to_custom]
            for idx_s, (fn, fspec, slice_els) in enumerate(family_slices):
                if fn == "default" and not slice_els:
                    family_slices[idx_s] = (fn, fspec, rem)

            chain_global_idx = len(pre_specs)
            for fn, fspec, slice_els in family_slices:
                if not slice_els:
                    continue
                eff_opts = _merge_family_options(self.options, fspec)
                units = _build_alloc_units(
                    slice_els,
                    inst_attrs=inst_attrs,
                    segments=seg_map if eff_opts.preserve_segments else {},
                    opts=eff_opts,
                )
                planned_chains, chain_global_idx = _partition_and_order_units(
                    units=units,
                    opts=eff_opts,
                    lockup_opts=self.lockup_options,
                    mode_name=mode_name,
                    family_name=fn,
                    family_spec=fspec,
                    se_spec=self.scan_enable,
                    templates=self.signal_templates,
                    pin_map=self.scan_pins,
                    start_idx=chain_global_idx,
                    reserved_names=used_names,
                )
                for pc in planned_chains:
                    used_names.add(pc.name)
                mode_plan.chains.extend(planned_chains)

            report.mode_plans[mode_name] = mode_plan

        return report


# =============================================================================
# Internal Helpers
# =============================================================================


def _discover_preexisting_chains(
    ctx: DrcContext,
    *,
    cls_rep: ScannabilityReport,
    seg_map: Mapping[str, ScanSegmentSpec],
) -> tuple[dict[str, list[VirtualChainSpec]], set[int], set[str]]:
    """Trace pre-existing ``add_scan_chains`` in ``ctx`` to preserve them during incremental insertion."""
    preserved_by_mode: dict[str, list[VirtualChainSpec]] = {}
    covered_gids: set[int] = set()
    covered_insts: set[str] = set()
    design = ctx.design
    if design is None or ctx.flat_model is None:
        return preserved_by_mode, covered_gids, covered_insts

    sc_attr = design.attributes.get("scan_chains")
    has_explicit_chains = any(m.chains for m in ctx.scan_modes.values()) or (
        isinstance(sc_attr, Mapping) and len(sc_attr) > 0
    )
    if not has_explicit_chains:
        return preserved_by_mode, covered_gids, covered_insts

    # Map gate_id -> ScanElement for domain/edge/cell lookup
    el_by_gid = {el.gate_id: el for el in cls_rep.scannable_elements}
    # Determine which scan mode owns each registered chain name
    chain_mode_map: dict[str, str] = {}
    for mname, mode in ctx.scan_modes.items():
        for sc in mode.chains:
            chain_mode_map[sc.name] = mname
    if isinstance(sc_attr, Mapping):
        for cname, meta in sc_attr.items():
            if cname not in chain_mode_map and isinstance(meta, Mapping) and meta.get("mode_name"):
                chain_mode_map[cname] = str(meta["mode_name"])

    trace_res = ScanChainTracer().trace(ctx)

    for cname, rep in sorted(trace_res.chain_reports.items()):
        if not rep.trace_complete or not rep.traced_gate_ids:
            continue
        mname = chain_mode_map.get(cname, next(iter(ctx.scan_modes), "internal"))
        els: list[VirtualChainElement] = []
        for gid in rep.traced_gate_ids:
            covered_gids.add(gid)
            se_el = el_by_gid.get(gid)
            if se_el is not None:
                covered_insts.add(se_el.hier_instance)
                els.append(
                    VirtualChainElement(
                        gate_id=gid,
                        hier_instance=se_el.hier_instance,
                        cell_name=se_el.cell_name,
                        clock_domain=se_el.clock_domain or "clk",
                        clock_edge=se_el.clock_edge or "posedge",
                        power_domain=se_el.power_domain,
                    )
                )
            else:
                g = ctx.flat_model.gates[gid] if 0 <= gid < len(ctx.flat_model.gates) else None
                hname = g.hier_instance if g else f"gate_{gid}"
                covered_insts.add(hname)
                els.append(
                    VirtualChainElement(
                        gate_id=gid,
                        hier_instance=hname,
                        cell_name=g.cell_name if g else "",
                        clock_domain="clk",
                        clock_edge="posedge",
                    )
                )
        vspec = VirtualChainSpec(
            name=cname,
            mode_name=mname,
            family_name="preserved",
            scan_in=rep.scan_in,
            scan_out=rep.scan_out,
            scan_enable=rep.scan_enable or "scan_en",
            elements=els,
            clock_domains=rep.clock_domains or tuple(dict.fromkeys(e.clock_domain for e in els)),
            clock_edges=tuple(dict.fromkeys(e.clock_edge for e in els)),
            predicted_lockups=rep.lockup_count,
            split_key="preserved",
            is_preserved=True,
        )
        preserved_by_mode.setdefault(mname, []).append(vspec)

    return preserved_by_mode, covered_gids, covered_insts


def _lookup_inst(design: DesignIR, hier_inst: str) -> Instance | None:
    parts = [p for p in hier_inst.strip("/").split("/") if p]
    if not parts or design.top_module not in design.modules:
        return None
    cur = design.modules[design.top_module]
    for step in parts[:-1]:
        sub_inst = cur.instances.get(step)
        if sub_inst is None or sub_inst.cell_or_module not in design.modules:
            return None
        cur = design.modules[sub_inst.cell_or_module]
    return cur.instances.get(parts[-1])


def _collect_extended_instance_attrs(design: DesignIR) -> dict[str, dict[str, str]]:
    """Collect ``cluster``, ``scan_class``, and ``attribute_set`` labels from DesignIR."""
    out: dict[str, dict[str, str]] = {}
    if design.top_module not in design.modules:
        return out

    def _walk(mod_name: str, prefix: str) -> None:
        mod = design.modules.get(mod_name)
        if mod is None:
            return
        for iname, inst in mod.instances.items():
            hp = f"{prefix}/{iname}" if prefix else iname
            if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                _walk(inst.cell_or_module, hp)
            else:
                attrs = inst.attributes
                out[hp] = {
                    "cluster": str(attrs.get("cluster") or attrs.get("scan_cluster") or mod_name),
                    "scan_class": str(attrs.get("class") or attrs.get("scan_class") or "default"),
                    "attribute_set": str(attrs.get("attribute_set") or attrs.get("scan_attribute_set") or "default"),
                }

    _walk(design.top_module, "")
    return out


def _merge_family_options(base: ScanInsertionOptions, fam: ScanChainFamilySpec | None) -> ScanInsertionOptions:
    if fam is None:
        return base
    return ScanInsertionOptions(
        chain_count=fam.chain_count if fam.chain_count is not None else base.chain_count,
        chain_length=fam.chain_length if fam.chain_length is not None else base.chain_length,
        single_clock_domain_chains=(
            fam.single_clock_domain_chains
            if fam.single_clock_domain_chains is not None
            else base.single_clock_domain_chains
        ),
        single_clock_edge_chains=(
            fam.single_clock_edge_chains
            if fam.single_clock_edge_chains is not None
            else base.single_clock_edge_chains
        ),
        single_power_domain_chains=(
            fam.single_power_domain_chains
            if fam.single_power_domain_chains is not None
            else base.single_power_domain_chains
        ),
        single_cluster_chains=(
            fam.single_cluster_chains
            if fam.single_cluster_chains is not None
            else base.single_cluster_chains
        ),
        single_class_chains=(
            fam.single_class_chains
            if fam.single_class_chains is not None
            else base.single_class_chains
        ),
        single_attribute_set_chains=(
            fam.single_attribute_set_chains
            if fam.single_attribute_set_chains is not None
            else base.single_attribute_set_chains
        ),
        order_falling_before_rising=base.order_falling_before_rising,
        preserve_segments=base.preserve_segments,
        clock_edge_policy=base.clock_edge_policy,
    )


def _element_split_key(
    el: ScanElement,
    ext: Mapping[str, str],
    opts: ScanInsertionOptions,
) -> tuple[str | None, ...]:
    clk = el.clock_domain or "<default>"
    edge = el.clock_edge or "posedge"
    pwr = el.power_domain or "DEFAULT"
    cluster = ext.get("cluster", "top")
    sclass = ext.get("scan_class", "default")
    aset = ext.get("attribute_set", "default")
    return (
        clk if opts.single_clock_domain_chains else None,
        edge if opts.single_clock_edge_chains else None,
        pwr if opts.single_power_domain_chains else None,
        cluster if opts.single_cluster_chains else None,
        sclass if opts.single_class_chains else None,
        aset if opts.single_attribute_set_chains else None,
    )


def _to_virtual_element(
    el: ScanElement,
    ext: Mapping[str, str],
    *,
    segment_name: str | None = None,
) -> VirtualChainElement:
    return VirtualChainElement(
        gate_id=el.gate_id,
        hier_instance=el.hier_instance,
        cell_name=el.cell_name,
        clock_domain=el.clock_domain or "<default>",
        clock_edge=el.clock_edge or "posedge",
        power_domain=el.power_domain,
        cluster=ext.get("cluster"),
        scan_class=ext.get("scan_class"),
        attribute_set=ext.get("attribute_set"),
        segment_name=segment_name,
    )


def _build_alloc_units(
    elements: Sequence[ScanElement],
    *,
    inst_attrs: Mapping[str, dict[str, str]],
    segments: Mapping[str, ScanSegmentSpec],
    opts: ScanInsertionOptions,
) -> list[_AllocUnit]:
    """Group pre-existing scan segment instances together and wrap remaining flops individually."""
    seg_buckets: dict[str, list[VirtualChainElement]] = {}
    seg_split_ref: dict[str, tuple[str | None, ...]] = {}
    used_gids: set[int] = set()

    for sname in sorted(segments):
        seg = segments[sname]
        matched: list[tuple[ScanElement, dict[str, str]]] = []
        for el in elements:
            if el.gate_id in used_gids:
                continue
            if el.hier_instance == sname or el.hier_instance.startswith(f"{sname}/"):
                matched.append((el, inst_attrs.get(el.hier_instance, {})))
        if matched:
            matched.sort(key=lambda pair: pair[0].hier_instance)
            ves = []
            for el, ext in matched:
                used_gids.add(el.gate_id)
                ves.append(_to_virtual_element(el, ext, segment_name=sname))
            first_el, first_ext = matched[0]
            seg_buckets[sname] = ves
            seg_split_ref[sname] = _element_split_key(first_el, first_ext, opts)

    units: list[_AllocUnit] = []
    for sname, ves in seg_buckets.items():
        units.append(
            _AllocUnit(
                elements=ves,
                split_key=seg_split_ref[sname],
                clock_domain=ves[0].clock_domain,
                clock_edge=ves[0].clock_edge,
                sort_name=sname,
                is_segment=True,
            )
        )

    mb_groups: dict[str, list[ScanElement]] = {}
    for el in elements:
        if el.gate_id in used_gids:
            continue
        mb_groups.setdefault(el.hier_instance, []).append(el)

    for hier_inst, grp in mb_groups.items():
        grp.sort(key=lambda e: e.gate_id)
        ext = inst_attrs.get(hier_inst, {})
        ves = [_to_virtual_element(e, ext) for e in grp]
        first = grp[0]
        units.append(
            _AllocUnit(
                elements=ves,
                split_key=_element_split_key(first, ext, opts),
                clock_domain=ves[0].clock_domain,
                clock_edge=ves[0].clock_edge,
                sort_name=hier_inst,
                is_segment=False,
            )
        )
    return units


def _apportion_chain_counts(
    bucket_weights: Sequence[int],
    requested_total: int,
) -> list[int]:
    """Distribute ``requested_total`` chains proportionally across non-empty buckets."""
    n = len(bucket_weights)
    if n == 0:
        return []
    total_w = sum(bucket_weights)
    if requested_total < n:
        raise TessentCommandError(
            f"Requested -chain_count {requested_total} cannot satisfy {n} split constraint bucket(s).",
            code="CMD-018",
        )
    counts = [1] * n
    rem = requested_total - n
    while rem > 0:
        # Allocate extra chain to bucket with highest average elements-per-chain
        best = max(range(n), key=lambda i: (bucket_weights[i] / counts[i], -i))
        counts[best] += 1
        rem -= 1
    _ = total_w
    return counts


def _partition_and_order_units(
    *,
    units: Sequence[_AllocUnit],
    opts: ScanInsertionOptions,
    lockup_opts: LockupOptions,
    mode_name: str,
    family_name: str,
    family_spec: ScanChainFamilySpec | None,
    se_spec: ScanEnableSpec,
    templates: ScanSignalTemplates,
    pin_map: Mapping[str, ScanPinMapping],
    start_idx: int,
    reserved_names: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[VirtualChainSpec], int]:
    buckets: dict[tuple[str | None, ...], list[_AllocUnit]] = {}
    for u in units:
        buckets.setdefault(u.split_key, []).append(u)

    sorted_keys = sorted(buckets.keys(), key=lambda k: tuple("" if x is None else x for x in k))
    bucket_weights = [sum(u.length for u in buckets[k]) for k in sorted_keys]

    if opts.chain_length is not None:
        bucket_counts = [max(1, math.ceil(w / opts.chain_length)) for w in bucket_weights]
    elif opts.chain_count is not None:
        bucket_counts = _apportion_chain_counts(bucket_weights, opts.chain_count)
    else:
        bucket_counts = [1] * len(sorted_keys)

    chains: list[VirtualChainSpec] = []
    idx = start_idx

    for key, k_chains in zip(sorted_keys, bucket_counts):
        b_units = sorted(
            buckets[key],
            key=lambda u: (0 if (opts.order_falling_before_rising and u.clock_edge == "negedge") else 1, u.clock_domain, u.sort_name),
        )
        # Pack segments first, then balance remaining singletons evenly (greedy min-load bin packing)
        k_chains = min(k_chains, max(1, len(b_units)))
        bins: list[list[_AllocUnit]] = [[] for _ in range(k_chains)]
        bin_loads: list[int] = [0] * k_chains

        # Respect sequential edge grouping while keeping loads balanced within +/-1
        seg_units = [u for u in b_units if u.is_segment]
        single_units = [u for u in b_units if not u.is_segment]
        for su in seg_units:
            b_idx = min(range(k_chains), key=lambda bi: (bin_loads[bi], bi))
            bins[b_idx].append(su)
            bin_loads[b_idx] += su.length
        for uu in single_units:
            b_idx = min(range(k_chains), key=lambda bi: (bin_loads[bi], bi))
            bins[b_idx].append(uu)
            bin_loads[b_idx] += uu.length

        for b_idx in range(k_chains):
            if not bins[b_idx]:
                continue
            flat_els: list[VirtualChainElement] = []
            # Order units inside each chain: falling-edge before rising-edge when mixed
            ordered_units = sorted(
                bins[b_idx],
                key=lambda u: (
                    0 if (opts.order_falling_before_rising and u.clock_edge == "negedge") else 1,
                    u.clock_domain,
                    u.sort_name,
                ),
            )
            for u in ordered_units:
                flat_els.extend(u.elements)

            # Predict lockup transitions along adjacent elements
            annotated: list[VirtualChainElement] = []
            lockup_cnt = 0
            for pos, el in enumerate(flat_els):
                need_lk = False
                if lockup_opts.insert_lockups and pos + 1 < len(flat_els):
                    nxt = flat_els[pos + 1]
                    dom_cross = lockup_opts.clock_domain_lockup and (el.clock_domain != nxt.clock_domain)
                    edge_cross = lockup_opts.edge_lockup and (el.clock_edge == "posedge" and nxt.clock_edge == "negedge")
                    need_lk = dom_cross or edge_cross
                if need_lk:
                    lockup_cnt += 1
                annotated.append(
                    VirtualChainElement(
                        gate_id=el.gate_id,
                        hier_instance=el.hier_instance,
                        cell_name=el.cell_name,
                        clock_domain=el.clock_domain,
                        clock_edge=el.clock_edge,
                        power_domain=el.power_domain,
                        cluster=el.cluster,
                        scan_class=el.scan_class,
                        attribute_set=el.attribute_set,
                        segment_name=el.segment_name,
                        lockup_after=need_lk,
                    )
                )

            cname = f"{family_name}_c{idx}" if family_name != "default" else f"chain_{idx}"
            while cname in reserved_names:
                idx += 1
                cname = f"{family_name}_c{idx}" if family_name != "default" else f"chain_{idx}"
            pm = pin_map.get(cname) or pin_map.get(str(idx))
            si_default = (
                f"{family_spec.si_template}{idx}"
                if (family_spec and family_spec.si_template)
                else f"{templates.scan_in_prefix}[{idx}]"
            )
            so_default = (
                f"{family_spec.so_template}{idx}"
                if (family_spec and family_spec.so_template)
                else f"{templates.scan_out_prefix}[{idx}]"
            )
            si_pin = pm.scan_in if (pm and pm.scan_in) else si_default
            so_pin = pm.scan_out if (pm and pm.scan_out) else so_default
            se_pin = (family_spec.scan_enable if (family_spec and family_spec.scan_enable) else None) or se_spec.signal_name

            chains.append(
                VirtualChainSpec(
                    name=cname,
                    mode_name=mode_name,
                    family_name=family_name,
                    scan_in=si_pin,
                    scan_out=so_pin,
                    scan_enable=se_pin,
                    elements=annotated,
                    clock_domains=tuple(dict.fromkeys(e.clock_domain for e in annotated)),
                    clock_edges=tuple(dict.fromkeys(e.clock_edge for e in annotated)),
                    power_domains=tuple(dict.fromkeys(e.power_domain for e in annotated if e.power_domain)),
                    predicted_lockups=lockup_cnt,
                    split_key=",".join(str(x) for x in key if x is not None),
                )
            )
            idx += 1

    return chains, idx


def plan_scan_chains(
    ctx: DrcContext,
    *,
    options: ScanInsertionOptions | None = None,
    segments: Mapping[str, ScanSegmentSpec] | None = None,
) -> ScanPlanReport:
    """Convenience entry point to compute virtual scan chains without mutating ``DesignIR``."""
    return ScanChainPlanner(options=options).plan(ctx, segments=segments)


# =============================================================================
# Phase 47: FF-to-SDFF Replacement & Multi-Mode Chain Stitching (ScanInserter)
# =============================================================================


@dataclass(slots=True)
class ScanInsertionResult:
    """Summary of FF-to-SDFF replacement and hierarchical/multi-mode chain stitching."""

    replaced_flops: int = 0
    preserved_chains: int = 0
    preserved_segments: int = 0
    preserved_hard_modules: int = 0
    multibit_trays_converted: int = 0
    stitched_chains: int = 0
    stitched_modes: int = 0
    mode_muxes_inserted: int = 0
    shared_so_muxes_inserted: int = 0
    lockups_inserted: int = 0
    lockup_latches_inserted: int = 0
    lockup_flops_inserted: int = 0
    pipeline_flops_inserted: int = 0
    si_pipeline_flops_inserted: int = 0
    so_pipeline_flops_inserted: int = 0
    ports_added: list[str] = field(default_factory=list)
    stitched_chain_names: list[str] = field(default_factory=list)
    stitched_segment_names: list[str] = field(default_factory=list)
    inserted_lockup_instances: list[str] = field(default_factory=list)
    inserted_pipeline_instances: list[str] = field(default_factory=list)

    def format_summary(self) -> str:
        return (
            f"replaced_flops={self.replaced_flops}, stitched_chains={self.stitched_chains}, "
            f"stitched_modes={self.stitched_modes}, preserved_chains={self.preserved_chains}, "
            f"segments_preserved={self.preserved_segments}, multibit_trays={self.multibit_trays_converted}, "
            f"mode_muxes={self.mode_muxes_inserted}, shared_so_muxes={self.shared_so_muxes_inserted}, "
            f"lockups={self.lockups_inserted}, pipeline_flops={self.pipeline_flops_inserted}"
        )


@dataclass(slots=True)
class _Endpoint:
    """Resolved scan hop endpoint (standalone SDFF or atomic segment instance)."""

    key: str
    is_segment: bool
    mod: ModuleDef
    inst: Instance | None
    in_pin: str
    out_pin: str
    out_ref: tuple[BitRef, ...]
    gate_id: int = -1


class ScanInserter:
    """Replaces FFs with library SDFFs and stitches single/multi-mode hierarchical chains."""

    def insert(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None,
        planner: ScanChainPlanner,
        scan_modes: dict[str, ScanMode],
        segments: Mapping[str, ScanSegmentSpec] | None = None,
        si_connections: Sequence[str] = (),
        so_connections: Sequence[str] = (),
        existing_plan: ScanPlanReport | None = None,
        drc_context: DrcContext | None = None,
    ) -> ScanInsertionResult:
        res = ScanInsertionResult()
        top_mod = design.get_top_module()
        before_ports = set(top_mod.ports.keys())
        seg_map = dict(segments or {})

        drc_ctx = drc_context or DrcContext(
            design=design,
            flat_model=flat_model,
            cell_registry=cell_registry,
            scan_modes=scan_modes,
        )
        plan = existing_plan or planner.plan(drc_ctx, segments=seg_map)
        all_planned = plan.all_chains
        if not all_planned:
            return res

        new_planned = [c for c in all_planned if not c.is_preserved]

        # 0. Apply explicit -si_connections / -so_connections overrides per newly stitched chain index
        _apply_io_connection_overrides(new_planned, si_connections, so_connections)

        # 1. Identify hard modules / dont_touch blocks & segment member instances
        hard_insts, hard_mods = _collect_hard_blocks(design)
        res.preserved_hard_modules = len(hard_mods)
        seg_member_insts: set[str] = set()
        for ch in new_planned:
            for el in ch.elements:
                if el.segment_name:
                    seg_member_insts.add(el.hier_instance)

        # 2. Allocate top-level SI/SO/SE ports on top_mod for newly stitched chains
        _allocate_top_scan_ports(design, top_mod, new_planned)

        # 3. Replace non-scan DFFs with library SDFF equivalents (skipping preserved chains, segments & hard blocks)
        replaced_set: set[str] = set()
        mb_set: set[str] = set()
        endpoints: dict[str, _Endpoint] = {}
        counter = int(design.attributes.get("_scan_edit_counter", 1))
        mux_cell, mux_in0, mux_in1, mux_sel, mux_out = _resolve_mux_cell(cell_registry)
        buf_cell, buf_in, buf_out = _resolve_buf_cell(cell_registry)

        for ch in new_planned:
            for el in ch.elements:
                ep_key = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
                if ep_key in endpoints:
                    continue
                if el.segment_name:
                    ep, counter = _resolve_segment_endpoint(
                        design, top_mod, el.segment_name, seg_map[el.segment_name], ep_key, el.gate_id, counter
                    )
                    if ep is not None:
                        endpoints[ep_key] = ep
                        res.preserved_segments += 1
                        res.stitched_segment_names.append(el.segment_name)
                    continue

                if el.hier_instance in hard_insts:
                    continue
                found = _lookup_instance_in_design(design, el.hier_instance)
                if found is None:
                    continue
                mod, inst = found
                if mod.name in hard_mods or mod.is_blackbox:
                    continue

                si_pin, se_pin, q_pin, was_replaced, is_mb, counter = _convert_or_prepare_sdff(
                    design=design,
                    mod=mod,
                    inst=inst,
                    se_signal=ch.scan_enable,
                    cell_registry=cell_registry,
                    idx=counter,
                    internal_stitch=planner.multibit_options.internal_stitch,
                )
                if was_replaced and el.hier_instance not in replaced_set:
                    replaced_set.add(el.hier_instance)
                    res.replaced_flops += 1
                if is_mb and el.hier_instance not in mb_set:
                    mb_set.add(el.hier_instance)
                    res.multibit_trays_converted += 1
                q_ref = inst.connections[q_pin]
                endpoints[ep_key] = _Endpoint(
                    key=ep_key,
                    is_segment=False,
                    mod=mod,
                    inst=inst,
                    in_pin=si_pin,
                    out_pin=q_pin,
                    out_ref=q_ref,
                    gate_id=el.gate_id,
                )

        # 4. Collect per-mode SI predecessors & per-SO tail drivers (with lockups & SI/SO pipelining)
        dst_mode_sources: dict[tuple[str, str], list[tuple[str, ModuleDef, tuple[BitRef, ...], _Endpoint]]] = {}
        so_mode_tails: dict[str, list[tuple[str, ModuleDef, tuple[BitRef, ...], str]]] = {}

        lockup_opts = planner.lockup_options
        pipe_opts = planner.si_pipelining
        lockup_spec = _resolve_lockup_cell(cell_registry, lockup_opts.lockup_cell_type)
        pipe_spec = _resolve_pipeline_flop_cell(cell_registry, pipe_opts.pipeline_type)
        lockup_cache: dict[tuple[Any, ...], tuple[ModuleDef, tuple[BitRef, ...]]] = {}
        chain_metrics: dict[str, tuple[int, int, int]] = {}

        for mname, mplan in plan.mode_plans.items():
            for ch in mplan.chains:
                if ch.is_preserved:
                    continue
                hop_groups = _unique_chain_hop_groups(ch, endpoints)
                if not hop_groups:
                    continue
                si_ref = _port_name_to_bitref(top_mod, ch.scan_in)
                prev_mod, prev_ref = top_mod, si_ref
                prev_el: VirtualChainElement | None = None
                prev_clk_mod: ModuleDef = top_mod
                prev_clk_ref: tuple[BitRef, ...] | None = None
                has_launch_stage = False
                chain_lockups = 0
                chain_si_pipes = 0
                chain_so_pipes = 0

                # Resolve first scan cell's clock as default SI pipeline shift clock
                first_ep, first_els = hop_groups[0]
                head_clk_mod, head_clk_ref, head_clk_name = _endpoint_clock_ref(
                    design, first_ep, first_els[0], seg_map, cell_registry
                )

                # 4a. Optional SI head pipeline stage(s)
                if pipe_opts.si_stages > 0:
                    prev_mod, prev_ref, counter, added_names = _insert_pipeline_stages(
                        design=design,
                        target_mod=top_mod,
                        src_mod=prev_mod,
                        src_ref=prev_ref,
                        clk_mod=head_clk_mod,
                        clk_ref=head_clk_ref,
                        stage_count=pipe_opts.si_stages,
                        pipe_spec=pipe_spec,
                        buf_cell=buf_cell,
                        buf_in=buf_in,
                        buf_out=buf_out,
                        prefix="ts_si_pipe",
                        idx=counter,
                    )
                    res.pipeline_flops_inserted += len(added_names)
                    res.si_pipeline_flops_inserted += len(added_names)
                    res.inserted_pipeline_instances.extend(added_names)
                    chain_si_pipes = len(added_names)
                    has_launch_stage = True
                    prev_clk_mod, prev_clk_ref = head_clk_mod, head_clk_ref
                    prev_el = VirtualChainElement(
                        gate_id=-1,
                        hier_instance=added_names[-1],
                        cell_name=pipe_spec[0],
                        clock_domain=head_clk_name,
                        clock_edge=pipe_opts.pipeline_type,
                    )

                # 4b. Walk hops in SI -> SO order, inserting lockups at domain/posedge->negedge crossings
                for hop, hop_els in hop_groups:
                    entry_el = hop_els[0]
                    if has_launch_stage and prev_el is not None and _need_lockup_between(prev_el, entry_el, lockup_opts):
                        prev_mod, prev_ref, counter, created_lk = _ensure_lockup_stage(
                            design=design,
                            launch_mod=prev_mod,
                            src_ref=prev_ref,
                            clk_mod=prev_clk_mod,
                            clk_ref=prev_clk_ref,
                            clk_fallback=prev_el.clock_domain,
                            lockup_spec=lockup_spec,
                            buf_cell=buf_cell,
                            buf_in=buf_in,
                            buf_out=buf_out,
                            lockup_prefix=planner.signal_templates.lockup_prefix,
                            cache=lockup_cache,
                            idx=counter,
                        )
                        chain_lockups += 1
                        if created_lk is not None:
                            res.lockups_inserted += 1
                            if lockup_opts.lockup_cell_type == "flop":
                                res.lockup_flops_inserted += 1
                            else:
                                res.lockup_latches_inserted += 1
                            res.inserted_lockup_instances.append(created_lk)

                    if hop.is_segment and hop.inst is None:
                        prev_mod, prev_ref = hop.mod, hop.out_ref
                        prev_el = hop_els[-1]
                        prev_clk_mod, prev_clk_ref, _ = _endpoint_clock_ref(
                            design, hop, prev_el, seg_map, cell_registry
                        )
                        has_launch_stage = True
                        continue

                    dst_mode_sources.setdefault((hop.key, hop.in_pin), []).append(
                        (mname, prev_mod, prev_ref, hop)
                    )
                    prev_mod, prev_ref = hop.mod, hop.out_ref
                    prev_el = hop_els[-1]
                    prev_clk_mod, prev_clk_ref, _ = _endpoint_clock_ref(
                        design, hop, prev_el, seg_map, cell_registry
                    )
                    has_launch_stage = True

                # 4c. Optional SO tail pipeline stage(s)
                if pipe_opts.so_stages > 0 and prev_el is not None:
                    so_dummy_el = VirtualChainElement(
                        gate_id=-1,
                        hier_instance=f"{ch.name}_so_pipe",
                        cell_name=pipe_spec[0],
                        clock_domain=prev_el.clock_domain,
                        clock_edge=pipe_opts.pipeline_type,
                    )
                    if _need_lockup_between(prev_el, so_dummy_el, lockup_opts):
                        prev_mod, prev_ref, counter, created_lk = _ensure_lockup_stage(
                            design=design,
                            launch_mod=prev_mod,
                            src_ref=prev_ref,
                            clk_mod=prev_clk_mod,
                            clk_ref=prev_clk_ref,
                            clk_fallback=prev_el.clock_domain,
                            lockup_spec=lockup_spec,
                            buf_cell=buf_cell,
                            buf_in=buf_in,
                            buf_out=buf_out,
                            lockup_prefix=planner.signal_templates.lockup_prefix,
                            cache=lockup_cache,
                            idx=counter,
                        )
                        chain_lockups += 1
                        if created_lk is not None:
                            res.lockups_inserted += 1
                            if lockup_opts.lockup_cell_type == "flop":
                                res.lockup_flops_inserted += 1
                            else:
                                res.lockup_latches_inserted += 1
                            res.inserted_lockup_instances.append(created_lk)

                    prev_mod, prev_ref, counter, added_names = _insert_pipeline_stages(
                        design=design,
                        target_mod=top_mod,
                        src_mod=prev_mod,
                        src_ref=prev_ref,
                        clk_mod=prev_clk_mod,
                        clk_ref=prev_clk_ref,
                        stage_count=pipe_opts.so_stages,
                        pipe_spec=pipe_spec,
                        buf_cell=buf_cell,
                        buf_in=buf_in,
                        buf_out=buf_out,
                        prefix="ts_so_pipe",
                        idx=counter,
                    )
                    res.pipeline_flops_inserted += len(added_names)
                    res.so_pipeline_flops_inserted += len(added_names)
                    res.inserted_pipeline_instances.extend(added_names)
                    chain_so_pipes = len(added_names)

                chain_metrics[ch.name] = (chain_lockups, chain_si_pipes, chain_so_pipes)
                so_mode_tails.setdefault(ch.scan_out, []).append((mname, prev_mod, prev_ref, ch.scan_enable))

        # 5. Wire every scan endpoint's SI input (single-mode direct OR multi-mode GEN_MUX2)
        for (_ep_key, pin_name), entries in dst_mode_sources.items():
            target_ep = entries[0][3]
            dst_mod = target_ep.mod
            dst_inst = target_ep.inst
            if dst_inst is None:
                continue

            bridged: list[tuple[str, tuple[BitRef, ...]]] = []
            for mname, src_mod, src_ref, _ in entries:
                bref, counter = _bridge_signal_across_hierarchy(
                    design=design,
                    src_mod=src_mod,
                    src_ref=src_ref,
                    dst_mod=dst_mod,
                    buf_cell=buf_cell,
                    buf_in=buf_in,
                    buf_out=buf_out,
                    idx=counter,
                )
                bridged.append((mname, bref))

            distinct_sigs = list(dict.fromkeys((r[0].net_name, r[0].bit, r[0].const_val) for _, r in bridged))
            if len(distinct_sigs) == 1:
                dst_inst.connections[pin_name] = bridged[0][1]
            else:
                muxed_ref, added_m, counter = _build_mode_mux_chain(
                    design=design,
                    mod=dst_mod,
                    bridged=bridged,
                    scan_modes=scan_modes,
                    mux_cell=mux_cell,
                    mux_in0=mux_in0,
                    mux_in1=mux_in1,
                    mux_sel=mux_sel,
                    mux_out=mux_out,
                    prefix="ts_mode_mux",
                    idx=counter,
                )
                res.mode_muxes_inserted += added_m
                dst_inst.connections[pin_name] = muxed_ref

        # 6. Wire top-level scan_out ports (with multi-mode MUX + shared functional pin MUX!)
        for so_name, tail_entries in so_mode_tails.items():
            bridged_tails: list[tuple[str, tuple[BitRef, ...]]] = []
            for mname, tail_mod, tail_ref, _ in tail_entries:
                bref, counter = _bridge_signal_across_hierarchy(
                    design=design,
                    src_mod=tail_mod,
                    src_ref=tail_ref,
                    dst_mod=top_mod,
                    buf_cell=buf_cell,
                    buf_in=buf_in,
                    buf_out=buf_out,
                    idx=counter,
                )
                bridged_tails.append((mname, bref))

            distinct_tails = list(dict.fromkeys((r[0].net_name, r[0].bit, r[0].const_val) for _, r in bridged_tails))
            if len(distinct_tails) == 1:
                final_tail_ref = bridged_tails[0][1]
            else:
                final_tail_ref, added_m, counter = _build_mode_mux_chain(
                    design=design,
                    mod=top_mod,
                    bridged=bridged_tails,
                    scan_modes=scan_modes,
                    mux_cell=mux_cell,
                    mux_in0=mux_in0,
                    mux_in1=mux_in1,
                    mux_sel=mux_sel,
                    mux_out=mux_out,
                    prefix="ts_so_mode_mux",
                    idx=counter,
                )
                res.mode_muxes_inserted += added_m

            so_ref = _port_name_to_bitref(top_mod, so_name)
            se_sig = tail_entries[0][3]
            used_shared_mux, counter = _drive_top_scan_out(
                top_mod=top_mod,
                so_name=so_name,
                so_ref=so_ref,
                tail_ref=final_tail_ref,
                scan_enable=se_sig,
                mux_cell=mux_cell,
                mux_in0=mux_in0,
                mux_in1=mux_in1,
                mux_sel=mux_sel,
                mux_out=mux_out,
                buf_cell=buf_cell,
                buf_in=buf_in,
                buf_out=buf_out,
                idx=counter,
            )
            if used_shared_mux:
                res.shared_so_muxes_inserted += 1

        # 7. Sync concrete ScanChain objects back into session.scan_modes
        res.stitched_modes = len(plan.mode_plans)
        sc_attr = design.attributes.setdefault("scan_chains", {})
        for mname, mplan in plan.mode_plans.items():
            mode_obj = scan_modes.setdefault(mname, ScanMode(name=mname, is_internal=mplan.is_internal))
            new_chains: list[ScanChain] = []
            for ch in mplan.chains:
                if ch.is_preserved:
                    sc = ScanChain(
                        name=ch.name,
                        scan_in=ch.scan_in,
                        scan_out=ch.scan_out,
                        scan_enable=ch.scan_enable,
                        lockup_count=ch.predicted_lockups,
                        mode_name=mname,
                        family_name=ch.family_name,
                        clock_domain=ch.clock_domains[0] if ch.clock_domains else None,
                        element_gate_ids=[el.gate_id for el in ch.elements if el.gate_id >= 0],
                    )
                    new_chains.append(sc)
                    res.preserved_chains += 1
                    sc_attr[ch.name] = {
                        "scan_in": ch.scan_in,
                        "scan_out": ch.scan_out,
                        "scan_enable": ch.scan_enable,
                        "mode_name": mname,
                        "clock_domain": sc.clock_domain,
                        "length": len(ch.elements) + ch.predicted_lockups,
                        "data_length": len(ch.elements),
                        "lockup_count": ch.predicted_lockups,
                        "si_pipeline_stages": 0,
                        "so_pipeline_stages": 0,
                        "preserved": True,
                    }
                    continue
                lk_cnt, si_pc, so_pc = chain_metrics.get(ch.name, (0, 0, 0))
                sc = ScanChain(
                    name=ch.name,
                    scan_in=ch.scan_in,
                    scan_out=ch.scan_out,
                    scan_enable=ch.scan_enable,
                    lockup_count=lk_cnt,
                    mode_name=mname,
                    family_name=ch.family_name,
                    clock_domain=ch.clock_domains[0] if ch.clock_domains else None,
                )
                stitched_data_count = 0
                for el in ch.elements:
                    ep_key = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
                    if ep_key not in endpoints:
                        continue
                    stitched_data_count += 1
                    if el.gate_id >= 0:
                        sc.element_gate_ids.append(el.gate_id)
                new_chains.append(sc)
                res.stitched_chains += 1
                res.stitched_chain_names.append(ch.name)
                sc_attr[ch.name] = {
                    "scan_in": ch.scan_in,
                    "scan_out": ch.scan_out,
                    "scan_enable": ch.scan_enable,
                    "mode_name": mname,
                    "clock_domain": sc.clock_domain,
                    "length": stitched_data_count + lk_cnt + si_pc + so_pc,
                    "data_length": stitched_data_count,
                    "lockup_count": lk_cnt,
                    "si_pipeline_stages": si_pc,
                    "so_pipeline_stages": so_pc,
                }
            mode_obj.chains = new_chains

        design.attributes["_scan_edit_counter"] = counter
        design.attributes["_scan_stitched"] = True
        res.ports_added = sorted(set(top_mod.ports.keys()) - before_ports)
        return res


def _resolve_buf_cell(reg: CellLibraryRegistry | None) -> tuple[str, str, str]:
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell("buf")
            ins = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.INPUT]
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            if ins and outs:
                return cdef.name, ins[0], outs[0]
        except Exception:
            pass
    return "GEN_BUF", "A", "Y"


def _apply_io_connection_overrides(
    chains: Sequence[VirtualChainSpec],
    si_conns: Sequence[str],
    so_conns: Sequence[str],
) -> None:
    if si_conns:
        for i, ch in enumerate(chains):
            if i < len(si_conns) and si_conns[i]:
                ch.scan_in = str(si_conns[i])
    if so_conns:
        for i, ch in enumerate(chains):
            if i < len(so_conns) and so_conns[i]:
                ch.scan_out = str(so_conns[i])


def _collect_hard_blocks(design: DesignIR) -> tuple[set[str], set[str]]:
    hard_mods = {
        mname
        for mname, m in design.modules.items()
        if m.is_blackbox or m.attributes.get("is_hard_module") or m.attributes.get("dont_touch")
    }
    hard_insts: set[str] = set()
    if design.top_module in design.modules:
        def _walk(mname: str, prefix: str) -> None:
            m = design.modules.get(mname)
            if m is None:
                return
            is_h = mname in hard_mods
            for iname, inst in m.instances.items():
                hp = f"{prefix}/{iname}" if prefix else iname
                if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                    if is_h or inst.dont_touch or inst.attributes.get("is_hard_module"):
                        hard_mods.add(inst.cell_or_module)
                    _walk(inst.cell_or_module, hp)
                elif is_h or inst.dont_touch or inst.attributes.get("is_hard_module"):
                    hard_insts.add(hp)
        _walk(design.top_module, "")
    return hard_insts, hard_mods


def _parse_bus_pin(pin_name: str) -> tuple[str, int | None]:
    if "[" in pin_name and pin_name.endswith("]"):
        base, idx_s = pin_name[:-1].split("[", 1)
        try:
            return base, int(idx_s)
        except ValueError:
            pass
    return pin_name, None


def _allocate_top_scan_ports(
    design: DesignIR,
    top_mod: ModuleDef,
    chains: Sequence[VirtualChainSpec],
) -> None:
    bus_max: dict[tuple[str, PinDirection], int] = {}
    scalars: list[tuple[str, PinDirection]] = []
    for ch in chains:
        for pname, pdir in ((ch.scan_in, PinDirection.INPUT), (ch.scan_out, PinDirection.OUTPUT)):
            base, bit = _parse_bus_pin(pname)
            if bit is not None:
                key = (base, pdir)
                bus_max[key] = max(bus_max.get(key, 0), bit)
            else:
                scalars.append((base, pdir))

    for (base, pdir), msb in bus_max.items():
        if base in top_mod.ports:
            existing = top_mod.ports[base]
            cur_msb = existing.bit_range.msb if existing.bit_range else 0
            new_msb = max(cur_msb, msb)
            top_mod.ports[base] = Port(name=base, direction=existing.direction, bit_range=BitRange(msb=new_msb, lsb=0))
            top_mod.nets[base] = Net(name=base, bit_range=BitRange(msb=new_msb, lsb=0))
        else:
            top_mod.ports[base] = Port(name=base, direction=pdir, bit_range=BitRange(msb=msb, lsb=0))
            top_mod.nets[base] = Net(name=base, bit_range=BitRange(msb=msb, lsb=0))

    for sname, pdir in scalars:
        if sname not in top_mod.ports:
            top_mod.ports[sname] = Port(name=sname, direction=pdir)
        if sname not in top_mod.nets:
            top_mod.nets[sname] = Net(name=sname)

    # Register unique scan_enable ports
    se_sigs = {ch.scan_enable for ch in chains if ch.scan_enable}
    dsigs = design.attributes.setdefault("dft_signals", {})
    for se in sorted(se_sigs):
        _ensure_top_input_port(top_mod, se)
        if se not in dsigs:
            dsigs[se] = {"signal_type": "scan_enable", "port_name": se, "active_polarity": "1"}


def _port_name_to_bitref(top_mod: ModuleDef, pin_name: str) -> tuple[BitRef, ...]:
    base, bit = _parse_bus_pin(pin_name)
    if bit is not None and base in top_mod.ports and top_mod.ports[base].bit_range is not None:
        return (BitRef(net_name=base, bit=bit),)
    return (BitRef(net_name=pin_name),)


def _convert_or_prepare_sdff(
    *,
    design: DesignIR,
    mod: ModuleDef,
    inst: Instance,
    se_signal: str,
    cell_registry: CellLibraryRegistry | None,
    idx: int,
    internal_stitch: bool = True,
) -> tuple[str, str, str, bool, bool, int]:
    orig_cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
    was_replaced = False
    target_cdef = orig_cdef

    if orig_cdef is not None and orig_cdef.role != CellRole.SDFF:
        sdff_cdef = cell_registry.get_scan_equivalent(orig_cdef.name) if cell_registry else None
        if sdff_cdef is not None:
            inst.cell_or_module = sdff_cdef.name
            target_cdef = sdff_cdef
            was_replaced = True

    si_pin, se_pin, q_pin = "SI", "SE", "Q"
    non_inv_outs: list[str] = []
    si_pins: list[str] = []
    is_multibit = False
    if target_cdef is not None:
        si_pins = [p.name for p in target_cdef.pins.values() if p.is_scan_in]
        se_p = next((p.name for p in target_cdef.pins.values() if p.is_scan_enable), None)
        so_p = next((p.name for p in target_cdef.pins.values() if p.is_scan_out), None)
        non_inv_outs = [
            p.name
            for p in target_cdef.pins.values()
            if p.direction == PinDirection.OUTPUT and "qn" not in p.name.lower() and not p.is_scan_out
        ]
        out_p = non_inv_outs[0] if non_inv_outs else next(
            (p.name for p in target_cdef.pins.values() if p.direction == PinDirection.OUTPUT), "Q"
        )
        si_pin = si_pins[0] if si_pins else ("SI" if "SI" in target_cdef.pins else si_pin)
        se_pin = se_p or ("SE" if "SE" in target_cdef.pins else se_pin)
        q_pin = so_p or (non_inv_outs[-1] if non_inv_outs else out_p)
        bw_attr = target_cdef.attributes.get("bit_width")
        bw_int = int(bw_attr) if isinstance(bw_attr, (int, float)) else 1
        is_multibit = (len(non_inv_outs) >= 2) or (len(si_pins) >= 2) or (bw_int > 1)

    local_se = _ensure_signal_in_module(design, mod, se_signal)
    inst.connections[se_pin] = (BitRef(net_name=local_se),)

    if internal_stitch and len(si_pins) > 1 and len(non_inv_outs) >= len(si_pins):
        for k in range(len(si_pins) - 1):
            out_k = non_inv_outs[k]
            next_si = si_pins[k + 1]
            qk_refs = inst.connections.get(out_k)
            if not qk_refs or qk_refs[0].is_constant or not qk_refs[0].net_name:
                q_net = f"ts_mb_q_{idx}_n"
                while q_net in mod.nets:
                    idx += 1
                    q_net = f"ts_mb_q_{idx}_n"
                mod.nets[q_net] = Net(name=q_net)
                qk_refs = (BitRef(net_name=q_net),)
                inst.connections[out_k] = qk_refs
                idx += 1
            inst.connections[next_si] = qk_refs

    q_refs = inst.connections.get(q_pin)
    if not q_refs or q_refs[0].is_constant or not q_refs[0].net_name:
        q_net = f"ts_scan_q_{idx}_n"
        while q_net in mod.nets:
            idx += 1
            q_net = f"ts_scan_q_{idx}_n"
        mod.nets[q_net] = Net(name=q_net)
        inst.connections[q_pin] = (BitRef(net_name=q_net),)
        idx += 1

    return si_pin, se_pin, q_pin, was_replaced, is_multibit, idx


def _resolve_segment_endpoint(
    design: DesignIR,
    top_mod: ModuleDef,
    seg_name: str,
    seg: ScanSegmentSpec,
    ep_key: str,
    gate_id: int,
    idx: int,
) -> tuple[_Endpoint | None, int]:
    found = _lookup_instance_in_design(design, seg_name)
    if found is not None:
        _parent_mod, seg_inst = found
        sub_mod = design.modules.get(seg_inst.cell_or_module)
        if sub_mod is not None:
            si_p = seg.scan_in.split("/")[-1]
            so_p = seg.scan_out.split("/")[-1]

            def _match_seg_port(pin_tail: str, fallback_names: tuple[str, ...]) -> str:
                if pin_tail in sub_mod.ports:
                    return pin_tail
                for pn in sub_mod.ports:
                    refs = seg_inst.connections.get(pn, ())
                    if any(r.net_name == pin_tail for r in refs if r.net_name):
                        return pn
                for pn in sub_mod.ports:
                    if pn.lower() in fallback_names or any(pn.lower().startswith(fb) for fb in fallback_names):
                        return pn
                return pin_tail

            in_p = _match_seg_port(si_p, ("si", "scan_in"))
            out_p = _match_seg_port(so_p, ("so", "scan_out"))
            # Wire segment scan_out into _parent_mod if unconnected
            out_refs = seg_inst.connections.get(out_p)
            if not out_refs or out_refs[0].is_constant:
                seg_net = f"ts_seg_so_{idx}_n"
                while seg_net in _parent_mod.nets:
                    idx += 1
                    seg_net = f"ts_seg_so_{idx}_n"
                _parent_mod.nets[seg_net] = Net(name=seg_net)
                out_refs = (BitRef(net_name=seg_net),)
                seg_inst.connections[out_p] = out_refs
                idx += 1
            return _Endpoint(
                key=ep_key,
                is_segment=True,
                mod=_parent_mod,
                inst=seg_inst,
                in_pin=in_p,
                out_pin=out_p,
                out_ref=out_refs,
                gate_id=gate_id,
            ), idx

    return _Endpoint(
        key=ep_key,
        is_segment=True,
        mod=top_mod,
        inst=None,
        in_pin=seg.scan_in,
        out_pin=seg.scan_out,
        out_ref=(BitRef(net_name=seg.scan_out),),
        gate_id=gate_id,
    ), idx


def _unique_chain_endpoints(ch: VirtualChainSpec, endpoints: Mapping[str, _Endpoint]) -> list[_Endpoint]:
    seen: set[str] = set()
    out: list[_Endpoint] = []
    for el in ch.elements:
        k = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
        if k in seen or k not in endpoints:
            continue
        seen.add(k)
        out.append(endpoints[k])
    return out


def _module_chain_from_top(design: DesignIR, target: ModuleDef) -> list[tuple[ModuleDef, Instance | None]]:
    top_mod = design.get_top_module()
    if target is top_mod:
        return [(top_mod, None)]
    queue: list[list[tuple[ModuleDef, Instance | None]]] = [[(top_mod, None)]]
    visited: set[str] = set()
    while queue:
        path = queue.pop(0)
        cur_mod, _ = path[-1]
        if cur_mod is target:
            return path
        if cur_mod.name in visited:
            continue
        visited.add(cur_mod.name)
        for inst in cur_mod.instances.values():
            if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                child = design.modules[inst.cell_or_module]
                queue.append(path + [(child, inst)])
    return [(top_mod, None), (target, None)]


def _alloc_unique_bridge_name(design: DesignIR, idx: int) -> tuple[str, int]:
    all_names = {n for m in design.modules.values() for n in (*m.ports.keys(), *m.nets.keys())}
    name = f"ts_scan_link_{idx}"
    while name in all_names:
        idx += 1
        name = f"ts_scan_link_{idx}"
    return name, idx + 1


def _bridge_signal_across_hierarchy(
    *,
    design: DesignIR,
    src_mod: ModuleDef,
    src_ref: tuple[BitRef, ...],
    dst_mod: ModuleDef,
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int]:
    """Bridge ``src_ref`` in ``src_mod`` to an equivalent signal inside ``dst_mod``."""
    if src_mod is dst_mod:
        return src_ref, idx

    src_path = _module_chain_from_top(design, src_mod)
    dst_path = _module_chain_from_top(design, dst_mod)
    lca_i = 0
    while (
        lca_i + 1 < len(src_path)
        and lca_i + 1 < len(dst_path)
        and src_path[lca_i + 1][0] is dst_path[lca_i + 1][0]
    ):
        lca_i += 1
    lca_mod = src_path[lca_i][0]

    # Fast direct downward pass when source sits at LCA (e.g. top_mod -> submod)
    if src_mod is lca_mod and src_ref[0].bit is None and src_ref[0].net_name:
        sig = src_ref[0].net_name
        # Only propagate directly if sig already reaches top or lca_mod matches top
        if lca_mod is design.get_top_module() and sig in lca_mod.ports and lca_mod.ports[sig].direction == PinDirection.INPUT:
            local_sig = _ensure_signal_in_module(design, dst_mod, sig)
            return (BitRef(net_name=local_sig),), idx

    link_name, idx = _alloc_unique_bridge_name(design, idx)

    # Export UP from src_mod -> lca_mod
    if src_mod is lca_mod:
        lca_mod.nets[link_name] = Net(name=link_name)
        b_inst = f"ts_scan_buf_{idx}"
        lca_mod.instances[b_inst] = Instance(
            name=b_inst,
            cell_or_module=buf_cell,
            connections={buf_in: src_ref, buf_out: (BitRef(net_name=link_name),)},
        )
        idx += 1
    else:
        src_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.OUTPUT)
        src_mod.nets[link_name] = Net(name=link_name)
        b_inst = f"ts_scan_buf_{idx}"
        src_mod.instances[b_inst] = Instance(
            name=b_inst,
            cell_or_module=buf_cell,
            connections={buf_in: src_ref, buf_out: (BitRef(net_name=link_name),)},
        )
        idx += 1
        for k in range(len(src_path) - 1, lca_i, -1):
            _, inst_in_parent = src_path[k]
            parent_mod = src_path[k - 1][0]
            if link_name not in parent_mod.nets:
                parent_mod.nets[link_name] = Net(name=link_name)
            if k - 1 > lca_i and link_name not in parent_mod.ports:
                parent_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.OUTPUT)
            if inst_in_parent is not None:
                inst_in_parent.connections[link_name] = (BitRef(net_name=link_name),)

    # Import DOWN from lca_mod -> dst_mod
    for k in range(lca_i + 1, len(dst_path)):
        child_mod, inst_in_parent = dst_path[k]
        parent_mod = dst_path[k - 1][0]
        if link_name not in parent_mod.nets:
            parent_mod.nets[link_name] = Net(name=link_name)
        if link_name not in child_mod.ports:
            child_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.INPUT)
        if link_name not in child_mod.nets:
            child_mod.nets[link_name] = Net(name=link_name)
        if inst_in_parent is not None:
            inst_in_parent.connections[link_name] = (BitRef(net_name=link_name),)

    return (BitRef(net_name=link_name),), idx


def _build_mode_mux_chain(
    *,
    design: DesignIR,
    mod: ModuleDef,
    bridged: Sequence[tuple[str, tuple[BitRef, ...]]],
    scan_modes: Mapping[str, ScanMode],
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    prefix: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int, int]:
    acc_ref = bridged[0][1]
    added = 0
    for mname, nxt_ref in bridged[1:]:
        mode_obj = scan_modes.get(mname)
        if mode_obj and mode_obj.mode_enable:
            epin, epol = next(iter(mode_obj.mode_enable.items()))
        else:
            epin, epol = f"ts_mode_{mname}", "1"
        l_sel = _ensure_signal_in_module(design, mod, epin)
        out_net = f"{prefix}_{idx}_n"
        while out_net in mod.nets:
            idx += 1
            out_net = f"{prefix}_{idx}_n"
        mod.nets[out_net] = Net(name=out_net)
        m_inst = f"{prefix}_{idx}"
        in0_r, in1_r = (acc_ref, nxt_ref) if str(epol) == "1" else (nxt_ref, acc_ref)
        mod.instances[m_inst] = Instance(
            name=m_inst,
            cell_or_module=mux_cell,
            connections={
                mux_in0: in0_r,
                mux_in1: in1_r,
                mux_sel: (BitRef(net_name=l_sel),),
                mux_out: (BitRef(net_name=out_net),),
            },
        )
        acc_ref = (BitRef(net_name=out_net),)
        added += 1
        idx += 1
    return acc_ref, added, idx


def _drive_top_scan_out(
    *,
    top_mod: ModuleDef,
    so_name: str,
    so_ref: tuple[BitRef, ...],
    tail_ref: tuple[BitRef, ...],
    scan_enable: str,
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    idx: int,
) -> tuple[bool, int]:
    """Connect ``tail_ref`` to ``so_ref``; wrap existing functional driver with SE-mux if shared."""
    target_key = (so_ref[0].net_name, so_ref[0].bit)
    existing_drv: list[tuple[Instance, str]] = []
    for inst in top_mod.instances.values():
        if inst.name.startswith(("ts_so_", "ts_mode_", "ts_scan_")):
            continue
        for pn, rs in inst.connections.items():
            if pn.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT") and rs:
                if (rs[0].net_name, rs[0].bit) == target_key:
                    existing_drv.append((inst, pn))

    if existing_drv:
        func_net = f"ts_func_orig_{idx}_n"
        while func_net in top_mod.nets:
            idx += 1
            func_net = f"ts_func_orig_{idx}_n"
        top_mod.nets[func_net] = Net(name=func_net)
        for inst, pn in existing_drv:
            inst.connections[pn] = (BitRef(net_name=func_net),)
        if (tail_ref[0].net_name, tail_ref[0].bit) == target_key:
            tail_ref = (BitRef(net_name=func_net),)
        mux_inst = f"ts_so_mux_{idx}"
        top_mod.instances[mux_inst] = Instance(
            name=mux_inst,
            cell_or_module=mux_cell,
            connections={
                mux_in0: (BitRef(net_name=func_net),),
                mux_in1: tail_ref,
                mux_sel: (BitRef(net_name=scan_enable),),
                mux_out: so_ref,
            },
        )
        return True, idx + 1

    buf_inst = f"ts_so_buf_{idx}"
    top_mod.instances[buf_inst] = Instance(
        name=buf_inst,
        cell_or_module=buf_cell,
        connections={buf_in: tail_ref, buf_out: so_ref},
    )
    return False, idx + 1


# =============================================================================
# Phase 48: Lockup Cell Insertion, SI/SO Pipelining & Serial Shift Simulation
# =============================================================================


def _resolve_lockup_cell(
    reg: CellLibraryRegistry | None,
    lockup_cell_type: str,
) -> tuple[str, str, str, str]:
    """Return ``(cell_name, d_pin, clk_or_en_pin, q_pin)`` for latch or flop lockups."""
    want_flop = lockup_cell_type.strip().lower() == "flop"
    alias = "lockup_flop" if want_flop else "lockup_latch"
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell(alias)
            ins = [p for p in cdef.pins.values() if p.direction == PinDirection.INPUT]
            outs = [p for p in cdef.pins.values() if p.direction == PinDirection.OUTPUT]
            clk_p = next(
                (p.name for p in ins if p.is_clock or p.name.upper() in ("CK", "CLK", "CP", "EN", "G")),
                ins[-1].name if len(ins) >= 2 else (ins[0].name if ins else "EN"),
            )
            d_p = next(
                (p.name for p in ins if p.name != clk_p and not p.is_clock),
                ins[0].name if ins else "D",
            )
            q_p = next((p.name for p in outs if p.name.upper() in ("Q", "SO")), outs[0].name if outs else "Q")
            return cdef.name, d_p, clk_p, q_p
        except Exception:
            pass
    return ("GEN_LOCKUP_F", "D", "CK", "Q") if want_flop else ("GEN_LOCKUP_L", "D", "EN", "Q")


def _resolve_pipeline_flop_cell(
    reg: CellLibraryRegistry | None,
    pipeline_type: str,
) -> tuple[str, str, str, str]:
    """Return ``(cell_name, d_pin, clk_pin, q_pin)`` for an SI/SO pipeline register."""
    want_fall = pipeline_type.strip().lower() == "negedge"
    if reg is not None and reg.cell_count > 0:
        candidates = reg.find_cells_by_role(CellRole.DFF)
        for cdef in candidates:
            ins = [p for p in cdef.pins.values() if p.direction == PinDirection.INPUT]
            if any(p.is_async_set or p.is_async_reset for p in ins):
                continue
            clk_p = next((p for p in ins if p.is_clock or p.name.upper() in ("CK", "CLK", "CP", "CKN")), None)
            if clk_p is None:
                continue
            edge_attr = str(
                clk_p.attr_dict().get("clock_edge")
                or (cdef.attributes.get("ff", {}) if isinstance(cdef.attributes.get("ff"), Mapping) else {}).get(
                    "clock_edge", ""
                )
            ).lower()
            is_fall = edge_attr in ("fall", "negedge") or cdef.name.upper().endswith("_N")
            if is_fall == want_fall:
                d_p = next((p.name for p in ins if p is not clk_p), "D")
                outs = [p for p in cdef.pins.values() if p.direction == PinDirection.OUTPUT]
                q_p = next((p.name for p in outs if p.name.upper() == "Q"), outs[0].name if outs else "Q")
                return cdef.name, d_p, clk_p.name, q_p
    return ("GEN_DFF_N", "D", "CKN", "Q") if want_fall else ("GEN_DFF", "D", "CK", "Q")


def _unique_chain_hop_groups(
    ch: VirtualChainSpec,
    endpoints: Mapping[str, _Endpoint],
) -> list[tuple[_Endpoint, list[VirtualChainElement]]]:
    """Preserve ordered chain hops along with all planned elements per hop."""
    groups: dict[str, tuple[_Endpoint, list[VirtualChainElement]]] = {}
    order: list[str] = []
    for el in ch.elements:
        k = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
        if k not in endpoints:
            continue
        if k not in groups:
            groups[k] = (endpoints[k], [el])
            order.append(k)
        else:
            groups[k][1].append(el)
    return [groups[k] for k in order]


def _endpoint_clock_ref(
    design: DesignIR,
    ep: _Endpoint,
    el: VirtualChainElement,
    seg_map: Mapping[str, ScanSegmentSpec],
    cell_registry: CellLibraryRegistry | None,
) -> tuple[ModuleDef, tuple[BitRef, ...] | None, str]:
    """Resolve ``(clock_module, clock_bitref, clock_name)`` for a launch endpoint."""
    top_mod = design.get_top_module()
    if not ep.is_segment and ep.inst is not None:
        cdef = cell_registry.get_cell(ep.inst.cell_or_module) if cell_registry else None
        ck_pin = None
        if cdef is not None:
            ck_pin = next((p.name for p in cdef.pins.values() if p.is_clock), None)
        if ck_pin is None:
            ck_pin = next(
                (pn for pn in ep.inst.connections if pn.upper() in ("CK", "CLK", "CP", "CKN")),
                None,
            )
        if ck_pin and ep.inst.connections.get(ck_pin):
            return ep.mod, ep.inst.connections[ck_pin], el.clock_domain

    if ep.is_segment and ep.inst is not None:
        seg = seg_map.get(ep.key.removeprefix("seg:"))
        clk_tok = (seg.clock_domain if seg and seg.clock_domain else el.clock_domain) or ""
        for pn, refs in ep.inst.connections.items():
            if refs and (pn.upper() in ("CK", "CLK", "CP", "CKN") or (clk_tok and pn == clk_tok)):
                return ep.mod, refs, clk_tok or pn

    clk_name = el.clock_domain if el.clock_domain and el.clock_domain != "<default>" else ""
    if clk_name and clk_name in top_mod.ports:
        return top_mod, (BitRef(net_name=clk_name),), clk_name
    clks = list(design.attributes.get("clocks", {}).keys())
    if clks:
        fallback = clk_name or clks[0]
        return top_mod, (BitRef(net_name=fallback),), fallback
    return top_mod, (BitRef(net_name=clk_name),) if clk_name else None, clk_name


def _need_lockup_between(
    src_el: VirtualChainElement,
    dst_el: VirtualChainElement,
    lockup_opts: LockupOptions,
) -> bool:
    """Return True if a lockup element is required between ``src_el`` and ``dst_el``."""
    if not lockup_opts.insert_lockups:
        return False
    dom_cross = lockup_opts.clock_domain_lockup and bool(
        src_el.clock_domain
        and dst_el.clock_domain
        and src_el.clock_domain != "<default>"
        and dst_el.clock_domain != "<default>"
        and src_el.clock_domain != dst_el.clock_domain
    )
    edge_cross = lockup_opts.edge_lockup and (
        src_el.clock_edge == "posedge" and dst_el.clock_edge == "negedge"
    )
    return bool(dom_cross or edge_cross)


def _alloc_unique_inst_and_net(
    mod: ModuleDef,
    prefix: str,
    idx: int,
) -> tuple[str, str, int]:
    """Allocate collision-free ``(inst_name, output_net_name, next_idx)`` inside ``mod``."""
    while True:
        inst_name = f"{prefix}_{idx}"
        net_name = f"{prefix}_{idx}_n"
        if inst_name not in mod.instances and net_name not in mod.nets:
            return inst_name, net_name, idx + 1
        idx += 1


def _resolve_local_clock_ref(
    *,
    design: DesignIR,
    target_mod: ModuleDef,
    clk_mod: ModuleDef,
    clk_ref: tuple[BitRef, ...] | None,
    clk_fallback: str,
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int]:
    """Ensure a valid clock ``BitRef`` inside ``target_mod`` for lockup/pipeline clocking."""
    if clk_ref is not None:
        if clk_mod is target_mod:
            return clk_ref, idx
        return _bridge_signal_across_hierarchy(
            design=design,
            src_mod=clk_mod,
            src_ref=clk_ref,
            dst_mod=target_mod,
            buf_cell=buf_cell,
            buf_in=buf_in,
            buf_out=buf_out,
            idx=idx,
        )
    clks = list(design.attributes.get("clocks", {}).keys())
    cname = clk_fallback if (clk_fallback and clk_fallback != "<default>") else (clks[0] if clks else "clk")
    local_clk = _ensure_signal_in_module(design, target_mod, cname)
    return (BitRef(net_name=local_clk),), idx


def _ensure_lockup_stage(
    *,
    design: DesignIR,
    launch_mod: ModuleDef,
    src_ref: tuple[BitRef, ...],
    clk_mod: ModuleDef,
    clk_ref: tuple[BitRef, ...] | None,
    clk_fallback: str,
    lockup_spec: tuple[str, str, str, str],
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    lockup_prefix: str,
    cache: dict[tuple[Any, ...], tuple[ModuleDef, tuple[BitRef, ...]]],
    idx: int,
) -> tuple[ModuleDef, tuple[BitRef, ...], int, str | None]:
    """Instantiate (or reuse from cache) a lockup latch/flop clocked on launch clock."""
    lk_cell, d_pin, ck_pin, q_pin = lockup_spec
    src_key = (src_ref[0].net_name, src_ref[0].bit, src_ref[0].const_val) if src_ref else None
    clk_key = (
        (clk_ref[0].net_name, clk_ref[0].bit, clk_ref[0].const_val)
        if clk_ref
        else (clk_fallback, None, None)
    )
    cache_key = (launch_mod.name, src_key, clk_mod.name, clk_key, lk_cell)
    if cache_key in cache:
        cached_mod, cached_ref = cache[cache_key]
        return cached_mod, cached_ref, idx, None

    local_clk, idx = _resolve_local_clock_ref(
        design=design,
        target_mod=launch_mod,
        clk_mod=clk_mod,
        clk_ref=clk_ref,
        clk_fallback=clk_fallback,
        buf_cell=buf_cell,
        buf_in=buf_in,
        buf_out=buf_out,
        idx=idx,
    )
    # Include LOCKUP in prefix fallback only if custom prefix omitted? Keep prefix honored directly
    lk_inst, lk_net, idx = _alloc_unique_inst_and_net(launch_mod, lockup_prefix or "ts_lockup", idx)
    launch_mod.nets[lk_net] = Net(name=lk_net)
    q_ref = (BitRef(net_name=lk_net),)
    launch_mod.instances[lk_inst] = Instance(
        name=lk_inst,
        cell_or_module=lk_cell,
        connections={
            d_pin: src_ref,
            ck_pin: local_clk,
            q_pin: q_ref,
        },
    )
    cache[cache_key] = (launch_mod, q_ref)
    hier_name = lk_inst if launch_mod is design.get_top_module() else f"{launch_mod.name}/{lk_inst}"
    return launch_mod, q_ref, idx, hier_name


def _insert_pipeline_stages(
    *,
    design: DesignIR,
    target_mod: ModuleDef,
    src_mod: ModuleDef,
    src_ref: tuple[BitRef, ...],
    clk_mod: ModuleDef,
    clk_ref: tuple[BitRef, ...] | None,
    stage_count: int,
    pipe_spec: tuple[str, str, str, str],
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    prefix: str,
    idx: int,
) -> tuple[ModuleDef, tuple[BitRef, ...], int, list[str]]:
    """Insert ``stage_count`` sequential pipeline flops inside ``target_mod``."""
    cur_ref, idx = _bridge_signal_across_hierarchy(
        design=design,
        src_mod=src_mod,
        src_ref=src_ref,
        dst_mod=target_mod,
        buf_cell=buf_cell,
        buf_in=buf_in,
        buf_out=buf_out,
        idx=idx,
    )
    local_clk, idx = _resolve_local_clock_ref(
        design=design,
        target_mod=target_mod,
        clk_mod=clk_mod,
        clk_ref=clk_ref,
        clk_fallback="",
        buf_cell=buf_cell,
        buf_in=buf_in,
        buf_out=buf_out,
        idx=idx,
    )
    pipe_cell, d_pin, ck_pin, q_pin = pipe_spec
    created: list[str] = []
    for _ in range(stage_count):
        p_inst, p_net, idx = _alloc_unique_inst_and_net(target_mod, prefix, idx)
        target_mod.nets[p_net] = Net(name=p_net)
        q_ref = (BitRef(net_name=p_net),)
        target_mod.instances[p_inst] = Instance(
            name=p_inst,
            cell_or_module=pipe_cell,
            connections={
                d_pin: cur_ref,
                ck_pin: local_clk,
                q_pin: q_ref,
            },
        )
        cur_ref = q_ref
        created.append(p_inst)
    return target_mod, cur_ref, idx, created


@dataclass(frozen=True, slots=True)
class HoldRaceViolation:
    """Timing/hold-race hazard detected during multi-phase serial shift simulation."""

    rule_id: str  # "HOLD_CLOCK_DOMAIN_RACE" | "HOLD_EDGE_SHOOT_THROUGH"
    cycle: int
    src_instance: str
    dst_instance: str
    src_clock: str | None
    dst_clock: str | None
    message: str


@dataclass(slots=True)
class SerialShiftResult:
    """Outcome of multi-phase cycle-accurate serial shift verification (M060)."""

    chain_name: str
    input_vector: str
    shifted_out: str
    observed_cycles: list[str]
    latency_cycles: int
    lockup_count: int
    hold_races: list[HoldRaceViolation] = field(default_factory=list)
    passed: bool = False


def _trace_chain_driver_seq(
    fm: FlatModel,
    start_gid: int | None,
    vals: Mapping[int, str],
) -> tuple[int | None, bool]:
    """Walk backward through sensitized combinational gates to the upstream seq cell.

    Returns ``(driver_seq_gid, crossed_lockup)`` when tracing from a seq D/SI pin.
    """
    if start_gid is None or start_gid < 0 or start_gid >= len(fm.gates):
        return None, False
    cur: int | None = start_gid
    seen: set[int] = set()
    while cur is not None and 0 <= cur < len(fm.gates) and cur not in seen:
        seen.add(cur)
        g = fm.gates[cur]
        if g.gate_type in (GateType.DFF, GateType.DLAT):
            return cur, False
        if g.gate_type in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX):
            return None, False
        if g.gate_type == GateType.MUX and len(g.fanins) >= 3:
            sv = vals.get(g.fanins[0], "X")
            cur = g.fanins[2] if sv == "1" else (g.fanins[1] if sv == "0" else None)
            continue
        if g.gate_type in (GateType.AND, GateType.NAND, GateType.OR, GateType.NOR) and g.fanins:
            non_ctrl = "1" if g.gate_type in (GateType.AND, GateType.NAND) else "0"
            cur = next((fi for fi in g.fanins if vals.get(fi) != non_ctrl), g.fanins[0])
            continue
        if g.fanins:
            cur = g.fanins[0]
            continue
        return None, False
    return None, False


def simulate_serial_shift(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    scan_modes: Mapping[str, ScanMode] | None = None,
    chain_name: str | None = None,
    vector: str = "10110010",
    tied_signals: Mapping[str, str] | None = None,
    check_hold_races: bool = True,
) -> SerialShiftResult:
    """Simulate serial shifting on ``flat_model`` with half-cycle latch/flop timing & hold checks."""
    tracer = ScanChainTracer()
    ctx = DrcContext(
        design=design,
        flat_model=flat_model,
        cell_registry=cell_registry,
        scan_modes=dict(scan_modes or {}),
        tied_signals=dict(tied_signals or {}),
    )
    tr_res = tracer.trace(ctx)
    if not tr_res.chain_reports:
        raise TessentCommandError("No traced scan chains available for shift simulation.", code="SIM-001")

    cname = chain_name or next(iter(sorted(tr_res.chain_reports.keys())))
    rep = tr_res.chain_reports.get(cname)
    if rep is None or not rep.trace_complete:
        raise TessentCommandError(
            f"Chain '{cname}' trace incomplete; cannot run serial shift simulation.",
            code="SIM-002",
        )

    si_gid = _resolve_gate_id(flat_model, rep.scan_in)
    so_gid = _resolve_gate_id(flat_model, rep.scan_out)
    assert si_gid is not None and so_gid is not None

    # Pre-resolve sequential metadata (clock domain, role/edge, upstream seq driver under shift constraints)
    shift_seed = dict(tr_res.shift_values)
    seq_meta: dict[int, tuple[int | None, str | None, bool, bool, int | None]] = {}
    all_seq = list(flat_model.dff_ids) + list(flat_model.dlat_ids)
    for sgid in all_seq:
        g = flat_model.gates[sgid]
        cdef = cell_registry.get_cell(g.cell_name) if (cell_registry and g.cell_name) else None
        d_gid, clk_gid, se_gid, si_pin_gid, _, _ = tracer._extract_seq_fanins(flat_model, g, cdef)
        din = si_pin_gid if (se_gid is not None and si_pin_gid is not None and shift_seed.get(se_gid) == "1") else d_gid
        clk_dom = tracer._resolve_clock_domain(flat_model, clk_gid) if clk_gid is not None else None
        is_lk = tracer._is_lockup_gate(ctx, g)
        is_latch = g.gate_type == GateType.DLAT
        drv_gid, _ = _trace_chain_driver_seq(flat_model, din, shift_seed)
        seq_meta[sgid] = (din, clk_dom, is_lk, is_latch, drv_gid)

    # Latency equals non-lockup sequential stages along the traced path
    non_lk_stages = [g for g in rep.traced_gate_ids if not tracer._is_lockup_gate(ctx, flat_model.gates[g])]
    latency = max(1, len(non_lk_stages))
    order = list(flat_model.topo_order) if flat_model.topo_order else list(range(len(flat_model.gates)))

    # Initialize sequential outputs to deterministic "0" before shifting; clear symbolic "S"
    state: dict[int, str] = {
        gid: ("0" if val == "S" else val) for gid, val in shift_seed.items()
    }
    for sgid in all_seq:
        state[sgid] = "0"

    def _prop_comb() -> None:
        for _ in range(2):
            for gid in order:
                gt = flat_model.gates[gid]
                if gt.gate_type in (GateType.PI, GateType.DFF, GateType.DLAT, GateType.RAM):
                    continue
                ins = [state.get(fi, "X") for fi in gt.fanins]
                state[gid] = _eval_4val_comb(gt, ins)

    def _sample_pin(pin_gid: int | None) -> str:
        if pin_gid is None or pin_gid < 0 or pin_gid >= len(flat_model.gates):
            return "X"
        return state.get(pin_gid, "X")

    hold_races: list[HoldRaceViolation] = []
    observed: list[str] = []
    total_cycles = len(vector) + latency - 1

    for cyc in range(total_cycles):
        in_bit = vector[cyc] if cyc < len(vector) else "0"
        state[si_gid] = in_bit
        _prop_comb()

        # 1. Rising edge phase: sample inputs of all posedge DFFs concurrently
        rise_next: dict[int, str] = {}
        updated_posedge: set[int] = set()
        for sgid in flat_model.dff_ids:
            g = flat_model.gates[sgid]
            din, clk_dom, is_lk, _, drv_gid = seq_meta[sgid]
            if g.clock_polarity < 0:
                continue
            val = _sample_pin(din)
            if check_hold_races and drv_gid is not None and drv_gid in seq_meta:
                _, drv_clk, drv_lk, _, _ = seq_meta[drv_gid]
                drv_gate = flat_model.gates[drv_gid]
                # Cross-clock posedge->posedge directly without lockup causes hold skew race
                if (
                    not drv_lk
                    and drv_gate.clock_polarity >= 0
                    and drv_clk
                    and clk_dom
                    and drv_clk != clk_dom
                ):
                    hold_races.append(
                        HoldRaceViolation(
                            rule_id="HOLD_CLOCK_DOMAIN_RACE",
                            cycle=cyc,
                            src_instance=drv_gate.hier_instance or drv_gate.name,
                            dst_instance=g.hier_instance or g.name,
                            src_clock=drv_clk,
                            dst_clock=clk_dom,
                            message=(
                                f"Cycle {cyc}: direct posedge launch '{drv_gate.hier_instance}' ({drv_clk}) "
                                f"-> '{g.hier_instance}' ({clk_dom}) without lockup suffers hold skew race."
                            ),
                        )
                    )
                    val = "X"
            rise_next[sgid] = val
            updated_posedge.add(sgid)

        for sgid, nval in rise_next.items():
            state[sgid] = nval
        _prop_comb()

        # 2. Falling edge phase: sample negedge DFFs BEFORE opening !EN transparent lockup latches
        fall_next: dict[int, str] = {}
        for sgid in flat_model.dff_ids:
            g = flat_model.gates[sgid]
            if g.clock_polarity >= 0:
                continue
            din, clk_dom, is_lk, _, drv_gid = seq_meta[sgid]
            val = _sample_pin(din)
            if check_hold_races and not is_lk and drv_gid is not None and drv_gid in seq_meta:
                drv_gate = flat_model.gates[drv_gid]
                _, drv_clk, drv_lk, _, _ = seq_meta[drv_gid]
                if not drv_lk and drv_gid in updated_posedge:
                    hold_races.append(
                        HoldRaceViolation(
                            rule_id="HOLD_EDGE_SHOOT_THROUGH",
                            cycle=cyc,
                            src_instance=drv_gate.hier_instance or drv_gate.name,
                            dst_instance=g.hier_instance or g.name,
                            src_clock=drv_clk,
                            dst_clock=clk_dom,
                            message=(
                                f"Cycle {cyc}: posedge->negedge path '{drv_gate.hier_instance}' "
                                f"-> '{g.hier_instance}' shoots through in the same cycle without lockup."
                            ),
                        )
                    )
                elif not drv_lk and drv_gate.clock_polarity < 0 and drv_clk and clk_dom and drv_clk != clk_dom:
                    hold_races.append(
                        HoldRaceViolation(
                            rule_id="HOLD_CLOCK_DOMAIN_RACE",
                            cycle=cyc,
                            src_instance=drv_gate.hier_instance or drv_gate.name,
                            dst_instance=g.hier_instance or g.name,
                            src_clock=drv_clk,
                            dst_clock=clk_dom,
                            message=(
                                f"Cycle {cyc}: direct negedge launch '{drv_gate.hier_instance}' ({drv_clk}) "
                                f"-> '{g.hier_instance}' ({clk_dom}) without lockup suffers hold skew race."
                            ),
                        )
                    )
                    val = "X"
            fall_next[sgid] = val

        for sgid, nval in fall_next.items():
            state[sgid] = nval
        _prop_comb()

        # 3. Low phase (!EN): active-low lockup latches become transparent after negedge
        latch_next: dict[int, str] = {}
        for sgid in flat_model.dlat_ids:
            din, _, is_lk, _, _ = seq_meta[sgid]
            if is_lk:
                latch_next[sgid] = _sample_pin(din)
        for sgid, nval in latch_next.items():
            state[sgid] = nval
        _prop_comb()

        observed.append(state.get(so_gid, "X"))

    shifted_out = "".join(observed[latency - 1 : latency - 1 + len(vector)])
    return SerialShiftResult(
        chain_name=cname,
        input_vector=vector,
        shifted_out=shifted_out,
        observed_cycles=observed,
        latency_cycles=latency,
        lockup_count=rep.lockup_count,
        hold_races=hold_races,
        passed=(shifted_out == vector and len(hold_races) == 0),
    )


def insert_scan_chains(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None,
    scan_modes: dict[str, ScanMode],
    planner: ScanChainPlanner | None = None,
    segments: Mapping[str, ScanSegmentSpec] | None = None,
    si_connections: Sequence[str] = (),
    so_connections: Sequence[str] = (),
) -> ScanInsertionResult:
    """Convenience entry point to replace FFs with SDFFs and stitch scan chains."""
    return ScanInserter().insert(
        design,
        flat_model,
        cell_registry=cell_registry,
        planner=planner or ScanChainPlanner(),
        scan_modes=scan_modes,
        segments=segments,
        si_connections=si_connections,
        so_connections=so_connections,
    )


# =============================================================================
# Phase 49: ATPG Setup, .tcd, .testproc & Scan Setup Emission (write_atpg_setup)
# =============================================================================


@dataclass(slots=True)
class AtpgSetupBundle:
    """Collateral artifacts emitted by ``write_atpg_setup`` (Phase 49 / M061)."""

    base_path: str
    design_name: str
    modes: tuple[str, ...]
    default_mode: str
    dofile_path: Path
    testproc_path: Path
    tcd_path: Path
    verify_dofile_path: Path
    scandef_path: Path | None = None
    verilog_path: Path | None = None
    mode_testprocs: dict[str, Path] = field(default_factory=dict)

    def generated_files(self) -> tuple[Path, ...]:
        out: list[Path] = [
            self.dofile_path,
            self.testproc_path,
            self.tcd_path,
            self.verify_dofile_path,
        ]
        for mtp in self.mode_testprocs.values():
            if mtp not in out:
                out.append(mtp)
        if self.scandef_path is not None:
            out.append(self.scandef_path)
        if self.verilog_path is not None:
            out.append(self.verilog_path)
        return tuple(out)

    def format_summary(self) -> str:
        return (
            f"write_atpg_setup: core={self.design_name} default_mode={self.default_mode} "
            f"modes={','.join(self.modes)} files={len(self.generated_files())} "
            f"({self.dofile_path.name}, {self.testproc_path.name}, {self.tcd_path.name})"
        )


def _check_overwrite_targets(paths: Sequence[Path], *, replace: bool) -> None:
    if replace:
        return
    for p in paths:
        if p.exists():
            raise TessentCommandError(
                f"Output file already exists: '{p}'. Pass -replace to overwrite.",
                code="CMD-017",
            )


def _render_tessent_scan_setup_dofile(
    *,
    design_name: str,
    default_mode: str,
    tcd_path: Path,
    mode_testprocs: Mapping[str, Path],
    scan_modes: Mapping[str, ScanMode],
    verilog_path: Path | None = None,
    dft_signals: Mapping[str, Any] | None = None,
) -> str:
    tcd_posix = tcd_path.as_posix()
    lines: list[str] = [
        f"// ATPG Setup Dofile for '{design_name}' (Generated by Agent MAMA Phase 49)",
        "",
        f"proc tessent_scan_setup {{{{mode {default_mode}}}}} {{",
        '    if {[get_context] ne "patterns -scan"} {',
        "        set_context patterns -scan -force",
        "    } else {",
        "        set_system_mode setup -force",
        "    }",
        "    delete_scan_mode",
        "    delete_core_descriptions",
        f'    read_core_descriptions "{tcd_posix}"',
        "    delete_tied_signals",
    ]
    ordered_modes = list(mode_testprocs.keys())
    if len(ordered_modes) == 1:
        m = ordered_modes[0]
        tp_posix = mode_testprocs[m].as_posix()
        lines.append(f'    read_procfile "{tp_posix}"')
        sm = scan_modes.get(m)
        if sm:
            for pin, pol in sorted(sm.mode_enable.items()):
                lines.append(f"    add_tied_signals {pol} {pin}")
    else:
        for idx, m in enumerate(ordered_modes):
            header = f'    if {{$mode eq "{m}"}} {{' if idx == 0 else f'    }} elseif {{$mode eq "{m}"}} {{'
            tp_posix = mode_testprocs[m].as_posix()
            lines.append(header)
            lines.append(f'        read_procfile "{tp_posix}"')
            sm = scan_modes.get(m)
            if sm:
                for pin, pol in sorted(sm.mode_enable.items()):
                    lines.append(f"        add_tied_signals {pol} {pin}")
        lines.append("    }")
    lines.extend(
        [
            f"    import_scan_mode $mode -core {design_name}",
        ]
    )
    if isinstance(dft_signals, Mapping):
        for _sig_name, meta in sorted(dft_signals.items()):
            if isinstance(meta, Mapping) and meta.get("signal_type") == "test_mode":
                pname = str(meta.get("port_name") or _sig_name)
                pol = str(meta.get("active_polarity") or "1")
                lines.append(f"    add_tied_signals {pol} {pname}")
    lines.extend(
        [
            "}",
            "",
        ]
    )
    if verilog_path is not None:
        lines.append(f"// Netlist reference: {verilog_path.as_posix()}")
    lines.append(f"tessent_scan_setup {default_mode}")
    return "\n".join(lines) + "\n"


def _render_multimode_verify_dofile(
    *,
    design_name: str,
    dofile_path: Path,
    modes: Sequence[str],
) -> str:
    dofile_posix = dofile_path.as_posix()
    mode_list = " ".join(modes)
    lines: list[str] = [
        f"// Multi-Mode Verification Dofile for '{design_name}' (Generated by Agent MAMA Phase 49)",
        f'dofile "{dofile_posix}"',
        f"foreach m {{{mode_list}}} {{",
        "    tessent_scan_setup $m",
        "    set_system_mode analysis -ignore_errors",
        "    verify_scan_chains",
        "}",
    ]
    return "\n".join(lines) + "\n"


def generate_atpg_setup(
    design: DesignIR,
    *,
    base_path: str | Path,
    scan_modes: Mapping[str, ScanMode],
    flat_model: FlatModel | None = None,
    cell_registry: CellLibraryRegistry | None = None,
    mode_name: str | None = None,
    design_id: str = "gate",
    replace: bool = False,
    emit_scandef: bool = False,
    emit_verilog: bool = False,
) -> AtpgSetupBundle:
    """Emit ``<base>.dofile``, ``<base>.testproc``, ``<base>.tcd``, and verification scripts."""
    base_str = str(base_path)
    base_p = Path(base_str)
    parent_dir = base_p.parent
    stem = base_p.name

    all_modes = tuple(scan_modes.keys()) if scan_modes else ("internal",)
    if mode_name is not None:
        if mode_name not in all_modes:
            raise TessentCommandError(
                f"Unknown scan mode '{mode_name}' for write_atpg_setup; available: {list(all_modes)}.",
                code="CMD-005",
            )
        target_modes: tuple[str, ...] = (mode_name,)
        default_mode = mode_name
    else:
        target_modes = all_modes
        default_mode = target_modes[0]

    dofile_path = parent_dir / f"{stem}.dofile"
    testproc_path = parent_dir / f"{stem}.testproc"
    tcd_path = parent_dir / f"{stem}.tcd"
    verify_path = parent_dir / f"{stem}_verify.dofile"
    scandef_path = (parent_dir / f"{stem}.scandef") if emit_scandef else None
    verilog_path = (parent_dir / f"{stem}.vg") if emit_verilog else None

    mode_testprocs: dict[str, Path] = {}
    if len(target_modes) == 1:
        mode_testprocs[target_modes[0]] = testproc_path
    else:
        for m in target_modes:
            mode_testprocs[m] = (
                testproc_path if m == default_mode else (parent_dir / f"{stem}_{m}.testproc")
            )

    planned_paths: list[Path] = [dofile_path, testproc_path, tcd_path, verify_path]
    for p in mode_testprocs.values():
        if p not in planned_paths:
            planned_paths.append(p)
    if scandef_path is not None:
        planned_paths.append(scandef_path)
    if verilog_path is not None:
        planned_paths.append(verilog_path)
    _check_overwrite_targets(planned_paths, replace=replace)

    parent_dir.mkdir(parents=True, exist_ok=True)

    # 1. Extract and write canonical Ch. 11 .tcd
    tcd_mgr = TcdManager()
    selected_modes = {m: scan_modes[m] for m in target_modes if m in scan_modes}
    core = tcd_mgr.extract_from_design(
        design,
        scan_modes=selected_modes or scan_modes,
        design_id=design_id,
    )
    tcd_mgr.write_core_description(tcd_path, replace=True)

    # 2. Write primary & per-mode .testproc files
    for m, tp_dest in mode_testprocs.items():
        m_modes = {m: scan_modes[m]} if m in scan_modes else selected_modes
        pdoc = generate_procfile_from_design(design, scan_modes=m_modes, core=core)
        tp_dest.write_text(format_procfile(pdoc), encoding="utf-8")

    # 3. Optional .scandef and .vg collateral
    if scandef_path is not None:
        ScanDefManager().write_scan_order(
            scandef_path,
            design=design,
            scan_modes=selected_modes or scan_modes,
            flat_model=flat_model,
            order_mode="ordered",
            replace=True,
        )
    if verilog_path is not None:
        v_txt = decompile_design(
            design,
            options=WriteDesignOptions(banner=f"ATPG handoff netlist for {design.top_module}"),
            cell_registry=cell_registry,
        )
        verilog_path.write_text(v_txt, encoding="utf-8")

    # 4. Write <base>.dofile & <base>_verify.dofile
    dofile_txt = _render_tessent_scan_setup_dofile(
        design_name=design.top_module,
        default_mode=default_mode,
        tcd_path=tcd_path,
        mode_testprocs=mode_testprocs,
        scan_modes=scan_modes,
        verilog_path=verilog_path,
        dft_signals=design.attributes.get("dft_signals"),
    )
    dofile_path.write_text(dofile_txt, encoding="utf-8")

    verify_txt = _render_multimode_verify_dofile(
        design_name=design.top_module,
        dofile_path=dofile_path,
        modes=target_modes,
    )
    verify_path.write_text(verify_txt, encoding="utf-8")

    return AtpgSetupBundle(
        base_path=base_str,
        design_name=design.top_module,
        modes=target_modes,
        default_mode=default_mode,
        dofile_path=dofile_path,
        testproc_path=testproc_path,
        tcd_path=tcd_path,
        verify_dofile_path=verify_path,
        scandef_path=scandef_path,
        verilog_path=verilog_path,
        mode_testprocs=mode_testprocs,
    )


def render_scan_setup_script(
    design: DesignIR,
    *,
    planner: ScanChainPlanner,
    scan_modes: Mapping[str, ScanMode],
    segments: Mapping[str, ScanSegmentSpec] = (),
    mode_name: str | None = None,
) -> str:
    """Render standalone replayable scan setup Tcl script (``write_scan_setup``)."""
    lines: list[str] = [
        f"// Scan Setup Script for '{design.top_module}' (Generated by Agent MAMA Phase 49)",
        "set_context dft -scan",
    ]
    clks = design.attributes.get("clocks")
    if isinstance(clks, Mapping):
        for cname, meta in sorted(clks.items()):
            md = meta if isinstance(meta, Mapping) else {}
            off = str(md.get("off_state", "0"))
            per = md.get("period", 100.0)
            lines.append(f"add_clocks {off} {cname} -period {per} -shift -capture")

    rsts = design.attributes.get("async_reset_signals")
    if isinstance(rsts, Mapping):
        for rname, rmeta in sorted(rsts.items()):
            off = str(rmeta.get("off_state", "0")) if isinstance(rmeta, Mapping) else "0"
            lines.append(f"add_async_reset_signals {off} {rname}")

    se = planner.scan_enable
    lines.append(f"set_scan_enable {se.signal_name} -polarity {se.active_polarity}")
    sig = planner.signal_templates
    lines.append(
        f"set_scan_signals -scan_in {sig.scan_in_prefix} -scan_out {sig.scan_out_prefix} "
        f"-lockup {sig.lockup_prefix} -clock {sig.clock_prefix}"
    )
    lk = planner.lockup_options
    lines.append(
        f"set_lockup_options -insert {'on' if lk.insert_lockups else 'off'} "
        f"-cell_type {lk.lockup_cell_type} -clock_domain {'on' if lk.clock_domain_lockup else 'off'} "
        f"-edge {'on' if lk.edge_lockup else 'off'}"
    )
    sp = planner.si_pipelining
    lines.append(
        f"set_si_pipelining -si_stages {sp.si_stages} -so_stages {sp.so_stages} "
        f"-pipeline_type {sp.pipeline_type}"
    )
    opt = planner.options
    opt_parts = [f"-clock_edge_policy {opt.clock_edge_policy}"]
    if opt.chain_count is not None:
        opt_parts.append(f"-chain_count {opt.chain_count}")
    if opt.chain_length is not None:
        opt_parts.append(f"-chain_length {opt.chain_length}")
    lines.append("set_scan_insertion_options " + " ".join(opt_parts))

    if isinstance(segments, Mapping):
        for sname, sspec in sorted(segments.items()):
            se_p = f" -scan_enable {sspec.scan_enable}" if sspec.scan_enable else ""
            clk_p = f" -clock {sspec.clock_domain}" if sspec.clock_domain else ""
            len_p = f" -length {sspec.expected_length}" if sspec.expected_length else ""
            lines.append(
                f"add_scan_segments {{{sname}}} -scan_in {{{sspec.scan_in}}} -scan_out {{{sspec.scan_out}}}{se_p}{clk_p}{len_p}"
            )

    for mname, sm in sorted(scan_modes.items()):
        if mode_name and mname != mode_name:
            continue
        kind_flag = "-internal" if sm.is_internal else "-external"
        en_flags = ""
        if sm.mode_enable:
            ep, ev = next(iter(sm.mode_enable.items()))
            en_flags = f" -enable_pin {ep} -enable_polarity {ev}"
        fams = " ".join(sm.chain_families)
        lines.append(f"add_scan_mode {mname} {kind_flag}{en_flags} -chain_families {{{fams}}}")
        for ch in sm.chains:
            se_opt = f" -scan_enable {ch.scan_enable}" if ch.scan_enable else ""
            lines.append(
                f"add_scan_chains {{{ch.name}}} -scan_in {{{ch.scan_in}}} -scan_out {{{ch.scan_out}}}{se_opt}"
            )

    return "\n".join(lines) + "\n"


def format_traced_scan_volume_report(
    *,
    design_name: str,
    total_scannable: int,
    total_non_scannable: int,
    chain_reports: Mapping[str, Any],
    pattern_count: int = 100,
) -> str:
    """Format Tessent-style scan volume metrics from traced scan chains (post-insertion / ATPG)."""
    total_chains = len(chain_reports)
    if not total_chains:
        return "// Scan Volume: 0 planned/traced scan cells."
    lengths = [len(rep.traced_gate_ids) for rep in chain_reports.values()]
    max_len = max(lengths, default=0)
    min_len = min(lengths, default=0)
    total_cells = sum(lengths)
    total_lockups = sum(int(getattr(rep, "lockup_count", 0)) for rep in chain_reports.values())
    total_shift_cycles = max_len * max(1, pattern_count)
    return (
        f"// Scan Volume Report (traced, design={design_name}):\n"
        f"  chains={total_chains} total_scan_cells={total_cells} non_scan={total_non_scannable}\n"
        f"  max_chain_length={max_len} min_chain_length={min_len} "
        f"predicted_lockups={total_lockups}\n"
        f"  est_shift_cycles_per_pattern={max_len} est_total_cycles({pattern_count}_pats)={total_shift_cycles}"
    )
