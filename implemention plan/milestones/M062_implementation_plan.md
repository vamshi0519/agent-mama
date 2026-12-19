# Milestone M062 Implementation Plan: Multi-Bit Scan Cells & Incremental Scan Insertion

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M062`
> **Phase Link:** Phase 50 — Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification
> **Status:** Completed (Verified `tests/test_phase50_multibit_incremental_stage_g.py`, full suite 188/188 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M062:** Multi-bit and incremental scan insertion verified.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M062-1` | Multi-bit `MBFF` <-> `MSDFF` lowering & pairing | Multi-bit DFF trays lower into N sequential primitives, pass `S9`, convert to `MSDFF`, and report in `report_multibit_scan_cells` |
| `M062-2` | Multi-bit internal scan path tracing & shift sim | Internal bits of multi-bit tray count toward `length` (`T7` clean) and shift bits accurately in `simulate_serial_shift` |
| `M062-3` | `set_multibit_scan_options` / `get_multibit_scan_options` | Shell options configure multi-bit inclusion, internal stitching, and tray sizing |
| `M062-4` | Incremental scan on designs with `add_scan_chains` | Pre-stitched chains remain unmodified; uncovered `DFF`s convert to `SDFF` into separate non-colliding chains; both trace & simulate cleanly |
| `M062-5` | Incremental + `add_scan_segments` + `.tcd`/`.dofile` emission | `write_atpg_setup` and `insert_test_logic -write_in_tsdb on` preserve both pre-existing and newly stitched chains |

---

## 3. Target Files

- `agent_mama/core/cell_lowering.py` — Multi-bit `DFF` / `SDFF` sequential primitive decomposition
- `agent_mama/dft/drc_rules_scan.py` & `agent_mama/dft/drc_rules_trace.py` — Multi-bit bit-width classification & trace accounting
- `agent_mama/dft/scan_inserter.py` — `MultibitScanOptions`, pre-existing chain discovery/preservation, and incremental stitching
- `agent_mama/shell/dispatcher.py` — `set_multibit_scan_options` / `get_multibit_scan_options`
- `tests/test_phase50_multibit_incremental_stage_g.py` — Dedicated `M062` tests
