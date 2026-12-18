# Milestone M031 Implementation Plan — Dynamic Attribute Inheritance & Netlist Editing

- **Milestone ID:** `M031`
- **Stage & Phase:** Stage D — Phase 25
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 99 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_25_implementation_plan.md](../phases/phase_25_implementation_plan.md)
- **Brain Artifact Plan:** [phase_25_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_25_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L191):**
Attributes inherit across instances/pins/scan elements per Ch. 9 of `tshell_ref.pdf`, and design editing updates both hierarchical IR and Verilog output cleanly.

**Architectural Invariants to Enforce:**
1. `agent_mama/core/attributes.py` resides strictly in **Layer 1 (`core`)** with zero imports from `dft`, `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. `agent_mama/shell/commands_edit.py` resides strictly in **Layer 3 (`shell`)** and enforces KB `INSERTION>` mode gating while flagging `session.unsaved_modules = True` on design edits.
3. Structural netlist mutations maintain bidirectional referential integrity across `ModuleDef.ports`, `ModuleDef.nets`, `ModuleDef.instances`, `Instance.connections` (`BitRef`), and `DesignIR.top_module`, ensuring `render_design_verilog` yields valid re-elaboratable Verilog.

---

## 2. Planned Files & Symbols

| File | Action | Key Symbols |
|---|---|---|
| `agent_mama/core/attributes.py` | **Create** | `AttributeDefinition`, `AttributeInheritanceRule`, `AttributeRegistry` |
| `agent_mama/shell/commands_edit.py` | **Create** | `NetlistEditor`, `NetlistConnectivityReport` |
| `agent_mama/shell/collections.py` | **Modify** | `CollectionManager(..., attr_registry=...)`, inherited `DesignObject.lookup_attr` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Supplemental schemas & handlers for 35+ attribute and `INSERTION>` netlist edit commands |
| `agent_mama/core/__init__.py` & `shell/__init__.py` | **Modify** | Export Phase 25 APIs |
| `tests/test_phase25_attributes_editing.py` | **Create** | M031 unit, inheritance, editing & Verilog round-trip suite |

---

## 3. Acceptance Verification Matrix (`tests/test_phase25_attributes_editing.py`)

1. **Attribute Lifecycle & Persistence:** `register_attribute`, `set_attribute_value`, `get_attribute_value_list`, `get_single_attribute_value`, `reset_attribute_value`, `delete_attribute`, `copy_attributes`, `check_attribute_value`, `report_attributes`, `get_attributed_objects`, `write_attributes`/`read_attributes`.
2. **Ch. 9 Inheritance Semantics:** Verify inheritance along `design -> module -> instance -> pin` and `instance -> scan_element`, override rules, `set_attribute_inheritance`/`get_attribute_inheritance`, and filtering inherited attributes with `get_pins -filter ...` / `get_scan_elements -filter ...`.
3. **Full `INSERTION>` Netlist Editing:** Verify `MODE-001` rejection outside `INSERTION>`, followed by executing `create_module`, `create_port`, `create_net`, `create_pin`, `create_instance`, `create_connections`, `move_connections`, `intercept_connection`, `insert_buffer`, `replace_instances`, `uniquify_instances`, `rename_*`, `delete_*`, and `validate_netlist_connectivity`.
4. **IR -> Verilog Parity (`M031`):** Render edited hierarchical design with `render_design_verilog`, assert all added/renamed/intercepted/replaced instances and nets appear accurately, and re-elaborate cleanly with `DesignElaborationManager` + run full `python -m unittest discover -s tests -v`.
