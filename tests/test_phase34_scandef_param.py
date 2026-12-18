"""Phase 34 / Milestones M042, M043, M044 (Stage E Finale) verification tests.

Verifies:
- **M042 (ScanDEF Engine):** IEEE LEF/DEF 5.8 ``SCANCHAINS`` emission
  (``START``, ``FLOATING``, ``ORDERED``, ``STOP``, ``PARTITION``, ``MAXBITS``,
  Verilog/LEF-DEF escaping) via ``write_scan_order`` and P&R re-import via
  ``read_scan_order``, plus TSDB ``.scandef`` collateral upgrade.
- **M043 (Appendix A Parameter Files):** Parsing ``SIM_CLOCK_MONITOR``,
  ``SIM_PARALLEL_MONITOR``, ``SIM_SHIFT_DEBUG``, ``SIM_DUMPFILE_PATH``,
  ``ALL_EXCLUDE_UNUSED``, STIL/WGL/Verilog directives and customizing
  ``write_patterns`` outputs across Verilog, STIL, and WGL.
- **M044 (Stage E Comprehensive Regression):** Unified end-to-end workflow across
  Phases 29–34 (Config DOM, ``.tcd``, ``.testproc``, ``.sdc``, ``.upf``,
  ``.scandef``, and ``.param``).
"""

from __future__ import annotations

from array import array
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
    escape_def_ident,
    parse_param_file_text,
    parse_scandef_text,
    simulate_test_sequence,
    unescape_def_ident,
)
from agent_mama.errors import ConstraintError, TessentContextError
from agent_mama.shell import TessentShellRuntime


def _build_stage_e_design_and_flat() -> tuple[DesignIR, FlatModel, dict[str, ScanMode], PatternSet]:
    ports = {
        "clk": Port(name="clk", direction=PinDirection.INPUT),
        "se": Port(name="se", direction=PinDirection.INPUT),
        "edt_en": Port(name="edt_en", direction=PinDirection.INPUT),
        "si[0]": Port(name="si[0]", direction=PinDirection.INPUT),
        "spare_in": Port(name="spare_in", direction=PinDirection.INPUT),
        "so[0]": Port(name="so[0]", direction=PinDirection.OUTPUT),
    }
    nets = {p: Net(name=p) for p in ports}
    mod = ModuleDef(
        name="stage_e_top",
        abstraction=DesignAbstraction.GATE,
        ports=ports,
        nets=nets,
        instances={
            "u_ff0": Instance(
                name="u_ff0",
                cell_or_module="GEN_SDFF",
                connections={"CK": (BitRef("clk"),), "SE": (BitRef("se"),), "SI": (BitRef("si[0]"),)},
                attributes={"chain_name": "ch0", "chain_position": 0, "power_domain_name": "PD_TOP"},
            ),
            "u_ff1": Instance(
                name="u_ff1",
                cell_or_module="GEN_SDFF",
                connections={"CK": (BitRef("clk"),), "SE": (BitRef("se"),)},
                attributes={"chain_name": "ch0", "chain_position": 1, "power_domain_name": "PD_TOP"},
            ),
            "u_ff2": Instance(
                name="u_ff2",
                cell_or_module="GEN_SDFF",
                connections={"CK": (BitRef("clk"),), "SE": (BitRef("se"),), "Q": (BitRef("so[0]"),)},
                attributes={"chain_name": "ch0", "chain_position": 2, "power_domain_name": "PD_TOP"},
            ),
        },
    )
    ir = DesignIR(top_module="stage_e_top", modules={"stage_e_top": mod})
    ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
    ir.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "port_name": "se", "active_polarity": 1}}

    fm = FlatModel(design_name="stage_e_top")
    g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    g_ff0 = fm.add_gate(GateType.DFF, "u_ff0", fanins=(g_clk,), hier_instance="u_ff0", hier_pin="u_ff0")
    g_ff1 = fm.add_gate(GateType.DFF, "u_ff1", fanins=(g_clk, g_ff0), hier_instance="u_ff1", hier_pin="u_ff1")
    g_ff2 = fm.add_gate(GateType.DFF, "u_ff2", fanins=(g_clk, g_ff1), hier_instance="u_ff2", hier_pin="u_ff2")
    fm.add_gate(GateType.PO, "so[0]", fanins=(g_ff2,), hier_pin="so[0]")
    fm.rebuild_fanouts()

    modes = {
        "scan_m0": ScanMode(
            name="scan_m0",
            mode_enable={"edt_en": "1"},
            chains=[
                ScanChain(
                    name="ch0",
                    scan_in="si[0]",
                    scan_out="so[0]",
                    scan_enable="se",
                    element_gate_ids=array("I", [g_ff0, g_ff1, g_ff2]),
                    clock_domain="clk",
                )
            ],
        )
    }
    pats = PatternSet(
        name="stage_e_top",
        pi_order=("clk", "se", "si[0]", "spare_in"),
        po_order=("so[0]",),
        chain_order=("ch0",),
        patterns=[
            Pattern(
                pattern_id=0,
                pattern_type=PatternType.BASIC_SCAN,
                pi_values="0101",
                po_expected="X",
                scan_loads={"ch0": "101"},
                scan_unloads={"ch0": "010"},
            )
        ],
    )
    return ir, fm, modes, pats


class Phase34ScanDefParamTests(unittest.TestCase):
    """Verify ScanDEF (M042), Appendix A Parameter Files (M043), and Stage E E2E (M044)."""

    def test_m042_scandef_emit_escaping_and_pr_reorder(self) -> None:
        self.assertEqual(escape_def_ident(r"\u_bus[0] "), r"u_bus\[0\]")
        self.assertEqual(unescape_def_ident(r"u_bus\[0\]"), "u_bus[0]")

        design, fm, modes, _ = _build_stage_e_design_and_flat()
        with tempfile.TemporaryDirectory() as tmpdir:
            sdef_path = Path(tmpdir) / "design.scandef"
            reordered_path = Path(tmpdir) / "reordered.scandef"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.session.design = design
                sh.session.flat_model = fm
                sh.session.scan_modes = modes

                # write_scan_order rejected in patterns -scan context
                sh.eval("set_context patterns -scan")
                with self.assertRaises(TessentContextError):
                    sh.eval(f'write_scan_order "{sdef_path.as_posix()}" -replace')

                sh.eval("set_context dft -scan")
                sh.eval("set_system_mode analysis")
                txt = sh.eval(f'write_scan_order "{sdef_path.as_posix()}" -replace')
                self.assertIn("VERSION 5.8 ;", txt)
                self.assertIn("SCANCHAINS 1 ;", txt)
                self.assertIn("+ PARTITION PD_TOP", txt)
                self.assertIn("+ MAXBITS 3", txt)
                self.assertIn(r"+ START PIN si\[0\]", txt)
                self.assertIn("+ FLOATING", txt)
                self.assertIn(r"+ STOP PIN so\[0\] ;", txt)
                self.assertIn("END SCANCHAINS", txt)

                # Simulate P&R physical scan reordering: u_ff2 -> u_ff0 -> u_ff1
                reordered_txt = (
                    'VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\nDESIGN stage_e_top ;\n'
                    "SCANCHAINS 1 ;\n"
                    "  - ch0\n"
                    r"    + START PIN si\[0\]" + "\n"
                    "    + ORDERED\n"
                    "        u_ff2 ( IN SI ) ( OUT Q )\n"
                    "        u_ff0 ( IN SI ) ( OUT Q )\n"
                    "        u_ff1 ( IN SI ) ( OUT Q )\n"
                    r"    + STOP PIN so\[0\] ;" + "\n"
                    "END SCANCHAINS\nEND DESIGN\n"
                )
                reordered_path.write_text(reordered_txt, encoding="utf-8")
                parsed = parse_scandef_text(reordered_txt)
                self.assertEqual(parsed.chains["ch0"].all_instances(), ["u_ff2", "u_ff0", "u_ff1"])

                loaded_chains = sh.eval(f'read_scan_order "{reordered_path.as_posix()}"')
                self.assertIn("ch0", loaded_chains)
                self.assertEqual(list(sh.session.scan_modes["scan_m0"].chains[0].element_gate_ids), [3, 1, 2])
                self.assertEqual(design.get_top_module().instances["u_ff2"].attributes["chain_position"], 0)

    def test_m043_parameter_file_and_customized_write_patterns(self) -> None:
        param_text = """
        // Appendix A Pattern Customization Parameters
        SIM_CLOCK_MONITOR = ON;
        SIM_PARALLEL_MONITOR = ON;
        SIM_SHIFT_DEBUG = ON;
        SIM_DUMPFILE_PATH = "waves/stage_e.vcd";
        SIM_TIMESCALE = 1ns/100ps;
        ALL_EXCLUDE_UNUSED = ON;
        STIL_HEADER_TEXT = "Customized STIL Output M043";
        STIL_MINIMAL_WFC = ON;
        WGL_HEADER_TEXT = "Customized WGL Output M043";
        WGL_TIMEUNIT = 10ns;
        WGL_MAX_CYCLE_PER_PATTERN = 64;
        VERILOG_KEEP_X_STROBE = ON;
        """
        pdoc = parse_param_file_text(param_text)
        self.assertTrue(pdoc.get("SIM_CLOCK_MONITOR"))
        self.assertEqual(pdoc.get("SIM_DUMPFILE_PATH"), "waves/stage_e.vcd")
        self.assertEqual(pdoc.get("WGL_MAX_CYCLE_PER_PATTERN"), 64)

        design, fm, modes, pats = _build_stage_e_design_and_flat()
        with tempfile.TemporaryDirectory() as tmpdir:
            pfile = Path(tmpdir) / "atpg.param"
            pfile.write_text(param_text, encoding="utf-8")
            tb_v = Path(tmpdir) / "patterns_tb.v"
            pat_stil = Path(tmpdir) / "patterns.stil"
            pat_wgl = Path(tmpdir) / "patterns.wgl"

            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.session.design = design
                sh.session.flat_model = fm
                sh.session.scan_modes = modes
                sh.session.pattern_set = pats
                sh.eval("set_context patterns -scan")

                loaded = sh.eval(f'set_parameter_file "{pfile.as_posix()}"')
                self.assertIn("SIM_CLOCK_MONITOR", loaded)
                self.assertEqual(Path(sh.eval("get_parameter_file")), pfile)
                self.assertIn("SIM_DUMPFILE_PATH", sh.eval("report_parameter_file SIM_DUMPFILE"))
                self.assertIn("ALL_EXCLUDE_UNUSED = True", sh.eval("report_parameters ALL_EXCLUDE_UNUSED"))

                sh.eval("set_system_mode analysis")
                sh.eval(f'write_patterns "{tb_v.as_posix()}" -verilog -parallel -exclude_unused spare_in -replace')
                v_out = tb_v.read_text(encoding="utf-8")
                self.assertIn("`timescale 1ns/100ps", v_out)
                self.assertIn('$dumpfile("waves/stage_e.vcd");', v_out)
                self.assertIn("[CLK_MON]", v_out)
                self.assertIn("[PARALLEL_MON]", v_out)
                self.assertIn("[SHIFT_DEBUG]", v_out)
                self.assertNotIn("reg spare_in;", v_out)

                sh.eval(f'write_patterns "{pat_stil.as_posix()}" -stil -exclude_unused spare_in -replace')
                stil_out = pat_stil.read_text(encoding="utf-8")
                self.assertIn("Customized STIL Output M043", stil_out)
                self.assertIn("STIL_MINIMAL_WFC", stil_out)
                self.assertNotIn("spare_in In;", stil_out)

                sh.eval(f'write_patterns "{pat_wgl.as_posix()}" -wgl -exclude_unused spare_in -replace')
                wgl_out = pat_wgl.read_text(encoding="utf-8")
                self.assertIn("timeunit 10ns ;", wgl_out)
                self.assertIn("WGL_MAX_CYCLE_PER_PATTERN = 64", wgl_out)

                # Overwrite check without -replace
                with self.assertRaises(ConstraintError) as err_ow:
                    sh.eval(f'write_patterns "{tb_v.as_posix()}" -verilog')
                self.assertEqual(err_ow.exception.code, "CONS-004")

    def test_m044_stage_e_comprehensive_regression(self) -> None:
        """Unified Stage E end-to-end flow crossing Phases 29 through 34."""
        design, fm, modes, pats = _build_stage_e_design_and_flat()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tsdb_dir = root / "tsdb_e"
            tcd_file = root / "stage_e.tcd"
            proc_file = root / "stage_e.testproc"
            sdc_file = root / "stage_e_post.sdc"
            sdef_file = root / "stage_e.scandef"
            stil_file = root / "stage_e_final.stil"

            # ---------------- Pass 1: dft -scan setup -> analysis (Phases 29–34) ----------------
            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.session.design = design
                sh1.session.flat_model = fm
                sh1.session.scan_modes = modes
                sh1.session.pattern_set = pats
                sh1.eval(f'set_tsdb_output_directory "{tsdb_dir.as_posix()}"')
                sh1.eval("set_context dft -scan")

                # Phase 29: Configuration DOM
                sh1.eval('read_config_data { DefaultsSpecification { Scan { module_type : block; } } } -inline')

                # Phase 33: UPF multi-domain tag propagation & V-rule check
                sh1.eval(
                    'read_upf { create_power_domain PD_TOP -include_scope\n'
                    ' create_supply_net VDD -domain PD_TOP\n'
                    ' set_domain_supply_net PD_TOP -primary_power_net VDD\n'
                    ' add_port_state VDD -state {ON 1.0} } -inline'
                )
                self.assertEqual(sh1.eval("check_power_domains"), "PASS")
                self.assertEqual(design.get_top_module().instances["u_ff0"].attributes["power_domain_name"], "PD_TOP")

                # Phase 32: SDC functional load + exception cone map + extraction
                sh1.eval(
                    'read_sdc { create_clock -name clk -period 100 [get_ports clk]\n'
                    ' set_false_path -from [get_pins u_ff0] -to [get_pins u_ff1] } -inline'
                )
                sh1.eval("extract_sdc")
                self.assertEqual(sh1.eval("check_sdc_consistency"), "PASS")
                self.assertGreater(len(sh1.sdc.mapped_cones[0].blocked_cone_gate_ids), 0)

                sh1.eval("set_system_mode analysis")
                # Phase 30, 31, 32, 34 outputs + TSDB
                sh1.eval(f'write_core_description "{tcd_file.as_posix()}" -replace')
                sh1.eval(f'write_procfile "{proc_file.as_posix()}" -period 100 -replace')
                self.assertEqual(sh1.eval("check_testproc_timing"), "PASS")
                sh1.eval(f'write_core_timing_constraints "{sdc_file.as_posix()}" -replace')
                sh1.eval(f'write_scan_order "{sdef_file.as_posix()}" -replace')
                sh1.eval("write_tsdb_data -design_id gate_e -replace")

            # ---------------- Pass 2: patterns -scan reload & pattern emission ----------------
            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.session.design = design
                sh2.session.flat_model = fm
                sh2.session.pattern_set = pats
                sh2.eval("set_context patterns -scan")
                sh2.eval(f'read_core_descriptions "{tcd_file.as_posix()}"')
                imported = sh2.eval("import_scan_mode scan_m0")
                self.assertIn("scan_m0", imported)

                sh2.eval(f'read_procfile "{proc_file.as_posix()}"')
                tl = simulate_test_sequence(sh2.procfile.document, ("test_setup", "load_unload", "capture", "test_end"), shift_count=3)
                self.assertEqual(tl.cycle_count, 7)

                sh2.eval(f'read_sdc "{sdc_file.as_posix()}"')
                self.assertEqual(sh2.eval("check_sdc_consistency"), "PASS")
                sh2.eval('set_parameter_file { SIM_CLOCK_MONITOR = ON; STIL_HEADER_TEXT = "Stage E Verified"; } -inline')

                sh2.eval("set_system_mode analysis")
                sh2.eval(f'write_patterns "{stil_file.as_posix()}" -stil -replace')
                self.assertIn("Stage E Verified", stil_file.read_text(encoding="utf-8"))
                self.assertTrue((tsdb_dir / "dft_inserted_designs" / "stage_e_top_gate_e.dft_inserted_design" / "stage_e_top_gate_e.scandef").is_file())


if __name__ == "__main__":
    unittest.main()
