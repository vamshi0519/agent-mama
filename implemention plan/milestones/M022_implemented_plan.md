# Milestone M022 Implemented Plan — Native RTL Lowering: Combinational Control & Datapath

- **Milestone ID:** `M022`
- **Stage & Phase:** Stage C — Phase 18
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_18_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_18_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Synthesized combinational RTL blocks match original RTL truth tables across exhaustive/random simulation vectors.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.synthesizer`, zero external EDA binaries such as Yosys).
2. Complete lowering of `assign`, `always @(*)`/`always_comb`, `always_latch`, `if/else`, `case`/`casex`/`casez`, static `for` loops, bitwise/reduction/shift/adder/subtractor/comparator/multiplier/divider datapaths, and inferred latches.
3. Topological resolution of out-of-order `assign` chains and dynamic bit/part-select mux trees.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/synthesizer.py) | Lines 1–1507, 2074–2289: `GenericNetlistBuilder`, `CombinationalLowerer`, `CombinationalSynthesisResult`, `InferredLatchInfo`, `evaluate_generic_module` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports combinational synthesis classes and functions |
| [tests/test_phase18_comb_synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase18_comb_synthesizer.py) | M022 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Constants & Primitives:** `CONST_0 = 0`, `CONST_1 = 1`, `CONST_X = 2`, `CONST_Z = 3`, `_MAX_COMB_LOOP_ITERS = 65_536`, `_NAME_TO_GATE_TYPE`.
- **Builder & IR (`GenericNetlistBuilder`):** Emits primitives `TIE0`, `TIE1`, `TIEX`, `TIEZ`, `PI`, `BUF`, `INV`, `AND2`, `OR2`, `XOR2`, `MUX2`, `DLAT`; `emit_nand2`/`emit_nor2`/`emit_xnor2` compose `emit_inv` + 2-input primitive.
- **Lowerer (`CombinationalLowerer`):**
  - Data classes: `InferredLatchInfo` (`SYNTH-101` warning for inferred latch / `SYNTH-102` note for explicit `always_latch`), `ExprVec`, `_GenericNode`, `CombinationalSynthesisResult`.
  - Supports dynamic bit indexing (`_dynamic_bit_select` mux tree), dynamic indexed part-select (`base +: W` / `base -: W`), bounded 16-bit restoring divider (`_divmod_vecs`), and topological ordering of `assign` networks.
  - Entrypoints: `synthesize_combinational_module()`, `synthesize_combinational_design()`, `evaluate_generic_module()`.
- **Error Codes:** `SYNTH-103` (unsupported LHS), `SYNTH-104` (unsupported expr/op/stmt), `SYNTH-105` (dynamic `/`/`%` width > 16), `SYNTH-106` (for-loop error / > 65,536 iterations).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Extended Combinational Capabilities:** Added `CONST_Z`/`TIEZ` support, dynamic bit/indexed-part-select lowering, bounded 16-bit restoring divider (`_divmod_vecs`), and topological `assign` ordering.
2. **Symbol Name Alignment:** Implemented dataclass is named `InferredLatchInfo` (mentioned alongside `InferredLatchDiagnostic` in `phase_18_plan.md`).

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase18_comb_synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase18_comb_synthesizer.py) (`TestPhase18CombSynthesizer`, 4/4 tests passing):
- `test_exhaustive_adder_subtractor_comparator_and_shifter_truth_tables`
- `test_multiplier_divider_and_out_of_order_assigns`
- `test_always_comb_if_else_casez_for_loop_and_dynamic_mux`
- `test_inferred_latch_and_always_latch_behavior`

---

## 6. Downstream Dependencies & Readiness

Subclassed directly by `RtlSynthesizer` (`M023`) for full combinational + sequential module synthesis and feeds `TechnologyMapper` (`M024`).
