# Milestone M016 Implemented Plan — `report_cell_models` & `report_dft_cell_selection_mapping`

- **Milestone ID:** `M016`
- **Stage & Phase:** Stage B — Phase 13
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_13_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_13_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** `report_cell_models` and `report_dft_cell_selection_mapping` match Tessent tabular output with filtering, pairing visibility, and diagnostic summaries.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.library_parser`, pure Python stdlib).
2. Deterministic column widths, clean empty-registry reporting, and explicit `override` / `tcelllib` / `auto(area)` / `missing` selection provenance.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/library_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/library_parser.py) | `CellLibraryRegistry.report_cell_models()` (lines 1120–1152) and `report_dft_cell_selection_mapping()` (lines 1044–1087) |
| [tests/test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) | M016 verification test |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 `report_cell_models(*, role=None, library=None)`
- Header: `"Cell Models Report ({len(rows)} cells across {len(self._libraries)} libraries)"`.
- Columns: `Cell` (`<22`), `Library` (`<14`), `Role` (`<14`), `Seq` (`<4`), `Scan` (`<5`), `Area` (`<7.2f`), `Scan Equiv`, separated by an 82-character `-` divider.
- Supports filtering by `CellRole` and/or `library`.

### 3.2 `report_dft_cell_selection_mapping()`
- Invokes `self.pair_scan_equivalents()` and reports 13 primary DFT roles (`buf`, `inv`, `and2`, `or2`, `nand2`, `nor2`, `xor2`, `mux2`, `tie0`, `tie1`, `icg`, `lockup_latch`, `lockup_flop`).
- Columns: `Role` (`<16`), `Selected Cell` (`<24`), `Library` (`<14`), `Source` (`override`, `tcelllib`, `auto(area)`, or `missing`), separated by a 72-character `-` divider.
- Appends `"Scan Equivalent Pairings ({n} paired):"` and `"Scan Mapping Diagnostics ({n}):"` sections when entries exist.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Reported Role Subset:** Although `_DFT_ROLE_SPECS` and `get_dft_cell()` support `xnor2` and `tristate`, `roles_to_report` inside `report_dft_cell_selection_mapping()` lists the 13 roles enumerated above (`xnor2` and `tristate` are omitted from the printed summary table).

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) (`TestPhase13StageBRegression`):
- `test_m016_report_cell_models_and_dft_selection_tables` (verifies `cell_count == 0` empty output, 24 cells from `generic_stdcell.tcelllib`, `role=CellRole.SDFF` filter returning 4 cells, and `report_dft_cell_selection_mapping()` showing 4 scan pairings).

---

## 6. Downstream Dependencies & Readiness

Wired directly into `CommandDispatcher` (`M029`) handlers for `report_cell_models` and `report_dft_cell_selection_mapping`.
