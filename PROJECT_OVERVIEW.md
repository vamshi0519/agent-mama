# Agent MAMA — What We Are Building

**Agent MAMA** (**M**ulti-**A**gent **M**odel for **A**utomated **DFT**) is a **100% standalone, Siemens Tessent-compatible Design-for-Test (DFT) platform and multi-agent engineering environment** built specifically for DFT engineers.

Instead of wrapping external open-source tools or locking onto a single demo circuit, Agent MAMA is engineered from the ground up to work on **any user-supplied design** (RTL or gate-level Verilog + any standard-cell library) and to replicate **Tessent Shell (`tessent -shell`)** and **Tessent Visualizer** natively in a single standalone Windows release.

---

## 1. Core Vision & Guarantees

1. **Works Like Siemens Tessent (1:1 Parity):**
   - Mirrors the *Tessent™ Scan and ATPG User’s Manual (v2022.4)* and *Tessent™ Shell Reference Manual (v2021.3)*.
   - Exposes Tessent’s exact operational phases (**`SETUP>` → `ANALYSIS>` → `INSERTION>`**), contexts (`dft -scan`, `patterns -scan`, `dft -rtl/-no_rtl`, etc.), **903-command grammar**, **23 DRC rule families (556+ rules)**, **TSDB (`tsdb_outdir/`)**, configuration files, reports, and `// command:` log transcripts.
2. **Human-in-the-Loop Multi-Agent Automation:**
   - Specialized DFT agents inspect your design and **automatically author clean, Tessent-compatible scripts** (`.do`, `constraints.do`, `.testproc`, `.dft_spec`).
   - **You stay in control:** review, edit, or execute scripts directly just like Tessent while the agents resolve DRCs, improve fault coverage, and debug simulation mismatches.
3. **100% Standalone (Zero External Installs or Open-Source EDA Dependencies):**
   - No Yosys, no Icarus Verilog (`iverilog`/`vvp`), no GTKWave, and no external simulator or synthesizer required.
   - Every Verilog parser, elaborator, RTL-to-Gate synthesizer, flattener, DRC engine, scan stitcher, ATPG engine, 4-state event-driven simulator, VCD generator, schematic renderer, and waveform viewer is built natively inside Agent MAMA.
4. **100% Project-Agnostic:**
   - Zero hardcoded example projects. Every stage runs purely on the files you supply for any digital IC design.

---

## 2. Supported Inputs (Any User Project)

- **Design Input:**
  - **RTL Verilog / SystemVerilog** (`.v` / `.sv` / `-f filelist.f` / `-y` / `-v` / `+libext+`) — automatically compiled, elaborated, lint-checked, and synthesized into a gate-level netlist first; **OR**
  - **Synthesized Gate-Level Netlist** (`.v` / `.vg`) — goes directly into Scan Insertion / ATPG.
- **Standard Cell & Simulation Libraries:**
  - Any user-supplied **`.tcelllib`**, **Liberty (`.lib`)**, and/or **Verilog/UDP cell models (`.v`)**.
- **Constraints & DFT Configs (Optional or Agent-Generated):**
  - Timing constraints (`.sdc`: clocks, `set_false_path`, `set_multicycle_path`, `set_case_analysis`)
  - Power intent (`.upf` / `.cpf`)
  - Pin / Cell / ATPG constraints (`constraints.do`)
  - Test procedures (`.testproc` / `.proc`)
  - Existing scan descriptions (`.tcd` / `.tcd_scan`), `DftSpecification`, `PatternsSpecification`, `.param` files.

---

## 3. End-to-End DFT Pipeline (Stages, Outputs, Reports & Logs)

### Stage 0: Compilation, Elaboration & Native RTL Synthesis
- **What it does:** Preprocesses macros/includes, parses Verilog/SV, evaluates `parameter`s and `generate` blocks, bit-blasts buses, checks for unresolved modules/blackboxes/width mismatches, and classifies RTL vs. gate-level.
- **If RTL is supplied:** Natively synthesizes `always_ff`, `always_comb`, `assign`, `case`, muxes, arithmetic, and FSMs into a technology-mapped gate-level netlist (`.vg`) targeting your loaded library, and runs equivalence verification.
- **Outputs & Logs:** `<design>_synth.vg`, `synthesis_tool.synthesis_log`, elaboration & lint reports.

### Stage 1: Scan Insertion (`set_context dft -scan`)
- **Phases Visible to User:**
  - **`SETUP>`:** Load netlist/libraries, define clocks (`add_clocks`), constraints, pre-existing scan segments, test logic options, and DRC handling.
  - **`ANALYSIS>`:** Run `check_design_rules` / `set_system_mode analysis` (model flattening + learning + `S`/`C`/`D`/`T`/`P`/`G` DRCs), inspect `report_scan_elements`, configure scan modes & chain families (`set_scan_insertion_options`, `add_scan_mode`, `create_scan_chain_family`), and preview/balance chains (`analyze_scan_chains`, `report_scan_chains`) **before** touching the netlist.
  - **`INSERTION>`:** Execute `insert_test_logic` — replaces non-scan flops with scan equivalents (`SDFF`), inserts testability fixes (ICG `TE` hookup, async set/reset & clock muxes, bidi/tristate `OE` gating, loop breaking, multi-clock/mixed-edge **lockup latches/flops**), and stitches scan chains.
- **Outputs:** Scan-inserted netlist (`.v`/`.vg`), `<design>.tcd`, `<base>.dofile` + `<base>.testproc` (`write_atpg_setup`), `<design>.scandef` (`write_scan_order`), post-DFT `.sdc`, and `tsdb_outdir/dft_inserted_designs/...`.
- **Reports & Logs:** `report_scan_elements`, `report_scan_chains`, `report_drc_rules`, `report_clocks`, `report_control_signals`, `report_loops`, `report_clock_gating`, and `// command:` session transcript logs.

### Stage 2: ATPG (`set_context patterns -scan`)
- **What it does:** Imports scan mode via `import_scan_mode` (or `.testproc` + `.dofile`), runs ATPG DRCs, generates & collapses **Stuck-At** and **Transition Delay (LOC & LOS)** fault lists (`add_nofaults` supported), runs **64-bit bit-parallel fault simulation** + random patterns + **PODEM/FAN deterministic ATPG** (including sequential depth & SDC exception masking), compacts patterns (`compress_patterns`), and fills X-bits (`set_atpg_fill`).
- **Outputs:**
  - **Test Patterns (`write_patterns`):** Self-checking **Verilog testbenches** (`-Verilog` `-parallel` and `-serial`), **STIL (`1999`/`2005`)**, **WGL**, **ASCII (`.pat`)**, **Binary**, and **PatDB (`.patdb`)**
  - **Fault List (`.faults` / `.faults.gz`)** & **Flattened Model (`.flat.gz`)** inside `tsdb_outdir/logic_test_cores/`
- **Reports & Logs:** `report_statistics` (Test Coverage %, Fault Coverage %, ATPG Effectiveness %, fault classes `DS`, `DI`, `DR`, `DF`, `PT`, `PU`, `AU.*`, `UC`, `UO`, `UU`, `TI`, `BL`, `RE`), `report_faults`, `report_aborted_faults`, `analyze_fault`, and ATPG session logs.

### Stage 3: Native Simulation, Waveforms & Mismatch Verification
- **What it does:** Uses Agent MAMA’s built-in **4-state event-driven Verilog simulator** (plus optional **IEEE 1497 SDF timing back-annotation**) to simulate **both**:
  - **Parallel Patterns (`-parallel`):** Fast capture/logic verification across all patterns.
  - **Serial Patterns (`-serial`):** Cycle-by-cycle shifting through `SI -> scan_chain -> SO` (Chain Test `0011...` + scan patterns) to catch shift races, lockup issues, clock skew, and shadow/copy cell behavior.
- **Built-in Monitors & Debug:** Clock period monitoring (1% margin), `SIM_PARALLEL_MONITOR` / `SIM_SHIFT_DEBUG` (pinpoints failing scan cell & shift cycle), VCD waveform emission, external pattern loading (`read_patterns` / `simulate_patterns`), and `analyze_simulation_mismatches`.
- **Outputs & Logs:** `simulator.compilation_log`, per-pattern pass/fail logs (`no error between simulated and expected patterns`), `.vcd` waveforms, failure/diagnosis reports.

---

## 4. Built-In Tessent Visualizer (All 13 Interactive Windows)

Agent MAMA includes a dockable desktop Visualizer (`open_visualizer`, `dark` / `light` / `high-contrast` themes) implementing every Tessent Visualizer pane:

1. **`instance_browser`** — Hierarchical design tree & clock/scan filters
2. **`library_browser`** — Loaded `.tcelllib`/`.lib` cells, pins & scan equivalents
3. **`drc_browser`** — Grouped DRC violations (`C1-1`, `T3-1`, `S3-1`, etc.) with one-click `analyze_drc_violation`
4. **`flat_schematic`** — Gate/primitive-level schematic with Manhattan routing, `gate_report` pin value overlays, trace forward/backward/to-target (`add_schematic_connections`), color highlights, and **DRC Callout Boxes**
5. **`hierarchical_schematic`** — Expandable module-level schematic
6. **`hdl_viewer`** — Syntax-highlighted Verilog/SV & `.do`/`.testproc`/`.tcd` editor with cross-probing and direct script execution
7. **`wave_generator`** — Native Canvas VCD Waveform Viewer + pattern vector inspector + mismatch jump markers
8. **`pin_data`** — Live attributes, constraints, clock domain & simulation values for selected pins
9. **`diagnosis_reports`** — Interactive DRC, Scan Chain, Fault Coverage & Mismatch Diagnosis tables
10. **`transcript`** — Live `SETUP>` / `ANALYSIS>` / `INSERTION>` Tessent shell synced bidirectionally with GUI actions
11. **`search_instances`** / 12. **`search_pins`** / 13. **`search_gate_pins`** — Instant glob/regex design search.

---

## 5. Multi-Agent Architecture & Extensible DFT Plugins

### Multi-Agent Team
- **Coordinator / Orchestrator Agent:** Tracks TSDB, active phase, and design type (RTL vs. netlist).
- **Design & Synthesis Agent:** Checks Verilog elaboration, detects clocks/resets/ICGs/bidis, runs native RTL synthesis.
- **Script Authoring Agent:** Writes editable `.do`, `constraints.do`, `.testproc`, and `.dft_spec` scripts tailored to your design.
- **DRC Resolver Agent:** Diagnoses DRC cones and proposes exact Tessent fixes.
- **ATPG & Simulation Debug Agent:** Tunes fault coverage, runs parallel & serial simulations, and pinpoints mismatch root causes.

*(Runs 100% deterministically offline out of the box, with optional LLM API integration.)*

### Modular DFT Plugins (Built Into `DftSpecification` & `TSDB`)
- **Wrapper Cells** (`analyze_wrapper_cells`, internal/external modes, core retargeting)
- **OCC** (Standard, Synchronous & Mini On-Chip Clock Controllers for at-speed capture)
- **EDT** (Embedded Deterministic Test compression & bypass)
- **IjtagNetwork** (IEEE 1687 SIBs, TAP, ICL extraction, PDL `iProc`/`iCall`/`iApply`)
- **BoundaryScan** (IEEE 1149.1/1149.6 cells, TAP, `.bsdl`)
- **LogicBist** (Test points, X-bounding, PRPG/MISR, Hybrid TK/LBIST)
- **MemoryBist + BISR** (Memory BIST/repair controller containers)
- **SSN** (Streaming Scan Network datapath/retargeting hooks)

---

## 6. Two Ways Engineers Use Agent MAMA

1. **Standalone Desktop App (`AgentMAMA.exe`):** Load any project, let the agents generate scripts (or write your own), inspect/edit in the HDL/Script Editor, step through `SETUP>` → `ANALYSIS>` → `INSERTION>`, resolve DRCs visually in the Schematic Viewer, run ATPG, run Parallel + Serial simulations, and inspect VCD waveforms.
2. **Standalone Batch / Shell CLI (`tessent.exe`):** Drop-in Tessent Shell workflow (`tessent.exe -shell -dofile run.do -logfile run.log`) for interactive terminal use or automated regression scripts.

---

## 7. Roadmap Reference

The step-by-step engineering roadmap (**12 Stages, 84 Phases, 108 Milestones**) is documented in [`IMPLEMENTATION_PLAN.md`](./IMPLEMENTATION_PLAN.md).
