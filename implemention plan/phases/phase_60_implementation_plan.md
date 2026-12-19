# Phase 60 Implementation Plan: STIL (`IEEE 1450.0` & `1450.1`) Writer & Round-Trip Parser

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage I — Pattern Format Writers & Round-Trip Parsers (Phases 59–64)
> **Phase:** Phase 60 — STIL (`IEEE 1450.0` & `1450.1`) Writer & Round-Trip Parser
> **Milestones Covered:** `M076`
> **Status:** Completed
> **Primary Modules:** `agent_mama/atpg/stil_io.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement complete **IEEE 1450.0 (STIL 1999) & IEEE 1450.1 (STIL 2005)** pattern serialization and validating round-trip parsing (**Milestone M076**):
1. **Complete STIL Writer (`agent_mama/atpg/stil_io.py`):**
   - Emits all standard STIL sections cleanly for any `PatternSet` (`CHAIN_TEST`, `BASIC_SCAN`, `CLOCK_SEQUENTIAL`, `LOC_TRANSITION`, `LOS_TRANSITION`):
     - `STIL 1.0 { Design P2005.0; }` (`2005`, default) or `STIL 1.0;` (`1999`, configurable via `-stil_version` / option)
     - `Header` (`Title`, `Date`, `Source`, `History` annotations including `STIL_HEADER_TEXT`, excluded signals, fault model, mode/pattern metadata)
     - `Signals` (full `In`, `Out`, `InOut` pin declarations + `ScanIn`/`ScanOut` tags honoring `ALL_EXCLUDE_UNUSED`)
     - `SignalGroups` (`_pi`, `_po`, `_si`, `_so`, `_clks`, `_all`)
     - `Timing` (`WaveformTable _default_WFT_`, clock pulses from `DesignIR`/`TestProcedureFile`, WFC `0`/`1`/`N`/`P`/`H`/`L`/`X`/`Z`, honoring `STIL_MINIMAL_WFC`)
     - `ScanStructures` (`ScanChain <name> { ScanLength <N>; ScanCells ...; ScanIn <si>; ScanOut <so>; ScanMasterClock <clk>; }` honored under `STIL_USE_SCAN_GROUPS`)
     - `Procedures` (`load_unload` shifting chains via `#` placeholder expansion, `capture`, `test_setup`) & `MacroDefs` (`test_setup` / scan setup macros)
     - `PatternBurst "__burst__" { PatList { ... } }`
     - `Pattern "__patterns__"` encoding pattern type annotations (`// Pattern <id> (<type>)`), chain-test vs scan `Call "load_unload"` payloads, PI forces (`V { _pi = ...; }`), capture clock triggers (`V { <clk> = P; }` / multi-frame transition/sequential frames), and expected PO/chain-unload checks (`_po = ...;`, `ScanOut`).
   - Preserves all Phase 34 `ParameterFileDocument` checks (`STIL_HEADER_TEXT`, `STIL_MINIMAL_WFC`, `STIL_USE_SCAN_GROUPS`, `ALL_EXCLUDE_UNUSED`, `-Begin`/`-End`/`-Sample`/`-pattern_sets`/`-NOPadding`/`-PAD0`/`-PAD1`, and `-replace` `CONS-004` guard).
2. **Validating Round-Trip STIL Parser (`read_patterns` — `tshell_ref.pdf` pp. 1442–1443):**
   - Tokenizes and parses `STIL`, `Header`, `Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, and `Pattern` blocks into a clean `StilDocument` IR + reconstructed `PatternSet`.
   - Enforces strict structural alignment validation against loaded design/scan-mode state:
     - **Signal check:** Rejects unknown or direction-mismatched signals relative to `DesignIR` top module ports (error code `CMD-004` / `CONS-004`).
     - **ScanStructure check:** Validates declared chain count, chain names, `ScanIn`/`ScanOut` pins, and `ScanLength` against session `ScanMode` chains.
     - **Shift & `load_unload` alignment check:** Verifies vector string widths against `_pi`/`_po` group sizes and validates that every `ScanIn`/`ScanOut` vector inside `Call "load_unload"` / `Macro` matches the declared `ScanLength` for every chain (raising descriptive alignment errors on mismatch).
3. **Round-Trip Fault Grading (`read_patterns` -> `simulate_patterns -source external`):**
   - Reconstructed `PatternSet` populates `session.pattern_set` (`pi_order`, `po_order`, `chain_order`, `fault_type`, `scan_loads`, `scan_unloads`, `capture_clocks`, `frames`, `cycles`, `pattern_type`) so `simulate_patterns -source external` reproduces identical `DS` counts, `Test Coverage (%)`, and `Fault Coverage (%)` compared to pre-export `create_patterns -auto` patterns.

> **Layering Constraint:** `agent_mama/atpg/stil_io.py` is **Layer 2** (`agent_mama/atpg/`): depends solely on Python stdlib, Layer 0 (`agent_mama.errors`), and Layer 1 (`agent_mama.core`). Must never import `dft`, `sim`, `shell`, `agents`, or `ui`. CLI command handling lives strictly in Layer 3 (`agent_mama/shell/commands_atpg_sim.py` & `dispatcher.py`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: STIL Options, AST / Document Model & Emitter (`agent_mama/atpg/stil_io.py`)
1. Define immutable dataclasses:
   - `StilOptions`:
     - `version: str = "2005"` (`"2005"` for IEEE 1450.1 `Design P2005.0;` or `"1999"` for IEEE 1450.0)
     - `serial: bool = False`
     - `begin: int | None = None`, `end: int | None = None`, `sample: int = 1`
     - `pattern_sets: tuple[str, ...] = ("chain", "scan")`
     - `padding: str = "pad0"` (`"none"` | `"pad0"` | `"pad1"`)
     - `exclude_unused: tuple[str, ...] = ()`
     - `replace: bool = False`
     - Optional `.param` overrides (`header_text`, `minimal_wfc`, `use_scan_groups`, `exclude_unused_param`)
   - `StilSignal`, `StilScanChain`, `StilDocument`, `StilWriteResult`
2. Implement `render_stil_text(...)` and `write_stil_patterns(...)`:
   - Reuses shared pattern filtering/slicing/padding semantics cleanly (or thin helper shared with `verilog_tb_writer.py`).
   - Emits full STIL 1999 / STIL 2005 structure (`Header`, `Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, `Pattern`), capturing every vector frame cleanly (`CHAIN_TEST`, `BASIC_SCAN`, sequential `cycles > 1`, and 2-frame transition `LOC_TRANSITION`/`LOS_TRANSITION`).
   - Enforces `-replace` overwrite guard (`ConstraintError(..., code="CONS-004")`).

### Step 2: STIL Parser, Structural Alignment Validator & Round-Trip Reconstruction (`agent_mama/atpg/stil_io.py`, `agent_mama/atpg/__init__.py`)
1. Implement STIL lexer (comments `//` and `/* ... */`, block braces `{ ... }`, quoted strings `"..."`, identifiers, `'` single-quoted vectors/times, `;` statement terminators) and `parse_stil_text(text, *, filename="<stil>") -> StilDocument`:
   - Parses `STIL` version header (`1999` vs `2005` via `{ Design P2005.0; }`), `Header`, `Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, and `Pattern` (`V { ... }`, `Call "load_unload" { ... }`, `Macro "..." { ... }`, `Shift`, `Loop`, vector comments/annotations preserving `PatternType`, `cycles`, `capture_clocks`, and multi-frame transitions).
2. Implement `validate_and_load_stil(...) -> PatternSet`:
   - Validates parsed `StilDocument` against `design: DesignIR | None` and `scan_modes: Sequence[ScanMode]`:
     - Signals exist in top module ports with compatible directions (`In` vs `Out` vs `InOut`).
     - `ScanStructures` chain count, chain names, `ScanIn`/`ScanOut`, and `ScanLength` match session `ScanMode` chains when scan modes are configured.
     - `_pi` / `_po` vector widths match signal group cardinalities; every `load_unload` / `Shift` scan vector matches the declared chain `ScanLength`.
     - Reconstructs canonical `PatternSet` (`pi_order`, `po_order`, `chain_order`, `patterns` with exact `pi_values`, `po_expected`, `scan_loads`, `scan_unloads`, `capture_clocks`, `cycles`, `frames`, `pattern_type`).
3. Export `StilOptions`, `StilDocument`, `StilWriteResult`, `parse_stil_text`, `render_stil_text`, `read_stil_patterns`, and `write_stil_patterns` from `agent_mama/atpg/__init__.py`.

### Step 3: Shell Integration (`agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`)
1. Extend `execute_write_patterns` in `agent_mama/shell/commands_atpg_sim.py`:
   - Route `-stil` to `write_stil_patterns(...)`, passing `-Begin`/`-End`, `-Sample`, `-pattern_sets`, `-NOPadding`/`-PAD0`/`-PAD1`, `-exclude_unused`, `-replace`, `-stil_version`, `dispatcher.paramfile.document`, `dispatcher.session.design`, `dispatcher.session.scan_modes`, and `dispatcher.procfile.document`.
   - When `file` is omitted, return `render_stil_text(...)` string directly cleanly.
2. Add `execute_read_patterns(dispatcher, parsed)` in `agent_mama/shell/commands_atpg_sim.py`:
   - Supports `read_patterns <file> [-stil] [-external] [-ignore_errors]`: auto-detects format (extension `.stil` / `.stf` / header `STIL` -> `read_stil_patterns`), validates against `dispatcher.session.design` & `dispatcher.session.scan_modes`, sets `dispatcher.session.pattern_set`, resets `dispatcher.session.unsaved_patterns = False`, and logs a concise Tessent note (`read_patterns: loaded <N> pattern(s) (format=STIL-<ver>, chains=<C>, validation=PASS)`).
3. Register `read_patterns` switch schema + `_h_read_patterns` handler and `-stil_version` switch on `write_patterns` in `agent_mama/shell/dispatcher.py`.
   - Also check `simulate_patterns -source external`: ensure fault classes are reset cleanly if grading loaded external patterns against an existing fault list (or preserve clean grading path so identical vectors achieve identical `DS` / coverage!).

### Step 4: Verification (`tests/test_phase60_stil_io.py`) & Regression Checks
1. **Complete STIL Sections & IEEE 1450.0 / 1450.1 Emission:**
   - Verify `write_patterns <file>.stil -stil` generates `STIL 1.0 { Design P2005.0; }` (2005) and `STIL 1.0;` (1999 with `-stil_version 1999`), containing all required blocks (`Header`, `Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, `Pattern`).
2. **Round-Trip Validation (`M076`):**
   - Run scan insertion + Stuck-At ATPG (`create_patterns -auto`) -> `write_patterns out.stil -stil -replace` -> clear `session.pattern_set` & reset fault list (`delete_faults; create_faults`) -> `read_patterns out.stil -stil` -> `simulate_patterns -source external` -> assert **exact identical** `DS`, `Test Coverage (%)`, and `Fault Coverage (%)`!
   - Also verify Transition (`LOC` / `LOS`) multi-frame STIL round-trip grading parity.
3. **Strict Alignment & Malformed-STIL Rejection (`tshell_ref.pdf` pp. 1442–1443):**
   - Verify `read_patterns` raises crisp errors when: unknown signal name in `Signals`, wrong `ScanLength` in `ScanStructures`, chain count mismatch, or `load_unload` shift length mismatch against `ScanLength`!
4. **Full Regression:**
   - Re-verify `test_phase34_scandef_param.py` (`test_m043` STIL assertions intact), `test_phase59_verilog_tb_writer.py`, `test_phase01_architecture.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/stil_io.py` (new — `StilOptions`, `StilDocument`, `render_stil_text`, `write_stil_patterns`, `parse_stil_text`, `read_stil_patterns`)
- `agent_mama/atpg/__init__.py` (exports)
- `agent_mama/shell/commands_atpg_sim.py` (`execute_read_patterns`, extended `execute_write_patterns` `-stil` routing)
- `agent_mama/shell/dispatcher.py` (`read_patterns` switch/handler + `write_patterns` `-stil_version` switch)
- `tests/test_phase60_stil_io.py` (new — M076 round-trip & grading parity tests)
