# Phase 34 Implementation Plan — ScanDEF (`*.scandef`) & Parameter File (`*.param`) Engines

- **Phase:** Phase 34 (Stage E Part 6 — Stage E Finale)
- **Milestones Covered:** [`M042`](../milestones/M042_implementation_plan.md), [`M043`](../milestones/M043_implementation_plan.md), [`M044`](../milestones/M044_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_34_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_34_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 34 completes **Stage E (Constraints, Test Procedures & Configuration Engine)** by delivering `agent_mama/core/scandef_param.py`:
1. **IEEE/LEF-DEF ScanDEF Engine (`M042`):** Emit and parse `SCANCHAINS` (`START`, `FLOATING`, `ORDERED`, `STOP`, `PARTITION`, `MAXBITS`, Verilog/LEF-DEF identifier escaping) for P&R scan-chain reordering (`write_scan_order`, `read_scan_order`, plus rich TSDB `.scandef` collateral).
2. **Appendix A Parameter File Engine (`M043`):** Parse and validate Tessent Pattern Writing Parameter Files (`SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`, `SIM_DUMPFILE_PATH`, `ALL_EXCLUDE_UNUSED`, STIL/WGL/Verilog directives), customizing `write_patterns` STIL/WGL/Verilog testbench outputs (`set_parameter_file`, `get_parameter_file`, `report_parameter_file`, `report_parameters`, `write_patterns`).
3. **Stage E Integration & Regression (`M044`):** Verify end-to-end interoperability across all 6 Stage E subsystems (Phases 29–34).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/scandef_param.py` | **Create** | ScanDEF models (`ScanDefPinRef`, `ScanDefChainSpec`, `ScanDefDocument`), `escape_def_ident`, `build_scandef_from_design`, `format_scandef`, `parse_scandef_text`, `apply_scan_order_to_design`, `ScanDefManager`; Appendix A registry (`APPENDIX_A_PARAMETERS`), `ParameterFileSpec`, `parse_param_file_text`, `customize_pattern_output`, `ParameterFileManager` |
| `agent_mama/core/tsdb.py` | **Modify** | Upgrade `.scandef` collateral in `write_tsdb_data` to emit full IEEE 5.8 ScanDEF via `build_scandef_from_design` + `format_scandef` |
| `agent_mama/core/__init__.py` | **Modify** | Export all Phase 34 ScanDEF & Parameter File dataclasses, helpers, and managers |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.scandef` and `self.paramfile`, register switch schemas, and bind `write_scan_order`, `read_scan_order`, `set_parameter_file`, `get_parameter_file`, `report_parameter_file`, `report_parameters`, and parameter-aware `write_patterns` |
| `tests/test_phase34_scandef_param.py` | **Create** | ScanDEF emit/escape/P&R-reload tests (`M042`), Appendix A `.param` + STIL/WGL/Verilog customization tests (`M043`), and full Stage E Phases 29–34 integration test (`M044`) |

---

## 3. Architecture & Technical Design (`Layer 1`: `scandef_param.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 1**: uses only Python stdlib (`dataclasses`, `pathlib`, `re`), Layer 0 (`ConstraintError`, `SourceSpan`), and sibling Layer 1 (`models`: `DesignIR`, `FlatModel`, `PatternSet`, `ScanChain`, `ScanMode`). Zero imports from `dft`, `atpg`, `sim`, `shell`, `agents`, or `ui`.
- Uses `ConstraintError` (`CONS-001`..`CONS-004`).

### 3.2 ScanDEF Models & Algorithms (`M042`)
- `ScanDefPinRef(instance, in_pin="SI", out_pin="Q", partition=None, bits=1)`
- `ScanDefChainSpec(name, start_pin, stop_pin, floating=[], ordered=[], partition=None, maxbits=None)`
- `ScanDefDocument(version="5.8", design_name="top", busbit_chars="[]", divider_char="/", chains={})`
- **`escape_def_ident(name, *, divider="/", verilog_escape=True)` / `unescape_def_ident(...)`:** Handles DEF special characters and escaped Verilog bus/instance names cleanly.
- **`build_scandef_from_design(design, *, scan_modes=None, flat_model=None, order_mode="floating")`:** Resolves hierarchical chain members via `flat_model` gate IDs or instance `chain_name` attributes, assigns partitions from `clock_domain` or UPF `power_domain_name`, and builds `ScanDefDocument`.
- **`format_scandef` & `parse_scandef_text`:** Lossless LEF/DEF 5.8 `SCANCHAINS ... END SCANCHAINS` emitter and parser supporting `START`, `FLOATING`, `ORDERED`, `STOP`, `PARTITION`, and `MAXBITS`.

### 3.3 Appendix A Parameter File & `write_patterns` Customization (`M043`)
- **`APPENDIX_A_PARAMETERS`:** Typed registry for:
  - Simulation & monitors: `SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`, `SIM_DUMPFILE_PATH`, `SIM_DUMPFILE_FORMAT`, `SIM_TIMESCALE`, `SIM_HEADER_COMMENT`, `VERILOG_KEEP_X_STROBE`, `VERILOG_PARAMETER_INIT`, `VERILOG_MAX_PATTERNS_PER_FILE`
  - STIL: `STIL_HEADER_TEXT`, `STIL_MINIMAL_WFC`, `STIL_USE_SCAN_GROUPS`
  - WGL: `WGL_HEADER_TEXT`, `WGL_MAX_CYCLE_PER_PATTERN`, `WGL_TIMEUNIT`
  - Global: `ALL_EXCLUDE_UNUSED`, `ALL_TIMING_CHECK`
- **`parse_param_file_text`:** Parses `KEY = VALUE;`, `KEY VALUE`, and `KEY : VALUE;` with comment stripping and strict typed coercion/validation.
- **`render_patterns_with_params(pattern_set, param_doc, *, fmt="verilog", design=None, serial=False)`:** Produces customized **Verilog Testbench**, **STIL**, or **WGL** output reflecting every enabled `.param` setting accurately (`M043`).

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `write_scan_order` (`dft -scan`; `ANALYSIS>`, `INSERTION>`)
- `read_scan_order` (`dft -scan`, `patterns -scan`; `SETUP>`, `ANALYSIS>`, `INSERTION>`)
- `set_parameter_file`, `get_parameter_file`, `report_parameter_file` (`patterns -scan`, `patterns`; all modes)
- `report_parameters` (`*`; all modes)
- `write_patterns` (`patterns -scan`, `patterns`; `ANALYSIS>`, `INSERTION>`, wired with `ParameterFileManager` to emit customized `-verilog` / `-stil` / `-wgl` / `-ascii` outputs).

---

## 5. Planned Verification (`tests/test_phase34_scandef_param.py`)

1. **`M042` ScanDEF Emit, Escaping & P&R Reorder:** Generate `SCANCHAINS` with `FLOATING`, `ORDERED`, UPF/clock partitions, and escaped bus identifiers; write via `write_scan_order`; simulate physical reordering; reload via `read_scan_order` and verify updated chain element order.
2. **`M043` Appendix A `.param` & `write_patterns`:** Load `.param` with `SIM_CLOCK_MONITOR`, `SIM_PARALLEL_MONITOR`, `SIM_SHIFT_DEBUG`, `SIM_DUMPFILE_PATH`, `ALL_EXCLUDE_UNUSED`, `STIL_HEADER_TEXT`, and `WGL_TIMEUNIT`; run `write_patterns` across `-verilog`, `-stil`, and `-wgl` verifying exact injected constructs and context/mode enforcement.
3. **`M044` Stage E Comprehensive Regression:** Execute unified multi-stage workflow spanning Phase 29 (`ConfigManager`), Phase 30 (`.tcd`), Phase 31 (`.testproc` simulation), Phase 32 (`.sdc` + `FlatModel` cone mapping), Phase 33 (`.upf` + `V`-rule check), and Phase 34 (`.scandef` + `.param` + `write_patterns`), plus full `python -m unittest discover -s tests -v`.
