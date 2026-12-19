# Milestone M067 Implementation Plan: Chain Test & Random Pattern Fault Simulation

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M067`
> **Phase Link:** Phase 53 — Random Pattern Simulation & Chain Test Pattern Generator
> **Status:** Completed (Verified `tests/test_phase53_random_chain_test.py`, full suite 199/199 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M067:** Chain test and random fault-simulation pass executes with authentic Tessent progress tables.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M067-1` | Chain test generation (`set_chain_test`, `create_patterns`) | Emits `PatternType.CHAIN_TEST` (`00110011...`) across all configured `ScanChain`s with accurate inversion-parity `scan_unloads` |
| `M067-2` | Phase 1 random pattern generation & `< 0.5%` cutoff | Runs 64-bit random fault-simulation passes via `BitParallelFaultSimulator`, drops `DS` faults, keeps only detecting patterns, and stops when pass detection falls below `0.5%` of remaining `ND` faults |
| `M067-3` | Constraint & contention skip guardrails | Automatically skips Phase 1 random pass when active ATPG constraints (`input_constraints`/`cell_constraints`) or `set_contention_handling prevent|abort` are configured |
| `M067-4` | Authentic Tessent progress table & `simulate_patterns -source random` | Emits tabular progress rows (`Stage`, `Patterns`, `Detected(DS)`, `Remaining(ND)`, `Pass_Eff(%)`, `Test_Cov(%)`) and updates `report_patterns` / `report_fault_classes` |

---

## 3. Target Files
- `agent_mama/atpg/atpg_engine.py` — `ChainTestOptions`, `RandomPatternOptions`, `ContentionHandlingOptions`, `AtpgEngine`, and progress table formatter
- `agent_mama/atpg/__init__.py` — Layer-clean exports
- `agent_mama/shell/dispatcher.py` — `set_chain_test`, `get_chain_test`, `set_random_patterns`, `get_random_patterns`, `set_contention_handling`, `get_contention_handling`, `create_patterns`, `simulate_patterns -source random`, `report_patterns`, `delete_patterns`
- `tests/test_phase53_random_chain_test.py` — Dedicated `M067` test suite
