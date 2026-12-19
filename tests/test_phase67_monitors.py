"""Phase 67 / Milestone M085 verification tests.

Verifies Tessent runtime clock & parallel shift cell monitoring:
- ``ClockPeriodMonitor``: 1% clock period tolerance enforcement across
  ``TESSENT_CLOCK_MONITOR_CYCLES``, and OCC fast-clock transition / shift
  gating glitch detection (``OCC_GLITCH``).
- ``ParallelShiftMonitor`` (``SIM_PARALLEL_MONITOR`` / ``SIM_SHIFT_DEBUG``):
  compares every internal scan cell on every serial shift cycle during
  ``LOAD`` / ``UNLOAD``.
- **M085:** Intentional internal scan-cell shift faults immediately pinpoint
  exact ``(chain_name, cell_idx, hier_instance, shift_cycle, expected_bit, actual_bit)``
  before reaching ``scan_out``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import GateType, load_generic_stdcell_library
from agent_mama.shell import TessentShellRuntime
from agent_mama.sim import (
    ClockPeriodMonitor,
    EventSimulationKernel,
    MonitorOptions,
    SimCircuit,
    SimulationOptions,
    TestbenchSimulator,
)


def _setup_4ff_serial_bundle(tmp: Path) -> tuple[Path, Path, Path, Path]:
    dut = tmp / "p67_4ff.v"
    dut.write_text(
        """
        module p67_4ff(clk, a0, a1, a2, a3, y0, y1);
          input clk, a0, a1, a2, a3;
          output y0, y1;
          wire q0, q1, q2, q3, w0, w1;
          GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
          GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
          GEN_DFF  u_f2 (.D(a2), .CK(clk), .Q(q2));
          GEN_DFF  u_f3 (.D(a3), .CK(clk), .Q(q3));
          GEN_AND2 u_a0 (.A(q0), .B(q1), .Y(w0));
          GEN_OR2  u_o0 (.A(q2), .B(q3), .Y(w1));
          GEN_XOR2 u_y0 (.A(w0), .B(w1), .Y(y0));
          GEN_NAND2 u_y1 (.A(w0), .B(q2), .Y(y1));
        endmodule
        """,
        encoding="utf-8",
    )
    setup_base = tmp / "p67_setup"
    with TessentShellRuntime() as rt:
        load_generic_stdcell_library(rt.cell_registry)
        rt.eval(
            f"""
            set_context dft -scan
            read_verilog "{dut.as_posix()}"
            set_current_design p67_4ff
            add_clocks 0 clk -period 100
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan on
            write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
            """
        )
    return setup_base.with_suffix(".vg"), setup_base.with_suffix(".dofile"), dut, setup_base


class Phase67MonitorsTests(unittest.TestCase):
    """Verify M085 ClockPeriodMonitor & ParallelShiftMonitor exact localization."""

    def test_clock_period_monitor_tolerance_cycles_and_occ_glitch(self) -> None:
        c = SimCircuit("clk_occ_demo")
        c.add_net("clk", is_pi=True)
        c.add_net("occ_clk", is_pi=True)
        c.add_net("ts_se", is_pi=True)

        k = EventSimulationKernel(c)
        mon = ClockPeriodMonitor(
            MonitorOptions(
                clock_monitor=True,
                clock_tolerance_pct=1.0,
                clock_monitor_cycles=3,
                occ_clock_periods_ps={"occ_clk": 20_000},
            )
        )
        mon.attach(
            k,
            {"clk": 100_000},
            clock_off_states={"clk": "0", "occ_clk": "0"},
            scan_enable_nets=("ts_se",),
            occ_clocks=("occ_clk",),
        )

        k.set_pi("clk", "0")
        k.set_pi("occ_clk", "0")
        k.set_pi("ts_se", "0")
        k.advance(1000)

        # Edge 0 (baseline) + Edge 1 (+100_000 ps = 0% error) + Edge 2 (+100_500 ps = 0.5% within 1%)
        for dt in (100_000, 100_500):
            k.set_pi("clk", "1")
            k.advance(50_000)
            k.set_pi("clk", "0")
            k.advance(dt - 50_000)
        k.set_pi("clk", "1")  # Edge 2 at +100_500ps
        k.advance(50_000)
        k.set_pi("clk", "0")
        self.assertEqual(len(mon.violations), 0)

        # Edge 3 drifted (+102_000 ps = 2% error > 1%) -> triggers PERIOD violation
        k.advance(52_000)
        k.set_pi("clk", "1")
        k.advance(50_000)
        k.set_pi("clk", "0")
        self.assertEqual(len(mon.violations), 1)
        self.assertEqual(mon.violations[0].kind, "PERIOD")
        self.assertEqual(mon.violations[0].clock_name, "clk")
        self.assertEqual(mon.violations[0].cycle_idx, 3)
        self.assertEqual(mon.violations[0].observed_ps, 102_000)

        # Cycles beyond clock_monitor_cycles=3 should NOT add further period violations
        k.advance(80_000)
        k.set_pi("clk", "1")
        k.advance(20_000)
        k.set_pi("clk", "0")
        k.advance(90_000)
        k.set_pi("clk", "1")
        k.advance(10_000)
        k.set_pi("clk", "0")
        self.assertEqual(len(mon.violations), 1)

        # Toggle occ_clk while ts_se == "1" -> OCC_GLITCH detected immediately
        k.set_pi("ts_se", "1")
        k.advance(500)
        k.set_pi("occ_clk", "1")
        k.advance(500)
        self.assertEqual(mon.violations[-1].kind, "OCC_GLITCH")
        self.assertEqual(mon.violations[-1].clock_name, "occ_clk")

        mon.detach_all()

    def test_m085_parallel_shift_monitor_clean_and_exact_cell_bug_localization(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_vg, dofile_p, _, _ = _setup_4ff_serial_bundle(tmp)
            ser_v = tmp / "tb_4ff_serial.v"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_vg.as_posix()}"
                    set_current_design p67_4ff
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{ser_v.as_posix()}" -verilog -serial -replace
                    """
                )

                # 1) Clean monitored simulation via shell flags + status dictionary check
                opt_msg = rt.eval(
                    "set_simulation_options -clock_monitor on -parallel_monitor on "
                    "-shift_debug on -clock_tolerance_pct 1.0 -clock_monitor_cycles 10"
                )
                self.assertIn("parallel_monitor=on", opt_msg)
                self.assertIn("parallel_monitor on", rt.eval("get_simulation_options"))

                clean_out = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", clean_out)

                st = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st["passed"])
                self.assertEqual(st["monitors"]["clock_violation_count"], 0)
                self.assertEqual(st["monitors"]["shift_mismatch_count"], 0)
                self.assertGreater(st["monitors"]["clock_edges_checked"], 0)
                self.assertGreater(st["monitors"]["shift_cycles_checked"], 0)

                logs_txt = rt.eval("report_simulation_logs")
                self.assertIn("[SHIFT_DEBUG]", logs_txt)
                self.assertIn("monitors: clock_edges=", logs_txt)

                # 2) Inject an intentional shift fault stuck at '0' on mid-chain cell u_f2 (cell_idx=2)
                assert rt.session.flat_model is not None
                kernel_bug = EventSimulationKernel.from_flat_model(rt.session.flat_model)
                f2_q_net: int | None = None
                for nd in kernel_bug.circuit.nodes:
                    if nd.gate_type == GateType.DFF and nd.hier_instance == "u_f2":
                        f2_q_net = nd.output_net_id
                        break
                assert f2_q_net is not None
                # Force internal scan cell u_f2's Q stuck at 0 during serial shift
                kernel_bug.force(f2_q_net, "0")

                bug_opts = SimulationOptions(
                    monitors=MonitorOptions(
                        clock_monitor=True,
                        parallel_monitor=True,
                        shift_debug=True,
                        stop_on_first_shift_bug=True,
                    )
                )
                res_bug = TestbenchSimulator(bug_opts).run_bundle(
                    ser_v,
                    flat_model=rt.session.flat_model,
                    kernel=kernel_bug,
                    plusargs="+CHAINTEST=1",
                )
                self.assertFalse(res_bug.passed)
                self.assertIsNotNone(res_bug.monitor_report)
                assert res_bug.monitor_report is not None
                self.assertGreaterEqual(len(res_bug.monitor_report.shift_mismatches), 1)

                first_mm = res_bug.monitor_report.shift_mismatches[0]
                self.assertEqual(first_mm.chain_name, "chain_0")
                self.assertEqual(first_mm.cell_idx, 2)
                self.assertEqual(first_mm.hier_instance, "u_f2")
                self.assertEqual(first_mm.expected_bit, "1")
                self.assertEqual(first_mm.actual_bit, "0")
                self.assertEqual(first_mm.phase, "LOAD")
                self.assertGreaterEqual(first_mm.shift_cycle, 2)
                self.assertIn("[PARALLEL_MON] MISMATCH", "\n".join(res_bug.pattern_logs))


if __name__ == "__main__":
    unittest.main()
