# Phase 64 Implementation Plan: External Pattern Grading (`simulate_patterns`, `verify_patterns`) & Stage I Closure

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage I — Pattern Format Writers & Round-Trip Parsers (Phases 59–64 Closure)
> **Phase:** Phase 64 — External Pattern Grading (`simulate_patterns`, `verify_patterns`)
> **Milestones Covered:** `M080`, `M081`, `M082`
> **Status:** Completed
> **Primary Modules:** `agent_mama/atpg/pattern_grader.py`, `agent_mama/atpg/__init__.py`, `agent_mama/atpg/verilog_tb_writer.py`, `agent_mama/atpg/stil_io.py`, `agent_mama/atpg/wgl_io.py`, `agent_mama/atpg/pattern_io.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Complete **Stage I (Pattern Format Writers & Round-Trip Parsers)** with external/BIST fault-grading controls, startup-cache pattern verification, global pattern filtering across all writers, and full Stage I regression closure (**Milestones M080, M081, M082**):
1. **Unified Pattern Grader & `-store_patterns` Control (`agent_mama/atpg/pattern_grader.py` — Milestone M080):**
   - Implement `grade_patterns(...)` (`GradingOptions`, `GradingResult`) backing `simulate_patterns [-source {internal|external|random|bist}] [-store_patterns {all|effective|none}] [-pattern_set <name>] [-patterns <N>] [-seed <N>]`:
     - **`external` / `internal`:** Evaluates loaded or generated patterns via `BitParallelFaultSimulator` (combinational/scan), `simulate_sequential_patterns` (multi-cycle / transparent latches / RAM), or `simulate_transition_patterns` (LOC/LOS + SDC masking), tracking per-pattern new fault detections so `-store_patterns effective` prunes non-contributing patterns cleanly!
     - **`bist`:** Runs deterministic PRPG/LFSR pseudo-random BIST pattern generation & fault grading (`-patterns N`, `-seed S`).
     - **`random`:** Grades deterministic PRNG random vectors (`simulate_random`).
     - **`-store_patterns {all|effective|none}`:** `all` preserves every pattern; `effective` retains only patterns contributing `>= 1` new fault detection (`DS+`); `none` computes fault statistics and marks detected faults without retaining pattern vectors in session memory.
2. **Startup Cache & Structural Validation (`verify_patterns` — Phase 64):**
   - Implement `verify_patterns_compatibility(...)` / `PatternVerificationReport` checking active `PatternSet` compatibility against `FlatModel`, `DesignIR`, `ScanMode` chains, and `TestProcedureFile`:
     - Verifies PI/PO pin counts and order names, chain counts/names/lengths, scan load/unload bit widths, capture clocks, and off-state startup cache signature consistency (`cache_status = "VERIFIED" | "HIT" | "MISMATCH"`).
     - Registers startup cache key cleanly on repeated verification runs and raises actionable errors (`CMD-004` / `CONS-004`) unless `-ignore_errors` is passed.
3. **Global Pattern Filtering Across All Writers (`set_pattern_filtering`, `get_pattern_filtering`, `-Range`/`-Begin`/`-End` — Milestone M081):**
   - Define `PatternFilterSpec` (`begin`, `end`, `range_spec`, `sample`, `pattern_sets`, `pattern_type`, `parse_range_spec`, `apply_pattern_filter`) shared across ALL Stage I writers (`verilog_tb_writer.py`, `stil_io.py`, `wgl_io.py`, `pattern_io.py`).
   - Add `set_pattern_filtering` and `get_pattern_filtering` shell commands plus `-Range <start:end|start-end|start..end>` switch on `write_patterns`.
   - Any active `set_pattern_filtering` setting automatically constrains subsequent `write_patterns` calls across **Verilog TB (`.v`), STIL (`.stil`), WGL (`.wgl`), ASCII (`.pat`), Binary (`.bin`), and PatDB (`.patdb`)**, with explicit CLI `-Range`/`-Begin`/`-End`/`-Sample`/`-pattern_sets` overriding cleanly per call.
4. **Stage I Closure Suite (`tests/test_phase64_stage_i_closure.py` — Milestone M082):**
   - Unified Stage I regression verifying `create_patterns` + `create_patterns_specification` + `process_patterns_specification` + all 6 `write_patterns` formats + global filtering (`set_pattern_filtering`, `-Range`, `-Begin`, `-End`) + `read_patterns` + `verify_patterns` + `simulate_patterns` (`external`, `bist`, `random`, `-store_patterns effective|none|all`) end-to-end.

> **Layering Constraint:** `agent_mama/atpg/pattern_grader.py` is **Layer 2** (`agent_mama/atpg/`): depends strictly on Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `atpg` modules. Never import `dft`, `sim`, `shell`, `agents`, or `ui`. CLI command dispatching remains strictly in Layer 3 (`agent_mama/shell/commands_atpg_sim.py` & `dispatcher.py`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Pattern Filtering, Grader & Startup-Cache Verifier (`agent_mama/atpg/pattern_grader.py`, `agent_mama/atpg/__init__.py`)
1. Implement `PatternFilterSpec` & `parse_range_spec(spec: str) -> tuple[int, int]`:
   - Parses `start:end`, `start-end`, `start..end`, or single index `idx` into validated 0-based inclusive `(begin, end)` bounds (raising `TessentCommandError` with `CMD-005` on negative/inverted/malformed ranges).
   - Provides `apply_pattern_filter(...)` filtering by `pattern_sets` (`chain`/`scan`), `pattern_type`, `begin..end` range, and `sample` stride cleanly.
2. Implement `GradingOptions`, `GradingResult`, and `grade_patterns(...)`:
   - Handles `-source {internal|external|random|bist}` and `-store_patterns {all|effective|none}`.
   - Tracks per-pattern `DS` contributions for `effective` pruning (evaluating combinational/scan patterns incrementally via `BitParallelFaultSimulator` or delegating transition/sequential grading cleanly so only detection-contributing patterns remain when `store_patterns == "effective"`, and preserving `CHAIN_TEST` if configured or keeping strictly effective vectors).
   - Generates deterministic LFSR/PRPG patterns for `-source bist`.
3. Implement `PatternVerificationReport` and `verify_patterns_compatibility(...)`:
   - Checks loaded `FlatModel` / `DesignIR` / `ScanMode` / `TestProcedureFile` alignment with active `PatternSet` (`pi_order`, `po_order`, `chain_order`, vector widths, chain lengths, clock off-state initialization compatibility), computes startup cache signature (`sha256` prefix of flat-model gates/clocks/scan-chains/procfile), tracks verified cache hits in `PatternGraderCache` / `dispatcher`, and returns detailed diagnostics.
4. Export `PatternFilterSpec`, `GradingOptions`, `GradingResult`, `PatternVerificationReport`, `parse_range_spec`, `apply_pattern_filter`, `grade_patterns`, and `verify_patterns_compatibility` from `agent_mama/atpg/__init__.py`.

### Step 2: Integrate Global Filtering & New Handlers in Writers & Shell (`commands_atpg_sim.py`, `dispatcher.py`)
1. Store `self.pattern_filter: PatternFilterSpec | None = None` and `self.pattern_verify_cache: dict[str, str] = {}` on `CommandDispatcher.__init__` (`dispatcher.py`).
2. Add `-store_patterns` (`enum ("all", "effective", "none")`) to `simulate_patterns`, `-Range` (`string`) to `write_patterns`, and register switches/handlers for `verify_patterns`, `set_pattern_filtering`, `get_pattern_filtering`, and `reset_pattern_filtering` in `dispatcher.py`.
3. In `commands_atpg_sim.py`:
   - Add `execute_simulate_patterns`, `execute_verify_patterns`, `execute_set_pattern_filtering`, `execute_get_pattern_filtering`, `execute_reset_pattern_filtering`.
   - Update `execute_write_patterns` to resolve effective `(begin, end, sample, pattern_sets)` by merging `dispatcher.pattern_filter` with explicit `-Range` / `-Begin` / `-End` / `-Sample` / `-pattern_sets` flags identically across **ALL** formats (`-verilog`, `-stil`, `-wgl`, `-ascii`, `-binary`, `-patdb`).
   - Update `ParameterFileManager.write_patterns` fallback? Wait: Phase 59–62 already handle all 6 formats directly in `execute_write_patterns` (`-verilog`, `-stil`, `-wgl`, `-ascii`, `-binary`, `-patdb`)!

### Step 3: Write Stage I Closure Regression Suite (`tests/test_phase64_stage_i_closure.py`)
1. **Milestone M080 — External & BIST Grading (`simulate_patterns` + `verify_patterns`):**
   - Load scan-inserted design (`soc_stage_i`), generate patterns, export to **STIL, WGL, ASCII `.pat`, Compact Binary, and `.patdb`**.
   - Reload each format via `read_patterns` -> run `verify_patterns` (checking cache hit on 2nd run and mismatch detection when scan chain / pin order is perturbed!) -> run `simulate_patterns -source external -store_patterns all`, `effective` (verify redundant/zero-detect duplicate vector gets pruned!), and `none` (verify `session.pattern_set` cleared while fault statistics remain recorded).
   - Exercise `simulate_patterns -source bist -patterns 32 -seed 99 -store_patterns effective` and verify non-zero fault detection & compact retention.
2. **Milestone M081 — Global Pattern Filtering (`set_pattern_filtering`, `-Range`, `-Begin`, `-End`):**
   - Apply `set_pattern_filtering -range 1:3` -> confirm `write_patterns` exports exact 3 patterns across `-verilog`, `-stil`, `-wgl`, `-ascii`, `-binary`, `-patdb`.
   - Override with `-Begin 0 -End 1` and explicit `-Range 2..4` cleanly, verify `get_pattern_filtering` output and `set_pattern_filtering -clear` reset.
3. **Milestone M082 — Full Stage I Regression:**
   - End-to-end flow running scan insertion -> `create_patterns_specification` / `process_patterns_specification` -> all 6 pattern writers -> `read_patterns` round-trip -> `verify_patterns` -> `simulate_patterns -source external`, followed by `test_phase01_architecture.py` and the complete `python -m unittest discover -s tests` suite.

---

## 3. Target Files
- `agent_mama/atpg/pattern_grader.py` (new — `PatternFilterSpec`, `GradingOptions`, `GradingResult`, `PatternVerificationReport`, `parse_range_spec`, `grade_patterns`, `verify_patterns_compatibility`)
- `agent_mama/atpg/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`execute_simulate_patterns`, `execute_verify_patterns`, `execute_*_pattern_filtering`, merged `execute_write_patterns` filter resolution)
- `agent_mama/shell/dispatcher.py` (`-store_patterns`, `-Range`, `verify_patterns`, `set_pattern_filtering`, `get_pattern_filtering`, `reset_pattern_filtering`)
- `tests/test_phase64_stage_i_closure.py` (new — M080, M081, M082 tests)
