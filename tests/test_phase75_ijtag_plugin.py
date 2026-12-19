"""Phase 75 / Milestone M095 verification tests.

Verifies the IEEE 1687 ``IjtagNetwork`` Plugin (``IjtagPlugin``):
- ``DftSpecification/IjtagNetwork`` (``Tap(main)``, ``Sib(sti)``, ``Sib(sri)``,
  ``ScanRegister``) and standalone ``insert_ijtag_network`` gate-level synthesis
  + TSDB emission (`instruments/<design>_<id>_ijtag.instrument/`).
- IEEE 1687 ICL engine: ``extract_icl``, ``write_icl``, ``read_icl``,
  ``report_icl_network``, ``report_ijtag_instruments``, and ``check_icl``.
- Structural ``I``-family (``I1``–``I3``) and semantic ``ICL``-family
  (``ICL1``–``ICL3``) DRC checks.
- **M095:** PDL execution (`iProc`, `iCall`, `iWrite`, `iRead`, `iApply`,
  `iReset`, `iNote`, `read_pdl`, `write_pdl`) and `retarget_pdl` emitting
  valid `.svf` (`SIR`/`SDR`), `test_setup` procedures (`ProcFileDocument`), and
  self-checking Verilog testbenches that pass ``run_testbench_simulations``
  with zero mismatches across BOTH TAP (`tck`/`tms`/`tdi`/`tdo`) and WSP modes!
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
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.plugins import (
    IclModule,
    IclNetworkModel,
    IclScanMux,
    IclScanRegister,
    IjtagNetworkSpec,
    IjtagSibSpec,
    IjtagTdrSpec,
    PdlOperation,
    evaluate_ijtag_i_rules,
    evaluate_ijtag_icl_rules,
    extract_icl_from_spec,
    insert_ijtag_network_on_design,
    parse_icl_text,
    render_icl_text,
    retarget_pdl_operations,
)
from agent_mama.shell import TessentShellRuntime


def _build_base_soc(name: str = "ijtag_soc") -> DesignIR:
    mod = ModuleDef(name=name)
    mod.add_port(Port(name="clk", direction=PinDirection.INPUT))
    mod.add_net(Net(name="clk"))
    mod.add_port(Port(name="d_in", direction=PinDirection.INPUT))
    mod.add_net(Net(name="d_in"))
    mod.add_port(Port(name="q_out", direction=PinDirection.OUTPUT))
    mod.add_net(Net(name="q_out"))
    mod.add_instance(
        Instance(
            name="u_core_ff",
            cell_or_module="GEN_DFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="d_in"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="q_out"),),
            },
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


class TestPhase75IjtagPlugin(unittest.TestCase):
    def _make_lib(self) -> CellLibraryRegistry:
        lib = CellLibraryRegistry()
        load_generic_stdcell_library(lib)
        return lib

    def test_sib_sti_sri_tap_synthesis_and_icl_round_trip(self) -> None:
        lib = self._make_lib()
        design = _build_base_soc("soc_net")
        spec = IjtagNetworkSpec(
            design_name="soc_net",
            tap_name="main",
            ir_width=4,
            ijtag_opcode=5,
            use_tap=True,
            sibs=[
                IjtagSibSpec(
                    sib_id="sib_wrap",
                    kind="sti",
                    registers=[IjtagTdrSpec(reg_id="ctrl_reg", width=4, reset_value=0)],
                    children=[
                        IjtagSibSpec(
                            sib_id="sib_inner",
                            kind="sri",
                            registers=[IjtagTdrSpec(reg_id="inner_reg", width=3, reset_value=0)],
                        )
                    ],
                ),
            ],
        )
        bundle = insert_ijtag_network_on_design(design, spec, cell_registry=lib)
        top = design.get_top_module()
        self.assertIn("u_tap_main", top.instances)
        self.assertIn("u_sib_sib_wrap", top.instances)
        self.assertIn("u_sib_sib_inner", top.instances)
        self.assertIn("u_tdr_ctrl_reg", top.instances)
        self.assertIn("u_tdr_inner_reg", top.instances)

        icl_model: IclNetworkModel = bundle["icl_model"]
        icl_text = render_icl_text(icl_model)
        parsed = parse_icl_text(icl_text)
        self.assertIn("soc_net", parsed.modules)
        self.assertIn("sib_sib_wrap_sti", parsed.modules)
        self.assertIn("sib_sib_inner_sri", parsed.modules)
        self.assertIn("tdr_inner_reg", parsed.modules)

    def test_ijtag_i_and_icl_drc_rules(self) -> None:
        lib = self._make_lib()
        design = _build_base_soc("drc_ijtag")
        spec = IjtagNetworkSpec(
            design_name="drc_ijtag",
            use_tap=True,
            sibs=[IjtagSibSpec(sib_id="sib0", kind="sti", registers=[IjtagTdrSpec(reg_id="r0", width=4)])],
        )
        insert_ijtag_network_on_design(design, spec, cell_registry=lib)
        top = design.get_top_module()

        # Break sib0.child_so -> I1; tie tck=0 -> I2; co-assert se & ue -> I3
        conns = dict(top.instances["u_sib_sib0"].connections)
        conns["child_so"] = ()
        top.instances["u_sib_sib0"].connections = conns
        ctx_i = DrcContext(
            design=design,
            cell_registry=lib,
            input_constraints={"tck": "0", "ijtag_se": "1", "ijtag_ue": "1"},
        )
        i_ids = {f.rule_id for f in evaluate_ijtag_i_rules(ctx_i)}
        self.assertEqual(i_ids, {"I1", "I2", "I3"})

        # Faulty ICL module triggering ICL1, ICL2, ICL3
        bad_icl = IclNetworkModel(
            top_module="bad_mod",
            modules={
                "bad_mod": IclModule(
                    name="bad_mod",
                    ports={},  # Missing TCKPort/ScanInPort/ScanOutPort -> ICL3
                    scan_registers={"r0": IclScanRegister(name="r0", width=4, reset_value="01")},  # Width mismatch -> ICL2
                    scan_muxes={"mx": IclScanMux(name="mx", selected_by="no_such_sel")},  # Unknown selector -> ICL1
                )
            },
        )
        design.attributes["icl_model"] = bad_icl
        icl_ids = {f.rule_id for f in evaluate_ijtag_icl_rules(DrcContext(design=design))}
        self.assertEqual(icl_ids, {"ICL1", "ICL2", "ICL3"})

    def test_m095_shell_icl_pdl_iproc_retargeting_svf_test_setup_and_simulation(self) -> None:
        """Milestone M095: ICL + PDL (iProc/iCall/iWrite/iRead/iApply) -> test_setup / SVF / passing TB sim."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tsdb_dir = tmp / "tsdb_outdir"
            icl_file = tmp / "soc.icl"
            svf_file = tmp / "ijtag_retarget.svf"
            setup_file = tmp / "ijtag_test_setup.proc"
            pdl_file = tmp / "retargeted.pdl"
            tb_v = tmp / "ijtag_tap_tb.v"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_base_soc("m095_soc")
                rt.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')

                # 1. Synthesize hierarchical IjtagNetwork via DftSpecification (Tap + Sib(sti) + Sib(sri))
                rt.eval("set_context dft -ijtag")
                spec_h = rt.eval("create_dft_specification -sections IjtagNetwork")
                self.assertIn("DftSpecification", spec_h)
                self.assertIn("IjtagNetwork", rt.eval("report_dft_specification"))
                self.assertEqual(rt.eval("validate_dft_specification -strict"), "PASS")
                rt.eval("set_system_mode analysis -ignore_errors")
                proc_out = rt.eval("process_dft_specification")
                self.assertIn("ijtag", proc_out)

                tsdb_info = rt.eval("get_tsdb_instrument_info")
                self.assertIn("m095_soc", tsdb_info)
                self.assertIn("ijtag", tsdb_info)

                # 2. Extract, audit (check_icl), report, write & reload ICL
                icl_txt = rt.eval("extract_icl")
                self.assertIn("Module m095_soc", icl_txt)
                self.assertIn("sib_sib_ctrl_sti", icl_txt)
                self.assertIn("sib_sib_stat_sri", icl_txt)
                self.assertIn("0 I/ICL violations", rt.eval("check_icl"))
                self.assertIn("ctrl_reg", rt.eval("report_ijtag_instruments"))
                rt.eval(f'write_icl "{icl_file.as_posix()}" -replace')
                self.assertTrue(icl_file.is_file())
                rt.eval(f'read_icl "{icl_file.as_posix()}"')

                # 3. Author iProc using iWrite/iRead/iApply through BOTH Sib(sti) and Sib(sri), then retarget
                rt.eval("set_context patterns -ijtag")
                rt.eval('iProc prog_and_verify {val_c val_s} {\n  iNote "Program ctrl and stat registers"\n  iWrite ctrl_reg $val_c\n  iWrite stat_reg $val_s\n  iApply\n  iRead ctrl_reg $val_c\n  iRead stat_reg $val_s\n  iApply\n}')
                rt.eval("iReset")
                rt.eval("iCall prog_and_verify {0xA 0x5}")
                rt.eval(
                    f'retarget_pdl -svf "{svf_file.as_posix()}" '
                    f'-test_setup "{setup_file.as_posix()}" '
                    f'-verilog "{tb_v.as_posix()}" -replace'
                )
                rt.eval(f'write_pdl "{pdl_file.as_posix()}" -replace')

                # Verify SVF, test_setup procedure, PDL output
                svf_content = svf_file.read_text(encoding="utf-8")
                self.assertIn("SIR 4 TDI (5)", svf_content)
                self.assertIn("SDR ", svf_content)
                self.assertIn("TDO (", svf_content)
                self.assertIn("MASK (", svf_content)

                setup_content = setup_file.read_text(encoding="utf-8")
                self.assertIn("Procedure test_setup", setup_content)
                self.assertIn("pulse tck 1", setup_content)
                self.assertIn("test_setup", rt.dispatcher.procfile.document.procedures)
                self.assertTrue(pdl_file.is_file())

                # 4. Run real gate-level event simulation through the IEEE 1149.1 TAP FSM + Sib(sti) + Sib(sri) + TDRs!
                rt.eval("set_context patterns -scan")
                rt.eval("set_system_mode analysis -ignore_errors")
                sim_out = rt.eval(f'run_testbench_simulations "{tb_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", sim_out)
                st = json.loads(rt.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st["passed"], f"IJTAG TAP simulation failed: {st}")
                self.assertEqual(st["mismatch_count"], 0)

    def test_wsp_host_scan_interface_ijtag_simulation(self) -> None:
        """Verify direct HostScanInterface (WSP, -use_tap off) SIB open + TDR read/write simulation."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tb_v = tmp / "wsp_tb.v"
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.dispatcher.session.design = _build_base_soc("wsp_soc")
                rt.eval(f'set_tsdb_output_directory "{(tmp / "tsdb").as_posix()}"')
                rt.eval("set_context dft -ijtag")
                rt.eval("insert_ijtag_network -use_tap off -sib_sti s_a -sib_sri s_b -tdrs reg_a:4,reg_b:3")
                rt.eval("iReset")
                rt.eval("iWrite reg_a 0x9")
                rt.eval("iWrite reg_b 0x6")
                rt.eval("iApply")
                rt.eval("iRead reg_a 0x9")
                rt.eval("iRead reg_b 0x6")
                rt.eval("iApply")
                rt.eval(f'retarget_pdl -verilog "{tb_v.as_posix()}" -replace')
                rt.eval("set_context patterns -scan")
                rt.eval("set_system_mode analysis -ignore_errors")
                sim_out = rt.eval(f'run_testbench_simulations "{tb_v.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", sim_out)


if __name__ == "__main__":
    unittest.main()
