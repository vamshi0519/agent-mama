"""Unified logging and Tessent transcript formatting utilities.

Layer 0 module: depends solely on Python standard library modules.
"""

from __future__ import annotations

import logging
from pathlib import Path
import sys
from typing import TextIO

ROOT_LOGGER_NAME = "agent_mama"

_LEVEL_PREFIXES: dict[int, str] = {
    logging.CRITICAL: "// Error:",
    logging.ERROR: "// Error:",
    logging.WARNING: "// Warning:",
    logging.INFO: "// Note:",
    logging.DEBUG: "// Debug:",
}


class TessentFormatter(logging.Formatter):
    """Formats log records with authentic Tessent transcript prefixes.

    Records emitted with ``extra={"tessent_raw": True}`` pass through verbatim
    (used for ``// command:`` echoes and tabular Tessent reports).
    """

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if getattr(record, "tessent_raw", False):
            return message
        prefix = _LEVEL_PREFIXES.get(record.levelno, "// Note:")
        lines = message.splitlines() or [""]
        formatted = "\n".join(
            f"{prefix} {line}" if idx == 0 else f"//       {line}"
            for idx, line in enumerate(lines)
        )
        if record.exc_info:
            formatted = f"{formatted}\n{self.formatException(record.exc_info)}"
        return formatted


def close_logging_handlers(logger_name: str = ROOT_LOGGER_NAME) -> None:
    """Flush, close, and detach all handlers from the given logger."""
    logger = logging.getLogger(logger_name)
    for handler in list(logger.handlers):
        try:
            handler.flush()
            handler.close()
        finally:
            logger.removeHandler(handler)


def configure_logging(
    *,
    level: int = logging.INFO,
    logfile: str | Path | None = None,
    screen_display: bool = True,
    stream: TextIO | None = None,
    append: bool = False,
) -> logging.Logger:
    """Configure the ``agent_mama`` root logger cleanly without handler leaks."""
    close_logging_handlers(ROOT_LOGGER_NAME)

    logger = logging.getLogger(ROOT_LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    formatter = TessentFormatter()

    if screen_display:
        console_handler = logging.StreamHandler(stream or sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    if logfile is not None:
        log_path = Path(logfile)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        file_handler = logging.FileHandler(log_path, mode=mode, encoding="utf-8")
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a namespaced logger under ``agent_mama``."""
    if not name or name == ROOT_LOGGER_NAME:
        return logging.getLogger(ROOT_LOGGER_NAME)
    if name.startswith(f"{ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}")


__all__ = [
    "ROOT_LOGGER_NAME",
    "TessentFormatter",
    "close_logging_handlers",
    "configure_logging",
    "get_logger",
]
