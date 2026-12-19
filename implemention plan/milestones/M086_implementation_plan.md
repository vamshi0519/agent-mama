# Milestone M086 Implementation Plan: SDF-Annotated Timing & Hold/Skew Race Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M086`
> **Phase Link:** Phase 68 — IEEE 1497 SDF Parser & Back-Annotated Timing Simulation
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M086:** SDF-annotated serial simulation catches real hold-time / clock-skew races when lockup cells are missing and passes cleanly once fixed.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M086-1` | IEEE 1497 `.sdf` parser (`DELAYFILE`, `IOPATH`, `INTERCONNECT`, `TIMINGCHECK`) | Parses `TIMESCALE`, `CELL`, `INSTANCE`, min/typ/max triplets, rise/fall `IOPATH`, `INTERCONNECT`, `SETUP`, and `HOLD` specs into picosecond values |
| `M086-2` | Event kernel back-annotation & `$setup`/`$hold` enforcement | Annotates rise/fall gate delays and per-pin `INTERCONNECT` skew; triggers `TimingViolationRecord` + `X`-corruption on `$setup`/`$hold` window breaches |
| `M086-3` | Missing-lockup hold/skew failure vs. fixed pass | SDF-annotated serial simulation of a cross-domain/skewed scan path without a lockup latch catches `$hold`/race `X`-corruption; inserting a lockup latch eliminates violations and passes 100% |
| `M086-4` | Shell SDF workflow | `read_sdf`, `set_sdf_options`, `report_sdf`, `run_testbench_simulations -sdf`, `report_timing_violations`, and `delete_sdf` operate cleanly |

---

## 3. Target Files
- `agent_mama/sim/sdf_parser.py`
- `agent_mama/sim/event_kernel.py`
- `agent_mama/sim/simulator.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase68_sdf_timing.py`
