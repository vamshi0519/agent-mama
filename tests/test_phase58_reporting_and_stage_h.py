"""Phase 58 / Milestones M072, M073 & M074 verification tests.

Verifies Stage H Testability Reporting, Root-Cause Fault Diagnostics, and Full
Stage H ATPG Regression Closure:
- **Milestone M072 (`analyze_fault`):** Pinpoints exact ``AU.PC``, ``AU.CC``,
  ``AU.TC``, ``TI``, ``BL``, ``UU``, ``RE``, ``UC``, ``UO``, and ``DS`` root
  causes + SCOAP (``CC0``/``CC1``/``CO``) + schematic controllability/observability
  cones.
- **Milestone M073 (`report_statistics`):** Matches Tessent tabular reports
  across every fault sub-class, exact formulas (``Test Coverage``, ``Fault Coverage``,
  ``ATPG Effectiveness``), ``-Detailed_analysis [DI]``, ``-Hierarchy``,
  ``-Clock_domains``, and ``-CSV``.
- **Milestone M074 (Stage H Closure):** Full Stuck-At + Transition (``LOC``/``LOS``)
  + Partial-Scan Sequential regression.
"""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    StatisticsReportOptions,
    format_statistics_report,
)
from agent_mama.core import (
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatModel,
    GateType,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase58ReportingAndStageHTests(unittest.TestCase):
    """Verify M072 (`analyze_fault`), M073 (`report_statistics`), and M074 (Stage H closure)."""

    def test_m072_analyze_fault_all_subclasses_and_cones(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # 1) Pin-constraint (AU.PC), Cell-constraint (AU.CC), Reconvergent Redundancy (RE),
            #    Unused cone (UU), Tied constant (TI), and Detected (DS) in stuck-at mode
            vp = tmp / "diag_top.v"
            vp.write_text(
                """
                module diag_top(a, b, en, sel, y_ok, y_red);
                  input a, b, en, sel;
                  output y_ok, y_red;
                  wire w_and, w_cell, n_a, w_red, w_uu, w_pc;
                  GEN_AND2 u_ok  (.A(a), .B(b), .Y(w_and));
                  GEN_AND2 u_pc  (.A(w_and), .B(en), .Y(w_pc));
                  GEN_AND2 u_cc  (.A(w_pc), .B(sel), .Y(w_cell));
                  GEN_BUF  u_y0  (.A(w_cell), .Y(y_ok));

                  // Reconvergent redundancy: w_red = (a & b) & ~a === 0
                  GEN_INV  u_nva (.A(a), .Y(n_a));
                  GEN_AND2 u_ra  (.A(w_and), .B(n_a), .Y(w_red));
                  GEN_OR2  u_yr  (.A(w_red), .B(b), .Y(y_red));

                  // Unused floating logic cone (no PO/DFF path -> UU)
                  GEN_AND2 u_uu  (.A(a), .B(sel), .Y(w_uu));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design diag_top
                    add_tied_signals 0 b
                    set_system_mode analysis -ignore_errors
                    create_faults
                    add_atpg_constraints en -C0
                    add_cell_constraints u_cc 0
                    create_patterns -auto
                    """
                )
                # AU.CC (blocked directly by u_cc cell constraint)
                rep_cc = rt.eval("analyze_fault u_cc/Y -stuck 1")
                self.assertIn("Root Cause      : AU.CC", rep_cc)
                self.assertIn("cell_constraint", rep_cc)
                self.assertIn("Controllability Cone", rep_cc)
                self.assertIn("Observability Cone", rep_cc)

                # Clear cell constraint -> u_pc/Y SA0 now pinpoints AU.PC from add_atpg_constraints en -C0
                rt.eval("set_system_mode setup -force; delete_cell_constraints; add_tied_signals 0 a; delete_tied_signals; set_system_mode analysis -ignore_errors; delete_faults; create_faults")
                rt.eval("add_atpg_constraints en -C0; create_patterns -auto")
                rep_pc = rt.eval("analyze_fault u_pc/Y -stuck 0")
                self.assertIn("Root Cause      : AU.PC", rep_pc)
                self.assertIn("atpg_constraint", rep_pc)

                # Unconstrain everything -> verify RE, UU, TI, DS!
                rt.eval("set_system_mode setup -force; delete_atpg_constraints; set_system_mode analysis -ignore_errors; delete_faults; create_faults; create_patterns -auto")
                rep_re = rt.eval("analyze_fault u_ra/Y -stuck 1")
                self.assertIn("Root Cause      : RE", rep_re)
                self.assertIn("reconvergent redundancy", rep_re.lower())

                rep_uu = rt.eval("analyze_fault u_uu/Y -stuck 0")
                self.assertIn("Root Cause      : UU", rep_uu)

                rep_ds = rt.eval("analyze_fault u_ok/Y -stuck 0")
                self.assertIn("Root Cause      : DS", rep_ds)
                self.assertIn("Sample Cube", rep_ds)

                with self.assertRaises(TessentCommandError):
                    rt.eval("analyze_fault nonexistent/pin -stuck 0")

            # 2) Verify TI root cause + UO / UC root causes
            vp_ti_ab = tmp / "ti_ab.v"
            vp_ti_ab.write_text(
                """
                module ti_ab_top(x, a, b, p1, const_p, y, y_x, y_ab, y_ti);
                  input x, a, b, p1, const_p;
                  output y, y_x, y_ab, y_ti;
                  wire nx, ab, kor, b1, b2, b3, b4, tgt;
                  GEN_BUF  u_ti (.A(const_p), .Y(y_ti));
                  GEN_BUF  u_fx (.A(x), .Y(y_x));
                  GEN_INV  u_nx (.A(x), .Y(nx));
                  GEN_AND2 u_ab (.A(a), .B(b), .Y(ab));
                  GEN_BUF  u_fab(.A(ab), .Y(y_ab));
                  GEN_OR2  u_kor(.A(nx), .B(ab), .Y(kor));
                  GEN_BUF  u_b1 (.A(kor), .Y(b1));
                  GEN_BUF  u_b2 (.A(b1), .Y(b2));
                  GEN_BUF  u_b3 (.A(b2), .Y(b3));
                  GEN_BUF  u_b4 (.A(b3), .Y(b4));
                  GEN_AND2 u_tgt(.A(b4), .B(x), .Y(tgt));
                  GEN_AND2 u_obs(.A(p1), .B(tgt), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt_ab:
                load_generic_stdcell_library(rt_ab.cell_registry)
                rt_ab.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp_ti_ab.as_posix()}"
                    set_current_design ti_ab_top
                    add_tied_signals 0 const_p
                    set_fault_mode full
                    set_abort_limit 0
                    set_random_patterns off
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                rep_ti = rt_ab.eval("analyze_fault u_ti/Y -stuck 0")
                self.assertIn("Root Cause      : TI", rep_ti)

                uc_fault = next(f for f in rt_ab.session.faults if f.fault_class == FaultClass.UC)
                uo_fault = next(f for f in rt_ab.session.faults if f.fault_class == FaultClass.UO)
                pol_uc = "0" if uc_fault.fault_type == FaultType.SA0 else "1"
                pol_uo = "0" if uo_fault.fault_type == FaultType.SA0 else "1"
                rep_uc = rt_ab.eval(
                    f"analyze_fault {uc_fault.hier_pin} -stuck {pol_uc} -fault_id {uc_fault.fault_id} -abort_limit 0"
                )
                rep_uo = rt_ab.eval(
                    f"analyze_fault {uo_fault.hier_pin} -stuck {pol_uo} -fault_id {uo_fault.fault_id} -abort_limit 0"
                )
                self.assertIn("Root Cause      : UC", rep_uc)
                self.assertIn("Root Cause      : UO", rep_uo)

            # 3) Verify AU.TC root cause under SDC false path in transition mode
            vp_tc = tmp / "tc_top.v"
            vp_tc.write_text(
                """
                module tc_top(a, b, y);
                  input a, b;
                  output y;
                  wire w0;
                  GEN_AND2 u_fp(.A(a), .B(b), .Y(w0));
                  GEN_BUF  u_ob(.A(w0), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt_tc:
                load_generic_stdcell_library(rt_tc.cell_registry)
                rt_tc.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp_tc.as_posix()}"
                    set_current_design tc_top
                    add_false_paths -from [get_ports a] -to [get_ports y]
                    set_fault_type transition
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                rep_tc = rt_tc.eval("analyze_fault u_fp/A -transition rise")
                self.assertIn("Root Cause      : AU.TC", rep_tc)
                self.assertIn("sdc_false_path", rep_tc)

    def test_m073_report_statistics_subclasses_hierarchy_clocks_and_csv(self) -> None:
        # Build explicit Fault list covering EVERY Tessent FaultClass sub-class!
        # Weights: DS=10 (5 sites x equiv 2 -> 5 DS + 5 DI under -Detailed_analysis DI!),
        # DI=2, DR=1, DF=1, PT=4 (credit=2.0), PU=1, AU=1, AU.PC=2, AU.CC=1, AU.TC=1,
        # UC=2, UO=1, UU=2, TI=2, BL=1, RE=3, ND=5
        # Total = 40; Excluded (UU+TI+BL+RE) = 8; Testable = 32; Detected = 14 + 2.0 = 16.0 -> Test Cov = 50.00%, Fault Cov = 40.00%
        # AU total = 5; ATPG Eff = (16.0 + 8 + 5) / 40 = 72.50%
        faults = [
            Fault(0, 0, -1, "subA/u0/Y", FaultType.SA0, FaultClass.DS, equivalent_count=2, detected_pattern_id=0),
            Fault(1, 0, -1, "subA/u1/Y", FaultType.SA1, FaultClass.DS, equivalent_count=8, detected_pattern_id=1),
            Fault(2, 0, -1, "subA/u2/Y", FaultType.SA0, FaultClass.DI, equivalent_count=2),
            Fault(3, 0, -1, "subA/u3/Y", FaultType.STR, FaultClass.DR, equivalent_count=1),
            Fault(4, 0, -1, "subA/u4/Y", FaultType.SA0, FaultClass.DF, equivalent_count=1),
            Fault(5, 0, -1, "subB/u0/Y", FaultType.SA0, FaultClass.PT, equivalent_count=4),
            Fault(6, 0, -1, "subB/u1/Y", FaultType.SA1, FaultClass.PU, equivalent_count=1),
            Fault(7, 0, -1, "subB/u2/Y", FaultType.SA0, FaultClass.AU, equivalent_count=1),
            Fault(8, 0, -1, "subB/u3/Y", FaultType.SA0, FaultClass.AU_PC, equivalent_count=2),
            Fault(9, 0, -1, "subB/u4/Y", FaultType.SA1, FaultClass.AU_CC, equivalent_count=1),
            Fault(10, 0, -1, "subB/u5/Y", FaultType.STR, FaultClass.AU_TC, equivalent_count=1),
            Fault(11, 0, -1, "subB/u6/Y", FaultType.SA0, FaultClass.UC, equivalent_count=2),
            Fault(12, 0, -1, "subB/u7/Y", FaultType.SA1, FaultClass.UO, equivalent_count=1),
            Fault(13, 0, -1, "u_top0/Y", FaultType.SA0, FaultClass.UU, equivalent_count=2),
            Fault(14, 0, -1, "u_top1/Y", FaultType.SA1, FaultClass.TI, equivalent_count=2),
            Fault(15, 0, -1, "u_top2/Y", FaultType.SA0, FaultClass.BL, equivalent_count=1),
            Fault(16, 0, -1, "u_top3/Y", FaultType.SA1, FaultClass.RE, equivalent_count=3),
            Fault(17, 0, -1, "subB/u8/Y", FaultType.SA0, FaultClass.ND, equivalent_count=5),
        ]

        st = FaultStatistics.from_faults(faults, possible_credit=0.5)
        self.assertEqual(st.total_faults, 40)
        self.assertEqual(st.testable_faults, 32)
        self.assertEqual(st.detected_faults, 14)
        self.assertEqual(st.test_coverage_pct, 50.0)
        self.assertEqual(st.fault_coverage_pct, 40.0)
        self.assertEqual(st.atpg_effectiveness_pct, 72.5)

        det_rep = format_statistics_report(
            faults,
            options=StatisticsReportOptions(detailed_analysis=True, detailed_di=True, hierarchy=True),
            design_name="m073_top",
        )
        self.assertIn("Test Coverage           : 50.00%", det_rep)
        self.assertIn("Fault Coverage          : 40.00%", det_rep)
        self.assertIn("ATPG Effectiveness      : 72.50%", det_rep)
        for code in ("DS", "DI", "DR", "DF", "PT", "PU", "AU", "AU.PC", "AU.CC", "AU.TC", "UC", "UO", "UU", "TI", "BL", "RE", "ND"):
            self.assertIn(code, det_rep)
        self.assertIn("Hierarchical Coverage Breakdown", det_rep)
        self.assertIn("subA", det_rep)
        self.assertIn("subB", det_rep)

        csv_txt = format_statistics_report(
            faults,
            options=StatisticsReportOptions(detailed_analysis=True, hierarchy=True, csv_format=True),
            design_name="m073_top",
        )
        rows = list(csv.DictReader(io.StringIO(csv_txt)))
        by_cls = {r["Class"]: int(r["Weighted"]) for r in rows if r["Scope"] == "m073_top"}
        self.assertEqual(by_cls["AU.PC"], 2)
        self.assertEqual(by_cls["AU.CC"], 1)
        self.assertEqual(by_cls["AU.TC"], 1)
        self.assertEqual(by_cls["RE"], 3)
        self.assertTrue(any(r["Scope"] == "hier:subA" for r in rows))

    def test_m074_full_stage_h_stuck_transition_and_partial_scan_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "stage_h_soc.v"
            vp.write_text(
                """
                module stage_h_soc(clk, a0, a1, b0, b1, en, y_comb, y_lat, y_seq);
                  input clk, a0, a1, b0, b1, en;
                  output y_comb, y_lat, y_seq;
                  wire w0, w1, q0, q1, d_lat, lq, m0;
                  GEN_AND2 u_a0 (.A(a0), .B(b0), .Y(w0));
                  GEN_OR2  u_o0 (.A(a1), .B(b1), .Y(w1));
                  GEN_DFF  u_f0 (.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(w1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_xc (.A(q0), .B(q1), .Y(y_comb));

                  // Latch cone
                  GEN_AND2 u_la (.A(a0), .B(b1), .Y(d_lat));
                  GEN_DLAT u_lat(.D(d_lat), .G(en), .Q(lq));
                  GEN_XOR2 u_lx (.A(lq), .B(a1), .Y(y_lat));

                  // Pipeline cone
                  GEN_AND2 u_sq (.A(q0), .B(a1), .Y(m0));
                  GEN_BUF  u_ob (.A(m0), .Y(y_seq));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "stage_h_atpg"

            # Stage G partial-scan style setup: insert scan on DFFs
            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design stage_h_soc
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            # 1) Stuck-At: Random + PODEM + Compaction + report_statistics -Detailed_analysis -Hierarchy -Clock_domains
            with TessentShellRuntime() as rt_sa:
                load_generic_stdcell_library(rt_sa.cell_registry)
                rt_sa.eval(
                    f"""
                    read_verilog "{(tmp / 'stage_h_atpg.vg').as_posix()}"
                    set_current_design stage_h_soc
                    dofile "{(tmp / 'stage_h_atpg.dofile').as_posix()}"
                    set_pattern_type clock_sequential -sequential 3 -transparent_latches on
                    set_atpg_fill adjacent -seed 7
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    compress_patterns -effort medium -reverse_sim on
                    """
                )
                stat_sa = rt_sa.eval("report_statistics -Detailed_analysis -Hierarchy -Clock_domains")
                self.assertIn("Fault Statistics Report", stat_sa)
                self.assertIn("Hierarchical Coverage Breakdown", stat_sa)
                self.assertIn("Clock-Domain Coverage Breakdown", stat_sa)
                self.assertIn("u_a0", rt_sa.eval("report_faults -module u_a0"))

            # 2) Transition (LOC + LOS + SDC masking + analyze_fault)
            with TessentShellRuntime() as rt_tr:
                load_generic_stdcell_library(rt_tr.cell_registry)
                rt_tr.eval(
                    f"""
                    read_verilog "{(tmp / 'stage_h_atpg.vg').as_posix()}"
                    set_current_design stage_h_soc
                    dofile "{(tmp / 'stage_h_atpg.dofile').as_posix()}"
                    add_false_paths -from [get_pins u_f0/Q] -to [get_ports y_seq]
                    set_fault_type transition
                    set_skewed_load on
                    set_system_mode analysis -ignore_errors
                    create_patterns -auto
                    """
                )
                stat_tr = rt_tr.eval("report_statistics -Detailed_analysis DI -CSV")
                self.assertIn("Scope,Class,Sites,Weighted", stat_tr)
                af_tr = rt_tr.eval("analyze_fault u_sq/A -transition rise")
                self.assertIn("Root Cause      : AU.TC", af_tr)


if __name__ == "__main__":
    unittest.main()
