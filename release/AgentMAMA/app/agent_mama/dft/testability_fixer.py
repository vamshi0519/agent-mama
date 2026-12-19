"""Stage G Testability Analysis & Fix Engine: Loop Breaking, ICG & Test-Logic Fixing.

Stage G Phase 43 (M055) & Phase 44 (M056) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_clock``, ``drc_rules_extended``,
``drc_rules_trace``, ``flattener``). Must not import ``atpg``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    CellDef,
    CellRole,
    DesignIR,
    FlatGate,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
)
from agent_mama.core.procfile_engine import CycleStmt, ForceStmt, ApplyStmt, ProcFileDocument
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.drc_rules_clock import (
    ClockRuleAnalyzer,
    _infer_async_inactive_state,
    _is_icg_cell,
    _registered_clocks,
)
from agent_mama.dft.drc_rules_extended import evaluate_a_rules
from agent_mama.dft.drc_rules_gp import _registered_scan_enables
from agent_mama.dft.drc_rules_trace import ScanChainTracer, _resolve_gate_id, _strip_bus
from agent_mama.errors import DrcViolationError, TessentCommandError


VALID_LOOP_HANDLING_MODES: frozenset[str] = frozenset({"auto", "manual", "ignore", "error"})
VALID_ICG_CONNECT_MODES: frozenset[str] = frozenset({"scan_enable", "test_enable", "or"})
VALID_ICG_POLARITIES: frozenset[str] = frozenset({"auto", "active_high", "active_low"})
VALID_TEST_LOGIC_STYLES: frozenset[str] = frozenset({"mux", "gate"})
VALID_BIDI_DIRECTIONS: frozenset[str] = frozenset({"input", "output", "auto"})
VALID_BIDI_POLARITIES: frozenset[str] = frozenset({"auto", "active_high", "active_low"})
VALID_TRISTATE_MODES: frozenset[str] = frozenset({"keep_first", "all_off", "mutex"})

_COMB_LOOP_TYPES: frozenset[GateType] = frozenset(
    {
        GateType.AND,
        GateType.NAND,
        GateType.OR,
        GateType.NOR,
        GateType.XOR,
        GateType.XNOR,
        GateType.INV,
        GateType.BUF,
        GateType.MUX,
        GateType.TSD,
        GateType.BUS,
    }
)


# =============================================================================
# Data Models
# =============================================================================


@dataclass(slots=True)
class ClockGatingConfig:
    """Configuration options controlling Phase 44 ICG TE detection & hookup."""

    enabled: bool = True
    connect_mode: str = "scan_enable"  # scan_enable | test_enable | or
    enable_signal: str = "scan_en"
    test_enable_signal: str = "test_en"
    polarity: str = "auto"  # auto | active_high | active_low
    auto_detect: bool = True

    def __post_init__(self) -> None:
        cm = self.connect_mode.strip().lower()
        if cm not in VALID_ICG_CONNECT_MODES:
            raise TessentCommandError(
                f"Invalid clock gating connect mode '{self.connect_mode}'; allowed: {sorted(VALID_ICG_CONNECT_MODES)}.",
                code="CMD-005",
            )
        pol = self.polarity.strip().lower()
        if pol not in VALID_ICG_POLARITIES:
            raise TessentCommandError(
                f"Invalid clock gating polarity '{self.polarity}'; allowed: {sorted(VALID_ICG_POLARITIES)}.",
                code="CMD-005",
            )
        self.connect_mode = cm
        self.polarity = pol

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestLogicConfig:
    """Configuration options controlling Phase 44 clock/set/reset/RAM test logic insertion."""

    fix_clocks: bool = False
    fix_set: bool = False
    fix_reset: bool = False
    fix_ram_write: bool = False
    test_clock_signal: str = "test_clk"
    test_control_signal: str = "test_en"
    style: str = "mux"  # mux | gate
    reset_inactive_override: str | None = None
    ram_write_off_state: str = "0"

    def __post_init__(self) -> None:
        st = self.style.strip().lower()
        if st not in VALID_TEST_LOGIC_STYLES:
            raise TessentCommandError(
                f"Invalid test logic style '{self.style}'; allowed: {sorted(VALID_TEST_LOGIC_STYLES)}.",
                code="CMD-005",
            )
        self.style = st

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BidiGatingConfig:
    """Configuration options controlling Phase 45 bidirectional INOUT OE gating."""

    enabled: bool = False
    direction: str = "input"  # input | output | auto
    control_signal: str = "scan_en"
    polarity: str = "auto"  # auto | active_high | active_low

    def __post_init__(self) -> None:
        d = self.direction.strip().lower()
        if d not in VALID_BIDI_DIRECTIONS:
            raise TessentCommandError(
                f"Invalid bidi gating direction '{self.direction}'; allowed: {sorted(VALID_BIDI_DIRECTIONS)}.",
                code="CMD-005",
            )
        p = self.polarity.strip().lower()
        if p not in VALID_BIDI_POLARITIES:
            raise TessentCommandError(
                f"Invalid bidi gating polarity '{self.polarity}'; allowed: {sorted(VALID_BIDI_POLARITIES)}.",
                code="CMD-005",
            )
        self.direction = d
        self.polarity = p

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TristateGatingConfig:
    """Configuration options controlling Phase 45 multi-driver tri-state bus gating."""

    enabled: bool = False
    mode: str = "keep_first"  # keep_first | all_off | mutex
    control_signal: str = "scan_en"
    insert_keeper: bool = False

    def __post_init__(self) -> None:
        m = self.mode.strip().lower()
        if m not in VALID_TRISTATE_MODES:
            raise TessentCommandError(
                f"Invalid tristate gating mode '{self.mode}'; allowed: {sorted(VALID_TRISTATE_MODES)}.",
                code="CMD-005",
            )
        self.mode = m

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestabilityOptions:
    """Configuration options controlling Stage G loop breaking & testability insertion."""

    loop_handling: str = "auto"  # auto | manual | ignore | error
    loop_control_signal: str = "test_en"
    loop_break_value: str = "0"
    max_cycles: int = 256
    clock_gating: ClockGatingConfig = field(default_factory=ClockGatingConfig)
    test_logic: TestLogicConfig = field(default_factory=TestLogicConfig)
    bidi_gating: BidiGatingConfig = field(default_factory=BidiGatingConfig)
    tristate_gating: TristateGatingConfig = field(default_factory=TristateGatingConfig)

    def __post_init__(self) -> None:
        mode = self.loop_handling.strip().lower()
        if mode not in VALID_LOOP_HANDLING_MODES:
            raise TessentCommandError(
                f"Invalid loop handling mode '{self.loop_handling}'; allowed: {sorted(VALID_LOOP_HANDLING_MODES)}.",
                code="CMD-005",
            )
        self.loop_handling = mode


@dataclass(frozen=True, slots=True)
class CircuitLoopSpec:
    """Single detected combinational or sequential feedback loop."""

    loop_id: str
    kind: str  # "combinational" | "sequential"
    gate_ids: tuple[int, ...]
    gate_names: tuple[str, ...]
    hier_instances: tuple[str, ...]
    scc_id: int = 0
    suggested_break_gate_id: int | None = None
    suggested_break_pin: str | None = None
    suggested_break_net: str | None = None
    broken: bool = False
    break_method: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LoopAnalysisReport:
    """Structured Tarjan SCC & cycle enumeration report for combinational/sequential loops."""

    combinational_loops: list[CircuitLoopSpec] = field(default_factory=list)
    sequential_loops: list[CircuitLoopSpec] = field(default_factory=list)
    broken_loops: list[CircuitLoopSpec] = field(default_factory=list)
    handling_mode: str = "auto"

    @property
    def active_combinational_count(self) -> int:
        return sum(1 for lp in self.combinational_loops if not lp.broken)

    def format_loops_report(
        self,
        *,
        include_comb: bool = True,
        include_seq: bool = False,
    ) -> str:
        """Render ``report_loops`` output summary."""
        selected: list[CircuitLoopSpec] = []
        if include_comb:
            selected.extend(self.combinational_loops)
        if include_seq:
            selected.extend(self.sequential_loops)

        if not selected:
            kind_lbl = "combinational/sequential " if (include_comb and include_seq) else ("combinational " if include_comb else "sequential ")
            return f"// Loops Report (handling={self.handling_mode}): 0 {kind_lbl}loop(s) detected."

        lines = [
            f"// Loops Report (handling={self.handling_mode}, total={len(selected)}, "
            f"active_comb={self.active_combinational_count}, seq={len(self.sequential_loops)}):"
        ]
        for lp in selected:
            status = f"BROKEN({lp.break_method})" if lp.broken else "ACTIVE"
            cut = lp.suggested_break_pin or lp.suggested_break_net or "<none>"
            chain_str = " -> ".join(lp.hier_instances or lp.gate_names)
            lines.append(
                f"  {lp.loop_id} [{lp.kind}] {status} len={len(lp.gate_ids)} cut={cut}: {chain_str}"
            )
        return "\n".join(lines)

    def format_feedback_paths_report(self, instance_filter: str | None = None) -> str:
        """Render ``report_feedback_paths`` detailing combinational and sequential hops."""
        all_loops = self.combinational_loops + self.sequential_loops
        if instance_filter:
            all_loops = [
                lp
                for lp in all_loops
                if any(instance_filter in inst for inst in lp.hier_instances)
                or any(instance_filter in nm for nm in lp.gate_names)
            ]
        if not all_loops:
            return "// No feedback paths detected."
        lines = [f"// Feedback Paths Report ({len(all_loops)} path(s)):"]
        for lp in all_loops:
            lines.append(f"  Path {lp.loop_id} ({lp.kind}, suggested_cut={lp.suggested_break_pin or '-'}):")
            for gid, nm, hi in zip(lp.gate_ids, lp.gate_names, lp.hier_instances):
                lines.append(f"    -> gate[{gid}] {hi or nm}")
        return "\n".join(lines)

    def render_write_loops_script(self) -> str:
        """Render Tessent ``write_loops`` diagnostic + Tcl ``add_loop_breakers`` script."""
        lines = [
            "# Agent MAMA Stage G Loop Analysis Script",
            f"# Active combinational loops: {self.active_combinational_count}",
            f"# Sequential feedback loops: {len(self.sequential_loops)}",
            "",
        ]
        for lp in self.combinational_loops:
            lines.append(
                f"# {lp.loop_id}: len={len(lp.gate_ids)} path={' -> '.join(lp.hier_instances or lp.gate_names)}"
            )
            if lp.suggested_break_pin and not lp.broken:
                lines.append(f"add_loop_breakers {{{lp.suggested_break_pin}}}")
        return "\n".join(lines) + "\n"


@dataclass(slots=True)
class LoopFixResult:
    """Summary of automated MUX/breaker edits applied to ``DesignIR``."""

    inserted_breakers: list[dict[str, Any]] = field(default_factory=list)
    control_signal: str = "test_en"
    control_port_added: bool = False
    loops_before: int = 0
    loops_broken: int = 0

    def format_summary(self) -> str:
        return (
            f"Broken {self.loops_broken}/{self.loops_before} combinational loop(s) "
            f"with {len(self.inserted_breakers)} test-mux breaker(s) (ctrl={self.control_signal})."
        )


@dataclass(frozen=True, slots=True)
class IcgCellSpec:
    """Detected Integrated Clock Gating cell or discrete clock-gating latch structure."""

    gate_id: int
    hier_instance: str
    cell_name: str
    icg_type: str  # Type-A | Type-B | Custom
    clock_pin: str
    enable_pin: str
    te_pin: str | None
    te_status: str  # scan_enable | test_enable | or | tied_0 | tied_1 | internal | floating | missing
    module_name: str = ""
    source: str = "library_icg"  # library_icg | discrete_latch | user_registered

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TestLogicHazardSpec:
    """Identified clock, async set/reset, or RAM write-control hazard targeted for test logic."""

    kind: str  # clock | set | reset | ram_write
    rule_id: str
    hier_instance: str
    target_pin: str
    target_net: str
    module_name: str
    inactive_value: str | None = None
    remediation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestabilityFixPlan:
    """Non-mutating Phase 44 plan summarizing ICG hookups and clock/set/reset/RAM test logic."""

    icg_cells: list[IcgCellSpec] = field(default_factory=list)
    icg_to_wire: list[str] = field(default_factory=list)
    hazards: list[TestLogicHazardSpec] = field(default_factory=list)
    clock_fixes_planned: list[TestLogicHazardSpec] = field(default_factory=list)
    set_reset_fixes_planned: list[TestLogicHazardSpec] = field(default_factory=list)
    ram_fixes_planned: list[TestLogicHazardSpec] = field(default_factory=list)

    def format_clock_gating_report(self) -> str:
        if not self.icg_cells:
            return "// No integrated clock gating (ICG) cells detected."
        lines = [f"// Clock Gating Cells ({len(self.icg_cells)} detected, {len(self.icg_to_wire)} requiring TE hookup):"]
        for c in sorted(self.icg_cells, key=lambda x: x.hier_instance):
            te_desc = c.te_pin or "<none>"
            lines.append(
                f"  {c.hier_instance} ({c.cell_name}): type={c.icg_type} src={c.source} "
                f"CK={c.clock_pin} EN={c.enable_pin} TE={te_desc} status={c.te_status}"
            )
        return "\n".join(lines)

    def format_test_logic_report(self, *, applied: Sequence[Mapping[str, Any]] = ()) -> str:
        lines = [
            f"// Test Logic Summary: icg={len(self.icg_cells)} (wire={len(self.icg_to_wire)}), "
            f"clock_fixes={len(self.clock_fixes_planned)}, set_reset_fixes={len(self.set_reset_fixes_planned)}, "
            f"ram_fixes={len(self.ram_fixes_planned)}, applied={len(applied)}"
        ]
        for h in self.clock_fixes_planned + self.set_reset_fixes_planned + self.ram_fixes_planned:
            lines.append(
                f"  [planned:{h.kind}] {h.rule_id} {h.hier_instance}/{h.target_pin} "
                f"(net={h.target_net}) -> {h.remediation}"
            )
        for ed in applied:
            lines.append(f"  [inserted:{ed.get('kind', 'fix')}] {ed.get('instance', ed.get('mux_instance', ''))} net={ed.get('net_name', '')}")
        return "\n".join(lines)

    def format_ram_test_logic_report(self) -> str:
        ram_h = [h for h in self.hazards if h.kind == "ram_write"]
        if not ram_h:
            return "// No unprotected RAM write-enable hazards detected."
        lines = [f"// RAM Test Logic Report ({len(ram_h)} write-control site(s)):"]
        for h in ram_h:
            planned = "PLANNED" if h in self.ram_fixes_planned else "DISABLED"
            lines.append(
                f"  {h.hier_instance}/{h.target_pin} (net={h.target_net}, off={h.inactive_value}): [{planned}] {h.rule_id}"
            )
        return "\n".join(lines)


@dataclass(slots=True)
class TestabilityFixResult:
    """Summary of automated Phase 44/45 ICG, clock/reset/RAM & bidi/tristate edits."""

    icg_hooked: int = 0
    clocks_fixed: int = 0
    sets_fixed: int = 0
    resets_fixed: int = 0
    ram_writes_fixed: int = 0
    bidi_gated: int = 0
    tristate_gated: int = 0
    procfile_forces_added: list[str] = field(default_factory=list)
    control_ports_added: list[str] = field(default_factory=list)
    inserted_edits: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_fixes(self) -> int:
        return (
            self.icg_hooked
            + self.clocks_fixed
            + self.sets_fixed
            + self.resets_fixed
            + self.ram_writes_fixed
            + self.bidi_gated
            + self.tristate_gated
        )

    def format_summary(self) -> str:
        base = (
            f"icg_hooked={self.icg_hooked}, clocks_fixed={self.clocks_fixed}, "
            f"sets_fixed={self.sets_fixed}, resets_fixed={self.resets_fixed}, "
            f"ram_writes_fixed={self.ram_writes_fixed}"
        )
        if self.bidi_gated or self.tristate_gated:
            base += f", bidi_gated={self.bidi_gated}, tristate_gated={self.tristate_gated}"
        return base


@dataclass(frozen=True, slots=True)
class BidiTristateSiteSpec:
    """Detected bidirectional INOUT or tri-state bus driver site."""

    kind: str  # bidi | tristate_bus
    bus_or_port: str
    hier_instance: str
    cell_name: str
    module_name: str
    oe_pin: str
    oe_net: str
    polarity: str  # active_high | active_low
    gated: bool = False
    driver_index: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BidiTristateReport:
    """Structured analysis report of bidirectional and tri-state gating sites."""

    bidi_sites: list[BidiTristateSiteSpec] = field(default_factory=list)
    tristate_bus_sites: list[BidiTristateSiteSpec] = field(default_factory=list)
    tristate_cells: list[str] = field(default_factory=list)

    def format_report(self) -> str:
        if not self.bidi_sites and not self.tristate_bus_sites:
            return "// No bidirectional or tri-state gating sites detected."
        lines = [
            f"// Bidi & Tri-State Gating Report "
            f"(bidi={len(self.bidi_sites)}, tristate_bus_drivers={len(self.tristate_bus_sites)}):"
        ]
        for s in self.bidi_sites + self.tristate_bus_sites:
            st = "GATED" if s.gated else "UNGATED"
            lines.append(
                f"  [{s.kind}:{st}] {s.bus_or_port} <- {s.hier_instance}/{s.oe_pin} "
                f"({s.cell_name}, pol={s.polarity}, net={s.oe_net})"
            )
        return "\n".join(lines)


# =============================================================================
# LoopAnalyzer (Tarjan SCC + Cycle Enumeration)
# =============================================================================


class LoopAnalyzer:
    """Detects combinational & sequential feedback cycles over a :class:`FlatModel`."""

    def analyze(
        self,
        fm: FlatModel | None,
        *,
        design: DesignIR | None = None,
        shift_values: Mapping[int, str] | None = None,
        handling_mode: str = "auto",
        max_cycles: int = 256,
        include_sequential: bool = True,
    ) -> LoopAnalysisReport:
        rep = LoopAnalysisReport(handling_mode=handling_mode)
        if fm is None or not fm.gates:
            return rep

        # 1. Enumerate combinational loops via Tarjan SCC + bounded cycle finder
        comb_cycles = _enumerate_cycles_tarjan(
            fm,
            allowed_types=_COMB_LOOP_TYPES,
            shift_values=shift_values,
            max_cycles=max_cycles,
        )
        for idx, (scc_id, cyc) in enumerate(comb_cycles, start=1):
            cut_gid = _select_cut_gate(fm, cyc)
            cut_pin, cut_net = _resolve_break_pin_and_net(fm, design, cut_gid)
            rep.combinational_loops.append(
                CircuitLoopSpec(
                    loop_id=f"COMB_LOOP_{idx}",
                    kind="combinational",
                    gate_ids=cyc,
                    gate_names=tuple(fm.gates[g].name for g in cyc),
                    hier_instances=tuple(fm.gates[g].hier_instance or fm.gates[g].name for g in cyc),
                    scc_id=scc_id,
                    suggested_break_gate_id=cut_gid,
                    suggested_break_pin=cut_pin,
                    suggested_break_net=cut_net,
                    broken=False,
                )
            )

        # Also inspect any loop breakers already inserted in design whose test_en isn't tied
        if design is not None:
            applied = design.attributes.get("_loop_breakers_applied", [])
            if isinstance(applied, list) and applied and not rep.combinational_loops:
                for idx, binfo in enumerate(applied, start=1):
                    rep.broken_loops.append(
                        CircuitLoopSpec(
                            loop_id=f"BROKEN_LOOP_{idx}",
                            kind="combinational",
                            gate_ids=(),
                            gate_names=(str(binfo.get("mux_instance", f"ts_loop_mux_{idx}")),),
                            hier_instances=(str(binfo.get("target_pin", "-")),),
                            suggested_break_pin=str(binfo.get("target_pin", "-")),
                            suggested_break_net=str(binfo.get("net_name", "-")),
                            broken=True,
                            break_method=f"mux({binfo.get('control_signal', 'test_en')})",
                        )
                    )

        # 2. Enumerate sequential feedback cycles across DFF/DLAT elements
        if include_sequential:
            seq_cycles = _enumerate_cycles_tarjan(
                fm,
                allowed_types=_COMB_LOOP_TYPES | {GateType.DFF, GateType.DLAT},
                shift_values=None,
                max_cycles=max_cycles,
                require_type={GateType.DFF, GateType.DLAT},
            )
            for idx, (scc_id, cyc) in enumerate(seq_cycles, start=1):
                cut_gid = next((g for g in cyc if fm.gates[g].gate_type in (GateType.DFF, GateType.DLAT)), cyc[0])
                cut_pin, cut_net = _resolve_break_pin_and_net(fm, design, cut_gid)
                rep.sequential_loops.append(
                    CircuitLoopSpec(
                        loop_id=f"SEQ_LOOP_{idx}",
                        kind="sequential",
                        gate_ids=cyc,
                        gate_names=tuple(fm.gates[g].name for g in cyc),
                        hier_instances=tuple(fm.gates[g].hier_instance or fm.gates[g].name for g in cyc),
                        scc_id=scc_id,
                        suggested_break_gate_id=cut_gid,
                        suggested_break_pin=cut_pin,
                        suggested_break_net=cut_net,
                    )
                )

        return rep


# =============================================================================
# TestabilityFixer (Automated Test-Mux Loop Breaker in DesignIR)
# =============================================================================


class TestabilityFixer:
    """Applies Stage G testability fixes (Phase 43: test-mux loop breaking)."""

    def __init__(self, *, options: TestabilityOptions | None = None) -> None:
        self.options = options or TestabilityOptions()

    def apply_loop_fixes(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        explicit_breakers: Sequence[str] = (),
        shift_values: Mapping[int, str] | None = None,
    ) -> LoopFixResult:
        """Analyze combinational loops and insert test-mode bypass MUX cells in ``design``."""
        analyzer = LoopAnalyzer()
        rep = analyzer.analyze(
            flat_model,
            design=design,
            shift_values=shift_values,
            handling_mode=self.options.loop_handling,
            max_cycles=self.options.max_cycles,
            include_sequential=False,
        )
        mode = self.options.loop_handling
        res = LoopFixResult(
            control_signal=self.options.loop_control_signal,
            loops_before=len(rep.combinational_loops),
        )

        if mode == "ignore":
            return res

        if mode == "error" and rep.combinational_loops:
            raise DrcViolationError(
                f"Combinational loop handling is 'error'; {len(rep.combinational_loops)} unbroken loop(s) found.",
                code="E3",
            )

        # Build cut edges (driver_hier_inst, driver_out_pin, net_name, sink_hier_inst, sink_in_pin)
        cut_targets: list[tuple[str, str | None]] = []
        if mode == "manual":
            cut_targets.extend((str(b), None) for b in explicit_breakers)
        else:
            # Auto mode: manual breakers first, then 1 optimal cut per remaining SCC
            seen_sccs: set[int] = set()
            for b in explicit_breakers:
                cut_targets.append((str(b), None))
            for lp in rep.combinational_loops:
                if lp.scc_id in seen_sccs:
                    continue
                seen_sccs.add(lp.scc_id)
                if lp.suggested_break_pin:
                    # Find sink neighbor inside the cycle to cut cleanly at its input edge!
                    sink_pin = _find_cycle_edge_sink_pin(flat_model, lp.gate_ids, lp.suggested_break_gate_id)
                    cut_targets.append((sink_pin or lp.suggested_break_pin, lp.suggested_break_net))

        if not cut_targets:
            return res

        # Ensure top-level control signal port (e.g. test_en) exists cleanly on top module
        ctrl_sig = self.options.loop_control_signal
        top_mod = design.get_top_module()
        if ctrl_sig not in top_mod.ports:
            top_mod.ports[ctrl_sig] = Port(name=ctrl_sig, direction=PinDirection.INPUT)
            res.control_port_added = True
        if ctrl_sig not in top_mod.nets:
            top_mod.nets[ctrl_sig] = Net(name=ctrl_sig)

        mux_cell, mux_in0, mux_in1, mux_sel, mux_out = _resolve_mux_cell(cell_registry)
        tie_cell, tie_out = _resolve_tie0_cell(cell_registry, self.options.loop_break_value)

        applied_list = design.attributes.setdefault("_loop_breakers_applied", [])
        counter = len(applied_list) + 1
        broken_pins: set[str] = set()

        for raw_target, hint_net in cut_targets:
            if raw_target in broken_pins:
                continue
            edited = _insert_mux_breaker_on_target(
                design=design,
                target_path=raw_target,
                hint_net=hint_net,
                ctrl_sig=ctrl_sig,
                mux_cell=mux_cell,
                mux_in0=mux_in0,
                mux_in1=mux_in1,
                mux_sel=mux_sel,
                mux_out=mux_out,
                tie_cell=tie_cell,
                tie_out=tie_out,
                break_val=self.options.loop_break_value,
                idx=counter,
            )
            if edited is not None:
                broken_pins.add(raw_target)
                applied_list.append(edited)
                res.inserted_breakers.append(edited)
                res.loops_broken += 1
                counter += 1

        return res

    # ------------------------------------------------------------------
    # Phase 44: ICG Hookup & Clock / Set / Reset / RAM Test Logic Fixing
    # ------------------------------------------------------------------

    def plan_test_logic(
        self,
        ctx: DrcContext,
        *,
        explicit_icg_cells: Sequence[str] = (),
    ) -> TestabilityFixPlan:
        """Analyze ICG cells and clock/set/reset/RAM testability hazards without mutating ``design``."""
        plan = TestabilityFixPlan()
        fm = ctx.flat_model
        design = ctx.design
        if fm is None or design is None:
            return plan

        cg_cfg = self.options.clock_gating
        tl_cfg = self.options.test_logic

        icg_specs = ClockGatingAnalyzer().analyze(
            fm,
            design=design,
            cell_registry=ctx.cell_registry,
            config=cg_cfg,
            explicit_cells=explicit_icg_cells,
        )
        plan.icg_cells = icg_specs
        if cg_cfg.enabled:
            for c in icg_specs:
                if c.te_status != cg_cfg.connect_mode:
                    plan.icg_to_wire.append(c.hier_instance)

        # Evaluate Clock/Reset (C-rules) and RAM Write (A-rules) hazards cleanly
        clk_rep = ClockRuleAnalyzer().analyze(ctx)
        seen_keys: set[tuple[str, str, str]] = set()
        for f in clk_rep.findings:
            if f.rule_id in ("C2", "C13") and f.gate_id is not None:
                h = _build_hazard_from_finding(
                    fm,
                    design,
                    ctx.cell_registry,
                    kind="clock",
                    rule_id=f.rule_id,
                    gate_id=f.gate_id,
                    pin_role="clock",
                    remediation=f"Mux internal clock with '{tl_cfg.test_clock_signal}' via '{tl_cfg.test_control_signal}'.",
                )
                if h is not None and (h.kind, h.hier_instance, h.target_pin) not in seen_keys:
                    seen_keys.add((h.kind, h.hier_instance, h.target_pin))
                    plan.hazards.append(h)
                    if tl_cfg.fix_clocks:
                        plan.clock_fixes_planned.append(h)

            elif f.rule_id in ("C6", "C7", "C8") and f.gate_id is not None:
                labels: list[str] = []
                up_pin = (f.hier_pin or "").upper()
                if "SET" in up_pin:
                    labels.append("set")
                if "RST" in up_pin or "RESET" in up_pin or not labels:
                    labels.append("reset")
                for lbl in labels:
                    h = _build_hazard_from_finding(
                        fm,
                        design,
                        ctx.cell_registry,
                        kind=lbl,
                        rule_id=f.rule_id,
                        gate_id=f.gate_id,
                        pin_role=lbl,
                        inactive_override=tl_cfg.reset_inactive_override,
                        remediation=f"Force async {lbl} inactive via '{tl_cfg.test_control_signal}'.",
                    )
                    if h is not None and (h.kind, h.hier_instance, h.target_pin) not in seen_keys:
                        seen_keys.add((h.kind, h.hier_instance, h.target_pin))
                        plan.hazards.append(h)
                        if (lbl == "set" and tl_cfg.fix_set) or (lbl == "reset" and tl_cfg.fix_reset):
                            plan.set_reset_fixes_planned.append(h)

        # RAM write-enable hazards (A1, A2)
        for f in evaluate_a_rules(ctx):
            if f.rule_id in ("A1", "A2") and f.gate_id is not None:
                h = _build_ram_we_hazard(
                    fm,
                    design,
                    finding=f,
                    default_off=tl_cfg.ram_write_off_state,
                    ctrl_sig=tl_cfg.test_control_signal,
                )
                if h is not None and (h.kind, h.hier_instance, h.target_pin) not in seen_keys:
                    seen_keys.add((h.kind, h.hier_instance, h.target_pin))
                    plan.hazards.append(h)
                    if tl_cfg.fix_ram_write:
                        plan.ram_fixes_planned.append(h)

        return plan

    def apply_icg_hookups(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        explicit_icg_cells: Sequence[str] = (),
        plan: TestabilityFixPlan | None = None,
    ) -> list[dict[str, Any]]:
        """Connect detected ICG TE pins per ``options.clock_gating`` in ``design``."""
        cfg = self.options.clock_gating
        if not cfg.enabled:
            return []

        if plan is None:
            icg_specs = ClockGatingAnalyzer().analyze(
                flat_model,
                design=design,
                cell_registry=cell_registry,
                config=cfg,
                explicit_cells=explicit_icg_cells,
            )
        else:
            icg_specs = list(plan.icg_cells)

        targets = [c for c in icg_specs if c.te_status != cfg.connect_mode]
        if not targets:
            return []

        top_mod = design.get_top_module()
        if cfg.connect_mode in ("scan_enable", "or"):
            _ensure_top_input_port(top_mod, cfg.enable_signal)
            # Ensure scan_enable signal metadata is visible to C22/C26 & trace rules
            dsigs = design.attributes.setdefault("dft_signals", {})
            if not any(isinstance(m, Mapping) and m.get("signal_type") == "scan_enable" for m in dsigs.values()):
                dsigs[cfg.enable_signal] = {
                    "signal_type": "scan_enable",
                    "port_name": cfg.enable_signal,
                    "active_polarity": "1",
                }
        if cfg.connect_mode in ("test_enable", "or"):
            _ensure_top_input_port(top_mod, cfg.test_enable_signal)

        or_cell, or_in0, or_in1, or_out = _resolve_2in_cell(cell_registry, "or2", GateType.OR)
        applied_log = design.attributes.setdefault("_test_logic_applied", [])
        counter = len(applied_log) + 1
        edits: list[dict[str, Any]] = []

        for spec in targets:
            found = _lookup_instance_in_design(design, spec.hier_instance)
            if found is None:
                continue
            mod, inst = found
            hook_ref: tuple[BitRef, ...]
            if cfg.connect_mode == "scan_enable":
                sig = _ensure_signal_in_module(design, mod, cfg.enable_signal)
                hook_ref = (BitRef(net_name=sig),)
            elif cfg.connect_mode == "test_enable":
                sig = _ensure_signal_in_module(design, mod, cfg.test_enable_signal)
                hook_ref = (BitRef(net_name=sig),)
            else:  # "or" -> scan_en | test_en
                l_se = _ensure_signal_in_module(design, mod, cfg.enable_signal)
                l_te = _ensure_signal_in_module(design, mod, cfg.test_enable_signal)
                or_net = f"ts_icg_te_or_{counter}_n"
                while or_net in mod.nets:
                    counter += 1
                    or_net = f"ts_icg_te_or_{counter}_n"
                mod.nets[or_net] = Net(name=or_net)
                or_inst_name = f"ts_icg_te_or_{counter}"
                mod.instances[or_inst_name] = Instance(
                    name=or_inst_name,
                    cell_or_module=or_cell,
                    connections={
                        or_in0: (BitRef(net_name=l_se),),
                        or_in1: (BitRef(net_name=l_te),),
                        or_out: (BitRef(net_name=or_net),),
                    },
                )
                hook_ref = (BitRef(net_name=or_net),)
                counter += 1

            if spec.te_pin is not None and spec.te_pin in inst.connections:
                inst.connections[spec.te_pin] = hook_ref
                target_pin = spec.te_pin
            else:
                # Discrete ICG without dedicated TE pin -> wrap enable_pin with OR2(E, hook_ref)
                en_pin = spec.enable_pin
                orig_refs = inst.connections.get(en_pin)
                if not orig_refs:
                    continue
                cut_en = f"ts_icg_en_{counter}_n"
                while cut_en in mod.nets:
                    counter += 1
                    cut_en = f"ts_icg_en_{counter}_n"
                mod.nets[cut_en] = Net(name=cut_en)
                or_inst_name = f"ts_icg_en_or_{counter}"
                mod.instances[or_inst_name] = Instance(
                    name=or_inst_name,
                    cell_or_module=or_cell,
                    connections={
                        or_in0: orig_refs,
                        or_in1: hook_ref,
                        or_out: (BitRef(net_name=cut_en),),
                    },
                )
                inst.connections[en_pin] = (BitRef(net_name=cut_en),)
                target_pin = en_pin
                counter += 1

            ed = {
                "kind": "icg",
                "module": mod.name,
                "instance": spec.hier_instance,
                "pin": target_pin,
                "connect_mode": cfg.connect_mode,
                "net_name": hook_ref[0].net_name or "",
            }
            edits.append(ed)
            applied_log.append(ed)

        return edits

    def apply_test_logic_fixes(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        ctx: DrcContext | None = None,
        explicit_icg_cells: Sequence[str] = (),
        test_clock_explicit: bool = False,
    ) -> TestabilityFixResult:
        """Apply Phase 44 ICG hookups and clock/set/reset/RAM testability logic to ``design``."""
        drc_ctx = ctx or DrcContext(
            design=design,
            flat_model=flat_model,
            cell_registry=cell_registry,
        )
        plan = self.plan_test_logic(drc_ctx, explicit_icg_cells=explicit_icg_cells)
        result = TestabilityFixResult()
        top_mod = design.get_top_module()
        before_ports = set(top_mod.ports.keys())

        icg_edits = self.apply_icg_hookups(
            design,
            flat_model,
            cell_registry=cell_registry,
            explicit_icg_cells=explicit_icg_cells,
            plan=plan,
        )
        result.icg_hooked = len(icg_edits)
        result.inserted_edits.extend(icg_edits)

        tl_cfg = self.options.test_logic
        mux_cell, mux_in0, mux_in1, mux_sel, mux_out = _resolve_mux_cell(cell_registry)
        applied_log = design.attributes.setdefault("_test_logic_applied", [])
        counter = len(applied_log) + 1

        # 1. Internal / Divider Clock MUX insertion (-clock on)
        if plan.clock_fixes_planned:
            test_clk = _resolve_or_register_test_clock(
                design,
                preferred_name=tl_cfg.test_clock_signal,
                explicit=test_clock_explicit,
            )
            _ensure_top_input_port(top_mod, tl_cfg.test_control_signal)
            grouped_clk = _group_hazards_by_mod_net(design, plan.clock_fixes_planned)
            for (mod_name, orig_net), targets in grouped_clk.items():
                mod = design.modules.get(mod_name)
                if mod is None:
                    continue
                l_test_clk = _ensure_signal_in_module(design, mod, test_clk)
                l_ctrl = _ensure_signal_in_module(design, mod, tl_cfg.test_control_signal)
                edited, counter = _splice_shared_mux_bypass(
                    mod=mod,
                    orig_net=orig_net,
                    sink_targets=targets,
                    bypass_ref=(BitRef(net_name=l_test_clk),),
                    ctrl_sig=l_ctrl,
                    mux_cell=mux_cell,
                    mux_in0=mux_in0,
                    mux_in1=mux_in1,
                    mux_sel=mux_sel,
                    mux_out=mux_out,
                    prefix="ts_clk_mux",
                    kind="clock",
                    idx=counter,
                )
                if edited is not None:
                    result.clocks_fixed += len(targets)
                    result.inserted_edits.append(edited)
                    applied_log.append(edited)

        # 2. Async Set / Reset Gating (-set on / -reset on)
        if plan.set_reset_fixes_planned:
            _ensure_top_input_port(top_mod, tl_cfg.test_control_signal)
            grouped_sr = _group_hazards_by_mod_net(
                design, plan.set_reset_fixes_planned, key_extra=lambda h: f"{h.kind}:{h.inactive_value or '0'}"
            )
            for (mod_name, orig_net, extra), targets in grouped_sr.items():
                kind, inact_val = extra.split(":", 1)
                mod = design.modules.get(mod_name)
                if mod is None:
                    continue
                l_ctrl = _ensure_signal_in_module(design, mod, tl_cfg.test_control_signal)
                if tl_cfg.style == "gate":
                    edited, counter = _splice_shared_gate_disable(
                        mod=mod,
                        orig_net=orig_net,
                        sink_targets=targets,
                        inactive_val=inact_val,
                        ctrl_sig=l_ctrl,
                        cell_registry=cell_registry,
                        prefix=f"ts_{kind}_gate",
                        kind=kind,
                        idx=counter,
                    )
                else:
                    tie_cell, tie_out = _resolve_tie0_cell(cell_registry, inact_val)
                    bypass_ref, counter = _make_const_ref(mod, tie_cell, tie_out, inact_val, f"ts_{kind}_tie", counter)
                    edited, counter = _splice_shared_mux_bypass(
                        mod=mod,
                        orig_net=orig_net,
                        sink_targets=targets,
                        bypass_ref=bypass_ref,
                        ctrl_sig=l_ctrl,
                        mux_cell=mux_cell,
                        mux_in0=mux_in0,
                        mux_in1=mux_in1,
                        mux_sel=mux_sel,
                        mux_out=mux_out,
                        prefix=f"ts_{kind}_mux",
                        kind=kind,
                        idx=counter,
                    )
                if edited is not None:
                    if kind == "set":
                        result.sets_fixed += len(targets)
                    else:
                        result.resets_fixed += len(targets)
                    result.inserted_edits.append(edited)
                    applied_log.append(edited)

        # 3. RAM Write-Enable Gating (-ram_write on)
        if plan.ram_fixes_planned:
            _ensure_top_input_port(top_mod, tl_cfg.test_control_signal)
            grouped_ram = _group_hazards_by_mod_net(
                design, plan.ram_fixes_planned, key_extra=lambda h: str(h.inactive_value or "0")
            )
            for (mod_name, orig_net, inact_val), targets in grouped_ram.items():
                mod = design.modules.get(mod_name)
                if mod is None:
                    continue
                l_ctrl = _ensure_signal_in_module(design, mod, tl_cfg.test_control_signal)
                if tl_cfg.style == "gate":
                    edited, counter = _splice_shared_gate_disable(
                        mod=mod,
                        orig_net=orig_net,
                        sink_targets=targets,
                        inactive_val=inact_val,
                        ctrl_sig=l_ctrl,
                        cell_registry=cell_registry,
                        prefix="ts_ram_we_gate",
                        kind="ram_write",
                        idx=counter,
                    )
                else:
                    tie_cell, tie_out = _resolve_tie0_cell(cell_registry, inact_val)
                    bypass_ref, counter = _make_const_ref(mod, tie_cell, tie_out, inact_val, "ts_ram_we_tie", counter)
                    edited, counter = _splice_shared_mux_bypass(
                        mod=mod,
                        orig_net=orig_net,
                        sink_targets=targets,
                        bypass_ref=bypass_ref,
                        ctrl_sig=l_ctrl,
                        mux_cell=mux_cell,
                        mux_in0=mux_in0,
                        mux_in1=mux_in1,
                        mux_sel=mux_sel,
                        mux_out=mux_out,
                        prefix="ts_ram_we_mux",
                        kind="ram_write",
                        idx=counter,
                    )
                if edited is not None:
                    result.ram_writes_fixed += len(targets)
                    result.inserted_edits.append(edited)
                    applied_log.append(edited)

        result.control_ports_added = sorted(set(top_mod.ports.keys()) - before_ports)
        return result

    def apply_bidi_tristate_fixes(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        procfile: ProcFileDocument | None = None,
        explicit_bidi_pins: Sequence[str] = (),
        result: TestabilityFixResult | None = None,
    ) -> TestabilityFixResult:
        """Apply Phase 45 bidirectional INOUT and multi-driver tri-state bus OE gating."""
        res = result or TestabilityFixResult()
        bidi_cfg = self.options.bidi_gating
        tri_cfg = self.options.tristate_gating
        if not bidi_cfg.enabled and not tri_cfg.enabled:
            return res

        rep = BidiTristateAnalyzer().analyze(
            flat_model,
            design=design,
            cell_registry=cell_registry,
            bidi_config=bidi_cfg,
            explicit_bidi_pins=explicit_bidi_pins,
        )
        top_mod = design.get_top_module()
        before_ports = set(top_mod.ports.keys())
        applied_log = design.attributes.setdefault("_test_logic_applied", [])
        counter = len(applied_log) + 1
        gated_driver_pins: set[tuple[str, str]] = set()
        inv_cache: dict[tuple[str, str], str] = {}

        # 1. Bidirectional INOUT pin gating (AND/OR on OE) + .testproc force Z
        if bidi_cfg.enabled and rep.bidi_sites:
            ctrl_sig = bidi_cfg.control_signal
            _ensure_top_input_port(top_mod, ctrl_sig)
            _ensure_scan_enable_registered(design, ctrl_sig)
            force_active = bidi_cfg.direction == "output"
            bidi_ports_attr = design.attributes.setdefault("bidi_gating_ports", {})
            forced_ports: list[str] = []

            for idx_b, site in enumerate(rep.bidi_sites):
                if (site.hier_instance, site.oe_pin) in gated_driver_pins or site.gated:
                    continue
                found = _lookup_instance_in_design(design, site.hier_instance)
                if found is None:
                    continue
                mod, ir_inst = found
                l_ctrl = _ensure_signal_in_module(design, mod, ctrl_sig)
                enable_on_shift = force_active and idx_b == 0
                edited, counter = _gate_tristate_oe_pin(
                    mod=mod,
                    ir_inst=ir_inst,
                    oe_pin=site.oe_pin,
                    polarity=site.polarity,
                    ctrl_sig=l_ctrl,
                    active_in_shift=enable_on_shift,
                    cell_registry=cell_registry,
                    inv_cache=inv_cache,
                    prefix="ts_bidi",
                    kind="bidi",
                    idx=counter,
                )
                if edited is not None:
                    gated_driver_pins.add((site.hier_instance, site.oe_pin))
                    res.bidi_gated += 1
                    res.inserted_edits.append(edited)
                    applied_log.append(edited)
                if not enable_on_shift:
                    bidi_ports_attr[site.bus_or_port] = {
                        "direction": bidi_cfg.direction,
                        "control_signal": ctrl_sig,
                        "shift_force": "Z",
                    }
                    forced_ports.append(site.bus_or_port)

            if forced_ports and procfile is not None:
                added_f = _inject_bidi_force_z(procfile, forced_ports)
                res.procfile_forces_added.extend(added_f)

        # 2. Multi-driver tri-state bus gating (keep_first / all_off / mutex)
        if tri_cfg.enabled and rep.tristate_bus_sites:
            ctrl_sig = tri_cfg.control_signal
            _ensure_top_input_port(top_mod, ctrl_sig)
            _ensure_scan_enable_registered(design, ctrl_sig)

            by_bus: dict[str, list[BidiTristateSiteSpec]] = {}
            for s in rep.tristate_bus_sites:
                by_bus.setdefault(s.bus_or_port, []).append(s)

            for bus_name, sites in by_bus.items():
                sites_sorted = sorted(sites, key=lambda s: s.driver_index)
                busy_net: str | None = None
                for i_drv, site in enumerate(sites_sorted):
                    if (site.hier_instance, site.oe_pin) in gated_driver_pins or site.gated:
                        continue
                    found = _lookup_instance_in_design(design, site.hier_instance)
                    if found is None:
                        continue
                    mod, ir_inst = found
                    l_ctrl = _ensure_signal_in_module(design, mod, ctrl_sig)

                    if tri_cfg.mode == "mutex":
                        edited, busy_net, counter = _gate_mutex_tristate_driver(
                            mod=mod,
                            ir_inst=ir_inst,
                            oe_pin=site.oe_pin,
                            polarity=site.polarity,
                            ctrl_sig=l_ctrl,
                            is_first=(i_drv == 0),
                            prev_busy_net=busy_net,
                            is_last=(i_drv == len(sites_sorted) - 1),
                            cell_registry=cell_registry,
                            inv_cache=inv_cache,
                            idx=counter,
                        )
                    else:
                        act_shift = tri_cfg.mode == "keep_first" and i_drv == 0
                        edited, counter = _gate_tristate_oe_pin(
                            mod=mod,
                            ir_inst=ir_inst,
                            oe_pin=site.oe_pin,
                            polarity=site.polarity,
                            ctrl_sig=l_ctrl,
                            active_in_shift=act_shift,
                            cell_registry=cell_registry,
                            inv_cache=inv_cache,
                            prefix="ts_tri",
                            kind="tristate_bus",
                            idx=counter,
                        )
                    if edited is not None:
                        gated_driver_pins.add((site.hier_instance, site.oe_pin))
                        res.tristate_gated += 1
                        res.inserted_edits.append(edited)
                        applied_log.append(edited)

                if tri_cfg.mode == "all_off" and tri_cfg.insert_keeper:
                    bk = set(design.attributes.get("bus_keepers", set()))
                    bk.add(bus_name)
                    bk.add(bus_name.split("::")[-1])
                    design.attributes["bus_keepers"] = bk

        res.control_ports_added = sorted(set(res.control_ports_added) | (set(top_mod.ports.keys()) - before_ports))
        return res


# =============================================================================
# Phase 44: ClockGatingAnalyzer (ICG Detection & TE Classification)
# =============================================================================


class ClockGatingAnalyzer:
    """Detects Integrated Clock Gating cells and classifies Type-A/B TE connectivity."""

    def analyze(
        self,
        fm: FlatModel | None,
        *,
        design: DesignIR | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        config: ClockGatingConfig | None = None,
        explicit_cells: Sequence[str] = (),
    ) -> list[IcgCellSpec]:
        if fm is None:
            return []
        cfg = config or ClockGatingConfig()
        specs: list[IcgCellSpec] = []
        seen_insts: set[str] = set()

        reg_se: set[str] = set()
        if design is not None:
            dctx = DrcContext(design=design, flat_model=fm, cell_registry=cell_registry)
            reg_se = set(_registered_scan_enables(dctx).keys())
        reg_se.add(cfg.enable_signal)

        explicit_set = {str(x) for x in explicit_cells}
        if design is not None:
            explicit_set.update(str(k) for k in design.attributes.get("gated_clocks", {}))

        # 1. Scan sequential gates (GEN_ICG lowers with DLAT holding hier_instance)
        for gid in list(fm.dlat_ids) + list(fm.dff_ids):
            gate = fm.gates[gid]
            inst = gate.hier_instance or gate.name
            if inst in seen_insts:
                continue
            cdef = cell_registry.get_cell(gate.cell_name) if (cell_registry and gate.cell_name) else None
            is_lib_icg = cdef is not None and cdef.role == CellRole.ICG
            is_user = inst in explicit_set
            if not is_lib_icg and not is_user and not (cfg.auto_detect and _is_icg_cell(gate, fm, cdef)):
                continue
            seen_insts.add(inst)
            src = "library_icg" if is_lib_icg else ("user_registered" if is_user else "discrete_latch")
            specs.append(
                _inspect_icg_spec(
                    gid=gid,
                    gate=gate,
                    fm=fm,
                    design=design,
                    cdef=cdef,
                    cfg=cfg,
                    reg_se=reg_se,
                    source=src,
                )
            )

        # 2. Include user-registered ICGs instantiated in DesignIR not captured above
        if design is not None:
            for exp_inst in sorted(explicit_set):
                if exp_inst in seen_insts:
                    continue
                found = _lookup_instance_in_design(design, exp_inst)
                if found is None:
                    continue
                mod, ir_inst = found
                cdef = cell_registry.get_cell(ir_inst.cell_or_module) if cell_registry else None
                seen_insts.add(exp_inst)
                gid = _resolve_gate_id(fm, exp_inst) or -1
                fg = fm.gates[gid] if 0 <= gid < len(fm.gates) else FlatGate(
                    gate_id=-1,
                    name=exp_inst,
                    gate_type=GateType.DLAT,
                    hier_instance=exp_inst,
                    cell_name=ir_inst.cell_or_module,
                )
                specs.append(
                    _inspect_icg_spec(
                        gid=gid,
                        gate=fg,
                        fm=fm,
                        design=design,
                        cdef=cdef,
                        cfg=cfg,
                        reg_se=reg_se,
                        source="user_registered",
                        fallback_mod=mod,
                        fallback_inst=ir_inst,
                    )
                )

        return specs


# =============================================================================
# Graph & DesignIR Edit Helpers
# =============================================================================


def _is_edge_sensitized(
    fm: FlatModel,
    src_gid: int,
    dst_gid: int,
    shift_values: Mapping[int, str] | None,
) -> bool:
    """Return False if ``shift_values`` deterministically blocks edge ``src_gid -> dst_gid``."""
    if not shift_values:
        return True
    dst = fm.gates[dst_gid]
    gt = dst.gate_type
    if gt == GateType.MUX and len(dst.fanins) >= 3:
        sel_val = shift_values.get(dst.fanins[0], "X")
        if sel_val == "1" and src_gid == dst.fanins[1] and src_gid != dst.fanins[2]:
            return False
        if sel_val == "0" and src_gid == dst.fanins[2] and src_gid != dst.fanins[1]:
            return False
    elif gt in (GateType.AND, GateType.NAND):
        # Blocked if another fanin holds controlling '0'
        if any(fi != src_gid and shift_values.get(fi) == "0" for fi in dst.fanins):
            return False
    elif gt in (GateType.OR, GateType.NOR):
        if any(fi != src_gid and shift_values.get(fi) == "1" for fi in dst.fanins):
            return False
    elif gt == GateType.TSD and len(dst.fanins) >= 2:
        if src_gid == dst.fanins[0] and shift_values.get(dst.fanins[1]) == "0":
            return False
    return True


def _enumerate_cycles_tarjan(
    fm: FlatModel,
    *,
    allowed_types: frozenset[GateType] | set[GateType],
    shift_values: Mapping[int, str] | None,
    max_cycles: int,
    require_type: set[GateType] | None = None,
) -> list[tuple[int, tuple[int, ...]]]:
    """Find Tarjan SCCs and enumerate distinct elementary cycles per SCC."""
    index_counter = 0
    indices: dict[int, int] = {}
    lowlink: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    sccs: list[list[int]] = []

    def _strongconnect(v: int) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlink[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)

        for w in fm.gates[v].fanouts:
            if w < 0 or w >= len(fm.gates) or fm.gates[w].gate_type not in allowed_types:
                continue
            if not _is_edge_sensitized(fm, v, w, shift_values):
                continue
            if w not in indices:
                _strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[int] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            has_self = len(comp) == 1 and any(
                fo == comp[0] and _is_edge_sensitized(fm, comp[0], fo, shift_values)
                for fo in fm.gates[comp[0]].fanouts
            )
            if len(comp) > 1 or has_self:
                sccs.append(sorted(comp))

    for gid, g in enumerate(fm.gates):
        if g.gate_type in allowed_types and gid not in indices:
            _strongconnect(gid)

    results: list[tuple[int, tuple[int, ...]]] = []
    for scc_id, comp in enumerate(sccs):
        comp_set = set(comp)
        if require_type and not any(fm.gates[g].gate_type in require_type for g in comp):
            continue
        seen_canon: set[tuple[int, ...]] = set()
        # Bounded Johnson-style elementary cycle walk seeded by min vertex
        for start in comp:
            if len(results) >= max_cycles:
                break
            path = [start]
            in_path = {start}

            def _dfs(curr: int) -> None:
                if len(results) >= max_cycles:
                    return
                for nxt in fm.gates[curr].fanouts:
                    if nxt not in comp_set or not _is_edge_sensitized(fm, curr, nxt, shift_values):
                        continue
                    if nxt == start:
                        cyc = tuple(path)
                        if not require_type or any(fm.gates[g].gate_type in require_type for g in cyc):
                            if cyc not in seen_canon:
                                seen_canon.add(cyc)
                                results.append((scc_id, cyc))
                    elif nxt > start and nxt not in in_path and len(path) < 32:
                        in_path.add(nxt)
                        path.append(nxt)
                        _dfs(nxt)
                        path.pop()
                        in_path.remove(nxt)

            _dfs(start)
    return results


def _select_cut_gate(fm: FlatModel, cycle: tuple[int, ...]) -> int:
    """Choose optimal combinational gate along ``cycle`` whose output drives feedback cleanly."""
    # Prefer gate with real hier_instance (avoid proxy __in_ gates) and smallest non-cycle fanout
    best = cycle[0]
    best_score = (999, 999)
    cyc_set = set(cycle)
    for gid in cycle:
        g = fm.gates[gid]
        is_proxy = 1 if "__in_" in g.name else 0
        ext_fanout = sum(1 for fo in g.fanouts if fo not in cyc_set)
        score = (is_proxy, ext_fanout)
        if score < best_score:
            best_score = score
            best = gid
    return best


def _resolve_break_pin_and_net(
    fm: FlatModel, design: DesignIR | None, gid: int | None
) -> tuple[str | None, str | None]:
    if gid is None or not (0 <= gid < len(fm.gates)):
        return None, None
    g = fm.gates[gid]
    if g.hier_pin:
        return g.hier_pin, g.hier_instance or g.name
    if g.hier_instance:
        if design is not None:
            found = _lookup_instance_in_design(design, g.hier_instance)
            if found is not None:
                mod, inst_obj = found
                _ = mod
                out_pin = _first_output_pin_on_inst(inst_obj)
                if out_pin:
                    refs = inst_obj.connections.get(out_pin, ())
                    net_n = refs[0].net_name if refs else None
                    return f"{g.hier_instance}/{out_pin}", net_n
        return f"{g.hier_instance}/Y", None
    return g.name, None


def _find_cycle_edge_sink_pin(
    fm: FlatModel, cycle: tuple[int, ...], driver_gid: int | None
) -> str | None:
    if driver_gid is None or driver_gid not in cycle:
        return None
    idx = cycle.index(driver_gid)
    sink_gid = cycle[(idx + 1) % len(cycle)]
    sg = fm.gates[sink_gid]
    # Return sink gate hier_instance so _insert_mux_breaker picks matching loop-feedback input pin
    return sg.hier_pin or sg.hier_instance or sg.name


def _lookup_instance_in_design(design: DesignIR, hier_inst: str) -> tuple[ModuleDef, Instance] | None:
    parts = hier_inst.strip("/").split("/")
    if not parts or design.top_module not in design.modules:
        return None
    curr_mod = design.modules[design.top_module]
    for p in parts[:-1]:
        inst = curr_mod.instances.get(p)
        if inst is None or inst.cell_or_module not in design.modules:
            return None
        curr_mod = design.modules[inst.cell_or_module]
    leaf = curr_mod.instances.get(parts[-1])
    if leaf is None:
        return None
    return curr_mod, leaf


def _first_output_pin_on_inst(inst: Instance) -> str | None:
    for cand in ("Y", "Z", "ZN", "Q", "QN", "OUT", "O"):
        if cand in inst.connections:
            return cand
    return next(iter(inst.connections.keys()), None)


def _resolve_mux_cell(
    reg: CellLibraryRegistry | None,
) -> tuple[str, str, str, str, str]:
    """Return ``(cell_name, in0_pin, in1_pin, sel_pin, out_pin)`` using library or primitive."""
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell("mux2")
            ins = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.INPUT]
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            sel = next((p for p in ins if p.upper() in ("S", "SEL", "SE", "S0")), ins[-1] if ins else "S")
            data = [p for p in ins if p != sel]
            if len(data) >= 2 and outs:
                return cdef.name, data[0], data[1], sel, outs[0]
        except Exception:
            pass
    return "MUX", "A", "B", "S", "Y"


def _resolve_tie0_cell(reg: CellLibraryRegistry | None, break_val: str) -> tuple[str | None, str]:
    role_key = "tie1" if break_val == "1" else "tie0"
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell(role_key)
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            return cdef.name, (outs[0] if outs else "Y")
        except Exception:
            pass
    return None, "Y"


def _ensure_top_input_port(top_mod: ModuleDef, sig_name: str) -> None:
    if sig_name not in top_mod.ports:
        top_mod.ports[sig_name] = Port(name=sig_name, direction=PinDirection.INPUT)
    if sig_name not in top_mod.nets:
        top_mod.nets[sig_name] = Net(name=sig_name)


def _ensure_signal_in_module(design: DesignIR, target_mod: ModuleDef, sig_name: str) -> str:
    """Propagate ``sig_name`` as an INPUT port down from ``top_module`` to ``target_mod``."""
    top_mod = design.get_top_module()
    _ensure_top_input_port(top_mod, sig_name)
    if target_mod is top_mod:
        return sig_name

    # Find module path from top_mod -> target_mod via BFS over instantiations
    parent_map: dict[str, list[ModuleDef]] = {mname: [] for mname in design.modules}
    for m in design.modules.values():
        for inst in m.instances.values():
            if inst.cell_or_module in design.modules:
                parent_map[inst.cell_or_module].append(m)

    chain: list[ModuleDef] = []
    visited: set[str] = set()
    queue: list[list[ModuleDef]] = [[target_mod]]
    while queue:
        cur_chain = queue.pop(0)
        head = cur_chain[0]
        if head is top_mod:
            chain = cur_chain
            break
        if head.name in visited:
            continue
        visited.add(head.name)
        for p in parent_map.get(head.name, ()):
            queue.append([p] + cur_chain)

    mods_to_wire = chain[1:] if chain else [target_mod]
    for child in mods_to_wire:
        if sig_name not in child.ports:
            child.ports[sig_name] = Port(name=sig_name, direction=PinDirection.INPUT)
        if sig_name not in child.nets:
            child.nets[sig_name] = Net(name=sig_name)
        for pmod in parent_map.get(child.name, ()):
            if sig_name not in pmod.nets:
                pmod.nets[sig_name] = Net(name=sig_name)
            for inst in pmod.instances.values():
                if inst.cell_or_module == child.name:
                    inst.connections.setdefault(sig_name, (BitRef(net_name=sig_name),))
    return sig_name


def _resolve_2in_cell(
    reg: CellLibraryRegistry | None,
    role_key: str,
    gt: GateType,
) -> tuple[str, str, str, str]:
    default_name = {"or2": "GEN_OR2", "and2": "GEN_AND2"}.get(role_key, f"GEN_{gt.value}")
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell(role_key)
            ins = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.INPUT]
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            if len(ins) >= 2 and outs:
                return cdef.name, ins[0], ins[1], outs[0]
        except Exception:
            pass
    return default_name, "A", "B", "Y"


def _resolve_inv_cell(reg: CellLibraryRegistry | None) -> tuple[str, str, str]:
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell("inv")
            ins = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.INPUT]
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            if ins and outs:
                return cdef.name, ins[0], outs[0]
        except Exception:
            pass
    return "GEN_INV", "A", "Y"


def _inspect_icg_spec(
    *,
    gid: int,
    gate: FlatGate,
    fm: FlatModel,
    design: DesignIR | None,
    cdef: CellDef | None,
    cfg: ClockGatingConfig,
    reg_se: set[str],
    source: str,
    fallback_mod: ModuleDef | None = None,
    fallback_inst: Instance | None = None,
) -> IcgCellSpec:
    inst_path = gate.hier_instance or gate.name
    mod = fallback_mod
    ir_inst = fallback_inst
    if ir_inst is None and design is not None:
        found = _lookup_instance_in_design(design, inst_path)
        if found is not None:
            mod, ir_inst = found

    clk_pin, en_pin, te_pin = "CK", "E", None
    if cdef is not None:
        ins = [p for p in cdef.pins.values() if p.direction in (PinDirection.INPUT, PinDirection.INOUT)]
        ck_p = next((p for p in ins if p.is_clock), None)
        te_p = next((p for p in ins if p.is_test_enable or p.name.upper() in ("TE", "SE")), None)
        en_p = next((p for p in ins if p is not ck_p and p is not te_p), None)
        clk_pin = ck_p.name if ck_p else clk_pin
        en_pin = en_p.name if en_p else en_pin
        te_pin = te_p.name if te_p else None
    elif ir_inst is not None:
        for pn in ir_inst.connections:
            up = pn.upper()
            if up in ("CK", "CLK", "G"):
                clk_pin = pn
            elif up in ("TE", "SE"):
                te_pin = pn
            elif up in ("E", "EN", "D"):
                en_pin = pn

    # Determine Type-A vs Type-B polarity
    icg_attr = str(cdef.attributes.get("clock_gating_integrated_cell", "")) if cdef else ""
    cname_up = (gate.cell_name or (ir_inst.cell_or_module if ir_inst else "")).upper()
    if cfg.polarity == "active_low" or "negedge" in icg_attr.lower() or "ICGN" in cname_up or "TYPEB" in cname_up:
        icg_type = "Type-B"
    elif cfg.polarity == "active_high":
        icg_type = "Type-A"
    else:
        # Check structural NOR/OR output gate if discrete latch
        has_neg_out = any(
            0 <= fo < len(fm.gates) and fm.gates[fo].gate_type in (GateType.NOR, GateType.OR)
            for fo in gate.fanouts
        )
        icg_type = "Type-B" if has_neg_out else "Type-A"

    # Classify current TE connectivity in DesignIR
    te_status = "missing"
    if ir_inst is not None and mod is not None:
        if te_pin is not None and te_pin in ir_inst.connections:
            refs = ir_inst.connections[te_pin]
            te_status = _classify_icg_signal_refs(mod, refs, reg_se, cfg.enable_signal, cfg.test_enable_signal)
        elif te_pin is None and en_pin in ir_inst.connections:
            st = _classify_icg_signal_refs(mod, ir_inst.connections[en_pin], reg_se, cfg.enable_signal, cfg.test_enable_signal)
            te_status = st if st in ("scan_enable", "test_enable", "or") else "missing"

    return IcgCellSpec(
        gate_id=gid,
        hier_instance=inst_path,
        cell_name=gate.cell_name or (ir_inst.cell_or_module if ir_inst else gate.gate_type.value),
        icg_type=icg_type,
        clock_pin=clk_pin,
        enable_pin=en_pin,
        te_pin=te_pin,
        te_status=te_status,
        module_name=mod.name if mod else "",
        source=source,
    )


def _classify_icg_signal_refs(
    mod: ModuleDef,
    refs: tuple[BitRef, ...],
    reg_se: set[str],
    se_sig: str,
    te_sig: str,
) -> str:
    if not refs:
        return "floating"
    b = refs[0]
    if b.is_constant:
        return "tied_1" if b.const_val == "1" else "tied_0"
    nname = b.net_name or ""
    if nname == se_sig or nname in reg_se:
        return "scan_enable"
    if nname == te_sig:
        return "test_enable"
    seen_nets: set[str] = set()
    queue = [nname]
    all_nets: set[str] = {nname}
    while queue and len(seen_nets) < 16:
        cur = queue.pop(0)
        if cur in seen_nets:
            continue
        seen_nets.add(cur)
        for inst in mod.instances.values():
            out_nets = {
                r.net_name
                for pn, rs in inst.connections.items()
                if pn.upper() in ("Y", "Z", "ZN", "Q", "OUT")
                for r in rs
                if r.net_name
            }
            if cur not in out_nets:
                continue
            cu = inst.cell_or_module.upper()
            if cur == nname and "TIE0" in cu:
                return "tied_0"
            if cur == nname and "TIE1" in cu:
                return "tied_1"
            if "OR" in cu or "BUF" in cu:
                in_nets = {
                    r.net_name
                    for pn, rs in inst.connections.items()
                    if pn.upper() not in ("Y", "Z", "ZN", "Q", "OUT")
                    for r in rs
                    if r.net_name
                }
                all_nets.update(in_nets)
                for nxt in in_nets:
                    if nxt not in seen_nets:
                        queue.append(nxt)
    if (all_nets & (reg_se | {se_sig})) and te_sig in all_nets:
        return "or"
    if all_nets & (reg_se | {se_sig}):
        return "scan_enable"
    if te_sig in all_nets:
        return "test_enable"
    return "internal"


def _resolve_or_register_test_clock(
    design: DesignIR,
    *,
    preferred_name: str,
    explicit: bool,
) -> str:
    top_mod = design.get_top_module()
    clks = design.attributes.setdefault("clocks", {})
    if not explicit and clks:
        for cname, meta in clks.items():
            if cname in top_mod.ports and (not isinstance(meta, Mapping) or meta.get("shift", True)):
                return str(cname)
    _ensure_top_input_port(top_mod, preferred_name)
    if preferred_name not in clks:
        clks[preferred_name] = {"off_state": "0", "period": 100.0, "shift": True, "capture": True}
    return preferred_name


def _build_hazard_from_finding(
    fm: FlatModel,
    design: DesignIR,
    cell_registry: CellLibraryRegistry | None,
    *,
    kind: str,
    rule_id: str,
    gate_id: int,
    pin_role: str,
    remediation: str,
    inactive_override: str | None = None,
) -> TestLogicHazardSpec | None:
    if gate_id < 0 or gate_id >= len(fm.gates):
        return None
    gate = fm.gates[gate_id]
    inst_path = gate.hier_instance or gate.name
    found = _lookup_instance_in_design(design, inst_path)
    if found is None:
        return None
    mod, ir_inst = found
    cdef = cell_registry.get_cell(ir_inst.cell_or_module) if cell_registry else None

    target_pin: str | None = None
    if cdef is not None:
        for pn, pd in cdef.pins.items():
            if pin_role == "clock" and pd.is_clock and pn in ir_inst.connections:
                target_pin = pn
                break
            if pin_role == "set" and pd.is_async_set and pn in ir_inst.connections:
                target_pin = pn
                break
            if pin_role == "reset" and pd.is_async_reset and pn in ir_inst.connections:
                target_pin = pn
                break
    if target_pin is None:
        candidates = {
            "clock": ("CK", "CKN", "CLK", "CP", "G"),
            "set": ("SN", "SETN", "SET", "S", "PRE"),
            "reset": ("RN", "RSTN", "RST_N", "RSTB", "CLRN", "RST", "CLR", "R"),
        }[pin_role]
        target_pin = next((c for c in candidates if c in ir_inst.connections), None)
    if target_pin is None:
        return None

    refs = ir_inst.connections.get(target_pin, ())
    if not refs or refs[0].is_constant or not refs[0].net_name:
        return None

    inactive_val: str | None = inactive_override
    if inactive_val is None and pin_role in ("set", "reset"):
        fan_idx = 2 if pin_role == "set" else 3
        ctrl_gid = gate.fanins[fan_idx] if len(gate.fanins) > fan_idx else None
        if ctrl_gid is not None and 0 <= ctrl_gid < len(fm.gates):
            inactive_val = _infer_async_inactive_state(fm, gate, ctrl_gid, f"{inst_path}/{target_pin}")
        else:
            up = target_pin.upper()
            inactive_val = "1" if up.endswith(("N", "B")) or "CLRN" in up or "RSTN" in up else "0"

    return TestLogicHazardSpec(
        kind=kind,
        rule_id=rule_id,
        hier_instance=inst_path,
        target_pin=target_pin,
        target_net=refs[0].net_name,
        module_name=mod.name,
        inactive_value=inactive_val,
        remediation=remediation,
    )


def _build_ram_we_hazard(
    fm: FlatModel,
    design: DesignIR,
    *,
    finding: Any,
    default_off: str,
    ctrl_sig: str,
) -> TestLogicHazardSpec | None:
    gate_id = finding.gate_id
    if gate_id is None or gate_id < 0 or gate_id >= len(fm.gates):
        return None
    gate = fm.gates[gate_id]
    inst_path = gate.hier_instance or gate.name
    found = _lookup_instance_in_design(design, inst_path)
    if found is None:
        return None
    mod, ir_inst = found
    we_pin = next(
        (pn for pn in ir_inst.connections if any(k in pn.upper() for k in ("WE", "WR", "WEN", "WEB", "RW"))),
        None,
    )
    if we_pin is None:
        return None
    refs = ir_inst.connections.get(we_pin, ())
    if not refs or refs[0].is_constant or not refs[0].net_name:
        return None
    wname = finding.hier_pin or refs[0].net_name
    wctrls = design.attributes.get("write_controls", {})
    if isinstance(wctrls, Mapping) and wname in wctrls and isinstance(wctrls[wname], Mapping):
        off_val = str(wctrls[wname].get("off_state", default_off))
    elif we_pin.upper().endswith(("N", "B")):
        off_val = "1"
    else:
        off_val = default_off
    return TestLogicHazardSpec(
        kind="ram_write",
        rule_id=finding.rule_id,
        hier_instance=inst_path,
        target_pin=we_pin,
        target_net=refs[0].net_name,
        module_name=mod.name,
        inactive_value=off_val,
        remediation=f"Disable RAM write '{we_pin}={off_val}' via '{ctrl_sig}'.",
    )


def _group_hazards_by_mod_net(
    design: DesignIR,
    hazards: Sequence[TestLogicHazardSpec],
    *,
    key_extra: Any = None,
) -> dict[tuple[str, ...], list[tuple[Instance, str]]]:
    groups: dict[tuple[str, ...], list[tuple[Instance, str]]] = {}
    for h in hazards:
        found = _lookup_instance_in_design(design, h.hier_instance)
        if found is None:
            continue
        mod, ir_inst = found
        refs = ir_inst.connections.get(h.target_pin, ())
        cur_net = refs[0].net_name if refs and not refs[0].is_constant else h.target_net
        if not cur_net:
            continue
        k = (mod.name, cur_net, str(key_extra(h))) if key_extra else (mod.name, cur_net)
        groups.setdefault(k, []).append((ir_inst, h.target_pin))
    return groups


def _make_const_ref(
    mod: ModuleDef,
    tie_cell: str | None,
    tie_out: str,
    val: str,
    prefix: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int]:
    if tie_cell is not None:
        tnet = f"{prefix}_{idx}_n"
        while tnet in mod.nets:
            idx += 1
            tnet = f"{prefix}_{idx}_n"
        mod.nets[tnet] = Net(name=tnet)
        tinst = f"{prefix}_{idx}"
        mod.instances[tinst] = Instance(
            name=tinst,
            cell_or_module=tie_cell,
            connections={tie_out: (BitRef(net_name=tnet),)},
        )
        return (BitRef(net_name=tnet),), idx + 1
    return (BitRef(const_val="1" if val == "1" else "0"),), idx


def _splice_shared_mux_bypass(
    *,
    mod: ModuleDef,
    orig_net: str,
    sink_targets: Sequence[tuple[Instance, str]],
    bypass_ref: tuple[BitRef, ...],
    ctrl_sig: str,
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    prefix: str,
    kind: str,
    idx: int,
) -> tuple[dict[str, Any] | None, int]:
    if not sink_targets or orig_net not in mod.nets:
        return None, idx
    cut_net = f"{prefix}_{idx}_n"
    while cut_net in mod.nets:
        idx += 1
        cut_net = f"{prefix}_{idx}_n"
    mod.nets[cut_net] = Net(name=cut_net)
    mux_inst = f"{prefix}_{idx}"
    mod.instances[mux_inst] = Instance(
        name=mux_inst,
        cell_or_module=mux_cell,
        connections={
            mux_in0: (BitRef(net_name=orig_net),),
            mux_in1: bypass_ref,
            mux_sel: (BitRef(net_name=ctrl_sig),),
            mux_out: (BitRef(net_name=cut_net),),
        },
    )
    for inst, pin in sink_targets:
        inst.connections[pin] = (BitRef(net_name=cut_net),)
    return {
        "kind": kind,
        "module": mod.name,
        "instance": mux_inst,
        "cell": mux_cell,
        "net_name": orig_net,
        "cut_net": cut_net,
        "targets": [f"{i.name}/{p}" for i, p in sink_targets],
        "control_signal": ctrl_sig,
    }, idx + 1


def _splice_shared_gate_disable(
    *,
    mod: ModuleDef,
    orig_net: str,
    sink_targets: Sequence[tuple[Instance, str]],
    inactive_val: str,
    ctrl_sig: str,
    cell_registry: CellLibraryRegistry | None,
    prefix: str,
    kind: str,
    idx: int,
) -> tuple[dict[str, Any] | None, int]:
    if not sink_targets or orig_net not in mod.nets:
        return None, idx
    cut_net = f"{prefix}_{idx}_n"
    while cut_net in mod.nets:
        idx += 1
        cut_net = f"{prefix}_{idx}_n"
    mod.nets[cut_net] = Net(name=cut_net)

    gate_inst = f"{prefix}_{idx}"
    if inactive_val == "1":
        or_c, or_a, or_b, or_y = _resolve_2in_cell(cell_registry, "or2", GateType.OR)
        mod.instances[gate_inst] = Instance(
            name=gate_inst,
            cell_or_module=or_c,
            connections={
                or_a: (BitRef(net_name=orig_net),),
                or_b: (BitRef(net_name=ctrl_sig),),
                or_y: (BitRef(net_name=cut_net),),
            },
        )
        gcell = or_c
    else:
        inv_c, inv_a, inv_y = _resolve_inv_cell(cell_registry)
        and_c, and_a, and_b, and_y = _resolve_2in_cell(cell_registry, "and2", GateType.AND)
        inv_net = f"{prefix}_{idx}_inv_n"
        while inv_net in mod.nets:
            idx += 1
            inv_net = f"{prefix}_{idx}_inv_n"
        mod.nets[inv_net] = Net(name=inv_net)
        mod.instances[f"{prefix}_{idx}_inv"] = Instance(
            name=f"{prefix}_{idx}_inv",
            cell_or_module=inv_c,
            connections={inv_a: (BitRef(net_name=ctrl_sig),), inv_y: (BitRef(net_name=inv_net),)},
        )
        mod.instances[gate_inst] = Instance(
            name=gate_inst,
            cell_or_module=and_c,
            connections={
                and_a: (BitRef(net_name=orig_net),),
                and_b: (BitRef(net_name=inv_net),),
                and_y: (BitRef(net_name=cut_net),),
            },
        )
        gcell = and_c

    for inst, pin in sink_targets:
        inst.connections[pin] = (BitRef(net_name=cut_net),)
    return {
        "kind": kind,
        "module": mod.name,
        "instance": gate_inst,
        "cell": gcell,
        "net_name": orig_net,
        "cut_net": cut_net,
        "targets": [f"{i.name}/{p}" for i, p in sink_targets],
        "control_signal": ctrl_sig,
    }, idx + 1


def _insert_mux_breaker_on_target(
    *,
    design: DesignIR,
    target_path: str,
    hint_net: str | None,
    ctrl_sig: str,
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    tie_cell: str | None,
    tie_out: str,
    break_val: str,
    idx: int,
) -> dict[str, Any] | None:
    """Insert a bypass MUX on a targeted instance pin or feedback net in ``design``."""
    parts = target_path.strip("/").split("/")
    mod: ModuleDef | None = None
    inst_obj: Instance | None = None
    pin_name: str | None = None

    # Attempt 1: inst_path/pin_name
    if len(parts) >= 2:
        found = _lookup_instance_in_design(design, "/".join(parts[:-1]))
        if found is not None and parts[-1] in found[1].connections:
            mod, inst_obj = found
            pin_name = parts[-1]

    # Attempt 2: hier_inst directly -> locate feedback input pin matching hint_net or first input pin
    if inst_obj is None:
        found = _lookup_instance_in_design(design, "/".join(parts))
        if found is not None:
            mod, inst_obj = found
            if hint_net:
                for pn, refs in inst_obj.connections.items():
                    if pn not in ("Y", "Z", "Q", "QN") and any(r.net_name == hint_net for r in refs):
                        pin_name = pn
                        break
            if pin_name is None:
                pin_name = next((p for p in inst_obj.connections if p not in ("Y", "Z", "Q", "QN")), None)

    if mod is None or inst_obj is None or pin_name is None:
        return None

    orig_refs = inst_obj.connections.get(pin_name, ())
    if not orig_refs or orig_refs[0].is_constant:
        return None

    orig_net = orig_refs[0].net_name
    local_ctrl = _ensure_signal_in_module(design, mod, ctrl_sig)
    cut_net = f"ts_loop_brk_{idx}_n"
    while cut_net in mod.nets:
        idx += 1
        cut_net = f"ts_loop_brk_{idx}_n"
    mod.nets[cut_net] = Net(name=cut_net)

    # Constant bypass signal driven by GEN_TIE0/1 (or direct constant BitRef)
    if tie_cell is not None:
        tie_inst_name = f"ts_loop_tie_{idx}"
        tie_net = f"ts_loop_tie_{idx}_n"
        mod.nets[tie_net] = Net(name=tie_net)
        mod.instances[tie_inst_name] = Instance(
            name=tie_inst_name,
            cell_or_module=tie_cell,
            connections={tie_out: (BitRef(net_name=tie_net),)},
        )
        bypass_ref = (BitRef(net_name=tie_net),)
    else:
        bypass_ref = (BitRef(const_val="1" if break_val == "1" else "0"),)

    mux_inst_name = f"ts_loop_mux_{idx}"
    is_output_pin = pin_name.upper() in ("Y", "Z", "ZN", "Q", "QN", "OUT", "O")

    if is_output_pin:
        # Output driver cut: inst.out -> cut_net -> MUX.A -> MUX.Y -> orig_refs
        inst_obj.connections[pin_name] = (BitRef(net_name=cut_net),)
        mux_conns = {
            mux_in0: (BitRef(net_name=cut_net),),
            mux_in1: bypass_ref,
            mux_sel: (BitRef(net_name=local_ctrl),),
            mux_out: orig_refs,
        }
    else:
        # Input feedback edge cut: orig_refs -> MUX.A -> MUX.Y(cut_net) -> inst.in
        mux_conns = {
            mux_in0: orig_refs,
            mux_in1: bypass_ref,
            mux_sel: (BitRef(net_name=local_ctrl),),
            mux_out: (BitRef(net_name=cut_net),),
        }
        inst_obj.connections[pin_name] = (BitRef(net_name=cut_net),)

    mod.instances[mux_inst_name] = Instance(
        name=mux_inst_name,
        cell_or_module=mux_cell,
        connections=mux_conns,
    )
    return {
        "module": mod.name,
        "mux_instance": mux_inst_name,
        "mux_cell": mux_cell,
        "target_pin": f"{inst_obj.name}/{pin_name}",
        "net_name": orig_net,
        "cut_net": cut_net,
        "control_signal": ctrl_sig,
    }


# =============================================================================
# Convenience Entry Points
# =============================================================================


def analyze_circuit_loops(
    flat_model: FlatModel | None,
    *,
    design: DesignIR | None = None,
    shift_values: Mapping[int, str] | None = None,
    handling_mode: str = "auto",
    include_sequential: bool = True,
) -> LoopAnalysisReport:
    """Analyze combinational and sequential loops in ``flat_model``."""
    return LoopAnalyzer().analyze(
        flat_model,
        design=design,
        shift_values=shift_values,
        handling_mode=handling_mode,
        include_sequential=include_sequential,
    )


def break_combinational_loops(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    control_signal: str = "test_en",
    loop_handling: str = "auto",
    explicit_breakers: Sequence[str] = (),
) -> LoopFixResult:
    """Break detected combinational loops by inserting test-mode MUX breakers into ``design``."""
    opts = TestabilityOptions(loop_handling=loop_handling, loop_control_signal=control_signal)
    return TestabilityFixer(options=opts).apply_loop_fixes(
        design,
        flat_model,
        cell_registry=cell_registry,
        explicit_breakers=explicit_breakers,
    )


def analyze_clock_gating(
    flat_model: FlatModel | None,
    *,
    design: DesignIR | None = None,
    cell_registry: CellLibraryRegistry | None = None,
    config: ClockGatingConfig | None = None,
    explicit_cells: Sequence[str] = (),
) -> list[IcgCellSpec]:
    """Analyze Integrated Clock Gating cells and TE pin connectivity."""
    return ClockGatingAnalyzer().analyze(
        flat_model,
        design=design,
        cell_registry=cell_registry,
        config=config,
        explicit_cells=explicit_cells,
    )


def plan_test_logic(
    ctx: DrcContext,
    *,
    options: TestabilityOptions | None = None,
    explicit_icg_cells: Sequence[str] = (),
) -> TestabilityFixPlan:
    """Plan ICG TE hookups and clock/set/reset/RAM testability fixes without mutating ``design``."""
    return TestabilityFixer(options=options).plan_test_logic(
        ctx,
        explicit_icg_cells=explicit_icg_cells,
    )


def apply_test_logic_fixes(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    options: TestabilityOptions | None = None,
    ctx: DrcContext | None = None,
    explicit_icg_cells: Sequence[str] = (),
) -> TestabilityFixResult:
    """Apply Phase 44 ICG TE hookups and clock/set/reset/RAM testability logic to ``design``."""
    return TestabilityFixer(options=options).apply_test_logic_fixes(
        design,
        flat_model,
        cell_registry=cell_registry,
        ctx=ctx,
        explicit_icg_cells=explicit_icg_cells,
    )


# =============================================================================
# Phase 45: BidiTristateAnalyzer & OE Gating Helpers
# =============================================================================


class BidiTristateAnalyzer:
    """Detects bidirectional INOUT ports and multi-driver tri-state buses for OE gating."""

    def analyze(
        self,
        fm: FlatModel | None,
        *,
        design: DesignIR | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        bidi_config: BidiGatingConfig | None = None,
        explicit_bidi_pins: Sequence[str] = (),
    ) -> BidiTristateReport:
        rep = BidiTristateReport()
        if fm is None or design is None:
            return rep

        cfg = bidi_config or BidiGatingConfig()
        top_mod = design.modules.get(design.top_module)
        bidi_ports: set[str] = set()
        if top_mod is not None:
            bidi_ports.update(pname for pname, p in top_mod.ports.items() if p.direction == PinDirection.INOUT)
        bidi_ports.update(str(p) for p in explicit_bidi_pins)
        if "bidi_pins" in design.attributes:
            bidi_ports.update(str(p) for p in design.attributes["bidi_pins"])

        tsd_by_id = {gid: g for gid, g in enumerate(fm.gates) if g.gate_type == GateType.TSD}
        rep.tristate_cells = sorted({g.hier_instance or g.name for g in tsd_by_id.values()})

        # Track TSD instances that drive INOUT POs (directly or via single/multi BUS -> PO)
        seen_bidi_insts: set[str] = set()
        for gid, gate in tsd_by_id.items():
            matched_port: str | None = None
            for fo in gate.fanouts:
                if fo < 0 or fo >= len(fm.gates):
                    continue
                fg = fm.gates[fo]
                if fg.gate_type == GateType.PO:
                    po_pin = _strip_bus(fg.hier_pin or fg.name).removeprefix("PO_")
                    if po_pin in bidi_ports:
                        matched_port = po_pin
                        break
                if fg.gate_type == GateType.BUS:
                    for bfo in fg.fanouts:
                        if 0 <= bfo < len(fm.gates) and fm.gates[bfo].gate_type == GateType.PO:
                            bg_pin = _strip_bus(fm.gates[bfo].hier_pin or fm.gates[bfo].name).removeprefix("PO_")
                            if bg_pin in bidi_ports:
                                matched_port = bg_pin
                                break
                if matched_port:
                    break
            if matched_port is None:
                continue
            spec = _build_tsd_site_spec(
                kind="bidi",
                bus_or_port=matched_port,
                gate=gate,
                design=design,
                cell_registry=cell_registry,
                pol_override=cfg.polarity,
                driver_index=len(rep.bidi_sites),
            )
            if spec is not None and spec.hier_instance not in seen_bidi_insts:
                seen_bidi_insts.add(spec.hier_instance)
                rep.bidi_sites.append(spec)

        # Inspect GateType.BUS with >= 2 TSD drivers
        for gid, gate in enumerate(fm.gates):
            if gate.gate_type != GateType.BUS:
                continue
            tsd_drivers = [fi for fi in gate.fanins if fi in tsd_by_id]
            if len(tsd_drivers) < 2:
                continue
            bus_name = gate.name.removeprefix("__bus_")
            for d_idx, td_gid in enumerate(tsd_drivers):
                td_gate = fm.gates[td_gid]
                spec = _build_tsd_site_spec(
                    kind="tristate_bus",
                    bus_or_port=bus_name,
                    gate=td_gate,
                    design=design,
                    cell_registry=cell_registry,
                    pol_override="auto",
                    driver_index=d_idx,
                )
                if spec is not None:
                    rep.tristate_bus_sites.append(spec)

        return rep


def _build_tsd_site_spec(
    *,
    kind: str,
    bus_or_port: str,
    gate: FlatGate,
    design: DesignIR,
    cell_registry: CellLibraryRegistry | None,
    pol_override: str,
    driver_index: int,
) -> BidiTristateSiteSpec | None:
    inst_path = gate.hier_instance or gate.name
    found = _lookup_instance_in_design(design, inst_path)
    if found is None:
        return None
    mod, ir_inst = found
    cdef = cell_registry.get_cell(ir_inst.cell_or_module) if cell_registry else None

    oe_pin: str | None = None
    inferred_pol = "active_high"
    if cdef is not None:
        ts_pin = next((p for p in cdef.pins.values() if p.three_state), None)
        ts_expr = (ts_pin.three_state or "").strip() if ts_pin else ""
        candidates = [p.name for p in cdef.pins.values() if p.direction == PinDirection.INPUT]
        oe_pin = next(
            (p for p in candidates if p.upper() in ("OE", "OEN", "OE_N", "OE_B", "EN", "ENA", "E")),
            candidates[1] if len(candidates) >= 2 else None,
        )
        if ts_expr and oe_pin:
            if f"!{oe_pin}" in ts_expr or f"~{oe_pin}" in ts_expr:
                inferred_pol = "active_high"
            elif oe_pin in ts_expr:
                inferred_pol = "active_low"
        elif oe_pin and oe_pin.upper().endswith(("N", "B")):
            inferred_pol = "active_low"
    else:
        oe_pin = next(
            (p for p in ir_inst.connections if p.upper() in ("OE", "OEN", "OE_N", "OE_B", "EN", "ENA", "E")),
            None,
        )
        if oe_pin and oe_pin.upper().endswith(("N", "B")):
            inferred_pol = "active_low"

    if oe_pin is None or oe_pin not in ir_inst.connections:
        return None
    refs = ir_inst.connections[oe_pin]
    oe_net = refs[0].net_name if refs and refs[0].net_name else ""
    pol = inferred_pol if pol_override == "auto" else pol_override

    already_gated = any(
        (ed.get("instance") == f"{inst_path}" or ed.get("target") == f"{ir_inst.name}/{oe_pin}")
        and ed.get("kind") in ("bidi", "tristate_bus")
        for ed in design.attributes.get("_test_logic_applied", ())
    )
    if not already_gated and oe_net.startswith(("ts_bidi_", "ts_tri_")):
        already_gated = True

    return BidiTristateSiteSpec(
        kind=kind,
        bus_or_port=bus_or_port,
        hier_instance=inst_path,
        cell_name=ir_inst.cell_or_module,
        module_name=mod.name,
        oe_pin=oe_pin,
        oe_net=oe_net,
        polarity=pol,
        gated=already_gated,
        driver_index=driver_index,
    )


def _ensure_scan_enable_registered(design: DesignIR, sig_name: str) -> None:
    dsigs = design.attributes.setdefault("dft_signals", {})
    if not any(isinstance(m, Mapping) and m.get("signal_type") == "scan_enable" for m in dsigs.values()):
        dsigs[sig_name] = {
            "signal_type": "scan_enable",
            "port_name": sig_name,
            "active_polarity": "1",
        }


def _get_or_create_inv_net(
    mod: ModuleDef,
    sig_net: str,
    cell_registry: CellLibraryRegistry | None,
    inv_cache: dict[tuple[str, str], str],
    tag: str,
) -> str:
    key = (mod.name, sig_net)
    if key in inv_cache and inv_cache[key] in mod.nets:
        return inv_cache[key]
    inv_c, inv_a, inv_y = _resolve_inv_cell(cell_registry)
    inv_net = f"ts_inv_{tag}_n"
    n_idx = 1
    while inv_net in mod.nets:
        n_idx += 1
        inv_net = f"ts_inv_{tag}_{n_idx}_n"
    mod.nets[inv_net] = Net(name=inv_net)
    inv_inst = f"ts_inv_{tag}" if n_idx == 1 else f"ts_inv_{tag}_{n_idx}"
    mod.instances[inv_inst] = Instance(
        name=inv_inst,
        cell_or_module=inv_c,
        connections={inv_a: (BitRef(net_name=sig_net),), inv_y: (BitRef(net_name=inv_net),)},
    )
    inv_cache[key] = inv_net
    return inv_net


def _gate_tristate_oe_pin(
    *,
    mod: ModuleDef,
    ir_inst: Instance,
    oe_pin: str,
    polarity: str,
    ctrl_sig: str,
    active_in_shift: bool,
    cell_registry: CellLibraryRegistry | None,
    inv_cache: dict[tuple[str, str], str],
    prefix: str,
    kind: str,
    idx: int,
) -> tuple[dict[str, Any] | None, int]:
    orig_refs = ir_inst.connections.get(oe_pin)
    if not orig_refs:
        return None, idx
    orig_net = orig_refs[0].net_name or ""
    use_or = (polarity == "active_low" and not active_in_shift) or (polarity == "active_high" and active_in_shift)
    out_net = f"{prefix}_oe_{idx}_n"
    while out_net in mod.nets:
        idx += 1
        out_net = f"{prefix}_oe_{idx}_n"
    mod.nets[out_net] = Net(name=out_net)

    if use_or:
        c, a, b, y = _resolve_2in_cell(cell_registry, "or2", GateType.OR)
        gate_name = f"{prefix}_or_{idx}"
        rhs_ref = (BitRef(net_name=ctrl_sig),)
    else:
        inv_net = _get_or_create_inv_net(mod, ctrl_sig, cell_registry, inv_cache, ctrl_sig)
        c, a, b, y = _resolve_2in_cell(cell_registry, "and2", GateType.AND)
        gate_name = f"{prefix}_and_{idx}"
        rhs_ref = (BitRef(net_name=inv_net),)

    mod.instances[gate_name] = Instance(
        name=gate_name,
        cell_or_module=c,
        connections={a: orig_refs, b: rhs_ref, y: (BitRef(net_name=out_net),)},
    )
    ir_inst.connections[oe_pin] = (BitRef(net_name=out_net),)
    return {
        "kind": kind,
        "module": mod.name,
        "instance": gate_name,
        "target": f"{ir_inst.name}/{oe_pin}",
        "cell": c,
        "net_name": orig_net,
        "cut_net": out_net,
        "control_signal": ctrl_sig,
    }, idx + 1


def _gate_mutex_tristate_driver(
    *,
    mod: ModuleDef,
    ir_inst: Instance,
    oe_pin: str,
    polarity: str,
    ctrl_sig: str,
    is_first: bool,
    prev_busy_net: str | None,
    is_last: bool,
    cell_registry: CellLibraryRegistry | None,
    inv_cache: dict[tuple[str, str], str],
    idx: int,
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Gate driver so shift keeps driver 0 active and capture proves mutual exclusion."""
    orig_refs = ir_inst.connections.get(oe_pin)
    if not orig_refs:
        return None, prev_busy_net, idx
    orig_net = orig_refs[0].net_name or ""

    # Convert to canonical active-high enable net
    if polarity == "active_low":
        act_in_net = f"ts_tri_act_{idx}_n"
        mod.nets[act_in_net] = Net(name=act_in_net)
        ic, ia, iy = _resolve_inv_cell(cell_registry)
        mod.instances[f"ts_tri_act_inv_{idx}"] = Instance(
            name=f"ts_tri_act_inv_{idx}",
            cell_or_module=ic,
            connections={ia: orig_refs, iy: (BitRef(net_name=act_in_net),)},
        )
        act_in_ref = (BitRef(net_name=act_in_net),)
        idx += 1
    else:
        act_in_ref = orig_refs

    if is_first:
        oc, oa, ob, oy = _resolve_2in_cell(cell_registry, "or2", GateType.OR)
        eff_net = f"ts_tri_eff_{idx}_n"
        while eff_net in mod.nets:
            idx += 1
            eff_net = f"ts_tri_eff_{idx}_n"
        mod.nets[eff_net] = Net(name=eff_net)
        gname = f"ts_tri_or_{idx}"
        mod.instances[gname] = Instance(
            name=gname,
            cell_or_module=oc,
            connections={oa: act_in_ref, ob: (BitRef(net_name=ctrl_sig),), oy: (BitRef(net_name=eff_net),)},
        )
        next_busy = eff_net
        edited_cell = oc
        idx += 1
    else:
        ac, aa, ab, ay = _resolve_2in_cell(cell_registry, "and2", GateType.AND)
        inv_se = _get_or_create_inv_net(mod, ctrl_sig, cell_registry, inv_cache, ctrl_sig)
        sh_off_net = f"ts_tri_shoff_{idx}_n"
        mod.nets[sh_off_net] = Net(name=sh_off_net)
        mod.instances[f"ts_tri_shoff_{idx}"] = Instance(
            name=f"ts_tri_shoff_{idx}",
            cell_or_module=ac,
            connections={aa: act_in_ref, ab: (BitRef(net_name=inv_se),), ay: (BitRef(net_name=sh_off_net),)},
        )
        assert prev_busy_net is not None
        inv_busy = _get_or_create_inv_net(mod, prev_busy_net, cell_registry, inv_cache, f"busy_{idx}")
        eff_net = f"ts_tri_eff_{idx}_n"
        while eff_net in mod.nets:
            idx += 1
            eff_net = f"ts_tri_eff_{idx}_n"
        mod.nets[eff_net] = Net(name=eff_net)
        gname = f"ts_tri_mutex_{idx}"
        mod.instances[gname] = Instance(
            name=gname,
            cell_or_module=ac,
            connections={aa: (BitRef(net_name=sh_off_net),), ab: (BitRef(net_name=inv_busy),), ay: (BitRef(net_name=eff_net),)},
        )
        idx += 1
        edited_cell = ac
        if is_last:
            next_busy = prev_busy_net
        else:
            oc, oa, ob, oy = _resolve_2in_cell(cell_registry, "or2", GateType.OR)
            next_busy = f"ts_tri_busy_{idx}_n"
            mod.nets[next_busy] = Net(name=next_busy)
            mod.instances[f"ts_tri_busy_{idx}"] = Instance(
                name=f"ts_tri_busy_{idx}",
                cell_or_module=oc,
                connections={oa: (BitRef(net_name=prev_busy_net),), ob: (BitRef(net_name=eff_net),), oy: (BitRef(net_name=next_busy),)},
            )
            idx += 1

    if polarity == "active_low":
        ic, ia, iy = _resolve_inv_cell(cell_registry)
        final_net = f"ts_tri_oen_{idx}_n"
        mod.nets[final_net] = Net(name=final_net)
        mod.instances[f"ts_tri_oen_inv_{idx}"] = Instance(
            name=f"ts_tri_oen_inv_{idx}",
            cell_or_module=ic,
            connections={ia: (BitRef(net_name=eff_net),), iy: (BitRef(net_name=final_net),)},
        )
        ir_inst.connections[oe_pin] = (BitRef(net_name=final_net),)
        idx += 1
    else:
        ir_inst.connections[oe_pin] = (BitRef(net_name=eff_net),)

    return {
        "kind": "tristate_bus",
        "module": mod.name,
        "instance": gname,
        "target": f"{ir_inst.name}/{oe_pin}",
        "cell": edited_cell,
        "net_name": orig_net,
        "cut_net": eff_net,
        "control_signal": ctrl_sig,
    }, next_busy, idx


def _inject_bidi_force_z(procfile: ProcFileDocument, bidi_ports: Sequence[str]) -> list[str]:
    added: list[str] = []
    for port in bidi_ports:
        procfile.shift_constraints[port] = "Z"
    for pname in ("load_unload", "shift"):
        proc = procfile.procedures.get(pname)
        if proc is None:
            continue
        for port in bidi_ports:
            updated = False
            for idx, st in enumerate(proc.statements):
                if isinstance(st, ForceStmt) and _strip_bus(st.pin) == port:
                    proc.statements[idx] = ForceStmt(pin=port, value="Z")
                    updated = True
            if not updated:
                insert_pos = next(
                    (i for i, st in enumerate(proc.statements) if isinstance(st, (ApplyStmt, CycleStmt))),
                    len(proc.statements),
                )
                proc.statements.insert(insert_pos, ForceStmt(pin=port, value="Z"))
            if f"{pname}:{port}=Z" not in added:
                added.append(f"{pname}:{port}=Z")
    return added


def analyze_bidi_tristate(
    flat_model: FlatModel | None,
    *,
    design: DesignIR | None = None,
    cell_registry: CellLibraryRegistry | None = None,
    bidi_config: BidiGatingConfig | None = None,
    explicit_bidi_pins: Sequence[str] = (),
) -> BidiTristateReport:
    """Analyze bidirectional INOUT ports and multi-driver tri-state buses."""
    return BidiTristateAnalyzer().analyze(
        flat_model,
        design=design,
        cell_registry=cell_registry,
        bidi_config=bidi_config,
        explicit_bidi_pins=explicit_bidi_pins,
    )


def apply_bidi_tristate_fixes(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    options: TestabilityOptions | None = None,
    procfile: ProcFileDocument | None = None,
    explicit_bidi_pins: Sequence[str] = (),
) -> TestabilityFixResult:
    """Apply Phase 45 bidirectional & tri-state OE gating to ``design`` and ``procfile``."""
    return TestabilityFixer(options=options).apply_bidi_tristate_fixes(
        design,
        flat_model,
        cell_registry=cell_registry,
        procfile=procfile,
        explicit_bidi_pins=explicit_bidi_pins,
    )
