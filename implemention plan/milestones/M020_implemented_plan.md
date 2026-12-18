# Milestone M020 Implemented Plan — Pass-1 Elaboration: Parameters, `generate` Unrolling & Hierarchy Tree

- **Milestone ID:** `M020`
- **Stage & Phase:** Stage C — Phase 16
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_16_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_16_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Hierarchical parameterized RTL and netlist designs elaborate deterministically with `report_current_design`, `report_modules`, `report_black_boxes`, and `report_design_sources`.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.elaborator`, pure Python stdlib).
2. Deterministic parameter evaluation (`#(...)`, `localparam`, `defparam`), `generate for`/`if`/`case` unrolling, arrayed instance expansion, and `-y`/`-v` lazy library search.
3. Clean blackbox management (`add_black_boxes`, `delete_black_boxes`, `-interface_only`) and library stdcell boundary resolution via `CellLibraryRegistry`.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/elaborator.py) | `DesignElaborationManager`, `ElaborationOptions`, `ElaborationResult`, `UnrolledModuleArtifact`, `ConstVal`, `_ConstEvaluator`, `BlackBoxRecord`, reporting APIs |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports elaboration manager, options, result, and constant evaluators |
| [tests/test_phase16_elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase16_elaborator.py) | M020 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Constants & Evaluators:** `_BUILTIN_GATES` (14 gates), `ConstVal`, `_ConstEvaluator`, `parse_verilog_literal`, `parse_verilog_literal_bits`, `_coerce_const`, `eval_const_expr`, `_substitute_ast_node`.
- **Data Models:** `SourceUnit`, `_ModuleEntry`, `BlackBoxRecord`, `UnrolledModuleArtifact`, `ElaborationResult`, `ElaborationOptions(allow_unresolved_blackboxes=True, duplicate_module_policy="override", max_generate_iterations=100_000, max_hierarchy_depth=256, pass_level=2, design_level_mode="default", no_limited_rtl=False, strict_no_rtl=False)`.
- **Manager (`DesignElaborationManager`):**
  - Source/library management: `read_verilog`, `set_design_include_directories`, `set_design_macros`, `set_logical_design_libraries`, `add_black_boxes`, `delete_black_boxes`.
  - Elaboration: `set_current_design(top_module, *, parameters=None, options=None) -> DesignIR`, `last_elaboration()`, `elaborate_verilog_design(...)`.
  - Reports: `report_current_design()`, `report_modules()`, `report_black_boxes()`, `report_design_sources()`.
- **Error Taxonomy:** `ELAB-002`..`ELAB-004`, `ELAB-101`..`ELAB-113`, `ELAB-201`..`ELAB-206`, `ELAB-301`..`ELAB-303`, `ELAB-404`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Class Consolidation:** Implemented around `DesignElaborationManager` rather than splitting into separate `Pass1Elaborator`, `ElaborationSession`, and `DesignSourceStore` classes described in `phase_16_plan.md`.
2. **Specialization Naming:** Parameterized variants are deterministically named `f"{base_name}__P{idx}"` rather than encoding all parameter key/values into the suffix (`mod__P1_4__P2_8`).
3. **API Signatures:** `pass_level` is configured via `ElaborationOptions(pass_level=...)` rather than a keyword arg on `set_current_design()`; `set_current_design()` returns `DesignIR` and caches `ElaborationResult` in `last_elaboration()`; `read_verilog()` accepts `format_name=` instead of `format=`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase16_elaborator.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase16_elaborator.py) (`TestPhase16Elaborator`, 4/4 tests passing):
- `test_parameter_overrides_localparam_defparam_and_specialization_determinism`
- `test_generate_for_if_case_and_arrayed_instantiations`
- `test_logical_libraries_lazy_search_blackboxes_stdcells_and_reports`
- `test_elaboration_error_cases`

---

## 6. Downstream Dependencies & Readiness

Extends directly into Pass-2 bit-blasting (`M021`), RTL synthesis (`M022`, `M023`), elaboration lint (`M027`), and `CommandDispatcher` (`M029`).
