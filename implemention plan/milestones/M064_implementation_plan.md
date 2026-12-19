# Milestone M064 Implementation Plan: Stage G End-to-End Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M064`
> **Phase Link:** Phase 50 — Pre-Existing Scan, Multi-Bit Scan Cells & Stage G Verification
> **Status:** Completed (Verified `tests/test_phase50_multibit_incremental_stage_g.py`, full suite 188/188 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M064:** Stage G end-to-end scan insertion passes across combinational-heavy, multi-clock, ICG, async-reset, and bidi test designs.

---

## 2. Verification & Deliverables Checklist

| Check ID | Design Archetype & Flow Tested | Expected Outcome |
|---|---|---|
| `M064-1` | Combinational-heavy multi-level design (with feedback loops) | Loop breakers + FF->SDFF + stitched chains pass `verify_scan_chains -simulate_shift`, `write_atpg_setup`, and downstream `import_scan_mode` |
| `M064-2` | Multi-clock & mixed-edge design | Auto lockups + optional `SI`/`SO` pipelining pass `T`-rules (`T7`/`T10` clean) and zero-race `simulate_serial_shift` |
| `M064-3` | Integrated clock-gating (`GEN_ICG`) design | Auto `TE` gating + chain stitch passes `T3`/`T4` clock checks & serial shift simulation |
| `M064-4` | Async set/reset gating design (`set_reset_gating`) | Test reset gating + `add_async_reset_signals` + `.tcd` `SetReset` emission pass `C6`/`T6` & `patterns -scan` `check_design_rules` |
| `M064-5` | Bidirectional & tri-state bus gating design | Bidi/tri-state `OE` test gating eliminates shift contention (`T13` clean) while stitching & emitting clean `.vg`/`.tcd`/`.testproc`/TSDB |
| `M064-6` | Full regression suite (`python -m unittest discover -s tests`) | Complete test suite passes with zero failures or regressions |

---

## 3. Target Files

- `tests/test_phase50_multibit_incremental_stage_g.py` — End-to-end Stage G verification matrix covering `M064-1`..`M064-5`
- Supporting fixes across `agent_mama/dft/scan_inserter.py`, `agent_mama/dft/testability_fixer.py`, `agent_mama/shell/dispatcher.py` as surfaced by integration scenarios
