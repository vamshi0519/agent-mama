# Phase 50 Implementation Plan: Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 50 — Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification
> **Milestones Covered:** `M062`, `M063`, `M064`
> **Status:** Completed (Verified `tests/test_phase50_multibit_incremental_stage_g.py`, full suite 188/188 OK)
> **Primary Modules:** `agent_mama/dft/scan_inserter.py`, `agent_mama/core/cell_lowering.py`, `agent_mama/dft/drc_rules_scan.py`, `agent_mama/dft/drc_rules_trace.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Complete Stage G scan insertion with:
1. Multi-bit scan cell (`MBFF` -> `MSDFF` flop tray) lowering, scannability pairing, chain length accounting, stitching, and configuration commands (`set_multibit_scan_options`, `get_multibit_scan_options`, `report_multibit_scan_cells`) (**M062**).
2. Incremental scan insertion preserving pre-stitched scan chains declared via `add_scan_chains` alongside `add_scan_segments` while converting and stitching only remaining non-scan flops (**M062**).
3. Tessent schema parity for `report_scan_elements`, `report_scan_chains`, `report_scan_modes`, and `report_scan_volume` (**M063**).
4. End-to-end Stage G validation across combinational-heavy, multi-clock, ICG, async-reset, and bidirectional/tri-state test designs (**M064**).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Multi-Bit Cell Lowering & Tracing (`cell_lowering.py`, `drc_rules_scan.py`, `drc_rules_trace.py`)
1. Extend `CellLoweringEngine._lower_sequential_cell` in `agent_mama/core/cell_lowering.py` to lower multi-bit sequential cells (`bit_width > 1` or multi-bit `D0..Dn`/`Q0..Qn` pin groups) into `N` daisy-chained or per-path `GateType.DFF` nodes sharing `CK`/`SE`/`SET`/`RST`.
2. Ensure `_is_multibit_cell`, `S9` check, and `format_multibit_report` in `agent_mama/dft/drc_rules_scan.py` track bit width accurately without rejecting properly paired `MBFF` <-> `MSDFF` library models.
3. Verify `ScanChainTracer` (`drc_rules_trace.py`) traces through every internal bit stage of a multi-bit `SDFF` cleanly for `T1`, `T7`, `D13`, and `simulate_serial_shift`.

### Step 2: Multi-Bit & Incremental Scan Planning / Stitching (`agent_mama/dft/scan_inserter.py`)
1. Add `MultibitScanOptions` (`enabled`, `internal_stitch`, `split_multibit`, `max_tray_bits`) on `ScanChainPlanner`.
2. Preserve pre-existing scan chains (`add_scan_chains`) during `ScanChainPlanner.plan` and `ScanInserter.insert`:
   - Trace existing declared `ScanMode.chains` whose `scan_in`/`scan_out` paths already resolve in `FlatModel`.
   - Exclude those pre-stitched elements from new FF->SDFF replacement and new chain buckets; allocate non-conflicting incremental chain names and `ts_si`/`ts_so` port indices; retain preserved chains in final `ScanMode.chains` & `design.attributes["scan_chains"]`.
3. Update chain length & `ScanInsertionResult` counters (`preserved_chains`, `multibit_trays_converted`) to count multi-bit tray bit widths (`>= 2`) accurately.

### Step 3: Report Schema Parity & Multi-Bit Shell Handlers (`agent_mama/shell/dispatcher.py`)
1. Wire `set_multibit_scan_options` and `get_multibit_scan_options` handlers and switches in `CommandDispatcher`.
2. Standardize and enrich `report_scan_elements`, `report_scan_chains`, `report_scan_modes`, and `report_scan_volume` outputs (`M063`) across `ANALYSIS>`, `INSERTION>`, and `patterns -scan` (supporting lockup, pipeline, multi-bit, and incremental chain fields).

### Step 4: Comprehensive Stage G Verification (`tests/test_phase50_multibit_incremental_stage_g.py`)
1. Verify multi-bit scan insertion (`M062`) and incremental pre-existing chain preservation (`M062`).
2. Verify all four scan report schemas (`M063`).
3. Execute full end-to-end Stage G flow (`insert_test_logic` -> `verify_scan_chains -simulate_shift` -> `write_atpg_setup` -> fresh `patterns -scan` `import_scan_mode`) across combinational-heavy, multi-clock/mixed-edge, ICG, async-reset, and bidi/tri-state test designs (`M064`).
4. Run full `python -m unittest discover -s tests` regression suite.
