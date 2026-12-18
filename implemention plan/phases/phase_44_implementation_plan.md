# Phase 44 Implementation Plan — Clock Gating (ICG), Async Set/Reset & Internal Clock Test Logic (`set_test_logic`)

- **Phase:** Phase 44 (Stage G Part 2)
- **Milestone Covered:** [`M056`](../milestones/M056_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_44_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_44_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 44 extends [`agent_mama/dft/testability_fixer.py`](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/testability_fixer.py) (`Layer 2`) to automatically make designs with **Integrated Clock Gating (ICG) cells**, **internal/divider clocks**, **internally generated async sets/resets**, and **unprotected RAM write enables** 100% DRC-clean and scannable (`Milestone M056`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/testability_fixer.py` | **Modify** | Add `TestLogicConfig`, `ClockGatingConfig`, `IcgCellSpec`, `TestLogicHazardSpec`, `TestabilityFixPlan`, `ClockGatingAnalyzer`, and unified `TestabilityFixer` methods (`plan_test_logic`, `apply_test_logic_fixes`, `apply_icg_hookups`) |
| `agent_mama/dft/drc_rules_clock.py` | **Modify** | Update `_trace_combinational_pi_sources` and clock/async cone checks to prune edges disabled by sensitized constant `MUX`/`AND`/`OR` inputs under `shift_vals`/`structural_vals` so test-muxed clocks and test-gated resets clear `C2`/`C6`/`C8`/`C13` cleanly |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 44 testability & clock-gating APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Add switch specs & handlers for `set_test_logic`, `set_clock_gating`, `set_clock_gating_enable`, `get_clock_gating_enable`, `report_clock_gating`, `get_clock_gating_cells`, `add_clock_gating_cells`, `delete_clock_gating_cells`, `set_test_logic_options`, `get_test_logic_options`, `report_test_logic`, `set_reset_gating`, `get_reset_gating`, `set_ram_test_logic`, `report_ram_test_logic`, `analyze_testability`, `insert_testability_logic`, and wire them into `insert_test_logic` |
| `tests/test_phase44_test_logic.py` | **Create** | Verify ICG Type-A/Type-B TE hookup (`scan_en` and `scan_en \| test_en`), divider clock test-muxing, active-high/low async set & reset gating, RAM write-disable insertion, `analyze_testability` non-mutating preview, post-fix DRC clearance (`C1`/`C2`/`C6`/`C8`/`C13`/`C22`/`C26`/`A1`/`A2`/`T3`), and `report_scan_elements` scannability (`M056`) |

---

## 3. Architecture & Technical Design (`Layer 2`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`), and sibling Layer 2 (`drc_engine`, `drc_rules_clock`, `drc_rules_extended`, `drc_rules_trace`, `flattener`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 ICG Detection & TE Pin Wiring (`ClockGatingAnalyzer`)
1. Discovers `CellRole.ICG` cells (`GEN_ICG` / Liberty `clock_gating_integrated_cell`), structural `DLAT + AND/NAND/OR` gaters (`_is_icg_cell`), and user-registered instances (`add_clock_gating_cells` / `add_gated_clocks`).
2. Classifies Type-A (posedge latch + AND idle-`'0'`) vs. Type-B (active-low latch/NOR idle-`'1'`) and inspects current `TE` connectivity (`scan_enable`, `test_enable`, `or`, `tied_0`, `internal`, `missing`).
3. Rewires `TE` (or wraps `E` via `GEN_OR2` if a discrete cell has no `TE` pin) to `scan_en`, `test_en`, or `GEN_OR2(scan_en, test_en)`, automatically propagating primary control ports into submodules via `_ensure_signal_in_module`.

### 3.3 Internal Clock, Async Set/Reset & RAM Write-Enable Fixing (`TestabilityFixer`)
Using shared `DesignIR` net-rewiring helpers:
1. **Clocks (`-clock on`):** Finds `C2` / `C13` / unfixable `C1` internal/divider clock nets and inserts `GEN_MUX2(A=orig_clk, B=test_clk, S=test_en, Y=cut_clk)`, registering `test_clk` in `design.attributes["clocks"]` if no primary shift clock exists.
2. **Async Sets/Resets (`-set on`, `-reset on`):** Finds `C6` / `C8` / `C7` uncontrollable async reset/set pins, infers inactive polarity (`"1"` active-low vs `"0"` active-high), and inserts `GEN_MUX2` selecting `GEN_TIE1`/`GEN_TIE0` (or `GEN_OR2` / `GEN_AND2+GEN_INV` in `-style gate`) controlled by `test_en`.
3. **RAM Write Enables (`-ram_write on`):** Finds `GateType.RAM` `WE`/`WR`/`WEN` pins failing `A1`/`A2` and inserts write-disable bypass logic forced to `off_state` when `test_en=1`.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `set_test_logic`: `-clock {on|off}`, `-set {on|off}`, `-reset {on|off}`, `-ram_write {on|off}`, `-all {on|off}`, `-test_clock <pin>`, `-test_signal <pin>`, `-style {mux|gate}`
- `set_clock_gating`: `-connect {scan_enable|test_enable|or}`, `-polarity {active_high|active_low|auto}`, `-auto {on|off}`
- `set_clock_gating_enable` / `get_clock_gating_enable` / `report_clock_gating` / `get_clock_gating_cells` / `add_clock_gating_cells` / `delete_clock_gating_cells`
- `set_test_logic_options` / `get_test_logic_options` / `report_test_logic` / `set_reset_gating` / `get_reset_gating` / `set_ram_test_logic` / `report_ram_test_logic`
- `analyze_testability` (preview only) & `insert_testability_logic` (apply testability fixes without requiring scan stitching) & `insert_test_logic` (runs loop + ICG + test-logic fixes, re-flattens, refreshes learning).

---

## 5. Planned Verification (`tests/test_phase44_test_logic.py`)

1. **ICG Hookup & DRC Clearance:** Liberty `GEN_ICG` (`TE=0`) and discrete `DLAT+AND` clock gater tested with `report_clock_gating`, `set_clock_gating -connect or`, `insert_test_logic -scan off`; verify `GEN_OR2` TE hookup clears `C22`/`C26`/`T3`.
2. **Divider Clock + Async Set/Reset Scannability (`M056`):** Circuit with divider-driven clock (`C2`/`C13`/`S3`), active-low flop-driven `rst_n` (`C6`/`C8`/`S4`), and active-high flop-driven `set` (`C8`/`S4`); confirm pre-fix non-scannable flops become **100% scannable and 0 DRC errors** post-insertion.
3. **RAM Write-Disable, Preview & Full Regression:** Verify `-ram_write on` clears `A1`/`A2`, `analyze_testability` does not mutate `DesignIR`, and full `python -m unittest discover -s tests -v` passes with zero regressions.
