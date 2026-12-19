"""Phase 51 / Milestone M065 verification tests.

Verifies Fault List Generator, Equivalence Collapsing & ``add_nofaults``
(``agent_mama/atpg/fault_manager.py``):
- Full pin-site enumeration (``stuck`` SA0/SA1, ``transition`` STR/STF,
  ``toggle`` TOGGLE, ``iddq`` IDDQ) on ``FlatModel`` + ``DesignIR``.
- Structural fault equivalence collapsing (``set_fault_mode {full | collapsed}``)
  across primitives (``AND2`` 6->4, ``NAND2`` 6->4, ``OR2`` 6->4, ``NOR2`` 6->4,
  ``INV`` 4->2, ``BUF`` 4->2, ``XOR2`` 6->6) and multi-level chains with exact
  weight conservation ``sum(equivalent_count) == full_count`` (``M065``).
- ``add_nofaults``, ``delete_nofaults``, ``report_nofaults`` (pin, instance,
  module, ``-stuck 0|1``) and deterministic ``set_fault_sampling``.
- Static untestable fault pre-classification (``TI``, ``BL``, ``UU``) from
  Phase 36 static learning & topology.
- External ``.faults`` / ``.faults.gz`` round-trip I/O (``write_faults``,
  ``read_faults [-retain_code]``, ``compare_fault_lists``), ``set_fault_status``,
  ``report_fault_classes``, and ``get_faults`` collections.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    FaultManager,
    FaultManagerOptions,
    FaultSamplingOptions,
    compare_fault_lists,
    read_faults_file,
    write_faults_file,
)
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatModel,
    GateType,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError, TessentContextError, TessentModeError
from agent_mama.shell import TessentShellRuntime


def _build_single_gate_flat(gtype: GateType, num_inputs: int = 2) -> FlatModel:
    fm = FlatModel(design_name=f"single_{gtype.value.lower()}")
    pis = [fm.add_gate(GateType.PI, f"in_{i}", hier_pin=f"in_{i}") for i in range(num_inputs)]
    gt = fm.add_gate(
        gtype,
        "u_gate",
        fanins=tuple(pis),
        hier_instance="u_gate",
        hier_pin="u_gate/Y",
        cell_name=f"GEN_{gtype.value}",
    )
    fm.add_gate(GateType.PO, "out_y", fanins=(gt,), hier_pin="out_y")
    fm.rebuild_fanouts()
    return fm


class Phase51FaultManagerTests(unittest.TestCase):
    """Verify M065 fault generation, collapsing theory, exclusions & I/O."""

    def test_m065_structural_fault_collapsing_theory_all_primitives(self) -> None:
        expected = [
            (GateType.INV, 1, 4, 2),
            (GateType.BUF, 1, 4, 2),
            (GateType.AND, 2, 6, 4),
            (GateType.NAND, 2, 6, 4),
            (GateType.OR, 2, 6, 4),
            (GateType.NOR, 2, 6, 4),
            (GateType.XOR, 2, 6, 6),
        ]
        for gtype, nin, exp_full, exp_coll in expected:
            with self.subTest(gate=gtype.value):
                fm = _build_single_gate_flat(gtype, num_inputs=nin)
                mgr_full = FaultManager(FaultManagerOptions(fault_type="stuck", fault_mode="full"))
                faults_full, rep_full = mgr_full.create_faults(fm)
                self.assertEqual(len(faults_full), exp_full)
                self.assertEqual(rep_full.total_weighted_faults, exp_full)

                mgr_col = FaultManager(FaultManagerOptions(fault_type="stuck", fault_mode="collapsed"))
                faults_col, rep_col = mgr_col.create_faults(fm)
                self.assertEqual(len(faults_col), exp_coll)
                self.assertEqual(sum(f.equivalent_count for f in faults_col), exp_full)
                self.assertEqual(rep_col.uncollapsed_total, exp_full)
                self.assertEqual(rep_col.total_weighted_faults, exp_full)

        # Multi-level fanout-free chain (INV -> AND2):
        # full = 4 (INV) + 6 (AND2) = 10; collapsed merges INV + wire + AND0 => 4 equivalence classes
        fm_chain = FlatModel(design_name="inv_and")
        p0 = fm_chain.add_gate(GateType.PI, "a", hier_pin="a")
        p1 = fm_chain.add_gate(GateType.PI, "b", hier_pin="b")
        g_inv = fm_chain.add_gate(GateType.INV, "u_inv", fanins=(p0,), hier_instance="u_inv", hier_pin="u_inv/Y")
        g_and = fm_chain.add_gate(GateType.AND, "u_and", fanins=(g_inv, p1), hier_instance="u_and", hier_pin="u_and/Y")
        fm_chain.add_gate(GateType.PO, "y", fanins=(g_and,), hier_pin="y")
        fm_chain.rebuild_fanouts()

        faults_chain_col, rep_chain = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm_chain)
        self.assertEqual(rep_chain.uncollapsed_total, 10)
        self.assertEqual(len(faults_chain_col), 4)
        self.assertEqual(sum(f.equivalent_count for f in faults_chain_col), 10)

        # Multi-fanout stem MUST keep stem fault + independent branch faults (PI stem with 2 fanouts)
        fm_stem = FlatModel(design_name="fanout_stem")
        pa = fm_stem.add_gate(GateType.PI, "stem_in", hier_pin="stem_in")
        g_b1 = fm_stem.add_gate(GateType.BUF, "u_b1", fanins=(pa,), hier_instance="u_b1", hier_pin="u_b1/Y")
        g_b2 = fm_stem.add_gate(GateType.INV, "u_b2", fanins=(pa,), hier_instance="u_b2", hier_pin="u_b2/Y")
        fm_stem.add_gate(GateType.PO, "o1", fanins=(g_b1,), hier_pin="o1")
        fm_stem.add_gate(GateType.PO, "o2", fanins=(g_b2,), hier_pin="o2")
        fm_stem.rebuild_fanouts()

        stem_col, rep_stem = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm_stem)
        self.assertTrue(any(f.hier_pin == "stem_in" for f in stem_col))
        self.assertEqual(sum(f.equivalent_count for f in stem_col), rep_stem.uncollapsed_total)

    def test_fault_models_transition_toggle_iddq_and_sampling(self) -> None:
        fm = _build_single_gate_flat(GateType.AND, num_inputs=2)

        # Transition STR / STF
        tr_full, _ = FaultManager(FaultManagerOptions(fault_type="transition", fault_mode="full")).create_faults(fm)
        self.assertEqual(len(tr_full), 6)
        self.assertEqual({f.fault_type for f in tr_full}, {FaultType.STR, FaultType.STF})

        tr_col, _ = FaultManager(FaultManagerOptions(fault_type="transition", fault_mode="collapsed")).create_faults(fm)
        self.assertEqual(len(tr_col), 4)
        self.assertEqual(sum(f.equivalent_count for f in tr_col), 6)

        # Toggle & IDDQ
        tog, _ = FaultManager(FaultManagerOptions(fault_type="toggle", fault_mode="full")).create_faults(fm)
        self.assertEqual(len(tog), 3)
        self.assertTrue(all(f.fault_type == FaultType.TOGGLE for f in tog))

        iddq, _ = FaultManager(FaultManagerOptions(fault_type="iddq", fault_mode="full")).create_faults(fm)
        self.assertEqual(len(iddq), 3)
        self.assertTrue(all(f.fault_type == FaultType.IDDQ for f in iddq))

        # Deterministic sampling
        s_opts = FaultManagerOptions(
            fault_type="stuck",
            fault_mode="full",
            sampling=FaultSamplingOptions(percentage=50.0, seed=7),
        )
        samp1, rep1 = FaultManager(s_opts).create_faults(fm)
        samp2, _ = FaultManager(s_opts).create_faults(fm)
        self.assertEqual(len(samp1), 3)
        self.assertEqual(rep1.sampled_out, 3)
        self.assertEqual([f.hier_pin for f in samp1], [f.hier_pin for f in samp2])

    def test_static_untestable_preclassification_ti_bl_uu(self) -> None:
        fm = FlatModel(design_name="untest_top")
        g_pi = fm.add_gate(GateType.PI, "din", hier_pin="din")
        g_t0 = fm.add_gate(GateType.TIE0, "u_tie0", hier_instance="u_tie0", hier_pin="u_tie0/Y")
        g_and = fm.add_gate(GateType.AND, "u_blk", fanins=(g_pi, g_t0), hier_instance="u_blk", hier_pin="u_blk/Y")
        g_dead = fm.add_gate(GateType.INV, "u_dead", fanins=(g_pi,), hier_instance="u_dead", hier_pin="u_dead/Y")
        fm.add_gate(GateType.PO, "dout", fanins=(g_and,), hier_pin="dout")
        fm.rebuild_fanouts()

        faults, rep = FaultManager(FaultManagerOptions(fault_mode="full")).create_faults(
            fm,
            tied_gate_values={g_t0: "0", g_and: "0"},
            blocked_gate_ids={g_and},
        )
        by_pin = {(f.hier_pin, f.fault_type): f.fault_class for f in faults}
        # Tied-to-0 cannot excite SA0 -> TI; SA1 at u_blk output in blocked cone -> BL; u_dead unreachable -> UU
        self.assertEqual(by_pin[("u_tie0/Y", FaultType.SA0)], FaultClass.TI)
        self.assertEqual(by_pin[("u_blk/Y", FaultType.SA0)], FaultClass.TI)
        self.assertEqual(by_pin[("u_blk/Y", FaultType.SA1)], FaultClass.BL)
        self.assertEqual(by_pin[("u_dead/Y", FaultType.SA0)], FaultClass.UU)
        self.assertEqual(by_pin[("u_dead/Y", FaultType.SA1)], FaultClass.UU)
        self.assertIn("TI", rep.preclassified_counts)
        self.assertIn("UU", rep.preclassified_counts)

        # Standalone file round-trip + diff
        with tempfile.TemporaryDirectory() as tmpdir:
            p_plain = Path(tmpdir) / "test.faults"
            p_gz = Path(tmpdir) / "test.faults.gz"
            write_faults_file(p_plain, faults, design_name="untest_top")
            write_faults_file(p_gz, faults, design_name="untest_top")
            r_plain = read_faults_file(p_plain, flat_model=fm)
            r_gz = read_faults_file(p_gz, flat_model=fm)
            self.assertEqual(len(r_plain), len(faults))
            self.assertEqual(len(r_gz), len(faults))
            diff = compare_fault_lists(faults, r_gz)
            self.assertEqual(diff.identical_count, len(faults))
            self.assertEqual(len(diff.added) + len(diff.removed) + len(diff.class_changed), 0)

    def test_m065_shell_commands_nofaults_learning_io_and_collections(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vpath = tmp / "dut_fault.v"
            vpath.write_text(
                """
                module sub_blk(a, b, y);
                  input a, b;
                  output y;
                  GEN_AND2 u_a (.A(a), .B(b), .Y(y));
                endmodule

                module dut_fault(clk, d0, d1, mask_en, out_y);
                  input clk, d0, d1, mask_en;
                  output out_y;
                  wire w_sub, w_and, w_tie, w_dead;
                  sub_blk  u_sub  (.a(d0), .b(d1), .y(w_sub));
                  GEN_AND2 u_gate (.A(w_sub), .B(mask_en), .Y(w_and));
                  GEN_TIE0 u_c0   (.Y(w_tie));
                  GEN_AND2 u_ti   (.A(w_and), .B(w_tie), .Y(out_y));
                  GEN_INV  u_un   (.A(d0), .Y(w_dead));
                endmodule
                """,
                encoding="utf-8",
            )
            fpath = tmp / "saved.faults"
            fpath_gz = tmp / "saved.faults.gz"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)

                # Context guardrail: fault commands require patterns / patterns -scan
                with self.assertRaises(TessentContextError):
                    rt.eval("set_fault_type stuck")

                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vpath.as_posix()}"
                    set_current_design dut_fault
                    set_fault_type stuck
                    set_fault_mode full
                    add_nofaults u_sub -stuck 0
                    """
                )
                self.assertEqual(rt.eval("get_fault_type"), "stuck")
                self.assertEqual(rt.eval("get_fault_mode"), "full")
                self.assertIn("u_sub -stuck 0", rt.eval("report_nofaults"))

                # report_faults in SETUP> must raise MODE-001
                with self.assertRaises(TessentModeError):
                    rt.eval("report_faults")

                rt.eval("set_system_mode analysis -ignore_errors")
                full_summary = rt.eval("create_faults")
                self.assertIn("stuck/full", full_summary)
                self.assertIn("nofault_excluded=", full_summary)

                # Static learning pre-classified TI (u_c0/Y = 0 -> u_ti out tied 0) & UU (u_un unused)
                fclasses = rt.eval("report_fault_classes")
                self.assertIn("TI", fclasses)
                self.assertIn("UU", fclasses)

                # Compare collapsed weight vs full sites (using clean full without nofaults)
                rt.eval("delete_nofaults -all")
                rt.eval("create_faults")
                uncollapsed_n = len(rt.session.faults)
                rt.eval("set_fault_mode collapsed")
                rt.eval("create_faults")
                collapsed_n = len(rt.session.faults)
                self.assertLess(collapsed_n, uncollapsed_n)
                self.assertEqual(sum(f.equivalent_count for f in rt.session.faults), uncollapsed_n)

                # Collections & manual fault status update
                col_ti = rt.eval("get_faults -filter {fault_class == TI}")
                self.assertGreater(int(rt.eval(f"sizeof_collection {col_ti}")), 0)
                rt.eval("set_fault_status u_sub/u_a/A -class RE")
                self.assertIn("RE", rt.eval("report_faults -class RE"))

                # External .faults & .faults.gz round-trip + retain_code vs reset
                rt.eval(f'write_faults "{fpath.as_posix()}" -replace')
                rt.eval(f'write_faults "{fpath_gz.as_posix()}" -replace')
                diff_same = rt.eval(f'compare_fault_lists "{fpath.as_posix()}"')
                self.assertIn(f"identical={collapsed_n}", diff_same)

                # Without -retain_code, statuses reset to ND; with -retain_code they are kept
                rt.eval(f'read_faults "{fpath_gz.as_posix()}" -replace')
                self.assertEqual(
                    int(rt.eval(f"sizeof_collection [get_faults -filter {{fault_class == ND}}]")),
                    collapsed_n,
                )
                rt.eval(f'read_faults "{fpath.as_posix()}" -replace -retain_code')
                self.assertGreater(
                    int(rt.eval(f"sizeof_collection [get_faults -filter {{fault_class == RE}}]")),
                    0,
                )
                self.assertIn("deleted=", rt.eval("delete_faults"))

                # Invalid inputs cleanly rejected
                with self.assertRaises(TessentCommandError):
                    rt.eval("set_fault_sampling -percentage 0")

                # Verify FaultStatistics integrates cleanly with equivalent_count
                rt.eval("create_faults")
                stats = FaultStatistics.from_faults(rt.session.faults)
                self.assertEqual(stats.total_faults, uncollapsed_n)


if __name__ == "__main__":
    unittest.main()
