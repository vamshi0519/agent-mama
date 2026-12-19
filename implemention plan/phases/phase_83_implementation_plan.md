# Phase 83 Implementation Plan: Performance Profiling, Large-Netlist Scaling & Error Hardening

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 83 — Performance Profiling, Large-Netlist Scaling & Error Hardening
> **Milestones Covered:** `M105`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/flattener.py`, `agent_mama/atpg/bit_parallel_sim.py`, `agent_mama/sim/simulator.py`, `agent_mama/ui/static/schematic.js`, `agent_mama/ui/static/waveform.js`, `agent_mama/shell/commands_visualizer.py`, `tests/test_phase83_scaling_hardening.py`

---

## 1. Goal & Scope

Profile and optimize Agent MAMA's core netlist flattening, 64-bit ATPG fault simulation, event-driven testbench simulation, and Visualizer UI rendering pipelines so **10k–100k+ gate netlists** execute scan insertion, ATPG, parallel/serial simulation, schematic layout, and VCD streaming smoothly within interactive latency budgets, while hardening error recovery on malformed user edits (**Milestone M105**):

1. **Flat Array Indexing & Flattening Throughput (`agent_mama/dft/flattener.py`):**
   - Profile `NetlistFlattener.flatten(...)` on 10k+ gate hierarchical netlists and eliminate quadratic/per-gate dict-lookup overhead:
     - Pre-size and cache cell-primitive lookup tables per `CellDef` once per flattening pass instead of re-resolving cell roles/pins per instance.
     - Use integer array/list indexing (`topo_order`, `gate_levels`, `fanins`/`fanouts`) and fast single-pass topological levelization so 10k–50k gates flatten and levelize in sub-second time.
     - Ensure malformed/partial hierarchical edits (dangling net references, missing sub-module/cell refs, invalid bit slices) raise structured `FlatteningError` / `TessentCommandError` diagnostics without leaving stale `flat_model` state.

2. **64-Bit Selective-Trace Parallel Fault Simulation (`agent_mama/atpg/bit_parallel_sim.py`):**
   - Optimize `BitParallelFaultSimulator` inner evaluation loops for 10k+ gate netlists:
     - Pre-extract flat `gate_type` opcode tuples and `fanin0`/`fanin1` integer index arrays once per simulation run (`_CompiledFlatArrays`) instead of accessing dataclass attributes in Python inner loops.
     - Maintain dirty/active event propagation (selective trace) over `topo_order` / levelized buckets so unchanged logic cones are skipped during 64-fault-parallel injection batches.
     - Cache good-machine 64-bit signatures across fault batches cleanly.

3. **Event Kernel & Parallel/Serial Testbench Simulation Scaling (`agent_mama/sim/simulator.py`):**
   - Optimize `TestbenchSimulator` / `SimCircuit` compilation and simulation on 10k+ gate netlists:
     - Replace repeated string-keyed lookups in `SimCircuit` net/gate evaluation with integer-indexed local tuples/lists.
     - Keep selective-trace event propagation active only on fanouts whose driven net state actually changed.
     - Harden malformed `.vec` / `.cfg` / `.sdf` / user-edited testbench inputs so parse/timing errors surface cleanly without crashing the shell or server.

4. **Incremental UI Virtualization, Level-of-Detail & Graceful Error Hardening (`agent_mama/ui/static/schematic.js`, `waveform.js`, `commands_visualizer.py`):**
   - **Schematic Level-of-Detail (LOD) & Virtualization (`schematic.js` + `commands_visualizer.py`):**
     - Bound/cap default full-design flat schematic payloads (`max_nodes` LOD summary vs focused DRC/traced cone expansion) and expose `lod_active` + `total_gates` metadata so 10k+ gate designs never freeze the browser DOM or SVG layout.
     - In `schematic.js`, skip detailed pin-badge/label text when `zoom < 0.45` (LOD threshold) and cull off-viewport SVG nodes when zoomed in, keeping Sugiyama + Manhattan rendering responsive.
   - **Waveform Streaming & Canvas Decimation (`waveform.js`):**
     - Decimate dense VCD transitions per pixel column (`min/max` envelope per `x` pixel) when `transitions.length` exceeds canvas pixel width so 100k+ transition VCD windows draw smoothly.
   - **Malformed User-Edit Recovery (`commands_visualizer.py`, `server.py`, `app.js`):**
     - Gracefully handle malformed JSON-RPC params, invalid regex search patterns (`re.error` -> clean `TessentCommandError` instead of HTTP 500), missing/corrupted HDL/VCD files, and out-of-range line/time numbers without breaking active WebSocket sessions.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Profile & Optimize Netlist Flattening (`agent_mama/dft/flattener.py`)
1. Cache per-`CellDef` primitive lowering metadata and optimize topological sort / levelization using flat integer lists.
2. Harden malformed instance/port/net error paths with clear `FlatteningError` messages.

### Step 2: Optimize 64-Bit Selective-Trace Fault Simulation (`agent_mama/atpg/bit_parallel_sim.py`)
1. Compile `FlatModel` into flat integer opcode/fanin/fanout arrays once per simulator instantiation/run.
2. Skip unaffected downstream gates during 64-bit fault-parallel simulation via levelized selective-trace dirty flags.

### Step 3: Optimize Testbench Simulator & Harden Malformed Input Handling (`agent_mama/sim/simulator.py`)
1. Streamline `SimCircuit` net/node propagation and vector parsing for 10k+ gate designs.
2. Ensure malformed vector/SDF/testbench edits raise structured `SimulationError` diagnostics cleanly.

### Step 4: Schematic LOD, Canvas Decimation & Visualizer Error Hardening (`commands_visualizer.py`, `schematic.js`, `waveform.js`)
1. Add schematic LOD metadata (`total_gates`, `lod_truncated`) + safe regex validation (`re.error` guard in `search_instances` / `search_pins` / `search_gate_pins`) in `commands_visualizer.py`.
2. Add zoom-based LOD + viewport culling in `schematic.js` and per-pixel transition decimation in `waveform.js`.

### Step 5: Phase 83 & Milestone M105 Verification (`tests/test_phase83_scaling_hardening.py`)
1. Synthesize a parameterized **10,000+ gate sequential scan netlist** in `tests/test_phase83_scaling_hardening.py` and benchmark within strict interactive latency budgets:
   - Flattening (`create_flat_model` / `_ensure_flat_model_ready`) + DRC (`check_design_rules`),
   - Scan insertion (`insert_test_logic -scan on`) + shift verification (`verify_scan_chains -simulate_shift`),
   - ATPG fault creation + pattern generation (`create_faults`, `create_patterns -auto`),
   - Parallel & Serial testbench simulation (`run_testbench_simulations -parallel` and `-serial`),
   - Visualizer snapshot & VCD window slicing (`build_visualizer_snapshot`, `slice_waveform_window`).
2. Verify graceful error recovery on malformed user edits (invalid regex in Visualizer search, malformed HDL/VCD path, invalid Verilog/SDF edit) without crashing shell or WebSocket server.
3. Run `test_phase83_scaling_hardening.py`, architecture check (`test_phase01_architecture.py`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/dft/flattener.py` (update — cell-lowering cache & flat integer topological/levelization optimization)
- `agent_mama/atpg/bit_parallel_sim.py` (update — flat opcode/index arrays & 64-bit selective-trace fault simulation)
- `agent_mama/sim/simulator.py` (update — fast 10k+ gate testbench simulation & malformed input hardening)
- `agent_mama/shell/commands_visualizer.py` (update — schematic LOD metadata + regex/input error hardening)
- `agent_mama/ui/static/schematic.js` (update — zoom LOD & viewport culling)
- `agent_mama/ui/static/waveform.js` (update — per-pixel transition decimation for dense VCD windows)
- `tests/test_phase83_scaling_hardening.py` (new — 10k+ gate scaling benchmark & error-hardening suite for `M105`)
