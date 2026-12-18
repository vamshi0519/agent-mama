# Milestone M014 Implemented Plan — Automatic Scan-Equivalent & Test-Logic Cell Mapping

- **Milestone ID:** `M014`
- **Stage & Phase:** Stage B — Phase 12
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_12_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_12_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Works across arbitrary user-supplied libraries; flags missing scan equivalents accurately (`S1`/`S2` warnings).

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.library_parser`, pure Python stdlib).
2. Cross-library pairing by functional signature (`_seq_functional_signature`), never by vendor naming conventions.
3. Exact `S1` (`Warning`, missing scan model) and `S2` (`Note`, multiple scan equivalents) diagnostic emission, plus user override support (`set_dft_cell_selection_mapping`, `add_cell_models`).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/library_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/library_parser.py) | `_DFT_ROLE_SPECS`, `ScanPairingDiagnostic`, `ScanPairingResult`, `_seq_functional_signature`, and DFT selection/pairing methods on `CellLibraryRegistry` |
| [agent_mama/core/tcelllib_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/tcelllib_parser.py) | Imports `dft_cell_selection` directives into `CellLibraryRegistry.import_dft_cell_selections()` (lines 970–971) |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports `ScanPairingDiagnostic`, `ScanPairingResult` |
| [tests/test_phase12_dft_cell_mapping.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase12_dft_cell_mapping.py) | M014 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Role Mapping & Diagnostics
- `_DFT_ROLE_SPECS`: 24 role/alias entries mapping names (`buf`, `buffer`, `inv`, `inverter`, `and2`, `and`, `or2`, `or`, `nand2`, `nand`, `nor2`, `nor`, `xor2`, `xor`, `xnor2`, `xnor`, `mux2`, `mux`, `tristate`, `tie0`, `tie1`, `icg`, `lockup_latch`, `lockup_flop`) to `(CellRole, min_inputs, max_inputs)`.
- `ScanPairingDiagnostic(rule_id, severity, dff_name, selected_sdff, candidates, reason, message)`.
- `ScanPairingResult(paired_map, missing_scan_dffs, ambiguous_dffs, diagnostics)`.

### 3.2 `CellLibraryRegistry` Scan Mapping Methods
- `dft_cell_selections` (property), `import_dft_cell_selections(selections)`, `scan_diagnostics` (property).
- `set_dft_cell_selection_mapping(role_or_mapping, cell_name=None, *, verify_exists=True)` (`LIB-061`, `LIB-062`), `reset_dft_cell_selection_mapping(role_or_dff=None)`.
- `add_cell_models(models, *, library="custom", fmt=None)` accepts `CellDef`, `Iterable[CellDef]`, or `str | Path` with `.tcelllib`/`.lib`/`.v`/`.vg` extension detection (`LIB-063`).
- `pair_scan_equivalents() -> ScanPairingResult`: resolves precedence: override -> explicit `scan_equiv` -> single explicit `non_scan_equiv` -> functional signature candidates (respecting `dont_use`). Emits `S1` (`Warning`, `missing_scan_model`) when 0 candidates exist and `S2` (`Note`, `multiple_scan_equivalents`) when >1 candidates exist.
- `get_scan_equivalent(dff_name)` and `get_dft_cell(role_or_alias, *, dff_name=None, include_dont_use=False)` (`LIB-064`, `code="S1"`, `LIB-060`).
- `report_dft_cell_selection_mapping()`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **4-Tuple Candidate Tie-Breaker:** Candidate ranking in `pair_scan_equivalents()` uses a 4-tuple `(fp_rank, lib_rank, abs(cand.area - dff.area), cand.name)`, adding `lib_rank` (preferring same-library `SDFF` ahead of area delta) beyond the 3-tuple described in `phase_12_plan.md`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase12_dft_cell_mapping.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase12_dft_cell_mapping.py) (`TestPhase12DftCellMapping`, 2/2 tests passing):
- `test_cross_library_pairing_s1_s2_and_add_cell_models`
- `test_get_dft_cell_selection_mapping_and_report`

---

## 6. Downstream Dependencies & Readiness

Ready to supply `SDFF` scan equivalents, lockup latches/flops, ICGs, and test-logic cells to Stage F DRC (`S1`/`S2`) and Stage G scan insertion (`M055`–`M064`). Note: `set_dft_cell_selection_mapping` and `add_cell_models` are not yet explicitly wired in `CommandDispatcher` (`M029`) and currently fall through to its validated KB stub.
