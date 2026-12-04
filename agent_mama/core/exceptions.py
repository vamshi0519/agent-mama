"""Unified error taxonomy for Agent MAMA.

Separates expected operational/user errors (:class:`ApplicationError`) from
unexpected internal failures (:class:`InternalFailureError`) while providing a
consistent, extensible message representation.
"""

from __future__ import annotations

from typing import Any


class AgentMamaError(Exception):
    """Base exception for all Agent MAMA errors."""

    default_code: str = "MAMA_ERROR"
    is_internal: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.code = code or self.default_code
        self.hint = hint
        self.details = dict(details) if details is not None else {}
        super().__init__(self.format_message())

    def format_message(self) -> str:
        """Return a consistent, human-readable error representation."""
        text = f"[{self.code}] {self.message}"
        if self.hint:
            text = f"{text} (Hint: {self.hint})"
        return text

    def __str__(self) -> str:
        return self.format_message()


class ApplicationError(AgentMamaError):
    """Expected operational, configuration, input, or domain error."""

    default_code: str = "APP_ERROR"
    is_internal: bool = False


class ConfigurationError(ApplicationError):
    """Error raised for invalid configuration, setup, or environment state."""

    default_code: str = "CONFIG_ERROR"


class ValidationError(ApplicationError):
    """Error raised when user input or structural data fails validation."""

    default_code: str = "VALIDATION_ERROR"


class InternalFailureError(AgentMamaError):
    """Unexpected internal invariant violation or unrecoverable engine fault."""

    default_code: str = "INTERNAL_ERROR"
    is_internal: bool = True


__all__ = [
    "AgentMamaError",
    "ApplicationError",
    "ConfigurationError",
    "ValidationError",
    "InternalFailureError",
]
