# Phase 45 Implementation Plan — Tri-State & Bidirectional Pin Gating (`set_bidi_gating`, `set_tristate_gating`)

- **Phase:** Phase 45 (Stage G Part 3)
- **Milestone Covered:** [`M057`](../milestones/M057_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_45_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_45_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 45 extends [`agent_mama/dft/testability_fixer.py`](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/testability_fixer.py) (`Layer 2`) to eliminate **bidirectional (`INOUT`) pin shift contention (`E13`)** and **tri-state bus contention / float (`E4`, `E7`, `E9`, `E10`)** by inserting polarity-aware `AND`/`OR` OE gating controlled by `scan_en` in `DesignIR` and emitting `force Z` statements for bidirectional ports in `.testproc` (`Milestone M057`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/testability_fixer.py` | **Modify** | Add `BidiGatingConfig`, `TristateGatingConfig`, `BidiTristateSiteSpec`, `BidiTristateReport`, `BidiTristateAnalyzer`, update `TestabilityOptions` & `TestabilityFixResult`, add `apply_bidi_tristate_fixes` and convenience entry points |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 45 classes and functions |
| `agent_mama/shell/dispatcher.py` | **Modify** | Bind `set_bidi_gating`, `get_bidi_gating`, `set_tristate_gating`, `get_tristate_gating`, `add_bidi_pins`, `delete_bidi_pins`, `report_bidi_gating`, `get_tristate_cells`, and wire into `analyze_testability` / `report_test_logic` / `insert_testability_logic` / `insert_test_logic` (including `.testproc` `force Z` injection) |
| `tests/test_phase45_bidi_tristate.py` | **Create** | Verify active-high/low bidirectional `AND`/`OR` gating + `.testproc` `force Z` (`E13` clearance), multi-driver tri-state bus gating (`keep_first`, `all_off` + `bus_keepers`, `mutex` clearing `E9`/`E7`/`E4`/`E10`), KB guardrails, and full regression (`M057`) |

---

## 3. Architecture & Technical Design (`Layer 2`)

### 3.1 Discovery & Polarity Classification (`BidiTristateAnalyzer`)
- Scans `FlatModel` (`GateType.TSD`, `GateType.BUS`) and `DesignIR` (`PinDirection.INOUT` top ports + `add_bidi_pins`) to catalog bidirectional drivers and multi-driver tri-state buses.
- Infers active-high (`OE`) vs. active-low (`OEN`/`OE_B`, Liberty `three_state` polarity) automatically (or per explicit override).

### 3.2 `AND` / `OR` OE Gating & Contention Elimination (`TestabilityFixer`)
- **Bidirectional `INOUT` OE gating:** gates active-high `OE` with `GEN_AND2(OE, !scan_en)` and active-low `OEN` with `GEN_OR2(OEN, scan_en)` so bidirectional outputs safely float (`Z`) during scan shift (`E13` -> 0) and injects `ForceStmt(port, "Z")` + `shift_constraints[port] = "Z"` into `.testproc`.
- **Tri-state bus gating (`set_tristate_gating`):**
  - `keep_first` (default): enables driver 0 (`OE0 | scan_en`) and disables drivers `1..N` (`OE_k & !scan_en`), clearing `E9` (contention) and `E7` (float) simultaneously.
  - `all_off`: disables all drivers during shift (`OE_k & !scan_en`) and registers/inserts `bus_keepers` when `-insert_keeper on` to clear `E7`.
  - `mutex`: chains mutually exclusive disable terms across drivers (`OE_k & !scan_en & !prev_en`) so `E4`, `E9`, `E10`, and `E7` all clear completely.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `set_bidi_gating` (`-enable`, `-direction`, `-control_signal`, `-polarity`) & `get_bidi_gating`
- `set_tristate_gating` (`-enable`, `-mode`, `-control_signal`, `-insert_keeper`) & `get_tristate_gating`
- `add_bidi_pins` / `delete_bidi_pins` / `report_bidi_gating` / `get_tristate_cells`
- Chained into `analyze_testability`, `report_test_logic`, `insert_testability_logic`, and `insert_test_logic`.

---

## 5. Planned Verification (`tests/test_phase45_bidi_tristate.py`)

1. Active-high `OE` + active-low `OEN` bidirectional gating + `.testproc` `force Z` injection clearing `E13`.
2. 2-driver tri-state bus gating under `keep_first`, `all_off` + keeper, and `mutex` clearing `E9`, `E7`, `E4`, and `E10`.
3. `add_bidi_pins`, `get_tristate_cells`, KB mode guardrails, and full `python -m unittest discover -s tests -v`.
