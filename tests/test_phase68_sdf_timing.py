"""Phase 68 / Milestone M086 verification tests.

Verifies IEEE 1497 Standard Delay Format (.sdf) parsing & timing simulation:
- ``parse_sdf_text`` / ``read_sdf_file`` parsing ``DELAYFILE``, ``TIMESCALE``,
  ``CELL``, ``INSTANCE``, ``IOPATH``, ``INTERCONNECT``, ``TIMINGCHECK``
  (``SETUP``/``HOLD``), and ``min:typ:max`` triplets.
- ``EventSimulationKernel`` rise/fall ``IOPATH`` delays, per-input-pin
  ``INTERCONNECT`` clock/data skew, and ``$setup``/``$hold`` violation detection
  with ``X``-corruption.
- **M086:** SDF-annotated serial simulation catches real hold-time / clock-skew
  races when a lockup latch is missing, and passes with zero violations and zero
  miscompares once fixed with a negative-edge lockup latch.
- Shell commands: ``read_sdf``, ``report_sdf``, ``set_sdf_options``,
  ``get_sdf_options``, ``report_timing_violations``, ``delete_sdf``, and
  ``run_testbench_simulations -sdf``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import GateType, load_generic_stdcell_library
from agent_mama.errors import SimulationError
from agent_mama.shell import TessentShellRuntime
from agent_mama.sim import (
    EventSimulationKernel,
    SimCircuit,
    TimingCheckSpec,
    apply_sdf,
    parse_sdf_text,
)


SAMPLE_SDF = """
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "p68_demo")
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "GEN_DFF")
    (INSTANCE u_f0)
    (DELAY
      (ABSOLUTE
        (IOPATH CK Q (0.015:0.020:0.030) (0.018:0.024:0.035))
      )
    )
    (TIMINGCHECK
      (SETUP D (posedge CK) (0.040:0.050:0.060))
      (HOLD D (posedge CK) (0.060:0.080:0.100))
    )
  )
  (CELL
    (CELLTYPE "p68_demo")
    (INSTANCE *)
    (DELAY
      (ABSOLUTE
        (INTERCONNECT u_f0.Q u_f1.D (0.005:0.010:0.015))
      )
    )
  )
)
"""


class Phase68SdfTimingTests(unittest.TestCase):
    """Verify IEEE 1497 SDF parser, timing checks & M086 lockup race resolution."""

    def test_sdf_parser_triplets_timescale_and_errors(self) -> None:
        sdf = parse_sdf_text(SAMPLE_SDF)
        self.assertEqual(sdf.sdfversion, "3.0")
        self.assertEqual(sdf.design, "p68_demo")
        self.assertEqual(sdf.timescale_ps, 1000.0)
        self.assertEqual(len(sdf.cells), 2)
        self.assertEqual(sdf.iopath_count, 1)
        self.assertEqual(sdf.interconnect_count, 1)
        self.assertEqual(sdf.timingcheck_count, 2)

        c0 = sdf.cells[0]
        self.assertEqual(c0.instance, "u_f0")
        self.assertEqual(c0.iopaths[0].rise.to_ps(corner="min", timescale_ps=sdf.timescale_ps), 15)
        self.assertEqual(c0.iopaths[0].rise.to_ps(corner="typ", timescale_ps=sdf.timescale_ps), 20)
        self.assertEqual(c0.iopaths[0].fall.to_ps(corner="max", timescale_ps=sdf.timescale_ps), 35)
        self.assertEqual(c0.timing_checks[1].kind, "HOLD")
        self.assertEqual(c0.timing_checks[1].limit.to_ps(corner="typ", timescale_ps=sdf.timescale_ps), 80)

        # Bad SDF syntax raises SIM-020 cleanly
        with self.assertRaises(SimulationError):
            parse_sdf_text("(DELAYFILE (TIMESCALE 1ns)")

    def test_kernel_iopath_interconnect_and_setup_hold_violations(self) -> None:
        c = SimCircuit("timing_unit")
        clk = c.add_net("clk", is_pi=True)
        d = c.add_net("d", is_pi=True)
        tie0 = c.add_net("tie0")
        q = c.add_net("q", is_po=True)
        c.add_node("t0", GateType.TIE0, output_net_id=tie0, prop_delay_ps=0)
        ff_nid = c.add_node(
            "u_ff",
            GateType.DFF,
            input_net_ids=(d, clk, tie0, tie0),
            output_net_id=q,
            prop_delay_ps=20,
            hier_instance="u_ff",
        )

        k = EventSimulationKernel(c)
        sdf_txt = """
        (DELAYFILE
          (SDFVERSION "3.0")
          (DESIGN "timing_unit")
          (TIMESCALE 1ps)
          (CELL
            (CELLTYPE "GEN_DFF")
            (INSTANCE u_ff)
            (DELAY (ABSOLUTE (IOPATH CK Q (15:15:15) (25:25:25))))
            (TIMINGCHECK
              (SETUP D (posedge CK) (40))
              (HOLD  D (posedge CK) (30))
            )
          )
        )
        """
        rep = apply_sdf(k, parse_sdf_text(sdf_txt), corner="typ", enable_timing_checks=True)
        self.assertEqual(rep.iopaths_applied, 1)
        self.assertEqual(rep.timingchecks_applied, 2)

        # 1) Setup violation: D transitions only 10ps (< 40ps limit) before posedge clk -> Q becomes 'X'
        k.set_pi("clk", "0")
        k.set_pi("d", "0")
        k.advance(100)
        k.set_pi("d", "1")
        k.advance(10)
        k.set_pi("clk", "1")
        k.advance(50)
        self.assertEqual(k.measure("q"), "X")
        self.assertEqual(len(k.timing_violations), 1)
        self.assertEqual(k.timing_violations[0].kind, "SETUP")
        self.assertEqual(k.timing_violations[0].observed_ps, 10)

        # 2) Clean setup (>= 40ps) captures '1' cleanly with asymmetric rise delay (15ps)
        k.set_pi("clk", "0")
        k.advance(100)
        k.set_pi("d", "1")
        k.advance(60)
        k.set_pi("clk", "1")
        k.advance(10)
        self.assertEqual(k.measure("q"), "X")  # rise=15ps hasn't elapsed yet
        k.advance(10)
        self.assertEqual(k.measure("q"), "1")
        self.assertEqual(len(k.timing_violations), 1)

        # 3) Hold violation: D transitions 20ps (< 30ps limit) AFTER posedge clk -> HOLD violation + Q='X'
        k.set_pi("d", "0")
        k.advance(20)
        self.assertEqual(k.measure("q"), "X")
        self.assertEqual(len(k.timing_violations), 2)
        self.assertEqual(k.timing_violations[1].kind, "HOLD")
        self.assertEqual(k.timing_violations[1].observed_ps, 20)
        self.assertEqual(ff_nid, k.circuit.nodes[ff_nid].node_id)

    def test_m086_sdf_serial_sim_catches_missing_lockup_race_and_passes_with_lockup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            # A) Single-domain chain WITHOUT lockup + clock skew / hold constraint -> FAILS M086 check
            dut_no_lockup = tmp / "no_lockup.v"
            dut_no_lockup.write_text(
                """
                module no_lockup(clk, a0, a1, y);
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
            setup_nolock = tmp / "nolock_setup"
            tb_nolock = tmp / "tb_nolock_serial.v"
            sdf_nolock = tmp / "nolock.sdf"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_no_lockup.as_posix()}"
                    set_current_design no_lockup
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_nolock.as_posix()}" -verilog -replace
                    """
                )
            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_nolock.with_suffix('.vg').as_posix()}"
                    set_current_design no_lockup
                    dofile "{setup_nolock.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_nolock.as_posix()}" -verilog -serial -replace
                    """
                )
                # Annotate realistic SDF: u_f0 launches fast (20ps + 10ps wire), u_f1 needs 80ps hold (or has skewed clock)
                sdf_nolock.write_text(
                    """
                    (DELAYFILE
                      (SDFVERSION "3.0")
                      (DESIGN "no_lockup")
                      (TIMESCALE 1ps)
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f0)
                        (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20)))))
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f1)
                        (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20))))
                        (TIMINGCHECK
                          (SETUP SI (posedge CK) (40))
                          (HOLD  SI (posedge CK) (80))))
                      (CELL (CELLTYPE "no_lockup") (INSTANCE *)
                        (DELAY (ABSOLUTE
                          (INTERCONNECT u_f0.Q u_f1.SI (10))
                          (INTERCONNECT clk u_f1.CK (5))))))
                    """,
                    encoding="utf-8",
                )
                rdf_msg = rt2.eval(f'read_sdf "{sdf_nolock.as_posix()}" -corner typ')
                self.assertIn("iopaths=2", rdf_msg)
                self.assertIn("timingchecks=2", rdf_msg)
                self.assertIn("corner typ timing_checks on", rt2.eval("get_sdf_options"))

                res_fail = rt2.eval(f'run_testbench_simulations "{tb_nolock.as_posix()}" -parallel_monitor')
                self.assertIn("FAILED", res_fail)
                tv_rep = rt2.eval("report_timing_violations")
                self.assertIn("HOLD violation on 'u_f1'", tv_rep)

                st_fail = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertFalse(st_fail["passed"])
                self.assertGreater(st_fail["timing_violation_count"], 0)
                self.assertEqual(st_fail["timing_violations"][0]["kind"], "HOLD")

            # B) Same two flops split across clk1/clk2 where insert_test_logic inserts GEN_LOCKUP_L -> PASSES cleanly!
            dut_lock = tmp / "with_lockup.v"
            dut_lock.write_text(
                """
                module with_lockup(clk1, clk2, a0, a1, y);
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
            setup_lock = tmp / "lock_setup"
            tb_lock = tmp / "tb_lock_serial.v"
            sdf_lock = tmp / "lock.sdf"

            with TessentShellRuntime() as rt3:
                load_generic_stdcell_library(rt3.cell_registry)
                ins_out = rt3.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_lock.as_posix()}"
                    set_current_design with_lockup
                    add_clocks 0 clk1 -period 100
                    add_clocks 0 clk2 -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    """
                )
                self.assertIn("lockups=1", ins_out)
                rt3.eval(f'write_atpg_setup "{setup_lock.as_posix()}" -verilog -replace')

            with TessentShellRuntime() as rt4:
                load_generic_stdcell_library(rt4.cell_registry)
                rt4.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_lock.with_suffix('.vg').as_posix()}"
                    set_current_design with_lockup
                    dofile "{setup_lock.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_lock.as_posix()}" -verilog -serial -replace
                    """
                )
                # Identical fast clk-to-Q (20ps) & strict HOLD(80ps) / SETUP(40ps) on u_f1, plus lockup delay (25ps)
                sdf_lock.write_text(
                    """
                    (DELAYFILE
                      (SDFVERSION "3.0")
                      (DESIGN "with_lockup")
                      (TIMESCALE 1ps)
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f0)
                        (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20)))))
                      (CELL (CELLTYPE "GEN_LOCKUP_L") (INSTANCE ts_lockup_1)
                        (DELAY (ABSOLUTE (IOPATH EN Q (25:25:25)))))
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f1)
                        (DELAY (ABSOLUTE (IOPATH CK Q (20:20:20))))
                        (TIMINGCHECK
                          (SETUP SI (posedge CK) (40))
                          (HOLD  SI (posedge CK) (80))))
                      (CELL (CELLTYPE "with_lockup") (INSTANCE *)
                        (DELAY (ABSOLUTE
                          (INTERCONNECT u_f0.Q ts_lockup_1.D (10))
                          (INTERCONNECT ts_lockup_1.Q u_f1.SI (10))))))
                    """,
                    encoding="utf-8",
                )
                rt4.eval("set_sdf_options -corner typ -timing_checks on -fail_on_violation on")
                rt4.eval(f'read_sdf "{sdf_lock.as_posix()}"')
                self.assertIn("timingchecks=2", rt4.eval("report_sdf"))

                res_ok = rt4.eval(f'run_testbench_simulations "{tb_lock.as_posix()}" -parallel_monitor')
                self.assertIn("no error between simulated and expected patterns", res_ok)
                self.assertIn("0 timing violations", rt4.eval("report_timing_violations"))

                del_msg = rt4.eval("delete_sdf")
                self.assertIn("cleared", del_msg)
                self.assertIn("No SDF file", rt4.eval("report_sdf"))


if __name__ == "__main__":
    unittest.main()
