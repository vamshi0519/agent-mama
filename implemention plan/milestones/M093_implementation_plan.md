# Milestone M093 Implementation Plan: On-Chip Clock Controller & At-Speed Transition Closure

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M093`
> **Phase Link:** Phase 73 — On-Chip Clock Controller (OCC) Plugin
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M093:** At-speed transition ATPG + simulation runs through inserted OCC clock choppers cleanly.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M093-1` | `DftSpecification/OCC` controller synthesis (`standard`, `synchronous`, `mini`) | Inserts flattenable gate-level OCC chopper + RTL artifacts, connects `fast_clk` / `shift_clk` / `scan_en` / `clk_out`, and stores TSDB `instruments/<design>_<id>_occ.instrument/` |
| `M093-2` | `Core/Scan` (`module_type: occ`) `.tcd`, `import_scan_mode -fast_capture_mode on`, and `set_external_capture_options -pll_cycles` | `.tcd` parses cleanly with `module_type occ`, fast capture mode and `pll_cycles` configure ATPG capture timing & `occ_clock_periods_ps` monitor |
| `M093-3` | OCC DRC connectivity rules (`R18`, `R19`, `R27`, `R28`) via `verify_occ_connections` & `check_design_rules` | Accurately detects unconnected/constant fast clocks (`R18`), unregistered shift clocks (`R19`), dead chopper outputs (`R27`), and polarity conflicts (`R28`), passing zero errors on valid OCC designs |
| `M093-4` | End-to-end at-speed transition ATPG & simulation through OCC | Transition (`LOC`) `create_patterns` generates passing patterns through inserted OCC choppers, and parallel + serial `simulate_patterns` (with clock monitor) pass with zero mismatches |

---

## 3. Target Files
- `agent_mama/dft/plugins/occ_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/core/config_engine.py`
- `agent_mama/core/tcd_engine.py`
- `agent_mama/shell/commands_dft_spec.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase73_occ_plugin.py`
