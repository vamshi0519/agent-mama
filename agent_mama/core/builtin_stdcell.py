"""Reference Open-Format Generic Standard-Cell Library Generator (Test Fixture / Opt-In Helper).

Layer 1 module: provides clean, open-format ``.tcelllib``, Liberty ``.lib``, and
Verilog/UDP ``.v`` standard-cell definitions for unit tests and optional
quick-start evaluation. Production DFT flows never auto-load this module; users
always supply their own libraries via ``read_cell_library`` / ``read_liberty``.
"""

from __future__ import annotations

from pathlib import Path

from agent_mama.core.liberty_parser import parse_liberty_text
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import CellDef
from agent_mama.core.tcelllib_parser import parse_tcelllib_text
from agent_mama.core.verilog_cell_parser import parse_verilog_cell_text
from agent_mama.errors import LibraryError

GENERIC_TCELLLIB_TEXT = """// Generic Open-Format Reference Tessent Cell Library (.tcelllib)
library_format_version = "2022.4";

dft_cell_selection {
    buf = GEN_BUF;
    inv = GEN_INV;
    and2 = GEN_AND2;
    or2 = GEN_OR2;
    nand2 = GEN_NAND2;
    nor2 = GEN_NOR2;
    xor2 = GEN_XOR2;
    xnor2 = GEN_XNOR2;
    mux2 = GEN_MUX2;
    tie0 = GEN_TIE0;
    tie1 = GEN_TIE1;
    icg = GEN_ICG;
    lockup_latch = GEN_LOCKUP_L;
    lockup_flop = GEN_LOCKUP_F;
}

model GEN_TIE0 (Y) (
    cell_type = tie0;
    area = 0.4;
    output (Y) ( function = "0"; )
)

model GEN_TIE1 (Y) (
    cell_type = tie1;
    area = 0.4;
    output (Y) ( function = "1"; )
)

model GEN_BUF (A, Y) (
    cell_type = buf;
    area = 0.8;
    input (A) ()
    output (Y) ( function = "A"; )
)

model GEN_INV (A, Y) (
    cell_type = inv;
    area = 0.6;
    input (A) ()
    output (Y) ( function = "!A"; )
)

model GEN_AND2 (A, B, Y) (
    cell_type = and;
    area = 1.2;
    input (A, B) ()
    output (Y) ( function = "A & B"; )
)

model GEN_OR2 (A, B, Y) (
    cell_type = or;
    area = 1.2;
    input (A, B) ()
    output (Y) ( function = "A | B"; )
)

model GEN_NAND2 (A, B, Y) (
    cell_type = nand;
    area = 1.0;
    input (A, B) ()
    output (Y) ( function = "!(A & B)"; )
)

model GEN_NOR2 (A, B, Y) (
    cell_type = nor;
    area = 1.0;
    input (A, B) ()
    output (Y) ( function = "!(A | B)"; )
)

model GEN_XOR2 (A, B, Y) (
    cell_type = xor;
    area = 1.8;
    input (A, B) ()
    output (Y) ( function = "A ^ B"; )
)

model GEN_XNOR2 (A, B, Y) (
    cell_type = xnor;
    area = 1.8;
    input (A, B) ()
    output (Y) ( function = "!(A ^ B)"; )
)

model GEN_MUX2 (A, B, S, Y) (
    cell_type = mux;
    area = 2.0;
    input (A, B, S) ()
    output (Y) ( function = "(!S & A) | (S & B)"; )
)

model GEN_TBUF (A, OE, Y) (
    cell_type = tristate;
    area = 1.8;
    input (A) ()
    input (OE) ( output_enable; )
    inout (Y) (
        function = "A";
        three_state = "!OE";
    )
)

model GEN_DFF (D, CK, Q) (
    cell_type = dff;
    area = 3.5;
    input (D) ()
    input (CK) ( clock : rise; )
    output (Q) ( primitive = _dff (1'b0, 1'b0, CK, D, Q, QN); )
)

model GEN_DFF_R (D, CK, RN, Q) (
    cell_type = dff;
    area = 4.0;
    input (D) ()
    input (CK) ( clock : rise; )
    input (RN) ( reset : active_low; )
    output (Q) ( primitive = _dff (1'b0, !RN, CK, D, Q, QN); )
)

model GEN_DFF_SR (D, CK, SN, RN, Q) (
    cell_type = dff;
    area = 4.5;
    input (D) ()
    input (CK) ( clock : rise; )
    input (SN) ( set : active_low; )
    input (RN) ( reset : active_low; )
    output (Q) ( primitive = _dff (!SN, !RN, CK, D, Q, QN); )
)

model GEN_DFF_N (D, CKN, Q) (
    cell_type = dff;
    area = 3.6;
    input (D) ()
    input (CKN) ( clock : fall; )
    output (Q) ( primitive = _dff (1'b0, 1'b0, !CKN, D, Q, QN); )
)

model GEN_SDFF (D, SI, SE, CK, Q) (
    cell_type = sdff;
    area = 4.8;
    input (D, SI, SE) ()
    input (CK) ( clock : rise; )
    output (Q) ( primitive = _dff (1'b0, 1'b0, CK, IQ, Q, QN); )
    scan_definition (
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
        non_scan_equiv = GEN_DFF;
    )
)

model GEN_SDFF_R (D, SI, SE, CK, RN, Q) (
    cell_type = sdff;
    area = 5.2;
    input (D, SI, SE) ()
    input (CK) ( clock : rise; )
    input (RN) ( reset : active_low; )
    output (Q) ( primitive = _dff (1'b0, !RN, CK, IQ, Q, QN); )
    scan_definition (
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
        non_scan_equiv = GEN_DFF_R;
    )
)

model GEN_SDFF_SR (D, SI, SE, CK, SN, RN, Q) (
    cell_type = sdff;
    area = 5.8;
    input (D, SI, SE) ()
    input (CK) ( clock : rise; )
    input (SN) ( set : active_low; )
    input (RN) ( reset : active_low; )
    output (Q) ( primitive = _dff (!SN, !RN, CK, IQ, Q, QN); )
    scan_definition (
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
        non_scan_equiv = GEN_DFF_SR;
    )
)

model GEN_SDFF_N (D, SI, SE, CKN, Q) (
    cell_type = sdff;
    area = 4.9;
    input (D, SI, SE) ()
    input (CKN) ( clock : fall; )
    output (Q) ( primitive = _dff (1'b0, 1'b0, !CKN, IQ, Q, QN); )
    scan_definition (
        type = mux_scan;
        scan_in = SI;
        scan_enable = SE;
        scan_out = Q;
        non_scan_equiv = GEN_DFF_N;
    )
)

model GEN_DLAT (D, G, Q) (
    cell_type = dlat;
    area = 2.6;
    input (D, G) ()
    output (Q) ( primitive = _dlat (1'b0, 1'b0, G, D, Q, QN); )
)

model GEN_LOCKUP_L (D, EN, Q) (
    cell_type = lockup_latch;
    area = 2.2;
    input (D, EN) ()
    output (Q) ( primitive = _dlat (1'b0, 1'b0, !EN, D, Q, QN); )
)

model GEN_LOCKUP_F (D, CK, Q) (
    cell_type = lockup_flop;
    area = 3.6;
    input (D) ()
    input (CK) ( clock : fall; )
    output (Q) ( primitive = _dff (1'b0, 1'b0, !CK, D, Q, QN); )
)

model GEN_ICG (CK, E, TE, ECK) (
    cell_type = icg;
    clock_gating_integrated_cell = "latch_posedge_precontrol";
    input (CK) ( clock : rise; )
    input (E) ()
    input (TE) ( test_enable; )
    output (ECK) ()
)
"""

GENERIC_LIBERTY_TEXT = """/* Generic Open-Format Reference Liberty Library */
library (generic_stdcell) {
  delay_model : table_lookup;

  cell (GEN_TIE0) { area : 0.4; pin (Y) { direction : output; function : "0"; } }
  cell (GEN_TIE1) { area : 0.4; pin (Y) { direction : output; function : "1"; } }
  cell (GEN_BUF) {
    area : 0.8; cell_footprint : "buf";
    pin (A) { direction : input; }
    pin (Y) { direction : output; function : "A"; timing () { related_pin : "A"; intrinsic_rise : 0.05; intrinsic_fall : 0.05; } }
  }
  cell (GEN_INV) {
    area : 0.6; cell_footprint : "inv";
    pin (A) { direction : input; }
    pin (Y) { direction : output; function : "!A"; timing () { related_pin : "A"; intrinsic_rise : 0.04; intrinsic_fall : 0.04; } }
  }
  cell (GEN_AND2) {
    area : 1.2; cell_footprint : "and2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "A & B"; }
  }
  cell (GEN_OR2) {
    area : 1.2; cell_footprint : "or2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "A | B"; }
  }
  cell (GEN_NAND2) {
    area : 1.0; cell_footprint : "nand2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "!(A & B)"; }
  }
  cell (GEN_NOR2) {
    area : 1.0; cell_footprint : "nor2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "!(A | B)"; }
  }
  cell (GEN_XOR2) {
    area : 1.8; cell_footprint : "xor2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "A ^ B"; }
  }
  cell (GEN_XNOR2) {
    area : 1.8; cell_footprint : "xnor2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (Y) { direction : output; function : "!(A ^ B)"; }
  }
  cell (GEN_MUX2) {
    area : 2.0; cell_footprint : "mux2";
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (S) { direction : input; }
    pin (Y) { direction : output; function : "(!S & A) | (S & B)"; }
  }
  cell (GEN_TBUF) {
    area : 1.8; cell_footprint : "tbuf";
    pin (A) { direction : input; }
    pin (OE) { direction : input; }
    pin (Y) { direction : output; function : "A"; three_state : "!OE"; }
  }
  cell (GEN_DFF) {
    area : 3.5; cell_footprint : "dff";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "D"; }
    pin (D) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_DFF_R) {
    area : 4.0; cell_footprint : "dffr";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "D"; clear : "!RN"; }
    pin (D) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_DFF_N) {
    area : 3.6; cell_footprint : "dffn";
    ff (IQ, IQN) { clocked_on : "!CKN"; next_state : "D"; }
    pin (D) { direction : input; }
    pin (CKN) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_SDFF) {
    area : 4.8; cell_footprint : "dff";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "(D * !SE) + (SI * SE)"; }
    test_cell () {
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (Q) { direction : output; signal_type : test_scan_out; }
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_SDFF_R) {
    area : 5.2; cell_footprint : "dffr";
    ff (IQ, IQN) { clocked_on : "CK"; next_state : "(D * !SE) + (SI * SE)"; clear : "!RN"; }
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
  }
  cell (GEN_SDFF_N) {
    area : 4.9; cell_footprint : "dffn";
    ff (IQ, IQN) { clocked_on : "!CKN"; next_state : "(D * !SE) + (SI * SE)"; }
    test_cell () {
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (Q) { direction : output; signal_type : test_scan_out; }
    }
    pin (D) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CKN) { direction : input; clock : true; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_DLAT) {
    area : 2.6;
    latch (IQ, IQN) { enable : "G"; data_in : "D"; }
    pin (D) { direction : input; }
    pin (G) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (GEN_ICG) {
    area : 3.0;
    clock_gating_integrated_cell : latch_posedge_precontrol;
    pin (CK) { direction : input; clock_gate_clock_pin : true; }
    pin (E) { direction : input; clock_gate_enable_pin : true; }
    pin (TE) { direction : input; clock_gate_test_pin : true; }
    pin (ECK) { direction : output; clock_gate_out_pin : true; }
  }
}
"""

GENERIC_VERILOG_TEXT = """`timescale 1ns/1ps

primitive gen_udp_dff_r (q, d, clk, clr);
    output q;
    reg q;
    input d, clk, clr;
    initial q = 1'b0;
    table
        ? ? 0 : ? : 0;
        0 (01) 1 : ? : 0;
        1 (01) 1 : ? : 1;
        ? (10) 1 : ? : -;
        * ? 1 : ? : -;
    endtable
endprimitive

`celldefine
module GEN_TIE0 (output Y);
    assign Y = 1'b0;
endmodule

module GEN_TIE1 (output Y);
    assign Y = 1'b1;
endmodule

module GEN_BUF (input A, output Y);
    buf (Y, A);
    specify
        (A => Y) = (0.05, 0.05);
    endspecify
endmodule

module GEN_INV (input A, output Y);
    not (Y, A);
    specify
        (A => Y) = (0.04, 0.04);
    endspecify
endmodule

module GEN_AND2 (input A, input B, output Y);
    and (Y, A, B);
endmodule

module GEN_OR2 (input A, input B, output Y);
    or (Y, A, B);
endmodule

module GEN_NAND2 (input A, input B, output Y);
    nand (Y, A, B);
endmodule

module GEN_NOR2 (input A, input B, output Y);
    nor (Y, A, B);
endmodule

module GEN_XOR2 (input A, input B, output Y);
    xor (Y, A, B);
endmodule

module GEN_XNOR2 (input A, input B, output Y);
    xnor (Y, A, B);
endmodule

module GEN_MUX2 (input A, input B, input S, output Y);
    assign Y = (!S & A) | (S & B);
endmodule

module GEN_TBUF (input A, input OE, output Y);
    bufif1 (Y, A, OE);
endmodule

module GEN_DFF_R (input D, input CK, input RN, output Q);
    gen_udp_dff_r u0 (Q, D, CK, RN);
    specify
        (posedge CK => (Q +: D)) = (0.14, 0.16);
        $setup(D, posedge CK, 0.10);
    endspecify
endmodule

module GEN_SDFF_R (input D, input SI, input SE, input CK, input RN, output reg Q);
    always @(posedge CK or negedge RN) begin
        if (!RN)
            Q <= 1'b0;
        else if (SE)
            Q <= SI;
        else
            Q <= D;
    end
endmodule

module GEN_DLAT (input D, input G, output reg Q);
    always @(G or D) begin
        if (G)
            Q <= D;
    end
endmodule
`endcelldefine
"""


def render_generic_tcelllib() -> str:
    """Return reference open-format ``.tcelllib`` library source text."""
    return GENERIC_TCELLLIB_TEXT


def render_generic_liberty() -> str:
    """Return reference open-format Liberty ``.lib`` library source text."""
    return GENERIC_LIBERTY_TEXT


def render_generic_verilog() -> str:
    """Return reference open-format Verilog/UDP ``.v`` library source text."""
    return GENERIC_VERILOG_TEXT


def write_reference_fixtures(output_dir: str | Path) -> dict[str, Path]:
    """Write ``generic_stdcell.{tcelllib,lib,v}`` fixtures to ``output_dir``."""
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    paths = {
        "tcelllib": root / "generic_stdcell.tcelllib",
        "liberty": root / "generic_stdcell.lib",
        "verilog": root / "generic_stdcell.v",
    }
    paths["tcelllib"].write_text(GENERIC_TCELLLIB_TEXT, encoding="utf-8")
    paths["liberty"].write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
    paths["verilog"].write_text(GENERIC_VERILOG_TEXT, encoding="utf-8")
    return paths


def load_generic_stdcell_library(
    registry: CellLibraryRegistry,
    *,
    fmt: str = "tcelllib",
    library: str = "generic_stdcell",
) -> list[CellDef]:
    """Explicit opt-in helper loading the generic reference cells into ``registry``."""
    fmt_l = fmt.strip().lower()
    if fmt_l == "tcelllib":
        parsed = parse_tcelllib_text(GENERIC_TCELLLIB_TEXT, library=library, filename="<generic.tcelllib>")
        registry.import_dft_cell_selections(parsed.dft_cell_selections)
        return registry.register_cells(parsed.cells, library=library)
    if fmt_l == "liberty":
        parsed_lib = parse_liberty_text(GENERIC_LIBERTY_TEXT, library=library, filename="<generic.lib>")
        return registry.register_cells(parsed_lib.cells, library=library)
    if fmt_l == "verilog":
        parsed_v = parse_verilog_cell_text(GENERIC_VERILOG_TEXT, library=library, filename="<generic.v>")
        return registry.register_cells(parsed_v.cells, library=library)
    raise LibraryError(f"Unsupported generic stdcell format '{fmt}'.", code="LIB-071")


__all__ = [
    "GENERIC_LIBERTY_TEXT",
    "GENERIC_TCELLLIB_TEXT",
    "GENERIC_VERILOG_TEXT",
    "load_generic_stdcell_library",
    "render_generic_liberty",
    "render_generic_tcelllib",
    "render_generic_verilog",
    "write_reference_fixtures",
]
