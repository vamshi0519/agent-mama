# Milestone M035 Implementation Plan — Flat Model & Session Checkpointing

- **Milestone ID:** `M035`
- **Stage & Phase:** Stage D — Phase 28
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 109 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_28_implementation_plan.md](../phases/phase_28_implementation_plan.md)
- **Brain Artifact Plan:** [phase_28_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_28_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L211):**
Checkpointed flat models reload without re-running flattening/DRC.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/checkpoint.py`), zero Layer 2/3 imports and 100% pure Python stdlib (`gzip`, `json`, `hashlib`).
2. `write_flat_model` (`ANALYSIS>`/`INSERTION>`) and `read_flat_model` (`SETUP>`) enforce SHA-256 checksum validation and preserve dense `array('I')` gate/DFF/PI/PO/topo/level tables losslessly.
3. `write_design_checkpoint` / `read_design_checkpoint` / `restore_design` preserve full session context, design IR, flat model, scan chains, faults, pattern sets, DRC violations, and dynamic attributes cleanly.

---

## 2. Planned Files & Symbols

- `agent_mama/core/checkpoint.py`: `CheckpointingOptions`, `FlatModelCheckpointMetadata`, `DesignCheckpointBundle`, `CheckpointManager`, `write_flat_model`, `read_flat_model`, `write_design_checkpoint`, `read_design_checkpoint`
- `agent_mama/core/__init__.py`: Export checkpoint APIs
- `agent_mama/shell/dispatcher.py`: Handlers for `set_checkpointing_options`, `write_flat_model`, `read_flat_model`, `report_flat_model`, `write_design_checkpoint`, `read_design_checkpoint`, `restore_design`

---

## 3. Acceptance Matrix (`tests/test_phase28_checkpoint_cli.py`)

- Serialize a computed `FlatModel` via `write_flat_model`, reload into a clean session via `read_flat_model`, verify SHA-256 tamper rejection, array fidelity, and immediate `get_gate_pins` / `ANALYSIS>` entry without re-running flattening/DRC.
- Full session `write_design_checkpoint` -> fresh session `restore_design` parity check.
