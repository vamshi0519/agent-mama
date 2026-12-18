# Phase 48 Implementation Plan: Lockup Latch/Flop & SI/SO Pipelining Insertion (`insert_test_logic` Part 2)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 48 — Lockup Latch/Flop & SI/SO Pipelining Insertion (`insert_test_logic` Part 2)
> **Milestone Covered:** `M060`
> **Status:** Planned (Awaiting Go — Not Yet Implemented)
> **Primary Modules:** `agent_mama/dft/scan_inserter.py`, `agent_mama/dft/drc_rules_trace.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Complete `insert_test_logic` (Part 2) so that stitched scan chains automatically handle timing/hold boundaries and I/O pipelining:
1. Automatically insert lockup latches (`GEN_LOCKUP_L`) or lockup flops (`GEN_LOCKUP_F`, selected via `-lockup_cell_type flop` / `set_lockup_options`) whenever consecutive scan cells cross clock domains or transition from rising-edge (`posedge`) to falling-edge (`negedge`).
2. Automatically insert optional `SI` head and `SO` tail pipeline register stages (`set_si_pipelining` / `-si_pipelining` / `-si_pipelining_type`).
3. Ensure post-insertion `T`-rule chain tracing (`T10`, `verify_scan_chains`) and serial shift simulation succeed on multi-clock and mixed-edge designs without hold-time races (`M060`).

---

## 2. Detailed Implementation Plan

### Step 1: Lockup Insertion & Launch-Clock Binding (`agent_mama/dft/scan_inserter.py`)
1. Extend `ScanInsertionResult` with counters and instance lists:
   - `lockups_inserted`, `lockup_latches_inserted`, `lockup_flops_inserted`, `pipeline_flops_inserted`
   - `inserted_lockup_instances`, `inserted_pipeline_instances`
2. Resolve the target lockup stdcell from `cell_registry`:
   - `lockup_cell_type == "latch"` -> `cell_registry.get_dft_cell("lockup_latch")` (`GEN_LOCKUP_L`, `D`, `EN`, `Q`)
   - `lockup_cell_type == "flop"` -> `cell_registry.get_dft_cell("lockup_flop")` (`GEN_LOCKUP_F`, `D`, `CK`, `Q`)
3. During per-chain stitching in `ScanInserter.insert`, evaluate each adjacent `(src, dst)` scan-cell transition:
   - Insert a lockup if `src.lockup_after` is `True`, OR if `LockupOptions.insert_lockups` is `True` and either:
     - `clock_domain_lockup` is `True` and `src.clock_domain != dst.clock_domain`, or
     - `edge_lockup` is `True` and `src` is rising-edge (`posedge`) while `dst` is falling-edge (`negedge`).
   - Instantiate the lockup gate in the target module, connect `D` to `src`'s scan output net, bind `EN`/`CK` to `src`'s **launch clock net** (bridged via `_bridge_signal_across_hierarchy` if across module boundaries), and feed the lockup `Q` net into `dst`'s scan input (`SI`).

### Step 2: `SI` / `SO` Pipelining Stages (`agent_mama/dft/scan_inserter.py`)
1. Read `SiPipeliningOptions` (`si_stages`, `so_stages`, `pipeline_type`):
   - Before the first stitched scan flop, insert `si_stages` pipeline flip-flops connected sequentially from the chain's resolved `SI` signal to the first flop's `SI` input.
   - After the last stitched scan flop, insert `so_stages` pipeline flip-flops connected sequentially from the last flop's `Q` output to the chain's resolved `SO` sink.
   - Clock pipeline flops on the primary scan shift clock matching `pipeline_type` (`posedge` / `negedge` or stage placement options).

### Step 3: Post-Insertion DRC Tracing & Shift Simulation Compatibility (`agent_mama/dft/drc_rules_trace.py` & `cell_lowering`)
1. Verify `_lower_sequential_cell` lowers `GEN_LOCKUP_L` (`!EN` latch) and `GEN_LOCKUP_F` (`!CK` flop) cleanly for both tracing and simulation.
2. Verify `_is_lockup_gate` (`CellRole.LOCKUP_LATCH`, `CellRole.LOCKUP_FLOP`) and `_trace_target` increment `lockup_count` and suppress `T10` warnings/errors on every protected cross-clock and rising-to-falling transition.
3. Verify serial shift simulation cleanly shifts patterns end-to-end through `SI -> [pipeline] -> SDFF -> [lockup] -> SDFF -> [pipeline] -> SO` without hold-time races.

### Step 4: Shell Switch Support & Reporting (`agent_mama/shell/dispatcher.py`)
1. Support `-lockup_cell_type {latch|flop}`, `-si_pipelining`, and `-si_pipelining_type` on `set_scan_insertion_options` and `insert_test_logic` (integrating cleanly with Phase 46's `set_lockup_options` and `set_si_pipelining`).
2. Surface inserted lockup counts (latches vs. flops) and `SI`/`SO` pipeline flop counts in the `insert_test_logic` command summary.

### Step 5: Automated Tests & Regression Verification (`tests/`)
1. Add unit and integration tests for multi-clock lockups, mixed-edge lockups, `-lockup_cell_type flop`, `SI`/`SO` pipelining, `T10` tracing verification, and serial shift simulation (`M060`).
2. Run `python -m unittest discover -s tests -v`.

---

## 3. Acceptance Criteria
- Cross-clock-domain and `posedge -> negedge` transitions automatically receive lockups (default `GEN_LOCKUP_L`; `GEN_LOCKUP_F` with `-lockup_cell_type flop`).
- Optional `SI`/`SO` pipeline flops are inserted and clocked cleanly when configured.
- Multi-clock and mixed-edge stitched netlists pass post-insertion `T`-rule tracing (`T10` clean) and serial shift simulation without hold-time races (`M060`).
