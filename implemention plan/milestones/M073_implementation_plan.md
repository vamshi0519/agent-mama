# Milestone M073 Implementation Plan: Tessent `report_statistics` Sub-Class & Hierarchy Parity

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M073`
> **Phase Link:** Phase 58 — Tessent Testability Reporting, `analyze_fault` & Sub-Class Analysis
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M073:** `report_statistics` matches Tessent tabular reports down to every fault sub-class.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M073-1` | Complete fault sub-class accounting | Exact reporting of `DS`, `DI`, `DR`, `DF`, `PT`, `PU`, `AU` (`AU.PC`, `AU.CC`, `AU.TC`), `UC`, `UO`, `UU`, `TI`, `BL`, `RE`, `ND` across collapsed sites and weighted counts |
| `M073-2` | Tessent coverage formula parity | Verified arithmetic for `Test Coverage (%)`, `Fault Coverage (%)`, `ATPG Effectiveness (%)`, and configurable `possible_credit` |
| `M073-3` | All report modes (`-Detailed_analysis`, `-DI`, `-Hierarchy`, `-Clock_domains`, `-CSV`) | Clean formatted tables per submodule, per clock domain, and valid RFC-4180 CSV export |

---

## 3. Target Files
- `agent_mama/atpg/fault_manager.py` — `StatisticsReportOptions`, `format_statistics_report`
- `agent_mama/shell/commands_atpg_sim.py` & `dispatcher.py` — `report_statistics` switches & handler
- `tests/test_phase58_reporting_and_stage_h.py` — `M073` statistics & CSV assertions
