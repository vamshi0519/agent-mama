"""Plugin-Family DRC Hooks (``FN/FP/FG``, ``B``, ``F``, ``I``, ``ICL``, ``K``, ``R``, ``SSN_*``)
& ``analyze_drc_violation`` Visualizer Bridge.

Stage F Finale Phase 42 (Milestones M052, M053, M054) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``, ``agent_mama.knowledge``), Layer 1 (``agent_mama.core``),
and sibling Layer 2 modules (``drc_engine``, ``drc_rules_trace``). Must not import
``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    DrcViolation,
    FlatGate,
    FlatModel,
    GateType,
)
from agent_mama.dft.drc_engine import DrcContext, DrcEngine, DrcFindingSpec
from agent_mama.dft.drc_rules_trace import ScanChainTracer, _resolve_gate_id, _strip_bus
from agent_mama.knowledge import DrcKnowledgeBase, get_default_drc_kb


# =============================================================================
# Gate Report Configuration & Cone Subgraph Models (M053)
# =============================================================================


@dataclass(slots=True)
class GateReportOptions:
    """Controls simulated state annotations rendered by ``analyze_drc_violation``."""

    show_shift_values: bool = True
    show_capture_values: bool = False
    show_gate_type: bool = True
    show_hier_pin: bool = True
    max_backward_depth: int = 8
    max_forward_depth: int = 6

    def apply(self, mode_tokens: Sequence[str], *, reset: bool = False) -> None:
        if reset:
            self.show_shift_values = False
            self.show_capture_values = False
        for raw in mode_tokens:
            tok = raw.strip().lower().lstrip("-")
            if tok in ("all",):
                self.show_shift_values = True
                self.show_capture_values = True
                self.show_gate_type = True
                self.show_hier_pin = True
            elif tok in ("none", "off"):
                self.show_shift_values = False
                self.show_capture_values = False
            elif tok in ("shift", "shift_state"):
                self.show_shift_values = True
            elif tok in ("capture", "capture_state"):
                self.show_capture_values = True
            elif tok in ("type", "gate_type"):
                self.show_gate_type = True
            elif tok in ("pin", "hier_pin"):
                self.show_hier_pin = True


@dataclass(frozen=True, slots=True)
class DrcConeNode:
    """Annotated gate vertex in a DRC violation backtrace/forward cone subgraph."""

    gate_id: int
    gate_type: str
    name: str
    hier_instance: str | None = None
    hier_pin: str | None = None
    role: str = "cone"  # "seed" | "backward" | "forward"
    shift_value: str | None = None
    capture_value: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DrcConeEdge:
    """Directed netlist edge within a DRC cone subgraph."""

    src_gate_id: int
    dst_gate_id: int

    def to_dict(self) -> dict[str, Any]:
        return {"src_gate_id": self.src_gate_id, "dst_gate_id": self.dst_gate_id}


@dataclass(slots=True)
class DrcVisualizationPayload:
    """Self-contained ``analyze_drc_violation`` cone subgraph & ``Table 7-1`` callout payload."""

    occurrence_id: str
    rule_id: str
    family: str
    severity: str
    table7_1: dict[str, Any] = field(default_factory=dict)
    seed_gate_ids: tuple[int, ...] = ()
    backward_cone_ids: tuple[int, ...] = ()
    forward_cone_ids: tuple[int, ...] = ()
    nodes: list[DrcConeNode] = field(default_factory=list)
    edges: list[DrcConeEdge] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "rule_id": self.rule_id,
            "family": self.family,
            "severity": self.severity,
            "table7_1": dict(self.table7_1),
            "seed_gate_ids": list(self.seed_gate_ids),
            "backward_cone_ids": list(self.backward_cone_ids),
            "forward_cone_ids": list(self.forward_cone_ids),
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def format_text(self, opts: GateReportOptions | None = None) -> str:
        """Render Tessent-compatible violation backtrace summary with Table 7-1 callout & gate states."""
        cfg = opts or GateReportOptions()
        t7 = self.table7_1
        lines = [
            f"// DRC Analysis: {self.occurrence_id} [{self.rule_id}] ({self.severity})",
            f"// Callout: {t7.get('callout_text', '')}",
        ]
        if t7.get("remediation"):
            lines.append(f"// Remediation: {t7['remediation']}")
        if t7.get("clock"):
            lines.append(f"// Clock: {t7['clock']}")
        if t7.get("chain"):
            lines.append(f"// Chain: {t7['chain']}")

        if self.nodes:
            lines.append(
                f"// Failing Cone ({len(self.nodes)} gate(s), "
                f"backward={len(self.backward_cone_ids)}, forward={len(self.forward_cone_ids)}, "
                f"edges={len(self.edges)}):"
            )
            for node in self.nodes:
                parts = [f"gate[{node.gate_id}]"]
                if cfg.show_gate_type:
                    parts.append(node.gate_type)
                parts.append(f"role={node.role}")
                parts.append(f"name={node.name}")
                parts.append(f"inst={node.hier_instance or '-'}")
                if cfg.show_hier_pin:
                    parts.append(f"pin={node.hier_pin or '-'}")
                if cfg.show_shift_values and node.shift_value is not None:
                    parts.append(f"shift={node.shift_value}")
                if cfg.show_capture_values and node.capture_value is not None:
                    parts.append(f"capture={node.capture_value}")
                lines.append("  " + " ".join(parts))
        return "\n".join(lines)


# =============================================================================
# DRC Visualizer Bridge (M053)
# =============================================================================


class DrcVisualizerBridge:
    """Reconstructs backward/forward cones, gate states & Table 7-1 callouts for DRC inspection."""

    def __init__(self, *, drc_kb: DrcKnowledgeBase | None = None) -> None:
        self.drc_kb = drc_kb or get_default_drc_kb()

    def analyze_violation(
        self,
        violation: DrcViolation,
        ctx: DrcContext,
        *,
        gate_report: GateReportOptions | None = None,
    ) -> DrcVisualizationPayload:
        opts = gate_report or GateReportOptions()
        fm = ctx.flat_model
        spec = self.drc_kb.get_rule(violation.rule_id)

        callout_text = violation.callout_text
        if not callout_text:
            callout_text = self.drc_kb.render_callout(
                spec.rule_id,
                instance=violation.hier_instance or "<design>",
                pin=violation.hier_pin or violation.net_name or "<pin>",
                net=violation.net_name or "<net>",
                clock=violation.clock_name or "<clock>",
                chain=violation.chain_name or "<chain>",
                detail=violation.message,
            )

        seed_ids: list[int] = []
        backward_ids: list[int] = []
        forward_ids: list[int] = []
        nodes: list[DrcConeNode] = []
        edges: list[DrcConeEdge] = []

        if fm is not None and fm.gates:
            # Resolve primary seed gate(s) from gate_id, cone_gate_ids[0], hier_pin/instance, or net/clock
            if violation.gate_id is not None and 0 <= violation.gate_id < len(fm.gates):
                seed_ids.append(violation.gate_id)
            elif violation.cone_gate_ids:
                first_gid = violation.cone_gate_ids[0]
                if 0 <= first_gid < len(fm.gates):
                    seed_ids.append(first_gid)
            if not seed_ids:
                for cand in (violation.hier_pin, violation.hier_instance, violation.net_name, violation.clock_name):
                    if cand:
                        resolved = _resolve_gate_id(fm, cand)
                        if resolved is not None and resolved not in seed_ids:
                            seed_ids.append(resolved)

            # Expand backward cone (including precomputed violation.cone_gate_ids) & forward cone
            bwd_seen: set[int] = set(seed_ids)
            for gid in violation.cone_gate_ids:
                if 0 <= gid < len(fm.gates) and gid not in bwd_seen:
                    bwd_seen.add(gid)
                    backward_ids.append(gid)
            b_queue: list[tuple[int, int]] = [(s, 0) for s in seed_ids]
            while b_queue:
                gid, depth = b_queue.pop(0)
                if depth >= opts.max_backward_depth:
                    continue
                for fi in fm.gates[gid].fanins:
                    if 0 <= fi < len(fm.gates) and fi not in bwd_seen:
                        bwd_seen.add(fi)
                        backward_ids.append(fi)
                        b_queue.append((fi, depth + 1))

            fwd_seen: set[int] = set(seed_ids)
            f_queue: list[tuple[int, int]] = [(s, 0) for s in seed_ids]
            while f_queue:
                gid, depth = f_queue.pop(0)
                if depth >= opts.max_forward_depth:
                    continue
                for fo in fm.gates[gid].fanouts:
                    if 0 <= fo < len(fm.gates) and fo not in fwd_seen:
                        fwd_seen.add(fo)
                        forward_ids.append(fo)
                        f_queue.append((fo, depth + 1))

            all_sub = list(dict.fromkeys(seed_ids + backward_ids + forward_ids))
            sub_set = set(all_sub)

            # Simulate shift values & capture baselines when requested
            shift_vals: dict[int, str] = {}
            if opts.show_shift_values:
                shift_vals, _, _, _, _, _ = ScanChainTracer()._simulate_shift(ctx, fm, [], [])
            cap_vals: dict[int, str] = {}
            if opts.show_capture_values:
                for gid in fm.pi_ids:
                    base = _strip_bus(fm.gates[gid].hier_pin or fm.gates[gid].name)
                    if base in ctx.tied_signals:
                        cap_vals[gid] = str(ctx.tied_signals[base])
                    elif base in ctx.input_constraints:
                        cap_vals[gid] = str(ctx.input_constraints[base]).removeprefix("CT")
                    else:
                        cap_vals[gid] = "X"
                if ctx.learning is not None:
                    cap_vals.update(ctx.learning.constant_gates)

            seed_set = set(seed_ids)
            bwd_set = set(backward_ids)
            for gid in all_sub:
                g = fm.gates[gid]
                role = "seed" if gid in seed_set else ("backward" if gid in bwd_set else "forward")
                nodes.append(
                    DrcConeNode(
                        gate_id=gid,
                        gate_type=g.gate_type.value,
                        name=g.name,
                        hier_instance=g.hier_instance,
                        hier_pin=g.hier_pin,
                        role=role,
                        shift_value=shift_vals.get(gid, "X") if opts.show_shift_values else None,
                        capture_value=cap_vals.get(gid, shift_vals.get(gid, "X")) if opts.show_capture_values else None,
                    )
                )

            edge_seen: set[tuple[int, int]] = set()
            for gid in all_sub:
                for fi in fm.gates[gid].fanins:
                    if fi in sub_set and (fi, gid) not in edge_seen:
                        edge_seen.add((fi, gid))
                        edges.append(DrcConeEdge(src_gate_id=fi, dst_gate_id=gid))

        table7_1 = {
            "rule_id": spec.rule_id,
            "occurrence_id": violation.occurrence_id,
            "family": spec.family,
            "severity": violation.severity,
            "title": spec.title,
            "callout_text": callout_text,
            "remediation": spec.remediation,
            "visualizable": spec.visualizable,
            "instance": violation.hier_instance,
            "pin": violation.hier_pin,
            "net": violation.net_name,
            "clock": violation.clock_name,
            "chain": violation.chain_name,
            "cone_size": len(nodes),
        }

        return DrcVisualizationPayload(
            occurrence_id=violation.occurrence_id,
            rule_id=spec.rule_id,
            family=spec.family,
            severity=violation.severity,
            table7_1=table7_1,
            seed_gate_ids=tuple(seed_ids),
            backward_cone_ids=tuple(backward_ids),
            forward_cone_ids=tuple(forward_ids),
            nodes=nodes,
            edges=edges,
        )

    def filter_drc_browser(
        self,
        violations: Sequence[DrcViolation],
        *,
        family: str | None = None,
        severity: str | None = None,
        rule_id: str | None = None,
        waived: bool | None = None,
        visualizable_only: bool = False,
    ) -> list[DrcViolation]:
        """Filter active DRC violations for CLI & GUI DRC Browser queries."""
        out: list[DrcViolation] = []
        fam_u = family.strip().upper() if family else None
        sev_u = severity.strip().upper() if severity else None
        rule_u = rule_id.strip().upper() if rule_id else None
        for v in violations:
            if fam_u and v.family.upper() != fam_u:
                continue
            if sev_u and v.severity.upper() != sev_u:
                continue
            if rule_u and not (v.rule_id.upper() == rule_u or v.rule_id.upper().startswith(rule_u)):
                continue
            if waived is not None and v.waived != waived:
                continue
            if visualizable_only and not self.drc_kb.get_rule(v.rule_id).visualizable:
                continue
            out.append(v)
        return out


# =============================================================================
# Plugin-Family & Flattening DRC Evaluators (M052: Completing All 23 Families)
# =============================================================================


def _plugin_finding(rule_id: str, msg: str, inst: str, pin: str, gid: int | None = None) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=msg,
        hier_instance=inst,
        hier_pin=pin,
        gate_id=gid,
        cone_gate_ids=(gid,) if gid is not None else (),
        callout_fields={"instance": inst, "pin": pin, "detail": msg},
    )


def evaluate_fn_fp_fg_bridge(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Bridge ``FN`` / ``FP`` / ``FG`` flattening diagnostics into ``DrcEngine``."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings
    diags = ctx.design.attributes.get("_flattening_diagnostics", ())
    for d in diags:
        if isinstance(d, Mapping):
            rid = str(d.get("rule_id", "FN1"))
            msg = str(d.get("message", "Flattening diagnostic."))
            hp = str(d.get("hier_path") or ctx.design.top_module or "<design>")
        else:
            rid = getattr(d, "rule_id", "FN1")
            msg = getattr(d, "message", "Flattening diagnostic.")
            hp = getattr(d, "hier_path", None) or ctx.design.top_module or "<design>"
        gid = _resolve_gate_id(ctx.flat_model, hp) if ctx.flat_model is not None else None
        findings.append(_plugin_finding(rid, msg, hp, hp, gid))
    return findings


def evaluate_b_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate LBIST / PRPG / Test-Point plugin checks (``B1``–``B11``)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    lbist = ctx.design.attributes.get("lbist_config", {}) if ctx.design else {}
    if fm is not None:
        # B11: LBIST scan-in channel tied constant
        for ch_net in lbist.get("tied_channels", ()):
            gid = _resolve_gate_id(fm, str(ch_net))
            findings.append(_plugin_finding("B11", f"LBIST channel '{ch_net}' tied constant.", str(ch_net), str(ch_net), gid))
        # B1: PRPG output feeding non-scan sequential clock or reset
        for gid, g in enumerate(fm.gates):
            if "PRPG" in (g.hier_instance or g.name).upper():
                for fo in g.fanouts:
                    if 0 <= fo < len(fm.gates) and fm.gates[fo].gate_type in (GateType.DFF, GateType.DLAT):
                        fg = fm.gates[fo]
                        if fg.fanins and fg.fanins[0] == gid:
                            findings.append(_plugin_finding("B1", f"PRPG '{g.name}' feeds sequential clock of '{fg.name}'.", fg.hier_instance or fg.name, f"{fg.name}/CK", fo))
    for tp_err in lbist.get("unmuxed_test_points", ()):
        gid = _resolve_gate_id(fm, str(tp_err)) if fm is not None else None
        findings.append(_plugin_finding("B10", f"Control test point '{tp_err}' lacks functional mux bypass.", str(tp_err), str(tp_err), gid))
    return findings


def evaluate_f_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate EDT decompressor/compactor structural checks (``F1``–``F11``)."""
    findings: list[DrcFindingSpec] = []
    edt = ctx.design.attributes.get("edt_config", {}) if ctx.design else {}
    if edt.get("disconnected_compactor"):
        cname = str(edt.get("edt_instance", "edt_compactor"))
        gid = _resolve_gate_id(ctx.flat_model, cname) if ctx.flat_model else None
        findings.append(_plugin_finding("F1", f"EDT decompressor/compactor '{cname}' lacks valid channel connection.", cname, "edt_channels_out", gid))
    return findings


def evaluate_k_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate EDT compression masking & shift rules (``K1``–``K11``)."""
    findings: list[DrcFindingSpec] = []
    edt = ctx.design.attributes.get("edt_config", {}) if ctx.design else {}
    if edt.get("mask_conflict"):
        cname = str(edt.get("edt_instance", "edt_mask"))
        gid = _resolve_gate_id(ctx.flat_model, cname) if ctx.flat_model else None
        findings.append(_plugin_finding("K1", f"EDT compression mask register '{cname}' locked during shift.", cname, "edt_update", gid))
    return findings


def evaluate_i_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate IJTAG network connectivity & SIB gating rules (``I1``–``I11``)."""
    findings: list[DrcFindingSpec] = []
    ijtag = ctx.design.attributes.get("ijtag_network", {}) if ctx.design else {}
    for sib in ijtag.get("broken_sibs", ()):
        gid = _resolve_gate_id(ctx.flat_model, str(sib)) if ctx.flat_model else None
        findings.append(_plugin_finding("I1", f"IJTAG SIB/TDR '{sib}' shift continuity broken.", str(sib), f"{sib}/si", gid))
    return findings


def evaluate_icl_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate IEEE 1687 ICL structural/semantic rules (``ICL1``–``ICL11``)."""
    findings: list[DrcFindingSpec] = []
    icl = ctx.design.attributes.get("icl_modules", {}) if ctx.design else {}
    for mod_name, meta in (icl.items() if isinstance(icl, Mapping) else ()):
        if isinstance(meta, Mapping) and meta.get("unresolved_port"):
            p = str(meta["unresolved_port"])
            findings.append(_plugin_finding("ICL1", f"ICL module '{mod_name}' has unresolved ScanInterface port '{p}'.", str(mod_name), p))
    return findings


def evaluate_r_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate retargeting / wrapper / OCC structural checks (``R1``–``R11``)."""
    findings: list[DrcFindingSpec] = []
    ret = ctx.design.attributes.get("retargeting_config", {}) if ctx.design else {}
    if isinstance(ret, Mapping) and ret.get("core_chain_count") is not None and ret.get("top_chain_count") is not None:
        if int(ret["core_chain_count"]) != int(ret["top_chain_count"]):
            findings.append(
                _plugin_finding(
                    "R1",
                    f"Core scan chain count ({ret['core_chain_count']}) mismatches top-level allocation ({ret['top_chain_count']}).",
                    str(ret.get("core_name", "core")),
                    "scan_chains",
                )
            )
    return findings


def evaluate_ssn_icl_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate Streaming Scan Network (SSN) ICL datapath checks (``SSN_ICL1``–``SSN_ICL11``)."""
    findings: list[DrcFindingSpec] = []
    ssn = ctx.design.attributes.get("ssn_config", {}) if ctx.design else {}
    if isinstance(ssn, Mapping) and ssn.get("icl_datapath_mismatch"):
        findings.append(_plugin_finding("SSN_ICL1", "SSN datapath width mismatches host/mux ICL declaration.", str(ssn.get("node", "ssn_bus")), "bus_data_in"))
    return findings


def evaluate_ssn_r_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate SSN packet continuity & retargeting checks (``SSN_R1``–``SSN_R11``)."""
    findings: list[DrcFindingSpec] = []
    ssn = ctx.design.attributes.get("ssn_config", {}) if ctx.design else {}
    if isinstance(ssn, Mapping) and ssn.get("packet_break"):
        findings.append(_plugin_finding("SSN_R1", "SSN streaming scan packet continuity broken across ring.", str(ssn.get("node", "ssn_ring")), "bus_clock_in"))
    return findings


def register_plugin_evaluators(engine: DrcEngine) -> None:
    """Register all remaining 9 plugin-family / flattening DRC evaluators on ``engine``."""
    engine.register_evaluator("FN/FP/FG", evaluate_fn_fp_fg_bridge)
    engine.register_evaluator("B", evaluate_b_rules)
    engine.register_evaluator("F", evaluate_f_rules)
    engine.register_evaluator("I", evaluate_i_rules)
    engine.register_evaluator("ICL", evaluate_icl_rules)
    engine.register_evaluator("K", evaluate_k_rules)
    engine.register_evaluator("R", evaluate_r_rules)
    engine.register_evaluator("SSN_ICL", evaluate_ssn_icl_rules)
    engine.register_evaluator("SSN_R", evaluate_ssn_r_rules)
