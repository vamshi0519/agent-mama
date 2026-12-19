# Phase 51 Implementation Plan: Fault List Generator, Equivalence Collapsing & `add_nofaults`

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 51 — Fault List Generator, Equivalence Collapsing & `add_nofaults`
> **Milestones Covered:** `M065`
> **Status:** Completed (Verified `tests/test_phase51_fault_manager.py`, full suite 192/192 OK)
> **Primary Modules:** `agent_mama/atpg/fault_manager.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`, `agent_mama/shell/collections.py`

---

## 1. Goal & Scope

Implement Stage H's fault population, structural collapsing, exclusion, pre-classification, and external fault-list I/O engine under `agent_mama/atpg/` (**Milestone M065**):
1. Enumerate full pin-level fault sites across `FlatModel` (`SA0`/`SA1` for `stuck`, `STR`/`STF` for `transition`, `TOGGLE` for `toggle`, and `IDDQ` for `iddq`).
2. Apply structural fault equivalence collapsing (`set_fault_mode {full | collapsed}`) preserving exact representative weights (`equivalent_count`) such that `sum(f.equivalent_count)` equals the uncollapsed total.
3. Enforce `add_nofaults` / `delete_nofaults` / `report_nofaults` exclusions (pin, instance, module, and polarity-specific), deterministic `set_fault_sampling`, and Phase 36 static learning untestable pre-classification (`TI`, `BL`, `UU`).
4. Support Tessent-compatible `.faults` / `.faults.gz` round-trip serialization (`read_faults`, `write_faults`, `compare_fault_lists`), `set_fault_status`, `report_fault_classes`, and `get_faults` collection queries in `patterns -scan`.

> **Layering Constraint:** `agent_mama/atpg/` is strictly Layer 2 (allowed to import Python stdlib, Layer 0 `errors`/`knowledge`, and Layer 1 `core` IR only; must NOT import `dft`, `sim`, `shell`, `agents`, or `ui`). Therefore, `FaultManager` accepts plain `FlatModel` plus optional `tied_gate_values: Mapping[int, str]` and `blocked_gate_ids: set[int]` extracted by `CommandDispatcher` or callers from `LearningResult`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Fault Models, Options & Pin-Site Enumeration (`agent_mama/atpg/fault_manager.py`)
1. Define configuration dataclasses:
   - `NofaultSpec` (`target: str`, `stuck_only: str | None = None` for `"0"`/`"1"`, `scope: str = "auto"`).
   - `FaultSamplingOptions` (`percentage: float = 100.0`, `seed: int = 1`, validated `0.0 < percentage <= 100.0`).
   - `FaultManagerOptions` (`fault_type: str = "stuck"`, `fault_mode: str = "collapsed"`, `sampling: FaultSamplingOptions`, `collapse_stem_branches: bool = True`).
   - `CollapseGroup` tracking representative `fault_id`, `equivalent_count`, and collapsed member `hier_pin`s for M065 verification/diagnostics.
   - `FaultListCompareResult` summarizing added, removed, and class-changed faults (`format_report()`).
2. Implement deterministic pin-site generator across `FlatModel.gates`:
   - Assign canonical `hier_pin` names (`gate.hier_pin`, `<hier_instance>/<pin>`, or `<gate.name>.out` / `.in{idx}`).
   - Output pins (`pin_index = -1`) and gate input pins (`pin_index = 0..k-1`, paired with driving net/gate) emit:
     - `stuck`: `(FaultType.SA0, FaultType.SA1)`
     - `transition`: `(FaultType.STR, FaultType.STF)`
     - `toggle`: `(FaultType.TOGGLE,)` (or `SA0`/`SA1` node activity option)
     - `iddq`: `(FaultType.IDDQ,)`

### Step 2: Structural Fault Equivalence Collapsing (`set_fault_mode`)
1. Implement `collapsed` mode structural equivalence grouping across gate primitives:
   - **Single-fanout wire equivalence:** When a driver `d` has a single fanout gate `u` (`len(d.fanouts) == 1`), its output fault and downstream input pin fault on `u` belong to the same wire fault class unless `u` is checked independently in `full` mode.
   - **Gate-level controlling-value equivalence (`stuck`):**
     - `BUF`: input `SA0` ≡ output `SA0`; input `SA1` ≡ output `SA1`
     - `INV`: input `SA0` ≡ output `SA1`; input `SA1` ≡ output `SA0`
     - `AND`: all inputs `SA0` ≡ output `SA0`
     - `NAND`: all inputs `SA0` ≡ output `SA1`
     - `OR`: all inputs `SA1` ≡ output `SA1`
     - `NOR`: all inputs `SA1` ≡ output `SA0`
   - **Transition (`STR`/`STF`) equivalence:** Apply polarity-preserving / inverting gate collapsing (`BUF`/`INV` exact `STR`<->`STR`/`STF` mapping; controlling slow transitions across single-input/`AND`/`OR`/`NAND`/`NOR` equivalence).
2. Union-Find / equivalence-class merger produces one representative `Fault` per collapsed class with `equivalent_count = len(group)` and stores collapsed `hier_pin` members in `CollapseGroup`. Verify invariant: `sum(f.equivalent_count for f in collapsed) == len(full_sites)`.

### Step 3: Exclusions (`add_nofaults`), Sampling & `TI`/`BL`/`UU` Pre-Classification
1. **Exclusions:** Filter out faults matching active `NofaultSpec` rules (matching `hier_pin`, `hier_instance`, `cell_name`, or prefix hierarchy match; respecting `-stuck 0|1` when provided). Record excluded count for reporting.
2. **Untestable Pre-Classification (from Phase 36 Learning / Topology):**
   - `TI` (`FaultClass.TI`): If a gate/pin has tied constant value `"0"` (`GateType.TIE0` or `tied_gate_values[gid] == "0"`), stuck-at-`0` / `STR` fault cannot be excited -> mark `TI`; if tied `"1"`, stuck-at-`1` / `STF` -> mark `TI`.
   - `BL` (`FaultClass.BL`): Faults whose `gate_id` is in `blocked_gate_ids` (no unblocked propagation cone to any PO/scan flop) -> mark `BL`.
   - `UU` (`FaultClass.UU`): Floating/unused combinational gates (`len(fanouts) == 0` on non-`PO`/non-`DFF`/non-`DLAT`/non-`RAM` gates with no observation endpoint) -> mark `UU`.
   - Respect priority order (`UU` / `TI` / `BL`) deterministically without overwriting already-set `TI`/`UU`.
3. **Fault Sampling:** When `sampling.percentage < 100.0`, apply seeded deterministic `random.Random(seed)` sampling over non-excluded active faults (preserving reproducible selection across runs).

### Step 4: `.faults` / `.faults.gz` I/O, Diffing & Layer Exports
1. Implement `write_faults` (supporting plain text `.faults` and gzip `.faults.gz` when filename ends with `.gz`, plus `-replace` guard), `read_faults` (parsing back into `list[Fault]` mapped to `FlatModel` gate/pin IDs when loaded, raising structured errors on unknown files/syntax), `set_fault_status`, `report_fault_classes`, and `compare_fault_lists`.
2. Export public fault-management symbols cleanly from `agent_mama/atpg/__init__.py`.

### Step 5: Dispatcher Handlers & Collections (`agent_mama/shell/dispatcher.py`, `agent_mama/shell/collections.py`)
1. Add explicit `COMMAND_SWITCH_SPECS` and handlers in `CommandDispatcher` for all KB fault setup/management commands in `patterns -scan`:
   - `set_fault_type` / `get_fault_type`
   - `set_fault_mode` / `get_fault_mode`
   - `add_nofaults` / `delete_nofaults` / `report_nofaults`
   - `set_fault_sampling` / `get_fault_sampling`
   - `create_faults` / `delete_faults`
   - `read_faults` / `write_faults`
   - `set_fault_status` / `report_fault_classes` / `compare_fault_lists`
   - `report_faults` / `get_faults` (register `"fault"` collection type in `CollectionManager` with `-filter` on `fault_class`, `fault_type`, `hier_pin`, `equivalent_count`).
2. Extract `tied_gate_values` and `blocked_gate_ids` from `self.last_learning_result` in `CommandDispatcher` before calling `FaultManager.create_faults(...)` so Layer 2 boundaries remain strictly isolated.

### Step 6: Verification (`tests/test_phase51_fault_manager.py`) & Regression
1. Test full vs. collapsed fault counts and theoretical collapsing formulas across `INV`, `BUF`, `AND2`, `OR2`, `NAND2`, `NOR2`, `XOR2`, and multi-level reconvergent fanout netlists (`M065`).
2. Test `transition` (`STR`/`STF`), `toggle`, and `iddq` generation modes.
3. Test `add_nofaults` (pin/instance/module + `-stuck 0|1`), `delete_nofaults`, `report_nofaults`, and deterministic `set_fault_sampling`.
4. Test Phase 36 static learning `TI`, `BL`, and `UU` pre-classification end-to-end in `TessentShellRuntime`.
5. Test `.faults` & `.faults.gz` `write_faults`/`read_faults`, `compare_fault_lists`, `set_fault_status`, `report_fault_classes`, and `get_faults` collections.
6. Run `python -m unittest discover -s tests -p "test_phase51*.py" -v` and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/fault_manager.py` (new)
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `agent_mama/shell/collections.py` (if adding `"fault"` collection query support)
- `tests/test_phase51_fault_manager.py` (new)
