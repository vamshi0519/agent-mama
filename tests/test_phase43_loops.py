"""Phase 43 / Milestone M055 verification tests.

Verifies Combinational/Sequential Loop Analysis & Breaking
(``agent_mama/dft/testability_fixer.py``):
- Tarjan SCC + bounded cycle enumeration on combinational loops and sequential
  feedback paths (``analyze_circuit_loops``, ``report_loops``,
  ``report_feedback_paths``, ``write_loops``).
- Automated test-mux loop breaking in ``DesignIR`` (``GEN_MUX2`` + ``GEN_TIE0``
  + ``test_en`` propagation across flat & hierarchical modules) and complete
  clearance of ``E3`` / sensitized loops under test mode (``M055``).
- Policy enforcement via ``set_loop_handling`` (``auto``, ``manual``, ``ignore``,
  ``error``), ``add_loop_breakers`` / ``delete_loop_breakers``, and KB mode checks.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    load_generic_stdcell_library,
    register_liberty_parser,
)
from agent_mama.dft import (
    DrcContext,
    analyze_circuit_loops,
    create_flat_model,
    evaluate_e_rules,
)
from agent_mama.errors import DrcViolationError, TessentCommandError, TessentModeError
from agent_mama.shell import TessentShellRuntime


class Phase43LoopsTests(unittest.TestCase):
    """Verify Tarjan SCC loop enumeration, MUX breaking & M055 Tcl workflows."""

    def test_tarjan_scc_combinational_and_sequential_loop_enumeration(self) -> None:
        fm = FlatModel(design_name="scc_mix")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_in = fm.add_gate(GateType.PI, "din", hier_pin="din")

        # Combinational 3-gate cycle: u_a -> u_b -> u_c -> u_a
        g_a = fm.add_gate(GateType.AND, "u_a", hier_instance="u_a", fanins=(g_in,))
        g_b = fm.add_gate(GateType.INV, "u_b", hier_instance="u_b", fanins=(g_a,))
        g_c = fm.add_gate(GateType.BUF, "u_c", hier_instance="u_c", fanins=(g_b,))
        fm.gates[g_a].fanins = (g_in, g_c)

        # Sequential feedback cycle: f0 -> u_comb -> f0
        g_comb = fm.add_gate(GateType.INV, "u_seq_fb", hier_instance="u_seq_fb", fanins=())
        g_dff = fm.add_gate(GateType.DFF, "u_dff", hier_instance="u_dff", fanins=(g_clk, g_comb))
        fm.gates[g_comb].fanins = (g_dff,)
        fm.add_gate(GateType.PO, "y", hier_pin="y", fanins=(g_c, g_dff))
        fm.rebuild_fanouts()

        rep = analyze_circuit_loops(fm, include_sequential=True)
        self.assertEqual(len(rep.combinational_loops), 1)
        self.assertEqual(set(rep.combinational_loops[0].gate_ids), {g_a, g_b, g_c})
        self.assertEqual(len(rep.sequential_loops), 1)
        self.assertIn(g_dff, rep.sequential_loops[0].gate_ids)

        txt = rep.format_loops_report(include_comb=True, include_seq=True)
        self.assertIn("COMB_LOOP_1", txt)
        self.assertIn("SEQ_LOOP_1", txt)
        fb_txt = rep.format_feedback_paths_report("u_seq_fb")
        self.assertIn("SEQ_LOOP_1", fb_txt)
        script = rep.render_write_loops_script()
        self.assertIn("add_loop_breakers", script)

    def test_m055_test_mux_loop_breaking_in_design_ir_and_e3_clearance(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        mod = ModuleDef(
            name="loop_top",
            abstraction=DesignAbstraction.GATE,
            ports={"a": Port("a", PinDirection.INPUT), "y": Port("y", PinDirection.OUTPUT)},
            nets={"a": Net("a"), "w_and": Net("w_and"), "w_fb": Net("w_fb"), "y": Net("y")},
            instances={
                "u_and": Instance(
                    "u_and",
                    "GEN_AND2",
                    connections={"A": (BitRef("a"),), "B": (BitRef("w_fb"),), "Y": (BitRef("w_and"),)},
                ),
                "u_inv": Instance(
                    "u_inv",
                    "GEN_INV",
                    connections={"A": (BitRef("w_and"),), "Y": (BitRef("w_fb"),)},
                ),
                "u_buf": Instance(
                    "u_buf",
                    "GEN_BUF",
                    connections={"A": (BitRef("w_fb"),), "Y": (BitRef("y"),)},
                ),
            },
        )
        ir = DesignIR(top_module="loop_top", modules={"loop_top": mod})

        # Before loop breaking: E3 combinational feedback detected
        pre_flat = create_flat_model(ir, cell_registry=reg).flat_model
        self.assertIn("E3", {f.rule_id for f in evaluate_e_rules(DrcContext(design=ir, flat_model=pre_flat))})

        with TessentShellRuntime(cell_registry=reg) as sh:
            sh.session.design = ir
            sh.eval("set_context dft -scan")
            sh.eval("create_flat_model")

            # report_loops rejected in SETUP>
            with self.assertRaises(TessentModeError):
                sh.eval("report_loops")

            sh.eval("set_system_mode analysis -ignore_errors")
            pre_rpt = sh.eval("report_loops")
            self.assertIn("COMB_LOOP_1", pre_rpt)

            # Insert test-mux loop breaker -> advances ANALYSIS to INSERTION
            ins_msg = sh.eval("insert_test_logic -scan off")
            self.assertIn("Broken 1/1 combinational loop(s)", ins_msg)
            self.assertEqual(sh.session.system_mode.value, "insertion")

            # Verify GEN_MUX2 + test_en were inserted cleanly into DesignIR
            self.assertIn("test_en", ir.modules["loop_top"].ports)
            self.assertTrue(any(inst.cell_or_module == "GEN_MUX2" for inst in ir.modules["loop_top"].instances.values()))

            # Return to SETUP> to constrain test_en=1, then re-verify in ANALYSIS>
            sh.eval("set_system_mode setup")
            sh.eval("add_tied_signals 1 test_en")
            sh.eval("set_system_mode analysis -ignore_errors")
            post_rpt = sh.eval("report_loops")
            self.assertIn("0 combinational loop(s) detected", post_rpt)

            e3_rep = sh.eval("check_design_rules -rule E3 -ignore_errors")
            self.assertIn("errors=0, warnings=0", e3_rep)

            # With test_en=0 (functional mode), functional loop path remains intact
            sh.eval("set_system_mode setup")
            sh.eval("add_tied_signals 0 test_en")
            sh.eval("set_system_mode analysis -ignore_errors")
            func_rpt = sh.eval("report_loops")
            self.assertIn("COMB_LOOP_1", func_rpt)

    def test_hierarchical_breaking_handling_modes_and_write_loops(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        sub_mod = ModuleDef(
            name="sub_loop",
            abstraction=DesignAbstraction.GATE,
            ports={"din": Port("din", PinDirection.INPUT), "dout": Port("dout", PinDirection.OUTPUT)},
            nets={"din": Net("din"), "w1": Net("w1"), "dout": Net("dout")},
            instances={
                "u_g1": Instance("u_g1", "GEN_AND2", connections={"A": (BitRef("din"),), "B": (BitRef("dout"),), "Y": (BitRef("w1"),)}),
                "u_g2": Instance("u_g2", "GEN_INV", connections={"A": (BitRef("w1"),), "Y": (BitRef("dout"),)}),
            },
        )
        top_mod = ModuleDef(
            name="top_h",
            abstraction=DesignAbstraction.GATE,
            ports={"in_p": Port("in_p", PinDirection.INPUT), "out_p": Port("out_p", PinDirection.OUTPUT)},
            nets={"in_p": Net("in_p"), "out_p": Net("out_p")},
            instances={
                "u_sub": Instance(
                    "u_sub",
                    "sub_loop",
                    is_leaf_cell=False,
                    connections={"din": (BitRef("in_p"),), "dout": (BitRef("out_p"),)},
                )
            },
        )
        ir = DesignIR(top_module="top_h", modules={"top_h": top_mod, "sub_loop": sub_mod})

        with TessentShellRuntime(cell_registry=reg) as sh:
            sh.session.design = ir
            sh.eval("set_context dft -scan")
            sh.eval("create_flat_model")

            # Export loop report via write_loops and verify overwrite protection
            with tempfile.TemporaryDirectory() as tmp:
                lp_file = Path(tmp) / "loops.tcl"
                sh.eval(f"write_loops {{{lp_file}}}")
                self.assertIn("add_loop_breakers", lp_file.read_text(encoding="utf-8"))
                with self.assertRaises(TessentCommandError):
                    sh.eval(f"write_loops {{{lp_file}}}")
                sh.eval(f"write_loops {{{lp_file}}} -replace")

            # set_loop_handling error -> raises DrcViolationError on insert_test_logic
            sh.eval("set_loop_handling error")
            sh.eval("set_system_mode analysis -ignore_errors")
            with self.assertRaises(DrcViolationError):
                sh.eval("insert_test_logic -scan off")

            # set_loop_handling ignore -> performs 0 insertions
            sh.eval("set_loop_handling ignore")
            self.assertIn("0/1", sh.eval("insert_test_logic -scan off"))

            # Reset mode to setup -> manual breaker on hierarchical pin u_sub/u_g1/B
            sh.eval("set_system_mode setup")
            sh.eval("set_loop_handling manual -control_signal scan_en")
            sh.eval("add_loop_breakers u_sub/u_g1/B")
            sh.eval("set_system_mode analysis -ignore_errors")
            self.assertIn("Broken 1/1", sh.eval("insert_test_logic -scan off"))
            # Verify scan_en propagated into submodule sub_loop cleanly
            self.assertIn("scan_en", ir.modules["top_h"].ports)
            self.assertIn("scan_en", ir.modules["sub_loop"].ports)
            sh.eval("delete_loop_breakers -all")


if __name__ == "__main__":
    unittest.main()
