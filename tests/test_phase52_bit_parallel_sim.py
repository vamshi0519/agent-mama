"""Phase 52 / Milestone M066 verification tests.

Verifies 64-Bit Bit-Parallel Combinational & Scan Fault Simulator
(``agent_mama/atpg/bit_parallel_sim.py``):
- 4-value (``0/1/X/Z``) 64-bit ``Word4(v, x, z)`` gate algebra across all
  primitives (``AND``, ``OR``, ``NAND``, ``NOR``, ``XOR``, ``XNOR``, ``INV``,
  ``BUF``, ``MUX``, ``TSD``, ``BUS``, ``ZHOLD``, ``TIE0/1/X``).
- Multi-batch (150+ patterns across 3 x 64-bit passes) event-driven selective-trace
  fault simulation with parallel fault dropping (``DS``), input & output pin
  injection, and scan-chain capture observation.
- ``posdet`` tracking (``PT`` / ``PU``) and ``set_possible_credit`` (0%/50%/100%).
- **Milestone M066**: 100% bit-exact agreement between 64-bit bit-parallel
  simulation and brute-force single-pattern scalar reference simulation.
"""

from __future__ import annotations

import itertools
import random
import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    BitParallelFaultSimulator,
    FaultManager,
    FaultManagerOptions,
    FaultSimOptions,
    eval_gate_scalar,
    eval_gate_word4,
    pack_lane_chars,
    simulate_reference_scalar,
    unpack_word,
)
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    FlatModel,
    GateType,
    Pattern,
    PatternSet,
    PatternType,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_reconvergent_scan_tri_flat() -> tuple[FlatModel, ScanMode]:
    """Multi-level reconvergent + MUX + scan capture + tri-state BUS circuit."""
    fm = FlatModel(design_name="m066_top")
    p_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    p_a = fm.add_gate(GateType.PI, "a", hier_pin="a")
    p_b = fm.add_gate(GateType.PI, "b", hier_pin="b")
    p_c = fm.add_gate(GateType.PI, "c", hier_pin="c")
    p_sel = fm.add_gate(GateType.PI, "sel", hier_pin="sel")
    p_oe0 = fm.add_gate(GateType.PI, "oe0", hier_pin="oe0")
    p_oe1 = fm.add_gate(GateType.PI, "oe1", hier_pin="oe1")

    g_inv_a = fm.add_gate(GateType.INV, "u_inv", fanins=(p_a,), hier_instance="u_inv", hier_pin="u_inv/Y")
    g_and = fm.add_gate(GateType.AND, "u_and", fanins=(g_inv_a, p_b), hier_instance="u_and", hier_pin="u_and/Y")
    g_or = fm.add_gate(GateType.OR, "u_or", fanins=(p_a, p_c), hier_instance="u_or", hier_pin="u_or/Y")
    g_xor = fm.add_gate(GateType.XOR, "u_xor", fanins=(g_and, g_or), hier_instance="u_xor", hier_pin="u_xor/Y")
    g_mux = fm.add_gate(GateType.MUX, "u_mux", fanins=(p_sel, g_xor, p_c), hier_instance="u_mux", hier_pin="u_mux/Y")

    # Scan DFF capturing u_mux; Q feeds tri-state & NOR downstream cone
    g_ff0 = fm.add_gate(GateType.DFF, "u_ff0", fanins=(p_clk, g_mux), hier_instance="u_ff0", hier_pin="u_ff0/Q")
    g_nand = fm.add_gate(GateType.NAND, "u_nand", fanins=(g_ff0, p_b), hier_instance="u_nand", hier_pin="u_nand/Y")
    g_tsd0 = fm.add_gate(GateType.TSD, "u_tsd0", fanins=(g_xor, p_oe0), hier_instance="u_tsd0", hier_pin="u_tsd0/Y")
    g_tsd1 = fm.add_gate(GateType.TSD, "u_tsd1", fanins=(g_nand, p_oe1), hier_instance="u_tsd1", hier_pin="u_tsd1/Y")
    g_bus = fm.add_gate(GateType.BUS, "u_bus", fanins=(g_tsd0, g_tsd1), hier_instance="u_bus", hier_pin="u_bus/Y")

    fm.add_gate(GateType.PO, "out_comb", fanins=(g_xor,), hier_pin="out_comb")
    fm.add_gate(GateType.PO, "out_bus", fanins=(g_bus,), hier_pin="out_bus")
    fm.rebuild_fanouts()

    sm = ScanMode(
        name="internal",
        chains=[ScanChain(name="chain_0", scan_in="si", scan_out="so", element_gate_ids=[g_ff0])],
    )
    return fm, sm


class Phase52BitParallelSimTests(unittest.TestCase):
    """Verify M066 64-bit 4-value bit-parallel fault simulation."""

    def test_word4_primitive_truth_tables_match_scalar_4value(self) -> None:
        vals4 = ("0", "1", "X", "Z")
        combos_2 = list(itertools.product(vals4, vals4))  # 16 combinations
        combos_3 = list(itertools.product(vals4, vals4, vals4))  # 64 combinations!

        # Binary gates across all 16 pairs packed into 16 lanes
        mask16 = (1 << len(combos_2)) - 1
        wa = pack_lane_chars([c[0] for c in combos_2])
        wb = pack_lane_chars([c[1] for c in combos_2])
        for gt in (GateType.AND, GateType.NAND, GateType.OR, GateType.NOR, GateType.XOR, GateType.XNOR, GateType.TSD, GateType.BUS):
            with self.subTest(gate=gt.value):
                got_str = unpack_word(eval_gate_word4(gt, (wa, wb), mask16), len(combos_2))
                exp_str = "".join(eval_gate_scalar(gt, c) for c in combos_2)
                self.assertEqual(got_str, exp_str)

        # Unary gates across ("0","1","X","Z")
        w4 = pack_lane_chars(vals4)
        for gt in (GateType.INV, GateType.BUF, GateType.PO, GateType.ZHOLD):
            got_str = unpack_word(eval_gate_word4(gt, (w4,), 0xF), 4)
            exp_str = "".join(eval_gate_scalar(gt, (c,)) for c in vals4)
            self.assertEqual(got_str, exp_str)

        # 3-input MUX across ALL 64 (sel, d0, d1) combinations in ONE 64-bit integer word!
        mask64 = (1 << 64) - 1
        ws = pack_lane_chars([c[0] for c in combos_3])
        w0 = pack_lane_chars([c[1] for c in combos_3])
        w1 = pack_lane_chars([c[2] for c in combos_3])
        mux_got = unpack_word(eval_gate_word4(GateType.MUX, (ws, w0, w1), mask64), 64)
        mux_exp = "".join(eval_gate_scalar(GateType.MUX, c) for c in combos_3)
        self.assertEqual(mux_got, mux_exp)

    def test_m066_bit_parallel_64_batch_matches_scalar_reference_100pct(self) -> None:
        fm, sm = _build_reconvergent_scan_tri_flat()
        rng = random.Random(2026)
        alphabet = ("0", "1", "X", "Z")
        weights = (0.45, 0.45, 0.06, 0.04)

        # 150 patterns => 3 parallel batches (64 + 64 + 22 lanes)
        patterns: list[Pattern] = []
        for pid in range(150):
            pi_vals = "0" + "".join(rng.choices(alphabet, weights=weights, k=6))
            dff_val = rng.choice(("0", "1", "X"))
            patterns.append(
                Pattern(
                    pattern_id=pid,
                    pattern_type=PatternType.BASIC_SCAN,
                    pi_values=pi_vals,
                    scan_loads={"chain_0": dff_val},
                )
            )
        pset = PatternSet(
            name="m066_rand150",
            pi_order=("clk", "a", "b", "c", "sel", "oe0", "oe1"),
            chain_order=("chain_0",),
            patterns=patterns,
        )

        for fmode in ("full", "collapsed"):
            with self.subTest(fault_mode=fmode):
                faults_bp, _ = FaultManager(FaultManagerOptions(fault_type="stuck", fault_mode=fmode)).create_faults(fm)
                faults_ref = [f for f in faults_bp]

                ref_out = simulate_reference_scalar(fm, faults_ref, pset, scan_modes=[sm])
                bp_res = BitParallelFaultSimulator(FaultSimOptions(possible_credit=0.5)).simulate(
                    fm, faults_bp, pset, scan_modes=[sm]
                )
                bp_out = [(f.fault_id, f.fault_class, f.detected_pattern_id) for f in faults_bp]

                self.assertEqual(bp_res.patterns_simulated, 150)
                self.assertEqual(bp_res.batches_run, 3)
                self.assertEqual(bp_out, ref_out)
                self.assertGreater(bp_res.newly_detected_ds, 0)

    def test_posdet_tracking_and_possible_credit_math(self) -> None:
        # Circuit where faulty behavior produces X when fault is excited without full sensitization:
        # MUX(sel=X, d0=g_a, d1=TIE1): good = '1' when g_a=1, fault g_a SA0 -> d0=0 vs d1=1 under sel=X => MUX='X' (posdet!)
        fm = FlatModel(design_name="posdet_mux")
        p_sel = fm.add_gate(GateType.PI, "sel", hier_pin="sel")
        p_a = fm.add_gate(GateType.PI, "a", hier_pin="a")
        g_t1 = fm.add_gate(GateType.TIE1, "u_t1", hier_instance="u_t1", hier_pin="u_t1/Y")
        g_buf = fm.add_gate(GateType.BUF, "u_buf", fanins=(p_a,), hier_instance="u_buf", hier_pin="u_buf/Y")
        g_mux = fm.add_gate(GateType.MUX, "u_mux", fanins=(p_sel, g_buf, g_t1), hier_instance="u_mux", hier_pin="u_mux/Y")
        fm.add_gate(GateType.PO, "y", fanins=(g_mux,), hier_pin="y")
        fm.rebuild_fanouts()

        faults, _ = FaultManager(FaultManagerOptions(fault_mode="full")).create_faults(fm)
        # Apply sel=X, a=1 => good u_mux=1; u_buf/Y SA0 turns d0=0 under sel=X => faulty u_mux=X => PT!
        pats = [Pattern(pattern_id=0, pi_values="X1"), Pattern(pattern_id=1, pi_values="X1")]

        res_pt = BitParallelFaultSimulator(FaultSimOptions(possible_credit=0.5, posdet_min_count=2)).simulate(
            fm, faults, pats, pi_order=("sel", "a")
        )
        u_buf_sa0 = next(f for f in faults if f.hier_pin == "u_buf/Y" and f.fault_type.value == "SA0")
        self.assertEqual(u_buf_sa0.fault_class, FaultClass.PT)
        self.assertGreaterEqual(res_pt.possible_detected_pt, 1)

        # Threshold posdet_min_count=5 -> remains PU after 2 hits
        faults_pu, _ = FaultManager(FaultManagerOptions(fault_mode="full")).create_faults(fm)
        res_pu = BitParallelFaultSimulator(FaultSimOptions(possible_credit=0.5, posdet_min_count=5)).simulate(
            fm, faults_pu, pats, pi_order=("sel", "a")
        )
        u_buf_pu = next(f for f in faults_pu if f.hier_pin == "u_buf/Y" and f.fault_type.value == "SA0")
        self.assertEqual(u_buf_pu.fault_class, FaultClass.PU)
        self.assertGreaterEqual(res_pu.possible_untested_pu, 1)

        # Verify possible_credit impact (0%, 50%, 100%) on FaultStatistics
        st_50 = FaultStatistics.from_faults(faults, possible_credit=0.5)
        st_100 = FaultStatistics.from_faults(faults, possible_credit=1.0)
        self.assertEqual(st_100.possible_detected_credit, 2.0 * st_50.possible_detected_credit)
        self.assertGreater(st_100.test_coverage_pct, st_50.test_coverage_pct)

    def test_shell_possible_credit_and_simulate_patterns_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vpath = Path(tmpdir) / "comb.v"
            vpath.write_text(
                """
                module comb(a, b, y);
                  input a, b;
                  output y;
                  GEN_AND2 u_and (.A(a), .B(b), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vpath.as_posix()}"
                    set_current_design comb
                    set_possible_credit 50
                    """
                )
                self.assertEqual(rt.eval("get_possible_credit"), "50.0%")
                with self.assertRaises(TessentCommandError):
                    rt.eval("set_possible_credit 120")

                rt.eval("set_system_mode analysis -ignore_errors")
                rt.eval("create_faults")

                # Load exhaustive 4 patterns covering 100% of AND2 collapsed SA0/SA1 faults
                rt.session.pattern_set = PatternSet(
                    name="exhaustive_and2",
                    pi_order=("a", "b"),
                    patterns=[
                        Pattern(pattern_id=0, pi_values="11"),
                        Pattern(pattern_id=1, pi_values="01"),
                        Pattern(pattern_id=2, pi_values="10"),
                        Pattern(pattern_id=3, pi_values="00"),
                    ],
                )
                sim_out = rt.eval("simulate_patterns -source internal")
                self.assertIn("DS+=14", sim_out)
                self.assertIn("ND=0", sim_out)
                self.assertIn("test_coverage=100.00%", sim_out)
                frep = rt.eval("report_fault_classes")
                self.assertIn("DS    : 14", frep)
                self.assertIn("test_coverage=100.00%", frep)


if __name__ == "__main__":
    unittest.main()
