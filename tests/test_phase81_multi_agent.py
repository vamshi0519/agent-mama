"""Tests for Phase 81 — Multi-Agent Automation System & Milestone M103."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.agents import (
    DesignSynthAgent,
    DrcResolverAgent,
    LLMProviderConfig,
    MultiAgentOrchestrator,
    ScriptAuthorAgent,
)
from agent_mama.shell.dispatcher import TessentShellRuntime


STD_LIB_TEXT = """
library(auto_stdcell) {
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
  cell(ICGX1) {
    clock_gating_integrated_cell : latch_posedge_precontrol;
    pin(CK) { direction : input; clock : true; }
    pin(E) { direction : input; clock_gate_enable_pin : true; }
    pin(TE) { direction : input; clock_gate_test_pin : true; }
    pin(ECK) { direction : output; clock_gate_out_pin : true; }
  }
  cell(DFFRX1) {
    ff(IQ, IQN) { clocked_on : "CK"; next_state : "D"; clear : "!RN"; }
    pin(CK) { direction : input; clock : true; }
    pin(D) { direction : input; }
    pin(RN) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
  }
  cell(SDFFRX1) {
    test_cell() {
      pin(D) { direction : input; }
      pin(SI) { direction : input; }
      pin(SE) { direction : input; }
      pin(CK) { direction : input; }
      pin(RN) { direction : input; }
      pin(Q) { direction : output; }
    }
    ff(IQ, IQN) { clocked_on : "CK"; next_state : "((D & !SE) | (SI & SE))"; clear : "!RN"; }
    pin(CK) { direction : input; clock : true; }
    pin(D) { direction : input; }
    pin(SI) { direction : input; scan_in : true; }
    pin(SE) { direction : input; scan_enable : true; }
    pin(RN) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
  }
}
"""


UNSEEN_RTL_VERILOG = """
module unseen_rtl_pipe (
  input sys_clk,
  input rst_n,
  input a_in,
  input b_in,
  output reg q_out
);
  reg stage1;
  always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
      stage1 <= 1'b0;
      q_out <= 1'b0;
    end else begin
      stage1 <= a_in ^ b_in;
      q_out <= stage1;
    end
  end
endmodule
"""


UNSEEN_NETLIST_VERILOG = """
module unseen_icg_pipe (
  input core_clk,
  input async_rst_n,
  input func_en,
  input test_en,
  input din_a,
  input din_b,
  inout io_pad,
  output q_obs
);
  wire gclk, n_xor, n_q0;
  ICGX1 u_icg (.CK(core_clk), .E(func_en), .TE(test_en), .ECK(gclk));
  XOR2X1 u_xor (.A(din_a), .B(din_b), .Y(n_xor));
  DFFRX1 u_reg0 (.D(n_xor), .CK(gclk), .RN(async_rst_n), .Q(n_q0));
  DFFRX1 u_reg1 (.D(n_q0), .CK(core_clk), .RN(async_rst_n), .Q(q_obs));
endmodule
"""


class TestPhase81MultiAgent(unittest.TestCase):
    """Verify 5-agent automation system and Milestone M103 end-to-end flow."""

    def test_01_design_synth_agent_rtl_audit_and_script_author(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib_p = td_p / "std.lib"
            rtl_p = td_p / "unseen_rtl.v"
            lib_p.write_text(STD_LIB_TEXT, encoding="utf-8")
            rtl_p.write_text(UNSEEN_RTL_VERILOG, encoding="utf-8")

            sh = TessentShellRuntime()
            agent = DesignSynthAgent()
            agent.load_inputs(
                sh,
                verilog_files=[rtl_p],
                cell_libraries=[lib_p],
                top_module="unseen_rtl_pipe",
                tsdb_dir=td_p / "tsdb",
            )
            audit = agent.audit_design(sh, auto_synthesize_rtl=True, synth_output_dir=td_p / "synth")
            self.assertEqual(audit.top_module, "unseen_rtl_pipe")
            self.assertTrue(audit.synthesized_rtl)
            self.assertGreaterEqual(audit.sequential_count, 2)
            clk_ports = {c.port for c in audit.clocks}
            self.assertIn("sys_clk", clk_ports)
            rst_map = {r.port: r.off_state for r in audit.async_resets}
            self.assertIn("rst_n", rst_map)
            self.assertEqual(rst_map["rst_n"], "1")

            scripts = ScriptAuthorAgent().author_scripts(
                audit,
                output_dir=td_p / "authored",
                verilog_files=[rtl_p],
                cell_libraries=[lib_p],
            )
            self.assertTrue(Path(scripts.constraints_do_path).is_file())
            self.assertTrue(Path(scripts.dft_spec_path).is_file())
            self.assertTrue(Path(scripts.testproc_path).is_file())
            self.assertTrue(Path(scripts.flow_do_path).is_file())
            self.assertIn("add_clocks 0 sys_clk", scripts.constraints_do)
            self.assertIn("add_async_reset_signals 1 rst_n", scripts.constraints_do)
            self.assertIn("DftSpecification(unseen_rtl_pipe)", scripts.dft_spec)
            self.assertIn("timeplate tp_auto", scripts.testproc)

            # Confirm authored constraints.do runs cleanly via shell dofile
            sh.eval(f"dofile {{{scripts.constraints_do_path}}}")
            self.assertIn("sys_clk", sh.session.design.attributes.get("clocks", {}))

    def test_02_drc_resolver_repairs_unconstrained_clocks_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib_p = td_p / "std.lib"
            v_p = td_p / "icg_pipe.v"
            lib_p.write_text(STD_LIB_TEXT, encoding="utf-8")
            v_p.write_text(UNSEEN_NETLIST_VERILOG, encoding="utf-8")

            sh = TessentShellRuntime()
            da = DesignSynthAgent()
            da.load_inputs(
                sh,
                verilog_files=[v_p],
                cell_libraries=[lib_p],
                top_module="unseen_icg_pipe",
                tsdb_dir=td_p / "tsdb",
            )
            audit = da.audit_design(sh, auto_synthesize_rtl=False)
            self.assertEqual([c.port for c in audit.clocks], ["core_clk"])
            self.assertEqual(audit.async_resets[0].port, "async_rst_n")
            self.assertEqual(audit.icg_instances, ["u_icg"])
            self.assertEqual(audit.bidi_ports, ["io_pad"])

            # Intentionally skip constraints.do so check_design_rules reports uncontrolled clock
            report = DrcResolverAgent().resolve_drcs(sh, audit=audit, apply_fixes=True)
            self.assertGreater(report.initial_error_count, 0)
            self.assertTrue(report.clean)
            self.assertTrue(any("add_clocks" in a.command and a.applied for a in report.actions))

    def test_03_m103_autonomous_orchestrator_end_to_end_rtl_and_netlist(self) -> None:
        for label, code, top_name in (
            ("netlist", UNSEEN_NETLIST_VERILOG, "unseen_icg_pipe"),
            ("rtl", UNSEEN_RTL_VERILOG, "unseen_rtl_pipe"),
        ):
            with self.subTest(design=label):
                with tempfile.TemporaryDirectory() as td:
                    td_p = Path(td)
                    lib_p = td_p / "std.lib"
                    v_p = td_p / f"{top_name}.v"
                    lib_p.write_text(STD_LIB_TEXT, encoding="utf-8")
                    v_p.write_text(code, encoding="utf-8")

                    orch = MultiAgentOrchestrator(
                        llm_config=LLMProviderConfig(provider="deterministic"),
                    )
                    res = orch.run_autonomous_flow(
                        verilog_files=[v_p],
                        cell_libraries=[lib_p],
                        output_dir=td_p / "work",
                        scan_chain_count=1,
                        fault_type="stuck",
                        verify_serial=True,
                        apply_initial_constraints=True,
                    )
                    self.assertTrue(res.success, f"M103 failed on {label}: {res.to_dict()}")
                    self.assertEqual(res.top_module, top_name)
                    self.assertTrue(res.drc_report.clean)
                    self.assertTrue(res.scan_chains_verified)
                    self.assertIsNotNone(res.atpg_summary)
                    self.assertGreater(res.atpg_summary.pattern_count, 0)
                    self.assertGreater(res.atpg_summary.test_coverage_pct, 0.0)
                    self.assertIsNotNone(res.parallel_sim)
                    self.assertTrue(res.parallel_sim.passed)
                    self.assertEqual(res.parallel_sim.mismatch_count, 0)
                    self.assertIsNotNone(res.serial_sim)
                    self.assertTrue(res.serial_sim.passed)
                    self.assertEqual(res.serial_sim.mismatch_count, 0)
                    self.assertIn("DFT Summary", res.nl_advisory)


if __name__ == "__main__":
    unittest.main()
