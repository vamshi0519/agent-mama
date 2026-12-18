"""Tessent-Compatible Tcl Lexer, Parser & Runtime Interpreter (Stage D, Phase 22).

Layer 3 module: executes multi-line Tessent ``.do`` / ``.dofile`` scripts with
authentic Tcl 8.x quoting (``{...}``, ``"..."``, ``\\``), ``[...]`` command
substitutions, ``$var`` / ``${var}`` / ``$arr(idx)`` variable expansion,
safe recursive-descent ``expr`` evaluation, ``proc``, control flow, arrays,
lists, ``format``, ``glob``, ``catch``, ``source``, ``>``/``>>`` redirection,
and legacy ``//`` dofile comments.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import glob as py_glob
import math
import os
from pathlib import Path
import random
import re
from typing import Any, Callable, Mapping, Sequence

from agent_mama.errors import SourceSpan, TclRuntimeError
from agent_mama.shell.session import TessentSession

_UNSAFE_LIST_CHARS = frozenset(' \t\n\r\v\f{}"\\$;[]')
_IDENT_CHAR_RE = re.compile(r"[A-Za-z0-9_:]")
_PRINTF_SPEC_RE = re.compile(
    r"%(?:(\d+)\$)?([#0\- +']*)(\d+|\*)?(?:\.(\d+|\*))?([hlLzjt]*)([diuoxXeEfFgGaAcspn%])"
)


# =============================================================================
# Control-Flow Unwind Signals
# =============================================================================


class _TclUnwind(Exception):
    """Base internal unwind signal for ``return`` / ``break`` / ``continue``."""


class _TclReturn(_TclUnwind):
    def __init__(self, value: str = "", code: int = 0) -> None:
        self.value = value
        self.code = code


class _TclBreak(_TclUnwind):
    pass


class _TclContinue(_TclUnwind):
    pass


# =============================================================================
# Options & Lexical Structures
# =============================================================================


@dataclass(slots=True)
class TclShellOptions:
    """Options toggled by ``set_tcl_shell_options``."""

    minimum_command_typing: bool = True
    legacy_dofile_comments: bool = True


@dataclass(frozen=True, slots=True)
class _ParsedWord:
    """Lexed Tcl command word."""

    text: str
    quote_kind: str  # "bare" | "brace" | "dquote"
    expand: bool = False
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class _ParsedCommand:
    """Single Tcl command statement with optional ``>`` / ``>>`` redirection."""

    words: tuple[_ParsedWord, ...]
    redirect_mode: str | None = None  # ">" | ">>"
    redirect_target: _ParsedWord | None = None
    span: SourceSpan | None = None


# =============================================================================
# Canonical Tcl List Serialization & Parsing
# =============================================================================


def parse_tcl_list(text: Any) -> list[str]:
    """Parse a Tcl list string into Python strings preserving nested braces/quotes."""
    if isinstance(text, (list, tuple)):
        return [str(x) for x in text]
    raw = str(text)
    n = len(raw)
    i = 0
    items: list[str] = []

    while i < n:
        while i < n and raw[i] in " \t\n\r\v\f":
            i += 1
        if i >= n:
            break

        if raw[i] == "{":
            i += 1
            depth = 1
            buf: list[str] = []
            while i < n and depth > 0:
                ch = raw[i]
                if ch == "\\" and i + 1 < n:
                    if raw[i + 1] == "\n":
                        i += 2
                        while i < n and raw[i] in " \t":
                            i += 1
                        buf.append(" ")
                        continue
                    buf.append(ch)
                    buf.append(raw[i + 1])
                    i += 2
                    continue
                if ch == "{":
                    depth += 1
                    buf.append(ch)
                elif ch == "}":
                    depth -= 1
                    if depth > 0:
                        buf.append(ch)
                else:
                    buf.append(ch)
                i += 1
            if depth != 0:
                raise TclRuntimeError("Unmatched '{' in Tcl list.", code="TCL-010")
            if i < n and raw[i] not in " \t\n\r\v\f":
                raise TclRuntimeError("Extra characters after closing '}' in Tcl list.", code="TCL-010")
            items.append("".join(buf))
        elif raw[i] == '"':
            i += 1
            buf = []
            closed = False
            while i < n:
                ch = raw[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(_unescape_char(raw, i + 1))
                    i += _escape_step(raw, i + 1)
                    continue
                if ch == '"':
                    i += 1
                    closed = True
                    break
                buf.append(ch)
                i += 1
            if not closed:
                raise TclRuntimeError("Unmatched '\"' in Tcl list.", code="TCL-010")
            if i < n and raw[i] not in " \t\n\r\v\f":
                raise TclRuntimeError("Extra characters after closing '\"' in Tcl list.", code="TCL-010")
            items.append("".join(buf))
        else:
            buf = []
            while i < n and raw[i] not in " \t\n\r\v\f":
                ch = raw[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(_unescape_char(raw, i + 1))
                    i += _escape_step(raw, i + 1)
                    continue
                buf.append(ch)
                i += 1
            items.append("".join(buf))
    return items


def _can_brace_tcl_elem(s: str) -> bool:
    if s.endswith("\\"):
        return False
    depth = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def format_tcl_elem(elem: Any) -> str:
    """Serialize a single string cleanly as a valid Tcl list element."""
    if isinstance(elem, (list, tuple)):
        s = format_tcl_list(elem)
    else:
        s = str(elem)
    if s == "":
        return "{}"
    if s.startswith("#"):
        return f"{{{s}}}" if _can_brace_tcl_elem(s) else f"\\{s}"
    if not any(ch in _UNSAFE_LIST_CHARS for ch in s):
        return s
    if _can_brace_tcl_elem(s):
        return f"{{{s}}}"
    escaped: list[str] = []
    for ch in s:
        if ch in ' \t\n\r{}"\\$;[]':
            escaped.append({"\t": "\\t", "\n": "\\n", "\r": "\\r"}.get(ch, f"\\{ch}"))
        else:
            escaped.append(ch)
    return "".join(escaped)


def format_tcl_list(items: Sequence[Any]) -> str:
    """Serialize a sequence of items into a canonical Tcl list string."""
    return " ".join(format_tcl_elem(it) for it in items)


# =============================================================================
# Escape Helpers & Dodekalogue Script Parser
# =============================================================================


def _unescape_char(text: str, esc_pos: int) -> str:
    if esc_pos >= len(text):
        return "\\"
    c = text[esc_pos]
    simple = {
        "a": "\a",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
        '"': '"',
        "$": "$",
        "[": "[",
        "]": "]",
        "{": "{",
        "}": "}",
        ";": ";",
        " ": " ",
    }
    if c in simple:
        return simple[c]
    if c == "\n":
        return " "
    if c == "x":
        m = re.match(r"[0-9A-Fa-f]{1,2}", text[esc_pos + 1 :])
        if m:
            return chr(int(m.group(0), 16))
    return c


def _escape_step(text: str, esc_pos: int) -> int:
    if esc_pos >= len(text):
        return 1
    c = text[esc_pos]
    if c == "x":
        m = re.match(r"[0-9A-Fa-f]{1,2}", text[esc_pos + 1 :])
        if m:
            return 2 + len(m.group(0))
    return 2


def _scan_bracket_sub(text: str, start: int, filename: str, start_line: int) -> int:
    """Given ``text[start] == '['``, return index immediately past matching ``']'``."""
    n = len(text)
    i = start + 1
    depth = 1
    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            depth += 1
            i += 1
            continue
        if ch == "]":
            depth -= 1
            i += 1
            continue
        if ch == "{":
            b_depth = 1
            i += 1
            while i < n and b_depth > 0:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == "{":
                    b_depth += 1
                elif text[i] == "}":
                    b_depth -= 1
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == "[":
                    i = _scan_bracket_sub(text, i, filename, start_line)
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        i += 1
    if depth != 0:
        raise TclRuntimeError(
            "Missing close-bracket ']' in command substitution.",
            code="TCL-011",
            span=SourceSpan(filename, start_line, 1),
        )
    return i


def parse_tcl_script(
    script: str,
    *,
    filename: str = "<tcl>",
    legacy_dofile_comments: bool = True,
    base_line: int = 1,
) -> list[_ParsedCommand]:
    """Parse a Tcl/Tessent `.do` script into a list of :class:`_ParsedCommand`s."""
    text = script.replace("\r\n", "\n").replace("\r", "\n")
    n = len(text)
    i = 0
    line = base_line
    commands: list[_ParsedCommand] = []

    def skip_line_comment() -> None:
        nonlocal i, line
        while i < n:
            if text[i] == "\\" and i + 1 < n and text[i + 1] == "\n":
                i += 2
                line += 1
                continue
            if text[i] == "\n":
                i += 1
                line += 1
                break
            i += 1

    while i < n:
        # Skip leading whitespace & blank lines / semicolons between commands
        while i < n:
            if text[i] in " \t;":
                i += 1
            elif text[i] == "\n":
                line += 1
                i += 1
            elif text[i] == "\\" and i + 1 < n and text[i + 1] == "\n":
                i += 2
                line += 1
            else:
                break
        if i >= n:
            break

        # Comments at start of command
        if text[i] == "#" or (legacy_dofile_comments and text.startswith("//", i)):
            skip_line_comment()
            continue

        cmd_span = SourceSpan(filename, line, 1)
        words: list[_ParsedWord] = []

        while i < n:
            # Word separator whitespace (NOT newline/semicolon)
            saw_ws = False
            while i < n:
                if text[i] in " \t":
                    saw_ws = True
                    i += 1
                elif text[i] == "\\" and i + 1 < n and text[i + 1] == "\n":
                    saw_ws = True
                    i += 2
                    line += 1
                else:
                    break
            if i >= n:
                break
            if text[i] in "\n;":
                if text[i] == "\n":
                    line += 1
                i += 1
                break
            if legacy_dofile_comments and saw_ws and text.startswith("//", i):
                skip_line_comment()
                break

            w_span = SourceSpan(filename, line, 1)
            expand = False
            if text.startswith("{*}", i) and i + 3 < n and text[i + 3] not in " \t\n;":
                expand = True
                i += 3

            if text[i] == "{":
                i += 1
                depth = 1
                buf: list[str] = []
                while i < n and depth > 0:
                    ch = text[i]
                    if ch == "\\" and i + 1 < n:
                        if text[i + 1] == "\n":
                            i += 2
                            line += 1
                            while i < n and text[i] in " \t":
                                i += 1
                            buf.append(" ")
                            continue
                        buf.append(ch)
                        buf.append(text[i + 1])
                        i += 2
                        continue
                    if ch == "\n":
                        line += 1
                    if ch == "{":
                        depth += 1
                        buf.append(ch)
                    elif ch == "}":
                        depth -= 1
                        if depth > 0:
                            buf.append(ch)
                    else:
                        buf.append(ch)
                    i += 1
                if depth != 0:
                    raise TclRuntimeError(
                        "Missing close-brace '}' in Tcl script.",
                        code="TCL-012",
                        span=w_span,
                    )
                if i < n and text[i] not in " \t\n;":
                    # Check if followed by trailing backslash-newline continuation check
                    if not (text[i] == "\\" and i + 1 < n and text[i + 1] == "\n"):
                        raise TclRuntimeError(
                            "Extra characters after close-brace '}'.",
                            code="TCL-012",
                            span=w_span,
                        )
                words.append(_ParsedWord("".join(buf), "brace", expand=expand, span=w_span))
            elif text[i] == '"':
                i += 1
                start_raw = i
                closed = False
                while i < n:
                    ch = text[i]
                    if ch == "\\" and i + 1 < n:
                        if text[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    if ch == "[":
                        end_b = _scan_bracket_sub(text, i, filename, line)
                        line += text[i:end_b].count("\n")
                        i = end_b
                        continue
                    if ch == "\n":
                        line += 1
                    if ch == '"':
                        closed = True
                        raw_dq = text[start_raw:i]
                        i += 1
                        break
                    i += 1
                if not closed:
                    raise TclRuntimeError(
                        "Unterminated double-quoted string '\"'.",
                        code="TCL-013",
                        span=w_span,
                    )
                words.append(_ParsedWord(raw_dq, "dquote", expand=expand, span=w_span))
            else:
                start_raw = i
                while i < n:
                    ch = text[i]
                    if ch in " \t\n;":
                        break
                    if ch == "\\" and i + 1 < n:
                        if text[i + 1] == "\n":
                            break
                        i += 2
                        continue
                    if ch == "[":
                        end_b = _scan_bracket_sub(text, i, filename, line)
                        line += text[i:end_b].count("\n")
                        i = end_b
                        continue
                    i += 1
                raw_bare = text[start_raw:i]
                words.append(_ParsedWord(raw_bare, "bare", expand=expand, span=w_span))

        if words:
            redir_mode: str | None = None
            redir_target: _ParsedWord | None = None
            # Handle trailing `> file` / `>> file` redirection on bare words
            if len(words) >= 3 and words[-2].quote_kind == "bare" and words[-2].text in (">", ">>"):
                redir_mode = words[-2].text
                redir_target = words[-1]
                words = words[:-2]
            elif len(words) >= 2 and words[-1].quote_kind == "bare" and words[-1].text.startswith((">>", ">")):
                tok_txt = words[-1].text
                if tok_txt.startswith(">>") and len(tok_txt) > 2:
                    redir_mode = ">>"
                    redir_target = _ParsedWord(tok_txt[2:], "bare", span=words[-1].span)
                    words = words[:-1]
                elif tok_txt.startswith(">") and len(tok_txt) > 1 and not tok_txt.startswith(">>"):
                    redir_mode = ">"
                    redir_target = _ParsedWord(tok_txt[1:], "bare", span=words[-1].span)
                    words = words[:-1]
            if words:
                commands.append(
                    _ParsedCommand(
                        tuple(words),
                        redirect_mode=redir_mode,
                        redirect_target=redir_target,
                        span=cmd_span,
                    )
                )
    return commands


# =============================================================================
# Recursive-Descent Safe Tcl Expression Evaluator (`expr`)
# =============================================================================


def _parse_expr_number(raw: str) -> int | float | None:
    s = raw.strip()
    if not s:
        return None
    if re.fullmatch(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+|\d+)", s):
        try:
            return int(s, 0)
        except ValueError:
            return None
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+[eE][+-]?\d+|\d+\.\d*[eE][+-]?\d+)", s):
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _coerce_tcl_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    low = str(val).strip().lower()
    if low in ("true", "yes", "on", "1"):
        return True
    if low in ("false", "no", "off", "0"):
        return False
    num = _parse_expr_number(low)
    if num is not None:
        return num != 0
    raise TclRuntimeError(f"Expected boolean value but got '{val}'.", code="TCL-020")


def _expr_num_or_raise(val: Any) -> int | float:
    if isinstance(val, (int, float)):
        return int(val) if isinstance(val, bool) else val
    low = str(val).strip().lower()
    if low in ("true", "yes", "on"):
        return 1
    if low in ("false", "no", "off"):
        return 0
    num = _parse_expr_number(str(val))
    if num is not None:
        return num
    raise TclRuntimeError(f"Non-numeric value '{val}' in numeric expr operation.", code="TCL-021")


def _fmt_tcl_value(val: Any) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        return repr(val) if not val.is_integer() else f"{val}"
    return str(val)


class _TclExprEvaluator:
    """Safe recursive-descent evaluator for Tcl ``expr`` syntax."""

    def __init__(self, interp: TclInterpreter | None) -> None:
        self.interp = interp
        self.text = ""
        self.pos = 0
        self.n = 0

    def evaluate(self, text: str) -> Any:
        self.text = text
        self.pos = 0
        self.n = len(text)
        res = self._parse_ternary()
        self._skip_ws()
        if self.pos < self.n:
            raise TclRuntimeError(
                f"Unexpected trailing token '{self.text[self.pos:]}' in expr '{text}'.",
                code="TCL-022",
            )
        return res

    def _skip_ws(self) -> None:
        while self.pos < self.n and self.text[self.pos] in " \t\n\r":
            self.pos += 1

    def _peek_char(self) -> str:
        self._skip_ws()
        return self.text[self.pos] if self.pos < self.n else ""

    def _match_str(self, s: str) -> bool:
        self._skip_ws()
        if self.text.startswith(s, self.pos):
            # Word operators (`eq`, `ne`, `in`, `ni`) require word boundary after them
            if s.isalpha() and self.pos + len(s) < self.n and self.text[self.pos + len(s)].isalnum():
                return False
            self.pos += len(s)
            return True
        return False

    def _parse_ternary(self) -> Any:
        cond = self._parse_log_or()
        if self._match_str("?"):
            t_val = self._parse_ternary()
            if not self._match_str(":"):
                raise TclRuntimeError("Missing ':' in ternary '?:' expression.", code="TCL-022")
            f_val = self._parse_ternary()
            return t_val if _coerce_tcl_bool(cond) else f_val
        return cond

    def _parse_log_or(self) -> Any:
        left = self._parse_log_and()
        while self._match_str("||"):
            if _coerce_tcl_bool(left):
                _ = self._parse_log_and()  # parse syntax for RHS without necessarily taking truth
                left = 1
            else:
                right = self._parse_log_and()
                left = 1 if _coerce_tcl_bool(right) else 0
        return left

    def _parse_log_and(self) -> Any:
        left = self._parse_bit_or()
        while self._match_str("&&"):
            if not _coerce_tcl_bool(left):
                _ = self._parse_bit_or()
                left = 0
            else:
                right = self._parse_bit_or()
                left = 1 if _coerce_tcl_bool(right) else 0
        return left

    def _parse_bit_or(self) -> Any:
        left = self._parse_bit_xor()
        while True:
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "|" and not self.text.startswith("||", self.pos):
                self.pos += 1
                right = self._parse_bit_xor()
                left = int(_expr_num_or_raise(left)) | int(_expr_num_or_raise(right))
            else:
                break
        return left

    def _parse_bit_xor(self) -> Any:
        left = self._parse_bit_and()
        while self._match_str("^"):
            right = self._parse_bit_and()
            left = int(_expr_num_or_raise(left)) ^ int(_expr_num_or_raise(right))
        return left

    def _parse_bit_and(self) -> Any:
        left = self._parse_equality()
        while True:
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "&" and not self.text.startswith("&&", self.pos):
                self.pos += 1
                right = self._parse_equality()
                left = int(_expr_num_or_raise(left)) & int(_expr_num_or_raise(right))
            else:
                break
        return left

    def _parse_equality(self) -> Any:
        left = self._parse_relational()
        while True:
            if self._match_str("=="):
                right = self._parse_relational()
                ln = _parse_expr_number(str(left)) if isinstance(left, str) else left
                rn = _parse_expr_number(str(right)) if isinstance(right, str) else right
                if isinstance(ln, (int, float)) and isinstance(rn, (int, float)):
                    left = 1 if ln == rn else 0
                else:
                    left = 1 if str(left) == str(right) else 0
            elif self._match_str("!="):
                right = self._parse_relational()
                ln = _parse_expr_number(str(left)) if isinstance(left, str) else left
                rn = _parse_expr_number(str(right)) if isinstance(right, str) else right
                if isinstance(ln, (int, float)) and isinstance(rn, (int, float)):
                    left = 1 if ln != rn else 0
                else:
                    left = 1 if str(left) != str(right) else 0
            elif self._match_str("eq"):
                right = self._parse_relational()
                left = 1 if str(left) == str(right) else 0
            elif self._match_str("ne"):
                right = self._parse_relational()
                left = 1 if str(left) != str(right) else 0
            elif self._match_str("in"):
                right = self._parse_relational()
                left = 1 if str(left) in parse_tcl_list(right) else 0
            elif self._match_str("ni"):
                right = self._parse_relational()
                left = 1 if str(left) not in parse_tcl_list(right) else 0
            else:
                break
        return left

    def _parse_relational(self) -> Any:
        left = self._parse_shift()
        while True:
            if self._match_str("<="):
                right = self._parse_shift()
                left = 1 if self._cmp(left, right) <= 0 else 0
            elif self._match_str(">="):
                right = self._parse_shift()
                left = 1 if self._cmp(left, right) >= 0 else 0
            elif self._match_str("<") and not self.text.startswith("<<", self.pos - 1):
                right = self._parse_shift()
                left = 1 if self._cmp(left, right) < 0 else 0
            elif self._match_str(">") and not self.text.startswith(">>", self.pos - 1):
                right = self._parse_shift()
                left = 1 if self._cmp(left, right) > 0 else 0
            else:
                break
        return left

    @staticmethod
    def _cmp(left: Any, right: Any) -> int:
        ln = _parse_expr_number(str(left)) if isinstance(left, str) else left
        rn = _parse_expr_number(str(right)) if isinstance(right, str) else right
        if isinstance(ln, (int, float)) and isinstance(rn, (int, float)):
            return -1 if ln < rn else (1 if ln > rn else 0)
        sl, sr = str(left), str(right)
        return -1 if sl < sr else (1 if sl > sr else 0)

    def _parse_shift(self) -> Any:
        left = self._parse_add()
        while True:
            if self._match_str("<<"):
                right = self._parse_add()
                left = int(_expr_num_or_raise(left)) << int(_expr_num_or_raise(right))
            elif self._match_str(">>"):
                right = self._parse_add()
                left = int(_expr_num_or_raise(left)) >> int(_expr_num_or_raise(right))
            else:
                break
        return left

    def _parse_add(self) -> Any:
        left = self._parse_mul()
        while True:
            if self._match_str("+"):
                right = self._parse_mul()
                left = _expr_num_or_raise(left) + _expr_num_or_raise(right)
            elif self._match_str("-"):
                right = self._parse_mul()
                left = _expr_num_or_raise(left) - _expr_num_or_raise(right)
            else:
                break
        return left

    def _parse_mul(self) -> Any:
        left = self._parse_pow()
        while True:
            if self._match_str("*"):
                if self.pos < self.n and self.text[self.pos] == "*":
                    # Shouldn't occur because pow binds tighter, backtrack guard
                    self.pos -= 1
                    break
                right = self._parse_pow()
                left = _expr_num_or_raise(left) * _expr_num_or_raise(right)
            elif self._match_str("/"):
                right = self._parse_pow()
                ln = _expr_num_or_raise(left)
                rn = _expr_num_or_raise(right)
                if rn == 0:
                    raise TclRuntimeError("Divide by zero in expr.", code="TCL-023")
                left = (ln // rn) if (isinstance(ln, int) and isinstance(rn, int)) else (ln / rn)
            elif self._match_str("%"):
                right = self._parse_pow()
                rn = int(_expr_num_or_raise(right))
                if rn == 0:
                    raise TclRuntimeError("Modulo by zero in expr.", code="TCL-023")
                left = int(_expr_num_or_raise(left)) % rn
            else:
                break
        return left

    def _parse_pow(self) -> Any:
        base = self._parse_unary()
        if self._match_str("**"):
            exp = self._parse_pow()
            return _expr_num_or_raise(base) ** _expr_num_or_raise(exp)
        return base

    def _parse_unary(self) -> Any:
        if self._match_str("!"):
            return 0 if _coerce_tcl_bool(self._parse_unary()) else 1
        if self._match_str("~"):
            return ~int(_expr_num_or_raise(self._parse_unary()))
        if self._match_str("-"):
            return -_expr_num_or_raise(self._parse_unary())
        if self._match_str("+"):
            return +_expr_num_or_raise(self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> Any:
        self._skip_ws()
        if self.pos >= self.n:
            raise TclRuntimeError(f"Unexpected end of expr in '{self.text}'.", code="TCL-022")
        ch = self.text[self.pos]

        if ch == "(":
            self.pos += 1
            val = self._parse_ternary()
            if not self._match_str(")"):
                raise TclRuntimeError("Missing ')' in expr.", code="TCL-022")
            return val

        if ch == "{":
            self.pos += 1
            depth = 1
            buf: list[str] = []
            while self.pos < self.n and depth > 0:
                c = self.text[self.pos]
                if c == "\\" and self.pos + 1 < self.n:
                    buf.append(c)
                    buf.append(self.text[self.pos + 1])
                    self.pos += 2
                    continue
                if c == "{":
                    depth += 1
                    buf.append(c)
                elif c == "}":
                    depth -= 1
                    if depth > 0:
                        buf.append(c)
                else:
                    buf.append(c)
                self.pos += 1
            return "".join(buf)

        if ch == '"':
            self.pos += 1
            start_s = self.pos
            while self.pos < self.n:
                if self.text[self.pos] == "\\" and self.pos + 1 < self.n:
                    self.pos += 2
                    continue
                if self.text[self.pos] == "[":
                    self.pos = _scan_bracket_sub(self.text, self.pos, "<expr>", 1)
                    continue
                if self.text[self.pos] == '"':
                    raw_s = self.text[start_s:self.pos]
                    self.pos += 1
                    if self.interp is not None:
                        return self.interp._substitute_string(raw_s)
                    return raw_s
                self.pos += 1
            raise TclRuntimeError("Unterminated string in expr.", code="TCL-022")

        if ch == "[":
            end_b = _scan_bracket_sub(self.text, self.pos, "<expr>", 1)
            sub = self.text[self.pos + 1 : end_b - 1]
            self.pos = end_b
            if self.interp is None:
                raise TclRuntimeError("Command substitution inside standalone expr requires interpreter.", code="TCL-022")
            res = self.interp.eval(sub)
            num = _parse_expr_number(res)
            return num if num is not None else res

        if ch == "$":
            if self.interp is None:
                raise TclRuntimeError("Variable substitution inside standalone expr requires interpreter.", code="TCL-022")
            val, new_pos = self.interp._read_var_ref(self.text, self.pos)
            self.pos = new_pos
            num = _parse_expr_number(val)
            return num if num is not None else val

        # Number literal
        m_num = re.match(
            r"(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+|(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)",
            self.text[self.pos :],
        )
        if m_num:
            raw_num = m_num.group(0)
            self.pos += len(raw_num)
            parsed = _parse_expr_number(raw_num)
            if parsed is not None:
                return parsed

        # Math function call or boolean literal
        m_id = re.match(r"[A-Za-z_][A-Za-z0-9_]*", self.text[self.pos :])
        if m_id:
            ident = m_id.group(0)
            self.pos += len(ident)
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "(":
                self.pos += 1
                args: list[Any] = []
                if not self._match_str(")"):
                    while True:
                        args.append(self._parse_ternary())
                        if self._match_str(","):
                            continue
                        if self._match_str(")"):
                            break
                        raise TclRuntimeError(
                            f"Expected ',' or ')' in '{ident}(...)' expr call.",
                            code="TCL-022",
                        )
                return self._call_math_fn(ident, args)
            low = ident.lower()
            if low in ("true", "yes", "on"):
                return 1
            if low in ("false", "no", "off"):
                return 0
            return ident

        raise TclRuntimeError(
            f"Unexpected character '{ch}' in expr '{self.text}'.",
            code="TCL-022",
        )

    @staticmethod
    def _call_math_fn(name: str, args: Sequence[Any]) -> int | float:
        fname = name.lower()
        nums = [_expr_num_or_raise(a) for a in args]
        if fname in ("int", "entier", "wide"):
            return int(nums[0])
        if fname == "double":
            return float(nums[0])
        if fname == "bool":
            return 1 if _coerce_tcl_bool(args[0]) else 0
        if fname == "abs":
            return abs(nums[0])
        if fname == "min":
            return min(nums)
        if fname == "max":
            return max(nums)
        if fname == "round":
            return round(nums[0])
        if fname == "ceil":
            return float(math.ceil(nums[0]))
        if fname == "floor":
            return float(math.floor(nums[0]))
        if fname == "sqrt":
            return math.sqrt(float(nums[0]))
        if fname == "pow":
            return nums[0] ** nums[1]
        if fname == "sin":
            return math.sin(float(nums[0]))
        if fname == "cos":
            return math.cos(float(nums[0]))
        if fname == "tan":
            return math.tan(float(nums[0]))
        if fname == "log":
            return math.log(float(nums[0]))
        if fname == "log10":
            return math.log10(float(nums[0]))
        if fname == "exp":
            return math.exp(float(nums[0]))
        if fname == "rand":
            return random.random()
        raise TclRuntimeError(f"Unknown expr function '{name}'.", code="TCL-024")


def eval_tcl_expr(text: str, *, interpreter: TclInterpreter | None = None) -> Any:
    """Safely evaluate a Tcl ``expr`` expression string."""
    return _TclExprEvaluator(interpreter).evaluate(text)


# =============================================================================
# Call Frame, Builtins & Runtime Interpreter
# =============================================================================


@dataclass(slots=True)
class _ProcDef:
    name: str
    params: tuple[tuple[str, str | None], ...]  # (name, default_or_none)
    has_args: bool
    body: str


@dataclass(slots=True)
class _CallFrame:
    vars: dict[str, Any] = field(default_factory=dict)
    upvar_aliases: dict[str, tuple[_CallFrame, str]] = field(default_factory=dict)


class TclInterpreter:
    """Tessent-compatible Tcl runtime executing `.do` / `.dofile` scripts cleanly."""

    def __init__(
        self,
        *,
        session: TessentSession | None = None,
        unknown_handler: Callable[[list[str]], Any] | None = None,
        options: TclShellOptions | None = None,
    ) -> None:
        self.session = session
        self.unknown_handler = unknown_handler
        self.options = options or TclShellOptions()
        self.global_frame = _CallFrame()
        self.frames: list[_CallFrame] = [self.global_frame]
        self.procs: dict[str, _ProcDef] = {}
        self.commands: dict[str, Callable[[list[str]], Any]] = {}
        self.stdout_buffer: list[str] = []
        self._source_stack: list[Path] = []
        self._redirect_capture: list[str] | None = None

        # Seed env array backed cleanly onto a dict mirror of os.environ
        self.global_frame.vars["env"] = dict(os.environ)
        self._register_builtins()

    # ------------------------------------------------------------------
    # Command Registration & Execution
    # ------------------------------------------------------------------

    def register_command(self, name: str, fn: Callable[[list[str]], Any]) -> None:
        self.commands[name] = fn

    def eval(self, script: str, *, filename: str = "<tcl>", base_line: int = 1) -> str:
        """Execute a multi-line Tcl script and return the value of its final command."""
        parsed = parse_tcl_script(
            script,
            filename=filename,
            legacy_dofile_comments=self.options.legacy_dofile_comments,
            base_line=base_line,
        )
        result = ""
        for cmd in parsed:
            result = self._exec_command(cmd)
        return result

    def eval_file(self, path: str | Path) -> str:
        """Execute a Tcl/Tessent ``.do`` file resolving nested ``source`` paths."""
        p = Path(path)
        if not p.is_file():
            raise TclRuntimeError(f"Tcl script file not found: {p}", code="TCL-404")
        resolved = p.resolve()
        self._source_stack.append(resolved)
        try:
            content = resolved.read_text(encoding="utf-8")
            return self.eval(content, filename=str(resolved))
        finally:
            self._source_stack.pop()

    def _emit_output(self, text: str, *, newline: bool = True) -> None:
        line_txt = f"{text}\n" if newline else text
        if self._redirect_capture is not None:
            self._redirect_capture.append(line_txt)
            return
        self.stdout_buffer.append(line_txt)
        if self.session is not None:
            self.session.transcript.log_raw(text)

    def _exec_command(self, cmd: _ParsedCommand) -> str:
        argv: list[str] = []
        for word in cmd.words:
            val = self._eval_word(word)
            if word.expand:
                argv.extend(parse_tcl_list(val))
            else:
                argv.append(val)
        if not argv:
            return ""

        redir_path: Path | None = None
        prev_capture = self._redirect_capture
        if cmd.redirect_mode is not None and cmd.redirect_target is not None:
            redir_path = Path(self._eval_word(cmd.redirect_target))
            self._redirect_capture = []

        try:
            if self.session is not None and len(self.frames) == 1:
                self.session.record_command(format_tcl_list(argv))
            res = self._invoke_argv(argv, span=cmd.span)
            out_str = "" if res is None else str(res)
            if redir_path is not None:
                assert self._redirect_capture is not None
                captured = "".join(self._redirect_capture)
                if not captured and out_str:
                    captured = out_str if out_str.endswith("\n") else f"{out_str}\n"
                redir_path.parent.mkdir(parents=True, exist_ok=True)
                mode = "a" if cmd.redirect_mode == ">>" else "w"
                with redir_path.open(mode, encoding="utf-8") as fh:
                    fh.write(captured)
                return ""
            return out_str
        finally:
            self._redirect_capture = prev_capture

    def _invoke_argv(self, argv: list[str], *, span: SourceSpan | None = None) -> Any:
        cmd_name = argv[0]
        if cmd_name in self.commands:
            return self.commands[cmd_name](argv[1:])
        if cmd_name in self.procs:
            return self._call_proc(self.procs[cmd_name], argv[1:], span=span)
        if self.unknown_handler is not None:
            return self.unknown_handler(argv)
        raise TclRuntimeError(
            f"invalid command name '{cmd_name}'.",
            code="TCL-002",
            span=span,
        )

    # ------------------------------------------------------------------
    # Word & Variable Substitutions
    # ------------------------------------------------------------------

    def _eval_word(self, word: _ParsedWord) -> str:
        if word.quote_kind == "brace":
            return word.text
        return self._substitute_string(word.text)

    def _substitute_string(self, raw: str) -> str:
        n = len(raw)
        i = 0
        out: list[str] = []
        while i < n:
            ch = raw[i]
            if ch == "\\" and i + 1 < n:
                out.append(_unescape_char(raw, i + 1))
                i += _escape_step(raw, i + 1)
                continue
            if ch == "[":
                end_b = _scan_bracket_sub(raw, i, "<tcl>", 1)
                sub_script = raw[i + 1 : end_b - 1]
                out.append(self.eval(sub_script))
                i = end_b
                continue
            if ch == "$":
                val, new_i = self._read_var_ref(raw, i)
                out.append(val)
                i = new_i
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    def _read_var_ref(self, text: str, start: int) -> tuple[str, int]:
        n = len(text)
        if start + 1 >= n:
            return "$", start + 1

        if text[start + 1] == "{":
            end = text.find("}", start + 2)
            if end < 0:
                raise TclRuntimeError("Missing close-brace '}' in variable reference.", code="TCL-014")
            full_name = text[start + 2 : end]
            return self.get_var(full_name), end + 1

        i = start + 1
        while i < n and _IDENT_CHAR_RE.match(text[i]):
            i += 1
        if i == start + 1:
            return "$", start + 1
        base = text[start + 1 : i]
        # Handle array subscript $arr(key)
        if i < n and text[i] == "(":
            close = text.find(")", i + 1)
            if close >= 0:
                idx_raw = text[i + 1 : close]
                idx_eval = self._substitute_string(idx_raw)
                return self.get_var(f"{base}({idx_eval})"), close + 1
        return self.get_var(base), i

    def _resolve_var_target(self, name: str) -> tuple[_CallFrame, str, str | None]:
        """Resolve variable ``name`` (or ``arr(elem)``) honoring ``upvar``/``global`` aliases."""
        arr_name: str | None = None
        arr_key: str | None = None
        m = re.fullmatch(r"(.+?)\((.*)\)", name, re.DOTALL)
        if m:
            arr_name, arr_key = m.group(1), m.group(2)
        target_name = arr_name if arr_name is not None else name

        frame = self.frames[-1]
        if target_name.startswith("::"):
            frame = self.global_frame
            target_name = target_name[2:]
        else:
            seen: set[int] = set()
            while target_name in frame.upvar_aliases and id(frame) not in seen:
                seen.add(id(frame))
                frame, target_name = frame.upvar_aliases[target_name]
        return frame, target_name, arr_key

    def get_var(self, name: str) -> str:
        frame, base, key = self._resolve_var_target(name)
        if key is None:
            if base not in frame.vars:
                raise TclRuntimeError(f"can't read '{name}': no such variable", code="TCL-030")
            val = frame.vars[base]
            if isinstance(val, dict):
                raise TclRuntimeError(f"can't read '{name}': variable is array", code="TCL-031")
            return str(val)
        arr = frame.vars.get(base)
        if not isinstance(arr, dict) or key not in arr:
            raise TclRuntimeError(f"can't read '{name}': no such element in array", code="TCL-032")
        return str(arr[key])

    def set_var(self, name: str, value: Any) -> str:
        frame, base, key = self._resolve_var_target(name)
        sval = _fmt_tcl_value(value) if isinstance(value, (int, float, bool)) else str(value)
        if key is None:
            existing = frame.vars.get(base)
            if isinstance(existing, dict):
                raise TclRuntimeError(f"can't set '{name}': variable is array", code="TCL-031")
            frame.vars[base] = sval
            return sval
        arr = frame.vars.get(base)
        if arr is None:
            arr = {}
            frame.vars[base] = arr
        elif not isinstance(arr, dict):
            raise TclRuntimeError(f"can't set '{name}': variable isn't array", code="TCL-031")
        arr[key] = sval
        return sval

    def var_exists(self, name: str) -> bool:
        frame, base, key = self._resolve_var_target(name)
        if key is None:
            return base in frame.vars
        arr = frame.vars.get(base)
        return isinstance(arr, dict) and key in arr

    def _call_proc(
        self,
        proc: _ProcDef,
        args: list[str],
        *,
        span: SourceSpan | None = None,
    ) -> str:
        local = _CallFrame()
        n_given = len(args)
        required_cnt = sum(1 for _, df in proc.params if df is None)
        if n_given < required_cnt:
            raise TclRuntimeError(
                f"wrong # args: should be '{proc.name} ...'",
                code="TCL-040",
                span=span,
            )
        if not proc.has_args and n_given > len(proc.params):
            raise TclRuntimeError(
                f"wrong # args: too many arguments for '{proc.name}'",
                code="TCL-040",
                span=span,
            )

        idx = 0
        for pname, default_val in proc.params:
            if idx < n_given:
                local.vars[pname] = args[idx]
                idx += 1
            else:
                assert default_val is not None
                local.vars[pname] = default_val
        if proc.has_args:
            local.vars["args"] = format_tcl_list(args[idx:])

        self.frames.append(local)
        try:
            return self.eval(proc.body, filename=f"proc:{proc.name}")
        except _TclReturn as ret:
            return ret.value
        except _TclBreak as exc:
            raise TclRuntimeError("invoked 'break' outside of a loop", code="TCL-041") from exc
        except _TclContinue as exc:
            raise TclRuntimeError("invoked 'continue' outside of a loop", code="TCL-041") from exc
        finally:
            self.frames.pop()

    # ------------------------------------------------------------------
    # Built-in Tcl Commands
    # ------------------------------------------------------------------

    def _register_builtins(self) -> None:
        self.register_command("set", self._cmd_set)
        self.register_command("unset", self._cmd_unset)
        self.register_command("incr", self._cmd_incr)
        self.register_command("append", self._cmd_append)
        self.register_command("global", self._cmd_global)
        self.register_command("upvar", self._cmd_upvar)
        self.register_command("array", self._cmd_array)
        self.register_command("info", self._cmd_info)

        self.register_command("proc", self._cmd_proc)
        self.register_command("return", self._cmd_return)
        self.register_command("break", self._cmd_break)
        self.register_command("continue", self._cmd_continue)

        self.register_command("if", self._cmd_if)
        self.register_command("foreach", self._cmd_foreach)
        self.register_command("for", self._cmd_for)
        self.register_command("while", self._cmd_while)
        self.register_command("switch", self._cmd_switch)

        self.register_command("expr", self._cmd_expr)
        self.register_command("format", self._cmd_format)

        self.register_command("list", self._cmd_list)
        self.register_command("lindex", self._cmd_lindex)
        self.register_command("llength", self._cmd_llength)
        self.register_command("lappend", self._cmd_lappend)
        self.register_command("lrange", self._cmd_lrange)
        self.register_command("linsert", self._cmd_linsert)
        self.register_command("lreplace", self._cmd_lreplace)
        self.register_command("lsort", self._cmd_lsort)
        self.register_command("lsearch", self._cmd_lsearch)
        self.register_command("split", self._cmd_split)
        self.register_command("join", self._cmd_join)
        self.register_command("concat", self._cmd_concat)

        self.register_command("string", self._cmd_string)
        self.register_command("regexp", self._cmd_regexp)
        self.register_command("regsub", self._cmd_regsub)

        self.register_command("glob", self._cmd_glob)
        self.register_command("file", self._cmd_file)
        self.register_command("catch", self._cmd_catch)
        self.register_command("error", self._cmd_error)
        self.register_command("eval", self._cmd_eval)
        self.register_command("uplevel", self._cmd_uplevel)
        self.register_command("source", self._cmd_source)
        self.register_command("puts", self._cmd_puts)
        self.register_command("echo", self._cmd_echo)
        self.register_command("pwd", lambda args: str(Path.cwd()))
        self.register_command("setenv", self._cmd_setenv)
        self.register_command("unsetenv", self._cmd_unsetenv)
        self.register_command("printenv", self._cmd_printenv)
        self.register_command("set_tcl_shell_options", self._cmd_set_tcl_shell_options)

    # --- Variables, Arrays & Info ---

    def _cmd_set(self, args: list[str]) -> str:
        if len(args) == 1:
            return self.get_var(args[0])
        if len(args) == 2:
            return self.set_var(args[0], args[1])
        raise TclRuntimeError("wrong # args: should be 'set varName ?newValue?'", code="TCL-040")

    def _cmd_unset(self, args: list[str]) -> str:
        nocomplain = False
        idx = 0
        while idx < len(args) and args[idx].startswith("-"):
            if args[idx] == "-nocomplain":
                nocomplain = True
                idx += 1
            elif args[idx] == "--":
                idx += 1
                break
            else:
                break
        for name in args[idx:]:
            frame, base, key = self._resolve_var_target(name)
            if key is None:
                if base not in frame.vars:
                    if not nocomplain:
                        raise TclRuntimeError(f"can't unset '{name}': no such variable", code="TCL-030")
                else:
                    del frame.vars[base]
            else:
                arr = frame.vars.get(base)
                if not isinstance(arr, dict) or key not in arr:
                    if not nocomplain:
                        raise TclRuntimeError(f"can't unset '{name}': no such element", code="TCL-032")
                else:
                    del arr[key]
        return ""

    def _cmd_incr(self, args: list[str]) -> str:
        if not (1 <= len(args) <= 2):
            raise TclRuntimeError("wrong # args: should be 'incr varName ?increment?'", code="TCL-040")
        step = int(args[1], 0) if len(args) == 2 else 1
        cur = int(self.get_var(args[0]), 0) if self.var_exists(args[0]) else 0
        return self.set_var(args[0], str(cur + step))

    def _cmd_append(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'append varName ?value ...?'", code="TCL-040")
        cur = self.get_var(args[0]) if self.var_exists(args[0]) else ""
        return self.set_var(args[0], cur + "".join(args[1:]))

    def _cmd_global(self, args: list[str]) -> str:
        if len(self.frames) > 1:
            cur = self.frames[-1]
            for name in args:
                cur.upvar_aliases[name] = (self.global_frame, name)
        return ""

    def _cmd_upvar(self, args: list[str]) -> str:
        if len(args) < 2:
            raise TclRuntimeError("wrong # args: should be 'upvar ?level? otherVar myVar ...'", code="TCL-040")
        idx = 0
        level_str = args[0]
        target_frame: _CallFrame
        if level_str.startswith("#"):
            lvl = int(level_str[1:])
            target_frame = self.frames[max(0, min(lvl, len(self.frames) - 1))]
            idx = 1
        elif level_str.isdigit():
            lvl = int(level_str)
            pos = max(0, len(self.frames) - 1 - lvl)
            target_frame = self.frames[pos]
            idx = 1
        else:
            pos = max(0, len(self.frames) - 2)
            target_frame = self.frames[pos]

        pairs = args[idx:]
        if len(pairs) % 2 != 0:
            raise TclRuntimeError("upvar requires pairs of otherVar myVar.", code="TCL-040")
        cur = self.frames[-1]
        for j in range(0, len(pairs), 2):
            other_v, my_v = pairs[j], pairs[j + 1]
            cur.upvar_aliases[my_v] = (target_frame, other_v)
        return ""

    def _cmd_array(self, args: list[str]) -> str:
        if len(args) < 2:
            raise TclRuntimeError("wrong # args: should be 'array option arrayName ?arg ...?'", code="TCL-040")
        sub, arr_name = args[0], args[1]
        frame, base, key = self._resolve_var_target(arr_name)
        if key is not None:
            raise TclRuntimeError(f"'{arr_name}' is an array element, not an array.", code="TCL-031")
        arr = frame.vars.get(base)

        if sub == "exists":
            return "1" if isinstance(arr, dict) else "0"
        if sub == "set":
            if len(args) != 3:
                raise TclRuntimeError("wrong # args: should be 'array set arrayName list'", code="TCL-040")
            elems = parse_tcl_list(args[2])
            if len(elems) % 2 != 0:
                raise TclRuntimeError("list must have an even number of elements", code="TCL-033")
            if arr is None:
                arr = {}
                frame.vars[base] = arr
            elif not isinstance(arr, dict):
                raise TclRuntimeError(f"can't array set '{arr_name}': variable is scalar", code="TCL-031")
            for k, v in zip(elems[::2], elems[1::2]):
                arr[k] = v
            return ""
        if sub == "get":
            if not isinstance(arr, dict):
                return ""
            pat = args[2] if len(args) >= 3 else "*"
            flat: list[str] = []
            for k, v in arr.items():
                if fnmatchcase(k, pat):
                    flat.extend((k, str(v)))
            return format_tcl_list(flat)
        if sub == "names":
            if not isinstance(arr, dict):
                return ""
            pat = args[2] if len(args) >= 3 else "*"
            return format_tcl_list([k for k in arr if fnmatchcase(k, pat)])
        if sub == "size":
            return str(len(arr)) if isinstance(arr, dict) else "0"
        if sub == "unset":
            if isinstance(arr, dict):
                if len(args) >= 3:
                    pat = args[2]
                    for k in [k for k in arr if fnmatchcase(k, pat)]:
                        del arr[k]
                else:
                    del frame.vars[base]
            return ""
        raise TclRuntimeError(f"Unsupported array subcommand '{sub}'.", code="TCL-042")

    def _cmd_info(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'info option ?arg ...?'", code="TCL-040")
        sub = args[0]
        if sub == "exists":
            return "1" if (len(args) == 2 and self.var_exists(args[1])) else "0"
        if sub == "procs":
            pat = args[1] if len(args) >= 2 else "*"
            return format_tcl_list([p for p in self.procs if fnmatchcase(p, pat)])
        if sub == "commands":
            pat = args[1] if len(args) >= 2 else "*"
            all_cmds = sorted(set(self.commands) | set(self.procs))
            return format_tcl_list([c for c in all_cmds if fnmatchcase(c, pat)])
        if sub == "globals":
            pat = args[1] if len(args) >= 2 else "*"
            return format_tcl_list([v for v in self.global_frame.vars if fnmatchcase(v, pat)])
        if sub == "locals":
            pat = args[1] if len(args) >= 2 else "*"
            return format_tcl_list([v for v in self.frames[-1].vars if fnmatchcase(v, pat)])
        raise TclRuntimeError(f"Unsupported info subcommand '{sub}'.", code="TCL-042")

    # --- Procs & Control Flow ---

    def _cmd_proc(self, args: list[str]) -> str:
        if len(args) != 3:
            raise TclRuntimeError("wrong # args: should be 'proc name args body'", code="TCL-040")
        name, arg_spec, body = args
        raw_params = parse_tcl_list(arg_spec)
        params: list[tuple[str, str | None]] = []
        has_args = False
        for p_idx, item in enumerate(raw_params):
            parts = parse_tcl_list(item)
            pname = parts[0]
            if pname == "args" and p_idx == len(raw_params) - 1:
                has_args = True
                break
            default = parts[1] if len(parts) > 1 else None
            params.append((pname, default))
        self.procs[name] = _ProcDef(name=name, params=tuple(params), has_args=has_args, body=body)
        return ""

    def _cmd_return(self, args: list[str]) -> str:
        val = args[-1] if args else ""
        if len(args) >= 2 and args[0] == "-code":
            val = args[2] if len(args) >= 3 else ""
        raise _TclReturn(val)

    def _cmd_break(self, args: list[str]) -> str:
        raise _TclBreak()

    def _cmd_continue(self, args: list[str]) -> str:
        raise _TclContinue()

    def _eval_cond(self, expr_text: str) -> bool:
        val = eval_tcl_expr(expr_text, interpreter=self)
        return _coerce_tcl_bool(val)

    def _cmd_if(self, args: list[str]) -> str:
        i = 0
        n = len(args)
        while i < n:
            if args[i] == "else":
                i += 1
                if i >= n:
                    raise TclRuntimeError("wrong # args: missing body after 'else'", code="TCL-040")
                return self.eval(args[i])
            if args[i] == "elseif":
                i += 1
            if i >= n:
                raise TclRuntimeError("wrong # args: missing condition in 'if'", code="TCL-040")
            cond_expr = args[i]
            i += 1
            if i < n and args[i] == "then":
                i += 1
            if i >= n:
                raise TclRuntimeError("wrong # args: missing body in 'if'", code="TCL-040")
            body = args[i]
            i += 1
            if self._eval_cond(cond_expr):
                return self.eval(body)
        return ""

    def _cmd_foreach(self, args: list[str]) -> str:
        if len(args) < 3 or (len(args) - 1) % 2 != 0:
            raise TclRuntimeError("wrong # args: should be 'foreach varList list ?varList list ...? body'", code="TCL-040")
        body = args[-1]
        pairs: list[tuple[list[str], list[str]]] = []
        max_iters = 0
        for i in range(0, len(args) - 1, 2):
            vlist = parse_tcl_list(args[i])
            data = parse_tcl_list(args[i + 1])
            step = max(1, len(vlist))
            n_iters = (len(data) + step - 1) // step
            max_iters = max(max_iters, n_iters)
            pairs.append((vlist, data))

        for it in range(max_iters):
            for vlist, data in pairs:
                step = len(vlist)
                base = it * step
                for off, vname in enumerate(vlist):
                    val = data[base + off] if base + off < len(data) else ""
                    self.set_var(vname, val)
            try:
                self.eval(body)
            except _TclContinue:
                continue
            except _TclBreak:
                break
        return ""

    def run_foreach(self, var_name: str, values: Sequence[str], body: str) -> str:
        """Iterate ``var_name`` over ``values``, evaluating ``body`` with break/continue."""
        for val in values:
            self.set_var(var_name, val)
            try:
                self.eval(body)
            except _TclContinue:
                continue
            except _TclBreak:
                break
        return ""

    def _cmd_for(self, args: list[str]) -> str:
        if len(args) != 4:
            raise TclRuntimeError("wrong # args: should be 'for start test next body'", code="TCL-040")
        start, test, nxt, body = args
        self.eval(start)
        while self._eval_cond(test):
            try:
                self.eval(body)
            except _TclContinue:
                pass
            except _TclBreak:
                break
            self.eval(nxt)
        return ""

    def _cmd_while(self, args: list[str]) -> str:
        if len(args) != 2:
            raise TclRuntimeError("wrong # args: should be 'while test body'", code="TCL-040")
        test, body = args
        while self._eval_cond(test):
            try:
                self.eval(body)
            except _TclContinue:
                continue
            except _TclBreak:
                break
        return ""

    def _cmd_switch(self, args: list[str]) -> str:
        mode = "exact"
        i = 0
        while i < len(args) and args[i].startswith("-"):
            opt = args[i]
            if opt == "-exact":
                mode = "exact"
            elif opt == "-glob":
                mode = "glob"
            elif opt == "-regexp":
                mode = "regexp"
            elif opt == "--":
                i += 1
                break
            else:
                raise TclRuntimeError(f"bad option '{opt}' in switch", code="TCL-042")
            i += 1

        if len(args) - i < 2:
            raise TclRuntimeError("wrong # args: should be 'switch ?switches? string pattern body ...'", code="TCL-040")
        target = args[i]
        rest = args[i + 1 :]
        if len(rest) == 1:
            pairs_raw = parse_tcl_list(rest[0])
        else:
            pairs_raw = rest
        if len(pairs_raw) % 2 != 0:
            raise TclRuntimeError("extra switch pattern with no body", code="TCL-043")

        matched_idx: int | None = None
        for idx in range(0, len(pairs_raw), 2):
            pat = pairs_raw[idx]
            if pat == "default" and idx == len(pairs_raw) - 2:
                matched_idx = idx
                break
            if mode == "exact" and target == pat:
                matched_idx = idx
                break
            if mode == "glob" and fnmatchcase(target, pat):
                matched_idx = idx
                break
            if mode == "regexp" and re.search(pat, target):
                matched_idx = idx
                break
        if matched_idx is None:
            return ""
        # Handle '-' fallthrough body convention
        while matched_idx + 1 < len(pairs_raw) and pairs_raw[matched_idx + 1] == "-":
            matched_idx += 2
        if matched_idx + 1 >= len(pairs_raw):
            return ""
        return self.eval(pairs_raw[matched_idx + 1])

    # --- Expressions & Formatting ---

    def _cmd_expr(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'expr arg ?arg ...?'", code="TCL-040")
        joined = " ".join(args)
        return _fmt_tcl_value(eval_tcl_expr(joined, interpreter=self))

    def _cmd_format(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'format formatString ?arg ...?'", code="TCL-040")
        fmt_str = args[0]
        vals = args[1:]
        v_idx = 0
        out: list[str] = []
        pos = 0
        for m in _PRINTF_SPEC_RE.finditer(fmt_str):
            out.append(fmt_str[pos : m.start()])
            pos = m.end()
            pos_arg, flags, width_s, prec_s, _len_mod, conv = m.groups()
            if conv == "%":
                out.append("%")
                continue
            width: int | None = None
            if width_s == "*":
                width = int(vals[v_idx], 0)
                v_idx += 1
            elif width_s:
                width = int(width_s)
            prec: int | None = None
            if prec_s == "*":
                prec = int(vals[v_idx], 0)
                v_idx += 1
            elif prec_s:
                prec = int(prec_s)
            if pos_arg:
                arg = vals[int(pos_arg) - 1]
            else:
                if v_idx >= len(vals):
                    raise TclRuntimeError("not enough arguments for all format specifiers", code="TCL-040")
                arg = vals[v_idx]
                v_idx += 1

            py_fmt = f"{flags}{width or ''}{f'.{prec}' if prec is not None else ''}"
            if conv in ("d", "i", "u"):
                num = int(float(arg)) if isinstance(arg, str) and "." in arg else int(str(arg), 0)
                out.append(format(num, f"{py_fmt}d"))
            elif conv in ("x", "X", "o"):
                num = int(str(arg), 0)
                out.append(format(num, f"{py_fmt}{conv}"))
            elif conv in ("f", "F", "e", "E", "g", "G"):
                num_f = float(_expr_num_or_raise(arg))
                out.append(format(num_f, f"{py_fmt}{conv}"))
            elif conv == "c":
                out.append(chr(int(str(arg), 0)))
            else:
                sval = str(arg)
                if prec is not None:
                    sval = sval[:prec]
                if width is not None:
                    sval = sval.ljust(width) if "-" in flags else sval.rjust(width)
                out.append(sval)
        out.append(fmt_str[pos:])
        return "".join(out)

    # --- List Operations ---

    @staticmethod
    def _resolve_list_index(idx_str: str, length: int) -> int:
        if idx_str == "end":
            return length - 1
        m = re.fullmatch(r"end([+-]\d+)", idx_str)
        if m:
            return (length - 1) + int(m.group(1))
        return int(idx_str, 0)

    def _cmd_list(self, args: list[str]) -> str:
        return format_tcl_list(args)

    def _cmd_lindex(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'lindex list ?index ...?'", code="TCL-040")
        cur: Any = args[0]
        indices = args[1:]
        if len(indices) == 1 and " " in indices[0]:
            indices = parse_tcl_list(indices[0])
        for idx_s in indices:
            lst = parse_tcl_list(cur)
            idx = self._resolve_list_index(idx_s, len(lst))
            if idx < 0 or idx >= len(lst):
                return ""
            cur = lst[idx]
        return str(cur)

    def _cmd_llength(self, args: list[str]) -> str:
        if len(args) != 1:
            raise TclRuntimeError("wrong # args: should be 'llength list'", code="TCL-040")
        return str(len(parse_tcl_list(args[0])))

    def _cmd_lappend(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'lappend varName ?value ...?'", code="TCL-040")
        cur = parse_tcl_list(self.get_var(args[0])) if self.var_exists(args[0]) else []
        cur.extend(args[1:])
        return self.set_var(args[0], format_tcl_list(cur))

    def _cmd_lrange(self, args: list[str]) -> str:
        if len(args) != 3:
            raise TclRuntimeError("wrong # args: should be 'lrange list first last'", code="TCL-040")
        lst = parse_tcl_list(args[0])
        lo = max(0, self._resolve_list_index(args[1], len(lst)))
        hi = min(len(lst) - 1, self._resolve_list_index(args[2], len(lst)))
        if lo > hi:
            return ""
        return format_tcl_list(lst[lo : hi + 1])

    def _cmd_linsert(self, args: list[str]) -> str:
        if len(args) < 3:
            raise TclRuntimeError("wrong # args: should be 'linsert list index element ...'", code="TCL-040")
        lst = parse_tcl_list(args[0])
        idx = self._resolve_list_index(args[1], len(lst))
        if args[1] == "end":
            idx = len(lst)
        idx = max(0, min(idx, len(lst)))
        return format_tcl_list([*lst[:idx], *args[2:], *lst[idx:]])

    def _cmd_lreplace(self, args: list[str]) -> str:
        if len(args) < 3:
            raise TclRuntimeError("wrong # args: should be 'lreplace list first last ?element ...?'", code="TCL-040")
        lst = parse_tcl_list(args[0])
        lo = max(0, self._resolve_list_index(args[1], len(lst)))
        hi = min(len(lst) - 1, self._resolve_list_index(args[2], len(lst)))
        if lo > hi:
            return format_tcl_list(lst)
        return format_tcl_list([*lst[:lo], *args[3:], *lst[hi + 1 :]])

    def _cmd_lsort(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'lsort ?options? list'", code="TCL-040")
        mode = "ascii"
        decreasing = False
        unique = False
        nocase = False
        for opt in args[:-1]:
            if opt == "-ascii":
                mode = "ascii"
            elif opt == "-integer":
                mode = "integer"
            elif opt == "-real":
                mode = "real"
            elif opt == "-increasing":
                decreasing = False
            elif opt == "-decreasing":
                decreasing = True
            elif opt == "-unique":
                unique = True
            elif opt == "-nocase":
                nocase = True
            else:
                raise TclRuntimeError(f"bad option '{opt}' in lsort", code="TCL-042")

        lst = parse_tcl_list(args[-1])
        if mode == "integer":
            key_fn: Callable[[str], Any] = lambda s: int(s, 0)
        elif mode == "real":
            key_fn = lambda s: float(s)
        else:
            key_fn = (lambda s: s.lower()) if nocase else (lambda s: s)
        sorted_lst = sorted(lst, key=key_fn, reverse=decreasing)
        if unique:
            deduped: list[str] = []
            seen_keys: set[Any] = set()
            for el in sorted_lst:
                k = key_fn(el)
                if k not in seen_keys:
                    seen_keys.add(k)
                    deduped.append(el)
            sorted_lst = deduped
        return format_tcl_list(sorted_lst)

    def _cmd_lsearch(self, args: list[str]) -> str:
        if len(args) < 2:
            raise TclRuntimeError("wrong # args: should be 'lsearch ?options? list pattern'", code="TCL-040")
        mode = "glob"
        ret_all = False
        inline = False
        nocase = False
        for opt in args[:-2]:
            if opt == "-exact":
                mode = "exact"
            elif opt == "-glob":
                mode = "glob"
            elif opt == "-regexp":
                mode = "regexp"
            elif opt == "-all":
                ret_all = True
            elif opt == "-inline":
                inline = True
            elif opt == "-nocase":
                nocase = True
        lst = parse_tcl_list(args[-2])
        pat = args[-1]

        def hits(el: str) -> bool:
            a, b = (el.lower(), pat.lower()) if nocase else (el, pat)
            if mode == "exact":
                return a == b
            if mode == "regexp":
                return bool(re.search(b, a))
            return fnmatchcase(a, b)

        matches = [(i, el) for i, el in enumerate(lst) if hits(el)]
        if ret_all:
            return format_tcl_list([el if inline else str(i) for i, el in matches])
        if not matches:
            return "" if inline else "-1"
        return matches[0][1] if inline else str(matches[0][0])

    def _cmd_split(self, args: list[str]) -> str:
        if not (1 <= len(args) <= 2):
            raise TclRuntimeError("wrong # args: should be 'split string ?splitChars?'", code="TCL-040")
        s = args[0]
        if len(args) == 1:
            sep_chars = " \t\n\r\v\f"
        else:
            sep_chars = args[1]
        if sep_chars == "":
            return format_tcl_list(list(s))
        if s == "":
            return ""
        pat = "[" + re.escape(sep_chars) + "]"
        return format_tcl_list(re.split(pat, s))

    def _cmd_join(self, args: list[str]) -> str:
        if not (1 <= len(args) <= 2):
            raise TclRuntimeError("wrong # args: should be 'join list ?joinString?'", code="TCL-040")
        sep = args[1] if len(args) == 2 else " "
        return sep.join(parse_tcl_list(args[0]))

    def _cmd_concat(self, args: list[str]) -> str:
        elems: list[str] = []
        for a in args:
            elems.extend(parse_tcl_list(a))
        return format_tcl_list(elems)

    # --- Strings & Regex ---

    def _cmd_string(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'string subcommand ...'", code="TCL-040")
        sub = args[0]
        if sub == "length":
            return str(len(args[1]))
        if sub == "index":
            s, i_s = args[1], args[2]
            idx = self._resolve_list_index(i_s, len(s))
            return s[idx] if 0 <= idx < len(s) else ""
        if sub == "range":
            s, lo_s, hi_s = args[1], args[2], args[3]
            lo = max(0, self._resolve_list_index(lo_s, len(s)))
            hi = min(len(s) - 1, self._resolve_list_index(hi_s, len(s)))
            return s[lo : hi + 1] if lo <= hi else ""
        if sub == "equal":
            nocase = "-nocase" in args[1:-2]
            a, b = args[-2], args[-1]
            return "1" if ((a.lower() == b.lower()) if nocase else (a == b)) else "0"
        if sub == "compare":
            nocase = "-nocase" in args[1:-2]
            a, b = (args[-2].lower(), args[-1].lower()) if nocase else (args[-2], args[-1])
            return "-1" if a < b else ("1" if a > b else "0")
        if sub == "match":
            nocase = "-nocase" in args[1:-2]
            pat, tgt = args[-2], args[-1]
            ok = fnmatchcase(tgt.lower(), pat.lower()) if nocase else fnmatchcase(tgt, pat)
            return "1" if ok else "0"
        if sub == "tolower":
            return args[1].lower()
        if sub == "toupper":
            return args[1].upper()
        if sub == "trim":
            return args[1].strip(args[2] if len(args) >= 3 else None)
        if sub == "trimleft":
            return args[1].lstrip(args[2] if len(args) >= 3 else None)
        if sub == "trimright":
            return args[1].rstrip(args[2] if len(args) >= 3 else None)
        if sub == "first":
            start = int(args[3], 0) if len(args) >= 4 else 0
            return str(args[2].find(args[1], start))
        if sub == "last":
            return str(args[2].rfind(args[1]))
        if sub == "map":
            pairs = parse_tcl_list(args[-2])
            s = args[-1]
            for k, v in zip(pairs[::2], pairs[1::2]):
                s = s.replace(k, v)
            return s
        if sub == "replace":
            s = args[1]
            lo = max(0, self._resolve_list_index(args[2], len(s)))
            hi = min(len(s) - 1, self._resolve_list_index(args[3], len(s)))
            rep = args[4] if len(args) >= 5 else ""
            return s[:lo] + rep + s[hi + 1 :]
        raise TclRuntimeError(f"Unsupported string subcommand '{sub}'.", code="TCL-042")

    def _cmd_regexp(self, args: list[str]) -> str:
        flags = 0
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-nocase":
                flags |= re.IGNORECASE
            elif args[i] == "--":
                i += 1
                break
            i += 1
        pat, text = args[i], args[i + 1]
        m = re.search(pat, text, flags)
        if m is None:
            return "0"
        match_vars = args[i + 2 :]
        if match_vars:
            self.set_var(match_vars[0], m.group(0))
            for g_i, mv in enumerate(match_vars[1:], start=1):
                self.set_var(mv, m.group(g_i) or "")
        return "1"

    def _cmd_regsub(self, args: list[str]) -> str:
        flags = 0
        count = 1
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-all":
                count = 0
            elif args[i] == "-nocase":
                flags |= re.IGNORECASE
            elif args[i] == "--":
                i += 1
                break
            i += 1
        pat, text, sub = args[i], args[i + 1], args[i + 2]
        result, n_subs = re.subn(pat, sub, text, count=count, flags=flags)
        if len(args) > i + 3:
            self.set_var(args[i + 3], result)
            return str(n_subs)
        return result

    # --- Filesystem, Flow & Tessent Shell Options ---

    def _cmd_glob(self, args: list[str]) -> str:
        nocomplain = False
        directory: Path | None = None
        type_filter: str | None = None
        i = 0
        while i < len(args) and args[i].startswith("-"):
            opt = args[i]
            if opt == "-nocomplain":
                nocomplain = True
                i += 1
            elif opt == "-directory":
                directory = Path(args[i + 1])
                i += 2
            elif opt == "-types":
                type_filter = args[i + 1]
                i += 2
            elif opt == "--":
                i += 1
                break
            else:
                i += 1
        matches: list[str] = []
        for pat in args[i:]:
            full_pat = str(directory / pat) if directory is not None else pat
            for hit in sorted(py_glob.glob(full_pat)):
                p = Path(hit)
                if type_filter == "f" and not p.is_file():
                    continue
                if type_filter == "d" and not p.is_dir():
                    continue
                matches.append(hit)
        if not matches and not nocomplain:
            raise TclRuntimeError(f"no files matched glob pattern(s) {args[i:]}", code="TCL-050")
        return format_tcl_list(matches)

    def _cmd_file(self, args: list[str]) -> str:
        if len(args) < 2:
            raise TclRuntimeError("wrong # args: should be 'file option name ...'", code="TCL-040")
        sub, target = args[0], args[1]
        p = Path(target)
        if sub == "exists":
            return "1" if p.exists() else "0"
        if sub == "isfile":
            return "1" if p.is_file() else "0"
        if sub == "isdirectory":
            return "1" if p.is_dir() else "0"
        if sub == "dirname":
            return str(p.parent)
        if sub == "tail":
            return p.name
        if sub == "rootname":
            return str(p.with_suffix(""))
        if sub == "extension":
            return p.suffix
        if sub == "join":
            return str(Path(*args[1:]))
        if sub == "normalize":
            return str(p.resolve())
        if sub == "split":
            return format_tcl_list(p.parts)
        raise TclRuntimeError(f"Unsupported file subcommand '{sub}'.", code="TCL-042")

    def _cmd_catch(self, args: list[str]) -> str:
        if not (1 <= len(args) <= 2):
            raise TclRuntimeError("wrong # args: should be 'catch script ?resultVarName?'", code="TCL-040")
        try:
            res = self.eval(args[0])
            if len(args) == 2:
                self.set_var(args[1], res)
            return "0"
        except _TclReturn as r:
            if len(args) == 2:
                self.set_var(args[1], r.value)
            return "2"
        except _TclBreak:
            return "3"
        except _TclContinue:
            return "4"
        except Exception as exc:
            if len(args) == 2:
                msg = (
                    exc.message
                    if isinstance(exc, TclRuntimeError) and exc.code == "TCL-099"
                    else str(exc)
                )
                self.set_var(args[1], msg)
            return "1"

    def _cmd_error(self, args: list[str]) -> str:
        msg = args[0] if args else "error"
        raise TclRuntimeError(msg, code="TCL-099")

    def _cmd_eval(self, args: list[str]) -> str:
        return self.eval(" ".join(args))

    def _cmd_uplevel(self, args: list[str]) -> str:
        if not args:
            raise TclRuntimeError("wrong # args: should be 'uplevel ?level? command ?arg ...?'", code="TCL-040")
        idx = 0
        popped: list[_CallFrame] = []
        if args[0].startswith("#"):
            lvl = int(args[0][1:])
            while len(self.frames) - 1 > max(0, lvl):
                popped.append(self.frames.pop())
            idx = 1
        elif args[0].isdigit():
            lvl = int(args[0])
            for _ in range(min(lvl, len(self.frames) - 1)):
                popped.append(self.frames.pop())
            idx = 1
        else:
            if len(self.frames) > 1:
                popped.append(self.frames.pop())
        try:
            return self.eval(" ".join(args[idx:]))
        finally:
            while popped:
                self.frames.append(popped.pop())

    def _cmd_source(self, args: list[str]) -> str:
        if len(args) != 1:
            raise TclRuntimeError("wrong # args: should be 'source fileName'", code="TCL-040")
        p = Path(args[0])
        if not p.is_absolute() and not p.exists() and self._source_stack:
            cand = self._source_stack[-1].parent / p
            if cand.exists():
                p = cand
        return self.eval_file(p)

    def _cmd_puts(self, args: list[str]) -> str:
        nonewline = False
        idx = 0
        if idx < len(args) and args[idx] == "-nonewline":
            nonewline = True
            idx += 1
        if idx >= len(args):
            raise TclRuntimeError("wrong # args: should be 'puts ?-nonewline? ?channelId? string'", code="TCL-040")
        if len(args) - idx == 2 and args[idx] not in ("stdout", "stderr"):
            raise TclRuntimeError(f"Unknown channel '{args[idx]}'", code="TCL-051")
        msg = args[-1]
        self._emit_output(msg, newline=not nonewline)
        return ""

    def _cmd_echo(self, args: list[str]) -> str:
        msg = " ".join(args)
        self._emit_output(msg, newline=True)
        return msg

    def _cmd_setenv(self, args: list[str]) -> str:
        if len(args) != 2:
            raise TclRuntimeError("wrong # args: should be 'setenv name value'", code="TCL-040")
        name, val = args
        os.environ[name] = val
        self.set_var(f"env({name})", val)
        return val

    def _cmd_unsetenv(self, args: list[str]) -> str:
        for name in args:
            os.environ.pop(name, None)
            env_arr = self.global_frame.vars.get("env")
            if isinstance(env_arr, dict):
                env_arr.pop(name, None)
        return ""

    def _cmd_printenv(self, args: list[str]) -> str:
        env_arr = self.global_frame.vars.get("env", {})
        if args:
            lines = [f"{k}={env_arr.get(k, '')}" for k in args if k in env_arr]
        else:
            lines = [f"{k}={v}" for k, v in sorted(env_arr.items())]
        rendered = "\n".join(lines)
        if rendered:
            self._emit_output(rendered, newline=True)
        return rendered

    def _cmd_set_tcl_shell_options(self, args: list[str]) -> str:
        i = 0
        while i < len(args):
            opt = args[i]
            if opt in ("-minimum_command_typing", "-legacy_dofile_comments"):
                if i + 1 >= len(args):
                    raise TclRuntimeError(f"Missing value after '{opt}'.", code="TCL-040")
                flag = _coerce_tcl_bool(args[i + 1])
                if opt == "-minimum_command_typing":
                    self.options.minimum_command_typing = flag
                else:
                    self.options.legacy_dofile_comments = flag
                i += 2
            else:
                raise TclRuntimeError(
                    f"Unknown option '{opt}' for set_tcl_shell_options.",
                    code="TCL-042",
                )
        return ""


__all__ = [
    "TclInterpreter",
    "TclShellOptions",
    "eval_tcl_expr",
    "format_tcl_elem",
    "format_tcl_list",
    "parse_tcl_list",
    "parse_tcl_script",
]
