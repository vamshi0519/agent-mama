"""Headless Batch CLI Runner for ``tessent -shell`` and ``agent-mama`` (Stage D, Phase 28).

Layer 5 application orchestrator: parses single-dash Tessent flags and
double-dash POSIX flags, runs multi-stage ``.do`` / ``.dofile`` scripts and
inline Tcl commands inside ``TessentShellRuntime``, tees transcript output to
``-logfile``, and returns deterministic EDA exit codes (Milestone M034).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import importlib
import logging
from pathlib import Path
import sys
from typing import Sequence

from agent_mama import SUBPACKAGES, __app_name__, __version__
from agent_mama.errors import AgentMamaError, ShellExitRequest, TessentCommandError
from agent_mama.logging_config import (
    close_logging_handlers,
    configure_logging,
    get_logger,
)
from agent_mama.shell import TessentShellRuntime
from agent_mama.ui import attach_visualizer_server, launch_visualizer_desktop


@dataclass(frozen=True, slots=True)
class TessentBatchResult:
    """Outcome of a headless ``tessent -shell`` batch run."""

    exit_code: int
    stdout_text: str
    logfile: Path | None = None
    error_message: str | None = None


def normalize_cli_flags(args: Sequence[str]) -> list[str]:
    """Translate single-dash Tessent flags (``-shell``, ``-dofile``, etc.) for argparse."""
    flag_map = {
        "-shell": "--shell",
        "-dofile": "--dofile",
        "-logfile": "--logfile",
        "-replace": "--replace",
        "-command": "--command",
        "-c": "--command",
        "-tsdb_dir": "--tsdb-dir",
        "-tsdb_outdir": "--tsdb-dir",
        "-abort_on_error": "--abort-on-error",
        "-no_abort_on_error": "--no-abort-on-error",
        "-version": "--version",
        "-help": "--help",
        "-h": "--help",
        "-visualizer": "--visualizer",
        "-smoke_test": "--smoke-test",
        "-no_browser": "--no-browser",
    }
    return [flag_map.get(tok.lower(), tok) for tok in args]


def build_cli_parser(*, tessent_mode: bool = False) -> argparse.ArgumentParser:
    """Create CLI parser compatible with both ``agent-mama`` and ``tessent -shell``."""
    prog = "tessent" if tessent_mode else "agent-mama"
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            f"{__app_name__} v{__version__} — Standalone Tessent-compatible DFT "
            "platform (Shell, Scan Insertion, ATPG, Simulator & Visualizer)."
        ),
    )
    parser.add_argument("--version", action="store_true", help="Print version and exit.")
    parser.add_argument("--shell", action="store_true", help="Run in Tessent Shell mode.")
    parser.add_argument("--dofile", metavar="FILE", help="Execute commands from a .do script.")
    parser.add_argument("--command", metavar="TCL", help="Execute inline Tcl/Tessent command script.")
    parser.add_argument("--logfile", metavar="FILE", help="Write Tessent transcript to FILE.")
    parser.add_argument("--replace", action="store_true", help="Overwrite existing logfile.")
    parser.add_argument("--tsdb-dir", metavar="DIR", help="Override default TSDB output directory.")
    parser.add_argument("--abort-on-error", action="store_true", default=True, help="Abort dofile on first error.")
    parser.add_argument("--no-abort-on-error", action="store_true", help="Continue dofile execution after errors.")
    parser.add_argument("--visualizer", action="store_true", help="Launch Tessent Visualizer (Stage L).")
    parser.add_argument("--smoke-test", action="store_true", help="Run headless Visualizer smoke verification and exit.")
    parser.add_argument("--no-browser", action="store_true", help="Serve Visualizer HTTP/WS without opening a browser window.")
    parser.add_argument("--port", type=int, default=0, help="Visualizer server port (0 = ephemeral).")
    parser.add_argument("--check-architecture", action="store_true", help="Verify subpackage imports and exit.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def verify_package_imports() -> list[str]:
    """Import all Agent MAMA subpackages cleanly."""
    imported: list[str] = []
    for subpkg in SUBPACKAGES:
        mod_name = f"agent_mama.{subpkg}"
        importlib.import_module(mod_name)
        imported.append(mod_name)
    return imported


def run_batch_session(
    *,
    dofile: str | Path | None = None,
    command: str | None = None,
    logfile: str | Path | None = None,
    replace: bool = False,
    abort_on_error: bool = True,
    tsdb_dir: str | Path | None = None,
    screen_display: bool = True,
) -> TessentBatchResult:
    """Execute a ``.do`` file and/or inline script inside a fresh ``TessentShellRuntime``."""
    dofile_path: Path | None = None
    if dofile is not None:
        dofile_path = Path(dofile)
        if not dofile_path.is_file():
            raise TessentCommandError(
                f"Dofile not found: {dofile_path}",
                code="CMD-404",
                hint="Verify the -dofile path and try again.",
            )

    log_path = Path(logfile) if logfile is not None else None
    with TessentShellRuntime() as sh:
        viz_server = attach_visualizer_server(sh.dispatcher)
        sh.session.set_screen_display(screen_display)
        if tsdb_dir is not None:
            p_tsdb = sh.tsdb.set_tsdb_output_directory(tsdb_dir)
            sh.session.tsdb_dir = p_tsdb
        if log_path is not None:
            sh.session.set_logfile_handling(log_path, replace=replace)
        sh.dispatcher.dofile_abort_on_error = abort_on_error

        exit_code = 0
        try:
            if command:
                sh.eval(command, filename="<cli-command>")
            if dofile_path is not None:
                sh.dispatcher.dispatch_argv(["dofile", str(dofile_path)])
        except ShellExitRequest as sig:
            exit_code = sig.code
        finally:
            viz_server.stop()
        stdout_text = "".join(sh.tcl.stdout_buffer)

    return TessentBatchResult(
        exit_code=exit_code,
        stdout_text=stdout_text,
        logfile=log_path,
    )


def run_cli(argv: Sequence[str] | None = None, *, tessent_mode: bool = False) -> int:
    """Primary batch/CLI runner backing ``agent-mama`` and ``tessent`` entrypoints."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    parser = build_cli_parser(tessent_mode=tessent_mode)
    parsed = parser.parse_args(normalize_cli_flags(raw_args))

    if parsed.version:
        print(f"{__app_name__} {__version__} (Tessent-Compatible DFT Platform)")
        return 0

    log_level = logging.DEBUG if parsed.verbose else logging.INFO
    has_batch_exec = bool(parsed.dofile or parsed.command)
    configure_logging(
        level=log_level,
        logfile=None if has_batch_exec else parsed.logfile,
        screen_display=True,
        append=not parsed.replace,
    )
    logger = get_logger("cli")

    try:
        if parsed.check_architecture:
            imported = verify_package_imports()
            logger.info("Architecture check passed (%d subpackages imported).", len(imported))
            return 0

        if parsed.dofile or parsed.command:
            abort = not parsed.no_abort_on_error
            res = run_batch_session(
                dofile=parsed.dofile,
                command=parsed.command,
                logfile=parsed.logfile,
                replace=parsed.replace,
                abort_on_error=abort,
                tsdb_dir=parsed.tsdb_dir,
                screen_display=True,
            )
            return res.exit_code

        if parsed.visualizer or parsed.smoke_test:
            return launch_visualizer_desktop(
                smoke_test=parsed.smoke_test,
                no_browser=parsed.no_browser,
                port=parsed.port,
            )

        if parsed.shell or tessent_mode:
            from agent_mama.shell import TessentSession

            with TessentSession() as session:
                logger.info(
                    "%s v%s — Tessent Shell ready (%s, %d cmds, %d DRC rules).",
                    __app_name__,
                    __version__,
                    session.prompt,
                    session.commands_kb.command_count,
                    session.drc_kb.rule_count,
                )
            return 0

        parser.print_help()
        return 0
    except AgentMamaError as exc:
        err_line = exc.format_tessent()
        if parsed.logfile:
            p = Path(parsed.logfile)
            p.parent.mkdir(parents=True, exist_ok=True)
            mode = "w" if parsed.replace else "a"
            with p.open(mode, encoding="utf-8") as fh:
                fh.write(err_line + "\n")
        logger.error(err_line, extra={"tessent_raw": True})
        return 2
    except Exception as exc:  # pragma: no cover - defensive batch boundary
        logger.error("Unexpected batch error: %s", exc)
        return 1
    finally:
        close_logging_handlers()


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv, tessent_mode=False)


def tessent_main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv, tessent_mode=True)
