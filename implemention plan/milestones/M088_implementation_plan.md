# Milestone M088 Implementation Plan: Automated Simulation Mismatch Root-Cause Diagnosis

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M088`
> **Phase Link:** Phase 70 — Simulation Mismatch & Failure Diagnosis Analyzer
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M088:** Intentional clock-skew, inverted-clock, or constraint mismatches are diagnosed automatically to the suspect flop/gate.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M088-1` | Backward fan-in cone tracer & multi-source correlator (`MismatchAnalyzer`) | Traces failing PO/`SCAN_UNLOAD`/`SCAN_SHIFT` targets backward through `FlatModel` and correlates SDF timing violations, monitor reports, VCD transitions, DRC hits, and library cell definitions |
| `M088-2` | Clock-skew / hold-race diagnosis | SDF clock-skew / missing-lockup race failure is diagnosed as `TIMING_VIOLATION` / `CLOCK_SKEW_OR_PERIOD` pinpointing the affected sequential instance (`hier_instance`) |
| `M088-3` | Inverted-clock polarity diagnosis | Clock-path inversion on a scan/capture flop causes `INVERTED_CLOCK_POLARITY` classification pinpointing the clock inverter gate and downstream suspect flop |
| `M088-4` | Constraint / PI-tie / shadow-X / failure log round-trip | Intentional constraint/tie or shift mismatch diagnoses to the suspect cone; `write_failures`, `read_failures`, `diagnose_failures`, `report_mismatch_sources`, `write_diagnosis`, and `display_diagnosis_report` succeed cleanly |

---

## 3. Target Files
- `agent_mama/sim/mismatch_analyzer.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase70_mismatch_closure.py`
