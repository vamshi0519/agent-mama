"""Stage H Root-Cause Fault & Cone Analyzer (Phase 58, M072).

Implements ``analyze_fault`` root-cause diagnostics (``AU.PC`` / ``AU.CC`` /
``AU.TC`` / ``TI`` / ``BL`` / ``UU`` / ``RE`` / ``UC`` / ``UO`` / ``DS``),
SCOAP metrics (``CC0``, ``CC1``, ``CO``), and schematic controllability /
observability cone tracing.

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``. Must not import ``dft``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from agent_mama.atpg.bit_parallel_sim import _build_comb_topo_order, _dff_data_pin_index
from agent_mama.atpg.fault_manager import CollapseGroup
from agent_mama.atpg.podem import (
    _SingleFaultPodemSolver,
    compute_scoap,
)
from agent_mama.atpg.transition_atpg import (
    _TransitionPodemSolver,
    _build_transition_unrolled_context,
    _extract_active_sdc_exceptions,
)
from agent_mama.core.models import (
    Fault,
    FaultClass,
    FaultType,
    FlatModel,
    GateType,
    ScanMode,
)
from agent_mama.core.sdc_upf_parser import MappedExceptionCone
from agent_mama.errors import TessentCommandError


_INF_COST: int = 10**9


@dataclass(frozen=True, slots=True)
class FaultAnalysisReport:
    """Detailed root-cause and schematic cone report for a target fault (M072)."""

    hier_pin: str
    fault_type: FaultType
    fault_class: FaultClass
    gate_id: int
    pin_index: int
    gate_type: str
    cc0: int
    cc1: int
    co: int
    root_cause_code: str
    explanation: str
    recommendation: str
    controllability_cone: tuple[str, ...] = ()
    observability_cone: tuple[str, ...] = ()
    blocking_constraints: tuple[str, ...] = ()
    detected_pattern_id: int | None = None
    sample_cube: dict[str, str] = field(default_factory=dict)

    def format_report(self, *, show_cones: bool = True) -> str:
        """Render Tessent-style ``analyze_fault`` root-cause & schematic cone summary."""
        lines = [
            f"// Fault Analysis: {self.hier_pin} ({self.fault_type.value}) [gate={self.gate_id}:{self.gate_type}, pin_idx={self.pin_index}]",
            f"//   Fault Class     : {self.fault_class.value}",
            f"//   Root Cause      : {self.root_cause_code}",
            f"//   SCOAP Metrics   : CC0={_fmt_cost(self.cc0)}  CC1={_fmt_cost(self.cc1)}  CO={_fmt_cost(self.co)}",
            f"//   Explanation     : {self.explanation}",
            f"//   Recommendation  : {self.recommendation}",
        ]
        if self.detected_pattern_id is not None:
            lines.append(f"//   Detected Pattern: #{self.detected_pattern_id}")
        if self.blocking_constraints:
            lines.append(f"//   Blockers        : {', '.join(self.blocking_constraints)}")
        if self.sample_cube:
            cube_str = ", ".join(f"{k}={v}" for k, v in sorted(self.sample_cube.items())[:12])
            lines.append(f"//   Sample Cube     : {cube_str}")
        if show_cones:
            lines.append(f"//   Controllability Cone ({len(self.controllability_cone)}):")
            for item in self.controllability_cone[:20]:
                lines.append(f"     <- {item}")
            lines.append(f"//   Observability Cone ({len(self.observability_cone)}):")
            for item in self.observability_cone[:20]:
                lines.append(f"     -> {item}")
        return "\n".join(lines)


def _fmt_cost(val: int) -> str:
    return "INF" if val >= _INF_COST // 2 else str(val)


def _resolve_fault_target(
    pin: str,
    fault_type: FaultType,
    faults: Sequence[Fault],
    flat_model: FlatModel,
    collapse_groups: Sequence[CollapseGroup] = (),
    fault_id: int | None = None,
) -> Fault:
    target_norm = pin.strip()
    fid_lookup = fault_id
    if fid_lookup is None and target_norm.startswith("#") and target_norm[1:].isdigit():
        fid_lookup = int(target_norm[1:])
    if fid_lookup is not None:
        for f in faults:
            if f.fault_id == fid_lookup:
                return f

    exact: list[Fault] = [
        f
        for f in faults
        if f.fault_type == fault_type and f.hier_pin == target_norm
    ]
    if exact:
        return exact[0]

    if collapse_groups:
        by_fid = {f.fault_id: f for f in faults}
        for cg in collapse_groups:
            if cg.fault_type == fault_type and target_norm in cg.member_pins:
                rep = by_fid.get(cg.fault_id)
                if rep is not None:
                    return rep

    partial = [
        f
        for f in faults
        if f.fault_type == fault_type and (target_norm in f.hier_pin or f.hier_pin.endswith("/" + target_norm))
    ]
    if partial:
        return partial[0]

    # Fallback: resolve from FlatModel hierarchy index or gate names
    gid = flat_model.hier_to_gate_id.get(target_norm)
    if gid is None:
        inst_part = target_norm.rsplit("/", 1)[0] if "/" in target_norm else target_norm
        gid = flat_model.hier_to_gate_id.get(inst_part)
    if gid is None:
        for g in flat_model.gates:
            if target_norm in (g.name, g.hier_pin, g.hier_instance):
                gid = g.gate_id
                break
    if gid is None:
        raise TessentCommandError(
            f"Fault target '{pin}' ({fault_type.value}) not found in session fault list or flat model.",
            code="CMD-004",
        )
    same_gate = [f for f in faults if f.gate_id == gid and f.fault_type == fault_type]
    if same_gate:
        out_match = [f for f in same_gate if f.pin_index == -1]
        return out_match[0] if out_match else same_gate[0]
    fg = flat_model.gates[gid]
    return Fault(
        fault_id=-1,
        gate_id=gid,
        pin_index=-1,
        hier_pin=fg.hier_pin or fg.name,
        fault_type=fault_type,
        fault_class=FaultClass.ND,
    )


def _collect_schematic_cones(
    flat_model: FlatModel,
    root_gid: int,
    *,
    fixed_all: Mapping[int, str],
    scan_dffs: set[int],
    max_nodes: int = 32,
) -> tuple[tuple[str, ...], tuple[str, ...], set[int], set[int]]:
    """Trace backward controllability & forward observability schematic cones."""
    n = len(flat_model.gates)

    def _lbl(gid: int) -> str:
        g = flat_model.gates[gid]
        base = g.hier_pin or g.hier_instance or g.name
        tag = f"[{g.gate_type.value}]"
        if gid in fixed_all:
            tag += f"={fixed_all[gid]}"
        elif gid in scan_dffs:
            tag += "(SCAN)"
        return f"{base} {tag}"

    # Backward cone (stops at PI / TIE / DFF)
    ctrl_list: list[str] = []
    ctrl_ids: set[int] = set()
    q_bwd = [root_gid]
    while q_bwd and len(ctrl_list) < max_nodes:
        cur = q_bwd.pop(0)
        if cur in ctrl_ids or cur < 0 or cur >= n:
            continue
        ctrl_ids.add(cur)
        ctrl_list.append(_lbl(cur))
        cg = flat_model.gates[cur]
        if cg.gate_type not in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.DFF):
            for fi in cg.fanins:
                if fi not in ctrl_ids:
                    q_bwd.append(fi)

    # Forward cone (stops at PO / DFF)
    obs_list: list[str] = []
    obs_ids: set[int] = set()
    q_fwd = [root_gid]
    while q_fwd and len(obs_list) < max_nodes:
        cur = q_fwd.pop(0)
        if cur in obs_ids or cur < 0 or cur >= n:
            continue
        obs_ids.add(cur)
        obs_list.append(_lbl(cur))
        cg = flat_model.gates[cur]
        if cg.gate_type not in (GateType.PO, GateType.DFF) or cur == root_gid:
            for fo in cg.fanouts:
                if fo not in obs_ids:
                    q_fwd.append(fo)

    return tuple(ctrl_list), tuple(obs_list), ctrl_ids, obs_ids


def analyze_fault_target(
    flat_model: FlatModel,
    faults: Sequence[Fault],
    *,
    pin: str,
    fault_type: FaultType = FaultType.SA0,
    scan_modes: Sequence[ScanMode] = (),
    tied_pi_values: Mapping[str, str] | None = None,
    tied_gate_values: Mapping[int, str] | None = None,
    clock_off_states: Mapping[str, str] | None = None,
    input_constraints: Mapping[str, str] | None = None,
    cell_constraints: Mapping[str, str] | None = None,
    atpg_constraints: Sequence[object] = (),
    blocked_gate_ids: set[int] | frozenset[int] | None = None,
    mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
    abort_limit: int = 200,
    skewed_load: bool = False,
    collapse_groups: Sequence[CollapseGroup] = (),
    fault_id: int | None = None,
) -> FaultAnalysisReport:
    """Analyze exact blockers, SCOAP metrics, and cones for a target fault (M072)."""
    if not flat_model.gates:
        raise TessentCommandError("No flattened netlist available for analyze_fault.", code="CMD-004")

    fault = _resolve_fault_target(
        pin,
        fault_type,
        faults,
        flat_model,
        collapse_groups=collapse_groups,
        fault_id=fault_id,
    )
    fault_type = fault.fault_type
    fg = flat_model.gates[fault.gate_id]
    n_gates = len(flat_model.gates)

    pi_ids = [int(g) for g in flat_model.pi_ids]
    scan_dffs_list: list[int] = [
        int(dg)
        for sm in scan_modes
        for ch in sm.chains
        for dg in ch.element_gate_ids
        if 0 <= int(dg) < n_gates
    ]
    if not scan_dffs_list and not scan_modes:
        scan_dffs_list = [int(g) for g in flat_model.dff_ids]
    scan_dff_set = set(scan_dffs_list)

    obs_pos = [int(g) for g in flat_model.po_ids]
    obs_dff_dp: dict[int, int] = {}
    obs_dff_srcs: list[int] = []
    for dg in scan_dffs_list:
        dp = _dff_data_pin_index(flat_model, dg)
        if dp >= 0:
            obs_dff_dp[dg] = dp
            obs_dff_srcs.append(flat_model.gates[dg].fanins[dp])

    fixed_all: dict[int, str] = dict(tied_gate_values or {})
    fixed_unc: dict[int, str] = {}
    for g in flat_model.gates:
        if g.gate_type == GateType.TIE0:
            fixed_all[g.gate_id] = "0"
            fixed_unc[g.gate_id] = "0"
        elif g.gate_type == GateType.TIE1:
            fixed_all[g.gate_id] = "1"
            fixed_unc[g.gate_id] = "1"

    pi_name_to_gid: dict[str, int] = {}
    for gid in pi_ids:
        pg = flat_model.gates[gid]
        pi_name_to_gid[pg.name] = gid
        if pg.hier_pin:
            pi_name_to_gid[pg.hier_pin] = gid
    for cn, cv in dict(clock_off_states or {}).items():
        gid = pi_name_to_gid.get(cn)
        if gid is not None and str(cv) in ("0", "1"):
            fixed_all[gid] = str(cv)
            fixed_unc[gid] = str(cv)
    for pn, pv in dict(tied_pi_values or {}).items():
        gid = pi_name_to_gid.get(pn)
        if gid is not None and str(pv) in ("0", "1"):
            fixed_all[gid] = str(pv)

    scoap = compute_scoap(
        flat_model,
        obs_pos=obs_pos,
        obs_dff_data_srcs=obs_dff_srcs,
        fixed_values=fixed_all,
    )
    cc0 = scoap.cc0[fault.gate_id]
    cc1 = scoap.cc1[fault.gate_id]
    co = scoap.co[fault.gate_id]
    if fault.pin_index >= 0 and fault.pin_index < len(fg.fanins):
        src_gid = fg.fanins[fault.pin_index]
        if 0 <= src_gid < n_gates:
            cc0 = scoap.cc0[src_gid]
            cc1 = scoap.cc1[src_gid]

    ctrl_cone, obs_cone, ctrl_ids, obs_ids = _collect_schematic_cones(
        flat_model,
        fault.gate_id,
        fixed_all=fixed_all,
        scan_dffs=scan_dff_set,
    )

    # Include sensitization (side-input) backward cones of gates in the observability cone
    obs_sens_ids: set[int] = set()
    q_sens = [fi for og in obs_ids for fi in flat_model.gates[og].fanins]
    while q_sens and len(obs_sens_ids) < 256:
        cur = q_sens.pop(0)
        if cur in obs_sens_ids or cur < 0 or cur >= n_gates:
            continue
        obs_sens_ids.add(cur)
        for fi in flat_model.gates[cur].fanins:
            if fi not in obs_sens_ids:
                q_sens.append(fi)

    # Identify blocking constraints touching the fault's cones (controllability, observability, and side-input sensitization)
    blockers: list[str] = []
    has_pc = False
    has_cc = False
    has_tc = False
    cone_union = ctrl_ids | obs_ids | obs_sens_ids

    for pname, pval in dict(input_constraints or {}).items():
        gid = pi_name_to_gid.get(pname)
        if gid is None or gid in cone_union:
            blockers.append(f"input_constraint({pname}={pval})")
            has_pc = True

    for spec in atpg_constraints:
        sig = getattr(spec, "signal", str(spec))
        val = getattr(spec, "value", "?")
        gid = pi_name_to_gid.get(sig) or flat_model.hier_to_gate_id.get(sig)
        if gid is None or gid in cone_union:
            blockers.append(f"atpg_constraint({sig}={val})")
            has_pc = True

    for cname, cval in dict(cell_constraints or {}).items():
        gid = flat_model.hier_to_gate_id.get(cname)
        if gid is None or gid in cone_union:
            blockers.append(f"cell_constraint({cname}={cval})")
            has_cc = True

    active_excs = _extract_active_sdc_exceptions(mapped_sdc_exceptions, True)
    for exc in active_excs:
        if fault.gate_id in exc.cone or (obs_ids & exc.ends):
            blockers.append(f"sdc_{exc.kind}({exc.exception_id})")
            has_tc = True

    topo_order, topo_rank = _build_comb_topo_order(flat_model)
    controllable_pis = set(pi_ids) - set(fixed_all)
    controllable_dffs = set(scan_dff_set) - set(fixed_all)

    sample_cube: dict[str, str] = {}
    root_code = fault.fault_class.value
    eff_class = fault.fault_class
    explanation = ""
    recommendation = ""

    has_obs_endpoint = bool(
        (obs_ids & set(obs_pos))
        or (obs_ids & set(obs_dff_srcs))
        or (fault.gate_id in scan_dff_set)
    )

    line_gid = fault.gate_id
    if fault.pin_index >= 0 and fault.pin_index < len(fg.fanins):
        line_gid = fg.fanins[fault.pin_index]
    tied_line_val = fixed_all.get(line_gid)
    # Only treat as permanent TI if not purely driven by input/cell/ATPG constraints (which are AU.PC/AU.CC)
    permanent_tied_gids = set(fixed_unc) | set(tied_gate_values or ())
    for pn in dict(tied_pi_values or {}):
        pgid = pi_name_to_gid.get(pn)
        if pgid is not None:
            permanent_tied_gids.add(pgid)
    is_tied_ti = (
        line_gid in permanent_tied_gids
        and (
            (tied_line_val == "0" and fault_type in (FaultType.SA0, FaultType.STR))
            or (tied_line_val == "1" and fault_type in (FaultType.SA1, FaultType.STF))
        )
    )

    # Determine concrete diagnosis via direct class checks + constrained vs unconstrained solver probe
    if fault.fault_class == FaultClass.TI or is_tied_ti:
        root_code = "TI"
        eff_class = FaultClass.TI
        explanation = f"Fault site '{fault.hier_pin}' is permanently tied to a constant logic level by TIE0/TIE1 or static learning."
        recommendation = "Check tied signals / static constant gates if this fault should toggle functionally."
    elif fault.fault_class == FaultClass.UU or not has_obs_endpoint:
        root_code = "UU"
        eff_class = FaultClass.UU
        explanation = f"Pin '{fault.hier_pin}' has no structural path to any observable PO or scan-cell capture input."
        recommendation = "Verify net connectivity, scan insertion coverage, or add an observation test point."
    elif fault.fault_class == FaultClass.BL or (blocked_gate_ids and fault.gate_id in blocked_gate_ids):
        root_code = "BL"
        eff_class = FaultClass.BL
        explanation = f"Propagation cone of '{fault.hier_pin}' is structurally blocked by static learning implications."
        recommendation = "Inspect upstream constant side inputs or test-enable gating feeding this cone."
    elif fault.fault_type in (FaultType.STR, FaultType.STF):
        # Transition fault probe
        ctx_t = _build_transition_unrolled_context(
            flat_model,
            scheme="los" if skewed_load else "loc",
            hold_pi=False,
            scan_modes=scan_modes,
            fixed_base=fixed_all,
        )
        solver_t = _TransitionPodemSolver(
            ctx_t,
            fault,
            active_exceptions=active_excs,
            abort_limit=abort_limit,
        )
        ok_t, ab_t, bts_t = solver_t.solve()
        if ok_t:
            eff_class = fault.fault_class if fault.fault_class == FaultClass.DS else FaultClass.ND
            root_code = eff_class.value
            explanation = (
                f"Transition fault '{fault.hier_pin}' ({fault_type.value}) is solvable across V1->V2 in {bts_t} backtrack(s)."
            )
            recommendation = "Run create_patterns under set_fault_type transition (LOC/LOS) to retain this vector."
        elif ab_t:
            if fault.fault_class in (FaultClass.UC, FaultClass.UO):
                eff_class = fault.fault_class
            else:
                eff_class = FaultClass.UO if solver_t.ever_excited else FaultClass.UC
            root_code = eff_class.value
            explanation = f"Transition PODEM aborted after {bts_t} backtracks (excited={eff_class == FaultClass.UO})."
            recommendation = "Increase set_abort_limit or enable set_skewed_load on (LOS)."
        elif solver_t.blocked_by_sdc or (has_tc and fault.fault_class == FaultClass.AU_TC):
            eff_class = FaultClass.AU_TC
            root_code = "AU.TC"
            explanation = f"Observation endpoints for '{fault.hier_pin}' are masked by active SDC false_path/multicycle_path exceptions."
            recommendation = "Expected when timing exceptions guard multi-cycle/false paths; clear/relax SDC to test."
        elif has_cc:
            eff_class = FaultClass.AU_CC
            root_code = "AU.CC"
            explanation = f"Blocked by active cell constraints ({', '.join(b for b in blockers if 'cell_constraint' in b)})."
            recommendation = "Remove or relax matching add_cell_constraints entries to recover testability."
        elif has_pc:
            eff_class = FaultClass.AU_PC
            root_code = "AU.PC"
            explanation = f"Blocked by active pin/ATPG constraints ({', '.join(b for b in blockers if 'constraint' in b)})."
            recommendation = "Remove or relax matching add_atpg_constraints / add_input_constraints."
        else:
            scheme_lbl = "LOS" if skewed_load else "LOC"
            eff_class = FaultClass.RE
            root_code = "RE"
            explanation = f"No 2-frame transition cube exists for '{fault.hier_pin}' (structurally redundant in {scheme_lbl})."
            recommendation = (
                "Try set_skewed_load off (LOC) or exclude as structural redundancy."
                if skewed_load
                else "Try set_skewed_load on (LOS) if shift launch is supported, or exclude as structural redundancy."
            )
    else:
        # Stuck-at PODEM probe (constrained vs unconstrained)
        solver_c = _SingleFaultPodemSolver(
            flat_model=flat_model,
            fault=fault,
            topo_order=topo_order,
            topo_rank=topo_rank,
            scoap=scoap,
            controllable_pis=controllable_pis,
            controllable_dffs=controllable_dffs,
            obs_pos=obs_pos,
            obs_dff_data_pin=obs_dff_dp,
            fixed_values=fixed_all,
            abort_limit=abort_limit,
            deadline=None,
            use_unique_sensitization=True,
        )
        ok_c, ab_c, bts_c = solver_c.solve()
        if ok_c:
            for gid, val in sorted(solver_c.solved_pi.items()):
                sample_cube[flat_model.gates[gid].hier_pin or flat_model.gates[gid].name] = val
            for gid, val in sorted(solver_c.solved_dff.items()):
                sample_cube[flat_model.gates[gid].hier_instance or flat_model.gates[gid].name] = val
            eff_class = FaultClass.DS if fault.fault_class == FaultClass.DS else FaultClass.ND
            root_code = eff_class.value
            if fault.fault_class == FaultClass.DS:
                explanation = f"Fault '{fault.hier_pin}' ({fault_type.value}) was detected by pattern #{fault.detected_pattern_id} ({bts_c} backtracks)."
                recommendation = "No action needed; fault is detected."
            else:
                explanation = f"Fault '{fault.hier_pin}' ({fault_type.value}) is deterministically testable in {bts_c} backtrack(s)."
                recommendation = "Run create_patterns -auto with deterministic PODEM enabled to generate this vector."
        elif ab_c:
            if fault.fault_class in (FaultClass.UC, FaultClass.UO):
                eff_class = fault.fault_class
            else:
                eff_class = FaultClass.UO if solver_c.ever_excited else FaultClass.UC
            root_code = eff_class.value
            if eff_class == FaultClass.UO:
                explanation = f"PODEM excited '{fault.hier_pin}' to D/D' but exhausted abort_limit={abort_limit} before reaching an observation endpoint."
                recommendation = "Increase set_abort_limit or insert an observe test point downstream."
            else:
                explanation = f"PODEM exhausted abort_limit={abort_limit} while justifying excitation of '{fault.hier_pin}'."
                recommendation = "Increase set_abort_limit or insert a control test point in the backward cone."
        else:
            # Unsatisfiable search space: test unconstrained vs constrained
            unc_ok = False
            if fixed_all != fixed_unc or has_pc or has_cc:
                unc_scoap = compute_scoap(
                    flat_model,
                    obs_pos=obs_pos,
                    obs_dff_data_srcs=obs_dff_srcs,
                    fixed_values=fixed_unc,
                )
                solver_u = _SingleFaultPodemSolver(
                    flat_model=flat_model,
                    fault=fault,
                    topo_order=topo_order,
                    topo_rank=topo_rank,
                    scoap=unc_scoap,
                    controllable_pis=set(pi_ids) - set(fixed_unc),
                    controllable_dffs=set(scan_dff_set) - set(fixed_unc),
                    obs_pos=obs_pos,
                    obs_dff_data_pin=obs_dff_dp,
                    fixed_values=fixed_unc,
                    abort_limit=abort_limit,
                    deadline=None,
                    use_unique_sensitization=True,
                )
                unc_ok, _, _ = solver_u.solve()

            if unc_ok and has_cc:
                eff_class = FaultClass.AU_CC
                root_code = "AU.CC"
                explanation = f"Testable structurally when relaxed, but blocked by cell constraint(s): {', '.join(blockers)}."
                recommendation = "Review or clear add_cell_constraints on this instance if test coverage is required."
            elif unc_ok and has_pc:
                eff_class = FaultClass.AU_PC
                root_code = "AU.PC"
                explanation = f"Testable structurally when relaxed, but blocked by pin/ATPG constraint(s): {', '.join(blockers)}."
                recommendation = "Review or delete blocking add_atpg_constraints / add_input_constraints."
            elif unc_ok and has_tc:
                eff_class = FaultClass.AU_TC
                root_code = "AU.TC"
                explanation = f"Blocked by timing/SDC exception constraints: {', '.join(blockers)}."
                recommendation = "Intentional masking from active SDC exception."
            elif has_tc and fault.fault_class == FaultClass.AU_TC:
                eff_class = FaultClass.AU_TC
                root_code = "AU.TC"
                explanation = f"Blocked by timing/SDC exception constraints: {', '.join(blockers)}."
                recommendation = "Intentional masking from active SDC exception."
            else:
                eff_class = FaultClass.RE
                root_code = "RE"
                explanation = (
                    f"Structurally redundant fault at '{fault.hier_pin}' ({fault_type.value}): "
                    "no unconstrained excitation+propagation assignment exists (reconvergent redundancy or untestable control pin)."
                )
                recommendation = "Safe structural redundancy (RE); excluded from testable denominator."

    return FaultAnalysisReport(
        hier_pin=fault.hier_pin,
        fault_type=fault_type,
        fault_class=eff_class,
        gate_id=fault.gate_id,
        pin_index=fault.pin_index,
        gate_type=fg.gate_type.value,
        cc0=cc0,
        cc1=cc1,
        co=co,
        root_cause_code=root_code,
        explanation=explanation,
        recommendation=recommendation,
        controllability_cone=ctrl_cone,
        observability_cone=obs_cone,
        blocking_constraints=tuple(blockers),
        detected_pattern_id=fault.detected_pattern_id,
        sample_cube=sample_cube,
    )


__all__ = [
    "FaultAnalysisReport",
    "analyze_fault_target",
]
