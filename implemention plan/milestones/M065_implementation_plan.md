# Milestone M065 Implementation Plan: Fault List Generation, Collapsing & External Fault Files

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M065`
> **Phase Link:** Phase 51 — Fault List Generator, Equivalence Collapsing & `add_nofaults`
> **Status:** Completed (Verified `tests/test_phase51_fault_manager.py`, full suite 192/192 OK)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M065:** Fault counts and collapsed fault equivalence classes match structural collapsing theory and support external fault files.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M065-1` | Full vs. collapsed `stuck` fault counts on gate primitives (`INV`, `BUF`, `AND2`, `OR2`, `NAND2`, `NOR2`, `XOR2`) | Full generates `2*(num_inputs + 1)` faults per multi-input gate; collapsed reduces `AND2` `6->4`, `NAND2` `6->4`, `OR2` `6->4`, `NOR2` `6->4`, `INV` `4->2`, `BUF` `4->2`, with `sum(equivalent_count) == full_count` |
| `M065-2` | Multi-model support (`set_fault_type`) | `stuck` (`SA0`/`SA1`), `transition` (`STR`/`STF`), `toggle` (`TOGGLE`), and `iddq` (`IDDQ`) generate accurate `Fault` records |
| `M065-3` | `add_nofaults`, `delete_nofaults`, `report_nofaults`, `set_fault_sampling` | Excludes targeted module/instance/pin sites (and `-stuck 0|1`), restores cleanly on delete, and samples deterministically via `-percentage`/`-seed` |
| `M065-4` | Static learning pre-classification (`TI`, `BL`, `UU`) | Constant/tied gates pre-classify unexcitable faults as `TI`, blocked cones from learning as `BL`, and floating combinational gates as `UU` |
| `M065-5` | External `.faults` / `.faults.gz` round-trip & diff | `write_faults` and `read_faults` round-trip fault IDs, types, classes, weights (`equivalent_count`), and `compare_fault_lists` reports diffs accurately |

---

## 3. Target Files
- `agent_mama/atpg/fault_manager.py` — Fault generation, structural equivalence collapsing, exclusions, sampling, static pre-classification, and `.faults`/`.faults.gz` I/O
- `agent_mama/atpg/__init__.py` — Layer-clean exports
- `agent_mama/shell/dispatcher.py` & `agent_mama/shell/collections.py` — `patterns -scan` fault shell commands & `get_faults` collection queries
- `tests/test_phase51_fault_manager.py` — Dedicated `M065` test suite
