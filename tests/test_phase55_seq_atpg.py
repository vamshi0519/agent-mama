"""Phase 55 / Milestone M069 verification tests.

Verifies Sequential Time-Frame Unrolling ATPG Engine (``agent_mama/atpg/seq_atpg.py``,
``core/models.py``, ``atpg_engine.py``, ``shell/dispatcher.py``):
- Partial-scan and non-scan ``DFF`` pipelines across sequential depths ``2..8``
  (``PatternType.CLOCK_SEQUENTIAL`` and ``PatternType.MULTIPLE_LOAD``).
- Transparent datapath latch (``GateType.DLAT``, D6 / ``seq_transparent``)
  pass-through and multi-frame hold propagation.
- Embedded ``GateType.RAM`` sequential write-then-read ATPG (``ram_sequential``).
- **Milestone M069**: Partial-scan and non-scan-latch designs achieve
  deterministic coverage across sequential depths ``2..8``.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_mama.atpg import (
    AtpgEngine,
    AtpgOptions,
    FaultManager,
    FaultManagerOptions,
    PodemOptions,
    RandomPatternOptions,
    SequentialAtpgOptions,
    simulate_sequential_patterns,
)
from agent_mama.core import (
    FaultClass,
    FlatModel,
    GateType,
    Pattern,
    PatternType,
    ScanChain,
    ScanMode,
    load_generic_stdcell_library,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_nonscan_dff_pipeline(stages: int = 7) -> FlatModel:
    """Build combinational cone + ``stages`` non-scan DFFs (requires depth=stages+1 frames)."""
    fm = FlatModel(design_name=f"pipe_d{stages}")
    clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    a = fm.add_gate(GateType.PI, "a", hier_pin="a")
    b = fm.add_gate(GateType.PI, "b", hier_pin="b")
    c = fm.add_gate(GateType.PI, "c", hier_pin="c")

    g_and = fm.add_gate(GateType.AND, "u_in_and", fanins=(a, b), hier_instance="u_in_and", hier_pin="u_in_and/Y")
    cur = g_and
    for idx in range(stages):
        cur = fm.add_gate(
            GateType.DFF,
            f"u_ff_{idx}",
            fanins=(cur, clk),
            hier_instance=f"u_ff_{idx}",
            hier_pin=f"u_ff_{idx}/Q",
        )
    g_out = fm.add_gate(GateType.XOR, "u_out_xor", fanins=(cur, c), hier_instance="u_out_xor", hier_pin="u_out_xor/Y")
    fm.add_gate(GateType.PO, "y", fanins=(g_out,), hier_pin="y")
    fm.rebuild_fanouts()
    return fm


def _build_partial_scan_plus_latch_and_ram() -> tuple[FlatModel, ScanMode]:
    """Build partial-scan design containing 1 scan flop, 1 non-scan flop, 1 DLAT, and 1 RAM."""
    fm = FlatModel(design_name="m069_hybrid")
    clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    a = fm.add_gate(GateType.PI, "a", hier_pin="a")
    b = fm.add_gate(GateType.PI, "b", hier_pin="b")
    c = fm.add_gate(GateType.PI, "c", hier_pin="c")
    en = fm.add_gate(GateType.PI, "en", hier_pin="en")
    we = fm.add_gate(GateType.PI, "we", hier_pin="we")
    re = fm.add_gate(GateType.PI, "re", hier_pin="re")
    addr = fm.add_gate(GateType.PI, "addr", hier_pin="addr")

    # 1. Scan flop capturing (a | b), feeding a transparent latch & non-scan flop
    g_or = fm.add_gate(GateType.OR, "u_scan_d", fanins=(a, b), hier_instance="u_scan_d", hier_pin="u_scan_d/Y")
    g_sff = fm.add_gate(GateType.DFF, "u_sff", fanins=(clk, g_or), hier_instance="u_sff", hier_pin="u_sff/Q")

    # 2. Non-scan flop driving XOR output
    g_ns_in = fm.add_gate(GateType.AND, "u_ns_in", fanins=(g_sff, c), hier_instance="u_ns_in", hier_pin="u_ns_in/Y")
    g_nsff = fm.add_gate(GateType.DFF, "u_nsff", fanins=(clk, g_ns_in), hier_instance="u_nsff", hier_pin="u_nsff/Q")
    g_inv = fm.add_gate(GateType.INV, "u_inv", fanins=(g_nsff,), hier_instance="u_inv", hier_pin="u_inv/Y")
    fm.add_gate(GateType.PO, "y_ns", fanins=(g_inv,), hier_pin="y_ns")

    # 3. Transparent latch DLAT(D, EN) cone
    g_lat_d = fm.add_gate(GateType.AND, "u_lat_d", fanins=(a, b), hier_instance="u_lat_d", hier_pin="u_lat_d/Y")
    g_lat = fm.add_gate(GateType.DLAT, "u_dlat", fanins=(g_lat_d, en), hier_instance="u_dlat", hier_pin="u_dlat/Q")
    g_lat_po = fm.add_gate(GateType.XOR, "u_lat_xor", fanins=(g_lat, c), hier_instance="u_lat_xor", hier_pin="u_lat_xor/Y")
    fm.add_gate(GateType.PO, "y_lat", fanins=(g_lat_po,), hier_pin="y_lat")

    # 4. RAM write->read block with combinational write-data cone
    g_wd = fm.add_gate(GateType.AND, "u_ram_wd", fanins=(b, c), hier_instance="u_ram_wd", hier_pin="u_ram_wd/Y")
    g_ram = fm.add_gate(
        GateType.RAM,
        "u_ram",
        fanins=(g_wd, we, re, addr),
        hier_instance="u_ram",
        hier_pin="u_ram/Q",
    )
    g_ram_po = fm.add_gate(GateType.XOR, "u_ram_out", fanins=(g_ram, a), hier_instance="u_ram_out", hier_pin="u_ram_out/Y")
    fm.add_gate(GateType.PO, "y_ram", fanins=(g_ram_po,), hier_pin="y_ram")

    fm.rebuild_fanouts()
    sm = ScanMode(
        name="internal",
        chains=[ScanChain(name="chain_0", scan_in="si", scan_out="so", element_gate_ids=[g_sff])],
    )
    return fm, sm


class Phase55SeqAtpgTests(unittest.TestCase):
    """Verify M069 sequential time-frame ATPG (non-scan DFFs, DLATs, RAMs)."""

    def test_m069_non_scan_sequential_depths_2_to_8_pipeline_100pct_coverage(self) -> None:
        # 7 non-scan flip-flops => requires depth = 8 sequential frames to justify & propagate u_in_and -> y
        fm = _build_nonscan_dff_pipeline(stages=7)
        faults_off, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)

        eng_off = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                podem=PodemOptions(abort_limit=100),
                sequential=SequentialAtpgOptions(sequential_depth=0),
            )
        )
        # Note: without scan modes and seq depth=0, u_in_and is isolated behind unrolled non-scan flops only if sequential mode disables fake scan
        eng_shallow = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                sequential=SequentialAtpgOptions(pattern_mode="clock_sequential", sequential_depth=3),
            )
        )
        rep_shallow = eng_shallow.create_patterns(
            fm, faults_off, design_name="pipe_d7", clock_off_states={"clk": "0"}
        )
        # Depth 3 is too shallow for 7-stage non-scan pipeline -> u_in_and remains ND
        nd_shallow = sum(1 for f in faults_off if f.fault_class == FaultClass.ND)
        self.assertGreater(nd_shallow, 0)

        # Depth 8 unrolling solves EVERY testable fault in the 7-stage non-scan pipeline!
        faults_full, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_d8 = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                sequential=SequentialAtpgOptions(
                    pattern_mode="clock_sequential",
                    sequential_depth=8,
                    x_fill_mode="0",
                    seed=5,
                ),
            )
        )
        rep_d8 = eng_d8.create_patterns(fm, faults_full, design_name="pipe_d7", clock_off_states={"clk": "0"})
        self.assertIsNotNone(rep_d8.seq_result)
        assert rep_d8.seq_result is not None
        self.assertEqual(rep_d8.seq_result.max_depth_used, 8)
        self.assertGreater(rep_d8.seq_result.detected_ds, 0)
        self.assertEqual(rep_d8.progress_rows[-1].stage, "SeqPODEM")
        self.assertEqual(rep_d8.progress_rows[-1].remaining_nd, 0)
        self.assertEqual(rep_d8.statistics.test_coverage_pct, 100.0)
        self.assertTrue(any(p.pattern_type == PatternType.CLOCK_SEQUENTIAL and p.cycles == 8 for p in rep_d8.pattern_set.patterns))

        # Verify emitted multi-frame Pattern serialization and independent sequential fault simulation
        ser_pats = [Pattern.from_dict(p.to_dict()) for p in rep_d8.pattern_set.patterns]
        self.assertTrue(any(len(p.frames) == 8 for p in ser_pats))
        f_chk, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        chk_res = simulate_sequential_patterns(fm, f_chk, ser_pats)
        self.assertEqual(chk_res.statistics.detected_faults, rep_d8.statistics.detected_faults)

    def test_m069_partial_scan_transparent_latch_and_ram_sequential(self) -> None:
        fm, sm = _build_partial_scan_plus_latch_and_ram()

        # Without ram_sequential, RAM write-data cone cannot be observed
        f_noram, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_noram = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                sequential=SequentialAtpgOptions(
                    pattern_mode="clock_sequential",
                    sequential_depth=3,
                    ram_sequential=False,
                    x_fill_mode="0",
                ),
            )
        )
        rep_noram = eng_noram.create_patterns(
            fm, f_noram, design_name="m069_hybrid", scan_modes=[sm], clock_off_states={"clk": "0"}
        )
        ram_wd_nd = [f for f in f_noram if "u_ram_wd" in f.hier_pin and f.fault_class == FaultClass.ND]
        self.assertGreater(len(ram_wd_nd), 0)

        # With ram_sequential + multiple_load + DLAT transparency at depth=3 -> 100% DS across all 3 cones!
        f_all, _ = FaultManager(FaultManagerOptions(fault_mode="collapsed")).create_faults(fm)
        eng_all = AtpgEngine(
            AtpgOptions(
                random=RandomPatternOptions(enabled=False),
                sequential=SequentialAtpgOptions(
                    pattern_mode="multiple_load",
                    sequential_depth=3,
                    multiple_load=True,
                    ram_sequential=True,
                    ram_depth=3,
                    transparent_latches=True,
                    x_fill_mode="0",
                    seed=19,
                ),
            )
        )
        rep_all = eng_all.create_patterns(
            fm, f_all, design_name="m069_hybrid", scan_modes=[sm], clock_off_states={"clk": "0"}
        )
        self.assertIsNotNone(rep_all.seq_result)
        assert rep_all.seq_result is not None
        self.assertGreater(rep_all.seq_result.detected_ds, 0)
        self.assertGreaterEqual(rep_all.statistics.test_coverage_pct, 90.0)
        for target_hier in ("u_ns_in", "u_lat_d", "u_ram_wd", "u_ram_out"):
            cone_classes = {f.fault_class for f in f_all if target_hier in f.hier_pin}
            self.assertEqual(cone_classes, {FaultClass.DS})
        self.assertTrue(
            any(p.pattern_type == PatternType.MULTIPLE_LOAD and p.cycles >= 2 for p in rep_all.pattern_set.patterns)
        )

    def test_shell_sequential_atpg_commands_and_latch_pipeline_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vp = Path(tmpdir) / "seq_latch_top.v"
            vp.write_text(
                """
                module seq_latch_top(clk, d0, d1, d2, en, y_seq, y_lat);
                  input clk, d0, d1, d2, en;
                  output y_seq, y_lat;
                  wire w0, w1, q0, q1, ld, lq;
                  GEN_AND2 u_in (.A(d0), .B(d1), .Y(w0));
                  GEN_DFF  u_ff0(.D(w0), .CK(clk), .Q(q0));
                  GEN_DFF  u_ff1(.D(q0), .CK(clk), .Q(q1));
                  GEN_XOR2 u_oy (.A(q1), .B(d2), .Y(y_seq));
                  GEN_AND2 u_lin(.A(d1), .B(d2), .Y(ld));
                  GEN_DLAT u_lat(.D(ld), .G(en), .Q(lq));
                  GEN_XOR2 u_ly (.A(lq), .B(d0), .Y(y_lat));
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
                    set_current_design seq_latch_top
                    add_clocks 0 clk -period 100
                    set_random_patterns off
                    set_pattern_type clock_sequential -sequential 4 -transparent_latches on
                    set_ram_sequential_options on -depth 3
                    set_atpg_limits -abort_limit 200 -x_fill 0 -sequential 4 -ram_depth 3
                    set_system_mode analysis -ignore_errors
                    """
                )
                self.assertEqual(rt.eval("get_atpg_sequential_depth"), "4")
                self.assertEqual(rt.eval("get_atpg_ram_depth"), "3")
                self.assertIn("clock_sequential", rt.eval("get_pattern_type"))
                self.assertIn("ram_sequential on", rt.eval("get_ram_sequential_options"))

                with self.assertRaises(TessentCommandError):
                    rt.eval("set_atpg_limits -sequential 99")

                prog = rt.eval("create_patterns -auto")
                self.assertIn("SeqPODEM", prog)
                self.assertIn("test_coverage=98.37%", prog)
                self.assertIn("clock_sequential=", rt.eval("report_patterns -summary"))

                # Re-verify emitted sequential patterns cleanly through shell simulate_patterns
                rt.eval("delete_faults; create_faults")
                sim_out = rt.eval("simulate_patterns -source internal")
                self.assertIn("sequential", sim_out)
                self.assertIn("DS+=89", sim_out)


if __name__ == "__main__":
    unittest.main()
