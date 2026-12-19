"""Tessent Hierarchical Configuration Data Parser, Validator & Writer (Stage E, Phase 29).

Layer 1 module: imports Python stdlib and Layer 0 (``errors``) only.
Implements the Ch. 10 & 11 hierarchical ``{ Wrapper(id) { prop : val; } }``
configuration parser, formatted writer, metadata schema validator,
``DefaultsSpecification`` merging engine, and DOM CRUD/query commands
(Milestone M037).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.errors import ConstraintError, SourceSpan, TessentCommandError


# =============================================================================
# Tokenizer & Recursive-Descent Parser
# =============================================================================


@dataclass(frozen=True, slots=True)
class _CfgToken:
    kind: str  # IDENT, STRING, LBRACE, RBRACE, LPAREN, RPAREN, COLON, SEMI, SLASH, COMMA, EOF
    value: str
    span: SourceSpan


def _tokenize_config(text: str, *, filename: str = "<config>") -> list[_CfgToken]:
    tokens: list[_CfgToken] = []
    n = len(text)
    i = 0
    line = 1
    col = 1

    def _adv(count: int = 1) -> None:
        nonlocal i, line, col
        for _ in range(count):
            if i >= n:
                return
            if text[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = text[i]
        if ch.isspace():
            _adv()
            continue

        # Comments: //..., #..., /* ... */
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                _adv()
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                _adv()
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            sp = SourceSpan(file=filename, line=line, col=col)
            _adv(2)
            closed = False
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    _adv(2)
                    closed = True
                    break
                _adv()
            if not closed:
                raise ConstraintError(
                    "Unterminated '/* ... */' comment in configuration data.",
                    code="CONS-001",
                    span=sp,
                )
            continue

        sp = SourceSpan(file=filename, line=line, col=col)
        punct_map = {
            "{": "LBRACE",
            "}": "RBRACE",
            "(": "LPAREN",
            ")": "RPAREN",
            ":": "COLON",
            ";": "SEMI",
            "/": "SLASH",
            ",": "COMMA",
        }
        if ch in punct_map:
            tokens.append(_CfgToken(punct_map[ch], ch, sp))
            _adv()
            continue

        if ch in ('"', "'"):
            quote = ch
            _adv()
            buf: list[str] = []
            closed = False
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    _adv()
                    nxt = text[i]
                    if nxt == "n":
                        buf.append("\n")
                    elif nxt == "t":
                        buf.append("\t")
                    else:
                        buf.append(nxt)
                    _adv()
                    continue
                if c == quote:
                    _adv()
                    closed = True
                    break
                buf.append(c)
                _adv()
            if not closed:
                raise ConstraintError(
                    f"Unterminated {quote}...{quote} string in configuration data.",
                    code="CONS-001",
                    span=sp,
                )
            tokens.append(_CfgToken("STRING", "".join(buf), sp))
            continue

        start_i = i
        while i < n:
            c = text[i]
            if c.isspace() or c in ('{', '}', '(', ')', ':', ';', '/', ',', '"', "'", '#'):
                break
            _adv()
        tokens.append(_CfgToken("IDENT", text[start_i:i], sp))

    tokens.append(_CfgToken("EOF", "", SourceSpan(file=filename, line=line, col=col)))
    return tokens


def _coerce_prop_scalar(tok_val: str, *, was_quoted: bool = False) -> Any:
    if was_quoted:
        return tok_val
    low = tok_val.lower()
    if low in ("on", "true"):
        return True
    if low in ("off", "false"):
        return False
    if re.match(r"^-?\d+$", tok_val):
        return int(tok_val)
    if re.match(r"^-?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$", tok_val):
        return float(tok_val)
    return tok_val


def _format_prop_scalar(val: Any) -> str:
    if isinstance(val, bool):
        return "on" if val else "off"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val)
    if s == "" or any(c.isspace() or c in ('{', '}', '(', ')', ':', ';', ',', '"', '#') for c in s):
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def _format_prop_value(val: Any) -> str:
    if isinstance(val, (list, tuple)):
        return ", ".join(_format_prop_scalar(v) for v in val)
    return _format_prop_scalar(val)


@dataclass(slots=True)
class ConfigProperty:
    """Named property inside a Tessent configuration wrapper."""

    name: str
    value: Any
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "value": self.value}


@dataclass(slots=True)
class ConfigNode:
    """Tree node representing a Tessent configuration wrapper ``Wrapper(id)``."""

    wrapper_type: str
    instance_id: str | None = None
    properties: list[ConfigProperty] = field(default_factory=list)
    children: list[ConfigNode] = field(default_factory=list)
    span: SourceSpan | None = None

    @property
    def key(self) -> str:
        return f"{self.wrapper_type}({self.instance_id})" if self.instance_id else self.wrapper_type

    def get_properties(self, name: str) -> list[ConfigProperty]:
        return [p for p in self.properties if p.name == name]

    def get_property(self, name: str, default: Any = None) -> Any:
        matches = self.get_properties(name)
        return matches[-1].value if matches else default

    def set_property(self, name: str, value: Any, *, span: SourceSpan | None = None) -> ConfigProperty:
        for prop in self.properties:
            if prop.name == name:
                prop.value = value
                return prop
        prop = ConfigProperty(name=name, value=value, span=span)
        self.properties.append(prop)
        return prop

    def add_property(self, name: str, value: Any, *, span: SourceSpan | None = None) -> ConfigProperty:
        prop = ConfigProperty(name=name, value=value, span=span)
        self.properties.append(prop)
        return prop

    def remove_property(self, name: str) -> bool:
        before = len(self.properties)
        self.properties = [p for p in self.properties if p.name != name]
        return len(self.properties) != before

    def find_child(self, wrapper_type: str, instance_id: str | None = None) -> ConfigNode | None:
        for ch in self.children:
            if ch.wrapper_type == wrapper_type and ch.instance_id == instance_id:
                return ch
        return None

    def get_or_add_child(
        self,
        wrapper_type: str,
        instance_id: str | None = None,
        *,
        span: SourceSpan | None = None,
    ) -> ConfigNode:
        existing = self.find_child(wrapper_type, instance_id)
        if existing is not None:
            return existing
        node = ConfigNode(wrapper_type=wrapper_type, instance_id=instance_id, span=span)
        self.children.append(node)
        return node

    def merge_from(self, other: ConfigNode, *, overwrite: bool = True) -> None:
        for prop in other.properties:
            if overwrite:
                self.set_property(prop.name, deepcopy(prop.value), span=prop.span)
            elif not self.get_properties(prop.name):
                self.add_property(prop.name, deepcopy(prop.value), span=prop.span)
        for ch in other.children:
            existing = self.find_child(ch.wrapper_type, ch.instance_id)
            if existing is None:
                self.children.append(deepcopy(ch))
            else:
                existing.merge_from(ch, overwrite=overwrite)


def _split_wrapper_segment(seg: str) -> tuple[str, str | None]:
    s = seg.strip()
    if "(" in s and s.endswith(")"):
        idx = s.index("(")
        return s[:idx].strip(), s[idx + 1 : -1].strip()
    return s, None


class _ConfigParser:
    def __init__(self, tokens: list[_CfgToken], filename: str) -> None:
        self.tokens = tokens
        self.filename = filename
        self.pos = 0

    def _peek(self, offset: int = 0) -> _CfgToken:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _adv(self) -> _CfgToken:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse_roots(self) -> list[ConfigNode]:
        roots: list[ConfigNode] = []
        while self._peek().kind != "EOF":
            if self._peek().kind == "SEMI":
                self._adv()
                continue
            path_segs, brace_tok = self._parse_wrapper_header()
            body_props, body_children = self._parse_block()
            self._attach_path_node(roots, path_segs, body_props, body_children, brace_tok.span)
        return roots

    def _attach_path_node(
        self,
        roots: list[ConfigNode],
        segments: list[tuple[str, str | None, SourceSpan]],
        props: list[ConfigProperty],
        children: list[ConfigNode],
        span: SourceSpan,
    ) -> None:
        wtype0, wid0, sp0 = segments[0]
        cur: ConfigNode | None = next(
            (r for r in roots if r.wrapper_type == wtype0 and r.instance_id == wid0),
            None,
        )
        if cur is None:
            cur = ConfigNode(wrapper_type=wtype0, instance_id=wid0, span=sp0)
            roots.append(cur)
        for wtype, wid, sp in segments[1:]:
            cur = cur.get_or_add_child(wtype, wid, span=sp)
        for p in props:
            cur.properties.append(p)
        for ch in children:
            cur.children.append(ch)

    def _parse_wrapper_header(self) -> tuple[list[tuple[str, str | None, SourceSpan]], _CfgToken]:
        segments: list[tuple[str, str | None, SourceSpan]] = []
        while True:
            t = self._peek()
            if t.kind not in ("IDENT", "STRING"):
                raise ConstraintError(
                    f"Expected wrapper name, got '{t.value or t.kind}'.",
                    code="CONS-001",
                    span=t.span,
                )
            wname_tok = self._adv()
            wid: str | None = None
            if self._peek().kind == "LPAREN":
                self._adv()
                id_parts: list[str] = []
                while self._peek().kind not in ("RPAREN", "EOF"):
                    part = self._adv()
                    if part.kind == "COMMA":
                        id_parts.append(",")
                    else:
                        id_parts.append(part.value)
                if self._peek().kind != "RPAREN":
                    raise ConstraintError(
                        f"Missing ')' in wrapper identifier for '{wname_tok.value}'.",
                        code="CONS-001",
                        span=wname_tok.span,
                    )
                self._adv()
                wid = "".join(id_parts).strip()
            segments.append((wname_tok.value, wid, wname_tok.span))
            if self._peek().kind == "SLASH":
                self._adv()
                continue
            break

        if self._peek().kind != "LBRACE":
            bad = self._peek()
            raise ConstraintError(
                f"Expected '{{' after wrapper header '{segments[-1][0]}', got '{bad.value or bad.kind}'.",
                code="CONS-001",
                span=bad.span,
            )
        brace_tok = self._adv()
        return segments, brace_tok

    def _parse_block(self) -> tuple[list[ConfigProperty], list[ConfigNode]]:
        props: list[ConfigProperty] = []
        children: list[ConfigNode] = []
        while self._peek().kind not in ("RBRACE", "EOF"):
            t = self._peek()
            if t.kind == "SEMI":
                self._adv()
                continue
            if t.kind in ("IDENT", "STRING") and self._peek(1).kind == "COLON":
                key_tok = self._adv()
                self._adv()  # consume COLON
                val = self._parse_property_value(key_tok.span)
                props.append(ConfigProperty(name=key_tok.value, value=val, span=key_tok.span))
                continue

            segs, brace_tok = self._parse_wrapper_header()
            sub_props, sub_children = self._parse_block()
            self._attach_path_node(children, segs, sub_props, sub_children, brace_tok.span)

        if self._peek().kind != "RBRACE":
            t = self._peek()
            raise ConstraintError(
                "Unterminated configuration wrapper block; missing '}'.",
                code="CONS-001",
                span=t.span,
            )
        self._adv()
        return props, children

    def _parse_property_value(self, prop_span: SourceSpan) -> Any:
        # Support either comma-separated / whitespace-separated items up to ';', reconstructing paths containing '/'
        items: list[Any] = []
        cur_buf: list[str] = []
        cur_quoted = False

        def _flush() -> None:
            nonlocal cur_quoted
            if not cur_buf and not cur_quoted:
                return
            if cur_quoted and len(cur_buf) == 1:
                items.append(cur_buf[0])
            else:
                joined = "".join(cur_buf)
                items.append(_coerce_prop_scalar(joined, was_quoted=False))
            cur_buf.clear()
            cur_quoted = False

        brace_depth = 0
        while True:
            t = self._peek()
            if t.kind == "EOF":
                raise ConstraintError(
                    "Missing ';' terminator at end of configuration property.",
                    code="CONS-001",
                    span=prop_span,
                )
            if t.kind == "SEMI" and brace_depth == 0:
                self._adv()
                break
            if t.kind == "RBRACE" and brace_depth == 0:
                # Tolerate omitted ';' right before closing wrapper brace
                break
            self._adv()
            if t.kind == "LBRACE":
                brace_depth += 1
                continue
            if t.kind == "RBRACE":
                brace_depth = max(0, brace_depth - 1)
                continue
            if t.kind == "COMMA":
                _flush()
                continue
            if t.kind == "SLASH":
                cur_buf.append("/")
                continue
            if t.kind == "LPAREN":
                cur_buf.append("(")
                continue
            if t.kind == "RPAREN":
                cur_buf.append(")")
                continue
            if t.kind == "STRING":
                if cur_buf:
                    cur_buf.append(t.value)
                else:
                    cur_buf.append(t.value)
                    cur_quoted = True
                _flush()
                continue
            if t.kind == "IDENT":
                if cur_buf and not cur_buf[-1].endswith(("/", "(")):
                    _flush()
                cur_buf.append(t.value)
                continue

        _flush()
        if not items:
            return ""
        if len(items) == 1:
            return items[0]
        return items


def parse_config_text(text: str, *, filename: str = "<config>") -> list[ConfigNode]:
    """Parse Tessent hierarchical ``{ Wrapper(id) { prop : val; } }`` text."""
    tokens = _tokenize_config(text, filename=filename)
    return _ConfigParser(tokens, filename=filename).parse_roots()


def format_config_node(
    node: ConfigNode,
    *,
    indent: int = 2,
    level: int = 0,
    max_depth: int | None = None,
) -> str:
    """Format a ``ConfigNode`` subtree as clean indented Tessent config syntax."""
    pad = " " * (indent * level)
    inner_pad = " " * (indent * (level + 1))
    lines: list[str] = [f"{pad}{node.key} {{"]

    for prop in node.properties:
        lines.append(f"{inner_pad}{prop.name} : {_format_prop_value(prop.value)};")

    if max_depth is None or level + 1 < max_depth:
        for ch in node.children:
            lines.append(
                format_config_node(ch, indent=indent, level=level + 1, max_depth=max_depth)
            )

    lines.append(f"{pad}}}")
    return "\n".join(lines)


def format_config_trees(nodes: Sequence[ConfigNode], *, max_depth: int | None = None) -> str:
    """Serialize one or more top-level ``ConfigNode`` trees."""
    return "\n\n".join(format_config_node(n, max_depth=max_depth) for n in nodes) + (
        "\n" if nodes else ""
    )


# =============================================================================
# Metadata Schema Validation & DefaultsSpecification
# =============================================================================


VALID_SCHEMA_PROP_TYPES = frozenset({"string", "bool", "int", "float", "list", "enum", "any"})


@dataclass(frozen=True, slots=True)
class PropertySchema:
    """Metadata schema rule for a single property inside a ``WrapperSchema``."""

    name: str
    value_type: str = "string"
    required: bool = False
    repeatable: bool = False
    enum_values: tuple[str, ...] = ()
    default: Any = None
    min_value: float | None = None
    max_value: float | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class WrapperSchema:
    """Metadata schema rule for a Tessent config wrapper block."""

    wrapper_type: str
    allow_id: bool = True
    require_id: bool = False
    repeatable: bool = True
    properties: tuple[PropertySchema, ...] = ()
    allowed_children: tuple[str, ...] = ()  # empty => allow any registered child
    description: str = ""

    def property_map(self) -> dict[str, PropertySchema]:
        return {p.name: p for p in self.properties}


class ConfigSchemaRegistry:
    """Metadata validator and syntax reporter for Ch. 10 & Ch. 11 config trees."""

    def __init__(self) -> None:
        self._wrappers: dict[str, WrapperSchema] = {}
        self._register_builtin_schemas()

    def register_schema(self, schema: WrapperSchema) -> None:
        self._wrappers[schema.wrapper_type] = schema

    def get_schema(self, wrapper_type: str) -> WrapperSchema | None:
        return self._wrappers.get(wrapper_type)

    def _register_builtin_schemas(self) -> None:
        builtins = (
            WrapperSchema(
                wrapper_type="DefaultsSpecification",
                allow_id=False,
                repeatable=False,
                description="Default property/wrapper templates merged onto matching config wrappers.",
            ),
            WrapperSchema(
                wrapper_type="DftSpecification",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("reuse_existing_scan", "bool", default=False, description="Reuse pre-existing scan."),
                    PropertySchema("use_default_edt_clock", "bool", default=True),
                    PropertySchema("design_id", "string", default="gate"),
                ),
                description="Top-level DFT insertion specification wrapper.",
            ),
            WrapperSchema(
                wrapper_type="PatternsSpecification",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("fault_type", "enum", enum_values=("stuck", "transition", "iddq", "path_delay"), default="stuck"),
                    PropertySchema("pattern_count", "int", min_value=1),
                ),
                description="ATPG pattern generation specification wrapper.",
            ),
            WrapperSchema(
                wrapper_type="Core",
                allow_id=True,
                require_id=True,
                repeatable=True,
                description="Tessent Core Description (.tcd) root module wrapper.",
            ),
            WrapperSchema(
                wrapper_type="DesignInfo",
                allow_id=False,
                repeatable=False,
                properties=(
                    PropertySchema("design_name", "string"),
                    PropertySchema("design_id", "string"),
                ),
                description="Core design identity metadata.",
            ),
            WrapperSchema(
                wrapper_type="Scan",
                allow_id=False,
                repeatable=False,
                properties=(
                    PropertySchema("module_type", "enum", enum_values=("block", "sub_block", "chip", "core", "occ"), default="block"),
                    PropertySchema("include_elements", "list"),
                ),
                description="Ch. 11 TCD scan interface description.",
            ),
            WrapperSchema(
                wrapper_type="Mode",
                allow_id=True,
                require_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("type", "enum", enum_values=("internal", "external", "edt", "bscan", "occ"), default="internal"),
                    PropertySchema("traceable", "bool", default=True),
                ),
                description="Scan mode definition inside Core/Scan.",
            ),
            WrapperSchema(
                wrapper_type="ModeEn",
                allow_id=False,
                repeatable=True,
                properties=(
                    PropertySchema("pin", "string", required=True),
                    PropertySchema("polarity", "enum", enum_values=("active_high", "active_low", "1", "0"), default="active_high"),
                ),
            ),
            WrapperSchema(
                wrapper_type="TestEn",
                allow_id=False,
                repeatable=True,
                properties=(
                    PropertySchema("pin", "string", required=True),
                    PropertySchema("polarity", "enum", enum_values=("active_high", "active_low", "1", "0"), default="active_high"),
                ),
            ),
            WrapperSchema(
                wrapper_type="ScanEn",
                allow_id=False,
                repeatable=True,
                properties=(
                    PropertySchema("pin", "string", required=True),
                    PropertySchema("active_polarity", "enum", enum_values=("active_high", "active_low", "1", "0"), default="active_high"),
                ),
            ),
            WrapperSchema(
                wrapper_type="Clock",
                allow_id=False,
                repeatable=True,
                properties=(
                    PropertySchema("pin", "string", required=True),
                    PropertySchema("off_state", "enum", enum_values=("0", "1"), required=False, default="0"),
                    PropertySchema("period", "float", min_value=0.0),
                ),
            ),
            WrapperSchema(
                wrapper_type="ClockOut",
                allow_id=False,
                repeatable=True,
                properties=(PropertySchema("pin", "string", required=True),),
            ),
            WrapperSchema(
                wrapper_type="SetReset",
                allow_id=False,
                repeatable=True,
                properties=(
                    PropertySchema("pin", "string", required=True),
                    PropertySchema("active_polarity", "enum", enum_values=("active_high", "active_low", "0", "1"), default="active_low"),
                ),
            ),
            WrapperSchema(
                wrapper_type="ScanChain",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("scan_in_pin", "string", required=True),
                    PropertySchema("scan_out_pin", "string", required=True),
                    PropertySchema("length", "int", min_value=0),
                ),
            ),
            WrapperSchema(
                wrapper_type="Edt",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("channels", "int", min_value=1, default=1),
                    PropertySchema("scan_chains", "int", min_value=1),
                ),
            ),
            WrapperSchema(
                wrapper_type="IjtagNetwork",
                allow_id=False,
                repeatable=False,
                properties=(PropertySchema("host_scan_interface", "string"),),
            ),
            WrapperSchema(
                wrapper_type="MemoryBist",
                allow_id=True,
                repeatable=True,
                properties=(PropertySchema("clock", "string"),),
            ),
        )
        for s in builtins:
            self.register_schema(s)

    def report_syntax(self, wrapper_type: str | None = None) -> str:
        if wrapper_type:
            s = self.get_schema(wrapper_type)
            if s is None:
                raise ConstraintError(
                    f"Unknown configuration wrapper '{wrapper_type}'.",
                    code="CONS-003",
                )
            targets = [s]
        else:
            targets = [self._wrappers[k] for k in sorted(self._wrappers)]

        lines: list[str] = []
        for s in targets:
            id_tag = "(<id>)" if s.require_id else ("[(<id>)]" if s.allow_id else "")
            rep_tag = " [repeatable]" if s.repeatable else " [singleton]"
            lines.append(f"{s.wrapper_type}{id_tag}{rep_tag}")
            if s.description:
                lines.append(f"  // {s.description}")
            for p in s.properties:
                req = " [required]" if p.required else ""
                enum_s = f" enum={{{','.join(p.enum_values)}}}" if p.enum_values else ""
                lines.append(f"  {p.name} : <{p.value_type}>{enum_s}{req};")
        return "\n".join(lines)

    def _validate_prop_value(self, schema: PropertySchema, prop: ConfigProperty, path: str) -> None:
        v = prop.value
        vt = schema.value_type
        if vt == "any":
            return
        if vt == "bool" and not isinstance(v, bool):
            raise ConstraintError(
                f"Property '{prop.name}' on '{path}' expects bool (on/off/true/false), got {v!r}.",
                code="CONS-004",
                span=prop.span,
            )
        if vt == "int":
            if isinstance(v, bool) or not isinstance(v, int):
                raise ConstraintError(
                    f"Property '{prop.name}' on '{path}' expects integer, got {v!r}.",
                    code="CONS-004",
                    span=prop.span,
                )
        if vt == "float":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ConstraintError(
                    f"Property '{prop.name}' on '{path}' expects numeric value, got {v!r}.",
                    code="CONS-004",
                    span=prop.span,
                )
        if vt in ("int", "float"):
            num = float(v)
            if schema.min_value is not None and num < schema.min_value:
                raise ConstraintError(
                    f"Property '{prop.name}' on '{path}' must be >= {schema.min_value}, got {v}.",
                    code="CONS-004",
                    span=prop.span,
                )
            if schema.max_value is not None and num > schema.max_value:
                raise ConstraintError(
                    f"Property '{prop.name}' on '{path}' must be <= {schema.max_value}, got {v}.",
                    code="CONS-004",
                    span=prop.span,
                )
        if vt == "enum":
            s = str(v)
            if s not in schema.enum_values and s.lower() not in {e.lower() for e in schema.enum_values}:
                raise ConstraintError(
                    f"Invalid enum value '{v}' for '{prop.name}' on '{path}'. "
                    f"Allowed: {', '.join(schema.enum_values)}.",
                    code="CONS-004",
                    span=prop.span,
                )

    def validate_node(
        self,
        node: ConfigNode,
        *,
        path_prefix: str = "",
        strict_unknown: bool = False,
        errors: list[str] | None = None,
    ) -> list[str]:
        cur_path = f"{path_prefix}/{node.key}" if path_prefix else node.key
        errs = errors if errors is not None else []
        schema = self.get_schema(node.wrapper_type)

        if schema is None:
            if strict_unknown:
                errs.append(f"[CONS-003] Unknown configuration wrapper '{node.wrapper_type}' at '{cur_path}'.")
        else:
            if not schema.allow_id and node.instance_id is not None:
                errs.append(f"[CONS-003] Wrapper '{node.wrapper_type}' does not accept an ID at '{cur_path}'.")
            if schema.require_id and not node.instance_id:
                errs.append(f"[CONS-003] Wrapper '{node.wrapper_type}' requires an explicit (<id>) at '{cur_path}'.")

            pmap = schema.property_map()
            seen_props: set[str] = set()
            for prop in node.properties:
                ps = pmap.get(prop.name)
                if ps is None:
                    if strict_unknown:
                        errs.append(f"[CONS-004] Unknown property '{prop.name}' inside '{cur_path}'.")
                    continue
                if prop.name in seen_props and not ps.repeatable:
                    errs.append(f"[CONS-004] Duplicate non-repeatable property '{prop.name}' inside '{cur_path}'.")
                seen_props.add(prop.name)
                try:
                    self._validate_prop_value(ps, prop, cur_path)
                except ConstraintError as exc:
                    errs.append(f"[{exc.code}] {exc.message}")

            for ps in schema.properties:
                if ps.required and not node.get_properties(ps.name):
                    errs.append(f"[CONS-004] Missing required property '{ps.name}' inside '{cur_path}'.")

        # Validate sibling singleton uniqueness
        seen_singletons: set[str] = set()
        for ch in node.children:
            ch_schema = self.get_schema(ch.wrapper_type)
            if ch_schema is not None and not ch_schema.repeatable:
                if ch.wrapper_type in seen_singletons:
                    errs.append(
                        f"[CONS-003] Duplicate singleton child wrapper '{ch.wrapper_type}' under '{cur_path}'."
                    )
                seen_singletons.add(ch.wrapper_type)
            self.validate_node(ch, path_prefix=cur_path, strict_unknown=strict_unknown, errors=errs)

        return errs


# =============================================================================
# Config Manager & DefaultsSpecification Merger
# =============================================================================


class ConfigManager:
    """High-level manager backing ``read_config_data``, ``write_config_data``, and CRUD APIs."""

    def __init__(self, *, schemas: ConfigSchemaRegistry | None = None) -> None:
        self.schemas = schemas or ConfigSchemaRegistry()
        self.roots: list[ConfigNode] = []
        self.defaults_roots: list[ConfigNode] = []

    def clear(self) -> None:
        self.roots.clear()
        self.defaults_roots.clear()

    def _apply_defaults_to_tree(self, target: ConfigNode, defaults_root: ConfigNode) -> None:
        for tmpl in defaults_root.children:
            if tmpl.wrapper_type == target.wrapper_type:
                for p in tmpl.properties:
                    if not target.get_properties(p.name):
                        target.add_property(p.name, deepcopy(p.value), span=p.span)
                for tc in tmpl.children:
                    existing = target.find_child(tc.wrapper_type, tc.instance_id)
                    if existing is None:
                        target.children.append(deepcopy(tc))
                    else:
                        existing.merge_from(tc, overwrite=False)
            for ch in target.children:
                self._apply_defaults_to_tree(ch, defaults_root)

    def apply_all_defaults(self) -> None:
        for dr in self.defaults_roots:
            for r in self.roots:
                self._apply_defaults_to_tree(r, dr)

    def read_config_data(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        merge: bool = True,
        validate: bool = False,
        strict_unknown: bool = False,
    ) -> list[ConfigNode]:
        if is_text:
            text = str(source)
            fname = "<inline>"
        else:
            p = Path(source)
            if not p.is_file():
                raise TessentCommandError(f"Configuration file not found: '{p}'.", code="CMD-404")
            text = p.read_text(encoding="utf-8")
            fname = str(p)

        parsed = parse_config_text(text, filename=fname)
        if not merge:
            self.roots.clear()

        added_or_merged: list[ConfigNode] = []
        for node in parsed:
            if node.wrapper_type == "DefaultsSpecification":
                existing_def = next(
                    (d for d in self.defaults_roots if d.wrapper_type == "DefaultsSpecification"),
                    None,
                )
                if existing_def is None:
                    self.defaults_roots.append(node)
                else:
                    existing_def.merge_from(node, overwrite=True)
                added_or_merged.append(node)
                continue

            existing = next(
                (
                    r
                    for r in self.roots
                    if r.wrapper_type == node.wrapper_type and r.instance_id == node.instance_id
                ),
                None,
            )
            if existing is None:
                self.roots.append(node)
                added_or_merged.append(node)
            else:
                existing.merge_from(node, overwrite=True)
                added_or_merged.append(existing)

        self.apply_all_defaults()
        if validate:
            ok, errs = self.validate_config_data(strict_unknown=strict_unknown)
            if not ok:
                raise ConstraintError(
                    "Configuration validation failed:\n  " + "\n  ".join(errs),
                    code="CONS-004",
                )
        return added_or_merged

    def read_defaults_specification(self, source: str | Path, *, is_text: bool = False) -> list[ConfigNode]:
        nodes = self.read_config_data(source, is_text=is_text, merge=True, validate=False)
        for n in nodes:
            if n.wrapper_type != "DefaultsSpecification" and n not in self.defaults_roots:
                self.defaults_roots.append(n)
                if n in self.roots:
                    self.roots.remove(n)
        self.apply_all_defaults()
        return self.defaults_roots

    def write_config_data(
        self,
        path: str | Path | None = None,
        *,
        root_pattern: str | None = None,
        replace: bool = False,
        include_defaults: bool = False,
    ) -> str:
        nodes = [
            n
            for n in self.roots
            if not root_pattern or fnmatchcase(n.key, root_pattern)
        ]
        if include_defaults:
            nodes = [*self.defaults_roots, *nodes]
        rendered = format_config_trees(nodes)
        if path is not None:
            p = Path(path)
            if p.exists() and not replace:
                raise TessentCommandError(
                    f"Config output file already exists: '{p}'. Pass -replace to overwrite.",
                    code="CMD-017",
                )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(rendered, encoding="utf-8")
        return rendered

    def write_defaults_specification(
        self,
        path: str | Path | None = None,
        *,
        replace: bool = False,
    ) -> str:
        rendered = format_config_trees(self.defaults_roots)
        if path is not None:
            p = Path(path)
            if p.exists() and not replace:
                raise TessentCommandError(
                    f"Defaults output file already exists: '{p}'. Pass -replace to overwrite.",
                    code="CMD-017",
                )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(rendered, encoding="utf-8")
        return rendered

    def validate_config_data(
        self,
        *,
        path_pattern: str | None = None,
        strict_unknown: bool = False,
    ) -> tuple[bool, list[str]]:
        errs: list[str] = []
        if path_pattern:
            targets = [n for _, n in self._iter_nodes() if fnmatchcase(self._node_path_of(n), path_pattern)]
        else:
            targets = self.roots
        for n in targets:
            self.schemas.validate_node(n, strict_unknown=strict_unknown, errors=errs)
        return len(errs) == 0, errs

    def _node_path_of(self, target: ConfigNode) -> str:
        for path, n in self._iter_nodes():
            if n is target:
                return path
        return target.key

    def _iter_nodes(
        self,
        roots: Sequence[ConfigNode] | None = None,
        prefix: str = "",
    ) -> list[tuple[str, ConfigNode]]:
        out: list[tuple[str, ConfigNode]] = []
        for n in self.roots if roots is None else roots:
            cur = f"{prefix}/{n.key}" if prefix else n.key
            out.append((cur, n))
            out.extend(self._iter_nodes(n.children, prefix=cur))
        return out

    def _resolve_single_node(
        self, path: str
    ) -> tuple[ConfigNode | None, ConfigNode, str]:
        """Return ``(parent_or_None, matched_node, canonical_path)``."""
        norm = path.strip().strip("/")
        for full_path, node in self._iter_nodes():
            if full_path == norm or fnmatchcase(full_path, norm):
                parent = self._find_parent(node)
                return parent, node, full_path
        raise ConstraintError(
            f"Configuration element '{path}' not found.",
            code="CONS-002",
        )

    def _find_parent(self, target: ConfigNode) -> ConfigNode | None:
        for _, node in self._iter_nodes():
            if any(ch is target for ch in node.children):
                return node
        return None

    def get_config_elements(
        self,
        pattern: str = "*",
        *,
        base_path: str | None = None,
        wrapper_type: str | None = None,
    ) -> list[tuple[str, ConfigNode]]:
        if base_path:
            _, base_node, canon_base = self._resolve_single_node(base_path)
            candidates = self._iter_nodes(base_node.children, prefix=canon_base)
        else:
            candidates = self._iter_nodes()

        pats = [pattern] if pattern else ["*"]
        out: list[tuple[str, ConfigNode]] = []
        for full_path, node in candidates:
            if wrapper_type and node.wrapper_type != wrapper_type:
                continue
            if any(
                fnmatchcase(full_path, pat)
                or fnmatchcase(node.key, pat)
                or fnmatchcase(node.wrapper_type, pat)
                for pat in pats
            ):
                out.append((full_path, node))
        return out

    def get_config_element_names(
        self,
        pattern: str = "*",
        *,
        base_path: str | None = None,
        wrapper_type: str | None = None,
    ) -> list[str]:
        return [
            p
            for p, _ in self.get_config_elements(
                pattern, base_path=base_path, wrapper_type=wrapper_type
            )
        ]

    def get_config_value(
        self,
        element_path: str,
        prop_name: str | None = None,
    ) -> Any:
        _, node, _ = self._resolve_single_node(element_path)
        if prop_name is None:
            return format_config_node(node)
        matches = node.get_properties(prop_name)
        if not matches:
            schema = self.schemas.get_schema(node.wrapper_type)
            if schema is not None:
                ps = schema.property_map().get(prop_name)
                if ps is not None and ps.default is not None:
                    return ps.default
            raise ConstraintError(
                f"Property '{prop_name}' not set on configuration element '{element_path}'.",
                code="CONS-002",
            )
        if len(matches) == 1:
            return matches[0].value
        return [m.value for m in matches]

    def set_config_value(
        self,
        element_path: str,
        prop_name: str,
        value: Any,
    ) -> Any:
        _, node, full_path = self._resolve_single_node(element_path)
        typed_val = (
            _coerce_prop_scalar(value)
            if isinstance(value, str) and not (value.startswith('"') or " " in value)
            else value
        )
        prop = ConfigProperty(name=prop_name, value=typed_val)
        schema = self.schemas.get_schema(node.wrapper_type)
        if schema is not None:
            ps = schema.property_map().get(prop_name)
            if ps is not None:
                self.schemas._validate_prop_value(ps, prop, full_path)
        node.set_property(prop_name, typed_val)
        return typed_val

    def add_config_element(
        self,
        element_spec: str,
        *,
        parent_path: str | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> str:
        segs = [_split_wrapper_segment(s) for s in element_spec.strip().strip("/").split("/") if s]
        if not segs:
            raise ConstraintError("Empty element specification in add_config_element.", code="CONS-001")

        if parent_path:
            _, parent_node, canon_parent = self._resolve_single_node(parent_path)
            cur = parent_node
            cur_path = canon_parent
            start_idx = 0
        else:
            w0, id0 = segs[0]
            existing = next(
                (r for r in self.roots if r.wrapper_type == w0 and r.instance_id == id0),
                None,
            )
            if existing is None:
                existing = ConfigNode(wrapper_type=w0, instance_id=id0)
                self.roots.append(existing)
            cur = existing
            cur_path = cur.key
            start_idx = 1

        for wt, wid in segs[start_idx:]:
            cur = cur.get_or_add_child(wt, wid)
            cur_path = f"{cur_path}/{cur.key}"

        if values:
            for k, v in values.items():
                cur.set_property(k, _coerce_prop_scalar(v) if isinstance(v, str) else v)

        self.apply_all_defaults()
        return cur_path

    def delete_config_element(self, element_path: str) -> str:
        parent, node, full_path = self._resolve_single_node(element_path)
        if parent is None:
            self.roots = [r for r in self.roots if r is not node]
        else:
            parent.children = [c for c in parent.children if c is not node]
        return full_path

    def move_config_element(
        self,
        src_path: str,
        dst_parent_path: str,
        *,
        new_id: str | None = None,
    ) -> str:
        src_parent, node, _ = self._resolve_single_node(src_path)
        _, dst_parent, canon_dst = self._resolve_single_node(dst_parent_path)
        if src_parent is None:
            self.roots = [r for r in self.roots if r is not node]
        else:
            src_parent.children = [c for c in src_parent.children if c is not node]
        if new_id is not None:
            node.instance_id = new_id
        dst_parent.children.append(node)
        return f"{canon_dst}/{node.key}"

    def copy_config_element(
        self,
        src_path: str,
        dst_parent_path: str | None = None,
        *,
        new_id: str | None = None,
    ) -> str:
        _, node, _ = self._resolve_single_node(src_path)
        cloned = deepcopy(node)
        if new_id is not None:
            cloned.instance_id = new_id
        if dst_parent_path:
            _, dst_parent, canon_dst = self._resolve_single_node(dst_parent_path)
            dst_parent.children.append(cloned)
            return f"{canon_dst}/{cloned.key}"
        src_parent = self._find_parent(node)
        if src_parent is None:
            self.roots.append(cloned)
            return cloned.key
        canon_parent = self._node_path_of(src_parent)
        src_parent.children.append(cloned)
        return f"{canon_parent}/{cloned.key}"
