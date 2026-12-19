# Milestone M107 Implementation Plan: Standalone tessent.exe Batch Flow Execution

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M107`
> **Phase Link:** Phase 84 — Standalone Windows Packaging & Final Release Verification
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M107:** Standalone `tessent.exe -shell -dofile ...` executes full RTL → Synthesis → Scan → ATPG → Parallel/Serial Sim batch flow with zero external dependencies.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M107-1` | Standalone `tessent.exe` Binary | `release/AgentMAMA/tessent.exe` executes as a native Windows console executable forwarding CLI arguments and returning exact EDA exit codes |
| `M107-2` | Clean-`PATH` Zero-Dependency Execution | Invoking `tessent.exe -shell -dofile ... -logfile ... -replace` with `PATH` stripped of Python/EDA tools succeeds with exit code `0` |
| `M107-3` | Full End-to-End Batch Flow | Dofile runs `read_verilog` → `insert_test_logic -scan on` → `write_atpg_setup` → `create_faults` → `create_patterns -auto` → `write_patterns` → `run_testbench_simulations` (Parallel & Serial) with zero mismatches |

---

## 3. Target Files
- `agent_mama/cli.py`
- `agent_mama_main.py`
- `build_release.py`
- `release/AgentMAMA/tessent.exe`
- `tests/test_phase84_release_packaging.py`
