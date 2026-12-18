# Phase 33 Implementation Plan — UPF / CPF Power-Aware Constraint Parser

- **Phase:** Phase 33 (Stage E Part 5)
- **Milestone Covered:** [`M041`](../milestones/M041_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_33_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_33_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 33 extends `agent_mama/core/sdc_upf_parser.py` with full IEEE 1801 **UPF** (`read_upf`) and Si2 **CPF** (`read_cpf`) power-intent parsing, supply-state / PST voltage resolution, isolation/level-shifter/retention rule extraction, recursive hierarchical tagging of `power_domain_name` and `power_domain_island` attributes across instances, nets, and pins, and power-aware **V-family (`V1`–`V6`)** DRC verification and scan-chain splitting diagnostics (**Milestone `M041`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/sdc_upf_parser.py` | **Modify** | Add UPF/CPF data models (`PowerDomainSpec`, `PowerSupplyNetSpec`, `SupplyStateSpec`, `IsolationRuleSpec`, `LevelShifterRuleSpec`, `RetentionRuleSpec`, `PowerIntentDocument`, `PowerCheckFinding`), `parse_upf_text`, `parse_cpf_text`, `populate_power_domains`, `check_power_domains`, `format_upf_summary`, `UpfManager` |
| `agent_mama/core/__init__.py` | **Modify** | Re-export all Phase 33 UPF/CPF dataclasses, parsers, domain tagger, V-rule checker, and `UpfManager` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Attach `self.upf = UpfManager()`, register `power_domain_name` / `power_domain_island` attributes, and bind handlers + switch schemas for all 10 UPF/CPF commands |
| `tests/test_phase33_upf_cpf.py` | **Create** | UPF & CPF parsing tests, recursive instance/net/pin domain-tag propagation, `V1`–`V6` scan-chain cross-domain checks (`M041`), and Tessent Shell Tcl workflow suite |

---

## 3. Architecture & Technical Design (`Layer 1`: `sdc_upf_parser.py`)

### 3.1 Dependency & Boundary Invariants
- Strictly **Layer 1**: uses only Python stdlib + Layer 0 (`ConstraintError`, `SourceSpan`) + sibling Layer 1 (`models`, `tcd_engine`).
- Uses `ConstraintError` (`CONS-001` syntax error, `CONS-002` invalid rule/value, `CONS-003` domain conflict, `CONS-004` missing/existing file).

### 3.2 UPF & CPF Models
- `PowerSupplyNetSpec(name, domain=None, voltage=None, state="on", supply_ports=())`
- `SupplyStateSpec(state_name, domain_voltages={}, is_off_domains=())`
- `IsolationRuleSpec(name, domain, clamp_value="0", isolation_signal="", isolation_sense="high", location="self", applies_to="outputs", elements=())`
- `LevelShifterRuleSpec(name, domain, applies_to="inputs", rule="low_to_high", threshold=0.0, location="self", elements=())`
- `RetentionRuleSpec(name, domain, save_signal="", save_sense="high", restore_signal="", restore_sense="high", retention_supply="", elements=())`
- `PowerDomainSpec(name, elements=(), include_scope=False, primary_supply=None, primary_ground="VSS", island_name=None, nominal_voltage=1.0, is_always_on=False, is_default=False)`
- `PowerIntentDocument(format_kind="upf", domains={}, supply_nets={}, pst_states=[], isolation_rules={}, level_shifters={}, retention_rules={}, options={}, source_file=None)`
- `PowerCheckFinding(rule_id, severity, message, instances=(), domain=None)`

### 3.3 Parsing (`parse_upf_text` & `parse_cpf_text`)
- Reuses `_split_sdc_statements` / `_tokenize_sdc_words` / `_resolve_target_expr` cleanly without duplicating bracket/quote/brace logic.
- **UPF commands:** `upf_version`, `set_design_top`, `create_power_domain` (`-include_scope`, `-elements`), `create_supply_net`, `create_supply_port`, `connect_supply_net`, `set_domain_supply_net`, `add_port_state`, `create_pst`, `add_pst_state`, `set_isolation`, `set_isolation_control`, `set_level_shifter`, `set_retention`, `set_retention_control`, `create_power_switch`.
- **CPF commands:** `set_cpf_version`, `set_design`, `create_nominal_condition`, `create_power_mode`, `create_power_domain`, `update_power_domain`, `create_isolation_rule`, `create_level_shifter_rule`, `create_state_retention_rule`, `create_power_net`, `create_ground_net`.

### 3.4 Domain Propagation & `V`-Rule DRC (`Milestone M041`)
- **`populate_power_domains(doc, design)`:**
  - Resolves hierarchical instances (`u_sub/u_ff0`) against `PowerDomainSpec.elements` (supporting exact path, module/instance subtree inheritance, and `-include_scope` / `-default` fallback) and derives `power_domain_island` from domain voltage/primary supply.
  - Populates `power_domain_name`, `power_domain` (for `collections.py` queries), and `power_domain_island` on:
    - All `Instance.attributes` (leaf & hierarchical instances).
    - All `Net.attributes` (tagging driver domain + `cross_domain_targets` for cross-domain nets).
    - All `ModuleDef.ports` (`Port.attributes`) and `design.attributes["pin_power_domains"]` across pins/ports.
- **`check_power_domains(doc, design, *, scan_modes=None)`:**
  - Verifies cross-domain signal/scan paths for:
    - **`V1`**: Cross-domain path between switchable domains lacking `IsolationRuleSpec`.
    - **`V2`**: Cross-voltage-island path (`island_A != island_B` / voltage delta) lacking `LevelShifterRuleSpec`.
    - **`V3`**: Isolation rule missing/uncontrolled `isolation_signal` for switchable off-domain.
    - **`V4`**: Retention rule missing `save_signal`/`restore_signal` or valid retention supply.
    - **`V6`**: `ScanMode.chains` spanning multiple switchable power domains without chain splitting.

---

## 4. Planned Commands & `CommandDispatcher` Wiring

Commands bound in `agent_mama/shell/dispatcher.py`:
`read_upf` (`SETUP>`), `read_cpf` (`SETUP>`), `check_power_domains`, `report_power_domains`, `report_isolation_cells`, `report_level_shifters`, `report_retention_cells`, `set_power_domain_options`, `get_power_domain_options`, `write_upf_summary`.

---

## 5. Planned Verification (`tests/test_phase33_upf_cpf.py`)

1. **UPF & CPF Parse Fidelity:** Parse both multi-domain UPF (`create_power_domain`, `set_domain_supply_net`, `add_port_state`, `add_pst_state`, `set_isolation`/`set_isolation_control`, `set_level_shifter`, `set_retention`/`set_retention_control`) and equivalent CPF (`create_nominal_condition`, `create_power_mode`, `create_power_domain`, `create_isolation_rule`, `create_level_shifter_rule`, `create_state_retention_rule`).
2. **Hierarchical Attribute Propagation (`M041`):** Verify `power_domain_name` and `power_domain_island` are populated across hierarchical instances, nets, and pins/ports, and queryable via `get_cells -f power_domain_name==...` / `get_scan_elements`.
3. **`V1`–`V6` Power-Aware DRC & Scan Chain Splitting (`M041`):** Verify clean multi-domain design with proper isolation/level-shifters & per-domain split scan chains passes `check_power_domains`, whereas cross-domain unisolated paths (`V1`), unshifted voltage islands (`V2`), missing isolation control (`V3`), incomplete retention control (`V4`), and unsplit cross-domain scan chains (`V6`) produce exact `V`-rule diagnostics. Verify `write_upf_summary`, Tcl guardrails (`read_upf`/`read_cpf` in `SETUP>` only), and full `python -m unittest discover -s tests -v`.
