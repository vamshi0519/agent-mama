# Milestone M092 Implementation Plan: Hierarchical Wrapped Core Modes & Retargetable `.tcd` / `.patdb`

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M092`
> **Phase Link:** Phase 72 — Hierarchical Wrapper Cell Plugin (`analyze_wrapper_cells`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M092:** Wrapped cores generate separate internal/external modes and retargetable `.tcd` / `.patdb` files.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M092-1` | `analyze_wrapper_cells` shared vs. dedicated classification | Classifies registered boundary pins (`SHARED`) vs combinational/unshared pins (`DEDICATED`) and honors clock/scan/`add_wrapper_exclusions` skips |
| `M092-2` | Dual `internal` & `external` scan mode synthesis | Generates distinct `internal` (functional core capture + core chains) and `external` (boundary wrapper chain) scan modes with non-conflicting `ModeEn` pins and bypass muxes |
| `M092-3` | Retargetable `.tcd` & TSDB instrument emission | Produces valid `Core/Scan` `.tcd` containing both `Mode(internal)` and `Mode(external)` descriptors plus `tsdb_outdir/instruments/<core>_<id>_wrapper.instrument/` discoverable by `get_tsdb_instrument_info` |
| `M092-4` | Core-to-top `patterns -scan_retargeting` & `.patdb` generation | `retarget_core_patterns` maps core `.patdb` scan/PI vectors onto top-level chains and `ModeEn` pins cleanly, producing valid retargeted `.patdb` + `R`-family DRC enforcement |

---

## 3. Target Files
- `agent_mama/dft/plugins/wrapper_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase72_wrapper_plugin.py`
