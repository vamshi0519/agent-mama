# Milestone M050 Implementation Plan — Scannability Rules (`S1`–`S10`) & Non-Scan Classification (`D5`)

- **Milestone ID:** `M050`
- **Stage & Phase:** Stage F — Phase 40
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_40_implementation_plan.md](../phases/phase_40_implementation_plan.md)
- **Brain Artifact Plan:** [phase_40_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_40_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L282):**
`report_scan_elements` accurately distinguishes scannable vs. non-scannable flops and reasons on arbitrary designs.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/drc_rules_scan.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling `dft` modules (`drc_engine`, `drc_rules_clock`, `drc_rules_trace`, `learning`).
2. `ScanElement` records populate exact `is_non_scannable`, `is_non_scannable_reason` (`inferred_from_drc`, `user_specified`, `missing_scan_model`, `dont_touch`, `transparent_latch`, `functional_only_or_divider`), and `non_scan_class` (`TIE0`/`TIE1`/`TIEX`/`INIT0`/`INIT1`/`INITX`/`TLA`) and sync cleanly to `design.attributes["scan_elements"]` for `get_scan_elements`.
3. Honors KB contexts & modes for `report_scan_elements` (`dft -scan`/`patterns -scan`, `ANALYSIS>`/`INSERTION>`), `add_scan_exclusions`, `add_nonscan_cells`, `report_nonscan_elements`, and `report_scan_cell_mapping`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/drc_rules_scan.py`:
  - `ScannabilityReport`, `ScanElementClassifier`, `classify_scan_elements`, `evaluate_s_rules`
- `agent_mama/dft/__init__.py`: Export Phase 40 symbols.
- `agent_mama/shell/dispatcher.py`:
  - Register `"S"` evaluator on `self.drc_engine`.
  - Bind `report_scan_elements`, `report_nonscan_elements`, `add_nonscan_cells`, `delete_nonscan_cells`, `add_scan_exclusions`, `delete_scan_exclusions`, `report_scan_exclusions`, `report_scan_cell_mapping`, `report_multibit_scan_cells`.
- `tests/test_phase40_scannability.py`: `M050` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase40_scannability.py`)

- Accurate detection & reporting of `S1`–`S10` non-scannable conditions (`missing_scan_model`, ambiguous equivalent `S2`, clock/reset DRC inferred `S3`/`S4`, user exclusion `S5`, functional/divider `S6`, `dont_touch` `S7`, polarity `S8`, multi-bit `S9`, power domain `S10`).
- Accurate `D5` non-scan classification (`TIE0`, `TIE1`, `TIEX`, `INIT0`, `INIT1`, `INITX`, `TLA`) surfaced in `report_nonscan_elements` and `get_scan_elements`.
- `report_scan_elements` distinguishes scannable vs. non-scannable cells with exact reasons, updates dynamically after `set_drc_handling C1 -atpg_analysis on`, and `python -m unittest discover -s tests -v` passes with zero regressions.
