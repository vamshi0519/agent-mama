# Phase 82 Implementation Plan: End-to-End Golden Regression & Cross-Project Stress Suite

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 82 — End-to-End Golden Regression & Cross-Project Stress Suite
> **Milestones Covered:** `M104`
> **Status:** Completed (Verified against Phase 82 & M104 test suite)
> **Primary Modules:** `tests/test_phase82_golden_regression.py` (temporary/synthetic parameterized test fixtures, strictly isolated inside `tests/` — zero app hardcoding)

---

## 1. Goal & Scope

Execute a comprehensive, parameterized **end-to-end golden regression & cross-project stress test suite** inside `tests/test_phase82_golden_regression.py` covering every unseen design archetype, fault model, format round-trip, SDF timing edge case, and Visualizer/Multi-Agent fault-injection recovery path (**Milestone M104**):

1. **Matrix Row 1 — Pure Combinational & Single-Clock Sequential RTL (Native Synthesis):**
   - Generate ephemeral pure-combinational and single-clock RTL `.v` + Liberty `.lib` fixtures in `TemporaryDirectory`.
   - Drive `MultiAgentOrchestrator.run_autonomous_flow` through `run_synthesis` -> authored `constraints.do`/`.testproc`/`.dft_spec` -> ATPG (`create_patterns`) -> **Parallel + Serial** simulation with 0 mismatches.
2. **Matrix Row 2 — Multi-Clock & Mixed Rising/Falling Edge with Lockup Latches:**
   - Unseen netlist spanning multiple asynchronous/synchronous clocks + mixed `posedge`/`negedge` flip-flops.
   - Verify `insert_test_logic -lockup_cell_type latch` inserts lockup latches, `verify_scan_chains -simulate_shift` passes without hold races, and ATPG + Parallel/Serial simulations pass.
3. **Matrix Row 3 — ICG Clock-Gated & Internally Generated Async-Reset Designs:**
   - Unseen netlist combining `ICGX1` clock gating (`test_en`) and gated/internally generated async resets (`set_reset_gating -enable on`).
   - Verify `DesignSynthAgent`, `DrcResolverAgent`, and `insert_test_logic` hook ICG test-enable and mux reset cleanly, yielding clean DRC (`errors=0`) and passing Parallel + Serial simulations.
4. **Matrix Row 4 — Bidirectional / Tri-State Bus Designs:**
   - Unseen design featuring `inout` ports and tri-state buffer (`TSD`) enable logic (`add_dft_signals` / bidirectional contention avoidance).
   - Verify DRC clean, scan insertion, ATPG, and Parallel + Serial simulations pass cleanly.
5. **Matrix Row 5 — Pre-Existing Scan Segments + Non-Scan Sequential Depth:**
   - Unseen design containing a pre-stitched scan segment (`add_scan_segments`) alongside un-scanned `DFF` depth elements.
   - Verify preserved segment + stitched chains + sequential ATPG patterns + Parallel/Serial simulations pass.
6. **Matrix Row 6 — Stuck-At + Transition (`LOC` & `LOS`) + SDC False/Multicycle Paths:**
   - Execute `set_fault_type stuck` and `set_fault_type transition` (covering both **LOC** broadside and **LOS** launch-on-shift capture procedures) with `read_sdc` declaring `set_false_path` / `set_multicycle_path`, confirming false/multicycle fault exclusion & pattern generation succeed cleanly.
7. **Matrix Row 7 — STIL / WGL Round-Trip & SDF Hold-Race Detection:**
   - Export generated patterns via `write_patterns -stil` and `write_patterns -wgl`, re-import via `read_patterns -stil` and `read_patterns -wgl` into a clean runtime, verifying exact pattern/PI/PO parity.
   - Load an SDF back-annotation file (`read_sdf`) with tight interconnect/hold timing onto a scan chain and verify `run_testbench_simulations -sdf` detects hold-race / timing violations cleanly in `SimulationResult.timing_violations` and `MonitorReport`.
8. **Matrix Row 8 — Intentional DRC / Mismatch Fault Injection for Visualizer & Agent Recovery:**
   - Inject a missing clock/reset DRC violation (`C` family) and verify `DrcResolverAgent` repairs it cleanly AND `VisualizerServer` (`analyze_drc_violation` cone + callout box + HDL cross-probe) renders accurately.
   - Inject a functional mismatch / netlist swap during testbench simulation and verify `AtpgSimAgent` + `analyze_simulation_mismatches` / `diagnose_failures` + `jump_waveform_mismatch` localize the suspect and cross-probe cleanly to Schematic Viewer.

> **Strict Separation Guarantee:** All synthetic designs, SDF fixtures, and injected faults live solely inside ephemeral `tempfile.TemporaryDirectory()` scopes inside `tests/test_phase82_golden_regression.py` and are never embedded anywhere inside `agent_mama/` packages.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Author Parameterized Matrix Helpers (`tests/test_phase82_golden_regression.py`)
1. Create self-contained Liberty cell library generator (covering `INV`, `BUF`, `AND2`, `OR2`, `XOR2`, `MUX2`, `ICG`, `TSD`, `DLAT`, `DFFR`, `SDFFR`, falling-edge `DFFN`) inside `tests/test_phase82_golden_regression.py`.
2. Build synthetic unseen design builders in `TemporaryDirectory` for each of the 8 matrix scenarios.

### Step 2: Implement Matrix Tests 1–5 (Combinational/Seq RTL, Multi-Clock/Lockup, ICG/Reset-Gating, Bidi/Tristate, Pre-Existing Segment + Non-Scan)
1. Verify each design family runs through autonomous or deterministic Tessent DRC -> Scan Insertion (`verify_scan_chains -simulate_shift`) -> ATPG -> Parallel + Serial simulation cleanly (`0` mismatches).

### Step 3: Implement Matrix Tests 6–8 (Transition LOC/LOS + SDC, STIL/WGL Round-Trip + SDF Hold-Race, Injected DRC & Mismatch Visualizer/Agent Recovery)
1. Verify `STIL` and `WGL` export/import bit-exact round-trip parity.
2. Verify `Transition` (`LOC` + `LOS`) pattern generation with `SDC` false/multicycle paths and `SDF` hold-race detection (`timing_violations > 0` on hold-starved SDF vs passing normal SDF).
3. Verify intentional DRC & simulation mismatch injection recovers via `DrcResolverAgent` / localizes cleanly via `AtpgSimAgent` + `VisualizerServer` (`M101`/`M102` cross-probes).

### Step 4: Full Verification Gate (**Milestone M104**)
1. Run `python -m unittest discover -s tests -p "test_phase82*.py" -v` and confirm 100% pass.
2. Run the full repository test suite (`python -m unittest discover -s tests`) confirming **100% pass rate across all unit, integration, STIL/WGL round-trip, and parallel + serial + SDF simulation tests**.

---

## 3. Target Files
- `tests/test_phase82_golden_regression.py` (new — 8-scenario end-to-end golden regression & cross-project stress matrix)
