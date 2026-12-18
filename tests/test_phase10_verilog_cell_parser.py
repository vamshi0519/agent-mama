"""Phase 10 / Milestone M012 verification tests.

Validates parsing of `celldefine/`endcelldefine Verilog cell modules,
combinational and sequential UDP primitives, gate primitives, continuous assign,
specify timing arcs, behavioral always @(posedge ...) models, and
load_simulation_library_sources integration.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    CellLibraryRegistry,
    CellRole,
    load_simulation_library_sources,
    parse_verilog_cell_text,
)
from agent_mama.errors import LibraryError

SAMPLE_VERILOG_LIB = """
`timescale 1ns/1ps

primitive udp_mux2 (out, a, b, sel);
    output out;
    input a, b, sel;
    table
        // a b sel : out
           0 ?  0  : 0;
           1 ?  0  : 1;
           ? 0  1  : 0;
           ? 1  1  : 1;
           0 0  x  : 0;
           1 1  x  : 1;
    endtable
endprimitive

primitive udp_dff_r (q, d, clk, clr);
    output q;
    reg q;
    input d, clk, clr;
    initial q = 1'b0;
    table
        // d  clk   clr : q : q+
           ?   ?     0  : ? : 0;
           0  (01)   1  : ? : 0;
           1  (01)   1  : ? : 1;
           ?  (10)   1  : ? : -;
           *   ?     1  : ? : -;
    endtable
endprimitive

`celldefine
module VCELL_NAND2 (Y, A, B);
    output Y;
    input A, B;
    wire w0;
    and u_and (w0, A, B);
    not u_not (Y, w0);
    specify
        (A => Y) = (0.08, 0.09);
        (B => Y) = (0.09, 0.10);
    endspecify
endmodule

module VCELL_TBUF (input A, input OE, output Y);
    bufif1 (Y, A, OE);
endmodule

module VCELL_UDP_DFFR (input D, input CK, input RN, output Q);
    udp_dff_r u0 (Q, D, CK, RN);
    specify
        (posedge CK => (Q +: D)) = (0.15, 0.18);
        $setup(D, posedge CK, 0.12);
    endspecify
endmodule

module VCELL_BEHAV_SDFF (input D, input SI, input SE, input CK, input RN, output reg Q);
    always @(posedge CK or negedge RN) begin
        if (!RN)
            Q <= 1'b0;
        else if (SE)
            Q <= SI;
        else
            Q <= D;
    end
endmodule

module VCELL_BEHAV_DLAT (input D, input G, output reg Q);
    always @(G or D) begin
        if (G)
            Q <= D;
    end
endmodule
`endcelldefine
"""


class TestPhase10VerilogCellParser(unittest.TestCase):
    """Milestone M012 test suite."""

    def test_parse_udps_celldefine_specify_and_behavioral_models(self) -> None:
        parsed = parse_verilog_cell_text(SAMPLE_VERILOG_LIB, filename="sim_cells.v")
        self.assertEqual(parsed.metadata["timescale"], "1ns/1ps")
        self.assertEqual(set(parsed.udps.keys()), {"udp_mux2", "udp_dff_r"})
        self.assertEqual(
            parsed.celldefine_modules,
            {"VCELL_NAND2", "VCELL_TBUF", "VCELL_UDP_DFFR", "VCELL_BEHAV_SDFF", "VCELL_BEHAV_DLAT"},
        )

        udp_mux = parsed.udps["udp_mux2"]
        self.assertFalse(udp_mux.is_sequential)
        self.assertEqual(len(udp_mux.rows), 6)

        udp_dff = parsed.udps["udp_dff_r"]
        self.assertTrue(udp_dff.is_sequential)
        self.assertEqual(udp_dff.initial_value, "1'b0")
        self.assertEqual(udp_dff.rows[1].inputs, ("0", "(01)", "1"))
        self.assertEqual(udp_dff.rows[1].current_state, "?")
        self.assertEqual(udp_dff.rows[1].next_state, "0")

        by_name = {c.name: c for c in parsed.cells}

        nand = by_name["VCELL_NAND2"]
        self.assertEqual(nand.role, CellRole.NAND)
        self.assertEqual(len(nand.pins["Y"].timing_arcs), 2)
        self.assertEqual(nand.pins["Y"].timing_arcs[0].rise_delay, (0.08, 0.08, 0.08))

        tbuf = by_name["VCELL_TBUF"]
        self.assertEqual(tbuf.role, CellRole.TRISTATE)
        self.assertEqual(tbuf.pins["Y"].three_state, "!(OE)")
        self.assertTrue(tbuf.pins["OE"].is_output_enable)

        udff = by_name["VCELL_UDP_DFFR"]
        self.assertEqual(udff.role, CellRole.DFF)
        self.assertTrue(udff.pins["CK"].is_clock)
        self.assertEqual(udff.pins["D"].timing_arcs[0].setup_time, 0.12)
        self.assertEqual(udff.pins["Q"].timing_arcs[0].rise_delay, (0.15, 0.15, 0.15))

        sdff = by_name["VCELL_BEHAV_SDFF"]
        self.assertEqual(sdff.role, CellRole.SDFF)
        self.assertTrue(sdff.is_scan)
        self.assertTrue(sdff.pins["CK"].is_clock)
        self.assertTrue(sdff.pins["RN"].is_async_reset)
        self.assertTrue(sdff.pins["SI"].is_scan_in)
        self.assertTrue(sdff.pins["SE"].is_scan_enable)
        self.assertTrue(sdff.pins["Q"].is_scan_out)
        self.assertIn("behavioral_always", sdff.attributes)

        dlat = by_name["VCELL_BEHAV_DLAT"]
        self.assertEqual(dlat.role, CellRole.DLAT)

    def test_set_simulation_library_sources_and_errors(self) -> None:
        reg = CellLibraryRegistry()
        with tempfile.TemporaryDirectory() as tmpdir:
            vfile = Path(tmpdir) / "sim_cells.v"
            vfile.write_text(SAMPLE_VERILOG_LIB, encoding="utf-8")
            loaded = load_simulation_library_sources(reg, [vfile], library="sim_lib")
            self.assertEqual(len(loaded), 5)
            self.assertEqual(reg.get_cell("VCELL_BEHAV_SDFF").role, CellRole.SDFF)  # type: ignore[union-attr]
            self.assertEqual(reg.get_cell("VCELL_NAND2").role, CellRole.NAND)  # type: ignore[union-attr]

            with self.assertRaises(LibraryError):
                load_simulation_library_sources(reg, [Path(tmpdir) / "missing.v"])

        with self.assertRaises(LibraryError) as ctx:
            parse_verilog_cell_text("primitive bad(q, a); table 0 : 0;", filename="bad_udp.v")
        self.assertEqual(ctx.exception.span.file, "bad_udp.v")  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
