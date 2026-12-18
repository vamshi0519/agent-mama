# Milestone M015 Implemented Plan — `write_cell_library` `.tcelllib` Export & Round-Trip

- **Milestone ID:** `M015`
- **Stage & Phase:** Stage B — Phase 13
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_13_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_13_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** `write_cell_library` exports valid `.tcelllib` from memory (lossless round-trip across cell roles, pin attributes, scan definitions, and `dft_cell_selection`).

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.tcelllib_parser`, pure Python stdlib).
2. Safe overwrite protection (`replace=False` raises `LibraryError` `LIB-070`).
3. Round-tripped `.tcelllib` reloads cleanly through `TcelllibParser` and passes `verify_cell_equivalence()`.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/tcelllib_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/tcelllib_parser.py) | Lines 977–1143: `_quote_tcell_str`, `serialize_cell_to_tcelllib`, `serialize_library_to_tcelllib`, `write_cell_library` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `serialize_cell_to_tcelllib`, `serialize_library_to_tcelllib`, `write_cell_library` |
| [tests/test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) | M015 round-trip verification test |

---

## 3. Implemented Architecture, Symbols & Behavior

- `_quote_tcell_str(value)`: escapes string literals cleanly for `.tcelllib` output.
- `serialize_cell_to_tcelllib(cell: CellDef) -> str`: serializes `model <name>` including `cell_type`, `area`, `footprint`, `dont_use`, `non_scan_equiv`, `clock_gating_integrated_cell`, pin directions/widths and pin attributes (`function`, `three_state`, `clock`, `set`, `reset`, `scan_in`, `scan_out`, `scan_enable`, `test_enable`, `output_enable`, `bus_keeper`, `inverted`), `scan_definition`, and `assertions`.
- `serialize_library_to_tcelllib(cells_or_registry, *, library=None, dft_cell_selections=None) -> str`: serializes a full registry (with optional `library` filter) or sequence of `CellDef` objects plus `dft_cell_selection` mappings.
- `write_cell_library(cells_or_registry, output_path, *, library=None, replace=False, dft_cell_selections=None) -> Path`: writes UTF-8 `.tcelllib` file and raises `LibraryError(code="LIB-070")` if `output_path` exists and `replace=False`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Standalone Function Location:** `phase_13_plan.md` listed `CellLibraryRegistry.write_cell_library(...)` in `library_parser.py`; instead, `write_cell_library` is implemented solely as a standalone function in `tcelllib_parser.py` accepting `CellLibraryRegistry | Sequence[CellDef]`.
2. **Serialization Scope:** `serialize_cell_to_tcelllib` emits pin `function`/`three_state`/attribute properties, `scan_definition`, and `assertions`, and does not re-emit internal `intern`/`primitive` netlists.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) (`TestPhase13StageBRegression`):
- `test_m015_write_cell_library_exports_valid_roundtrip_tcelllib` (exports 20 cells parsed from `generic_stdcell.lib`, verifies `LIB-070` on `replace=False` and overwrite on `replace=True`, reloads `.tcelllib`, and confirms matching roles, flags, pairings, and `verify_cell_equivalence()`).

---

## 6. Downstream Dependencies & Readiness

Bound directly into `CommandDispatcher` (`M029`) `write_cell_library` command handler and available for Stage D TSDB/library persistence.
