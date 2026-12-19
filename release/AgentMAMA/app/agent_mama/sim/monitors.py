"""Tessent Runtime Clock & Parallel Shift Cell Monitors (Phase 67, M085).

Implements:
- ``ClockPeriodMonitor``: Attaches ``EventSimulationKernel`` watchers to clocks
  and OCC fast-clock nets, enforcing 1% period tolerance over
  ``TESSENT_CLOCK_MONITOR_CYCLES`` and checking OCC capture vs. shift gating.
- ``ParallelShiftMonitor``: Implements ``SIM_PARALLEL_MONITOR`` and
  ``SIM_SHIFT_DEBUG``, comparing every internal scan cell (``0..N-1``) after
  each serial shift clock against golden shift-pipeline expectations so serial
  shift faults pinpoint exact ``(chain_name, cell_idx, hier_instance, shift_cycle)``
  before reaching ``scan_out``.

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
``agent_mama.sim.event_kernel``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.sim.event_kernel import EventSimulationKernel, normalize_logic4


@dataclass(frozen=True, slots=True)
class MonitorOptions:
    """Configuration controlling Phase 67 runtime monitors."""

    clock_monitor: bool = False
    parallel_monitor: bool = False
    shift_debug: bool = False
    clock_tolerance_pct: float = 1.0
    clock_monitor_cycles: int = 10
    fail_on_clock_violation: bool = True
    stop_on_first_shift_bug: bool = False
    occ_clock_periods_ps: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ClockViolationRecord:
    """Detected clock-period tolerance or OCC fast-clock transition violation."""

    clock_name: str
    kind: str  # "PERIOD" | "OCC_GLITCH" | "OCC_BURST"
    cycle_idx: int
    observed_ps: int
    expected_ps: int
    tolerance_ps: float
    time_ps: int

    def format_line(self) -> str:
        return (
            f"// [CLK_MON] ERROR ({self.kind}) {self.clock_name} cycle={self.cycle_idx} at {self.time_ps}ps: "
            f"observed={self.observed_ps}ps, expected={self.expected_ps}ps (+/-{self.tolerance_ps:.1f}ps)"
        )


@dataclass(frozen=True, slots=True)
class ShiftCellMismatch:
    """Localized internal scan-cell mismatch captured during serial shift."""

    pattern_id: int
    phase: str  # "LOAD" | "UNLOAD"
    chain_name: str
    shift_cycle: int
    cell_idx: int
    hier_instance: str
    expected_bit: str
    actual_bit: str
    time_ps: int

    def format_line(self) -> str:
        return (
            f"// [PARALLEL_MON] MISMATCH pat={self.pattern_id} phase={self.phase} "
            f"chain={self.chain_name} cycle={self.shift_cycle} cell[{self.cell_idx}]={self.hier_instance} "
            f"exp={self.expected_bit} got={self.actual_bit} at {self.time_ps}ps"
        )


@dataclass(frozen=True, slots=True)
class ShiftCycleTrace:
    """Per-shift-cycle debug vector emitted when ``SIM_SHIFT_DEBUG`` is active."""

    pattern_id: int
    phase: str
    chain_name: str
    shift_cycle: int
    expected_vec: str
    actual_vec: str
    time_ps: int

    def format_line(self) -> str:
        return (
            f"// [SHIFT_DEBUG] pat={self.pattern_id} phase={self.phase} chain={self.chain_name} "
            f"cycle={self.shift_cycle}: exp={self.expected_vec} act={self.actual_vec} ({self.time_ps}ps)"
        )


@dataclass(frozen=True, slots=True)
class MonitorReport:
    """Consolidated report from clock & parallel shift monitors."""

    clock_violations: tuple[ClockViolationRecord, ...] = ()
    shift_mismatches: tuple[ShiftCellMismatch, ...] = ()
    shift_traces: tuple[ShiftCycleTrace, ...] = ()
    clock_edges_checked: int = 0
    shift_cycles_checked: int = 0

    @property
    def has_errors(self) -> bool:
        return bool(self.clock_violations or self.shift_mismatches)

    def format_lines(self) -> list[str]:
        out: list[str] = []
        for cv in self.clock_violations:
            out.append(cv.format_line())
        for sm in self.shift_mismatches:
            out.append(sm.format_line())
        for st in self.shift_traces:
            out.append(st.format_line())
        return out

    def format_summary(self) -> str:
        return (
            f"// Note: monitors: clock_edges={self.clock_edges_checked}, "
            f"clock_violations={len(self.clock_violations)}, "
            f"shift_cycles={self.shift_cycles_checked}, "
            f"shift_mismatches={len(self.shift_mismatches)}."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "clock_edges_checked": self.clock_edges_checked,
            "clock_violation_count": len(self.clock_violations),
            "shift_cycles_checked": self.shift_cycles_checked,
            "shift_mismatch_count": len(self.shift_mismatches),
            "clock_violations": [
                {
                    "clock_name": cv.clock_name,
                    "kind": cv.kind,
                    "cycle_idx": cv.cycle_idx,
                    "observed_ps": cv.observed_ps,
                    "expected_ps": cv.expected_ps,
                    "tolerance_ps": cv.tolerance_ps,
                    "time_ps": cv.time_ps,
                }
                for cv in self.clock_violations
            ],
            "shift_mismatches": [
                {
                    "pattern_id": sm.pattern_id,
                    "phase": sm.phase,
                    "chain_name": sm.chain_name,
                    "shift_cycle": sm.shift_cycle,
                    "cell_idx": sm.cell_idx,
                    "hier_instance": sm.hier_instance,
                    "expected_bit": sm.expected_bit,
                    "actual_bit": sm.actual_bit,
                    "time_ps": sm.time_ps,
                }
                for sm in self.shift_mismatches
            ],
        }


class ClockPeriodMonitor:
    """Monitors clock period 1% tolerance & OCC fast-clock behavior on ``EventSimulationKernel``."""

    def __init__(self, options: MonitorOptions | None = None) -> None:
        self.options = options or MonitorOptions(clock_monitor=True)
        self.violations: list[ClockViolationRecord] = []
        self.edges_checked: int = 0
        self._last_edge_ps: dict[str, int] = {}
        self._edge_counts: dict[str, int] = {}
        self._attached: list[tuple[EventSimulationKernel, str, Any]] = []

    def attach(
        self,
        kernel: EventSimulationKernel,
        clock_periods_ps: Mapping[str, int],
        *,
        clock_off_states: Mapping[str, str] = (),
        scan_enable_nets: Sequence[str] = (),
        occ_clocks: Sequence[str] = (),
    ) -> None:
        """Install edge-triggered watchers on ``clock_periods_ps`` and ``occ_clock_periods_ps``."""
        merged_clocks: dict[str, int] = dict(clock_periods_ps)
        merged_clocks.update(self.options.occ_clock_periods_ps)
        occ_set = set(occ_clocks) | set(self.options.occ_clock_periods_ps.keys())
        off_map = dict(clock_off_states or {})
        net_names = set(kernel.circuit.name_to_net_id.keys())
        se_nets = [s for s in scan_enable_nets if s in net_names]

        for clk_name, exp_period_ps in merged_clocks.items():
            if clk_name not in net_names or exp_period_ps <= 0:
                continue
            off_val = normalize_logic4(off_map.get(clk_name, "0"))
            active_target = "1" if off_val == "0" else "0"
            is_occ = clk_name in occ_set

            def _make_cb(cn: str, exp_ps: int, tgt: str, occ_flag: bool):
                def _on_edge(_sig: str, old_v: str, new_v: str, t_ps: int) -> None:
                    if new_v != tgt or old_v == new_v:
                        return
                    if occ_flag:
                        for se_n in se_nets:
                            if kernel.measure(se_n) == "1":
                                self.violations.append(
                                    ClockViolationRecord(
                                        clock_name=cn,
                                        kind="OCC_GLITCH",
                                        cycle_idx=self._edge_counts.get(cn, 0),
                                        observed_ps=0,
                                        expected_ps=exp_ps,
                                        tolerance_ps=round(exp_ps * (self.options.clock_tolerance_pct / 100.0), 4),
                                        time_ps=t_ps,
                                    )
                                )
                                break

                    cnt = self._edge_counts.get(cn, 0)
                    prev_t = self._last_edge_ps.get(cn)
                    if prev_t is not None and 1 <= cnt <= max(1, self.options.clock_monitor_cycles):
                        dt = t_ps - prev_t
                        tol = exp_ps * (self.options.clock_tolerance_pct / 100.0)
                        self.edges_checked += 1
                        if abs(dt - exp_ps) > tol:
                            self.violations.append(
                                ClockViolationRecord(
                                    clock_name=cn,
                                    kind="OCC_BURST" if occ_flag else "PERIOD",
                                    cycle_idx=cnt,
                                    observed_ps=dt,
                                    expected_ps=exp_ps,
                                    tolerance_ps=round(tol, 4),
                                    time_ps=t_ps,
                                )
                            )
                    self._last_edge_ps[cn] = t_ps
                    self._edge_counts[cn] = cnt + 1

                return _on_edge

            cb = _make_cb(clk_name, int(exp_period_ps), active_target, is_occ)
            kernel.add_watcher(clk_name, cb)
            self._attached.append((kernel, clk_name, cb))

    def detach_all(self) -> None:
        for kernel, clk_name, cb in self._attached:
            kernel.remove_watcher(clk_name, cb)
        self._attached.clear()


class ParallelShiftMonitor:
    """Monitors every internal scan cell per shift cycle during serial LOAD/UNLOAD (M085)."""

    def __init__(self, options: MonitorOptions | None = None) -> None:
        self.options = options or MonitorOptions(parallel_monitor=True)
        self.mismatches: list[ShiftCellMismatch] = []
        self.traces: list[ShiftCycleTrace] = []
        self.cycles_checked: int = 0
        self._expected_pipelines: dict[str, list[str]] = {}

    @staticmethod
    def _read_cell_bit(kernel: EventSimulationKernel, nid: int | None) -> str:
        if nid is None:
            return "X"
        nd = kernel.circuit.nodes[nid]
        if nd.output_net_id is not None:
            return kernel.circuit.nets[nd.output_net_id].value
        return kernel.read_dff(nid)

    def begin_load(
        self,
        kernel: EventSimulationKernel,
        chain_dff_map: Mapping[str, Sequence[int | None]],
    ) -> None:
        """Snapshot starting internal cell values cleanly before serial ``LOAD``."""
        self._expected_pipelines.clear()
        for cname, node_ids in chain_dff_map.items():
            self._expected_pipelines[cname] = [
                self._read_cell_bit(kernel, nid)
                for nid in node_ids
            ]

    def begin_unload(
        self,
        kernel: EventSimulationKernel,
        chain_dff_map: Mapping[str, Sequence[int | None]],
        scan_unloads: Mapping[str, str],
    ) -> None:
        """Initialize golden expected cells for serial ``UNLOAD`` from ``scan_unloads``."""
        self._expected_pipelines.clear()
        for cname, node_ids in chain_dff_map.items():
            exp_bits = scan_unloads.get(cname, "")
            init_vec: list[str] = []
            for idx, nid in enumerate(node_ids):
                if idx < len(exp_bits) and exp_bits[idx].upper() in ("0", "1"):
                    init_vec.append(exp_bits[idx].upper())
                elif nid is not None:
                    init_vec.append(self._read_cell_bit(kernel, nid))
                else:
                    init_vec.append("X")
            self._expected_pipelines[cname] = init_vec

    def check_shift_step(
        self,
        *,
        pattern_id: int,
        phase: str,
        shift_cycle: int,
        shifted_in_bits: Mapping[str, str],
        kernel: EventSimulationKernel,
        chain_dff_map: Mapping[str, Sequence[int | None]],
        chain_cells: Mapping[str, Sequence[Any]],
    ) -> list[ShiftCellMismatch]:
        """Advance golden shift register one clock and compare every scan cell."""
        step_mismatches: list[ShiftCellMismatch] = []
        self.cycles_checked += 1

        for cname, node_ids in chain_dff_map.items():
            if not node_ids or cname not in self._expected_pipelines:
                continue
            prev_exp = self._expected_pipelines[cname]
            in_bit = normalize_logic4(shifted_in_bits.get(cname, "0"))
            new_exp = [in_bit, *prev_exp[:-1]] if len(prev_exp) > 1 else [in_bit]
            self._expected_pipelines[cname] = new_exp

            actual_vec_chars: list[str] = []
            entries = chain_cells.get(cname, ())
            for cidx, nid in enumerate(node_ids):
                act = self._read_cell_bit(kernel, nid)
                actual_vec_chars.append(act)
                exp = new_exp[cidx]
                if exp in ("0", "1") and act != exp:
                    hier = (
                        entries[cidx].hier_instance
                        if cidx < len(entries) and hasattr(entries[cidx], "hier_instance")
                        else f"cell_{cidx}"
                    )
                    mm = ShiftCellMismatch(
                        pattern_id=pattern_id,
                        phase=phase,
                        chain_name=cname,
                        shift_cycle=shift_cycle,
                        cell_idx=cidx,
                        hier_instance=hier,
                        expected_bit=exp,
                        actual_bit=act,
                        time_ps=kernel.now_ps,
                    )
                    step_mismatches.append(mm)
                    self.mismatches.append(mm)

            if self.options.shift_debug:
                self.traces.append(
                    ShiftCycleTrace(
                        pattern_id=pattern_id,
                        phase=phase,
                        chain_name=cname,
                        shift_cycle=shift_cycle,
                        expected_vec="".join(new_exp),
                        actual_vec="".join(actual_vec_chars),
                        time_ps=kernel.now_ps,
                    )
                )

        return step_mismatches


__all__ = [
    "ClockPeriodMonitor",
    "ClockViolationRecord",
    "MonitorOptions",
    "MonitorReport",
    "ParallelShiftMonitor",
    "ShiftCellMismatch",
    "ShiftCycleTrace",
]
