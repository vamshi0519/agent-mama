# Phase 63 Implementation Plan: `PatternsSpecification` & Multi-Step Pattern Flow

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage I — Pattern Format Writers & Round-Trip Parsers (Phases 59–64)
> **Phase:** Phase 63 — `PatternsSpecification` & Multi-Step Pattern Flow
> **Milestones Covered:** `M079`
> **Status:** Completed
> **Primary Modules:** `agent_mama/core/patterns_spec.py`, `agent_mama/core/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Tessent's declarative **`PatternsSpecification` DOM & Multi-Step Pattern Orchestration Flow** (**Milestone M079**), bridging Configuration Data (Phase 29), TSDB `patterns/` storage (Phase 27), ATPG (Stage H), and multi-format testbench/pattern writers (Phases 59–62):
1. **Declarative `PatternsSpecification` DOM (`agent_mama/core/patterns_spec.py`):**
   - Implement strongly-typed Configuration DOM models:
     - `SdfInfo` (`min_sdf`, `max_sdf`, `typ_sdf`, `sdf_scope`, `delay_mode`, `to_dict`/`from_dict`)
     - `SimulationOptions` (`generate_verilog_testbench`, `parallel`, `serial`, `max_loads`, `extra_formats` [`stil`/`wgl`/`ascii`/`patdb`], `run_simulation`, `sdf_info`)
     - `AdvancedOptions` (`abort_limit`, `compression`, `x_fill`, `n_detect`, `skewed_load`, `hold_pi`, `sequential_depth`, `transparent_latches`, `random_patterns`)
     - `TestStep` (`step_id`, `name`, `fault_type`, `scan_mode`, `pattern_type`, `pattern_count`, `skewed_load`, `advanced_options`)
     - `Patterns` (`patterns_id`, `fault_type`, `scan_mode`, `test_steps`, `simulation_options`, `advanced_options`)
     - `PatternsSpecification` (`spec_id`, `design_name`, `design_id`, `patterns_id`, `patterns`, `simulation_options`, `advanced_options`)
   - Bi-directional conversion with Phase 29's `ConfigNode` (`config_engine.py`) so specifications authored either via `create_patterns_specification` OR `read_config_data` / `set_config_value` parse identically into `PatternsSpecification`!
2. **Validation (`check_patterns_specification`), Reporting (`report_patterns_specification`) & Deletion (`delete_patterns_specification`):**
   - Validate non-empty `Patterns` / `TestStep` sequences, valid fault models (`stuck`/`transition`/`iddq`), valid `scan_mode` references, and valid `SdfInfo` paths/options.
   - Render structured Tessent config/summary output for `report_patterns_specification`.
3. **Multi-Step Execution (`process_patterns_specification`) & TSDB `patterns/` Output (`simulation.data_dictionary`):**
   - Layer 1 (`patterns_spec.py`) provides `PatternsSpecManager` + `SimulationDataDictionary` writer persisting:
     - `<tsdb_outdir>/patterns/<design>_<design_id>.patterns_spec_<pid>` (declarative specification JSON/Config metadata)
     - `<tsdb_outdir>/patterns/<design>_<design_id>.patterns_<pid>/simulation.data_dictionary` (complete testbench, clock, SDF, test-step, chain, and generated pattern-file dictionary ready for Stage J simulation!)
     - Emitted pattern/testbench collateral inside `<tsdb_outdir>/patterns/<design>_<design_id>.patterns_<pid>/` (parallel/serial `.v` + `.vec`/`.cfg`/`.name`, optional `.stil`, `.wgl`, `.pat`, `.patdb`).
   - Layer 3 (`commands_atpg_sim.py` / `dispatcher.py`) drives each `Patterns` & `TestStep` entry automatically: configures engine fault model / LOC-LOS / compaction / X-fill options, runs `AtpgEngine` pattern generation (accumulating multi-step patterns with merged `PatternSet` + step provenance), invokes selected Phases 59–62 writers (`write_verilog_testbench`, `write_stil_patterns`, `write_wgl_patterns`, `write_ascii_patterns`, `write_patdb_patterns`), and writes `simulation.data_dictionary` into TSDB `patterns/`!

> **Strict Layering Constraint (`test_phase01_architecture.py`):** `agent_mama/core/patterns_spec.py` is **Layer 1** (`agent_mama/core/`): must NEVER import `agent_mama.atpg`, `agent_mama.dft`, `agent_mama.sim`, or `agent_mama.shell`. Step-execution orchestration uses a dependency-injected callback / runner protocol invoked from Layer 3 (`agent_mama/shell/commands_atpg_sim.py`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Declarative `PatternsSpecification` DOM & `simulation.data_dictionary` Builder (`agent_mama/core/patterns_spec.py`, `agent_mama/core/__init__.py`)
1. Implement `SdfInfo`, `SimulationOptions`, `AdvancedOptions`, `TestStep`, `Patterns`, `PatternsSpecification`, `PatternsStepExecutionResult`, `PatternsSpecExecutionReport`, and `PatternsSpecManager` in `agent_mama/core/patterns_spec.py`:
   - `to_config_node()` / `from_config_node(node: ConfigNode)` so `PatternsSpecification` round-trips cleanly with Phase 29's `ConfigManager` (`read_config_data`, `get_config_value`, `set_config_value`, `report_config_data`).
   - `create_default_specification(design, *, scan_modes, design_id, pattern_id, fault_type, serial, parallel, extra_formats, ...)` building a ready-to-run specification tree (supporting single-step or multi-step Stuck-At + Transition flows).
   - `check_specification(spec, *, design, scan_modes)` returning diagnostics / raising `ConstraintError` on invalid step definitions.
   - `build_simulation_data_dictionary(spec, *, step_results, design, scan_modes, test_proc, clock_periods, generated_files)` creating the rich `simulation.data_dictionary` payload written to TSDB `patterns/<design>_<design_id>.patterns_<pid>/simulation.data_dictionary`.
2. Export `PatternsSpecification`, `Patterns`, `SimulationOptions`, `AdvancedOptions`, `TestStep`, `SdfInfo`, `PatternsSpecManager`, `PatternsStepExecutionResult`, and `PatternsSpecExecutionReport` from `agent_mama/core/__init__.py`.

### Step 2: Shell Commands & Multi-Step Executor Wiring (`agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`)
1. Initialize `self.patterns_spec = PatternsSpecManager()` on `CommandDispatcher.__init__` (`dispatcher.py`).
2. Add/update command switch definitions and handlers in `dispatcher.py`:
   - `create_patterns_specification` (`-design_id`, `-pattern_id`, `-fault_type`, `-scan_mode`, `-parallel`, `-serial`, `-stil`, `-wgl`, `-ascii`, `-patdb`, `-skewed_load`, `-inline`, `-replace`)
   - `process_patterns_specification` (`-pattern_id`, `-replace`, `-ignore_errors`)
   - `report_patterns_specification` (`-pattern_id`)
   - `check_patterns_specification` (`-pattern_id`)
   - `delete_patterns_specification` (`-pattern_id`, `-all`)
   - Keep `report_patterns_specification` / `check_patterns_specification` / `delete_patterns_specification` usable cleanly across modes (`setup`/`analysis`/`insertion`).
3. Implement `execute_create_patterns_specification`, `execute_process_patterns_specification`, `execute_report_patterns_specification`, `execute_check_patterns_specification`, and `execute_delete_patterns_specification` in `agent_mama/shell/commands_atpg_sim.py`:
   - Also auto-sync with `dispatcher.config.root` when a user defines `PatternsSpecification(...) { ... }` via `read_config_data`!
   - During `execute_process_patterns_specification`:
     - Resolves target `PatternsSpecification` (from `patterns_spec` or active `dispatcher.config.root`), creates/cleans `<tsdb_outdir>/patterns/<design>_<id>.patterns_<pid>/` directory, iterates over every `Patterns` and `TestStep` (e.g., Step 1 `stuck`, Step 2 `transition` `LOC`/`LOS`), temporarily configures `fault_manager` / `atpg_engine` options, runs `create_faults` + `run_auto_atpg` (plus compaction/fill), generates parallel & serial Verilog testbenches (and optional STIL/WGL/ASCII/PatDB files) named cleanly by `<pid>_step_<k>` inside the TSDB `patterns/` folder, records step coverage + generated file manifests, and writes `simulation.data_dictionary`, `.tsdb_info`, `patterns.json`, and `<stem>.patterns_spec_<pid>`!

### Step 3: Verification (`tests/test_phase63_patterns_spec.py`) & Regression Checks
1. **Declarative Config DOM & Validation (`M079`):**
   - Test creating `PatternsSpecification` both via `create_patterns_specification` and via `read_config_data` (with nested `Patterns`, `TestStep` for `stuck` + `transition`, `SimulationOptions` with `SdfInfo`, and `AdvancedOptions`), verifying `report_patterns_specification`, `check_patterns_specification`, and `delete_patterns_specification`.
2. **Automated Multi-Step Pattern & Testbench Generation (`M079`):**
   - Run full scan insertion on a sequential DUT -> `create_patterns_specification` (multi-step: Step 0 Stuck-At, Step 1 Transition LOC/LOS; emitting parallel + serial Verilog testbenches + STIL + `.patdb`) -> `process_patterns_specification`.
   - Assert TSDB `patterns/<design>_<id>.patterns_<pid>/simulation.data_dictionary` and `<design>_<id>.patterns_spec_<pid>` exist and contain exact test-step coverage metrics, `SdfInfo`, clock timing, scan chain metadata, and generated `.v` / `.vec` / `.cfg` / `.stil` / `.patdb` file paths (all verified present on disk!).
3. **Full Regression:**
   - Re-verify `test_phase01_architecture.py` (confirming zero Layer 1 -> Layer 2 imports), `test_phase27_tsdb.py`, `test_phase29_config_engine.py`, Phases 59–62 tests, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/core/patterns_spec.py` (new — `PatternsSpecification`, `Patterns`, `SimulationOptions`, `AdvancedOptions`, `TestStep`, `SdfInfo`, `PatternsSpecManager`)
- `agent_mama/core/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`execute_*_patterns_specification` helpers)
- `agent_mama/shell/dispatcher.py` (`create_patterns_specification`, `process_patterns_specification`, `report_patterns_specification`, `check_patterns_specification`, `delete_patterns_specification` wiring)
- `tests/test_phase63_patterns_spec.py` (new — M079 test suite)
