"""Phase 28 / Milestones M034, M035, M036 verification tests.

Verifies:
- Milestone M035: Compressed/checksummed ``write_flat_model`` / ``read_flat_model``
  and ``write_design_checkpoint`` / ``restore_design`` reload without
  re-running flattening or DRC.
- Milestone M034: Headless batch CLI execution via
  ``tessent -shell -dofile <file> -logfile <log>`` with standard exit codes
  (``0``, explicit ``exit <code>``, ``2`` on fatal error).
- Milestone M036: Comprehensive Stage D gate regression uniting Phases 22–28.
"""

from __future__ import annotations

from array import array
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import agent_mama_main
from agent_mama.core import (
    FlatGate,
    FlatModel,
    GENERIC_LIBERTY_TEXT,
    GateType,
    ScanChain,
    ScanMode,
    read_flat_model,
    write_flat_model,
)
from agent_mama.errors import TessentModeError, TsdbError
from agent_mama.shell import TessentShellRuntime


def _make_sample_flat_model(design_name: str = "ckpt_top") -> FlatModel:
    fm = FlatModel(
        design_name=design_name,
        gates=[
            FlatGate(0, GateType.PI, "clk", fanins=(), fanouts=(2,), hier_instance="clk"),
            FlatGate(1, GateType.PI, "d_in", fanins=(), fanouts=(2,), hier_instance="d_in"),
            FlatGate(
                2,
                GateType.DFF,
                "u_ff0",
                fanins=(1, 0),
                fanouts=(3,),
                hier_instance="u_ff0",
                cell_name="GEN_SDFF",
            ),
            FlatGate(3, GateType.PO, "q_out", fanins=(2,), fanouts=(), hier_instance="q_out"),
        ],
        pi_ids=array("I", [0, 1]),
        po_ids=array("I", [3]),
        dff_ids=array("I", [2]),
        hier_to_gate_id={"clk": 0, "d_in": 1, "u_ff0": 2, "q_out": 3},
    )
    fm.compute_topo_order()
    return fm


_STAGE_D_RTL = """
module blk_leaf (
    input  logic clk,
    input  logic d_in,
    input  logic se,
    input  logic si,
    output logic q_out
);
    wire n0;
    GEN_INV  u_inv (.A(d_in), .Y(n0));
    GEN_SDFF u_ff  (.CK(clk), .D(n0), .SE(se), .SI(si), .Q(q_out));
endmodule

module stage_d_top (
    input  logic clk,
    input  logic a,
    input  logic b,
    input  logic se,
    input  logic si,
    output logic q0,
    output logic q1
);
    wire n_and;
    GEN_AND2 u_and (.A(a), .B(b), .Y(n_and));
    blk_leaf u_b0 (.clk(clk), .d_in(n_and), .se(se), .si(si), .q_out(q0));
    blk_leaf u_b1 (.clk(clk), .d_in(a), .se(se), .si(q0), .q_out(q1));
endmodule
"""


class TestPhase28CheckpointCli(unittest.TestCase):
    """Milestones M034, M035, M036 verification suite."""

    def test_m035_flat_model_checkpoint_reload_skips_flattening_and_drc(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            flat_gz = root / "design.flat.gz"
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "stage_d.v"
            rtl_file.write_text(_STAGE_D_RTL, encoding="utf-8")

            fm = _make_sample_flat_model("stage_d_top")

            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.eval(
                    f"""
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design stage_d_top
                    set_system_mode analysis
                    """
                )
                sh1.session.flat_model = fm
                sh1.eval(f'write_flat_model "{flat_gz.as_posix()}"')
                self.assertTrue(flat_gz.is_file())
                self.assertIn("gates=4", sh1.eval("report_flat_model"))

            # Reload into clean session in SETUP> without re-running flattening/DRC
            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.eval("set_context patterns -scan")
                # SETUP> allowed; ANALYSIS> rejected with MODE-001
                sh2.eval(f'read_flat_model "{flat_gz.as_posix()}"')
                reloaded = sh2.session.flat_model
                self.assertIsNotNone(reloaded)
                self.assertEqual(reloaded.gate_count, 4)
                self.assertEqual(list(reloaded.topo_order), list(fm.topo_order))
                self.assertEqual(list(reloaded.dff_ids), [2])
                self.assertTrue(sh2.session._entered_analysis)

                # Mode enforcement check
                with self.assertRaises(TessentModeError) as m_err:
                    sh2.eval(f'write_flat_model "{(root / "bad.flat").as_posix()}"')
                self.assertEqual(m_err.exception.code, "MODE-001")

                # Can query get_gate_pins immediately after mode switch using reloaded FlatModel
                sh2.session.design = None
                sh2.eval(
                    f"""
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design stage_d_top
                    set_system_mode analysis
                    """
                )
                self.assertGreater(int(sh2.eval("sizeof_collection [get_gate_pins]")), 4)

            # Corrupt compressed payload -> SHA-256 tamper check raises TSDB-003
            bad_gz = root / "corrupt.flat.json"
            write_flat_model(fm, bad_gz, compress=False)
            tampered = bad_gz.read_text(encoding="utf-8").replace("u_ff0", "u_evil")
            bad_gz.write_text(tampered, encoding="utf-8")
            with self.assertRaises(TsdbError) as sha_err:
                read_flat_model(bad_gz, verify_checksum=True)
            self.assertEqual(sha_err.exception.code, "TSDB-003")

    def test_full_design_checkpoint_and_restore_design(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "stage_d.v"
            rtl_file.write_text(_STAGE_D_RTL, encoding="utf-8")
            ckpt_file = root / "session.ckpt.gz"

            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.eval(
                    f"""
                    set_checkpointing_options -compress true -verify_checksum true
                    set_context dft -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_verilog "{rtl_file.as_posix()}" -format sv
                    set_current_design stage_d_top
                    set_instance_attribute u_b0 -name power_domain -value PD_CKPT
                    set_system_mode analysis
                    """
                )
                sh1.session.flat_model = _make_sample_flat_model("stage_d_top")
                sh1.session.scan_modes["m0"] = ScanMode(
                    name="m0",
                    chains=[ScanChain(name="c0", scan_in="si", scan_out="q1", scan_enable="se")],
                )
                sh1.eval(f'write_design_checkpoint "{ckpt_file.as_posix()}"')
                self.assertTrue(ckpt_file.is_file())

            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.eval(f'restore_design "{ckpt_file.as_posix()}"')
                self.assertEqual(sh2.session.prompt, "ANALYSIS>")
                self.assertEqual(sh2.session.context.full_display, "dft -scan")
                self.assertIsNotNone(sh2.session.flat_model)
                self.assertIn("m0", sh2.session.scan_modes)
                # Restored Ch. 9 attribute inheritance + filter query parity
                self.assertEqual(
                    sh2.eval("get_name_list [get_scan_elements -filter power_domain==PD_CKPT]"),
                    "u_b0/u_ff",
                )

    def test_m034_headless_batch_cli_dofile_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "stage_d.v"
            rtl_file.write_text(_STAGE_D_RTL, encoding="utf-8")
            log_ok = root / "batch_ok.log"
            out_vg = root / "out_batch.vg"
            do_ok = root / "run_ok.do"
            do_ok.write_text(
                f"""
                set_context dft -scan
                read_liberty "{lib_file.as_posix()}"
                read_verilog "{rtl_file.as_posix()}" -format sv
                set_current_design stage_d_top
                write_design -output_file "{out_vg.as_posix()}" -banner "Batch CLI M034"
                echo "BATCH_CLI_DONE"
                exit 0
                """,
                encoding="utf-8",
            )

            rc = agent_mama_main.tessent_main(
                ["-shell", "-dofile", str(do_ok), "-logfile", str(log_ok), "-replace"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_vg.is_file())
            log_text = log_ok.read_text(encoding="utf-8")
            self.assertIn("BATCH_CLI_DONE", log_text)
            self.assertIn("write_design", log_text)

            # Non-zero explicit exit code via real CLI subprocess
            do_exit7 = root / "run_exit7.do"
            do_exit7.write_text('echo "EX7"\nexit 7\n', encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "agent_mama_main.py", "-shell", "-dofile", str(do_exit7)],
                cwd=str(Path(__file__).resolve().parent.parent),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 7)

            # Error in batch script -> exit code 2 + error logged to -logfile
            log_err = root / "batch_err.log"
            do_err = root / "run_err.do"
            do_err.write_text("bogus_nonexistent_cmd_12345\n", encoding="utf-8")
            rc_err = agent_mama_main.tessent_main(
                ["-shell", "-dofile", str(do_err), "-logfile", str(log_err), "-replace"]
            )
            self.assertEqual(rc_err, 2)
            self.assertIn("// Error:", log_err.read_text(encoding="utf-8"))

    def test_m036_stage_d_comprehensive_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lib_file = root / "std.lib"
            lib_file.write_text(GENERIC_LIBERTY_TEXT, encoding="utf-8")
            rtl_file = root / "stage_d.v"
            rtl_file.write_text(_STAGE_D_RTL, encoding="utf-8")
            tsdb_dir = root / "tsdb_stage_d"
            ckpt_file = root / "stage_d.ckpt.gz"
            vg_file = root / "stage_d_edited.vg"
            log_file = root / "stage_d.log"

            do_script = root / "stage_d_e2e.do"
            do_script.write_text(
                f"""
                set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                set_context dft -scan
                read_liberty "{lib_file.as_posix()}"
                read_verilog "{rtl_file.as_posix()}" -format sv
                set_current_design stage_d_top

                // Phase 25 attributes + inheritance -> Phase 24 filtered queries -> Phase 22 Tcl proc/loop
                register_attribute scan_grp -object_types {{instance scan_element}} -value_type string
                set_instance_attribute u_b0 -name scan_grp -value GRP_A

                set_system_mode analysis
                set grp_a_elems [get_scan_el -f scan_grp==GRP_A]
                if {{[sizeof_collection $grp_a_elems] != 1}} {{
                    error "Expected 1 element in GRP_A"
                }}

                // Phase 25 INSERTION edits + Phase 26 lossless write_design
                set_system_mode insertion
                uniquify_instances u_b1 -prefix uq_
                intercept_connection u_b0/u_ff/D -cell GEN_BUF -instance u_stage_d_buf -net n_stage_d_buf
                write_design -output_file "{vg_file.as_posix()}" -banner "Stage D Gate"
                write_tsdb_data -design_id stage_d_v1
                write_design_checkpoint "{ckpt_file.as_posix()}"
                exit 0
                """,
                encoding="utf-8",
            )

            rc = agent_mama_main.tessent_main(
                ["-shell", "-dofile", str(do_script), "-logfile", str(log_file), "-replace"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(vg_file.is_file())
            self.assertTrue(ckpt_file.is_file())
            self.assertIn("uq_blk_leaf", vg_file.read_text(encoding="utf-8"))

            # Verify fresh patterns -scan session reads TSDB handoff cleanly
            with TessentShellRuntime() as sh_p2:
                sh_p2.session.set_screen_display(False)
                sh_p2.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context patterns -scan
                    read_liberty "{lib_file.as_posix()}"
                    read_design stage_d_top -design_id stage_d_v1
                    """
                )
                self.assertIn("u_b0/u_stage_d_buf", sh_p2.eval("get_name_list [get_instances -hierarchical]"))


if __name__ == "__main__":
    unittest.main()
