"""Phase 17 / Milestone M021 verification tests.

Tests Pass-2 elaboration: exact vector net/port bit-blasting, ascending and
descending bus slicing (``[hi:lo]``, ``+:``, ``-:``), nested concatenations &
replications, per-bit ``0``/``1``/``x``/``z`` constant detection, arrayed
instance slice splitting, multi-driven & undriven net detection, hierarchical
RTL-vs-Gate classification, ``set_design_level``, and ``-no_rtl`` /
``-no_limited_rtl`` diagnostics.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignElaborationManager,
    ElaborationOptions,
    elaborate_verilog_design,
    load_generic_stdcell_library,
    parse_verilog_literal_bits,
)
from agent_mama.errors import ElaborationError


class TestPhase17Pass2Elaborator(unittest.TestCase):
    """Milestone M021 Pass-2 elaboration test suite."""

    def test_bit_blasting_part_selects_concat_constants_and_arrayed_slicing(self) -> None:
        # Direct literal bit expansion checks including mixed 4'b10xz and SV fill '1
        self.assertEqual(parse_verilog_literal_bits("4'b10xz"), ("1", "0", "x", "z"))
        self.assertEqual(parse_verilog_literal_bits("8'hA_z"), ("1", "0", "1", "0", "z", "z", "z", "z"))
        self.assertEqual(parse_verilog_literal_bits("'1", target_width=3), ("1", "1", "1"))

        rtl = """
        module slice_leaf (input wire a, output wire y);
            and g0 (y, a, 1'b1);
        endmodule

        module bus_consumer (
            input  wire [3:0] d_desc,
            input  wire [0:3] d_asc,
            input  wire [3:0] const_in,
            output wire [3:0] q_out
        );
            assign q_out = d_desc;
        endmodule

        module top_slice (
            input  wire [7:0] bus_d,
            input  wire [0:7] bus_a,
            input  wire [1:0] rep_sig,
            output wire [3:0] q_res,
            output wire [3:0] arr_out
        );
            wire [3:0] tied_bus;
            supply0 gnd;
            assign tied_bus = {rep_sig[1], {1{1'bx}}, 2'b0z};

            // Indexed -: and +: slices across descending and ascending vectors
            bus_consumer u_bc (
                .d_desc(bus_d[7 -: 4]),
                .d_asc(bus_a[2 +: 4]),
                .const_in(4'b10xz),
                .q_out(q_res)
            );

            // Arrayed instance: 4 elements each receive 1 bit from 4-bit bus
            slice_leaf u_arr [3:0] (
                .a(bus_d[3:0]),
                .y(arr_out)
            );
        endmodule
        """
        res = elaborate_verilog_design(rtl, "top_slice")
        top = res.design_ir.get_top_module()

        u_bc = top.instances["u_bc"]
        self.assertEqual(
            u_bc.connections["d_desc"],
            (
                BitRef("bus_d", 7),
                BitRef("bus_d", 6),
                BitRef("bus_d", 5),
                BitRef("bus_d", 4),
            ),
        )
        self.assertEqual(
            u_bc.connections["d_asc"],
            (
                BitRef("bus_a", 2),
                BitRef("bus_a", 3),
                BitRef("bus_a", 4),
                BitRef("bus_a", 5),
            ),
        )
        self.assertEqual(
            u_bc.connections["const_in"],
            (
                BitRef(const_val="1"),
                BitRef(const_val="0"),
                BitRef(const_val="x"),
                BitRef(const_val="z"),
            ),
        )

        # Arrayed instance slice distribution: u_arr[3] -> bus_d[3], ..., u_arr[0] -> bus_d[0]
        for idx in range(4):
            self.assertEqual(top.instances[f"u_arr[{idx}]"].connections["a"], (BitRef("bus_d", idx),))
            self.assertEqual(top.instances[f"u_arr[{idx}]"].connections["y"], (BitRef("arr_out", idx),))

        # Check connectivity graph & constant detection
        graph = res.connectivity["top_slice"]
        self.assertEqual(graph.constant_bits["gnd"], "0")
        self.assertEqual(graph.constant_bits["tied_bus[2]"], "X")
        self.assertEqual(graph.constant_bits["tied_bus[1]"], "0")
        self.assertEqual(graph.constant_bits["tied_bus[0]"], "Z")
        self.assertEqual(graph.get_bit_drivers("arr_out", 2), ("INST:u_arr[2].y",))
        self.assertEqual(graph.get_bit_loads("bus_d", 3), ("INST:u_arr[3].a",))

    def test_multi_driver_undriven_const_propagation_and_width_mismatch(self) -> None:
        rtl = """
        module sub_drv (input wire din, output wire dout);
            assign dout = din;
        endmodule

        module lint_top (
            input  wire a,
            input  wire [2:0] narrow,
            output wire floating_out,
            output wire propagated_zero
        );
            wire clash;
            wire dangling_load;
            wire tie_mid;
            wire [4:0] wide_net;

            supply0 vss;
            assign tie_mid = vss;
            assign propagated_zero = tie_mid;

            // Multi-driver conflict: two separate sources driving 'clash'
            sub_drv u0 (.din(a), .dout(clash));
            sub_drv u1 (.din(a), .dout(clash));

            // Undriven net driving a load, plus width mismatch (3 bits into 4 bits)
            and g_load (floating_out, dangling_load, wide_net[0]);
            assign wide_net[3:0] = narrow;
        endmodule
        """
        res = elaborate_verilog_design(rtl, "lint_top")
        graph = res.connectivity["lint_top"]

        # Transitive constant propagation vss -> tie_mid -> propagated_zero
        self.assertEqual(graph.constant_bits["tie_mid"], "0")
        self.assertEqual(graph.constant_bits["propagated_zero"], "0")

        # Multi-driver detected on 'clash'
        self.assertIn("clash", graph.multi_driven_bits())

        # Undriven detected on 'dangling_load'
        self.assertIn("dangling_load", graph.undriven_bits())

        # Width mismatch recorded cleanly for assign wide_net[3:0] = narrow (4 vs 3)
        kinds = {d.kind for d in graph.diagnostics}
        self.assertIn("width_mismatch", kinds)

        # Single always block with if/else branches must NOT trigger false multi_driver
        rtl_mux = """
        module proc_mux (input logic sel, input logic d0, input logic d1, output logic y);
            always_comb begin
                if (sel) y = d0;
                else     y = d1;
            end
        endmodule
        """
        res_mux = elaborate_verilog_design(rtl_mux, "proc_mux")
        self.assertEqual(res_mux.connectivity["proc_mux"].multi_driven_bits(), ())

    def test_rtl_vs_gate_classification_and_no_rtl_policies(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)

        mixed_rtl = """
        module gate_child (input wire a, input wire b, output wire y);
            wire mid;
            GEN_AND2 u_and (.A(a), .B(b), .Y(mid));
            // Pure structural wire alias keeps module Gate-Level
            assign y = mid;
        endmodule

        module rtl_child (input wire clk, input wire d, output reg q);
            always @(posedge clk) begin
                q <= d;
            end
        endmodule

        module bb_macro (input wire x, output wire z);
        endmodule

        module chip_mixed (
            input  wire clk,
            input  wire a,
            input  wire b,
            output wire yg,
            output wire yr,
            output wire yb
        );
            gate_child u_g  (.a(a), .b(b), .y(yg));
            rtl_child  u_r  (.clk(clk), .d(a), .q(yr));
            bb_macro   u_bb (.x(b), .z(yb));
        endmodule
        """
        res = elaborate_verilog_design(
            mixed_rtl,
            "chip_mixed",
            cell_registry=reg,
            black_boxes=["bb_macro"],
        )
        mods = res.design_ir.modules
        self.assertEqual(mods["gate_child"].abstraction, DesignAbstraction.GATE)
        self.assertEqual(mods["rtl_child"].abstraction, DesignAbstraction.RTL)
        self.assertEqual(mods["bb_macro"].abstraction, DesignAbstraction.BLACKBOX)
        self.assertEqual(mods["chip_mixed"].abstraction, DesignAbstraction.MIXED)

        # -no_rtl warning mode produces ELAB-212 / rtl_disallowed warning without aborting
        mgr_warn = DesignElaborationManager(
            cell_registry=reg,
            options=ElaborationOptions(design_level_mode="no_rtl", no_limited_rtl=False, strict_no_rtl=False),
        )
        mgr_warn.add_black_boxes(["bb_macro"])
        mgr_warn.read_verilog(text=mixed_rtl)
        mgr_warn.set_current_design("chip_mixed")
        warn_res = mgr_warn.last_elaboration()
        assert warn_res is not None
        self.assertTrue(any("ELAB-212" in msg for msg in warn_res.diagnostics))
        self.assertTrue(any(d.kind == "rtl_disallowed" for d in warn_res.lint_diagnostics))
        self.assertIn("RTL_DISALLOWED", mgr_warn.report_connectivity_lint())
        self.assertIn("Pass-2", mgr_warn.report_current_design())

        # Strict -no_rtl / -no_limited_rtl raises ELAB-212 on RTL constructs
        mgr_strict = DesignElaborationManager(
            cell_registry=reg,
            options=ElaborationOptions(design_level_mode="no_rtl", no_limited_rtl=True, strict_no_rtl=True),
        )
        mgr_strict.add_black_boxes(["bb_macro"])
        mgr_strict.read_verilog(text=mixed_rtl)
        with self.assertRaises(ElaborationError) as ctx_nortl:
            mgr_strict.set_current_design("chip_mixed")
        self.assertEqual(ctx_nortl.exception.code, "ELAB-212")

        # Manual set_design_level override works cleanly
        mgr_ovrd = DesignElaborationManager(cell_registry=reg)
        mgr_ovrd.read_verilog(text=mixed_rtl)
        mgr_ovrd.add_black_boxes(["bb_macro"])
        mgr_ovrd.set_design_level("gate", module="rtl_child")
        ir_ovrd = mgr_ovrd.set_current_design("chip_mixed")
        self.assertEqual(ir_ovrd.modules["rtl_child"].abstraction, DesignAbstraction.GATE)
        self.assertEqual(ir_ovrd.modules["chip_mixed"].abstraction, DesignAbstraction.GATE)


if __name__ == "__main__":
    unittest.main()
