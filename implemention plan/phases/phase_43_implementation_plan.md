# Phase 43 Implementation Plan — Combinational/Sequential Loop Analysis & Breaking (`report_loops`)

- **Phase:** Phase 43 (Stage G Part 1)
- **Milestone Covered:** [`M055`](../milestones/M055_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_43_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_43_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 43 initiates **Stage G (Testability Fixes & Multi-Mode Scan Insertion Engine)** by creating `agent_mama/dft/testability_fixer.py` (`Layer 2`). It performs Tarjan Strongly Connected Component (SCC) analysis and bounded elementary cycle enumeration across flattened circuits (`FlatModel`), detects both **combinational loops** (`E3` / `T15`) and **sequential feedback paths**, selects optimal feedback-cut vertices, and inserts non-intrusive **test-mode bypass multiplexers (`GEN_MUX2` / `MUX`)** back into `DesignIR` so combinational loops break cleanly under test mode (`Milestone M055`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/testability_fixer.py` | **Create** | `LoopHandlingMode`, `CircuitLoopSpec`, `LoopAnalysisReport`, `LoopFixResult`, `TestabilityOptions`, `LoopAnalyzer`, `TestabilityFixer`, `analyze_circuit_loops`, `break_combinational_loops` |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 43 loop analysis & testability-fixing APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Instantiate `self.testability_fixer = TestabilityFixer(...)`; bind `report_loops`, `report_feedback_paths`, `write_loops`, `set_loop_handling`, `add_loop_breakers`, `delete_loop_breakers`, and initial `insert_test_logic` (`-scan off` / testability hook advancing `ANALYSIS -> INSERTION` cleanly) |
| `tests/test_phase43_loops.py` | **Create** | Verify Tarjan SCC combinational loop enumeration, sequential feedback path reporting, `set_loop_handling` policies (`auto`, `ignore`, `manual`, `error`), `add_loop_breakers`, `write_loops`, automatic test-mux loop breaking in `DesignIR` + post-fix DRC `E3` clearance, and KB context/mode enforcement (`M055`) |

---

## 3. Architecture & Technical Design (`Layer 2`: `testability_fixer.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), Layer 1 (`models`: `BitRef`, `CellRole`, `DesignIR`, `FlatGate`, `FlatModel`, `GateType`, `Instance`, `ModuleDef`, `Net`, `PinDirection`, `Port`; `library_parser`: `CellLibraryRegistry`), and sibling Layer 2 (`drc_engine`, `drc_rules_extended`, `flattener`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Tarjan SCC & Bounded Elementary Cycle Enumeration (`LoopAnalyzer`)
1. **Combinational Graph (`GateType not in {DFF, DLAT, RAM, PI, PO, TIE0, TIE1, TIEX}`):**
   - Runs Tarjan SCC (`O(V + E)`) over combinational primitives and bounded Johnson-style cycle extraction (`max_cycles` default 256) within each non-trivial SCC (`len(comp) > 1` or self-loop).
   - Classifies each cycle into `CircuitLoopSpec(kind="combinational", gate_ids=..., gate_names=..., hier_instances=...)`.
2. **Sequential Feedback Paths (`GateType in {DFF, DLAT}`):**
   - When `include_sequential=True` (for `report_feedback_paths` / `report_loops -sequential` / `-all`), traverses `Seq -> Comb* -> Seq` edges using Tarjan SCC + bounded DFS to extract sequential feedback loops (`seq -> ... -> seq`).
3. **Optimal Feedback-Cut Selection:**
   - Scores gates in each combinational SCC to pick a deterministic `suggested_break_gate_id`, resolving back to its owning hierarchical `(module, instance, out_pin, net_name)` in `DesignIR` (`Net` + downstream fanout connection) so MUX insertion touches the minimal net cut without breaking functional wiring in `test_en == 0`.

### 3.3 Automated Test-Mux Loop Breaking (`TestabilityFixer`)
- **Handling Modes (`set_loop_handling`):**
  - `"auto"` (default): automatically breaks all detected combinational loops (and user `add_loop_breakers` pins) during testability insertion (`insert_test_logic` / `break_combinational_loops`).
  - `"manual"`: breaks only pins explicitly declared via `add_loop_breakers`.
  - `"ignore"`: records loops for reporting without inserting breakers or raising errors.
  - `"error"`: raises `DrcViolationError` if any unbroken combinational loop remains.
- **Hierarchy-Safe `DesignIR` MUX Insertion:**
  - Resolves a loop-breaking MUX cell from `CellLibraryRegistry.get_dft_cell("mux2")` (`GEN_MUX2` / fallback canonical `MUX` primitive) and control tie (`TIE0` / `GEN_TIE0`) + control input port (`test_en`, propagated cleanly to top-level `DesignIR` port if inserted in a submodule).
  - For each target net `(mod, drv_inst, net_name)`:
    1. Splits net `net_name` -> allocates fresh intermediate net `ts_loop_brk_<n>_n` preserving the original driver's output on `net_name`.
    2. Inserts MUX instance `ts_loop_mux_<n>`: `A` (`d0`, functional path = `net_name`), `B` (`d1`, test bypass = `ts_tie0`), `S` (`sel` = `test_en`), `Y` (output = `ts_loop_brk_<n>_n`).
    3. Rewires downstream loop sink instances inside `mod` (leaving unrelated functional branches intact or routing clean feedback input) from `net_name` onto `ts_loop_brk_<n>_n`!
    4. Re-computes flattened model (`DesignFlattener`) and verifies with `test_en=1` (via `tied_signals` / `LearningResult` / `evaluate_e_rules`) that `E3` / sensitized loops reduce to **0 active cycles** while preserving exact functional equivalence when `test_en=0`!

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `report_loops` (`ctx=['*']`, `modes=['analysis', 'insertion']`): flags `-combinational`, `-sequential`, `-all`, `-max_loops`.
- `report_feedback_paths` (`ctx=['dft -scan', 'dft']`, `modes=['setup', 'analysis', 'insertion']`): flags `-max_paths`, `<instance>`.
- `write_loops` (`ctx=['dft -scan', 'dft']`, `modes=['setup', 'analysis', 'insertion']`): writes loop analysis + suggested `add_loop_breakers` Tcl commands to `<output_file> [-replace]`.
- `set_loop_handling` (`ctx=['*']`, `modes=['setup', 'analysis']`): `<mode>` (`auto`, `manual`, `ignore`, `error`) + optional `-control_signal`.
- `add_loop_breakers` & `delete_loop_breakers` (`ctx=['dft -scan', 'dft']`, `modes=['setup', 'analysis', 'insertion']`).
- `insert_test_logic` (`ctx=['dft -scan', 'dft']`, `modes=['analysis', 'insertion']`): executes testability fixes (`TestabilityFixer.apply_loop_fixes`), re-flattens `session.flat_model`, transitions `ANALYSIS -> INSERTION` when in `ANALYSIS>`, and updates TSDB/session state cleanly for Phases 44–50!

---

## 5. Planned Verification (`tests/test_phase43_loops.py`)

1. **Combinational SCC & Sequential Cycle Detection (`LoopAnalyzer`):**
   - Multi-gate combinational cycles (including 2-gate and 3-gate nested SCCs + self-loops) plus sequential state-feedback loops; verify exact gate tuples, `report_loops` (`-combinational`, `-sequential`, `-all`), `report_feedback_paths`, and `write_loops` file output.
2. **Test-Mux Loop Breaking in `DesignIR` & Post-Fix Verification (`M055`):**
   - Flatten a Liberty-cell netlist containing a genuine `GEN_AND2 -> GEN_INV -> GEN_AND2` combinational loop, confirm `evaluate_e_rules` flags `E3` before insertion, run `insert_test_logic -scan off` (`ANALYSIS> -> INSERTION>`), confirm `GEN_MUX2` (`ts_loop_mux_*`) + `test_en` port are stitched into `DesignIR`, re-flatten, confirm with `test_en=1` that **all combinational loops break (`report_loops` broken=True / `E3` cleared)** and verify functional `test_en=0` loop restoration.
3. **Policies, Manual Breakers, Mode Guardrails & Regression:**
   - Test `set_loop_handling` (`ignore`, `manual`, `error`), `add_loop_breakers` / `delete_loop_breakers`, KB mode checks (`report_loops` blocked in `SETUP>`, `set_loop_handling` blocked in `INSERTION>`), and full `python -m unittest discover -s tests -v`.
