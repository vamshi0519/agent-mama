# Phase 71 Implementation Plan: Plugin SDK & `DftSpecification` Dispatch Infrastructure

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage K — Modular DFT IP Plugins (Phases 71–76)
> **Phase:** Phase 71 — Plugin SDK & `DftSpecification` Dispatch Infrastructure
> **Milestones Covered:** `M091`
> **Status:** Completed
> **Primary Modules:** `agent_mama/dft/plugins/base.py`, `agent_mama/dft/plugins/registry.py`, `agent_mama/dft/plugins/__init__.py`, `agent_mama/core/tsdb.py`, `agent_mama/shell/commands_dft_spec.py`, `agent_mama/shell/dispatcher.py`, `tests/test_phase71_plugin_sdk.py`

---

## 1. Goal & Scope

Establish the extensible modular DFT IP plugin architecture inside `agent_mama/dft/plugins/` powering all Stage K IP plugins (Phases 72–76: Wrapper, OCC, EDT, IJTAG, BoundaryScan, LogicBist, MemoryBist, SSN) as well as third-party custom plugins (**Milestone M091**):

1. **Plugin Lifecycle & Contracts (`agent_mama/dft/plugins/base.py` — Layer 2):**
   - Define pure Layer-2 metadata contracts free of shell/UI imports:
     - `PluginSwitchDescriptor` & `PluginCommandSpec`: declare shell commands, positional/named switches, contexts, and modes without importing `agent_mama.shell`.
     - `PluginDrcSpec`: bundle a `DrcEvaluatorFn` plus optional dynamic `DrcRuleSpec` definitions so plugins extend DRC families cleanly at runtime.
     - `PluginExecutionContext`: structured execution context carrying `design`, `design_id`, `flat_model`, `scan_modes`, `cell_registry`, `config`, `tcd`, `tsdb`, `spec_node`, `options`, and `context_string`.
     - `TsdbInstrumentSpec`, `PluginProcessResult`, and `DftSpecificationReport`.
     - `DftPlugin` base class implementing:
       - `register_commands()`
       - `register_drcs()`
       - `config_schemas()` (dynamic `WrapperSchema` registration onto `ConfigSchemaRegistry`)
       - `create_dft_spec(ctx)`
       - `validate_dft_spec(node, ctx)`
       - `process_dft_spec(node, ctx)`
       - `emit_tsdb_instrument(result, ctx)` -> writes compliant container under `tsdb_outdir/instruments/<design>_<id>_<type>.instrument/`.
2. **Plugin Registry & Dependency-Ordered Dispatch (`agent_mama/dft/plugins/registry.py`):**
   - Implement `DftPluginRegistry` with dynamic `register`/`unregister`, priority + topological dependency sorting across sections, `bind_drc_engine(engine)` (registering evaluators + dynamic `DrcRuleSpec` entries on `drc_kb`), `bind_config_schemas(schema_registry)`, `create_dft_specification(...)`, `validate_dft_specification(...)`, and `process_dft_specification(...)`.
3. **Reusable TSDB Instrument Container Writer (`agent_mama/core/tsdb.py`):**
   - Add `TsdbManager.write_instrument_container(...)` reusing existing `_prepare_target_container` and `_write_json` so every plugin writes uniform `.tsdb_info`, `.tcd`, and collateral files discoverable by `get_tsdb_instrument_info`.
4. **Zero-Core-Edit Runtime Attachment & `DftSpecification` Shell Commands (`agent_mama/shell/commands_dft_spec.py`, `agent_mama/shell/dispatcher.py`):**
   - Add `CommandDispatcher.register_plugin(plugin, *, replace=False)` + dynamic command spec resolution (`_dynamic_specs`) so any newly registered plugin dynamically binds new commands (beyond the static 903 KB or overriding KB entries), new DRC families/rules, and new config schemas with zero edits to `dispatcher.py`, `drc_engine.py`, or `commands_kb.json`.
   - Implement all `DftSpecification` shell commands (`create_dft_specification`, `get_dft_specification`, `set_dft_specification_requirements`, `validate_dft_specification`, `report_dft_specification`, `write_dft_specification`, `read_dft_specification`, `delete_dft_specification`, `process_dft_specification`).

> **Layering Constraint:** `agent_mama/dft/plugins/base.py` and `registry.py` remain strictly **Layer 2** (`agent_mama.dft.plugins`): imports only Python stdlib, Layer 0 (`agent_mama.errors`, `agent_mama.knowledge`), Layer 1 (`agent_mama.core`), and sibling `agent_mama.dft` (`drc_engine`). Never import `atpg`, `sim`, `shell`, `agents`, or `ui`.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Add TSDB Instrument Container Helper (`agent_mama/core/tsdb.py`)
1. Add `TsdbManager.write_instrument_container(design_name, design_id, instrument_type, *, context="", files=None, tcd_data=None, metadata=None, replace=True) -> Path`:
   - Sanitizes underscores in `instrument_type` cleanly (matching `_INSTRUMENT_DIR_RE`), creates `tsdb_outdir/instruments/<design>_<id>_<type>.instrument/`, writes `<design>_<id>_<type>.tsdb_info`, optional `<type>.tcd`, and any auxiliary files (`rtl`, `.icl`, `.pdl`, etc.).

### Step 2: Implement Plugin SDK Base & Registry (`agent_mama/dft/plugins/base.py`, `registry.py`, `__init__.py`)
1. Author `agent_mama/dft/plugins/base.py`:
   - Define `PluginSwitchDescriptor`, `PluginCommandSpec`, `PluginDrcSpec`, `PluginExecutionContext`, `PluginProcessResult`, `DftSpecificationReport`, and `DftPlugin` ABC/base class covering the full lifecycle (`register_commands`, `register_drcs`, `config_schemas`, `create_dft_spec`, `validate_dft_spec`, `process_dft_spec`, `emit_tsdb_instrument`).
2. Author `agent_mama/dft/plugins/registry.py`:
   - Implement `DftPluginRegistry` with priority + dependency cycle-checking topological sort, `bind_drc_engine`, `bind_config_schemas`, `create_dft_specification`, `validate_dft_specification`, and `process_dft_specification`.
3. Export all public Phase 71 SDK symbols in `agent_mama/dft/plugins/__init__.py`.

### Step 3: Wire Dynamic Plugin Registration & `DftSpecification` Commands into Shell (`commands_dft_spec.py`, `dispatcher.py`)
1. Create `agent_mama/shell/commands_dft_spec.py` implementing:
   - `register_plugin_on_dispatcher(dispatcher, plugin, *, replace=False)` converting `PluginCommandSpec` -> dispatcher handler + switch specs cleanly, plus binding DRCs and config schemas.
   - `execute_create_dft_specification`, `execute_get_dft_specification`, `execute_set_dft_specification_requirements`, `execute_validate_dft_specification`, `execute_report_dft_specification`, `execute_write_dft_specification`, `execute_read_dft_specification`, `execute_delete_dft_specification`, `execute_process_dft_specification`.
2. Update `agent_mama/shell/dispatcher.py`:
   - Add `self.plugin_registry = DftPluginRegistry()`, `self._dynamic_specs: dict[str, CommandSpec] = {}`, and `register_plugin(plugin, *, replace=False)`.
   - Teach `resolve_and_validate` to check `self._dynamic_specs` alongside static `commands_kb` entries.
   - Register switches & handler bindings for the `DftSpecification` commands.

### Step 4: Write Phase 71 & Milestone M091 Verification Suite (`tests/test_phase71_plugin_sdk.py`)
1. **Zero-Core-Edit Dynamic Plugin Proof (`M091`):**
   - Define two test-local custom plugins (`AlphaMockPlugin`, `BetaMockPlugin` with priority/dependency ordering) purely inside `tests/test_phase71_plugin_sdk.py`.
   - Register both at runtime via `rt.dispatcher.register_plugin(...)`:
     - Verify custom commands (both brand-new non-KB commands with custom switches & prefix abbreviations) invoke cleanly via `rt.eval(...)`.
     - Verify custom DRC families & `DrcRuleSpec` rules trigger cleanly during `check_design_rules` / `set_system_mode analysis`.
     - Verify `create_dft_specification`, `set_dft_specification_requirements`, `set_config_value`, `validate_dft_specification`, `report_dft_specification`, `write_dft_specification` / `read_dft_specification`, and `process_dft_specification` execute plugins in strict dependency + priority order, emit `tsdb_outdir/instruments/<design>_<id>_<type>.instrument/`, and show up in `get_tsdb_instrument_info`!
2. **Error, Cycle & Boundary Checks:**
   - Verify dependency cycle detection raises structured error cleanly (`CONS-004`), unknown strict section handling, and Layer 2 boundary isolation via `test_phase01_architecture.py` plus full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/core/tsdb.py` (`TsdbManager.write_instrument_container`)
- `agent_mama/dft/plugins/base.py` (new — `DftPlugin`, lifecycle specs, execution contexts, results)
- `agent_mama/dft/plugins/registry.py` (new — `DftPluginRegistry`, topological ordering, DRC/schema binding, `DftSpecification` orchestration)
- `agent_mama/dft/plugins/__init__.py` (exports)
- `agent_mama/shell/commands_dft_spec.py` (new — `DftSpecification` command executors & dynamic dispatcher plugin binder)
- `agent_mama/shell/dispatcher.py` (`plugin_registry`, `_dynamic_specs`, `register_plugin`, `DftSpecification` switch/handler wiring)
- `tests/test_phase71_plugin_sdk.py` (new — Phase 71 & Milestone M091 verification suite)
