# Phase 53 Implementation Plan: Random Pattern Simulation & Chain Test Pattern Generator

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 53 — Random Pattern Simulation & Chain Test Pattern Generator
> **Milestones Covered:** `M067`
> **Status:** Completed (Verified `tests/test_phase53_random_chain_test.py`, full suite 199/199 OK)
> **Primary Modules:** `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Stage H's **Chain Test** generator, **Phase 1 Random Pattern Fault-Simulation** loop, and **Tessent progress-table reporting** under `agent_mama/atpg/atpg_engine.py` (**Milestone M067**):
1. Generate Tessent's initial **Chain Test** pattern (`PatternType.CHAIN_TEST`, default repeating `00110011...` via `set_chain_test`) across all configured `ScanMode` chains, accounting for chain length and `inversion_count` parity.
2. Implement Phase 1 Random Pattern ATPG (`create_patterns` Phase 1 and `simulate_patterns -source random`) generating 64-bit random `PI` + scan-chain `0`/`1` stimuli respecting constrained `PI`s/clocks, evaluating good-circuit `PO` / scan-unload responses, simulating via `BitParallelFaultSimulator`, retaining effective detecting vectors, and terminating automatically once a 64-vector pass detects `< 0.5%` (`min_detect_pct`) of remaining undetected faults.
3. Automatically skip Phase 1 random pattern generation when active ATPG constraints (`input_constraints` / `cell_constraints`) or bus-contention prevention (`set_contention_handling`) are enabled, matching Tessent semantics.
4. Wire `set_chain_test` / `get_chain_test`, `set_random_patterns` / `get_random_patterns`, `set_contention_handling` / `get_contention_handling`, `create_patterns`, `simulate_patterns -source random`, `report_patterns`, and `delete_patterns` in `patterns -scan`.

> **Layering Constraint:** `agent_mama/atpg/atpg_engine.py` stays strictly Layer 2 (imports stdlib, `agent_mama.errors`, `agent_mama.core`, and sibling `atpg.fault_manager` / `atpg.bit_parallel_sim`; zero imports from `dft`, `sim`, `shell`, `agents`, or `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: ATPG Configuration Models & Chain Test Generator (`agent_mama/atpg/atpg_engine.py`)
1. Define configuration & report dataclasses:
   - `ChainTestOptions` (`enabled: bool = True`, `sequence: str = "0011"` validated `'0'`/`'1'` non-empty).
   - `RandomPatternOptions` (`enabled: bool = True`, `batch_size: int = 64`, `max_passes: int = 16`, `min_detect_pct: float = 0.5`, `seed: int = 1`, `skip_on_constraints: bool = True`).
   - `ContentionHandlingOptions` (`mode: str = "off"` in `{"off", "report", "prevent", "abort"}`, `skip_random_on_contention: bool = True`).
   - `AtpgOptions` aggregating `chain_test`, `random`, and `contention`.
   - `AtpgProgressRow` (`stage`, `pass_num`, `patterns_tried`, `patterns_kept`, `faults_remaining`, `detected_ds`, `pass_eff_pct`, `test_coverage_pct`, `fault_coverage_pct`).
   - `AtpgRunReport` (`pattern_set`, `progress_rows`, `skipped_random_reason`, `statistics`, `format_progress_table()`).
2. Implement `generate_chain_test_pattern(...)`:
   - Tiles `sequence` (default `"0011"`) across each `ScanChain`'s `length` (`ch.element_gate_ids`).
   - Computes expected `scan_unloads[ch.name]` accounting for `ch.inversion_count % 2 == 1` bit inversion.
   - Emits `Pattern(pattern_id=0, pattern_type=PatternType.CHAIN_TEST, pi_values=clock_off_pi_vec, scan_loads=..., scan_unloads=..., cycles=max_len + 1)`.

### Step 2: Random Stimulus Generation, Good-Circuit Capture & Phase 1 Fault-Sim Loop (`agent_mama/atpg/atpg_engine.py`)
1. Implement deterministic PRNG random vector synthesis (`_synthesize_random_patterns`):
   - Resolves constrained/tied `PI`s and clock off-states (`tied_pi_values`, `clock_off_states`); fills all remaining free `PI`s with `'0'`/`'1'`.
   - Generates random scan-chain load bits respecting any constrained scan cells (`tied_gate_values` on `ScanChain.element_gate_ids`).
   - Computes fault-free `good` responses (`PO` -> `po_expected`, `DFF` D-pin -> `scan_unloads`) via `BitParallelFaultSimulator`'s packed evaluation helper (`compute_good_responses`) so every retained `Pattern` is complete and self-checking.
2. Implement Phase 1 Random ATPG loop (`AtpgEngine.run_phase1_random` / `AtpgEngine.create_patterns`):
   - Guard check: If `has_constraints` or `contention_active` (`options.contention.mode in ("prevent", "abort")`) and `skip_on_constraints`, skip random passes and record `skipped_random_reason`.
   - Otherwise, run passes `1..max_passes` of `batch_size` (64) vectors through `BitParallelFaultSimulator`:
     - Keep ONLY effective patterns whose `pattern_id` appears in newly `DS`-detected faults (assigning sequential final `pattern_id`s).
     - Record `AtpgProgressRow` with `pass_eff_pct = (ds_pass / max(1, nd_before)) * 100.0` and updated `FaultStatistics`.
     - Stop immediately if `nd_after == 0` OR `pass_eff_pct < options.random.min_detect_pct` (`< 0.5%` cutoff).
3. Implement `AtpgEngine.simulate_random(...)` for `simulate_patterns -source random [-patterns N] [-seed S]`: runs fixed-count 64-bit random fault-simulation batches directly against the active fault list without compaction filtering unless requested.
4. Format authentic Tessent tabular progress output in `AtpgRunReport.format_progress_table()` and export all Phase 53 classes/functions from `agent_mama/atpg/__init__.py`.

### Step 3: Dispatcher Commands (`agent_mama/shell/dispatcher.py`)
1. Instantiate `self.atpg_engine = AtpgEngine()` on `CommandDispatcher` and expose `self.atpg_engine` on `TessentShellRuntime`.
2. Add `COMMAND_SWITCH_SPECS` and handlers in `patterns -scan`:
   - `set_chain_test` (`[enabled] [-sequence 0011] [-on | -off]`) & `get_chain_test`
   - `set_random_patterns` (`[-enabled on|off] [-max_passes N] [-min_detect_pct F] [-batch_size N] [-seed N]`) & `get_random_patterns`
   - `set_contention_handling` (`[mode] [-bus off|report|prevent|abort]`) & `get_contention_handling`
   - `create_patterns` (`[-auto] [-chain_test on|off] [-random on|off]`) — ensures `FlatModel` + fault list (`create_faults` if empty), extracts tied/clock-off/constraint maps cleanly into core types, runs `self.atpg_engine.create_patterns(...)`, stores `self.session.pattern_set`, updates `self.session.faults` & `self.session.unsaved_patterns = True`, and returns the formatted progress table.
   - Extend `simulate_patterns -source random` (`-patterns N`, `-seed S`) to call `self.atpg_engine.simulate_random(...)`.
   - `report_patterns` (`[-summary | -type <kind>]`) & `delete_patterns`.

### Step 4: Verification (`tests/test_phase53_random_chain_test.py`) & Regression
1. Test `generate_chain_test_pattern`: `00110011...` generation across multiple scan chains, odd-length chaining, and inversion parity flipping on `scan_unloads` (`M067`).
2. Test `AtpgEngine` Phase 1 random pass on multi-level combinational + scan circuits: verify high bulk `DS` fault detection, `< 0.5%` pass-effectiveness stopping rule, effective-pattern filtering, self-checking `po_expected` / `scan_unloads` values, and Tessent progress table formatting (`M067`).
3. Test constraint & contention skipping: verify Phase 1 random simulation is skipped cleanly when `add_input_constraints` / `set_contention_handling` prevent-mode is active.
4. Test end-to-end `patterns -scan` flow (`set_chain_test`, `set_random_patterns`, `create_patterns`, `simulate_patterns -source random`, `report_patterns`, `report_fault_classes`, `delete_patterns`) and verify strict Layer 2 isolation via `test_phase01_architecture.py` + full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/atpg_engine.py` (new)
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase53_random_chain_test.py` (new)
