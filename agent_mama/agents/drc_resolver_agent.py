"""Layer-4 DRC Resolver Agent (Phase 81, M103).

Analyzes active ``C`` / ``S`` / ``T`` / ``D`` / ``E`` / ``P`` / ``W`` DRC violations
using ``DrcKnowledgeBase`` and cone visualization hooks, diagnoses missing setup
constraints (clocks, async resets, ICG test enables, scan definitions), and applies
bounded deterministic Tessent fixes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agent_mama.agents.design_synth_agent import DesignAuditReport
from agent_mama.core.models import DrcViolation
from agent_mama.shell.session import SystemMode


@dataclass(slots=True)
class DrcFixAction:
    """Single diagnosis & fix step applied or recommended by ``DrcResolverAgent``."""

    rule_id: str
    family: str
    occurrence_id: str
    applied: bool
    command: str
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DrcResolutionReport:
    """Outcome summary of autonomous DRC analysis and repair."""

    iterations: int
    initial_error_count: int
    initial_warning_count: int
    final_error_count: int
    final_warning_count: int
    clean: bool
    actions: list[DrcFixAction] = field(default_factory=list)
    remaining_advisories: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "iterations": self.iterations,
            "initial_error_count": self.initial_error_count,
            "initial_warning_count": self.initial_warning_count,
            "final_error_count": self.final_error_count,
            "final_warning_count": self.final_warning_count,
            "clean": self.clean,
            "actions": [a.to_dict() for a in self.actions],
            "remaining_advisories": list(self.remaining_advisories),
        }


def _count_active(violations: list[DrcViolation]) -> tuple[int, int]:
    errs = 0
    warns = 0
    for v in violations:
        if v.waived:
            continue
        sev = str(v.severity.value if hasattr(v.severity, "value") else v.severity).lower()
        if sev == "error":
            errs += 1
        elif sev == "warning":
            warns += 1
    return errs, warns


class DrcResolverAgent:
    """Analyzes C/S/T/D/E/P/W DRC violations and applies exact Tessent fixes."""

    name: str = "DrcResolverAgent"

    def resolve_drcs(
        self,
        runtime: Any,
        audit: DesignAuditReport | None = None,
        *,
        max_iterations: int = 3,
        apply_fixes: bool = True,
    ) -> DrcResolutionReport:
        """Run ``check_design_rules``, diagnose violations, apply deterministic fixes, and re-verify."""
        actions: list[DrcFixAction] = []
        advisories: list[str] = []
        dkb = runtime.session.drc_kb

        if getattr(runtime.session, "flat_model", None) is None and getattr(runtime.session, "design", None) is not None:
            runtime.dispatcher._ensure_flat_model_ready()
        if runtime.session.system_mode == SystemMode.SETUP:
            runtime.eval("set_system_mode analysis -ignore_errors")
        runtime.eval("check_design_rules -ignore_errors")

        init_errs, init_warns = _count_active(runtime.session.drc_violations)
        applied_cmds: set[str] = set()
        iters = 0

        while iters < max(1, int(max_iterations)):
            active = [v for v in runtime.session.drc_violations if not v.waived]
            cur_errs, _cur_warns = _count_active(active)
            if cur_errs == 0 and not active:
                break

            iters += 1
            pending_setup_cmds: list[tuple[DrcViolation, str, str]] = []
            for v in active:
                spec = None
                try:
                    spec = dkb.get_rule(v.rule_id)
                except Exception:
                    pass
                remediation_hint = spec.remediation if spec is not None else ""
                fam = (v.family or v.rule_id[:1]).upper()
                msg_low = v.message.lower()

                # Try cone analysis in ANALYSIS mode for high-precision root diagnosis
                if fam in ("C", "S", "T", "D", "E", "P"):
                    try:
                        runtime.eval(f"analyze_drc_violation {v.occurrence_id}")
                    except Exception:
                        pass

                cmd_to_run: str | None = None
                rationale = remediation_hint or v.message

                if fam == "C":
                    cmd_to_run, rationale = self._suggest_clock_reset_fix(v, runtime, audit, msg_low)
                elif fam == "S":
                    if "scan chain" in msg_low or "no scan" in msg_low or v.rule_id.upper() == "S1":
                        if not any(m.chains for m in runtime.session.scan_modes.values()):
                            cmd_to_run = "add_scan_chains auto_c0 -scan_in si0 -scan_out so0 -scan_enable scan_en"
                            rationale = "Define scan chain before scan insertion."
                elif fam in ("T", "D"):
                    if audit is not None and audit.icg_instances and ("clock gat" in msg_low or "icg" in msg_low):
                        en_sig = next(
                            (p for p in audit.input_ports if "test_en" in p.lower() or "scan_en" in p.lower()),
                            "test_en",
                        )
                        cmd_to_run = f"set_clock_gating -connect test_enable -enable_signal {en_sig}"
                        rationale = "Connect ICG test enable signal for shift controllability."
                elif fam in ("E", "P", "W"):
                    if remediation_hint:
                        advisories.append(f"[{v.rule_id}] {remediation_hint}")

                if cmd_to_run and cmd_to_run not in applied_cmds:
                    pending_setup_cmds.append((v, cmd_to_run, rationale))
                elif not cmd_to_run and remediation_hint:
                    actions.append(
                        DrcFixAction(
                            rule_id=v.rule_id,
                            family=fam,
                            occurrence_id=v.occurrence_id,
                            applied=False,
                            command="",
                            rationale=remediation_hint,
                        )
                    )

            if not apply_fixes or not pending_setup_cmds:
                break

            # Setup modifications require SETUP mode
            runtime.eval("set_system_mode setup -force")
            for v, cmd_s, why in pending_setup_cmds:
                if cmd_s in applied_cmds:
                    continue
                applied_cmds.add(cmd_s)
                ok = True
                try:
                    runtime.eval(cmd_s)
                except Exception as exc:
                    ok = False
                    why = f"{why} (failed: {exc})"
                actions.append(
                    DrcFixAction(
                        rule_id=v.rule_id,
                        family=(v.family or v.rule_id[:1]).upper(),
                        occurrence_id=v.occurrence_id,
                        applied=ok,
                        command=cmd_s,
                        rationale=why,
                    )
                )

            runtime.eval("set_system_mode analysis -ignore_errors")
            runtime.eval("check_design_rules -ignore_errors")

        final_errs, final_warns = _count_active(runtime.session.drc_violations)
        return DrcResolutionReport(
            iterations=iters,
            initial_error_count=init_errs,
            initial_warning_count=init_warns,
            final_error_count=final_errs,
            final_warning_count=final_warns,
            clean=final_errs == 0,
            actions=actions,
            remaining_advisories=advisories,
        )

    def _suggest_clock_reset_fix(
        self,
        v: DrcViolation,
        runtime: Any,
        audit: DesignAuditReport | None,
        msg_low: str,
    ) -> tuple[str | None, str]:
        d_attrs = runtime.session.design.attributes if runtime.session.design is not None else {}
        defined_clks = {c.lower() for c in d_attrs.get("clocks", {})}
        defined_rsts = {r.lower() for r in d_attrs.get("async_reset_signals", {})}

        if "reset" in msg_low or "set" in msg_low or "async" in msg_low:
            if audit is not None:
                for rc in audit.async_resets:
                    if rc.port.lower() not in defined_rsts:
                        return (
                            f"add_async_reset_signals {rc.off_state} {rc.port}",
                            f"Constrain discovered async reset '{rc.port}' (off_state={rc.off_state}).",
                        )
            target_sig = (v.hier_pin or v.net_name or "").split("/")[-1]
            if target_sig and target_sig.lower() not in defined_rsts and target_sig.upper() not in ("RESET", "RN", "SN", "RST"):
                off = "1" if target_sig.lower().endswith(("_n", "n", "_b")) else "0"
                return (
                    f"add_async_reset_signals {off} {target_sig}",
                    f"Constrain async reset signal '{target_sig}' (off_state={off}).",
                )

        if "test-enable" in msg_low or "icg" in msg_low or v.rule_id.upper() == "C22":
            en_sig = "test_en"
            if audit is not None:
                en_sig = next(
                    (p for p in audit.input_ports if "test_en" in p.lower() or "scan_en" in p.lower()),
                    "test_en",
                )
            ic_map = getattr(runtime.dispatcher, "input_constraints", {})
            if en_sig not in ic_map:
                return (
                    f"add_input_constraints {en_sig} -C1",
                    f"Constrain ICG test-enable port '{en_sig}' to 1 during shift ({v.rule_id}).",
                )
            return (
                f"set_clock_gating -connect test_enable -enable_signal {en_sig}",
                f"Connect ICG test_enable for {v.rule_id}.",
            )

        # Otherwise check missing clock constraints against top-level ports
        design = runtime.session.design
        top_ports = set(design.get_top_module().ports.keys()) if design is not None and design.top_module in design.modules else set()
        if v.clock_name and v.clock_name in top_ports and v.clock_name.lower() not in defined_clks:
            return (
                f"add_clocks 0 {v.clock_name} -period 100 -shift -capture",
                f"Register missing clock root '{v.clock_name}' flagged by {v.rule_id}.",
            )
        if audit is not None:
            for cc in audit.clocks:
                if cc.port.lower() not in defined_clks:
                    return (
                        f"add_clocks {cc.off_state} {cc.port} -period {cc.period_ns:g} -shift -capture",
                        f"Register discovered clock root '{cc.port}' flagged by {v.rule_id}.",
                    )
        if v.hier_pin and v.hier_pin.split("/")[0] in top_ports:
            p = v.hier_pin.split("/")[0]
            if p.lower() not in defined_clks:
                return (
                    f"add_clocks 0 {p} -period 100 -shift -capture",
                    f"Constrain top-level clock pin '{p}'.",
                )
        return None, v.message
