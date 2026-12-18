# Milestone M057 Implementation Plan — Bidirectional & Tri-State Bus Shift Gating

- **Milestone ID:** `M057`
- **Stage & Phase:** Stage G — Phase 45
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_45_implementation_plan.md](../phases/phase_45_implementation_plan.md)
- **Brain Artifact Plan:** [phase_45_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_45_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L313):**
Bidirectional ports and tri-state buses shift cleanly with zero bus contention.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/testability_fixer.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`, `procfile_engine`), and sibling `dft` modules. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Inserts library `GEN_AND2` / `GEN_OR2` / `GEN_INV` OE-gating cells controlled by `scan_en` directly in `DesignIR` while preserving functional mode (`scan_en=0`).
3. Emits `ForceStmt(port, "Z")` into `.testproc` (`ProcFileDocument`) for scan-disabled bidirectional pins and honors `set_bidi_gating`, `set_tristate_gating`, `add_bidi_pins`, `report_bidi_gating`, `get_tristate_cells`, and `insert_test_logic`.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/testability_fixer.py`:
  - `BidiGatingConfig`, `TristateGatingConfig`, `BidiTristateSiteSpec`, `BidiTristateReport`, `BidiTristateAnalyzer`, `TestabilityFixer.apply_bidi_tristate_fixes`, `analyze_bidi_tristate`, `apply_bidi_tristate_fixes`
- `agent_mama/dft/__init__.py`: Export Phase 45 symbols.
- `agent_mama/shell/dispatcher.py`:
  - Bind `set_bidi_gating`, `get_bidi_gating`, `set_tristate_gating`, `get_tristate_gating`, `add_bidi_pins`, `delete_bidi_pins`, `report_bidi_gating`, `get_tristate_cells` and integrate into `insert_test_logic` / `insert_testability_logic` + `.testproc`.
- `tests/test_phase45_bidi_tristate.py`: `M057` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase45_bidi_tristate.py`)

- Bidirectional `INOUT` pins (active-high `OE` & active-low `OEN`) are gated off cleanly under `scan_en=1`, clearing `E13` and injecting `force <pin> Z` into `.testproc`.
- Multi-driver tri-state buses eliminate shift contention (`E9`), Z-float (`E7`), and pairwise contention (`E4`/`E10` in `mutex` mode).
- KB mode guardrails and full `python -m unittest discover -s tests -v` pass with zero regressions.
