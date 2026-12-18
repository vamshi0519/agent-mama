# Phase 32 Implementation Plan — SDC Timing Constraints Parser & Post-DFT SDC Emitter

- **Phase:** Phase 32 (Stage E Part 4)
- **Milestone Covered:** [`M040`](../milestones/M040_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_32_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_32_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 32 introduces `agent_mama/core/sdc_upf_parser.py` (SDC subsystem first; structured cleanly for Phase 33 UPF/CPF extension), implementing full Synopsys/IEEE Design Constraints (`.sdc`) parsing (`create_clock`, `create_generated_clock`, `set_clock_groups`, `set_false_path`, `set_multicycle_path`, `set_case_analysis`, `set_input_delay`, `set_output_delay`), consistency validation, flattened-cone timing-exception mapping onto `FlatModel` (**Milestone `M040`**), constraint extraction from elaborated/DFT designs (`extract_sdc`), and valid post-DFT `.sdc` / `write_core_timing_constraints` emission.

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/sdc_upf_parser.py` | **Create** | SDC dataclasses (`SdcClockSpec`, `SdcGeneratedClockSpec`, `SdcCaseAnalysisSpec`, `SdcTimingException`, `MappedExceptionCone`, `SdcDocument`), Tcl/bracket-aware `parse_sdc_text`, `map_sdc_exceptions_to_flat_model`, `extract_sdc_from_design`, `check_sdc_consistency`, `format_sdc`, `SdcManager` |
| `agent_mama/core/__init__.py` | **Modify** | Re-export all Phase 32 SDC dataclasses, parser/mapper/emitter functions, and `SdcManager` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.sdc = SdcManager()`, register supplemental switch schemas, and bind handlers for 17 SDC / false-path / multicycle / timing-exception commands |
| `tests/test_phase32_sdc_parser.py` | **Create** | `.sdc` parsing & round-trip formatting, consistency diagnostics, `FlatModel` forward/backward cone mapping (`M040`), `extract_sdc` + `write_core_timing_constraints`, and Tessent Shell Tcl integration |

---

## 3. Architecture & Technical Design (`Layer 1`: `sdc_upf_parser.py`)

### 3.1 Dependency & Layer Boundaries
- Strictly **Layer 1**: uses only Python stdlib (`dataclasses`, `fnmatch`, `pathlib`, `re`, `shlex`), Layer 0 (`agent_mama.errors.ConstraintError`, `SourceSpan`), and sibling Layer 1 (`models`: `DesignIR`, `FlatModel`, `GateType`, `PinDirection`, `ScanMode`). Zero imports from `dft`, `atpg`, `sim`, `shell`, `agents`, or `ui`.
- Uses `ConstraintError` codes (`CONS-001` parse/syntax errors, `CONS-002` missing/invalid resource, `CONS-003` consistency/target conflict, `CONS-004` file overwrite/not-found).

### 3.2 SDC AST & Document Models
- `SdcClockSpec(name, period, targets=(), waveform=(0.0, 5.0), is_virtual=False, add=False)`
- `SdcGeneratedClockSpec(name, source, targets=(), divide_by=None, multiply_by=None, edges=(), invert=False, master_clock=None)`
- `SdcCaseAnalysisSpec(value, targets=())`
- `SdcTimingException(kind, from_specs=(), through_specs=(), to_specs=(), cycles=None, setup=True, hold=False, source="sdc", exception_id="")`
- `MappedExceptionCone(exception_id, kind, cycles, start_gate_ids, through_gate_ids, end_gate_ids, blocked_cone_gate_ids, mask_strobe=True, resolved_paths_count=0)`
- `SdcDocument(clocks={}, generated_clocks={}, case_analyses=[], false_paths=[], multicycle_paths=[], input_delays=[], output_delays=[], exceptions_handling="mask_strobe", source_file=None)`

### 3.3 Parsing, Consistency Checks & Post-DFT Emitter
- **Bracket-Aware `parse_sdc_text`:** Evaluates nested `[get_ports ...]`, `[get_clocks ...]`, `[get_pins ...]`, `[get_cells ...]`, `{...}` groups, `\` line continuations, and `#` comments; converts `set_clock_groups -asynchronous` into paired `set_false_path` entries cleanly.
- **`check_sdc_consistency(doc, design=None)`:** Validates clock periods > 0, waveform edges inside `[0, period]`, `create_generated_clock` master/source reachability and valid `divide_by`/`multiply_by`, valid `set_case_analysis` logic values (`0`/`1`/`rising`/`falling`), and optional `DesignIR` target resolution.
- **`extract_sdc_from_design(design, *, scan_modes=None, core=None, base_doc=None)`:** Derives post-DFT SDC constraints from `design.attributes["clocks"]`, `dft_signals` (`test_enable`/`mode_enable`/`scan_enable`), and active `ScanMode` definitions, preserving prior functional constraints and appending post-DFT scan/test constraints.
- **`format_sdc(doc, *, post_dft=False)` & `write_core_timing_constraints`:** Emits valid, re-parseable `.sdc` output.

### 3.4 Flattened Circuit Cone Mapping (`Milestone M040`)
- **`map_sdc_exceptions_to_flat_model(doc, flat_model)`:**
  - Resolves `-from`, `-through`, and `-to` patterns (exact names, wildcards, hierarchical pin/cell paths, and clock domains traced via DFF/DLAT clock-pin fanout cones) onto `FlatModel` gate IDs.
  - Performs **forward combinational BFS** from `start_gate_ids` (stopping at sequential/PO boundaries) intersected with **backward combinational BFS** from `end_gate_ids` (intersected through `through_gate_ids` when present) to isolate the exact `blocked_cone_gate_ids`.
  - Computes ATPG strobe-masking sets (`get_atpg_sdc_masking`) governed by `set_timing_exceptions_handling`.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

Commands bound in `agent_mama/shell/dispatcher.py`:
- **SDC I/O & Consistency:** `read_sdc` (`SETUP>`, `ANALYSIS>`), `write_sdc`, `write_core_timing_constraints`, `extract_sdc`, `check_sdc_consistency`, `reset_sdc`, `report_sdc_clocks`, `set_case_analysis_from_sdc`
- **Exceptions Management:** `add_false_paths`, `delete_false_paths`, `report_false_paths`, `add_multicycle_paths`, `delete_multicycle_paths`, `report_multicycle_paths`
- **Handling & ATPG Masking:** `set_timing_exceptions_handling`, `get_timing_exceptions_handling`, `get_atpg_sdc_masking`

---

## 5. Planned Verification (`tests/test_phase32_sdc_parser.py`)

1. **SDC Parse, Consistency & Round-Trip Emission:** Parse multi-clock `.sdc` (`create_clock`, `create_generated_clock`, `set_clock_groups -asynchronous`, `set_case_analysis`, `set_false_path`, `set_multicycle_path`, `set_input_delay`), verify consistency checks catch malformed periods/dividers, export via `write_sdc`, and reload with zero data loss.
2. **Flattened Cone Mapping (`Milestone M040`):** Construct a `FlatModel` with dual clock domains (`clk_a` -> comb gates -> `clk_b` launch/capture path and parallel unconstrained path); map `set_false_path -from clk_a -through <gate> -to clk_b` and `set_multicycle_path 2`; verify exact `start_gate_ids`, `through_gate_ids`, `end_gate_ids`, `blocked_cone_gate_ids`, and `get_atpg_sdc_masking` endpoint reporting.
3. **Post-DFT `extract_sdc` & `write_core_timing_constraints`:** Elaborate `DesignIR` + `ScanMode` + functional `.sdc`, run `extract_sdc`, `set_case_analysis_from_sdc`, `add_false_paths`, `add_multicycle_paths`, `write_core_timing_constraints`, verify emitted `.sdc` parses cleanly back, and run full `python -m unittest discover -s tests -v`.
