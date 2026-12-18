# Milestone M004 Implemented Plan — Hierarchical Design & Library IR (`models.py` Part 1)

- **Milestone ID:** `M004`
- **Stage & Phase:** Stage A — Phase 04
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_04_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_04_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Complete hierarchical design IR verified with serialization/deserialization unit tests.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.models`, importing only Python stdlib + Layer 0 `agent_mama.errors`).
2. Slotted memory-efficient objects (`slots=True`) and frozen immutable value objects (`frozen=True, slots=True`) for bit slices, pins, parameters, and timing arcs.
3. Exact `SourceSpan` preservation for HDL cross-probing and lossless JSON round-trip serialization (`IR_SCHEMA_VERSION = "1.0"`).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/models.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/models.py) | Lines 1–735: Hierarchical library & design IR dataclasses, enums, validation, and JSON serialization |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports all Part 1 IR classes and enums |
| [tests/test_phase04_models_part1.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase04_models_part1.py) | M004 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Constants & Enums (`models.py` Part 1)
- `IR_SCHEMA_VERSION = "1.0"`, `VALID_CONST_VALUES = frozenset({"0", "1", "X", "Z"})`.
- `PinDirection(str, Enum)` (6): `INPUT`, `OUTPUT`, `INOUT`, `INTERNAL`, `SUPPLY0`, `SUPPLY1`.
- `CellRole(str, Enum)` (26): `UNKNOWN`, `BUF`, `INV`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `MUX`, `AOI`, `OAI`, `DFF`, `SDFF`, `DLAT`, `ICG`, `LOCKUP_LATCH`, `LOCKUP_FLOP`, `TRISTATE`, `BUS_KEEPER`, `TIE0`, `TIE1`, `RAM`, `PAD`, `BLACKBOX`, `COMPOSITE`.
- `DesignAbstraction(str, Enum)` (5): `UNKNOWN`, `GATE`, `RTL`, `MIXED`, `BLACKBOX`.

### 3.2 Immutable Value Objects (`frozen=True, slots=True`)
- `BitRange(msb, lsb)`: `width`, `is_descending`, `indices`, `contains(index)`, `to_dict()`, `from_dict()`.
- `BitRef(net_name="", bit=None, const_val=None)`: enforces invariants in `__post_init__` (`ELAB-002`, `ELAB-003`, `ELAB-004`), exposes `is_constant`, `full_name`, `to_dict()`, `from_dict()`.
- `ParameterDef`, `TimingArc`, `PinDef` (with `attr_dict`), and `Port` (with `width`, `attr_dict`).

### 3.3 Mutable Graph Containers (`slots=True`)
- `CellDef`: library cell definition with `get_pin()`, `to_dict()`, `from_dict()`, `to_json()`, `from_json()`.
- `Net`: signal/bus declaration with `width`.
- `Instance`: module or cell instantiation normalizing `connections` values to tuples of `BitRef`.
- `ModuleDef`: hierarchical module container with `add_port()`, `add_net()`, `add_instance()`.
- `DesignIR`: top-level hierarchical design container with:
  - `get_top_module()` (raises `ElaborationError` `ELAB-404` if missing),
  - `iter_hierarchy()` pre-order traversal,
  - `resolve_instance()` path resolution (`ELAB-405`, `ELAB-406`, `ELAB-407`),
  - `validate_hierarchy()` structural integrity & cycle validation,
  - `to_dict()`, `from_dict()`, `to_json()`, `from_json()`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Added Value-Object Helpers:** `BitRange.contains()`, `BitRef.is_constant`, and `BitRef.full_name` were added beyond the initial `phase_04_plan.md` sketch.
2. **Container Accessors:** `ModuleDef` exposes `add_port()`, `add_net()`, and `add_instance()` along with direct dict attributes (`ports`, `nets`, `instances`) rather than separate `get_port()`/`get_net()`/`get_instance()` wrapper methods listed in `phase_04_plan.md`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase04_models_part1.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase04_models_part1.py) (`TestPhase04ModelsPart1`, 4/4 tests passing):
- `test_frozen_value_objects_and_invariants`
- `test_cell_def_library_ir_and_json_roundtrip`
- `test_hierarchical_design_ir_traversal_and_roundtrip`
- `test_hierarchy_validation_and_error_cases`

---

## 6. Downstream Dependencies & Readiness

Serves as the shared IR backbone across all implemented Stage B library parsers (`M009`–`M017`), Stage C elaborator, synthesizers, tech mapper, and equivalence checker (`M018`–`M027`), and `TessentSession` (`M006`).
