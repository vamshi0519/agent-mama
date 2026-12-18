"""Phase 02 / Milestone M002 verification tests.

Validates the 903-command Tessent Knowledge Base (commands_kb.json), schema
integrity, deterministic minimum-typing prefix resolution, switch resolution,
ambiguity diagnostics, and offline help formatting.
"""

from __future__ import annotations

import copy
import json
import unittest

from agent_mama.errors import KnowledgeError, TessentCommandError
from agent_mama.knowledge import (
    DEFAULT_COMMANDS_KB_PATH,
    VALID_CHAPTERS,
    get_default_commands_kb,
    load_commands_kb,
    validate_commands_kb,
)


class TestPhase02CommandsKB(unittest.TestCase):
    """Milestone M002 test suite."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_data = json.loads(DEFAULT_COMMANDS_KB_PATH.read_text(encoding="utf-8"))
        cls.kb = get_default_commands_kb()

    def test_903_commands_present_and_zero_schema_errors(self) -> None:
        self.assertTrue(DEFAULT_COMMANDS_KB_PATH.is_file())
        errors = validate_commands_kb(self.raw_data, expected_count=903)
        self.assertEqual(errors, [])
        self.assertEqual(self.kb.command_count, 903)

    def test_chapters_and_core_workflow_commands_present(self) -> None:
        chapters_seen = {spec.chapter for spec in self.kb.commands.values()}
        self.assertEqual(chapters_seen, set(VALID_CHAPTERS))

        required_core = (
            "set_context",
            "set_system_mode",
            "read_cell_library",
            "read_liberty",
            "read_verilog",
            "set_current_design",
            "run_synthesis",
            "write_design",
            "check_design_rules",
            "analyze_drc_violation",
            "set_test_logic",
            "set_scan_insertion_options",
            "add_scan_mode",
            "analyze_scan_chains",
            "insert_test_logic",
            "write_atpg_setup",
            "write_scan_order",
            "import_scan_mode",
            "create_patterns",
            "compress_patterns",
            "write_patterns",
            "read_patterns",
            "report_statistics",
            "analyze_fault",
            "run_testbench_simulations",
            "analyze_simulation_mismatches",
            "open_visualizer",
            "add_schematic_connections",
            "add_schematic_callout",
            "iApply",
        )
        for cmd_name in required_core:
            spec = self.kb.resolve_command(cmd_name, allow_prefix=False)
            self.assertEqual(spec.name, cmd_name)

    def test_every_command_min_prefix_resolves_deterministically(self) -> None:
        for spec in self.kb.commands.values():
            resolved = self.kb.resolve_command(spec.min_prefix)
            self.assertEqual(resolved.name, spec.name)
            # Case-insensitive check on stored min_prefix
            resolved_upper = self.kb.resolve_command(spec.min_prefix.upper())
            self.assertEqual(resolved_upper.name, spec.name)

    def test_exact_match_beats_prefix_shadowing(self) -> None:
        # 'set' is a prefix of 'setenv', 'set_context', etc.
        self.assertEqual(self.kb.resolve_command("set").name, "set")
        # 'read_design' is a prefix of 'read_design_filelist'.
        self.assertEqual(self.kb.resolve_command("read_design").name, "read_design")
        # 'read' is a prefix of 'read_verilog', etc.
        self.assertEqual(self.kb.resolve_command("read").name, "read")

    def test_aliases_and_unknown_and_ambiguous_prefixes(self) -> None:
        self.assertEqual(self.kb.resolve_command("?").name, "help")
        self.assertEqual(self.kb.resolve_command("quit").name, "exit")

        with self.assertRaises(TessentCommandError) as amb_ctx:
            self.kb.resolve_command("set_")
        self.assertEqual(amb_ctx.exception.code, "CMD-002")
        self.assertIn("Ambiguous command prefix 'set_'", amb_ctx.exception.message)
        self.assertIn("set_context", amb_ctx.exception.message)

        with self.assertRaises(TessentCommandError) as unk_ctx:
            self.kb.resolve_command("nonexistent_tessent_cmd")
        self.assertEqual(unk_ctx.exception.code, "CMD-001")

        with self.assertRaises(KnowledgeError):
            self.kb.resolve_command("   ")

    def test_switch_minimum_typing_and_ambiguity(self) -> None:
        wp = self.kb.resolve_command("write_patterns")
        self.assertEqual(self.kb.resolve_switch(wp, "-ver").name, "-verilog")
        self.assertEqual(self.kb.resolve_switch(wp, "-PAR").name, "-parallel")
        self.assertEqual(self.kb.resolve_switch(wp, "-rep").name, "-replace")

        wd = self.kb.resolve_command("write_design")
        self.assertEqual(self.kb.resolve_switch(wd, "-output_f").name, "-output_file")
        self.assertEqual(self.kb.resolve_switch(wd, "-output_d").name, "-output_directory")

        # '-o' is ambiguous between -output_file and -output_directory on write_design.
        with self.assertRaises(TessentCommandError) as sw_amb:
            self.kb.resolve_switch(wd, "-o")
        self.assertEqual(sw_amb.exception.code, "CMD-004")
        self.assertIn("-output_directory", sw_amb.exception.message)
        self.assertIn("-output_file", sw_amb.exception.message)

        with self.assertRaises(TessentCommandError) as sw_unk:
            self.kb.resolve_switch(wd, "-bogus_switch")
        self.assertEqual(sw_unk.exception.code, "CMD-003")

    def test_filtering_and_offline_help(self) -> None:
        setup_cmds = self.kb.list_commands(context="dft -scan", mode="setup")
        setup_names = {c.name for c in setup_cmds}
        self.assertIn("add_clocks", setup_names)
        self.assertIn("set_context", setup_names)

        help_text = self.kb.format_help("write_patt")
        self.assertIn("Command: write_patterns", help_text)
        self.assertIn("-verilog", help_text)
        self.assertIn("ANALYSIS, INSERTION", help_text)

    def test_validator_catches_schema_and_prefix_errors(self) -> None:
        broken = copy.deepcopy(self.raw_data)
        broken["commands"]["set_context"]["min_prefix"] = "set_"
        errs = validate_commands_kb(broken, expected_count=903)
        self.assertTrue(any("set_context" in e and "min_prefix" in e for e in errs))

        broken2 = copy.deepcopy(self.raw_data)
        broken2["commands"]["set_context"]["modes"] = ["invalid_mode"]
        errs2 = validate_commands_kb(broken2, expected_count=903)
        self.assertTrue(any("invalid modes" in e for e in errs2))

    def test_load_commands_kb_from_default_path(self) -> None:
        kb2 = load_commands_kb(DEFAULT_COMMANDS_KB_PATH)
        self.assertEqual(kb2.command_count, 903)


if __name__ == "__main__":
    unittest.main()
