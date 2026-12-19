"""Verilog Gate, UDP, ``specify``, and Behavioral Cell Library Parser.

Layer 1 module: imports Python stdlib, Layer 0 (``agent_mama.errors``),
``agent_mama.core.models``, and ``agent_mama.core.library_parser``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re
from typing import Any, Iterable

from agent_mama.core.library_parser import CellLibraryRegistry, CellRoleClassifier
from agent_mama.core.models import (
    BitRange,
    CellDef,
    CellRole,
    PinDef,
    PinDirection,
    TimingArc,
)
from agent_mama.errors import LibraryError, SourceSpan


@dataclass(frozen=True, slots=True)
class VerilogCellToken:
    """Lexical token with offset and source span."""

    kind: str  # IDENT, NUMBER, STRING, DIRECTIVE, OP, PUNCT, EOF
    value: str
    line: int
    col: int
    start_offset: int
    end_offset: int


@dataclass(frozen=True, slots=True)
class UdpRow:
    """Single row of a Verilog UDP ``table ... endtable`` truth table."""

    inputs: tuple[str, ...]
    current_state: str | None
    next_state: str


@dataclass(frozen=True, slots=True)
class UdpDef:
    """Parsed Verilog ``primitive ... endprimitive`` user-defined primitive."""

    name: str
    output_pin: str
    input_pins: tuple[str, ...]
    is_sequential: bool
    initial_value: str | None = None
    rows: tuple[UdpRow, ...] = ()
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "output_pin": self.output_pin,
            "input_pins": list(self.input_pins),
            "is_sequential": self.is_sequential,
            "initial_value": self.initial_value,
            "rows": [
                {
                    "inputs": list(r.inputs),
                    "current_state": r.current_state,
                    "next_state": r.next_state,
                }
                for r in self.rows
            ],
        }


@dataclass(slots=True)
class VerilogCellParseResult:
    """Output of parsing a Verilog simulation/cell library source."""

    cells: list[CellDef] = field(default_factory=list)
    udps: dict[str, UdpDef] = field(default_factory=dict)
    celldefine_modules: set[str] = field(default_factory=set)
    metadata: dict[str, Any] = field(default_factory=dict)


_MULTI_OPS = (
    "===",
    "!==",
    "=>",
    "*>",
    "+:",
    "-:",
    "<=",
    ">=",
    "==",
    "!=",
    "&&",
    "||",
    "<<",
    ">>",
)
_PUNCT_CHARS = frozenset("(){}[];:,#")
_OP_CHARS = frozenset("@=!~&|^+-*/?<>.")
_VERILOG_NUM_RE = re.compile(r"\d*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+|\d+(?:\.\d+)?")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


class VerilogCellLexer:
    """Tokenizer for Verilog gate/UDP cell libraries."""

    def __init__(self, text: str, *, filename: str = "<verilog_lib>") -> None:
        self.text = text
        self.filename = filename

    def tokenize(self) -> list[VerilogCellToken]:
        tokens: list[VerilogCellToken] = []
        text = self.text
        n = len(text)
        i = 0
        line = 1
        col = 1

        while i < n:
            ch = text[i]
            if ch == "\n":
                line += 1
                col = 1
                i += 1
                continue
            if ch in " \t\r":
                col += 1
                i += 1
                continue

            # Line comment //
            if ch == "/" and i + 1 < n and text[i + 1] == "/":
                while i < n and text[i] != "\n":
                    i += 1
                continue

            # Block comment /* ... */
            if ch == "/" and i + 1 < n and text[i + 1] == "*":
                start_line, start_col = line, col
                i += 2
                col += 2
                closed = False
                while i < n:
                    if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                        i += 2
                        col += 2
                        closed = True
                        break
                    if text[i] == "\n":
                        line += 1
                        col = 1
                    else:
                        col += 1
                    i += 1
                if not closed:
                    raise LibraryError(
                        "Unterminated /* ... */ block comment in Verilog cell library.",
                        code="LIB-040",
                        span=SourceSpan(self.filename, start_line, start_col),
                    )
                continue

            # Compiler directive `...
            if ch == "`":
                start_offset = i
                start_col = col
                i += 1
                col += 1
                m_dir = _IDENT_RE.match(text, i)
                if not m_dir:
                    raise LibraryError(
                        "Invalid compiler directive after '`'.",
                        code="LIB-041",
                        span=SourceSpan(self.filename, line, start_col),
                    )
                dname = m_dir.group(0)
                i = m_dir.end()
                col += len(dname)
                # For line-oriented directives like `timescale, consume rest of line as metadata
                if dname in ("timescale", "default_nettype", "pragma", "define", "include", "ifdef", "ifndef", "elsif", "else", "endif"):
                    rest_start = i
                    while i < n and text[i] != "\n":
                        i += 1
                    rest = text[rest_start:i].strip()
                    tokens.append(
                        VerilogCellToken(
                            "DIRECTIVE",
                            f"{dname} {rest}".strip(),
                            line,
                            start_col,
                            start_offset,
                            i,
                        )
                    )
                    continue
                tokens.append(VerilogCellToken("DIRECTIVE", dname, line, start_col, start_offset, i))
                continue

            # Escaped identifier \name
            if ch == "\\":
                start_offset = i
                start_col = col
                i += 1
                col += 1
                start_id = i
                while i < n and not text[i].isspace():
                    i += 1
                    col += 1
                tokens.append(
                    VerilogCellToken("IDENT", text[start_id:i], line, start_col, start_offset, i)
                )
                continue

            # Quoted string "..."
            if ch == '"':
                start_offset = i
                start_line, start_col = line, col
                i += 1
                col += 1
                chars: list[str] = []
                closed = False
                while i < n:
                    c = text[i]
                    if c == "\\" and i + 1 < n:
                        chars.append(text[i + 1])
                        i += 2
                        col += 2
                        continue
                    if c == '"':
                        i += 1
                        col += 1
                        closed = True
                        break
                    if c == "\n":
                        line += 1
                        col = 1
                    else:
                        col += 1
                    chars.append(c)
                    i += 1
                if not closed:
                    raise LibraryError(
                        "Unterminated string literal in Verilog cell library.",
                        code="LIB-042",
                        span=SourceSpan(self.filename, start_line, start_col),
                    )
                tokens.append(
                    VerilogCellToken("STRING", "".join(chars), start_line, start_col, start_offset, i)
                )
                continue

            # Multi-char operators
            matched_op = next((op for op in _MULTI_OPS if text.startswith(op, i)), None)
            if matched_op is not None:
                tokens.append(
                    VerilogCellToken("OP", matched_op, line, col, i, i + len(matched_op))
                )
                i += len(matched_op)
                col += len(matched_op)
                continue

            # Numbers and sized Verilog literals (e.g., 1'b0, 1'bz)
            m_num = _VERILOG_NUM_RE.match(text, i)
            if m_num:
                val = m_num.group(0)
                tokens.append(VerilogCellToken("NUMBER", val, line, col, i, m_num.end()))
                col += len(val)
                i = m_num.end()
                continue

            if ch in _PUNCT_CHARS:
                tokens.append(VerilogCellToken("PUNCT", ch, line, col, i, i + 1))
                i += 1
                col += 1
                continue

            if ch in _OP_CHARS:
                tokens.append(VerilogCellToken("OP", ch, line, col, i, i + 1))
                i += 1
                col += 1
                continue

            # Identifiers and $system_tasks
            if ch == "$":
                m_sys = _IDENT_RE.match(text, i + 1)
                if m_sys:
                    val = "$" + m_sys.group(0)
                    tokens.append(VerilogCellToken("IDENT", val, line, col, i, m_sys.end()))
                    col += len(val)
                    i = m_sys.end()
                    continue

            m_id = _IDENT_RE.match(text, i)
            if m_id:
                val = m_id.group(0)
                tokens.append(VerilogCellToken("IDENT", val, line, col, i, m_id.end()))
                col += len(val)
                i = m_id.end()
                continue

            raise LibraryError(
                f"Unexpected character '{ch}' in Verilog cell library.",
                code="LIB-043",
                span=SourceSpan(self.filename, line, col),
            )

        tokens.append(VerilogCellToken("EOF", "", line, col, n, n))
        return tokens


_GATE_PRIMITIVES = frozenset(
    {
        "and",
        "nand",
        "or",
        "nor",
        "xor",
        "xnor",
        "buf",
        "not",
        "bufif0",
        "bufif1",
        "notif0",
        "notif1",
        "pullup",
        "pulldown",
    }
)


class VerilogCellParser:
    """Parser for ``celldefine`` modules, UDPs, ``specify``, and behavioral cell models."""

    def __init__(
        self,
        text: str,
        *,
        library: str = "verilog_sim",
        filename: str = "<verilog_lib>",
    ) -> None:
        self.text = text
        self.library = library
        self.filename = filename
        self.tokens = VerilogCellLexer(text, filename=filename).tokenize()
        self.pos = 0
        self.classifier = CellRoleClassifier()

    def _peek(self, offset: int = 0) -> VerilogCellToken:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _advance(self) -> VerilogCellToken:
        tok = self._peek()
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def _error(self, message: str, tok: VerilogCellToken | None = None) -> LibraryError:
        t = tok or self._peek()
        return LibraryError(
            message,
            code="LIB-044",
            span=SourceSpan(self.filename, t.line, t.col),
        )

    def _expect(self, kind: str, value: str | None = None) -> VerilogCellToken:
        tok = self._peek()
        if tok.kind != kind or (value is not None and tok.value != value):
            exp = value or kind
            raise self._error(f"Expected '{exp}', got '{tok.value or tok.kind}'.", tok)
        return self._advance()

    def _skip_until(self, stop_values: set[str]) -> list[VerilogCellToken]:
        out: list[VerilogCellToken] = []
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.value in stop_values:
                break
            out.append(self._advance())
        return out

    def _read_paren_group(self) -> list[VerilogCellToken]:
        self._expect("PUNCT", "(")
        depth = 1
        out: list[VerilogCellToken] = []
        while depth > 0:
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated '(' in Verilog cell library.", tok)
            if tok.value == "(":
                depth += 1
            elif tok.value == ")":
                depth -= 1
                if depth == 0:
                    self._advance()
                    break
            out.append(self._advance())
        return out

    def parse(self) -> VerilogCellParseResult:
        result = VerilogCellParseResult()
        in_celldefine = False

        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "DIRECTIVE":
                dval = tok.value.split()[0]
                if dval == "celldefine":
                    in_celldefine = True
                elif dval == "endcelldefine":
                    in_celldefine = False
                elif dval == "timescale":
                    result.metadata["timescale"] = tok.value[len("timescale") :].strip()
                self._advance()
                continue

            if tok.kind == "IDENT" and tok.value == "primitive":
                udp = self._parse_udp()
                result.udps[udp.name] = udp
                continue

            if tok.kind == "IDENT" and tok.value == "module":
                cell = self._parse_module(in_celldefine=in_celldefine, known_udps=result.udps)
                result.cells.append(cell)
                if in_celldefine:
                    result.celldefine_modules.add(cell.name)
                continue

            raise self._error(
                f"Unexpected top-level token '{tok.value}' in Verilog cell library.",
                tok,
            )

        return result

    # ------------------------------------------------------------------
    # UDP parser: primitive ... endprimitive
    # ------------------------------------------------------------------

    def _parse_udp(self) -> UdpDef:
        start_tok = self._advance()  # primitive
        name_tok = self._expect("IDENT")
        port_toks = self._read_paren_group()
        self._expect("PUNCT", ";")

        ports = [t.value for t in port_toks if t.kind == "IDENT"]
        output_pin = ports[0] if ports else "Q"
        input_pins: list[str] = []
        is_sequential = False
        initial_val: str | None = None
        rows: list[UdpRow] = []

        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "IDENT" and tok.value == "endprimitive":
                self._advance()
                break
            if tok.kind == "IDENT" and tok.value in ("output", "input", "reg"):
                kw = self._advance().value
                if kw == "output" and self._peek().value == "reg":
                    self._advance()
                    is_sequential = True
                decl_toks = self._skip_until({";"})
                self._expect("PUNCT", ";")
                names = [t.value for t in decl_toks if t.kind == "IDENT"]
                if kw == "output" and names:
                    output_pin = names[0]
                elif kw == "reg":
                    is_sequential = True
                elif kw == "input":
                    input_pins.extend(names)
                continue
            if tok.kind == "IDENT" and tok.value == "initial":
                self._advance()
                init_toks = self._skip_until({";"})
                self._expect("PUNCT", ";")
                if init_toks:
                    initial_val = init_toks[-1].value
                continue
            if tok.kind == "IDENT" and tok.value == "table":
                table_tok = self._advance()
                endtable_tok = self._find_endtable()
                raw_slice = self.text[table_tok.end_offset : endtable_tok.start_offset]
                rows, table_is_seq = self._parse_udp_table_slice(raw_slice)
                if table_is_seq:
                    is_sequential = True
                self._advance()  # endtable
                continue
            self._advance()

        if not input_pins and len(ports) > 1:
            input_pins = [p for p in ports if p != output_pin]

        return UdpDef(
            name=name_tok.value,
            output_pin=output_pin,
            input_pins=tuple(input_pins),
            is_sequential=is_sequential,
            initial_value=initial_val,
            rows=tuple(rows),
            span=SourceSpan(self.filename, start_tok.line, start_tok.col),
        )

    def _find_endtable(self) -> VerilogCellToken:
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "IDENT" and tok.value == "endtable":
                return tok
            self._advance()
        raise self._error("Unterminated UDP 'table ... endtable' block.")

    @staticmethod
    def _parse_udp_table_slice(raw_slice: str) -> tuple[list[UdpRow], bool]:
        # Strip // and /* ... */ comments from raw slice cleanly
        cleaned = re.sub(r"//[^\n]*", "", raw_slice)
        cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
        rows: list[UdpRow] = []
        is_seq = False
        for entry in cleaned.split(";"):
            row_str = entry.strip()
            if not row_str:
                continue
            parts = [p.strip() for p in row_str.split(":")]
            if len(parts) == 2:
                ins = tuple(re.findall(r"\([^)]+\)|[^\s]", parts[0]))
                rows.append(UdpRow(inputs=ins, current_state=None, next_state=parts[1]))
            elif len(parts) == 3:
                is_seq = True
                ins = tuple(re.findall(r"\([^)]+\)|[^\s]", parts[0]))
                rows.append(UdpRow(inputs=ins, current_state=parts[1], next_state=parts[2]))
        return rows, is_seq

    # ------------------------------------------------------------------
    # Module parser: module ... endmodule
    # ------------------------------------------------------------------

    def _parse_module(
        self,
        *,
        in_celldefine: bool,
        known_udps: dict[str, UdpDef],
    ) -> CellDef:
        mod_tok = self._advance()  # module
        name_tok = self._expect("IDENT")

        # Optional #(parameter ...) header
        if self._peek().value == "#":
            self._advance()
            if self._peek().value == "(":
                self._read_paren_group()

        port_header_toks = self._read_paren_group() if self._peek().value == "(" else []
        self._expect("PUNCT", ";")

        state: dict[str, Any] = {
            "pins": {},
            "port_order": [],
            "wires": set(),
            "regs": set(),
            "primitives": [],
            "assigns": [],
            "behavioral": [],
            "specify": [],
            "timing_arcs": {},  # dest_pin -> list[TimingArc]
            "attributes": {"celldefine": in_celldefine},
            "is_sequential": False,
            "is_scan": False,
            "ff_state_pins": None,
            "latch_state_pins": None,
            "pin_flags": {},  # pin -> dict[flag, bool]
        }

        self._parse_port_header_tokens(port_header_toks, state)

        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "DIRECTIVE":
                self._advance()
                continue
            if tok.kind == "IDENT" and tok.value == "endmodule":
                self._advance()
                break
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue

            kw = tok.value if tok.kind == "IDENT" else ""
            if kw in ("input", "output", "inout"):
                self._parse_port_decl_stmt(kw, state)
            elif kw in ("wire", "reg", "supply0", "supply1", "tri"):
                self._parse_net_decl_stmt(kw, state)
            elif kw in ("parameter", "localparam"):
                self._skip_until({";"})
                self._expect("PUNCT", ";")
            elif kw == "assign":
                self._parse_assign_stmt(state)
            elif kw == "always":
                self._parse_always_block(state)
            elif kw == "specify":
                self._parse_specify_block(state)
            elif kw in _GATE_PRIMITIVES:
                self._parse_gate_primitive_stmt(state)
            elif kw in known_udps or kw == "module":
                self._parse_udp_or_inst_stmt(known_udps, state)
            elif tok.kind == "IDENT":
                # Could be an external UDP/subcell instantiation or ignored behavioral block (initial)
                if kw == "initial":
                    self._advance()
                    self._skip_stmt_or_block()
                else:
                    self._parse_udp_or_inst_stmt(known_udps, state)
            else:
                self._advance()

        self._finalize_cell_metadata(state)
        raw_cell = CellDef(
            name=name_tok.value,
            library=self.library,
            role=CellRole.UNKNOWN,
            pins=state["pins"],
            is_sequential=state["is_sequential"],
            is_scan=state["is_scan"],
            ff_state_pins=state["ff_state_pins"],
            latch_state_pins=state["latch_state_pins"],
            primitives=tuple(state["primitives"]),
            attributes=state["attributes"],
            span=SourceSpan(self.filename, mod_tok.line, mod_tok.col),
        )
        return self.classifier.classify(raw_cell)

    def _parse_port_header_tokens(
        self,
        toks: list[VerilogCellToken],
        state: dict[str, Any],
    ) -> None:
        if not toks:
            return
        # Split by commas outside brackets
        groups: list[list[VerilogCellToken]] = [[]]
        for t in toks:
            if t.value == ",":
                groups.append([])
            else:
                groups[-1].append(t)

        curr_dir: PinDirection | None = None
        for grp in groups:
            if not grp:
                continue
            vals = [t.value for t in grp]
            if vals[0] in ("input", "output", "inout"):
                curr_dir = PinDirection(vals[0])
                pname = grp[-1].value
                br = self._extract_range_from_toks(grp)
                if vals[0] == "output" and "reg" in vals:
                    state["regs"].add(pname)
                state["port_order"].append(pname)
                state["pins"][pname] = PinDef(name=pname, direction=curr_dir, bit_range=br)
            elif curr_dir is not None:
                pname = grp[-1].value
                state["port_order"].append(pname)
                state["pins"][pname] = PinDef(name=pname, direction=curr_dir)
            else:
                pname = grp[0].value
                state["port_order"].append(pname)
                if pname not in state["pins"]:
                    state["pins"][pname] = PinDef(name=pname, direction=PinDirection.INPUT)

    @staticmethod
    def _extract_range_from_toks(toks: list[VerilogCellToken]) -> BitRange | None:
        for i, t in enumerate(toks):
            if t.value == "[" and i + 4 < len(toks) and toks[i + 2].value == ":" and toks[i + 4].value == "]":
                try:
                    return BitRange(int(toks[i + 1].value), int(toks[i + 3].value))
                except ValueError:
                    return None
        return None

    def _parse_port_decl_stmt(self, dir_kw: str, state: dict[str, Any]) -> None:
        self._advance()
        toks = self._skip_until({";"})
        self._expect("PUNCT", ";")
        direction = PinDirection(dir_kw)
        br = self._extract_range_from_toks(toks)
        is_reg = False
        for t in toks:
            if t.kind == "IDENT":
                if t.value == "reg":
                    is_reg = True
                    continue
                if t.value in ("wire", "signed"):
                    continue
                existing = state["pins"].get(t.value)
                state["pins"][t.value] = PinDef(
                    name=t.value,
                    direction=direction,
                    bit_range=br or (existing.bit_range if existing else None),
                )
                if is_reg:
                    state["regs"].add(t.value)

    def _parse_net_decl_stmt(self, kw: str, state: dict[str, Any]) -> None:
        self._advance()
        toks = self._skip_until({";"})
        self._expect("PUNCT", ";")
        target_set = state["regs"] if kw == "reg" else state["wires"]
        skip_bracket = False
        for t in toks:
            if t.value == "[":
                skip_bracket = True
            elif t.value == "]":
                skip_bracket = False
            elif not skip_bracket and t.kind == "IDENT" and t.value not in ("signed",):
                target_set.add(t.value)

    def _parse_assign_stmt(self, state: dict[str, Any]) -> None:
        self._advance()  # assign
        if self._peek().value == "#":
            self._advance()
            if self._peek().value == "(":
                self._read_paren_group()
            else:
                self._advance()
        stmt = self._skip_until({";"})
        self._expect("PUNCT", ";")
        eq_idx = next((i for i, t in enumerate(stmt) if t.value == "="), None)
        if eq_idx is None or eq_idx == 0:
            return
        lhs = stmt[0].value
        rhs_toks = stmt[eq_idx + 1 :]
        rhs_str = self._join_expr_tokens(rhs_toks)
        state["assigns"].append((lhs, rhs_str))
        state["primitives"].append({"op": "assign", "lhs": lhs, "rhs": rhs_str})

    def _parse_gate_primitive_stmt(self, state: dict[str, Any]) -> None:
        gate_op = self._advance().value
        if self._peek().value == "#":
            self._advance()
            if self._peek().value == "(":
                self._read_paren_group()
            else:
                self._advance()
        if self._peek().kind == "IDENT":
            self._advance()  # optional gate instance name
        arg_toks = self._read_paren_group()
        self._expect("PUNCT", ";")
        args = [
            self._join_expr_tokens(part)
            for part in self._split_commas(arg_toks)
            if part
        ]
        state["primitives"].append({"op": gate_op, "args": args})

    def _parse_udp_or_inst_stmt(
        self,
        known_udps: dict[str, UdpDef],
        state: dict[str, Any],
    ) -> None:
        type_tok = self._advance()
        if self._peek().value == "#":
            self._advance()
            if self._peek().value == "(":
                self._read_paren_group()
            else:
                self._advance()
        if self._peek().kind != "IDENT":
            self._skip_until({";"})
            if self._peek().value == ";":
                self._advance()
            return
        inst_tok = self._advance()
        arg_toks = self._read_paren_group() if self._peek().value == "(" else []
        self._expect("PUNCT", ";")

        args = [
            self._join_expr_tokens(part)
            for part in self._split_commas(arg_toks)
            if part
        ]
        prim_entry: dict[str, Any] = {
            "op": type_tok.value,
            "instance": inst_tok.value,
            "args": args,
        }

        if type_tok.value in known_udps:
            udp = known_udps[type_tok.value]
            prim_entry["udp"] = udp.to_dict()
            state["attributes"].setdefault("udps", []).append(udp.to_dict())
            if udp.is_sequential:
                state["is_sequential"] = True
                out_sig = args[0] if args else udp.output_pin
                has_edge = any(
                    any("(" in cell or cell in ("r", "f", "p", "n") for cell in row.inputs)
                    for row in udp.rows
                )
                if has_edge:
                    state["ff_state_pins"] = (out_sig, f"{out_sig}N")
                    # Detect clock pin from edge position in UDP table
                    for idx, in_name in enumerate(udp.input_pins):
                        if any(
                            idx < len(row.inputs) and ("(" in row.inputs[idx] or row.inputs[idx] in ("r", "f", "p", "n"))
                            for row in udp.rows
                        ):
                            sig_arg = args[idx + 1] if idx + 1 < len(args) else in_name
                            state["pin_flags"].setdefault(sig_arg, {})["is_clock"] = True
                else:
                    state["attributes"]["is_latch"] = True
                    state["latch_state_pins"] = (out_sig, f"{out_sig}N")

        state["primitives"].append(prim_entry)

    def _parse_always_block(self, state: dict[str, Any]) -> None:
        self._advance()  # always
        sens_toks: list[VerilogCellToken] = []
        if self._peek().value == "@":
            self._advance()
            if self._peek().value == "(":
                sens_toks = self._read_paren_group()
            elif self._peek().value == "*":
                self._advance()
                sens_toks = [VerilogCellToken("OP", "*", 0, 0, 0, 0)]

        body_toks = self._read_stmt_or_block_tokens()
        sens_str = self._join_expr_tokens(sens_toks)
        body_str = self._join_expr_tokens(body_toks)

        info: dict[str, Any] = {
            "sensitivity": sens_str,
            "body": body_str,
        }

        # Analyze edge-triggered vs level-sensitive behavioral constructs
        edges: list[tuple[str, str]] = []
        for idx, tok in enumerate(sens_toks):
            if tok.value in ("posedge", "negedge") and idx + 1 < len(sens_toks):
                edges.append((tok.value, sens_toks[idx + 1].value))

        if edges:
            state["is_sequential"] = True
            # Detect async set/reset pins from top-level if (...) constant assignments
            async_pins: set[str] = set()
            for m in re.finditer(
                r"\bif\s*\(\s*(!|~)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*([A-Za-z_][A-Za-z0-9_]*)\s*<=\s*(1'b[01]|[01])",
                body_str,
            ):
                neg, sig, _lhs, val = m.groups()
                async_pins.add(sig)
                if val.endswith("0"):
                    state["pin_flags"].setdefault(sig, {})["is_async_reset"] = True
                    info["reset_pin"] = sig
                    info["reset_active_low"] = bool(neg)
                else:
                    state["pin_flags"].setdefault(sig, {})["is_async_set"] = True
                    info["set_pin"] = sig
                    info["set_active_low"] = bool(neg)

            clk_candidates = [(pol, pin) for pol, pin in edges if pin not in async_pins]
            if not clk_candidates:
                clk_candidates = [edges[0]]
            clk_pol, clk_pin = clk_candidates[0]
            state["pin_flags"].setdefault(clk_pin, {})["is_clock"] = True
            info["clock_pin"] = clk_pin
            info["clock_edge"] = "fall" if clk_pol == "negedge" else "rise"

            # Detect muxed scan flop inside always_ff/always @(posedge ...)
            # Form 1: Q <= SE ? SI : D
            m_tern = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*<=\s*([A-Za-z_][A-Za-z0-9_]*)\s*\?\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)",
                body_str,
            )
            # Form 2: if (SE) Q <= SI; else Q <= D;
            m_ifelse = re.search(
                r"else\s+if\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*([A-Za-z_][A-Za-z0-9_]*)\s*<=\s*([A-Za-z_][A-Za-z0-9_]*)\s*;\s*else\s+\2\s*<=\s*([A-Za-z_][A-Za-z0-9_]*)",
                body_str,
            ) or re.search(
                r"\bif\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*([A-Za-z_][A-Za-z0-9_]*)\s*<=\s*([A-Za-z_][A-Za-z0-9_]*)\s*;\s*else\s+\2\s*<=\s*([A-Za-z_][A-Za-z0-9_]*)",
                body_str,
            )
            if m_tern:
                q_reg, se_pin, si_pin, _d_pin = m_tern.groups()
                state["is_scan"] = True
                state["pin_flags"].setdefault(se_pin, {})["is_scan_enable"] = True
                state["pin_flags"].setdefault(si_pin, {})["is_scan_in"] = True
                state["pin_flags"].setdefault(q_reg, {})["is_scan_out"] = True
                state["ff_state_pins"] = (q_reg, f"{q_reg}N")
            elif m_ifelse:
                se_pin, q_reg, si_pin, _d_pin = m_ifelse.groups()
                if se_pin not in async_pins:
                    state["is_scan"] = True
                    state["pin_flags"].setdefault(se_pin, {})["is_scan_enable"] = True
                    state["pin_flags"].setdefault(si_pin, {})["is_scan_in"] = True
                    state["pin_flags"].setdefault(q_reg, {})["is_scan_out"] = True
            if state["ff_state_pins"] is None:
                m_lhs = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*<=", body_str)
                q_sig = m_lhs.group(1) if m_lhs else "Q"
                state["ff_state_pins"] = (q_sig, f"{q_sig}N")
        else:
            # Level-sensitive latch check: `if (G) Q <= D;` (or `=`) without else
            if re.search(r"\bif\s*\(", body_str) and not re.search(r"\belse\b", body_str):
                state["is_sequential"] = True
                state["attributes"]["is_latch"] = True
                m_lhs = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:<=|=)", body_str)
                q_sig = m_lhs.group(1) if m_lhs else "Q"
                state["latch_state_pins"] = (q_sig, f"{q_sig}N")

        state["behavioral"].append(info)
        state["attributes"]["behavioral_always"] = state["behavioral"]

    def _skip_stmt_or_block(self) -> None:
        self._read_stmt_or_block_tokens()

    def _read_stmt_or_block_tokens(self) -> list[VerilogCellToken]:
        out: list[VerilogCellToken] = []
        if self._peek().value == "begin":
            depth = 0
            while self._peek().kind != "EOF":
                tok = self._advance()
                out.append(tok)
                if tok.value == "begin":
                    depth += 1
                elif tok.value == "end":
                    depth -= 1
                    if depth == 0:
                        break
            return out

        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.value == "begin":
                out.extend(self._read_stmt_or_block_tokens())
                if self._peek().value == "else":
                    out.append(self._advance())
                    out.extend(self._read_stmt_or_block_tokens())
                break
            out.append(self._advance())
            if tok.value == ";":
                if self._peek().value == "else":
                    out.append(self._advance())
                    out.extend(self._read_stmt_or_block_tokens())
                break
        return out

    def _parse_specify_block(self, state: dict[str, Any]) -> None:
        spec_tok = self._advance()  # specify
        start_off = spec_tok.end_offset
        end_tok = spec_tok
        while self._peek().kind != "EOF":
            tok = self._advance()
            if tok.kind == "IDENT" and tok.value == "endspecify":
                end_tok = tok
                break
        if end_tok is spec_tok:
            raise self._error("Unterminated 'specify ... endspecify' block.", spec_tok)

        raw = self.text[start_off : end_tok.start_offset]
        cleaned = re.sub(r"//[^\n]*", "", raw)
        cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)

        for stmt in cleaned.split(";"):
            s = stmt.strip()
            if not s or s.startswith("specparam"):
                continue
            state["specify"].append(s)
            # Parse timing checks: $setup(data, posedge clk, 0.15)
            m_chk = re.match(r"^\$(setup|hold|setuphold)\s*\((.+)\)$", s)
            if m_chk:
                chk_type, body = m_chk.groups()
                parts = [p.strip() for p in body.split(",")]
                if len(parts) >= 3:
                    data_pin = parts[0].split()[-1]
                    clk_pin = parts[1].split()[-1]
                    try:
                        limit_val = float(parts[2].split(":")[0])
                    except ValueError:
                        limit_val = None
                    arc = TimingArc(
                        related_pin=clk_pin,
                        timing_type=chk_type,
                        setup_time=limit_val if "setup" in chk_type else None,
                        hold_time=limit_val if "hold" in chk_type else None,
                    )
                    state["timing_arcs"].setdefault(data_pin, []).append(arc)
                continue

            # Parse path delays: (A => Y) = (0.1, 0.12) or (posedge CK => (Q +: D)) = ...
            m_path = re.search(
                r"\((?:posedge\s+|negedge\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:=>|\*>)\s*\(?([A-Za-z_][A-Za-z0-9_]*).*?=\s*\(?([0-9.,:\s]+)\)?$",
                s,
            )
            if m_path:
                src_pin, dst_pin, delay_str = m_path.groups()
                nums: list[float] = []
                for chunk in delay_str.split(","):
                    try:
                        nums.append(float(chunk.strip().split(":")[0]))
                    except ValueError:
                        pass
                rise = (nums[0], nums[0], nums[0]) if nums else None
                fall = (nums[1], nums[1], nums[1]) if len(nums) >= 2 else rise
                arc = TimingArc(
                    related_pin=src_pin,
                    timing_type="combinational" if "=>" in s and "posedge" not in s else "rising_edge",
                    rise_delay=rise,
                    fall_delay=fall,
                )
                state["timing_arcs"].setdefault(dst_pin, []).append(arc)

        if state["specify"]:
            state["attributes"]["specify"] = state["specify"]

    def _finalize_cell_metadata(self, state: dict[str, Any]) -> None:
        # Synthesize combinational Boolean functions / three_state from gate primitives & assign
        wire_exprs: dict[str, str] = {}
        pin_funcs: dict[str, str] = {}
        pin_tristates: dict[str, str] = {}

        def resolve(sig: str) -> str:
            return wire_exprs.get(sig, sig)

        for lhs, rhs in state["assigns"]:
            # Detect ternary tri-state: OE ? D : 1'bz (or OE_N ? 1'bz : D)
            m_tri = re.match(
                r"^\s*(!?\s*[A-Za-z_][A-Za-z0-9_]*)\s*\?\s*([^:]+)\s*:\s*(.+)\s*$",
                rhs,
            )
            if m_tri and ("z" in m_tri.group(2).lower() or "z" in m_tri.group(3).lower()):
                cond, t_br, f_br = (g.strip() for g in m_tri.groups())
                if "z" in f_br.lower():
                    data_expr = resolve(t_br)
                    ts_expr = f"!({cond})" if not cond.startswith("!") else cond[1:].strip()
                else:
                    data_expr = resolve(f_br)
                    ts_expr = cond
                en_pin = cond.lstrip("!~ ").strip()
                state["pin_flags"].setdefault(en_pin, {})["is_output_enable"] = True
                pin_funcs[lhs] = data_expr
                pin_tristates[lhs] = ts_expr
            elif lhs in state["wires"]:
                wire_exprs[lhs] = f"({rhs})"
            else:
                pin_funcs[lhs] = rhs

        for prim in state["primitives"]:
            op = prim["op"].lower()
            if op not in _GATE_PRIMITIVES or not prim["args"]:
                continue
            args = prim["args"]
            out_sig = args[0]
            in_args = [resolve(a) for a in args[1:]]
            expr: str | None = None
            ts_expr: str | None = None

            if op == "buf" and len(in_args) == 1:
                expr = in_args[0]
            elif op == "not" and len(in_args) == 1:
                expr = f"!({in_args[0]})"
            elif op == "and" and len(in_args) >= 2:
                expr = f"({' & '.join(in_args)})"
            elif op == "nand" and len(in_args) >= 2:
                expr = f"!({' & '.join(in_args)})"
            elif op == "or" and len(in_args) >= 2:
                expr = f"({' | '.join(in_args)})"
            elif op == "nor" and len(in_args) >= 2:
                expr = f"!({' | '.join(in_args)})"
            elif op == "xor" and len(in_args) >= 2:
                expr = f"({' ^ '.join(in_args)})"
            elif op == "xnor" and len(in_args) >= 2:
                expr = f"!({' ^ '.join(in_args)})"
            elif op in ("bufif1", "bufif0", "notif1", "notif0") and len(in_args) == 2:
                data_in, en_in = in_args
                expr = f"!({data_in})" if op.startswith("not") else data_in
                ts_expr = f"!({en_in})" if op.endswith("1") else en_in
                state["pin_flags"].setdefault(args[2], {})["is_output_enable"] = True

            if expr is not None:
                if out_sig in state["wires"]:
                    wire_exprs[out_sig] = expr
                else:
                    pin_funcs[out_sig] = expr
            if ts_expr is not None:
                pin_tristates[out_sig] = ts_expr

        # Merge functions, three_state, timing arcs, and pin flags into PinDef objects
        for pname, pin in list(state["pins"].items()):
            flags = state["pin_flags"].get(pname, {})
            arcs = tuple(state["timing_arcs"].get(pname, ()))
            state["pins"][pname] = replace(
                pin,
                function=pin_funcs.get(pname, pin.function),
                three_state=pin_tristates.get(pname, pin.three_state),
                is_clock=flags.get("is_clock", pin.is_clock),
                is_async_set=flags.get("is_async_set", pin.is_async_set),
                is_async_reset=flags.get("is_async_reset", pin.is_async_reset),
                is_scan_in=flags.get("is_scan_in", pin.is_scan_in),
                is_scan_out=flags.get("is_scan_out", pin.is_scan_out),
                is_scan_enable=flags.get("is_scan_enable", pin.is_scan_enable),
                is_output_enable=flags.get("is_output_enable", pin.is_output_enable),
                timing_arcs=arcs or pin.timing_arcs,
            )

    @staticmethod
    def _split_commas(toks: list[VerilogCellToken]) -> list[list[VerilogCellToken]]:
        groups: list[list[VerilogCellToken]] = [[]]
        depth = 0
        for t in toks:
            if t.value in ("(", "["):
                depth += 1
            elif t.value in (")", "]"):
                depth = max(0, depth - 1)
            if t.value == "," and depth == 0:
                groups.append([])
            else:
                groups[-1].append(t)
        return groups

    @staticmethod
    def _join_expr_tokens(toks: list[VerilogCellToken]) -> str:
        parts: list[str] = []
        for idx, t in enumerate(toks):
            if idx == 0:
                parts.append(t.value)
                continue
            prev = toks[idx - 1]
            if t.value in ("(", ")", "[", "]", ",", ";") or prev.value in ("(", "[", "!", "~"):
                parts.append(t.value)
            else:
                parts.append(f" {t.value}")
        return "".join(parts)


def parse_verilog_cell_text(
    text: str,
    *,
    library: str = "verilog_sim",
    filename: str = "<verilog_lib>",
) -> VerilogCellParseResult:
    """Parse Verilog cell library source text into ``VerilogCellParseResult``."""
    return VerilogCellParser(text, library=library, filename=filename).parse()


def parse_verilog_cell_file(
    path: str | Path,
    library: str | None = None,
) -> VerilogCellParseResult:
    """Parse a Verilog cell/UDP simulation library file from disk."""
    p = Path(path)
    if not p.is_file():
        raise LibraryError(f"Verilog simulation library file not found: {p}", code="LIB-404")
    return parse_verilog_cell_text(
        p.read_text(encoding="utf-8"),
        library=library or p.stem,
        filename=str(p),
    )


def register_verilog_cell_parser(registry: CellLibraryRegistry) -> None:
    """Attach the ``verilog`` cell parser to a ``CellLibraryRegistry`` instance."""
    registry.register_parser(
        "verilog",
        lambda path, lib: parse_verilog_cell_file(path, library=lib).cells,
    )


def load_simulation_library_sources(
    registry: CellLibraryRegistry,
    sources: Iterable[str | Path],
    *,
    library: str | None = None,
    replace_existing: bool = False,
) -> list[CellDef]:
    """Load one or more Verilog simulation cell files (``set_simulation_library_sources``)."""
    register_verilog_cell_parser(registry)
    loaded: list[CellDef] = []
    for src in sources:
        p = Path(src)
        if not p.is_file():
            raise LibraryError(f"Simulation library source not found: {p}", code="LIB-404")
        lib_name = library or p.stem
        if replace_existing:
            registry.delete_cell_library(lib_name)
        res = parse_verilog_cell_file(p, library=lib_name)
        loaded.extend(registry.register_cells(res.cells, library=lib_name))
    return loaded


__all__ = [
    "UdpDef",
    "UdpRow",
    "VerilogCellLexer",
    "VerilogCellParseResult",
    "VerilogCellParser",
    "VerilogCellToken",
    "load_simulation_library_sources",
    "parse_verilog_cell_file",
    "parse_verilog_cell_text",
    "register_verilog_cell_parser",
]
