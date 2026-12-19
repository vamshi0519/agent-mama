# Phase 68 Implementation Plan: IEEE 1497 SDF Parser & Back-Annotated Timing Simulation

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage J — Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70)
> **Phase:** Phase 68 — IEEE 1497 SDF Parser & Back-Annotated Timing Simulation
> **Milestones Covered:** `M086`
> **Status:** Completed
> **Primary Modules:** `agent_mama/sim/sdf_parser.py`, `agent_mama/sim/event_kernel.py`, `agent_mama/sim/simulator.py`, `agent_mama/sim/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase68_sdf_timing.py`

---

## 1. Goal & Scope

Implement an IEEE 1497 Standard Delay Format (`.sdf`) parser and back-annotated timing simulation flow inside `agent_mama/sim/`, extending `EventSimulationKernel` and `TestbenchSimulator` to model real instance/interconnect delays, clock skew, and `$setup`/`$hold` timing violations (**Milestone M086**):

1. **IEEE 1497 SDF Parser (`agent_mama/sim/sdf_parser.py`):**
   - Recursive S-expression tokenizer & AST parser (`parse_sdf_text`, `read_sdf_file`) supporting:
     - Header blocks: `(SDFVERSION ...)`, `(DESIGN ...)`, `(VENDOR ...)`, `(PROGRAM ...)`, `(TIMESCALE 1ns|100ps|10ps|1ps)` with exact unit conversion to integer picoseconds (`ps`).
     - `(CELL (CELLTYPE ...) (INSTANCE ...) ...)`: normalizes hierarchical `.` and `/` instance paths and wildcard `*` entries cleanly.
     - `(DELAY (ABSOLUTE ...) (INCREMENTAL ...))`: `(IOPATH in out rise_triplet [fall_triplet])` and `(INTERCONNECT src_pin dst_pin rise_triplet [fall_triplet])`.
     - `(TIMINGCHECK ...)`: `(SETUP data_spec clk_spec triplet)`, `(HOLD data_spec clk_spec triplet)`, `(RECOVERY ...)`, `(REMOVAL ...)`, `(WIDTH ...)`, parsing `(min:typ:max)`, `(min::max)`, and scalar `(val)` triplets cleanly (`SdfTriplet`).
   - Configurable corner selection (`"min" | "typ" | "max"`) cleanly resolving triplet values to integer picoseconds.
2. **Back-Annotated Delays, Per-Pin Skew & `$setup`/`$hold` Checks (`agent_mama/sim/event_kernel.py`):**
   - **Per-Node `IOPATH` Rise/Fall Delays (`prop_delay_ps`, `rise_delay_ps`, `fall_delay_ps`):** Annotates cell-level rising/falling propagation delays cleanly onto matching `SimNode` instances (`hier_instance`).
   - **Per-Input-Pin `INTERCONNECT` Delays (`pin_delays_ps` on `SimNode`):** Supports differential wire arrival delays per fanout input pin (`(node_id, input_idx) -> delay_ps`), modeling real clock-tree skew and fast/slow interconnect paths independently on shared nets.
   - **Sequential `$setup` / `$hold` Timing Checks (`TimingCheckSpec`, `TimingViolationRecord`):**
     - Tracks `last_input_change_ps` per input pin and `last_clk_edge_ps` per sequential `DFF`/`DLAT` node.
     - Enforces **`$setup`** (`clk_edge_ps - last_data_change_ps < setup_ps`) at active clock edges and **`$hold`** (`data_change_ps - last_clk_edge_ps < hold_ps`) on data transitions within the hold window.
     - On violation, records `TimingViolationRecord(kind="SETUP"|"HOLD", hier_instance, node_name, data_pin, clock_pin, observed_ps, limit_ps, time_ps)` on the kernel AND corrupts sequential state/output (`seq_state = "X"`, driving `output_net_id` to `"X"`), directly catching hold-time / clock-skew races (`M086`).
   - Expose `apply_sdf(kernel, sdf_file, *, corner="typ", enable_timing_checks=True) -> SdfAnnotationReport`.
3. **Runner & Shell Integration (`simulator.py`, `commands_atpg_sim.py`, `dispatcher.py`):**
   - Load and apply SDF files automatically inside `TestbenchSimulator.run_bundle` when configured in `SimulationOptions` (`sdf_file`, `sdf_corner`, `enable_timing_checks`) or passed via CLI/plusargs (`+SDF=<file>`, `+SDF_CORNER={min|typ|max}`).
   - Expose `SimulationResult.timing_violations` in `format_summary()`, `to_status_dictionary()`, and `report_simulation_logs`, failing simulation cleanly (`SIM-011`) when timing violations occur unless `-ignore_errors` / `fail_on_timing_violation=False`.
   - Implement shell commands matching `commands_kb.json`: `read_sdf`, `report_sdf`, `delete_sdf`, `set_sdf_options`, `get_sdf_options`, `report_timing_violations`, plus `-sdf` / `-sdf_corner` switches on `run_testbench_simulations`.

> **Layering Constraint:** `agent_mama/sim/sdf_parser.py` is **Layer 2** (`agent_mama/sim/`): imports only Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `agent_mama.sim` (`event_kernel`). Never import `atpg`, `dft`, `shell`, `agents`, or `ui`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement IEEE 1497 SDF Parser & AST (`agent_mama/sim/sdf_parser.py`)
1. Define dataclasses:
   - `SdfTriplet(min_val, typ_val, max_val)` with `.select(corner)` and `.to_ps(timescale_ps)`.
   - `SdfIoPathDelay`, `SdfInterconnectDelay`, `SdfTimingCheck`, `SdfCell`, `SdfFile`, `TimingViolationRecord`, `SdfAnnotationReport`.
2. Implement parenthesis-aware S-expression parser `parse_sdf_text(text, *, filename="<sdf>") -> SdfFile` and `read_sdf_file(path) -> SdfFile`:
   - Parses header (`SDFVERSION`, `DESIGN`, `TIMESCALE` `1ns`/`100ps`/`10ps`/`1ps`), `CELL` blocks (`INSTANCE`, `DELAY`/`ABSOLUTE`/`INCREMENTAL`/`IOPATH`/`INTERCONNECT`, `TIMINGCHECK`/`SETUP`/`HOLD`/`RECOVERY`/`REMOVAL`/`WIDTH`), edge modifiers (`(posedge ...)`, `(negedge ...)`), and triplets cleanly, raising `SimulationError` (`SIM-020`) on malformed SDF syntax.
3. Implement `apply_sdf(kernel, sdf_file, *, corner="typ", enable_timing_checks=True) -> SdfAnnotationReport`.

### Step 2: Extend `EventSimulationKernel` for Rise/Fall, Pin `INTERCONNECT` & `$setup`/`$hold` (`agent_mama/sim/event_kernel.py`)
1. Add per-edge propagation delay support (`rise_delay_ps`, `fall_delay_ps`), per-input-pin interconnect delays (`pin_delays_ps`, pin shadow arrival tracking with internal `(node_id, pin_idx)` arrival queue events), `$setup` / `$hold` timing-check specs (`setup_ps`, `hold_ps`), `timing_violations: list[TimingViolationRecord]`, and `X`-corruption on timing violations cleanly (all defaulting cleanly when zero SDF is loaded so existing Phases 65–67 have 0 regression!).
2. Keep `EventSimulationKernel.initialize()` resetting `timing_violations` and pin shadow arrival timestamps cleanly.

### Step 3: Integrate SDF Annotation into `TestbenchSimulator`, Exports & Shell Commands
1. Add `sdf_file`, `sdf_corner`, `enable_timing_checks`, `fail_on_timing_violation` to `SimulationOptions` and `SimulationPlusargs` (`+SDF`, `+SDF_CORNER`), call `apply_sdf(...)` inside `TestbenchSimulator.run_bundle`, and record `timing_violations` in `SimulationResult` & `to_status_dictionary()`.
2. Export `SdfFile`, `SdfCell`, `SdfTriplet`, `TimingViolationRecord`, `SdfAnnotationReport`, `parse_sdf_text`, `read_sdf_file`, `apply_sdf` from `agent_mama/sim/__init__.py`.
3. Wire `read_sdf`, `report_sdf`, `delete_sdf`, `set_sdf_options`, `get_sdf_options`, `report_timing_violations`, and `-sdf`/`-sdf_corner` on `run_testbench_simulations` in `commands_atpg_sim.py` & `dispatcher.py`.

### Step 4: Write Phase 68 & M086 Verification Suite (`tests/test_phase68_sdf_timing.py`)
1. **SDF Parser Unit Tests:** Test `SDFVERSION`, `TIMESCALE` scaling (`1ns`, `100ps`, `1ps`), `min`/`typ`/`max` triplets, `IOPATH`, `INTERCONNECT`, `SETUP`, `HOLD`, and error handling on invalid SDF syntax.
2. **Milestone M086 Hold-Time / Clock-Skew Lockup Race Scenario:**
   - Build a 2-clock-domain scan chain (`clkA` driving `u_f0`, `clkB` / skewed `clk` driving `u_f1`) **WITHOUT a lockup latch** (`u_f0.Q -> u_f1.SI`).
   - Annotate realistic SDF with fast `u_f0` clk-to-Q (`IOPATH CK Q (15)`), zero/fast interconnect (`10ps`), delayed `u_f1/CK` (`INTERCONNECT` skew or `HOLD (posedge CK) SI (80)` > path delay `25ps`!).
   - Run SDF-annotated serial simulation (`run_testbench_simulations -sdf ...`): verify **hold-time violation + `X`-corruption on `u_f1` is caught immediately (`TimingViolationRecord(kind="HOLD")` + simulation `FAILED`)**!
   - Then insert a negative-edge **lockup latch (`GEN_DLAT` with `clock_polarity=-1`, `G=clkA`)** between `u_f0.Q` and `u_f1.SI` (matching Stage G Phase 48 scan insertion!) -> re-run the exact same SDF-annotated serial simulation and confirm **0 `$setup`/`$hold` timing violations and 100% PASS** (`"no error between simulated and expected patterns"`)!
3. **Architecture & Full Suite Check:** Run `test_phase68*.py`, `test_phase01*.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/sim/sdf_parser.py` (new — IEEE 1497 `.sdf` parser, triplet/timescale resolution, `apply_sdf`)
- `agent_mama/sim/event_kernel.py` (rise/fall `IOPATH`, per-input-pin `INTERCONNECT` arrival delays, `$setup`/`$hold` enforcement + X-corruption)
- `agent_mama/sim/simulator.py` (SDF loading in `TestbenchSimulator`, `timing_violations` in `SimulationResult`)
- `agent_mama/sim/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`read_sdf`, `report_sdf`, `delete_sdf`, `*_sdf_options`, `report_timing_violations`, `-sdf`)
- `agent_mama/shell/dispatcher.py` (SDF switches, state & handler bindings)
- `tests/test_phase68_sdf_timing.py` (new — M086 SDF parser + lockup hold-time/skew test suite)
