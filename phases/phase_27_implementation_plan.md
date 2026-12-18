# Phase 27 Implementation Plan — Tessent Shell Data Base (`tsdb_outdir/`) Engine

- **Phase:** Phase 27 (Stage D Part 6)
- **Milestone Covered:** [`M033`](../milestones/M033_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 105 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_27_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_27_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 27 delivers `agent_mama/core/tsdb.py`, implementing Tessent's full `tsdb_outdir/` database engine, container serialization across all four TSDB subtrees (`instruments`, `dft_inserted_designs`, `patterns`, `logic_test_cores`), stale cleanup, conflict detection, and multi-pass `dft -scan` -> `patterns -scan` handoff via `read_design` / `write_tsdb_data`.

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/tsdb.py` | **Create** | `TsdbCleanupOptions`, `TsdbContainerInfo`, `TsdbReadDesignResult`, `TsdbManager` (Layer 1, pure stdlib) |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 27 TSDB public APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Instantiate `TsdbManager`, sync `session.tsdb_dir`, add supplemental switch schemas & handlers for 19 TSDB/read_design commands |
| `tests/test_phase27_tsdb.py` | **Create** | Milestone `M033` container lifecycle, conflict/cleanup, and multi-pass handoff regression suite |

## 3. Planned TSDB Subtrees & Commands

- **Four Canonical TSDB Subtrees (`tsdb_outdir/`):**
  1. `instruments/<design>_<id>_<type>.instrument/`
  2. `dft_inserted_designs/<design>_<id>.dft_inserted_design/` (`.tsdb_info`, `.design_source_dictionary`, `.v_interface`/`.vg`, `.tcd`, `.scandef`, `.icl`, `.pdl`, `.sdc`)
  3. `patterns/<design>_<id>.patterns_spec_<pid>` & `patterns/<design>_<id>.patterns_<pid>/` (`simulation.data_dictionary`)
  4. `logic_test_cores/<design>.logic_test_core/<design>.atpg_mode_<mode>/` (`.flat.gz`, `.tcd.gz`, `.faults.gz`, `.patdb`)
- **Shell Commands Wired (`CommandDispatcher`):**
  `set_tsdb_output_directory`, `get_tsdb_output_directory`, `set_tsdb_search_directories`, `get_tsdb_search_directories`, `open_tsdb`, `close_tsdb`, `get_tsdb_info`, `get_tsdb_design_info`, `get_tsdb_instrument_info`, `get_tsdb_pattern_info`, `get_tsdb_logic_test_core_info`, `get_tsdb_list`, `read_design` (`SETUP>` mode gated), `write_tsdb_data`, `clean_tsdb`, `delete_tsdb_data`, `set_tsdb_cleanup_options`, `verify_tsdb`, `report_tsdb`.

## 4. Planned Verification

Verify in `tests/test_phase27_tsdb.py`:
1. All four TSDB subtrees, gzipped `.flat.gz`/`.tcd.gz`/`.faults.gz` artifacts, directory lifecycle (`open_tsdb`/`close_tsdb`/`verify_tsdb`), and metadata inspection (`get_tsdb_info`/`get_tsdb_list`).
2. Conflict detection (`TSDB-001` overwrite guard, `TSDB-002` duplicate container across search dirs) and stale cleanup (`clean_tsdb`/`delete_tsdb_data`).
3. End-to-end **Milestone M033** two-session handoff (`dft -scan` -> `write_tsdb_data` -> fresh `patterns -scan` -> `read_design`), plus full `python -m unittest discover -s tests -v`.
