# Milestone M063 Implementation Plan: Scan Report Schema Conformance

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M063`
> **Phase Link:** Phase 50 — Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification
> **Status:** Completed (Verified `tests/test_phase50_multibit_incremental_stage_g.py`, full suite 188/188 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M063:** `report_scan_elements`, `report_scan_chains`, `report_scan_modes`, `report_scan_volume` match Tessent report schemas.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M063-1` | `report_scan_elements` schema & filters | Reports totals (`total`, `scannable`, `non_scannable`), `status`, `reason`, `class`, `clk`/`edge`, `pwr`, `chain`, `bit_width`; honors `-scannable`, `-non_scannable`, `-reason`, and pattern filters |
| `M063-2` | `report_scan_chains` schema (`ANALYSIS>` & `INSERTION>`) | Consistently reports `Chain <name>`, `mode`, `family`, `SI`, `SO`, `SE`, `len`, `lockups`, `pipelines`, `inv`, `status`, and `cells (SI->SO)` |
| `M063-3` | `report_scan_modes` schema | Lists every configured `ScanMode` with `internal`/`external`, `families`, `chains`, active chain names, and `mode_enable` polarity |
| `M063-4` | `report_scan_volume` schema (`ANALYSIS>` & `INSERTION>`) | Reports `chains`, `total_scan_cells`, `non_scan`, `max_chain_length`, `min_chain_length`, `lockups`, `pipeline_stages`, `est_shift_cycles_per_pattern`, and `est_total_cycles` accurately post-insertion |

---

## 3. Target Files

- `agent_mama/dft/drc_rules_scan.py` & `agent_mama/dft/drc_rules_trace.py` — Element & traced chain report schema fields
- `agent_mama/dft/scan_inserter.py` — Volume & planned chain report alignment
- `agent_mama/shell/dispatcher.py` — `_h_report_scan_elements`, `_h_report_scan_chains`, `_h_report_scan_modes`, `_h_report_scan_volume`
- `tests/test_phase50_multibit_incremental_stage_g.py` — `M063` report schema assertions
