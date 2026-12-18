# Milestone M025 Implemented Plan — `run_synthesis` / `check_synthesis` Manager & `.vg` Emission

- **Milestone ID:** `M025`
- **Stage & Phase:** Stage C — Phase 21
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_21_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_21_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** RTL-to-Gate synthesis runs end-to-end with zero external binaries (`yosys`-free), producing valid `.vg` gate-level netlists, `file_list`, and synthesis logs/reports.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.synthesizer` + `agent_mama.core.equivalence`, pure Python stdlib).
2. Authentic Tessent `synthesis_outdir/` artifacts (`<top_module>.vg`, `file_list`, `synthesis_tool.synthesis_log`, `synthesis_report.txt`).
3. Emitted `.vg` netlists re-parse cleanly through Phases 14–17 (`M018`–`M021`) into 100% `DesignAbstraction.GATE` modules.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/synthesizer.py) | Lines 2479–2579: `RtlSynthesisOptions`, `render_module_verilog`, `render_design_verilog` |
| [agent_mama/core/equivalence.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/equivalence.py) | Lines 770–998: `SynthesisManager` (`set_rtl_synthesis_options`, `get_rtl_synthesis_options`, `run_synthesis`, `check_synthesis`, `report_synthesis_log`, `write_rtl_synthesis_report`) |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `SynthesisManager`, `RtlSynthesisOptions`, `render_module_verilog`, `render_design_verilog` |
| [tests/test_phase21_stage_c_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase21_stage_c_regression.py) | M025 verification test |

---

## 3. Implemented Architecture, Symbols & Behavior

- **`RtlSynthesisOptions` & Verilog Renderer (`synthesizer.py`):** Renders `ModuleDef` and `DesignIR` structures into structural `.vg` Verilog (`render_module_verilog`, `render_design_verilog`).
- **`SynthesisManager` (`equivalence.py`):**
  - `set_rtl_synthesis_options(...)` / `get_rtl_synthesis_options()`.
  - `run_synthesis(...)`: orchestrates elaboration -> RTL lowering -> technology mapping -> structural optimization -> `.vg` rendering -> optional equivalence verification, writing `<top_module>.vg`, `file_list`, `synthesis_tool.synthesis_log`, and `synthesis_report.txt` into `outdir`.
  - `check_synthesis()`: returns structured synthesis status dictionary (raises `SynthesisError` `SYNTH-401` if invoked prior to `run_synthesis`).
  - `report_synthesis_log()` and `write_rtl_synthesis_report()` (`SYNTH-401` if called before `run_synthesis`).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Module Placement:** `phase_21_plan.md` projected `SynthesisManager` inside `agent_mama/core/synthesizer.py`; the implemented `SynthesisManager` class resides in `agent_mama/core/equivalence.py` (lines 770–998), while `RtlSynthesisOptions`, `render_module_verilog`, and `render_design_verilog` reside in `synthesizer.py` (all re-exported via `agent_mama/core/__init__.py`).
2. **Hierarchical Child Equivalence Behavior:** `run_synthesis` skips standalone leaf equivalence checks on modules containing hierarchical non-leaf child instances.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase21_stage_c_regression.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase21_stage_c_regression.py) (`TestPhase21StageCRegression`):
- `test_m025_run_synthesis_check_synthesis_and_vg_reparse_roundtrip` (runs end-to-end RTL synthesis, checks `file_list` / `.vg` / log / report outputs, re-parses `.vg` through Phases 14–17 confirming `DesignAbstraction.GATE`, and verifies `check_synthesis()`).

---

## 6. Downstream Dependencies & Readiness

Wired directly into `CommandDispatcher` (`M029`) for `run_synthesis`, `check_synthesis`, `report_synthesis_log`, and `write_rtl_synthesis_report`.
