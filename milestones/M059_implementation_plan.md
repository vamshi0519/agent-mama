# Milestone M059 Implementation Plan — Hierarchical FF-to-SDFF & Multi-Mode Chain Stitching

- **Milestone ID:** `M059`
- **Stage & Phase:** Stage G — Phase 47
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_47_implementation_plan.md](../phases/phase_47_implementation_plan.md)
- **Brain Artifact Plan:** [phase_47_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_47_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L326):**
Single-mode and multi-mode scan chains stitch cleanly across arbitrary hierarchical netlists.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/scan_inserter.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling `dft` modules. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Preserves `is_hard_module` and registered `add_scan_segments` internals untouched while stitching their boundary scan pins seamlessly into hierarchical `SI -> Q -> SI -> SO` chains.
3. Synthesizes valid `DesignIR` hierarchy ports, multi-mode `GEN_MUX2` switches, and shared functional `SO` `GEN_MUX2` isolation so re-flattening, `verify_scan_chains`, and `write_design` all succeed without `FN4` or `T`-rule errors.

---

## 2. Planned Files & Symbols

- `agent_mama/dft/scan_inserter.py`:
  - `ScanInsertionResult`, `ScanInserter`, `insert_scan_chains`
- `agent_mama/dft/__init__.py`: Export Phase 47 symbols.
- `agent_mama/shell/dispatcher.py`: Integrate `ScanInserter` into `insert_test_logic` (`-scan on`, `-si_connections`, `-so_connections`) and sync concrete `ScanChain` objects in `session.scan_modes`.
- `tests/test_phase47_scan_stitching.py`: `M059` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase47_scan_stitching.py`)

- Non-scan flops (`GEN_DFF`, `GEN_DFF_R`, `GEN_DFF_N`) convert to `SDFF` equivalents while preserving functional connections, `add_scan_segments`, and `is_hard_module` blocks.
- Multi-mode chains with different per-mode topologies stitch via `GEN_MUX2` mode-select muxes, and `-si_connections`/`-so_connections` share functional pins safely via `GEN_MUX2(SE)`.
- Post-insertion netlists re-flatten, pass `verify_scan_chains` (`0` trace errors), emit valid structural Verilog, and pass full `python -m unittest discover -s tests -v`.
