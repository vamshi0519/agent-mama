"""Phase 62 / Milestone M078 verification tests.

Verifies Tessent ASCII (``.pat`` Ch. 12), Compact Binary (``-binary``), and
Compressed ``.patdb`` archival writers & parsers:
- Emits Ch. 12 ``Header_Data``, ``Setup_Data``, ``Scan_Cell``,
  ``Functional_Chain_Test``, and ``Scan_Test`` sections in ``.pat``.
- Encodes CRC32-verified ``AMAMAPATBIN\\x01`` binary pattern files and detects
  header/CRC corruption.
- Interoperates 1:1 between standalone ``write_patterns -patdb`` / ``read_patterns``
  and ``tsdb_outdir/`` (``write_tsdb_data`` / ``read_tsdb_data``).
- Guarantees identical fault simulation coverage in ``simulate_patterns -source external``
  across ``.pat``, binary, and ``.patdb`` for Stuck-At and Transition flows.
"""

from __future__ import annotations

import gzip
import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import BINARY_MAGIC, parse_ascii_pat_text
from agent_mama.core import FaultClass, FaultStatistics, load_generic_stdcell_library
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase62PatternIoTests(unittest.TestCase):
    """Verify M078 ASCII (.pat), compact binary, and .patdb standalone + TSDB flows."""

    def test_m078_ascii_binary_patdb_formats_tsdb_interop_and_corruption_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "p62_dut.v"
            vp.write_text(
                """
                module p62_dut(clk, a0, a1, b0, b1, y0, y1);
                  input clk, a0, a1, b0, b1;
                  output y0, y1;
                  wire w0, w1, q0, q1;
                  GEN_AND2 u_and (.A(a0), .B(b0), .Y(w0));
                  GEN_OR2  u_or  (.A(a1), .B(b1), .Y(w1));
                  GEN_DFF  u_ff0 (.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_ff1 (.D(w1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_xor (.A(q0), .B(q1), .Y(y0));
                  GEN_NAND2 u_nd (.A(q0), .B(q1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_base = tmp / "p62_setup"
            tsdb_dir = tmp / "tsdb_p62"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design p62_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            pat_ascii = tmp / "p62.pat"
            pat_bin = tmp / "p62.bin"
            pat_db = tmp / "p62.patdb"
            pat_magic_only = tmp / "p62_magic_blob"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    read_verilog "{(tmp / 'p62_setup.vg').as_posix()}"
                    set_current_design p62_dut
                    dofile "{(tmp / 'p62_setup.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    write_patterns "{pat_ascii.as_posix()}" -ascii -replace
                    write_patterns "{pat_bin.as_posix()}" -binary -replace
                    write_patterns "{pat_db.as_posix()}" -patdb -replace
                    write_patterns "{pat_magic_only.as_posix()}" -binary -replace
                    write_tsdb_data -design_id p62_v1
                    """
                )
                orig_cnt = rt.session.pattern_set.pattern_count

                # 1) ASCII Ch. 12 structure checks
                ascii_txt = pat_ascii.read_text(encoding="utf-8")
                for sec in ("Header_Data {", "Setup_Data {", "Scan_Cell {", "Functional_Chain_Test {", "Scan_Test {", "u_ff0", "u_ff1"):
                    self.assertIn(sec, ascii_txt)
                adoc = parse_ascii_pat_text(ascii_txt)
                self.assertEqual(adoc.design_name, "p62_dut")
                self.assertEqual(len(adoc.patterns), orig_cnt)
                self.assertIn("chain_0", adoc.scan_cells)
                self.assertEqual(len(adoc.scan_cells["chain_0"]), 2)

                # 2) Compact binary & gzip .patdb verification
                bin_bytes = pat_bin.read_bytes()
                self.assertTrue(bin_bytes.startswith(BINARY_MAGIC))
                self.assertLess(len(bin_bytes), len(ascii_txt.encode("utf-8")))

                gz_bytes = pat_db.read_bytes()
                self.assertTrue(gz_bytes.startswith(b"\x1f\x8b"))
                self.assertIn("p62_dut", gzip.decompress(gz_bytes).decode("utf-8"))

                # Magic-based extensionless read_patterns auto-detection
                note_magic = rt.eval(f'read_patterns "{pat_magic_only.as_posix()}"')
                self.assertIn("format=BINARY", note_magic)
                self.assertEqual(rt.session.pattern_set.pattern_count, orig_cnt)

                # Overwrite guard without -replace across formats
                for fpath, flg in ((pat_ascii, "-ascii"), (pat_bin, "-binary"), (pat_db, "-patdb")):
                    with self.assertRaises(ConstraintError) as ow_err:
                        rt.eval(f'write_patterns "{fpath.as_posix()}" {flg}')
                    self.assertEqual(ow_err.exception.code, "CONS-004")

                # CRC corruption rejection on binary file
                corrupt_bin = tmp / "corrupt.bin"
                bad_b = bytearray(bin_bytes)
                bad_b[-1] ^= 0xFF
                corrupt_bin.write_bytes(bytes(bad_b))
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{corrupt_bin.as_posix()}" -binary')

                # Signal validation rejection on ASCII .pat
                bad_ascii = tmp / "bad.pat"
                bad_ascii.write_text(ascii_txt.replace("PI_Order ", "PI_Order missing_pin "), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_ascii.as_posix()}" -ascii')

                # TSDB-written .patdb interoperability via standalone read_patterns AND read_design!
                tsdb_patdbs = list(tsdb_dir.rglob("p62_dut.patdb"))
                self.assertTrue(tsdb_patdbs, "Expected TSDB write_tsdb_data to emit logic_test_core .patdb")
                tsdb_note = rt.eval(f'read_patterns "{tsdb_patdbs[0].as_posix()}" -patdb')
                self.assertIn("format=PATDB", tsdb_note)
                self.assertEqual(rt.session.pattern_set.pattern_count, orig_cnt)

                tsdb_res = rt.tsdb.read_design("p62_dut", design_id="p62_v1", cell_registry=rt.cell_registry)
                self.assertIsNotNone(tsdb_res.pattern_set)
                self.assertEqual(tsdb_res.pattern_set.pattern_count, orig_cnt)

    def test_m078_ascii_binary_patdb_round_trip_grading_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "p62_grade.v"
            vp.write_text(
                """
                module p62_grade(clk, a0, a1, b0, b1, y0, y1);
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
            setup_base = tmp / "p62_g_setup"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design p62_grade
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            for ftype in ("stuck", "transition"):
                out_pat = tmp / f"{ftype}.pat"
                out_bin = tmp / f"{ftype}.bin"
                out_db = tmp / f"{ftype}.patdb"
                with TessentShellRuntime() as rt_orig:
                    load_generic_stdcell_library(rt_orig.cell_registry)
                    rt_orig.eval(
                        f"""
                        read_verilog "{(tmp / 'p62_g_setup.vg').as_posix()}"
                        set_current_design p62_grade
                        dofile "{(tmp / 'p62_g_setup.dofile').as_posix()}"
                        set_fault_type {ftype}
                        set_system_mode analysis -ignore_errors
                        create_patterns -auto
                        write_patterns "{out_pat.as_posix()}" -ascii -replace
                        write_patterns "{out_bin.as_posix()}" -binary -replace
                        write_patterns "{out_db.as_posix()}" -patdb -replace
                        delete_faults
                        create_faults
                        simulate_patterns -source internal
                        """
                    )
                    orig_stats = FaultStatistics.from_faults(rt_orig.session.faults)
                    orig_ds = sum(f.equivalent_count for f in rt_orig.session.faults if f.fault_class == FaultClass.DS)
                    orig_pat_cnt = rt_orig.session.pattern_set.pattern_count

                for fpath, expected_fmt in ((out_pat, "ASCII"), (out_bin, "BINARY"), (out_db, "PATDB")):
                    with TessentShellRuntime() as rt_ext:
                        load_generic_stdcell_library(rt_ext.cell_registry)
                        note = rt_ext.eval(
                            f"""
                            read_verilog "{(tmp / 'p62_g_setup.vg').as_posix()}"
                            set_current_design p62_grade
                            dofile "{(tmp / 'p62_g_setup.dofile').as_posix()}"
                            set_fault_type {ftype}
                            set_system_mode analysis -ignore_errors
                            create_faults
                            read_patterns "{fpath.as_posix()}" -external
                            """
                        )
                        self.assertIn(f"format={expected_fmt}", note)
                        self.assertIn("validation=PASS", note)
                        self.assertEqual(rt_ext.session.pattern_set.pattern_count, orig_pat_cnt)

                        rt_ext.eval("simulate_patterns -source external")
                        ext_stats = FaultStatistics.from_faults(rt_ext.session.faults)
                        ext_ds = sum(f.equivalent_count for f in rt_ext.session.faults if f.fault_class == FaultClass.DS)

                        self.assertEqual(ext_ds, orig_ds, f"Mismatch DS for {ftype}/{expected_fmt}")
                        self.assertEqual(ext_stats.detected_faults, orig_stats.detected_faults)
                        self.assertEqual(ext_stats.fault_coverage_pct, orig_stats.fault_coverage_pct)
                        self.assertEqual(ext_stats.test_coverage_pct, orig_stats.test_coverage_pct)


if __name__ == "__main__":
    unittest.main()
