"""Phase 20 / Milestone M024 verification tests.

Tests native standard-cell technology mapping and structural netlist
optimization: lowest-cost library cell selection, ``dont_use`` respect,
multi-input gate decomposition, universal basis fallbacks (e.g. NAND2+INV
only), constant propagation, redundant buffer / dead-logic elimination,
strict ``dont_touch`` / ``tessent_persistent_cell_`` anchor preservation,
and 100% mapped-library cell validation + simulation parity.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    elaborate_verilog_design,
    load_generic_stdcell_library,
    map_design_to_library,
    map_module_to_library,
    parse_liberty_text,
    simulate_generic_cycles,
    simulate_mapped_module,
    synthesize_rtl_design,
    verify_mapped_design,
)


class TestPhase20TechMapper(unittest.TestCase):
    """Milestone M024 technology mapper & optimizer test suite."""

    def test_rtl_to_generic_stdcell_mapping_and_simulation_parity(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)

        rtl = """
        module acc_fsm (
            input  logic       clk,
            input  logic       rst_n,
            input  logic       en,
            input  logic [3:0] din,
            output logic [3:0] acc,
            output logic       zero_flag
        );
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)
                    acc <= 4'd0;
                else if (en)
                    acc <= acc + din;
            end
            assign zero_flag = (acc == 4'd0);
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "acc_fsm", cell_registry=reg)
        synth_ir, _ = synthesize_rtl_design(elab)
        mapped_ir, map_results = map_design_to_library(synth_ir, reg)

        self.assertEqual(verify_mapped_design(mapped_ir, reg), [])
        mapped_mod = mapped_ir.modules["acc_fsm"]
        self.assertEqual(mapped_mod.abstraction, DesignAbstraction.GATE)
        self.assertGreater(map_results["acc_fsm"].mapped_flop_count, 0)
        self.assertGreater(map_results["acc_fsm"].total_area, 0.0)

        cycles = [
            {"rst_n": 0, "en": 1, "din": 5},
            {"rst_n": 1, "en": 1, "din": 3},
            {"rst_n": 1, "en": 1, "din": 4},
            {"rst_n": 1, "en": 0, "din": 9},
            {"rst_n": 1, "en": 1, "din": 9},  # 7 + 9 = 16 mod 16 = 0 -> zero_flag=1
        ]
        generic_out = simulate_generic_cycles(synth_ir.modules["acc_fsm"], cycles)
        mapped_out = simulate_mapped_module(mapped_mod, reg, cycles)
        self.assertEqual(mapped_out, generic_out)
        self.assertEqual(
            mapped_out,
            [
                {"acc": 0, "zero_flag": 1},
                {"acc": 3, "zero_flag": 0},
                {"acc": 7, "zero_flag": 0},
                {"acc": 7, "zero_flag": 0},
                {"acc": 0, "zero_flag": 1},
            ],
        )

    def test_minimal_liberty_lowest_cost_decomposition_and_truth_table(self) -> None:
        # Custom library with ONLY MINI_INV, MINI_NAND2 (cheaper), MINI_NAND2_BIG (expensive),
        # MINI_BUF_DONTUSE (dont_use: true), and MINI_DFFR (active-low reset)
        mini_lib = """
        library (mini_custom) {
          cell (MINI_INV) {
            area : 0.5;
            pin (I)  { direction : input; }
            pin (ZN) { direction : output; function : "!I"; }
          }
          cell (MINI_NAND2) {
            area : 1.0;
            pin (A1) { direction : input; }
            pin (A2) { direction : input; }
            pin (ZN) { direction : output; function : "!(A1 & A2)"; }
          }
          cell (MINI_NAND2_BIG) {
            area : 4.0;
            pin (A1) { direction : input; }
            pin (A2) { direction : input; }
            pin (ZN) { direction : output; function : "!(A1 & A2)"; }
          }
          cell (MINI_BUF_DONTUSE) {
            area : 0.1;
            dont_use : true;
            pin (I) { direction : input; }
            pin (Z) { direction : output; function : "I"; }
          }
          cell (MINI_DFFR) {
            area : 4.5;
            ff (IQ, IQN) {
              clocked_on : "CP";
              next_state : "D";
              clear : "!CDN";
            }
            pin (CP)  { direction : input; clock : true; }
            pin (CDN) { direction : input; }
            pin (D)   { direction : input; }
            pin (Q)   { direction : output; function : "IQ"; }
          }
        }
        """
        reg = CellLibraryRegistry()
        parsed = parse_liberty_text(mini_lib, library="mini_custom")
        reg.register_cells(parsed.cells, library="mini_custom")

        rtl = """
        module wide_and_xor (
            input  logic a, b, c, d, sel,
            output logic y_and4,
            output logic y_xor,
            output logic y_mux
        );
            and u_w4 (y_and4, a, b, c, d);
            assign y_xor = a ^ b;
            assign y_mux = sel ? c : d;
        endmodule
        """
        elab = elaborate_verilog_design(rtl, "wide_and_xor", cell_registry=reg)
        synth_ir, _ = synthesize_rtl_design(elab)
        mapped_ir, _ = map_design_to_library(synth_ir, reg)

        self.assertEqual(verify_mapped_design(mapped_ir, reg), [])
        used_cells = {inst.cell_or_module for inst in mapped_ir.modules["wide_and_xor"].instances.values()}
        # Skipped expensive MINI_NAND2_BIG and dont_use MINI_BUF_DONTUSE
        self.assertNotIn("MINI_NAND2_BIG", used_cells)
        self.assertNotIn("MINI_BUF_DONTUSE", used_cells)
        self.assertTrue(used_cells <= {"MINI_INV", "MINI_NAND2"})

        # Exhaustive 32-vector verification over all 5 inputs
        vectors = [
            {
                "a": (v >> 4) & 1,
                "b": (v >> 3) & 1,
                "c": (v >> 2) & 1,
                "d": (v >> 1) & 1,
                "sel": v & 1,
            }
            for v in range(32)
        ]
        outs = simulate_mapped_module(mapped_ir.modules["wide_and_xor"], reg, vectors)
        for v, got in zip(vectors, outs):
            self.assertEqual(got["y_and4"], v["a"] & v["b"] & v["c"] & v["d"])
            self.assertEqual(got["y_xor"], v["a"] ^ v["b"])
            self.assertEqual(got["y_mux"], v["c"] if v["sel"] else v["d"])

    def test_constant_prop_dead_logic_removal_and_anchor_preservation(self) -> None:
        reg = CellLibraryRegistry()
        load_generic_stdcell_library(reg)

        mod = ModuleDef(
            name="opt_anchors",
            abstraction=DesignAbstraction.GATE,
            ports={
                "in_a": Port("in_a", PinDirection.INPUT),
                "out_y": Port("out_y", PinDirection.OUTPUT),
                "anchor_out": Port("anchor_out", PinDirection.OUTPUT),
            },
            nets={
                "in_a": Net("in_a"),
                "out_y": Net("out_y"),
                "anchor_out": Net("anchor_out"),
                "n_fold": Net("n_fold", attributes={"synthesized_wire": True}),
                "n_inv1": Net("n_inv1", attributes={"synthesized_wire": True}),
                "n_inv2": Net("n_inv2", attributes={"synthesized_wire": True}),
                "n_dead": Net("n_dead", attributes={"synthesized_wire": True}),
            },
            instances={
                # Constant-folded gate: AND2(in_a, 0) -> 0 -> OR2(n_fold, in_a) simplifies to in_a
                "g_fold_zero": Instance(
                    "g_fold_zero",
                    "AND2",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("in_a"),), "B": (BitRef(const_val="0"),), "Y": (BitRef("n_fold"),)},
                ),
                # Double inverter: INV(in_a) -> INV -> BUF -> out_y
                "g_inv1": Instance(
                    "g_inv1",
                    "INV",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("in_a"),), "Y": (BitRef("n_inv1"),)},
                ),
                "g_inv2": Instance(
                    "g_inv2",
                    "INV",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("n_inv1"),), "Y": (BitRef("n_inv2"),)},
                ),
                "g_or_out": Instance(
                    "g_or_out",
                    "OR2",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("n_fold"),), "B": (BitRef("n_inv2"),), "Y": (BitRef("out_y"),)},
                ),
                # Unreachable dead gate
                "g_dead": Instance(
                    "g_dead",
                    "XOR2",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("in_a"),), "B": (BitRef("n_fold"),), "Y": (BitRef("n_dead"),)},
                ),
                # Persistent anchor by dont_touch + tessent_persistent_cell_ prefix
                "tessent_persistent_cell_buf": Instance(
                    "tessent_persistent_cell_buf",
                    "GEN_BUF",
                    is_leaf_cell=True,
                    connections={"A": (BitRef("in_a"),), "Y": (BitRef("anchor_out"),)},
                    dont_touch=True,
                ),
            },
        )

        res = map_module_to_library(mod, reg)
        mapped = res.module_def
        self.assertGreaterEqual(res.removed_constants_or_dead, 4)
        self.assertIn("tessent_persistent_cell_buf", mapped.instances)
        self.assertIn("tessent_persistent_cell_buf", res.preserved_anchors)
        self.assertEqual(
            verify_mapped_design(
                DesignIR(top_module="opt_anchors", modules={"opt_anchors": mapped}),
                reg,
            ),
            [],
        )

        outs = simulate_mapped_module(mapped, reg, [{"in_a": 0}, {"in_a": 1}])
        self.assertEqual(outs, [{"out_y": 0, "anchor_out": 0}, {"out_y": 1, "anchor_out": 1}])


if __name__ == "__main__":
    unittest.main()
