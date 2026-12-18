"""General (``G1``–``G14``) & Procedure (``P1``–``P96``) DRC Evaluators.

Stage F Phase 37 (Milestone M047) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): imports Python stdlib, Layer 1
(``agent_mama.core``), and sibling ``agent_mama.dft.drc_engine`` only.
"""

from __future__ import annotations

from typing import Iterable

from agent_mama.core.models import PatternType, PinDirection
from agent_mama.core.procfile_engine import (
    ApplyStmt,
    CallStmt,
    CycleStmt,
    ForceStmt,
    MeasureStmt,
    ProcFileDocument,
    ProcedureSpec,
    PulseStmt,
    TimeplateSpec,
    simulate_test_sequence,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec

_WILDCARD_SIGNALS: frozenset[str] = frozenset(
    {"_pi", "pi", "_po", "po", "_si", "si", "_so", "so", "_clk", "clk_all", "_all"}
)


def _iter_proc_pin_stmts(proc: ProcedureSpec) -> Iterable[ForceStmt | MeasureStmt | PulseStmt]:
    for st in proc.statements:
        if isinstance(st, CycleStmt):
            yield from st.actions
        elif isinstance(st, (ForceStmt, MeasureStmt, PulseStmt)):
            yield st


def _registered_clocks(ctx: DrcContext) -> dict[str, dict]:
    if ctx.design is None:
        return {}
    raw = ctx.design.attributes.get("clocks")
    if isinstance(raw, dict):
        return {str(k): (dict(v) if isinstance(v, dict) else {}) for k, v in raw.items()}
    return {}


def _registered_scan_enables(ctx: DrcContext) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if ctx.design is not None:
        raw = ctx.design.attributes.get("dft_signals")
        if isinstance(raw, dict):
            for sname, meta in raw.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {}
                if meta_d.get("signal_type") == "scan_enable":
                    out[str(meta_d.get("port_name", sname))] = meta_d
    for sm in ctx.scan_modes.values():
        for ch in sm.chains:
            if ch.scan_enable and ch.scan_enable not in out:
                out[ch.scan_enable] = {"active_polarity": "1"}
    if ctx.procfile and "shift" in ctx.procfile.procedures:
        pass
    return out


# =============================================================================
# General Family (G1 - G14)
# =============================================================================


def evaluate_g_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate General DFT sanity rules ``G1``–``G14``."""
    findings: list[DrcFindingSpec] = []
    design = ctx.design

    # G1: No current design set
    if design is None:
        findings.append(
            DrcFindingSpec(
                rule_id="G1",
                message="No current design set before DRC execution.",
            )
        )
        return findings

    top_mod = design.get_top_module()
    top_ports = top_mod.ports

    # G2: Cell library loaded check when design instantiates non-trivial cells
    if ctx.cell_registry is not None and ctx.cell_registry.cell_count == 0:
        # Check if design has any leaf cells not satisfied by built-in primitives
        has_std_cells = any(
            inst.is_leaf_cell and inst.cell_or_module.startswith(("GEN_", "SDFF", "DFF", "BUF", "INV"))
            for _, inst, _ in design.iter_hierarchy()
        )
        if has_std_cells and ctx.options.verbose:
            findings.append(
                DrcFindingSpec(
                    rule_id="G2",
                    message="No cell library loaded before flattening/DRC.",
                    hier_instance=top_mod.name,
                )
            )

    is_patterns_scan = ctx.context_string.startswith("patterns") and "scan" in ctx.context_string
    has_proc = ctx.procfile is not None and bool(ctx.procfile.procedures or ctx.procfile.timeplates)

    # G3: Required test procedure file missing in patterns -scan
    if is_patterns_scan and not has_proc:
        findings.append(
            DrcFindingSpec(
                rule_id="G3",
                message="Required test procedure file missing for patterns -scan context.",
                hier_instance=top_mod.name,
            )
        )

    # G5: No scan chains or scan modes defined in patterns -scan
    total_chains = sum(len(sm.chains) for sm in ctx.scan_modes.values())
    if is_patterns_scan and total_chains == 0:
        findings.append(
            DrcFindingSpec(
                rule_id="G5",
                message="No scan chains or scan modes defined in patterns -scan.",
                hier_instance=top_mod.name,
            )
        )

    # G4 & G6 & G7: Clock vs tied-signal/input-constraint & scan_enable overlap
    clks = _registered_clocks(ctx)
    scan_ens = _registered_scan_enables(ctx)

    for cname in sorted(clks):
        if cname in ctx.tied_signals or cname in ctx.input_constraints:
            cval = ctx.tied_signals.get(cname) or ctx.input_constraints.get(cname)
            findings.append(
                DrcFindingSpec(
                    rule_id="G4",
                    message=f"Clock pin '{cname}' conflicts with tied/constant constraint ({cval}).",
                    clock_name=cname,
                    hier_pin=cname,
                )
            )
        if cname in scan_ens:
            findings.append(
                DrcFindingSpec(
                    rule_id="G7",
                    message=f"Scan enable signal '{cname}' overlaps primary clock pin '{cname}'.",
                    clock_name=cname,
                    hier_pin=cname,
                )
            )

    # G6: Setup constraint references nonexistent top pin
    for pin_set_name, pmap in (
        ("clock", clks),
        ("tied_signal", ctx.tied_signals),
        ("input_constraint", ctx.input_constraints),
    ):
        for pin in sorted(pmap):
            leaf_p = pin.split("[", 1)[0]
            if "/" not in pin and leaf_p not in top_ports:
                findings.append(
                    DrcFindingSpec(
                        rule_id="G6",
                        message=f"Setup {pin_set_name} references nonexistent top-level port '{pin}'.",
                        hier_pin=pin,
                    )
                )

    # G8: Duplicate scan chain names within same ScanMode
    for mname, sm in ctx.scan_modes.items():
        seen_ch: set[str] = set()
        for ch in sm.chains:
            if ch.name in seen_ch:
                findings.append(
                    DrcFindingSpec(
                        rule_id="G8",
                        message=f"Duplicate scan chain name '{ch.name}' declared in mode '{mname}'.",
                        chain_name=ch.name,
                    )
                )
            seen_ch.add(ch.name)

    # G9: Timeplate period validation
    if ctx.procfile is not None:
        for tp in ctx.procfile.timeplates.values():
            if tp.period <= 0.0:
                findings.append(
                    DrcFindingSpec(
                        rule_id="G9",
                        message=f"Timeplate '{tp.name}' period missing or non-positive ({tp.period}).",
                        hier_instance=tp.name,
                    )
                )

    # G12: External pattern set incompatibility with top design PI/PO signature
    if ctx.pattern_set is not None and (
        ctx.pattern_set.attributes.get("external")
        or any(p.pattern_type == PatternType.EXTERNAL for p in ctx.pattern_set.patterns)
    ):
        for pi in ctx.pattern_set.pi_order:
            if pi not in top_ports and "[" not in pi:
                findings.append(
                    DrcFindingSpec(
                        rule_id="G12",
                        message=f"PatternSet PI '{pi}' not found on top design '{top_mod.name}'.",
                        hier_pin=pi,
                    )
                )

    # G13: Test mode enable polarity conflicts with CT0/CT1 input constraint
    for mname, sm in ctx.scan_modes.items():
        for me_pin, req_pol in sm.mode_enable.items():
            con_val = ctx.input_constraints.get(me_pin) or ctx.tied_signals.get(me_pin)
            if con_val is not None and str(con_val) != str(req_pol):
                findings.append(
                    DrcFindingSpec(
                        rule_id="G13",
                        message=(
                            f"ScanMode '{mname}' requires mode_enable '{me_pin}={req_pol}' "
                            f"which conflicts with static constraint '{con_val}'."
                        ),
                        hier_pin=me_pin,
                    )
                )

    return findings


# =============================================================================
# Procedure Family (P1 - P96)
# =============================================================================


def _evaluate_p_timing_geometry(
    tp: TimeplateSpec,
    findings: list[DrcFindingSpec],
) -> None:
    """Check P11-P14 timeplate waveform bounds and strobe/pulse collisions."""
    if tp.period <= 0.0:
        return
    if tp.force_pi < 0.0 or tp.force_pi >= tp.period:
        findings.append(
            DrcFindingSpec(
                rule_id="P11",
                message=f"Timeplate '{tp.name}' force_pi ({tp.force_pi}) outside [0, {tp.period}).",
                hier_instance=tp.name,
            )
        )
    if tp.measure_po < 0.0 or tp.measure_po >= tp.period:
        findings.append(
            DrcFindingSpec(
                rule_id="P12",
                message=f"Timeplate '{tp.name}' measure_po ({tp.measure_po}) outside [0, {tp.period}).",
                hier_instance=tp.name,
            )
        )
    for pulse in tp.pulses.values():
        if pulse.offset < 0.0 or pulse.width <= 0.0 or (pulse.offset + pulse.width) > tp.period:
            findings.append(
                DrcFindingSpec(
                    rule_id="P13",
                    message=(
                        f"Timeplate '{tp.name}' pulse '{pulse.pin}' "
                        f"[{pulse.offset}, {pulse.offset + pulse.width}] exceeds period {tp.period}."
                    ),
                    clock_name=pulse.pin,
                    hier_instance=tp.name,
                )
            )
        if pulse.offset <= tp.measure_po <= (pulse.offset + pulse.width):
            findings.append(
                DrcFindingSpec(
                    rule_id="P14",
                    message=(
                        f"Timeplate '{tp.name}' measure_po ({tp.measure_po}) overlaps clock pulse "
                        f"on '{pulse.pin}' [{pulse.offset}, {pulse.offset + pulse.width}]."
                    ),
                    clock_name=pulse.pin,
                    hier_instance=tp.name,
                )
            )


def _evaluate_p_procedure_body(
    proc: ProcedureSpec,
    doc: ProcFileDocument,
    ctx: DrcContext,
    findings: list[DrcFindingSpec],
) -> None:
    """Evaluate structural, pin-direction, cycle-action, and protocol P-rules for one procedure."""
    top_mod = ctx.design.get_top_module() if ctx.design is not None else None
    top_ports = top_mod.ports if top_mod is not None else {}

    # P2: Empty procedure block (no executable statements)
    if not proc.statements:
        findings.append(
            DrcFindingSpec(
                rule_id="P2",
                message=f"Procedure '{proc.name}' contains zero cycle/control statements.",
                hier_instance=proc.name,
            )
        )
        return

    # P3: Undefined timeplate referenced by procedure or enclosed CycleStmt
    active_tp: TimeplateSpec | None = None
    if proc.timeplate_name:
        active_tp = doc.timeplates.get(proc.timeplate_name)
        if active_tp is None:
            findings.append(
                DrcFindingSpec(
                    rule_id="P3",
                    message=f"Procedure '{proc.name}' references undefined timeplate '{proc.timeplate_name}'.",
                    hier_instance=proc.name,
                )
            )
    elif doc.timeplates:
        active_tp = next(iter(doc.timeplates.values()))

    for st in proc.statements:
        if isinstance(st, CycleStmt) and st.timeplate_ref and st.timeplate_ref not in doc.timeplates:
            findings.append(
                DrcFindingSpec(
                    rule_id="P3",
                    message=f"Cycle in '{proc.name}' references undefined timeplate '{st.timeplate_ref}'.",
                    hier_instance=proc.name,
                )
            )
        elif isinstance(st, CallStmt):
            if doc.get_procedure(st.procedure_name) is None:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P18",
                        message=f"Procedure '{proc.name}' calls undefined procedure '{st.procedure_name}'.",
                        hier_instance=proc.name,
                    )
                )
            elif st.procedure_name == proc.name:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P18",
                        message=f"Procedure '{proc.name}' recursively calls itself.",
                        hier_instance=proc.name,
                    )
                )

    # P4 & P10 & pin-direction rules (P21/P22): Check forced/measured/pulsed pins
    for cyc in (s for s in proc.statements if isinstance(s, CycleStmt)):
        forced_in_cyc: set[str] = set()
        measured_in_cyc: set[str] = set()
        for act in cyc.actions:
            pin = act.pin
            if isinstance(act, ForceStmt):
                forced_in_cyc.add(pin)
            elif isinstance(act, MeasureStmt):
                measured_in_cyc.add(pin)
            if pin in _WILDCARD_SIGNALS and pin not in top_ports:
                continue
            if top_mod is not None:
                base_pin = pin.split("[", 1)[0]
                port = top_ports.get(pin) or top_ports.get(base_pin)
                if port is None and "/" not in pin:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="P4",
                            message=f"Undefined signal '{pin}' referenced in procedure '{proc.name}'.",
                            hier_instance=proc.name,
                            hier_pin=pin,
                        )
                    )
                elif port is not None:
                    if isinstance(act, (ForceStmt, PulseStmt)) and port.direction == PinDirection.OUTPUT:
                        findings.append(
                            DrcFindingSpec(
                                rule_id="P21",
                                message=f"Procedure '{proc.name}' forces/pulses OUTPUT port '{pin}'.",
                                hier_instance=proc.name,
                                hier_pin=pin,
                            )
                        )
                    elif isinstance(act, MeasureStmt) and port.direction == PinDirection.INPUT:
                        findings.append(
                            DrcFindingSpec(
                                rule_id="P22",
                                message=f"Procedure '{proc.name}' measures INPUT-only port '{pin}'.",
                                hier_instance=proc.name,
                                hier_pin=pin,
                            )
                        )
                    if port.direction == PinDirection.INOUT and pin in forced_in_cyc and pin in measured_in_cyc:
                        findings.append(
                            DrcFindingSpec(
                                rule_id="P10",
                                message=f"Bidirectional port '{pin}' measured while simultaneously forced in '{proc.name}'.",
                                hier_instance=proc.name,
                                hier_pin=pin,
                            )
                        )

    stmts_flat = list(_iter_proc_pin_stmts(proc))
    clks = _registered_clocks(ctx)
    scan_ens = _registered_scan_enables(ctx)

    # P5: Missing force_pi prior to measure_po in capture / NCP
    if proc.name == "capture" or proc.kind == "named_capture":
        force_indices = [idx for idx, s in enumerate(stmts_flat) if isinstance(s, ForceStmt)]
        meas_indices = [idx for idx, s in enumerate(stmts_flat) if isinstance(s, MeasureStmt)]
        has_pi_force = any(isinstance(stmts_flat[i], ForceStmt) and stmts_flat[i].pin in ("_pi", "pi") for i in force_indices)
        first_meas = min(meas_indices) if meas_indices else None
        first_pi = min(
            (i for i in force_indices if stmts_flat[i].pin in ("_pi", "pi")),
            default=None,
        )
        if first_meas is not None and (not has_pi_force or (first_pi is not None and first_pi > first_meas)):
            findings.append(
                DrcFindingSpec(
                    rule_id="P5",
                    message=f"Capture procedure '{proc.name}' missing force_pi prior to measure_po.",
                    hier_instance=proc.name,
                )
            )
        # P9: Pulsing conflicting async reset/set and clock in same capture cycle
        for cyc in (s for s in proc.statements if isinstance(s, CycleStmt)):
            pulsed = [a.pin for a in cyc.actions if isinstance(a, PulseStmt)]
            if len(pulsed) > 1:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P9",
                        message=f"Capture cycle in '{proc.name}' pulses multiple signals simultaneously ({pulsed}).",
                        hier_instance=proc.name,
                    )
                )
        # P16: scan_enable left asserted during capture
        for se_pin, meta in scan_ens.items():
            on_pol = str(meta.get("active_polarity", "1"))
            for s in stmts_flat:
                if isinstance(s, ForceStmt) and s.pin == se_pin and str(s.value) == on_pol:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="P16",
                            message=f"Capture procedure '{proc.name}' holds scan_enable '{se_pin}={on_pol}' active.",
                            hier_instance=proc.name,
                            hier_pin=se_pin,
                        )
                    )

    # P6: shift procedure missing clock pulse (and P15 scan_enable check)
    if proc.name == "shift":
        pulses = [s.pin for s in stmts_flat if isinstance(s, PulseStmt)]
        if not pulses:
            findings.append(
                DrcFindingSpec(
                    rule_id="P6",
                    message="shift procedure missing pulse statement on a shift clock.",
                    hier_instance="shift",
                )
            )
        else:
            for p_pin in pulses:
                if active_tp is not None and p_pin not in _WILDCARD_SIGNALS and p_pin not in active_tp.pulses:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="P31",
                            message=f"shift procedure pulses '{p_pin}' which has no pulse definition in timeplate '{active_tp.name}'.",
                            hier_instance="shift",
                            clock_name=p_pin,
                        )
                    )

    # P7: load_unload missing apply shift
    if proc.name == "load_unload":
        has_apply_shift = any(isinstance(s, ApplyStmt) and s.target == "shift" for s in proc.statements)
        if not has_apply_shift:
            findings.append(
                DrcFindingSpec(
                    rule_id="P7",
                    message="load_unload procedure missing 'apply shift' statement.",
                    hier_instance="load_unload",
                )
            )
        # P15: scan_enable off during load_unload
        for se_pin, meta in scan_ens.items():
            on_pol = str(meta.get("active_polarity", "1"))
            off_pol = "0" if on_pol == "1" else "1"
            pre_forces = [
                s.value
                for st in proc.statements
                if isinstance(st, CycleStmt)
                for s in st.actions
                if isinstance(s, ForceStmt) and s.pin == se_pin
            ]
            if pre_forces and pre_forces[-1] == off_pol:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P15",
                        message=f"load_unload sets scan_enable '{se_pin}' to inactive '{off_pol}' before apply shift.",
                        hier_instance="load_unload",
                        hier_pin=se_pin,
                    )
                )

    # P8: test_setup fails to initialize registered clocks to off-states
    if proc.name == "test_setup" and clks:
        forced_map = {s.pin: s.value for s in stmts_flat if isinstance(s, ForceStmt)}
        for cname, cmeta in clks.items():
            off_s = str(cmeta.get("off_state", "0"))
            if cname not in forced_map:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P8",
                        message=f"test_setup fails to initialize clock '{cname}' to off-state '{off_s}'.",
                        hier_instance="test_setup",
                        clock_name=cname,
                    )
                )
            elif str(forced_map[cname]) != off_s:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P8",
                        message=f"test_setup forces clock '{cname}={forced_map[cname]}' conflicting with off-state '{off_s}'.",
                        hier_instance="test_setup",
                        clock_name=cname,
                    )
                )

    # P19: shadow_observe without measure strobe
    if proc.name == "shadow_observe":
        if not any(isinstance(s, MeasureStmt) for s in stmts_flat):
            findings.append(
                DrcFindingSpec(
                    rule_id="P19",
                    message="shadow_observe procedure lacks any measure strobe statement.",
                    hier_instance="shadow_observe",
                )
            )


def evaluate_p_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate Test Procedure & Waveform rules ``P1``–``P96``."""
    doc = ctx.procfile
    if doc is None or (not doc.procedures and not doc.capture_procedures and not doc.timeplates):
        return []

    findings: list[DrcFindingSpec] = []

    # P1: Required core procedures must exist once a procfile is present
    required_procs = ("test_setup", "load_unload", "shift", "capture")
    for req in required_procs:
        if req not in doc.procedures:
            findings.append(
                DrcFindingSpec(
                    rule_id="P1",
                    message=f"Missing required procedure '{req}' in loaded test procedure document.",
                    hier_instance=req,
                )
            )

    # Timeplate geometric checks (P11-P14)
    for tp in doc.timeplates.values():
        _evaluate_p_timing_geometry(tp, findings)

    # Individual procedure body & protocol checks (P2-P10, P15-P31+)
    all_procs = [*doc.procedures.values(), *doc.capture_procedures.values()]
    for proc in all_procs:
        _evaluate_p_procedure_body(proc, doc, ctx, findings)

    # P76-P96: Cycle-accurate waveform simulation validation across standard test flow
    if all(req in doc.procedures for req in required_procs) and doc.timeplates:
        try:
            tl = simulate_test_sequence(
                doc,
                sequence=("test_setup", "load_unload", "capture"),
                shift_count=2,
            )
            if tl.cycle_count == 0 or tl.total_duration_ns <= 0.0:
                findings.append(
                    DrcFindingSpec(
                        rule_id="P76",
                        message="Simulated test procedure sequence produced zero active cycles/duration.",
                    )
                )
        except Exception as exc:
            findings.append(
                DrcFindingSpec(
                    rule_id="P77",
                    message=f"Procedure waveform simulation failed: {exc}",
                )
            )

    return findings


__all__ = [
    "evaluate_g_rules",
    "evaluate_p_rules",
]
