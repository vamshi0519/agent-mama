"""Stage H At-Speed Transition Delay ATPG Engine (Phase 56, M070).

Implements 2-frame (``V1`` launch init -> ``V2`` capture) 5-value PODEM ATPG
and persistent transition fault simulation for Slow-to-Rise (``FaultType.STR``)
and Slow-to-Fall (``FaultType.STF``) faults under:
- **Launch-on-Capture (`LOC` / Broadside):** ``PatternType.LOC_TRANSITION``
- **Launch-on-Shift (`LOS` / Skewed-Load):** ``PatternType.LOS_TRANSITION``
- **`set_transition_holdpi`:** enforces ``V1.pi_values == V2.pi_values``
- **Named Capture Procedures (`NCP`):** attaches capture procedure & clock order
- **SDC Exception Masking:** respects ``MappedExceptionCone`` (`false_path` /
  ``multicycle_path`) by masking launched/exception strobe endpoints so blocked
  paths are classified ``FaultClass.AU_TC`` instead of false ``DS``.

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``. Must not import ``dft``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
import time
from typing import Any, Mapping, Sequence

from agent_mama.atpg.bit_parallel_sim import _build_comb_topo_order, _dff_data_pin_index, eval_gate_scalar
from agent_mama.atpg.podem import (
    ScoapMetrics,
    _combine_gf,
    _controlling_value,
    _eval_v5_gate,
    _gate_inversion,
    _non_controlling_value,
    _v5_faulty,
    _v5_good,
    compute_scoap,
)
from agent_mama.core.models import (
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatModel,
    GateType,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
)
from agent_mama.core.sdc_upf_parser import MappedExceptionCone
from agent_mama.errors import TessentCommandError


# =============================================================================
# Configuration & Summary Models
# =============================================================================


@dataclass(slots=True)
class TransitionAtpgOptions:
    """Configuration for Stage H transition delay ATPG (LOC / LOS + SDC masking)."""

    mode: str = "loc"  # loc | los | both
    skewed_load: bool = False  # set_skewed_load on|off -> los
    hold_pi: bool = False  # set_transition_holdpi on|off
    sdc_masking: bool = True  # get_atpg_sdc_masking
    capture_procedure: str | None = None
    capture_clocks: tuple[str, ...] = ()
    launch_capture_ratio: int = 1
    abort_limit: int = 200
    max_patterns: int = 0
    cpu_time_limit: float = 0.0
    x_fill_mode: str = "random"  # random | 0 | 1 | X
    seed: int = 1

    def __post_init__(self) -> None:
        self.mode = str(self.mode).strip().lower()
        if self.mode not in ("loc", "los", "both"):
            raise TessentCommandError(
                f"Invalid transition mode '{self.mode}'; expected loc, los, or both.",
                code="CMD-005",
            )
        if self.skewed_load and self.mode == "loc":
            self.mode = "los"
        elif not self.skewed_load and self.mode == "los":
            self.skewed_load = True
        self.abort_limit = int(self.abort_limit)
        self.max_patterns = int(self.max_patterns)
        self.cpu_time_limit = float(self.cpu_time_limit)
        self.launch_capture_ratio = max(1, int(self.launch_capture_ratio))
        self.x_fill_mode = str(self.x_fill_mode).strip().lower()
        if self.x_fill_mode == "x":
            self.x_fill_mode = "X"
        if self.abort_limit < 0:
            raise TessentCommandError("Invalid -abort_limit; must be >= 0.", code="CMD-005")
        if self.x_fill_mode not in ("random", "0", "1", "X"):
            raise TessentCommandError(f"Invalid x_fill_mode '{self.x_fill_mode}'.", code="CMD-005")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "skewed_load": self.skewed_load,
            "hold_pi": self.hold_pi,
            "sdc_masking": self.sdc_masking,
            "capture_procedure": self.capture_procedure,
            "capture_clocks": list(self.capture_clocks),
            "launch_capture_ratio": self.launch_capture_ratio,
            "abort_limit": self.abort_limit,
            "max_patterns": self.max_patterns,
            "cpu_time_limit": self.cpu_time_limit,
            "x_fill_mode": self.x_fill_mode,
            "seed": self.seed,
        }


@dataclass(slots=True)
class TransitionRunResult:
    """Aggregated outcome from transition delay ATPG or simulation (M070)."""

    patterns: list[Pattern] = field(default_factory=list)
    detected_ds: int = 0
    possible_detected_pt: int = 0
    untestable_au: int = 0
    redundant_re: int = 0
    aborted_uc: int = 0
    aborted_uo: int = 0
    masked_paths_count: int = 0
    total_backtracks: int = 0
    statistics: FaultStatistics | None = None


# =============================================================================
# SDC Exception Masking Helpers
# =============================================================================


@dataclass(frozen=True, slots=True)
class _ActiveSdcException:
    exception_id: str
    kind: str
    cycles: int | None
    starts: frozenset[int]
    ends: frozenset[int]
    cone: frozenset[int]


def _extract_active_sdc_exceptions(
    mapped_cones: Sequence[MappedExceptionCone],
    sdc_masking: bool,
) -> list[_ActiveSdcException]:
    if not sdc_masking or not mapped_cones:
        return []
    active: list[_ActiveSdcException] = []
    for mc in mapped_cones:
        if not mc.mask_strobe or mc.resolved_paths_count <= 0:
            continue
        if mc.kind == "multicycle_path" and mc.cycles is not None and mc.cycles < 2:
            continue
        active.append(
            _ActiveSdcException(
                exception_id=mc.exception_id,
                kind=mc.kind,
                cycles=mc.cycles,
                starts=frozenset(mc.start_gate_ids),
                ends=frozenset(mc.end_gate_ids),
                cone=frozenset(mc.blocked_cone_gate_ids),
            )
        )
    return active


def _build_scan_topology(
    flat_model: FlatModel,
    scan_modes: Sequence[ScanMode],
) -> tuple[list[ScanChain], dict[int, tuple[str, int]], set[int], dict[int, int], set[str]]:
    """Return ordered chains, chain-slot map, scan DFF set, shift predecessors, and SE pin names."""
    chains: list[ScanChain] = [ch for sm in scan_modes for ch in sm.chains if len(ch.element_gate_ids) > 0]
    dff_chain_loc: dict[int, tuple[str, int]] = {}
    scan_dffs: set[int] = set()
    shift_pred: dict[int, int] = {}  # dff_gid -> predecessor dff_gid or -1 (chain[0] from scan_in)
    se_names: set[str] = set()

    for ch in chains:
        if ch.scan_enable:
            se_names.add(ch.scan_enable)
        prev_dg = -1
        for pos, dg in enumerate(ch.element_gate_ids):
            dg_i = int(dg)
            dff_chain_loc[dg_i] = (ch.name, pos)
            scan_dffs.add(dg_i)
            shift_pred[dg_i] = prev_dg
            prev_dg = dg_i

    if not scan_dffs:
        for gid in flat_model.dff_ids:
            dg_i = int(gid)
            scan_dffs.add(dg_i)
            shift_pred[dg_i] = -1

    return chains, dff_chain_loc, scan_dffs, shift_pred, se_names


# =============================================================================
# 2-Frame Transition Fault Simulator (LOC & LOS + SDC Strobe Masking)
# =============================================================================


def simulate_transition_patterns(
    flat_model: FlatModel,
    faults: Sequence[Fault],
    patterns: Sequence[Pattern] | PatternSet,
    *,
    pi_order: Sequence[str] = (),
    po_order: Sequence[str] = (),
    scan_modes: Sequence[ScanMode] = (),
    tied_gate_values: Mapping[int, str] | None = None,
    mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
    sdc_masking: bool = True,
    possible_credit: float = 0.5,
) -> TransitionRunResult:
    """Simulate 2-cycle ``LOC`` / ``LOS`` transition vectors and enforce SDC strobe masking."""
    pat_list = list(patterns.patterns) if isinstance(patterns, PatternSet) else list(patterns)
    res = TransitionRunResult()
    active_excs = _extract_active_sdc_exceptions(mapped_sdc_exceptions, sdc_masking)
    res.masked_paths_count = len(active_excs)

    if not pat_list or not flat_model.gates:
        res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
        return res

    n_gates = len(flat_model.gates)
    eff_pi = tuple(pi_order) if pi_order else tuple(
        flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
    )
    eff_po = tuple(po_order) if po_order else tuple(
        flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
    )

    pi_index_map: dict[int, int] = {}
    pi_name_to_gid: dict[str, int] = {}
    name_to_pi_pos = {p: idx for idx, p in enumerate(eff_pi)}
    for gid in flat_model.pi_ids:
        g = flat_model.gates[gid]
        pi_name_to_gid[g.name] = int(gid)
        if g.hier_pin:
            pi_name_to_gid[g.hier_pin] = int(gid)
        if g.hier_pin and g.hier_pin in name_to_pi_pos:
            pi_index_map[int(gid)] = name_to_pi_pos[g.hier_pin]
        elif g.name in name_to_pi_pos:
            pi_index_map[int(gid)] = name_to_pi_pos[g.name]

    po_name_map: dict[str, int] = {}
    for gid in flat_model.po_ids:
        g = flat_model.gates[gid]
        if g.hier_pin:
            po_name_map[g.hier_pin] = int(gid)
        po_name_map[g.name] = int(gid)
    obs_pos = [po_name_map[p] for p in eff_po if p in po_name_map] or [int(g) for g in flat_model.po_ids]

    chains, dff_chain_loc, scan_dffs, shift_pred, se_names = _build_scan_topology(flat_model, scan_modes)
    chain_scan_in_pi: dict[int, int] = {}
    for ch in chains:
        if len(ch.element_gate_ids) > 0 and ch.scan_in in pi_name_to_gid:
            chain_scan_in_pi[int(ch.element_gate_ids[0])] = pi_name_to_gid[ch.scan_in]

    dff_d_pins = {int(dg): _dff_data_pin_index(flat_model, int(dg)) for dg in flat_model.dff_ids}
    se_pi_gids = {pi_name_to_gid[sn] for sn in se_names if sn in pi_name_to_gid}

    tied_map: dict[int, str] = dict(tied_gate_values or {})
    for g in flat_model.gates:
        if g.gate_type == GateType.TIE0:
            tied_map[g.gate_id] = "0"
        elif g.gate_type == GateType.TIE1:
            tied_map[g.gate_id] = "1"

    topo_order, _ = _build_comb_topo_order(flat_model)

    def _eval_comb_frame(
        pi_str: str,
        dff_vals: Mapping[int, str],
        *,
        force_se_off: bool = False,
        site_override: tuple[int, int, str] | None = None,
    ) -> list[str]:
        vals = ["X"] * n_gates
        for gid in flat_model.pi_ids:
            if force_se_off and gid in se_pi_gids:
                v = "0"
            else:
                pidx = pi_index_map.get(gid)
                ch_v = pi_str[pidx] if (pidx is not None and pidx < len(pi_str)) else "X"
                v = tied_map.get(gid, ch_v if ch_v in ("0", "1", "X", "Z") else "X")
            if site_override is not None and site_override[0] == gid and site_override[1] == -1:
                v = site_override[2]
            vals[gid] = v

        for gid in flat_model.dff_ids:
            v = tied_map.get(gid, dff_vals.get(gid, "X"))
            if site_override is not None and site_override[0] == gid and site_override[1] == -1:
                v = site_override[2]
            vals[gid] = v

        for gid in range(n_gates):
            g = flat_model.gates[gid]
            if g.gate_type == GateType.TIE0:
                vals[gid] = site_override[2] if (site_override and site_override[0] == gid and site_override[1] == -1) else "0"
            elif g.gate_type == GateType.TIE1:
                vals[gid] = site_override[2] if (site_override and site_override[0] == gid and site_override[1] == -1) else "1"
            elif g.gate_type == GateType.TIEX:
                vals[gid] = site_override[2] if (site_override and site_override[0] == gid and site_override[1] == -1) else "X"

        fg = site_override[0] if site_override is not None else -1
        fp = site_override[1] if site_override is not None else -1
        fv = site_override[2] if site_override is not None else "X"

        for gid in topo_order:
            g = flat_model.gates[gid]
            in_v = [
                fv if (gid == fg and idx == fp) else (vals[fi] if 0 <= fi < n_gates else "X")
                for idx, fi in enumerate(g.fanins)
            ]
            out_v = eval_gate_scalar(g.gate_type, in_v)
            if gid == fg and fp == -1:
                out_v = fv
            elif gid in tied_map:
                out_v = tied_map[gid]
            vals[gid] = out_v
        return vals

    def _run_two_frame(pat: Pattern, fault: Fault | None = None) -> tuple[list[str], list[str], dict[int, str], set[int]]:
        frames = list(pat.frames) if pat.frames else [{"pi_values": pat.pi_values}, {"pi_values": pat.pi_values}]
        if len(frames) == 1:
            frames.append(frames[0])
        pi0 = str(frames[0].get("pi_values", pat.pi_values))
        pi1 = str(frames[1].get("pi_values", pat.pi_values))

        # Load initial scan state V1
        dff_v1: dict[int, str] = {}
        for dg in flat_model.dff_ids:
            if dg in scan_dffs:
                loc = dff_chain_loc.get(dg)
                sbits = pat.scan_loads.get(loc[0], "") if loc else ""
                if loc and loc[1] < len(sbits):
                    dff_v1[dg] = sbits[loc[1]]
                else:
                    dff_v1[dg] = pat.scan_loads.get(f"dff_{dg}", "X")
            else:
                iv = str(flat_model.gates[dg].init_val).upper()
                dff_v1[dg] = iv if iv in ("0", "1") else "X"

        # Determine V1 fault-site value (fault NOT injected in V1; determines whether STR/STF activates in V2!)
        vals0 = _eval_comb_frame(pi0, dff_v1, force_se_off=(pat.pattern_type == PatternType.LOC_TRANSITION))

        # Advance scan/non-scan DFFs from V1 -> V2
        dff_v2: dict[int, str] = {}
        is_los = pat.pattern_type == PatternType.LOS_TRANSITION
        if is_los:
            explicit_v2_scans = frames[1].get("scan_loads") if isinstance(frames[1].get("scan_loads"), Mapping) else None
            for dg in flat_model.dff_ids:
                if dg in scan_dffs:
                    if explicit_v2_scans is not None:
                        loc = dff_chain_loc.get(dg)
                        sbits = explicit_v2_scans.get(loc[0], "") if loc else ""
                        if loc and loc[1] < len(sbits):
                            dff_v2[dg] = sbits[loc[1]]
                            continue
                    pred = shift_pred.get(dg, -1)
                    if pred >= 0:
                        dff_v2[dg] = vals0[pred]
                    elif dg in chain_scan_in_pi:
                        si_gid = chain_scan_in_pi[dg]
                        pidx = pi_index_map.get(si_gid)
                        dff_v2[dg] = pi0[pidx] if (pidx is not None and pidx < len(pi0)) else "X"
                    else:
                        dff_v2[dg] = "X"
                else:
                    dp = dff_d_pins.get(dg, 0)
                    fanins = flat_model.gates[dg].fanins
                    dff_v2[dg] = vals0[fanins[dp]] if dp < len(fanins) else "X"
        else:
            # LOC / Broadside functional launch: DFF[dg](V2) = functional D_pin(V1)
            for dg in flat_model.dff_ids:
                dp = dff_d_pins.get(dg, 0)
                fanins = flat_model.gates[dg].fanins
                dff_v2[dg] = vals0[fanins[dp]] if dp < len(fanins) else "X"

        # Determine whether transition fault fires in frame V2
        site_ov: tuple[int, int, str] | None = None
        if fault is not None:
            fgid, fpin = fault.gate_id, fault.pin_index
            init_needed = "0" if fault.fault_type == FaultType.STR else "1"
            stuck_after = init_needed  # STR stays 0; STF stays 1

            # Check initial good level at fault site in V1
            if fpin == -1:
                v0_site = vals0[fgid]
            else:
                tg = flat_model.gates[fgid]
                v0_site = vals0[tg.fanins[fpin]] if fpin < len(tg.fanins) else "X"

            if v0_site == init_needed:
                site_ov = (fgid, fpin, stuck_after)
            elif v0_site == "X":
                site_ov = (fgid, fpin, "X")
            # Else if v0_site is opposite of init_needed, transition never launched -> fault acts fault-free

        # Evaluate V2 capture cone with SE=0 for scan capture
        vals1 = _eval_comb_frame(pi1, dff_v2, force_se_off=True, site_override=site_ov)

        cap_map: dict[int, str] = {}
        for dg in scan_dffs:
            dp = dff_d_pins.get(dg, 0)
            fanins = flat_model.gates[dg].fanins
            if dp < len(fanins):
                if site_ov is not None and site_ov[0] == dg and site_ov[1] == dp:
                    cap_map[dg] = site_ov[2]
                else:
                    cap_map[dg] = vals1[fanins[dp]]

        # Compute dynamic + structural SDC masked observation endpoints
        masked_ends: set[int] = set()
        if active_excs:
            for exc in active_excs:
                launched_exc = any(vals0[s] != vals1[s] for s in exc.starts if 0 <= s < n_gates)
                in_exc_cone = fault is not None and fault.gate_id in exc.cone
                if launched_exc or in_exc_cone:
                    masked_ends.update(exc.ends)

        return vals0, vals1, cap_map, masked_ends

    # Populate expected good responses for emitted patterns
    good_cache: list[tuple[list[str], list[str], dict[int, str], set[int]]] = []
    for pat in pat_list:
        vals0, vals1, cap_map, good_masked = _run_two_frame(pat, None)
        good_cache.append((vals0, vals1, cap_map, good_masked))
        po_str = "".join("X" if pg in good_masked else vals1[pg] for pg in obs_pos)
        pat.po_expected = po_str
        if pat.frames and len(pat.frames) >= 2:
            f0 = dict(pat.frames[0])
            f0["po_expected"] = "".join(vals0[pg] for pg in obs_pos)
            f1 = dict(pat.frames[1])
            f1["po_expected"] = po_str
            pat.frames = (f0, f1)
        for ch in chains:
            pat.scan_unloads[ch.name] = "".join(
                "X" if dg in good_masked else cap_map.get(dg, "X") for dg in ch.element_gate_ids
            )

    active_faults = [
        f
        for f in faults
        if f.fault_class not in (FaultClass.DS, FaultClass.DI, FaultClass.DR, FaultClass.DF, FaultClass.TI, FaultClass.BL, FaultClass.UU, FaultClass.RE)
        and f.fault_type in (FaultType.STR, FaultType.STF)
    ]

    for fault in active_faults:
        detected = False
        posdet = False
        det_pid: int | None = None

        for pat, (_, g_vals1, g_cap, g_masked) in zip(pat_list, good_cache):
            _, f_vals1, f_cap, f_masked = _run_two_frame(pat, fault)
            all_masked = g_masked | f_masked

            for pg in obs_pos:
                if pg in all_masked:
                    continue
                gv, fv = g_vals1[pg], f_vals1[pg]
                if gv in ("0", "1") and fv in ("0", "1") and gv != fv:
                    detected = True
                    det_pid = pat.pattern_id
                    break
                if gv in ("0", "1") and fv == "X":
                    posdet = True
            if detected:
                break

            for dg, gv in g_cap.items():
                if dg in all_masked:
                    continue
                fv = f_cap.get(dg, "X")
                if gv in ("0", "1") and fv in ("0", "1") and gv != fv:
                    detected = True
                    det_pid = pat.pattern_id
                    break
                if gv in ("0", "1") and fv == "X":
                    posdet = True
            if detected:
                break

        if detected:
            fault.fault_class = FaultClass.DS
            fault.detected_pattern_id = det_pid
            res.detected_ds += fault.equivalent_count
        elif posdet:
            fault.fault_class = FaultClass.PT
            res.possible_detected_pt += fault.equivalent_count

    res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
    return res


# =============================================================================
# 2-Frame Unrolled LOC / LOS 5-Value Transition PODEM Solver
# =============================================================================


@dataclass(slots=True)
class _TransitionUnrolledContext:
    scheme: str  # "loc" | "los"
    n_base: int
    umodel: FlatModel
    topo_order: list[int]
    controllable_pis: set[int]
    obs_pos: set[int]
    obs_dff_srcs: set[int]
    obs_dff_map: dict[int, int]  # unrolled_capture_src_gid -> base_dff_gid
    po_base_map: dict[int, int]  # unrolled_po_gid -> base_po_gid
    fixed_values: dict[int, str]
    pi0_map: dict[int, int]
    pi1_map: dict[int, int]
    scan0_map: dict[int, int]
    shift_in_pis: dict[int, int]  # base_chain0_dff_gid -> unrolled_shift_pi_gid
    v1_map: tuple[int, ...]
    v2_map: tuple[int, ...]
    dff_d_pins: dict[int, int]
    scoap: ScoapMetrics


def _build_transition_unrolled_context(
    flat_model: FlatModel,
    *,
    scheme: str,
    hold_pi: bool,
    scan_modes: Sequence[ScanMode],
    fixed_base: Mapping[int, str],
) -> _TransitionUnrolledContext:
    n_base = len(flat_model.gates)
    um = FlatModel(design_name=f"{flat_model.design_name}_trans_{scheme}")
    chains, _, scan_dffs, shift_pred, se_names = _build_scan_topology(flat_model, scan_modes)
    dff_d_pins = {int(dg): _dff_data_pin_index(flat_model, int(dg)) for dg in flat_model.dff_ids}

    pi_name_to_gid: dict[str, int] = {}
    for gid in flat_model.pi_ids:
        g = flat_model.gates[gid]
        pi_name_to_gid[g.name] = int(gid)
        if g.hier_pin:
            pi_name_to_gid[g.hier_pin] = int(gid)
    se_pi_gids = {pi_name_to_gid[sn] for sn in se_names if sn in pi_name_to_gid}
    chain_scan_in_pi: dict[int, int] = {}
    for ch in chains:
        if len(ch.element_gate_ids) > 0 and ch.scan_in in pi_name_to_gid:
            chain_scan_in_pi[int(ch.element_gate_ids[0])] = pi_name_to_gid[ch.scan_in]

    gmap: dict[tuple[int, int], int] = {}
    fixed_u: dict[int, str] = {}
    controllable: set[int] = set()
    pi0_map: dict[int, int] = {}
    pi1_map: dict[int, int] = {}
    scan0_map: dict[int, int] = {}
    shift_in_pis: dict[int, int] = {}
    obs_pos: set[int] = set()
    obs_dff_srcs: set[int] = set()
    obs_dff_map: dict[int, int] = {}
    po_base_map: dict[int, int] = {}

    obs_po_set = set(int(g) for g in flat_model.po_ids)

    # Frame 0 (V1 Launch Initialization)
    for gid in range(n_base):
        bg = flat_model.gates[gid]
        gt = bg.gate_type
        uname = f"v1_{bg.name}"
        if gt == GateType.PI:
            ug = um.add_gate(GateType.PI, uname, hier_pin=bg.hier_pin)
            pi0_map[gid] = ug
            if gid in se_pi_gids:
                fixed_u[ug] = "0"
            elif gid in fixed_base:
                fixed_u[ug] = fixed_base[gid]
            else:
                controllable.add(ug)
        elif gt == GateType.DFF:
            if gid in scan_dffs:
                ug = um.add_gate(GateType.PI, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                scan0_map[gid] = ug
                if gid in fixed_base:
                    fixed_u[ug] = fixed_base[gid]
                else:
                    controllable.add(ug)
            else:
                iv = str(bg.init_val).upper()
                ug = um.add_gate(
                    GateType.TIE0 if iv == "0" else (GateType.TIE1 if iv == "1" else GateType.TIEX),
                    uname,
                    hier_instance=bg.hier_instance,
                    hier_pin=bg.hier_pin,
                )
        elif gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            ug = um.add_gate(gt, uname, hier_pin=bg.hier_pin)
        elif gt in (GateType.DLAT, GateType.RAM):
            ug = um.add_gate(GateType.TIEX, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
        else:
            ug = um.add_gate(gt, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin, cell_name=bg.cell_name)
            if gid in fixed_base:
                fixed_u[ug] = fixed_base[gid]
        gmap[(0, gid)] = ug

    # Wire Frame 0 fanins
    for gid in range(n_base):
        bg = flat_model.gates[gid]
        if bg.gate_type in (GateType.PI, GateType.DFF, GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.DLAT, GateType.RAM):
            continue
        ug = gmap[(0, gid)]
        um.gates[ug].fanins = tuple(gmap[(0, fi)] for fi in bg.fanins)

    # Frame 1 (V2 Launch-to-Capture)
    for gid in range(n_base):
        bg = flat_model.gates[gid]
        gt = bg.gate_type
        uname = f"v2_{bg.name}"
        if gt == GateType.PI:
            if hold_pi:
                ug = gmap[(0, gid)]
                pi1_map[gid] = ug
            else:
                ug = um.add_gate(GateType.PI, uname, hier_pin=bg.hier_pin)
                pi1_map[gid] = ug
                if gid in se_pi_gids:
                    fixed_u[ug] = "0"
                elif gid in fixed_base:
                    fixed_u[ug] = fixed_base[gid]
                else:
                    controllable.add(ug)
        elif gt == GateType.DFF:
            if gid in scan_dffs and scheme == "los":
                pred = shift_pred.get(gid, -1)
                if pred >= 0:
                    ug = um.add_gate(
                        GateType.BUF,
                        uname,
                        fanins=(gmap[(0, pred)],),
                        hier_instance=bg.hier_instance,
                        hier_pin=bg.hier_pin,
                    )
                elif gid in chain_scan_in_pi:
                    si_pi_base = chain_scan_in_pi[gid]
                    ug = um.add_gate(GateType.BUF, uname, fanins=(pi0_map[si_pi_base],))
                    shift_in_pis[gid] = pi0_map[si_pi_base]
                else:
                    ug = um.add_gate(GateType.PI, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                    controllable.add(ug)
                    shift_in_pis[gid] = ug
            else:
                # LOC functional launch (or non-scan flop capture)
                dp = dff_d_pins.get(gid, 0)
                if 0 <= dp < len(bg.fanins):
                    ug = um.add_gate(
                        GateType.BUF,
                        uname,
                        fanins=(gmap[(0, bg.fanins[dp])],),
                        hier_instance=bg.hier_instance,
                        hier_pin=bg.hier_pin,
                    )
                else:
                    ug = um.add_gate(GateType.TIEX, uname)
            if gid in fixed_base:
                fixed_u[ug] = fixed_base[gid]
        elif gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            ug = um.add_gate(gt, uname, hier_pin=bg.hier_pin)
        elif gt in (GateType.DLAT, GateType.RAM):
            ug = um.add_gate(GateType.TIEX, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
        else:
            ug = um.add_gate(gt, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin, cell_name=bg.cell_name)
            if gid in fixed_base:
                fixed_u[ug] = fixed_base[gid]
            if gt == GateType.PO and gid in obs_po_set:
                obs_pos.add(ug)
                po_base_map[ug] = gid
        gmap[(1, gid)] = ug

    # Wire Frame 1 combinational fanins and capture scan DFF endpoints
    for gid in range(n_base):
        bg = flat_model.gates[gid]
        if bg.gate_type in (GateType.PI, GateType.DFF, GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.DLAT, GateType.RAM):
            continue
        ug = gmap[(1, gid)]
        um.gates[ug].fanins = tuple(gmap[(1, fi)] for fi in bg.fanins)

    for dg in scan_dffs:
        dp = dff_d_pins.get(dg, 0)
        fanins = flat_model.gates[dg].fanins
        if 0 <= dp < len(fanins):
            cap_src_u = gmap[(1, fanins[dp])]
            obs_dff_srcs.add(cap_src_u)
            obs_dff_map[cap_src_u] = dg

    um.rebuild_fanouts()
    topo_order, _ = _build_comb_topo_order(um)
    scoap = compute_scoap(
        um,
        obs_pos=sorted(obs_pos),
        obs_dff_data_srcs=sorted(obs_dff_srcs),
        fixed_values=fixed_u,
    )
    v1_list = [gmap[(0, i)] for i in range(n_base)]
    v2_list = [gmap[(1, i)] for i in range(n_base)]
    return _TransitionUnrolledContext(
        scheme=scheme,
        n_base=n_base,
        umodel=um,
        topo_order=topo_order,
        controllable_pis=controllable,
        obs_pos=obs_pos,
        obs_dff_srcs=obs_dff_srcs,
        obs_dff_map=obs_dff_map,
        po_base_map=po_base_map,
        fixed_values=fixed_u,
        pi0_map=pi0_map,
        pi1_map=pi1_map,
        scan0_map=scan0_map,
        shift_in_pis=shift_in_pis,
        v1_map=tuple(v1_list),
        v2_map=tuple(v2_list),
        dff_d_pins=dff_d_pins,
        scoap=scoap,
    )


class _TransitionPodemSolver:
    """2-frame 5-value PODEM enforcing V1 init, V2 excitation+propagation, and SDC strobe masks."""

    def __init__(
        self,
        ctx: _TransitionUnrolledContext,
        fault: Fault,
        *,
        active_exceptions: Sequence[_ActiveSdcException] = (),
        abort_limit: int = 200,
        deadline: float | None = None,
    ) -> None:
        self.ctx = ctx
        self.um = ctx.umodel
        self.fault = fault
        self.active_exceptions = list(active_exceptions)
        self.abort_limit = abort_limit
        self.deadline = deadline
        self.n_gates = len(self.um.gates)

        # STR: init_val="0" at t=0, stuck_val="0" at t=1 (excite_val="1")
        # STF: init_val="1" at t=0, stuck_val="1" at t=1 (excite_val="0")
        self.init_val = "0" if fault.fault_type == FaultType.STR else "1"
        self.stuck_val = self.init_val
        self.excite_val = "1" if self.stuck_val == "0" else "0"

        # Determine V1 initialization node and V2 faulty gate node
        self.v1_check_gid, self.v2_gate_gid, self.is_dff_cap_in, self.v2_dff_dsrc = self._resolve_sites()
        self.topo_set = set(ctx.topo_order)

        self.assign: dict[int, str] = {
            gid: val
            for gid, val in ctx.fixed_values.items()
            if gid in ctx.controllable_pis and val in ("0", "1")
        }
        self.backtracks = 0
        self.aborted = False
        self.ever_excited = False
        self.blocked_by_sdc = False

    def _resolve_sites(self) -> tuple[int, int, bool, int]:
        fg = self.fault.gate_id
        fp = self.fault.pin_index
        v1_g = self.ctx.v1_map[fg]
        v2_g = self.ctx.v2_map[fg]
        if fp >= 0:
            # Handle sequential DFF capture data-pin fault: test D-pin in frame V1 -> frame V2
            dp = self.ctx.dff_d_pins.get(fg, -1)
            if fg in self.ctx.dff_d_pins and fp == dp:
                fanins0 = self.um.gates[v1_g].fanins
                fanins1 = self.um.gates[v2_g].fanins
                if not fanins0 and v1_g in self.ctx.scan0_map.values():
                    # Look up base fanin mapped into v1 and v2
                    src_v1 = next(
                        (self.ctx.v1_map[fi] for fi in self.um.gates if False),
                        v1_g,
                    )
                    _ = src_v1
                # Direct lookup via base flat fanins stored from v2_g or scan0
                # Note: For scan DFFs, v2_map[dg] = BUF(v1_d_src) in LOC, whereas we want frame 0 & 1 D_src!
                # Check obs_dff_map reverse lookup for frame-1 D_src:
                v2_dsrc = next((src for src, bd in self.ctx.obs_dff_map.items() if bd == fg), -1)
                if v2_dsrc >= 0:
                    # Find corresponding base gate of v2_dsrc
                    base_dsrc = next((idx for idx, g2 in enumerate(self.ctx.v2_map) if g2 == v2_dsrc), -1)
                    if base_dsrc >= 0:
                        return self.ctx.v1_map[base_dsrc], v2_g, True, v2_dsrc
            tg0 = self.um.gates[v1_g]
            src0 = tg0.fanins[fp] if fp < len(tg0.fanins) else v1_g
            return src0, v2_g, False, -1
        return v1_g, v2_g, False, -1

    def solve(self) -> tuple[bool, bool, int]:
        ok = self._search()
        return ok, self.aborted, self.backtracks

    def _masked_base_endpoints(self, vals: Sequence[str]) -> set[int]:
        if not self.active_exceptions:
            return set()
        masked: set[int] = set()
        fg = self.fault.gate_id
        for exc in self.active_exceptions:
            in_cone = fg in exc.cone
            launched = False
            if not in_cone:
                for sb in exc.starts:
                    u0 = self.ctx.v1_map[sb]
                    u1 = self.ctx.v2_map[sb]
                    if 0 <= u0 < self.n_gates and 0 <= u1 < self.n_gates:
                        v0, v1 = _v5_good(vals[u0]), _v5_good(vals[u1])
                        if v0 in ("0", "1") and v1 in ("0", "1") and v0 != v1:
                            launched = True
                            break
            if in_cone or launched:
                masked.update(exc.ends)
        return masked

    def _compute_state(self) -> tuple[list[str], bool, bool, list[int], set[int]]:
        vals = ["X"] * self.n_gates
        for gid in self.um.pi_ids:
            vals[gid] = self.assign.get(gid, self.ctx.fixed_values.get(gid, "X"))
        for gid in range(self.n_gates):
            gt = self.um.gates[gid].gate_type
            if gt == GateType.TIE0:
                vals[gid] = "0"
            elif gt == GateType.TIE1:
                vals[gid] = "1"
            elif gt == GateType.TIEX:
                vals[gid] = "X"

        fpin = self.fault.pin_index
        # Frame-0 PI fault never triggers until Frame-1 (except if PI-held or transition site); inject only at Frame-1!
        # Propagate Frame 0 first in topo_order cleanly before fault excitation decision:
        v2_topo_idx = 0
        for idx, gid in enumerate(self.ctx.topo_order):
            g = self.um.gates[gid]
            if g.name.startswith("v2_"):
                v2_topo_idx = idx
                break
            in_v5 = [vals[fi] if 0 <= fi < self.n_gates else "X" for fi in g.fanins]
            vals[gid] = _eval_v5_gate(g.gate_type, in_v5)
            if gid in self.ctx.fixed_values:
                fv = self.ctx.fixed_values[gid]
                if fv in ("0", "1"):
                    gv = _v5_good(vals[gid])
                    if gv in ("0", "1") and gv != fv:
                        return vals, False, True, [], set()
                    vals[gid] = fv
        else:
            v2_topo_idx = len(self.ctx.topo_order)

        # Check V1 initialization condition
        v1_gval = _v5_good(vals[self.v1_check_gid])
        if v1_gval in ("0", "1") and v1_gval != self.init_val:
            return vals, False, True, [], set()

        # Inject Frame 1 fault effect only if V1 initialized to init_val!
        inject_v2 = (v1_gval == self.init_val)
        if inject_v2 and fpin == -1 and self.v2_gate_gid not in self.topo_set:
            vals[self.v2_gate_gid] = _combine_gf(_v5_good(vals[self.v2_gate_gid]), self.stuck_val)

        for gid in self.ctx.topo_order[v2_topo_idx:]:
            g = self.um.gates[gid]
            in_v5 = [vals[fi] if 0 <= fi < self.n_gates else "X" for fi in g.fanins]
            if inject_v2 and gid == self.v2_gate_gid:
                if fpin == -1:
                    g_out = eval_gate_scalar(g.gate_type, [_v5_good(x) for x in in_v5])
                    vals[gid] = _combine_gf(g_out, self.stuck_val)
                else:
                    g_out = eval_gate_scalar(g.gate_type, [_v5_good(x) for x in in_v5])
                    f_in = [
                        self.stuck_val if idx == fpin else _v5_faulty(x)
                        for idx, x in enumerate(in_v5)
                    ]
                    f_out = eval_gate_scalar(g.gate_type, f_in)
                    vals[gid] = _combine_gf(g_out, f_out)
            else:
                vals[gid] = _eval_v5_gate(g.gate_type, in_v5)

            if gid in self.ctx.fixed_values:
                fv = self.ctx.fixed_values[gid]
                if fv in ("0", "1"):
                    gv = _v5_good(vals[gid])
                    if gv in ("0", "1") and gv != fv:
                        return vals, False, True, [], set()
                    if not (inject_v2 and gid == self.v2_gate_gid):
                        vals[gid] = fv

        masked_base = self._masked_base_endpoints(vals)

        # Detection at unmasked Frame 1 POs or unmasked scan DFF capture pins
        saw_masked_det = False
        if self.is_dff_cap_in and inject_v2 and self.v2_dff_dsrc >= 0:
            d_cap_val = _v5_good(vals[self.v2_dff_dsrc])
            if d_cap_val == self.excite_val:
                self.ever_excited = True
                if self.fault.gate_id in masked_base:
                    saw_masked_det = True
                else:
                    return vals, True, False, [], masked_base
            elif d_cap_val == self.stuck_val:
                return vals, False, True, [], masked_base

        for ug_po in self.ctx.obs_pos:
            if vals[ug_po] in ("D", "D'"):
                if self.ctx.po_base_map.get(ug_po) in masked_base:
                    saw_masked_det = True
                else:
                    return vals, True, False, [], masked_base

        for cap_src in self.ctx.obs_dff_srcs:
            if vals[cap_src] in ("D", "D'"):
                if self.ctx.obs_dff_map.get(cap_src) in masked_base:
                    saw_masked_det = True
                else:
                    return vals, True, False, [], masked_base

        if saw_masked_det:
            self.blocked_by_sdc = True

        # Conflict checks for V2 excitation & propagation
        if inject_v2 and not self.is_dff_cap_in:
            if fpin == -1:
                if vals[self.v2_gate_gid] in ("D", "D'"):
                    self.ever_excited = True
                elif vals[self.v2_gate_gid] == self.stuck_val:
                    return vals, False, True, [], masked_base
            else:
                tg2 = self.um.gates[self.v2_gate_gid]
                if fpin < len(tg2.fanins):
                    src2 = tg2.fanins[fpin]
                    if vals[src2] == self.stuck_val:
                        return vals, False, True, [], masked_base
                    if vals[self.v2_gate_gid] in ("D", "D'"):
                        self.ever_excited = True
                    elif vals[self.v2_gate_gid] in ("0", "1") and vals[src2] == self.excite_val:
                        return vals, False, True, [], masked_base

        d_frontier: list[int] = []
        if inject_v2:
            for gid in self.ctx.topo_order[v2_topo_idx:]:
                if vals[gid] != "X":
                    continue
                g = self.um.gates[gid]
                if any(0 <= fi < self.n_gates and vals[fi] in ("D", "D'") for fi in g.fanins):
                    d_frontier.append(gid)

        return vals, False, False, d_frontier, masked_base

    def _x_path_exists(self, vals: Sequence[str], d_frontier: Sequence[int], masked_base: set[int]) -> bool:
        if not d_frontier:
            return False
        seen = set(d_frontier)
        stack = list(d_frontier)
        while stack:
            cur = stack.pop()
            if cur in self.ctx.obs_pos and self.ctx.po_base_map.get(cur) not in masked_base:
                return True
            if cur in self.ctx.obs_dff_srcs and self.ctx.obs_dff_map.get(cur) not in masked_base:
                return True
            for fo in self.um.gates[cur].fanouts:
                if fo in self.ctx.obs_pos and self.ctx.po_base_map.get(fo) not in masked_base and vals[fo] in ("X", "D", "D'"):
                    return True
                if fo < self.n_gates and fo not in seen and vals[fo] in ("X", "D", "D'"):
                    seen.add(fo)
                    stack.append(fo)
        if masked_base:
            self.blocked_by_sdc = True
        return False

    def _get_objective(
        self,
        vals: Sequence[str],
        d_frontier: Sequence[int],
        masked_base: set[int],
    ) -> tuple[int, str] | None:
        # Step A: Always satisfy V1 initialization (t=0) first
        if _v5_good(vals[self.v1_check_gid]) != self.init_val:
            return (self.v1_check_gid, self.init_val)

        # Step B: Satisfy V2 excitation (t=1)
        if self.is_dff_cap_in and self.v2_dff_dsrc >= 0:
            if _v5_good(vals[self.v2_dff_dsrc]) != self.excite_val:
                return (self.v2_dff_dsrc, self.excite_val)
            return None

        fpin = self.fault.pin_index
        if fpin == -1:
            if vals[self.v2_gate_gid] not in ("D", "D'"):
                return (self.v2_gate_gid, self.excite_val)
        else:
            tg2 = self.um.gates[self.v2_gate_gid]
            src2 = tg2.fanins[fpin]
            if vals[src2] not in (self.excite_val, "D", "D'"):
                return (src2, self.excite_val)
            if vals[self.v2_gate_gid] not in ("D", "D'"):
                nc = _non_controlling_value(tg2.gate_type)
                unass = [fi for idx, fi in enumerate(tg2.fanins) if idx != fpin and vals[fi] == "X"]
                if not unass:
                    return None
                if nc is not None:
                    return (
                        min(unass, key=lambda g: self.ctx.scoap.cc0[g] if nc == "0" else self.ctx.scoap.cc1[g]),
                        nc,
                    )
                best_in = min(unass, key=lambda g: min(self.ctx.scoap.cc0[g], self.ctx.scoap.cc1[g]))
                return (best_in, "0" if self.ctx.scoap.cc0[best_in] <= self.ctx.scoap.cc1[best_in] else "1")

        # Step C: Propagate D/D' through Frame-1 D-frontier to unmasked observation
        if not d_frontier or not self._x_path_exists(vals, d_frontier, masked_base):
            return None

        if len(d_frontier) == 1:
            dg = self.um.gates[d_frontier[0]]
            nc = _non_controlling_value(dg.gate_type)
            unass = [fi for fi in dg.fanins if vals[fi] == "X"]
            if nc is not None and unass:
                return (
                    max(unass, key=lambda g: self.ctx.scoap.cc0[g] if nc == "0" else self.ctx.scoap.cc1[g]),
                    nc,
                )

        for dg_id in sorted(d_frontier, key=lambda g: self.ctx.scoap.co[g]):
            dg = self.um.gates[dg_id]
            nc = _non_controlling_value(dg.gate_type)
            unass = [fi for fi in dg.fanins if vals[fi] == "X"]
            if not unass:
                continue
            if nc is not None:
                return (
                    min(unass, key=lambda g: self.ctx.scoap.cc0[g] if nc == "0" else self.ctx.scoap.cc1[g]),
                    nc,
                )
            best_in = min(unass, key=lambda g: min(self.ctx.scoap.cc0[g], self.ctx.scoap.cc1[g]))
            return (best_in, "0" if self.ctx.scoap.cc0[best_in] <= self.ctx.scoap.cc1[best_in] else "1")
        return None

    def _backtrace(self, obj_gid: int, obj_val: str, vals: Sequence[str]) -> tuple[int, str] | None:
        cur = obj_gid
        val = obj_val
        visited: set[int] = set()
        scoap = self.ctx.scoap

        while cur not in self.ctx.controllable_pis:
            if cur in visited or cur < 0 or cur >= self.n_gates:
                return None
            visited.add(cur)
            g = self.um.gates[cur]
            gt = g.gate_type
            if gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.PI):
                return None

            cval = _controlling_value(gt)
            if _gate_inversion(gt):
                val = "0" if val == "1" else "1"

            unass = [fi for fi in g.fanins if 0 <= fi < self.n_gates and vals[fi] == "X"]
            if not unass:
                return None

            if gt == GateType.MUX and len(g.fanins) >= 3:
                sel, d0, d1 = g.fanins[0], g.fanins[1], g.fanins[2]
                if vals[sel] in ("0", "D'") and vals[d0] == "X":
                    cur = d0
                elif vals[sel] in ("1", "D") and vals[d1] == "X":
                    cur = d1
                elif vals[sel] == "X":
                    c_d0 = scoap.cc0[d0] if val == "0" else scoap.cc1[d0]
                    c_d1 = scoap.cc0[d1] if val == "0" else scoap.cc1[d1]
                    if c_d1 + scoap.cc1[sel] <= c_d0 + scoap.cc0[sel]:
                        cur, val = sel, "1"
                    else:
                        cur, val = sel, "0"
                else:
                    return None
                continue

            if gt in (GateType.XOR, GateType.XNOR):
                cur = min(unass, key=lambda gid: min(scoap.cc0[gid], scoap.cc1[gid]))
                if len(unass) == 1:
                    known = [_v5_good(vals[fi]) for fi in g.fanins if fi != cur]
                    if all(k in ("0", "1") for k in known):
                        par = sum(1 for k in known if k == "1") % 2
                        need_par = int(val == "1") if gt == GateType.XOR else int(val == "0")
                        val = "1" if (par ^ need_par) else "0"
                        continue
                val = "0" if scoap.cc0[cur] <= scoap.cc1[cur] else "1"
                continue

            if cval is not None:
                if val == cval:
                    cur = min(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])
                else:
                    cur = max(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])
            else:
                cur = min(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])

        if cur in self.assign:
            return None
        return (cur, val)

    def _search(self) -> bool:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.aborted = True
            return False

        vals, detected, conflict, d_frontier, masked_base = self._compute_state()
        if detected:
            return True
        if conflict:
            return False

        obj = self._get_objective(vals, d_frontier, masked_base)
        if obj is None:
            return False

        bt = self._backtrace(obj[0], obj[1], vals)
        if bt is None:
            return False

        pi_gid, pi_val = bt
        alt_val = "1" if pi_val == "0" else "0"

        self.assign[pi_gid] = pi_val
        if self._search():
            return True
        del self.assign[pi_gid]

        if self.aborted:
            return False

        self.backtracks += 1
        if self.backtracks > self.abort_limit:
            self.aborted = True
            return False

        self.assign[pi_gid] = alt_val
        if self._search():
            return True
        del self.assign[pi_gid]
        return False


# =============================================================================
# Public Transition Delay ATPG Generator
# =============================================================================


class TransitionAtpgGenerator:
    """2-cycle LOC/LOS deterministic transition ATPG with SDC exception masking."""

    def __init__(self, options: TransitionAtpgOptions | None = None) -> None:
        self.options = options or TransitionAtpgOptions()

    def generate(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        *,
        scan_modes: Sequence[ScanMode] = (),
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        tied_pi_values: Mapping[str, str] | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        mapped_sdc_exceptions: Sequence[MappedExceptionCone] = (),
        has_atpg_constraints: bool = False,
        has_cell_constraints: bool = False,
        start_pattern_id: int = 0,
        possible_credit: float = 0.5,
    ) -> TransitionRunResult:
        res = TransitionRunResult()
        active_excs = _extract_active_sdc_exceptions(mapped_sdc_exceptions, self.options.sdc_masking)
        res.masked_paths_count = len(active_excs)
        if not flat_model.gates:
            res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
            return res

        eff_pi = tuple(pi_order) if pi_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
        )
        eff_po = tuple(po_order) if po_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
        )

        chains, _, scan_dffs, _, _ = _build_scan_topology(flat_model, scan_modes)
        dff_d_pins = {int(dg): _dff_data_pin_index(flat_model, int(dg)) for dg in flat_model.dff_ids}

        fixed_base: dict[int, str] = dict(tied_gate_values or {})
        fixed_unconstrained: dict[int, str] = {}
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                fixed_base[g.gate_id] = "0"
                fixed_unconstrained[g.gate_id] = "0"
            elif g.gate_type == GateType.TIE1:
                fixed_base[g.gate_id] = "1"
                fixed_unconstrained[g.gate_id] = "1"

        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = int(gid)
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = int(gid)

        for cn, cv in dict(clock_off_states or {}).items():
            gid = pi_name_to_gid.get(cn)
            if gid is not None and str(cv) in ("0", "1"):
                fixed_base[gid] = str(cv)
                fixed_unconstrained[gid] = str(cv)
        for pn, pv in dict(tied_pi_values or {}).items():
            gid = pi_name_to_gid.get(pn)
            if gid is not None and str(pv) in ("0", "1"):
                fixed_base[gid] = str(pv)

        schemes: list[str]
        if self.options.mode == "both":
            schemes = ["los", "loc"] if self.options.skewed_load else ["loc", "los"]
        elif self.options.skewed_load or self.options.mode == "los":
            schemes = ["los"]
        else:
            schemes = ["loc"]

        ctx_by_scheme = {
            sch: _build_transition_unrolled_context(
                flat_model,
                scheme=sch,
                hold_pi=self.options.hold_pi,
                scan_modes=scan_modes,
                fixed_base=fixed_base,
            )
            for sch in schemes
        }

        rng = random.Random(self.options.seed)
        deadline = (
            time.monotonic() + self.options.cpu_time_limit
            if self.options.cpu_time_limit > 0.0
            else None
        )
        next_pid = start_pattern_id

        targets = [
            f
            for f in faults
            if f.fault_class == FaultClass.ND and f.fault_type in (FaultType.STR, FaultType.STF)
        ]

        for fault in targets:
            if fault.fault_class == FaultClass.DS:
                continue
            if self.options.max_patterns > 0 and len(res.patterns) >= self.options.max_patterns:
                break

            # Pre-classify structural DFF clock/control pin faults cleanly as RE
            fg_base = flat_model.gates[fault.gate_id]
            if fg_base.gate_type in (GateType.DFF, GateType.DLAT) and fault.pin_index >= 0:
                if fault.pin_index != dff_d_pins.get(fault.gate_id, 0):
                    fault.fault_class = FaultClass.RE
                    res.redundant_re += fault.equivalent_count
                    continue

            solved_scheme: str | None = None
            solved_assign: dict[int, str] | None = None
            any_aborted = False
            any_excited = False
            any_sdc_blocked = False

            for sch in schemes:
                solver = _TransitionPodemSolver(
                    ctx_by_scheme[sch],
                    fault,
                    active_exceptions=active_excs,
                    abort_limit=self.options.abort_limit,
                    deadline=deadline,
                )
                ok, aborted, bts = solver.solve()
                res.total_backtracks += bts
                any_aborted = any_aborted or aborted
                any_excited = any_excited or solver.ever_excited
                any_sdc_blocked = any_sdc_blocked or solver.blocked_by_sdc
                if ok:
                    solved_scheme = sch
                    solved_assign = dict(solver.assign)
                    break

            if solved_scheme is not None and solved_assign is not None:
                pat = self._fold_pattern(
                    pattern_id=next_pid,
                    ctx=ctx_by_scheme[solved_scheme],
                    assign=solved_assign,
                    flat_model=flat_model,
                    pi_order=eff_pi,
                    chains=chains,
                    scan_dffs=sorted(scan_dffs),
                    rng=rng,
                )
                next_pid += 1
                sim_res = simulate_transition_patterns(
                    flat_model,
                    faults,
                    [pat],
                    pi_order=eff_pi,
                    po_order=eff_po,
                    scan_modes=scan_modes,
                    tied_gate_values=fixed_base,
                    mapped_sdc_exceptions=mapped_sdc_exceptions,
                    sdc_masking=self.options.sdc_masking,
                    possible_credit=possible_credit,
                )
                res.detected_ds += sim_res.detected_ds
                res.possible_detected_pt += sim_res.possible_detected_pt
                res.patterns.append(pat)
            elif any_aborted:
                fcls = FaultClass.UO if any_excited else FaultClass.UC
                fault.fault_class = fcls
                if fcls == FaultClass.UO:
                    res.aborted_uo += fault.equivalent_count
                else:
                    res.aborted_uc += fault.equivalent_count
            else:
                is_sdc_au = False
                if active_excs and (any_sdc_blocked or any(fault.gate_id in e.cone or fault.gate_id in e.ends for e in active_excs)):
                    # Check whether unconstrained without SDC exceptions would be testable
                    probe = _TransitionPodemSolver(
                        ctx_by_scheme[schemes[0]],
                        fault,
                        active_exceptions=(),
                        abort_limit=self.options.abort_limit,
                        deadline=deadline,
                    )
                    unc_ok, _, _ = probe.solve()
                    is_sdc_au = unc_ok or any_sdc_blocked

                if is_sdc_au:
                    fault.fault_class = FaultClass.AU_TC
                    res.untestable_au += fault.equivalent_count
                elif has_atpg_constraints or has_cell_constraints or bool(tied_pi_values):
                    unc_ctx = _build_transition_unrolled_context(
                        flat_model,
                        scheme=schemes[0],
                        hold_pi=False,
                        scan_modes=scan_modes,
                        fixed_base=fixed_unconstrained,
                    )
                    probe_c = _TransitionPodemSolver(
                        unc_ctx,
                        fault,
                        active_exceptions=(),
                        abort_limit=self.options.abort_limit,
                        deadline=deadline,
                    )
                    c_ok, _, _ = probe_c.solve()
                    if c_ok:
                        fault.fault_class = FaultClass.AU_CC if has_cell_constraints else FaultClass.AU_PC
                        res.untestable_au += fault.equivalent_count
                    else:
                        fault.fault_class = FaultClass.RE
                        res.redundant_re += fault.equivalent_count
                elif self.options.hold_pi:
                    # Check whether relaxing hold_pi allows detection -> AU_PC (holdpi constraint), else RE
                    unc_ctx_h = _build_transition_unrolled_context(
                        flat_model,
                        scheme=schemes[0],
                        hold_pi=False,
                        scan_modes=scan_modes,
                        fixed_base=fixed_base,
                    )
                    probe_h = _TransitionPodemSolver(
                        unc_ctx_h,
                        fault,
                        active_exceptions=active_excs,
                        abort_limit=self.options.abort_limit,
                        deadline=deadline,
                    )
                    h_ok, _, _ = probe_h.solve()
                    if h_ok:
                        fault.fault_class = FaultClass.AU_PC
                        res.untestable_au += fault.equivalent_count
                    else:
                        fault.fault_class = FaultClass.RE
                        res.redundant_re += fault.equivalent_count
                else:
                    fault.fault_class = FaultClass.RE
                    res.redundant_re += fault.equivalent_count

        res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
        return res

    def _fold_pattern(
        self,
        *,
        pattern_id: int,
        ctx: _TransitionUnrolledContext,
        assign: Mapping[int, str],
        flat_model: FlatModel,
        pi_order: Sequence[str],
        chains: Sequence[ScanChain],
        scan_dffs: Sequence[int],
        rng: random.Random,
    ) -> Pattern:
        def _fill_bit() -> str:
            if self.options.x_fill_mode == "0":
                return "0"
            if self.options.x_fill_mode == "1":
                return "1"
            if self.options.x_fill_mode == "X":
                return "X"
            return rng.choice(("0", "1"))

        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = int(gid)
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = int(gid)

        pi0_chars: list[str] = []
        for pname in pi_order:
            bgid = pi_name_to_gid.get(pname)
            ug0 = ctx.pi0_map.get(bgid) if bgid is not None else None
            if ug0 is not None and ug0 in assign:
                pi0_chars.append(assign[ug0])
            elif ug0 is not None and ug0 in ctx.fixed_values:
                pi0_chars.append(ctx.fixed_values[ug0])
            else:
                pi0_chars.append(_fill_bit())
        pi0_str = "".join(pi0_chars)

        if self.options.hold_pi:
            pi1_str = pi0_str
        else:
            pi1_chars: list[str] = []
            for pname in pi_order:
                bgid = pi_name_to_gid.get(pname)
                ug1 = ctx.pi1_map.get(bgid) if bgid is not None else None
                if ug1 is not None and ug1 in assign:
                    pi1_chars.append(assign[ug1])
                elif ug1 is not None and ug1 in ctx.fixed_values:
                    pi1_chars.append(ctx.fixed_values[ug1])
                else:
                    pi1_chars.append(_fill_bit())
            pi1_str = "".join(pi1_chars)

        scan0: dict[str, str] = {}
        if chains:
            for ch in chains:
                bits = []
                for dg in ch.element_gate_ids:
                    ug = ctx.scan0_map.get(dg)
                    if ug is not None and ug in assign:
                        bits.append(assign[ug])
                    elif ug is not None and ug in ctx.fixed_values:
                        bits.append(ctx.fixed_values[ug])
                    else:
                        bits.append(_fill_bit())
                scan0[ch.name] = "".join(bits)
        else:
            for dg in scan_dffs:
                ug = ctx.scan0_map.get(dg)
                if ug is not None and ug in assign:
                    scan0[f"dff_{dg}"] = assign[ug]

        ptype = PatternType.LOS_TRANSITION if ctx.scheme == "los" else PatternType.LOC_TRANSITION
        f0: dict[str, Any] = {"cycle": 0, "phase": "launch", "pi_values": pi0_str, "scan_loads": dict(scan0)}
        f1: dict[str, Any] = {"cycle": 1, "phase": "capture", "pi_values": pi1_str}
        return Pattern(
            pattern_id=pattern_id,
            pattern_type=ptype,
            pi_values=pi0_str,
            scan_loads=scan0,
            capture_clocks=self.options.capture_clocks,
            procedure_name=self.options.capture_procedure,
            cycles=2,
            frames=(f0, f1),
            comment=f"Transition {ctx.scheme.upper()} 2-cycle vector",
        )


__all__ = [
    "TransitionAtpgGenerator",
    "TransitionAtpgOptions",
    "TransitionRunResult",
    "simulate_transition_patterns",
]
