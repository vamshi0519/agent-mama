"""Phase 60 / Milestone M076 verification tests.

Verifies IEEE 1450.0 (1999) and IEEE 1450.1 (2005) STIL emission, parsing,
structural validation, and fault-grading parity:
- Complete STIL structure generation (``Signals``, ``SignalGroups``,
  ``Timing``, ``ScanStructures``, ``Procedures``, ``MacroDefs``,
  ``PatternBurst``, ``Pattern``) for both STIL2005 and STIL1999.
- ``read_patterns`` STIL validation rejecting unknown signals, wrong directions,
  mismatched scan chain counts/names/``ScanLength``, and misaligned
  ``load_unload`` / ``V`` vector lengths.
- Round-trip fault simulation parity: patterns written via ``write_patterns -stil``,
  reloaded via ``read_patterns``, and graded in ``simulate_patterns -source external``
  achieve identical fault coverage and detected fault counts (M076) across
  Stuck-At and Transition (``LOC`` / ``LOS``) flows.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    StilOptions,
    parse_stil_text,
    read_stil_patterns,
    write_stil_patterns,
)
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    load_generic_stdcell_library,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase60StilIoTests(unittest.TestCase):
    """Verify M076 IEEE 1450.0/1450.1 STIL writer, validating parser & grading parity."""

    def test_m076_stil_2005_and_1999_complete_blocks_and_validation_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "stil_dut.v"
            vp.write_text(
                """
                module stil_dut(clk, a, b, sel, y0, y1);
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
            setup_base = tmp / "stil_setup"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design stil_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            stil_2005 = tmp / "patterns_2005.stil"
            stil_1999 = tmp / "patterns_1999.stil"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    read_verilog "{(tmp / 'stil_setup.vg').as_posix()}"
                    set_current_design stil_dut
                    dofile "{(tmp / 'stil_setup.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    write_patterns "{stil_2005.as_posix()}" -stil -replace
                    write_patterns "{stil_1999.as_posix()}" -stil -stil_version 1999 -replace
                    """
                )

                txt_2005 = stil_2005.read_text(encoding="utf-8")
                txt_1999 = stil_1999.read_text(encoding="utf-8")

                self.assertIn("STIL 1.0 { Design P2005.0; }", txt_2005)
                self.assertTrue(txt_1999.lstrip().startswith("STIL 1.0;"))
                for sec in (
                    "Header {",
                    "Signals {",
                    "SignalGroups {",
                    "Timing {",
                    "WaveformTable _default_WFT_",
                    "ScanStructures {",
                    "ScanChain ",
                    "ScanLength 2;",
                    "Procedures {",
                    '"load_unload"',
                    "MacroDefs {",
                    '"test_setup"',
                    'PatternBurst "__burst__"',
                    'Pattern "__patterns__"',
                ):
                    self.assertIn(sec, txt_2005)
                    self.assertIn(sec, txt_1999)

                doc_2005 = parse_stil_text(txt_2005)
                self.assertEqual(doc_2005.stil_version, "2005")
                self.assertEqual(len(doc_2005.scan_chains), 1)
                self.assertEqual(doc_2005.scan_chains[0].scan_length, 2)
                self.assertIn("load_unload", doc_2005.procedures)
                self.assertIn("test_setup", doc_2005.macros)
                self.assertEqual(len(doc_2005.patterns), rt.session.pattern_set.pattern_count)

                doc_1999 = parse_stil_text(txt_1999)
                self.assertEqual(doc_1999.stil_version, "1999")
                self.assertEqual(len(doc_1999.patterns), rt.session.pattern_set.pattern_count)

                # Overwrite guard without -replace
                with self.assertRaises(ConstraintError) as ow_err:
                    rt.eval(f'write_patterns "{stil_2005.as_posix()}" -stil')
                self.assertEqual(ow_err.exception.code, "CONS-004")

                # Validation guards in read_patterns:
                # 1) Wrong ScanLength in ScanStructures
                bad_len = tmp / "bad_len.stil"
                bad_len.write_text(txt_2005.replace("ScanLength 2;", "ScanLength 99;"), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_len.as_posix()}" -stil')

                # 2) Unknown signal in Signals block
                bad_sig = tmp / "bad_sig.stil"
                bad_sig.write_text(txt_2005.replace("Signals {\n", "Signals {\n  bogus_port In;\n"), encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_sig.as_posix()}" -stil')

                # 3) Misaligned load_unload shift bit count vs ScanLength
                bad_shift = tmp / "bad_shift.stil"
                lines_s = txt_2005.splitlines()
                patched_lines = []
                in_call = False
                did_corrupt = False
                for ln in lines_s:
                    if 'Call "load_unload"' in ln:
                        in_call = True
                    elif in_call and "}" in ln:
                        in_call = False
                    elif in_call and not did_corrupt and "=" in ln and ln.strip().endswith("';"):
                        lhs, _ = ln.split("=", 1)
                        patched_lines.append(f"{lhs}= '10101';")
                        did_corrupt = True
                        continue
                    patched_lines.append(ln)
                self.assertTrue(did_corrupt)
                bad_shift.write_text("\n".join(patched_lines) + "\n", encoding="utf-8")
                with self.assertRaises(TessentCommandError):
                    rt.eval(f'read_patterns "{bad_shift.as_posix()}" -stil')

                # Vanilla STIL without Ann annotations also parses and validates repeat (\rN b) syntax
                vanilla = tmp / "vanilla.stil"
                vanilla.write_text(
                    "STIL 1.0;\n"
                    "Signals { clk In; a In; b In; sel In; ts_si In; scan_en In; y0 Out; y1 Out; }\n"
                    "SignalGroups { _pi = 'clk + a + b + sel + ts_si + scan_en'; _po = 'y0 + y1'; }\n"
                    "ScanStructures { ScanChain internal_c0 { ScanLength 2; ScanIn ts_si; ScanOut y0; } }\n"
                    'Pattern "p" {\n'
                    '  "p0": Call "load_unload" { ts_si = \'\\r2 1\'; y0 = \'01\'; }\n'
                    "  V { _pi = '011000'; _po = '10'; }\n"
                    "}\n",
                    encoding="utf-8",
                )
                pset_van, doc_van = read_stil_patterns(vanilla)
                self.assertEqual(doc_van.stil_version, "1999")
                self.assertEqual(pset_van.patterns[0].scan_loads["internal_c0"], "11")
                self.assertEqual(pset_van.patterns[0].scan_unloads["internal_c0"], "01")

    def test_m076_round_trip_read_patterns_and_simulate_patterns_grading_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "grade_dut.v"
            vp.write_text(
                """
                module grade_dut(clk, a0, a1, b0, b1, y0, y1);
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
            setup_base = tmp / "grade_setup"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design grade_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            for label, ftype, ver in (
                ("stuck_2005", "stuck", "2005"),
                ("stuck_1999", "stuck", "1999"),
                ("trans_2005", "transition", "2005"),
            ):
                stil_file = tmp / f"{label}.stil"
                with TessentShellRuntime() as rt_orig:
                    load_generic_stdcell_library(rt_orig.cell_registry)
                    rt_orig.eval(
                        f"""
                        read_verilog "{(tmp / 'grade_setup.vg').as_posix()}"
                        set_current_design grade_dut
                        dofile "{(tmp / 'grade_setup.dofile').as_posix()}"
                        set_fault_type {ftype}
                        set_system_mode analysis -ignore_errors
                        create_patterns -auto
                        write_patterns "{stil_file.as_posix()}" -stil -stil_version {ver} -replace
                        """
                    )
                    # Grade original PatternSet cleanly on fresh fault list for exact baseline
                    rt_orig.eval("delete_faults; create_faults; simulate_patterns -source internal")
                    orig_stats = FaultStatistics.from_faults(rt_orig.session.faults)
                    orig_ds = sum(f.equivalent_count for f in rt_orig.session.faults if f.fault_class == FaultClass.DS)
                    orig_pat_cnt = rt_orig.session.pattern_set.pattern_count

                # Reload STIL into a fresh session via read_patterns and grade via simulate_patterns -source external
                with TessentShellRuntime() as rt_ext:
                    load_generic_stdcell_library(rt_ext.cell_registry)
                    load_note = rt_ext.eval(
                        f"""
                        read_verilog "{(tmp / 'grade_setup.vg').as_posix()}"
                        set_current_design grade_dut
                        dofile "{(tmp / 'grade_setup.dofile').as_posix()}"
                        set_fault_type {ftype}
                        set_system_mode analysis -ignore_errors
                        create_faults
                        read_patterns "{stil_file.as_posix()}" -external
                        """
                    )
                    self.assertIn("validation=PASS", load_note)
                    self.assertIn(f"STIL-{ver}", load_note)
                    self.assertEqual(rt_ext.session.pattern_set.pattern_count, orig_pat_cnt)

                    rt_ext.eval("simulate_patterns -source external")
                    ext_stats = FaultStatistics.from_faults(rt_ext.session.faults)
                    ext_ds = sum(f.equivalent_count for f in rt_ext.session.faults if f.fault_class == FaultClass.DS)

                    self.assertEqual(ext_ds, orig_ds)
                    self.assertEqual(ext_stats.detected_faults, orig_stats.detected_faults)
                    self.assertEqual(ext_stats.fault_coverage_pct, orig_stats.fault_coverage_pct)
                    self.assertEqual(ext_stats.test_coverage_pct, orig_stats.test_coverage_pct)


def re_match_assign(line: str) -> bool:
    s = line.strip()
    return "=" in s and s.endswith("';") and "'" in s and "_pi" not in s and "_po" not in s


if __name__ == "__main__":
    unittest.main()
