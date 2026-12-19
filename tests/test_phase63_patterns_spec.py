"""Phase 63 / Milestone M079 verification tests.

Verifies ``PatternsSpecification`` Configuration DOM and Multi-Step Pattern Flow:
- Strongly-typed DOM models: ``PatternsSpecification``, ``Patterns``,
  ``SimulationOptions``, ``AdvancedOptions``, ``TestStep``, and ``SdfInfo``
  with lossless ``ConfigNode`` & JSON round-tripping (``read_config_data``).
- Declarative shell commands: ``create_patterns_specification``,
  ``check_patterns_specification``, ``report_patterns_specification``,
  ``delete_patterns_specification``, and ``process_patterns_specification``.
- Automated multi-step Stuck-At + Transition ATPG execution writing
  ``simulation.data_dictionary``, ``patterns_spec_<pid>``, parallel & serial
  Verilog testbenches (``.v``/``.vec``/``.cfg``/``.name``), ``.stil``, and
  ``.patdb`` files directly into ``tsdb_outdir/patterns/``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import (
    AdvancedOptions,
    Patterns,
    PatternsSpecification,
    SdfInfo,
    SimulationOptions,
    TestStep,
    load_generic_stdcell_library,
)
from agent_mama.errors import ConstraintError
from agent_mama.shell import TessentShellRuntime


class Phase63PatternsSpecificationTests(unittest.TestCase):
    """Verify M079 declarative PatternsSpecification DOM and multi-step execution."""

    def test_m079_patterns_spec_dom_and_config_node_round_trip(self) -> None:
        spec = PatternsSpecification(
            design_name="soc_dom",
            design_id="rtl_v1",
            patterns_id="pat_dom",
            simulation_options=SimulationOptions(
                generate_verilog_testbench=True,
                parallel=True,
                serial=True,
                max_loads=4,
                extra_formats=("stil", "patdb"),
                sdf_info=SdfInfo(min_sdf="sdf/min.sdf", max_sdf="sdf/max.sdf", delay_mode="maximum"),
            ),
            advanced_options=AdvancedOptions(abort_limit=150, compression="high", x_fill="adjacent", n_detect=2),
            patterns=[
                Patterns(
                    patterns_id="pat_dom",
                    fault_type="stuck",
                    scan_mode="internal",
                    test_steps=[
                        TestStep(step_id="s0_sa", name="stuck_step", fault_type="stuck"),
                        TestStep(step_id="s1_tr", name="trans_step", fault_type="transition", skewed_load=True),
                    ],
                )
            ],
        )
        raw_d = spec.to_dict()
        rebuilt = PatternsSpecification.from_dict(raw_d)
        self.assertEqual(rebuilt.design_name, "soc_dom")
        self.assertEqual(rebuilt.simulation_options.sdf_info.max_sdf, "sdf/max.sdf")
        self.assertEqual(rebuilt.advanced_options.n_detect, 2)
        self.assertEqual(len(rebuilt.patterns[0].test_steps), 2)
        self.assertTrue(rebuilt.patterns[0].test_steps[1].skewed_load)

        cnode = spec.to_config_node()
        from_cfg = PatternsSpecification.from_config_node(cnode)
        self.assertEqual(from_cfg.patterns_id, "pat_dom")
        self.assertEqual(from_cfg.simulation_options.extra_formats, ("stil", "patdb"))
        self.assertEqual(from_cfg.patterns[0].test_steps[1].fault_type, "transition")

    def test_m079_declarative_multistep_process_patterns_specification(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "soc_p63.v"
            vp.write_text(
                """
                module soc_p63(clk, a0, a1, b0, b1, y0, y1);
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
            setup_base = tmp / "p63_setup"
            tsdb_dir = tmp / "tsdb_p63"

            with TessentShellRuntime() as rt_scan:
                load_generic_stdcell_library(rt_scan.cell_registry)
                rt_scan.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design soc_p63
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_base.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    read_verilog "{(tmp / 'p63_setup.vg').as_posix()}"
                    set_current_design soc_p63
                    dofile "{(tmp / 'p63_setup.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_patterns_specification -design_id p63_rtl -pattern_id multi_pat -fault_type stuck -fault_type transition -parallel -serial -stil -patdb -skewed_load -sdf timing/soc_p63.sdf -replace
                    """
                )
                chk = rt.eval("check_patterns_specification -pattern_id multi_pat")
                self.assertIn("PASS:", chk)
                rep_cfg = rt.eval("report_patterns_specification -pattern_id multi_pat")
                self.assertIn("PatternsSpecification(soc_p63,multi_pat)", rep_cfg)
                self.assertIn("SdfInfo", rep_cfg)

                # Overwrite guard without -replace
                with self.assertRaises(ConstraintError) as ow_err:
                    rt.eval("create_patterns_specification -pattern_id multi_pat")
                self.assertEqual(ow_err.exception.code, "CONS-004")

                summary = rt.eval("process_patterns_specification -pattern_id multi_pat -replace")
                self.assertIn("steps=2", summary)
                self.assertIn("simulation.data_dictionary", summary)

                # Verify TSDB patterns/ container and generated artifacts
                pat_root = tsdb_dir / "patterns"
                spec_file = pat_root / "soc_p63_p63_rtl.patterns_spec_multi_pat"
                pat_dir = pat_root / "soc_p63_p63_rtl.patterns_multi_pat"
                data_dict_path = pat_dir / "simulation.data_dictionary"
                self.assertTrue(spec_file.is_file())
                self.assertTrue(data_dict_path.is_file())

                dd = json.loads(data_dict_path.read_text(encoding="utf-8"))
                self.assertEqual(dd["design_name"], "soc_p63")
                self.assertEqual(dd["design_id"], "p63_rtl")
                self.assertEqual(dd["pattern_id"], "multi_pat")
                self.assertEqual(dd["sdf_info"]["typ_sdf"], "timing/soc_p63.sdf")
                self.assertEqual(len(dd["test_steps"]), 2)
                self.assertEqual(dd["test_steps"][0]["fault_type"], "stuck")
                self.assertEqual(dd["test_steps"][1]["fault_type"], "transition")
                self.assertGreater(dd["test_steps"][0]["test_coverage_pct"], 80.0)
                self.assertGreater(dd["test_steps"][1]["test_coverage_pct"], 70.0)

                for fname in (
                    "step_0_parallel.v",
                    "step_0_parallel.v.cfg",
                    "step_0_serial.v",
                    "step_0_serial.v.cfg",
                    "step_0.stil",
                    "step_0.patdb",
                    "step_1_parallel.v",
                    "step_1_serial.v",
                    "step_1.stil",
                    "step_1.patdb",
                    "patterns.json",
                ):
                    self.assertTrue((pat_dir / fname).is_file(), f"Missing generated file: {fname}")

                # Also verify read_config_data authored PatternsSpecification executes seamlessly
                rt.eval("delete_patterns_specification -all")
                rt.eval(
                    """
                    read_config_data {
                      PatternsSpecification(soc_p63,cfg_pat) {
                        design_id : cfg_v1;
                        SimulationOptions {
                          generate_verilog_testbench : true;
                          parallel : true;
                          serial : false;
                          extra_formats : wgl;
                        }
                        Patterns(cfg_pat) {
                          TestStep(sa_cfg) {
                            fault_type : stuck;
                            scan_mode : internal;
                          }
                        }
                      }
                    } -inline
                    """
                )
                cfg_sum = rt.eval("process_patterns_specification -pattern_id cfg_pat -replace")
                self.assertIn("steps=1", cfg_sum)
                cfg_dir = pat_root / "soc_p63_cfg_v1.patterns_cfg_pat"
                self.assertTrue((cfg_dir / "simulation.data_dictionary").is_file())
                self.assertTrue((cfg_dir / "sa_cfg.wgl").is_file())
                self.assertTrue((cfg_dir / "sa_cfg_parallel.v").is_file())


if __name__ == "__main__":
    unittest.main()
