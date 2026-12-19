# Milestone M085 Implementation Plan: Clock Period & Parallel Shift Cell Monitoring

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M085`
> **Phase Link:** Phase 67 — Clock Period Monitoring & Parallel Shift Cell Monitoring
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M085:** Serial shift bugs immediately pinpoint the exact failing scan cell index and shift cycle.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M085-1` | Clock period monitoring (1% tolerance, `TESSENT_CLOCK_MONITOR_CYCLES`) | Clean clocks pass within 1% tolerance; out-of-spec clock period shifts trigger `[CLK_MON]` `ClockViolationRecord(kind="PERIOD")` up to `TESSENT_CLOCK_MONITOR_CYCLES` |
| `M085-2` | OCC fast-clock transition checks | Detects unexpected OCC fast-clock activity during scan shift (`scan_enable == 1`) and validates capture burst edges |
| `M085-3` | `SIM_PARALLEL_MONITOR` / `SIM_SHIFT_DEBUG` shift cell comparison | Compares every scan cell (`0..N-1`) after each serial shift cycle during `LOAD` and `UNLOAD`; captures per-cycle `[SHIFT_DEBUG]` cell traces |
| `M085-4` | Exact scan cell index & shift cycle localization | Stuck scan cell or broken mid-chain shift link immediately pinpoints `(pattern_id, phase, chain_name, cell_idx, hier_instance, shift_cycle, expected_bit, actual_bit)` before reaching `scan_out` |

---

## 3. Target Files
- `agent_mama/sim/monitors.py`
- `agent_mama/sim/simulator.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase67_monitors.py`
