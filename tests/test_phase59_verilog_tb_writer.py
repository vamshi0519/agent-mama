"""Phase 59 / Milestone M075 verification tests.

Verifies the Stage I Verilog Self-Checking Testbench Writer:
- Emits all five coordinated artifacts via ``write_patterns <pat>.v -verilog``
  for both ``-parallel`` and ``-serial`` flows:
  ``<pat>.v``, ``<pat>.v.<N>.vec``, ``<pat>.v.cfg``, ``<pat>.v.po.name``,
  and ``<pat>.v.chain.name``.
- Embeds Tessent simulation plusargs (``STARTPAT``, ``ENDPAT``, ``CHAINTEST``,
  ``END_AFTER_SETUP``, ``SKIP_SETUP``, ``CONFIG``), VCD/FSDB waveform dump
  hooks, Clock Period Monitoring (1% tolerance, ``TESSENT_CLOCK_MONITOR_CYCLES``),
  ``SIM_PARALLEL_MONITOR``, and ``SIM_SHIFT_DEBUG``.
- Enforces pattern slicing (``-Begin``/``-End``), sampling (``-Sample``),
  set filtering (``-pattern_sets``), vector chunking (``-MAXloads``),
  padding (``-NOPadding``/``-PAD0``/``-PAD1``), and overwrite protection
  (``-replace`` / ``CONS-004``).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    VerilogTestbenchBundle,
    VerilogTestbenchOptions,
    write_verilog_testbench,
)
from agent_mama.core import (
    FaultType,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase59VerilogTestbenchWriterTests(unittest.TestCase):
    """Verify M075 self-checking parallel and serial Verilog testbench emission."""

    def test_m075_end_to_end_parallel_and_serial_bundle_emission(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "soc_tb_dut.v"
            vp.write_text(
                """
                module soc_tb_dut(clk, a, b, en, y0, y1);
                  input clk, a, b, en;
                  output y0, y1;
                  wire w0, w1, q0, q1;
                  GEN_AND2 u_and (.A(a), .B(b), .Y(w0));
                  GEN_OR2  u_or  (.A(a), .B(en), .Y(w1));
                  GEN_DFF  u_ff0 (.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_ff1 (.D(w1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_xor (.A(q0), .B(q1), .Y(y0));
                  GEN_BUF  u_buf (.A(q1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "soc_setup"
            param_path = tmp / "sim_monitors.param"
            param_path.write_text(
                """
                SIM_TIMESCALE = 1ns/10ps;
                SIM_DUMPFILE_PATH = "waves/m075.vcd";
                SIM_CLOCK_MONITOR = ON;
                SIM_PARALLEL_MONITOR = ON;
                SIM_SHIFT_DEBUG = ON;
                """,
                encoding="utf-8",
            )

            # Stage G scan insertion & ATPG setup emission
            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design soc_tb_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            # Stage H ATPG -> Stage I Phase 59 Parallel & Serial Verilog Testbenches
            par_v = tmp / "pat_parallel.v"
            ser_v = tmp / "pat_serial.v"
            with TessentShellRuntime() as rt_pat:
                load_generic_stdcell_library(rt_pat.cell_registry)
                rt_pat.eval(
                    f"""
                    read_verilog "{(tmp / 'soc_setup.vg').as_posix()}"
                    set_current_design soc_tb_dut
                    dofile "{(tmp / 'soc_setup.dofile').as_posix()}"
                    set_parameter_file "{param_path.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    """
                )
                self.assertGreaterEqual(rt_pat.session.pattern_set.pattern_count, 2)

                rt_pat.eval(f'write_patterns "{par_v.as_posix()}" -verilog -parallel -replace')
                rt_pat.eval(f'write_patterns "{ser_v.as_posix()}" -verilog -serial -MAXloads 2 -replace')

            # Verify all 5 parallel bundle artifacts
            par_vec0 = Path(f"{par_v}.0.vec")
            par_cfg = Path(f"{par_v}.cfg")
            par_po = Path(f"{par_v}.po.name")
            par_ch = Path(f"{par_v}.chain.name")
            for p in (par_v, par_vec0, par_cfg, par_po, par_ch):
                self.assertTrue(p.is_file(), f"Missing parallel testbench artifact: {p}")

            par_src = par_v.read_text(encoding="utf-8")
            self.assertIn("`timescale 1ns/10ps", par_src)
            self.assertIn("module soc_tb_dut_tb;", par_src)
            self.assertIn("soc_tb_dut dut (", par_src)
            self.assertIn("parameter SERIAL_MODE = 0;", par_src)
            self.assertIn("parameter integer TESSENT_CLOCK_MONITOR_CYCLES = 10;", par_src)
            for plusarg in ("STARTPAT=%d", "ENDPAT=%d", "CHAINTEST", "END_AFTER_SETUP", "SKIP_SETUP", "CONFIG=%s"):
                self.assertIn(plusarg, par_src)
            self.assertIn('$dumpfile("waves/m075.vcd");', par_src)
            self.assertIn("[CLK_MON]", par_src)
            self.assertIn("[PARALLEL_MON]", par_src)
            self.assertIn("[SHIFT_DEBUG]", par_src)
            self.assertIn("TEST PASSED", par_src)

            par_cfg_txt = par_cfg.read_text(encoding="utf-8")
            self.assertIn("TOP_MODULE = soc_tb_dut", par_cfg_txt)
            self.assertIn("MODE = parallel", par_cfg_txt)
            self.assertIn("CLOCK_PERIODS = clk:100.000", par_cfg_txt)
            self.assertIn("CLOCK_TOLERANCE_PCT = 1.0", par_cfg_txt)
            self.assertIn("PO_NAME_FILE = pat_parallel.v.po.name", par_cfg_txt)
            self.assertIn("CHAIN_NAME_FILE = pat_parallel.v.chain.name", par_cfg_txt)

            po_txt = par_po.read_text(encoding="utf-8")
            self.assertIn("y0", po_txt)
            self.assertIn("y1", po_txt)
            ch_txt = par_ch.read_text(encoding="utf-8")
            self.assertIn("u_ff0", ch_txt)
            self.assertIn("u_ff1", ch_txt)

            # Verify serial bundle + MAXloads multi-chunk split
            ser_vec0 = Path(f"{ser_v}.0.vec")
            ser_vec1 = Path(f"{ser_v}.1.vec")
            ser_cfg = Path(f"{ser_v}.cfg")
            self.assertTrue(ser_v.is_file())
            self.assertTrue(ser_vec0.is_file())
            self.assertTrue(ser_vec1.is_file())
            self.assertIn("parameter SERIAL_MODE = 1;", ser_v.read_text(encoding="utf-8"))
            self.assertIn("MODE = serial", ser_cfg.read_text(encoding="utf-8"))
            self.assertIn("pat_serial.v.1.vec", ser_cfg.read_text(encoding="utf-8"))
            self.assertIn("BEGIN_VECTOR", ser_vec0.read_text(encoding="utf-8"))

    def test_m075_pattern_sets_slicing_sampling_padding_and_guards(self) -> None:
        pats = PatternSet(
            name="m075_unit_dut",
            fault_type=FaultType.SA0,
            pi_order=("clk", "a", "b", "scan_in", "spare"),
            po_order=("y", "scan_out"),
            chain_order=("ch0", "ch1"),
            patterns=[
                Pattern(0, PatternType.CHAIN_TEST, "00010", "01", {"ch0": "0101", "ch1": "10"}, {"ch0": "0101", "ch1": "10"}),
                Pattern(1, PatternType.BASIC_SCAN, "01000", "10", {"ch0": "11", "ch1": "0"}, {"ch0": "01", "ch1": "1"}),
                Pattern(2, PatternType.BASIC_SCAN, "01100", "0X", {"ch0": "1010", "ch1": "11"}, {"ch0": "1100", "ch1": "01"}),
                Pattern(3, PatternType.LOC_TRANSITION, "00100", "11", {"ch0": "001", "ch1": "1"}, {"ch0": "010", "ch1": "0"}),
                Pattern(4, PatternType.BASIC_SCAN, "01010", "01", {"ch0": "1111", "ch1": "01"}, {"ch0": "0000", "ch1": "10"}),
            ],
        )
        modes = [
            ScanMode(
                name="internal",
                chains=[
                    ScanChain(name="ch0", scan_in="scan_in", scan_out="scan_out", scan_enable="se"),
                    ScanChain(name="ch1", scan_in="si1", scan_out="so1", scan_enable="se"),
                ],
            )
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # 1) Layer-2 direct check: -pattern_sets scan, -Begin 1, -End 3, -Sample 2 -> indices 1 and 3 of scan set (patterns 2 and 4)
            p_scan_sliced = tmp / "sliced_pad1.v"
            bundle = write_verilog_testbench(
                pats,
                verilog_path=p_scan_sliced,
                options=VerilogTestbenchOptions(
                    serial=True,
                    begin=1,
                    end=3,
                    sample=2,
                    pattern_sets=("scan",),
                    padding="pad1",
                    max_loads=1,
                    exclude_unused=("spare",),
                    replace=True,
                ),
                scan_modes=modes,
            )
            self.assertIsInstance(bundle, VerilogTestbenchBundle)
            self.assertEqual(bundle.pattern_count, 2)
            self.assertEqual(bundle.chain_pattern_count, 0)
            self.assertEqual(bundle.scan_pattern_count, 2)
            self.assertEqual(len(bundle.vec_paths), 2)
            self.assertEqual(bundle.padding, "pad1")

            v0 = bundle.vec_paths[0].read_text(encoding="utf-8")
            v1 = bundle.vec_paths[1].read_text(encoding="utf-8")
            self.assertIn("BEGIN_VECTOR id=2", v0)
            self.assertIn("LOAD ch1 1111", v0)  # '11' padded with '1' to target_len=4
            self.assertIn("BEGIN_VECTOR id=4", v1)
            self.assertIn("LOAD ch1 0111", v1)  # '01' padded with '1' to target_len=4
            self.assertNotIn("reg spare;", bundle.verilog_path.read_text(encoding="utf-8"))

            # Existing file overwrite guard without -replace -> CONS-004
            with self.assertRaises(ConstraintError) as ow_err:
                write_verilog_testbench(
                    pats,
                    verilog_path=p_scan_sliced,
                    options=VerilogTestbenchOptions(replace=False),
                )
            self.assertEqual(ow_err.exception.code, "CONS-004")

            # 2) Shell CLI check: -pattern_sets chain and -NOPadding / -PAD0, mutually exclusive flags
            unit_v = tmp / "m075_unit_dut.v"
            unit_v.write_text(
                "module m075_unit_dut(clk, a, b, scan_in, spare, y, scan_out);\n"
                "  input clk, a, b, scan_in, spare;\n"
                "  output y, scan_out;\n"
                "  assign y = a & b;\n"
                "  assign scan_out = scan_in;\n"
                "endmodule\n",
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{unit_v.as_posix()}"
                    set_current_design m075_unit_dut
                    set_system_mode analysis -ignore_errors
                    """
                )
                rt.session.pattern_set = pats
                rt.session.scan_modes = {"internal": modes[0]}

                ch_v = tmp / "chain_nopad.v"
                rt.eval(f'write_patterns "{ch_v.as_posix()}" -verilog -parallel -pattern_sets chain -NOPadding -replace')
                ch_vec0 = Path(f"{ch_v}.0.vec").read_text(encoding="utf-8")
                self.assertIn("BEGIN_VECTOR id=0", ch_vec0)
                self.assertIn("LOAD ch1 10\n", ch_vec0)
                self.assertNotIn("BEGIN_VECTOR id=1", ch_vec0)

                pad0_v = tmp / "scan_pad0.v"
                rt.eval(f'write_patterns "{pad0_v.as_posix()}" -verilog -serial -pattern_sets scan -Begin 0 -End 0 -PAD0 -replace')
                pad0_vec0 = Path(f"{pad0_v}.0.vec").read_text(encoding="utf-8")
                self.assertIn("BEGIN_VECTOR id=1", pad0_vec0)
                self.assertIn("LOAD ch0 1100", pad0_vec0)
                self.assertIn("LOAD ch1 0000", pad0_vec0)

                with self.assertRaises(TessentCommandError):
                    rt.eval(f'write_patterns "{pad0_v.as_posix()}" -verilog -PAD0 -PAD1 -replace')
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'write_patterns "{pad0_v.as_posix()}" -verilog -parallel -serial -replace')


if __name__ == "__main__":
    unittest.main()
