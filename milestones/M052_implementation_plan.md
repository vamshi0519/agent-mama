# Milestone M052 Implementation Plan — All 23 DRC Rule Families Active in `DrcEngine`

- **Milestone ID:** `M052`
- **Stage & Phase:** Stage F — Phase 42
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_42_implementation_plan.md](../phases/phase_42_implementation_plan.md)
- **Brain Artifact Plan:** [phase_42_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_42_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L292):**
All 23 DRC rule families active inside the DRC engine.

**Architectural Invariants to Enforce:**
1. Every family key returned by `DrcKnowledgeBase.families` (all 23: `A`, `ASSERT`, `B`, `C`, `D`, `DFT_C`, `DFT_S`, `E`, `F`, `FN/FP/FG`, `G`, `I`, `ICL`, `K`, `P`, `R`, `S`, `SSN_ICL`, `SSN_R`, `T`, `V`, `W`, `XB`) is registered on `CommandDispatcher.drc_engine`.
2. Strictly **Layer 2**: plugin-family evaluators (`B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_ICL`, `SSN_R`) and `FN/FP/FG` bridge live inside `agent_mama/dft/` with zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
3. Rule filter matching (`-rule FN1`, `-rule B1`, `-rule SSN_R1`) dispatches cleanly without spawning false positives on unrelated plain circuits.

---

## 2. Acceptance Matrix (`tests/test_phase42_stage_f_finale.py`)

- `set(sh.drc_engine.registered_families()) == set(sh.session.drc_kb.families)` (`len == 23`).
- Injected faults across `B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_ICL`, `SSN_R`, and `FN/FP/FG` are detected via `check_design_rules`.
