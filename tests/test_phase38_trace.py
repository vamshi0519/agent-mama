"""Phase 38 / Milestone M048 verification tests.

Verifies Scan Chain Tracing (``T1``–``T27``) & Shadow / Transparent Latch Analysis
(``D1``–``D14``) in ``agent_mama/dft/drc_rules_trace.py``:
- Clean backward ``SO -> SI`` tracing across 3-flop ``SDFF`` chains (both design-level
  and Liberty-lowered ``primitive`` mode), odd/even inversion parity, and bottom-up
  ``ScanSegmentSpec`` segments.
- ``T1``–``T10`` diagnostics including ``T3`` blocked clock gater & combinational
  gate with exact ``cone_gate_ids`` extraction (``M048``), ``T4`` missing shift
  clock pulse, ``T5`` ``scan_enable`` failure, ``T6`` async reset override,
  ``T7`` length mismatch, ``T8`` inversion mismatch, ``T9`` overlapping cells,
  and ``T10`` missing cross-clock lockup.
- ``D1``–``D11`` shadow, remote copy, inverted copy, clock-mismatch, shorted clk/data
  (``D10``), and transparent latch (``D6``/``D11``) classification.
- Full Tessent Shell integration & KB mode/context enforcement.
"""

from __future__ import annotations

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
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
    parse_procfile_text,
    register_liberty_parser,
)
from agent_mama.dft import (
    DesignFlattener,
    DrcContext,
    DrcEngine,
    FlatteningOptions,
    ScanChainTracer,
    ScanSegmentSpec,
    evaluate_d_rules,
    evaluate_t_rules,
)
from agent_mama.errors import DrcViolationError, TessentContextError, TessentModeError
from agent_mama.shell import TessentShellRuntime


def _clean_procfile(cycles: int = 4):
    return parse_procfile_text(
        f"""
timeplate tp0 {{
  period 100;
  force_pi 0;
  measure_po 40;
  pulse clk 50 20 1;
}}
procedure test_setup {{
  timeplate tp0;
  cycle {{ force clk 0; }}
}}
procedure shift {{
  timeplate tp0;
  cycle {{ force se 1; force si X; measure so X; pulse clk; }}
}}
procedure load_unload {{
  timeplate tp0;
  cycle {{ force clk 0; force se 1; }}
  apply shift {cycles};
}}
procedure capture {{
  timeplate tp0;
  cycle {{ force se 0; force _pi; measure _po; pulse clk; }}
}}
""",
        filename="scan.testproc",
    )


def _build_3flop_scan_flat_model() -> tuple[FlatModel, dict[str, int]]:
    """Build SI -> sdff0 -> sdff1 -> INV -> sdff2 -> SO with se=1 and clk."""
    fm = FlatModel(design_name="chain_top")
    g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    g_se = fm.add_gate(GateType.PI, "se", hier_pin="se")
    g_si = fm.add_gate(GateType.PI, "si", hier_pin="si")
    g_d0 = fm.add_gate(GateType.PI, "d0", hier_pin="d0")
    g_d1 = fm.add_gate(GateType.PI, "d1", hier_pin="d1")
    g_d2 = fm.add_gate(GateType.PI, "d2", hier_pin="d2")

    f0 = fm.add_gate(GateType.DFF, "u_ff0", hier_instance="u_ff0", cell_name="GEN_SDFF", fanins=(g_clk, g_d0, g_si, g_se))
    f1 = fm.add_gate(GateType.DFF, "u_ff1", hier_instance="u_ff1", cell_name="GEN_SDFF", fanins=(g_clk, g_d1, f0, g_se))
    g_inv = fm.add_gate(GateType.INV, "u_inv_scan", hier_instance="u_inv_scan", fanins=(f1,))
    f2 = fm.add_gate(GateType.DFF, "u_ff2", hier_instance="u_ff2", cell_name="GEN_SDFF", fanins=(g_clk, g_d2, g_inv, g_se))
    g_so = fm.add_gate(GateType.PO, "so", hier_pin="so", fanins=(f2,))
    fm.rebuild_fanouts()
    fm.compute_topo_order()
    return fm, {"clk": g_clk, "se": g_se, "si": g_si, "so": g_so, "f0": f0, "f1": f1, "inv": g_inv, "f2": f2}


class Phase38TraceTests(unittest.TestCase):
    """Verify Scan Chain Tracer (T1-T27) and Shadow/Latch Classifier (D1-D14)."""

    def _ctx(
        self,
        fm: FlatModel,
        *,
        chains: list[ScanChain] | None = None,
        segments: list[ScanSegmentSpec] | None = None,
        procfile=None,
        design: DesignIR | None = None,
        tied: dict[str, str] | None = None,
        inputs: dict[str, str] | None = None,
    ) -> DrcContext:
        if design is None:
            design = DesignIR(top_module=fm.design_name, modules={})
            design.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
            design.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
        if segments:
            design.attributes["scan_segments"] = {s.name: s.to_dict() for s in segments}
        modes: dict[str, ScanMode] = {}
        if chains:
            modes["internal"] = ScanMode(name="internal", chains=list(chains))
        return DrcContext(
            design=design,
            flat_model=fm,
            scan_modes=modes,
            procfile=procfile,
            tied_signals=dict(tied or {}),
            input_constraints=dict(inputs or {}),
        )

    def test_clean_chain_and_segment_backward_trace_with_inversion_parity(self) -> None:
        fm, gids = _build_3flop_scan_flat_model()
        chain = ScanChain(name="ch0", scan_in="si", scan_out="so", scan_enable="se")
        seg = ScanSegmentSpec(name="seg0", scan_in="si", scan_out="so", scan_enable="se", expected_length=3)
        ctx = self._ctx(fm, chains=[chain], segments=[seg], procfile=_clean_procfile(cycles=4))

        res = ScanChainTracer().trace(ctx)
        rep = res.chain_reports["ch0"]
        self.assertTrue(rep.trace_complete)
        self.assertEqual(rep.traced_gate_ids, (gids["f0"], gids["f1"], gids["f2"]))
        self.assertEqual(rep.traced_instances, ("u_ff0", "u_ff1", "u_ff2"))
        self.assertEqual(rep.inversion_count, 1)
        self.assertTrue(rep.inversion_parity_resolved)
        self.assertEqual([f.rule_id for f in res.t_findings], [])
        self.assertTrue(res.segment_reports["seg0"].trace_complete)
        self.assertEqual(list(chain.element_gate_ids), [gids["f0"], gids["f1"], gids["f2"]])

    def test_primitive_liberty_lowered_sdff_chain_trace_and_t5_on_se_zero(self) -> None:
        reg = CellLibraryRegistry()
        register_liberty_parser(reg)
        load_generic_stdcell_library(reg)

        mod = ModuleDef(
            name="prim_scan",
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
                "u_s0": Instance(
                    name="u_s0",
                    cell_or_module="GEN_SDFF",
                    connections={"CK": (BitRef("clk"),), "D": (BitRef("d0"),), "SI": (BitRef("si"),), "SE": (BitRef("se"),), "Q": (BitRef("q0"),)},
                ),
                "u_s1": Instance(
                    name="u_s1",
                    cell_or_module="GEN_SDFF",
                    connections={"CK": (BitRef("clk"),), "D": (BitRef("d1"),), "SI": (BitRef("q0"),), "SE": (BitRef("se"),), "Q": (BitRef("so"),)},
                ),
            },
        )
        ir = DesignIR(top_module="prim_scan", modules={"prim_scan": mod})
        ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
        ir.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}

        fres = DesignFlattener(cell_registry=reg, options=FlatteningOptions(gate_level="primitive")).flatten(ir)
        chain = ScanChain(name="c_prim", scan_in="si", scan_out="so", scan_enable="se")
        ctx = DrcContext(
            design=ir,
            flat_model=fres.flat_model,
            cell_registry=reg,
            scan_modes={"internal": ScanMode(name="internal", chains=[chain])},
            procfile=_clean_procfile(cycles=4),
        )
        res = ScanChainTracer().trace(ctx)
        self.assertTrue(res.chain_reports["c_prim"].trace_complete)
        self.assertEqual(len(res.chain_reports["c_prim"].traced_gate_ids), 2)
        self.assertEqual([f.rule_id for f in res.t_findings], [])

        # Now constrain se=0 -> should detect T5 + T1 on lowered MUX
        bad_ctx = DrcContext(
            design=ir,
            flat_model=fres.flat_model,
            cell_registry=reg,
            scan_modes={"internal": ScanMode(name="internal", chains=[chain])},
            procfile=_clean_procfile(cycles=4),
            tied_signals={"se": "0"},
        )
        bad_res = ScanChainTracer().trace(bad_ctx)
        rule_ids = {f.rule_id for f in bad_res.t_findings}
        self.assertIn("T5", rule_ids)
        self.assertIn("T1", rule_ids)

    def test_t3_blocked_clock_gater_and_combinational_gate_with_cone_paths(self) -> None:
        fm = FlatModel(design_name="t3_blocks")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_cg_en = fm.add_gate(GateType.PI, "cg_en", hier_pin="cg_en")
        g_blk = fm.add_gate(GateType.PI, "blk", hier_pin="blk")
        g_se = fm.add_gate(GateType.PI, "se", hier_pin="se")
        g_si = fm.add_gate(GateType.PI, "si", hier_pin="si")
        g_d0 = fm.add_gate(GateType.PI, "d0", hier_pin="d0")
        g_d1 = fm.add_gate(GateType.PI, "d1", hier_pin="d1")

        # ICG clock gater AND(clk, cg_en) with cg_en tied to 0
        g_icg = fm.add_gate(GateType.AND, "u_icg_gater", hier_instance="u_icg_gater", fanins=(g_clk, g_cg_en))
        f0 = fm.add_gate(GateType.DFF, "u_f0", hier_instance="u_f0", cell_name="GEN_SDFF", fanins=(g_icg, g_d0, g_si, g_se))
        # Combinational AND blocking data path: AND(f0, blk) with blk tied 0
        g_and = fm.add_gate(GateType.AND, "u_comb_block", hier_instance="u_comb_block", fanins=(f0, g_blk))
        f1 = fm.add_gate(GateType.DFF, "u_f1", hier_instance="u_f1", cell_name="GEN_SDFF", fanins=(g_clk, g_d1, g_and, g_se))
        g_so = fm.add_gate(GateType.PO, "so", hier_pin="so", fanins=(f1,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        chain = ScanChain(name="ch_blk", scan_in="si", scan_out="so", scan_enable="se")
        ctx = self._ctx(
            fm,
            chains=[chain],
            procfile=_clean_procfile(cycles=4),
            tied={"blk": "0", "cg_en": "0"},
        )
        res = ScanChainTracer().trace(ctx)
        t3_list = [f for f in res.t_findings if f.rule_id == "T3"]
        self.assertTrue(t3_list)
        self.assertFalse(res.chain_reports["ch_blk"].trace_complete)
        # Verify blocking cone extraction includes u_comb_block / blk (or u_icg_gater / cg_en)
        self.assertTrue(any(len(f.cone_gate_ids) >= 2 and g_and in f.cone_gate_ids for f in t3_list))

        # Unblock data path (`blk=1`) so backward trace reaches f0 and hits blocked ICG `u_icg_gater`
        ctx_icg = self._ctx(
            fm,
            chains=[chain],
            procfile=_clean_procfile(cycles=4),
            tied={"blk": "1", "cg_en": "0"},
        )
        res_icg = ScanChainTracer().trace(ctx_icg)
        t3_icg = [f for f in res_icg.t_findings if f.rule_id == "T3"]
        self.assertEqual(len(t3_icg), 1)
        self.assertEqual(t3_icg[0].gate_id, g_icg)
        self.assertIn(g_cg_en, t3_icg[0].cone_gate_ids)

    def test_t2_t4_t6_t7_t8_t9_t10_diagnostics(self) -> None:
        fm = FlatModel(design_name="t_multi")
        g_clk_a = fm.add_gate(GateType.PI, "clk_a", hier_pin="clk_a")
        g_clk_b = fm.add_gate(GateType.PI, "clk_b", hier_pin="clk_b")
        g_clk_dead = fm.add_gate(GateType.PI, "clk_dead", hier_pin="clk_dead")
        g_se = fm.add_gate(GateType.PI, "se", hier_pin="se")
        g_rst = fm.add_gate(GateType.PI, "rst", hier_pin="rst")
        g_si1 = fm.add_gate(GateType.PI, "si1", hier_pin="si1")
        g_si2 = fm.add_gate(GateType.PI, "si2", hier_pin="si2")
        g_si_rst = fm.add_gate(GateType.PI, "si_rst", hier_pin="si_rst")
        g_si_dead = fm.add_gate(GateType.PI, "si_dead", hier_pin="si_dead")
        g_t0 = fm.add_gate(GateType.TIE0, "const0")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")

        # Chain 1: cross-clock without lockup (clk_a -> clk_b -> T10)
        f0 = fm.add_gate(GateType.DFF, "u_fa", hier_instance="u_fa", cell_name="GEN_SDFF", fanins=(g_clk_a, g_d, g_si1, g_se))
        f1 = fm.add_gate(GateType.DFF, "u_fb", hier_instance="u_fb", cell_name="GEN_SDFF", fanins=(g_clk_b, g_d, f0, g_se))
        fm.add_gate(GateType.PO, "so1", hier_pin="so1", fanins=(f1,))

        # Chain 2 overlaps f1 (T9)
        fm.add_gate(GateType.PO, "so2", hier_pin="so2", fanins=(f1,))

        # Chain 3 constant TIE0 output (T2) + broken (T1)
        fm.add_gate(GateType.PO, "so3", hier_pin="so3", fanins=(g_t0,))

        # Chain 4: async reset active during shift (T6)
        f_rst = fm.add_gate(GateType.DFF, "u_frst", hier_instance="u_frst", cell_name="GEN_SDFF", fanins=(g_clk_a, g_d, g_si_rst, g_se, g_rst))
        fm.add_gate(GateType.PO, "so_rst", hier_pin="so_rst", fanins=(f_rst,))

        # Chain 5: dead clock clk_dead failing to pulse during shift (T4)
        f_dead = fm.add_gate(GateType.DFF, "u_fdead", hier_instance="u_fdead", cell_name="GEN_SDFF", fanins=(g_clk_dead, g_d, g_si_dead, g_se))
        fm.add_gate(GateType.PO, "so_dead", hier_pin="so_dead", fanins=(f_dead,))
        _ = g_si2
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        proc = parse_procfile_text(
            """
timeplate tp0 {
  period 100;
  pulse clk_a 50 20 1;
  pulse clk_b 50 20 1;
}
procedure shift {
  timeplate tp0;
  cycle { force se 1; force rst 1; pulse clk_a; pulse clk_b; }
}
procedure load_unload {
  timeplate tp0;
  cycle { force se 1; force rst 1; }
  apply shift 4;
}
""",
            filename="tmulti.testproc",
        )
        design = DesignIR(top_module="t_multi", modules={})
        design.attributes["clocks"] = {
            "clk_a": {"off_state": "0", "period": 100.0},
            "clk_b": {"off_state": "0", "period": 100.0},
            "clk_dead": {"off_state": "0", "period": 100.0},
        }
        design.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
        design.attributes["scan_chains"] = {
            "c1": {"scan_in": "si1", "scan_out": "so1", "scan_enable": "se"},
            "c2": {"scan_in": "si2", "scan_out": "so2", "scan_enable": "se"},
            "c3": {"scan_in": "si2", "scan_out": "so3", "scan_enable": "se"},
            "c_rst": {"scan_in": "si_rst", "scan_out": "so_rst", "scan_enable": "se"},
            "c_dead": {"scan_in": "si_dead", "scan_out": "so_dead", "scan_enable": "se"},
        }
        res = ScanChainTracer().trace(self._ctx(fm, design=design, procfile=proc))
        rules = {f.rule_id for f in res.t_findings}
        self.assertIn("T2", rules)
        self.assertIn("T4", rules)   # clk_b fails to pulse in shift
        self.assertIn("T6", rules)   # rst=1 overrides shifted data
        self.assertIn("T9", rules)   # f1 shared by c1 and c2
        self.assertIn("T10", rules)  # clk_a -> clk_b without lockup

        # Verify T7 length mismatch & T8 inversion mismatch when trace reaches SI cleanly
        fm_ok, _ = _build_3flop_scan_flat_model()
        d_ok = DesignIR(top_module="chain_top", modules={})
        d_ok.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
        d_ok.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
        d_ok.attributes["scan_chains"] = {
            "ch_len": {"scan_in": "si", "scan_out": "so", "scan_enable": "se", "length": 99, "expected_inversion": 0}
        }
        res_ok = ScanChainTracer().trace(self._ctx(fm_ok, design=d_ok, procfile=_clean_procfile(cycles=100)))
        ok_rules = {f.rule_id for f in res_ok.t_findings}
        self.assertIn("T7", ok_rules)
        self.assertIn("T8", ok_rules)

    def test_d_rules_shadow_copy_inverted_shorted_and_transparent_latch(self) -> None:
        fm = FlatModel(design_name="shadow_lat")
        g_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        g_clk_upd = fm.add_gate(GateType.PI, "clk_upd", hier_pin="clk_upd")
        g_se = fm.add_gate(GateType.PI, "se", hier_pin="se")
        g_si = fm.add_gate(GateType.PI, "si", hier_pin="si")
        g_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_en = fm.add_gate(GateType.PI, "lat_en", hier_pin="lat_en")

        # Main 1-flop chain: master u_m0
        m0 = fm.add_gate(GateType.DFF, "u_m0", hier_instance="u_m0", cell_name="GEN_SDFF", fanins=(g_clk, g_d, g_si, g_se))
        fm.add_gate(GateType.PO, "so", hier_pin="so", fanins=(m0,))

        # Remote copy DFF (direct Q copy on same clock -> D1 + D2)
        fm.add_gate(GateType.DFF, "u_copy", hier_instance="u_copy", cell_name="GEN_DFF", fanins=(g_clk, m0))
        # Inverted copy on different clock (D1 + D9)
        m0_n = fm.add_gate(GateType.INV, "u_inv_q", fanins=(m0,))
        fm.add_gate(GateType.DFF, "u_copy_inv", hier_instance="u_copy_inv", cell_name="GEN_DFF", fanins=(g_clk, m0_n))
        # Combinational shadow flop on clk_upd (D1 + D3 + D8)
        comb_sh = fm.add_gate(GateType.AND, "u_sh_comb", fanins=(m0, g_d))
        fm.add_gate(GateType.DFF, "u_shadow", hier_instance="u_shadow", cell_name="GEN_DFF", fanins=(g_clk_upd, comb_sh))
        # Transparent latch without seq_transparent (D6 + D11)
        fm.add_gate(GateType.DLAT, "u_tla", hier_instance="u_tla", cell_name="DLAT", fanins=(g_clk, g_d))
        # Clock-data shorted flop (D10)
        fm.add_gate(GateType.DFF, "u_short", hier_instance="u_short", cell_name="GEN_DFF", fanins=(g_en, g_en))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        chain = ScanChain(name="c_sh", scan_in="si", scan_out="so", scan_enable="se")
        ctx = self._ctx(fm, chains=[chain], procfile=_clean_procfile(cycles=4))
        res = ScanChainTracer().trace(ctx)
        d_rules = {f.rule_id for f in res.d_findings}
        for expected in ("D1", "D2", "D3", "D6", "D8", "D9", "D10", "D11"):
            self.assertIn(expected, d_rules)
        self.assertEqual(len(res.transparent_latches), 1)
        self.assertFalse(res.transparent_latches[0].has_seq_transparent)

        # With seq_transparent procedure present -> D11 clears while D6 remains
        proc_with_lat = parse_procfile_text(
            """
timeplate tp0 { period 100; pulse clk 50 20 1; }
procedure shift { timeplate tp0; cycle { force se 1; force si X; measure so X; pulse clk; } }
procedure load_unload { timeplate tp0; cycle { force se 1; } apply shift 2; }
procedure capture { timeplate tp0; cycle { force se 0; pulse clk; } }
procedure seq_transparent { timeplate tp0; cycle { pulse lat_en; } }
""",
            filename="lat.testproc",
        )
        res_lat = ScanChainTracer().trace(self._ctx(fm, chains=[chain], procfile=proc_with_lat))
        lat_rules = {f.rule_id for f in res_lat.d_findings}
        self.assertIn("D6", lat_rules)
        self.assertNotIn("D11", lat_rules)

    def test_shell_commands_workflow_and_kb_context_mode_enforcement(self) -> None:
        fm, _ = _build_3flop_scan_flat_model()
        with TessentShellRuntime() as sh:
            mod = ModuleDef(
                name="chain_top",
                abstraction=DesignAbstraction.GATE,
                ports={
                    "clk": Port("clk", PinDirection.INPUT),
                    "se": Port("se", PinDirection.INPUT),
                    "si": Port("si", PinDirection.INPUT),
                    "so": Port("so", PinDirection.OUTPUT),
                },
                nets={n: Net(n) for n in ("clk", "se", "si", "so")},
            )
            design = DesignIR(top_module="chain_top", modules={"chain_top": mod})
            design.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
            design.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
            sh.session.design = design
            sh.session.flat_model = fm
            sh.dispatcher.procfile.document = _clean_procfile(cycles=4)

            # Wrong context -> TessentContextError
            with self.assertRaises(TessentContextError):
                sh.eval("add_scan_chains c0 -scan_in si -scan_out so")

            sh.eval("set_context dft -scan")
            sh.eval("add_scan_chains c0 -scan_in si -scan_out so -scan_enable se")
            sh.eval("add_scan_segments s0 -scan_in si -scan_out so -scan_enable se -length 3")

            # analyze_scan_chains blocked in SETUP>
            with self.assertRaises(TessentModeError):
                sh.eval("analyze_scan_chains")

            sh.eval("set_system_mode analysis")
            # add_scan_chains blocked in ANALYSIS>
            with self.assertRaises(TessentModeError):
                sh.eval("add_scan_chains c1 -scan_in si -scan_out so")

            rep = sh.eval("analyze_scan_chains")
            self.assertIn("Chain c0", rep)
            self.assertIn("status=PASS", rep)
            self.assertIn("u_ff0 -> u_ff1 -> u_ff2", sh.eval("report_scan_chains"))
            self.assertIn("Segment s0", sh.eval("report_scan_segments"))

            sh.eval("set_scan_chain_order c0 -cells {u_ff0 u_ff1 u_ff2}")
            order = sh.eval("get_scan_chain_order c0")
            self.assertIn("u_ff0", order)
            self.assertIn("u_ff2", order)

            verify_out = sh.eval("verify_scan_chains c0")
            self.assertIn("PASS", verify_out)
            self.assertIn("shadow", sh.eval("report_shadow_cells").lower())
            self.assertIn("latches", sh.eval("report_transparent_latches").lower())

            sh.eval("delete_scan_segments s0")
            sh.eval("delete_scan_chains c0")
            self.assertIn("No scan", sh.eval("report_scan_chains"))


if __name__ == "__main__":
    unittest.main()
