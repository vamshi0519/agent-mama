"""Phase 29 / Milestone M037 verification tests.

Verifies the Ch. 10 & 11 Configuration Data Parser, Validator & Writer engine:
- Hierarchical ``{ Wrapper(id) { prop : val; } }`` lexer/parser & slash headers.
- Metadata schema validation (``validate_config_data``, ``report_config_syntax``)
  and ``DefaultsSpecification`` non-destructive merging.
- Tcl DOM query/mutation commands inside ``TessentShellRuntime``.
- Lossless round-trip serialization (``Milestone M037``).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    ConfigManager,
    format_config_trees,
    parse_config_text,
)
from agent_mama.errors import ConstraintError
from agent_mama.shell import TessentShellRuntime


_SAMPLE_CONFIG = """
// Ch. 10/11 Configuration Sample with comments and slash headers
DefaultsSpecification {
  Scan {
    module_type : block;
  }
  Clock {
    off_state : "0";
    period : 12.5;
  }
}

Core(my_ip)/Scan {
  /* Explicit property overrides default module_type */
  module_type : chip;
  include_elements : {u_reg0, u_reg1};
  TestEn {
    pin : test_en;
    polarity : active_high;
  }
  Mode(edt_fast) {
    type : edt;
    ScanEn {
      pin : u_ctrl/scan_en;
      active_polarity : active_high;
    }
    Clock {
      pin : clk_fast;
    }
  }
}

DftSpecification(my_ip,id1) {
  reuse_existing_scan : on;
  Edt(edt0) {
    channels : 4;
    scan_chains : 16;
  }
}
"""


class TestPhase29ConfigEngine(unittest.TestCase):
    """Milestone M037 hierarchical configuration engine test suite."""

    def test_config_lexer_parser_and_slash_header_shorthand(self) -> None:
        roots = parse_config_text(_SAMPLE_CONFIG, filename="sample.tcd")
        self.assertEqual([r.key for r in roots], ["DefaultsSpecification", "Core(my_ip)", "DftSpecification(my_ip,id1)"])

        core_node = roots[1]
        scan_node = core_node.find_child("Scan")
        self.assertIsNotNone(scan_node)
        self.assertEqual(scan_node.get_property("module_type"), "chip")
        self.assertEqual(scan_node.get_property("include_elements"), ["u_reg0", "u_reg1"])

        mode_node = scan_node.find_child("Mode", "edt_fast")
        self.assertIsNotNone(mode_node)
        scan_en = mode_node.find_child("ScanEn")
        self.assertEqual(scan_en.get_property("pin"), "u_ctrl/scan_en")

        # Malformed config syntax reports CONS-001 with line/col span
        with self.assertRaises(ConstraintError) as err1:
            parse_config_text("Core(bad) {\n  Scan {\n    pin : a;\n}\n", filename="bad.cfg")
        self.assertEqual(err1.exception.code, "CONS-001")
        self.assertEqual(err1.exception.span.file, "bad.cfg")

    def test_defaults_specification_and_schema_validation(self) -> None:
        mgr = ConfigManager()
        mgr.read_config_data(_SAMPLE_CONFIG, is_text=True, validate=True, strict_unknown=True)

        # Clock inside Mode(edt_fast) inherited default off_state='0' and period=12.5
        self.assertEqual(
            mgr.get_config_value("Core(my_ip)/Scan/Mode(edt_fast)/Clock", "off_state"),
            "0",
        )
        self.assertEqual(
            mgr.get_config_value("Core(my_ip)/Scan/Mode(edt_fast)/Clock", "period"),
            12.5,
        )
        # Explicit module_type='chip' on Scan was NOT overwritten by default 'block'
        self.assertEqual(mgr.get_config_value("Core(my_ip)/Scan", "module_type"), "chip")

        syntax_txt = mgr.schemas.report_syntax("Edt")
        self.assertIn("Edt[(<id>)] [repeatable]", syntax_txt)
        self.assertIn("channels : <int>", syntax_txt)

        # Validation catches missing required prop, bad enum, and unknown strict wrapper
        bad_cfg = """
        Core(bad_ip)/Scan {
          Clock {
            off_state : "2";
          }
          UnknownWrapper {
            foo : bar;
          }
        }
        """
        mgr2 = ConfigManager()
        with self.assertRaises(ConstraintError) as v_err:
            mgr2.read_config_data(bad_cfg, is_text=True, validate=True, strict_unknown=True)
        self.assertEqual(v_err.exception.code, "CONS-004")
        self.assertIn("Missing required property 'pin'", v_err.exception.message)
        self.assertIn("Invalid enum value", v_err.exception.message)
        self.assertIn("Unknown configuration wrapper 'UnknownWrapper'", v_err.exception.message)

    def test_config_dom_crud_move_copy_and_tcl_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_file = root / "spec.cfg"
            cfg_file.write_text(_SAMPLE_CONFIG, encoding="utf-8")
            def_file = root / "defaults.cfg"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(f'read_config_data "{cfg_file.as_posix()}" -validate')

                # Introspection & property read/write
                elems = sh.eval("get_config_elements Core(my_ip)/Scan/*")
                self.assertIn("Mode(edt_fast)", elems)
                self.assertEqual(
                    sh.eval("get_config_value DftSpecification(my_ip,id1)/Edt(edt0) -name channels"),
                    "4",
                )
                sh.eval("set_config_value DftSpecification(my_ip,id1)/Edt(edt0)/channels 8")
                self.assertEqual(
                    sh.eval("get_config_value DftSpecification(my_ip,id1)/Edt(edt0)/channels"),
                    "8",
                )

                # Add, copy, move, delete elements
                sh.eval(
                    "add_config_element ScanChain(ch0) -in_wrapper Core(my_ip)/Scan -values {scan_in_pin si0 scan_out_pin so0 length 128}"
                )
                sh.eval("copy_config_element Core(my_ip)/Scan/Mode(edt_fast) -new_id edt_slow")
                sh.eval("add_config_element Mode(holder) -in_wrapper Core(my_ip)/Scan")
                sh.eval("move_config_element Core(my_ip)/Scan/ScanChain(ch0) -to Core(my_ip)/Scan/Mode(holder)")
                self.assertIn(
                    "Core(my_ip)/Scan/Mode(holder)/ScanChain(ch0)",
                    sh.eval("get_config_elements *ScanChain*"),
                )
                sh.eval("delete_config_element Core(my_ip)/Scan/Mode(holder)")
                self.assertEqual(sh.eval("get_config_elements *holder*"), "")

                # display_specification, report_config_syntax, and defaults export
                disp = sh.eval("display_specification DftSpecification(my_ip,id1)")
                self.assertIn("channels : 8;", disp)
                self.assertIn("ScanEn", sh.eval("report_config_syntax ScanEn"))
                sh.eval(f'write_defaults_specification "{def_file.as_posix()}"')
                self.assertTrue(def_file.is_file())
                self.assertEqual(sh.eval("check_config_data -strict"), "PASS")

    def test_m037_roundtrip_serialization_and_validation_fidelity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            out_cfg = root / "roundtrip.cfg"

            mgr1 = ConfigManager()
            mgr1.read_config_data(_SAMPLE_CONFIG, is_text=True, validate=True, strict_unknown=True)
            mgr1.set_config_value("DftSpecification(my_ip,id1)/Edt(edt0)", "scan_chains", "32")
            mgr1.write_config_data(out_cfg, include_defaults=True)

            # Reload in clean manager & validate
            mgr2 = ConfigManager()
            mgr2.read_config_data(out_cfg, validate=True, strict_unknown=True)
            self.assertEqual(
                mgr2.get_config_value("DftSpecification(my_ip,id1)/Edt(edt0)", "scan_chains"),
                32,
            )
            self.assertEqual(
                mgr2.get_config_value("Core(my_ip)/Scan/Mode(edt_fast)/ScanEn", "pin"),
                "u_ctrl/scan_en",
            )
            self.assertEqual(format_config_trees(mgr1.roots), format_config_trees(mgr2.roots))


if __name__ == "__main__":
    unittest.main()
