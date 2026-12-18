"""Phase 16 / Milestone M020 verification tests.

Tests Pass-1 Verilog/SV elaboration: parameter & localparam evaluation,
positional/named ``#(...)`` and hierarchical ``defparam`` overrides,
``generate for`` / ``generate if`` / ``generate case`` unrolling, arrayed
instantiations, ``set_logical_design_libraries`` search, ``-y``/``+libext+``
lazy loading, ``-interface_only`` and ``add_black_boxes`` handling,
and ``report_current_design``, ``report_modules``, ``report_black_boxes``,
and ``report_design_sources``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRange,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignElaborationManager,
    DesignIR,
    ElaborationOptions,
    elaborate_verilog_design,
    load_generic_stdcell_library,
)
from agent_mama.errors import ElaborationError


class TestPhase16Elaborator(unittest.TestCase):
    """Milestone M020 Pass-1 elaboration test suite."""

    def test_parameter_overrides_localparam_defparam_and_specialization_determinism(self) -> None:
        rtl = """
        `timescale 1ns/1ps
        module leaf #(
            parameter WIDTH = 8,
            parameter DEPTH = 16
        ) (
            input  logic [WIDTH-1:0] din,
            output logic [$clog2(DEPTH)-1:0] addr,
            output logic [WIDTH-1:0] dout
        );
            localparam AW = $clog2(DEPTH);
            wire [WIDTH-1:0] stage;
            assign stage = din;
            assign dout = stage;
            assign addr = {AW{1'b0}};
        endmodule

        module mid #(parameter W = 4) (
            input  logic [W-1:0] x,
            output logic [W-1:0] y
        );
            leaf #(W, 8) u_pos (.din(x), .addr(), .dout(y));
        endmodule

        module top #(parameter TOP_W = 12) (
            input  logic [TOP_W-1:0] in_bus,
            output logic [TOP_W-1:0] out_a,
            output logic [3:0]       out_b
        );
            defparam u_named.DEPTH = 32;
            defparam u_mid.u_pos.DEPTH = 64;

            leaf #(.WIDTH(TOP_W)) u_named (.din(in_bus), .addr(), .dout(out_a));
            mid #(4)              u_mid   (.x(in_bus[3:0]), .y(out_b));
        endmodule
        """
        res1 = elaborate_verilog_design(rtl, "top", parameters={"TOP_W": 12})
        res2 = elaborate_verilog_design(rtl, "top", parameters={"TOP_W": 12})
        self.assertEqual(res1.design_ir.to_dict(), res2.design_ir.to_dict())

        ir = res1.design_ir
        self.assertEqual(ir.timescale, "1ns/1ps")
        self.assertEqual(ir.top_module, "top")

        # Named override + defparam specialization: WIDTH=12, DEPTH=32, AW=5
        top_mod = ir.get_top_module()
        self.assertEqual(top_mod.ports["in_bus"].bit_range, BitRange(11, 0))
        u_named_mod_name = top_mod.instances["u_named"].cell_or_module
        u_named_mod = ir.modules[u_named_mod_name]
        self.assertEqual(u_named_mod.parameters["WIDTH"].value, 12)
        self.assertEqual(u_named_mod.parameters["DEPTH"].value, 32)
        self.assertEqual(u_named_mod.parameters["AW"].value, 5)
        self.assertEqual(u_named_mod.ports["din"].bit_range, BitRange(11, 0))
        self.assertEqual(u_named_mod.ports["addr"].bit_range, BitRange(4, 0))
        self.assertEqual(u_named_mod.nets["stage"].bit_range, BitRange(11, 0))

        # Positional override + hierarchical defparam u_mid.u_pos.DEPTH=64: WIDTH=4, DEPTH=64, AW=6
        u_mid_mod = ir.modules[top_mod.instances["u_mid"].cell_or_module]
        u_pos_mod = ir.modules[u_mid_mod.instances["u_pos"].cell_or_module]
        self.assertNotEqual(u_pos_mod.name, u_named_mod.name)
        self.assertEqual(u_pos_mod.parameters["WIDTH"].value, 4)
        self.assertEqual(u_pos_mod.parameters["DEPTH"].value, 64)
        self.assertEqual(u_pos_mod.parameters["AW"].value, 6)

        # JSON round-trip stays intact
        roundtripped = DesignIR.from_json(ir.to_json())
        self.assertEqual(roundtripped.to_dict(), ir.to_dict())

    def test_generate_for_if_case_and_arrayed_instantiations(self) -> None:
        rtl = """
        module bit_slice #(parameter MODE = 0, parameter ID = 0) (
            input  logic d,
            output logic q
        );
            assign q = d;
        endmodule

        module arr_cell (
            input  logic a,
            output logic y
        );
            assign y = ~a;
        endmodule

        module gen_top #(
            parameter N = 4,
            parameter SEL = 1,
            parameter EN_INV = 1
        ) (
            input  logic [N-1:0] din,
            output logic [N-1:0] dout,
            output logic [N-1:0] inv_out
        );
            genvar i;
            generate
                for (i = 0; i < N; i = i + 1) begin : g_lane
                    wire local_tap;
                    if (i % 2 == 0) begin : g_even
                        bit_slice #(.MODE(SEL), .ID(i)) u_even (.d(din[i]), .q(local_tap));
                    end else begin : g_odd
                        bit_slice #(.MODE(SEL + 1), .ID(i)) u_odd (.d(din[i]), .q(local_tap));
                    end
                    case (SEL)
                        0: assign dout[i] = local_tap;
                        default: assign dout[i] = local_tap;
                    endcase
                end
            endgenerate

            if (EN_INV) begin : g_inv
                arr_cell u_arr [N-1:0] (.a(din), .y(inv_out));
            end
        endmodule
        """
        res = elaborate_verilog_design(rtl, "gen_top")
        top = res.design_ir.get_top_module()

        # Verify scoped nets inside generate-for iterations
        for idx in range(4):
            self.assertIn(f"g_lane[{idx}].local_tap", top.nets)
        self.assertIn("g_lane[0].g_even.u_even", top.instances)
        self.assertIn("g_lane[1].g_odd.u_odd", top.instances)
        self.assertIn("g_lane[2].g_even.u_even", top.instances)
        self.assertIn("g_lane[3].g_odd.u_odd", top.instances)

        # Verify genvar constant ID substitution propagated into specialization
        inst0_mod = res.design_ir.modules[top.instances["g_lane[0].g_even.u_even"].cell_or_module]
        inst3_mod = res.design_ir.modules[top.instances["g_lane[3].g_odd.u_odd"].cell_or_module]
        self.assertEqual(inst0_mod.parameters["ID"].value, 0)
        self.assertEqual(inst0_mod.parameters["MODE"].value, 1)
        self.assertEqual(inst3_mod.parameters["ID"].value, 3)
        self.assertEqual(inst3_mod.parameters["MODE"].value, 2)

        # Verify arrayed instantiation inside generate-if
        for idx in range(4):
            self.assertIn(f"g_inv.u_arr[{idx}]", top.instances)

        # Verify unrolled continuous assigns bound i -> 0..3 and local_tap -> scoped net
        artifact = res.unrolled_modules["gen_top"]
        self.assertEqual(len(artifact.assigns), 4)

    def test_logical_libraries_lazy_search_blackboxes_stdcells_and_reports(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_dir = root / "lib_blocks"
            lib_dir.mkdir()
            inc_dir = root / "inc"
            inc_dir.mkdir()
            (inc_dir / "defs.vh").write_text("`define BUS_W 8\n", encoding="utf-8")

            # Lazy -y module file
            (lib_dir / "helper_blk.sv").write_text(
                """
                module helper_blk (input logic a, output logic y);
                    GEN_INV u_inv (.A(a), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )

            mgr = DesignElaborationManager(cell_registry=reg)
            mgr.set_design_include_directories([inc_dir])
            mgr.set_design_macros({"USE_FAST": "1"})
            mgr.set_logical_design_libraries(["override_lib", "work"])

            # Load interface-only PLL and base module into "work"
            mgr.read_verilog(
                text="""
                module pll_macro (input logic refclk, output logic clk_out);
                endmodule
                """,
                library="work",
                source_name="pll_if.v",
                interface_only=True,
            )
            mgr.read_verilog(
                text="""
                `include "defs.vh"
                module custom_blk (input logic [`BUS_W-1:0] d, output logic [`BUS_W-1:0] q);
                    assign q = ~d;
                endmodule
                """,
                library="work",
                source_name="custom_base.v",
            )
            # Override custom_blk in higher-priority library "override_lib"
            mgr.read_verilog(
                text="""
                module custom_blk (input logic [7:0] d, output logic [7:0] q);
                    assign q = d;
                endmodule
                """,
                library="override_lib",
                source_name="custom_ovrd.v",
            )

            mgr.set_design_sources(
                library_dirs=[lib_dir],
                library_extensions=[".sv", ".v"],
                library="work",
            )

            # Register explicit black box on mem_sram + also instantiate an unresolved macro 'ext_ip'
            mgr.add_black_boxes(["mem_sram"])
            mgr.read_verilog(
                text="""
                module mem_sram (input logic ck, input logic [7:0] addr, output logic [7:0] rdata);
                    // internal behavioral model ignored when black-boxed
                    always @(posedge ck) rdata <= addr;
                endmodule

                module soc_top (
                    input  logic       clk,
                    input  logic [7:0] din,
                    output logic [7:0] dout,
                    output logic       hlp_y,
                    output logic [7:0] ext_q
                );
                    wire clk_pll;
                    wire [7:0] mem_q;
                    pll_macro  u_pll  (.refclk(clk), .clk_out(clk_pll));
                    mem_sram   u_sram (.ck(clk_pll), .addr(din), .rdata(mem_q));
                    helper_blk u_hlp  (.a(din[0]), .y(hlp_y));
                    custom_blk u_cust (.d(mem_q), .q(dout));
                    ext_ip     u_ext  (.IN0(din[0]), .OUT0(ext_q[0]));
                endmodule
                """,
                library="work",
                source_name="soc_top.sv",
            )

            ir = mgr.set_current_design("soc_top")
            top = ir.get_top_module()

            # Check logical library override resolved custom_blk from override_lib
            res = mgr.last_elaboration()
            assert res is not None
            self.assertEqual(res.module_libraries["custom_blk"], "override_lib")

            # Check lazy -y resolution of helper_blk & stdcell leaf GEN_INV
            self.assertIn("helper_blk", ir.modules)
            self.assertTrue(ir.modules["helper_blk"].instances["u_inv"].is_leaf_cell)
            self.assertEqual(ir.modules["helper_blk"].instances["u_inv"].cell_or_module, "GEN_INV")

            # Check 3 black boxes: interface_only (pll_macro), explicit (mem_sram), unresolved (ext_ip)
            bb_reasons = {bb.module_name: bb.reason for bb in res.black_boxes}
            self.assertEqual(
                bb_reasons,
                {
                    "ext_ip": "unresolved",
                    "mem_sram": "explicit",
                    "pll_macro": "interface_only",
                },
            )
            self.assertTrue(ir.modules["mem_sram"].is_blackbox)
            self.assertEqual(ir.modules["mem_sram"].abstraction, DesignAbstraction.BLACKBOX)
            self.assertEqual(len(ir.modules["mem_sram"].instances), 0)

            # Check delete_black_boxes works cleanly
            remaining = mgr.delete_black_boxes(["mem_sram"])
            self.assertEqual(remaining, ())

            # Verify all 4 Milestone M020 reports
            rcd = mgr.report_current_design()
            self.assertIn("soc_top", rcd)
            self.assertIn("override_lib, work", rcd)

            rmod = mgr.report_modules()
            self.assertIn("helper_blk", rmod)
            self.assertIn("custom_blk", rmod)
            self.assertIn("blackbox", rmod)

            rbb = mgr.report_black_boxes()
            self.assertIn("pll_macro", rbb)
            self.assertIn("mem_sram", rbb)
            self.assertIn("ext_ip", rbb)

            rsrc = mgr.report_design_sources()
            self.assertIn("soc_top.sv", rsrc)
            self.assertIn("override_lib", rsrc)
            self.assertIn("USE_FAST=1", rsrc)

    def test_elaboration_error_cases(self) -> None:
        # Recursive instantiation cycle
        cyc_rtl = """
        module a (input wire x, output wire y);
            b u_b (.x(x), .y(y));
        endmodule
        module b (input wire x, output wire y);
            a u_a (.x(x), .y(y));
        endmodule
        """
        with self.assertRaises(ElaborationError) as ctx_cyc:
            elaborate_verilog_design(cyc_rtl, "a")
        self.assertEqual(ctx_cyc.exception.code, "ELAB-301")

        # Cannot override localparam
        lp_rtl = """
        module sub #(parameter P = 4) (input wire a, output wire y);
            localparam L = P * 2;
            assign y = a;
        endmodule
        module top (input wire a, output wire y);
            sub #(.L(8)) u_s (.a(a), .y(y));
        endmodule
        """
        with self.assertRaises(ElaborationError) as ctx_lp:
            elaborate_verilog_design(lp_rtl, "top")
        self.assertEqual(ctx_lp.exception.code, "ELAB-102")

        # Strict unresolved blackbox disabled raises ELAB-201
        mgr = DesignElaborationManager(
            options=ElaborationOptions(allow_unresolved_blackboxes=False)
        )
        mgr.read_verilog(
            text="module top (input wire a, output wire y); missing u0 (.a(a), .y(y)); endmodule"
        )
        with self.assertRaises(ElaborationError) as ctx_unres:
            mgr.set_current_design("top")
        self.assertEqual(ctx_unres.exception.code, "ELAB-201")


if __name__ == "__main__":
    unittest.main()
