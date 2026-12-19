"""Layer-4 Script Authoring Agent (Phase 81, M103).

Dynamically generates clean, human-editable, commented Tessent DFT scripts
(``constraints.do``, ``.dft_spec``, ``.testproc``, and main ``.do``) for *any*
loaded design from its ``DesignAuditReport``. Zero design-specific hardcoding.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from agent_mama.agents.design_synth_agent import DesignAuditReport


@dataclass(slots=True)
class AuthoredScriptsBundle:
    """Paths and editable contents of scripts authored for a target design."""

    output_dir: str
    constraints_do_path: str
    dft_spec_path: str
    testproc_path: str
    flow_do_path: str
    constraints_do: str
    dft_spec: str
    testproc: str
    flow_do: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ScriptAuthorAgent:
    """Generates clean, editable Tessent ``.do``, ``constraints.do``, ``.testproc``, and ``.dft_spec`` scripts."""

    name: str = "ScriptAuthorAgent"

    def author_scripts(
        self,
        audit: DesignAuditReport,
        *,
        output_dir: str | Path,
        verilog_files: Sequence[str | Path] = (),
        cell_libraries: Sequence[str | Path] = (),
        scan_chain_count: int = 1,
        fault_type: str = "stuck",
    ) -> AuthoredScriptsBundle:
        """Synthesize editable script bundle tailored to ``audit`` and write to ``output_dir``."""
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        top = audit.top_module or "top"

        constraints_text = self._build_constraints_do(audit)
        dft_spec_text = self._build_dft_spec(audit, scan_chain_count=scan_chain_count)
        testproc_text = self._build_testproc(audit)

        c_path = out / "constraints.do"
        s_path = out / f"{top}.dft_spec"
        t_path = out / f"{top}.testproc"
        f_path = out / f"{top}_auto_flow.do"

        flow_text = self._build_flow_do(
            audit,
            constraints_path=c_path,
            out_dir=out,
            verilog_files=verilog_files,
            cell_libraries=cell_libraries,
            scan_chain_count=scan_chain_count,
            fault_type=fault_type,
        )

        c_path.write_text(constraints_text, encoding="utf-8")
        s_path.write_text(dft_spec_text, encoding="utf-8")
        t_path.write_text(testproc_text, encoding="utf-8")
        f_path.write_text(flow_text, encoding="utf-8")

        return AuthoredScriptsBundle(
            output_dir=str(out),
            constraints_do_path=str(c_path),
            dft_spec_path=str(s_path),
            testproc_path=str(t_path),
            flow_do_path=str(f_path),
            constraints_do=constraints_text,
            dft_spec=dft_spec_text,
            testproc=testproc_text,
            flow_do=flow_text,
        )

    def _build_constraints_do(self, audit: DesignAuditReport) -> str:
        lines = [
            f"// Constraints for design '{audit.top_module}' (authored by Agent MAMA ScriptAuthorAgent)",
            "// Editable prior to DRC / Scan Insertion",
            "",
        ]
        if audit.clocks:
            lines.append("// Discovered clock root port(s):")
            for clk in audit.clocks:
                lines.append(
                    f"add_clocks {clk.off_state} {clk.port} -period {clk.period_ns:g} -shift -capture"
                )
        else:
            lines.append("// No clock roots detected (pure combinational design or internal clock).")

        if audit.async_resets:
            lines.append("")
            lines.append("// Discovered asynchronous reset/set signal(s) with inactive off-state:")
            for rst in audit.async_resets:
                lines.append(f"add_async_reset_signals {rst.off_state} {rst.port}")

        if audit.icg_instances:
            en_sig = next(
                (p for p in audit.input_ports if "test_en" in p.lower() or "scan_en" in p.lower() or p.lower() == "se"),
                "test_en",
            )
            lines.append("")
            lines.append(f"// Integrated Clock Gating (ICG) cells detected: {len(audit.icg_instances)}")
            lines.append(f"set_clock_gating -connect test_enable -enable_signal {en_sig}")
            if en_sig in audit.input_ports:
                lines.append(f"add_input_constraints {en_sig} -C1")
                lines.append(f"add_tied_signals 1 {en_sig}")

        if audit.bidi_ports:
            lines.append("")
            lines.append(f"// Bidirectional I/O ports detected: {', '.join(audit.bidi_ports)}")
            lines.append("// Ensure test control disables bidi contention during shift/capture.")

        lines.append("")
        return "\n".join(lines)

    def _build_dft_spec(self, audit: DesignAuditReport, *, scan_chain_count: int) -> str:
        clk_note = audit.clocks[0].port if audit.clocks else "none"
        multi_clk = "on" if len(audit.clocks) > 1 else "off"
        lines = [
            f"// Editable DFT Specification for '{audit.top_module}' (Phase 81)",
            f"DftSpecification({audit.top_module}) {{",
            "  design_id : auto_dft;",
            "  Scan {",
            f"    chain_count : {max(1, int(scan_chain_count))};",
            f"    primary_clock : {clk_note};",
            f"    lockup_cells : {multi_clk};",
            "    scan_enable : scan_en;",
            "  }",
            "}",
            "",
        ]
        return "\n".join(lines)

    def _build_testproc(self, audit: DesignAuditReport) -> str:
        clk_defs = []
        shift_pulses = []
        for clk in audit.clocks:
            clk_defs.append(f"  pulse {clk.port} 45 10 {clk.off_state};")
            shift_pulses.append(f"  pulse {clk.port};")

        lines = [
            f"// Editable Tessent Test Procedure File for '{audit.top_module}'",
            "timeplate tp_auto {",
            "  resolution 1ns;",
            "  period 100;",
            "  force_pi 0;",
            "  measure_po 40;",
            *clk_defs,
            "}",
            "",
            "procedure shift {",
            "  timeplate tp_auto;",
            "  cycle {",
            "    force scan_en 1;",
            *shift_pulses,
            "  }",
            "}",
            "",
            "procedure capture {",
            "  timeplate tp_auto;",
            "  cycle {",
            "    force_pi;",
            "    measure_po;",
            "  }",
            "}",
            "",
        ]
        return "\n".join(lines)

    def _build_flow_do(
        self,
        audit: DesignAuditReport,
        *,
        constraints_path: Path,
        out_dir: Path,
        verilog_files: Sequence[str | Path],
        cell_libraries: Sequence[str | Path],
        scan_chain_count: int,
        fault_type: str,
    ) -> str:
        top = audit.top_module
        atpg_base = (out_dir / f"{top}_atpg").as_posix()
        scan_vg = (out_dir / f"{top}_scanned.vg").as_posix()
        par_tb = (out_dir / f"{top}_parallel_tb.v").as_posix()
        ser_tb = (out_dir / f"{top}_serial_tb.v").as_posix()
        chain_cnt = max(1, int(scan_chain_count))

        lines = [
            f"// ==========================================================================",
            f"// Agent MAMA Autonomous DFT & ATPG Flow Script for '{top}'",
            f"// Review and edit any step cleanly before or between runs.",
            f"// ==========================================================================",
            f"set_tsdb_output_directory {{{(out_dir / 'tsdb_outdir').as_posix()}}}",
            "set_context dft -scan -force",
            "",
            "// 1. Cell Libraries & Design Elaboration",
        ]
        for lib in cell_libraries:
            p = Path(lib)
            cmd = "read_liberty" if p.suffix.lower() == ".lib" else "read_cell_library"
            lines.append(f"{cmd} {{{p.as_posix()}}}")
        for vf in verilog_files:
            p = Path(vf)
            fmt = " -format sv" if p.suffix.lower() == ".sv" else ""
            lines.append(f"read_verilog{fmt} {{{p.as_posix()}}}")
        lines.append(f"set_current_design {top}")
        if audit.synthesized_rtl or audit.initial_abstraction in ("rtl", "mixed"):
            lines.append("run_synthesis")

        lines.extend(
            [
                "",
                "// 2. Apply Clocks, Resets & ICG Constraints",
                f"dofile {{{constraints_path.as_posix()}}}",
                "",
                "// 3. DRC Analysis (Auto scan ports ts_si/ts_so/ts_se stitched during insert_test_logic)",
            ]
        )
        lines.extend(
            [
                "set_system_mode analysis -ignore_errors",
                "check_design_rules",
                "",
                "// 4. Scan Insertion & Chain Verification",
                "set_system_mode insertion",
                "insert_test_logic -scan on -write_in_tsdb on -design_id auto_dft",
                "verify_scan_chains -simulate_shift",
                f"write_design -output_file {{{scan_vg}}} -replace",
                f"write_atpg_setup {{{atpg_base}}} -verilog -replace",
                "",
                "// 5. ATPG & Parallel/Serial Simulation Verification",
                f"dofile {{{atpg_base}.dofile}}",
                f"set_fault_type {fault_type}",
                "create_faults",
                "create_patterns -auto",
                "report_statistics",
                f"write_patterns {{{par_tb}}} -verilog -parallel -replace",
                f"write_patterns {{{ser_tb}}} -verilog -serial -replace",
                "run_testbench_simulations -both -clock_monitor",
                "",
            ]
        )
        return "\n".join(lines)
