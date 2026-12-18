# Phase 42 Implementation Plan — Plugin-Family DRC Hooks (`B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_*`), `analyze_drc_violation` & Stage F Finale

- **Phase:** Phase 42 (Stage F Finale — Part 8)
- **Milestones Covered:** [`M052`](../milestones/M052_implementation_plan.md), [`M053`](../milestones/M053_implementation_plan.md), [`M054`](../milestones/M054_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_42_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_42_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 42 completes Stage F by:
1. Wiring all remaining KB DRC families into `DrcEngine` (`B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_ICL`, `SSN_R`, and `FN/FP/FG` flattening-diagnostic bridge) so **all 23 DRC rule families** in `drc_kb.json` are live inside `DrcEngine` (**Milestone `M052`**).
2. Implementing `agent_mama/dft/drc_visualizer_bridge.py` (`DrcVisualizerBridge`, `GateReportOptions`, `DrcConeNode`, `DrcConeEdge`, `DrcVisualizationPayload`) to upgrade `analyze_drc_violation <rule-occ>` with full backward & forward cone extraction, `set_gate_report` 4-value simulation states, `filter_drc_browser`, and **`Table 7-1` callout payloads** for every visualizable DRC rule (**Milestone `M053`**).
3. Verifying Stage F end-to-end across clean and intentionally faulted circuits (**Milestone `M054`**).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_visualizer_bridge.py` | **Create** | `GateReportOptions`, `DrcConeNode`, `DrcConeEdge`, `DrcVisualizationPayload`, `DrcVisualizerBridge` (backward/forward subgraph extraction, `set_gate_report` state decoration, `Table 7-1` callout payload generation, DRC browser filtering) + plugin-family DRC evaluators (`evaluate_b_rules`, `evaluate_f_rules`, `evaluate_i_rules`, `evaluate_icl_rules`, `evaluate_k_rules`, `evaluate_r_rules`, `evaluate_ssn_icl_rules`, `evaluate_ssn_r_rules`, `evaluate_fn_fp_fg_bridge`, `register_plugin_evaluators`) |
| `agent_mama/dft/drc_engine.py` | **Modify** | Support `"FN/FP/FG"` subprefix matching (`FN*`, `FP*`, `FG*`) in `DrcEngine.check_design_rules(..., rule_filter=...)` and expose convenience helper `registered_family_coverage(drc_kb)` confirming all 23 KB families are registered |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 42 `DrcVisualizerBridge`, `GateReportOptions`, `DrcConeNode`, `DrcConeEdge`, `DrcVisualizationPayload`, and all plugin evaluators |
| `agent_mama/shell/dispatcher.py` | **Modify** | Register `"FN/FP/FG"`, `"B"`, `"F"`, `"I"`, `"ICL"`, `"K"`, `"R"`, `"SSN_ICL"`, `"SSN_R"` on `self.drc_engine`; add `self.drc_visualizer = DrcVisualizerBridge(...)` & `self.gate_report_options = GateReportOptions()`; upgrade `_h_analyze_drc_violation` with full backward/forward cone traces, `set_gate_report` state annotations, and `Table 7-1` callouts; bind `set_gate_report` & `filter_drc_browser`; carry `FlatteningResult` diagnostics into `DrcContext` |
| `tests/test_phase42_stage_f_finale.py` | **Create** | End-to-end `M052` (all 23 families active), `M053` (`analyze_drc_violation` cones + `set_gate_report` + `Table 7-1` across visualizable rules), and `M054` clean vs. multi-fault Stage F regression suite |

---

## 3. Architecture & Technical Design (`Layer 2`: `drc_visualizer_bridge.py`)

### 3.1 Strict Layer-2 Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`models`: `FlatModel`, `FlatGate`, `GateType`, `DrcViolation`), and sibling Layer 2 (`drc_engine`, `drc_rules_trace`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Plugin-Family Evaluators (`M052`: Completing All 23 DRC Families)
Every plugin evaluator activates meaningfully on designs containing matching subsystem metadata or structures while remaining quiet (zero false positives) on plain scan/logic designs:
1. **`FN/FP/FG` (`evaluate_fn_fp_fg_bridge`):** Surfaces flattening errors/warnings (`FlatteningDiagnostic` cached on `design.attributes["_flattening_diagnostics"]` by `DesignFlattener`) inside `DrcEngine` so all 23 families (`FN*`, `FP*`, `FG*`) report uniformly via `check_design_rules` and `analyze_drc_violation`.
2. **`B` (`evaluate_b_rules`):** LBIST / PRPG / Test-Point checks (`B1` PRPG output driving sequential clock/async reset, `B10` test-point missing mux bypass on functional timing path, `B11` LBIST channel input tied constant) from `design.attributes["lbist_config"]` / `PRPG`/`MISR` gates.
3. **`F` & `K` (`evaluate_f_rules`, `evaluate_k_rules`):** EDT Decompressor/Compactor structural (`F1`–`F11`) & compression masking/channel parity checks (`K1`–`K11`) from `design.attributes["edt_config"]` / EDT gates (`edt_channels`, `bypass_mode`, constant lock/mask channels).
4. **`I` & `ICL` (`evaluate_i_rules`, `evaluate_icl_rules`):** IEEE 1687 IJTAG network (`I1`–`I11` SIB/TDR gating & shift continuity) and ICL semantic connectivity (`ICL1`–`ICL11`) from `design.attributes["ijtag_network"]` / `design.attributes["icl_modules"]`.
5. **`R` (`evaluate_r_rules`):** Core scan retargeting / IEEE 1500 wrapper / OCC mapping checks (`R1` core scan chain count vs. top-level allocation, `R10` OCC bypass/wrapper cell mode checks) from `design.attributes["retargeting_config"]` / `scan_modes`.
6. **`SSN_ICL` & `SSN_R` (`evaluate_ssn_icl_rules`, `evaluate_ssn_r_rules`):** Streaming Scan Network datapath (`SSN_ICL1`) and packet continuity/bandwidth checks (`SSN_R1` bus width / packet ordering) from `design.attributes["ssn_config"]`.

### 3.3 `DrcVisualizerBridge` & `Table 7-1` Backtrace Engine (`M053`)
- **`GateReportOptions` (`set_gate_report`):**
  - Attributes: `show_shift_values: bool = True`, `show_capture_values: bool = False`, `show_gate_type: bool = True`, `show_hier_pin: bool = True`, `max_backward_depth: int = 8`, `max_forward_depth: int = 6`.
- **`DrcVisualizerBridge.analyze_violation(violation, ctx, *, gate_report=None) -> DrcVisualizationPayload`:**
  1. Resolves root seed gate(s) from `violation.cone_gate_ids`, `violation.gate_id`, `violation.hier_pin`, `violation.hier_instance`, `violation.net_name`, or `violation.clock_name`.
  2. Extracts structured backward fanin cone (`backward_cone_ids`) and forward fanout cone (`forward_cone_ids`) within bounded depth over `FlatModel`, plus directed `DrcConeEdge(src_gate_id, dst_gate_id)` pairs so UI panels can render an interactive graph directly.
  3. Annotates every `DrcConeNode` with live logic values (`shift_val`, `capture_val` via `ScanChainTracer._simulate_shift` and static constraints/`LearningResult`), hierarchical instance/pin, cell name, and gate role (`seed`, `blocker`, `backward`, `forward`).
  4. Renders canonical **`Table 7-1`** callout payload (`table7_1`: `rule_id`, `occurrence_id`, `severity`, `title`, `callout_text`, `instance`, `pin`, `net`, `clock`, `chain`, `remediation`, `cone_size`) via `DrcKnowledgeBase` so Stage J UI and CLI inspection receive complete self-contained trace artifacts.
- **`filter_drc_browser(violations, *, family=None, severity=None, rule_id=None, waived=None, visualizable_only=False)`:** Filters active `session.drc_violations` for both CLI & Stage J DRC browser pane.

---

## 4. `CommandDispatcher` Additions (`Layer 3`)

- Register all 9 missing evaluators (`"FN/FP/FG"`, `"B"`, `"F"`, `"I"`, `"ICL"`, `"K"`, `"R"`, `"SSN_ICL"`, `"SSN_R"`) -> **all 23 DRC families** active on `self.drc_engine`.
- Update `DrcEngine.check_design_rules` rule-filter matcher so `-rule FN1` / `-rule FP` / `-rule FG` matches evaluator key `"FN/FP/FG"`.
- Upgrade `_h_analyze_drc_violation` to delegate to `self.drc_visualizer.analyze_violation(...)`, storing `self.last_visualization_payload`, printing `Table 7-1` metadata, `backward_cone` / `forward_cone`, and per-gate `set_gate_report` states.
- Bind `set_gate_report` (`ctx=['*']`, `modes=['setup', 'analysis', 'insertion']`) and `filter_drc_browser` (`ctx=['*']`, `modes=['setup', 'analysis', 'insertion']`).

---

## 5. Planned Verification (`tests/test_phase42_stage_f_finale.py`)

1. **`M052` — All 23 DRC Families Active:** Assert `set(sh.drc_engine.registered_families()) == set(drc_kb.families)` (all 23 families) and trigger/verify rules across `B`, `F`, `I`, `ICL`, `K`, `R`, `SSN_ICL`, `SSN_R`, and `FN/FP/FG`.
2. **`M053` — `analyze_drc_violation`, Cones, `set_gate_report` & `Table 7-1`:** Verify `analyze_drc_violation` produces non-empty `backward_cone` / `forward_cone` edges, live `shift`/`capture` states controlled by `set_gate_report`, `Table 7-1` payload fields, and callout text across representative rules from `T`, `C`, `E`, `S`, `A`, `XB`, `B`, `F`, `I`, `R`, and `FN/FP/FG`; test `filter_drc_browser`.
3. **`M054` — Stage F Clean vs. Intentionally Faulted Regression:**
   - **Clean Circuit:** Hierarchical `SDFF` scan chain + registered clocks/resets/signals + valid `.testproc` -> zero errors across all 23 DRC families (`errors=0`).
   - **Faulted Circuit:** Multi-fault netlist (`T3` blocked clock gater, `C3` capture race, `E4`/`E10` bus contention, `W3` strobe/pulse overlap, `XB1` unbounded `TIEX`, `S1` missing scan model) -> detects all injected faults cleanly, analyzes each via `analyze_drc_violation`, exports `write_drc_report`, plus full `python -m unittest discover -s tests -v`.
