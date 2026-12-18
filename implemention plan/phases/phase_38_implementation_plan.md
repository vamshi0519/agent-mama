# Phase 38 Implementation Plan — Scan Chain Tracing (`T1`–`T27`) & Shadow/Transparent Latch Analysis

- **Phase:** Phase 38 (Stage F Part 4)
- **Milestone Covered:** [`M048`](../milestones/M048_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_38_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_38_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 38 delivers `agent_mama/dft/drc_rules_trace.py` (`Layer 2`), adding flat shift simulation (`load_unload` + `shift` waveforms combined with static constraints), sensitized backward tracing from `SO` to `SI` across both full **scan chains** and bottom-up **scan segments**, master/remote/shadow/copy/extra/transparent-latch classification (**`D1`–`D14`**), and full **`T1`–`T27`** trace DRC checks complete with exact `cone_gate_ids` backtraces for Visualizer / `M048`.

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_rules_trace.py` | **Create** | `ScanSegmentSpec`, `ShadowRelationship`, `TransparentLatchInfo`, `TracedChainReport`, `ScanTraceResult`, `ScanChainTracer`, `evaluate_t_rules`, `evaluate_d_rules` implementing shift simulation, `SO -> SI` backward sensitized tracing, blocking-cone extraction (`T1`–`T27`), and shadow/copy/transparent-latch (`D1`–`D14`) classification |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 38 trace classes and `evaluate_t_rules` / `evaluate_d_rules` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Register `"T"` and `"D"` evaluators on `self.drc_engine`, add `self.scan_segments`, and bind `add_scan_chains`, `delete_scan_chains`, `report_scan_chains`, `add_scan_segments`, `delete_scan_segments`, `report_scan_segments`, `analyze_scan_chains`, `verify_scan_chains`, `report_shadow_cells`, `report_transparent_latches`, `set_scan_chain_order`, `get_scan_chain_order` |
| `tests/test_phase38_trace.py` | **Create** | Clean chain + scan segment backward trace tests, `T1`–`T10` (broken path, blocked clock gater `T3` with cone path, inversion parity `T8`, length mismatch `T7`), `D1`–`D11` master/shadow/copy/extra/transparent-latch tests (`M048`), and Tcl workflow regression |

---

## 3. Architecture & Technical Design (`Layer 2`: `drc_rules_trace.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), Layer 1 (`models`: `FlatModel`, `FlatGate`, `GateType`, `ScanChain`, `ScanElement`, `ScanMode`; `procfile_engine`), and sibling `agent_mama.dft` (`drc_engine`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Shift Simulation & Backward Tracing (`ScanChainTracer`)
- **Sensitized Shift State Evaluation:** Simulates `.testproc` `load_unload` + `shift` actions (`force se 1`, `mode_enable`, constant ties, static `LearningResult.constant_gates`, and `shift` clock pulses) over `FlatModel` gates to establish active shift-mode values at every combinational node and clock-gating enable pin.
- **Backward Sensitized `SO -> SI` Trace (for `ScanChain` and `ScanSegmentSpec`):**
  - Walks backward from `scan_out` to `scan_in`:
    - Accumulates combinational inversion parity across `INV`/`NAND`/`NOR`/`XNOR` (**`T8`**).
    - Resolves `MUX(sel, d0, d1)` using sensitized shift `sel` value (`se=1` picks `d1`; `se=0` blocks **`T5`**).
    - Isolates controlling side-input / blocked clock-gater paths (`AND`/`NAND` with `0`, `OR`/`NOR` with `1`, gated `ICG`/`DLAT` clock with off enable) into **`T3`** with exact `cone_gate_ids` (**`M048`**).
    - Checks pulse on cell shift clock (**`T4`**), async set/reset overriding shift (**`T6`**), broken path before reaching `SI` (**`T1`**), constant stuck `SO` (**`T2`**), chain length mismatch (**`T7`**), overlapping chain cell membership (**`T9`**), missing cross-clock lockup (**`T10`**), and `T11`–`T27` trace checks.
  - Records every traced `ScanElement` with updated `chain_name`, `chain_position`, `scan_role`, `clock_domain`, `clock_edge`, and `lockup_after`.

### 3.3 Shadow, Copy, Remote & Transparent Latch Classifier (`D1`–`D14`)
- Classifies sequential cells relative to traced scan spines:
  - **`D1` / `D3` / `D8`:** Master & parallel/downstream shadow register relationships (flagging shadow update clock mismatch **`D8`**).
  - **`D2` / `D9`:** Remote / copy elements mirroring a scan cell (`D9` if QN inverted).
  - **`D4` / `D10` / `D12`:** Extra inline non-muxed elements (**`D4`**), clock-data shorted cells (**`D10`**), and load-to-capture disturbed scan cells (**`D12`**).
  - **`D6` / `D11`:** Detects transparent `DLAT` cells (`D6`) and flags missing `seq_transparent` capture procedure (`D11`).

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- Scan chains & segments: `add_scan_chains`, `delete_scan_chains`, `report_scan_chains`, `add_scan_segments`, `delete_scan_segments`, `report_scan_segments`, `set_scan_chain_order`, `get_scan_chain_order`
- Trace & analysis: `analyze_scan_chains`, `verify_scan_chains`, `report_shadow_cells`, `report_transparent_latches` (plus automatic `"T"` & `"D"` execution inside `check_design_rules`!).

---

## 5. Planned Verification (`tests/test_phase38_trace.py`)

1. **Clean Chain & Scan Segment Trace:** Verify full `SO -> SI` sensitized tracing on multi-flop scan chains and pre-inserted `ScanSegmentSpec` segments, accurate `traced_gate_ids` order, inversion parity (`T8` clean), and `ScanElement` tagging.
2. **Broken Path, Blocked Clock Gater (`T3`) & `T1`–`T10` Diagnostics (`M048`):** Inject blocked clock-gater (`ICG` enable=0 -> `T3` + non-empty `cone_gate_ids`), `se=0` blocked `MUX` (`T5`), controlling `0` `AND` blockage (`T3`), broken net (`T1`), constant `SO` (`T2`), wrong length (`T7`), and async reset assertion (`T6`); assert exact rule IDs and cone traces.
3. **Shadow, Copy, Extra & Transparent Latch (`D1`–`D11`) & Tcl Suite:** Verify `report_shadow_cells`, `report_transparent_latches`, `analyze_scan_chains`, `verify_scan_chains`, `report_scan_chains`, and full `python -m unittest discover -s tests -v`.
