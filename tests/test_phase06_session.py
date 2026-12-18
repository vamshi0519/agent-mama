"""Phase 06 / Milestones M006-M008 verification tests.

Validates TessentSession context/mode state machine matrix (M006),
TranscriptLogger // command: + timestamped outputs (M007), and offline
help / report_drc_rules queries (M008).
"""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import DesignIR, ModuleDef
from agent_mama.errors import (
    DrcViolationError,
    TessentCommandError,
    TessentContextError,
    TessentModeError,
)
from agent_mama.shell import (
    DesignLevelFlag,
    SystemMode,
    TessentSession,
    TranscriptLogger,
)


def _quiet_session() -> TessentSession:
    return TessentSession(transcript=TranscriptLogger(screen_display=False))


def _dummy_design(name: str = "chip_top") -> DesignIR:
    return DesignIR(top_module=name, modules={name: ModuleDef(name=name)})


class TestPhase06Session(unittest.TestCase):
    """Milestones M006, M007, and M008 test suite."""

    # --- M006: State-machine matrix & guardrails ---

    def test_m006_set_context_valid_and_invalid_combinations(self) -> None:
        with _quiet_session() as sess:
            for sub in (None, "-scan", "-edt", "-test_points", "-ijtag", "-boundary_scan", "-memory_bist", "-logic_bist"):
                ctx = sess.set_context("dft", sub_context=sub, rtl=True)
                self.assertEqual(ctx.base, "dft")
                self.assertEqual(ctx.design_level, DesignLevelFlag.RTL)
                ctx_no = sess.set_context("dft", sub_context=sub, no_rtl=True)
                self.assertEqual(ctx_no.design_level, DesignLevelFlag.NO_RTL)

            for sub in (None, "-scan", "-ijtag", "-scan_retargeting", "-scan_diagnosis", "-bscan", "-memory_bist", "-logic_bist"):
                ctx = sess.set_context("patterns", sub_context=sub)
                self.assertEqual(ctx.base, "patterns")
                self.assertEqual(ctx.design_level, DesignLevelFlag.DEFAULT)

            with self.assertRaises(TessentCommandError):
                sess.set_context("dft", sub_context="-scan", rtl=True, no_rtl=True)
            with self.assertRaises(TessentContextError):
                sess.set_context("patterns", sub_context="-scan", rtl=True)
            with self.assertRaises(TessentContextError):
                sess.set_context("patterns", sub_context="-scan", no_rtl=True)
            with self.assertRaises(TessentContextError):
                sess.set_context("unknown_ctx")
            with self.assertRaises(TessentContextError):
                sess.set_context("dft", sub_context="-bogus")

    def test_m006_mode_transition_matrix_and_force_guardrails(self) -> None:
        with _quiet_session() as sess:
            sess.set_context("dft", sub_context="-scan")
            self.assertEqual(sess.prompt, "SETUP>")

            # Cannot enter ANALYSIS without a loaded design.
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.ANALYSIS)

            # Cannot jump SETUP -> INSERTION directly without ANALYSIS unless forced.
            sess.design = _dummy_design()
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.INSERTION)

            # Fatal DRC errors block SETUP -> ANALYSIS unless ignore_errors/force.
            sess.has_fatal_drc_errors = True
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.ANALYSIS)
            self.assertEqual(sess.set_system_mode(SystemMode.ANALYSIS, ignore_errors=True), SystemMode.ANALYSIS)
            self.assertEqual(sess.prompt, "ANALYSIS>")

            # Fatal DRC errors block ANALYSIS -> INSERTION unless forced.
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.INSERTION)
            sess.has_fatal_drc_errors = False
            self.assertEqual(sess.set_system_mode(SystemMode.INSERTION), SystemMode.INSERTION)
            self.assertEqual(sess.prompt, "INSERTION>")

            # INSERTION <-> ANALYSIS allowed.
            self.assertEqual(sess.set_system_mode(SystemMode.ANALYSIS), SystemMode.ANALYSIS)
            self.assertEqual(sess.set_system_mode(SystemMode.INSERTION), SystemMode.INSERTION)

            # Unsaved modules/patterns block returning to SETUP or switching context without force.
            sess.unsaved_modules = True
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.SETUP)
            with self.assertRaises(TessentModeError):
                sess.set_context("patterns", sub_context="-scan")

            # Force clears dirty flags and returns to SETUP.
            self.assertEqual(sess.set_system_mode(SystemMode.SETUP, force=True), SystemMode.SETUP)
            self.assertFalse(sess.unsaved_modules)

            # patterns -scan forbids INSERTION completely (even with force=True).
            sess.set_context("patterns", sub_context="-scan")
            self.assertEqual(sess.set_system_mode(SystemMode.ANALYSIS), SystemMode.ANALYSIS)
            with self.assertRaises(TessentModeError):
                sess.set_system_mode(SystemMode.INSERTION, force=True)

            # Unsaved patterns block reset_design / delete_design without force.
            sess.unsaved_patterns = True
            with self.assertRaises(TessentModeError):
                sess.reset_design()
            with self.assertRaises(TessentModeError):
                sess.delete_design()

            sess.reset_design(force=True)
            self.assertIsNotNone(sess.design)
            self.assertEqual(sess.system_mode, SystemMode.SETUP)
            sess.delete_design()
            self.assertIsNone(sess.design)

    def test_m006_command_context_and_mode_gating(self) -> None:
        with _quiet_session() as sess:
            sess.design = _dummy_design()
            sess.set_context("dft", sub_context="-scan")

            # insert_test_logic invalid in SETUP, valid in ANALYSIS/INSERTION.
            with self.assertRaises(TessentModeError):
                sess.validate_command("insert_test_logic")

            # create_patterns invalid in dft -scan context.
            with self.assertRaises(TessentContextError):
                sess.validate_command("create_patterns")

            sess.set_system_mode(SystemMode.ANALYSIS)
            self.assertEqual(sess.validate_command("insert_test_l").name, "insert_test_logic")

            sess.set_system_mode(SystemMode.SETUP)
            sess.set_context("patterns", sub_context="-scan")
            sess.set_system_mode(SystemMode.ANALYSIS)
            self.assertEqual(sess.validate_command("create_patterns").name, "create_patterns")
            with self.assertRaises(TessentContextError):
                sess.validate_command("insert_test_logic")

    # --- M007: Transcript logger ---

    def test_m007_transcript_commands_timestamps_and_screen_display(self) -> None:
        screen_buf = io.StringIO()
        transcript = TranscriptLogger(screen_display=True, stream=screen_buf, timestamps=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "run.log"
            with TessentSession(transcript=transcript) as sess:
                sess.set_logfile_handling(log_path)
                sess.record_command("set_context dft -scan")
                sess.transcript.log_note("Loaded design")

                # Suppress screen output while continuing logfile capture.
                sess.set_screen_display(False)
                sess.record_command("check_design_rules")
                sess.transcript.log_warning("Floating input")

                sess.set_screen_display(True)
                sess.transcript.log_error("Fatal clock issue")

                # Refusing overwrite without -replace or -append.
                with self.assertRaises(TessentCommandError):
                    sess.set_logfile_handling(log_path)

            file_text = log_path.read_text(encoding="utf-8")
            screen_text = screen_buf.getvalue()

            self.assertIn("Transcript started", file_text)
            self.assertIn("// [time:", file_text)
            self.assertIn("// command: set_context dft -scan", file_text)
            self.assertIn("// command: check_design_rules", file_text)
            self.assertIn("// Warning:", file_text)
            self.assertIn("// Error:", file_text)

            # Screen skipped the suppressed block while keeping the rest.
            self.assertIn("// command: set_context dft -scan", screen_text)
            self.assertNotIn("// command: check_design_rules", screen_text)
            self.assertNotIn("Floating input", screen_text)
            self.assertIn("Fatal clock issue", screen_text)

            # Verify -append and -replace behavior.
            with TessentSession(transcript=TranscriptLogger(screen_display=False)) as sess2:
                sess2.set_logfile_handling(log_path, append=True)
                sess2.record_command("report_statistics")
            appended_text = log_path.read_text(encoding="utf-8")
            self.assertIn("// command: set_context dft -scan", appended_text)
            self.assertIn("// command: report_statistics", appended_text)

            with TessentSession(transcript=TranscriptLogger(screen_display=False)) as sess3:
                sess3.set_logfile_handling(log_path, replace=True)
                sess3.record_command("exit")
            replaced_text = log_path.read_text(encoding="utf-8")
            self.assertNotIn("// command: set_context dft -scan", replaced_text)
            self.assertIn("// command: exit", replaced_text)

    # --- M008: Offline help & report_drc_rules ---

    def test_m008_offline_help_and_report_drc_rules(self) -> None:
        with _quiet_session() as sess:
            summary = sess.help()
            self.assertIn("903 commands", summary)
            self.assertIn("Ch.2:", summary)

            cmd_help = sess.help("set_contex")
            self.assertIn("Command: set_context", cmd_help)
            self.assertIn("-scan", cmd_help)

            wildcard = sess.help("write_*")
            self.assertIn("write_patterns", wildcard)
            self.assertIn("write_design", wildcard)

            # DRC rule inspection + session override reflection.
            c1_report = sess.report_drc_rules("C1-1")
            self.assertIn("Rule: C1", c1_report)
            self.assertIn("Current Handling: Error", c1_report)

            sess.set_drc_handling("C1", "Warning")
            self.assertEqual(sess.get_drc_handling("C1"), "Warning")
            c1_updated = sess.report_drc_rules("C1")
            self.assertIn("Current Handling: Warning", c1_updated)

            fam_table = sess.report_drc_rules(family="C")
            self.assertIn("C1", fam_table)
            self.assertIn("Warning", fam_table)

            with self.assertRaises(DrcViolationError):
                sess.set_drc_handling("G1", "Ignore")


if __name__ == "__main__":
    unittest.main()
