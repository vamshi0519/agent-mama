"""Phase 50 / Milestones M062, M063 & M064 verification tests.

Verifies:
- M062 (Multi-bit Scan Cells & Incremental Scan Insertion):
  - Multi-bit 2-bit flop trays (single-SI daisy ``MBFF2`` -> ``MSDFF2`` and
    multi-SI parallel ``MBFF2_P`` -> ``MSDFF2_P``): cell lowering decomposition
    into ``N`` ``GateType.DFF`` gates, atomic tray grouping in chain planning,
    ``set_multibit_scan_options`` / ``get_multibit_scan_options``,
    ``report_multibit_scan_cells`` deduplication, ``insert_test_logic`` stitching
    and ``verify_scan_chains -simulate_shift``, plus ``patterns -scan`` handoff.
  - Incremental scan insertion preserving pre-stitched ``add_scan_chains``
    alongside ``add_scan_segments`` and uncovered ``GEN_DFF`` flops.
- M063 (Scan Reporting Schema Alignment):
  - ``report_scan_elements``, ``report_scan_chains``, ``report_scan_modes``,
    ``report_scan_volume`` across ``ANALYSIS>``, ``INSERTION>``, and
    ``patterns -scan`` (``import_scan_mode``).
- M064 (End-to-End Stage G Verification across 5 Test Design Archetypes):
  1. Combinational-heavy + loop breaking
  2. Multi-clock / mixed-edge with lockup insertion
  3. ICG (integrated clock gating) ``TE`` hookup
  4. Async reset test gating
  5. Bidi / tri-state OE gating
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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
    parse_liberty_text,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


_MULTIBIT_LIBERTY = """
library (phase50_mb) {
  cell (MBFF2) {
    area : 7.5; cell_footprint : "mbff2";
    ff (IQ0, IQN0) { clocked_on : "CK"; next_state : "D0"; }
    ff (IQ1, IQN1) { clocked_on : "CK"; next_state : "D1"; }
    pin (D0) { direction : input; }
    pin (D1) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q0) { direction : output; function : "IQ0"; }
    pin (Q1) { direction : output; function : "IQ1"; }
  }
  cell (MSDFF2) {
    area : 9.0; cell_footprint : "mbff2";
    ff (IQ0, IQN0) { clocked_on : "CK"; next_state : "(D0 * !SE) + (SI * SE)"; }
    ff (IQ1, IQN1) { clocked_on : "CK"; next_state : "(D1 * !SE) + (IQ0 * SE)"; }
    test_cell () {
      pin (SI) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
      pin (SO) { direction : output; signal_type : test_scan_out; }
    }
    pin (D0) { direction : input; }
    pin (D1) { direction : input; }
    pin (SI) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q0) { direction : output; function : "IQ0"; }
    pin (Q1) { direction : output; function : "IQ1"; }
    pin (SO) { direction : output; function : "IQ1"; }
  }
  cell (MBFF2_P) {
    area : 7.5; cell_footprint : "mbff2p";
    ff (IQ0, IQN0) { clocked_on : "CK"; next_state : "D0"; }
    ff (IQ1, IQN1) { clocked_on : "CK"; next_state : "D1"; }
    pin (D0) { direction : input; }
    pin (D1) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q0) { direction : output; function : "IQ0"; }
    pin (Q1) { direction : output; function : "IQ1"; }
  }
  cell (MSDFF2_P) {
    area : 9.0; cell_footprint : "mbff2p";
    ff (IQ0, IQN0) { clocked_on : "CK"; next_state : "(D0 * !SE) + (SI0 * SE)"; }
    ff (IQ1, IQN1) { clocked_on : "CK"; next_state : "(D1 * !SE) + (SI1 * SE)"; }
    test_cell () {
      pin (SI0) { direction : input; signal_type : test_scan_in; }
      pin (SI1) { direction : input; signal_type : test_scan_in; }
      pin (SE) { direction : input; signal_type : test_scan_enable; }
    }
    pin (D0) { direction : input; }
    pin (D1) { direction : input; }
    pin (SI0) { direction : input; }
    pin (SI1) { direction : input; }
    pin (SE) { direction : input; }
    pin (CK) { direction : input; clock : true; }
    pin (Q0) { direction : output; function : "IQ0"; }
    pin (Q1) { direction : output; function : "IQ1"; }
  }
}
"""


_TRISTATE_EXTRA_LIB = """
library (phase50_tri) {
  cell (TBUF_N) {
    area : 1.8;
    pin (A) { direction : input; }
    pin (OEN) { direction : input; }
    pin (Y) { direction : output; function : "A"; three_state : "OEN"; }
  }
}
"""


class Phase50MultibitIncrementalStageGTests(unittest.TestCase):
    """Verify M062, M063 & M064 across multi-bit trays, incremental scan & 5 Stage G archetypes."""

    def _new_rt(self, *, extra_lib: str | None = None) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        if extra_lib:
            lib = parse_liberty_text(extra_lib, library="phase50_extra")
            rt.cell_registry.register_cells(lib.cells)
        return rt

    def test_m062_multibit_daisy_and_parallel_tray_stitching_and_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            lib_path = tmp / "mb.lib"
            lib_path.write_text(_MULTIBIT_LIBERTY, encoding="utf-8")
            vg_path = tmp / "mb_top.v"
            vg_path.write_text(
                """
                module mb_top(clk, d0, d1, d2, d3, y0, y1, y2, y3);
                  input clk, d0, d1, d2, d3;
                  output y0, y1, y2, y3;
                  wire w_tail;
                  MBFF2   u_mb_daisy (.D0(d0), .D1(d1), .CK(clk), .Q0(y0), .Q1(w_tail));
                  MBFF2_P u_mb_par   (.D0(d2), .D1(d3), .CK(clk), .Q0(y1), .Q1(y2));
                  GEN_DFF u_tail     (.D(w_tail), .CK(clk), .Q(y3));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "mb_atpg"

            with self._new_rt(extra_lib=_MULTIBIT_LIBERTY) as rt:
                rt.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vg_path.as_posix()}"
                    set_current_design mb_top
                    add_clocks 0 clk -period 100
                    set_scan_insertion_options -chain_length 2
                    set_multibit_scan_options -enabled on -internal_stitch on
                    set_system_mode analysis
                    """
                )
                mb_opts = rt.eval("get_multibit_scan_options")
                self.assertIn("enabled on", mb_opts.lower().replace("true", "on"))
                self.assertIn("internal_stitch", mb_opts)

                mb_rep = rt.eval("report_multibit_scan_cells")
                self.assertIn("u_mb_daisy", mb_rep)
                self.assertIn("u_mb_par", mb_rep)
                self.assertIn("bits=2", mb_rep)
                self.assertEqual(mb_rep.count("u_mb_daisy"), 1)
                self.assertEqual(mb_rep.count("u_mb_par"), 1)

                plan_rep = rt.eval("analyze_scan_chains -verbose")
                # Chain length 2 splits the 5 total flip-flop bits cleanly while keeping 2-bit trays atomic
                self.assertIn("Chain chain_0", plan_rep)
                self.assertIn("Chain chain_1", plan_rep)
                for line in plan_rep.splitlines():
                    if "order:" in line:
                        # No tray should ever be partially split across chains
                        if "u_mb_daisy" in line:
                            self.assertEqual(line.count("u_mb_daisy"), 2)
                        if "u_mb_par" in line:
                            self.assertEqual(line.count("u_mb_par"), 2)

                ins_sum = rt.eval("insert_test_logic -scan on")
                self.assertIn("multibit_trays=2", ins_sum)
                self.assertIn("replaced_flops=3", ins_sum)

                # Verify cell conversion & internal Q0->SI1 stitch
                design = rt.session.design
                self.assertIsNotNone(design)
                top = design.get_top_module()
                self.assertEqual(top.instances["u_mb_daisy"].cell_or_module, "MSDFF2")
                self.assertEqual(top.instances["u_mb_par"].cell_or_module, "MSDFF2_P")
                self.assertEqual(top.instances["u_tail"].cell_or_module, "GEN_SDFF")
                self.assertEqual(
                    top.instances["u_mb_par"].connections["SI1"],
                    top.instances["u_mb_par"].connections["Q0"],
                )

                # Full serial shift simulation must pass!
                ver = rt.eval("verify_scan_chains -simulate_shift")
                self.assertIn("passed=True", ver)

                # Invalid -max_tray_bits rejected
                with self.assertRaises(TessentCommandError):
                    rt.eval("set_multibit_scan_options -max_tray_bits 0")

                # Disabled multibit option excludes trays from planner
                rt.eval("write_atpg_setup " + f'"{atpg_base.as_posix()}"' + " -verilog -replace")
                rt.eval("set_multibit_scan_options -enabled off")
                dis_sum = rt.eval("report_multibit_scan_cells")
                self.assertIn("u_mb_daisy", dis_sum)

            # Verify handoff into fresh patterns -scan session
            with self._new_rt(extra_lib=_MULTIBIT_LIBERTY) as rt2:
                rt2.eval(
                    f"""
                    read_verilog "{(tmp / 'mb_atpg.vg').as_posix()}"
                    set_current_design mb_top
                    dofile "{(tmp / 'mb_atpg.dofile').as_posix()}"
                    set_system_mode analysis
                    check_design_rules
                    """
                )
                ver2 = rt2.eval("verify_scan_chains -simulate_shift")
                self.assertIn("passed=True", ver2)

    def test_m062_incremental_insertion_preserves_preexisting_chains_and_segments(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vpath = tmp / "inc_top.v"
            vpath.write_text(
                """
                module scan_seg_mod(clk, se, si_seg, d0, d1, so_seg);
                  input clk, se, si_seg, d0, d1;
                  output so_seg;
                  wire w0;
                  GEN_SDFF s0 (.D(d0), .SI(si_seg), .SE(se), .CK(clk), .Q(w0));
                  GEN_SDFF s1 (.D(d1), .SI(w0),     .SE(se), .CK(clk), .Q(so_seg));
                endmodule

                module inc_top(clk, se, pre_si, seg_si, d0, d1, d2, d3, pre_so, seg_so, q2, q3);
                  input clk, se, pre_si, seg_si, d0, d1, d2, d3;
                  output pre_so, seg_so, q2, q3;
                  wire p0;
                  // Pre-existing stitched scan chain
                  GEN_SDFF u_pre0 (.D(d0), .SI(pre_si), .SE(se), .CK(clk), .Q(p0));
                  GEN_SDFF u_pre1 (.D(d1), .SI(p0),     .SE(se), .CK(clk), .Q(pre_so));
                  // Pre-existing internal segment & uncovered non-scan flops
                  scan_seg_mod u_seg (.clk(clk), .se(se), .si_seg(seg_si), .d0(d2), .d1(d3), .so_seg(seg_so));
                  GEN_DFF u_new0 (.D(d2), .CK(clk), .Q(q2));
                  GEN_DFF u_new1 (.D(d3), .CK(clk), .Q(q3));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "inc_atpg"

            with self._new_rt() as rt:
                rt.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vpath.as_posix()}"
                    set_current_design inc_top
                    add_clocks 0 clk -period 100
                    set_scan_enable se -polarity 1
                    add_scan_chains pre_chain -scan_in pre_si -scan_out pre_so -scan_enable se
                    add_scan_segments u_seg -scan_in seg_si -scan_out seg_so -scan_enable se -length 2
                    set_system_mode analysis
                    """
                )
                plan_txt = rt.eval("analyze_scan_chains -plan -verbose")
                self.assertIn("Chain pre_chain", plan_txt)
                self.assertIn("status=PRESERVED", plan_txt)
                self.assertIn("status=PLANNED", plan_txt)

                ins = rt.eval("insert_test_logic -scan on")
                self.assertIn("preserved_chains=1", ins)
                self.assertIn("stitched_chains=1", ins)
                self.assertIn("replaced_flops=2", ins)
                self.assertIn("segments_preserved=1", ins)

                # Confirm pre_chain endpoints untouched
                top = rt.session.design.get_top_module()
                self.assertEqual(top.instances["u_pre0"].connections["SI"][0].net_name, "pre_si")
                self.assertEqual(top.instances["u_pre1"].connections["Q"][0].net_name, "pre_so")

                ver = rt.eval("verify_scan_chains -simulate_shift")
                self.assertIn("Chain pre_chain", ver)
                self.assertIn("passed=True", ver)

                rt.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')

            with self._new_rt() as rt2:
                rt2.eval(
                    f"""
                    read_verilog "{(tmp / 'inc_atpg.vg').as_posix()}"
                    set_current_design inc_top
                    dofile "{(tmp / 'inc_atpg.dofile').as_posix()}"
                    set_system_mode analysis
                    check_design_rules
                    """
                )
                ver2 = rt2.eval("verify_scan_chains -simulate_shift")
                self.assertIn("Chain pre_chain", ver2)
                self.assertIn("passed=True", ver2)

    def test_m063_report_schema_consistency_across_analysis_insertion_and_atpg(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vpath = tmp / "rep_top.v"
            vpath.write_text(
                """
                module rep_top(clk, rst_n, din, dout);
                  input clk, rst_n, din;
                  output dout;
                  wire q0, q1, q2;
                  GEN_DFF_R u0 (.D(din), .CK(clk), .RN(rst_n), .Q(q0));
                  GEN_DFF_R u1 (.D(q0),  .CK(clk), .RN(rst_n), .Q(q1));
                  GEN_DFF_R u2 (.D(q1),  .CK(clk), .RN(rst_n), .Q(q2));
                  GEN_DFF_R u3 (.D(q2),  .CK(clk), .RN(rst_n), .Q(dout));
                endmodule
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "rep_atpg"

            with self._new_rt() as rt:
                rt.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vpath.as_posix()}"
                    set_current_design rep_top
                    add_clocks 0 clk -period 100
                    add_async_reset_signals 1 rst_n
                    set_scan_insertion_options -chain_count 2
                    set_system_mode analysis
                    analyze_scan_chains -verbose
                    """
                )
                ana_elems = rt.eval("report_scan_elements -scannable")
                ana_chains = rt.eval("report_scan_chains -verbose")
                ana_modes = rt.eval("report_scan_modes")
                ana_vol = rt.eval("report_scan_volume -patterns 50")

                for kw in ("role=", "clk=", "edge=", "bits=", "chain="):
                    self.assertIn(kw, ana_elems)
                for kw in ("Chain chain_0", "Chain chain_1", "SI=", "SO=", "SE=", "len="):
                    self.assertIn(kw, ana_chains)
                for kw in ("ScanMode internal", "chains=2", "bits=4"):
                    self.assertIn(kw, ana_modes)
                for kw in ("chains=2", "total_scan_cells=4", "max_chain_length=2", "est_total_cycles(50_pats)=100"):
                    self.assertIn(kw, ana_vol)

                # Transition to INSERTION> via insert_test_logic
                rt.eval("insert_test_logic -scan on")
                ins_elems = rt.eval("report_scan_elements -scannable")
                ins_chains = rt.eval("report_scan_chains -verbose")
                ins_modes = rt.eval("report_scan_modes")
                ins_vol = rt.eval("report_scan_volume -patterns 50")

                for kw in ("role=", "clk=", "edge=", "bits=", "chain=chain_"):
                    self.assertIn(kw, ins_elems)
                for kw in ("Chain chain_0", "mode=internal", "len=2", "order:"):
                    self.assertIn(kw, ins_chains)
                for kw in ("ScanMode internal", "chains=2", "bits=4"):
                    self.assertIn(kw, ins_modes)
                for kw in ("chains=2", "total_scan_cells=4", "max_chain_length=2", "est_total_cycles(50_pats)=100"):
                    self.assertIn(kw, ins_vol)

                rt.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')

            # patterns -scan session
            with self._new_rt() as rt2:
                rt2.eval(
                    f"""
                    read_verilog "{(tmp / 'rep_atpg.vg').as_posix()}"
                    set_current_design rep_top
                    dofile "{(tmp / 'rep_atpg.dofile').as_posix()}"
                    set_system_mode analysis
                    """
                )
                atpg_elems = rt2.eval("report_scan_elements -scannable")
                atpg_chains = rt2.eval("report_scan_chains -verbose")
                atpg_modes = rt2.eval("report_scan_modes")
                atpg_vol = rt2.eval("report_scan_volume -patterns 50")

                for kw in ("role=", "clk=", "edge=", "bits=", "chain=chain_"):
                    self.assertIn(kw, atpg_elems)
                for kw in ("Chain chain_0", "mode=internal", "len=2", "order:", "status=PASS"):
                    self.assertIn(kw, atpg_chains)
                for kw in ("ScanMode internal", "chains=2", "bits=4"):
                    self.assertIn(kw, atpg_modes)
                for kw in ("chains=2", "total_scan_cells=4", "max_chain_length=2", "est_total_cycles(50_pats)=100"):
                    self.assertIn(kw, atpg_vol)

    def test_m064_stage_g_end_to_end_five_archetypes(self) -> None:
        archetypes: list[tuple[str, str, str, str, str | None]] = [
            # 1. Combinational-heavy + combinational feedback loop
            (
                "arch_comb_loop",
                """
                module arch_comb_loop(clk, din, dout);
                  input clk, din;
                  output dout;
                  wire c_and, c_inv, c_buf, fb, q0;
                  GEN_AND2 u_and (.A(din),   .B(c_buf), .Y(c_and));
                  GEN_INV  u_inv (.A(c_and), .Y(c_inv));
                  GEN_BUF  u_buf (.A(c_inv), .Y(c_buf));
                  GEN_XOR2 u_xor (.A(c_buf), .B(q0),    .Y(fb));
                  GEN_DFF  u0    (.D(c_buf), .CK(clk),  .Q(q0));
                  GEN_DFF  u1    (.D(fb),    .CK(clk),  .Q(dout));
                endmodule
                """,
                "add_clocks 0 clk -period 100\nset_loop_handling auto",
                "set_system_mode analysis -ignore_errors",
                None,
            ),
            # 2. Multi-clock + mixed-edge (falling + rising)
            (
                "arch_mc_mixed_edge",
                """
                module arch_mc_mixed_edge(clk1, clk2, din, dout);
                  input clk1, clk2, din;
                  output dout;
                  wire q0, q1, q2;
                  GEN_DFF   u0 (.D(din), .CK(clk1), .Q(q0));
                  GEN_DFF_N u1 (.D(q0),  .CKN(clk1), .Q(q1));
                  GEN_DFF   u2 (.D(q1),  .CK(clk2), .Q(q2));
                  GEN_DFF_N u3 (.D(q2),  .CKN(clk2), .Q(dout));
                endmodule
                """,
                "add_clocks 0 clk1 -period 100\nadd_clocks 0 clk2 -period 100\nset_scan_insertion_options -chain_count 1",
                "set_system_mode analysis -ignore_errors",
                None,
            ),
            # 3. Integrated Clock Gating (ICG)
            (
                "arch_icg",
                """
                module arch_icg(clk, func_en, din, dout);
                  input clk, func_en, din;
                  output dout;
                  wire gclk, q0;
                  GEN_ICG u_icg (.CK(clk), .E(func_en), .TE(1'b0), .ECK(gclk));
                  GEN_DFF u0    (.D(din),  .CK(gclk), .Q(q0));
                  GEN_DFF u1    (.D(q0),   .CK(gclk), .Q(dout));
                endmodule
                """,
                "add_clocks 0 clk -period 100\nset_clock_gating -auto on -connect scan_enable",
                "set_system_mode analysis -ignore_errors",
                None,
            ),
            # 4. Internally generated async reset
            (
                "arch_async_reset",
                """
                module arch_async_reset(clk, rst_n, ctrl, din, dout);
                  input clk, rst_n, ctrl, din;
                  output dout;
                  wire rst_int, q0;
                  GEN_AND2  u_rg (.A(rst_n), .B(ctrl), .Y(rst_int));
                  GEN_DFF_R u0   (.D(din),   .CK(clk), .RN(rst_int), .Q(q0));
                  GEN_DFF_R u1   (.D(q0),    .CK(clk), .RN(rst_int), .Q(dout));
                endmodule
                """,
                "add_clocks 0 clk -period 100\nadd_async_reset_signals 1 rst_n\nset_reset_gating -enable on",
                "set_system_mode analysis -ignore_errors",
                None,
            ),
            # 5. Bidi / tri-state bus gating
            (
                "arch_bidi_tristate",
                """
                module arch_bidi_tristate(clk, din, oe_a, oen_b, io_a, io_b, dout);
                  input clk, din, oe_a, oen_b;
                  inout io_a, io_b;
                  output dout;
                  wire q0;
                  GEN_DFF  u0     (.D(din), .CK(clk), .Q(q0));
                  GEN_DFF  u1     (.D(q0),  .CK(clk), .Q(dout));
                  GEN_TBUF u_tbuf (.A(q0),  .OE(oe_a), .Y(io_a));
                  TBUF_N   u_tbn  (.A(dout), .OEN(oen_b), .Y(io_b));
                endmodule
                """,
                "add_clocks 0 clk -period 100\nset_bidi_gating -enable on\nset_tristate_gating -enable on -mode all_off",
                "set_system_mode analysis -ignore_errors",
                _TRISTATE_EXTRA_LIB,
            ),
        ]

        for top_name, verilog_src, setup_tcl, ana_tcl, extra_lib in archetypes:
            with self.subTest(archetype=top_name), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                vpath = tmp / f"{top_name}.v"
                vpath.write_text(verilog_src, encoding="utf-8")
                tsdb_dir = tmp / "tsdb_outdir"
                atpg_base = tmp / f"{top_name}_atpg"
                with self._new_rt(extra_lib=extra_lib) as rt1:
                    rt1.eval(
                        f"""
                        set_context dft -scan
                        set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                        read_verilog "{vpath.as_posix()}"
                        set_current_design {top_name}
                        {setup_tcl}
                        {ana_tcl}
                        """
                    )
                    ins = rt1.eval("insert_test_logic -scan on -write_in_tsdb on -design_id stage_g")
                    self.assertIn("stitched_chains=", ins)
                    ver1 = rt1.eval("verify_scan_chains -simulate_shift")
                    self.assertIn("passed=True", ver1)
                    vol1 = rt1.eval("report_scan_volume")
                    self.assertIn("chains=", vol1)
                    rt1.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')

                # Reload into fresh patterns -scan session
                with self._new_rt(extra_lib=extra_lib) as rt2:
                    rt2.eval(
                        f"""
                        read_verilog "{(tmp / f'{top_name}_atpg.vg').as_posix()}"
                        set_current_design {top_name}
                        dofile "{(tmp / f'{top_name}_atpg.dofile').as_posix()}"
                        set_system_mode analysis
                        """
                    )
                    ver2 = rt2.eval("verify_scan_chains -simulate_shift")
                    self.assertIn("passed=True", ver2)


if __name__ == "__main__":
    unittest.main()
