# Milestone M046 Implementation Plan — Static Learning & Blocked-Cone Classification

- **Milestone ID:** `M046`
- **Stage & Phase:** Stage F — Phase 36
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_36_implementation_plan.md](../phases/phase_36_implementation_plan.md)
- **Brain Artifact Plan:** [phase_36_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_36_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L262):**
Learning engine pre-classifies constant, tied, and blocked subcircuits accurately prior to DRC and ATPG.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/learning.py`): imports only Python stdlib, Layer 0 (`errors`), and Layer 1 (`core`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Honors `commands_kb.json` rules (`add_tied_signals` strictly in `SETUP>`; constraints & learning commands across `SETUP>`, `ANALYSIS>`, `INSERTION>`).
3. Deterministically records constant, tied, constrained, forbidden, equivalent, dominant, and blocked gates keyed by `FlatModel` gate IDs.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/learning.py`:
  - `ImplicationEdge`, `EquivalenceClass`, `GateLearnInfo`, `LearningOptions`, `LearningResult`, `StaticLearningEngine`, `run_static_learning`
- `agent_mama/dft/__init__.py`: Export Phase 36 learning APIs.
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `add_input_constraints`, `delete_input_constraints`, `report_input_constraints`, `add_cell_constraints`, `delete_cell_constraints`, `report_cell_constraints`, `add_tied_signals`, `delete_tied_signals`, `report_tied_signals`, `set_static_learning`, `get_static_learning`, `set_learn_report`, `report_learning`.
- `tests/test_phase36_learning.py`: `M046` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase36_learning.py`)

- Forward/backward constant propagation classifies `TIE*`, `add_tied_signals`, `CT0`/`CT1` input constraints, and cell constraints accurately into `constant_gates`, `tied_signals`, and `constrained_cones`.
- Contrapositive implications (`a=v -> b=w` <=> `b=!w -> a=!v`), equivalence/complement classes, forbidden reconvergent values, and combinational dominators compute accurately.
- Unobservable upstream subcircuits behind controlling values (`AND` 0, `OR` 1, deselected `MUX` leg, disabled `TSD`) accurately classify into `blocked_cones` (`M046`), and full `python -m unittest discover -s tests -v` passes with zero Layer violations.
