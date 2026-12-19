"""Phase 74 / Milestone M094 verification tests.

Verifies the Embedded Deterministic Test (``EdtPlugin``) Stage K plugin:
- Configuration & pin/block CRUD: ``set_edt_options``, ``set_edt_pins``,
  ``add_edt_blocks``, ``delete_edt_blocks``, ``report_edt_configuration``,
  ``set_edt_bypass_mode``, ``get_edt_bypass_mode``.
- Compression analysis: ``analyze_compression``, ``report_edt_compression``.
- ``DftSpecification/EDT`` & ``insert_edt``: Ring-Tap Decompressor + Phase
  Shifter (``GEN_SDFF``/``GEN_XOR2``/``GEN_MUX2``) and XOR Spatial/Masking
  Compactor (``GEN_XOR2``/``GEN_AND2``/``GEN_MUX2``), dual ``edt`` +
  ``edt_bypass`` scan modes & ``.tcd``, and ``write_edt_files -tsdb``.
- ``F``-family (``F1``–``F3``) & ``K``-family (``K1``–``K2``) DRCs via
  ``verify_edt_logic`` and ``check_design_rules``.
- **M094:** High-compression EDT mode + bypass mode both stitch cleanly,
  generate compressed/bypass patterns, and pass BOTH parallel & serial
  ``run_testbench_simulations`` with zero mismatches.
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
    EdtLinearCodec,
    EdtOptions,
    EdtPinsSpec,
    analyze_edt_compression,
    evaluate_edt_f_rules,
    evaluate_edt_k_rules,
    insert_edt_on_design,
)
from agent_mama.shell import TessentShellRuntime


def _build_16flop_edt_core(name: str = "edt_core16") -> DesignIR:
    """Build a 16-flop design with XOR/AND combinational cones feeding POs & next flops."""
    mod = ModuleDef(name=name)
    mod.add_port(Port(name="clk", direction=PinDirection.INPUT))
    mod.add_net(Net(name="clk"))
    mod.add_port(Port(name="se", direction=PinDirection.INPUT))
    mod.add_net(Net(name="se"))

    for i in range(4):
        mod.add_port(Port(name=f"d{i}", direction=PinDirection.INPUT))
        mod.add_net(Net(name=f"d{i}"))
        mod.add_port(Port(name=f"y{i}", direction=PinDirection.OUTPUT))
        mod.add_net(Net(name=f"y{i}"))

    for idx in range(16):
        qn = f"fq_{idx}"
        mod.add_net(Net(name=qn))
        if idx < 4:
            dn = f"d{idx}"
        else:
            dn = f"comb_d_{idx}"
            mod.add_net(Net(name=dn))
            mod.add_instance(
                Instance(
                    name=f"u_comb_{idx}",
                    cell_or_module="GEN_XOR2" if idx % 2 == 0 else "GEN_AND2",
                    is_leaf_cell=True,
                    connections={
                        "A": (BitRef(net_name=f"fq_{idx - 4}"),),
                        "B": (BitRef(net_name=f"fq_{(idx - 3) % 4}"),),
                        "Y": (BitRef(net_name=dn),),
                    },
                )
            )
        mod.add_instance(
            Instance(
                name=f"u_ff_{idx:02d}",
                cell_or_module="GEN_DFF",
                is_leaf_cell=True,
                connections={
                    "D": (BitRef(net_name=dn),),
                    "CK": (BitRef(net_name="clk"),),
                    "Q": (BitRef(net_name=qn),),
                },
            )
        )

    for o_idx in range(4):
        mod.add_instance(
            Instance(
                name=f"u_out_xor_{o_idx}",
                cell_or_module="GEN_XOR2",
                is_leaf_cell=True,
                connections={
                    "A": (BitRef(net_name=f"fq_{o_idx + 8}"),),
                    "B": (BitRef(net_name=f"fq_{o_idx + 12}"),),
                    "Y": (BitRef(net_name=f"y{o_idx}"),),
                },
            )
        )
    return DesignIR(top_module=name, modules={name: mod})


class TestPhase74EdtPlugin(unittest.TestCase):
    def _make_lib(self) -> CellLibraryRegistry:
        lib = CellLibraryRegistry()
        load_generic_stdcell_library(lib)
        return lib

    def test_analyze_compression_decompressor_compactor_and_gf2_codec(self) -> None:
        lib = self._make_lib()
        design = _build_16flop_edt_core()
        opts = EdtOptions(channels_in=2, channels_out=2, internal_chains=8, ring_stages=2)
        pins = EdtPinsSpec(
            edt_clock="clk",
            scan_enable="se",
            channels_in=["edt_channels_in_0", "edt_channels_in_1"],
            channels_out=["edt_channels_out_0", "edt_channels_out_1"],
        )
        rep = analyze_edt_compression(design, opts, pins, cell_registry=lib)
        self.assertEqual(rep.scan_flop_count, 16)
        self.assertEqual(rep.internal_chains, 8)
        self.assertEqual(rep.max_internal_chain_length, 2)
        self.assertGreater(rep.estimated_compression_ratio, 3.0)

        scan_modes = {}
        tcd_out = {}
        bundle = insert_edt_on_design(
            design,
            opts,
            pins,
            cell_registry=lib,
            scan_modes=scan_modes,
            tcd_core_out=tcd_out,
        )
        top = design.get_top_module()
        self.assertIn("edt_core16_edt_decomp", design.modules)
        self.assertIn("edt_core16_edt_compactor", design.modules)
        self.assertIn("edt_inst_0_decomp", top.instances)
        self.assertIn("edt_inst_0_compactor", top.instances)
        self.assertIn("edt", scan_modes)
        self.assertIn("edt_bypass", scan_modes)
        self.assertEqual(len(scan_modes["edt"].chains), 8)
        self.assertEqual(len(scan_modes["edt_bypass"].chains), 2)

        # Verify GF(2) codec solves sparse care bits identically across 8 chains
        codec: EdtLinearCodec = bundle["codec"]
        desired = {f"edt_int_{c}": "XX" for c in range(8)}
        desired["edt_int_0"] = "1X"
        desired["edt_int_3"] = "X0"
        desired["edt_int_6"] = "11"
        ext_loads, real_loads, exact = codec.encode_internal_loads(desired)
        self.assertTrue(exact)
        self.assertEqual(real_loads["edt_int_0"][0], "1")
        self.assertEqual(real_loads["edt_int_3"][1], "0")
        self.assertEqual(real_loads["edt_int_6"], "11")
        self.assertEqual(len(ext_loads["edt_ch0"]), 4)  # max_len(2) + ring_stages(2)

    def test_shell_edt_spec_tsdb_write_files_and_fk_drcs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tsdb_dir = tmp / "tsdb_outdir"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_16flop_edt_core("edt_soc")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')

                rt.eval("set_context dft -edt")
                rt.eval("add_clocks 0 clk -period 10")
                rt.eval("set_edt_options -channels_in 2 -channels_out 2 -chains 4 -ring_stages 2")
                rt.eval("set_edt_pins -edt_clock clk -scan_enable se -edt_bypass edt_bypass -edt_update edt_update")
                rt.eval("add_edt_blocks blk_main -channels_in 2 -channels_out 2 -chains 4")
                self.assertIn("blk_main", rt.eval("report_edt_configuration"))

                rt.eval("set_system_mode analysis -ignore_errors")
                comp_rep = json.loads(rt.eval("analyze_compression -json"))
                self.assertEqual(comp_rep["scan_flop_count"], 16)
                self.assertEqual(comp_rep["internal_chains"], 4)

                spec_handle = rt.eval("create_dft_specification -sections EDT")
                self.assertIn("DftSpecification", spec_handle)
                self.assertEqual(rt.eval("validate_dft_specification -strict"), "PASS")
                proc_out = rt.eval("process_dft_specification")
                self.assertIn("edt", proc_out.lower())

                rt.eval("write_edt_files -tsdb -replace")
                tsdb_info = rt.eval("get_tsdb_instrument_info")
                self.assertIn("edt_soc", tsdb_info)
                self.assertIn("edt", tsdb_info)

                tcd_path = tsdb_dir / "instruments" / "edt_soc_gate_edt.instrument" / "edt_soc_edt.tcd"
                self.assertTrue(tcd_path.is_file())
                tcd_mgr = TcdManager()
                cores = tcd_mgr.read_core_descriptions(tcd_path)
                self.assertEqual(len(cores), 1)
                self.assertIn("edt", cores[0].scan_modes)
                self.assertIn("edt_bypass", cores[0].scan_modes)

                # Clean EDT verification passes 0 F/K violations
                self.assertIn("0 EDT F/K violations", rt.eval("verify_edt_logic"))

                # Faulted F1, F2, K1, K2 DRC checks fire via both verify_edt_logic & DrcEngine
                rt.eval("add_input_constraints 1 edt_update")  # locks mask_en == 0 -> K1
                rt.eval("set_context dft -scan")
                rt.eval("add_scan_mode bad_mode -edt_instance wrong_edt")  # K2
                rt.eval("set_context dft -edt")
                top = rt.dispatcher.session.design.get_top_module()
                conns = dict(top.instances["edt_inst_0_decomp"].connections)
                conns["edt_clock"] = (BitRef(const_val="0"),)  # F2
                top.instances["edt_inst_0_decomp"].connections = conns
                c_conns = dict(top.instances["edt_inst_0_compactor"].connections)
                c_conns["ch_out_0"] = ()  # F1
                top.instances["edt_inst_0_compactor"].connections = c_conns

                drc_rep = rt.dispatcher.drc_engine.check_design_rules(
                    rt.dispatcher._build_drc_context(),
                    ignore_errors=True,
                )
                rids = {v.rule_id for v in drc_rep.violations}
                self.assertTrue({"F1", "F2", "K1", "K2"}.issubset(rids), f"Expected F/K rules, got {rids}")

                # Exercise delete_edt_blocks cleanly
                rt.eval("set_system_mode setup")
                rt.eval("delete_edt_blocks blk_main")

    def test_m094_compressed_edt_and_bypass_parallel_serial_simulation(self) -> None:
        """Milestone M094: High-compression EDT mode & bypass mode pass both parallel & serial sim."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tsdb_dir = tmp / "tsdb_outdir"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_16flop_edt_core("m094_soc")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')

                # 1. Insert 8-internal-chain EDT onto 16 flops compressed to 2 channels (max_len=2, warmup=2 -> ext_len=4)
                rt.eval("set_context dft -edt")
                rt.eval("add_clocks 0 clk -period 20")
                rt.eval("set_edt_options -channels_in 2 -channels_out 2 -chains 8 -ring_stages 2")
                rt.eval("set_edt_pins -edt_clock clk -scan_enable se -edt_bypass edt_bypass -edt_update edt_update")
                rt.eval("insert_edt -design_id m094")

                # Mode A: HIGH-COMPRESSION EDT MODE (edt_bypass=0, edt_update=0)
                rt.eval("set_context patterns -scan")
                rt.eval("add_clocks 0 clk -period 20")
                rt.eval("set_edt_bypass_mode off")
                rt.eval("add_input_constraints 0 edt_bypass")
                rt.eval("add_input_constraints 0 edt_update")
                rt.eval("set_system_mode analysis -ignore_errors")
                rt.eval("create_faults")
                rt.eval("create_patterns -auto")

                self.assertIsNotNone(rt.session.pattern_set)
                self.assertEqual(rt.session.pattern_set.mode_name, "edt")
                self.assertGreater(rt.session.pattern_set.pattern_count, 1)
                self.assertIn("edt_compressed_ps", rt.session.pattern_set.attributes)

                par_edt_v = tmp / "m094_edt_par.v"
                ser_edt_v = tmp / "m094_edt_ser.v"
                rt.eval(f'write_patterns "{par_edt_v.as_posix()}" -verilog -parallel -replace')
                rt.eval(f'write_patterns "{ser_edt_v.as_posix()}" -verilog -serial -replace')

                # Verify serial TB truly uses compressed external channels (edt_ch0, edt_ch1)
                vec_files = sorted(tmp.glob("m094_edt_ser*.vec"))
                self.assertTrue(vec_files)
                ser_vec_txt = vec_files[0].read_text(encoding="utf-8")
                self.assertIn("CHAIN_ORDER edt_ch0 edt_ch1", ser_vec_txt)

                # Pass PARALLEL simulation in compressed EDT mode
                par_res = rt.eval(f'run_testbench_simulations "{par_edt_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", par_res)
                st_par = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_par["passed"], f"EDT parallel sim failed: {st_par}")
                self.assertEqual(st_par["mismatch_count"], 0)

                # Pass SERIAL simulation shifting compressed channel streams through real Ring Gen + Phase Shifter + XOR Compactor!
                ser_res = rt.eval(f'run_testbench_simulations "{ser_edt_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", ser_res)
                st_ser = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_ser["passed"], f"EDT serial sim failed: {st_ser}")
                self.assertEqual(st_ser["mismatch_count"], 0)

                # Mode B: EDT BYPASS MODE (edt_bypass=1)
                rt.eval("set_system_mode setup -force")
                rt.eval("delete_patterns -all")
                rt.eval("delete_input_constraints edt_bypass")
                rt.eval("add_input_constraints 1 edt_bypass")
                rt.eval("set_edt_bypass_mode on")
                self.assertEqual(rt.eval("get_edt_bypass_mode").strip(), "on")
                rt.eval("set_system_mode analysis -ignore_errors")
                rt.eval("create_faults")
                rt.eval("create_patterns -auto")
                self.assertEqual(rt.session.pattern_set.mode_name, "edt_bypass")

                par_byp_v = tmp / "m094_byp_par.v"
                ser_byp_v = tmp / "m094_byp_ser.v"
                rt.eval(f'write_patterns "{par_byp_v.as_posix()}" -verilog -parallel -replace')
                rt.eval(f'write_patterns "{ser_byp_v.as_posix()}" -verilog -serial -replace')

                bpar_res = rt.eval(f'run_testbench_simulations "{par_byp_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", bpar_res)
                st_bpar = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_bpar["passed"])
                self.assertEqual(st_bpar["mismatch_count"], 0)

                bser_res = rt.eval(f'run_testbench_simulations "{ser_byp_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", bser_res)
                st_bser = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_bser["passed"])
                self.assertEqual(st_bser["mismatch_count"], 0)


if __name__ == "__main__":
    unittest.main()
