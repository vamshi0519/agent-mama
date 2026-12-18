# Milestone M009 Implemented Plan — Unified Cell Library Manager & Cell Role Classifier

- **Milestone ID:** `M009`
- **Stage & Phase:** Stage B — Phase 07
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_07_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_07_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Registry resolves arbitrary vendor cell names purely via functional/attribute inspection (zero hardcoded vendor names).

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.library_parser`, importing only stdlib + Layer 0 `errors` + `core.models`).
2. Zero hardcoded vendor prefixes, cell names, or pin names anywhere in classification logic.
3. Multi-library management with configurable collision policies (`replace`, `no_overwrite`, `error`), area-ordered lookups, and `dont_use` filtering.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/library_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/library_parser.py) | `BooleanFunctionEvaluator`, `CellRoleClassifier`, `CellLibraryOptions`, `CellLibraryRegistry`, `VALID_DUPLICATE_POLICIES`, `ParserCallback` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports registry, classifier, options, and evaluator symbols |
| [tests/test_phase07_library_registry.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase07_library_registry.py) | M009 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Boolean Function Evaluator (`BooleanFunctionEvaluator`)
- Parses expressions using `!`, `~`, postfix `'` (negation); `&`, `&&`, `*`, and Liberty space-separated implicit AND (`A !B`); `|`, `||`, `+` (OR); `^` (XOR); parentheses `(...)`; constants `0`, `1`, `1'b0`, `1'b1`. Error codes: `LIB-010`, `LIB-011`, `LIB-012`.
- Methods & properties: `ast` (read-only property), `variables()`, `evaluate(env)`, `truth_table(var_order=None)`, `classify_combinational_role()`, `_is_mux2_truth_table(tt)`.
- Drops vacuous/unused variables prior to classification (e.g., `(A | !A) & B` resolves to `CellRole.BUF`) and handles up to 6 variables.

### 3.2 Vendor-Agnostic Role Classifier (`CellRoleClassifier`)
- `classify(cell: CellDef, *, force: bool = False) -> CellDef`:
  - Inspects cell attributes (`is_memory`, `memory`, `is_pad`, `pad_type`, `bus_keeper`, `is_blackbox`, `clock_gating_integrated_cell`, `is_lockup`, `is_latch`, `cell_type`), `PinDef` flags (`is_clock`, `is_test_enable`, `is_scan_in`, `is_scan_enable`, `is_output_enable`), sequential state pins (`ff_state_pins`, `latch_state_pins`, `is_sequential`, `is_scan`), `three_state` expressions, and `BooleanFunctionEvaluator` combinational truth tables (`TIE0`, `TIE1`, `BUF`, `INV`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `MUX`, `AOI`, `OAI`, `COMPOSITE`, `UNKNOWN`).

### 3.3 Unified Registry (`CellLibraryRegistry`, `CellLibraryOptions`)
- `VALID_DUPLICATE_POLICIES = frozenset({"replace", "no_overwrite", "error"})`.
- `CellLibraryOptions(duplicate_policy="replace", auto_classify=True, respect_dont_use=True)` (`LIB-001` on invalid policy).
- `CellLibraryRegistry` maintains `_libraries`, `_cells`, `_by_role`, and `_parsers` (`ParserCallback = Callable[[Path, str], Sequence[CellDef]]`):
  - `cell_count` (property), `list_libraries()`, `list_cells(*, library=None)`, `set_cell_library_options(...)`, `register_parser(fmt, callback)`, `register_cell(...)` (`LIB-002` on `"error"` collision), `register_cells(...)`, `read_cell_library(...)` (`LIB-404` missing file, `LIB-003` missing parser), `read_liberty(...)`, `delete_cell_library(library=None) -> int`, `get_cell(name)`, `find_cells_by_role(role, *, include_dont_use=False, min_inputs=None, max_inputs=None)` (sorted by `(area, name)`), `report_cell_models(*, role=None, library=None)`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Expanded Variable Limit & Implicit AND:** Truth-table classification supports up to **6** variables (`len(vars_used) > 6`) instead of `<= 4` stated in `phase_07_plan.md`, and handles vacuous-variable elimination plus Liberty space-separated implicit AND.
2. **Parameter Name:** `CellRoleClassifier.classify()` uses `force: bool = False` (plan cited `reclassify=True`).
3. **Simulation Library Loading Method:** `CellLibraryRegistry` does not implement `read_simulation_library`; Verilog simulation libraries are instead registered via `register_verilog_cell_parser` and `load_simulation_library_sources` in Phase 10 (`M012`).

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase07_library_registry.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase07_library_registry.py) (`TestPhase07LibraryRegistry`, 4/4 tests passing):
- `test_opaque_and_misleading_combinational_cell_classification`
- `test_opaque_sequential_and_special_role_classification`
- `test_multi_library_policies_unloading_and_area_queries`
- `test_parser_hooks_and_error_handling`

---

## 6. Downstream Dependencies & Readiness

All Stage B parsers (`M010`–`M012`), DFT cell mapping (`M014`), Stage C elaboration & technology mapping (`M020`, `M024`), and `CommandDispatcher` (`M029`) build directly on `CellLibraryRegistry`.
