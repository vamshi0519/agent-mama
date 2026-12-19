# Phase 80 Implementation Plan: Interactive Waveform Viewer (`wave_generator`) & Pattern Loader UI

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 80 — Interactive Waveform Viewer (`wave_generator`) & Pattern Loader UI
> **Milestones Covered:** `M102`
> **Status:** Completed (Verified against Phase 80 & M102 test suite)
> **Primary Modules:** `agent_mama/ui/static/waveform.js`, `agent_mama/ui/static/app.js`, `agent_mama/ui/static/index.html`, `agent_mama/ui/static/styles.css`, `agent_mama/shell/commands_visualizer.py`, `agent_mama/ui/server.py`, `tests/test_phase80_waveform_viewer.py`

---

## 1. Goal & Scope

Build the **high-speed Canvas VCD Waveform Viewer (`wave_generator`) & Pattern Loader UI** (`agent_mama/ui/static/waveform.js`) wired cleanly into Tessent Visualizer's existing VCD indexing, simulation, timeplate, Clock Monitor, and `read_patterns` engines (**Milestone M102**):

1. **High-Speed HTML5 `<canvas>` VCD Renderer (`agent_mama/ui/static/waveform.js`):**
   - Pure vanilla ES module rendering digital 1-bit (`0`/`1`/`X`/`Z`) transitions and multi-bit bus values cleanly on HTML5 `<canvas>` across `dark`, `light`, and `high-contrast` themes:
     - **Signal Tree Sidebar:** Hierarchical scope tree built from loaded VCD variables (`VcdIndex.variables`), toggling signal visibility (`add_waveform_signals` / `remove_waveform_signals`), signal selection, and global or per-signal **Bus Radix Formatting** (`hex`, `bin`, `dec`, `signed` via `set_waveform_radix`).
     - **Timeplate Cycle Grid:** Reads `.testproc` timeplates (`period_ps`, `force_pi_ps`, `measure_po_ps`, clock pulses) and renders vertical cycle boundary lines + cycle index ruler (`Cycle 0, Cycle 1, ...`) synchronized to canvas horizontal zoom/pan.
     - **Time Cursors & Δt Readout:** Click or enter timestamp to drop named cursors (`add_waveform_cursor` / `clear_waveform_cursors`) with live `C1`, `C2`, and `Δt (ps)` readout in the toolbar.
     - **Clock Monitor & SDF Pass/Fail Badges:** Displays `MonitorReport` (`clock_edges_checked`, `shift_cycles_checked`, `clock_violations`, `shift_mismatches`) and `sdf_report` / `timing_violations` pass/fail badges directly in `wave_generator`, plus a button to run `report_clock_monitors`.
     - **Clickable Mismatch Markers -> Schematic Sync:** Plots `SimulationResult.mismatches` and `tb_strobes.tb_mismatch` events as interactive red strobe markers on the Canvas and in a Mismatches list; clicking any mismatch runs `jump_waveform_mismatch`, zooms the waveform window to that event, highlights the failing signal/pin on `flat_schematic` (`select_objects` + `highlight_schematic`), and updates `pin_data`.
     - **`read_patterns` Pattern Loader & Vector Table Inspector:** Integrated sub-tab inside `wave_generator` allowing users to load pattern files (`.stil` / `.wgl` / `.pat` via `read_patterns`), view pattern metadata (`name`, `fault_type`, `mode_name`, `pi_order`, `po_order`, `chain_order`), browse stimulus/expect/scan vectors in a paginated vector table, and click any pattern row to jump the Canvas viewport directly to that pattern's simulation cycle.

2. **Layer-3 Waveform & Pattern Snapshot Enrichment (`agent_mama/shell/commands_visualizer.py`):**
   - Add `_build_waveform_snapshot(dispatcher)` inside `build_visualizer_snapshot["waveform"]` reusing existing Layer-1/2/3 engines (`dispatcher.waveform_state`, `VcdReader`, `dispatcher.procfile.timeplates`, `dispatcher.last_simulation_result`, `dispatcher.session.pattern_set`):
     - Active VCD metadata (`loaded`, `vcd_path`, `min_time_ps`, `max_time_ps`, `viewport_start_ps`, `viewport_end_ps`, `default_radix`, `radix_map`, `cursors`),
     - Signal catalog & windowed transition slice (`displayed_signals`, `signals`, `window_slice`),
     - Timeplate cycle grid (`timeplates`),
     - Simulation summary & monitors (`sim_mode` — `parallel` / `serial` / `sdf`, `passed`, `mismatches`, `clock_monitor`, `timing_violation_count`),
     - Pattern set table preview (`pattern_set`: metadata + initial paginated vectors).
   - Register KB command `report_clock_monitors` cleanly in `register_visualizer_commands(dispatcher)` so GUI and CLI both report Clock Monitor status uniformly.

3. **Layer-5 Fast VCD Window Streaming & RPC Routes (`agent_mama/ui/server.py`):**
   - Extend `VisualizerServer._gui_to_tessent_command` with translations for:
     - `load_vcd` (`load_waveform_vcd`)
     - `add_waveform_signals`, `remove_waveform_signals`
     - `set_waveform_radix`
     - `add_waveform_cursor`, `clear_waveform_cursors`
     - `jump_waveform_time`, `jump_waveform_mismatch`
     - `compare_waveforms` (`compare_simulation_waveforms`)
     - `read_patterns`
     - `report_clock_monitors`
   - Add high-speed read RPC methods `get_waveform_slice` (`start_ps`, `end_ps`, `signals`) and `get_pattern_vectors` (`offset`, `limit`) in `_dispatch_rpc_payload` so panning/zooming Canvas frames and paging large PatternSets stay ultra-fast without polluting the Tessent transcript.

> **Layering Constraint:** Backend VCD indexing, slicing, Clock Monitor reports, and PatternSet extraction remain cleanly in **Layer 2 / Layer 3** (`vcd_reader.py`, `commands_atpg_sim.py`, `commands_visualizer.py`, zero `ui` imports), while `<canvas>` rendering, Signal Tree UI, Vector Table UI, and RPC interactions stay in **Layer 5** (`agent_mama/ui/`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Enrich Layer-3 Snapshot & Clock Monitor Handler (`agent_mama/shell/commands_visualizer.py`)
1. Implement `_build_waveform_snapshot(dispatcher)` extracting:
   - Live `dispatcher.waveform_state` (`VcdReader.slice_window` over `[viewport_start_ps, viewport_end_ps]`),
   - `.testproc` timeplates from `dispatcher.procfile.timeplates`,
   - `SimulationResult` (`mode`, `mismatches`, `monitor_report` Clock Monitor counts, `timing_violations`, `sdf_report`),
   - `PatternSet` header + bounded pattern vectors (`offset=0, limit=50`).
2. Add `_h_report_clock_monitors` handler & register `report_clock_monitors` in `register_visualizer_commands(dispatcher)`.
3. Ensure `notify_command_executed` emits `"waveform.updated"` alongside `"state.updated"` when VCD/cursor/radix/pattern commands execute.

### Step 2: Add Waveform & Pattern RPC Routes (`agent_mama/ui/server.py`)
1. Extend `_gui_to_tessent_command` with `load_vcd`, `add_waveform_signals`, `remove_waveform_signals`, `set_waveform_radix`, `add_waveform_cursor`, `clear_waveform_cursors`, `jump_waveform_time`, `jump_waveform_mismatch`, `compare_waveforms`, `read_patterns`, and `report_clock_monitors`.
2. Add fast read RPC endpoints `get_waveform_slice` and `get_pattern_vectors` in `_dispatch_rpc_payload`.

### Step 3: Build Canvas Waveform Renderer & UI Integration (`agent_mama/ui/static/waveform.js`, `app.js`, `index.html`, `styles.css`)
1. Create `agent_mama/ui/static/waveform.js` implementing `WaveformController`:
   - Signal Tree scope browser + radix controls (`hex`, `bin`, `dec`, `signed`),
   - High-speed HTML5 `<canvas>` waveform renderer with cycle grid (`.testproc` timeplates), multi-bit bus trapezoids, 4-state colors (`0`, `1`, `X`, `Z`), cursors + Δt readout, zoom/pan controls, and red mismatch strobe markers,
   - Clock Monitor & SDF pass/fail badges,
   - `read_patterns` Loader bar + paginated Pattern Vector Table sub-view,
   - Clickable mismatch / cycle cross-probing synchronizing with `flat_schematic` & `pin_data`.
2. Update `index.html` (`wave_generator` pane toolbar with VCD path load, Radix select, Add Cursor, Clear Cursors, Jump Mismatch, Clock Monitor badge, Wave / Pattern Table view tabs), `styles.css` (canvas container, signal tree, vector table, mismatch list, pass/fail badges across all 3 themes), and `app.js` (wire `WaveformController` into `renderWaveHost()` and handle `"waveform.updated"` WS events).

### Step 4: Phase 80 & Milestone M102 Verification (`tests/test_phase80_waveform_viewer.py`)
1. Verify HTTP static delivery of `/waveform.js` (`200 OK`, `application/javascript`), markup controls in `/`, and styling rules in `/styles.css`.
2. Verify **Milestone M102** across all 3 simulation modes (**Parallel**, **Serial**, and **SDF** VCD traces):
   - Load Parallel, Serial, and SDF VCD traces (`load_vcd` RPC / `load_waveform_vcd`),
   - Verify `/api/state` `waveform` snapshot and `get_waveform_slice` RPC return signal tree, multi-bit bus values formatted cleanly (`hex`/`bin`/`dec`/`signed`), `.testproc` timeplate cycle grid, cursors + `Δt`, and Clock Monitor pass/fail status (`report_clock_monitors`),
   - Verify `read_patterns` + `get_pattern_vectors` inspect PI/PO/scan vectors cleanly,
   - Click/invoke `jump_waveform_mismatch` and verify cross-probing (`select_objects` + `highlight_schematic`) highlights the failing signal cleanly in `flat_schematic`.
3. Run `test_phase80_waveform_viewer.py`, regression UI/architecture suites (`test_phase79*`, `test_phase78*`, `test_phase77*`, `test_phase01*`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/ui/static/waveform.js` (new — HTML5 Canvas VCD waveform renderer, Signal Tree, Radix formatting, Cycle Grid, Cursors, Clock Monitor badges, `read_patterns` Vector Table, Mismatch -> Schematic sync)
- `agent_mama/ui/static/app.js` (update — bind `WaveformController` into `wave_generator` & cross-probing)
- `agent_mama/ui/static/index.html` (update — `wave_generator` toolbar, Clock Monitor badges, Canvas host, Pattern Vector Table tab)
- `agent_mama/ui/static/styles.css` (update — waveform canvas, signal tree, mismatch badges, vector table styling across 3 themes)
- `agent_mama/shell/commands_visualizer.py` (update — `build_visualizer_snapshot["waveform"]` builder & `report_clock_monitors` KB command registration)
- `agent_mama/ui/server.py` (update — waveform/pattern RPC routes + `get_waveform_slice` & `get_pattern_vectors`)
- `tests/test_phase80_waveform_viewer.py` (new — Phase 80 & Milestone M102 verification suite)
