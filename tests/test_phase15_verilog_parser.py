"""Phase 15 / Milestone M019 verification tests.

Validates Verilog/SV tokenizer and AST parser across ANSI/non-ANSI RTL,
generate blocks, case/for/if/always*, concatenations/replications, structural
netlists with escaped identifiers and sliced port connections, 10k-instance
netlist scale, and original-file SourceSpan syntax diagnostics.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from agent_mama.core import (
    AlwaysBlock,
    BinaryExpr,
    CaseStmt,
    ConcatExpr,
    ContinuousAssign,
    GateInstantiation,
    GenerateCase,
    GenerateFor,
    GenerateIf,
    IdentExpr,
    ModuleInstantiation,
    RepeatExpr,
    SliceExpr,
    parse_verilog_sources,
    parse_verilog_text,
    preprocess_verilog_files,
)
from agent_mama.errors import VerilogSyntaxError

SAMPLE_RTL_SV = """
module rtl_block #(
    parameter WIDTH = 8,
    parameter ENABLE_PIPE = 1
) (
    input  logic             clk,
    input  logic             rst_n,
    input  logic [WIDTH-1:0] din,
    input  logic [1:0]       sel,
    output logic [WIDTH-1:0] dout
);
    localparam ZERO = 0;
    logic [WIDTH-1:0] stage1, comb_bus;

    assign comb_bus = { {4{1'b0}}, din[3 +: 4] } + (sel == 2'b01 ? 8'h0F : 8'h00);

    always_comb begin
        casex (sel)
            2'b1?: stage1 = ~comb_bus;
            2'b01: stage1 = comb_bus << 1;
            default: stage1 = {WIDTH{1'b0}};
        endcase
    end

    always_ff @(posedge clk or negedge rst_n) begin : ff_proc
        if (!rst_n)
            dout <= '0;
        else
            dout <= stage1;
    end

    genvar i;
    generate
        if (ENABLE_PIPE) begin : gen_pipe
            for (i = 0; i < 2; i = i + 1) begin : gen_lane
                BUF u_lane (.A(stage1[i]), .Y());
            end
        end else begin : gen_bypass
            assign dout[0] = stage1[0];
        end

        case (WIDTH)
            8: wire w_mode8;
            default: wire w_mode_other;
        endcase
    endgenerate
endmodule
"""

SAMPLE_NETLIST_NON_ANSI = """
module gate_top (clk, bus_in, bus_out);
    input clk;
    input [3:0] bus_in;
    output [1:0] bus_out;
    wire \\n_esc/0 , \\n_esc[1] ;
    supply0 vss;

    and u_g0 (\\n_esc/0 , bus_in[0], bus_in[1]);
    MY_CELL #(.MODE(1)) \\u_core/ff[0] (
        .CK(clk),
        .D({bus_in[3:2], 2'b01}),
        .Q(\\n_esc[1] ),
        .OPEN()
    );
    MY_BUF u_b0 (.A(\\n_esc/0 ), .Y(bus_out[0])),
           u_b1 (.A(\\n_esc[1] ), .Y(bus_out[1]));
    MY_DFF u_arr [1:0] (.D(bus_in[1:0]), .Q(bus_out));
endmodule
"""


class TestPhase15VerilogParser(unittest.TestCase):
    """Milestone M019 test suite."""

    def test_parse_ansi_rtl_always_case_generate_and_expressions(self) -> None:
        ast = parse_verilog_text(SAMPLE_RTL_SV, filename="rtl_block.sv")
        self.assertEqual(len(ast.modules), 1)
        mod = ast.modules[0]
        self.assertEqual(mod.name, "rtl_block")
        self.assertEqual([p.name for p in mod.params], ["WIDTH", "ENABLE_PIPE", "ZERO"])
        self.assertEqual([p.name for p in mod.ports], ["clk", "rst_n", "din", "sel", "dout"])

        assigns = [x for x in mod.items if isinstance(x, ContinuousAssign)]
        self.assertEqual(len(assigns), 1)
        self.assertIsInstance(assigns[0].rhs, BinaryExpr)
        self.assertIsInstance(assigns[0].rhs.left, ConcatExpr)
        self.assertIsInstance(assigns[0].rhs.left.parts[0], RepeatExpr)
        self.assertIsInstance(assigns[0].rhs.left.parts[1], SliceExpr)
        self.assertEqual(assigns[0].rhs.left.parts[1].mode, "+:")

        always_blocks = [x for x in mod.items if isinstance(x, AlwaysBlock)]
        self.assertEqual(len(always_blocks), 2)
        self.assertEqual(always_blocks[0].kind, "always_comb")
        self.assertIsInstance(always_blocks[0].body.stmts[0], CaseStmt)
        self.assertEqual(always_blocks[1].kind, "always_ff")
        self.assertEqual(len(always_blocks[1].sensitivity), 2)

        gen_ifs = [x for x in mod.items if isinstance(x, GenerateIf)]
        self.assertEqual(len(gen_ifs), 1)
        self.assertIsInstance(gen_ifs[0].then_items[0], GenerateFor)
        gen_cases = [x for x in mod.items if isinstance(x, GenerateCase)]
        self.assertEqual(len(gen_cases), 1)

    def test_non_ansi_structural_netlist_escaped_ids_and_sliced_ports(self) -> None:
        ast = parse_verilog_text(SAMPLE_NETLIST_NON_ANSI, filename="gate_top.v")
        mod = ast.modules[0]
        self.assertEqual([p.name for p in mod.ports], ["clk", "bus_in", "bus_out"])

        gates = [x for x in mod.items if isinstance(x, GateInstantiation)]
        self.assertEqual(len(gates), 1)
        self.assertEqual(gates[0].gate_type, "and")
        self.assertIsInstance(gates[0].args[0], IdentExpr)
        self.assertTrue(gates[0].args[0].is_escaped)
        self.assertEqual(gates[0].args[0].name, "n_esc/0")

        insts = [x for x in mod.items if isinstance(x, ModuleInstantiation)]
        self.assertEqual(len(insts), 4)
        esc_inst = insts[0]
        self.assertEqual(esc_inst.inst_name, "u_core/ff[0]")
        self.assertEqual(esc_inst.param_overrides[0].port_name, "MODE")
        d_conn = next(c for c in esc_inst.connections if c.port_name == "D")
        self.assertIsInstance(d_conn.expr, ConcatExpr)
        self.assertIsInstance(d_conn.expr.parts[0], SliceExpr)
        open_conn = next(c for c in esc_inst.connections if c.port_name == "OPEN")
        self.assertIsNone(open_conn.expr)

        arr_inst = insts[3]
        self.assertIsNotNone(arr_inst.range_expr)

    def test_large_10k_gate_netlist_parse_performance(self) -> None:
        lines = ["module huge_netlist (input clk, input [7:0] bus, output y);", "  wire [9999:0] n;"]
        for i in range(10000):
            lines.append(
                f"  NAND2X1 \\u_gate/{i} (.A(bus[{i % 8}]), .B(n[{max(0, i - 1)}]), .Y(n[{i}]));"
            )
        lines.append("  assign y = n[9999];")
        lines.append("endmodule")
        src = "\n".join(lines)

        t0 = time.perf_counter()
        ast = parse_verilog_text(src, filename="huge.vg")
        elapsed = time.perf_counter() - t0
        insts = [x for x in ast.modules[0].items if isinstance(x, ModuleInstantiation)]
        self.assertEqual(len(insts), 10000)
        self.assertLess(elapsed, 3.0)

    def test_preprocessed_span_mapping_and_syntax_error_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            hdr = root / "bad_hdr.vh"
            hdr.write_text("wire ok;\nassign broken = ;\n", encoding="utf-8")
            top = root / "top.v"
            top.write_text('module top;\n`include "bad_hdr.vh"\nendmodule\n', encoding="utf-8")

            pre = preprocess_verilog_files([top])
            with self.assertRaises(VerilogSyntaxError) as err_ctx:
                parse_verilog_sources(pre)
            span = err_ctx.exception.span
            self.assertIsNotNone(span)
            assert span is not None
            self.assertEqual(Path(span.file).name, "bad_hdr.vh")  # type: ignore[arg-type]
            self.assertEqual(span.line, 2)

        with self.assertRaises(VerilogSyntaxError):
            parse_verilog_text("module m; wire x;", filename="missing_end.v")
        with self.assertRaises(VerilogSyntaxError):
            parse_verilog_text("module m; assign y = {}; endmodule", filename="empty_concat.v")


if __name__ == "__main__":
    unittest.main()
