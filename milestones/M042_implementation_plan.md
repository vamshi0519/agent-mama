# Milestone M042 Implementation Plan — Valid IEEE/LEF-DEF ScanDEF Emission & Reordering

- **Milestone ID:** `M042`
- **Stage & Phase:** Stage E — Phase 34 (ScanDEF)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_34_implementation_plan.md](../phases/phase_34_implementation_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L246):**
Valid ScanDEF files emit for physical synthesis/P&R reordering.

**Acceptance Matrix (`tests/test_phase34_scandef_param.py`):**
- `write_scan_order` (context `dft -scan`, modes `ANALYSIS>`/`INSERTION>`) emits valid IEEE LEF/DEF 5.8 `SCANCHAINS` (`START`, `FLOATING`, `ORDERED`, `STOP`, `PARTITION`, `MAXBITS`) with compliant Verilog/LEF-DEF escaping.
- Physical P&R reordering of elements inside a `.scandef` file reloads via `read_scan_order` (`apply_scan_order_to_design`) updating chain element ordering cleanly.
- `tsdb.write_tsdb_data` collateral `.scandef` emits full LEF/DEF 5.8 ScanDEF output.
