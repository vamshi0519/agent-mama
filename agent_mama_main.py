"""Unified CLI and desktop launcher entrypoint for Agent MAMA and Tessent Shell."""

from __future__ import annotations

import sys
from typing import Sequence

from agent_mama.cli import (
    TessentBatchResult,
    build_cli_parser as _build_cli_parser,
    normalize_cli_flags as _normalize_tessent_flags,
    run_batch_session,
    run_cli,
    verify_package_imports,
)


def build_parser(*, tessent_mode: bool = False):
    """Create the argument parser for ``agent-mama`` or ``tessent`` CLI."""
    return _build_cli_parser(tessent_mode=tessent_mode)


def main(argv: Sequence[str] | None = None) -> int:
    """Primary entrypoint for ``agent-mama`` (defaults to GUI Visualizer when launched without args)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        args = ["--visualizer"]
    return run_cli(args, tessent_mode=False)


def tessent_main(argv: Sequence[str] | None = None) -> int:
    """Drop-in CLI entrypoint for ``tessent -shell ...`` invocations."""
    return run_cli(argv, tessent_mode=True)


if __name__ == "__main__":
    raise SystemExit(main())
