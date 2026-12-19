"""Phase 48 / Milestone M060 verification tests.

Verifies Lockup Latch/Flop & SI/SO Pipelining Insertion (``insert_test_logic`` Part 2):
- Automatic lockup latch (``GEN_LOCKUP_L``) insertion on cross-clock-domain and
  rising-to-falling (``posedge -> negedge``) transitions, clocked on launch clock.
- Lockup flop selection (``-lockup_cell_type flop`` -> ``GEN_LOCKUP_F``) via
  ``set_lockup_options``, ``set_scan_insertion_options``, and ``insert_test_logic``.
- Optional ``SI`` and ``SO`` pipeline flop insertion (``set_si_pipelining``,
  ``-si_pipelining``, ``-si_pipelining_type``).
- Post-insertion ``T``-rule chain tracing (``T10``/``T7`` clean) and multi-phase
  serial shift simulation without hold-time races (``Milestone M060``).
"""

from __future__ import annotations

import unittest

from agent_mama.core import (
    BitRef,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    load_generic_stdcell_library,
)
from agent_mama.dft import simulate_serial_shift
from agent_mama.errors import DrcViolationError
from agent_mama.shell import TessentShellRuntime


def _build_multiclock_hier_design() -> DesignIR:
    """Hierarchical 2-clock design: sub_blk (clk1, 2 FFs) -> top (clk2, 2 FFs)."""
    sub = ModuleDef(
        name="sub_dom1",
        abstraction=DesignAbstraction.GATE,
        ports={
            "s_clk1": Port("s_clk1", PinDirection.INPUT),
            "s_din": Port("s_din", PinDirection.INPUT),
            "s_q": Port("s_q", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("s_clk1", "s_din", "s_q", "sq0")},
        instances={
            "u_d1_0": Instance(
                "u_d1_0",
                "GEN_DFF",
                connections={"D": (BitRef("s_din"),), "CK": (BitRef("s_clk1"),), "Q": (BitRef("sq0"),)},
            ),
            "u_d1_1": Instance(
                "u_d1_1",
                "GEN_DFF",
                connections={"D": (BitRef("sq0"),), "CK": (BitRef("s_clk1"),), "Q": (BitRef("s_q"),)},
            ),
        },
    )

    top = ModuleDef(
        name="mc_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk1": Port("clk1", PinDirection.INPUT),
            "clk2": Port("clk2", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "dout": Port("dout", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk1", "clk2", "din", "dout", "sub_out", "tq0")},
        instances={
            "u_sub": Instance(
                "u_sub",
                "sub_dom1",
                is_leaf_cell=False,
                connections={
                    "s_clk1": (BitRef("clk1"),),
                    "s_din": (BitRef("din"),),
                    "s_q": (BitRef("sub_out"),),
                },
            ),
            "u_d2_0": Instance(
                "u_d2_0",
                "GEN_DFF",
                connections={"D": (BitRef("sub_out"),), "CK": (BitRef("clk2"),), "Q": (BitRef("tq0"),)},
            ),
            "u_d2_1": Instance(
                "u_d2_1",
                "GEN_DFF",
                connections={"D": (BitRef("tq0"),), "CK": (BitRef("clk2"),), "Q": (BitRef("dout"),)},
            ),
        },
    )
    return DesignIR(top_module="mc_top", modules={"mc_top": top, "sub_dom1": sub})


def _build_mixed_edge_design() -> DesignIR:
    """Single-clock design with both posedge and negedge flops."""
    top = ModuleDef(
        name="mixed_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "dout": Port("dout", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "din", "dout", "q0", "q1")},
        instances={
            "u_a_pos": Instance(
                "u_a_pos",
                "GEN_DFF",
                connections={"D": (BitRef("din"),), "CK": (BitRef("clk"),), "Q": (BitRef("q0"),)},
            ),
            "u_b_neg": Instance(
                "u_b_neg",
                "GEN_DFF_N",
                connections={"D": (BitRef("q0"),), "CKN": (BitRef("clk"),), "Q": (BitRef("q1"),)},
            ),
            "u_c_pos": Instance(
                "u_c_pos",
                "GEN_DFF",
                connections={"D": (BitRef("q1"),), "CK": (BitRef("clk"),), "Q": (BitRef("dout"),)},
            ),
        },
    )
    return DesignIR(top_module="mixed_top", modules={"mixed_top": top})


class Phase48LockupPipeliningTests(unittest.TestCase):
    """Verify automatic lockups, SI/SO pipelining, T-rules, and race-free shift simulation (M060)."""

    def _new_rt(self, design: DesignIR) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        rt.session.design = design
        return rt

    def test_multiclock_auto_lockup_latch_and_shift_sim(self) -> None:
        rt = self._new_rt(_build_multiclock_hier_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1
            set_system_mode analysis -ignore_errors
            """
        )

        msg = rt.eval("insert_test_logic")
        self.assertIn("lockups=1", msg)
        ins_res = rt.dispatcher.last_scan_insertion_result
        self.assertEqual(ins_res.lockups_inserted, 1)
        self.assertEqual(ins_res.lockup_latches_inserted, 1)
        self.assertEqual(ins_res.lockup_flops_inserted, 0)

        # Verify lockup instance is GEN_LOCKUP_L inside launch scope (sub_dom1) driven by s_clk1
        sub = rt.session.design.modules["sub_dom1"]
        lk_insts = [inst for inst in sub.instances.values() if inst.cell_or_module == "GEN_LOCKUP_L"]
        self.assertEqual(len(lk_insts), 1)
        self.assertEqual(lk_insts[0].connections["EN"][0].net_name, "s_clk1")

        # Post-insertion chain tracing (T-rules) and serial shift simulation pass cleanly
        ver = rt.eval("verify_scan_chains -simulate_shift")
        self.assertIn("lockups=1", ver)
        self.assertIn("passed=True", ver)
        self.assertIn("races=0", ver)
        t_rules = {f.rule_id for f in rt.dispatcher.last_trace_result.t_findings}
        self.assertNotIn("T10", t_rules)
        self.assertNotIn("T7", t_rules)

        # Check all-0, all-1, and alternating shift vectors explicitly
        for vec in ("000000", "111111", "10101100"):
            sres = simulate_serial_shift(
                rt.session.design,
                rt.session.flat_model,
                cell_registry=rt.cell_registry,
                scan_modes=rt.session.scan_modes,
                vector=vec,
            )
            self.assertTrue(sres.passed, f"Shift vector {vec} failed: {sres}")
            self.assertEqual(sres.shifted_out, vec)
            self.assertEqual(sres.hold_races, [])

    def test_multiclock_lockup_flop_switch_and_missing_lockup_race_detection(self) -> None:
        # 1. -lockup_cell_type flop inserts GEN_LOCKUP_F and passes without races
        rt = self._new_rt(_build_multiclock_hier_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1 -lockup_cell_type flop
            set_system_mode analysis -ignore_errors
            insert_test_logic
            """
        )
        ins_res = rt.dispatcher.last_scan_insertion_result
        self.assertEqual(ins_res.lockup_flops_inserted, 1)
        self.assertEqual(ins_res.lockup_latches_inserted, 0)
        sub = rt.session.design.modules["sub_dom1"]
        self.assertTrue(any(inst.cell_or_module == "GEN_LOCKUP_F" for inst in sub.instances.values()))

        ver = rt.eval("verify_scan_chains -simulate_shift")
        self.assertIn("lockups=1", ver)
        self.assertIn("passed=True", ver)
        self.assertIn("races=0", ver)
        self.assertNotIn("T10", {f.rule_id for f in rt.dispatcher.last_trace_result.t_findings})

        # 2. Disabling lockups produces T10 + HOLD_CLOCK_DOMAIN_RACE in shift simulation
        rt_off = self._new_rt(_build_multiclock_hier_design())
        rt_off.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1
            set_lockup_options -insert off
            set_system_mode analysis -ignore_errors
            insert_test_logic
            """
        )
        self.assertEqual(rt_off.dispatcher.last_scan_insertion_result.lockups_inserted, 0)
        with self.assertRaises(DrcViolationError):
            rt_off.eval("verify_scan_chains -simulate_shift")
        self.assertIn("T10", {f.rule_id for f in rt_off.dispatcher.last_trace_result.t_findings})

    def test_mixed_edge_posedge_to_negedge_lockups(self) -> None:
        # Force posedge->negedge ordering (-order_falling_before_rising off) with -lockup_cell_type latch
        rt = self._new_rt(_build_mixed_edge_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1 -order_falling_before_rising off
            set_system_mode analysis -ignore_errors
            insert_test_logic -lockup_cell_type latch
            """
        )
        self.assertEqual(rt.dispatcher.last_scan_insertion_result.lockup_latches_inserted, 1)
        ver = rt.eval("verify_scan_chains -simulate_shift")
        self.assertIn("passed=True", ver)
        self.assertIn("races=0", ver)
        self.assertNotIn("T10", {f.rule_id for f in rt.dispatcher.last_trace_result.t_findings})

        # Same boundary with -lockup_cell_type flop passes cleanly
        rt_f = self._new_rt(_build_mixed_edge_design())
        rt_f.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1 -order_falling_before_rising off
            set_system_mode analysis -ignore_errors
            insert_test_logic -lockup_cell_type flop
            """
        )
        self.assertEqual(rt_f.dispatcher.last_scan_insertion_result.lockup_flops_inserted, 1)
        ver_f = rt_f.eval("verify_scan_chains -simulate_shift")
        self.assertIn("passed=True", ver_f)
        self.assertIn("races=0", ver_f)

        # Disabling lockups on posedge->negedge flags shoot-through hold race
        rt_no = self._new_rt(_build_mixed_edge_design())
        rt_no.eval(
            """
            set_context dft -scan
            add_clocks 0 clk -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1 -order_falling_before_rising off
            set_lockup_options -insert off
            set_system_mode analysis -ignore_errors
            insert_test_logic
            """
        )
        sres_no = simulate_serial_shift(
            rt_no.session.design,
            rt_no.session.flat_model,
            cell_registry=rt_no.cell_registry,
            scan_modes=rt_no.session.scan_modes,
            vector="1010",
        )
        self.assertFalse(sres_no.passed)
        self.assertTrue(any(r.rule_id == "HOLD_EDGE_SHOOT_THROUGH" for r in sres_no.hold_races))

    def test_si_and_so_pipelining_stages_with_multiclock_design(self) -> None:
        rt = self._new_rt(_build_multiclock_hier_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1
            set_si_pipelining -si_stages 2 -so_stages 1 -pipeline_type posedge
            set_system_mode analysis -ignore_errors
            """
        )

        msg = rt.eval("insert_test_logic")
        self.assertIn("pipeline_flops=3", msg)
        self.assertIn("lockups=1", msg)
        ins_res = rt.dispatcher.last_scan_insertion_result
        self.assertEqual(ins_res.si_pipeline_flops_inserted, 2)
        self.assertEqual(ins_res.so_pipeline_flops_inserted, 1)
        self.assertEqual(ins_res.pipeline_flops_inserted, 3)

        # 4 data flops + 2 SI pipe + 1 SO pipe + 1 lockup = 8 traced sequential elements
        ver = rt.eval("verify_scan_chains -simulate_shift")
        self.assertIn("len=8", ver)
        self.assertIn("lockups=1", ver)
        self.assertIn("passed=True", ver)
        self.assertIn("races=0", ver)
        t_rules = {f.rule_id for f in rt.dispatcher.last_trace_result.t_findings}
        self.assertNotIn("T7", t_rules)
        self.assertNotIn("T10", t_rules)

        # Also test -si_pipelining / -si_pipelining_type switches directly on insert_test_logic
        rt_sw = self._new_rt(_build_multiclock_hier_design())
        rt_sw.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1
            set_system_mode analysis -ignore_errors
            insert_test_logic -si_pipelining 1 -si_pipelining_type both
            """
        )
        sw_res = rt_sw.dispatcher.last_scan_insertion_result
        self.assertEqual(sw_res.si_pipeline_flops_inserted, 1)
        self.assertEqual(sw_res.so_pipeline_flops_inserted, 1)
        ver_sw = rt_sw.eval("verify_scan_chains -simulate_shift")
        self.assertIn("passed=True", ver_sw)
        self.assertIn("races=0", ver_sw)

    def test_si_pipelining_negedge_before_posedge_chain(self) -> None:
        rt = self._new_rt(_build_multiclock_hier_design())
        rt.eval(
            """
            set_context dft -scan
            add_clocks 0 clk1 -period 100 -shift -capture
            add_clocks 0 clk2 -period 100 -shift -capture
            set_scan_enable se -polarity 1
            set_scan_insertion_options -chain_count 1 -si_pipelining 1 -si_pipelining_type negedge
            set_system_mode analysis -ignore_errors
            insert_test_logic
            """
        )
        ins_res = rt.dispatcher.last_scan_insertion_result
        self.assertEqual(ins_res.si_pipeline_flops_inserted, 1)
        top = rt.session.design.get_top_module()
        pipe_inst = next(inst for k, inst in top.instances.items() if k.startswith("ts_si_pipe_"))
        self.assertEqual(pipe_inst.cell_or_module, "GEN_DFF_N")
        ver = rt.eval("verify_scan_chains -simulate_shift")
        self.assertIn("passed=True", ver)
        self.assertIn("races=0", ver)


if __name__ == "__main__":
    unittest.main()
