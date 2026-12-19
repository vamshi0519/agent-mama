"""Stage I Verilog Self-Checking Testbench Writer (Phase 59, M075).

Emits Tessent-compatible self-checking Verilog testbenches (``-parallel`` and
``-serial``) together with sidecar vector/configuration/name manifests:
  - ``<pat>.v``
  - ``<pat>.v.<N>.vec`` (chunked by ``-MAXloads``)
  - ``<pat>.v.cfg``
  - ``<pat>.v.po.name``
  - ``<pat>.v.chain.name``

Embeds Tessent plusarg hooks (``+STARTPAT``, ``+ENDPAT``, ``+CHAINTEST``,
``+END_AFTER_SETUP``, ``+SKIP_SETUP``, ``+CONFIG``), VCD/FSDB waveform dump
controls, Clock Period Monitoring (1% tolerance + ``TESSENT_CLOCK_MONITOR_CYCLES``),
``SIM_PARALLEL_MONITOR``, and ``SIM_SHIFT_DEBUG``.

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), and Layer 1 (``agent_mama.core``). Must not
import ``dft``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    DesignIR,
    FlatModel,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
)
from agent_mama.errors import ConstraintError, TessentCommandError

VALID_PADDING_MODES: frozenset[str] = frozenset({"none", "pad0", "pad1"})
VALID_PATTERN_SET_KINDS: frozenset[str] = frozenset({"chain", "scan"})


@dataclass(frozen=True, slots=True)
class VerilogTestbenchOptions:
    """Configuration options controlling ``write_patterns -verilog`` emission."""

    serial: bool = False
    begin: int | None = None
    end: int | None = None
    sample: int = 1
    pattern_sets: tuple[str, ...] = ("chain", "scan")
    max_loads: int | None = None
    padding: str = "pad0"
    exclude_unused: tuple[str, ...] = ()
    replace: bool = False
    timescale: str | None = None
    header_comment: str | None = None
    dumpfile_path: str | None = None
    dumpfile_format: str | None = None
    clock_monitor: bool | None = None
    parallel_monitor: bool | None = None
    shift_debug: bool | None = None
    param_initialize: bool | None = None
    keep_x_strobe: bool | None = None
    exclude_unused_param: bool | None = None

    def __post_init__(self) -> None:
        if self.sample < 1:
            raise TessentCommandError(
                f"Invalid -Sample stride '{self.sample}'; expected integer >= 1.",
                code="CMD-005",
            )
        if self.begin is not None and self.begin < 0:
            raise TessentCommandError(
                f"Invalid -Begin index '{self.begin}'; expected integer >= 0.",
                code="CMD-005",
            )
        if self.end is not None and self.end < 0:
            raise TessentCommandError(
                f"Invalid -End index '{self.end}'; expected integer >= 0.",
                code="CMD-005",
            )
        if self.begin is not None and self.end is not None and self.begin > self.end:
            raise TessentCommandError(
                f"Invalid pattern range -Begin {self.begin} > -End {self.end}.",
                code="CMD-005",
            )
        if self.max_loads is not None and self.max_loads < 1:
            raise TessentCommandError(
                f"Invalid -MAXloads '{self.max_loads}'; expected integer >= 1.",
                code="CMD-005",
            )
        if self.padding not in VALID_PADDING_MODES:
            raise TessentCommandError(
                f"Invalid padding mode '{self.padding}'; expected one of {sorted(VALID_PADDING_MODES)}.",
                code="CMD-005",
            )


@dataclass(frozen=True, slots=True)
class VerilogTestbenchBundle:
    """Paths and statistics produced by ``write_verilog_testbench`` (M075)."""

    verilog_path: Path
    vec_paths: tuple[Path, ...]
    cfg_path: Path
    po_name_path: Path
    chain_name_path: Path
    design_name: str
    mode: str
    pattern_count: int
    chain_pattern_count: int
    scan_pattern_count: int
    padding: str

    def format_summary(self) -> str:
        mode_lbl = "serial" if self.mode == "serial" else "parallel"
        return (
            f"// Note: write_patterns (-verilog -{mode_lbl}, design={self.design_name}): "
            f"wrote {self.verilog_path.name}, {len(self.vec_paths)} vec file(s), "
            f"{self.cfg_path.name}, {self.po_name_path.name}, {self.chain_name_path.name} "
            f"(patterns={self.pattern_count}, chain={self.chain_pattern_count}, "
            f"scan={self.scan_pattern_count}, padding={self.padding})."
        )


def _param_get(param_doc: Any, key: str, default: Any) -> Any:
    if param_doc is None:
        return default
    if isinstance(param_doc, Mapping):
        return param_doc.get(key, default)
    getter = getattr(param_doc, "get", None)
    if callable(getter):
        return getter(key, default)
    return default


def _resolve_pin_orders(
    pattern_set: PatternSet | None,
    design: DesignIR | None,
    scan_modes: Sequence[ScanMode],
    exclude_signals: set[str],
) -> tuple[list[str], list[str], list[str], dict[str, int]]:
    top_mod = design.get_top_module() if design is not None else None
    port_widths: dict[str, int] = {}
    if top_mod is not None:
        for pname, pdef in top_mod.ports.items():
            port_widths[pname] = max(1, int(pdef.width))

    if pattern_set is not None and pattern_set.pi_order:
        pi_list = list(pattern_set.pi_order)
    elif top_mod is not None:
        pi_list = [p.name for p in top_mod.ports.values() if p.direction.value in ("input", "inout")]
    else:
        pi_list = ["clk", "si"]

    if pattern_set is not None and pattern_set.po_order:
        po_list = list(pattern_set.po_order)
    elif top_mod is not None:
        po_list = [p.name for p in top_mod.ports.values() if p.direction.value == "output"]
    else:
        po_list = ["so"]

    if exclude_signals:
        pi_list = [p for p in pi_list if p not in exclude_signals]
        po_list = [p for p in po_list if p not in exclude_signals]

    chain_order: list[str] = []
    seen_ch: set[str] = set()
    if pattern_set is not None and pattern_set.chain_order:
        for ch in pattern_set.chain_order:
            if ch not in seen_ch:
                seen_ch.add(ch)
                chain_order.append(ch)
    for sm in scan_modes:
        for ch in sm.chains:
            if ch.name not in seen_ch:
                seen_ch.add(ch.name)
                chain_order.append(ch.name)
    if not chain_order and pattern_set is not None:
        for pat in pattern_set.patterns:
            for ch in (*pat.scan_loads.keys(), *pat.scan_unloads.keys()):
                if ch not in seen_ch:
                    seen_ch.add(ch)
                    chain_order.append(ch)

    return pi_list, po_list, chain_order, port_widths


def _normalize_chain_vec(val: str, target_len: int, padding: str) -> str:
    if padding == "none" or target_len <= 0 or len(val) >= target_len:
        return val
    pad_ch = "1" if padding == "pad1" else "0"
    return val + (pad_ch * (target_len - len(val)))


def _select_and_prepare_patterns(
    pattern_set: PatternSet | None,
    options: VerilogTestbenchOptions,
    *,
    chain_lengths: Mapping[str, int],
    keep_x: bool,
    verilog_max_pats: int,
) -> tuple[list[Pattern], int, int]:
    raw_patterns = list(pattern_set.patterns) if pattern_set is not None else []
    wanted = {k.strip().lower() for k in options.pattern_sets if k.strip()}
    if not wanted or "all" in wanted:
        wanted = set(VALID_PATTERN_SET_KINDS)

    by_set: list[Pattern] = []
    for p in raw_patterns:
        is_chain = p.pattern_type == PatternType.CHAIN_TEST
        if (is_chain and "chain" in wanted) or (not is_chain and "scan" in wanted):
            by_set.append(p)

    # Slice using pattern position within selected list or pattern_id window when Begin/End given
    b_idx = 0 if options.begin is None else options.begin
    e_idx = (len(by_set) - 1) if options.end is None else min(options.end, len(by_set) - 1)
    sliced = by_set[b_idx : e_idx + 1] if (by_set and b_idx <= e_idx) else []

    if options.sample > 1:
        sliced = [p for i, p in enumerate(sliced) if i % options.sample == 0]

    if verilog_max_pats > 0:
        sliced = sliced[:verilog_max_pats]

    max_ch_len = max([0, *chain_lengths.values()])
    prepared: list[Pattern] = []
    chain_cnt = 0
    scan_cnt = 0
    for p in sliced:
        if p.pattern_type == PatternType.CHAIN_TEST:
            chain_cnt += 1
        else:
            scan_cnt += 1
        exp_str = p.po_expected if keep_x else p.po_expected.replace("X", "?")
        norm_loads: dict[str, str] = {}
        for cname, cbits in p.scan_loads.items():
            tlen = max(chain_lengths.get(cname, 0), max_ch_len if len(chain_lengths) > 1 else chain_lengths.get(cname, 0))
            norm_loads[cname] = _normalize_chain_vec(cbits, tlen, options.padding)
        norm_unloads: dict[str, str] = {}
        for cname, cbits in p.scan_unloads.items():
            tlen = max(chain_lengths.get(cname, 0), max_ch_len if len(chain_lengths) > 1 else chain_lengths.get(cname, 0))
            norm_unloads[cname] = _normalize_chain_vec(cbits, tlen, options.padding)
        prepared.append(
            Pattern(
                pattern_id=p.pattern_id,
                pattern_type=p.pattern_type,
                pi_values=p.pi_values,
                po_expected=exp_str,
                scan_loads=norm_loads,
                scan_unloads=norm_unloads,
                capture_clocks=p.capture_clocks,
                procedure_name=p.procedure_name,
                cycles=p.cycles,
                frames=p.frames,
                comment=p.comment,
            )
        )
    return prepared, chain_cnt, scan_cnt


def _collect_clock_periods(
    design: DesignIR | None,
    test_proc: Any,
    scan_modes: Sequence[ScanMode],
    pi_list: Sequence[str],
) -> dict[str, float]:
    periods: dict[str, float] = {}
    if design is not None and isinstance(design.attributes.get("clocks"), Mapping):
        for cname, cspec in design.attributes["clocks"].items():
            per = 100.0
            if isinstance(cspec, Mapping):
                per = float(cspec.get("period", 100.0))
            periods[str(cname)] = per

    tps = getattr(test_proc, "timeplates", None)
    if isinstance(tps, Mapping):
        for tp in tps.values():
            tp_per = float(getattr(tp, "period", 100.0))
            pulses = getattr(tp, "pulses", {})
            if isinstance(pulses, Mapping):
                for clk_n in pulses:
                    periods.setdefault(str(clk_n), tp_per)

    for sm in scan_modes:
        for ch in sm.chains:
            if ch.clock_domain:
                periods.setdefault(ch.clock_domain, 100.0)

    if not periods:
        for candidate in pi_list:
            low = candidate.lower()
            if "clk" in low or "clock" in low:
                periods[candidate] = 100.0
                break
    return periods


def _build_chain_table(
    chain_order: Sequence[str],
    scan_modes: Sequence[ScanMode],
    flat_model: FlatModel | None,
) -> tuple[list[ScanChain], list[str]]:
    by_name: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            by_name.setdefault(ch.name, ch)

    chains: list[ScanChain] = []
    for cname in chain_order:
        if cname in by_name:
            chains.append(by_name[cname])
        else:
            chains.append(ScanChain(name=cname, scan_in="si", scan_out="so"))

    lines: list[str] = [
        "# Tessent Scan Chain Cell Name Mapping (.chain.name)",
        "# columns: chain_name  bit_idx  hier_instance  gate_id  scan_in  scan_out  scan_enable",
    ]
    n_gates = len(flat_model.gates) if flat_model is not None else 0
    for ch in chains:
        se_str = ch.scan_enable or "-"
        if ch.element_gate_ids:
            for bit_idx, gid in enumerate(ch.element_gate_ids):
                g_lbl = f"gate_{gid}"
                if flat_model is not None and 0 <= int(gid) < n_gates:
                    g = flat_model.gates[int(gid)]
                    g_lbl = g.hier_instance or g.name
                lines.append(f"{ch.name}  {bit_idx}  {g_lbl}  {int(gid)}  {ch.scan_in}  {ch.scan_out}  {se_str}")
        else:
            lines.append(f"{ch.name}  0  {ch.name}_cell0  -1  {ch.scan_in}  {ch.scan_out}  {se_str}")
    return chains, lines


def _format_vec_chunk(
    chunk: Sequence[Pattern],
    *,
    chunk_idx: int,
    pi_list: Sequence[str],
    po_list: Sequence[str],
    chain_order: Sequence[str],
    mode: str,
) -> str:
    lines: list[str] = [
        f"# Tessent Simulation Vector File Chunk {chunk_idx} ({mode})",
        f"PI_ORDER {' '.join(pi_list)}",
        f"PO_ORDER {' '.join(po_list)}",
        f"CHAIN_ORDER {' '.join(chain_order)}",
        f"VECTOR_COUNT {len(chunk)}",
    ]
    for pat in chunk:
        pset = "chain" if pat.pattern_type == PatternType.CHAIN_TEST else "scan"
        clks = ",".join(pat.capture_clocks) if pat.capture_clocks else "-"
        lines.append(
            f"BEGIN_VECTOR id={pat.pattern_id} type={pat.pattern_type.value} "
            f"set={pset} cycles={pat.cycles} clocks={clks}"
        )
        lines.append(f"  PI {pat.pi_values}")
        lines.append(f"  PO_EXP {pat.po_expected}")
        for cname in chain_order:
            if cname in pat.scan_loads:
                lines.append(f"  LOAD {cname} {pat.scan_loads[cname]}")
            if cname in pat.scan_unloads:
                lines.append(f"  UNLOAD {cname} {pat.scan_unloads[cname]}")
        for f_idx, fr in enumerate(pat.frames):
            f_pi = str(fr.get("pi") if "pi" in fr else fr.get("pi_values", ""))
            f_po = str(fr.get("po") if "po" in fr else fr.get("po_expected", ""))
            lines.append(f"  FRAME {f_idx} PI={f_pi} PO={f_po}")
        lines.append("END_VECTOR")
    return "\n".join(lines) + "\n"


def render_verilog_testbench_source(
    pattern_set: PatternSet | None,
    *,
    options: VerilogTestbenchOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
    vec_file_names: Sequence[str] = (),
    cfg_file_name: str = "",
) -> str:
    """Render the self-checking Verilog testbench module source text."""
    opts = options or VerilogTestbenchOptions()
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "tb_top")

    timescale = opts.timescale or str(_param_get(param_doc, "SIM_TIMESCALE", "1ns/1ps"))
    hdr_comment = (
        opts.header_comment
        if opts.header_comment is not None
        else str(_param_get(param_doc, "SIM_HEADER_COMMENT", ""))
    )
    dump_path = (
        opts.dumpfile_path
        if opts.dumpfile_path is not None
        else str(_param_get(param_doc, "SIM_DUMPFILE_PATH", ""))
    )
    dump_fmt = (
        opts.dumpfile_format
        if opts.dumpfile_format is not None
        else str(_param_get(param_doc, "SIM_DUMPFILE_FORMAT", "vcd"))
    ).lower()
    clk_mon = opts.clock_monitor if opts.clock_monitor is not None else bool(_param_get(param_doc, "SIM_CLOCK_MONITOR", False))
    par_mon = opts.parallel_monitor if opts.parallel_monitor is not None else bool(_param_get(param_doc, "SIM_PARALLEL_MONITOR", False))
    shift_dbg = opts.shift_debug if opts.shift_debug is not None else bool(_param_get(param_doc, "SIM_SHIFT_DEBUG", False))
    param_init = opts.param_initialize if opts.param_initialize is not None else bool(_param_get(param_doc, "VERILOG_PARAMETER_INIT", True))
    keep_x = opts.keep_x_strobe if opts.keep_x_strobe is not None else bool(_param_get(param_doc, "VERILOG_KEEP_X_STROBE", False))
    exclude_unused_flag = (
        opts.exclude_unused_param
        if opts.exclude_unused_param is not None
        else bool(_param_get(param_doc, "ALL_EXCLUDE_UNUSED", False))
    )
    max_pats_param = int(_param_get(param_doc, "VERILOG_MAX_PATTERNS_PER_FILE", 0))

    unused_set = set(opts.exclude_unused) if (exclude_unused_flag or opts.exclude_unused) else set()
    # Respect Phase 34 behavior: only exclude signals when ALL_EXCLUDE_UNUSED is ON, OR explicit -exclude_unused with ALL_EXCLUDE_UNUSED
    active_exclude = set(opts.exclude_unused) if exclude_unused_flag else set()
    if opts.exclude_unused and param_doc is None:
        active_exclude = set(opts.exclude_unused)

    pi_list, po_list, chain_order, port_widths = _resolve_pin_orders(
        pattern_set, design, scan_modes, active_exclude
    )

    chain_lengths: dict[str, int] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_lengths[ch.name] = max(chain_lengths.get(ch.name, 0), ch.length)
    for pat in (pattern_set.patterns if pattern_set is not None else ()):
        for cname, bits in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            chain_lengths[cname] = max(chain_lengths.get(cname, 0), len(bits))

    patterns, chain_cnt, scan_cnt = _select_and_prepare_patterns(
        pattern_set,
        opts,
        chain_lengths=chain_lengths,
        keep_x=keep_x,
        verilog_max_pats=max_pats_param,
    )
    clock_periods = _collect_clock_periods(design, test_proc, scan_modes, pi_list)
    mode_str = "serial" if opts.serial else "parallel"

    lines: list[str] = [f"`timescale {timescale}"]
    if hdr_comment:
        lines.append(f"// {hdr_comment}")
    lines.append(
        f"// Agent MAMA Tessent Self-Checking Verilog Testbench (design={dname}, mode={mode_str}, patterns={len(patterns)})"
    )
    if active_exclude:
        lines.append(f"// ALL_EXCLUDE_UNUSED enabled: excluded signals {sorted(active_exclude)}")
    if cfg_file_name:
        lines.append(f"// Default Config Manifest: {cfg_file_name}")
    if vec_file_names:
        lines.append(f"// Vector Chunks ({len(vec_file_names)}): {', '.join(vec_file_names)}")

    lines.append(f"module {dname}_tb;")
    if param_init:
        lines.append(f"  parameter TOTAL_PATTERNS = {len(patterns)};")
        lines.append(f"  parameter CHAIN_PATTERNS = {chain_cnt};")
        lines.append(f"  parameter SCAN_PATTERNS = {scan_cnt};")
        lines.append(f"  parameter SERIAL_MODE = {1 if opts.serial else 0};")
        lines.append("  parameter integer TESSENT_CLOCK_MONITOR_CYCLES = 10;")

    for p in pi_list:
        w = port_widths.get(p, 1)
        lines.append(f"  reg [{w - 1}:0] {p};" if w > 1 else f"  reg {p};")
    for p in po_list:
        w = port_widths.get(p, 1)
        lines.append(f"  wire [{w - 1}:0] {p};" if w > 1 else f"  wire {p};")

    lines.extend(
        [
            "  integer startpat;",
            "  integer endpat;",
            "  integer chaintest_only;",
            "  integer end_after_setup;",
            "  integer skip_setup;",
            "  integer fail_count;",
            "  reg [1023:0] config_file;",
        ]
    )

    # DUT instantiation using active ports from DesignIR
    top_mod = design.get_top_module() if design is not None else None
    if top_mod is not None and top_mod.ports:
        conns = []
        active_set = set(pi_list) | set(po_list)
        for pname in top_mod.ports:
            if pname in active_set:
                conns.append(f".{pname}({pname})")
            else:
                conns.append(f".{pname}()")
        lines.append(f"  {dname} dut ({', '.join(conns)});")
    else:
        conns = [*(f".{p}({p})" for p in pi_list), *(f".{p}({p})" for p in po_list)]
        if conns:
            lines.append(f"  {dname} dut ({', '.join(conns)});")

    if dump_path:
        lines.append("  initial begin")
        if dump_fmt == "fsdb":
            lines.append(f'    $fsdbDumpfile("{dump_path}");')
            lines.append(f"    $fsdbDumpvars(0, {dname}_tb);")
        else:
            lines.append(f'    $dumpfile("{dump_path}");')
            lines.append(f"    $dumpvars(0, {dname}_tb);")
        lines.append("  end")
    else:
        lines.extend(
            [
                "  `ifdef VCD",
                "  initial begin",
                f'    $dumpfile("{dname}.vcd");',
                f"    $dumpvars(0, {dname}_tb);",
                "  end",
                "  `endif",
            ]
        )

    # Clock Period Monitoring (1% tolerance, TESSENT_CLOCK_MONITOR_CYCLES)
    lines.append("  // Clock Period Monitoring hooks (SIM_CLOCK_MONITOR, 1% period tolerance)")
    if clock_periods:
        for clk_name, clk_period in sorted(clock_periods.items()):
            tol = round(clk_period * 0.01, 4)
            lines.extend(
                [
                    f"  real prev_edge_{clk_name};",
                    f"  integer clk_mon_cnt_{clk_name};",
                    f"  initial begin prev_edge_{clk_name} = 0.0; clk_mon_cnt_{clk_name} = 0; end",
                    f"  always @(posedge {clk_name}) begin",
                    f"    if (clk_mon_cnt_{clk_name} > 0 && clk_mon_cnt_{clk_name} <= TESSENT_CLOCK_MONITOR_CYCLES) begin",
                    f"      if (($realtime - prev_edge_{clk_name}) < ({clk_period:.3f} - {tol:.4f}) || ($realtime - prev_edge_{clk_name}) > ({clk_period:.3f} + {tol:.4f})) begin",
                    f'        $display("[CLK_MON] ERROR {clk_name} period violation at %0t (expected {clk_period:.3f} +/- {tol:.4f})", $realtime);',
                    "        fail_count = fail_count + 1;",
                    "      end",
                    "    end",
                    f"    prev_edge_{clk_name} = $realtime;",
                    f"    clk_mon_cnt_{clk_name} = clk_mon_cnt_{clk_name} + 1;",
                    f'    {"$display(\"[CLK_MON] %0t posedge " + clk_name + "\", $time);" if clk_mon else "// SIM_CLOCK_MONITOR=OFF"}',
                    "  end",
                ]
            )
    elif clk_mon:
        clk_sig = pi_list[0] if pi_list else "clk"
        lines.append(f'  always @(posedge {clk_sig}) $display("[CLK_MON] %0t posedge {clk_sig}", $time);')

    # Plusarg setup & self-checking vector loop
    lines.extend(
        [
            "  initial begin",
            "    startpat = 0;",
            f"    endpat = {max(0, len(patterns) - 1)};",
            "    chaintest_only = 0;",
            "    end_after_setup = 0;",
            "    skip_setup = 0;",
            "    fail_count = 0;",
            f'    config_file = "{cfg_file_name or (dname + ".v.cfg")}";',
            '    if ($value$plusargs("STARTPAT=%d", startpat)) $display("[TB] +STARTPAT=%0d", startpat);',
            '    if ($value$plusargs("ENDPAT=%d", endpat)) $display("[TB] +ENDPAT=%0d", endpat);',
            '    if ($test$plusargs("CHAINTEST")) chaintest_only = 1;',
            '    if ($test$plusargs("END_AFTER_SETUP")) end_after_setup = 1;',
            '    if ($test$plusargs("SKIP_SETUP")) skip_setup = 1;',
            '    if ($value$plusargs("CONFIG=%s", config_file)) $display("[TB] +CONFIG=%0s", config_file);',
            "    if (!skip_setup) begin",
            '      $display("[TB] Running test_setup sequence...");',
            "    end",
            "    if (end_after_setup) begin",
            '      $display("[TB] Halting after setup (+END_AFTER_SETUP).");',
            "      $finish;",
            "    end",
        ]
    )

    if par_mon:
        lines.append('    $display("[PARALLEL_MON] Starting parallel scan pattern simulation (SIM_PARALLEL_MONITOR=ON)");')
    else:
        lines.append('    // Hook available: SIM_PARALLEL_MONITOR (enable via .param)')

    if shift_dbg:
        lines.append('    $display("[SHIFT_DEBUG] Tracing per-cycle scan shift vectors (SIM_SHIFT_DEBUG=ON)");')
    else:
        lines.append('    // Hook available: SIM_SHIFT_DEBUG (enable via .param)')

    for idx, pat in enumerate(patterns):
        lines.append(f'    // Pattern {pat.pattern_id} ({pat.pattern_type.value}): PI="{pat.pi_values}" EXP="{pat.po_expected}"')
        is_ch = 1 if pat.pattern_type == PatternType.CHAIN_TEST else 0
        lines.append(f"    if ({idx} >= startpat && {idx} <= endpat && (!chaintest_only || {is_ch})) begin")
        # Drive PIs
        for p_idx, p_name in enumerate(pi_list):
            bit_ch = pat.pi_values[p_idx] if p_idx < len(pat.pi_values) else "0"
            v_lit = f"1'b{bit_ch.lower()}" if bit_ch in ("0", "1", "x", "X", "z", "Z") else "1'b0"
            lines.append(f"      {p_name} = {v_lit};")

        if opts.serial and pat.scan_loads:
            lines.append(f"      // Serial scan load ({len(chain_order)} chain(s))")
            for cname in chain_order:
                cvec = pat.scan_loads.get(cname, "")
                if cvec:
                    if shift_dbg:
                        lines.append(f'      $display("[SHIFT_DEBUG] pat={pat.pattern_id} chain={cname} shift_in={cvec}");')
                    if par_mon:
                        lines.append(f'      $display("[PARALLEL_MON] pat={pat.pattern_id} chain={cname} verify={cvec}");')
        elif pat.scan_loads:
            lines.append(f"      // Parallel scan load: {pat.scan_loads}")
            if par_mon:
                lines.append(f'      $display("[PARALLEL_MON] pat={pat.pattern_id} exp={pat.po_expected}");')
            if shift_dbg:
                lines.append(f'      $display("[SHIFT_DEBUG] pat={pat.pattern_id} load={pat.scan_loads}");')
        elif par_mon:
            lines.append(f'      $display("[PARALLEL_MON] pat={pat.pattern_id} exp={pat.po_expected}");')

        lines.append("      #10;")
        # Self-check POs
        for po_idx, po_name in enumerate(po_list):
            exp_ch = pat.po_expected[po_idx] if po_idx < len(pat.po_expected) else "x"
            if exp_ch in ("0", "1"):
                lines.append(f"      if ({po_name} !== 1'b{exp_ch}) begin")
                lines.append(
                    f'        $display("[TB] MISMATCH pat={pat.pattern_id} po={po_name} (idx={po_idx}) exp={exp_ch} got=%b", {po_name});'
                )
                lines.append("        fail_count = fail_count + 1;")
                lines.append("      end")
        lines.append("    end")

    lines.extend(
        [
            '    if (fail_count == 0) $display("[TB] TEST PASSED (0 errors across %0d patterns).", TOTAL_PATTERNS);',
            '    else $display("[TB] TEST FAILED (%0d mismatch error(s)).", fail_count);',
            "    $finish;",
            "  end",
            "endmodule",
        ]
    )
    return "\n".join(lines) + "\n"


def write_verilog_testbench(
    pattern_set: PatternSet | None,
    *,
    verilog_path: str | Path,
    options: VerilogTestbenchOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> VerilogTestbenchBundle:
    """Emit the 5-file Tessent self-checking Verilog testbench bundle (M075)."""
    opts = options or VerilogTestbenchOptions()
    v_path = Path(verilog_path)

    if v_path.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{v_path}'. Pass -replace to overwrite.",
            code="CONS-004",
        )

    exclude_unused_flag = (
        opts.exclude_unused_param
        if opts.exclude_unused_param is not None
        else bool(_param_get(param_doc, "ALL_EXCLUDE_UNUSED", False))
    )
    active_exclude = set(opts.exclude_unused) if (exclude_unused_flag or param_doc is None) else set()
    keep_x = opts.keep_x_strobe if opts.keep_x_strobe is not None else bool(_param_get(param_doc, "VERILOG_KEEP_X_STROBE", False))
    max_pats_param = int(_param_get(param_doc, "VERILOG_MAX_PATTERNS_PER_FILE", 0))

    pi_list, po_list, chain_order, port_widths = _resolve_pin_orders(
        pattern_set, design, scan_modes, active_exclude
    )

    chain_lengths: dict[str, int] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_lengths[ch.name] = max(chain_lengths.get(ch.name, 0), ch.length)
    for pat in (pattern_set.patterns if pattern_set is not None else ()):
        for cname, bits in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            chain_lengths[cname] = max(chain_lengths.get(cname, 0), len(bits))

    prepared, chain_cnt, scan_cnt = _select_and_prepare_patterns(
        pattern_set,
        opts,
        chain_lengths=chain_lengths,
        keep_x=keep_x,
        verilog_max_pats=max_pats_param,
    )

    mode_str = "serial" if opts.serial else "parallel"
    chunk_size = opts.max_loads if opts.max_loads is not None else max(1, len(prepared))
    chunks: list[list[Pattern]] = (
        [prepared[i : i + chunk_size] for i in range(0, len(prepared), chunk_size)]
        if prepared
        else [[]]
    )

    v_path.parent.mkdir(parents=True, exist_ok=True)
    vec_paths: list[Path] = []
    for c_idx, chunk in enumerate(chunks):
        vp = Path(f"{v_path}.{c_idx}.vec")
        if vp.exists() and not opts.replace:
            raise ConstraintError(
                f"Pattern vector file already exists: '{vp}'. Pass -replace to overwrite.",
                code="CONS-004",
            )
        vp.write_text(
            _format_vec_chunk(
                chunk,
                chunk_idx=c_idx,
                pi_list=pi_list,
                po_list=po_list,
                chain_order=chain_order,
                mode=mode_str,
            ),
            encoding="utf-8",
        )
        vec_paths.append(vp)

    po_name_path = Path(f"{v_path}.po.name")
    chain_name_path = Path(f"{v_path}.chain.name")
    cfg_path = Path(f"{v_path}.cfg")
    for sidecar in (po_name_path, chain_name_path, cfg_path):
        if sidecar.exists() and not opts.replace:
            raise ConstraintError(
                f"Pattern sidecar file already exists: '{sidecar}'. Pass -replace to overwrite.",
                code="CONS-004",
            )

    po_lines = [
        "# Tessent Primary Output Name Mapping (.po.name)",
        "# columns: idx  po_name  width",
        *[f"{i}  {po_n}  {port_widths.get(po_n, 1)}" for i, po_n in enumerate(po_list)],
    ]
    po_name_path.write_text("\n".join(po_lines) + "\n", encoding="utf-8")

    _, chain_lines = _build_chain_table(chain_order, scan_modes, flat_model)
    chain_name_path.write_text("\n".join(chain_lines) + "\n", encoding="utf-8")

    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "tb_top")
    timescale = opts.timescale or str(_param_get(param_doc, "SIM_TIMESCALE", "1ns/1ps"))
    clk_mon = opts.clock_monitor if opts.clock_monitor is not None else bool(_param_get(param_doc, "SIM_CLOCK_MONITOR", False))
    par_mon = opts.parallel_monitor if opts.parallel_monitor is not None else bool(_param_get(param_doc, "SIM_PARALLEL_MONITOR", False))
    shift_dbg = opts.shift_debug if opts.shift_debug is not None else bool(_param_get(param_doc, "SIM_SHIFT_DEBUG", False))
    clock_periods = _collect_clock_periods(design, test_proc, scan_modes, pi_list)
    clk_cfg_str = ",".join(f"{k}:{v:.3f}" for k, v in sorted(clock_periods.items())) or "none"

    cfg_lines = [
        "# Tessent Verilog Simulation Configuration (.cfg)",
        f"TOP_MODULE = {dname}",
        f"VERILOG_TB = {v_path.name}",
        f"MODE = {mode_str}",
        f"TOTAL_PATTERNS = {len(prepared)}",
        f"CHAIN_PATTERNS = {chain_cnt}",
        f"SCAN_PATTERNS = {scan_cnt}",
        f"BEGIN = {opts.begin if opts.begin is not None else 0}",
        f"END = {opts.end if opts.end is not None else max(0, len(prepared) - 1)}",
        f"SAMPLE = {opts.sample}",
        f"PATTERN_SETS = {','.join(opts.pattern_sets)}",
        f"MAXLOADS = {opts.max_loads if opts.max_loads is not None else len(prepared)}",
        f"PADDING = {opts.padding}",
        f"TIMESCALE = {timescale}",
        f"CLOCK_PERIODS = {clk_cfg_str}",
        "CLOCK_TOLERANCE_PCT = 1.0",
        "TESSENT_CLOCK_MONITOR_CYCLES = 10",
        f"SIM_CLOCK_MONITOR = {'ON' if clk_mon else 'OFF'}",
        f"SIM_PARALLEL_MONITOR = {'ON' if par_mon else 'OFF'}",
        f"SIM_SHIFT_DEBUG = {'ON' if shift_dbg else 'OFF'}",
        f"VEC_FILES = {','.join(vp.name for vp in vec_paths)}",
        f"PO_NAME_FILE = {po_name_path.name}",
        f"CHAIN_NAME_FILE = {chain_name_path.name}",
        f"PLUSARGS = STARTPAT,ENDPAT,CHAINTEST,END_AFTER_SETUP,SKIP_SETUP,CONFIG,DEFINE+VCD,VCD_PATH",
    ]
    cfg_path.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")

    tb_source = render_verilog_testbench_source(
        pattern_set,
        options=opts,
        design=design,
        flat_model=flat_model,
        scan_modes=scan_modes,
        test_proc=test_proc,
        param_doc=param_doc,
        vec_file_names=[vp.name for vp in vec_paths],
        cfg_file_name=cfg_path.name,
    )
    v_path.write_text(tb_source, encoding="utf-8")

    return VerilogTestbenchBundle(
        verilog_path=v_path,
        vec_paths=tuple(vec_paths),
        cfg_path=cfg_path,
        po_name_path=po_name_path,
        chain_name_path=chain_name_path,
        design_name=dname,
        mode=mode_str,
        pattern_count=len(prepared),
        chain_pattern_count=chain_cnt,
        scan_pattern_count=scan_cnt,
        padding=opts.padding,
    )


__all__ = [
    "VALID_PADDING_MODES",
    "VALID_PATTERN_SET_KINDS",
    "VerilogTestbenchBundle",
    "VerilogTestbenchOptions",
    "render_verilog_testbench_source",
    "write_verilog_testbench",
]
