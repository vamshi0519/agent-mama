"""Phase 73 / Milestone M093 verification tests.

Verifies the On-Chip Clock Controller (``OccPlugin``) Stage K plugin:
- ``DftSpecification/OCC`` synthesis across ``standard``, ``synchronous``, and
  ``mini`` topologies (flattenable gate-level clock chopper sub-modules + RTL).
- ``Core/Scan`` (``module_type: occ``) ``.tcd`` generation & TSDB instrument
  storage (``tsdb_outdir/instruments/<design>_<id>_occ.instrument/``).
- Shell commands: ``add_clock_controller``, ``delete_clock_controller``,
  ``report_clock_controllers``, ``set_clock_controller_pins``,
  ``set_occ_options``, ``get_occ_options``, ``insert_occ``, ``report_occ_tcd``,
  ``verify_occ_connections``, ``import_scan_mode -fast_capture_mode on``, and
  ``set_external_capture_options -pll_cycles 2``.
- Combined ``R``-family DRC checks: ``R18``, ``R19``, ``R27``, ``R28`` alongside
  Phase 72 ``R1``–``R5`` checks without evaluator collision.
- **M093:** At-speed transition (``LOC``) ATPG + parallel & serial simulation
  runs cleanly through inserted OCC clock choppers with zero mismatches.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    load_generic_stdcell_library,
)
from agent_mama.core.tcd_engine import TcdManager
from agent_mama.dft import DrcEngine
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.plugins import (
    OCC_STYLES,
    OccControllerSpec,
    OccPlugin,
    evaluate_occ_r_rules,
    evaluate_wrapper_r_rules,
    insert_occ_on_design,
)
from agent_mama.shell import TessentShellRuntime


def _build_at_speed_pipe(name: str = "pipe_core") -> DesignIR:
    """Two-stage scannable pipeline driven by ``clk`` with combinational path between stages."""
    mod = ModuleDef(name=name)
    for p, direction in (
        ("clk", PinDirection.INPUT),
        ("d_in", PinDirection.INPUT),
        ("ctrl_en", PinDirection.INPUT),
        ("si", PinDirection.INPUT),
        ("se", PinDirection.INPUT),
        ("so", PinDirection.OUTPUT),
        ("q_out", PinDirection.OUTPUT),
    ):
        mod.add_port(Port(name=p, direction=direction))
        mod.add_net(Net(name=p))

    for n in ("q0", "comb_d1", "q1"):
        mod.add_net(Net(name=n))

    mod.add_instance(
        Instance(
            name="u_ff0",
            cell_or_module="GEN_SDFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="d_in"),),
                "SI": (BitRef(net_name="si"),),
                "SE": (BitRef(net_name="se"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="q0"),),
            },
        )
    )
    mod.add_instance(
        Instance(
            name="u_comb_and",
            cell_or_module="GEN_AND2",
            is_leaf_cell=True,
            connections={
                "A": (BitRef(net_name="q0"),),
                "B": (BitRef(net_name="ctrl_en"),),
                "Y": (BitRef(net_name="comb_d1"),),
            },
        )
    )
    mod.add_instance(
        Instance(
            name="u_ff1",
            cell_or_module="GEN_SDFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="comb_d1"),),
                "SI": (BitRef(net_name="q0"),),
                "SE": (BitRef(net_name="se"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="so"),),
            },
        )
    )
    mod.add_instance(
        Instance(
            name="u_out_buf",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="so"),), "Y": (BitRef(net_name="q_out"),)},
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


class TestPhase73OccPlugin(unittest.TestCase):
    def _make_lib(self) -> CellLibraryRegistry:
        lib = CellLibraryRegistry()
        load_generic_stdcell_library(lib)
        return lib

    def test_all_three_occ_topologies_rtl_and_tcd(self) -> None:
        lib = self._make_lib()
        for style in OCC_STYLES:
            design = _build_at_speed_pipe(f"dut_{style}")
            ctrl = OccControllerSpec(
                controller_id="occ_main",
                style=style,
                target_clock="clk",
                fast_clock="fast_clk",
                slow_clock="clk",
                scan_enable="se",
                pll_cycles=2,
            )
            tcd_out = {}
            bundle = insert_occ_on_design(
                design,
                [ctrl],
                cell_registry=lib,
                tcd_core_out=tcd_out,
                design_id="gate",
            )
            top = design.get_top_module()
            occ_mod_name = f"dut_{style}_occ_occ_main"
            self.assertIn(occ_mod_name, design.modules)
            self.assertIn("u_occ_occ_main", top.instances)
            self.assertGreaterEqual(bundle["result"].intercepted_sinks, 2)
            # Downstream flip-flops now receive clk_out from the OCC chopper
            self.assertEqual(top.instances["u_ff0"].connections["CK"][0].net_name, "occ_clk_out_occ_main")
            self.assertEqual(top.instances["u_ff1"].connections["CK"][0].net_name, "occ_clk_out_occ_main")
            # Sub-module contains standard GEN_ICG + GEN_MUX2 chopper cells
            occ_mod = design.modules[occ_mod_name]
            self.assertIn("u_occ_icg", occ_mod.instances)
            self.assertIn("u_occ_clk_mux", occ_mod.instances)
            if style == "synchronous":
                self.assertIn("u_cdc_sync_0", occ_mod.instances)
                self.assertIn("u_cdc_sync_1", occ_mod.instances)
            elif style == "mini":
                self.assertIn("u_mini_arm_dff", occ_mod.instances)
            else:
                self.assertIn("u_cap_sr_0", occ_mod.instances)
            # Companion RTL & Core/Scan module_type: occ
            self.assertIn(f"module {occ_mod_name}", bundle["rtl_text"])
            tcd_core = bundle["tcd_core"]
            self.assertEqual(tcd_core.module_type, "occ")
            self.assertIn("fast_clk", {c.pin for c in tcd_core.clocks})

    def test_shell_occ_spec_tsdb_import_fast_capture_and_external_options(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tsdb_dir = tmp / "tsdb_outdir"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_at_speed_pipe("occ_soc")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')
                rt.eval("set_context dft -scan")
                rt.eval("add_clocks 0 clk -period 20")

                opt_msg = rt.eval("set_occ_options -type synchronous -pll_cycles 2 -fast_period_ps 2000 -slow_period_ps 20000")
                self.assertIn("synchronous", opt_msg)
                self.assertIn("synchronous", rt.eval("get_occ_options"))

                rt.eval("add_clock_controller c_fast -type synchronous -target_clock clk -fast_clock pll_fast_clk -slow_clock clk -scan_enable se")
                rt.eval("set_clock_controller_pins -controller c_fast -fast_clock pll_fast_clk -slow_clock clk -scan_enable se -test_mode occ_bypass")
                rep_ctrl = rt.eval("report_clock_controllers")
                self.assertIn("c_fast", rep_ctrl)
                self.assertIn("pll_fast_clk", rep_ctrl)

                spec_handle = rt.eval("create_dft_specification -sections OCC")
                self.assertIn("DftSpecification", spec_handle)
                self.assertIn("OCC", rt.eval("report_dft_specification"))
                self.assertEqual(rt.eval("validate_dft_specification -strict"), "PASS")
                rt.eval("set_system_mode analysis")
                proc_out = rt.eval("process_dft_specification")
                self.assertIn("occ", proc_out.lower())

                tsdb_info = rt.eval("get_tsdb_instrument_info")
                self.assertIn("occ_soc", tsdb_info)
                self.assertIn("occ", tsdb_info)

                occ_tcd_path = tsdb_dir / "instruments" / "occ_soc_gate_occ.instrument" / "occ_soc_occ.tcd"
                occ_v_path = tsdb_dir / "instruments" / "occ_soc_gate_occ.instrument" / "occ_soc_occ.v"
                self.assertTrue(occ_tcd_path.is_file())
                self.assertTrue(occ_v_path.is_file())

                tcd_mgr = TcdManager()
                cores = tcd_mgr.read_core_descriptions(occ_tcd_path)
                self.assertEqual(len(cores), 1)
                self.assertEqual(cores[0].module_type, "occ")
                self.assertIn("module_type : occ;", rt.eval("report_occ_tcd"))

                # Verify clean OCC DRC check passes
                ver_out = rt.eval("verify_occ_connections")
                self.assertIn("0 OCC R18/R19/R27/R28 violations", ver_out)

                # Switch to patterns -scan -> import OCC core with -fast_capture_mode on + set_external_capture_options -pll_cycles
                rt.eval("set_context patterns -scan")
                rt.eval(f'read_core_descriptions "{occ_tcd_path.as_posix()}"')
                rt.eval("import_scan_mode -core occ_soc -fast_capture_mode on")
                ext_out = rt.eval("set_external_capture_options -pll_cycles 3 -fast_capture_mode on -mode fast_capture")
                self.assertIn("pll_cycles=3", ext_out)
                self.assertIn("pll_cycles 3", rt.eval("get_external_capture_options"))
                self.assertTrue(rt.dispatcher.procfile.document.options["fast_capture_mode"])
                self.assertIn("pll_fast_clk", rt.dispatcher.simulation_options.monitors.occ_clock_periods_ps)

    def test_occ_r18_r19_r27_r28_drc_and_coexistence_with_wrapper(self) -> None:
        lib = self._make_lib()
        design = _build_at_speed_pipe("drc_occ")
        ctrl = OccControllerSpec(
            controller_id="c0",
            style="standard",
            target_clock="clk",
            fast_clock="fast_clk",
            slow_clock="slow_clk",
            scan_enable="se",
            test_mode="se",  # Same net as scan_en -> triggers R28
        )
        insert_occ_on_design(design, [ctrl], cell_registry=lib)
        top = design.get_top_module()
        # Break clk_out connection on u_occ_c0 so it reaches no sequential clock pin -> R27
        top.add_net(Net(name="dead_clk_out"))
        conns = dict(top.instances["u_occ_c0"].connections)
        conns["clk_out"] = (BitRef(net_name="dead_clk_out"),)
        top.instances["u_occ_c0"].connections = conns

        design.attributes["clocks"] = {"other_clk": {"period": 10.0}}
        # R18 (fast_clk tied "0"), R19 (slow_clk missing add_clocks), R27, R28
        ctx = DrcContext(
            design=design,
            cell_registry=lib,
            input_constraints={"fast_clk": "0"},
        )
        rids = {f.rule_id for f in evaluate_occ_r_rules(ctx)}
        self.assertEqual(rids, {"R18", "R19", "R27", "R28"})

        # Verify Wrapper R1 and OCC R18 both coexist cleanly on shared DrcEngine("R")
        with TessentShellRuntime() as rt:
            engine: DrcEngine = rt.dispatcher.drc_engine
            design.attributes["retargeting_config"] = {
                "core_name": "drc_occ",
                "core_chain_count": 4,
                "top_chain_count": 2,
            }
            rep = engine.check_design_rules(
                DrcContext(
                    design=design,
                    cell_registry=lib,
                    input_constraints={"fast_clk": "0"},
                ),
                ignore_errors=True,
            )
            fired = {v.rule_id for v in rep.violations}
            self.assertTrue({"R1", "R18", "R19", "R27", "R28"}.issubset(fired), f"Missing R rules in {fired}")

    def test_m093_at_speed_transition_atpg_and_simulation_through_occ(self) -> None:
        """Milestone M093: LOC transition ATPG + parallel/serial sim passes through inserted OCC."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tsdb_dir = tmp / "tsdb_outdir"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_at_speed_pipe("m093_pipe")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')

                # 1. Insert OCC clock chopper wrapping clk -> occ_clk_out_occ0
                rt.eval("set_context dft -scan")
                rt.eval("add_clocks 0 clk -period 20")
                rt.eval("add_clocks 0 fast_clk -period 2")
                rt.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
                rt.eval("add_clock_controller occ0 -type mini -target_clock clk -fast_clock fast_clk -slow_clock clk -scan_enable se -test_mode occ_bypass -pll_cycles 2 -fast_period_ps 2000 -slow_period_ps 20000")
                rt.eval("insert_occ")

                # Verify OCC DRCs pass cleanly
                self.assertIn("0 OCC R18/R19/R27/R28 violations", rt.eval("verify_occ_connections"))

                # 2. Switch to patterns -scan, constrain fast_capture_en=1 & occ_bypass=0 & capture_trigger=0
                rt.eval("set_context patterns -scan")
                rt.eval("add_clocks 0 clk -period 20 -shift")
                rt.eval("add_clocks 0 fast_clk -period 2 -capture")
                rt.eval("add_input_constraints 1 fast_capture_en")
                rt.eval("add_input_constraints 0 occ_bypass")
                rt.eval("add_input_constraints 0 occ_cap_trig")
                rt.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
                rt.eval("set_external_capture_options -pll_cycles 2 -fast_capture_mode on")

                rt.eval("set_system_mode analysis -ignore_errors")
                rt.eval("set_fault_type transition")
                rt.eval("create_faults")
                rt.eval("create_patterns -auto")
                self.assertIsNotNone(rt.session.pattern_set)
                self.assertGreater(rt.session.pattern_set.pattern_count, 0)
                rt.eval("simulate_patterns -source internal")

                # 3. Export parallel & serial Verilog testbenches and run native simulations through OCC
                par_v = tmp / "m093_par.v"
                ser_v = tmp / "m093_ser.v"
                rt.eval(f'write_patterns "{par_v.as_posix()}" -verilog -parallel -replace')
                rt.eval(f'write_patterns "{ser_v.as_posix()}" -verilog -serial -replace')
                rt.eval("set_simulation_options -parallel_monitor on")

                par_out = rt.eval(f'run_testbench_simulations "{par_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", par_out)
                par_st = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(par_st["passed"], f"Parallel sim failed: {par_st}")
                self.assertEqual(par_st["mismatch_count"], 0)

                ser_out = rt.eval(f'run_testbench_simulations "{ser_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", ser_out)
                ser_st = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(ser_st["passed"], f"Serial sim failed: {ser_st}")
                self.assertEqual(ser_st["mismatch_count"], 0)


if __name__ == "__main__":
    unittest.main()
