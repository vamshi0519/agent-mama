"""Layer-4 Multi-Agent Coordinator & Optional Pluggable LLM Hook (Phase 81, M103).

Orchestrates the 4 domain agents (DesignSynthAgent, ScriptAuthorAgent,
DrcResolverAgent, AtpgSimAgent) over ``TessentShellRuntime`` in 100%
deterministic offline mode, with an optional pluggable LLM provider config
for natural-language DFT guidance.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Sequence
from urllib.request import Request, urlopen

from agent_mama.agents.atpg_sim_agent import (
    AtpgCoverageSummary,
    AtpgSimAgent,
    SimVerificationSummary,
)
from agent_mama.agents.design_synth_agent import DesignAuditReport, DesignSynthAgent
from agent_mama.agents.drc_resolver_agent import DrcResolutionReport, DrcResolverAgent
from agent_mama.agents.script_author_agent import AuthoredScriptsBundle, ScriptAuthorAgent
from agent_mama.shell.dispatcher import TessentShellRuntime
from agent_mama.shell.session import SystemMode


@dataclass(slots=True)
class LLMProviderConfig:
    """Optional external LLM guidance configuration (defaults to 100% offline deterministic)."""

    provider: str = "deterministic"  # "deterministic" | "openai_compatible" | "anthropic" | "gemini"
    endpoint: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    timeout_s: float = 15.0

    def is_enabled(self) -> bool:
        return (
            self.provider != "deterministic"
            and bool(self.endpoint)
            and bool(self.api_key_env and os.environ.get(self.api_key_env))
        )

    def summarize_advisory(self, payload: dict[str, Any]) -> str:
        """Return deterministic summary or optional remote natural-language DFT advisory."""
        det_msg = (
            f"DFT Summary for '{payload.get('top_module', 'design')}': "
            f"scan_flops={payload.get('sequential_count', 0)}, "
            f"drc_clean={payload.get('drc_clean', False)}, "
            f"coverage={payload.get('test_coverage_pct', 0.0)}%, "
            f"parallel_pass={payload.get('parallel_passed', False)}, "
            f"serial_pass={payload.get('serial_passed', False)}."
        )
        if not self.is_enabled():
            return det_msg

        api_key = os.environ.get(str(self.api_key_env or ""), "")
        try:
            body = json.dumps(
                {
                    "model": self.model or "default",
                    "messages": [
                        {
                            "role": "system",
                            "content": "Summarize DFT run health concisely in 2 sentences.",
                        },
                        {"role": "user", "content": json.dumps(payload)},
                    ],
                }
            ).encode("utf-8")
            req = Request(
                str(self.endpoint),
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            if choices and choices[0].get("message", {}).get("content"):
                return str(choices[0]["message"]["content"]).strip()
        except Exception:
            pass
        return det_msg


@dataclass(slots=True)
class AgentStepLog:
    """Blackboard trace entry recorded as each specialist agent finishes a phase."""

    agent: str
    phase: str
    ok: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AutonomousDftResult:
    """Complete structured output from ``MultiAgentOrchestrator.run_autonomous_flow``."""

    success: bool
    top_module: str
    output_dir: str
    audit: DesignAuditReport
    scripts: AuthoredScriptsBundle
    drc_report: DrcResolutionReport
    scan_chains_verified: bool
    atpg_summary: AtpgCoverageSummary | None
    parallel_sim: SimVerificationSummary | None
    serial_sim: SimVerificationSummary | None
    nl_advisory: str
    steps: list[AgentStepLog] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "top_module": self.top_module,
            "output_dir": self.output_dir,
            "audit": self.audit.to_dict(),
            "scripts": self.scripts.to_dict(),
            "drc_report": self.drc_report.to_dict(),
            "scan_chains_verified": self.scan_chains_verified,
            "atpg_summary": self.atpg_summary.to_dict() if self.atpg_summary else None,
            "parallel_sim": self.parallel_sim.to_dict() if self.parallel_sim else None,
            "serial_sim": self.serial_sim.to_dict() if self.serial_sim else None,
            "nl_advisory": self.nl_advisory,
            "steps": [s.to_dict() for s in self.steps],
        }


class MultiAgentOrchestrator:
    """Coordinator managing the 5-agent autonomous DFT engineering workflow."""

    def __init__(
        self,
        *,
        runtime: TessentShellRuntime | None = None,
        llm_config: LLMProviderConfig | None = None,
    ) -> None:
        self.runtime = runtime or TessentShellRuntime()
        self.llm_config = llm_config or LLMProviderConfig()
        self.design_agent = DesignSynthAgent()
        self.script_agent = ScriptAuthorAgent()
        self.drc_agent = DrcResolverAgent()
        self.atpg_sim_agent = AtpgSimAgent()

    def run_autonomous_flow(
        self,
        *,
        verilog_files: Sequence[str | Path] = (),
        cell_libraries: Sequence[str | Path] = (),
        top_module: str | None = None,
        output_dir: str | Path | None = None,
        scan_chain_count: int = 1,
        fault_type: str = "stuck",
        verify_serial: bool = True,
        apply_initial_constraints: bool = True,
    ) -> AutonomousDftResult:
        """Execute unseen RTL/netlist -> Scripts -> DRC fix -> Scan -> ATPG -> Sim autonomously."""
        steps: list[AgentStepLog] = []
        work_dir = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="mama_auto_"))
        work_dir.mkdir(parents=True, exist_ok=True)
        tsdb_dir = work_dir / "tsdb_outdir"

        # 1. Design & Synth Agent: Load, synthesize RTL if needed, & audit topology
        if verilog_files or cell_libraries:
            self.design_agent.load_inputs(
                self.runtime,
                verilog_files=verilog_files,
                cell_libraries=cell_libraries,
                top_module=top_module,
                tsdb_dir=tsdb_dir,
            )
        else:
            self.runtime.eval(f"set_tsdb_output_directory {{{tsdb_dir}}}")
            self.runtime.eval("set_context dft -scan -force")

        audit = self.design_agent.audit_design(
            self.runtime,
            auto_synthesize_rtl=True,
            synth_output_dir=work_dir / "synth_out",
        )
        top = audit.top_module
        steps.append(
            AgentStepLog(
                agent=self.design_agent.name,
                phase="audit_and_synth",
                ok=True,
                summary=audit.notes[-1] if audit.notes else f"Audited '{top}'",
            )
        )

        # 2. Script Authoring Agent: Author editable constraints.do, .dft_spec, .testproc, and .do
        scripts = self.script_agent.author_scripts(
            audit,
            output_dir=work_dir,
            verilog_files=verilog_files,
            cell_libraries=cell_libraries,
            scan_chain_count=scan_chain_count,
            fault_type=fault_type,
        )
        steps.append(
            AgentStepLog(
                agent=self.script_agent.name,
                phase="script_authoring",
                ok=True,
                summary=f"Authored 4 editable DFT scripts in '{work_dir}'.",
            )
        )

        # 3. Apply initial authored constraints cleanly in SETUP mode (scan ports auto-created by insert_test_logic)
        if self.runtime.session.system_mode != SystemMode.SETUP:
            self.runtime.eval("set_system_mode setup -force")
        if apply_initial_constraints:
            self.runtime.eval(f"dofile {{{scripts.constraints_do_path}}}")

        # 4. DRC Resolver Agent: Run check_design_rules & resolve missing clocks/resets/etc.
        drc_report = self.drc_agent.resolve_drcs(self.runtime, audit=audit, apply_fixes=True)
        steps.append(
            AgentStepLog(
                agent=self.drc_agent.name,
                phase="drc_resolution",
                ok=drc_report.clean,
                summary=(
                    f"DRC errors: {drc_report.initial_error_count} -> {drc_report.final_error_count} "
                    f"({len(drc_report.actions)} action(s))."
                ),
            )
        )

        # 5. Scan Insertion, Verify Scan Chains & Write ATPG Setup
        if self.runtime.session.system_mode != SystemMode.INSERTION:
            self.runtime.eval("set_system_mode insertion -ignore_errors")
        if audit.sequential_count > 0:
            self.runtime.eval("insert_test_logic -scan on -write_in_tsdb on -design_id auto_dft")
            self.runtime.eval("verify_scan_chains -simulate_shift")
            scan_verified = True
        else:
            self.runtime.eval("insert_test_logic -scan off -write_in_tsdb on -design_id auto_dft")
            scan_verified = True

        scanned_vg = work_dir / f"{top}_scanned.vg"
        atpg_base = work_dir / f"{top}_atpg"
        self.runtime.eval(f"write_design -output_file {{{scanned_vg}}} -replace")
        self.runtime.eval(f"write_atpg_setup {{{atpg_base}}} -verilog -replace")
        steps.append(
            AgentStepLog(
                agent="Orchestrator",
                phase="scan_insertion",
                ok=scan_verified,
                summary=f"Wrote scanned design '{scanned_vg.name}' and ATPG setup.",
            )
        )

        # 6. ATPG & Sim Debug Agent: Transition to patterns context, re-apply constraints, ATPG, Parallel & Serial Sim
        dofile_p = Path(f"{atpg_base}.dofile")
        if dofile_p.is_file():
            self.runtime.eval(f"dofile {{{dofile_p}}}")
        else:
            self.runtime.eval("set_context patterns -scan -force")
        if self.runtime.session.system_mode != SystemMode.SETUP:
            self.runtime.eval("set_system_mode setup -force")
        for rst in audit.async_resets:
            self.runtime.eval(f"add_async_reset_signals {rst.off_state} {rst.port}")
            self.runtime.eval(f"add_tied_signals {rst.off_state} {rst.port}")
            self.runtime.eval(f"add_input_constraints {rst.port} -C{rst.off_state}")
        if audit.icg_instances:
            en_sig = next(
                (p for p in audit.input_ports if "test_en" in p.lower() or "scan_en" in p.lower() or p.lower() == "se"),
                None,
            )
            if en_sig:
                self.runtime.eval(f"add_tied_signals 1 {en_sig}")
                self.runtime.eval(f"add_input_constraints {en_sig} -C1")
        if self.runtime.session.system_mode != SystemMode.ANALYSIS:
            self.runtime.eval("set_system_mode analysis -ignore_errors")

        atpg_summary = self.atpg_sim_agent.run_atpg(
            self.runtime,
            fault_type=fault_type,
            optimize_coverage=True,
        )
        steps.append(
            AgentStepLog(
                agent=self.atpg_sim_agent.name,
                phase="atpg",
                ok=atpg_summary.pattern_count > 0,
                summary=atpg_summary.notes[-1] if atpg_summary.notes else "ATPG completed.",
            )
        )

        par_sim, ser_sim = self.atpg_sim_agent.run_simulations(
            self.runtime,
            output_dir=work_dir,
            top_module=top,
            verify_serial=verify_serial,
        )
        sim_ok = bool(par_sim.passed) and (ser_sim is None or bool(ser_sim.passed))
        steps.append(
            AgentStepLog(
                agent=self.atpg_sim_agent.name,
                phase="simulation",
                ok=sim_ok,
                summary=(
                    f"Parallel pass={par_sim.passed} (mm={par_sim.mismatch_count}), "
                    f"Serial pass={ser_sim.passed if ser_sim else 'skipped'}"
                ),
            )
        )

        advisory = self.llm_config.summarize_advisory(
            {
                "top_module": top,
                "sequential_count": audit.sequential_count,
                "drc_clean": drc_report.clean,
                "test_coverage_pct": atpg_summary.test_coverage_pct,
                "parallel_passed": par_sim.passed,
                "serial_passed": ser_sim.passed if ser_sim else True,
            }
        )

        overall_ok = drc_report.clean and scan_verified and (atpg_summary.pattern_count > 0) and sim_ok
        return AutonomousDftResult(
            success=overall_ok,
            top_module=top,
            output_dir=str(work_dir),
            audit=audit,
            scripts=scripts,
            drc_report=drc_report,
            scan_chains_verified=scan_verified,
            atpg_summary=atpg_summary,
            parallel_sim=par_sim,
            serial_sim=ser_sim,
            nl_advisory=advisory,
            steps=steps,
        )
