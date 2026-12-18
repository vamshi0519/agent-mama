# Milestone M010 Implemented Plan — `.tcelllib` Lexer & Recursive-Descent Parser

- **Milestone ID:** `M010`
- **Stage & Phase:** Stage B — Phase 08
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_08_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_08_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Arbitrary `.tcelllib` files parse into `CellDef` objects with boolean equations and scan mappings intact.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.tcelllib_parser`, zero external dependencies).
2. Exact `SourceSpan` syntax error reporting (`LIB-020`..`LIB-023`, `LIB-404`).
3. Support for both parentheses `(...)` and brace `{...}` block syntaxes, `intern`/`primitive` boolean lowering, `scan_definition`, assertions, and `dft_cell_selection` blocks.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/tcelllib_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/tcelllib_parser.py) | Lines 1–975: `TcelllibLexer`, `TcelllibParser`, `TcelllibToken`, `TcelllibParseResult`, `_CELL_TYPE_TO_ROLE`, entrypoints |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `TcelllibLexer`, `TcelllibParser`, `TcelllibParseResult`, `parse_tcelllib_text`, `parse_tcelllib_file`, `register_tcelllib_parser` |
| [tests/test_phase08_tcelllib_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase08_tcelllib_parser.py) | M010 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Lexer (`TcelllibLexer`, `TcelllibToken`)
- Token kinds: `IDENT`, `NUMBER`, `STRING`, `OP`, `PUNCT`, `EOF` with line/column tracking.
- Handles `//` and `/* ... */` comments (`LIB-020`), `"..."` escaped strings (`LIB-021`), 2-char operators (`&&`, `||`, `==`, `!=`), punctuation `(){}[];:,=`, boolean operators `!~'&|+^*`, sized literals (`1'b0`), and unexpected character diagnostics (`LIB-022`).

### 3.2 Recursive-Descent Parser (`TcelllibParser`, `TcelllibParseResult`)
- `TcelllibParseResult(cells, dft_cell_selections, metadata)` and `_CELL_TYPE_TO_ROLE` (32 lowercase mappings to `CellRole`).
- Supports both `(...)` and `{...}` delimiters (`LIB-023` with `SourceSpan`).
- Parses top-level `model <name> (<ports>) <block>`, `dft_cell_selection`, and library metadata statements (`library_format_version`, etc.).
- Inside `model`: `cell_type`, `area`, `footprint`, `dont_use`, `non_scan_equiv`, `clock_gating_integrated_cell`, `input`/`output`/`inout` (with `BitRange`, `clock`, `set`/`preset`/`async_set`, `reset`/`clear`/`async_reset`, `scan_in`, `scan_out`, `scan_enable`, `test_enable`, `output_enable`, `bus_keeper`, `inverted`/`active_low`/`active_high`, `function`, `three_state`/`tristate`, `primitive`), `intern`, `primitive` (`_dff`/`dff` sets `ff_state_pins`; `_dlat`/`_latch`/`dlat`/`latch` sets `latch_state_pins` + `is_latch`), `scan_definition` (`type`, `scan_in`, `scan_enable`, `scan_out`, `non_scan_equiv`, `clock`), `assert_shift`/`assert_capture`/`assert_pattern`, `bus_keeper`, and direct pin equations (`Y = ...;`).
- `_synthesize_combinational_functions()` resolves `_tie0`, `_tie1`, `_buf`, `_inv`, `_and`, `_nand`, `_or`, `_nor`, `_xor`, `_xnor`, `_mux`, `_expr` across `intern` nets into output `PinDef.function`.
- Registry hook: `register_tcelllib_parser(registry)` forwards `parsed.dft_cell_selections` to `registry.import_dft_cell_selections(...)`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Registry Registration Hook:** Standalone `register_tcelllib_parser(registry)` is implemented rather than an optional `CellLibraryRegistry.register_tcelllib()` convenience method mentioned in `phase_08_plan.md`.
2. **`scan_definition` Sub-Fields:** `scan_in`, `scan_enable`, `scan_out`, `clock`, `non_scan_equiv`, and `type` actively update `PinDef` flags and `CellDef` fields, while `data_in`, `set`, and `reset` inside `scan_definition` are stored in `attributes["scan_definition"]`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase08_tcelllib_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase08_tcelllib_parser.py) (`TestPhase08TcelllibParser`, 3/3 tests passing):
- `test_parse_models_scan_definitions_assertions_and_primitives` (6 models parsed)
- `test_registry_integration_and_classification`
- `test_lexer_and_parser_error_spans`

---

## 6. Downstream Dependencies & Readiness

Consumed by `CellLoweringEngine` (`M013`), `pair_scan_equivalents` (`M014`), `write_cell_library` round-trips (`M015`), and `CommandDispatcher` (`M029`) `read_cell_library`.
