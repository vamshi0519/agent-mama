"""Stage I WGL (Wave Generation Language) Writer & Round-Trip Parser (Phase 61, M077).

Emits WGL (``waveform``, ``signal``, ``timeplate``, ``scanchain``, ``pattern``,
``vector``) in both ``-parallel`` and ``-serial`` (cycle-unrolled shift) forms
and implements validating round-trip parsing via ``read_patterns`` so external
patterns reload and grade cleanly in ``simulate_patterns``.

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

_WGL_META_RE = re.compile(r"FAULT_MODEL=([A-Za-z0-9_]+)\s+MODE=([^\s]+)(?:\s+WGL_MODE=(parallel|serial))?")
_WGL_PAT_RE = re.compile(r"PAT\s+id=(-?\d+)\s+type=([a-zA-Z0-9_]+)\s+cycles=(\d+)\s+clocks=([^\s]*)")
_WGL_FRAME_RE = re.compile(r"FRAME_JSON\s+(\{.*\})\s*$")


@dataclass(frozen=True, slots=True)
class WglOptions:
    """Configuration options controlling WGL pattern generation."""

    serial: bool = False
    begin: int | None = None
    end: int | None = None
    sample: int = 1
    pattern_sets: tuple[str, ...] = ("chain", "scan")
    padding: str = "pad0"
    exclude_unused: tuple[str, ...] = ()
    replace: bool = False
    header_text: str | None = None
    timeunit: str | None = None
    max_cycle_per_pattern: int | None = None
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
        if self.padding not in VALID_PADDING_MODES:
            raise TessentCommandError(
                f"Invalid padding mode '{self.padding}'; expected one of {sorted(VALID_PADDING_MODES)}.",
                code="CMD-005",
            )


@dataclass(frozen=True, slots=True)
class WglSignal:
    """Signal declaration inside WGL ``signal`` section."""

    name: str
    direction: str  # "input" | "output" | "inout"


@dataclass(frozen=True, slots=True)
class WglScanChain:
    """Scan chain metadata parsed from WGL ``scanchain`` statements."""

    name: str
    scan_in: str = ""
    scan_out: str = ""
    cells: tuple[str, ...] = ()
    length: int = 0


@dataclass(slots=True)
class WglDocument:
    """Parsed WGL waveform/pattern IR."""

    waveform_name: str = "design"
    timeunit: str = "1ns"
    wgl_mode: str = "parallel"
    fault_type: FaultType = FaultType.SA0
    mode_name: str = "internal"
    signals: list[WglSignal] = field(default_factory=list)
    timeplates: dict[str, float] = field(default_factory=dict)
    scan_chains: list[WglScanChain] = field(default_factory=list)
    patterns: list[Pattern] = field(default_factory=list)
    total_vector_rows: int = 0
    source_file: str | None = None


@dataclass(frozen=True, slots=True)
class WglWriteResult:
    """Summary returned by ``write_wgl_patterns``."""

    wgl_path: Path
    mode: str
    design_name: str
    pattern_count: int
    vector_count: int
    chain_count: int

    def format_summary(self) -> str:
        return (
            f"// Note: write_patterns (-wgl -{self.mode}, design={self.design_name}): "
            f"wrote {self.wgl_path.name} (patterns={self.pattern_count}, "
            f"vectors={self.vector_count}, chains={self.chain_count})."
        )


def _select_wgl_patterns(
    pattern_set: PatternSet | None,
    options: WglOptions,
    *,
    raw_pi_list: Sequence[str],
    raw_po_list: Sequence[str],
    pi_list: Sequence[str],
    po_list: Sequence[str],
    active_exclude: set[str],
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

    pi_keep = [i for i, p in enumerate(raw_pi_list) if p not in active_exclude]
    po_keep = [i for i, p in enumerate(raw_po_list) if p not in active_exclude]
    max_ch_len = max([0, *chain_lengths.values()])

    out: list[Pattern] = []
    for p in sliced:
        if active_exclude:
            pi_v = "".join(p.pi_values[i] for i in pi_keep) if len(p.pi_values) == len(raw_pi_list) else p.pi_values[: len(pi_list)]
            po_v = "".join(p.po_expected[i] for i in po_keep) if len(p.po_expected) == len(raw_po_list) else p.po_expected[: len(po_list)]
        else:
            pi_v = p.pi_values
            po_v = p.po_expected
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
                pi_values=pi_v,
                po_expected=po_v,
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


def render_wgl_text(
    pattern_set: PatternSet | None,
    *,
    options: WglOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> str:
    """Render complete parallel or serial WGL pattern text."""
    opts = options or WglOptions()
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "tb_top")
    header_txt = opts.header_text if opts.header_text is not None else str(_param_get(param_doc, "WGL_HEADER_TEXT", ""))
    timeunit = opts.timeunit or str(_param_get(param_doc, "WGL_TIMEUNIT", "1ns"))
    max_cyc = (
        opts.max_cycle_per_pattern
        if opts.max_cycle_per_pattern is not None
        else int(_param_get(param_doc, "WGL_MAX_CYCLE_PER_PATTERN", 0))
    )
    exclude_flag = (
        opts.exclude_unused_param
        if opts.exclude_unused_param is not None
        else bool(_param_get(param_doc, "ALL_EXCLUDE_UNUSED", False))
    )
    active_exclude = set(opts.exclude_unused) if (exclude_flag or param_doc is None) else set()

    raw_pi_list, raw_po_list, chain_order, _ = _resolve_pin_orders(pattern_set, design, scan_modes, set())
    pi_list, po_list, _, _ = _resolve_pin_orders(pattern_set, design, scan_modes, active_exclude)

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

    patterns = _select_wgl_patterns(
        pattern_set,
        opts,
        raw_pi_list=raw_pi_list,
        raw_po_list=raw_po_list,
        pi_list=pi_list,
        po_list=po_list,
        active_exclude=active_exclude,
        chain_lengths=chain_lengths,
    )
    clock_periods = _collect_clock_periods(design, test_proc, scan_modes, pi_list)
    default_period = next(iter(clock_periods.values()), 100.0)
    fault_lbl = pattern_set.fault_type.value if pattern_set is not None else "SA0"
    mode_lbl = pattern_set.mode_name if pattern_set is not None else (scan_modes[0].name if scan_modes else "internal")
    wgl_mode = "serial" if opts.serial else "parallel"

    lines: list[str] = [f"waveform {dname} ;"]
    if header_txt:
        lines.append(f"# {header_txt}")
    lines.append(f"# FAULT_MODEL={fault_lbl} MODE={mode_lbl} WGL_MODE={wgl_mode}")
    if active_exclude:
        lines.append(f"# ALL_EXCLUDE_UNUSED: excluded {sorted(active_exclude)}")
    lines.append(f"timeunit {timeunit} ;")

    # Signal declarations
    top_mod = design.get_top_module() if design is not None else None
    all_sigs: list[tuple[str, str]] = []
    for p in pi_list:
        sdir = "inout" if (top_mod and p in top_mod.ports and top_mod.ports[p].direction.value == "inout") else "input"
        all_sigs.append((p, sdir))
    for p in po_list:
        all_sigs.append((p, "output"))

    lines.append("signal")
    if all_sigs:
        for idx, (sn, sdir) in enumerate(all_sigs):
            sep = ";" if idx == len(all_sigs) - 1 else ","
            lines.append(f"  {sn} : {sdir}{sep}")
    else:
        lines.append("  ;")

    # Timeplates
    p_fmt = int(default_period) if float(default_period).is_integer() else default_period
    t_mid = int(default_period / 2) if float(default_period / 2).is_integer() else round(default_period / 2, 3)
    t_end = int(default_period * 0.8) if float(default_period * 0.8).is_integer() else round(default_period * 0.8, 3)
    lines.append(f"timeplate tp_default period {p_fmt}ns ;")
    if clock_periods:
        for ck in sorted(clock_periods):
            lines.append(f"  {ck} := input [ 0ns : D , {t_mid}ns : U , {t_end}ns : D ];")
    lines.append(f"timeplate tp_shift period {p_fmt}ns ;")

    # Scan chains
    n_gates = len(flat_model.gates) if flat_model is not None else 0
    for cn in chain_order:
        ch_obj = chain_map.get(cn)
        if ch_obj is not None:
            cells: list[str] = []
            for gid in ch_obj.element_gate_ids:
                if flat_model is not None and 0 <= int(gid) < n_gates:
                    cells.append(flat_model.gates[int(gid)].hier_instance or flat_model.gates[int(gid)].name)
                else:
                    cells.append(f"cell_{gid}")
            if not cells:
                c_len = max(1, chain_lengths.get(cn, 1))
                cells = [f"{cn}_c{i}" for i in range(c_len)]
            members = [ch_obj.scan_in, *cells, ch_obj.scan_out]
            lines.append(f"scanchain {cn} [ {' , '.join(members)} ] ;")
        else:
            c_len = max(1, chain_lengths.get(cn, 1))
            cells = [f"{cn}_c{i}" for i in range(c_len)]
            lines.append(f"scanchain {cn} [ si , {' , '.join(cells)} , so ] ;")

    if max_cyc > 0:
        lines.append(f"# WGL_MAX_CYCLE_PER_PATTERN = {max_cyc}")

    # Pin index lookup for serial cycle unrolling
    pi_idx_map = {p: i for i, p in enumerate(pi_list)}
    po_idx_map = {p: i for i, p in enumerate(po_list)}

    def _find_pi_idx(sig_name: str) -> int | None:
        if sig_name in pi_idx_map:
            return pi_idx_map[sig_name]
        base = sig_name.split("[", 1)[0]
        for k, idx in pi_idx_map.items():
            if k.split("[", 1)[0] == base:
                return idx
        return None

    def _find_po_idx(sig_name: str) -> int | None:
        if sig_name in po_idx_map:
            return po_idx_map[sig_name]
        base = sig_name.split("[", 1)[0]
        for k, idx in po_idx_map.items():
            if k.split("[", 1)[0] == base:
                return idx
        return None

    lines.append(f"pattern {dname}_pat ({len(patterns)} vectors) ;")
    for pat in patterns:
        clks_csv = ",".join(pat.capture_clocks) if pat.capture_clocks else "-"
        lines.append(f"  # PAT id={pat.pattern_id} type={pat.pattern_type.value} cycles={pat.cycles} clocks={clks_csv}")
        for fr in pat.frames:
            payload = json.dumps(dict(fr), separators=(",", ":"), sort_keys=True)
            lines.append(f"  # FRAME_JSON {payload}")

        if opts.serial and (pat.scan_loads or pat.scan_unloads):
            # Unroll each chain across shift_cycles
            max_shift = max(
                [0]
                + [len(v) for v in pat.scan_loads.values()]
                + [len(v) for v in pat.scan_unloads.values()]
            )
            lines.append(f"  # BEGIN_SERIAL_SHIFT pat={pat.pattern_id} len={max_shift}")
            base_pi = list(pat.pi_values.ljust(len(pi_list), "0")[: len(pi_list)])
            # Assert scan_enable=1 and pulse scan clocks on shift cycles
            se_indices = set()
            clk_indices = set()
            for cn in chain_order:
                ch_obj = chain_map.get(cn)
                if ch_obj and ch_obj.scan_enable:
                    idx_se = _find_pi_idx(ch_obj.scan_enable)
                    if idx_se is not None:
                        se_indices.add(idx_se)
                if ch_obj and ch_obj.clock_domain:
                    idx_ck = _find_pi_idx(ch_obj.clock_domain)
                    if idx_ck is not None:
                        clk_indices.add(idx_ck)
            for ck in clock_periods:
                idx_ck = _find_pi_idx(ck)
                if idx_ck is not None:
                    clk_indices.add(idx_ck)

            for cyc in range(max_shift):
                sh_pi = list(base_pi)
                sh_po = ["X"] * len(po_list)
                for idx_se in se_indices:
                    sh_pi[idx_se] = "1"
                for idx_ck in clk_indices:
                    sh_pi[idx_ck] = "P"
                for cn in chain_order:
                    ch_obj = chain_map.get(cn)
                    si_pin = ch_obj.scan_in if ch_obj else "si"
                    so_pin = ch_obj.scan_out if ch_obj else "so"
                    si_i = _find_pi_idx(si_pin)
                    so_i = _find_po_idx(so_pin)
                    l_vec = pat.scan_loads.get(cn, "")
                    u_vec = pat.scan_unloads.get(cn, "")
                    if si_i is not None and cyc < len(l_vec):
                        sh_pi[si_i] = l_vec[cyc]
                    if so_i is not None and cyc < len(u_vec):
                        sh_po[so_i] = u_vec[cyc]
                lines.append(f'  vector (tp_shift) := [ "{"".join(sh_pi)}" , "{"".join(sh_po)}" ] ; # shift={cyc}')
            lines.append(f"  # END_SERIAL_SHIFT pat={pat.pattern_id}")
        else:
            for cn in chain_order:
                if cn in pat.scan_loads or cn in pat.scan_unloads:
                    lb = pat.scan_loads.get(cn, "")
                    ub = pat.scan_unloads.get(cn, "")
                    lines.append(f'  scanstate {cn} [ load="{lb}" , unload="{ub}" ] ;')

        lines.append(f'  vector (tp_default) := [ "{pat.pi_values}" , "{pat.po_expected}" ] ;')

    lines.append("end ;")
    return "\n".join(lines) + "\n"


def write_wgl_patterns(
    pattern_set: PatternSet | None,
    *,
    wgl_path: str | Path,
    options: WglOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> WglWriteResult:
    """Write a WGL pattern file in ``-parallel`` or ``-serial`` mode and return summary."""
    opts = options or WglOptions()
    dest = Path(wgl_path)
    if dest.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CONS-004",
        )
    text = render_wgl_text(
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
    pat_cnt = len(re.findall(r"(?m)^\s*#\s*PAT\s+id=", text))
    vec_cnt = len(re.findall(r"(?m)^\s*vector\s*\(", text))
    if pat_cnt == 0:
        pat_cnt = vec_cnt
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "design")
    return WglWriteResult(
        wgl_path=dest,
        mode="serial" if opts.serial else "parallel",
        design_name=dname,
        pattern_count=pat_cnt,
        vector_count=vec_cnt,
        chain_count=len(chain_order),
    )


def parse_wgl_text(text: str, *, filename: str = "<wgl>") -> WglDocument:
    """Parse WGL text (parallel or serial) into a validated ``WglDocument``."""
    m_wf = re.search(r"(?m)^\s*waveform\s+([^\s;]+)\s*;", text)
    if not m_wf:
        raise TessentCommandError(f"Invalid WGL file '{filename}': missing 'waveform' declaration.", code="CMD-004")

    doc = WglDocument(waveform_name=m_wf.group(1), source_file=filename)

    m_meta = _WGL_META_RE.search(text)
    if m_meta:
        try:
            doc.fault_type = FaultType(m_meta.group(1))
        except ValueError:
            pass
        doc.mode_name = m_meta.group(2)
        if m_meta.group(3):
            doc.wgl_mode = m_meta.group(3)

    m_tu = re.search(r"(?m)^\s*timeunit\s+([^\s;]+)\s*;", text)
    if m_tu:
        doc.timeunit = m_tu.group(1)

    # Parse `signal` block up to `;`
    m_sig_blk = re.search(r"(?ms)^\s*signal\b(.*?);", text)
    if m_sig_blk:
        for entry in m_sig_blk.group(1).split(","):
            ent = entry.strip()
            if not ent or ":" not in ent:
                continue
            sname, sdir = ent.split(":", 1)
            doc.signals.append(WglSignal(name=sname.strip(), direction=sdir.strip().lower()))

    # Parse `timeplate` lines
    for tm in re.finditer(r"(?m)^\s*(?:#\s*)?timeplate\s+([^\s]+)\s+period\s+([0-9.]+)", text):
        doc.timeplates[tm.group(1)] = float(tm.group(2))

    # Parse `scanchain` definitions (both `[ si , cell0 , ... , so ]` and `scanchain ch0, ch1 ;`)
    for cm in re.finditer(r"(?m)^\s*scanchain\s+([A-Za-z0-9_.\[\]]+)\s*\[(.*)\]\s*;", text):
        cname = cm.group(1).strip()
        toks = [t.strip() for t in cm.group(2).split(",") if t.strip()]
        if len(toks) >= 2:
            si_pin = toks[0]
            so_pin = toks[-1]
            cells = tuple(toks[1:-1])
            doc.scan_chains.append(
                WglScanChain(
                    name=cname,
                    scan_in=si_pin,
                    scan_out=so_pin,
                    cells=cells,
                    length=len(cells),
                )
            )
    if not doc.scan_chains:
        m_simple_ch = re.search(r"(?m)^\s*scanchain\s+([^\[;]+)\s*;", text)
        if m_simple_ch:
            for cname in m_simple_ch.group(1).split(","):
                cn = cname.strip()
                if cn:
                    doc.scan_chains.append(WglScanChain(name=cn))

    input_sigs = [s.name for s in doc.signals if s.direction in ("input", "inout")]
    output_sigs = [s.name for s in doc.signals if s.direction == "output"]
    n_in = len(input_sigs)
    n_out = len(output_sigs)

    def _sig_idx(sigs: Sequence[str], target: str) -> int | None:
        if not target:
            return None
        if target in sigs:
            return sigs.index(target)
        base = target.split("[", 1)[0]
        for i, sn in enumerate(sigs):
            if sn.split("[", 1)[0] == base:
                return i
        return None

    chain_len_map = {sc.name: sc.length for sc in doc.scan_chains if sc.length > 0}
    chain_pin_idx = [
        (sc.name, _sig_idx(input_sigs, sc.scan_in), _sig_idx(output_sigs, sc.scan_out))
        for sc in doc.scan_chains
    ]

    # Parse pattern body lines
    cur_id: int | None = None
    cur_type: PatternType | None = None
    cur_cycles = 1
    cur_clocks: tuple[str, ...] = ()
    cur_loads: dict[str, str] = {}
    cur_unloads: dict[str, str] = {}
    cur_frames: list[dict[str, Any]] = []
    in_serial_shift = False
    serial_loads: dict[str, list[str]] = {}
    serial_unloads: dict[str, list[str]] = {}

    m_pat_hdr = re.search(r"(?m)^\s*pattern\b.*?;\s*$", text)
    body_text = text[m_pat_hdr.end() :] if m_pat_hdr else text

    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "end ;" or line == "end;":
            break

        if line.startswith("#"):
            mp = _WGL_PAT_RE.search(line)
            if mp:
                cur_id = int(mp.group(1))
                cur_type = PatternType(mp.group(2))
                cur_cycles = int(mp.group(3))
                ck_raw = mp.group(4).strip()
                cur_clocks = tuple(c for c in ck_raw.split(",") if c and c != "-")
                continue
            mf = _WGL_FRAME_RE.search(line)
            if mf:
                cur_frames.append(json.loads(mf.group(1)))
                continue
            if "BEGIN_SERIAL_SHIFT" in line:
                in_serial_shift = True
                serial_loads = {sc.name: [] for sc in doc.scan_chains}
                serial_unloads = {sc.name: [] for sc in doc.scan_chains}
                continue
            if "END_SERIAL_SHIFT" in line:
                in_serial_shift = False
                for cname, bits in serial_loads.items():
                    if bits:
                        val = "".join(bits)
                        exp_l = chain_len_map.get(cname, 0)
                        if exp_l > 0 and len(val) != exp_l:
                            raise TessentCommandError(
                                f"WGL serial shift alignment mismatch on chain '{cname}': "
                                f"expected {exp_l} bits, got {len(val)}.",
                                code="CONS-004",
                            )
                        cur_loads[cname] = val
                for cname, bits in serial_unloads.items():
                    val = "".join(bits)
                    if val and any(ch in ("0", "1") for ch in val):
                        exp_l = chain_len_map.get(cname, 0)
                        if exp_l > 0 and len(val) != exp_l:
                            raise TessentCommandError(
                                f"WGL serial unload alignment mismatch on chain '{cname}': "
                                f"expected {exp_l} bits, got {len(val)}.",
                                code="CONS-004",
                            )
                        cur_unloads[cname] = val
                continue
            continue

        m_ss = re.match(r'^scanstate\s+([A-Za-z0-9_.\[\]]+)\s*\[\s*load="([^"]*)"\s*,\s*unload="([^"]*)"\s*\]\s*;', line)
        if m_ss:
            cn = m_ss.group(1)
            lb = m_ss.group(2)
            ub = m_ss.group(3)
            exp_l = chain_len_map.get(cn, 0)
            if lb:
                if exp_l > 0 and len(lb) != exp_l:
                    raise TessentCommandError(
                        f"WGL scanstate load mismatch on '{cn}': expected {exp_l}, got {len(lb)}.",
                        code="CONS-004",
                    )
                cur_loads[cn] = lb
            if ub:
                if exp_l > 0 and len(ub) != exp_l:
                    raise TessentCommandError(
                        f"WGL scanstate unload mismatch on '{cn}': expected {exp_l}, got {len(ub)}.",
                        code="CONS-004",
                    )
                cur_unloads[cn] = ub
            continue

        m_vec = re.match(r'^vector\s*\([^)]*\)\s*:=\s*\[\s*"([^"]*)"\s*,\s*"([^"]*)"\s*\]\s*;', line)
        if m_vec:
            doc.total_vector_rows += 1
            pi_str = m_vec.group(1)
            po_str = m_vec.group(2)
            if pi_str and n_in > 0 and len(pi_str) != n_in:
                raise TessentCommandError(
                    f"WGL vector input width mismatch in '{filename}': expected {n_in}, got {len(pi_str)}.",
                    code="CONS-004",
                )
            if po_str and n_out > 0 and len(po_str) != n_out:
                raise TessentCommandError(
                    f"WGL vector output width mismatch in '{filename}': expected {n_out}, got {len(po_str)}.",
                    code="CONS-004",
                )

            if in_serial_shift:
                for cname, si_i, so_i in chain_pin_idx:
                    if si_i is not None and si_i < len(pi_str):
                        serial_loads.setdefault(cname, []).append(pi_str[si_i])
                    if so_i is not None and so_i < len(po_str):
                        serial_unloads.setdefault(cname, []).append(po_str[so_i])
                continue

            inferred_type = cur_type
            if inferred_type is None:
                inferred_type = PatternType.BASIC_SCAN if (cur_loads or cur_unloads) else PatternType.CHAIN_TEST
            pid = cur_id if cur_id is not None else len(doc.patterns)
            doc.patterns.append(
                Pattern(
                    pattern_id=pid,
                    pattern_type=inferred_type,
                    pi_values=pi_str,
                    po_expected=po_str,
                    scan_loads=dict(cur_loads),
                    scan_unloads=dict(cur_unloads),
                    capture_clocks=cur_clocks,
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

    return doc


def read_wgl_patterns(
    wgl_path: str | Path,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> tuple[PatternSet, WglDocument]:
    """Read, validate, and reconstruct a ``PatternSet`` from a WGL file."""
    src = Path(wgl_path)
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")

    doc = parse_wgl_text(src.read_text(encoding="utf-8"), filename=str(src))

    top_mod = design.get_top_module() if design is not None else None
    if top_mod is not None and doc.signals and not ignore_errors:
        for sig in doc.signals:
            base_name = sig.name.split("[", 1)[0]
            pdef = top_mod.ports.get(sig.name) or top_mod.ports.get(base_name)
            if pdef is None:
                raise TessentCommandError(
                    f"WGL signal '{sig.name}' does not exist in module '{top_mod.name}'.",
                    code="CMD-004",
                )
            p_dir = pdef.direction.value
            if sig.direction == "input" and p_dir == "output":
                raise TessentCommandError(
                    f"WGL direction mismatch on '{sig.name}': WGL='input', design='{p_dir}'.",
                    code="CONS-004",
                )
            if sig.direction == "output" and p_dir == "input":
                raise TessentCommandError(
                    f"WGL direction mismatch on '{sig.name}': WGL='output', design='{p_dir}'.",
                    code="CONS-004",
                )

    session_chains: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            session_chains.setdefault(ch.name, ch)

    if session_chains and doc.scan_chains and not ignore_errors:
        if len(doc.scan_chains) != len(session_chains):
            raise TessentCommandError(
                f"WGL scanchain count ({len(doc.scan_chains)}) does not match session ({len(session_chains)}).",
                code="CONS-004",
            )
        for sc in doc.scan_chains:
            ref = session_chains.get(sc.name)
            if ref is None:
                raise TessentCommandError(
                    f"WGL scanchain '{sc.name}' not found in configured scan modes {sorted(session_chains)}.",
                    code="CONS-004",
                )
            if ref.length > 0 and sc.length > 0 and sc.length != ref.length:
                raise TessentCommandError(
                    f"WGL scanchain '{sc.name}' length={sc.length} mismatches design scan length {ref.length}.",
                    code="CONS-004",
                )

    pi_order = tuple(s.name for s in doc.signals if s.direction in ("input", "inout"))
    po_order = tuple(s.name for s in doc.signals if s.direction == "output")
    chain_order = tuple(sc.name for sc in doc.scan_chains) or tuple(session_chains.keys())

    pset = PatternSet(
        name=doc.waveform_name or (top_mod.name if top_mod else "design"),
        fault_type=doc.fault_type,
        mode_name=doc.mode_name,
        pi_order=pi_order,
        po_order=po_order,
        chain_order=chain_order,
        patterns=list(doc.patterns),
    )
    return pset, doc


__all__ = [
    "WglDocument",
    "WglOptions",
    "WglScanChain",
    "WglSignal",
    "WglWriteResult",
    "parse_wgl_text",
    "read_wgl_patterns",
    "render_wgl_text",
    "write_wgl_patterns",
]
