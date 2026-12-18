# Milestone M051 Implementation Plan — Bus Contention, Timing (`W`), RAM (`A`), Assertion (`ASSERT`), Power (`V`) & X-Bound (`XB`) DRCs

- **Milestone ID:** `M051`
- **Stage & Phase:** Stage F — Phase 41
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_41_implementation_plan.md](../phases/phase_41_implementation_plan.md)
- **Brain Artifact Plan:** [phase_41_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_41_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L287):**
Bus contention and timing-rule errors caught before ATPG; `set_drc_handling` overrides respected where allowed by `drc_kb.json`.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/drc_rules_extended.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`core`), and sibling `dft` modules. Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Pairwise ATPG co-assertion solver (`can_co_assert_pair`) proves tri-state mutual exclusivity vs. real bus contention (`E4`, `E10`) with exact enable `cone_gate_ids`.
3. Timeplate rules (`W1`–`W50`) strictly enforce `drc_kb.json` `overridable` metadata (`W1`, `W2`, `W6`–`W10` cannot be downgraded; `W3`–`W5` and `E*`/`A*`/`V*`/`XB*` honor `set_drc_handling` overrides).

---

## 2. Planned Files & Symbols

- `agent_mama/dft/drc_rules_extended.py`:
  - `ExtendedDrcReport`, `can_co_assert_pair`, `evaluate_a_rules`, `evaluate_assert_rules`, `evaluate_e_rules`, `evaluate_w_rules`, `evaluate_v_rules`, `evaluate_xb_rules`
- `agent_mama/dft/__init__.py`: Export Phase 41 evaluators & `ExtendedDrcReport`.
- `agent_mama/shell/dispatcher.py`:
  - Register `"A"`, `"ASSERT"`, `"E"`, `"W"`, `"V"`, `"XB"` on `self.drc_engine`.
  - Bind `add_write_controls`, `delete_write_controls`, `add_tristate_busses`, `delete_tristate_busses`, `add_bus_keepers`, `delete_bus_keepers`, `set_x_bounding_options`, `get_x_bounding_options`, `report_x_bounding`.
- `tests/test_phase41_extended_drc.py`: `M051` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase41_extended_drc.py`)

- **Bus & Feedback (`E`):** Detect contending multi-driver buses (`E1`, `E4`, `E10`), shift `Z`-float (`E7`), ungated bidirectional `OE` (`E13`), Tarjan SCC combinational loops (`E3`), and SDC/case conflicts (`E5`, `E18`), while passing mutually exclusive (`en`/`!en`) tri-state drivers cleanly.
- **Timing (`W`):** Detect `W1`–`W8` timeplate violations; verify `set_drc_handling` rejects non-overridable rules (`W1`, `W2`, `W6`) while honoring overridable downgrades (`W3`, `E4`).
- **RAM (`A`), Assertions (`ASSERT`), Power (`V`), X-Bounding (`XB`):** Verify RAM write instability/contention (`A1`, `A5`, `A6`), cell assertions (`ASSERT1`, `ASSERT4`), UPF domain/island/retention checks (`V1`, `V2`, `V4`, `V6`), and compactor/RAM X-bounding (`XB1`, `XB2`, `XB4`), plus full `python -m unittest discover -s tests -v` pass.
