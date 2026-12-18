# Milestone M034 Implementation Plan — Headless Batch CLI Runner

- **Milestone ID:** `M034`
- **Stage & Phase:** Stage D — Phase 28
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 109 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_28_implementation_plan.md](../phases/phase_28_implementation_plan.md)
- **Brain Artifact Plan:** [phase_28_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_28_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L210):**
Headless batch runs execute multi-stage `.do` scripts cleanly with standard exit codes.

**Architectural Invariants to Enforce:**
1. `agent_mama/cli.py` registered at Layer 5 in `PACKAGE_LAYERS` (maintaining strict DAG boundaries).
2. `tessent -shell -dofile <file> -logfile <log>` supports single-dash/double-dash CLI parity, `-replace` logfile control, `-command` inline scripts, `exit <code>` termination, and standard exit codes (`0` success, `N` explicit exit, `2` `AgentMamaError`, `1` unexpected error).
3. Preserves all Phase 01 smoke CLI expectations (`test_phase01_architecture.py`).

---

## 2. Planned Files & Symbols

- `agent_mama/cli.py`: `ShellExitRequest`, `TessentBatchResult`, `run_batch_dofile`, `run_cli`
- `agent_mama/__init__.py`: `"agent_mama.cli": 5` in `PACKAGE_LAYERS`
- `agent_mama_main.py`: dispatch `-dofile` / batch commands through `agent_mama.cli`
- `agent_mama/shell/dispatcher.py`: `exit` / `quit` command handlers raising `ShellExitRequest`

---

## 3. Acceptance Matrix (`tests/test_phase28_checkpoint_cli.py`)

- Execute real multi-stage `.do` script headless via `tessent_main(...)` & CLI subprocess verifying exit code `0`, generated artifacts, and complete `-logfile` transcript.
- Verify explicit `exit 7` exit code and error exit code `2` with formatted `// Error:` diagnostics in logfile.
