# Milestone M026 Implemented Plan — Built-In RTL-to-Gate Equivalence Checker

- **Milestone ID:** `M026`
- **Stage & Phase:** Stage C — Phase 21
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_21_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_21_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Built-in equivalence check verifies synthesized gate netlist matches RTL behavior (exhaustive truth tables on small inputs, seeded random/sequential simulation on larger designs, catching injected logic bugs).

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.equivalence`, pure Python stdlib, zero external equivalence tools).
2. Independent 4-value (`'0' | '1' | 'X' | 'Z'`) RTL AST reference simulator (`RtlReferenceSimulator`) compared against `simulate_mapped_module()` (`M024`) over identical input stimulus.
3. Detailed mismatch diagnostics (`EquivalenceMismatch`) identifying failing port/register, vector index, RTL expected value, and Gate observed value.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/equivalence.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/equivalence.py) | Lines 1–763: `EquivalenceMismatch`, `EquivalenceResult`, `_RtlVal`, `RtlReferenceSimulator`, `_generate_test_vectors`, `verify_rtl_equivalence` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `EquivalenceMismatch`, `EquivalenceResult`, `RtlReferenceSimulator`, `verify_rtl_equivalence` |
| [tests/test_phase21_stage_c_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase21_stage_c_regression.py) | M026 verification test |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Models:** `EquivalenceMismatch`, `EquivalenceResult`, `_RtlVal` (4-value `'0'|'1'|'X'|'Z'` representation).
- **Reference Simulator (`RtlReferenceSimulator`):** Directly interprets `ModuleAst` combinational and sequential constructs (`assign`, `always`, `if/else`, `case/casex/casez`, blocking/non-blocking assignments, clock edges, async/sync reset/set) without sharing lowering code with `synthesizer.py`.
- **Verifier (`verify_rtl_equivalence`):**
  - `_generate_test_vectors`: generates exhaustive vectors when `total_bits <= 8` (`2^8 = 256` vectors), and seeded random vectors (`seed=2026`, default `random_vectors=128`) above 8 bits.
  - Compares primary outputs across all combinational/sequential vectors and returns `EquivalenceResult(equivalent=bool, mismatches=...)`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Exhaustive Input Bit Threshold:** `phase_21_plan.md` cited `<= 10` total primary input bits for exhaustive combinational checking; the implemented threshold in `_generate_test_vectors` is `total_bits <= 8` (up to 256 vectors), switching to `"sampled_combinational"` (`seed=2026`, default `random_vectors=128`) above 8 bits.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase21_stage_c_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase21_stage_c_regression.py) (`TestPhase21StageCRegression`):
- `test_m026_equivalence_checker_exhaustive_and_fault_detection` (verifies exhaustive combinational and multi-cycle sequential equivalence pass, plus immediate mismatch detection when an intentional bug is injected into the synthesized gate netlist).

---

## 6. Downstream Dependencies & Readiness

Integrated directly into `SynthesisManager.run_synthesis()` (`M025`) to gate RTL-to-Gate synthesis accuracy prior to Stage D/F DFT insertion.
