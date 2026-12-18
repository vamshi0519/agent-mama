# Phase 47 Implementation Plan — FF-to-SDFF Replacement & Multi-Mode Chain Stitching (`insert_test_logic` Part 1)

- **Phase:** Phase 47 (Stage G Part 5)
- **Milestone Covered:** [`M059`](../milestones/M059_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_47_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_47_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 47 implements **FF-to-SDFF replacement and hierarchical multi-mode scan chain stitching (`ScanInserter`)** inside [`agent_mama/dft/scan_inserter.py`](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/dft/scan_inserter.py) (`Layer 2`). Invoked via `insert_test_logic` (`-scan on`), it converts non-scan flops to library `SDFF` equivalents, preserves `add_scan_segments` and `is_hard_module` blocks, bridges `SI -> Q -> SI -> SO` across hierarchical modules, inserts mode-select and shared-pin bypass `GEN_MUX2` logic across multiple modes, adds top-level `ts_si[]`/`ts_so[]` or `-si_connections`/`-so_connections` ports, and updates `session.scan_modes` for live chain tracing (`Milestone M059`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/scan_inserter.py` | **Modify** | Add `ScanInsertionResult`, `ScanInserter`, `_bridge_signal_across_hierarchy`, shared-SO/mode MUX helpers, and `insert_scan_chains` |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export `ScanInserter`, `ScanInsertionResult`, and `insert_scan_chains` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Instantiate `self.scan_inserter`; add `-si_connections` / `-so_connections` on `insert_test_logic`, invoke `insert_scan_chains` during `insert_test_logic` (when `-scan on`), re-flatten, and update `session.scan_modes` |
| `tests/test_phase47_scan_stitching.py` | **Create** | Verify FF->SDFF replacement, `add_scan_segments` & `is_hard_module` preservation, hierarchical `SI -> Q -> SI -> SO` stitching, multi-mode `GEN_MUX2` switching, `ts_si[]`/`ts_so[]` & `-si_connections`/`-so_connections` shared functional pin MUXing, `verify_scan_chains` trace pass, `write_design` Verilog validity, and regression (`M059`) |

---

## 3. Architecture & Technical Design (`Layer 2`: `scan_inserter.py`)

### 3.1 Cell Replacement & Atomic Preservation
- Resolves `CellLibraryRegistry.get_scan_equivalent(dff_name)` for each scannable flop outside `is_hard_module` / `dont_touch` / `add_scan_segments` blocks, keeping all functional connections intact and wiring `SE` across module boundaries.
- Preserved segments wire boundary `(segment.scan_in, segment.scan_out)` pins directly into the surrounding chain order.

### 3.2 Hierarchical Bridging, Multi-Mode & Shared Pins
- Bridges `Q -> SI` across module hierarchies through Lowest Common Ancestor (`LCA`) ports cleanly without flattening `DesignIR`.
- Inserts `GEN_MUX2` mode switches when a flop or `SO` port connects to different scan paths across multiple `ScanMode` configurations.
- Synthesizes packed bus ports `ts_si[msb:0]` / `ts_so[msb:0]` or connects `-si_connections`/`-so_connections`, automatically inserting `GEN_MUX2(func_y, scan_so, se)` when `SO` shares an active functional output port.

---

## 4. Planned Verification (`tests/test_phase47_scan_stitching.py`)

1. Hierarchical FF->SDFF replacement (`GEN_DFF`/`_R`/`_N` -> `GEN_SDFF*`) with `add_scan_segments` and `is_hard_module` left untouched, `ts_si[]`/`ts_so[]` ports added, `verify_scan_chains` passing cleanly, and valid Verilog emission via `write_design`.
2. Multi-mode stitching (`2` chains vs `1` chain with `mode_enable` `GEN_MUX2`) + shared functional `SI`/`SO` ports isolated without `FN4` errors (`M059`).
3. `-scan off` skips scan replacement/stitching cleanly and full `python -m unittest discover -s tests -v` passes.
