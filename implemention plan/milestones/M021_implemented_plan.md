# Milestone M021 Implemented Plan — Pass-2 Elaboration: Bit-Blasting, Bus Slicing & RTL/Gate Classification

- **Milestone ID:** `M021`
- **Stage & Phase:** Stage C — Phase 17
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_17_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_17_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Arbitrary hierarchical designs produce exact bit-level connectivity graphs and accurate RTL-vs-Gate classification.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.elaborator`, pure Python stdlib).
2. Exact bit-level driver/load resolution for vector slices, concatenations, replications, and arrayed port connections.
3. Automatic module abstraction classification (`GATE`, `RTL`, `MIXED`, `BLACKBOX`) with Tessent `-rtl`/`-no_rtl`/`-no_limited_rtl` enforcement.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/elaborator.py) | Lines 842–932, 1049–1919, 1947–1971, 3120–3146, 3290–3306: `_Pass2Elaborator`, `ModuleConnectivityGraph`, `BitDriverLoad`, `NetDiagnostic`, `set_design_level`, `report_connectivity_lint` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `NetDiagnostic`, `BitDriverLoad`, `ModuleConnectivityGraph` |
| [tests/test_phase17_pass2_elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase17_pass2_elaborator.py) | M021 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Diagnostics & Bit-Level Graph:**
  - `NetDiagnostic`: records `"multi_driver"`, `"undriven"`, `"width_mismatch"`, `"out_of_bounds"`, `"rtl_disallowed"`, and `"comb_loop"` diagnostics.
  - `BitDriverLoad` & `ModuleConnectivityGraph`: provides `get_bit_drivers()`, `get_bit_loads()`, `multi_driven_bits()`, `undriven_bits()`, and `to_dict()`.
- **Pass-2 Engine (`_Pass2Elaborator`):**
  - Resolves bit-blasted connections, constant propagation (`1'b0`/`1'b1`/`1'bx`/`1'bz`), structural signal checks (`_is_structural_signal_expr`), statement driver/load extraction (`_collect_stmt_lvalue_and_load_exprs`, `_collect_expr_signal_refs`), and abstraction classification (`GATE` vs. `RTL` vs. `MIXED` vs. `BLACKBOX`).
  - `DesignElaborationManager.set_design_level(...)` and `report_connectivity_lint()`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Internal Pass-2 Class:** `phase_17_plan.md` sketched public `BitBlastResolver` and `Pass2Elaborator`; the codebase consolidates them into internal `_Pass2Elaborator` invoked by `DesignElaborationManager`.
2. **Diagnostic Representation vs. Exceptions:** Out-of-bounds slices and width mismatches emit structured `NetDiagnostic` items (`kind="out_of_bounds"` / `"width_mismatch"`) rather than raising `ELAB-210`/`ELAB-211` exceptions immediately.
3. **`no_rtl` Enforcement Policy:** In `_enforce_design_level_policy`, `ELAB-212` `ElaborationError` is raised when `design_level_mode == "no_rtl"` AND (`strict_no_rtl=True` OR `no_limited_rtl=True`); when both flags are `False`, it records `NetDiagnostic(kind="rtl_disallowed", severity=Severity.WARNING)` and warnings without raising.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase17_pass2_elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase17_pass2_elaborator.py) (`TestPhase17Pass2Elaborator`, 3/3 tests passing):
- `test_bit_blasting_part_selects_concat_constants_and_arrayed_slicing`
- `test_multi_driver_undriven_const_propagation_and_width_mismatch`
- `test_rtl_vs_gate_classification_and_no_rtl_policies`

---

## 6. Downstream Dependencies & Readiness

Feeds exact bit connectivity and RTL module classification into `RtlSynthesizer` (`M022`–`M023`) and `ElaborationLintReport` (`M027`).
