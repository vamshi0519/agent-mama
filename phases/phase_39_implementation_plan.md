# Phase 39 Implementation Plan — Clock Rules (`C1`–`C30`) & Pre-DFT Clock/Scan Rules (`DFT_C`, `DFT_S`)

- **Phase:** Phase 39 (Stage F Part 5)
- **Milestone Covered:** [`M049`](../milestones/M049_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_39_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_39_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 39 builds `agent_mama/dft/drc_rules_clock.py` (`Layer 2`), implementing comprehensive clock, async set/reset, clock-gating (ICG), capture-race, and pre-DFT readiness checks across **`C1`–`C30`**, **`DFT_C1`–`DFT_C15`**, and **`DFT_S1`–`DFT_S8`** (plus **`D12`** load-to-capture disturbance), alongside bounded PODEM-style ATPG justification (`set_drc_handling -atpg_analysis`) and initial cone backtraces (`analyze_drc_violation`) for **Milestone `M049`**.

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_rules_clock.py` | **Create** | `ClockJustificationResult`, `ClockAnalysisReport`, `justify_pin_state`, `ClockRuleAnalyzer`, `evaluate_c_rules`, `evaluate_dft_cs_rules` |
| `agent_mama/dft/drc_engine.py` | **Modify** | Add `atpg_analysis_rules: frozenset[str]` to `DrcAnalysisOptions` so per-rule `set_drc_handling <rule> -atpg_analysis on/off` flows cleanly into `DrcContext.options` |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 39 clock DRC classes, `justify_pin_state`, `evaluate_c_rules`, and `evaluate_dft_cs_rules` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Register `"C"`, `"DFT_C"`, and `"DFT_S"` evaluators on `self.drc_engine`; extend `set_drc_handling` with `-atpg_analysis`; bind `analyze_drc_violation`, `add_clocks`, `delete_clocks`, `report_clocks`, `add_async_reset_signals`, `delete_async_reset_signals`, `add_gated_clocks`, `delete_gated_clocks`, `add_clock_muxes`, `delete_clock_muxes`, `add_clock_groups`, `delete_clock_groups`, `report_clock_groups`, `add_clock_domain_crossings`, `delete_clock_domain_crossings` |
| `tests/test_phase39_clock_drc.py` | **Create** | Comprehensive clock/reset hazard verification (`C1`–`C30`, `DFT_C1`–`DFT_C15`, `DFT_S1`–`DFT_S8`, `D12`), ATPG justification toggling via `set_drc_handling -atpg_analysis`, `analyze_drc_violation` backtraces, KB context/mode validation, and full regression checks |

---

## 3. Technical Architecture & Design

### 3.1 Strict Layer-2 Boundary Invariants
- `agent_mama/dft/drc_rules_clock.py` imports **only** Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core.models`, `agent_mama.core.procfile_engine`), and sibling Layer 2 modules (`drc_engine`, `drc_rules_gp`, `drc_rules_trace`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Bounded ATPG Off-State Justification (`justify_pin_state`)
- Embedded self-contained recursive backtrace / branch-and-bound justifier operating directly over `FlatModel` + `tied_signals` + `input_constraints` + `cell_constraints` + `LearningResult`:
  - Attempts to justify a target sequential pin (`CK`, `SET`, `RST`) to its inactive/off-state logic value by setting unconstrained primary inputs (`PI`s) while excluding the primary clock under test for `C1` / gated-off clocks.
  - Returns `(satisfiable: bool, assignment: dict[int, str], conflict_cone: tuple[int, ...])`.
  - When `set_drc_handling C1 -atpg_analysis on` (or `C6 -atpg_analysis on` or global `set_drc_analysis_options -atpg_analysis on`) is enabled, circuits whose clock/reset gating logic *can* be justified to `off_state` via PIs clear `C1`/`C6` (suppressing structural false positives), while genuinely un-justifiable logic (`UNSAT` e.g. tied/conflicting gating cone) reports `C1`/`C6` with exact `cone_gate_ids`.

### 3.3 Clock & Reset Rule Families (`C1`–`C30`)
1. **Off-State & Structural Reachability (`C1`–`C2`, `C6`, `C21`):**
   - `C1` (`Error`): Sequential clock pin cannot be held at registered `off_state` (supports structural vs `-atpg_analysis` mode).
   - `C2` (`Error`): Sequential `DFF`/`DLAT` clock pin has no structural path back to any registered `add_clocks` primary clock.
   - `C6` (`Error`): Async set/reset pin (`add_async_reset_signals` or flop `SET`/`RST`) cannot be held at inactive off-state (supports `-atpg_analysis`).
   - `C21` (`Error`): Clock pin tied permanently active in test mode (`TIE0`/`TIE1` or `CT0`/`CT1`).
2. **Capture Race, Clock-as-Data & Combinational Loops (`C3`–`C5`, `C7`–`C10`, `C16` / `D12`):**
   - `C3` (`Error`): Clock root feeds combinational data cone of a **same-clock** sequential element (**capture race**), reporting exact `cone_gate_ids`.
   - `C4` (`Warning`): Clock feeds data input of a **different-clock** sequential element.
   - `C5` (`Error`): Clock line drives a combinational cycle / feedback loop without sequential barrier.
   - `C7` (`Error`): Async set and reset simultaneously active during shift or capture.
   - `C8` (`Warning`): Async set/reset driven by a scan/sequential element that toggles during capture.
   - `C9` (`Error`): Async set/reset pulsed concurrently while clock is active (`set/reset-clock race`).
   - `C10` (`Warning`): Multiple distinct clocks pulsed in the same `capture` cycle feeding interacting combinational cones into a common downstream flop (unless masked via `add_clock_groups` / SDC false path).
   - `C16` (`Warning`) & `D12` (`Error`): Clock or scan element state disturbed between end of `load_unload` and start of `capture`.
3. **Polarity, Muxing, Dividers & ICG Rules (`C11`–`C20`, `C22`–`C30`):**
   - `C11` (`Warning`): Inverted clock reaches sequential pin without edge/domain handling.
   - `C12` (`Error`) & `C29` (`Error`): Clock mux (`add_clock_muxes` / `MUX` in clock path) select unstable during shift (`C12`) or toggling during capture (`C29`).
   - `C13` (`Error`): Generated clock divider flop (`clock -> DFF -> clock`) not held constant during shift.
   - `C14` (`Error`): Clock pulses in `load_unload` outside `apply shift`.
   - `C15` (`Error`): Clock active polarity conflicts with `add_clocks` off-state.
   - `C17` (`Error`), `C18` (`Note`), `C20` (`Note`): Differential pair parity (`C17`), clock-to-PO unisolated feedthrough (`C18`), unmasked interacting domains missing CDC/false-path (`C20`).
   - `C22` (`Error`), `C23` (`Warning`), `C24` (`Error`), `C25` (`Error`), `C26` (`Warning`): ICG cell test-enable `TE` controllability (`C22`, `C26`), capture gating blockage (`C23`), missing `CK` connection (`C24`), and nested ICG chain blockage (`C25`).
   - `C27` (`Warning`), `C28` (`Warning`), `C30` (`Warning`): Missing SDC/timeplate period (`C27`), CDC missing lockup (`C28`), shift clock conflicting with PLL lock (`C30`).

### 3.4 Pre-DFT Readiness (`DFT_C1`–`DFT_C15`, `DFT_S1`–`DFT_S8`)
- `DFT_C1`–`DFT_C15`: Evaluates pre-DFT clock & async-reset readiness across sequential flops in `dft` / `dft -scan` (e.g. undeclared primary clock ports `DFT_C1`, unbypassed internal generated clocks `DFT_C2`, undeclared async set/reset pins `DFT_C3`, unbypassed ICG TE pins `DFT_C4`, non-test-controllable clock muxes `DFT_C5`–`DFT_C15`).
- `DFT_S1`–`DFT_S8`: Evaluates pre-DFT scan readiness (missing scan-equivalent mapping in `CellLibraryRegistry` `DFT_S1`, missing scan-enable definition `DFT_S2`, combinational loops blocking scan paths `DFT_S3`, unisolated bidirectional/tristate pins `DFT_S4`–`DFT_S8`).
- *Safety Guardrail:* When `flat_model` has zero sequential elements (`dff_ids` & `dlat_ids` both empty), `evaluate_c_rules` and `evaluate_dft_cs_rules` emit no spurious errors so existing empty-netlist Stage D/E/F setup tests stay 100% green.

---

## 4. `CommandDispatcher` Additions & Extensions (`Layer 3`)

- Extend `set_drc_handling` switches: add optional `handling` default/keep when `-atpg_analysis <bool>` is supplied (`set_drc_handling C1 -atpg_analysis on` or `set_drc_handling C1 Error -atpg_analysis on`). Store per-rule ATPG flags in `self.atpg_analysis_rules: set[str]` and pass into `DrcAnalysisOptions.atpg_analysis_rules`.
- Implement `analyze_drc_violation <occurrence_id>` (`ctx=['*']`, `modes=['analysis', 'insertion']`): resolves `DrcViolation` from `self.session.drc_violations`, reconstructs gate-level backward/forward trace strings over `self.session.flat_model.gates` from `v.cone_gate_ids`, stores `self.last_analyzed_violation`, and prints formatted callout + path dump.
- Implement setup/constraint clock commands (synced cleanly into `design.attributes`):
  - `add_clocks`, `delete_clocks`, `report_clocks`
  - `add_async_reset_signals`, `delete_async_reset_signals`
  - `add_gated_clocks`, `delete_gated_clocks`
  - `add_clock_muxes`, `delete_clock_muxes`
  - `add_clock_groups`, `delete_clock_groups`, `report_clock_groups`
  - `add_clock_domain_crossings`, `delete_clock_domain_crossings`

---

## 5. Planned Verification (`tests/test_phase39_clock_drc.py`)

1. **Clock Off-State (`C1`, `C6`) & `-atpg_analysis` Toggle:** Test an AND-gated clock and an OR-gated clock where structural analysis flags `C1`, while enabling `set_drc_handling C1 -atpg_analysis on` justifies the PI-controllable gate off-state cleanly; verify permanently tied gating still fails `C1` with conflict `cone_gate_ids`.
2. **Capture Race (`C3`/`C4`), Async Hazards (`C6`–`C9`), Multi-Clock (`C10`) & ICG (`C22`–`C26`):** Verify `C3` clock-feeding-same-clock-data with `cone_gate_ids`, `C7` simultaneous set/reset, `C9` reset-clock pulse race, `C10` interacting multi-clock capture vs cleared by `add_clock_groups`, and `C22`/`C26` ICG `TE` hazards.
3. **Pre-DFT (`DFT_C`, `DFT_S`), `analyze_drc_violation`, Tcl Commands & Regression:** Verify `DFT_C1`–`DFT_C4` & `DFT_S1`–`DFT_S2`, end-to-end Tcl flows (`add_clocks`, `add_async_reset_signals`, `add_clock_groups`, `check_design_rules`, `analyze_drc_violation C3-1`), KB context/mode errors, and full `python -m unittest discover -s tests -v`.
