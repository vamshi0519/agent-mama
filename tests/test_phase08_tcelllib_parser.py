"""Phase 08 / Milestone M010 verification tests.

Validates the .tcelllib lexer and recursive-descent parser across models,
cell_type, scan_definition, input/output/inout, intern/primitive networks,
assertions, bus_keeper, dft_cell_selection, and CellLibraryRegistry loading.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    CellRole,
    PinDirection,
    parse_tcelllib_text,
    register_tcelllib_parser,
)
from agent_mama.errors import LibraryError

SAMPLE_TCELLLIB = """
// Tessent sample cell library covering both (...) and {...} styles
library_format_version = "2022.4";

dft_cell_selection {
    buf = MY_BUF_X1;
    inv = MY_INV_X1;
    lockup_latch = MY_LATCH_LOCK;
}

model MY_INV_X1 (A, Y) (
    cell_type = inv;
    area = 1.0;
    input (A) ()
    output (Y) (
        function = !A;
    )
)

/* Primitive-driven NAND2 without explicit cell_type */
model OPAQUE_NAND2 (P0, P1, ZN) {
    area = 1.5;
    input (P0, P1) {}
    intern (w_and) {
        primitive = _and (P0, P1, w_and);
    }
    output (ZN) {
        primitive = _inv (w_and, ZN);
    }
}

model MY_DFF_R (D, CK, RN, Q) (
    cell_type = dff;
    area = 4.0;
    input (D) ()
    input (CK) ( clock : rise; )
    input (RN) ( reset : active_low; )
    output (Q) (
        primitive = _dff (1'b0, !RN, CK, D, Q, QN);
    )
)

model MY_SDFF_R (D, SI, SE, CK, RN, Q) {
    area = 5.5;
    input (D) {}
    input (SI) {}
    input (SE) {}
    input (CK) { clock = rise; }
    input (RN) { reset = active_low; }
    output (Q) {
        primitive = _dff (1'b0, !RN, CK, IQ, Q, QN);
    }
    scan_definition {
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
        non_scan_equiv = MY_DFF_R;
    }
    assert_shift (SE == 1);
    assert_capture (RN == 1);
    assert_pattern (!(SE && !RN));
}

model MY_TRISTATE_BK (A, OE, Y) (
    input (A) ()
    input (OE) ( output_enable; )
    inout (Y) (
        three_state = !OE;
        function = A;
    )
    bus_keeper (Y);
)

model MY_ICG (CK, E, TE, ECK) {
    cell_type = icg;
    clock_gating_integrated_cell = latch_posedge_precontrol;
    input (CK) { clock; }
    input (E) {}
    input (TE) { test_enable; }
    output (ECK) {}
}
"""


class TestPhase08TcelllibParser(unittest.TestCase):
    """Milestone M010 test suite."""

    def test_parse_models_scan_definitions_assertions_and_primitives(self) -> None:
        parsed = parse_tcelllib_text(SAMPLE_TCELLLIB, library="std_tcell", filename="std.tcelllib")
        self.assertEqual(parsed.metadata["library_format_version"], "2022.4")
        self.assertEqual(
            parsed.dft_cell_selections,
            {"buf": ["MY_BUF_X1"], "inv": ["MY_INV_X1"], "lockup_latch": ["MY_LATCH_LOCK"]},
        )
        self.assertEqual(len(parsed.cells), 6)

        by_name = {c.name: c for c in parsed.cells}

        inv = by_name["MY_INV_X1"]
        self.assertEqual(inv.role, CellRole.INV)
        self.assertEqual(inv.pins["Y"].function, "!A")
        self.assertIsNotNone(inv.span)

        # Primitive intern+output chain synthesizes boolean function for classifier.
        nand = by_name["OPAQUE_NAND2"]
        self.assertEqual(len(nand.primitives), 2)
        self.assertIsNotNone(nand.pins["ZN"].function)

        dff = by_name["MY_DFF_R"]
        self.assertTrue(dff.pins["CK"].is_clock)
        self.assertTrue(dff.pins["RN"].is_async_reset)
        self.assertTrue(dff.is_sequential)

        sdff = by_name["MY_SDFF_R"]
        self.assertTrue(sdff.is_scan)
        self.assertTrue(sdff.is_sequential)
        self.assertEqual(sdff.non_scan_equiv, "MY_DFF_R")
        self.assertEqual(sdff.attributes["scan_type"], "mux_scan")
        self.assertTrue(sdff.pins["SI"].is_scan_in)
        self.assertTrue(sdff.pins["SE"].is_scan_enable)
        self.assertTrue(sdff.pins["Q"].is_scan_out)
        self.assertEqual(len(sdff.assertions), 3)
        self.assertIn("assert_shift: SE == 1", sdff.assertions)
        self.assertIn("assert_capture: RN == 1", sdff.assertions)
        self.assertIn("assert_pattern:", sdff.assertions[2])

        tri = by_name["MY_TRISTATE_BK"]
        self.assertTrue(tri.pins["OE"].is_output_enable)
        self.assertEqual(tri.pins["Y"].direction, PinDirection.INOUT)
        self.assertEqual(tri.pins["Y"].three_state, "!OE")
        self.assertTrue(tri.attributes["bus_keeper"])

        icg = by_name["MY_ICG"]
        self.assertEqual(icg.role, CellRole.ICG)
        self.assertTrue(icg.pins["TE"].is_test_enable)

    def test_registry_integration_and_classification(self) -> None:
        reg = CellLibraryRegistry()
        register_tcelllib_parser(reg)
        with tempfile.TemporaryDirectory() as tmpdir:
            lib_path = Path(tmpdir) / "sample.tcelllib"
            lib_path.write_text(SAMPLE_TCELLLIB, encoding="utf-8")
            cells = reg.read_cell_library(lib_path, library="sample_lib")

        self.assertEqual(len(cells), 6)
        self.assertEqual(reg.get_cell("OPAQUE_NAND2").role, CellRole.NAND)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("MY_SDFF_R").role, CellRole.SDFF)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("MY_TRISTATE_BK").role, CellRole.TRISTATE)  # type: ignore[union-attr]
        self.assertEqual(reg.get_cell("MY_ICG").role, CellRole.ICG)  # type: ignore[union-attr]

    def test_lexer_and_parser_error_spans(self) -> None:
        with self.assertRaises(LibraryError) as ctx1:
            parse_tcelllib_text("/* unterminated comment", filename="bad.tcelllib")
        self.assertEqual(ctx1.exception.span.file, "bad.tcelllib")  # type: ignore[union-attr]
        self.assertEqual(ctx1.exception.span.line, 1)  # type: ignore[union-attr]

        with self.assertRaises(LibraryError) as ctx2:
            parse_tcelllib_text("model BAD (A, Y) (\n  input (A\n)", filename="bad2.tcelllib")
        self.assertIsNotNone(ctx2.exception.span)


if __name__ == "__main__":
    unittest.main()
