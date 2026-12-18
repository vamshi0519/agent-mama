# Phase 36 Implementation Plan — Static Learning & Implication / Blocked-Cone Analyzer

- **Phase:** Phase 36 (Stage F Part 2)
- **Milestone Covered:** [`M046`](../milestones/M046_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_36_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_36_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 36 delivers `agent_mama/dft/learning.py` (`Layer 2`), implementing Tessent Ch. 3 static circuit learning directly over the flattened primitive netlist (`FlatModel` from Phase 35): equivalence hashing, direct & contrapositive implication extraction, forbidden-value discovery on reconvergent structures, dominance analysis, and pre-classification of constant, tied, constrained (`CT0`/`CT1`/`add_tied_signals`/`add_cell_constraints`), and blocked/unobservable subcircuits prior to DRC and ATPG (**Milestone `M046`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/learning.py` | **Create** | `LearningOptions`, `ImplicationEdge`, `EquivalenceClass`, `GateLearnInfo`, `LearningResult`, `StaticLearningEngine`, `run_static_learning` with constant propagation, equivalence CSE, direct+contrapositive implication BFS, forbidden-value contradiction detection, dominator calculation, blocked-cone analysis, and `set_learn_report` formatting |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 36 learning dataclasses, engine, and helper functions |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.learning_engine` & constraint stores (`input_constraints`, `cell_constraints`, `tied_signals`), add switch schemas, and bind `add_input_constraints`, `delete_input_constraints`, `report_input_constraints`, `add_cell_constraints`, `delete_cell_constraints`, `report_cell_constraints`, `add_tied_signals`, `delete_tied_signals`, `report_tied_signals`, `set_static_learning`, `get_static_learning`, `set_learn_report`, `report_learning` |
| `tests/test_phase36_learning.py` | **Create** | Constant/tied/`CT0`/`CT1` propagation, equivalence + inverse-equivalence classes, contrapositive implications, forbidden-value reconvergence (`AND(a, !a)`), dominance, blocked-cone isolation (`M046`), and Tcl shell workflow suite |

---

## 3. Architecture & Technical Design (`Layer 2`: `learning.py`)

### 3.1 Dependency & Layer Boundaries
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), and Layer 1 (`agent_mama.core.models`: `FlatModel`, `FlatGate`, `GateType`, `SEQUENTIAL_GATE_TYPES`). Zero imports from sibling Layer 2 (`atpg`, `sim`) or Layer 3 (`shell`, `agents`, `ui`).

### 3.2 Data Models
- `ImplicationEdge(source_gate, source_val, target_gate, target_val, kind="direct")` (`direct` | `contrapositive` | `backward`)
- `EquivalenceClass(class_id, root_gate, members)` (`members` as `tuple[tuple[int, bool], ...]` capturing direct and `INV`-complemented equivalence)
- `GateLearnInfo(gate_id, constant_val=None, is_tied=False, is_constrained=False, is_forbidden_0=False, is_forbidden_1=False, is_blocked=False, blocked_reason=None, dominators=())`
- `LearningOptions(enabled=True, max_depth=16, discover_equivalence=True, discover_implications=True, discover_dominance=True, report_flags=frozenset({"all"}))`
- `LearningResult`: aggregates `constant_gates`, `tied_signals`, `input_constraints`, `cell_constraints`, `equivalence_classes`, `implications`, `forbidden_values`, `dominators`, `constrained_cones`, `forbidden_cones`, `blocked_cones`, `gate_info`, and `format_report()`.

### 3.3 Six-Stage Static Learning Algorithm (`StaticLearningEngine`)
1. **Structural Tie & Constraint Seeding + Fixed-Point 4-Value Propagation:** Seeds `TIE0`/`TIE1`, `add_tied_signals`, `CT0`/`CT1` (`add_input_constraints`), and `add_cell_constraints`; iterates forward 4-value gate simulation & single-output constant propagation to fixed point, separating `tied_signals` vs `constrained_cones`.
2. **Equivalence & Complement-Equivalence Hashing:** Collapses `BUF`, double `INV`, constant-fed gates (`AND(x, 1) == x`), and duplicate `(gate_type, canonical_fanins)` nodes into `EquivalenceClass` groups.
3. **Bounded Direct & Contrapositive Implications + Forbidden Values:** Probes `g = 0` and `g = 1` per node using forward evaluation + backward unique justification (`AND=1`, `OR=0`, `INV`, single-noncontrolling backward inference); collects `(g=v -> h=w)` and its **contrapositive** `(h=!w -> g=!v)`; detects contradictions (`h=0` & `h=1` simultaneously) as **forbidden values**, forcing `g = !v`.
4. **Structural Dominator Discovery:** Backward intersection over combinational DAG from observable endpoints (`PO`, `DFF` D-pins) to record `dominators[gid]`.
5. **Blocked / Unobservable Cone Classifier:** Identifies unobservable fanin branches blocked by controlling side values (`AND`/`NAND` with fixed `0`, `OR`/`NOR` with fixed `1`, `MUX` with constant `sel` blocking the unselected branch, disabled `TSD` with `oe=0`), propagating backward unobservability cleanly into `blocked_cones`.
6. **Filtered Reporting (`set_learn_report`):** Supports `all`, `none`, `equivalence`, `implications`, `forbidden_values`, `dominance`, `blocked_gates`, `constrained_gates`, and `logic_behavior`.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- **Constraints & Ties:** `add_input_constraints`, `delete_input_constraints`, `report_input_constraints`, `add_cell_constraints`, `delete_cell_constraints`, `report_cell_constraints`, `add_tied_signals` (`SETUP>`), `delete_tied_signals`, `report_tied_signals`
- **Learning Controls & Reports:** `set_static_learning`, `get_static_learning`, `set_learn_report`, `report_learning` (plus automatic static learning pass when `create_flat_model` runs and `enabled=True`).

---

## 5. Planned Verification (`tests/test_phase36_learning.py`)

1. **Constant, Tied & `CT0`/`CT1` Constrained Propagation:** Verify `add_tied_signals` and `CT0`/`CT1` propagate through multi-level `AND`/`OR`/`MUX`/`BUF` logic into `tied_signals`, `constant_gates`, and `constrained_cones`.
2. **Equivalence, Contrapositive Implications & Forbidden Values:** Verify `BUF`/`INV` & CSE equivalence classes, reconvergent `AND(a, !a)` forbidden `1` -> forced `0`, and `a = 1 -> z = 1` generating contrapositive `z = 0 -> a = 0`.
3. **Dominance & Blocked-Cone Pre-Classification (`M046`):** Verify `MUX` deselected data branch & controlling `AND(0, x)` upstream cones classify into `blocked_cones`, strict dominator sets match topology, and Tcl shell commands (`add_tied_signals`, `add_input_constraints`, `set_static_learning`, `set_learn_report`, `report_learning`) work end-to-end with `python -m unittest discover -s tests -v`.
