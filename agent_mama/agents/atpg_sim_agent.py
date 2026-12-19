"""Layer-4 ATPG & Simulation Debug Agent (Phase 81, M103).

Drives fault generation, ATPG pattern generation, AU/UC/UO coverage optimization,
parallel & serial Verilog testbench simulation, Clock Monitor checks, and
failure diagnosis cleanly without hardcoded design assumptions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_mama.core.models import FaultStatistics


@dataclass(slots=True)
class AtpgCoverageSummary:
    """Fault grading and pattern count metrics returned by ``AtpgSimAgent``."""

    fault_type: str
    pattern_count: int
    total_faults: int
    detected_faults: int
    au_count: int
    uc_count: int
    uo_count: int
    test_coverage_pct: float
    fault_coverage_pct: float
    atpg_effectiveness_pct: float
    optimization_passes: int
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SimVerificationSummary:
    """Parallel or serial testbench simulation outcome & mismatch diagnostics."""

    mode: str
    passed: bool
    patterns_simulated: int
    mismatch_count: int
    clock_violations: int
    shift_mismatches: int
    timing_violations: int
    vcd_path: str | None = None
    diagnosis_report: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AtpgSimAgent:
    """Optimizes ATPG coverage and verifies Parallel + Serial simulations."""

    name: str = "AtpgSimAgent"

    def run_atpg(
        self,
        runtime: Any,
        *,
        fault_type: str = "stuck",
        target_coverage_pct: float = 95.0,
        optimize_coverage: bool = True,
    ) -> AtpgCoverageSummary:
        """Create faults, run deterministic ATPG, and attempt AU/UC/UO coverage optimization."""
        notes: list[str] = []
        runtime.eval(f"set_fault_type {fault_type}")
        runtime.eval("create_faults")
        runtime.eval("create_patterns -auto")

        passes = 1
        stats = FaultStatistics.from_faults(runtime.session.faults)
        au = sum(v for k, v in stats.by_class.items() if k == "AU" or k.startswith("AU."))
        uc = stats.by_class.get("UC", 0)
        uo = stats.by_class.get("UO", 0)

        if optimize_coverage and stats.test_coverage_pct < target_coverage_pct and (au + uc + uo > 0 or stats.total_faults > 0):
            # Optimization pass: expand pattern abort/capture effort if any faults remained AU/UC/UO
            try:
                runtime.eval("set_atpg_limits -abort_limit 100 -capture_cycles 4")
                notes.append("Raised abort_limit=100, capture_cycles=4 for AU/UC/UO recovery.")
            except Exception:
                pass
            runtime.eval("create_patterns -deterministic")
            passes += 1
            stats = FaultStatistics.from_faults(runtime.session.faults)
            au = sum(v for k, v in stats.by_class.items() if k == "AU" or k.startswith("AU."))
            uc = stats.by_class.get("UC", 0)
            uo = stats.by_class.get("UO", 0)

        runtime.eval("report_statistics")
        pat_count = len(runtime.session.pattern_set.patterns) if runtime.session.pattern_set is not None else 0
        notes.append(
            f"ATPG completed in {passes} pass(es): patterns={pat_count}, "
            f"test_coverage={stats.test_coverage_pct}%, AU={au}, UC={uc}, UO={uo}."
        )
        return AtpgCoverageSummary(
            fault_type=fault_type,
            pattern_count=pat_count,
            total_faults=stats.total_faults,
            detected_faults=stats.detected_faults,
            au_count=au,
            uc_count=uc,
            uo_count=uo,
            test_coverage_pct=stats.test_coverage_pct,
            fault_coverage_pct=stats.fault_coverage_pct,
            atpg_effectiveness_pct=stats.atpg_effectiveness_pct,
            optimization_passes=passes,
            notes=notes,
        )

    def run_simulations(
        self,
        runtime: Any,
        *,
        output_dir: str | Path,
        top_module: str = "top",
        verify_serial: bool = True,
    ) -> tuple[SimVerificationSummary, SimVerificationSummary | None]:
        """Export Parallel & Serial testbenches, simulate both, and diagnose any mismatch."""
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        par_tb = out / f"{top_module}_parallel_tb.v"
        ser_tb = out / f"{top_module}_serial_tb.v"

        runtime.eval(f"write_patterns {{{par_tb}}} -verilog -parallel -replace")
        par_summary = self._simulate_single(runtime, mode="parallel", tb_path=par_tb)

        ser_summary: SimVerificationSummary | None = None
        if verify_serial:
            runtime.eval(f"write_patterns {{{ser_tb}}} -verilog -serial -replace")
            ser_summary = self._simulate_single(runtime, mode="serial", tb_path=ser_tb)

        return par_summary, ser_summary

    def _simulate_single(self, runtime: Any, *, mode: str, tb_path: Path) -> SimVerificationSummary:
        flag = "-serial" if mode == "serial" else "-parallel"
        runtime.eval(f"run_testbench_simulations {{{tb_path}}} {flag} -clock_monitor")
        res = getattr(runtime.dispatcher, "last_simulation_result", None)
        if res is None:
            return SimVerificationSummary(
                mode=mode,
                passed=False,
                patterns_simulated=0,
                mismatch_count=0,
                clock_violations=0,
                shift_mismatches=0,
                timing_violations=0,
                diagnosis_report="No SimulationResult recorded.",
            )

        mr = getattr(res, "monitor_report", None)
        clk_v = len(getattr(mr, "clock_violations", ())) if mr is not None else 0
        sh_m = len(getattr(mr, "shift_mismatches", ())) if mr is not None else 0
        tim_v = len(getattr(res, "timing_violations", ()))
        mm_cnt = len(getattr(res, "mismatches", ()))

        diag_txt = ""
        if not res.passed or mm_cnt > 0:
            try:
                diag_txt = runtime.eval("analyze_simulation_mismatches")
            except Exception:
                diag_txt = "; ".join(str(m) for m in list(res.mismatches)[:10])

        return SimVerificationSummary(
            mode=mode,
            passed=bool(res.passed) and clk_v == 0 and sh_m == 0,
            patterns_simulated=int(res.patterns_simulated),
            mismatch_count=mm_cnt,
            clock_violations=clk_v,
            shift_mismatches=sh_m,
            timing_violations=tim_v,
            vcd_path=str(res.vcd_path) if getattr(res, "vcd_path", None) else None,
            diagnosis_report=diag_txt,
        )
