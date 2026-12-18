# Milestone M017 Implemented Plan — Reference Test Library Fixtures & Stage B Regression

- **Milestone ID:** `M017`
- **Stage & Phase:** Stage B — Phase 13
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_13_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_13_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Full Stage B regression passes across mixed `.tcelllib` + `.lib` + `.v` library combinations using project-agnostic, open-format reference test fixtures.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.builtin_stdcell`, pure Python stdlib).
2. Zero production coupling: `builtin_stdcell.py` serves strictly as an explicit test/quick-start helper; production library paths remain 100% driven by user-loaded libraries.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/builtin_stdcell.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/builtin_stdcell.py) | 564 lines: Embedded open-format `.tcelllib`, `.lib`, and `.v` reference generators + `load_generic_stdcell_library` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `render_generic_tcelllib`, `render_generic_liberty`, `render_generic_verilog`, `write_reference_fixtures`, `load_generic_stdcell_library` |
| [tests/fixtures/generic_stdcell.tcelllib](file:///c:/Users/NEELI/Desktop/agent_mama/tests/fixtures/generic_stdcell.tcelllib) | 24-model reference `.tcelllib` fixture (5,374 bytes) |
| [tests/fixtures/generic_stdcell.lib](file:///c:/Users/NEELI/Desktop/agent_mama/tests/fixtures/generic_stdcell.lib) | 20-cell reference Liberty `.lib` fixture (5,699 bytes) |
| [tests/fixtures/generic_stdcell.v](file:///c:/Users/NEELI/Desktop/agent_mama/tests/fixtures/generic_stdcell.v) | Reference Verilog fixture with 1 UDP (`gen_udp_dff_r`) + 15 `` `celldefine `` modules (2,034 bytes) |
| [tests/test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) | M017 Stage B mixed-format regression test |

---

## 3. Implemented Architecture, Symbols & Behavior

- Embedded reference library texts:
  - `GENERIC_TCELLLIB_TEXT`: 24 cell models + 14-entry `dft_cell_selection`.
  - `GENERIC_LIBERTY_TEXT`: 20 Liberty cell models.
  - `GENERIC_VERILOG_TEXT`: 1 sequential UDP (`gen_udp_dff_r`) + 15 `` `celldefine `` modules.
- Public helper functions:
  - `render_generic_tcelllib()`, `render_generic_liberty()`, `render_generic_verilog()`
  - `write_reference_fixtures(output_dir)`
  - `load_generic_stdcell_library(registry, *, fmt="tcelllib", library="generic_stdcell")` (raises `LibraryError` `LIB-071` on unsupported `fmt`).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Function Naming:** `phase_13_plan.md` listed `write_generic_tcelllib`, `write_generic_liberty`, and `write_generic_verilog`; the implemented API uses `render_generic_tcelllib()`, `render_generic_liberty()`, `render_generic_verilog()`, and a unified `write_reference_fixtures(output_dir)`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase13_stage_b_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase13_stage_b_regression.py) (`TestPhase13StageBRegression`):
- `test_m017_mixed_tcelllib_liberty_verilog_stage_b_regression` (loads all 3 fixtures into a single `CellLibraryRegistry`, asserts `missing_scan_dffs == ()`, validates `get_dft_cell` across 15 role aliases, and runs `lower_cell()` + `verify_cell_equivalence()` across every cell in all 3 formats via `load_generic_stdcell_library`).

---

## 6. Downstream Dependencies & Readiness

Provides the Stage B verified cell library fixture suite used across Stage C technology mapping (`M024`), `run_synthesis` (`M025`), and Stage D end-to-end Tcl/dispatcher integration tests (`M029`).
