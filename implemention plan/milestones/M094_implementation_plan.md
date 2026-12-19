# Milestone M094 Implementation Plan: High-Compression EDT & Bypass Flow Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M094`
> **Phase Link:** Phase 74 — EDT Scan Compression Plugin (`dft -edt`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M094:** High-compression EDT mode + bypass mode stitch, generate compressed patterns, and pass both parallel & serial simulation.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M094-1` | `analyze_compression`, `DftSpecification/EDT`, & `write_edt_files -tsdb` | Partitioned internal scan chains connect cleanly between ring-generator + phase-shifter decompressor and XOR compactor; emits TSDB `instruments/<design>_<id>_edt.instrument/` and `.tcd` with `edt` & `edt_bypass` modes |
| `M094-2` | Dual-mode stitching (`edt` + `edt_bypass`) & `add_scan_mode -edt_instance` | `edt` compressed mode and `edt_bypass` uncompressed mode both stitch and pass `verify_edt_logic` + `F`/`K` DRCs cleanly on valid configurations (and catch faulted `F`/`K` configs) |
| `M094-3` | High-compression EDT ATPG + parallel & serial simulation | Compressed patterns encoded through linear ring-generator decompressor & XOR compactor shift through real EDT hardware and pass `run_testbench_simulations` in both parallel and serial modes with zero mismatches |
| `M094-4` | Bypass mode ATPG + parallel & serial simulation | Selecting `set_edt_bypass_mode on` (`edt_bypass`) generates uncompressed patterns that pass both parallel and serial `run_testbench_simulations` with zero mismatches |

---

## 3. Target Files
- `agent_mama/dft/plugins/edt_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase74_edt_plugin.py`
