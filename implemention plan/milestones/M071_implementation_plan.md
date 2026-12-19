# Milestone M071 Implementation Plan: Pattern Fill, Compaction & N-Detect

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M071`
> **Phase Link:** Phase 57 — Pattern Fill (`set_atpg_fill`), Compaction (`compress_patterns`) & N-Detect
> **Status:** Completed (`test_phase57_compactor.py` & full regression suite passed)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M071:** Compaction significantly reduces final pattern count without losing a single detected fault.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M071-1` | Compatible test-cube merging + reverse-order fault simulation (`compress_patterns`) | Substantially reduces total ATPG pattern count (`compacted_count < original_count`) while maintaining **100% identical detected `DS` fault set** (`detected_after == detected_before`) |
| `M071-2` | `set_atpg_fill` (`Random`, `X`, `0`, `1`) & low-power `set_atpg_power_options` | Exact X-bit fill policies applied across `pi_values`, `scan_loads`, and multi-frame cycles; adjacent low-power fill reduces scan shift toggle rate vs. random fill |
| `M071-3` | `set_multiple_detection` (`N`-detect) & `order_patterns` | Targets `>= N` distinct fault detections per fault cleanly; `order_patterns` sorts vectors by fault-detection effectiveness or shift power |
| `M071-4` | Integrated `AtpgEngine` + Tessent shell regression | `create_patterns`, `compress_patterns`, `order_patterns`, query getters (`get_atpg_compaction_mode`, etc.), and `simulate_patterns` pass cleanly |

---

## 3. Target Files
- `agent_mama/atpg/compactor.py` — X-fill, low-power adjacent fill, compatible cube merging, reverse-order fault-sim compaction, pattern ordering, and N-detect runner
- `agent_mama/atpg/atpg_engine.py` & `agent_mama/atpg/__init__.py` — Dynamic/static compaction, fill & N-detect integration and exports
- `agent_mama/shell/dispatcher.py` — `set_atpg_fill`, `set_atpg_power_options`, `compress_patterns`, `order_patterns`, `set_multiple_detection`, and ATPG query getters
- `tests/test_phase57_compactor.py` — Dedicated `M071` verification suite
