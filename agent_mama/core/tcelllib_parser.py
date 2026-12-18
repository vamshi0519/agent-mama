"""Tessent ``.tcelllib`` lexer and recursive-descent parser.

Layer 1 module: imports Python stdlib, Layer 0 (``agent_mama.errors``),
``agent_mama.core.models``, and ``agent_mama.core.library_parser``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    CellDef,
    CellRole,
    PinDef,
    PinDirection,
)
from agent_mama.errors import LibraryError, SourceSpan


@dataclass(frozen=True, slots=True)
class TcelllibToken:
    """Single lexical token with source coordinates."""

    kind: str  # IDENT, NUMBER, STRING, OP, PUNCT, EOF
    value: str
    line: int
    col: int


_SINGLE_PUNCT = frozenset("(){}[];:,=")
_EXPR_OPS = frozenset("!~'&|+^*")


class TcelllibLexer:
    """Tokenizer for Tessent ``.tcelllib`` files supporting ``//`` and ``/* */`` comments."""

    def __init__(self, text: str, *, filename: str = "<tcelllib>") -> None:
        self.text = text
        self.filename = filename

    def tokenize(self) -> list[TcelllibToken]:
        tokens: list[TcelllibToken] = []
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
                        "Unterminated /* ... */ block comment in .tcelllib.",
                        code="LIB-020",
                        span=SourceSpan(self.filename, start_line, start_col),
                    )
                continue

            # Quoted string "..."
            if ch == '"':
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
                        "Unterminated string literal in .tcelllib.",
                        code="LIB-021",
                        span=SourceSpan(self.filename, start_line, start_col),
                    )
                tokens.append(TcelllibToken("STRING", "".join(chars), start_line, start_col))
                continue

            # Two-character logical operators && || == !=
            if i + 1 < n and text[i : i + 2] in ("&&", "||", "==", "!="):
                tokens.append(TcelllibToken("OP", text[i : i + 2], line, col))
                i += 2
                col += 2
                continue

            if ch in _SINGLE_PUNCT:
                tokens.append(TcelllibToken("PUNCT", ch, line, col))
                i += 1
                col += 1
                continue

            if ch in _EXPR_OPS:
                tokens.append(TcelllibToken("OP", ch, line, col))
                i += 1
                col += 1
                continue

            # Numbers (including Verilog-like 1'b0 / floats)
            if ch.isdigit():
                start = i
                start_col = col
                while i < n and (text[i].isalnum() or text[i] in "._'"):
                    i += 1
                    col += 1
                tokens.append(TcelllibToken("NUMBER", text[start:i], line, start_col))
                continue

            # Identifiers (including leading _ or $)
            if ch.isalpha() or ch in "_$":
                start = i
                start_col = col
                while i < n and (text[i].isalnum() or text[i] in "_$"):
                    i += 1
                    col += 1
                tokens.append(TcelllibToken("IDENT", text[start:i], line, start_col))
                continue

            raise LibraryError(
                f"Unexpected character '{ch}' in .tcelllib.",
                code="LIB-022",
                span=SourceSpan(self.filename, line, col),
            )

        tokens.append(TcelllibToken("EOF", "", line, col))
        return tokens


@dataclass(slots=True)
class TcelllibParseResult:
    """Complete output of parsing a ``.tcelllib`` source."""

    cells: list[CellDef] = field(default_factory=list)
    dft_cell_selections: dict[str, list[str]] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


_CELL_TYPE_TO_ROLE: dict[str, CellRole] = {
    "buf": CellRole.BUF,
    "buffer": CellRole.BUF,
    "inv": CellRole.INV,
    "inverter": CellRole.INV,
    "and": CellRole.AND,
    "or": CellRole.OR,
    "nand": CellRole.NAND,
    "nor": CellRole.NOR,
    "xor": CellRole.XOR,
    "xnor": CellRole.XNOR,
    "mux": CellRole.MUX,
    "aoi": CellRole.AOI,
    "oai": CellRole.OAI,
    "dff": CellRole.DFF,
    "ff": CellRole.DFF,
    "sdff": CellRole.SDFF,
    "scan_ff": CellRole.SDFF,
    "dlat": CellRole.DLAT,
    "latch": CellRole.DLAT,
    "icg": CellRole.ICG,
    "clock_gater": CellRole.ICG,
    "cgc": CellRole.ICG,
    "lockup_latch": CellRole.LOCKUP_LATCH,
    "lockup_flop": CellRole.LOCKUP_FLOP,
    "tristate": CellRole.TRISTATE,
    "ts": CellRole.TRISTATE,
    "bus_keeper": CellRole.BUS_KEEPER,
    "tie0": CellRole.TIE0,
    "tie1": CellRole.TIE1,
    "ram": CellRole.RAM,
    "memory": CellRole.RAM,
    "pad": CellRole.PAD,
    "blackbox": CellRole.BLACKBOX,
}


class TcelllibParser:
    """Recursive-descent parser for Tessent ``.tcelllib`` libraries."""

    def __init__(
        self,
        text: str,
        *,
        library: str = "default",
        filename: str = "<tcelllib>",
    ) -> None:
        self.library = library
        self.filename = filename
        self.tokens = TcelllibLexer(text, filename=filename).tokenize()
        self.pos = 0

    def _peek(self, offset: int = 0) -> TcelllibToken:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _advance(self) -> TcelllibToken:
        tok = self._peek()
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def _error(self, message: str, tok: TcelllibToken | None = None) -> LibraryError:
        t = tok or self._peek()
        return LibraryError(
            message,
            code="LIB-023",
            span=SourceSpan(self.filename, t.line, t.col),
        )

    def _expect_punct(self, value: str) -> TcelllibToken:
        tok = self._peek()
        if tok.kind != "PUNCT" or tok.value != value:
            raise self._error(f"Expected '{value}', got '{tok.value or tok.kind}'.", tok)
        return self._advance()

    def _expect_ident(self) -> TcelllibToken:
        tok = self._peek()
        if tok.kind != "IDENT":
            raise self._error(f"Expected identifier, got '{tok.value or tok.kind}'.", tok)
        return self._advance()

    def _matching_close(self, open_delim: str) -> str:
        return ")" if open_delim == "(" else "}"

    def _read_tokens_until_semicolon(self) -> list[TcelllibToken]:
        """Collect tokens up to the terminating ';' (respecting nested parens)."""
        collected: list[TcelllibToken] = []
        depth = 0
        while True:
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unexpected EOF while scanning statement (missing ';').", tok)
            if tok.kind == "PUNCT" and tok.value == "(":
                depth += 1
            elif tok.kind == "PUNCT" and tok.value == ")":
                if depth == 0:
                    break
                depth -= 1
            elif tok.kind == "PUNCT" and tok.value == ";" and depth == 0:
                self._advance()
                break
            elif tok.kind == "PUNCT" and tok.value == "}" and depth == 0:
                break
            collected.append(self._advance())
        return collected

    def _tokens_to_expr(self, toks: list[TcelllibToken]) -> str:
        if len(toks) == 1 and toks[0].kind == "STRING":
            return toks[0].value
        parts: list[str] = []
        for idx, tok in enumerate(toks):
            if idx == 0:
                parts.append(tok.value)
                continue
            prev = toks[idx - 1]
            no_space_before = tok.value in ("(", ")", "[", "]", ",", "'", ";")
            no_space_after = prev.value in ("(", "[", "!", "~")
            if no_space_before or no_space_after:
                parts.append(tok.value)
            else:
                parts.append(f" {tok.value}")
        return "".join(parts)

    def _parse_port_header(self) -> list[str]:
        self._expect_punct("(")
        names: list[str] = []
        while not (self._peek().kind == "PUNCT" and self._peek().value == ")"):
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated port list.", tok)
            if tok.kind == "PUNCT" and tok.value == ",":
                self._advance()
                continue
            if tok.kind == "IDENT":
                name_tok = self._advance()
                # Optional bus slice [msb:lsb]
                if self._peek().kind == "PUNCT" and self._peek().value == "[":
                    while not (self._peek().kind == "PUNCT" and self._peek().value == "]"):
                        if self._peek().kind == "EOF":
                            raise self._error("Unterminated bit range in header.", self._peek())
                        self._advance()
                    self._advance()
                names.append(name_tok.value)
                continue
            raise self._error(f"Unexpected token '{tok.value}' in port list.", tok)
        self._expect_punct(")")
        return names

    def parse(self) -> TcelllibParseResult:
        result = TcelllibParseResult()
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind != "IDENT":
                raise self._error(f"Expected top-level declaration, got '{tok.value}'.", tok)

            kw = tok.value.lower()
            if kw == "model":
                result.cells.append(self._parse_model())
            elif kw == "dft_cell_selection":
                self._parse_dft_cell_selection(result.dft_cell_selections)
            else:
                # Top-level library metadata attribute or block
                key_tok = self._advance()
                nxt = self._peek()
                if nxt.kind == "PUNCT" and nxt.value in ("=", ":"):
                    self._advance()
                    val_toks = self._read_tokens_until_semicolon()
                    result.metadata[key_tok.value] = self._tokens_to_expr(val_toks)
                elif nxt.kind == "PUNCT" and nxt.value in ("(", "{"):
                    self._skip_balanced_block()
                    if self._peek().kind == "PUNCT" and self._peek().value == ";":
                        self._advance()
                else:
                    self._read_tokens_until_semicolon()
        return result

    def _skip_balanced_block(self) -> None:
        open_tok = self._advance()
        close_ch = self._matching_close(open_tok.value)
        depth = 1
        while depth > 0:
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated block.", tok)
            if tok.kind == "PUNCT" and tok.value == open_tok.value:
                depth += 1
            elif tok.kind == "PUNCT" and tok.value == close_ch:
                depth -= 1
            self._advance()

    def _parse_dft_cell_selection(self, target: dict[str, list[str]]) -> None:
        self._advance()  # dft_cell_selection
        if self._peek().kind == "PUNCT" and self._peek().value == "(":
            # Either header name/args followed by block, or single (...) body
            saved = self.pos
            self._skip_balanced_block()
            has_second_block = self._peek().kind == "PUNCT" and self._peek().value in ("(", "{")
            self.pos = saved
            if has_second_block:
                self._skip_balanced_block()

        if self._peek().kind == "PUNCT" and self._peek().value in ("(", "{"):
            open_tok = self._advance()
            close_ch = self._matching_close(open_tok.value)
            while not (self._peek().kind == "PUNCT" and self._peek().value == close_ch):
                if self._peek().kind == "EOF":
                    raise self._error("Unterminated dft_cell_selection block.", self._peek())
                key_tok = self._expect_ident()
                if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
                    self._advance()
                elif self._peek().kind == "PUNCT" and self._peek().value == "(":
                    # Sub-directive like cell_selection (...)
                    vals = self._parse_port_header()
                    target.setdefault(key_tok.value, []).extend(vals)
                    if self._peek().kind == "PUNCT" and self._peek().value == ";":
                        self._advance()
                    continue
                val_toks = self._read_tokens_until_semicolon()
                cells = [t.value for t in val_toks if t.kind in ("IDENT", "STRING")]
                target.setdefault(key_tok.value, []).extend(cells)
            self._expect_punct(close_ch)
        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()

    def _parse_model(self) -> CellDef:
        model_tok = self._advance()  # model
        name_tok = self._expect_ident()
        port_names = self._parse_port_header()

        if self._peek().kind not in ("PUNCT",) or self._peek().value not in ("(", "{"):
            raise self._error(f"Expected '(' or '{{' for model '{name_tok.value}' body.")

        open_tok = self._advance()
        close_ch = self._matching_close(open_tok.value)

        state: dict[str, Any] = {
            "pins": {},
            "interns": set(),
            "primitives": [],
            "assertions": [],
            "attributes": {},
            "cell_type": None,
            "area": 0.0,
            "footprint": None,
            "dont_use": False,
            "non_scan_equiv": None,
            "is_scan": False,
            "is_sequential": False,
            "ff_state_pins": None,
            "latch_state_pins": None,
        }

        while not (self._peek().kind == "PUNCT" and self._peek().value == close_ch):
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error(f"Unterminated model '{name_tok.value}'.", tok)
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue
            if tok.kind != "IDENT":
                raise self._error(f"Unexpected token '{tok.value}' inside model '{name_tok.value}'.", tok)

            kw = tok.value.lower()
            if kw in ("input", "output", "inout"):
                self._parse_pin_block(PinDirection(kw), state)
            elif kw == "intern":
                self._parse_intern_block(state)
            elif kw == "scan_definition":
                self._parse_scan_definition(state)
            elif kw in ("assert_shift", "assert_capture", "assert_pattern"):
                self._parse_assertion(kw, state)
            elif kw == "bus_keeper":
                self._parse_bus_keeper(state)
            elif kw == "primitive":
                self._advance()
                if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
                    self._advance()
                prim = self._parse_primitive_stmt(target_pin=None)
                state["primitives"].append(prim)
            else:
                self._parse_model_attribute_or_eqn(state)

        self._expect_punct(close_ch)
        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()

        # Ensure any ports declared only in model header exist cleanly
        for pname in port_names:
            if pname not in state["pins"]:
                state["pins"][pname] = PinDef(name=pname, direction=PinDirection.INPUT)

        self._synthesize_combinational_functions(state)

        cell_type_str = state["cell_type"]
        role = _CELL_TYPE_TO_ROLE.get(cell_type_str, CellRole.UNKNOWN) if cell_type_str else CellRole.UNKNOWN
        if cell_type_str:
            state["attributes"]["cell_type"] = cell_type_str
        is_seq = state["is_sequential"] or role in {
            CellRole.DFF,
            CellRole.SDFF,
            CellRole.DLAT,
            CellRole.ICG,
            CellRole.LOCKUP_LATCH,
            CellRole.LOCKUP_FLOP,
            CellRole.RAM,
        }
        is_scan = state["is_scan"] or role == CellRole.SDFF

        return CellDef(
            name=name_tok.value,
            library=self.library,
            role=role,
            pins=state["pins"],
            non_scan_equiv=state["non_scan_equiv"],
            area=state["area"],
            footprint=state["footprint"],
            dont_use=state["dont_use"],
            is_sequential=is_seq,
            is_scan=is_scan,
            ff_state_pins=state["ff_state_pins"],
            latch_state_pins=state["latch_state_pins"],
            assertions=tuple(state["assertions"]),
            primitives=tuple(state["primitives"]),
            attributes=state["attributes"],
            span=SourceSpan(self.filename, model_tok.line, model_tok.col),
        )

    def _parse_pin_name_list(self) -> list[tuple[str, BitRange | None]]:
        self._expect_punct("(")
        entries: list[tuple[str, BitRange | None]] = []
        while not (self._peek().kind == "PUNCT" and self._peek().value == ")"):
            if self._peek().kind == "EOF":
                raise self._error("Unterminated pin declaration list.", self._peek())
            if self._peek().kind == "PUNCT" and self._peek().value == ",":
                self._advance()
                continue
            pname = self._expect_ident().value
            br: BitRange | None = None
            if self._peek().kind == "PUNCT" and self._peek().value == "[":
                self._advance()
                msb = int(self._advance().value)
                if self._peek().kind == "PUNCT" and self._peek().value == ":":
                    self._advance()
                    lsb = int(self._advance().value)
                else:
                    lsb = msb
                self._expect_punct("]")
                br = BitRange(msb, lsb)
            entries.append((pname, br))
        self._expect_punct(")")
        return entries

    def _parse_pin_block(self, direction: PinDirection, state: dict[str, Any]) -> None:
        self._advance()  # input / output / inout
        pin_entries = self._parse_pin_name_list()

        pin_flags: dict[str, Any] = {
            "function": None,
            "three_state": None,
            "is_clock": False,
            "is_async_set": False,
            "is_async_reset": False,
            "is_scan_in": False,
            "is_scan_out": False,
            "is_scan_enable": False,
            "is_test_enable": False,
            "is_output_enable": False,
            "attributes": {},
        }

        if self._peek().kind == "PUNCT" and self._peek().value in ("(", "{"):
            open_tok = self._advance()
            close_ch = self._matching_close(open_tok.value)
            while not (self._peek().kind == "PUNCT" and self._peek().value == close_ch):
                tok = self._peek()
                if tok.kind == "EOF":
                    raise self._error("Unterminated pin block.", tok)
                if tok.kind == "PUNCT" and tok.value == ";":
                    self._advance()
                    continue
                attr_tok = self._expect_ident()
                attr_l = attr_tok.value.lower()
                if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
                    self._advance()
                    if attr_l == "primitive":
                        target = pin_entries[0][0] if len(pin_entries) == 1 else None
                        prim = self._parse_primitive_stmt(target_pin=target)
                        state["primitives"].append(prim)
                        self._apply_primitive_seq_flags(prim, state)
                        continue
                    val_toks = self._read_tokens_until_semicolon()
                    val_str = self._tokens_to_expr(val_toks)
                    self._apply_pin_attr(attr_l, val_str, pin_flags, state)
                elif self._peek().kind == "PUNCT" and self._peek().value == "(":
                    args = self._parse_paren_expr_list()
                    pin_flags["attributes"][attr_l] = args
                    self._apply_pin_flag(attr_l, pin_flags, state)
                    if self._peek().kind == "PUNCT" and self._peek().value == ";":
                        self._advance()
                else:
                    self._read_tokens_until_semicolon()
                    self._apply_pin_flag(attr_l, pin_flags, state)
            self._expect_punct(close_ch)

        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()

        for pname, br in pin_entries:
            existing: PinDef | None = state["pins"].get(pname)
            merged_attrs = dict(existing.attributes) if existing else {}
            merged_attrs.update(pin_flags["attributes"])
            state["pins"][pname] = PinDef(
                name=pname,
                direction=direction,
                function=pin_flags["function"] or (existing.function if existing else None),
                three_state=pin_flags["three_state"] or (existing.three_state if existing else None),
                bit_range=br or (existing.bit_range if existing else None),
                is_clock=pin_flags["is_clock"] or (existing.is_clock if existing else False),
                is_async_set=pin_flags["is_async_set"] or (existing.is_async_set if existing else False),
                is_async_reset=pin_flags["is_async_reset"] or (existing.is_async_reset if existing else False),
                is_scan_in=pin_flags["is_scan_in"] or (existing.is_scan_in if existing else False),
                is_scan_out=pin_flags["is_scan_out"] or (existing.is_scan_out if existing else False),
                is_scan_enable=pin_flags["is_scan_enable"] or (existing.is_scan_enable if existing else False),
                is_test_enable=pin_flags["is_test_enable"] or (existing.is_test_enable if existing else False),
                is_output_enable=pin_flags["is_output_enable"] or (existing.is_output_enable if existing else False),
                attributes=tuple(sorted(merged_attrs.items())),
            )

    def _apply_pin_flag(self, attr_l: str, pin_flags: dict[str, Any], state: dict[str, Any]) -> None:
        if attr_l == "clock":
            pin_flags["is_clock"] = True
        elif attr_l in ("set", "preset", "async_set"):
            pin_flags["is_async_set"] = True
        elif attr_l in ("reset", "clear", "async_reset"):
            pin_flags["is_async_reset"] = True
        elif attr_l == "scan_in":
            pin_flags["is_scan_in"] = True
        elif attr_l == "scan_out":
            pin_flags["is_scan_out"] = True
        elif attr_l == "scan_enable":
            pin_flags["is_scan_enable"] = True
        elif attr_l == "test_enable":
            pin_flags["is_test_enable"] = True
        elif attr_l == "output_enable":
            pin_flags["is_output_enable"] = True
        elif attr_l == "bus_keeper":
            pin_flags["attributes"]["bus_keeper"] = True
            state["attributes"]["bus_keeper"] = True
        elif attr_l in ("inverted", "active_low", "active_high"):
            pin_flags["attributes"][attr_l] = True
        else:
            pin_flags["attributes"][attr_l] = True

    def _apply_pin_attr(
        self,
        attr_l: str,
        val_str: str,
        pin_flags: dict[str, Any],
        state: dict[str, Any],
    ) -> None:
        if attr_l == "function":
            pin_flags["function"] = val_str
        elif attr_l in ("three_state", "tristate"):
            pin_flags["three_state"] = val_str
        elif attr_l == "clock":
            pin_flags["is_clock"] = True
            pin_flags["attributes"]["clock_edge"] = val_str
        elif attr_l in ("set", "preset", "async_set"):
            pin_flags["is_async_set"] = True
            pin_flags["attributes"]["set_polarity"] = val_str
        elif attr_l in ("reset", "clear", "async_reset"):
            pin_flags["is_async_reset"] = True
            pin_flags["attributes"]["reset_polarity"] = val_str
        elif attr_l == "bus_keeper":
            pin_flags["attributes"]["bus_keeper"] = val_str
            state["attributes"]["bus_keeper"] = True
        else:
            self._apply_pin_flag(attr_l, pin_flags, state)
            pin_flags["attributes"][attr_l] = val_str

    def _parse_intern_block(self, state: dict[str, Any]) -> None:
        self._advance()  # intern
        intern_entries = self._parse_pin_name_list()
        for name, _ in intern_entries:
            state["interns"].add(name)

        if self._peek().kind == "PUNCT" and self._peek().value in ("(", "{"):
            open_tok = self._advance()
            close_ch = self._matching_close(open_tok.value)
            while not (self._peek().kind == "PUNCT" and self._peek().value == close_ch):
                tok = self._peek()
                if tok.kind == "EOF":
                    raise self._error("Unterminated intern block.", tok)
                if tok.kind == "PUNCT" and tok.value == ";":
                    self._advance()
                    continue
                key_tok = self._expect_ident()
                key_l = key_tok.value.lower()
                if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
                    self._advance()
                    if key_l == "primitive":
                        target = intern_entries[0][0] if len(intern_entries) == 1 else None
                        prim = self._parse_primitive_stmt(target_pin=target)
                        state["primitives"].append(prim)
                        self._apply_primitive_seq_flags(prim, state)
                    else:
                        val_toks = self._read_tokens_until_semicolon()
                        expr = self._tokens_to_expr(val_toks)
                        if len(intern_entries) == 1 and key_l == "function":
                            state["primitives"].append(
                                {"op": "_expr", "args": [expr, intern_entries[0][0]], "target": intern_entries[0][0]}
                            )
                else:
                    self._read_tokens_until_semicolon()
            self._expect_punct(close_ch)

        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()

    def _parse_primitive_stmt(self, *, target_pin: str | None) -> dict[str, Any]:
        op_tok = self._expect_ident()
        args = self._parse_paren_expr_list()
        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()
        return {"op": op_tok.value, "args": args, "target": target_pin}

    def _parse_paren_expr_list(self) -> list[str]:
        self._expect_punct("(")
        args: list[str] = []
        current: list[TcelllibToken] = []
        depth = 0
        while True:
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated parenthesized argument list.", tok)
            if tok.kind == "PUNCT" and tok.value == "(" :
                depth += 1
                current.append(self._advance())
                continue
            if tok.kind == "PUNCT" and tok.value == ")":
                if depth == 0:
                    if current:
                        args.append(self._tokens_to_expr(current))
                    self._advance()
                    break
                depth -= 1
                current.append(self._advance())
                continue
            if tok.kind == "PUNCT" and tok.value == "," and depth == 0:
                args.append(self._tokens_to_expr(current))
                current = []
                self._advance()
                continue
            current.append(self._advance())
        return args

    def _apply_primitive_seq_flags(self, prim: dict[str, Any], state: dict[str, Any]) -> None:
        op = prim["op"].lower()
        if op in ("_dff", "dff"):
            state["is_sequential"] = True
            target = prim.get("target") or "IQ"
            if state["ff_state_pins"] is None:
                state["ff_state_pins"] = (target, f"{target}N")
        elif op in ("_dlat", "_latch", "dlat", "latch"):
            state["is_sequential"] = True
            state["attributes"]["is_latch"] = True
            target = prim.get("target") or "IQ"
            if state["latch_state_pins"] is None:
                state["latch_state_pins"] = (target, f"{target}N")

    def _parse_scan_definition(self, state: dict[str, Any]) -> None:
        self._advance()  # scan_definition
        state["is_scan"] = True
        state["is_sequential"] = True

        if self._peek().kind not in ("PUNCT",) or self._peek().value not in ("(", "{"):
            raise self._error("Expected '(' or '{' after scan_definition.")
        open_tok = self._advance()
        close_ch = self._matching_close(open_tok.value)

        scan_meta: dict[str, str] = {}
        while not (self._peek().kind == "PUNCT" and self._peek().value == close_ch):
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated scan_definition block.", tok)
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue
            key_tok = self._expect_ident()
            key_l = key_tok.value.lower()
            if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
                self._advance()
            val_toks = self._read_tokens_until_semicolon()
            val_str = self._tokens_to_expr(val_toks)
            scan_meta[key_l] = val_str

            pin_token = val_str.split(",")[0].strip().lstrip("!~")
            if key_l == "non_scan_equiv":
                state["non_scan_equiv"] = val_str
            elif key_l == "type":
                state["attributes"]["scan_type"] = val_str
            elif key_l == "scan_in":
                self._mark_pin_flag(state, pin_token, is_scan_in=True)
            elif key_l == "scan_enable":
                self._mark_pin_flag(state, pin_token, is_scan_enable=True)
            elif key_l == "scan_out":
                self._mark_pin_flag(state, pin_token, is_scan_out=True)
                if val_str.strip().startswith(("!", "~")):
                    state["attributes"]["scan_out_inverted"] = True
            elif key_l == "clock":
                self._mark_pin_flag(state, pin_token, is_clock=True)

        self._expect_punct(close_ch)
        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()
        state["attributes"]["scan_definition"] = scan_meta

    def _mark_pin_flag(self, state: dict[str, Any], pin_name: str, **flags: bool) -> None:
        existing: PinDef | None = state["pins"].get(pin_name)
        if existing is None:
            return
        state["pins"][pin_name] = replace(existing, **flags)

    def _parse_assertion(self, kw: str, state: dict[str, Any]) -> None:
        self._advance()
        if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
            self._advance()
        if self._peek().kind == "PUNCT" and self._peek().value == "(":
            args = self._parse_paren_expr_list()
            expr = ", ".join(args)
            if self._peek().kind == "PUNCT" and self._peek().value == ";":
                self._advance()
        else:
            expr = self._tokens_to_expr(self._read_tokens_until_semicolon())
        state["assertions"].append(f"{kw}: {expr}")

    def _parse_bus_keeper(self, state: dict[str, Any]) -> None:
        self._advance()
        state["attributes"]["bus_keeper"] = True
        if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
            self._advance()
            val = self._tokens_to_expr(self._read_tokens_until_semicolon())
            state["attributes"]["bus_keeper_value"] = val
        elif self._peek().kind == "PUNCT" and self._peek().value == "(":
            args = self._parse_paren_expr_list()
            state["attributes"]["bus_keeper_pins"] = args
            if self._peek().kind == "PUNCT" and self._peek().value == ";":
                self._advance()
        else:
            self._read_tokens_until_semicolon()

    def _parse_model_attribute_or_eqn(self, state: dict[str, Any]) -> None:
        key_tok = self._advance()
        key_l = key_tok.value.lower()

        if self._peek().kind == "PUNCT" and self._peek().value in ("=", ":"):
            self._advance()
            val_toks = self._read_tokens_until_semicolon()
            val_str = self._tokens_to_expr(val_toks)
            if key_l == "cell_type":
                state["cell_type"] = val_str.lower()
            elif key_l == "area":
                try:
                    state["area"] = float(val_str)
                except ValueError:
                    state["attributes"]["area_raw"] = val_str
            elif key_l == "footprint":
                state["footprint"] = val_str
            elif key_l == "dont_use":
                state["dont_use"] = val_str.lower() in ("true", "1", "yes")
            elif key_l == "non_scan_equiv":
                state["non_scan_equiv"] = val_str
            elif key_l == "clock_gating_integrated_cell":
                state["attributes"]["clock_gating_integrated_cell"] = val_str
            elif key_tok.value in state["pins"] and state["pins"][key_tok.value].direction in (
                PinDirection.OUTPUT,
                PinDirection.INOUT,
            ):
                p = state["pins"][key_tok.value]
                state["pins"][key_tok.value] = replace(p, function=val_str)
            else:
                state["attributes"][key_l] = val_str
            return

        if self._peek().kind == "PUNCT" and self._peek().value in ("(", "{"):
            self._skip_balanced_block()
            if self._peek().kind == "PUNCT" and self._peek().value == ";":
                self._advance()
            return

        self._read_tokens_until_semicolon()
        state["attributes"][key_l] = True

    def _synthesize_combinational_functions(self, state: dict[str, Any]) -> None:
        """Synthesize Boolean ``function`` strings for output pins driven by pure combinational primitives."""
        intern_exprs: dict[str, str] = {}
        out_exprs: dict[str, str] = {}

        def _render_prim(op: str, args: list[str], target: str | None) -> tuple[str | None, str | None]:
            op_l = op.lower()
            if op_l == "_expr" and len(args) >= 2:
                return args[1], args[0]
            if not args:
                return None, None
            out_sig = target or args[-1]
            in_args = args[:-1] if (len(args) > 1 and args[-1] == out_sig) else (
                args[1:] if (len(args) > 1 and args[0] == out_sig) else args
            )
            resolved_ins = [intern_exprs.get(a, a) for a in in_args]
            if op_l == "_tie0":
                return out_sig, "0"
            if op_l == "_tie1":
                return out_sig, "1"
            if op_l == "_buf" and len(resolved_ins) == 1:
                return out_sig, resolved_ins[0]
            if op_l == "_inv" and len(resolved_ins) == 1:
                return out_sig, f"!({resolved_ins[0]})"
            if op_l == "_and" and len(resolved_ins) >= 2:
                return out_sig, f"({' & '.join(resolved_ins)})"
            if op_l == "_nand" and len(resolved_ins) >= 2:
                return out_sig, f"!({' & '.join(resolved_ins)})"
            if op_l == "_or" and len(resolved_ins) >= 2:
                return out_sig, f"({' | '.join(resolved_ins)})"
            if op_l == "_nor" and len(resolved_ins) >= 2:
                return out_sig, f"!({' | '.join(resolved_ins)})"
            if op_l == "_xor" and len(resolved_ins) >= 2:
                return out_sig, f"({' ^ '.join(resolved_ins)})"
            if op_l == "_xnor" and len(resolved_ins) >= 2:
                return out_sig, f"!({' ^ '.join(resolved_ins)})"
            if op_l == "_mux" and len(resolved_ins) == 3:
                d0, d1, sel = resolved_ins
                return out_sig, f"((!{sel} & {d0}) | ({sel} & {d1}))"
            return None, None

        for prim in state["primitives"]:
            sig, expr = _render_prim(prim["op"], prim["args"], prim.get("target"))
            if sig is None or expr is None:
                continue
            if sig in state["interns"]:
                intern_exprs[sig] = expr
            elif sig in state["pins"] and state["pins"][sig].direction in (
                PinDirection.OUTPUT,
                PinDirection.INOUT,
            ):
                out_exprs[sig] = expr

        for pname, expr in out_exprs.items():
            pin = state["pins"][pname]
            if not pin.function:
                state["pins"][pname] = replace(pin, function=expr)


def parse_tcelllib_text(
    text: str,
    *,
    library: str = "default",
    filename: str = "<tcelllib>",
) -> TcelllibParseResult:
    """Parse ``.tcelllib`` source text into ``TcelllibParseResult``."""
    return TcelllibParser(text, library=library, filename=filename).parse()


def parse_tcelllib_file(path: str | Path, library: str | None = None) -> TcelllibParseResult:
    """Parse a ``.tcelllib`` file from disk."""
    p = Path(path)
    if not p.is_file():
        raise LibraryError(f".tcelllib file not found: {p}", code="LIB-404")
    return parse_tcelllib_text(
        p.read_text(encoding="utf-8"),
        library=library or p.stem,
        filename=str(p),
    )


def register_tcelllib_parser(registry: CellLibraryRegistry) -> None:
    """Attach the ``tcelllib`` parser to a ``CellLibraryRegistry`` instance."""

    def _load(path: Path, lib: str) -> list[CellDef]:
        parsed = parse_tcelllib_file(path, library=lib)
        if parsed.dft_cell_selections:
            registry.import_dft_cell_selections(parsed.dft_cell_selections)
        return parsed.cells

    registry.register_parser("tcelllib", _load)


def _quote_tcell_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def serialize_cell_to_tcelllib(cell: CellDef) -> str:
    """Serialize a ``CellDef`` object into valid Tessent ``.tcelllib`` syntax."""
    ports = ", ".join(cell.pins.keys())
    lines = [f"model {cell.name} ({ports}) ("]
    if cell.role != CellRole.UNKNOWN:
        lines.append(f"    cell_type = {cell.role.value};")
    if cell.area:
        lines.append(f"    area = {cell.area};")
    if cell.footprint:
        lines.append(f"    footprint = {_quote_tcell_str(cell.footprint)};")
    if cell.dont_use:
        lines.append("    dont_use = true;")
    if cell.attributes.get("clock_gating_integrated_cell"):
        lines.append(
            f"    clock_gating_integrated_cell = {_quote_tcell_str(str(cell.attributes['clock_gating_integrated_cell']))};"
        )
    if cell.attributes.get("bus_keeper") and not any(
        p.three_state for p in cell.pins.values()
    ):
        lines.append("    bus_keeper = true;")

    ff_meta = cell.attributes.get("ff", {})
    latch_meta = cell.attributes.get("latch", {})
    seq_meta = ff_meta or latch_meta

    for pin in cell.pins.values():
        dir_kw = pin.direction.value if pin.direction in (
            PinDirection.INPUT,
            PinDirection.OUTPUT,
            PinDirection.INOUT,
        ) else "input"
        pin_attrs = pin.attr_dict()
        sub_lines: list[str] = []

        if pin.is_clock:
            edge = pin_attrs.get("clock_edge") or (
                seq_meta.get("clock_edge") if isinstance(seq_meta, dict) else None
            )
            edge_kw = "fall" if str(edge).lower() in ("fall", "negedge") else "rise"
            sub_lines.append(f"        clock : {edge_kw};")
        if pin.is_async_set:
            is_low = bool(isinstance(seq_meta, dict) and seq_meta.get("set_active_low")) or (
                pin_attrs.get("set_polarity") == "active_low"
            )
            sub_lines.append("        set : active_low;" if is_low else "        set;")
        if pin.is_async_reset:
            is_low = bool(isinstance(seq_meta, dict) and seq_meta.get("reset_active_low")) or (
                pin_attrs.get("reset_polarity") == "active_low"
            )
            sub_lines.append("        reset : active_low;" if is_low else "        reset;")
        if pin.is_scan_in:
            sub_lines.append("        scan_in;")
        if pin.is_scan_out:
            sub_lines.append("        scan_out;")
        if pin.is_scan_enable:
            sub_lines.append("        scan_enable;")
        if pin.is_test_enable:
            sub_lines.append("        test_enable;")
        if pin.is_output_enable:
            sub_lines.append("        output_enable;")
        if pin_attrs.get("bus_keeper"):
            sub_lines.append("        bus_keeper;")
        if pin.function:
            sub_lines.append(f"        function = {_quote_tcell_str(pin.function)};")
        if pin.three_state:
            sub_lines.append(f"        three_state = {_quote_tcell_str(pin.three_state)};")

        if sub_lines:
            lines.append(f"    {dir_kw} ({pin.name}) (")
            lines.extend(sub_lines)
            lines.append("    )")
        else:
            lines.append(f"    {dir_kw} ({pin.name}) ()")

    if cell.is_scan:
        lines.append("    scan_definition (")
        scan_type = cell.attributes.get("scan_type", "mux_scan")
        lines.append(f"        type = {scan_type};")
        si = next((p.name for p in cell.pins.values() if p.is_scan_in), None)
        se = next((p.name for p in cell.pins.values() if p.is_scan_enable), None)
        so = next((p.name for p in cell.pins.values() if p.is_scan_out), None)
        if si:
            lines.append(f"        scan_in = {si};")
        if se:
            lines.append(f"        scan_enable = {se};")
        if so:
            lines.append(f"        scan_out = {so};")
        if cell.non_scan_equiv:
            lines.append(f"        non_scan_equiv = {cell.non_scan_equiv};")
        lines.append("    )")

    for assertion in cell.assertions:
        if ":" in assertion:
            kind, expr = assertion.split(":", 1)
            lines.append(f"    {kind.strip()} ({expr.strip()});")

    lines.append(")")
    return "\n".join(lines)


def serialize_library_to_tcelllib(
    cells_or_registry: CellLibraryRegistry | list[CellDef] | tuple[CellDef, ...],
    *,
    library: str | None = None,
    dft_cell_selections: dict[str, list[str]] | None = None,
) -> str:
    """Serialize loaded ``CellDef`` models into a complete ``.tcelllib`` document."""
    if isinstance(cells_or_registry, CellLibraryRegistry):
        cells = cells_or_registry.list_cells(library=library)
        selections = (
            dft_cell_selections
            if dft_cell_selections is not None
            else cells_or_registry.dft_cell_selections
        )
    else:
        cells = sorted(cells_or_registry, key=lambda c: c.name)
        selections = dft_cell_selections or {}

    blocks = [
        "// Agent MAMA exported Tessent cell library (.tcelllib)",
        'library_format_version = "2022.4";',
        "",
    ]
    if selections:
        blocks.append("dft_cell_selection {")
        for role, names in sorted(selections.items()):
            if names:
                blocks.append(f"    {role} = {names[0]};")
        blocks.append("}")
        blocks.append("")

    for cell in cells:
        blocks.append(serialize_cell_to_tcelllib(cell))
        blocks.append("")

    return "\n".join(blocks).rstrip() + "\n"


def write_cell_library(
    cells_or_registry: CellLibraryRegistry | list[CellDef] | tuple[CellDef, ...],
    output_path: str | Path,
    *,
    library: str | None = None,
    replace: bool = False,
    dft_cell_selections: dict[str, list[str]] | None = None,
) -> Path:
    """Export in-memory cell models to a valid ``.tcelllib`` file (``write_cell_library``)."""
    out = Path(output_path)
    if out.exists() and not replace:
        raise LibraryError(
            f"Output .tcelllib file '{out}' already exists. Pass replace=True (-replace) to overwrite.",
            code="LIB-070",
        )
    content = serialize_library_to_tcelllib(
        cells_or_registry,
        library=library,
        dft_cell_selections=dft_cell_selections,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return out


__all__ = [
    "TcelllibLexer",
    "TcelllibParseResult",
    "TcelllibParser",
    "TcelllibToken",
    "parse_tcelllib_file",
    "parse_tcelllib_text",
    "register_tcelllib_parser",
    "serialize_cell_to_tcelllib",
    "serialize_library_to_tcelllib",
    "write_cell_library",
]
