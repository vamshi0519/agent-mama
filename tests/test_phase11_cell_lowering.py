"""Phase 11 / Milestone M013 verification tests.

Validates lowering of Liberty Boolean functions, tri-state equations, .tcelllib
intern/primitive networks, combinational & sequential UDP tables, and sequential
DFF/SDFF/DLAT/ICG templates into canonical flattener primitives with truth-table
equivalence checks.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    CellDef,
    CellRole,
    FlatModel,
    GateType,
    PinDef,
    PinDirection,
    lower_cell,
    parse_liberty_text,
    parse_tcelllib_text,
    parse_verilog_cell_text,
    verify_cell_equivalence,
)

LIB_TEST_SRC = """
library (lower_lib) {
  cell (L_NAND2) {
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "!(A & B)"; }
  }
  cell (L_AOI21) {
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (C) { direction : input; }
    pin (ZN) { direction : output; function : "!((A & B) | C)"; }
  }
  cell (L_MUX2) {
    pin (D0) { direction : input; }
    pin (D1) { direction : input; }
    pin (S) { direction : input; }
    pin (Z) { direction : output; function : "(!S & D0) | (S & D1)"; }
  }
  cell (L_TBUF) {
    pin (A) { direction : input; }
    pin (OE) { direction : input; }
    pin (Y) { direction : output; function : "A"; three_state : "!OE"; }
  }
  cell (L_SDFF_RN) {
    ff (IQ, IQN) {
      clocked_on : "CK";
      next_state : "(D * !SE) + (SI * SE)";
      clear : "!RN";
    }
    test_cell () {
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (Q) { direction : output; signal_type : test_scan_out; }
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
    pin (QN) { direction : output; function : "!IQ"; }
  }
  cell (L_ICG) {
    clock_gating_integrated_cell : latch_posedge_precontrol;
    pin (CK) { direction : input; clock_gate_clock_pin : true; }
    pin (E) { direction : input; clock_gate_enable_pin : true; }
    pin (TE) { direction : input; clock_gate_test_pin : true; }
    pin (ECK) { direction : output; clock_gate_out_pin : true; }
  }
}
"""

TCELL_PRIMS_SRC = """
model T_NAND2 (P0, P1, ZN) {
    input (P0, P1) {}
    intern (w_and) {
        primitive = _and (P0, P1, w_and);
    }
    output (ZN) {
        primitive = _inv (w_and, ZN);
    }
}
"""

VERILOG_UDP_SRC = """
primitive udp_mux2 (out, a, b, sel);
    output out;
    input a, b, sel;
    table
        0 ? 0 : 0;
        1 ? 0 : 1;
        ? 0 1 : 0;
        ? 1 1 : 1;
    endtable
endprimitive

primitive udp_dff_r (q, d, clk, clr);
    output q;
    reg q;
    input d, clk, clr;
    initial q = 1'b0;
    table
        ? ? 0 : ? : 0;
        0 (01) 1 : ? : 0;
        1 (01) 1 : ? : 1;
        ? (10) 1 : ? : -;
    endtable
endprimitive

module V_UDP_MUX (input A, input B, input S, output Z);
    udp_mux2 u0 (Z, A, B, S);
endmodule

module V_UDP_DFF (input D, input CK, input RN, output Q);
    udp_dff_r u0 (Q, D, CK, RN);
endmodule
"""


class TestPhase11CellLowering(unittest.TestCase):
    """Milestone M013 test suite."""

    def test_liberty_combinational_and_tristate_lowering_equivalence(self) -> None:
        cells = {c.name: c for c in parse_liberty_text(LIB_TEST_SRC).cells}
        for name in ("L_NAND2", "L_AOI21", "L_MUX2", "L_TBUF"):
            cell = cells[name]
            sub = lower_cell(cell)
            self.assertTrue(
                verify_cell_equivalence(cell, sub),
                f"Equivalence check failed for {name}",
            )

        tbuf_sub = lower_cell(cells["L_TBUF"])
        self.assertEqual(tbuf_sub.evaluate_combinational({"A": "1", "OE": "0"})["Y"], "Z")
        self.assertEqual(tbuf_sub.evaluate_combinational({"A": "1", "OE": "1"})["Y"], "1")
        self.assertEqual(tbuf_sub.evaluate_combinational({"A": "0", "OE": "1"})["Y"], "0")

    def test_tcelllib_intern_primitive_and_udp_lowering_equivalence(self) -> None:
        tcell = parse_tcelllib_text(TCELL_PRIMS_SRC).cells[0]
        t_sub = lower_cell(tcell)
        self.assertEqual(t_sub.source_kind, "tcelllib_primitives")
        self.assertTrue(verify_cell_equivalence(tcell, t_sub))

        v_cells = {c.name: c for c in parse_verilog_cell_text(VERILOG_UDP_SRC).cells}
        mux_cell = v_cells["V_UDP_MUX"]
        mux_sub = lower_cell(mux_cell)
        self.assertEqual(mux_sub.source_kind, "udp_table")
        self.assertTrue(verify_cell_equivalence(mux_cell, mux_sub))
        self.assertEqual(mux_sub.evaluate_combinational({"A": "1", "B": "0", "S": "0"})["Z"], "1")
        self.assertEqual(mux_sub.evaluate_combinational({"A": "1", "B": "0", "S": "1"})["Z"], "0")

        dff_cell = v_cells["V_UDP_DFF"]
        dff_sub = lower_cell(dff_cell)
        self.assertEqual(dff_sub.source_kind, "udp_table")
        self.assertTrue(verify_cell_equivalence(dff_cell, dff_sub))
        self.assertTrue(any(n.gate_type == GateType.DFF for n in dff_sub.nodes))

    def test_sequential_sdff_icg_and_flatmodel_instantiation(self) -> None:
        cells = {c.name: c for c in parse_liberty_text(LIB_TEST_SRC).cells}

        sdff = cells["L_SDFF_RN"]
        sdff_sub = lower_cell(sdff)
        self.assertTrue(verify_cell_equivalence(sdff, sdff_sub))
        gtypes = [n.gate_type for n in sdff_sub.nodes]
        self.assertIn(GateType.MUX, gtypes)
        self.assertIn(GateType.DFF, gtypes)
        # Active-low RN + inverted QN insert INV gates.
        self.assertGreaterEqual(gtypes.count(GateType.INV), 2)

        icg = cells["L_ICG"]
        icg_sub = lower_cell(icg)
        self.assertTrue(verify_cell_equivalence(icg, icg_sub))
        icg_types = {n.gate_type for n in icg_sub.nodes}
        self.assertTrue({GateType.INV, GateType.OR, GateType.DLAT, GateType.AND}.issubset(icg_types))

        # Instantiate lowered L_NAND2 + L_SDFF_RN into a FlatModel and levelize.
        fm = FlatModel(design_name="lowered_test")
        pi_a = fm.add_gate(GateType.PI, "a")
        pi_b = fm.add_gate(GateType.PI, "b")
        pi_si = fm.add_gate(GateType.PI, "si")
        pi_se = fm.add_gate(GateType.PI, "se")
        pi_ck = fm.add_gate(GateType.PI, "ck")
        pi_rn = fm.add_gate(GateType.PI, "rn")

        nand_sub = lower_cell(cells["L_NAND2"])
        nand_outs = nand_sub.instantiate_into(fm, "u_nand", {"A": pi_a, "B": pi_b})
        sdff_outs = sdff_sub.instantiate_into(
            fm,
            "u_ff",
            {"D": nand_outs["Y"], "SI": pi_si, "SE": pi_se, "CK": pi_ck, "RN": pi_rn},
        )
        fm.add_gate(GateType.PO, "q", fanins=(sdff_outs["Q"],))
        fm.add_gate(GateType.PO, "qn", fanins=(sdff_outs["QN"],))

        topo = fm.compute_topo_order()
        self.assertEqual(len(topo), fm.gate_count)
        self.assertEqual(len(fm.dff_ids), 1)


if __name__ == "__main__":
    unittest.main()
