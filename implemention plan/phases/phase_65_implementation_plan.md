# Phase 65 Implementation Plan: Native 4-State Event-Driven Verilog Kernel

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage J — Native Event-Driven Simulator, SDF Timing & Mismatch Debug (Phases 65–70)
> **Phase:** Phase 65 — Native 4-State Event-Driven Verilog Kernel
> **Milestones Covered:** `M083`
> **Status:** Completed
> **Primary Modules:** `agent_mama/sim/event_kernel.py`, `agent_mama/sim/__init__.py`, `tests/test_phase65_event_kernel.py`

---

## 1. Goal & Scope

Build a standalone, deterministic, `heapq`-driven **4-state (`0`, `1`, `X`, `Z`) event-driven simulation kernel** in `agent_mama/sim/event_kernel.py` capable of simulating arbitrary hierarchical/flattened gate-level netlists and parsed Verilog/Tessent/Liberty cell models with **zero external simulators** (**Milestone M083**):

1. **4-State Logic Algebra & Multi-Driver Bus Resolution:**
   - Canonical `Logic4` enum/values (`ZERO = "0"`, `ONE = "1"`, `X = "X"`, `Z = "Z"`) with exact IEEE 1364 4-state truth tables for combinational gates (`AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TIE0`, `TIE1`, `TIEX`), controlled X-propagation (e.g., `0 & X == 0`, `1 | X == 1`, `MUX(sel=X, a=v, b=v) == v`), and tri-state drivers (`TSD`/`BUFIF`/`NOTIF`).
   - IEEE 1364 **multi-driver net resolution** (`resolve_net_value(drivers)`): resolves multiple active drivers cleanly (`Z` is high-impedance; opposing `0`/`1` resolve to `X`; uniform `0`/`0` -> `0`, `1`/`1` -> `1`; any active `X` dominates over `0`/`1`), plus **`BUS` / `ZHOLD` keeper semantics** (holds prior driven `0`/`1` state when all active drivers transition to `Z`, resolving conflicts to `X`).
2. **`heapq` Discrete-Event Time Wheel (`EventSimulationKernel`):**
   - Priority queue ordered deterministically by `(time_ps, delta_cycle, seq_id)` supporting zero-delay delta evaluations and picosecond-scale timed scheduling cleanly.
   - **Inertial vs. Transport Delay Modes (`DelayMode.INERTIAL` | `DelayMode.TRANSPORT`):**
     - *Inertial (default gate propagation):* Pending scheduled transitions earlier or inconsistent with a newly driven output shorter than the gate's propagation delay are cancelled (glitch/pulse rejection), matching standard Verilog gate delay semantics.
     - *Transport (wire/interconnect propagation):* Preserves all scheduled edge transitions in order without pulse cancellation.
   - Re-usable **value-change watcher callbacks** (`add_watcher(signal, callback)` / `remove_watcher`) and **back-annotation delay mutators** (`set_instance_delay`, `set_net_delay`) so downstream Stage J phases (Phase 66 Testbench Runner, Phase 67 Monitors, Phase 68 SDF Timing, Phase 69 VCD Writer, Phase 70 Mismatch Analyzer) plug cleanly into the kernel without refactoring core internals.
3. **Sequential Primitives & Cell Model Evaluation:**
   - **Edge-triggered Flip-Flops (`DFF`, `SDFF`):** Positive/negative clock edge detection (`(prev in ("0", "X", "Z") and new == "1")` etc., with `X`-edge ambiguity checks), priority async preset (`set_val`) and async clear (`reset_val`), scan-enable muxing (`SE`, `SI`) for scan cells (`CellDef.role` / `CellDef.primitives` / `CellDef.pins`), and initial `X` (or configurable init `'0'/'1'/'X'`) state on power-up.
   - **Level-Sensitive Latches (`DLAT`) & Memory Arrays (`RAM`):** Transparent when enable active (`1`/`0`), hold on inactive, `X`-mix on uncertain enable vs. mismatched data, and synchronous/asynchronous `RAM` read/write array modeling.
   - **Verilog Cell & Design Compilation (`compile_design` / `compile_flat_model`):**
     - `compile_design(design: DesignIR, *, cell_registry: CellLibraryRegistry | None = None, top_module: str | None = None, default_gate_delay_ps: int = 10)` walks hierarchical `ModuleDef` -> `Instance` -> `Net` graphs, lowers/evaluates `CellDef` primitives (`verilog_cell_parser`, `tcelllib_parser`, `liberty_parser`, or `builtin_stdcell`), and preserves hierarchical net/pin paths (`u_top/u_sub/net`), multi-driver shared nets, bidirectional/tristate ports, and default timing arcs.
     - `compile_flat_model(flat_model: FlatModel, *, default_gate_delay_ps: int = 10)` compiles a flattened ATPG/DRC `FlatModel` directly for fast cross-verification against ATPG vectors and Phase 66/70 diagnosis.
4. **Procedural Stimulus & Testbench Primitives (`force`, `release`, `pulse`, `measure`, `wait`):**
   - `force(target, value)` / `release(target)`: Immediately overrides a net/pin to `0`/`1`/`X`/`Z`, suppresses normal driver writes while forced, and restores exact multi-driver resolved value + re-evaluates fanout on `release`.
   - `schedule_transition(target, value, delay_ps, *, transport=False)` & `pulse(target, initial_val, pulse_val, final_val, delay_ps, width_ps)`: Drives clean multi-edge clock, scan-enable, and reset waveforms.
   - `measure(target)` / `expect(target, expected)` (supporting `0`/`1`/`X`/`Z`/`H`/`L` strobe conventions and mismatch diagnostics recording failing signal + timestamp + actual vs. expected).
   - `wait_until(predicate, timeout_ps)` / `wait_cycles(clock_net, count, *, edge="posedge", timeout_ps=...)` / `advance(duration_ps)` / `run_until(target_time_ps)` for deterministic procedural stepping.

> **Layering Constraint:** `agent_mama/sim/` is strictly **Layer 2** (`PACKAGE_LAYERS` validated in `tests/test_phase01_architecture.py`). `agent_mama/sim/event_kernel.py` may depend **only** on Python stdlib (`heapq`, `dataclasses`, `enum`, `typing`, etc.), Layer 0 (`agent_mama.errors`), and Layer 1 (`agent_mama.core`). It MUST NOT import sibling Layer 2 packages (`dft`, `atpg`) or Layer 3+ (`shell`, `agents`, `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Core 4-State Data Types, Truth Tables & Bus Resolution (`agent_mama/sim/event_kernel.py`)
1. Define 4-state types & exceptions:
   - `Logic4` enum/literals (`"0"`, `"1"`, `"X"`, `"Z"`), bit-vector normalization/conversion helpers (`normalize_logic4`, `format_logic_vector`, `match_strobe`), and `DelayMode` (`INERTIAL`, `TRANSPORT`).
   - Exact IEEE 1364 combinational truth tables (`eval_gate_4state(gate_type, inputs, *, tri_mode=...)`) covering `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `TIE0`, `TIE1`, `TIEX`.
   - Multi-driver net resolver `resolve_drivers(driver_values, *, keeper_prev=None, is_bus_holder=False)` supporting `0`/`1`/`X`/`Z` wired resolution and `BUS`/`ZHOLD` state retention.

### Step 2: Implement the `heapq` Event Wheel, Procedural Stimulus & Sequential Evaluation (`agent_mama/sim/event_kernel.py`)
1. Implement `SimEvent`, `SimNet`, `SimNode`, `SimCircuit`, and `EventSimulationKernel`:
   - Deterministic `heapq` queue keyed on `(time_ps, delta_rank, seq_id)`.
   - Driver tracking per `SimNet` (`drivers: dict[str, str]`, `forced_value: str | None`) with `DelayMode.INERTIAL` pulse-cancellation tracking (`pending_driver_event[(node_id, output_pin)]` invalidation via generation sequence tokens) and `DelayMode.TRANSPORT` uncancelled queuing.
   - Sequential evaluation:
     - `DFF` edge transitions (`0->1` / `1->0` configurable via `clock_polarity`), async `set`/`reset` dominance, scan-enable (`SE`/`SI`) & functional (`D`) path evaluation cleanly supporting both flattened `FlatGate` inputs and compiled `CellDef` primitives.
     - `DLAT` level-sensitive latch evaluation and `RAM` synchronous/asynchronous storage arrays.
   - Public procedural control & introspection API:
     - `set_pi` / `drive` / `schedule` / `pulse` / `force` / `release`
     - `measure` / `measure_bus` / `expect` / `advance` / `run_until` / `step` / `wait_cycles` / `wait_until` / `run_deltas`
     - `add_watcher` / `remove_watcher` / `set_node_delay` / `set_net_delay` / `reset` / `snapshot`

### Step 3: Implement Structural `DesignIR` + `CellDef` & `FlatModel` Compilers (`agent_mama/sim/event_kernel.py`, `agent_mama/sim/__init__.py`)
1. Implement `compile_flat_model(flat_model: FlatModel, *, default_gate_delay_ps: int = 10, default_seq_delay_ps: int = 20) -> SimCircuit`:
   - Builds `SimNet` and `SimNode` graph directly from `FlatModel` gates (`GateType`, `fanins`, `fanouts`, `clock_polarity`, `init_val`), mapping `hier_pin` and `name` aliases for convenient lookup.
2. Implement `compile_design(design: DesignIR, *, cell_registry: CellLibraryRegistry | None = None, top_module: str | None = None, default_gate_delay_ps: int = 10, default_seq_delay_ps: int = 20) -> SimCircuit`:
   - Recursively flattens/elaborates structural `ModuleDef` instances (`Instance`) and resolves leaf `CellDef` instances from `cell_registry` using `CellLoweringEngine` (`lower_cell`) and/or `CellDef.pins` + `PinDef.function` boolean expressions + `CellDef.primitives` / `ff_state_pins` / `latch_state_pins` + `timing_arcs`.
   - Connects multi-driver shared `Net`s cleanly into single `SimNet` resolution hubs so tri-state buses (`GEN_TBUF` / `BUFT` / `TSD` / `BUS` keepers) simulate accurately straight from Verilog/cell models.
3. Export `Logic4`, `DelayMode`, `SimEvent`, `SimNet`, `SimNode`, `SimCircuit`, `EventSimulationKernel`, `MeasureMismatch`, `compile_design`, and `compile_flat_model` from `agent_mama/sim/__init__.py`.

### Step 4: Verification Suite (`tests/test_phase65_event_kernel.py`) & Regression Checks
1. **Unit & Primitive Tests:**
   - 4-state combinational truth tables (`0/1/X/Z` masking: `0&X=0`, `1|X=1`, `X^1=X`, `MUX(X,1,1)=1`), tri-state resolution (`0+Z=0`, `0+1=X`, `Z+Z=Z`), and `ZHOLD`/`BUS` bus keeper retention.
   - Inertial delay glitch rejection (pulse narrower than gate delay is suppressed) vs. transport delay pulse preservation (`DelayMode.TRANSPORT`).
   - Procedural `force` / `release` (overrides driver cleanly and restores driver state on `release`), `pulse`, `measure`, `expect`, and `wait_cycles`.
2. **Milestone M083 End-to-End Netlist + Verilog Cell Model Tests:**
   - Parse gate-level Verilog netlists + native Verilog/Tessent/generic stdcell models (`read_verilog` / `CellLibraryRegistry` / `DesignIR`) covering combinational logic, sequential scan flip-flops (`GEN_SDFF` serial shift + capture), async set/reset, latches (`GEN_DLAT`), and multi-driver tri-state buses (`GEN_TBUF`).
   - Cross-check both `compile_design(design, cell_registry=...)` and `compile_flat_model(flat_model)` on a multi-cycle scan shift + capture sequence with zero external simulators.
3. **Architecture & Full Suite Check:**
   - Run `python -m unittest discover -s tests -p "test_phase65*.py" -v`, `python -m unittest discover -s tests -p "test_phase01*.py" -v` (confirming zero Layer 2 violations for `agent_mama.sim`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/sim/event_kernel.py` (new — 4-state logic, bus resolution, `heapq` event wheel, inertial/transport delays, sequential/cell evaluators, procedural API, `compile_design`, `compile_flat_model`)
- `agent_mama/sim/__init__.py` (export public kernel symbols cleanly)
- `tests/test_phase65_event_kernel.py` (new — M083 comprehensive kernel & cell-model verification suite)
