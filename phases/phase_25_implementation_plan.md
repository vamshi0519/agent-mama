# Phase 25 Implementation Plan — Dynamic Attribute System & Netlist Editing Commands

- **Phase:** Phase 25 (Stage D Part 4)
- **Milestone Covered:** [`M031`](../milestones/M031_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 99 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_25_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_25_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 25 delivers:
1. **`agent_mama/core/attributes.py` (Layer 1):** Typed dynamic attribute registration, assignment, querying, persistence, and Ch. 9 hierarchical inheritance (`design -> module -> instance -> pin` and `instance -> scan_element`, plus library metadata inheritance).
2. **`agent_mama/shell/commands_edit.py` (Layer 3):** Complete `INSERTION>` structural netlist editor (`create_*`, `delete_*`, `rename_*`, `create_connections`, `move_connections`, `intercept_connection`, `insert_buffer`, `replace_instances`, `uniquify_instances`, `validate_netlist_connectivity`) keeping `DesignIR` and rendered Verilog synchronized.

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/attributes.py` | **Create** | `AttributeDefinition`, `AttributeInheritanceRule`, `AttributeRegistry` (Layer 1, zero Layer 2/3 imports) |
| `agent_mama/shell/commands_edit.py` | **Create** | `NetlistEditor` for `INSERTION>` structural IR creation, deletion, renaming, ECO wiring, replacement, and uniquification |
| `agent_mama/shell/collections.py` | **Modify** | Resolve inherited attributes from `AttributeRegistry` inside `DesignObject.lookup_attr` so `-filter` sees inherited values |
| `agent_mama/shell/dispatcher.py` | **Modify** | Wire `AttributeRegistry` and `NetlistEditor`, add supplemental switch schemas, bind all Phase 25 attribute/edit handlers |
| `agent_mama/core/__init__.py` & `agent_mama/shell/__init__.py` | **Modify** | Export Phase 25 public symbols |
| `tests/test_phase25_attributes_editing.py` | **Create** | Milestone `M031` regression & verification suite |

## 3. Planned Commands & Architecture Highlights

- **Attribute System (available across `SETUP>`, `ANALYSIS>`, `INSERTION>`):**
  - `register_attribute`, `get_registered_attributes`, `set_attribute_value`, `get_attribute_value_list`, `get_single_attribute_value`, `reset_attribute_value`, `delete_attribute`, `copy_attributes`, `check_attribute_value`, `set_attribute_inheritance`, `get_attribute_inheritance`, `report_attributes`, `get_attributed_objects`, `write_attributes`, `read_attributes`
  - Object-scoped shorthands & `dont_touch`: `set_module_attribute`/`get_module_attribute`, `set_instance_attribute`/`get_instance_attribute`, `set_pin_attribute`/`get_pin_attribute`, `set_port_attribute`/`get_port_attribute`, `set_net_attribute`/`get_net_attribute`, `set_dont_touch`/`reset_dont_touch`/`get_dont_touch`
- **Netlist Editing (`INSERTION>` mode gated per KB):**
  - `create_module`, `delete_module`, `rename_module`
  - `create_port`, `delete_port`, `rename_port`
  - `create_net`, `delete_net`, `rename_net`
  - `create_pin`, `delete_pin`, `rename_pin`
  - `create_instance`, `delete_instance`, `rename_instance`, `rename`, `replace_instances`, `uniquify_instances`
  - `create_connections`, `delete_connections`, `disconnect_pin`, `move_connections`, `intercept_connection`, `insert_buffer`, `connect_hierarchy_pins`, `validate_netlist_connectivity`

## 4. Planned Verification

Verify in `tests/test_phase25_attributes_editing.py`:
1. Attribute registration, type checks, reset/delete/copy, report formatting, and save/reload persistence.
2. Ch. 9 attribute inheritance (`design -> module -> instance -> pin` & `instance -> scan_element`), local override precedence, and Phase 24 `-filter` query integration.
3. Strict `INSERTION>` mode gating (`MODE-001`) + full structural netlist editing (`create_*`, `intercept_connection`, `replace_instances`, `uniquify_instances`, `rename_*`, `delete_*`).
4. Edited `DesignIR` cleanly renders structural Verilog (`render_design_verilog`) that re-elaborates cleanly (`M031`), plus full `python -m unittest discover -s tests -v` suite.
