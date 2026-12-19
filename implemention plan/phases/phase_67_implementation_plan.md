# Phase 67 Implementation Plan: Clock Period Monitoring & Parallel Shift Cell Monitoring

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage J — Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70)
> **Phase:** Phase 67 — Clock Period Monitoring & Parallel Shift Cell Monitoring
> **Milestones Covered:** `M085`
> **Status:** Completed
> **Primary Modules:** `agent_mama/sim/monitors.py`, `agent_mama/sim/simulator.py`, `agent_mama/sim/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase67_monitors.py`

---

## 1. Goal & Scope

Implement native runtime monitors inside `agent_mama/sim/monitors.py` integrated with `EventSimulationKernel` and `TestbenchSimulator` to deliver Tessent-compatible clock monitoring and per-shift internal scan-cell debugging (**Milestone M085**):

1. **Tessent Clock Period & OCC Transition Monitoring (`ClockPeriodMonitor`):**
   - Attaches value-change watchers (`kernel.add_watcher(clk_name, ...)`) onto every configured clock net (`TestbenchConfig.clock_periods` and optional `occ_fast_clocks`).
   - Enforces **1% period tolerance** (`tolerance_pct = 1.0` default from `.v.cfg` `CLOCK_TOLERANCE_PCT`) over up to `TESSENT_CLOCK_MONITOR_CYCLES` edges (`default = 10`).
   - Supports **OCC (On-Chip Clock Controller) fast-clock checks**: verifies capture fast-clock periods/pulse widths and flags unexpected fast-clock transitions occurring while `scan_enable == 1` (shift mode).
   - Emits structured `ClockViolationRecord(clock_name, kind, cycle_idx, observed_ps, expected_ps, tolerance_ps, time_ps)` entries (`kind` in `"PERIOD" | "OCC_GLITCH" | "OCC_BURST"`) and `[CLK_MON]` logs.
2. **Parallel Shift Cell Monitoring (`ParallelShiftMonitor` — `SIM_PARALLEL_MONITOR` / `SIM_SHIFT_DEBUG`):**
   - Computes expected golden scan-chain state at every single serial shift clock cycle (both **LOAD** and **UNLOAD**) across every scan chain (`chain_cells`), tracking exact `read_dff(node_id)` internal scan-cell states on `EventSimulationKernel`.
   - When `SIM_PARALLEL_MONITOR` is active, compares **every internal scan cell (`cell[0] .. cell[N-1]`)** immediately after each shift cycle against the golden expected shift-register pipeline state (supporting `invert` flags or golden reference transitions).
   - On the very first corrupted shift cell/cycle (e.g., stuck scan flop, broken serial chain link, missing lockup timing race, scan-mux control fault, or clock inversion), **`ParallelShiftMonitor` immediately pinpoints the exact `(pattern_id, phase, chain_name, shift_cycle, cell_idx, hier_instance, expected_bit, actual_bit, time_ps)`** BEFORE the corrupted bit ever reaches `scan_out`!
   - When `SIM_SHIFT_DEBUG` is enabled, captures full per-shift cycle bit vectors `[SHIFT_DEBUG]` for chain visualization and Phase 70 diagnosis.
3. **Runtime Integration & Shell Controls (`simulator.py`, `commands_atpg_sim.py`, `dispatcher.py`):**
   - Honor `.v.cfg` flags (`SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`, `CLOCK_TOLERANCE_PCT`, `TESSENT_CLOCK_MONITOR_CYCLES`), plusargs (`+SIM_CLOCK_MONITOR`, `+SIM_PARALLEL_MONITOR`, `+SIM_SHIFT_DEBUG`), and `SimulationOptions` toggles (`set_simulation_options` / `run_testbench_simulations` switches).
   - Surface `MonitorReport` cleanly in `SimulationResult.monitor_report`, `to_status_dictionary()`, `format_summary()`, `report_simulation_logs`, and failure propagation (`check_testbench_simulations`).

> **Layering Constraint:** `agent_mama/sim/monitors.py` is **Layer 2** (`agent_mama/sim/`): imports only Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `agent_mama.sim` (`event_kernel`). Never import `atpg`, `dft`, `shell`, `agents`, or `ui`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Clock & Parallel Shift Monitors (`agent_mama/sim/monitors.py`)
1. Define monitor data models:
   - `MonitorOptions(clock_monitor=False, parallel_monitor=False, shift_debug=False, clock_tolerance_pct=1.0, clock_monitor_cycles=10, fail_on_clock_violation=True, stop_on_first_shift_bug=False, occ_clock_periods_ps=...)`
   - `ClockViolationRecord(clock_name, kind, cycle_idx, observed_ps, expected_ps, tolerance_ps, time_ps)`
   - `ShiftCellMismatch(pattern_id, phase, chain_name, shift_cycle, cell_idx, hier_instance, expected_bit, actual_bit, time_ps)`
   - `ShiftCycleTrace(pattern_id, phase, chain_name, shift_cycle, expected_vec, actual_vec, time_ps)`
   - `MonitorReport(clock_violations, shift_mismatches, shift_traces, clock_edges_checked, shift_cycles_checked)` with `format_summary()` & `to_dict()`.
2. Implement `ClockPeriodMonitor`:
   - `attach(kernel, clock_periods_ps, *, scan_enable_nets=(), occ_clocks=())`: installs watcher callbacks tracking edge timestamps `prev_edge_ps`, computing interval `dt_ps = now_ps - prev_edge_ps`, validating `abs(dt_ps - expected_ps) <= expected_ps * (tolerance_pct / 100.0)` for `1 <= cycle <= clock_monitor_cycles`, and checking OCC fast-clock transitions vs. active `scan_enable` / expected capture windows.
3. Implement `ParallelShiftMonitor`:
   - `begin_pattern(pattern_id, scan_loads, scan_unloads, kernel, chain_dff_map)` & `record_shift_step(pattern_id, phase, shift_cycle, scan_in_bits, kernel, chain_dff_map, chain_cells)`:
     - Tracks the expected golden pipeline per chain cleanly on each serial clock edge: during `LOAD`, prepends newly shifted-in bit onto the previous state `expected = [shifted_bit] + expected[:-1]`; during `UNLOAD`, reads the pre-unload captured cells on cycle 0 (`expected = current_captured` shifted by `0` each cycle, i.e., `expected = ["0"] + expected[:-1]`), comparing every non-`X` cell index `0..N-1` against `kernel.read_dff(node_id)`!
     - Records the exact `(pattern_id, phase, chain_name, shift_cycle, cell_idx, hier_instance, expected_bit, actual_bit, time_ps)` immediately on divergence!

### Step 2: Integrate Monitors into `TestbenchSimulator` & Shell (`simulator.py`, `__init__.py`, `commands_atpg_sim.py`, `dispatcher.py`)
1. Update `SimulationPlusargs`, `SimulationOptions`, `SimulationResult`, and `TestbenchSimulator.run_bundle`:
   - Support `+SIM_CLOCK_MONITOR`, `+SIM_PARALLEL_MONITOR`, `+SIM_SHIFT_DEBUG` plusargs and `.cfg` keys cleanly.
   - Hook `ClockPeriodMonitor` and `ParallelShiftMonitor` directly into `_execute_serial_pattern` / `_execute_parallel_pattern`.
   - When `clock_violations` or `shift_mismatches` occur, include `[CLK_MON]` / `[PARALLEL_MON]` / `[SHIFT_DEBUG]` lines in `pattern_logs`, attach `monitor_report` to `SimulationResult`, include monitor stats in `to_status_dictionary()`, and mark `passed = False` on monitor violations cleanly!
2. Export `MonitorOptions`, `MonitorReport`, `ClockPeriodMonitor`, `ClockViolationRecord`, `ParallelShiftMonitor`, `ShiftCellMismatch`, `ShiftCycleTrace` in `agent_mama/sim/__init__.py`.
3. Update `set_simulation_options`, `get_simulation_options`, and `run_testbench_simulations` in `commands_atpg_sim.py` & `dispatcher.py` to accept `-clock_monitor`, `-parallel_monitor`, `-shift_debug`, `-clock_tolerance_pct`, `-clock_monitor_cycles`.

### Step 3: Write Phase 67 & M085 Verification Suite (`tests/test_phase67_monitors.py`)
1. **Clock Period Monitor Tests:**
   - Clean clock (`100.000 ns` = `100_000 ps`) across >10 cycles passes with 0 `clock_violations`.
   - Drifted clock (`102_000 ps`, >1% out-of-spec from `100_000 ps`) triggers `ClockViolationRecord(kind="PERIOD")` within 1% tolerance boundary (`<=101_000 ps` passes, `102_000 ps` fails), honoring `TESSENT_CLOCK_MONITOR_CYCLES`.
   - OCC fast-clock transition check flags spurious fast clock pulse while `scan_enable == 1` (`kind="OCC_GLITCH"`).
2. **Milestone M085 Parallel Shift Bug Localization Tests:**
   - Synthesize a 4-flop scan-inserted circuit (`ff0 -> ff1 -> ff2 -> ff3`), write serial Verilog testbench, inject intentional **internal shift bugs** into the simulated netlist (`force` a middle scan cell `u_ff2/Q` stuck at `'0'`, or inject a broken shift link between `u_ff1` and `u_ff2`!).
   - Run `run_testbench_simulations` with `-parallel_monitor -shift_debug`: verify `ParallelShiftMonitor` **immediately pinpoints `chain_name="chain_0"`, `cell_idx=2`, `hier_instance="u_ff2"`, and exact `shift_cycle`** on the cycle the mismatch enters cell 2 (before reaching `ts_so[0]`)!
3. **Architecture & Full Suite Check:**
   - Run `python -m unittest discover -s tests -p "test_phase67*.py" -v`, `python -m unittest discover -s tests -p "test_phase01*.py" -v`, and complete `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/sim/monitors.py` (new — `ClockPeriodMonitor`, `ParallelShiftMonitor`, `MonitorOptions`, `MonitorReport`, `[CLK_MON]`/`[PARALLEL_MON]`/`[SHIFT_DEBUG]` diagnostics)
- `agent_mama/sim/simulator.py` (integrate `MonitorOptions`, monitor attachment during setup/shift/capture, `SimulationResult.monitor_report`)
- `agent_mama/sim/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`set_simulation_options` / `run_testbench_simulations` monitor switches)
- `agent_mama/shell/dispatcher.py` (switch specs for monitor options)
- `tests/test_phase67_monitors.py` (new — M085 clock & shift monitor verification suite)
