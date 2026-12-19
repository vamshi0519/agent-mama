# Phase 69 Implementation Plan: Native VCD Waveform Generator & Streamer

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage J — Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70)
> **Phase:** Phase 69 — Native VCD Waveform Generator & Streamer
> **Milestones Covered:** `M087`
> **Status:** Completed
> **Primary Modules:** `agent_mama/sim/vcd_writer.py`, `agent_mama/sim/simulator.py`, `agent_mama/sim/__init__.py`, `agent_mama/atpg/verilog_tb_writer.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase69_vcd_writer.py`

---

## 1. Goal & Scope

Implement a standards-compliant IEEE 1364 Value Change Dump (`.vcd`) waveform generator, streaming recorder, and indexed window slicer inside `agent_mama/sim/vcd_writer.py`, integrated end-to-end with `TestbenchSimulator`, `+define+VCD` / `-store_simulation_waveforms on`, and Tessent Shell Ch.5/Ch.6 VCD & Wave Generator commands (**Milestone M087**):

1. **IEEE 1364 `.vcd` Emitter & Streaming Recorder (`agent_mama/sim/vcd_writer.py`):**
   - Generate valid IEEE 1364 ASCII `.vcd` files with `$date`, `$version`, `$timescale` (`1ps`, `10ps`, `100ps`, `1ns`), hierarchical `$scope module ...` / `$var` / `$upscope`, `$enddefinitions $end`, `$dumpvars`, and sorted `#<timestamp>` value-change blocks.
   - Generate deterministic, compact IEEE 1364 identifier codes (printable ASCII `!`..`~`, base-94 multi-char extension) cleanly.
   - Attach directly to `EventSimulationKernel` via `add_watcher(...)` as a zero-copy incremental file streamer (`VcdStreamingRecorder`), flushing `#<timestamp>` deltas as simulation time advances so large simulation runs do not buffer every waveform transition in RAM.
   - Capture dedicated hierarchical scopes:
     - Top DUT ports (`dut` scope: primary inputs, primary outputs, clocks, `scan_en`, scan-in/scan-out pins).
     - Scan chains (`dut.scan_chains.<chain_name>` scopes: each scan cell's `Q` state net and resolved `SI`/`SO` signals).
     - Optional internal combinational/sequential nets (`dut.internal` when enabled or matched by signal filter).
     - Testbench compare & phase strobes (`tb_strobes` scope: `tb_pattern_id` 32-bit vector, `tb_phase` 4-bit code for `SETUP`/`LOAD`/`CAPTURE`/`UNLOAD`/`PO_STROBE`, `tb_strobe_active`, `tb_strobe_ok`, `tb_mismatch`).
2. **Sparse Checkpoint Index & Fast UI Window Slicer (`VcdIndex`, `VcdIndexedReader`):**
   - Emit/maintain a lightweight checkpoint index (every `index_stride` timestamps, recording byte offsets + full signal state snapshot at each checkpoint) optionally persisted as a `.vcd.idx` JSON sidecar alongside large `.vcd` files or constructed in a single streaming scan (`build_vcd_index`).
   - Implement `VcdIndexedReader.slice_window(start_time_ps, end_time_ps, *, signals=None, max_points=None) -> VcdWindowSlice` using binary search (`bisect_right`) over indexed checkpoints to jump directly to the nearest prior byte offset, resolve exact initial signal values at `start_time_ps`, and stream only transitions inside `[start_time_ps, end_time_ps]`.
   - Implement VCD diffing (`compare_vcd_files`) to locate the earliest divergence timestamp/signal between two `.vcd` dumps cleanly (`compare_simulation_waveforms`).
3. **Simulator & Testbench Integration (`simulator.py`, `verilog_tb_writer.py`, `sim/__init__.py`):**
   - Support VCD activation via any of:
     - `SimulationOptions(enable_vcd=True, vcd_path=..., vcd_options=...)`
     - `set_simulation_options -store_simulation_waveforms on [-vcd_path <path>]`
     - Plusarg / define token `+define+VCD`, `+define+VCD=1`, `+VCD`, or `+VCD_PATH=<path>` in `parse_plusargs` (and optional `` `ifdef VCD `` guarded `$dumpfile`/`$dumpvars` block in `render_verilog_testbench_source`).
   - Default output path `<tb_stem>.vcd` (next to `.cfg`/`.v`) when VCD is enabled without an explicit `vcd_path`.
   - Record `vcd_path: Path | None` and `vcd_stats: VcdWriteStats | None` on `SimulationResult` (exposed in `format_summary()` and `to_status_dictionary()`).
   - Instrument `TestbenchSimulator._execute_parallel_pattern` and `_execute_serial_pattern` with testbench phase/strobe callbacks so PO compares and serial/parallel scan-unload strobes leave exact cycle-accurate strobe & mismatch pulses in the `.vcd`.
4. **Tessent Shell Waveform & VCD Commands (`commands_atpg_sim.py`, `dispatcher.py`):**
   - Complete the remaining Ch.5/Ch.6 waveform commands from `commands_kb.json`:
     - Ch.5 Simulation/Diagnosis: `set_vcd_options`, `get_vcd_options`, `write_vcd`, `compare_simulation_waveforms`, plus `-vcd` / `-vcd_path` switches on `run_testbench_simulations`.
     - Ch.6 Wave Generator State: `load_waveform_vcd`, `add_waveform_signals`, `remove_waveform_signals`, `set_waveform_radix`, `jump_waveform_time`, `jump_waveform_mismatch`, `add_waveform_cursor`, `clear_waveform_cursors`.

> **Layering Constraint:** `agent_mama/sim/vcd_writer.py` is **Layer 2** (`agent_mama/sim/`): imports only Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `agent_mama.sim` (`event_kernel`). Never import `atpg`, `dft`, `shell`, `agents`, or `ui`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Native IEEE 1364 `.vcd` Emitter, Streamer & Indexed Reader (`agent_mama/sim/vcd_writer.py`)
1. Define immutable/structured data models:
   - `VcdOptions(timescale="1ps", include_ports=True, include_clocks=True, include_scan_chains=True, include_internal_nets=False, include_tb_strobes=True, signal_filters=(), start_time_ps=None, end_time_ps=None, index_stride=64, write_sidecar_index=True)`.
   - `VcdVarSpec(code, vcd_type, width, name, scope_path, signal_key, role)` (`role` in `"port"|"clock"|"scan_en"|"scan_cell"|"internal"|"tb_strobe"`).
   - `VcdCheckpoint(time_ps, byte_offset, state_snapshot)` & `VcdIndex(timescale, timescale_ps, scopes, variables, checkpoints, min_time_ps, max_time_ps, total_transitions, vcd_path)`.
   - `VcdWindowSlice(start_time_ps, end_time_ps, timescale_ps, signals, initial_values, transitions, point_count)` & `VcdCompareDifference(time_ps, signal, left_value, right_value)` / `VcdCompareReport`.
   - `VcdWriteStats(vcd_path, index_path, timescale, variable_count, transition_count, checkpoint_count, final_time_ps, bytes_written)`.
2. Implement low-level IEEE 1364 formatting & identifier allocator:
   - `_encode_vcd_id(idx: int) -> str` using printable ASCII range `!` (33) .. `~` (126), base-94.
   - `_format_scalar_change(code: str, val: Logic4) -> str` (`0`, `1`, `x`, `z` lowercase per IEEE 1364) and `_format_vector_change(code: str, bits: str, width: int) -> str` (`b<bits> <code>`).
   - `_parse_vcd_timescale_ps(token: str) -> int` supporting `1s`, `1ms`, `1us`, `1ns`, `100ps`, `10ps`, `1ps`.
3. Implement `VcdStreamingRecorder`:
   - Accepts `(output_path, top_module, timescale=..., options=..., tb_name="dut_tb")`.
   - Registers signal channels (`register_dut_ports`, `register_scan_chains`, `register_internal_nets`, `register_tb_strobes`), attaches `EventSimulationKernel.add_watcher(...)` for each live circuit net, writes header + `$dumpvars` at `t=0`, batches transitions at the active timestamp cleanly (emitting `#<ts>` only when timestamp advances or changes), honors optional `[start_time_ps, end_time_ps]` windowing, records periodic `VcdCheckpoint` snapshots every `index_stride` timestamps, and provides `record_phase(phase_code, pattern_id, time_ps)` and `record_strobe(active, ok, mismatch, time_ps)`.
   - `close(final_time_ps=...) -> VcdWriteStats`: flushes buffered timestamp changes, writes final timestamp marker if needed, closes stream cleanly, detaches kernel watchers, and optionally persists `.vcd.idx`.
4. Implement `build_vcd_index(vcd_path, *, index_stride=64, use_sidecar=True) -> VcdIndex`, `VcdIndexedReader(vcd_path, index=...)`, `.slice_window(start_ps, end_ps, *, signals=None, max_points=None)`, and `compare_vcd_files(left_vcd, right_vcd, *, signals=None) -> VcdCompareReport`.
   - Raise `SimulationError` (`SIM-030` / `SIM-404`) on missing or syntactically malformed `.vcd` streams.

### Step 2: Integrate VCD Streaming into `TestbenchSimulator`, `verilog_tb_writer.py`, and Exports
1. Extend `agent_mama/sim/simulator.py`:
   - Extend `SimulationPlusargs` & `parse_plusargs` with `enable_vcd: bool | None` (`+define+VCD`, `+define+VCD=1`, `+VCD`, `+VCD=0`) and `vcd_path: Path | None` (`+VCD_PATH=...`), plus `vcd_options: VcdOptions` on `SimulationOptions`.
   - Add `vcd_path: Path | None = None` and `vcd_stats: VcdWriteStats | None = None` to `SimulationResult`, expose them in `to_status_dictionary()` and `format_summary()`.
   - In `TestbenchSimulator.run_bundle`:
     - Determine `eff_vcd_enable` (`pargs.enable_vcd` if set else `opts.enable_vcd`) and `eff_vcd_path` (`pargs.vcd_path or opts.vcd_path or cfg.cfg_path.with_suffix(".vcd")`).
     - Instantiate & attach `VcdStreamingRecorder` after `kernel` creation and setup/SDF configuration; stream setup, load/shift, capture, unload, and PO compare strobes (`record_phase` / `record_strobe`); close recorder cleanly even on `max_mismatches` early abort or `+END_AFTER_SETUP`.
2. Update `agent_mama/atpg/verilog_tb_writer.py`:
   - Guard a fallback `` `ifdef VCD `` `$dumpfile("<dname>.vcd")` / `$dumpvars(0, <dname>_tb)` block when `dump_path` is empty, and propagate `SIM_DUMPFILE_PATH` cleanly when set.
3. Export public Phase 69 VCD symbols in `agent_mama/sim/__init__.py`.

### Step 3: Wire Ch.5/Ch.6 VCD & Wave Generator Commands (`commands_atpg_sim.py`, `dispatcher.py`)
1. Add lightweight waveform viewer state (`WaveformViewerState` / `dispatcher.waveform_state`) and `dispatcher.vcd_options: VcdOptions`.
2. Implement handlers in `agent_mama/shell/commands_atpg_sim.py`:
   - `execute_set_vcd_options`, `execute_get_vcd_options`, `execute_write_vcd`, `execute_compare_simulation_waveforms`
   - `execute_load_waveform_vcd`, `execute_add_waveform_signals`, `execute_remove_waveform_signals`, `execute_set_waveform_radix`, `execute_jump_waveform_time`, `execute_jump_waveform_mismatch`, `execute_add_waveform_cursor`, `execute_clear_waveform_cursors`
   - Update `execute_run_testbench_simulations` to accept `-vcd` / `-vcd_path` overrides cleanly.
3. Register command switch tables & handler bindings in `agent_mama/shell/dispatcher.py` for all commands above (matching `commands_kb.json`).

### Step 4: Write Phase 69 & Milestone M087 Verification Suite (`tests/test_phase69_vcd_writer.py`)
1. **IEEE 1364 VCD Syntax & Scope Verification (`M087-1`):**
   - Verify `$date`, `$version`, `$timescale`, hierarchical `$scope module`, `$var`, `$upscope`, `$enddefinitions $end`, `$dumpvars`, and ascending `#<timestamp>` deltas parse cleanly.
   - Verify DUT ports, clocks, `scan_en`, scan chain cell `Q` nets, and `tb_strobes` (`tb_pattern_id`, `tb_phase`, `tb_strobe_active`, `tb_strobe_ok`, `tb_mismatch`) are all present and accurate.
2. **`+define+VCD` & `-store_simulation_waveforms on` Control (`M087-2`):**
   - Verify VCD is omitted when disabled, and generated automatically via both `plusargs="+define+VCD"` (and `write_patterns -verilog` `` `ifdef VCD `` emission) and `set_simulation_options -store_simulation_waveforms on`.
   - Test both parallel passing simulation (`tb_strobe_ok=1`, `tb_mismatch=0`) and fault/mismatch injection (`tb_mismatch=1` pulsed cleanly at failing strobe cycle & `jump_waveform_mismatch` resolves the exact mismatch timestamp).
3. **Large-Run Streaming & Indexed Window Slicing (`M087-3`):**
   - Generate a multi-thousand-timestamp `.vcd` stream (e.g., >3,000 timestamps), verify `.vcd.idx` checkpoint generation, slice narrow middle/late windows via `VcdIndexedReader.slice_window(start_ps, end_ps, signals=...)`, verify exact initial values at window start (carried from prior transitions) + exact bounded transitions inside the window, and verify fast sub-linear seek/bytes read without loading all transitions.
4. **Shell Waveform & Diff Workflow + Regression Checks (`M087-4`):**
   - Test `set_vcd_options`, `get_vcd_options`, `run_testbench_simulations -vcd`, `write_vcd`, `load_waveform_vcd`, `add_waveform_signals`, `set_waveform_radix`, `jump_waveform_time`, `jump_waveform_mismatch`, `add_waveform_cursor`, `clear_waveform_cursors`, and `compare_simulation_waveforms`.
   - Run `tests/test_phase69_vcd_writer.py`, `tests/test_phase01_architecture.py` (verifying Layer 2 isolation), and the full regression suite `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/sim/vcd_writer.py` (new — IEEE 1364 `.vcd` emitter, streaming kernel recorder, checkpoint indexer, fast window slicer, VCD comparator)
- `agent_mama/sim/simulator.py` (`+define+VCD` / `+VCD_PATH` plusargs, `VcdOptions` integration, `SimulationResult.vcd_path` & `vcd_stats`, strobe/phase VCD hooks)
- `agent_mama/sim/__init__.py` (exports)
- `agent_mama/atpg/verilog_tb_writer.py` (`` `ifdef VCD `` guarded `$dumpfile`/`$dumpvars` emission when `dump_path` unspecified)
- `agent_mama/shell/commands_atpg_sim.py` (`set_vcd_options`, `get_vcd_options`, `write_vcd`, `compare_simulation_waveforms`, `*_waveform_*` commands, `-vcd` on `run_testbench_simulations`)
- `agent_mama/shell/dispatcher.py` (switch specs, `waveform_state`/`vcd_options`, and handler bindings)
- `tests/test_phase69_vcd_writer.py` (new — Phase 69 & Milestone M087 unit + integration verification suite)
