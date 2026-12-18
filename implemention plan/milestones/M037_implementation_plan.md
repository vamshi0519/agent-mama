# Milestone M037 Implementation Plan — Hierarchical Configuration Engine

- **Milestone ID:** `M037`
- **Stage & Phase:** Stage E — Phase 29
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 113 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_29_implementation_plan.md](../phases/phase_29_implementation_plan.md)
- **Brain Artifact Plan:** [phase_29_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_29_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L221):**
Configuration trees round-trip cleanly with metadata schema validation.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/config_engine.py`), importing only Python stdlib and Layer 0 (`errors`); zero Layer 2/3 imports.
2. Complete support for Ch. 10/11 `{ Wrapper(id) { prop : val; } }` syntax, `Core(mod)/Scan` path headers, `DefaultsSpecification` propagation, and typed metadata schema validation (`ConstraintError`).
3. Foundation for `.tcd` (Phase 30), `DftSpecification`, and `PatternsSpecification` in subsequent phases.

---

## 2. Planned Files & Symbols

- `agent_mama/core/config_engine.py`: `PropertySchema`, `WrapperSchema`, `ConfigSchemaRegistry`, `ConfigProperty`, `ConfigNode`, `ConfigManager`, `parse_config_text`, `format_config_node`
- `agent_mama/core/__init__.py`: Export config engine public APIs
- `agent_mama/shell/dispatcher.py`: Supplemental switch schemas & handlers for 18 `*_config_*`, `display_specification`, and `*_defaults_specification` commands
- `tests/test_phase29_config_engine.py`: M037 verification suite

---

## 3. Acceptance Matrix (`tests/test_phase29_config_engine.py`)

- Lossless parsing and re-writing of complex multi-level `{ Wrapper(id) { ... } }` and `Core(name)/Scan` specs (`M037`).
- Metadata schema validation catching unknown wrappers, missing required fields, bad types/enums, and duplicate singleton wrappers (`validate_config_data`, `report_config_syntax`).
- `DefaultsSpecification` non-destructive defaulting and full `TessentShellRuntime` config introspection/mutation (`get_config_elements`, `get_config_value`, `set_config_value`, `add_config_element`, `delete_config_element`, `move_config_element`, `display_specification`).
- Full `python -m unittest discover -s tests -v` pass including Phase 01 DAG checks.
