# Milestone M032 Implementation Plan — Lossless Verilog Netlist Decompilation (`write_design`)

- **Milestone ID:** `M032`
- **Stage & Phase:** Stage D — Phase 26
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 102 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_26_implementation_plan.md](../phases/phase_26_implementation_plan.md)
- **Brain Artifact Plan:** [phase_26_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_26_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L196):**
Written Verilog netlists re-parse identically through Phase 14–17 with zero semantic drift.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/verilog_writer.py`), importing only Python stdlib, Layer 0 (`errors`), and sibling Layer 1 (`models`, `library_parser`); zero Layer 2/3 imports.
2. Emitted Verilog syntax complies 100% with Phase 14–17 (`VerilogPreprocessor`, `VerilogParser`, `DesignElaborationManager`), preserving escaped identifiers, bus ordering, parameters, and port/instance/pin bindings.
3. Overwrite safety enforced cleanly (`-replace` required on existing destinations).

---

## 2. Planned Files & Symbols

| File | Action | Key Symbols |
|---|---|---|
| `agent_mama/core/verilog_writer.py` | **Create** | `WriteDesignOptions`, `WriteDesignResult`, `format_verilog_identifier`, `decompile_module`, `decompile_design`, `write_design` |
| `agent_mama/shell/commands_edit.py` | **Modify** | `_created` / `_modified` module markers updated on structural IR edits |
| `agent_mama/shell/dispatcher.py` | **Modify** | Supplemental switches & `_h_write_design` handler on `CommandDispatcher` |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 26 APIs |
| `tests/test_phase26_verilog_writer.py` | **Create** | M032 formatting, mode filtering, and lossless re-elaboration suite |

---

## 3. Acceptance Verification Matrix (`tests/test_phase26_verilog_writer.py`)

1. **Syntactic Fidelity:** Escaped identifiers, parameters `#(...)`, signed buses, supply nets, concatenations, constants, and custom banners.
2. **All `write_design` Usages:** `-output_file`, `-output_directory`, `-original_location`, `-interface`, `-created`, `-modified`, `-modules -hierarchical`, `-exclude_modules`, `-graybox`, `-tsdb`, `-banner`, `-replace`.
3. **Round-Trip Zero-Drift Parity (`M032`):** Re-parse and re-elaborate exported `.v`/`.vg` netlists through Phases 14–17 (`DesignElaborationManager`), verifying exact module/port/instance/connection structural equivalence and simulation parity, plus full `python -m unittest discover -s tests -v` pass.
