# Phase 56 Implementation Plan: Transition Delay ATPG (LOC & LOS) & SDC Exception Masking

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Phase:** Phase 56 — Transition Delay ATPG (LOC & LOS) & SDC Exception Masking
> **Milestones Covered:** `M070`
> **Status:** Completed (`python -m unittest discover -s tests` passed)
> **Primary Modules:** `agent_mama/atpg/transition_atpg.py`, `agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`

---

## 1. Goal & Scope

Implement Stage H's **At-Speed Transition Delay ATPG Engine (`STR` / `STF`)** under `agent_mama/atpg/transition_atpg.py` and integrate it into `AtpgEngine` and `CommandDispatcher` (**Milestone M070**):
1. **2-Frame Transition Semantics (`FaultType.STR` / `FaultType.STF`):**
   - **Launch frame (`t = 0`, initialization `V1`):** Establish initial logic state at fault site `fgid`/`fpin` (`"0"` for `STR` / slow-to-rise; `"1"` for `STF` / slow-to-fall) with **zero fault effect yet injected at `t = 0`**, driven either from scan-chain initial shift state (`scan_loads`) + frame-0 `PI`s.
   - **Capture frame (`t = 1`, launch-to-capture `V2`):** Advance sequential elements according to the active transition scheme, excite the opposite value at the fault site (`"1"` for `STR`, `"0"` for `STF`) producing `D`/`D'` at `t = 1`, and propagate the transition fault effect to an observable `PO` or capture scan `DFF` `D`-pin at end of frame `1`.
2. **Launch-on-Capture (`LOC` / Broadside) & Launch-on-Shift (`LOS` / `set_skewed_load on`):**
   - **LOC (`PatternType.LOC_TRANSITION`):** Frame `1` scan `DFF`s (`Q` values) take their **functional capture response** (`DFF` `D` = functional path under `ts_se = 0` computed from frame `0`), modeling functional broadside launch + at-speed capture.
   - **LOS (`PatternType.LOS_TRANSITION`, `set_skewed_load on`):** Frame `1` scan `DFF`s (`Q` values) take the **last serial shift-by-1 value** (`chain[i](t=1) = chain[i-1](t=0)`, with `chain[0](t=1)` driven from `scan_in` bit or extra shift bit!) modeling launch during final shift pulse (`ts_se = 1` at launch cycle -> `0` before capture).
3. **`set_transition_holdpi` & Named Capture Procedures (`NCP`):**
   - When `transition_holdpi == True` (`on`), force primary inputs identical across `V1` and `V2` (`pi_values(t=1) == pi_values(t=0)`); when `off`, allow `PI` transitions between launch and capture.
   - Honor configured Named Capture Procedures (`ProcfileManager.document.capture_procedures`, `set_capture_procedure`, `report_capture_procedures`), respecting custom clock pulse order / capture cycle procedure metadata on generated `Pattern.procedure_name` and `Pattern.capture_clocks`.
4. **SDC Exception Masking (`read_sdc`, `add_false_paths`, `add_multicycle_paths`):**
   - Consume `MappedExceptionCone` mappings from `SdcManager.map_to_flat_model(flat_model)`:
     - Mask observation endpoints (`end_gate_ids` / downstream strobe POs & capture scan DFFs when `mask_strobe == True` on false paths and `cycles > 1` multicycle paths launched/captured in 1 at-speed cycle) so masked endpoints strobe `X` and cannot credit fault detection!
     - Prevent solver propagation through `blocked_cone_gate_ids` / `end_gate_ids` of active exceptions, reclassifying faults whose ONLY launch-capture paths are masked by SDC exceptions cleanly as **`FaultClass.AU`** (`AU_TC` / `AU_PC`) rather than false `DS` or `RE`.

> **Layering Constraint:** `agent_mama/atpg/transition_atpg.py` remains strictly Layer 2 (imports Python stdlib, Layer 0 `errors`, Layer 1 `core` including `MappedExceptionCone` / `SdcManager`, and sibling `atpg` modules; zero imports from `dft`, `sim`, `shell`, `agents`, or `ui`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Transition Configuration & SDC Masking Context (`agent_mama/atpg/transition_atpg.py`)
1. Define configuration & report dataclasses:
   - `TransitionAtpgOptions`:
     - `mode: str = "loc"` (`"loc"` | `"los"` | `"both"`, controlled by `set_skewed_load on|off` or explicit mode switch).
     - `skewed_load: bool = False` (`set_skewed_load on|off`).
     - `hold_pi: bool = False` (`set_transition_holdpi on|off`).
     - `sdc_masking: bool = True` (`get_atpg_sdc_masking`).
     - `capture_procedure: str | None = None` (`set_capture_procedure` binding).
     - `launch_capture_ratio: int = 1` (`get_atpg_launch_capture_ratio`).
     - `abort_limit: int = 200`, `max_patterns: int = 0`, `cpu_time_limit: float = 0.0`, `x_fill_mode: str = "random"`, `seed: int = 1`.
   - `TransitionRunResult` (`patterns: list[Pattern]`, `detected_ds: int`, `possible_detected_pt: int`, `untestable_au: int`, `redundant_re: int`, `aborted_uc: int`, `aborted_uo: int`, `masked_paths_count: int`, `total_backtracks: int`, `statistics: FaultStatistics | None`).
2. Implement `_build_sdc_mask_context(flat_model, mapped_cones, scan_dffs, dff_d_pins)`:
   - From active `MappedExceptionCone` entries (`mask_strobe == True`, covering `false_path` and `multicycle_path` with `cycles >= 2`):
     - Compute per-fault / per-endpoint observation masks: mark `end_gate_ids` (and any `blocked_cone_gate_ids` reachable solely along exception `-from -> -through -> -to` pairs!) as masked endpoints (`X`-strobed in capture frame `1`) and avoid routing fault propagation along exception-only edges.

### Step 2: 2-Frame `LOC` / `LOS` Solver & Transition Fault Simulator (`agent_mama/atpg/transition_atpg.py`)
1. **2-Frame Transition Unroller (`_build_transition_unrolled_context`):**
   - Construct 2-frame DAG (`t = 0` launch init `V1`, `t = 1` capture `V2`):
     - **`hold_pi = True`:** Wire `V2` PI gates directly as aliases/buffers of `V1` PI gates (shared controllable PIs), enforcing strict `V1 == V2` primary input hold during PODEM branching!
     - **`LOC` (`skewed_load = False`):** Frame `1` scan `DFF` outputs driven by functional `DFF` capture inputs (`src(t=0)` through combinational/scan-mux with `scan_enable` constrained off at `t=0->1` capture if muxed, or functional `D` path). Note: cleanly resolve functional `D` even across `GEN_SDFF` (`u_f0/mux_2` selecting `D` when `SE=0`!).
     - **`LOS` (`skewed_load = True`):** Frame `1` scan `DFF` `chain[i]` output driven by previous chain element `chain[i-1]` at frame `0` (with `chain[0]` driven by an extra `scan_in` controllable bit at shift cycle `t=0` and `scan_enable` held at shift value for launch!).
2. **Transition 5-Value Solver (`_TransitionPodemSolver`):**
   - Requires **both**:
     1) **V1 Initialization at `t = 0`:** Fault site's good value at frame `0` equals initial level (`"0"` for `STR`, `"1"` for `STF`, no `D`/`D'` fault effect at `t=0`).
     2) **V2 Excitation + Propagation at `t = 1`:** Fault site at frame `1` attains opposite good value (`"1"` for `STR`, `"0"` for `STF`) generating `D` (`STR` fault stays `0`!) or `D'` (`STF` fault stays `1`!), propagating at frame `1` to an unmasked `PO` or unmasked capture scan `DFF` `D`-input!
   - Distributes `hold_pi`, `LOC`/`LOS`, `atpg_constraints`, and `SDC` endpoint masks seamlessly; proves `AU` (`FaultClass.AU_TC` when masked by SDC exception or `AU_PC` when blocked by ATPG constraint, else `RE`), and classifies aborts as `UC`/`UO`.
3. **2-Frame Transition Fault Simulator (`simulate_transition_patterns`):**
   - Simulates emitted `PatternType.LOC_TRANSITION` / `PatternType.LOS_TRANSITION` (`cycles=2`, `frames=(V1, V2)`) vectors cleanly across `V1 -> V2`:
     - Evaluates good & faulty machines under `STR`/`STF` rule (`STR` behaves fault-free at `t=0`, AND stays `0` at `t=1` iff site initialized to `0` at `t=0` or slow-to-rise transition occurred at `(t=0 -> t=1)`; symmetrically `STF` stays `1` at `t=1` iff `t=0` was `1` or transition `1 -> 0` attempted!).
     - Masks any SDC-masked observation strobes (`PO`s and capture scan `DFF`s in exception masks force `X` comparison so masked faults are NEVER falsely credited `DS`).
     - Populates expected `po_expected`, `frames[t]["po_expected"]`, `scan_unloads`, `capture_clocks`, and `procedure_name`.

### Step 3: `AtpgEngine` Integration & Shell Commands (`agent_mama/atpg/atpg_engine.py`, `agent_mama/atpg/__init__.py`, `agent_mama/shell/dispatcher.py`)
1. Extend `AtpgOptions` (`transition: TransitionAtpgOptions`) and `AtpgRunReport` (`transition_result: TransitionRunResult | None`):
   - In `AtpgEngine.create_patterns(...)`, accept `fault_type`, `mapped_sdc_exceptions: Sequence[MappedExceptionCone] = ()`, and `capture_procedure_name: str | None = None`:
     - When `fault_type == FaultType.TRANSITION` (converting/targeting active `STR` + `STF` faults created by `FaultManager(fault_type="transition")`), dispatch `TransitionAtpgGenerator` (`LOC` and/or `LOS`), appending a `"Transition"` (`LOC`/`LOS`) `AtpgProgressRow` and keeping `ChainTest` intact!
2. Extend `CommandDispatcher` (`_EXTRA_SWITCH_SPECS` & `_handlers`) in `agent_mama/shell/dispatcher.py`:
   - `set_skewed_load` (`on | off | -on | -off`) & `get_skewed_load`
   - `set_transition_holdpi` (`on | off | -on | -off`) & `get_transition_holdpi`
   - `get_atpg_transition_mode`, `get_atpg_launch_capture_ratio`, `get_atpg_sdc_masking`
   - Ensure `_h_set_fault_type` supports `transition` seamlessly (`self.atpg_engine.options`, `self.fault_manager`), `_collect_atpg_context_maps` maps `self.sdc.map_to_flat_model(flat_model)` when exceptions exist, and `_h_simulate_patterns` invokes `simulate_transition_patterns` when faults/patterns are `transition` (`STR`/`STF`, `LOC_TRANSITION`/`LOS_TRANSITION`)!
3. Export `TransitionAtpgGenerator`, `TransitionAtpgOptions`, `TransitionRunResult`, and `simulate_transition_patterns` from `agent_mama/atpg/__init__.py`.

### Step 4: Verification (`tests/test_phase56_transition_atpg.py`) & Regression
1. **LOC Transition ATPG (`M070`):**
   - Scan-inserted combinational+flop circuit (`create_faults` under `set_fault_type transition`): verify `set_skewed_load off` generates valid 2-cycle `PatternType.LOC_TRANSITION` vectors (`0->1` `STR` and `1->0` `STF`), checking `V1 -> V2` functional launch + capture transitions via `simulate_transition_patterns`.
2. **LOS Transition ATPG (`M070`):**
   - Design needing scan-shift launch (where functional capture alone cannot launch required `V1->V2` pattern, while serial shift `chain[i-1] -> chain[i]` succeeds): verify `set_skewed_load on` generates `PatternType.LOS_TRANSITION` patterns and achieves high `DS` coverage cleanly.
3. **`set_transition_holdpi` & Named Capture Procedures (`NCP`):**
   - Verify `set_transition_holdpi on` enforces `V2.pi_values == V1.pi_values` across all emitted patterns and flags PI-transition-only paths cleanly (`RE`/`AU`); verify `set_capture_procedure` binds `procedure_name` and clock order cleanly onto patterns.
4. **SDC Exception Masking (`M070`):**
   - Load `.sdc` via `read_sdc` and add explicit exceptions via `add_false_paths` and `add_multicycle_paths`: verify exception cones strobe-mask downstream endpoints (`FaultClass.AU`, NOT false `DS`), and dropping exceptions recovers `DS`.
5. **End-to-End Shell & Regression:**
   - Run full `dft -scan` -> `patterns -scan` (`set_fault_type transition`, `read_sdc`, `set_skewed_load`, `create_patterns -auto`, `simulate_patterns`, `report_fault_classes`, `report_patterns -summary`) + `test_phase01_architecture.py` + `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/atpg/transition_atpg.py` (new)
- `agent_mama/atpg/atpg_engine.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase56_transition_atpg.py` (new)
