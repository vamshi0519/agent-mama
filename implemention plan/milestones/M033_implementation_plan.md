# Milestone M033 Implementation Plan — Multi-Pass TSDB Handoff (`tsdb_outdir/`)

- **Milestone ID:** `M033`
- **Stage & Phase:** Stage D — Phase 27
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 105 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_27_implementation_plan.md](../phases/phase_27_implementation_plan.md)
- **Brain Artifact Plan:** [phase_27_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_27_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L205):**
Multi-pass TSDB handoff (`dft -scan` -> `patterns -scan`) works cleanly with stale-directory cleanup and duplicate-container conflict detection.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/tsdb.py`), importing only Python stdlib, Layer 0 (`errors`), and sibling Layer 1 modules; zero Layer 2/3 imports.
2. Preserves backward compatibility with Phase 26's `write_design -tsdb` path (`dft_inserted_designs/<top>.dft_inserted_design/<top>.vg`) while supporting ID-qualified containers (`<design>_<id>.dft_inserted_design`).
3. Enforces `SETUP>` mode on `read_design` per KB rules and detects duplicate container collisions (`TSDB-001`, `TSDB-002`).

---

## 2. Planned Files & Symbols

| File | Action | Key Symbols |
|---|---|---|
| `agent_mama/core/tsdb.py` | **Create** | `TsdbCleanupOptions`, `TsdbContainerInfo`, `TsdbReadDesignResult`, `TsdbManager` |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 27 TSDB APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Supplemental switches & handlers for 19 TSDB / `read_design` commands |
| `tests/test_phase27_tsdb.py` | **Create** | M033 TSDB container, conflict/cleanup, and multi-pass handoff verification suite |

---

## 3. Acceptance Verification Matrix (`tests/test_phase27_tsdb.py`)

1. **All 4 TSDB Subtrees:** `instruments`, `dft_inserted_designs` (full collateral set), `patterns` (`simulation.data_dictionary`), and `logic_test_cores` (`.flat.gz`, `.tcd.gz`, `.faults.gz`, `.patdb`).
2. **Conflict & Cleanup Policies:** Duplicate `(design, design_id)` collision detection across search paths (`TSDB-002`), unforced overwrite rejection (`TSDB-001`), and `-replace` / `clean_tsdb` stale file removal.
3. **Two-Pass `dft -scan` -> `patterns -scan` Handoff (`M033`):** Write inserted scan design & collateral in session 1, reload in fresh `patterns -scan` session 2 via `read_design`, verify restored `DesignIR`, `ScanMode` definitions, `FlatModel`, and `Fault` list, plus full `python -m unittest discover -s tests -v`.
