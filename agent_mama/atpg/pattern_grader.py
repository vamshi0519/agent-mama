"""Stage I External Pattern Grading, Startup-Cache Verifier & Filtering (Phase 64, M080/M081/M082).

Implements:
- ``PatternFilterSpec`` / ``parse_range_spec`` / ``apply_pattern_filter``
  backing ``set_pattern_filtering``, ``get_pattern_filtering``, and ``-Range``/``-Begin``/``-End``
  across every pattern format writer (M081).
- ``grade_patterns`` backing ``simulate_patterns [-source {internal|external|random|bist}] [-store_patterns {all|effective|none}]`` (M080).
- ``verify_patterns_compatibility`` providing startup cache signature validation
  and structural netlist/procedure compatibility checks (``verify_patterns``).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
from typing import Any, Mapping, Sequence

from agent_mama.atpg.atpg_engine import AtpgEngine
from agent_mama.atpg.bit_parallel_sim import BitParallelFaultSimulator, FaultSimResult
from agent_mama.atpg.seq_atpg import simulate_sequential_patterns
from agent_mama.atpg.transition_atpg import simulate_transition_patterns
from agent_mama.core.models import (
    DesignIR,
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatModel,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
)
from agent_mama.core.sdc_upf_parser import MappedExceptionCone
from agent_mama.errors import ConstraintError, TessentCommandError

VALID_SIM_SOURCES: frozenset[str] = frozenset({"internal", "external", "random", "bist"})
VALID_STORE_MODES: frozenset[str] = frozenset({"all", "effective", "none"})
_RANGE_RE = re.compile(r"^\s*(\d+)\s*(?:(?:\.\.|:|-)\s*(\d+)\s*)?$")


def parse_range_spec(spec: str) -> tuple[int, int]:
    """Parse ``start:end``, ``start-end``, ``start..end``, or single index ``idx``."""
    m = _RANGE_RE.match(str(spec))
    if not m:
        raise TessentCommandError(
            f"Invalid -Range specification '{spec}'; expected 'start:end', 'start-end', 'start..end', or integer index.",
            code="CMD-005",
        )
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if start > end:
        raise TessentCommandError(
            f"Invalid pattern range '{spec}': start index {start} > end index {end}.",
            code="CMD-005",
        )
    return start, end


@dataclass(frozen=True, slots=True)
class PatternFilterSpec:
    """Global or per-command pattern slice/set filter applied across writers (M081)."""

    begin: int | None = None
    end: int | None = None
    sample: int = 1
    pattern_sets: tuple[str, ...] = ("chain", "scan")
    pattern_type: str | None = None

    def __post_init__(self) -> None:
        if self.sample < 1:
            raise TessentCommandError(
                f"Invalid pattern sample stride '{self.sample}'; expected >= 1.",
                code="CMD-005",
            )
        if self.begin is not None and self.begin < 0:
            raise TessentCommandError(
                f"Invalid begin index '{self.begin}'; expected >= 0.",
                code="CMD-005",
            )
        if self.end is not None and self.end < 0:
            raise TessentCommandError(
                f"Invalid end index '{self.end}'; expected >= 0.",
                code="CMD-005",
            )
        if self.begin is not None and self.end is not None and self.begin > self.end:
            raise TessentCommandError(
                f"Invalid pattern filter range begin={self.begin} > end={self.end}.",
                code="CMD-005",
            )

    @property
    def is_active(self) -> bool:
        return (
            self.begin is not None
            or self.end is not None
            or self.sample > 1
            or self.pattern_sets != ("chain", "scan")
            or self.pattern_type is not None
        )

    def merged_with(
        self,
        *,
        begin: int | None = None,
        end: int | None = None,
        range_spec: str | None = None,
        sample: int | None = None,
        pattern_sets: tuple[str, ...] | None = None,
        pattern_type: str | None = None,
    ) -> PatternFilterSpec:
        r_begin = begin
        r_end = end
        if range_spec is not None:
            rb, re_ = parse_range_spec(range_spec)
            if r_begin is None:
                r_begin = rb
            if r_end is None:
                r_end = re_
        return PatternFilterSpec(
            begin=r_begin if r_begin is not None else self.begin,
            end=r_end if r_end is not None else self.end,
            sample=sample if sample is not None else self.sample,
            pattern_sets=pattern_sets if pattern_sets is not None else self.pattern_sets,
            pattern_type=pattern_type if pattern_type is not None else self.pattern_type,
        )

    def format_summary(self) -> str:
        if not self.is_active:
            return "// Pattern Filtering: none (all patterns active)"
        parts: list[str] = []
        if self.begin is not None or self.end is not None:
            parts.append(f"range={self.begin if self.begin is not None else 0}:{self.end if self.end is not None else 'end'}")
        if self.sample > 1:
            parts.append(f"sample={self.sample}")
        if self.pattern_sets != ("chain", "scan"):
            parts.append(f"sets={','.join(self.pattern_sets)}")
        if self.pattern_type:
            parts.append(f"type={self.pattern_type}")
        return "// Pattern Filtering: " + " ".join(parts)


def apply_pattern_filter(
    pattern_set: PatternSet | None,
    filt: PatternFilterSpec | None,
) -> PatternSet | None:
    """Return a filtered view/copy of ``pattern_set`` respecting ``filt``."""
    if pattern_set is None or filt is None or not filt.is_active:
        return pattern_set

    wanted = {k.strip().lower() for k in filt.pattern_sets if k.strip()}
    if not wanted or "all" in wanted:
        wanted = {"chain", "scan"}

    by_set: list[Pattern] = []
    for p in pattern_set.patterns:
        is_ch = p.pattern_type == PatternType.CHAIN_TEST
        if not ((is_ch and "chain" in wanted) or (not is_ch and "scan" in wanted)):
            continue
        if filt.pattern_type and p.pattern_type.value != filt.pattern_type.lower():
            continue
        by_set.append(p)

    b_idx = 0 if filt.begin is None else filt.begin
    e_idx = (len(by_set) - 1) if filt.end is None else min(filt.end, len(by_set) - 1)
    sliced = by_set[b_idx : e_idx + 1] if (by_set and b_idx <= e_idx) else []
    if filt.sample > 1:
        sliced = [p for i, p in enumerate(sliced) if i % filt.sample == 0]

    return PatternSet(
        name=pattern_set.name,
        fault_type=pattern_set.fault_type,
        mode_name=pattern_set.mode_name,
        pi_order=pattern_set.pi_order,
        po_order=pattern_set.po_order,
        chain_order=pattern_set.chain_order,
        patterns=sliced,
        attributes=dict(pattern_set.attributes),
    )


@dataclass(frozen=True, slots=True)
class GradingOptions:
    """Execution options for ``simulate_patterns`` (M080)."""

    source: str = "internal"  # "internal" | "external" | "random" | "bist"
    store_patterns: str = "all"  # "all" | "effective" | "none"
    pattern_count: int | None = None
    seed: int = 1
    pattern_set_name: str | None = None

    def __post_init__(self) -> None:
        if self.source not in VALID_SIM_SOURCES:
            raise TessentCommandError(
                f"Invalid -source '{self.source}'; expected one of {sorted(VALID_SIM_SOURCES)}.",
                code="CMD-005",
            )
        if self.store_patterns not in VALID_STORE_MODES:
            raise TessentCommandError(
                f"Invalid -store_patterns '{self.store_patterns}'; expected one of {sorted(VALID_STORE_MODES)}.",
                code="CMD-005",
            )


@dataclass(frozen=True, slots=True)
class GradingResult:
    """Outcome from fault-grading external, internal, random, or BIST vectors."""

    source: str
    store_patterns: str
    patterns_simulated: int
    patterns_retained: int
    detected_ds: int
    possible_pt: int
    remaining_nd: int
    statistics: FaultStatistics
    retained_pattern_set: PatternSet | None
    mode_label: str = "comb_scan"

    def format_summary(self) -> str:
        return (
            f"// Note: simulate_patterns (-source {self.source}, store={self.store_patterns}, "
            f"mode={self.mode_label}): simulated={self.patterns_simulated}, retained={self.patterns_retained}, "
            f"DS+={self.detected_ds}, PT={self.possible_pt}, ND={self.remaining_nd}, "
            f"test_coverage={self.statistics.test_coverage_pct:.2f}%, "
            f"fault_coverage={self.statistics.fault_coverage_pct:.2f}%."
        )


def _generate_bist_lfsr_patterns(
    flat_model: FlatModel,
    *,
    design_name: str,
    scan_modes: Sequence[ScanMode],
    clock_off_states: Mapping[str, str],
    tied_pi_values: Mapping[str, str],
    pattern_count: int,
    seed: int,
    fault_type: FaultType,
) -> PatternSet:
    """Generate deterministic 31-bit Galois LFSR PRPG patterns for ``-source bist``."""
    pi_names = [flat_model.gates[int(gid)].name for gid in flat_model.pi_ids]
    po_names = [flat_model.gates[int(gid)].name for gid in flat_model.po_ids]

    fixed_pi: dict[int, str] = {}
    for idx, pname in enumerate(pi_names):
        if pname in tied_pi_values:
            fixed_pi[idx] = tied_pi_values[pname]
        elif pname in clock_off_states:
            fixed_pi[idx] = clock_off_states[pname]

    chains: list[ScanChain] = [ch for sm in scan_modes for ch in sm.chains]
    chain_order = tuple(ch.name for ch in chains)
    mode_name = scan_modes[0].name if scan_modes else "internal"

    lfsr = (seed if seed > 0 else 1) & 0x7FFFFFFF
    if lfsr == 0:
        lfsr = 0x5A5A5A5A

    def _next_bit() -> str:
        nonlocal lfsr
        lsb = lfsr & 1
        lfsr >>= 1
        if lsb:
            lfsr ^= 0x48000000  # x^31 + x^28 + 1 primitive polynomial
        return "1" if lsb else "0"

    pats: list[Pattern] = []
    for pid in range(max(1, pattern_count)):
        pi_bits = [
            fixed_pi[i] if i in fixed_pi else _next_bit()
            for i in range(len(pi_names))
        ]
        loads = {
            ch.name: "".join(_next_bit() for _ in range(max(1, ch.length)))
            for ch in chains
        }
        pats.append(
            Pattern(
                pattern_id=pid,
                pattern_type=PatternType.BIST,
                pi_values="".join(pi_bits),
                po_expected="X" * len(po_names),
                scan_loads=loads,
                cycles=1,
            )
        )

    return PatternSet(
        name=f"{design_name}_bist",
        fault_type=fault_type,
        mode_name=mode_name,
        pi_order=tuple(pi_names),
        po_order=tuple(po_names),
        chain_order=chain_order,
        patterns=pats,
    )


def grade_patterns(
    flat_model: FlatModel,
    faults: list[Fault],
    *,
    options: GradingOptions,
    pattern_set: PatternSet | None = None,
    design_name: str = "design",
    scan_modes: Sequence[ScanMode] = (),
    tied_pi_values: Mapping[str, str] = (),
    tied_gate_values: Mapping[int, str] = (),
    clock_off_states: Mapping[str, str] = (),
    mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
    sdc_masking: bool = True,
    transparent_latches: bool = True,
    simulator: BitParallelFaultSimulator | None = None,
    atpg_engine: AtpgEngine | None = None,
    fault_type_str: str = "stuck",
) -> GradingResult:
    """Grade internal/external/random/BIST patterns and enforce ``-store_patterns``."""
    sim = simulator or BitParallelFaultSimulator()
    poss_credit = sim.options.possible_credit

    if options.source == "bist":
        cnt = options.pattern_count if options.pattern_count is not None else 64
        try:
            ft_enum = FaultType("STR" if fault_type_str == "transition" else "SA0")
        except ValueError:
            ft_enum = FaultType.SA0
        active_ps = _generate_bist_lfsr_patterns(
            flat_model,
            design_name=design_name,
            scan_modes=scan_modes,
            clock_off_states=clock_off_states,
            tied_pi_values=tied_pi_values,
            pattern_count=cnt,
            seed=options.seed,
            fault_type=ft_enum,
        )
    elif options.source == "random":
        eng = atpg_engine or AtpgEngine()
        cnt = options.pattern_count if options.pattern_count is not None else eng.options.random.batch_size
        _, active_ps = eng.simulate_random(
            flat_model,
            faults,
            pattern_count=cnt,
            seed=options.seed,
            design_name=design_name,
            scan_modes=scan_modes,
            tied_pi_values=tied_pi_values,
            tied_gate_values=tied_gate_values,
            clock_off_states=clock_off_states,
            simulator=sim,
        )
        # Recompute retained subset if effective/none requested
        if options.store_patterns == "none":
            stored_ps: PatternSet | None = None
            retained_cnt = 0
        elif options.store_patterns == "effective":
            det_ids = {f.detected_pattern_id for f in faults if f.fault_class == FaultClass.DS and f.detected_pattern_id is not None}
            kept = [p for p in active_ps.patterns if p.pattern_id in det_ids]
            stored_ps = PatternSet(
                name=active_ps.name,
                fault_type=active_ps.fault_type,
                mode_name=active_ps.mode_name,
                pi_order=active_ps.pi_order,
                po_order=active_ps.po_order,
                chain_order=active_ps.chain_order,
                patterns=kept,
                attributes=dict(active_ps.attributes),
            )
            retained_cnt = len(kept)
        else:
            stored_ps = active_ps
            retained_cnt = active_ps.pattern_count
        stats = FaultStatistics.from_faults(faults, possible_credit=poss_credit)
        det_ds = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.DS)
        pt_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PT)
        nd_rem = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
        return GradingResult(
            source=options.source,
            store_patterns=options.store_patterns,
            patterns_simulated=active_ps.pattern_count,
            patterns_retained=retained_cnt,
            detected_ds=det_ds,
            possible_pt=pt_cnt,
            remaining_nd=nd_rem,
            statistics=stats,
            retained_pattern_set=stored_ps,
            mode_label="random",
        )
    else:
        if pattern_set is None or not pattern_set.patterns:
            raise TessentCommandError(
                f"No {options.source} patterns loaded in session. Load patterns via read_patterns or run create_patterns first.",
                code="CMD-004",
            )
        active_ps = pattern_set

    is_trans = (
        fault_type_str == "transition"
        or active_ps.fault_type in (FaultType.STR, FaultType.STF)
        or any(p.pattern_type in (PatternType.LOC_TRANSITION, PatternType.LOS_TRANSITION) for p in active_ps.patterns)
        or any(f.fault_type in (FaultType.STR, FaultType.STF) for f in faults)
    )
    has_seq = (
        not is_trans
        and any(
            p.pattern_type in (PatternType.CLOCK_SEQUENTIAL, PatternType.MULTIPLE_LOAD)
            or (p.pattern_type != PatternType.CHAIN_TEST and (p.cycles > 1 or bool(p.frames)))
            for p in active_ps.patterns
        )
    )

    retained_list: list[Pattern] = []
    if options.store_patterns == "effective":
        for pat in active_ps.patterns:
            single_ps = PatternSet(
                name=active_ps.name,
                fault_type=active_ps.fault_type,
                mode_name=active_ps.mode_name,
                pi_order=active_ps.pi_order,
                po_order=active_ps.po_order,
                chain_order=active_ps.chain_order,
                patterns=[pat],
            )
            if is_trans:
                res_s = simulate_transition_patterns(
                    flat_model,
                    faults,
                    single_ps,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gate_values,
                    mapped_sdc_exceptions=mapped_sdc_exceptions,
                    sdc_masking=sdc_masking,
                    possible_credit=poss_credit,
                )
                gained = res_s.detected_ds
            elif has_seq:
                res_s = simulate_sequential_patterns(
                    flat_model,
                    faults,
                    single_ps,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gate_values,
                    possible_credit=poss_credit,
                    transparent_latches=transparent_latches,
                )
                gained = res_s.detected_ds
            else:
                res_f: FaultSimResult = sim.simulate(
                    flat_model,
                    faults,
                    single_ps,
                    scan_modes=scan_modes,
                    tied_gate_values=tied_gate_values,
                )
                gained = res_f.newly_detected_ds
            if gained > 0:
                retained_list.append(pat)
    else:
        if is_trans:
            simulate_transition_patterns(
                flat_model,
                faults,
                active_ps,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                mapped_sdc_exceptions=mapped_sdc_exceptions,
                sdc_masking=sdc_masking,
                possible_credit=poss_credit,
            )
        elif has_seq:
            simulate_sequential_patterns(
                flat_model,
                faults,
                active_ps,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
                possible_credit=poss_credit,
                transparent_latches=transparent_latches,
            )
        else:
            sim.simulate(
                flat_model,
                faults,
                active_ps,
                scan_modes=scan_modes,
                tied_gate_values=tied_gate_values,
            )
        if options.store_patterns == "all":
            retained_list = list(active_ps.patterns)

    stats = FaultStatistics.from_faults(faults, possible_credit=poss_credit)
    det_ds = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.DS)
    pt_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PT)
    nd_rem = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)

    if options.store_patterns == "none":
        final_ps: PatternSet | None = None
    else:
        final_ps = PatternSet(
            name=active_ps.name,
            fault_type=active_ps.fault_type,
            mode_name=active_ps.mode_name,
            pi_order=active_ps.pi_order,
            po_order=active_ps.po_order,
            chain_order=active_ps.chain_order,
            patterns=retained_list,
            attributes=dict(active_ps.attributes),
        )

    mode_lbl = "transition" if is_trans else ("sequential" if has_seq else ("bist" if options.source == "bist" else "comb_scan"))
    return GradingResult(
        source=options.source,
        store_patterns=options.store_patterns,
        patterns_simulated=active_ps.pattern_count,
        patterns_retained=len(retained_list) if final_ps is not None else 0,
        detected_ds=det_ds,
        possible_pt=pt_cnt,
        remaining_nd=nd_rem,
        statistics=stats,
        retained_pattern_set=final_ps,
        mode_label=mode_lbl,
    )


@dataclass(frozen=True, slots=True)
class PatternVerificationReport:
    """Validation report produced by ``verify_patterns`` including startup cache status."""

    valid: bool
    cache_status: str  # "VERIFIED" | "HIT" | "MISMATCH"
    startup_cache_key: str
    pattern_count: int
    chain_count: int
    issues: tuple[str, ...] = ()

    def format_report(self) -> str:
        status_lbl = "PASS" if self.valid else "FAIL"
        lines = [
            f"// Note: verify_patterns: {status_lbl} (startup_cache={self.cache_status} "
            f"[{self.startup_cache_key}], patterns={self.pattern_count}, chains={self.chain_count}, "
            f"issues={len(self.issues)})."
        ]
        for msg in self.issues:
            lines.append(f"//   issue: {msg}")
        return "\n".join(lines)


def _compute_startup_cache_signature(
    flat_model: FlatModel,
    *,
    design: DesignIR | None,
    scan_modes: Sequence[ScanMode],
    clock_off_states: Mapping[str, str],
    test_proc: Any,
    pattern_set: PatternSet,
) -> str:
    h = hashlib.sha256()
    top_name = design.top_module if design is not None else pattern_set.name
    h.update(f"design={top_name};gates={len(flat_model.gates)};".encode("utf-8"))
    for cn, st in sorted(clock_off_states.items()):
        h.update(f"clk:{cn}={st};".encode("utf-8"))
    for sm in scan_modes:
        for ch in sm.chains:
            h.update(f"ch:{sm.name}/{ch.name}:{ch.length}:{ch.scan_in}:{ch.scan_out};".encode("utf-8"))
    procs = getattr(test_proc, "procedures", {})
    if isinstance(procs, Mapping):
        for pname in sorted(procs):
            h.update(f"proc:{pname};".encode("utf-8"))
    h.update(f"pi={','.join(pattern_set.pi_order)};po={','.join(pattern_set.po_order)};".encode("utf-8"))
    return h.hexdigest()[:12]


def verify_patterns_compatibility(
    flat_model: FlatModel,
    pattern_set: PatternSet | None,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    clock_off_states: Mapping[str, str] = (),
    test_proc: Any = None,
    startup_cache: dict[str, str] | None = None,
    ignore_errors: bool = False,
) -> PatternVerificationReport:
    """Verify ``pattern_set`` compatibility against netlist, scan chains, and startup cache."""
    if pattern_set is None or not pattern_set.patterns:
        raise TessentCommandError(
            "No patterns loaded in session to verify. Run create_patterns or read_patterns first.",
            code="CMD-004",
        )

    issues: list[str] = []
    pi_names_flat: set[str] = set()
    for gid in flat_model.pi_ids:
        g = flat_model.gates[int(gid)]
        for nm in (g.name, g.hier_pin):
            if nm:
                pi_names_flat.add(nm)
                pi_names_flat.add(nm.split("[", 1)[0])

    po_names_flat: set[str] = set()
    for gid in flat_model.po_ids:
        g = flat_model.gates[int(gid)]
        for nm in (g.name, g.hier_pin):
            if nm:
                po_names_flat.add(nm)
                po_names_flat.add(nm.split("[", 1)[0])

    for pname in pattern_set.pi_order:
        base = pname.split("[", 1)[0]
        if pname not in pi_names_flat and base not in pi_names_flat:
            issues.append(f"Pattern PI '{pname}' does not match any flat-model primary input.")

    for pname in pattern_set.po_order:
        base = pname.split("[", 1)[0]
        if pname not in po_names_flat and base not in po_names_flat:
            issues.append(f"Pattern PO '{pname}' does not match any flat-model primary output.")

    chain_map: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_map.setdefault(ch.name, ch)

    if chain_map and pattern_set.chain_order:
        if len(pattern_set.chain_order) != len(chain_map):
            issues.append(
                f"Chain count mismatch: pattern_set has {len(pattern_set.chain_order)}, session has {len(chain_map)}."
            )
        for cname in pattern_set.chain_order:
            if cname not in chain_map:
                issues.append(f"Unknown scan chain '{cname}' (configured: {sorted(chain_map)}).")

    n_pi = len(pattern_set.pi_order)
    n_po = len(pattern_set.po_order)
    for pat in pattern_set.patterns:
        if pat.pi_values and n_pi > 0 and len(pat.pi_values) != n_pi:
            issues.append(f"Pattern #{pat.pattern_id} PI width {len(pat.pi_values)} != {n_pi}.")
        if pat.po_expected and n_po > 0 and len(pat.po_expected) != n_po:
            issues.append(f"Pattern #{pat.pattern_id} PO width {len(pat.po_expected)} != {n_po}.")
        for cn, bits in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            ref = chain_map.get(cn)
            if ref is not None and ref.length > 0 and len(bits) != ref.length:
                issues.append(f"Pattern #{pat.pattern_id} chain '{cn}' length {len(bits)} != {ref.length}.")

    sig = _compute_startup_cache_signature(
        flat_model,
        design=design,
        scan_modes=scan_modes,
        clock_off_states=clock_off_states,
        test_proc=test_proc,
        pattern_set=pattern_set,
    )

    if issues:
        if not ignore_errors:
            raise ConstraintError(
                f"verify_patterns failed ({len(issues)} issue(s)): {'; '.join(issues[:3])}",
                code="CONS-004",
            )
        return PatternVerificationReport(
            valid=False,
            cache_status="MISMATCH",
            startup_cache_key=sig,
            pattern_count=pattern_set.pattern_count,
            chain_count=len(pattern_set.chain_order),
            issues=tuple(issues),
        )

    cache_hit = False
    if startup_cache is not None:
        key_id = pattern_set.name or "default"
        if startup_cache.get(key_id) == sig:
            cache_hit = True
        else:
            startup_cache[key_id] = sig

    return PatternVerificationReport(
        valid=True,
        cache_status="HIT" if cache_hit else "VERIFIED",
        startup_cache_key=sig,
        pattern_count=pattern_set.pattern_count,
        chain_count=len(pattern_set.chain_order),
        issues=(),
    )


__all__ = [
    "GradingOptions",
    "GradingResult",
    "PatternFilterSpec",
    "PatternVerificationReport",
    "VALID_SIM_SOURCES",
    "VALID_STORE_MODES",
    "apply_pattern_filter",
    "grade_patterns",
    "parse_range_spec",
    "verify_patterns_compatibility",
]
