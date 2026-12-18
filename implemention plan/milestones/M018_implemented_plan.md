# Milestone M018 Implemented Plan — Verilog/SV Preprocessor (`1995`/`2001`/SystemVerilog)

- **Milestone ID:** `M018`
- **Stage & Phase:** Stage C — Phase 14
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_14_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_14_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Multi-file `-f filelist.f` and `-y`/`-v`/`+libext+` (`set_design_sources`) preprocessing resolves complex include hierarchies with exact file/line tracking.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.verilog_preprocessor`, pure Python stdlib).
2. Default Tessent macros pre-populated (`TESSENT`, `MGC_TESSENT`, `SYNTHESIS`) alongside user `set_design_macros` and `set_design_include_directories`.
3. Exact `LineOrigin` -> `SourceSpan` back-mapping through nested `` `include `` files and macro expansions (`VLOG-010`..`VLOG-015`, `VLOG-404`).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/verilog_preprocessor.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/verilog_preprocessor.py) | 976 lines: Preprocessor, filelist parser, `DesignSourcesConfig`, `PreprocessedSource`, `LineOrigin` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports preprocessor classes and helpers |
| [tests/test_phase14_verilog_preprocessor.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase14_verilog_preprocessor.py) | M018 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Constants & Data Models
- `DEFAULT_TESSENT_MACROS = {"TESSENT": "1", "MGC_TESSENT": "1", "SYNTHESIS": "1"}`.
- `DEFAULT_PRAGMA_PREFIXES = ("synthesis", "synopsys", "pragma", "tessent")`.
- `DEFAULT_LIB_EXTENSIONS = (".v", ".sv", ".vg")`.
- Dataclasses: `LineOrigin`, `MacroDef`, `PragmaDirective`, `DesignSourcesConfig` (with `discover_library_module`), `PreprocessedSource` (with `resolve_span` and `celldefine_spans`), `_IfFrame`.

### 3.2 Preprocessor & Filelist Resolution (`VerilogPreprocessor`)
- Public functions: `_expand_env_vars`, `_strip_filelist_comments`, `_tokenize_filelist`, `parse_filelist`, `resolve_design_sources`, `preprocess_verilog_text`, `preprocess_verilog_files`.
- Directives: `` `include ``, `` `define `` / `` `undef `` (object-like and function-like macros), `` `ifdef `` / `` `ifndef `` / `` `elsif `` / `` `else `` / `` `endif ``, `` `timescale ``, `` `celldefine `` / `` `endcelldefine ``, `` `resetall ``, `` `nounconnected_drive ``, `` `unconnected_drive ``, and synthesis translate pragmas (`translate_off`/`translate_on`, `synthesis_off`/`synthesis_on`).
- Filelists: `-f`/`-F`, `-v`, `-y`, `+incdir+`, `+define+`, `+libext+`, `-sv`/`-sverilog`, `-v2k`/`-v2001`, `-v95`/`-v1995`, plus environment variable expansion.
- Error codes: `VLOG-010` (unterminated block comment), `VLOG-011` (filelist cycle / missing arg), `VLOG-012` (malformed/cyclic include), `VLOG-013` (unmatched/unterminated conditional), `VLOG-014` (malformed define/macro args), `VLOG-015` (macro expansion depth > 32), `VLOG-404` (missing file/filelist/include).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Extended Directives & Pragmas:** `PreprocessedSource` tracks `celldefine_spans`; `_check_pragma_text` accepts `synthesis_off` / `synthesis_on` in addition to `translate_off` / `translate_on`; `_handle_directive_line` handles `` `resetall ``, `` `nounconnected_drive ``, and `` `unconnected_drive ``.
2. **Filelist Standard Hints:** `parse_filelist()` parses `-sv`/`-sverilog`, `-v2k`/`-v2001`, and `-v95`/`-v1995` into `cfg.format_hint`.
3. **Exception Type on Filelist/Include Errors:** `parse_filelist()` and `_handle_include()` raise `ElaborationError` (rather than `VerilogSyntaxError`) for `VLOG-404`, `VLOG-011`, and `VLOG-012`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase14_verilog_preprocessor.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase14_verilog_preprocessor.py) (`TestPhase14VerilogPreprocessor`, 3/3 tests passing):
- `test_macros_conditionals_comments_and_pragmas`
- `test_nested_includes_filelist_and_exact_line_tracking`
- `test_error_diagnostics_and_cycle_detection`

---

## 6. Downstream Dependencies & Readiness

Feeds preprocessed `PreprocessedSource` streams directly into `VerilogParser` (`M019`), `DesignElaborationManager` (`M020`), and `CommandDispatcher` (`M029`) `read_verilog` / `set_design_include_directories` / `set_design_macros`.
