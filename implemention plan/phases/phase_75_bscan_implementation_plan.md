# Phase 75 (Part B) Implementation Plan: `BoundaryScan` (IEEE 1149.1 / 1149.6) Plugin (`dft -boundary_scan` / `patterns -bscan`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 75 (Part B) — `BoundaryScan` IEEE 1149.1 / 1149.6 Plugin *(Part A `IjtagNetwork` / `M095` completed in `phase_75_implementation_plan.md`)*
> **Milestones Covered:** `M096`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/bscan_plugin.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/shell/commands_dft_spec.py`, `tests/test_phase75_bscan_plugin.py`

---

## 1. Goal & Scope

Implement the **IEEE 1149.1 / 1149.6 Boundary Scan (`BoundaryScan`) Plugin (`BscanPlugin`)** inside `agent_mama/dft/plugins/bscan_plugin.py` using the Phase 71 `DftPlugin` SDK so TAP insertion, boundary scan cells, `.tcd_bscan`, compliant `.bsdl` generation/auditing, and EXTEST/INTEST/SAMPLE/BYPASS testbench simulation execute cleanly (**Milestone M096**):

1. **`DftSpecification/BoundaryScan` & Gate-Level IEEE 1149.1 TAP + BSR Synthesis (`insert_boundary_scan`, `set_boundary_scan_options`, `set_boundary_scan_port_options`):**
   - **TAP Controller (`build_bscan_tap_module`):** Synthesize a flattenable 16-state IEEE 1149.1 TAP FSM (`tck`, `tms`, `tdi`, `tdo`, `trst_n`), N-bit Instruction Register (`ir_width >= 4`), multi-instruction opcode decoder (`BYPASS` all-ones, `EXTEST`, `INTEST`, `SAMPLE`/`PRELOAD`, optional `IDCODE`, `HIGHZ`, `CLAMP`, plus custom instructions via `add_tap_instructions`/`delete_tap_instructions`), 32-bit `IDCODE` register (LSB=`1`), 1-bit `BYPASS` register, and `TDO` output muxing (`SHIFT_IR`, `SHIFT_DR`, selectable `BYPASS`/`IDCODE`/`BSR`/custom DR).
   - **Boundary Scan Cells (`build_boundary_cell_module`):** Flattenable gate-level `BC_1` (general input/output with control), `BC_2` (internal observe/control muxing), `BC_4` (observe-only input/clock cell), and `BC_7` (bidirectional control + data boundary cell) constructed from `GEN_DFF`, `GEN_MUX2`, `GEN_AND2`, `GEN_OR2`, `GEN_INV`, `GEN_BUF`.
   - **Port Wiring & Exclusions:** Automatically wrap eligible functional primary IO ports (`input`, `output`, `inout`) while honoring `linkage` exclusions (TAP pins, power/ground, excluded user ports), `compliance_enable` constraints, and safe mission-mode transparency (`EXTEST`/`INTEST` select vs mission mode).
   - **TSDB & `.tcd_bscan` Persistence:** Emit `tsdb_outdir/instruments/<design>_<id>_bscan.instrument/` containing `<design>_bscan.bsdl`, `<design>.tcd_bscan`, `<design>_bscan.v`, and `bscan_config.json` discoverable via `get_tsdb_instrument_info`.
2. **IEEE 1149.1 / 1149.6 BSDL Engine & Compliance Auditor (`write_bsdl`, `read_bsdl`, `check_bsdl`, `report_boundary_scan`):**
   - **`BsdlDocument` AST & Renderer (`render_bsdl_text`):** Emit standard-compliant IEEE 1149.1 BSDL containing `entity`, `generic (PHYSICAL_PIN_MAP)`, `port`, `use STD_1149_1_2001.all;`, `COMPONENT_CONFORMANCE`, `PIN_MAP`, `TAP_SCAN_IN/OUT/MODE/CLOCK/RESET`, optional `COMPLIANCE_PATTERNS`, `INSTRUCTION_LENGTH`, `INSTRUCTION_OPCODE`, `INSTRUCTION_CAPTURE`, `IDCODE_REGISTER`, `BOUNDARY_LENGTH`, and `BOUNDARY_REGISTER` bit cells (`0..N-1`).
   - **`read_bsdl` Parser:** Parse `.bsdl` text back into `BsdlDocument` for inspection and validation.
   - **`check_bsdl` & `"BSCAN"` DRC Family:** Verify contiguous `BOUNDARY_REGISTER` cell indices, valid cell types (`BC_1`/`BC_2`/`BC_4`/`BC_7`), mandatory `BYPASS` (all-1s) & `EXTEST`/`SAMPLE`/`PRELOAD` opcodes, `IDCODE` bit-0 = `1`, non-colliding instruction encodings, TAP linkage pin consistency, and agreement with `DesignIR` top-level ports & inserted hardware.
3. **Boundary-Scan ATPG Pattern & Testbench Generation (`create_boundary_scan_patterns`, `patterns -bscan`, `M096`):**
   - Generate cycle-accurate `PatternSet` + `.svf` (`SIR`/`SDR`) for `BYPASS`, `IDCODE`, `SAMPLE`/`PRELOAD`, `EXTEST` (driving/capturing external pads through output/input BSR cells), and `INTEST` (exercising internal core logic through input/output BSR cells).
   - Provide a Layer-3 bridge emitting self-checking Verilog testbench (`-verilog <file>`) + `test_setup` runnable in `TestbenchSimulator` (`run_testbench_simulations`) with **zero mismatches**.

> **Layering Constraint:** `agent_mama/dft/plugins/bscan_plugin.py` is **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), and sibling `agent_mama.dft`. Never imports `atpg`, `sim`, `shell`, `agents`, or `ui`. Layer-3 `test_setup` (`procfile`), `.tcd_bscan`/Verilog testbench writing, and `CommandDispatcher` integration reside cleanly in `agent_mama/shell/commands_dft_spec.py`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement `BscanPlugin`, TAP/BSR Hardware Synthesis, `.tcd_bscan`/BSDL Engine & Pattern Generator (`agent_mama/dft/plugins/bscan_plugin.py`, `__init__.py`)
1. Define dataclasses & configuration schemas:
   - `BoundaryScanPortSpec`, `TapInstructionSpec`, `BoundaryScanOptions`, `BoundaryCellRecord`, `BsdlDocument`, `BoundaryScanResult`, `BoundaryScanPatternResult`.
   - Schemas (`WrapperSchema` / `PropertySchema`) for `BoundaryScan`, `Tap`, `Instruction`, and `PortOptions` under `ConfigSchemaRegistry` so `create_dft_specification -sections BoundaryScan` and `validate_dft_specification -strict` validate cleanly.
2. Implement gate-level netlist builders:
   - `build_bscan_tap_module`: 16-state TAP FSM, parameterized IR width, opcode comparators for `BYPASS`, `EXTEST`, `INTEST`, `SAMPLE`, `PRELOAD`, `IDCODE`, `HIGHZ`, `CLAMP`, and user instructions, plus 32-bit `IDCODE` & 1-bit `BYPASS` scan registers.
   - `build_boundary_cell_module`: parameterized `BC_1`, `BC_2`, `BC_4`, and `BC_7` modules with mission bypass vs capture/shift/update storage.
   - `insert_boundary_scan_on_design`: stitches TAP + ordered BSR chain (`si -> bsr[N-1] -> ... -> bsr[0] -> so`) onto `DesignIR` top-module ports without breaking non-scan/mission ports or linkage pins, emitting `.tcd_bscan` metadata and TSDB artifacts.
3. Implement BSDL writer/parser/auditor (`render_bsdl_text`, `parse_bsdl_text`, `check_bsdl_compliance`) and `"BSCAN"` DRC evaluator (`evaluate_bscan_rules`).
4. Implement cycle-accurate IEEE 1149.1 vector generator (`generate_boundary_scan_patterns`) covering `BYPASS`, `IDCODE`, `SAMPLE`/`PRELOAD`, `EXTEST`, and `INTEST` with matching expected `TDO` + external capture strobes.
5. Implement `BscanPlugin(DftPlugin)` (`plugin_id="bscan"`, `spec_section="BoundaryScan"`, `instrument_type="bscan"`, `priority=36`), binding all 12 `bscan` KB commands:
   - `set_boundary_scan_options`, `get_boundary_scan_options`
   - `set_boundary_scan_port_options`, `get_boundary_scan_port_options`
   - `add_tap_instructions`, `delete_tap_instructions`
   - `insert_boundary_scan`, `report_boundary_scan`
   - `write_bsdl`, `read_bsdl`, `check_bsdl`
   - `create_boundary_scan_patterns`
   Export all public symbols in `agent_mama/dft/plugins/__init__.py`.

### Step 2: Shell Registration & Verilog Testbench Bridge (`agent_mama/shell/commands_dft_spec.py`)
1. Register `BscanPlugin(bscan_tb_bridge=bscan_pattern_tb_bridge)` inside `register_builtin_dft_plugins(dispatcher)`.
2. Implement Layer-3 `bscan_pattern_tb_bridge` supporting `-verilog <file>`, `-svf <file>`, and `-replace` on `create_boundary_scan_patterns`: updates `dispatcher.session.pattern_set`, configures `tck` clock metadata, populates `ProcFileDocument` `test_setup`, and writes an executable Verilog testbench via `write_verilog_testbench`.

### Step 3: Phase 75 Part B & Milestone M096 Verification Suite (`tests/test_phase75_bscan_plugin.py`)
1. **BoundaryScan Synthesis (`DftSpecification/BoundaryScan` & `insert_boundary_scan`):**
   - Synthesize TAP + ordered `BC_1`/`BC_2`/`BC_4`/`BC_7` boundary scan chain on a design with `input`, `output`, `inout`, `linkage` pins, `compliance_enable`, and custom `add_tap_instructions`.
   - Verify `validate_dft_specification -strict`, `process_dft_specification`, TSDB persistence (`instruments/<design>_<id>_bscan.instrument/`, `.tcd_bscan`), and `report_boundary_scan`.
2. **BSDL Generation, Round-Trip & Compliance Auditing:**
   - Run `write_bsdl`, `read_bsdl`, and `check_bsdl` on valid designs (clean pass) and fault-injected configurations (opcode conflict, missing `BYPASS` all-ones, boundary index mismatch, `BSCAN` DRC rules) confirming clear error reporting.
3. **End-to-End Boundary Scan Simulation (`M096`):**
   - Run `set_context patterns -bscan` -> `create_boundary_scan_patterns -modes all -verilog <tb>.v -svf <out>.svf -replace` -> `run_testbench_simulations <tb>.v`.
   - Verify `BYPASS`, `IDCODE`, `SAMPLE`/`PRELOAD`, `EXTEST`, and `INTEST` vectors all simulate cleanly against the real gate-level TAP + boundary-cell netlist with **zero mismatches**.
4. Verify strict Layer-2 isolation (`test_phase01_architecture.py`), all Phase 75 tests (`test_phase75_ijtag_plugin.py` & `test_phase75_bscan_plugin.py`), and the full test suite (`python -m unittest discover -s tests`).

---

## 3. Target Files
- `agent_mama/dft/plugins/bscan_plugin.py` (new — `BscanPlugin`, TAP + `BC_1`/`BC_2`/`BC_4`/`BC_7` synthesis, `.tcd_bscan`/BSDL generator & parser, `check_bsdl`, `BSCAN` DRCs, `EXTEST`/`INTEST`/`SAMPLE`/`BYPASS`/`IDCODE` pattern generator)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (attach `BscanPlugin` + Layer-3 `bscan_pattern_tb_bridge`)
- `tests/test_phase75_bscan_plugin.py` (new — Phase 75 Part B & Milestone M096 test suite)
