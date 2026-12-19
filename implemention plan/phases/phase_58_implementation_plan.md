# Phase 58 Implementation Plan: Tessent Testability Reporting, `analyze_fault` & Sub-Class Analysis

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 58 — Tessent Testability Reporting, `analyze_fault` & Sub-Class Analysis
> **Milestones Covered:** `M072`, `M073`, `M074`
> **Status:** Completed
> **Primary Modules:** `agent_mama/atpg/fault_manager.py`, `agent_mama/atpg/analyzer.py`, `agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Complete **Stage H (ATPG Engine Core)** with Tessent-grade fault diagnostics, statistical testability reporting, and full Stage H regression validation (**Milestones M072, M073, M074**):
1. **Rich Tessent Statistics Reporting (`report_statistics` — Milestone M073):**
   - Implement `format_statistics_report(...)` in `agent_mama/atpg/fault_manager.py` (with `-Detailed_analysis [DI]` / sub-class hierarchy breakdown, `-Hierarchy`, `-Clock_domains`, and `-CSV` output modes) honoring exact Tessent coverage formulas (`Test Coverage`, `Fault Coverage`, `ATPG Effectiveness`, `DI` equivalence collapsing separation vs `DS`, `PT`/`PU` possible credit, and every sub-class: `DS`, `DI`, `DR`, `DF`, `PT`, `PU`, `AU`, `AU.PC`, `AU.CC`, `AU.TC`, `UC`, `UO`, `UU`, `TI`, `BL`, `RE`, `ND`).
   - Include `-Hierarchy` rollup (per-module fault statistics & coverage) and `-Clock_domains` breakdown (per scan clock domain / non-scan sequential attribution) plus clean RFC-4180 `-CSV` export for automation dashboards.
2. **Root-Cause Fault Analyzer (`analyze_fault <pin> -stuck {0|1}` / `-transition {rise|fall}` — Milestone M072):**
   - Build `analyze_fault_target(...)` / `FaultAnalysisReport` in `agent_mama/atpg/analyzer.py`:
     - Resolves the exact target `Fault` / `FlatGate` + pin (`pin_index`), computes SCOAP (`CC0`, `CC1`, `CO`), checks backward controllability fanin cones and forward observability fanout cones, identifies active blockers (`add_atpg_constraints` -> `AU.PC`, `add_cell_constraints` -> `AU.CC`, SDC exceptions -> `AU.TC`, tied constants -> `TI`, unused/unobserved float/fanout -> `UU`/`BL`, reconvergent conflicts -> `RE`, exhausted PODEM backtracks -> `UC`/`UO`), and emits a structured schematic cone trace (`Controllability Cone`, `Observability Cone`, `Blocking Constraints / Root Cause`, and `Actionable Fix Recommendation`)!
3. **Modular Shell Helper (`agent_mama/shell/commands_atpg_sim.py`) & Unified Reporting (`CommandDispatcher`):**
   - Extract/wire clean Stage H reporting & diagnostic helpers (`report_statistics`, `analyze_fault`, enhanced `report_faults`, `report_aborted_faults`, `identify_redundant_faults`, `report_fault_classes`) in `agent_mama/shell/commands_atpg_sim.py` invoked by `CommandDispatcher` (`agent_mama/shell/dispatcher.py`), keeping Layer 2 (`agent_mama/atpg/`) vs. Layer 3 (`agent_mama/shell/`) boundaries strictly compliant with `test_phase01_architecture.py`.
4. **Full Stage H Regression (`M074`):**
   - End-to-end Stage H regression suite exercising Stuck-At (Random + PODEM + Compaction + N-Detect), Transition Delay (LOC & LOS + HoldPI + SDC Masking), Partial-Scan Sequential (Non-Scan Flops + Transparent Latches + RAM Read/Write), `analyze_fault`, and `report_statistics` (`-Detailed_analysis`, `-Hierarchy`, `-Clock_domains`, `-CSV`).

> **Layering Constraint:** All Layer 2 analysis & statistics formatters (`fault_manager.py`, `analyzer.py`) depend strictly on Python stdlib, Layer 0 `errors`, Layer 1 `core`, and sibling `atpg` modules; `agent_mama/shell/commands_atpg_sim.py` is Layer 3.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Tessent `report_statistics` Formatter & Collapse Helpers (`agent_mama/atpg/fault_manager.py`)
1. Add `StatisticsReportOptions` & `format_statistics_report(faults, flat_model=..., *, detailed_analysis=False, detailed_di=False, hierarchy=False, clock_domains=False, csv_format=False, scan_modes=(), design_name="", possible_credit=0.5) -> str`:
   - Exact Tessent tabular `Statistics` block:
     - `fault_class` table showing every class count (`DS`, `DI`, `DR`, `DF`, `PT`, `PU`, `AU` with `AU.PC` / `AU.CC` / `AU.TC` sub-rows under `-Detailed_analysis`, `UC`, `UO`, `UU`, `TI`, `BL`, `RE`, `ND`), both **collapsed site count** and **uncollapsed/weighted fault count**!
     - Explicit `Test Coverage (%)`, `Fault Coverage (%)`, `ATPG Effectiveness (%)`, `Total Faults`, `Testable Faults`, `Detected Faults`, `Possible Credit`.
   - `-Hierarchy` section: aggregates fault counts and `Test_Cov(%)` per hierarchical instance scope (`<top>`, submodules from `f.hier_pin.rsplit("/", 1)[0]`).
   - `-Clock_domains` section: attributes faults to capture clock domains from `scan_modes` (`clock_domain`) and `design.attributes["clocks"]` / non-scan / combinational PO cones.
   - `-CSV` mode: clean comma-separated rows for automated ingestion (`Scope,Class,Sites,Weighted,Test_Cov_Pct,Fault_Cov_Pct,ATPG_Eff_Pct`).
2. Add `FaultManager.identify_collapsed_equivalent_subclasses(...)` helper optionally tracking collapsed representative `DS` vs equivalent-inferred `DI` counts when `-Detailed_analysis DI` is requested.

### Step 2: `analyze_fault` Root-Cause & Cone Diagnostic Engine (`agent_mama/atpg/analyzer.py`, `agent_mama/atpg/__init__.py`)
1. Define `FaultAnalysisReport` dataclass:
   - `hier_pin: str`, `fault_type: FaultType`, `fault_class: FaultClass`, `gate_id: int`, `pin_index: int`, `gate_type: str`
   - `cc0: int`, `cc1: int`, `co: int` (`SCOAP` controllability/observability metrics)
   - `root_cause_code: str` (`AU.PC`, `AU.CC`, `AU.TC`, `TI`, `BL`, `UU`, `RE`, `UC`, `UO`, `DS`, `ND`)
   - `explanation: str`, `recommendation: str`
   - `controllability_cone: tuple[str, ...]` (backward slice of gate pins/instances + fixed/blocked values)
   - `observability_cone: tuple[str, ...]` (forward slice to nearest `PO`/scan `DFF` + masked/blocking gates)
   - `blocking_constraints: tuple[str, ...]` (matching `add_atpg_constraints`, `add_cell_constraints`, `add_input_constraints`, `tied_signals`, or `MappedExceptionCone` IDs)
   - `format_report() -> str` rendering an actionable Tessent diagnostic view.
2. Implement `analyze_fault_target(...)`:
   - Inspects `FlatModel`, `Fault`, SCOAP metrics (`compute_scoap`), constrained gate values (`tied_pi_values`, `tied_gate_values`, `clock_off_states`), `atpg_constraints`, `cell_constraints`, `mapped_sdc_exceptions`, and runs a quick single-fault `_SingleFaultPodemSolver` / `_TransitionPodemSolver` probe (with unconstrained comparison) to distinguish:
     - `AU.PC` (`add_input_constraints` / `add_atpg_constraints` pin blocks excitation or side propagation)
     - `AU.CC` (`add_cell_constraints` internal instance blocks cone)
     - `AU.TC` (`false_path` / `multicycle_path` SDC exception masks endpoint strobe)
     - `TI` (`TIE0` / `TIE1` constant propagation fixes signal)
     - `BL` (static learning / blocked cone), `UU` (clock/unused pin / no path to PO/scan flop)
     - `RE` (unconstrained reconvergent unsatisfiability e.g. `a & ~a`)
     - `UC` / `UO` (PODEM abort limit exhausted before excitation vs. during `D`-propagation)
     - `DS` (testable & detected at `pat=#id`, showing cube justification summary)
3. Export `StatisticsReportOptions`, `format_statistics_report`, `FaultAnalysisReport`, and `analyze_fault_target` from `agent_mama/atpg/__init__.py`.

### Step 3: Modular Shell Facade & Dispatcher Wiring (`agent_mama/shell/commands_atpg_sim.py`, `agent_mama/shell/dispatcher.py`)
1. Create `agent_mama/shell/commands_atpg_sim.py` encapsulating the clean formatting/diagnostic glue for `report_statistics` and `analyze_fault` (and helper wrappers used by `CommandDispatcher`).
2. Wire in `CommandDispatcher`:
   - `report_statistics` (`-Detailed_analysis`, `-DI`, `-Hierarchy`, `-Clock_domains`, `-CSV`)
   - `analyze_fault` (`pin`, `-stuck {0|1}`, `-transition {rise|fall}`, `-abort_limit N`, `-cone`)
   - Ensure `report_faults` also accepts `-module <M>` / `-detail` switches cleanly matching KB specification.

### Step 4: Verification (`tests/test_phase58_reporting_and_stage_h.py`) & Stage H Full Regression
1. **`M072` — `analyze_fault` Diagnostic Accuracy:**
   - Construct scenarios covering `AU.PC` (`add_atpg_constraints`), `AU.CC` (`add_cell_constraints`), `AU.TC` (`read_sdc` false path), `TI` (`tied TIE0/1`), `BL`/`UU`, `RE` (reconvergent redundancy), `UC`/`UO` (tight abort limit), and `DS`: assert `analyze_fault <pin> -stuck {0|1}` and `-transition {rise|fall}` report the **exact sub-class root cause**, SCOAP numbers, constraint blocker ID, and schematic controllability/observability cones.
2. **`M073` — `report_statistics` Sub-Classes & Output Modes:**
   - Verify exact `DS`, `DI`, `PT`, `PU`, `AU.PC`, `AU.CC`, `AU.TC`, `UC`, `UO`, `UU`, `TI`, `BL`, `RE`, `ND` numbers and exact `Test Coverage`, `Fault Coverage`, and `ATPG Effectiveness` math across: default table, `-Detailed_analysis`, `-Detailed_analysis -DI`, `-Hierarchy`, `-Clock_domains`, and `-CSV` (parsed cleanly via Python `csv.DictReader`).
3. **`M074` — Full Stage H Regression:**
   - End-to-end Tcl regression script covering Stuck-At (`Random + PODEM + Compaction + N-Detect`), Transition (`LOC + LOS + SDC masking`), Partial-Scan Sequential (`DFF + DLAT + RAM`), `identify_redundant_faults`, `analyze_fault`, and `report_statistics`, followed by `test_phase01_architecture.py` and `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/fault_manager.py` (`StatisticsReportOptions`, `format_statistics_report`, `DI` breakdown)
- `agent_mama/atpg/analyzer.py` (new — `FaultAnalysisReport`, `analyze_fault_target`)
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py` (new)
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase58_reporting_and_stage_h.py` (new)
