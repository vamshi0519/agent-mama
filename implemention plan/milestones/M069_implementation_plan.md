# Milestone M069 Implementation Plan: Sequential Time-Frame ATPG Across Depths 2..8

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M069`
> **Phase Link:** Phase 55 — Sequential Time-Frame ATPG (Non-Scan Flops, Latches & RAMs)
> **Status:** Completed (`test_phase55_seq_atpg.py` & full regression suite passed)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M069:** Partial-scan and non-scan-latch designs achieve deterministic coverage across sequential depths 2..8.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M069-1` | Partial-scan / non-scan `DFF` pipeline (depths 2..8) | Iterative-deepening time-frame unrolling (`-sequential 2..8`) justifies & propagates stuck-at faults across non-scan `DFF` stages (`PatternType.CLOCK_SEQUENTIAL` / `MULTIPLE_LOAD`), raising coverage from low combinational plateau to `100%` testable `DS` |
| `M069-2` | Transparent latch (`D6` / `DLAT`) ATPG | Evaluates latch enable transparency and hold semantics cleanly across unrolled frames, detecting faults through latch-bounded paths |
| `M069-3` | Sequential RAM read/write ATPG (`ram_sequential`) | Generates multi-cycle write-then-read sequences across `GateType.RAM` arrays (`set_ram_sequential_options`), detecting write-path and read-path faults |
| `M069-4` | Persistent multi-frame fault simulation & shell flow | `simulate_patterns` accurately verifies persistent faulty-machine state across cycles `0..K-1`; `set_pattern_type`, `set_atpg_limits -sequential`, `get_atpg_sequential_depth`, `get_atpg_ram_depth` pass cleanly |

---

## 3. Target Files
- `agent_mama/core/models.py` — Multi-cycle `Pattern.frames` field with full serialization compatibility
- `agent_mama/atpg/seq_atpg.py` — Time-frame unroller, 5-value sequential PODEM solver (`DFF`/`DLAT`/`RAM`), and multi-frame fault simulator
- `agent_mama/atpg/atpg_engine.py` & `agent_mama/atpg/__init__.py` — Phase 3 sequential pass integration & exports
- `agent_mama/shell/dispatcher.py` — `set_pattern_type`, `get_pattern_type`, `get_atpg_sequential_depth`, `get_atpg_ram_depth`, `set_ram_sequential_options`, `get_ram_sequential_options`, `set_atpg_limits -sequential|-ram_depth`
- `tests/test_phase55_seq_atpg.py` — Dedicated `M069` verification suite
