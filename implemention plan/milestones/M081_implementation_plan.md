# Milestone M081 Implementation Plan: Unified Pattern Filtering Across All Writers

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M081`
> **Phase Link:** Phase 64 — External Pattern Grading (`simulate_patterns`, `verify_patterns`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M081:** Pattern filtering (`set_pattern_filtering`, `-Range`/`-Begin`/`-End`) works across all writers.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M081-1` | Session filter commands | `set_pattern_filtering`, `get_pattern_filtering`, and `reset_pattern_filtering` configure `-begin`, `-end`, `-range`, `-sample`, and `-pattern_sets` reliably |
| `M081-2` | `-Range` syntax & CLI overrides | Supports `a:b`, `a-b`, `a..b`, and single indices via `-Range` as well as `-Begin`/`-End` on `write_patterns` |
| `M081-3` | Cross-writer consistency | Filtered ranges apply identically across Verilog TB (`.v`/`.vec`), STIL (`.stil`), WGL (`.wgl`), ASCII (`.pat`), Binary (`.bin`), and PatDB (`.patdb`) |

---

## 3. Target Files
- `agent_mama/atpg/pattern_grader.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase64_stage_i_closure.py`
