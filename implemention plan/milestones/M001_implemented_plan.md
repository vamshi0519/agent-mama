# Milestone M001 Implemented Plan — Repository Architecture, Packaging & Error/Logging Taxonomy

- **Milestone ID:** `M001`
- **Stage & Phase:** Stage A — Phase 01
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_01_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_01_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Clean package tree imports cleanly with zero circular dependencies and passes smoke CLI invocation.

**Architectural Invariants Enforced:**
1. Pure Python `>=3.10` standard library core runtime (`dependencies = []` in `pyproject.toml`).
2. Strict Directed Acyclic Graph (DAG) across all package layers with automated AST import-cycle and boundary verification.
3. Unified Tessent-aligned error taxonomy (`Error`, `Warning`, `Note`, `Info`) with source-span tracking (`SourceSpan`).
4. Dual CLI entrypoints (`agent-mama` and `tessent`) supporting Tessent single-dash flags (`-shell`, `-dofile`, `-logfile`, `-replace`, `-version`).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [pyproject.toml](file:///c:/Users/NEELI/Desktop/agent_mama/pyproject.toml) | Build metadata (`setuptools.build_meta`), zero core deps, optional extras (`ui`, `dev`, `build`), package data, CLI scripts |
| [agent_mama/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/__init__.py) | Package metadata (`__app_name__`, `__version__`), `SUBPACKAGES`, `PACKAGE_LAYERS` DAG map |
| [agent_mama/errors.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/errors.py) | `Severity`, `SourceSpan`, `AgentMamaError`, and 22 domain exception subclasses |
| [agent_mama/logging_config.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/logging_config.py) | `TessentFormatter`, `configure_logging`, `close_logging_handlers`, `get_logger` |
| [agent_mama_main.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama_main.py) | `main`, `tessent_main`, `_normalize_tessent_flags`, `build_parser`, `verify_package_imports`, `_run` |
| [agent_mama/knowledge/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/knowledge/__init__.py) | Layer 0 knowledge package (re-exports KB APIs added in Phases 02–03) |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Layer 1 core package (re-exports IR, library, elaboration, synthesis APIs added in Phases 04–21) |
| [agent_mama/dft/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/__init__.py) | Layer 2 DFT package stub (`__all__: list[str] = []`) |
| [agent_mama/dft/plugins/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/plugins/__init__.py) | Layer 2 DFT plugins stub (`__all__: list[str] = []`) |
| [agent_mama/atpg/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/atpg/__init__.py) | Layer 2 ATPG package stub (`__all__: list[str] = []`) |
| [agent_mama/sim/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/sim/__init__.py) | Layer 2 simulation package stub (`__all__: list[str] = []`) |
| [agent_mama/shell/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/shell/__init__.py) | Layer 3 shell package (re-exports session, Tcl, dispatcher APIs added in Phases 06, 22–23) |
| [agent_mama/agents/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/agents/__init__.py) | Layer 4 agents package stub (`__all__: list[str] = []`) |
| [agent_mama/ui/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/ui/__init__.py) | Layer 5 UI package defining `STATIC_DIR` (with `ui/static/.gitkeep`) |
| [tests/test_phase01_architecture.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase01_architecture.py) | M001 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Packaging & Entrypoints (`pyproject.toml`, `agent_mama_main.py`)
- Distribution `name = "agent-mama"`, `version = "0.1.0"`, `requires-python = ">=3.10"`, `dependencies = []`.
- Optional extras: `ui = ["pywebview>=5.0"]`, `dev = ["pytest>=8.0", "ruff>=0.4"]`, `build = ["pyinstaller>=6.0"]`.
- Scripts: `agent-mama = "agent_mama_main:main"` and `tessent = "agent_mama_main:tessent_main"`.
- Package data: `agent_mama.knowledge = ["*.json"]`, `agent_mama.ui = ["static/**/*"]`.
- `agent_mama_main.py` normalizes Tessent single-dash CLI flags via `_normalize_tessent_flags` and supports `--version`/`-version`, `-shell`/`--shell`, `-dofile`, `-logfile`, `-replace`/`--replace`, `--verbose`, `--visualizer`, and `--check-architecture`.

### 3.2 Package Layering DAG (`agent_mama/__init__.py`)
- Exposes `__app_name__ = "Agent MAMA"`, `__version__ = "0.1.0"`, `SUBPACKAGES` (9 subpackages), and `PACKAGE_LAYERS`:
  - **Layer 0:** `agent_mama`, `agent_mama.errors`, `agent_mama.logging_config`, `agent_mama.knowledge`
  - **Layer 1:** `agent_mama.core`
  - **Layer 2:** `agent_mama.dft`, `agent_mama.dft.plugins`, `agent_mama.atpg`, `agent_mama.sim`
  - **Layer 3:** `agent_mama.shell`
  - **Layer 4:** `agent_mama.agents`
  - **Layer 5:** `agent_mama.ui`

### 3.3 Unified Error Taxonomy (`agent_mama/errors.py`)
- `Severity(str, Enum)`: `ERROR`, `WARNING`, `NOTE`, `INFO`.
- `SourceSpan` (`frozen=True, slots=True`): `file`, `line`, `col`, with `.format()`.
- `AgentMamaError(Exception)`: `default_code = "MAMA-000"`, `message`, `code`, `severity`, `span`, `hint`, and `.format_tessent()`.
- **22 Domain Subclasses (23 exception types total):**
  - Stage A: `KnowledgeError` (`KB-001`)
  - Stage B: `LibraryError` (`LIB-001`)
  - Stage C: `VerilogSyntaxError` (`VLOG-001`), `ElaborationError` (`ELAB-001`), `SynthesisError` (`SYNTH-001`)
  - Stage D: `TessentCommandError` (`CMD-001`), `TessentContextError` (`CTX-001`), `TessentModeError` (`MODE-001`), `TclRuntimeError` (`TCL-001`), `TsdbError` (`TSDB-001`)
  - Stage E: `ConstraintError` (`CONS-001`), `ProcfileError` (`PROC-001`)
  - Stage F: `FlatteningError` (`FLAT-001`), `DrcViolationError` (`DRC-001`)
  - Stage G: `ScanInsertionError` (`SCAN-001`)
  - Stages H–I: `AtpgError` (`ATPG-001`), `PatternFormatError` (`PAT-001`)
  - Stage J: `SimulationError` (`SIM-001`), `SdfTimingError` (`SDF-001`)
  - Stage K: `PluginError` (`PLUG-001`)
  - Stage L: `VisualizerError` (`VIZ-001`), `AgentOrchestrationError` (`AGENT-001`)

### 3.4 Logging (`agent_mama/logging_config.py`)
- `ROOT_LOGGER_NAME = "agent_mama"` with `_LEVEL_PREFIXES` and `TessentFormatter` supporting Tessent `// Error:`, `// Warning:`, `// Note:`, `// Info:` formatting plus `extra={"tessent_raw": True}` passthrough.
- `configure_logging(...)` prevents duplicate handler leaks and supports `stream`, `logfile`, `append`, and `screen_display`; `close_logging_handlers()` cleanly flushes and closes active handlers.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Layer Numbering:** `phase_01_plan.md` described `agents` as Layer `3b` and `ui` as Layer `4`; `PACKAGE_LAYERS` in `agent_mama/__init__.py` assigns `agent_mama.agents: 4` and `agent_mama.ui: 5` using integer DAG levels.
2. **Logging Enhancements:** `logging_config.py` adds `close_logging_handlers()`, `stream` and `append` parameters on `configure_logging()`, and `extra={"tessent_raw": True}` passthrough in `TessentFormatter`.
3. **CLI Enhancements:** `agent_mama_main.py` adds `-replace`/`--replace` and `--verbose` flags, and was subsequently wired in Phase 06 to instantiate `TessentSession` in `-shell`/`tessent_mode`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase01_architecture.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase01_architecture.py) (`TestPhase01Architecture`, 6/6 tests passing):
- `test_pyproject_metadata_and_zero_core_deps`
- `test_all_subpackages_import_cleanly`
- `test_zero_circular_imports_and_strict_layer_boundaries` (AST walk over `agent_mama/` verifying 0 cycles and 0 layer violations)
- `test_error_taxonomy_and_tessent_formatting`
- `test_logging_formatting_and_logfile_lifecycle`
- `test_cli_smoke_invocations`

---

## 6. Downstream Dependencies & Readiness

All subsequent milestones (`M002`–`M029` and Stages E–L) import `AgentMamaError` subclasses, `SourceSpan`, `Severity`, and `get_logger` from Layer 0, and `test_zero_circular_imports_and_strict_layer_boundaries` continuously gates every added module up through Phase 23.
