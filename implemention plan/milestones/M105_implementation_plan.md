# Milestone M105 Implementation Plan: 10k+ Gate Scaling Within Interactive Latency Budgets

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M105`
> **Phase Link:** Phase 83 — Performance Profiling, Large-Netlist Scaling & Error Hardening
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M105:** 10k+ gate designs complete scan insertion, ATPG, and parallel/serial simulation smoothly within interactive latency budgets.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M105-1` | 10k+ Gate Flattening & Scan Insertion | A 10,000+ gate hierarchical/flat netlist completes flattening, `check_design_rules`, `insert_test_logic -scan on`, and `verify_scan_chains -simulate_shift` within interactive latency budget |
| `M105-2` | 10k+ Gate ATPG (`create_faults` + `create_patterns`) | 64-bit selective-trace `BitParallelFaultSimulator` and PODEM ATPG generate patterns cleanly on 10k+ gate designs within interactive latency budget |
| `M105-3` | 10k+ Gate Parallel & Serial Simulation | `write_patterns` + `run_testbench_simulations -parallel` and `-serial` complete with `0` mismatches within interactive latency budget |
| `M105-4` | Schematic LOD, VCD Decimation & Error Hardening | `build_visualizer_snapshot` stays bounded via LOD on 10k+ gate designs, `schematic.js` / `waveform.js` include LOD/decimation, and malformed regex/HDL/VCD/Verilog edits recover gracefully without crashing shell or WS server |

---

## 3. Target Files
- `agent_mama/dft/flattener.py`
- `agent_mama/atpg/bit_parallel_sim.py`
- `agent_mama/sim/simulator.py`
- `agent_mama/shell/commands_visualizer.py`
- `agent_mama/ui/static/schematic.js`
- `agent_mama/ui/static/waveform.js`
- `tests/test_phase83_scaling_hardening.py`
