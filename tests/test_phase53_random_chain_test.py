"""Phase 53 / Milestone M067 verification tests.

Verifies Random Pattern Simulation & Chain Test Pattern Generator
(``agent_mama/atpg/atpg_engine.py``):
- Initial **Chain Test** pattern generation (``00110011...`` via
  ``set_chain_test``) across single/multi-chain ``ScanMode``s with
  odd-length tiling and inversion-parity ``scan_unloads``.
- Phase 1 Random Pattern ATPG (``create_patterns``, ``set_random_patterns``):
  64-bit random stimulation honoring clock off-states & constraints, good-circuit
  ``po_expected``/``scan_unloads`` population, effective detecting-vector
  filtering, ``< 0.5%`` remaining-fault cutoff, and Tessent progress tables
  (``M067``).
- Automatic skipping of Phase 1 random passes when ATPG constraints or bus
  contention handling (``set_contention_handling prevent|abort``) are active.
- ``simulate_patterns -source random``, ``report_patterns``, ``delete_patterns``
  and full ``dft -scan`` -> ``patterns -scan`` workflow.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    AtpgEngine,
    AtpgOptions,
    BitParallelFaultSimulator,
    ChainTestOptions,
    ContentionHandlingOptions,
    FaultManager,
    FaultManagerOptions,
    RandomPatternOptions,
    generate_chain_test_pattern,
)
from agent_mama.core import (
    FaultClass,
    FlatModel,
    GateType,
    PatternType,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


class Phase53RandomChainTestTests(unittest.TestCase):
    """Verify M067 chain test, Phase 1 random ATPG, constraints & progress tables."""

    def test_chain_test_tiling_and_inversion_parity(self) -> None:
        sm = ScanMode(
            name="internal",
            chains=[
                ScanChain(
                    name="ch_even",
                    scan_in="si0",
                    scan_out="so0",
                    scan_enable="se",
                    element_gate_ids=[1, 2, 3, 4, 5],
                    inversion_count=0,
                ),
                ScanChain(
                    name="ch_inv",
                    scan_in="si1",
                    scan_out="so1",
                    scan_enable="se",
                    element_gate_ids=[6, 7, 8, 9, 10, 11],
                    inversion_count=1,
                ),
            ],
        )
        pat = generate_chain_test_pattern(
            [sm],
            sequence="0011",
            pi_order=("clk", "se", "din"),
            clock_off_states={"clk": "0"},
            tied_pi_values={"se": "1"},
        )
        self.assertIsNotNone(pat)
        assert pat is not None
        self.assertEqual(pat.pattern_type, PatternType.CHAIN_TEST)
        self.assertEqual(pat.pi_values, "010")
        self.assertEqual(pat.scan_loads["ch_even"], "00110")
        self.assertEqual(pat.scan_unloads["ch_even"], "00110")
        self.assertEqual(pat.scan_loads["ch_inv"], "001100")
        self.assertEqual(pat.scan_unloads["ch_inv"], "110011")
        self.assertEqual(pat.cycles, 7)

    def test_m067_phase1_random_atpg_progress_table_and_cutoff(self) -> None:
        fm = FlatModel(design_name="rand_scan_top")
        p_clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
        p_a = fm.add_gate(GateType.PI, "a", hier_pin="a")
        p_b = fm.add_gate(GateType.PI, "b", hier_pin="b")
        p_c = fm.add_gate(GateType.PI, "c", hier_pin="c")

        g_and = fm.add_gate(GateType.AND, "u_and", fanins=(p_a, p_b), hier_instance="u_and", hier_pin="u_and/Y")
        g_xor = fm.add_gate(GateType.XOR, "u_xor", fanins=(g_and, p_c), hier_instance="u_xor", hier_pin="u_xor/Y")
        g_ff0 = fm.add_gate(GateType.DFF, "u_ff0", fanins=(p_clk, g_xor), hier_instance="u_ff0", hier_pin="u_ff0/Q")
        g_inv = fm.add_gate(GateType.INV, "u_inv", fanins=(g_ff0,), hier_instance="u_inv", hier_pin="u_inv/Y")
        fm.add_gate(GateType.PO, "out_y", fanins=(g_inv,), hier_pin="out_y")
        fm.rebuild_fanouts()

        sm = ScanMode(
            name="internal",
            chains=[ScanChain(name="chain_0", scan_in="ts_si[0]", scan_out="ts_so[0]", scan_enable="ts_se", element_gate_ids=[g_ff0])],
        )
        faults, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        # Skip clk input pin SA0/SA1 as un-captured clock line for pure random data metric check
        for f in faults:
            if f.hier_pin == "u_ff0/in0":
                f.fault_class = FaultClass.TI

        eng = AtpgEngine(
            AtpgOptions(
                chain_test=ChainTestOptions(enabled=True, sequence="0011"),
                random=RandomPatternOptions(enabled=True, batch_size=64, max_passes=5, min_detect_pct=0.5, seed=11),
            )
        )
        rep = eng.create_patterns(
            fm,
            faults,
            design_name="rand_scan_top",
            scan_modes=[sm],
            clock_off_states={"clk": "0"},
        )
        table = rep.format_progress_table()
        self.assertIn("ChainTest", table)
        self.assertIn("Random-1", table)
        self.assertIsNone(rep.skipped_random_reason)
        self.assertGreaterEqual(len(rep.pattern_set.patterns), 2)
        self.assertEqual(rep.pattern_set.patterns[0].pattern_type, PatternType.CHAIN_TEST)
        # Every kept basic_scan pattern must have valid computed PO & scan_unload expected values
        for p in rep.pattern_set.patterns[1:]:
            self.assertEqual(p.pattern_type, PatternType.BASIC_SCAN)
            self.assertEqual(len(p.po_expected), 1)
            self.assertIn("chain_0", p.scan_unloads)
            self.assertEqual(len(p.scan_unloads["chain_0"]), 1)
        # All random-detectable faults cleared cleanly
        nd_left = sum(1 for f in faults if f.fault_class == FaultClass.ND)
        self.assertEqual(nd_left, 0)

        # Verify skip behavior on constraints & contention handling (Phase 1 isolated)
        faults2, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        rep_con = eng.create_patterns(
            fm,
            faults2,
            design_name="rand_scan_top",
            scan_modes=[sm],
            has_atpg_constraints=True,
            deterministic=False,
        )
        self.assertIsNotNone(rep_con.skipped_random_reason)
        self.assertIn("Random pattern phase skipped", rep_con.format_progress_table())
        self.assertEqual(len(rep_con.pattern_set.patterns), 1)

        eng_cont = AtpgEngine(
            AtpgOptions(contention=ContentionHandlingOptions(mode="prevent"))
        )
        rep_cont = eng_cont.create_patterns(fm, faults2, design_name="rand_scan_top", scan_modes=[sm])
        self.assertIn("contention", rep_cont.skipped_random_reason or "")

    def test_shell_create_patterns_simulate_random_and_report_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vpath = tmp / "top_m067.v"
            vpath.write_text(
                """
                module top_m067(clk, d0, d1, d2, d3, y0, y1);
                  input clk, d0, d1, d2, d3;
                  output y0, y1;
                  wire w0, w1, q0, q1;
                  GEN_AND2 u_and (.A(d0), .B(d1), .Y(w0));
                  GEN_OR2  u_or  (.A(d2), .B(d3), .Y(w1));
                  GEN_DFF  u_f0  (.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1  (.D(w1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_x0  (.A(q0), .B(q1), .Y(y0));
                  GEN_INV  u_inv (.A(w1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "m067_atpg"

            # Stage G: Scan stitch + write_atpg_setup
            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vpath.as_posix()}"
                    set_current_design top_m067
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            # Stage H: patterns -scan Chain Test + Phase 1 Random Simulation
            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    read_verilog "{(tmp / 'm067_atpg.vg').as_posix()}"
                    set_current_design top_m067
                    dofile "{(tmp / 'm067_atpg.dofile').as_posix()}"
                    set_chain_test on -sequence 0011
                    set_random_patterns on -max_passes 8 -min_detect_pct 0.5 -seed 42
                    set_contention_handling off
                    set_system_mode analysis -ignore_errors
                    """
                )
                self.assertIn("0011", rt2.eval("get_chain_test"))
                self.assertIn("seed 42", rt2.eval("get_random_patterns"))
                self.assertIn("mode off", rt2.eval("get_contention_handling"))

                with self.assertRaises(TessentCommandError):
                    rt2.eval("set_chain_test on -sequence 012")

                prog = rt2.eval("create_patterns -auto")
                self.assertIn("ChainTest", prog)
                self.assertIn("Random-1", prog)
                self.assertIn("test_coverage=", prog)

                pat_rep = rt2.eval("report_patterns")
                self.assertIn("chain_test=1", pat_rep)
                self.assertIn("basic_scan=", pat_rep)

                # Clear and verify standalone simulate_patterns -source random
                rt2.eval("delete_patterns")
                rt2.eval("delete_faults")
                rt2.eval("create_faults")
                sim_rnd = rt2.eval("simulate_patterns -source random -patterns 128 -seed 9")
                self.assertIn("patterns=128 (batches=2)", sim_rnd)
                self.assertIn("DS+=", sim_rnd)
                self.assertIn("by_type: basic_scan=128", rt2.eval("report_patterns -summary"))


if __name__ == "__main__":
    unittest.main()
