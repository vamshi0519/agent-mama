"""Simulation Mismatch & Failure Diagnosis Analyzer (Phase 70, M088/M089/M090).

Implements:
- ``MismatchAnalyzer``: Traces failing PO / ``SCAN_UNLOAD`` / ``SCAN_SHIFT`` cycles
  backward through ``FlatModel`` fan-in cones and correlates:
  - SDF ``$setup`` / ``$hold`` violations (``TIMING_VIOLATION``)
  - Clock monitor period / OCC / arrival-skew anomalies (``CLOCK_SKEW_OR_PERIOD``)
  - Odd clock-path inverter parity / off-state inversion (``INVERTED_CLOCK_POLARITY``)
  - PI ties, mask constraints & active DRC hits in cone (``CONSTRAINT_OR_PI_TIE_CONFLICT``)
  - Uninitialized / ``TIEX`` / ``X``-capture origins (``SHADOW_OR_X_CAPTURE``)
  - Serial shift chain cell localization (``SHIFT_PATH_CORRUPTION``)
  - Cell library anomalies (``LIBRARY_OR_PIN_MISMATCH``) & combinational logic cones
- ``write_failures_file`` / ``read_failures_file``: Portable failure log export/import.
- ``write_diagnosis_report`` / ``format_diagnosis_report`` / ``format_mismatch_sources``.

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
``agent_mama.sim`` modules (never imports ``atpg``, ``dft``, ``shell``, ``agents``, or ``ui``).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    DesignIR,
    DrcViolation,
    FlatGate,
    FlatModel,
    GateType,
    ScanMode,
)
from agent_mama.errors import SimulationError
from agent_mama.sim.event_kernel import TimingViolationRecord, normalize_logic4
from agent_mama.sim.monitors import ClockViolationRecord, ShiftCellMismatch
from agent_mama.sim.simulator import ChainCellEntry, SimulationMismatchDetail, SimulationResult
from agent_mama.sim.vcd_writer import VcdIndexedReader


class RootCauseCategory:
    """Canonical simulation mismatch diagnosis categories."""

    TIMING_VIOLATION = "TIMING_VIOLATION"
    CLOCK_SKEW_OR_PERIOD = "CLOCK_SKEW_OR_PERIOD"
    INVERTED_CLOCK_POLARITY = "INVERTED_CLOCK_POLARITY"
    CONSTRAINT_OR_PI_TIE_CONFLICT = "CONSTRAINT_OR_PI_TIE_CONFLICT"
    SHADOW_OR_X_CAPTURE = "SHADOW_OR_X_CAPTURE"
    SHIFT_PATH_CORRUPTION = "SHIFT_PATH_CORRUPTION"
    LIBRARY_OR_PIN_MISMATCH = "LIBRARY_OR_PIN_MISMATCH"
    COMBINATIONAL_OR_LOGIC_MISMATCH = "COMBINATIONAL_OR_LOGIC_MISMATCH"


@dataclass(frozen=True, slots=True)
class DiagnosisOptions:
    """Configuration for ``MismatchAnalyzer`` cone depth, cycle matching, and ranking."""

    max_cone_depth: int = 8
    cycle_tolerance: int = 1
    max_suspects: int = 10
    include_vcd_trace: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_cone_depth": self.max_cone_depth,
            "cycle_tolerance": self.cycle_tolerance,
            "max_suspects": self.max_suspects,
            "include_vcd_trace": self.include_vcd_trace,
        }


@dataclass(frozen=True, slots=True)
class FailureEntry:
    """Normalized tester / simulation failure log record."""

    pattern_id: int
    cycle: int
    kind: str  # "PO" | "SCAN_UNLOAD" | "SCAN_SHIFT" | "TIMING"
    signal: str
    bit_index: int
    expected: str
    actual: str
    time_ps: int
    chain_name: str | None = None
    cell_idx: int | None = None
    hier_instance: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pattern_id": self.pattern_id,
            "cycle": self.cycle,
            "kind": self.kind,
            "signal": self.signal,
            "bit_index": self.bit_index,
            "expected": self.expected,
            "actual": self.actual,
            "time_ps": self.time_ps,
            "chain_name": self.chain_name,
            "cell_idx": self.cell_idx,
            "hier_instance": self.hier_instance,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FailureEntry:
        return cls(
            pattern_id=int(data.get("pattern_id", 0)),
            cycle=int(data.get("cycle", 0)),
            kind=str(data.get("kind", "PO")),
            signal=str(data.get("signal", "")),
            bit_index=int(data.get("bit_index", 0)),
            expected=str(data.get("expected", "X")),
            actual=str(data.get("actual", "X")),
            time_ps=int(data.get("time_ps", 0)),
            chain_name=str(data["chain_name"]) if data.get("chain_name") is not None else None,
            cell_idx=int(data["cell_idx"]) if data.get("cell_idx") is not None else None,
            hier_instance=str(data["hier_instance"]) if data.get("hier_instance") is not None else None,
        )


@dataclass(frozen=True, slots=True)
class SuspectRootCause:
    """Ranked root-cause suspect gate or sequential cell."""

    rank: int
    score: float
    category: str
    confidence: str  # "HIGH" | "MEDIUM" | "LOW"
    hier_instance: str
    gate_id: int | None
    cell_name: str | None
    signal: str
    pattern_id: int
    cycle: int
    time_ps: int
    evidence: str
    cone_instances: tuple[str, ...] = ()
    remediation: str = ""

    def format_line(self) -> str:
        loc = self.hier_instance or self.signal
        return (
            f"  #{self.rank} [{self.confidence} score={self.score:.2f}] {self.category} @ {loc} "
            f"(pat={self.pattern_id}, sig={self.signal}, t={self.time_ps}ps): {self.evidence}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "score": round(self.score, 4),
            "category": self.category,
            "confidence": self.confidence,
            "hier_instance": self.hier_instance,
            "gate_id": self.gate_id,
            "cell_name": self.cell_name,
            "signal": self.signal,
            "pattern_id": self.pattern_id,
            "cycle": self.cycle,
            "time_ps": self.time_ps,
            "evidence": self.evidence,
            "cone_instances": list(self.cone_instances),
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True)
class MismatchSourceRecord:
    """Backward-cone trace and localized suspects for one failing cycle/observation."""

    failure: FailureEntry
    target_instance: str
    cone_gate_ids: tuple[int, ...]
    cone_instances: tuple[str, ...]
    clock_domains: tuple[str, ...]
    vcd_snapshot: dict[str, str]
    suspects: tuple[SuspectRootCause, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "failure": self.failure.to_dict(),
            "target_instance": self.target_instance,
            "cone_gate_ids": list(self.cone_gate_ids),
            "cone_instances": list(self.cone_instances),
            "clock_domains": list(self.clock_domains),
            "vcd_snapshot": dict(self.vcd_snapshot),
            "suspects": [s.to_dict() for s in self.suspects],
        }


@dataclass(frozen=True, slots=True)
class DiagnosisReport:
    """Complete Phase 70 mismatch analysis and failure diagnosis report."""

    top_module: str
    mode: str
    passed: bool
    mismatch_count: int
    timing_violation_count: int
    failure_entries: tuple[FailureEntry, ...]
    mismatch_sources: tuple[MismatchSourceRecord, ...]
    suspects: tuple[SuspectRootCause, ...]
    options: DiagnosisOptions

    def primary_category(self) -> str | None:
        return self.suspects[0].category if self.suspects else None

    def format_summary(self) -> str:
        if self.passed and not self.failure_entries and self.timing_violation_count == 0:
            return (
                f"// Diagnosis ({self.top_module}, mode={self.mode}): "
                "PASS — 0 simulation mismatches and 0 timing violations to diagnose."
            )
        top_txt = self.suspects[0].format_line().strip() if self.suspects else "no localized suspect"
        return (
            f"// Diagnosis ({self.top_module}, mode={self.mode}): "
            f"{len(self.failure_entries)} failure(s), {self.timing_violation_count} timing violation(s), "
            f"{len(self.suspects)} suspect(s) | top={top_txt}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "top_module": self.top_module,
            "mode": self.mode,
            "passed": self.passed,
            "mismatch_count": self.mismatch_count,
            "timing_violation_count": self.timing_violation_count,
            "primary_category": self.primary_category(),
            "failure_entries": [f.to_dict() for f in self.failure_entries],
            "mismatch_sources": [m.to_dict() for m in self.mismatch_sources],
            "suspects": [s.to_dict() for s in self.suspects],
            "options": self.options.to_dict(),
        }


def _confidence_from_score(score: float) -> str:
    if score >= 0.85:
        return "HIGH"
    if score >= 0.60:
        return "MEDIUM"
    return "LOW"


def _parse_chain_target(signal: str) -> tuple[str | None, int | None]:
    # Handles "chain0:ts_so[1]" or "chain0[1]"
    s = signal.strip()
    if "[" in s and s.endswith("]"):
        prefix, idx_tok = s[:-1].rsplit("[", 1)
        chain = prefix.split(":", 1)[0].strip() if ":" in prefix else prefix.strip()
        try:
            return chain, int(idx_tok)
        except ValueError:
            return chain, None
    return None, None


def failures_from_simulation_result(
    sim_result: SimulationResult,
    *,
    chain_cells: Mapping[str, Sequence[ChainCellEntry]] | None = None,
) -> tuple[FailureEntry, ...]:
    """Extract normalized ``FailureEntry`` records from a ``SimulationResult``."""
    entries: list[FailureEntry] = []
    for idx, mm in enumerate(sim_result.mismatches):
        cname, parsed_idx = _parse_chain_target(mm.signal)
        hier: str | None = None
        if cname and parsed_idx is not None and chain_cells and cname in chain_cells:
            c_list = chain_cells[cname]
            if 0 <= parsed_idx < len(c_list):
                hier = c_list[parsed_idx].hier_instance
        entries.append(
            FailureEntry(
                pattern_id=mm.pattern_id,
                cycle=mm.bit_index if mm.kind in ("SCAN_UNLOAD", "SCAN_SHIFT") else idx,
                kind=mm.kind,
                signal=mm.signal,
                bit_index=mm.bit_index,
                expected=mm.expected,
                actual=mm.actual,
                time_ps=mm.time_ps,
                chain_name=cname,
                cell_idx=parsed_idx,
                hier_instance=hier,
            )
        )
    # Synthesize TIMING failures if timing violations failed the run with 0 PO/scan mismatches
    if not entries and sim_result.timing_violations:
        for idx, tv in enumerate(sim_result.timing_violations):
            entries.append(
                FailureEntry(
                    pattern_id=0,
                    cycle=idx,
                    kind="TIMING",
                    signal=f"{tv.hier_instance or tv.node_name}.{tv.data_pin}",
                    bit_index=0,
                    expected="0/1",
                    actual="X",
                    time_ps=tv.time_ps,
                    hier_instance=tv.hier_instance or tv.node_name,
                )
            )
    return tuple(entries)


def write_failures_file(
    failures: Sequence[FailureEntry],
    path: str | Path,
    *,
    top_module: str = "design",
) -> Path:
    """Write failure log in Tessent failure table format (compatible with ``read_failures``)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Tessent Failure Log — design={top_module}",
        "# columns: pattern_id  cycle  kind  signal  bit_index  expected  actual  time_ps  chain_name  cell_idx  hier_instance",
    ]
    for f in failures:
        cname = f.chain_name or "-"
        cidx = str(f.cell_idx) if f.cell_idx is not None else "-"
        hier = f.hier_instance or "-"
        lines.append(
            f"{f.pattern_id}  {f.cycle}  {f.kind}  {f.signal}  {f.bit_index}  "
            f"{f.expected}  {f.actual}  {f.time_ps}  {cname}  {cidx}  {hier}"
        )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def read_failures_file(path: str | Path) -> tuple[FailureEntry, ...]:
    """Read a failure log exported by ``write_failures_file`` (or JSON failure array)."""
    p = Path(path)
    if not p.is_file():
        raise SimulationError(f"Failure log file not found: '{p}'.", code="SIM-404")
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return ()
    if text.startswith("{") or text.startswith("["):
        try:
            raw = json.loads(text)
            rows = raw.get("failures", []) if isinstance(raw, dict) else raw
            return tuple(FailureEntry.from_dict(r) for r in rows)
        except (ValueError, TypeError, KeyError) as exc:
            raise SimulationError(f"Malformed JSON failure file '{p}': {exc}", code="SIM-040") from exc

    parsed: list[FailureEntry] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        s = raw_line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        toks = s.split()
        if len(toks) < 8:
            raise SimulationError(
                f"Malformed failure row in '{p}' line {line_no}: '{s}' (expected >= 8 columns).",
                code="SIM-040",
            )
        try:
            pat_id = int(toks[0])
            cyc = int(toks[1])
            kind = toks[2]
            sig = toks[3]
            bit_idx = int(toks[4])
            exp = toks[5]
            act = toks[6]
            t_ps = int(toks[7])
        except ValueError as exc:
            raise SimulationError(f"Invalid numeric column in '{p}' line {line_no}: {exc}", code="SIM-040") from exc
        cname = toks[8] if len(toks) >= 9 and toks[8] != "-" else None
        cidx = int(toks[9]) if len(toks) >= 10 and toks[9] != "-" else None
        hier = toks[10] if len(toks) >= 11 and toks[10] != "-" else None
        parsed.append(
            FailureEntry(
                pattern_id=pat_id,
                cycle=cyc,
                kind=kind,
                signal=sig,
                bit_index=bit_idx,
                expected=exp,
                actual=act,
                time_ps=t_ps,
                chain_name=cname,
                cell_idx=cidx,
                hier_instance=hier,
            )
        )
    return tuple(parsed)


@dataclass(slots=True)
class _ConeTraceResult:
    target_instance: str
    cone_gate_ids: tuple[int, ...]
    cone_instances: tuple[str, ...]
    seq_gates: tuple[FlatGate, ...]
    pi_gates: tuple[FlatGate, ...]
    tiex_gates: tuple[FlatGate, ...]
    clock_inversions: tuple[tuple[FlatGate, FlatGate, str], ...]  # (seq_gate, inv_gate, root_clk_name)
    clock_domains: tuple[str, ...]
    unmapped_cells: tuple[FlatGate, ...]


def _resolve_seed_gates(
    flat_model: FlatModel,
    failure: FailureEntry,
    chain_cells: Mapping[str, Sequence[ChainCellEntry]] | None,
    scan_modes: Mapping[str, ScanMode] | None = None,
) -> list[FlatGate]:
    seeds: list[FlatGate] = []
    seen_ids: set[int] = set()

    def _add_gid(gid: int | None) -> None:
        if gid is not None and 0 <= gid < len(flat_model.gates) and gid not in seen_ids:
            seeds.append(flat_model.gates[gid])
            seen_ids.add(gid)

    if failure.hier_instance:
        _add_gid(flat_model.hier_to_gate_id.get(failure.hier_instance))
        for g in flat_model.gates:
            if g.hier_instance == failure.hier_instance:
                _add_gid(g.gate_id)

    if failure.chain_name and chain_cells and failure.chain_name in chain_cells:
        c_list = chain_cells[failure.chain_name]
        if failure.cell_idx is not None and 0 <= failure.cell_idx < len(c_list):
            ent = c_list[failure.cell_idx]
            _add_gid(ent.gate_id)
            if ent.hier_instance:
                _add_gid(flat_model.hier_to_gate_id.get(ent.hier_instance))
                for g in flat_model.gates:
                    if g.hier_instance == ent.hier_instance:
                        _add_gid(g.gate_id)

    if failure.chain_name and scan_modes and failure.cell_idx is not None:
        for sm in scan_modes.values():
            for ch in sm.chains:
                if ch.name == failure.chain_name and 0 <= failure.cell_idx < len(ch.element_gate_ids):
                    _add_gid(ch.element_gate_ids[failure.cell_idx])

    base_sig = failure.signal.split(":", 1)[-1].split("[", 1)[0].strip()
    for po_id in flat_model.po_ids:
        pg = flat_model.gates[po_id]
        if pg.name == base_sig or pg.name == failure.signal or (pg.hier_instance and pg.hier_instance == base_sig):
            _add_gid(pg.gate_id)

    if not seeds and base_sig in flat_model.hier_to_gate_id:
        _add_gid(flat_model.hier_to_gate_id[base_sig])

    return seeds


def _trace_clock_branch(
    flat_model: FlatModel,
    clk_driver_id: int,
) -> tuple[str, int, FlatGate | None]:
    """Walk upstream on a sequential gate's clock pin to resolve clock PI name and INV parity."""
    cur_id = clk_driver_id
    visited: set[int] = set()
    inv_count = 0
    last_inv: FlatGate | None = None
    while 0 <= cur_id < len(flat_model.gates) and cur_id not in visited:
        visited.add(cur_id)
        g = flat_model.gates[cur_id]
        if g.gate_type == GateType.INV:
            inv_count += 1
            last_inv = g
        if g.gate_type == GateType.PI or not g.fanins:
            return g.name, inv_count % 2, last_inv
        if g.gate_type in (GateType.INV, GateType.BUF):
            cur_id = g.fanins[0]
        else:
            # Gated/muxed clock: check first non-constant input
            cur_id = g.fanins[0]
    return flat_model.gates[clk_driver_id].name, inv_count % 2, last_inv


def trace_fanin_cone(
    flat_model: FlatModel,
    failure: FailureEntry,
    *,
    max_depth: int = 8,
    chain_cells: Mapping[str, Sequence[ChainCellEntry]] | None = None,
    scan_modes: Mapping[str, ScanMode] | None = None,
    cell_registry: CellLibraryRegistry | None = None,
) -> _ConeTraceResult:
    """Perform bounded backward BFS cone extraction from a failing PO / scan cell."""
    seeds = _resolve_seed_gates(flat_model, failure, chain_cells, scan_modes=scan_modes)
    if not seeds:
        return _ConeTraceResult(
            target_instance=failure.hier_instance or failure.signal,
            cone_gate_ids=(),
            cone_instances=(),
            seq_gates=(),
            pi_gates=(),
            tiex_gates=(),
            clock_inversions=(),
            clock_domains=(),
            unmapped_cells=(),
        )

    target_inst = failure.hier_instance or seeds[0].hier_instance or seeds[0].name
    q: deque[tuple[int, int]] = deque((g.gate_id, 0) for g in seeds)
    visited: set[int] = {g.gate_id for g in seeds}
    cone_ids: list[int] = []
    cone_insts: list[str] = []
    seen_insts: set[str] = set()
    seq_gates: list[FlatGate] = []
    pi_gates: list[FlatGate] = []
    tiex_gates: list[FlatGate] = []
    clk_invs: list[tuple[FlatGate, FlatGate, str]] = []
    clk_domains: list[str] = []
    seen_clks: set[str] = set()
    unmapped: list[FlatGate] = []

    while q:
        gid, depth = q.popleft()
        g = flat_model.gates[gid]
        cone_ids.append(gid)
        label = g.hier_instance or g.name
        if label and label not in seen_insts:
            cone_insts.append(label)
            seen_insts.add(label)

        if g.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM):
            seq_gates.append(g)
            if len(g.fanins) >= 2:
                clk_name, inv_parity, inv_gate = _trace_clock_branch(flat_model, g.fanins[1])
                if clk_name and clk_name not in seen_clks:
                    clk_domains.append(clk_name)
                    seen_clks.add(clk_name)
                if inv_parity == 1 and inv_gate is not None:
                    clk_invs.append((g, inv_gate, clk_name))
        elif g.gate_type == GateType.PI:
            pi_gates.append(g)
        elif g.gate_type == GateType.TIEX:
            tiex_gates.append(g)

        if cell_registry is not None and g.cell_name:
            if cell_registry.get_cell(g.cell_name) is None:
                unmapped.append(g)

        if depth >= max_depth:
            continue
        for fi in g.fanins:
            if fi not in visited and 0 <= fi < len(flat_model.gates):
                visited.add(fi)
                q.append((fi, depth + 1))

    return _ConeTraceResult(
        target_instance=target_inst,
        cone_gate_ids=tuple(cone_ids),
        cone_instances=tuple(cone_insts),
        seq_gates=tuple(seq_gates),
        pi_gates=tuple(pi_gates),
        tiex_gates=tuple(tiex_gates),
        clock_inversions=tuple(clk_invs),
        clock_domains=tuple(clk_domains),
        unmapped_cells=tuple(unmapped),
    )


class MismatchAnalyzer:
    """Automated root-cause analyzer correlating FlatModel cones, SDF, VCD, monitors, and DRCs."""

    def __init__(self, options: DiagnosisOptions | None = None) -> None:
        self.options = options or DiagnosisOptions()

    def analyze(
        self,
        *,
        sim_result: SimulationResult | None = None,
        failures: Sequence[FailureEntry] | None = None,
        flat_model: FlatModel | None = None,
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        vcd_path: str | Path | None = None,
        drc_violations: Sequence[DrcViolation] = (),
        clock_off_states: Mapping[str, str] | None = None,
        tied_pi_values: Mapping[str, str] | None = None,
        chain_cells: Mapping[str, Sequence[ChainCellEntry]] | None = None,
    ) -> DiagnosisReport:
        """Analyze failures/mismatches back to ranked root-cause suspects."""
        _ = design  # Reserved for hierarchy enrichment alongside FlatModel
        top_mod = sim_result.top_module if sim_result else (flat_model.design_name if flat_model else "design")
        mode_str = sim_result.mode if sim_result else "diagnosis"
        timing_v: tuple[TimingViolationRecord, ...] = sim_result.timing_violations if sim_result else ()
        mon_rep = sim_result.monitor_report if sim_result else None
        clk_v: tuple[ClockViolationRecord, ...] = mon_rep.clock_violations if mon_rep else ()
        shift_mm: tuple[ShiftCellMismatch, ...] = mon_rep.shift_mismatches if mon_rep else ()

        eff_failures: tuple[FailureEntry, ...] = (
            tuple(failures)
            if failures is not None
            else (
                failures_from_simulation_result(sim_result, chain_cells=chain_cells)
                if sim_result is not None
                else ()
            )
        )

        # Open VCD indexed reader when available for time-accurate signal state lookup
        vcd_reader: VcdIndexedReader | None = None
        eff_vcd = Path(vcd_path) if vcd_path is not None else (sim_result.vcd_path if sim_result else None)
        if self.options.include_vcd_trace and eff_vcd is not None and Path(eff_vcd).is_file():
            vcd_reader = VcdIndexedReader(eff_vcd)

        tied_map = dict(tied_pi_values or {})
        clk_off_map = {k: normalize_logic4(v) for k, v in (clock_off_states or {}).items()}
        scan_clock_offs: dict[str, str] = {}
        if scan_modes:
            for sm in scan_modes.values():
                for cspec in getattr(sm, "clocks", ()):
                    cname = getattr(cspec, "name", None)
                    off = getattr(cspec, "off_state", None)
                    if cname and off is not None:
                        scan_clock_offs[str(cname)] = normalize_logic4(off)

        mismatch_sources: list[MismatchSourceRecord] = []
        raw_suspects: list[SuspectRootCause] = []

        for f in eff_failures:
            cone = (
                trace_fanin_cone(
                    flat_model,
                    f,
                    max_depth=self.options.max_cone_depth,
                    chain_cells=chain_cells,
                    scan_modes=scan_modes,
                    cell_registry=cell_registry,
                )
                if flat_model is not None
                else _ConeTraceResult(
                    target_instance=f.hier_instance or f.signal,
                    cone_gate_ids=(),
                    cone_instances=(f.hier_instance or f.signal,),
                    seq_gates=(),
                    pi_gates=(),
                    tiex_gates=(),
                    clock_inversions=(),
                    clock_domains=(),
                    unmapped_cells=(),
                )
            )
            cone_inst_set = set(cone.cone_instances)

            vcd_snap: dict[str, str] = {}
            if vcd_reader is not None:
                probe_names = list(cone.clock_domains) + [g.name for g in cone.pi_gates[:4]]
                base_sig = f.signal.split(":", 1)[-1].split("[", 1)[0].strip()
                probe_names.append(base_sig)
                probe_names.append("tb_strobes.tb_mismatch")
                for pn in probe_names:
                    matches = vcd_reader.resolve_signal_keys((pn, f"dut.{pn}"))
                    for mk in matches[:1]:
                        try:
                            vcd_snap[mk] = vcd_reader.get_signal_value_at(mk, f.time_ps)
                        except SimulationError:
                            pass

            local_suspects: list[SuspectRootCause] = []

            # 1. SDF $setup / $hold Timing Violations (hold / skew / missing lockup)
            for tv in timing_v:
                tv_loc = tv.hier_instance or tv.node_name
                in_cone = tv_loc in cone_inst_set or tv_loc == cone.target_instance or f.kind == "TIMING"
                if in_cone or tv.time_ps <= f.time_ps:
                    score = 0.96 if in_cone else 0.88
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=score,
                            category=RootCauseCategory.TIMING_VIOLATION,
                            confidence=_confidence_from_score(score),
                            hier_instance=tv_loc,
                            gate_id=flat_model.hier_to_gate_id.get(tv_loc) if flat_model else None,
                            cell_name=None,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=f.cycle,
                            time_ps=tv.time_ps,
                            evidence=(
                                f"SDF ${tv.kind.lower()} violation on '{tv_loc}' ({tv.data_pin} vs {tv.clock_pin}): "
                                f"observed={tv.observed_ps}ps < limit={tv.limit_ps}ps."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation=(
                                "Insert negative-edge lockup latch across skewed/cross-domain boundary or balance clock tree delay."
                                if tv.kind == "HOLD"
                                else "Reduce combinational path delay or relax capture frequency."
                            ),
                        )
                    )

            # 2. Inverted Clock Polarity in backward fan-in cone
            for seq_g, inv_g, root_clk in cone.clock_inversions:
                seq_loc = seq_g.hier_instance or seq_g.name
                inv_loc = inv_g.hier_instance or inv_g.name
                local_suspects.append(
                    SuspectRootCause(
                        rank=0,
                        score=0.94,
                        category=RootCauseCategory.INVERTED_CLOCK_POLARITY,
                        confidence="HIGH",
                        hier_instance=seq_loc,
                        gate_id=seq_g.gate_id,
                        cell_name=seq_g.cell_name,
                        signal=f.signal,
                        pattern_id=f.pattern_id,
                        cycle=f.cycle,
                        time_ps=f.time_ps,
                        evidence=(
                            f"Sequential element '{seq_loc}' receives odd-inverted clock '{root_clk}' "
                            f"via inverter '{inv_loc}'."
                        ),
                        cone_instances=cone.cone_instances[:6],
                        remediation=f"Remove unintended clock inverter '{inv_loc}' or update clock_polarity/off_state for '{root_clk}'.",
                    )
                )

            # Check negative clock_polarity on non-lockup sequential gates vs positive clock_off expectations
            for seq_g in cone.seq_gates:
                if seq_g.clock_polarity < 0 and seq_g.gate_type == GateType.DFF:
                    seq_loc = seq_g.hier_instance or seq_g.name
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=0.91,
                            category=RootCauseCategory.INVERTED_CLOCK_POLARITY,
                            confidence="HIGH",
                            hier_instance=seq_loc,
                            gate_id=seq_g.gate_id,
                            cell_name=seq_g.cell_name,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=f.cycle,
                            time_ps=f.time_ps,
                            evidence=(
                                f"Sequential gate '{seq_loc}' has negative-edge clock_polarity={seq_g.clock_polarity} "
                                f"opposite to active scan/capture edge."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation="Align flop clock edge polarity or configure negative-edge off-state in scan procedure.",
                        )
                    )

            # Check clock off-state conflict between configured scan clocks and runtime clock_off_states
            for clk_name in cone.clock_domains:
                exp_off = scan_clock_offs.get(clk_name)
                obs_off = clk_off_map.get(clk_name)
                if exp_off and obs_off and exp_off != obs_off:
                    target_seq = cone.seq_gates[0].hier_instance or cone.seq_gates[0].name if cone.seq_gates else cone.target_instance
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=0.90,
                            category=RootCauseCategory.INVERTED_CLOCK_POLARITY,
                            confidence="HIGH",
                            hier_instance=target_seq,
                            gate_id=cone.seq_gates[0].gate_id if cone.seq_gates else None,
                            cell_name=cone.seq_gates[0].cell_name if cone.seq_gates else None,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=f.cycle,
                            time_ps=f.time_ps,
                            evidence=(
                                f"Clock '{clk_name}' runtime off-state '{obs_off}' is inverted relative to "
                                f"scan specification off-state '{exp_off}'."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation=f"Restore clock '{clk_name}' off-state to '{exp_off}'.",
                        )
                    )

            # 3. Clock Monitor Period / OCC / Clock Skew Violations
            for cv in clk_v:
                clk_match = cv.clock_name in cone.clock_domains or not cone.clock_domains
                if clk_match:
                    score = 0.89 if cv.clock_name in cone.clock_domains else 0.78
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=score,
                            category=RootCauseCategory.CLOCK_SKEW_OR_PERIOD,
                            confidence=_confidence_from_score(score),
                            hier_instance=cone.target_instance,
                            gate_id=cone.seq_gates[0].gate_id if cone.seq_gates else None,
                            cell_name=cone.seq_gates[0].cell_name if cone.seq_gates else None,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=cv.cycle_idx,
                            time_ps=cv.time_ps,
                            evidence=(
                                f"Clock '{cv.clock_name}' {cv.kind} anomaly (observed={cv.observed_ps}ps vs "
                                f"expected={cv.expected_ps}ps +/-{cv.tolerance_ps:.1f}ps)."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation="Verify procfile timeplate clock period/pulse timing and OCC gating.",
                        )
                    )

            # 4. ParallelShiftMonitor internal scan-chain shift localization
            for sm in shift_mm:
                if abs(sm.pattern_id - f.pattern_id) <= self.options.cycle_tolerance:
                    in_cone = sm.hier_instance in cone_inst_set or sm.chain_name == f.chain_name
                    score = 0.93 if in_cone else 0.82
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=score,
                            category=RootCauseCategory.SHIFT_PATH_CORRUPTION,
                            confidence=_confidence_from_score(score),
                            hier_instance=sm.hier_instance,
                            gate_id=flat_model.hier_to_gate_id.get(sm.hier_instance) if flat_model else None,
                            cell_name=None,
                            signal=f.signal,
                            pattern_id=sm.pattern_id,
                            cycle=sm.shift_cycle,
                            time_ps=sm.time_ps,
                            evidence=(
                                f"Serial shift corrupted at '{sm.hier_instance}' ({sm.chain_name}[{sm.cell_idx}], "
                                f"phase={sm.phase}, shift_cycle={sm.shift_cycle}): exp={sm.expected_bit}, got={sm.actual_bit}."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation="Inspect SI->Q shift connection, scan_enable muxing, and lockup cells along chain.",
                        )
                    )

            # 5. Constraint / PI-tie / DRC rule violations intersecting the cone
            for dv in drc_violations:
                dv_inst = dv.hier_instance or ""
                if (dv_inst and dv_inst in cone_inst_set) or (
                    dv.clock_name and dv.clock_name in cone.clock_domains
                ) or any(gid in dv.cone_gate_ids for gid in cone.cone_gate_ids):
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=0.87,
                            category=RootCauseCategory.CONSTRAINT_OR_PI_TIE_CONFLICT,
                            confidence="HIGH",
                            hier_instance=dv_inst or cone.target_instance,
                            gate_id=dv.gate_id,
                            cell_name=None,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=f.cycle,
                            time_ps=f.time_ps,
                            evidence=f"Active DRC [{dv.rule_id}] touches failing cone: {dv.message}",
                            cone_instances=cone.cone_instances[:6],
                            remediation=f"Resolve DRC [{dv.rule_id}] before pattern simulation.",
                        )
                    )

            for pi_g in cone.pi_gates:
                if pi_g.name in tied_map:
                    tval = tied_map[pi_g.name]
                    score = 0.86
                    local_suspects.append(
                        SuspectRootCause(
                            rank=0,
                            score=score,
                            category=RootCauseCategory.CONSTRAINT_OR_PI_TIE_CONFLICT,
                            confidence="HIGH",
                            hier_instance=cone.target_instance,
                            gate_id=pi_g.gate_id,
                            cell_name=None,
                            signal=f.signal,
                            pattern_id=f.pattern_id,
                            cycle=f.cycle,
                            time_ps=f.time_ps,
                            evidence=(
                                f"PI '{pi_g.name}' in failing fan-in cone has active input tie constraint (tied='{tval}'); "
                                f"mismatched constraint or pattern override causes exp={f.expected} vs got={f.actual}."
                            ),
                            cone_instances=cone.cone_instances[:6],
                            remediation=f"Verify add_input_constraints on PI '{pi_g.name}' matches ATPG pattern generation.",
                        )
                    )

            # 6. Shadow / X-capture propagation
            if normalize_logic4(f.actual) in ("X", "Z") and not any(
                s.category == RootCauseCategory.TIMING_VIOLATION for s in local_suspects
            ):
                x_gate = cone.tiex_gates[0] if cone.tiex_gates else (cone.seq_gates[0] if cone.seq_gates else None)
                x_inst = (x_gate.hier_instance or x_gate.name) if x_gate else cone.target_instance
                local_suspects.append(
                    SuspectRootCause(
                        rank=0,
                        score=0.84,
                        category=RootCauseCategory.SHADOW_OR_X_CAPTURE,
                        confidence="MEDIUM",
                        hier_instance=x_inst,
                        gate_id=x_gate.gate_id if x_gate else None,
                        cell_name=x_gate.cell_name if x_gate else None,
                        signal=f.signal,
                        pattern_id=f.pattern_id,
                        cycle=f.cycle,
                        time_ps=f.time_ps,
                        evidence=(
                            f"Unknown/Hi-Z value actual='{f.actual}' (expected='{f.expected}') propagated "
                            f"from uninitialized/shadow element '{x_inst}'."
                        ),
                        cone_instances=cone.cone_instances[:6],
                        remediation="Initialize shadow/non-scan flop in test_setup, add X-bounding, or mask strobe to 'X'.",
                    )
                )

            # 7. Missing / Unmapped Library Cell in Cone
            for ug in cone.unmapped_cells:
                uloc = ug.hier_instance or ug.name
                local_suspects.append(
                    SuspectRootCause(
                        rank=0,
                        score=0.83,
                        category=RootCauseCategory.LIBRARY_OR_PIN_MISMATCH,
                        confidence="MEDIUM",
                        hier_instance=uloc,
                        gate_id=ug.gate_id,
                        cell_name=ug.cell_name,
                        signal=f.signal,
                        pattern_id=f.pattern_id,
                        cycle=f.cycle,
                        time_ps=f.time_ps,
                        evidence=f"Cell '{ug.cell_name}' on '{uloc}' lacks a verified simulation model in CellLibraryRegistry.",
                        cone_instances=cone.cone_instances[:6],
                        remediation=f"Load Liberty/tcelllib/Verilog simulation model for '{ug.cell_name}'.",
                    )
                )

            # 8. Deterministic Fan-in Cone Fallback when no structural/timing fault flag fired
            if not local_suspects:
                anchor = cone.seq_gates[0] if cone.seq_gates else (
                    flat_model.gates[cone.cone_gate_ids[0]] if (flat_model and cone.cone_gate_ids) else None
                )
                a_loc = (anchor.hier_instance or anchor.name) if anchor else cone.target_instance
                local_suspects.append(
                    SuspectRootCause(
                        rank=0,
                        score=0.65,
                        category=RootCauseCategory.COMBINATIONAL_OR_LOGIC_MISMATCH,
                        confidence="MEDIUM",
                        hier_instance=a_loc,
                        gate_id=anchor.gate_id if anchor else None,
                        cell_name=anchor.cell_name if anchor else None,
                        signal=f.signal,
                        pattern_id=f.pattern_id,
                        cycle=f.cycle,
                        time_ps=f.time_ps,
                        evidence=(
                            f"Logic cone mismatch on '{f.signal}' (pat={f.pattern_id}, exp={f.expected}, "
                            f"got={f.actual}); localized to fan-in cone root '{a_loc}'."
                        ),
                        cone_instances=cone.cone_instances[:6],
                        remediation="Inspect cone instances and VCD transition history at failure timestamp.",
                    )
                )

            local_suspects.sort(key=lambda s: (-s.score, s.pattern_id, s.time_ps, s.hier_instance))
            raw_suspects.extend(local_suspects)
            mismatch_sources.append(
                MismatchSourceRecord(
                    failure=f,
                    target_instance=cone.target_instance,
                    cone_gate_ids=cone.cone_gate_ids,
                    cone_instances=cone.cone_instances,
                    clock_domains=cone.clock_domains,
                    vcd_snapshot=vcd_snap,
                    suspects=tuple(local_suspects),
                )
            )

        # Deduplicate & globally rank suspects across all failures
        dedup: dict[tuple[str, str, int], SuspectRootCause] = {}
        for cand in raw_suspects:
            key = (cand.category, cand.hier_instance, cand.pattern_id)
            if key not in dedup or cand.score > dedup[key].score:
                dedup[key] = cand
        ordered = sorted(
            dedup.values(),
            key=lambda s: (-s.score, s.pattern_id, s.time_ps, s.hier_instance),
        )[: max(1, self.options.max_suspects)]
        ranked = tuple(
            SuspectRootCause(
                rank=i + 1,
                score=s.score,
                category=s.category,
                confidence=s.confidence,
                hier_instance=s.hier_instance,
                gate_id=s.gate_id,
                cell_name=s.cell_name,
                signal=s.signal,
                pattern_id=s.pattern_id,
                cycle=s.cycle,
                time_ps=s.time_ps,
                evidence=s.evidence,
                cone_instances=s.cone_instances,
                remediation=s.remediation,
            )
            for i, s in enumerate(ordered)
        )

        overall_ok = (sim_result.passed if sim_result is not None else not eff_failures) and not eff_failures
        return DiagnosisReport(
            top_module=top_mod,
            mode=mode_str,
            passed=overall_ok,
            mismatch_count=len(eff_failures),
            timing_violation_count=len(timing_v),
            failure_entries=eff_failures,
            mismatch_sources=tuple(mismatch_sources),
            suspects=ranked,
            options=self.options,
        )


def format_mismatch_sources(report: DiagnosisReport) -> str:
    """Format ``report_mismatch_sources`` human-readable cone & suspect table."""
    if not report.mismatch_sources:
        return f"// report_mismatch_sources ({report.top_module}): 0 failing patterns/cycles."
    lines = [f"// Mismatch Sources ({report.top_module}, count={len(report.mismatch_sources)}):"]
    for idx, src in enumerate(report.mismatch_sources, start=1):
        f = src.failure
        cone_txt = ", ".join(src.cone_instances[:6]) or "none"
        clk_txt = ", ".join(src.clock_domains) or "none"
        lines.append(
            f"  [{idx}] pat={f.pattern_id} cyc={f.cycle} kind={f.kind} sig={f.signal} "
            f"exp={f.expected} got={f.actual} t={f.time_ps}ps target={src.target_instance} "
            f"clks=[{clk_txt}] cone=[{cone_txt}]"
        )
        if src.suspects:
            lines.append(f"       top_suspect={src.suspects[0].category}@{src.suspects[0].hier_instance}")
    return "\n".join(lines)


def format_diagnosis_report(report: DiagnosisReport) -> str:
    """Format full human-readable ``display_diagnosis_report`` output."""
    lines = [report.format_summary()]
    if report.suspects:
        lines.append("// Ranked Root-Cause Suspects:")
        for s in report.suspects:
            lines.append(s.format_line())
            if s.remediation:
                lines.append(f"     remediation: {s.remediation}")
    return "\n".join(lines)


def write_diagnosis_report(
    report: DiagnosisReport,
    path: str | Path,
    *,
    fmt: str = "text",
) -> Path:
    """Persist a ``DiagnosisReport`` in text or JSON format."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt.lower() == "json":
        out.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    else:
        out.write_text(format_diagnosis_report(report) + "\n", encoding="utf-8")
    return out


__all__ = [
    "DiagnosisOptions",
    "DiagnosisReport",
    "FailureEntry",
    "MismatchAnalyzer",
    "MismatchSourceRecord",
    "RootCauseCategory",
    "SuspectRootCause",
    "failures_from_simulation_result",
    "format_diagnosis_report",
    "format_mismatch_sources",
    "read_failures_file",
    "trace_fanin_cone",
    "write_diagnosis_report",
    "write_failures_file",
]
