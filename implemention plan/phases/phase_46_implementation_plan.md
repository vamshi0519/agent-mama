# Phase 46 Implementation Plan — Scan Mode, Chain Family & Constraint Planner (`analyze_scan_chains`)

- **Phase:** Phase 46 (Stage G Part 4)
- **Milestone Covered:** [`M058`](../milestones/M058_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_46_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_46_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 46 creates [`agent_mama/dft/scan_inserter.py`](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/scan_inserter.py) (`Layer 2`) with the **Scan Mode (up to 64 modes), Chain Family & Constraint Planner (`ScanChainPlanner` / `analyze_scan_chains`)**. Users in `ANALYSIS>` can configure chain count/length targets, all six single-property splitting constraints, scan enable/signal/pin/lockup/pipeline options, inspect virtual chains via `report_scan_chains` and `report_scan_volume`, iteratively adjust constraints, and re-run `analyze_scan_chains` before any netlist mutation (`Milestone M058`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/scan_inserter.py` | **Create** | `ScanInsertionOptions`, `ScanChainFamilySpec`, `ScanEnableSpec`, `ScanSignalTemplates`, `ScanPinMapping`, `LockupOptions`, `SiPipeliningOptions`, `VirtualChainElement`, `VirtualChainSpec`, `VirtualScanModePlan`, `ScanPlanReport`, `ScanChainPlanner`, and `plan_scan_chains` |
| `agent_mama/dft/__init__.py` | **Modify** | Export Phase 46 scan configuration & planner APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Wire `set_scan_insertion_options`, `get_scan_insertion_options`, `create_scan_chain_family`, `delete_scan_chain_family`, `report_scan_chain_families`, `set_scan_enable`, `get_scan_enable`, `set_scan_signals`, `get_scan_signals`, `set_scan_pins`, `get_scan_pins`, `set_lockup_options`, `get_lockup_options`, `set_si_pipelining`, `get_si_pipelining`, `report_scan_volume`; upgrade `add_scan_mode` (64-mode cap + families), `report_scan_modes`, `analyze_scan_chains`, and `report_scan_chains` |
| `tests/test_phase46_scan_planner.py` | **Create** | Verify chain-count/length balancing, all 6 `-single_*_chains` constraints, falling-before-rising ordering, segment preservation, 64-mode cap, iterative `ANALYSIS>` replanning without `DesignIR` mutation, KB guardrails, and full regression (`M058`) |

---

## 3. Architecture & Technical Design (`Layer 2`: `scan_inserter.py`)

### 3.1 Option & Family Models
- Supports `set_scan_insertion_options`, `create_scan_chain_family`, `add_scan_mode` (enforcing `MAX_SCAN_MODES = 64`), `set_scan_enable`, `set_scan_signals`, `set_scan_pins`, `set_lockup_options`, and `set_si_pipelining`.

### 3.2 Constraint-Driven Virtual Chain Partitioning (`ScanChainPlanner`)
- Consumes `ScanElementClassifier` outputs + `DesignIR` `Instance.attributes` (`cluster`, `scan_class`, `attribute_set`) + registered `ScanSegmentSpec`s cleanly with **zero mutation to `DesignIR`**.
- Partitions elements by active `-single_clock_domain_chains`, `-single_clock_edge_chains`, `-single_power_domain_chains`, `-single_cluster_chains`, `-single_class_chains`, and `-single_attribute_set_chains`.
- Balances chain counts/lengths, places `negedge` elements before `posedge` elements inside mixed chains, predicts inter-clock/edge lockup sites, and assigns template/explicit `SI`/`SO` pin names.

---

## 4. Planned Verification (`tests/test_phase46_scan_planner.py`)

1. `-chain_count` & `-chain_length` balancing, mixed falling-before-rising ordering, atomic `add_scan_segments` preservation, and zero `DesignIR` mutation.
2. All 6 `-single_*_chains` split policies + live constraint refinement & re-running `analyze_scan_chains` / `report_scan_chains` in `ANALYSIS>`.
3. 64-mode enforcement (`65th` raises `TessentCommandError`), chain family overrides, scan enable/signal/pin/lockup/pipeline getters/setters, KB mode checks, and full `python -m unittest discover -s tests -v`.
