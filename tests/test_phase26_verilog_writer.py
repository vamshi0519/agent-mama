"""Phase 26 / Milestone M032 verification tests.

Verifies the hierarchical Verilog netlist decompiler (``write_design``):
- Parameterized modules/instances, escaped identifiers, signed buses, supply nets,
  concatenations, constants, and custom banners.
- All ``write_design`` modes/destinations: ``-output_file``, ``-output_directory``,
  ``-original_location``, ``-interface``, ``-created``, ``-modified``,
  ``-modules -hierarchical``, ``-exclude_modules``, ``-graybox``, ``-tsdb``,
  ``-banner``, and ``-replace`` overwrite guards.
- Lossless round-trip re-elaboration through Phases 14–17 (``Milestone M032``)
  plus synthesis simulation parity confirming zero semantic drift.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRange,
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignElaborationManager,
    DesignIR,
    GENERIC_LIBERTY_TEXT,
    Instance,
    ModuleDef,
    Net,
    ParameterDef,
    PinDirection,
    Port,
    WriteDesignOptions,
    decompile_design,
    load_generic_stdcell_library,
    parse_verilog_sources,
    preprocess_verilog_files,
    simulate_generic_cycles,
    synthesize_rtl_design,
)
from agent_mama.errors import SourceSpan, TessentCommandError
from agent_mama.shell import TessentShellRuntime


class TestPhase26VerilogWriter(unittest.TestCase):
    """Milestone M032 write_design Verilog decompiler test suite."""

    def test_verilog_formatting_escaped_ids_params_buses_and_banner(self) -> None:
        # Build IR featuring parameters, signed vectors, supply nets, concatenations, and escaped IDs
        sub = ModuleDef(
            name="param_leaf",
            abstraction=DesignAbstraction.GATE,
            parameters={"INV_POL": ParameterDef(name="INV_POL", value=1, param_type="integer")},
            ports={
                "in_a": Port(name="in_a", direction=PinDirection.INPUT),
                "out_y": Port(name="out_y", direction=PinDirection.OUTPUT),
            },
            nets={"in_a": Net(name="in_a"), "out_y": Net(name="out_y")},
            instances={
                "u_inv": Instance(
                    name="u_inv",
                    cell_or_module="GEN_INV",
                    connections={"A": (BitRef("in_a"),), "Y": (BitRef("out_y"),)},
                )
            },
        )
        top = ModuleDef(
            name="fmt_top",
            abstraction=DesignAbstraction.GATE,
            parameters={
                "W": ParameterDef(name="W", value=4, param_type="integer"),
                "REV": ParameterDef(name="REV", value="2", is_local=True),
            },
            ports={
                "clk": Port(name="clk", direction=PinDirection.INPUT),
                "din": Port(name="din", direction=PinDirection.INPUT, bit_range=BitRange(3, 0), is_signed=True),
                "dout": Port(name="dout", direction=PinDirection.OUTPUT, bit_range=BitRange(1, 0)),
            },
            nets={
                "clk": Net(name="clk"),
                "din": Net(name="din", bit_range=BitRange(3, 0)),
                "dout": Net(name="dout", bit_range=BitRange(1, 0)),
                "gnd_tie": Net(name="gnd_tie", is_supply0=True),
                "esc/net[0]": Net(name="esc/net[0]"),
            },
            instances={
                "u_sub/0": Instance(
                    name="u_sub/0",
                    cell_or_module="param_leaf",
                    is_leaf_cell=False,
                    parameter_overrides={"INV_POL": 0},
                    connections={
                        "in_a": (BitRef("din", 2),),
                        "out_y": (BitRef("esc/net[0]"),),
                    },
                ),
                "u_tie_and": Instance(
                    name="u_tie_and",
                    cell_or_module="GEN_AND2",
                    connections={
                        "A": (BitRef("esc/net[0]"),),
                        "B": (BitRef(const_val="1"),),
                        "Y": (BitRef("dout", 0),),
                    },
                ),
            },
        )
        ir = DesignIR(
            top_module="fmt_top",
            modules={"param_leaf": sub, "fmt_top": top},
            timescale="1ns/1ps",
        )
        text = decompile_design(
            ir,
            options=WriteDesignOptions(banner="Custom DFT Header\nLine Two"),
        )
        self.assertIn("// Custom DFT Header", text)
        self.assertIn("// Line Two", text)
        self.assertIn("`timescale 1ns/1ps", text)
        self.assertIn("parameter integer W = 4", text)
        self.assertIn("localparam integer REV = 2;", text)
        self.assertIn("input signed [3:0] din", text)
        self.assertIn("supply0 gnd_tie;", text)
        self.assertIn("\\esc/net[0] ", text)
        self.assertIn("\\u_sub/0 ", text)
        self.assertIn("#(.INV_POL(0))", text)
        self.assertIn("1'b1", text)

        # Re-parse the emitted escaped/parameterized Verilog with Phases 14-15 cleanly!
        with tempfile.TemporaryDirectory() as tmpdir:
            vpath = Path(tmpdir) / "fmt_top.vg"
            vpath.write_text(text, encoding="utf-8")
            pp = preprocess_verilog_files([str(vpath)])
            ast = parse_verilog_sources(pp)
            mods = {m.name: m for m in ast.modules}
            self.assertIn("fmt_top", mods)
            self.assertIn("param_leaf", mods)

    def test_write_design_modes_interface_graybox_created_modified_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            src_v = root / "orig_src" / "design_orig.v"
            src_v.parent.mkdir(parents=True, exist_ok=True)
            src_v.write_text(
                """
                module leaf_blk (input clk, input d, input se, input si, output q);
                    wire w_comb;
                    GEN_INV u_leaf_inv (.A(d), .Y(w_comb));
                    GEN_SDFF u_leaf_ff (.CK(clk), .D(w_comb), .SE(se), .SI(si), .Q(q));
                endmodule

                module extra_unused (input a, output z);
                    GEN_BUF u_b (.A(a), .Y(z));
                endmodule

                module top_blk (input clk, input d, input se, input si, output q);
                    wire w_top;
                    GEN_BUF u_top_buf (.A(d), .Y(w_top));
                    leaf_blk u_leaf (.clk(clk), .d(w_top), .se(se), .si(si), .q(q));
                endmodule
                """,
                encoding="utf-8",
            )

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.session.tsdb_dir = root / "tsdb_outdir"
                sh.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{src_v.as_posix()}" -format v
                    set_current_design top_blk
                    set_system_mode analysis
                    set_system_mode insertion
                    create_module created_stub -blackbox
                    create_port spare_p -direction output -module leaf_blk
                    """
                )

                # -interface writes stub modules with no instances
                iface_path = root / "iface.v"
                sh.eval(f'write_design -interface -output_file "{iface_path.as_posix()}"')
                iface_txt = iface_path.read_text(encoding="utf-8")
                self.assertIn("// Interface stub", iface_txt)
                self.assertNotIn("GEN_SDFF", iface_txt)

                # Overwrite guardrail without -replace raises CMD-017
                with self.assertRaises(TessentCommandError) as ov_err:
                    sh.eval(f'write_design -output_file "{iface_path.as_posix()}"')
                self.assertEqual(ov_err.exception.code, "CMD-017")

                # Overwrite succeeds with -replace
                sh.eval(f'write_design -interface -output_file "{iface_path.as_posix()}" -replace -banner "Replaced!"')
                self.assertIn("// Replaced!", iface_path.read_text(encoding="utf-8"))

                # -graybox strips combinational glue (u_leaf_inv / u_top_buf) but keeps sequential FF (GEN_SDFF) & hierarchy
                gb_path = root / "gray.vg"
                sh.eval(f'write_design -graybox -output_file "{gb_path.as_posix()}"')
                gb_txt = gb_path.read_text(encoding="utf-8")
                self.assertIn("GEN_SDFF u_leaf_ff", gb_txt)
                self.assertIn("leaf_blk u_leaf", gb_txt)
                self.assertNotIn("u_leaf_inv", gb_txt)
                self.assertNotIn("u_top_buf", gb_txt)

                # -created and -modified filters
                cr_out = sh.eval("write_design -created")
                self.assertIn("module created_stub", cr_out)
                self.assertNotIn("module extra_unused", cr_out)
                mod_out = sh.eval("write_design -modified")
                self.assertIn("module leaf_blk", mod_out)
                self.assertIn("module created_stub", mod_out)
                self.assertNotIn("module extra_unused", mod_out)

                # -modules top_blk -hierarchical -exclude_modules created_stub
                hier_dir = root / "per_mod"
                sh.eval(
                    f'write_design -modules {{top_blk}} -hierarchical -exclude_modules {{created_stub}} -output_directory "{hier_dir.as_posix()}"'
                )
                self.assertTrue((hier_dir / "top_blk.vg").is_file())
                self.assertTrue((hier_dir / "leaf_blk.vg").is_file())
                self.assertFalse((hier_dir / "extra_unused.vg").exists())

                # -tsdb output writes into tsdb_outdir/dft_inserted_designs/top_blk.dft_inserted_design/top_blk.vg
                sh.eval("write_design -tsdb")
                tsdb_vg = root / "tsdb_outdir" / "dft_inserted_designs" / "top_blk.dft_inserted_design" / "top_blk.vg"
                self.assertTrue(tsdb_vg.is_file())

                # -original_location writes back to source path (with -replace)
                sh.session.design.modules["top_blk"].span = SourceSpan(file=str(src_v), line=1, col=1)
                sh.session.design.modules["leaf_blk"].span = SourceSpan(file=str(src_v), line=1, col=1)
                sh.eval("write_design -modules {top_blk} -hierarchical -original_location -replace")
                self.assertIn("module top_blk", src_v.read_text(encoding="utf-8"))

    def test_m032_roundtrip_reparse_zero_semantic_drift(self) -> None:
        rtl_src = """
        module mac_step (
            input  logic       clk,
            input  logic       rst_n,
            input  logic       en,
            input  logic [3:0] a,
            input  logic [3:0] b,
            output logic [3:0] y
        );
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    y <= 4'd0;
                else if (en)
                    y <= a + b;
            end
        endmodule
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "mac_step.sv"
            rtl_file.write_text(rtl_src, encoding="utf-8")
            written_vg = root / "mac_out.vg"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.eval(
                    f"""
                    set_context dft -scan -rtl
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design mac_step
                    run_synthesis
                    write_design -output_file "{written_vg.as_posix()}" -banner "M032 Roundtrip"
                    """
                )
                self.assertFalse(sh.session.unsaved_modules)
                self.assertTrue(written_vg.is_file())
                orig_ir = sh.session.design

            # Re-parse & re-elaborate emitted .vg cleanly through Phases 14-17
            reg = CellLibraryRegistry()
            load_generic_stdcell_library(reg)
            elab2 = DesignElaborationManager(cell_registry=reg)
            elab2.read_verilog([str(written_vg)], format_name="v")
            re_ir = elab2.set_current_design("mac_step")

            orig_top = orig_ir.get_top_module()
            re_top = re_ir.get_top_module()
            self.assertEqual(set(re_top.ports.keys()), set(orig_top.ports.keys()))
            self.assertEqual(set(re_top.instances.keys()), set(orig_top.instances.keys()))
            for iname, o_inst in orig_top.instances.items():
                r_inst = re_top.instances[iname]
                self.assertEqual(r_inst.cell_or_module, o_inst.cell_or_module)
                self.assertEqual(set(r_inst.connections.keys()), set(o_inst.connections.keys()))

            # Functional sequential simulation parity: zero drift across reset & accumulate cycles
            vectors = [
                {"rst_n": 0, "en": 0, "a": 3, "b": 4},
                {"rst_n": 1, "en": 1, "a": 5, "b": 6},
                {"rst_n": 1, "en": 0, "a": 2, "b": 1},
                {"rst_n": 1, "en": 1, "a": 7, "b": 8},
            ]
            from agent_mama.core.tech_mapper import simulate_mapped_module

            outs_orig = simulate_mapped_module(orig_top, reg, vectors)
            outs_re = simulate_mapped_module(re_top, reg, vectors)
            self.assertEqual(outs_re, outs_orig)


if __name__ == "__main__":
    unittest.main()
