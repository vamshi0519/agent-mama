# Phase 57 Implementation Plan: Pattern Fill (`set_atpg_fill`), Compaction (`compress_patterns`) & N-Detect

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 57 — Pattern Fill (`set_atpg_fill`), Compaction (`compress_patterns`) & N-Detect
> **Milestones Covered:** `M071`
> **Status:** Completed (`python -m unittest discover -s tests` passed)
> **Primary Modules:** `agent_mama/atpg/compactor.py`, `agent_mama/atpg/podem.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Stage H's **Pattern Fill, Dynamic/Static Compaction, Ordering, Low-Power X-Fill, and N-Detect Engine** under `agent_mama/atpg/compactor.py` and integrate it into `AtpgEngine` and `CommandDispatcher` (**Milestone M071**):
1. **Test-Cube Merging & Static Compaction (`compress_patterns`):**
   - Preserve exact don't-care (`'X'`) cubes optionally during deterministic synthesis (or extract minimal specified care-bits / X-preserved cubes cleanly), then run **compatible test-cube merging** (`0`+`X`->`0`, `1`+`X`->`1`, no `0`/`1` conflict across `PI` and `scan_loads` vectors of matching `PatternType`) followed by **reverse-order + greedy essential-cover fault simulation**:
     - Simulates compacted patterns backwards/forward via `BitParallelFaultSimulator` (for `BASIC_SCAN`), `simulate_sequential_patterns` (for multi-frame sequential), or `simulate_transition_patterns` (for `LOC_TRANSITION` / `LOS_TRANSITION`) to drop every redundant pattern while proving **zero loss of detected (`DS`) faults**!
   - Keep `PatternType.CHAIN_TEST` patterns pinned at index `0` cleanly when present.
2. **Don't-Care X-Bit Fill & Low-Power Fill (`set_atpg_fill`, `set_atpg_power_options`):**
   - Support fill policies across all remaining `'X'` positions in `pi_values`, `scan_loads`, and multi-cycle `frames`:
     - `random` (PRNG seeded by `get_atpg_x_fill_seed`)
     - `0` / `1` (constant fill)
     - `X` (retain unspecified `'X'` bits)
     - `adjacent` / low-power (`set_atpg_power_options -low_power on`, repeating prior assigned bit to minimize scan shift transitions / toggle rate!)
   - Compute exact shift-toggle rate & peak switching metrics so `set_atpg_power_options` / `order_patterns -metric power` reduces shift toggle activity measurably.
3. **`set_multiple_detection` (`N`-Detect ATPG):**
   - Configure multiplicity `N >= 1` (`set_multiple_detection <N> [-depth D]`, `get_multiple_detection`, `get_atpg_n_detect_depth`).
   - Run up to `N` diverse deterministic/collateral passes tracking per-fault unique detecting pattern sets (`fault_detect_counts[fault_id]`), forcing cube diversification (inverting previously used don't-care/branch polarities or targeting diverse cubes) until every testable fault achieves `>= N` distinct detections (within `max_patterns` / depth limits).
4. **Pattern Reordering (`order_patterns`):**
   - Sort active patterns (preserving optional leading `CHAIN_TEST`) by `effectiveness` (unique fault-detection yield per vector descending), `power` (minimum shift Hamming transition weight ascending), or `type`.

> **Layering Constraint:** `agent_mama/atpg/compactor.py` remains strictly Layer 2 (imports Python stdlib, Layer 0 `errors`, Layer 1 `core`, and sibling `atpg` modules; zero imports from `dft`, `sim`, `shell`, `agents`, or `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Compaction, Fill & N-Detect Models + Helpers (`agent_mama/atpg/compactor.py`)
1. Define configuration & report dataclasses:
   - `AtpgFillOptions`: `fill_mode: str = "random"` (`random | 0 | 1 | X | adjacent`), `seed: int = 1`, `low_power: bool = False`, `max_toggle_pct: float = 100.0`.
   - `CompactionOptions`: `compaction_mode: str = "auto"` (`off | dynamic | static | auto`), `dynamic_compaction: bool = True`, `static_compaction: bool = True`, `reverse_sim: bool = True`, `merge_effort: str = "medium"` (`low | medium | high`), `order_metric: str = "effectiveness"` (`effectiveness | power | none`).
   - `MultipleDetectionOptions`: `n_detect: int = 1`, `n_detect_depth: int = 1`.
   - `CompactionResult`: `original_count`, `compacted_count`, `reduction_pct`, `merged_cubes`, `dropped_redundant`, `detected_before`, `detected_after`, `shift_toggle_pct_before`, `shift_toggle_pct_after`, `pattern_set: PatternSet`.
2. **X-Fill & Low-Power Toggle Calculator:**
   - `apply_atpg_fill(patterns, fill_opts, ...)`: converts `'X'` positions in `pi_values`, `scan_loads`, and `frames` according to `fill_mode` (`adjacent`/low-power carries forward last non-`'X'` bit to minimize transitions!).
   - `compute_shift_toggle_rate(patterns)`: computes exact % adjacent bit toggles across `scan_loads` + `pi_values` for power reporting and `order_patterns -metric power`.
3. **Pattern Compactor (`PatternCompactor`):**
   - `merge_compatible_cubes(patterns)`: merges compatible X-containing scan/PI vectors (`Pattern.pattern_type`, matching `cycles`/`procedure_name`, conflict-free `0`/`1`/`X` positions) cleanly in bounded `O(P^2)` passes (respecting `merge_effort`), before calling `apply_atpg_fill` if requested.
   - `reverse_order_compact(flat_model, faults, patterns, ...)`: preserves `CHAIN_TEST`, simulates candidate patterns in reverse order (and verifies forward against fresh fault list), keeping ONLY patterns contributing at least one previously uncovered `DS` fault — guaranteed **0% fault coverage loss**!
   - `compact_patterns(...)`: runs cube merging -> fill -> reverse-order compaction + expected response refresh, reporting `CompactionResult` cleanly.
4. **Pattern Reordering (`order_pattern_set`) & N-Detect (`MultipleDetectionRunner`):**
   - `order_pattern_set(...)`: reorders `patterns` by greedy/per-pattern `effectiveness` (`DS` contribution) or ascending `shift_toggle_pct` (`power`).
   - `MultipleDetectionRunner.generate_n_detect(...)`: generates diverse detecting vectors for stuck/transition/sequential faults until `N`-detect goal is reached per fault (using distinct seeds / X-complement perturbation / dynamic exclusion of prior vector signatures) and returns `n_detect_hit_rate_pct` & `min_detections_achieved`.

### Step 2: `PodemGenerator` Cube Preservation & `AtpgEngine` Integration (`agent_mama/atpg/podem.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`)
1. Allow `PodemOptions.x_fill_mode = "X"` cleanly to keep raw `'X'` don't-care bits inside generated PODEM cubes (while filling temporary `X`s deterministically ONLY inside a scratch clone for collateral simulation, OR simulating `4`-value `'X'` natively in `BitParallelFaultSimulator` — note `BitParallelFaultSimulator` ALREADY handles `'X'` natively in `Word4`!). Wait: verify that `'X'` in `Pattern` simulates with 0 loss in `BitParallelFaultSimulator` (`pack_pattern_batch` natively encodes `'X'`!). When `dynamic_compaction=True` or `static_compaction=True` is enabled in `AtpgEngine`:
   - Temporarily keep `'X'` cubes during generation when appropriate, run `PatternCompactor.compact_patterns(...)` at the end of `create_patterns`, then apply the configured `set_atpg_fill` policy (`random`/`0`/`1`/`X`/`adjacent`) and re-verify expected responses!
2. Extend `AtpgOptions` (`fill: AtpgFillOptions`, `compaction: CompactionOptions`, `multi_detect: MultipleDetectionOptions`) and `AtpgRunReport` (`compaction_result`, `n_detect_summary`), appending a `"Compaction"` `AtpgProgressRow` when compaction reduces patterns and running `MultipleDetectionRunner` when `n_detect > 1`.
3. Export all Phase 57 classes and functions in `agent_mama/atpg/__init__.py`.

### Step 3: Shell Commands (`agent_mama/shell/dispatcher.py`)
Register switches & handlers in `CommandDispatcher`:
- `set_atpg_fill` (`mode` / `-fill`: `random | x | 0 | 1 | adjacent`, `-seed S`) + `get_atpg_x_fill_seed`
- `set_atpg_power_options` (`-low_power on|off`, `-max_toggle F`) / `get_atpg_power_options`
- `compress_patterns` (`-effort low|medium|high`, `-reverse_sim on|off`, `-static on|off`, `-dynamic on|off`)
- `order_patterns` (`-metric effectiveness|power|none`)
- `set_multiple_detection` (`count` / `-count N`, `-depth D`) / `get_multiple_detection` / `get_atpg_n_detect_depth`
- `get_atpg_compaction_mode` / `get_atpg_dynamic_compaction` / `get_atpg_static_compaction` / `get_atpg_reverse_sim` / `get_atpg_pattern_order_metric` / `get_atpg_merge_effort`
- Sync `x_fill_mode` across `podem`, `sequential`, `transition`, and `fill` options consistently!

### Step 4: Verification (`tests/test_phase57_compactor.py`) & Regression
1. **Static & Reverse-Order Compaction (`M071`):**
   - Multi-cone circuit with intentionally redundant/mergeable random + uncompacted `X`-cube PODEM vectors: verify `compress_patterns` merges compatible cubes AND drops redundant vectors via reverse-order simulation — proving **significant reduction (`>= 30-50%` fewer patterns)** with **zero lost `DS` detections (`detected_after == detected_before`)**!
2. **`set_atpg_fill` & Low-Power Adjacent Fill (`M071`):**
   - Verify `X`, `0`, `1`, `random`, and `set_atpg_power_options -low_power on` (adjacent fill) produce exact expected bitstrings, with adjacent fill strictly lowering scan-shift toggle % compared to random fill, and `order_patterns -metric power|effectiveness` ordering deterministically.
3. **`set_multiple_detection` (`N`-Detect = 3):**
   - Verify `set_multiple_detection 3` generates multiple distinct detecting vectors (`N >= 3` per testable fault) across combinational/scan faults.
4. **End-to-End Shell & Layer Isolation:**
   - Full `patterns -scan` flow (`create_patterns -auto`, `compress_patterns`, `order_patterns`, `report_patterns -summary`, `simulate_patterns`) + `test_phase01_architecture.py` + `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/compactor.py` (new)
- `agent_mama/atpg/atpg_engine.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase57_compactor.py` (new)
