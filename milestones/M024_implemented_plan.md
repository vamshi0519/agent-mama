# Milestone M024 Implemented Plan — Native Technology Mapper & Structural Netlist Optimizer

- **Milestone ID:** `M024`
- **Stage & Phase:** Stage C — Phase 20
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_20_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_20_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Technology-mapped gate-level netlist `.vg` contains 100% valid instances from the user’s loaded cell library.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.tech_mapper`, zero external EDA tools).
2. 100% library-agnostic: queries `CellLibraryRegistry` dynamically by `CellRole`, boolean truth table, pin attributes, and lowest area (`dont_use` and scan cells excluded).
3. Structural constant propagation, dead-logic elimination, and preservation of `dont_touch` / `tessent_persistent_cell_*` anchors.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/tech_mapper.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/tech_mapper.py) | 1,559 lines: `TechnologyMapper`, `LibraryCellProfile`, `TechMapOptions`, `TechMapResult`, optimizer, and mapped simulation |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports tech mapper classes and functions |
| [tests/test_phase20_tech_mapper.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase20_tech_mapper.py) | M024 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Constants & Models:** `_GENERIC_NAME_TO_ROLE` (19 generic gate names), `TechMapOptions`, `CombCellSpec`, `SeqCellSpec`, `TechMapResult`, `LibraryCellProfile`, `TechnologyMapper`.
- **Optimization & Mapping Functions:**
  - `is_persistent_anchor()`, `_evaluate_leaf_const_and_pass()`, `optimize_structural_module()`.
  - `map_module_to_library()`, `map_design_to_library()`, `verify_mapped_design()`, `simulate_mapped_module()`.
- **Library Decomposition Fallbacks:** When a minimal library lacks direct `AND2`/`OR2`/`XOR2`/`MUX2` cells, synthesizes functionally equivalent decompositions from available basis gates (e.g., `NAND2`/`NOR2`/`INV`) sorted by lowest area.
- **Error Codes:** `SYNTH-301` (missing compatible cell/basis), `SYNTH-302` (malformed generic DFF/DLAT), `SYNTH-303` (unknown unmapped cell), `SYNTH-304` (cannot simulate unmapped cell).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Additional Exported Utilities:** `tech_mapper.py` additionally exports `simulate_mapped_module` (evaluating mapped cells via `lower_cell` from `M013`), `is_persistent_anchor`, `CombCellSpec`, `SeqCellSpec`, and `optimize_structural_module`.
2. **Scan Cell Exclusion:** `LibraryCellProfile._is_usable` explicitly excludes `cell.is_scan` cells alongside `dont_use` cells during initial RTL-to-gate technology mapping.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase20_tech_mapper.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase20_tech_mapper.py) (`TestPhase20TechMapper`, 3/3 tests passing):
- `test_rtl_to_generic_stdcell_mapping_and_simulation_parity`
- `test_minimal_liberty_lowest_cost_decomposition_and_truth_table`
- `test_constant_prop_dead_logic_removal_and_anchor_preservation`

---

## 6. Downstream Dependencies & Readiness

Invoked directly by `SynthesisManager.run_synthesis()` (`M025`) and verified by `verify_rtl_equivalence()` (`M026`).
