# Milestone M040 Implementation Plan — SDC Exception Cone Mapping & Post-DFT Emitter

- **Milestone ID:** `M040`
- **Stage & Phase:** Stage E — Phase 32
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_32_implementation_plan.md](../phases/phase_32_implementation_plan.md)
- **Brain Artifact Plan:** [phase_32_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_32_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L236):**
SDC exceptions map onto flattened circuit cones and export valid post-DFT `.sdc` files.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/sdc_upf_parser.py`): pure Python stdlib, `agent_mama.errors.ConstraintError`, and `agent_mama.core.models` (`DesignIR`, `FlatModel`, `ScanMode`). Zero imports from Layer 2/3/4/5 packages.
2. Context & mode constraints honored strictly (`read_sdc` in `SETUP>`/`ANALYSIS>`, exception & emission commands across allowed KB contexts/modes).
3. Post-DFT `.sdc` output emitted by `write_sdc` and `write_core_timing_constraints` re-parses cleanly via `read_sdc`.

---

## 2. Planned Files & Symbols

- `agent_mama/core/sdc_upf_parser.py`:
  - `SdcClockSpec`, `SdcGeneratedClockSpec`, `SdcCaseAnalysisSpec`, `SdcTimingException`, `MappedExceptionCone`, `SdcDocument`
  - `parse_sdc_text`, `check_sdc_consistency`, `map_sdc_exceptions_to_flat_model`, `extract_sdc_from_design`, `format_sdc`, `SdcManager`
- `agent_mama/core/__init__.py`: Export all Phase 32 SDC types & helpers.
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `read_sdc`, `write_sdc`, `write_core_timing_constraints`, `extract_sdc`, `check_sdc_consistency`, `reset_sdc`, `report_sdc_clocks`, `set_case_analysis_from_sdc`, `add_false_paths`, `delete_false_paths`, `report_false_paths`, `add_multicycle_paths`, `delete_multicycle_paths`, `report_multicycle_paths`, `set_timing_exceptions_handling`, `get_timing_exceptions_handling`, `get_atpg_sdc_masking`.
- `tests/test_phase32_sdc_parser.py`: `M040` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase32_sdc_parser.py`)

- Accurate parsing of `create_clock`, `create_generated_clock`, `set_clock_groups`, `set_case_analysis`, `set_false_path`, `set_multicycle_path`, and `set_input_delay`/`set_output_delay` including nested `[get_*]` expressions.
- Forward/backward BFS cone intersection on `FlatModel` accurately isolating `blocked_cone_gate_ids` for `-from`/`-through`/`-to` false-path and multicycle exceptions (`M040`).
- Post-DFT `extract_sdc` + `write_core_timing_constraints` emitting re-parseable `.sdc` and full `python -m unittest discover -s tests -v` pass with zero regressions.
