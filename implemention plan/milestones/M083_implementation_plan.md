# Milestone M083 Implementation Plan: Native 4-State Event-Driven Verilog Kernel

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M083`
> **Phase Link:** Phase 65 — Native 4-State Event-Driven Verilog Kernel
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M083:** Native kernel simulates arbitrary gate-level netlists + Verilog cell models with zero external simulators.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M083-1` | 4-state algebra & tri-state resolution | Full `0`/`1`/`X`/`Z` evaluation across combinational primitives (`AND/OR/NAND/NOR/XOR/XNOR/INV/BUF/MUX/TSD`), `X`-masking (`0&X=0`, `1|X=1`), multi-driver contention (`0+1=X`), and `ZHOLD`/`BUS` keeper retention |
| `M083-2` | `heapq` event queue with inertial & transport delays | Deterministic `(time_ps, delta_rank, seq_id)` scheduling; inertial delay cancels glitches shorter than propagation delay while transport delay preserves every scheduled edge |
| `M083-3` | Sequential primitives & Verilog cell model compilation | Simulates `DFF`/`SDFF` (scan shift & capture, async set/reset), `DLAT`, and `RAM` directly from `DesignIR` + `CellLibraryRegistry` (generic/parsed Verilog/Tcelllib/Liberty cells) and `FlatModel` without external simulators |
| `M083-4` | Procedural testbench stimulus & layer isolation | `force`/`release`, `pulse`, `measure`, `expect`, and `wait_cycles` drive multi-cycle stimulus accurately; `test_phase01_architecture.py` confirms strict Layer 2 isolation (`agent_mama/sim`) |

---

## 3. Target Files
- `agent_mama/sim/event_kernel.py`
- `agent_mama/sim/__init__.py`
- `tests/test_phase65_event_kernel.py`
