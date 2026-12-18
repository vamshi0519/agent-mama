# Milestone M058 Implementation Plan — Interactive Scan Mode, Family & Constraint Planning

- **Milestone ID:** `M058`
- **Stage & Phase:** Stage G — Phase 46
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_46_implementation_plan.md](../phases/phase_46_implementation_plan.md)
- **Brain Artifact Plan:** [phase_46_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_46_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L321):**
Users in `ANALYSIS>` can inspect `report_scan_chains`, adjust constraints, and re-run `analyze_scan_chains` before modifying the netlist.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/scan_inserter.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling `dft` modules. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Non-mutating virtual chain allocation: `analyze_scan_chains` leaves `DesignIR` completely unmodified while producing balanced virtual scan chains honoring `-chain_count`, `-chain_length`, all six `-single_*_chains` rules, `add_scan_segments`, and `negedge`-before-`posedge` ordering.
3. Supports up to 64 scan modes (`add_scan_mode`), named `ScanChainFamilySpec` overrides (`create_scan_chain_family`), and preserves backward-compatible tracing for pre-existing `add_scan_chains`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/scan_inserter.py`:
  - `ScanInsertionOptions`, `ScanChainFamilySpec`, `ScanEnableSpec`, `ScanSignalTemplates`, `ScanPinMapping`, `LockupOptions`, `SiPipeliningOptions`, `VirtualChainElement`, `VirtualChainSpec`, `VirtualScanModePlan`, `ScanPlanReport`, `ScanChainPlanner`, `plan_scan_chains`
- `agent_mama/dft/__init__.py`: Export Phase 46 symbols.
- `agent_mama/shell/dispatcher.py`: Bind `set_scan_insertion_options`, `get_scan_insertion_options`, `create_scan_chain_family`, `delete_scan_chain_family`, `report_scan_chain_families`, `set_scan_enable`, `get_scan_enable`, `set_scan_signals`, `get_scan_signals`, `set_scan_pins`, `get_scan_pins`, `set_lockup_options`, `get_lockup_options`, `set_si_pipelining`, `get_si_pipelining`, `report_scan_volume`, and enhance `add_scan_mode`, `report_scan_modes`, `analyze_scan_chains`, `report_scan_chains`.
- `tests/test_phase46_scan_planner.py`: `M058` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase46_scan_planner.py`)

- Balanced chain partitioning across `-chain_count` / `-chain_length`, atomic segment grouping, and falling-edge-before-rising-edge mixed ordering without modifying `DesignIR`.
- All six `-single_*_chains` split constraints (`clock_domain`, `clock_edge`, `power_domain`, `cluster`, `class`, `attribute_set`) enforced cleanly and re-plannable inside `ANALYSIS>`.
- 64-mode limit, chain families, KB mode checks, and full `python -m unittest discover -s tests -v` pass with zero regressions.
