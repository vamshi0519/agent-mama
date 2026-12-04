"""Agent MAMA — Standalone Tessent-compatible Design-for-Test platform."""

from __future__ import annotations

from agent_mama.core import (
    AgentMamaError,
    ApplicationError,
    ConfigurationError,
    InternalFailureError,
    ROOT_LOGGER_NAME,
    ValidationError,
    configure_logging,
    get_logger,
)

__version__ = "0.1.0"
PACKAGE_BOUNDARIES: tuple[str, ...] = (
    "core",
    "dft",
    "atpg",
    "sim",
    "shell",
    "agents",
    "ui",
    "knowledge",
)

__all__ = [
    "AgentMamaError",
    "ApplicationError",
    "ConfigurationError",
    "InternalFailureError",
    "PACKAGE_BOUNDARIES",
    "ROOT_LOGGER_NAME",
    "ValidationError",
    "__version__",
    "configure_logging",
    "get_logger",
]
