"""Phase 75 (Part B) & Milestone M096 Tests: IEEE 1149.1/1149.6 BoundaryScan Plugin."""

from __future__ import annotations

from pathlib import Path
import json
import tempfile
import unittest

from agent_mama.core.models import BitRef, DesignIR, Instance, ModuleDef, Net, PinDirection, Port
from agent_mama.core import load_generic_stdcell_library
from agent_mama.dft.plugins import parse_bsdl_text
from agent_mama.errors import ConstraintError
from agent_mama.shell import TessentShellRuntime


def _build_bscan_dut(name: str = "bscan_dut", *, with_linkage: bool = False) -> DesignIR:
    mod = ModuleDef(name=name)
    for pn in ("in_a", "in_b"):
        mod.add_port(Port(name=pn, direction=PinDirection.INPUT))
        mod.add_net(Net(name=pn))
    if with_linkage:
        mod.add_port(Port(name="vdd_ref", direction=PinDirection.INPUT))
        mod.add_net(Net(name="vdd_ref"))
    for pn in ("out_y", "out_z"):
        mod.add_port(Port(name=pn, direction=PinDirection.OUTPUT))
        mod.add_net(Net(name=pn))

    mod.add_instance(
        Instance(
            name="u_inv0",
            cell_or_module="GEN_INV",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="in_a"),), "Y": (BitRef(net_name="out_y"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_buf0",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="in_b"),), "Y": (BitRef(net_name="out_z"),)},
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


class TestPhase75BscanPlugin(unittest.TestCase):
    """Verify Phase 75 BoundaryScan plugin synthesis, BSDL compliance, DRCs, and M096 simulation."""

    def test_bscan_tap_bsr_insertion_and_port_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tsdb_dir = Path(tmpdir) / "tsdb_outdir"
            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.design = _build_bscan_dut("bscan_spec_soc", with_linkage=True)
                sh.eval(f"set_tsdb_output_directory {tsdb_dir.as_posix()}")
                sh.eval("set_context dft -boundary_scan")
                sh.eval("set_boundary_scan_options -standard 1149.1 -ir_width 4 -idcode 0x1A2B3C4D -package FCBGA256")
                sh.eval("set_boundary_scan_port_options -port vdd_ref -linkage on")
                sh.eval("set_boundary_scan_port_options -port in_a -cell BC_4")
                sh.eval("add_tap_instructions -name USER_MBIST -opcode 0x9 -register MBIST_DR -width 8")
                opts = json.loads(sh.eval("get_boundary_scan_options"))
                self.assertEqual(opts["ir_width"], 4)
                self.assertIn("USER_MBIST", opts["instructions"])

                sh.eval("delete_tap_instructions -name USER_MBIST")
                sh.eval("create_dft_specification -sections BoundaryScan")
                sh.eval("validate_dft_specification -strict")
                sh.eval("set_system_mode analysis -ignore_errors")
                proc_rep = sh.eval("process_dft_specification")
                self.assertIn("bscan", proc_rep)

                rep = sh.eval("report_boundary_scan")
                self.assertIn("BOUNDARY_LENGTH=4", rep)
                self.assertIn("BC_4 port=in_a", rep)
                self.assertNotIn("port=vdd_ref", rep)

                info = sh.eval("get_tsdb_instrument_info")
                self.assertIn("_bscan.instrument", str(info))

                # Design elaborates cleanly with TAP + BSR cells
                fm_rep = sh.eval("create_flat_model")
                self.assertGreater(int(fm_rep), 0)

    def test_bsdl_generation_round_trip_and_compliance_drcs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bsdl_path = Path(tmpdir) / "chip.bsdl"
            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.design = _build_bscan_dut("bsdl_soc")
                sh.eval("set_context dft -boundary_scan")
                sh.eval("insert_boundary_scan -ir_width 4 -idcode 0x2468ACE1")
                sh.eval(f"write_bsdl {bsdl_path.as_posix()} -replace")
                text = bsdl_path.read_text(encoding="utf-8")
                self.assertIn("entity bsdl_soc is", text)
                self.assertIn("STD_1149_1_2001", text)
                self.assertIn("BYPASS (1111)", text)
                self.assertIn("EXTEST (0000)", text)

                read_msg = sh.eval(f"read_bsdl {bsdl_path.as_posix()}")
                self.assertIn("bsdl_soc", read_msg)
                chk_ok = sh.eval("check_bsdl")
                self.assertIn("status=PASS", chk_ok)

                # Clean DRC run for I4-I6 when tck is oscillating
                drc_clean = sh.eval("check_design_rules -ignore_errors")
                self.assertNotIn("[I4]", drc_clean)
                self.assertNotIn("[I5]", drc_clean)
                self.assertNotIn("[I6]", drc_clean)

                # Fault injection 1: Tied tck -> I4 & BYPASS invalid -> I5 & missing cell -> I6
                sh.eval("set_context dft -boundary_scan")
                sh.eval("add_tied_signals 0 tck")
                sh.session.design.attributes["bscan_metadata"]["instructions"]["BYPASS"]["opcode"] = 2
                sh.session.design.get_top_module().instances.pop("u_bscan_cell_0", None)
                drc_fault = sh.eval("check_design_rules -ignore_errors")
                self.assertIn("[I4]", drc_fault)
                self.assertIn("[I5]", drc_fault)
                self.assertIn("[I6]", drc_fault)

                # Fault injection 2: Corrupt BSDL BYPASS encoding -> check_bsdl fails
                bad_bsdl = Path(tmpdir) / "bad.bsdl"
                bad_bsdl.write_text(text.replace("BYPASS (1111)", "BYPASS (1010)"), encoding="utf-8")
                sh.eval(f"read_bsdl {bad_bsdl.as_posix()}")
                chk_fail = sh.eval("check_bsdl -ignore_errors")
                self.assertIn("status=FAIL", chk_fail)
                with self.assertRaises(ConstraintError):
                    sh.eval("check_bsdl")
                parsed = parse_bsdl_text(text)
                self.assertEqual(parsed.boundary_length, 4)

    def test_m096_boundary_scan_extest_intest_bypass_idcode_simulation(self) -> None:
        """Milestone M096: compliant .bsdl + boundary-scan testbench passes simulation."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tsdb_dir = root / "tsdb"
            bsdl_file = root / "m096_soc.bsdl"
            svf_file = root / "m096_bscan.svf"
            tb_file = root / "m096_bscan_tb.v"

            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.design = _build_bscan_dut("m096_soc")
                sh.eval(f"set_tsdb_output_directory {tsdb_dir.as_posix()}")
                sh.eval("set_context dft -boundary_scan")
                sh.eval("insert_boundary_scan -ir_width 4 -idcode 0x149511C3")
                sh.eval(f"write_bsdl {bsdl_file.as_posix()} -replace")
                chk = sh.eval("check_bsdl")
                self.assertIn("status=PASS", chk)

                sh.eval("set_context patterns -bscan")
                pat_rep = sh.eval(
                    f"create_boundary_scan_patterns -modes all -svf {svf_file.as_posix()} -verilog {tb_file.as_posix()} -replace"
                )
                self.assertIn("extest", pat_rep)
                self.assertIn("bypass", pat_rep)
                self.assertIn("idcode", pat_rep)

                self.assertTrue(bsdl_file.exists())
                self.assertTrue(svf_file.exists())
                self.assertTrue(tb_file.exists())
                svf_txt = svf_file.read_text(encoding="utf-8")
                self.assertIn("SIR 4 TDI (F)", svf_txt)  # BYPASS
                self.assertIn("SIR 4 TDI (3)", svf_txt)  # IDCODE
                self.assertIn("SIR 4 TDI (0)", svf_txt)  # EXTEST
                self.assertIn("SIR 4 TDI (2)", svf_txt)  # INTEST

                # Simulate generated boundary-scan Verilog testbench against inserted TAP + BSR hardware
                sh.eval("set_context patterns -scan")
                sh.eval("set_system_mode analysis -ignore_errors")
                sim_rep = sh.eval(f"run_testbench_simulations {tb_file.as_posix()}")
                self.assertIn("no error between simulated and expected patterns", sim_rep)
                st = json.loads(sh.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st["passed"], f"BSCAN simulation failed: {st}")
                self.assertEqual(st["mismatch_count"], 0)


if __name__ == "__main__":
    unittest.main()
