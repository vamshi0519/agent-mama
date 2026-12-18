"""Phase 24 / Milestone M030 verification tests.

Verifies Tessent first-class design object collections, handle lifecycle,
boolean attribute filter equations, hierarchy/connectivity/scan getters, and
collection manipulation commands inside ``TessentShellRuntime``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import GENERIC_LIBERTY_TEXT, ScanChain, ScanMode
from agent_mama.errors import TessentCommandError, TessentModeError
from agent_mama.shell import (
    DesignObject,
    ObjectKind,
    TessentShellRuntime,
    evaluate_filter_expr,
    parse_filter_expr,
)


_HIER_GATE_VERILOG = """
module sub_block (
    input  logic clk,
    input  logic rst_n,
    input  logic d_in,
    input  logic se,
    input  logic si,
    output logic q_scan,
    output logic q_latch
);
    wire n_buf;
    wire n_inv;

    GEN_AND2 u_and (.A(d_in), .B(d_in), .Y(n_buf));
    GEN_INV  u_inv (.A(n_buf), .Y(n_inv));
    GEN_SDFF u_scan_ff (.CK(clk), .D(n_inv), .SE(se), .SI(si), .Q(q_scan));
    GEN_DLAT u_nonscan_lat (.G(clk), .D(d_in), .Q(q_latch));
endmodule

module bb_macro (
    input  logic a,
    output logic z
);
endmodule

module chip_top (
    input  logic       clk,
    input  logic       rst_n,
    input  logic [3:0] data_bus,
    input  logic       scan_en,
    input  logic       scan_in,
    output logic       q_out,
    output logic       lat_out,
    output logic       dont_touch_q,
    output logic       bb_out
);
    wire w_and;
    wire w_comb_out;

    GEN_AND2 u_top_and (.A(data_bus[0]), .B(data_bus[1]), .Y(w_and));
    GEN_INV  u_top_inv (.A(w_and), .Y(w_comb_out));

    GEN_DFF  u_dt_ff (.CK(clk), .D(w_comb_out), .Q(dont_touch_q));

    sub_block u_sub (
        .clk(clk),
        .rst_n(rst_n),
        .d_in(w_comb_out),
        .se(scan_en),
        .si(scan_in),
        .q_scan(q_out),
        .q_latch(lat_out)
    );

    bb_macro u_bb (.a(data_bus[2]), .z(bb_out));
endmodule
"""


class TestPhase24Collections(unittest.TestCase):
    """Milestone M030 collection and attribute query engine test suite."""

    def test_filter_expression_parser_and_boolean_algebra(self) -> None:
        obj = DesignObject(
            kind=ObjectKind.SCAN_ELEMENT,
            full_name="u_sub/u_ff0",
            name="u_ff0",
            builtin_attrs={
                "is_non_scannable": True,
                "cell_name": "DFFRX2",
                "chain_position": 7,
                "clock_domain": "clk_sys",
            },
        )

        self.assertTrue(evaluate_filter_expr("is_non_scannable==true", obj))
        self.assertFalse(evaluate_filter_expr("is_non_scannable!=true", obj))
        self.assertTrue(evaluate_filter_expr("!is_non_scannable == false", obj))
        self.assertTrue(evaluate_filter_expr("!(is_non_scannable==false)", obj))
        self.assertTrue(evaluate_filter_expr("cell_name=~DFF* && chain_position>=7", obj))
        self.assertTrue(evaluate_filter_expr("cell_name!~SDFF* && chain_position<10", obj))
        self.assertTrue(evaluate_filter_expr("clock_domain==clk_other || chain_position==7", obj))
        self.assertTrue(evaluate_filter_expr("defined(clock_domain) && undefined(missing_attr)", obj))

        # Regex and nocase modes
        self.assertTrue(evaluate_filter_expr("cell_name=~^dffr.*", obj, use_regex=True, nocase=True))
        self.assertFalse(evaluate_filter_expr("cell_name=~^dffr.*", obj, use_regex=True, nocase=False))

        # Malformed filter expressions cleanly raise CMD-013
        with self.assertRaises(TessentCommandError) as err1:
            parse_filter_expr("(is_non_scannable==true")
        self.assertEqual(err1.exception.code, "CMD-013")

        with self.assertRaises(TessentCommandError) as err2:
            parse_filter_expr("cell_name==")
        self.assertEqual(err2.exception.code, "CMD-013")

    def test_design_getters_and_connectivity_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_path = root / "std.lib"
            lib_path.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_path = root / "chip_top.sv"
            rtl_path.write_text(_HIER_GATE_VERILOG, encoding="utf-8")

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_path.as_posix()}"
                    add_black_boxes bb_macro
                    read_verilog "{rtl_path.as_posix()}" -format sv
                    set_current_design chip_top
                    """
                )

                # Modules getter + filter
                mods_all = sh.eval("get_name_list [get_modules]")
                self.assertIn("chip_top", mods_all)
                self.assertIn("sub_block", mods_all)
                bb_mods = sh.eval("get_name_list [get_modules -filter is_blackbox==true]")
                self.assertEqual(bb_mods, "bb_macro")

                # Ports getter + bus/direction filtering
                in_ports = sh.eval("get_name_list [get_ports -filter {direction==input && is_bus==true}]")
                self.assertEqual(in_ports, "data_bus")
                self.assertEqual(sh.eval("sizeof_collection [get_ports]"), "9")

                # Hierarchical vs top instances
                top_cnt = int(sh.eval("sizeof_collection [get_instances]"))
                hier_cnt = int(sh.eval("sizeof_collection [get_instances -hierarchical]"))
                self.assertEqual(top_cnt, 5)
                self.assertGreater(hier_cnt, top_cnt)

                # Library cells vs design instances via get_cells
                lib_seqs = sh.eval("get_name_list [get_cells -library * -filter is_sequential==true]")
                self.assertIn("GEN_SDFF", lib_seqs)

                # Pins & -of_objects chaining
                dt_pins = sh.eval("get_name_list [get_pins -of_objects [get_instances u_dt_ff]]")
                self.assertIn("u_dt_ff/CK", dt_pins)
                self.assertIn("u_dt_ff/Q", dt_pins)
                self.assertEqual(sh.eval("get_name_list [get_instances -of_objects [get_pins u_dt_ff/Q]]"), "u_dt_ff")

                # Nets getter (hierarchical + load_count)
                sub_nets = sh.eval("get_name_list [get_nets -hierarchical u_sub/*]")
                self.assertIn("u_sub/n_buf", sub_nets)

                # Fanin / Fanout cone traversal with -only_cells and -stop_at_sequential
                fanin_cells = sh.eval("get_name_list [get_fanins -to u_dt_ff/D -only_cells]")
                self.assertIn("u_top_inv", fanin_cells)
                self.assertIn("u_top_and", fanin_cells)

                fanout_cells = sh.eval(
                    "get_name_list [get_fanouts -from u_top_and/Y -only_cells -stop_at_sequential]"
                )
                self.assertIn("u_top_inv", fanout_cells)
                self.assertIn("u_dt_ff", fanout_cells)

                # Clock inference + gate pins (gate_pins valid in ANALYSIS/INSERTION)
                clocks = sh.eval("get_name_list [get_clocks]")
                self.assertEqual(clocks, "clk")
                sh.eval("set_system_mode analysis")
                self.assertGreater(int(sh.eval("sizeof_collection [get_gate_pins]")), 4)

    def test_collection_manipulation_and_foreach_in_collection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_path = root / "std.lib"
            lib_path.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_path = root / "chip_top.sv"
            rtl_path.write_text(_HIER_GATE_VERILOG, encoding="utf-8")

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_path.as_posix()}"
                    add_black_boxes bb_macro
                    read_verilog "{rtl_path.as_posix()}" -format sv
                    set_current_design chip_top
                    """
                )

                out = sh.eval(
                    """
                    set c_in  [get_ports -filter direction==input]
                    set c_out [get_ports -filter direction==output]
                    set c_all [add_to_collection $c_in $c_out]
                    set c_dup [add_to_collection $c_all $c_in -unique]
                    set eq_set [compare_collections $c_all $c_dup]
                    set c_sub [remove_from_collection $c_all $c_out]
                    set eq_in  [compare_collections $c_sub $c_in]
                    set c_sorted [sort_collection $c_out name]
                    set c_desc   [sort_collection -descending $c_out name]
                    set first_name [get_single_name [index_collection $c_sorted 0]]
                    set last_name  [get_single_name [index_collection $c_sorted -1]]
                    set rng_names  [get_name_list [range_collection $c_sorted 0 1]]
                    set c_copy [copy_collection $c_sorted]
                    set is_c   [is_collection $c_copy]

                    set collected {}
                    foreach_in_collection p $c_sorted {
                        set nm [get_single_name $p]
                        if {$nm eq "q_out"} {
                            continue
                        }
                        lappend collected $nm
                        if {[llength $collected] >= 2} {
                            break
                        }
                    }
                    list $eq_set $eq_in $first_name $last_name [llength $rng_names] $is_c [join $collected ,]
                    """
                )
                self.assertIn("0 0 bb_out q_out 2 1", out)
                # 'q_out' was skipped via continue, and loop stopped after 2 via break
                self.assertTrue(out.endswith("bb_out,dont_touch_q"))

                with self.assertRaises(TessentCommandError) as err:
                    sh.eval("get_single_name [get_ports]")
                self.assertEqual(err.exception.code, "CMD-014")

    def test_m030_complex_tessent_introspection_queries_via_tcl(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_path = root / "std.lib"
            lib_path.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_path = root / "chip_top.sv"
            rtl_path.write_text(_HIER_GATE_VERILOG, encoding="utf-8")

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_path.as_posix()}"
                    add_black_boxes bb_macro
                    read_verilog "{rtl_path.as_posix()}" -format sv
                    set_current_design chip_top
                    """
                )

                # Mark u_dt_ff as dont_touch and attach DFT signal metadata
                top_mod = sh.session.design.get_top_module()
                top_mod.instances["u_dt_ff"].dont_touch = True
                sh.session.scan_modes["edt_mode"] = ScanMode(
                    name="edt_mode",
                    mode_enable={"edt_en": "1"},
                    chains=[
                        ScanChain(
                            name="chain0",
                            scan_in="scan_in",
                            scan_out="q_out",
                            scan_enable="scan_en",
                        )
                    ],
                )

                # Mode guardrail check: get_scan_elements requires ANALYSIS or INSERTION
                with self.assertRaises(TessentModeError) as m_err:
                    sh.eval("get_scan_elements")
                self.assertEqual(m_err.exception.code, "MODE-001")

                # Enter ANALYSIS mode and run Milestone M030 introspection queries
                sh.eval("set_system_mode analysis")
                non_scan = sh.eval(
                    "get_name_list [sort_collection [get_scan_elements -filter is_non_scannable==true] full_name]"
                )
                # Both u_dt_ff (dont_touch) and u_sub/u_nonscan_lat (DLATRX1 latch) are non-scannable
                self.assertIn("u_dt_ff", non_scan)
                self.assertIn("u_sub/u_nonscan_lat", non_scan)

                # Scannable FF (SDFFQX1) excluded from non-scannable query, present in scannable query
                self.assertNotIn("u_sub/u_scan_ff", non_scan)
                scannable = sh.eval(
                    "get_name_list [get_scan_elements -filter {is_non_scannable==false && scan_role==scan}]"
                )
                self.assertIn("u_sub/u_scan_ff", scannable)

                # Minimum typing abbreviations on collection & query commands
                abbr_cnt = sh.eval("sizeof_co [get_scan_el -f non_scan_class==latch]")
                self.assertEqual(abbr_cnt, "1")

                # DFT control signal introspection
                dft_sigs = sh.eval("get_name_list [get_dft_signal]")
                self.assertIn("scan_en", dft_sigs)
                self.assertIn("edt_en", dft_sigs)


if __name__ == "__main__":
    unittest.main()
