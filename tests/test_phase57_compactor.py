"""Phase 57 / Milestone M071 verification tests.

Verifies Pattern Fill, Compaction, Ordering, Low-Power Shift Toggle Reduction,
and N-Detect ATPG (``agent_mama/atpg/compactor.py``, ``atpg_engine.py``,
``shell/dispatcher.py``):
- **Static & Reverse-Order Compaction (``compress_patterns``):** Compatible
  ``X``-cube merging + reverse-order fault simulation significantly cuts final
  pattern count without losing a single detected ``DS`` fault (**Milestone M071**).
- **`set_atpg_fill` & `set_atpg_power_options`:** Supports ``Random``, ``X``,
  ``0``, ``1``, and low-power ``Adjacent`` repeat-bit X-fill reducing shift
  toggle rate cleanly.
- **`order_patterns` & `set_multiple_detection` (`N`-detect):** Orders vectors
  by effectiveness or shift power, and diversifies vectors to reach ``N >= 3``
  unique detections per fault.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    AtpgEngine,
    AtpgFillOptions,
    AtpgOptions,
    BitParallelFaultSimulator,
    CompactionOptions,
    FaultManager,
    FaultManagerOptions,
    MultipleDetectionOptions,
    MultipleDetectionRunner,
    PatternCompactor,
    PodemOptions,
    RandomPatternOptions,
    apply_atpg_fill,
    compute_shift_toggle_rate,
)
from agent_mama.core import (
    FaultClass,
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


def _build_parallel_cones_scan_circuit(lanes: int = 8) -> tuple[FlatModel, ScanMode]:
    """Build ``lanes`` independent 2-input combinational cones with X-preserving PODEM cubes
    (each cone leaves ``lanes - 1`` scan/PI bits as `'X'`, creating high cube-merge potential!).
    """
    fm = FlatModel(design_name="m071_cones")
    clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    pi_b = [fm.add_gate(GateType.PI, f"b{i}", hier_pin=f"b{i}") for i in range(lanes)]
    scan_ffs: list[int] = []
    for i in range(lanes):
        ai = fm.add_gate(GateType.PI, f"a{i}", hier_pin=f"a{i}")
        g = fm.add_gate(GateType.AND, f"u_and_{i}", fanins=(ai, pi_b[i]), hier_instance=f"u_and_{i}", hier_pin=f"u_and_{i}/Y")
        ff = fm.add_gate(GateType.DFF, f"u_ff_{i}", fanins=(clk, g), hier_instance=f"u_ff_{i}", hier_pin=f"u_ff_{i}/Q")
        scan_ffs.append(ff)
        g_out = fm.add_gate(GateType.XOR, f"u_xor_{i}", fanins=(ff, pi_b[i]), hier_instance=f"u_xor_{i}", hier_pin=f"u_xor_{i}/Y")
        fm.add_gate(GateType.PO, f"y{i}", fanins=(g_out,), hier_pin=f"y{i}")
    fm.rebuild_fanouts()
    sm = ScanMode(
        name="internal",
        chains=[ScanChain(name="chain_0", scan_in="si", scan_out="so", element_gate_ids=scan_ffs)],
    )
    return fm, sm


class Phase57CompactorTests(unittest.TestCase):
    """Verify M071 compaction, X-fill, low-power toggle reduction, ordering, and N-detect."""

    def test_m071_cube_merge_and_reverse_sim_compact_without_fault_loss(self) -> None:
        fm, sm = _build_parallel_cones_scan_circuit(lanes=8)
        faults, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)

        # Generate uncompacted X-preserving PODEM cubes (random disabled so per-cone X-cubes pile up)
        eng = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                podem=PodemOptions(abort_limit=200, x_fill_mode="X", collateral_batch_size=1),
                deterministic=True,
                compaction=CompactionOptions(compaction_mode="off"),
            )
        )
        rep = eng.create_patterns(fm, faults, design_name="m071_cones", scan_modes=[sm], clock_off_states={"clk": "0"})
        orig_non_chain = sum(1 for p in rep.pattern_set.patterns if p.pattern_type != PatternType.CHAIN_TEST)
        self.assertGreaterEqual(orig_non_chain, 8)
        self.assertEqual(rep.statistics.test_coverage_pct, 100.0)

        # Prepend 6 extra redundant padded copies to verify reverse-order pruning too
        padded = list(rep.pattern_set.patterns)
        next_id = len(padded)
        for dup in padded[1:7]:
            padded.append(
                Pattern(
                    pattern_id=next_id,
                    pattern_type=dup.pattern_type,
                    pi_values=dup.pi_values,
                    scan_loads=dict(dup.scan_loads),
                    cycles=dup.cycles,
                )
            )
            next_id += 1
        uncomp_pset = PatternSet(
            name=rep.pattern_set.name,
            fault_type=rep.pattern_set.fault_type,
            mode_name=rep.pattern_set.mode_name,
            pi_order=rep.pattern_set.pi_order,
            po_order=rep.pattern_set.po_order,
            chain_order=rep.pattern_set.chain_order,
            patterns=padded,
        )

        # Compact via PatternCompactor: must slash pattern count by >=50% with ZERO lost DS faults!
        comp = PatternCompactor(
            CompactionOptions(compaction_mode="static", reverse_sim=True, merge_effort="high", order_metric="effectiveness"),
            AtpgFillOptions(fill_mode="random", seed=12),
        )
        comp_res = comp.compact_patterns(fm, faults, uncomp_pset, scan_modes=[sm])
        self.assertLess(comp_res.compacted_count, comp_res.original_count // 2)
        self.assertGreaterEqual(comp_res.reduction_pct, 50.0)
        self.assertGreater(comp_res.merged_cubes, 0)
        self.assertEqual(comp_res.detected_after, comp_res.detected_before)
        self.assertEqual(comp_res.statistics.test_coverage_pct, 100.0)
        self.assertEqual(comp_res.pattern_set.patterns[0].pattern_type, PatternType.CHAIN_TEST)

        # Independent bit-parallel verification of the compacted set from fresh ND list (exact DS match)
        f_chk, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        sim_chk = BitParallelFaultSimulator().simulate(fm, f_chk, comp_res.pattern_set, scan_modes=[sm])
        self.assertEqual(sim_chk.newly_detected_ds, comp_res.detected_after)
        self.assertEqual(
            {f.fault_id for f in f_chk if f.fault_class == FaultClass.DS},
            {f.fault_id for f in faults if f.fault_class == FaultClass.DS},
        )

    def test_m071_fill_policies_adjacent_low_power_and_n_detect(self) -> None:
        raw_pat = Pattern(
            pattern_id=0,
            pattern_type=PatternType.BASIC_SCAN,
            pi_values="0XXXX1XXXX0X",
            scan_loads={"chain_0": "1XXXXXX0XXXXXX1XXX"},
        )
        f_x = apply_atpg_fill([raw_pat], AtpgFillOptions(fill_mode="X"))
        self.assertEqual(f_x[0].pi_values, "0XXXX1XXXX0X")

        f_0 = apply_atpg_fill([raw_pat], AtpgFillOptions(fill_mode="0"))
        self.assertNotIn("X", f_0[0].pi_values)
        self.assertEqual(f_0[0].pi_values, "000001000000")

        f_1 = apply_atpg_fill([raw_pat], AtpgFillOptions(fill_mode="1"))
        self.assertEqual(f_1[0].pi_values, "011111111101")

        f_rnd = apply_atpg_fill([raw_pat], AtpgFillOptions(fill_mode="random", seed=77))
        f_adj = apply_atpg_fill([raw_pat], AtpgFillOptions(fill_mode="adjacent", low_power=True))
        self.assertNotIn("X", f_adj[0].scan_loads["chain_0"])
        tog_rnd = compute_shift_toggle_rate(f_rnd)
        tog_adj = compute_shift_toggle_rate(f_adj)
        self.assertLess(tog_adj, tog_rnd)

        # N-detect (N=3) on 4-input parity-tree circuit where every fault has >=4 detecting vectors
        fm = FlatModel(design_name="ndet_top")
        p_a = fm.add_gate(GateType.PI, "a", hier_pin="a")
        p_b = fm.add_gate(GateType.PI, "b", hier_pin="b")
        p_c = fm.add_gate(GateType.PI, "c", hier_pin="c")
        p_d = fm.add_gate(GateType.PI, "d", hier_pin="d")
        g_x0 = fm.add_gate(GateType.XOR, "u_x0", fanins=(p_a, p_b), hier_instance="u_x0", hier_pin="u_x0/Y")
        g_x1 = fm.add_gate(GateType.XOR, "u_x1", fanins=(p_c, p_d), hier_instance="u_x1", hier_pin="u_x1/Y")
        g_xor = fm.add_gate(GateType.XOR, "u_xor", fanins=(g_x0, g_x1), hier_instance="u_xor", hier_pin="u_xor/Y")
        fm.add_gate(GateType.PO, "y", fanins=(g_xor,), hier_pin="y")
        fm.rebuild_fanouts()

        faults, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_n = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                podem=PodemOptions(x_fill_mode="random", seed=5),
                multi_detect=MultipleDetectionOptions(n_detect=3, n_detect_depth=4),
            )
        )
        rep_n = eng_n.create_patterns(fm, faults, design_name="ndet_top")
        self.assertIsNotNone(rep_n.n_detect_result)
        assert rep_n.n_detect_result is not None
        self.assertGreater(rep_n.n_detect_result.patterns_added, 0)
        self.assertEqual(rep_n.n_detect_result.satisfaction_pct, 100.0)
        # Re-verify unique count via MultipleDetectionRunner.count_detections
        runner = MultipleDetectionRunner(MultipleDetectionOptions(n_detect=3))
        cnts = runner.count_detections(fm, faults, rep_n.pattern_set.patterns)
        self.assertTrue(all(v >= 3 for v in cnts.values()))

    def test_shell_compaction_fill_power_ordering_and_n_detect_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vp = Path(tmpdir) / "m071_top.v"
            vp.write_text(
                """
                module m071_top(clk, a0, a1, a2, a3, b0, b1, b2, b3, y0, y1, y2, y3);
                  input clk, a0, a1, a2, a3, b0, b1, b2, b3;
                  output y0, y1, y2, y3;
                  wire w0, w1, w2, w3, q0, q1, q2, q3;
                  GEN_AND2 u_g0(.A(a0), .B(b0), .Y(w0));
                  GEN_AND2 u_g1(.A(a1), .B(b1), .Y(w1));
                  GEN_OR2  u_g2(.A(a2), .B(b2), .Y(w2));
                  GEN_OR2  u_g3(.A(a3), .B(b3), .Y(w3));
                  GEN_DFF  u_f0(.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1(.D(w1), .CK(clk), .Q(q1));
                  GEN_DFF  u_f2(.D(w2), .CK(clk), .Q(q2));
                  GEN_DFF  u_f3(.D(w3), .CK(clk), .Q(q3));
                  GEN_XOR2 u_x0(.A(q0), .B(b0), .Y(y0));
                  GEN_XOR2 u_x1(.A(q1), .B(b1), .Y(y1));
                  GEN_XOR2 u_x2(.A(q2), .B(b2), .Y(y2));
                  GEN_XOR2 u_x3(.A(q3), .B(b3), .Y(y3));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = Path(tmpdir) / "m071_atpg"
            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design m071_top
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    read_verilog "{(Path(tmpdir) / 'm071_atpg.vg').as_posix()}"
                    set_current_design m071_top
                    dofile "{(Path(tmpdir) / 'm071_atpg.dofile').as_posix()}"
                    set_random_patterns off
                    set_atpg_fill X -seed 11
                    set_multiple_detection 1 -depth 2
                    set_system_mode analysis -ignore_errors
                    """
                )
                self.assertEqual(rt2.eval("get_atpg_x_fill_seed"), "11")
                self.assertEqual(rt2.eval("get_atpg_n_detect_depth"), "2")
                self.assertEqual(rt2.eval("get_atpg_compaction_mode"), "auto")
                self.assertEqual(rt2.eval("get_atpg_dynamic_compaction"), "on")
                self.assertEqual(rt2.eval("get_atpg_static_compaction"), "on")
                self.assertEqual(rt2.eval("get_atpg_reverse_sim"), "on")
                self.assertEqual(rt2.eval("get_atpg_pattern_order_metric"), "effectiveness")
                self.assertEqual(rt2.eval("get_atpg_merge_effort"), "medium")

                with self.assertRaises(TessentCommandError):
                    rt2.eval("set_atpg_fill invalid_policy")

                prog = rt2.eval("create_patterns -auto")
                self.assertIn("test_coverage=100.00%", prog)
                before_cnt = len(rt2.session.pattern_set.patterns)

                rt2.eval("set_atpg_power_options -low_power on -max_toggle 40")
                self.assertIn("low_power True", rt2.eval("get_atpg_power_options"))

                comp_msg = rt2.eval("compress_patterns -effort high -reverse_sim on")
                self.assertIn("compress_patterns:", comp_msg)
                self.assertIn("test_coverage=100.00%", comp_msg)
                after_cnt = len(rt2.session.pattern_set.patterns)
                self.assertLess(after_cnt, before_cnt)

                ord_msg = rt2.eval("order_patterns -metric power")
                self.assertIn("metric=power", ord_msg)
                self.assertEqual(rt2.eval("get_atpg_pattern_order_metric"), "power")

                # Re-verify compacted & reordered patterns through fresh fault simulation + redundancy proof
                rt2.eval("delete_faults; create_faults")
                sim_out = rt2.eval("simulate_patterns -source internal")
                self.assertIn("DS+=222", sim_out)
                rt2.eval("identify_redundant_faults")
                self.assertIn("100.00%", rt2.eval("report_fault_classes"))

                # Verify N-detect shell path
                rt2.eval("set_system_mode setup -force; set_multiple_detection 2; set_system_mode analysis -ignore_errors")
                self.assertIn("n_detect 2", rt2.eval("get_multiple_detection"))
                rt2.eval("delete_faults; create_faults")
                prog_n2 = rt2.eval("create_patterns -auto")
                self.assertIn("Multiple Detection (N=2):", prog_n2)


if __name__ == "__main__":
    unittest.main()
