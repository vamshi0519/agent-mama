# Milestone M013 Implemented Plan — Boolean Function AST & Primitive Decomposition

- **Milestone ID:** `M013`
- **Stage & Phase:** Stage B — Phase 11
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_11_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_11_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Arbitrary combinational and sequential library cells decompose cleanly into flattener primitives and pass truth-table equivalence checks.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.cell_lowering`, pure Python stdlib).
2. Unified lowering across all 3 cell sources: Liberty `function`/`three_state`/`ff`/`latch`, `.tcelllib` `intern`/`primitive` networks, and Verilog UDP tables.
3. Direct instantiation into `FlatModel` (`M005`) via `CellSubGraph.instantiate_into()`.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/cell_lowering.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/cell_lowering.py) | `LoweredNode`, `CellSubGraph`, `_SubGraphBuilder`, `CellLoweringEngine`, `lower_cell`, `verify_cell_equivalence` |
| [agent_mama/core/library_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/library_parser.py) | Exposes `BooleanFunctionEvaluator.ast` read-only property (lines 139–142) |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports cell lowering classes and functions |
| [tests/test_phase11_cell_lowering.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase11_cell_lowering.py) | M013 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Canonical Subgraph Representation (`LoweredNode`, `CellSubGraph`)
- `LoweredNode(node_id, gate_type, name, fanins=(), clock_polarity=0, init_val="X")` (`frozen=True, slots=True`).
- `CellSubGraph(cell_name, role, nodes, input_nodes, output_nodes, source_kind)`:
  - `evaluate_combinational(env)`: 4-state (`0`, `1`, `X`, `Z`) evaluation using `_eval_gate_4val`.
  - `instantiate_into(flat_model, inst_name, pin_gate_map) -> dict[str, int]`: materializes primitive `FlatGate` nodes into a `FlatModel`.

### 3.2 Lowering & Equivalence Engine (`CellLoweringEngine`)
- `_SubGraphBuilder.lower_boolean_ast()` (`LIB-050`) lowers AST nodes while deduplicating `PI`, `TIE0`, `TIE1`, and `TIEX`.
- `_PRIM_MAP` (19 entries) maps `.tcelllib`/Verilog gate names to `GateType`.
- `CellLoweringEngine.lower(cell) -> CellSubGraph` returns `source_kind` from `{"udp_table", "sequential_template", "tcelllib_primitives", "boolean_function", "fallback"}`.
- `lower_cell(cell)` and `verify_cell_equivalence(cell, subgraph) -> bool` (`LIB-051` if `len(in_names) > 6`).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Sequential Equivalence Verification Scope:** While `phase_11_plan.md` proposed next-state mux vector simulation (`SE=0 -> D`, `SE=1 -> SI`) for `SDFF` inside `verify_cell_equivalence()`, the implementation (lines 735–750) verifies structural primitive node presence (`DFF`/`DLAT` for sequential cells, plus `MUX` or `AND`+`OR` for `SDFF`) and performs exhaustive 4-state/2-state truth-table equivalence for combinational cells (`<= 6` inputs).

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase11_cell_lowering.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase11_cell_lowering.py) (`TestPhase11CellLowering`, 3/3 tests passing):
- `test_liberty_combinational_and_tristate_lowering_equivalence`
- `test_tcelllib_intern_primitive_and_udp_lowering_equivalence`
- `test_sequential_sdff_icg_and_flatmodel_instantiation`

---

## 6. Downstream Dependencies & Readiness

Actively used by `simulate_mapped_module()` in `tech_mapper.py` (`M024`), `M015`/`M017` Stage B round-trip equivalence checks, and prepared for Stage F `Flattener` (`M045`).
