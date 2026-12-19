# Phase 49 Implementation Plan: ATPG Setup, `.tcd`, `.testproc`, ScanDEF & TSDB Emission (`write_atpg_setup`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 49 — ATPG Setup, `.tcd`, `.testproc`, ScanDEF & TSDB Emission (`write_atpg_setup`)
> **Milestone Covered:** `M061`
> **Status:** Completed (`Ran 184 tests in 7.394s`, `OK`)
> **Primary Modules:** `agent_mama/dft/scan_inserter.py`, `agent_mama/core/tcd_engine.py`, `agent_mama/core/tsdb.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement complete scan-insertion collateral generation and downstream ATPG handoff:
1. **`write_atpg_setup <base>`** — generates:
   - `<base>.dofile` defining and invoking `tessent_scan_setup <mode>` for ATPG loading,
   - `<base>.testproc` with complete shift/load_unload/capture timeplates & procedures,
   - `<base>.tcd` Core/Scan/Mode metadata, and
   - Multi-mode verification dofile (`<base>_verify.dofile`).
2. **`write_scan_order` (`.scandef`)** — ensures stitched chains (including post-insertion lockups/pipelines and `-order ordered|floating`) emit valid IEEE/LEF-DEF ScanDEF files cleanly.
3. **`write_scan_setup`** — emits a replayable scan configuration setup script.
4. **`insert_test_logic -write_in_tsdb on`** — automatically populates `tsdb_outdir/dft_inserted_designs/<design>_<id>.dft_inserted_design/` with `.vg`, `.v_interface`, `.tcd`, `.scandef`, `.testproc`, `.icl`, `.pdl`, `.sdc`, and metadata files.
5. **Milestone `M061` Validation:** Emitted `.v` + `.tcd` + `.testproc` + `.dofile` + `.scandef` + TSDB artifacts pass immediate downstream ATPG loading (`set_context patterns -scan` + `import_scan_mode`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Enhance `.tcd` Extraction & Roundtrip Accuracy (`agent_mama/core/tcd_engine.py`)
1. Update `TcdManager.extract_from_design(...)` to pull exact stitched chain metadata:
   - Use `design.attributes["scan_chains"][ch.name]["length"]` when present (fallback `len(ch.element_gate_ids)`), plus `clock_pin` from `ch.clock_domain` or chain attribute metadata.
   - Include async set/reset declarations (`design.attributes.get("async_resets")` / `dft_signals`) so `TcdSetResetSpec` entries populate `<base>.tcd`.
2. Ensure `import_scan_mode_from_tcd(...)` cleanly restores per-mode and core clocks, scan enables, set/resets, mode enables, and chain properties for immediate downstream `patterns -scan` operation.

### Step 2: Enrich TSDB Collateral Output (`agent_mama/core/tsdb.py`)
1. In `TsdbManager.write_tsdb_data(...)`, emit `<stem>.testproc` (via `generate_procfile_from_design` + `format_procfile`) inside `dft_inserted_designs/<stem>.dft_inserted_design/` alongside `<stem>.vg`, `<stem>.v_interface`, `<stem>.tcd`, `<stem>.scandef`, `<stem>.icl`, `<stem>.pdl`, and `<stem>.sdc`.
2. Record emitted testproc/collateral paths in `<stem>.tsdb_info`.

### Step 3: Implement `AtpgSetupBundle`, `write_atpg_setup`, and `write_scan_setup` Helpers (`agent_mama/dft/scan_inserter.py`)
1. Add `AtpgSetupBundle` dataclass holding generated file paths (`dofile_path`, `testproc_path`, `tcd_path`, `verify_dofile_path`, `scandef_path`, `verilog_path`) and mode list.
2. Implement `generate_atpg_setup(...)`:
   - Extract/refresh `TcdCoreDescription` via `TcdManager.extract_from_design`.
   - Synthesize `ProcFileDocument` via `generate_procfile_from_design` + `format_procfile`.
   - Render `<base>.dofile` with `tessent_scan_setup {mode}` Tcl procedure (`read_core_description`, `read_procfile`, `import_scan_mode`, `set_system_mode analysis`).
   - Render `<base>_verify.dofile` looping over all scan modes to verify `import_scan_mode`, `check_design_rules`, and `verify_scan_chains`.
   - Write files atomically with `-replace` guardrails (raising `TessentCommandError(..., code="CMD-017")` if file exists and `replace=False`).
3. Implement `render_scan_setup_script(...)` to serialize `set_scan_enable`, `set_scan_signals`, `set_lockup_options`, `set_si_pipelining`, `set_scan_insertion_options`, `add_clocks`, `add_scan_segments`, `add_scan_mode`, and `add_scan_chains`.

### Step 4: Wire Shell Commands & `insert_test_logic -write_in_tsdb on` (`agent_mama/shell/dispatcher.py`)
1. Register command switches and handlers for:
   - `write_atpg_setup` (`base_name`, `-mode`, `-replace`, `-verilog`, `-scandef`)
   - `write_scan_setup` (`output_file`, `-mode`, `-replace`)
2. Wire `-write_in_tsdb on` inside `_h_insert_test_logic` -> `_execute_testability_insertion` (supporting optional `-tsdb_design_id` or default `"gate"`, writing into `self.tsdb` with `replace=True`).
3. Verify `write_scan_order` uses up-to-date post-insertion `ScanMode` / `FlatModel` chain elements.

### Step 5: Automated Tests & Regression Verification (`tests/test_phase49_atpg_setup.py`)
1. Test `write_atpg_setup`, `write_scan_setup`, `write_scan_order`, and `insert_test_logic -write_in_tsdb on` on single-mode and multi-mode stitched designs.
2. Execute full roundtrip **`M061`** flow: emit `.vg` + `.tcd` + `.testproc` + `.dofile` + `.scandef` + TSDB -> open fresh `TessentShellRuntime()` -> read `.vg` & `.lib`/generic library -> run generated `.dofile` / `import_scan_mode` in `patterns -scan` -> confirm `set_system_mode analysis` & DRC/chain trace pass with zero errors.
3. Run `python -m unittest discover -s tests` and confirm 100% pass.

---

## 3. Acceptance Criteria
- `write_atpg_setup <base>` writes `<base>.dofile` (with `tessent_scan_setup`), `<base>.testproc`, `<base>.tcd`, and multi-mode verification dofile.
- `write_scan_order` emits valid `.scandef` and `write_scan_setup` emits replayable scan setup Tcl.
- `insert_test_logic -write_in_tsdb on` populates all TSDB artifacts under `tsdb_outdir/dft_inserted_designs/`.
- Emitted `.v`, `.tcd`, `.testproc`, `.dofile`, `.scandef`, and TSDB bundle load cleanly into `patterns -scan` via `import_scan_mode` (`M061`).
