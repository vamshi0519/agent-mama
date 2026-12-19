# Phase 59 Implementation Plan: Verilog Self-Checking Testbench Writer (Parallel & Serial)

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage I — Pattern Format Writers & Round-Trip Parsers (Phases 59–64)
> **Phase:** Phase 59 — Verilog Self-Checking Testbench Writer (Parallel & Serial)
> **Milestones Covered:** `M075`
> **Status:** Completed
> **Primary Modules:** `agent_mama/atpg/verilog_tb_writer.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Kick off **Stage I (Pattern Format Writers & Round-Trip Parsers)** by implementing a complete Tessent-compatible **Verilog Self-Checking Testbench Writer** (**Milestone M075**):
1. **Multi-File Testbench Bundle (`agent_mama/atpg/verilog_tb_writer.py`):**
   - Given a `PatternSet`, `DesignIR`, `FlatModel`, `ScanMode` definitions, `TestProcedureFile` timing/procedures, and active `ParameterFileDocument` (Appendix A `.param` settings), generate all five coordinated simulation artifacts from `write_patterns <pat>.v -verilog [-parallel | -serial]`:
     - `<pat>.v` — Self-checking Verilog testbench instantiating the top-level DUT, driving PI stimulus, sampling expected PO responses, executing parallel pre-load / serial scan shift cycles, running `chain_test` and `scan` pattern sets, tracking PASS/FAIL mismatch counters, and embedding simulation monitors + VCD/FSDB hooks.
     - `<pat>.v.<N>.vec` — Chunked ASCII vector files (`<pat>.v.0.vec`, `<pat>.v.1.vec`, ...) encoding per-pattern PI/PO/scan-load/scan-unload records (`type`, `id`, `cycles`, `clocks`, `pi`, `po`, `loads`, `unloads`) bounded by `-MAXloads`.
     - `<pat>.v.cfg` — Structured testbench configuration manifest recording design top module, mode (`parallel`/`serial`), clock periods, chain topology, selected pattern range, sampling stride, padding policy, chunk count/file table, and enabled debug monitors (supporting `+CONFIG=<file>` overrides in Stage J).
     - `<pat>.v.po.name` — Index-to-hierarchical PO port lookup table (`<idx> <po_name>`) for automated mismatch attribution.
     - `<pat>.v.chain.name` — Ordered scan chain & scan cell instance/bit-index map (`<chain_name> <bit_idx> <hier_instance> <q_pin>`) powering `SIM_PARALLEL_MONITOR` and `SIM_SHIFT_DEBUG`.
2. **Tessent Simulation Plusargs, Monitors & Dump Hooks:**
   - Emit `$test$plusargs` / `$value$plusargs` controls for `STARTPAT=<n>`, `ENDPAT=<n>`, `CHAINTEST`, `END_AFTER_SETUP`, `SKIP_SETUP`, and `CONFIG=<path>`.
   - Support Appendix A `.param` toggles seamlessly (retaining full backwards compatibility with Phase 34 `test_phase34_scandef_param.py` checks):
     - `SIM_TIMESCALE`, `SIM_DUMPFILE_PATH`, `SIM_DUMP_FORMAT` (`vcd` / `fsdb`), `SIM_PARAM_INITIALIZE` / `VERILOG_PARAM_INITIALIZE`, `VERILOG_KEEP_X_STROBE`, `ALL_EXCLUDE_UNUSED`.
     - `SIM_CLOCK_MONITOR` — emits clock period checking blocks (1% period tolerance, `TESSENT_CLOCK_MONITOR_CYCLES`, `[CLK_MON]`) for every declared clock/capture clock.
     - `SIM_PARALLEL_MONITOR` — emits parallel load/unload shadow monitor hooks (`[PARALLEL_MON]`) validating internal scan-cell states during serial/parallel simulation.
     - `SIM_SHIFT_DEBUG` — emits cycle-accurate serial shift logging (`[SHIFT_DEBUG]`) for pinpointing failing scan-cell indices and shift cycles.
3. **Full `write_patterns` Filtering, Slicing, Chunking & Padding Switches (`dispatcher.py` / `commands_atpg_sim.py`):**
   - Extend `write_patterns` switch schema & execution:
     - `-parallel` / `-serial` (default `-parallel` unless `-serial` is specified)
     - `-Begin <int>` / `-End <int>` (inclusive pattern index bounds; default `0..len-1`)
     - `-Sample <int>` (keep every `N`th pattern within `[Begin..End]`; default `1`)
     - `-pattern_sets <tokens>` (filter by `chain` [`PatternType.CHAIN_TEST`] and/or `scan` [scan/seq/transition patterns])
     - `-MAXloads <int>` (max scan loads/patterns per `.v.<N>.vec` chunk; creates multiple sequential `.vec` chunks when exceeded)
     - `-NOPadding` | `-PAD0` | `-PAD1` (chain bit padding rule when normalizing uneven scan chain vectors against `chain.length` / `max_chain_len`)
     - `-exclude_unused <signals>`, `-replace` (`CONS-004` error when destination exists without `-replace`).

> **Layering Constraint:** `agent_mama/atpg/verilog_tb_writer.py` is **Layer 2** (`agent_mama/atpg/`): depends solely on Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `atpg` modules. Never import `dft`, `sim`, `shell`, `agents`, or `ui`. All CLI command translation stays in Layer 3 (`agent_mama/shell/commands_atpg_sim.py` and `agent_mama/shell/dispatcher.py`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Data Models & Options (`agent_mama/atpg/verilog_tb_writer.py`)
1. Define immutable option & result dataclasses:
   - `VerilogTestbenchOptions`:
     - `serial: bool = False`
     - `begin: int | None = None`
     - `end: int | None = None`
     - `sample: int = 1`
     - `pattern_sets: tuple[str, ...] = ("chain", "scan")`
     - `max_loads: int | None = None`
     - `padding: str = "pad0"` (`"none"` / `"pad0"` / `"pad1"`)
     - `exclude_unused: tuple[str, ...] = ()`
     - `replace: bool = False`
     - Optional `ParameterFileDocument` overrides (`timescale`, `dumpfile_path`, `dump_format`, `clock_monitor`, `parallel_monitor`, `shift_debug`, `keep_x_strobe`, `param_initialize`, `exclude_unused_param`, `verilog_header`).
   - `VerilogTestbenchBundle`:
     - `verilog_path: Path`
     - `vec_paths: tuple[Path, ...]`
     - `cfg_path: Path`
     - `po_name_path: Path`
     - `chain_name_path: Path`
     - `pattern_count: int`, `chain_pattern_count: int`, `scan_pattern_count: int`
     - `format_summary() -> str`

### Step 2: Pattern Selection, Padding & Vector Chunking (`agent_mama/atpg/verilog_tb_writer.py`)
1. Implement deterministic pattern filter & slice pipeline `_select_and_prepare_patterns(...)`:
   - Respect `-pattern_sets` (`chain` keeps `PatternType.CHAIN_TEST`, `scan` keeps `BASIC_SCAN` / `CLOCK_SEQUENTIAL` / `MULTIPLE_LOAD` / `LOC_TRANSITION` / `LOS_TRANSITION` / `EXTERNAL`).
   - Slice by `-Begin` / `-End` (validating bounds cleanly via `TessentCommandError` on invalid negative range or `Sample < 1`) and stride by `-Sample`.
   - Map `pi_order`, `po_order`, and `chain_order` from `PatternSet` / `DesignIR`, pruning `-exclude_unused` signals when `ALL_EXCLUDE_UNUSED` is enabled or explicitly passed on CLI.
   - Apply scan-chain vector padding/normalization (`-NOPadding`, `-PAD0`, `-PAD1`) against configured chain lengths and `VERILOG_KEEP_X_STROBE` (`X` vs `?` expectation masking).
2. Split prepared vectors into `vec_chunks` of size `-MAXloads` (or single chunk `.<0>.vec` if unset or `max_loads >= count`).

### Step 3: Sidecar Artifact Writers & Self-Checking Verilog Generator (`agent_mama/atpg/verilog_tb_writer.py`)
1. Emit `<pat>.v.<N>.vec`:
   - Structured deterministic blocks per vector (`BEGIN_VECTOR id=<k> type=<ptype> set=<chain|scan> cycles=<c> clocks=<csv>`, `PI <bits>`, `PO_EXP <bits>`, `LOAD <chain>=<bits>`, `UNLOAD <chain>=<bits>`, plus multi-frame transition vectors when `pat.frames` is populated) for human readability and zero-ambiguity native Stage J execution.
2. Emit `<pat>.v.cfg`:
   - Key/value manifest listing `TOP_MODULE`, `MODE=parallel|serial`, `TOTAL_PATTERNS`, `CHAIN_PATTERNS`, `SCAN_PATTERNS`, `MAXLOADS`, `PADDING`, `BEGIN`, `END`, `SAMPLE`, `PATTERN_SETS`, `TIMESCALE`, `CLOCK_PERIODS`, `VEC_FILES`, `PO_NAME_FILE`, `CHAIN_NAME_FILE`, and monitor flags (`SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`).
3. Emit `<pat>.v.po.name` & `<pat>.v.chain.name`:
   - `<pat>.v.po.name`: index, PO port name, width/bit mapping.
   - `<pat>.v.chain.name`: chain name, scan-in/scan-out/scan-enable ports, and every scan cell index + `hier_instance` (and DFF gate ID if `FlatModel` is attached).
4. Render & write `<pat>.v`:
   - Top `` `timescale `` directive, parameter block (`TOTAL_PATTERNS`, `SERIAL_MODE`, `STARTPAT`, `ENDPAT`), `reg`/`wire` declarations matching filtered PIs/POs (ensuring excluded PIs are not emitted as `reg <sig>;`), DUT instantiation with positional/named port connections from `DesignIR.get_top_module()`.
   - `$dumpfile` / `$dumpvars` or `$fsdbDumpfile` / `$fsdbDumpvars` when `SIM_DUMPFILE_PATH` is configured.
   - Plusarg initialization block reading `+STARTPAT=`, `+ENDPAT=`, `+CHAINTEST`, `+END_AFTER_SETUP`, `+SKIP_SETUP`, and `+CONFIG=`.
   - Clock Period Monitoring (`[CLK_MON]`, `TESSENT_CLOCK_MONITOR_CYCLES`, 1% period tolerance check using `clocks` attributes from `DesignIR` / `TestProcedureFile`).
   - Serial scan shift loop / parallel backdoor load-unload tasks (`SIM_PARALLEL_MONITOR` `[PARALLEL_MON]` and `SIM_SHIFT_DEBUG` `[SHIFT_DEBUG]` hooks) + PO compare loop + final `TEST PASSED` / `ERRORS = %0d` summary + `$finish`.
5. Enforce `-replace` check (`ConstraintError(..., code="CONS-004")`) before writing any file in the bundle so existing testbenches/sidecars are never clobbered unintentionally.
6. Export `VerilogTestbenchOptions`, `VerilogTestbenchBundle`, `write_verilog_testbench`, and `render_verilog_testbench_source` from `agent_mama/atpg/__init__.py`.

### Step 4: Shell Command & Dispatcher Integration (`agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`)
1. Add `execute_write_patterns(dispatcher, parsed)` in `agent_mama/shell/commands_atpg_sim.py`:
   - When `-verilog` (or default Verilog format) is selected, construct `VerilogTestbenchOptions` merging `dispatcher.paramfile.document` + CLI switches (`-parallel`, `-serial`, `-Begin`, `-End`, `-Sample`, `-pattern_sets`, `-MAXloads`, `-NOPadding`, `-PAD0`, `-PAD1`, `-exclude_unused`, `-replace`) and invoke `write_verilog_testbench(...)` with `dispatcher.session.pattern_set`, `design=dispatcher.session.design`, `flat_model=dispatcher.session.flat_model`, `scan_modes=list(dispatcher.session.scan_modes.values())`, `test_proc=dispatcher.session.test_proc`, `param_doc=dispatcher.paramfile.document`.
   - Preserve `-stil`, `-wgl`, and `-ascii` routing to `dispatcher.paramfile.write_patterns(...)`.
2. Update `write_patterns` switch definitions and `_h_write_patterns` in `agent_mama/shell/dispatcher.py` to accept all Phase 59 switches (`-Begin`, `-End`, `-Sample`, `-pattern_sets`, `-MAXloads`, `-NOPadding`, `-PAD0`, `-PAD1`) cleanly and delegate to `execute_write_patterns`.

### Step 5: Verification (`tests/test_phase59_verilog_tb_writer.py`) & Regression Checks
1. Test both `-parallel` and `-serial` testbench bundle emission end-to-end on scan-inserted designs (`CHAIN_TEST` + `BASIC_SCAN` + `LOC`/`LOS` transition patterns) confirming all 5 artifacts (`.v`, `.v.<N>.vec`, `.v.cfg`, `.v.po.name`, `.v.chain.name`) exist and match the DUT ports, PO indices, and scan chain cell order.
2. Verify all Tessent plusargs (`STARTPAT`, `ENDPAT`, `CHAINTEST`, `END_AFTER_SETUP`, `SKIP_SETUP`, `CONFIG`), VCD/FSDB dump hooks, `SIM_CLOCK_MONITOR` (1% tolerance + `TESSENT_CLOCK_MONITOR_CYCLES`), `SIM_PARALLEL_MONITOR`, and `SIM_SHIFT_DEBUG` appear cleanly in the generated Verilog.
3. Verify `-Begin` / `-End` slicing, `-Sample` striding, `-pattern_sets` (`chain` vs `scan`), `-MAXloads` multi-file chunking (`.v.0.vec`, `.v.1.vec`, ...), and `-NOPadding` / `-PAD0` / `-PAD1` chain vector padding rules.
4. Verify existing Phase 34 (`test_phase34_scandef_param.py`), Phase 01 (`test_phase01_architecture.py`), and the full `tests/` suite pass with zero regressions.

---

## 3. Target Files
- `agent_mama/atpg/verilog_tb_writer.py` (new — `VerilogTestbenchOptions`, `VerilogTestbenchBundle`, `write_verilog_testbench`)
- `agent_mama/atpg/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`execute_write_patterns`)
- `agent_mama/shell/dispatcher.py` (`write_patterns` switch extensions & handler wiring)
- `tests/test_phase59_verilog_tb_writer.py` (new — M075 test suite)
