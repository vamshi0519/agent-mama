# Milestone M041 Implementation Plan — Multi-Power-Domain Tagging & `V`-Rule DRC

- **Milestone ID:** `M041`
- **Stage & Phase:** Stage E — Phase 33
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_33_implementation_plan.md](../phases/phase_33_implementation_plan.md)
- **Brain Artifact Plan:** [phase_33_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_33_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L241):**
Multi-power-domain designs retain accurate domain tags for scan chain splitting and `V`-rule DRC checks.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/sdc_upf_parser.py`): pure Python stdlib, `agent_mama.errors.ConstraintError`, and `agent_mama.core.models` (`DesignIR`, `ModuleDef`, `Instance`, `Net`, `Port`, `ScanMode`).
2. `read_upf` and `read_cpf` strictly enforce `SETUP>` mode per `commands_kb.json`.
3. Populates `power_domain_name` and `power_domain_island` consistently across instances, nets, and pins/ports.

---

## 2. Planned Files & Symbols

- `agent_mama/core/sdc_upf_parser.py`:
  - `PowerSupplyNetSpec`, `SupplyStateSpec`, `IsolationRuleSpec`, `LevelShifterRuleSpec`, `RetentionRuleSpec`, `PowerDomainSpec`, `PowerIntentDocument`, `PowerCheckFinding`
  - `parse_upf_text`, `parse_cpf_text`, `populate_power_domains`, `check_power_domains`, `format_upf_summary`, `UpfManager`
- `agent_mama/core/__init__.py`: Export all Phase 33 UPF/CPF types & helpers.
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `read_upf`, `read_cpf`, `check_power_domains`, `report_power_domains`, `report_isolation_cells`, `report_level_shifters`, `report_retention_cells`, `set_power_domain_options`, `get_power_domain_options`, `write_upf_summary`.
- `tests/test_phase33_upf_cpf.py`: `M041` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase33_upf_cpf.py`)

- Full parsing of UPF (`create_power_domain`, supply nets/ports, PST, isolation, level shifters, retention) and CPF (`create_nominal_condition`, `create_power_mode`, `create_power_domain`, isolation/level-shifter/retention rules).
- Automatic propagation of `power_domain_name` & `power_domain_island` onto instances, nets, and pins/ports across multi-level `DesignIR` hierarchies.
- Accurate detection of `V1`, `V2`, `V3`, `V4`, and `V6` power-aware DFT & scan-chain splitting violations (`check_power_domains`), plus full `python -m unittest discover -s tests -v` pass with zero regressions.
