# Phase 76 Implementation Plan: LogicBist (+ Test Points / X-Bounding), MemoryBist (+ BISR) & SSN Plugins

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76 Finale)
> **Phase:** Phase 76 — `LogicBist` (`dft -test_points` / `-logic_bist`), `MemoryBist`/`MemoryBisr` (`dft -memory_bist`), & `SSN` Plugins
> **Milestones Covered:** `M097`, `M098`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/bist_plugin.py`, `agent_mama/dft/plugins/ssn_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/shell/commands_dft_spec.py`, `tests/test_phase76_bist_ssn_plugins.py`

---

## 1. Goal & Scope

Complete Stage K by implementing the final three **Layer-2** DFT IP plugins (`lbist`, `mbist`, `ssn`) in `agent_mama/dft/plugins/` so that all 8 built-in DFT IP plugins (`wrapper`, `occ`, `edt`, `ijtag`, `bscan`, `lbist`, `mbist`, `ssn`) register, validate under `DftSpecification`, persist in `tsdb_outdir/instruments/`, and enforce every plugin DRC family cleanly (**Milestones M097 & M098**):

1. **`LogicBistPlugin` (`plugin_id="lbist"`, `spec_section="LogicBist"`, `bist_plugin.py`) — Test Points, X-Bounding & Hybrid TK/LBIST (`M097`):**
   - **Test Point Analysis & Insertion (`analyze_test_points`, `insert_test_points`, `set_test_point_options`, `get_test_point_options`, `report_test_points`):**
     - Structural controllability/observability (`CC0`/`CC1`/cone-depth/fanout) scoring over `FlatModel` to locate low-observability and low-controllability internal nodes.
     - **Observe Test Points:** Add scannable `GEN_DFF_R` / `GEN_SDFF` observation points (and scan/PO observation taps) on low-observability internal nets without altering functional behavior.
     - **Control Test Points:** Insert `GEN_MUX2` functional-bypass muxes + scannable control `GEN_DFF_R` flip-flops selected by `tp_test_mode` so random/LFSR scan patterns directly control deep cones (`simulate_patterns -source bist` coverage improves measurably — **Milestone M097**).
   - **X-Bounding (`set_x_bounding_options`, `get_x_bounding_options`, `insert_x_bounding`, `report_x_bounding`):**
     - Identify blackbox, memory-read, or non-scan X-source nets and insert `GEN_AND2`/`GEN_MUX2` X-bounding clamp gates controlled by `!xb_hold_en` preventing X-propagation into MISRs/compactors.
   - **Hybrid TK/LBIST Hardware (`DftSpecification/LogicBist`, `set_lbist_options`, `get_lbist_options`, `add_lfsrs`, `add_misrs`, `insert_lbist`, `report_lbist`, `compute_misr_signature`):**
     - Gate-level PRPG LFSR (`GEN_DFF_R` + `GEN_XOR2` primitive polynomial), phase shifter (`GEN_XOR2`), MISR signature analyzer (`GEN_DFF_R` + `GEN_XOR2`), Hybrid TK/LBIST scan-in muxing, golden MISR signature computation across N cycles, and TSDB container `instruments/<design>_<id>_lbist.instrument/`.
   - **DRCs:** Register `"B"` (`B1`–`B22`, preserving Phase-42 `B1`/`B10`/`B11` hooks + PRPG/MISR/phase-shifter/shift-counter checks) and `"XB"` (`XB1`–`XB4`: unbounded X-source, tied bounding control, blackbox/RAM X leakage).

2. **`MemoryBistPlugin` (`plugin_id="mbist"`, `spec_section="MemoryBist"`, `bist_plugin.py`) — MemoryBIST & BISR:**
   - **`.memlib` & Discovery (`read_memlib`, `check_memlib`, `get_memory_instances`, `report_memory_instances`):** Parse memory definitions (ports, address/data widths, algorithms `MarchC-`, `MarchY`, `Checkerboard`) and discover RAM/ROM instances in `DesignIR`.
   - **MBIST Controller & BISR Chains (`DftSpecification/MemoryBist`, `DftSpecification/MemoryBisr`, `set_mbist_options`, `get_mbist_options`, `insert_memory_bist`, `report_memory_bist`, `set_bisr_options`, `get_bisr_options`, `insert_bisr`, `create_mbist_patterns`, `verify_memory_bist`):**
     - Synthesize flattenable MBIST controller/comparator (`mbist_go`, `mbist_done`, `mbist_fail`) + memory collar logic + BISR fuse-box repair register chain + IJTAG interface + TSDB container `instruments/<design>_<id>_mbist.instrument/` + `PatternSet` + simulation verification (`verify_memory_bist`).
   - **DRCs:** Register `"DFT_C"` evaluator (`DFT_C1`–`DFT_C5`: missing `.memlib`, controller clock mismatch, BISR fuse chain break, unconnected GO/DONE).

3. **`SsnPlugin` (`plugin_id="ssn"`, `spec_section="SSN"`, `ssn_plugin.py`) — Streaming Scan Network (`SSN`):**
   - **Options, Datapath & Retargeting (`DftSpecification/SSN`, `set_ssn_options`, `get_ssn_options`, `add_ssn_datapath`, `delete_ssn_datapath`, `insert_ssn`, `report_ssn`, `verify_ssn`, `retarget_ssn_patterns`):**
     - Synthesize flattenable N-bit SSN streaming bus pipeline (`bus_data_in -> GEN_DFF_R -> bus_data_out`), ScanHost/mux control registers feeding core chains, `<design>_ssn.icl` / `<design>_ssn.pdl`, TSDB container `instruments/<design>_<id>_ssn.instrument/`, and core-to-SSN packetized pattern retargeting.
   - **DRCs:** Register `"SSN_ICL"` (preserving `SSN_ICL1` + datapath width/clock checks) and `"SSN_R"` (preserving `SSN_R1` + packet continuity/schedule checks).

4. **Full 8-Plugin Integration (`commands_dft_spec.py`, `M098`):**
   - Register `LogicBistPlugin`, `MemoryBistPlugin`, and `SsnPlugin` inside `register_builtin_dft_plugins(dispatcher)` alongside `WrapperPlugin`, `OccPlugin`, `EdtPlugin`, `IjtagPlugin`, and `BscanPlugin` so all 8 Stage K plugins load, validate against `DftSpecification`, and persist in `tsdb_outdir/instruments/`.

> **Layering Constraint:** Both `agent_mama/dft/plugins/bist_plugin.py` and `agent_mama/dft/plugins/ssn_plugin.py` are **Layer 2**: import only stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), and sibling `agent_mama.dft` (`drc_engine`, `plugins.base`). Never import `atpg`, `sim`, `shell`, `agents`, or `ui`. Note: existing `grade_patterns` / `simulate_patterns -source bist` in Layer 2 `atpg`/Layer 3 `commands_atpg_sim.py` natively fault-simulates LFSR/PRPG patterns against the modified `FlatModel` after test-point + X-bounding insertion!

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement `LogicBistPlugin` & `MemoryBistPlugin` (`agent_mama/dft/plugins/bist_plugin.py`)
1. Define dataclasses, state models, and `ConfigNode` schemas:
   - `TestPointCandidate`, `TestPointOptions`, `XBoundingOptions`, `LbistOptions`, `LfsrSpec`, `MisrSpec`, `LbistInsertionResult`, `MisrSignatureResult`.
   - `MemlibEntry`, `MemoryInstanceInfo`, `MbistOptions`, `BisrOptions`, `MbistInsertionResult`.
   - Config schemas (`LogicBist`, `TestPoints`, `XBounding`, `MemoryBist`, `MemoryBisr`) gated cleanly by `_configured` / explicit `-sections` in `create_dft_spec` so existing Phase 71 tests remain unaffected.
2. Implement SCOAP-style `analyze_test_point_candidates(flat_model)` + `insert_test_points_on_design(design, candidates, ...)` adding observation DFFs and muxed control DFFs + `insert_x_bounding_on_design(...)` + `build_prpg_lfsr_module` / `build_misr_module` / `insert_lbist_on_design(...)` + `compute_golden_misr_signature(...)`.
3. Implement `.memlib` parser (`parse_memlib_text`), memory instance discovery (`discover_memory_instances`), `insert_memory_bist_on_design`, `insert_bisr_on_design`, `generate_mbist_patterns`, and `verify_memory_bist_simulation`.
4. Implement `evaluate_lbist_b_rules`, `evaluate_xb_rules`, and `evaluate_dft_c_rules` (preserving all existing Phase-42 checks in `"B"`).
5. Implement `LogicBistPlugin` (all `lbist` KB commands) and `MemoryBistPlugin` (all `mbist` KB commands).

### Step 2: Implement `SsnPlugin` (`agent_mama/dft/plugins/ssn_plugin.py`)
1. Define `SsnOptions`, `SsnDatapathNode`, `SsnInsertionResult`, `SsnPacketSchedule` + `SSN` / `ScanHost` schemas (context/section gated in `create_dft_spec`).
2. Implement `build_ssn_bus_module` (N-bit streaming bus stages + ScanHost control), `insert_ssn_on_design`, `retarget_patterns_to_ssn`, and `verify_ssn_network`.
3. Implement `evaluate_ssn_icl_rules` and `evaluate_ssn_r_rules` (preserving all existing Phase-42 checks).
4. Implement `SsnPlugin` binding all 7 `ssn` KB commands (`set_ssn_options`, `get_ssn_options`, `add_ssn_datapath`, `delete_ssn_datapath`, `insert_ssn`, `report_ssn`, `retarget_ssn_patterns`, `verify_ssn`).

### Step 3: Exports & Shell Registration (`agent_mama/dft/plugins/__init__.py`, `agent_mama/shell/commands_dft_spec.py`)
1. Export all public Phase 76 classes and functions from `agent_mama/dft/plugins/__init__.py`.
2. Instantiate and register `LogicBistPlugin()`, `MemoryBistPlugin()`, and `SsnPlugin()` in `register_builtin_dft_plugins(dispatcher)` (total 8 built-in plugins: `wrapper`, `occ`, `edt`, `ijtag`, `bscan`, `lbist`, `mbist`, `ssn`).
3. Ensure `drc_kb` 23-family invariant (`test_phase42_stage_f_finale.py`) holds identically since `"B"`, `"XB"`, `"DFT_C"`, `"SSN_ICL"`, `"SSN_R"` are all members of the 23 KB families!

### Step 4: Verification Suite (`tests/test_phase76_bist_ssn_plugins.py`)
1. **M097 Verification:** Measure baseline random/LBIST fault coverage (`simulate_patterns -source bist`) on a low-observability/controllability circuit + X-source node, insert test points + X-bounding (`analyze_test_points`, `insert_test_points`, `insert_x_bounding`), re-flatten + re-simulate `-source bist`, and verify **measurable fault coverage improvement** alongside `add_lfsrs`, `add_misrs`, `insert_lbist`, `compute_misr_signature`, and `"B"`/`"XB"` DRCs.
2. **MemoryBist + BISR Verification:** Test `.memlib` parsing (`read_memlib`, `check_memlib`), `get_memory_instances`, `insert_memory_bist`, `insert_bisr`, `create_mbist_patterns`, `verify_memory_bist`, and `DFT_C` DRCs.
3. **SSN Verification:** Test `set_ssn_options`, `add_ssn_datapath`, `insert_ssn`, `retarget_ssn_patterns`, `verify_ssn`, and `SSN_ICL`/`SSN_R` DRCs.
4. **M098 Verification:** Verify all 8 DFT IP plugins (`wrapper`, `occ`, `edt`, `ijtag`, `bscan`, `lbist`, `mbist`, `ssn`) load on `CommandDispatcher`, validate strictly via `create_dft_specification -sections ...` + `validate_dft_specification -strict`, execute in `process_dft_specification`, and persist distinct `*_*.instrument/` containers in `tsdb_outdir/` (`get_tsdb_instrument_info`).
5. Re-run `test_phase01_architecture.py`, `test_phase42_stage_f_finale.py`, `test_phase71_plugin_sdk.py`, `test_phase76_bist_ssn_plugins.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/plugins/bist_plugin.py` (new — `LogicBistPlugin`, `MemoryBistPlugin`, Test Points, X-Bounding, PRPG/MISR, `.memlib`, MBIST/BISR, `"B"`/`"XB"`/`"DFT_C"` DRCs)
- `agent_mama/dft/plugins/ssn_plugin.py` (new — `SsnPlugin`, SSN bus/ScanHost synthesis, packet retargeting, `"SSN_ICL"`/`"SSN_R"` DRCs)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (register `LogicBistPlugin`, `MemoryBistPlugin`, `SsnPlugin` for all 8 built-in plugins)
- `tests/test_phase76_bist_ssn_plugins.py` (new — Phase 76 & Milestones M097, M098 test suite)
