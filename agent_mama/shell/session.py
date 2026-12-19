"""Tessent Shell session state machine, context/mode guardrails, and transcript engine.

Layer 3 module: coordinates Layer 0 (errors, knowledge) and Layer 1 (core IR).
Must not import ``agent_mama.agents`` or ``agent_mama.ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from fnmatch import fnmatch
from pathlib import Path
import sys
from typing import Any, Callable, Iterable, TextIO

from agent_mama import __app_name__, __version__
from agent_mama.core.models import (
    DesignIR,
    DrcViolation,
    Fault,
    FlatModel,
    PatternSet,
    ScanMode,
)
from agent_mama.errors import (
    AgentMamaError,
    Severity,
    TessentCommandError,
    TessentContextError,
    TessentModeError,
)
from agent_mama.knowledge import (
    CommandKnowledgeBase,
    CommandSpec,
    DrcKnowledgeBase,
    DrcRuleSpec,
    get_default_commands_kb,
    get_default_drc_kb,
)


class SystemMode(str, Enum):
    """Tessent operational phase prompts."""

    SETUP = "setup"
    ANALYSIS = "analysis"
    INSERTION = "insertion"


class DesignLevelFlag(str, Enum):
    """RTL vs. gate-level context modifier (`-rtl` / `-no_rtl`)."""

    DEFAULT = "default"
    RTL = "rtl"
    NO_RTL = "no_rtl"


DFT_SUBCONTEXTS = frozenset(
    {
        None,
        "-scan",
        "-edt",
        "-test_points",
        "-ijtag",
        "-boundary_scan",
        "-memory_bist",
        "-logic_bist",
    }
)
PATTERNS_SUBCONTEXTS = frozenset(
    {
        None,
        "-scan",
        "-ijtag",
        "-scan_retargeting",
        "-scan_diagnosis",
        "-bscan",
        "-memory_bist",
        "-logic_bist",
    }
)


@dataclass(frozen=True, slots=True)
class ContextSpec:
    """Validated Tessent tool context (`set_context`)."""

    base: str = "dft"
    sub_context: str | None = None
    design_level: DesignLevelFlag = DesignLevelFlag.DEFAULT

    @property
    def context_string(self) -> str:
        """Canonical context string matching ``commands_kb.json`` / ``drc_kb.json``."""
        if self.sub_context:
            return f"{self.base} {self.sub_context}"
        return self.base

    @property
    def full_display(self) -> str:
        parts = [self.base]
        if self.sub_context:
            parts.append(self.sub_context)
        if self.design_level == DesignLevelFlag.RTL:
            parts.append("-rtl")
        elif self.design_level == DesignLevelFlag.NO_RTL:
            parts.append("-no_rtl")
        return " ".join(parts)

    def matches_allowed(self, allowed_contexts: tuple[str, ...]) -> bool:
        """Return True if this ContextSpec satisfies a command/DRC context list."""
        if "*" in allowed_contexts:
            return True
        if self.context_string in allowed_contexts:
            return True
        if self.base in allowed_contexts:
            return True
        if self.design_level == DesignLevelFlag.RTL and f"{self.base} -rtl" in allowed_contexts:
            return True
        if self.design_level == DesignLevelFlag.NO_RTL and f"{self.base} -no_rtl" in allowed_contexts:
            return True
        return False


class TranscriptLogger:
    """Manages Tessent ``// command:`` transcripts across screen and logfile."""

    def __init__(
        self,
        *,
        screen_display: bool = True,
        stream: TextIO | None = None,
        echo_commands: bool = True,
        timestamps: bool = True,
    ) -> None:
        self._screen_display = screen_display
        self._stream: TextIO | None = stream
        self._echo_commands = echo_commands
        self._timestamps = timestamps
        self._logfile_path: Path | None = None
        self._file_handle: TextIO | None = None
        self._history: deque[str] = deque(maxlen=2000)
        self._listeners: list[Callable[[str], None]] = []

    @property
    def history(self) -> tuple[str, ...]:
        """Return recent transcript lines recorded during this session."""
        return tuple(self._history)

    def add_listener(self, callback: Callable[[str], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    @property
    def screen_display(self) -> bool:
        return self._screen_display

    @property
    def logfile_path(self) -> Path | None:
        return self._logfile_path

    def set_screen_display(self, enabled: bool) -> None:
        """Enable or suppress transcript output to console stream."""
        self._screen_display = bool(enabled)

    def set_logfile_handling(
        self,
        logfile: str | Path,
        *,
        replace: bool = False,
        append: bool = False,
        commands: bool | None = None,
        timestamps: bool | None = None,
    ) -> Path:
        """Open/rotate transcript logfile and write Tessent session header."""
        target = Path(logfile)
        if target.exists() and not replace and not append:
            raise TessentCommandError(
                f"Logfile '{target}' already exists. Pass -replace or -append.",
                code="CMD-010",
            )

        if commands is not None:
            self._echo_commands = bool(commands)
        if timestamps is not None:
            self._timestamps = bool(timestamps)

        self.close()
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if (append and not replace) else "w"
        self._file_handle = target.open(mode, encoding="utf-8")
        self._logfile_path = target

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._write_line(
            f"//  {__app_name__} v{__version__}  Transcript started {stamp}",
            to_screen=False,
        )
        return target

    def _emit_target_stream(self) -> TextIO:
        return self._stream if self._stream is not None else sys.stdout

    def _write_line(self, text: str, *, to_screen: bool = True) -> None:
        line = text if text.endswith("\n") else f"{text}\n"
        self._history.append(line.rstrip("\n"))
        for cb in list(self._listeners):
            try:
                cb(line.rstrip("\n"))
            except Exception:
                pass
        if to_screen and self._screen_display:
            out = self._emit_target_stream()
            out.write(line)
            out.flush()
        if self._file_handle is not None:
            self._file_handle.write(line)
            self._file_handle.flush()

    def _stamp_suffix(self) -> str:
        if not self._timestamps:
            return ""
        return f" [{datetime.now().strftime('%H:%M:%S')}]"

    def log_command(self, command_line: str) -> None:
        """Echo an executed command in authentic ``// command:`` format."""
        if not self._echo_commands:
            return
        stamp = f"// [time:{datetime.now().strftime('%H:%M:%S')}]\n" if self._timestamps else ""
        self._write_line(f"{stamp}// command: {command_line.rstrip()}")

    def log_message(self, severity: Severity, message: str) -> None:
        """Emit a prefixed ``// Note:``, ``// Warning:``, or ``// Error:`` message."""
        lines = message.splitlines() or [""]
        prefix = f"// {severity.value}:{self._stamp_suffix()}"
        formatted = "\n".join(
            f"{prefix} {ln}" if idx == 0 else f"//       {ln}"
            for idx, ln in enumerate(lines)
        )
        self._write_line(formatted)

    def log_note(self, message: str) -> None:
        self.log_message(Severity.NOTE, message)

    def log_warning(self, message: str) -> None:
        self.log_message(Severity.WARNING, message)

    def log_error(self, message: str) -> None:
        self.log_message(Severity.ERROR, message)

    def log_raw(self, text: str) -> None:
        """Emit raw tabular reports or help text without adding a severity prefix."""
        self._write_line(text)

    def close(self) -> None:
        """Flush and close any open logfile handle."""
        if self._file_handle is not None:
            try:
                self._file_handle.flush()
                self._file_handle.close()
            finally:
                self._file_handle = None


@dataclass(slots=True)
class TessentSession:
    """Central runtime state machine for Tessent Shell and Visualizer sessions."""

    commands_kb: CommandKnowledgeBase = field(default_factory=get_default_commands_kb)
    drc_kb: DrcKnowledgeBase = field(default_factory=get_default_drc_kb)
    transcript: TranscriptLogger = field(default_factory=TranscriptLogger)

    context: ContextSpec = field(default_factory=lambda: ContextSpec(base="dft"))
    system_mode: SystemMode = SystemMode.SETUP
    tsdb_dir: Path = field(default_factory=lambda: Path("tsdb_outdir"))

    # Active design and derived artifacts
    design: DesignIR | None = None
    flat_model: FlatModel | None = None
    scan_modes: dict[str, ScanMode] = field(default_factory=dict)
    faults: list[Fault] = field(default_factory=list)
    pattern_set: PatternSet | None = None
    drc_violations: list[DrcViolation] = field(default_factory=list)

    # Guardrail flags & overrides
    unsaved_modules: bool = False
    unsaved_patterns: bool = False
    has_fatal_drc_errors: bool = False
    _entered_analysis: bool = False

    drc_handling_overrides: dict[str, str] = field(default_factory=dict)
    command_history: list[str] = field(default_factory=list)

    def __enter__(self) -> TessentSession:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Release transcript logfile resources."""
        self.transcript.close()

    @property
    def prompt(self) -> str:
        """Return authentic Tessent Shell prompt (`SETUP>`, `ANALYSIS>`, `INSERTION>`)."""
        return f"{self.system_mode.value.upper()}>"

    def record_command(self, command_line: str) -> None:
        """Record command in session history and emit ``// command:`` transcript line."""
        self.command_history.append(command_line)
        self.transcript.log_command(command_line)

    # ------------------------------------------------------------------
    # Context & Mode State Machine (M006)
    # ------------------------------------------------------------------

    def set_context(
        self,
        base: str,
        *,
        sub_context: str | None = None,
        rtl: bool = False,
        no_rtl: bool = False,
        force: bool = False,
    ) -> ContextSpec:
        """Validate and apply ``set_context`` combinations and dirty-state guardrails."""
        base_l = base.strip().lower()
        sub_norm: str | None = None
        if sub_context is not None and sub_context.strip():
            sub_norm = sub_context.strip().lower()
            if not sub_norm.startswith("-"):
                sub_norm = f"-{sub_norm}"

        if rtl and no_rtl:
            raise TessentCommandError(
                "Options -rtl and -no_rtl are mutually exclusive.",
                code="CMD-011",
            )

        if base_l == "dft":
            if sub_norm not in DFT_SUBCONTEXTS:
                raise TessentContextError(
                    f"Invalid sub-context '{sub_context}' for 'dft'.",
                    code="CTX-002",
                )
            dlevel = (
                DesignLevelFlag.RTL
                if rtl
                else DesignLevelFlag.NO_RTL
                if no_rtl
                else DesignLevelFlag.DEFAULT
            )
        elif base_l == "patterns":
            if rtl or no_rtl:
                raise TessentContextError(
                    "Options -rtl and -no_rtl are only valid in 'dft' context.",
                    code="CTX-003",
                )
            if sub_norm == "-boundary_scan":
                sub_norm = "-bscan"
            if sub_norm not in PATTERNS_SUBCONTEXTS:
                raise TessentContextError(
                    f"Invalid sub-context '{sub_context}' for 'patterns'.",
                    code="CTX-004",
                )
            dlevel = DesignLevelFlag.DEFAULT
        else:
            raise TessentContextError(
                f"Unknown Tessent context '{base}'. Expected 'dft' or 'patterns'.",
                code="CTX-001",
            )

        if (self.unsaved_modules or self.unsaved_patterns) and not force:
            raise TessentModeError(
                "Cannot switch context while unsaved modules or patterns exist without -force.",
                code="MODE-002",
                hint="Save design/patterns first or pass force=True (-force).",
            )

        self.context = ContextSpec(base=base_l, sub_context=sub_norm, design_level=dlevel)
        self.system_mode = SystemMode.SETUP
        self._entered_analysis = False
        self.transcript.log_note(f"Context set to '{self.context.full_display}' ({self.prompt}).")
        return self.context

    def set_system_mode(
        self,
        target: SystemMode | str,
        *,
        force: bool = False,
        ignore_errors: bool = False,
    ) -> SystemMode:
        """Transition between ``SETUP``, ``ANALYSIS``, and ``INSERTION`` with guardrails."""
        target_mode = target if isinstance(target, SystemMode) else SystemMode(str(target).strip().lower())
        current = self.system_mode

        if target_mode == current:
            self.transcript.log_note(f"Already in {self.prompt} mode.")
            return current

        # INSERTION is strictly illegal in patterns* contexts.
        if target_mode == SystemMode.INSERTION and self.context.base != "dft":
            raise TessentModeError(
                f"System mode INSERTION is not valid in context '{self.context.context_string}'.",
                code="MODE-003",
            )

        if target_mode == SystemMode.ANALYSIS:
            if self.design is None:
                raise TessentModeError(
                    "Cannot transition to ANALYSIS without a loaded current design (G1).",
                    code="G1",
                    hint="Load a design and call set_current_design in SETUP mode first.",
                )
            if self.has_fatal_drc_errors and not (force or ignore_errors):
                raise TessentModeError(
                    "Cannot transition to ANALYSIS: unresolved fatal DRC errors exist.",
                    code="MODE-004",
                    hint="Resolve DRC errors, downgrade overridable rules, or pass -ignore_errors/-force.",
                )
            self.system_mode = SystemMode.ANALYSIS
            self._entered_analysis = True

        elif target_mode == SystemMode.INSERTION:
            if current == SystemMode.SETUP and not self._entered_analysis and not force:
                raise TessentModeError(
                    "Cannot jump directly from SETUP to INSERTION without running ANALYSIS first.",
                    code="MODE-005",
                    hint="Transition to ANALYSIS (check_design_rules) first or pass -force.",
                )
            if self.design is None and not force:
                raise TessentModeError(
                    "Cannot transition to INSERTION without a loaded current design.",
                    code="G1",
                )
            if self.has_fatal_drc_errors and not force:
                raise TessentModeError(
                    "Cannot transition to INSERTION with unresolved fatal DRC errors.",
                    code="MODE-006",
                )
            self.system_mode = SystemMode.INSERTION

        elif target_mode == SystemMode.SETUP:
            if (self.unsaved_modules or self.unsaved_patterns) and not force:
                raise TessentModeError(
                    "Unsaved modified modules or patterns exist; save them or pass -force to return to SETUP.",
                    code="MODE-007",
                )
            if force:
                self.unsaved_modules = False
                self.unsaved_patterns = False
            self.system_mode = SystemMode.SETUP
            self._entered_analysis = False

        self.transcript.log_note(f"System mode changed from {current.value.upper()} to {self.prompt}.")
        return self.system_mode

    def reset_design(self, *, force: bool = False) -> None:
        """Reset derived flat/DRC/scan/ATPG state and return to SETUP mode."""
        if (self.unsaved_modules or self.unsaved_patterns) and not force:
            raise TessentModeError(
                "Cannot reset_design while unsaved modules or patterns exist without -force.",
                code="MODE-008",
            )
        self.flat_model = None
        self.scan_modes.clear()
        self.faults.clear()
        self.pattern_set = None
        self.drc_violations.clear()
        self.unsaved_modules = False
        self.unsaved_patterns = False
        self.has_fatal_drc_errors = False
        self._entered_analysis = False
        self.system_mode = SystemMode.SETUP
        self.transcript.log_note("Design state reset; session returned to SETUP>.")

    def delete_design(self, *, force: bool = False) -> None:
        """Delete loaded design and all derived state from memory."""
        self.reset_design(force=force)
        self.design = None
        self.transcript.log_note("Current design deleted from memory.")

    def validate_command(self, name_or_prefix: str) -> CommandSpec:
        """Resolve a command and enforce active context and system mode rules."""
        spec = self.commands_kb.resolve_command(name_or_prefix)
        if not self.context.matches_allowed(spec.contexts):
            raise TessentContextError(
                f"Command '{spec.name}' is not allowed in context '{self.context.context_string}'.",
                code="CTX-001",
                hint=f"Valid contexts: {', '.join(spec.contexts)}",
            )
        if self.system_mode.value not in spec.modes:
            raise TessentModeError(
                f"Command '{spec.name}' is not allowed in {self.prompt} mode.",
                code="MODE-001",
                hint=f"Valid modes: {', '.join(m.upper() for m in spec.modes)}",
            )
        return spec

    # ------------------------------------------------------------------
    # DRC Handling & Offline Help / Reporting (M008)
    # ------------------------------------------------------------------

    def set_drc_handling(self, rule_id: str, handling: str) -> str:
        """Configure severity override for a DRC rule using KB policy checks."""
        validated = self.drc_kb.validate_handling_override(rule_id, handling)
        canon_id = self.drc_kb.get_rule(rule_id).rule_id
        self.drc_handling_overrides[canon_id] = validated
        self.transcript.log_note(f"DRC rule {canon_id} handling set to {validated}.")
        return validated

    def get_drc_handling(self, rule_id: str) -> str:
        """Return effective handling (session override or KB default) for a rule."""
        spec = self.drc_kb.get_rule(rule_id)
        return self.drc_handling_overrides.get(spec.rule_id, spec.default_handling)

    def help(self, target: str | None = None) -> str:
        """Return offline Tessent command help (exact, prefix, wildcard, or summary)."""
        if target is None or not target.strip():
            by_chap: dict[str, int] = {}
            for spec in self.commands_kb.commands.values():
                by_chap[spec.chapter] = by_chap.get(spec.chapter, 0) + 1
            lines = [
                f"{__app_name__} v{__version__} Offline Help ({self.commands_kb.command_count} commands)",
                f"Active Context: {self.context.full_display} | Mode: {self.prompt}",
                "Chapters:",
            ]
            for chap in sorted(by_chap):
                lines.append(f"  {chap}: {by_chap[chap]} commands")
            lines.append("Use `help <command>` or `help <wildcard*>` for details.")
            return "\n".join(lines)

        token = target.strip()
        if "*" in token or "?" in token:
            pat = token.lower()
            matches = [
                spec
                for name, spec in self.commands_kb.commands.items()
                if fnmatch(name, pat)
            ]
            if not matches:
                raise TessentCommandError(
                    f"No commands match pattern '{token}'.",
                    code="CMD-001",
                )
            lines = [f"Commands matching '{token}' ({len(matches)}):"]
            for spec in matches:
                lines.append(f"  {spec.name:<34} [{spec.chapter}] {spec.summary}")
            return "\n".join(lines)

        return self.commands_kb.format_help(token)

    def report_drc_rules(
        self,
        rule_id: str | None = None,
        *,
        family: str | None = None,
        handling: str | None = None,
        context: str | None = None,
    ) -> str:
        """Return offline DRC rule metadata or a filtered Tessent tabular report."""
        if rule_id is not None:
            spec = self.drc_kb.get_rule(rule_id)
            effective = self.get_drc_handling(spec.rule_id)
            base_help = self.drc_kb.format_rule_help(spec.rule_id)
            return f"{base_help}\nCurrent Handling: {effective}"

        ctx_filter = self.context.context_string if context == "current" else context
        rules: list[DrcRuleSpec] = self.drc_kb.list_rules(
            family=family,
            context=ctx_filter,
        )
        if handling is not None:
            target_h = handling.strip().capitalize()
            rules = [r for r in rules if self.get_drc_handling(r.rule_id) == target_h]

        lines = [
            f"DRC Rules Report ({len(rules)} rules)",
            f"{'Rule':<10} {'Family':<10} {'Default':<8} {'Current':<8} {'Ovrd':<5} Title",
            "-" * 88,
        ]
        for rule in rules:
            curr = self.get_drc_handling(rule.rule_id)
            ov = "Yes" if rule.overridable else "No"
            lines.append(
                f"{rule.rule_id:<10} {rule.family:<10} {rule.default_handling:<8} {curr:<8} {ov:<5} {rule.title}"
            )
        return "\n".join(lines)

    def set_logfile_handling(
        self,
        logfile: str | Path,
        *,
        replace: bool = False,
        append: bool = False,
        commands: bool | None = None,
        timestamps: bool | None = None,
    ) -> Path:
        return self.transcript.set_logfile_handling(
            logfile,
            replace=replace,
            append=append,
            commands=commands,
            timestamps=timestamps,
        )

    def set_screen_display(self, enabled: bool) -> None:
        self.transcript.set_screen_display(enabled)

    def handle_error(self, exc: AgentMamaError) -> None:
        """Log a structured AgentMamaError to transcript without swallowing context."""
        self.transcript.log_raw(exc.format_tessent())


__all__ = [
    "ContextSpec",
    "DFT_SUBCONTEXTS",
    "DesignLevelFlag",
    "PATTERNS_SUBCONTEXTS",
    "SystemMode",
    "TessentSession",
    "TranscriptLogger",
]
