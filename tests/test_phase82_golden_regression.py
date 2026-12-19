"""Phase 82 — End-to-End Golden Regression & Cross-Project Stress Suite (M104).

All design fixtures, SDF delays, SDC exceptions, and fault injections are built
synthetically inside ephemeral ``TemporaryDirectory()`` scopes so zero project-specific
logic ever exists inside ``agent_mama/``.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from urllib.request import Request, urlopen

from agent_mama.agents import (
    DesignSynthAgent,
    DrcResolverAgent,
    LLMProviderConfig,
    MultiAgentOrchestrator,
)
from agent_mama.core import (
    FaultClass,
    FaultStatistics,
    PatternType,
    load_generic_stdcell_library,
)
from agent_mama.shell import TessentShellRuntime
from agent_mama.ui.server import attach_visualizer_server


_MINI_LIB_TEXT = """
library(p82_std) {
  cell(INVX1) {
    pin(A) { direction : input; }
    pin(Y) { direction : output; function : "!A"; }
  }
  cell(BUFX1) {
    pin(A) { direction : input; }
    pin(Y) { direction : output; function : "A"; }
  }
  cell(AND2X1) {
    pin(A) { direction : input; }
    pin(B) { direction : input; }
    pin(Y) { direction : output; function : "(A & B)"; }
  }
  cell(OR2X1) {
    pin(A) { direction : input; }
    pin(B) { direction : input; }
    pin(Y) { direction : output; function : "(A | B)"; }
  }
  cell(XOR2X1) {
    pin(A) { direction : input; }
    pin(B) { direction : input; }
    pin(Y) { direction : output; function : "(A ^ B)"; }
  }
  cell(MUX2X1) {
    pin(A) { direction : input; }
    pin(B) { direction : input; }
    pin(S) { direction : input; }
    pin(Y) { direction : output; function : "(S ? B : A)"; }
  }
  cell(DFFRX1) {
    cell_footprint : "dffrx1";
    ff(IQ, IQN) { clocked_on : "CK"; next_state : "D"; clear : "!RN"; }
    pin(CK) { direction : input; clock : true; }
    pin(D) { direction : input; }
    pin(RN) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
  }
  cell(SDFFRX1) {
    cell_footprint : "dffrx1";
    test_cell() {
      pin(D) { direction : input; }
      pin(SI) { direction : input; signal_type : test_scan_in; }
      pin(SE) { direction : input; signal_type : test_scan_enable; }
      pin(CK) { direction : input; clock : true; }
      pin(RN) { direction : input; }
      pin(Q) { direction : output; function : "IQ"; }
      pin(SO) { direction : output; signal_type : test_scan_out; }
    }
    ff(IQ, IQN) { clocked_on : "CK"; next_state : "((D & !SE) | (SI & SE))"; clear : "!RN"; }
    pin(CK) { direction : input; clock : true; }
    pin(D) { direction : input; }
    pin(SI) { direction : input; scan_in : true; }
    pin(SE) { direction : input; scan_enable : true; }
    pin(RN) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
    pin(SO) { direction : output; function : "IQ"; }
  }
}
"""


def _http_get_json(url: str) -> dict:
    with urlopen(url, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict) -> dict:
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _run_scan_atpg_sim(
    *,
    tmp: Path,
    top_name: str,
    verilog_src: str,
    setup_cmds: str,
    expect_lockups: int | None = None,
    reset_signal_pin: str | None = None,
) -> tuple[dict, dict]:
    """Run DFT scan insertion -> ATPG -> Parallel + Serial simulation on a synthetic design."""
    tmp.mkdir(parents=True, exist_ok=True)
    vp = tmp / f"{top_name}.v"
    vp.write_text(verilog_src, encoding="utf-8")
    atpg_base = tmp / f"{top_name}_atpg"
    tsdb_dir = tmp / "tsdb_outdir"

    with TessentShellRuntime() as rt1:
        load_generic_stdcell_library(rt1.cell_registry)
        rt1.eval(
            f"""
            set_context dft -scan
            set_tsdb_output_directory "{tsdb_dir.as_posix()}"
            read_verilog "{vp.as_posix()}"
            set_current_design {top_name}
            {setup_cmds}
            set_system_mode analysis -ignore_errors
            """
        )
        ins_txt = rt1.eval("insert_test_logic -scan on -write_in_tsdb on -design_id p82")
        if expect_lockups is not None:
            if expect_lockups == 0:
                assert "lockups=0" in ins_txt, ins_txt
            else:
                assert f"lockups={expect_lockups}" in ins_txt, ins_txt
        ver_txt = rt1.eval("verify_scan_chains -simulate_shift")
        assert "passed=True" in ver_txt, ver_txt
        rt1.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')

    with TessentShellRuntime() as rt2:
        load_generic_stdcell_library(rt2.cell_registry)
        rst_cmd = f"add_tied_signals 1 {reset_signal_pin}" if reset_signal_pin else ""
        rt2.eval(
            f"""
            read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
            set_current_design {top_name}
            dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
            {rst_cmd}
            set_system_mode analysis -ignore_errors
            create_faults
            create_patterns -auto
            write_patterns "{(tmp / f'{top_name}_par.v').as_posix()}" -verilog -parallel -replace
            run_testbench_simulations "{(tmp / f'{top_name}_par.v').as_posix()}" -parallel -clock_monitor
            """
        )
        par_res = rt2.dispatcher.last_simulation_result
        rt2.eval(
            f"""
            write_patterns "{(tmp / f'{top_name}_ser.v').as_posix()}" -verilog -serial -replace
            run_testbench_simulations "{(tmp / f'{top_name}_ser.v').as_posix()}" -serial -clock_monitor
            """
        )
        ser_res = rt2.dispatcher.last_simulation_result

        return (
            {
                "passed": bool(par_res and par_res.passed),
                "mismatches": len(par_res.mismatches) if par_res else -1,
                "patterns": len(rt2.session.pattern_set.patterns) if rt2.session.pattern_set else 0,
            },
            {
                "passed": bool(ser_res and ser_res.passed),
                "mismatches": len(ser_res.mismatches) if ser_res else -1,
            },
        )


class TestPhase82GoldenRegression(unittest.TestCase):
    """Milestone M104 end-to-end golden regression and cross-project stress suite."""

    def test_01_comb_and_single_clock_sequential_rtl(self) -> None:
        rtl_comb = """
        module p82_comb(input a, input b, input sel, output y);
          wire w_and, w_xor;
          assign w_and = a & b;
          assign w_xor = a ^ b;
          assign y = sel ? w_and : w_xor;
        endmodule
        """
        rtl_seq = """
        module p82_seq(input clk, input rst_n, input d0, input d1, output reg q_out);
          reg stage;
          always @(posedge clk or negedge rst_n) begin
            if (!rst_n) begin
              stage <= 1'b0;
              q_out <= 1'b0;
            end else begin
              stage <= d0 ^ d1;
              q_out <= stage;
            end
          end
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            lib_p = p / "lib.lib"
            lib_p.write_text(_MINI_LIB_TEXT, encoding="utf-8")

            # A) Pure combinational RTL: synthesize -> ATPG -> Parallel + Serial sim
            comb_v = p / "p82_comb.v"
            comb_v.write_text(rtl_comb, encoding="utf-8")
            with TessentShellRuntime() as rt_c:
                rt_c.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_p.as_posix()}"
                    read_verilog "{comb_v.as_posix()}"
                    set_current_design p82_comb
                    run_synthesis
                    set_context patterns -scan -force
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                self.assertGreater(len(rt_c.session.pattern_set.patterns), 0)
                par_v = p / "comb_par.v"
                rt_c.eval(f'write_patterns "{par_v.as_posix()}" -verilog -parallel -replace')
                rt_c.eval(f'run_testbench_simulations "{par_v.as_posix()}" -parallel')
                self.assertTrue(rt_c.dispatcher.last_simulation_result.passed)

            # B) Single-clock sequential RTL via MultiAgentOrchestrator
            seq_v = p / "p82_seq.v"
            seq_v.write_text(rtl_seq, encoding="utf-8")
            res = MultiAgentOrchestrator(llm_config=LLMProviderConfig(provider="deterministic")).run_autonomous_flow(
                verilog_files=[seq_v],
                cell_libraries=[lib_p],
                output_dir=p / "seq_work",
                verify_serial=True,
            )
            self.assertTrue(res.success)
            self.assertTrue(res.parallel_sim.passed)
            self.assertTrue(res.serial_sim.passed)

    def test_02_multiclock_mixed_edge_with_lockup_latches(self) -> None:
        v_src = """
        module p82_mc_mixed(clk_a, clk_b, din0, din1, din2, din3, y_a, y_b);
          input clk_a, clk_b, din0, din1, din2, din3;
          output y_a, y_b;
          wire q0, q1, q2, q3;
          GEN_DFF   u0 (.D(din0), .CK(clk_a),  .Q(q0));
          GEN_DFF_N u1 (.D(din1), .CKN(clk_a), .Q(q1));
          GEN_DFF   u2 (.D(din2), .CK(clk_b),  .Q(q2));
          GEN_DFF_N u3 (.D(din3), .CKN(clk_b), .Q(q3));
          GEN_XOR2  ux0(.A(q0), .B(q1), .Y(y_a));
          GEN_XOR2  ux1(.A(q2), .B(q3), .Y(y_b));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            par, ser = _run_scan_atpg_sim(
                tmp=Path(td),
                top_name="p82_mc_mixed",
                verilog_src=v_src,
                setup_cmds=(
                    "add_clocks 0 clk_a -period 100\n"
                    "add_clocks 0 clk_b -period 100\n"
                    "set_scan_insertion_options -chain_count 1"
                ),
                expect_lockups=3,
            )
            self.assertGreater(par["patterns"], 0)
            self.assertTrue(par["passed"], f"Parallel failed: {par}")
            self.assertTrue(ser["passed"], f"Serial failed: {ser}")

    def test_03_icg_and_internal_async_reset_designs(self) -> None:
        icg_src = """
        module p82_icg(clk, func_en, test_en, din, dout);
          input clk, func_en, test_en, din;
          output dout;
          wire gclk, q0;
          GEN_ICG u_icg (.CK(clk), .E(func_en), .TE(test_en), .ECK(gclk));
          GEN_DFF u0    (.D(din), .CK(gclk), .Q(q0));
          GEN_DFF u1    (.D(q0),  .CK(gclk), .Q(dout));
        endmodule
        """
        rst_src = """
        module p82_int_rst(clk, rst_n, ctrl, din, dout);
          input clk, rst_n, ctrl, din;
          output dout;
          wire rst_int, q0;
          GEN_AND2  u_rg (.A(rst_n), .B(ctrl), .Y(rst_int));
          GEN_DFF_R u0   (.D(din),   .CK(clk), .RN(rst_int), .Q(q0));
          GEN_DFF_R u1   (.D(q0),    .CK(clk), .RN(rst_int), .Q(dout));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            par_i, ser_i = _run_scan_atpg_sim(
                tmp=p / "icg",
                top_name="p82_icg",
                verilog_src=icg_src,
                setup_cmds=(
                    "add_clocks 0 clk -period 100\n"
                    "set_clock_gating -connect test_enable -enable_signal test_en\n"
                    "add_input_constraints test_en -C1\n"
                    "add_tied_signals 1 test_en"
                ),
                reset_signal_pin="test_en",
            )
            self.assertTrue(par_i["passed"], f"ICG parallel failed: {par_i}")
            self.assertTrue(ser_i["passed"], f"ICG serial failed: {ser_i}")

            # Internally generated async reset with set_reset_gating
            par_r, ser_r = _run_scan_atpg_sim(
                tmp=p / "rst",
                top_name="p82_int_rst",
                verilog_src=rst_src,
                setup_cmds=(
                    "add_clocks 0 clk -period 100\n"
                    "add_async_reset_signals 1 rst_n\n"
                    "set_reset_gating -enable on"
                ),
                reset_signal_pin="rst_n",
            )
            self.assertTrue(par_r["passed"], f"Reset-gating parallel failed: {par_r}")
            self.assertTrue(ser_r["passed"], f"Reset-gating serial failed: {ser_r}")

    def test_04_bidirectional_and_tristate_bus_design(self) -> None:
        bidi_src = """
        module p82_bidi(clk, din, oe_a, io_a, dout);
          input clk, din, oe_a;
          inout io_a;
          output dout;
          wire q0;
          GEN_DFF  u0     (.D(din), .CK(clk), .Q(q0));
          GEN_DFF  u1     (.D(q0),  .CK(clk), .Q(dout));
          GEN_TBUF u_tbuf (.A(q0),  .OE(oe_a), .Y(io_a));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            par, ser = _run_scan_atpg_sim(
                tmp=Path(td),
                top_name="p82_bidi",
                verilog_src=bidi_src,
                setup_cmds=(
                    "add_clocks 0 clk -period 100\n"
                    "set_bidi_gating -enable on\n"
                    "set_tristate_gating -enable on -mode all_off"
                ),
            )
            self.assertTrue(par["passed"], f"Bidi parallel failed: {par}")
            self.assertTrue(ser["passed"], f"Bidi serial failed: {ser}")

    def test_05_preexisting_scan_segments_and_nonscan_sequential_depth(self) -> None:
        # Sub-module segment + non-scan sequential depth in top
        src = """
        module p82_seg_block(clk, se, seg_si, d0, d1, seg_so);
          input clk, se, seg_si, d0, d1;
          output seg_so;
          wire s_mid;
          GEN_SDFF s0 (.D(d0), .SI(seg_si), .SE(se), .CK(clk), .Q(s_mid));
          GEN_SDFF s1 (.D(d1), .SI(s_mid),  .SE(se), .CK(clk), .Q(seg_so));
        endmodule

        module p82_seg_nonscan(clk, se, seg_si, din, seg_so, dout);
          input clk, se, seg_si, din;
          output seg_so, dout;
          wire ns0, q_pipe;
          p82_seg_block u_seg (.clk(clk), .se(se), .seg_si(seg_si), .d0(din), .d1(q_pipe), .seg_so(seg_so));
          GEN_DFF u_ns0   (.D(din), .CK(clk), .Q(ns0));
          GEN_DFF u_pipe  (.D(ns0), .CK(clk), .Q(q_pipe));
          GEN_BUF u_out   (.A(q_pipe), .Y(dout));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vp = tmp / "seg_nonscan.v"
            vp.write_text(src, encoding="utf-8")
            atpg_base = tmp / "seg_atpg"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design p82_seg_nonscan
                    add_clocks 0 clk -period 100
                    set_scan_enable se -polarity 1
                    add_nonscan_cells u_ns0
                    add_scan_segments u_seg -scan_in seg_si -scan_out seg_so -scan_enable se -length 2
                    set_system_mode analysis -ignore_errors
                    """
                )
                ins = rt1.eval("insert_test_logic -scan on")
                self.assertIn("segments_preserved=1", ins)
                # u_ns0 was kept non-scan, u_pipe stitched alongside preserved segment u_seg
                self.assertIn("u_ns0", rt1.session.design.get_top_module().instances)
                self.assertEqual(rt1.session.design.get_top_module().instances["u_ns0"].cell_or_module, "GEN_DFF")
                self.assertIn("passed=True", rt1.eval("verify_scan_chains -simulate_shift"))
                rt1.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
                    set_current_design p82_seg_nonscan
                    dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
                    set_atpg_limits -sequential 3
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                self.assertGreater(len(rt2.session.pattern_set.patterns), 0)
                par_tb = tmp / "seg_par.v"
                rt2.eval(f'write_patterns "{par_tb.as_posix()}" -verilog -parallel -replace')
                rt2.eval(f'run_testbench_simulations "{par_tb.as_posix()}" -parallel')
                self.assertTrue(rt2.dispatcher.last_simulation_result.passed)

    def test_06_stuck_at_and_transition_loc_los_with_sdc_exceptions(self) -> None:
        v_src = """
        module p82_trans_sdc(clk, d0, d1, y_fast, y_fp, y_mc);
          input clk, d0, d1;
          output y_fast, y_fp, y_mc;
          wire w_fp, w_mc, q0, q_fp, q_mc;
          GEN_AND2 u_and(.A(d0), .B(d1), .Y(w_fp));
          GEN_XOR2 u_xor(.A(d0), .B(d1), .Y(w_mc));
          GEN_DFF  u_ff0   (.D(d0),   .CK(clk), .Q(q0));
          GEN_DFF  u_ff_fp (.D(w_fp), .CK(clk), .Q(q_fp));
          GEN_DFF  u_ff_mc (.D(w_mc), .CK(clk), .Q(q_mc));
          GEN_BUF  u_outf  (.A(q0),   .Y(y_fast));
          GEN_BUF  u_ob_fp (.A(q_fp), .Y(y_fp));
          GEN_BUF  u_ob_mc (.A(q_mc), .Y(y_mc));
        endmodule
        """
        sdc_src = """
        create_clock -name clk -period 10 [get_ports clk]
        set_false_path -from [get_pins u_ff_fp/Q] -to [get_ports y_fp]
        set_multicycle_path 2 -setup -from [get_pins u_ff_mc/Q] -to [get_ports y_mc]
        """
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vp = tmp / "trans.v"
            sp = tmp / "timing.sdc"
            atpg_base = tmp / "trans_atpg"
            vp.write_text(v_src, encoding="utf-8")
            sp.write_text(sdc_src, encoding="utf-8")

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design p82_trans_sdc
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
                    read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
                    set_current_design p82_trans_sdc
                    dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
                    set_fault_type stuck
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    """
                )
                stuck_stats = FaultStatistics.from_faults(rt2.session.faults)
                self.assertEqual(stuck_stats.test_coverage_pct, 100.0)

                # Switch to LOC Transition with SDC masking
                rt2.eval(
                    f"""
                    set_system_mode setup -force
                    delete_faults
                    delete_patterns
                    read_sdc "{sp.as_posix()}"
                    set_fault_type transition
                    set_skewed_load off
                    set_system_mode analysis -ignore_errors
                    create_faults
                    """
                )
                loc_out = rt2.eval("create_patterns -auto")
                self.assertIn("LOC-Trans", loc_out)
                self.assertTrue(
                    any(p.pattern_type == PatternType.LOC_TRANSITION for p in rt2.session.pattern_set.patterns)
                )
                fp_classes = {f.fault_class for f in rt2.session.faults if "u_ob_fp" in f.hier_pin}
                self.assertIn(FaultClass.AU_TC, fp_classes)

                # Switch to LOS Transition without SDC masking
                rt2.eval(
                    """
                    set_system_mode setup -force
                    reset_sdc
                    delete_faults
                    delete_patterns
                    set_skewed_load on
                    set_system_mode analysis -ignore_errors
                    create_faults
                    """
                )
                los_out = rt2.eval("create_patterns -auto")
                self.assertIn("LOS-Trans", los_out)
                self.assertTrue(
                    any(p.pattern_type == PatternType.LOS_TRANSITION for p in rt2.session.pattern_set.patterns)
                )

    def test_07_stil_wgl_roundtrip_and_sdf_hold_race_detection(self) -> None:
        v_src = """
        module p82_io_sdf(clk, a0, a1, y);
          input clk, a0, a1;
          output y;
          wire q0, q1;
          GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
          GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
          GEN_XOR2 u_y  (.A(q0), .B(q1), .Y(y));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vp = tmp / "io_sdf.v"
            vp.write_text(v_src, encoding="utf-8")
            atpg_base = tmp / "io_atpg"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design p82_io_sdf
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            stil_p = tmp / "pats.stil"
            wgl_par = tmp / "pats_par.wgl"
            wgl_ser = tmp / "pats_ser.wgl"
            ser_tb = tmp / "ser_tb.v"
            sdf_p = tmp / "hold_race.sdf"

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
                    set_current_design p82_io_sdf
                    dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{stil_p.as_posix()}" -stil -replace
                    write_patterns "{wgl_par.as_posix()}" -wgl -parallel -replace
                    write_patterns "{wgl_ser.as_posix()}" -wgl -serial -replace
                    write_patterns "{ser_tb.as_posix()}" -verilog -serial -replace
                    """
                )
                ref_ds = FaultStatistics.from_faults(rt2.session.faults).detected_faults

                # STIL round-trip parity
                with TessentShellRuntime() as rt_stil:
                    load_generic_stdcell_library(rt_stil.cell_registry)
                    rt_stil.eval(
                        f"""
                        read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
                        set_current_design p82_io_sdf
                        dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
                        set_system_mode analysis -ignore_errors
                        read_patterns "{stil_p.as_posix()}" -stil
                        create_faults
                        simulate_patterns -source external
                        """
                    )
                    self.assertEqual(FaultStatistics.from_faults(rt_stil.session.faults).detected_faults, ref_ds)

                # WGL round-trip parity (parallel & serial)
                for fmt_p in (wgl_par, wgl_ser):
                    with TessentShellRuntime() as rt_wgl:
                        load_generic_stdcell_library(rt_wgl.cell_registry)
                        rt_wgl.eval(
                            f"""
                            read_verilog "{atpg_base.with_suffix('.vg').as_posix()}"
                            set_current_design p82_io_sdf
                            dofile "{atpg_base.with_suffix('.dofile').as_posix()}"
                            set_system_mode analysis -ignore_errors
                            read_patterns "{fmt_p.as_posix()}" -wgl
                            create_faults
                            simulate_patterns -source external
                            """
                        )
                        self.assertEqual(FaultStatistics.from_faults(rt_wgl.session.faults).detected_faults, ref_ds)

                # SDF hold-race detection
                sdf_p.write_text(
                    """
                    (DELAYFILE
                      (SDFVERSION "3.0")
                      (DESIGN "p82_io_sdf")
                      (TIMESCALE 1ps)
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f0)
                        (DELAY (ABSOLUTE (IOPATH CK Q (15:15:15)))))
                      (CELL (CELLTYPE "GEN_SDFF") (INSTANCE u_f1)
                        (DELAY (ABSOLUTE (IOPATH CK Q (15:15:15))))
                        (TIMINGCHECK
                          (SETUP SI (posedge CK) (40))
                          (HOLD  SI (posedge CK) (90))))
                      (CELL (CELLTYPE "p82_io_sdf") (INSTANCE *)
                        (DELAY (ABSOLUTE
                          (INTERCONNECT u_f0.Q u_f1.SI (10))
                          (INTERCONNECT clk u_f1.CK (5))))))
                    """,
                    encoding="utf-8",
                )
                rt2.eval(f'read_sdf "{sdf_p.as_posix()}" -corner typ')
                sim_sdf = rt2.eval(f'run_testbench_simulations "{ser_tb.as_posix()}" -parallel_monitor')
                self.assertIn("FAILED", sim_sdf)
                self.assertIn("HOLD violation on 'u_f1'", rt2.eval("report_timing_violations"))

    def test_08_injected_drc_and_mismatch_visualizer_agent_recovery(self) -> None:
        v_src = """
        module p82_fault_inj(clk, rst_n, d, q);
          input clk, rst_n, d;
          output q;
          GEN_DFF_R u_ff (.D(d), .CK(clk), .RN(rst_n), .Q(q));
        endmodule
        """
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vp = tmp / "fault_inj.v"
            vp.write_text(v_src, encoding="utf-8")

            sh = TessentShellRuntime()
            load_generic_stdcell_library(sh.cell_registry)
            da = DesignSynthAgent()
            da.load_inputs(sh, verilog_files=[vp], top_module="p82_fault_inj", tsdb_dir=tmp / "tsdb")
            audit = da.audit_design(sh, auto_synthesize_rtl=False)

            # 1) Attach Visualizer, inject unconstrained clock/reset DRC -> inspect cone + recover via DrcResolverAgent
            srv = attach_visualizer_server(sh.dispatcher)
            opened = json.loads(sh.eval("open_visualizer -port 0 -no_browser -json"))
            base_url = f"http://127.0.0.1:{opened['port']}"
            try:
                sh.dispatcher._ensure_flat_model_ready()
                sh.eval("set_system_mode analysis -ignore_errors")
                sh.eval("check_design_rules -ignore_errors")
                first_occ = sh.session.drc_violations[0].occurrence_id
                rpc_drc = _http_post_json(
                    f"{base_url}/api/rpc",
                    {"id": "drc-inj", "method": "analyze_drc", "params": {"occurrence_id": first_occ}},
                )
                self.assertIn("result", rpc_drc)
                snap = _http_get_json(f"{base_url}/api/state")
                self.assertIsNotNone(snap["schematic"]["drc_analysis"])
                self.assertTrue(any(c["id"] == f"drc:{first_occ}" for c in snap["schematic"]["callouts"]))

                # Agent repairs DRC violations cleanly
                rep = DrcResolverAgent().resolve_drcs(sh, audit=audit, apply_fixes=True)
                self.assertGreater(rep.initial_error_count, 0)
                self.assertTrue(rep.clean)

                # 2) Scan insert, generate ATPG + VCD, inject mismatch into netlist & verify diagnosis + wave jump
                sh.eval("set_system_mode analysis -ignore_errors")
                sh.eval("insert_test_logic -scan on")
                atpg_base = tmp / "inj_atpg"
                sh.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace')
                sh.eval(f'dofile "{atpg_base.with_suffix(".dofile").as_posix()}"')
                sh.eval("set_system_mode setup -force; add_tied_signals 1 rst_n; add_input_constraints rst_n -C1")
                sh.eval("set_system_mode analysis -ignore_errors; create_faults; create_patterns -auto")
                tb_p = tmp / "inj_tb.v"
                vcd_p = tmp / "inj.vcd"
                sh.eval(f'write_patterns "{tb_p.as_posix()}" -verilog -parallel -replace')
                # Corrupt PO expected strobe in testbench vector so real simulation mismatch triggers
                vec_files = sorted(tmp.glob("inj_tb.v*.vec"))
                if vec_files:
                    vtxt = vec_files[0].read_text(encoding="utf-8")
                    vec_files[0].write_text(vtxt.replace("0", "1", 1), encoding="utf-8")
                else:
                    tb_txt = tb_p.read_text(encoding="utf-8")
                    tb_p.write_text(tb_txt.replace("_exp = 1'b0", "_exp = 1'b1"), encoding="utf-8")
                # Also invert PO gate input via flat_model mutation before simulation
                fm = sh.session.flat_model
                for g in fm.gates:
                    if g.gate_type.name == "DFF" and g.fanins:
                        # Force D input to constant TIE0 on u_ff so expected=1 mismatches
                        from agent_mama.core.models import FlatGate, GateType
                        tie0_id = len(fm.gates)
                        fm.gates.append(FlatGate(gate_id=tie0_id, gate_type=GateType.TIE0, name="_inj_t0"))
                        fm.gates[g.gate_id] = FlatGate(
                            gate_id=g.gate_id,
                            gate_type=g.gate_type,
                            name=g.name,
                            fanins=(tie0_id,) + g.fanins[1:],
                            fanouts=g.fanouts,
                            hier_instance=g.hier_instance,
                            hier_pin=g.hier_pin,
                            cell_name=g.cell_name,
                        )
                        break
                sh.eval(f'run_testbench_simulations "{tb_p.as_posix()}" -parallel -vcd -vcd_path "{vcd_p.as_posix()}"')
                self.assertFalse(sh.dispatcher.last_simulation_result.passed)
                self.assertGreater(len(sh.dispatcher.last_simulation_result.mismatches), 0)
                _http_post_json(f"{base_url}/api/rpc", {"id": "vcd-1", "method": "load_vcd", "params": {"file": str(vcd_p)}})
                jm_res = _http_post_json(f"{base_url}/api/rpc", {"id": "jm-1", "method": "jump_waveform_mismatch", "params": {}})
                self.assertIn("result", jm_res)
                diag = sh.eval("analyze_simulation_mismatches")
                self.assertIn("Diagnosis", diag)
                self.assertIn("failure(s)", diag)
            finally:
                sh.eval("close_visualizer")
                srv.stop()


if __name__ == "__main__":
    unittest.main()
