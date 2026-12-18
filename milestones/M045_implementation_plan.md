# Milestone M045 Implementation Plan — Hierarchical Flattener & `FN`/`FP`/`FG` DRC Engine

- **Milestone ID:** `M045`
- **Stage & Phase:** Stage F — Phase 35
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_35_implementation_plan.md](../phases/phase_35_implementation_plan.md)
- **Brain Artifact Plan:** [phase_35_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_35_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L257):**
Flattener decomposes arbitrary hierarchical designs and detects `FN1`–`FN9`, `FP1`–`FP13`, `FG1`–`FG8` flattening violations.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/flattener.py`): imports only Python stdlib, Layer 0 (`errors`), and Layer 1 (`core`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Deterministic gate numbering and topological ordering (`FlatModel.topo_order`, `FlatModel.gate_levels`, `FlatModel.rebuild_fanouts()`).
3. Full bidirectional mapping between flat `gate_id` and hierarchical `Instance` / `Pin` paths (`hier_to_gate_id`, `gate_to_hier_path`).

---

## 2. Planned Files & Symbols

- `agent_mama/dft/flattener.py`:
  - `FlatteningOptions`, `FlatteningDiagnostic`, `FlatteningResult`, `DesignFlattener`, `create_flat_model`
- `agent_mama/dft/__init__.py`: Export Phase 35 flattener APIs.
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `create_flat_model`, `delete_flat_model`, `set_gate_level`, `set_flat_model_options`, `get_flat_model_options`.
- `tests/test_phase35_flattener.py`: `M045` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase35_flattener.py`)

- Arbitrary multi-level `DesignIR` hierarchy unrolls cleanly into primitive `PI`/`PO`/`DFF`/`DLAT`/`AND`..`RAM`/`TSD`/`BUS`/`ZHOLD`/`TIE*` gates (`primitive` and `design` gate levels).
- Accurate detection and reporting of `FN1`–`FN10`, `FP1`–`FP14`, and `FG1`–`FG9` flattening violations with rule IDs and locations.
- Full Tessent Shell workflow (`create_flat_model`, `set_gate_level`, `report_flat_model`, `write_flat_model` checkpoint integration) and full `python -m unittest discover -s tests -v` pass with zero Layer violations.
