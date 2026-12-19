# Phase 52 Implementation Plan: 64-Bit Bit-Parallel Combinational/Scan Fault Simulator

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 52 — 64-Bit Bit-Parallel Combinational/Scan Fault Simulator
> **Milestones Covered:** `M066`
> **Status:** Completed (Verified `tests/test_phase52_bit_parallel_sim.py`, full suite 196/196 OK)
> **Primary Modules:** `agent_mama/atpg/bit_parallel_sim.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Agent MAMA's high-speed 64-bit bit-parallel 4-value (`0/1/X/Z`) fault simulator under `agent_mama/atpg/bit_parallel_sim.py` (**Milestone M066**):
1. Encode 64 test patterns simultaneously into 3-word (`val`, `x_mask`, `z_mask`) 64-bit integer vectors across all `FlatGate` primitives (`PI`, `PO`, `DFF`, `DLAT`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `ZHOLD`, `TIE0`, `TIE1`, `TIEX`, `RAM`).
2. Perform topological good-circuit evaluation across up to 64 patterns per batch (combinational + basic-scan capture across `ScanMode` / `PatternSet`), followed by event-driven selective-trace fault injection and propagation for active undetected faults.
3. Track definite detection (`DS` with `detected_pattern_id` and immediate fault dropping) alongside possible detection (`PT`/`PU` via `posdet` semantics) with configurable `set_possible_credit` (default `50%` = `0.5`).
4. Verify 100% bit-exact agreement against a scalar single-pattern reference evaluator across arbitrary 4-value (`0/1/X/Z`) random and directed patterns (`M066`).

> **Layering Constraint:** `agent_mama/atpg/bit_parallel_sim.py` resides in Layer 2 and may import only Python stdlib, Layer 0 (`errors`), and Layer 1 (`core`). It accepts `FlatModel`, `Fault`, `Pattern` / `PatternSet`, and `ScanMode` directly without importing `dft`, `sim`, or `shell`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: 4-Value 64-Bit Vector Algebra (`agent_mama/atpg/bit_parallel_sim.py`)
1. Define immutable/fast 64-bit word helper `Word4(v: int, x: int, z: int)` (masked to 64 bits `ALL_64 = (1 << 64) - 1`, or `BitPlaneArray` using parallel integer lists indexed by `gate_id`):
   - Encoding per lane bit `k in 0..63`:
     - `'0'`: `v=0, x=0, z=0`
     - `'1'`: `v=1, x=0, z=0`
     - `'X'`: `v=0, x=1, z=0` (and unknown bits canonicalized `v=0`)
     - `'Z'`: `v=0, x=0, z=1`
   - Helpers: `pack_patterns(vectors, width=64)` and `unpack_word(v, x, z, lane_count)` converting `"01XZ"` strings <-> `(v, x, z)` 64-bit lanes cleanly.
2. Implement exact IEEE-1364 4-value bitwise gate evaluators matching `learning.py` / flattener pin order:
   - `AND(a, b)`: known-`0` dominates (`~v & ~x & ~z`); any remaining unknown/hi-Z (`x | z`) yields `X`.
   - `OR(a, b)`: known-`1` dominates (`v & ~x & ~z`); any remaining unknown/hi-Z yields `X`.
   - `NAND` / `NOR`: invert known bits cleanly preserving `X` propagation when non-controlling.
   - `XOR` / `XNOR`: any `x | z` input produces `X`; otherwise exact `^` / `~^`.
   - `INV` / `BUF`: `INV` turns `0<->1` and `Z->X`; `BUF` turns `Z->X`.
   - `MUX(sel, d0, d1)` (`fanins[0]=sel, [1]=d0, [2]=d1`): bitwise mux when `sel` is known `0`/`1`; when `sel` is `X`/`Z`, keep known bits where `d0 == d1`, else `X`.
   - `TSD(data, oe)` (`fanins[0]=data, [1]=oe`): when `oe=0` -> `'Z'`; when `oe=1` -> `data`; when `oe` is `X/Z` -> `'X'`.
   - `BUS(*drivers)`: ignore `Z`-only lanes (`z=1`); resolve agreeing non-`Z` drivers; resolve 0-vs-1 or `X`-driver conflicts to `'X'`; all-`Z` -> `'Z'`.
   - `ZHOLD(data)`: preserves last known value if `data == 'Z'`, else passes `data`.

### Step 2: Topological Ordering, Good-Circuit Batching & Scan Capture
1. Build combinational levelized / topological order (`_build_eval_order(flat_model)`) cutting at `GateType.DFF` / `GateType.DLAT` boundaries (so combinational feedback loops already broken or scan-cut won't loop endlessly).
2. Pack `Pattern` / `PatternSet` batches of up to 64 vectors into `PI` good-value words (`Pattern.pi_values` mapped onto `FlatModel.pi_ids`) and pre-capture `DFF` output words (`Pattern.scan_loads` mapped via `ScanMode` chains -> `element_gate_ids`).
3. Evaluate good circuit in topological order to obtain:
   - `good_val[gid]`, `good_x[gid]`, `good_z[gid]` for every gate `gid`.
   - Good observation values at `PO`s (`flat_model.po_ids`) and scan-capture `DFF` next-state data inputs (`dff.fanins[1]` for basic scan capture).

### Step 3: Event-Driven Selective-Trace Fault Injection & `DS`/`PT`/`PU` Detection
1. Support simulation options (`FaultSimOptions`):
   - `possible_credit: float = 0.5` (`set_possible_credit` default `50%`)
   - `posdet_min_count: int = 1` (occurrences before upgrading `ND` -> `PT`)
   - `drop_on_detect: bool = True` (parallel fault dropping when `DS` occurs)
   - `detect_at_scan_cells: bool = True` and `detect_at_pos: bool = True`
   - `active_fault_classes: frozenset[FaultClass]` (default `{ND, PT, PU, UC, UO}`)
2. For each active undetected fault in the batch:
   - **Injection (`SA0` / `SA1` and 2-frame transition `STR`/`STF` support):**
     - Output-pin fault (`pin_index == -1`): force `(fault_v, fault_x, fault_z)` directly at `fault.gate_id`.
     - Input-pin fault (`pin_index >= 0`): compute `fault.gate_id` locally with operand `pin_index` overridden, preserving sibling fanout branches cleanly.
     - For `STR`/`STF` transition faults, require opposite launch precondition on preceding cycle/load when `launch_patterns` are provided (or flag launch-satisfied mask `(launch_val == opposite)` bitwise!).
   - **Selective Trace (`heapq` ordered by `topo_rank`):**
     - Only re-evaluate downstream fanout gates when `(fv ^ gv) | (fx ^ gx) | (fz ^ gz)` is non-zero! Keep sparse dict/overlay `fault_state` so good-circuit arrays stay read-only and untouched.
   - **Endpoint Comparison (`PO` & Capture `DFF`s):**
     - `definite_mask = good_known & fault_known & (good_val ^ fault_val) & obs_mask`
     - `posdet_mask = good_known & (~fault_known) & obs_mask` (good `0/1` vs faulty `X/Z`, i.e. Tessent `posdet`).
     - If `definite_mask != 0`: find lowest set bit `lane = (definite_mask & -definite_mask).bit_length() - 1`, set `fault.fault_class = FaultClass.DS`, `fault.detected_pattern_id = batch_pat_ids[lane]`, and drop fault if `drop_on_detect` is enabled!
     - Else if `posdet_mask != 0`: increment `posdet_hits[fault_id]`; promote `fault.fault_class = FaultClass.PT` once hits reach `posdet_min_count` (or `PU` if below).
3. Also provide `ScalarReferenceSimulator` (single-pattern 4-value evaluator) inside `bit_parallel_sim.py` or a test helper so `M066` verifies 100% equivalence bit-for-bit across `DS`, `PT`, `detected_pattern_id`, and observation masks.

### Step 4: Dispatcher Commands & Session Options (`agent_mama/shell/dispatcher.py`)
1. Add `possible_credit` option state on `FaultManager` / `FaultManagerOptions` (default `50.0` percent -> `0.5`) and wire `FaultStatistics` queries (`report_fault_classes`) to honor it.
2. Register `COMMAND_SWITCH_SPECS` & handlers in `CommandDispatcher`:
   - `set_possible_credit <percent>` / `get_possible_credit` (validated `0.0 <= p <= 100.0`, default `50.0`)
   - `simulate_patterns [-source {internal | external}] [-pattern_set <name>]` in `patterns -scan` (`ANALYSIS>`) running `BitParallelFaultSimulator` over `self.session.pattern_set` (when present) and updating `self.session.faults` + returning simulated `DS`/`PT`/`FaultStatistics` summary (readily extensible by Phase 53 `-source random` & Phase 64 `-source external`).
3. Re-export simulator classes (`BitParallelFaultSimulator`, `FaultSimOptions`, `FaultSimResult`, `Word4`, `pack_patterns`, `unpack_word`) from `agent_mama/atpg/__init__.py`.

### Step 5: Verification (`tests/test_phase52_bit_parallel_sim.py`) & Regression
1. Test 64-bit word algebra (`0/1/X/Z`) across every `GateType` (`AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `ZHOLD`) against scalar truth tables.
2. Test `M066`: generate 150+ multi-batch (`> 2 * 64` vectors) random 4-value combinational & scan patterns on multi-level, reconvergent fanout, X-source, and tri-state bus designs; assert **100% identical detection sets (`DS`, `PT`, `ND`), earliest detecting pattern IDs, and `FaultStatistics` coverage** compared to brute-force single-pattern reference simulation.
3. Test event-driven fault dropping (`DS`), `posdet` (`PT`/`PU`) tracking with `set_possible_credit` (0%, 50%, 100%), input-pin vs output-pin fault injection, and `patterns -scan` `simulate_patterns` / `report_fault_classes` integration.
4. Run `python -m unittest discover -s tests -p "test_phase52*.py" -v`, `test_phase01_architecture.py` (DAG boundary), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/bit_parallel_sim.py` (new)
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase52_bit_parallel_sim.py` (new)
