"""Phase 61 / Milestone M077 verification tests.

Verifies WGL (Wave Generation Language) writer and round-trip parser:
- Emits complete WGL (``waveform``, ``signal``, ``timeplate``, ``scanchain``,
  ``pattern``, ``vector``, ``end ;``) in both ``-parallel`` (``scanstate``)
  and ``-serial`` (cycle-unrolled shift vectors) modes.
- Validates signal declarations, chain lengths, and vector/shift widths on
  ``read_patterns``.
- Verifies exact fault-simulation coverage parity when reloading ``-parallel``
  and ``-serial`` WGL via ``read_patterns`` and grading via
  ``simulate_patterns -source external`` (Stuck-At & Transition).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import parse_wgl_text
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    load_generic_stdcell_library,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase61WglIoTests(unittest.TestCase):
    """Verify M077 WGL parallel/serial export, read_patterns validation, and grading parity."""

    def test_m077_wgl_parallel_and_serial_structure_and_validation_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "wgl_dut.v"
            vp.write_text(
                """
                module wgl_dut(clk, a, b, sel, y0, y1);
                  input clk, a, b, sel;
                  output y0, y1;
                  wire w0, w1, q0, q1;
                  GEN_AND2 u_and (.A(a), .B(b), .Y(w0));
                  GEN_OR2  u_or  (.A(b), .B(sel), .Y(w1));
                  GEN_DFF  u_ff0 (.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_ff1 (.D(w1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_xor (.A(q0), .B(q1), .Y(y0));
                  GEN_BUF  u_buf (.A(q1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_base = tmp / "wgl_setup"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design wgl_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            wgl_par = tmp / "pat_par.wgl"
            wgl_ser = tmp / "pat_ser.wgl"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    read_verilog "{(tmp / 'wgl_setup.vg').as_posix()}"
                    set_current_design wgl_dut
                    dofile "{(tmp / 'wgl_setup.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    write_patterns "{wgl_par.as_posix()}" -wgl -parallel -replace
                    write_patterns "{wgl_ser.as_posix()}" -wgl -serial -replace
                    """
                )
                par_txt = wgl_par.read_text(encoding="utf-8")
                ser_txt = wgl_ser.read_text(encoding="utf-8")

                for txt in (par_txt, ser_txt):
                    for kw in ("waveform wgl_dut ;", "timeunit ", "signal", "timeplate tp_default period", "scanchain ", "pattern wgl_dut_pat", "vector (", "end ;"):
                        self.assertIn(kw, txt)

                self.assertIn("scanstate ", par_txt)
                self.assertIn("BEGIN_SERIAL_SHIFT", ser_txt)
                self.assertIn("timeplate tp_shift", ser_txt)

                doc_par = parse_wgl_text(par_txt)
                doc_ser = parse_wgl_text(ser_txt)
                pat_cnt = rt.session.pattern_set.pattern_count
                self.assertEqual(doc_par.wgl_mode, "parallel")
                self.assertEqual(doc_par.total_vector_rows, pat_cnt)
                self.assertEqual(doc_ser.wgl_mode, "serial")
                self.assertGreater(doc_ser.total_vector_rows, pat_cnt)
                self.assertEqual(len(doc_ser.patterns), pat_cnt)

                # Overwrite guard without -replace
                with self.assertRaises(ConstraintError) as ow_err:
                    rt.eval(f'write_patterns "{wgl_par.as_posix()}" -wgl')
                self.assertEqual(ow_err.exception.code, "CONS-004")

                # Validation 1: Unknown signal name
                bad_sig = tmp / "bad_sig.wgl"
                bad_sig.write_text(par_txt.replace("signal\n", "signal\n  unknown_pin : input,\n"), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_sig.as_posix()}" -wgl')

                # Validation 2: Vector PI width mismatch
                bad_vec = tmp / "bad_vec.wgl"
                bad_vec.write_text(par_txt.replace('vector (tp_default) := [ "', 'vector (tp_default) := [ "01', 1), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_vec.as_posix()}" -wgl')

                # Validation 3: Wrong scanchain cell count
                bad_ch = tmp / "bad_ch.wgl"
                bad_ch.write_text(par_txt.replace("u_ff0 , u_ff1", "u_ff0 , u_ff1 , extra_ff"), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_ch.as_posix()}" -wgl')

    def test_m077_round_trip_parallel_and_serial_wgl_grading_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "wgl_grade.v"
            vp.write_text(
                """
                module wgl_grade(clk, a0, a1, b0, b1, y0, y1);
                  input clk, a0, a1, b0, b1;
                  output y0, y1;
                  wire n0, n1, q0, q1;
                  GEN_AND2 u_a (.A(a0), .B(b0), .Y(n0));
                  GEN_OR2  u_o (.A(a1), .B(b1), .Y(n1));
                  GEN_DFF  u_f0(.D(n0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1(.D(n1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_x (.A(q0), .B(q1), .Y(y0));
                  GEN_NAND2 u_n(.A(q0), .B(q1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_base = tmp / "wgl_grade_setup"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design wgl_grade
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            for ftype, mode_flag in (
                ("stuck", "-parallel"),
                ("stuck", "-serial"),
                ("transition", "-serial"),
            ):
                wgl_path = tmp / f"{ftype}_{mode_flag.strip('-')}.wgl"
                with TessentShellRuntime() as rt_orig:
                    load_generic_stdcell_library(rt_orig.cell_registry)
                    rt_orig.eval(
                        f"""
                        read_verilog "{(tmp / 'wgl_grade_setup.vg').as_posix()}"
                        set_current_design wgl_grade
                        dofile "{(tmp / 'wgl_grade_setup.dofile').as_posix()}"
                        set_fault_type {ftype}
                        set_system_mode analysis -ignore_errors
                        create_patterns -auto
                        write_patterns "{wgl_path.as_posix()}" -wgl {mode_flag} -replace
                        delete_faults
                        create_faults
                        simulate_patterns -source internal
                        """
                    )
                    orig_stats = FaultStatistics.from_faults(rt_orig.session.faults)
                    orig_ds = sum(f.equivalent_count for f in rt_orig.session.faults if f.fault_class == FaultClass.DS)
                    orig_pat_cnt = rt_orig.session.pattern_set.pattern_count

                with TessentShellRuntime() as rt_ext:
                    load_generic_stdcell_library(rt_ext.cell_registry)
                    load_note = rt_ext.eval(
                        f"""
                        read_verilog "{(tmp / 'wgl_grade_setup.vg').as_posix()}"
                        set_current_design wgl_grade
                        dofile "{(tmp / 'wgl_grade_setup.dofile').as_posix()}"
                        set_fault_type {ftype}
                        set_system_mode analysis -ignore_errors
                        create_faults
                        read_patterns "{wgl_path.as_posix()}" -external
                        """
                    )
                    self.assertIn("validation=PASS", load_note)
                    self.assertIn(f"WGL-{mode_flag.strip('-')}", load_note)
                    self.assertEqual(rt_ext.session.pattern_set.pattern_count, orig_pat_cnt)

                    rt_ext.eval("simulate_patterns -source external")
                    ext_stats = FaultStatistics.from_faults(rt_ext.session.faults)
                    ext_ds = sum(f.equivalent_count for f in rt_ext.session.faults if f.fault_class == FaultClass.DS)

                    self.assertEqual(ext_ds, orig_ds)
                    self.assertEqual(ext_stats.detected_faults, orig_stats.detected_faults)
                    self.assertEqual(ext_stats.fault_coverage_pct, orig_stats.fault_coverage_pct)
                    self.assertEqual(ext_stats.test_coverage_pct, orig_stats.test_coverage_pct)


if __name__ == "__main__":
    unittest.main()
