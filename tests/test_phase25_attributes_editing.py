"""Phase 25 / Milestone M031 verification tests.

Verifies the dynamic typed attribute registry, Ch. 9 attribute inheritance
across modules/instances/pins/scan elements, ``INSERTION>`` structural netlist
editing commands, connectivity validation, and IR -> Verilog parity.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    DesignElaborationManager,
    GENERIC_LIBERTY_TEXT,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError, TessentModeError
from agent_mama.shell import TessentShellRuntime


_EDIT_BASE_VERILOG = """
module child_unit (
    input  logic clk,
    input  logic d_in,
    input  logic se,
    input  logic si,
    output logic q_out
);
    wire n_buf;
    GEN_BUF  u_buf (.A(d_in), .Y(n_buf));
    GEN_SDFF u_ff  (.CK(clk), .D(n_buf), .SE(se), .SI(si), .Q(q_out));
endmodule

module edit_top (
    input  logic clk,
    input  logic a,
    input  logic b,
    input  logic se,
    input  logic si,
    output logic y0,
    output logic y1,
    output logic y_ff
);
    wire n_comb;
    wire n_raw_d;

    GEN_AND2 u_and (.A(a), .B(b), .Y(n_comb));
    GEN_INV  u_inv (.A(n_comb), .Y(n_raw_d));
    GEN_DFF  u_nonscan_ff (.CK(clk), .D(n_raw_d), .Q(y_ff));

    child_unit u_c0 (.clk(clk), .d_in(n_comb), .se(se), .si(si), .q_out(y0));
    child_unit u_c1 (.clk(clk), .d_in(a), .se(se), .si(y0), .q_out(y1));
endmodule
"""


class TestPhase25AttributesEditing(unittest.TestCase):
    """Milestone M031 attribute inheritance & INSERTION> netlist editing tests."""

    def test_attribute_registration_validation_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "top.sv"
            rtl_file.write_text(_EDIT_BASE_VERILOG, encoding="utf-8")
            attr_file = root / "attrs.json"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design edit_top
                    """
                )

                # Register typed enum & int attributes
                sh.eval("register_attribute scan_priority -object_types {instance scan_element} -value_type int -default 5")
                sh.eval("register_attribute clk_group -object_types {instance pin} -value_type enum -enum_values {fast slow async}")
                self.assertIn("scan_priority", sh.eval("get_registered_attributes"))
                self.assertEqual(sh.eval("check_attribute_value clk_group fast"), "fast"[:1].replace("f", "1"))

                # Invalid enum / int values rejected with CMD-015
                with self.assertRaises(TessentCommandError) as bad_enum:
                    sh.eval("check_attribute_value clk_group invalid_grp")
                self.assertEqual(bad_enum.exception.code, "CMD-015")

                with self.assertRaises(TessentCommandError) as bad_int:
                    sh.eval("set_instance_attribute u_nonscan_ff -name scan_priority -value not_an_int")
                self.assertEqual(bad_int.exception.code, "CMD-015")

                sh.eval("set_instance_attribute u_nonscan_ff -name scan_priority -value 42")
                sh.eval("set_instance_attribute u_and -name clk_group -value fast")
                self.assertEqual(
                    sh.eval("get_single_attribute_value [get_instances u_nonscan_ff] -name scan_priority"),
                    "42",
                )

                # Copy, reset, list, report & write/read persistence
                sh.eval("copy_attributes u_nonscan_ff u_inv -names {scan_priority}")
                self.assertEqual(sh.eval("get_instance_attribute u_inv -name scan_priority"), "42")
                sh.eval(f'write_attributes "{attr_file.as_posix()}"')
                self.assertTrue(attr_file.is_file())

                rpt = sh.eval("report_attributes *")
                self.assertIn("scan_priority", rpt)
                self.assertIn("u_nonscan_ff", sh.eval("get_attributed_objects -name scan_priority"))

                sh.eval("reset_attribute_value u_inv -name scan_priority")
                # Reverts cleanly to default 5
                self.assertEqual(sh.eval("get_instance_attribute u_inv -name scan_priority"), "5")

                sh.eval("delete_attribute scan_priority -objects u_nonscan_ff")
                self.assertEqual(sh.eval("get_instance_attribute u_nonscan_ff -name scan_priority"), "5")

                # Read saved attributes back into clean attribute store
                sh.attributes.clear()
                sh.eval(f'read_attributes "{attr_file.as_posix()}"')
                self.assertEqual(sh.eval("get_instance_attribute u_nonscan_ff -name scan_priority"), "42")

    def test_ch9_attribute_inheritance_across_hierarchy_pins_and_scan_elements(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "top.sv"
            rtl_file.write_text(_EDIT_BASE_VERILOG, encoding="utf-8")

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design edit_top
                    set_system_mode analysis
                    register_attribute dft_tier -object_types {{*}} -value_type string -inherit on
                    """
                )

                # Module -> instance -> pin -> scan_element inheritance
                sh.eval("set_module_attribute edit_top -name dft_tier -value TOP_TIER")
                sh.eval("set_instance_attribute u_c0 -name power_domain -value PD_C0")
                sh.eval("set_dont_touch u_c0")

                # Inherit from parent u_c0 onto leaf instance u_c0/u_ff, its pin Q, and its scan_element
                self.assertEqual(
                    sh.eval("get_single_attribute_value u_c0/u_ff/Q -name power_domain"),
                    "PD_C0",
                )
                self.assertEqual(
                    sh.eval("get_single_attribute_value u_c0/u_ff/Q -name dft_tier"),
                    "TOP_TIER",
                )
                # -no_inherit returns empty when only parent defines power_domain
                self.assertEqual(
                    sh.eval("get_single_attribute_value u_c0/u_ff/Q -name power_domain -no_inherit"),
                    "",
                )

                # Phase 24 -filter queries see inherited attributes & dont_touch on scan_elements and pins
                pd_scans = sh.eval("get_name_list [get_scan_elements -filter power_domain==PD_C0]")
                self.assertEqual(pd_scans, "u_c0/u_ff")
                dt_scans = sh.eval("get_name_list [get_scan_elements -filter dont_touch==true]")
                self.assertIn("u_c0/u_ff", dt_scans)
                self.assertNotIn("u_c1/u_ff", dt_scans)

                # Local override wins by default ('local_wins')
                sh.eval("set_instance_attribute u_c0/u_ff -name power_domain -value PD_LOCAL")
                self.assertEqual(
                    sh.eval("get_single_attribute_value u_c0/u_ff/Q -name power_domain"),
                    "PD_LOCAL",
                )

                # Switching policy to 'inherited' prioritizes ancestor over local
                sh.eval("set_attribute_inheritance -attribute power_domain -override_policy inherited")
                self.assertEqual(
                    sh.eval("get_single_attribute_value u_c0/u_ff/Q -name power_domain"),
                    "PD_C0",
                )
                self.assertIn("inherited", sh.eval("get_attribute_inheritance power_domain"))

    def test_insertion_mode_gating_and_structural_netlist_editing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "top.sv"
            rtl_file.write_text(_EDIT_BASE_VERILOG, encoding="utf-8")

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design edit_top
                    """
                )

                # Mode enforcement: netlist editors illegal in SETUP and ANALYSIS
                with self.assertRaises(TessentModeError) as m1:
                    sh.eval("create_instance u_extra -module GEN_INV")
                self.assertEqual(m1.exception.code, "MODE-001")

                sh.eval("set_system_mode analysis")
                with self.assertRaises(TessentModeError) as m2:
                    sh.eval("intercept_connection u_nonscan_ff/D -cell GEN_INV")
                self.assertEqual(m2.exception.code, "MODE-001")

                # Enter INSERTION mode and run full structural netlist edits
                sh.eval("set_system_mode insertion")
                self.assertEqual(sh.session.prompt, "INSERTION>")

                sh.eval(
                    """
                    # Module/port/net/instance creation and wiring
                    create_module helper_stub -blackbox
                    create_port spare_out -direction output
                    create_net n_spare
                    create_instance u_extra_inv -module GEN_INV
                    create_connections u_extra_inv/A n_comb
                    create_connections u_extra_inv/Y n_spare

                    # Uniquify child_unit so u_c1 gets an independent sub-module copy
                    uniquify_instances u_c1 -prefix uniq_

                    # Swap non-scan GEN_DFF -> GEN_SDFF preserving CK/D/Q and wire SE/SI
                    replace_instances u_nonscan_ff -new_cell GEN_SDFF
                    create_connections u_nonscan_ff/SE se
                    create_connections u_nonscan_ff/SI y1

                    # Intercept D pin of u_nonscan_ff with GEN_BUF + buffer insertion on y0 path
                    intercept_connection u_nonscan_ff/D -cell GEN_BUF -instance u_delay_buf -net n_delayed_d
                    insert_buffer u_c0/u_ff/D -cell GEN_BUF

                    # Create and delete/rename operations
                    rename_instance u_extra_inv u_renamed_inv
                    rename_net n_spare n_renamed_spare
                    create_pin u_c1/spare_pin -direction input
                    rename_pin u_c1/spare_pin scan_test_pin
                    delete_pin u_c1/scan_test_pin
                    delete_instance u_renamed_inv
                    delete_net n_renamed_spare
                    delete_port spare_out
                    delete_module helper_stub
                    """
                )

                # Verify design integrity & connectivity check
                top_mod = sh.session.design.get_top_module()
                self.assertEqual(top_mod.instances["u_nonscan_ff"].cell_or_module, "GEN_SDFF")
                self.assertIn("u_delay_buf", top_mod.instances)
                self.assertEqual(
                    top_mod.instances["u_nonscan_ff"].connections["D"][0].net_name,
                    "n_delayed_d",
                )
                self.assertTrue(top_mod.instances["u_c1"].cell_or_module.startswith("uniq_child_unit"))
                self.assertEqual(top_mod.instances["u_c0"].cell_or_module, "child_unit")
                self.assertIn("u_c0", top_mod.instances)
                conn_rpt = sh.eval("validate_netlist_connectivity")
                self.assertIn("PASS", conn_rpt)

    def test_m031_edited_ir_renders_clean_verilog_and_reparses(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "top.sv"
            rtl_file.write_text(_EDIT_BASE_VERILOG, encoding="utf-8")
            out_vg = root / "edited_top.vg"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design edit_top
                    set_system_mode analysis
                    set_system_mode insertion

                    uniquify_instances u_c1 -prefix uq_
                    replace_instances u_nonscan_ff -new_cell GEN_SDFF
                    create_connections u_nonscan_ff/SE se
                    create_connections u_nonscan_ff/SI y1
                    intercept_connection u_nonscan_ff/D -cell GEN_BUF -instance u_eco_buf -net n_eco_d
                    rename_instance u_and u_and_renamed
                    """
                )
                verilog_text = sh.netlist_editor.render_verilog(output_file=str(out_vg))
                self.assertTrue(out_vg.is_file())
                self.assertIn("GEN_SDFF u_nonscan_ff", verilog_text)
                self.assertIn("GEN_BUF u_eco_buf", verilog_text)
                self.assertIn("GEN_AND2 u_and_renamed", verilog_text)
                self.assertIn("module uq_child_unit", verilog_text)
                self.assertIn("n_eco_d", verilog_text)

                # Re-elaborate emitted Verilog cleanly into a fresh ElaborationManager
                reg = CellLibraryRegistry()
                load_generic_stdcell_library(reg)
                elab2 = DesignElaborationManager(cell_registry=reg)
                elab2.read_verilog([str(out_vg)], format_name="v")
                reparsed = elab2.set_current_design("edit_top")
                re_top = reparsed.get_top_module()
                self.assertEqual(re_top.instances["u_nonscan_ff"].cell_or_module, "GEN_SDFF")
                self.assertIn("u_eco_buf", re_top.instances)
                self.assertIn("u_and_renamed", re_top.instances)


if __name__ == "__main__":
    unittest.main()
