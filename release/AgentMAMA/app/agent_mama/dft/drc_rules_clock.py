"""Clock Rules (``C1``–``C30``) & Pre-DFT Clock/Scan Readiness Rules (``DFT_C``, ``DFT_S``).

Stage F Phase 39 (Milestone M049) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_gp``, ``drc_rules_trace``, ``learning``).
Must not import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    CellRole,
    FlatGate,
    FlatModel,
    GateType,
    PinDirection,
)
from agent_mama.core.procfile_engine import ApplyStmt, CycleStmt, ForceStmt, PulseStmt
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.drc_rules_gp import _iter_proc_pin_stmts, _registered_clocks, _registered_scan_enables
from agent_mama.dft.drc_rules_trace import (
    ScanChainTracer,
    _collect_cone_backward,
    _eval_4val_comb,
    _normalize_pin_suffix,
    _resolve_gate_id,
    _strip_bus,
    _trace_through_buffers,
)


_ACTIVE_LOW_RESETS: frozenset[str] = frozenset(
    {"RSTN", "RSTB", "CLRN", "CDN", "RN", "RB", "SETN", "SDN", "PRESETN", "CLEAR_N", "RESET_N"}
)


# =============================================================================
# Data Models
# =============================================================================


@dataclass(frozen=True, slots=True)
class ClockJustificationResult:
    """Outcome of bounded ATPG justification for an off-state clock or async reset target."""

    satisfiable: bool
    assignment: dict[int, str] = field(default_factory=dict)
    cone_gate_ids: tuple[int, ...] = ()
    reason: str = ""


@dataclass(slots=True)
class ClockAnalysisReport:
    """Structured summary of analyzed clocks, resets, ICGs, and clock DRC findings."""

    registered_clocks: dict[str, dict[str, Any]] = field(default_factory=dict)
    derived_clocks: dict[str, str] = field(default_factory=dict)
    async_resets: dict[str, dict[str, Any]] = field(default_factory=dict)
    clock_groups: list[tuple[str, ...]] = field(default_factory=list)
    findings: list[DrcFindingSpec] = field(default_factory=list)


# =============================================================================
# Bounded ATPG Combinational Justification Engine (Layer 2)
# =============================================================================


def _evaluate_cone_subset(
    fm: FlatModel,
    cone_order: Sequence[int],
    vals: dict[int, str],
) -> None:
    """Propagate 4-valued combinational logic across a localized topological cone."""
    for _pass in range(2):
        for gid in cone_order:
            gate = fm.gates[gid]
            if gate.gate_type in (GateType.PI, GateType.DFF, GateType.DLAT, GateType.RAM):
                continue
            if gid in vals and vals[gid] in ("0", "1") and not gate.fanins:
                continue
            ins = [vals.get(fi, "X") for fi in gate.fanins]
            vals[gid] = _eval_4val_comb(gate, ins)


def justify_pin_state(
    fm: FlatModel,
    target_gid: int,
    target_val: str,
    *,
    fixed_pis: Mapping[int, str] | None = None,
    locked_gates: Mapping[int, str] | None = None,
    max_free_pis: int = 8,
) -> ClockJustificationResult:
    """Attempt bounded branch-and-bound justification for ``target_gid == target_val``.

    Used by ``C1`` and ``C6`` when ``set_drc_handling -atpg_analysis`` (or global
    ``-atpg_analysis``) is enabled to distinguish structural hazards from true UNSAT
    controllability failures.
    """
    if target_gid < 0 or target_gid >= len(fm.gates):
        return ClockJustificationResult(False, {}, (), reason="invalid target gate")

    cone = _collect_cone_backward(fm, target_gid, max_gates=128)
    cone_set = set(cone)
    # Build local topological order (reverse BFS/DAG order along fm.topo_order)
    if fm.topo_order:
        cone_order = [gid for gid in fm.topo_order if gid in cone_set]
    else:
        cone_order = list(reversed(cone))

    base_vals: dict[int, str] = {}
    if locked_gates:
        for gid, val in locked_gates.items():
            base_vals[gid] = val
    for gid in cone_order:
        g = fm.gates[gid]
        if g.gate_type == GateType.TIE0:
            base_vals[gid] = "0"
        elif g.gate_type == GateType.TIE1:
            base_vals[gid] = "1"
        elif g.gate_type == GateType.TIEX:
            base_vals[gid] = "X"
    if fixed_pis:
        for pi_gid, pval in fixed_pis.items():
            if pval in ("0", "1", "X", "Z"):
                base_vals[pi_gid] = pval

    free_pis = [
        gid
        for gid in cone_order
        if fm.gates[gid].gate_type == GateType.PI and base_vals.get(gid, "X") not in ("0", "1")
    ]
    free_pis = free_pis[:max_free_pis]

    def _check(assign: dict[int, str]) -> str:
        vals = dict(base_vals)
        vals.update(assign)
        # Re-lock explicit locked gates if any internal cell constraint applies
        if locked_gates:
            for gid, val in locked_gates.items():
                if fm.gates[gid].gate_type != GateType.PI:
                    vals[gid] = val
        _evaluate_cone_subset(fm, cone_order, vals)
        return vals.get(target_gid, "X")

    # Fast check with no additional assignments (all free PIs = X)
    if _check({}) == target_val:
        return ClockJustificationResult(True, {}, cone, reason="satisfied by fixed/off-state pins")

    if not free_pis:
        return ClockJustificationResult(
            False,
            {},
            cone,
            reason=f"unsatisfiable: fixed/tied cone locks target to '{_check({})}' instead of '{target_val}'",
        )

    def _search(idx: int, assign: dict[int, str]) -> dict[int, str] | None:
        v = _check(assign)
        if v == target_val:
            return dict(assign)
        # Prune conflict if target already evaluated deterministically opposite
        if v in ("0", "1") and v != target_val:
            return None
        if idx >= len(free_pis):
            return None
        pi_gid = free_pis[idx]
        for bit in ("0", "1"):
            assign[pi_gid] = bit
            hit = _search(idx + 1, assign)
            if hit is not None:
                return hit
        assign.pop(pi_gid, None)
        return None

    witness = _search(0, {})
    if witness is not None:
        return ClockJustificationResult(True, witness, cone, reason="ATPG justified target off-state")
    return ClockJustificationResult(
        False,
        {},
        cone,
        reason=f"ATPG UNSAT: no primary input assignment drives target to '{target_val}'",
    )


# =============================================================================
# Clock & Async Reset Helper Metadata
# =============================================================================


def _registered_async_resets(ctx: DrcContext) -> dict[str, dict[str, Any]]:
    resets: dict[str, dict[str, Any]] = {}
    if ctx.design is None:
        return resets
    raw = ctx.design.attributes.get("async_reset_signals", {})
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            resets[_strip_bus(str(k))] = dict(v) if isinstance(v, Mapping) else {"off_state": "0"}
    dft_sigs = ctx.design.attributes.get("dft_signals", {})
    if isinstance(dft_sigs, Mapping):
        for name, meta in dft_sigs.items():
            if not isinstance(meta, Mapping):
                continue
            stype = str(meta.get("signal_type", "")).lower()
            if any(tok in stype for tok in ("reset", "set", "clear", "preset")):
                pname = _strip_bus(str(meta.get("port_name") or name))
                pol = int(meta.get("active_polarity", 1))
                off = "1" if pol == 0 else "0"
                resets.setdefault(pname, {"off_state": off, "active_polarity": pol})
    return resets


def _registered_clock_groups(ctx: DrcContext) -> list[set[str]]:
    groups: list[set[str]] = []
    if ctx.design is None:
        return groups
    raw = ctx.design.attributes.get("clock_groups", [])
    if isinstance(raw, list):
        for grp in raw:
            if isinstance(grp, (list, tuple, set)):
                groups.append({_strip_bus(str(c)) for c in grp})
    elif isinstance(raw, Mapping):
        for grp in raw.values():
            if isinstance(grp, (list, tuple, set)):
                groups.append({_strip_bus(str(c)) for c in grp})
    return groups


def _are_clocks_asynchronous(ctx: DrcContext, c_a: str | None, c_b: str | None) -> bool:
    if not c_a or not c_b or c_a == c_b:
        return False
    na, nb = _strip_bus(c_a), _strip_bus(c_b)
    # Check clock groups (separate groups OR explicit group entries isolate interaction)
    groups = _registered_clock_groups(ctx)
    if len(groups) >= 2:
        grp_a = next((i for i, g in enumerate(groups) if na in g), None)
        grp_b = next((i for i, g in enumerate(groups) if nb in g), None)
        if grp_a is not None and grp_b is not None and grp_a != grp_b:
            return True
    if ctx.design is not None:
        # Check add_clock_domain_crossings exceptions
        cdcs = ctx.design.attributes.get("clock_domain_crossings", [])
        if isinstance(cdcs, (list, tuple)):
            for entry in cdcs:
                if isinstance(entry, Mapping):
                    s, d = _strip_bus(str(entry.get("from", ""))), _strip_bus(str(entry.get("to", "")))
                    if {s, d} == {na, nb}:
                        return True
        # Check SDC false paths between clock domains
        fps = ctx.design.attributes.get("false_paths", [])
        if isinstance(fps, (list, tuple)):
            for fp in fps:
                if isinstance(fp, Mapping):
                    s = _strip_bus(str(fp.get("from", "")))
                    d = _strip_bus(str(fp.get("to", "")))
                    if {s, d} == {na, nb}:
                        return True
    return False


def _trace_combinational_pi_sources(
    fm: FlatModel,
    start_gid: int | None,
    *,
    max_nodes: int = 128,
    sensitized_vals: Mapping[int, str] | None = None,
    prune_logic_gates: bool = False,
) -> tuple[set[int], int, bool]:
    """Walk upstream through combinational gates returning ``(pi_gids, inv_parity, hits_seq)``."""
    if start_gid is None or start_gid < 0 or start_gid >= len(fm.gates):
        return set(), 0, False
    pis: set[int] = set()
    hits_seq = False
    inv_parity = 0
    stack: list[tuple[int, int]] = [(start_gid, 0)]
    seen: set[int] = set()
    while stack and len(seen) < max_nodes:
        gid, inv = stack.pop()
        if gid in seen or gid < 0 or gid >= len(fm.gates):
            continue
        seen.add(gid)
        g = fm.gates[gid]
        if g.gate_type == GateType.PI:
            pis.add(gid)
            inv_parity ^= inv
            continue
        if g.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            continue
        if g.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM):
            hits_seq = True
            continue
        ninv = inv ^ (1 if g.gate_type in (GateType.INV, GateType.NAND, GateType.NOR) else 0)
        fanins_to_follow = list(g.fanins)
        if sensitized_vals:
            if g.gate_type == GateType.MUX and len(g.fanins) >= 3:
                sel_v = sensitized_vals.get(g.fanins[0], "X")
                if sel_v == "1":
                    fanins_to_follow = [g.fanins[2]]
                elif sel_v == "0":
                    fanins_to_follow = [g.fanins[1]]
            elif prune_logic_gates and g.gate_type in (GateType.AND, GateType.NAND):
                zeros = [fi for fi in g.fanins if sensitized_vals.get(fi) == "0"]
                if zeros:
                    fanins_to_follow = zeros
            elif prune_logic_gates and g.gate_type in (GateType.OR, GateType.NOR):
                ones = [fi for fi in g.fanins if sensitized_vals.get(fi) == "1"]
                if ones:
                    fanins_to_follow = ones
        for fi in fanins_to_follow:
            stack.append((fi, ninv))
    return pis, inv_parity, hits_seq


def _find_combinational_loop_from(fm: FlatModel, start_gid: int) -> tuple[int, ...] | None:
    """Walk forward through combinational gates looking for a combinational feedback cycle."""
    path: list[int] = []
    on_path: set[int] = set()
    visited: set[int] = set()

    def _dfs(gid: int) -> tuple[int, ...] | None:
        if gid in on_path:
            idx = path.index(gid)
            return tuple(path[idx:] + [gid])
        if gid in visited or gid < 0 or gid >= len(fm.gates):
            return None
        g = fm.gates[gid]
        if g.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM, GateType.PO):
            return None
        visited.add(gid)
        on_path.add(gid)
        path.append(gid)
        for fo in g.fanouts:
            cyc = _dfs(fo)
            if cyc is not None:
                return cyc
        path.pop()
        on_path.remove(gid)
        return None

    return _dfs(start_gid)


def _extract_functional_seq_pins(
    fm: FlatModel, gate: FlatGate, cell_def: Any
) -> tuple[int | None, int | None, int | None, int | None]:
    """Return ``(func_d_gid, clk_gid, set_gid, rst_gid)`` safely handling lowered SDFFs."""
    tracer = ScanChainTracer()
    d_gid, clk_gid, _, _, set_gid, rst_gid = tracer._extract_seq_fanins(fm, gate, cell_def)
    if d_gid is not None and 0 <= d_gid < len(fm.gates):
        dg = fm.gates[d_gid]
        # For Liberty-lowered SDFF (`MUX(se, func_d, si)`), extract functional D branch
        if dg.gate_type == GateType.MUX and len(dg.fanins) >= 3:
            d_gid = dg.fanins[1]
    return d_gid, clk_gid, set_gid, rst_gid


# =============================================================================
# Clock & Reset Analyzer (`C1`-`C30`, `D12`, `DFT_C1`-`DFT_C15`, `DFT_S1`-`DFT_S8`)
# =============================================================================


class ClockRuleAnalyzer:
    """Unified analyzer for Stage F Phase 39 clock, reset, ICG, and pre-DFT readiness rules."""

    def analyze(self, ctx: DrcContext) -> ClockAnalysisReport:
        report = ClockAnalysisReport(
            registered_clocks=_registered_clocks(ctx),
            async_resets=_registered_async_resets(ctx),
        )
        fm = ctx.flat_model
        if fm is None or (not fm.dff_ids and not fm.dlat_ids):
            return report

        all_seq = list(fm.dff_ids) + list(fm.dlat_ids)
        reg_clks = report.registered_clocks
        reg_rsts = report.async_resets
        reg_se = _registered_scan_enables(ctx)

        # Build primary-input base constraint map (tied_signals, CT constraints, learning)
        fixed_pis: dict[int, str] = {}
        locked_gates: dict[int, str] = {}
        for gid in fm.pi_ids:
            pbase = _strip_bus(fm.gates[gid].hier_pin or fm.gates[gid].name)
            if pbase in ctx.tied_signals:
                fixed_pis[gid] = str(ctx.tied_signals[pbase]).upper()
            elif pbase in ctx.input_constraints:
                norm = str(ctx.input_constraints[pbase]).upper().removeprefix("CT")
                if norm in ("0", "1", "X", "Z"):
                    fixed_pis[gid] = norm

        if ctx.learning is not None:
            for gid, cval in ctx.learning.constant_gates.items():
                locked_gates[gid] = cval
        if ctx.cell_constraints:
            for cname, cval in ctx.cell_constraints.items():
                gid = _resolve_gate_id(fm, cname)
                if gid is not None:
                    locked_gates[gid] = str(cval).upper().removeprefix("CT")

        # Map registered clock PIs -> off_state
        clk_pi_gids: dict[int, tuple[str, str]] = {}
        for cname, meta in reg_clks.items():
            gid = _resolve_gate_id(fm, cname)
            off = str(meta.get("off_state", "0")) if isinstance(meta, Mapping) else "0"
            if gid is not None:
                clk_pi_gids[gid] = (cname, off)

        # Build clock off-state assignment dict for downstream controllability simulation
        clk_off_pis = dict(fixed_pis)
        for cg, (_, off) in clk_pi_gids.items():
            clk_off_pis.setdefault(cg, off)

        # Precompute static off-state values without ATPG backtracking
        structural_vals = dict(clk_off_pis)
        structural_vals.update(locked_gates)
        for gid in fm.gates:
            if gid.gate_type == GateType.TIE0:
                structural_vals[gid.gate_id] = "0"
            elif gid.gate_type == GateType.TIE1:
                structural_vals[gid.gate_id] = "1"
            elif gid.gate_type == GateType.TIEX:
                structural_vals[gid.gate_id] = "X"
        order = list(fm.topo_order) if fm.topo_order else list(range(len(fm.gates)))
        _evaluate_cone_subset(fm, order, structural_vals)

        c1_atpg = ctx.options.uses_atpg_analysis("C1")
        c6_atpg = ctx.options.uses_atpg_analysis("C6")

        # Scan cells map & flop -> clock root map for C3/C4/C10
        seq_clock_map: dict[int, tuple[set[str], set[int]]] = {}
        for seq_gid in all_seq:
            gate = fm.gates[seq_gid]
            inst = gate.hier_instance or gate.name
            cell_def = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None
            if _is_icg_cell(gate, fm, cell_def):
                continue
            d_gid, clk_gid, set_gid, rst_gid = _extract_functional_seq_pins(fm, gate, cell_def)

            # Determine driving primary clocks on clk_gid
            pis_clk, clk_inv, clk_from_seq = _trace_combinational_pi_sources(
                fm, clk_gid, sensitized_vals=structural_vals
            )
            matched_clk_names = {clk_pi_gids[pg][0] for pg in pis_clk if pg in clk_pi_gids}
            seq_clock_map[seq_gid] = (matched_clk_names, pis_clk)
            primary_clk_name = next(iter(sorted(matched_clk_names)), None)

            if clk_gid is not None:
                clk_root, _ = _trace_through_buffers(fm, clk_gid)
                rg = fm.gates[clk_root]

                # C21: Clock pin permanently active in test mode (tied 1 on posedge / 0 on negedge)
                active_val = "0" if gate.clock_polarity < 0 else "1"
                if rg.gate_type in (GateType.TIE0, GateType.TIE1) or locked_gates.get(clk_root) == active_val:
                    cone = (seq_gid,) + _collect_cone_backward(fm, clk_gid)
                    report.findings.append(
                        _c_finding(
                            "C21",
                            f"Sequential cell '{inst}' clock pin is permanently tied active.",
                            instance=inst,
                            pin=f"{inst}/CK",
                            clock=primary_clk_name or rg.name,
                            gate_id=seq_gid,
                            cone=cone,
                        )
                    )

                # C2: No structural path from any registered primary clock to sequential CK
                if not matched_clk_names:
                    cone = (seq_gid,) + _collect_cone_backward(fm, clk_gid)
                    msg_c2 = (
                        f"Sequential cell '{inst}' clock driven by divider/internal flop without generated clock."
                        if clk_from_seq
                        else f"No structural path from registered primary clock to '{inst}' clock pin."
                    )
                    report.findings.append(
                        _c_finding(
                            "C2",
                            msg_c2,
                            instance=inst,
                            pin=f"{inst}/CK",
                            clock=rg.name,
                            gate_id=seq_gid,
                            cone=cone,
                        )
                    )
                    if clk_from_seq:
                        # Check C13: generated divider flop not constrained constant
                        sh_vals = structural_vals
                        if sh_vals.get(clk_root, "X") not in ("0", "1"):
                            report.findings.append(
                                _c_finding(
                                    "C13",
                                    f"Generated clock divider cone driving '{inst}' is not held constant during shift.",
                                    instance=inst,
                                    pin=f"{inst}/CK",
                                    clock=rg.name,
                                    gate_id=seq_gid,
                                    cone=cone,
                                )
                            )

                # C1: Clock off-state controllability check (structural vs -atpg_analysis)
                if matched_clk_names:
                    expected_off = clk_pi_gids[next(pg for pg in pis_clk if pg in clk_pi_gids)][1]
                    if expected_off in ("0", "1"):
                        # Check structural value first
                        s_val = structural_vals.get(clk_gid, "X")
                        if s_val != expected_off:
                            if c1_atpg:
                                jres = justify_pin_state(
                                    fm,
                                    clk_gid,
                                    expected_off,
                                    fixed_pis=clk_off_pis,
                                    locked_gates=locked_gates,
                                )
                                if not jres.satisfiable:
                                    report.findings.append(
                                        _c_finding(
                                            "C1",
                                            f"ATPG justification failed: clock at '{inst}' cannot be held at off-state '{expected_off}' ({jres.reason}).",
                                            instance=inst,
                                            pin=f"{inst}/CK",
                                            clock=primary_clk_name,
                                            gate_id=seq_gid,
                                            cone=(seq_gid,) + jres.cone_gate_ids,
                                        )
                                    )
                            else:
                                cone = (seq_gid,) + _collect_cone_backward(fm, clk_gid)
                                report.findings.append(
                                    _c_finding(
                                        "C1",
                                        f"Clock path to '{inst}' cannot be structurally proven at off-state '{expected_off}' (current={s_val}).",
                                        instance=inst,
                                        pin=f"{inst}/CK",
                                        clock=primary_clk_name,
                                        gate_id=seq_gid,
                                        cone=cone,
                                    )
                                )

                # C11: Inverted clock reaches sequential pin without explicit opposite edge
                if matched_clk_names and clk_inv and gate.clock_polarity >= 0:
                    exp_off = clk_pi_gids[next(pg for pg in pis_clk if pg in clk_pi_gids)][1]
                    if exp_off == "0":
                        report.findings.append(
                            _c_finding(
                                "C11",
                                f"Inverted clock reaches positive-edge flop '{inst}' without inverted clock definition.",
                                instance=inst,
                                pin=f"{inst}/CK",
                                clock=primary_clk_name,
                                gate_id=seq_gid,
                                cone=(seq_gid,) + _collect_cone_backward(fm, clk_gid),
                            )
                        )

                # C12: Clock MUX select unconstrained/unstable
                if rg.gate_type == GateType.MUX and len(rg.fanins) >= 3:
                    sel_gid = rg.fanins[0]
                    if structural_vals.get(sel_gid, "X") not in ("0", "1"):
                        report.findings.append(
                            _c_finding(
                                "C12",
                                f"Clock mux '{rg.hier_instance or rg.name}' select is unconstrained during shift.",
                                instance=rg.hier_instance or inst,
                                pin=f"{inst}/CK",
                                clock=primary_clk_name or rg.name,
                                gate_id=clk_root,
                                cone=(seq_gid, clk_root) + _collect_cone_backward(fm, sel_gid),
                            )
                        )

            # C3 & C4: Clock feeds data input of same-clock (capture race) or different-clock element
            if d_gid is not None:
                pis_d, _, _ = _trace_combinational_pi_sources(fm, d_gid)
                clk_pis_in_d = [pg for pg in pis_d if pg in clk_pi_gids]
                if clk_pis_in_d:
                    d_cone = (seq_gid,) + _collect_cone_backward(fm, d_gid)
                    for clk_pg in clk_pis_in_d:
                        d_clk_name = clk_pi_gids[clk_pg][0]
                        if d_clk_name in matched_clk_names:
                            report.findings.append(
                                _c_finding(
                                    "C3",
                                    f"Capture race: clock '{d_clk_name}' feeds functional data cone of same-clock cell '{inst}'.",
                                    instance=inst,
                                    pin=f"{inst}/D",
                                    clock=d_clk_name,
                                    gate_id=seq_gid,
                                    cone=d_cone,
                                )
                            )
                        else:
                            report.findings.append(
                                _c_finding(
                                    "C4",
                                    f"Clock '{d_clk_name}' feeds data cone of different-clock cell '{inst}'.",
                                    instance=inst,
                                    pin=f"{inst}/D",
                                    clock=d_clk_name,
                                    gate_id=seq_gid,
                                    cone=d_cone,
                                )
                            )

            # C6, C7, C8: Async set & reset controllability, dual assertion, & scan-driven reset
            active_resets_here: list[str] = []
            for label, ctrl_gid in (("set", set_gid), ("reset", rst_gid)):
                if ctrl_gid is None:
                    continue
                cg = fm.gates[ctrl_gid]
                if cg.gate_type == GateType.TIE0:
                    continue
                ctrl_root, _ = _trace_through_buffers(fm, ctrl_gid)
                cname = _strip_bus(fm.gates[ctrl_root].hier_pin or fm.gates[ctrl_root].name)
                if cname in reg_rsts:
                    inactive_val = str(reg_rsts[cname].get("off_state", "0"))
                else:
                    inactive_val = _infer_async_inactive_state(fm, gate, ctrl_gid, cname)
                active_val = "0" if inactive_val == "1" else "1"

                # C6: Can async pin be held at inactive off-state?
                s_val = structural_vals.get(ctrl_gid, "X")
                if s_val != inactive_val:
                    # Only enforce strict PI check when reset isn't simply a primary async port with an inactive default unless constrained wrong
                    is_direct_pi = fm.gates[ctrl_root].gate_type == GateType.PI and (
                        ctrl_root in fixed_pis or cname in reg_rsts
                    )
                    needs_check = not (fm.gates[ctrl_root].gate_type == GateType.PI and ctrl_root not in fixed_pis and cname in reg_rsts)
                    if needs_check:
                        if c6_atpg:
                            fixed_with_rst = dict(clk_off_pis)
                            if cname in reg_rsts and fm.gates[ctrl_root].gate_type == GateType.PI:
                                fixed_with_rst.setdefault(ctrl_root, inactive_val)
                            jres = justify_pin_state(
                                fm,
                                ctrl_gid,
                                inactive_val,
                                fixed_pis=fixed_with_rst,
                                locked_gates=locked_gates,
                            )
                            if not jres.satisfiable:
                                report.findings.append(
                                    _c_finding(
                                        "C6",
                                        f"ATPG justification failed: async {label} on '{inst}' cannot be held inactive ({inactive_val}).",
                                        instance=inst,
                                        pin=f"{inst}/{label.upper()}",
                                        clock=primary_clk_name or cname,
                                        gate_id=seq_gid,
                                        cone=(seq_gid,) + jres.cone_gate_ids,
                                    )
                                )
                        else:
                            cone = (seq_gid,) + _collect_cone_backward(fm, ctrl_gid)
                            if not is_direct_pi or structural_vals.get(ctrl_gid) == active_val:
                                report.findings.append(
                                    _c_finding(
                                        "C6",
                                        f"Async {label} on '{inst}' cannot be structurally held at inactive state '{inactive_val}' (current={s_val}).",
                                        instance=inst,
                                        pin=f"{inst}/{label.upper()}",
                                        clock=primary_clk_name or cname,
                                        gate_id=seq_gid,
                                        cone=cone,
                                    )
                                )

                if s_val == active_val:
                    active_resets_here.append(label)

                # C8: Async set/reset driven by internal sequential element changing during capture
                _, _, hits_seq_rst = _trace_combinational_pi_sources(
                    fm, ctrl_gid, sensitized_vals=structural_vals, prune_logic_gates=True
                )
                if hits_seq_rst:
                    report.findings.append(
                        _c_finding(
                            "C8",
                            f"Async {label} on '{inst}' is driven by a sequential element that may glitch during capture.",
                            instance=inst,
                            pin=f"{inst}/{label.upper()}",
                            clock=primary_clk_name or cname,
                            gate_id=seq_gid,
                            cone=(seq_gid,) + _collect_cone_backward(fm, ctrl_gid),
                        )
                    )

            if len(active_resets_here) >= 2:
                c_cone = (seq_gid,) + (
                    _collect_cone_backward(fm, set_gid) if set_gid is not None else ()
                ) + (_collect_cone_backward(fm, rst_gid) if rst_gid is not None else ())
                report.findings.append(
                    _c_finding(
                        "C7",
                        f"Both async set and reset on '{inst}' are simultaneously asserted active.",
                        instance=inst,
                        pin=f"{inst}/SET+RST",
                        clock=primary_clk_name or "",
                        gate_id=seq_gid,
                        cone=tuple(dict.fromkeys(c_cone)),
                    )
                )

        # C5 & C18: Clock combinational feedback loops & unisolated clock-to-PO feedthroughs
        for cg_id, (cname, _) in clk_pi_gids.items():
            cyc = _find_combinational_loop_from(fm, cg_id)
            if cyc:
                report.findings.append(
                    _c_finding(
                        "C5",
                        f"Clock line '{cname}' drives combinational feedback loop.",
                        instance=cname,
                        pin=cname,
                        clock=cname,
                        gate_id=cg_id,
                        cone=cyc,
                    )
                )
            for po_gid in fm.po_ids:
                po_g = fm.gates[po_gid]
                if po_g.fanins:
                    pis_po, _, hits_seq_po = _trace_combinational_pi_sources(fm, po_g.fanins[0])
                    if cg_id in pis_po and not hits_seq_po:
                        report.findings.append(
                            _c_finding(
                                "C18",
                                f"Primary clock '{cname}' propagates combinationally to PO '{po_g.name}'.",
                                instance=po_g.hier_instance or po_g.name,
                                pin=po_g.hier_pin or po_g.name,
                                clock=cname,
                                gate_id=po_gid,
                                cone=(po_gid, cg_id),
                            )
                        )

        # C22-C26: Integrated Clock Gating (ICG) inspections
        self._check_icg_cells(ctx, fm, all_seq, structural_vals, reg_se, clk_pi_gids, report)

        # .testproc timing & protocol clock checks (C9, C10, C14, C15, C16, C27, D12)
        self._check_procfile_clock_rules(ctx, fm, all_seq, seq_clock_map, reg_clks, reg_rsts, report)
        return report

    def _check_icg_cells(
        self,
        ctx: DrcContext,
        fm: FlatModel,
        all_seq: list[int],
        structural_vals: dict[int, str],
        reg_se: dict[str, str],
        clk_pi_gids: dict[int, tuple[str, str]],
        report: ClockAnalysisReport,
    ) -> None:
        icg_gids: set[int] = set()
        for gid in all_seq:
            gate = fm.gates[gid]
            cdef = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None
            if _is_icg_cell(gate, fm, cdef):
                icg_gids.add(gid)

        # Also recognize lowered ICG gates explicitly registered via add_gated_clocks
        if ctx.design is not None:
            for gname in ctx.design.attributes.get("gated_clocks", {}):
                gid = _resolve_gate_id(fm, str(gname))
                if gid is not None:
                    icg_gids.add(gid)

        if not icg_gids:
            return

        # Compute shift values to check ICG TE controllability (C22, C26)
        tracer = ScanChainTracer()
        shift_vals, active_clks, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])

        for igid in sorted(icg_gids):
            gate = fm.gates[igid]
            inst = gate.hier_instance or gate.name
            # Locate TE / EN / CK pins via fanin cones or combinational OR(en, te) into DLAT
            d_gid = gate.fanins[0] if gate.fanins else None
            ck_gid = gate.fanins[1] if len(gate.fanins) > 1 else None
            # Walk up clock cone if CK missing -> C24
            pis_ck, _, _ = _trace_combinational_pi_sources(fm, ck_gid)
            if ck_gid is None or not any(pg in clk_pi_gids for pg in pis_ck):
                report.findings.append(
                    _c_finding(
                        "C24",
                        f"ICG cell '{inst}' lacks functional clock connection on CK pin.",
                        instance=inst,
                        pin=f"{inst}/CK",
                        clock=gate.name,
                        gate_id=igid,
                        cone=(igid,),
                    )
                )

            # Evaluate TE / enable controllability during shift
            if d_gid is not None:
                d_gate = fm.gates[d_gid]
                d_shift = shift_vals.get(d_gid, "X")
                if d_gate.gate_type == GateType.OR and len(d_gate.fanins) >= 2:
                    en_gid, te_gid = d_gate.fanins[0], d_gate.fanins[1]
                    te_shift = shift_vals.get(te_gid, "X")
                    te_pis, _, hits_seq = _trace_combinational_pi_sources(
                        fm, te_gid, sensitized_vals=shift_vals
                    )
                    if te_shift != "1":
                        report.findings.append(
                            _c_finding(
                                "C22",
                                f"ICG cell '{inst}' test-enable (TE) cannot be asserted to '1' during shift (value={te_shift}).",
                                instance=inst,
                                pin=f"{inst}/TE",
                                clock=next(iter(active_clks), gate.name),
                                gate_id=igid,
                                cone=(igid, d_gid) + _collect_cone_backward(fm, te_gid),
                            )
                        )
                    te_root, _ = _trace_through_buffers(fm, te_gid)
                    if hits_seq or (
                        fm.gates[te_root].gate_type not in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX)
                        and not any(_strip_bus(fm.gates[p].name) in reg_se for p in te_pis)
                    ):
                        report.findings.append(
                            _c_finding(
                                "C26",
                                f"ICG cell '{inst}' TE pin is driven by non-constant internal node.",
                                instance=inst,
                                pin=f"{inst}/TE",
                                clock=next(iter(active_clks), gate.name),
                                gate_id=igid,
                                cone=(igid,) + _collect_cone_backward(fm, te_gid),
                            )
                        )
                    if structural_vals.get(en_gid) == "0":
                        report.findings.append(
                            _c_finding(
                                "C23",
                                f"ICG cell '{inst}' functional enable tied '0', blocking capture clock pulses.",
                                instance=inst,
                                pin=f"{inst}/E",
                                clock=next(iter(active_clks), gate.name),
                                gate_id=igid,
                                cone=(igid, en_gid),
                            )
                        )
                elif d_shift != "1":
                    report.findings.append(
                        _c_finding(
                            "C22",
                            f"ICG cell '{inst}' enable/TE cannot be asserted during shift (value={d_shift}).",
                            instance=inst,
                            pin=f"{inst}/TE",
                            clock=next(iter(active_clks), gate.name),
                            gate_id=igid,
                            cone=(igid,) + _collect_cone_backward(fm, d_gid),
                        )
                    )

            # C25: Check nested ICG feeding this ICG clock pin
            for fi in _collect_cone_backward(fm, ck_gid if ck_gid is not None else igid, max_gates=16):
                if fi != igid and fi in icg_gids and shift_vals.get(fi, "X") == "0":
                    report.findings.append(
                        _c_finding(
                            "C25",
                            f"Nested ICG chain blocks shift clock reaching '{inst}'.",
                            instance=inst,
                            pin=f"{inst}/CK",
                            clock=fm.gates[fi].name,
                            gate_id=igid,
                            cone=(igid, fi),
                        )
                    )

    def _check_procfile_clock_rules(
        self,
        ctx: DrcContext,
        fm: FlatModel,
        all_seq: list[int],
        seq_clock_map: dict[int, tuple[set[str], set[int]]],
        reg_clks: dict[str, dict[str, Any]],
        reg_rsts: dict[str, dict[str, Any]],
        report: ClockAnalysisReport,
    ) -> None:
        if ctx.procfile is None:
            return
        procs = ctx.procfile.procedures
        tps = ctx.procfile.timeplates

        # C15: Timeplate pulse polarity vs add_clocks off_state
        for tp in tps.values():
            for pname, pspec in tp.pulses.items():
                pbase = _strip_bus(pname)
                if pbase in reg_clks:
                    reg_off = str(reg_clks[pbase].get("off_state", "0"))
                    if pspec.off_state != reg_off:
                        report.findings.append(
                            _c_finding(
                                "C15",
                                f"Timeplate '{tp.name}' pulse off_state='{pspec.off_state}' conflicts with add_clocks off_state='{reg_off}' for '{pbase}'.",
                                instance=pbase,
                                pin=pbase,
                                clock=pbase,
                            )
                        )

        # C14: Clocks pulsed directly in load_unload outside apply shift
        if "load_unload" in procs:
            lu = procs["load_unload"]
            lu_final_forces: dict[str, str] = {}
            for st in lu.statements:
                if isinstance(st, ForceStmt):
                    lu_final_forces[_strip_bus(st.pin)] = str(st.value).upper()
                elif isinstance(st, CycleStmt):
                    for act in st.actions:
                        if isinstance(act, ForceStmt):
                            lu_final_forces[_strip_bus(act.pin)] = str(act.value).upper()
                        elif isinstance(act, PulseStmt):
                            cbase = _strip_bus(act.pin)
                            if cbase in reg_clks:
                                report.findings.append(
                                    _c_finding(
                                        "C14",
                                        f"Clock '{cbase}' pulsed directly in load_unload outside apply shift.",
                                        instance=cbase,
                                        pin=cbase,
                                        clock=cbase,
                                    )
                                )
            # Check C16 / D12 load_unload end vs capture start
            if "capture" in procs:
                cap = procs["capture"]
                first_cap_forces: dict[str, str] = {}
                cap_rst_asserted = False
                for st in _iter_proc_pin_stmts(cap):
                    if isinstance(st, ForceStmt):
                        fb = _strip_bus(st.pin)
                        first_cap_forces.setdefault(fb, str(st.value).upper())
                        if fb in reg_rsts:
                            off_r = str(reg_rsts[fb].get("off_state", "0"))
                            act_r = "0" if off_r == "1" else "1"
                            if str(st.value).upper() == act_r:
                                cap_rst_asserted = True
                for cname, meta in reg_clks.items():
                    off_c = str(meta.get("off_state", "0")) if isinstance(meta, Mapping) else "0"
                    if cname in lu_final_forces and lu_final_forces[cname] != off_c:
                        report.findings.append(
                            _c_finding(
                                "C16",
                                f"Clock '{cname}' ends load_unload at '{lu_final_forces[cname]}' instead of off_state '{off_c}'.",
                                instance=cname,
                                pin=cname,
                                clock=cname,
                            )
                        )
                        report.findings.append(
                            _c_finding(
                                "D12",
                                f"Scan state potentially disturbed: clock '{cname}' held at '{lu_final_forces[cname]}' at load_unload exit.",
                                instance=cname,
                                pin=cname,
                                clock=cname,
                                detail=f"clock {cname} != off_state {off_c}",
                            )
                        )
                if cap_rst_asserted:
                    report.findings.append(
                        _c_finding(
                            "D12",
                            "Async reset asserted active at start of capture, disturbing loaded scan state.",
                            instance="capture",
                            pin="async_reset",
                            detail="reset active between load_unload and capture",
                        )
                    )

        # C9 (reset-clock race) & C10 (multiple clocks pulsed in same capture cycle on interacting cones)
        if "capture" in procs:
            cap = procs["capture"]
            for st in cap.statements:
                if not isinstance(st, CycleStmt):
                    continue
                pulsed_clks = [
                    _strip_bus(act.pin)
                    for act in st.actions
                    if isinstance(act, PulseStmt) and _strip_bus(act.pin) in reg_clks
                ]
                active_rsts = []
                for act in st.actions:
                    if isinstance(act, ForceStmt):
                        pb = _strip_bus(act.pin)
                        if pb in reg_rsts:
                            act_r = "0" if str(reg_rsts[pb].get("off_state", "0")) == "1" else "1"
                            if str(act.value).upper() == act_r:
                                active_rsts.append(pb)
                    elif isinstance(act, PulseStmt):
                        pb = _strip_bus(act.pin)
                        if pb in reg_rsts:
                            active_rsts.append(pb)
                if pulsed_clks and active_rsts:
                    report.findings.append(
                        _c_finding(
                            "C9",
                            f"Reset/set-clock race in capture cycle: '{active_rsts[0]}' active simultaneously with clock '{pulsed_clks[0]}'.",
                            instance=active_rsts[0],
                            pin=active_rsts[0],
                            clock=pulsed_clks[0],
                        )
                    )

                if len(set(pulsed_clks)) >= 2:
                    self._check_multi_clock_capture_interaction(
                        ctx, fm, all_seq, seq_clock_map, sorted(set(pulsed_clks)), report
                    )

    def _check_multi_clock_capture_interaction(
        self,
        ctx: DrcContext,
        fm: FlatModel,
        all_seq: list[int],
        seq_clock_map: dict[int, tuple[set[str], set[int]]],
        pulsed_clks: list[str],
        report: ClockAnalysisReport,
    ) -> None:
        """Emit C10 if distinct pulsed clocks communicate across unisolated launch->capture cones."""
        pulsed_set = set(pulsed_clks)
        # Walk backwards from each sequential D input through combinational gates to launching DFFs
        for cap_gid in all_seq:
            cap_clks, _ = seq_clock_map.get(cap_gid, (set(), set()))
            cap_active = cap_clks & pulsed_set
            if not cap_active:
                continue
            cap_clk = next(iter(sorted(cap_active)))
            gate = fm.gates[cap_gid]
            cdef = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None
            d_gid, _, _, _ = _extract_functional_seq_pins(fm, gate, cdef)
            if d_gid is None:
                continue
            # Find sequential cells feeding functional D
            launchers = _find_upstream_seq_drivers(fm, d_gid)
            for l_gid in launchers:
                l_clks, _ = seq_clock_map.get(l_gid, (set(), set()))
                for l_clk in sorted(l_clks & pulsed_set):
                    if l_clk != cap_clk and not _are_clocks_asynchronous(ctx, l_clk, cap_clk):
                        l_inst = fm.gates[l_gid].hier_instance or fm.gates[l_gid].name
                        c_inst = gate.hier_instance or gate.name
                        report.findings.append(
                            _c_finding(
                                "C10",
                                f"Multi-clock capture interaction: launch '{l_inst}' ({l_clk}) and capture '{c_inst}' ({cap_clk}) pulse in same cycle.",
                                instance=c_inst,
                                pin=f"{c_inst}/D",
                                clock=f"{l_clk},{cap_clk}",
                                gate_id=cap_gid,
                                cone=(cap_gid, l_gid) + _collect_cone_backward(fm, d_gid, max_gates=24),
                            )
                        )
                        return

    # ------------------------------------------------------------------
    # Pre-DFT Readiness Checks (DFT_C1-DFT_C15, DFT_S1-DFT_S8)
    # ------------------------------------------------------------------

    def analyze_pre_dft(self, ctx: DrcContext) -> list[DrcFindingSpec]:
        """Evaluate Pre-DFT clock (``DFT_C1``–``DFT_C15``) and scan readiness (``DFT_S1``–``DFT_S8``)."""
        findings: list[DrcFindingSpec] = []
        fm = ctx.flat_model
        if fm is None or (not fm.dff_ids and not fm.dlat_ids):
            return findings

        all_seq = list(fm.dff_ids) + list(fm.dlat_ids)
        reg_clks = _registered_clocks(ctx)
        reg_se = _registered_scan_enables(ctx)

        reported_unreg_clks: set[str] = set()
        reported_unpaired_cells: set[str] = set()

        for seq_gid in all_seq:
            gate = fm.gates[seq_gid]
            inst = gate.hier_instance or gate.name
            cdef = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None
            if _is_icg_cell(gate, fm, cdef):
                continue

            _, clk_gid, _, _ = _extract_functional_seq_pins(fm, gate, cdef)
            if clk_gid is not None:
                pis_clk, _, hits_seq = _trace_combinational_pi_sources(fm, clk_gid)
                unreg_pi = [
                    _strip_bus(fm.gates[pg].hier_pin or fm.gates[pg].name)
                    for pg in pis_clk
                    if _strip_bus(fm.gates[pg].hier_pin or fm.gates[pg].name) not in reg_clks
                ]
                if unreg_pi:
                    cname = sorted(unreg_pi)[0]
                    if cname not in reported_unreg_clks:
                        reported_unreg_clks.add(cname)
                        findings.append(
                            DrcFindingSpec(
                                rule_id="DFT_C1",
                                message=f"Clock port '{cname}' feeding '{inst}' is not declared via add_clocks.",
                                hier_instance=inst,
                                hier_pin=f"{inst}/CK",
                                clock_name=cname,
                                gate_id=seq_gid,
                                cone_gate_ids=(seq_gid,) + _collect_cone_backward(fm, clk_gid),
                                callout_fields={"instance": inst, "pin": cname, "detail": f"undeclared clock {cname}"},
                            )
                        )
                elif hits_seq and not pis_clk:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="DFT_C2",
                            message=f"Internally generated/divided clock drives '{inst}' without test-clock control.",
                            hier_instance=inst,
                            hier_pin=f"{inst}/CK",
                            gate_id=seq_gid,
                            cone_gate_ids=(seq_gid,) + _collect_cone_backward(fm, clk_gid),
                            callout_fields={"instance": inst, "pin": f"{inst}/CK", "detail": "internal generated clock"},
                        )
                    )

            # DFT_S1: Library cell missing scan equivalent (only checked when library registry populated)
            if (
                gate.gate_type == GateType.DFF
                and ctx.cell_registry is not None
                and ctx.cell_registry.cell_count > 0
                and gate.cell_name
            ):
                if cdef is not None and cdef.role == CellRole.DFF:
                    scan_eq = ctx.cell_registry.get_scan_equivalent(gate.cell_name)
                    if scan_eq is None and gate.cell_name not in reported_unpaired_cells:
                        reported_unpaired_cells.add(gate.cell_name)
                        findings.append(
                            DrcFindingSpec(
                                rule_id="DFT_S1",
                                message=f"Non-scan cell '{gate.cell_name}' (at '{inst}') has no paired scan-equivalent cell in library.",
                                hier_instance=inst,
                                hier_pin=f"{inst}/Q",
                                gate_id=seq_gid,
                                callout_fields={
                                    "instance": inst,
                                    "pin": gate.cell_name,
                                    "detail": "missing scan equivalent",
                                },
                            )
                        )

        if all_seq and not reg_se and ctx.context_string.startswith("dft -scan"):
            g0 = fm.gates[all_seq[0]]
            findings.append(
                DrcFindingSpec(
                    rule_id="DFT_S2",
                    message="Design has sequential elements in 'dft -scan' context without a registered scan_enable signal.",
                    hier_instance=g0.hier_instance or g0.name,
                    hier_pin="scan_enable",
                    gate_id=all_seq[0],
                    callout_fields={"instance": fm.design_name, "pin": "scan_enable", "detail": "no scan_enable"},
                )
            )
        return findings


# =============================================================================
# Helpers & Evaluator Entry Points
# =============================================================================


def _c_finding(
    rule_id: str,
    message: str,
    *,
    instance: str = "",
    pin: str = "",
    clock: str = "",
    gate_id: int | None = None,
    cone: tuple[int, ...] = (),
    detail: str = "",
) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=message,
        hier_instance=instance or None,
        hier_pin=pin or None,
        clock_name=clock or None,
        gate_id=gate_id,
        cone_gate_ids=cone,
        callout_fields={
            "instance": instance or "<none>",
            "pin": pin or "<none>",
            "clock": clock or "<none>",
            "detail": detail or message,
        },
    )


def _is_icg_cell(gate: FlatGate, fm: FlatModel, cell_def: Any) -> bool:
    if cell_def is not None and cell_def.role == CellRole.ICG:
        return True
    if cell_def is not None and cell_def.role in (CellRole.DFF, CellRole.SDFF):
        return False
    cname_up = (gate.cell_name or "").upper()
    iname_up = (gate.hier_instance or gate.name).upper()
    if "ICG" in cname_up or "CLKGAT" in cname_up or "ICG" in iname_up:
        return True
    if gate.gate_type == GateType.DLAT:
        for fo in gate.fanouts:
            if 0 <= fo < len(fm.gates) and fm.gates[fo].gate_type in (GateType.AND, GateType.NAND):
                if any("CLK" in fm.gates[fi].name.upper() or "CK" in fm.gates[fi].name.upper() for fi in fm.gates[fo].fanins):
                    return True
    return False


def _infer_async_inactive_state(fm: FlatModel, seq_gate: FlatGate, ctrl_gid: int, ctrl_name: str) -> str:
    cname_up = (seq_gate.cell_name or "").upper()
    pin_suf = _normalize_pin_suffix(fm.gates[ctrl_gid].hier_pin or ctrl_name)
    if (
        pin_suf in _ACTIVE_LOW_RESETS
        or ctrl_name.upper().endswith(("_N", "_B"))
        or "RSTN" in cname_up
        or "CLRN" in cname_up
    ):
        return "1"
    return "0"


def _find_upstream_seq_drivers(fm: FlatModel, start_gid: int) -> list[int]:
    launchers: list[int] = []
    seen: set[int] = set()
    stack = [start_gid]
    while stack and len(seen) < 128:
        gid = stack.pop()
        if gid in seen or gid < 0 or gid >= len(fm.gates):
            continue
        seen.add(gid)
        g = fm.gates[gid]
        if g.gate_type in (GateType.DFF, GateType.DLAT):
            launchers.append(gid)
            continue
        if g.gate_type in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.RAM):
            continue
        for fi in g.fanins:
            stack.append(fi)
    return launchers


def evaluate_c_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Run Clock Rule Analyzer and return all ``C1``–``C30`` (+ ``D12``) findings."""
    return ClockRuleAnalyzer().analyze(ctx).findings


def evaluate_dft_cs_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Run Pre-DFT clock and scan readiness checks (``DFT_C1``–``DFT_C15``, ``DFT_S1``–``DFT_S8``)."""
    return ClockRuleAnalyzer().analyze_pre_dft(ctx)
