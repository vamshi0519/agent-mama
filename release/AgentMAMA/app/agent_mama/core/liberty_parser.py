"""IEEE/Synopsys Liberty (``.lib``) lexer, parser, and automatic scan-flop pairing.

Layer 1 module: imports Python stdlib, Layer 0 (``agent_mama.errors``),
``agent_mama.core.models``, and ``agent_mama.core.library_parser``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re
from typing import Any

from agent_mama.core.library_parser import CellLibraryRegistry, CellRoleClassifier
from agent_mama.core.models import (
    CellDef,
    CellRole,
    PinDef,
    PinDirection,
    TimingArc,
)
from agent_mama.errors import LibraryError, SourceSpan


@dataclass(frozen=True, slots=True)
class LibertyToken:
    """Single lexical token with source coordinates."""

    kind: str  # IDENT, NUMBER, STRING, PUNCT, EOF
    value: str
    line: int
    col: int


_LIB_PUNCT = frozenset("(){}:;,")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_FLOAT_RE = re.compile(r"-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


class LibertyLexer:
    """Tokenizer for Liberty ``.lib`` files (supports ``/* */``, ``//``, and ``\\`` continuations)."""

    def __init__(self, text: str, *, filename: str = "<liberty>") -> None:
        self.text = text
        self.filename = filename

    def tokenize(self) -> list[LibertyToken]:
        tokens: list[LibertyToken] = []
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

            # Backslash line continuation
            if ch == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    i += 2
                    line += 1
                    col = 1
                    continue
                if text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n":
                    i += 3
                    line += 1
                    col = 1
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
                        "Unterminated /* ... */ block comment in Liberty file.",
                        code="LIB-030",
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
                        nxt = text[i + 1]
                        if nxt == "\n":
                            i += 2
                            line += 1
                            col = 1
                            continue
                        if nxt == "\r" and i + 2 < n and text[i + 2] == "\n":
                            i += 3
                            line += 1
                            col = 1
                            continue
                        chars.append(nxt)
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
                        "Unterminated string literal in Liberty file.",
                        code="LIB-031",
                        span=SourceSpan(self.filename, start_line, start_col),
                    )
                tokens.append(LibertyToken("STRING", "".join(chars), start_line, start_col))
                continue

            if ch in _LIB_PUNCT:
                tokens.append(LibertyToken("PUNCT", ch, line, col))
                i += 1
                col += 1
                continue

            # Signed or unsigned number
            if ch.isdigit() or (ch == "-" and i + 1 < n and (text[i + 1].isdigit() or text[i + 1] == ".")):
                m_num = _FLOAT_RE.match(text, i)
                if m_num:
                    val = m_num.group(0)
                    tokens.append(LibertyToken("NUMBER", val, line, col))
                    col += len(val)
                    i = m_num.end()
                    continue

            # Identifiers (also allow bus-indexed tokens like D[3:0] as separate or single atoms)
            m_id = _IDENT_RE.match(text, i)
            if m_id:
                val = m_id.group(0)
                # Include optional trailing [index] or [msb:lsb] attached to identifier
                end_pos = m_id.end()
                if end_pos < n and text[end_pos] == "[":
                    close_b = text.find("]", end_pos)
                    if close_b != -1 and "\n" not in text[end_pos:close_b]:
                        val = text[i : close_b + 1]
                        end_pos = close_b + 1
                tokens.append(LibertyToken("IDENT", val, line, col))
                col += len(val)
                i = end_pos
                continue

            raise LibraryError(
                f"Unexpected character '{ch}' in Liberty file.",
                code="LIB-032",
                span=SourceSpan(self.filename, line, col),
            )

        tokens.append(LibertyToken("EOF", "", line, col))
        return tokens


@dataclass(slots=True)
class LibertyGroup:
    """Generic Liberty AST group node ``name (args) { ... }``."""

    name: str
    args: list[str] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)
    complex_attrs: dict[str, list[list[str]]] = field(default_factory=dict)
    children: list[LibertyGroup] = field(default_factory=list)
    span: SourceSpan | None = None


@dataclass(slots=True)
class LibertyParseResult:
    """Complete output of parsing a Liberty ``.lib`` library."""

    library_name: str
    cells: list[CellDef] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class LibertyParser:
    """Recursive-descent group/attribute parser and ``CellDef`` builder for ``.lib``."""

    def __init__(
        self,
        text: str,
        *,
        library: str | None = None,
        filename: str = "<liberty>",
    ) -> None:
        self.library_override = library
        self.filename = filename
        self.tokens = LibertyLexer(text, filename=filename).tokenize()
        self.pos = 0
        self.classifier = CellRoleClassifier()

    def _peek(self, offset: int = 0) -> LibertyToken:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _advance(self) -> LibertyToken:
        tok = self._peek()
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def _error(self, message: str, tok: LibertyToken | None = None) -> LibraryError:
        t = tok or self._peek()
        return LibraryError(
            message,
            code="LIB-033",
            span=SourceSpan(self.filename, t.line, t.col),
        )

    def _expect_punct(self, ch: str) -> LibertyToken:
        tok = self._peek()
        if tok.kind != "PUNCT" or tok.value != ch:
            raise self._error(f"Expected '{ch}', got '{tok.value or tok.kind}'.", tok)
        return self._advance()

    def _parse_arg_list(self) -> list[str]:
        self._expect_punct("(")
        args: list[str] = []
        current: list[str] = []
        while True:
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error("Unterminated '(' argument list in Liberty file.", tok)
            if tok.kind == "PUNCT" and tok.value == ")":
                if current:
                    args.append(" ".join(current))
                self._advance()
                break
            if tok.kind == "PUNCT" and tok.value == ",":
                args.append(" ".join(current))
                current = []
                self._advance()
                continue
            current.append(self._advance().value)
        return args

    def _parse_group(self) -> LibertyGroup:
        name_tok = self._advance()
        if name_tok.kind != "IDENT":
            raise self._error(f"Expected group identifier, got '{name_tok.value}'.", name_tok)
        args = self._parse_arg_list()
        self._expect_punct("{")

        grp = LibertyGroup(
            name=name_tok.value.lower(),
            args=args,
            span=SourceSpan(self.filename, name_tok.line, name_tok.col),
        )

        while not (self._peek().kind == "PUNCT" and self._peek().value == "}"):
            tok = self._peek()
            if tok.kind == "EOF":
                raise self._error(f"Unterminated group '{grp.name}'.", tok)
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue
            if tok.kind != "IDENT":
                raise self._error(f"Unexpected token '{tok.value}' inside group '{grp.name}'.", tok)

            nxt = self._peek(1)
            if nxt.kind == "PUNCT" and nxt.value == ":":
                key_tok = self._advance()
                self._advance()  # ':'
                val_parts: list[str] = []
                while True:
                    vtok = self._peek()
                    if vtok.kind == "EOF":
                        raise self._error(f"Unterminated attribute '{key_tok.value}'.", vtok)
                    if vtok.kind == "PUNCT" and vtok.value == ";":
                        self._advance()
                        break
                    if vtok.kind == "PUNCT" and vtok.value == "}":
                        break
                    val_parts.append(self._advance().value)
                grp.attrs[key_tok.value.lower()] = _coerce_liberty_scalar(val_parts)
            elif nxt.kind == "PUNCT" and nxt.value == "(":
                # Peek past '(...)' to distinguish nested group '{' from complex attr ';'
                saved = self.pos
                self._advance()
                sub_args = self._parse_arg_list()
                after = self._peek()
                if after.kind == "PUNCT" and after.value == "{":
                    self.pos = saved
                    grp.children.append(self._parse_group())
                else:
                    if after.kind == "PUNCT" and after.value == ";":
                        self._advance()
                    grp.complex_attrs.setdefault(tok.value.lower(), []).append(sub_args)
            else:
                raise self._error(
                    f"Expected ':' or '(' after '{tok.value}' in group '{grp.name}'.",
                    nxt,
                )

        self._expect_punct("}")
        if self._peek().kind == "PUNCT" and self._peek().value == ";":
            self._advance()
        return grp

    def parse(self) -> LibertyParseResult:
        """Parse the full Liberty file into normalized ``CellDef`` models."""
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "IDENT" and tok.value.lower() == "library":
                lib_grp = self._parse_group()
                raw_lib_name = lib_grp.args[0] if lib_grp.args else "default"
                lib_name = self.library_override or raw_lib_name
                cells: list[CellDef] = []
                for child in lib_grp.children:
                    if child.name == "cell":
                        cells.append(self._build_cell_from_group(child, lib_name))
                paired = pair_scan_equivalents(cells)
                return LibertyParseResult(
                    library_name=lib_name,
                    cells=paired,
                    metadata=dict(lib_grp.attrs),
                )
            raise self._error(f"Expected 'library (...)' top-level group, got '{tok.value}'.", tok)

        raise self._error("Empty Liberty file: missing 'library (...)' group.")

    def _build_cell_from_group(self, grp: LibertyGroup, lib_name: str) -> CellDef:
        cell_name = grp.args[0] if grp.args else "unnamed_cell"
        attrs: dict[str, Any] = {}
        pins_mut: dict[str, dict[str, Any]] = {}

        area = _to_float(grp.attrs.get("area"), 0.0)
        footprint = _opt_str(grp.attrs.get("cell_footprint"))
        dont_use = _to_bool(grp.attrs.get("dont_use"))
        is_seq = False
        is_scan = False
        ff_state_pins: tuple[str, str] | None = None
        latch_state_pins: tuple[str, str] | None = None

        if "clock_gating_integrated_cell" in grp.attrs:
            attrs["clock_gating_integrated_cell"] = grp.attrs["clock_gating_integrated_cell"]
            is_seq = True
        if _to_bool(grp.attrs.get("is_pad")) or _to_bool(grp.attrs.get("pad_cell")):
            attrs["is_pad"] = True
        if _to_bool(grp.attrs.get("bus_hold")):
            attrs["bus_keeper"] = True
        if "cell_leakage_power" in grp.attrs:
            attrs["cell_leakage_power"] = grp.attrs["cell_leakage_power"]

        # First pass over pin & bus groups
        for child in grp.children:
            if child.name in ("pin", "bus"):
                pname = child.args[0] if child.args else "unnamed"
                pins_mut[pname] = self._extract_pin_dict(pname, child)
            elif child.name == "memory":
                attrs["is_memory"] = True
                is_seq = True

        # Second pass over ff, latch, statetable, test_cell
        for child in grp.children:
            if child.name == "ff":
                is_seq = True
                p0 = child.args[0] if len(child.args) >= 1 else "IQ"
                p1 = child.args[1] if len(child.args) >= 2 else f"{p0}N"
                ff_state_pins = (p0, p1)
                ff_meta = self._apply_seq_control_attrs(child.attrs, pins_mut)
                attrs["ff"] = ff_meta
            elif child.name == "latch":
                is_seq = True
                attrs["is_latch"] = True
                p0 = child.args[0] if len(child.args) >= 1 else "IQ"
                p1 = child.args[1] if len(child.args) >= 2 else f"{p0}N"
                latch_state_pins = (p0, p1)
                latch_meta = self._apply_seq_control_attrs(child.attrs, pins_mut)
                attrs["latch"] = latch_meta
            elif child.name == "statetable":
                is_seq = True
                attrs["statetable"] = {
                    "headers": list(child.args),
                    "table": child.attrs.get("table", ""),
                }
            elif child.name == "test_cell":
                is_scan = True
                is_seq = True
                tc_meta = self._extract_test_cell(child, pins_mut)
                attrs["test_cell"] = tc_meta

        pins = {pname: PinDef(**pdata) for pname, pdata in pins_mut.items()}
        raw_cell = CellDef(
            name=cell_name,
            library=lib_name,
            role=CellRole.UNKNOWN,
            pins=pins,
            area=area,
            footprint=footprint,
            dont_use=dont_use,
            is_sequential=is_seq,
            is_scan=is_scan,
            ff_state_pins=ff_state_pins,
            latch_state_pins=latch_state_pins,
            attributes=attrs,
            span=grp.span,
        )
        return self.classifier.classify(raw_cell)

    def _extract_pin_dict(self, pname: str, pin_grp: LibertyGroup) -> dict[str, Any]:
        pattrs = pin_grp.attrs
        raw_dir = str(pattrs.get("direction", "input")).lower()
        direction = (
            PinDirection(raw_dir)
            if raw_dir in ("input", "output", "inout", "internal")
            else PinDirection.INPUT
        )
        func = _opt_str(pattrs.get("function"))
        three_state = _opt_str(pattrs.get("three_state"))
        sig_type = str(pattrs.get("signal_type", "")).lower()

        is_clock = _to_bool(pattrs.get("clock")) or _to_bool(pattrs.get("clock_gate_clock_pin")) or sig_type == "test_clock"
        is_scan_in = sig_type in ("test_scan_in", "test_scan_in_inverted")
        is_scan_out = sig_type in ("test_scan_out", "test_scan_out_inverted")
        is_scan_enable = sig_type in ("test_scan_enable", "test_scan_enable_inverted")
        is_test_enable = _to_bool(pattrs.get("clock_gate_test_pin")) or sig_type == "test_enable"
        is_output_enable = bool(three_state) and direction == PinDirection.INPUT

        timing_arcs: list[TimingArc] = []
        for sub in pin_grp.children:
            if sub.name == "timing":
                timing_arcs.append(self._extract_timing_arc(sub))

        extra_attrs: dict[str, Any] = {}
        if sig_type:
            extra_attrs["signal_type"] = sig_type
        if "capacitance" in pattrs:
            extra_attrs["capacitance"] = pattrs["capacitance"]
        if _to_bool(pattrs.get("clock_gate_enable_pin")):
            extra_attrs["clock_gate_enable_pin"] = True
        if _to_bool(pattrs.get("clock_gate_out_pin")):
            extra_attrs["clock_gate_out_pin"] = True

        return {
            "name": pname,
            "direction": direction,
            "function": func,
            "three_state": three_state,
            "is_clock": is_clock,
            "is_async_set": False,
            "is_async_reset": False,
            "is_scan_in": is_scan_in,
            "is_scan_out": is_scan_out,
            "is_scan_enable": is_scan_enable,
            "is_test_enable": is_test_enable,
            "is_output_enable": is_output_enable,
            "timing_arcs": tuple(timing_arcs),
            "attributes": tuple(sorted(extra_attrs.items())),
        }

    def _extract_timing_arc(self, timing_grp: LibertyGroup) -> TimingArc:
        tattrs = timing_grp.attrs
        related = str(tattrs.get("related_pin", ""))
        ttype = str(tattrs.get("timing_type", "combinational"))
        tsense = str(tattrs.get("timing_sense", "unate"))
        when = _opt_str(tattrs.get("when"))

        rise_delay = _scalar_triplet(tattrs.get("intrinsic_rise"))
        fall_delay = _scalar_triplet(tattrs.get("intrinsic_fall"))
        setup_time: float | None = None
        hold_time: float | None = None

        for sub in timing_grp.children:
            val = _extract_table_representative(sub)
            if val is None:
                continue
            if sub.name == "cell_rise" and rise_delay is None:
                rise_delay = val
            elif sub.name == "cell_fall" and fall_delay is None:
                fall_delay = val
            elif sub.name == "rise_constraint" and "setup" in ttype.lower() and setup_time is None:
                setup_time = val[1]
            elif sub.name == "rise_constraint" and "hold" in ttype.lower() and hold_time is None:
                hold_time = val[1]

        return TimingArc(
            related_pin=related,
            timing_type=ttype,
            timing_sense=tsense,
            when=when,
            rise_delay=rise_delay,
            fall_delay=fall_delay,
            setup_time=setup_time,
            hold_time=hold_time,
        )

    def _apply_seq_control_attrs(
        self,
        seq_attrs: dict[str, Any],
        pins_mut: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {k: v for k, v in seq_attrs.items()}
        clocked_on = _opt_str(seq_attrs.get("clocked_on"))
        enable_expr = _opt_str(seq_attrs.get("enable"))
        preset_expr = _opt_str(seq_attrs.get("preset"))
        clear_expr = _opt_str(seq_attrs.get("clear"))

        clk_expr = clocked_on or enable_expr
        if clk_expr:
            is_neg = _is_negated_single_pin(clk_expr)
            meta["clock_edge"] = "fall" if is_neg else "rise"
            for tok in _extract_expr_idents(clk_expr):
                if tok in pins_mut:
                    pins_mut[tok]["is_clock"] = True

        if preset_expr:
            meta["set_active_low"] = _is_negated_single_pin(preset_expr)
            for tok in _extract_expr_idents(preset_expr):
                if tok in pins_mut:
                    pins_mut[tok]["is_async_set"] = True

        if clear_expr:
            meta["reset_active_low"] = _is_negated_single_pin(clear_expr)
            for tok in _extract_expr_idents(clear_expr):
                if tok in pins_mut:
                    pins_mut[tok]["is_async_reset"] = True

        return meta

    def _extract_test_cell(
        self,
        tc_grp: LibertyGroup,
        pins_mut: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        tc_meta: dict[str, Any] = {"pins": {}}
        for sub in tc_grp.children:
            if sub.name == "pin":
                pname = sub.args[0] if sub.args else ""
                sig_type = str(sub.attrs.get("signal_type", "")).lower()
                tc_meta["pins"][pname] = {
                    "direction": str(sub.attrs.get("direction", "")),
                    "signal_type": sig_type,
                }
                if pname in pins_mut:
                    if sig_type in ("test_scan_in", "test_scan_in_inverted"):
                        pins_mut[pname]["is_scan_in"] = True
                    elif sig_type in ("test_scan_enable", "test_scan_enable_inverted"):
                        pins_mut[pname]["is_scan_enable"] = True
                    elif sig_type in ("test_scan_out", "test_scan_out_inverted"):
                        pins_mut[pname]["is_scan_out"] = True
                    elif sig_type == "test_clock":
                        pins_mut[pname]["is_clock"] = True
            elif sub.name == "ff":
                tc_meta["ff"] = dict(sub.attrs)
        return tc_meta


def _coerce_liberty_scalar(parts: list[str]) -> Any:
    if not parts:
        return ""
    joined = " ".join(parts)
    if len(parts) == 1:
        raw = parts[0]
        low = raw.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        try:
            return float(raw) if ("." in raw or "e" in low) else int(raw)
        except ValueError:
            return raw
    return joined


def _to_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return bool(val)


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _scalar_triplet(val: Any) -> tuple[float, float, float] | None:
    if val is None:
        return None
    try:
        v = float(val)
        return (v, v, v)
    except (TypeError, ValueError):
        return None


def _extract_table_representative(sub_grp: LibertyGroup) -> tuple[float, float, float] | None:
    vals_lists = sub_grp.complex_attrs.get("values")
    if not vals_lists:
        return None
    nums: list[float] = []
    for row in vals_lists:
        for item in row:
            for piece in item.split(","):
                piece = piece.strip()
                if not piece:
                    continue
                try:
                    nums.append(float(piece))
                except ValueError:
                    pass
    if not nums:
        return None
    return (min(nums), nums[len(nums) // 2], max(nums))


def _extract_expr_idents(expr: str) -> list[str]:
    return re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr)


def _is_negated_single_pin(expr: str) -> bool:
    s = expr.strip()
    return s.startswith(("!", "~")) or s.endswith("'")


def _sequential_signature(cell: CellDef) -> tuple[Any, ...]:
    """Compute functional DFF/SDFF signature independent of vendor naming."""
    ff_meta = cell.attributes.get("ff", {})
    tc_meta = cell.attributes.get("test_cell", {})
    tc_ff = tc_meta.get("ff", {}) if isinstance(tc_meta, dict) else {}

    clock_edge = ff_meta.get("clock_edge") or tc_ff.get("clock_edge") or "rise"
    has_set = any(p.is_async_set for p in cell.pins.values()) or ("preset" in ff_meta)
    has_reset = any(p.is_async_reset for p in cell.pins.values()) or ("clear" in ff_meta)
    set_low = bool(ff_meta.get("set_active_low", False))
    reset_low = bool(ff_meta.get("reset_active_low", False))

    all_out_pins = [p for p in cell.pins.values() if p.direction == PinDirection.OUTPUT]
    non_so_outs = [p for p in all_out_pins if not p.is_scan_out]
    data_non_so = [p for p in non_so_outs if not (p.function and _is_negated_single_pin(p.function))]
    out_pins = non_so_outs if data_non_so else all_out_pins
    non_inv_outs = sum(1 for p in out_pins if p.function and not _is_negated_single_pin(p.function))
    inv_outs = sum(1 for p in out_pins if p.function and _is_negated_single_pin(p.function))
    out_sig = (non_inv_outs, inv_outs) if (non_inv_outs or inv_outs) else (len(out_pins), 0)

    return (clock_edge, has_set, set_low, has_reset, reset_low, out_sig)


def pair_scan_equivalents(cells: list[CellDef]) -> list[CellDef]:
    """Automatically pair ``DFF`` and ``SDFF`` cells via functional signatures."""
    sdffs = [c for c in cells if c.role == CellRole.SDFF]
    dffs = [c for c in cells if c.role == CellRole.DFF]
    if not sdffs or not dffs:
        return list(cells)

    sdff_by_sig: dict[tuple[Any, ...], list[CellDef]] = {}
    for s in sdffs:
        sdff_by_sig.setdefault(_sequential_signature(s), []).append(s)

    scan_map: dict[str, str] = {}
    non_scan_map: dict[str, str] = {}

    for dff in dffs:
        if dff.scan_equiv:
            scan_map[dff.name] = dff.scan_equiv
            continue
        sig = _sequential_signature(dff)
        candidates = sdff_by_sig.get(sig, ())
        if not candidates:
            continue

        def _score(cand: CellDef) -> tuple[int, float, str]:
            fp_match = 0 if (dff.footprint and cand.footprint and dff.footprint == cand.footprint) else 1
            area_diff = abs(cand.area - dff.area)
            return (fp_match, area_diff, cand.name)

        best_sdff = min(candidates, key=_score)
        scan_map[dff.name] = best_sdff.name
        non_scan_map.setdefault(best_sdff.name, dff.name)

    updated: list[CellDef] = []
    for cell in cells:
        new_scan = scan_map.get(cell.name, cell.scan_equiv)
        new_non_scan = cell.non_scan_equiv or non_scan_map.get(cell.name)
        if new_scan != cell.scan_equiv or new_non_scan != cell.non_scan_equiv:
            updated.append(replace(cell, scan_equiv=new_scan, non_scan_equiv=new_non_scan))
        else:
            updated.append(cell)
    return updated


def parse_liberty_text(
    text: str,
    *,
    library: str | None = None,
    filename: str = "<liberty>",
) -> LibertyParseResult:
    """Parse Liberty ``.lib`` text into ``LibertyParseResult``."""
    return LibertyParser(text, library=library, filename=filename).parse()


def parse_liberty_file(path: str | Path, library: str | None = None) -> LibertyParseResult:
    """Parse an IEEE/Synopsys ``.lib`` file from disk."""
    p = Path(path)
    if not p.is_file():
        raise LibraryError(f"Liberty file not found: {p}", code="LIB-404")
    return parse_liberty_text(
        p.read_text(encoding="utf-8"),
        library=library,
        filename=str(p),
    )


def register_liberty_parser(registry: CellLibraryRegistry) -> None:
    """Attach the ``liberty`` parser to a ``CellLibraryRegistry`` instance."""
    registry.register_parser(
        "liberty",
        lambda path, lib: parse_liberty_file(path, library=lib).cells,
    )


__all__ = [
    "LibertyGroup",
    "LibertyLexer",
    "LibertyParseResult",
    "LibertyParser",
    "LibertyToken",
    "pair_scan_equivalents",
    "parse_liberty_file",
    "parse_liberty_text",
    "register_liberty_parser",
]
