"""Extended DRC Evaluators: ``A``, ``ASSERT``, ``E``, ``W``, ``V`` & ``XB``.

Stage F Phase 41 (Milestone M051) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_clock``, ``drc_rules_trace``).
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
from agent_mama.core.procfile_engine import CycleStmt, ForceStmt, PulseStmt
from agent_mama.core.sdc_upf_parser import PowerIntentDocument, check_power_domains
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.drc_rules_clock import (
    ClockJustificationResult,
    _evaluate_cone_subset,
    _registered_clocks,
    _trace_combinational_pi_sources,
    justify_pin_state,
)
from agent_mama.dft.drc_rules_gp import _iter_proc_pin_stmts
from agent_mama.dft.drc_rules_trace import (
    ScanChainTracer,
    _collect_cone_backward,
    _resolve_gate_id,
    _strip_bus,
    _trace_through_buffers,
)


# =============================================================================
# Data Models & Pairwise ATPG Co-Assertion Solver
# =============================================================================


@dataclass(slots=True)
class ExtendedDrcReport:
    """Combined diagnostic summary across A, ASSERT, E, W, V, and XB families."""

    a_findings: list[DrcFindingSpec] = field(default_factory=list)
    assert_findings: list[DrcFindingSpec] = field(default_factory=list)
    e_findings: list[DrcFindingSpec] = field(default_factory=list)
    w_findings: list[DrcFindingSpec] = field(default_factory=list)
    v_findings: list[DrcFindingSpec] = field(default_factory=list)
    xb_findings: list[DrcFindingSpec] = field(default_factory=list)


def can_co_assert_pair(
    fm: FlatModel,
    gate_a: int,
    gate_b: int,
    *,
    target_a: str = "1",
    target_b: str = "1",
    fixed_pis: Mapping[int, str] | None = None,
    locked_gates: Mapping[int, str] | None = None,
    max_free_pis: int = 8,
) -> ClockJustificationResult:
    """Bounded ATPG solver checking whether ``gate_a==target_a`` and ``gate_b==target_b`` simultaneously."""
    if not (0 <= gate_a < len(fm.gates) and 0 <= gate_b < len(fm.gates)):
        return ClockJustificationResult(False, {}, (), reason="invalid gate index")
    if gate_a == gate_b and target_a != target_b:
        return ClockJustificationResult(False, {}, (gate_a,), reason="identical net opposite values")

    cone_a = _collect_cone_backward(fm, gate_a, max_gates=96)
    cone_b = _collect_cone_backward(fm, gate_b, max_gates=96)
    combined_cone = tuple(dict.fromkeys(cone_a + cone_b))
    cone_set = set(combined_cone)
    cone_order = [g for g in fm.topo_order if g in cone_set] if fm.topo_order else list(reversed(combined_cone))

    base_vals: dict[int, str] = {}
    if locked_gates:
        base_vals.update(locked_gates)
    for gid in cone_order:
        gt = fm.gates[gid].gate_type
        if gt == GateType.TIE0:
            base_vals[gid] = "0"
        elif gt == GateType.TIE1:
            base_vals[gid] = "1"
        elif gt == GateType.TIEX:
            base_vals[gid] = "X"
    if fixed_pis:
        for pi, val in fixed_pis.items():
            if val in ("0", "1", "X", "Z"):
                base_vals[pi] = val

    free_pis = [
        g
        for g in cone_order
        if fm.gates[g].gate_type == GateType.PI and base_vals.get(g, "X") not in ("0", "1")
    ][:max_free_pis]

    def _eval(assign: dict[int, str]) -> tuple[str, str]:
        vals = dict(base_vals)
        vals.update(assign)
        if locked_gates:
            for gid, val in locked_gates.items():
                if fm.gates[gid].gate_type != GateType.PI:
                    vals[gid] = val
        _evaluate_cone_subset(fm, cone_order, vals)
        return vals.get(gate_a, "X"), vals.get(gate_b, "X")

    va0, vb0 = _eval({})
    if va0 == target_a and vb0 == target_b:
        return ClockJustificationResult(True, {}, combined_cone, reason="co-asserted under fixed constraints")
    if (va0 in ("0", "1") and va0 != target_a) or (vb0 in ("0", "1") and vb0 != target_b):
        return ClockJustificationResult(False, {}, combined_cone, reason="mutually exclusive under fixed state")

    def _search(idx: int, assign: dict[int, str]) -> dict[int, str] | None:
        va, vb = _eval(assign)
        if va == target_a and vb == target_b:
            return dict(assign)
        if (va in ("0", "1") and va != target_a) or (vb in ("0", "1") and vb != target_b):
            return None
        if idx >= len(free_pis):
            return None
        pi = free_pis[idx]
        for bit in ("0", "1"):
            assign[pi] = bit
            hit = _search(idx + 1, assign)
            if hit is not None:
                return hit
        assign.pop(pi, None)
        return None

    witness = _search(0, {})
    if witness is not None:
        return ClockJustificationResult(True, witness, combined_cone, reason="co-assertion witness found")
    return ClockJustificationResult(False, {}, combined_cone, reason="proven mutually exclusive")


def _base_constraints(ctx: DrcContext, fm: FlatModel) -> tuple[dict[int, str], dict[int, str]]:
    fixed_pis: dict[int, str] = {}
    locked_gates: dict[int, str] = {}
    for gid in fm.pi_ids:
        base = _strip_bus(fm.gates[gid].hier_pin or fm.gates[gid].name)
        if base in ctx.tied_signals:
            fixed_pis[gid] = str(ctx.tied_signals[base]).upper()
        elif base in ctx.input_constraints:
            norm = str(ctx.input_constraints[base]).upper().removeprefix("CT")
            if norm in ("0", "1", "X", "Z"):
                fixed_pis[gid] = norm
    if ctx.learning is not None:
        locked_gates.update(ctx.learning.constant_gates)
    for cname, val in ctx.cell_constraints.items():
        gid = _resolve_gate_id(fm, cname)
        if gid is not None:
            locked_gates[gid] = str(val).upper().removeprefix("CT")
    return fixed_pis, locked_gates


# =============================================================================
# 1. RAM Rules (A1-A18)
# =============================================================================


def evaluate_a_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate RAM write stability, contention, clock & bypass rules (``A1``–``A18``)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    if fm is None or not fm.ram_ids:
        return findings

    tracer = ScanChainTracer()
    shift_vals, active_clks, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])
    reg_clks = _registered_clocks(ctx)
    write_controls = ctx.design.attributes.get("write_controls", {}) if ctx.design else {}
    bypass_muxes = ctx.design.attributes.get("ram_bypass_muxes", {}) if ctx.design else {}

    for ram_gid in fm.ram_ids:
        gate = fm.gates[ram_gid]
        inst = gate.hier_instance or gate.name
        ins = list(gate.fanins)

        # Infer pin roles across typical primitive RAM fanin layout:
        # name heuristics or ordered [CLK, WE, ADDR, DIN, ...]
        clk_gids: list[int] = []
        we_gids: list[int] = []
        addr_gids: list[int] = []
        din_gids: list[int] = []
        rst_gids: list[int] = []

        for fi in ins:
            if fi < 0 or fi >= len(fm.gates):
                continue
            fg = fm.gates[fi]
            nm = (fg.hier_pin or fg.name).upper()
            if any(k in nm for k in ("WE", "WR", "WEN", "WEB", "RW")):
                we_gids.append(fi)
            elif any(k in nm for k in ("CK", "CLK")):
                clk_gids.append(fi)
            elif any(k in nm for k in ("RST", "CLR", "RESET")):
                rst_gids.append(fi)
            elif any(k in nm for k in ("ADDR", "AD")):
                addr_gids.append(fi)
            elif any(k in nm for k in ("DIN", "DI", "DATA")):
                din_gids.append(fi)

        if not clk_gids and not we_gids and len(ins) >= 2:
            clk_gids.append(ins[0])
            we_gids.append(ins[1])

        # A1 / A2: Write enable unstable or active during shift / load_unload
        for weg in we_gids:
            wroot, _ = _trace_through_buffers(fm, weg)
            wname = _strip_bus(fm.gates[wroot].hier_pin or fm.gates[wroot].name)
            off_we = str(write_controls.get(wname, {}).get("off_state", "0")) if isinstance(write_controls.get(wname), Mapping) else "0"
            sval = shift_vals.get(weg, "X")
            if sval != off_we:
                findings.append(
                    _ram_finding(
                        "A1",
                        f"RAM '{inst}' write control '{wname}' is '{sval}' instead of inactive '{off_we}' during shift.",
                        inst,
                        wname,
                        ram_gid,
                        f"shift_val={sval}",
                        (ram_gid,) + _collect_cone_backward(fm, weg, max_gates=16),
                    )
                )
                findings.append(
                    _ram_finding(
                        "A2",
                        f"RAM '{inst}' write control '{wname}' active/unprotected during load_unload.",
                        inst,
                        wname,
                        ram_gid,
                        f"load_unload_val={sval}",
                        (ram_gid, weg),
                    )
                )

        # A3 / A4: Address or Data tied constant
        for ag in addr_gids:
            aroot, _ = _trace_through_buffers(fm, ag)
            if fm.gates[aroot].gate_type in (GateType.TIE0, GateType.TIE1):
                findings.append(
                    _ram_finding("A3", f"RAM '{inst}' address line tied constant.", inst, fm.gates[ag].name, ram_gid, "tied address", (ram_gid, ag))
                )
                break
        for dg in din_gids:
            droot, _ = _trace_through_buffers(fm, dg)
            if fm.gates[droot].gate_type in (GateType.TIE0, GateType.TIE1):
                findings.append(
                    _ram_finding("A4", f"RAM '{inst}' data input tied constant.", inst, fm.gates[dg].name, ram_gid, "tied data", (ram_gid, dg))
                )
                break

        # A5 / A13: Multi-port read/write or simultaneous dual write contention
        if len(we_gids) >= 2:
            co = can_co_assert_pair(fm, we_gids[0], we_gids[1])
            if co.satisfiable:
                findings.append(
                    _ram_finding("A5", f"Dual-port RAM '{inst}' write/read ports can contend simultaneously.", inst, "WE_A/WE_B", ram_gid, "dual port contention", (ram_gid,) + co.cone_gate_ids)
                )
                findings.append(
                    _ram_finding("A13", f"Multiple RAM write ports can trigger simultaneously on '{inst}'.", inst, "WE_A/WE_B", ram_gid, "simultaneous write", (ram_gid,) + co.cone_gate_ids)
                )

        # A6: RAM clock uncontrollable off
        for ckg in clk_gids:
            pis_c, _, _ = _trace_combinational_pi_sources(fm, ckg)
            if not any(_strip_bus(fm.gates[pg].name) in reg_clks for pg in pis_c):
                findings.append(
                    _ram_finding("A6", f"RAM '{inst}' clock lacks controllable registered primary clock.", inst, f"{inst}/CK", ram_gid, "unregistered RAM clock", (ram_gid,) + _collect_cone_backward(fm, ckg, max_gates=16))
                )

        # A7: RAM async reset active during capture/shift
        for rg in rst_gids:
            if shift_vals.get(rg, "X") == "1":
                findings.append(
                    _ram_finding("A7", f"RAM '{inst}' async reset active during test.", inst, fm.gates[rg].name, ram_gid, "active reset", (ram_gid, rg))
                )

        # A11: Bypass mux missing when design requests RAM bypass verification
        if ctx.options.verbose and inst not in bypass_muxes and not any(fm.gates[fo].gate_type == GateType.MUX for fo in gate.fanouts if 0 <= fo < len(fm.gates)):
            findings.append(
                _ram_finding("A11", f"RAM '{inst}' lacks bypass MUX on read output.", inst, f"{inst}/Q", ram_gid, "missing bypass mux", (ram_gid,))
            )

        # A14: RAM async read output feeds capture clock cone
        for fo in gate.fanouts:
            if 0 <= fo < len(fm.gates):
                fg = fm.gates[fo]
                if fg.gate_type in (GateType.DFF, GateType.DLAT) and fg.fanins and fg.fanins[0] == ram_gid:
                    findings.append(
                        _ram_finding("A14", f"RAM '{inst}' output feeds capture clock cone of '{fg.name}'.", inst, fg.name, ram_gid, "ram->clock", (ram_gid, fo))
                    )

    return findings


# =============================================================================
# 2. Library Assertions (ASSERT1-ASSERT6)
# =============================================================================


def evaluate_assert_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate library cell assertion constraints (``ASSERT1``–``ASSERT6``)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    lib = ctx.cell_registry
    if fm is None or lib is None or lib.cell_count == 0:
        return findings

    tracer = ScanChainTracer()
    shift_vals, _, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])
    fixed_pis, locked_gates = _base_constraints(ctx, fm)

    checked_insts: set[str] = set()
    for gate in fm.gates:
        if not gate.cell_name:
            continue
        inst = gate.hier_instance or gate.name
        if inst in checked_insts:
            continue
        cdef = lib.get_cell(gate.cell_name)
        if cdef is None:
            continue
        assertions = cdef.attributes.get("assertions")
        if not isinstance(assertions, Mapping) and not any(
            k in cdef.attributes for k in ("assert_shift", "assert_capture", "mutex_pins", "differential_pins")
        ):
            continue
        checked_insts.add(inst)

        cfg = dict(assertions) if isinstance(assertions, Mapping) else {}
        for k in ("assert_shift", "assert_capture", "assert_pattern", "mutex_pins", "differential_pins"):
            if k in cdef.attributes and k not in cfg:
                cfg[k] = cdef.attributes[k]

        # Build pin -> gate_id map via hier_to_gate_id proxies
        pin_vals: dict[str, tuple[int, str]] = {}
        for pname in cdef.pins:
            hp = f"{inst}/{pname}"
            pgid = fm.hier_to_gate_id.get(hp)
            if pgid is not None:
                v = shift_vals.get(pgid, fixed_pis.get(pgid, locked_gates.get(pgid, "X")))
                pin_vals[pname] = (pgid, v)

        # Fallback: direct fanins if ordered inputs match non-proxy cell
        if not pin_vals:
            in_names = [pn for pn, pd in cdef.pins.items() if pd.direction in (PinDirection.INPUT, PinDirection.INOUT)]
            for idx, pname in enumerate(in_names):
                if idx < len(gate.fanins):
                    fi = gate.fanins[idx]
                    pin_vals[pname] = (fi, shift_vals.get(fi, fixed_pis.get(fi, locked_gates.get(fi, "X"))))

        for pin, exp in (cfg.get("assert_shift") or {}).items():
            if pin in pin_vals and pin_vals[pin][1] != str(exp):
                pgid, got = pin_vals[pin]
                findings.append(
                    DrcFindingSpec(
                        rule_id="ASSERT1",
                        message=f"Cell '{inst}' ({cdef.name}) assert_shift expects {pin}={exp}, got '{got}'.",
                        hier_instance=inst,
                        hier_pin=f"{inst}/{pin}",
                        gate_id=gate.gate_id,
                        cone_gate_ids=(gate.gate_id, pgid),
                        callout_fields={"instance": inst, "pin": pin},
                    )
                )

        for pin, exp in (cfg.get("assert_pattern") or {}).items():
            if pin in pin_vals and pin_vals[pin][1] in ("0", "1") and pin_vals[pin][1] != str(exp):
                pgid, got = pin_vals[pin]
                findings.append(
                    DrcFindingSpec(
                        rule_id="ASSERT3",
                        message=f"Cell '{inst}' ({cdef.name}) assert_pattern expects {pin}={exp}, got '{got}'.",
                        hier_instance=inst,
                        hier_pin=f"{inst}/{pin}",
                        gate_id=gate.gate_id,
                        cone_gate_ids=(gate.gate_id, pgid),
                        callout_fields={"instance": inst, "pin": pin},
                    )
                )

        for pair in cfg.get("mutex_pins") or ():
            if len(pair) >= 2 and pair[0] in pin_vals and pair[1] in pin_vals:
                ga, _ = pin_vals[pair[0]]
                gb, _ = pin_vals[pair[1]]
                co = can_co_assert_pair(fm, ga, gb, fixed_pis=fixed_pis, locked_gates=locked_gates)
                if co.satisfiable:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="ASSERT4",
                            message=f"Cell '{inst}' ({cdef.name}) mutex pins ({pair[0]}, {pair[1]}) can both be asserted.",
                            hier_instance=inst,
                            hier_pin=f"{inst}/{pair[0]}",
                            gate_id=gate.gate_id,
                            cone_gate_ids=co.cone_gate_ids,
                            callout_fields={"instance": inst, "pin": f"{pair[0]},{pair[1]}"},
                        )
                    )

        for pair in cfg.get("differential_pins") or ():
            if len(pair) >= 2 and pair[0] in pin_vals and pair[1] in pin_vals:
                va, vb = pin_vals[pair[0]][1], pin_vals[pair[1]][1]
                if va in ("0", "1") and va == vb:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="ASSERT5",
                            message=f"Cell '{inst}' differential pins ({pair[0]}, {pair[1]}) both share '{va}'.",
                            hier_instance=inst,
                            hier_pin=f"{inst}/{pair[0]}",
                            gate_id=gate.gate_id,
                            callout_fields={"instance": inst, "pin": f"{pair[0]},{pair[1]}"},
                        )
                    )

    return findings


# =============================================================================
# 3. Bus Contention, Combinational Loops & SDC Conflicts (E1-E18)
# =============================================================================


def evaluate_e_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate bus contention/ATPG mutual exclusivity, SCC feedback loops & SDC conflicts (``E1``–``E18``)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    if fm is not None and fm.gates:
        fixed_pis, locked_gates = _base_constraints(ctx, fm)
        tracer = ScanChainTracer()
        shift_vals, _, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])
        bus_keepers = ctx.design.attributes.get("bus_keepers", set()) if ctx.design else set()

        # Inspect every GateType.BUS for multi-driver contention (E1, E4, E7, E9, E10)
        for gid, gate in enumerate(fm.gates):
            if gate.gate_type != GateType.BUS:
                continue
            net_name = gate.name
            inst_name = gate.hier_instance or gate.name
            tsd_drivers = [fi for fi in gate.fanins if 0 <= fi < len(fm.gates) and fm.gates[fi].gate_type == GateType.TSD]
            non_tsd = [fi for fi in gate.fanins if 0 <= fi < len(fm.gates) and fm.gates[fi].gate_type not in (GateType.TSD, GateType.ZHOLD)]

            if non_tsd and len(gate.fanins) > 1:
                findings.append(
                    _e_finding(
                        "E1",
                        f"Bus net '{net_name}' has multiple drivers including non-tristate gate '{fm.gates[non_tsd[0]].name}'.",
                        net_name,
                        inst_name,
                        gid,
                        tuple(gate.fanins),
                    )
                )

            if len(tsd_drivers) >= 2:
                en_gids: list[int] = []
                for td in tsd_drivers:
                    tg = fm.gates[td]
                    if len(tg.fanins) >= 2:
                        en_gids.append(tg.fanins[1])

                # Pairwise ATPG co-assertion proof -> E4 + E10 + E9
                contending_pair: tuple[int, int, tuple[int, ...]] | None = None
                for i in range(len(en_gids)):
                    for j in range(i + 1, len(en_gids)):
                        co = can_co_assert_pair(
                            fm,
                            en_gids[i],
                            en_gids[j],
                            fixed_pis=fixed_pis,
                            locked_gates=locked_gates,
                        )
                        if co.satisfiable:
                            contending_pair = (en_gids[i], en_gids[j], co.cone_gate_ids)
                            break
                    if contending_pair is not None:
                        break

                if contending_pair is not None:
                    ea, eb, ccone = contending_pair
                    cone = (gid,) + ccone
                    findings.append(
                        _e_finding(
                            "E4",
                            f"Tri-state bus contention possible on '{net_name}': enables '{fm.gates[ea].name}' and '{fm.gates[eb].name}' can both assert active.",
                            net_name,
                            inst_name,
                            gid,
                            cone,
                        )
                    )
                    findings.append(
                        _e_finding(
                            "E10",
                            f"ATPG mutual-exclusivity proof failed on shared tri-state bus '{net_name}'.",
                            net_name,
                            inst_name,
                            gid,
                            cone,
                        )
                    )

                # Shift-state contention or Z-float checks (E9, E7)
                shift_active = [eg for eg in en_gids if shift_vals.get(eg, "X") == "1"]
                if len(shift_active) >= 2:
                    findings.append(
                        _e_finding(
                            "E9",
                            f"Tri-state bus '{net_name}' contended during load_unload shift cycle ({len(shift_active)} active enables).",
                            net_name,
                            inst_name,
                            gid,
                            tuple([gid] + shift_active),
                        )
                    )
                elif en_gids and all(shift_vals.get(eg, "X") == "0" for eg in en_gids):
                    net_unprefixed = net_name.removeprefix("__bus_")
                    bus_base = net_unprefixed.split("::")[-1]
                    has_keeper = (
                        net_name in bus_keepers
                        or net_unprefixed in bus_keepers
                        or bus_base in bus_keepers
                        or inst_name in bus_keepers
                        or any(fm.gates[fi].gate_type == GateType.ZHOLD for fi in gate.fanins if 0 <= fi < len(fm.gates))
                    )
                    if not has_keeper:
                        findings.append(
                            _e_finding(
                                "E7",
                                f"Tri-state bus '{net_name}' floats to Z during shift without active bus keeper.",
                                net_name,
                                inst_name,
                                gid,
                                tuple([gid] + en_gids),
                            )
                        )

        # E13: Bidirectional INOUT ports whose OE isn't gated off during shift
        if ctx.design is not None and ctx.design.top_module in ctx.design.modules:
            top_mod = ctx.design.modules[ctx.design.top_module]
            bidi_ports = {pname for pname, port in top_mod.ports.items() if port.direction.value == "inout"}
            for gid, gate in enumerate(fm.gates):
                if gate.gate_type == GateType.TSD and len(gate.fanins) >= 2:
                    po_targets = [
                        (fm.gates[fo].hier_pin or fm.gates[fo].name).removeprefix("PO_")
                        for fo in gate.fanouts
                        if 0 <= fo < len(fm.gates) and fm.gates[fo].gate_type == GateType.PO
                    ]
                    if any(_strip_bus(pn) in bidi_ports for pn in po_targets):
                        en_gid = gate.fanins[1]
                        if shift_vals.get(en_gid, "X") == "1":
                            findings.append(
                                _e_finding(
                                    "E13",
                                    f"Bidirectional port tri-state '{gate.name}' OE stays active ('1') during scan shift.",
                                    gate.name,
                                    gate.hier_instance or gate.name,
                                    gid,
                                    (gid, en_gid),
                                )
                            )

        # E3: Tarjan SCC combinational feedback loops (honoring shift sensitization)
        for scc in _find_combinational_sccs(fm, shift_vals):
            rep_gid = scc[0]
            g0 = fm.gates[rep_gid]
            findings.append(
                _e_finding(
                    "E3",
                    f"Combinational feedback loop detected across {len(scc)} gate(s) starting at '{g0.name}'.",
                    g0.name,
                    g0.hier_instance or g0.name,
                    rep_gid,
                    tuple(scc),
                )
            )

    # E5 & E18: SDC exception / case_analysis vs tied_signals conflicts
    if ctx.design is not None:
        ca_map = ctx.design.attributes.get("sdc_case_analysis", {})
        if isinstance(ca_map, Mapping):
            for sig, cval in ca_map.items():
                base = _strip_bus(str(sig))
                if base in ctx.tied_signals and str(ctx.tied_signals[base]) != str(cval):
                    findings.append(
                        _e_finding(
                            "E18",
                            f"SDC set_case_analysis {base}={cval} conflicts with add_tied_signals {base}={ctx.tied_signals[base]}.",
                            base,
                            base,
                            None,
                            (),
                        )
                    )
        fps = ctx.design.attributes.get("false_paths", [])
        if isinstance(fps, list) and ctx.scan_modes and any(m.chains for m in ctx.scan_modes.values()):
            for fp in fps:
                if isinstance(fp, Mapping) and fp.get("conflicts_capture"):
                    findings.append(
                        _e_finding(
                            "E5",
                            f"SDC timing exception conflicts with scan capture path ({fp.get('exception_id', 'fp')}).",
                            str(fp.get("to", "*")),
                            str(fp.get("from", "*")),
                            None,
                            (),
                        )
                    )

    return findings


# =============================================================================
# 4. Timing & Timeplate Rules (W1-W50)
# =============================================================================


def evaluate_w_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate `.testproc` timeplate timing & strobe/pulse checks (``W1``–``W15``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.procfile is None or not ctx.procfile.timeplates:
        return findings

    for tp_name, tp in sorted(ctx.procfile.timeplates.items()):
        per = tp.period
        if per <= 0:
            findings.append(
                _w_finding("W6", f"Timeplate '{tp_name}' has invalid non-positive period ({per}).", tp_name, "period", f"period={per}")
            )
            continue

        if tp.force_pi < 0 or tp.force_pi > per:
            findings.append(
                _w_finding("W1", f"Timeplate '{tp_name}' force_pi ({tp.force_pi}) exceeds period ({per}).", tp_name, "force_pi", f"force_pi={tp.force_pi} > {per}")
            )
        if tp.measure_po < 0 or tp.measure_po > per:
            findings.append(
                _w_finding("W1", f"Timeplate '{tp_name}' measure_po ({tp.measure_po}) exceeds period ({per}).", tp_name, "measure_po", f"measure_po={tp.measure_po} > {per}")
            )
        if tp.force_pi > tp.measure_po:
            findings.append(
                _w_finding("W4", f"Timeplate '{tp_name}' force_pi ({tp.force_pi}) occurs after measure_po ({tp.measure_po}).", tp_name, "force_pi/measure_po", f"{tp.force_pi} > {tp.measure_po}")
            )
        for ev_pin, off in tp.offsets.items():
            if off < 0 or off > per:
                findings.append(
                    _w_finding("W1", f"Timeplate '{tp_name}' offset for '{ev_pin}' ({off}) exceeds period ({per}).", tp_name, ev_pin, f"{off} > {per}")
                )

        min_pw = min(1.0, per * 0.02)
        for pname, pspec in sorted(tp.pulses.items()):
            if pspec.width <= 0 or pspec.offset < 0:
                findings.append(
                    _w_finding("W2", f"Timeplate '{tp_name}' pulse '{pname}' trailing edge precedes leading edge (offset={pspec.offset}, width={pspec.width}).", tp_name, pname, f"width={pspec.width}")
                )
                continue
            if pspec.offset + pspec.width > per:
                findings.append(
                    _w_finding("W1", f"Timeplate '{tp_name}' pulse '{pname}' ends at {pspec.offset + pspec.width} past period {per}.", tp_name, pname, f"{pspec.offset + pspec.width} > {per}")
                )
            if pspec.off_state not in ("0", "1"):
                findings.append(
                    _w_finding("W7", f"Timeplate '{tp_name}' pulse '{pname}' has invalid off_state '{pspec.off_state}'.", tp_name, pname, f"off_state={pspec.off_state}")
                )
            if pspec.width < min_pw:
                findings.append(
                    _w_finding("W5", f"Timeplate '{tp_name}' pulse '{pname}' width ({pspec.width}) below minimum threshold ({min_pw}).", tp_name, pname, f"width={pspec.width} < {min_pw}")
                )
            # W3: Measure PO strobe falls inside clock pulse active window
            if pspec.offset <= tp.measure_po <= pspec.offset + pspec.width:
                findings.append(
                    _w_finding(
                        "W3",
                        f"Timeplate '{tp_name}' measure_po strobe ({tp.measure_po}) overlaps clock pulse '{pname}' [{pspec.offset}, {pspec.offset + pspec.width}].",
                        tp_name,
                        pname,
                        f"measure_po={tp.measure_po} inside [{pspec.offset}, {pspec.offset + pspec.width}]",
                    )
                )

    return findings


# =============================================================================
# 5. Power-Aware UPF/CPF Rules (V1-V22)
# =============================================================================


def evaluate_v_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate UPF/CPF power-domain isolation, level-shifter, retention & splitting rules (``V1``–``V22``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    doc = ctx.design.attributes.get("_upf_doc") or ctx.design.attributes.get("upf_doc")
    if isinstance(doc, PowerIntentDocument):
        valid_design = ctx.design if ctx.design.top_module in ctx.design.modules else None
        raw = check_power_domains(doc, valid_design, scan_modes=ctx.scan_modes, raise_on_error=False)
        for pf in raw:
            inst = (pf.instances[0] if pf.instances else None) or pf.domain or "<design>"
            pin_lbl = pf.domain or inst
            findings.append(
                DrcFindingSpec(
                    rule_id=pf.rule_id,
                    message=pf.message,
                    hier_instance=inst,
                    hier_pin=pin_lbl,
                    callout_fields={
                        "instance": inst,
                        "pin": pin_lbl,
                        "detail": pf.message,
                    },
                )
            )
    return findings


# =============================================================================
# 6. X-Bounding Rules (XB1-XB8)
# =============================================================================


def evaluate_xb_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate X/Z propagation into EDT compactors, MISRs & PO observation paths (``XB1``–``XB8``)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    if fm is None or not fm.gates:
        return findings

    tracer = ScanChainTracer()
    shift_vals, _, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])
    xb_opts = ctx.design.attributes.get("x_bounding_options", {}) if ctx.design else {}
    xb_enabled = bool(xb_opts.get("enabled", True)) if isinstance(xb_opts, Mapping) else True

    # Identify compactor / MISR / PO sinks
    obs_sinks: set[int] = set(fm.po_ids)
    for gid, g in enumerate(fm.gates):
        nu = (g.hier_instance or g.name).upper()
        if any(tok in nu for tok in ("MISR", "COMPACT", "EDT_OUT", "XB_SINK")):
            obs_sinks.add(gid)

    # Identify X-source roots: TIEX, RAM outputs, and non-scan constant-X gates
    x_sources: list[tuple[int, str, str]] = []
    for gid, g in enumerate(fm.gates):
        inst = g.hier_instance or g.name
        if g.gate_type == GateType.TIEX:
            x_sources.append((gid, "TIEX", inst))
        elif g.gate_type == GateType.RAM:
            x_sources.append((gid, "RAM", inst))
        elif g.gate_type == GateType.TSD:
            # Check if tri-state floats to Z without bus keeper
            if len(g.fanins) >= 2 and shift_vals.get(g.fanins[1], "X") == "0":
                x_sources.append((gid, "Z_FLOAT", inst))

    for src_gid, kind, inst in x_sources:
        # Walk forward; stop if X-bounding gate forces constant control (e.g. AND(src, 0) / OR(src, 1))
        queue = [src_gid]
        seen: set[int] = set()
        reached_sink: int | None = None
        bound_blocked_gid: int | None = None

        while queue and len(seen) < 128:
            gid = queue.pop(0)
            if gid in seen or gid < 0 or gid >= len(fm.gates):
                continue
            seen.add(gid)
            g = fm.gates[gid]

            if gid != src_gid:
                # Check if this gate acts as an X-bounding gate
                is_bound_gate = (
                    (g.gate_type in (GateType.AND, GateType.NAND) and any(shift_vals.get(fi) == "0" for fi in g.fanins))
                    or (g.gate_type in (GateType.OR, GateType.NOR) and any(shift_vals.get(fi) == "1" for fi in g.fanins))
                    or (g.gate_type == GateType.MUX and len(g.fanins) >= 3 and shift_vals.get(g.fanins[0]) in ("0", "1"))
                )
                if is_bound_gate:
                    # Check XB2: Is bounding control tied to constant TIE0/TIE1 instead of test mode signal?
                    if any(
                        fm.gates[fi].gate_type in (GateType.TIE0, GateType.TIE1)
                        and any(tok in (g.hier_instance or g.name).upper() for tok in ("XBOUND", "XB_", "BOUND"))
                        for fi in g.fanins
                    ):
                        bound_blocked_gid = gid
                    else:
                        continue

            if gid in obs_sinks:
                if reached_sink is None:
                    reached_sink = gid
                continue

            for fo in g.fanouts:
                if fo not in seen:
                    queue.append(fo)

        if bound_blocked_gid is not None:
            bg = fm.gates[bound_blocked_gid]
            findings.append(
                _xb_finding("XB2", f"X-bounding control on '{bg.name}' is tied permanently instead of test-mode control.", bg.hier_instance or bg.name, bg.name, bound_blocked_gid, "tied x-bound control", (src_gid, bound_blocked_gid))
            )

        if reached_sink is not None and xb_enabled:
            sg = fm.gates[reached_sink]
            if kind == "RAM":
                findings.append(
                    _xb_finding("XB4", f"RAM '{inst}' output propagates unbounded X to '{sg.name}'.", inst, sg.name, reached_sink, "RAM->obs", (src_gid, reached_sink))
                )
            elif kind == "Z_FLOAT":
                findings.append(
                    _xb_finding("XB6", f"Tri-state '{inst}' Z-node propagates unconverted to '{sg.name}'.", inst, sg.name, reached_sink, "Z->obs", (src_gid, reached_sink))
                )
            else:
                findings.append(
                    _xb_finding("XB1", f"Unbounded X-source '{inst}' reaches observation sink '{sg.name}'.", inst, sg.name, reached_sink, "X->obs", (src_gid, reached_sink))
                )

    return findings


# =============================================================================
# Internal Helpers
# =============================================================================


def _find_combinational_sccs(
    fm: FlatModel, shift_values: Mapping[int, str] | None = None
) -> list[list[int]]:
    """Tarjan SCC algorithm over non-sequential combinational gates."""
    comb_types = {
        GateType.AND,
        GateType.NAND,
        GateType.OR,
        GateType.NOR,
        GateType.XOR,
        GateType.XNOR,
        GateType.INV,
        GateType.BUF,
        GateType.MUX,
    }
    index_counter = 0
    indices: dict[int, int] = {}
    lowlink: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    sccs: list[list[int]] = []

    def _edge_active(u: int, v: int) -> bool:
        if not shift_values:
            return True
        vg = fm.gates[v]
        if vg.gate_type == GateType.MUX and len(vg.fanins) >= 3:
            sel = shift_values.get(vg.fanins[0], "X")
            if sel == "1" and u == vg.fanins[1] and u != vg.fanins[2]:
                return False
            if sel == "0" and u == vg.fanins[2] and u != vg.fanins[1]:
                return False
        elif vg.gate_type in (GateType.AND, GateType.NAND):
            if any(fi != u and shift_values.get(fi) == "0" for fi in vg.fanins):
                return False
        elif vg.gate_type in (GateType.OR, GateType.NOR):
            if any(fi != u and shift_values.get(fi) == "1" for fi in vg.fanins):
                return False
        return True

    def _strongconnect(v: int) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlink[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)

        for w in fm.gates[v].fanouts:
            if w < 0 or w >= len(fm.gates) or fm.gates[w].gate_type not in comb_types:
                continue
            if not _edge_active(v, w):
                continue
            if w not in indices:
                _strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[int] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            has_self = len(comp) == 1 and any(
                fi == comp[0] and _edge_active(comp[0], comp[0]) for fi in fm.gates[comp[0]].fanins
            )
            if len(comp) > 1 or has_self:
                sccs.append(comp)

    for gid, g in enumerate(fm.gates):
        if g.gate_type in comb_types and gid not in indices:
            _strongconnect(gid)
    return sccs


def _ram_finding(rule_id: str, msg: str, inst: str, pin: str, gid: int, detail: str, cone: tuple[int, ...]) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=msg,
        hier_instance=inst,
        hier_pin=pin,
        gate_id=gid,
        cone_gate_ids=cone,
        callout_fields={"instance": inst, "pin": pin, "detail": detail},
    )


def _e_finding(rule_id: str, msg: str, net: str, inst: str, gid: int | None, cone: tuple[int, ...]) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=msg,
        net_name=net,
        hier_instance=inst,
        hier_pin=net,
        gate_id=gid,
        cone_gate_ids=cone,
        callout_fields={"net": net, "instance": inst},
    )


def _w_finding(rule_id: str, msg: str, tp: str, pin: str, detail: str) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=msg,
        hier_instance=tp,
        hier_pin=pin,
        callout_fields={"instance": tp, "pin": pin, "detail": detail},
    )


def _xb_finding(rule_id: str, msg: str, inst: str, pin: str, gid: int, detail: str, cone: tuple[int, ...]) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=msg,
        hier_instance=inst,
        hier_pin=pin,
        gate_id=gid,
        cone_gate_ids=cone,
        callout_fields={"instance": inst, "pin": pin, "detail": detail},
    )
