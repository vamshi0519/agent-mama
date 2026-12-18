# Milestone M049 Implementation Plan — Clock DRCs (`C1`–`C30`), Pre-DFT (`DFT_C`, `DFT_S`) & `-atpg_analysis` Backtraces

- **Milestone ID:** `M049`
- **Stage & Phase:** Stage F — Phase 39
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_39_implementation_plan.md](../phases/phase_39_implementation_plan.md)
- **Brain Artifact Plan:** [phase_39_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_39_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L277):**
Clock DRCs detect real clock/reset hazards accurately and support `set_drc_handling -atpg_analysis` + `analyze_drc_violation` backtraces.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/drc_rules_clock.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`core`), and sibling `dft` modules (`drc_engine`, `drc_rules_gp`, `drc_rules_trace`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Bounded ATPG off-state justification (`justify_pin_state`) executes when `set_drc_handling <rule> -atpg_analysis on` (or `set_drc_analysis_options -atpg_analysis on`) is set, resolving false structural `C1`/`C6` hazards when primary inputs can hold the clock/reset inactive.
3. Every `C`/`DFT_C`/`DFT_S` violation populates `DrcViolation.cone_gate_ids`, `clock_name`, and `callout_text`, enabling `analyze_drc_violation <occ_id>` to dump deterministic backward/forward gate cones in `ANALYSIS>` / `INSERTION>`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/drc_rules_clock.py`:
  - `ClockJustificationResult`, `ClockAnalysisReport`, `justify_pin_state`, `ClockRuleAnalyzer`, `evaluate_c_rules`, `evaluate_dft_cs_rules`
- `agent_mama/dft/drc_engine.py`:
  - `DrcAnalysisOptions.atpg_analysis_rules` field
- `agent_mama/dft/__init__.py`: Export Phase 39 symbols
- `agent_mama/shell/dispatcher.py`:
  - Register `"C"`, `"DFT_C"`, and `"DFT_S"` evaluators on `self.drc_engine`
  - Extend `set_drc_handling` with `-atpg_analysis`
  - Implement `analyze_drc_violation`, `add_clocks`, `delete_clocks`, `report_clocks`, `add_async_reset_signals`, `delete_async_reset_signals`, `add_gated_clocks`, `delete_gated_clocks`, `add_clock_muxes`, `delete_clock_muxes`, `add_clock_groups`, `delete_clock_groups`, `report_clock_groups`, `add_clock_domain_crossings`, `delete_clock_domain_crossings`
- `tests/test_phase39_clock_drc.py`: `M049` verification suite

---

## 3. Acceptance Matrix (`tests/test_phase39_clock_drc.py`)

- Accurate detection of `C1` (off-state uncontrollability), `C2` (unregistered clock path), `C3`–`C5` (same-clock capture race, cross-clock clock-as-data, clock feedback loop), `C6`–`C9` (async set/reset contention/race), `C10` (interacting multi-clock capture), `C11`–`C21` (mux/divider/polarity/load-to-capture), `C22`–`C26` (ICG TE/enable hazards), and `C27`–`C30`.
- Per-rule `set_drc_handling C1 -atpg_analysis on` (and `C6`) proves PI off-state satisfiability vs `UNSAT` failure, leaving `cone_gate_ids` accurate in `UNSAT` cases.
- Pre-DFT readiness rules (`DFT_C1`–`DFT_C15`, `DFT_S1`–`DFT_S8`) report missing clock/reset/scan declarations cleanly.
- `analyze_drc_violation <occurrence_id>` outputs backtrace gate-cone path and callout text, and `python -m unittest discover -s tests -v` passes with zero regressions.
