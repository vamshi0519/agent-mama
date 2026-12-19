"""Pass-1 Verilog/SV elaborator: parameters, generate unrolling, libraries & hierarchy.

Layer 1 module: imports Layer 0 (errors, logging_config) and Layer 1 core
siblings only.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    BitRef,
    CellDef,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    ParameterDef,
    PinDirection,
    Port,
)
from agent_mama.core.verilog_parser import (
    AlwaysBlock,
    AssignStmt,
    BinaryExpr,
    BlockStmt,
    CallExpr,
    CaseItem,
    CaseStmt,
    ConcatExpr,
    ContinuousAssign,
    DefparamItem,
    ForStmt,
    GateInstantiation,
    GenerateCase,
    GenerateFor,
    GenerateIf,
    IdentExpr,
    IfStmt,
    IndexExpr,
    InitialBlock,
    LiteralExpr,
    MemberExpr,
    ModuleAst,
    ModuleInstantiation,
    NetDecl,
    NullStmt,
    ParamDecl,
    PortConnection,
    PortDecl,
    RepeatExpr,
    SensitivityItem,
    SliceExpr,
    TernaryExpr,
    UnaryExpr,
    VerilogAst,
    WhileStmt,
    parse_verilog_sources,
)
from agent_mama.core.verilog_preprocessor import (
    DEFAULT_LIB_EXTENSIONS,
    DesignSourcesConfig,
    VerilogPreprocessor,
    parse_filelist,
    preprocess_verilog_text,
    resolve_design_sources,
)
from agent_mama.errors import ElaborationError, Severity, SourceSpan, VerilogSyntaxError

_BUILTIN_GATES: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "nand",
        "nor",
        "xor",
        "xnor",
        "buf",
        "not",
        "bufif0",
        "bufif1",
        "notif0",
        "notif1",
        "pulldown",
        "pullup",
    }
)

_SIZED_NUM_RE = re.compile(
    r"^(?:(\d+))?'([sS]?)([bBoOdDhH])([0-9a-fA-FxXzZ?_]+)$"
)
_BASED_UNSUPPORTED_CHARS = frozenset({"x", "X", "z", "Z", "?"})


# =============================================================================
# Constant & Verilog Literal Evaluation
# =============================================================================


@dataclass(frozen=True, slots=True)
class ConstVal:
    """Evaluated Verilog compile-time constant."""

    value: int | float
    width: int | None = None
    is_signed: bool = False
    is_real: bool = False
    has_xz: bool = False

    def as_int(self, span: SourceSpan | None = None) -> int:
        if self.has_xz:
            raise ElaborationError(
                "Cannot convert X/Z Verilog constant to integer in elaboration expression.",
                code="ELAB-106",
                span=span,
            )
        if self.is_real:
            return int(self.value)
        return int(self.value)

    def as_bool(self) -> bool:
        if self.has_xz:
            return False
        return bool(self.value)


def parse_verilog_literal(raw: str, span: SourceSpan | None = None) -> ConstVal:
    """Parse a Verilog/SV numeric or string literal into a :class:`ConstVal`."""
    text = raw.strip()
    if text in ("'0", "'1", "'x", "'X", "'z", "'Z"):
        ch = text[1].lower()
        if ch in ("x", "z"):
            return ConstVal(value=0, width=1, has_xz=True)
        return ConstVal(value=1 if ch == "1" else 0, width=1)
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        inner = text[1:-1]
        val = 0
        for ch in inner:
            val = (val << 8) | (ord(ch) & 0xFF)
        return ConstVal(value=val, width=max(8, len(inner) * 8), is_signed=False)

    cleaned = text.replace("_", "")
    m = _SIZED_NUM_RE.match(cleaned)
    if m:
        width_str, sign_flag, base_ch, digits = m.groups()
        width = int(width_str) if width_str else None
        is_signed = bool(sign_flag)
        base_lower = base_ch.lower()
        radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base_lower]
        if any(ch in _BASED_UNSUPPORTED_CHARS for ch in digits):
            return ConstVal(
                value=0,
                width=width or 1,
                is_signed=is_signed,
                has_xz=True,
            )
        try:
            int_val = int(digits, radix)
        except ValueError as exc:
            raise ElaborationError(
                f"Invalid Verilog numeric literal '{raw}'.",
                code="ELAB-107",
                span=span,
            ) from exc
        if width is not None and width > 0:
            mask = (1 << width) - 1
            int_val &= mask
            if is_signed and (int_val & (1 << (width - 1))):
                int_val -= 1 << width
        return ConstVal(value=int_val, width=width, is_signed=is_signed)

    if "." in cleaned or "e" in cleaned.lower():
        try:
            return ConstVal(value=float(cleaned), is_real=True)
        except ValueError as exc:
            raise ElaborationError(
                f"Invalid Verilog real literal '{raw}'.",
                code="ELAB-107",
                span=span,
            ) from exc

    try:
        return ConstVal(value=int(cleaned, 10), is_signed=True)
    except ValueError as exc:
        raise ElaborationError(
            f"Unsupported Verilog literal '{raw}'.",
            code="ELAB-107",
            span=span,
        ) from exc


def parse_verilog_literal_bits(
    raw: str,
    *,
    target_width: int | None = None,
    span: SourceSpan | None = None,
) -> tuple[str, ...]:
    """Expand a Verilog/SV literal into canonical MSB-to-LSB ``('0'|'1'|'x'|'z')`` bits."""
    text = raw.strip()
    if text in ("'0", "'1", "'x", "'X", "'z", "'Z"):
        fill = text[1].lower()
        w = target_width if (target_width is not None and target_width > 0) else 1
        return tuple(fill for _ in range(w))

    cleaned = text.replace("_", "")
    m = _SIZED_NUM_RE.match(cleaned)
    if m:
        width_str, _sign_flag, base_ch, digits = m.groups()
        base_lower = base_ch.lower()
        explicit_w = int(width_str) if width_str else None
        raw_bits: list[str] = []
        if base_lower == "b":
            for d in digits:
                dl = d.lower()
                raw_bits.append("z" if dl == "?" else dl)
        elif base_lower == "o":
            for d in digits:
                dl = d.lower()
                if dl == "x":
                    raw_bits.extend(("x", "x", "x"))
                elif dl in ("z", "?"):
                    raw_bits.extend(("z", "z", "z"))
                else:
                    v = int(dl, 8)
                    raw_bits.extend(str((v >> b) & 1) for b in (2, 1, 0))
        elif base_lower == "h":
            for d in digits:
                dl = d.lower()
                if dl == "x":
                    raw_bits.extend(("x", "x", "x", "x"))
                elif dl in ("z", "?"):
                    raw_bits.extend(("z", "z", "z", "z"))
                else:
                    v = int(dl, 16)
                    raw_bits.extend(str((v >> b) & 1) for b in (3, 2, 1, 0))
        else:  # decimal
            if any(ch in _BASED_UNSUPPORTED_CHARS for ch in digits):
                fill = "z" if ("z" in digits.lower()) else "x"
                w = explicit_w or target_width or 1
                return tuple(fill for _ in range(w))
            iv = int(digits, 10)
            w = explicit_w or max(1, iv.bit_length())
            raw_bits = ["1" if ((iv >> b) & 1) else "0" for b in range(w - 1, -1, -1)]

        out_w = explicit_w or len(raw_bits)
        if len(raw_bits) > out_w:
            sized = raw_bits[-out_w:]
        elif len(raw_bits) < out_w:
            ext = raw_bits[0] if raw_bits and raw_bits[0] in ("x", "z") else "0"
            sized = [ext] * (out_w - len(raw_bits)) + raw_bits
        else:
            sized = raw_bits
        return tuple(sized)

    cv = parse_verilog_literal(raw, span=span)
    iv = cv.as_int(span)
    w = target_width if (target_width is not None and target_width > 0) else max(1, iv.bit_length())
    return tuple("1" if ((iv >> b) & 1) else "0" for b in range(w - 1, -1, -1))


def _coerce_const(raw: Any, span: SourceSpan | None = None) -> ConstVal:
    if isinstance(raw, ConstVal):
        return raw
    if isinstance(raw, bool):
        return ConstVal(value=int(raw), width=1)
    if isinstance(raw, int):
        return ConstVal(value=raw, is_signed=(raw < 0))
    if isinstance(raw, float):
        return ConstVal(value=raw, is_real=True)
    if isinstance(raw, str):
        return parse_verilog_literal(raw, span=span)
    raise ElaborationError(
        f"Unsupported constant value type '{type(raw).__name__}'.",
        code="ELAB-107",
        span=span,
    )


class _ConstEvaluator:
    """Evaluates constant AST expressions in an active parameter/genvar scope."""

    def __init__(
        self,
        env: Mapping[str, ConstVal],
        *,
        param_asts: Mapping[str, ParamDecl] | None = None,
    ) -> None:
        self.env: dict[str, ConstVal] = dict(env)
        self.param_asts = param_asts or {}
        self._stack: set[str] = set()

    def eval(self, expr: Any) -> ConstVal:
        if expr is None:
            raise ElaborationError("Missing expression where constant is required.", code="ELAB-108")
        if isinstance(expr, ConstVal):
            return expr
        if isinstance(expr, (int, float, bool, str)):
            return _coerce_const(expr)
        if isinstance(expr, LiteralExpr):
            return parse_verilog_literal(expr.raw, expr.span)
        if isinstance(expr, IdentExpr):
            if expr.name in self.env:
                return self.env[expr.name]
            if expr.name in self.param_asts:
                if expr.name in self._stack:
                    raise ElaborationError(
                        f"Circular parameter dependency involving '{expr.name}'.",
                        code="ELAB-101",
                        span=expr.span,
                    )
                decl = self.param_asts[expr.name]
                if decl.value is None:
                    raise ElaborationError(
                        f"Parameter '{expr.name}' has no default value or override.",
                        code="ELAB-105",
                        span=expr.span,
                    )
                self._stack.add(expr.name)
                try:
                    val = self.eval(decl.value)
                finally:
                    self._stack.remove(expr.name)
                self.env[expr.name] = val
                return val
            raise ElaborationError(
                f"Identifier '{expr.name}' is not a compile-time constant.",
                code="ELAB-108",
                span=expr.span,
            )
        if isinstance(expr, UnaryExpr):
            return self._eval_unary(expr)
        if isinstance(expr, BinaryExpr):
            return self._eval_binary(expr)
        if isinstance(expr, TernaryExpr):
            cond = self.eval(expr.cond)
            return self.eval(expr.true_expr if cond.as_bool() else expr.false_expr)
        if isinstance(expr, ConcatExpr):
            acc = 0
            total_w = 0
            for part in expr.parts:
                pv = self.eval(part)
                pw = pv.width if pv.width is not None else 32
                mask = (1 << pw) - 1
                acc = (acc << pw) | (pv.as_int(expr.span) & mask)
                total_w += pw
            return ConstVal(value=acc, width=max(1, total_w))
        if isinstance(expr, RepeatExpr):
            cnt = self.eval(expr.count).as_int(expr.span)
            if cnt < 0:
                raise ElaborationError(
                    f"Negative replication count {cnt}.",
                    code="ELAB-109",
                    span=expr.span,
                )
            inner = ConcatExpr(expr.parts, expr.span)
            iv = self.eval(inner)
            iw = iv.width if iv.width is not None else 32
            if cnt == 0:
                return ConstVal(value=0, width=0)
            chunk = iv.as_int(expr.span) & ((1 << iw) - 1)
            acc = 0
            for _ in range(cnt):
                acc = (acc << iw) | chunk
            return ConstVal(value=acc, width=cnt * iw)
        if isinstance(expr, IndexExpr):
            tv = self.eval(expr.target).as_int(expr.span)
            idx = self.eval(expr.index).as_int(expr.span)
            if idx < 0:
                return ConstVal(value=0, width=1)
            return ConstVal(value=(tv >> idx) & 1, width=1)
        if isinstance(expr, SliceExpr):
            tv = self.eval(expr.target).as_int(expr.span)
            left = self.eval(expr.left).as_int(expr.span)
            right = self.eval(expr.right).as_int(expr.span)
            if expr.mode == "+":
                raise ElaborationError("Unexpected slice mode.", code="ELAB-109", span=expr.span)
            if expr.mode == "+:":
                lsb = left
                width = right
            elif expr.mode == "-:":
                lsb = left - right + 1
                width = right
            else:
                lsb = min(left, right)
                width = abs(left - right) + 1
            if width <= 0:
                return ConstVal(value=0, width=0)
            val = (tv >> max(0, lsb)) & ((1 << width) - 1)
            return ConstVal(value=val, width=width)
        if isinstance(expr, CallExpr):
            return self._eval_call(expr)
        raise ElaborationError(
            f"Unsupported constant expression node '{type(expr).__name__}'.",
            code="ELAB-108",
            span=getattr(expr, "span", None),
        )

    def _eval_unary(self, expr: UnaryExpr) -> ConstVal:
        val = self.eval(expr.operand)
        op = expr.op
        if val.is_real:
            if op == "+":
                return val
            if op == "-":
                return ConstVal(value=-float(val.value), is_real=True)
            if op == "!":
                return ConstVal(value=0 if val.value else 1, width=1)
            raise ElaborationError(
                f"Unary operator '{op}' is invalid on real constant.",
                code="ELAB-109",
                span=expr.span,
            )
        iv = val.as_int(expr.span)
        w = val.width
        if op == "+":
            return val
        if op == "-":
            return ConstVal(value=-iv, width=w, is_signed=True)
        if op == "!":
            return ConstVal(value=0 if iv else 1, width=1)
        if op == "~":
            if w is not None and w > 0:
                return ConstVal(value=(~iv) & ((1 << w) - 1), width=w)
            return ConstVal(value=~iv, is_signed=True)
        if op in ("&", "~&", "|", "~|", "^", "^~", "~^"):
            eff_w = w if w is not None else max(1, iv.bit_length())
            masked = iv & ((1 << eff_w) - 1)
            all_ones = (1 << eff_w) - 1
            if op == "&":
                bit = 1 if masked == all_ones else 0
            elif op == "~&":
                bit = 0 if masked == all_ones else 1
            elif op == "|":
                bit = 1 if masked != 0 else 0
            elif op == "~|":
                bit = 0 if masked != 0 else 1
            elif op == "^":
                bit = masked.bit_count() & 1
            else:
                bit = 1 ^ (masked.bit_count() & 1)
            return ConstVal(value=bit, width=1)
        raise ElaborationError(f"Unsupported unary operator '{op}'.", code="ELAB-109", span=expr.span)

    def _eval_binary(self, expr: BinaryExpr) -> ConstVal:
        op = expr.op
        if op == "&&":
            lv = self.eval(expr.left)
            if not lv.as_bool():
                return ConstVal(value=0, width=1)
            rv = self.eval(expr.right)
            return ConstVal(value=1 if rv.as_bool() else 0, width=1)
        if op == "||":
            lv = self.eval(expr.left)
            if lv.as_bool():
                return ConstVal(value=1, width=1)
            rv = self.eval(expr.right)
            return ConstVal(value=1 if rv.as_bool() else 0, width=1)

        lv = self.eval(expr.left)
        rv = self.eval(expr.right)

        if op in ("===", "!=="):
            same = (lv.has_xz == rv.has_xz) and (lv.value == rv.value)
            res = same if op == "===" else not same
            return ConstVal(value=1 if res else 0, width=1)

        if lv.has_xz or rv.has_xz:
            return ConstVal(value=0, width=1, has_xz=True)

        if lv.is_real or rv.is_real:
            lf = float(lv.value)
            rf = float(rv.value)
            if op == "+":
                return ConstVal(value=lf + rf, is_real=True)
            if op == "-":
                return ConstVal(value=lf - rf, is_real=True)
            if op == "*":
                return ConstVal(value=lf * rf, is_real=True)
            if op == "/":
                if rf == 0.0:
                    raise ElaborationError("Division by zero in constant expression.", code="ELAB-109", span=expr.span)
                return ConstVal(value=lf / rf, is_real=True)
            if op == "**":
                return ConstVal(value=lf**rf, is_real=True)
            if op == "==":
                return ConstVal(value=1 if lf == rf else 0, width=1)
            if op == "!=":
                return ConstVal(value=1 if lf != rf else 0, width=1)
            if op == "<":
                return ConstVal(value=1 if lf < rf else 0, width=1)
            if op == "<=":
                return ConstVal(value=1 if lf <= rf else 0, width=1)
            if op == ">":
                return ConstVal(value=1 if lf > rf else 0, width=1)
            if op == ">=":
                return ConstVal(value=1 if lf >= rf else 0, width=1)

        li = lv.as_int(expr.span)
        ri = rv.as_int(expr.span)
        out_w: int | None = None
        if lv.width is not None and rv.width is not None:
            out_w = max(lv.width, rv.width)

        if op == "+":
            return ConstVal(value=li + ri, width=out_w)
        if op == "-":
            return ConstVal(value=li - ri, width=out_w, is_signed=(lv.is_signed or rv.is_signed))
        if op == "*":
            return ConstVal(value=li * ri, width=out_w)
        if op == "/":
            if ri == 0:
                raise ElaborationError("Division by zero in constant expression.", code="ELAB-109", span=expr.span)
            # Verilog integer division truncates toward zero
            q = int(li / ri)
            return ConstVal(value=q, width=out_w)
        if op == "%":
            if ri == 0:
                raise ElaborationError("Modulo by zero in constant expression.", code="ELAB-109", span=expr.span)
            r = li - int(li / ri) * ri
            return ConstVal(value=r, width=out_w)
        if op == "**":
            if ri < 0:
                return ConstVal(value=0 if abs(li) != 1 else (1 if (ri % 2 == 0 or li == 1) else -1))
            return ConstVal(value=int(li**ri), width=out_w)
        if op in ("<<", "<<<"):
            res = li << max(0, ri)
            if lv.width is not None:
                res &= (1 << lv.width) - 1
            return ConstVal(value=res, width=lv.width)
        if op in (">>", ">>>"):
            sh = max(0, ri)
            if op == ">>>" and lv.is_signed:
                return ConstVal(value=li >> sh, width=lv.width, is_signed=True)
            if lv.width is not None and li < 0:
                li &= (1 << lv.width) - 1
            return ConstVal(value=li >> sh, width=lv.width)
        if op == "&":
            return ConstVal(value=li & ri, width=out_w)
        if op == "|":
            return ConstVal(value=li | ri, width=out_w)
        if op == "^":
            return ConstVal(value=li ^ ri, width=out_w)
        if op in ("^~", "~^"):
            res = ~(li ^ ri)
            if out_w is not None:
                res &= (1 << out_w) - 1
            return ConstVal(value=res, width=out_w)
        if op == "==":
            return ConstVal(value=1 if li == ri else 0, width=1)
        if op == "!=":
            return ConstVal(value=1 if li != ri else 0, width=1)
        if op == "<":
            return ConstVal(value=1 if li < ri else 0, width=1)
        if op == "<=":
            return ConstVal(value=1 if li <= ri else 0, width=1)
        if op == ">":
            return ConstVal(value=1 if li > ri else 0, width=1)
        if op == ">=":
            return ConstVal(value=1 if li >= ri else 0, width=1)

        raise ElaborationError(f"Unsupported binary operator '{op}'.", code="ELAB-109", span=expr.span)

    def _eval_call(self, expr: CallExpr) -> ConstVal:
        fname = expr.name
        if fname == "$clog2":
            if len(expr.args) != 1:
                raise ElaborationError("$clog2 expects 1 argument.", code="ELAB-110", span=expr.span)
            n = self.eval(expr.args[0]).as_int(expr.span)
            if n <= 1:
                return ConstVal(value=0)
            return ConstVal(value=math.ceil(math.log2(n)))
        if fname == "$bits":
            if len(expr.args) != 1:
                raise ElaborationError("$bits expects 1 argument.", code="ELAB-110", span=expr.span)
            arg = self.eval(expr.args[0])
            return ConstVal(value=arg.width if arg.width is not None else 32)
        if fname in ("$signed", "$unsigned"):
            if len(expr.args) != 1:
                raise ElaborationError(f"{fname} expects 1 argument.", code="ELAB-110", span=expr.span)
            v = self.eval(expr.args[0])
            is_s = fname == "$signed"
            return ConstVal(value=v.value, width=v.width, is_signed=is_s, is_real=v.is_real, has_xz=v.has_xz)
        raise ElaborationError(
            f"Unsupported constant function call '{fname}'.",
            code="ELAB-110",
            span=expr.span,
        )


def eval_const_expr(
    expr: Any,
    env: Mapping[str, ConstVal] | None = None,
    *,
    param_asts: Mapping[str, ParamDecl] | None = None,
) -> ConstVal:
    """Evaluate a Verilog constant expression against ``env``."""
    return _ConstEvaluator(env or {}, param_asts=param_asts).eval(expr)


# =============================================================================
# AST Constant Substitution (for Generate-Block Unrolling)
# =============================================================================


def _substitute_ast_node(
    node: Any,
    const_env: Mapping[str, ConstVal],
    net_rename: Mapping[str, str] | None = None,
) -> Any:
    """Recursively bind genvar/local constants and renamed local nets into AST nodes."""
    if node is None or isinstance(node, (int, float, bool, str, SourceSpan)):
        return node
    if isinstance(node, tuple):
        return tuple(_substitute_ast_node(item, const_env, net_rename) for item in node)
    if isinstance(node, IdentExpr):
        if net_rename and node.name in net_rename:
            return IdentExpr(net_rename[node.name], node.span, node.is_escaped)
        if node.name in const_env:
            cv = const_env[node.name]
            if not cv.has_xz:
                return LiteralExpr(str(cv.value), node.span)
        return node
    if isinstance(node, LiteralExpr):
        return node
    if isinstance(node, MemberExpr):
        return MemberExpr(
            _substitute_ast_node(node.target, const_env, net_rename),
            node.member,
            node.span,
        )
    if isinstance(node, IndexExpr):
        return IndexExpr(
            _substitute_ast_node(node.target, const_env, net_rename),
            _substitute_ast_node(node.index, const_env, net_rename),
            node.span,
        )
    if isinstance(node, SliceExpr):
        return SliceExpr(
            _substitute_ast_node(node.target, const_env, net_rename),
            _substitute_ast_node(node.left, const_env, net_rename),
            _substitute_ast_node(node.right, const_env, net_rename),
            node.mode,
            node.span,
        )
    if isinstance(node, ConcatExpr):
        return ConcatExpr(
            _substitute_ast_node(node.parts, const_env, net_rename),
            node.span,
        )
    if isinstance(node, RepeatExpr):
        return RepeatExpr(
            _substitute_ast_node(node.count, const_env, net_rename),
            _substitute_ast_node(node.parts, const_env, net_rename),
            node.span,
        )
    if isinstance(node, UnaryExpr):
        return UnaryExpr(
            node.op,
            _substitute_ast_node(node.operand, const_env, net_rename),
            node.span,
        )
    if isinstance(node, BinaryExpr):
        return BinaryExpr(
            node.op,
            _substitute_ast_node(node.left, const_env, net_rename),
            _substitute_ast_node(node.right, const_env, net_rename),
            node.span,
        )
    if isinstance(node, TernaryExpr):
        return TernaryExpr(
            _substitute_ast_node(node.cond, const_env, net_rename),
            _substitute_ast_node(node.true_expr, const_env, net_rename),
            _substitute_ast_node(node.false_expr, const_env, net_rename),
            node.span,
        )
    if isinstance(node, CallExpr):
        return CallExpr(
            node.name,
            _substitute_ast_node(node.args, const_env, net_rename),
            node.span,
        )
    if isinstance(node, PortConnection):
        return PortConnection(
            node.port_name,
            _substitute_ast_node(node.expr, const_env, net_rename),
            node.is_wildcard,
            node.span,
        )
    if isinstance(node, ModuleInstantiation):
        rng = (
            (
                _substitute_ast_node(node.range_expr[0], const_env, net_rename),
                _substitute_ast_node(node.range_expr[1], const_env, net_rename),
            )
            if node.range_expr is not None
            else None
        )
        return ModuleInstantiation(
            module_name=node.module_name,
            inst_name=node.inst_name,
            param_overrides=_substitute_ast_node(node.param_overrides, const_env, None),
            connections=_substitute_ast_node(node.connections, const_env, net_rename),
            range_expr=rng,
            span=node.span,
        )
    if isinstance(node, GateInstantiation):
        return GateInstantiation(
            gate_type=node.gate_type,
            inst_name=node.inst_name,
            args=_substitute_ast_node(node.args, const_env, net_rename),
            span=node.span,
        )
    if isinstance(node, ContinuousAssign):
        return ContinuousAssign(
            lhs=_substitute_ast_node(node.lhs, const_env, net_rename),
            rhs=_substitute_ast_node(node.rhs, const_env, net_rename),
            span=node.span,
        )
    if isinstance(node, SensitivityItem):
        return SensitivityItem(
            node.edge,
            _substitute_ast_node(node.expr, const_env, net_rename),
            node.span,
        )
    if isinstance(node, AlwaysBlock):
        return AlwaysBlock(
            kind=node.kind,
            sensitivity=_substitute_ast_node(node.sensitivity, const_env, net_rename),
            is_star=node.is_star,
            body=_substitute_ast_node(node.body, const_env, net_rename),
            span=node.span,
        )
    if isinstance(node, InitialBlock):
        return InitialBlock(
            body=_substitute_ast_node(node.body, const_env, net_rename),
            span=node.span,
        )
    if isinstance(node, NullStmt):
        return node
    if isinstance(node, BlockStmt):
        return BlockStmt(
            node.kind,
            node.label,
            _substitute_ast_node(node.stmts, const_env, net_rename),
            node.span,
        )
    if isinstance(node, AssignStmt):
        return AssignStmt(
            _substitute_ast_node(node.lhs, const_env, net_rename),
            _substitute_ast_node(node.rhs, const_env, net_rename),
            node.blocking,
            node.span,
        )
    if isinstance(node, IfStmt):
        return IfStmt(
            _substitute_ast_node(node.cond, const_env, net_rename),
            _substitute_ast_node(node.then_branch, const_env, net_rename),
            _substitute_ast_node(node.else_branch, const_env, net_rename),
            node.span,
        )
    if isinstance(node, CaseItem):
        return CaseItem(
            _substitute_ast_node(node.patterns, const_env, net_rename),
            node.is_default,
            _substitute_ast_node(node.body, const_env, net_rename),
            node.span,
        )
    if isinstance(node, CaseStmt):
        return CaseStmt(
            node.kind,
            _substitute_ast_node(node.expr, const_env, net_rename),
            _substitute_ast_node(node.items, const_env, net_rename),
            node.span,
        )
    if isinstance(node, ForStmt):
        # Preserve procedural loop index inside ForStmt body if it shadows a constant
        return ForStmt(
            _substitute_ast_node(node.init, const_env, net_rename),
            _substitute_ast_node(node.cond, const_env, net_rename),
            _substitute_ast_node(node.step, const_env, net_rename),
            _substitute_ast_node(node.body, const_env, net_rename),
            node.span,
        )
    if isinstance(node, WhileStmt):
        return WhileStmt(
            _substitute_ast_node(node.cond, const_env, net_rename),
            _substitute_ast_node(node.body, const_env, net_rename),
            node.span,
        )
    return node


# =============================================================================
# Configuration, Source Tracking & Result Records
# =============================================================================


@dataclass(frozen=True, slots=True)
class SourceUnit:
    """Provenance record for a parsed Verilog/SV source unit."""

    source_name: str
    library: str
    format_name: str
    interface_only: bool
    timescale: str | None
    included_files: tuple[str, ...]
    module_names: tuple[str, ...]


@dataclass(slots=True)
class _ModuleEntry:
    """Registered AST module inside a logical design library."""

    ast: ModuleAst
    library: str
    source_name: str
    interface_only: bool = False
    timescale: str | None = None


@dataclass(frozen=True, slots=True)
class BlackBoxRecord:
    """Elaborated black-box diagnostic summary."""

    module_name: str
    reason: str  # "explicit" | "interface_only" | "unresolved"
    library: str | None = None
    source_name: str | None = None
    port_names: tuple[str, ...] = ()
    instance_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NetDiagnostic:
    """Bit-level connectivity, width, or abstraction diagnostic from Pass-2 elaboration."""

    kind: str  # "multi_driver" | "undriven" | "width_mismatch" | "out_of_bounds" | "rtl_disallowed"
    module_name: str
    signal: str
    message: str
    severity: Severity = Severity.WARNING
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "module_name": self.module_name,
            "signal": self.signal,
            "message": self.message,
            "severity": self.severity.value,
            "span": {"file": self.span.file, "line": self.span.line, "col": self.span.col}
            if self.span
            else None,
        }


@dataclass(slots=True)
class BitDriverLoad:
    """Per-bit canonical driver and load record inside a module."""

    bit_key: str
    net_name: str
    bit: int | None = None
    const_driver: str | None = None
    drivers: list[str] = field(default_factory=list)
    loads: list[str] = field(default_factory=list)
    inout_endpoints: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ModuleConnectivityGraph:
    """Exact bit-blasted driver/load graph produced by Pass-2 elaboration."""

    module_name: str
    bits: dict[str, BitDriverLoad] = field(default_factory=dict)
    constant_bits: dict[str, str] = field(default_factory=dict)
    diagnostics: list[NetDiagnostic] = field(default_factory=list)

    def _normalize_key(self, net_name: str, bit: int | None = None) -> str:
        if bit is None:
            return net_name
        cand = f"{net_name}[{bit}]"
        if cand in self.bits:
            return cand
        if net_name in self.bits:
            return net_name
        return cand

    def get_bit_drivers(self, net_name: str, bit: int | None = None) -> tuple[str, ...]:
        key = self._normalize_key(net_name, bit)
        rec = self.bits.get(key)
        return tuple(rec.drivers) if rec else ()

    def get_bit_loads(self, net_name: str, bit: int | None = None) -> tuple[str, ...]:
        key = self._normalize_key(net_name, bit)
        rec = self.bits.get(key)
        return tuple(rec.loads) if rec else ()

    def multi_driven_bits(self) -> tuple[str, ...]:
        return tuple(d.signal for d in self.diagnostics if d.kind == "multi_driver")

    def undriven_bits(self) -> tuple[str, ...]:
        return tuple(d.signal for d in self.diagnostics if d.kind == "undriven")

    def to_dict(self) -> dict[str, Any]:
        return {
            "module_name": self.module_name,
            "bit_count": len(self.bits),
            "constant_bits": dict(self.constant_bits),
            "bits": {
                k: {
                    "net_name": b.net_name,
                    "bit": b.bit,
                    "const_driver": b.const_driver,
                    "drivers": list(b.drivers),
                    "loads": list(b.loads),
                    "inout_endpoints": list(b.inout_endpoints),
                }
                for k, b in self.bits.items()
            },
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }


@dataclass(frozen=True, slots=True)
class ElaborationOptions:
    """Pass-1 & Pass-2 elaboration policy knobs."""

    allow_unresolved_blackboxes: bool = True
    duplicate_module_policy: str = "override"  # "override" | "ignore" | "error"
    max_generate_iterations: int = 100_000
    max_hierarchy_depth: int = 256
    pass_level: int = 2  # 1 = Pass-1 only, 2 = Pass-1 + Pass-2 bit-blasting & classification
    design_level_mode: str = "default"  # "default" | "rtl" | "no_rtl"
    no_limited_rtl: bool = False
    strict_no_rtl: bool = False

    def __post_init__(self) -> None:
        if self.duplicate_module_policy not in ("override", "ignore", "error"):
            raise ElaborationError(
                f"Invalid duplicate_module_policy '{self.duplicate_module_policy}'.",
                code="ELAB-002",
            )
        if self.pass_level not in (1, 2):
            raise ElaborationError(
                f"Invalid elaboration pass_level {self.pass_level}; expected 1 or 2.",
                code="ELAB-003",
            )
        if self.design_level_mode not in ("default", "rtl", "no_rtl"):
            raise ElaborationError(
                f"Invalid design_level_mode '{self.design_level_mode}'.",
                code="ELAB-004",
            )


@dataclass(slots=True)
class UnrolledModuleArtifact:
    """Retained Pass-1 unrolled items consumed by Pass-2 & RTL Synthesis."""

    module_name: str
    source_module: str
    library: str
    eval_params: dict[str, ConstVal]
    local_params: dict[str, ConstVal]
    assigns: list[ContinuousAssign] = field(default_factory=list)
    always_blocks: list[AlwaysBlock] = field(default_factory=list)
    initial_blocks: list[InitialBlock] = field(default_factory=list)
    gates: list[tuple[str, GateInstantiation]] = field(default_factory=list)
    module_insts: list[tuple[str, ModuleInstantiation]] = field(default_factory=list)
    is_blackbox: bool = False


@dataclass(frozen=True, slots=True)
class ElaborationLintReport:
    """Consolidated pre-DFT elaboration lint summary (Milestone M027)."""

    top_module: str | None
    syntax_errors: tuple[str, ...]
    width_mismatches: tuple[NetDiagnostic, ...]
    floating_inputs: tuple[NetDiagnostic, ...]
    multi_drivers: tuple[NetDiagnostic, ...]
    combinational_loops: tuple[NetDiagnostic, ...]
    black_boxes: tuple[BlackBoxRecord, ...]

    @property
    def has_errors(self) -> bool:
        return bool(
            self.syntax_errors
            or self.combinational_loops
            or any(d.severity == Severity.ERROR for d in self.multi_drivers)
        )

    @property
    def total_issues(self) -> int:
        return (
            len(self.syntax_errors)
            + len(self.width_mismatches)
            + len(self.floating_inputs)
            + len(self.multi_drivers)
            + len(self.combinational_loops)
            + len(self.black_boxes)
        )

    def format_report(self) -> str:
        lines = [
            f"// Elaboration Lint Report — Top: {self.top_module or '<none>'}",
            f"//   Syntax Errors       : {len(self.syntax_errors)}",
            f"//   Width Mismatches    : {len(self.width_mismatches)}",
            f"//   Floating/Undriven   : {len(self.floating_inputs)}",
            f"//   Multi-Driven Nets   : {len(self.multi_drivers)}",
            f"//   Combinational Loops : {len(self.combinational_loops)}",
            f"//   Black Boxes         : {len(self.black_boxes)}",
        ]
        for err in self.syntax_errors:
            lines.append(f"  [SYNTAX] {err}")
        for d in (*self.width_mismatches, *self.floating_inputs, *self.multi_drivers, *self.combinational_loops):
            lines.append(f"  [{d.kind.upper()}] {d.module_name}::{d.signal} — {d.message}")
        for bb in self.black_boxes:
            lines.append(f"  [BLACKBOX] {bb.module_name} ({bb.reason})")
        return "\n".join(lines)


@dataclass(slots=True)
class ElaborationResult:
    """Complete output of Pass-1 & Pass-2 elaboration and diagnostics."""

    design_ir: DesignIR
    top_module: str
    libraries_used: tuple[str, ...]
    black_boxes: tuple[BlackBoxRecord, ...]
    module_sources: dict[str, str]
    module_libraries: dict[str, str]
    specializations: dict[str, str]
    unrolled_modules: dict[str, UnrolledModuleArtifact]
    connectivity: dict[str, ModuleConnectivityGraph] = field(default_factory=dict)
    lint_diagnostics: list[NetDiagnostic] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


# =============================================================================
# Pass-2 Bit-Blaster, Connectivity Graph & RTL/Gate Classifier
# =============================================================================


def _is_structural_signal_expr(expr: Any) -> bool:
    """Return True iff ``expr`` uses pure wiring/constants without behavioral operators."""
    if expr is None:
        return True
    if isinstance(expr, (LiteralExpr, IdentExpr)):
        return True
    if isinstance(expr, IndexExpr):
        return _is_structural_signal_expr(expr.target)
    if isinstance(expr, SliceExpr):
        return _is_structural_signal_expr(expr.target)
    if isinstance(expr, ConcatExpr):
        return all(_is_structural_signal_expr(p) for p in expr.parts)
    if isinstance(expr, RepeatExpr):
        return all(_is_structural_signal_expr(p) for p in expr.parts)
    return False


def _collect_stmt_lvalue_and_load_exprs(
    stmt: Any,
    lhs_exprs: list[Any],
    rhs_exprs: list[Any],
) -> None:
    """Collect assigned LHS targets and read RHS/control expressions from procedural ASTs."""
    if stmt is None or isinstance(stmt, NullStmt):
        return
    if isinstance(stmt, BlockStmt):
        for s in stmt.stmts:
            _collect_stmt_lvalue_and_load_exprs(s, lhs_exprs, rhs_exprs)
    elif isinstance(stmt, AssignStmt):
        lhs_exprs.append(stmt.lhs)
        rhs_exprs.append(stmt.rhs)
    elif isinstance(stmt, IfStmt):
        rhs_exprs.append(stmt.cond)
        _collect_stmt_lvalue_and_load_exprs(stmt.then_branch, lhs_exprs, rhs_exprs)
        if stmt.else_branch is not None:
            _collect_stmt_lvalue_and_load_exprs(stmt.else_branch, lhs_exprs, rhs_exprs)
    elif isinstance(stmt, CaseStmt):
        rhs_exprs.append(stmt.expr)
        for item in stmt.items:
            rhs_exprs.extend(item.patterns)
            _collect_stmt_lvalue_and_load_exprs(item.body, lhs_exprs, rhs_exprs)
    elif isinstance(stmt, ForStmt):
        if stmt.init is not None:
            lhs_exprs.append(stmt.init.lhs)
            rhs_exprs.append(stmt.init.rhs)
        rhs_exprs.append(stmt.cond)
        if stmt.step is not None:
            rhs_exprs.append(stmt.step.rhs)
        _collect_stmt_lvalue_and_load_exprs(stmt.body, lhs_exprs, rhs_exprs)
    elif isinstance(stmt, WhileStmt):
        rhs_exprs.append(stmt.cond)
        _collect_stmt_lvalue_and_load_exprs(stmt.body, lhs_exprs, rhs_exprs)


def _collect_expr_signal_refs(
    expr: Any,
    out_exprs: list[Any],
) -> None:
    """Collect leaf signal references/slices/indices read inside a compound expression."""
    if expr is None or isinstance(expr, LiteralExpr):
        return
    if isinstance(expr, (IdentExpr, IndexExpr, SliceExpr)):
        out_exprs.append(expr)
        if isinstance(expr, IndexExpr) and not isinstance(expr.index, LiteralExpr):
            _collect_expr_signal_refs(expr.index, out_exprs)
        return
    if isinstance(expr, (ConcatExpr, RepeatExpr)):
        for p in expr.parts:
            _collect_expr_signal_refs(p, out_exprs)
    elif isinstance(expr, UnaryExpr):
        _collect_expr_signal_refs(expr.operand, out_exprs)
    elif isinstance(expr, BinaryExpr):
        _collect_expr_signal_refs(expr.left, out_exprs)
        _collect_expr_signal_refs(expr.right, out_exprs)
    elif isinstance(expr, TernaryExpr):
        _collect_expr_signal_refs(expr.cond, out_exprs)
        _collect_expr_signal_refs(expr.true_expr, out_exprs)
        _collect_expr_signal_refs(expr.false_expr, out_exprs)
    elif isinstance(expr, CallExpr):
        for a in expr.args:
            _collect_expr_signal_refs(a, out_exprs)


class _Pass2Elaborator:
    """Pass-2 bit-blasting, bus slicing, net connectivity, and RTL/Gate classifier."""

    def __init__(
        self,
        design_ir: DesignIR,
        unrolled_modules: Mapping[str, UnrolledModuleArtifact],
        *,
        cell_registry: CellLibraryRegistry | None,
        options: ElaborationOptions,
        design_level_overrides: Mapping[str, DesignAbstraction],
    ) -> None:
        self.ir = design_ir
        self.unrolled = unrolled_modules
        self.cell_registry = cell_registry
        self.options = options
        self.level_overrides = design_level_overrides
        self.connectivity: dict[str, ModuleConnectivityGraph] = {}
        self.all_diagnostics: list[NetDiagnostic] = []
        self.warnings: list[str] = []

    def run(self) -> tuple[dict[str, ModuleConnectivityGraph], list[NetDiagnostic], list[str]]:
        # Bottom-up hierarchy visit order so child ports & abstractions are finalized before parents
        order: list[str] = []
        visited: set[str] = set()

        def dfs(mod_name: str) -> None:
            if mod_name in visited or mod_name not in self.ir.modules:
                return
            visited.add(mod_name)
            mod = self.ir.modules[mod_name]
            for inst in mod.instances.values():
                if not inst.is_leaf_cell and inst.cell_or_module in self.ir.modules:
                    dfs(inst.cell_or_module)
            order.append(mod_name)

        dfs(self.ir.top_module)
        for mname in self.ir.modules:
            if mname not in visited:
                dfs(mname)

        for mname in order:
            mod = self.ir.modules[mname]
            art = self.unrolled.get(mname)
            if mod.is_blackbox or art is None or art.is_blackbox:
                self._classify_and_build_blackbox(mod)
            else:
                self._elaborate_module_pass2(mod, art)

        self._enforce_design_level_policy()
        self.ir.attributes["elaboration_pass"] = 2
        self.ir.attributes["lint_diagnostic_count"] = len(self.all_diagnostics)
        return self.connectivity, self.all_diagnostics, self.warnings

    # ------------------------------------------------------------------
    # Signal & Bit-Blast Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _bit_key(net_name: str, bit: int | None, mod: ModuleDef) -> tuple[str, int | None]:
        net = mod.nets.get(net_name)
        if net is None or net.bit_range is None:
            return net_name, None
        if bit is None:
            return net_name, None
        return f"{net_name}[{bit}]", bit

    @staticmethod
    def _ensure_implicit_net(mod: ModuleDef, net_name: str, span: SourceSpan | None) -> Net:
        existing = mod.nets.get(net_name)
        if existing is not None:
            return existing
        imp = Net(name=net_name, bit_range=None, span=span, attributes={"implicit": True})
        mod.nets[net_name] = imp
        return imp

    def _expand_net(self, mod: ModuleDef, net_name: str, span: SourceSpan | None = None) -> tuple[BitRef, ...]:
        net = self._ensure_implicit_net(mod, net_name, span)
        if net.bit_range is None:
            return (BitRef(net_name=net_name, bit=None),)
        return tuple(BitRef(net_name=net_name, bit=b) for b in net.bit_range.indices)

    def _resolve_bits(
        self,
        expr: Any,
        mod: ModuleDef,
        env: Mapping[str, ConstVal],
        diags: list[NetDiagnostic],
        *,
        target_width: int | None = None,
    ) -> tuple[BitRef, ...]:
        if expr is None:
            return ()

        if isinstance(expr, LiteralExpr):
            bits = parse_verilog_literal_bits(expr.raw, target_width=target_width, span=expr.span)
            return tuple(BitRef(const_val=c) for c in bits)

        if isinstance(expr, IdentExpr):
            if expr.name in env:
                cv = env[expr.name]
                if not cv.has_xz and not cv.is_real:
                    iv = int(cv.value)
                    w = target_width or cv.width or max(1, iv.bit_length())
                    return tuple(BitRef(const_val="1" if ((iv >> b) & 1) else "0") for b in range(w - 1, -1, -1))
            return self._expand_net(mod, expr.name, expr.span)

        if isinstance(expr, IndexExpr) and isinstance(expr.target, IdentExpr):
            net = self._ensure_implicit_net(mod, expr.target.name, expr.span)
            try:
                idx = eval_const_expr(expr.index, env).as_int(expr.span)
            except ElaborationError:
                return self._expand_net(mod, expr.target.name, expr.span)
            if net.bit_range is None:
                if idx != 0:
                    diags.append(
                        NetDiagnostic(
                            kind="out_of_bounds",
                            module_name=mod.name,
                            signal=f"{net.name}[{idx}]",
                            message=f"Bit index {idx} out of range for scalar net '{net.name}'.",
                            severity=Severity.WARNING,
                            span=expr.span,
                        )
                    )
                    return (BitRef(const_val="x"),)
                return (BitRef(net_name=net.name, bit=None),)
            if not net.bit_range.contains(idx):
                diags.append(
                    NetDiagnostic(
                        kind="out_of_bounds",
                        module_name=mod.name,
                        signal=f"{net.name}[{idx}]",
                        message=f"Bit index {idx} out of bounds for '{net.name}[{net.bit_range.msb}:{net.bit_range.lsb}]'.",
                        severity=Severity.WARNING,
                        span=expr.span,
                    )
                )
                return (BitRef(const_val="x"),)
            return (BitRef(net_name=net.name, bit=idx),)

        if isinstance(expr, SliceExpr) and isinstance(expr.target, IdentExpr):
            net = self._ensure_implicit_net(mod, expr.target.name, expr.span)
            br = net.bit_range
            try:
                left = eval_const_expr(expr.left, env).as_int(expr.span)
                right = eval_const_expr(expr.right, env).as_int(expr.span)
            except ElaborationError:
                return self._expand_net(mod, expr.target.name, expr.span)

            ascending = br is not None and not br.is_descending
            if expr.mode == ":":
                step = 1 if left <= right else -1
                indices = list(range(left, right + step, step))
            elif expr.mode == "+:":
                w = max(0, right)
                if ascending:
                    indices = list(range(left, left + w))
                else:
                    indices = list(range(left + w - 1, left - 1, -1))
            elif expr.mode == "-:":
                w = max(0, right)
                if ascending:
                    indices = list(range(left - w + 1, left + 1))
                else:
                    indices = list(range(left, left - w, -1))
            else:
                indices = []

            out: list[BitRef] = []
            for idx in indices:
                if br is None:
                    if idx == 0:
                        out.append(BitRef(net_name=net.name, bit=None))
                    else:
                        diags.append(
                            NetDiagnostic(
                                kind="out_of_bounds",
                                module_name=mod.name,
                                signal=f"{net.name}[{idx}]",
                                message=f"Slice index {idx} out of range for scalar net '{net.name}'.",
                                severity=Severity.WARNING,
                                span=expr.span,
                            )
                        )
                        out.append(BitRef(const_val="x"))
                elif not br.contains(idx):
                    diags.append(
                        NetDiagnostic(
                            kind="out_of_bounds",
                            module_name=mod.name,
                            signal=f"{net.name}[{idx}]",
                            message=f"Slice index {idx} out of bounds for '{net.name}[{br.msb}:{br.lsb}]'.",
                            severity=Severity.WARNING,
                            span=expr.span,
                        )
                    )
                    out.append(BitRef(const_val="x"))
                else:
                    out.append(BitRef(net_name=net.name, bit=idx))
            return tuple(out)

        if isinstance(expr, ConcatExpr):
            parts_out: list[BitRef] = []
            for p in expr.parts:
                parts_out.extend(self._resolve_bits(p, mod, env, diags, target_width=None))
            return tuple(parts_out)

        if isinstance(expr, RepeatExpr):
            try:
                cnt = eval_const_expr(expr.count, env).as_int(getattr(expr, "span", None))
            except ElaborationError:
                return ()
            if cnt <= 0:
                return ()
            inner = self._resolve_bits(ConcatExpr(expr.parts, expr.span), mod, env, diags, target_width=None)
            return inner * cnt

        # Try pure constant folding on constant expressions (e.g. parameter math)
        try:
            cv = eval_const_expr(expr, env)
            if cv.has_xz:
                w = target_width or cv.width or 1
                return tuple(BitRef(const_val="x") for _ in range(w))
            if not cv.is_real:
                iv = int(cv.value)
                w = target_width or cv.width or max(1, iv.bit_length())
                return tuple(BitRef(const_val="1" if ((iv >> b) & 1) else "0") for b in range(w - 1, -1, -1))
        except ElaborationError:
            pass
        return ()

    @staticmethod
    def _align_bits(
        bits: tuple[BitRef, ...],
        expected_width: int,
        *,
        mod_name: str,
        context_label: str,
        span: SourceSpan | None,
        diags: list[NetDiagnostic],
    ) -> tuple[BitRef, ...]:
        if not bits or expected_width <= 0 or len(bits) == expected_width:
            return bits
        diags.append(
            NetDiagnostic(
                kind="width_mismatch",
                module_name=mod_name,
                signal=context_label,
                message=(
                    f"Port/connection '{context_label}' width {expected_width} "
                    f"does not match expression width {len(bits)}."
                ),
                severity=Severity.WARNING,
                span=span,
            )
        )
        if len(bits) > expected_width:
            return bits[-expected_width:]
        pad = (BitRef(const_val="0"),) * (expected_width - len(bits))
        return pad + bits

    # ------------------------------------------------------------------
    # Per-Module Pass-2 Execution
    # ------------------------------------------------------------------

    def _classify_and_build_blackbox(self, mod: ModuleDef) -> None:
        graph = ModuleConnectivityGraph(module_name=mod.name)
        for net in mod.nets.values():
            if net.bit_range is None:
                graph.bits[net.name] = BitDriverLoad(bit_key=net.name, net_name=net.name, bit=None)
            else:
                for b in net.bit_range.indices:
                    bk = f"{net.name}[{b}]"
                    graph.bits[bk] = BitDriverLoad(bit_key=bk, net_name=net.name, bit=b)
        mod.abstraction = DesignAbstraction.BLACKBOX
        self.connectivity[mod.name] = graph

    def _elaborate_module_pass2(self, mod: ModuleDef, art: UnrolledModuleArtifact) -> None:
        env: dict[str, ConstVal] = {**art.eval_params, **art.local_params}
        graph = ModuleConnectivityGraph(module_name=mod.name)
        diags = graph.diagnostics

        def ensure_bit(net_name: str, bit: int | None) -> BitDriverLoad:
            bk, norm_bit = self._bit_key(net_name, bit, mod)
            rec = graph.bits.get(bk)
            if rec is None:
                rec = BitDriverLoad(bit_key=bk, net_name=net_name, bit=norm_bit)
                graph.bits[bk] = rec
            return rec

        # Seed declared nets & supply nets
        for net in mod.nets.values():
            if net.bit_range is None:
                rec = ensure_bit(net.name, None)
                if net.is_supply0:
                    rec.const_driver = "0"
                    rec.drivers.append("SUPPLY0")
                elif net.is_supply1:
                    rec.const_driver = "1"
                    rec.drivers.append("SUPPLY1")
            else:
                for b in net.bit_range.indices:
                    rec = ensure_bit(net.name, b)
                    if net.is_supply0:
                        rec.const_driver = "0"
                        rec.drivers.append("SUPPLY0")
                    elif net.is_supply1:
                        rec.const_driver = "1"
                        rec.drivers.append("SUPPLY1")

        # 1) Port drivers / loads
        for port in mod.ports.values():
            indices: tuple[int | None, ...] = (
                port.bit_range.indices if port.bit_range is not None else (None,)
            )
            for b in indices:
                rec = ensure_bit(port.name, b)
                if port.direction == PinDirection.INPUT:
                    rec.drivers.append(f"PORT:{port.name}")
                elif port.direction == PinDirection.OUTPUT:
                    rec.loads.append(f"PORT:{port.name}")
                else:
                    rec.inout_endpoints.append(f"PORT:{port.name}")
                    rec.drivers.append(f"INOUT_PORT:{port.name}")
                    rec.loads.append(f"INOUT_PORT:{port.name}")

        # 2) Bit-blast module instantiation connections (including arrayed slice distribution!)
        # Group arrayed elements in instantiation order to find ordinal index per element
        array_groups: dict[int, list[str]] = {}
        for iname, minst in art.module_insts:
            if minst.range_expr is not None:
                array_groups.setdefault(id(minst), []).append(iname)

        inst_ast_by_name = {iname: minst for iname, minst in art.module_insts}
        gate_ast_by_name = {gname: gate for gname, gate in art.gates}

        for iname, inst in mod.instances.items():
            # Built-in gate primitive
            if iname in gate_ast_by_name:
                gate = gate_ast_by_name[iname]
                new_conns: dict[str, tuple[BitRef, ...]] = {}
                gtype_l = gate.gate_type.lower()
                if gtype_l in ("pulldown", "pullup"):
                    if gate.args:
                        y_bits = self._resolve_bits(gate.args[0], mod, env, diags, target_width=1)
                        new_conns["Y"] = y_bits
                        cval = "0" if gtype_l == "pulldown" else "1"
                        for br in y_bits:
                            if not br.is_constant and br.net_name is not None:
                                rec = ensure_bit(br.net_name, br.bit)
                                rec.drivers.append(f"INST:{iname}.Y")
                                rec.const_driver = cval
                else:
                    if gate.args:
                        y_bits = self._resolve_bits(gate.args[0], mod, env, diags, target_width=1)
                        new_conns["Y"] = y_bits
                        for br in y_bits:
                            if not br.is_constant and br.net_name is not None:
                                ensure_bit(br.net_name, br.bit).drivers.append(f"INST:{iname}.Y")
                        for idx, arg in enumerate(gate.args[1:], start=1):
                            abits = self._resolve_bits(arg, mod, env, diags, target_width=1)
                            new_conns[f"A{idx}"] = abits
                            for br in abits:
                                if not br.is_constant and br.net_name is not None:
                                    ensure_bit(br.net_name, br.bit).loads.append(f"INST:{iname}.A{idx}")
                inst.connections = new_conns
                continue

            # Module or Stdcell instance
            minst = inst_ast_by_name.get(iname)
            if minst is None:
                continue

            leaf_cell = (
                self.cell_registry.get_cell(inst.cell_or_module)
                if (inst.is_leaf_cell and self.cell_registry is not None)
                else None
            )
            sub_mod = None if inst.is_leaf_cell else self.ir.modules.get(inst.cell_or_module)

            if leaf_cell is not None:
                formal_names = list(leaf_cell.pins.keys())
                formal_widths = {
                    pn: (leaf_cell.pins[pn].bit_range.width if leaf_cell.pins[pn].bit_range else 1)
                    for pn in formal_names
                }
                formal_dirs = {pn: leaf_cell.pins[pn].direction for pn in formal_names}
            elif sub_mod is not None:
                formal_names = list(sub_mod.ports.keys())
                formal_widths = {pn: sub_mod.ports[pn].width for pn in formal_names}
                formal_dirs = {pn: sub_mod.ports[pn].direction for pn in formal_names}
            else:
                formal_names = []
                formal_widths = {}
                formal_dirs = {}

            arr_list = array_groups.get(id(minst))
            arr_len = len(arr_list) if arr_list else 1
            arr_pos = arr_list.index(iname) if arr_list else 0

            resolved_conns: dict[str, tuple[BitRef, ...]] = {}
            pos_i = 0
            for pc in minst.connections:
                if pc.is_wildcard:
                    for pn in formal_names:
                        if pn in mod.nets and pn not in resolved_conns:
                            fw = formal_widths.get(pn, 1)
                            bits = self._expand_net(mod, pn, pc.span)
                            resolved_conns[pn] = self._align_bits(
                                bits, fw, mod_name=mod.name, context_label=f"{iname}.{pn}", span=pc.span, diags=diags
                            )
                    continue

                if pc.port_name is None:
                    pname = formal_names[pos_i] if pos_i < len(formal_names) else f"p{pos_i}"
                    pos_i += 1
                else:
                    pname = pc.port_name

                fw = formal_widths.get(pname, 1)
                if pc.expr is None:
                    resolved_conns[pname] = ()
                    continue

                bits = self._resolve_bits(pc.expr, mod, env, diags, target_width=None if arr_len > 1 else fw)
                if arr_len > 1 and len(bits) == arr_len * fw:
                    bits = bits[arr_pos * fw : (arr_pos + 1) * fw]
                elif len(bits) == 0 and not _is_structural_signal_expr(pc.expr):
                    # Compound RHS expression connected to instance input pin: track signal loads
                    ref_exprs: list[Any] = []
                    _collect_expr_signal_refs(pc.expr, ref_exprs)
                    for rex in ref_exprs:
                        for br in self._resolve_bits(rex, mod, env, diags):
                            if not br.is_constant and br.net_name is not None:
                                ensure_bit(br.net_name, br.bit).loads.append(f"INST:{iname}.{pname}")
                bits = self._align_bits(
                    bits,
                    fw,
                    mod_name=mod.name,
                    context_label=f"{iname}.{pname}",
                    span=pc.span or minst.span,
                    diags=diags,
                )
                resolved_conns[pname] = bits

            # Record instance pin drivers/loads & check unconnected child inputs
            for pn, pdir in formal_dirs.items():
                if pn not in resolved_conns or not resolved_conns[pn]:
                    if pdir == PinDirection.INPUT and sub_mod is not None and not sub_mod.is_blackbox:
                        diags.append(
                            NetDiagnostic(
                                kind="undriven",
                                module_name=mod.name,
                                signal=f"{iname}.{pn}",
                                message=f"Input port '{pn}' of instance '{iname}' ('{inst.cell_or_module}') is unconnected.",
                                severity=Severity.WARNING,
                                span=minst.span,
                            )
                        )
                    continue

            for pn, bits in resolved_conns.items():
                pdir = formal_dirs.get(pn, PinDirection.INOUT)
                for br in bits:
                    if br.is_constant or br.net_name is None:
                        continue
                    rec = ensure_bit(br.net_name, br.bit)
                    ep = f"INST:{iname}.{pn}"
                    if pdir == PinDirection.OUTPUT:
                        rec.drivers.append(ep)
                    elif pdir == PinDirection.INPUT:
                        rec.loads.append(ep)
                    else:
                        rec.inout_endpoints.append(ep)
                        rec.drivers.append(f"INOUT_{ep}")
                        rec.loads.append(f"INOUT_{ep}")

            inst.connections = resolved_conns

        # 3) Continuous assigns: LHS drivers, RHS loads, and alias/constant tracking
        assign_bit_aliases: dict[str, tuple[str, int | None]] = {}
        for a_idx, ca in enumerate(art.assigns):
            lhs_bits = self._resolve_bits(ca.lhs, mod, env, diags)
            lhs_w = len(lhs_bits) if lhs_bits else None
            rhs_bits = (
                self._resolve_bits(ca.rhs, mod, env, diags, target_width=lhs_w)
                if _is_structural_signal_expr(ca.rhs)
                else ()
            )
            if rhs_bits and lhs_w:
                rhs_bits = self._align_bits(
                    rhs_bits,
                    lhs_w,
                    mod_name=mod.name,
                    context_label=f"assign_{a_idx}",
                    span=ca.span,
                    diags=diags,
                )
            for b_i, br in enumerate(lhs_bits):
                if br.is_constant or br.net_name is None:
                    continue
                rec = ensure_bit(br.net_name, br.bit)
                rec.drivers.append(f"ASSIGN:{a_idx}")
                if rhs_bits and b_i < len(rhs_bits):
                    r_br = rhs_bits[b_i]
                    if r_br.is_constant and r_br.const_val is not None:
                        rec.const_driver = r_br.const_val
                    elif r_br.net_name is not None:
                        rbk, r_nb = self._bit_key(r_br.net_name, r_br.bit, mod)
                        assign_bit_aliases[rec.bit_key] = (rbk, r_nb)

            ref_exprs = []
            _collect_expr_signal_refs(ca.rhs, ref_exprs)
            for rex in ref_exprs:
                for br in self._resolve_bits(rex, mod, env, diags):
                    if not br.is_constant and br.net_name is not None:
                        ensure_bit(br.net_name, br.bit).loads.append(f"ASSIGN_RHS:{a_idx}")

        # 4) Procedural always / initial blocks (1 driver tag per (block, bit_key))
        for p_idx, blk in enumerate(art.always_blocks):
            lhs_exprs: list[Any] = []
            rhs_exprs: list[Any] = []
            _collect_stmt_lvalue_and_load_exprs(blk.body, lhs_exprs, rhs_exprs)
            seen_lhs_bits: set[str] = set()
            for lex in lhs_exprs:
                for br in self._resolve_bits(lex, mod, env, diags):
                    if br.is_constant or br.net_name is None:
                        continue
                    rec = ensure_bit(br.net_name, br.bit)
                    if rec.bit_key not in seen_lhs_bits:
                        seen_lhs_bits.add(rec.bit_key)
                        rec.drivers.append(f"PROC:always_{p_idx}")
            seen_rhs_bits: set[str] = set()
            for rex_root in rhs_exprs:
                sig_refs: list[Any] = []
                _collect_expr_signal_refs(rex_root, sig_refs)
                for rex in sig_refs:
                    for br in self._resolve_bits(rex, mod, env, diags):
                        if br.is_constant or br.net_name is None:
                            continue
                        rec = ensure_bit(br.net_name, br.bit)
                        if rec.bit_key not in seen_rhs_bits:
                            seen_rhs_bits.add(rec.bit_key)
                            rec.loads.append(f"PROC_RHS:always_{p_idx}")
            for si in blk.sensitivity:
                sig_refs = []
                _collect_expr_signal_refs(si.expr, sig_refs)
                for rex in sig_refs:
                    for br in self._resolve_bits(rex, mod, env, diags):
                        if br.is_constant or br.net_name is None:
                            continue
                        rec = ensure_bit(br.net_name, br.bit)
                        if rec.bit_key not in seen_rhs_bits:
                            seen_rhs_bits.add(rec.bit_key)
                            rec.loads.append(f"PROC_SENS:always_{p_idx}")

        # 5) Transitive constant propagation over structural assign bit aliases
        const_map: dict[str, str] = {
            bk: rec.const_driver
            for bk, rec in graph.bits.items()
            if rec.const_driver is not None
        }
        changed = True
        while changed:
            changed = False
            for lhs_bk, (rhs_bk, _) in assign_bit_aliases.items():
                if lhs_bk not in const_map and rhs_bk in const_map:
                    lhs_rec = graph.bits.get(lhs_bk)
                    hard_drvs = [d for d in lhs_rec.drivers if not d.startswith("INOUT_")] if lhs_rec else []
                    if len(hard_drvs) == 1:
                        const_map[lhs_bk] = const_map[rhs_bk]
                        if lhs_rec is not None:
                            lhs_rec.const_driver = const_map[rhs_bk]
                        changed = True
        graph.constant_bits = dict(sorted(const_map.items()))

        # 6) Detect multi-driven & undriven net bits
        for bk, rec in graph.bits.items():
            net_obj = mod.nets.get(rec.net_name)
            is_tristate_net = bool(net_obj and net_obj.is_tri) or bool(rec.inout_endpoints)
            hard_drivers = [d for d in rec.drivers if not d.startswith("INOUT_")]
            all_drivers = rec.drivers
            if not is_tristate_net and len(hard_drivers) > 1:
                diags.append(
                    NetDiagnostic(
                        kind="multi_driver",
                        module_name=mod.name,
                        signal=bk,
                        message=f"Net bit '{bk}' in module '{mod.name}' has multiple drivers: {hard_drivers}.",
                        severity=Severity.WARNING,
                        span=mod.span,
                    )
                )
            elif len(all_drivers) == 0 and len(rec.loads) > 0:
                diags.append(
                    NetDiagnostic(
                        kind="undriven",
                        module_name=mod.name,
                        signal=bk,
                        message=f"Net bit '{bk}' in module '{mod.name}' is loaded by {rec.loads} but has no driver.",
                        severity=Severity.WARNING,
                        span=mod.span,
                    )
                )

        # 6b) Combinational loop cycle detection across purely combinational paths
        comb_adj: dict[str, set[str]] = {}

        def add_comb_edge(src_bk: str, dst_bk: str) -> None:
            comb_adj.setdefault(src_bk, set()).add(dst_bk)

        for ca in art.assigns:
            lhs_bits = self._resolve_bits(ca.lhs, mod, env, [])
            rhs_refs: list[Any] = []
            _collect_expr_signal_refs(ca.rhs, rhs_refs)
            rhs_bks: list[str] = []
            for rex in rhs_refs:
                for br in self._resolve_bits(rex, mod, env, []):
                    if not br.is_constant and br.net_name is not None:
                        rbk, _ = self._bit_key(br.net_name, br.bit, mod)
                        rhs_bks.append(rbk)
            for lbr in lhs_bits:
                if not lbr.is_constant and lbr.net_name is not None:
                    lbk, _ = self._bit_key(lbr.net_name, lbr.bit, mod)
                    for rbk in rhs_bks:
                        add_comb_edge(rbk, lbk)

        for blk in art.always_blocks:
            is_comb_blk = blk.kind in ("always_comb", "always_latch") or blk.is_star or (
                bool(blk.sensitivity) and all(si.edge is None for si in blk.sensitivity)
            )
            if not is_comb_blk:
                continue
            lhs_es: list[Any] = []
            rhs_es: list[Any] = []
            _collect_stmt_lvalue_and_load_exprs(blk.body, lhs_es, rhs_es)
            r_bks: list[str] = []
            for rr in rhs_es:
                srefs: list[Any] = []
                _collect_expr_signal_refs(rr, srefs)
                for sr in srefs:
                    for br in self._resolve_bits(sr, mod, env, []):
                        if not br.is_constant and br.net_name is not None:
                            rbk, _ = self._bit_key(br.net_name, br.bit, mod)
                            r_bks.append(rbk)
            for le in lhs_es:
                for lbr in self._resolve_bits(le, mod, env, []):
                    if not lbr.is_constant and lbr.net_name is not None:
                        lbk, _ = self._bit_key(lbr.net_name, lbr.bit, mod)
                        for rbk in r_bks:
                            add_comb_edge(rbk, lbk)

        for inst in mod.instances.values():
            if not inst.is_leaf_cell:
                continue
            cdef = self.cell_registry.get_cell(inst.cell_or_module) if self.cell_registry else None
            if cdef is not None and cdef.is_sequential:
                continue
            if inst.cell_or_module.upper().startswith(("POSEDGEDFF", "NEGEDGEDFF", "DFF", "SDFF", "DLAT")):
                continue
            out_pins = (
                [p.name for p in cdef.pins.values() if p.direction == PinDirection.OUTPUT]
                if cdef is not None
                else ["Y"]
            )
            in_bks: list[str] = []
            out_bks: list[str] = []
            for pn, refs in inst.connections.items():
                target_list = out_bks if pn in out_pins else in_bks
                for br in refs:
                    if not br.is_constant and br.net_name is not None:
                        bk, _ = self._bit_key(br.net_name, br.bit, mod)
                        target_list.append(bk)
            for ib in in_bks:
                for ob in out_bks:
                    add_comb_edge(ib, ob)

        cyc_color: dict[str, int] = {}
        reported_cyc_nodes: set[str] = set()

        for start_n in sorted(comb_adj):
            if cyc_color.get(start_n, 0) != 0:
                continue
            cyc_color[start_n] = 1
            path: list[str] = [start_n]
            stack: list[tuple[str, list[str], int]] = [
                (start_n, sorted(comb_adj.get(start_n, ())), 0)
            ]
            while stack:
                node, neighbors, idx = stack[-1]
                if idx >= len(neighbors):
                    stack.pop()
                    path.pop()
                    cyc_color[node] = 2
                    continue
                stack[-1] = (node, neighbors, idx + 1)
                nxt = neighbors[idx]
                st = cyc_color.get(nxt, 0)
                if st == 1 and nxt not in reported_cyc_nodes:
                    loop_start = path.index(nxt)
                    loop_chain = " -> ".join([*path[loop_start:], nxt])
                    reported_cyc_nodes.add(nxt)
                    diags.append(
                        NetDiagnostic(
                            kind="comb_loop",
                            module_name=mod.name,
                            signal=nxt,
                            message=f"Combinational feedback loop detected in '{mod.name}': {loop_chain}.",
                            severity=Severity.ERROR,
                            span=mod.span,
                        )
                    )
                elif st == 0:
                    cyc_color[nxt] = 1
                    path.append(nxt)
                    stack.append((nxt, sorted(comb_adj.get(nxt, ())), 0))

        # 7) Final Pass-2 RTL vs Gate classification (respecting manual overrides)
        has_proc = bool(art.always_blocks or art.initial_blocks)
        has_behav_assign = any(not _is_structural_signal_expr(a.rhs) for a in art.assigns)
        has_struct_assign = bool(art.assigns) and not has_behav_assign
        child_abs = {
            self.ir.modules[inst.cell_or_module].abstraction
            for inst in mod.instances.values()
            if not inst.is_leaf_cell and inst.cell_or_module in self.ir.modules
        }
        has_rtl_child = DesignAbstraction.RTL in child_abs or DesignAbstraction.MIXED in child_abs
        has_gate_child = DesignAbstraction.GATE in child_abs or any(
            inst.is_leaf_cell for inst in mod.instances.values()
        )
        has_local_rtl = has_proc or has_behav_assign

        if mod.name in self.level_overrides:
            classified = self.level_overrides[mod.name]
        elif "*" in self.level_overrides:
            classified = self.level_overrides["*"]
        elif has_local_rtl:
            classified = DesignAbstraction.MIXED if has_gate_child else DesignAbstraction.RTL
        elif has_rtl_child:
            classified = DesignAbstraction.MIXED if (has_gate_child or len(child_abs) > 1) else DesignAbstraction.RTL
        else:
            classified = DesignAbstraction.GATE

        mod.abstraction = classified
        if mod.rtl_summary is not None or has_struct_assign:
            mod.rtl_summary = {
                **(mod.rtl_summary or {}),
                "structural_assigns_only": (not has_proc and not has_behav_assign and bool(art.assigns)),
                "bit_count": len(graph.bits),
                "multi_driver_count": sum(1 for d in diags if d.kind == "multi_driver"),
                "undriven_count": sum(1 for d in diags if d.kind == "undriven"),
                "width_mismatch_count": sum(1 for d in diags if d.kind == "width_mismatch"),
            }
        mod.attributes["pass2_bit_count"] = len(graph.bits)
        mod.attributes["pass2_constant_bit_count"] = len(graph.constant_bits)
        if has_struct_assign:
            mod.attributes["has_limited_structural_assign"] = True

        self.connectivity[mod.name] = graph
        self.all_diagnostics.extend(diags)

    def _enforce_design_level_policy(self) -> None:
        if self.options.design_level_mode != "no_rtl":
            return
        for mod in self.ir.modules.values():
            if mod.is_blackbox:
                continue
            has_limited = bool(mod.attributes.get("has_limited_structural_assign", False))
            if mod.abstraction in (DesignAbstraction.RTL, DesignAbstraction.MIXED) or (
                self.options.no_limited_rtl and has_limited
            ):
                msg = (
                    f"Module '{mod.name}' classified as '{mod.abstraction.value}' "
                    f"encountered in '-no_rtl' context (use -no_limited_rtl / synthesis)."
                )
                diag = NetDiagnostic(
                    kind="rtl_disallowed",
                    module_name=mod.name,
                    signal=mod.name,
                    message=msg,
                    severity=Severity.ERROR if self.options.strict_no_rtl else Severity.WARNING,
                    span=mod.span,
                )
                self.all_diagnostics.append(diag)
                if mod.name in self.connectivity:
                    self.connectivity[mod.name].diagnostics.append(diag)
                self.warnings.append(f"// Warning: [ELAB-212] {msg}")
                if self.options.strict_no_rtl or self.options.no_limited_rtl:
                    raise ElaborationError(msg, code="ELAB-212", span=mod.span)


# =============================================================================
# Pass-1 Elaboration Engine
# =============================================================================


class DesignElaborationManager:
    """Manages Verilog design sources, logical libraries, black boxes & Pass-1 elaboration."""

    def __init__(
        self,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        options: ElaborationOptions | None = None,
    ) -> None:
        self.cell_registry = cell_registry
        self._options = options or ElaborationOptions()
        self._include_dirs: list[Path] = []
        self._macros: dict[str, str] = {}
        self._sources_config = DesignSourcesConfig()
        self._logical_libraries: list[str] = ["work"]
        self._libraries: dict[str, dict[str, _ModuleEntry]] = {"work": {}}
        self._source_units: list[SourceUnit] = []
        self._explicit_blackboxes: set[str] = set()
        self._design_level_overrides: dict[str, DesignAbstraction] = {}
        self._syntax_errors: list[str] = []
        self._last_result: ElaborationResult | None = None

    def set_design_level(
        self,
        level: str | DesignAbstraction,
        *,
        module: str | None = None,
    ) -> DesignAbstraction:
        """Override abstraction classification (``gate`` | ``rtl`` | ``mixed``) for a module or top."""
        norm = (
            level
            if isinstance(level, DesignAbstraction)
            else DesignAbstraction(str(level).strip().lower())
        )
        key = module.strip() if module else "*"
        self._design_level_overrides[key] = norm
        if self._last_result is not None:
            if key == "*":
                for mod in self._last_result.design_ir.modules.values():
                    if not mod.is_blackbox:
                        mod.abstraction = norm
            elif key in self._last_result.design_ir.modules:
                mod = self._last_result.design_ir.modules[key]
                if not mod.is_blackbox:
                    mod.abstraction = norm
        return norm

    # ------------------------------------------------------------------
    # Source & Search Configuration Commands
    # ------------------------------------------------------------------

    @property
    def logical_libraries(self) -> tuple[str, ...]:
        return tuple(self._logical_libraries)

    @property
    def explicit_blackboxes(self) -> tuple[str, ...]:
        return tuple(sorted(self._explicit_blackboxes))

    def set_design_include_directories(
        self,
        directories: str | Path | Sequence[str | Path],
        *,
        append: bool = False,
    ) -> tuple[str, ...]:
        items = [directories] if isinstance(directories, (str, Path)) else list(directories)
        paths = [Path(p) for p in items]
        if append:
            for p in paths:
                if p not in self._include_dirs:
                    self._include_dirs.append(p)
        else:
            self._include_dirs = list(dict.fromkeys(paths))
        self._sources_config.include_dirs = list(self._include_dirs)
        return tuple(str(p) for p in self._include_dirs)

    def set_design_macros(
        self,
        macros: Mapping[str, Any] | Sequence[str],
        *,
        append: bool = True,
    ) -> dict[str, str]:
        if not append:
            self._macros.clear()
        if isinstance(macros, Mapping):
            for k, v in macros.items():
                self._macros[str(k)] = "" if v is None else str(v)
        else:
            for entry in macros:
                text = str(entry)
                if "=" in text:
                    k, v = text.split("=", 1)
                    self._macros[k.strip()] = v.strip()
                else:
                    self._macros[text.strip()] = "1"
        self._sources_config.macros = dict(self._macros)
        return dict(self._macros)

    def set_logical_design_libraries(self, libraries: Sequence[str] | str) -> tuple[str, ...]:
        if isinstance(libraries, str):
            libs = [libraries]
        else:
            libs = [str(lib).strip() for lib in libraries if str(lib).strip()]
        if not libs:
            raise ElaborationError(
                "set_logical_design_libraries requires at least one library name.",
                code="ELAB-203",
            )
        deduped = list(dict.fromkeys(libs))
        self._logical_libraries = deduped
        for lib in deduped:
            self._libraries.setdefault(lib, {})
        return tuple(self._logical_libraries)

    def add_black_boxes(self, modules: str | Sequence[str]) -> tuple[str, ...]:
        names = [modules] if isinstance(modules, str) else list(modules)
        for name in names:
            clean = str(name).strip()
            if clean:
                self._explicit_blackboxes.add(clean)
        return self.explicit_blackboxes

    def delete_black_boxes(self, modules: str | Sequence[str] | None = None) -> tuple[str, ...]:
        if modules is None:
            self._explicit_blackboxes.clear()
        else:
            names = [modules] if isinstance(modules, str) else list(modules)
            for name in names:
                self._explicit_blackboxes.discard(str(name).strip())
        return self.explicit_blackboxes

    def set_design_sources(
        self,
        *,
        files: Sequence[str | Path] = (),
        library_files: Sequence[str | Path] = (),
        library_dirs: Sequence[str | Path] = (),
        library_extensions: Sequence[str] = (),
        filelist: str | Path | None = None,
        args: Sequence[str] = (),
        format_name: str | None = None,
        library: str = "work",
        interface_only: bool = False,
        ingest_files: bool = True,
    ) -> DesignSourcesConfig:
        """Configure ``-y``/``-v``/``+libext+``/``-f`` search paths and optionally read files."""
        cfg = self._sources_config
        if args:
            parsed = resolve_design_sources(args)
            cfg.files.extend(p for p in parsed.files if p not in cfg.files)
            cfg.library_files.extend(p for p in parsed.library_files if p not in cfg.library_files)
            cfg.library_dirs.extend(p for p in parsed.library_dirs if p not in cfg.library_dirs)
            if parsed.library_extensions != DEFAULT_LIB_EXTENSIONS:
                cfg.library_extensions = parsed.library_extensions
            for inc in parsed.include_dirs:
                if inc not in cfg.include_dirs:
                    cfg.include_dirs.append(inc)
                    if inc not in self._include_dirs:
                        self._include_dirs.append(inc)
            cfg.macros.update(parsed.macros)
            self._macros.update(parsed.macros)

        if filelist is not None:
            parsed = parse_filelist(filelist)
            cfg.files.extend(p for p in parsed.files if p not in cfg.files)
            cfg.library_files.extend(p for p in parsed.library_files if p not in cfg.library_files)
            cfg.library_dirs.extend(p for p in parsed.library_dirs if p not in cfg.library_dirs)
            if parsed.library_extensions != DEFAULT_LIB_EXTENSIONS:
                cfg.library_extensions = parsed.library_extensions
            for inc in parsed.include_dirs:
                if inc not in cfg.include_dirs:
                    cfg.include_dirs.append(inc)
                    if inc not in self._include_dirs:
                        self._include_dirs.append(inc)
            cfg.macros.update(parsed.macros)
            self._macros.update(parsed.macros)

        for f in files:
            p = Path(f)
            if p not in cfg.files:
                cfg.files.append(p)
        for vf in library_files:
            p = Path(vf)
            if p not in cfg.library_files:
                cfg.library_files.append(p)
        for yd in library_dirs:
            p = Path(yd)
            if p not in cfg.library_dirs:
                cfg.library_dirs.append(p)
        if library_extensions:
            cfg.library_extensions = tuple(library_extensions)
        if format_name:
            cfg.format_hint = format_name

        if ingest_files:
            to_read = list(dict.fromkeys([*cfg.files, *cfg.library_files]))
            if to_read:
                self.read_verilog(
                    to_read,
                    library=library,
                    format_name=format_name or cfg.format_hint or "sv",
                    interface_only=interface_only,
                )
        return cfg

    def read_verilog(
        self,
        sources: str | Path | Sequence[str | Path] = (),
        *,
        library: str = "work",
        format_name: str = "sv",
        interface_only: bool = False,
        text: str | None = None,
        source_name: str | None = None,
        capture_errors: bool = False,
    ) -> list[str]:
        """Preprocess and parse Verilog/SV files or text into a logical library."""
        lib_name = library.strip() or "work"
        if lib_name not in self._libraries:
            self._libraries[lib_name] = {}
        if lib_name not in self._logical_libraries:
            self._logical_libraries.append(lib_name)

        if text is not None:
            src_label = source_name or "<inline_verilog>"
            try:
                pre = preprocess_verilog_text(
                    text,
                    filename=src_label,
                    include_dirs=self._include_dirs,
                    macros=self._macros,
                )
                ast = parse_verilog_sources(pre)
            except VerilogSyntaxError as exc:
                self._syntax_errors.append(str(exc))
                if capture_errors:
                    return []
                raise
            return self._register_ast(
                ast,
                library=lib_name,
                source_name=src_label,
                format_name=format_name,
                interface_only=interface_only,
                included_files=pre.included_files,
            )

        path_items = [sources] if isinstance(sources, (str, Path)) else list(sources)
        if not path_items:
            raise ElaborationError(
                "read_verilog requires at least one source file or inline text.",
                code="ELAB-204",
            )
        paths = [Path(p) for p in path_items]
        for p in paths:
            if not p.is_file():
                raise ElaborationError(
                    f"Verilog source file not found: {p}",
                    code="ELAB-404",
                )
        try:
            pre = VerilogPreprocessor(
                include_dirs=self._include_dirs,
                macros=self._macros,
            ).preprocess_files(paths)
            ast = parse_verilog_sources(pre)
        except VerilogSyntaxError as exc:
            self._syntax_errors.append(str(exc))
            if capture_errors:
                return []
            raise
        src_label = ", ".join(str(p) for p in paths)
        return self._register_ast(
            ast,
            library=lib_name,
            source_name=src_label,
            format_name=format_name,
            interface_only=interface_only,
            included_files=pre.included_files,
        )

    def add_parsed_ast(
        self,
        ast: VerilogAst,
        *,
        library: str = "work",
        source_name: str = "<ast>",
        format_name: str = "sv",
        interface_only: bool = False,
    ) -> list[str]:
        """Register a pre-parsed :class:`VerilogAst` directly into ``library``."""
        lib_name = library.strip() or "work"
        self._libraries.setdefault(lib_name, {})
        if lib_name not in self._logical_libraries:
            self._logical_libraries.append(lib_name)
        return self._register_ast(
            ast,
            library=lib_name,
            source_name=source_name,
            format_name=format_name,
            interface_only=interface_only,
            included_files=(),
        )

    def _register_ast(
        self,
        ast: VerilogAst,
        *,
        library: str,
        source_name: str,
        format_name: str,
        interface_only: bool,
        included_files: tuple[str, ...],
    ) -> list[str]:
        lib_map = self._libraries.setdefault(library, {})
        added: list[str] = []
        policy = self._options.duplicate_module_policy
        for mod in ast.modules:
            if mod.name in lib_map:
                if policy == "error":
                    raise ElaborationError(
                        f"Duplicate module '{mod.name}' in logical library '{library}'.",
                        code="ELAB-202",
                        span=mod.span,
                    )
                if policy == "ignore":
                    continue
            lib_map[mod.name] = _ModuleEntry(
                ast=mod,
                library=library,
                source_name=source_name,
                interface_only=interface_only,
                timescale=ast.timescale,
            )
            added.append(mod.name)

        self._source_units.append(
            SourceUnit(
                source_name=source_name,
                library=library,
                format_name=format_name,
                interface_only=interface_only,
                timescale=ast.timescale,
                included_files=included_files,
                module_names=tuple(added),
            )
        )
        return added

    # ------------------------------------------------------------------
    # Pass-1 Elaboration (`set_current_design`)
    # ------------------------------------------------------------------

    def set_current_design(
        self,
        top_module: str,
        *,
        parameters: Mapping[str, Any] | None = None,
        options: ElaborationOptions | None = None,
    ) -> DesignIR:
        """Elaborate ``top_module`` hierarchically (Pass-1) and return :class:`DesignIR`."""
        opts = options or self._options
        spec_cache: dict[tuple[str, str, tuple[tuple[str, Any], ...], tuple[tuple[str, Any], ...]], str] = {}
        name_counts: dict[str, int] = {}
        reserved_names: set[str] = set()
        modules_ir: dict[str, ModuleDef] = {}
        unrolled_map: dict[str, UnrolledModuleArtifact] = {}
        module_sources: dict[str, str] = {}
        module_libraries: dict[str, str] = {}
        specializations: dict[str, str] = {}
        blackbox_records: dict[str, dict[str, Any]] = {}
        diagnostics: list[str] = []
        timescale: str | None = None

        def resolve_module_entry(name: str, preferred_lib: str | None = None) -> _ModuleEntry | None:
            search_order: list[str] = list(self._logical_libraries)
            if preferred_lib and preferred_lib in self._libraries and preferred_lib not in search_order:
                search_order.append(preferred_lib)
            for lib in search_order:
                entry = self._libraries.get(lib, {}).get(name)
                if entry is not None:
                    return entry

            # Lazy search across -y library directories + +libext+
            discovered = self._sources_config.discover_library_module(name)
            if discovered is not None:
                target_lib = preferred_lib or self._logical_libraries[0]
                self.read_verilog(discovered, library=target_lib)
                return self._libraries.get(target_lib, {}).get(name)
            return None

        def get_leaf_cell(name: str) -> CellDef | None:
            if self.cell_registry is None:
                return None
            return self.cell_registry.get_cell(name)

        def record_blackbox(
            mod_name: str,
            reason: str,
            library: str | None,
            source_name: str | None,
            port_names: tuple[str, ...],
            hier_path: str,
        ) -> None:
            rec = blackbox_records.get(mod_name)
            if rec is None:
                blackbox_records[mod_name] = {
                    "reason": reason,
                    "library": library,
                    "source_name": source_name,
                    "port_names": port_names,
                    "paths": [hier_path] if hier_path else ["<top>"],
                }
            else:
                path_tag = hier_path or "<top>"
                if path_tag not in rec["paths"]:
                    rec["paths"].append(path_tag)

        def allocate_elaborated_name(base_name: str, is_default_variant: bool) -> str:
            if is_default_variant and base_name not in reserved_names:
                reserved_names.add(base_name)
                name_counts[base_name] = max(name_counts.get(base_name, 0), 1)
                return base_name
            if base_name not in reserved_names and name_counts.get(base_name, 0) == 0:
                reserved_names.add(base_name)
                name_counts[base_name] = 1
                return base_name
            idx = name_counts.get(base_name, 1)
            while True:
                cand = f"{base_name}__P{idx}"
                idx += 1
                if cand not in reserved_names:
                    reserved_names.add(cand)
                    name_counts[base_name] = idx
                    return cand

        def compute_param_binding(
            mod_ast: ModuleAst,
            overrides: Sequence[PortConnection] | Mapping[str, Any] | None,
            parent_env: Mapping[str, ConstVal],
            direct_defparams: Mapping[str, Any],
        ) -> tuple[dict[str, ConstVal], dict[str, ConstVal], dict[str, ConstVal], bool]:
            """Resolve parameter & localparam values for one module specialization."""
            non_local_order: list[ParamDecl] = [p for p in mod_ast.params if not p.is_local]
            non_local_names = {p.name for p in non_local_order}
            local_names = {p.name for p in mod_ast.params if p.is_local}
            param_ast_map = {p.name: p for p in mod_ast.params}

            override_vals: dict[str, ConstVal] = {}
            if isinstance(overrides, Mapping):
                for k, v in overrides.items():
                    if k in local_names:
                        raise ElaborationError(
                            f"Cannot override localparam '{k}' on module '{mod_ast.name}'.",
                            code="ELAB-102",
                            span=mod_ast.span,
                        )
                    if k not in non_local_names:
                        raise ElaborationError(
                            f"Unknown parameter override '.{k}' on module '{mod_ast.name}'.",
                            code="ELAB-104",
                            span=mod_ast.span,
                        )
                    override_vals[k] = _coerce_const(v, mod_ast.span)
            elif overrides:
                pos_idx = 0
                for ov in overrides:
                    if ov.port_name is None:
                        if pos_idx >= len(non_local_order):
                            raise ElaborationError(
                                f"Too many positional parameter overrides on module '{mod_ast.name}'.",
                                code="ELAB-103",
                                span=ov.span or mod_ast.span,
                            )
                        pname = non_local_order[pos_idx].name
                        pos_idx += 1
                        override_vals[pname] = eval_const_expr(ov.expr, parent_env)
                    else:
                        if ov.port_name in local_names:
                            raise ElaborationError(
                                f"Cannot override localparam '{ov.port_name}' on module '{mod_ast.name}'.",
                                code="ELAB-102",
                                span=ov.span or mod_ast.span,
                            )
                        if ov.port_name not in non_local_names:
                            raise ElaborationError(
                                f"Unknown parameter override '.{ov.port_name}' on module '{mod_ast.name}'.",
                                code="ELAB-104",
                                span=ov.span or mod_ast.span,
                            )
                        override_vals[ov.port_name] = eval_const_expr(ov.expr, parent_env)

            # defparam targeting this module takes highest precedence on non-local params
            for pname, dval in direct_defparams.items():
                if pname in local_names:
                    raise ElaborationError(
                        f"Cannot apply defparam to localparam '{pname}' in module '{mod_ast.name}'.",
                        code="ELAB-102",
                        span=mod_ast.span,
                    )
                if pname not in non_local_names:
                    raise ElaborationError(
                        f"defparam target unknown parameter '{pname}' on module '{mod_ast.name}'.",
                        code="ELAB-104",
                        span=mod_ast.span,
                    )
                override_vals[pname] = _coerce_const(dval, mod_ast.span)

            is_default = len(override_vals) == 0 and len(direct_defparams) == 0

            # Evaluate parameters in order, then localparams
            env: dict[str, ConstVal] = dict(override_vals)
            eval_params: dict[str, ConstVal] = {}
            local_params: dict[str, ConstVal] = {}
            for decl in mod_ast.params:
                if not decl.is_local:
                    if decl.name in override_vals:
                        val = override_vals[decl.name]
                    elif decl.value is not None:
                        val = eval_const_expr(decl.value, env, param_asts=param_ast_map)
                    else:
                        raise ElaborationError(
                            f"Parameter '{decl.name}' on module '{mod_ast.name}' has no default or override.",
                            code="ELAB-105",
                            span=decl.span,
                        )
                    env[decl.name] = val
                    eval_params[decl.name] = val
            for decl in mod_ast.params:
                if decl.is_local:
                    if decl.value is None:
                        raise ElaborationError(
                            f"localparam '{decl.name}' missing value expression.",
                            code="ELAB-105",
                            span=decl.span,
                        )
                    val = eval_const_expr(decl.value, env, param_asts=param_ast_map)
                    env[decl.name] = val
                    local_params[decl.name] = val

            return env, eval_params, local_params, is_default

        def _eval_bit_range(
            raw_range: tuple[Any, Any] | None,
            env: Mapping[str, ConstVal],
        ) -> BitRange | None:
            if raw_range is None:
                return None
            msb = eval_const_expr(raw_range[0], env).as_int()
            lsb = eval_const_expr(raw_range[1], env).as_int()
            return BitRange(msb=msb, lsb=lsb)

        def _expr_to_basic_bitrefs(expr: Any, env: Mapping[str, ConstVal]) -> tuple[BitRef, ...]:
            """Lightweight Pass-1 BitRef extraction (full bit-blasting runs in Phase 17)."""
            if expr is None:
                return ()
            if isinstance(expr, IdentExpr):
                return (BitRef(net_name=expr.name),)
            if isinstance(expr, IndexExpr) and isinstance(expr.target, IdentExpr):
                try:
                    bit = eval_const_expr(expr.index, env).as_int(expr.span)
                    return (BitRef(net_name=expr.target.name, bit=bit),)
                except ElaborationError:
                    return (BitRef(net_name=expr.target.name),)
            if isinstance(expr, LiteralExpr):
                cv = parse_verilog_literal(expr.raw, expr.span)
                if cv.has_xz:
                    low = expr.raw.lower()
                    c = "z" if "z" in low else "x"
                    return tuple(BitRef(const_val=c) for _ in range(cv.width or 1))
                w = cv.width or 1
                iv = cv.as_int(expr.span)
                return tuple(BitRef(const_val="1" if ((iv >> b) & 1) else "0") for b in range(w - 1, -1, -1))
            if isinstance(expr, ConcatExpr):
                out: list[BitRef] = []
                for p in expr.parts:
                    out.extend(_expr_to_basic_bitrefs(p, env))
                return tuple(out)
            if isinstance(expr, RepeatExpr):
                try:
                    cnt = eval_const_expr(expr.count, env).as_int(expr.span)
                    inner = _expr_to_basic_bitrefs(ConcatExpr(expr.parts, expr.span), env)
                    return tuple(inner) * max(0, cnt)
                except ElaborationError:
                    return ()
            return ()

        def elaborate_module(
            mod_name: str,
            *,
            preferred_lib: str | None,
            param_overrides: Sequence[PortConnection] | Mapping[str, Any] | None,
            parent_env: Mapping[str, ConstVal],
            scoped_defparams: Mapping[str, Any],
            active_stack: tuple[str, ...],
            hier_path: str,
            parent_inst_conns: tuple[PortConnection, ...] = (),
        ) -> str:
            if len(active_stack) > opts.max_hierarchy_depth:
                raise ElaborationError(
                    f"Maximum hierarchy depth ({opts.max_hierarchy_depth}) exceeded at '{hier_path}'.",
                    code="ELAB-302",
                )

            entry = resolve_module_entry(mod_name, preferred_lib=preferred_lib)

            # Determine direct defparam overrides targeting this module itself vs child scopes
            direct_dp: dict[str, Any] = {}
            nested_dp: dict[str, Any] = {}
            for dp_key, dp_val in scoped_defparams.items():
                if "." in dp_key:
                    nested_dp[dp_key] = dp_val
                else:
                    direct_dp[dp_key] = dp_val

            is_explicit_bb = mod_name in self._explicit_blackboxes
            if entry is None:
                if not is_explicit_bb and not opts.allow_unresolved_blackboxes:
                    raise ElaborationError(
                        f"Unresolved module '{mod_name}' instantiated at '{hier_path or '<top>'}'.",
                        code="ELAB-201",
                    )
                # Synthesize black-box stub
                bb_ports: dict[str, Port] = {}
                bb_nets: dict[str, Net] = {}
                for idx, pc in enumerate(parent_inst_conns):
                    if pc.is_wildcard:
                        continue
                    pname = pc.port_name or f"p{idx}"
                    if pname not in bb_ports:
                        bb_ports[pname] = Port(name=pname, direction=PinDirection.INOUT, span=pc.span)
                        bb_nets[pname] = Net(name=pname, span=pc.span)

                spec_key = ("<blackbox>", mod_name, (), ())
                if spec_key in spec_cache:
                    cached = spec_cache[spec_key]
                    reason = "explicit" if is_explicit_bb else "unresolved"
                    record_blackbox(
                        cached,
                        reason,
                        None,
                        None,
                        tuple(bb_ports.keys()),
                        hier_path,
                    )
                    return cached

                elab_name = allocate_elaborated_name(mod_name, True)
                spec_cache[spec_key] = elab_name
                modules_ir[elab_name] = ModuleDef(
                    name=elab_name,
                    abstraction=DesignAbstraction.BLACKBOX,
                    ports=bb_ports,
                    nets=bb_nets,
                    is_blackbox=True,
                )
                unrolled_map[elab_name] = UnrolledModuleArtifact(
                    module_name=elab_name,
                    source_module=mod_name,
                    library="<blackbox>",
                    eval_params={},
                    local_params={},
                    is_blackbox=True,
                )
                module_sources[elab_name] = "<unresolved>" if not is_explicit_bb else "<blackbox>"
                module_libraries[elab_name] = "<blackbox>"
                specializations[elab_name] = "{}"
                reason = "explicit" if is_explicit_bb else "unresolved"
                record_blackbox(
                    elab_name,
                    reason,
                    None,
                    None,
                    tuple(bb_ports.keys()),
                    hier_path,
                )
                return elab_name

            nonlocal timescale
            if timescale is None and entry.timescale:
                timescale = entry.timescale

            mod_ast = entry.ast
            if mod_name in active_stack:
                raise ElaborationError(
                    f"Recursive module instantiation cycle detected: {' -> '.join((*active_stack, mod_name))}.",
                    code="ELAB-301",
                    span=mod_ast.span,
                )

            const_env, eval_params, local_params, is_default = compute_param_binding(
                mod_ast,
                param_overrides,
                parent_env,
                direct_dp,
            )

            param_sig = tuple(sorted((k, v.value, v.width) for k, v in eval_params.items()))
            nested_sig = tuple(sorted((k, _coerce_const(v).value) for k, v in nested_dp.items()))
            spec_key = (entry.library, mod_ast.name, param_sig, nested_sig)
            is_bb = entry.interface_only or is_explicit_bb

            if spec_key in spec_cache:
                cached = spec_cache[spec_key]
                if is_bb:
                    reason = "explicit" if is_explicit_bb else "interface_only"
                    record_blackbox(
                        cached,
                        reason,
                        entry.library,
                        entry.source_name,
                        tuple(modules_ir[cached].ports.keys()),
                        hier_path,
                    )
                return cached

            elab_name = allocate_elaborated_name(mod_ast.name, is_default and not nested_dp)
            spec_cache[spec_key] = elab_name
            module_sources[elab_name] = entry.source_name
            module_libraries[elab_name] = entry.library
            specializations[elab_name] = (
                "{"
                + ", ".join(f"{k}={v.value}" for k, v in sorted(eval_params.items()))
                + "}"
            )

            # Evaluate ports (merging range from NetDecl when non-ANSI omits port range)
            port_range_fallbacks: dict[str, tuple[Any, Any]] = {}
            for item in mod_ast.items:
                if isinstance(item, NetDecl) and item.bit_range is not None:
                    for nname in item.names:
                        port_range_fallbacks.setdefault(nname, item.bit_range)

            ports_ir: dict[str, Port] = {}
            nets_ir: dict[str, Net] = {}
            param_defs_ir: dict[str, ParameterDef] = {}

            for k, cv in eval_params.items():
                param_defs_ir[k] = ParameterDef(name=k, value=cv.value, is_local=False)
            for k, cv in local_params.items():
                param_defs_ir[k] = ParameterDef(name=k, value=cv.value, is_local=True)

            for pdecl in mod_ast.ports:
                raw_rng = pdecl.bit_range or port_range_fallbacks.get(pdecl.name)
                br = _eval_bit_range(raw_rng, const_env)
                pdir = PinDirection(pdecl.direction)
                ports_ir[pdecl.name] = Port(
                    name=pdecl.name,
                    direction=pdir,
                    bit_range=br,
                    is_signed=pdecl.is_signed,
                    span=pdecl.span,
                )
                nets_ir[pdecl.name] = Net(
                    name=pdecl.name,
                    bit_range=br,
                    span=pdecl.span,
                )

            if is_bb:
                reason = "explicit" if is_explicit_bb else "interface_only"
                modules_ir[elab_name] = ModuleDef(
                    name=elab_name,
                    abstraction=DesignAbstraction.BLACKBOX,
                    ports=ports_ir,
                    parameters=param_defs_ir,
                    nets=nets_ir,
                    is_blackbox=True,
                    span=mod_ast.span,
                )
                unrolled_map[elab_name] = UnrolledModuleArtifact(
                    module_name=elab_name,
                    source_module=mod_ast.name,
                    library=entry.library,
                    eval_params=eval_params,
                    local_params=local_params,
                    is_blackbox=True,
                )
                record_blackbox(
                    elab_name,
                    reason,
                    entry.library,
                    entry.source_name,
                    tuple(ports_ir.keys()),
                    hier_path,
                )
                return elab_name

            # ----------------------------------------------------------
            # Generate Block Unrolling inside module body
            # ----------------------------------------------------------
            unrolled_assigns: list[ContinuousAssign] = []
            unrolled_always: list[AlwaysBlock] = []
            unrolled_initial: list[InitialBlock] = []
            unrolled_gates: list[tuple[str, GateInstantiation]] = []
            unrolled_mod_insts: list[tuple[str, ModuleInstantiation]] = []
            resolved_defparams: list[tuple[str, ConstVal, SourceSpan]] = []
            auto_gen_idx = 0
            gate_auto_idx = 0

            def scoped_name(prefix: str, local: str) -> str:
                return f"{prefix}.{local}" if prefix else local

            def next_auto_label(prefix: str) -> str:
                nonlocal auto_gen_idx
                auto_gen_idx += 1
                return f"genblk{auto_gen_idx}"

            def unroll_items(
                items: Sequence[Any],
                scope_prefix: str,
                scope_env: dict[str, ConstVal],
                local_net_rename: dict[str, str],
            ) -> None:
                nonlocal gate_auto_idx
                # Track scope-local ParamDecl & NetDecl before expressions
                cur_env = dict(scope_env)
                cur_rename = dict(local_net_rename)

                for item in items:
                    if isinstance(item, ParamDecl):
                        if (item.is_local or scope_prefix) and item.value is not None:
                            val = eval_const_expr(item.value, cur_env)
                            cur_env[item.name] = val
                        continue

                    if isinstance(item, PortDecl):
                        # Already handled in header/port aggregation
                        continue

                    if isinstance(item, NetDecl):
                        br = _eval_bit_range(item.bit_range, cur_env)
                        for nname in item.names:
                            if nname in ports_ir:
                                if br is not None and nets_ir[nname].bit_range is None:
                                    nets_ir[nname] = replace(nets_ir[nname], bit_range=br)
                                    ports_ir[nname] = replace(ports_ir[nname], bit_range=br)
                                continue
                            full_n = scoped_name(scope_prefix, nname)
                            if scope_prefix:
                                cur_rename[nname] = full_n
                            nets_ir[full_n] = Net(
                                name=full_n,
                                bit_range=br,
                                is_supply0=(item.kind == "supply0"),
                                is_supply1=(item.kind == "supply1"),
                                is_tri=(item.kind == "tri"),
                                span=item.span,
                            )
                        continue

                    if isinstance(item, DefparamItem):
                        dp_val = eval_const_expr(item.value, cur_env)
                        full_target = scoped_name(scope_prefix, item.target)
                        resolved_defparams.append((full_target, dp_val, item.span))
                        continue

                    if isinstance(item, ContinuousAssign):
                        bound = _substitute_ast_node(item, cur_env, cur_rename)
                        unrolled_assigns.append(bound)
                        continue

                    if isinstance(item, AlwaysBlock):
                        bound = _substitute_ast_node(item, cur_env, cur_rename)
                        unrolled_always.append(bound)
                        continue

                    if isinstance(item, InitialBlock):
                        bound = _substitute_ast_node(item, cur_env, cur_rename)
                        unrolled_initial.append(bound)
                        continue

                    if isinstance(item, GateInstantiation):
                        bound_gate = _substitute_ast_node(item, cur_env, cur_rename)
                        if bound_gate.inst_name:
                            gname = scoped_name(scope_prefix, bound_gate.inst_name)
                        else:
                            gname = scoped_name(scope_prefix, f"$gate_{gate_auto_idx}")
                            gate_auto_idx += 1
                        unrolled_gates.append((gname, bound_gate))
                        continue

                    if isinstance(item, ModuleInstantiation):
                        bound_inst = _substitute_ast_node(item, cur_env, cur_rename)
                        if bound_inst.range_expr is not None:
                            msb = eval_const_expr(bound_inst.range_expr[0], cur_env).as_int(bound_inst.span)
                            lsb = eval_const_expr(bound_inst.range_expr[1], cur_env).as_int(bound_inst.span)
                            step = -1 if msb >= lsb else 1
                            for idx in range(msb, lsb + step, step):
                                iname = scoped_name(scope_prefix, f"{bound_inst.inst_name}[{idx}]")
                                unrolled_mod_insts.append((iname, bound_inst))
                        else:
                            iname = scoped_name(scope_prefix, bound_inst.inst_name)
                            unrolled_mod_insts.append((iname, bound_inst))
                        continue

                    if isinstance(item, GenerateIf):
                        cond_v = eval_const_expr(item.cond, cur_env)
                        take_then = cond_v.as_bool()
                        branch = item.then_items if take_then else item.else_items
                        branch_lbl = item.label if take_then else item.else_label
                        if branch:
                            sub_prefix = scoped_name(scope_prefix, branch_lbl) if branch_lbl else scope_prefix
                            unroll_items(branch, sub_prefix, cur_env, cur_rename)
                        continue

                    if isinstance(item, GenerateCase):
                        sel_v = eval_const_expr(item.expr, cur_env)
                        chosen: tuple[Any, ...] = ()
                        chosen_lbl: str | None = item.label
                        matched = False
                        for citem in item.items:
                            if citem.is_default:
                                if not matched:
                                    chosen = citem.items
                                    chosen_lbl = citem.label or item.label
                            else:
                                for pat in citem.patterns:
                                    pv = eval_const_expr(pat, cur_env)
                                    if pv.value == sel_v.value:
                                        chosen = citem.items
                                        chosen_lbl = citem.label or item.label
                                        matched = True
                                        break
                            if matched:
                                break
                        if chosen:
                            sub_prefix = scoped_name(scope_prefix, chosen_lbl) if chosen_lbl else scope_prefix
                            unroll_items(chosen, sub_prefix, cur_env, cur_rename)
                        continue

                    if isinstance(item, GenerateFor):
                        if not isinstance(item.init.lhs, IdentExpr):
                            raise ElaborationError(
                                "generate-for initializer must assign a genvar identifier.",
                                code="ELAB-111",
                                span=item.span,
                            )
                        gvar = item.init.lhs.name
                        loop_env = dict(cur_env)
                        loop_env[gvar] = eval_const_expr(item.init.rhs, loop_env)
                        blk_lbl = item.label or next_auto_label(scope_prefix)
                        iters = 0
                        while eval_const_expr(item.cond, loop_env).as_bool():
                            iters += 1
                            if iters > opts.max_generate_iterations:
                                raise ElaborationError(
                                    f"generate-for loop exceeded {opts.max_generate_iterations} iterations.",
                                    code="ELAB-112",
                                    span=item.span,
                                )
                            gval = loop_env[gvar].as_int(item.span)
                            iter_prefix = scoped_name(scope_prefix, f"{blk_lbl}[{gval}]")
                            unroll_items(item.items, iter_prefix, loop_env, cur_rename)
                            if item.step is not None and isinstance(item.step.lhs, IdentExpr):
                                loop_env[item.step.lhs.name] = eval_const_expr(item.step.rhs, loop_env)
                        continue

            unroll_items(mod_ast.items, "", const_env, {})

            # Route defparams down to unrolled child instances
            child_defparams: dict[str, dict[str, Any]] = {iname: {} for iname, _ in unrolled_mod_insts}
            for target_path, dp_val, dp_span in resolved_defparams:
                matched_inst = None
                for iname in sorted(child_defparams.keys(), key=len, reverse=True):
                    prefix = f"{iname}."
                    if target_path.startswith(prefix):
                        matched_inst = iname
                        rem = target_path[len(prefix) :]
                        child_defparams[iname][rem] = dp_val
                        break
                if matched_inst is None:
                    raise ElaborationError(
                        f"defparam '{target_path}' does not match any child instance in module '{mod_ast.name}'.",
                        code="ELAB-113",
                        span=dp_span,
                    )

            for dp_key, dp_val in nested_dp.items():
                matched_inst = None
                for iname in sorted(child_defparams.keys(), key=len, reverse=True):
                    prefix = f"{iname}."
                    if dp_key.startswith(prefix):
                        matched_inst = iname
                        child_defparams[iname][dp_key[len(prefix) :]] = dp_val
                        break
                if matched_inst is None:
                    diagnostics.append(
                        f"Hierarchical defparam '{dp_key}' unmatched in '{hier_path or mod_ast.name}'."
                    )

            # Populate Instance records for gates and child modules
            instances_ir: dict[str, Instance] = {}

            for gname, gate in unrolled_gates:
                if gname in instances_ir:
                    raise ElaborationError(
                        f"Duplicate instance name '{gname}' in module '{mod_ast.name}'.",
                        code="ELAB-205",
                        span=gate.span,
                    )
                g_conns: dict[str, tuple[BitRef, ...]] = {}
                if gate.args:
                    g_conns["Y"] = _expr_to_basic_bitrefs(gate.args[0], const_env)
                    for idx, arg in enumerate(gate.args[1:], start=1):
                        g_conns[f"A{idx}"] = _expr_to_basic_bitrefs(arg, const_env)
                instances_ir[gname] = Instance(
                    name=gname,
                    cell_or_module=gate.gate_type.upper(),
                    is_leaf_cell=True,
                    connections=g_conns,
                    span=gate.span,
                )

            for iname, minst in unrolled_mod_insts:
                if iname in instances_ir:
                    raise ElaborationError(
                        f"Duplicate instance name '{iname}' in module '{mod_ast.name}'.",
                        code="ELAB-205",
                        span=minst.span,
                    )
                child_path = f"{hier_path}/{iname}" if hier_path else iname
                child_dp = child_defparams.get(iname, {})

                # Check standard-cell leaf lookup when not explicitly defined as hierarchical AST module
                sub_entry = resolve_module_entry(minst.module_name)
                leaf_cell = None if (sub_entry is not None or minst.module_name in self._explicit_blackboxes) else get_leaf_cell(minst.module_name)

                if leaf_cell is not None:
                    eval_child_params = {
                        (ov.port_name or f"p{idx}"): eval_const_expr(ov.expr, const_env).value
                        for idx, ov in enumerate(minst.param_overrides)
                        if ov.expr is not None
                    }
                    pin_names = list(leaf_cell.pins.keys())
                    conns_ir: dict[str, tuple[BitRef, ...]] = {}
                    pos_i = 0
                    for pc in minst.connections:
                        if pc.is_wildcard:
                            for pn in pin_names:
                                if pn in nets_ir and pn not in conns_ir:
                                    conns_ir[pn] = (BitRef(net_name=pn),)
                            continue
                        if pc.port_name is None:
                            pname = pin_names[pos_i] if pos_i < len(pin_names) else f"p{pos_i}"
                            pos_i += 1
                        else:
                            pname = pc.port_name
                        conns_ir[pname] = _expr_to_basic_bitrefs(pc.expr, const_env)
                    instances_ir[iname] = Instance(
                        name=iname,
                        cell_or_module=leaf_cell.name,
                        is_leaf_cell=True,
                        connections=conns_ir,
                        parameter_overrides=eval_child_params,
                        span=minst.span,
                    )
                else:
                    child_elab_name = elaborate_module(
                        minst.module_name,
                        preferred_lib=entry.library,
                        param_overrides=minst.param_overrides,
                        parent_env=const_env,
                        scoped_defparams=child_dp,
                        active_stack=(*active_stack, mod_ast.name),
                        hier_path=child_path,
                        parent_inst_conns=minst.connections,
                    )
                    sub_mod_ir = modules_ir[child_elab_name]
                    sub_port_names = list(sub_mod_ir.ports.keys())
                    conns_ir = {}
                    pos_i = 0
                    for pc in minst.connections:
                        if pc.is_wildcard:
                            for pn in sub_port_names:
                                if pn in nets_ir and pn not in conns_ir:
                                    conns_ir[pn] = (BitRef(net_name=pn),)
                            continue
                        if pc.port_name is None:
                            if pos_i >= len(sub_port_names):
                                raise ElaborationError(
                                    f"Too many positional ports on instance '{child_path}' of '{child_elab_name}'.",
                                    code="ELAB-206",
                                    span=pc.span or minst.span,
                                )
                            pname = sub_port_names[pos_i]
                            pos_i += 1
                        else:
                            pname = pc.port_name
                        conns_ir[pname] = _expr_to_basic_bitrefs(pc.expr, const_env)

                    eval_child_params = {
                        k: pdef.value for k, pdef in sub_mod_ir.parameters.items() if not pdef.is_local
                    }
                    instances_ir[iname] = Instance(
                        name=iname,
                        cell_or_module=child_elab_name,
                        is_leaf_cell=False,
                        connections=conns_ir,
                        parameter_overrides=eval_child_params,
                        span=minst.span,
                    )

            has_rtl = bool(unrolled_assigns or unrolled_always or unrolled_initial)
            has_gates = bool(instances_ir)
            if has_rtl and has_gates:
                prelim_abs = DesignAbstraction.MIXED
            elif has_rtl:
                prelim_abs = DesignAbstraction.RTL
            else:
                prelim_abs = DesignAbstraction.GATE

            rtl_summary = (
                {
                    "continuous_assign_count": len(unrolled_assigns),
                    "always_block_count": len(unrolled_always),
                    "initial_block_count": len(unrolled_initial),
                    "gate_count": len(unrolled_gates),
                }
                if has_rtl
                else None
            )

            modules_ir[elab_name] = ModuleDef(
                name=elab_name,
                abstraction=prelim_abs,
                ports=ports_ir,
                parameters=param_defs_ir,
                nets=nets_ir,
                instances=instances_ir,
                is_blackbox=False,
                rtl_summary=rtl_summary,
                span=mod_ast.span,
            )
            unrolled_map[elab_name] = UnrolledModuleArtifact(
                module_name=elab_name,
                source_module=mod_ast.name,
                library=entry.library,
                eval_params=eval_params,
                local_params=local_params,
                assigns=unrolled_assigns,
                always_blocks=unrolled_always,
                initial_blocks=unrolled_initial,
                gates=unrolled_gates,
                module_insts=unrolled_mod_insts,
                is_blackbox=False,
            )
            return elab_name

        # Ensure top module actually exists in libraries or -y paths (unless explicit blackbox)
        if resolve_module_entry(top_module) is None and top_module not in self._explicit_blackboxes:
            raise ElaborationError(
                f"Top-level module '{top_module}' not found in logical design libraries {self._logical_libraries}.",
                code="ELAB-404",
            )

        elaborated_top = elaborate_module(
            top_module,
            preferred_lib=None,
            param_overrides=parameters,
            parent_env={},
            scoped_defparams={},
            active_stack=(),
            hier_path="",
        )

        design_ir = DesignIR(
            top_module=elaborated_top,
            modules=modules_ir,
            design_libraries=list(self._logical_libraries),
            timescale=timescale,
            attributes={
                "elaboration_pass": 1,
                "blackbox_count": len(blackbox_records),
            },
        )
        hier_errors = design_ir.validate_hierarchy()
        if hier_errors:
            raise ElaborationError(
                "Hierarchy validation failed after Pass-1 elaboration: " + "; ".join(hier_errors),
                code="ELAB-303",
            )

        bb_list = tuple(
            BlackBoxRecord(
                module_name=name,
                reason=info["reason"],
                library=info["library"],
                source_name=info["source_name"],
                port_names=tuple(info["port_names"]),
                instance_paths=tuple(info["paths"]),
            )
            for name, info in sorted(blackbox_records.items())
        )

        connectivity_graphs: dict[str, ModuleConnectivityGraph] = {}
        lint_diags: list[NetDiagnostic] = []
        if opts.pass_level >= 2:
            p2 = _Pass2Elaborator(
                design_ir,
                unrolled_map,
                cell_registry=self.cell_registry,
                options=opts,
                design_level_overrides=self._design_level_overrides,
            )
            connectivity_graphs, lint_diags, p2_warnings = p2.run()
            diagnostics.extend(p2_warnings)

        self._last_result = ElaborationResult(
            design_ir=design_ir,
            top_module=elaborated_top,
            libraries_used=tuple(self._logical_libraries),
            black_boxes=bb_list,
            module_sources=module_sources,
            module_libraries=module_libraries,
            specializations=specializations,
            unrolled_modules=unrolled_map,
            connectivity=connectivity_graphs,
            lint_diagnostics=lint_diags,
            diagnostics=diagnostics,
        )
        return design_ir

    def current_design(self) -> DesignIR | None:
        return self._last_result.design_ir if self._last_result is not None else None

    def last_elaboration(self) -> ElaborationResult | None:
        return self._last_result

    # ------------------------------------------------------------------
    # Tessent Reporting Commands (`report_*`)
    # ------------------------------------------------------------------

    def report_current_design(self) -> str:
        """Render ``report_current_design`` summary output."""
        if self._last_result is None:
            return "// Note: No current design set (run set_current_design first)."
        res = self._last_result
        ir = res.design_ir
        top = ir.get_top_module()
        total_insts = sum(len(m.instances) for m in ir.modules.values())
        pass_num = ir.attributes.get("elaboration_pass", 1)
        lines = [
            f"// Current Design   : {ir.top_module}",
            f"// Abstraction      : {top.abstraction.value.upper()}",
            f"// Elaboration Pass : Pass-{pass_num}",
            f"// Design Libraries : {', '.join(ir.design_libraries)}",
            f"// Elaborated Modules: {len(ir.modules)}",
            f"// Total Instances  : {total_insts}",
            f"// Black Boxes      : {len(res.black_boxes)}",
            f"// Lint Diagnostics : {len(res.lint_diagnostics)}",
            f"// Timescale        : {ir.timescale or '<none>'}",
        ]
        return "\n".join(lines)

    def report_modules(self, *, pattern: str | None = None) -> str:
        """Render ``report_modules`` table for the elaborated design."""
        if self._last_result is None:
            return "// Note: No current design set."
        res = self._last_result
        rows: list[tuple[str, str, str, str, str, str]] = []
        for mname, mod in res.design_ir.modules.items():
            if pattern and not fnmatchcase(mname, pattern):
                continue
            rows.append(
                (
                    mname,
                    res.module_libraries.get(mname, "work"),
                    "blackbox" if mod.is_blackbox else mod.abstraction.value,
                    str(len(mod.ports)),
                    str(len(mod.instances)),
                    res.specializations.get(mname, "{}"),
                )
            )
        if not rows:
            return "// Note: 0 modules matched."

        headers = ("Module", "Library", "Type", "Ports", "Instances", "Parameters")
        widths = [
            max(len(headers[c]), max(len(r[c]) for r in rows))
            for c in range(len(headers))
        ]
        fmt = "  ".join(f"{{:<{w}}}" for w in widths)
        out = [
            fmt.format(*headers),
            "  ".join("-" * w for w in widths),
        ]
        for row in rows:
            out.append(fmt.format(*row))
        return "\n".join(out)

    def report_black_boxes(self) -> str:
        """Render ``report_black_boxes`` table."""
        if self._last_result is None:
            if not self._explicit_blackboxes:
                return "// Note: No black boxes registered."
            lines = ["// Registered explicit black boxes (design not yet elaborated):"]
            for name in sorted(self._explicit_blackboxes):
                lines.append(f"  {name}")
            return "\n".join(lines)

        bbs = self._last_result.black_boxes
        if not bbs:
            return "// Note: 0 black boxes in current design."

        headers = ("Module", "Reason", "Library", "Ports", "Instances")
        rows = [
            (
                bb.module_name,
                bb.reason,
                bb.library or "-",
                str(len(bb.port_names)),
                ", ".join(bb.instance_paths),
            )
            for bb in bbs
        ]
        widths = [
            max(len(headers[c]), max(len(r[c]) for r in rows))
            for c in range(len(headers))
        ]
        fmt = "  ".join(f"{{:<{w}}}" for w in widths)
        out = [
            fmt.format(*headers),
            "  ".join("-" * w for w in widths),
        ]
        for row in rows:
            out.append(fmt.format(*row))
        return "\n".join(out)

    def report_design_sources(self) -> str:
        """Render ``report_design_sources`` summary & source table."""
        lines = [
            f"// Logical Libraries : {', '.join(self._logical_libraries)}",
            f"// Include Dirs      : {', '.join(str(p) for p in self._include_dirs) or '<none>'}",
            f"// Library Dirs (-y) : {', '.join(str(p) for p in self._sources_config.library_dirs) or '<none>'}",
            f"// Library Exts      : {', '.join(self._sources_config.library_extensions)}",
            f"// Defined Macros    : {', '.join(f'{k}={v}' for k, v in sorted(self._macros.items())) or '<none>'}",
        ]
        if not self._source_units:
            lines.append("// Loaded Sources    : <none>")
            return "\n".join(lines)

        headers = ("Source", "Library", "Format", "InterfaceOnly", "Modules")
        rows = [
            (
                su.source_name,
                su.library,
                su.format_name,
                "yes" if su.interface_only else "no",
                ", ".join(su.module_names) or "<none>",
            )
            for su in self._source_units
        ]
        widths = [
            max(len(headers[c]), max(len(r[c]) for r in rows))
            for c in range(len(headers))
        ]
        fmt = "  ".join(f"{{:<{w}}}" for w in widths)
        lines.append("")
        lines.append(fmt.format(*headers))
        lines.append("  ".join("-" * w for w in widths))
        for row in rows:
            lines.append(fmt.format(*row))
        return "\n".join(lines)

    def report_connectivity_lint(self, *, module: str | None = None) -> str:
        """Render Pass-2 bit-level connectivity & classification lint diagnostics."""
        if self._last_result is None:
            return "// Note: No current design set."
        diags = [
            d
            for d in self._last_result.lint_diagnostics
            if module is None or d.module_name == module
        ]
        if not diags:
            return "// Note: 0 connectivity lint diagnostics."
        lines = [
            f"// {d.severity.value}: [{d.kind.upper()}] {d.module_name}::{d.signal} — {d.message}"
            for d in diags
        ]
        return "\n".join(lines)

    def build_elaboration_lint_report(self) -> ElaborationLintReport:
        """Build consolidated pre-DFT lint report covering syntax, width, floating, loops & BBs."""
        return generate_elaboration_lint_report(
            self._last_result,
            syntax_errors=tuple(self._syntax_errors),
        )

    def report_elaboration_lint(self) -> str:
        """Render the Milestone M027 pre-DFT elaboration lint report."""
        return self.build_elaboration_lint_report().format_report()


def generate_elaboration_lint_report(
    elab_result: ElaborationResult | None,
    *,
    syntax_errors: Sequence[str] = (),
) -> ElaborationLintReport:
    """Assemble an :class:`ElaborationLintReport` from elaborated results and syntax logs."""
    if elab_result is None:
        return ElaborationLintReport(
            top_module=None,
            syntax_errors=tuple(syntax_errors),
            width_mismatches=(),
            floating_inputs=(),
            multi_drivers=(),
            combinational_loops=(),
            black_boxes=(),
        )
    diags = elab_result.lint_diagnostics
    return ElaborationLintReport(
        top_module=elab_result.top_module,
        syntax_errors=tuple(syntax_errors),
        width_mismatches=tuple(d for d in diags if d.kind == "width_mismatch"),
        floating_inputs=tuple(d for d in diags if d.kind == "undriven"),
        multi_drivers=tuple(d for d in diags if d.kind == "multi_driver"),
        combinational_loops=tuple(d for d in diags if d.kind == "comb_loop"),
        black_boxes=elab_result.black_boxes,
    )


def elaborate_verilog_design(
    text: str,
    top_module: str,
    *,
    parameters: Mapping[str, Any] | None = None,
    cell_registry: CellLibraryRegistry | None = None,
    black_boxes: Sequence[str] = (),
    options: ElaborationOptions | None = None,
    filename: str = "<verilog>",
) -> ElaborationResult:
    """Convenience single-call helper to parse and Pass-1/Pass-2 elaborate Verilog/SV text."""
    mgr = DesignElaborationManager(cell_registry=cell_registry, options=options)
    if black_boxes:
        mgr.add_black_boxes(black_boxes)
    mgr.read_verilog(text=text, source_name=filename)
    mgr.set_current_design(top_module, parameters=parameters)
    res = mgr.last_elaboration()
    assert res is not None
    return res


__all__ = [
    "BitDriverLoad",
    "BlackBoxRecord",
    "ConstVal",
    "DesignElaborationManager",
    "ElaborationLintReport",
    "ElaborationOptions",
    "ElaborationResult",
    "ModuleConnectivityGraph",
    "NetDiagnostic",
    "SourceUnit",
    "UnrolledModuleArtifact",
    "elaborate_verilog_design",
    "eval_const_expr",
    "generate_elaboration_lint_report",
    "parse_verilog_literal",
    "parse_verilog_literal_bits",
]
