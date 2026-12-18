# Milestone M055 Implementation Plan — Structural Combinational Loop Detection & Test-Mux Breaking

- **Milestone ID:** `M055`
- **Stage & Phase:** Stage G — Phase 43
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_43_implementation_plan.md](../phases/phase_43_implementation_plan.md)
- **Brain Artifact Plan:** [phase_43_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_43_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L303):**
Structural combinational loops are detected, reported, and cleanly broken during testability insertion.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/testability_fixer.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling `dft` modules (`drc_engine`, `drc_rules_extended`, `flattener`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Inserts real library `GEN_MUX2` / `MUX` testability cells directly onto feedback nets in `DesignIR` controlled by `test_en`, preserving functional mode (`test_en=0`) while breaking sensitized cycles under test (`test_en=1`).
3. Honors `set_loop_handling` (`auto`, `manual`, `ignore`, `error`), `add_loop_breakers`, and KB contexts/modes for `report_loops`, `report_feedback_paths`, `write_loops`, and `insert_test_logic`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/testability_fixer.py`:
  - `LoopHandlingMode`, `CircuitLoopSpec`, `LoopAnalysisReport`, `LoopFixResult`, `TestabilityOptions`, `LoopAnalyzer`, `TestabilityFixer`, `analyze_circuit_loops`, `break_combinational_loops`
- `agent_mama/dft/__init__.py`: Export Phase 43 symbols.
- `agent_mama/shell/dispatcher.py`:
  - Add `self.testability_fixer` and bind `report_loops`, `report_feedback_paths`, `write_loops`, `set_loop_handling`, `add_loop_breakers`, `delete_loop_breakers`, and `insert_test_logic`.
- `tests/test_phase43_loops.py`: `M055` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase43_loops.py`)

- Tarjan SCC + cycle enumeration detects nested combinational loops (`E3`) and sequential feedback paths accurately (`report_loops`, `report_feedback_paths`, `write_loops`).
- `insert_test_logic` / `break_combinational_loops` inserts `GEN_MUX2` test-mux breakers into `DesignIR`, adds top-level `test_en` control, re-flattens cleanly, and clears loop DRCs (`E3`) in test mode.
- `set_loop_handling` (`ignore`, `manual`, `error`), `add_loop_breakers`, KB mode checks, and full `python -m unittest discover -s tests -v` pass cleanly.
