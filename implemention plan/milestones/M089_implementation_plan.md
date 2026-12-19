# Milestone M089 Implementation Plan: `check_testbench_simulations` Tessent Output Alignment

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M089`
> **Phase Link:** Phase 70 — Simulation Mismatch & Failure Diagnosis Analyzer
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M089:** `check_testbench_simulations -report_status` and `-get_status_dictionary` match Tessent outputs.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M089-1` | `check_testbench_simulations -report_status` | Emits structured Tessent status summary covering pass/fail state, design/mode, simulated/passed/failed pattern counts, mismatch & timing-violation counts, and optional VCD path without throwing on failure |
| `M089-2` | `check_testbench_simulations -get_status_dictionary` | Returns valid deterministic JSON dictionary with all schema keys (`status`, `passed`, `top_module`, `mode`, `setup_only`, `patterns_simulated`, `patterns_passed`, `patterns_failed`, `mismatch_count`, `timing_violation_count`, `elapsed_ps`, `mismatches`, `timing_violations`, optional `monitors`/`vcd_path`/`vcd_stats`) |
| `M089-3` | Error enforcement vs `-ignore_errors` | Raises `SimulationError` (`SIM-011`) when `passed == False` unless `-ignore_errors`, `-report_status`, or `-get_status_dictionary` is specified |

---

## 3. Target Files
- `agent_mama/sim/simulator.py` (already verified/aligned if needed)
- `agent_mama/shell/commands_atpg_sim.py`
- `tests/test_phase70_mismatch_closure.py`
