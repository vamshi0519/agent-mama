"""Phase 42 / Milestones M052, M053, M054 (Stage F Finale) verification tests.

Verifies completion of the 23-family DRC engine, ``analyze_drc_violation``
visualizer bridge, and full Stage F clean vs. faulted circuit regressions:
- **M052:** All 23 DRC rule families in ``drc_kb.json`` active inside
  ``CommandDispatcher.drc_engine``, including plugin hooks ``B``, ``F``, ``I``,
  ``ICL``, ``K``, ``R``, ``SSN_ICL``, ``SSN_R``, and the ``FN/FP/FG`` bridge.
- **M053:** ``analyze_drc_violation`` returns deterministic backward/forward
  cone subgraphs (nodes + edges), ``set_gate_report`` 4-value simulation states,
  and ``Table 7-1`` callout payloads for visualizable DRC rules; ``filter_drc_browser``
  filters by family/severity/waived/visualizability.
- **M054:** End-to-end Stage F pipeline passes cleanly on valid hierarchical
  ``GEN_SDFF`` circuits (`0` Errors) and catches all planted hazards across
  intentionally faulted circuits (`T3`, `C3`, `E4`, `W3`, `XB1`, `S1`, etc.).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    CellLibraryRegistry,
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    load_generic_stdcell_library,
    parse_procfile_text,
    register_liberty_parser,
)
from agent_mama.dft import (
    DrcVisualizerBridge,
    FlatteningDiagnostic,
    GateReportOptions,
)
from agent_mama.errors import Severity
from agent_mama.shell import TessentShellRuntime


class Phase42StageFFinaleTests(unittest.TestCase):
    """Verify Milestones M052, M053, and M054 (Stage F Finale)."""

    def test_m052_all_23_drc_families_active_and_plugin_hooks_fire(self) -> None:
        with TessentShellRuntime() as sh:
            cov = sh.drc_engine.registered_family_coverage()
            self.assertEqual(cov["kb_count"], 23)
            self.assertEqual(cov["registered_count"], 23)
            self.assertEqual(cov["missing"], ())
            self.assertTrue(cov["complete"])
            self.assertEqual(set(sh.drc_engine.registered_families()), set(sh.session.drc_kb.families))

            # Construct minimal design with plugin subsystem hazards across all 9 M052 families
            fm = FlatModel(design_name="plugin_top")
            g_prpg = fm.add_gate(GateType.BUF, "u_prpg", hier_instance="u_prpg")
            g_d = fm.add_gate(GateType.PI, "din", hier_pin="din")
            g_ff = fm.add_gate(GateType.DFF, "u_prpg_clk_ff", hier_instance="u_prpg_clk_ff", fanins=(g_prpg, g_d))
            fm.add_gate(GateType.PI, "ch0", hier_pin="ch0")
            fm.add_gate(GateType.BUF, "u_edt", hier_instance="u_edt")
            fm.add_gate(GateType.BUF, "u_sib0", hier_instance="u_sib0")
            fm.add_gate(GateType.PO, "q", hier_pin="q", fanins=(g_ff,))
            fm.rebuild_fanouts()
            fm.compute_topo_order()

            mod = ModuleDef(
                name="plugin_top",
                abstraction=DesignAbstraction.GATE,
                ports={"din": Port("din", PinDirection.INPUT), "q": Port("q", PinDirection.OUTPUT)},
                nets={"din": Net("din"), "q": Net("q")},
            )
            ir = DesignIR(top_module="plugin_top", modules={"plugin_top": mod})
            ir.attributes["_flattening_diagnostics"] = [
                FlatteningDiagnostic("FN5", Severity.WARNING, "Dangling input test", hier_path="u_sib0/en")
            ]
            ir.attributes["lbist_config"] = {"tied_channels": ["ch0"], "unmuxed_test_points": ["u_edt"]}
            ir.attributes["edt_config"] = {"edt_instance": "u_edt", "disconnected_compactor": True, "mask_conflict": True}
            ir.attributes["ijtag_network"] = {"broken_sibs": ["u_sib0"]}
            ir.attributes["icl_modules"] = {"mod_icl": {"unresolved_port": "tdo_bad"}}
            ir.attributes["retargeting_config"] = {"core_name": "core0", "core_chain_count": 4, "top_chain_count": 2}
            ir.attributes["ssn_config"] = {"node": "ssn_mux", "icl_datapath_mismatch": True, "packet_break": True}

            sh.session.design = ir
            sh.session.flat_model = fm
            sh.eval("set_context dft -scan")

            # FN subprefix rule filter works cleanly across FN/FP/FG family
            fn_rep = sh.eval("check_design_rules -rule FN5 -ignore_errors")
            self.assertIn("[FN5]", fn_rep)

            full_rep = sh.eval("check_design_rules -ignore_errors")
            for rid in ("FN5", "B1", "B10", "B11", "F1", "K1", "I1", "ICL1", "R1", "SSN_ICL1", "SSN_R1"):
                self.assertIn(f"[{rid}]", full_rep)

    def test_m053_analyze_drc_violation_cones_gate_report_and_table7_1(self) -> None:
        fm = FlatModel(design_name="vis_top")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_en1 = fm.add_gate(GateType.PI, "en1", hier_pin="en1")
        g_en2 = fm.add_gate(GateType.PI, "en2", hier_pin="en2")
        # C3 capture race cone: g_clk -> g_race -> f_race -> po_race
        g_race = fm.add_gate(GateType.AND, "u_race_comb", hier_instance="u_race_comb", fanins=(g_clk, g_d))
        f_race = fm.add_gate(GateType.DFF, "u_race_ff", hier_instance="u_race_ff", cell_name="GEN_DFF", fanins=(g_clk, g_race))
        fm.add_gate(GateType.PO, "po_race", hier_pin="po_race", fanins=(f_race,))
        # E4 contending bus: t1 + t2 -> bus0 -> po_bus
        t1 = fm.add_gate(GateType.TSD, "u_t1", fanins=(g_d, g_en1))
        t2 = fm.add_gate(GateType.TSD, "u_t2", fanins=(g_d, g_en2))
        bus = fm.add_gate(GateType.BUS, "bus0", hier_instance="bus0", fanins=(t1, t2))
        fm.add_gate(GateType.PO, "po_bus", hier_pin="po_bus", fanins=(bus,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        with TessentShellRuntime() as sh:
            mod = ModuleDef(
                name="vis_top",
                abstraction=DesignAbstraction.GATE,
                ports={
                    "clk": Port("clk", PinDirection.INPUT),
                    "d": Port("d", PinDirection.INPUT),
                    "en1": Port("en1", PinDirection.INPUT),
                    "en2": Port("en2", PinDirection.INPUT),
                    "po_race": Port("po_race", PinDirection.OUTPUT),
                    "po_bus": Port("po_bus", PinDirection.OUTPUT),
                },
                nets={n: Net(n) for n in ("clk", "d", "en1", "en2", "po_race", "po_bus")},
            )
            ir = DesignIR(top_module="vis_top", modules={"vis_top": mod})
            sh.session.design = ir
            sh.session.flat_model = fm
            sh.eval("set_context dft -scan")
            sh.eval("add_clocks 0 clk -period 100")
            sh.eval("set_system_mode analysis -ignore_errors")
            sh.eval("check_design_rules -ignore_errors")

            # Configure set_gate_report to display both shift and capture values
            gr_out = sh.eval("set_gate_report shift capture")
            self.assertIn("shift=True capture=True", gr_out)

            # Every visualizable rule analyzed returns backward/forward cone, edges, states, & Table 7-1
            for occ in ("C3-1", "E4-1"):
                out = sh.eval(f"analyze_drc_violation {occ}")
                self.assertIn(f"DRC Analysis: {occ}", out)
                self.assertIn("Callout:", out)
                self.assertIn("Remediation:", out)
                self.assertIn("shift=", out)
                self.assertIn("capture=", out)
                payload = sh.dispatcher.last_visualization_payload
                assert payload is not None
                pdict = payload.to_dict()
                self.assertTrue(pdict["table7_1"]["callout_text"])
                self.assertGreater(len(pdict["nodes"]), 1)
                self.assertGreater(len(pdict["edges"]), 0)
                self.assertGreater(len(pdict["backward_cone_ids"]), 0)
                self.assertGreater(len(pdict["forward_cone_ids"]), 0)

            # Verify filter_drc_browser filtering
            filt = sh.eval("filter_drc_browser -family E -visualizable_only")
            self.assertIn("[E4]", filt)
            self.assertNotIn("[C3]", filt)

    def test_m054_clean_and_intentionally_faulted_stage_f_regression(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        clean_proc = """
timeplate tp0 {
  period 100;
  force_pi 0;
  measure_po 40;
  pulse clk 50 20 1;
}
procedure test_setup {
  timeplate tp0;
  cycle { force clk 0; }
}
procedure shift {
  timeplate tp0;
  cycle { force se 1; force si X; measure so X; pulse clk; }
}
procedure load_unload {
  timeplate tp0;
  cycle { force clk 0; force se 1; }
  apply shift 2;
}
procedure capture {
  timeplate tp0;
  cycle { force se 0; force _pi; measure _po; pulse clk; }
}
"""
        # 1. CLEAN CIRCUIT REGRESSION (zero DRC errors across full Stage F flow)
        clean_mod = ModuleDef(
            name="clean_top",
            abstraction=DesignAbstraction.GATE,
            ports={
                "clk": Port("clk", PinDirection.INPUT),
                "se": Port("se", PinDirection.INPUT),
                "si": Port("si", PinDirection.INPUT),
                "d0": Port("d0", PinDirection.INPUT),
                "d1": Port("d1", PinDirection.INPUT),
                "so": Port("so", PinDirection.OUTPUT),
            },
            nets={n: Net(n) for n in ("clk", "se", "si", "d0", "d1", "q0", "so")},
            instances={
                "u_f0": Instance(
                    "u_f0",
                    "GEN_SDFF",
                    connections={"CK": (BitRef("clk"),), "D": (BitRef("d0"),), "SI": (BitRef("si"),), "SE": (BitRef("se"),), "Q": (BitRef("q0"),)},
                ),
                "u_f1": Instance(
                    "u_f1",
                    "GEN_SDFF",
                    connections={"CK": (BitRef("clk"),), "D": (BitRef("d1"),), "SI": (BitRef("q0"),), "SE": (BitRef("se"),), "Q": (BitRef("so"),)},
                ),
            },
        )
        clean_ir = DesignIR(top_module="clean_top", modules={"clean_top": clean_mod})
        clean_ir.attributes["dft_signals"] = {
            "se": {"signal_type": "scan_enable", "port_name": "se", "active_polarity": 1}
        }

        with TessentShellRuntime(cell_registry=reg) as sh:
            sh.session.design = clean_ir
            sh.dispatcher.procfile.document = parse_procfile_text(clean_proc, filename="clean.testproc")
            sh.eval("set_context dft -scan")
            sh.eval("add_clocks 0 clk -period 100 -shift -capture")
            sh.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
            sh.eval("create_flat_model")
            sh.eval("set_system_mode analysis")
            self.assertIn("status=PASS", sh.eval("analyze_scan_chains"))
            self.assertIn("scannable=2, non_scannable=0", sh.eval("report_scan_elements"))
            clean_drc = sh.eval("check_design_rules")
            self.assertIn("errors=0", clean_drc)

        # 2. INTENTIONALLY FAULTED MULTI-HAZARD REGRESSION
        fm_bad = FlatModel(design_name="bad_top")
        g_clk = fm_bad.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_cgen = fm_bad.add_gate(GateType.PI, "cg_en", hier_pin="cg_en")
        g_se = fm_bad.add_gate(GateType.PI, "se", hier_pin="se")
        g_si = fm_bad.add_gate(GateType.PI, "si", hier_pin="si")
        g_d0 = fm_bad.add_gate(GateType.PI, "d0", hier_pin="d0")
        g_en1 = fm_bad.add_gate(GateType.PI, "en1", hier_pin="en1")
        g_en2 = fm_bad.add_gate(GateType.PI, "en2", hier_pin="en2")
        g_tx = fm_bad.add_gate(GateType.TIEX, "u_tiex", hier_instance="u_tiex")

        # T3 blocked clock gater + C3 capture race
        g_icg = fm_bad.add_gate(GateType.AND, "u_icg", hier_instance="u_icg", fanins=(g_clk, g_cgen))
        g_race = fm_bad.add_gate(GateType.AND, "u_race", hier_instance="u_race", fanins=(g_clk, g_d0))
        f_scan = fm_bad.add_gate(GateType.DFF, "u_bad_sf", hier_instance="u_bad_sf", cell_name="GEN_SDFF", fanins=(g_icg, g_race, g_si, g_se))
        fm_bad.add_gate(GateType.PO, "so", hier_pin="so", fanins=(f_scan,))
        # S3 / C2 uncontrollable clock flop
        g_bad_clk = fm_bad.add_gate(GateType.PI, "clk_unreg", hier_pin="clk_unreg")
        fm_bad.add_gate(GateType.DFF, "u_unreg_ff", hier_instance="u_unreg_ff", cell_name="GEN_DFF", fanins=(g_bad_clk, g_d0))
        # E4 contending bus
        t1 = fm_bad.add_gate(GateType.TSD, "u_t1", fanins=(g_d0, g_en1))
        t2 = fm_bad.add_gate(GateType.TSD, "u_t2", fanins=(g_d0, g_en2))
        bus = fm_bad.add_gate(GateType.BUS, "b_err", hier_instance="b_err", fanins=(t1, t2))
        fm_bad.add_gate(GateType.PO, "y_bus", hier_pin="y_bus", fanins=(bus,))
        # XB1 unbounded X reaching PO
        fm_bad.add_gate(GateType.PO, "y_misr", hier_pin="y_misr", fanins=(g_tx,))
        fm_bad.rebuild_fanouts()
        fm_bad.compute_topo_order()

        bad_mod = ModuleDef(
            name="bad_top",
            abstraction=DesignAbstraction.GATE,
            ports={p: Port(p, PinDirection.INPUT) for p in ("clk", "cg_en", "se", "si", "d0", "en1", "en2")}
            | {p: Port(p, PinDirection.OUTPUT) for p in ("so", "y_bus", "y_misr")},
        )
        bad_ir = DesignIR(top_module="bad_top", modules={"bad_top": bad_mod})
        bad_ir.attributes["dft_signals"] = {
            "se": {"signal_type": "scan_enable", "port_name": "se", "active_polarity": 1}
        }

        bad_proc = clean_proc.replace("measure_po 40;", "measure_po 55;")  # W3 strobe inside clk pulse [50..70]
        with TessentShellRuntime(cell_registry=reg) as sh:
            sh.session.design = bad_ir
            sh.session.flat_model = fm_bad
            sh.dispatcher.procfile.document = parse_procfile_text(bad_proc, filename="bad.testproc")
            sh.eval("set_context dft -scan")
            sh.eval("add_clocks 0 clk -period 100 -shift -capture")
            sh.eval("add_tied_signals 0 cg_en")
            sh.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
            sh.eval("set_system_mode analysis -ignore_errors")

            drc_summary = sh.eval("check_design_rules -ignore_errors")
            for expected_rule in ("T3", "T1", "C3", "E4", "W3", "XB1", "S3"):
                self.assertIn(f"[{expected_rule}]", drc_summary)

            # Analyze any visualizable finding & export full report
            self.assertIn("Failing Cone", sh.eval("analyze_drc_violation T3-1"))
            with tempfile.TemporaryDirectory() as tmp:
                rpt = Path(tmp) / "stage_f.drc.rpt"
                sh.eval(f"write_drc_report {{{rpt}}} -replace")
                text = rpt.read_text(encoding="utf-8")
                self.assertIn("[T3]", text)
                self.assertIn("[XB1]", text)


if __name__ == "__main__":
    unittest.main()
