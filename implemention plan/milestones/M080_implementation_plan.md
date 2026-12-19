# Milestone M080 Implementation Plan: External & BIST Pattern Grading (`simulate_patterns`, `verify_patterns`)

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M080`
> **Phase Link:** Phase 64 — External Pattern Grading (`simulate_patterns`, `verify_patterns`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M080:** External patterns loaded from STIL/WGL/ASCII/PatDB fault-simulate cleanly.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M080-1` | External grading across all formats | Patterns loaded via `read_patterns` from STIL, WGL, ASCII `.pat`, Binary, and `.patdb` grade cleanly via `simulate_patterns -source external` to matching coverage |
| `M080-2` | `-store_patterns {all \| effective \| none}` | `effective` retains only vectors detecting >= 1 new fault; `none` clears retained patterns while preserving coverage; `all` preserves the full pattern set |
| `M080-3` | `simulate_patterns -source bist` | Deterministic LFSR/PRPG BIST vectors grade faults cleanly against `-patterns` and `-seed` |
| `M080-4` | `verify_patterns` startup cache & compatibility check | Validates active patterns against `FlatModel`, `ScanMode`, and `TestProcedureFile`, reporting startup cache hit/verified state and catching mismatched procedures/chains |

---

## 3. Target Files
- `agent_mama/atpg/pattern_grader.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase64_stage_i_closure.py`
