"""Phase 01 CLI smoke-test entry point for Agent MAMA."""

from __future__ import annotations

import argparse
import importlib
from collections.abc import Sequence

from agent_mama import (
    PACKAGE_BOUNDARIES,
    ApplicationError,
    InternalFailureError,
    __version__,
    configure_logging,
    get_logger,
)


def build_parser() -> argparse.ArgumentParser:
    """Create the Phase 01 smoke-test argument parser."""
    parser = argparse.ArgumentParser(
        prog="agent-mama",
        description=(
            "Agent MAMA (Phase 01 foundation CLI). "
            "Engineering engines (RTL synthesis, DFT, ATPG, simulation, and "
            "Tessent shell) are not yet implemented in this phase."
        ),
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        help="Set logging verbosity for this invocation (default: INFO).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the Phase 01 package foundation and boundaries import cleanly.",
    )
    return parser


def _run_smoke_check() -> None:
    """Import every established package boundary and report Phase 01 status."""
    logger = get_logger("cli")
    imported: list[str] = []
    for subpackage in PACKAGE_BOUNDARIES:
        module_name = f"agent_mama.{subpackage}"
        importlib.import_module(module_name)
        imported.append(module_name)

    logger.debug("Verified package boundaries: %s", ", ".join(imported))
    print(f"Agent MAMA v{__version__} — Phase 01 foundation ready")
    print(f"Verified package boundaries ({len(imported)}): {', '.join(imported)}")
    print("Note: DFT, synthesis, ATPG, simulation, and Tessent shell are not yet implemented.")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning a process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    configure_logging(args.log_level, include_timestamp=False)
    logger = get_logger("cli")

    try:
        if args.check:
            _run_smoke_check()
            return 0
        parser.print_help()
        return 0
    except ApplicationError as exc:
        logger.error("%s", exc)
        return 1
    except InternalFailureError as exc:
        logger.critical("Unexpected internal failure: %s", exc)
        return 1
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.exception("Unhandled internal error: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
