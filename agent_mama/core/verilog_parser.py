"""Full Verilog (`1995`/`2001`) and SystemVerilog Subset Tokenizer & AST Parser.

Layer 1 module: imports Python stdlib, Layer 0 (``agent_mama.errors``), and
``agent_mama.core.verilog_preprocessor``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Sequence

from agent_mama.core.verilog_preprocessor import PreprocessedSource
from agent_mama.errors import SourceSpan, VerilogSyntaxError

_MULTI_OPS: tuple[str, ...] = (
    "===",
    "!==",
    "==?",
    "!=?",
    "<<<",
    ">>>",
    "<<",
    ">>",
    "<=",
    ">=",
    "==",
    "!=",
    "&&",
    "||",
    "**",
    "+:",
    "-:",
    "~&",
    "~|",
    "~^",
    "^~",
    "++",
    "--",
    "+=",
    "-=",
    ".*",
)
_PUNCT_CHARS = frozenset("(){}[],:;#")
_OP_CHARS = frozenset(".=@?!~&|^+-*/<>%")

_VERILOG_NUM_RE = re.compile(
    r"(?:\d+\s*)?'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+|'[01xXzZ]|\d+(?:\.\d+(?:[eE][+-]?\d+)?|[eE][+-]?\d+)?"
)
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

_BUILTIN_GATES = frozenset(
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
_PORT_DIRECTIONS = frozenset({"input", "output", "inout"})
_NET_KINDS = frozenset(
    {"wire", "reg", "logic", "integer", "genvar", "supply0", "supply1", "tri"}
)


@dataclass(frozen=True, slots=True)
class VerilogToken:
    """Single Verilog/SystemVerilog lexical token with original source span."""

    kind: str  # IDENT, NUMBER, STRING, OP, PUNCT, EOF
    value: str
    span: SourceSpan
    is_escaped: bool = False


class VerilogLexer:
    """Tokenizer supporting escaped identifiers, Verilog literals, and preprocessed span maps."""

    def __init__(
        self,
        source: str | PreprocessedSource,
        *,
        filename: str = "<verilog>",
    ) -> None:
        if isinstance(source, PreprocessedSource):
            self._pre: PreprocessedSource | None = source
            self.text = source.text
            self.filename = filename
        else:
            self._pre = None
            self.text = source
            self.filename = filename

    def _make_span(self, line: int, col: int) -> SourceSpan:
        if self._pre is not None:
            return self._pre.resolve_span(line, col)
        return SourceSpan(self.filename, line, col)

    def tokenize(self) -> list[VerilogToken]:
        tokens: list[VerilogToken] = []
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
                start_span = self._make_span(line, col)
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
                    raise VerilogSyntaxError(
                        "Unterminated /* ... */ block comment.",
                        code="VLOG-020",
                        span=start_span,
                    )
                continue

            # Escaped identifier \name<ws>
            if ch == "\\":
                start_span = self._make_span(line, col)
                i += 1
                col += 1
                start_id = i
                while i < n and not text[i].isspace():
                    i += 1
                    col += 1
                esc_name = text[start_id:i]
                if not esc_name:
                    raise VerilogSyntaxError(
                        "Empty escaped identifier '\\'.",
                        code="VLOG-021",
                        span=start_span,
                    )
                tokens.append(
                    VerilogToken("IDENT", esc_name, start_span, is_escaped=True)
                )
                continue

            # Quoted string "..."
            if ch == '"':
                start_span = self._make_span(line, col)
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
                    raise VerilogSyntaxError(
                        "Unterminated string literal.",
                        code="VLOG-022",
                        span=start_span,
                    )
                tokens.append(VerilogToken("STRING", "".join(chars), start_span))
                continue

            # Numbers & sized Verilog literals (must precede single-quote / identifiers)
            m_num = _VERILOG_NUM_RE.match(text, i)
            if m_num:
                val = m_num.group(0)
                tokens.append(VerilogToken("NUMBER", val, self._make_span(line, col)))
                col += len(val)
                i = m_num.end()
                continue

            # Multi-character operators
            matched_op = next((op for op in _MULTI_OPS if text.startswith(op, i)), None)
            if matched_op is not None:
                tokens.append(
                    VerilogToken("OP", matched_op, self._make_span(line, col))
                )
                i += len(matched_op)
                col += len(matched_op)
                continue

            if ch in _PUNCT_CHARS:
                tokens.append(VerilogToken("PUNCT", ch, self._make_span(line, col)))
                i += 1
                col += 1
                continue

            if ch in _OP_CHARS:
                tokens.append(VerilogToken("OP", ch, self._make_span(line, col)))
                i += 1
                col += 1
                continue

            # Identifiers and $system_tasks
            m_id = _IDENT_RE.match(text, i)
            if m_id:
                val = m_id.group(0)
                tokens.append(VerilogToken("IDENT", val, self._make_span(line, col)))
                col += len(val)
                i = m_id.end()
                continue

            raise VerilogSyntaxError(
                f"Unexpected character '{ch}' in Verilog source.",
                code="VLOG-023",
                span=self._make_span(line, col),
            )

        tokens.append(VerilogToken("EOF", "", self._make_span(line, col)))
        return tokens


# =============================================================================
# AST Node Definitions
# =============================================================================


@dataclass(frozen=True, slots=True)
class LiteralExpr:
    raw: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IdentExpr:
    name: str
    span: SourceSpan
    is_escaped: bool = False


@dataclass(frozen=True, slots=True)
class MemberExpr:
    target: Any
    member: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IndexExpr:
    target: Any
    index: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SliceExpr:
    target: Any
    left: Any
    right: Any
    mode: str  # ":", "+:", "-:"
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ConcatExpr:
    parts: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class RepeatExpr:
    count: Any
    parts: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class UnaryExpr:
    op: str
    operand: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class BinaryExpr:
    op: str
    left: Any
    right: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TernaryExpr:
    cond: Any
    true_expr: Any
    false_expr: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class CallExpr:
    name: str
    args: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class NullStmt:
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class BlockStmt:
    kind: str  # "begin" | "fork"
    label: str | None
    stmts: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class AssignStmt:
    lhs: Any
    rhs: Any
    blocking: bool
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IfStmt:
    cond: Any
    then_branch: Any
    else_branch: Any | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class CaseItem:
    patterns: tuple[Any, ...]
    is_default: bool
    body: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class CaseStmt:
    kind: str  # "case" | "casex" | "casez"
    expr: Any
    items: tuple[CaseItem, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ForStmt:
    init: AssignStmt | None
    cond: Any
    step: AssignStmt | None
    body: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class WhileStmt:
    cond: Any
    body: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SensitivityItem:
    edge: str | None  # "posedge" | "negedge" | None
    expr: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ParamDecl:
    name: str
    value: Any | None
    bit_range: tuple[Any, Any] | None
    is_local: bool
    data_type: str | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PortDecl:
    name: str
    direction: str
    data_type: str
    bit_range: tuple[Any, Any] | None
    is_signed: bool
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class NetDecl:
    names: tuple[str, ...]
    kind: str
    bit_range: tuple[Any, Any] | None
    is_signed: bool
    init_values: tuple[Any | None, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class DefparamItem:
    target: str
    value: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ContinuousAssign:
    lhs: Any
    rhs: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class AlwaysBlock:
    kind: str  # "always" | "always_ff" | "always_comb" | "always_latch"
    sensitivity: tuple[SensitivityItem, ...]
    is_star: bool
    body: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class InitialBlock:
    body: Any
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class GateInstantiation:
    gate_type: str
    inst_name: str | None
    args: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PortConnection:
    port_name: str | None  # None for positional or ".*"
    expr: Any | None
    is_wildcard: bool = False
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class ModuleInstantiation:
    module_name: str
    inst_name: str
    param_overrides: tuple[PortConnection, ...]
    connections: tuple[PortConnection, ...]
    range_expr: tuple[Any, Any] | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class GenerateFor:
    init: AssignStmt
    cond: Any
    step: AssignStmt
    label: str | None
    items: tuple[Any, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class GenerateIf:
    cond: Any
    then_items: tuple[Any, ...]
    else_items: tuple[Any, ...]
    label: str | None
    span: SourceSpan
    else_label: str | None = None


@dataclass(frozen=True, slots=True)
class GenerateCaseItem:
    patterns: tuple[Any, ...]
    is_default: bool
    items: tuple[Any, ...]
    span: SourceSpan
    label: str | None = None


@dataclass(frozen=True, slots=True)
class GenerateCase:
    expr: Any
    items: tuple[GenerateCaseItem, ...]
    label: str | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ModuleAst:
    name: str
    params: tuple[ParamDecl, ...]
    ports: tuple[PortDecl, ...]
    port_order: tuple[str, ...]
    items: tuple[Any, ...]
    is_celldefine: bool
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class VerilogAst:
    modules: tuple[ModuleAst, ...]
    timescale: str | None = None


# =============================================================================
# Recursive-Descent + Iterative Verilog/SV Parser
# =============================================================================

_BINARY_PRECEDENCE: dict[str, int] = {
    "||": 1,
    "&&": 2,
    "|": 3,
    "^": 4,
    "^~": 4,
    "~^": 4,
    "&": 5,
    "==": 6,
    "!=": 6,
    "===": 6,
    "!==": 6,
    "==?": 6,
    "!=?": 6,
    "<": 7,
    "<=": 7,
    ">": 7,
    ">=": 7,
    "<<": 8,
    ">>": 8,
    "<<<": 8,
    ">>>": 8,
    "+": 9,
    "-": 9,
    "*": 10,
    "/": 10,
    "%": 10,
    "**": 11,
}
_UNARY_OPS = frozenset({"+", "-", "!", "~", "&", "~&", "|", "~|", "^", "~^", "^~"})


class VerilogParser:
    """Parser for RTL and large structural Verilog/SystemVerilog netlists."""

    def __init__(
        self,
        source: str | PreprocessedSource,
        *,
        filename: str = "<verilog>",
    ) -> None:
        self._pre = source if isinstance(source, PreprocessedSource) else None
        self.tokens = VerilogLexer(source, filename=filename).tokenize()
        self.pos = 0

    def _peek(self, offset: int = 0) -> VerilogToken:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _advance(self) -> VerilogToken:
        tok = self._peek()
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def _error(self, message: str, tok: VerilogToken | None = None, *, hint: str | None = None) -> VerilogSyntaxError:
        t = tok or self._peek()
        return VerilogSyntaxError(message, code="VLOG-030", span=t.span, hint=hint)

    def _expect(self, kind: str, value: str | None = None, *, hint: str | None = None) -> VerilogToken:
        tok = self._peek()
        if tok.kind != kind or (value is not None and tok.value != value):
            exp = value or kind
            got = tok.value or tok.kind
            raise self._error(f"Expected '{exp}', got '{got}'.", tok, hint=hint)
        return self._advance()

    def _match(self, value: str) -> bool:
        if self._peek().value == value:
            self._advance()
            return True
        return False

    def parse(self) -> VerilogAst:
        modules: list[ModuleAst] = []
        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue
            if tok.kind == "IDENT" and tok.value == "module":
                modules.append(self._parse_module())
                continue
            if tok.kind == "IDENT" and tok.value == "primitive":
                # Skip UDP declarations cleanly if a cell library is inline
                while self._peek().kind != "EOF" and self._peek().value != "endprimitive":
                    self._advance()
                self._expect("IDENT", "endprimitive")
                continue
            raise self._error(
                f"Expected top-level 'module' declaration, got '{tok.value or tok.kind}'.",
                tok,
            )
        return VerilogAst(
            modules=tuple(modules),
            timescale=self._pre.timescale if self._pre else None,
        )

    # ------------------------------------------------------------------
    # Module Header & Items
    # ------------------------------------------------------------------

    def _parse_module(self) -> ModuleAst:
        mod_tok = self._expect("IDENT", "module")
        name_tok = self._expect("IDENT")

        header_params: list[ParamDecl] = []
        if self._match("#"):
            header_params.extend(self._parse_param_port_list())

        ansi_ports: list[PortDecl] = []
        port_order: list[str] = []
        is_ansi = False
        if self._peek().value == "(":
            ansi_ports, port_order, is_ansi = self._parse_module_port_list()

        self._expect("PUNCT", ";", hint="Missing ';' after module header.")

        items: list[Any] = []
        body_params: list[ParamDecl] = []
        body_ports: dict[str, PortDecl] = {p.name: p for p in ansi_ports}

        while self._peek().kind != "EOF":
            tok = self._peek()
            if tok.kind == "IDENT" and tok.value == "endmodule":
                self._advance()
                break
            if tok.kind == "PUNCT" and tok.value == ";":
                self._advance()
                continue

            parsed_items = self._parse_module_item()
            for item in parsed_items:
                if isinstance(item, ParamDecl):
                    body_params.append(item)
                    items.append(item)
                elif isinstance(item, PortDecl):
                    body_ports[item.name] = item
                    items.append(item)
                else:
                    items.append(item)
        else:
            raise self._error(f"Missing 'endmodule' for module '{name_tok.value}'.", mod_tok)

        if is_ansi:
            ordered_ports = tuple(ansi_ports)
        else:
            ordered_ports = tuple(body_ports[p] for p in port_order if p in body_ports)
            extra = tuple(p for n, p in body_ports.items() if n not in port_order)
            ordered_ports = ordered_ports + extra

        return ModuleAst(
            name=name_tok.value,
            params=tuple(header_params + body_params),
            ports=ordered_ports,
            port_order=tuple(port_order),
            items=tuple(items),
            is_celldefine=False,
            span=mod_tok.span,
        )

    def _parse_param_port_list(self) -> list[ParamDecl]:
        self._expect("PUNCT", "(")
        params: list[ParamDecl] = []
        while self._peek().value != ")":
            if self._peek().kind == "EOF":
                raise self._error("Unterminated '#(...)' parameter list.")
            if self._peek().value == "parameter":
                self._advance()
            data_type = None
            if self._peek().value in ("integer", "real", "int", "logic", "bit"):
                data_type = self._advance().value
            if self._peek().value == "signed":
                self._advance()
            br = self._parse_optional_range()
            while True:
                p_tok = self._expect("IDENT")
                val = None
                if self._match("="):
                    val = self._parse_expr()
                params.append(ParamDecl(p_tok.value, val, br, False, data_type, p_tok.span))
                if not self._match(","):
                    break
                # Next comma could start a new `parameter ...` or another name with same type
                if self._peek().value == "parameter" or self._peek().value == ")":
                    break
        self._expect("PUNCT", ")")
        return params

    def _parse_module_port_list(self) -> tuple[list[PortDecl], list[str], bool]:
        self._expect("PUNCT", "(")
        ansi_ports: list[PortDecl] = []
        port_order: list[str] = []
        is_ansi = False

        curr_dir: str | None = None
        curr_dtype = "wire"
        curr_signed = False
        curr_range: tuple[Any, Any] | None = None

        while self._peek().value != ")":
            if self._peek().kind == "EOF":
                raise self._error("Unterminated module port list.")
            tok = self._peek()
            if tok.kind == "IDENT" and tok.value in _PORT_DIRECTIONS:
                is_ansi = True
                curr_dir = self._advance().value
                curr_dtype = "wire"
                curr_signed = False
                if self._peek().value in _NET_KINDS:
                    curr_dtype = self._advance().value
                if self._peek().value == "signed":
                    curr_signed = True
                    self._advance()
                curr_range = self._parse_optional_range()
                if self._peek().value == "signed":
                    curr_signed = True
                    self._advance()

            name_tok = self._expect("IDENT")
            # Optional unpacked dims after port name
            _ = self._parse_optional_range()
            port_order.append(name_tok.value)
            if curr_dir is not None:
                ansi_ports.append(
                    PortDecl(
                        name=name_tok.value,
                        direction=curr_dir,
                        data_type=curr_dtype,
                        bit_range=curr_range,
                        is_signed=curr_signed,
                        span=name_tok.span,
                    )
                )
            if not self._match(","):
                break

        self._expect("PUNCT", ")")
        return ansi_ports, port_order, is_ansi

    def _parse_optional_range(self) -> tuple[Any, Any] | None:
        if self._peek().value != "[":
            return None
        self._advance()
        left = self._parse_expr()
        if self._match(":"):
            right = self._parse_expr()
        else:
            right = left
        self._expect("PUNCT", "]")
        return (left, right)

    def _parse_module_item(self) -> list[Any]:
        tok = self._peek()
        if tok.kind != "IDENT":
            raise self._error(f"Unexpected token '{tok.value}' in module body.", tok)

        kw = tok.value
        if kw in ("parameter", "localparam"):
            return self._parse_param_decl_stmt()
        if kw in _PORT_DIRECTIONS:
            return self._parse_port_decl_stmt()
        if kw in _NET_KINDS:
            return self._parse_net_decl_stmt()
        if kw == "defparam":
            return self._parse_defparam_stmt()
        if kw == "assign":
            return [self._parse_continuous_assign()]
        if kw in ("always", "always_ff", "always_comb", "always_latch"):
            return [self._parse_always_block()]
        if kw == "initial":
            init_tok = self._advance()
            return [InitialBlock(self._parse_stmt(), init_tok.span)]
        if kw == "generate":
            return self._parse_generate_region()
        if kw == "for":
            return [self._parse_generate_for()]
        if kw == "if":
            return [self._parse_generate_if()]
        if kw == "case":
            return [self._parse_generate_case()]
        if kw == "specify":
            while self._peek().kind != "EOF" and self._peek().value != "endspecify":
                self._advance()
            self._expect("IDENT", "endspecify")
            return []
        if kw in _BUILTIN_GATES:
            return self._parse_gate_instantiation()
        return self._parse_module_instantiation()

    def _parse_param_decl_stmt(self) -> list[ParamDecl]:
        kw_tok = self._advance()
        is_local = kw_tok.value == "localparam"
        dtype = None
        if self._peek().value in ("integer", "real", "int", "logic"):
            dtype = self._advance().value
        if self._peek().value == "signed":
            self._advance()
        br = self._parse_optional_range()
        decls: list[ParamDecl] = []
        while True:
            name_tok = self._expect("IDENT")
            self._expect("OP", "=")
            val = self._parse_expr()
            decls.append(ParamDecl(name_tok.value, val, br, is_local, dtype, name_tok.span))
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return decls

    def _parse_port_decl_stmt(self) -> list[PortDecl]:
        dir_tok = self._advance()
        dtype = "wire"
        is_signed = False
        if self._peek().value in _NET_KINDS:
            dtype = self._advance().value
        if self._peek().value == "signed":
            is_signed = True
            self._advance()
        br = self._parse_optional_range()
        if self._peek().value == "signed":
            is_signed = True
            self._advance()

        decls: list[PortDecl] = []
        while True:
            name_tok = self._expect("IDENT")
            _ = self._parse_optional_range()
            if self._match("="):
                _ = self._parse_expr()
            decls.append(PortDecl(name_tok.value, dir_tok.value, dtype, br, is_signed, name_tok.span))
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return decls

    def _parse_net_decl_stmt(self) -> list[Any]:
        kind_tok = self._advance()
        is_signed = False
        if self._peek().value == "signed":
            is_signed = True
            self._advance()
        br = self._parse_optional_range()
        if self._peek().value == "signed":
            is_signed = True
            self._advance()

        names: list[str] = []
        inits: list[Any | None] = []
        extra_assigns: list[ContinuousAssign] = []

        while True:
            name_tok = self._expect("IDENT")
            _ = self._parse_optional_range()  # memory/unpacked dimension
            init_expr = None
            if self._match("="):
                init_expr = self._parse_expr()
                if kind_tok.value in ("wire", "logic"):
                    extra_assigns.append(
                        ContinuousAssign(
                            IdentExpr(name_tok.value, name_tok.span, name_tok.is_escaped),
                            init_expr,
                            name_tok.span,
                        )
                    )
            names.append(name_tok.value)
            inits.append(init_expr)
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return [
            NetDecl(tuple(names), kind_tok.value, br, is_signed, tuple(inits), kind_tok.span),
            *extra_assigns,
        ]

    def _parse_defparam_stmt(self) -> list[DefparamItem]:
        self._advance()
        items: list[DefparamItem] = []
        while True:
            start_tok = self._peek()
            parts = [self._expect("IDENT").value]
            while self._match("."):
                parts.append(self._expect("IDENT").value)
            self._expect("OP", "=")
            val = self._parse_expr()
            items.append(DefparamItem(".".join(parts), val, start_tok.span))
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return items

    def _parse_continuous_assign(self) -> ContinuousAssign:
        assign_tok = self._advance()
        if self._match("#"):
            self._skip_delay()
        lhs = self._parse_lvalue()
        self._expect("OP", "=")
        rhs = self._parse_expr()
        self._expect("PUNCT", ";")
        return ContinuousAssign(lhs, rhs, assign_tok.span)

    def _skip_delay(self) -> None:
        if self._peek().value == "(":
            self._advance()
            depth = 1
            while depth > 0 and self._peek().kind != "EOF":
                t = self._advance()
                if t.value == "(":
                    depth += 1
                elif t.value == ")":
                    depth -= 1
        else:
            self._advance()

    def _parse_gate_instantiation(self) -> list[GateInstantiation]:
        gate_tok = self._advance()
        if self._match("#"):
            self._skip_delay()
        insts: list[GateInstantiation] = []
        while True:
            inst_name = None
            if self._peek().kind == "IDENT":
                inst_name = self._advance().value
                _ = self._parse_optional_range()
            self._expect("PUNCT", "(")
            args: list[Any] = []
            while self._peek().value != ")":
                args.append(self._parse_expr())
                if not self._match(","):
                    break
            self._expect("PUNCT", ")")
            insts.append(GateInstantiation(gate_tok.value, inst_name, tuple(args), gate_tok.span))
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return insts

    def _parse_module_instantiation(self) -> list[ModuleInstantiation]:
        mod_tok = self._expect("IDENT")
        param_overrides: tuple[PortConnection, ...] = ()
        if self._match("#"):
            param_overrides = self._parse_connection_list()

        insts: list[ModuleInstantiation] = []
        while True:
            inst_tok = self._expect("IDENT")
            range_expr = self._parse_optional_range()
            conns = self._parse_connection_list()
            insts.append(
                ModuleInstantiation(
                    module_name=mod_tok.value,
                    inst_name=inst_tok.value,
                    param_overrides=param_overrides,
                    connections=conns,
                    range_expr=range_expr,
                    span=inst_tok.span,
                )
            )
            if not self._match(","):
                break
        self._expect("PUNCT", ";")
        return insts

    def _parse_connection_list(self) -> tuple[PortConnection, ...]:
        self._expect("PUNCT", "(")
        conns: list[PortConnection] = []
        while self._peek().value != ")":
            if self._peek().kind == "EOF":
                raise self._error("Unterminated port/parameter connection list.")
            tok = self._peek()
            if tok.value == ".*":
                self._advance()
                conns.append(PortConnection(None, None, is_wildcard=True, span=tok.span))
            elif tok.value == ".":
                self._advance()
                pname = self._expect("IDENT")
                expr = None
                if self._match("("):
                    if self._peek().value != ")":
                        expr = self._parse_expr()
                    self._expect("PUNCT", ")")
                else:
                    # SystemVerilog implicit .name connection
                    expr = IdentExpr(pname.value, pname.span, pname.is_escaped)
                conns.append(PortConnection(pname.value, expr, span=pname.span))
            else:
                expr = self._parse_expr()
                conns.append(PortConnection(None, expr, span=tok.span))
            if not self._match(","):
                break
        self._expect("PUNCT", ")")
        return tuple(conns)

    # ------------------------------------------------------------------
    # Generate Constructs
    # ------------------------------------------------------------------

    def _parse_generate_region(self) -> list[Any]:
        self._advance()  # generate
        items: list[Any] = []
        while self._peek().kind != "EOF":
            if self._peek().value == "endgenerate":
                self._advance()
                return items
            if self._peek().value == ";":
                self._advance()
                continue
            items.extend(self._parse_module_item())
        raise self._error("Unterminated 'generate ... endgenerate' block.")

    def _parse_generate_block_items(self) -> tuple[str | None, tuple[Any, ...]]:
        if self._match("begin"):
            label = None
            if self._match(":"):
                label = self._expect("IDENT").value
            items: list[Any] = []
            while self._peek().kind != "EOF" and self._peek().value != "end":
                if self._peek().value == ";":
                    self._advance()
                    continue
                items.extend(self._parse_module_item())
            self._expect("IDENT", "end")
            return label, tuple(items)
        return None, tuple(self._parse_module_item())

    def _parse_generate_for(self) -> GenerateFor:
        for_tok = self._advance()
        self._expect("PUNCT", "(")
        if self._peek().value in ("genvar", "integer", "int"):
            self._advance()
        init_assign = self._parse_for_assign()
        self._expect("PUNCT", ";")
        cond = self._parse_expr()
        self._expect("PUNCT", ";")
        step_assign = self._parse_for_assign()
        self._expect("PUNCT", ")")
        label, items = self._parse_generate_block_items()
        return GenerateFor(init_assign, cond, step_assign, label, items, for_tok.span)

    def _parse_generate_if(self) -> GenerateIf:
        if_tok = self._advance()
        self._expect("PUNCT", "(")
        cond = self._parse_expr()
        self._expect("PUNCT", ")")
        label, then_items = self._parse_generate_block_items()
        else_items: tuple[Any, ...] = ()
        else_label: str | None = None
        if self._match("else"):
            else_label, else_items = self._parse_generate_block_items()
        return GenerateIf(cond, then_items, else_items, label, if_tok.span, else_label=else_label)

    def _parse_generate_case(self) -> GenerateCase:
        case_tok = self._advance()
        self._expect("PUNCT", "(")
        expr = self._parse_expr()
        self._expect("PUNCT", ")")
        items: list[GenerateCaseItem] = []
        while self._peek().kind != "EOF" and self._peek().value != "endcase":
            item_tok = self._peek()
            if item_tok.value == "default":
                self._advance()
                self._match(":")
                lbl, body_items = self._parse_generate_block_items()
                items.append(GenerateCaseItem((), True, body_items, item_tok.span, label=lbl))
            else:
                pats: list[Any] = []
                while True:
                    pats.append(self._parse_expr())
                    if not self._match(","):
                        break
                self._expect("PUNCT", ":")
                lbl, body_items = self._parse_generate_block_items()
                items.append(GenerateCaseItem(tuple(pats), False, body_items, item_tok.span, label=lbl))
        self._expect("IDENT", "endcase")
        return GenerateCase(expr, tuple(items), None, case_tok.span)

    # ------------------------------------------------------------------
    # Behavioral Always & Statements
    # ------------------------------------------------------------------

    def _parse_always_block(self) -> AlwaysBlock:
        kind_tok = self._advance()
        sens: list[SensitivityItem] = []
        is_star = kind_tok.value in ("always_comb", "always_latch")
        if self._match("@"):
            if self._match("*"):
                is_star = True
            else:
                self._expect("PUNCT", "(")
                if self._match("*"):
                    is_star = True
                else:
                    while self._peek().value != ")":
                        if self._peek().kind == "EOF":
                            raise self._error("Unterminated sensitivity list '@(...)'.")
                        st = self._peek()
                        edge = None
                        if st.value in ("posedge", "negedge"):
                            edge = self._advance().value
                        sig_expr = self._parse_expr()
                        sens.append(SensitivityItem(edge, sig_expr, st.span))
                        if self._peek().value in (",", "or"):
                            self._advance()
                        else:
                            break
                self._expect("PUNCT", ")")
        body = self._parse_stmt()
        return AlwaysBlock(kind_tok.value, tuple(sens), is_star, body, kind_tok.span)

    def _parse_stmt(self) -> Any:
        tok = self._peek()
        if tok.value == ";":
            self._advance()
            return NullStmt(tok.span)
        if tok.value in ("begin", "fork"):
            end_kw = "end" if tok.value == "begin" else "join"
            blk_tok = self._advance()
            label = None
            if self._match(":"):
                label = self._expect("IDENT").value
            stmts: list[Any] = []
            while self._peek().kind != "EOF" and self._peek().value != end_kw:
                # Ignore local variable declarations inside named blocks gracefully
                if self._peek().value in ("integer", "int", "logic", "reg"):
                    self._parse_net_decl_stmt()
                    continue
                stmts.append(self._parse_stmt())
            self._expect("IDENT", end_kw)
            return BlockStmt(blk_tok.value, label, tuple(stmts), blk_tok.span)
        if tok.value == "if":
            return self._parse_if_stmt()
        if tok.value in ("case", "casex", "casez"):
            return self._parse_case_stmt()
        if tok.value == "for":
            return self._parse_for_stmt()
        if tok.value == "while":
            w_tok = self._advance()
            self._expect("PUNCT", "(")
            cond = self._parse_expr()
            self._expect("PUNCT", ")")
            return WhileStmt(cond, self._parse_stmt(), w_tok.span)
        if tok.value == "#":
            self._advance()
            self._skip_delay()
            return self._parse_stmt()

        # System task / function call statement e.g. $display(...);
        if tok.kind == "IDENT" and tok.value.startswith("$"):
            _ = self._parse_expr()
            self._expect("PUNCT", ";")
            return NullStmt(tok.span)

        lhs = self._parse_lvalue()
        assign_tok = self._peek()
        if assign_tok.value in ("=", "<="):
            self._advance()
            if self._match("#"):
                self._skip_delay()
            rhs = self._parse_expr()
            self._expect("PUNCT", ";")
            return AssignStmt(lhs, rhs, blocking=(assign_tok.value == "="), span=assign_tok.span)

        raise self._error(
            f"Expected '=' or '<=' assignment in procedural statement, got '{assign_tok.value or assign_tok.kind}'.",
            assign_tok,
        )

    def _parse_if_stmt(self) -> IfStmt:
        if_tok = self._advance()
        self._expect("PUNCT", "(")
        cond = self._parse_expr()
        self._expect("PUNCT", ")")
        then_b = self._parse_stmt()
        else_b = self._parse_stmt() if self._match("else") else None
        return IfStmt(cond, then_b, else_b, if_tok.span)

    def _parse_case_stmt(self) -> CaseStmt:
        case_tok = self._advance()
        self._expect("PUNCT", "(")
        expr = self._parse_expr()
        self._expect("PUNCT", ")")
        items: list[CaseItem] = []
        while self._peek().kind != "EOF" and self._peek().value != "endcase":
            item_tok = self._peek()
            if item_tok.value == "default":
                self._advance()
                self._match(":")
                items.append(CaseItem((), True, self._parse_stmt(), item_tok.span))
            else:
                pats: list[Any] = []
                while True:
                    pats.append(self._parse_expr())
                    if not self._match(","):
                        break
                self._expect("PUNCT", ":")
                items.append(CaseItem(tuple(pats), False, self._parse_stmt(), item_tok.span))
        self._expect("IDENT", "endcase")
        return CaseStmt(case_tok.value, expr, tuple(items), case_tok.span)

    def _parse_for_stmt(self) -> ForStmt:
        for_tok = self._advance()
        self._expect("PUNCT", "(")
        if self._peek().value in ("integer", "int", "genvar"):
            self._advance()
        init_s = self._parse_for_assign() if self._peek().value != ";" else None
        self._expect("PUNCT", ";")
        cond = self._parse_expr()
        self._expect("PUNCT", ";")
        step_s = self._parse_for_assign() if self._peek().value != ")" else None
        self._expect("PUNCT", ")")
        body = self._parse_stmt()
        return ForStmt(init_s, cond, step_s, body, for_tok.span)

    def _parse_for_assign(self) -> AssignStmt:
        lhs = self._parse_lvalue()
        tok = self._peek()
        if tok.value == "=":
            self._advance()
            rhs = self._parse_expr()
            return AssignStmt(lhs, rhs, True, tok.span)
        if tok.value in ("++", "--"):
            self._advance()
            op = "+" if tok.value == "++" else "-"
            rhs = BinaryExpr(op, lhs, LiteralExpr("1", tok.span), tok.span)
            return AssignStmt(lhs, rhs, True, tok.span)
        if tok.value in ("+=", "-="):
            self._advance()
            op = tok.value[0]
            rhs = BinaryExpr(op, lhs, self._parse_expr(), tok.span)
            return AssignStmt(lhs, rhs, True, tok.span)
        raise self._error(f"Expected loop assignment operator, got '{tok.value}'.", tok)

    # ------------------------------------------------------------------
    # Expressions (Pratt Precedence Climbing)
    # ------------------------------------------------------------------

    def _parse_lvalue(self) -> Any:
        tok = self._peek()
        if tok.value == "{":
            return self._parse_concat_or_repeat()
        return self._parse_postfix()

    def _parse_expr(self, min_prec: int = 1) -> Any:
        lhs = self._parse_unary()
        while True:
            tok = self._peek()
            if tok.value == "?" and min_prec <= 0:
                break
            if tok.value == "?" and min_prec <= 1:
                self._advance()
                t_expr = self._parse_expr(min_prec=1)
                self._expect("PUNCT", ":")
                f_expr = self._parse_expr(min_prec=1)
                lhs = TernaryExpr(lhs, t_expr, f_expr, tok.span)
                continue

            prec = _BINARY_PRECEDENCE.get(tok.value)
            if prec is None or prec < min_prec:
                break
            op_tok = self._advance()
            next_min = prec if op_tok.value == "**" else prec + 1
            rhs = self._parse_expr(next_min)
            lhs = BinaryExpr(op_tok.value, lhs, rhs, op_tok.span)
        return lhs

    def _parse_unary(self) -> Any:
        tok = self._peek()
        if tok.kind == "OP" and tok.value in _UNARY_OPS:
            self._advance()
            return UnaryExpr(tok.value, self._parse_unary(), tok.span)
        return self._parse_postfix()

    def _parse_postfix(self) -> Any:
        node = self._parse_primary()
        while True:
            tok = self._peek()
            if tok.value == "[":
                self._advance()
                left = self._parse_expr()
                nxt = self._peek()
                if nxt.value in (":", "+:", "-:"):
                    mode = self._advance().value
                    right = self._parse_expr()
                    self._expect("PUNCT", "]")
                    node = SliceExpr(node, left, right, mode, tok.span)
                else:
                    self._expect("PUNCT", "]")
                    node = IndexExpr(node, left, tok.span)
                continue
            if tok.value == ".":
                self._advance()
                mem = self._expect("IDENT")
                node = MemberExpr(node, mem.value, tok.span)
                continue
            break
        return node

    def _parse_primary(self) -> Any:
        tok = self._peek()
        if tok.kind == "NUMBER":
            self._advance()
            return LiteralExpr(tok.value, tok.span)
        if tok.kind == "STRING":
            self._advance()
            return LiteralExpr(f'"{tok.value}"', tok.span)
        if tok.value == "(":
            self._advance()
            expr = self._parse_expr()
            self._expect("PUNCT", ")")
            return expr
        if tok.value == "{":
            return self._parse_concat_or_repeat()
        if tok.kind == "IDENT":
            self._advance()
            if self._peek().value == "(":
                self._advance()
                args: list[Any] = []
                while self._peek().value != ")":
                    args.append(self._parse_expr())
                    if not self._match(","):
                        break
                self._expect("PUNCT", ")")
                return CallExpr(tok.value, tuple(args), tok.span)
            return IdentExpr(tok.value, tok.span, tok.is_escaped)

        raise self._error(
            f"Unexpected token '{tok.value or tok.kind}' in expression.",
            tok,
        )

    def _parse_concat_or_repeat(self) -> Any:
        open_tok = self._expect("PUNCT", "{")
        if self._peek().value == "}":
            raise self._error("Empty concatenation '{}' is invalid.", open_tok)
        first = self._parse_expr()
        if self._peek().value == "{":
            self._advance()
            parts: list[Any] = []
            while self._peek().value != "}":
                parts.append(self._parse_expr())
                if not self._match(","):
                    break
            self._expect("PUNCT", "}")
            self._expect("PUNCT", "}")
            return RepeatExpr(first, tuple(parts), open_tok.span)

        parts = [first]
        while self._match(","):
            parts.append(self._parse_expr())
        self._expect("PUNCT", "}")
        return ConcatExpr(tuple(parts), open_tok.span)


def parse_verilog_text(
    text: str | PreprocessedSource,
    *,
    filename: str = "<verilog>",
) -> VerilogAst:
    """Parse raw or preprocessed Verilog/SV text into ``VerilogAst``."""
    return VerilogParser(text, filename=filename).parse()


def parse_verilog_sources(preprocessed: PreprocessedSource) -> VerilogAst:
    """Parse a ``PreprocessedSource`` compilation unit into ``VerilogAst``."""
    return VerilogParser(preprocessed).parse()


__all__ = [
    "AlwaysBlock",
    "AssignStmt",
    "BinaryExpr",
    "BlockStmt",
    "CallExpr",
    "CaseItem",
    "CaseStmt",
    "ConcatExpr",
    "ContinuousAssign",
    "DefparamItem",
    "ForStmt",
    "GateInstantiation",
    "GenerateCase",
    "GenerateCaseItem",
    "GenerateFor",
    "GenerateIf",
    "IdentExpr",
    "IfStmt",
    "IndexExpr",
    "InitialBlock",
    "LiteralExpr",
    "MemberExpr",
    "ModuleAst",
    "ModuleInstantiation",
    "NetDecl",
    "NullStmt",
    "ParamDecl",
    "PortConnection",
    "PortDecl",
    "RepeatExpr",
    "SensitivityItem",
    "SliceExpr",
    "TernaryExpr",
    "UnaryExpr",
    "VerilogAst",
    "VerilogLexer",
    "VerilogParser",
    "VerilogToken",
    "WhileStmt",
    "parse_verilog_sources",
    "parse_verilog_text",
]
