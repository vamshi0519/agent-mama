# Phase 14 Implemented Plan — Verilog/SV Preprocessor (`1995`/`2001`/SystemVerilog)

- **Phase:** Phase 14 (Stage C)
- **Milestone Covered:** [`M018`](../milestones/M018_implemented_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Original Phase Plan:** [phase_14_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_14_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Summary & Objectives Achieved

Phase 14 built the pure-Python Verilog-1995/2001/SystemVerilog preprocessor supporting `` `include ``, `` `define ``/`` `undef ``, nested conditionals, `-f`/`-F` filelists, `-y`/`-v`/`+libext+` search resolution, synthesis pragmas, and exact `LineOrigin` -> `SourceSpan` mapping.

## 2. Implemented Files

| File | Responsibility |
|---|---|
| [agent_mama/core/verilog_preprocessor.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/verilog_preprocessor.py) | 976 lines: `LineOrigin`, `MacroDef`, `PragmaDirective`, `DesignSourcesConfig`, `PreprocessedSource`, `VerilogPreprocessor`, `parse_filelist`, `resolve_design_sources`, `preprocess_verilog_text`, `preprocess_verilog_files` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports preprocessor classes and entrypoints |

## 3. Implemented Architecture Highlights

- **Default Tessent Macros:** `DEFAULT_TESSENT_MACROS = {"TESSENT": "1", "MGC_TESSENT": "1", "SYNTHESIS": "1"}`.
- **Directives & Pragmas:** Handles `` `include ``, `` `define `` (object/function-like, max depth 32), `` `undef ``, `` `ifdef ``/`` `ifndef ``/`` `elsif ``/`` `else ``/`` `endif ``, `` `timescale ``, `` `celldefine ``/`` `endcelldefine ``, `` `resetall ``, `` `nounconnected_drive ``, `` `unconnected_drive ``, and `translate_off/on` / `synthesis_off/on`.
- **Error Taxonomy:** `VLOG-010`..`VLOG-015`, `VLOG-404`.

## 4. Plan-to-Implementation Deltas

- `PreprocessedSource` additionally records `celldefine_spans`; `_check_pragma_text` accepts `synthesis_off`/`synthesis_on`; `parse_filelist` captures `-sv`/`-sverilog`, `-v2k`/`-v2001`, `-v95`/`-v1995` into `cfg.format_hint`.
- `parse_filelist` and `_handle_include` raise `ElaborationError` (rather than `VerilogSyntaxError`) for `VLOG-404`, `VLOG-011`, and `VLOG-012`.

## 5. Verification

- **Test File:** [test_phase14_verilog_preprocessor.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase14_verilog_preprocessor.py) (`TestPhase14VerilogPreprocessor`, **3/3 passed**)
  - `test_macros_conditionals_comments_and_pragmas`, `test_nested_includes_filelist_and_exact_line_tracking`, `test_error_diagnostics_and_cycle_detection`.
