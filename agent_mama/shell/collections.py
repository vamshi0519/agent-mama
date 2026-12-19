"""Tessent First-Class Design Object Collections & Attribute Query Engine (Stage D, Phase 24).

Layer 3 module: implements opaque handle-backed ``TessentCollection`` objects,
the recursive-descent boolean filter expression engine (``==``, ``!=``, ``=~``,
``!~``, ``<``, ``<=``, ``>``, ``>=``, ``&&``, ``||``, ``!``), hierarchical
design introspection getters, fanin/fanout cone traversal, and collection
manipulation commands mapped to Milestone M030.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum
from fnmatch import fnmatchcase
import re
from typing import Any, Callable, Iterable, Iterator, Sequence

from agent_mama.core.attributes import AttributeRegistry, resolve_object_parent_chain
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    CellDef,
    CellRole,
    DesignIR,
    Fault,
    FlatGate,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
    SEQUENTIAL_GATE_TYPES,
    ScanElement,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell.session import TessentSession
from agent_mama.shell.tcl_interpreter import format_tcl_list, parse_tcl_list


class ObjectKind(str, Enum):
    """Supported Tessent collection design object types."""

    MODULE = "module"
    INSTANCE = "instance"
    PIN = "pin"
    PORT = "port"
    NET = "net"
    GATE_PIN = "gate_pin"
    CLOCK = "clock"
    SCAN_ELEMENT = "scan_element"
    DFT_SIGNAL = "dft_signal"
    LIB_CELL = "lib_cell"
    FAULT = "fault"


_COL_HANDLE_RE = re.compile(r"^_col_\d+$")
_SEQ_ROLES = frozenset({
    CellRole.DFF,
    CellRole.SDFF,
    CellRole.DLAT,
    CellRole.LOCKUP_LATCH,
    CellRole.LOCKUP_FLOP,
    CellRole.RAM,
})
_DEFAULT_OUT_PINS = frozenset({"Q", "QN", "QB", "Z", "ZN", "Y", "SO", "OUT", "O"})
_DEFAULT_CLK_PINS = frozenset({"CLK", "CK", "CP", "C", "G", "GN", "CLK_I"})


def _extract_target_attrs(target: Any) -> dict[str, Any]:
    """Read custom/user attribute mapping from any IR dataclass cleanly."""
    if target is None:
        return {}
    if isinstance(target, dict):
        return target
    attrs = getattr(target, "attributes", None)
    if attrs is None:
        return {}
    if isinstance(attrs, dict):
        return attrs
    if isinstance(attrs, tuple):
        return dict(attrs)
    return {}


@dataclass(frozen=True, slots=True)
class DesignObject:
    """Unified wrapper around any Tessent design, netlist, scan, or library object."""

    kind: ObjectKind
    full_name: str
    name: str
    target: Any = None
    builtin_attrs: dict[str, Any] = field(default_factory=dict)
    attr_resolver: Callable[[str], tuple[bool, Any]] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def handle_key(self) -> str:
        return f"{self.kind.value}:{self.full_name}"

    def has_attr(self, attr_name: str) -> bool:
        found, _ = self.lookup_attr(attr_name)
        return found

    def get_attr(self, attr_name: str, default: Any = None) -> Any:
        found, val = self.lookup_attr(attr_name)
        return val if found else default

    def lookup_attr(self, attr_name: str) -> tuple[bool, Any]:
        """Resolve an attribute across user overrides, Ch. 9 inheritance, built-ins, and IR fields."""
        if self.attr_resolver is not None:
            found_dyn, val_dyn = self.attr_resolver(attr_name)
            if found_dyn and val_dyn is not None:
                return True, val_dyn
            if found_dyn and attr_name in _extract_target_attrs(self.target):
                return True, val_dyn
        target_attrs = _extract_target_attrs(self.target)
        if attr_name in target_attrs:
            return True, target_attrs[attr_name]
        if attr_name == "full_name":
            return True, self.full_name
        if attr_name == "name":
            return True, self.name
        if attr_name in ("object_type", "object_kind", "kind"):
            return True, self.kind.value
        if attr_name in self.builtin_attrs and self.builtin_attrs[attr_name] is not None:
            return True, self.builtin_attrs[attr_name]
        if self.target is not None and not attr_name.startswith("_") and hasattr(self.target, attr_name):
            val = getattr(self.target, attr_name)
            if not callable(val):
                return True, val.value if isinstance(val, Enum) else val
        if self.attr_resolver is not None:
            found_def, val_def = self.attr_resolver(attr_name)
            if found_def:
                return True, val_def
        if attr_name in self.builtin_attrs:
            return True, self.builtin_attrs[attr_name]
        return False, None


@dataclass(frozen=True, slots=True)
class TessentCollection:
    """First-class ordered immutable collection bound to a Tcl handle token."""

    handle: str
    objects: tuple[DesignObject, ...]
    object_kind: ObjectKind | None = None

    def __len__(self) -> int:
        return len(self.objects)

    def __iter__(self) -> Iterator[DesignObject]:
        return iter(self.objects)

    def __str__(self) -> str:
        return self.handle

    def full_names(self) -> list[str]:
        return [obj.full_name for obj in self.objects]

    def names(self) -> list[str]:
        return [obj.name for obj in self.objects]


class CollectionRegistry:
    """Allocates and resolves opaque ``_col_<n>`` collection handles per session."""

    def __init__(self) -> None:
        self._seq: int = 0
        self._store: dict[str, TessentCollection] = {}

    def clear(self) -> None:
        self._store.clear()

    def is_collection_handle(self, token: Any) -> bool:
        if isinstance(token, TessentCollection):
            return True
        if not isinstance(token, str):
            return False
        s = token.strip()
        if _COL_HANDLE_RE.match(s) and s in self._store:
            return True
        return False

    def register(
        self,
        objects: Sequence[DesignObject],
        *,
        kind: ObjectKind | None = None,
    ) -> TessentCollection:
        self._seq += 1
        handle = f"_col_{self._seq}"
        if kind is None and objects:
            first_k = objects[0].kind
            if all(o.kind == first_k for o in objects):
                kind = first_k
        col = TessentCollection(
            handle=handle,
            objects=tuple(objects),
            object_kind=kind,
        )
        self._store[handle] = col
        return col

    def get(self, handle: str) -> TessentCollection:
        key = handle.strip()
        if key not in self._store:
            raise TessentCommandError(
                f"Unknown or expired collection handle '{handle}'.",
                code="CMD-012",
            )
        return self._store[key]

    def resolve_objects(self, ref: Any) -> tuple[DesignObject, ...]:
        """Resolve a collection handle, object, list of handles, or empty string."""
        if ref is None:
            return ()
        if isinstance(ref, TessentCollection):
            return ref.objects
        if isinstance(ref, DesignObject):
            return (ref,)
        if isinstance(ref, (list, tuple)):
            out: list[DesignObject] = []
            for item in ref:
                out.extend(self.resolve_objects(item))
            return tuple(out)
        if not isinstance(ref, str):
            raise TessentCommandError(
                f"Invalid collection reference '{ref}'.",
                code="CMD-012",
            )
        stripped = ref.strip()
        if not stripped:
            return ()
        if _COL_HANDLE_RE.match(stripped):
            return self.get(stripped).objects
        parts = parse_tcl_list(stripped)
        if not parts:
            return ()
        out_multi: list[DesignObject] = []
        for tok in parts:
            tok_s = tok.strip()
            if not tok_s:
                continue
            if _COL_HANDLE_RE.match(tok_s):
                out_multi.extend(self.get(tok_s).objects)
            else:
                raise TessentCommandError(
                    f"Expected collection handle '_col_<n>', got '{tok_s}'.",
                    code="CMD-012",
                )
        return tuple(out_multi)


# =============================================================================
# Boolean Filter Equation Parser & Safe Evaluator
# =============================================================================


@dataclass(frozen=True, slots=True)
class _FToken:
    kind: str  # OP, LPAREN, RPAREN, FUNC, ATOM, QUOTED
    value: str


_TWO_CHAR_OPS = ("==", "!=", "=~", "!~", "<=", ">=", "&&", "||")
_SINGLE_CHAR_OPS = frozenset({"!", "<", ">"})


def _tokenize_filter(expr: str) -> list[_FToken]:
    tokens: list[_FToken] = []
    n = len(expr)
    i = 0
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "(":
            tokens.append(_FToken("LPAREN", "("))
            i += 1
            continue
        if ch == ")":
            tokens.append(_FToken("RPAREN", ")"))
            i += 1
            continue
        if i + 1 < n and expr[i : i + 2] in _TWO_CHAR_OPS:
            tokens.append(_FToken("OP", expr[i : i + 2]))
            i += 2
            continue
        if ch in _SINGLE_CHAR_OPS:
            tokens.append(_FToken("OP", ch))
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            buf: list[str] = []
            while i < n and expr[i] != quote:
                if expr[i] == "\\" and i + 1 < n:
                    buf.append(expr[i + 1])
                    i += 2
                else:
                    buf.append(expr[i])
                    i += 1
            if i >= n:
                raise TessentCommandError(
                    f"Unterminated string literal in filter expression: {expr!r}",
                    code="CMD-013",
                )
            i += 1
            tokens.append(_FToken("QUOTED", "".join(buf)))
            continue
        if ch == "{":
            depth = 1
            i += 1
            start = i
            while i < n and depth > 0:
                if expr[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if expr[i] == "{":
                    depth += 1
                elif expr[i] == "}":
                    depth -= 1
                i += 1
            if depth != 0:
                raise TessentCommandError(
                    f"Unbalanced braces in filter expression: {expr!r}",
                    code="CMD-013",
                )
            tokens.append(_FToken("QUOTED", expr[start : i - 1]))
            continue

        # Bare word / number / glob token (stop at whitespace or operator delimiters)
        start = i
        while i < n:
            c = expr[i]
            if c.isspace() or c in ("(", ")", '"', "'", "{", "<", ">"):
                break
            if i + 1 < n and expr[i : i + 2] in _TWO_CHAR_OPS:
                break
            # Stop before binary/unary '!' if not embedded mid-token
            if c == "!":
                break
            i += 1
        word = expr[start:i]
        low = word.lower()
        if low in ("-and", "and"):
            tokens.append(_FToken("OP", "&&"))
        elif low in ("-or", "or"):
            tokens.append(_FToken("OP", "||"))
        elif low in ("-not",):
            tokens.append(_FToken("OP", "!"))
        elif low in ("defined", "undefined") and i < n and expr[i] == "(":
            tokens.append(_FToken("FUNC", low))
        else:
            tokens.append(_FToken("ATOM", word))
    return tokens


@dataclass(frozen=True, slots=True)
class FilterNode:
    """AST node representing a compiled boolean attribute predicate."""

    op: str
    left: Any = None
    right: Any = None


def _coerce_boolish(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if val is None:
        return False
    low = str(val).strip().lower()
    if low in ("false", "0", "off", "no", ""):
        return False
    if low in ("true", "1", "on", "yes"):
        return True
    return True


def _parse_literal(tok: _FToken) -> Any:
    if tok.kind == "QUOTED":
        return tok.value
    raw = tok.value
    low = raw.lower()
    if low in ("true", "on"):
        return True
    if low in ("false", "off"):
        return False
    try:
        if low.startswith("0x") or (low.startswith("-0x")):
            return int(raw, 16)
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _try_number(val: Any) -> float | None:
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if val is None:
        return None
    try:
        return float(str(val).strip())
    except ValueError:
        return None


def _match_pattern(text: str, pattern: str, *, use_regex: bool, nocase: bool) -> bool:
    if use_regex:
        flags = re.IGNORECASE if nocase else 0
        try:
            return re.search(pattern, text, flags=flags) is not None
        except re.error as exc:
            raise TessentCommandError(
                f"Invalid regex pattern '{pattern}' in filter: {exc}",
                code="CMD-013",
            ) from exc
    if nocase:
        return fnmatchcase(text.lower(), pattern.lower())
    return fnmatchcase(text, pattern)


def _compare_values(lhs: Any, op: str, rhs: Any, *, use_regex: bool, nocase: bool) -> bool:
    if op in ("=~", "!~"):
        if lhs is None:
            matched = False
        else:
            matched = _match_pattern(str(lhs), str(rhs), use_regex=use_regex, nocase=nocase)
        return matched if op == "=~" else not matched

    if op in ("==", "!="):
        if lhs is None:
            eq = rhs is None or (isinstance(rhs, str) and rhs == "")
        elif isinstance(lhs, bool) or isinstance(rhs, bool):
            eq = _coerce_boolish(lhs) == _coerce_boolish(rhs)
        elif isinstance(lhs, (int, float)) and isinstance(rhs, (int, float)):
            eq = float(lhs) == float(rhs)
        elif nocase:
            eq = str(lhs).lower() == str(rhs).lower()
        else:
            eq = str(lhs) == str(rhs)
        return eq if op == "==" else not eq

    # Relational comparisons (<, <=, >, >=)
    l_num = _try_number(lhs)
    r_num = _try_number(rhs)
    if lhs is None:
        return False
    if l_num is not None and r_num is not None:
        a, b = l_num, r_num
    else:
        a, b = (str(lhs).lower(), str(rhs).lower()) if nocase else (str(lhs), str(rhs))
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


class _FilterParser:
    def __init__(self, tokens: list[_FToken], raw: str) -> None:
        self.tokens = tokens
        self.raw = raw
        self.pos = 0

    def _peek(self) -> _FToken | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _consume(self) -> _FToken:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self) -> FilterNode:
        if not self.tokens:
            raise TessentCommandError("Filter expression cannot be empty.", code="CMD-013")
        node = self._parse_or()
        if self._peek() is not None:
            raise TessentCommandError(
                f"Unexpected token '{self._peek().value}' in filter expression {self.raw!r}.",
                code="CMD-013",
            )
        return node

    def _parse_or(self) -> FilterNode:
        left = self._parse_and()
        while (tok := self._peek()) is not None and tok.kind == "OP" and tok.value == "||":
            self._consume()
            right = self._parse_and()
            left = FilterNode("||", left, right)
        return left

    def _parse_and(self) -> FilterNode:
        left = self._parse_not()
        while (tok := self._peek()) is not None and tok.kind == "OP" and tok.value == "&&":
            self._consume()
            right = self._parse_not()
            left = FilterNode("&&", left, right)
        return left

    def _parse_not(self) -> FilterNode:
        tok = self._peek()
        if tok is not None and tok.kind == "OP" and tok.value == "!":
            self._consume()
            return FilterNode("!", self._parse_not())
        return self._parse_primary()

    def _parse_primary(self) -> FilterNode:
        tok = self._peek()
        if tok is None:
            raise TessentCommandError(
                f"Unexpected end of filter expression {self.raw!r}.",
                code="CMD-013",
            )
        if tok.kind == "LPAREN":
            self._consume()
            inner = self._parse_or()
            closing = self._peek()
            if closing is None or closing.kind != "RPAREN":
                raise TessentCommandError(
                    f"Missing ')' in filter expression {self.raw!r}.",
                    code="CMD-013",
                )
            self._consume()
            return inner

        if tok.kind == "FUNC":
            fn_name = self._consume().value
            if (lp := self._peek()) is None or lp.kind != "LPAREN":
                raise TessentCommandError(f"Expected '(' after '{fn_name}'.", code="CMD-013")
            self._consume()
            arg = self._peek()
            if arg is None or arg.kind not in ("ATOM", "QUOTED"):
                raise TessentCommandError(
                    f"Expected attribute name in '{fn_name}(...)'.",
                    code="CMD-013",
                )
            attr_name = self._consume().value
            rp = self._peek()
            if rp is None or rp.kind != "RPAREN":
                raise TessentCommandError(f"Missing ')' after '{fn_name}({attr_name}'.", code="CMD-013")
            self._consume()
            return FilterNode(fn_name, attr_name)

        if tok.kind not in ("ATOM", "QUOTED"):
            raise TessentCommandError(
                f"Unexpected token '{tok.value}' in filter expression {self.raw!r}.",
                code="CMD-013",
            )
        lhs_tok = self._consume()
        nxt = self._peek()
        if nxt is not None and nxt.kind == "OP" and nxt.value in (
            "==",
            "!=",
            "=~",
            "!~",
            "<",
            "<=",
            ">",
            ">=",
        ):
            op = self._consume().value
            rhs_tok = self._peek()
            if rhs_tok is None or rhs_tok.kind not in ("ATOM", "QUOTED"):
                raise TessentCommandError(
                    f"Expected right-hand value after '{op}' in filter expression {self.raw!r}.",
                    code="CMD-013",
                )
            self._consume()
            return FilterNode(op, lhs_tok.value, _parse_literal(rhs_tok))
        return FilterNode("TRUTHY", lhs_tok.value)


def parse_filter_expr(expr: str) -> FilterNode:
    """Compile a Tessent boolean attribute filter expression into an AST."""
    return _FilterParser(_tokenize_filter(expr), expr).parse()


def evaluate_filter_expr(
    node_or_expr: FilterNode | str,
    obj: DesignObject,
    *,
    use_regex: bool = False,
    nocase: bool = False,
) -> bool:
    """Evaluate a compiled or string filter expression against a ``DesignObject``."""
    node = parse_filter_expr(node_or_expr) if isinstance(node_or_expr, str) else node_or_expr
    op = node.op
    if op == "||":
        return evaluate_filter_expr(node.left, obj, use_regex=use_regex, nocase=nocase) or (
            evaluate_filter_expr(node.right, obj, use_regex=use_regex, nocase=nocase)
        )
    if op == "&&":
        return evaluate_filter_expr(node.left, obj, use_regex=use_regex, nocase=nocase) and (
            evaluate_filter_expr(node.right, obj, use_regex=use_regex, nocase=nocase)
        )
    if op == "!":
        return not evaluate_filter_expr(node.left, obj, use_regex=use_regex, nocase=nocase)
    if op == "defined":
        return obj.has_attr(node.left)
    if op == "undefined":
        return not obj.has_attr(node.left)
    if op == "TRUTHY":
        found, val = obj.lookup_attr(node.left)
        return _coerce_boolish(val) if found else False
    found, lhs_val = obj.lookup_attr(node.left)
    return _compare_values(
        lhs_val if found else None,
        op,
        node.right,
        use_regex=use_regex,
        nocase=nocase,
    )


# =============================================================================
# Pattern Matching & Collection Sorting Helpers
# =============================================================================


def _normalize_patterns(patterns: str | Sequence[str] | None) -> tuple[str, ...]:
    if patterns is None:
        return ()
    if isinstance(patterns, str):
        stripped = patterns.strip()
        return tuple(parse_tcl_list(stripped)) if stripped else ()
    out: list[str] = []
    for p in patterns:
        if p is None:
            continue
        s = str(p).strip()
        if s:
            out.append(s)
    return tuple(out)


def _match_any_pattern(
    obj: DesignObject,
    patterns: tuple[str, ...],
    *,
    use_regex: bool,
    nocase: bool,
) -> bool:
    if not patterns:
        return True
    for pat in patterns:
        candidate = obj.full_name if ("/" in pat or use_regex) else obj.name
        if _match_pattern(candidate, pat, use_regex=use_regex, nocase=nocase):
            return True
        if candidate != obj.full_name and _match_pattern(
            obj.full_name, pat, use_regex=use_regex, nocase=nocase
        ):
            return True
    return False


def _dedupe_objects(objects: Iterable[DesignObject]) -> tuple[DesignObject, ...]:
    seen: set[str] = set()
    out: list[DesignObject] = []
    for obj in objects:
        if obj.handle_key not in seen:
            seen.add(obj.handle_key)
            out.append(obj)
    return tuple(out)


def _sort_key_for_attr(val: Any) -> tuple[int, Any]:
    if val is None:
        return (2, "")
    num = _try_number(val)
    if num is not None and not isinstance(val, bool):
        return (0, num)
    return (1, str(val).lower(), str(val))


# =============================================================================
# Collection & Design Introspection Manager
# =============================================================================


class CollectionManager:
    """Implements Tessent design/scan object queries and collection algebra."""

    def __init__(
        self,
        *,
        session: TessentSession,
        cell_registry: CellLibraryRegistry,
        attributes: AttributeRegistry | None = None,
    ) -> None:
        self.session = session
        self.cell_registry = cell_registry
        self.attributes = attributes or AttributeRegistry()
        self.registry = CollectionRegistry()

    def _attach_attr_resolver(self, obj: DesignObject) -> DesignObject:
        if obj.attr_resolver is not None:
            return obj

        def _resolve(attr_name: str) -> tuple[bool, Any]:
            chain = resolve_object_parent_chain(
                self.session.design,
                self.cell_registry,
                obj.kind.value,
                obj.full_name,
                target=obj.target,
                builtin_attrs=obj.builtin_attrs,
            )
            return self.attributes.lookup_value(
                obj.kind.value,
                obj.full_name,
                attr_name,
                target=obj.target,
                parent_chain=chain,
                include_inherited=True,
            )

        return replace(obj, attr_resolver=_resolve)

    def clear(self) -> None:
        self.registry.clear()

    def _require_design(self) -> DesignIR:
        if self.session.design is None:
            raise TessentCommandError(
                "No current design set; run read_verilog and set_current_design first.",
                code="CMD-405",
            )
        return self.session.design

    def _resolve_cell(self, cell_or_module: str) -> CellDef | None:
        return self.cell_registry.get_cell(cell_or_module)

    def _walk_instances(
        self,
        *,
        hierarchical: bool,
    ) -> list[tuple[str, str, ModuleDef, Instance]]:
        """Yield ``(hier_inst_path, parent_module_name, parent_mod, inst)``."""
        design = self._require_design()
        top_mod = design.get_top_module()
        out: list[tuple[str, str, ModuleDef, Instance]] = []
        visiting: set[str] = set()

        def _visit(prefix: str, mod: ModuleDef, depth: int) -> None:
            if mod.name in visiting:
                return
            visiting.add(mod.name)
            try:
                for inst in mod.instances.values():
                    full_path = f"{prefix}/{inst.name}" if prefix else inst.name
                    out.append((full_path, mod.name, mod, inst))
                    if hierarchical and not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                        _visit(full_path, design.modules[inst.cell_or_module], depth + 1)
            finally:
                visiting.remove(mod.name)

        _visit("", top_mod, 0)
        return out

    def _instance_to_obj(
        self,
        full_path: str,
        parent_module: str,
        inst: Instance,
    ) -> DesignObject:
        design = self.session.design
        cell = self._resolve_cell(inst.cell_or_module)
        sub_mod = design.modules.get(inst.cell_or_module) if design else None
        is_bb = bool(sub_mod.is_blackbox) if sub_mod is not None else False
        is_seq = False
        is_scan = False
        cell_role = "submodule" if not inst.is_leaf_cell else "unknown"
        if cell is not None:
            is_seq = bool(cell.is_sequential or cell.role in _SEQ_ROLES)
            is_scan = bool(cell.is_scan or cell.role == CellRole.SDFF)
            cell_role = cell.role.value
        elif inst.is_leaf_cell:
            upper_ref = inst.cell_or_module.upper()
            is_scan = "SDFF" in upper_ref or ("SCAN" in upper_ref and "DFF" in upper_ref)
            is_seq = is_scan or "DFF" in upper_ref or "LAT" in upper_ref
            if is_scan:
                cell_role = CellRole.SDFF.value
            elif "DFF" in upper_ref:
                cell_role = CellRole.DFF.value
            elif "LAT" in upper_ref:
                cell_role = CellRole.DLAT.value

        return DesignObject(
            kind=ObjectKind.INSTANCE,
            full_name=full_path,
            name=inst.name,
            target=inst,
            builtin_attrs={
                "ref_name": inst.cell_or_module,
                "cell_name": inst.cell_or_module,
                "parent_module": parent_module,
                "is_leaf": bool(inst.is_leaf_cell),
                "is_hierarchical": not bool(inst.is_leaf_cell),
                "is_blackbox": is_bb,
                "is_sequential": is_seq,
                "is_combinational": bool(inst.is_leaf_cell and not is_seq and not is_bb),
                "is_scan": is_scan,
                "dont_touch": bool(inst.dont_touch),
                "cell_role": cell_role,
                "pin_count": len(inst.connections),
            },
        )

    def _port_to_obj(self, module_name: str, port: Port, *, is_top: bool) -> DesignObject:
        full = port.name if is_top else f"{module_name}/{port.name}"
        return DesignObject(
            kind=ObjectKind.PORT,
            full_name=full,
            name=port.name,
            target=port,
            builtin_attrs={
                "direction": port.direction.value,
                "module_name": module_name,
                "width": port.width,
                "is_signed": port.is_signed,
                "is_bus": port.bit_range is not None,
                "msb": port.bit_range.msb if port.bit_range else None,
                "lsb": port.bit_range.lsb if port.bit_range else None,
                "is_port": True,
            },
        )

    def _module_to_obj(self, mod: ModuleDef, *, is_top: bool) -> DesignObject:
        return DesignObject(
            kind=ObjectKind.MODULE,
            full_name=mod.name,
            name=mod.name,
            target=mod,
            builtin_attrs={
                "abstraction": mod.abstraction.value,
                "is_blackbox": mod.is_blackbox,
                "is_hard_module": mod.is_hard_module,
                "is_top": is_top,
                "port_count": len(mod.ports),
                "net_count": len(mod.nets),
                "instance_count": len(mod.instances),
            },
        )

    def _net_to_obj(
        self,
        full_path: str,
        parent_module: str,
        net: Net,
        *,
        driver_count: int = 0,
        load_count: int = 0,
    ) -> DesignObject:
        return DesignObject(
            kind=ObjectKind.NET,
            full_name=full_path,
            name=net.name,
            target=net,
            builtin_attrs={
                "parent_module": parent_module,
                "width": net.width,
                "is_bus": net.bit_range is not None,
                "is_supply0": net.is_supply0,
                "is_supply1": net.is_supply1,
                "is_tri": net.is_tri,
                "driver_count": driver_count,
                "load_count": load_count,
            },
        )

    def _infer_pin_dir(
        self,
        pin_name: str,
        inst: Instance,
        cell: CellDef | None,
    ) -> tuple[str, PinDef | None]:
        if cell is not None and pin_name in cell.pins:
            pdef = cell.pins[pin_name]
            return pdef.direction.value, pdef
        design = self.session.design
        if not inst.is_leaf_cell and design is not None and inst.cell_or_module in design.modules:
            sub = design.modules[inst.cell_or_module]
            if pin_name in sub.ports:
                return sub.ports[pin_name].direction.value, None
        upper = pin_name.upper()
        if upper in _DEFAULT_OUT_PINS or upper.startswith("OUT"):
            return PinDirection.OUTPUT.value, None
        return PinDirection.INPUT.value, None

    def _pins_for_instance(
        self,
        hier_inst_path: str,
        parent_module: str,
        inst: Instance,
    ) -> list[DesignObject]:
        cell = self._resolve_cell(inst.cell_or_module)
        design = self.session.design
        sub = (
            design.modules.get(inst.cell_or_module)
            if (design is not None and not inst.is_leaf_cell)
            else None
        )
        pin_names: list[str] = list(inst.connections.keys())
        seen = set(pin_names)
        if cell is not None:
            for pname in cell.pins:
                if pname not in seen:
                    pin_names.append(pname)
                    seen.add(pname)
        elif sub is not None:
            for pname in sub.ports:
                if pname not in seen:
                    pin_names.append(pname)
                    seen.add(pname)

        objs: list[DesignObject] = []
        for pname in pin_names:
            direction, pdef = self._infer_pin_dir(pname, inst, cell)
            refs = inst.connections.get(pname, ())
            net_names = [r.full_name for r in refs]
            net_joined = ",".join(net_names) if net_names else ""
            is_clk = pdef.is_clock if pdef else (pname.upper() in _DEFAULT_CLK_PINS)
            pin_full = f"{hier_inst_path}/{pname}"
            builtin = {
                "direction": direction,
                "instance_name": hier_inst_path,
                "ref_name": inst.cell_or_module,
                "parent_module": parent_module,
                "net_name": refs[0].net_name if refs and not refs[0].is_constant else "",
                "connected_nets": net_joined,
                "is_hierarchical": not inst.is_leaf_cell,
                "is_clock": bool(is_clk),
                "is_scan_in": bool(pdef.is_scan_in) if pdef else False,
                "is_scan_out": bool(pdef.is_scan_out) if pdef else False,
                "is_scan_enable": bool(pdef.is_scan_enable) if pdef else False,
                "is_async_set": bool(pdef.is_async_set) if pdef else False,
                "is_async_reset": bool(pdef.is_async_reset) if pdef else False,
            }
            objs.append(
                DesignObject(
                    kind=ObjectKind.PIN,
                    full_name=pin_full,
                    name=pname,
                    target=pdef,
                    builtin_attrs=builtin,
                )
            )
        return objs

    def _apply_filters(
        self,
        objects: Iterable[DesignObject],
        *,
        patterns: tuple[str, ...],
        filter_expr: str | None,
        use_regex: bool,
        nocase: bool,
    ) -> tuple[DesignObject, ...]:
        compiled = parse_filter_expr(filter_expr) if filter_expr else None
        out: list[DesignObject] = []
        for raw_obj in objects:
            obj = self._attach_attr_resolver(raw_obj)
            if not _match_any_pattern(obj, patterns, use_regex=use_regex, nocase=nocase):
                continue
            if compiled is not None and not evaluate_filter_expr(
                compiled, obj, use_regex=use_regex, nocase=nocase
            ):
                continue
            out.append(obj)
        return _dedupe_objects(out)

    # ------------------------------------------------------------------
    # Design & Scan Introspection Getters
    # ------------------------------------------------------------------

    def get_modules(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        raw = [
            self._module_to_obj(mod, is_top=(mod.name == design.top_module))
            for mod in design.modules.values()
        ]
        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.MODULE)

    def get_instances(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        hierarchical: bool = False,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        want_hier = hierarchical or any("/" in p for p in pats)

        if of_objects is not None:
            seed_objs = self.registry.resolve_objects(of_objects)
            all_insts = {
                path: (parent, inst)
                for path, parent, _, inst in self._walk_instances(hierarchical=True)
            }
            chosen_paths: list[str] = []
            for sobj in seed_objs:
                if sobj.kind == ObjectKind.INSTANCE:
                    chosen_paths.append(sobj.full_name)
                elif sobj.kind == ObjectKind.PIN:
                    inst_path = sobj.builtin_attrs.get("instance_name")
                    if inst_path in all_insts:
                        chosen_paths.append(inst_path)
                elif sobj.kind == ObjectKind.SCAN_ELEMENT:
                    inst_path = sobj.builtin_attrs.get("hier_instance", sobj.full_name)
                    if inst_path in all_insts:
                        chosen_paths.append(inst_path)
                elif sobj.kind == ObjectKind.MODULE:
                    mod = design.modules.get(sobj.name)
                    if mod is not None:
                        prefix = "" if sobj.name == design.top_module else sobj.name
                        for iname in mod.instances:
                            cand = f"{prefix}/{iname}" if prefix else iname
                            if cand in all_insts:
                                chosen_paths.append(cand)
                elif sobj.kind == ObjectKind.NET:
                    net_leaf = sobj.name
                    net_prefix = sobj.full_name.rpartition("/")[0]
                    for path, parent, inst in all_insts.items():
                        inst_prefix = path.rpartition("/")[0]
                        if inst_prefix != net_prefix:
                            continue
                        if any(
                            ref.net_name == net_leaf
                            for refs in inst.connections.values()
                            for ref in refs
                            if not ref.is_constant
                        ):
                            chosen_paths.append(path)
            raw = [
                self._instance_to_obj(p, all_insts[p][0], all_insts[p][1])
                for p in dict.fromkeys(chosen_paths)
                if p in all_insts
            ]
        else:
            raw = [
                self._instance_to_obj(path, parent, inst)
                for path, parent, _, inst in self._walk_instances(hierarchical=want_hier)
            ]

        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.INSTANCE)

    def get_cells(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        hierarchical: bool = False,
        of_objects: Any = None,
        library: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        if library is not None or self.session.design is None:
            pats = _normalize_patterns(patterns)
            lib_filter = None if library in (None, "*", "") else library
            objs: list[DesignObject] = []
            for cell in self.cell_registry.list_cells(library=lib_filter):
                objs.append(
                    DesignObject(
                        kind=ObjectKind.LIB_CELL,
                        full_name=f"{cell.library}/{cell.name}",
                        name=cell.name,
                        target=cell,
                        builtin_attrs={
                            "library": cell.library,
                            "role": cell.role.value,
                            "area": cell.area,
                            "is_sequential": cell.is_sequential,
                            "is_scan": cell.is_scan,
                            "dont_use": cell.dont_use,
                            "scan_equiv": cell.scan_equiv,
                            "non_scan_equiv": cell.non_scan_equiv,
                        },
                    )
                )
            filtered = self._apply_filters(
                objs, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
            )
            return self.registry.register(filtered, kind=ObjectKind.LIB_CELL)
        return self.get_instances(
            patterns,
            filter_expr=filter_expr,
            hierarchical=hierarchical,
            of_objects=of_objects,
            regexp=regexp,
            nocase=nocase,
        )

    def get_ports(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        raw: list[DesignObject] = []
        if of_objects is not None:
            for sobj in self.registry.resolve_objects(of_objects):
                if sobj.kind == ObjectKind.MODULE and sobj.name in design.modules:
                    mod = design.modules[sobj.name]
                    is_top = mod.name == design.top_module
                    for port in mod.ports.values():
                        raw.append(self._port_to_obj(mod.name, port, is_top=is_top))
                elif sobj.kind == ObjectKind.NET:
                    top_mod = design.get_top_module()
                    if "/" not in sobj.full_name and sobj.name in top_mod.ports:
                        raw.append(self._port_to_obj(top_mod.name, top_mod.ports[sobj.name], is_top=True))
                elif sobj.kind == ObjectKind.PORT:
                    raw.append(sobj)
        else:
            top_mod = design.get_top_module()
            for port in top_mod.ports.values():
                raw.append(self._port_to_obj(top_mod.name, port, is_top=True))
        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.PORT)

    def get_pins(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        hierarchical: bool = False,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        self._require_design()
        pats = _normalize_patterns(patterns)
        want_hier = hierarchical or any(pat.count("/") >= 2 for pat in pats)

        raw: list[DesignObject] = []
        if of_objects is not None:
            all_insts = {
                path: (parent, inst)
                for path, parent, _, inst in self._walk_instances(hierarchical=True)
            }
            for sobj in self.registry.resolve_objects(of_objects):
                if sobj.kind == ObjectKind.PIN:
                    raw.append(sobj)
                elif sobj.kind == ObjectKind.INSTANCE and sobj.full_name in all_insts:
                    parent, inst = all_insts[sobj.full_name]
                    raw.extend(self._pins_for_instance(sobj.full_name, parent, inst))
                elif sobj.kind == ObjectKind.SCAN_ELEMENT:
                    ipath = sobj.builtin_attrs.get("hier_instance", sobj.full_name)
                    if ipath in all_insts:
                        parent, inst = all_insts[ipath]
                        raw.extend(self._pins_for_instance(ipath, parent, inst))
                elif sobj.kind == ObjectKind.NET:
                    net_leaf = sobj.name
                    net_prefix = sobj.full_name.rpartition("/")[0]
                    for path, (parent, inst) in all_insts.items():
                        if path.rpartition("/")[0] != net_prefix:
                            continue
                        for pobj in self._pins_for_instance(path, parent, inst):
                            refs = inst.connections.get(pobj.name, ())
                            if any(not r.is_constant and r.net_name == net_leaf for r in refs):
                                raw.append(pobj)
        else:
            for path, parent, _, inst in self._walk_instances(hierarchical=want_hier):
                raw.extend(self._pins_for_instance(path, parent, inst))

        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.PIN)

    def get_nets(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        hierarchical: bool = False,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        want_hier = hierarchical or any("/" in p for p in pats)

        top_mod = design.get_top_module()
        raw: list[DesignObject] = []

        def _collect_mod_nets(prefix: str, mod: ModuleDef) -> dict[str, tuple[int, int]]:
            stats: dict[str, list[int]] = {n: [0, 0] for n in mod.nets}
            for port in mod.ports.values():
                if port.name in stats:
                    if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
                        stats[port.name][0] += 1
                    if port.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
                        stats[port.name][1] += 1
            for inst in mod.instances.values():
                cell = self._resolve_cell(inst.cell_or_module)
                for pname, refs in inst.connections.items():
                    pdir, _ = self._infer_pin_dir(pname, inst, cell)
                    for r in refs:
                        if not r.is_constant and r.net_name in stats:
                            if pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                                stats[r.net_name][0] += 1
                            if pdir in (PinDirection.INPUT.value, PinDirection.INOUT.value):
                                stats[r.net_name][1] += 1
            return {k: (v[0], v[1]) for k, v in stats.items()}

        if not want_hier and of_objects is None:
            stats = _collect_mod_nets("", top_mod)
            for net in top_mod.nets.values():
                dc, lc = stats.get(net.name, (0, 0))
                raw.append(
                    self._net_to_obj(net.name, top_mod.name, net, driver_count=dc, load_count=lc)
                )
        else:
            net_map: dict[str, DesignObject] = {}
            top_stats = _collect_mod_nets("", top_mod)
            for net in top_mod.nets.values():
                dc, lc = top_stats.get(net.name, (0, 0))
                net_map[net.name] = self._net_to_obj(
                    net.name, top_mod.name, net, driver_count=dc, load_count=lc
                )
            for path, parent, _, inst in self._walk_instances(hierarchical=True):
                if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                    sub = design.modules[inst.cell_or_module]
                    sub_stats = _collect_mod_nets(path, sub)
                    for net in sub.nets.values():
                        full_n = f"{path}/{net.name}"
                        dc, lc = sub_stats.get(net.name, (0, 0))
                        net_map[full_n] = self._net_to_obj(
                            full_n, sub.name, net, driver_count=dc, load_count=lc
                        )

            if of_objects is not None:
                for sobj in self.registry.resolve_objects(of_objects):
                    if sobj.kind == ObjectKind.NET:
                        raw.append(sobj)
                    elif sobj.kind == ObjectKind.PORT:
                        if sobj.name in net_map:
                            raw.append(net_map[sobj.name])
                    elif sobj.kind == ObjectKind.PIN:
                        prefix = sobj.builtin_attrs.get("instance_name", "").rpartition("/")[0]
                        net_name = sobj.builtin_attrs.get("net_name", "")
                        if net_name:
                            key = f"{prefix}/{net_name}" if prefix else net_name
                            if key in net_map:
                                raw.append(net_map[key])
                    elif sobj.kind == ObjectKind.INSTANCE and isinstance(sobj.target, Instance):
                        prefix = sobj.full_name.rpartition("/")[0]
                        for refs in sobj.target.connections.values():
                            for r in refs:
                                if not r.is_constant:
                                    key = f"{prefix}/{r.net_name}" if prefix else r.net_name
                                    if key in net_map:
                                        raw.append(net_map[key])
            else:
                raw.extend(net_map.values())

        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.NET)

    def get_gate_pins(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        pats = _normalize_patterns(patterns)
        fm = self.session.flat_model
        raw: list[DesignObject] = []

        if fm is not None:
            gate_filter: set[str] | None = None
            if of_objects is not None:
                gate_filter = {sobj.full_name for sobj in self.registry.resolve_objects(of_objects)}
            for g in fm.gates:
                gpath = g.hier_instance or g.name
                if gate_filter is not None and gpath not in gate_filter:
                    continue
                lvl = int(fm.gate_levels[g.gate_id]) if g.gate_id < len(fm.gate_levels) else 0
                is_seq = g.gate_type in SEQUENTIAL_GATE_TYPES
                # Output gate pin
                out_pname = "Q" if is_seq else "Z"
                raw.append(
                    self._make_gate_pin_obj(
                        g, out_pname, PinDirection.OUTPUT.value, 0, lvl, is_seq
                    )
                )
                for idx, _fi in enumerate(g.fanins):
                    in_pname = ("D" if is_seq and idx == 0 else ("CLK" if is_seq and idx == 1 else f"I{idx}"))
                    raw.append(
                        self._make_gate_pin_obj(
                            g, in_pname, PinDirection.INPUT.value, idx + 1, lvl, is_seq
                        )
                    )
        else:
            # Derive gate pins directly from leaf instances of DesignIR
            self._require_design()
            for path, parent, _, inst in self._walk_instances(hierarchical=True):
                if not inst.is_leaf_cell:
                    continue
                for pobj in self._pins_for_instance(path, parent, inst):
                    attrs = dict(pobj.builtin_attrs)
                    attrs["gate_type"] = inst.cell_or_module
                    attrs["hier_gate"] = path
                    raw.append(
                        DesignObject(
                            kind=ObjectKind.GATE_PIN,
                            full_name=pobj.full_name,
                            name=pobj.name,
                            target=pobj.target,
                            builtin_attrs=attrs,
                        )
                    )

        filtered = self._apply_filters(
            raw, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.GATE_PIN)

    @staticmethod
    def _make_gate_pin_obj(
        gate: FlatGate,
        pin_name: str,
        direction: str,
        pin_index: int,
        level: int,
        is_seq: bool,
    ) -> DesignObject:
        gpath = gate.hier_instance or gate.name
        return DesignObject(
            kind=ObjectKind.GATE_PIN,
            full_name=f"{gpath}/{pin_name}",
            name=pin_name,
            target=gate,
            builtin_attrs={
                "gate_id": gate.gate_id,
                "gate_type": gate.gate_type.value,
                "pin_index": pin_index,
                "hier_gate": gpath,
                "cell_name": gate.cell_name,
                "direction": direction,
                "level": level,
                "is_sequential": is_seq,
                "is_scannable": gate.gate_type == GateType.DFF,
            },
        )

    # ------------------------------------------------------------------
    # Fanin / Fanout Cone Traversal
    # ------------------------------------------------------------------

    def _build_design_net_graph(
        self,
    ) -> tuple[
        dict[str, DesignObject],  # pin_full -> pin/port DesignObject
        dict[str, set[str]],      # net_key -> driver endpoints
        dict[str, set[str]],      # net_key -> load endpoints
        dict[str, tuple[str, str, bool]],  # endpoint -> (inst_path, direction, is_seq)
    ]:
        design = self._require_design()
        top_mod = design.get_top_module()
        endpoints: dict[str, DesignObject] = {}
        net_drivers: dict[str, set[str]] = {}
        net_loads: dict[str, set[str]] = {}
        ep_info: dict[str, tuple[str, str, bool]] = {}

        for port in top_mod.ports.values():
            pobj = self._port_to_obj(top_mod.name, port, is_top=True)
            endpoints[pobj.full_name] = pobj
            if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
                net_drivers.setdefault(port.name, set()).add(pobj.full_name)
            if port.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
                net_loads.setdefault(port.name, set()).add(pobj.full_name)
            ep_info[pobj.full_name] = ("", port.direction.value, False)

        for path, parent, _, inst in self._walk_instances(hierarchical=True):
            if not inst.is_leaf_cell:
                continue
            cell = self._resolve_cell(inst.cell_or_module)
            is_seq = (
                bool(cell.is_sequential or cell.role in _SEQ_ROLES)
                if cell is not None
                else ("DFF" in inst.cell_or_module.upper() or "LAT" in inst.cell_or_module.upper())
            )
            mod_prefix = path.rpartition("/")[0]
            for pobj in self._pins_for_instance(path, parent, inst):
                endpoints[pobj.full_name] = pobj
                pdir = pobj.builtin_attrs["direction"]
                ep_info[pobj.full_name] = (path, pdir, is_seq)
                for r in inst.connections.get(pobj.name, ()):
                    if r.is_constant:
                        continue
                    nkey = f"{mod_prefix}/{r.net_name}" if mod_prefix else r.net_name
                    if pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                        net_drivers.setdefault(nkey, set()).add(pobj.full_name)
                    if pdir in (PinDirection.INPUT.value, PinDirection.INOUT.value):
                        net_loads.setdefault(nkey, set()).add(pobj.full_name)

        return endpoints, net_drivers, net_loads, ep_info

    def _trace_cone(
        self,
        seeds: Any,
        *,
        backward: bool,
        levels: int | None = None,
        only_cells: bool = False,
        stop_at_sequential: bool = False,
        filter_expr: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        self._require_design()
        endpoints, net_drivers, net_loads, ep_info = self._build_design_net_graph()
        all_insts = {
            path: (parent, inst)
            for path, parent, _, inst in self._walk_instances(hierarchical=True)
        }

        # Map instance_path -> input/output pins for intragate propagation
        inst_inputs: dict[str, list[str]] = {}
        inst_outputs: dict[str, list[str]] = {}
        for ep, (ipath, pdir, _seq) in ep_info.items():
            if not ipath:
                continue
            if pdir in (PinDirection.INPUT.value, PinDirection.INOUT.value):
                inst_inputs.setdefault(ipath, []).append(ep)
            if pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                inst_outputs.setdefault(ipath, []).append(ep)

        # Resolve seed endpoints
        seed_eps: list[str] = []
        if isinstance(seeds, str) and not self.registry.is_collection_handle(seeds):
            for tok in _normalize_patterns(seeds):
                if tok in endpoints:
                    seed_eps.append(tok)
                elif tok in all_insts:
                    seed_eps.extend(
                        inst_inputs.get(tok, []) if backward else inst_outputs.get(tok, [])
                    )
                else:
                    # Try matching endpoint pattern or net name
                    for ep_name in endpoints:
                        if fnmatchcase(ep_name, tok):
                            seed_eps.append(ep_name)
                    if tok in net_drivers or tok in net_loads:
                        seed_eps.extend(
                            net_drivers.get(tok, set()) if backward else net_loads.get(tok, set())
                        )
        else:
            for sobj in self.registry.resolve_objects(seeds):
                if sobj.full_name in endpoints:
                    seed_eps.append(sobj.full_name)
                elif sobj.kind == ObjectKind.INSTANCE and sobj.full_name in all_insts:
                    seed_eps.extend(
                        inst_inputs.get(sobj.full_name, [])
                        if backward
                        else inst_outputs.get(sobj.full_name, [])
                    )
                elif sobj.kind == ObjectKind.NET:
                    seed_eps.extend(
                        net_drivers.get(sobj.full_name, set())
                        if backward
                        else net_loads.get(sobj.full_name, set())
                    )

        # Build net lookup for each endpoint
        ep_to_nets: dict[str, set[str]] = {}
        for nkey, eps in (net_loads.items() if backward else net_drivers.items()):
            for ep in eps:
                ep_to_nets.setdefault(ep, set()).add(nkey)
        # Also include output-to-input / reverse edges when seed itself is an output/driver pin
        for nkey, eps in (net_drivers.items() if backward else net_loads.items()):
            for ep in eps:
                ep_to_nets.setdefault(ep, set()).add(nkey)

        visited_eps: set[str] = set()
        result_eps: list[str] = []
        queue: deque[tuple[str, int]] = deque((ep, 0) for ep in dict.fromkeys(seed_eps))

        while queue:
            cur_ep, depth = queue.popleft()
            if cur_ep in visited_eps:
                continue
            visited_eps.add(cur_ep)
            if depth > 0:
                result_eps.append(cur_ep)
            if levels is not None and depth >= levels:
                continue

            ipath, pdir, is_seq = ep_info.get(cur_ep, ("", PinDirection.INPUT.value, False))
            if depth > 0 and stop_at_sequential and is_seq:
                continue

            # 1) Cross-net hop: from input pin backward to drivers (or output forward to loads)
            for nkey in ep_to_nets.get(cur_ep, ()):
                if backward and pdir in (PinDirection.INPUT.value, PinDirection.INOUT.value):
                    for drv in sorted(net_drivers.get(nkey, ())):
                        if drv not in visited_eps:
                            queue.append((drv, depth + 1))
                elif not backward and pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                    for ld in sorted(net_loads.get(nkey, ())):
                        if ld not in visited_eps:
                            queue.append((ld, depth + 1))
                elif depth == 0:
                    # Seed was already a net driver (backward) or load (forward)
                    neighbors = net_drivers.get(nkey, ()) if backward else net_loads.get(nkey, ())
                    for nb in sorted(neighbors):
                        if nb not in visited_eps:
                            queue.append((nb, depth + 1))

            # 2) Intra-instance hop: combinational path from output->inputs (backward) or input->outputs (forward)
            if ipath and not (stop_at_sequential and is_seq):
                if backward and pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                    for inp in inst_inputs.get(ipath, ()):
                        if inp not in visited_eps:
                            queue.append((inp, depth + 1))
                elif not backward and pdir in (PinDirection.INPUT.value, PinDirection.INOUT.value):
                    for outp in inst_outputs.get(ipath, ()):
                        if outp not in visited_eps:
                            queue.append((outp, depth + 1))

        if only_cells:
            inst_objs: list[DesignObject] = []
            seen_insts: set[str] = set()
            for ep in result_eps:
                ipath, _, _ = ep_info.get(ep, ("", "", False))
                if ipath and ipath in all_insts and ipath not in seen_insts:
                    seen_insts.add(ipath)
                    parent, inst = all_insts[ipath]
                    inst_objs.append(self._instance_to_obj(ipath, parent, inst))
            filtered = self._apply_filters(
                inst_objs, patterns=(), filter_expr=filter_expr, use_regex=regexp, nocase=nocase
            )
            return self.registry.register(filtered, kind=ObjectKind.INSTANCE)

        pin_objs = [endpoints[ep] for ep in result_eps if ep in endpoints]
        filtered = self._apply_filters(
            pin_objs, patterns=(), filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered)

    def get_fanins(
        self,
        to_objects: Any,
        *,
        filter_expr: str | None = None,
        levels: int | None = None,
        only_cells: bool = False,
        stop_at_sequential: bool = False,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        return self._trace_cone(
            to_objects,
            backward=True,
            levels=levels,
            only_cells=only_cells,
            stop_at_sequential=stop_at_sequential,
            filter_expr=filter_expr,
            regexp=regexp,
            nocase=nocase,
        )

    def get_fanouts(
        self,
        from_objects: Any,
        *,
        filter_expr: str | None = None,
        levels: int | None = None,
        only_cells: bool = False,
        stop_at_sequential: bool = False,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        return self._trace_cone(
            from_objects,
            backward=False,
            levels=levels,
            only_cells=only_cells,
            stop_at_sequential=stop_at_sequential,
            filter_expr=filter_expr,
            regexp=regexp,
            nocase=nocase,
        )

    def get_clocks(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        clocks: dict[str, DesignObject] = {}

        # 1) Explicit clock specs stored on design attributes
        explicit_clks = design.attributes.get("clocks")
        if isinstance(explicit_clks, dict):
            for cname, meta in explicit_clks.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {"sources": [str(meta)]}
                clocks[cname] = DesignObject(
                    kind=ObjectKind.CLOCK,
                    full_name=cname,
                    name=cname,
                    target=meta_d,
                    builtin_attrs={
                        "period": meta_d.get("period", 10.0),
                        "sources": ",".join(meta_d.get("sources", [cname])),
                        "edge": meta_d.get("edge", "posedge"),
                        "is_clock": True,
                    },
                )

        # 2) ScanMode clock_domain attributes
        for sm in self.session.scan_modes.values():
            for chain in sm.chains:
                for gid in chain.element_gate_ids:
                    _ = gid  # kept for scan mode presence
        raw_se_attr = design.attributes.get("scan_elements")
        if isinstance(raw_se_attr, list):
            for rec in raw_se_attr:
                cd = rec.get("clock_domain") if isinstance(rec, dict) else getattr(rec, "clock_domain", None)
                if cd and cd not in clocks:
                    clocks[cd] = DesignObject(
                        kind=ObjectKind.CLOCK,
                        full_name=cd,
                        name=cd,
                        target={"sources": [cd]},
                        builtin_attrs={"period": 10.0, "sources": cd, "edge": "posedge", "is_clock": True},
                    )

        # 3) Infer from clock pins of sequential instances in DesignIR
        for path, parent, _, inst in self._walk_instances(hierarchical=True):
            if not inst.is_leaf_cell:
                continue
            inst_obj = self._instance_to_obj(path, parent, inst)
            if not inst_obj.builtin_attrs["is_sequential"]:
                continue
            for pobj in self._pins_for_instance(path, parent, inst):
                if pobj.builtin_attrs["is_clock"]:
                    net_name = pobj.builtin_attrs.get("net_name", "")
                    if net_name and net_name not in clocks:
                        clocks[net_name] = DesignObject(
                            kind=ObjectKind.CLOCK,
                            full_name=net_name,
                            name=net_name,
                            target={"sources": [net_name]},
                            builtin_attrs={
                                "period": 10.0,
                                "sources": net_name,
                                "edge": "posedge",
                                "is_clock": True,
                            },
                        )

        filtered = self._apply_filters(
            clocks.values(), patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.CLOCK)

    def get_scan_elements(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        of_objects: Any = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)

        # Collect chain assignments if scan modes exist
        chain_map: dict[str, tuple[str, int]] = {}
        for sm in self.session.scan_modes.values():
            for chain in sm.chains:
                if self.session.flat_model is not None:
                    gates = self.session.flat_model.gates
                    for pos, gid in enumerate(chain.element_gate_ids):
                        if 0 <= gid < len(gates):
                            g = gates[gid]
                            chain_map[g.hier_instance or g.name] = (chain.name, pos)

        # Pre-built ScanElement records saved on design.attributes["scan_elements"]
        explicit_by_inst: dict[str, ScanElement] = {}
        stored = design.attributes.get("scan_elements")
        if isinstance(stored, list):
            for item in stored:
                if isinstance(item, ScanElement):
                    explicit_by_inst[item.hier_instance] = item
                elif isinstance(item, dict) and "hier_instance" in item:
                    se = ScanElement.from_dict(item)
                    explicit_by_inst[se.hier_instance] = se

        objs: list[DesignObject] = []
        seq_idx = 0
        for path, parent, _, inst in self._walk_instances(hierarchical=True):
            if not inst.is_leaf_cell:
                continue
            inst_obj = self._instance_to_obj(path, parent, inst)
            if not inst_obj.builtin_attrs["is_sequential"] and path not in explicit_by_inst:
                continue

            if path in explicit_by_inst:
                se = explicit_by_inst[path]
                is_non_scan = se.is_non_scannable
                reason = se.is_non_scannable_reason
                ns_class = se.non_scan_class
                role = se.scan_role
                clk_dom = se.clock_domain
                clk_edge = se.clock_edge
                pwr_dom = se.power_domain
                cname = se.chain_name
                cpos = se.chain_position
                lockup = se.lockup_after
                gid = se.gate_id
                target_obj: Any = se
            else:
                cell = self._resolve_cell(inst.cell_or_module)
                inst_attrs = _extract_target_attrs(inst)
                pins = self._pins_for_instance(path, parent, inst)
                clk_dom = next(
                    (
                        p.builtin_attrs.get("net_name")
                        for p in pins
                        if p.builtin_attrs["is_clock"] and p.builtin_attrs.get("net_name")
                    ),
                    None,
                )
                is_latch = (
                    cell.role in (CellRole.DLAT, CellRole.LOCKUP_LATCH)
                    if cell is not None
                    else ("LAT" in inst.cell_or_module.upper())
                )
                is_scan_capable = (
                    bool(cell.is_scan or cell.role == CellRole.SDFF or cell.scan_equiv)
                    if cell is not None
                    else ("SDFF" in inst.cell_or_module.upper() or "DFF" in inst.cell_or_module.upper())
                )

                reason = inst_attrs.get("is_non_scannable_reason")
                ns_class = inst_attrs.get("non_scan_class")
                if "is_non_scannable" in inst_attrs:
                    is_non_scan = bool(inst_attrs["is_non_scannable"])
                elif inst.dont_touch:
                    is_non_scan = True
                    reason = reason or "dont_touch"
                    ns_class = ns_class or "user_excluded"
                elif is_latch:
                    is_non_scan = True
                    reason = reason or "latch"
                    ns_class = ns_class or "latch"
                elif not is_scan_capable:
                    is_non_scan = True
                    reason = reason or "no_scan_equivalent"
                    ns_class = ns_class or "non_scan_cell"
                else:
                    is_non_scan = False

                cname_pos = chain_map.get(path)
                cname = inst_attrs.get("chain_name", cname_pos[0] if cname_pos else None)
                cpos = inst_attrs.get("chain_position", cname_pos[1] if cname_pos else None)
                role = inst_attrs.get("scan_role", "non_scan" if is_non_scan else "scan")
                clk_edge = inst_attrs.get("clock_edge", "posedge")
                pwr_dom = inst_attrs.get("power_domain")
                lockup = bool(inst_attrs.get("lockup_after", False))
                gid = (
                    self.session.flat_model.hier_to_gate_id.get(path, seq_idx)
                    if self.session.flat_model is not None
                    else seq_idx
                )
                target_obj = inst
                seq_idx += 1

            leaf_name = path.rsplit("/", 1)[-1]
            objs.append(
                DesignObject(
                    kind=ObjectKind.SCAN_ELEMENT,
                    full_name=path,
                    name=leaf_name,
                    target=target_obj,
                    builtin_attrs={
                        "gate_id": gid,
                        "hier_instance": path,
                        "cell_name": inst.cell_or_module,
                        "ref_name": inst.cell_or_module,
                        "is_non_scannable": bool(is_non_scan),
                        "is_scannable": not bool(is_non_scan),
                        "is_non_scannable_reason": reason,
                        "non_scan_class": ns_class,
                        "scan_role": role,
                        "clock_domain": clk_dom,
                        "clock_edge": clk_edge,
                        "power_domain": pwr_dom,
                        "chain_name": cname,
                        "chain_position": cpos,
                        "lockup_after": lockup,
                        "dont_touch": bool(inst.dont_touch),
                    },
                )
            )

        if of_objects is not None:
            seed_set = {o.full_name for o in self.registry.resolve_objects(of_objects)}
            objs = [o for o in objs if o.full_name in seed_set]

        filtered = self._apply_filters(
            objs, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.SCAN_ELEMENT)

    def get_dft_signal(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        design = self._require_design()
        pats = _normalize_patterns(patterns)
        signals: dict[str, DesignObject] = {}

        stored = design.attributes.get("dft_signals")
        if isinstance(stored, dict):
            for sname, meta in stored.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {"signal_type": str(meta)}
                signals[sname] = DesignObject(
                    kind=ObjectKind.DFT_SIGNAL,
                    full_name=sname,
                    name=sname,
                    target=meta_d,
                    builtin_attrs={
                        "signal_type": meta_d.get("signal_type", sname),
                        "port_name": meta_d.get("port_name", sname),
                        "active_polarity": meta_d.get("active_polarity", 1),
                    },
                )

        # Also extract scan mode enables / scan chains
        for sm in self.session.scan_modes.values():
            for sig, pol in sm.mode_enable.items():
                if sig not in signals:
                    signals[sig] = DesignObject(
                        kind=ObjectKind.DFT_SIGNAL,
                        full_name=sig,
                        name=sig,
                        target={"signal_type": "scan_mode_enable", "active_polarity": pol},
                        builtin_attrs={
                            "signal_type": "scan_mode_enable",
                            "port_name": sig,
                            "active_polarity": pol,
                        },
                    )
            for ch in sm.chains:
                for pname, stype in (
                    (ch.scan_in, "scan_in"),
                    (ch.scan_out, "scan_out"),
                    (ch.scan_enable, "scan_enable"),
                ):
                    if pname and pname not in signals:
                        signals[pname] = DesignObject(
                            kind=ObjectKind.DFT_SIGNAL,
                            full_name=pname,
                            name=pname,
                            target={"signal_type": stype, "chain_name": ch.name},
                            builtin_attrs={
                                "signal_type": stype,
                                "port_name": pname,
                                "active_polarity": 1,
                                "chain_name": ch.name,
                            },
                        )

        filtered = self._apply_filters(
            signals.values(), patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.DFT_SIGNAL)

    def get_faults(
        self,
        patterns: str | Sequence[str] | None = None,
        *,
        filter_expr: str | None = None,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        pats = _normalize_patterns(patterns)
        objs: list[DesignObject] = []
        for f in self.session.faults:
            fname = f"{f.hier_pin}:{f.fault_type.value}"
            objs.append(
                DesignObject(
                    kind=ObjectKind.FAULT,
                    full_name=fname,
                    name=f.hier_pin,
                    target=f,
                    builtin_attrs={
                        "fault_id": f.fault_id,
                        "gate_id": f.gate_id,
                        "pin_index": f.pin_index,
                        "hier_pin": f.hier_pin,
                        "fault_type": f.fault_type.value,
                        "fault_class": f.fault_class.value,
                        "equivalent_count": f.equivalent_count,
                        "detected_pattern_id": f.detected_pattern_id,
                    },
                )
            )
        filtered = self._apply_filters(
            objs, patterns=pats, filter_expr=filter_expr, use_regex=regexp, nocase=nocase
        )
        return self.registry.register(filtered, kind=ObjectKind.FAULT)

    # ------------------------------------------------------------------
    # Collection Manipulation & Name Extraction
    # ------------------------------------------------------------------

    def filter_collection(
        self,
        collection_ref: Any,
        filter_expr: str,
        *,
        regexp: bool = False,
        nocase: bool = False,
    ) -> TessentCollection:
        objs = self.registry.resolve_objects(collection_ref)
        compiled = parse_filter_expr(filter_expr)
        kept = [
            obj
            for obj in objs
            if evaluate_filter_expr(compiled, obj, use_regex=regexp, nocase=nocase)
        ]
        return self.registry.register(kept)

    def add_to_collection(
        self,
        col1: Any,
        col2: Any,
        *,
        unique: bool = False,
    ) -> TessentCollection:
        objs1 = self.registry.resolve_objects(col1)
        objs2 = self.registry.resolve_objects(col2)
        combined = list(objs1) + list(objs2)
        if unique:
            combined = list(_dedupe_objects(combined))
        return self.registry.register(combined)

    def remove_from_collection(
        self,
        col1: Any,
        col2: Any,
        *,
        intersect: bool = False,
    ) -> TessentCollection:
        objs1 = self.registry.resolve_objects(col1)
        keys2 = {obj.handle_key for obj in self.registry.resolve_objects(col2)}
        if intersect:
            kept = [obj for obj in objs1 if obj.handle_key in keys2]
        else:
            kept = [obj for obj in objs1 if obj.handle_key not in keys2]
        return self.registry.register(kept)

    def union_collections(self, *cols: Any) -> TessentCollection:
        merged: list[DesignObject] = []
        for c in cols:
            merged.extend(self.registry.resolve_objects(c))
        return self.registry.register(_dedupe_objects(merged))

    def intersect_collections(self, col1: Any, col2: Any) -> TessentCollection:
        return self.remove_from_collection(col1, col2, intersect=True)

    def subtract_collections(self, col1: Any, col2: Any) -> TessentCollection:
        return self.remove_from_collection(col1, col2, intersect=False)

    def unique_collection(self, collection_ref: Any) -> TessentCollection:
        objs = self.registry.resolve_objects(collection_ref)
        return self.registry.register(_dedupe_objects(objs))

    def sort_collection(
        self,
        collection_ref: Any,
        criteria: str | Sequence[str],
        *,
        descending: bool = False,
    ) -> TessentCollection:
        objs = list(self.registry.resolve_objects(collection_ref))
        attrs = _normalize_patterns(criteria)
        if not attrs:
            attrs = ("full_name",)

        def _key(obj: DesignObject) -> tuple[Any, ...]:
            return tuple(_sort_key_for_attr(obj.get_attr(a)) for a in attrs)

        objs.sort(key=_key, reverse=descending)
        return self.registry.register(objs)

    def sizeof_collection(self, collection_ref: Any) -> int:
        return len(self.registry.resolve_objects(collection_ref))

    def index_collection(self, collection_ref: Any, index: int) -> TessentCollection:
        objs = self.registry.resolve_objects(collection_ref)
        if not objs:
            raise TessentCommandError("Cannot index empty collection.", code="CMD-014")
        norm_idx = index if index >= 0 else len(objs) + index
        if norm_idx < 0 or norm_idx >= len(objs):
            raise TessentCommandError(
                f"Collection index {index} out of bounds for size {len(objs)}.",
                code="CMD-014",
            )
        obj = objs[norm_idx]
        return self.registry.register((obj,), kind=obj.kind)

    def range_collection(
        self,
        collection_ref: Any,
        start: int,
        end: int | None = None,
    ) -> TessentCollection:
        objs = self.registry.resolve_objects(collection_ref)
        n = len(objs)
        if n == 0:
            return self.registry.register(())
        s = max(0, start if start >= 0 else n + start)
        e = (n - 1) if end is None else (end if end >= 0 else n + end)
        if s >= n or e < s:
            return self.registry.register(())
        sliced = objs[s : min(e, n - 1) + 1]
        return self.registry.register(sliced)

    def copy_collection(self, collection_ref: Any) -> TessentCollection:
        objs = self.registry.resolve_objects(collection_ref)
        return self.registry.register(objs)

    def compare_collections(
        self,
        col1: Any,
        col2: Any,
        *,
        order_dependent: bool = False,
    ) -> int:
        objs1 = self.registry.resolve_objects(col1)
        objs2 = self.registry.resolve_objects(col2)
        if order_dependent:
            keys1 = [o.handle_key for o in objs1]
            keys2 = [o.handle_key for o in objs2]
            return 0 if keys1 == keys2 else (-1 if keys1 < keys2 else 1)
        set1 = {o.handle_key for o in objs1}
        set2 = {o.handle_key for o in objs2}
        if set1 == set2:
            return 0
        return -1 if sorted(set1) < sorted(set2) else 1

    def get_name_list(self, collection_ref: Any) -> list[str]:
        return [obj.full_name for obj in self.registry.resolve_objects(collection_ref)]

    def get_single_name(self, collection_ref: Any) -> str:
        objs = self.registry.resolve_objects(collection_ref)
        if len(objs) != 1:
            raise TessentCommandError(
                f"get_single_name expected a collection of size 1, got {len(objs)}.",
                code="CMD-014",
            )
        return objs[0].full_name

    def report_collection(self, collection_ref: Any) -> str:
        objs = self.registry.resolve_objects(collection_ref)
        lines = [f"[{o.kind.value}] {o.full_name}" for o in objs]
        return "\n".join(lines)

    def foreach_in_collection(
        self,
        var_name: str,
        collection_ref: Any,
        body: str,
        *,
        eval_body: Callable[[], None],
        set_var: Callable[[str, str], None],
        on_break_type: tuple[type[BaseException], type[BaseException]],
    ) -> None:
        cont_exc, brk_exc = on_break_type
        objs = self.registry.resolve_objects(collection_ref)
        for obj in objs:
            singleton = self.registry.register((obj,), kind=obj.kind)
            set_var(var_name, singleton.handle)
            try:
                eval_body()
            except cont_exc:
                continue
            except brk_exc:
                break
