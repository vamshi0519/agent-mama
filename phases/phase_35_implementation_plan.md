# Phase 35 Implementation Plan — Design Flattener (`create_flat_model`)

- **Phase:** Phase 35 (Stage F Part 1)
- **Milestone Covered:** [`M045`](../milestones/M045_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_35_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_35_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 35 launches **Stage F (Model Flattening, Learning Engine & Full 23-Family DRC Engine)** by delivering `agent_mama/dft/flattener.py` (`Layer 2`). It flattens arbitrary hierarchical gate-level netlists (`DesignIR`) together with `CellLibraryRegistry` / `lower_cell` models into dense deterministic `FlatModel` simulation primitives (`PI`, `PO`, `DFF`, `DLAT`, `AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `TSD`, `BUS`, `ZHOLD`, `TIE0`, `TIE1`, `TIEX`, `RAM`), maintains bidirectional gate <-> hierarchical `Instance`/`Pin` mapping across `design` vs `primitive` gate levels (`set_gate_level`), and evaluates all **`FN1`–`FN10`**, **`FP1`–`FP14`**, and **`FG1`–`FG9`** flattening DRC rules (**Milestone `M045`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/flattener.py` | **Create** | `FlatteningOptions`, `FlatteningDiagnostic`, `FlatteningResult`, `DesignFlattener`, `create_flat_model` with recursive hierarchy unrolling, bus bit-blasting, library-cell primitive lowering, bidirectional hier/pin mapping, fanout/topo computation, and `FN`/`FP`/`FG` rule detection |
| `agent_mama/dft/__init__.py` | **Modify** | Export `FlatteningOptions`, `FlatteningDiagnostic`, `FlatteningResult`, `DesignFlattener`, `create_flat_model` from `agent_mama.dft` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.flattener` / options, add switch schemas and bind `create_flat_model`, `delete_flat_model`, `set_gate_level`, `set_flat_model_options`, `get_flat_model_options` (plus SDC cone auto-refresh & enhanced `report_flat_model`) |
| `tests/test_phase35_flattener.py` | **Create** | Deep multi-level hierarchy unrolling, `PI`..`RAM` & `lower_cell` lowering, `set_gate_level {design \| primitive}`, `FN`/`FP`/`FG` rule matrix (`M045`), bidirectional hier/gate cross-probing, and Tcl command suite |

---

## 3. Architecture & Technical Design (`Layer 2`: `flattener.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: may import Python stdlib, Layer 0 (`agent_mama.errors.FlatteningError`, `SourceSpan`, `DrcViolationError`), and Layer 1 (`agent_mama.core`: `DesignIR`, `ModuleDef`, `Instance`, `Net`, `Port`, `BitRef`, `PinDirection`, `CellLibraryRegistry`, `CellDef`, `CellRole`, `CellSubGraph`, `lower_cell`, `FlatGate`, `FlatModel`, `GateType`).
- **Zero** imports from sibling Layer 2 (`atpg`, `sim`) or Layer 3 (`shell`, `agents`, `ui`).

### 3.2 Hierarchical Unrolling, Bit-Blasting & Lowering
- **`FlatteningOptions`:** `gate_level="primitive"` (`"primitive"` | `"design"`), `context_no_rtl=False`, `blackbox_modules=()`, `max_gate_warning_threshold=500000`, `max_fanin_decomposition=32`, `allow_dangling_inputs=True`, `strict_errors=False`.
- **Two-Pass Deterministic Flattening:**
  1. Instantiate `PI` (`INPUT`/`INOUT`) and `PO` (`OUTPUT`/`INOUT`) top ports (checking `FG2`, `FG3`, `FG9`), constant `TIE0`/`TIE1`/`TIEX` rails.
  2. DFS hierarchy unrolling (`top_module` -> child modules) resolving every scalar/bus net bit deterministically, checking `FN1` (unresolved module), `FN2` (port width mismatch), `FN3` (nonexistent port on connection), `FN6` (recursive instantiation cycle), `FN7` (parameter width/type), `FN8` (blackbox directionless port), `FN9` (bus bit index out of range), `FN10` (inout conflict), `FG4` (empty module), `FG8` (mixed RTL in `-no_rtl` mode), `FP14` (behavioral constructs inside gate netlist).
  3. Leaf instance expansion:
     - Uses direct built-in primitive mapping (`AND`, `OR`, `NAND`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `MUX`, `DFF`, `DLAT`, `TSD`, `BUS`, `ZHOLD`, `TIE0/1/X`, `RAM`) OR Liberty/`.tcelllib` decomposition via `lower_cell(cell_def)` (`primitive` mode) vs macro-level cell gate (`design` mode).
     - Enforces `FP1`–`FP13` (missing lowering, missing clock/scan/enable/latch pins, tie/ICG/lockup/direction mismatches, duplicate primitive ID).
     - Detects multiple non-tri-state drivers on the same scalar net (`FN4`) and resolves `TSD` multi-drivers by auto-inserting `BUS` + `ZHOLD` contention primitive nodes cleanly!
  4. Resolve backward net references across hierarchical fanouts, run `flat_model.rebuild_fanouts()`, run `flat_model.compute_topo_order()`, check `FG1` (`no sequential elements`), `FG5` (`gate count threshold`), `FG6` (`constant-only`), `FG7` (`floating PO`), `FN5` (`dangling cell inputs`), and populate bidirectional maps:
     - `flat_model.hier_to_gate_id` (`hier_instance` & `hier_pin` -> `gate_id`)
     - `FlatteningResult.gate_to_hier_path` (`gate_id` -> `(hier_instance, hier_pin)`).

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- `create_flat_model [-gate_level {design|primitive}] [-no_rtl] [-strict] [-ignore_errors]`
- `delete_flat_model`
- `set_gate_level {design | primitive}`
- `set_flat_model_options [-gate_level ...] [-max_gates ...] [-strict ...]`
- `get_flat_model_options`
- Enhanced `report_flat_model` & automatic `sdc.map_to_flat_model(flat_model)` refresh after flattening.

---

## 5. Planned Verification (`tests/test_phase35_flattener.py`)

1. **Multi-Level Unrolling, Lowering & Gate Levels:** Flatten a 3-level gate design mixing Liberty/`SDFF`/`ICG`/`DLAT`/`RAM`/`TSD` multi-driver bus + combinational sub-modules under both `set_gate_level primitive` and `set_gate_level design`; verify deterministic gate IDs, exact topological levels, and bidirectional `hier_to_gate_id` <-> `gate_to_hier_path` fidelity.
2. **`FN` / `FP` / `FG` Flattening DRC Matrix (`M045`):** Construct targeted defective designs triggering `FN1`–`FN6`, `FN8`–`FN9`, `FP1`–`FP3`, `FP6`, `FP12`, `FG1`–`FG4`, `FG7`–`FG8`; assert exact rule IDs, severities, source spans, and `FlatteningError` gating.
3. **Tessent Shell Tcl Integration & Full Suite:** Execute `read_liberty` -> `read_verilog` -> `set_current_design` -> `set_gate_level primitive` -> `create_flat_model` -> `report_flat_model` -> `write_flat_model` / `read_flat_model` -> `delete_flat_model`, check DAG Layer 2 boundary via `test_phase01_architecture`, and run full `python -m unittest discover -s tests -v`.
