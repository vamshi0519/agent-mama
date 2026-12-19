"""Test Procedure File (``.testproc`` / ``.proc``) Parser, Validator, Simulator & Generator.

Phase 31 (Stage E Part 3 / Milestone M039) implementation.
Strictly **Layer 1**: depends solely on Python stdlib, Layer 0 (``agent_mama.errors``),
and sibling Layer 1 modules (``models``, ``tcd_engine``). Must not import ``dft``,
``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from agent_mama.core.models import DesignIR, PinDirection, ScanMode
from agent_mama.core.tcd_engine import TcdCoreDescription
from agent_mama.errors import ProcfileError, SourceSpan

STANDARD_PROCEDURE_NAMES: frozenset[str] = frozenset(
    {
        "test_setup",
        "load_unload",
        "shift",
        "capture",
        "seq_transparent",
        "test_end",
        "shadow_observe",
    }
)

_WILDCARD_PINS: frozenset[str] = frozenset(
    {"_pi", "pi", "_po", "po", "_si", "si", "_so", "so", "_clk", "clk_all", "_all"}
)


# =============================================================================
# Data Models & Statement AST
# =============================================================================


@dataclass(slots=True)
class PulseSpec:
    """Clock or strobe pulse timing inside a timeplate period."""

    pin: str
    offset: float
    width: float
    off_state: str = "0"
    polarity: str = "1"

    def active_value(self) -> str:
        return "0" if self.off_state == "1" else "1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "pin": self.pin,
            "offset": self.offset,
            "width": self.width,
            "off_state": self.off_state,
            "polarity": self.polarity,
        }


@dataclass(slots=True)
class TimeplateSpec:
    """Cycle period and pin-timing waveforms for Tessent test procedures."""

    name: str
    period: float = 100.0
    force_pi: float = 0.0
    measure_po: float = 40.0
    pulses: dict[str, PulseSpec] = field(default_factory=dict)
    offsets: dict[str, float] = field(default_factory=dict)
    resolution: str = "1ns"
    time_unit: str = "ns"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "period": self.period,
            "force_pi": self.force_pi,
            "measure_po": self.measure_po,
            "pulses": {k: v.to_dict() for k, v in self.pulses.items()},
            "offsets": dict(self.offsets),
            "resolution": self.resolution,
            "time_unit": self.time_unit,
        }


@dataclass(frozen=True, slots=True)
class ForceStmt:
    """Drive a pin or wildcard vector to a target logic value."""

    pin: str
    value: str
    time: float | None = None


@dataclass(frozen=True, slots=True)
class MeasureStmt:
    """Strobe a primary/scan output pin."""

    pin: str
    value: str = "X"
    time: float | None = None


@dataclass(frozen=True, slots=True)
class PulseStmt:
    """Apply a timeplate-defined pulse waveform to a clock/control pin."""

    pin: str
    polarity: str | None = None


@dataclass(frozen=True, slots=True)
class CycleStmt:
    """Explicit tester cycle enclosing ordered pin actions."""

    actions: tuple[ForceStmt | MeasureStmt | PulseStmt, ...] = ()
    timeplate_ref: str | None = None
    repeat: int = 1
    comment: str | None = None


@dataclass(frozen=True, slots=True)
class ApplyStmt:
    """Execute a nested procedure repeatedly (primarily ``apply shift``)."""

    target: str = "shift"
    count: int = 1
    pad_values: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CallStmt:
    """Invoke another named procedure or Named Capture Procedure (NCP)."""

    procedure_name: str
    args: tuple[str, ...] = ()


ProcStatement = ForceStmt | MeasureStmt | PulseStmt | CycleStmt | ApplyStmt | CallStmt


@dataclass(slots=True)
class ProcedureSpec:
    """Single ``procedure <name>`` block or Named Capture Procedure (NCP)."""

    name: str
    kind: str = "standard"  # standard | named_capture | custom
    timeplate_name: str | None = None
    statements: list[ProcStatement] = field(default_factory=list)
    mode_scope: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "timeplate_name": self.timeplate_name,
            "statement_count": len(self.statements),
            "mode_scope": self.mode_scope,
            "attributes": dict(self.attributes),
        }


@dataclass(slots=True)
class ProcFileDocument:
    """Complete parsed or generated ``.testproc`` document."""

    timeplates: dict[str, TimeplateSpec] = field(default_factory=dict)
    procedures: dict[str, ProcedureSpec] = field(default_factory=dict)
    capture_procedures: dict[str, ProcedureSpec] = field(default_factory=dict)
    pin_constraints: dict[str, str] = field(default_factory=dict)
    shift_constraints: dict[str, str] = field(default_factory=dict)
    capture_constraints: dict[str, str] = field(default_factory=dict)
    test_setup_sequences: list[tuple[str, str]] = field(default_factory=list)
    options: dict[str, Any] = field(
        default_factory=lambda: {
            "default_period": 100.0,
            "launch_capture_ratio": 1,
            "occ_capture_cycles": 2,
            "atpg_timing_mode": "standard",
            "external_capture_mode": "auto",
        }
    )
    source_file: Path | None = None

    def get_procedure(self, name: str) -> ProcedureSpec | None:
        return self.procedures.get(name) or self.capture_procedures.get(name)


# =============================================================================
# Cycle-Accurate Waveform Simulation Data Models
# =============================================================================


@dataclass(frozen=True, slots=True)
class TimingEvent:
    """Single timestamped signal transition or strobe inside one tester cycle."""

    time_ns: float
    pin: str
    action: str  # force | measure | pulse_rise | pulse_fall
    value: str


@dataclass(slots=True)
class CycleWaveform:
    """Simulated waveforms and strobes for one tester cycle."""

    cycle_index: int
    period: float
    timeplate_name: str
    procedure_name: str
    events: tuple[TimingEvent, ...] = ()
    end_pin_states: dict[str, str] = field(default_factory=dict)
    sampled_measures: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class WaveformTimeline:
    """Full multi-cycle simulation waveform across procedures/patterns."""

    cycles: list[CycleWaveform] = field(default_factory=list)
    total_duration_ns: float = 0.0
    pin_history: dict[str, tuple[tuple[float, str], ...]] = field(default_factory=dict)

    @property
    def cycle_count(self) -> int:
        return len(self.cycles)


# =============================================================================
# Lexer & Parser for Tessent `.testproc` / `.proc` Files
# =============================================================================


@dataclass(frozen=True, slots=True)
class _Tok:
    kind: str  # IDENT | NUMBER | STRING | LBRACE | RBRACE | SEMI | EQ | COMMA | LPAREN | RPAREN
    value: str
    line: int
    col: int


def _tokenize_procfile(text: str, *, filename: str | None = None) -> list[_Tok]:
    tokens: list[_Tok] = []
    i = 0
    n = len(text)
    line = 1
    col = 1

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if ch == "\n":
            i += 1
            line += 1
            col = 1
            continue
        # // line comment or # script comment
        if text.startswith("//", i) or ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        # /* block comment */
        if text.startswith("/*", i):
            start_line, start_col = line, col
            end = text.find("*/", i + 2)
            if end < 0:
                raise ProcfileError(
                    "Unterminated block comment in test procedure file.",
                    code="PROC-001",
                    span=SourceSpan(file=filename, line=start_line, col=start_col),
                )
            chunk = text[i : end + 2]
            line += chunk.count("\n")
            if "\n" in chunk:
                col = len(chunk.rsplit("\n", 1)[-1]) + 1
            else:
                col += len(chunk)
            i = end + 2
            continue

        single = {
            "{": "LBRACE",
            "}": "RBRACE",
            ";": "SEMI",
            "=": "EQ",
            ",": "COMMA",
            "(": "LPAREN",
            ")": "RPAREN",
        }.get(ch)
        if single is not None:
            tokens.append(_Tok(single, ch, line, col))
            i += 1
            col += 1
            continue

        if ch in ('"', "'"):
            q = ch
            start_col = col
            i += 1
            col += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                    col += 2
                    continue
                if c == q:
                    i += 1
                    col += 1
                    closed = True
                    break
                if c == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                buf.append(c)
                i += 1
            if not closed:
                raise ProcfileError(
                    "Unterminated string literal in test procedure file.",
                    code="PROC-001",
                    span=SourceSpan(file=filename, line=line, col=start_col),
                )
            tokens.append(_Tok("STRING", "".join(buf), line, start_col))
            continue

        start_col = col
        j = i
        while j < n and text[j] not in " \t\r\n{};=,()'\"":
            if text.startswith("//", j) or text.startswith("/*", j):
                break
            j += 1
        word = text[i:j]
        kind = "IDENT"
        try:
            float(word)
            kind = "NUMBER"
        except ValueError:
            pass
        tokens.append(_Tok(kind, word, line, start_col))
        col += len(word)
        i = j

    return tokens


class _ProcParser:
    def __init__(self, tokens: list[_Tok], *, filename: str | None = None) -> None:
        self.tokens = tokens
        self.pos = 0
        self.filename = filename

    def _eof(self) -> bool:
        return self.pos >= len(self.tokens)

    def _peek(self, offset: int = 0) -> _Tok | None:
        idx = self.pos + offset
        return self.tokens[idx] if 0 <= idx < len(self.tokens) else None

    def _next(self) -> _Tok:
        if self._eof():
            raise ProcfileError(
                "Unexpected end of test procedure file.",
                code="PROC-001",
                span=SourceSpan(file=self.filename),
            )
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _err(self, msg: str, tok: _Tok | None = None) -> ProcfileError:
        span = SourceSpan(
            file=self.filename,
            line=tok.line if tok else None,
            col=tok.col if tok else None,
        )
        return ProcfileError(msg, code="PROC-001", span=span)

    def _expect_semi(self) -> None:
        tok = self._peek()
        if tok is not None and tok.kind == "SEMI":
            self._next()

    def _read_stmt_words(self) -> list[_Tok]:
        words: list[_Tok] = []
        while not self._eof():
            t = self._peek()
            assert t is not None
            if t.kind == "SEMI":
                self._next()
                break
            if t.kind == "RBRACE":
                break
            if t.kind == "IDENT" and t.value.lower() == "end":
                break
            if t.kind in ("EQ", "COMMA", "LPAREN", "RPAREN"):
                self._next()
                continue
            words.append(self._next())
        return words

    @staticmethod
    def _parse_float(tok: _Tok, context: str) -> float:
        raw = tok.value.rstrip("nNsSpP")
        try:
            return float(raw)
        except ValueError as exc:
            raise ProcfileError(
                f"Expected numeric value in {context}, got '{tok.value}'.",
                code="PROC-002",
                span=SourceSpan(line=tok.line, col=tok.col),
            ) from exc

    def parse(self) -> ProcFileDocument:
        doc = ProcFileDocument()
        while not self._eof():
            tok = self._peek()
            assert tok is not None
            kw = tok.value.lower()
            if kw == "timeplate":
                tp = self._parse_timeplate()
                doc.timeplates[tp.name] = tp
            elif kw in ("procedure", "named_capture_procedure", "capture_procedure"):
                is_ncp = kw != "procedure"
                proc = self._parse_procedure(force_ncp=is_ncp)
                if proc.kind == "named_capture":
                    doc.capture_procedures[proc.name] = proc
                else:
                    doc.procedures[proc.name] = proc
            elif kw in ("set", "set_time_scale", "set_pin_constraint", "pin_constraint"):
                words = self._read_stmt_words()
                if len(words) >= 3 and words[0].value.lower() in ("set_pin_constraint", "pin_constraint"):
                    doc.pin_constraints[words[1].value] = words[2].value
            elif kw == "period":
                words = self._read_stmt_words()
                if len(words) >= 2:
                    doc.options["default_period"] = self._parse_float(words[1], "default period")
            elif tok.kind == "SEMI":
                self._next()
            else:
                raise self._err(f"Unexpected top-level token '{tok.value}' in test procedure file.", tok)
        return doc

    def _consume_block_open(self) -> str:
        """Consume '=' or '{' opening a timeplate/procedure/cycle block and return closing mode ('end' or 'brace')."""
        tok = self._peek()
        if tok is None:
            raise self._err("Expected '=' or '{' to start block.")
        if tok.kind == "EQ":
            self._next()
            return "end"
        if tok.kind == "LBRACE":
            self._next()
            return "brace"
        raise self._err(f"Expected '{{' or '=' before '{tok.value}'.", tok)

    def _at_block_close(self, mode: str) -> bool:
        tok = self._peek()
        if tok is None:
            raise self._err("Unterminated block before EOF.")
        if mode == "brace":
            return tok.kind == "RBRACE"
        return tok.kind == "IDENT" and tok.value.lower() == "end"

    def _consume_block_close(self, mode: str) -> None:
        tok = self._next()
        if mode == "end":
            self._expect_semi()
        elif tok.kind != "RBRACE":
            raise self._err(f"Expected closing '}}' got '{tok.value}'.", tok)

    def _parse_timeplate(self) -> TimeplateSpec:
        self._next()  # timeplate
        name_tok = self._next()
        tp = TimeplateSpec(name=name_tok.value)
        close_mode = self._consume_block_open()

        while not self._at_block_close(close_mode):
            if self._peek() and self._peek().kind == "SEMI":  # type: ignore[union-attr]
                self._next()
                continue
            words = self._read_stmt_words()
            if not words:
                continue
            head = words[0].value.lower()
            if head == "period":
                if len(words) < 2:
                    raise self._err("Missing value for timeplate 'period'.", words[0])
                tp.period = self._parse_float(words[1], "timeplate period")
            elif head in ("force_pi", "forcepi"):
                if len(words) < 2:
                    raise self._err("Missing offset for timeplate 'force_pi'.", words[0])
                tp.force_pi = self._parse_float(words[1], "timeplate force_pi")
            elif head in ("measure_po", "measurepo"):
                if len(words) < 2:
                    raise self._err("Missing offset for timeplate 'measure_po'.", words[0])
                tp.measure_po = self._parse_float(words[1], "timeplate measure_po")
            elif head in ("pulse", "pulse_clock"):
                if len(words) < 4:
                    raise self._err("timeplate 'pulse' requires '<pin> <offset> <width>'.", words[0])
                pin = words[1].value
                off = self._parse_float(words[2], "pulse offset")
                wid = self._parse_float(words[3], "pulse width")
                off_st = "0"
                pol = "1"
                if len(words) >= 5:
                    hint = words[4].value.lower()
                    if hint in ("0", "1"):
                        pol = hint
                        off_st = "1" if pol == "0" else "0"
                    elif hint == "active_low":
                        pol = "0"
                        off_st = "1"
                tp.pulses[pin] = PulseSpec(pin=pin, offset=off, width=wid, off_state=off_st, polarity=pol)
            elif head == "offset":
                if len(words) < 3:
                    raise self._err("timeplate 'offset' requires '<pin> <time>'.", words[0])
                tp.offsets[words[1].value] = self._parse_float(words[2], "timeplate offset")
            elif head == "resolution":
                if len(words) >= 2:
                    tp.resolution = words[1].value
            elif head == "condition":
                if len(words) >= 3:
                    tp.offsets.setdefault(words[1].value, 0.0)
            else:
                raise self._err(f"Unknown timeplate statement '{words[0].value}'.", words[0])

        self._consume_block_close(close_mode)
        return tp

    def _parse_procedure(self, *, force_ncp: bool = False) -> ProcedureSpec:
        self._next()  # procedure / capture_procedure
        name_tok = self._next()
        name = name_tok.value

        # Optional argument tokens before '{' or '=' (e.g., mode tag or args)
        header_args: list[str] = []
        while self._peek() and self._peek().kind not in ("LBRACE", "EQ"):  # type: ignore[union-attr]
            t = self._next()
            if t.kind not in ("LPAREN", "RPAREN", "COMMA"):
                header_args.append(t.value)

        kind = "named_capture" if (force_ncp or (name not in STANDARD_PROCEDURE_NAMES and "capture" in name.lower())) else (
            "standard" if name in STANDARD_PROCEDURE_NAMES else "custom"
        )
        proc = ProcedureSpec(name=name, kind=kind)
        if header_args:
            proc.mode_scope = header_args[0]

        close_mode = self._consume_block_open()
        while not self._at_block_close(close_mode):
            tok = self._peek()
            assert tok is not None
            if tok.kind == "SEMI":
                self._next()
                continue
            kw = tok.value.lower()
            if kw == "cycle":
                proc.statements.append(self._parse_cycle())
                continue

            words = self._read_stmt_words()
            if not words:
                continue
            head = words[0].value.lower()
            if head == "timeplate":
                if len(words) < 2:
                    raise self._err("Missing timeplate name in procedure.", words[0])
                proc.timeplate_name = words[1].value
            elif head == "mode":
                if len(words) >= 2:
                    proc.mode_scope = words[1].value
            elif head == "apply":
                if len(words) < 2:
                    raise self._err("Missing target in 'apply' statement.", words[0])
                target = words[1].value
                count = 1
                if len(words) >= 3:
                    try:
                        count = int(float(words[2].value))
                    except ValueError:
                        raise self._err(f"Invalid apply count '{words[2].value}'.", words[2])
                proc.statements.append(ApplyStmt(target=target, count=count))
            elif head == "call":
                if len(words) < 2:
                    raise self._err("Missing procedure name in 'call'.", words[0])
                proc.statements.append(
                    CallStmt(
                        procedure_name=words[1].value,
                        args=tuple(w.value for w in words[2:]),
                    )
                )
            elif head in ("force", "force_pi", "measure", "measure_po", "pulse", "condition"):
                proc.statements.append(self._words_to_pin_stmt(words))
            else:
                raise self._err(f"Unknown procedure statement '{words[0].value}'.", words[0])

        self._consume_block_close(close_mode)
        return proc

    def _words_to_pin_stmt(self, words: list[_Tok]) -> ForceStmt | MeasureStmt | PulseStmt:
        head = words[0].value.lower()
        if head == "force_pi":
            tval = self._parse_float(words[1], "force_pi") if len(words) >= 2 else None
            return ForceStmt(pin="_pi", value="X", time=tval)
        if head == "measure_po":
            tval = self._parse_float(words[1], "measure_po") if len(words) >= 2 else None
            return MeasureStmt(pin="_po", value="X", time=tval)
        if head in ("force", "condition"):
            if len(words) == 2 and words[1].value.lower() in ("_pi", "pi"):
                return ForceStmt(pin="_pi", value="X")
            if len(words) < 3:
                raise self._err(f"'{head}' requires '<pin> <value>'.", words[0])
            tval = self._parse_float(words[3], "force time") if len(words) >= 4 else None
            return ForceStmt(pin=words[1].value, value=words[2].value, time=tval)
        if head == "measure":
            if len(words) == 2 and words[1].value.lower() in ("_po", "po"):
                return MeasureStmt(pin="_po", value="X")
            if len(words) < 2:
                raise self._err("'measure' requires '<pin> [value]'.", words[0])
            val = words[2].value if len(words) >= 3 else "X"
            tval = self._parse_float(words[3], "measure time") if len(words) >= 4 else None
            return MeasureStmt(pin=words[1].value, value=val, time=tval)
        # pulse
        if len(words) < 2:
            raise self._err("'pulse' requires '<pin>'.", words[0])
        pol = words[2].value if len(words) >= 3 else None
        return PulseStmt(pin=words[1].value, polarity=pol)

    def _parse_cycle(self) -> CycleStmt:
        self._next()  # cycle
        tp_ref: str | None = None
        repeat = 1
        while self._peek() and self._peek().kind not in ("LBRACE", "SEMI"):  # type: ignore[union-attr]
            t = self._next()
            if t.kind == "NUMBER":
                repeat = max(1, int(float(t.value)))
            elif t.kind not in ("LPAREN", "RPAREN", "COMMA"):
                tp_ref = t.value

        # Bare "cycle;" (wait / idle cycle)
        if self._peek() and self._peek().kind == "SEMI":  # type: ignore[union-attr]
            self._next()
            return CycleStmt(actions=(), timeplate_ref=tp_ref, repeat=repeat)

        close_mode = self._consume_block_open()
        actions: list[ForceStmt | MeasureStmt | PulseStmt] = []
        while not self._at_block_close(close_mode):
            if self._peek() and self._peek().kind == "SEMI":  # type: ignore[union-attr]
                self._next()
                continue
            words = self._read_stmt_words()
            if not words:
                continue
            head = words[0].value.lower()
            if head not in ("force", "force_pi", "measure", "measure_po", "pulse", "condition"):
                raise self._err(f"Invalid action '{words[0].value}' inside cycle block.", words[0])
            actions.append(self._words_to_pin_stmt(words))

        self._consume_block_close(close_mode)
        self._expect_semi()
        return CycleStmt(actions=tuple(actions), timeplate_ref=tp_ref, repeat=repeat)


def parse_procfile_text(text: str, *, filename: str | None = None) -> ProcFileDocument:
    """Parse Tessent ``.testproc`` / ``.proc`` text into a :class:`ProcFileDocument`."""
    tokens = _tokenize_procfile(text, filename=filename)
    doc = _ProcParser(tokens, filename=filename).parse()
    if filename:
        doc.source_file = Path(filename)
    return doc


# =============================================================================
# Canonical Formatter
# =============================================================================


def _format_num(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:g}"


def _format_pin_stmt(stmt: ForceStmt | MeasureStmt | PulseStmt, indent: str) -> str:
    if isinstance(stmt, ForceStmt):
        if stmt.time is not None:
            return f"{indent}force {stmt.pin} {stmt.value} {_format_num(stmt.time)};"
        return f"{indent}force {stmt.pin} {stmt.value};"
    if isinstance(stmt, MeasureStmt):
        if stmt.time is not None:
            return f"{indent}measure {stmt.pin} {stmt.value} {_format_num(stmt.time)};"
        return f"{indent}measure {stmt.pin} {stmt.value};"
    if stmt.polarity is not None:
        return f"{indent}pulse {stmt.pin} {stmt.polarity};"
    return f"{indent}pulse {stmt.pin};"


def format_procfile(doc: ProcFileDocument) -> str:
    """Serialize a :class:`ProcFileDocument` into canonical Tessent ``.testproc`` syntax."""
    lines: list[str] = ["// Tessent Test Procedure File (generated by Agent MAMA)", ""]

    for pin, val in sorted(doc.pin_constraints.items()):
        lines.append(f"pin_constraint {pin} {val};")
    if doc.pin_constraints:
        lines.append("")

    for tp in doc.timeplates.values():
        lines.append(f"timeplate {tp.name} {{")
        lines.append(f"  resolution {tp.resolution};")
        lines.append(f"  period {_format_num(tp.period)};")
        lines.append(f"  force_pi {_format_num(tp.force_pi)};")
        lines.append(f"  measure_po {_format_num(tp.measure_po)};")
        for off_pin, off_t in sorted(tp.offsets.items()):
            lines.append(f"  offset {off_pin} {_format_num(off_t)};")
        for pulse in tp.pulses.values():
            lines.append(
                f"  pulse {pulse.pin} {_format_num(pulse.offset)} {_format_num(pulse.width)} {pulse.polarity};"
            )
        lines.append("}")
        lines.append("")

    all_procs = [*doc.procedures.values(), *doc.capture_procedures.values()]
    for proc in all_procs:
        kw = "named_capture_procedure" if proc.kind == "named_capture" else "procedure"
        scope = f" {proc.mode_scope}" if proc.mode_scope else ""
        lines.append(f"{kw} {proc.name}{scope} {{")
        if proc.timeplate_name:
            lines.append(f"  timeplate {proc.timeplate_name};")
        for stmt in proc.statements:
            if isinstance(stmt, CycleStmt):
                hdr_parts = ["cycle"]
                if stmt.timeplate_ref:
                    hdr_parts.append(stmt.timeplate_ref)
                if stmt.repeat != 1:
                    hdr_parts.append(str(stmt.repeat))
                if not stmt.actions:
                    lines.append(f"  {' '.join(hdr_parts)};")
                else:
                    lines.append(f"  {' '.join(hdr_parts)} {{")
                    for act in stmt.actions:
                        lines.append(_format_pin_stmt(act, "    "))
                    lines.append("  }")
            elif isinstance(stmt, ApplyStmt):
                suffix = f" {stmt.count}" if stmt.count != 1 else ""
                lines.append(f"  apply {stmt.target}{suffix};")
            elif isinstance(stmt, CallStmt):
                extra = f" {' '.join(stmt.args)}" if stmt.args else ""
                lines.append(f"  call {stmt.procedure_name}{extra};")
            else:
                lines.append(_format_pin_stmt(stmt, "  "))
        lines.append("}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# =============================================================================
# Timing, Semantic & Pin-Direction Validator
# =============================================================================


def _validate_single_timeplate(tp: TimeplateSpec) -> list[tuple[str, str]]:
    issues: list[tuple[str, str]] = []
    if tp.period <= 0.0:
        issues.append(("PROC-002", f"Timeplate '{tp.name}' must have period > 0 (got {tp.period})."))
        return issues
    if not (0.0 <= tp.force_pi < tp.period):
        issues.append(
            ("PROC-002", f"Timeplate '{tp.name}' force_pi={tp.force_pi} outside [0, {tp.period}).")
        )
    if not (0.0 <= tp.measure_po < tp.period):
        issues.append(
            ("PROC-002", f"Timeplate '{tp.name}' measure_po={tp.measure_po} outside [0, {tp.period}).")
        )
    for op, ot in tp.offsets.items():
        if not (0.0 <= ot < tp.period):
            issues.append(
                ("PROC-002", f"Timeplate '{tp.name}' offset '{op}'={ot} outside [0, {tp.period}).")
            )
    for pulse in tp.pulses.values():
        if pulse.offset < 0.0 or pulse.width <= 0.0:
            issues.append(
                (
                    "PROC-002",
                    f"Timeplate '{tp.name}' pulse '{pulse.pin}' invalid offset={pulse.offset}, width={pulse.width}.",
                )
            )
            continue
        if pulse.offset + pulse.width > tp.period:
            issues.append(
                (
                    "PROC-002",
                    f"Timeplate '{tp.name}' pulse '{pulse.pin}' end ({pulse.offset + pulse.width}) exceeds period {tp.period}.",
                )
            )
        # Measure-vs-clock-pulse race hazard
        if pulse.offset <= tp.measure_po <= pulse.offset + pulse.width:
            issues.append(
                (
                    "PROC-002",
                    f"Timing hazard in timeplate '{tp.name}': measure_po ({tp.measure_po}) "
                    f"overlaps pulse on '{pulse.pin}' [{pulse.offset}, {pulse.offset + pulse.width}].",
                )
            )
    return issues


def validate_procfile(
    doc: ProcFileDocument,
    design: DesignIR | None = None,
    *,
    check_timing: bool = True,
    raise_on_error: bool = False,
) -> tuple[bool, list[str]]:
    """Validate timeplate geometry, procedure references, call DAG, and optional DesignIR pin directions."""
    tagged_issues: list[tuple[str, str]] = []

    if check_timing:
        for tp in doc.timeplates.values():
            tagged_issues.extend(_validate_single_timeplate(tp))

    all_procs: dict[str, ProcedureSpec] = {**doc.procedures, **doc.capture_procedures}
    top_mod = design.get_top_module() if design is not None else None

    def _check_pin_stmt(stmt: ForceStmt | MeasureStmt | PulseStmt, proc_name: str, active_tp: TimeplateSpec | None) -> None:
        if isinstance(stmt, PulseStmt):
            if active_tp is not None and stmt.pin not in _WILDCARD_PINS and stmt.pin not in active_tp.pulses:
                tagged_issues.append(
                    (
                        "PROC-003",
                        f"Procedure '{proc_name}' pulses '{stmt.pin}' which has no pulse definition in timeplate '{active_tp.name}'.",
                    )
                )
        if top_mod is None or stmt.pin in _WILDCARD_PINS:
            return
        port = top_mod.ports.get(stmt.pin)
        if port is None:
            return
        if isinstance(stmt, (ForceStmt, PulseStmt)) and port.direction == PinDirection.OUTPUT:
            tagged_issues.append(
                (
                    "PROC-003",
                    f"Procedure '{proc_name}' drives/pulses OUTPUT port '{stmt.pin}'.",
                )
            )
        elif isinstance(stmt, MeasureStmt) and port.direction == PinDirection.INPUT:
            tagged_issues.append(
                (
                    "PROC-003",
                    f"Procedure '{proc_name}' measures INPUT-only port '{stmt.pin}'.",
                )
            )

    default_tp = next(iter(doc.timeplates.values()), None)
    for proc in all_procs.values():
        if proc.timeplate_name and proc.timeplate_name not in doc.timeplates:
            tagged_issues.append(
                ("PROC-003", f"Procedure '{proc.name}' references undefined timeplate '{proc.timeplate_name}'.")
            )
        active_tp = doc.timeplates.get(proc.timeplate_name) if proc.timeplate_name else default_tp

        for stmt in proc.statements:
            if isinstance(stmt, ApplyStmt):
                if stmt.target not in all_procs:
                    tagged_issues.append(
                        ("PROC-003", f"Procedure '{proc.name}' executes 'apply {stmt.target}', but '{stmt.target}' is undefined.")
                    )
            elif isinstance(stmt, CallStmt):
                if stmt.procedure_name not in all_procs:
                    tagged_issues.append(
                        ("PROC-003", f"Procedure '{proc.name}' calls undefined procedure '{stmt.procedure_name}'.")
                    )
            elif isinstance(stmt, CycleStmt):
                cyc_tp = active_tp
                if stmt.timeplate_ref:
                    if stmt.timeplate_ref not in doc.timeplates:
                        tagged_issues.append(
                            ("PROC-003", f"Cycle in '{proc.name}' references undefined timeplate '{stmt.timeplate_ref}'.")
                        )
                    else:
                        cyc_tp = doc.timeplates[stmt.timeplate_ref]
                for act in stmt.actions:
                    _check_pin_stmt(act, proc.name, cyc_tp)
            else:
                _check_pin_stmt(stmt, proc.name, active_tp)

    # Call-graph cycle detection
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs_calls(pname: str) -> None:
        if pname in visited or pname not in all_procs:
            return
        if pname in visiting:
            tagged_issues.append(("PROC-003", f"Recursive procedure call cycle involving '{pname}'."))
            return
        visiting.add(pname)
        for st in all_procs[pname].statements:
            if isinstance(st, CallStmt):
                _dfs_calls(st.procedure_name)
            elif isinstance(st, ApplyStmt):
                _dfs_calls(st.target)
        visiting.remove(pname)
        visited.add(pname)

    for pname in list(all_procs.keys()):
        _dfs_calls(pname)

    messages = [msg for _, msg in tagged_issues]
    if tagged_issues and raise_on_error:
        first_code, _ = tagged_issues[0]
        raise ProcfileError(
            "Test procedure validation failed:\n  - " + "\n  - ".join(messages),
            code=first_code,
        )
    return (len(messages) == 0, messages)


# =============================================================================
# Cycle-Accurate Waveform Simulator (Milestone M039)
# =============================================================================


def _simulate_cycle_actions(
    actions: Sequence[ForceStmt | MeasureStmt | PulseStmt],
    tp: TimeplateSpec,
    cycle_index: int,
    proc_name: str,
    pin_states: dict[str, str],
    *,
    shift_step: int | None = None,
    scan_in_vectors: Mapping[str, str] | None = None,
    pi_vectors: Mapping[str, str] | None = None,
    extra_forces: Mapping[str, str] | None = None,
) -> CycleWaveform:
    events: list[TimingEvent] = []
    sampled: dict[str, str] = {}

    if extra_forces:
        for p, v in extra_forces.items():
            pin_states[p] = v
            events.append(TimingEvent(time_ns=tp.force_pi, pin=p, action="force", value=v))

    for act in actions:
        if isinstance(act, ForceStmt):
            t_ev = act.time if act.time is not None else tp.offsets.get(act.pin, tp.force_pi)
            if act.pin in ("_pi", "pi") and pi_vectors:
                for pi_pin, pi_val in pi_vectors.items():
                    if extra_forces and pi_pin in extra_forces:
                        continue
                    pin_states[pi_pin] = pi_val
                    events.append(TimingEvent(time_ns=t_ev, pin=pi_pin, action="force", value=pi_val))
            else:
                val = act.value
                if act.pin in ("_si", "si") and scan_in_vectors and shift_step is not None:
                    for si_pin, vec in scan_in_vectors.items():
                        bit = vec[shift_step] if shift_step < len(vec) else val
                        pin_states[si_pin] = bit
                        events.append(TimingEvent(time_ns=t_ev, pin=si_pin, action="force", value=bit))
                else:
                    if scan_in_vectors and act.pin in scan_in_vectors and shift_step is not None:
                        vec = scan_in_vectors[act.pin]
                        if shift_step < len(vec):
                            val = vec[shift_step]
                    pin_states[act.pin] = val
                    events.append(TimingEvent(time_ns=t_ev, pin=act.pin, action="force", value=val))
        elif isinstance(act, MeasureStmt):
            t_ev = act.time if act.time is not None else tp.measure_po
            sampled[act.pin] = act.value
            events.append(TimingEvent(time_ns=t_ev, pin=act.pin, action="measure", value=act.value))
        elif isinstance(act, PulseStmt):
            ps = tp.pulses.get(act.pin)
            if ps is None:
                ps = PulseSpec(
                    pin=act.pin,
                    offset=tp.period * 0.5,
                    width=tp.period * 0.2,
                    off_state="1" if act.polarity == "0" else "0",
                    polarity=act.polarity or "1",
                )
            act_val = ps.active_value() if act.polarity is None else act.polarity
            off_val = ps.off_state
            pin_states[act.pin] = off_val
            events.append(TimingEvent(time_ns=ps.offset, pin=act.pin, action="pulse_rise", value=act_val))
            events.append(
                TimingEvent(time_ns=ps.offset + ps.width, pin=act.pin, action="pulse_fall", value=off_val)
            )
            pin_states[act.pin] = off_val

    events.sort(key=lambda e: (e.time_ns, e.pin, e.action))
    return CycleWaveform(
        cycle_index=cycle_index,
        period=tp.period,
        timeplate_name=tp.name,
        procedure_name=proc_name,
        events=tuple(events),
        end_pin_states=dict(pin_states),
        sampled_measures=sampled,
    )


def simulate_test_sequence(
    doc: ProcFileDocument,
    sequence: Sequence[str] = ("test_setup", "load_unload", "capture"),
    *,
    shift_count: int | None = None,
    scan_in_vectors: Mapping[str, str] | None = None,
    pi_vectors: Mapping[str, str] | None = None,
    initial_states: Mapping[str, str] | None = None,
) -> WaveformTimeline:
    """Simulate a sequence of procedures cycle-accurately into a :class:`WaveformTimeline`."""
    pin_states: dict[str, str] = {**doc.pin_constraints, **(dict(initial_states) if initial_states else {})}
    cycles: list[CycleWaveform] = []
    history_acc: dict[str, list[tuple[float, str]]] = {}
    elapsed_ns = 0.0
    default_tp = next(iter(doc.timeplates.values()), TimeplateSpec(name="default", period=float(doc.options.get("default_period", 100.0))))

    def _record_cycle(wf: CycleWaveform) -> None:
        nonlocal elapsed_ns
        cycles.append(wf)
        for ev in wf.events:
            if ev.action in ("force", "pulse_rise", "pulse_fall"):
                history_acc.setdefault(ev.pin, []).append((round(elapsed_ns + ev.time_ns, 6), ev.value))
        elapsed_ns += wf.period

    def _run_proc(
        pname: str,
        *,
        stack: set[str],
        shift_step: int | None = None,
    ) -> None:
        proc = doc.get_procedure(pname)
        if proc is None:
            raise ProcfileError(f"Cannot simulate undefined procedure '{pname}'.", code="PROC-003")
        if pname in stack:
            raise ProcfileError(f"Recursive procedure call detected while simulating '{pname}'.", code="PROC-003")
        stack.add(pname)
        active_tp = doc.timeplates.get(proc.timeplate_name) if proc.timeplate_name else default_tp
        if active_tp is None:
            active_tp = default_tp

        extra: dict[str, str] = {}
        if pname == "shift" or shift_step is not None:
            extra.update(doc.shift_constraints)
        elif pname == "capture" or proc.kind == "named_capture":
            extra.update(doc.capture_constraints)

        pending_flat: list[ForceStmt | MeasureStmt | PulseStmt] = []

        def _flush_pending() -> None:
            nonlocal pending_flat
            if pending_flat:
                wf = _simulate_cycle_actions(
                    pending_flat,
                    active_tp,
                    len(cycles),
                    pname,
                    pin_states,
                    shift_step=shift_step,
                    scan_in_vectors=scan_in_vectors,
                    pi_vectors=pi_vectors,
                    extra_forces=extra,
                )
                _record_cycle(wf)
                pending_flat = []

        for stmt in proc.statements:
            if isinstance(stmt, CycleStmt):
                _flush_pending()
                cyc_tp = doc.timeplates.get(stmt.timeplate_ref) if stmt.timeplate_ref else active_tp
                if cyc_tp is None:
                    cyc_tp = active_tp
                for _ in range(max(1, stmt.repeat)):
                    wf = _simulate_cycle_actions(
                        stmt.actions,
                        cyc_tp,
                        len(cycles),
                        pname,
                        pin_states,
                        shift_step=shift_step,
                        scan_in_vectors=scan_in_vectors,
                        pi_vectors=pi_vectors,
                        extra_forces=extra,
                    )
                    _record_cycle(wf)
            elif isinstance(stmt, ApplyStmt):
                _flush_pending()
                n_rep = shift_count if (stmt.target == "shift" and shift_count is not None) else stmt.count
                for step_i in range(max(1, n_rep)):
                    _run_proc(stmt.target, stack=stack, shift_step=step_i)
            elif isinstance(stmt, CallStmt):
                _flush_pending()
                _run_proc(stmt.procedure_name, stack=stack, shift_step=shift_step)
            else:
                pending_flat.append(stmt)

        _flush_pending()
        stack.remove(pname)

    for step_name in sequence:
        _run_proc(step_name, stack=set())

    return WaveformTimeline(
        cycles=cycles,
        total_duration_ns=round(elapsed_ns, 6),
        pin_history={k: tuple(v) for k, v in sorted(history_acc.items())},
    )


def simulate_procedure(
    doc: ProcFileDocument,
    proc_name: str,
    *,
    shift_count: int | None = None,
    scan_in_vectors: Mapping[str, str] | None = None,
    pi_vectors: Mapping[str, str] | None = None,
    initial_states: Mapping[str, str] | None = None,
) -> WaveformTimeline:
    """Simulate a single named procedure cycle-accurately."""
    return simulate_test_sequence(
        doc,
        sequence=(proc_name,),
        shift_count=shift_count,
        scan_in_vectors=scan_in_vectors,
        pi_vectors=pi_vectors,
        initial_states=initial_states,
    )


# =============================================================================
# TCD / DesignIR -> .testproc Synthesizer
# =============================================================================


def generate_procfile_from_design(
    design: DesignIR | None = None,
    *,
    scan_modes: Mapping[str, ScanMode] | None = None,
    core: TcdCoreDescription | None = None,
    period: float = 100.0,
    timeplate_name: str = "gen_tp1",
) -> ProcFileDocument:
    """Synthesize a clean, valid ``ProcFileDocument`` from ``DesignIR``, ``ScanMode``, or TCD."""
    doc = ProcFileDocument()
    doc.options["default_period"] = float(period)

    clocks: dict[str, dict[str, Any]] = {}
    dft_signals: dict[str, dict[str, Any]] = {}
    if design is not None:
        raw_clks = design.attributes.get("clocks")
        if isinstance(raw_clks, dict):
            clocks.update({k: dict(v) if isinstance(v, dict) else {} for k, v in raw_clks.items()})
        raw_sigs = design.attributes.get("dft_signals")
        if isinstance(raw_sigs, dict):
            dft_signals.update({k: dict(v) if isinstance(v, dict) else {} for k, v in raw_sigs.items()})

    if core is not None:
        for ck in core.clocks:
            clocks.setdefault(ck.pin, {"off_state": ck.off_state, "period": ck.period})
        for sm in core.scan_modes.values():
            for ck in sm.clocks:
                clocks.setdefault(ck.pin, {"off_state": ck.off_state, "period": ck.period})
            for se in sm.scan_enables:
                dft_signals.setdefault(
                    se.pin,
                    {"signal_type": "scan_enable", "active_polarity": 0 if se.active_polarity == "active_low" else 1},
                )
        for se in core.scan_enables:
            dft_signals.setdefault(
                se.pin,
                {"signal_type": "scan_enable", "active_polarity": 0 if se.active_polarity == "active_low" else 1},
            )

    pulses: dict[str, PulseSpec] = {}
    p_offset = round(period * 0.5, 4)
    p_width = round(period * 0.2, 4)
    for cname, meta in clocks.items():
        off_s = str(meta.get("off_state", "0"))
        pol = "0" if off_s == "1" else "1"
        pulses[cname] = PulseSpec(
            pin=cname,
            offset=p_offset,
            width=p_width,
            off_state=off_s,
            polarity=pol,
        )

    tp = TimeplateSpec(
        name=timeplate_name,
        period=float(period),
        force_pi=0.0,
        measure_po=round(period * 0.4, 4),  # Before clock active edge [0.5*P, 0.7*P]
        pulses=pulses,
    )
    doc.timeplates[timeplate_name] = tp

    # Determine shift length & scan enables/chains
    max_len = 1
    scan_ens: dict[str, str] = {}
    scan_ins: list[str] = []
    scan_outs: list[str] = []
    mode_enables: dict[str, str] = {}

    for sname, meta in dft_signals.items():
        if meta.get("signal_type") == "scan_enable":
            scan_ens[sname] = str(meta.get("active_polarity", "1"))
        elif meta.get("signal_type") in ("test_enable", "mode_enable"):
            mode_enables[sname] = str(meta.get("active_polarity", "1"))

    sc_attrs = design.attributes.get("scan_chains", {}) if design is not None else {}
    rst_forces: list[ForceStmt] = []
    if design is not None:
        raw_rsts = design.attributes.get("async_reset_signals")
        if isinstance(raw_rsts, Mapping):
            for rname, rmeta in sorted(raw_rsts.items()):
                off_s = str(rmeta.get("off_state", "0")) if isinstance(rmeta, Mapping) else "0"
                rst_forces.append(ForceStmt(pin=str(rname), value=off_s))

    for sm in (scan_modes or {}).values():
        for mk, mv in sm.mode_enable.items():
            mode_enables.setdefault(mk, mv)
        for ch in sm.chains:
            attr_len = 0
            if isinstance(sc_attrs, Mapping) and isinstance(sc_attrs.get(ch.name), Mapping):
                attr_len = int(sc_attrs[ch.name].get("length") or 0)
            max_len = max(max_len, max(1, ch.length, attr_len))
            if ch.scan_in not in scan_ins:
                scan_ins.append(ch.scan_in)
            if ch.scan_out not in scan_outs:
                scan_outs.append(ch.scan_out)
            if ch.scan_enable and ch.scan_enable not in scan_ens:
                scan_ens[ch.scan_enable] = "1"

    if core is not None:
        for ch in [*core.ungrouped_chains, *(c for m in core.scan_modes.values() for c in m.chains)]:
            max_len = max(max_len, ch.length)

    clk_init_forces = [ForceStmt(pin=c, value=p.off_state) for c, p in pulses.items()]
    mode_forces = [ForceStmt(pin=mp, value=mv) for mp, mv in sorted(mode_enables.items())]
    se_on_forces = [ForceStmt(pin=sp, value=sv) for sp, sv in sorted(scan_ens.items())]
    se_off_forces = [ForceStmt(pin=sp, value=("0" if sv == "1" else "1")) for sp, sv in sorted(scan_ens.items())]

    # 1. test_setup
    doc.procedures["test_setup"] = ProcedureSpec(
        name="test_setup",
        timeplate_name=timeplate_name,
        statements=[CycleStmt(actions=tuple([*clk_init_forces, *rst_forces, *mode_forces]))],
    )

    # 2. shift
    shift_actions: list[ForceStmt | MeasureStmt | PulseStmt] = [
        *se_on_forces,
        *rst_forces,
        *[ForceStmt(pin=si, value="X") for si in (scan_ins or ["_si"])],
        *[MeasureStmt(pin=so, value="X") for so in (scan_outs or ["_so"])],
        *[PulseStmt(pin=c) for c in pulses],
    ]
    doc.procedures["shift"] = ProcedureSpec(
        name="shift",
        timeplate_name=timeplate_name,
        statements=[CycleStmt(actions=tuple(shift_actions))],
    )

    # 3. load_unload
    doc.procedures["load_unload"] = ProcedureSpec(
        name="load_unload",
        timeplate_name=timeplate_name,
        statements=[
            CycleStmt(actions=tuple([*clk_init_forces, *rst_forces, *mode_forces, *se_on_forces])),
            ApplyStmt(target="shift", count=max_len),
        ],
    )

    # 4. capture (pulse at most one clock per cycle to avoid P9 multi-signal capture conflict)
    if pulses:
        cap_cycles = [
            CycleStmt(
                actions=tuple(
                    [*se_off_forces, *rst_forces, *mode_forces, ForceStmt(pin="_pi", value="X"), MeasureStmt(pin="_po", value="X"), PulseStmt(pin=c)]
                )
            )
            for c in pulses
        ]
    else:
        cap_cycles = [
            CycleStmt(
                actions=tuple([*se_off_forces, *rst_forces, *mode_forces, ForceStmt(pin="_pi", value="X"), MeasureStmt(pin="_po", value="X")])
            )
        ]
    doc.procedures["capture"] = ProcedureSpec(
        name="capture",
        timeplate_name=timeplate_name,
        statements=cap_cycles,
    )

    # 5. test_end
    doc.procedures["test_end"] = ProcedureSpec(
        name="test_end",
        timeplate_name=timeplate_name,
        statements=[CycleStmt(actions=tuple([*clk_init_forces, *se_off_forces]))],
    )

    return doc


# =============================================================================
# ProcfileManager
# =============================================================================


class ProcfileManager:
    """Manages active ``.testproc`` timeplates, procedures, NCPs, constraints & simulation."""

    def __init__(self) -> None:
        self.document = ProcFileDocument()

    def clear(self) -> None:
        self.document = ProcFileDocument()

    def read_procfile(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        replace: bool = True,
    ) -> ProcFileDocument:
        if is_text:
            parsed = parse_procfile_text(str(source), filename="<inline>")
        else:
            p = Path(source)
            if not p.is_file():
                raise ProcfileError(f"Procedure file not found: '{p}'.", code="PROC-004")
            parsed = parse_procfile_text(p.read_text(encoding="utf-8"), filename=str(p))

        if replace or not (self.document.timeplates or self.document.procedures or self.document.capture_procedures):
            self.document = parsed
        else:
            self.document.timeplates.update(parsed.timeplates)
            self.document.procedures.update(parsed.procedures)
            self.document.capture_procedures.update(parsed.capture_procedures)
            self.document.pin_constraints.update(parsed.pin_constraints)
        return self.document

    def write_procfile(
        self,
        path: str | Path | None = None,
        *,
        replace: bool = False,
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] | None = None,
        core: TcdCoreDescription | None = None,
    ) -> str:
        if not self.document.timeplates and not self.document.procedures:
            self.document = generate_procfile_from_design(
                design,
                scan_modes=scan_modes,
                core=core,
                period=float(self.document.options.get("default_period", 100.0)),
            )
        text = format_procfile(self.document)
        if path is not None:
            dest = Path(path)
            if dest.exists() and not replace:
                raise ProcfileError(
                    f"Procedure file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="PROC-004",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            self.document.source_file = dest
        return text

    def generate_from_design(
        self,
        design: DesignIR | None,
        *,
        scan_modes: Mapping[str, ScanMode] | None = None,
        core: TcdCoreDescription | None = None,
        period: float = 100.0,
    ) -> ProcFileDocument:
        self.document = generate_procfile_from_design(
            design, scan_modes=scan_modes, core=core, period=period
        )
        return self.document

    def add_timeplate(
        self,
        name: str,
        *,
        period: float = 100.0,
        force_pi: float = 0.0,
        measure_po: float = 40.0,
        pulses: Iterable[PulseSpec] = (),
        replace: bool = True,
    ) -> TimeplateSpec:
        if not replace and name in self.document.timeplates:
            raise ProcfileError(f"Timeplate '{name}' already exists.", code="PROC-002")
        tp = TimeplateSpec(
            name=name,
            period=float(period),
            force_pi=float(force_pi),
            measure_po=float(measure_po),
            pulses={p.pin: p for p in pulses},
        )
        self.document.timeplates[name] = tp
        return tp

    def add_procedure(
        self,
        name: str,
        *,
        timeplate_name: str | None = None,
        kind: str | None = None,
        statements: Sequence[ProcStatement] = (),
        body_text: str | None = None,
        replace: bool = True,
    ) -> ProcedureSpec:
        all_existing = {**self.document.procedures, **self.document.capture_procedures}
        if not replace and name in all_existing:
            raise ProcfileError(f"Procedure '{name}' already exists.", code="PROC-003")
        parsed_stmts = list(statements)
        if body_text:
            wrapped = f"procedure {name} {{\n{body_text}\n}}\n"
            tmp = parse_procfile_text(wrapped, filename="<inline_proc>")
            p_parsed = tmp.get_procedure(name)
            if p_parsed is not None:
                parsed_stmts = p_parsed.statements
                if timeplate_name is None:
                    timeplate_name = p_parsed.timeplate_name

        eff_kind = kind or ("standard" if name in STANDARD_PROCEDURE_NAMES else "custom")
        proc = ProcedureSpec(
            name=name,
            kind=eff_kind,
            timeplate_name=timeplate_name,
            statements=parsed_stmts,
        )
        if eff_kind == "named_capture":
            self.document.procedures.pop(name, None)
            self.document.capture_procedures[name] = proc
        else:
            self.document.capture_procedures.pop(name, None)
            self.document.procedures[name] = proc
        return proc

    def validate(
        self,
        design: DesignIR | None = None,
        *,
        check_timing: bool = True,
        raise_on_error: bool = False,
    ) -> tuple[bool, list[str]]:
        return validate_procfile(
            self.document,
            design=design,
            check_timing=check_timing,
            raise_on_error=raise_on_error,
        )


__all__ = [
    "ApplyStmt",
    "CallStmt",
    "CycleStmt",
    "CycleWaveform",
    "ForceStmt",
    "MeasureStmt",
    "ProcFileDocument",
    "ProcStatement",
    "ProcedureSpec",
    "ProcfileManager",
    "PulseSpec",
    "PulseStmt",
    "STANDARD_PROCEDURE_NAMES",
    "TimeplateSpec",
    "TimingEvent",
    "WaveformTimeline",
    "format_procfile",
    "generate_procfile_from_design",
    "parse_procfile_text",
    "simulate_procedure",
    "simulate_test_sequence",
    "validate_procfile",
]
