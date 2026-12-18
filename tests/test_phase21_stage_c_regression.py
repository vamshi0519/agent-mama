"""Phase 21 / Stage C Integration & Milestones M025-M027 verification tests.

Verifies:
- M025: End-to-end pure-Python ``run_synthesis`` / ``check_synthesis`` into
  ``synthesis_outdir/`` (``.vg``, ``file_list``, ``synthesis_tool.synthesis_log``,
  ``synthesis_report.txt``) + full ``-no_rtl`` re-parse round-trip.
- M026: Internal RTL-to-Gate equivalence verifier (combinational exhaustive,
  sequential cycle-by-cycle, mapped netlist, re-parsed ``.vg``, and bug detection).
- M027: Unified pre-DFT elaboration lint report catching syntax errors, width
  mismatches, floating inputs, multi-drivers, combinational loops, and blackboxes.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    DesignAbstraction,
    DesignElaborationManager,
    ElaborationOptions,
    Instance,
    SynthesisManager,
    load_generic_stdcell_library,
    verify_mapped_design,
    verify_rtl_equivalence,
)
from agent_mama.errors import SynthesisError


class TestPhase21StageCRegression(unittest.TestCase):
    """Milestones M025, M026, and M027 Stage C regression suite."""

    def test_m025_run_synthesis_check_synthesis_and_vg_reparse_roundtrip(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)

        rtl = """
        `timescale 1ns/1ps
        module core_alu #(parameter W = 4) (
            input  logic         clk,
            input  logic         rst_n,
            input  logic         en,
            input  logic [W-1:0] din,
            output logic [W-1:0] acc,
            output logic         hit
        );
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    acc <= 4'd0;
                else if (en)
                    acc <= acc + din;
            end
            assign hit = (acc == 4'd7);
        endmodule
        """
        elab_mgr = DesignElaborationManager(cell_registry=reg)
        elab_mgr.read_verilog(text=rtl, source_name="core_alu.sv")
        elab_mgr.set_current_design("core_alu")
        elab_res = elab_mgr.last_elaboration()
        assert elab_res is not None

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir) / "synthesis_outdir"
            smgr = SynthesisManager()
            opts = smgr.set_rtl_synthesis_options(
                output_dir=outdir,
                run_tech_map=True,
                run_optimize=True,
                run_equivalence_check=True,
                equivalence_cycles=40,
            )
            self.assertEqual(opts["output_dir"], str(outdir))

            status = smgr.run_synthesis(elab_res, cell_registry=reg)
            checked = smgr.check_synthesis()

            self.assertEqual(status["status"], "PASS")
            self.assertEqual(checked["status"], "PASS")
            self.assertTrue(checked["equiv_passed"])
            self.assertEqual(checked["equiv_vectors_tested"], 40)
            self.assertGreater(checked["mapped_gate_count"], 0)
            self.assertEqual(checked["mapped_flop_count"], 4)

            vg_path = Path(checked["gate_netlist"])
            fl_path = Path(checked["file_list"])
            log_path = Path(checked["log_file"])
            rep_path = Path(checked["report_file"])
            self.assertTrue(vg_path.is_file())
            self.assertTrue(fl_path.is_file())
            self.assertTrue(log_path.is_file())
            self.assertTrue(rep_path.is_file())
            self.assertIn("EQUIVALENT", smgr.report_synthesis_log())
            self.assertIn("Equiv Status   : PASS", smgr.write_rtl_synthesis_report())

            # Re-parse synthesized .vg under strict -no_rtl verifying pure GATE classification
            re_elab = DesignElaborationManager(
                cell_registry=reg,
                options=ElaborationOptions(design_level_mode="no_rtl", no_limited_rtl=True, strict_no_rtl=True),
            )
            re_elab.read_verilog(vg_path)
            re_ir = re_elab.set_current_design("core_alu")
            self.assertEqual(re_ir.modules["core_alu"].abstraction, DesignAbstraction.GATE)
            self.assertEqual(verify_mapped_design(re_ir, reg), [])

            # Even re-parsed .vg verifies functionally equivalent against original RTL!
            re_eq = verify_rtl_equivalence(
                elab_res.design_ir.modules["core_alu"],
                elab_res.unrolled_modules["core_alu"],
                re_ir.modules["core_alu"],
                cell_registry=reg,
                seq_cycles=30,
            )
            self.assertTrue(re_eq.equivalent, re_eq.summary)

    def test_m026_equivalence_checker_exhaustive_and_fault_detection(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)

        comb_rtl = """
        module cmp_mux (
            input  wire [2:0] a,
            input  wire [2:0] b,
            input  wire       sel,
            output wire [2:0] out_y,
            output wire       gt_flag
        );
            assign out_y   = sel ? (a + 3'd1) : (a ^ b);
            assign gt_flag = (a > b);
        endmodule
        """
        elab_mgr = DesignElaborationManager(cell_registry=reg)
        elab_mgr.read_verilog(text=comb_rtl)
        elab_mgr.set_current_design("cmp_mux")
        elab_res = elab_mgr.last_elaboration()
        assert elab_res is not None

        smgr = SynthesisManager()
        smgr.set_rtl_synthesis_options(emit_vg_files=False)
        with tempfile.TemporaryDirectory() as tmpdir:
            st = smgr.run_synthesis(elab_res, cell_registry=reg, output_dir=tmpdir)
        self.assertEqual(st["status"], "PASS")
        self.assertTrue(st["equiv_passed"])
        eq_res = smgr.equivalence_results["cmp_mux"]
        # 3+3+1 = 7 input bits <= 8 -> exhaustive 2^7 = 128 vectors!
        self.assertEqual(eq_res.mode, "exhaustive")
        self.assertEqual(eq_res.vectors_tested, 128)
        self.assertTrue(eq_res.equivalent)

        # Inject a deliberate gate-level bug into mapped netlist and assert detection
        mapped_ir = smgr.last_synthesized_ir
        assert mapped_ir is not None
        buggy_mod = mapped_ir.modules["cmp_mux"]
        for iname, inst in list(buggy_mod.instances.items()):
            if inst.cell_or_module == "GEN_AND2":
                buggy_mod.instances[iname] = Instance(
                    name=inst.name,
                    cell_or_module="GEN_NAND2",
                    is_leaf_cell=True,
                    connections=inst.connections,
                )
                break
        else:
            # Fallback mutate any GEN_INV -> GEN_BUF
            for iname, inst in list(buggy_mod.instances.items()):
                if inst.cell_or_module == "GEN_INV":
                    buggy_mod.instances[iname] = Instance(
                        name=inst.name,
                        cell_or_module="GEN_BUF",
                        is_leaf_cell=True,
                        connections=inst.connections,
                    )
                    break

        bad_eq = verify_rtl_equivalence(
            elab_res.design_ir.modules["cmp_mux"],
            elab_res.unrolled_modules["cmp_mux"],
            buggy_mod,
            cell_registry=reg,
        )
        self.assertFalse(bad_eq.equivalent)
        self.assertGreater(len(bad_eq.mismatches), 0)

    def test_m027_elaboration_lint_report_catches_all_pre_dft_issues(self) -> None:
        mgr = DesignElaborationManager()
        # 1) Capture syntax error cleanly
        mgr.read_verilog(
            text="module bad_syntax (input a, output y; assign y = a; endmodule",
            source_name="broken.v",
            capture_errors=True,
        )

        # 2) Elaborate design containing comb loop, width mismatch, floating input, multi-driver & blackbox
        lint_rtl = """
        module drv (input wire i, output wire o);
            assign o = i;
        endmodule

        module bb_ip (input wire d, output wire q);
        endmodule

        module lint_chip (
            input  wire       in_a,
            input  wire [2:0] bus3,
            output wire       out_y,
            output wire       bb_q
        );
            wire cyc_a, cyc_b;
            wire floating_in;
            wire clash;
            wire [3:0] bus4;

            // Combinational feedback loop
            assign cyc_a = ~cyc_b;
            assign cyc_b = ~cyc_a;

            // Multi-driver conflict
            drv u_d0 (.i(in_a), .o(clash));
            drv u_d1 (.i(in_a), .o(clash));

            // Width mismatch (3 bits into 4 bits)
            assign bus4 = bus3;

            // Floating undriven input on gate + blackbox
            and g0 (out_y, floating_in, cyc_a, bus4[0], clash);
            bb_ip u_bb (.d(in_a), .q(bb_q));
        endmodule
        """
        mgr.add_black_boxes(["bb_ip"])
        mgr.read_verilog(text=lint_rtl, source_name="lint_chip.v")
        mgr.set_current_design("lint_chip")

        lint = mgr.build_elaboration_lint_report()
        self.assertTrue(lint.has_errors)
        self.assertGreaterEqual(len(lint.syntax_errors), 1)
        self.assertGreaterEqual(len(lint.width_mismatches), 1)
        self.assertGreaterEqual(len(lint.floating_inputs), 1)
        self.assertGreaterEqual(len(lint.multi_drivers), 1)
        self.assertGreaterEqual(len(lint.combinational_loops), 1)
        self.assertEqual([b.module_name for b in lint.black_boxes], ["bb_ip"])

        rendered = mgr.report_elaboration_lint()
        self.assertIn("Syntax Errors       : 1", rendered)
        self.assertIn("Combinational Loops :", rendered)
        self.assertIn("[COMB_LOOP]", rendered)
        self.assertIn("[BLACKBOX] bb_ip", rendered)

        # check_synthesis without prior run raises SYNTH-401
        empty_smgr = SynthesisManager()
        with self.assertRaises(SynthesisError) as ctx:
            empty_smgr.check_synthesis()
        self.assertEqual(ctx.exception.code, "SYNTH-401")


if __name__ == "__main__":
    unittest.main()
