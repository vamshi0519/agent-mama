"""Stage H Pattern Fill, Dynamic/Static Compaction, Ordering & N-Detect (Phase 57, M071).

Implements:
- ``apply_atpg_fill`` & ``compute_shift_toggle_rate`` (`Random`, `X`, `0`, `1`,
  and low-power `Adjacent` repeat-bit fill).
- ``PatternCompactor``: compatible X-cube merging, reverse-order & greedy
  essential-cover fault simulation with **zero loss of detected (``DS``) faults**
  across combinational/scan (``BitParallelFaultSimulator``), sequential
  (``simulate_sequential_patterns``), and transition (``simulate_transition_patterns``) sets.
- ``order_pattern_set``: sort vectors by fault-detection yield (``effectiveness``)
  or shift Hamming transition activity (``power``).
- ``MultipleDetectionRunner``: N-detect ATPG target multiplicity (``set_multiple_detection``).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``. Must not import ``dft``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
from typing import Any, Mapping, Sequence

from agent_mama.atpg.bit_parallel_sim import BitParallelFaultSimulator, FaultSimOptions
from agent_mama.atpg.podem import PodemGenerator, PodemOptions
from agent_mama.atpg.seq_atpg import simulate_sequential_patterns
from agent_mama.atpg.transition_atpg import simulate_transition_patterns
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


VALID_FILL_MODES: frozenset[str] = frozenset({"random", "x", "0", "1", "adjacent"})
VALID_COMPACTION_MODES: frozenset[str] = frozenset({"off", "dynamic", "static", "auto"})
VALID_MERGE_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_ORDER_METRICS: frozenset[str] = frozenset({"effectiveness", "power", "none"})


# =============================================================================
# Configuration & Summary Models
# =============================================================================


@dataclass(slots=True)
class AtpgFillOptions:
    """Don't-care X-bit fill & low-power policy (``set_atpg_fill`` / ``set_atpg_power_options``)."""

    fill_mode: str = "random"  # random | X | 0 | 1 | adjacent
    seed: int = 1
    low_power: bool = False
    max_toggle_pct: float = 100.0

    def __post_init__(self) -> None:
        raw = str(self.fill_mode).strip().lower()
        if raw not in VALID_FILL_MODES:
            raise TessentCommandError(
                f"Invalid ATPG fill mode '{self.fill_mode}'; expected Random, X, 0, 1, or Adjacent.",
                code="CMD-005",
            )
        self.fill_mode = "X" if raw == "x" else raw
        self.seed = int(self.seed)
        self.max_toggle_pct = float(self.max_toggle_pct)
        if not (0.0 <= self.max_toggle_pct <= 100.0):
            raise TessentCommandError(
                f"Invalid max_toggle_pct '{self.max_toggle_pct}'; expected 0..100.",
                code="CMD-005",
            )

    @property
    def effective_mode(self) -> str:
        if self.low_power and self.fill_mode in ("random", "adjacent"):
            return "adjacent"
        return self.fill_mode

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CompactionOptions:
    """Pattern compaction & ordering knobs (``compress_patterns`` / ``order_patterns``)."""

    compaction_mode: str = "auto"  # off | dynamic | static | auto
    dynamic_compaction: bool = True
    static_compaction: bool = True
    reverse_sim: bool = True
    merge_effort: str = "medium"  # low | medium | high
    order_metric: str = "effectiveness"  # effectiveness | power | none

    def __post_init__(self) -> None:
        self.compaction_mode = str(self.compaction_mode).strip().lower()
        if self.compaction_mode not in VALID_COMPACTION_MODES:
            raise TessentCommandError(
                f"Invalid compaction mode '{self.compaction_mode}'; expected off, dynamic, static, or auto.",
                code="CMD-005",
            )
        self.merge_effort = str(self.merge_effort).strip().lower()
        if self.merge_effort not in VALID_MERGE_EFFORTS:
            raise TessentCommandError(
                f"Invalid merge effort '{self.merge_effort}'; expected low, medium, or high.",
                code="CMD-005",
            )
        self.order_metric = str(self.order_metric).strip().lower()
        if self.order_metric not in VALID_ORDER_METRICS:
            raise TessentCommandError(
                f"Invalid pattern order metric '{self.order_metric}'; expected effectiveness, power, or none.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MultipleDetectionOptions:
    """N-detect ATPG configuration (``set_multiple_detection``)."""

    n_detect: int = 1
    n_detect_depth: int = 1

    def __post_init__(self) -> None:
        self.n_detect = int(self.n_detect)
        self.n_detect_depth = int(self.n_detect_depth)
        if self.n_detect < 1 or self.n_detect > 64:
            raise TessentCommandError("Invalid -multiple_detection count; expected 1..64.", code="CMD-005")
        if self.n_detect_depth < 1 or self.n_detect_depth > 64:
            raise TessentCommandError("Invalid -depth; expected 1..64.", code="CMD-005")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CompactionResult:
    """Summary returned by ``PatternCompactor.compact_patterns`` (M071)."""

    pattern_set: PatternSet
    original_count: int
    compacted_count: int
    merged_cubes: int
    dropped_redundant: int
    detected_before: int
    detected_after: int
    shift_toggle_pct_before: float
    shift_toggle_pct_after: float
    statistics: FaultStatistics | None = None

    @property
    def reduction_pct(self) -> float:
        if self.original_count <= 0:
            return 0.0
        return round(100.0 * (self.original_count - self.compacted_count) / self.original_count, 2)


@dataclass(slots=True)
class MultipleDetectionResult:
    """Summary from N-detect ATPG execution."""

    n_detect: int
    total_testable: int
    satisfied_faults: int
    min_detections: int
    patterns_added: int
    detect_counts: dict[int, int] = field(default_factory=dict)

    @property
    def satisfaction_pct(self) -> float:
        if self.total_testable <= 0:
            return 100.0
        return round(100.0 * self.satisfied_faults / self.total_testable, 2)


# =============================================================================
# Don't-Care X-Bit Fill & Shift Toggle Metric Helpers
# =============================================================================


def _clone_pattern(pat: Pattern, new_id: int | None = None) -> Pattern:
    return Pattern(
        pattern_id=pat.pattern_id if new_id is None else new_id,
        pattern_type=pat.pattern_type,
        pi_values=pat.pi_values,
        po_expected=pat.po_expected,
        scan_loads=dict(pat.scan_loads),
        scan_unloads=dict(pat.scan_unloads),
        capture_clocks=tuple(pat.capture_clocks),
        procedure_name=pat.procedure_name,
        cycles=pat.cycles,
        frames=tuple(dict(fr) for fr in pat.frames),
        comment=pat.comment,
    )


def _clone_faults_as_nd(faults: Sequence[Fault]) -> list[Fault]:
    """Build fresh fault copies resetting DS/PT/PU back to ND for clean re-simulation."""
    out: list[Fault] = []
    for f in faults:
        fcls = (
            FaultClass.ND
            if f.fault_class in (FaultClass.DS, FaultClass.PT, FaultClass.PU, FaultClass.DI, FaultClass.DR, FaultClass.DF)
            else f.fault_class
        )
        out.append(
            Fault(
                fault_id=f.fault_id,
                gate_id=f.gate_id,
                pin_index=f.pin_index,
                hier_pin=f.hier_pin,
                fault_type=f.fault_type,
                fault_class=fcls,
                equivalent_count=f.equivalent_count,
                detected_pattern_id=None,
            )
        )
    return out


def _fill_bitstring(bits: str, mode: str, rng: random.Random, initial_adj: str = "0") -> str:
    if not bits or "X" not in bits.upper():
        return bits
    if mode == "X":
        return bits.upper()
    if mode in ("0", "1"):
        return "".join(mode if c in ("X", "x") else c for c in bits)
    if mode == "adjacent":
        last = initial_adj
        for c in bits:
            if c in ("0", "1"):
                last = c
                break
        chars: list[str] = []
        for c in bits:
            if c in ("X", "x"):
                chars.append(last)
            else:
                if c in ("0", "1"):
                    last = c
                chars.append(c)
        return "".join(chars)
    # Random fill
    return "".join(rng.choice(("0", "1")) if c in ("X", "x") else c for c in bits)


def apply_atpg_fill(
    patterns: Sequence[Pattern],
    fill_options: AtpgFillOptions | None = None,
) -> list[Pattern]:
    """Apply configured ``set_atpg_fill`` / low-power X-fill policy across all patterns."""
    opts = fill_options or AtpgFillOptions()
    mode = opts.effective_mode
    rng = random.Random(opts.seed)
    out: list[Pattern] = []
    for pat in patterns:
        cp = _clone_pattern(pat)
        if cp.pattern_type != PatternType.CHAIN_TEST:
            cp.pi_values = _fill_bitstring(cp.pi_values, mode, rng)
            cp.scan_loads = {
                ch: _fill_bitstring(bits, mode, rng)
                for ch, bits in cp.scan_loads.items()
            }
            if cp.frames:
                filled_frames: list[dict[str, Any]] = []
                for idx, fr in enumerate(cp.frames):
                    nfr = dict(fr)
                    if "pi_values" in nfr:
                        if idx == 0:
                            nfr["pi_values"] = cp.pi_values
                        else:
                            nfr["pi_values"] = _fill_bitstring(str(nfr["pi_values"]), mode, rng)
                    if "scan_loads" in nfr and isinstance(nfr["scan_loads"], Mapping):
                        if idx == 0 and dict(nfr["scan_loads"]) == pat.scan_loads:
                            nfr["scan_loads"] = dict(cp.scan_loads)
                        else:
                            nfr["scan_loads"] = {
                                str(ch): _fill_bitstring(str(bits), mode, rng)
                                for ch, bits in nfr["scan_loads"].items()
                            }
                    filled_frames.append(nfr)
                cp.frames = tuple(filled_frames)
        out.append(cp)
    return out


def compute_pattern_toggle_count(pat: Pattern) -> tuple[int, int]:
    """Return ``(toggle_count, transition_pairs)`` across scan loads and PIs."""
    toggles = 0
    pairs = 0
    for bits in pat.scan_loads.values():
        known = [c for c in bits if c in ("0", "1")]
        for a, b in zip(known, known[1:]):
            pairs += 1
            if a != b:
                toggles += 1
    if len(pat.pi_values) > 1:
        known_pi = [c for c in pat.pi_values if c in ("0", "1")]
        for a, b in zip(known_pi, known_pi[1:]):
            pairs += 1
            if a != b:
                toggles += 1
    return toggles, pairs


def compute_shift_toggle_rate(patterns: Sequence[Pattern]) -> float:
    """Compute percentage of adjacent scan/PI bit transitions across ``patterns``."""
    tot_t = 0
    tot_p = 0
    for p in patterns:
        if p.pattern_type == PatternType.CHAIN_TEST:
            continue
        t, pr = compute_pattern_toggle_count(p)
        tot_t += t
        tot_p += pr
    return round(100.0 * tot_t / tot_p, 2) if tot_p > 0 else 0.0


# =============================================================================
# Cube Compatibility & Merging
# =============================================================================


def _merge_bitstrings(a: str, b: str) -> str | None:
    if len(a) != len(b):
        return None
    out: list[str] = []
    for ca, cb in zip(a.upper(), b.upper()):
        if ca == cb:
            out.append(ca)
        elif ca == "X":
            out.append(cb)
        elif cb == "X":
            out.append(ca)
        else:
            return None
    return "".join(out)


def _try_merge_patterns(a: Pattern, b: Pattern) -> Pattern | None:
    """Merge two compatible patterns of identical type/procedure if zero 0/1 conflicts exist."""
    if (
        a.pattern_type != b.pattern_type
        or a.pattern_type == PatternType.CHAIN_TEST
        or a.cycles != b.cycles
        or a.procedure_name != b.procedure_name
        or a.capture_clocks != b.capture_clocks
    ):
        return None
    if set(a.scan_loads.keys()) != set(b.scan_loads.keys()):
        return None

    m_pi = _merge_bitstrings(a.pi_values, b.pi_values)
    if m_pi is None:
        return None

    m_scans: dict[str, str] = {}
    for ch_name, ba in a.scan_loads.items():
        merged = _merge_bitstrings(ba, b.scan_loads[ch_name])
        if merged is None:
            return None
        m_scans[ch_name] = merged

    m_frames: list[dict[str, Any]] = []
    if a.frames or b.frames:
        if len(a.frames) != len(b.frames):
            return None
        for fa, fb in zip(a.frames, b.frames):
            f_pi = _merge_bitstrings(str(fa.get("pi_values", "")), str(fb.get("pi_values", "")))
            if f_pi is None:
                return None
            nfr = dict(fa)
            nfr["pi_values"] = f_pi
            sa = fa.get("scan_loads")
            sb = fb.get("scan_loads")
            if isinstance(sa, Mapping) and isinstance(sb, Mapping):
                if set(sa.keys()) != set(sb.keys()):
                    return None
                ms: dict[str, str] = {}
                for k, va in sa.items():
                    mb = _merge_bitstrings(str(va), str(sb[k]))
                    if mb is None:
                        return None
                    ms[str(k)] = mb
                nfr["scan_loads"] = ms
            elif sa is not None or sb is not None:
                return None
            m_frames.append(nfr)

    return Pattern(
        pattern_id=a.pattern_id,
        pattern_type=a.pattern_type,
        pi_values=m_pi,
        scan_loads=m_scans,
        capture_clocks=tuple(a.capture_clocks),
        procedure_name=a.procedure_name,
        cycles=a.cycles,
        frames=tuple(m_frames),
        comment=a.comment or "Merged test cube",
    )


def merge_compatible_cubes(
    patterns: Sequence[Pattern],
    *,
    effort: str = "medium",
) -> tuple[list[Pattern], int]:
    """Greedy compatible-cube merging returning ``(merged_list, merges_performed)``."""
    chains = [_clone_pattern(p) for p in patterns if p.pattern_type == PatternType.CHAIN_TEST]
    work = [_clone_pattern(p) for p in patterns if p.pattern_type != PatternType.CHAIN_TEST]
    if len(work) < 2:
        return chains + work, 0

    max_window = 24 if effort == "low" else (128 if effort == "medium" else len(work))
    merges = 0

    # Sort highest care-bit density first so sparse cubes absorb efficiently
    def _care_cnt(p: Pattern) -> int:
        c = sum(1 for ch in p.pi_values if ch in ("0", "1"))
        c += sum(1 for bits in p.scan_loads.values() for ch in bits if ch in ("0", "1"))
        return c

    work.sort(key=_care_cnt, reverse=True)
    buckets: list[Pattern] = []
    for cand in work:
        merged_into = False
        limit_start = max(0, len(buckets) - max_window)
        for idx in range(limit_start, len(buckets)):
            res_p = _try_merge_patterns(buckets[idx], cand)
            if res_p is not None:
                buckets[idx] = res_p
                merges += 1
                merged_into = True
                break
        if not merged_into:
            buckets.append(cand)

    return chains + buckets, merges


# =============================================================================
# Fault-Sim Dispatch Helper Across Stuck / Sequential / Transition Sets
# =============================================================================


def _simulate_pattern_slice(
    flat_model: FlatModel,
    faults_nd: list[Fault],
    pats: Sequence[Pattern],
    *,
    pi_order: Sequence[str],
    po_order: Sequence[str],
    scan_modes: Sequence[ScanMode],
    tied_gate_values: Mapping[int, str] | None,
    mapped_sdc_exceptions: Sequence[MappedExceptionCone],
    possible_credit: float,
    transparent_latches: bool,
) -> set[int]:
    """Simulate ``pats`` onto ``faults_nd`` using matching engine and return detected ``fault_id``s."""
    if not pats or not faults_nd:
        return set()
    has_trans = any(
        p.pattern_type in (PatternType.LOC_TRANSITION, PatternType.LOS_TRANSITION)
        for p in pats
    ) or any(f.fault_type in (FaultType.STR, FaultType.STF) for f in faults_nd)
    has_seq = any(
        p.pattern_type in (PatternType.CLOCK_SEQUENTIAL, PatternType.MULTIPLE_LOAD)
        or (p.pattern_type != PatternType.CHAIN_TEST and (p.cycles > 1 or bool(p.frames)))
        for p in pats
    ) and not has_trans

    if has_trans:
        simulate_transition_patterns(
            flat_model,
            faults_nd,
            pats,
            pi_order=pi_order,
            po_order=po_order,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
            mapped_sdc_exceptions=mapped_sdc_exceptions,
            possible_credit=possible_credit,
        )
    elif has_seq:
        simulate_sequential_patterns(
            flat_model,
            faults_nd,
            pats,
            pi_order=pi_order,
            po_order=po_order,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
            possible_credit=possible_credit,
            transparent_latches=transparent_latches,
        )
    else:
        sim = BitParallelFaultSimulator(FaultSimOptions(possible_credit=possible_credit))
        sim.populate_expected_responses(
            flat_model,
            pats,
            pi_order=pi_order,
            po_order=po_order,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
        )
        sim.simulate(
            flat_model,
            faults_nd,
            pats,
            pi_order=pi_order,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
        )
    return {f.fault_id for f in faults_nd if f.fault_class == FaultClass.DS}


# =============================================================================
# Pattern Compactor & Pattern Ordering
# =============================================================================


class PatternCompactor:
    """Compatible cube merger + reverse-order fault-sim compactor (Phase 57, M071)."""

    def __init__(
        self,
        compaction_options: CompactionOptions | None = None,
        fill_options: AtpgFillOptions | None = None,
    ) -> None:
        self.compaction = compaction_options or CompactionOptions()
        self.fill = fill_options or AtpgFillOptions()

    def compact_patterns(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        pattern_set: PatternSet,
        *,
        scan_modes: Sequence[ScanMode] = (),
        tied_gate_values: Mapping[int, str] | None = None,
        mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
        possible_credit: float = 0.5,
        transparent_latches: bool = True,
    ) -> CompactionResult:
        """Compact ``pattern_set`` cleanly while guaranteeing zero lost ``DS`` detections."""
        orig_pats = [_clone_pattern(p) for p in pattern_set.patterns]
        orig_count = len(orig_pats)
        tog_before = compute_shift_toggle_rate(orig_pats)
        eff_pi = pattern_set.pi_order
        eff_po = pattern_set.po_order

        if not orig_pats or self.compaction.compaction_mode == "off":
            filled_only = apply_atpg_fill(orig_pats, self.fill)
            for idx, p in enumerate(filled_only):
                p.pattern_id = idx
            _simulate_pattern_slice(
                flat_model,
                _clone_faults_as_nd(faults),
                filled_only,
                pi_order=eff_pi,
                po_order=eff_po,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                possible_credit=possible_credit,
                transparent_latches=transparent_latches,
            )
            out_pset = PatternSet(
                name=pattern_set.name,
                fault_type=pattern_set.fault_type,
                mode_name=pattern_set.mode_name,
                pi_order=pattern_set.pi_order,
                po_order=pattern_set.po_order,
                chain_order=pattern_set.chain_order,
                patterns=filled_only,
            )
            det_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.DS)
            return CompactionResult(
                pattern_set=out_pset,
                original_count=orig_count,
                compacted_count=len(filled_only),
                merged_cubes=0,
                dropped_redundant=0,
                detected_before=det_cnt,
                detected_after=det_cnt,
                shift_toggle_pct_before=tog_before,
                shift_toggle_pct_after=compute_shift_toggle_rate(filled_only),
                statistics=FaultStatistics.from_faults(faults, possible_credit=possible_credit),
            )

        # 1) Determine exact baseline set of DS fault IDs covered by original_patterns
        f_base = _clone_faults_as_nd(faults)
        baseline_ds_ids = _simulate_pattern_slice(
            flat_model,
            f_base,
            orig_pats,
            pi_order=eff_pi,
            po_order=eff_po,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
            mapped_sdc_exceptions=mapped_sdc_exceptions,
            possible_credit=possible_credit,
            transparent_latches=transparent_latches,
        )
        detected_before = sum(f.equivalent_count for f in f_base if f.fault_class == FaultClass.DS)

        # 2) Compatible cube merging on X-preserving cubes -> then fill X's per fill policy
        merged_count = 0
        candidates = list(orig_pats)
        if self.compaction.static_compaction or self.compaction.dynamic_compaction:
            candidates, merged_count = merge_compatible_cubes(candidates, effort=self.compaction.merge_effort)

        candidates = apply_atpg_fill(candidates, self.fill)

        # 3) Reverse-order fault simulation (keeps only vectors detecting at least one new fault)
        chains = [p for p in candidates if p.pattern_type == PatternType.CHAIN_TEST]
        non_chains = [p for p in candidates if p.pattern_type != PatternType.CHAIN_TEST]

        if self.compaction.reverse_sim and non_chains:
            eval_order = list(reversed(non_chains))
            f_rev = _clone_faults_as_nd(faults)
            kept_rev: list[Pattern] = []
            # Batch-by-1 so exact minimal contributing vectors survive
            for cp in eval_order:
                if not any(f.fault_class == FaultClass.ND and f.fault_id in baseline_ds_ids for f in f_rev):
                    break
                before_nd = {f.fault_id for f in f_rev if f.fault_class == FaultClass.ND}
                _simulate_pattern_slice(
                    flat_model,
                    f_rev,
                    [cp],
                    pi_order=eff_pi,
                    po_order=eff_po,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gate_values,
                    mapped_sdc_exceptions=mapped_sdc_exceptions,
                    possible_credit=possible_credit,
                    transparent_latches=transparent_latches,
                )
                after_nd = {f.fault_id for f in f_rev if f.fault_class == FaultClass.ND}
                if before_nd != after_nd:
                    kept_rev.append(cp)

            surviving_non_chain = list(reversed(kept_rev))
            # Check for any baseline DS fault lost by merging/filling -> rescue from original patterns cleanly
            covered_now = {f.fault_id for f in f_rev if f.fault_class == FaultClass.DS}
            missing = baseline_ds_ids - covered_now
            if missing:
                f_rescue = _clone_faults_as_nd(faults)
                for fd in f_rescue:
                    if fd.fault_id in covered_now:
                        fd.fault_class = FaultClass.DS
                for op in reversed(orig_pats):
                    if op.pattern_type == PatternType.CHAIN_TEST or not missing:
                        continue
                    fo = apply_atpg_fill([op], self.fill)[0]
                    before_m = {f.fault_id for f in f_rescue if f.fault_id in missing and f.fault_class != FaultClass.DS}
                    if not before_m:
                        break
                    _simulate_pattern_slice(
                        flat_model,
                        f_rescue,
                        [fo],
                        pi_order=eff_pi,
                        po_order=eff_po,
                        scan_modes=scan_modes,
                        tied_gate_values=tied_gate_values,
                        mapped_sdc_exceptions=mapped_sdc_exceptions,
                        possible_credit=possible_credit,
                        transparent_latches=transparent_latches,
                    )
                    now_ds = {f.fault_id for f in f_rescue if f.fault_class == FaultClass.DS}
                    if before_m & now_ds:
                        surviving_non_chain.append(fo)
                        missing -= now_ds
            final_pats = chains + surviving_non_chain
        else:
            final_pats = chains + non_chains

        # Re-order if configured (preserving chain_test at slot 0)
        if self.compaction.order_metric != "none":
            final_pats = order_pattern_set(
                flat_model,
                faults,
                final_pats,
                metric=self.compaction.order_metric,
                pi_order=eff_pi,
                po_order=eff_po,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                possible_credit=possible_credit,
                transparent_latches=transparent_latches,
            )

        # Re-index sequential pattern_ids & sync caller's faults list cleanly
        for idx, p in enumerate(final_pats):
            p.pattern_id = idx

        # Reset previously detected faults to ND before fresh final grading so detected_pattern_id stays exact
        for f in faults:
            if f.fault_class in (FaultClass.DS, FaultClass.PT, FaultClass.PU):
                f.fault_class = FaultClass.ND
                f.detected_pattern_id = None

        f_list_mut = list(faults)
        _simulate_pattern_slice(
            flat_model,
            f_list_mut,
            final_pats,
            pi_order=eff_pi,
            po_order=eff_po,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
            mapped_sdc_exceptions=mapped_sdc_exceptions,
            possible_credit=possible_credit,
            transparent_latches=transparent_latches,
        )
        detected_after = sum(f.equivalent_count for f in f_list_mut if f.fault_class == FaultClass.DS)
        dropped_red = max(0, orig_count - len(final_pats) - merged_count)

        out_pset = PatternSet(
            name=pattern_set.name,
            fault_type=pattern_set.fault_type,
            mode_name=pattern_set.mode_name,
            pi_order=pattern_set.pi_order,
            po_order=pattern_set.po_order,
            chain_order=pattern_set.chain_order,
            patterns=final_pats,
        )
        return CompactionResult(
            pattern_set=out_pset,
            original_count=orig_count,
            compacted_count=len(final_pats),
            merged_cubes=merged_count,
            dropped_redundant=dropped_red,
            detected_before=detected_before,
            detected_after=detected_after,
            shift_toggle_pct_before=tog_before,
            shift_toggle_pct_after=compute_shift_toggle_rate(final_pats),
            statistics=FaultStatistics.from_faults(f_list_mut, possible_credit=possible_credit),
        )


def order_pattern_set(
    flat_model: FlatModel,
    faults: Sequence[Fault],
    patterns: Sequence[Pattern],
    *,
    metric: str = "effectiveness",
    pi_order: Sequence[str] = (),
    po_order: Sequence[str] = (),
    scan_modes: Sequence[ScanMode] = (),
    tied_gate_values: Mapping[int, str] | None = None,
    mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
    possible_credit: float = 0.5,
    transparent_latches: bool = True,
) -> list[Pattern]:
    """Reorder non-chain patterns by ``effectiveness``, ``power``, or keep order (``none``)."""
    chains = [_clone_pattern(p) for p in patterns if p.pattern_type == PatternType.CHAIN_TEST]
    work = [_clone_pattern(p) for p in patterns if p.pattern_type != PatternType.CHAIN_TEST]
    if metric == "none" or len(work) < 2:
        res = chains + work
        for idx, p in enumerate(res):
            p.pattern_id = idx
        return res

    if metric == "power":
        work.sort(key=lambda p: (compute_pattern_toggle_count(p)[0], p.pattern_id))
    else:
        # effectiveness: compute fresh fault-coverage yield per individual pattern, sort descending
        scored: list[tuple[int, int, Pattern]] = []
        for idx, p in enumerate(work):
            f_tmp = _clone_faults_as_nd(faults)
            ds_ids = _simulate_pattern_slice(
                flat_model,
                f_tmp,
                [p],
                pi_order=pi_order,
                po_order=po_order,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                possible_credit=possible_credit,
                transparent_latches=transparent_latches,
            )
            scored.append((len(ds_ids), -idx, p))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        work = [item[2] for item in scored]

    res = chains + work
    for idx, p in enumerate(res):
        p.pattern_id = idx
    return res


# =============================================================================
# Multiple Detection (N-Detect ATPG) Runner
# =============================================================================


class MultipleDetectionRunner:
    """N-detect ATPG extension generating diverse detecting vectors (``set_multiple_detection``)."""

    def __init__(self, options: MultipleDetectionOptions | None = None) -> None:
        self.options = options or MultipleDetectionOptions()

    def count_detections(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        patterns: Sequence[Pattern],
        *,
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        scan_modes: Sequence[ScanMode] = (),
        tied_gate_values: Mapping[int, str] | None = None,
        mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
    ) -> dict[int, int]:
        """Count distinct patterns in ``patterns`` that detect each fault."""
        counts: dict[int, int] = {f.fault_id: 0 for f in faults if f.fault_class == FaultClass.DS}
        if not counts or not patterns:
            return counts
        non_chain = [p for p in patterns if p.pattern_type != PatternType.CHAIN_TEST]
        for p in non_chain:
            f_tmp = _clone_faults_as_nd(faults)
            ds_ids = _simulate_pattern_slice(
                flat_model,
                f_tmp,
                [p],
                pi_order=pi_order,
                po_order=po_order,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                possible_credit=0.5,
                transparent_latches=True,
            )
            for fid in ds_ids:
                if fid in counts:
                    counts[fid] += 1
        return counts

    def generate_n_detect(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        existing_patterns: list[Pattern],
        *,
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        scan_modes: Sequence[ScanMode] = (),
        tied_pi_values: Mapping[str, str] | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
        fill_options: AtpgFillOptions | None = None,
        podem_options: PodemOptions | None = None,
    ) -> MultipleDetectionResult:
        """Synthesize additional diverse vectors until testable DS faults reach ``n_detect``."""
        n_target = self.options.n_detect
        counts = self.count_detections(
            flat_model,
            faults,
            existing_patterns,
            pi_order=pi_order,
            po_order=po_order,
            scan_modes=scan_modes,
            tied_gate_values=tied_gate_values,
            mapped_sdc_exceptions=mapped_sdc_exceptions,
        )
        added = 0
        if n_target <= 1 or not counts:
            min_d = min(counts.values()) if counts else 0
            sat = sum(1 for c in counts.values() if c >= n_target)
            return MultipleDetectionResult(
                n_detect=n_target,
                total_testable=len(counts),
                satisfied_faults=sat,
                min_detections=min_d,
                patterns_added=0,
                detect_counts=counts,
            )

        base_popts = podem_options or PodemOptions()
        eff_pi = tuple(pi_order) if pi_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
        )
        eff_po = tuple(po_order) if po_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
        )
        seen_sigs: set[tuple[str, tuple[tuple[str, str], ...]]] = {
            (p.pi_values, tuple(sorted(p.scan_loads.items())))
            for p in existing_patterns
        }

        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = int(gid)
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = int(gid)

        free_pis = [
            pn
            for pn in eff_pi
            if pn not in dict(tied_pi_values or {})
            and pn not in dict(clock_off_states or {})
            and pi_name_to_gid.get(pn, -1) not in dict(tied_gate_values or {})
        ]

        max_rounds = max(n_target * 4, self.options.n_detect_depth * 3)
        rng = random.Random((fill_options.seed if fill_options else 1) + 97)

        for rnd in range(max_rounds):
            needy = [f for f in faults if f.fault_id in counts and counts[f.fault_id] < n_target]
            if not needy:
                break

            # Build single diverse perturbation pass: force a random free PI or complement random X fill
            round_tied_pi = dict(tied_pi_values or {})
            if free_pis and rnd > 0:
                pin_choice = free_pis[rnd % len(free_pis)]
                round_tied_pi[pin_choice] = rng.choice(("0", "1"))

            f_probe = _clone_faults_as_nd(needy)
            p_opts = PodemOptions(
                abort_limit=base_popts.abort_limit,
                max_patterns=max(1, len(needy)),
                cpu_time_limit=base_popts.cpu_time_limit,
                use_unique_sensitization=base_popts.use_unique_sensitization,
                x_fill_mode="random",
                seed=base_popts.seed + rnd + 17,
                collateral_batch_size=1,
            )
            p_res = PodemGenerator(p_opts).generate(
                flat_model,
                f_probe,
                scan_modes=scan_modes,
                pi_order=eff_pi,
                po_order=eff_po,
                tied_pi_values=round_tied_pi,
                tied_gate_values=tied_gate_values,
                clock_off_states=clock_off_states,
                start_pattern_id=len(existing_patterns),
            )
            new_this_round: list[Pattern] = []
            for p in p_res.patterns:
                sig = (p.pi_values, tuple(sorted(p.scan_loads.items())))
                if sig in seen_sigs:
                    # Flip a single non-essential bit across PIs or scan_loads cleanly to synthesize distinct vector
                    pi_chars = list(p.pi_values)
                    found_new = False
                    for idx_c, pname in enumerate(eff_pi):
                        if pname in free_pis and idx_c < len(pi_chars):
                            pi_chars[idx_c] = "1" if pi_chars[idx_c] == "0" else "0"
                            cand_pi = "".join(pi_chars)
                            cand_sig = (cand_pi, sig[1])
                            if cand_sig not in seen_sigs:
                                p.pi_values = cand_pi
                                sig = cand_sig
                                found_new = True
                                break
                            pi_chars[idx_c] = "1" if pi_chars[idx_c] == "0" else "0"
                    if not found_new and p.scan_loads:
                        for ch_n, bits in sorted(p.scan_loads.items()):
                            b_arr = list(bits)
                            for b_i in range(len(b_arr)):
                                b_arr[b_i] = "1" if b_arr[b_i] == "0" else "0"
                                cand_scans = dict(p.scan_loads)
                                cand_scans[ch_n] = "".join(b_arr)
                                cand_sig = (p.pi_values, tuple(sorted(cand_scans.items())))
                                if cand_sig not in seen_sigs:
                                    p.scan_loads = cand_scans
                                    sig = cand_sig
                                    found_new = True
                                    break
                                b_arr[b_i] = "1" if b_arr[b_i] == "0" else "0"
                            if found_new:
                                break
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    p.pattern_id = len(existing_patterns)
                    existing_patterns.append(p)
                    new_this_round.append(p)
                    added += 1

            # Update per-fault unique detection counts across newly added vectors
            for np in new_this_round:
                f_chk = _clone_faults_as_nd(faults)
                ds_ids = _simulate_pattern_slice(
                    flat_model,
                    f_chk,
                    [np],
                    pi_order=eff_pi,
                    po_order=eff_po,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gate_values,
                    mapped_sdc_exceptions=mapped_sdc_exceptions,
                    possible_credit=0.5,
                    transparent_latches=True,
                )
                for fid in ds_ids:
                    if fid in counts:
                        counts[fid] += 1

        min_d = min(counts.values()) if counts else 0
        sat = sum(1 for c in counts.values() if c >= n_target)
        return MultipleDetectionResult(
            n_detect=n_target,
            total_testable=len(counts),
            satisfied_faults=sat,
            min_detections=min_d,
            patterns_added=added,
            detect_counts=counts,
        )


__all__ = [
    "AtpgFillOptions",
    "CompactionOptions",
    "CompactionResult",
    "MultipleDetectionOptions",
    "MultipleDetectionResult",
    "MultipleDetectionRunner",
    "PatternCompactor",
    "VALID_COMPACTION_MODES",
    "VALID_FILL_MODES",
    "VALID_MERGE_EFFORTS",
    "VALID_ORDER_METRICS",
    "apply_atpg_fill",
    "compute_pattern_toggle_count",
    "compute_shift_toggle_rate",
    "merge_compatible_cubes",
    "order_pattern_set",
]
