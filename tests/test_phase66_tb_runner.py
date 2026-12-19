"""Phase 66 / Milestone M084 verification tests.

Verifies the native Verilog testbench runner (``agent_mama.sim.simulator``):
- Loading ``.v.cfg``, multi-chunk ``.v.<N>.vec``, ``.v.po.name``, and
  ``.v.chain.name`` testbench bundles without Layer 2 ``sim -> atpg`` coupling.
- Plusargs parsing & enforcement: ``+STARTPAT``, ``+ENDPAT``, ``+CHAINTEST``,
  ``+SKIP_SETUP``, ``+END_AFTER_SETUP``, and ``+CONFIG``.
- **M084:** End-to-end execution of BOTH **Parallel** and **Serial**
  ``write_patterns -verilog`` testbenches on scan-inserted designs with zero
  miscompares (``no error between simulated and expected patterns``).
- Shell integration: ``run_testbench_simulations``, ``check_testbench_simulations``,
  ``set_simulation_options``, ``get_simulation_options``, and
  ``report_simulation_logs``, plus intentional corruption mismatch pinpointing.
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
    TestbenchSimulator,
    load_testbench_bundle,
    parse_plusargs,
)


def _create_scan_atpg_runtime(tmp: Path) -> tuple[Path, Path]:
    """Elaborate, scan-insert, and generate ATPG setup files in ``tmp``."""
    vp = tmp / "p66_dut.v"
    vp.write_text(
        """
        module p66_dut(clk, a0, a1, b0, b1, y0, y1);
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
    setup_base = tmp / "p66_setup"
    with TessentShellRuntime() as rt:
        load_generic_stdcell_library(rt.cell_registry)
        rt.eval(
            f"""
            set_context dft -scan
            read_verilog "{vp.as_posix()}"
            set_current_design p66_dut
            add_clocks 0 clk -period 100
            set_system_mode analysis -ignore_errors
            insert_test_logic -scan on
            write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
            """
        )
    return setup_base.with_suffix(".vg"), setup_base.with_suffix(".dofile")


class Phase66TbRunnerTests(unittest.TestCase):
    """Verify M084 Parallel & Serial native testbench execution & shell commands."""

    def test_plusargs_parsing(self) -> None:
        pa = parse_plusargs("+STARTPAT=2 +ENDPAT=5 +CHAINTEST=1 +SKIP_SETUP +CONFIG=/tmp/override.cfg")
        self.assertEqual(pa.startpat, 2)
        self.assertEqual(pa.endpat, 5)
        self.assertTrue(pa.chaintest_only)
        self.assertTrue(pa.skip_setup)
        self.assertFalse(pa.end_after_setup)
        self.assertEqual(pa.config_override, Path("/tmp/override.cfg"))

    def test_m084_parallel_and_serial_end_to_end_zero_miscompares(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_vg, dofile_p = _create_scan_atpg_runtime(tmp)
            par_v = tmp / "tb_parallel.v"
            ser_v = tmp / "tb_serial.v"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_vg.as_posix()}"
                    set_current_design p66_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{par_v.as_posix()}" -verilog -parallel -replace
                    write_patterns "{ser_v.as_posix()}" -verilog -serial -MAXloads 3 -replace
                    """
                )
                total_pats = rt.session.pattern_set.pattern_count if rt.session.pattern_set else 0
                self.assertGreaterEqual(total_pats, 4)

                # Multi-chunk serial bundle verification
                bundle_ser = load_testbench_bundle(ser_v)
                self.assertEqual(bundle_ser.config.mode, "serial")
                self.assertGreaterEqual(len(bundle_ser.config.vec_files), 2)
                self.assertEqual(len(bundle_ser.vectors), total_pats)

                # 1) Execute PARALLEL testbench natively via shell command
                par_out = rt.eval(f'run_testbench_simulations "{par_v.as_posix()}"')
                self.assertIn("mode=parallel", par_out)
                self.assertIn("no error between simulated and expected patterns", par_out)
                self.assertIn(f"passed={total_pats}/{total_pats}", par_out)

                chk_par = rt.eval("check_testbench_simulations -report_status")
                self.assertIn("PASS", chk_par)

                # 2) Execute SERIAL testbench natively via shell command
                ser_out = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}"')
                self.assertIn("mode=serial", ser_out)
                self.assertIn("no error between simulated and expected patterns", ser_out)
                self.assertIn(f"passed={total_pats}/{total_pats}", ser_out)

                dict_raw = rt.eval("check_testbench_simulations -get_status_dictionary")
                st_dict = json.loads(dict_raw)
                self.assertEqual(st_dict["status"], "PASS")
                self.assertTrue(st_dict["passed"])
                self.assertEqual(st_dict["mode"], "serial")
                self.assertEqual(st_dict["mismatch_count"], 0)
                self.assertEqual(st_dict["patterns_simulated"], total_pats)

                logs_txt = rt.eval("report_simulation_logs")
                self.assertIn("simulator.compilation_log", logs_txt)
                self.assertIn("no error between simulated and expected patterns", logs_txt)

    def test_plusargs_range_chaintest_setup_and_config_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_vg, dofile_p = _create_scan_atpg_runtime(tmp)
            ser_v = tmp / "tb_pa.v"
            alt_cfg = tmp / "alt_override.cfg"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_vg.as_posix()}"
                    set_current_design p66_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{ser_v.as_posix()}" -verilog -serial -replace
                    """
                )

                # +STARTPAT / +ENDPAT window
                r_win = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}" -STARTPAT 1 -ENDPAT 2')
                self.assertIn("patterns=2", r_win)
                self.assertIn("no error between simulated and expected patterns", r_win)

                # +CHAINTEST only (simulates only pattern_type == chain_test)
                r_ch = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}" -CHAINTEST')
                self.assertIn("patterns=1", r_ch)
                self.assertIn("no error between simulated and expected patterns", r_ch)

                # +END_AFTER_SETUP +SKIP_SETUP
                r_setup = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}" -END_AFTER_SETUP -SKIP_SETUP')
                self.assertIn("setup completed (+END_AFTER_SETUP=1)", r_setup)
                self.assertIn("patterns=0", r_setup)

                # +CONFIG override switching mode from serial to parallel via alt_cfg
                orig_cfg_txt = Path(f"{ser_v}.cfg").read_text(encoding="utf-8")
                alt_cfg.write_text(orig_cfg_txt.replace("MODE = serial", "MODE = parallel"), encoding="utf-8")
                r_cfg = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}" -CONFIG "{alt_cfg.as_posix()}"')
                self.assertIn("mode=parallel", r_cfg)
                self.assertIn("no error between simulated and expected patterns", r_cfg)

    def test_corrupted_vector_mismatch_pinpointing_and_sim_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scan_vg, dofile_p = _create_scan_atpg_runtime(tmp)
            par_v = tmp / "tb_bad.v"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{scan_vg.as_posix()}"
                    set_current_design p66_dut
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{par_v.as_posix()}" -verilog -parallel -replace
                    """
                )

                opt_msg = rt.eval("set_simulation_options -default_gate_delay_ps 5 -max_mismatches 25 -store_simulation_waveforms on")
                self.assertIn("gate_delay=5ps", opt_msg)
                self.assertIn("gate_delay_ps 5", rt.eval("get_simulation_options"))

                # Corrupt pattern 1's PO_EXP bit 0 ('0'<->'1') in tb_bad.v.0.vec
                vec0 = Path(f"{par_v}.0.vec")
                lines = vec0.read_text(encoding="utf-8").splitlines()
                in_p1 = False
                for i, ln in enumerate(lines):
                    if ln.strip().startswith("BEGIN_VECTOR id=1"):
                        in_p1 = True
                    elif in_p1 and ln.strip().startswith("PO_EXP "):
                        bits = list(ln.strip()[7:].strip())
                        for j, b in enumerate(bits):
                            if b in ("0", "1"):
                                bits[j] = "1" if b == "0" else "0"
                                break
                        lines[i] = f"  PO_EXP {''.join(bits)}"
                        break
                vec0.write_text("\n".join(lines) + "\n", encoding="utf-8")

                fail_msg = rt.eval(f'run_testbench_simulations "{par_v.as_posix()}"')
                self.assertIn("FAILED", fail_msg)

                with self.assertRaises(SimulationError):
                    rt.eval("check_testbench_simulations")

                st = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertEqual(st["status"], "FAIL")
                self.assertFalse(st["passed"])
                self.assertGreaterEqual(st["mismatch_count"], 1)
                self.assertEqual(st["mismatches"][0]["pattern_id"], 1)
                self.assertEqual(st["mismatches"][0]["kind"], "PO")


if __name__ == "__main__":
    unittest.main()
