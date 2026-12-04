"""Core foundation package for Agent MAMA.

Establishes the unified error taxonomy and logging foundation in Phase 01, and
serves as the package boundary for future design/library IR, parsers,
elaboration, synthesis, constraints, and TSDB subsystems.
"""

from __future__ import annotations

from .exceptions import (
    AgentMamaError,
    ApplicationError,
    ConfigurationError,
    InternalFailureError,
    ValidationError,
)
from .logging import (
    ROOT_LOGGER_NAME,
    configure_logging,
    get_logger,
    resolve_log_level,
)

__all__ = [
    "AgentMamaError",
    "ApplicationError",
    "ConfigurationError",
    "InternalFailureError",
    "ROOT_LOGGER_NAME",
    "ValidationError",
    "configure_logging",
    "get_logger",
    "resolve_log_level",
]
