# Phase 81 Implementation Plan: Multi-Agent Automation System (Design, Script, DRC, ATPG & Sim Agents)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 81 — Multi-Agent Automation System (Design, Script, DRC, ATPG & Sim Agents)
> **Milestones Covered:** `M103`
> **Status:** Completed (Verified against Phase 81 & M103 test suite)
> **Primary Modules:** `agent_mama/agents/orchestrator.py`, `agent_mama/agents/design_synth_agent.py`, `agent_mama/agents/script_author_agent.py`, `agent_mama/agents/drc_resolver_agent.py`, `agent_mama/agents/atpg_sim_agent.py`, `agent_mama/agents/__init__.py`, `tests/test_phase81_multi_agent.py`

---

## 1. Goal & Scope

Build the **Layer-4 5-Agent Autonomous DFT Engineering Brain** in `agent_mama/agents/` that operates **100% offline deterministically** (with an optional pluggable `LLMProviderConfig` for natural-language DFT guidance), turning *any* unseen RTL or gate-level Verilog design + cell library into verified scan-inserted netlists, editable `.do` / `constraints.do` / `.testproc` / `.dft_spec` scripts, ATPG patterns, and passing Parallel + Serial simulations (**Milestone M103**):

1. **Design & Synth Agent (`agent_mama/agents/design_synth_agent.py`):**
   - Inspects `.v` / `.sv` inputs, cell libraries (`.tcelllib` / `.lib` / `.v`), and loaded `DesignIR` via `TessentShellRuntime` (strictly generic graph analysis — zero project-specific hardcoding):
     - Determines abstraction level (`RTL` / `MIXED` vs `GATE`) using `ModuleDef.abstraction`, `rtl_summary`, and sequential/combinational cell usage.
     - Automatically drives native RTL synthesis (`run_synthesis`) when RTL/behavioral constructs are detected and writes synthesis summary diagnostics.
     - Discovers primary **clocks** (top-level ports driving `DFF`/`SDFF`/`DLAT`/`ICG` clock pins or named `clk`/`clock`/`tck` and tracing through clock buffers/muxes/ICGs), **async set/reset signals** (ports driving flop async `RN`/`SN`/`CLR`/`PRE`/`RST` pins with active polarity detection), **ICG cells** (`CellRole.ICG` + clock-gating enable pins), **bidirectional/tri-state IOs** (`PinDirection.INOUT` / `CellRole.TRISTATE`), and **RAM/blackbox boundaries**.
     - Produces structured `DesignAuditReport` (clocks + polarities, async resets + off-states, ICG cells, bidi ports, test-clock/scan candidates, sequential & combinational counts).

2. **Script Authoring Agent (`agent_mama/agents/script_author_agent.py`):**
   - Given any `DesignAuditReport` + loaded `DesignIR`, dynamically authors **clean, well-commented, user-editable** scripts into a caller-specified workspace directory:
     1. **`constraints.do`**: `add_clocks`, `add_async_reset_signals`, `set_clock_gating` / `add_clock_gating_cells` (when ICGs exist), `add_pin_constraints` (when bidi/test-enable control is present).
     2. **`.dft_spec`** (`create_dft_specification` / structured DFT specification): scan chains, scan enable (`scan_en` / auto-created DFT port), lockup strategy for multi-clock / mixed-edge designs, and wrapper/EDT defaults.
     3. **`<top>.testproc`** (`ProcfileManager` / `.testproc`): timeplate (`period 100ns`, clock pulse waveform, `force_pi`, `measure_po`), `load_unload`, `shift`, and `capture` procedures matching exact discovered clocks & reset off-states.
     4. **`insert_and_atpg.do`** (main flow `.do`): commented, modular end-to-end Tessent shell script covering Setup (`set_context dft -scan`, `read_cell_library`, `read_verilog`, `set_current_design`, `dofile constraints.do`), DRC Analysis (`set_system_mode analysis`, `check_design_rules`), Scan Insertion (`set_system_mode insertion`, `insert_test_logic`, `verify_scan_chains`, `write_design`, `write_atpg_setup`), and ATPG + Simulation (`set_context patterns -scan`, `add_faults -all`, `create_patterns`, `write_testbench`, `run_testbench_simulations -parallel` & `-serial`).
   - Scripts remain human-readable text artifacts (`AuthoredScriptsBundle`) on disk so users can inspect, edit, or re-run individual stages.

3. **DRC Resolver Agent (`agent_mama/agents/drc_resolver_agent.py`):**
   - Executes `check_design_rules` cleanly, inspects active `DrcViolation` records across families (`C` Clocks, `S` Scan chains, `T` Testability/tristate, `D` Design, `E` EDT, `P` Pattern/procfile, `W` Warning/Waivable), consults `DrcKnowledgeBase` (`remediation` & `overridable` metadata) and `analyze_drc_violation`, and produces actionable resolution plans (`DrcFixSuggestion`) + executes safe deterministic fixes in SETUP/ANALYSIS:
     - **Family `C` (Clocks/Resets):** infers missing `add_clocks 0 <port>` or `add_async_reset_signals <off_state> <port>` for uncontrolled clock/reset pins and re-runs `check_design_rules`.
     - **Family `S` (Scan chains/lockups/edge):** enables lockup insertion / configures scan chain clocks/enables or reports exact mixed-edge chain fix.
     - **Family `T` / `D` (Tristate/Latches/Comb loops):** adds test-logic loop breaking / tristate bus enable constraints or sets `set_dft_specification_requirements`.
     - **Family `P` / `E` / `W`:** repairs procedure timing / warns & documents repeatable `set_drc_handling` overrides only where `DrcRuleSpec.overridable` permits and safe.

4. **ATPG & Sim Debug Agent (`agent_mama/agents/atpg_sim_agent.py`):**
   - Configures fault models (`set_fault_type stuck` / optional `transition`), populates faults (`add_faults -all`), generates patterns (`create_patterns`), and inspects `report_statistics` (`test_coverage`, `AU`, `UC`, `UO`, `DS`).
   - Runs progressive coverage optimization heuristics if `AU`/`UC`/`UO` remain non-zero (e.g., sequential depth adjustment, extra capture cycles, clock-enable/ICG test-control audit, second-pass ATPG).
   - Writes Verilog testbench (`write_testbench`) + runs both **Parallel** and **Serial** simulations (`run_testbench_simulations -parallel` and `-serial` or `simulate_patterns`), checks `MonitorReport` Clock Monitor status, and runs `diagnose_failures` / `analyze_simulation_mismatches` if any mismatches appear.

5. **Multi-Agent Coordinator & Optional Pluggable LLM Hook (`agent_mama/agents/orchestrator.py`):**
   - Coordinates shared `AgentContext` & blackboard trace across the 4 specialist agents in deterministic execution phases (`Audit & Synth -> Script Authoring -> Setup & DRC Resolution Loop -> Scan Insertion & Verification -> ATPG & Coverage Optimization -> Parallel & Serial Simulation Verification`).
   - Supports **100% offline deterministic mode** (`LLMProviderConfig(provider="deterministic")`) as default, plus optional pluggable provider configuration (`provider="openai_compatible" | "anthropic" | "gemini"`, `endpoint`, `api_key_env`, `model`) using pure-stdlib `urllib.request` ONLY when explicitly enabled for optional natural-language summaries/explanations, never failing or requiring network in normal/default operation.
   - Records structured `AgentRunReport` (`steps`, `audit`, `scripts`, `drc_resolutions`, `atpg_metrics`, `parallel_sim`, `serial_sim`, `advisories`, `success`) suitable for both CLI scripts and future Stage L UI/packaging inspection.

> **Layering Constraint:** `agent_mama/agents/` is strictly **Layer 4**: it may import Layers 0–3 (`errors`, `knowledge`, `core`, `dft`, `atpg`, `sim`, `shell`) and Python stdlib only. It must **NEVER** import Layer 5 (`agent_mama.ui`, `agent_mama.cli`), verified by `tests/test_phase01_architecture.py`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Design & Synth Agent (`agent_mama/agents/design_synth_agent.py`)
1. Implement `DesignAuditReport`, `ClockCandidate`, `ResetCandidate`, and `DesignSynthAgent`:
   - `load_and_audit(runtime, *, verilog_files, cell_libraries, top_module, output_dir)` handling both RTL (`run_synthesis` auto-trigger) and gate-level netlists.
   - Topology tracer inspecting `ModuleDef` & `FlatModel` (if built) / `CellLibraryRegistry` to detect clock nets/ports, async set/reset nets/polarity, `ICG` cells, `INOUT`/tristate ports, and RAM instances cleanly with zero hardcoded cell or net names required for unknown designs.

### Step 2: Implement Script Authoring Agent (`agent_mama/agents/script_author_agent.py`)
1. Implement `AuthoredScriptsBundle` and `ScriptAuthorAgent`:
   - Dynamically generate clean, commented `constraints.do`, `<top>.dft_spec`, `<top>.testproc`, and `run_dft.do` tailored to `DesignAuditReport`, writing them cleanly to disk and returning in-memory previews so users/tests can inspect, edit, and run them via `dofile`.

### Step 3: Implement DRC Resolver Agent (`agent_mama/agents/drc_resolver_agent.py`)
1. Implement `DrcFixAction`, `DrcResolutionReport`, and `DrcResolverAgent`:
   - Classify violations by `C`/`S`/`T`/`D`/`E`/`P`/`W` family using `DrcKnowledgeBase`, inspect `analyze_drc_violation` cones when available, emit precise remediations, apply safe automated clock/reset/lockup/test-enable setup fixes across bounded retry iterations (`max_iterations=3`), and verify zero unwaived Error violations remain.

### Step 4: Implement ATPG & Sim Debug Agent (`agent_mama/agents/atpg_sim_agent.py`)
1. Implement `AtpgCoverageSummary`, `SimVerificationSummary`, and `AtpgSimAgent`:
   - Drive `add_faults -all` -> `create_patterns` -> inspect `report_statistics` (`DS`/`AU`/`UC`/`UO`/coverage) and apply targeted retry passes when coverage bottlenecks (`AU`/`UC`/`UO`) are observed.
   - Drive `write_patterns` + `write_testbench` + **Parallel & Serial simulations** (`simulate_patterns` / `run_testbench_simulations`), verify zero mismatches and Clock Monitor pass, and invoke `analyze_simulation_mismatches` + `diagnose_failures` on any discrepancy.

### Step 5: Implement Coordinator & Pluggable LLM Config (`agent_mama/agents/orchestrator.py`, `agent_mama/agents/__init__.py`)
1. Implement `LLMProviderConfig`, `AgentStepLog`, `AutonomousDftResult`, and `MultiAgentOrchestrator`:
   - Orchestrate the full autonomous pipeline (`run_autonomous_flow(...)`) given arbitrary unseen RTL or netlist `.v` + cell library + output directory.
   - Export all public agent classes cleanly in `agent_mama/agents/__init__.py`.

### Step 6: Phase 81 & Milestone M103 Verification (`tests/test_phase81_multi_agent.py`)
1. Construct multiple **unseen, distinct synthetic designs** (pure RTL behavioral Verilog + gate-level multi-clock/reset/ICG netlists + cell library):
   - Verify **Design & Synth Agent** auto-detects RTL vs Gate, synthesizes RTL automatically, and detects clocks/resets/ICGs/bidis cleanly.
   - Verify **Script Authoring Agent** writes valid, commented `constraints.do`, `.dft_spec`, `.testproc`, and `.do` files that execute cleanly via `dofile`.
   - Verify **DRC Resolver Agent** detects an intentionally missing clock/reset constraint (`C` violation), applies exact Tessent fix automatically, and clears DRC errors.
   - Verify **ATPG & Sim Debug Agent** + **Coordinator** complete scan insertion (`insert_test_logic`), fault grading & pattern generation (`create_patterns`), and **Parallel + Serial simulations** with 0 mismatches (**Milestone M103**), plus confirm optional `LLMProviderConfig` offline default and clean Layer-4 import boundaries (`test_phase01_architecture.py`).

---

## 3. Target Files
- `agent_mama/agents/design_synth_agent.py` (new — elaboration audit, clock/reset/ICG/bidi discovery, auto-RTL synthesis)
- `agent_mama/agents/script_author_agent.py` (new — editable `.do`, `constraints.do`, `.testproc`, `.dft_spec` generator)
- `agent_mama/agents/drc_resolver_agent.py` (new — `C`/`S`/`T`/`D`/`E`/`P`/`W` DRC remediation & automated repair)
- `agent_mama/agents/atpg_sim_agent.py` (new — ATPG coverage optimization + Parallel/Serial simulation & mismatch diagnosis)
- `agent_mama/agents/orchestrator.py` (new — Coordinator + blackboard trace + optional `LLMProviderConfig`)
- `agent_mama/agents/__init__.py` (update — public Layer-4 exports)
- `tests/test_phase81_multi_agent.py` (new — Phase 81 & Milestone M103 autonomous flow suite)
