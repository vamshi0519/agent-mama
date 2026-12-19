# Phase 73 Implementation Plan: On-Chip Clock Controller (OCC) Plugin

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 73 — On-Chip Clock Controller (OCC) Plugin
> **Milestones Covered:** `M093`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/occ_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/core/config_engine.py`, `agent_mama/core/tcd_engine.py`, `agent_mama/shell/commands_dft_spec.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase73_occ_plugin.py`

---

## 1. Goal & Scope

Implement the modular **On-Chip Clock Controller (`OccPlugin`)** in `agent_mama/dft/plugins/occ_plugin.py` on top of the Phase 71 `DftPlugin` SDK to deliver full Tessent-compatible at-speed clock control, TCD modeling, shell configuration, structural DRC verification, and transition ATPG/simulation closure (**Milestone M093**):

1. **`DftSpecification/OCC` Synthesis (`standard`, `synchronous`, `mini`):**
   - Support three selectable OCC controller architectures:
     - **`standard`:** Shift-enabled clock gate + multi-bit capture pulse counter/shift-register + synchronized scan-enable bypass (`scan_en` -> `shift_clk`, capture `pll_cycles` pulses of `fast_clk` via `GEN_DFF`/`GEN_SDFF`/`GEN_MUX2`/`GEN_ICG`/`GEN_AND2`/`GEN_OR2`/`GEN_INV`).
     - **`synchronous`:** Glitch-free two-stage synchronizer between `shift_clk`/`scan_en` and the fast `pll_clk` domain before gating `clk_out`.
     - **`mini`:** Compact single-flop capture-gating Mini-OCC (`GEN_DFF` pulse enable + `GEN_ICG` + `GEN_MUX2`) for area-constrained cores.
   - Generate BOTH structural gate-level sub-modules inside `DesignIR` (preserving strict flattener & ATPG compatibility) and companion clean Verilog/SV RTL text (`<design>_occ.v`) inside the TSDB instrument container.
   - Intercept target clock domain nets on the core/chip top module (`clk_out` drives downstream sequential clock pins) while routing `shift_clk` during scan shift (`scan_en=1`) and pulsing `fast_clk` for `pll_cycles` during at-speed capture (`scan_en=0`, `fast_capture_mode=1`), with test bypass (`occ_bypass`/`test_mode`) support.
2. **Core/Scan `.tcd` (`module_type: occ`) & TSDB Persistence:**
   - Extend `Scan` `WrapperSchema` in `agent_mama/core/config_engine.py` (`module_type` enum includes `"occ"`) and `agent_mama/core/tcd_engine.py` so `Core(<design>)/Scan` cleanly accepts and serializes `module_type occ` along with fast/slow `Clock`, `ScanEn`, `Mode(internal)` / `Mode(external)` blocks.
   - Persist `tsdb_outdir/instruments/<design>_<design_id>_occ.instrument/` (`<design>_occ.tcd`, `<design>_occ.v`, `occ_metadata.json`) discoverable via `get_tsdb_instrument_info`.
3. **Shell Commands & Options Integration:**
   - Register OCC plugin commands via `OccPlugin.register_commands()`:
     - `add_clock_controller`, `delete_clock_controller`, `report_clock_controllers`
     - `set_clock_controller_pins` (mapping `-fast_clock`, `-slow_clock`/`-shift_clock`, `-scan_enable`, `-test_mode`, `-clock_out`, `-fast_capture_enable`, `-capture_trigger`)
     - `set_occ_options` / `get_occ_options` (type `standard`/`synchronous`/`mini`, default `pll_cycles`, fast/slow periods)
     - `insert_occ`, `report_occ_tcd`, `verify_occ_connections`
   - Enhance `import_scan_mode` with `-fast_capture_mode on|off` (and fast OCC period registration into `session.clocks` and `SimulationOptions.monitors.occ_clock_periods_ps`).
   - Enhance `set_external_capture_options` with `-pll_cycles <int>` and `-fast_capture_mode on|off` so at-speed transition ATPG (`create_patterns` LOC) and `simulate_patterns` coordinate cleanly with OCC capture cycles and `ClockPeriodMonitor`.
4. **OCC Structural & Timing Connectivity DRC Checks (`R18`, `R19`, `R27`, `R28`):**
   - Implement exact evaluators matching `drc_kb.json` rules:
     - **`R18`:** OCC fast clock input unconnected or tied constant (`0`/`1`).
     - **`R19`:** OCC slow shift clock missing `add_clocks` definition.
     - **`R27`:** OCC clock chopper output (`clk_out`) fails to reach any sequential clock pins.
     - **`R28`:** OCC `scan_en` / `test_mode` control polarities conflict.
   - Coordinate `"R"`-family DRC registration cleanly with `WrapperPlugin` (`R1`–`R5` + `R18`, `R19`, `R27`, `R28`) without one plugin clobbering the other's `"R"` rules!

> **Layering Constraint:** `agent_mama/dft/plugins/occ_plugin.py` is **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), and sibling `agent_mama.dft`. Never imports `atpg`, `sim`, `shell`, `agents`, or `ui`. Layer-3 ATPG/simulation/option wiring stays in `agent_mama/shell/`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Schema & TCD Support for `module_type: occ` (`agent_mama/core/config_engine.py`, `agent_mama/core/tcd_engine.py`)
1. Add `"occ"` to `WrapperSchema("Scan").properties` `module_type` allowed enum values in `agent_mama/core/config_engine.py`.
2. Ensure `tcd_engine.py` preserves `module_type="occ"` cleanly during `tcd_from_config_nodes`, `tcd_to_config_node`, and `import_scan_mode_from_tcd` (including propagating fast capture clock periods and mode metadata into `ImportedScanModeBundle`).

### Step 2: Implement `OccPlugin` & Gate/RTL OCC Synthesis (`agent_mama/dft/plugins/occ_plugin.py`, `__init__.py`)
1. Define configuration & report dataclasses:
   - `OccControllerSpec` (id, style `standard`|`synchronous`|`mini`, `fast_clock`, `slow_clock`, `target_clock`, `clock_out`, `scan_enable`, `test_mode`, `fast_capture_enable`, `pll_cycles`, `fast_period_ps`, `slow_period_ps`)
   - `OccOptions`, `OccInsertionResult`.
2. Implement gate-level OCC module synthesis (`build_occ_module_netlist`) using flattenable standard primitives (`GEN_DFF`, `GEN_SDFF`, `GEN_MUX2`, `GEN_ICG`, `GEN_AND2`, `GEN_OR2`, `GEN_INV`) for `standard`, `synchronous`, and `mini` styles, plus Verilog RTL generator (`render_occ_rtl`).
3. Implement `insert_occ_on_design` to instantiate the OCC module in the top module, intercept sequential `CK` fanout nets onto `clk_out` (leaving shift/functional muxing glitch-free during scan shift vs. fast capture), build `Core/Scan` (`module_type="occ"`) `TcdCoreDescription`, and record `occ_metadata` on `DesignIR`.
4. Implement `evaluate_occ_r_rules(ctx)` checking `R18`, `R19`, `R27`, `R28` and expose `verify_occ_connections`.
5. Implement `OccPlugin(DftPlugin)` (`plugin_id="occ"`, `spec_section="OCC"`, `instrument_type="occ"`, `priority=30`), scoped in `create_dft_spec` so `OCC` is included when configured via `add_clock_controller`/`set_occ_options` or requested via `-sections OCC`.

### Step 3: Dispatcher, Combined `"R"` DRC Hookup, & Capture Option Wiring (`agent_mama/shell/`)
1. Update `dispatcher.py` switch declarations & handlers for:
   - `import_scan_mode`: add `-fast_capture_mode` switch (`on`/`off`), wiring fast OCC clock periods into `session.clocks` & `simulation_options.monitors.occ_clock_periods_ps`.
   - `set_external_capture_options`: support `-pll_cycles <int>` and `-fast_capture_mode <on|off>` (updating `procfile.document.options["pll_cycles"]` and `occ_capture_cycles`) plus `get_external_capture_options` reporting.
2. In `commands_dft_spec.py`, register `OccPlugin()` in `register_builtin_dft_plugins(dispatcher)` alongside `WrapperPlugin()`, and compose the `"R"`-family DRC evaluator cleanly so both Wrapper rules (`R1`–`R5`) and OCC rules (`R18`, `R19`, `R27`, `R28`) plus baseline `R` rules execute together.

### Step 4: Phase 73 & Milestone M093 Verification (`tests/test_phase73_occ_plugin.py`)
1. Test all three OCC topologies (`standard`, `synchronous`, `mini`): verify gate-level instantiation, clock net interception, RTL generation, `Core/Scan` (`module_type occ`) `.tcd` round-trip, and TSDB container persistence via `get_tsdb_instrument_info`.
2. Test shell workflow: `set_occ_options`, `add_clock_controller`, `set_clock_controller_pins`, `create_dft_specification -sections OCC`, `process_dft_specification`, `import_scan_mode -fast_capture_mode on`, and `set_external_capture_options -pll_cycles 2`.
3. Test `R`-family DRCs (`R18`, `R19`, `R27`, `R28`) via `verify_occ_connections` and `check_design_rules` on both clean and faulted OCC netlists.
4. **Milestone M093 end-to-end flow:** Insert scan + `OCC` on an at-speed core, flatten (`create_flat_model`), generate at-speed transition (`LOC` / `set_fault_type transition`) ATPG patterns (`create_patterns -auto`), and run `simulate_patterns` (parallel + serial + `-clock_monitor`), verifying zero mismatches and passing OCC clock pulses.
5. Verify strict Layer 2 isolation (`test_phase01_architecture.py`), `test_phase42_stage_f_finale.py`, `test_phase72_wrapper_plugin.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/plugins/occ_plugin.py` (new — `OccPlugin`, `Standard`/`Synchronous`/`Mini-OCC` gate & RTL synthesis, `.tcd` emitter, `R18`/`R19`/`R27`/`R28` checks)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/core/config_engine.py` (`Scan.module_type` enum extended with `"occ"`)
- `agent_mama/core/tcd_engine.py` (`module_type: occ` handling & `fast_capture_mode` propagation)
- `agent_mama/shell/commands_dft_spec.py` (attach `OccPlugin` & combined `"R"` evaluator)
- `agent_mama/shell/dispatcher.py` (`import_scan_mode -fast_capture_mode`, `set_external_capture_options -pll_cycles`)
- `tests/test_phase73_occ_plugin.py` (new — Phase 73 & Milestone M093 test suite)
