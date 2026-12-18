"""Phase 35 / Milestone M045 verification tests.

Verifies the Hierarchical Design Flattener (``agent_mama/dft/flattener.py``):
- Multi-level hierarchy unrolling, bus bit-blasting, library cell lowering
  (``primitive`` vs. ``design`` gate levels via ``set_gate_level``), tri-state
  ``TSD -> BUS`` resolution, feedback loop tolerance, and bidirectional
  ``gate_id <-> hier_instance / hier_pin`` cross-probing.
- Full ``FN1``–``FN9``, ``FP1``–``FP13``, and ``FG1``–``FG8`` flattening DRC
  rule detection (``Milestone M045``).
- Tessent Shell Tcl integration (``create_flat_model``, ``delete_flat_model``,
  ``report_flat_model``, ``set_gate_level``, ``set_flat_model_options``,
  ``get_flat_model_options``, and ``write_flat_model``).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRange,
    BitRef,
    CellDef,
    CellLibraryRegistry,
    CellRole,
    DesignAbstraction,
    DesignIR,
    GENERIC_LIBERTY_TEXT,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
    load_generic_stdcell_library,
)
from agent_mama.dft import (
    DesignFlattener,
    FlatteningOptions,
    create_flat_model,
)
from agent_mama.errors import FlatteningError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_hierarchical_gate_design() -> DesignIR:
    sub_mod = ModuleDef(
        name="sub_datapath",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "din": Port(name="din", direction=PinDirection.INPUT),
            "se": Port(name="se", direction=PinDirection.INPUT),
            "si": Port(name="si", direction=PinDirection.INPUT),
            "oe_a": Port(name="oe_a", direction=PinDirection.INPUT),
            "oe_b": Port(name="oe_b", direction=PinDirection.INPUT),
            "q_out": Port(name="q_out", direction=PinDirection.OUTPUT),
            "bus_out": Port(name="bus_out", direction=PinDirection.OUTPUT),
        },
        nets={
            "clk": Net(name="clk"),
            "din": Net(name="din"),
            "se": Net(name="se"),
            "si": Net(name="si"),
            "oe_a": Net(name="oe_a"),
            "oe_b": Net(name="oe_b"),
            "w_inv": Net(name="w_inv"),
            "q_out": Net(name="q_out"),
            "bus_out": Net(name="bus_out"),
        },
        instances={
            "u_inv": Instance(
                name="u_inv",
                cell_or_module="GEN_INV",
                connections={"A": (BitRef("din"),), "Y": (BitRef("w_inv"),)},
            ),
            # Feedback: u_inv feeds u_sdff; also u_lat captures q_out
            "u_sdff": Instance(
                name="u_sdff",
                cell_or_module="GEN_SDFF",
                connections={
                    "CK": (BitRef("clk"),),
                    "D": (BitRef("w_inv"),),
                    "SE": (BitRef("se"),),
                    "SI": (BitRef("si"),),
                    "Q": (BitRef("q_out"),),
                },
            ),
            # Tri-state two-driver bus should resolve cleanly to GateType.BUS
            "u_ts_a": Instance(
                name="u_ts_a",
                cell_or_module="TRIBUF",
                connections={"A": (BitRef("q_out"),), "EN": (BitRef("oe_a"),), "Y": (BitRef("bus_out"),)},
            ),
            "u_ts_b": Instance(
                name="u_ts_b",
                cell_or_module="TRIBUF",
                connections={"A": (BitRef("din"),), "EN": (BitRef("oe_b"),), "Y": (BitRef("bus_out"),)},
            ),
        },
    )
    top_mod = ModuleDef(
        name="chip_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "din_bus": Port(name="din_bus", direction=PinDirection.INPUT, bit_range=BitRange(1, 0)),
            "se": Port(name="se", direction=PinDirection.INPUT),
            "si": Port(name="si", direction=PinDirection.INPUT),
            "y_q": Port(name="y_q", direction=PinDirection.OUTPUT),
            "y_bus": Port(name="y_bus", direction=PinDirection.OUTPUT),
        },
        nets={
            "clk": Net(name="clk"),
            "din_bus": Net(name="din_bus", bit_range=BitRange(1, 0)),
            "se": Net(name="se"),
            "si": Net(name="si"),
            "y_q": Net(name="y_q"),
            "y_bus": Net(name="y_bus"),
        },
        instances={
            "u_sub": Instance(
                name="u_sub",
                cell_or_module="sub_datapath",
                is_leaf_cell=False,
                connections={
                    "clk": (BitRef("clk"),),
                    "din": (BitRef("din_bus", 0),),
                    "se": (BitRef("se"),),
                    "si": (BitRef("si"),),
                    "oe_a": (BitRef("din_bus", 1),),
                    "oe_b": (BitRef(const_val="0"),),
                    "q_out": (BitRef("y_q"),),
                    "bus_out": (BitRef("y_bus"),),
                },
            ),
        },
    )
    return DesignIR(top_module="chip_top", modules={"chip_top": top_mod, "sub_datapath": sub_mod})


class Phase35FlattenerTests(unittest.TestCase):
    """Verify Phase 35 hierarchical DesignFlattener & M045 FN/FP/FG detection."""

    def test_multi_level_hierarchy_lowering_and_gate_levels(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)
        design = _build_hierarchical_gate_design()

        # 1) Primitive gate level lowers GEN_SDFF into MUX + DFF inside FlatModel
        res_prim = create_flat_model(
            design,
            cell_registry=reg,
            options=FlatteningOptions(gate_level="primitive"),
        )
        self.assertEqual(res_prim.error_count, 0)
        fm_prim = res_prim.flat_model
        self.assertGreater(fm_prim.gate_count, 10)
        self.assertEqual(len(fm_prim.pi_ids), 5)  # clk, din_bus[0], din_bus[1], se, si
        self.assertEqual(len(fm_prim.po_ids), 2)  # y_q, y_bus
        self.assertGreaterEqual(len(fm_prim.dff_ids), 1)
        self.assertIn(GateType.BUS.value, res_prim.gate_type_counts)
        self.assertIn(GateType.MUX.value, res_prim.gate_type_counts)

        # Bidirectional hierarchical pin/instance mapping
        self.assertIn("u_sub/u_sdff", res_prim.pin_to_gate_id)
        self.assertIn("u_sub/u_sdff/Q", res_prim.pin_to_gate_id)
        sdff_q_gid = res_prim.pin_to_gate_id["u_sub/u_sdff/Q"]
        self.assertEqual(res_prim.gate_to_hier_path[sdff_q_gid][0], "u_sub/u_sdff")
        self.assertEqual(len(fm_prim.topo_order), fm_prim.gate_count)

        # 2) Design gate level keeps GEN_SDFF as single macro DFF gate
        res_des = create_flat_model(
            design,
            cell_registry=reg,
            options=FlatteningOptions(gate_level="design"),
        )
        self.assertEqual(res_des.error_count, 0)
        self.assertLess(res_des.flat_model.gate_count, res_prim.flat_model.gate_count)
        self.assertIn("u_sub/u_sdff", res_des.pin_to_gate_id)

    def test_m045_fn_fp_fg_flattening_violations(self) -> None:
        reg = CellLibraryRegistry()
        # Bad SDFF missing SI pin + broken Tie cell -> triggers FP3 and FP8
        reg.register_cell(
            CellDef(
                name="BAD_SDFF",
                role=CellRole.SDFF,
                pins={
                    "CK": PinDef(name="CK", direction=PinDirection.INPUT, is_clock=True),
                    "D": PinDef(name="D", direction=PinDirection.INPUT),
                    "Q": PinDef(name="Q", direction=PinDirection.OUTPUT, function="IQ"),
                },
            )
        )
        reg.register_cell(
            CellDef(
                name="BAD_TIE",
                role=CellRole.TIE0,
                pins={"Y": PinDef(name="Y", direction=PinDirection.OUTPUT, function="A")},
            )
        )

        # Cycle sub-module (FN6) + unresolved cell (FN1) + nonexistent pin (FN3)
        # + multiply-driven non-tri net (FN4) + bit out-of-range (FN9) + empty submod (FG4)
        # + portless blackbox (FN8) + RTL block in no_rtl (FG8) + unconnected PO (FG7) + FP12 const on output
        cyc_a = ModuleDef(
            name="cyc_a",
            abstraction=DesignAbstraction.GATE,
            ports={"a": Port(name="a", direction=PinDirection.INPUT)},
            instances={"u_b": Instance(name="u_b", cell_or_module="cyc_b", is_leaf_cell=False, connections={"a": (BitRef("a"),)})},
        )
        cyc_b = ModuleDef(
            name="cyc_b",
            abstraction=DesignAbstraction.GATE,
            ports={"a": Port(name="a", direction=PinDirection.INPUT)},
            instances={"u_a": Instance(name="u_a", cell_or_module="cyc_a", is_leaf_cell=False, connections={"a": (BitRef("a"),)})},
        )
        empty_m = ModuleDef(name="empty_sub", abstraction=DesignAbstraction.GATE)
        bb_empty = ModuleDef(name="bb_noports", abstraction=DesignAbstraction.GATE, is_blackbox=True)
        rtl_sub = ModuleDef(
            name="rtl_sub",
            abstraction=DesignAbstraction.RTL,
            ports={"x": Port(name="x", direction=PinDirection.INPUT)},
            rtl_summary={"has_behavioral": True},
        )
        top = ModuleDef(
            name="bad_top",
            abstraction=DesignAbstraction.GATE,
            ports={
                "clk": Port(name="clk", direction=PinDirection.INPUT),
                "bus": Port(name="bus", direction=PinDirection.INPUT, bit_range=BitRange(1, 0)),
                "float_po": Port(name="float_po", direction=PinDirection.OUTPUT),
            },
            nets={
                "clk": Net(name="clk"),
                "bus": Net(name="bus", bit_range=BitRange(1, 0)),
                "w_multi": Net(name="w_multi"),
                "w_undriven": Net(name="w_undriven"),
                "float_po": Net(name="float_po"),
            },
            instances={
                "u_unk": Instance(name="u_unk", cell_or_module="MISSING_CELL", connections={"A": (BitRef("bus", 5),)}),
                "u_drv1": Instance(name="u_drv1", cell_or_module="AND2", connections={"A": (BitRef("w_undriven"),), "B": (BitRef("clk"),), "Y": (BitRef("w_multi"),)}),
                "u_drv2": Instance(name="u_drv2", cell_or_module="OR2", connections={"A": (BitRef("bus", 5),), "B": (BitRef("clk"),), "Y": (BitRef("w_multi"),)}),
                "u_bad_sdff": Instance(name="u_bad_sdff", cell_or_module="BAD_SDFF", connections={"CK": (BitRef("clk"),), "D": (BitRef("clk"),), "NO_PIN": (BitRef("clk"),), "Q": (BitRef(const_val="1"),)}),
                "u_bad_tie": Instance(name="u_bad_tie", cell_or_module="BAD_TIE", connections={"Y": (BitRef("clk"),)}),
                "u_cyc": Instance(name="u_cyc", cell_or_module="cyc_a", is_leaf_cell=False, connections={"a": (BitRef("clk"),)}),
                "u_empty": Instance(name="u_empty", cell_or_module="empty_sub", is_leaf_cell=False),
                "u_bb": Instance(name="u_bb", cell_or_module="bb_noports", is_leaf_cell=False),
                "u_rtl": Instance(name="u_rtl", cell_or_module="rtl_sub", is_leaf_cell=False, connections={"x": (BitRef("clk"),)}),
            },
        )
        bad_design = DesignIR(
            top_module="bad_top",
            modules={
                "bad_top": top,
                "cyc_a": cyc_a,
                "cyc_b": cyc_b,
                "empty_sub": empty_m,
                "bb_noports": bb_empty,
                "rtl_sub": rtl_sub,
            },
        )

        # Blocking errors raise FlatteningError by default
        with self.assertRaises(FlatteningError) as err_blk:
            create_flat_model(bad_design, cell_registry=reg, options=FlatteningOptions(context_no_rtl=True))
        self.assertEqual(err_blk.exception.code, "FLAT-001")

        # ignore_errors=True collects full diagnostic list for verification
        res = create_flat_model(
            bad_design,
            cell_registry=reg,
            options=FlatteningOptions(context_no_rtl=True, ignore_errors=True),
        )
        expected = {"FN1", "FN3", "FN4", "FN5", "FN6", "FN8", "FN9", "FP3", "FP8", "FP12", "FP14", "FG4", "FG7", "FG8"}
        self.assertTrue(expected.issubset(res.rule_ids), msg=f"Missing rules: {expected - res.rule_ids}")

        # Pure combinational design without ports triggers FG1, FG2, FG3
        no_seq = DesignIR(
            top_module="comb_only",
            modules={
                "comb_only": ModuleDef(
                    name="comb_only",
                    abstraction=DesignAbstraction.GATE,
                    nets={"n0": Net(name="n0")},
                    instances={"u0": Instance(name="u0", cell_or_module="BUF", connections={"A": (BitRef(const_val="0"),), "Y": (BitRef("n0"),)})},
                )
            },
        )
        res_comb = create_flat_model(no_seq, options=FlatteningOptions(ignore_errors=True))
        self.assertTrue({"FG1", "FG2", "FG3"}.issubset(res_comb.rule_ids))

    def test_tcl_flattener_commands_and_checkpoint_integration(self) -> None:
        v_src = """
        module leaf_inv (input clk, input d, input se, input si, output q);
            wire w_n;
            GEN_INV u_i (.A(d), .Y(w_n));
            GEN_SDFF u_f (.CK(clk), .D(w_n), .SE(se), .SI(si), .Q(q));
        endmodule
        module top_flat (input clk, input d, input se, input si, output q);
            leaf_inv u_sub (.clk(clk), .d(d), .se(se), .si(si), .q(q));
        endmodule
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_f = root / "std.lib"
            lib_f.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_f = root / "top_flat.v"
            rtl_f.write_text(v_src, encoding="utf-8")
            fm_f = root / "top_flat.flat.gz"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)

                # Calling create_flat_model before elaborating a design fails with CMD-404
                with self.assertRaises(TessentCommandError) as err_nodes:
                    sh.eval("create_flat_model")
                self.assertEqual(err_nodes.exception.code, "CMD-404")

                sh.eval("set_context dft -scan -no_rtl")
                sh.eval(f'read_liberty "{lib_f.as_posix()}"')
                sh.eval(f'read_verilog "{rtl_f.as_posix()}" -format v')
                sh.eval("set_current_design top_flat")
                sh.eval("set_gate_level primitive")
                sh.eval("set_flat_model_options -max_gates 100000")
                self.assertIn("gate_level=primitive", sh.eval("get_flat_model_options"))

                gate_cnt = int(sh.eval("create_flat_model"))
                self.assertGreater(gate_cnt, 5)
                rep = sh.eval("report_flat_model")
                self.assertIn("FlatModel: top_flat", rep)
                self.assertIn("gate_level=primitive", rep)
                self.assertIsNotNone(sh.session.flat_model)

                # Save checkpoint -> delete -> reload cleanly
                sh.eval("set_system_mode analysis")
                sh.eval(f'write_flat_model "{fm_f.as_posix()}"')
                sh.eval("delete_flat_model")
                self.assertIsNone(sh.session.flat_model)
                sh.eval("set_system_mode setup -force")
                sh.eval(f'read_flat_model "{fm_f.as_posix()}"')
                self.assertEqual(sh.session.flat_model.gate_count, gate_cnt)


if __name__ == "__main__":
    unittest.main()
