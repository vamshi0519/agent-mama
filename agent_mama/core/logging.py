"""Minimal unified logging foundation for Agent MAMA."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TextIO

from .exceptions import ConfigurationError

ROOT_LOGGER_NAME = "agent_mama"
_DEFAULT_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_NO_TS_FORMAT = "%(levelname)-8s | %(name)s | %(message)s"

_VALID_LEVELS: dict[str, int] = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}


def resolve_log_level(level: int | str) -> int:
    """Validate and normalize a logging level name or integer."""
    if isinstance(level, bool):
        raise ConfigurationError(
            f"Invalid log level: {level!r}.",
            hint="Use one of DEBUG, INFO, WARNING, ERROR, CRITICAL.",
        )
    if isinstance(level, int):
        if level < 0:
            raise ConfigurationError(
                f"Log level must be non-negative, got {level}.",
                hint="Use a standard Python logging level such as logging.INFO.",
            )
        return level
    if isinstance(level, str):
        normalized = level.strip().upper()
        if normalized in _VALID_LEVELS:
            return _VALID_LEVELS[normalized]
    raise ConfigurationError(
        f"Unsupported log level: {level!r}.",
        hint="Valid log levels are DEBUG, INFO, WARNING, ERROR, CRITICAL.",
    )


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a logger scoped under the ``agent_mama`` logger hierarchy."""
    if not name or name == ROOT_LOGGER_NAME:
        return logging.getLogger(ROOT_LOGGER_NAME)
    if name.startswith(f"{ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}")


def configure_logging(
    level: int | str = logging.INFO,
    *,
    stream: TextIO | None = None,
    log_file: str | Path | None = None,
    include_timestamp: bool = True,
) -> logging.Logger:
    """Configure the root ``agent_mama`` logger consistently.

    Replaces any previously attached handlers on the package root logger so
    repeated calls remain idempotent without duplicating log lines.
    """
    resolved_level = resolve_log_level(level)
    logger = logging.getLogger(ROOT_LOGGER_NAME)

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    logger.setLevel(resolved_level)
    logger.propagate = False

    fmt = _DEFAULT_FORMAT if include_timestamp else _NO_TS_FORMAT
    formatter = logging.Formatter(fmt)

    stream_handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    stream_handler.setLevel(resolved_level)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_file is not None:
        target = Path(log_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(target, encoding="utf-8")
        file_handler.setLevel(resolved_level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


__all__ = [
    "ROOT_LOGGER_NAME",
    "configure_logging",
    "get_logger",
    "resolve_log_level",
]
