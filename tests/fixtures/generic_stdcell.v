`timescale 1ns/1ps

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
