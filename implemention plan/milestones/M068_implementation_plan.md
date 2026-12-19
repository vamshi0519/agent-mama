# Milestone M068 Implementation Plan: Deterministic PODEM/FAN ATPG & Redundancy Proof

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M068`
> **Phase Link:** Phase 54 — Deterministic ATPG Engine (PODEM / FAN + Backtracking)
> **Status:** Completed (`test_phase54_podem_atpg.py` & full regression suite passed)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M068:** Deterministic ATPG achieves high coverage on hard-to-detect faults (deep XOR trees, wide comparators) and proves redundancies (`RE`).

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M068-1` | Deep XOR trees & wide comparators (hard-to-detect faults) | SCOAP-guided PODEM/FAN with FAN unique sensitization generates valid deterministic test cubes achieving `100%` testable coverage (`DS`), verified by `BitParallelFaultSimulator` |
| `M068-2` | Reconvergent structural redundancy proof (`RE`) | Unsatisfiable unconstrained PODEM search classifies truly redundant faults cleanly as `FaultClass.RE` (`create_patterns` & `identify_redundant_faults`) |
| `M068-3` | Constraint & abort classification (`AU.*`, `UC`, `UO`) | `add_atpg_constraints`/`add_cell_constraints` classify constraint-blocked faults as `AU.*`; low `set_abort_limit` triggers `UC`/`UO` reported by `report_aborted_faults` |
| `M068-4` | End-to-end Phase 0 + Phase 1 + Phase 2 (`create_patterns`) | `ChainTest` + `Random` + `Deterministic (PODEM)` runs cleanly in `patterns -scan` and emits complete progress tables |

---

## 3. Target Files
- `agent_mama/atpg/podem.py` — 5-value logic, SCOAP heuristics, FAN unique sensitization, X-path checks, backtracking PODEM solver
- `agent_mama/atpg/atpg_engine.py` & `agent_mama/atpg/__init__.py` — Phase 2 integration & exports
- `agent_mama/shell/dispatcher.py` — `set_abort_limit`, `get_abort_limit`, `set_atpg_limits`, `get_atpg_limits`, `add_atpg_constraints`, `delete_atpg_constraints`, `report_atpg_constraints`, `identify_redundant_faults`, `report_aborted_faults`
- `tests/test_phase54_podem_atpg.py` — Dedicated `M068` test suite
