"""Phase 64 / Milestones M080, M081 & M082 verification tests.

Verifies:
- M080: External pattern grading (`simulate_patterns -source {internal|external|random|bist}`
  with `-store_patterns {all|effective|none}`) and `verify_patterns` structural
  compatibility validation + startup cache (`VERIFIED` -> `HIT` -> cache invalidation).
- M081: Global & per-command pattern filtering (`set_pattern_filtering`,
  `get_pattern_filtering`, `reset_pattern_filtering`, `-Range`/`-Begin`/`-End`)
  uniformly honored across all 6 `write_patterns` exporters
  (`-verilog`, `-stil`, `-wgl`, `-ascii`, `-binary`, `-patdb`).
- M082: Stage I end-to-end pattern-format closure across scan insertion, ATPG,
  format export/re-import, verification, external fault grading, and coverage parity.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    PatternFilterSpec,
    apply_pattern_filter,
    parse_range_spec,
    read_ascii_patterns,
    read_binary_patterns,
    read_patdb_patterns,
    read_stil_patterns,
    read_wgl_patterns,
)
from agent_mama.core import (
    FaultClass,
    Pattern,
    PatternSet,
    PatternType,
    load_generic_stdcell_library,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_scan_setup(tmp: Path) -> tuple[Path, Path]:
    """Synthesize a scan-inserted DUT and ATPG setup bundle once per test."""
    vp = tmp / "p64_dut.v"
    vp.write_text(
        """
        module p64_dut(clk, a0, a1, b0, b1, y0, y1);
          input clk, a0, a1, b0, b1;
          output y0, y1;
          wire w0, w1, q0, q1;
          GEN_AND2  u_and (.A(a0), .B(b0), .Y(w0));
          GEN_OR2   u_or  (.A(a1), .B(b1), .Y(w1));
          GEN_DFF   u_ff0 (.D(w0), .CK(clk), .Q(q0));
          GEN_DFF   u_ff1 (.D(w1), .CK(clk), .Q(q1));
          GEN_XOR2  u_xor (.A(q0), .B(q1), .Y(y0));
          GEN_NAND2 u_nd  (.A(q0), .B(q1), .Y(y1));
        endmodule
        """,
        encoding="utf-8",
    )
    setup_base = tmp / "p64_setup"
    with TessentShellRuntime() as rt_scan:
        load_generic_stdcell_library(rt_scan.cell_registry)
        rt_scan.eval(
            f"""
            set_context dft -scan
            read_verilog "{vp.as_posix()}"
            set_current_design p64_dut
            add_clocks 0 clk -period 100
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan on
            write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
            """
        )
    return setup_base.with_suffix(".vg"), setup_base.with_suffix(".dofile")


class Phase64StageIClosureTests(unittest.TestCase):
    """Verify M080 external/BIST grading & verify_patterns, M081 filtering, and M082 closure."""

    def test_m081_pattern_filter_layer2_helpers(self) -> None:
        self.assertEqual(parse_range_spec("1:4"), (1, 4))
        self.assertEqual(parse_range_spec("2-5"), (2, 5))
        self.assertEqual(parse_range_spec("0..3"), (0, 3))
        self.assertEqual(parse_range_spec("7"), (7, 7))
        with self.assertRaises(TessentCommandError):
            parse_range_spec("5:2")

        pset = PatternSet(
            name="unit",
            pi_order=("a",),
            po_order=("y",),
            chain_order=("c0",),
            patterns=[
                Pattern(pattern_id=0, pattern_type=PatternType.CHAIN_TEST, pi_values="0", scan_loads={"c0": "01"}),
                Pattern(pattern_id=1, pattern_type=PatternType.BASIC_SCAN, pi_values="1", scan_loads={"c0": "10"}),
                Pattern(pattern_id=2, pattern_type=PatternType.BASIC_SCAN, pi_values="0", scan_loads={"c0": "11"}),
                Pattern(pattern_id=3, pattern_type=PatternType.BASIC_SCAN, pi_values="1", scan_loads={"c0": "00"}),
                Pattern(pattern_id=4, pattern_type=PatternType.BASIC_SCAN, pi_values="0", scan_loads={"c0": "01"}),
            ],
        )
        filt = PatternFilterSpec().merged_with(range_spec="1:3", pattern_sets=("scan",))
        out = apply_pattern_filter(pset, filt)
        assert out is not None
        self.assertEqual([p.pattern_id for p in out.patterns], [2, 3, 4])

    def test_m080_verify_patterns_startup_cache_bist_and_store_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_v, dofile_p = _build_scan_setup(tmp)

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_v.as_posix()}"
                    set_current_design p64_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                orig_count = rt.session.pattern_set.pattern_count if rt.session.pattern_set else 0
                self.assertGreaterEqual(orig_count, 2)

                # First verify_patterns -> VERIFIED; second -> startup_cache=HIT
                v1 = rt.eval("verify_patterns")
                self.assertIn("PASS", v1)
                self.assertIn("startup_cache=VERIFIED", v1)
                v2 = rt.eval("verify_patterns")
                self.assertIn("PASS", v2)
                self.assertIn("startup_cache=HIT", v2)

                # Check incompatible PI mismatch diagnostics (-ignore_errors vs raising)
                bad_ps = PatternSet(
                    name="mismatch_ps",
                    pi_order=("NON_EXISTENT_PI",),
                    po_order=("y0",),
                    chain_order=("chain1",),
                    patterns=[Pattern(pattern_id=0, pi_values="0", po_expected="X")],
                )
                saved_ps = rt.session.pattern_set
                rt.session.pattern_set = bad_ps
                with self.assertRaises(ConstraintError):
                    rt.eval("verify_patterns")
                rep_bad = rt.eval("verify_patterns -ignore_errors")
                self.assertIn("FAIL", rep_bad)
                self.assertIn("MISMATCH", rep_bad)
                rt.session.pattern_set = saved_ps

                # Test -source bist with -store_patterns effective and none
                rt.eval("delete_faults; create_faults")
                bist_eff = rt.eval("simulate_patterns -source bist -patterns 40 -seed 17 -store_patterns effective")
                self.assertIn("-source bist", bist_eff)
                self.assertIn("store=effective", bist_eff)
                self.assertIsNotNone(rt.session.pattern_set)
                kept_cnt = rt.session.pattern_set.pattern_count if rt.session.pattern_set else 0
                self.assertGreater(kept_cnt, 0)
                self.assertLessEqual(kept_cnt, 40)
                self.assertTrue(any(f.fault_class == FaultClass.DS for f in rt.session.faults))

                rt.eval("delete_faults; create_faults")
                bist_none = rt.eval("simulate_patterns -source bist -patterns 32 -seed 17 -store_patterns none")
                self.assertIn("-source bist", bist_none)
                self.assertIn("store=none", bist_none)
                self.assertIn("retained=0", bist_none)
                self.assertIsNone(rt.session.pattern_set)
                self.assertTrue(any(f.fault_class == FaultClass.DS for f in rt.session.faults))

    def test_m081_filtering_across_all_six_write_patterns_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_v, dofile_p = _build_scan_setup(tmp)

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_v.as_posix()}"
                    set_current_design p64_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                total = rt.session.pattern_set.pattern_count if rt.session.pattern_set else 0
                self.assertGreaterEqual(total, 4)

                # Set global filter to patterns 1..2 and query get_pattern_filtering
                f_msg = rt.eval("set_pattern_filtering -Range 1:2")
                self.assertIn("range=1:2", f_msg)
                self.assertIn("range=1:2", rt.eval("get_pattern_filtering"))

                v_out = tmp / "filt_tb.v"
                stil_out = tmp / "filt.stil"
                wgl_out = tmp / "filt.wgl"
                pat_out = tmp / "filt.pat"
                bin_out = tmp / "filt.bin"
                pdb_out = tmp / "filt.patdb"

                v_msg = rt.eval(f'write_patterns "{v_out.as_posix()}" -verilog -replace')
                rt.eval(
                    f"""
                    write_patterns "{stil_out.as_posix()}" -stil -replace
                    write_patterns "{wgl_out.as_posix()}" -wgl -replace
                    write_patterns "{pat_out.as_posix()}" -ascii -replace
                    write_patterns "{bin_out.as_posix()}" -binary -replace
                    write_patterns "{pdb_out.as_posix()}" -patdb -replace
                    """
                )

                self.assertIn("patterns=2", v_msg)
                self.assertTrue(Path(f"{v_out}.cfg").is_file())
                self.assertTrue(Path(f"{v_out}.0.vec").is_file())
                self.assertEqual(read_stil_patterns(stil_out)[0].pattern_count, 2)
                self.assertEqual(read_wgl_patterns(wgl_out)[0].pattern_count, 2)
                self.assertEqual(read_ascii_patterns(pat_out)[0].pattern_count, 2)
                self.assertEqual(read_binary_patterns(bin_out).pattern_count, 2)
                self.assertEqual(read_patdb_patterns(pdb_out).pattern_count, 2)

                # CLI -Range override works even after reset_pattern_filtering
                r_msg = rt.eval("reset_pattern_filtering")
                self.assertIn("reset", r_msg)
                self.assertIn("none", rt.eval("get_pattern_filtering"))

                stil_r = tmp / "cli_range.stil"
                rt.eval(f'write_patterns "{stil_r.as_posix()}" -stil -Range 0:1 -replace')
                self.assertEqual(read_stil_patterns(stil_r)[0].pattern_count, 2)

    def test_m082_stage_i_end_to_end_external_grading_parity_across_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_v, dofile_p = _build_scan_setup(tmp)

            exports = {
                "-stil": tmp / "closure.stil",
                "-wgl": tmp / "closure.wgl",
                "-ascii": tmp / "closure.pat",
                "-binary": tmp / "closure.bin",
                "-patdb": tmp / "closure.patdb",
            }

            with TessentShellRuntime() as rt_gen:
                load_generic_stdcell_library(rt_gen.cell_registry)
                rt_gen.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_v.as_posix()}"
                    set_current_design p64_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    delete_faults; create_faults
                    simulate_patterns -source internal
                    """
                )
                ref_ds = sum(f.equivalent_count for f in rt_gen.session.faults if f.fault_class == FaultClass.DS)
                ref_stats = rt_gen.eval("report_statistics -Detailed_analysis")
                self.assertGreater(ref_ds, 0)
                for sw, path in exports.items():
                    rt_gen.eval(f'write_patterns "{path.as_posix()}" {sw} -replace')

            # Re-import every format in a fresh session: verify_patterns + simulate_patterns -source external
            for sw, path in exports.items():
                with self.subTest(format=sw):
                    with TessentShellRuntime() as rt_ext:
                        load_generic_stdcell_library(rt_ext.cell_registry)
                        rt_ext.eval(
                            f"""
                            set_context patterns -scan
                            read_verilog "{scan_v.as_posix()}"
                            set_current_design p64_dut
                            dofile "{dofile_p.as_posix()}"
                            set_system_mode analysis -ignore_errors
                            create_faults
                            read_patterns "{path.as_posix()}" {sw} -external
                            """
                        )
                        ver_out = rt_ext.eval("verify_patterns")
                        self.assertIn("PASS", ver_out)
                        sim_out = rt_ext.eval("simulate_patterns -source external -store_patterns effective")
                        self.assertIn("-source external", sim_out)
                        ext_ds = sum(f.equivalent_count for f in rt_ext.session.faults if f.fault_class == FaultClass.DS)
                        self.assertEqual(ext_ds, ref_ds)
                        self.assertEqual(rt_ext.eval("report_statistics -Detailed_analysis"), ref_stats)
                        rt_ext.eval("identify_redundant_faults")
                        self.assertIn("100.00%", rt_ext.eval("report_statistics"))


if __name__ == "__main__":
    unittest.main()
