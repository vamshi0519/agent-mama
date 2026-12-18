"""Phase 12 / Milestone M014 verification tests.

Validates cross-library automatic DFF <-> SDFF pairing (posedge/negedge, async
set/reset), S1/S2 missing & multi-candidate diagnostics, get_dft_cell,
set_dft_cell_selection_mapping, add_cell_models, and
report_dft_cell_selection_mapping.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellDef,
    CellLibraryRegistry,
    PinDef,
    PinDirection,
    parse_liberty_text,
    parse_tcelllib_text,
    register_liberty_parser,
    register_tcelllib_parser,
)
from agent_mama.errors import LibraryError

LIB_DFF_AND_GATES = """
library (mixed_lib_a) {
  cell (V_BUF_BIG) { area : 2.5; pin (A) { direction : input; } pin (Y) { direction : output; function : "A"; } }
  cell (V_BUF_SMALL) { area : 1.0; pin (A) { direction : input; } pin (Y) { direction : output; function : "A"; } }
  cell (V_INV_1) { area : 0.8; pin (A) { direction : input; } pin (Y) { direction : output; function : "!A"; } }
  cell (V_AND2) { area : 1.2; pin (A) { direction : input; } pin (B) { direction : input; } pin (Y) { direction : output; function : "A & B"; } }
  cell (V_OR2) { area : 1.2; pin (A) { direction : input; } pin (B) { direction : input; } pin (Y) { direction : output; function : "A | B"; } }
  cell (V_NAND2) { area : 1.0; pin (A) { direction : input; } pin (B) { direction : input; } pin (Y) { direction : output; function : "!(A & B)"; } }
  cell (V_NOR2) { area : 1.0; pin (A) { direction : input; } pin (B) { direction : input; } pin (Y) { direction : output; function : "!(A | B)"; } }
  cell (V_XOR2) { area : 1.8; pin (A) { direction : input; } pin (B) { direction : input; } pin (Y) { direction : output; function : "A ^ B"; } }
  cell (V_MUX2) { area : 2.0; pin (A) { direction : input; } pin (B) { direction : input; } pin (S) { direction : input; } pin (Y) { direction : output; function : "(!S & A) | (S & B)"; } }
  cell (V_TIE0) { area : 0.4; pin (Y) { direction : output; function : "0"; } }
  cell (V_TIE1) { area : 0.4; pin (Y) { direction : output; function : "1"; } }
  cell (V_ICG) {
    area : 3.0;
    clock_gating_integrated_cell : latch_posedge_precontrol;
    pin (CK) { direction : input; clock_gate_clock_pin : true; }
    pin (E) { direction : input; clock_gate_enable_pin : true; }
    pin (TE) { direction : input; clock_gate_test_pin : true; }
    pin (ECK) { direction : output; clock_gate_out_pin : true; }
  }

  cell (OPQ_DFF_POS_RST) {
    area : 4.0;
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "D"; clear : "!RN"; }
    pin (D) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (OPQ_DFF_NEG_SET) {
    area : 4.5;
    ff (IQ, IQN) { clocked_on : "!CKN"; next_state : "D"; preset : "!SN"; }
    pin (D) { direction : input; }
    pin (CKN) { direction : input; clock : true; }
    pin (SN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
"""

TCELL_SCAN_AND_LOCKUP = """
dft_cell_selection {
    buf = V_BUF_BIG;
}

model OPQ_SDFF_POS_RST_X1 (D, SI, SE, CK, RN, Q) {
    area = 5.0;
    input (D, SI, SE) {}
    input (CK) { clock : rise; }
    input (RN) { reset : active_low; }
    output (Q) { function = "IQ"; }
    scan_definition {
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
    }
}

model OPQ_SDFF_POS_RST_X4 (D, SI, SE, CK, RN, Q) {
    area = 8.0;
    input (D, SI, SE) {}
    input (CK) { clock : rise; }
    input (RN) { reset : active_low; }
    output (Q) { function = "IQ"; }
    scan_definition {
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
    }
}

model OPQ_LOCK_LAT (D, EN, Q) {
    cell_type = lockup_latch;
    area = 2.0;
    input (D, EN) {}
    output (Q) {}
}

model OPQ_LOCK_FF (D, CK, Q) {
    cell_type = lockup_flop;
    area = 3.5;
    input (D) {}
    input (CK) { clock : fall; }
    output (Q) {}
}
"""


class TestPhase12DftCellMapping(unittest.TestCase):
    """Milestone M014 test suite."""

    def test_cross_library_pairing_s1_s2_and_add_cell_models(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        register_tcelllib_parser(reg)

        with tempfile.TemporaryDirectory() as tmpdir:
            lib_p = Path(tmpdir) / "a.lib"
            tcell_p = Path(tmpdir) / "b.tcelllib"
            lib_p.write_text(LIB_DFF_AND_GATES, encoding="utf-8")
            tcell_p.write_text(TCELL_SCAN_AND_LOCKUP, encoding="utf-8")

            reg.read_liberty(lib_p, library="lib_a")
            reg.read_cell_library(tcell_p, library="tcell_b")

        pairing = reg.pair_scan_equivalents()
        # OPQ_DFF_POS_RST matches 2 SDFFs -> closest area X1 selected + S2 diagnostic
        self.assertEqual(pairing.paired_map["OPQ_DFF_POS_RST"], "OPQ_SDFF_POS_RST_X1")
        self.assertIn("OPQ_DFF_POS_RST", pairing.ambiguous_dffs)
        s2_diags = [d for d in pairing.diagnostics if d.rule_id == "S2"]
        self.assertEqual(len(s2_diags), 1)
        self.assertEqual(
            s2_diags[0].candidates,
            ("OPQ_SDFF_POS_RST_X1", "OPQ_SDFF_POS_RST_X4"),
        )

        # OPQ_DFF_NEG_SET has no negedge+async_set SDFF -> S1 warning
        self.assertIn("OPQ_DFF_NEG_SET", pairing.missing_scan_dffs)
        s1_diags = [d for d in pairing.diagnostics if d.rule_id == "S1"]
        self.assertEqual(len(s1_diags), 1)
        with self.assertRaises(LibraryError) as s1_err:
            reg.get_dft_cell("scan_equiv", dff_name="OPQ_DFF_NEG_SET")
        self.assertEqual(s1_err.exception.code, "S1")

        # Test override disambiguating S2 -> X4
        reg.set_dft_cell_selection_mapping("OPQ_DFF_POS_RST", "OPQ_SDFF_POS_RST_X4")
        self.assertEqual(reg.get_dft_cell("scan_equiv", dff_name="OPQ_DFF_POS_RST").name, "OPQ_SDFF_POS_RST_X4")

        # Add a matching negedge+async_set SDFF dynamically via add_cell_models -> clears S1!
        neg_set_sdff = CellDef(
            name="OPQ_SDFF_NEG_SET",
            pins={
                "D": PinDef("D", PinDirection.INPUT),
                "SI": PinDef("SI", PinDirection.INPUT, is_scan_in=True),
                "SE": PinDef("SE", PinDirection.INPUT, is_scan_enable=True),
                "CKN": PinDef("CKN", PinDirection.INPUT, is_clock=True, attributes=(("clock_edge", "fall"),)),
                "SN": PinDef("SN", PinDirection.INPUT, is_async_set=True, attributes=(("set_polarity", "active_low"),)),
                "Q": PinDef("Q", PinDirection.OUTPUT, function="IQ", is_scan_out=True),
            },
        )
        reg.add_cell_models(neg_set_sdff, library="extra_scan")
        self.assertEqual(reg.get_dft_cell("scan_equiv", dff_name="OPQ_DFF_NEG_SET").name, "OPQ_SDFF_NEG_SET")
        self.assertFalse(any(d.rule_id == "S1" for d in reg.scan_diagnostics))

    def test_get_dft_cell_selection_mapping_and_report(self) -> None:
        reg = CellLibraryRegistry()
        reg.add_cell_models(parse_liberty_text(LIB_DFF_AND_GATES).cells, library="lib_a")
        tcell_parsed = parse_tcelllib_text(TCELL_SCAN_AND_LOCKUP)
        reg.import_dft_cell_selections(tcell_parsed.dft_cell_selections)
        reg.add_cell_models(tcell_parsed.cells, library="tcell_b")

        # .tcelllib dft_cell_selection picked V_BUF_BIG over smaller V_BUF_SMALL
        self.assertEqual(reg.get_dft_cell("buf").name, "V_BUF_BIG")
        # User override beats .tcelllib selection
        reg.set_dft_cell_selection_mapping({"buf": "V_BUF_SMALL"})
        self.assertEqual(reg.get_dft_cell("buf").name, "V_BUF_SMALL")

        for role, expected in (
            ("inv", "V_INV_1"),
            ("and2", "V_AND2"),
            ("or2", "V_OR2"),
            ("nand2", "V_NAND2"),
            ("nor2", "V_NOR2"),
            ("xor2", "V_XOR2"),
            ("mux2", "V_MUX2"),
            ("tie0", "V_TIE0"),
            ("tie1", "V_TIE1"),
            ("icg", "V_ICG"),
            ("lockup_latch", "OPQ_LOCK_LAT"),
            ("lockup_flop", "OPQ_LOCK_FF"),
        ):
            self.assertEqual(reg.get_dft_cell(role).name, expected)

        report = reg.report_dft_cell_selection_mapping()
        self.assertIn("DFT Cell Selection Mapping Report", report)
        self.assertIn("V_BUF_SMALL", report)
        self.assertIn("OPQ_DFF_POS_RST", report)
        self.assertIn("S1 Warning", report)

        with self.assertRaises(LibraryError):
            reg.set_dft_cell_selection_mapping("inv", "NONEXISTENT_CELL")
        with self.assertRaises(LibraryError):
            reg.get_dft_cell("xnor2")  # not in sample library


if __name__ == "__main__":
    unittest.main()
