# Phase 74 Implementation Plan: EDT Scan Compression Plugin (`dft -edt`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 74 — EDT Scan Compression Plugin (`dft -edt`)
> **Milestones Covered:** `M094`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/edt_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/atpg/edt_solver.py` (or helper in `agent_mama/atpg/`), `agent_mama/shell/commands_dft_spec.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase74_edt_plugin.py`

---

## 1. Goal & Scope

Implement the **Embedded Deterministic Test (EDT) Scan Compression Plugin (`EdtPlugin`)** inside `agent_mama/dft/plugins/edt_plugin.py` using the Phase 71 `DftPlugin` SDK (**Milestone M094**):

1. **EDT Configuration, Pin Mapping, Block Planning & Compression Analysis:**
   - Support full command suite in `dft -edt`, `dft -scan`, and `patterns -scan` contexts:
     - `set_edt_options` / `get_edt_options`: `-channels_in <int>`, `-channels_out <int>`, `-chains <int>`, `-target_compression <float>`, `-ring_stages <int>`, `-mask_bits <int>`, `-bypass_logic <on|off>`.
     - `set_edt_pins` / `get_edt_pins`: maps `edt_clock`, `edt_update`, `edt_bypass`, `edt_configuration`, `channels_in` ports, and `channels_out` ports.
     - `add_edt_blocks` / `delete_edt_blocks` / `report_edt_configuration` / `set_edt_bypass_mode` / `get_edt_bypass_mode`.
     - `analyze_compression` / `report_edt_compression`: analyzes total scannable flops, internal chain partition count & max depth vs. external EDT channel count, shift-cycle reduction, and achievable compression ratio (`internal_chains / channels_in` adjusted for seed/mask overhead).
2. **`DftSpecification/EDT` Decompressor, XOR Compactor & Bypass Hardware Synthesis:**
   - **`insert_edt` / `DftSpecification/EDT`:**
     - **Decompressor (`<top>_edt_decomp_<id>`):** Synthesizes a real flattenable gate-level **Ring Generator + Phase Shifter** (`GEN_SDFF` / `GEN_DFF` ring stages clocked on `edt_clock`/`clk` with XOR feedback taps fed by `edt_channels_in[0..M_in-1]`, plus `GEN_XOR2` phase-shifter network driving `N` internal scan-in lines `edt_si_0..N-1`).
     - **Compactor (`<top>_edt_compactor_<id>`):** Synthesizes a real flattenable gate-level **XOR Spatial & Masking Compactor** (`GEN_XOR2`, `GEN_AND2` masking gates, `GEN_MUX2`) compacting `N` internal `edt_so_0..N-1` chains down to `M_out` external `edt_channels_out[0..M_out-1]`.
     - **Bypass Mux (`edt_bypass`):** Inserts `GEN_MUX2` bypass routing so setting `edt_bypass=1` cleanly stitches an uncompressed scan bypass path directly between `edt_channels_in` -> internal chains -> `edt_channels_out`.
   - **TSDB & Files (`write_edt_files -tsdb`):** Emits `tsdb_outdir/instruments/<design>_<design_id>_edt.instrument/` (`<design>_edt.tcd` with `Mode(edt)` and `Mode(edt_bypass)` + `Core/Scan` blocks, `<design>_edt.v` RTL netlist, `edt_compression_map.json`), and supports standalone `write_edt_files [-tsdb] [-output_dir <dir>] [-replace]`.
3. **Internal Compressed Mode, Bypass Mode & ATPG / Simulation Integration (`M094`):**
   - Integrate `add_scan_mode -edt_instance <inst>` cleanly with both compressed **`edt`** mode (`edt_bypass=0`) and uncompressed **`edt_bypass`** (`edt_bypass=1`) mode.
   - Implement GF(2) linear ring-generator + phase-shifter decompressor encoder & XOR compactor predictor (`compress_edt_pattern_set` / Layer-3 bridge in ATPG/shell flow) so internal scan ATPG cubes compress into valid external channel bitstreams (`edt_channels_in` loads and compacted `edt_channels_out` unloads).
   - Both **high-compression EDT mode** and **bypass mode** run ATPG (`create_patterns -auto`) and pass both **parallel** and **serial** simulation (`run_testbench_simulations`) cleanly through the real gate-level decompressor + core + XOR compactor with zero mismatches.
4. **Structural & Masking DRC Checks (`F` & `K` Families, `verify_edt_logic`):**
   - Register `PluginDrcSpec` for `"F"` (`F1`–`F5`: disconnected decompressor/compactor channels, `edt_clock` missing/constant, internal chain count mismatch, missing bypass mux) and `"K"` (`K1`–`K3`: mask register locked/`edt_update` conflict, all-zero compactor masking, `ScanMode.edt_instance` mismatch) cleanly via `register_plugin_evaluator`, plus `verify_edt_logic`.

> **Layering Constraint:** `agent_mama/dft/plugins/edt_plugin.py` is **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core` including `PatternSet`, `TcdManager`, `ConfigNode`), and sibling `agent_mama.dft`. Never imports `atpg`, `sim`, `shell`, `agents`, or `ui`. Any Layer-3 ATPG/pattern compaction or `.patdb` file hookup lives in `agent_mama/shell/`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement `EdtPlugin`, Decompressor/Compactor Synthesis, & DRCs (`agent_mama/dft/plugins/edt_plugin.py`, `__init__.py`)
1. Define dataclasses:
   - `EdtOptions` (`channels_in`, `channels_out`, `internal_chains`, `ring_stages`, `mask_bits`, `target_compression`, `bypass_logic`, `edt_instance_name`)
   - `EdtPinsSpec` (`edt_clock`, `edt_update`, `edt_bypass`, `edt_configuration`, `channels_in`, `channels_out`)
   - `EdtBlockSpec`, `CompressionAnalysisReport`, `EdtInsertionResult`, `EdtLinearCodec` (GF(2) ring generator transition + phase-shifter matrix + XOR compactor matrix for deterministic seed encoding & compaction verification).
2. Implement gate-level netlist builders:
   - `build_edt_decompressor_module(...)`: real `GEN_SDFF` ring stages + `GEN_XOR2` feedback & phase-shifter taps + `GEN_MUX2` bypass routing.
   - `build_edt_compactor_module(...)`: real `GEN_XOR2` spatial compactor tree + `GEN_AND2` mask gates + `GEN_MUX2` bypass selector.
   - `insert_edt_on_design(...)`: stitches `N` internal scan chains across core flops, wires decompressor outputs -> internal scan inputs and internal scan outputs -> compactor inputs, emits dual `edt` (compressed) and `edt_bypass` (uncompressed) `ScanMode` & `TcdCoreDescription` objects, and emits companion Verilog RTL (`render_edt_rtl`).
3. Implement `evaluate_edt_f_rules` (`F1`–`F5`) and `evaluate_edt_k_rules` (`K1`–`K3`) preserving backward compatibility with `drc_visualizer_bridge` baseline `edt_config` attributes (`disconnected_compactor`, `mask_conflict`).
4. Implement `EdtPlugin(DftPlugin)` (`plugin_id="edt"`, `spec_section="EDT"`, `instrument_type="edt"`, `priority=25`), scoped in `create_dft_spec` so `EDT` is added when EDT blocks/options were configured or `-sections EDT` is passed. Export symbols in `agent_mama/dft/plugins/__init__.py`.

### Step 2: GF(2) Linear Codec & Compressed-to-External Pattern Translation (`edt_plugin.py` / `commands_dft_spec.py` / `dispatcher.py`)
1. Implement deterministic GF(2) Gaussian-elimination decompressor encoder & XOR compactor predictor cleanly in `edt_plugin.py` (`EdtLinearCodec.encode_scan_loads` / `predict_compacted_unloads`) operating strictly on Layer-1 `PatternSet` + EDT topology metadata (keeping Layer 2 strictness!).
2. Register `EdtPlugin()` in `register_builtin_dft_plugins(dispatcher)` in `agent_mama/shell/commands_dft_spec.py`, plus bind `write_edt_files` TSDB/dir output bridge cleanly and attach `compress_patterns -edt` / ATPG compressed-channel projection hook on `create_patterns` when active `ScanMode.edt_instance` points to a compressed `edt` mode!
3. Verify `add_scan_mode -edt_instance` and `set_edt_bypass_mode` seamlessly toggle between compressed `edt` mode and uncompressed `edt_bypass` mode.

### Step 3: Write Phase 74 & Milestone M094 Verification Suite (`tests/test_phase74_edt_plugin.py`)
1. **Compression Analysis & Configuration:**
   - Test `set_edt_options`, `set_edt_pins`, `add_edt_blocks`, `delete_edt_blocks`, `analyze_compression`, and `report_edt_compression` on a multi-flop design (e.g., 16+ flops partitioned into 4–8 internal chains compressed onto 1–2 external channels, verifying compression ratio > 2x).
2. **`DftSpecification/EDT`, Gate Netlist, `.tcd`, & `write_edt_files -tsdb`:**
   - Test `create_dft_specification -sections EDT` -> `validate_dft_specification -strict` -> `process_dft_specification` and `write_edt_files -tsdb`, verifying ring generator + phase shifter + XOR compactor modules in `DesignIR`, TSDB `instruments/<design>_<id>_edt.instrument/`, `.tcd` dual modes (`edt` & `edt_bypass`), and `get_tsdb_instrument_info`.
3. **`F` & `K` DRC Checks (`verify_edt_logic`, `check_design_rules`):**
   - Test clean pass and intentional `F` / `K` fault injection (disconnected channels, missing `edt_clock`, mask lock / `edt_update` conflict).
4. **Milestone M094 End-to-End Flow:**
   - Run full ATPG (`create_patterns -auto`) + `write_patterns -verilog` (parallel & serial) + `run_testbench_simulations` in **BOTH**:
     - **High-compression EDT mode** (`edt_bypass=0`): compressed channel testbench loads through real gate-level ring generator + core chains + XOR compactor, achieving zero mismatches in BOTH parallel and serial simulation!
     - **Bypass mode** (`edt_bypass=1`): uncompressed channel testbench achieves full stuck-at detection and zero mismatches in parallel and serial simulation!
5. Verify strict Layer-2 isolation (`test_phase01_architecture.py`), prior plugin suites (`test_phase71`–`73`), Stage F (`test_phase42`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/plugins/edt_plugin.py` (new — `EdtPlugin`, `EdtLinearCodec`, Ring Generator + Phase Shifter + XOR Compactor gate & RTL synthesis, `analyze_compression`, `write_edt_files`, `F`/`K` DRCs)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (attach `EdtPlugin` in `register_builtin_dft_plugins` + Layer-3 TSDB/pattern compression integration)
- `agent_mama/shell/dispatcher.py` / `agent_mama/shell/commands_atpg_sim.py` (wire compressed `ScanMode.edt_instance` channel mapping during `create_patterns` when active mode is compressed EDT)
- `tests/test_phase74_edt_plugin.py` (new — Phase 74 & Milestone M094 test suite)
