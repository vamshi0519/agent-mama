# Phase 70 Implementation Plan: Simulation Mismatch & Failure Diagnosis Analyzer (Stage J Closure)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage J — Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70 Closure)
> **Phase:** Phase 70 — Simulation Mismatch & Failure Diagnosis Analyzer
> **Milestones Covered:** `M088`, `M089`, `M090`
> **Status:** Completed
> **Primary Modules:** `agent_mama/sim/mismatch_analyzer.py`, `agent_mama/sim/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase70_mismatch_closure.py`

---

## 1. Goal & Scope

Complete **Stage J (Native Event-Driven Simulator, SDF Timing & Mismatch Debug)** with an automated root-cause failure diagnosis engine linking flat-model backward fan-in cone analysis, runtime monitors, SDF timing checks, VCD waveform state, DRC violations, and library inspection (**Milestones M088, M089, M090**):

1. **Mismatch & Failure Diagnosis Engine (`agent_mama/sim/mismatch_analyzer.py` — Milestone M088):**
   - Trace failing PO and `SCAN_UNLOAD`/`SCAN_SHIFT` cycles from `SimulationResult.mismatches` or imported failure logs (`FailureEntry`) backward through `FlatModel` fan-in cones (`trace_fanin_cone`), correlating:
     - **Timing / Hold-Skew Races (`TIMING_VIOLATION`, `CLOCK_SKEW_OR_PERIOD`):** Correlates `TimingViolationRecord` (`HOLD`/`SETUP`), `ClockViolationRecord`, missing lockup latches across clock domains, and VCD clock arrival offsets directly to the offending sequential instance (`hier_instance`).
     - **Inverted-Clock Polarity (`INVERTED_CLOCK_POLARITY`):** Inspects upstream clock trees on failing sequential gates for odd-parity clock inversion (`INV` chain / `clock_polarity` mismatch / off-state conflict) and corroborating VCD clock edge transitions.
     - **Constraint / PI-Tie Conflicts (`CONSTRAINT_OR_PI_TIE_CONFLICT`):** Correlates tied/constrained PIs, mask constraints, and active `DrcViolation` instances intersecting the failing cone.
     - **Shadow / X-Capture Sources (`SHADOW_OR_X_CAPTURE`):** Traces unexpected `"X"`/`"Z"` observations upstream to uninitialized flops, latches, `TIEX`, or unmasked RAM/blackbox cells in the cone.
     - **Scan Shift Pipeline Bugs (`SHIFT_PATH_CORRUPTION`) & Library/Logic Mismatches (`LIBRARY_OR_PIN_MISMATCH`, `COMBINATIONAL_OR_LOGIC_MISMATCH`):** Incorporates `ParallelShiftMonitor` `ShiftCellMismatch` localization and `CellLibraryRegistry` cell verification to rank suspect gates/flops (`SuspectRootCause`).
   - Support structured tester/simulation failure log export and round-trip import (`write_failures_file`, `read_failures_file`) and text/JSON diagnosis report serialization (`write_diagnosis_report`, `format_diagnosis_report`).
2. **Tessent `check_testbench_simulations` Contract Verification (`Milestone M089`):**
   - Ensure `check_testbench_simulations -report_status` emits crisp Tessent status tables (`status`, `mode`, `patterns`, `mismatch_count`, `timing_violation_count`, `vcd_path`, canonical pass/fail banner) and `-get_status_dictionary` returns the complete, consistent JSON payload across pass/fail, SDF, monitor, and VCD runs.
3. **Shell Diagnosis Commands (`commands_atpg_sim.py`, `dispatcher.py`):**
   - Implement `analyze_simulation_mismatches`, `report_mismatch_sources`, `write_failures`, `read_failures`, `diagnose_failures`, `write_diagnosis`, `display_diagnosis_report`, plus `set_diagnosis_options`, `get_diagnosis_options`, and `clear_diagnosis`.
4. **Stage J Closure Regression (`tests/test_phase70_mismatch_closure.py` — Milestone M090):**
   - End-to-end Stage J test suite verifying Parallel + Serial simulation + Clock/Parallel Monitors + SDF Timing + IEEE 1364 `.vcd` streaming/slicing + automated root-cause localization (`M088`) + `check_testbench_simulations` contracts (`M089`) + full Stage J flow (`M090`).

> **Layering Constraint:** `agent_mama/sim/mismatch_analyzer.py` is **Layer 2** (`agent_mama/sim/`): imports only Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `agent_mama.sim` modules (`monitors`, `sdf_parser`, `simulator`, `vcd_writer`). Never import `dft`, `atpg`, `shell`, `agents`, or `ui`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Mismatch & Failure Diagnosis Analyzer (`agent_mama/sim/mismatch_analyzer.py`, `agent_mama/sim/__init__.py`)
1. Define data models:
   - `RootCauseCategory` (`TIMING_VIOLATION`, `CLOCK_SKEW_OR_PERIOD`, `INVERTED_CLOCK_POLARITY`, `CONSTRAINT_OR_PI_TIE_CONFLICT`, `SHADOW_OR_X_CAPTURE`, `SHIFT_PATH_CORRUPTION`, `LIBRARY_OR_PIN_MISMATCH`, `COMBINATIONAL_OR_LOGIC_MISMATCH`).
   - `DiagnosisOptions(max_cone_depth=8, cycle_tolerance=1, max_suspects=10, include_vcd_trace=True)`.
   - `FailureEntry(pattern_id, cycle, kind, signal, bit_index, expected, actual, time_ps, chain_name=None, cell_idx=None)`.
   - `SuspectRootCause(rank, score, category, confidence, hier_instance, gate_id, cell_name, signal, pattern_id, cycle, time_ps, evidence, cone_instances, remediation)`.
   - `MismatchSourceRecord(failure, target_instance, cone_gate_ids, cone_instances, clock_domains, vcd_snapshot, suspects)`.
   - `DiagnosisReport(top_module, mode, passed, mismatch_count, timing_violation_count, failure_entries, mismatch_sources, suspects, options)`.
2. Implement backward cone & root-cause analysis (`MismatchAnalyzer`):
   - `failures_from_simulation_result(sim_result) -> tuple[FailureEntry, ...]`
   - `write_failures_file(failures, path)` and `read_failures_file(path)` raising `SimulationError` (`SIM-040`/`SIM-404`) cleanly on missing/malformed failure logs.
   - `trace_fanin_cone(flat_model, target_signal, *, max_depth=8)` resolving `FlatGate` IDs/instances backward across POs, scan chain cells, and internal nets, checking clock-input inverter parity, sequential primitives, and PI constraints.
   - `analyze(...) -> DiagnosisReport`: ranks suspects deterministically across all available evidence (`TimingViolationRecord`, `ClockViolationRecord`, `ShiftCellMismatch`, `DrcViolation`, `CellLibraryRegistry`, `VcdIndexedReader` state around `time_ps`, and backward cone topology).
   - `write_diagnosis_report(report, path, *, fmt="text")` and `format_diagnosis_report(report)` / `format_mismatch_sources(report)`.
3. Export new Phase 70 classes & helpers in `agent_mama/sim/__init__.py`.

### Step 2: Polish `check_testbench_simulations` Status Formatting & Wire Diagnosis Shell Commands
1. In `agent_mama/shell/commands_atpg_sim.py`:
   - Enhance `execute_check_testbench_simulations -report_status` to emit structured Tessent pass/fail status summary including top module, mode, simulated/passed/failed pattern counts, mismatch count, timing violation count, monitor violations, and VCD artifact path if present, while keeping `-get_status_dictionary` JSON schema exact and consistent (**M089**).
   - Implement `execute_analyze_simulation_mismatches`, `execute_report_mismatch_sources`, `execute_write_failures`, `execute_read_failures`, `execute_diagnose_failures`, `execute_write_diagnosis`, `execute_display_diagnosis_report`, `execute_set_diagnosis_options`, `execute_get_diagnosis_options`, and `execute_clear_diagnosis`.
2. In `agent_mama/shell/dispatcher.py`:
   - Initialize `self.diagnosis_options`, `self.loaded_failures`, and `self.last_diagnosis_report` on `CommandDispatcher.__init__`.
   - Register switch specs & handler bindings for all Phase 70 diagnosis commands (matching `commands_kb.json`).

### Step 3: Write Phase 70 & Stage J Closure Verification Suite (`tests/test_phase70_mismatch_closure.py`)
1. **Milestone M088 — Automated Root-Cause Diagnosis:**
   - **Case 1 (Clock-skew / missing-lockup timing race):** Run SDF-annotated serial simulation without lockup -> `analyze_simulation_mismatches` classifies `TIMING_VIOLATION` and identifies exact `u_f1` suspect instance!
   - **Case 2 (Inverted-clock polarity):** Inject an inverted clock buffer on a capture/shift flop clock branch (or inverted clock off-state), run simulation to failure -> `analyze_simulation_mismatches` detects odd clock inversion parity & pinpoints the affected flop/inverter as `INVERTED_CLOCK_POLARITY`!
   - **Case 3 (Constraint / PI-tie & shift corruption):** Perturb a PI tie constraint or expected scan/PO signature -> `analyze_simulation_mismatches` & `diagnose_failures` localize the suspect fan-in gate/constraint cone cleanly!
2. **Milestone M089 — `check_testbench_simulations` Tessent Output Contracts:**
   - Verify `-report_status` and `-get_status_dictionary` outputs across passing/failing, SDF, VCD, and monitor scenarios (plus `SIM-011` exception vs `-ignore_errors`).
3. **Milestone M090 — Full Stage J Regression:**
   - Single end-to-end flow combining scan insertion -> pattern generation -> Verilog Parallel + Serial testbench emission -> Monitors + SDF + `.vcd` streaming/indexing -> `write_failures` / `read_failures` round-trip -> `diagnose_failures` / `report_mismatch_sources` / `write_diagnosis` / `display_diagnosis_report`, followed by `test_phase01_architecture.py` and the full repository test suite (`python -m unittest discover -s tests`).

---

## 3. Target Files
- `agent_mama/sim/mismatch_analyzer.py` (new — `MismatchAnalyzer`, backward cone tracer, root-cause classifier, failure log I/O, diagnosis report formatters)
- `agent_mama/sim/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`analyze_simulation_mismatches`, `report_mismatch_sources`, `write_failures`, `read_failures`, `diagnose_failures`, `write_diagnosis`, `display_diagnosis_report`, `*_diagnosis*`, `-report_status` polish)
- `agent_mama/shell/dispatcher.py` (switch specs, diagnosis state, and handler bindings)
- `tests/test_phase70_mismatch_closure.py` (new — M088, M089, M090 & Stage J closure verification suite)
