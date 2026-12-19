# Phase 75 Implementation Plan: `IjtagNetwork` (IEEE 1687) Plugin (`dft -ijtag` / `patterns -ijtag`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 75 (Part A) — `IjtagNetwork` IEEE 1687 Plugin *(companion `BoundaryScan` / `M096` follows in Phase 75 Part B)*
> **Milestones Covered:** `M095`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/ijtag_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/shell/commands_dft_spec.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase75_ijtag_plugin.py`

---

## 1. Goal & Scope

Implement the **IEEE 1687 (`IjtagNetwork`) Plugin (`IjtagPlugin`)** inside `agent_mama/dft/plugins/ijtag_plugin.py` using the Phase 71 `DftPlugin` SDK so hierarchical SIBs, TAP interfaces, ICL models, PDL procedures, and `I`/`ICL` DRCs synthesize, verify, and retarget into executable `test_setup`, SVF, and Verilog testbenches (**Milestone M095**):

1. **`DftSpecification/IjtagNetwork` Synthesis (`Sib(sti)`, `Sib(sri)`, `Tap`, `HostScanInterface`, `ScanRegister`):**
   - Support structured `DftSpecification/IjtagNetwork` configuration blocks cleanly:
     - **`Tap(main)`:** Top-level IEEE 1149.1/1687 TAP port controller (`tck`, `tms`, `tdi`, `tdo`, `trst_n`) with instruction opcode decoding & `ijtag_en` host-scan activation.
     - **`HostScanInterface`:** Direct WSP (`wsi`, `wso`, `se`, `ce`, `ue`, `sel`, `tck`) or TAP-driven host scan interface feeding nested Segment Insertion Bits.
     - **`Sib(sti)` (Shift-Then-Update) & `Sib(sri)` (Scan-Register-In / Post-SIB Muxing):** Synthesizes flattenable gate-level 1-bit SIB control flip-flops (`GEN_DFF`), update latches (`GEN_DLAT`/`GEN_DFF`), bypass/select muxes (`GEN_MUX2`), and downstream `ScanRegister` instrument TDR chains (`GEN_SDFF` / `GEN_DFF`) inside `DesignIR` + companion RTL (`<design>_ijtag.v`).
   - Persist TSDB container `tsdb_outdir/instruments/<design>_<id>_ijtag.instrument/` (`<design>_ijtag.icl`, `<design>_ijtag.v`, `<design>_ijtag.pdl`, `ijtag_network.json`) discoverable via `get_tsdb_instrument_info`.
2. **IEEE 1687 Instrument Connectivity Language (ICL) Engine (`extract_icl`, `read_icl`, `write_icl`, `check_icl`, `report_icl_network`):**
   - Data model (`IclModule`, `IclScanRegister`, `IclScanInterface`, `IclInstance`, `IclNetworkModel`) + parser/serializer (`parse_icl_text`, `render_icl_text`) supporting `Module`, `ScanInPort`, `ScanOutPort`, `ShiftEnPort`, `CaptureEnPort`, `UpdateEnPort`, `SelectPort`, `ResetPort`, `TCKPort`, `ScanRegister`, `ScanMux`, and nested `Instance ... of ...`.
   - `extract_icl`: traverses synthesized/loaded `DesignIR` SIB/TDR/TAP/instrument instances (and sibling TSDB instrument plugins like Wrapper/OCC/EDT) to extract a complete top-level hierarchical ICL AST cleanly.
   - `read_icl`, `write_icl`, `report_icl_network`, `check_icl` (verifying port/clock/reset completeness and hierarchical scan-path reachability).
3. **IEEE 1687 Procedural Description Language (PDL) Engine & Retargeting (`M095`):**
   - Implement PDL level-0/level-1 execution and retargeting across active ICL hierarchy:
     - `iProc <name> {args} {body}` (defines reusable PDL procedure templates)
     - `iCall <proc> [args]` (instantiates/evaluates an `iProc` in hierarchical instance scope)
     - `iWrite <reg_or_field> <val>` / `iRead <reg_or_field> [<expected>]` (queues shift-in write & strobe-out compare bits)
     - `iReset [-sync]` (generates TLR / reset pulse sequence)
     - `iNote "<msg>"` (annotates SVF/testbench/PDL output comments)
     - `iApply` (computes minimum SIB open/close path schedule along the ICL tree from root `Tap`/`HostScanInterface` down to target `ScanRegister` leaves, shifting SIB open bits, instrument payloads, and update/capture frames).
   - **`retarget_pdl` / `write_pdl` (`M095`):** Retargets queued/stored PDL operations (`read_pdl`, `iProc`/`iCall`/`iWrite`/`iRead`/`iApply`) into three executable top-level artifacts:
     1. **`.testproc` / `test_setup` vector sequences** (`ProcFileDocument.test_setup_sequences` & formatted `Procedure test_setup` vectors for `patterns -scan`/`patterns -ijtag`),
     2. **IEEE 1149.1/1687 Serial Vector Format (`.svf`)** (`TRST`, `STATE RESET/IDLE`, `SIR`, `SDR ... TDI (...) TDO (...) MASK (...)`, `RUNTEST`) ready for ATE / JTAG execution,
     3. **Self-checking Verilog JTAG/IJTAG testbench + `PatternSet`** (`<out>.v` + vector bundle) executable directly in Agent MAMA's native `TestbenchSimulator` (`run_testbench_simulations`) with zero mismatches through the real gate-level TAP/SIB/TDR hardware!
4. **Structural `I` & Semantic `ICL` DRC Evaluators (`check_icl`, `check_design_rules`):**
   - Register `PluginDrcSpec` for `"I"` (`I1`–`I4`: broken SIB shift continuity, missing `UpdateEn`/`CaptureEn`/`ShiftEn` gating, conflicting SIB select/enable constraints, unreachable leaf TDR) and `"ICL"` (`ICL1`–`ICL4`: undefined `ScanMux` select signal, mismatched scan-register bit-width vs. literal, missing `TCK`/`ResetPort`, dangling hierarchical `ScanInterface` port) cleanly alongside `drc_visualizer_bridge` (`evaluate_i_rules` / `evaluate_icl_rules`).

> **Layering Constraint:** `agent_mama/dft/plugins/ijtag_plugin.py` is **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), and sibling `agent_mama.dft`. Never imports `atpg`, `sim`, `shell`, `agents`, or `ui`. Layer-3 `test_setup` (`procfile`), `.patdb`/Verilog testbench writing, and `CommandDispatcher` integration reside cleanly in `agent_mama/shell/commands_dft_spec.py` / `agent_mama/shell/dispatcher.py`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement `IjtagPlugin`, Gate-Level SIB/TAP/TDR Hardware, ICL Engine, & PDL Solver (`agent_mama/dft/plugins/ijtag_plugin.py`, `__init__.py`)
1. Define dataclasses & schema:
   - `IjtagOptions`, `SibNodeSpec` (`kind="sti"|"sri"`), `TapSpec`, `ScanRegSpec`
   - `IclModule`, `IclScanRegister`, `IclScanInterface`, `IclInstance`, `IclNetworkModel` + `parse_icl_text` / `render_icl_text` / `extract_icl_from_design`
   - `PdlOperation`, `PdlFrame` (shift vector + expected TDO + mask + SIB state), `RetargetedPdlResult` (`svf_text`, `test_setup_text`, `pdl_text`, `pattern_set`, `tck_cycles`).
   - Config schemas for `IjtagNetwork`, `HostScanInterface`, `Tap`, `Sib`, `ScanInterface`, ensuring `DftSpecification/IjtagNetwork/Tap(main)/Sib(sti)/...` nested blocks validate strictly under `ConfigSchemaRegistry`.
2. Implement flattenable gate-level `build_sib_module` (`sti` & `sri` variants using `GEN_DFF` + `GEN_MUX2` + `GEN_AND2`), `build_tdr_module` (`GEN_SDFF` + shadow `GEN_DFF` update), `build_tap_module` (JTAG 5-bit IR/DR + `TCK`/`TMS`/`TDI`/`TDO`/`TRST` controller logic driving `ijtag_en` & chain shift/capture/update enables), and `insert_ijtag_network_on_design`.
3. Implement topological SIB-path PDL retargeter (`retarget_pdl_to_vectors`): traverses active `IclNetworkModel` hierarchy, tracks currently open vs. closed SIBs (`sti` vs `sri` bit positions), synthesizes exact multi-cycle `SHIFT`/`UPDATE`/`CAPTURE` SVF (`SIR`/`SDR`), `test_setup` cycles, and `PatternSet` (`tck`, `tms`, `tdi`, `tdo`) runnable against the inserted gate-level TAP/SIB/TDR circuit.
4. Implement `evaluate_ijtag_i_rules` (`I1`–`I4`) and `evaluate_ijtag_icl_rules` (`ICL1`–`ICL4`).
5. Implement `IjtagPlugin(DftPlugin)` (`plugin_id="ijtag"`, `spec_section="IjtagNetwork"`, `instrument_type="ijtag"`, `priority=35`), binding all 17 `ijtag` KB commands (`insert_ijtag_network`, `extract_icl`, `read_icl`, `write_icl`, `check_icl`, `report_icl_network`, `report_ijtag_instruments`, `iProc`, `iCall`, `iWrite`, `iRead`, `iApply`, `iReset`, `iNote`, `read_pdl`, `write_pdl`, `retarget_pdl`). Export all symbols in `agent_mama/dft/plugins/__init__.py`.

### Step 2: Shell Registration, `test_setup` Injection, & Verilog Testbench Bridge (`agent_mama/shell/`)
1. Attach `IjtagPlugin(retarget_tb_bridge=...)` in `register_builtin_dft_plugins(dispatcher)` inside `commands_dft_spec.py`.
2. Wire Layer-3 bridge for `retarget_pdl` (`-svf <file>`, `-test_setup <file>`, `-verilog <file>`, `-mode <name>`):
   - Populates `dispatcher.session.pattern_set` & `dispatcher.procfile.document.test_setup_sequences` (plus updates `test_setup` procedure in `ProcFileDocument`),
   - Writes `.svf`, `.testproc`/setup, and optionally runnable Verilog testbench (`write_verilog_testbench`) cleanly so `run_testbench_simulations` can simulate the retargeted IEEE 1687 vector stream directly against the netlist!

### Step 3: Write Phase 75 & Milestone M095 Verification Suite (`tests/test_phase75_ijtag_plugin.py`)
1. **IJTAG Network Synthesis (`Sib(sti)`, `Sib(sri)`, `Tap`) & TSDB Emission:**
   - Construct hierarchical `DftSpecification/IjtagNetwork` with `Tap(main)`, `Sib(sti)` (`sib_wrap`), `Sib(sri)` (`sib_mbist`), and instrument TDR registers (`reg_ctrl`, `reg_stat`).
   - Run `validate_dft_specification -strict` and `process_dft_specification` (and standalone `insert_ijtag_network`), verifying TSDB container `instruments/<design>_<id>_ijtag.instrument/` in `get_tsdb_instrument_info` and flattenable gate-level hardware in `DesignIR`.
2. **ICL Extraction, Round-Trip & `I`/`ICL` DRCs:**
   - Execute `extract_icl`, `write_icl`, `read_icl`, `report_icl_network`, `check_icl`; test clean pass and intentional `I` / `ICL` DRC fault injection (`I1`, `I2`, `ICL1`, `ICL2`).
3. **PDL Engine & End-to-End Retargeting (`M095`):**
   - Author an `iProc` calling `iWrite` + `iRead` + `iApply`, run `iReset` and `iCall` through nested `Sib(sti)`/`Sib(sri)` nodes, and execute `retarget_pdl -svf ... -test_setup ... -verilog ...` + `write_pdl`:
     - Verify generated `.svf` contains valid `TRST`, `SIR`, `SDR ... TDI (...) TDO (...) MASK (...)` opening the target SIB path cleanly,
     - Verify `procfile.document.procedures["test_setup"]` / `.testproc` snippet contains retargeted IJTAG vectors,
     - Verify generated Verilog testbench executes in `run_testbench_simulations` against the inserted IJTAG hardware with **zero mismatches**!
4. Verify strict Layer-2 isolation (`test_phase01_architecture.py`), all prior plugin tests (`test_phase71`–`74`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/plugins/ijtag_plugin.py` (new — `IjtagPlugin`, `Sib(sti)`/`Sib(sri)`/`Tap`/TDR synthesis, ICL parser/extractor, PDL interpreter + SIB-path SVF/`test_setup`/Verilog retargeter, `I`/`ICL` DRCs)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (attach `IjtagPlugin` + Layer-3 `test_setup`/SVF/Verilog retargeting bridge)
- `tests/test_phase75_ijtag_plugin.py` (new — Phase 75 & Milestone M095 test suite)
