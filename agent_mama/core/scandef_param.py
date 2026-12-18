"""ScanDEF (``*.scandef``) & Appendix A Parameter File (``*.param``) Engines.

Phase 34 (Stage E Part 6 / Milestones M042, M043, M044) implementation.
Strictly **Layer 1**: depends solely on Python stdlib, Layer 0
(``agent_mama.errors``), and sibling Layer 1 modules (``models``). Must not
import ``dft``, ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.core.models import DesignIR, FlatModel, PatternSet, ScanChain, ScanMode
from agent_mama.errors import ConstraintError, SourceSpan


# =============================================================================
# ScanDEF Models & IEEE/LEF-DEF Escaping (Milestone M042)
# =============================================================================


@dataclass(slots=True)
class ScanDefPinRef:
    """Single scan flop/cell entry inside a ScanDEF FLOATING or ORDERED segment."""

    instance: str
    in_pin: str = "SI"
    out_pin: str = "Q"
    partition: str | None = None
    bits: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance": self.instance,
            "in_pin": self.in_pin,
            "out_pin": self.out_pin,
            "partition": self.partition,
            "bits": self.bits,
        }


@dataclass(slots=True)
class ScanDefChainSpec:
    """IEEE LEF/DEF ``SCANCHAINS`` chain entry."""

    name: str
    start_pin: str
    stop_pin: str
    floating: list[ScanDefPinRef] = field(default_factory=list)
    ordered: list[tuple[ScanDefPinRef, ...]] = field(default_factory=list)
    partition: str | None = None
    maxbits: int | None = None

    def all_instances(self) -> list[str]:
        out: list[str] = [ref.instance for ref in self.floating]
        for grp in self.ordered:
            out.extend(ref.instance for ref in grp)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start_pin": self.start_pin,
            "stop_pin": self.stop_pin,
            "floating": [r.to_dict() for r in self.floating],
            "ordered": [[r.to_dict() for r in grp] for grp in self.ordered],
            "partition": self.partition,
            "maxbits": self.maxbits,
        }


@dataclass(slots=True)
class ScanDefDocument:
    """Complete IEEE/LEF-DEF 5.8 ScanDEF representation."""

    version: str = "5.8"
    design_name: str = "top"
    busbit_chars: str = "[]"
    divider_char: str = "/"
    chains: dict[str, ScanDefChainSpec] = field(default_factory=dict)
    source_file: Path | None = None


def escape_def_ident(name: str, *, divider: str = "/") -> str:
    """Convert Verilog escaped / hierarchical identifiers into IEEE LEF/DEF compliant names."""
    s = name.strip()
    if divider != "/" and "/" in s:
        s = s.replace("/", divider)
    # Strip Verilog backslash-space prefix (e.g. "\u_reg[0] ") into DEF escaped brackets
    if s.startswith("\\") and s.endswith(" "):
        s = s[1:-1]
    elif s.startswith("\\"):
        s = s[1:]
    # Escape bracket characters inside intermediate segments / DEF tokens when not already escaped
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] in "[]":
            out.append(ch)
            out.append(s[i + 1])
            i += 2
            continue
        if ch in "[]":
            out.append("\\" + ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def unescape_def_ident(raw: str) -> str:
    """Restore LEF/DEF escaped identifier back to canonical netlist path."""
    s = raw.strip()
    s = s.replace("\\[", "[").replace("\\]", "]")
    return s


def build_scandef_from_design(
    design: DesignIR | None = None,
    *,
    scan_modes: Mapping[str, ScanMode] | None = None,
    flat_model: FlatModel | None = None,
    order_mode: str = "floating",
    mode_name: str | None = None,
) -> ScanDefDocument:
    """Build an IEEE LEF/DEF 5.8 :class:`ScanDefDocument` from ``DesignIR`` & ``ScanMode`` chains."""
    dname = design.top_module if design is not None else (flat_model.design_name if flat_model else "top")
    doc = ScanDefDocument(design_name=dname)

    hier_attrs: dict[str, dict[str, Any]] = {}
    if design is not None:
        for hp, inst, _ in design.iter_hierarchy():
            hier_attrs[hp] = dict(inst.attributes)

    selected_modes: list[ScanMode] = []
    if scan_modes:
        if mode_name and mode_name in scan_modes:
            selected_modes = [scan_modes[mode_name]]
        else:
            selected_modes = list(scan_modes.values())

    for sm in selected_modes:
        for ch in sm.chains:
            # Resolve chain member instance paths
            inst_paths: list[str] = []
            if flat_model is not None and ch.element_gate_ids:
                for gid in ch.element_gate_ids:
                    if 0 <= int(gid) < len(flat_model.gates):
                        g = flat_model.gates[int(gid)]
                        inst_paths.append(g.hier_instance or g.name)
            if not inst_paths and design is not None:
                matched = [
                    (int(attrs.get("chain_position", idx)), hp)
                    for idx, (hp, attrs) in enumerate(hier_attrs.items())
                    if attrs.get("chain_name") == ch.name
                ]
                matched.sort(key=lambda item: (item[0], item[1]))
                inst_paths = [hp for _, hp in matched]

            chain_partition: str | None = None
            pwr_parts: list[str] = []
            refs: list[ScanDefPinRef] = []
            for hp in inst_paths:
                attrs = hier_attrs.get(hp, {})
                pwr_p = attrs.get("power_domain_name")
                if pwr_p and str(pwr_p) not in pwr_parts:
                    pwr_parts.append(str(pwr_p))
                part = pwr_p or attrs.get("clock_domain") or ch.clock_domain
                refs.append(
                    ScanDefPinRef(
                        instance=hp,
                        in_pin=str(attrs.get("scan_in_pin", "SI")),
                        out_pin=str(attrs.get("scan_out_pin", "Q")),
                        partition=str(part) if part else None,
                    )
                )
            if pwr_parts:
                chain_partition = pwr_parts[0]
            elif ch.clock_domain:
                chain_partition = ch.clock_domain

            floating: list[ScanDefPinRef] = []
            ordered: list[tuple[ScanDefPinRef, ...]] = []
            if refs:
                if order_mode == "ordered":
                    ordered = [tuple(refs)]
                else:
                    floating = refs

            doc.chains[ch.name] = ScanDefChainSpec(
                name=ch.name,
                start_pin=ch.scan_in,
                stop_pin=ch.scan_out,
                floating=floating,
                ordered=ordered,
                partition=chain_partition,
                maxbits=max(len(refs), ch.length) if (refs or ch.length) else None,
            )

    return doc


def format_scandef(doc: ScanDefDocument) -> str:
    """Serialize :class:`ScanDefDocument` to IEEE 5.8 LEF/DEF ``SCANCHAINS`` syntax."""
    lines: list[str] = [
        f"VERSION {doc.version} ;",
        f'DIVIDERCHAR "{doc.divider_char}" ;',
        f'BUSBITCHARS "{doc.busbit_chars}" ;',
        f"DESIGN {doc.design_name} ;",
        "",
        f"SCANCHAINS {len(doc.chains)} ;",
    ]
    for ch in doc.chains.values():
        lines.append(f"  - {ch.name}")
        if ch.partition:
            lines.append(f"    + PARTITION {ch.partition}")
        if ch.maxbits is not None:
            lines.append(f"    + MAXBITS {ch.maxbits}")
        lines.append(f"    + START PIN {escape_def_ident(ch.start_pin, divider=doc.divider_char)}")
        if ch.floating:
            lines.append("    + FLOATING")
            for ref in ch.floating:
                esc_inst = escape_def_ident(ref.instance, divider=doc.divider_char)
                bits_tok = f" ( BITS {ref.bits} )" if ref.bits != 1 else ""
                lines.append(f"        {esc_inst} ( IN {ref.in_pin} ) ( OUT {ref.out_pin} ){bits_tok}")
        for grp in ch.ordered:
            lines.append("    + ORDERED")
            for ref in grp:
                esc_inst = escape_def_ident(ref.instance, divider=doc.divider_char)
                bits_tok = f" ( BITS {ref.bits} )" if ref.bits != 1 else ""
                lines.append(f"        {esc_inst} ( IN {ref.in_pin} ) ( OUT {ref.out_pin} ){bits_tok}")
        lines.append(f"    + STOP PIN {escape_def_ident(ch.stop_pin, divider=doc.divider_char)} ;")
    lines.extend(["END SCANCHAINS", "", f"END DESIGN"])
    return "\n".join(lines) + "\n"


def _parse_scandef_pin_refs(chunk: str) -> list[ScanDefPinRef]:
    refs: list[ScanDefPinRef] = []
    pattern = re.compile(
        r"(\S+)\s*\(\s*IN\s+(\S+)\s*\)\s*\(\s*OUT\s+(\S+)\s*\)(?:\s*\(\s*BITS\s+(\d+)\s*\))?",
        re.IGNORECASE,
    )
    for m in pattern.finditer(chunk):
        refs.append(
            ScanDefPinRef(
                instance=unescape_def_ident(m.group(1)),
                in_pin=m.group(2),
                out_pin=m.group(3),
                bits=int(m.group(4)) if m.group(4) else 1,
            )
        )
    return refs


def parse_scandef_text(text: str, *, filename: str | None = None) -> ScanDefDocument:
    """Parse an IEEE LEF/DEF 5.8 ScanDEF file back into :class:`ScanDefDocument`."""
    # Strip # comments line-by-line
    cleaned_lines = []
    for line in text.splitlines():
        hash_idx = line.find("#")
        cleaned_lines.append(line[:hash_idx] if hash_idx >= 0 else line)
    cleaned = "\n".join(cleaned_lines)

    doc = ScanDefDocument(source_file=Path(filename) if filename and filename != "<inline>" else None)
    if m_ver := re.search(r"\bVERSION\s+([\d.]+)\s*;", cleaned, re.IGNORECASE):
        doc.version = m_ver.group(1)
    if m_div := re.search(r'\bDIVIDERCHAR\s+"([^"]+)"\s*;', cleaned, re.IGNORECASE):
        doc.divider_char = m_div.group(1)
    if m_bus := re.search(r'\bBUSBITCHARS\s+"([^"]+)"\s*;', cleaned, re.IGNORECASE):
        doc.busbit_chars = m_bus.group(1)
    if m_des := re.search(r"\bDESIGN\s+(\S+)\s*;", cleaned, re.IGNORECASE):
        doc.design_name = m_des.group(1)

    m_sc = re.search(r"\bSCANCHAINS\s+\d+\s*;(.*?)\bEND\s+SCANCHAINS\b", cleaned, re.IGNORECASE | re.DOTALL)
    if not m_sc:
        if "SCANCHAINS" in cleaned.upper():
            raise ConstraintError(
                "Malformed SCANCHAINS section (missing 'END SCANCHAINS').",
                code="CONS-001",
                span=SourceSpan(file=filename),
            )
        return doc

    body = m_sc.group(1)
    # Split chain entries delimited by ";"
    for raw_entry in body.split(";"):
        entry = raw_entry.strip()
        if not entry:
            continue
        m_name = re.match(r"^-\s+(\S+)\s+(.*)$", entry, re.DOTALL)
        if not m_name:
            raise ConstraintError(
                f"Malformed ScanDEF chain entry: '{entry[:40]}...'.",
                code="CONS-001",
                span=SourceSpan(file=filename),
            )
        cname = m_name.group(1)
        rest = m_name.group(2)

        # Split by "+ <KEYWORD>"
        clauses = re.split(r"\+\s+", rest)
        start_pin = ""
        stop_pin = ""
        partition = None
        maxbits = None
        floating: list[ScanDefPinRef] = []
        ordered: list[tuple[ScanDefPinRef, ...]] = []

        for cl in clauses:
            c = cl.strip()
            if not c:
                continue
            head = c.split(None, 1)[0].upper()
            tail = c[len(head) :].strip()
            if head == "PARTITION":
                partition = tail.split()[0] if tail else None
            elif head == "MAXBITS":
                maxbits = int(tail.split()[0]) if tail else None
            elif head == "START":
                toks = tail.split()
                start_pin = unescape_def_ident(toks[-1]) if toks else ""
            elif head == "STOP":
                toks = tail.split()
                stop_pin = unescape_def_ident(toks[-1]) if toks else ""
            elif head == "FLOATING":
                floating.extend(_parse_scandef_pin_refs(tail))
            elif head == "ORDERED":
                grp = _parse_scandef_pin_refs(tail)
                if grp:
                    ordered.append(tuple(grp))

        doc.chains[cname] = ScanDefChainSpec(
            name=cname,
            start_pin=start_pin,
            stop_pin=stop_pin,
            floating=floating,
            ordered=ordered,
            partition=partition,
            maxbits=maxbits,
        )

    return doc


def apply_scan_order_to_design(
    scandef_doc: ScanDefDocument,
    design: DesignIR | None = None,
    *,
    scan_modes: Mapping[str, ScanMode] | None = None,
    flat_model: FlatModel | None = None,
) -> int:
    """Apply P&R-reordered ScanDEF element sequence onto ``DesignIR`` and ``ScanMode`` chains."""
    updated = 0
    hier_insts = {hp: inst for hp, inst, _ in design.iter_hierarchy()} if design is not None else {}

    for cname, sc_chain in scandef_doc.chains.items():
        ordered_paths = sc_chain.all_instances()
        if not ordered_paths:
            continue
        updated += len(ordered_paths)

        for pos_idx, hp in enumerate(ordered_paths):
            inst = hier_insts.get(hp)
            if inst is not None:
                inst.attributes["chain_name"] = cname
                inst.attributes["chain_position"] = pos_idx

        if scan_modes:
            for sm in scan_modes.values():
                for ch in sm.chains:
                    if ch.name == cname and flat_model is not None:
                        new_ids = array("I")
                        for hp in ordered_paths:
                            if hp in flat_model.hier_to_gate_id:
                                new_ids.append(flat_model.hier_to_gate_id[hp])
                            else:
                                for g in flat_model.gates:
                                    if g.hier_instance == hp or g.name == hp:
                                        new_ids.append(g.gate_id)
                                        break
                        if new_ids:
                            ch.element_gate_ids = new_ids
    return updated


class ScanDefManager:
    """Manages active ScanDEF documents, ``write_scan_order``, and ``read_scan_order``."""

    def __init__(self) -> None:
        self.document = ScanDefDocument()

    def write_scan_order(
        self,
        path: str | Path | None = None,
        *,
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] | None = None,
        flat_model: FlatModel | None = None,
        order_mode: str = "floating",
        mode_name: str | None = None,
        replace: bool = False,
    ) -> str:
        self.document = build_scandef_from_design(
            design,
            scan_modes=scan_modes,
            flat_model=flat_model,
            order_mode=order_mode,
            mode_name=mode_name,
        )
        text = format_scandef(self.document)
        if path is not None:
            dest = Path(path)
            if dest.exists() and not replace:
                raise ConstraintError(
                    f"ScanDEF file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CONS-004",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            self.document.source_file = dest
        return text

    def read_scan_order(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] | None = None,
        flat_model: FlatModel | None = None,
    ) -> tuple[ScanDefDocument, int]:
        if is_text:
            self.document = parse_scandef_text(str(source), filename="<inline>")
        else:
            p = Path(source)
            if not p.is_file():
                raise ConstraintError(f"ScanDEF file not found: '{p}'.", code="CONS-004")
            self.document = parse_scandef_text(p.read_text(encoding="utf-8"), filename=str(p))

        applied_cnt = apply_scan_order_to_design(
            self.document, design, scan_modes=scan_modes, flat_model=flat_model
        )
        return self.document, applied_cnt


# =============================================================================
# Appendix A Parameter File Engine & Pattern Customizer (Milestone M043)
# =============================================================================


@dataclass(frozen=True, slots=True)
class ParameterDefSpec:
    """Metadata descriptor for a Tessent Appendix A pattern-writing parameter."""

    name: str
    value_type: str  # bool | int | float | str | enum
    default: Any
    allowed: tuple[str, ...] = ()
    description: str = ""

    def coerce(self, raw: Any) -> Any:
        if isinstance(raw, bool) and self.value_type == "bool":
            return raw
        s = str(raw).strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            s = s[1:-1]
        if self.value_type == "bool":
            low = s.lower()
            if low in ("on", "true", "yes", "1"):
                return True
            if low in ("off", "false", "no", "0"):
                return False
            raise ConstraintError(
                f"Parameter '{self.name}' expects boolean (on/off/true/false), got '{raw}'.",
                code="CONS-002",
            )
        if self.value_type == "int":
            try:
                return int(float(s))
            except ValueError as exc:
                raise ConstraintError(f"Parameter '{self.name}' expects int, got '{raw}'.", code="CONS-002") from exc
        if self.value_type == "float":
            try:
                return float(s)
            except ValueError as exc:
                raise ConstraintError(f"Parameter '{self.name}' expects float, got '{raw}'.", code="CONS-002") from exc
        if self.value_type == "enum":
            low = s.lower()
            for opt in self.allowed:
                if opt.lower() == low:
                    return opt
            raise ConstraintError(
                f"Parameter '{self.name}' invalid enum '{raw}'. Allowed: {', '.join(self.allowed)}.",
                code="CONS-002",
            )
        return s


APPENDIX_A_PARAMETERS: dict[str, ParameterDefSpec] = {
    p.name: p
    for p in (
        ParameterDefSpec("SIM_CLOCK_MONITOR", "bool", False, (), "Emit clock-edge $display monitor in Verilog testbench."),
        ParameterDefSpec("SIM_PARALLEL_MONITOR", "bool", False, (), "Emit parallel cycle comparison monitor in Verilog testbench."),
        ParameterDefSpec("SIM_SHIFT_DEBUG", "bool", False, (), "Emit per-shift scan bit debug monitor in Verilog testbench."),
        ParameterDefSpec("SIM_DUMPFILE_PATH", "str", "", (), "Enable waveform dumpfile ($dumpfile) at target path."),
        ParameterDefSpec("SIM_DUMPFILE_FORMAT", "enum", "vcd", ("vcd", "fsdb", "wlf", "shm"), "Waveform dump format."),
        ParameterDefSpec("SIM_TIMESCALE", "str", "1ns/1ps", (), "Verilog simulation `timescale directive."),
        ParameterDefSpec("SIM_HEADER_COMMENT", "str", "", (), "Custom banner header injected in Verilog testbench."),
        ParameterDefSpec("ALL_EXCLUDE_UNUSED", "bool", False, (), "Exclude unused signals/clocks from pattern headers."),
        ParameterDefSpec("ALL_TIMING_CHECK", "bool", True, (), "Include timing/strobe check annotations."),
        ParameterDefSpec("STIL_HEADER_TEXT", "str", "", (), "Custom Annotation block injected into STIL Header."),
        ParameterDefSpec("STIL_MINIMAL_WFC", "bool", False, (), "Restrict STIL WaveformCharacters to minimal 0/1/X/Z/P set."),
        ParameterDefSpec("STIL_USE_SCAN_GROUPS", "bool", True, (), "Group scan chains under ScanStructures in STIL."),
        ParameterDefSpec("WGL_HEADER_TEXT", "str", "", (), "Custom header comment injected into WGL output."),
        ParameterDefSpec("WGL_MAX_CYCLE_PER_PATTERN", "int", 0, (), "Max cycles per WGL pattern block (0 = unlimited)."),
        ParameterDefSpec("WGL_TIMEUNIT", "str", "1ns", (), "WGL timeunit directive."),
        ParameterDefSpec("VERILOG_PARAMETER_INIT", "bool", True, (), "Emit parameter declarations at top of Verilog TB."),
        ParameterDefSpec("VERILOG_KEEP_X_STROBE", "bool", False, (), "Preserve X expected outputs explicitly instead of masking."),
        ParameterDefSpec("VERILOG_MAX_PATTERNS_PER_FILE", "int", 0, (), "Max patterns emitted per Verilog testbench chunk."),
    )
}


@dataclass(slots=True)
class ParameterFileDocument:
    """Loaded Tessent Appendix A parameter overrides."""

    values: dict[str, Any] = field(default_factory=dict)
    custom_values: dict[str, str] = field(default_factory=dict)
    source_file: Path | None = None

    def get(self, name: str, default: Any = None) -> Any:
        key = name.upper()
        if key in self.values:
            return self.values[key]
        if key in APPENDIX_A_PARAMETERS:
            return APPENDIX_A_PARAMETERS[key].default
        if key in self.custom_values:
            return self.custom_values[key]
        return default


def parse_param_file_text(
    text: str,
    *,
    filename: str | None = None,
    allow_custom: bool = True,
) -> ParameterFileDocument:
    """Parse a Tessent Appendix A ``.param`` file supporting ``NAME = VALUE;``, ``NAME : VALUE;``, or ``NAME VALUE``."""
    doc = ParameterFileDocument(source_file=Path(filename) if filename and filename != "<inline>" else None)

    def _split_unquoted_semicolons(chunk: str) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        in_q: str | None = None
        i = 0
        while i < len(chunk):
            c = chunk[i]
            if c in ('"', "'"):
                if in_q == c:
                    in_q = None
                elif in_q is None:
                    in_q = c
                buf.append(c)
            elif in_q is None and (chunk.startswith("//", i) or c == "#"):
                break
            elif in_q is None and c == ";":
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
            else:
                buf.append(c)
            i += 1
        tail = "".join(buf).strip()
        if tail:
            parts.append(tail)
        return parts

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        for line in _split_unquoted_semicolons(raw_line):
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|:|\s)\s*(.+)$", line)
            if not m:
                raise ConstraintError(
                    f"Malformed parameter assignment: '{line}'.",
                    code="CONS-001",
                    span=SourceSpan(file=filename, line=lineno),
                )
            key = m.group(1).upper()
            val_raw = m.group(2).strip()
            if key in APPENDIX_A_PARAMETERS:
                try:
                    doc.values[key] = APPENDIX_A_PARAMETERS[key].coerce(val_raw)
                except ConstraintError as exc:
                    raise ConstraintError(
                        exc.message,
                        code=exc.code,
                        span=SourceSpan(file=filename, line=lineno),
                    ) from exc
            elif allow_custom:
                unq = val_raw[1:-1] if (len(val_raw) >= 2 and val_raw[0] in "\"'" and val_raw[-1] == val_raw[0]) else val_raw
                doc.custom_values[key] = unq
            else:
                raise ConstraintError(
                    f"Unknown Appendix A parameter '{key}'.",
                    code="CONS-002",
                    span=SourceSpan(file=filename, line=lineno),
                )
    return doc


def render_patterns_with_params(
    pattern_set: PatternSet | None,
    param_doc: ParameterFileDocument,
    *,
    fmt: str = "verilog",
    design: DesignIR | None = None,
    serial: bool = False,
    unused_signals: Sequence[str] = (),
) -> str:
    """Render STIL, WGL, Verilog TB, or ASCII patterns customized by an Appendix A parameter file (M043)."""
    fmt_low = fmt.lower()
    dname = design.top_module if design is not None else (pattern_set.name if pattern_set else "tb_top")
    exclude_unused = bool(param_doc.get("ALL_EXCLUDE_UNUSED", False))
    unused_set = set(unused_signals)

    pi_list = list(pattern_set.pi_order) if pattern_set else (
        [p.name for p in design.get_top_module().ports.values() if p.direction.value in ("input", "inout")] if design else ["clk", "si"]
    )
    po_list = list(pattern_set.po_order) if pattern_set else (
        [p.name for p in design.get_top_module().ports.values() if p.direction.value == "output"] if design else ["so"]
    )
    if exclude_unused and unused_set:
        pi_list = [p for p in pi_list if p not in unused_set]
        po_list = [p for p in po_list if p not in unused_set]

    patterns = pattern_set.patterns if pattern_set else []
    max_pats = int(param_doc.get("VERILOG_MAX_PATTERNS_PER_FILE", 0))
    if fmt_low == "verilog" and max_pats > 0:
        patterns = patterns[:max_pats]

    if fmt_low == "stil":
        header_txt = str(param_doc.get("STIL_HEADER_TEXT", ""))
        minimal_wfc = bool(param_doc.get("STIL_MINIMAL_WFC", False))
        use_groups = bool(param_doc.get("STIL_USE_SCAN_GROUPS", True))
        lines: list[str] = [
            "STIL 1.0 { Design P2005.0; }",
            "Header {",
            f'  Title "{dname} Patterns";',
            "  History {",
        ]
        if header_txt:
            lines.append(f"    Ann {{* {header_txt} *}}")
        if exclude_unused and unused_set:
            lines.append(f"    Ann {{* ALL_EXCLUDE_UNUSED applied: omitted {sorted(unused_set)} *}}")
        lines.extend(["  }", "}", "", "Signals {"])
        for p in pi_list:
            lines.append(f"  {p} In;")
        for p in po_list:
            lines.append(f"  {p} Out;")
        lines.append("}")
        lines.extend(
            [
                "SignalGroups {",
                f'  _pi = \'{" + ".join(pi_list)}\';' if pi_list else "  _pi = '';",
                f'  _po = \'{" + ".join(po_list)}\';' if po_list else "  _po = '';",
                "}",
            ]
        )
        if use_groups and pattern_set and pattern_set.chain_order:
            lines.append("ScanStructures {")
            for ch_name in pattern_set.chain_order:
                lines.append(f"  ScanChain {ch_name} {{ ScanLength 1; }}")
            lines.append("}")
        wfc_comment = "// STIL_MINIMAL_WFC: {0,1,X,Z,P}" if minimal_wfc else "// Full WFC table"
        lines.extend(["Timing {", f"  {wfc_comment}", '  WaveformTable _default_WFT_ { Period \'100ns\'; }', "}", "", f"Pattern _pattern_ {{ // {len(patterns)} patterns"])
        for pat in patterns:
            lines.append(f'  V {{ _pi = "{pat.pi_values}"; _po = "{pat.po_expected}"; }} // pat {pat.pattern_id}')
        lines.append("}")
        return "\n".join(lines) + "\n"

    if fmt_low == "wgl":
        header_txt = str(param_doc.get("WGL_HEADER_TEXT", ""))
        timeunit = str(param_doc.get("WGL_TIMEUNIT", "1ns"))
        max_cyc = int(param_doc.get("WGL_MAX_CYCLE_PER_PATTERN", 0))
        lines = [f"waveform {dname} ;"]
        if header_txt:
            lines.append(f"# {header_txt}")
        if exclude_unused and unused_set:
            lines.append(f"# ALL_EXCLUDE_UNUSED: excluded {sorted(unused_set)}")
        lines.append(f"timeunit {timeunit} ;")
        lines.append("signal")
        all_sigs = [*[(p, "input") for p in pi_list], *[(p, "output") for p in po_list]]
        for idx, (sn, sdir) in enumerate(all_sigs):
            sep = ";" if idx == len(all_sigs) - 1 else ","
            lines.append(f"  {sn} : {sdir}{sep}")
        if pattern_set and pattern_set.chain_order:
            lines.append(f"scanchain {', '.join(pattern_set.chain_order)} ;")
        if max_cyc > 0:
            lines.append(f"# WGL_MAX_CYCLE_PER_PATTERN = {max_cyc}")
        lines.append(f"pattern {dname}_pat ({len(patterns)} vectors) ;")
        for pat in patterns:
            lines.append(f'  vector (0) := [ "{pat.pi_values}" , "{pat.po_expected}" ] ;')
        lines.append("end ;")
        return "\n".join(lines) + "\n"

    if fmt_low == "ascii":
        lines = [f"# ASCII Pattern File for {dname} ({len(patterns)} patterns)"]
        if exclude_unused and unused_set:
            lines.append(f"# ALL_EXCLUDE_UNUSED excluded: {sorted(unused_set)}")
        lines.append(f"# PI: {' '.join(pi_list)}")
        lines.append(f"# PO: {' '.join(po_list)}")
        for pat in patterns:
            lines.append(f"{pat.pattern_id}: PI={pat.pi_values} PO={pat.po_expected}")
        return "\n".join(lines) + "\n"

    # Default: Verilog Simulation Testbench customized by SIM_* / VERILOG_* / ALL_* params
    timescale = str(param_doc.get("SIM_TIMESCALE", "1ns/1ps"))
    hdr_comment = str(param_doc.get("SIM_HEADER_COMMENT", ""))
    dump_path = str(param_doc.get("SIM_DUMPFILE_PATH", ""))
    dump_fmt = str(param_doc.get("SIM_DUMPFILE_FORMAT", "vcd")).lower()
    clk_mon = bool(param_doc.get("SIM_CLOCK_MONITOR", False))
    par_mon = bool(param_doc.get("SIM_PARALLEL_MONITOR", False))
    shift_dbg = bool(param_doc.get("SIM_SHIFT_DEBUG", False))
    param_init = bool(param_doc.get("VERILOG_PARAMETER_INIT", True))
    keep_x = bool(param_doc.get("VERILOG_KEEP_X_STROBE", False))

    lines = [f"`timescale {timescale}"]
    if hdr_comment:
        lines.append(f"// {hdr_comment}")
    if exclude_unused and unused_set:
        lines.append(f"// ALL_EXCLUDE_UNUSED enabled: excluded signals {sorted(unused_set)}")
    lines.append(f"module {dname}_tb;")
    if param_init:
        lines.append(f"  parameter TOTAL_PATTERNS = {len(patterns)};")
        lines.append(f"  parameter SERIAL_MODE = {1 if serial else 0};")
    for p in pi_list:
        lines.append(f"  reg {p};")
    for p in po_list:
        lines.append(f"  wire {p};")
    if dump_path:
        lines.append("  initial begin")
        if dump_fmt == "fsdb":
            lines.append(f'    $fsdbDumpfile("{dump_path}");')
            lines.append(f"    $fsdbDumpvars(0, {dname}_tb);")
        else:
            lines.append(f'    $dumpfile("{dump_path}");')
            lines.append(f"    $dumpvars(0, {dname}_tb);")
        lines.append("  end")
    if clk_mon:
        clk_sig = pi_list[0] if pi_list else "clk"
        lines.extend(
            [
                "  // SIM_CLOCK_MONITOR enabled",
                f"  always @(posedge {clk_sig}) $display(\"[CLK_MON] %0t posedge {clk_sig}\", $time);",
            ]
        )
    lines.append("  initial begin")
    if par_mon:
        lines.append('    $display("[PARALLEL_MON] Starting parallel scan pattern simulation");')
    if shift_dbg:
        lines.append('    $display("[SHIFT_DEBUG] Tracing per-cycle scan shift vectors");')
    for pat in patterns:
        expected_str = pat.po_expected if keep_x else pat.po_expected.replace("X", "?")
        lines.append(f'    // Pattern {pat.pattern_id}: PI="{pat.pi_values}" EXP="{expected_str}"')
        if par_mon:
            lines.append(f'    $display("[PARALLEL_MON] pat={pat.pattern_id} exp={expected_str}");')
        if shift_dbg and pat.scan_loads:
            lines.append(f'    $display("[SHIFT_DEBUG] pat={pat.pattern_id} load={pat.scan_loads}");')
    lines.append("    $finish;")
    lines.append("  end")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


class ParameterFileManager:
    """Manages active Appendix A ``.param`` settings and customized ``write_patterns`` emission."""

    def __init__(self) -> None:
        self.document = ParameterFileDocument()

    def clear(self) -> None:
        self.document = ParameterFileDocument()

    def set_parameter_file(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        merge: bool = False,
    ) -> ParameterFileDocument:
        if is_text:
            parsed = parse_param_file_text(str(source), filename="<inline>")
        else:
            p = Path(source)
            if not p.is_file():
                raise ConstraintError(f"Parameter file not found: '{p}'.", code="CONS-004")
            parsed = parse_param_file_text(p.read_text(encoding="utf-8"), filename=str(p))

        if not merge:
            self.document = parsed
        else:
            self.document.values.update(parsed.values)
            self.document.custom_values.update(parsed.custom_values)
            if parsed.source_file is not None:
                self.document.source_file = parsed.source_file
        return self.document

    def format_report(self, pattern: str | None = None) -> str:
        keys = sorted(set(APPENDIX_A_PARAMETERS.keys()) | set(self.document.values.keys()) | set(self.document.custom_values.keys()))
        lines: list[str] = []
        for k in keys:
            if pattern and pattern.upper() not in k:
                continue
            val = self.document.get(k)
            src = "override" if (k in self.document.values or k in self.document.custom_values) else "default"
            lines.append(f"{k} = {val!r} ({src})")
        return "\n".join(lines)

    def write_patterns(
        self,
        pattern_set: PatternSet | None,
        *,
        path: str | Path | None = None,
        fmt: str = "verilog",
        design: DesignIR | None = None,
        serial: bool = False,
        unused_signals: Sequence[str] = (),
        replace: bool = False,
    ) -> str:
        rendered = render_patterns_with_params(
            pattern_set,
            self.document,
            fmt=fmt,
            design=design,
            serial=serial,
            unused_signals=unused_signals,
        )
        if path is not None:
            dest = Path(path)
            if dest.exists() and not replace:
                raise ConstraintError(
                    f"Pattern file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CONS-004",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(rendered, encoding="utf-8")
        return rendered


__all__ = [
    "APPENDIX_A_PARAMETERS",
    "ParameterDefSpec",
    "ParameterFileDocument",
    "ParameterFileManager",
    "ScanDefChainSpec",
    "ScanDefDocument",
    "ScanDefManager",
    "ScanDefPinRef",
    "apply_scan_order_to_design",
    "build_scandef_from_design",
    "escape_def_ident",
    "format_scandef",
    "parse_param_file_text",
    "parse_scandef_text",
    "render_patterns_with_params",
    "unescape_def_ident",
]
