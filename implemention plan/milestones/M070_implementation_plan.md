# Milestone M070 Implementation Plan: LOC/LOS Transition Delay ATPG & SDC Exception Masking

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M070`
> **Phase Link:** Phase 56 — Transition Delay ATPG (LOC & LOS) & SDC Exception Masking
> **Status:** Completed (`test_phase56_transition_atpg.py` & full regression suite passed)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M070:** Both LOC and LOS transition ATPG generate valid 2-cycle delay patterns and respect SDC exception masking.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M070-1` | Launch-on-Capture (`LOC`) 2-cycle delay ATPG | `set_fault_type transition` with `set_skewed_load off` generates valid `PatternType.LOC_TRANSITION` (`V1 -> V2`) test sequences initializing `0->1` (`STR`) and `1->0` (`STF`) through functional capture and detecting faults cleanly (`DS`) |
| `M070-2` | Launch-on-Shift (`LOS`) 2-cycle delay ATPG | `set_skewed_load on` shifts scan chains by 1 bit from `V1` to `V2`, generating valid `PatternType.LOS_TRANSITION` vectors covering paths unreachable via functional `LOC` |
| `M070-3` | `set_transition_holdpi` & Named Capture Procedures | `holdpi on` enforces constant PIs across `V1`/`V2`; `set_capture_procedure` metadata (`procedure_name`, `capture_clocks`) attaches cleanly onto emitted patterns |
| `M070-4` | SDC exception masking (`read_sdc`, `add_false_paths`, `add_multicycle_paths`) | Mapped `false_path` / `multicycle_path` cones mask observation strobes in both ATPG and `simulate_transition_patterns`, converting exception-only faults to `AU` instead of false `DS` |

---

## 3. Target Files
- `agent_mama/atpg/transition_atpg.py` — 2-frame `LOC`/`LOS` unrolling, 5-value transition PODEM (`STR`/`STF`), SDC cone masking, and `simulate_transition_patterns`
- `agent_mama/atpg/atpg_engine.py` & `agent_mama/atpg/__init__.py` — Transition flow integration & exports
- `agent_mama/shell/dispatcher.py` — `set_skewed_load`, `get_skewed_load`, `set_transition_holdpi`, `get_transition_holdpi`, `get_atpg_transition_mode`, `get_atpg_launch_capture_ratio`, `get_atpg_sdc_masking`, SDC cone plumbing
- `tests/test_phase56_transition_atpg.py` — Dedicated `M070` verification suite
