"""Phase 39 / Milestone M049 verification tests.

Verifies Clock Rules (``C1``–``C30``, ``D12``) & Pre-DFT Readiness Rules
(``DFT_C1``–``DFT_C15``, ``DFT_S1``–``DFT_S8``) in
``agent_mama/dft/drc_rules_clock.py``:
- Bounded ATPG off-state justification (`justify_pin_state`) and per-rule
  ``set_drc_handling C1 -atpg_analysis on`` toggling structural vs. true UNSAT
  clock/reset controllability hazards (``C1``, ``C6``).
- Real clock/reset hazard detection: ``C2`` unregistered clock, ``C3`` same-clock
  capture race with exact ``cone_gate_ids``, ``C4`` cross-clock clock-as-data,
  ``C5`` combinational clock loop, ``C7`` dual active set/reset, ``C8`` scan-driven
  async reset, ``C9`` reset-clock pulse race, ``C10`` interacting multi-clock
  capture (cleared by ``add_clock_groups``), ``C11``–``C16`` / ``D12``,
  ``C21`` tied-active clock, and ICG rules ``C22``–``C26``.
- Pre-DFT checks ``DFT_C1``, ``DFT_C2``, ``DFT_S1``, ``DFT_S2``.
- Tcl commands (``add_clocks``, ``add_async_reset_signals``, ``add_clock_groups``,
  ``add_gated_clocks``, ``add_clock_muxes``, ``add_clock_domain_crossings``,
  ``set_drc_handling -atpg_analysis``, and ``analyze_drc_violation`` backtraces).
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
    parse_procfile_text,
)
from agent_mama.dft import (
    ClockRuleAnalyzer,
    DrcAnalysisOptions,
    DrcContext,
    evaluate_c_rules,
    evaluate_dft_cs_rules,
    justify_pin_state,
)
from agent_mama.errors import TessentCommandError, TessentModeError
from agent_mama.shell import TessentShellRuntime


def _make_design(clocks: dict[str, dict] | None = None, resets: dict[str, dict] | None = None) -> DesignIR:
    mod = ModuleDef(
        name="clk_top",
        abstraction=DesignAbstraction.GATE,
        ports={"clk": Port("clk", PinDirection.INPUT), "d": Port("d", PinDirection.INPUT), "q": Port("q", PinDirection.OUTPUT)},
        nets={"clk": Net("clk"), "d": Net("d"), "q": Net("q")},
    )
    ir = DesignIR(top_module="clk_top", modules={"clk_top": mod})
    ir.attributes["clocks"] = clocks if clocks is not None else {"clk": {"off_state": "0", "period": 100.0}}
    if resets:
        ir.attributes["async_reset_signals"] = resets
    ir.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
    return ir


class Phase39ClockDrcTests(unittest.TestCase):
    """Verify Phase 39 clock/reset/ICG/pre-DFT DRCs and M049 ATPG/backtrace support."""

    def test_c1_c6_structural_vs_atpg_analysis_justification(self) -> None:
        fm = FlatModel(design_name="atpg_just")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_en_a = fm.add_gate(GateType.PI, "en_a", hier_pin="en_a")
        g_en_b = fm.add_gate(GateType.PI, "en_b", hier_pin="en_b")
        g_rst = fm.add_gate(GateType.PI, "rst", hier_pin="rst")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_t1 = fm.add_gate(GateType.TIE1, "tie1")

        # Flop 1 clock = OR(clk, AND(en_a, en_b)) -> structurally X, but ATPG can justify en_a=0 -> SAT off_state 0
        g_gate = fm.add_gate(GateType.AND, "u_and_en", hier_instance="u_and_en", fanins=(g_en_a, g_en_b))
        g_or_clk = fm.add_gate(GateType.OR, "u_or_clk", hier_instance="u_or_clk", fanins=(g_clk, g_gate))
        # Reset = AND(rst, g_en_a) -> structurally X when rst=0 isn't sufficient without g_en_a=0 or rst=0:
        g_or_rst = fm.add_gate(GateType.OR, "u_or_rst", hier_instance="u_or_rst", fanins=(g_rst, g_gate))
        f_sat = fm.add_gate(
            GateType.DFF, "u_ff_sat", hier_instance="u_ff_sat", cell_name="GEN_DFF_R", fanins=(g_or_clk, g_d, g_or_rst)
        )

        # Flop 2 clock = OR(clk, TIE1) -> UNSAT even under ATPG (always stuck 1 during off_state)
        g_unsat_clk = fm.add_gate(GateType.OR, "u_unsat_clk", hier_instance="u_unsat_clk", fanins=(g_clk, g_t1))
        f_unsat = fm.add_gate(GateType.DFF, "u_ff_unsat", hier_instance="u_ff_unsat", cell_name="GEN_DFF", fanins=(g_unsat_clk, g_d))
        fm.add_gate(GateType.PO, "q", hier_pin="q", fanins=(f_sat, f_unsat))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        # Direct justify_pin_state checks
        sat_res = justify_pin_state(fm, g_or_clk, "0", fixed_pis={g_clk: "0"})
        self.assertTrue(sat_res.satisfiable)
        unsat_res = justify_pin_state(fm, g_unsat_clk, "0", fixed_pis={g_clk: "0"})
        self.assertFalse(unsat_res.satisfiable)
        self.assertIn(g_t1, unsat_res.cone_gate_ids)

        ir = _make_design(resets={"rst": {"off_state": "0"}})
        # Structural mode (atpg_analysis=False): both u_ff_sat and u_ff_unsat trigger C1, and u_ff_sat triggers C6
        ctx_struct = DrcContext(design=ir, flat_model=fm, options=DrcAnalysisOptions(atpg_analysis=False))
        f_struct = evaluate_c_rules(ctx_struct)
        c1_struct = [f for f in f_struct if f.rule_id == "C1"]
        self.assertEqual({f.hier_instance for f in c1_struct}, {"u_ff_sat", "u_ff_unsat"})
        self.assertTrue(any(f.rule_id == "C6" and f.hier_instance == "u_ff_sat" for f in f_struct))

        # With per-rule atpg_analysis for C1 & C6: u_ff_sat clears cleanly, only u_ff_unsat remains C1
        ctx_atpg = DrcContext(
            design=ir,
            flat_model=fm,
            options=DrcAnalysisOptions(atpg_analysis_rules=frozenset({"C1", "C6"})),
        )
        f_atpg = evaluate_c_rules(ctx_atpg)
        c1_atpg = [f for f in f_atpg if f.rule_id == "C1"]
        self.assertEqual([f.hier_instance for f in c1_atpg], ["u_ff_unsat"])
        self.assertIn(g_unsat_clk, c1_atpg[0].cone_gate_ids)
        self.assertFalse(any(f.rule_id == "C6" for f in f_atpg))

    def test_c2_c3_c4_c5_c7_c8_c9_c11_c12_c13_c21_hazards(self) -> None:
        fm = FlatModel(design_name="hazards")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_clk2 = fm.add_gate(GateType.PI, "clk2", hier_pin="clk2")
        g_clk_unreg = fm.add_gate(GateType.PI, "clk_unreg", hier_pin="clk_unreg")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_sel = fm.add_gate(GateType.PI, "mux_sel", hier_pin="mux_sel")
        g_t1 = fm.add_gate(GateType.TIE1, "const1")

        # C2: Unregistered primary clock
        fm.add_gate(GateType.DFF, "u_unreg", hier_instance="u_unreg", cell_name="GEN_DFF", fanins=(g_clk_unreg, g_d))

        # C2 & C13: Clock divider flop output feeding downstream flop clock
        f_div = fm.add_gate(GateType.DFF, "u_div", hier_instance="u_div", cell_name="GEN_DFF", fanins=(g_clk, g_d))
        fm.add_gate(GateType.DFF, "u_div_sink", hier_instance="u_div_sink", cell_name="GEN_DFF", fanins=(f_div, g_d))

        # C3: Same-clock capture race (AND(clk, d) feeds f_race.D clocked by clk)
        g_race_comb = fm.add_gate(GateType.AND, "u_race_comb", hier_instance="u_race_comb", fanins=(g_clk, g_d))
        f_race = fm.add_gate(GateType.DFF, "u_race", hier_instance="u_race", cell_name="GEN_DFF", fanins=(g_clk, g_race_comb))

        # C4: Clock feeds data input of different-clock flop
        fm.add_gate(GateType.DFF, "u_c4", hier_instance="u_c4", cell_name="GEN_DFF", fanins=(g_clk2, g_race_comb))

        # C5: Clock combinational loop AND(loop_buf, clk) -> loop_buf
        g_l1 = fm.add_gate(GateType.AND, "u_loop1", hier_instance="u_loop1", fanins=(g_clk,))
        g_l2 = fm.add_gate(GateType.BUF, "u_loop2", hier_instance="u_loop2", fanins=(g_l1,))
        fm.gates[g_l1].fanins = (g_clk, g_l2)

        # C7: Dual async set/reset asserted simultaneously + C8 scan-driven reset
        g_set = fm.add_gate(GateType.PI, "aset", hier_pin="aset")
        g_rst = fm.add_gate(GateType.PI, "arst", hier_pin="arst")
        g_set_inv = fm.add_gate(GateType.BUF, "u_set_buf", fanins=(f_div,))  # seq-driven async set -> C8
        _ = g_set_inv
        fm.add_gate(GateType.DFF, "u_dual_sr", hier_instance="u_dual_sr", cell_name="GEN_DFF_SR", fanins=(g_clk, g_d, g_set, g_rst))
        fm.add_gate(GateType.DFF, "u_seq_rst", hier_instance="u_seq_rst", cell_name="GEN_DFF_R", fanins=(g_clk, g_d, g_set_inv))

        # C11: Inverted clock driving posedge DFF
        g_clk_inv = fm.add_gate(GateType.INV, "u_clk_inv", hier_instance="u_clk_inv", fanins=(g_clk,))
        fm.add_gate(GateType.DFF, "u_inv_ck", hier_instance="u_inv_ck", cell_name="GEN_DFF", fanins=(g_clk_inv, g_d))

        # C12: Unconstrained clock mux
        g_cmux = fm.add_gate(GateType.MUX, "u_cmux", hier_instance="u_cmux", fanins=(g_sel, g_clk, g_clk2))
        fm.add_gate(GateType.DFF, "u_mux_sink", hier_instance="u_mux_sink", cell_name="GEN_DFF", fanins=(g_cmux, g_d))

        # C21: Clock pin tied active 1
        fm.add_gate(GateType.DFF, "u_tied_ck", hier_instance="u_tied_ck", cell_name="GEN_DFF", fanins=(g_t1, g_d))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        proc = parse_procfile_text(
            """
timeplate tp0 { period 100; pulse clk 50 20 1; pulse clk2 50 20 1; }
procedure shift { timeplate tp0; cycle { force clk 0; pulse clk; } }
procedure load_unload { timeplate tp0; cycle { force clk 0; } apply shift 2; }
procedure capture { timeplate tp0; cycle { force arst 1; pulse clk; } }
""",
            filename="haz.testproc",
        )
        ir = _make_design(
            clocks={"clk": {"off_state": "0", "period": 100.0}, "clk2": {"off_state": "0", "period": 100.0}},
            resets={"aset": {"off_state": "0"}, "arst": {"off_state": "0"}},
        )
        ctx = DrcContext(
            design=ir,
            flat_model=fm,
            procfile=proc,
            tied_signals={"aset": "1", "arst": "1"},
        )
        rules = {f.rule_id for f in evaluate_c_rules(ctx)}
        for expected in ("C2", "C3", "C4", "C5", "C7", "C8", "C9", "C11", "C12", "C13", "C21"):
            self.assertIn(expected, rules)

        c3_list = [f for f in evaluate_c_rules(ctx) if f.rule_id == "C3"]
        self.assertTrue(any(f.gate_id == f_race and g_race_comb in f.cone_gate_ids for f in c3_list))

    def test_c10_multi_clock_capture_c14_c15_c16_d12(self) -> None:
        fm = FlatModel(design_name="multiclk")
        g_c1 = fm.add_gate(GateType.PI, "clk1", hier_pin="clk1")
        g_c2 = fm.add_gate(GateType.PI, "clk2", hier_pin="clk2")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")

        f_l = fm.add_gate(GateType.DFF, "u_launch", hier_instance="u_launch", cell_name="GEN_DFF", fanins=(g_c1, g_d))
        comb = fm.add_gate(GateType.BUF, "u_buf", fanins=(f_l,))
        f_c = fm.add_gate(GateType.DFF, "u_cap", hier_instance="u_cap", cell_name="GEN_DFF", fanins=(g_c2, comb))
        fm.add_gate(GateType.PO, "q", hier_pin="q", fanins=(f_c,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        proc = parse_procfile_text(
            """
timeplate tp0 { period 100; pulse clk1 50 20 0; pulse clk2 50 20 1; }
procedure load_unload { timeplate tp0; cycle { pulse clk1; force clk2 1; } }
procedure capture { timeplate tp0; cycle { pulse clk1; pulse clk2; } }
""",
            filename="mc.testproc",
        )
        ir = _make_design(clocks={"clk1": {"off_state": "0", "period": 100.0}, "clk2": {"off_state": "0", "period": 100.0}})
        findings = evaluate_c_rules(DrcContext(design=ir, flat_model=fm, procfile=proc))
        rids = {f.rule_id for f in findings}
        self.assertTrue({"C10", "C14", "C15", "C16", "D12"}.issubset(rids))

        # Adding asynchronous clock groups clears C10
        ir.attributes["clock_groups"] = [["clk1"], ["clk2"]]
        findings_grp = evaluate_c_rules(DrcContext(design=ir, flat_model=fm, procfile=proc))
        self.assertNotIn("C10", {f.rule_id for f in findings_grp})

    def test_icg_c22_c23_c24_c25_c26_and_pre_dft_rules(self) -> None:
        fm = FlatModel(design_name="icg_predft")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_unreg = fm.add_gate(GateType.PI, "unreg_clk", hier_pin="unreg_clk")
        g_en_t0 = fm.add_gate(GateType.TIE0, "en_t0")
        g_te_t0 = fm.add_gate(GateType.TIE0, "te_t0")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")

        # ICG 1: OR(en_t0, te_t0) -> DLAT(u_icg_1) -> C22 (TE=0) and C23 (EN=0)
        g_or1 = fm.add_gate(GateType.OR, "u_or_icg1", fanins=(g_en_t0, g_te_t0))
        icg1 = fm.add_gate(GateType.DLAT, "u_icg_1", hier_instance="u_icg_1", cell_name="GEN_ICG", fanins=(g_or1, g_clk))

        # ICG 2 nested under ICG 1 + TE driven by internal sequential output -> C25 + C26
        f_seq = fm.add_gate(GateType.DFF, "u_flop_plain", hier_instance="u_flop_plain", cell_name="CUST_DFF", fanins=(g_unreg, g_d))
        g_or2 = fm.add_gate(GateType.OR, "u_or_icg2", fanins=(g_en_t0, f_seq))
        fm.add_gate(GateType.DLAT, "u_icg_2", hier_instance="u_icg_2", cell_name="GEN_ICG", fanins=(g_or2, icg1))

        # ICG 3 missing clock on CK -> C24
        fm.add_gate(GateType.DLAT, "u_icg_noclock", hier_instance="u_icg_noclock", cell_name="GEN_ICG", fanins=(g_or1, g_en_t0))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        reg = CellLibraryRegistry()
        reg.register_cell(
            CellDef(
                name="CUST_DFF",
                role=CellRole.DFF,
                pins={
                    "CK": PinDef("CK", PinDirection.INPUT, is_clock=True),
                    "D": PinDef("D", PinDirection.INPUT),
                    "Q": PinDef("Q", PinDirection.OUTPUT),
                },
            )
        )
        ir = _make_design(clocks={"clk": {"off_state": "0", "period": 100.0}})
        ir.attributes["dft_signals"] = {}  # remove scan_enable for DFT_S2 check

        ctx = DrcContext(design=ir, flat_model=fm, cell_registry=reg, context_string="dft -scan")
        c_rules = {f.rule_id for f in evaluate_c_rules(ctx)}
        for expected in ("C22", "C23", "C24", "C25", "C26"):
            self.assertIn(expected, c_rules)

        pre_rules = {f.rule_id for f in evaluate_dft_cs_rules(ctx)}
        self.assertTrue({"DFT_C1", "DFT_S1", "DFT_S2"}.issubset(pre_rules))

    def test_m049_tcl_workflow_set_drc_handling_atpg_and_analyze_drc_violation(self) -> None:
        fm = FlatModel(design_name="clk_top")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_en = fm.add_gate(GateType.PI, "cg_en", hier_pin="cg_en")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")

        # Controllable OR gate on clock -> cleared by set_drc_handling C1 -atpg_analysis on
        g_or = fm.add_gate(GateType.OR, "u_clk_or", hier_instance="u_clk_or", fanins=(g_clk, g_en))
        # Capture race hazard on same clock clk -> C3-1 with cone_gate_ids
        g_race = fm.add_gate(GateType.AND, "u_race_gate", hier_instance="u_race_gate", fanins=(g_clk, g_d))
        f0 = fm.add_gate(GateType.DFF, "u_f0", hier_instance="u_f0", cell_name="GEN_DFF", fanins=(g_or, g_race))
        fm.add_gate(GateType.PO, "q", hier_pin="q", fanins=(f0,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        with TessentShellRuntime() as sh:
            mod = ModuleDef(
                name="clk_top",
                abstraction=DesignAbstraction.GATE,
                ports={
                    "clk": Port("clk", PinDirection.INPUT),
                    "cg_en": Port("cg_en", PinDirection.INPUT),
                    "d": Port("d", PinDirection.INPUT),
                    "q": Port("q", PinDirection.OUTPUT),
                },
                nets={n: Net(n) for n in ("clk", "cg_en", "d", "q")},
            )
            ir = DesignIR(top_module="clk_top", modules={"clk_top": mod})
            sh.session.design = ir
            sh.session.flat_model = fm

            sh.eval("set_context dft -scan")
            sh.eval("add_clocks 0 clk -period 50 -shift -capture")
            sh.eval("add_async_reset_signals 1 rst_n")
            sh.eval("add_gated_clocks u_clk_or")
            sh.eval("add_clock_groups -asynchronous -group {clk} -group {clk_aux}")
            sh.eval("add_clock_domain_crossings -from clk -to clk_aux")
            self.assertIn("Clock clk: off_state=0 period=50.0", sh.eval("report_clocks"))
            self.assertIn("Group 0: clk", sh.eval("report_clock_groups"))

            # analyze_drc_violation blocked in SETUP>
            with self.assertRaises(TessentModeError):
                sh.eval("analyze_drc_violation C3-1")

            # Enable per-rule ATPG justification for C1 -> structural C1 false positive clears!
            atpg_ack = sh.eval("set_drc_handling C1 -atpg_analysis on")
            self.assertIn("atpg_analysis=on", atpg_ack)

            sh.eval("set_system_mode analysis -ignore_errors")
            rep_txt = sh.eval("check_design_rules -rule C -ignore_errors")
            self.assertNotIn("[C1]", rep_txt)
            self.assertIn("[C3] (C3-1)", rep_txt)

            # M049 backtrace on C3-1 via analyze_drc_violation
            bt = sh.eval("analyze_drc_violation C3-1")
            self.assertIn("DRC Analysis: C3-1 [C3]", bt)
            self.assertIn("Failing Cone", bt)
            self.assertIn("u_race_gate", bt)

            # Unknown occurrence raises CMD-404
            with self.assertRaises(TessentCommandError):
                sh.eval("analyze_drc_violation C99-1")

            sh.eval("delete_clock_domain_crossings -all")
            sh.eval("delete_clock_groups -all")
            sh.eval("delete_clocks -all")
            self.assertIn("No clocks declared", sh.eval("report_clocks"))


if __name__ == "__main__":
    unittest.main()
