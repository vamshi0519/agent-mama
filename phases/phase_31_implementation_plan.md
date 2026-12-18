# Phase 31 Implementation Plan — Test Procedure File (`.testproc` / `.proc`) Parser, Validator & Generator

- **Phase:** Phase 31 (Stage E Part 3)
- **Milestone Covered:** [`M039`](../milestones/M039_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_31_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_31_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 31 delivers `agent_mama/core/procfile_engine.py`, implementing full parsing, semantic & cycle-timing validation, Named Capture Procedure (`NCP`) modeling, waveform synthesis/simulation, and canonical generation of Tessent Test Procedure Files (`.testproc` / `.proc`), tightly interoperable with Phase 30's `.tcd` `scan_modes` / `tcd_procedures` and ready for downstream Stage F DRC (`check_testproc_timing`), Stage H ATPG, and Stage I Verilog testbench/STIL/WGL generation.

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/procfile_engine.py` | **Create** | `.testproc` lexer/parser (`timeplate`, `procedure`, `apply shift`, `cycle`, `force`, `measure`, `pulse`, `call`, Named Capture Procedures), AST/IR models, timing/DRC validator, cycle-accurate waveform simulator (`simulate_procedure` / `simulate_test_sequence`), `.tcd` -> `.testproc` synthesizer, canonical formatter, `ProcfileManager` |
| `agent_mama/core/__init__.py` | **Modify** | Export all Phase 31 dataclasses, simulator types, parser/formatter functions, and `ProcfileManager` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.procfile = ProcfileManager()`, add supplemental switch schemas, and bind handlers for `.testproc`, timeplate, procedure, constraint, and ATPG timing commands |
| `tests/test_phase31_procfile_engine.py` | **Create** | Parse/write round-trip, `validate_procfile` / `check_testproc_timing` hazard checks, cycle-accurate waveform simulation (`M039`), `.tcd` -> `.testproc` synthesis, and Tessent Shell Tcl workflow suite |

---

## 3. Architecture & Technical Design (`Layer 1`: `procfile_engine.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 1**: may import Python stdlib, Layer 0 (`agent_mama.errors.ProcfileError`, `Severity`, `SourceSpan`), and sibling Layer 1 modules (`models`, `tcd_engine`). Zero imports from `dft`, `atpg`, `sim`, `shell`, `agents`, or `ui`.
- Uses `ProcfileError` codes:
  - `PROC-001`: Lexer / syntax error with `SourceSpan(file, line, col)`.
  - `PROC-002`: Timing / waveform geometry error (`period <= 0`, negative time, pulse/strobe exceeding period, pulse-strobe race hazard).
  - `PROC-003`: Procedure / reference / pin-direction error (undefined `timeplate`, missing `shift` on `apply shift`, recursive `call` cycle, forcing `OUTPUT` pin).
  - `PROC-004`: File I/O / overwrite error (`write_procfile` without `-replace`).

### 3.2 Data Models & AST
- `PulseSpec(pin, offset, width, off_state="0", polarity="1")`
- `TimeplateSpec(name, period=100.0, force_pi=0.0, measure_po=40.0, pulses={}, offsets={}, resolution="1ns", time_unit="ns")`
- Statement AST nodes:
  - `ForceStmt(pin, value, time=None)`
  - `MeasureStmt(pin, value="X", time=None)`
  - `PulseStmt(pin, polarity=None)`
  - `CycleStmt(timeplate_ref=None, actions=(), repeat=1, comment=None)`
  - `ApplyStmt(target="shift", count=1, pad_values={})`
  - `CallStmt(procedure_name, args=())`
- `ProcedureSpec(name, kind="standard", timeplate_name=None, statements=[], mode_scope=None, attributes={})`
  - Supports standard procedures (`test_setup`, `load_unload`, `shift`, `capture`, `seq_transparent`, `test_end`, `shadow_observe`) plus **Named Capture Procedures (`NCPs`)** (multi-cycle launch/capture sequences for LOC/LOS at-speed patterns).
- `ProcFileDocument(timeplates={}, procedures={}, capture_procedures={}, pin_constraints={}, shift_constraints={}, capture_constraints={}, test_setup_sequences=[], options={}, source_file=None)`

### 3.3 Cycle-Accurate Waveform Simulator (`Milestone M039`)
- `TimingEvent(time_ns, pin, action, value)`
- `CycleWaveform(cycle_index, period, timeplate_name, procedure_name, events, end_pin_states, sampled_measures)`
- `WaveformTimeline(cycles, total_duration_ns, pin_history)`
- `simulate_procedure(doc, proc_name, *, shift_count=None, scan_in_vectors=None, pi_vectors=None, design=None) -> WaveformTimeline`
- `simulate_test_sequence(doc, sequence=("test_setup", "load_unload", "capture", "load_unload", "test_end"), ...) -> WaveformTimeline`
- Accurately computes intra-cycle `(time_ns, pin, value)` edges:
  - Applies `pi_constraints` / `shift_constraints` / `capture_constraints`.
  - Schedules `force_pi` at `tp.force_pi`, explicit timed `force <pin> <val> <time>`, `measure_po` at `tp.measure_po`, explicit `measure`, and `pulse <clk>` (`off_state` -> active at `offset` -> `off_state` at `offset + width`).
  - Unrolls `apply shift [N]` across `N` scan cycles (feeding per-cycle scan-in bit slices when provided) and expands `call <proc>` safely with cycle detection.

### 3.4 Validator & Synthesizer
- `validate_procfile(doc, design=None, *, check_timing=True, raise_on_error=False) -> tuple[bool, list[str]]`
  - Checks: positive periods, timing offsets within `[0, period)`, `pulse.offset + pulse.width <= period`, measure-vs-pulse collision/race (`offset <= measure_po <= offset + width`), `apply shift` requires valid `shift` procedure, `call` target resolution & cycle freedom, `DesignIR` port existence & direction safety (e.g. cannot `force` an `OUTPUT` or `measure` an unnamed non-existent port).
- `generate_procfile_from_design(design, *, scan_modes=None, core=None, period=100.0, timeplate_name="gen_tp1") -> ProcFileDocument`
  - Synthesizes complete `.testproc` (timeplate + `test_setup`, `load_unload`, `shift`, `capture`, `test_end`) directly from `DesignIR`, `ScanMode`, or Phase 30 `TcdCoreDescription` (`tcd_procedures`).
- `parse_procfile_text` & `format_procfile` supporting nested `{ ... }`, `//` & `/* ... */` comments, shorthand & longhand `.testproc` constructs.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

Commands to bind in `agent_mama/shell/dispatcher.py`:
- **I/O & Validation:** `read_procfile` (`SETUP>`), `write_procfile` (`ANALYSIS>`, `INSERTION>`), `validate_procfile`, `check_testproc_timing`
- **Timeplates:** `add_timeplate`, `report_timeplates`, `set_timeplate_options`, `get_timeplate_options`
- **Procedures & NCPs:** `add_procedure`, `delete_procedures`, `report_procedures`, `set_capture_procedure`, `report_capture_procedures`
- **Constraints & Sequences:** `add_capture_constraints`, `delete_capture_constraints`, `add_shift_constraints`, `delete_shift_constraints`, `add_test_setup_sequences`, `delete_test_setup_sequences`
- **ATPG / External Capture Timing Options:** `set_atpg_timing_options`, `get_atpg_timing_options`, `set_external_capture_options`, `get_external_capture_options`, `get_atpg_launch_capture_ratio`, `set_occ_capture_cycles`, `get_occ_capture_cycles`

---

## 5. Planned Verification (`tests/test_phase31_procfile_engine.py`)

1. **Syntax & Round-Trip Fidelity:** Parse multi-timeplate `.testproc` containing `test_setup`, `load_unload` (`apply shift`), `shift`, `capture`, `seq_transparent`, `test_end`, `shadow_observe`, and Named Capture Procedures (`NCPs`), format via `write_procfile`, reload, and verify structural & timing equality.
2. **Timing & Semantic Validation (`validate_procfile` / `check_testproc_timing`):** Verify catch of period overflow, pulse+width > period, measure-during-clock-pulse race hazard, unresolved `call` cycle, missing `shift`, and pin-direction violation against `DesignIR` (`PROC-002` / `PROC-003`).
3. **Cycle-Accurate Simulation (`Milestone M039`):** Run `simulate_test_sequence` over `test_setup` -> `load_unload` (with `apply shift 4` + scan-in data) -> `capture` -> `load_unload` -> `test_end` and Named Capture Procedure (`LOC` launch/capture); assert exact cycle counts, timestamps (`ns`), pulse edges (`0 -> 1 -> 0`), strobe timestamps, and shift bit progression.
4. **TCD -> `.testproc` Synthesis & Tcl Shell E2E:** Elaborate design + load `.tcd` -> generate `.testproc` via `write_procfile`, read into a fresh session via `read_procfile` (verifying `SETUP>` / `ANALYSIS>` mode guardrails), mutate timeplate/constraints/procedures via Tcl commands, and verify full suite `python -m unittest discover -s tests -v`.
