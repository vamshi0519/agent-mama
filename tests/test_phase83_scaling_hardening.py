"""Phase 83 (M105) Performance Profiling, 10k+ Gate Scaling & Error Hardening Tests."""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from agent_mama.core import load_generic_stdcell_library
from agent_mama.core.elaborator import elaborate_verilog_design
from agent_mama.errors import ElaborationError, TessentCommandError
from agent_mama.shell.commands_visualizer import build_visualizer_snapshot
from agent_mama.shell.dispatcher import CommandDispatcher


def _build_10k_gate_scan_verilog(num_stages: int = 600, gates_per_stage: int = 16) -> str:
    """Generate a deterministic >10,000-gate sequential Verilog netlist."""
    # 600 stages * (16 comb gates + 1 DFF) = 10,200+ cell instances
    lines = [
        "module top_10k (clk, rst_n, in0, in1, out0, out1);",
        "  input clk, rst_n, in0, in1;",
        "  output out0, out1;",
    ]
    for s in range(num_stages):
        lines.append(f"  wire q_{s};")
        for g in range(gates_per_stage):
            lines.append(f"  wire w_{s}_{g};")

    for s in range(num_stages):
        prev = "in0" if s == 0 else f"q_{s - 1}"
        for g in range(gates_per_stage):
            a = prev if g == 0 else f"w_{s}_{g - 1}"
            b = f"q_{(s + g + 1) % num_stages}" if g % 2 == 0 else f"q_{(s + g + 3) % num_stages}"
            ctype = ("GEN_AND2", "GEN_OR2", "GEN_XOR2", "GEN_NAND2")[g % 4]
            lines.append(f"  {ctype} u_c_{s}_{g} (.A({a}), .B({b}), .Y(w_{s}_{g}));")
        lines.append(f"  GEN_DFF u_ff_{s} (.CK(clk), .D(w_{s}_{gates_per_stage - 1}), .Q(q_{s}));")

    lines.append(f"  GEN_BUF u_out0 (.A(q_{num_stages - 1}), .Y(out0));")
    lines.append(f"  GEN_INV u_out1 (.A(q_{num_stages - 2}), .Y(out1));")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def _build_deep_comb_chain_verilog(depth: int = 1250) -> str:
    """Generate a >1200-deep combinational chain to verify no RecursionError."""
    lines = [
        "module deep_chain (a, y);",
        "  input a;",
        "  output y;",
    ]
    for i in range(depth):
        lines.append(f"  wire n_{i};")
    for i in range(depth):
        src = "a" if i == 0 else f"n_{i - 1}"
        lines.append(f"  GEN_BUF u_b_{i} (.A({src}), .Y(n_{i}));")
    lines.append(f"  GEN_BUF u_out (.A(n_{depth - 1}), .Y(y));")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


class Phase83ScalingHardeningTests(unittest.TestCase):
    def test_m105_10k_plus_gate_end_to_end_scan_atpg_sim_and_lod(self) -> None:
        v_text = _build_10k_gate_scan_verilog(num_stages=200, gates_per_stage=50)
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            v_path = tdir / "top_10k.v"
            v_path.write_text(v_text, encoding="utf-8")

            disp = CommandDispatcher()
            load_generic_stdcell_library(disp.cell_registry)
            t0 = time.perf_counter()

            # 1. DFT scan insertion + shift simulation on 10k+ gates
            for cmd in (
                "set_context dft -scan",
                f"read_verilog {v_path.as_posix()}",
                "set_current_design top_10k",
                "add_clocks 0 clk -period 100",
                "create_scan_chain_family fam0 -chain_count 8",
                "set_system_mode analysis -ignore_errors",
                "insert_test_logic -scan on",
            ):
                disp.dispatch(cmd)
            self.assertIsNotNone(disp.session.flat_model)
            self.assertGreaterEqual(disp.session.flat_model.gate_count, 10000)

            # 2. Visualizer snapshot LOD on 10k+ gates
            snap = build_visualizer_snapshot(disp)
            flat = snap["schematic"]["flat"]
            self.assertGreaterEqual(flat["total_gates"], 10000)
            self.assertTrue(flat["lod_truncated"])
            self.assertLessEqual(len(flat["nodes"]), 200)

            # 3. ATPG setup + create_faults + create_patterns -auto
            atpg_base = (tdir / "top_10k_atpg").as_posix()
            for cmd in (
                f"write_atpg_setup {atpg_base} -verilog -replace",
                "set_context patterns -scan -force",
                f"read_verilog {atpg_base}.vg",
                "set_current_design top_10k",
                f"dofile {atpg_base}.dofile",
                "set_random_patterns on -batch_size 4 -max_passes 1 -seed 7",
                "set_atpg_limits -abort_limit 5 -patterns 4 -cpu_time 3 -x_fill 0",
                "set_system_mode analysis -ignore_errors",
                "create_faults",
                "create_patterns -auto",
            ):
                disp.dispatch(cmd)
            self.assertIsNotNone(disp.session.pattern_set)
            self.assertGreater(len(disp.session.pattern_set.patterns), 0)

            # 4. Write Verilog testbenches & run Parallel + Serial simulation
            tb_par = (tdir / "tb_10k_par.v").as_posix()
            tb_ser = (tdir / "tb_10k_ser.v").as_posix()
            disp.dispatch(f"write_patterns {tb_par} -verilog -replace -parallel")
            disp.dispatch(f"write_patterns {tb_ser} -verilog -replace -serial")
            par_out = disp.dispatch(f"run_testbench_simulations {tb_par}")
            ser_out = disp.dispatch(f"run_testbench_simulations {tb_ser}")
            self.assertIn("no error", par_out.lower())
            self.assertIn("no error", ser_out.lower())

            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 120.0, f"10k+ gate flow exceeded 120s budget: {elapsed:.2f}s")

    def test_deep_combinational_chain_no_recursion_error(self) -> None:
        v_text = _build_deep_comb_chain_verilog(depth=1250)
        elab = elaborate_verilog_design(v_text, top_module="deep_chain")
        self.assertFalse(any(d.kind == "comb_loop" for d in elab.diagnostics))

    def test_error_hardening_invalid_regex_and_missing_files(self) -> None:
        disp = CommandDispatcher()
        v_text = _build_deep_comb_chain_verilog(depth=10)
        with tempfile.TemporaryDirectory() as tmp:
            v_path = Path(tmp) / "small.v"
            v_path.write_text(v_text, encoding="utf-8")
            for cmd in (
                "set_context dft -scan",
                f"read_verilog {v_path.as_posix()}",
                "set_current_design deep_chain",
            ):
                disp.dispatch(cmd)
            with self.assertRaises(TessentCommandError) as ctx:
                disp.dispatch("search_instances -regex {[unclosed}")
            self.assertIn("Invalid regular expression", str(ctx.exception))

            with self.assertRaises(ElaborationError):
                disp.dispatch("read_verilog /nonexistent/path/missing_design.v")

            with self.assertRaises(TessentCommandError):
                disp.dispatch("open_hdl_viewer /nonexistent/path/missing_file.v")


if __name__ == "__main__":
    unittest.main()
