"""Stage H ATPG Engine: Chain Test & Phase 1 Random Simulation (Phase 53, M067).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``. Must not import ``dft``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
from typing import Any, Mapping, Sequence

from agent_mama.atpg.bit_parallel_sim import BitParallelFaultSimulator, FaultSimResult
from agent_mama.atpg.compactor import (
    AtpgFillOptions,
    CompactionOptions,
    CompactionResult,
    MultipleDetectionOptions,
    MultipleDetectionResult,
    MultipleDetectionRunner,
    PatternCompactor,
)
from agent_mama.atpg.podem import PodemGenerator, PodemOptions, PodemRunResult
from agent_mama.atpg.seq_atpg import (
    SeqAtpgRunResult,
    SequentialAtpgGenerator,
    SequentialAtpgOptions,
)
from agent_mama.atpg.transition_atpg import (
    TransitionAtpgGenerator,
    TransitionAtpgOptions,
    TransitionRunResult,
)
from agent_mama.core.models import (
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatModel,
    GateType,
    Pattern,
    PatternSet,
    PatternType,
    ScanMode,
)
from agent_mama.core.sdc_upf_parser import MappedExceptionCone
from agent_mama.errors import TessentCommandError


VALID_CONTENTION_MODES: frozenset[str] = frozenset({"off", "report", "prevent", "abort"})


# =============================================================================
# Configuration & Progress Table Models
# =============================================================================


@dataclass(slots=True)
class ChainTestOptions:
    """Configuration for initial scan chain integrity test pattern (``set_chain_test``)."""

    enabled: bool = True
    sequence: str = "0011"

    def __post_init__(self) -> None:
        self.sequence = str(self.sequence).strip()
        if not self.sequence or any(c not in ("0", "1") for c in self.sequence):
            raise TessentCommandError(
                f"Invalid chain test sequence '{self.sequence}'; must be non-empty binary string of 0/1.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RandomPatternOptions:
    """Configuration for Phase 1 random pattern fault-simulation pass (``set_random_patterns``)."""

    enabled: bool = True
    batch_size: int = 64
    max_passes: int = 16
    min_detect_pct: float = 0.5
    seed: int = 1
    skip_on_constraints: bool = True

    def __post_init__(self) -> None:
        self.batch_size = int(self.batch_size)
        self.max_passes = int(self.max_passes)
        self.min_detect_pct = float(self.min_detect_pct)
        self.seed = int(self.seed)
        if self.batch_size < 1:
            raise TessentCommandError("Invalid -batch_size; must be >= 1.", code="CMD-005")
        if self.max_passes < 1:
            raise TessentCommandError("Invalid -max_passes; must be >= 1.", code="CMD-005")
        if not (0.0 <= self.min_detect_pct <= 100.0):
            raise TessentCommandError("Invalid -min_detect_pct; expected 0 <= pct <= 100.", code="CMD-005")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ContentionHandlingOptions:
    """Bus contention checking & prevention policy during ATPG (``set_contention_handling``)."""

    mode: str = "off"  # off | report | prevent | abort
    skip_random_on_contention: bool = True

    def __post_init__(self) -> None:
        self.mode = self.mode.strip().lower()
        if self.mode not in VALID_CONTENTION_MODES:
            raise TessentCommandError(
                f"Invalid contention mode '{self.mode}'; expected one of {sorted(VALID_CONTENTION_MODES)}.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AtpgOptions:
    """Top-level ATPG engine options (Chain Test + Random + PODEM + Sequential)."""

    chain_test: ChainTestOptions = field(default_factory=ChainTestOptions)
    random: RandomPatternOptions = field(default_factory=RandomPatternOptions)
    contention: ContentionHandlingOptions = field(default_factory=ContentionHandlingOptions)
    podem: PodemOptions = field(default_factory=PodemOptions)
    sequential: SequentialAtpgOptions = field(default_factory=SequentialAtpgOptions)
    transition: TransitionAtpgOptions = field(default_factory=TransitionAtpgOptions)
    fill: AtpgFillOptions = field(default_factory=AtpgFillOptions)
    compaction: CompactionOptions = field(default_factory=CompactionOptions)
    multi_detect: MultipleDetectionOptions = field(default_factory=MultipleDetectionOptions)
    deterministic: bool = True


@dataclass(frozen=True, slots=True)
class AtpgProgressRow:
    """Single stage/pass row inside Tessent's ``create_patterns`` progress table."""

    stage: str
    patterns_tried: int
    patterns_kept: int
    detected_ds: int
    remaining_nd: int
    pass_eff_pct: float
    test_coverage_pct: float
    fault_coverage_pct: float


@dataclass(slots=True)
class AtpgRunReport:
    """Complete result returned by ``AtpgEngine.create_patterns`` (M067/M068/M069)."""

    pattern_set: PatternSet
    progress_rows: list[AtpgProgressRow] = field(default_factory=list)
    skipped_random_reason: str | None = None
    statistics: FaultStatistics | None = None
    podem_result: PodemRunResult | None = None
    seq_result: SeqAtpgRunResult | None = None
    transition_result: TransitionRunResult | None = None
    compaction_result: CompactionResult | None = None
    n_detect_result: MultipleDetectionResult | None = None

    def format_progress_table(self) -> str:
        """Format authentic Tessent ``create_patterns`` Phase 0/Phase 1 progress table."""
        lines = [
            "// ATPG Pattern Generation Progress:",
            "// Stage        Tried   Kept   DS(+)   Rem(ND)   Pass_Eff(%)   Test_Cov(%)   Fault_Cov(%)",
            "// --------------------------------------------------------------------------------------",
        ]
        for row in self.progress_rows:
            lines.append(
                f"   {row.stage:<11s}  {row.patterns_tried:>5d}  {row.patterns_kept:>5d}   "
                f"{row.detected_ds:>5d}   {row.remaining_nd:>7d}   "
                f"{row.pass_eff_pct:>10.2f}%   {row.test_coverage_pct:>10.2f}%   {row.fault_coverage_pct:>10.2f}%"
            )
        if self.skipped_random_reason:
            lines.append(f"// Note: Random pattern phase skipped ({self.skipped_random_reason}).")
        if self.statistics is not None:
            lines.append(
                f"// Summary: total_patterns={self.pattern_set.pattern_count}, "
                f"detected={self.statistics.detected_faults}/{self.statistics.total_faults}, "
                f"test_coverage={self.statistics.test_coverage_pct:.2f}%, "
                f"fault_coverage={self.statistics.fault_coverage_pct:.2f}%"
            )
        if self.podem_result is not None and (
            self.podem_result.redundant_re
            or self.podem_result.untestable_au
            or self.podem_result.aborted_uc
            or self.podem_result.aborted_uo
        ):
            lines.append(
                f"// Deterministic Proofs: RE={self.podem_result.redundant_re}, "
                f"AU={self.podem_result.untestable_au}, "
                f"UC={self.podem_result.aborted_uc}, UO={self.podem_result.aborted_uo}, "
                f"backtracks={self.podem_result.total_backtracks}"
            )
        if self.seq_result is not None and (self.seq_result.patterns or self.seq_result.max_depth_used > 0):
            lines.append(
                f"// Sequential ATPG: patterns={len(self.seq_result.patterns)}, "
                f"DS+={self.seq_result.detected_ds}, PT={self.seq_result.possible_detected_pt}, "
                f"max_depth={self.seq_result.max_depth_used}, backtracks={self.seq_result.total_backtracks}"
            )
        if self.transition_result is not None:
            lines.append(
                f"// Transition ATPG: patterns={len(self.transition_result.patterns)}, "
                f"DS+={self.transition_result.detected_ds}, RE={self.transition_result.redundant_re}, "
                f"AU={self.transition_result.untestable_au}, UC={self.transition_result.aborted_uc}, "
                f"UO={self.transition_result.aborted_uo}, sdc_masked={self.transition_result.masked_paths_count}, "
                f"backtracks={self.transition_result.total_backtracks}"
            )
        if self.n_detect_result is not None and self.n_detect_result.n_detect > 1:
            lines.append(
                f"// Multiple Detection (N={self.n_detect_result.n_detect}): "
                f"satisfied={self.n_detect_result.satisfied_faults}/{self.n_detect_result.total_testable} "
                f"({self.n_detect_result.satisfaction_pct:.2f}%), patterns_added={self.n_detect_result.patterns_added}"
            )
        if self.compaction_result is not None:
            lines.append(
                f"// Compaction: {self.compaction_result.original_count} -> {self.compaction_result.compacted_count} "
                f"patterns (-{self.compaction_result.reduction_pct:.2f}%), "
                f"merged={self.compaction_result.merged_cubes}, "
                f"toggle={self.compaction_result.shift_toggle_pct_before:.1f}%->{self.compaction_result.shift_toggle_pct_after:.1f}%"
            )
        return "\n".join(lines)


# =============================================================================
# Chain Test Pattern Generator & Random Pattern ATPG Engine
# =============================================================================


def _invert_binary_seq(seq: str) -> str:
    return "".join("0" if c == "1" else ("1" if c == "0" else c) for c in seq)


def _tile_chain_sequence(seq: str, length: int) -> str:
    if length <= 0:
        return ""
    reps = (length + len(seq) - 1) // len(seq)
    return (seq * reps)[:length]


def generate_chain_test_pattern(
    scan_modes: Sequence[ScanMode],
    *,
    sequence: str = "0011",
    pi_order: Sequence[str] = (),
    tied_pi_values: Mapping[str, str] | None = None,
    clock_off_states: Mapping[str, str] | None = None,
    pattern_id: int = 0,
) -> Pattern | None:
    """Generate Tessent's initial ``00110011...`` scan-shift Chain Test pattern."""
    chains = [ch for sm in scan_modes for ch in sm.chains]
    if not chains:
        return None

    tied = dict(tied_pi_values or {})
    clk_off = dict(clock_off_states or {})
    pi_chars = []
    for pn in pi_order:
        if pn in tied:
            pi_chars.append(tied[pn])
        elif pn in clk_off:
            pi_chars.append(clk_off[pn])
        else:
            pi_chars.append("0")

    scan_loads: dict[str, str] = {}
    scan_unloads: dict[str, str] = {}
    max_len = 0
    for ch in chains:
        clen = ch.length if ch.length > 0 else len(sequence)
        max_len = max(max_len, clen)
        tiled = _tile_chain_sequence(sequence, clen)
        scan_loads[ch.name] = tiled
        scan_unloads[ch.name] = _invert_binary_seq(tiled) if (ch.inversion_count % 2 == 1) else tiled

    return Pattern(
        pattern_id=pattern_id,
        pattern_type=PatternType.CHAIN_TEST,
        pi_values="".join(pi_chars),
        po_expected="",
        scan_loads=scan_loads,
        scan_unloads=scan_unloads,
        capture_clocks=(),
        procedure_name="chain_test",
        cycles=max_len + 1,
        comment=f"Chain test sequence '{sequence}' across {len(chains)} chain(s)",
    )


def _extract_pi_po_orders(flat_model: FlatModel) -> tuple[tuple[str, ...], tuple[str, ...]]:
    pis = tuple(
        flat_model.gates[gid].hier_pin or flat_model.gates[gid].name
        for gid in flat_model.pi_ids
    )
    pos = tuple(
        flat_model.gates[gid].hier_pin or flat_model.gates[gid].name
        for gid in flat_model.po_ids
    )
    return pis, pos


def _synthesize_random_patterns(
    *,
    count: int,
    start_id: int,
    pi_order: Sequence[str],
    scan_modes: Sequence[ScanMode],
    tied_pi_values: Mapping[str, str],
    clock_off_states: Mapping[str, str],
    tied_gate_values: Mapping[int, str],
    rng: random.Random,
) -> list[Pattern]:
    fixed_pi = dict(clock_off_states)
    fixed_pi.update(tied_pi_values)
    chains = [ch for sm in scan_modes for ch in sm.chains]

    out: list[Pattern] = []
    for offset in range(count):
        pi_str = "".join(
            fixed_pi[pn] if pn in fixed_pi else rng.choice(("0", "1"))
            for pn in pi_order
        )
        loads: dict[str, str] = {}
        for ch in chains:
            if ch.element_gate_ids:
                loads[ch.name] = "".join(
                    tied_gate_values[gid] if (gid in tied_gate_values and tied_gate_values[gid] in ("0", "1")) else rng.choice(("0", "1"))
                    for gid in ch.element_gate_ids
                )
        out.append(
            Pattern(
                pattern_id=start_id + offset,
                pattern_type=PatternType.BASIC_SCAN,
                pi_values=pi_str,
                scan_loads=loads,
                cycles=1,
            )
        )
    return out


class AtpgEngine:
    """Orchestrates Chain Test & Phase 1 Random Simulation (extensible for Phase 54 PODEM)."""

    def __init__(self, options: AtpgOptions | None = None) -> None:
        self.options = options or AtpgOptions()

    def create_patterns(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        *,
        design_name: str = "design",
        scan_modes: Sequence[ScanMode] = (),
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        tied_pi_values: Mapping[str, str] | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        has_atpg_constraints: bool = False,
        has_cell_constraints: bool = False,
        mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
        deterministic: bool | None = None,
        simulator: BitParallelFaultSimulator | None = None,
        fault_type: FaultType | str = FaultType.SA0,
        mode_name: str = "internal",
    ) -> AtpgRunReport:
        """Run Chain Test + Phase 1 Random fault simulation and emit Tessent progress report."""
        sim = simulator or BitParallelFaultSimulator()
        eff_pi, eff_po = _extract_pi_po_orders(flat_model)
        if pi_order:
            eff_pi = tuple(pi_order)
        if po_order:
            eff_po = tuple(po_order)

        tied_pis = dict(tied_pi_values or {})
        tied_gates = dict(tied_gate_values or {})
        clk_offs = dict(clock_off_states or {})
        chains_order = tuple(ch.name for sm in scan_modes for ch in sm.chains)

        kept_patterns: list[Pattern] = []
        rows: list[AtpgProgressRow] = []

        # Phase 0: Initial Chain Test Pattern ('00110011...')
        if self.options.chain_test.enabled:
            ct_pat = generate_chain_test_pattern(
                scan_modes,
                sequence=self.options.chain_test.sequence,
                pi_order=eff_pi,
                tied_pi_values=tied_pis,
                clock_off_states=clk_offs,
                pattern_id=0,
            )
            if ct_pat is not None:
                kept_patterns.append(ct_pat)
                st0 = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
                nd0 = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
                rows.append(
                    AtpgProgressRow(
                        stage="ChainTest",
                        patterns_tried=1,
                        patterns_kept=1,
                        detected_ds=0,
                        remaining_nd=nd0,
                        pass_eff_pct=0.0,
                        test_coverage_pct=st0.test_coverage_pct,
                        fault_coverage_pct=st0.fault_coverage_pct,
                    )
                )

        # Detect transition fault model either from fault_type argument or active fault list
        has_trans_faults = any(f.fault_type in (FaultType.STR, FaultType.STF) for f in faults)
        is_transition_run = (
            str(getattr(fault_type, "value", fault_type)).lower() == "transition"
            or fault_type in (FaultType.STR, FaultType.STF)
            or (has_trans_faults and not any(f.fault_type in (FaultType.SA0, FaultType.SA1) for f in faults))
        )
        resolved_pset_ft = (
            FaultType.STR
            if is_transition_run
            else (fault_type if isinstance(fault_type, FaultType) else FaultType.SA0)
        )

        if is_transition_run:
            trans_res: TransitionRunResult | None = None
            run_det = self.options.deterministic if deterministic is None else deterministic
            if run_det:
                nd_tr = sum(
                    f.equivalent_count
                    for f in faults
                    if f.fault_class == FaultClass.ND and f.fault_type in (FaultType.STR, FaultType.STF)
                )
                trans_res = TransitionAtpgGenerator(self.options.transition).generate(
                    flat_model,
                    faults,
                    scan_modes=scan_modes,
                    pi_order=eff_pi,
                    po_order=eff_po,
                    tied_pi_values=tied_pis,
                    tied_gate_values=tied_gates,
                    clock_off_states=clk_offs,
                    mapped_sdc_exceptions=mapped_sdc_exceptions,
                    has_atpg_constraints=has_atpg_constraints,
                    has_cell_constraints=has_cell_constraints,
                    start_pattern_id=len(kept_patterns),
                    possible_credit=sim.options.possible_credit,
                )
                for p in trans_res.patterns:
                    p.pattern_id = len(kept_patterns)
                    kept_patterns.append(p)
                rem_nd_tr = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
                tr_eff = (100.0 * trans_res.detected_ds / nd_tr) if nd_tr > 0 else 0.0
                st_tr = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
                stage_lbl = (
                    "LOS-Trans"
                    if self.options.transition.skewed_load or self.options.transition.mode == "los"
                    else "LOC-Trans"
                )
                rows.append(
                    AtpgProgressRow(
                        stage=stage_lbl,
                        patterns_tried=len(trans_res.patterns),
                        patterns_kept=len(trans_res.patterns),
                        detected_ds=trans_res.detected_ds,
                        remaining_nd=rem_nd_tr,
                        pass_eff_pct=round(tr_eff, 2),
                        test_coverage_pct=st_tr.test_coverage_pct,
                        fault_coverage_pct=st_tr.fault_coverage_pct,
                    )
                )
            final_stats_tr = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
            pset_tr = PatternSet(
                name=f"{design_name}_atpg",
                fault_type=resolved_pset_ft,
                mode_name=mode_name,
                pi_order=eff_pi,
                po_order=eff_po,
                chain_order=chains_order,
                patterns=kept_patterns,
            )
            return AtpgRunReport(
                pattern_set=pset_tr,
                progress_rows=rows,
                skipped_random_reason="transition_delay_atpg_2frame",
                statistics=final_stats_tr,
                transition_result=trans_res,
            )

        # Phase 1: 64-bit Bit-Parallel Random Simulation
        skip_reason: str | None = None
        if not self.options.random.enabled:
            skip_reason = "random_patterns disabled"
        elif self.options.random.skip_on_constraints and has_atpg_constraints:
            skip_reason = "active ATPG input/cell constraints"
        elif (
            self.options.contention.skip_random_on_contention
            and self.options.contention.mode in ("prevent", "abort")
        ):
            skip_reason = f"bus contention mode '{self.options.contention.mode}' active"

        if skip_reason is None:
            rng = random.Random(self.options.random.seed)
            batch_cnt = self.options.random.batch_size
            next_temp_id = 1000

            for p_idx in range(1, self.options.random.max_passes + 1):
                nd_faults_before = [f for f in faults if f.fault_class == FaultClass.ND]
                nd_before = sum(f.equivalent_count for f in nd_faults_before)
                if nd_before == 0:
                    break

                candidates = _synthesize_random_patterns(
                    count=batch_cnt,
                    start_id=next_temp_id,
                    pi_order=eff_pi,
                    scan_modes=scan_modes,
                    tied_pi_values=tied_pis,
                    clock_off_states=clk_offs,
                    tied_gate_values=tied_gates,
                    rng=rng,
                )
                next_temp_id += batch_cnt

                sim_res = sim.simulate(
                    flat_model,
                    faults,
                    candidates,
                    pi_order=eff_pi,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gates,
                )

                # Retain only vectors that contributed at least one new DS detection
                newly_det_faults = [f for f in nd_faults_before if f.fault_class == FaultClass.DS]
                detecting_pids = {f.detected_pattern_id for f in newly_det_faults if f.detected_pattern_id is not None}
                pass_kept = [c for c in candidates if c.pattern_id in detecting_pids]

                if pass_kept:
                    sim.populate_expected_responses(
                        flat_model,
                        pass_kept,
                        pi_order=eff_pi,
                        po_order=eff_po,
                        scan_modes=scan_modes,
                        tied_gate_values=tied_gates,
                    )
                    # Re-index final sequential IDs cleanly and sync fault.detected_pattern_id
                    old_to_new: dict[int, int] = {}
                    for kp in pass_kept:
                        new_id = len(kept_patterns)
                        old_to_new[kp.pattern_id] = new_id
                        kp.pattern_id = new_id
                        kept_patterns.append(kp)
                    for df in newly_det_faults:
                        if df.detected_pattern_id in old_to_new:
                            df.detected_pattern_id = old_to_new[df.detected_pattern_id]

                ds_pass = sum(f.equivalent_count for f in newly_det_faults)
                eff_pct = (100.0 * ds_pass / nd_before) if nd_before > 0 else 0.0
                st = sim_res.statistics or FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
                rows.append(
                    AtpgProgressRow(
                        stage=f"Random-{p_idx}",
                        patterns_tried=batch_cnt,
                        patterns_kept=len(pass_kept),
                        detected_ds=ds_pass,
                        remaining_nd=sim_res.remaining_nd,
                        pass_eff_pct=round(eff_pct, 2),
                        test_coverage_pct=st.test_coverage_pct,
                        fault_coverage_pct=st.fault_coverage_pct,
                    )
                )

                if sim_res.remaining_nd == 0 or eff_pct < self.options.random.min_detect_pct:
                    break

        # Phase 2: Deterministic PODEM / FAN ATPG on remaining ND faults
        seq_depth = self.options.sequential.effective_depth
        scan_dff_cnt = len({dg for sm in scan_modes for ch in sm.chains for dg in ch.element_gate_ids})
        has_non_scan_seq = (
            bool(flat_model.dlat_ids)
            or bool(flat_model.ram_ids)
            or len(flat_model.dff_ids) > scan_dff_cnt
        )
        run_seq = (seq_depth >= 2) and has_non_scan_seq

        podem_res: PodemRunResult | None = None
        run_det = self.options.deterministic if deterministic is None else deterministic
        if run_det:
            nd_before_det = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
            if nd_before_det > 0:
                podem_gen = PodemGenerator(self.options.podem)
                podem_res = podem_gen.generate(
                    flat_model,
                    faults,
                    scan_modes=scan_modes,
                    pi_order=eff_pi,
                    po_order=eff_po,
                    tied_pi_values=tied_pis,
                    tied_gate_values=tied_gates,
                    clock_off_states=clk_offs,
                    has_atpg_constraints=has_atpg_constraints,
                    has_cell_constraints=has_cell_constraints,
                    simulator=sim,
                    start_pattern_id=len(kept_patterns),
                    sequential_pending=run_seq,
                )
                for p in podem_res.patterns:
                    p.pattern_id = len(kept_patterns)
                    kept_patterns.append(p)
                rem_nd_det = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
                det_eff = (100.0 * podem_res.detected_ds / nd_before_det) if nd_before_det > 0 else 0.0
                st_det = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
                rows.append(
                    AtpgProgressRow(
                        stage="PODEM",
                        patterns_tried=len(podem_res.patterns),
                        patterns_kept=len(podem_res.patterns),
                        detected_ds=podem_res.detected_ds,
                        remaining_nd=rem_nd_det,
                        pass_eff_pct=round(det_eff, 2),
                        test_coverage_pct=st_det.test_coverage_pct,
                        fault_coverage_pct=st_det.fault_coverage_pct,
                    )
                )

        # Phase 3: Sequential Time-Frame PODEM (non-scan DFFs, DLATs, RAMs)
        seq_res: SeqAtpgRunResult | None = None
        if run_det and run_seq:
            nd_before_seq = sum(
                f.equivalent_count
                for f in faults
                if f.fault_class in (FaultClass.ND, FaultClass.UC, FaultClass.UO)
            )
            if nd_before_seq > 0:
                seq_gen = SequentialAtpgGenerator(self.options.sequential)
                seq_res = seq_gen.generate(
                    flat_model,
                    faults,
                    scan_modes=scan_modes,
                    pi_order=eff_pi,
                    po_order=eff_po,
                    tied_pi_values=tied_pis,
                    tied_gate_values=tied_gates,
                    clock_off_states=clk_offs,
                    start_pattern_id=len(kept_patterns),
                    possible_credit=sim.options.possible_credit,
                )
                for p in seq_res.patterns:
                    p.pattern_id = len(kept_patterns)
                    kept_patterns.append(p)
                rem_nd_seq = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
                seq_eff = (100.0 * seq_res.detected_ds / nd_before_seq) if nd_before_seq > 0 else 0.0
                st_seq = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
                rows.append(
                    AtpgProgressRow(
                        stage="SeqPODEM",
                        patterns_tried=len(seq_res.patterns),
                        patterns_kept=len(seq_res.patterns),
                        detected_ds=seq_res.detected_ds,
                        remaining_nd=rem_nd_seq,
                        pass_eff_pct=round(seq_eff, 2),
                        test_coverage_pct=st_seq.test_coverage_pct,
                        fault_coverage_pct=st_seq.fault_coverage_pct,
                    )
                )

        # Run N-detect diversification pass when set_multiple_detection > 1
        ndet_res: MultipleDetectionResult | None = None
        if self.options.multi_detect.n_detect > 1 and kept_patterns:
            ndet_res = MultipleDetectionRunner(self.options.multi_detect).generate_n_detect(
                flat_model,
                faults,
                kept_patterns,
                pi_order=eff_pi,
                po_order=eff_po,
                scan_modes=scan_modes,
                tied_pi_values=tied_pis,
                tied_gate_values=tied_gates,
                clock_off_states=clk_offs,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                fill_options=self.options.fill,
                podem_options=self.options.podem,
            )

        pset = PatternSet(
            name=f"{design_name}_atpg",
            fault_type=resolved_pset_ft,
            mode_name=mode_name,
            pi_order=eff_pi,
            po_order=eff_po,
            chain_order=chains_order,
            patterns=kept_patterns,
        )

        # Static/dynamic compaction pass when compaction_mode == 'static' or 'dynamic' (skip auto rewrite if multi-detect > 1)
        comp_res: CompactionResult | None = None
        if (
            self.options.compaction.compaction_mode in ("static", "dynamic")
            and self.options.multi_detect.n_detect <= 1
            and kept_patterns
        ):
            comp_res = PatternCompactor(self.options.compaction, self.options.fill).compact_patterns(
                flat_model,
                faults,
                pset,
                scan_modes=scan_modes,
                tied_gate_values=tied_gates,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                possible_credit=sim.options.possible_credit,
                transparent_latches=self.options.sequential.transparent_latches,
            )
            pset = comp_res.pattern_set

        final_stats = FaultStatistics.from_faults(faults, possible_credit=sim.options.possible_credit)
        return AtpgRunReport(
            pattern_set=pset,
            progress_rows=rows,
            skipped_random_reason=skip_reason,
            statistics=final_stats,
            podem_result=podem_res,
            seq_result=seq_res,
            compaction_result=comp_res,
            n_detect_result=ndet_res,
        )

    def simulate_random(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        *,
        pattern_count: int = 64,
        seed: int | None = None,
        design_name: str = "design",
        scan_modes: Sequence[ScanMode] = (),
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        tied_pi_values: Mapping[str, str] | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        simulator: BitParallelFaultSimulator | None = None,
    ) -> tuple[FaultSimResult, PatternSet]:
        """Generate ``pattern_count`` random vectors and fault-simulate them directly."""
        sim = simulator or BitParallelFaultSimulator()
        eff_pi, eff_po = _extract_pi_po_orders(flat_model)
        if pi_order:
            eff_pi = tuple(pi_order)
        if po_order:
            eff_po = tuple(po_order)

        rng = random.Random(self.options.random.seed if seed is None else int(seed))
        pats = _synthesize_random_patterns(
            count=max(1, int(pattern_count)),
            start_id=0,
            pi_order=eff_pi,
            scan_modes=scan_modes,
            tied_pi_values=dict(tied_pi_values or {}),
            clock_off_states=dict(clock_off_states or {}),
            tied_gate_values=dict(tied_gate_values or {}),
            rng=rng,
        )
        sim.populate_expected_responses(
            flat_model,
            pats,
            pi_order=eff_pi,
            po_order=eff_po,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
        )
        res = sim.simulate(
            flat_model,
            faults,
            pats,
            pi_order=eff_pi,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
        )
        pset = PatternSet(
            name=f"{design_name}_random",
            pi_order=eff_pi,
            po_order=eff_po,
            chain_order=tuple(ch.name for sm in scan_modes for ch in sm.chains),
            patterns=pats,
        )
        return res, pset


__all__ = [
    "AtpgEngine",
    "AtpgOptions",
    "AtpgProgressRow",
    "AtpgRunReport",
    "ChainTestOptions",
    "ContentionHandlingOptions",
    "RandomPatternOptions",
    "VALID_CONTENTION_MODES",
    "generate_chain_test_pattern",
]
