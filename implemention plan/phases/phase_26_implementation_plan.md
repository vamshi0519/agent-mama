# Phase 26 Implementation Plan — Verilog Netlist Decompiler (`write_design`)

- **Phase:** Phase 26 (Stage D Part 5)
- **Milestone Covered:** [`M032`](../milestones/M032_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 102 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_26_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_26_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 26 delivers `agent_mama/core/verilog_writer.py`, implementing Tessent's full hierarchical Verilog decompiler and `write_design` runtime handler with zero semantic drift when re-parsed through Phases 14–17.

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/verilog_writer.py` | **Create** | `WriteDesignOptions`, `WriteDesignResult`, `format_verilog_identifier`, `decompile_module`, `decompile_design`, `write_design` (Layer 1, pure stdlib) |
| `agent_mama/shell/commands_edit.py` | **Modify** | Track module `_created` / `_modified` flags cleanly on `ModuleDef.attributes` during `NetlistEditor` operations |
| `agent_mama/shell/dispatcher.py` | **Modify** | Add full 13-switch supplemental schema & `_h_write_design` handler on `CommandDispatcher` |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 26 `write_design` symbols |
| `tests/test_phase26_verilog_writer.py` | **Create** | Milestone `M032` formatting, mode/destination, and zero-drift re-parse regression suite |

## 3. Planned Features & Switches Covered

- **All `write_design` Switches:** `-output_file`, `-output_directory`, `-original_location`, `-interface`, `-created`, `-modified`, `-modules`, `-hierarchical`, `-exclude_modules`, `-graybox`, `-tsdb`, `-banner`, `-replace`.
- **Clean Structural Rendering:** Parameterized headers & instance parameter overrides, signed vector ports/nets (`[msb:lsb]`), `supply0`/`supply1`/`tri`/`wire`, concatenation `{...}` / constant `1'b0`/`1'b1` connections, and canonical escaped identifiers (`\name `).
- **Safe Output Lifecycle:** Overwrite protection unless `-replace` is supplied (`CMD-017`), TSDB container export under `session.tsdb_dir`, and clearing `session.unsaved_modules` on full save.

## 4. Planned Verification

Verify in `tests/test_phase26_verilog_writer.py`:
1. Escaped identifiers, parameters, buses, concatenations, and `-banner` rendering.
2. `-interface`, `-graybox`, `-created`, `-modified`, `-modules -hierarchical`, `-exclude_modules`, `-output_file`, `-output_directory`, `-original_location`, `-tsdb`, and `-replace` checks.
3. End-to-end **Milestone M032** round-trip: `write_design` -> Phases 14–17 re-elaboration confirming structural & functional parity with zero drift, plus full `python -m unittest discover -s tests -v`.
