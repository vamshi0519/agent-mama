# Milestone M072 Implementation Plan: `analyze_fault` Root-Cause & Cone Diagnostics

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M072`
> **Phase Link:** Phase 58 — Tessent Testability Reporting, `analyze_fault` & Sub-Class Analysis
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M072:** `analyze_fault` pinpoints exact `AU.PC`/`AU.CC`/`AU.TC`/`TI`/`BL`/`RE`/`UC`/`UO` root causes + schematic cones.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M072-1` | Constraint blockers (`AU.PC`, `AU.CC`, `AU.TC`) | `analyze_fault <pin> -stuck {0\|1}` / `-transition {rise\|fall}` identifies exact pin constraint (`AU.PC`), cell constraint (`AU.CC`), or SDC exception (`AU.TC`) blocking the fault |
| `M072-2` | Hard/untestable & aborted causes (`TI`, `BL`, `UU`, `RE`, `UC`, `UO`) | Accurately distinguishes constant-tied `TI`, blocked `BL`, unused `UU`, reconvergent redundant `RE`, uncontrolled abort `UC`, and unobserved abort `UO` |
| `M072-3` | Schematic cone & SCOAP trace | Reports backward controllability cone, forward observability cone, `CC0`/`CC1`/`CO` values, blocking pin/gate names, and remediation advice |

---

## 3. Target Files
- `agent_mama/atpg/analyzer.py` — `FaultAnalysisReport`, `analyze_fault_target`
- `agent_mama/atpg/__init__.py` — Exports
- `agent_mama/shell/commands_atpg_sim.py` & `dispatcher.py` — `analyze_fault` command wiring
- `tests/test_phase58_reporting_and_stage_h.py` — `M072` root-cause assertions
