"""Native Verilog Testbench Runner for Parallel & Serial `.v`/`.vec`/`.cfg` bundles (Phase 66, M084).

Executes self-checking testbenches emitted by ``write_patterns -verilog`` cleanly
on top of the Phase 65 ``EventSimulationKernel`` with zero external simulators:
- Parses ``.v.cfg``, ``.v.<N>.vec``, ``.v.po.name``, and ``.v.chain.name`` artifacts.
- Supports standard Verilog simulation plusargs: ``+STARTPAT``, ``+ENDPAT``,
  ``+CHAINTEST``, ``+SKIP_SETUP``, ``+END_AFTER_SETUP``, and ``+CONFIG``.
- Executes both **Parallel** (backdoor chain preload + capture + unload check)
  and **Serial** (cycle-by-cycle ``scan_in`` shift, capture, PO strobe, and
  ``scan_out`` unload verification) modes.
- Emits Tessent ``compilation_log``, per-pattern pass/fail logs, canonical
  ``"no error between simulated and expected patterns"`` pass summary, and
  machine-readable status dictionaries.

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
``agent_mama.sim.event_kernel`` (never imports ``atpg``, ``dft``, or ``shell``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import DesignIR, FlatModel, GateType
from agent_mama.errors import SimulationError
from agent_mama.sim.event_kernel import (
    EventSimulationKernel,
    SimNode,
    TimingViolationRecord,
    match_strobe,
    normalize_logic4,
)
from agent_mama.sim.monitors import (
    ClockPeriodMonitor,
    MonitorOptions,
    MonitorReport,
    ParallelShiftMonitor,
)
from agent_mama.sim.sdf_parser import (
    SdfAnnotationReport,
    SdfFile,
    apply_sdf,
    read_sdf_file,
)
from agent_mama.sim.vcd_writer import (
    VcdOptions,
    VcdStreamingRecorder,
    VcdWriteStats,
)


@dataclass(frozen=True, slots=True)
class SimulationPlusargs:
    """Parsed simulation runtime plusargs (``+STARTPAT``, ``+ENDPAT``, ...)."""

    startpat: int | None = None
    endpat: int | None = None
    chaintest_only: bool = False
    skip_setup: bool = False
    end_after_setup: bool = False
    config_override: Path | None = None
    sim_clock_monitor: bool | None = None
    sim_parallel_monitor: bool | None = None
    sim_shift_debug: bool | None = None
    sdf_file: Path | None = None
    sdf_corner: str | None = None
    enable_vcd: bool | None = None
    vcd_path: Path | None = None
    raw_plusargs: tuple[str, ...] = ()


def _parse_bool_plusarg(val: str | None) -> bool:
    if val is None or val == "":
        return True
    return val.strip().lower() in ("1", "true", "on", "yes")


def parse_plusargs(plusargs: str | Sequence[str] | SimulationPlusargs | None) -> SimulationPlusargs:
    """Parse plusarg tokens such as ``+STARTPAT=1 +ENDPAT=3 +CHAINTEST``."""
    if plusargs is None:
        return SimulationPlusargs()
    if isinstance(plusargs, SimulationPlusargs):
        return plusargs

    if isinstance(plusargs, str):
        tokens = [t.strip() for t in plusargs.replace(",", " ").split() if t.strip()]
    else:
        tokens = [str(t).strip() for t in plusargs if str(t).strip()]

    startpat: int | None = None
    endpat: int | None = None
    chaintest_only = False
    skip_setup = False
    end_after_setup = False
    config_override: Path | None = None
    sim_clock_monitor: bool | None = None
    sim_parallel_monitor: bool | None = None
    sim_shift_debug: bool | None = None
    sdf_file: Path | None = None
    sdf_corner: str | None = None
    enable_vcd: bool | None = None
    vcd_path: Path | None = None
    cleaned: list[str] = []

    for tok in tokens:
        cleaned.append(tok)
        body = tok[1:] if tok.startswith("+") else tok
        if "=" in body:
            key, val = body.split("=", 1)
            k = key.strip().upper()
            v = val.strip()
        else:
            k = body.strip().upper()
            v = None

        if k == "STARTPAT" and v is not None:
            startpat = int(v)
        elif k == "ENDPAT" and v is not None:
            endpat = int(v)
        elif k in ("CHAINTEST", "CHAINTEST_ONLY"):
            chaintest_only = _parse_bool_plusarg(v)
        elif k == "SKIP_SETUP":
            skip_setup = _parse_bool_plusarg(v)
        elif k == "END_AFTER_SETUP":
            end_after_setup = _parse_bool_plusarg(v)
        elif k == "CONFIG" and v is not None:
            config_override = Path(v)
        elif k == "SIM_CLOCK_MONITOR":
            sim_clock_monitor = _parse_bool_plusarg(v)
        elif k == "SIM_PARALLEL_MONITOR":
            sim_parallel_monitor = _parse_bool_plusarg(v)
        elif k == "SIM_SHIFT_DEBUG":
            sim_shift_debug = _parse_bool_plusarg(v)
        elif k == "SDF" and v is not None:
            sdf_file = Path(v)
        elif k == "SDF_CORNER" and v is not None:
            sdf_corner = v.strip().lower()
        elif k in ("DEFINE+VCD", "VCD"):
            enable_vcd = _parse_bool_plusarg(v)
        elif k == "VCD_PATH" and v is not None:
            vcd_path = Path(v)
            if enable_vcd is None:
                enable_vcd = True

    return SimulationPlusargs(
        startpat=startpat,
        endpat=endpat,
        chaintest_only=chaintest_only,
        skip_setup=skip_setup,
        end_after_setup=end_after_setup,
        config_override=config_override,
        sim_clock_monitor=sim_clock_monitor,
        sim_parallel_monitor=sim_parallel_monitor,
        sim_shift_debug=sim_shift_debug,
        sdf_file=sdf_file,
        sdf_corner=sdf_corner,
        enable_vcd=enable_vcd,
        vcd_path=vcd_path,
        raw_plusargs=tuple(cleaned),
    )


@dataclass(frozen=True, slots=True)
class ChainCellEntry:
    """Single scan-cell mapping row loaded from ``.v.chain.name``."""

    chain_name: str
    bit_idx: int
    hier_instance: str
    gate_id: int
    scan_in: str
    scan_out: str
    scan_enable: str | None


@dataclass(frozen=True, slots=True)
class VecPatternEntry:
    """Single testbench pattern parsed from a ``.v.<N>.vec`` vector chunk."""

    pattern_id: int
    pattern_type: str
    pattern_set: str
    cycles: int
    capture_clocks: tuple[str, ...]
    pi_values: str
    po_expected: str
    scan_loads: dict[str, str] = field(default_factory=dict)
    scan_unloads: dict[str, str] = field(default_factory=dict)
    frames: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class TestbenchConfig:
    """Configuration manifest parsed from ``<tb>.v.cfg`` (or ``+CONFIG``)."""

    cfg_path: Path
    top_module: str
    verilog_tb: str
    mode: str  # "parallel" | "serial"
    total_patterns: int
    chain_patterns: int
    scan_patterns: int
    clock_periods: dict[str, float]
    vec_files: tuple[str, ...]
    po_name_file: str
    chain_name_file: str
    timescale: str = "1ns/1ps"
    sim_clock_monitor: bool = False
    sim_parallel_monitor: bool = False
    sim_shift_debug: bool = False
    raw_fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LoadedTestbenchBundle:
    """Complete parsed testbench manifest, pin/chain tables, and vector list."""

    config: TestbenchConfig
    pi_order: tuple[str, ...]
    po_order: tuple[str, ...]
    chain_order: tuple[str, ...]
    po_widths: dict[str, int]
    chain_cells: dict[str, tuple[ChainCellEntry, ...]]
    vectors: tuple[VecPatternEntry, ...]


def _parse_cfg_file(cfg_path: Path) -> TestbenchConfig:
    if not cfg_path.is_file():
        raise SimulationError(f"Testbench config file not found: '{cfg_path}'.", code="SIM-404")
    raw: dict[str, str] = {}
    for line in cfg_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        raw[k.strip().upper()] = v.strip()

    clocks: dict[str, float] = {}
    clk_raw = raw.get("CLOCK_PERIODS", "none")
    if clk_raw and clk_raw.lower() != "none":
        for part in clk_raw.split(","):
            if ":" in part:
                cn, pv = part.split(":", 1)
                clocks[cn.strip()] = float(pv.strip())

    vec_files = tuple(
        v.strip() for v in raw.get("VEC_FILES", "").split(",") if v.strip()
    )
    return TestbenchConfig(
        cfg_path=cfg_path,
        top_module=raw.get("TOP_MODULE", "design"),
        verilog_tb=raw.get("VERILOG_TB", ""),
        mode=raw.get("MODE", "parallel").lower(),
        total_patterns=int(raw.get("TOTAL_PATTERNS", "0")),
        chain_patterns=int(raw.get("CHAIN_PATTERNS", "0")),
        scan_patterns=int(raw.get("SCAN_PATTERNS", "0")),
        clock_periods=clocks,
        vec_files=vec_files,
        po_name_file=raw.get("PO_NAME_FILE", ""),
        chain_name_file=raw.get("CHAIN_NAME_FILE", ""),
        timescale=raw.get("TIMESCALE", "1ns/1ps"),
        sim_clock_monitor=raw.get("SIM_CLOCK_MONITOR", "OFF").upper() == "ON",
        sim_parallel_monitor=raw.get("SIM_PARALLEL_MONITOR", "OFF").upper() == "ON",
        sim_shift_debug=raw.get("SIM_SHIFT_DEBUG", "OFF").upper() == "ON",
        raw_fields=raw,
    )


def _parse_po_name_file(path: Path) -> tuple[list[str], dict[str, int]]:
    if not path.is_file():
        return [], {}
    po_order: list[str] = []
    widths: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        if len(toks) >= 2:
            pname = toks[1]
            po_order.append(pname)
            widths[pname] = int(toks[2]) if len(toks) >= 3 else 1
    return po_order, widths


def _parse_chain_name_file(path: Path) -> dict[str, tuple[ChainCellEntry, ...]]:
    if not path.is_file():
        return {}
    by_chain: dict[str, list[ChainCellEntry]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        if len(toks) >= 7:
            cname = toks[0]
            se = None if toks[6] == "-" else toks[6]
            entry = ChainCellEntry(
                chain_name=cname,
                bit_idx=int(toks[1]),
                hier_instance=toks[2],
                gate_id=int(toks[3]),
                scan_in=toks[4],
                scan_out=toks[5],
                scan_enable=se,
            )
            by_chain.setdefault(cname, []).append(entry)
    return {
        cname: tuple(sorted(entries, key=lambda e: e.bit_idx))
        for cname, entries in by_chain.items()
    }


def _parse_vec_file(
    vec_path: Path,
) -> tuple[list[str], list[str], list[str], list[VecPatternEntry]]:
    if not vec_path.is_file():
        raise SimulationError(f"Testbench vector chunk not found: '{vec_path}'.", code="SIM-404")

    pi_order: list[str] = []
    po_order: list[str] = []
    chain_order: list[str] = []
    vectors: list[VecPatternEntry] = []

    cur_meta: dict[str, str] | None = None
    cur_pi = ""
    cur_po = ""
    cur_loads: dict[str, str] = {}
    cur_unloads: dict[str, str] = {}
    cur_frames: list[tuple[str, str]] = []

    for raw_line in vec_path.read_text(encoding="utf-8").splitlines():
        s = raw_line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("PI_ORDER"):
            pi_order = s.split()[1:]
        elif s.startswith("PO_ORDER"):
            po_order = s.split()[1:]
        elif s.startswith("CHAIN_ORDER"):
            chain_order = s.split()[1:]
        elif s.startswith("BEGIN_VECTOR"):
            cur_meta = {}
            for tok in s.split()[1:]:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    cur_meta[k] = v
            cur_pi = ""
            cur_po = ""
            cur_loads = {}
            cur_unloads = {}
            cur_frames = []
        elif s.startswith("PI ") and cur_meta is not None:
            cur_pi = s[3:].strip()
        elif s == "PI" and cur_meta is not None:
            cur_pi = ""
        elif s.startswith("PO_EXP ") and cur_meta is not None:
            cur_po = s[7:].strip()
        elif s == "PO_EXP" and cur_meta is not None:
            cur_po = ""
        elif s.startswith("LOAD ") and cur_meta is not None:
            parts = s.split(None, 2)
            if len(parts) == 3:
                cur_loads[parts[1]] = parts[2].strip()
        elif s.startswith("UNLOAD ") and cur_meta is not None:
            parts = s.split(None, 2)
            if len(parts) == 3:
                cur_unloads[parts[1]] = parts[2].strip()
        elif s.startswith("FRAME ") and cur_meta is not None:
            f_pi = ""
            f_po = ""
            for tok in s.split()[2:]:
                if tok.startswith("PI="):
                    f_pi = tok[3:]
                elif tok.startswith("PO="):
                    f_po = tok[3:]
            cur_frames.append((f_pi, f_po))
        elif s == "END_VECTOR" and cur_meta is not None:
            clks_raw = cur_meta.get("clocks", "-")
            clks = (
                tuple(c.strip() for c in clks_raw.split(",") if c.strip())
                if clks_raw and clks_raw != "-"
                else ()
            )
            vectors.append(
                VecPatternEntry(
                    pattern_id=int(cur_meta.get("id", len(vectors))),
                    pattern_type=cur_meta.get("type", "basic_scan"),
                    pattern_set=cur_meta.get("set", "scan"),
                    cycles=int(cur_meta.get("cycles", "1")),
                    capture_clocks=clks,
                    pi_values=cur_pi,
                    po_expected=cur_po,
                    scan_loads=cur_loads,
                    scan_unloads=cur_unloads,
                    frames=tuple(cur_frames),
                )
            )
            cur_meta = None

    return pi_order, po_order, chain_order, vectors


def load_testbench_bundle(
    tb_path_or_cfg: str | Path,
    *,
    plusargs: str | Sequence[str] | SimulationPlusargs | None = None,
) -> LoadedTestbenchBundle:
    """Load ``.v.cfg``, ``.v.<N>.vec``, ``.v.po.name``, and ``.v.chain.name`` files."""
    pargs = parse_plusargs(plusargs)
    src = Path(tb_path_or_cfg)

    if pargs.config_override is not None:
        cfg_path = pargs.config_override
    elif src.suffix == ".cfg":
        cfg_path = src
    else:
        cfg_path = Path(f"{src}.cfg")
        if not cfg_path.is_file() and src.with_suffix(".v.cfg").is_file():
            cfg_path = src.with_suffix(".v.cfg")

    cfg = _parse_cfg_file(cfg_path)
    base_dir = cfg_path.parent

    po_name_path = base_dir / cfg.po_name_file if cfg.po_name_file else Path(f"{cfg_path.with_suffix('')}.po.name")
    chain_name_path = base_dir / cfg.chain_name_file if cfg.chain_name_file else Path(f"{cfg_path.with_suffix('')}.chain.name")

    po_from_name, po_widths = _parse_po_name_file(po_name_path)
    chain_cells = _parse_chain_name_file(chain_name_path)

    pi_order: list[str] = []
    po_order: list[str] = list(po_from_name)
    chain_order: list[str] = []
    all_vecs: list[VecPatternEntry] = []

    vec_names = cfg.vec_files or (f"{cfg.verilog_tb}.0.vec",)
    for vn in vec_names:
        v_pi, v_po, v_ch, v_list = _parse_vec_file(base_dir / vn)
        if not pi_order and v_pi:
            pi_order = v_pi
        if not po_order and v_po:
            po_order = v_po
        if not chain_order and v_ch:
            chain_order = v_ch
        all_vecs.extend(v_list)

    return LoadedTestbenchBundle(
        config=cfg,
        pi_order=tuple(pi_order),
        po_order=tuple(po_order),
        chain_order=tuple(chain_order),
        po_widths=po_widths,
        chain_cells=chain_cells,
        vectors=tuple(all_vecs),
    )


@dataclass(frozen=True, slots=True)
class SimulationOptions:
    """Runtime execution settings for ``TestbenchSimulator``."""

    default_gate_delay_ps: int = 10
    default_seq_delay_ps: int = 20
    default_clock_period_ns: float = 100.0
    max_mismatches: int = 100
    enable_vcd: bool = False
    vcd_path: Path | None = None
    plusargs: SimulationPlusargs = field(default_factory=SimulationPlusargs)
    monitors: MonitorOptions = field(default_factory=MonitorOptions)
    sdf_file: Path | None = None
    sdf_corner: str = "typ"
    enable_timing_checks: bool = True
    fail_on_timing_violation: bool = True
    vcd_options: VcdOptions = field(default_factory=VcdOptions)


@dataclass(frozen=True, slots=True)
class SimulationMismatchDetail:
    """Structured mismatch observation emitted when a PO or scan bit fails."""

    pattern_id: int
    kind: str  # "PO" | "SCAN_UNLOAD"
    signal: str
    bit_index: int
    expected: str
    actual: str
    time_ps: int


@dataclass(frozen=True, slots=True)
class PatternSimRecord:
    """Per-pattern execution status record."""

    pattern_id: int
    pattern_type: str
    passed: bool
    mismatch_count: int
    elapsed_ps: int


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Complete simulation report including compilation_log & status dictionary."""

    top_module: str
    mode: str
    passed: bool
    setup_only: bool
    patterns_simulated: int
    patterns_passed: int
    patterns_failed: int
    mismatches: tuple[SimulationMismatchDetail, ...]
    pattern_records: tuple[PatternSimRecord, ...]
    compilation_log: tuple[str, ...]
    pattern_logs: tuple[str, ...]
    elapsed_ps: int
    monitor_report: MonitorReport | None = None
    timing_violations: tuple[TimingViolationRecord, ...] = ()
    sdf_report: SdfAnnotationReport | None = None
    vcd_path: Path | None = None
    vcd_stats: VcdWriteStats | None = None

    def format_summary(self) -> str:
        status_txt = (
            "setup completed (+END_AFTER_SETUP=1)"
            if self.setup_only
            else (
                "no error between simulated and expected patterns"
                if self.passed
                else (
                    f"FAILED ({len(self.mismatches)} mismatch(es), "
                    f"{len(self.timing_violations)} timing violation(s) across {self.patterns_failed} pattern(s))"
                )
            )
        )
        return (
            f"// Note: run_testbench_simulations ({self.top_module}, mode={self.mode}, "
            f"patterns={self.patterns_simulated}): {status_txt} "
            f"[passed={self.patterns_passed}/{self.patterns_simulated}, elapsed={self.elapsed_ps}ps]."
        )

    def to_status_dictionary(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": "PASS" if self.passed else "FAIL",
            "passed": self.passed,
            "top_module": self.top_module,
            "mode": self.mode,
            "setup_only": self.setup_only,
            "patterns_simulated": self.patterns_simulated,
            "patterns_passed": self.patterns_passed,
            "patterns_failed": self.patterns_failed,
            "mismatch_count": len(self.mismatches),
            "timing_violation_count": len(self.timing_violations),
            "elapsed_ps": self.elapsed_ps,
            "compilation_log": list(self.compilation_log),
            "mismatches": [
                {
                    "pattern_id": m.pattern_id,
                    "kind": m.kind,
                    "signal": m.signal,
                    "bit_index": m.bit_index,
                    "expected": m.expected,
                    "actual": m.actual,
                    "time_ps": m.time_ps,
                }
                for m in self.mismatches
            ],
            "timing_violations": [
                {
                    "kind": tv.kind,
                    "hier_instance": tv.hier_instance,
                    "node_name": tv.node_name,
                    "data_pin": tv.data_pin,
                    "clock_pin": tv.clock_pin,
                    "observed_ps": tv.observed_ps,
                    "limit_ps": tv.limit_ps,
                    "time_ps": tv.time_ps,
                }
                for tv in self.timing_violations
            ],
        }
        if self.monitor_report is not None:
            out["monitors"] = self.monitor_report.to_dict()
        if self.vcd_path is not None:
            out["vcd_path"] = str(self.vcd_path)
        if self.vcd_stats is not None:
            out["vcd_stats"] = self.vcd_stats.to_dict()
        return out


def _find_scan_dff_nodes(
    kernel: EventSimulationKernel,
    entries: Sequence[ChainCellEntry],
) -> list[int | None]:
    by_hier: dict[str, list[SimNode]] = {}
    for nd in kernel.circuit.nodes:
        if nd.gate_type == GateType.DFF and nd.hier_instance:
            by_hier.setdefault(nd.hier_instance, []).append(nd)

    resolved: list[int | None] = []
    for ent in entries:
        cands = by_hier.get(ent.hier_instance, ())
        if cands:
            resolved.append(cands[0].node_id)
        else:
            resolved.append(None)
    return resolved


class TestbenchSimulator:
    """Executes Parallel & Serial Verilog testbench bundles on ``EventSimulationKernel``."""

    def __init__(self, options: SimulationOptions | None = None) -> None:
        self.options = options or SimulationOptions()

    def run_bundle(
        self,
        tb_path_or_cfg: str | Path,
        *,
        design: DesignIR | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        flat_model: FlatModel | None = None,
        kernel: EventSimulationKernel | None = None,
        plusargs: str | Sequence[str] | SimulationPlusargs | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        tied_pi_values: Mapping[str, str] | None = None,
        sdf: SdfFile | None = None,
        options: SimulationOptions | None = None,
    ) -> SimulationResult:
        """Load and natively execute a generated ``.v``/``.vec``/``.cfg`` testbench bundle."""
        opts = options or self.options
        pargs = parse_plusargs(plusargs if plusargs is not None else opts.plusargs)

        bundle = load_testbench_bundle(tb_path_or_cfg, plusargs=pargs)
        cfg = bundle.config
        comp_log: list[str] = [
            f"// simulator.compilation_log: top={cfg.top_module} mode={cfg.mode} tb={cfg.verilog_tb or cfg.cfg_path.name}",
            f"//   loaded {len(bundle.vectors)} vector(s) from {len(cfg.vec_files)} chunk(s), {len(bundle.po_order)} POs, {len(bundle.chain_cells)} chain(s)",
        ]

        if kernel is None:
            if flat_model is not None:
                kernel = EventSimulationKernel.from_flat_model(
                    flat_model,
                    default_gate_delay_ps=opts.default_gate_delay_ps,
                    default_seq_delay_ps=opts.default_seq_delay_ps,
                )
                comp_log.append(f"//   compiled FlatModel '{flat_model.design_name}' ({len(kernel.circuit.nodes)} nodes, {len(kernel.circuit.nets)} nets)")
            elif design is not None:
                kernel = EventSimulationKernel.from_design(
                    design,
                    cell_registry=cell_registry,
                    top_module=cfg.top_module if cfg.top_module in design.modules else None,
                    default_gate_delay_ps=opts.default_gate_delay_ps,
                    default_seq_delay_ps=opts.default_seq_delay_ps,
                )
                comp_log.append(f"//   compiled DesignIR '{cfg.top_module}' ({len(kernel.circuit.nodes)} nodes, {len(kernel.circuit.nets)} nets)")
            else:
                raise SimulationError(
                    "TestbenchSimulator requires a loaded DesignIR or FlatModel to build simulation kernel.",
                    code="SIM-002",
                )

        # Back-annotate IEEE 1497 SDF timing & $setup/$hold checks if configured
        sdf_doc = sdf
        eff_sdf_path = pargs.sdf_file or opts.sdf_file
        if sdf_doc is None and eff_sdf_path is not None:
            sdf_doc = read_sdf_file(eff_sdf_path)
        sdf_rep: SdfAnnotationReport | None = None
        if sdf_doc is not None:
            sdf_corner = pargs.sdf_corner or opts.sdf_corner
            sdf_rep = apply_sdf(
                kernel,
                sdf_doc,
                corner=sdf_corner,
                enable_timing_checks=opts.enable_timing_checks,
            )
            comp_log.append(sdf_rep.format_summary())

        # Estimate safe combinational settle window far smaller than half-clock period
        max_depth = max(1, len(kernel.circuit.nodes))
        settle_ps = max(200, max_depth * max(1, opts.default_gate_delay_ps))

        clk_periods_ps: dict[str, int] = {}
        for cn, ns in cfg.clock_periods.items():
            # Keep at least 10x combinational settle window per clock period for clean capture
            p_ps = max(settle_ps * 4, int(round(ns * 1000.0)))
            clk_periods_ps[cn] = p_ps

        clk_off_map = dict(clock_off_states or {})
        tied_map = dict(tied_pi_values or {})
        clk_off: dict[str, str] = {cn: normalize_logic4(st) for cn, st in clk_off_map.items()}
        for cn in clk_periods_ps:
            clk_off.setdefault(cn, "0")

        net_exists = set(kernel.circuit.name_to_net_id.keys())
        active_pi = [p for p in bundle.pi_order if p in net_exists]
        active_po = [p for p in bundle.po_order if p in net_exists]
        chain_dff_map = {
            cname: _find_scan_dff_nodes(kernel, entries)
            for cname, entries in bundle.chain_cells.items()
        }

        pat_logs: list[str] = []
        mismatches: list[SimulationMismatchDetail] = []
        records: list[PatternSimRecord] = []

        # Configure Phase 67 monitors merging .cfg, SimulationOptions, and plusargs
        base_m = opts.monitors
        eff_clk_mon = pargs.sim_clock_monitor if pargs.sim_clock_monitor is not None else (base_m.clock_monitor or cfg.sim_clock_monitor)
        eff_par_mon = pargs.sim_parallel_monitor if pargs.sim_parallel_monitor is not None else (base_m.parallel_monitor or cfg.sim_parallel_monitor)
        eff_shift_dbg = pargs.sim_shift_debug if pargs.sim_shift_debug is not None else (base_m.shift_debug or cfg.sim_shift_debug)
        cfg_tol = float(cfg.raw_fields.get("CLOCK_TOLERANCE_PCT", base_m.clock_tolerance_pct))
        cfg_cyc = int(cfg.raw_fields.get("TESSENT_CLOCK_MONITOR_CYCLES", base_m.clock_monitor_cycles))
        eff_mon = MonitorOptions(
            clock_monitor=eff_clk_mon,
            parallel_monitor=eff_par_mon,
            shift_debug=eff_shift_dbg,
            clock_tolerance_pct=cfg_tol if base_m.clock_tolerance_pct == 1.0 else base_m.clock_tolerance_pct,
            clock_monitor_cycles=cfg_cyc if base_m.clock_monitor_cycles == 10 else base_m.clock_monitor_cycles,
            fail_on_clock_violation=base_m.fail_on_clock_violation,
            stop_on_first_shift_bug=base_m.stop_on_first_shift_bug,
            occ_clock_periods_ps=dict(base_m.occ_clock_periods_ps),
        )
        scan_en_nets_all = tuple(
            {
                ent.scan_enable
                for entries in bundle.chain_cells.values()
                for ent in entries
                if ent.scan_enable
            }
        )
        clk_monitor = ClockPeriodMonitor(eff_mon) if (eff_mon.clock_monitor or eff_mon.occ_clock_periods_ps) else None
        par_monitor = ParallelShiftMonitor(eff_mon) if (eff_mon.parallel_monitor or eff_mon.shift_debug) else None
        if clk_monitor is not None:
            clk_monitor.attach(
                kernel,
                clk_periods_ps,
                clock_off_states=clk_off,
                scan_enable_nets=scan_en_nets_all,
            )

        # Configure Phase 69 Native IEEE 1364 VCD Streamer (+define+VCD or -store_simulation_waveforms on)
        eff_vcd_enable = pargs.enable_vcd if pargs.enable_vcd is not None else opts.enable_vcd
        eff_vcd_path = pargs.vcd_path or opts.vcd_path or cfg.cfg_path.with_suffix(".vcd")
        vcd_recorder: VcdStreamingRecorder | None = None
        if eff_vcd_enable:
            all_dut_ports: list[str] = list(bundle.pi_order) + list(bundle.po_order)
            for entries in bundle.chain_cells.values():
                if entries:
                    if entries[0].scan_in:
                        all_dut_ports.append(entries[0].scan_in)
                    if entries[0].scan_out:
                        all_dut_ports.append(entries[0].scan_out)
            hier_to_qnet: dict[str, str] = {}
            for nd in kernel.circuit.nodes:
                if nd.hier_instance and nd.output_net_id >= 0:
                    hier_to_qnet[nd.hier_instance] = kernel.circuit.nets[nd.output_net_id].name
            vcd_chain_specs: dict[str, list[dict[str, Any]]] = {}
            for cname, entries in bundle.chain_cells.items():
                nids = chain_dff_map.get(cname, ())
                c_list: list[dict[str, Any]] = []
                for idx_e, ent in enumerate(entries):
                    nid = nids[idx_e] if idx_e < len(nids) else None
                    if nid is not None:
                        out_nid = kernel.circuit.nodes[nid].output_net_id
                        q_net = kernel.circuit.nets[out_nid].name
                    else:
                        q_net = hier_to_qnet.get(ent.hier_instance)
                    c_list.append(
                        {
                            "bit_idx": ent.bit_idx,
                            "cell_name": ent.hier_instance or f"cell_{ent.bit_idx}",
                            "q_net": q_net,
                        }
                    )
                vcd_chain_specs[cname] = c_list

            vcd_recorder = VcdStreamingRecorder(
                eff_vcd_path,
                top_module=cfg.top_module,
                tb_name=f"{cfg.top_module}_tb",
                options=opts.vcd_options,
            )
            vcd_recorder.attach_kernel(
                kernel,
                port_names=all_dut_ports,
                clock_nets=tuple(clk_periods_ps.keys()),
                scan_enable_nets=scan_en_nets_all,
                chain_cells=vcd_chain_specs,
            )
            comp_log.append(f"//   vcd streaming enabled: '{eff_vcd_path}' ({len(vcd_recorder.variables)} signal(s))")

        vcd_stats: VcdWriteStats | None = None
        try:
            # Setup phase
            if vcd_recorder is not None:
                vcd_recorder.record_phase("SETUP", 0, kernel.now_ps)
            if not pargs.skip_setup:
                for pi_name, tval in tied_map.items():
                    if pi_name in net_exists:
                        kernel.set_pi(pi_name, tval)
                for cn, off_val in clk_off.items():
                    if cn in net_exists:
                        kernel.set_pi(cn, off_val)
                for ch_entries in bundle.chain_cells.values():
                    if ch_entries and ch_entries[0].scan_enable and ch_entries[0].scan_enable in net_exists:
                        kernel.set_pi(ch_entries[0].scan_enable, "0")
                kernel.advance(settle_ps)
                pat_logs.append(f"// setup: initialized clocks={clk_off or 'none'} at t={kernel.now_ps}ps")
            else:
                pat_logs.append("// setup: skipped (+SKIP_SETUP=1)")

            if pargs.end_after_setup:
                pat_logs.append("// early exit: +END_AFTER_SETUP=1")
                if vcd_recorder is not None:
                    vcd_stats = vcd_recorder.close(final_time_ps=kernel.now_ps)
                return SimulationResult(
                    top_module=cfg.top_module,
                    mode=cfg.mode,
                    passed=True,
                    setup_only=True,
                    patterns_simulated=0,
                    patterns_passed=0,
                    patterns_failed=0,
                    mismatches=(),
                    pattern_records=(),
                    compilation_log=tuple(comp_log),
                    pattern_logs=tuple(pat_logs),
                    elapsed_ps=kernel.now_ps,
                    vcd_path=vcd_stats.vcd_path if vcd_stats else None,
                    vcd_stats=vcd_stats,
                )

            selected: list[VecPatternEntry] = []
            for vec in bundle.vectors:
                if pargs.startpat is not None and vec.pattern_id < pargs.startpat:
                    continue
                if pargs.endpat is not None and vec.pattern_id > pargs.endpat:
                    continue
                if pargs.chaintest_only and vec.pattern_type != "chain_test":
                    continue
                selected.append(vec)

            is_serial = cfg.mode == "serial"
            default_clk = next(iter(clk_periods_ps), None)
            default_period_ps = clk_periods_ps[default_clk] if default_clk else max(4000, settle_ps * 4)

            passed_cnt = 0
            failed_cnt = 0

            for vec in selected:
                t0 = kernel.now_ps
                if is_serial:
                    vec_mm = self._execute_serial_pattern(
                        kernel=kernel,
                        vec=vec,
                        bundle=bundle,
                        active_pi=active_pi,
                        active_po=active_po,
                        chain_dff_map=chain_dff_map,
                        clk_off=clk_off,
                        clk_periods_ps=clk_periods_ps,
                        default_clk=default_clk,
                        default_period_ps=default_period_ps,
                        settle_ps=settle_ps,
                        tied_pi_values=tied_map,
                        net_exists=net_exists,
                        par_monitor=par_monitor,
                        vcd_recorder=vcd_recorder,
                    )
                else:
                    vec_mm = self._execute_parallel_pattern(
                        kernel=kernel,
                        vec=vec,
                        bundle=bundle,
                        active_pi=active_pi,
                        active_po=active_po,
                        chain_dff_map=chain_dff_map,
                        clk_off=clk_off,
                        clk_periods_ps=clk_periods_ps,
                        default_clk=default_clk,
                        default_period_ps=default_period_ps,
                        settle_ps=settle_ps,
                        tied_pi_values=tied_map,
                        net_exists=net_exists,
                        vcd_recorder=vcd_recorder,
                    )

                dt = kernel.now_ps - t0
                if vec_mm:
                    failed_cnt += 1
                    mismatches.extend(vec_mm)
                    records.append(PatternSimRecord(vec.pattern_id, vec.pattern_type, False, len(vec_mm), dt))
                    first = vec_mm[0]
                    pat_logs.append(
                        f"//   pattern {vec.pattern_id} ({vec.pattern_type}): FAIL ({len(vec_mm)} mismatch(es); "
                        f"first={first.kind} {first.signal}[{first.bit_index}] exp={first.expected} got={first.actual})"
                    )
                    if len(mismatches) >= opts.max_mismatches:
                        pat_logs.append(f"// abort: reached max_mismatches={opts.max_mismatches}")
                        break
                else:
                    passed_cnt += 1
                    records.append(PatternSimRecord(vec.pattern_id, vec.pattern_type, True, 0, dt))
                    pat_logs.append(
                        f"//   pattern {vec.pattern_id} ({vec.pattern_type}): PASS (dt={dt}ps)"
                    )

            if clk_monitor is not None:
                clk_monitor.detach_all()
        finally:
            if vcd_recorder is not None and vcd_stats is None:
                vcd_recorder.record_phase("DONE", 0, kernel.now_ps)
                vcd_stats = vcd_recorder.close(final_time_ps=kernel.now_ps)

        mon_report: MonitorReport | None = None
        if clk_monitor is not None or par_monitor is not None:
            mon_report = MonitorReport(
                clock_violations=tuple(clk_monitor.violations) if clk_monitor else (),
                shift_mismatches=tuple(par_monitor.mismatches) if par_monitor else (),
                shift_traces=tuple(par_monitor.traces) if par_monitor else (),
                clock_edges_checked=clk_monitor.edges_checked if clk_monitor else 0,
                shift_cycles_checked=par_monitor.cycles_checked if par_monitor else 0,
            )
            pat_logs.extend(mon_report.format_lines())
            pat_logs.append(mon_report.format_summary())

        t_violations = tuple(kernel.timing_violations)
        for tv in t_violations:
            pat_logs.append(tv.format_line())

        clk_fail = bool(mon_report and mon_report.clock_violations and eff_mon.fail_on_clock_violation)
        shift_fail = bool(mon_report and mon_report.shift_mismatches)
        timing_fail = bool(t_violations and opts.fail_on_timing_violation)
        overall_ok = (failed_cnt == 0) and not clk_fail and not shift_fail and not timing_fail
        if overall_ok:
            pat_logs.append(f"// TEST PASSED: no error between simulated and expected patterns ({passed_cnt} patterns).")
        else:
            pat_logs.append(
                f"// TEST FAILED: {len(mismatches)} mismatch(es), {len(t_violations)} timing violation(s) "
                f"across {failed_cnt} pattern(s)."
            )

        return SimulationResult(
            top_module=cfg.top_module,
            mode=cfg.mode,
            passed=overall_ok,
            setup_only=False,
            patterns_simulated=len(records),
            patterns_passed=passed_cnt,
            patterns_failed=failed_cnt,
            mismatches=tuple(mismatches),
            pattern_records=tuple(records),
            compilation_log=tuple(comp_log),
            pattern_logs=tuple(pat_logs),
            elapsed_ps=kernel.now_ps,
            monitor_report=mon_report,
            timing_violations=t_violations,
            sdf_report=sdf_rep,
            vcd_path=vcd_stats.vcd_path if vcd_stats else None,
            vcd_stats=vcd_stats,
        )

    def _pulse_capture_clocks(
        self,
        kernel: EventSimulationKernel,
        clks: Sequence[str],
        *,
        clk_off: Mapping[str, str],
        clk_periods_ps: Mapping[str, int],
        default_period_ps: int,
        net_exists: set[str],
    ) -> None:
        active = [cn for cn in clks if cn in net_exists]
        if not active:
            return
        base_per = max(clk_periods_ps.get(cn, default_period_ps) for cn in active)
        half = max(1, base_per // 2)
        phase = kernel.now_ps % base_per
        pre_wait = (half - phase) if phase < half else (base_per - phase + half)
        for cn in active:
            kernel.set_pi(cn, clk_off.get(cn, "0"))
        if pre_wait > 0:
            kernel.advance(pre_wait)
        for cn in active:
            off_val = clk_off.get(cn, "0")
            kernel.set_pi(cn, "1" if off_val == "0" else "0")
        kernel.advance(base_per - half)
        for cn in active:
            kernel.set_pi(cn, clk_off.get(cn, "0"))

    def _drive_pi_vector(
        self,
        kernel: EventSimulationKernel,
        pi_order: Sequence[str],
        pi_bits: str,
        *,
        active_set: set[str],
        clk_off: Mapping[str, str],
        scan_en_override: str | None = None,
        scan_en_nets: Sequence[str] = (),
        tied_pi_values: Mapping[str, str] = (),
    ) -> None:
        for idx, pname in enumerate(pi_order):
            if pname not in active_set:
                continue
            if pname in tied_pi_values:
                val = tied_pi_values[pname]
            elif pname in clk_off:
                val = clk_off[pname]
            elif scan_en_override is not None and pname in scan_en_nets:
                val = scan_en_override
            else:
                val = pi_bits[idx] if idx < len(pi_bits) else "0"
            kernel.set_pi(pname, val)
        if scan_en_override is not None:
            for se_n in scan_en_nets:
                if se_n in active_set:
                    kernel.set_pi(se_n, scan_en_override)

    def _check_po_vector(
        self,
        kernel: EventSimulationKernel,
        *,
        pattern_id: int,
        po_order: Sequence[str],
        po_expected: str,
        net_exists: set[str],
    ) -> list[SimulationMismatchDetail]:
        mm: list[SimulationMismatchDetail] = []
        if not po_expected:
            return mm
        for po_idx, po_name in enumerate(po_order):
            if po_idx >= len(po_expected) or po_name not in net_exists:
                continue
            exp = po_expected[po_idx].upper()
            if exp in ("X", "?"):
                continue
            actual = kernel.measure(po_name)
            if not match_strobe(actual, exp):
                mm.append(
                    SimulationMismatchDetail(
                        pattern_id=pattern_id,
                        kind="PO",
                        signal=po_name,
                        bit_index=po_idx,
                        expected=normalize_logic4(exp),
                        actual=actual,
                        time_ps=kernel.now_ps,
                    )
                )
        return mm

    def _execute_parallel_pattern(
        self,
        *,
        kernel: EventSimulationKernel,
        vec: VecPatternEntry,
        bundle: LoadedTestbenchBundle,
        active_pi: Sequence[str],
        active_po: Sequence[str],
        chain_dff_map: Mapping[str, Sequence[int | None]],
        clk_off: Mapping[str, str],
        clk_periods_ps: Mapping[str, int],
        default_clk: str | None,
        default_period_ps: int,
        settle_ps: int,
        tied_pi_values: Mapping[str, str],
        net_exists: set[str],
        vcd_recorder: VcdStreamingRecorder | None = None,
    ) -> list[SimulationMismatchDetail]:
        active_pi_set = set(active_pi)
        scan_en_nets = tuple(
            {
                ent.scan_enable
                for entries in bundle.chain_cells.values()
                for ent in entries
                if ent.scan_enable
            }
        )

        # 1. Parallel scan cell preload
        if vcd_recorder is not None:
            vcd_recorder.record_phase("LOAD", vec.pattern_id, kernel.now_ps)
        prev_clk_init = clk_off.get(default_clk, "0") if default_clk else "0"
        for cname, bits in vec.scan_loads.items():
            node_ids = chain_dff_map.get(cname, ())
            for bidx, nid in enumerate(node_ids):
                if nid is not None and bidx < len(bits):
                    kernel.preload_dff(nid, bits[bidx], prev_clock=prev_clk_init)

        # 2. Apply PIs faithfully as generated (with clocks kept at off-state)
        if vcd_recorder is not None:
            vcd_recorder.record_phase("FORCE_PI", vec.pattern_id, kernel.now_ps)
        self._drive_pi_vector(
            kernel,
            bundle.pi_order,
            vec.pi_values,
            active_set=active_pi_set,
            clk_off=clk_off,
            scan_en_override=None,
            scan_en_nets=scan_en_nets,
            tied_pi_values=tied_pi_values,
        )
        kernel.advance(settle_ps)

        # 3. Strobe combinational / pre-capture POs (multi-frame patterns check PO per frame)
        mm: list[SimulationMismatchDetail] = []
        if not vec.frames or vec.pattern_type == "chain_test":
            mm = self._check_po_vector(
                kernel,
                pattern_id=vec.pattern_id,
                po_order=bundle.po_order,
                po_expected=vec.po_expected,
                net_exists=set(active_po),
            )
            if vcd_recorder is not None and vec.po_expected:
                vcd_recorder.record_phase("PO_STROBE", vec.pattern_id, kernel.now_ps)
                vcd_recorder.record_strobe(ok=not mm, mismatch=bool(mm), time_ps=kernel.now_ps, active=True)

        if vec.pattern_type == "chain_test":
            # In parallel chain_test mode verify chain retention / inversion expectation directly
            if vcd_recorder is not None:
                vcd_recorder.record_phase("UNLOAD", vec.pattern_id, kernel.now_ps)
            unl_mm: list[SimulationMismatchDetail] = []
            for cname, exp_bits in vec.scan_unloads.items():
                node_ids = chain_dff_map.get(cname, ())
                for bidx, nid in enumerate(node_ids):
                    if nid is not None and bidx < len(exp_bits):
                        exp = exp_bits[bidx].upper()
                        if exp in ("X", "?"):
                            continue
                        actual = kernel.read_dff(nid)
                        if not match_strobe(actual, exp):
                            unl_mm.append(
                                SimulationMismatchDetail(
                                    pattern_id=vec.pattern_id,
                                    kind="SCAN_UNLOAD",
                                    signal=f"{cname}[{bidx}]",
                                    bit_index=bidx,
                                    expected=normalize_logic4(exp),
                                    actual=actual,
                                    time_ps=kernel.now_ps,
                                )
                            )
            mm.extend(unl_mm)
            if vcd_recorder is not None and vec.scan_unloads:
                vcd_recorder.record_strobe(ok=not unl_mm, mismatch=bool(unl_mm), time_ps=kernel.now_ps, active=True)
            return mm

        # 4. Multi-frame sequential/transition or single-cycle capture clock pulse
        if vcd_recorder is not None:
            vcd_recorder.record_phase("CAPTURE", vec.pattern_id, kernel.now_ps)
        if vec.frames:
            for f_pi, f_po in vec.frames:
                self._drive_pi_vector(
                    kernel,
                    bundle.pi_order,
                    f_pi,
                    active_set=active_pi_set,
                    clk_off=clk_off,
                    scan_en_override="0",
                    scan_en_nets=scan_en_nets,
                    tied_pi_values=tied_pi_values,
                )
                kernel.advance(settle_ps)
                if f_po:
                    mm.extend(
                        self._check_po_vector(
                            kernel,
                            pattern_id=vec.pattern_id,
                            po_order=bundle.po_order,
                            po_expected=f_po,
                            net_exists=set(active_po),
                        )
                    )
                cap_clks = vec.capture_clocks or ((default_clk,) if default_clk else ())
                self._pulse_capture_clocks(
                    kernel,
                    cap_clks,
                    clk_off=clk_off,
                    clk_periods_ps=clk_periods_ps,
                    default_period_ps=default_period_ps,
                    net_exists=net_exists,
                )
                kernel.advance(settle_ps)
        elif vec.scan_unloads:
            cap_clks = vec.capture_clocks or tuple(clk_periods_ps.keys()) or ((default_clk,) if default_clk else ())
            self._pulse_capture_clocks(
                kernel,
                cap_clks,
                clk_off=clk_off,
                clk_periods_ps=clk_periods_ps,
                default_period_ps=default_period_ps,
                net_exists=net_exists,
            )
            kernel.advance(settle_ps)

        # 5. Parallel scan-unload cell check
        if vcd_recorder is not None and vec.scan_unloads:
            vcd_recorder.record_phase("UNLOAD", vec.pattern_id, kernel.now_ps)
        unl_mm2: list[SimulationMismatchDetail] = []
        for cname, exp_bits in vec.scan_unloads.items():
            node_ids = chain_dff_map.get(cname, ())
            for bidx, nid in enumerate(node_ids):
                if nid is not None and bidx < len(exp_bits):
                    exp = exp_bits[bidx].upper()
                    if exp in ("X", "?"):
                        continue
                    actual = kernel.read_dff(nid)
                    if not match_strobe(actual, exp):
                        unl_mm2.append(
                            SimulationMismatchDetail(
                                pattern_id=vec.pattern_id,
                                kind="SCAN_UNLOAD",
                                signal=f"{cname}[{bidx}]",
                                bit_index=bidx,
                                expected=normalize_logic4(exp),
                                actual=actual,
                                time_ps=kernel.now_ps,
                            )
                        )
        mm.extend(unl_mm2)
        if vcd_recorder is not None and vec.scan_unloads:
            vcd_recorder.record_strobe(ok=not unl_mm2, mismatch=bool(unl_mm2), time_ps=kernel.now_ps, active=True)
        return mm

    def _execute_serial_pattern(
        self,
        *,
        kernel: EventSimulationKernel,
        vec: VecPatternEntry,
        bundle: LoadedTestbenchBundle,
        active_pi: Sequence[str],
        active_po: Sequence[str],
        chain_dff_map: Mapping[str, Sequence[int | None]],
        clk_off: Mapping[str, str],
        clk_periods_ps: Mapping[str, int],
        default_clk: str | None,
        default_period_ps: int,
        settle_ps: int,
        tied_pi_values: Mapping[str, str],
        net_exists: set[str],
        par_monitor: ParallelShiftMonitor | None = None,
        vcd_recorder: VcdStreamingRecorder | None = None,
    ) -> list[SimulationMismatchDetail]:
        active_pi_set = set(active_pi)
        scan_en_nets = tuple(
            {
                ent.scan_enable
                for entries in bundle.chain_cells.values()
                for ent in entries
                if ent.scan_enable
            }
        )
        shift_clks = tuple(cn for cn in clk_periods_ps.keys() if cn in net_exists)
        if not shift_clks and default_clk and default_clk in net_exists:
            shift_clks = (default_clk,)

        # Resolve scan_in / scan_out ports and true chain length
        chain_io: dict[str, tuple[str, str, int]] = {}
        for cname, entries in bundle.chain_cells.items():
            if entries:
                chain_io[cname] = (entries[0].scan_in, entries[0].scan_out, len(entries))

        mm: list[SimulationMismatchDetail] = []

        # Identify real DFF slots (excluding transparent DLAT lockup latches which add 0 full shift cycles)
        dff_slots_map: dict[str, list[int]] = {}
        eff_dff_map: dict[str, list[int | None]] = {}
        eff_chain_cells: dict[str, list[ChainCellEntry]] = {}
        for cname, node_ids in chain_dff_map.items():
            entries = bundle.chain_cells.get(cname, ())
            slots = [idx for idx, nid in enumerate(node_ids) if nid is not None]
            if not slots:
                slots = list(range(len(entries)))
            dff_slots_map[cname] = slots
            eff_dff_map[cname] = [node_ids[i] for i in slots] if node_ids else []
            eff_chain_cells[cname] = [entries[i] for i in slots if i < len(entries)]

        eff_loads: dict[str, str] = {}
        virtual_channels: set[str] = set()
        for cname, node_ids in chain_dff_map.items():
            if not any(nid is not None for nid in node_ids):
                virtual_channels.add(cname)
        for cname, bits in vec.scan_loads.items():
            if cname in virtual_channels or cname not in dff_slots_map:
                eff_loads[cname] = bits
            else:
                eff_loads[cname] = "".join(bits[i] for i in dff_slots_map[cname] if i < len(bits))

        # 1. Serial Scan Load: assert scan_enable=1 and shift bits last-to-first into scan_in
        if vcd_recorder is not None:
            vcd_recorder.record_phase("LOAD", vec.pattern_id, kernel.now_ps)
        max_load = max((len(v) for v in eff_loads.values()), default=0)
        if max_load > 0 and shift_clks:
            self._drive_pi_vector(
                kernel,
                bundle.pi_order,
                vec.pi_values,
                active_set=active_pi_set,
                clk_off=clk_off,
                scan_en_override="1",
                scan_en_nets=scan_en_nets,
                tied_pi_values=tied_pi_values,
            )
            kernel.advance(settle_ps)
            if par_monitor is not None:
                par_monitor.begin_load(kernel, eff_dff_map)

            for step in range(max_load):
                step_in_bits: dict[str, str] = {}
                for cname, bits in eff_loads.items():
                    if cname not in chain_io:
                        continue
                    si_net, _, _ = chain_io[cname]
                    if si_net in net_exists and step < len(bits):
                        # Shift index (len-1) first so bit 0 lands closest to scan_in
                        bit_to_shift = bits[len(bits) - 1 - step]
                        step_in_bits[cname] = bit_to_shift
                        kernel.set_pi(si_net, bit_to_shift)
                kernel.advance(settle_ps)
                self._pulse_capture_clocks(
                    kernel,
                    shift_clks,
                    clk_off=clk_off,
                    clk_periods_ps=clk_periods_ps,
                    default_period_ps=default_period_ps,
                    net_exists=net_exists,
                )
                if par_monitor is not None:
                    sm_list = par_monitor.check_shift_step(
                        pattern_id=vec.pattern_id,
                        phase="LOAD",
                        shift_cycle=step,
                        shifted_in_bits=step_in_bits,
                        kernel=kernel,
                        chain_dff_map=eff_dff_map,
                        chain_cells=eff_chain_cells,
                    )
                    for sm in sm_list:
                        mm.append(
                            SimulationMismatchDetail(
                                pattern_id=sm.pattern_id,
                                kind="SCAN_SHIFT",
                                signal=f"{sm.chain_name}[{sm.cell_idx}]",
                                bit_index=sm.cell_idx,
                                expected=sm.expected_bit,
                                actual=sm.actual_bit,
                                time_ps=sm.time_ps,
                            )
                        )
                    if sm_list and par_monitor.options.stop_on_first_shift_bug:
                        return mm

        # 2. Apply PIs faithfully (preserve ts_se from vec.pi_values for capture consistency)
        if vcd_recorder is not None:
            vcd_recorder.record_phase("FORCE_PI", vec.pattern_id, kernel.now_ps)
        self._drive_pi_vector(
            kernel,
            bundle.pi_order,
            vec.pi_values,
            active_set=active_pi_set,
            clk_off=clk_off,
            scan_en_override=("1" if vec.pattern_type == "chain_test" else None),
            scan_en_nets=scan_en_nets,
            tied_pi_values=tied_pi_values,
        )
        kernel.advance(settle_ps)

        if not vec.frames or vec.pattern_type == "chain_test":
            po_mm = self._check_po_vector(
                kernel,
                pattern_id=vec.pattern_id,
                po_order=bundle.po_order,
                po_expected=vec.po_expected,
                net_exists=set(active_po),
            )
            mm.extend(po_mm)
            if vcd_recorder is not None and vec.po_expected:
                vcd_recorder.record_phase("PO_STROBE", vec.pattern_id, kernel.now_ps)
                vcd_recorder.record_strobe(ok=not po_mm, mismatch=bool(po_mm), time_ps=kernel.now_ps, active=True)

        # 3. Capture clock (skip capture for chain_test so loaded sequence shifts out cleanly)
        if vec.pattern_type != "chain_test":
            if vcd_recorder is not None:
                vcd_recorder.record_phase("CAPTURE", vec.pattern_id, kernel.now_ps)
            if vec.frames:
                for f_pi, f_po in vec.frames:
                    self._drive_pi_vector(
                        kernel,
                        bundle.pi_order,
                        f_pi,
                        active_set=active_pi_set,
                        clk_off=clk_off,
                        scan_en_override="0",
                        scan_en_nets=scan_en_nets,
                        tied_pi_values=tied_pi_values,
                    )
                    kernel.advance(settle_ps)
                    if f_po:
                        mm.extend(
                            self._check_po_vector(
                                kernel,
                                pattern_id=vec.pattern_id,
                                po_order=bundle.po_order,
                                po_expected=f_po,
                                net_exists=set(active_po),
                            )
                        )
                    cap_clks = vec.capture_clocks or shift_clks
                    self._pulse_capture_clocks(
                        kernel,
                        cap_clks,
                        clk_off=clk_off,
                        clk_periods_ps=clk_periods_ps,
                        default_period_ps=default_period_ps,
                        net_exists=net_exists,
                    )
                    kernel.advance(settle_ps)
            elif vec.scan_unloads:
                cap_clks = vec.capture_clocks or shift_clks
                self._pulse_capture_clocks(
                    kernel,
                    cap_clks,
                    clk_off=clk_off,
                    clk_periods_ps=clk_periods_ps,
                    default_period_ps=default_period_ps,
                    net_exists=net_exists,
                )
                kernel.advance(settle_ps)

        # 4. Serial Scan Unload: assert scan_enable=1 and observe scan_out over true DFF chain length shifts
        if vcd_recorder is not None and vec.scan_unloads:
            vcd_recorder.record_phase("UNLOAD", vec.pattern_id, kernel.now_ps)
        eff_unloads = {
            cname: (
                bits
                if (cname in virtual_channels or cname not in dff_slots_map)
                else "".join(bits[i] for i in dff_slots_map[cname] if i < len(bits))
            )
            for cname, bits in vec.scan_unloads.items()
        }
        max_unload = max((len(v) for v in eff_unloads.values()), default=0)
        if max_unload > 0 and shift_clks:
            for se_n in scan_en_nets:
                if se_n in net_exists:
                    kernel.set_pi(se_n, "1")
            for cname, (si_net, _, _) in chain_io.items():
                if si_net in net_exists:
                    kernel.set_pi(si_net, "0")
            kernel.advance(settle_ps)
            if par_monitor is not None:
                par_monitor.begin_unload(kernel, eff_dff_map, eff_unloads)

            observed_rev: dict[str, list[str]] = {cname: [] for cname in eff_unloads}
            for step in range(max_unload):
                for cname, exp_bits in eff_unloads.items():
                    if cname not in chain_io or step >= len(exp_bits):
                        continue
                    _, so_net, _ = chain_io[cname]
                    if so_net in net_exists:
                        observed_rev[cname].append(kernel.measure(so_net))
                self._pulse_capture_clocks(
                    kernel,
                    shift_clks,
                    clk_off=clk_off,
                    clk_periods_ps=clk_periods_ps,
                    default_period_ps=default_period_ps,
                    net_exists=net_exists,
                )
                if par_monitor is not None:
                    sm_list = par_monitor.check_shift_step(
                        pattern_id=vec.pattern_id,
                        phase="UNLOAD",
                        shift_cycle=step,
                        shifted_in_bits={cname: "0" for cname in chain_io},
                        kernel=kernel,
                        chain_dff_map=eff_dff_map,
                        chain_cells=eff_chain_cells,
                    )
                    for sm in sm_list:
                        mm.append(
                            SimulationMismatchDetail(
                                pattern_id=sm.pattern_id,
                                kind="SCAN_SHIFT",
                                signal=f"{sm.chain_name}[{sm.cell_idx}]",
                                bit_index=sm.cell_idx,
                                expected=sm.expected_bit,
                                actual=sm.actual_bit,
                                time_ps=sm.time_ps,
                            )
                        )
                    if sm_list and par_monitor.options.stop_on_first_shift_bug:
                        if vcd_recorder is not None:
                            vcd_recorder.record_strobe(ok=False, mismatch=True, time_ps=kernel.now_ps, active=True)
                        return mm

            unl_mm: list[SimulationMismatchDetail] = []
            for cname, exp_bits in eff_unloads.items():
                if cname not in chain_io:
                    continue
                _, so_net, _ = chain_io[cname]
                obs_list = list(reversed(observed_rev.get(cname, ())))
                n_cmp = min(len(exp_bits), len(obs_list))
                for bidx in range(n_cmp):
                    exp = exp_bits[bidx].upper()
                    if exp in ("X", "?"):
                        continue
                    actual = obs_list[bidx]
                    if not match_strobe(actual, exp):
                        orig_idx = dff_slots_map.get(cname, [bidx])[bidx] if bidx < len(dff_slots_map.get(cname, ())) else bidx
                        unl_mm.append(
                            SimulationMismatchDetail(
                                pattern_id=vec.pattern_id,
                                kind="SCAN_UNLOAD",
                                signal=f"{cname}:{so_net}[{orig_idx}]",
                                bit_index=orig_idx,
                                expected=normalize_logic4(exp),
                                actual=actual,
                                time_ps=kernel.now_ps,
                            )
                        )
            mm.extend(unl_mm)
            if vcd_recorder is not None and eff_unloads:
                vcd_recorder.record_strobe(ok=not unl_mm, mismatch=bool(unl_mm), time_ps=kernel.now_ps, active=True)
        return mm


def run_testbench_bundle(
    tb_path_or_cfg: str | Path,
    *,
    design: DesignIR | None = None,
    cell_registry: CellLibraryRegistry | None = None,
    flat_model: FlatModel | None = None,
    plusargs: str | Sequence[str] | SimulationPlusargs | None = None,
    clock_off_states: Mapping[str, str] = (),
    tied_pi_values: Mapping[str, str] = (),
    options: SimulationOptions | None = None,
) -> SimulationResult:
    """Convenience wrapper executing ``TestbenchSimulator.run_bundle``."""
    return TestbenchSimulator(options=options).run_bundle(
        tb_path_or_cfg,
        design=design,
        cell_registry=cell_registry,
        flat_model=flat_model,
        plusargs=plusargs,
        clock_off_states=clock_off_states,
        tied_pi_values=tied_pi_values,
        options=options,
    )


__all__ = [
    "ChainCellEntry",
    "LoadedTestbenchBundle",
    "PatternSimRecord",
    "SimulationMismatchDetail",
    "SimulationOptions",
    "SimulationPlusargs",
    "SimulationResult",
    "TestbenchConfig",
    "TestbenchSimulator",
    "VecPatternEntry",
    "load_testbench_bundle",
    "parse_plusargs",
    "run_testbench_bundle",
]
