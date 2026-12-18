# Phase 41 Implementation Plan — RAM (`A`), Assertion (`ASSERT`), Bus/Feedback/SDC (`E`), Timing (`W`), Power (`V`) & X-Bound (`XB`) Rules

- **Phase:** Phase 41 (Stage F Part 7)
- **Milestone Covered:** [`M051`](../milestones/M051_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_41_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_41_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 41 delivers `agent_mama/dft/drc_rules_extended.py` (`Layer 2`), implementing six additional DRC rule families inside the unified `DrcEngine`:
- **`A1`–`A18`**: RAM write control stability, load/unload conflicts, port contention, bypass muxes, and read-into-clock hazards.
- **`ASSERT1`–`ASSERT6`**: Library cell `assert_shift`, `assert_capture`, `assert_pattern`, mutual-exclusivity, differential-pair, and isolation assertions.
- **`E1`–`E18`**: Multi-driver internal nets, tri-state/bus contention & ATPG mutual-exclusivity (`E4`, `E9`, `E10`, `E11`–`E13`), Tarjan SCC combinational feedback loops (`E3`), bidirectional contention (`E8`, `E13`), and SDC timing exception / `case_analysis` conflicts (`E5`, `E18`).
- **`W1`–`W50`**: `.testproc` timeplate period overrun (`W1`), negative pulse (`W2`), `measure_po`/clock-pulse overlap (`W3`), `force_pi` after `measure_po` (`W4`), minimum pulse width (`W5`), zero/negative period (`W6`), and multi-pulse collision (`W7`–`W15`), strictly respecting `drc_kb.json` `overridable=False` (`W1`, `W2`, `W6`–`W10`) vs. `overridable=True` (`W3`–`W5`, `W11`–`W50`).
- **`V1`–`V22`**: Unified UPF/CPF cross-domain isolation (`V1`, `V3`), voltage-island level shifters (`V2`), retention shift controls (`V4`), always-on buffers (`V5`), and scan-chain splitting across switchable domains (`V6`).
- **`XB1`–`XB8`**: Forward X/Z propagation checks from `TIEX`, unconstrained RAM outputs, non-scan flops, blackboxes, and tri-state `Z` nodes into `MISR`/`EDT`/compactor/PO observation paths (`XB1`–`XB8`).

---

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/dft/drc_rules_extended.py` | **Create** | `ExtendedDrcReport`, `can_co_assert_pair`, `evaluate_a_rules`, `evaluate_assert_rules`, `evaluate_e_rules`, `evaluate_w_rules`, `evaluate_v_rules`, `evaluate_xb_rules` |
| `agent_mama/dft/__init__.py` | **Modify** | Re-export Phase 41 evaluators & `ExtendedDrcReport` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Register `"A"`, `"ASSERT"`, `"E"`, `"W"`, `"V"`, and `"XB"` evaluators on `self.drc_engine`; add switch specs and handlers for `add_write_controls`, `delete_write_controls`, `add_tristate_busses`, `delete_tristate_busses`, `add_bus_keepers`, `delete_bus_keepers`, `set_x_bounding_options`, `get_x_bounding_options`, `report_x_bounding` |
| `tests/test_phase41_extended_drc.py` | **Create** | Unit & Tcl tests covering all 6 families (`A`, `ASSERT`, `E` bus contention/ATPG proof & SCC loops, `W` timing checks + `overridable=False` enforcement via `set_drc_handling`, `V` UPF domain checks, `XB` compactor/RAM X-bounding) + full regression |

---

## 3. Architecture & Technical Design (`Layer 2`: `drc_rules_extended.py`)

### 3.1 Strict Layer-2 Boundary Invariants
- Strictly **Layer 2 (`agent_mama/dft/`)**: imports Python stdlib, Layer 0 (`errors`), Layer 1 (`models`, `library_parser`, `procfile_engine`, `sdc_upf_parser`: `check_power_domains`), and sibling Layer 2 modules (`drc_engine`, `drc_rules_clock`, `drc_rules_trace`, `learning`). Zero imports from `atpg`, `sim`, `shell`, `agents`, or `ui`.

### 3.2 Family-by-Family Algorithms
1. **RAM Hazards (`A1`–`A18`, `evaluate_a_rules`):**
   - Inspects every `GateType.RAM` (`fm.ram_ids`) alongside `design.attributes["write_controls"]` and simulated `shift` states (`ScanChainTracer._simulate_shift`):
     - Flags unstable/active write enable during `shift` (`A1`) or `load_unload` (`A2`), tied address (`A3`) / data (`A4`) pins, dual-port contention (`A5`), uncontrollable RAM clock off-state (`A6`), async reset active in capture (`A7`), unobservable output (`A8`), missing bypass mux (`A11`), active chip enable during shift (`A12`), multi-write conflict (`A13`), async read feeding clock (`A14`), retention conflict (`A15`), and collar isolation conflict (`A18`).
2. **Library Assertions (`ASSERT1`–`ASSERT6`, `evaluate_assert_rules`):**
   - Evaluates `CellDef.attributes` assertions (`assert_shift`, `assert_capture`, `assert_pattern`, `mutex_pins`, `differential_pins`, `power_down_assert`) on instantiated primitives in `fm.gates`:
     - Emits `ASSERT1`–`ASSERT6` whenever shift/capture/constraint state violates declared cell assertions.
3. **Bus Contention, Feedback Loops & SDC Conflicts (`E1`–`E18`, `evaluate_e_rules`):**
   - Multi-driver & tri-state checks over `GateType.BUS` and `GateType.TSD` fanins:
     - `E1` (`Error`): Non-`TSD` multi-driver short on a `BUS`.
     - `E4` / `E10` (`Error`): **Pairwise ATPG Mutual-Exclusivity Solver** (`can_co_assert_pair(fm, en_a, en_b, ...)`) checks whether two `TSD` enable cones on a shared `BUS` can simultaneously evaluate to active `"1"` via Primary Inputs! When satisfiable (`SAT`), emits `E4`/`E10` with exact conflict enable `cone_gate_ids` (and clears when mutually exclusive e.g. `en` and `INV(en)`!).
     - `E7` (`Warning`): Shift-mode `Z` float (`all(en == "0")` without `add_bus_keepers` / `ZHOLD`).
     - `E8` / `E13` (`Error`): Bidirectional `INOUT` ports whose `OE` isn't gated off during shift (`E13`) or driven concurrently (`E8`).
     - `E3` / `E14` / `E17`: **Tarjan SCC Combinational Cycle Finder** on non-sequential gates (`E3`, plus `E17` async oscillation).
     - `E5` / `E18`: Checks `design.attributes["false_paths"]` / `multicycle_paths` vs. scan capture (`E5`) and `case_analysis` vs. `tied_signals` contradictions (`E18`).
4. **Timeplate Timing & Waveform Validation (`W1`–`W50`, `evaluate_w_rules`):**
   - Audits every `TimeplateSpec` in `ctx.procfile.timeplates`:
     - `W6` (`Error`, non-overridable): `period <= 0`.
     - `W1` (`Error`, non-overridable): `force_pi`, `measure_po`, `pulse.offset + pulse.width`, or any `offsets[...]` > `period` (or `< 0`).
     - `W2` (`Error`, non-overridable): `pulse.width <= 0` (trailing edge <= leading edge).
     - `W3` (`Error`, overridable): `offset <= measure_po <= offset + width` for any clock pulse (strobing inside clock pulse).
     - `W4` (`Warning`, overridable): `force_pi > measure_po` in same cycle.
     - `W5` (`Warning`, overridable): Clock pulse width narrower than minimum threshold (`width < max(1.0, period * 0.02)`).
     - `W7` (`Error`, non-overridable)–`W8` (`Error`, non-overridable): Invalid pulse `off_state` (`W7`) or overlapping same-polarity conflicting pulse windows without resolution (`W8`).
   - Enforces `drc_kb.json` `overridable` flag via existing `Session.set_drc_handling` (so `set_drc_handling W1 Warning` fails cleanly with `KB-003` while `set_drc_handling W3 Warning` and `set_drc_handling E4 Warning` succeed!).
5. **Power-Aware Intent Rules (`V1`–`V22`, `evaluate_v_rules`):**
   - Invokes `check_power_domains(ctx.design, power_intent, flat_model=ctx.flat_model, scan_modes=ctx.scan_modes)` cleanly when `power_domains` / `power_intent` metadata exists on `ctx.design`, converting `PowerCheckFinding` items (`V1`–`V6`) plus flat shift `V3`/`V4` checks into `DrcFindingSpec`s.
6. **X-Bounding Checks (`XB1`–`XB8`, `evaluate_xb_rules`):**
   - Runs forward BFS from X-generators (`GateType.TIEX`, unconstrained `GateType.RAM`, `non_scan` constant `X` flops, unmodeled blackboxes, `TSD` `Z`-nodes) toward compactor/MISR/EDT/`PO` observation sinks:
     - Stops cleanly if path crosses an active X-bounding gate (`AND(..., bound_en=0)` / `OR(..., bound_en=1)` / `MUX` controlled by `x_bounding_options` / `scan_en`).
     - Emits `XB1`–`XB8` when unbounded `X`/`Z` reaches an observation sink, or `XB2` when the bounding control pin is permanently tied inactive (`TIE0`/`TIE1` bypass disabled).

---

## 4. Planned Commands & `CommandDispatcher` Wiring

- Register `"A"`, `"ASSERT"`, `"E"`, `"W"`, `"V"`, and `"XB"` on `self.drc_engine` inside `CommandDispatcher.__init__`. (Ensure `SETUP -> ANALYSIS` gate in `_h_set_system_mode` remains scoped strictly to `G` and `P` rules; extended rules run on explicit `check_design_rules`, `-rule <family>`, and during pre-ATPG DRC signoff.)
- Bind switch schemas and handlers (honoring KB contexts & modes):
  - `add_write_controls`, `delete_write_controls` (`ctx=['dft -scan', 'patterns -scan', 'dft', 'patterns']`, `modes=['setup', 'analysis', 'insertion']`)
  - `add_tristate_busses`, `delete_tristate_busses`, `add_bus_keepers`, `delete_bus_keepers` (`ctx=['dft -scan', 'patterns -scan', 'dft']`, `modes=['setup', 'analysis']`)
  - `set_x_bounding_options`, `get_x_bounding_options`, `report_x_bounding` (`ctx=['dft -test_points', 'dft -logic_bist', 'patterns -logic_bist']`, `modes=['setup', 'analysis', 'insertion']`)

---

## 5. Planned Verification (`tests/test_phase41_extended_drc.py`)

1. **Bus Contention & ATPG Proof (`E1`–`E18`, `M051`):**
   - Shared `BUS` driven by two `TSD` drivers with independent enable PIs (`SAT` co-assert `1,1`) flags **`E4` / `E10`** (`Error`) + **`E7`** (shift float to `Z`), whereas mutually exclusive complementary enables (`en` and `!en`) pass **cleanly with 0 `E4`/`E10` errors**; bidirectional `OE` active during shift triggers **`E13`**; combinational feedback loop triggers **`E3`**.
2. **Timeplate Timing (`W1`–`W15`) & KB Overridability Gate (`M051`):**
   - Broken timeplate catches `W1`, `W2`, `W3`, `W4`, `W5`, `W6`; verifying `set_drc_handling W1 Warning` raises `KnowledgeBaseError` (`overridable=False`), while `set_drc_handling W3 Warning` and `set_drc_handling E4 Note` downgrade cleanly!
3. **RAM (`A`), Library Assertions (`ASSERT`), Power (`V`) & X-Bounding (`XB`) + Regression:**
   - Tests `A1`/`A5`/`A6`/`A11`, `ASSERT1`/`ASSERT4`, `V1`/`V2`/`V4`/`V6` on a multi-domain UPF design, `XB1`/`XB2`/`XB4`/`XB6` X-source propagation vs. gated bounding clearance, Tcl commands + mode checks, and full `python -m unittest discover -s tests -v`.
