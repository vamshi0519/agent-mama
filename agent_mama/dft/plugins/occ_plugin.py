"""On-Chip Clock Controller (OCC) Plugin & At-Speed Clock Control Engine (Phase 73, M093).

Implements:
- ``DftSpecification/OCC`` controller synthesis for ``standard``, ``synchronous``,
  and ``mini`` OCC topologies (flattenable gate-level clock-chopper sub-modules
  using standard ``GEN_DFF``/``GEN_SDFF``/``GEN_ICG``/``GEN_MUX2`` primitives plus
  companion Verilog RTL emission).
- ``Core/Scan`` (``module_type: occ``) ``.tcd`` generation and TSDB container
  persistence under ``tsdb_outdir/instruments/<design>_<id>_occ.instrument/``.
- Shell commands: ``add_clock_controller``, ``delete_clock_controller``,
  ``report_clock_controllers``, ``set_clock_controller_pins``,
  ``set_occ_options``, ``get_occ_options``, ``insert_occ``, ``report_occ_tcd``,
  and ``verify_occ_connections``.
- Structural & timing connectivity DRC rules (``R18``, ``R19``, ``R27``, ``R28``).

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import json
from typing import Any, Sequence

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
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
)
from agent_mama.core.tcd_engine import (
    TcdClockOutSpec,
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

OCC_STYLES = ("standard", "synchronous", "mini")


@dataclass(slots=True)
class OccOptions:
    """Global OCC synthesis defaults set via ``set_occ_options``."""

    style: str = "standard"
    pll_cycles: int = 2
    fast_period_ps: int = 2000
    slow_period_ps: int = 20000
    insert_bypass_mux: bool = True
    fast_capture_mode: bool = True

    def __post_init__(self) -> None:
        s = str(self.style).strip().lower()
        if s not in OCC_STYLES:
            raise ConstraintError(
                f"Unsupported OCC style '{self.style}'. Expected one of {OCC_STYLES}.",
                code="CONS-004",
            )
        self.style = s
        if self.pll_cycles < 1:
            raise ConstraintError("OCC pll_cycles must be >= 1.", code="CONS-004")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OccControllerSpec:
    """Definition of one clock controller domain added via ``add_clock_controller``."""

    controller_id: str
    style: str = "standard"
    target_clock: str = "clk"
    fast_clock: str = "fast_clk"
    slow_clock: str = "shift_clk"
    clock_out: str = ""
    scan_enable: str = "scan_en"
    test_mode: str = "occ_bypass"
    fast_capture_enable: str = "fast_capture_en"
    capture_trigger: str = "occ_cap_trig"
    pll_cycles: int = 2
    fast_period_ps: int = 2000
    slow_period_ps: int = 20000
    scan_enable_polarity: str = "active_high"
    test_mode_polarity: str = "active_high"

    def __post_init__(self) -> None:
        if not self.clock_out:
            self.clock_out = f"occ_clk_out_{self.controller_id}"
        self.style = str(self.style).strip().lower()
        if self.style not in OCC_STYLES:
            raise ConstraintError(
                f"Unsupported OCC style '{self.style}'. Expected one of {OCC_STYLES}.",
                code="CONS-004",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class OccInsertionResult:
    """Summary of inserted OCC controller instances, intercepted flops, and TCD."""

    design_name: str
    controllers: tuple[dict[str, Any], ...]
    inserted_modules: tuple[str, ...]
    inserted_instances: tuple[str, ...]
    intercepted_sinks: int
    tcd_core_name: str
    module_type: str = "occ"

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "controllers": list(self.controllers),
            "inserted_modules": list(self.inserted_modules),
            "inserted_instances": list(self.inserted_instances),
            "intercepted_sinks": self.intercepted_sinks,
            "tcd_core_name": self.tcd_core_name,
            "module_type": self.module_type,
        }


def _resolve_cell_names(cell_registry: CellLibraryRegistry | None) -> dict[str, str]:
    defaults = {
        "dff": "GEN_DFF",
        "sdff": "GEN_SDFF",
        "mux": "GEN_MUX2",
        "icg": "GEN_ICG",
        "and": "GEN_AND2",
        "or": "GEN_OR2",
        "inv": "GEN_INV",
        "buf": "GEN_BUF",
    }
    if cell_registry is None:
        return defaults
    for role_key in list(defaults.keys()):
        cdef = cell_registry.get_dft_cell(role_key)
        if cdef is None:
            matches = cell_registry.find_cells_by_role(role_key)
            cdef = matches[0] if matches else None
        if cdef is not None:
            defaults[role_key] = cdef.name
    return defaults


def _ensure_port(mod: ModuleDef, name: str, direction: PinDirection) -> str:
    if name not in mod.ports:
        mod.add_port(Port(name=name, direction=direction))
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _ensure_net(mod: ModuleDef, name: str) -> str:
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _is_sequential_inst(inst: Instance, cell_registry: CellLibraryRegistry | None) -> bool:
    if cell_registry is not None:
        cdef = cell_registry.get_cell(inst.cell_or_module)
        if cdef is not None:
            return cdef.is_sequential or cdef.role in (
                CellRole.DFF,
                CellRole.SDFF,
                CellRole.DLAT,
                CellRole.ICG,
                CellRole.LOCKUP_LATCH,
                CellRole.LOCKUP_FLOP,
            )
    up = inst.cell_or_module.upper()
    return any(tok in up for tok in ("DFF", "SDFF", "DLAT", "ICG", "LOCKUP"))


def _rewire_clock_sinks(
    mod: ModuleDef,
    *,
    old_clk_net: str,
    new_clk_net: str,
    skip_instance: str,
    cell_registry: CellLibraryRegistry | None,
) -> int:
    """Redirect downstream sequential clock inputs from ``old_clk_net`` onto ``new_clk_net``."""
    count = 0
    for inst in mod.instances.values():
        if inst.name == skip_instance:
            continue
        cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
        is_seq = _is_sequential_inst(inst, cell_registry)
        updated: dict[str, tuple[BitRef, ...]] = {}
        changed = False
        for pname, refs in inst.connections.items():
            is_clk_pin = False
            if cdef is not None and pname in cdef.pins:
                is_clk_pin = bool(cdef.pins[pname].is_clock)
            elif is_seq and pname.upper() in ("CK", "CKN", "CLK", "G"):
                is_clk_pin = True
            if is_clk_pin:
                new_refs = tuple(
                    BitRef(net_name=new_clk_net, bit=r.bit)
                    if (not r.is_constant and r.net_name == old_clk_net)
                    else r
                    for r in refs
                )
                if new_refs != refs:
                    changed = True
                    count += 1
                updated[pname] = new_refs
            else:
                updated[pname] = refs
        if changed:
            inst.connections = updated
    return count


def build_occ_module_netlist(
    spec: OccControllerSpec,
    *,
    module_name: str,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build a flattenable gate-level OCC chopper ``ModuleDef`` for ``standard``/``synchronous``/``mini``."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)

    for pname in (
        "fast_clk",
        "shift_clk",
        "scan_en",
        "occ_bypass",
        "fast_capture_en",
        "capture_trigger",
    ):
        _ensure_port(mod, pname, PinDirection.INPUT)
    _ensure_port(mod, "clk_out", PinDirection.OUTPUT)

    for nname in (
        "not_se",
        "cap_en_armed",
        "icg_en_pre",
        "icg_en",
        "gated_fast_clk",
        "trig_armed",
    ):
        _ensure_net(mod, nname)

    # Shift-to-capture arming / pulse counter flops depending on OCC architecture
    if spec.style == "mini":
        mod.add_instance(
            Instance(
                name="u_mini_arm_dff",
                cell_or_module=cells["dff"],
                is_leaf_cell=True,
                connections={
                    "D": (BitRef(net_name="fast_capture_en"),),
                    "CK": (BitRef(net_name="shift_clk"),),
                    "Q": (BitRef(net_name="cap_en_armed"),),
                },
            )
        )
    else:
        # Standard & Synchronous: multi-stage pll_cycles capture shift-register
        prev_q = "fast_capture_en"
        if spec.style == "synchronous":
            _ensure_net(mod, "cdc_sync_0")
            _ensure_net(mod, "cdc_sync_1")
            mod.add_instance(
                Instance(
                    name="u_cdc_sync_0",
                    cell_or_module=cells["dff"],
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name="capture_trigger"),),
                        "CK": (BitRef(net_name="fast_clk"),),
                        "Q": (BitRef(net_name="cdc_sync_0"),),
                    },
                )
            )
            mod.add_instance(
                Instance(
                    name="u_cdc_sync_1",
                    cell_or_module=cells["dff"],
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name="cdc_sync_0"),),
                        "CK": (BitRef(net_name="fast_clk"),),
                        "Q": (BitRef(net_name="cdc_sync_1"),),
                    },
                )
            )
            _ensure_net(mod, "arm_or_sync")
            mod.add_instance(
                Instance(
                    name="u_sync_or",
                    cell_or_module=cells["or"],
                    is_leaf_cell=True,
                    connections={
                        "A": (BitRef(net_name="cdc_sync_1"),),
                        "B": (BitRef(net_name="fast_capture_en"),),
                        "Y": (BitRef(net_name="arm_or_sync"),),
                    },
                )
            )
            prev_q = "arm_or_sync"

        sr_stages = max(2, spec.pll_cycles)
        for st in range(sr_stages):
            q_net = "cap_en_armed" if st == sr_stages - 1 else _ensure_net(mod, f"cap_sr_{st}")
            mod.add_instance(
                Instance(
                    name=f"u_cap_sr_{st}",
                    cell_or_module=cells["sdff"],
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name=prev_q),),
                        "SI": (BitRef(net_name=prev_q),),
                        "SE": (BitRef(net_name="scan_en"),),
                        "CK": (BitRef(net_name="shift_clk"),),
                        "Q": (BitRef(net_name=q_net),),
                    },
                )
            )
            prev_q = q_net

    # Enable gate: active during capture (scan_en == 0) when fast_capture_en or armed counter is high
    mod.add_instance(
        Instance(
            name="u_cap_arm_or",
            cell_or_module=cells["or"],
            is_leaf_cell=True,
            connections={
                "A": (BitRef(net_name="cap_en_armed"),),
                "B": (BitRef(net_name="fast_capture_en"),),
                "Y": (BitRef(net_name="icg_en_pre"),),
            },
        )
    )
    mod.add_instance(
        Instance(
            name="u_inv_se",
            cell_or_module=cells["inv"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="scan_en"),), "Y": (BitRef(net_name="not_se"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_icg_en_and",
            cell_or_module=cells["and"],
            is_leaf_cell=True,
            connections={
                "A": (BitRef(net_name="icg_en_pre"),),
                "B": (BitRef(net_name="not_se"),),
                "Y": (BitRef(net_name="icg_en"),),
            },
        )
    )

    # Integrated Clock Gater (fast clock chopper)
    mod.add_instance(
        Instance(
            name="u_occ_icg",
            cell_or_module=cells["icg"],
            is_leaf_cell=True,
            connections={
                "CK": (BitRef(net_name="fast_clk"),),
                "E": (BitRef(net_name="icg_en"),),
                "TE": (BitRef(net_name="occ_bypass"),),
                "ECK": (BitRef(net_name="gated_fast_clk"),),
            },
            attributes={"occ_chopper_cell": True, "occ_style": spec.style},
        )
    )

    # Scan-shift vs at-speed capture clock MUX: SE=1 -> shift_clk (B), SE=0 -> gated_fast_clk (A)
    mod.add_instance(
        Instance(
            name="u_occ_clk_mux",
            cell_or_module=cells["mux"],
            is_leaf_cell=True,
            connections={
                "A": (BitRef(net_name="gated_fast_clk"),),
                "B": (BitRef(net_name="shift_clk"),),
                "S": (BitRef(net_name="scan_en"),),
                "Y": (BitRef(net_name="clk_out"),),
            },
            attributes={"occ_mux_cell": True},
        )
    )
    return mod


def render_occ_rtl(spec: OccControllerSpec, *, module_name: str) -> str:
    """Emit synthesizable SystemVerilog/Verilog RTL description for one OCC controller."""
    cycles = max(1, spec.pll_cycles)
    return (
        f"// Agent MAMA Phase 73 On-Chip Clock Controller ({spec.style})\n"
        f"module {module_name} (\n"
        f"  input  wire fast_clk,\n"
        f"  input  wire shift_clk,\n"
        f"  input  wire scan_en,\n"
        f"  input  wire occ_bypass,\n"
        f"  input  wire fast_capture_en,\n"
        f"  input  wire capture_trigger,\n"
        f"  output wire clk_out\n"
        f");\n"
        f"  localparam int PLL_CYCLES = {cycles};\n"
        f"  reg [PLL_CYCLES-1:0] cap_sr;\n"
        f"  always @(posedge shift_clk) begin\n"
        f"    cap_sr <= {{cap_sr[PLL_CYCLES-2:0], fast_capture_en}};\n"
        f"  end\n"
        f"  wire cap_gate_en = ~scan_en & (fast_capture_en | cap_sr[PLL_CYCLES-1] | capture_trigger);\n"
        f"  wire gated_fast = fast_clk & (cap_gate_en | occ_bypass);\n"
        f"  assign clk_out = scan_en ? shift_clk : gated_fast;\n"
        f"endmodule\n"
    )


def build_occ_tcd_description(
    design_name: str,
    controllers: Sequence[OccControllerSpec],
    *,
    design_id: str = "gate",
    scan_modes: Sequence[ScanMode] = (),
) -> TcdCoreDescription:
    """Create ``Core(<design>)/Scan`` with ``module_type: occ`` and fast/slow clocks."""
    clocks: list[TcdClockSpec] = []
    clock_outs: list[TcdClockOutSpec] = []
    scan_ens: list[TcdScanEnSpec] = []
    seen_clk: set[str] = set()
    seen_se: set[str] = set()

    for ctrl in controllers:
        if ctrl.fast_clock not in seen_clk:
            clocks.append(
                TcdClockSpec(
                    pin=ctrl.fast_clock,
                    off_state="0",
                    period=round(ctrl.fast_period_ps / 1000.0, 3),
                )
            )
            seen_clk.add(ctrl.fast_clock)
        if ctrl.slow_clock not in seen_clk:
            clocks.append(
                TcdClockSpec(
                    pin=ctrl.slow_clock,
                    off_state="0",
                    period=round(ctrl.slow_period_ps / 1000.0, 3),
                )
            )
            seen_clk.add(ctrl.slow_clock)
        clock_outs.append(
            TcdClockOutSpec(pin=ctrl.clock_out, source_clock=ctrl.fast_clock)
        )
        if ctrl.scan_enable not in seen_se:
            scan_ens.append(TcdScanEnSpec(pin=ctrl.scan_enable, active_polarity=ctrl.scan_enable_polarity))
            seen_se.add(ctrl.scan_enable)

    tcd_modes: dict[str, TcdScanModeSpec] = {}
    for sm in scan_modes:
        tcd_modes[sm.name] = TcdScanModeSpec(
            mode_id=sm.name,
            mode_type="occ" if sm.is_internal else "external",
            mode_enables=[
                TcdModeEnSpec(pin=k, polarity="active_high" if v == "1" else "active_low")
                for k, v in sorted(sm.mode_enable.items())
            ],
            scan_enables=list(scan_ens),
            clocks=list(clocks),
            clock_outs=list(clock_outs),
            chains=[
                TcdScanChainSpec(
                    chain_id=ch.name,
                    scan_in_pin=ch.scan_in,
                    scan_out_pin=ch.scan_out,
                    length=max(1, ch.length),
                    scan_enable_pin=ch.scan_enable,
                    clock_pin=ch.clock_domain or (controllers[0].fast_clock if controllers else None),
                )
                for ch in sm.chains
            ],
        )

    return TcdCoreDescription(
        core_name=design_name,
        module_type="occ",
        design_info=TcdDesignInfo(
            design_name=design_name,
            design_id=design_id,
            top_module=design_name,
            extra_props={"occ_controllers": len(controllers)},
        ),
        clocks=clocks,
        clock_outs=clock_outs,
        scan_enables=scan_ens,
        scan_modes=tcd_modes,
    )


def insert_occ_on_design(
    design: DesignIR,
    controllers: Sequence[OccControllerSpec],
    *,
    cell_registry: CellLibraryRegistry | None = None,
    scan_modes: dict[str, ScanMode] | None = None,
    tcd_core_out: dict[str, TcdCoreDescription] | None = None,
    design_id: str = "gate",
) -> dict[str, Any]:
    """Instantiate OCC clock chopper sub-modules onto ``design`` and wire ``clk_out``."""
    top = design.get_top_module()
    if not controllers:
        raise ConstraintError("At least one OccControllerSpec is required for insert_occ.", code="CONS-004")

    inserted_mods: list[str] = []
    inserted_insts: list[str] = []
    total_sinks = 0
    ctrl_records: list[dict[str, Any]] = []

    for ctrl in controllers:
        mod_name = f"{top.name}_occ_{ctrl.controller_id}"
        inst_name = f"u_occ_{ctrl.controller_id}"

        occ_mod = build_occ_module_netlist(ctrl, module_name=mod_name, cell_registry=cell_registry)
        design.modules[mod_name] = occ_mod
        inserted_mods.append(mod_name)

        fast_port = _ensure_port(top, ctrl.fast_clock, PinDirection.INPUT)
        slow_port = _ensure_port(top, ctrl.slow_clock, PinDirection.INPUT)
        se_port = _ensure_port(top, ctrl.scan_enable, PinDirection.INPUT)
        bypass_port = _ensure_port(top, ctrl.test_mode, PinDirection.INPUT)
        fce_port = _ensure_port(top, ctrl.fast_capture_enable, PinDirection.INPUT)
        trig_port = _ensure_port(top, ctrl.capture_trigger, PinDirection.INPUT)
        clk_out_net = _ensure_net(top, ctrl.clock_out)

        if inst_name not in top.instances:
            top.add_instance(
                Instance(
                    name=inst_name,
                    cell_or_module=mod_name,
                    is_leaf_cell=False,
                    connections={
                        "fast_clk": (BitRef(net_name=fast_port),),
                        "shift_clk": (BitRef(net_name=slow_port),),
                        "scan_en": (BitRef(net_name=se_port),),
                        "occ_bypass": (BitRef(net_name=bypass_port),),
                        "fast_capture_en": (BitRef(net_name=fce_port),),
                        "capture_trigger": (BitRef(net_name=trig_port),),
                        "clk_out": (BitRef(net_name=clk_out_net),),
                    },
                    attributes={
                        "is_occ": True,
                        "occ_controller_id": ctrl.controller_id,
                        "occ_style": ctrl.style,
                        "target_clock": ctrl.target_clock,
                        "fast_clock": fast_port,
                        "slow_clock": slow_port,
                        "clock_out": clk_out_net,
                        "pll_cycles": ctrl.pll_cycles,
                        "fast_period_ps": ctrl.fast_period_ps,
                        "slow_period_ps": ctrl.slow_period_ps,
                        "scan_enable_polarity": ctrl.scan_enable_polarity,
                        "test_mode_polarity": ctrl.test_mode_polarity,
                    },
                )
            )
            inserted_insts.append(inst_name)

        sinks = _rewire_clock_sinks(
            top,
            old_clk_net=ctrl.target_clock,
            new_clk_net=clk_out_net,
            skip_instance=inst_name,
            cell_registry=cell_registry,
        )
        total_sinks += sinks
        ctrl_records.append(
            {
                **ctrl.to_dict(),
                "module_name": mod_name,
                "instance_name": inst_name,
                "intercepted_sinks": sinks,
            }
        )

    tcd_core = build_occ_tcd_description(
        top.name,
        controllers,
        design_id=design_id,
        scan_modes=tuple(scan_modes.values()) if scan_modes else (),
    )
    if tcd_core_out is not None:
        tcd_core_out[top.name] = tcd_core

    occ_meta = {
        "design_name": top.name,
        "controllers": ctrl_records,
        "inserted_modules": inserted_mods,
        "inserted_instances": inserted_insts,
        "intercepted_sinks": total_sinks,
        "module_type": "occ",
    }
    top.attributes["occ_metadata"] = occ_meta
    design.attributes["occ_metadata"] = occ_meta
    clks_attr = design.attributes.setdefault("clocks", {})
    for ctrl in controllers:
        if ctrl.fast_clock in top.ports:
            clks_attr[ctrl.fast_clock] = {
                "off_state": "0",
                "period": round(ctrl.fast_period_ps / 1000.0, 3),
                "is_occ": True,
            }
        if ctrl.slow_clock in top.ports:
            clks_attr.setdefault(
                ctrl.slow_clock,
                {"off_state": "0", "period": round(ctrl.slow_period_ps / 1000.0, 3)},
            )

    rtl_chunks = [render_occ_rtl(c, module_name=f"{top.name}_occ_{c.controller_id}") for c in controllers]
    res = OccInsertionResult(
        design_name=top.name,
        controllers=tuple(ctrl_records),
        inserted_modules=tuple(inserted_mods),
        inserted_instances=tuple(inserted_insts),
        intercepted_sinks=total_sinks,
        tcd_core_name=tcd_core.core_name,
    )
    return {
        "result": res,
        "tcd_core": tcd_core,
        "rtl_text": "\n".join(rtl_chunks),
        "metadata": occ_meta,
    }


def _net_downstream_reaches_seq(
    mod: ModuleDef,
    start_net: str,
    cell_registry: CellLibraryRegistry | None,
) -> bool:
    """BFS forward across combinational instances in ``mod`` to verify sequential CK reachability."""
    visited_nets: set[str] = {start_net}
    q: deque[str] = deque([start_net])
    while q:
        net = q.popleft()
        for inst in mod.instances.values():
            cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
            is_seq = _is_sequential_inst(inst, cell_registry)
            drives_clock_pin = False
            feeds_comb = False
            for pname, refs in inst.connections.items():
                is_out = (
                    cdef.pins[pname].direction == PinDirection.OUTPUT
                    if (cdef and pname in cdef.pins)
                    else pname.upper() in ("Y", "Z", "ZN", "Q", "QN", "ECK", "OUT", "CLK_OUT")
                )
                if is_out:
                    continue
                if any(not r.is_constant and r.net_name == net for r in refs):
                    is_ck = (
                        bool(cdef.pins[pname].is_clock)
                        if (cdef and pname in cdef.pins)
                        else pname.upper() in ("CK", "CKN", "CLK", "G")
                    )
                    if is_seq and is_ck:
                        drives_clock_pin = True
                    elif not is_seq:
                        feeds_comb = True
            if drives_clock_pin:
                return True
            if feeds_comb:
                for pname, refs in inst.connections.items():
                    is_out = (
                        cdef.pins[pname].direction == PinDirection.OUTPUT
                        if (cdef and pname in cdef.pins)
                        else pname.upper() in ("Y", "Z", "ZN", "OUT")
                    )
                    if is_out:
                        for r in refs:
                            if not r.is_constant and r.net_name not in visited_nets:
                                visited_nets.add(r.net_name)
                                q.append(r.net_name)
    return False


def evaluate_occ_r_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate OCC connectivity & polarity DRC checks (``R18``, ``R19``, ``R27``, ``R28``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    occ_insts = [inst for inst in top.instances.values() if inst.attributes.get("is_occ")]
    if not occ_insts:
        return findings

    # Gather defined clocks from DesignIR attributes and scan_modes
    known_clocks: set[str] = set()
    if isinstance(ctx.design.attributes.get("clocks"), dict):
        known_clocks.update(str(k) for k in ctx.design.attributes["clocks"].keys())
    known_clocks.update(str(k) for k in ctx.design.attributes.get("registered_clocks", ()))
    modes_iter = ctx.scan_modes.values() if isinstance(ctx.scan_modes, dict) else ctx.scan_modes
    for sm in modes_iter:
        for ch in getattr(sm, "chains", ()):
            if getattr(ch, "clock_domain", None):
                known_clocks.add(ch.clock_domain)

    tied_vals: dict[str, str] = {}
    tied_vals.update({k: str(v) for k, v in ctx.tied_signals.items()})
    tied_vals.update({k: str(v) for k, v in ctx.input_constraints.items()})

    for inst in occ_insts:
        # R18: fast clock input unconnected or tied constant
        fast_refs = inst.connections.get("fast_clk", ())
        fast_pin_name = str(inst.attributes.get("fast_clock") or "")
        fast_tied = False
        if not fast_refs:
            fast_tied = True
        else:
            for ref in fast_refs:
                if ref.is_constant or ref.net_name in ("0", "1", "1'b0", "1'b1"):
                    fast_tied = True
                elif ref.net_name not in top.nets and ref.net_name not in top.ports:
                    fast_tied = True
                elif tied_vals.get(ref.net_name) in ("0", "1"):
                    fast_tied = True
        if fast_tied:
            findings.append(
                DrcFindingSpec(
                    rule_id="R18",
                    message=f"OCC '{inst.name}' fast clock input '{fast_pin_name}' is unconnected or tied constant.",
                    hier_instance=inst.name,
                    hier_pin="fast_clk",
                    callout_fields={
                        "instance": inst.name,
                        "pin": fast_pin_name or "fast_clk",
                        "detail": "unconnected or constant fast clock",
                    },
                )
            )

        # R19: OCC slow shift clock missing add_clocks definition
        slow_refs = inst.connections.get("shift_clk", ())
        slow_pin_name = str(
            inst.attributes.get("slow_clock")
            or (slow_refs[0].net_name if slow_refs and not slow_refs[0].is_constant else "")
        )
        if not slow_pin_name or (known_clocks and slow_pin_name not in known_clocks):
            findings.append(
                DrcFindingSpec(
                    rule_id="R19",
                    message=f"OCC '{inst.name}' slow shift clock '{slow_pin_name}' lacks an add_clocks definition.",
                    hier_instance=inst.name,
                    hier_pin="shift_clk",
                    clock_name=slow_pin_name or None,
                    callout_fields={
                        "instance": inst.name,
                        "pin": slow_pin_name or "shift_clk",
                        "detail": "missing add_clocks definition",
                    },
                )
            )

        # R27: OCC clock chopper output fails to reach sequential clock pins
        out_refs = inst.connections.get("clk_out", ())
        out_net = out_refs[0].net_name if out_refs and not out_refs[0].is_constant else ""
        if not out_net or not _net_downstream_reaches_seq(top, out_net, ctx.cell_registry):
            findings.append(
                DrcFindingSpec(
                    rule_id="R27",
                    message=f"OCC '{inst.name}' clk_out net '{out_net}' does not reach any sequential clock pin.",
                    hier_instance=inst.name,
                    hier_pin="clk_out",
                    callout_fields={
                        "instance": inst.name,
                        "pin": out_net or "clk_out",
                        "detail": "no sequential CK sinks reachable",
                    },
                )
            )

        # R28: OCC scan_en / test_mode control polarities conflict
        se_pol = str(inst.attributes.get("scan_enable_polarity", "active_high")).lower()
        tm_pol = str(inst.attributes.get("test_mode_polarity", "active_high")).lower()
        bypass_refs = inst.connections.get("occ_bypass", ())
        se_refs = inst.connections.get("scan_en", ())
        same_net_opposite = False
        if bypass_refs and se_refs and not bypass_refs[0].is_constant and not se_refs[0].is_constant:
            if bypass_refs[0].net_name == se_refs[0].net_name:
                same_net_opposite = True
        bypass_pin_name = bypass_refs[0].net_name if bypass_refs and not bypass_refs[0].is_constant else ""
        forced_conflict = (
            bypass_pin_name
            and tied_vals.get(bypass_pin_name) == "1"
            and inst.attributes.get("fast_capture_active") is True
        )
        pol_conflict = bool(inst.attributes.get("polarity_conflict")) or (
            se_pol not in ("active_high", "active_low", "1", "0")
            or tm_pol not in ("active_high", "active_low", "1", "0")
        )
        if same_net_opposite or forced_conflict or pol_conflict:
            findings.append(
                DrcFindingSpec(
                    rule_id="R28",
                    message=f"OCC '{inst.name}' scan_en/test_mode control polarities conflict.",
                    hier_instance=inst.name,
                    hier_pin="occ_bypass",
                    callout_fields={
                        "instance": inst.name,
                        "pin": bypass_pin_name or "occ_bypass",
                        "detail": "conflicting scan_en / test_mode polarity or active bypass",
                    },
                )
            )

    return findings


class OccPlugin(DftPlugin):
    """Stage K Phase 73 On-Chip Clock Controller (``OCC``) Plugin."""

    plugin_id = "occ"
    spec_section = "OCC"
    instrument_type = "occ"
    priority = 30
    description = "Standard, Synchronous, and Mini-OCC clock chopper synthesis, TCD emission, and R18/R19/R27/R28 DRCs."

    def __init__(self) -> None:
        self.options = OccOptions()
        self.controllers: dict[str, OccControllerSpec] = {}
        self.last_insertion: OccInsertionResult | None = None
        self.last_tcd_core: TcdCoreDescription | None = None

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="OCC",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("type", "enum", enum_values=OCC_STYLES, default="standard"),
                    PropertySchema("pll_cycles", "int", min_value=1, default=2),
                    PropertySchema("fast_period_ps", "int", min_value=10, default=2000),
                    PropertySchema("slow_period_ps", "int", min_value=100, default=20000),
                    PropertySchema("fast_capture_mode", "bool", default=True),
                    PropertySchema("bypass_mux", "bool", default=True),
                ),
                description="DftSpecification/OCC On-Chip Clock Controller specification.",
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        occ_rules = (
            DrcRuleSpec(
                rule_id="R18",
                family="R",
                prefix="R",
                number=18,
                title="OCC fast clock input unconnected or tied constant",
                description="OCC fast clock input unconnected or tied constant.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="[R18] OCC fast clock input unconnected or tied constant at {instance} ({pin}): {detail}",
                remediation="Verify Core/Scan .tcd or set_clock_controller_pins.",
            ),
            DrcRuleSpec(
                rule_id="R19",
                family="R",
                prefix="R",
                number=19,
                title="OCC slow shift clock missing add_clocks definition",
                description="OCC slow shift clock missing add_clocks definition.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="[R19] OCC slow shift clock missing add_clocks definition at {instance} ({pin}): {detail}",
                remediation="Register slow shift clock with add_clocks before check_design_rules.",
            ),
            DrcRuleSpec(
                rule_id="R27",
                family="R",
                prefix="R",
                number=27,
                title="OCC clock chopper output fails to reach sequential clock pins",
                description="OCC clock chopper output fails to reach sequential clock pins.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="[R27] OCC clock chopper output fails to reach sequential clock pins at {instance} ({pin}): {detail}",
                remediation="Verify target_clock wiring and clock_out connectivity.",
            ),
            DrcRuleSpec(
                rule_id="R28",
                family="R",
                prefix="R",
                number=28,
                title="OCC scan_en / test_mode control polarities conflict",
                description="OCC scan_en / test_mode control polarities conflict.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -scan", "patterns -scan_retargeting", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="[R28] OCC scan_en / test_mode control polarities conflict at {instance} ({pin}): {detail}",
                remediation="Ensure scan_enable and occ_bypass signals do not share nets or conflict.",
            ),
        )
        return (PluginDrcSpec(family="R", evaluator=evaluate_occ_r_rules, rules=occ_rules),)

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        return (
            PluginCommandSpec(
                name="set_occ_options",
                handler=self._cmd_set_occ_options,
                category="occ",
                contexts=("dft -scan", "dft", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("-type", value_type="enum", enum_values=OCC_STYLES),
                    PluginSwitchDescriptor("-style", value_type="enum", enum_values=OCC_STYLES),
                    PluginSwitchDescriptor("-pll_cycles", value_type="int"),
                    PluginSwitchDescriptor("-fast_period_ps", value_type="int"),
                    PluginSwitchDescriptor("-slow_period_ps", value_type="int"),
                    PluginSwitchDescriptor("-fast_capture_mode", value_type="enum", enum_values=("on", "off")),
                ),
            ),
            PluginCommandSpec(
                name="get_occ_options",
                handler=self._cmd_get_occ_options,
                category="occ",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="add_clock_controller",
                handler=self._cmd_add_controller,
                category="occ",
                contexts=("dft -scan", "dft", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("id", positional=True, value_type="string"),
                    PluginSwitchDescriptor("-type", value_type="enum", enum_values=OCC_STYLES),
                    PluginSwitchDescriptor("-target_clock", value_type="string"),
                    PluginSwitchDescriptor("-fast_clock", value_type="string"),
                    PluginSwitchDescriptor("-slow_clock", value_type="string"),
                    PluginSwitchDescriptor("-scan_enable", value_type="string"),
                    PluginSwitchDescriptor("-test_mode", value_type="string"),
                    PluginSwitchDescriptor("-pll_cycles", value_type="int"),
                    PluginSwitchDescriptor("-fast_period_ps", value_type="int"),
                    PluginSwitchDescriptor("-slow_period_ps", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="delete_clock_controller",
                handler=self._cmd_delete_controller,
                category="occ",
                contexts=("dft -scan", "dft", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("id", positional=True, value_type="string"),
                    PluginSwitchDescriptor("-all", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="report_clock_controllers",
                handler=self._cmd_report_controllers,
                category="occ",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="set_clock_controller_pins",
                handler=self._cmd_set_controller_pins,
                category="occ",
                contexts=("dft -scan", "dft", "patterns -scan"),
                modes=("setup", "analysis", "insertion"),
                switches=(
                    PluginSwitchDescriptor("-controller", value_type="string"),
                    PluginSwitchDescriptor("-fast_clock", value_type="string"),
                    PluginSwitchDescriptor("-slow_clock", value_type="string"),
                    PluginSwitchDescriptor("-shift_clock", value_type="string"),
                    PluginSwitchDescriptor("-target_clock", value_type="string"),
                    PluginSwitchDescriptor("-clock_out", value_type="string"),
                    PluginSwitchDescriptor("-scan_enable", value_type="string"),
                    PluginSwitchDescriptor("-test_mode", value_type="string"),
                    PluginSwitchDescriptor("-fast_capture_enable", value_type="string"),
                    PluginSwitchDescriptor("-capture_trigger", value_type="string"),
                    PluginSwitchDescriptor("-scan_enable_polarity", value_type="string"),
                    PluginSwitchDescriptor("-test_mode_polarity", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="insert_occ",
                handler=self._cmd_insert_occ,
                category="occ",
                contexts=("dft -scan", "dft"),
                modes=("setup", "analysis", "insertion"),
                switches=(PluginSwitchDescriptor("-design_id", value_type="string"),),
            ),
            PluginCommandSpec(
                name="report_occ_tcd",
                handler=self._cmd_report_occ_tcd,
                category="occ",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-core", value_type="string"),),
            ),
            PluginCommandSpec(
                name="verify_occ_connections",
                handler=self._cmd_verify_occ,
                category="occ",
                contexts=("dft -scan", "dft", "patterns -scan"),
                modes=("setup", "analysis", "insertion"),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self.controllers and "occ" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="OCC")
        node.set_property("type", self.options.style)
        node.set_property("pll_cycles", self.options.pll_cycles)
        node.set_property("fast_period_ps", self.options.fast_period_ps)
        node.set_property("slow_period_ps", self.options.slow_period_ps)
        node.set_property("fast_capture_mode", self.options.fast_capture_mode)
        node.set_property("bypass_mux", self.options.insert_bypass_mux)
        return node

    def _default_controllers_for_context(self, ctx: PluginExecutionContext, style: str, pll_cycles: int, fast_ps: int, slow_ps: int) -> list[OccControllerSpec]:
        if self.controllers:
            out: list[OccControllerSpec] = []
            for c in self.controllers.values():
                out.append(c)
            return out
        # Auto-derive controller from primary design clock or scan chain domain
        top = ctx.design.get_top_module() if ctx.design else None
        clk_name = "clk"
        if ctx.design and ctx.design.attributes.get("registered_clocks"):
            clk_name = str(ctx.design.attributes["registered_clocks"][0])
        elif top and "clk" not in top.ports:
            for pname in top.ports:
                if "clk" in pname.lower():
                    clk_name = pname
                    break
        se_name = "scan_en"
        if top:
            for cand in ("ts_se", "scan_en", "se"):
                if cand in top.ports:
                    se_name = cand
                    break
        return [
            OccControllerSpec(
                controller_id="occ_0",
                style=style,
                target_clock=clk_name,
                fast_clock="fast_clk",
                slow_clock=clk_name,
                scan_enable=se_name,
                pll_cycles=pll_cycles,
                fast_period_ps=fast_ps,
                slow_period_ps=slow_ps,
            )
        ]

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("OccPlugin requires a loaded DesignIR.", code="CONS-004")

        eff_style = str(node.get_property("type", self.options.style)).lower()
        eff_cycles = int(node.get_property("pll_cycles", self.options.pll_cycles))
        eff_fast_ps = int(node.get_property("fast_period_ps", self.options.fast_period_ps))
        eff_slow_ps = int(node.get_property("slow_period_ps", self.options.slow_period_ps))

        ctrls = self._default_controllers_for_context(ctx, eff_style, eff_cycles, eff_fast_ps, eff_slow_ps)
        for c in ctrls:
            if not self.controllers:
                c.style = eff_style
                c.pll_cycles = eff_cycles
                c.fast_period_ps = eff_fast_ps
                c.slow_period_ps = eff_slow_ps
            self.controllers[c.controller_id] = c

        tcd_cores = ctx.tcd.cores if ctx.tcd is not None else {}
        bundle = insert_occ_on_design(
            ctx.design,
            ctrls,
            cell_registry=ctx.cell_registry,
            scan_modes=ctx.scan_modes,
            tcd_core_out=tcd_cores,
            design_id=ctx.design_id,
        )
        res: OccInsertionResult = bundle["result"]
        tcd_core: TcdCoreDescription = bundle["tcd_core"]
        self.last_insertion = res
        self.last_tcd_core = tcd_core
        styles_str = ",".join(dict.fromkeys(c.style for c in ctrls))

        tcd_text = format_config_trees([tcd_to_config_node(tcd_core)])
        files = {
            f"{tcd_core.core_name}_occ.tcd": tcd_text,
            f"{tcd_core.core_name}_occ.v": bundle["rtl_text"],
            "occ_metadata.json": json.dumps(bundle["metadata"], indent=2),
        }
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=(
                f"Inserted {len(ctrls)} OCC controller(s) ({styles_str}, pll_cycles={eff_cycles}, "
                f"intercepted_sinks={res.intercepted_sinks}) for '{res.design_name}'."
            ),
            created_files=files,
            tcd_data={"core_name": tcd_core.core_name, "module_type": tcd_core.module_type},
            metadata=bundle["metadata"],
            modified_design=True,
        )

    # ------------------------------------------------------------------
    # Shell handlers
    # ------------------------------------------------------------------

    def _cmd_set_occ_options(self, dispatcher: Any, parsed: Any) -> str:
        st = parsed.get("-type") or parsed.get("-style")
        if st is not None:
            val = str(st).strip().lower()
            if val not in OCC_STYLES:
                raise ConstraintError(f"Invalid OCC style '{st}'.", code="CONS-004")
            self.options.style = val
        if parsed.get("-pll_cycles") is not None:
            self.options.pll_cycles = int(parsed.get("-pll_cycles"))
        if parsed.get("-fast_period_ps") is not None:
            self.options.fast_period_ps = int(parsed.get("-fast_period_ps"))
        if parsed.get("-slow_period_ps") is not None:
            self.options.slow_period_ps = int(parsed.get("-slow_period_ps"))
        if parsed.get("-fast_capture_mode") is not None:
            self.options.fast_capture_mode = str(parsed.get("-fast_capture_mode")).lower() == "on"
        msg = (
            f"// Note: set_occ_options: type={self.options.style}, "
            f"pll_cycles={self.options.pll_cycles}, fast_period_ps={self.options.fast_period_ps}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_get_occ_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-json"):
            return json.dumps(self.options.to_dict(), sort_keys=True)
        o = self.options
        return (
            f"type {o.style} pll_cycles {o.pll_cycles} "
            f"fast_period_ps {o.fast_period_ps} slow_period_ps {o.slow_period_ps}"
        )

    def _cmd_add_controller(self, dispatcher: Any, parsed: Any) -> str:
        cid = str(parsed.get("id") or f"occ_{len(self.controllers)}")
        style = str(parsed.get("-type") or self.options.style).lower()
        target_clk = str(parsed.get("-target_clock") or "clk")
        fast_clk = str(parsed.get("-fast_clock") or "fast_clk")
        slow_clk = str(parsed.get("-slow_clock") or target_clk)
        se = str(parsed.get("-scan_enable") or "scan_en")
        tm = str(parsed.get("-test_mode") or "occ_bypass")
        cycles = int(parsed.get("-pll_cycles") or self.options.pll_cycles)
        fast_ps = int(parsed.get("-fast_period_ps") or self.options.fast_period_ps)
        slow_ps = int(parsed.get("-slow_period_ps") or self.options.slow_period_ps)

        ctrl = OccControllerSpec(
            controller_id=cid,
            style=style,
            target_clock=target_clk,
            fast_clock=fast_clk,
            slow_clock=slow_clk,
            scan_enable=se,
            test_mode=tm,
            pll_cycles=cycles,
            fast_period_ps=fast_ps,
            slow_period_ps=slow_ps,
        )
        self.controllers[cid] = ctrl
        # Register OCC clocks only for ports already present on top (avoids premature G6 before insert_occ)
        if hasattr(dispatcher, "session") and dispatcher.session.design is not None:
            top = dispatcher.session.design.get_top_module()
            clks = dispatcher.session.design.attributes.setdefault("clocks", {})
            if fast_clk in top.ports:
                clks[fast_clk] = {
                    "off_state": "0",
                    "period": round(fast_ps / 1000.0, 3),
                    "is_occ": True,
                }
            if slow_clk in top.ports:
                clks.setdefault(
                    slow_clk,
                    {"off_state": "0", "period": round(slow_ps / 1000.0, 3)},
                )
        msg = f"// Note: add_clock_controller '{cid}' ({style}, target={target_clk}, fast={fast_clk}, slow={slow_clk})."
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_delete_controller(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-all") or parsed.get("id") is None:
            cnt = len(self.controllers)
            self.controllers.clear()
            return f"// Note: delete_clock_controller cleared {cnt} controller(s)."
        cid = str(parsed.get("id"))
        self.controllers.pop(cid, None)
        return f"// Note: delete_clock_controller removed '{cid}'."

    def _cmd_report_controllers(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-json"):
            return json.dumps({k: v.to_dict() for k, v in self.controllers.items()}, sort_keys=True)
        if not self.controllers:
            return "// No OCC controllers configured."
        lines = [f"// OCC Clock Controllers ({len(self.controllers)}):"]
        for c in self.controllers.values():
            lines.append(
                f"  {c.controller_id}: style={c.style} target={c.target_clock} "
                f"fast={c.fast_clock}({c.fast_period_ps}ps) slow={c.slow_clock}({c.slow_period_ps}ps) "
                f"clk_out={c.clock_out} pll_cycles={c.pll_cycles}"
            )
        return "\n".join(lines)

    def _cmd_set_controller_pins(self, dispatcher: Any, parsed: Any) -> str:
        cid = parsed.get("-controller")
        if cid is None:
            cid = next(iter(self.controllers), "occ_0")
        if cid not in self.controllers:
            self.controllers[cid] = OccControllerSpec(controller_id=str(cid), style=self.options.style)
        c = self.controllers[str(cid)]
        if parsed.get("-fast_clock") is not None:
            c.fast_clock = str(parsed.get("-fast_clock"))
        slow_arg = parsed.get("-slow_clock") or parsed.get("-shift_clock")
        if slow_arg is not None:
            c.slow_clock = str(slow_arg)
        if parsed.get("-target_clock") is not None:
            c.target_clock = str(parsed.get("-target_clock"))
        if parsed.get("-clock_out") is not None:
            c.clock_out = str(parsed.get("-clock_out"))
        if parsed.get("-scan_enable") is not None:
            c.scan_enable = str(parsed.get("-scan_enable"))
        if parsed.get("-test_mode") is not None:
            c.test_mode = str(parsed.get("-test_mode"))
        if parsed.get("-fast_capture_enable") is not None:
            c.fast_capture_enable = str(parsed.get("-fast_capture_enable"))
        if parsed.get("-capture_trigger") is not None:
            c.capture_trigger = str(parsed.get("-capture_trigger"))
        if parsed.get("-scan_enable_polarity") is not None:
            c.scan_enable_polarity = str(parsed.get("-scan_enable_polarity"))
        if parsed.get("-test_mode_polarity") is not None:
            c.test_mode_polarity = str(parsed.get("-test_mode_polarity"))

        # Sync registered DesignIR clocks (for existing ports) & inserted OCC instance attributes
        if hasattr(dispatcher, "session") and dispatcher.session.design is not None:
            top = dispatcher.session.design.get_top_module()
            clks = dispatcher.session.design.attributes.setdefault("clocks", {})
            if c.fast_clock in top.ports:
                clks[c.fast_clock] = {
                    "off_state": "0",
                    "period": round(c.fast_period_ps / 1000.0, 3),
                    "is_occ": True,
                }
            if c.slow_clock in top.ports:
                clks.setdefault(
                    c.slow_clock,
                    {"off_state": "0", "period": round(c.slow_period_ps / 1000.0, 3)},
                )
            inst = top.instances.get(f"u_occ_{c.controller_id}")
            if inst is not None:
                inst.attributes["fast_clock"] = c.fast_clock
                inst.attributes["slow_clock"] = c.slow_clock
                inst.attributes["scan_enable_polarity"] = c.scan_enable_polarity
                inst.attributes["test_mode_polarity"] = c.test_mode_polarity

        msg = (
            f"// Note: set_clock_controller_pins '{c.controller_id}': "
            f"fast={c.fast_clock}, slow={c.slow_clock}, se={c.scan_enable}, bypass={c.test_mode}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_insert_occ(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for insert_occ.", code="CMD-004")
        did = str(parsed.get("-design_id") or "occ")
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
            options={"requested_sections": ("occ",)},
        )
        node = self.create_dft_spec(ctx)
        assert node is not None
        res = self.process_dft_spec(node, ctx)
        self.emit_tsdb_instrument(res, ctx)
        # Keep fast clock registered in DesignIR clocks & OCC period monitors
        if hasattr(dispatcher, "simulation_options"):
            mon = dispatcher.simulation_options.monitors
            for c in self.controllers.values():
                mon.occ_clock_periods_ps[c.fast_clock] = int(c.fast_period_ps)
        if dispatcher.session.design is not None:
            clks = dispatcher.session.design.attributes.setdefault("clocks", {})
            for c in self.controllers.values():
                clks[c.fast_clock] = {
                    "off_state": "0",
                    "period": round(c.fast_period_ps / 1000.0, 3),
                    "is_occ": True,
                }
        dispatcher.session.transcript.log_note(f"// Note: {res.summary}")
        return f"// Note: {res.summary}"

    def _cmd_report_occ_tcd(self, dispatcher: Any, parsed: Any) -> str:
        core_name = parsed.get("-core")
        target = None
        if core_name and hasattr(dispatcher, "tcd") and core_name in dispatcher.tcd.cores:
            target = dispatcher.tcd.cores[str(core_name)]
        elif self.last_tcd_core is not None:
            target = self.last_tcd_core
        elif hasattr(dispatcher, "tcd"):
            for c in dispatcher.tcd.cores.values():
                if c.module_type == "occ":
                    target = c
                    break
        if target is None:
            return "// No OCC Core/Scan TCD description generated yet."
        return format_config_trees([tcd_to_config_node(target)])

    def _cmd_verify_occ(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for verify_occ_connections.", code="CMD-004")
        ctx = DrcContext(
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            cell_registry=dispatcher.cell_registry,
            scan_modes=dispatcher.session.scan_modes,
            tied_signals=getattr(dispatcher.session, "tied_signals", {}),
            input_constraints=getattr(dispatcher.session, "input_constraints", {}),
        )
        findings = evaluate_occ_r_rules(ctx)
        if parsed.flag("-json"):
            return json.dumps(
                {
                    "violation_count": len(findings),
                    "violations": [
                        {
                            "rule_id": f.rule_id,
                            "message": f.message,
                            "hier_instance": f.hier_instance,
                            "hier_pin": f.hier_pin,
                        }
                        for f in findings
                    ],
                },
                sort_keys=True,
            )
        if not findings:
            msg = "// Note: verify_occ_connections passed (0 OCC R18/R19/R27/R28 violations)."
            dispatcher.session.transcript.log_note(msg)
            return msg
        lines = [f"// OCC Verification Findings ({len(findings)}):"]
        for f in findings:
            lines.append(f"// Error: [{f.rule_id}] {f.message} ({f.hier_instance}/{f.hier_pin})")
        out = "\n".join(lines)
        dispatcher.session.transcript.log_note(out)
        return out


__all__ = [
    "OCC_STYLES",
    "OccControllerSpec",
    "OccInsertionResult",
    "OccOptions",
    "OccPlugin",
    "build_occ_module_netlist",
    "build_occ_tcd_description",
    "evaluate_occ_r_rules",
    "insert_occ_on_design",
    "render_occ_rtl",
]
