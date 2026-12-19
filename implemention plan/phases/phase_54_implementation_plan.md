# Phase 54 Implementation Plan: Deterministic ATPG Engine (PODEM / FAN + Backtracking)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 54 — Deterministic ATPG Engine (PODEM / FAN + Backtracking)
> **Milestones Covered:** `M068`
> **Status:** Completed (`python -m unittest discover -s tests` passed)
> **Primary Modules:** `agent_mama/atpg/podem.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Stage H's 5-value (`0`/`1`/`X`/`D`/`D'`) **PODEM / FAN** deterministic test pattern generator under `agent_mama/atpg/podem.py` and integrate it into `AtpgEngine` and `CommandDispatcher` (**Milestone M068**):
1. Solve hard-to-detect combinational & basic-scan faults (deep XOR trees, wide comparators, narrow fanout cones) using SCOAP controllability/observability guidance, FAN unique sensitization, X-path pruning, and bounded backtracking (`set_abort_limit`, `set_atpg_limits`).
2. Classify unsatisfied search targets accurately into:
   - **`RE` (Redundant):** Unconstrained PODEM/FAN proves zero test exists (`a & ~a`, reconvergent redundancies) + `identify_redundant_faults`.
   - **`AU` / `AU.PC` / `AU.CC` (ATPG Untestable):** Satisfied structurally only when relaxing active `add_atpg_constraints` / `add_input_constraints` / `add_cell_constraints`.
   - **`UC` / `UO` (Aborted):** Backtrack or CPU budget exhausted before exciting (`UC`) vs. after exciting `D`/`D'` without reaching `PO`/`PPO` (`UO`), inspected via `report_aborted_faults`.
3. Collateral-drop generated PODEM test cubes via `BitParallelFaultSimulator` and wire Phase 2 Deterministic ATPG cleanly into `create_patterns`.

> **Layering Constraint:** `agent_mama/atpg/podem.py` remains strictly Layer 2 (imports stdlib, Layer 0 `errors`, Layer 1 `core`, and sibling `atpg` modules; zero imports from `dft`, `sim`, `shell`, `agents`, or `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: 5-Value Algebra, SCOAP Metrics & Core Solver (`agent_mama/atpg/podem.py`)
1. Define configuration & result models:
   - `PodemOptions` (`abort_limit: int = 200`, `max_patterns: int = 0`, `cpu_time_limit: float = 0.0`, `use_unique_sensitization: bool = True`, `x_fill_mode: str = "random"`, `seed: int = 1`).
   - `PodemFaultOutcome` (`fault_id`, `status_class: FaultClass`, `pi_assignment: dict[int, str]`, `dff_assignment: dict[int, str]`, `backtracks: int`, `excited: bool`).
   - `PodemRunResult` (`patterns: list[Pattern]`, `detected_ds: int`, `redundant_re: int`, `untestable_au: int`, `aborted_uc: int`, `aborted_uo: int`, `total_backtracks: int`).
2. **5-Value Roth Logic (`"0"`, `"1"`, `"X"`, `"D"`, `"D'"`):**
   - Exact 5-value evaluation functions across `AND`, `NAND`, `OR`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `PO`, `MUX`, `TSD`, `BUS`, `ZHOLD`, `TIE0/1/X`.
   - Observation endpoints: `PO` gates and capture `DFF` data inputs (`fanins[1]` / `fanins[0]` for observable scan flops).
3. **SCOAP Controllability & Observability (`compute_scoap`):**
   - Forward topological pass computes combinational `CC0[gid]` and `CC1[gid]` per gate (`PI`/`PPI` = `1`, `TIE0` `CC0=1/CC1=INF`, `XOR` minimum parity cost, etc.).
   - Backward topological pass computes `CO[gid]` from `PO` / `PPO` (`0` at endpoints).
4. **PODEM / FAN Search Loop:**
   - **Pre-constraints:** Lock fixed `tied_pi_values`, `clock_off_states`, `atpg_constraints`, and `cell_constraints` before branching.
   - **Implication + Event-Driven 5-Value Update:** Maintain incremental state vector supporting both output-pin (`pin_index == -1`) and input-pin (`pin_index >= 0`) fault injection; update `D`-frontier cleanly.
   - **X-Path Pruning:** Abort current partial assignment early if no `D`-frontier gate can reach any `PO`/`PPO` along `X`/`D`/`D'` signals.
   - **Unique Sensitization (FAN):** Whenever a single gate is on the `D`-frontier (or dominates all `D`-frontier outputs), push non-controlling side-input objectives immediately before arbitrary branching.
   - **SCOAP-Guided Backtrace & Recursive Branching:** Pick smallest-`CO` `D`-frontier gate, determine objective (`(fault_gate, !stuck_val)` if unexcited, else propagate through `D`-frontier gate's non-controlling inputs), trace backward along lowest `CC0`/`CC1` (for non-controlling objectives) or easiest path to an unassigned `PI`/`PPI`, assign `"0"`/`"1"`, recurse, and flip on backtrack within `abort_limit`.
   - **Failure Classification (`RE` vs. `AU` vs. `UC`/`UO`):**
     - Exhausted search with zero aborts: if constrained run fails AND an unconstrained check succeeds (or constraint touched cone), classify `AU` (`AU_CC` if cell constraint active, else `AU_PC` / `AU`); otherwise prove structurally **`FaultClass.RE`**!
     - Hit `abort_limit` / `cpu_time_limit`: classify **`FaultClass.UO`** if `D`/`D'` ever appeared on fault site, else **`FaultClass.UC`**.

### Step 2: Collateral Fault Dropping & `AtpgEngine` Integration (`agent_mama/atpg/podem.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`)
1. Implement `PodemGenerator.generate(...)`:
   - Iterates remaining `ND` faults, skips faults already collaterally dropped (`DS`) by previous deterministic cubes!
   - Converts solved `(PI, PPI)` cubes to complete `Pattern(pattern_type=PatternType.BASIC_SCAN)` vectors (filling `'X'`s deterministically, populating `po_expected` / `scan_unloads`), and simulates batches via `BitParallelFaultSimulator` to drop all collaterally detected faults immediately.
2. Implement `PodemGenerator.identify_redundant_faults(...)`: targets `ND`/`UC`/`UO` faults to prove `RE` / `AU` without emitting test patterns.
3. Update `AtpgEngine.create_patterns(...)` in `agent_mama/atpg/atpg_engine.py` to execute **Phase 2 Deterministic (`PODEM/FAN`)** on remaining `ND` faults after Phase 1 Random, appending a `"Deterministic"` `AtpgProgressRow` and keeping `AtpgRunReport.format_progress_table()` consistent across `ChainTest` -> `Random-N` -> `Deterministic`.
4. Export `PodemGenerator`, `PodemOptions`, `PodemRunResult`, `ScoapMetrics`, and `compute_scoap` from `agent_mama/atpg/__init__.py`.

### Step 3: Dispatcher Commands (`agent_mama/shell/dispatcher.py`)
1. Register `COMMAND_SWITCH_SPECS` and handlers in `CommandDispatcher`:
   - `set_abort_limit <limit>` / `get_abort_limit`
   - `set_atpg_limits [-patterns N] [-cpu_time F] [-abort_limit N]` / `get_atpg_limits`
   - `add_atpg_constraints <value> <pins...> [-module M]` / `delete_atpg_constraints` / `report_atpg_constraints`
   - `identify_redundant_faults [-abort_limit N]`
   - `report_aborted_faults [-class UC|UO] [-limit N]`
   - Extend `create_patterns` with `-deterministic {on|off}` switch (default `on`) passing `atpg_constraints` cleanly into `AtpgEngine`.

### Step 4: Verification (`tests/test_phase54_podem_atpg.py`) & Regression
1. **Hard-to-detect benchmarks (`M068`):**
   - 8-bit/16-input deep XOR parity tree + 8-bit wide magnitude/equality comparator (`==`) -> assert PODEM/FAN hits **100% deterministic `DS` coverage** (and verifies every pattern through `BitParallelFaultSimulator`).
2. **Redundancy Proof (`M068`):**
   - Circuit with structural reconvergent redundancy (`(a & b) | (~a & b)` / `x & ~x` redundant gate) -> assert PODEM proves exact **`FaultClass.RE`** sites via both `create_patterns` and `identify_redundant_faults`.
3. **ATPG Constraints & Abort Limits (`AU`, `UC`, `UO`):**
   - Verify `add_atpg_constraints` flags blocked faults cleanly as `AU.*` rather than `RE`, and `set_abort_limit` produces `UC`/`UO` visible in `report_aborted_faults`.
4. **End-to-End Shell & Layer Isolation:**
   - Run full `dft -scan` -> `patterns -scan` (`set_random_patterns off` + `create_patterns`, `identify_redundant_faults`, `report_statistics`/`report_fault_classes`) + `test_phase01_architecture.py` + `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/podem.py` (new)
- `agent_mama/atpg/atpg_engine.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase54_podem_atpg.py` (new)
