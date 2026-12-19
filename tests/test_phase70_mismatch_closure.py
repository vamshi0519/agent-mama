"""Phase 70 / Milestones M088, M089, M090 (Stage J Closure) verification tests.

Verifies:
- **M088:** Automated root-cause diagnosis (`analyze_simulation_mismatches`,
  `diagnose_failures`, `report_mismatch_sources`) pinpointing:
  1. Clock-skew / hold-time races (`TIMING_VIOLATION`) to the offending scan flop,
  2. Inverted-clock polarity (`INVERTED_CLOCK_POLARITY`) to the inverted clock branch & flop,
  3. Constraint / PI-tie / DRC mismatches (`CONSTRAINT_OR_PI_TIE_CONFLICT`) to the suspect cone.
- **M089:** ``check_testbench_simulations -report_status`` and
  ``-get_status_dictionary`` matching Tessent output schemas across pass/fail,
  monitor, SDF, and VCD runs.
- **M090:** Full Stage J regression combining Parallel + Serial testbenches +
  Clock/Parallel Monitors + SDF Timing + Native IEEE 1364 ``.vcd`` streaming +
  ``write_failures`` / ``read_failures`` / ``diagnose_failures`` / ``write_diagnosis`` /
  ``display_diagnosis_report``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import load_generic_stdcell_library
from agent_mama.errors import SimulationError
from agent_mama.shell import TessentShellRuntime
from agent_mama.sim import (
    DiagnosisOptions,
    MismatchAnalyzer,
    RootCauseCategory,
    VcdIndexedReader,
    read_failures_file,
)


class Phase70MismatchClosureTests(unittest.TestCase):
    """Verify M088 automated diagnosis, M089 check_testbench contracts, and M090 Stage J closure."""

    def test_m088_clock_skew_hold_race_diagnosis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "skew_chain.v"
            dut_v.write_text(
                """
                module skew_chain(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_p = tmp / "skew_setup"
            tb_v = tmp / "tb_skew.v"
            sdf_p = tmp / "skew.sdf"
            vcd_p = tmp / "skew.vcd"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design skew_chain
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_p.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_p.with_suffix('.vg').as_posix()}"
                    set_current_design skew_chain
                    dofile "{setup_p.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_v.as_posix()}" -verilog -serial -replace
                    """
                )
                sdf_p.write_text(
                    """
                    (DELAYFILE
                      (SDFVERSION "3.0")
                      (DESIGN "skew_chain")
                      (TIMESCALE 1ps)
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f0)
                        (DELAY (ABSOLUTE (IOPATH CK Q (15:15:15)))))
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f1)
                        (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20))))
                        (TIMINGCHECK
                          (HOLD SI (posedge CK) (80))))
                      (CELL (CELLTYPE "skew_chain") (INSTANCE *)
                        (DELAY (ABSOLUTE (INTERCONNECT u_f0.Q u_f1.SI (10))))))
                    """,
                    encoding="utf-8",
                )
                rt2.eval(f'read_sdf "{sdf_p.as_posix()}"')
                rt2.eval(f'run_testbench_simulations "{tb_v.as_posix()}" -vcd -vcd_path "{vcd_p.as_posix()}"')

                diag_json = json.loads(rt2.eval("analyze_simulation_mismatches -json"))
                self.assertFalse(diag_json["passed"])
                self.assertEqual(diag_json["primary_category"], RootCauseCategory.TIMING_VIOLATION)
                top = diag_json["suspects"][0]
                self.assertEqual(top["hier_instance"], "u_f1")
                self.assertEqual(top["confidence"], "HIGH")
                self.assertIn("hold", top["evidence"].lower())

                src_txt = rt2.eval("report_mismatch_sources")
                self.assertIn("TIMING_VIOLATION@u_f1", src_txt)

    def test_m088_inverted_clock_constraint_and_failure_log_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gold_v = tmp / "inv_gold.v"
            bad_v = tmp / "inv_bad.v"
            setup_g = tmp / "inv_setup"
            tb_g = tmp / "tb_inv.v"
            fail_log = tmp / "tester.fails"
            diag_txt = tmp / "diag.txt"
            diag_json_p = tmp / "diag.json"

            gold_v.write_text(
                """
                module inv_demo(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
                  GEN_AND2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{gold_v.as_posix()}"
                    set_current_design inv_demo
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_g.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_g.with_suffix('.vg').as_posix()}"
                    set_current_design inv_demo
                    dofile "{setup_g.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_g.as_posix()}" -verilog -parallel -replace
                    """
                )

            # Part A: Mutate post-scan netlist to inject an unintended inverter on u_f1's clock
            vg_text = setup_g.with_suffix(".vg").read_text(encoding="utf-8")
            self.assertIn("u_f1", vg_text)
            mutated = vg_text.replace("wire q1;", "wire q1;\n  wire clk_inv_bad;\n  GEN_INV u_clk_inv (.A(clk), .Y(clk_inv_bad));")
            self.assertIn("GEN_INV u_clk_inv", mutated)
            # Redirect u_f1 .CK(clk) -> .CK(clk_inv_bad)
            lines_m: list[str] = []
            swapped = False
            for ln in mutated.splitlines():
                if "u_f1" in ln and ".CK(clk)" in ln:
                    ln = ln.replace(".CK(clk)", ".CK(clk_inv_bad)")
                    swapped = True
                lines_m.append(ln)
            self.assertTrue(swapped)
            bad_v.write_text("\n".join(lines_m) + "\n", encoding="utf-8")

            with TessentShellRuntime() as rt3:
                load_generic_stdcell_library(rt3.cell_registry)
                rt3.eval(
                    f"""
                    set_context patterns -scan_diagnosis
                    read_verilog "{bad_v.as_posix()}"
                    set_current_design inv_demo
                    dofile "{setup_g.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    run_testbench_simulations "{tb_g.as_posix()}" -vcd
                    """
                )
                d_inv = json.loads(rt3.eval("analyze_simulation_mismatches -json"))
                self.assertFalse(d_inv["passed"])
                cats = [s["category"] for s in d_inv["suspects"]]
                self.assertIn(RootCauseCategory.INVERTED_CLOCK_POLARITY, cats)
                inv_susp = next(s for s in d_inv["suspects"] if s["category"] == RootCauseCategory.INVERTED_CLOCK_POLARITY)
                self.assertEqual(inv_susp["hier_instance"], "u_f1")
                self.assertIn("u_clk_inv", inv_susp["evidence"])

                # Export -> clear -> reload -> diagnose_failures -> write_diagnosis -> display_diagnosis_report
                wf_out = rt3.eval(f'write_failures "{fail_log.as_posix()}"')
                self.assertIn("exported", wf_out)
                self.assertGreater(len(read_failures_file(fail_log)), 0)

                rt3.eval("clear_diagnosis")
                rt3.eval("set_context patterns -scan_diagnosis -force\nset_system_mode analysis -ignore_errors")
                self.assertIn("loaded", rt3.eval(f'read_failures "{fail_log.as_posix()}"'))
                d_re = json.loads(rt3.eval("diagnose_failures -json"))
                self.assertIn(RootCauseCategory.INVERTED_CLOCK_POLARITY, [s["category"] for s in d_re["suspects"]])

                rt3.eval(f'write_diagnosis "{diag_txt.as_posix()}"')
                rt3.eval(f'write_diagnosis "{diag_json_p.as_posix()}" -format json')
                self.assertTrue(diag_txt.is_file())
                self.assertTrue(diag_json_p.is_file())
                disp_out = rt3.eval("display_diagnosis_report")
                self.assertIn("INVERTED_CLOCK_POLARITY", disp_out)

            # Part B: Constraint / PI-tie mismatch localization on golden netlist
            with TessentShellRuntime() as rt4:
                load_generic_stdcell_library(rt4.cell_registry)
                rt4.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_g.with_suffix('.vg').as_posix()}"
                    set_current_design inv_demo
                    dofile "{setup_g.with_suffix('.dofile').as_posix()}"
                    add_input_constraints a0 -C0
                    add_input_constraints a1 -C1
                    set_system_mode analysis -ignore_errors
                    set_diagnosis_options -max_cone_depth 10 -cycle_tolerance 2 -max_suspects 8 -include_vcd_trace on
                    run_testbench_simulations "{tb_g.as_posix()}" -vcd
                    """
                )
                self.assertIn("max_cone_depth 10", rt4.eval("get_diagnosis_options"))
                d_con = json.loads(rt4.eval("analyze_simulation_mismatches -json"))
                self.assertFalse(d_con["passed"])
                con_cats = [s["category"] for s in d_con["suspects"]]
                self.assertIn(RootCauseCategory.CONSTRAINT_OR_PI_TIE_CONFLICT, con_cats)

    def test_m089_check_testbench_simulations_tessent_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "m089_dut.v"
            dut_v.write_text(
                """
                module m089_dut(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_p = tmp / "m089_setup"
            tb_p = tmp / "m089_tb.v"
            vcd_p = tmp / "m089.vcd"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design m089_dut
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_p.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_p.with_suffix('.vg').as_posix()}"
                    set_current_design m089_dut
                    dofile "{setup_p.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_p.as_posix()}" -verilog -parallel -replace
                    set_simulation_options -clock_monitor on -store_simulation_waveforms on -vcd_path "{vcd_p.as_posix()}"
                    run_testbench_simulations "{tb_p.as_posix()}"
                    """
                )
                rep_ok = rt2.eval("check_testbench_simulations -report_status")
                self.assertIn("PASS", rep_ok)
                self.assertIn("no error between simulated and expected patterns", rep_ok)
                self.assertIn("mismatches=0", rep_ok)
                self.assertIn("vcd=", rep_ok)

                st_dict = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                for key in (
                    "status",
                    "passed",
                    "top_module",
                    "mode",
                    "setup_only",
                    "patterns_simulated",
                    "patterns_passed",
                    "patterns_failed",
                    "mismatch_count",
                    "timing_violation_count",
                    "elapsed_ps",
                    "compilation_log",
                    "mismatches",
                    "timing_violations",
                    "monitors",
                    "vcd_path",
                    "vcd_stats",
                ):
                    self.assertIn(key, st_dict)
                self.assertEqual(st_dict["status"], "PASS")
                self.assertTrue(st_dict["passed"])
                self.assertEqual(st_dict["mismatch_count"], 0)

                # Perturb expected vector bit -> verify SIM-011 vs -report_status vs -ignore_errors
                vec_f = Path(f"{tb_p}.0.vec")
                vec_lines = vec_f.read_text(encoding="utf-8").splitlines()
                patched: list[str] = []
                done = False
                for raw in vec_lines:
                    s = raw.strip()
                    if s.startswith("PO_EXP ") and not done:
                        b = s[7:].strip()
                        opp = "0" if b.endswith("1") else "1"
                        patched.append(f"  PO_EXP {b[:-1]}{opp}")
                        done = True
                    else:
                        patched.append(raw)
                self.assertTrue(done)
                vec_f.write_text("\n".join(patched) + "\n", encoding="utf-8")

                rt2.eval(f'run_testbench_simulations "{tb_p.as_posix()}"')
                with self.assertRaises(SimulationError) as ctx:
                    rt2.eval("check_testbench_simulations")
                self.assertEqual(ctx.exception.code, "SIM-011")

                rep_fail = rt2.eval("check_testbench_simulations -report_status")
                self.assertIn("FAIL", rep_fail)
                self.assertIn("mismatches=1", rep_fail)
                self.assertIn("PASS" if False else "FAIL", rt2.eval("check_testbench_simulations -ignore_errors"))

                st_fail = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertEqual(st_fail["status"], "FAIL")
                self.assertFalse(st_fail["passed"])
                self.assertGreater(st_fail["mismatch_count"], 0)

    def test_m090_stage_j_full_closure_regression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "stage_j_soc.v"
            dut_v.write_text(
                """
                module stage_j_soc(clk1, clk2, a0, a1, y);
                  input clk1, clk2, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk1), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk2), .Q(q1));
                  GEN_XOR2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_p = tmp / "sj_setup"
            tb_par = tmp / "sj_par.v"
            tb_ser = tmp / "sj_ser.v"
            sdf_p = tmp / "sj.sdf"
            vcd_par = tmp / "sj_par.vcd"
            vcd_ser = tmp / "sj_ser.vcd"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                ins = rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design stage_j_soc
                    add_clocks 0 clk1 -period 100
                    add_clocks 0 clk2 -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    """
                )
                self.assertIn("lockups=1", ins)
                rt1.eval(f'write_atpg_setup "{setup_p.as_posix()}" -verilog -replace')

            sdf_p.write_text(
                """
                (DELAYFILE
                  (SDFVERSION "3.0")
                  (DESIGN "stage_j_soc")
                  (TIMESCALE 1ps)
                  (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f0)
                    (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20)))))
                  (CELL (CELLTYPE "GEN_LOCKUP_L") (INSTANCE ts_lockup_1)
                    (DELAY (ABSOLUTE (IOPATH EN Q (25:25:25)))))
                  (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f1)
                    (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20))))
                    (TIMINGCHECK (SETUP SI (posedge CK) (40)) (HOLD SI (posedge CK) (80))))
                  (CELL (CELLTYPE "stage_j_soc") (INSTANCE *)
                    (DELAY (ABSOLUTE
                      (INTERCONNECT u_f0.Q ts_lockup_1.D (10))
                      (INTERCONNECT ts_lockup_1.Q u_f1.SI (10))))))
                """,
                encoding="utf-8",
            )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_p.with_suffix('.vg').as_posix()}"
                    set_current_design stage_j_soc
                    dofile "{setup_p.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_par.as_posix()}" -verilog -parallel -replace
                    write_patterns "{tb_ser.as_posix()}" -verilog -serial -replace
                    read_sdf "{sdf_p.as_posix()}"
                    set_simulation_options -clock_monitor on -parallel_monitor on -shift_debug on -store_simulation_waveforms on
                    """
                )
                # 1. Parallel + SDF + Monitors + VCD
                out_p = rt2.eval(f'run_testbench_simulations "{tb_par.as_posix()}" -vcd_path "{vcd_par.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", out_p)
                st_p = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_p["passed"])
                self.assertEqual(st_p["timing_violation_count"], 0)
                self.assertTrue(vcd_par.is_file())

                # 2. Serial + SDF + Monitors + VCD
                out_s = rt2.eval(f'run_testbench_simulations "{tb_ser.as_posix()}" -vcd_path "{vcd_ser.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", out_s)
                st_s = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_s["passed"])
                self.assertEqual(st_s["timing_violation_count"], 0)
                self.assertTrue(vcd_ser.is_file())

                # 3. Verify VCD + clean diagnosis
                r_ser = VcdIndexedReader(vcd_ser)
                self.assertEqual(r_ser.find_transitions("tb_strobes.tb_mismatch", value="1"), [])
                sl = r_ser.slice_window(0, r_ser.index.max_time_ps, max_points=50)
                self.assertGreater(len(sl.transitions), 10)

                diag_clean = json.loads(rt2.eval("analyze_simulation_mismatches -json"))
                self.assertTrue(diag_clean["passed"])
                self.assertEqual(diag_clean["mismatch_count"], 0)
                self.assertEqual(diag_clean["suspects"], [])


if __name__ == "__main__":
    unittest.main()
