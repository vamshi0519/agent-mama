"""Unified error taxonomy and Tessent-compatible diagnostic formatting.

Layer 0 module: depends solely on Python standard library modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Severity(str, Enum):
    """Diagnostic severity levels matching Tessent Shell reporting."""

    ERROR = "Error"
    WARNING = "Warning"
    NOTE = "Note"
    INFO = "Info"


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Source file and location span for HDL/script/config cross-probing."""

    file: str | None = None
    line: int | None = None
    col: int | None = None

    def format(self) -> str:
        """Render a compact file:line:col string when location info is present."""
        if not self.file:
            return ""
        if self.line is None:
            return self.file
        if self.col is None:
            return f"{self.file}:{self.line}"
        return f"{self.file}:{self.line}:{self.col}"


class AgentMamaError(Exception):
    """Base exception for all Agent MAMA subsystems."""

    default_code = "MAMA-000"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        severity: Severity = Severity.ERROR,
        span: SourceSpan | None = None,
        hint: str | None = None,
    ) -> None:
        self.message = message
        self.code = code or self.default_code
        self.severity = severity
        self.span = span
        self.hint = hint
        super().__init__(self.format_tessent())

    def format_tessent(self) -> str:
        """Format this diagnostic in Tessent transcript style (`// Error: ...`)."""
        loc = self.span.format() if self.span else ""
        loc_suffix = f" ({loc})" if loc else ""
        base = f"// {self.severity.value}: [{self.code}] {self.message}{loc_suffix}"
        if self.hint:
            return f"{base}\n// Note: {self.hint}"
        return base


# --- Stage A: Knowledge & Session ---


class KnowledgeError(AgentMamaError):
    """Errors loading or querying Tessent command/DRC knowledge bases."""

    default_code = "KB-001"


# --- Stage B: Cell Libraries ---


class LibraryError(AgentMamaError):
    """Errors parsing or resolving `.tcelllib`, `.lib`, or Verilog cell models."""

    default_code = "LIB-001"


# --- Stage C: Verilog/SV Compiler, Elaboration & Synthesis ---


class VerilogSyntaxError(AgentMamaError):
    """Preprocessing or parsing syntax error in Verilog/SystemVerilog input."""

    default_code = "VLOG-001"


class ElaborationError(AgentMamaError):
    """Module resolution, parameter, generate, or connectivity elaboration error."""

    default_code = "ELAB-001"


class SynthesisError(AgentMamaError):
    """Native RTL-to-Gate lowering, tech-mapping, or equivalence error."""

    default_code = "SYNTH-001"


# --- Stage D: Tessent Shell, Tcl & TSDB ---


class TessentCommandError(AgentMamaError):
    """Invalid command, ambiguous minimum-typing prefix, or bad switch value."""

    default_code = "CMD-001"


class TessentContextError(AgentMamaError):
    """Command disallowed in the active Tessent context (`set_context`)."""

    default_code = "CTX-001"


class TessentModeError(AgentMamaError):
    """Command disallowed in the active system mode (`SETUP`/`ANALYSIS`/`INSERTION`)."""

    default_code = "MODE-001"


class TclRuntimeError(AgentMamaError):
    """Tcl lexer, evaluator, variable, proc, or control-flow runtime error."""

    default_code = "TCL-001"


class TsdbError(AgentMamaError):
    """Tessent Shell Data Base (`tsdb_outdir/`) read/write/consistency error."""

    default_code = "TSDB-001"


# --- Stage E: Constraints & Procedures ---


class ConstraintError(AgentMamaError):
    """Invalid SDC, UPF/CPF, ScanDEF, `.tcd`, or configuration specification."""

    default_code = "CONS-001"


class ProcfileError(AgentMamaError):
    """Invalid `.testproc` timeplate or test procedure definition."""

    default_code = "PROC-001"


# --- Stage F–G: Flattening, DRC & Scan Insertion ---


class FlatteningError(AgentMamaError):
    """Model flattening failure (`FN`/`FP`/`FG` structural issues)."""

    default_code = "FLAT-001"


class DrcViolationError(AgentMamaError):
    """Design Rule Check violation blocking phase transition or ATPG."""

    default_code = "DRC-001"


class ScanInsertionError(AgentMamaError):
    """Testability fix or multi-mode scan chain stitching error."""

    default_code = "SCAN-001"


# --- Stages H–I: ATPG & Pattern I/O ---


class AtpgError(AgentMamaError):
    """Fault generation, fault simulation, or deterministic ATPG failure."""

    default_code = "ATPG-001"


class PatternFormatError(AgentMamaError):
    """STIL, WGL, ASCII `.pat`, binary, `.patdb`, or Verilog TB I/O error."""

    default_code = "PAT-001"


# --- Stage J: Native Simulation & Mismatch Diagnosis ---


class SimulationError(AgentMamaError):
    """Native 4-state event-driven simulation or testbench execution failure."""

    default_code = "SIM-001"


class SdfTimingError(AgentMamaError):
    """IEEE 1497 SDF parsing or timing annotation/setup-hold check failure."""

    default_code = "SDF-001"


# --- Stages K–L: Plugins, Visualizer & Multi-Agent System ---


class PluginError(AgentMamaError):
    """DFT IP plugin registration, validation, or execution error."""

    default_code = "PLUG-001"


class VisualizerError(AgentMamaError):
    """Tessent Visualizer backend server or IPC bridge error."""

    default_code = "VIZ-001"


class AgentOrchestrationError(AgentMamaError):
    """Multi-agent orchestration or deterministic/LLM provider error."""

    default_code = "AGENT-001"


class ShellExitRequest(Exception):
    """Control-flow signal raised by ``exit [code]`` or ``quit [code]`` in Tessent Shell."""

    def __init__(self, code: int = 0) -> None:
        self.code = int(code)
        super().__init__(f"Shell exit requested with code {self.code}")


__all__ = [
    "AgentMamaError",
    "AgentOrchestrationError",
    "AtpgError",
    "ConstraintError",
    "DrcViolationError",
    "ElaborationError",
    "FlatteningError",
    "KnowledgeError",
    "LibraryError",
    "PatternFormatError",
    "PluginError",
    "ProcfileError",
    "ScanInsertionError",
    "SdfTimingError",
    "Severity",
    "ShellExitRequest",
    "SimulationError",
    "SourceSpan",
    "SynthesisError",
    "TclRuntimeError",
    "TessentCommandError",
    "TessentContextError",
    "TessentModeError",
    "TsdbError",
    "VerilogSyntaxError",
    "VisualizerError",
]
