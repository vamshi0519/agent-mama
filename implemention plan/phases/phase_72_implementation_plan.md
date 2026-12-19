# Phase 72 Implementation Plan: Hierarchical Wrapper Cell Plugin (`analyze_wrapper_cells`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 72 — Hierarchical Wrapper Cell Plugin (`analyze_wrapper_cells`)
> **Milestones Covered:** `M092`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/wrapper_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/shell/dispatcher.py`, `agent_mama/shell/commands_dft_spec.py`, `tests/test_phase72_wrapper_plugin.py`

---

## 1. Goal & Scope

Implement the hierarchical Core Wrapper Cell synthesis & Core-to-Top Pattern Retargeting plugin (`WrapperPlugin`) inside `agent_mama/dft/plugins/wrapper_plugin.py` adhering to the Phase 71 `DftPlugin` SDK (**Milestone M092**):

1. **Wrapper Cell Boundary Analysis (`analyze_wrapper_cells` / `set_wrapper_analysis_options`):**
   - Inspect core boundary `input` / `output` / `inout` ports against the elaborated `DesignIR`, optional `FlatModel`, registered clocks, scan I/O pins, and user exclusions (`add_wrapper_exclusions` / `delete_wrapper_exclusions`).
   - Classify each functional boundary port into:
     - **`SHARED`:** Port drives (or is driven directly by) a single-domain scannable `DFF`/`SDFF` within `max_shared_depth` combinational levels and `<= shared_fanout_limit` fanout when `reuse_shared_cells=True`.
     - **`DEDICATED`:** Port misses safe shared-flop criteria (multi-level combinational cone, combinational pass-through, clock/fanout conflict, or `reuse_shared_cells=False`) -> schedules dedicated muxed-D wrapper flip-flops (`WC_D1` / `GEN_SDFF`).
     - **`EXCLUDED`:** Clocks, scan controls (`scan_en`, `scan_in`, `scan_out`, `test_en`), resets, or explicitly excluded pins.
   - Support dedicated cell configuration (`set_dedicated_wrapper_cell_options`, `get_dedicated_wrapper_cell_options`, `set_wrapper_mode`, `get_wrapper_mode`, `report_wrapper_cells`).
2. **Shared & Dedicated Wrapper Synthesis, Dual Scan Modes & TSDB Emission (`insert_wrapper_cells` / `process_dft_spec`):**
   - Materialize dedicated input/output boundary wrapper flops (`u_wrap_in_<port>`, `u_wrap_out_<port>`) with bypass muxing (`GEN_MUX2`) cleanly preserving functional / `internal` mode capture and `external` boundary interconnect shift/test paths.
   - Stitch separate **`internal`** (`is_internal=True`, `ModeEn wrp_int_en`) and **`external`** (`is_internal=False`, `ModeEn wrp_ext_en`, boundary wrapper chain `wsi` -> wrapper flops -> `wso`) scan modes cleanly in `ScanMode` and `TcdCoreDescription`.
   - Persist retargetable `.tcd` (`Core(<design>)/Scan` with both `Mode(internal)` and `Mode(external)` blocks), `wrapper_retarget_map.json`, and TSDB `instruments/<design>_<id>_wrapper.instrument/` container cleanly via `DftPlugin.emit_tsdb_instrument`.
3. **Core-to-Top Pattern Retargeting (`patterns -scan_retargeting`, `retarget_core_patterns`, `report_retargeting_mapping`):**
   - Implement `RetargetMapping` & `retarget_core_pattern_set(...)` operating purely on Layer-1 `PatternSet`, `TcdCoreDescription`, and parent-top `ScanMode` / core instance pin mappings:
     - Embeds core `internal`-mode scan load/unload bit slices into the exact offset range of top-level stitched scan chains,
     - Inserts top-level wrapper `ModeEn` (`wrp_int_en=1, wrp_ext_en=0`) controls,
     - Maps core boundary PI/PO vectors through wrapped boundary cells or direct top-level connections cleanly, generating a valid top-level `PatternSet` ready for `.patdb` / `.v` / `.stil` export (**Milestone M092**).
4. **Structural Wrapper & Retargeting DRC Rules (`R`-Family Evaluator):**
   - Evaluate `R1` (core vs top chain count mismatch), `R2` (wrapper input missing functional path), `R3` (wrapper output missing external shift/bypass), `R4` (`internal`/`external` `ModeEn` co-assertion conflict), and `R5` (unmapped core wrapper instance during retargeting) via `PluginDrcSpec(family="R", ...)`.

> **Layering Constraint:** `agent_mama/dft/plugins/wrapper_plugin.py` is **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core` including `PatternSet`, `TcdManager`, `ConfigNode`), and sibling `agent_mama.dft`. Never import `atpg` or `sim` directly — `.patdb` file reading/writing on `retarget_core_patterns -core_patdb ... -out_patdb ...` is wired cleanly in Layer 3 (`agent_mama/shell/`), which legally imports both `dft` and `atpg.pattern_io`!

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Hierarchical Wrapper Cell & Retargeting Plugin (`agent_mama/dft/plugins/wrapper_plugin.py`, `__init__.py`)
1. Define dataclasses:
   - `WrapperAnalysisOptions`, `DedicatedWrapperOptions`, `WrapperCellPlan`, `WrapperAnalysisReport`.
   - `CoreInstanceMapping`, `RetargetMapping`, `RetargetResult`.
2. Implement `WrapperAnalyzer` & `analyze_wrapper_design(...)`:
   - Traces fanout/fanin cones across `DesignIR` module instances/nets (`ModuleDef` + `CellLibraryRegistry` roles) to distinguish `SHARED` vs `DEDICATED` vs `EXCLUDED` ports deterministically.
3. Implement `WrapperPlugin(DftPlugin)`:
   - `plugin_id = "wrapper"`, `spec_section = "Wrapper"`, `instrument_type = "wrapper"`, `priority = 20`.
   - Registers `Wrapper` `WrapperSchema`, `R`-family `PluginDrcSpec`, and all Phase 72 shell commands (`set_wrapper_analysis_options`, `get_wrapper_analysis_options`, `set_dedicated_wrapper_cell_options`, `get_dedicated_wrapper_cell_options`, `add_wrapper_exclusions`, `delete_wrapper_exclusions`, `set_wrapper_mode`, `get_wrapper_mode`, `analyze_wrapper_cells`, `report_wrapper_cells`, `insert_wrapper_cells`, `report_retargeting_mapping`, `retarget_core_patterns`).
   - `insert_wrapper_cells` / `process_dft_spec`: edits `DesignIR`, builds dual `internal` & `external` `ScanMode` + `TcdCoreDescription` structures, generates boundary wrapper mapping metadata, and emits `tsdb_outdir/instruments/<design>_<id>_wrapper.instrument/`.
4. Implement `retarget_core_pattern_set(...)` & `build_retargeting_mapping(...)`:
   - Translates core `PatternSet` + `.tcd` core scan definition -> top-level retargeted `PatternSet`.
5. Export Phase 72 symbols in `agent_mama/dft/plugins/__init__.py`.

### Step 2: Register `WrapperPlugin` & Wire Layer-3 `.patdb` File Retargeting Bridge (`agent_mama/shell/`)
1. Add Layer-3 `execute_retarget_core_patterns` `.patdb` file bridge helper (either in `commands_dft_spec.py` or callback passed/bound when registering `WrapperPlugin` on `CommandDispatcher`) supporting `-core_patdb <path>`, `-out_patdb <path>`, `-core_tcd <path>`, `-core_instance <inst>`, `-top_chain <cname>`, `-offset <int>`, using `read_patdb_patterns` & `write_patdb_patterns` cleanly inside Layer 3.
2. Auto-register `WrapperPlugin()` inside `CommandDispatcher.__init__` via `self.register_plugin(WrapperPlugin())` so all Phase 72 commands, `R`-family DRCs, `Wrapper` schema, and `DftSpecification/Wrapper` dispatch work immediately on startup with clean modular separation.

### Step 3: Write Phase 72 & Milestone M092 Verification Suite (`tests/test_phase72_wrapper_plugin.py`)
1. **Shared vs. Dedicated Wrapper Cell Analysis & Exclusions:**
   - Test a mixed core with: registered input (`a_reg` -> DFF -> shares scan flop = `SHARED`), combinational pass-through input/output (`comb_in` -> AND2 -> `comb_out` = `DEDICATED`), and excluded clock/reset/scan pins (`clk`, `rst_n` excluded via `add_wrapper_exclusions`).
   - Verify `set_wrapper_analysis_options`, `set_dedicated_wrapper_cell_options`, `analyze_wrapper_cells`, and `report_wrapper_cells` counts match exact expectations.
2. **Dual `internal` / `external` Modes & Retargetable `.tcd` Generation (`M092-1`):**
   - Run `create_dft_specification -sections Wrapper` -> `process_dft_specification` (and standalone `insert_wrapper_cells`).
   - Verify core `.vg` has wrapped boundary cells + bypass muxes, BOTH `"internal"` (`ModeEn wrp_int_en`) and `"external"` (`ModeEn wrp_ext_en`) scan modes exist, `.tcd` parses cleanly with dual `Mode` blocks, TSDB `instruments/<core>_<id>_wrapper.instrument/` exists in `get_tsdb_instrument_info`, and `R`-rules catch intentional conflicts (`R1`–`R5`).
3. **Core-to-Top `patterns -scan_retargeting` & `.patdb` Round-Trip (`M092-2`):**
   - Generate core `internal` patterns (`create_patterns -auto`) and save core `.patdb` + core `.tcd`.
   - Load top SoC wrapper context (`set_context patterns -scan_retargeting`), load `.tcd`, execute `retarget_core_patterns -core_patdb ... -out_patdb ...`, verify top `.patdb` round-trips cleanly via `read_patterns` with embedded core scan bits shifted to exact top chain offset + top `ModeEn` assertions + `report_retargeting_mapping`.
4. **Architecture & Full Suite:**
   - Run `test_phase72*.py`, `test_phase01*.py` (strict Layer 2 check!), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/plugins/wrapper_plugin.py` (new — `WrapperPlugin`, `WrapperAnalyzer`, shared/dedicated insertion, dual mode `.tcd`, core-to-top retargeting, `R`-family DRC rules)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (Layer-3 `.patdb` retargeting bridge helper + optional wrapper attachment helper)
- `agent_mama/shell/dispatcher.py` (auto-attach `WrapperPlugin()` in `CommandDispatcher.__init__`)
- `tests/test_phase72_wrapper_plugin.py` (new — Phase 72 & Milestone M092 test suite)
