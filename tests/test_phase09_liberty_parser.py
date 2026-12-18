"""Phase 09 / Milestone M011 verification tests.

Validates the IEEE/Synopsys Liberty (.lib) lexer and parser across combinational,
tri-state, ff, latch, statetable, test_cell, ICG, timing() arcs, dont_use,
automatic DFF <-> SDFF pairing, and CellLibraryRegistry integration.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    CellRole,
    PinDirection,
    parse_liberty_text,
    register_liberty_parser,
)
from agent_mama.errors import LibraryError

SAMPLE_LIB = r"""
/* Sample generic vendor Liberty library */
library (vendor_tech_typ) {
  delay_model : table_lookup;

  cell (CELL_A_NAND) {
    area : 1.50;
    cell_footprint : "nand2";
    pin (A) { direction : input; capacitance : 0.012; }
    pin (B) { direction : input; }
    pin (Y) {
      direction : output;
      function : "!(A & B)";
      timing () {
        related_pin : "A";
        timing_sense : negative_unate;
        cell_rise (scalar) {
          values ("0.08, 0.12, 0.18");
        }
        cell_fall (scalar) {
          values ("0.07, 0.10, 0.15");
        }
      }
    }
  }

  cell (CELL_B_TBUF) {
    area : 2.00;
    dont_use : true;
    pin (I) { direction : input; }
    pin (OE) { direction : input; }
    pin (Z) {
      direction : output;
      function : "I";
      three_state : "!OE";
    }
  }

  cell (OPAQUE_FF_POS_R) {
    area : 4.20;
    cell_footprint : "dffr";
    ff (IQ, IQN) {
      clocked_on : "CK";
      next_state : "D";
      clear : "!RN";
    }
    pin (D) {
      direction : input;
      timing () {
        related_pin : "CK";
        timing_type : setup_rising;
        rise_constraint (scalar) { values ("0.11"); }
      }
    }
    pin (CK) { direction : input; clock : true; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }

  cell (OPAQUE_SCAN_FF_POS_R) {
    area : 5.40;
    cell_footprint : "dffr";
    ff (IQ, IQN) {
      clocked_on : "CK";
      next_state : "(D * !SE) + (SI * SE)";
      clear : "!RN";
    }
    test_cell () {
      pin (D) { direction : input; }
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (Q) { direction : output; signal_type : test_scan_out; }
      ff (IQ, IQN) {
        clocked_on : "CK";
        next_state : "D";
        clear : "!RN";
      }
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }

  cell (OPAQUE_FF_NEG) {
    area : 4.00;
    ff (IQ, IQN) {
      clocked_on : "!CKN";
      next_state : "D";
    }
    pin (D) { direction : input; }
    pin (CKN) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; }
  }

  cell (OPAQUE_SCAN_FF_NEG) {
    area : 5.00;
    ff (IQ, IQN) {
      clocked_on : "!CKN";
      next_state : "(D * !SE) + (SI * SE)";
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; signal_type : test_scan_in; }
    pin (SE) { direction : input; signal_type : test_scan_enable; }
    pin (CKN) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; signal_type : test_scan_out; }
  }

  cell (CELL_DLAT) {
    area : 3.00;
    latch (IQ, IQN) {
      enable : "G";
      data_in : "D";
    }
    pin (D) { direction : input; }
    pin (G) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }

  cell (CELL_ICG) {
    area : 3.60;
    clock_gating_integrated_cell : latch_posedge_precontrol;
    statetable ("E TE CK", "EN") {
      table : " \
        H - L : H : H , \
        - H L : H : H";
    }
    pin (CK) { direction : input; clock_gate_clock_pin : true; }
    pin (E) { direction : input; clock_gate_enable_pin : true; }
    pin (TE) { direction : input; clock_gate_test_pin : true; }
    pin (ECK) { direction : output; clock_gate_out_pin : true; }
  }
}
"""


class TestPhase09LibertyParser(unittest.TestCase):
    """Milestone M011 test suite."""

    def test_parse_liberty_cells_timing_latches_statetable_and_icg(self) -> None:
        parsed = parse_liberty_text(SAMPLE_LIB, filename="vendor.lib")
        self.assertEqual(parsed.library_name, "vendor_tech_typ")
        self.assertEqual(len(parsed.cells), 8)
        by_name = {c.name: c for c in parsed.cells}

        nand = by_name["CELL_A_NAND"]
        self.assertEqual(nand.role, CellRole.NAND)
        self.assertEqual(nand.area, 1.5)
        self.assertEqual(nand.footprint, "nand2")
        self.assertEqual(nand.pins["Y"].timing_arcs[0].related_pin, "A")
        self.assertEqual(nand.pins["Y"].timing_arcs[0].rise_delay, (0.08, 0.12, 0.18))
        self.assertEqual(nand.pins["Y"].timing_arcs[0].fall_delay, (0.07, 0.1, 0.15))

        tbuf = by_name["CELL_B_TBUF"]
        self.assertEqual(tbuf.role, CellRole.TRISTATE)
        self.assertTrue(tbuf.dont_use)
        self.assertEqual(tbuf.pins["Z"].three_state, "!OE")

        dlat = by_name["CELL_DLAT"]
        self.assertEqual(dlat.role, CellRole.DLAT)
        self.assertEqual(dlat.latch_state_pins, ("IQ", "IQN"))

        icg = by_name["CELL_ICG"]
        self.assertEqual(icg.role, CellRole.ICG)
        self.assertIn("statetable", icg.attributes)
        self.assertTrue(icg.pins["CK"].is_clock)
        self.assertTrue(icg.pins["TE"].is_test_enable)

    def test_automatic_dff_to_sdff_pairing_via_ff_and_test_cell(self) -> None:
        parsed = parse_liberty_text(SAMPLE_LIB, filename="vendor.lib")
        by_name = {c.name: c for c in parsed.cells}

        ff_pos = by_name["OPAQUE_FF_POS_R"]
        sff_pos = by_name["OPAQUE_SCAN_FF_POS_R"]
        self.assertEqual(ff_pos.role, CellRole.DFF)
        self.assertEqual(sff_pos.role, CellRole.SDFF)
        self.assertTrue(ff_pos.pins["RN"].is_async_reset)
        self.assertEqual(ff_pos.pins["D"].timing_arcs[0].setup_time, 0.11)
        self.assertTrue(sff_pos.pins["SI"].is_scan_in)
        self.assertTrue(sff_pos.pins["SE"].is_scan_enable)
        self.assertTrue(sff_pos.pins["Q"].is_scan_out)
        self.assertEqual(ff_pos.scan_equiv, "OPAQUE_SCAN_FF_POS_R")
        self.assertEqual(sff_pos.non_scan_equiv, "OPAQUE_FF_POS_R")

        ff_neg = by_name["OPAQUE_FF_NEG"]
        sff_neg = by_name["OPAQUE_SCAN_FF_NEG"]
        self.assertEqual(ff_neg.scan_equiv, "OPAQUE_SCAN_FF_NEG")
        self.assertEqual(sff_neg.non_scan_equiv, "OPAQUE_FF_NEG")

    def test_registry_integration_and_error_spans(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        with tempfile.TemporaryDirectory() as tmpdir:
            lib_path = Path(tmpdir) / "tech.lib"
            lib_path.write_text(SAMPLE_LIB, encoding="utf-8")
            cells = reg.read_liberty(lib_path, library="tech_lib")

        self.assertEqual(len(cells), 8)
        self.assertEqual(reg.get_cell("OPAQUE_FF_POS_R").scan_equiv, "OPAQUE_SCAN_FF_POS_R")  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("CELL_A_NAND").pins["A"].direction, PinDirection.INPUT)  # type: ignore[union-attr]

        with self.assertRaises(LibraryError) as ctx:
            parse_liberty_text('library (bad) {\n  cell (X) {\n    pin (A) { direction : "unterminated\n', filename="bad.lib")
        self.assertEqual(ctx.exception.span.file, "bad.lib")  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
