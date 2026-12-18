"""Phase 01 / Milestone M001 verification tests.

Validates repository packaging metadata, clean subpackage imports, strict
acyclic DAG layering boundaries, unified error/logging taxonomy, and smoke CLI
invocations.
"""

from __future__ import annotations

import ast
import importlib
import io
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

import agent_mama
from agent_mama import PACKAGE_LAYERS, SUBPACKAGES
from agent_mama.errors import (
    AgentMamaError,
    DrcViolationError,
    Severity,
    SourceSpan,
    TessentCommandError,
)
from agent_mama.logging_config import (
    close_logging_handlers,
    configure_logging,
    get_logger,
)
import agent_mama_main

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_ROOT = REPO_ROOT / "agent_mama"


def _module_name_from_path(py_file: Path) -> str:
    rel = py_file.relative_to(REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _package_layer_for_module(mod_name: str) -> tuple[str, int]:
    """Return the most specific PACKAGE_LAYERS prefix and layer index."""
    best_prefix = ""
    best_layer = 0
    for prefix, layer in PACKAGE_LAYERS.items():
        if mod_name == prefix or mod_name.startswith(f"{prefix}."):
            if len(prefix) > len(best_prefix):
                best_prefix = prefix
                best_layer = layer
    return best_prefix, best_layer


def _extract_internal_imports(py_file: Path, module_name: str) -> set[str]:
    """Parse all ``agent_mama.*`` imports from a Python file via AST."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    pkg_parts = module_name.split(".")
    is_pkg_init = py_file.name == "__init__.py"
    base_parts = pkg_parts if is_pkg_init else pkg_parts[:-1]

    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "agent_mama" or alias.name.startswith("agent_mama."):
                    imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                anchor = base_parts[: len(base_parts) - up] if up <= len(base_parts) else []
                target = ".".join([*anchor, *(node.module.split(".") if node.module else [])])
            else:
                target = node.module or ""
            if target == "agent_mama" or target.startswith("agent_mama."):
                imports.add(target)
                for alias in node.names:
                    candidate = f"{target}.{alias.name}"
                    if (PKG_ROOT / Path(*candidate.split(".")[1:])).exists() or (
                        PKG_ROOT / Path(*candidate.split(".")[1:])
                    ).with_suffix(".py").exists():
                        imports.add(candidate)
    return imports


class TestPhase01Architecture(unittest.TestCase):
    """Milestone M001 test suite."""

    def test_pyproject_metadata_and_zero_core_deps(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        self.assertTrue(pyproject_path.is_file())
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

        project = data["project"]
        self.assertEqual(project["name"], "agent-mama")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["scripts"]["agent-mama"], "agent_mama_main:main")
        self.assertEqual(project["scripts"]["tessent"], "agent_mama_main:tessent_main")

    def test_all_subpackages_import_cleanly(self) -> None:
        for subpkg in SUBPACKAGES:
            mod = importlib.import_module(f"agent_mama.{subpkg}")
            self.assertIsNotNone(mod)
        self.assertEqual(agent_mama_main.verify_package_imports(), [f"agent_mama.{s}" for s in SUBPACKAGES])

    def test_zero_circular_imports_and_strict_layer_boundaries(self) -> None:
        py_files = sorted(PKG_ROOT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 10)

        graph: dict[str, set[str]] = {}
        for py_file in py_files:
            mod_name = _module_name_from_path(py_file)
            targets = _extract_internal_imports(py_file, mod_name)
            graph[mod_name] = targets

            src_pkg, src_layer = _package_layer_for_module(mod_name)
            for target in targets:
                dst_pkg, dst_layer = _package_layer_for_module(target)
                # Must never import from a higher layer.
                self.assertLessEqual(
                    dst_layer,
                    src_layer,
                    f"Layer violation: {mod_name} (L{src_layer}) imports {target} (L{dst_layer})",
                )
                # Sibling Layer-2 engines (dft, atpg, sim) must stay decoupled.
                if src_layer == 2 and dst_layer == 2:
                    src_top = src_pkg.split(".")[1]
                    dst_top = dst_pkg.split(".")[1]
                    self.assertEqual(
                        src_top,
                        dst_top,
                        f"Horizontal Layer-2 coupling forbidden: {mod_name} -> {target}",
                    )

        # Verify DAG has zero cycles via 3-color DFS.
        color: dict[str, int] = {}

        def dfs(node: str) -> None:
            color[node] = 1
            for nxt in graph.get(node, ()):
                state = color.get(nxt, 0)
                self.assertNotEqual(state, 1, f"Circular import detected involving {node} -> {nxt}")
                if state == 0 and nxt in graph:
                    dfs(nxt)
            color[node] = 2

        for mod in graph:
            if color.get(mod, 0) == 0:
                dfs(mod)

    def test_error_taxonomy_and_tessent_formatting(self) -> None:
        err = DrcViolationError(
            "Clock clk_a not controllable off",
            code="C1-1",
            severity=Severity.ERROR,
            span=SourceSpan(file="top.v", line=42, col=5),
            hint="Use add_clocks 0 clk_a in SETUP mode.",
        )
        text = err.format_tessent()
        self.assertIn("// Error: [C1-1] Clock clk_a not controllable off (top.v:42:5)", text)
        self.assertIn("// Note: Use add_clocks 0 clk_a in SETUP mode.", text)
        self.assertIsInstance(err, AgentMamaError)

        cmd_err = TessentCommandError("Unknown switch -bogus")
        self.assertTrue(cmd_err.format_tessent().startswith("// Error: [CMD-001]"))

    def test_logging_formatting_and_logfile_lifecycle(self) -> None:
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "logs" / "session.log"
            try:
                configure_logging(
                    level=logging.INFO,
                    logfile=log_path,
                    screen_display=True,
                    stream=buf,
                    append=False,
                )
                # Re-configuring must replace handlers cleanly without duplication.
                configure_logging(
                    level=logging.INFO,
                    logfile=log_path,
                    screen_display=True,
                    stream=buf,
                    append=False,
                )
                logger = get_logger("test")
                logger.info("Starting session")
                logger.warning("Floating input detected")
                logger.info("// command: set_context dft -scan", extra={"tessent_raw": True})
            finally:
                close_logging_handlers()

            console_out = buf.getvalue()
            file_out = log_path.read_text(encoding="utf-8")

        for output in (console_out, file_out):
            self.assertEqual(output.count("// Note: Starting session"), 1)
            self.assertIn("// Warning: Floating input detected", output)
            self.assertIn("// command: set_context dft -scan", output)

    def test_cli_smoke_invocations(self) -> None:
        self.assertEqual(agent_mama_main.main(["--version"]), 0)
        self.assertEqual(agent_mama_main.tessent_main(["-version"]), 0)
        self.assertEqual(agent_mama_main.main(["--check-architecture"]), 0)

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "tessent.log"
            rc = agent_mama_main.tessent_main(
                ["-shell", "-logfile", str(log_path), "-replace"]
            )
            self.assertEqual(rc, 0)
            self.assertIn("Tessent Shell ready", log_path.read_text(encoding="utf-8"))

            missing_do = Path(tmpdir) / "missing.do"
            rc_err = agent_mama_main.tessent_main(["-dofile", str(missing_do)])
            self.assertEqual(rc_err, 2)

        # Subprocess smoke test verifying clean execution from repo root.
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "agent_mama_main.py"), "--version"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Agent MAMA 0.1.0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
