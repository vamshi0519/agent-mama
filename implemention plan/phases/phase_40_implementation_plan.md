# Phase 40 Implementation Plan — Scannability Rules (`S1`–`S10`) & Non-Scan Cell Classification (`D5`)

- **Phase:** Phase 40 (Stage F Part 6)
- **Milestone Covered:** [`M050`](../milestones/M050_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_40_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_40_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 40 implements `agent_mama/dft/drc_rules_scan.py` (`Layer 2`), evaluating every sequential element across flattened designs in `dft -scan` (and `patterns -scan`) against scannability rules **`S1`–`S10`** and non-scan classification rule **`D5`** (`TIE0`, `TIE1`, `TIEX`, `INIT0`, `INIT1`, `INITX`, `TLA`). It populates rich `ScanElement` models (`is_non_scannable`, `is_non_scannable_reason`, `non_scan_class`, `clock_domain`, `power_domain`) synced with `design.attributes["scan_elements"]` so `report_scan_elements`, `report_nonscan_elements`, and `get_scan_elements` cleanly distinguish scannable vs. non-scannable elements and their exact causes (**Milestone `M050`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_rules_scan.py` | **Create** | `ScannabilityReport`, `ScanElementClassifier`, `classify_scan_elements`, `evaluate_s_rules` (`S1`–`S10`), and canonical `D5` non-scan classification (`TIE0/1/X`, `INIT0/1/X`, `TLA`), plus formatted report builders for `report_scan_elements`, `report_nonscan_elements`, `report_scan_cell_mapping`, and `report_multibit_scan_cells` |
| `agent_mama/dft/drc_rules_trace.py` | **Modify** | Avoid duplicate `D5` emissions vs. Phase 40 or delegate canonical `D5` details consistently so `check_design_rules` emits clean, non-duplicated `D5` findings |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export `ScannabilityReport`, `ScanElementClassifier`, `classify_scan_elements`, and `evaluate_s_rules` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Register `"S"` evaluator on `self.drc_engine`; keep `SETUP -> ANALYSIS` gate scoped to `G`/`P`; bind and add switch specs for `report_scan_elements`, `report_nonscan_elements`, `add_nonscan_cells`, `delete_nonscan_cells`, `add_scan_exclusions`, `delete_scan_exclusions`, `report_scan_exclusions`, `report_scan_cell_mapping`, and `report_multibit_scan_cells`; sync classified `ScanElement` objects into `design.attributes["scan_elements"]` for `get_scan_elements` |
| `tests/test_phase40_scannability.py` | **Create** | Verify `S1`–`S10` rules, `D5` non-scan classifications (`TIE0/1/X`, `INIT0/1/X`, `TLA`), `ScanElement` reason fields (`inferred_from_drc`, `user_specified`, `missing_scan_model`, `dont_touch`, `transparent_latch`), `report_scan_elements` / `report_nonscan_elements` / `get_scan_elements`, KB context/mode validation, and full regression |

---

## 3. Architecture & Technical Design (`Layer 2`: `drc_rules_scan.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), Layer 1 (`models`: `CellRole`, `FlatGate`, `FlatModel`, `GateType`, `ScanElement`, `ScanMode`; `library_parser`: `CellLibraryRegistry`), and sibling Layer 2 modules (`drc_engine`, `drc_rules_clock`, `drc_rules_trace`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Scannability Rule Matrix (`S1`–`S10`)
`ScanElementClassifier.classify(ctx: DrcContext) -> ScannabilityReport` inspects every non-ICG sequential gate (`fm.dff_ids` + `fm.dlat_ids`):
1. **`S5` — Explicit User Exclusion (`Note`):**
   - Checks `design.attributes["scan_exclusions"]`, instance attribute `exclude_scan`, or explicit non-scan exclusion list -> sets `is_non_scannable=True`, `is_non_scannable_reason="user_specified"`, `non_scan_class="USER"`.
2. **`S7` — `dont_touch` Module/Instance (`Note`):**
   - Checks instance/module `dont_touch` flag (or attribute override) -> sets `is_non_scannable=True`, `is_non_scannable_reason="dont_touch"`, emits **`S7`**.
3. **`S3` & `S4` — Inferred from Clock / Reset DRC Hazards (`Warning`):**
   - Runs `ClockRuleAnalyzer().analyze(ctx)` once to map active clock/reset hazards per `gate_id` (respecting `set_drc_handling -atpg_analysis`!):
   - `C1` / `C2` / `C21` on gate -> **`S3`**, `is_non_scannable=True`, `is_non_scannable_reason="inferred_from_drc"` (uncontrollable clock).
   - `C6` / `C7` / `C8` on gate -> **`S4`**, `is_non_scannable=True`, `is_non_scannable_reason="inferred_from_drc"` (uncontrollable async set/reset).
4. **`S6` & `S8` — Functional/Divider Locked & Clock Polarity (`Warning`):**
   - `C13` / clock-divider source flop feeding another flop's `CK` (locked on functional clock path) -> **`S6`**, `is_non_scannable=True`, `is_non_scannable_reason="functional_only_or_divider"`.
   - `C11` / unsupported clock edge vs. `scan_chain_family` policy -> **`S8`**.
5. **`S1`, `S2`, `S9`, `S10` — Library Scan-Equivalent & Mapping (`Warning` / `Note`):**
   - For non-scan `DFF`s when `ctx.cell_registry` is populated (`cell_count > 0`) and `cdef.role == CellRole.DFF`:
     - Uses `cell_registry.get_scan_equivalent(cdef.name)` and candidate functional signature pairing:
       - Zero matching scan equivalents -> **`S1`** (`Warning`), `is_non_scannable=True`, `is_non_scannable_reason="missing_scan_model"`.
       - Multiple ambiguous scan candidates without explicit `dft_cell_selection_mapping` -> **`S2`** (`Note`).
     - Multi-bit flop (`bit_width > 1` or `"MBFF"`/`"_2B"`/`"_4B"` attributes) missing compatible multi-bit `SDFF` -> **`S9`** (`Warning`), `is_non_scannable=True`, `is_non_scannable_reason="missing_multibit_scan_model"`.
     - Flop inside named UPF `power_domain_name` lacking compatible power-domain scan cell (when retention/isolation mapping required and absent) -> **`S10`** (`Warning`).

### 3.3 Non-Scan Cell Classification (`D5`: `TIE0/1/X`, `INIT0/1/X`, `TLA`)
- **Transparent Latches (`TLA`):** Untraced `GateType.DLAT` (not `LOCKUP` and not internal `ICG`) -> `non_scan_class="TLA"`, `is_non_scannable=True`, `is_non_scannable_reason="transparent_latch"`, emits **`D5`** (`Note`).
- **User-Designated & Constant Non-Scan Cells:**
  - Checks `design.attributes["non_scan_cells"]` (populated via `add_nonscan_cells <class> <inst...>`) for explicit `TIE0`, `TIE1`, `TIEX`, `INIT0`, `INIT1`, `INITX`, `TLA`.
  - Automatically infers `TIE0` / `TIE1` / `TIEX` when static learning (`LearningResult.constant_gates`) or `cell_constraints` holds the flop's output constant `0`/`1`, or `INIT0` / `INIT1` / `INITX` when a non-scannable DFF retains constant `init_val` across `load_unload`, emitting **`D5`** (`Note`) and populating `ScanElement.non_scan_class`.

---

## 4. Planned Commands & `CommandDispatcher` / `CollectionManager` Integration

- **DRC Engine Registration:** Register `"S"` -> `evaluate_s_rules` on `self.drc_engine` (excluded from blocking `SETUP -> ANALYSIS`, executed on `check_design_rules`, `report_scan_elements`, and `report_nonscan_elements`).
- **Attribute Sync for Collections (`get_scan_elements`):** Sync `report.all_elements` into `design.attributes["scan_elements"]` so existing `CollectionManager.get_scan_elements` filter expressions (`is_non_scannable==true`, `non_scan_class==TLA`, `is_non_scannable_reason==inferred_from_drc`) work seamlessly!
- **New/Completed Shell Handlers & Switch Schemas:**
  - `report_scan_elements` (`ctx=['dft -scan', 'patterns -scan']`, `modes=['analysis', 'insertion']`): flags `-scannable`, `-non_scannable`, `-reason`, `<patterns>`.
  - `report_nonscan_elements` (`ctx=['dft -scan', 'patterns -scan', 'dft', 'patterns']`, `modes=['setup', 'analysis', 'insertion']`): optional `-class` (`TIE0`/`TIE1`/`TIEX`/`INIT0`/`INIT1`/`TLA`) and `<patterns>`.
  - `add_nonscan_cells` & `delete_nonscan_cells` (`ctx=['dft -scan', 'patterns -scan', 'dft']`, `modes=['setup', 'analysis']`): `-class` (`TIE0`/`TIE1`/`TIEX`/`INIT0`/`INIT1`/`INITX`/`TLA`) + instances.
  - `add_scan_exclusions`, `delete_scan_exclusions`, `report_scan_exclusions` (`ctx=['dft -scan', 'patterns -scan']`, `modes=['setup', 'analysis', 'insertion']`).
  - `report_scan_cell_mapping` (`ctx=['*']`, `modes=['setup', 'analysis']`) & `report_multibit_scan_cells` (`ctx=['dft -scan', 'patterns -scan']`, `modes=['setup', 'analysis', 'insertion']`).

---

## 5. Planned Verification (`tests/test_phase40_scannability.py`)

1. **`S1`–`S10` Classification & Reason Verification (`M050`):**
   - Mixed sequential design containing clean scannable `DFF`s (`GEN_DFF` with `GEN_SDFF` equivalent), an `S1` cell lacking scan equivalent, an `S2` cell with ambiguous equivalents, an `S3` flop with uncontrollable clock, an `S4` flop with uncontrollable async reset, an `S5` user-excluded flop (`add_scan_exclusions`), an `S6` clock-divider flop, an `S7` `dont_touch` flop, an `S9` multi-bit flop without multi-bit SDFF, and an `S10` power-domain mismatch. Assert exact rule IDs, `ScanElement.is_non_scannable`, `is_non_scannable_reason`, and `report_scan_elements` output.
2. **`D5` Non-Scan Classification (`TIE0/1/X`, `INIT0/1/X`, `TLA`):**
   - Verify transparent latches (`TLA`), tied-constant outputs (`TIE0`/`TIE1`), and `add_nonscan_cells` overrides (`INIT0`, `INIT1`, `TIEX`) classify cleanly under `report_nonscan_elements` and `D5`.
3. **ATPG Feedback into `S3`/`S4`, Collections & Tcl Suite:**
   - Verify enabling `set_drc_handling C1 -atpg_analysis on` turns an `S3` false-positive flop back into **scannable**!
   - Test `get_scan_elements -filter {is_non_scannable == true}`, `report_scan_cell_mapping`, `report_multibit_scan_cells`, KB mode/context guardrails (`report_scan_elements` rejected in `SETUP>`), and full `python -m unittest discover -s tests -v`.
