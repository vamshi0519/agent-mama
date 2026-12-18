"""Phase 41 / Milestone M051 verification tests.

Verifies all six extended DRC rule families in
``agent_mama/dft/drc_rules_extended.py``:
- ``A1``–``A18``: RAM write stability, dual-port contention, clocks, and bypass.
- ``ASSERT1``–``ASSERT6``: Library cell shift/pattern/mutex/differential assertions.
- ``E1``–``E18``: Tri-state bus contention & pairwise ATPG mutual-exclusivity
  proofs (``can_co_assert_pair`` for ``E4``, ``E10``), ``E7`` float-to-Z &
  ``bus_keepers``, ``E13`` bidirectional shift OE, Tarjan SCC ``E3`` combinational
  feedback loops, and ``E5``/``E18`` SDC conflicts.
- ``W1``–``W15``: Timeplate period/pulse/strobe violations and strict KB
  ``overridable=False`` enforcement on ``W1``/``W2``/``W6`` vs. overridable
  ``W3``/``E4`` (``Milestone M051``).
- ``V1``–``V22``: UPF/CPF power-aware DRC bridge in ``DrcEngine``.
- ``XB1``–``XB8``: Forward X/Z propagation checks into compactor/MISR/PO sinks.
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    CellDef,
    CellLibraryRegistry,
    CellRole,
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
    ProcFileDocument,
    PulseSpec,
    TimeplateSpec,
    parse_upf_text,
)
from agent_mama.dft import (
    DrcAnalysisOptions,
    DrcContext,
    can_co_assert_pair,
    evaluate_a_rules,
    evaluate_assert_rules,
    evaluate_e_rules,
    evaluate_v_rules,
    evaluate_w_rules,
    evaluate_xb_rules,
)
from agent_mama.errors import DrcViolationError, TessentContextError
from agent_mama.shell import TessentShellRuntime


class Phase41ExtendedDrcTests(unittest.TestCase):
    """Verify A, ASSERT, E, W, V, and XB rules and M051 pre-ATPG DRC enforcement."""

    def test_e_rules_bus_contention_atpg_exclusivity_scc_loop_and_bidi(self) -> None:
        fm = FlatModel(design_name="bus_top")
        g_d1 = fm.add_gate(GateType.PI, "d1", hier_pin="d1")
        g_d2 = fm.add_gate(GateType.PI, "d2", hier_pin="d2")
        g_en1 = fm.add_gate(GateType.PI, "en1", hier_pin="en1")
        g_en2 = fm.add_gate(GateType.PI, "en2", hier_pin="en2")
        g_mux_en = fm.add_gate(GateType.PI, "mux_en", hier_pin="mux_en")
        g_bidir_en = fm.add_gate(GateType.PI, "bidi_oe", hier_pin="bidi_oe")

        # 1. Contending tri-state bus (en1 and en2 can co-assert -> E4 + E10 + E7 when tied 0)
        t1 = fm.add_gate(GateType.TSD, "u_t1", hier_instance="u_t1", fanins=(g_d1, g_en1))
        t2 = fm.add_gate(GateType.TSD, "u_t2", hier_instance="u_t2", fanins=(g_d2, g_en2))
        bus_bad = fm.add_gate(GateType.BUS, "bad_bus", hier_instance="bad_bus", fanins=(t1, t2))
        fm.add_gate(GateType.PO, "out_bad", hier_pin="out_bad", fanins=(bus_bad,))

        # 2. Mutually exclusive tri-state bus (mux_en vs INV(mux_en) -> UNSAT co-assert)
        g_mux_enb = fm.add_gate(GateType.INV, "u_en_inv", fanins=(g_mux_en,))
        tm1 = fm.add_gate(GateType.TSD, "u_tm1", fanins=(g_d1, g_mux_en))
        tm2 = fm.add_gate(GateType.TSD, "u_tm2", fanins=(g_d2, g_mux_enb))
        bus_ok = fm.add_gate(GateType.BUS, "ok_bus", hier_instance="ok_bus", fanins=(tm1, tm2))
        fm.add_gate(GateType.PO, "out_ok", hier_pin="out_ok", fanins=(bus_ok,))

        # 3. Internal multi-driver non-TSD short -> E1
        fm.add_gate(GateType.BUS, "short_bus", hier_instance="short_bus", fanins=(g_d1, g_d2))

        # 4. Bidirectional INOUT driver enabled during shift -> E13
        t_bidi = fm.add_gate(GateType.TSD, "u_bidi_drv", hier_instance="u_bidi_drv", fanins=(g_d1, g_bidir_en))
        fm.add_gate(GateType.PO, "io_pad", hier_pin="io_pad", fanins=(t_bidi,))

        # 5. Combinational feedback loop (Tarjan SCC -> E3)
        l1 = fm.add_gate(GateType.AND, "u_comb_l1", hier_instance="u_comb_l1", fanins=(g_d1,))
        l2 = fm.add_gate(GateType.INV, "u_comb_l2", hier_instance="u_comb_l2", fanins=(l1,))
        fm.gates[l1].fanins = (g_d1, l2)
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        # Verify direct pairwise solver
        self.assertTrue(can_co_assert_pair(fm, g_en1, g_en2).satisfiable)
        self.assertFalse(can_co_assert_pair(fm, g_mux_en, g_mux_enb).satisfiable)

        mod = ModuleDef(
            name="bus_top",
            abstraction=DesignAbstraction.GATE,
            ports={"io_pad": Port("io_pad", PinDirection.INOUT)},
            nets={"io_pad": Net("io_pad")},
        )
        ir = DesignIR(top_module="bus_top", modules={"bus_top": mod})
        ir.attributes["sdc_case_analysis"] = {"mux_en": "1"}
        ctx = DrcContext(
            design=ir,
            flat_model=fm,
            tied_signals={"en1": "0", "en2": "0", "bidi_oe": "1", "mux_en": "0"},
        )
        # Note: if en1=0, en2=0 tied, E4 doesn't co-assert under fixed tie! Test both untied (E4/E10) & tied (E7)
        res_tied = evaluate_e_rules(ctx)
        r_tied = {f.rule_id for f in res_tied}
        self.assertTrue({"E1", "E3", "E7", "E13", "E18"}.issubset(r_tied))

        ctx_free = DrcContext(design=ir, flat_model=fm, tied_signals={"bidi_oe": "1"})
        res_free = evaluate_e_rules(ctx_free)
        e4_buses = {f.net_name for f in res_free if f.rule_id == "E4"}
        self.assertEqual(e4_buses, {"bad_bus"})
        self.assertIn("E10", {f.rule_id for f in res_free})

    def test_w_rules_timing_and_overridable_enforcement(self) -> None:
        doc = ProcFileDocument()
        doc.timeplates["tp_bad"] = TimeplateSpec(
            name="tp_bad",
            period=100.0,
            force_pi=60.0,
            measure_po=55.0,  # W4 (force_pi > measure_po) + overlaps clk (W3)
            pulses={
                "clk": PulseSpec(pin="clk", offset=50.0, width=20.0, off_state="0"),
                "clk_late": PulseSpec(pin="clk_late", offset=90.0, width=20.0, off_state="0"),  # W1 (>100)
                "clk_neg": PulseSpec(pin="clk_neg", offset=10.0, width=-5.0, off_state="0"),  # W2
                "clk_tiny": PulseSpec(pin="clk_tiny", offset=20.0, width=0.1, off_state="0"),  # W5
            },
        )
        doc.timeplates["tp_zero"] = TimeplateSpec(name="tp_zero", period=0.0)  # W6

        rids = {f.rule_id for f in evaluate_w_rules(DrcContext(procfile=doc))}
        self.assertTrue({"W1", "W2", "W3", "W4", "W5", "W6"}.issubset(rids))

        with TessentShellRuntime() as sh:
            # Non-overridable rules W1, W2, W6 must reject downgrades per drc_kb.json
            with self.assertRaises(DrcViolationError):
                sh.eval("set_drc_handling W1 Warning")
            with self.assertRaises(DrcViolationError):
                sh.eval("set_drc_handling W6 Ignore")

            # Overridable timing & bus rules W3, E4 accept downgrades cleanly
            self.assertEqual(sh.eval("set_drc_handling W3 Warning"), "Warning")
            self.assertEqual(sh.eval("set_drc_handling E4 Note"), "Note")
            self.assertEqual(sh.eval("get_drc_handling W3"), "Warning")

    def test_a_ram_and_assert_library_rules(self) -> None:
        # 1. RAM A-rules
        fm = FlatModel(design_name="ram_top")
        g_clk_unreg = fm.add_gate(GateType.PI, "clk_mem", hier_pin="clk_mem")
        g_we_a = fm.add_gate(GateType.PI, "we_a", hier_pin="we_a")
        g_we_b = fm.add_gate(GateType.PI, "we_b", hier_pin="we_b")
        g_rst = fm.add_gate(GateType.PI, "rst_mem", hier_pin="rst_mem")
        g_addr = fm.add_gate(GateType.TIE0, "addr_tied")
        g_ram = fm.add_gate(
            GateType.RAM,
            "u_sram",
            hier_instance="u_sram",
            fanins=(g_clk_unreg, g_we_a, g_we_b, g_rst, g_addr),
        )
        fm.add_gate(GateType.PO, "ram_q", hier_pin="ram_q", fanins=(g_ram,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        ir = DesignIR(top_module="ram_top", modules={})
        ir.attributes["write_controls"] = {"we_a": {"off_state": "0"}, "we_b": {"off_state": "0"}}
        a_ctx = DrcContext(
            design=ir,
            flat_model=fm,
            tied_signals={"rst_mem": "1"},
            options=DrcAnalysisOptions(verbose=True),
        )
        a_ids = {f.rule_id for f in evaluate_a_rules(a_ctx)}
        self.assertTrue({"A1", "A2", "A3", "A5", "A6", "A7", "A11", "A13"}.issubset(a_ids))

        # 2. Library ASSERT rules
        reg = CellLibraryRegistry()
        reg.register_cell(
            CellDef(
                name="ASSERT_CELL",
                role=CellRole.BUF,
                pins={
                    "A": PinDef("A", PinDirection.INPUT),
                    "B": PinDef("B", PinDirection.INPUT),
                    "S_EN": PinDef("S_EN", PinDirection.INPUT),
                    "Y": PinDef("Y", PinDirection.OUTPUT),
                },
                attributes={
                    "assertions": {
                        "assert_shift": {"S_EN": "1"},
                        "mutex_pins": [("A", "B")],
                        "differential_pins": [("A", "B")],
                    }
                },
            )
        )
        fm_a = FlatModel(design_name="as_top")
        ga = fm_a.add_gate(GateType.PI, "pa", hier_pin="pa")
        gb = fm_a.add_gate(GateType.PI, "pb", hier_pin="pb")
        gs = fm_a.add_gate(GateType.TIE0, "ts0")
        g_cell = fm_a.add_gate(GateType.BUF, "u_assert", hier_instance="u_assert", cell_name="ASSERT_CELL", fanins=(ga, gb, gs))
        fm_a.add_gate(GateType.PO, "py", hier_pin="py", fanins=(g_cell,))
        fm_a.rebuild_fanouts()
        as_ctx = DrcContext(flat_model=fm_a, cell_registry=reg, tied_signals={"pa": "1", "pb": "1"})
        as_ids = {f.rule_id for f in evaluate_assert_rules(as_ctx)}
        self.assertEqual(as_ids, {"ASSERT1", "ASSERT4", "ASSERT5"})

    def test_v_rules_upf_and_xb_compactor_x_bounding(self) -> None:
        # 1. UPF V1-V4 checks
        upf = parse_upf_text(
            """
create_power_domain PD_TOP
create_power_domain PD_LOW
create_power_switch sw -domain PD_LOW -output_supply_port {vout VDD_SW}
set_isolation iso_bad -domain PD_LOW -applies_to outputs
set_retention ret_bad -domain PD_LOW -save_signal save_en
""",
            filename="vcheck.upf",
        )
        ir_v = DesignIR(
            top_module="top_v",
            modules={"top_v": ModuleDef(name="top_v", abstraction=DesignAbstraction.GATE)},
        )
        ir_v.attributes["_upf_doc"] = upf
        v_ids = {f.rule_id for f in evaluate_v_rules(DrcContext(design=ir_v))}
        self.assertTrue({"V3", "V4"}.issubset(v_ids))

        # 2. XB rules: TIEX -> MISR sink (XB1), RAM -> PO (XB4), float TSD -> PO (XB6), tied bound -> XB2
        fm_x = FlatModel(design_name="xb_top")
        g_tx = fm_x.add_gate(GateType.TIEX, "u_tiex", hier_instance="u_tiex")
        g_ram = fm_x.add_gate(GateType.RAM, "u_xram", hier_instance="u_xram")
        g_en0 = fm_x.add_gate(GateType.TIE0, "en_off")
        g_d = fm_x.add_gate(GateType.PI, "din", hier_pin="din")
        g_t0 = fm_x.add_gate(GateType.TIE0, "xb_tied0")
        g_tsd = fm_x.add_gate(GateType.TSD, "u_float_tsd", hier_instance="u_float_tsd", fanins=(g_d, g_en0))
        g_misr = fm_x.add_gate(GateType.BUF, "u_edt_misr", hier_instance="u_edt_misr", fanins=(g_tx,))
        g_xbound_bad = fm_x.add_gate(GateType.AND, "u_xbound_bad", hier_instance="u_xbound_bad", fanins=(g_tx, g_t0))
        fm_x.add_gate(GateType.PO, "obs_misr", hier_pin="obs_misr", fanins=(g_misr,))
        fm_x.add_gate(GateType.PO, "obs_ram", hier_pin="obs_ram", fanins=(g_ram,))
        fm_x.add_gate(GateType.PO, "obs_tsd", hier_pin="obs_tsd", fanins=(g_tsd,))
        fm_x.add_gate(GateType.PO, "obs_xb", hier_pin="obs_xb", fanins=(g_xbound_bad,))
        fm_x.rebuild_fanouts()
        fm_x.compute_topo_order()

        xb_ids = {f.rule_id for f in evaluate_xb_rules(DrcContext(flat_model=fm_x))}
        self.assertTrue({"XB1", "XB2", "XB4", "XB6"}.issubset(xb_ids))

    def test_m051_shell_commands_and_pre_atpg_checks(self) -> None:
        fm = FlatModel(design_name="m051_top")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_en1 = fm.add_gate(GateType.PI, "en1", hier_pin="en1")
        g_en2 = fm.add_gate(GateType.PI, "en2", hier_pin="en2")
        t1 = fm.add_gate(GateType.TSD, "t1", fanins=(g_d, g_en1))
        t2 = fm.add_gate(GateType.TSD, "t2", fanins=(g_d, g_en2))
        bus = fm.add_gate(GateType.BUS, "b0", hier_instance="b0", fanins=(t1, t2))
        fm.add_gate(GateType.PO, "y", hier_pin="y", fanins=(bus,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        with TessentShellRuntime() as sh:
            mod = ModuleDef(name="m051_top", abstraction=DesignAbstraction.GATE, ports={"y": Port("y", PinDirection.OUTPUT)})
            sh.session.design = DesignIR(top_module="m051_top", modules={"m051_top": mod})
            sh.session.flat_model = fm
            sh.dispatcher.procfile.document.timeplates["tp_err"] = TimeplateSpec(
                name="tp_err", period=50.0, measure_po=70.0
            )

            # set_x_bounding_options requires logic_bist / test_points context
            with self.assertRaises(TessentContextError):
                sh.eval("set_x_bounding_options -enabled on")

            sh.eval("set_context dft -scan")
            sh.eval("add_write_controls we_n -off_state 1")
            sh.eval("add_tristate_busses b0")
            sh.eval("add_bus_keepers b0")
            self.assertEqual(sh.session.design.attributes["bus_keepers"], ["b0"])

            rep = sh.eval("check_design_rules -rule E -ignore_errors")
            self.assertIn("[E4] (E4-1)", rep)
            rep_w = sh.eval("check_design_rules -rule W -ignore_errors")
            self.assertIn("[W1] (W1-1)", rep_w)

            sh.eval("set_context dft -logic_bist")
            xb_opt = sh.eval("set_x_bounding_options -enabled on -mode shift")
            self.assertIn("enabled=on mode=shift", xb_opt)
            self.assertIn("CLEAN", sh.eval("report_x_bounding"))


if __name__ == "__main__":
    unittest.main()
