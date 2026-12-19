# Milestone M098 Implementation Plan: All 8 DFT IP Plugins in `DftSpecification` & TSDB

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M098`
> **Phase Link:** Phase 76 — Stage K Finale (`agent_mama/dft/plugins/`, `agent_mama/shell/commands_dft_spec.py`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M098:** All 8 DFT IP plugins load, validate against `DftSpecification`, and persist cleanly in `tsdb_outdir/`.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M098-1` | All 8 built-in Stage K plugins registered on `CommandDispatcher` | `dispatcher.plugin_registry.list_plugins()` contains all 8 plugins: `wrapper`, `occ`, `edt`, `ijtag`, `bscan`, `lbist`, `mbist`, and `ssn` |
| `M098-2` | Schema registration & strict `DftSpecification` validation | All 8 `DftSpecification` sections (`WrapperCells`, `OCC`, `EDT`, `IjtagNetwork`, `BoundaryScan`, `LogicBist`, `MemoryBist`, `SSN`) construct cleanly and pass `validate_dft_specification -strict` (`PASS`) |
| `M098-3` | Orchestrated execution & TSDB container persistence | `process_dft_specification` executes all 8 plugins cleanly in dependency/priority order and emits 8 distinct instrument containers inside `tsdb_outdir/instruments/` (`get_tsdb_instrument_info`) |
| `M098-4` | Layer-2 & 23-family DRC integrity | `test_phase01_architecture.py` (zero forbidden cross-layer imports), `test_phase42_stage_f_finale.py` (exact 23 DRC families), and full suite pass with zero regressions |

---

## 3. Target Files
- `agent_mama/dft/plugins/bist_plugin.py`
- `agent_mama/dft/plugins/ssn_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `tests/test_phase76_bist_ssn_plugins.py`
