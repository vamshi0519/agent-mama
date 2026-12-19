"""Phase 54 / Milestone M068 verification tests.

Verifies Deterministic 5-Value PODEM / FAN ATPG Engine & Shell Commands
(``agent_mama/atpg/podem.py``, ``atpg_engine.py``, ``shell/dispatcher.py``):
- 5-value (``0/1/X/D/D'``) PODEM solver with SCOAP ``CC0/CC1/CO`` controllability/
  observability guidance, X-path reachability pruning, and FAN unique sensitization.
- Bounded backtracking & resource budgets (``set_abort_limit``, ``set_atpg_limits``)
  with ``UC`` (uncontrolled abort) vs ``UO`` (unobserved abort) classification.
- ``add_atpg_constraints`` / ``delete_atpg_constraints`` / ``report_atpg_constraints``
  distinguishing ATPG-untestable ``AU.*`` (unconstrained testable) vs ``RE``.
- Structural redundancy proof (``identify_redundant_faults`` -> ``FaultClass.RE``).
- **Milestone M068**: Deep XOR trees + wide comparators (16-bit equality comparator)
  reaching 100.00% deterministic test coverage where random patterns plateau.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    AtpgEngine,
    AtpgOptions,
    BitParallelFaultSimulator,
    FaultManager,
    FaultManagerOptions,
    PodemGenerator,
    PodemOptions,
    RandomPatternOptions,
    compute_scoap,
)
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    FlatModel,
    GateType,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_deep_xor_and_wide_comparator(bits: int = 12) -> FlatModel:
    """Build ``y = (x == target_const) | parity(x)`` with rare 1-of-4096 trigger."""
    fm = FlatModel(design_name="m068_cmp_xor")
    xs = [fm.add_gate(GateType.PI, f"x{i}", hier_pin=f"x{i}") for i in range(bits)]
    en = fm.add_gate(GateType.PI, "en", hier_pin="en")

    # Comparator comparing x == alternating pattern 1010...
    cmp_terms: list[int] = []
    for i, xgid in enumerate(xs):
        if i % 2 == 0:
            cmp_terms.append(xgid)
        else:
            inv = fm.add_gate(
                GateType.INV, f"u_inv_{i}", fanins=(xgid,), hier_instance=f"u_inv_{i}", hier_pin=f"u_inv_{i}/Y"
            )
            cmp_terms.append(inv)

    # Balanced AND tree for wide comparator
    layer = cmp_terms
    lvl = 0
    while len(layer) > 1:
        nxt: list[int] = []
        for idx in range(0, len(layer), 2):
            if idx + 1 < len(layer):
                g = fm.add_gate(
                    GateType.AND,
                    f"u_cmp_{lvl}_{idx // 2}",
                    fanins=(layer[idx], layer[idx + 1]),
                    hier_instance=f"u_cmp_{lvl}_{idx // 2}",
                    hier_pin=f"u_cmp_{lvl}_{idx // 2}/Y",
                )
                nxt.append(g)
            else:
                nxt.append(layer[idx])
        layer = nxt
        lvl += 1
    cmp_hit = layer[0]

    # Balanced XOR parity tree of first 8 inputs
    xor_layer = xs[:8]
    xlvl = 0
    while len(xor_layer) > 1:
        xnxt: list[int] = []
        for idx in range(0, len(xor_layer), 2):
            if idx + 1 < len(xor_layer):
                g = fm.add_gate(
                    GateType.XOR,
                    f"u_xor_{xlvl}_{idx // 2}",
                    fanins=(xor_layer[idx], xor_layer[idx + 1]),
                    hier_instance=f"u_xor_{xlvl}_{idx // 2}",
                    hier_pin=f"u_xor_{xlvl}_{idx // 2}/Y",
                )
                xnxt.append(g)
            else:
                xnxt.append(xor_layer[idx])
        xor_layer = xnxt
        xlvl += 1
    par = xor_layer[0]

    # Gated outputs prevent comparator hit from masking parity and expose comparator faults
    cmp_gated = fm.add_gate(
        GateType.AND, "u_cmp_en", fanins=(cmp_hit, en), hier_instance="u_cmp_en", hier_pin="u_cmp_en/Y"
    )
    fm.add_gate(GateType.PO, "y_cmp", fanins=(cmp_gated,), hier_pin="y_cmp")
    fm.add_gate(GateType.PO, "y_par", fanins=(par,), hier_pin="y_par")
    fm.rebuild_fanouts()
    return fm


def _build_reconvergent_redundant_flat() -> FlatModel:
    """Circuit with provable structural redundancy: ``w3 = (a & b) & (~a)`` === 0."""
    fm = FlatModel(design_name="reconv_red")
    a = fm.add_gate(GateType.PI, "a", hier_pin="a")
    b = fm.add_gate(GateType.PI, "b", hier_pin="b")
    c = fm.add_gate(GateType.PI, "c", hier_pin="c")

    u_and1 = fm.add_gate(GateType.AND, "u_and1", fanins=(a, b), hier_instance="u_and1", hier_pin="u_and1/Y")
    u_inv_a = fm.add_gate(GateType.INV, "u_inv_a", fanins=(a,), hier_instance="u_inv_a", hier_pin="u_inv_a/Y")
    u_red = fm.add_gate(
        GateType.AND, "u_red", fanins=(u_and1, u_inv_a), hier_instance="u_red", hier_pin="u_red/Y"
    )
    u_out = fm.add_gate(GateType.OR, "u_out", fanins=(u_red, c), hier_instance="u_out", hier_pin="u_out/Y")
    fm.add_gate(GateType.PO, "y", fanins=(u_out,), hier_pin="y")
    fm.rebuild_fanouts()
    return fm


class Phase54PodemAtpgTests(unittest.TestCase):
    """Verify M068 5-value PODEM / FAN solver, redundancy proof, and shell commands."""

    def test_m068_deep_xor_and_wide_comparator_100pct_deterministic_podem(self) -> None:
        fm = _build_deep_xor_and_wide_comparator(bits=12)
        scoap = compute_scoap(fm, obs_pos=fm.po_ids)
        self.assertGreater(len(scoap.cc0), 0)
        self.assertEqual(scoap.co[fm.po_ids[0]], 0)

        # Phase 1 Random only (2 passes x 32 patterns = 64 patterns): misses 1-in-4096 comparator hit
        f_rnd, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_rnd = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=True, batch_size=32, max_passes=2, seed=7),
                deterministic=False,
            )
        )
        rep_rnd = eng_rnd.create_patterns(fm, f_rnd, design_name="cmp12")
        nd_after_rnd = sum(f.equivalent_count for f in f_rnd if f.fault_class == FaultClass.ND)
        self.assertGreater(nd_after_rnd, 0)

        # Full Phase 1 + Phase 2 PODEM: resolves ALL remaining ND faults deterministically -> 100% DS!
        f_full, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_full = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=True, batch_size=32, max_passes=2, seed=7),
                podem=PodemOptions(abort_limit=200, x_fill_mode="0", seed=11),
                deterministic=True,
            )
        )
        rep_full = eng_full.create_patterns(fm, f_full, design_name="cmp12")
        self.assertIsNotNone(rep_full.podem_result)
        assert rep_full.podem_result is not None
        self.assertGreater(rep_full.podem_result.detected_ds, 0)
        self.assertEqual(rep_full.podem_result.aborted_uc, 0)
        self.assertEqual(rep_full.podem_result.aborted_uo, 0)
        self.assertIsNotNone(rep_full.statistics)
        assert rep_full.statistics is not None
        self.assertEqual(rep_full.progress_rows[-1].remaining_nd, 0)
        self.assertEqual(rep_full.statistics.test_coverage_pct, 100.0)
        self.assertIn("PODEM", rep_full.format_progress_table())

        # Re-simulate generated pattern set independently from fresh ND list to confirm bit-exact DS
        f_check, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        sim_chk = BitParallelFaultSimulator().simulate(fm, f_check, rep_full.pattern_set)
        self.assertEqual(sim_chk.remaining_nd, 0)
        self.assertEqual(sim_chk.statistics.test_coverage_pct, 100.0)

    def test_m068_reconvergent_redundancy_proves_re_and_shell_identify_redundant(self) -> None:
        fm = _build_reconvergent_redundant_flat()
        faults_uncol, _ = FaultManager(FaultManagerOptions(fault_mode="full")).create_faults(fm)
        eng = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                podem=PodemOptions(abort_limit=100, use_unique_sensitization=True),
                deterministic=True,
            )
        )
        rep = eng.create_patterns(fm, faults_uncol, design_name="reconv_red")
        self.assertIsNotNone(rep.podem_result)
        assert rep.podem_result is not None
        self.assertGreater(rep.podem_result.redundant_re, 0)
        self.assertEqual(rep.podem_result.aborted_uc, 0)
        self.assertEqual(rep.podem_result.aborted_uo, 0)
        re_pins = {f.hier_pin for f in faults_uncol if f.fault_class == FaultClass.RE}
        self.assertIn("u_red/Y", re_pins)
        self.assertEqual(rep.statistics.test_coverage_pct, 100.0)

        # Also verify shell flow: identify_redundant_faults -report
        with tempfile.TemporaryDirectory() as tmpdir:
            vp = Path(tmpdir) / "red.v"
            vp.write_text(
                """
                module red_top(a, b, c, y);
                  input a, b, c;
                  output y;
                  wire w1, na, r;
                  GEN_AND2 u1(.A(a), .B(b), .Y(w1));
                  GEN_INV  u2(.A(a), .Y(na));
                  GEN_AND2 u3(.A(w1), .B(na), .Y(r));
                  GEN_OR2  u4(.A(r), .B(c), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design red_top
                    set_system_mode analysis -ignore_errors
                    create_faults
                    """
                )
                id_out = rt.eval("identify_redundant_faults -report")
                self.assertIn("RE=", id_out)
                self.assertNotIn("RE=0", id_out)
                self.assertIn("AU=0", id_out)
                self.assertIn("u3/Y", id_out)

    def test_m068_atpg_constraints_classify_au_and_abort_limits_trigger_uc_uo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # 1) ATPG constraint blocks cone -> classified AU_PC, NOT RE; deleting recovers 100% DS
            vp_au = tmp / "au_test.v"
            vp_au.write_text(
                """
                module au_top(a, en, b, y);
                  input a, en, b;
                  output y;
                  wire w0;
                  GEN_AND2 u_and(.A(a), .B(en), .Y(w0));
                  GEN_OR2  u_or (.A(w0), .B(b), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp_au.as_posix()}"
                    set_current_design au_top
                    set_abort_limit 250
                    set_atpg_limits -patterns 500 -x_fill 0 -unique_sensitization on
                    set_system_mode analysis -ignore_errors
                    create_faults
                    add_atpg_constraints en -C0
                    """
                )
                self.assertEqual(rt.eval("get_abort_limit"), "250")
                self.assertIn("max_patterns 500", rt.eval("get_atpg_limits"))
                self.assertIn("en = 0", rt.eval("report_atpg_constraints"))

                prog = rt.eval("create_patterns -auto")
                self.assertIn("AU=", prog)
                self.assertIn("RE=0", prog)
                fclasses = {f.fault_class for f in rt.session.faults}
                self.assertIn(FaultClass.AU_PC, fclasses)
                self.assertNotIn(FaultClass.RE, fclasses)

                # Removing ATPG constraints & resetting faults yields 100% DS with zero AU/RE
                self.assertIn("deleted=1", rt.eval("delete_atpg_constraints en"))
                rt.eval("delete_faults; create_faults")
                prog2 = rt.eval("create_patterns -auto")
                self.assertIn("test_coverage=100.00%", prog2)
                self.assertNotIn(FaultClass.AU_PC, {f.fault_class for f in rt.session.faults})

            # 2) Tight abort_limit triggers BOTH UC (pre-excitation backtrack) and UO (post-excitation backtrack)
            vp_cmp = tmp / "ab_shell.v"
            vp_cmp.write_text(
                """
                module ab_top(x, a, b, p1, y, y_x, y_ab);
                  input x, a, b, p1;
                  output y, y_x, y_ab;
                  wire nx, ab, kor, b1, b2, b3, b4, tgt;
                  GEN_BUF  u_fx(.A(x), .Y(y_x));
                  GEN_INV  u_nx(.A(x), .Y(nx));
                  GEN_AND2 u_ab(.A(a), .B(b), .Y(ab));
                  GEN_BUF  u_fab(.A(ab), .Y(y_ab));
                  GEN_OR2  u_kor(.A(nx), .B(ab), .Y(kor));
                  GEN_BUF  u_b1(.A(kor), .Y(b1));
                  GEN_BUF  u_b2(.A(b1), .Y(b2));
                  GEN_BUF  u_b3(.A(b2), .Y(b3));
                  GEN_BUF  u_b4(.A(b3), .Y(b4));
                  GEN_AND2 u_tgt(.A(b4), .B(x), .Y(tgt));
                  GEN_AND2 u_obs1(.A(p1), .B(tgt), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            with TessentShellRuntime() as rt_ab:
                load_generic_stdcell_library(rt_ab.cell_registry)
                rt_ab.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{vp_cmp.as_posix()}"
                    set_current_design ab_top
                    set_fault_mode full
                    set_abort_limit 0
                    set_atpg_limits -x_fill 0
                    set_random_patterns off
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                rep_all = rt_ab.eval("report_aborted_faults -class ALL")
                self.assertIn("Aborted Faults Report", rep_all)
                self.assertIn("UC=", rep_all)
                self.assertIn("UO=", rep_all)
                ab_classes = {f.fault_class for f in rt_ab.session.faults}
                self.assertIn(FaultClass.UC, ab_classes)
                self.assertIn(FaultClass.UO, ab_classes)
                self.assertIn("UC=", rt_ab.eval("report_aborted_faults -class UC"))
                self.assertIn("UO=", rt_ab.eval("report_aborted_faults -class UO"))

                # Raising abort limit resolves previously aborted faults cleanly
                rt_ab.eval("set_abort_limit 50; delete_faults; create_faults")
                prog_res = rt_ab.eval("create_patterns -auto")
                self.assertIn("test_coverage=100.00%", prog_res)
                with self.assertRaises(TessentCommandError):
                    rt_ab.eval("set_abort_limit -1")

    def test_shell_end_to_end_dft_scan_to_patterns_podem_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "alu_scan.v"
            vp.write_text(
                """
                module alu_scan(clk, a0, a1, a2, a3, b0, b1, b2, b3, sel, y0, y1);
                  input clk, a0, a1, a2, a3, b0, b1, b2, b3, sel;
                  output y0, y1;
                  wire p0, p1, p2, n1, c0, c1, cmp, q0, q1, m;
                  GEN_XOR2 u_x0(.A(a0), .B(b0), .Y(p0));
                  GEN_XOR2 u_x1(.A(a1), .B(b1), .Y(p1));
                  GEN_XOR2 u_x2(.A(p0), .B(p1), .Y(p2));
                  GEN_INV  u_n1(.A(a2), .Y(n1));
                  GEN_AND2 u_a0(.A(n1), .B(b2), .Y(c0));
                  GEN_AND2 u_a1(.A(a3), .B(b3), .Y(c1));
                  GEN_AND2 u_cmp(.A(c0), .B(c1), .Y(cmp));
                  GEN_DFF  u_f0(.D(p2), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1(.D(cmp), .CK(clk), .Q(q1));
                  GEN_MUX2 u_mux(.A(q0), .B(q1), .S(sel), .Y(m));
                  GEN_BUF  u_ob(.A(m), .Y(y0));
                  GEN_XOR2 u_oy(.A(q0), .B(q1), .Y(y1));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "alu_atpg"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design alu_scan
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
                    read_verilog "{(tmp / 'alu_atpg.vg').as_posix()}"
                    set_current_design alu_scan
                    dofile "{(tmp / 'alu_atpg.dofile').as_posix()}"
                    set_chain_test on -sequence 0011
                    set_random_patterns on -batch_size 16 -max_passes 1 -seed 3
                    set_atpg_limits -abort_limit 200 -x_fill 0
                    set_system_mode analysis -ignore_errors
                    """
                )
                prog = rt2.eval("create_patterns -auto")
                self.assertIn("ChainTest", prog)
                self.assertIn("PODEM", prog)
                self.assertIn("test_coverage=100.00%", prog)
                ab_rep = rt2.eval("report_aborted_faults")
                self.assertIn("total_faults=0", ab_rep)
                self.assertIn("chain_test=1", rt2.eval("report_patterns -summary"))


if __name__ == "__main__":
    unittest.main()
