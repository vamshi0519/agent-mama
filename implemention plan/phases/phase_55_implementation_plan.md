# Phase 55 Implementation Plan: Sequential Time-Frame ATPG (Non-Scan Flops, Latches & RAMs)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 55 — Sequential Time-Frame ATPG (Non-Scan Flops, Latches & RAMs)
> **Milestones Covered:** `M069`
> **Status:** Completed (`python -m unittest discover -s tests` passed)
> **Primary Modules:** `agent_mama/atpg/seq_atpg.py`, `agent_mama/core/models.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Stage H's **Sequential Time-Frame Unrolling ATPG Engine** under `agent_mama/atpg/seq_atpg.py` and integrate it into `AtpgEngine` and `CommandDispatcher` (**Milestone M069**):
1. **Partial-Scan & Non-Scan Sequential Cells (`D5`):** Perform backward/forward multi-time-frame unrolling (`depth = 2..8`, configurable via `set_pattern_type -sequential N` / `set_atpg_limits -sequential N`) across non-scan `DFF` elements (`flat_model.dff_ids` not included in any active `ScanMode`), allowing deterministic justification and observation across multiple capture cycles (`PatternType.CLOCK_SEQUENTIAL`) or multi-load capture sequences (`-multiple_load on` -> `PatternType.MULTIPLE_LOAD`).
2. **Transparent Latches (`D6` / `seq_transparent`):** Evaluate `GateType.DLAT` cleanly in both combinational-transparent pass-through mode (`D -> Q` when clock/enable active under `D6`/`seq_transparent`) and clocked hold/capture transitions across unrolled time frames (`frame[t] -> frame[t+1]`).
3. **RAM Sequential Testing (`ram_sequential`):** Model `GateType.RAM` write-then-read sequences across consecutive time frames (`set_ram_sequential_options`, `get_ram_sequential_options`, `set_atpg_limits -ram_depth N` / `get_atpg_ram_depth`), justifying address/data/write-enable in write frames and switching to read-enable in downstream observation frames so faults inside RAM write/read cones become testable.
4. **Sequential Fault Simulation Verification:** Simulate emitted multi-frame `Pattern` sequences across all `t = 0 .. cycles-1` time frames in good and faulty circuits (`SeqFaultSimulator` / multi-frame evaluation helper), preserving faulty-machine state across frames (including faulty write effects into non-scan `DFF`, `DLAT`, and `RAM`) and accurately dropping `DS` faults (or `PT` when initial state `X` causes partial detection).

> **Layering Constraint:** `agent_mama/atpg/seq_atpg.py` remains strictly Layer 2 (imports Python stdlib, Layer 0 `errors`, Layer 1 `core`, and sibling `atpg` modules; zero imports from `dft`, `sim`, `shell`, `agents`, or `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Multi-Frame Pattern Storage & Sequential Options (`agent_mama/core/models.py`, `agent_mama/atpg/seq_atpg.py`)
1. Extend `Pattern` in `agent_mama/core/models.py` cleanly in a 100% backward-compatible manner:
   - Add optional `frames: tuple[dict[str, Any], ...] = ()` storing per-cycle stimulus/response snapshots (`{"cycle": t, "pi_values": ..., "po_expected": ..., "capture_clocks": [...], "scan_loads": {...}, "scan_unloads": {...}}`) while keeping top-level `pi_values`, `po_expected`, and `cycles` populated consistently for single-cycle compatibility and downstream Stage I writers.
2. Define configuration & result models in `agent_mama/atpg/seq_atpg.py`:
   - `SequentialAtpgOptions`:
     - `sequential_depth: int = 0` (`0` = combinational/full-scan only unless sequential targets exist, `1..16` for explicit `-sequential N`; `get_atpg_sequential_depth`).
     - `multiple_load: bool = False` (`set_pattern_type -multiple_load on|off`).
     - `ram_sequential: bool = False` and `ram_depth: int = 2` (`set_ram_sequential_options`, `get_atpg_ram_depth`).
     - `transparent_latches: bool = True` (`D6` / `seq_transparent` enablement).
     - `abort_limit: int = 200`, `max_patterns: int = 0`, `x_fill_mode: str = "random"`, `seed: int = 1`.
   - `SeqAtpgRunResult` (`patterns: list[Pattern]`, `detected_ds: int`, `possible_detected_pt: int`, `aborted_uc: int`, `aborted_uo: int`, `redundant_re: int`, `max_depth_used: int`, `total_backtracks: int`).

### Step 2: Time-Frame Expansion & 5-Value Sequential PODEM Solver (`agent_mama/atpg/seq_atpg.py`)
1. **Sequential Element Partitioning:**
   - Identify **controllable/observable scan DFFs** (`scan_dffs` from `scan_modes`) vs. **non-scan DFFs** (`non_scan_dffs = set(flat_model.dff_ids) - scan_dffs`), **transparent latches** (`GateType.DLAT`), and **RAM primitives** (`GateType.RAM`).
2. **Time-Frame Unroller (`_UnrolledTimeFrameModel`):**
   - For capture depth `K` (`1 <= K <= sequential_depth`, searched via iterative deepening from `k = 2 .. max_depth`):
     - Replicate combinational cone + `PI` / `PO` / `scan_dffs` (when `multiple_load=True`, reloadable at intermediate capture cycles; otherwise held/captured per non-scan progression) across `t = 0 .. K-1`.
     - Wire frame transitions cleanly:
       - **Non-scan `DFF` (`frame t > 0`):** driven by its resolved `D` source (`_dff_data_pin_index`) at `frame t-1` when capture clock pulses, holding `X` (or `init_val`) at `t = 0` unless reset/set is justified.
       - **`DLAT` (`GateType.DLAT`):** when clock/enable (`EN`/`G`) is `1` (or `transparent_latches=True` passive clock mode), acts transparently (`Q = D`); when `0`, holds previous frame value `Q(t-1)`.
       - **`RAM` (`GateType.RAM`):** lightweight multi-frame symbolic word array indexed cleanly by resolved `addr` tuple across `t = 0 .. K-1` supporting write-enable pulse at `t_w` (`mem[addr] <- data_in`) and combinational/registered read-out at `t_r > t_w` (`data_out = mem[addr]`) for `ram_sequential` testing.
     - Inject permanent fault across all `K` unrolled frames simultaneously (true stuck-at behavior persists at every frame `t = 0..K-1`, avoiding false transient-fault assumptions).
3. **5-Value Unrolled PODEM Search & Multi-Frame Fault Simulator:**
   - Reuse 5-value Roth logic (`0`/`1`/`X`/`D`/`D'`) and SCOAP (`CC0`/`CC1`/`CO`) over the `K`-frame DAG to justify non-scan init/state and propagate fault effects to any frame's `PO` or scan `DFF` capture input.
   - Emit multi-cycle `Pattern` (`PatternType.CLOCK_SEQUENTIAL` or `PatternType.MULTIPLE_LOAD` with `cycles = K` and populated `frames`).
   - Run exact multi-frame good + faulty simulation (`simulate_sequential_patterns`) maintaining persistent faulty `DFF`/`DLAT`/`RAM` state across cycles `0..K-1` to drop all collaterally detected `DS` faults immediately.

### Step 3: `AtpgEngine` Phase 3 Integration & Shell Commands (`agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`)
1. Update `AtpgOptions` (`sequential: SequentialAtpgOptions`) and `AtpgEngine.create_patterns(...)`:
   - After Phase 2 Combinational/Full-Scan PODEM, if `remaining_nd > 0` and `sequential_depth >= 2` (or `ram_sequential` / `multiple_load` enabled on a design containing non-scan `DFF`/`DLAT`/`RAM` elements), run **Phase 3 (`SeqPODEM`)**, appending sequential patterns and a `"SeqPODEM"` `AtpgProgressRow`.
2. Extend `CommandDispatcher` (`_EXTRA_SWITCH_SPECS` & `_handlers`) in `agent_mama/shell/dispatcher.py`:
   - `set_pattern_type`: `-sequential <N>`, `-multiple_load {on|off}`, `-ram_sequential {on|off}`, `basic_scan | clock_sequential | multiple_load` + `get_pattern_type`.
   - `get_atpg_sequential_depth`, `get_atpg_ram_depth` (and extend `set_atpg_limits` with `-sequential <N>` and `-ram_depth <N>` so `get_atpg_limits` reports both).
   - `set_ram_sequential_options` (`-enabled {on|off}`, `-depth <N>`) / `get_ram_sequential_options`.
   - Extend `simulate_patterns` to invoke sequential multi-frame evaluation cleanly for patterns with `cycles > 1` / `frames`.
3. Export `SequentialAtpgGenerator`, `SequentialAtpgOptions`, `SeqAtpgRunResult`, and `simulate_sequential_patterns` from `agent_mama/atpg/__init__.py`.

### Step 4: Verification (`tests/test_phase55_seq_atpg.py`) & Regression
1. **Non-Scan Sequential Depths 2..8 (`M069`):**
   - Pipeline / counter / FSM chain of 2-, 4-, and 6-to-8-stage non-scan `DFF` elements (partial-scan and zero-scan): assert combinational depth (`0`/`1`) cannot justify/observe internal cones (`ND`), while `set_pattern_type -sequential 8` justifies and observes across depths `2..8` reaching **100% deterministic `DS`**.
2. **Transparent Latch (`D6` / `seq_transparent`) Testing (`M069`):**
   - Circuit containing `DLAT` primitives fed by combinational logic & downstream capture flops/POs: test both transparent pass-through and clocked hold-then-propagate sequences (`DS`).
3. **RAM Sequential Write-Then-Read ATPG (`M069`):**
   - Partial-scan design with a `GateType.RAM` block (write data cone + read data output cone): verify `set_ram_sequential_options on` generates multi-cycle write -> read patterns detecting stuck-at faults in both write-data logic and read-out logic.
4. **Multiple-Load & End-to-End Shell Suite:**
   - Verify `set_pattern_type -multiple_load on`, `set_atpg_limits -sequential ... -ram_depth ...`, `get_atpg_sequential_depth`, `get_atpg_ram_depth`, `create_patterns -auto`, `simulate_patterns -source internal`, `test_phase01_architecture.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/core/models.py` (`Pattern.frames` extension)
- `agent_mama/atpg/seq_atpg.py` (new)
- `agent_mama/atpg/atpg_engine.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase55_seq_atpg.py` (new)
