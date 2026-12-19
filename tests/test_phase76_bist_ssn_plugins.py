"""Phase 76 & Milestones M097/M098 Verification Tests: LogicBist, Test Points, X-Bounding, MemoryBist, & SSN."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest

from agent_mama.core import load_generic_stdcell_library
from agent_mama.core.models import BitRef, DesignIR, Instance, ModuleDef, Net, PinDirection, Port
from agent_mama.dft.plugins import evaluate_lbist_b_rules, evaluate_xb_rules
from agent_mama.shell import TessentShellRuntime


def _build_low_obs_cone_design(name: str = "tp_cone_dut") -> DesignIR:
    """Construct a circuit with an 8-input gating bottleneck + deep cone for M097."""
    mod = ModuleDef(name=name)
    pis = ("i0", "i1", "i2", "i3", "i4", "i5", "i6", "i7", "sig_a", "sig_b")
    for pn in pis:
        mod.add_port(Port(name=pn, direction=PinDirection.INPUT))
        mod.add_net(Net(name=pn))
    mod.add_port(Port(name="y_out", direction=PinDirection.OUTPUT))
    mod.add_net(Net(name="y_out"))

    def _and(inst_n: str, a: str, b: str, y: str) -> None:
        mod.add_net(Net(name=y))
        mod.add_instance(
            Instance(
                name=inst_n,
                cell_or_module="GEN_AND2",
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=a),), "B": (BitRef(net_name=b),), "Y": (BitRef(net_name=y),)},
            )
        )

    _and("u_a01", "i0", "i1", "n01")
    _and("u_a23", "i2", "i3", "n23")
    _and("u_a45", "i4", "i5", "n45")
    _and("u_a67", "i6", "i7", "n67")
    _and("u_a03", "n01", "n23", "n03")
    _and("u_a47", "n45", "n67", "n47")
    _and("u_mask8", "n03", "n47", "gate_mask")

    # Deep payload cone gated strictly by 8-input AND gate_mask (probability 1/256)
    mod.add_net(Net(name="n_ab_xor"))
    mod.add_instance(
        Instance(
            name="u_pay_xor",
            cell_or_module="GEN_XOR2",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="sig_a"),), "B": (BitRef(net_name="sig_b"),), "Y": (BitRef(net_name="n_ab_xor"),)},
        )
    )
    mod.add_net(Net(name="n_ab_inv"))
    mod.add_instance(
        Instance(
            name="u_pay_inv",
            cell_or_module="GEN_INV",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="n_ab_xor"),), "Y": (BitRef(net_name="n_ab_inv"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_out_gate",
            cell_or_module="GEN_AND2",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="gate_mask"),), "B": (BitRef(net_name="n_ab_inv"),), "Y": (BitRef(net_name="y_out"),)},
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


def _build_full_soc_with_mem(name: str = "full8_soc") -> DesignIR:
    mod = ModuleDef(name=name)
    for pn in ("clk", "rst_n", "se", "si", "d_in"):
        mod.add_port(Port(name=pn, direction=PinDirection.INPUT))
        mod.add_net(Net(name=pn))
    for pn in ("so", "q_out"):
        mod.add_port(Port(name=pn, direction=PinDirection.OUTPUT))
        mod.add_net(Net(name=pn))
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
                "Q": (BitRef(net_name="q_out"),),
            },
        )
    )
    mod.add_instance(
        Instance(
            name="u_so_buf",
            cell_or_module="GEN_BUF",
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="q_out"),), "Y": (BitRef(net_name="so"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_sram0",
            cell_or_module="SRAM_256x16",
            is_leaf_cell=True,
            connections={"CK": (BitRef(net_name="clk"),)},
            attributes={"is_memory": True, "addr_width": 8, "data_width": 16, "clock_pin": "clk"},
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


def _extract_cov(sim_report: str) -> float:
    m = re.search(r"test_coverage\s*=\s*([0-9]+(?:\.[0-9]+)?)%", sim_report)
    if not m:
        raise AssertionError(f"Could not extract test_coverage from:\n{sim_report}")
    return float(m.group(1))


class TestPhase76BistSsnPlugins(unittest.TestCase):
    """Verify Phase 76 LogicBist, MemoryBist, SSN plugins & Milestones M097/M098."""

    def test_m097_test_points_and_x_bounding_improve_bist_coverage(self) -> None:
        """Milestone M097: Test points & X-bounding measurably improve -source bist coverage."""
        with TessentShellRuntime() as sh:
            load_generic_stdcell_library(sh.cell_registry)
            sh.session.design = _build_low_obs_cone_design("m097_dut")

            # 1. Baseline LFSR BIST simulation without test points
            sh.eval("set_context patterns -scan")
            sh.eval("set_system_mode analysis -ignore_errors")
            sh.eval("create_faults")
            base_rep = sh.eval("simulate_patterns -source bist -patterns 16 -seed 3")
            base_cov = _extract_cov(base_rep)

            # 2. Analyze + insert test points & X-bounding, then re-flatten & simulate -source bist
            sh.eval("set_context dft -test_points -force")
            sh.eval("set_test_point_options -control_points 6 -observe_points 6")
            sh.eval("create_flat_model")
            sh.eval("set_system_mode analysis -ignore_errors")
            cands = json.loads(sh.eval("analyze_test_points -json"))
            self.assertGreater(len(cands), 0)
            ins_rep = sh.eval("insert_test_points -control_points 6 -observe_points 6")
            self.assertIn("observe point", ins_rep)

            sh.eval("set_x_bounding_options -mode clamp_zero -nets n01")
            xb_rep = sh.eval("insert_x_bounding")
            self.assertIn("insert_x_bounding inserted 1", xb_rep)

            sh.eval("set_context patterns -scan -force")
            sh.eval("create_flat_model")
            sh.eval("set_system_mode analysis -ignore_errors")
            sh.eval("create_faults")
            after_rep = sh.eval("simulate_patterns -source bist -patterns 16 -seed 3")
            after_cov = _extract_cov(after_rep)
            self.assertGreater(
                after_cov,
                base_cov,
                f"Expected test points to boost BIST coverage ({base_cov}% -> {after_cov}%)",
            )

            # 3. PRPG/MISR Hybrid TK/LBIST synthesis & signature computation
            sh.eval("set_context dft -logic_bist -force")
            sh.eval("set_lbist_options -prpg_width 16 -misr_width 16 -shift_cycles 8 -patterns 16 -hybrid on")
            sh.eval("add_lfsrs -name u_prpg0 -width 16 -polynomial 0xB400 -seed 0x1234 -channels 4")
            sh.eval("add_misrs -name u_misr0 -width 16 -polynomial 0xB400 -channels 4")
            lb_rep = sh.eval("insert_lbist")
            self.assertIn("signature=", lb_rep)
            sig = json.loads(sh.eval("compute_misr_signature -cycles 32 -json"))
            self.assertTrue(sig["signature_hex"].startswith("0x"))

    def test_mbist_memlib_bisr_and_dft_c_drcs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mlib = Path(td) / "sram.memlib"
            mlib.write_text(
                """
MemoryTemplate(SRAM_256x16) {
  NumberOfWords : 256;
  DataWidth : 16;
  Algorithm : MarchC-, MarchY, Checkerboard;
}
""",
                encoding="utf-8",
            )
            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.design = _build_full_soc_with_mem("mbist_dut")
                sh.eval("set_context dft -memory_bist")
                sh.eval(f"read_memlib {mlib.as_posix()}")
                self.assertIn("passed", sh.eval("check_memlib"))
                mems = json.loads(sh.eval("get_memory_instances -json"))
                self.assertEqual(len(mems), 1)
                self.assertTrue(mems[0]["memlib_matched"])

                sh.eval("set_mbist_options -algorithm MarchC- -bisr on -clock clk")
                sh.eval("set_bisr_options -fuse_width 6 -redundancy_rows 2")
                ins = sh.eval("insert_memory_bist")
                self.assertIn("u_mbist_ctrl_mbist_dut", ins)
                pats = sh.eval("create_mbist_patterns")
                self.assertIn("MarchC-", pats)
                ver = json.loads(sh.eval("verify_memory_bist"))
                self.assertTrue(ver["passed"])

                # Tied clock triggers DFT_C2
                sh.eval("add_tied_signals 0 clk")
                drc_rep = sh.eval("check_design_rules -ignore_errors")
                self.assertIn("[DFT_C2]", drc_rep)

    def test_ssn_datapath_retargeting_and_drcs(self) -> None:
        with TessentShellRuntime() as sh:
            load_generic_stdcell_library(sh.cell_registry)
            sh.session.design = _build_full_soc_with_mem("ssn_dut")
            sh.eval("set_context dft -scan")
            sh.eval("set_ssn_options -bus_width 8 -pipeline_stages 2 -packet_size 16")
            sh.eval("add_ssn_datapath -name u_ssn_host0 -bus_width 8 -channels 2")
            ins = sh.eval("insert_ssn")
            self.assertIn("u_ssn_bus", ins)
            ver = json.loads(sh.eval("verify_ssn"))
            self.assertTrue(ver["passed"])
            ret = sh.eval("retarget_ssn_patterns -packets 4")
            self.assertIn("bus_width=8", ret)

            # Width mismatch triggers SSN_ICL1 and broken bus instance triggers SSN_R1
            sh.session.design.attributes["ssn_metadata"]["nodes"][0]["bus_width"] = 4
            sh.session.design.get_top_module().instances.pop("u_ssn_bus", None)
            drc_rep = sh.eval("check_design_rules -ignore_errors")
            self.assertIn("[SSN_ICL1]", drc_rep)
            self.assertIn("[SSN_R1]", drc_rep)

    def test_m098_all_8_plugins_validate_execute_and_persist_tsdb(self) -> None:
        """Milestone M098: All 8 DFT IP plugins load, validate DftSpecification, and persist in tsdb_outdir."""
        with tempfile.TemporaryDirectory() as td:
            tsdb_dir = Path(td) / "tsdb_outdir"
            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.design = _build_full_soc_with_mem("m098_soc")
                sh.eval(f"set_tsdb_output_directory {tsdb_dir.as_posix()}")

                reg_ids = {p.plugin_id for p in sh.dispatcher.plugin_registry.list_plugins()}
                self.assertEqual(
                    reg_ids,
                    {"wrapper", "occ", "edt", "ijtag", "bscan", "lbist", "mbist", "ssn"},
                )

                sh.eval("set_context dft -edt")
                sh.eval("set_edt_options -channels_in 1 -channels_out 1 -chains 1")
                sh.eval("set_context dft -scan")
                sh.eval("add_clocks 0 clk -period 100")
                sh.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
                sh.eval(
                    "create_dft_specification -sections Wrapper,OCC,EDT,IjtagNetwork,BoundaryScan,LogicBist,MemoryBist,SSN"
                )
                val_out = sh.eval("validate_dft_specification -strict")
                self.assertEqual(val_out, "PASS")

                sh.eval("set_system_mode analysis -ignore_errors")
                proc_json = json.loads(sh.eval("process_dft_specification -json"))
                self.assertEqual(
                    set(proc_json["plugins_executed"]),
                    {"wrapper", "occ", "edt", "ijtag", "bscan", "lbist", "mbist", "ssn"},
                )
                inst_dir_types = set(proc_json["instrument_dirs"].keys())
                self.assertEqual(len(inst_dir_types), 8)
                for idir in proc_json["instrument_dirs"].values():
                    self.assertTrue(Path(idir).is_dir())

                info = sh.eval("get_tsdb_instrument_info")
                for p in ("wrapper", "occ", "edt", "ijtag", "bscan", "lbist", "mbist", "ssn"):
                    self.assertIn(p, info)
                self.assertEqual(len(list((tsdb_dir / "instruments").iterdir())), 8)


if __name__ == "__main__":
    unittest.main()
