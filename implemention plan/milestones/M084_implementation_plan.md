# Milestone M084 Implementation Plan: End-to-End Parallel & Serial Testbench Simulation

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M084`
> **Phase Link:** Phase 66 — Native Testbench Runner (Parallel & Serial `.v`/`.vec`/`.cfg`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M084:** Both **Parallel** and **Serial** chain + scan testbenches simulate end-to-end with zero miscompares on clean scan-inserted designs.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M084-1` | `.v`/`.vec`/`.cfg`/`.po.name`/`.chain.name` bundle loader | Parses single/multi-chunk testbench manifests, pin/chain mappings, and all plusargs (`+STARTPAT`, `+ENDPAT`, `+CHAINTEST`, `+SKIP_SETUP`, `+END_AFTER_SETUP`, `+CONFIG`) without Layer 2 `sim -> atpg` coupling |
| `M084-2` | Parallel testbench execution (`MODE = parallel`) | Backdoor-loads scan chains via `.chain.name` cell order, applies PI + capture clocks, verifies PO strobes and scan cell unload bits with zero miscompares on clean scan-inserted designs |
| `M084-3` | Serial testbench execution (`MODE = serial`) | Shifts scan chains bit-by-bit through `scan_in` under `scan_enable` + clock cycles, executes functional capture, verifies POs, and shifts out `scan_out` matching expected `UNLOAD` vectors with zero miscompares |
| `M084-4` | Logs, mismatch detection & shell integration | Emits `simulator.compilation_log` + `"no error between simulated and expected patterns"` on clean runs, reports exact failing pattern/bit on corrupted vectors, and passes `run_testbench_simulations` / `check_testbench_simulations` / `report_simulation_logs` |

---

## 3. Target Files
- `agent_mama/sim/simulator.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase66_tb_runner.py`
