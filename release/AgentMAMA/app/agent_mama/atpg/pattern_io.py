"""Stage I ASCII (.pat), Compact Binary & PatDB (.patdb) Writers & Parsers (Phase 62, M078).

Implements three Tessent pattern serialization formats:
1. **Tessent ASCII (``.pat``)** per Ch. 12 of the Tessent User Manual
   (``Header_Data``, ``Setup_Data``, ``Scan_Cell``, ``Functional_Chain_Test``,
   and ``Scan_Test``).
2. **Compact Binary (``-binary``)** framed with magic ``AMAMAPATBIN\\x01``,
   CRC32 integrity check, and ``zlib`` compression.
3. **Compressed ``.patdb`` Archival Format (``-patdb``)** using ``gzip``-compressed
   JSON natively interoperable with ``TsdbManager`` (``tsdb_outdir/``).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import json
from pathlib import Path
import re
import struct
from typing import Any, Mapping, Sequence
import zlib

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

BINARY_MAGIC: bytes = b"AMAMAPATBIN\x01"
_HEADER_STRUCT = struct.Struct(">12sII")  # magic(12), payload_len(4), crc32(4)


@dataclass(frozen=True, slots=True)
class PatternIoOptions:
    """Filtering, slicing, padding, and output options for ASCII/Binary/PatDB I/O."""

    serial: bool = False
    begin: int | None = None
    end: int | None = None
    sample: int = 1
    pattern_sets: tuple[str, ...] = ("chain", "scan")
    padding: str = "pad0"
    exclude_unused: tuple[str, ...] = ()
    replace: bool = False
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


@dataclass(slots=True)
class AsciiPatDocument:
    """Parsed Tessent ASCII (``.pat``) Ch. 12 document."""

    design_name: str = "design"
    fault_type: FaultType = FaultType.SA0
    mode_name: str = "internal"
    pi_order: tuple[str, ...] = ()
    po_order: tuple[str, ...] = ()
    chain_order: tuple[str, ...] = ()
    clock_periods: dict[str, float] = field(default_factory=dict)
    scan_cells: dict[str, list[tuple[int, str, int, str, str]]] = field(default_factory=dict)
    patterns: list[Pattern] = field(default_factory=list)
    source_file: str | None = None


@dataclass(frozen=True, slots=True)
class PatternIoWriteResult:
    """Summary returned by ASCII, Binary, and PatDB writers (M078)."""

    path: Path
    fmt: str  # "ascii" | "binary" | "patdb"
    design_name: str
    pattern_count: int
    chain_count: int
    byte_size: int

    def format_summary(self) -> str:
        return (
            f"// Note: write_patterns (-{self.fmt}, design={self.design_name}): "
            f"wrote {self.path.name} ({self.byte_size} bytes, patterns={self.pattern_count}, "
            f"chains={self.chain_count})."
        )


def _build_effective_pattern_set(
    pattern_set: PatternSet | None,
    options: PatternIoOptions,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    param_doc: Any = None,
) -> tuple[PatternSet, set[str]]:
    exclude_flag = (
        options.exclude_unused_param
        if options.exclude_unused_param is not None
        else bool(_param_get(param_doc, "ALL_EXCLUDE_UNUSED", False))
    )
    active_exclude = set(options.exclude_unused) if (exclude_flag or param_doc is None) else set()

    raw_pi_list, raw_po_list, chain_order, _ = _resolve_pin_orders(pattern_set, design, scan_modes, set())
    pi_list, po_list, _, _ = _resolve_pin_orders(pattern_set, design, scan_modes, active_exclude)

    chain_lengths: dict[str, int] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_lengths[ch.name] = max(chain_lengths.get(ch.name, 0), ch.length)
    for pat in (pattern_set.patterns if pattern_set is not None else ()):
        for cn, bits in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            chain_lengths[cn] = max(chain_lengths.get(cn, 0), len(bits))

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

    norm_patterns: list[Pattern] = []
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
        norm_patterns.append(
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

    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "design")
    eff = PatternSet(
        name=dname,
        fault_type=pattern_set.fault_type if pattern_set is not None else FaultType.SA0,
        mode_name=pattern_set.mode_name if pattern_set is not None else (scan_modes[0].name if scan_modes else "internal"),
        pi_order=tuple(pi_list),
        po_order=tuple(po_list),
        chain_order=tuple(chain_order),
        patterns=norm_patterns,
        attributes=dict(pattern_set.attributes) if pattern_set is not None else {},
    )
    return eff, active_exclude


def _validate_loaded_pattern_set(
    pset: PatternSet,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> None:
    if ignore_errors:
        return

    top_mod = design.get_top_module() if design is not None else None
    if top_mod is not None:
        for pname in pset.pi_order:
            base = pname.split("[", 1)[0]
            pdef = top_mod.ports.get(pname) or top_mod.ports.get(base)
            if pdef is None:
                raise TessentCommandError(
                    f"Pattern input signal '{pname}' does not exist in module '{top_mod.name}'.",
                    code="CMD-004",
                )
            if pdef.direction.value == "output":
                raise TessentCommandError(
                    f"Pattern signal '{pname}' direction mismatch (expected input/inout, got output).",
                    code="CONS-004",
                )
        for pname in pset.po_order:
            base = pname.split("[", 1)[0]
            pdef = top_mod.ports.get(pname) or top_mod.ports.get(base)
            if pdef is None:
                raise TessentCommandError(
                    f"Pattern output signal '{pname}' does not exist in module '{top_mod.name}'.",
                    code="CMD-004",
                )
            if pdef.direction.value == "input":
                raise TessentCommandError(
                    f"Pattern signal '{pname}' direction mismatch (expected output, got input).",
                    code="CONS-004",
                )

    session_chains: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            session_chains.setdefault(ch.name, ch)

    if session_chains and pset.chain_order:
        if len(pset.chain_order) != len(session_chains):
            raise TessentCommandError(
                f"Pattern chain count ({len(pset.chain_order)}) does not match session ({len(session_chains)}).",
                code="CONS-004",
            )
        for cname in pset.chain_order:
            if cname not in session_chains:
                raise TessentCommandError(
                    f"Pattern chain '{cname}' not found in configured scan modes {sorted(session_chains)}.",
                    code="CONS-004",
                )

    n_pi = len(pset.pi_order)
    n_po = len(pset.po_order)
    for pat in pset.patterns:
        if pat.pi_values and n_pi > 0 and len(pat.pi_values) != n_pi:
            raise TessentCommandError(
                f"Pattern #{pat.pattern_id} PI length {len(pat.pi_values)} != PI_Order length {n_pi}.",
                code="CONS-004",
            )
        if pat.po_expected and n_po > 0 and len(pat.po_expected) != n_po:
            raise TessentCommandError(
                f"Pattern #{pat.pattern_id} PO length {len(pat.po_expected)} != PO_Order length {n_po}.",
                code="CONS-004",
            )
        for cn, vec in (*pat.scan_loads.items(), *pat.scan_unloads.items()):
            ref = session_chains.get(cn)
            if ref is not None and ref.length > 0 and len(vec) != ref.length:
                raise TessentCommandError(
                    f"Pattern #{pat.pattern_id} chain '{cn}' length {len(vec)} != {ref.length}.",
                    code="CONS-004",
                )


# =============================================================================
# 1. Tessent ASCII (.pat) Format Writer & Parser (User Manual Ch. 12)
# =============================================================================


def render_ascii_pat_text(
    pattern_set: PatternSet | None,
    *,
    options: PatternIoOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> str:
    """Render Tessent Ch. 12 ASCII ``.pat`` text."""
    opts = options or PatternIoOptions()
    eff, active_exclude = _build_effective_pattern_set(
        pattern_set, opts, design=design, scan_modes=scan_modes, param_doc=param_doc
    )
    clock_periods = _collect_clock_periods(design, test_proc, scan_modes, eff.pi_order)
    chain_map: dict[str, ScanChain] = {}
    for sm in scan_modes:
        for ch in sm.chains:
            chain_map.setdefault(ch.name, ch)

    lines: list[str] = [
        f"// Agent MAMA Tessent ASCII Pattern File (Ch. 12): {eff.name}",
    ]
    if active_exclude:
        lines.append(f"// ALL_EXCLUDE_UNUSED excluded: {sorted(active_exclude)}")
    lines.extend(
        [
            "Header_Data {",
            f'  Design "{eff.name}" ;',
            f"  Fault_Model {eff.fault_type.value} ;",
            f'  Mode "{eff.mode_name}" ;',
            f"  Pattern_Count {len(eff.patterns)} ;",
            f"  PI_Order {' '.join(eff.pi_order)} ;",
            f"  PO_Order {' '.join(eff.po_order)} ;",
            f"  Chain_Order {' '.join(eff.chain_order)} ;",
            "}",
            "",
            "Setup_Data {",
        ]
    )
    for cname, per in sorted(clock_periods.items()):
        p_fmt = int(per) if float(per).is_integer() else per
        lines.append(f"  Clock {cname} Period {p_fmt}ns ;")

    n_gates = len(flat_model.gates) if flat_model is not None else 0
    if eff.chain_order:
        lines.append("  Scan_Cell {")
        for cn in eff.chain_order:
            ch_obj = chain_map.get(cn)
            if ch_obj is not None and ch_obj.element_gate_ids:
                for b_idx, gid in enumerate(ch_obj.element_gate_ids):
                    inst_lbl = f"gate_{gid}"
                    if flat_model is not None and 0 <= int(gid) < n_gates:
                        inst_lbl = flat_model.gates[int(gid)].hier_instance or flat_model.gates[int(gid)].name
                    lines.append(
                        f"    {cn} {b_idx} {inst_lbl} {int(gid)} {ch_obj.scan_in} {ch_obj.scan_out} ;"
                    )
            else:
                lines.append(f"    {cn} 0 {cn}_c0 -1 si so ;")
        lines.append("  }")
    lines.extend(["}", ""])

    chain_pats = [p for p in eff.patterns if p.pattern_type == PatternType.CHAIN_TEST]
    scan_pats = [p for p in eff.patterns if p.pattern_type != PatternType.CHAIN_TEST]

    def _append_pat_block(pat: Pattern) -> None:
        clks = ",".join(pat.capture_clocks) if pat.capture_clocks else "-"
        lines.append(f"  Pattern {pat.pattern_id} {{")
        lines.append(f"    Type {pat.pattern_type.value} ;")
        lines.append(f"    Cycles {pat.cycles} ;")
        lines.append(f"    Clocks {clks} ;")
        for cn in eff.chain_order:
            if cn in pat.scan_loads:
                lines.append(f'    Load {cn} "{pat.scan_loads[cn]}" ;')
            if cn in pat.scan_unloads:
                lines.append(f'    Unload {cn} "{pat.scan_unloads[cn]}" ;')
        for fr in pat.frames:
            lines.append(f"    Frame {json.dumps(dict(fr), separators=(',', ':'), sort_keys=True)} ;")
        lines.append(f'    PI "{pat.pi_values}" ;')
        lines.append(f'    PO "{pat.po_expected}" ;')
        lines.append("  }")

    if chain_pats:
        lines.append("Functional_Chain_Test {")
        for p in chain_pats:
            _append_pat_block(p)
        lines.extend(["}", ""])

    if scan_pats:
        lines.append("Scan_Test {")
        for p in scan_pats:
            _append_pat_block(p)
        lines.append("}")

    return "\n".join(lines) + "\n"


def write_ascii_patterns(
    pattern_set: PatternSet | None,
    *,
    ascii_path: str | Path,
    options: PatternIoOptions | None = None,
    design: DesignIR | None = None,
    flat_model: FlatModel | None = None,
    scan_modes: Sequence[ScanMode] = (),
    test_proc: Any = None,
    param_doc: Any = None,
) -> PatternIoWriteResult:
    """Write a Tessent Ch. 12 ASCII ``.pat`` pattern file."""
    opts = options or PatternIoOptions()
    dest = Path(ascii_path)
    if dest.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CONS-004",
        )
    text = render_ascii_pat_text(
        pattern_set,
        options=opts,
        design=design,
        flat_model=flat_model,
        scan_modes=scan_modes,
        test_proc=test_proc,
        param_doc=param_doc,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = text.encode("utf-8")
    dest.write_bytes(raw_bytes)
    eff, _ = _build_effective_pattern_set(pattern_set, opts, design=design, scan_modes=scan_modes, param_doc=param_doc)
    return PatternIoWriteResult(
        path=dest,
        fmt="ascii",
        design_name=eff.name,
        pattern_count=len(eff.patterns),
        chain_count=len(eff.chain_order),
        byte_size=len(raw_bytes),
    )


def parse_ascii_pat_text(text: str, *, filename: str = "<ascii.pat>") -> AsciiPatDocument:
    """Parse Tessent Ch. 12 ASCII ``.pat`` (or legacy ``# PI:`` comment) text."""
    doc = AsciiPatDocument(source_file=filename)

    if "Header_Data" not in text:
        # Support compact legacy `# PI:` / `# PO:` format as fallback
        if "# ASCII Pattern File" not in text and "# PI:" not in text:
            raise TessentCommandError(f"Invalid ASCII .pat file '{filename}': missing Header_Data.", code="CMD-004")
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("# PI:"):
                doc.pi_order = tuple(s[5:].split())
            elif s.startswith("# PO:"):
                doc.po_order = tuple(s[5:].split())
            elif re.match(r"^\d+:\s*PI=", s):
                m = re.match(r"^(\d+):\s*PI=(\S*)\s+PO=(\S*)", s)
                if m:
                    doc.patterns.append(
                        Pattern(pattern_id=int(m.group(1)), pi_values=m.group(2), po_expected=m.group(3))
                    )
        return doc

    section = ""
    in_scan_cell = False
    cur_pat: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//"):
            continue
        if line == "Header_Data {":
            section = "header"
            continue
        if line == "Setup_Data {":
            section = "setup"
            continue
        if line == "Functional_Chain_Test {":
            section = "chain"
            continue
        if line == "Scan_Test {":
            section = "scan"
            continue
        if line == "Scan_Cell {" and section == "setup":
            in_scan_cell = True
            continue
        if line == "}":
            if in_scan_cell:
                in_scan_cell = False
            elif cur_pat is not None:
                doc.patterns.append(
                    Pattern(
                        pattern_id=cur_pat["id"],
                        pattern_type=cur_pat["type"],
                        pi_values=cur_pat["pi"],
                        po_expected=cur_pat["po"],
                        scan_loads=cur_pat["loads"],
                        scan_unloads=cur_pat["unloads"],
                        capture_clocks=cur_pat["clocks"],
                        cycles=cur_pat["cycles"],
                        frames=tuple(cur_pat["frames"]),
                    )
                )
                cur_pat = None
            else:
                section = ""
            continue

        body = line.rstrip(";").strip()
        if section == "header":
            if body.startswith("Design "):
                doc.design_name = body.split(" ", 1)[1].strip().strip('"')
            elif body.startswith("Fault_Model "):
                doc.fault_type = FaultType(body.split(" ", 1)[1].strip())
            elif body.startswith("Mode "):
                doc.mode_name = body.split(" ", 1)[1].strip().strip('"')
            elif body.startswith("PI_Order "):
                doc.pi_order = tuple(body[9:].split())
            elif body.startswith("PO_Order "):
                doc.po_order = tuple(body[9:].split())
            elif body.startswith("Chain_Order "):
                doc.chain_order = tuple(body[12:].split())
        elif section == "setup":
            if in_scan_cell:
                parts = body.split()
                if len(parts) >= 6:
                    doc.scan_cells.setdefault(parts[0], []).append(
                        (int(parts[1]), parts[2], int(parts[3]), parts[4], parts[5])
                    )
            elif body.startswith("Clock "):
                mc = re.match(r"Clock\s+(\S+)\s+Period\s+([0-9.]+)", body)
                if mc:
                    doc.clock_periods[mc.group(1)] = float(mc.group(2))
        elif section in ("chain", "scan"):
            mp = re.match(r"^Pattern\s+(-?\d+)\s*\{$", line)
            if mp:
                cur_pat = {
                    "id": int(mp.group(1)),
                    "type": PatternType.CHAIN_TEST if section == "chain" else PatternType.BASIC_SCAN,
                    "cycles": 1,
                    "clocks": (),
                    "loads": {},
                    "unloads": {},
                    "frames": [],
                    "pi": "",
                    "po": "",
                }
                continue
            if cur_pat is not None:
                if body.startswith("Type "):
                    cur_pat["type"] = PatternType(body[5:].strip())
                elif body.startswith("Cycles "):
                    cur_pat["cycles"] = int(body[7:].strip())
                elif body.startswith("Clocks "):
                    cr = body[7:].strip()
                    cur_pat["clocks"] = tuple(c for c in cr.split(",") if c and c != "-")
                elif body.startswith("Load "):
                    ml = re.match(r'Load\s+(\S+)\s+"([^"]*)"', body)
                    if ml:
                        cur_pat["loads"][ml.group(1)] = ml.group(2)
                elif body.startswith("Unload "):
                    mu = re.match(r'Unload\s+(\S+)\s+"([^"]*)"', body)
                    if mu:
                        cur_pat["unloads"][mu.group(1)] = mu.group(2)
                elif body.startswith("Frame "):
                    cur_pat["frames"].append(json.loads(body[6:].strip()))
                elif body.startswith("PI "):
                    mpi = re.match(r'PI\s+"([^"]*)"', body)
                    if mpi:
                        cur_pat["pi"] = mpi.group(1)
                elif body.startswith("PO "):
                    mpo = re.match(r'PO\s+"([^"]*)"', body)
                    if mpo:
                        cur_pat["po"] = mpo.group(1)

    return doc


def read_ascii_patterns(
    ascii_path: str | Path,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> tuple[PatternSet, AsciiPatDocument]:
    """Read, validate, and load a Tessent ASCII ``.pat`` file into a ``PatternSet``."""
    src = Path(ascii_path)
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")

    doc = parse_ascii_pat_text(src.read_text(encoding="utf-8"), filename=str(src))
    pset = PatternSet(
        name=doc.design_name,
        fault_type=doc.fault_type,
        mode_name=doc.mode_name,
        pi_order=doc.pi_order,
        po_order=doc.po_order,
        chain_order=doc.chain_order,
        patterns=list(doc.patterns),
    )
    _validate_loaded_pattern_set(pset, design=design, scan_modes=scan_modes, ignore_errors=ignore_errors)
    return pset, doc


# =============================================================================
# 2. Compact Binary Format (-binary)
# =============================================================================


def encode_binary_patterns(pattern_set: PatternSet) -> bytes:
    """Encode a ``PatternSet`` into CRC32-checked zlib-compressed binary bytes."""
    raw_json = json.dumps(pattern_set.to_dict(), separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw_json, level=6)
    crc = zlib.crc32(compressed) & 0xFFFFFFFF
    return _HEADER_STRUCT.pack(BINARY_MAGIC, len(compressed), crc) + compressed


def decode_binary_patterns(payload: bytes, *, filename: str = "<binary>") -> PatternSet:
    """Validate header/CRC32 and decode compact binary pattern bytes."""
    if len(payload) < _HEADER_STRUCT.size:
        raise TessentCommandError(
            f"Corrupt binary pattern file '{filename}': truncated header ({len(payload)} bytes).",
            code="CMD-004",
        )
    magic, comp_len, exp_crc = _HEADER_STRUCT.unpack_from(payload, 0)
    if magic != BINARY_MAGIC:
        raise TessentCommandError(
            f"Invalid binary pattern file '{filename}': unrecognized magic signature.",
            code="CMD-004",
        )
    body = payload[_HEADER_STRUCT.size :]
    if len(body) != comp_len:
        raise TessentCommandError(
            f"Corrupt binary pattern file '{filename}': expected {comp_len} payload bytes, got {len(body)}.",
            code="CMD-004",
        )
    actual_crc = zlib.crc32(body) & 0xFFFFFFFF
    if actual_crc != exp_crc:
        raise TessentCommandError(
            f"Corrupt binary pattern file '{filename}': CRC32 mismatch (0x{actual_crc:08x} != 0x{exp_crc:08x}).",
            code="CMD-004",
        )
    try:
        raw_obj = json.loads(zlib.decompress(body).decode("utf-8"))
        return PatternSet.from_dict(raw_obj)
    except Exception as exc:
        raise TessentCommandError(
            f"Failed to decode binary pattern payload '{filename}': {exc}",
            code="CMD-004",
        ) from exc


def write_binary_patterns(
    pattern_set: PatternSet | None,
    *,
    binary_path: str | Path,
    options: PatternIoOptions | None = None,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    param_doc: Any = None,
) -> PatternIoWriteResult:
    """Write a ``PatternSet`` in compact CRC-verified binary format."""
    opts = options or PatternIoOptions()
    dest = Path(binary_path)
    if dest.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CONS-004",
        )
    eff, _ = _build_effective_pattern_set(pattern_set, opts, design=design, scan_modes=scan_modes, param_doc=param_doc)
    blob = encode_binary_patterns(eff)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    return PatternIoWriteResult(
        path=dest,
        fmt="binary",
        design_name=eff.name,
        pattern_count=len(eff.patterns),
        chain_count=len(eff.chain_order),
        byte_size=len(blob),
    )


def read_binary_patterns(
    binary_path: str | Path,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> PatternSet:
    """Read, CRC-check, validate, and reconstruct a ``PatternSet`` from binary format."""
    src = Path(binary_path)
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")
    pset = decode_binary_patterns(src.read_bytes(), filename=str(src))
    _validate_loaded_pattern_set(pset, design=design, scan_modes=scan_modes, ignore_errors=ignore_errors)
    return pset


# =============================================================================
# 3. Compressed .patdb Archival Format (-patdb, compatible 1:1 with TSDB)
# =============================================================================


def write_patdb_patterns(
    pattern_set: PatternSet | None,
    *,
    patdb_path: str | Path,
    options: PatternIoOptions | None = None,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    param_doc: Any = None,
) -> PatternIoWriteResult:
    """Write a gzip-compressed ``.patdb`` archive interoperable with TSDB."""
    opts = options or PatternIoOptions()
    dest = Path(patdb_path)
    if dest.exists() and not opts.replace:
        raise ConstraintError(
            f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CONS-004",
        )
    eff, _ = _build_effective_pattern_set(pattern_set, opts, design=design, scan_modes=scan_modes, param_doc=param_doc)
    payload = eff.to_dict()
    raw_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gz_bytes)
    return PatternIoWriteResult(
        path=dest,
        fmt="patdb",
        design_name=eff.name,
        pattern_count=len(eff.patterns),
        chain_count=len(eff.chain_order),
        byte_size=len(gz_bytes),
    )


def read_patdb_patterns(
    patdb_path: str | Path,
    *,
    design: DesignIR | None = None,
    scan_modes: Sequence[ScanMode] = (),
    ignore_errors: bool = False,
) -> PatternSet:
    """Read and validate a gzip-compressed ``.patdb`` archive into a ``PatternSet``."""
    src = Path(patdb_path)
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")
    try:
        raw = json.loads(gzip.decompress(src.read_bytes()).decode("utf-8"))
        pset = PatternSet.from_dict(raw)
    except Exception as exc:
        raise TessentCommandError(
            f"Failed to read .patdb archive '{src}': {exc}",
            code="CMD-004",
        ) from exc
    _validate_loaded_pattern_set(pset, design=design, scan_modes=scan_modes, ignore_errors=ignore_errors)
    return pset


__all__ = [
    "AsciiPatDocument",
    "BINARY_MAGIC",
    "PatternIoOptions",
    "PatternIoWriteResult",
    "decode_binary_patterns",
    "encode_binary_patterns",
    "parse_ascii_pat_text",
    "read_ascii_patterns",
    "read_binary_patterns",
    "read_patdb_patterns",
    "render_ascii_pat_text",
    "write_ascii_patterns",
    "write_binary_patterns",
    "write_patdb_patterns",
]
