# Milestone M066 Implementation Plan: 64-Bit Bit-Parallel Fault Simulation

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M066`
> **Phase Link:** Phase 52 — 64-Bit Bit-Parallel Combinational/Scan Fault Simulator
> **Status:** Completed (Verified `tests/test_phase52_bit_parallel_sim.py`, full suite 196/196 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M066:** Bit-parallel fault simulator runs 64 patterns per pass accurately and matches brute-force single-pattern reference simulation 100%.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M066-1` | 64-lane 4-value (`0/1/X/Z`) `(val, x_mask, z_mask)` primitive evaluators | Exact IEEE-1364 / Tessent bitwise evaluation across `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `ZHOLD`, and `TIE0/1/X` |
| `M066-2` | Multi-batch (`> 64` patterns) & scan-capture simulation | Packs batches cleanly into 64-bit words, drives `PI` + scan-chain `DFF` loads, and checks observations at `PO`s + capture `DFF`s |
| `M066-3` | Event-driven selective-trace fault injection & fault dropping (`DS`) | Supports both input-pin and output-pin fault injection, stops trace at `diff_mask == 0`, drops `DS` faults immediately, and records earliest `detected_pattern_id` |
| `M066-4` | Possible detection (`PT`/`PU`) & `set_possible_credit` | Tracks good-known vs. faulty-`X`/`Z` (`posdet`), promotes `PT` accurately, and honors `set_possible_credit` (`0%`/`50%`/`100%`) in `FaultStatistics` |
| `M066-5` | 100% reference parity vs. brute-force single-pattern simulation | Random & directed 4-value multi-batch stress suites match single-pattern scalar simulation 100% on every fault's class and detecting pattern ID |

---

## 3. Target Files
- `agent_mama/atpg/bit_parallel_sim.py` — 64-bit 4-value evaluator, selective-trace injector, fault dropper, and scalar reference comparator
- `agent_mama/atpg/__init__.py` — Layer-clean exports
- `agent_mama/shell/dispatcher.py` — `set_possible_credit`, `get_possible_credit`, and `simulate_patterns` integration
- `tests/test_phase52_bit_parallel_sim.py` — Dedicated `M066` test suite
