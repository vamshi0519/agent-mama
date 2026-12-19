# Milestone M091 Implementation Plan: Dynamic Zero-Core-Edit DFT Plugin Lifecycle

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M091`
> **Phase Link:** Phase 71 — Plugin SDK & `DftSpecification` Dispatch Infrastructure
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M091:** Plugins register commands, DRCs, and TSDB instrument containers dynamically with zero core edits.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M091-1` | `DftPlugin` SDK & `DftPluginRegistry` (`base.py`, `registry.py`) | Supports `register_commands`, `register_drcs`, `config_schemas`, `create_dft_spec`, `validate_dft_spec`, `process_dft_spec`, and `emit_tsdb_instrument` with strict Layer 2 isolation |
| `M091-2` | Dynamic command & DRC registration | Calling `dispatcher.register_plugin(custom_plugin)` dynamically registers new CLI commands/switches and custom DRC families/rules without editing `dispatcher.py`, `drc_engine.py`, or `commands_kb.json` |
| `M091-3` | `DftSpecification` end-to-end execution & dependency ordering | `create_dft_specification`, `validate_dft_specification`, and `process_dft_specification` orchestrate multi-plugin spec sections in topological dependency + priority order |
| `M091-4` | TSDB `instruments/` container persistence | `emit_tsdb_instrument` writes valid `tsdb_outdir/instruments/<design>_<id>_<type>.instrument/` containers discoverable via `get_tsdb_instrument_info` |

---

## 3. Target Files
- `agent_mama/core/tsdb.py`
- `agent_mama/dft/plugins/base.py`
- `agent_mama/dft/plugins/registry.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase71_plugin_sdk.py`
