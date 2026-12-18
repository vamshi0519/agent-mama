"""Phase 40 / Milestone M050 verification tests.

Verifies Scannability Rules (``S1``–``S10``) and Non-Scan Cell Classification
(``D5``) in ``agent_mama/dft/drc_rules_scan.py``:
- Classification of every sequential cell as scannable vs. non-scannable with
  exact reasons (``missing_scan_model``, ``user_specified``, ``dont_touch``,
  ``inferred_from_drc``, ``transparent_latch``, ``functional_only_or_divider``,
  ``missing_multibit_scan_model``, ``power_domain_scan_incompatible``).
- Full ``S1``–``S10`` and ``D5`` (``TIE0/1/X``, ``INIT0/1/X``, ``TLA``) coverage.
- Dynamic ATPG feedback: ``set_drc_handling C1 -atpg_analysis on`` resolves a
  structural clock hazard and turns an ``S3`` flop back into scannable.
- Tcl commands (``report_scan_elements``, ``report_nonscan_elements``,
  ``add_nonscan_cells``, ``add_scan_exclusions``, ``report_scan_cell_mapping``,
  ``report_multibit_scan_cells``, and ``get_scan_elements`` collections).
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    BitRef,
    CellDef,
    CellLibraryRegistry,
    CellRole,
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
    load_generic_stdcell_library,
    register_liberty_parser,
)
from agent_mama.dft import (
    DrcAnalysisOptions,
    DrcContext,
    classify_scan_elements,
    evaluate_s_rules,
    run_static_learning,
)
from agent_mama.errors import TessentContextError, TessentModeError
from agent_mama.shell import TessentShellRuntime


def _make_dff_cell(name: str, *, clk_edge: str = "rise", mbits: int = 1, role: CellRole = CellRole.DFF) -> CellDef:
    pins = {
        "CK": PinDef("CK", PinDirection.INPUT, is_clock=True),
        "D": PinDef("D", PinDirection.INPUT),
        "Q": PinDef("Q", PinDirection.OUTPUT),
    }
    if role == CellRole.SDFF:
        pins["SI"] = PinDef("SI", PinDirection.INPUT)
        pins["SE"] = PinDef("SE", PinDirection.INPUT)
    attrs: dict = {"is_sequential": True, "ff": {"clock_edge": clk_edge}}
    if mbits > 1:
        attrs["bit_width"] = mbits
        attrs["multibit"] = True
    return CellDef(name=name, role=role, pins=pins, attributes=attrs)


class Phase40ScannabilityTests(unittest.TestCase):
    """Verify Scannability Rules S1-S10, D5 classification & M050 commands."""

    def test_s1_s2_s3_s4_s5_s6_s7_s8_s9_s10_and_d5_classification(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        # Ambiguous scan-equivalent pair (2 SDFF variants matching same functional DFF -> S2)
        reg.register_cell(_make_dff_cell("AMB_DFF", role=CellRole.DFF))
        reg.register_cell(_make_dff_cell("AMB_SDFF_A", role=CellRole.SDFF))
        reg.register_cell(_make_dff_cell("AMB_SDFF_B", role=CellRole.SDFF))

        # S1 cell: unique async signature / custom DFF with no SDFF equivalent
        c_only = _make_dff_cell("NO_SCAN_DFF", clk_edge="rise", role=CellRole.DFF)
        c_only.attributes["ff"]["clear"] = "RN"
        c_only.pins["RN"] = PinDef("RN", PinDirection.INPUT, is_async_reset=True)
        c_only.attributes["ff"] = {"clock_edge": "fall", "clear": "RN", "preset": "PN"}
        reg.register_cell(c_only)

        # S9 multi-bit DFF without multi-bit SDFF equivalent
        reg.register_cell(_make_dff_cell("MBFF2_NOSCAN", mbits=2, role=CellRole.DFF))
        reg.pair_scan_equivalents()

        # Build DesignIR carrying module/instance flags (dont_touch, power_domain)
        sub_dt = ModuleDef(
            name="hard_blk",
            abstraction=DesignAbstraction.GATE,
            ports={"clk": Port("clk", PinDirection.INPUT), "d": Port("d", PinDirection.INPUT), "q": Port("q", PinDirection.OUTPUT)},
            nets={"clk": Net("clk"), "d": Net("d"), "q": Net("q")},
            instances={
                "u_dt": Instance("u_dt", "GEN_DFF", connections={"CK": (BitRef("clk"),), "D": (BitRef("d"),), "Q": (BitRef("q"),)}),
            },
            attributes={"dont_touch": True},
        )
        top_mod = ModuleDef(
            name="scan_top",
            abstraction=DesignAbstraction.GATE,
            ports={"clk": Port("clk", PinDirection.INPUT), "d": Port("d", PinDirection.INPUT), "q": Port("q", PinDirection.OUTPUT)},
            nets={"clk": Net("clk"), "d": Net("d"), "q": Net("q")},
            instances={
                "u_clean": Instance("u_clean", "GEN_DFF", attributes={"power_domain_name": "PD_RET"}),
                "u_amb": Instance("u_amb", "AMB_DFF"),
                "u_noscan": Instance("u_noscan", "NO_SCAN_DFF"),
                "u_mbff": Instance("u_mbff", "MBFF2_NOSCAN"),
                "u_excl": Instance("u_excl", "GEN_DFF"),
                "u_bad_clk": Instance("u_bad_clk", "GEN_DFF"),
                "u_bad_rst": Instance("u_bad_rst", "GEN_DFF_R"),
                "u_div": Instance("u_div", "GEN_DFF"),
                "u_div_sink": Instance("u_div_sink", "GEN_DFF"),
                "u_neg": Instance("u_neg", "GEN_DFF_N"),
                "u_tla": Instance("u_tla", "GEN_DLAT"),
                "u_tie0": Instance("u_tie0", "GEN_DFF"),
                "u_hard": Instance("u_hard", "hard_blk"),
            },
        )
        ir = DesignIR(top_module="scan_top", modules={"scan_top": top_mod, "hard_blk": sub_dt})
        ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
        ir.attributes["async_reset_signals"] = {"rst": {"off_state": "0"}}
        ir.attributes["scan_exclusions"] = ["u_excl"]
        ir.attributes["scan_insertion_options"] = {"clock_edge_policy": "posedge"}
        ir.attributes["power_domains"] = {"PD_RET": {"requires_retention_scan": True}}

        # Build FlatModel directly representing every hazard category cleanly
        fm = FlatModel(design_name="scan_top")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_unreg = fm.add_gate(GateType.PI, "unreg_clk", hier_pin="unreg_clk")
        g_rst = fm.add_gate(GateType.PI, "rst", hier_pin="rst")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_t0 = fm.add_gate(GateType.TIE0, "t0")
        g_t1 = fm.add_gate(GateType.TIE1, "t1")

        # u_clean (PD_RET requires retention SDFF -> triggers S10, plus tested cleanly without PD_RET later)
        fm.add_gate(GateType.DFF, "u_clean", hier_instance="u_clean", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_amb", hier_instance="u_amb", cell_name="AMB_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_noscan", hier_instance="u_noscan", cell_name="NO_SCAN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_mbff", hier_instance="u_mbff", cell_name="MBFF2_NOSCAN", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_excl", hier_instance="u_excl", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_hard/u_dt", hier_instance="u_hard/u_dt", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_bad_clk", hier_instance="u_bad_clk", cell_name="GEN_DFF", fanins=(g_unreg, g_d))
        fm.add_gate(GateType.DFF, "u_bad_rst", hier_instance="u_bad_rst", cell_name="GEN_DFF_R", fanins=(g_clk, g_d, g_t1))
        f_div = fm.add_gate(GateType.DFF, "u_div", hier_instance="u_div", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_div_sink", hier_instance="u_div_sink", cell_name="GEN_DFF", fanins=(f_div, g_d))
        fm.add_gate(GateType.DFF, "u_neg", hier_instance="u_neg", cell_name="GEN_DFF_N", clock_polarity=-1, fanins=(g_clk, g_d))
        fm.add_gate(GateType.DLAT, "u_tla", hier_instance="u_tla", cell_name="GEN_DLAT", fanins=(g_clk, g_d))
        f_tie = fm.add_gate(GateType.DFF, "u_tie0", hier_instance="u_tie0", cell_name="GEN_DFF", fanins=(g_clk, g_t0))
        _ = g_rst
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        lres = run_static_learning(fm, cell_constraints={"u_tie0": "CT0"})
        ctx = DrcContext(
            design=ir,
            flat_model=fm,
            cell_registry=reg,
            learning=lres,
            cell_constraints={"u_tie0": "CT0"},
        )
        rep = classify_scan_elements(ctx)
        s_ids = {f.rule_id for f in rep.s_findings}
        for rule in ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
            self.assertIn(rule, s_ids)

        d5_details = {f.hier_instance: f.callout_fields["detail"] for f in rep.d5_findings}
        self.assertEqual(d5_details.get("u_tla"), "TLA")
        self.assertEqual(d5_details.get("u_tie0"), "TIE0")

        by_inst = {el.hier_instance: el for el in rep.all_elements.values()}
        self.assertFalse(by_inst["u_amb"].is_non_scannable)
        self.assertEqual(by_inst["u_noscan"].is_non_scannable_reason, "missing_scan_model")
        self.assertEqual(by_inst["u_excl"].is_non_scannable_reason, "user_specified")
        self.assertEqual(by_inst["u_hard/u_dt"].is_non_scannable_reason, "dont_touch")
        self.assertEqual(by_inst["u_bad_clk"].is_non_scannable_reason, "inferred_from_drc")
        self.assertEqual(by_inst["u_bad_rst"].is_non_scannable_reason, "inferred_from_drc")
        self.assertEqual(by_inst["u_tla"].non_scan_class, "TLA")
        self.assertEqual(by_inst[fm.gates[f_tie].hier_instance].non_scan_class, "TIE0")

    def test_atpg_analysis_clears_s3_and_restores_scannability(self) -> None:
        fm = FlatModel(design_name="atpg_s3")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_en = fm.add_gate(GateType.PI, "en", hier_pin="en")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_or = fm.add_gate(GateType.OR, "u_or", fanins=(g_clk, g_en))
        fm.add_gate(GateType.DFF, "u_f0", hier_instance="u_f0", cell_name="GEN_DFF", fanins=(g_or, g_d))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        ir = DesignIR(top_module="atpg_s3", modules={})
        ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}

        # Structural: C1 triggers -> S3 makes u_f0 non-scannable
        rep_struct = classify_scan_elements(DrcContext(design=ir, flat_model=fm, options=DrcAnalysisOptions(atpg_analysis=False)))
        self.assertEqual(len(rep_struct.non_scannable_elements), 1)
        self.assertEqual(rep_struct.non_scannable_elements[0].is_non_scannable_reason, "inferred_from_drc")

        # ATPG analysis on C1 justifies OR(clk, en) == 0 -> u_f0 becomes scannable!
        rep_atpg = classify_scan_elements(
            DrcContext(design=ir, flat_model=fm, options=DrcAnalysisOptions(atpg_analysis_rules=frozenset({"C1"})))
        )
        self.assertEqual(len(rep_atpg.scannable_elements), 1)
        self.assertEqual(len(rep_atpg.non_scannable_elements), 0)
        self.assertEqual(evaluate_s_rules(DrcContext(design=ir, flat_model=fm, options=DrcAnalysisOptions(atpg_analysis_rules=frozenset({"C1"})))), [])

    def test_m050_shell_commands_collections_and_kb_guards(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        fm = FlatModel(design_name="m050_top")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        fm.add_gate(GateType.DFF, "u_s0", hier_instance="u_s0", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_s1", hier_instance="u_s1", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_init", hier_instance="u_init", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DLAT, "u_lat", hier_instance="u_lat", cell_name="GEN_DLAT", fanins=(g_clk, g_d))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        mod = ModuleDef(
            name="m050_top",
            abstraction=DesignAbstraction.GATE,
            ports={"clk": Port("clk", PinDirection.INPUT), "d": Port("d", PinDirection.INPUT)},
            nets={"clk": Net("clk"), "d": Net("d")},
            instances={
                "u_s0": Instance("u_s0", "GEN_DFF"),
                "u_s1": Instance("u_s1", "GEN_DFF"),
                "u_init": Instance("u_init", "GEN_DFF"),
                "u_lat": Instance("u_lat", "GEN_DLAT"),
            },
        )
        ir = DesignIR(top_module="m050_top", modules={"m050_top": mod})

        with TessentShellRuntime(cell_registry=reg) as sh:
            sh.session.design = ir
            sh.session.flat_model = fm

            # Context error before dft -scan
            with self.assertRaises(TessentContextError):
                sh.eval("add_scan_exclusions u_s1")

            sh.eval("set_context dft -scan")
            sh.eval("add_clocks 0 clk -period 100")
            sh.eval("add_scan_exclusions u_s1")
            sh.eval("add_nonscan_cells u_init -class INIT0")

            # Mode error in SETUP>
            with self.assertRaises(TessentModeError):
                sh.eval("report_scan_elements")

            sh.eval("set_system_mode analysis -ignore_errors")

            full_rep = sh.eval("report_scan_elements")
            self.assertIn("scannable=1, non_scannable=3", full_rep)
            self.assertIn("u_s0 (GEN_DFF): SCANNABLE", full_rep)
            self.assertIn("u_s1 (GEN_DFF): NON_SCAN reason=user_specified", full_rep)
            self.assertIn("u_lat (GEN_DLAT): NON_SCAN reason=transparent_latch class=TLA", full_rep)

            only_sc = sh.eval("report_scan_elements -scannable")
            self.assertIn("u_s0", only_sc)
            self.assertNotIn("u_s1", only_sc)

            only_ns = sh.eval("report_scan_elements -non_scannable -reason user_specified")
            self.assertIn("u_s1", only_ns)
            self.assertNotIn("u_s0", only_ns)

            ns_rep = sh.eval("report_nonscan_elements -class INIT0")
            self.assertIn("u_init", ns_rep)
            self.assertNotIn("u_lat", ns_rep)

            map_rep = sh.eval("report_scan_cell_mapping")
            self.assertIn("GEN_DFF -> GEN_SDFF", map_rep)
            self.assertIn("No multi-bit", sh.eval("report_multibit_scan_cells"))

            # Collections integration: get_scan_elements sees live classified ScanElements!
            col_ns = sh.eval("get_scan_elements -filter {is_non_scannable == true}")
            self.assertEqual(sh.eval(f"sizeof_collection {col_ns}"), "3")

            # Remove exclusion -> u_s1 becomes scannable
            sh.eval("delete_scan_exclusions u_s1")
            self.assertIn("scannable=2, non_scannable=2", sh.eval("report_scan_elements"))
            self.assertIn("No scan exclusions", sh.eval("report_scan_exclusions"))
            sh.eval("delete_nonscan_cells u_init")
            self.assertIn("scannable=3, non_scannable=1", sh.eval("report_scan_elements"))


if __name__ == "__main__":
    unittest.main()
