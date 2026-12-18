# Phase 28 Implementation Plan — Session Checkpointing & Batch CLI Runner

- **Phase:** Phase 28 (Stage D Finale — Part 7)
- **Milestones Covered:** [`M034`](../milestones/M034_implementation_plan.md), [`M035`](../milestones/M035_implementation_plan.md), [`M036`](../milestones/M036_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 109 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_28_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_28_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 28 completes Stage D by implementing:
1. **`agent_mama/core/checkpoint.py` (Layer 1):** Compressed/checksummed flat-model & full design session checkpointing (`write_flat_model`, `read_flat_model`, `write_design_checkpoint`, `read_design_checkpoint`, `restore_design`, `set_checkpointing_options`).
2. **`agent_mama/cli.py` (Layer 5) & `agent_mama_main.py`:** Production headless batch CLI runner supporting `tessent -shell -dofile <file> -logfile <log> [-replace]`, `exit [code]`, logfile transcript teeing, and standard exit codes.

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/checkpoint.py` | **Create** | `CheckpointingOptions`, `FlatModelCheckpointMetadata`, `DesignCheckpointBundle`, `CheckpointManager`, `write_flat_model`, `read_flat_model`, `write_design_checkpoint`, `read_design_checkpoint` |
| `agent_mama/cli.py` | **Create** | `ShellExitRequest`, `TessentBatchResult`, `run_batch_dofile`, `run_cli` (Layer 5 application orchestrator) |
| `agent_mama/__init__.py` | **Modify** | Register `"agent_mama.cli": 5` in `PACKAGE_LAYERS` |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 28 checkpoint APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Wire `CheckpointManager`, `ShellExitRequest` (`exit`/`quit`), and checkpoint/flat_model handlers |
| `agent_mama_main.py` | **Modify** | Route `-dofile` and batch `-shell` execution cleanly through `agent_mama.cli` |
| `tests/test_phase28_checkpoint_cli.py` | **Create** | Milestones `M034`, `M035`, and `M036` (Stage D gate) regression suite |

## 3. Planned Verification

Verify in `tests/test_phase28_checkpoint_cli.py`:
1. **`M035`:** `write_flat_model` -> `read_flat_model` reloads exact `FlatModel` + SHA-256 verification without re-flattening or re-running DRC, plus full `write_design_checkpoint` / `restore_design`.
2. **`M034`:** Headless CLI execution (`tessent -shell -dofile ... -logfile ...`) runs multi-stage `.do` workflows cleanly with exit codes `0`, explicit `exit N`, and `2` on fatal errors.
3. **`M036`:** Full Stage D cross-phase integration (Phases 22–28) + full `python -m unittest discover -s tests -v`.
