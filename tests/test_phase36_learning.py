"""Phase 36 / Milestone M046 verification tests.

Verifies the Tessent Ch. 3 Static Learning & Implication / Blocked-Cone Analyzer
(``agent_mama/dft/learning.py``):
- Constant propagation from ``TIE0/1``, ``add_tied_signals``, and ``CT0/CT1``
  ``add_input_constraints`` / ``add_cell_constraints`` separating ``tied_signals``
  vs ``constrained_cones``.
- Equivalence and inverse-equivalence hashing (``EquivalenceClass``).
- Direct & contrapositive implications (``ImplicationEdge``) and reconvergent
  forbidden-value discovery (``AND(a, !a)``).
- Structural post-dominators and unobservable ``blocked_cones`` pre-classification
  prior to DRC & ATPG (``Milestone M046``).
- Tessent Shell Tcl commands & mode guardrails (``add_tied_signals`` in ``SETUP>``).
"""

from __future__ import annotations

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
    PinDirection,
    Port,
)
from agent_mama.dft import (
    LearningOptions,
    StaticLearningEngine,
    run_static_learning,
)
from agent_mama.errors import DrcViolationError, TessentModeError
from agent_mama.shell import TessentShellRuntime


class Phase36LearningTests(unittest.TestCase):
    """Verify Ch. 3 static circuit learning & M046 blocked-cone classification."""

    def test_constant_tied_and_ct0_ct1_constrained_propagation(self) -> None:
        fm = FlatModel(design_name="const_prop")
        g_t0 = fm.add_gate(GateType.TIE0, "t0")
        g_scan_mode = fm.add_gate(GateType.PI, "scan_mode", hier_pin="scan_mode")
        g_test_en = fm.add_gate(GateType.PI, "test_en", hier_pin="test_en")
        g_x = fm.add_gate(GateType.PI, "x", hier_pin="x")

        # Tied cone: g_tie_buf = BUF(scan_mode) -> tied to 0
        g_tie_buf = fm.add_gate(GateType.BUF, "u_tie_buf", fanins=(g_scan_mode,))
        g_tie_and = fm.add_gate(GateType.AND, "u_tie_and", fanins=(g_t0, g_x))

        # Constrained cone: g_con_or = OR(test_en=CT1, x) -> constant 1; g_con_inv = INV(g_con_or) -> 0
        g_con_or = fm.add_gate(GateType.OR, "u_con_or", fanins=(g_test_en, g_x))
        g_con_inv = fm.add_gate(GateType.INV, "u_con_inv", fanins=(g_con_or,))
        fm.add_gate(GateType.PO, "y_tie", fanins=(g_tie_and,))
        fm.add_gate(GateType.PO, "y_con", fanins=(g_con_inv,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        res = run_static_learning(
            fm,
            tied_signals={"scan_mode": "0"},
            input_constraints={"test_en": "CT1"},
        )
        self.assertEqual(res.tied_signals[g_scan_mode], "0")
        self.assertEqual(res.tied_signals[g_tie_buf], "0")
        self.assertEqual(res.tied_signals[g_tie_and], "0")
        self.assertIn(g_con_or, res.constrained_cones)
        self.assertIn(g_con_inv, res.constrained_cones)
        self.assertEqual(res.constant_gates[g_con_inv], "0")

        # Conflicting tie + constraint triggers DRC-010
        with self.assertRaises(DrcViolationError) as err_con:
            run_static_learning(
                fm,
                tied_signals={"scan_mode": "0"},
                input_constraints={"scan_mode": "CT1"},
            )
        self.assertEqual(err_con.exception.code, "DRC-010")

    def test_equivalence_implications_and_forbidden_values(self) -> None:
        fm = FlatModel(design_name="eq_imp_forbid")
        g_a = fm.add_gate(GateType.PI, "a")
        g_b = fm.add_gate(GateType.PI, "b")

        # Equivalence: g_inv = !a; g_dup = !a; g_buf = g_inv; g_dbl = !g_inv == a
        g_inv = fm.add_gate(GateType.INV, "u_inv", fanins=(g_a,))
        g_dup = fm.add_gate(GateType.INV, "u_dup", fanins=(g_a,))
        g_buf = fm.add_gate(GateType.BUF, "u_buf", fanins=(g_inv,))
        g_dbl = fm.add_gate(GateType.INV, "u_dbl", fanins=(g_inv,))

        # Reconvergent contradiction: AND(a, !a) can NEVER be 1 (1 is forbidden -> forced 0)
        g_reconv = fm.add_gate(GateType.AND, "u_reconv", fanins=(g_a, g_inv))

        # Direct & contrapositive implications on AND(a, b)
        g_ab = fm.add_gate(GateType.AND, "u_ab", fanins=(g_a, g_b))
        fm.add_gate(GateType.PO, "po_reconv", fanins=(g_reconv,))
        fm.add_gate(GateType.PO, "po_ab", fanins=(g_ab,))
        fm.add_gate(GateType.PO, "po_dup", fanins=(g_buf,))
        fm.add_gate(GateType.PO, "po_dbl", fanins=(g_dbl,))
        fm.add_gate(GateType.PO, "po_dup2", fanins=(g_dup,))
        fm.rebuild_fanouts()
        fm.compute_topo_order()

        res = run_static_learning(fm)

        # Equivalence class rooted at g_a includes inverted g_inv/g_dup/g_buf and non-inverted g_dbl
        a_class = next((eq for eq in res.equivalence_classes if eq.root_gate == g_a), None)
        self.assertIsNotNone(a_class)
        member_dict = dict(a_class.members)
        self.assertEqual(member_dict[g_inv], True)
        self.assertEqual(member_dict[g_dup], True)
        self.assertEqual(member_dict[g_buf], True)
        self.assertEqual(member_dict[g_dbl], False)

        # Reconvergent AND(a, !a) detected "1" as forbidden and forced constant "0"
        self.assertIn(g_reconv, res.forbidden_cones)
        self.assertIn("1", res.forbidden_values[g_reconv])
        self.assertEqual(res.constant_gates[g_reconv], "0")

        # Direct & contrapositive implications captured: g_ab=1 -> g_a=1 AND g_a=0 -> g_ab=0
        self.assertTrue(
            any(e.source_gate == g_ab and e.source_val == "1" and e.target_gate == g_a and e.target_val == "1" for e in res.implications)
        )
        self.assertTrue(
            any(e.source_gate == g_a and e.source_val == "0" and e.target_gate == g_ab and e.target_val == "0" and e.kind == "contrapositive" for e in res.implications)
        )

    def test_m046_dominators_and_blocked_cones(self) -> None:
        fm = FlatModel(design_name="blocked_dom")
        g_ctrl = fm.add_gate(GateType.PI, "ctrl_mode", hier_pin="ctrl_mode")
        g_live = fm.add_gate(GateType.PI, "d_live", hier_pin="d_live")
        g_dead0 = fm.add_gate(GateType.PI, "d_dead0", hier_pin="d_dead0")
        g_dead1 = fm.add_gate(GateType.PI, "d_dead1", hier_pin="d_dead1")
        g_tie0 = fm.add_gate(GateType.TIE0, "t0")

        # Branch 1 (blocked by MUX select fixed to 0): AND(d_dead0, d_dead1) -> g_dead_and -> MUX(ctrl_mode=0, d_live, g_dead_and)
        g_dead_and = fm.add_gate(GateType.AND, "u_dead_and", fanins=(g_dead0, g_dead1))
        g_mux = fm.add_gate(GateType.MUX, "u_mux", fanins=(g_ctrl, g_live, g_dead_and))
        g_po_y = fm.add_gate(GateType.PO, "y", fanins=(g_mux,))

        # Branch 2 (blocked by controlling 0 side input): INV(d_dead1) -> g_dead_inv -> AND(g_dead_inv, t0)
        g_dead_inv = fm.add_gate(GateType.INV, "u_dead_inv", fanins=(g_dead1,))
        g_mask_and = fm.add_gate(GateType.AND, "u_mask_and", fanins=(g_dead_inv, g_tie0))
        fm.add_gate(GateType.PO, "z", fanins=(g_mask_and,))

        fm.rebuild_fanouts()
        fm.compute_topo_order()

        res = run_static_learning(fm, input_constraints={"ctrl_mode": "CT0"})
        # d_dead1 only feeds blocked MUX d1 (via g_dead_and) and blocked AND(tie0) (via g_dead_inv) -> strictly blocked!
        self.assertIn(g_dead_and, res.blocked_cones)
        self.assertIn(g_dead_inv, res.blocked_cones)
        self.assertIn(g_dead1, res.blocked_cones)
        self.assertIn(g_dead0, res.blocked_cones)
        self.assertTrue(res.gate_info[g_dead_and].is_blocked)
        self.assertIsNotNone(res.gate_info[g_dead_and].blocked_reason)

        # Live path through d_live -> g_mux -> po_y is NOT blocked, and g_mux / g_po_y post-dominate g_live
        self.assertNotIn(g_live, res.blocked_cones)
        self.assertNotIn(g_mux, res.blocked_cones)
        self.assertIn(g_mux, res.dominators[g_live])
        self.assertIn(g_po_y, res.dominators[g_live])

    def test_tcl_static_learning_commands_and_mode_gating(self) -> None:
        ports = {
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "scan_mode": Port(name="scan_mode", direction=PinDirection.INPUT),
            "test_en": Port(name="test_en", direction=PinDirection.INPUT),
            "d": Port(name="d", direction=PinDirection.INPUT),
            "y": Port(name="y", direction=PinDirection.OUTPUT),
        }
        mod = ModuleDef(
            name="learn_top",
            abstraction=DesignAbstraction.GATE,
            ports=ports,
            nets={p: Net(name=p) for p in ports} | {"w0": Net(name="w0")},
            instances={
                "u_and": Instance(name="u_and", cell_or_module="AND2", connections={"A": (BitRef("scan_mode"),), "B": (BitRef("d"),), "Y": (BitRef("w0"),)}),
                "u_ff": Instance(name="u_ff", cell_or_module="DFF", connections={"CK": (BitRef("clk"),), "D": (BitRef("w0"),), "Q": (BitRef("y"),)}),
            },
        )
        design = DesignIR(top_module="learn_top", modules={"learn_top": mod})

        with TessentShellRuntime() as sh:
            sh.session.set_screen_display(False)
            sh.session.design = design
            sh.eval("set_context dft -scan")

            sh.eval("add_tied_signals scan_mode 0")
            sh.eval("add_input_constraints test_en -C1")
            sh.eval("add_cell_constraints u_and 0")
            self.assertIn("scan_mode: 0", sh.eval("report_tied_signals"))
            self.assertIn("test_en: CT1", sh.eval("report_input_constraints"))
            self.assertIn("u_and: 0", sh.eval("report_cell_constraints"))

            sh.eval("set_static_learning on -max_depth 12")
            self.assertIn("enabled=on", sh.eval("get_static_learning"))
            sh.eval("set_learn_report equivalence implications blocked_gates")

            sh.eval("create_flat_model")
            rep = sh.eval("report_learning")
            self.assertIn("Static Learning Summary", rep)
            self.assertIn("Blocked cones", rep)

            # add_tied_signals rejected in ANALYSIS>
            sh.eval("set_system_mode analysis")
            with self.assertRaises(TessentModeError):
                sh.eval("add_tied_signals d 1")

            sh.eval("delete_input_constraints test_en")
            self.assertEqual(sh.eval("report_input_constraints"), "")
            sh.eval("delete_cell_constraints")
            self.assertEqual(sh.eval("report_cell_constraints"), "")
            sh.eval("delete_tied_signals")
            self.assertEqual(sh.eval("report_tied_signals"), "")


if __name__ == "__main__":
    unittest.main()
