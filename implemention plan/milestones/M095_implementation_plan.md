# Milestone M095 Implementation Plan: Extracted ICL & PDL Retargeting to `test_setup` / SVF / Verilog

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M095`
> **Phase Link:** Phase 75 — IjtagNetwork (IEEE 1687) Plugin (`agent_mama/dft/plugins/ijtag_plugin.py`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M095:** Extracted ICL & PDL retarget cleanly into `test_setup` / SVF / Verilog testbenches.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M095-1` | `IjtagNetwork` synthesis (`Sib(sti)`, `Sib(sri)`, `Tap`, TDR) & TSDB emission | Inserts gate-level `Tap` + `Sib(sti)`/`Sib(sri)` + instrument TDRs into `DesignIR`, passes `I`/`ICL` DRCs cleanly, and emits `tsdb_outdir/instruments/<design>_<id>_ijtag.instrument/` |
| `M095-2` | ICL extraction & round-trip (`extract_icl`, `write_icl`, `read_icl`, `check_icl`) | Extracts valid hierarchical IEEE 1687 ICL describing active SIBs, TAP, and instrument scan registers, round-trips through disk, and validates under `check_icl` |
| `M095-3` | PDL execution (`iProc`, `iCall`, `iWrite`, `iRead`, `iApply`, `iReset`) & `retarget_pdl` | Dynamically schedules SIB open/close chains and instrument payload writes/reads across hierarchy |
| `M095-4` | Clean `test_setup`, `.svf`, & Verilog testbench generation + simulation pass | `retarget_pdl` emits valid IEEE 1149.1/1687 `.svf` (`SIR`/`SDR`), updates `.testproc` `test_setup` setup sequences, and writes a Verilog testbench passing `run_testbench_simulations` with zero mismatches |

---

## 3. Target Files
- `agent_mama/dft/plugins/ijtag_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `tests/test_phase75_ijtag_plugin.py`
