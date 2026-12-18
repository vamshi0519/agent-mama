# Phase 29 Implementation Plan — Configuration Data Parser/Writer Engine (Ch. 10 & 11)

- **Phase:** Phase 29 (Stage E Part 1)
- **Milestone Covered:** [`M037`](../milestones/M037_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 113 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_29_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_29_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 29 delivers `agent_mama/core/config_engine.py`, implementing Tessent's hierarchical `{ Wrapper(id) { prop : val; } }` configuration language parser, metadata schema validator, `DefaultsSpecification` merger, DOM query/mutation APIs, and formatted writer.

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/config_engine.py` | **Create** | `ConfigProperty`, `ConfigNode`, `PropertySchema`, `WrapperSchema`, `ConfigSchemaRegistry`, `ConfigManager`, `parse_config_text`, `format_config_node` |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 29 config engine APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Instantiate `ConfigManager`, add supplemental switch schemas & handlers for 18 config/specification commands |
| `tests/test_phase29_config_engine.py` | **Create** | Milestone `M037` parser, schema validation, defaults, DOM mutation & round-trip suite |

## 3. Planned Commands & Features

- **Commands Wired (`CommandDispatcher`):**
  `read_config_data`, `write_config_data`, `report_config_data`, `report_config_syntax`, `check_config_data`, `validate_config_data`, `get_config_elements`, `get_config_element_names`, `get_config_value`, `set_config_value`, `add_config_element`, `delete_config_element`, `move_config_element`, `copy_config_element`, `display_specification`, `read_defaults_specification`, `write_defaults_specification`, `report_defaults_specification`.
- **Grammar & Validation:**
  - Comments (`//`, `#`, `/* */`), nested identified wrappers `Wrapper(id) { ... }`, Ch. 11 path headers `Core(name)/Scan { ... }`, repeatable vs singleton properties, `DefaultsSpecification` propagation, and structured `ConstraintError` (`CONS-001`..`CONS-004`).

## 4. Planned Verification

Verify in `tests/test_phase29_config_engine.py`:
1. Config lexer/parser accuracy and line/col syntax diagnostics.
2. `DefaultsSpecification` inheritance and `ConfigSchemaRegistry` validation (`report_config_syntax`, `validate_config_data`).
3. Full Tcl DOM manipulation (`add_config_element`, `set_config_value`, `move_config_element`, `copy_config_element`, `delete_config_element`, `display_specification`).
4. **Milestone M037** clean round-trip (`read_config_data` -> mutate -> `write_config_data` -> reload -> validate) with zero drift, plus full `python -m unittest discover -s tests -v`.
