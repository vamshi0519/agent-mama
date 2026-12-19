# Milestone M097 Implementation Plan: Test Points & X-Bounding Coverage Improvement

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M097`
> **Phase Link:** Phase 76 — LogicBist (+ Test Points / X-Bounding), MemoryBist (+ BISR) & SSN Plugins (`agent_mama/dft/plugins/bist_plugin.py`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M097:** Test points & X-bounding measurably improve random/LBIST test coverage on low-observability cones.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M097-1` | Low-controllability/observability cone identification (`analyze_test_points`) | Identifies hard-to-observe/control internal cones on `FlatModel` and ranks control vs observe test point candidates |
| `M097-2` | Observe & Control test point synthesis (`insert_test_points`) | Inserts scannable observation flops (`GEN_DFF_R`) and functional-bypass control muxes (`GEN_MUX2` + `GEN_DFF_R`) preserving mission mode |
| `M097-3` | X-source bounding (`insert_x_bounding`) & `B`/`XB` DRC rules | Bounds blackbox/RAM/uninitialized X-sources (`GEN_AND2`/`GEN_MUX2`), enforces `XB1`–`XB4` and `B1`–`B22` DRCs, and protects golden MISR signature integrity (`compute_misr_signature`) |
| `M097-4` | Measurable coverage gain under `simulate_patterns -source bist` | Re-flattening and fault-simulating `-source bist` after test-point + X-bounding insertion produces strictly higher detected fault count and fault coverage % than baseline |

---

## 3. Target Files
- `agent_mama/dft/plugins/bist_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `tests/test_phase76_bist_ssn_plugins.py`
