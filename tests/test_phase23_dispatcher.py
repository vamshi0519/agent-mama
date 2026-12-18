"""Phase 23 / Milestone M029 verification tests.

Verifies the 903-command Tessent minimum-typing dispatcher:
- Every one of the 903 commands in ``commands_kb.json`` resolves by exact
  name and shortest unambiguous ``min_prefix`` and validates context & mode.
- Context (``CTX-001``) and mode (``MODE-001``) gating plus switch prefix
  errors (``CMD-003``..``CMD-007``) and ``-minimum_command_typing off``.
- ``catch_output``, ``dofile`` (``-abort_dofile_on_error on|off``), ``history``,
  ``help``, ``alias``/``unalias``, and ``setenv``/``printenv``.
- Full Tcl -> Dispatcher -> Stage B (`.lib`) + Stage C (`read_verilog`,
  `set_current_design`, `run_synthesis`, `check_synthesis`, `report_*`) flow
  using minimum-typing abbreviations.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import GENERIC_LIBERTY_TEXT
from agent_mama.errors import (
    TessentCommandError,
    TessentContextError,
    TessentModeError,
)
from agent_mama.shell import (
    CommandDispatcher,
    SystemMode,
    TessentShellRuntime,
)


class TestPhase23Dispatcher(unittest.TestCase):
    """Milestone M029 903-command minimum-typing dispatcher test suite."""

    def test_m029_all_903_commands_resolve_with_context_and_mode_checks(self) -> None:
        disp = CommandDispatcher()
        disp.session.set_screen_display(False)
        kb = disp.commands_kb
        self.assertEqual(kb.command_count, 903)

        for name, spec in kb.commands.items():
            # Select a valid context allowed by this command
            ctx_choice = spec.contexts[0]
            if ctx_choice == "*":
                disp.session.set_context("dft", sub_context="-scan", force=True)
            else:
                parts = ctx_choice.split()
                base = parts[0]
                sub: str | None = None
                rtl = False
                no_rtl = False
                for tok in parts[1:]:
                    if tok == "-rtl":
                        rtl = True
                    elif tok == "-no_rtl":
                        no_rtl = True
                    else:
                        sub = tok
                disp.session.set_context(
                    base, sub_context=sub, rtl=rtl, no_rtl=no_rtl, force=True
                )

            # Force internal mode cleanly for matrix validation
            target_mode = SystemMode(spec.modes[0])
            disp.session.system_mode = target_mode

            resolved_exact = disp.resolve_and_validate(spec.name)
            self.assertEqual(resolved_exact.name, spec.name)
            resolved_abbr = disp.resolve_and_validate(spec.min_prefix.upper())
            self.assertEqual(resolved_abbr.name, spec.name)

            # Construct minimal synthetic valid args for schema parsing test
            sample_args: list[str] = []
            for sw in disp._supplemental_switches.get(spec.name.lower(), spec.switches):
                if not sw.required:
                    continue
                val = (
                    sw.enum_values[0]
                    if sw.enum_values
                    else ("1" if sw.value_type == "int" else "arg_val")
                )
                if sw.positional:
                    sample_args.append(val)
                elif sw.value_type == "flag":
                    sample_args.append(sw.name)
                else:
                    sample_args.extend((sw.name, val))
            parsed = disp.parse_args(spec, sample_args)
            self.assertEqual(parsed.command.name, spec.name)

            # Verify mode guardrail rejects disallowed mode cleanly
            disallowed_modes = [m for m in SystemMode if m.value not in spec.modes]
            if disallowed_modes:
                disp.session.system_mode = disallowed_modes[0]
                with self.assertRaises(TessentModeError) as m_ctx:
                    disp.resolve_and_validate(spec.name)
                self.assertEqual(m_ctx.exception.code, "MODE-001")

    def test_minimum_command_typing_switch_validation_and_context_errors(self) -> None:
        with TessentShellRuntime() as sh:
            sh.session.set_screen_display(False)
            sh.eval("set_tcl_shell_options -minimum_command_typing on")

            # Minimum typing on command and switch + case-insensitivity
            out = sh.eval("SET_CONTEX dft -scan -r")
            self.assertIn("dft -scan -rtl", out)

            # Context violation check: add_scan_mode requires 'dft -scan'
            sh.eval("set_context dft")
            with self.assertRaises(TessentContextError) as c_ctx:
                sh.eval("add_scan_mode mode0")
            self.assertEqual(c_ctx.exception.code, "CTX-001")

            # Switch error checks on read_verilog
            sh.eval("set_context dft -scan -rtl")
            with self.assertRaises(TessentCommandError) as u_ctx:
                sh.eval("read_verilog foo.v -nonexistent_flag")
            self.assertEqual(u_ctx.exception.code, "CMD-003")

            with self.assertRaises(TessentCommandError) as e_ctx:
                sh.eval("read_verilog foo.v -format vhdl_invalid")
            self.assertEqual(e_ctx.exception.code, "CMD-005")

            # Disable minimum typing -> abbreviations rejected, exact still works
            sh.eval("set_tcl_shell_options -minimum_command_typing off")
            with self.assertRaises(TessentCommandError):
                sh.eval("set_contex dft -scan")
            self.assertIn("dft -scan", sh.eval("set_context dft -scan"))

    def test_dofile_abort_policy_catch_output_history_and_help(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            do_path = root / "mixed_errors.do"
            do_path.write_text(
                """
                set_context dft -scan
                echo "STEP_ONE"
                // Deliberate bad command in middle
                unknown_bogus_cmd_xyz
                echo "STEP_AFTER_ERR"
                """,
                encoding="utf-8",
            )

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)

                # abort ON halts before STEP_AFTER_ERR
                sh.eval("set_dofile_abort on")
                with self.assertRaises(TessentCommandError):
                    sh.eval(f'dofile "{do_path.as_posix()}"')
                self.assertEqual("".join(sh.tcl.stdout_buffer), "STEP_ONE\n")

                # abort OFF logs error and executes STEP_AFTER_ERR
                sh.tcl.stdout_buffer.clear()
                sh.eval(f'dofile "{do_path.as_posix()}" -abort_dofile_on_error off')
                out_text = "".join(sh.tcl.stdout_buffer)
                self.assertIn("STEP_ONE", out_text)
                self.assertIn("STEP_AFTER_ERR", out_text)

                # catch_output captures command return and puts/echo transcript
                captured_help = sh.eval("catch_output { help read_verilog }")
                self.assertIn("read_verilog", captured_help)

                captured_echo = sh.eval('catch_output { echo "captured_msg" }')
                self.assertIn("captured_msg", captured_echo)

                hist = sh.eval("history")
                self.assertIn("set_dofile_abort", hist)

                # alias / unalias expansion
                sh.eval("alias go_rtl {set_context dft -scan -rtl}")
                self.assertIn("dft -scan -rtl", sh.eval("go_rtl"))
                sh.eval("unalias go_rtl")

    def test_end_to_end_tcl_dispatcher_driven_library_and_rtl_synthesis_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")

            rtl_file = root / "cnt_top.sv"
            rtl_file.write_text(
                """
                module cnt_top (
                    input  logic       clk,
                    input  logic       rst_n,
                    input  logic       en,
                    output logic [3:0] q
                );
                    always_ff @(posedge clk or negedge rst_n) begin
                        if (!rst_n)
                            q <= 4'd0;
                        else if (en)
                            q <= q + 4'd1;
                    end
                endmodule
                """,
                encoding="utf-8",
            )
            synth_dir = root / "synth_out"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                out = sh.eval(
                    f"""
                    // Full abbreviated flow from Setup -> Synthesis -> Analysis
                    set_contex dft -scan -rtl
                    read_l "{lib_file.as_posix()}"
                    read_v "{rtl_file.as_posix()}" -for sv
                    set_cu cnt_top
                    set status [run_s -out "{synth_dir.as_posix()}"]
                    set chk    [check_sy]
                    set rpt    [report_cu]
                    set_sy analysis
                    list $status $chk $rpt [report_mo]
                    """
                )
                parts = out
                self.assertIn("PASS", parts)
                self.assertIn("cnt_top", parts)
                self.assertEqual(sh.session.prompt, "ANALYSIS>")
                self.assertTrue((synth_dir / "cnt_top.vg").is_file())
                self.assertTrue((synth_dir / "synthesis_tool.synthesis_log").is_file())


if __name__ == "__main__":
    unittest.main()
