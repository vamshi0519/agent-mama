# Milestone M056 Implementation Plan — Clock Gating (ICG), Async Set/Reset & Internal Clock Testability Insertion

- **Milestone ID:** `M056`
- **Stage & Phase:** Stage G — Phase 44
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_44_implementation_plan.md](../phases/phase_44_implementation_plan.md)
- **Brain Artifact Plan:** [phase_44_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_44_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L308):**
Designs with gated clocks and internally generated async resets become 100% DRC-clean and scannable after test-logic insertion.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/testability_fixer.py` & `drc_rules_clock.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling `dft` modules. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Inserts library `GEN_MUX2` / `GEN_OR2` / `GEN_AND2` / `GEN_TIE0` / `GEN_TIE1` testability structures directly into `DesignIR`, propagating `test_en` / `scan_en` / `test_clk` cleanly through module boundaries while keeping functional operation (`test_en=0`, `scan_en=0`) intact.
3. Honors `set_test_logic`, `set_clock_gating`, `set_clock_gating_enable`, `set_reset_gating`, `set_ram_test_logic`, `analyze_testability`, `insert_testability_logic`, and `insert_test_logic`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/testability_fixer.py`:
  - `TestLogicConfig`, `ClockGatingConfig`, `IcgCellSpec`, `TestLogicHazardSpec`, `TestabilityFixPlan`, `ClockGatingAnalyzer`, `TestabilityFixer` (extended with `plan_test_logic`, `apply_icg_hookups`, `apply_test_logic_fixes`, and convenience entry points)
- `agent_mama/dft/drc_rules_clock.py`:
  - Sensitized path pruning in `_trace_combinational_pi_sources` / clock & async reset evaluation under shift/test constraints
- `agent_mama/dft/__init__.py`: Export Phase 44 symbols.
- `agent_mama/shell/dispatcher.py`:
  - Bind `set_test_logic`, `set_clock_gating`, `set_clock_gating_enable`, `get_clock_gating_enable`, `report_clock_gating`, `get_clock_gating_cells`, `add_clock_gating_cells`, `delete_clock_gating_cells`, `set_test_logic_options`, `get_test_logic_options`, `report_test_logic`, `set_reset_gating`, `get_reset_gating`, `set_ram_test_logic`, `report_ram_test_logic`, `analyze_testability`, `insert_testability_logic`, and integrate with `insert_test_logic`.
- `tests/test_phase44_test_logic.py`: `M056` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase44_test_logic.py`)

- Integrated Clock Gating cells (`GEN_ICG` & discrete `DLAT+AND`) are detected, reported (`report_clock_gating`), and connected to `scan_en` or `scan_en | test_en`, clearing `C22`/`C25`/`C26`/`T3`.
- Internal/divider clocks (`C2`/`C13`) and internally generated active-low/active-high async sets/resets (`C6`/`C8`) receive `DesignIR` bypass/gating logic under `set_test_logic -clock on -set on -reset on`, leaving **0 clock/reset DRC violations** and **100% scannable flops** (`S3`/`S4` cleared).
- `-ram_write on` suppresses `A1`/`A2` shift write hazards cleanly, `analyze_testability` performs non-destructive preview, and full `python -m unittest discover -s tests -v` passes with zero regressions.
