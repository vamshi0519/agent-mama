# Milestone M011 Implemented Plan — IEEE/Synopsys Liberty (`.lib`) Parser

- **Milestone ID:** `M011`
- **Stage & Phase:** Stage B — Phase 09
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_09_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_09_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Liberty `.lib` files convert cleanly to `CellDef` with automatic non-scan ↔ scan flop pairing (matching `ff` + `test_cell` or pin signature).

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.liberty_parser`, pure Python stdlib).
2. Vendor-agnostic parsing of Liberty group/attribute syntax (`library`, `cell`, `pin`, `bus`, `memory`, `ff`, `latch`, `statetable`, `test_cell`, `timing`).
3. Functional signature matching between non-scan and scan flops independent of vendor cell names.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/liberty_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/liberty_parser.py) | `LibertyLexer`, `LibertyParser`, `LibertyToken`, `LibertyGroup`, `LibertyParseResult`, `pair_scan_equivalents`, registry helpers |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports Liberty parser classes and functions |
| [tests/test_phase09_liberty_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase09_liberty_parser.py) | M011 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Lexer (`LibertyLexer`, `LibertyToken`)
- Supports `/* ... */` comments (`LIB-030`), `//` comments, `\` line continuations, quoted strings (`LIB-031`), `(){}:;,` punctuation, signed/scientific numbers, and identifiers with optional `[index]`/`[msb:lsb]` bus suffixes (`LIB-032`).

### 3.2 Parser & Automatic Pairing (`LibertyParser`, `pair_scan_equivalents`)
- `LibertyGroup(name, args, attrs, complex_attrs, children, span)` and `LibertyParseResult(library_name, cells, metadata)`.
- `LibertyParser` (`LIB-033`) parses `library`, `cell`, `pin`, `bus`, `memory`, `ff(IQ, IQN)`, `latch(IQ, IQN)`, `statetable`, `test_cell`, nested `timing()` (`related_pin`, `timing_type`, `timing_sense`, `when`, `intrinsic_rise`, `intrinsic_fall`, `cell_rise`, `cell_fall`, `rise_constraint`), `area`, `cell_footprint`, `dont_use`, `clock_gating_integrated_cell`, `is_pad`/`pad_cell`, `bus_hold`, `cell_leakage_power`, `signal_type`, and `clock_gate_*_pin`.
- Classifies cells through `CellRoleClassifier` and calls `pair_scan_equivalents(cells)`.
- `pair_scan_equivalents(cells)` matches `DFF` ↔ `SDFF` via `_sequential_signature(cell)` = `(clock_edge, has_set, set_low, has_reset, reset_low, out_sig)` ranked by `(fp_match, area_diff, cand.name)`.
- Entrypoints: `parse_liberty_text`, `parse_liberty_file` (`LIB-404`), `register_liberty_parser`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Timing Constraint Extraction:** `_extract_timing_arc` extracts setup/hold constraint values from `rise_constraint` (lines 517–520); `fall_constraint` mentioned in `phase_09_plan.md` is not separately inspected.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase09_liberty_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase09_liberty_parser.py) (`TestPhase09LibertyParser`, 3/3 tests passing):
- `test_parse_liberty_cells_timing_latches_statetable_and_icg` (8 cells parsed)
- `test_automatic_dff_to_sdff_pairing_via_ff_and_test_cell`
- `test_registry_integration_and_error_spans`

---

## 6. Downstream Dependencies & Readiness

Consumed by `CellLoweringEngine` (`M013`), cross-library DFT cell selection (`M014`), Stage C technology mapping (`M024`), and `CommandDispatcher` (`M029`) `read_liberty`.
