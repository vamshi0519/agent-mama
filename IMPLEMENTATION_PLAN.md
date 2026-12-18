# Agent MAMA — Master Long-Run Implementation Plan

**Project Name:** Agent MAMA (**M**ulti-**A**gent **M**odel for **A**utomated DFT)  
**Target Directory:** `c:\Users\NEELI\Desktop\agent mama`  
**Reference Specifications:**
- Siemens EDA *Tessent™ Scan and ATPG User’s Manual* (`v2022.4`)
- Siemens EDA *Tessent™ Shell Reference Manual* (`v2021.3`)

---

## 0. Non-Negotiable Architectural Principles

1. **100% Project-Agnostic (Zero Hardcoded Examples):** Every parser, elaborator, synthesizer, DRC checker, scan stitcher, ATPG engine, simulator, and agent must operate purely on arbitrary user-provided RTL/gate-level Verilog (`.v`/`.sv`), standard-cell libraries (`.tcelllib`/`.lib`/`.v`), `.sdc`, `.upf`/`.cpf`, `.testproc`, and `.do` files.
2. **100% Standalone (Zero External Open-Source EDA Tools):** No Yosys, no Icarus Verilog (`iverilog`/`vvp`), no GTKWave, no Verilator, and no external commercial/open-source binary installs required. All compilation, synthesis, simulation, VCD generation, and visualization run natively inside Agent MAMA.
3. **Exact Tessent Shell Parity:**
   - **3 Phases:** `SETUP>` → `ANALYSIS>` → `INSERTION>` with strict context/mode gating.
   - **903-Command Grammar:** Full command/switch/abbreviation/collection/comment (`#` and `//`) support and `// command:` transcript logging.
   - **23 DRC Rule Families (556+ Rules):** Full severity/handling control (`Error`/`Warning`/`Note`/`Ignore`), reporting, and Visualizer callouts.
   - **Complete Tessent File Ecosystem:** `tsdb_outdir/`, `.tcd` / `.tcd_scan`, `.testproc`, `.dofile`, `.scandef`, `.sdc`, `.param`, `DftSpecification`, `PatternsSpecification`, `.patdb`, `.stil`, `.wgl`, `.pat`, `_tb.v` + `.vec` + `.cfg` + `.name`, `.flat.gz`, `.faults.gz`, `.vcd`.
4. **Extensibility by Design:** Core Scan Insertion, ATPG, and Simulation form the Milestone-1 runtime, built on Tessent’s Context + `DftSpecification` + TSDB + Plugin architecture so **Wrapper Cells, OCC, EDT, IjtagNetwork, BoundaryScan, LogicBist, MemoryBist, and SSN** plug in cleanly without rewriting the core.
5. **Dual Execution Modes:** Full interactive **Tessent Visualizer Desktop App (`AgentMAMA.exe`)** AND **Headless Batch CLI (`tessent.exe -shell -dofile ... -logfile ...`)**.

---

## Program Scale Overview

- **12 Major Program Stages (Stages A–L)**
- **84 Engineering Phases (Phase 01–Phase 84)**
- **108 Verifiable Milestones (M001–M108)**

| Stage | Scope | Phases | Milestones |
|---|---|---|---|
| **A** | Foundation, Offline Knowledge Base (903 Cmds / 556+ DRCs) & Core IR | 01 – 06 | M001 – M008 |
| **B** | Generic Cell Library Subsystem (`.tcelllib`, `.lib`, Verilog Models) | 07 – 13 | M009 – M017 |
| **C** | Native Verilog/SV Compiler, 2-Pass Elaborator & RTL-to-Gate Synthesizer | 14 – 21 | M018 – M027 |
| **D** | Tessent Shell, Tcl Runtime, Collections, Logfiles & TSDB Database | 22 – 28 | M028 – M036 |
| **E** | Constraints (`.sdc`, `.upf`/`.cpf`), `.testproc` & Config Specification Engine | 29 – 34 | M037 – M044 |
| **F** | Model Flattener, Learning Engine & Full 23-Family DRC Engine | 35 – 42 | M045 – M054 |
| **G** | Testability Fixes & Multi-Mode Scan Insertion Engine (`dft -scan`) | 43 – 50 | M055 – M064 |
| **H** | 64-Bit Fault Sim & Stuck-At / Transition (LOC & LOS) ATPG (`patterns -scan`) | 51 – 58 | M065 – M074 |
| **I** | Pattern Format Writers & Round-Trip Parsers (Verilog/STIL/WGL/ASCII/PatDB) | 59 – 64 | M075 – M082 |
| **J** | Native Event-Driven Simulator (Parallel/Serial/SDF), VCD & Mismatch Debug | 65 – 70 | M083 – M090 |
| **K** | Modular DFT IP Plugins (Wrapper, OCC, EDT, IJTAG, BSCAN, LBIST, MBIST, SSN) | 71 – 76 | M091 – M098 |
| **L** | Tessent Visualizer (13 Panes), Multi-Agent System, Golden QA & Release Build | 77 – 84 | M099 – M108 |

---

# Stage A: Foundation, Offline Knowledge Base & Core Data Model (Phases 01–06)

### Phase 01 — Repository Architecture, Packaging Metadata & Module Boundaries
- **Files:** `pyproject.toml`, `agent_mama/__init__.py`, `agent_mama_main.py`
- **Work:** Establish strict package boundaries (`core/`, `dft/`, `atpg/`, `sim/`, `shell/`, `agents/`, `ui/`, `knowledge/`), dependency policy (pure Python stdlib + approved standalone packaging libs only), and unified logging/error taxonomy.
- **Milestone M001:** Clean package tree imports cleanly with zero circular dependencies and passes smoke CLI invocation.

### Phase 02 — Automated Extraction of 903-Command Tessent Knowledge Base
- **Files:** `agent_mama/knowledge/commands_kb.json`
- **Work:** Extract and normalize all 903 commands from *Tessent Shell Reference Manual* (Ch. 2–6): command name, minimum-typing prefix, valid contexts, valid system modes (`setup`/`analysis`/`insertion`), switches, value types, and offline help summary.
- **Milestone M002:** `commands_kb.json` validated to contain all 903 commands with zero schema errors and deterministic minimum-typing ambiguity resolution.

### Phase 03 — Automated Extraction of 23-Family DRC Knowledge Base (556+ Rules)
- **Files:** `agent_mama/knowledge/drc_kb.json`
- **Work:** Extract all 23 DRC families (`A`, `ASSERT`, `B`, `C`, `D`, `DFT_C`, `DFT_S`, `E`, `F`, `FN/FP/FG`, `G`, `I`, `ICL`, `K`, `P`, `R`, `S`, `SSN_ICL`, `SSN_R`, `T`, `V`, `W`, `XB`) with default handling, overridability flag, Visualizer callout template, and remediation guidance.
- **Milestone M003:** `drc_kb.json` validated across all 556+ rules with fast indexed lookup by rule ID and context.

### Phase 04 — Hierarchical Design & Library IR (`models.py` Part 1)
- **Files:** `agent_mama/core/models.py`
- **Work:** Define immutable/serializable IR structures for `CellDef`, `PinDef`, `TimingArc`, `ModuleDef`, `Port`, `Instance`, `Net`, `BitRef`, `ParameterDef`, and source-location spans (`file`, `line`, `col`) for HDL cross-probing.
- **Milestone M004:** Complete hierarchical design IR verified with serialization/deserialization unit tests.

### Phase 05 — Flattened Primitive, Scan, Fault & Pattern IR (`models.py` Part 2)
- **Files:** `agent_mama/core/models.py`
- **Work:** Define `FlatGate` (`PI`, `PO`, `DFF`, `DLAT`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `TIE0/1/X`, `RAM`), `FlatModel`, `ScanElement`, `ScanChain`, `ScanMode`, `Fault`, `FaultClass`, `Pattern`, `PatternSet`, and `DrcViolation`.
- **Milestone M005:** Full flat/scan/ATPG data model unit-tested for large-netlist memory efficiency (`__slots__` / array-backed IDs).

### Phase 06 — Session State Machine & Context/Phase Guardrails
- **Files:** `agent_mama/shell/session.py`
- **Work:** Implement `TessentSession` enforcing valid `set_context` combinations (`dft`, `dft -scan`, `dft -edt`, `dft -test_points`, `patterns -scan`, `patterns -ijtag`, `patterns -scan_retargeting`, `patterns -scan_diagnosis`, `-rtl`/`-no_rtl`) and transitions (`SETUP` ↔ `ANALYSIS` ↔ `INSERTION`), unsaved-pattern/unsaved-module `-force` checks, and `reset_design`/`delete_design`.
- **Milestone M006:** State-machine matrix verified against all Tessent context/mode rules.
- **Milestone M007:** Transcript logger writes authentic `// command:` + timestamped outputs (`set_logfile_handling`, `set_screen_display`).
- **Milestone M008:** Offline `help <command>` and `report_drc_rules` queries return exact manual metadata.

---

# Stage B: Generic Cell Library Subsystem (Phases 07–13)

### Phase 07 — Unified Cell Library Manager & Cell Role Classifier
- **Files:** `agent_mama/core/library_parser.py`
- **Work:** Build `CellLibraryRegistry` supporting multi-library loading (`read_cell_library`, `read_liberty`, `delete_cell_library`, `set_cell_library_options`) and normalizing cell roles (`buf`, `inv`, `and2`, `or2`, `nand2`, `nor2`, `xor2`, `mux2`, `dff`, `sdff`, `dlat`, `icg`, `lockup_latch`, `lockup_flop`, `tristate`, `tie0`, `tie1`, `ram`, `pad`).
- **Milestone M009:** Registry resolves arbitrary vendor cell names purely via functional/attribute inspection (zero hardcoded vendor names).

### Phase 08 — `.tcelllib` Lexer & Recursive-Descent Parser
- **Files:** `agent_mama/core/tcelllib_parser.py`
- **Work:** Parse Tessent cell library syntax: `model`, `cell_type`, `scan_definition` (`scan_in`, `scan_enable`, `scan_out`, `non_scan_equiv`, `type`), `input`/`output`/`inout`, `intern`, `primitive`, `assert_shift`, `assert_capture`, `assert_pattern`, `bus_keeper`, `dft_cell_selection`.
- **Milestone M010:** Arbitrary `.tcelllib` files parse into `CellDef` objects with boolean equations and scan mappings intact.

### Phase 09 — IEEE/Synopsys Liberty (`.lib`) Parser
- **Files:** `agent_mama/core/liberty_parser.py`
- **Work:** Parse `.lib` group/attribute syntax: `library`, `cell`, `pin`, `direction`, `function`, `three_state`, `ff(IQ, IQN)`, `latch`, `statetable`, `test_cell`, `clock_gating_integrated_cell`, `area`, `cell_footprint`, `timing()` arcs, and `dont_use`.
- **Milestone M011:** Liberty `.lib` files convert cleanly to `CellDef` with automatic non-scan ↔ scan flop pairing (matching `ff` + `test_cell` or pin signature).

### Phase 10 — Verilog Gate & UDP Simulation Cell Model Parser
- **Files:** `agent_mama/core/verilog_cell_parser.py`
- **Work:** Parse `` `celldefine `` / `` `endcelldefine `` Verilog library modules, `primitive ... endprimitive` UDP truth tables, `specify` blocks, and behavioral `always @(posedge ...)` cell descriptions (`set_simulation_library_sources`).
- **Milestone M012:** Verilog cell models load for both simulation and structural functional extraction.

### Phase 11 — Boolean Function AST & Primitive Decomposition
- **Files:** `agent_mama/core/cell_lowering.py`
- **Work:** Convert Liberty `function` expressions, `.tcelllib` `intern`/`primitive` networks, and UDP tables into canonical primitive sub-graphs (`AND`/`OR`/`INV`/`MUX`/`DFF`/`DLAT`/`TSD`) for the flattener.
- **Milestone M013:** Arbitrary combinational and sequential library cells decompose cleanly into flattener primitives and pass truth-table equivalence checks.

### Phase 12 — Automatic Scan-Equivalent & Test-Logic Cell Mapping
- **Files:** `agent_mama/core/library_parser.py`
- **Work:** Implement `get_dft_cell`, `set_dft_cell_selection_mapping`, `add_cell_models`, and automatic pairing of `DFF` (with/without async set/reset, posedge/negedge) to its matching `SDFF`, plus selecting buffers/inverters/muxes/ICGs/lockups from any loaded library.
- **Milestone M014:** Works across arbitrary user-supplied libraries; flags missing scan equivalents accurately (`S1`/`S2` warnings).

### Phase 13 — Reference Open-Format Test Library Generator (Test Fixture Only)
- **Files:** `agent_mama/core/builtin_stdcell.py` (optional fallback helper only when user explicitly invokes default/generic mapping, never tied to any design) + `tests/fixtures/`
- **Work:** Provide standard generic cell definitions (`.tcelllib` + `.lib` + `.v` models) for internal unit tests and optional user quick-start testing, while keeping all production paths 100% driven by user-loaded libraries.
- **Milestone M015:** `write_cell_library` exports valid `.tcelllib` from memory.
- **Milestone M016:** `report_cell_models` / `report_dft_cell_selection_mapping` match Tessent tabular output.
- **Milestone M017:** Full Stage B regression passes across mixed `.tcelllib` + `.lib` + `.v` library combinations.

---

# Stage C: Native Verilog/SV Compiler, 2-Pass Elaborator & RTL Synthesizer (Phases 14–21)

### Phase 14 — Verilog Preprocessor (`1995`/`2001`/SystemVerilog Subsets)
- **Files:** `agent_mama/core/verilog_preprocessor.py`
- **Work:** Implement `` `include `` (with `set_design_include_directories`), `` `define `` / `` `undef `` (with `set_design_macros` and default `TESSENT`, `MGC_TESSENT`, `SYNTHESIS`), `` `ifdef ``/`` `ifndef ``/`` `elsif ``/`` `else ``/`` `endif ``, `` `timescale ``, `` `celldefine ``, and `-pragma_list` synthesis pragmas (`synthesis translate_off/on`).
- **Milestone M018:** Multi-file `-f filelist.f` and `-y`/`-v`/`+libext+` (`set_design_sources`) preprocessing resolves complex include hierarchies with exact file/line tracking.

### Phase 15 — Full Verilog/SV Tokenizer & AST Parser
- **Files:** `agent_mama/core/verilog_parser.py`
- **Work:** Parse module headers (ANSI & non-ANSI ports, `input`/`output`/`inout`, `wire`/`reg`/`logic`, vectors `[msb:lsb]`, parameters), structural gate/module instantiations (positional & named `.port(expr)`), `assign`, `always`/`always_ff`/`always_comb`/`always_latch`, `if/else`, `case/casex/casez`, `for`, `generate`, operators, concatenations `{a,b}`, replications `{N{a}}`, and sliced port connections.
- **Milestone M019:** Parser handles both RTL and large structural gate-level netlists with escaped identifiers (`\name `) and detailed syntax error diagnostics.

### Phase 16 — Pass-1 Elaboration: Parameters, `generate` Unrolling & Hierarchy Tree
- **Files:** `agent_mama/core/elaborator.py`
- **Work:** Implement `set_current_design`: evaluate `parameter`/`localparam` overrides (`#(P=V)` and `defparam`), unroll `generate for` / `generate if` / `generate case` blocks, resolve module search across `set_logical_design_libraries`, and handle `-interface_only` & `add_black_boxes`.
- **Milestone M020:** Hierarchical parameterized RTL and netlist designs elaborate deterministically with `report_current_design`, `report_modules`, `report_black_boxes`, and `report_design_sources`.

### Phase 17 — Pass-2 Elaboration: Bit-Blasting, Bus Slicing & RTL/Gate Classification
- **Files:** `agent_mama/core/elaborator.py`
- **Work:** Bit-blast vector nets/ports, resolve part-selects and concatenations into canonical bit connections, detect constant `1'b0`/`1'b1`/`1'bx`/`1'bz`, detect multi-driven nets, undriven nets, and automatically classify each module as **Gate-Level** vs. **Behavioral RTL** (`-no_limited_rtl` warning when RTL appears in `-no_rtl` context).
- **Milestone M021:** Arbitrary hierarchical designs produce exact bit-level connectivity graphs and accurate RTL-vs-Gate classification.

### Phase 18 — Native RTL Lowering: Combinational Control & Datapath (`assign`, `always_comb`, `case`)
- **Files:** `agent_mama/core/synthesizer.py`
- **Work:** Lower continuous `assign`, `always @(*)`/`always_comb`, `if/else` priority trees, `case`/`casex`/`casez` mux networks, bit-wise/reduction operators, adders/subtractors/comparators/shifters, and inferred latches (`always_latch` or incomplete `if`/`case` in combinational blocks) into generic RTL-cell netlists.
- **Milestone M022:** Synthesized combinational RTL blocks match original RTL truth tables across exhaustive/random simulation vectors.

### Phase 19 — Native RTL Lowering: Sequential Elements & Async/Sync Controls (`always_ff`)
- **Files:** `agent_mama/core/synthesizer.py`
- **Work:** Extract clock edge (`posedge`/`negedge`), async `set`/`reset` polarity and priority, synchronous reset/enable muxes, and multi-bit register arrays from `always @(posedge clk ...)` blocks; map directly onto generic sequential primitives (`PosedgeDff`, `PosedgeDffReset`, `PosedgeDffSet`, `NegedgeDff*`, `DLAT`).
- **Milestone M023:** FSMs, counters, pipelines, and shift registers synthesize cleanly with exact clock/reset/enable preservation.

### Phase 20 — Native Technology Mapper & Structural Netlist Optimizer
- **Files:** `agent_mama/core/tech_mapper.py`
- **Work:** Map generic gates/flops (`AND2`, `OR2`, `INV`, `BUF`, `MUX2`, `DFF*`) onto the user’s loaded `.tcelllib`/`.lib` standard cells (choosing lowest-cost/available gates from the loaded library, decomposing multi-input gates if library only has 2/3/4-input cells), propagate constants, remove dead logic, and preserve `dont_touch`/`tessent_persistent_cell_` anchors.
- **Milestone M024:** Technology-mapped gate-level netlist `.vg` contains 100% valid instances from the user’s loaded cell library.

### Phase 21 — `run_synthesis` / `check_synthesis` Manager & RTL-to-Gate Equivalence Checker
- **Files:** `agent_mama/core/synthesizer.py`, `agent_mama/core/equivalence.py`
- **Work:** Implement Tessent’s `run_synthesis` / `check_synthesis` (`synthesis_outdir/`, `synthesis_tool.synthesis_log`, `file_list`, status dictionary) and an internal combinational/sequential functional equivalence verifier comparing pre-synthesis RTL against post-synthesis `.vg` netlist.
- **Milestone M025:** RTL-to-Gate synthesis runs end-to-end with zero external binaries (`yosys`-free).
- **Milestone M026:** Built-in equivalence check verifies synthesized gate netlist matches RTL behavior.
- **Milestone M027:** Elaboration lint report catches syntax errors, width mismatches, floating inputs, combinational loops, and blackboxes before DFT begins.

---

# Stage D: Tessent Shell, Tcl Runtime, Collections & TSDB (Phases 22–28)

### Phase 22 — Tessent-Compatible Tcl Lexer & Expression Evaluator
- **Files:** `agent_mama/shell/tcl_interpreter.py`
- **Work:** Implement Tcl quoting (`{...}`, `"..."`, `\`), command substitution (`[...]`), variable expansion (`$var`, `${var}`), arrays, procedures (`proc`), control flow (`if`/`elseif`/`else`, `foreach`, `for`, `while`, `switch`), list ops (`list`, `lindex`, `llength`, `lappend`, `lsort`, `split`, `join`), `expr`, `format`, `glob`, `catch`, `source`, `>` / `>>` output redirection, and `#` / `//` comments (`set_tcl_shell_options -legacy_dofile_comments`).
- **Milestone M028:** Real multi-line Tessent `.do` / `.dofile` scripts with Tcl variables, loops, and `proc tessent_scan_setup` execute accurately.

### Phase 23 — Minimum-Typing Command & Switch Dispatcher (903 Commands)
- **Files:** `agent_mama/shell/dispatcher.py`
- **Work:** Bind command registry to `commands_kb.json`; implement Tessent’s unambiguous shortest-prefix matching for commands and `-Switches` (case-insensitive minimum typing per `set_tcl_shell_options -minimum_command_typing`), context/mode validation, `catch_output`, `dofile`, `history`, `echo`, `setenv`/`unsetenv`/`printenv`, and `set_dofile_abort` / `-abort_dofile_on_error`.
- **Milestone M029:** Every one of the 903 Tessent commands parses cleanly with context/mode checks and helpful diagnostics.

### Phase 24 — Design Object Collections & Attribute Query Engine
- **Files:** `agent_mama/shell/collections.py`
- **Work:** Implement Tessent first-class collections and attribute filtering equations (`==`, `!=`, `=~`, `!~`, `&&`, `||`, `!`): `get_modules`, `get_instances`, `get_pins`, `get_ports`, `get_nets`, `get_gate_pins`, `get_fanins`, `get_fanouts`, `get_clocks`, `get_scan_elements`, `get_dft_signal`, `filter_collection`, `foreach_in_collection`, `add_to_collection`, `remove_from_collection`, `sort_collection`, `sizeof_collection`, `index_collection`, `compare_collections`, `copy_collection`, `range_collection`, `get_name_list`, `get_single_name`.
- **Milestone M030:** Complex Tessent introspection queries (e.g., `[get_scan_elements -filter is_non_scannable==true]`) execute accurately on any design.

### Phase 25 — Dynamic Attribute System & Netlist Editing Commands
- **Files:** `agent_mama/core/attributes.py`, `agent_mama/shell/commands_edit.py`
- **Work:** Implement `register_attribute`, `set_attribute_value`, `get_attribute_value_list`, `get_single_attribute_value`, `reset_attribute_value`, `report_attributes`, `get_attributed_objects`, plus `INSERTION>` netlist editors (`create_module`, `create_instance`, `create_net`, `create_pin`, `create_port`, `create_connections`, `move_connections`, `intercept_connection`, `replace_instances`, `rename_*`, `delete_*`, `uniquify_instances`).
- **Milestone M031:** Attributes inherit across instances/pins/scan elements per Ch. 9 of `tshell_ref.pdf`, and design editing updates both hierarchical IR and Verilog output cleanly.

### Phase 26 — Verilog Netlist Decompiler (`write_design`)
- **Files:** `agent_mama/core/verilog_writer.py`
- **Work:** Implement all `write_design` usages (`-output_file`, `-output_directory`, `-original_location`, `-interface`, `-created`, `-modified`, `-modules -hierarchical`, `-exclude_modules`, `-graybox`, `-tsdb`, `-banner`, `-replace`) preserving clean formatting, bus declarations, escaped identifiers, and parameter values.
- **Milestone M032:** Written Verilog netlists re-parse identically through Phase 14–17 with zero semantic drift.

### Phase 27 — Tessent Shell Data Base (`tsdb_outdir/`) Engine
- **Files:** `agent_mama/core/tsdb.py`
- **Work:** Implement full TSDB directory lifecycle (`set_tsdb_output_directory`, `open_tsdb`, `close_tsdb`, `get_tsdb_info`, `get_tsdb_list`, `read_design`, `write_tsdb_data`):
  - `instruments/<design>_<id>_<type>.instrument/`
  - `dft_inserted_designs/<design>_<id>.dft_inserted_design/` (`.tsdb_info`, `.design_source_dictionary`, `.<fmt>_interface`, `.tcd`, `.scandef`, `.icl`, `.pdl`, `.sdc`, `.vg`)
  - `patterns/<design>_<id>.patterns_spec_<pid>` & `.patterns_<pid>/` (`simulation.data_dictionary`)
  - `logic_test_cores/<design>.logic_test_core/<design>.atpg_mode_<mode>/` (`.flat.gz`, `.tcd.gz`, `.faults.gz`, `.patdb`).
- **Milestone M033:** Multi-pass TSDB handoff (`dft -scan` → `patterns -scan`) works cleanly with stale-directory cleanup and duplicate-container conflict detection.

### Phase 28 — Session Checkpointing & Batch CLI Runner
- **Files:** `agent_mama/core/checkpoint.py`, `agent_mama/cli.py`
- **Work:** Implement `write_flat_model` / `read_flat_model`, `restore_design`, `set_checkpointing_options`, and full `tessent -shell -dofile <file> -logfile <log>` batch CLI parity.
- **Milestone M034:** Headless batch runs execute multi-stage `.do` scripts cleanly with standard exit codes.
- **Milestone M035:** Checkpointed flat models reload without re-running flattening/DRC.
- **Milestone M036:** Stage D passes full Tcl/TSDB/Collection regression tests.

---

# Stage E: Constraints, Test Procedures & Configuration Engine (Phases 29–34)

### Phase 29 — Configuration Data Parser/Writer Engine (Ch. 10 & 11)
- **Files:** `agent_mama/core/config_engine.py`
- **Work:** Implement the hierarchical `{ Wrapper(id) { prop : val; } }` parser, validator, introspector, and writer supporting `read_config_data`, `write_config_data`, `report_config_data`, `report_config_syntax`, `get_config_elements`, `get_config_value`, `set_config_value`, `add_config_element`, `delete_config_element`, `move_config_element`, `display_specification`, and `DefaultsSpecification`.
- **Milestone M037:** Configuration trees round-trip cleanly with metadata schema validation.

### Phase 30 — Tessent Core Description (`.tcd` / `.tcd_scan`) Engine
- **Files:** `agent_mama/core/tcd_engine.py`
- **Work:** Implement `Core(module_name)/Scan` (Ch. 11: `module_type`, `TestEn`, `Mode`, `ModeEn`, `ScanEn`, `Clock`, `ClockOut`, `SetReset`, `ScanChain`), `Core/DesignInfo`, `read_core_descriptions`, `write_core_description`, `verify_tcd_scan`, and `import_scan_mode`.
- **Milestone M038:** `.tcd` written by Scan Insertion automatically configures `patterns -scan` via `import_scan_mode` with clocks, scan chains, `load_unload`, and `shift` procedures.

### Phase 31 — Test Procedure File (`.testproc` / `.proc`) Parser, Validator & Generator
- **Files:** `agent_mama/core/procfile_engine.py`
- **Work:** Parse and generate `timeplate` (`period`, `force_pi`, `measure_po`, `pulse`, `offset`), `procedure test_setup`, `procedure load_unload`, `procedure shift`, `procedure capture`, `procedure seq_transparent`, `procedure test_end`, `procedure shadow_observe`, Named Capture Procedures (`NCPs`), `apply shift`, `cycle`, `force`, `measure`, `pulse`, and `write_procfile` / `read_procfile` / `report_procedures` / `report_timeplates`.
- **Milestone M039:** Arbitrary `.testproc` waveforms simulate cycle-accurately during DRC, ATPG, and testbench generation.

### Phase 32 — SDC Timing Constraints Parser & Post-DFT SDC Emitter
- **Files:** `agent_mama/core/sdc_upf_parser.py`
- **Work:** Implement `read_sdc` (`create_clock`, `create_generated_clock`, `set_false_path`, `set_multicycle_path`, `set_case_analysis`), `add_false_paths`, `add_multicycle_paths`, `delete_false_paths`, `report_false_paths`, `report_multicycle_paths`, `set_timing_exceptions_handling`, `extract_sdc`, and `write_core_timing_constraints`.
- **Milestone M040:** SDC exceptions map onto flattened circuit cones and export valid post-DFT `.sdc` files.

### Phase 33 — UPF / CPF Power-Aware Constraint Parser
- **Files:** `agent_mama/core/sdc_upf_parser.py`
- **Work:** Implement `read_upf` / `read_cpf`: parse power domains, supply states, isolation cells, level shifters, and retention flops; auto-populate `power_domain_name` and `power_domain_island` attributes across instances, nets, and pins.
- **Milestone M041:** Multi-power-domain designs retain accurate domain tags for scan chain splitting and `V`-rule DRC checks.

### Phase 34 — ScanDEF (`*.scandef`) & Parameter File (`*.param`) Engines
- **Files:** `agent_mama/core/scandef_param.py`
- **Work:** Implement `write_scan_order` (IEEE/LEF-DEF `SCANCHAINS`, `START`, `FLOATING`, `ORDERED`, `STOP`, Verilog/LEFDEF escaping) and `Appendix A` parameter file parser (`SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`, `SIM_DUMPFILE_PATH`, `ALL_EXCLUDE_UNUSED`, etc.).
- **Milestone M042:** Valid ScanDEF files emit for physical synthesis/P&R reordering.
- **Milestone M043:** Parameter files customize `write_patterns` STIL/WGL/Verilog outputs accurately.
- **Milestone M044:** Stage E configuration/constraint regression passes cleanly.

---

# Stage F: Model Flattening, Learning Engine & Full 23-Family DRC Engine (Phases 35–42)

### Phase 35 — Design Flattener (`create_flat_model`)
- **Files:** `agent_mama/dft/flattener.py`
- **Work:** Flatten hierarchical gate-level netlists into simulation primitives (`PI`, `PO`, `DFF`, `DLAT`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `ZHOLD`, `TIE0/1/X`, `RAM`), assigning deterministic flat gate IDs and bidirectional mapping to hierarchical `Instance`/`Pin` paths (`set_gate_level {design | primitive}`).
- **Milestone M045:** Flattener decomposes arbitrary hierarchical designs and detects `FN1`–`FN9`, `FP1`–`FP13`, `FG1`–`FG8` flattening violations.

### Phase 36 — Static Learning & Implication / Blocked-Cone Analyzer
- **Files:** `agent_mama/dft/learning.py`
- **Work:** Compute circuit learning relationships (`Tessent user manual.pdf` Ch. 3): equivalence, logic behavior, direct/contrapositive implications, forbidden values, dominance, and constrained/forbidden/blocked cones from `add_tied_signals` and `CT0`/`CT1` input constraints (`set_static_learning`, `set_learn_report`).
- **Milestone M046:** Learning engine pre-classifies constant, tied, and blocked subcircuits accurately prior to DRC and ATPG.

### Phase 37 — DRC Simulator Core: General (`G`) & Procedure (`P`1–`P`96) Rules
- **Files:** `agent_mama/dft/drc_engine.py`, `agent_mama/dft/drc_rules_gp.py`
- **Work:** Implement DRC framework (`check_design_rules`, `set_drc_handling`, `get_drc_handling`, `report_drc_rules`), General sanity checks (`G1`–`G12`), and full `.testproc` cycle/syntax/waveform checks (`P1`–`P96`, including `test_setup`, `load_unload`, `shift`, `capture`, `seq_transparent`).
- **Milestone M047:** General and Procedure violations halt `SETUP -> ANALYSIS` transition with exact Tessent error formatting.

### Phase 38 — Scan Chain Tracing (`T`1–`T`27) & Shadow/Transparent Latch Analysis
- **Files:** `agent_mama/dft/drc_rules_trace.py`
- **Work:** Simulate `load_unload` + `shift` in the flat DRC simulator, trace sensitized scan paths backward from `SO` to `SI`, identify master/remote/shadow/copy/extra elements (`D1`–`D8`, `D12`), detect transparent latches (`D6`), and evaluate all `T1`–`T27` trace rules (broken path, blocked clock gater `T3`, inversion count, chain length).
- **Milestone M048:** Both pre-inserted scan chains and scan segments trace accurately, identifying shadow/copy cells and `T3`/`T` failures with cone paths.

### Phase 39 — Clock Rules (`C`1–`C`26) & Pre-DFT Clock/Scan Rules (`DFT_C`, `DFT_S`)
- **Files:** `agent_mama/dft/drc_rules_clock.py`
- **Work:** Check clock off-state controllability (`C1` with ATPG justification), structural clock path (`C2`), clock-as-data / capture-race (`C3`–`C5`), async set/reset contention (`C6`–`C9`), single-clock per cycle (`C10`), load-to-capture stability (`C16`, `D12`), clock gating (`C22`–`C26`), and pre-DFT `DFT_C1`–`DFT_C13` / `DFT_S1`.
- **Milestone M049:** Clock DRCs detect real clock/reset hazards accurately and support `set_drc_handling -atpg_analysis` + `analyze_drc_violation` backtraces.

### Phase 40 — Scannability Rules (`S`1–`S`8) & Non-Scan Cell Classification (`D5`)
- **Files:** `agent_mama/dft/drc_rules_scan.py`
- **Work:** Evaluate every sequential element in `dft -scan` against `S1`–`S8` (scan equivalent exists, clock controllable off, async set/reset controllable off, not user-excluded, not locked to functional-only path); populate `ScanElement` objects with `is_non_scannable` and `is_non_scannable_reason` (`inferred_from_drc`, `user_specified`, `missing_scan_model`, etc.), and classify `D5` non-scan cells (`TIE0/1/X`, `INIT0/1/X`, `TLA`).
- **Milestone M050:** `report_scan_elements` accurately distinguishes scannable vs. non-scannable flops and reasons on arbitrary designs.

### Phase 41 — RAM (`A`), Assertion (`ASSERT`), Bus/Extra (`E`), Timing (`W`), Power (`V`) & X-Bound (`XB`) Rules
- **Files:** `agent_mama/dft/drc_rules_extended.py`
- **Work:** Implement RAM read/write stability (`A1`–`A18`), library assertions (`ASSERT1`–`ASSERT3`), bus mutual-exclusivity ATPG analysis (`E4`, `E7`, `E9`–`E13`), SDC timing exceptions (`E5`), feedback loops (`E` rules), timeplate timing rules (`W1`–`W43`), power-domain crossing (`V1`–`V21`), and X-bounding (`XB1`–`XB2`).
- **Milestone M051:** Bus contention and timing-rule errors caught before ATPG; `set_drc_handling` overrides respected where allowed by `drc_kb.json`.

### Phase 42 — Plugin-Family DRC Hooks (`B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_*`) & `analyze_drc_violation`
- **Files:** `agent_mama/dft/drc_engine.py`, `agent_mama/dft/drc_visualizer_bridge.py`
- **Work:** Wire DRC evaluators for plugin families (`B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_ICL`, `SSN_R`) and build `analyze_drc_violation <rule-occ>` producing backward/forward cone traces, `set_gate_report` states, and `Table 7-1` callout payloads.
- **Milestone M052:** All 23 DRC rule families active inside the DRC engine.
- **Milestone M053:** `analyze_drc_violation` returns exact cone subgraphs + callout text for every visualizable DRC rule.
- **Milestone M054:** Stage F passes full DRC regression across clean and intentionally faulted circuits.

---

# Stage G: Testability Fixes & Multi-Mode Scan Insertion Engine (Phases 43–50)

### Phase 43 — Combinational/Sequential Loop Analysis & Breaking (`report_loops`)
- **Files:** `agent_mama/dft/testability_fixer.py`
- **Work:** Run Tarjan SCC + structural cycle enumeration on the flattened netlist; implement `report_loops`, `report_feedback_paths`, `write_loops`, and `set_loop_handling` / automatic test-mux loop breaking (`Tessent user manual.pdf` Ch. 4).
- **Milestone M055:** Structural combinational loops are detected, reported, and cleanly broken during testability insertion.

### Phase 44 — Clock Gating (ICG), Async Set/Reset & Internal Clock Test Logic (`set_test_logic`)
- **Files:** `agent_mama/dft/testability_fixer.py`
- **Work:** Implement `set_test_logic` (`-clock`, `-set`, `-reset`, `-ram_write`), `set_clock_gating`, `set_clock_gating_enable`, and `report_clock_gating`: automatically gate/mux uncontrollable internal clocks/resets with primary test signals and tie Type-A/Type-B ICG `TE` pins to `scan_en` (or `scan_en | test_en`).
- **Milestone M056:** Designs with gated clocks and internally generated async resets become 100% DRC-clean and scannable after test-logic insertion.

### Phase 45 — Tri-State & Bidirectional Pin Gating (`set_bidi_gating`, `set_tristate_gating`)
- **Files:** `agent_mama/dft/testability_fixer.py`
- **Work:** Implement `set_bidi_gating` and `set_tristate_gating`: insert `AND`/`OR` gating on active-high/active-low `OE` signals controlled by `scan_en`, prevent bus contention during shift, and generate `force Z` for scan-out bidirectional pins in `.testproc`.
- **Milestone M057:** Bidirectional ports and tri-state buses shift cleanly with zero bus contention.

### Phase 46 — Scan Mode, Chain Family & Constraint Planner (`analyze_scan_chains`)
- **Files:** `agent_mama/dft/scan_inserter.py`
- **Work:** Implement `set_scan_insertion_options`, `create_scan_chain_family`, `add_scan_mode` (up to 64 modes), `add_scan_segments`, `add_scan_chains`, `set_scan_enable`, `set_scan_signals`, and virtual chain allocation (`analyze_scan_chains`):
  - Balances chain lengths across `-chain_count` or `-chain_length`
  - Respects `-single_clock_domain_chains`, `-single_clock_edge_chains`, `-single_power_domain_chains`, `-single_cluster_chains`, `-single_class_chains`, `-single_attribute_set_chains`
  - Orders falling-edge before rising-edge elements within mixed chains.
- **Milestone M058:** Users in `ANALYSIS>` can inspect `report_scan_chains`, adjust constraints, and re-run `analyze_scan_chains` before modifying the netlist.

### Phase 47 — FF-to-SDFF Replacement & Multi-Mode Chain Stitching (`insert_test_logic` Part 1)
- **Files:** `agent_mama/dft/scan_inserter.py`
- **Work:** Replace non-scan flops with library scan equivalents (`SDFF`), preserve `add_scan_segments` / `is_hard_module` blocks, stitch `SI -> Q -> SI -> SO` chains across single or multiple modes (inserting scan-in/mode muxes and top-level `ts_si[]`/`ts_so[]` or `-si_connections`/`-so_connections` ports), and handle shared functional `SI`/`SO` pins safely.
- **Milestone M059:** Single-mode and multi-mode scan chains stitch cleanly across arbitrary hierarchical netlists.

### Phase 48 — Lockup Latch/Flop & SI/SO Pipelining Insertion (`insert_test_logic` Part 2)
- **Files:** `agent_mama/dft/scan_inserter.py`
- **Work:** Automatically insert **lockup latches** (or **lockup flops** via `-lockup_cell_type flop`) whenever consecutive scan cells cross clock domains or transition rising-edge → falling-edge, plus optional `SI`/`SO` pipeline stages (`-si_pipelining`, `-si_pipelining_type`).
- **Milestone M060:** Multi-clock and mixed-edge designs pass post-insertion chain tracing (`T`-rules) and serial shift simulation without hold-time races.

### Phase 49 — ATPG Setup, `.tcd`, `.testproc`, ScanDEF & TSDB Emission (`write_atpg_setup`)
- **Files:** `agent_mama/dft/scan_inserter.py`, `agent_mama/core/tcd_engine.py`
- **Work:** Implement `write_atpg_setup <base>` (generating `<base>.dofile` with `tessent_scan_setup <mode>`, `<base>.testproc`, and multi-mode verification dofile), `write_scan_order` (`.scandef`), `write_scan_setup`, and `insert_test_logic -write_in_tsdb on`.
- **Milestone M061:** Emitted `.v` + `.tcd` + `.testproc` + `.dofile` + `.scandef` + TSDB artifacts pass immediate downstream ATPG loading (`import_scan_mode`).

### Phase 50 — Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification
- **Files:** `agent_mama/dft/scan_inserter.py`
- **Work:** Support multi-bit scan cells (flop trays with multiple internal scan paths) and incremental scan insertion on designs that already contain pre-stitched scan chains (`add_scan_chains`, `add_scan_segments`).
- **Milestone M062:** Multi-bit and incremental scan insertion verified.
- **Milestone M063:** `report_scan_elements`, `report_scan_chains`, `report_scan_modes`, `report_scan_volume` match Tessent report schemas.
- **Milestone M064:** Stage G end-to-end scan insertion passes across combinational-heavy, multi-clock, ICG, async-reset, and bidi test designs.

---

# Stage H: 64-Bit Fault Sim & Stuck-At / Transition ATPG (Phases 51–58)

### Phase 51 — Fault List Generator, Equivalence Collapsing & `add_nofaults`
- **Files:** `agent_mama/atpg/fault_manager.py`
- **Work:** Generate full pin fault sites (`SA0`/`SA1` for `stuck`; `STR`/`STF` for `transition`; `toggle`; `iddq`), apply structural fault collapsing (`set_fault_mode {full | collapsed}`), apply `add_nofaults` exclusions, `set_fault_sampling`, `read_faults`/`write_faults`, and pre-classify `UU`/`TI`/`BL` untestable faults from Phase 36 learning.
- **Milestone M065:** Fault counts and collapsed fault equivalence classes match structural collapsing theory and support external fault files.

### Phase 52 — 64-Bit Bit-Parallel Combinational/Scan Fault Simulator
- **Files:** `agent_mama/atpg/bit_parallel_sim.py`
- **Work:** Implement 4-value (`0/1/X/Z`) bit-parallel simulation packing 64 patterns per integer `(val, x_mask, z_mask)`, plus event-driven selective-trace fault injection and parallel fault dropping (`DS`), `posdet` tracking (`PT`/`PU`), and `set_possible_credit` (default 50%).
- **Milestone M066:** Bit-parallel fault simulator runs 64 patterns per pass accurately and matches brute-force single-pattern reference simulation 100%.

### Phase 53 — Random Pattern Simulation & Chain Test Pattern Generator
- **Files:** `agent_mama/atpg/atpg_engine.py`
- **Work:** Implement Tessent’s initial **Chain Test** (`00110011...` via `set_chain_test`), random pattern generation (`create_patterns` Phase 1: stopping when a pass detects < 0.5% remaining faults, skipped when ATPG constraints/contention active), and `simulate_patterns -source random`.
- **Milestone M067:** Chain test and random fault-simulation pass executes with authentic Tessent progress tables.

### Phase 54 — Deterministic ATPG Engine (PODEM / FAN + Backtracking)
- **Files:** `agent_mama/atpg/podem.py`
- **Work:** Implement 5-value (`0/1/X/D/D'`) PODEM/FAN deterministic test generator with SCOAP/controllability-observability heuristics, unique-sensitization, X-path checks, conflict-driven learning, `set_abort_limit`, `set_atpg_limits`, `add_atpg_constraints`, `add_cell_constraints`, and proof of redundant (`RE`) vs. ATPG-untestable (`AU.*`) vs. aborted (`UC`/`UO`) faults.
- **Milestone M068:** Deterministic ATPG achieves high coverage on hard-to-detect faults (deep XOR trees, wide comparators) and proves redundancies (`RE`).

### Phase 55 — Clock Sequential & Multi-Load ATPG (`set_pattern_type -sequential`)
- **Files:** `agent_mama/atpg/seq_atpg.py`
- **Work:** Implement time-frame unrolling up to configurable sequential depth (`-sequential N`, `-multiple_load on`) for non-scan sequential elements (`D5`), transparent latches (`D6` / `seq_transparent`), and RAM read/write testing (`ram_sequential`).
- **Milestone M069:** Partial-scan and non-scan-latch designs achieve deterministic coverage across sequential depths 2..8.

### Phase 56 — Transition Delay ATPG (LOC & LOS) & SDC Exception Masking
- **Files:** `agent_mama/atpg/transition_atpg.py`
- **Work:** Implement `set_fault_type transition` with 2-frame unrolled ATPG for **Launch-on-Capture (LOC / broadside)** and **Launch-on-Shift (LOS / `set_skewed_load on`)**, `set_transition_holdpi`, Named Capture Procedures (`NCPs`), and SDC false-path / multicycle-path masking (`read_sdc`, `add_false_paths`, `add_multicycle_paths`).
- **Milestone M070:** Both LOC and LOS transition ATPG generate valid 2-cycle delay patterns and respect SDC exception masking.

### Phase 57 — Pattern Fill (`set_atpg_fill`), Compaction (`compress_patterns`) & N-Detect
- **Files:** `agent_mama/atpg/compactor.py`
- **Work:** Implement dynamic/static pattern compaction (`compress_patterns` via compatible test-cube merging + reverse-order fault simulation), `set_atpg_fill {Random | X | 0 | 1}`, `set_multiple_detection` (`N`-detect), and `order_patterns`.
- **Milestone M071:** Compaction significantly reduces final pattern count without losing a single detected fault.

### Phase 58 — Tessent Testability Reporting, `analyze_fault` & Sub-Class Analysis
- **Files:** `agent_mama/atpg/fault_manager.py`, `agent_mama/shell/commands_atpg_sim.py`
- **Work:** Implement `report_statistics` (`-Detailed_analysis [DI]`, `-Hierarchy`, `-Clock_domains`, `-CSV`), `report_faults`, `report_aborted_faults`, `analyze_fault <pin> -stuck {0|1}`, and `identify_redundant_faults` using exact Tessent formulas (`Test Coverage`, `Fault Coverage`, `ATPG Effectiveness`).
- **Milestone M072:** `analyze_fault` pinpoints exact `AU.PC`/`AU.CC`/`AU.TC`/`TI`/`BL`/`RE`/`UC`/`UO` root causes + schematic cones.
- **Milestone M073:** `report_statistics` matches Tessent tabular reports down to every fault sub-class.
- **Milestone M074:** Stage H passes full Stuck-At + Transition (LOC/LOS) + Partial-Scan ATPG regression.

---

# Stage I: Pattern Format Writers & Round-Trip Parsers (Phases 59–64)

### Phase 59 — Verilog Self-Checking Testbench Writer (Parallel & Serial)
- **Files:** `agent_mama/atpg/verilog_tb_writer.py`
- **Work:** Implement `write_patterns <file>.v -verilog [-parallel | -serial]`:
  - Emits `<pat>.v`, `<pat>.v.<N>.vec`, `<pat>.v.cfg`, `<pat>.v.po.name`, `<pat>.v.chain.name`
  - Embeds Tessent plusargs (`STARTPAT`, `ENDPAT`, `CHAINTEST`, `END_AFTER_SETUP`, `SKIP_SETUP`, `CONFIG`), VCD/dump hooks, Clock Period Monitoring, `SIM_PARALLEL_MONITOR`, and `SIM_SHIFT_DEBUG`
  - Handles `-Begin`/`-End`, `-Sample`, `-pattern_sets [chain] [scan]`, `-MAXloads`, `-NOPadding`/`-PAD0`/`-PAD1`.
- **Milestone M075:** Both `-parallel` and `-serial` Verilog testbenches + `.vec`/`.cfg`/`.name` files generate cleanly for any design.

### Phase 60 — STIL (`IEEE 1450.0` & `1450.1`) Writer & Round-Trip Parser
- **Files:** `agent_mama/atpg/stil_io.py`
- **Work:** Emit complete STIL (`Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, `Pattern`) and implement `read_patterns` STIL parser validating chain counts/names/lengths, signal names, and shift/load_unload alignment (`tshell_ref.pdf` p. 1442–1443).
- **Milestone M076:** STIL2005/STIL1999 patterns write out, parse back via `read_patterns`, and grade to identical fault coverage in `simulate_patterns`.

### Phase 61 — WGL (Wave Generation Language) Writer & Round-Trip Parser
- **Files:** `agent_mama/atpg/wgl_io.py`
- **Work:** Emit WGL (`waveform`, `signal`, `timeplate`, `scanchain`, `pattern`, `vector`) in `-parallel` and `-serial` forms and parse WGL back in `read_patterns`.
- **Milestone M077:** WGL files round-trip cleanly through `read_patterns` + `simulate_patterns`.

### Phase 62 — ASCII (`.pat`), Binary & PatDB (`.patdb`) Writers & Parsers
- **Files:** `agent_mama/atpg/pattern_io.py`
- **Work:** Implement Tessent ASCII format (`Header_Data`, `Setup_Data`, `Functional_Chain_Test`, `Scan_Test`, `Scan_Cell` per Ch. 12 of User Manual), compact binary format, and compressed `.patdb` archival format.
- **Milestone M078:** `.patdb`, `.pat`, and binary pattern files save/load cleanly inside TSDB and standalone runs.

### Phase 63 — PatternsSpecification & Multi-Step Pattern Flow
- **Files:** `agent_mama/core/patterns_spec.py`
- **Work:** Implement `create_patterns_specification` and `process_patterns_specification` (`PatternsSpecification`, `Patterns`, `SimulationOptions`, `AdvancedOptions`, `TestStep`, `SdfInfo`) writing `simulation.data_dictionary` and pattern files into TSDB `patterns/`.
- **Milestone M079:** Declarative `PatternsSpecification` drives multi-step pattern generation + testbench generation automatically.

### Phase 64 — External Pattern Grading (`simulate_patterns`, `verify_patterns`)
- **Files:** `agent_mama/atpg/pattern_grader.py`
- **Work:** Implement `simulate_patterns [-source {external|random|bist}] [-store_patterns {all|effective|none}]` and `verify_patterns` startup cache validation.
- **Milestone M080:** External patterns loaded from STIL/WGL/ASCII/PatDB fault-simulate cleanly.
- **Milestone M081:** Pattern filtering (`set_pattern_filtering`, `-Range`/`-Begin`/`-End`) works across all writers.
- **Milestone M082:** Stage I passes full pattern-format round-trip verification suite.

---

# Stage J: Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70)

### Phase 65 — Native 4-State Event-Driven Verilog Kernel
- **Files:** `agent_mama/sim/event_kernel.py`
- **Work:** Build a standalone `heapq` time-wheel event-driven 4-state (`0/1/X/Z`) simulation kernel supporting scheduled pin transitions, inertial/transport delays, tri-state/multi-driver bus resolution, combinational & sequential primitives, and testbench procedural stimulus execution (`force`, `pulse`, `measure`, `wait`).
- **Milestone M083:** Native kernel simulates arbitrary gate-level netlists + Verilog cell models with zero external simulators.

### Phase 66 — Native Testbench Runner (Parallel & Serial `.v`/`.vec`/`.cfg`)
- **Files:** `agent_mama/sim/simulator.py`
- **Work:** Execute generated `.v` + `.vec` + `.cfg` testbenches natively, supporting all plusargs (`+STARTPAT`, `+ENDPAT`, `+CHAINTEST`, `+SKIP_SETUP`, `+END_AFTER_SETUP`, `+CONFIG`), `run_testbench_simulations`, `check_testbench_simulations`, `simulator.compilation_log`, and per-pattern simulation logs (`no error between simulated and expected patterns`).
- **Milestone M084:** Both **Parallel** and **Serial** chain + scan testbenches simulate end-to-end with zero miscompares on clean scan-inserted designs.

### Phase 67 — Clock Period Monitoring & Parallel Shift Cell Monitoring
- **Files:** `agent_mama/sim/monitors.py`
- **Work:** Implement Tessent’s **Clock Monitoring** (1% period tolerance, `TESSENT_CLOCK_MONITOR_CYCLES`, OCC fast-clock transition checks) and **`SIM_PARALLEL_MONITOR` / `SIM_SHIFT_DEBUG`** (compares every internal scan cell on every shift cycle during serial simulation).
- **Milestone M085:** Serial shift bugs immediately pinpoint the exact failing scan cell index and shift cycle.

### Phase 68 — IEEE 1497 SDF Parser & Back-Annotated Timing Simulation
- **Files:** `agent_mama/sim/sdf_parser.py`, `agent_mama/sim/event_kernel.py`
- **Work:** Parse `.sdf` (`DELAYFILE`, `CELL`, `IOPATH`, `INTERCONNECT`, `TIMINGCHECK`, `SETUP`, `HOLD`, min/typ/max triplets), annotate delays onto netlist instances/nets, and enforce `$setup`/`$hold` checks (`X`-corruption + violation reporting) during serial/parallel simulation.
- **Milestone M086:** SDF-annotated serial simulation catches real hold-time / clock-skew races when lockup cells are missing and passes cleanly once fixed.

### Phase 69 — Native VCD Waveform Generator & Streamer
- **Files:** `agent_mama/sim/vcd_writer.py`
- **Work:** Emit standard IEEE 1364 `.vcd` dump files (`$timescale`, `$scope`, `$var`, `$dumpvars`, `#timestamp` value changes) controlled by `+define+VCD` / `-store_simulation_waveforms on`, indexed for fast UI window slicing on large runs.
- **Milestone M087:** Generated `.vcd` dumps capture all DUT ports, clocks, `scan_en`, scan chains, and testbench compare strobes cleanly.

### Phase 70 — Simulation Mismatch & Failure Diagnosis Analyzer
- **Files:** `agent_mama/sim/mismatch_analyzer.py`
- **Work:** Implement `analyze_simulation_mismatches`, `report_mismatch_sources`, `write_failures`, `read_failures`, `diagnose_failures`, `write_diagnosis`, and `display_diagnosis_report`: traces failing PO/scan-out cycles back through the flat model + VCD state to classify DRC/shadow/library/timing-violation root causes.
- **Milestone M088:** Intentional clock-skew, inverted-clock, or constraint mismatches are diagnosed automatically to the suspect flop/gate.
- **Milestone M089:** `check_testbench_simulations -report_status` and `-get_status_dictionary` match Tessent outputs.
- **Milestone M090:** Stage J passes full Parallel + Serial + SDF + VCD + Mismatch Debug regression.

---

# Stage K: Modular DFT IP Plugins (Phases 71–76)

### Phase 71 — Plugin SDK & `DftSpecification` Dispatch Infrastructure
- **Files:** `agent_mama/dft/plugins/base.py`, `agent_mama/dft/plugins/registry.py`
- **Work:** Finalize `DftPlugin` lifecycle (`register_commands`, `register_drcs`, `create_dft_spec`, `process_dft_spec`, `emit_tsdb_instrument`) integrated into `process_dft_specification` and `tsdb_outdir/instruments/`.
- **Milestone M091:** Plugins register commands, DRCs, and TSDB instrument containers dynamically with zero core edits.

### Phase 72 — Hierarchical Wrapper Cell Plugin (`analyze_wrapper_cells`)
- **Files:** `agent_mama/dft/plugins/wrapper_plugin.py`
- **Work:** Implement `set_wrapper_analysis_options`, `set_dedicated_wrapper_cell_options`, `analyze_wrapper_cells`, `report_wrapper_cells`, shared vs. dedicated wrapper cell synthesis, `internal`/`external` scan modes, and `patterns -scan_retargeting` core-to-top mapping (`R`-rules).
- **Milestone M092:** Wrapped cores generate separate internal/external modes and retargetable `.tcd` / `.patdb` files.

### Phase 73 — On-Chip Clock Controller (OCC) Plugin
- **Files:** `agent_mama/dft/plugins/occ_plugin.py`
- **Work:** Implement `DftSpecification/OCC` (Standard, Synchronous, Mini-OCC RTL/gate generation), `Core/Scan` (`module_type: occ`), `set_clock_controller_pins`, `import_scan_mode -fast_capture_mode on`, `set_external_capture_options -pll_cycles`, and `R18`/`R19`/`R27`/`R28` checks.
- **Milestone M093:** At-speed transition ATPG + simulation runs through inserted OCC clock choppers cleanly.

### Phase 74 — EDT Scan Compression Plugin (`dft -edt`)
- **Files:** `agent_mama/dft/plugins/edt_plugin.py`
- **Work:** Implement `set_edt_options`, `set_edt_pins`, `add_edt_blocks`, `analyze_compression`, `DftSpecification/EDT` decompressor (ring generator + phase shifter) and XOR compactor generation, `write_edt_files -tsdb`, `add_scan_mode -edt_instance`, `F`/`K` DRCs, and internal/bypass ATPG modes.
- **Milestone M094:** High-compression EDT mode + bypass mode stitch, generate compressed patterns, and pass both parallel & serial simulation.

### Phase 75 — IjtagNetwork (IEEE 1687) & BoundaryScan (IEEE 1149.1) Plugins
- **Files:** `agent_mama/dft/plugins/ijtag_plugin.py`, `agent_mama/dft/plugins/bscan_plugin.py`
- **Work:**
  - `IjtagNetwork`: `Sib(sti)`/`Sib(sri)`/`Tap` insertion, `extract_icl`, `read_icl`, `write_icl`, PDL engine (`iProc`, `iCall`, `iApply`, `iWrite`, `iRead`, `iReset`), `I`/`ICL` DRCs.
  - `BoundaryScan`: IEEE 1149.1 boundary cell + TAP controller insertion, `.tcd_bscan`, `.bsdl` generation, and EXTEST/INTEST/BYPASS vector generation.
- **Milestone M095:** Extracted ICL & PDL retarget cleanly into `test_setup` / SVF / Verilog testbenches.
- **Milestone M096:** BoundaryScan generates compliant `.bsdl` and boundary-scan testbench.

### Phase 76 — LogicBist (+ Test Points / X-Bounding), MemoryBist (+ BISR) & SSN Plugins
- **Files:** `agent_mama/dft/plugins/bist_plugin.py`, `agent_mama/dft/plugins/ssn_plugin.py`
- **Work:** Implement `dft -test_points` (`analyze_test_points`, control/observe point insertion, `XB` X-bounding), Hybrid TK/LBIST (`add_lfsrs`, `add_misrs`, `simulate_patterns -source bist`, `B` rules), `MemoryBist`/`MemoryBisr` (`get_memory_instances`, `DFT_C` rules, MBIST controller container), and `SSN` datapath/continuity (`SSN_ICL`, `SSN_R`) plugin hooks.
- **Milestone M097:** Test points & X-bounding measurably improve random/LBIST test coverage on low-observability cones.
- **Milestone M098:** All 8 DFT IP plugins load, validate against `DftSpecification`, and persist cleanly in `tsdb_outdir/`.

---

# Stage L: Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release (Phases 77–84)

### Phase 77 — Visualizer Backend Server & Live Shell Bridge
- **Files:** `agent_mama/ui/server.py`, `agent_mama/shell/commands_visualizer.py`
- **Work:** Implement `open_visualizer` (local WebSocket/JSON-RPC + `-display` window selection), `close_visualizer`, `set_visualizer_preferences` (`dark` / `light` / `high-contrast`), `set_gate_report`, `set_gate_level`, `defer_schematic_updates`, and bidirectional GUI ↔ Shell command synchronization.
- **Milestone M099:** Every GUI action emits real Tessent commands to the Transcript, and every CLI command updates open Visualizer panes live.

### Phase 78 — Dockable 13-Window Tessent Visualizer Shell & Browsers
- **Files:** `agent_mama/ui/static/index.html`, `agent_mama/ui/static/styles.css`, `agent_mama/ui/static/app.js`
- **Work:** Build the full dockable workspace matching Tessent Visualizer:
  1. `instance_browser`
  2. `library_browser`
  3. `drc_browser`
  4. `flat_schematic`
  5. `hierarchical_schematic`
  6. `hdl_viewer` (Verilog/SV + `.do`/`.testproc`/`.tcd` editor with run/step/edit)
  7. `wave_generator`
  8. `pin_data`
  9. `diagnosis_reports`
  10. `transcript`
  11. `search_instances`
  12. `search_pins`
  13. `search_gate_pins`
- **Milestone M100:** All 13 Visualizer panes open, dock, resize, search, filter, and cross-probe cleanly across `dark`, `light`, and `high-contrast` themes.

### Phase 79 — Interactive Flat & Hierarchical Schematic Engine + DRC Callouts
- **Files:** `agent_mama/ui/static/schematic.js`
- **Work:** Build custom SVG/Canvas schematic renderer with Sugiyama layered layout, Manhattan orthogonal wire routing, IEEE logic symbols (`DFF`, `SDFF`, `DLAT`, `ICG`, `MUX2`, `AND`, `OR`, `INV`, `TSD`, `RAM`), zoom/pan/minimap, `gate_report` pin value badges, right-click `add_schematic_connections` (`-forward`/`-backward`/`-to`, 8 highlight colors), `add_schematic_path`, `add_schematic_callout` (expanded & collapsed hover boxes), and `write_schematic_dofile`.
- **Milestone M101:** Clicking any DRC in `drc_browser` renders the failing cone + DRC Callout Box + `gate_report` values and cross-probes to `hdl_viewer`.

### Phase 80 — Interactive Waveform Viewer (`wave_generator`) & Pattern Loader UI
- **Files:** `agent_mama/ui/static/waveform.js`
- **Work:** Build high-speed Canvas VCD waveform renderer with signal tree, bus radix formatting (`hex`/`bin`/`dec`), time cursors, cycle grid from `.testproc` `timeplate`, Clock Monitor pass/fail badges, `read_patterns` vector table inspector, and click-to-jump mismatch markers that sync to the Schematic Viewer.
- **Milestone M102:** Parallel, Serial, and SDF VCD waveforms render smoothly with interactive cycle/mismatch cross-probing.

### Phase 81 — Multi-Agent Automation System (Design, Script, DRC, ATPG & Sim Agents)
- **Files:** `agent_mama/agents/orchestrator.py`, `design_synth_agent.py`, `script_author_agent.py`, `drc_resolver_agent.py`, `atpg_sim_agent.py`
- **Work:** Implement the 5 specialized agents + Coordinator:
  - **Design & Synth Agent:** Audits `.v` elaboration, detects clocks/resets/ICGs/bidis, drives native RTL synthesis when RTL is provided.
  - **Script Authoring Agent:** Dynamically generates clean, commented `.do`, `constraints.do`, `.testproc`, and `.dft_spec` scripts for *any* loaded design so the user can review, edit, and run them.
  - **DRC Resolver Agent:** Analyzes `C`/`S`/`T`/`D`/`E`/`P`/`W` violations and suggests/applies exact Tessent fixes.
  - **ATPG & Sim Debug Agent:** Optimizes coverage (`AU`/`UC`/`UO`), runs parallel + serial simulations, and diagnoses mismatches.
  - Works **100% offline deterministically**, with an optional pluggable LLM provider config for natural-language DFT guidance.
- **Milestone M103:** Given only an unseen RTL or netlist `.v` + cell library, Agent MAMA autonomously authors editable scripts, resolves setup clocks/resets, inserts scan, runs ATPG, and verifies parallel & serial simulations.

### Phase 82 — End-to-End Golden Regression & Cross-Project Stress Suite
- **Files:** `tests/` (temporary/synthetic parameterized test suite, never bundled as app hardcoding)
- **Work:** Execute automated test matrix across diverse unseen designs:
  - Pure combinational & single-clock sequential RTL (synthesized natively)
  - Multi-clock + mixed rising/falling edge with lockup latches
  - ICG clock-gated & internally generated async-reset designs
  - Bidirectional / tri-state bus designs
  - Pre-existing scan segments + non-scan sequential depth designs
  - Stuck-At + Transition (LOC & LOS) + SDC false/multicycle paths
  - STIL/WGL round-trip & SDF hold-race detection
  - Intentional DRC/mismatch fault injection for Visualizer & Agent recovery tests.
- **Milestone M104:** 100% pass rate on all unit, integration, STIL/WGL round-trip, and parallel + serial + SDF simulation tests.

### Phase 83 — Performance Profiling, Large-Netlist Scaling & Error Hardening
- **Files:** Core optimization pass across `flattener.py`, `bit_parallel_sim.py`, `simulator.py`, `schematic.js`
- **Work:** Benchmark and optimize 10k–100k+ gate netlists (flat array indexing, 64-bit selective trace, incremental UI virtualization/level-of-detail for schematic & VCD streaming, graceful error recovery on malformed user edits).
- **Milestone M105:** 10k+ gate designs complete scan insertion, ATPG, and parallel/serial simulation smoothly within interactive latency budgets.

### Phase 84 — Standalone Windows Packaging & Final Release Verification
- **Files:** `build_release.py`, `AgentMAMA.spec`, `README.md`, `release/AgentMAMA/`
- **Work:** Package Python runtime + `agent_mama` engine + embedded `commands_kb.json`/`drc_kb.json` + bundled static UI + Windows WebView2 native desktop host into standalone **`AgentMAMA.exe`** (GUI Visualizer + Shell) and **`tessent.exe`** (Batch CLI), verify on a clean environment with zero Python/EDA tools on `PATH`, and publish release checksums & docs.
- **Milestone M106:** Standalone `AgentMAMA.exe` launches cleanly on Windows with all 13 Visualizer windows operational.
- **Milestone M107:** Standalone `tessent.exe -shell -dofile ...` executes full RTL → Synthesis → Scan → ATPG → Parallel/Serial Sim batch flow with zero external dependencies.
- **Milestone M108:** **Final v1.0 Standalone Release Sign-Off.**

---

## Execution Governance (When You Say `start`)

When building begins, work proceeds **strictly phase-by-phase** in dependency order:
1. Each phase builds its exact module(s) and immediately runs its milestone unit/integration tests before advancing.
2. Every milestone (`M001`–`M108`) is checked off only after observed passing test/tool output.
3. No stage skips verification—and **zero project-specific logic** is ever permitted outside `tests/`.
