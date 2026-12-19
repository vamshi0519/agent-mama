# Milestone M079 Implementation Plan: Declarative `PatternsSpecification` Multi-Step Flow

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M079`
> **Phase Link:** Phase 63 — `PatternsSpecification` & Multi-Step Pattern Flow
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M079:** Declarative `PatternsSpecification` drives multi-step pattern generation + testbench generation automatically.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M079-1` | Declarative `PatternsSpecification` DOM | `PatternsSpecification`, `Patterns`, `SimulationOptions`, `AdvancedOptions`, `TestStep`, and `SdfInfo` build cleanly via `create_patterns_specification` or `read_config_data` and validate via `check_patterns_specification` |
| `M079-2` | Multi-step ATPG automation | `process_patterns_specification` executes multi-step Stuck-At + Transition `TestStep` entries automatically with per-step compaction/X-fill/abort options |
| `M079-3` | TSDB `patterns/` & `simulation.data_dictionary` emission | Writes `<design>_<id>.patterns_spec_<pid>`, `simulation.data_dictionary`, parallel/serial Verilog testbench bundles (`.v`/`.vec`/`.cfg`/`.name`), and requested `.stil`/`.wgl`/`.pat`/`.patdb` files into `<tsdb_outdir>/patterns/` |
| `M079-4` | Layer 1 architecture compliance | `agent_mama/core/patterns_spec.py` remains strictly Layer 1 (`test_phase01_architecture.py` passes cleanly) |

---

## 3. Target Files
- `agent_mama/core/patterns_spec.py`
- `agent_mama/core/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase63_patterns_spec.py`
