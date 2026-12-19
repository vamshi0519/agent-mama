# Milestone M090 Implementation Plan: Stage J Full Simulation, SDF, VCD & Mismatch Debug Closure

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M090`
> **Phase Link:** Phase 70 — Simulation Mismatch & Failure Diagnosis Analyzer (Stage J Closure)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M090:** Stage J passes full Parallel + Serial + SDF + VCD + Mismatch Debug regression.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M090-1` | End-to-end Parallel + Serial + Monitors flow | `EventSimulationKernel` + `TestbenchSimulator` passes both `-parallel` and `-serial` runs with `ClockPeriodMonitor` and `ParallelShiftMonitor` enabled |
| `M090-2` | Back-annotated SDF + Native `.vcd` streaming integration | SDF timing simulation + `+define+VCD` / `-store_simulation_waveforms on` streams valid `.vcd` + `.vcd.idx` checkpoint dumps capturing ports, clocks, `scan_en`, scan chains, and strobes |
| `M090-3` | Failure export/import & root-cause diagnosis loop | Injected clock-skew / inverted-clock / constraint failures are exported (`write_failures`), imported (`read_failures`), diagnosed (`analyze_simulation_mismatches`, `diagnose_failures`), reported (`report_mismatch_sources`, `write_diagnosis`, `display_diagnosis_report`), and verified cleanly |
| `M090-4` | Layer 2 isolation & full repository regression | `tests/test_phase01_architecture.py` confirms strict Layer 2 isolation of all `agent_mama/sim/` modules; full `python -m unittest discover -s tests` passes with zero failures |

---

## 3. Target Files
- `agent_mama/sim/mismatch_analyzer.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase70_mismatch_closure.py`
