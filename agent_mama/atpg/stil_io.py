"""Stage I IEEE 1450.0 (1999) & 1450.1 (2005) STIL Writer & Parser (Phase 60, M076).

Emits complete STIL (``Signals``, ``SignalGroups``, ``Timing``, ``ScanStructures``,
``Procedures``, ``MacroDefs``, ``PatternBurst``, ``Pattern``) and provides a
validating round-trip parser (``read_patterns``) verifying signal names,
scan-chain counts/names/lengths, and ``load_unload``/shift bit alignment so
reloaded external patterns fault-simulate to identical coverage.

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.atpg.verilog_tb_writer import (
    VALID_PADDING_MODES,
    VALID_PATTERN_SET_KINDS,
    _collect_clock_periods,
    _normalize_chain_vec,
    _param_get,
    _resolve_pin_orders,
)
from agent_mama.core.models import (
    DesignIR,
    FaultType,
    FlatModel,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
)
from agent_mama.errors import ConstraintError, TessentCommandError

VALID_STIL_VERSIONS: frozenset[str] = frozenset({"1999", "2005"})
_REPEAT_RE = re.compile(r"\\r(\d+)\s*([01xXzZnNpPhHlL])")
_PAT_ANN_RE = re.compile(
    r"PAT\s+id=(-?\d+)\s+type=([a-zA-Z0-9_]+)\s+cycles=(\d+)\s+clocks=([^\s\*]*)"
)
_FAULT_ANN_RE = re.compile(r"FAULT_MODEL=([A-Za-z0-9_]+)\s+MODE=([^\s;]+)")
_FRAME_JSON_ANN_RE = re.compile(r"FRAME_JSON\s+(\{.*\})\s*$")
_FRAME_ANN_RE = re.compile(r"FRAME\s+idx=\d+\s+pi=([^\s]*)\s+po=([^\s\*]*)")
_UNLOAD_ANN_RE = re.compile(r"UNLOAD\s+([^\s=]+)=([^\s\*]*)")


@dataclass(frozen=True, slots=True)
class StilOptions:
    """Configuration options controlling IEEE 1450.0 / 1450.1 STIL export."""

    version: str = "2005"
    serial: bool = False
    begin: int | None = None
    end: int | None = None
    sample: int = 1
    pattern_sets: tuple[str, ...] = ("chain", "scan")
    padding: str = "pad0"
    exclude_unused: tuple[str, ...] = ()
    replace: bool = False
    header_text: str | None = None
    minimal_wfc: bool | None = None
    use_scan_groups: bool | None = None
    exclude_unused_param: bool | None = None

    def __post_init__(self) -> None:
        if self.version not in VALID_STIL_VERSIONS:
            raise TessentCommandError(
                f"Invalid STIL version '{self.version}'; expected '1999' or '2005'.",
                code="CMD-005",
            )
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
        if self.padding not in VALID_PADDING_MODES:
            raise TessentCommandError(
                f"Invalid padding mode '{self.padding}'; expected one of {sorted(VALID_PADDING_MODES)}.",
                code="CMD-005",
            )


@dataclass(frozen=True, slots=True)
class StilSignal:
    """Signal declaration inside STIL ``Signals`` block."""

    name: str
    direction: str  # "In" | "Out" | "InOut" | "Supply"


@dataclass(frozen=True, slots=True)
class StilScanChain:
    """ScanChain metadata parsed from STIL ``ScanStructures``."""

    name: str
    scan_length: int
    scan_in: str = ""
    scan_out: str = ""
    scan_master_clock: str = ""
    scan_cells: tuple[str, ...] = ()


@dataclass(slots=True)
class StilDocument:
    """Parsed IEEE 1450.0 / 1450.1 STIL representation."""

    stil_version: str = "2005"
    title: str = "design"
    fault_type: FaultType = FaultType.SA0
    mode_name: str = "internal"
    signals: list[StilSignal] = field(default_factory=list)
    signal_groups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    timing_periods: dict[str, float] = field(default_factory=dict)
    scan_chains: list[StilScanChain] = field(default_factory=list)
    procedures: list[str] = field(default_factory=list)
    macros: list[str] = field(default_factory=list)
    pattern_bursts: list[str] = field(default_factory=list)
    patterns: list[Pattern] = field(default_factory=list)
    source_file: str | None = None


@dataclass(frozen=True, slots=True)
class StilWriteResult:
    """Output summary returned by ``write_stil_patterns``."""

    stil_path: Path
    stil_version: str
    design_name: str
    pattern_count: int
    chain_count: int

    def format_summary(self) -> str:
        return (
            f"// Note: write_patterns (-stil, version=STIL-{self.stil_version}, "
            f"design={self.design_name}): wrote {self.stil_path.name} "
            f"(patterns={self.pattern_count}, chains={self.chain_count})."
        )


def _select_patterns(
    pattern_set: PatternSet | None,
    options: StilOptions,
    *,
    chain_lengths: Mapping[str, int],
) -> list[Pattern]:
    raw_patterns = list(pattern_set.patterns) if pattern_set is not None else []
    wanted = {k.strip().lower() for k in options.pattern_sets if k.strip()}
    if not wanted or "all" in wanted:
        wanted = set(VALID_PATTERN_SET_KINDS)

    filtered = [
        p
        for p in raw_patterns
        if ((p.pattern_type == PatternType.CHAIN_TEST and "chain" in wanted)
            or (p.pattern_type != PatternType.CHAIN_TEST and "scan" in wanted))
    ]
    b_idx = 0 if options.begin is None else options.begin
    e_idx = (len(filtered) - 1) if options.end is None else min(options.end, len(filtered) - 1)
    sliced = filtered[b_idx : e_idx + 1] if (filtered and b_idx <= e_idx) else []
    if options.sample > 1:
        sliced = [p for i, p in enumerate(sliced) if i % options.sample == 0]

    max_ch_len = max([0, *chain_lengths.values()])
    out: list[Pattern] = []
    for p in sliced:
        loads = {
            cn: _normalize_chain_vec(bits, chain_lengths.get(cn, max_ch_len), options.padding)
            for cn, bits in p.scan_loads.items()
        }
        unloads = {
            cn: _normalize_chain_vec(bits, chain_lengths.get(cn, max_ch_len), options.padding)
            for cn, bits in p.scan_unloads.items()
        }
        out.append(
            Pattern(
                pattern_id=p.pattern_id,
                pattern_type=p.pattern_type,
                pi_values=p.pi_values,
                po_expected=p.po_expected,
                scan_loads=loads,
                scan_unloads=unloads,
                capture_clocks=p.capture_clocks,
                procedure_name=p.procedure_name,
                cycles=p.cycles,
                frames=p.frames,
                comment=p.comment,
            )
        )
    return out


def render_stil_text(
    pattern_set: PatternSet | None,
    *,
    options: StilOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> str:
    """Render complete IEEE 1450.0 (1999) or IEEE 1450.1 (2005) STIL pattern text."""
    opts = options or StilOptions()
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "tb_top")
    header_txt = opts.header_text if opts.header_text is not None else str(_param_get(param_doc, "STIL_HEADER_TEXT", ""))
    minimal_wfc = opts.minimal_wfc if opts.minimal_wfc is not None else bool(_param_get(param_doc, "STIL_MINIMAL_WFC", False))
    use_groups = opts.use_scan_groups if opts.use_scan_groups is not None else bool(_param_get(param_doc, "STIL_USE_SCAN_GROUPS", True))
    exclude_flag = (
        opts.exclude_unused_param
        if opts.exclude_unused_param is not None
        else bool(_param_get(param_doc, "ALL_EXCLUDE_UNUSED", False))
    )
    active_exclude = set(opts.exclude_unused) if (exclude_flag or param_doc is None) else set()

    raw_pi_list, raw_po_list, chain_order, _ = _resolve_pin_orders(pattern_set, design, scan_modes, set())
    pi_list, po_list, _, _ = _resolve_pin_orders(pattern_set, design, scan_modes, active_exclude)

    pi_keep_idx = [i for i, p in enumerate(raw_pi_list) if p not in active_exclude]
    po_keep_idx = [i for i, p in enumerate(raw_po_list) if p not in active_exclude]

    chain_map: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_map.setdefault(ch.name, ch)

    chain_lengths: dict[str, int] = {}
    for cn in chain_order:
        ch_obj = chain_map.get(cn)
        chain_lengths[cn] = ch_obj.length if ch_obj is not None else 0
    for pat in (pattern_set.patterns if pattern_set is not None else ()):
        for cn, bits in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            chain_lengths[cn] = max(chain_lengths.get(cn, 0), len(bits))

    patterns = _select_patterns(pattern_set, opts, chain_lengths=chain_lengths)
    if active_exclude:
        projected: list[Pattern] = []
        for p in patterns:
            pi_v = (
                "".join(p.pi_values[i] for i in pi_keep_idx)
                if len(p.pi_values) == len(raw_pi_list)
                else p.pi_values[: len(pi_list)]
            )
            po_v = (
                "".join(p.po_expected[i] for i in po_keep_idx)
                if len(p.po_expected) == len(raw_po_list)
                else p.po_expected[: len(po_list)]
            )
            projected.append(
                Pattern(
                    pattern_id=p.pattern_id,
                    pattern_type=p.pattern_type,
                    pi_values=pi_v,
                    po_expected=po_v,
                    scan_loads=p.scan_loads,
                    scan_unloads=p.scan_unloads,
                    capture_clocks=p.capture_clocks,
                    procedure_name=p.procedure_name,
                    cycles=p.cycles,
                    frames=p.frames,
                    comment=p.comment,
                )
            )
        patterns = projected
    clock_periods = _collect_clock_periods(design, test_proc, scan_modes, pi_list)
    default_period = next(iter(clock_periods.values()), 100.0)
    fault_lbl = pattern_set.fault_type.value if pattern_set is not None else "SA0"
    mode_lbl = pattern_set.mode_name if pattern_set is not None else (scan_modes[0].name if scan_modes else "internal")

    si_pins = [chain_map[cn].scan_in for cn in chain_order if cn in chain_map]
    so_pins = [chain_map[cn].scan_out for cn in chain_order if cn in chain_map]
    clk_pins = sorted(clock_periods.keys())

    # Header version banner
    lines: list[str] = []
    if opts.version == "2005":
        lines.append("STIL 1.0 { Design P2005.0; }")
    else:
        lines.append("STIL 1.0;")

    lines.extend(
        [
            "Header {",
            f'  Title "{dname} Patterns";',
            '  Source "Agent MAMA Tessent STIL Exporter";',
            "  History {",
            f"    Ann {{* FAULT_MODEL={fault_lbl} MODE={mode_lbl} *}}",
        ]
    )
    if header_txt:
        lines.append(f"    Ann {{* {header_txt} *}}")
    if active_exclude:
        lines.append(f"    Ann {{* ALL_EXCLUDE_UNUSED applied: omitted {sorted(active_exclude)} *}}")
    lines.extend(["  }", "}", ""])

    # Signals
    top_mod = design.get_top_module() if design is not None else None
    lines.append("Signals {")
    for p in pi_list:
        sdir = "InOut" if (top_mod and p in top_mod.ports and top_mod.ports[p].direction.value == "inout") else "In"
        lines.append(f"  {p} {sdir};")
    for p in po_list:
        lines.append(f"  {p} Out;")
    lines.extend(["}", ""])

    # SignalGroups
    lines.extend(
        [
            "SignalGroups {",
            f'  _pi = \'{" + ".join(pi_list)}\';' if pi_list else "  _pi = '';",
            f'  _po = \'{" + ".join(po_list)}\';' if po_list else "  _po = '';",
        ]
    )
    if si_pins:
        lines.append(f'  _si = \'{" + ".join(si_pins)}\';')
    if so_pins:
        lines.append(f'  _so = \'{" + ".join(so_pins)}\';')
    if clk_pins:
        lines.append(f'  _clks = \'{" + ".join(clk_pins)}\';')
    lines.extend(["}", ""])

    # Timing
    wfc_comment = "// STIL_MINIMAL_WFC: {0,1,X,Z,P}" if minimal_wfc else "// Full WFC table"
    lines.extend(
        [
            "Timing {",
            f"  {wfc_comment}",
            "  WaveformTable _default_WFT_ {",
            f"    Period '{int(default_period) if float(default_period).is_integer() else default_period}ns';",
            "    Waveforms {",
        ]
    )
    for cn in clk_pins:
        half = default_period / 2.0
        t1 = int(half) if half.is_integer() else round(half, 3)
        t2 = int(default_period * 0.8) if (default_period * 0.8).is_integer() else round(default_period * 0.8, 3)
        lines.append(f"      {cn} {{ P {{ '0ns' D; '{t1}ns' U; '{t2}ns' D; }} }}")
    if pi_list:
        lines.append("      _pi { 01XZ { '0ns' D/U/X/Z; } }")
    if po_list:
        lines.append("      _po { HLX { '40ns' H/L/X; } }")
    lines.extend(["    }", "  }", "}", ""])

    # ScanStructures
    if use_groups and chain_order:
        lines.append("ScanStructures {")
        n_gates = len(flat_model.gates) if flat_model is not None else 0
        for cn in chain_order:
            ch_obj = chain_map.get(cn)
            slen = max(1, chain_lengths.get(cn, ch_obj.length if ch_obj else 1))
            si_n = ch_obj.scan_in if ch_obj else "si"
            so_n = ch_obj.scan_out if ch_obj else "so"
            clk_n = (ch_obj.clock_domain if ch_obj and ch_obj.clock_domain else (clk_pins[0] if clk_pins else "clk"))
            lines.append(f"  ScanChain {cn} {{")
            lines.append(f"    ScanLength {slen};")
            lines.append(f"    ScanIn {si_n};")
            lines.append(f"    ScanOut {so_n};")
            lines.append(f"    ScanMasterClock {clk_n};")
            if ch_obj is not None and ch_obj.element_gate_ids:
                cell_names: list[str] = []
                for gid in ch_obj.element_gate_ids:
                    if flat_model is not None and 0 <= int(gid) < n_gates:
                        cell_names.append(f'"{flat_model.gates[int(gid)].hier_instance or flat_model.gates[int(gid)].name}"')
                    else:
                        cell_names.append(f'"gate_{gid}"')
                lines.append(f"    ScanCells {{ {' '.join(cell_names)} }}")
            lines.append("  }")
        lines.extend(["}", ""])

    # Procedures & MacroDefs
    lines.append("Procedures {")
    lines.append('  "load_unload" {')
    lines.append("    W _default_WFT_;")
    if clk_pins:
        lines.append(f"    C {{ {clk_pins[0]} = 0; }}")
    if si_pins or so_pins:
        shift_assigns = []
        if si_pins:
            shift_assigns.append("_si = #;")
        if so_pins:
            shift_assigns.append("_so = #;")
        clk_pulse = f" {clk_pins[0]} = P;" if clk_pins else ""
        lines.append(f"    Shift {{ V {{ {' '.join(shift_assigns)}{clk_pulse} }} }}")
    else:
        lines.append("    Shift { V { _pi = #; } }")
    lines.append("  }")
    lines.append('  "capture" {')
    lines.append("    W _default_WFT_;")
    cap_clk = f" {clk_pins[0]} = P;" if clk_pins else ""
    lines.append(f"    V {{ _pi = #;{cap_clk} _po = #; }}")
    lines.append("  }")
    lines.extend(["}", ""])

    lines.append("MacroDefs {")
    lines.append('  "test_setup" {')
    lines.append("    W _default_WFT_;")
    if pi_list:
        init_zeros = "0" * len(pi_list)
        lines.append(f"    V {{ _pi = '{init_zeros}'; }}")
    lines.extend(["  }", "}", ""])

    # PatternBurst & Pattern
    lines.extend(
        [
            'PatternBurst "__burst__" {',
            '  PatList { "__patterns__" {} }',
            "}",
            "",
            'PatternExec {',
            '  Timing "Timing";',
            '  PatternBurst "__burst__";',
            "}",
            "",
            'Pattern "__patterns__" {',
            "  W _default_WFT_;",
            '  Macro "test_setup";',
        ]
    )
    for pat in patterns:
        clks_csv = ",".join(pat.capture_clocks) if pat.capture_clocks else "-"
        lines.append(
            f"  Ann {{* PAT id={pat.pattern_id} type={pat.pattern_type.value} "
            f"cycles={pat.cycles} clocks={clks_csv} *}}"
        )
        if pat.scan_loads or pat.scan_unloads:
            lines.append(f'  "pat_{pat.pattern_id}": Call "load_unload" {{')
            for cn in chain_order:
                ch_obj = chain_map.get(cn)
                si_pin = ch_obj.scan_in if ch_obj else cn
                so_pin = ch_obj.scan_out if ch_obj else f"{cn}_out"
                if cn in pat.scan_loads:
                    lines.append(f"    {si_pin} = '{pat.scan_loads[cn]}';")
                if cn in pat.scan_unloads:
                    lines.append(f"    {so_pin} = '{pat.scan_unloads[cn]}';")
                    lines.append(f"    // UNLOAD {cn}={pat.scan_unloads[cn]}")
            lines.append("  }")
        for fr in pat.frames:
            payload = json.dumps(dict(fr), separators=(",", ":"), sort_keys=True)
            lines.append(f"  Ann {{* FRAME_JSON {payload} *}}")
        clk_assigns = "".join(f" {ck} = P;" for ck in pat.capture_clocks)
        lines.append(f"  V {{ _pi = '{pat.pi_values}';{clk_assigns} _po = '{pat.po_expected}'; }}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_stil_patterns(
    pattern_set: PatternSet | None,
    *,
    stil_path: str | Path,
    options: StilOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> StilWriteResult:
    """Write an IEEE 1450.0 / 1450.1 STIL pattern file and return summary metadata."""
    opts = options or StilOptions()
    dest = Path(stil_path)
    if dest.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CONS-004",
        )
    text = render_stil_text(
        pattern_set,
        options=opts,
        design=design,
        flat_model=flat_model,
        scan_modes=scan_modes,
        test_proc=test_proc,
        param_doc=param_doc,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")

    _, _, chain_order, _ = _resolve_pin_orders(pattern_set, design, scan_modes, set())
    pat_cnt = text.count("Ann {* PAT id=")
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "design")
    return StilWriteResult(
        stil_path=dest,
        stil_version=opts.version,
        design_name=dname,
        pattern_count=pat_cnt,
        chain_count=len(chain_order),
    )


def _expand_stil_vec(raw: str) -> str:
    txt = raw.strip().strip("'\"")
    if not txt:
        return ""
    txt = _REPEAT_RE.sub(lambda m: m.group(2) * int(m.group(1)), txt)
    return re.sub(r"\s+", "", txt)


def _strip_stil_comments_preserving_ann(text: str) -> str:
    # Keep // line comments or /* */ comments out, EXCEPT convert Ann {* ... *} payloads separately
    out = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return out


def _find_matching_brace(text: str, open_pos: int) -> int:
    depth = 0
    in_sq = False
    in_dq = False
    in_ann = False
    i = open_pos
    n = len(text)
    while i < n:
        ch = text[i]
        if in_ann:
            if text.startswith("*}", i):
                in_ann = False
                i += 2
                continue
            i += 1
            continue
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if text.startswith("{*", i):
            in_ann = True
            i += 2
            continue
        if ch == '"':
            in_dq = True
        elif ch == "'":
            in_sq = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise TessentCommandError("Unbalanced '{' block in STIL file.", code="CMD-004")


def _extract_named_blocks(text: str, keyword: str) -> list[tuple[str, str]]:
    """Find top-level blocks matching ``<keyword> [name] { ... }``."""
    results: list[tuple[str, str]] = []
    pat = re.compile(rf"(?m)^\s*{re.escape(keyword)}\b(?:\s+(\"[^\"]*\"|[A-Za-z_][A-Za-z0-9_$\[\].]*))?\s*\{{")
    pos = 0
    while pos < len(text):
        m = pat.search(text, pos)
        if not m:
            break
        open_idx = m.end() - 1
        close_idx = _find_matching_brace(text, open_idx)
        name = (m.group(1) or "").strip().strip('"')
        results.append((name, text[open_idx + 1 : close_idx]))
        pos = close_idx + 1
    return results


def parse_stil_text(text: str, *, filename: str = "<stil>") -> StilDocument:
    """Parse IEEE 1450.0 (1999) / 1450.1 (2005) STIL text into ``StilDocument``."""
    clean = _strip_stil_comments_preserving_ann(text)
    if "STIL" not in clean:
        raise TessentCommandError(f"Invalid STIL file '{filename}': missing STIL version statement.", code="CMD-004")

    doc = StilDocument(source_file=filename)
    m_ver = re.search(r"(?m)^\s*STIL\s+([0-9.]+)\s*(?:\{([^}]*)\}|;)", clean)
    if m_ver:
        hdr_opts = m_ver.group(2) or ""
        doc.stil_version = "2005" if ("P2005" in hdr_opts or "2005" in hdr_opts) else "1999"

    # Header metadata
    for _, hbody in _extract_named_blocks(clean, "Header"):
        m_title = re.search(r'Title\s+"([^"]+)"', hbody)
        if m_title:
            doc.title = m_title.group(1).replace(" Patterns", "").strip()
        m_fm = _FAULT_ANN_RE.search(hbody)
        if m_fm:
            try:
                doc.fault_type = FaultType(m_fm.group(1))
            except ValueError:
                pass
            doc.mode_name = m_fm.group(2).strip()

    # Signals
    for _, sbody in _extract_named_blocks(clean, "Signals"):
        for raw_line in sbody.splitlines():
            line = re.sub(r"//.*$", "", raw_line).strip()
            if not line or line.startswith("Ann"):
                continue
            for stmt in line.split(";"):
                st = stmt.strip()
                if not st:
                    continue
                parts = st.split()
                if len(parts) >= 2:
                    doc.signals.append(StilSignal(name=parts[0].strip('"'), direction=parts[1]))

    # SignalGroups
    for _, gbody in _extract_named_blocks(clean, "SignalGroups"):
        for gm in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*'([^']*)'\s*;", gbody):
            gname = gm.group(1)
            members = tuple(tok.strip() for tok in gm.group(2).split("+") if tok.strip())
            doc.signal_groups[gname] = members

    # Timing
    for _, tbody in _extract_named_blocks(clean, "Timing"):
        for wm_name, wbody in _extract_named_blocks(tbody, "WaveformTable"):
            mp = re.search(r"Period\s+'([0-9.]+)\s*(ns|ps|us)?'\s*;", wbody)
            if mp:
                doc.timing_periods[wm_name or "_default_WFT_"] = float(mp.group(1))

    # ScanStructures
    for _, ssbody in _extract_named_blocks(clean, "ScanStructures"):
        for cname, cbody in _extract_named_blocks(ssbody, "ScanChain"):
            mlen = re.search(r"ScanLength\s+(\d+)\s*;", cbody)
            msi = re.search(r"ScanIn\s+([^\s;]+)\s*;", cbody)
            mso = re.search(r"ScanOut\s+([^\s;]+)\s*;", cbody)
            mck = re.search(r"ScanMasterClock\s+([^\s;]+)\s*;", cbody)
            cells: list[str] = []
            for _, scbody in _extract_named_blocks(cbody, "ScanCells"):
                cells.extend(tok.strip('"') for tok in scbody.split() if tok.strip('"'))
            doc.scan_chains.append(
                StilScanChain(
                    name=cname or f"chain_{len(doc.scan_chains)}",
                    scan_length=int(mlen.group(1)) if mlen else 0,
                    scan_in=(msi.group(1).strip('"') if msi else ""),
                    scan_out=(mso.group(1).strip('"') if mso else ""),
                    scan_master_clock=(mck.group(1).strip('"') if mck else ""),
                    scan_cells=tuple(cells),
                )
            )

    for _, pbody in _extract_named_blocks(clean, "Procedures"):
        for m_proc in re.finditer(r'(?m)^\s*"([A-Za-z_][A-Za-z0-9_]*)"\s*\{', pbody):
            doc.procedures.append(m_proc.group(1))
    for _, mbody in _extract_named_blocks(clean, "MacroDefs"):
        for m_mac in re.finditer(r'(?m)^\s*"([A-Za-z_][A-Za-z0-9_]*)"\s*\{', mbody):
            doc.macros.append(m_mac.group(1))

    for _, pbbody in _extract_named_blocks(clean, "PatternBurst"):
        doc.pattern_bursts.append(pbbody.strip())

    # Pin -> chain maps for load_unload parsing
    si_to_chain = {sc.scan_in: sc.name for sc in doc.scan_chains if sc.scan_in}
    so_to_chain = {sc.scan_out: sc.name for sc in doc.scan_chains if sc.scan_out}
    chain_names = {sc.name for sc in doc.scan_chains}

    # Parse Pattern blocks
    pi_group_len = len(doc.signal_groups.get("_pi", ()))
    po_group_len = len(doc.signal_groups.get("_po", ()))

    for _, pat_body in _extract_named_blocks(clean, "Pattern"):
        cur_id: int | None = None
        cur_type: PatternType | None = None
        cur_cycles = 1
        cur_clocks: tuple[str, ...] = ()
        cur_loads: dict[str, str] = {}
        cur_unloads: dict[str, str] = {}
        cur_frames: list[dict[str, str]] = []

        idx = 0
        n = len(pat_body)
        while idx < n:
            if pat_body[idx].isspace():
                idx += 1
                continue
            if pat_body.startswith("//", idx):
                nl = pat_body.find("\n", idx)
                line_c = pat_body[idx + 2 : nl if nl != -1 else n].strip()
                mu = _UNLOAD_ANN_RE.search(line_c)
                if mu:
                    cur_unloads[mu.group(1)] = _expand_stil_vec(mu.group(2))
                idx = nl + 1 if nl != -1 else n
                continue
            if pat_body.startswith("Ann", idx):
                m_ann = re.match(r"Ann\s*\{\*(.*?)\*\}", pat_body[idx:], flags=re.DOTALL)
                if m_ann:
                    ann_txt = m_ann.group(1).strip()
                    mp = _PAT_ANN_RE.search(ann_txt)
                    if mp:
                        cur_id = int(mp.group(1))
                        cur_type = PatternType(mp.group(2))
                        cur_cycles = int(mp.group(3))
                        clk_raw = mp.group(4).strip()
                        cur_clocks = tuple(c for c in clk_raw.split(",") if c and c != "-")
                    mfj = _FRAME_JSON_ANN_RE.search(ann_txt)
                    if mfj:
                        cur_frames.append(json.loads(mfj.group(1)))
                    else:
                        mf = _FRAME_ANN_RE.search(ann_txt)
                        if mf:
                            cur_frames.append({"pi": mf.group(1), "po": mf.group(2)})
                    idx += m_ann.end()
                    continue

            # Statement or Call/V block
            m_call = re.match(
                r'(?:"[^"]+"\s*:\s*)?(?:Call|Macro)\s+"([^"]+)"\s*\{',
                pat_body[idx:],
            )
            if m_call:
                bstart = idx + m_call.end() - 1
                bend = _find_matching_brace(pat_body, bstart)
                call_name = m_call.group(1)
                cbody = pat_body[bstart + 1 : bend]
                if "load_unload" in call_name.lower():
                    for am in re.finditer(r'([^\s=;"]+|"[^"]+")\s*=\s*\'([^\']*)\'\s*;', cbody):
                        lhs = am.group(1).strip().strip('"')
                        vec = _expand_stil_vec(am.group(2))
                        if lhs in si_to_chain:
                            cur_loads[si_to_chain[lhs]] = vec
                        elif lhs in so_to_chain:
                            cur_unloads[so_to_chain[lhs]] = vec
                        elif lhs in chain_names:
                            cur_loads[lhs] = vec
                        elif lhs == "_si" and len(doc.scan_chains) == 1:
                            cur_loads[doc.scan_chains[0].name] = vec
                        elif lhs == "_so" and len(doc.scan_chains) == 1:
                            cur_unloads[doc.scan_chains[0].name] = vec
                    chain_len_map = {sc.name: sc.scan_length for sc in doc.scan_chains if sc.scan_length > 0}
                    for cn, svec in (*cur_loads.items(), *cur_unloads.items()):
                        exp_len = chain_len_map.get(cn, 0)
                        if exp_len > 0 and len(svec) != exp_len:
                            raise TessentCommandError(
                                f"STIL load_unload alignment mismatch for chain '{cn}': "
                                f"expected ScanLength={exp_len}, got {len(svec)} bits.",
                                code="CONS-004",
                            )
                idx = bend + 1
                continue

            m_vec = re.match(r'(?:"[^"]+"\s*:\s*)?V\s*\{', pat_body[idx:])
            if m_vec:
                vstart = idx + m_vec.end() - 1
                vend = _find_matching_brace(pat_body, vstart)
                vbody = pat_body[vstart + 1 : vend]
                pi_val = ""
                po_val = ""
                clks_in_v: list[str] = []
                for am in re.finditer(r"([A-Za-z0-9_.\[\]]+)\s*=\s*([^;]+);", vbody):
                    lhs = am.group(1).strip()
                    rhs = am.group(2).strip()
                    if lhs == "_pi":
                        pi_val = _expand_stil_vec(rhs)
                    elif lhs == "_po":
                        po_val = _expand_stil_vec(rhs)
                    elif rhs.strip().upper() == "P":
                        clks_in_v.append(lhs)

                # Validate V vector alignment against declared _pi / _po group sizes
                if pi_val and pi_group_len > 0 and len(pi_val) != pi_group_len:
                    raise TessentCommandError(
                        f"STIL vector _pi length mismatch in '{filename}': expected {pi_group_len}, got {len(pi_val)}.",
                        code="CONS-004",
                    )
                if po_val and po_group_len > 0 and len(po_val) != po_group_len:
                    raise TessentCommandError(
                        f"STIL vector _po length mismatch in '{filename}': expected {po_group_len}, got {len(po_val)}.",
                        code="CONS-004",
                    )

                # Validate scan shift vector lengths against ScanStructures ScanLength
                chain_len_map = {sc.name: sc.scan_length for sc in doc.scan_chains if sc.scan_length > 0}
                for cn, svec in (*cur_loads.items(), *cur_unloads.items()):
                    exp_len = chain_len_map.get(cn, 0)
                    if exp_len > 0 and len(svec) != exp_len:
                        raise TessentCommandError(
                            f"STIL load_unload alignment mismatch for chain '{cn}': "
                            f"expected ScanLength={exp_len}, got {len(svec)} bits.",
                            code="CONS-004",
                        )

                inferred_type = cur_type
                if inferred_type is None:
                    inferred_type = PatternType.BASIC_SCAN if (cur_loads or cur_unloads) else PatternType.CHAIN_TEST
                pat_id = cur_id if cur_id is not None else len(doc.patterns)
                cap_clks = cur_clocks or tuple(clks_in_v)
                doc.patterns.append(
                    Pattern(
                        pattern_id=pat_id,
                        pattern_type=inferred_type,
                        pi_values=pi_val,
                        po_expected=po_val,
                        scan_loads=dict(cur_loads),
                        scan_unloads=dict(cur_unloads),
                        capture_clocks=cap_clks,
                        cycles=cur_cycles,
                        frames=tuple(dict(fr) for fr in cur_frames),
                    )
                )
                cur_id = None
                cur_type = None
                cur_cycles = 1
                cur_clocks = ()
                cur_loads = {}
                cur_unloads = {}
                cur_frames = []
                idx = vend + 1
                continue

            # Advance past single statements like `W _default_WFT_;` or `Macro "test_setup";`
            semi = pat_body.find(";", idx)
            if semi != -1:
                idx = semi + 1
            else:
                idx += 1

    return doc


def read_stil_patterns(
    stil_path: str | Path,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> tuple[PatternSet, StilDocument]:
    """Read, validate, and reconstruct a ``PatternSet`` from an IEEE 1450 STIL file."""
    src = Path(stil_path)
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")

    doc = parse_stil_text(src.read_text(encoding="utf-8"), filename=str(src))

    # Validate signal names/directions against DesignIR
    top_mod = design.get_top_module() if design is not None else None
    if top_mod is not None and doc.signals and not ignore_errors:
        for sig in doc.signals:
            base_name = sig.name.split("[", 1)[0]
            pdef = top_mod.ports.get(sig.name) or top_mod.ports.get(base_name)
            if pdef is None:
                raise TessentCommandError(
                    f"STIL signal '{sig.name}' does not exist in module '{top_mod.name}'.",
                    code="CMD-004",
                )
            d_low = sig.direction.lower()
            p_dir = pdef.direction.value
            if d_low == "in" and p_dir == "output":
                raise TessentCommandError(
                    f"STIL direction mismatch on '{sig.name}': STIL='In', design='{p_dir}'.",
                    code="CONS-004",
                )
            if d_low == "out" and p_dir == "input":
                raise TessentCommandError(
                    f"STIL direction mismatch on '{sig.name}': STIL='Out', design='{p_dir}'.",
                    code="CONS-004",
                )

    # Validate ScanStructures against active ScanMode definitions
    session_chains: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            session_chains.setdefault(ch.name, ch)

    if session_chains and doc.scan_chains and not ignore_errors:
        if len(doc.scan_chains) != len(session_chains):
            raise TessentCommandError(
                f"STIL ScanStructures chain count ({len(doc.scan_chains)}) does not match session ({len(session_chains)}).",
                code="CONS-004",
            )
        for sc in doc.scan_chains:
            ref = session_chains.get(sc.name)
            if ref is None:
                raise TessentCommandError(
                    f"STIL ScanChain '{sc.name}' not found in configured scan modes {sorted(session_chains)}.",
                    code="CONS-004",
                )
            if ref.length > 0 and sc.scan_length != ref.length:
                raise TessentCommandError(
                    f"STIL ScanChain '{sc.name}' ScanLength={sc.scan_length} mismatches design scan length {ref.length}.",
                    code="CONS-004",
                )
            if sc.scan_in and ref.scan_in and sc.scan_in != ref.scan_in:
                raise TessentCommandError(
                    f"STIL ScanChain '{sc.name}' ScanIn='{sc.scan_in}' mismatches '{ref.scan_in}'.",
                    code="CONS-004",
                )
            if sc.scan_out and ref.scan_out and sc.scan_out != ref.scan_out:
                raise TessentCommandError(
                    f"STIL ScanChain '{sc.name}' ScanOut='{sc.scan_out}' mismatches '{ref.scan_out}'.",
                    code="CONS-004",
                )

    # Reconstruct PatternSet preserving pin & chain ordering
    pi_order = doc.signal_groups.get("_pi") or tuple(
        s.name for s in doc.signals if s.direction.lower() in ("in", "inout")
    )
    po_order = doc.signal_groups.get("_po") or tuple(
        s.name for s in doc.signals if s.direction.lower() == "out"
    )
    chain_order = tuple(sc.name for sc in doc.scan_chains) or tuple(session_chains.keys())

    pset = PatternSet(
        name=doc.title or (top_mod.name if top_mod else "design"),
        fault_type=doc.fault_type,
        mode_name=doc.mode_name,
        pi_order=tuple(pi_order),
        po_order=tuple(po_order),
        chain_order=chain_order,
        patterns=list(doc.patterns),
    )
    return pset, doc


__all__ = [
    "StilDocument",
    "StilOptions",
    "StilScanChain",
    "StilSignal",
    "StilWriteResult",
    "VALID_STIL_VERSIONS",
    "parse_stil_text",
    "read_stil_patterns",
    "render_stil_text",
    "write_stil_patterns",
]
