# Phase 61 Implementation Plan: WGL (Wave Generation Language) Writer & Round-Trip Parser

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage I — Pattern Format Writers & Round-Trip Parsers (Phases 59–64)
> **Phase:** Phase 61 — WGL (Wave Generation Language) Writer & Round-Trip Parser
> **Milestones Covered:** `M077`
> **Status:** Completed
> **Primary Modules:** `agent_mama/atpg/wgl_io.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement complete **WGL (Wave Generation Language)** emission (`-parallel` and `-serial`) and validating round-trip parsing (`read_patterns`) (**Milestone M077**):
1. **WGL Emitter (`agent_mama/atpg/wgl_io.py`):**
   - Generates full WGL files (`waveform`, `signal`, `timeplate`, `scanchain`, `pattern`, `vector`, `end ;`) for `CHAIN_TEST`, `BASIC_SCAN`, sequential, and transition (`LOC`/`LOS`) `PatternSet` objects:
     - `waveform <top_module> ;` header + `# FAULT_MODEL=<ftype> MODE=<mode> WGL_MODE=<parallel|serial>` metadata comments.
     - Honors all Appendix A `.param` settings from `ParameterFileDocument` (keeping Phase 34 `test_m043` assertions 100% green): `WGL_HEADER_TEXT`, `WGL_TIMEUNIT`, `WGL_MAX_CYCLE_PER_PATTERN`, `ALL_EXCLUDE_UNUSED` (pruning signals cleanly from `signal` block and PI/PO bit projections).
     - `signal ...` block listing every active `input`, `inout`, and `output` signal (honoring `DesignIR` widths/names).
     - `timeplate tp_default period <P>ns ;` defining PI drive, clock pulse (`0 -> 1 -> 0`), and PO strobe edges derived from `DesignIR` / `TestProcedureFile`.
     - `scanchain` declarations mapping every chain (`<name> [ <scan_in> , <cell0> , ... , <scan_out> ] ;`) with chain length and scan cells from `ScanMode` / `FlatModel`.
     - **`-parallel` mode:** emits compact scanstate + parallel capture `vector` entries (`scanstate [ ch=<load_bits> -> <unload_bits> ]` + `vector (<tp>) := [ "<pi>" , "<po>" ] ;`), splitting long patterns cleanly under `WGL_MAX_CYCLE_PER_PATTERN` / `-MAXloads` if specified.
     - **`-serial` mode:** unrolls every `scan_load` / `scan_unload` bit across explicit cycle-by-cycle shift `vector` rows (pulsing scan clock + asserting `scan_enable` + shifting `scan_in` bits / strobing `scan_out` bits per cycle), followed by functional capture cycle `vector` rows (supporting multi-frame sequential/transition sequences cleanly).
   - Supports `-Begin`, `-End`, `-Sample`, `-pattern_sets`, `-NOPadding`/`-PAD0`/`-PAD1`, `-exclude_unused`, and `-replace` (`CONS-004` overwrite guard).
2. **Validating Round-Trip WGL Parser (`read_patterns <file> [-wgl]`):**
   - Tokenizes and parses WGL (`waveform`, `signal`, `timeplate`, `scanchain`, `pattern`, `scanstate`, `vector`, comments/metadata) into `WglDocument` + reconstructed `PatternSet`.
   - Validates signal names & directions against loaded `DesignIR` top module ports (handling bit-indexed scalar pins like `ts_si[0]` safely), `scanchain` names & chain lengths against `ScanMode`, and `vector` / `scanstate` bit widths (for both parallel and serial shift unrolls!).
   - Correctly collapses serial shift-cycle sequences or parallel `scanstate` blocks back into canonical `Pattern` objects (`pi_values`, `po_expected`, `scan_loads`, `scan_unloads`, `capture_clocks`, `cycles`, `frames`, `pattern_type`).
3. **Round-Trip Grading Parity (`M077`):**
   - Reloading `-parallel` or `-serial` WGL via `read_patterns` and executing `simulate_patterns -source external` grades to **identical** `DS`, `Test Coverage (%)`, and `Fault Coverage (%)` as the original ATPG pattern set across Stuck-At and Transition fault models.

> **Layering Constraint:** `agent_mama/atpg/wgl_io.py` is **Layer 2** (`agent_mama/atpg/`): depends solely on Python stdlib, Layer 0 (`agent_mama.errors`), Layer 1 (`agent_mama.core`), and sibling `atpg` modules. Never import `dft`, `sim`, `shell`, `agents`, or `ui`. CLI routing resides strictly in Layer 3 (`commands_atpg_sim.py` / `dispatcher.py`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: WGL Options, IR Models & Emitter (`agent_mama/atpg/wgl_io.py`)
1. Define dataclasses:
   - `WglOptions`: `serial: bool = False`, `begin: int | None = None`, `end: int | None = None`, `sample: int = 1`, `pattern_sets: tuple[str, ...] = ("chain", "scan")`, `padding: str = "pad0"`, `exclude_unused: tuple[str, ...] = ()`, `replace: bool = False`, plus optional `.param` overrides (`header_text`, `timeunit`, `max_cycle_per_pattern`, `exclude_unused_param`).
   - `WglSignal`, `WglScanChain`, `WglDocument`, `WglWriteResult`.
2. Implement `render_wgl_text(...)` and `write_wgl_patterns(...)`:
   - Reuses `_resolve_pin_orders`, `_normalize_chain_vec`, `_collect_clock_periods`, and `_param_get` from `verilog_tb_writer` (avoiding logic duplication).
   - Emits `waveform`, comments (`# WGL_HEADER_TEXT`, `# ALL_EXCLUDE_UNUSED`, `# WGL_MAX_CYCLE_PER_PATTERN = ...`), `timeunit`, `signal`, `timeplate`, `scanchain`, `pattern`, `-parallel` or `-serial` `vector` sequences, and `end ;`.
   - Enforces `-replace` overwrite guard (`ConstraintError(..., code="CONS-004")`).

### Step 2: WGL Parser, Validator & Serial/Parallel Reconstructor (`agent_mama/atpg/wgl_io.py`, `agent_mama/atpg/__init__.py`)
1. Implement `parse_wgl_text(text, *, filename="<wgl>") -> WglDocument`:
   - Parses `waveform`, `timeunit`, `signal` (`input`/`output`/`inout` lists), `timeplate`, `scanchain` definitions, `#` metadata annotations (`FAULT_MODEL`, `MODE`, `PAT`, `FRAME_JSON`, `UNLOAD`), parallel `scanstate` + `vector (...) := [ "<pi>" , "<po>" ]`, AND serial cycle-by-cycle shift blocks (`shift_cycle <k>` / `scan_shift` vectors + capture `vector`).
   - Validates every `vector` PI/PO bitstring against parsed `input`/`output` signal counts and validates `scanstate`/shift bit lengths against declared `scanchain` cell lengths (`CONS-004`).
2. Implement `read_wgl_patterns(wgl_path, *, design=None, scan_modes=(), ignore_errors=False) -> tuple[PatternSet, WglDocument]`:
   - Validates `WglSignal` names/directions against `DesignIR` top module ports (supporting scalar `[0]` slices cleanly) and validates `WglScanChain` names & lengths against configured `ScanMode` chains.
   - Reconstructs canonical `PatternSet` (`pi_order`, `po_order`, `chain_order`, `patterns`) for both `-parallel` and `-serial` WGL sources.
3. Export `WglOptions`, `WglSignal`, `WglScanChain`, `WglDocument`, `WglWriteResult`, `render_wgl_text`, `write_wgl_patterns`, `parse_wgl_text`, and `read_wgl_patterns` from `agent_mama/atpg/__init__.py`.

### Step 3: Shell Wiring (`agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`)
1. In `execute_write_patterns`:
   - Route `-wgl` through `write_wgl_patterns(...)` (or `render_wgl_text(...)` if `file` is omitted), forwarding `-parallel`/`-serial`, `-Begin`, `-End`, `-Sample`, `-pattern_sets`, padding, `-exclude_unused`, `-replace`, and `dispatcher.paramfile.document`.
2. In `execute_read_patterns`:
   - Enable `fmt == "wgl"` (auto-detected via `-wgl`, `.wgl` extension, or `waveform <name>` header), calling `read_wgl_patterns(...)`, assigning `dispatcher.session.pattern_set`, clearing `unsaved_patterns`, and logging `// Note: read_patterns: loaded <N> pattern(s) (format=WGL-<mode>, chains=<C>, validation=PASS).`.

### Step 4: Verification (`tests/test_phase61_wgl_io.py`) & Regression Checks
1. **Parallel & Serial WGL Emission (`M077`):**
   - Verify `write_patterns <file>.wgl -wgl -parallel` and `-serial` emit valid `waveform`, `signal`, `timeplate`, `scanchain`, `pattern`, `vector`, and `end ;` syntax; verify `-serial` expands multi-cycle shift `vector` entries (`>= chain_length` cycles per scan pattern) while `-parallel` emits compact `scanstate` + capture vectors.
2. **Round-Trip Validation & Grading Parity (`M077`):**
   - Export both `-parallel` and `-serial` WGL for Stuck-At and Transition patterns -> reload via `read_patterns` -> execute `simulate_patterns -source external` -> assert **exact identical** `DS`, `Test Coverage (%)`, and `Fault Coverage (%)`!
   - Also verify serial WGL *without* `scanstate` hints (pure unrolled serial shift vectors) reconstructs exact `scan_loads` / capture `pi_values` cleanly, and verify validation rejections on unknown signals, chain length mismatches, and malformed vector widths.
3. **Full Regression:**
   - Re-verify `test_phase34_scandef_param.py` (`test_m043` WGL checks), `test_phase59_verilog_tb_writer.py`, `test_phase60_stil_io.py`, `test_phase01_architecture.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/wgl_io.py` (new — `WglOptions`, `WglDocument`, `render_wgl_text`, `write_wgl_patterns`, `parse_wgl_text`, `read_wgl_patterns`)
- `agent_mama/atpg/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`execute_write_patterns` `-wgl` routing & `execute_read_patterns` WGL loader)
- `tests/test_phase61_wgl_io.py` (new — M077 parallel/serial round-trip & grading parity tests)
