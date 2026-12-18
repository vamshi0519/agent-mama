"""Phase 14 / Milestone M018 verification tests.

Validates Verilog/SV preprocessing (`include, `define/`undef, function-like &
multiline macros, nested `ifdef/`ifndef/`elsif/`else/`endif, `timescale,
`celldefine, synthesis translate_off/on & -pragma_list), -f/-F filelists with
-y/-v/+libext+/+incdir+/+define+, and exact original file/line SourceSpan tracking.
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    parse_filelist,
    preprocess_verilog_files,
    preprocess_verilog_text,
    resolve_design_sources,
)
from agent_mama.errors import ElaborationError, VerilogSyntaxError


class TestPhase14VerilogPreprocessor(unittest.TestCase):
    """Milestone M018 test suite."""

    def test_macros_conditionals_comments_and_pragmas(self) -> None:
        src = """`timescale 1ns/1ps
`define WIDTH 8
`define ADD_ONE(x) ((x) + 1)
`define MULTI_EXPR(a, b) \\
    ((a) & (b))

module top;
`ifdef TESSENT
    wire [`WIDTH-1:0] w = `ADD_ONE(3);
`elsif NEVER_TAKEN
    wire bad_branch;
`else
    wire also_never;
`endif
`ifndef UNDEF_FLAG
    wire ok_ifndef = `MULTI_EXPR(a, b);
`endif
    // synthesis translate_off
    initial $display("ignored `WIDTH");
    // synthesis translate_on
    wire [7:0] keep_str = "literal `WIDTH stays"; // `ifdef NOT_A_DIRECTIVE
    always @(*) begin // synthesis full_case
    end
endmodule
"""
        res = preprocess_verilog_text(src, filename="top.v", macros={"CUSTOM_M": "42"})
        self.assertEqual(res.timescale, "1ns/1ps")
        self.assertIn("TESSENT", res.macros)
        self.assertIn("MGC_TESSENT", res.macros)
        self.assertIn("SYNTHESIS", res.macros)
        self.assertIn("CUSTOM_M", res.macros)
        self.assertIn("wire [8-1:0] w = ((3) + 1);", res.text)
        self.assertIn("wire ok_ifndef = ((a) & (b));", res.text)
        self.assertNotIn("bad_branch", res.text)
        self.assertNotIn("also_never", res.text)
        self.assertNotIn("$display", res.text)
        self.assertIn('"literal `WIDTH stays"', res.text)
        self.assertTrue(any(p.directive == "full_case" for p in res.pragmas))

        # Custom -pragma_list test
        custom = preprocess_verilog_text(
            "wire a;\n// mytool translate_off\ninitial $stop;\n// mytool translate_on\nwire b;\n",
            pragma_list=("mytool",),
        )
        self.assertNotIn("$stop", custom.text)
        self.assertIn("wire b;", custom.text)

    def test_nested_includes_filelist_and_exact_line_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            inc_dir = root / "inc"
            sub_dir = root / "sub"
            lib_dir = root / "lib_cells"
            inc_dir.mkdir()
            sub_dir.mkdir()
            lib_dir.mkdir()

            # Level 2 include
            (inc_dir / "leaf_defs.vh").write_text(
                "// leaf comment\n`define LEAF_VAL 4'hA\nwire leaf_sig = `LEAF_VAL;\n",
                encoding="utf-8",
            )
            # Level 1 include referencing level 2 via +incdir+
            (sub_dir / "mid.vh").write_text(
                "wire mid_before;\n`include \"leaf_defs.vh\"\nwire mid_after;\n",
                encoding="utf-8",
            )
            # Top RTL file
            top_sv = root / "chip_top.sv"
            top_sv.write_text(
                "module chip_top;\n`include \"sub/mid.vh\"\nwire tail = `TOP_FLAG;\nendmodule\n",
                encoding="utf-8",
            )
            # -y library module and -v library file
            (lib_dir / "sub_blk.sv").write_text("module sub_blk; endmodule\n", encoding="utf-8")
            v_lib = root / "prim_lib.v"
            v_lib.write_text("module prim_cell; endmodule\n", encoding="utf-8")

            # Nested -F filelist
            sub_f = sub_dir / "sub.f"
            sub_f.write_text(
                "# sub filelist\n+incdir+../inc\n-y ../lib_cells\n+libext+.sv+.v\n",
                encoding="utf-8",
            )
            os.environ["MAMA_TEST_TOP_MACRO"] = "99"
            try:
                main_f = root / "filelist.f"
                main_f.write_text(
                    "-sv\n-F sub/sub.f\n-v prim_lib.v\n+define+TOP_FLAG=$MAMA_TEST_TOP_MACRO\nchip_top.sv\n",
                    encoding="utf-8",
                )
                cfg = resolve_design_sources(filelists=[main_f], base_dir=root)
            finally:
                os.environ.pop("MAMA_TEST_TOP_MACRO", None)

            self.assertEqual(cfg.format_hint, "sv")
            self.assertEqual(cfg.files, [top_sv.resolve()])
            self.assertEqual(cfg.library_files, [v_lib.resolve()])
            self.assertEqual(cfg.discover_library_module("sub_blk"), (lib_dir / "sub_blk.sv").resolve())
            self.assertEqual(cfg.macros["TOP_FLAG"], "99")

            res = preprocess_verilog_files(cfg)
            lines = res.text.splitlines()
            self.assertIn("wire leaf_sig = 4'hA;", lines)
            self.assertIn("wire tail = 99;", lines)

            # Verify exact line-origin tracking back to leaf_defs.vh line 3 and chip_top.sv line 3!
            leaf_out_line = lines.index("wire leaf_sig = 4'hA;") + 1
            leaf_span = res.resolve_span(leaf_out_line, col=5)
            self.assertEqual(Path(leaf_span.file).name, "leaf_defs.vh")  # type: ignore[arg-type]
            self.assertEqual(leaf_span.line, 3)

            tail_out_line = lines.index("wire tail = 99;") + 1
            tail_span = res.resolve_span(tail_out_line, col=1)
            self.assertEqual(Path(tail_span.file).name, "chip_top.sv")  # type: ignore[arg-type]
            self.assertEqual(tail_span.line, 3)

    def test_error_diagnostics_and_cycle_detection(self) -> None:
        with self.assertRaises(VerilogSyntaxError):
            preprocess_verilog_text("`ifdef A\nwire x;\n", filename="unclosed.v")
        with self.assertRaises(VerilogSyntaxError):
            preprocess_verilog_text("`else\n`endif\n", filename="unmatched.v")
        with self.assertRaises(ElaborationError):
            preprocess_verilog_text('`include "does_not_exist.vh"\n', filename="missing_inc.v")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            a_vh = root / "a.vh"
            b_vh = root / "b.vh"
            a_vh.write_text('`include "b.vh"\n', encoding="utf-8")
            b_vh.write_text('`include "a.vh"\n', encoding="utf-8")
            with self.assertRaises(ElaborationError):
                preprocess_verilog_files([a_vh])

            f1 = root / "a.f"
            f2 = root / "b.f"
            f1.write_text(f"-f {f2}\n", encoding="utf-8")
            f2.write_text(f"-f {f1}\n", encoding="utf-8")
            with self.assertRaises(ElaborationError):
                parse_filelist(f1)


if __name__ == "__main__":
    unittest.main()
