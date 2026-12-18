# Phase 37 Implementation Plan — DRC Simulator Core: General (`G`) & Procedure (`P1`–`P96`) Rules

- **Phase:** Phase 37 (Stage F Part 3)
- **Milestone Covered:** [`M047`](../milestones/M047_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_37_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_37_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 37 establishes the extensible Stage F **DRC Engine Core** (`agent_mama/dft/drc_engine.py`) and implements the first two foundational rule families (**General `G1`–`G14`** and **Test Procedure `P1`–`P96`** in `agent_mama/dft/drc_rules_gp.py`). Violations respect `DrcKnowledgeBase` handling policies (`set_drc_handling` / `get_drc_handling`), occurrence waivers (`waive_drc_violation`), and halt `SETUP -> ANALYSIS` transitions cleanly with exact Tessent `// Error: [RULE] ...` formatting (**Milestone `M047`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_engine.py` | **Create** | `DrcAnalysisOptions`, `DrcContext`, `DrcRunReport`, extensible `DrcEngine` framework (`check_design_rules`, family evaluator registry, handling policy & waiver application, formatted `write_drc_report` / violation summaries) |
| `agent_mama/dft/drc_rules_gp.py` | **Create** | `evaluate_g_rules` (`G1`–`G14` general setup, library, constraint, clock/scan-enable overlap & conflict checks) and `evaluate_p_rules` (`P1`–`P96` `.testproc` structural, cycle, waveform, `test_setup`, `load_unload`, `shift`, `capture`, `seq_transparent`, `shadow_observe`, `test_end`, and NCP checks backed by Phase 31 simulator) |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export `DrcEngine`, `DrcContext`, `DrcAnalysisOptions`, `DrcRunReport`, `evaluate_g_rules`, and `evaluate_p_rules` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.drc_engine`, bind `check_design_rules`, `set_drc_handling`, `get_drc_handling`, `report_drc_rules`, `report_drc_violations`, `clear_drc_violations`, `waive_drc_violation`, `unwaive_drc_violation`, `report_waived_drcs`, `set_drc_analysis_options`, `get_drc_analysis_options`, `write_drc_report`, and hook `SETUP -> ANALYSIS` DRC gate cleanly |
| `tests/test_phase37_drc_gp.py` | **Create** | Targeted `G1`–`G14` & `P1`–`P96` unit tests, `set_drc_handling` / waiver policy verification, `SETUP -> ANALYSIS` halt formatting (`M047`), and Tcl workflow regression |

---

## 3. Architecture & Technical Design (`Layer 2`)

### 3.1 `agent_mama/dft/drc_engine.py`
- **Strictly Layer 2:** Imports Python stdlib, Layer 0 (`errors.DrcViolationError`, `Severity`, `SourceSpan`, `knowledge.DrcKnowledgeBase`), Layer 1 (`models`, `procfile_engine`), and sibling `agent_mama.dft.learning`. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
- **`DrcContext`:** Bundles `design`, `flat_model`, `cell_registry`, `scan_modes`, `procfile`, `learning`, `tied_signals`, `input_constraints`, `cell_constraints`, `pattern_set`, `context_string`, `handling_overrides`, and `waived_occurrences`.
- **`DrcEngine`:**
  - Registers family evaluators (`G`, `P` in Phase 37; `T`, `C`, `S`, extended, plugin families in Phases 38–42).
  - Applies effective severity (`Error` | `Warning` | `Note` | `Ignore`) from `DrcKnowledgeBase` + user overrides + waivers onto every `DrcViolation` occurrence (`G4-1`, `P5-1`, etc.).
  - Formats structured Tessent violation diagnostics (`// Error: [P5] ...` / `// Warning: ...`) and populates `session.drc_violations` & `DrcRunReport`.

### 3.2 `agent_mama/dft/drc_rules_gp.py`
- **General Rules (`G1`–`G14`):**
  - `G1`–`G3`: Missing current design (`G1`), missing cell library for non-primitive cells (`G2`), missing `.testproc` in `patterns -scan` (`G3`).
  - `G4`–`G8`: Clock overlaps tied/constant pin (`G4`), missing chains/modes in `patterns -scan` (`G5`), unknown setup constraint pin (`G6`), scan_enable overlaps clock pin (`G7`), duplicate chain names (`G8`).
  - `G9`–`G14`: Invalid timeplate period (`G9`), unresolved setup fatal errors (`G10`), pattern mismatch (`G12`), mode enable vs `CT0`/`CT1` polarity conflict (`G13`).
- **Procedure & Waveform Rules (`P1`–`P96`):**
  - `P1`–`P10`: Missing standard procedures `test_setup`/`load_unload`/`shift`/`capture` (`P1`), empty/malformed procedure (`P2`), undefined timeplate (`P3`), undefined pin (`P4`), missing `force_pi` prior to `measure_po` in `capture` (`P5`), `shift` missing clock pulse (`P6`), `load_unload` missing `apply shift` (`P7`), `test_setup` failing clock/reset off-state init (`P8`), capture async/clock conflict (`P9`), bidi contention (`P10`).
  - `P11`–`P96`: Systematic parameterizable evaluator covering timing offsets (`P11`–`P14`), shift vs capture scan-enable state (`P15`–`P16`), `test_end` / `seq_transparent` / `shadow_observe` / NCP checks (`P17`–`P30`), multi-pulse / pin-direction / cycle-ordering invariants (`P31`–`P75`), and waveform-simulation validation via Phase 31 `simulate_test_sequence` (`P76`–`P96`).

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `check_design_rules [-rule <pat>] [-ignore_errors]`
- `set_drc_handling <rule_id> <Error|Warning|Note|Ignore>` & `get_drc_handling <rule_id>`
- `report_drc_rules [rule_id]` / `report_drc_violations` / `clear_drc_violations` / `write_drc_report`
- `waive_drc_violation <occ_id>` / `unwaive_drc_violation <occ_id>` / `report_waived_drcs`
- `set_drc_analysis_options` / `get_drc_analysis_options`
- `set_system_mode analysis` (`SETUP -> ANALYSIS` DRC gate formatting exact Tessent `// Error: [RULE]` blockers for **`M047`**).

---

## 5. Planned Verification (`tests/test_phase37_drc_gp.py`)

1. **`G1`–`G14` Sanity Checks:** Trigger & verify `G1`, `G2`, `G3`, `G4` (clock vs `CT0`/`tied_signals`), `G6`, `G7` (`scan_enable` on clock), `G8` (duplicate chains), `G9` (zero period), and `G13` (mode enable conflict).
2. **`P1`–`P96` Procedure & Waveform Checks:** Verify missing procedures (`P1`), missing `apply shift` (`P7`), missing `force_pi` in capture (`P5`), missing clock pulse in `shift` (`P6`), missing `test_setup` off-state init (`P8`), measure-pulse timing collision (`P14`), active `scan_enable` during `capture` (`P16`), and cycle-simulation waveform validation (`P76`–`P96`).
3. **Handling Overrides, Waivers & `SETUP -> ANALYSIS` Halt (`M047`):** Verify `set_drc_handling` (respecting KB non-overridable rules vs warnings), `waive_drc_violation`, exact Tessent error formatting halting `set_system_mode analysis`, `-ignore_errors` bypass, and full `python -m unittest discover -s tests -v` pass.
