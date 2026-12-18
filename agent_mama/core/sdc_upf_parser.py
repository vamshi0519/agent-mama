"""SDC Timing Constraints Parser, Cone Mapper & Post-DFT Emitter (Stage E, Phase 32).

Milestone M040: Parses IEEE/Synopsys Design Constraints (``.sdc``), validates
clock and exception consistency, maps ``set_false_path`` / ``set_multicycle_path``
timing exceptions onto flattened ``FlatModel`` combinational cones, and exports
re-parseable post-DFT ``.sdc`` files.

Strictly **Layer 1**: depends solely on Python stdlib, Layer 0
(``agent_mama.errors``), and sibling Layer 1 modules (``models``,
``tcd_engine``). Must not import ``dft``, ``atpg``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import fnmatch
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from agent_mama.core.models import (
    DesignIR,
    FlatGate,
    FlatModel,
    GateType,
    PinDirection,
    Port,
    ScanMode,
)
from agent_mama.core.tcd_engine import TcdCoreDescription
from agent_mama.errors import ConstraintError, SourceSpan

_VALID_CASE_VALUES: frozenset[str] = frozenset({"0", "1", "rising", "rise", "falling", "fall", "zero", "one"})
_VALID_HANDLING_MODES: frozenset[str] = frozenset(
    {
        "mask_strobe",
        "apply",
        "ignore",
        "ignore_none",
        "ignore_false_paths",
        "ignore_multicycle_paths",
    }
)


# =============================================================================
# SDC Data Models
# =============================================================================


@dataclass(slots=True)
class SdcClockSpec:
    """SDC ``create_clock`` specification."""

    name: str
    period: float
    targets: tuple[str, ...] = ()
    waveform: tuple[float, ...] = ()
    is_virtual: bool = False
    add: bool = False
    comment: str | None = None

    def __post_init__(self) -> None:
        if not self.waveform:
            self.waveform = (0.0, round(self.period * 0.5, 6))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "period": self.period,
            "targets": list(self.targets),
            "waveform": list(self.waveform),
            "is_virtual": self.is_virtual,
            "add": self.add,
        }


@dataclass(slots=True)
class SdcGeneratedClockSpec:
    """SDC ``create_generated_clock`` specification."""

    name: str
    source: str
    targets: tuple[str, ...] = ()
    divide_by: int | None = None
    multiply_by: int | None = None
    edges: tuple[int, ...] = ()
    invert: bool = False
    master_clock: str | None = None
    add: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "targets": list(self.targets),
            "divide_by": self.divide_by,
            "multiply_by": self.multiply_by,
            "edges": list(self.edges),
            "invert": self.invert,
            "master_clock": self.master_clock,
            "add": self.add,
        }


@dataclass(frozen=True, slots=True)
class SdcCaseAnalysisSpec:
    """SDC ``set_case_analysis`` constant/clock constraint."""

    value: str
    targets: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "targets": list(self.targets)}


@dataclass(slots=True)
class SdcTimingException:
    """SDC ``set_false_path`` or ``set_multicycle_path`` timing exception."""

    kind: str  # "false_path" | "multicycle_path"
    from_specs: tuple[str, ...] = ()
    through_specs: tuple[tuple[str, ...], ...] = ()
    to_specs: tuple[str, ...] = ()
    cycles: int | None = None
    setup: bool = True
    hold: bool = False
    start: bool = False
    end: bool = False
    source: str = "sdc"  # "sdc" | "user" | "clock_group"
    exception_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "exception_id": self.exception_id,
            "kind": self.kind,
            "from_specs": list(self.from_specs),
            "through_specs": [list(t) for t in self.through_specs],
            "to_specs": list(self.to_specs),
            "cycles": self.cycles,
            "setup": self.setup,
            "hold": self.hold,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class MappedExceptionCone:
    """Flattened ``FlatModel`` circuit cone impacted by an SDC timing exception (M040)."""

    exception_id: str
    kind: str
    cycles: int | None
    start_gate_ids: tuple[int, ...]
    through_gate_ids: tuple[int, ...]
    end_gate_ids: tuple[int, ...]
    blocked_cone_gate_ids: tuple[int, ...]
    mask_strobe: bool = True
    resolved_paths_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "exception_id": self.exception_id,
            "kind": self.kind,
            "cycles": self.cycles,
            "start_gate_ids": list(self.start_gate_ids),
            "through_gate_ids": list(self.through_gate_ids),
            "end_gate_ids": list(self.end_gate_ids),
            "blocked_cone_gate_ids": list(self.blocked_cone_gate_ids),
            "mask_strobe": self.mask_strobe,
            "resolved_paths_count": self.resolved_paths_count,
        }


@dataclass(slots=True)
class SdcDocument:
    """Complete parsed or extracted SDC constraint set."""

    clocks: dict[str, SdcClockSpec] = field(default_factory=dict)
    generated_clocks: dict[str, SdcGeneratedClockSpec] = field(default_factory=dict)
    case_analyses: list[SdcCaseAnalysisSpec] = field(default_factory=list)
    false_paths: list[SdcTimingException] = field(default_factory=list)
    multicycle_paths: list[SdcTimingException] = field(default_factory=list)
    input_delays: list[dict[str, Any]] = field(default_factory=list)
    output_delays: list[dict[str, Any]] = field(default_factory=list)
    exceptions_handling: str = "mask_strobe"
    source_file: Path | None = None
    _next_id: int = 1

    def allocate_exception_id(self, prefix: str) -> str:
        eid = f"{prefix}_{self._next_id}"
        self._next_id += 1
        return eid


# =============================================================================
# Bracket-Aware SDC Tokenizer & Statement Splitter
# =============================================================================


def _split_sdc_statements(text: str, *, filename: str | None = None) -> list[tuple[int, str]]:
    """Split SDC text into logical ``(line_no, statement)`` entries handling ``\\``, quotes, ``{}``, and ``[]``."""
    # Join backslash line continuations first while tracking starting line numbers
    raw_lines = text.splitlines()
    joined_chunks: list[tuple[int, str]] = []
    buf: list[str] = []
    start_line = 1
    for lineno, line in enumerate(raw_lines, start=1):
        stripped_r = line.rstrip()
        if not buf:
            start_line = lineno
        if stripped_r.endswith("\\"):
            buf.append(stripped_r[:-1] + " ")
            continue
        buf.append(line)
        joined_chunks.append((start_line, "".join(buf)))
        buf = []
    if buf:
        joined_chunks.append((start_line, "".join(buf)))

    # Accumulate characters across multi-line { ... } or [ ... ] blocks
    statements: list[tuple[int, str]] = []
    cur: list[str] = []
    cur_line = 1
    brace_depth = 0
    bracket_depth = 0
    in_quote = False

    for lineno, chunk in joined_chunks:
        i = 0
        n = len(chunk)
        if not cur:
            cur_line = lineno
        while i < n:
            ch = chunk[i]
            if not cur and ch in " \t":
                i += 1
                continue
            if ch == "#" and not in_quote and brace_depth == 0 and bracket_depth == 0:
                if not cur or cur[-1] in (" ", "\t", "\n", ";"):
                    break
            if ch == "\\" and i + 1 < n and in_quote:
                cur.append(ch)
                cur.append(chunk[i + 1])
                i += 2
                continue
            if ch == '"' and brace_depth == 0:
                in_quote = not in_quote
                cur.append(ch)
                i += 1
                continue
            if not in_quote:
                if ch == "{":
                    brace_depth += 1
                elif ch == "}":
                    brace_depth -= 1
                    if brace_depth < 0:
                        raise ConstraintError(
                            "Unmatched '}' in SDC file.",
                            code="CONS-001",
                            span=SourceSpan(file=filename, line=lineno),
                        )
                elif ch == "[":
                    bracket_depth += 1
                elif ch == "]":
                    bracket_depth -= 1
                    if bracket_depth < 0:
                        raise ConstraintError(
                            "Unmatched ']' in SDC file.",
                            code="CONS-001",
                            span=SourceSpan(file=filename, line=lineno),
                        )
                elif ch == ";" and brace_depth == 0 and bracket_depth == 0:
                    stmt_text = "".join(cur).strip()
                    if stmt_text:
                        statements.append((cur_line, stmt_text))
                    cur = []
                    cur_line = lineno
                    i += 1
                    continue
            cur.append(ch)
            i += 1
        if cur:
            if brace_depth == 0 and bracket_depth == 0 and not in_quote:
                stmt_text = "".join(cur).strip()
                if stmt_text:
                    statements.append((cur_line, stmt_text))
                cur = []
            else:
                cur.append(" ")

    if brace_depth != 0 or bracket_depth != 0 or in_quote:
        raise ConstraintError(
            "Unterminated brace, bracket, or quote in SDC file.",
            code="CONS-001",
            span=SourceSpan(file=filename, line=cur_line),
        )
    if cur:
        stmt_text = "".join(cur).strip()
        if stmt_text:
            statements.append((cur_line, stmt_text))
    return statements


def _tokenize_sdc_words(stmt: str, *, line: int, filename: str | None = None) -> list[str]:
    """Tokenize one SDC statement keeping ``{...}``, ``[...]``, and ``\"...\"`` intact."""
    words: list[str] = []
    i = 0
    n = len(stmt)
    while i < n:
        while i < n and stmt[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        ch = stmt[i]
        if ch in "{[\"":
            open_ch = ch
            close_ch = {"{": "}", "[": "]", '"': '"'}[ch]
            depth = 1 if open_ch in "{[" else 0
            start = i
            i += 1
            in_q = open_ch == '"'
            while i < n:
                c = stmt[i]
                if c == "\\" and i + 1 < n:
                    i += 2
                    continue
                if open_ch == '"':
                    if c == '"':
                        i += 1
                        in_q = False
                        break
                else:
                    if c == '"' and open_ch == "[":
                        in_q = not in_q
                    elif not in_q:
                        if c == open_ch:
                            depth += 1
                        elif c == close_ch:
                            depth -= 1
                            if depth == 0:
                                i += 1
                                break
                i += 1
            words.append(stmt[start:i])
        else:
            start = i
            while i < n and stmt[i] not in " \t\r\n":
                i += 1
            words.append(stmt[start:i])
    return words


def _strip_outer_braces_or_quotes(tok: str) -> str:
    t = tok.strip()
    if len(t) >= 2 and ((t[0] == "{" and t[-1] == "}") or (t[0] == '"' and t[-1] == '"')):
        return t[1:-1].strip()
    return t


def _resolve_target_expr(tok: str, *, line: int = 0, filename: str | None = None) -> tuple[str, ...]:
    """Resolve SDC object-query tokens (``[get_ports ...]``, ``{a b}``, bare strings) into target names."""
    s = tok.strip()
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        sub_words = _tokenize_sdc_words(inner, line=line, filename=filename)
        if not sub_words:
            return ()
        cmd = sub_words[0].lower()
        if cmd in ("all_inputs", "all_outputs", "all_registers", "all_clocks"):
            return (cmd,)
        args: list[str] = []
        skip_next = False
        for sw in sub_words[1:]:
            if skip_next:
                skip_next = False
                continue
            if sw in ("-of_objects", "-filter"):
                skip_next = True
                continue
            if sw.startswith("-"):
                continue
            args.extend(_resolve_target_expr(sw, line=line, filename=filename))
        return tuple(args)

    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return ()
        parts = _tokenize_sdc_words(inner, line=line, filename=filename)
        out: list[str] = []
        for p in parts:
            out.extend(_resolve_target_expr(p, line=line, filename=filename))
        return tuple(out)

    val = _strip_outer_braces_or_quotes(s)
    return (val,) if val else ()


def _parse_float_token(raw: str, what: str, *, line: int, filename: str | None) -> float:
    try:
        return float(_strip_outer_braces_or_quotes(raw))
    except ValueError as exc:
        raise ConstraintError(
            f"Expected numeric value for {what}, got '{raw}'.",
            code="CONS-001",
            span=SourceSpan(file=filename, line=line),
        ) from exc


def _parse_int_token(raw: str, what: str, *, line: int, filename: str | None) -> int:
    try:
        return int(float(_strip_outer_braces_or_quotes(raw)))
    except ValueError as exc:
        raise ConstraintError(
            f"Expected integer value for {what}, got '{raw}'.",
            code="CONS-001",
            span=SourceSpan(file=filename, line=line),
        ) from exc


# =============================================================================
# SDC Parser
# =============================================================================


def parse_sdc_text(text: str, *, filename: str | None = None) -> SdcDocument:
    """Parse SDC constraint commands into an :class:`SdcDocument`."""
    doc = SdcDocument(source_file=Path(filename) if filename and filename != "<inline>" else None)
    for lineno, stmt in _split_sdc_statements(text, filename=filename):
        words = _tokenize_sdc_words(stmt, line=lineno, filename=filename)
        if not words:
            continue
        cmd = words[0].lower()
        rest = words[1:]

        if cmd == "create_clock":
            ck = _parse_create_clock(rest, line=lineno, filename=filename)
            doc.clocks[ck.name] = ck

        elif cmd == "create_generated_clock":
            gk = _parse_create_generated_clock(rest, line=lineno, filename=filename)
            doc.generated_clocks[gk.name] = gk

        elif cmd == "set_case_analysis":
            if len(rest) < 2:
                raise ConstraintError(
                    "set_case_analysis requires '<value> <targets>'.",
                    code="CONS-001",
                    span=SourceSpan(file=filename, line=lineno),
                )
            val = _strip_outer_braces_or_quotes(rest[0]).lower()
            if val not in _VALID_CASE_VALUES:
                raise ConstraintError(
                    f"Invalid set_case_analysis value '{val}'. Expected 0, 1, rising, or falling.",
                    code="CONS-002",
                    span=SourceSpan(file=filename, line=lineno),
                )
            targs: list[str] = []
            for r in rest[1:]:
                targs.extend(_resolve_target_expr(r, line=lineno, filename=filename))
            doc.case_analyses.append(SdcCaseAnalysisSpec(value=val, targets=tuple(targs)))

        elif cmd == "set_false_path":
            exc = _parse_path_exception("false_path", rest, line=lineno, filename=filename)
            exc.exception_id = doc.allocate_exception_id("fp")
            doc.false_paths.append(exc)

        elif cmd == "set_multicycle_path":
            exc = _parse_path_exception("multicycle_path", rest, line=lineno, filename=filename)
            exc.exception_id = doc.allocate_exception_id("mcp")
            doc.multicycle_paths.append(exc)

        elif cmd == "set_clock_groups":
            groups: list[tuple[str, ...]] = []
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == "-group" and i + 1 < len(rest):
                    groups.append(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                else:
                    i += 1
            for gi in range(len(groups)):
                for gj in range(len(groups)):
                    if gi == gj or not groups[gi] or not groups[gj]:
                        continue
                    fp = SdcTimingException(
                        kind="false_path",
                        from_specs=groups[gi],
                        to_specs=groups[gj],
                        source="clock_group",
                        exception_id=doc.allocate_exception_id("fp"),
                    )
                    doc.false_paths.append(fp)

        elif cmd in ("set_input_delay", "set_output_delay"):
            doc_list = doc.input_delays if cmd == "set_input_delay" else doc.output_delays
            clk_name: str | None = None
            val_num: float | None = None
            targets: list[str] = []
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-clock" and i + 1 < len(rest):
                    resolved = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    clk_name = resolved[0] if resolved else None
                    i += 2
                elif t in ("-max", "-min", "-rise", "-fall", "-add_delay"):
                    i += 1
                elif val_num is None and not t.startswith(("-", "[", "{")):
                    val_num = _parse_float_token(t, cmd, line=lineno, filename=filename)
                    i += 1
                else:
                    targets.extend(_resolve_target_expr(t, line=lineno, filename=filename))
                    i += 1
            doc_list.append({"clock": clk_name, "delay": val_num if val_num is not None else 0.0, "targets": targets})

        elif cmd in ("set_sdc_version", "current_design", "set_units", "set_operating_conditions", "set_wire_load_model"):
            continue

    return doc


def _parse_create_clock(args: list[str], *, line: int, filename: str | None) -> SdcClockSpec:
    name: str | None = None
    period: float | None = None
    waveform: tuple[float, ...] = ()
    add = False
    targets: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "-name" and i + 1 < len(args):
            name = _strip_outer_braces_or_quotes(args[i + 1])
            i += 2
        elif tok == "-period" and i + 1 < len(args):
            period = _parse_float_token(args[i + 1], "create_clock -period", line=line, filename=filename)
            i += 2
        elif tok == "-waveform" and i + 1 < len(args):
            raw_wf = _resolve_target_expr(args[i + 1], line=line, filename=filename)
            waveform = tuple(_parse_float_token(x, "create_clock -waveform", line=line, filename=filename) for x in raw_wf)
            i += 2
        elif tok == "-add":
            add = True
            i += 1
        elif tok.startswith("-"):
            i += 1
        else:
            targets.extend(_resolve_target_expr(tok, line=line, filename=filename))
            i += 1

    if period is None or period <= 0.0:
        raise ConstraintError(
            f"create_clock requires positive -period (got {period}).",
            code="CONS-002",
            span=SourceSpan(file=filename, line=line),
        )
    if name is None:
        if not targets:
            raise ConstraintError(
                "create_clock requires either -name (virtual clock) or target port/pin.",
                code="CONS-002",
                span=SourceSpan(file=filename, line=line),
            )
        name = targets[0]
    return SdcClockSpec(
        name=name,
        period=period,
        targets=tuple(targets),
        waveform=waveform,
        is_virtual=(len(targets) == 0),
        add=add,
    )


def _parse_create_generated_clock(args: list[str], *, line: int, filename: str | None) -> SdcGeneratedClockSpec:
    name: str | None = None
    source: str = ""
    master_clock: str | None = None
    divide_by: int | None = None
    multiply_by: int | None = None
    edges: tuple[int, ...] = ()
    invert = False
    add = False
    targets: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "-name" and i + 1 < len(args):
            name = _strip_outer_braces_or_quotes(args[i + 1])
            i += 2
        elif tok == "-source" and i + 1 < len(args):
            res = _resolve_target_expr(args[i + 1], line=line, filename=filename)
            source = res[0] if res else ""
            i += 2
        elif tok == "-master_clock" and i + 1 < len(args):
            res = _resolve_target_expr(args[i + 1], line=line, filename=filename)
            master_clock = res[0] if res else None
            i += 2
        elif tok == "-divide_by" and i + 1 < len(args):
            divide_by = _parse_int_token(args[i + 1], "-divide_by", line=line, filename=filename)
            i += 2
        elif tok == "-multiply_by" and i + 1 < len(args):
            multiply_by = _parse_int_token(args[i + 1], "-multiply_by", line=line, filename=filename)
            i += 2
        elif tok == "-edges" and i + 1 < len(args):
            raw_ed = _resolve_target_expr(args[i + 1], line=line, filename=filename)
            edges = tuple(_parse_int_token(x, "-edges", line=line, filename=filename) for x in raw_ed)
            i += 2
        elif tok == "-invert":
            invert = True
            i += 1
        elif tok == "-add":
            add = True
            i += 1
        elif tok.startswith("-"):
            i += 1
        else:
            targets.extend(_resolve_target_expr(tok, line=line, filename=filename))
            i += 1

    if not source:
        raise ConstraintError(
            "create_generated_clock requires '-source <pin/port>'.",
            code="CONS-002",
            span=SourceSpan(file=filename, line=line),
        )
    if name is None:
        name = targets[0] if targets else source
    return SdcGeneratedClockSpec(
        name=name,
        source=source,
        targets=tuple(targets),
        divide_by=divide_by,
        multiply_by=multiply_by,
        edges=edges,
        invert=invert,
        master_clock=master_clock,
        add=add,
    )


def _parse_path_exception(kind: str, args: list[str], *, line: int, filename: str | None) -> SdcTimingException:
    from_s: list[str] = []
    through_s: list[tuple[str, ...]] = []
    to_s: list[str] = []
    cycles: int | None = None
    setup = True
    hold = False
    start = False
    end = False
    saw_setup = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "-from" and i + 1 < len(args):
            from_s.extend(_resolve_target_expr(args[i + 1], line=line, filename=filename))
            i += 2
        elif tok in ("-through", "-thru") and i + 1 < len(args):
            through_s.append(_resolve_target_expr(args[i + 1], line=line, filename=filename))
            i += 2
        elif tok == "-to" and i + 1 < len(args):
            to_s.extend(_resolve_target_expr(args[i + 1], line=line, filename=filename))
            i += 2
        elif tok == "-setup":
            setup = True
            saw_setup = True
            i += 1
        elif tok == "-hold":
            hold = True
            if not saw_setup:
                setup = False
            i += 1
        elif tok == "-start":
            start = True
            i += 1
        elif tok == "-end":
            end = True
            i += 1
        elif tok.startswith("-"):
            i += 1
        elif kind == "multicycle_path" and cycles is None:
            cycles = _parse_int_token(tok, "set_multicycle_path multiplier", line=line, filename=filename)
            if cycles <= 0:
                raise ConstraintError(
                    f"set_multicycle_path cycle count must be > 0 (got {cycles}).",
                    code="CONS-002",
                    span=SourceSpan(file=filename, line=line),
                )
            i += 1
        else:
            raise ConstraintError(
                f"Unexpected positional token '{tok}' in {kind}.",
                code="CONS-001",
                span=SourceSpan(file=filename, line=line),
            )

    if kind == "multicycle_path" and cycles is None:
        raise ConstraintError(
            "set_multicycle_path requires an integer cycle multiplier.",
            code="CONS-002",
            span=SourceSpan(file=filename, line=line),
        )
    if not (from_s or through_s or to_s):
        raise ConstraintError(
            f"{kind} requires at least one of -from, -through, or -to.",
            code="CONS-002",
            span=SourceSpan(file=filename, line=line),
        )
    return SdcTimingException(
        kind=kind,
        from_specs=tuple(from_s),
        through_specs=tuple(through_s),
        to_specs=tuple(to_s),
        cycles=cycles,
        setup=setup,
        hold=hold,
        start=start,
        end=end,
    )


# =============================================================================
# SDC Consistency Validation
# =============================================================================


def check_sdc_consistency(
    doc: SdcDocument,
    design: DesignIR | None = None,
    *,
    raise_on_error: bool = False,
) -> tuple[bool, list[str]]:
    """Verify clock waveforms, generated-clock relationships, case values, and optional DesignIR targets."""
    issues: list[str] = []

    for ck in doc.clocks.values():
        if ck.period <= 0.0:
            issues.append(f"Clock '{ck.name}' period must be > 0 (got {ck.period}).")
        elif len(ck.waveform) == 2:
            r, f = ck.waveform
            if r < 0.0 or f <= r or f > ck.period:
                issues.append(
                    f"Clock '{ck.name}' waveform ({r}, {f}) invalid for period {ck.period}."
                )

    for gk in doc.generated_clocks.values():
        if gk.divide_by is not None and gk.divide_by <= 0:
            issues.append(f"Generated clock '{gk.name}' divide_by must be > 0.")
        if gk.multiply_by is not None and gk.multiply_by <= 0:
            issues.append(f"Generated clock '{gk.name}' multiply_by must be > 0.")
        if gk.master_clock and gk.master_clock not in doc.clocks and gk.master_clock not in doc.generated_clocks:
            issues.append(
                f"Generated clock '{gk.name}' references undefined master_clock '{gk.master_clock}'."
            )

    if design is not None:
        top = design.get_top_module()
        known_ports = set(top.ports.keys())
        for ck in doc.clocks.values():
            if not ck.is_virtual:
                for tgt in ck.targets:
                    if tgt not in known_ports and "/" not in tgt and "*" not in tgt:
                        issues.append(f"Clock '{ck.name}' target port '{tgt}' not found in '{top.name}'.")
        for ca in doc.case_analyses:
            for tgt in ca.targets:
                if tgt not in known_ports and "/" not in tgt and "*" not in tgt:
                    issues.append(f"set_case_analysis target '{tgt}' not found in '{top.name}'.")

    if issues and raise_on_error:
        raise ConstraintError(
            "SDC consistency check failed:\n  - " + "\n  - ".join(issues),
            code="CONS-003",
        )
    return (len(issues) == 0, issues)


# =============================================================================
# Flattened Circuit Cone Mapper (Milestone M040)
# =============================================================================


def _resolve_flat_targets(
    patterns: Sequence[str],
    doc: SdcDocument,
    flat_model: FlatModel,
    clock_seq_cache: dict[str, set[int]],
) -> tuple[int, ...]:
    """Resolve endpoint strings (ports, hier paths, globs, clocks, ``all_*``) onto ``FlatModel`` gate IDs."""
    matched: set[int] = set()
    for pat in patterns:
        if pat == "all_inputs":
            matched.update(int(g) for g in flat_model.pi_ids)
            continue
        if pat == "all_outputs":
            matched.update(int(g) for g in flat_model.po_ids)
            continue
        if pat == "all_registers":
            matched.update(int(g) for g in flat_model.dff_ids)
            matched.update(int(g) for g in flat_model.dlat_ids)
            continue

        # Clock name resolution (via clock_seq_cache / clock targets)
        if pat in doc.clocks or pat in doc.generated_clocks:
            if pat not in clock_seq_cache:
                clock_seq_cache[pat] = _find_clock_domain_gates(pat, doc, flat_model)
            matched.update(clock_seq_cache[pat])
            if matched:
                continue

        if pat in flat_model.hier_to_gate_id:
            matched.add(flat_model.hier_to_gate_id[pat])
            continue

        for g in flat_model.gates:
            candidates = [c for c in (g.name, g.hier_instance, g.hier_pin) if c]
            if any(
                fnmatch.fnmatchcase(c, pat) or (c.startswith(pat + "/") if "*" not in pat else False)
                for c in candidates
            ):
                matched.add(g.gate_id)
    return tuple(sorted(matched))


def _find_clock_domain_gates(
    clock_name: str, doc: SdcDocument, flat_model: FlatModel
) -> set[int]:
    """Trace clock source port/pin forward into DFF/DLAT clock domains."""
    root_names: list[str] = []
    if clock_name in doc.clocks:
        root_names.extend(doc.clocks[clock_name].targets or (clock_name,))
    elif clock_name in doc.generated_clocks:
        gk = doc.generated_clocks[clock_name]
        root_names.extend(gk.targets or (gk.source,))
    else:
        root_names.append(clock_name)

    seeds: list[int] = []
    for rname in root_names:
        if rname in flat_model.hier_to_gate_id:
            seeds.append(flat_model.hier_to_gate_id[rname])
        else:
            for g in flat_model.gates:
                if g.name == rname or g.hier_pin == rname or g.hier_instance == rname:
                    seeds.append(g.gate_id)

    seq_types = {GateType.DFF, GateType.DLAT}
    seq_hits: set[int] = set()
    q = deque(seeds)
    seen: set[int] = set(seeds)
    while q:
        gid = q.popleft()
        g = flat_model.gates[gid]
        for fo in g.fanouts:
            fg = flat_model.gates[fo]
            if fg.gate_type in seq_types:
                seq_hits.add(fo)
                continue
            if fo not in seen:
                seen.add(fo)
                q.append(fo)
    return seq_hits if seq_hits else set(seeds)


def _comb_forward_reachable(flat_model: FlatModel, seeds: Iterable[int]) -> set[int]:
    """Combinational forward cone starting at ``seeds``, stopping at sequential/PO boundaries."""
    seq_stop = {GateType.DFF, GateType.DLAT, GateType.RAM}
    visited: set[int] = set()
    q: deque[int] = deque()
    for s in seeds:
        visited.add(s)
        for fo in flat_model.gates[s].fanouts:
            if fo not in visited:
                visited.add(fo)
                if flat_model.gates[fo].gate_type not in seq_stop and flat_model.gates[fo].gate_type != GateType.PO:
                    q.append(fo)
    while q:
        gid = q.popleft()
        for fo in flat_model.gates[gid].fanouts:
            if fo not in visited:
                visited.add(fo)
                gt = flat_model.gates[fo].gate_type
                if gt not in seq_stop and gt != GateType.PO:
                    q.append(fo)
    return visited


def _comb_backward_reachable(flat_model: FlatModel, seeds: Iterable[int]) -> set[int]:
    """Combinational backward cone starting at ``seeds``, stopping at sequential/PI boundaries."""
    seq_stop = {GateType.DFF, GateType.DLAT, GateType.RAM}
    visited: set[int] = set()
    q: deque[int] = deque()
    for s in seeds:
        visited.add(s)
        for fi in flat_model.gates[s].fanins:
            if fi not in visited:
                visited.add(fi)
                gt = flat_model.gates[fi].gate_type
                if gt not in seq_stop and gt != GateType.PI:
                    q.append(fi)
    while q:
        gid = q.popleft()
        for fi in flat_model.gates[gid].fanins:
            if fi not in visited:
                visited.add(fi)
                gt = flat_model.gates[fi].gate_type
                if gt not in seq_stop and gt != GateType.PI:
                    q.append(fi)
    return visited


def map_sdc_exceptions_to_flat_model(
    doc: SdcDocument,
    flat_model: FlatModel,
) -> list[MappedExceptionCone]:
    """Map SDC ``false_path`` and ``multicycle_path`` rules onto flattened ``FlatModel`` cones (M040)."""
    flat_model.rebuild_fanouts()
    clock_cache: dict[str, set[int]] = {}
    mapped: list[MappedExceptionCone] = []

    mask_fp = doc.exceptions_handling not in ("ignore", "ignore_false_paths")
    mask_mcp = doc.exceptions_handling not in ("ignore", "ignore_multicycle_paths")

    all_excs = [*doc.false_paths, *doc.multicycle_paths]
    for exc in all_excs:
        starts = (
            _resolve_flat_targets(exc.from_specs, doc, flat_model, clock_cache)
            if exc.from_specs
            else tuple(sorted(int(g) for g in (*flat_model.pi_ids, *flat_model.dff_ids, *flat_model.dlat_ids)))
        )
        ends = (
            _resolve_flat_targets(exc.to_specs, doc, flat_model, clock_cache)
            if exc.to_specs
            else tuple(sorted(int(g) for g in (*flat_model.po_ids, *flat_model.dff_ids, *flat_model.dlat_ids)))
        )
        thru_stages: list[tuple[int, ...]] = [
            _resolve_flat_targets(stage, doc, flat_model, clock_cache) for stage in exc.through_specs
        ]
        all_thru = tuple(sorted({gid for stage in thru_stages for gid in stage}))

        if not starts or not ends or (exc.through_specs and any(not st for st in thru_stages)):
            mapped.append(
                MappedExceptionCone(
                    exception_id=exc.exception_id,
                    kind=exc.kind,
                    cycles=exc.cycles,
                    start_gate_ids=starts,
                    through_gate_ids=all_thru,
                    end_gate_ids=ends,
                    blocked_cone_gate_ids=(),
                    mask_strobe=(mask_fp if exc.kind == "false_path" else mask_mcp),
                    resolved_paths_count=0,
                )
            )
            continue

        # Multi-stage intersection: start -> through[0] -> ... -> through[k] -> end
        stages: list[tuple[int, ...]] = [starts, *thru_stages, ends]
        cone_union: set[int] = set()
        valid_chain = True
        for idx in range(len(stages) - 1):
            fwd = _comb_forward_reachable(flat_model, stages[idx])
            bwd = _comb_backward_reachable(flat_model, stages[idx + 1])
            seg = fwd & bwd
            if not seg or not (seg & set(stages[idx + 1])):
                valid_chain = False
                break
            cone_union.update(seg)

        blocked_ids = tuple(sorted(cone_union)) if valid_chain else ()
        active_starts = tuple(s for s in starts if s in cone_union) if valid_chain else ()
        active_ends = tuple(e for e in ends if e in cone_union) if valid_chain else ()
        mapped.append(
            MappedExceptionCone(
                exception_id=exc.exception_id,
                kind=exc.kind,
                cycles=exc.cycles,
                start_gate_ids=active_starts or starts,
                through_gate_ids=all_thru,
                end_gate_ids=active_ends or ends,
                blocked_cone_gate_ids=blocked_ids,
                mask_strobe=(mask_fp if exc.kind == "false_path" else mask_mcp),
                resolved_paths_count=(len(active_starts) * len(active_ends)) if valid_chain else 0,
            )
        )

    return mapped


# =============================================================================
# Post-DFT Extractor & SDC Emitter
# =============================================================================


def extract_sdc_from_design(
    design: DesignIR | None = None,
    *,
    scan_modes: Mapping[str, ScanMode] | None = None,
    core: TcdCoreDescription | None = None,
    base_doc: SdcDocument | None = None,
) -> SdcDocument:
    """Extract/augment post-DFT SDC constraints from elaborated ``DesignIR``, ``ScanMode``, or ``.tcd``."""
    out = SdcDocument(
        clocks={k: SdcClockSpec(**v.to_dict()) for k, v in base_doc.clocks.items()} if base_doc else {},
        generated_clocks=(
            {k: SdcGeneratedClockSpec(**v.to_dict()) for k, v in base_doc.generated_clocks.items()}
            if base_doc
            else {}
        ),
        case_analyses=list(base_doc.case_analyses) if base_doc else [],
        false_paths=list(base_doc.false_paths) if base_doc else [],
        multicycle_paths=list(base_doc.multicycle_paths) if base_doc else [],
        input_delays=list(base_doc.input_delays) if base_doc else [],
        output_delays=list(base_doc.output_delays) if base_doc else [],
        exceptions_handling=base_doc.exceptions_handling if base_doc else "mask_strobe",
    )

    if design is not None:
        raw_clks = design.attributes.get("clocks")
        if isinstance(raw_clks, dict):
            for cname, meta in raw_clks.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {}
                period = float(meta_d.get("period", 10.0))
                if cname not in out.clocks:
                    out.clocks[cname] = SdcClockSpec(
                        name=cname,
                        period=period,
                        targets=(cname,),
                        waveform=(0.0, round(period * 0.5, 6)),
                    )

        raw_sigs = design.attributes.get("dft_signals")
        if isinstance(raw_sigs, dict):
            existing_ca = {(ca.value, ca.targets) for ca in out.case_analyses}
            for sname, meta in raw_sigs.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {}
                stype = str(meta_d.get("signal_type", ""))
                if stype in ("test_enable", "mode_enable", "scan_enable"):
                    val = str(meta_d.get("active_polarity", "1"))
                    targs = (str(meta_d.get("port_name", sname)),)
                    if (val, targs) not in existing_ca:
                        out.case_analyses.append(SdcCaseAnalysisSpec(value=val, targets=targs))
                        existing_ca.add((val, targs))

    if core is not None:
        for ck in core.clocks:
            if ck.pin not in out.clocks:
                out.clocks[ck.pin] = SdcClockSpec(name=ck.pin, period=float(ck.period), targets=(ck.pin,))
        for te in core.test_enables:
            val = "0" if te.polarity == "active_low" else "1"
            out.case_analyses.append(SdcCaseAnalysisSpec(value=val, targets=(te.pin,)))

    for sm in (scan_modes or {}).values():
        existing_ca = {(ca.value, ca.targets) for ca in out.case_analyses}
        for mp, mv in sm.mode_enable.items():
            if (mv, (mp,)) not in existing_ca:
                out.case_analyses.append(SdcCaseAnalysisSpec(value=str(mv), targets=(mp,)))
                existing_ca.add((str(mv), (mp,)))

    return out


def _fmt_sdc_targets(targets: Sequence[str], *, cmd: str = "get_ports") -> str:
    if not targets:
        return ""
    if len(targets) == 1 and targets[0] in ("all_inputs", "all_outputs", "all_registers", "all_clocks"):
        return f"[{targets[0]}]"
    joined = " ".join(targets)
    if any("/" in t for t in targets) and cmd == "get_ports":
        cmd = "get_pins"
    return f"[{cmd} {{{joined}}}]" if len(targets) > 1 else f"[{cmd} {joined}]"


def _fmt_num_sdc(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:g}"


def format_sdc(doc: SdcDocument, *, design_name: str | None = None, post_dft: bool = False) -> str:
    """Serialize an :class:`SdcDocument` into valid, re-parseable Synopsys/IEEE ``.sdc`` text."""
    lines: list[str] = [
        "# Synopsys Design Constraints (generated by Agent MAMA)",
        "set_sdc_version 2.1",
    ]
    if post_dft:
        lines.append("# Post-DFT Core Timing Constraints")
    if design_name:
        lines.append(f"current_design {design_name}")
    lines.append("")

    for ck in doc.clocks.values():
        wf = " ".join(_fmt_num_sdc(x) for x in ck.waveform)
        parts = [f"create_clock -name {ck.name} -period {_fmt_num_sdc(ck.period)} -waveform {{{wf}}}"]
        if ck.add:
            parts.append("-add")
        if ck.targets:
            parts.append(_fmt_sdc_targets(ck.targets, cmd="get_ports"))
        lines.append(" ".join(parts))

    for gk in doc.generated_clocks.values():
        parts = [
            f"create_generated_clock -name {gk.name} -source {_fmt_sdc_targets((gk.source,), cmd='get_ports')}"
        ]
        if gk.master_clock:
            parts.append(f"-master_clock {gk.master_clock}")
        if gk.divide_by is not None:
            parts.append(f"-divide_by {gk.divide_by}")
        if gk.multiply_by is not None:
            parts.append(f"-multiply_by {gk.multiply_by}")
        if gk.edges:
            parts.append(f"-edges {{{' '.join(str(e) for e in gk.edges)}}}")
        if gk.invert:
            parts.append("-invert")
        if gk.add:
            parts.append("-add")
        if gk.targets:
            parts.append(_fmt_sdc_targets(gk.targets, cmd="get_pins"))
        lines.append(" ".join(parts))

    if doc.clocks or doc.generated_clocks:
        lines.append("")

    for ca in doc.case_analyses:
        lines.append(f"set_case_analysis {ca.value} {_fmt_sdc_targets(ca.targets)}")
    if doc.case_analyses:
        lines.append("")

    for fp in doc.false_paths:
        lines.append(_format_exception_cmd(fp, doc))

    for mcp in doc.multicycle_paths:
        lines.append(_format_exception_cmd(mcp, doc))

    for inp in doc.input_delays:
        clk_part = f"-clock {inp['clock']} " if inp.get("clock") else ""
        lines.append(
            f"set_input_delay {_fmt_num_sdc(float(inp.get('delay', 0.0)))} {clk_part}{_fmt_sdc_targets(inp.get('targets', []))}"
        )
    for outp in doc.output_delays:
        clk_part = f"-clock {outp['clock']} " if outp.get("clock") else ""
        lines.append(
            f"set_output_delay {_fmt_num_sdc(float(outp.get('delay', 0.0)))} {clk_part}{_fmt_sdc_targets(outp.get('targets', []))}"
        )

    return "\n".join(lines).rstrip() + "\n"


def _format_exception_cmd(exc: SdcTimingException, doc: SdcDocument) -> str:
    def _spec_tok(items: Sequence[str]) -> str:
        clk_like = all((it in doc.clocks or it in doc.generated_clocks) for it in items)
        return _fmt_sdc_targets(items, cmd="get_clocks" if clk_like else "get_pins")

    if exc.kind == "false_path":
        parts = ["set_false_path"]
    else:
        parts = [f"set_multicycle_path {exc.cycles or 1}"]
        if exc.setup:
            parts.append("-setup")
        if exc.hold:
            parts.append("-hold")
        if exc.start:
            parts.append("-start")
        if exc.end:
            parts.append("-end")

    if exc.from_specs:
        parts.append(f"-from {_spec_tok(exc.from_specs)}")
    for thr in exc.through_specs:
        if thr:
            parts.append(f"-through {_spec_tok(thr)}")
    if exc.to_specs:
        parts.append(f"-to {_spec_tok(exc.to_specs)}")
    return " ".join(parts)


# =============================================================================
# SdcManager
# =============================================================================


class SdcManager:
    """Manages loaded SDC timing constraints, circuit cone mappings & post-DFT export."""

    def __init__(self) -> None:
        self.document = SdcDocument()
        self.mapped_cones: list[MappedExceptionCone] = []

    def reset(self) -> None:
        self.document = SdcDocument()
        self.mapped_cones.clear()

    def read_sdc(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        merge: bool = False,
    ) -> SdcDocument:
        if is_text:
            parsed = parse_sdc_text(str(source), filename="<inline>")
        else:
            p = Path(source)
            if not p.is_file():
                raise ConstraintError(f"SDC file not found: '{p}'.", code="CONS-004")
            parsed = parse_sdc_text(p.read_text(encoding="utf-8"), filename=str(p))

        if not merge:
            self.document = parsed
        else:
            self.document.clocks.update(parsed.clocks)
            self.document.generated_clocks.update(parsed.generated_clocks)
            self.document.case_analyses.extend(parsed.case_analyses)
            for fp in parsed.false_paths:
                fp.exception_id = self.document.allocate_exception_id("fp")
                self.document.false_paths.append(fp)
            for mcp in parsed.multicycle_paths:
                mcp.exception_id = self.document.allocate_exception_id("mcp")
                self.document.multicycle_paths.append(mcp)
            self.document.input_delays.extend(parsed.input_delays)
            self.document.output_delays.extend(parsed.output_delays)
        self.mapped_cones.clear()
        return self.document

    def add_false_path(
        self,
        *,
        from_specs: Sequence[str] = (),
        through_specs: Sequence[Sequence[str]] = (),
        to_specs: Sequence[str] = (),
    ) -> SdcTimingException:
        if not (from_specs or through_specs or to_specs):
            raise ConstraintError(
                "add_false_paths requires at least one of -from, -through, or -to.",
                code="CONS-002",
            )
        exc = SdcTimingException(
            kind="false_path",
            from_specs=tuple(from_specs),
            through_specs=tuple(tuple(s) for s in through_specs if s),
            to_specs=tuple(to_specs),
            source="user",
            exception_id=self.document.allocate_exception_id("fp"),
        )
        self.document.false_paths.append(exc)
        return exc

    def delete_false_paths(self, exception_id: str | None = None) -> int:
        if exception_id is None:
            cnt = len(self.document.false_paths)
            self.document.false_paths.clear()
            return cnt
        before = len(self.document.false_paths)
        self.document.false_paths = [
            fp for fp in self.document.false_paths if fp.exception_id != exception_id
        ]
        return before - len(self.document.false_paths)

    def add_multicycle_path(
        self,
        cycles: int,
        *,
        from_specs: Sequence[str] = (),
        through_specs: Sequence[Sequence[str]] = (),
        to_specs: Sequence[str] = (),
        setup: bool = True,
        hold: bool = False,
    ) -> SdcTimingException:
        if cycles <= 0:
            raise ConstraintError(f"Multicycle count must be > 0 (got {cycles}).", code="CONS-002")
        if not (from_specs or through_specs or to_specs):
            raise ConstraintError(
                "add_multicycle_paths requires at least one of -from, -through, or -to.",
                code="CONS-002",
            )
        exc = SdcTimingException(
            kind="multicycle_path",
            from_specs=tuple(from_specs),
            through_specs=tuple(tuple(s) for s in through_specs if s),
            to_specs=tuple(to_specs),
            cycles=int(cycles),
            setup=setup,
            hold=hold,
            source="user",
            exception_id=self.document.allocate_exception_id("mcp"),
        )
        self.document.multicycle_paths.append(exc)
        return exc

    def delete_multicycle_paths(self, exception_id: str | None = None) -> int:
        if exception_id is None:
            cnt = len(self.document.multicycle_paths)
            self.document.multicycle_paths.clear()
            return cnt
        before = len(self.document.multicycle_paths)
        self.document.multicycle_paths = [
            mcp for mcp in self.document.multicycle_paths if mcp.exception_id != exception_id
        ]
        return before - len(self.document.multicycle_paths)

    def set_exceptions_handling(self, mode: str) -> str:
        low = mode.strip().lower()
        if low not in _VALID_HANDLING_MODES:
            raise ConstraintError(
                f"Invalid timing exceptions handling mode '{mode}'. Allowed: {', '.join(sorted(_VALID_HANDLING_MODES))}.",
                code="CONS-002",
            )
        self.document.exceptions_handling = low
        return low

    def map_to_flat_model(self, flat_model: FlatModel) -> list[MappedExceptionCone]:
        self.mapped_cones = map_sdc_exceptions_to_flat_model(self.document, flat_model)
        return self.mapped_cones

    def extract_sdc(
        self,
        design: DesignIR | None,
        *,
        scan_modes: Mapping[str, ScanMode] | None = None,
        core: TcdCoreDescription | None = None,
    ) -> SdcDocument:
        self.document = extract_sdc_from_design(
            design, scan_modes=scan_modes, core=core, base_doc=self.document
        )
        return self.document

    def write_sdc(
        self,
        path: str | Path | None = None,
        *,
        design_name: str | None = None,
        post_dft: bool = False,
        replace: bool = False,
    ) -> str:
        text = format_sdc(self.document, design_name=design_name, post_dft=post_dft)
        if path is not None:
            dest = Path(path)
            if dest.exists() and not replace:
                raise ConstraintError(
                    f"SDC file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CONS-004",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            self.document.source_file = dest
        return text


# =============================================================================
# UPF / CPF Power-Aware Constraints Data Models (Stage E, Phase 33 / M041)
# =============================================================================


@dataclass(slots=True)
class PowerSupplyNetSpec:
    """Power or ground supply net declaration."""

    name: str
    domain: str | None = None
    voltage: float | None = None
    state: str = "on"
    supply_ports: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "voltage": self.voltage,
            "state": self.state,
            "supply_ports": list(self.supply_ports),
        }


@dataclass(slots=True)
class SupplyStateSpec:
    """Named PST or CPF power mode mapping domains/supplies to voltages or off state."""

    state_name: str
    domain_voltages: dict[str, float | str] = field(default_factory=dict)
    is_off_domains: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_name": self.state_name,
            "domain_voltages": dict(self.domain_voltages),
            "is_off_domains": list(self.is_off_domains),
        }


@dataclass(slots=True)
class IsolationRuleSpec:
    """UPF ``set_isolation`` / CPF ``create_isolation_rule`` policy."""

    name: str
    domain: str
    clamp_value: str = "0"
    isolation_signal: str = ""
    isolation_sense: str = "high"
    location: str = "self"
    applies_to: str = "outputs"
    elements: tuple[str, ...] = ()
    from_domain: str | None = None
    to_domain: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "clamp_value": self.clamp_value,
            "isolation_signal": self.isolation_signal,
            "isolation_sense": self.isolation_sense,
            "location": self.location,
            "applies_to": self.applies_to,
            "elements": list(self.elements),
            "from_domain": self.from_domain,
            "to_domain": self.to_domain,
        }


@dataclass(slots=True)
class LevelShifterRuleSpec:
    """UPF ``set_level_shifter`` / CPF ``create_level_shifter_rule`` policy."""

    name: str
    domain: str
    applies_to: str = "inputs"
    rule: str = "low_to_high"
    threshold: float = 0.0
    location: str = "self"
    elements: tuple[str, ...] = ()
    from_domain: str | None = None
    to_domain: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "applies_to": self.applies_to,
            "rule": self.rule,
            "threshold": self.threshold,
            "location": self.location,
            "elements": list(self.elements),
            "from_domain": self.from_domain,
            "to_domain": self.to_domain,
        }


@dataclass(slots=True)
class RetentionRuleSpec:
    """UPF ``set_retention`` / CPF ``create_state_retention_rule`` policy."""

    name: str
    domain: str
    save_signal: str = ""
    save_sense: str = "high"
    restore_signal: str = ""
    restore_sense: str = "high"
    retention_supply: str = ""
    elements: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "save_signal": self.save_signal,
            "save_sense": self.save_sense,
            "restore_signal": self.restore_signal,
            "restore_sense": self.restore_sense,
            "retention_supply": self.retention_supply,
            "elements": list(self.elements),
        }


@dataclass(slots=True)
class PowerDomainSpec:
    """UPF or CPF power domain definition with supply and island metadata."""

    name: str
    elements: tuple[str, ...] = ()
    include_scope: bool = False
    primary_supply: str | None = None
    primary_ground: str = "VSS"
    island_name: str | None = None
    nominal_voltage: float = 1.0
    is_always_on: bool = True
    is_switchable: bool = False
    is_default: bool = False
    shutoff_condition: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "elements": list(self.elements),
            "include_scope": self.include_scope,
            "primary_supply": self.primary_supply,
            "primary_ground": self.primary_ground,
            "island_name": self.island_name,
            "nominal_voltage": self.nominal_voltage,
            "is_always_on": self.is_always_on,
            "is_switchable": self.is_switchable,
            "is_default": self.is_default,
            "shutoff_condition": self.shutoff_condition,
        }


@dataclass(frozen=True, slots=True)
class PowerCheckFinding:
    """Single ``V1``–``V6`` power-aware DRC finding returned by :func:`check_power_domains`."""

    rule_id: str
    severity: str
    message: str
    instances: tuple[str, ...] = ()
    domain: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "message": self.message,
            "instances": list(self.instances),
            "domain": self.domain,
        }


@dataclass(slots=True)
class PowerIntentDocument:
    """Unified UPF / CPF power intent model."""

    format_kind: str = "upf"  # "upf" | "cpf"
    design_top: str | None = None
    domains: dict[str, PowerDomainSpec] = field(default_factory=dict)
    supply_nets: dict[str, PowerSupplyNetSpec] = field(default_factory=dict)
    supply_ports: dict[str, str] = field(default_factory=dict)
    port_states: dict[str, dict[str, float | str]] = field(default_factory=dict)
    pst_supplies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    pst_states: list[SupplyStateSpec] = field(default_factory=list)
    isolation_rules: dict[str, IsolationRuleSpec] = field(default_factory=dict)
    level_shifters: dict[str, LevelShifterRuleSpec] = field(default_factory=dict)
    retention_rules: dict[str, RetentionRuleSpec] = field(default_factory=dict)
    nominal_conditions: dict[str, float | str] = field(default_factory=dict)
    options: dict[str, Any] = field(
        default_factory=lambda: {
            "auto_populate_attributes": True,
            "enforce_chain_split_by_domain": True,
            "strict_v_rules": True,
        }
    )
    source_file: Path | None = None


def _finalize_power_domains(doc: PowerIntentDocument) -> None:
    """Resolve nominal voltages, switchable flags, and voltage island IDs."""
    # Map supply port -> supply net when connected via connect_supply_net
    port_to_net: dict[str, str] = {}
    for net in doc.supply_nets.values():
        for sp in net.supply_ports:
            port_to_net[sp] = net.name

    for dom in doc.domains.values():
        if dom.shutoff_condition:
            dom.is_switchable = True
            dom.is_always_on = False
        p_net = dom.primary_supply
        if p_net and p_net in doc.supply_nets:
            snet = doc.supply_nets[p_net]
            if snet.voltage is not None:
                dom.nominal_voltage = float(snet.voltage)
            for port_name in (p_net, *snet.supply_ports):
                if port_name in doc.port_states:
                    states = doc.port_states[port_name]
                    numeric = [float(v) for v in states.values() if isinstance(v, (int, float))]
                    if numeric:
                        dom.nominal_voltage = max(numeric)
                    if any(str(v).lower() == "off" for v in states.values()):
                        dom.is_switchable = True
                        dom.is_always_on = False
        elif p_net and p_net in doc.port_states:
            states = doc.port_states[p_net]
            numeric = [float(v) for v in states.values() if isinstance(v, (int, float))]
            if numeric:
                dom.nominal_voltage = max(numeric)
            if any(str(v).lower() == "off" for v in states.values()):
                dom.is_switchable = True
                dom.is_always_on = False

        if not dom.island_name:
            supply_tag = dom.primary_supply or dom.name
            dom.island_name = f"island_{supply_tag}_{_fmt_num_sdc(dom.nominal_voltage)}V"


# =============================================================================
# UPF (IEEE 1801) Parser
# =============================================================================


def parse_upf_text(text: str, *, filename: str | None = None) -> PowerIntentDocument:
    """Parse IEEE 1801 UPF power intent script into a :class:`PowerIntentDocument`."""
    doc = PowerIntentDocument(
        format_kind="upf",
        source_file=Path(filename) if filename and filename != "<inline>" else None,
    )
    iso_controls: dict[str, dict[str, str]] = {}
    ret_controls: dict[str, dict[str, str]] = {}

    for lineno, stmt in _split_sdc_statements(text, filename=filename):
        words = _tokenize_sdc_words(stmt, line=lineno, filename=filename)
        if not words:
            continue
        cmd = words[0].lower()
        rest = words[1:]

        if cmd in ("upf_version", "set_scope"):
            continue

        elif cmd in ("set_design_top", "set_design"):
            if rest:
                doc.design_top = _strip_outer_braces_or_quotes(rest[0])

        elif cmd == "create_power_domain":
            if not rest:
                raise ConstraintError(
                    "create_power_domain requires a domain name.",
                    code="CONS-001",
                    span=SourceSpan(file=filename, line=lineno),
                )
            dname: str | None = None
            include_scope = False
            elems: list[str] = []
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-include_scope":
                    include_scope = True
                    i += 1
                elif t == "-elements" and i + 1 < len(rest):
                    elems.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                elif t == "-scope" and i + 1 < len(rest):
                    i += 2
                elif t.startswith("-"):
                    i += 1
                elif dname is None:
                    dname = _strip_outer_braces_or_quotes(t)
                    i += 1
                else:
                    i += 1
            if not dname:
                raise ConstraintError(
                    "create_power_domain missing domain name.",
                    code="CONS-002",
                    span=SourceSpan(file=filename, line=lineno),
                )
            doc.domains[dname] = PowerDomainSpec(
                name=dname,
                elements=tuple(elems),
                include_scope=include_scope,
                is_default=include_scope,
            )

        elif cmd == "create_supply_net":
            sname: str | None = None
            dom: str | None = None
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    dom = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-resolve" and i + 1 < len(rest):
                    i += 2
                elif t.startswith("-"):
                    i += 1
                elif sname is None:
                    sname = _strip_outer_braces_or_quotes(t)
                    i += 1
                else:
                    i += 1
            if sname:
                doc.supply_nets[sname] = PowerSupplyNetSpec(name=sname, domain=dom)

        elif cmd == "create_supply_port":
            pname: str | None = None
            dom: str | None = None
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    dom = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-direction" and i + 1 < len(rest):
                    i += 2
                elif t.startswith("-"):
                    i += 1
                elif pname is None:
                    pname = _strip_outer_braces_or_quotes(t)
                    i += 1
                else:
                    i += 1
            if pname:
                doc.supply_ports[pname] = dom or ""

        elif cmd == "connect_supply_net":
            snet_name = _strip_outer_braces_or_quotes(rest[0]) if rest else ""
            ports: list[str] = []
            i = 1
            while i < len(rest):
                if rest[i] == "-ports" and i + 1 < len(rest):
                    ports.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                else:
                    i += 1
            sn = doc.supply_nets.setdefault(snet_name, PowerSupplyNetSpec(name=snet_name))
            sn.supply_ports = tuple(dict.fromkeys([*sn.supply_ports, *ports]))

        elif cmd == "set_domain_supply_net":
            if not rest:
                raise ConstraintError(
                    "set_domain_supply_net requires a domain name.",
                    code="CONS-001",
                    span=SourceSpan(file=filename, line=lineno),
                )
            dname = _strip_outer_braces_or_quotes(rest[0])
            dom = doc.domains.setdefault(dname, PowerDomainSpec(name=dname))
            i = 1
            while i < len(rest):
                if rest[i] == "-primary_power_net" and i + 1 < len(rest):
                    dom.primary_supply = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-primary_ground_net" and i + 1 < len(rest):
                    dom.primary_ground = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                else:
                    i += 1

        elif cmd == "add_port_state":
            if not rest:
                continue
            port_name = _strip_outer_braces_or_quotes(rest[0])
            state_map = doc.port_states.setdefault(port_name, {})
            i = 1
            while i < len(rest):
                if rest[i] == "-state" and i + 1 < len(rest):
                    parts = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    if len(parts) >= 2:
                        st_name, st_val = parts[0], parts[1]
                        if st_val.lower() == "off":
                            state_map[st_name] = "off"
                        else:
                            try:
                                state_map[st_name] = float(st_val)
                            except ValueError:
                                state_map[st_name] = st_val
                    i += 2
                else:
                    i += 1

        elif cmd == "create_pst":
            pst_name = _strip_outer_braces_or_quotes(rest[0]) if rest else "pst"
            supplies: tuple[str, ...] = ()
            i = 1
            while i < len(rest):
                if rest[i] == "-supplies" and i + 1 < len(rest):
                    supplies = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    i += 2
                else:
                    i += 1
            doc.pst_supplies[pst_name] = supplies

        elif cmd == "add_pst_state":
            st_name = _strip_outer_braces_or_quotes(rest[0]) if rest else "state"
            pst_name = ""
            vals: tuple[str, ...] = ()
            i = 1
            while i < len(rest):
                if rest[i] == "-pst" and i + 1 < len(rest):
                    pst_name = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-state" and i + 1 < len(rest):
                    vals = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    i += 2
                else:
                    i += 1
            sups = doc.pst_supplies.get(pst_name, ())
            d_volts: dict[str, float | str] = {}
            off_doms: list[str] = []
            for idx, sup in enumerate(sups):
                if idx < len(vals):
                    d_volts[sup] = vals[idx]
                    if vals[idx].lower() == "off":
                        off_doms.append(sup)
            doc.pst_states.append(
                SupplyStateSpec(
                    state_name=st_name,
                    domain_voltages=d_volts,
                    is_off_domains=tuple(off_doms),
                )
            )

        elif cmd == "create_power_switch":
            i = 1
            while i < len(rest):
                if rest[i] == "-domain" and i + 1 < len(rest):
                    dname = _strip_outer_braces_or_quotes(rest[i + 1])
                    dom = doc.domains.setdefault(dname, PowerDomainSpec(name=dname))
                    dom.is_switchable = True
                    dom.is_always_on = False
                    i += 2
                else:
                    i += 1

        elif cmd == "set_isolation":
            if not rest:
                raise ConstraintError("set_isolation requires a rule name.", code="CONS-001", span=SourceSpan(file=filename, line=lineno))
            rname = _strip_outer_braces_or_quotes(rest[0])
            dom_name = ""
            clamp = "0"
            applies_to = "outputs"
            elems: list[str] = []
            i = 1
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    dom_name = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-clamp_value" and i + 1 < len(rest):
                    clamp = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-applies_to" and i + 1 < len(rest):
                    applies_to = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-elements" and i + 1 < len(rest):
                    elems.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                elif t.startswith("-") and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                    i += 2
                else:
                    i += 1
            doc.isolation_rules[rname] = IsolationRuleSpec(
                name=rname,
                domain=dom_name,
                clamp_value=clamp,
                applies_to=applies_to,
                elements=tuple(elems),
            )

        elif cmd == "set_isolation_control":
            if not rest:
                continue
            rname = _strip_outer_braces_or_quotes(rest[0])
            ctrl = iso_controls.setdefault(rname, {})
            i = 1
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    ctrl["domain"] = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-isolation_signal" and i + 1 < len(rest):
                    res = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    ctrl["signal"] = res[0] if res else ""
                    i += 2
                elif t == "-isolation_sense" and i + 1 < len(rest):
                    ctrl["sense"] = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-location" and i + 1 < len(rest):
                    ctrl["location"] = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                else:
                    i += 1

        elif cmd == "set_level_shifter":
            if not rest:
                raise ConstraintError("set_level_shifter requires a rule name.", code="CONS-001", span=SourceSpan(file=filename, line=lineno))
            rname = _strip_outer_braces_or_quotes(rest[0])
            dom_name = ""
            applies_to = "inputs"
            rule = "low_to_high"
            threshold = 0.0
            location = "self"
            elems: list[str] = []
            i = 1
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    dom_name = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-applies_to" and i + 1 < len(rest):
                    applies_to = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-rule" and i + 1 < len(rest):
                    rule = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-threshold" and i + 1 < len(rest):
                    threshold = _parse_float_token(rest[i + 1], "-threshold", line=lineno, filename=filename)
                    i += 2
                elif t == "-location" and i + 1 < len(rest):
                    location = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-elements" and i + 1 < len(rest):
                    elems.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                elif t.startswith("-") and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                    i += 2
                else:
                    i += 1
            doc.level_shifters[rname] = LevelShifterRuleSpec(
                name=rname,
                domain=dom_name,
                applies_to=applies_to,
                rule=rule,
                threshold=threshold,
                location=location,
                elements=tuple(elems),
            )

        elif cmd == "set_retention":
            if not rest:
                raise ConstraintError("set_retention requires a rule name.", code="CONS-001", span=SourceSpan(file=filename, line=lineno))
            rname = _strip_outer_braces_or_quotes(rest[0])
            dom_name = ""
            ret_sup = ""
            elems: list[str] = []
            i = 1
            while i < len(rest):
                t = rest[i]
                if t == "-domain" and i + 1 < len(rest):
                    dom_name = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-retention_power_net" and i + 1 < len(rest):
                    ret_sup = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-elements" and i + 1 < len(rest):
                    elems.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                elif t.startswith("-") and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                    i += 2
                else:
                    i += 1
            doc.retention_rules[rname] = RetentionRuleSpec(
                name=rname,
                domain=dom_name,
                retention_supply=ret_sup,
                elements=tuple(elems),
            )

        elif cmd == "set_retention_control":
            if not rest:
                continue
            rname = _strip_outer_braces_or_quotes(rest[0])
            ctrl = ret_controls.setdefault(rname, {})
            i = 1
            while i < len(rest):
                t = rest[i]
                if t == "-save_signal" and i + 1 < len(rest):
                    parts = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    if parts:
                        ctrl["save_signal"] = parts[0]
                        if len(parts) >= 2:
                            ctrl["save_sense"] = parts[1]
                    i += 2
                elif t == "-restore_signal" and i + 1 < len(rest):
                    parts = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    if parts:
                        ctrl["restore_signal"] = parts[0]
                        if len(parts) >= 2:
                            ctrl["restore_sense"] = parts[1]
                    i += 2
                else:
                    i += 1

    # Attach isolation/retention controls onto rules
    for rname, ctrl in iso_controls.items():
        if rname in doc.isolation_rules:
            rule = doc.isolation_rules[rname]
            if not rule.domain and ctrl.get("domain"):
                rule.domain = ctrl["domain"]
            if ctrl.get("signal"):
                rule.isolation_signal = ctrl["signal"]
            if ctrl.get("sense"):
                rule.isolation_sense = ctrl["sense"]
            if ctrl.get("location"):
                rule.location = ctrl["location"]

    for rname, ctrl in ret_controls.items():
        if rname in doc.retention_rules:
            rule = doc.retention_rules[rname]
            if ctrl.get("save_signal"):
                rule.save_signal = ctrl["save_signal"]
            if ctrl.get("save_sense"):
                rule.save_sense = ctrl["save_sense"]
            if ctrl.get("restore_signal"):
                rule.restore_signal = ctrl["restore_signal"]
            if ctrl.get("restore_sense"):
                rule.restore_sense = ctrl["restore_sense"]

    _finalize_power_domains(doc)
    return doc


# =============================================================================
# CPF (Si2 Common Power Format) Parser
# =============================================================================


def parse_cpf_text(text: str, *, filename: str | None = None) -> PowerIntentDocument:
    """Parse Si2 CPF power intent script into a :class:`PowerIntentDocument`."""
    doc = PowerIntentDocument(
        format_kind="cpf",
        source_file=Path(filename) if filename and filename != "<inline>" else None,
    )

    for lineno, stmt in _split_sdc_statements(text, filename=filename):
        words = _tokenize_sdc_words(stmt, line=lineno, filename=filename)
        if not words:
            continue
        cmd = words[0].lower()
        rest = words[1:]

        if cmd in ("set_cpf_version", "end_design"):
            continue

        elif cmd == "set_design":
            if rest:
                doc.design_top = _strip_outer_braces_or_quotes(rest[0])

        elif cmd in ("create_power_net", "create_ground_net"):
            nname = ""
            volt: float | None = None
            i = 0
            while i < len(rest):
                if rest[i] == "-nets" and i + 1 < len(rest):
                    nname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-name" and i + 1 < len(rest):
                    nname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-voltage" and i + 1 < len(rest):
                    volt = _parse_float_token(rest[i + 1], "-voltage", line=lineno, filename=filename)
                    i += 2
                else:
                    i += 1
            if nname:
                doc.supply_nets[nname] = PowerSupplyNetSpec(name=nname, voltage=volt)

        elif cmd == "create_nominal_condition":
            cname = ""
            volt_val: float | str = 1.0
            i = 0
            while i < len(rest):
                if rest[i] == "-name" and i + 1 < len(rest):
                    cname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-voltage" and i + 1 < len(rest):
                    vtok = _strip_outer_braces_or_quotes(rest[i + 1])
                    if vtok.lower() == "off":
                        volt_val = "off"
                    else:
                        volt_val = _parse_float_token(vtok, "-voltage", line=lineno, filename=filename)
                    i += 2
                else:
                    i += 1
            if cname:
                doc.nominal_conditions[cname] = volt_val

        elif cmd == "create_power_mode":
            mname = ""
            dconds: dict[str, float | str] = {}
            off_doms: list[str] = []
            i = 0
            while i < len(rest):
                if rest[i] == "-name" and i + 1 < len(rest):
                    mname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif rest[i] == "-domain_conditions" and i + 1 < len(rest):
                    entries = _resolve_target_expr(rest[i + 1], line=lineno, filename=filename)
                    for ent in entries:
                        if "@" in ent:
                            dn, cn = ent.split("@", 1)
                            v = doc.nominal_conditions.get(cn, cn)
                            dconds[dn] = v
                            if str(v).lower() == "off" or str(cn).lower() == "off":
                                off_doms.append(dn)
                                if dn in doc.domains:
                                    doc.domains[dn].is_switchable = True
                                    doc.domains[dn].is_always_on = False
                            elif isinstance(v, (int, float)) and dn in doc.domains:
                                doc.domains[dn].nominal_voltage = float(v)
                    i += 2
                else:
                    i += 1
            if mname:
                doc.pst_states.append(
                    SupplyStateSpec(
                        state_name=mname,
                        domain_voltages=dconds,
                        is_off_domains=tuple(off_doms),
                    )
                )

        elif cmd in ("create_power_domain", "update_power_domain"):
            dname = ""
            elems: list[str] = []
            is_default = False
            shutoff: str | None = None
            pnet: str | None = None
            gnet: str | None = None
            i = 0
            while i < len(rest):
                t = rest[i]
                if t in ("-name", "-domain") and i + 1 < len(rest):
                    dname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-instances" and i + 1 < len(rest):
                    elems.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                elif t == "-default":
                    is_default = True
                    i += 1
                elif t == "-shutoff_condition" and i + 1 < len(rest):
                    shutoff = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-primary_power_net" and i + 1 < len(rest):
                    pnet = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-primary_ground_net" and i + 1 < len(rest):
                    gnet = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                else:
                    i += 1
            if not dname:
                raise ConstraintError(
                    f"{cmd} missing -name/-domain.",
                    code="CONS-002",
                    span=SourceSpan(file=filename, line=lineno),
                )
            dom = doc.domains.setdefault(dname, PowerDomainSpec(name=dname))
            if elems:
                dom.elements = tuple(dict.fromkeys([*dom.elements, *elems]))
            if is_default:
                dom.is_default = True
                dom.include_scope = True
            if shutoff is not None:
                dom.shutoff_condition = shutoff
                dom.is_switchable = True
                dom.is_always_on = False
            if pnet is not None:
                dom.primary_supply = pnet
            if gnet is not None:
                dom.primary_ground = gnet

        elif cmd == "create_isolation_rule":
            rname = ""
            from_d: str | None = None
            to_d: str | None = None
            sig = ""
            clamp = "0"
            pins: list[str] = []
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-name" and i + 1 < len(rest):
                    rname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-from" and i + 1 < len(rest):
                    from_d = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-to" and i + 1 < len(rest):
                    to_d = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-isolation_condition" and i + 1 < len(rest):
                    sig = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-isolation_output" and i + 1 < len(rest):
                    clamp = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-pins" and i + 1 < len(rest):
                    pins.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                else:
                    i += 1
            if rname:
                doc.isolation_rules[rname] = IsolationRuleSpec(
                    name=rname,
                    domain=from_d or to_d or "",
                    clamp_value=clamp,
                    isolation_signal=sig,
                    elements=tuple(pins),
                    from_domain=from_d,
                    to_domain=to_d,
                )

        elif cmd == "create_level_shifter_rule":
            rname = ""
            from_d: str | None = None
            to_d: str | None = None
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-name" and i + 1 < len(rest):
                    rname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-from" and i + 1 < len(rest):
                    from_d = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-to" and i + 1 < len(rest):
                    to_d = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t.startswith("-") and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                    i += 2
                else:
                    i += 1
            if rname:
                doc.level_shifters[rname] = LevelShifterRuleSpec(
                    name=rname,
                    domain=to_d or from_d or "",
                    from_domain=from_d,
                    to_domain=to_d,
                )

        elif cmd == "create_state_retention_rule":
            rname = ""
            dom_name = ""
            save_sig = ""
            rest_sig = ""
            insts: list[str] = []
            i = 0
            while i < len(rest):
                t = rest[i]
                if t == "-name" and i + 1 < len(rest):
                    rname = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-domain" and i + 1 < len(rest):
                    dom_name = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-save_edge" and i + 1 < len(rest):
                    save_sig = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-restore_edge" and i + 1 < len(rest):
                    rest_sig = _strip_outer_braces_or_quotes(rest[i + 1])
                    i += 2
                elif t == "-instances" and i + 1 < len(rest):
                    insts.extend(_resolve_target_expr(rest[i + 1], line=lineno, filename=filename))
                    i += 2
                else:
                    i += 1
            if rname:
                doc.retention_rules[rname] = RetentionRuleSpec(
                    name=rname,
                    domain=dom_name,
                    save_signal=save_sig,
                    restore_signal=rest_sig,
                    elements=tuple(insts),
                )

    _finalize_power_domains(doc)
    return doc


# =============================================================================
# Hierarchical Domain Propagation & V-Rule DRC Checks (M041)
# =============================================================================


def _match_domain_for_hier_path(
    hier_path: str,
    doc: PowerIntentDocument,
    fallback_domain: PowerDomainSpec,
) -> PowerDomainSpec:
    """Resolve best matching power domain via exact path, prefix scope inheritance, or default."""
    best_dom: PowerDomainSpec | None = None
    best_score = -1
    for dom in doc.domains.values():
        for elem in dom.elements:
            pat = elem.strip("/")
            if not pat:
                continue
            if hier_path == pat or hier_path.startswith(pat + "/"):
                score = len(pat) + 1000
                if score > best_score:
                    best_score = score
                    best_dom = dom
            elif fnmatch.fnmatchcase(hier_path, pat):
                score = len(pat)
                if score > best_score:
                    best_score = score
                    best_dom = dom
    if best_dom is not None:
        return best_dom
    for dom in doc.domains.values():
        if dom.is_default or dom.include_scope:
            return dom
    return fallback_domain


def populate_power_domains(
    doc: PowerIntentDocument,
    design: DesignIR,
) -> dict[str, PowerDomainSpec]:
    """Auto-populate ``power_domain_name`` & ``power_domain_island`` on instances, nets, and pins."""
    _finalize_power_domains(doc)
    fallback = PowerDomainSpec(
        name="PD_DEFAULT",
        island_name="island_default_1V",
        nominal_voltage=1.0,
        is_always_on=True,
        is_switchable=False,
        is_default=True,
    )

    inst_domain_by_hier: dict[str, PowerDomainSpec] = {}
    pin_domains: dict[str, dict[str, str]] = {}
    top_mod = design.get_top_module()

    # 1) Annotate every instance in hierarchy (leaf & hierarchical)
    for hier_path, inst, _sub in design.iter_hierarchy():
        dom = _match_domain_for_hier_path(hier_path, doc, fallback)
        inst_domain_by_hier[hier_path] = dom
        inst.attributes["power_domain_name"] = dom.name
        inst.attributes["power_domain"] = dom.name
        inst.attributes["power_domain_island"] = dom.island_name or dom.name
        inst.attributes["power_domain_always_on"] = dom.is_always_on

        for pin_name in inst.connections:
            pin_path = f"{hier_path}/{pin_name}"
            pin_domains[pin_path] = {
                "power_domain_name": dom.name,
                "power_domain_island": dom.island_name or dom.name,
            }

    # 2) Annotate nets & module ports per module using connected instances/domain scope
    for mod in design.modules.values():
        net_touched_domains: dict[str, list[PowerDomainSpec]] = {}
        # Derive module scope domain when instantiated uniquely or from top
        mod_scope_dom = _match_domain_for_hier_path("", doc, fallback)
        if mod.name == top_mod.name:
            mod_prefix = ""
        else:
            matching_parent = next((hp for hp, _, sm in design.iter_hierarchy() if sm is mod), "")
            mod_prefix = matching_parent
            if matching_parent and matching_parent in inst_domain_by_hier:
                mod_scope_dom = inst_domain_by_hier[matching_parent]

        for inst in mod.instances.values():
            hp = f"{mod_prefix}/{inst.name}" if mod_prefix else inst.name
            idom = inst_domain_by_hier.get(hp) or _match_domain_for_hier_path(hp, doc, mod_scope_dom)
            for refs in inst.connections.values():
                for ref in refs:
                    if not ref.is_constant:
                        net_touched_domains.setdefault(ref.net_name, []).append(idom)

        for nname, net in mod.nets.items():
            doms = net_touched_domains.get(nname) or [mod_scope_dom]
            primary = doms[0]
            distinct_names = list(dict.fromkeys(d.name for d in doms))
            distinct_islands = list(dict.fromkeys(d.island_name or d.name for d in doms))
            net.attributes["power_domain_name"] = primary.name
            net.attributes["power_domain_island"] = primary.island_name or primary.name
            if len(distinct_names) > 1:
                net.attributes["cross_domain_names"] = distinct_names
                net.attributes["cross_domain_islands"] = distinct_islands
            else:
                net.attributes.pop("cross_domain_names", None)
                net.attributes.pop("cross_domain_islands", None)

        # Update module Ports (frozen dataclass requires replace())
        for pname, port in list(mod.ports.items()):
            net_doms = net_touched_domains.get(pname)
            pdom = net_doms[0] if net_doms else mod_scope_dom
            attrs = dict(port.attributes)
            attrs["power_domain_name"] = pdom.name
            attrs["power_domain_island"] = pdom.island_name or pdom.name
            mod.ports[pname] = replace(port, attributes=tuple(sorted(attrs.items())))
            full_port = f"{mod_prefix}/{pname}" if mod_prefix else pname
            pin_domains[full_port] = {
                "power_domain_name": pdom.name,
                "power_domain_island": pdom.island_name or pdom.name,
            }

    design.attributes["pin_power_domains"] = pin_domains
    design.attributes["power_domains"] = {k: v.to_dict() for k, v in doc.domains.items()}
    return doc.domains


def _has_isolation_covering(doc: PowerIntentDocument, src_dom: str, dst_dom: str) -> bool:
    for rule in doc.isolation_rules.values():
        if rule.from_domain and rule.to_domain:
            if rule.from_domain == src_dom and rule.to_domain == dst_dom:
                return True
        elif rule.domain in (src_dom, dst_dom):
            return True
    return False


def _has_level_shifter_covering(doc: PowerIntentDocument, src_dom: str, dst_dom: str) -> bool:
    for rule in doc.level_shifters.values():
        if rule.from_domain and rule.to_domain:
            if (rule.from_domain == src_dom and rule.to_domain == dst_dom) or (
                rule.from_domain == dst_dom and rule.to_domain == src_dom
            ):
                return True
        elif rule.domain in (src_dom, dst_dom):
            return True
    return False


def check_power_domains(
    doc: PowerIntentDocument,
    design: DesignIR | None,
    *,
    scan_modes: Mapping[str, ScanMode] | None = None,
    raise_on_error: bool = False,
) -> list[PowerCheckFinding]:
    """Run ``V1``–``V6`` power-aware DRC and cross-domain scan-chain checks."""
    findings: list[PowerCheckFinding] = []

    # Rule V3 & V4: Check isolation and retention control definitions
    for irule in doc.isolation_rules.values():
        dom = doc.domains.get(irule.domain)
        if (dom is None or dom.is_switchable) and not irule.isolation_signal:
            findings.append(
                PowerCheckFinding(
                    rule_id="V3",
                    severity="Error",
                    message=(
                        f"Isolation rule '{irule.name}' on switchable domain '{irule.domain}' "
                        "lacks an isolation_signal control."
                    ),
                    domain=irule.domain,
                )
            )

    for rrule in doc.retention_rules.values():
        if not rrule.save_signal or not rrule.restore_signal:
            findings.append(
                PowerCheckFinding(
                    rule_id="V4",
                    severity="Error",
                    message=(
                        f"Retention rule '{rrule.name}' on domain '{rrule.domain}' "
                        "requires both save_signal and restore_signal controls."
                    ),
                    domain=rrule.domain,
                )
            )

    if design is not None:
        if doc.options.get("auto_populate_attributes", True):
            populate_power_domains(doc, design)

        # Rule V1 & V2: Check cross-domain / cross-island nets in every module
        for mod in design.modules.values():
            for nname, net in mod.nets.items():
                cross_doms = net.attributes.get("cross_domain_names")
                if not isinstance(cross_doms, list) or len(cross_doms) < 2:
                    continue
                src_d, dst_d = cross_doms[0], cross_doms[1]
                d_src = doc.domains.get(src_d)
                d_dst = doc.domains.get(dst_d)

                # V1: Cross-domain with at least one switchable domain needs isolation
                if ((d_src and d_src.is_switchable) or (d_dst and d_dst.is_switchable)) and not _has_isolation_covering(
                    doc, src_d, dst_d
                ):
                    findings.append(
                        PowerCheckFinding(
                            rule_id="V1",
                            severity="Error",
                            message=(
                                f"Net '{mod.name}/{nname}' crosses power domains {src_d} -> {dst_d} "
                                "without a covering isolation cell/rule."
                            ),
                            instances=(nname,),
                            domain=src_d,
                        )
                    )

                # V2: Cross voltage island needs level shifter
                cross_islands = net.attributes.get("cross_domain_islands", [])
                if len(cross_islands) >= 2 and not _has_level_shifter_covering(doc, src_d, dst_d):
                    findings.append(
                        PowerCheckFinding(
                            rule_id="V2",
                            severity="Error",
                            message=(
                                f"Net '{mod.name}/{nname}' crosses voltage islands "
                                f"({cross_islands[0]} -> {cross_islands[1]}) without a level shifter rule."
                            ),
                            instances=(nname,),
                            domain=dst_d,
                        )
                    )

        # Rule V6: Scan chains spanning multiple switchable domains without splitting
        hier_map = {hp: inst for hp, inst, _ in design.iter_hierarchy()}
        for mname, sm in (scan_modes or {}).items():
            for ch in sm.chains:
                elem_paths = list(ch.element_names) if hasattr(ch, "element_names") and ch.element_names else []
                # Fallback scan via instance attributes matching chain_name when element_names isn't populated
                if not elem_paths:
                    for hp, inst in hier_map.items():
                        if inst.attributes.get("chain_name") == ch.name:
                            elem_paths.append(hp)
                ch_doms: list[str] = []
                for ep in elem_paths:
                    inst = hier_map.get(ep)
                    if inst is not None and "power_domain_name" in inst.attributes:
                        dname = str(inst.attributes["power_domain_name"])
                        if dname not in ch_doms:
                            ch_doms.append(dname)
                if len(ch_doms) > 1:
                    findings.append(
                        PowerCheckFinding(
                            rule_id="V6",
                            severity="Error",
                            message=(
                                f"Scan chain '{ch.name}' in mode '{mname}' spans multiple power domains "
                                f"({', '.join(ch_doms)}) without per-domain chain splitting."
                            ),
                            instances=tuple(elem_paths),
                            domain=ch_doms[0],
                        )
                    )

    if findings and raise_on_error:
        lines = [f"[{f.rule_id}] {f.message}" for f in findings]
        raise ConstraintError(
            "Power-domain DRC check failed:\n  - " + "\n  - ".join(lines),
            code="CONS-003",
        )
    return findings


def format_upf_summary(doc: PowerIntentDocument) -> str:
    """Format a human-readable UPF/CPF power architecture summary."""
    lines = [
        f"PowerIntent ({doc.format_kind.upper()}): domains={len(doc.domains)} "
        f"isolation_rules={len(doc.isolation_rules)} level_shifters={len(doc.level_shifters)} "
        f"retention_rules={len(doc.retention_rules)}"
    ]
    for dom in sorted(doc.domains.values(), key=lambda d: d.name):
        lines.append(
            f"  Domain {dom.name}: island={dom.island_name} voltage={dom.nominal_voltage}V "
            f"switchable={dom.is_switchable} supply={dom.primary_supply}"
        )
    return "\n".join(lines)


class UpfManager:
    """Manages loaded UPF/CPF power intent, attribute tagging & V-rule verification."""

    def __init__(self) -> None:
        self.document = PowerIntentDocument()
        self.findings: list[PowerCheckFinding] = []

    def reset(self) -> None:
        self.document = PowerIntentDocument()
        self.findings.clear()

    def read_power_intent(
        self,
        source: str | Path,
        *,
        fmt: str = "upf",
        is_text: bool = False,
        design: DesignIR | None = None,
    ) -> PowerIntentDocument:
        if is_text:
            text = str(source)
            fname = "<inline>"
        else:
            p = Path(source)
            if not p.is_file():
                raise ConstraintError(
                    f"{fmt.upper()} file not found: '{p}'.",
                    code="CONS-004",
                )
            text = p.read_text(encoding="utf-8")
            fname = str(p)

        self.document = (
            parse_cpf_text(text, filename=fname)
            if fmt.lower() == "cpf"
            else parse_upf_text(text, filename=fname)
        )
        self.findings.clear()
        if design is not None and self.document.options.get("auto_populate_attributes", True):
            populate_power_domains(self.document, design)
        return self.document

    def populate_design(self, design: DesignIR) -> dict[str, PowerDomainSpec]:
        return populate_power_domains(self.document, design)

    def check_domains(
        self,
        design: DesignIR | None,
        *,
        scan_modes: Mapping[str, ScanMode] | None = None,
        raise_on_error: bool = False,
    ) -> list[PowerCheckFinding]:
        self.findings = check_power_domains(
            self.document,
            design,
            scan_modes=scan_modes,
            raise_on_error=raise_on_error,
        )
        return self.findings

    def write_summary(self, path: str | Path | None = None, *, replace: bool = False) -> str:
        summary = format_upf_summary(self.document)
        if path is not None:
            dest = Path(path)
            if dest.exists() and not replace:
                raise ConstraintError(
                    f"UPF summary file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CONS-004",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(summary + "\n", encoding="utf-8")
        return summary


__all__ = [
    "IsolationRuleSpec",
    "LevelShifterRuleSpec",
    "MappedExceptionCone",
    "PowerCheckFinding",
    "PowerDomainSpec",
    "PowerIntentDocument",
    "PowerSupplyNetSpec",
    "RetentionRuleSpec",
    "SdcCaseAnalysisSpec",
    "SdcClockSpec",
    "SdcDocument",
    "SdcGeneratedClockSpec",
    "SdcManager",
    "SdcTimingException",
    "SupplyStateSpec",
    "UpfManager",
    "check_power_domains",
    "check_sdc_consistency",
    "extract_sdc_from_design",
    "format_sdc",
    "format_upf_summary",
    "map_sdc_exceptions_to_flat_model",
    "parse_cpf_text",
    "parse_sdc_text",
    "parse_upf_text",
    "populate_power_domains",
]
