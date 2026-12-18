# Milestone M047 Implementation Plan — `G` & `P1`–`P96` DRC Engine & `SETUP -> ANALYSIS` Gate

- **Milestone ID:** `M047`
- **Stage & Phase:** Stage F — Phase 37
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_37_implementation_plan.md](../phases/phase_37_implementation_plan.md)
- **Brain Artifact Plan:** [phase_37_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_37_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L267):**
General and Procedure violations halt `SETUP -> ANALYSIS` transition with exact Tessent error formatting.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/drc_engine.py`, `agent_mama/dft/drc_rules_gp.py`): imports Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), and sibling `dft` modules only.
2. All `set_drc_handling` overrides validate against `DrcKnowledgeBase` policies (`KB-003` / non-overridable rules enforced).
3. Unresolved fatal/error `G` or `P` violations block `set_system_mode analysis` (`TessentModeError` `MODE-004` / `DrcViolationError`) unless downgraded, waived, or bypassed with `-force` / `-ignore_errors`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/drc_engine.py`: `DrcAnalysisOptions`, `DrcContext`, `DrcRunReport`, `DrcEngine`
- `agent_mama/dft/drc_rules_gp.py`: `evaluate_g_rules`, `evaluate_p_rules`
- `agent_mama/dft/__init__.py`: Export Phase 37 DRC APIs
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `check_design_rules`, `set_drc_handling`, `get_drc_handling`, `report_drc_rules`, `report_drc_violations`, `clear_drc_violations`, `waive_drc_violation`, `unwaive_drc_violation`, `report_waived_drcs`, `set_drc_analysis_options`, `get_drc_analysis_options`, `write_drc_report`, plus `SETUP -> ANALYSIS` gating
- `tests/test_phase37_drc_gp.py`: `M047` verification suite

---

## 3. Acceptance Matrix (`tests/test_phase37_drc_gp.py`)

- `check_design_rules` detects targeted `G1`–`G14` setup/constraint/clock conflicts and `P1`–`P96` `.testproc` cycle/waveform violations.
- `set_drc_handling`, `get_drc_handling`, and `waive_drc_violation` dynamically adjust violation severities & blocking status per `drc_kb.json`.
- Fatal `G`/`P` violations cleanly halt `SETUP -> ANALYSIS` transition with Tessent formatting (`// Error: ...`), while clean procedures transition smoothly, and full `python -m unittest discover -s tests -v` passes with zero regressions.
