"""Phase 69 / Milestone M087 verification tests.

Verifies Native IEEE 1364 VCD Waveform Generator, Live Streamer & Indexed Slicer:
- ``encode_vcd_id``, ``parse_vcd_timescale_ps``, ``VcdStreamingRecorder``,
  ``build_vcd_index``, ``VcdIndexedReader``, ``slice_vcd_window``, and
  ``compare_vcd_files``.
- Control via ``+define+VCD`` / ``-store_simulation_waveforms on`` and
  ````ifdef VCD`` testbench emission.
- **M087:** Generated ``.vcd`` dumps capture all DUT ports, clocks, ``scan_en``,
  scan chains, and testbench compare strobes cleanly in both parallel & serial modes.
- Sparse checkpoint index (``.vcd.idx``) sub-linear window slicing across large runs.
- Shell VCD & Wave Generator commands: ``set_vcd_options``, ``get_vcd_options``,
  ``write_vcd``, ``compare_simulation_waveforms``, ``load_waveform_vcd``,
  ``add_waveform_signals``, ``remove_waveform_signals``, ``set_waveform_radix``,
  ``jump_waveform_time``, ``jump_waveform_mismatch``, ``add_waveform_cursor``,
  and ``clear_waveform_cursors``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_mama.core import GateType, load_generic_stdcell_library
from agent_mama.errors import SimulationError
from agent_mama.shell import TessentShellRuntime
from agent_mama.sim import (
    EventSimulationKernel,
    SimCircuit,
    VcdIndexedReader,
    VcdOptions,
    VcdStreamingRecorder,
    build_vcd_index,
    compare_vcd_files,
    encode_vcd_id,
    parse_vcd_timescale_ps,
    slice_vcd_window,
)


class Phase69VcdWriterTests(unittest.TestCase):
    """Verify IEEE 1364 VCD streaming, indexing, comparison, and M087 testbench coverage."""

    def test_vcd_id_encoding_timescale_and_errors(self) -> None:
        ids = [encode_vcd_id(i) for i in range(500)]
        self.assertEqual(ids[0], "!")
        self.assertEqual(ids[93], "~")
        self.assertEqual(ids[94], "!!")
        self.assertEqual(len(set(ids)), 500)

        self.assertEqual(parse_vcd_timescale_ps("1ps"), ("1ps", 1))
        self.assertEqual(parse_vcd_timescale_ps("1ns/10ps"), ("10ps", 10))
        self.assertEqual(parse_vcd_timescale_ps("1 ns"), ("1ns", 1000))
        with self.assertRaises(SimulationError) as ctx_ts:
            parse_vcd_timescale_ps("5fs")
        self.assertEqual(ctx_ts.exception.code, "SIM-030")

        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.vcd"
            bad.write_text("$timescale 1ps $end\n#0\n", encoding="utf-8")
            with self.assertRaises(SimulationError) as ctx_bad:
                build_vcd_index(bad)
            self.assertEqual(ctx_bad.exception.code, "SIM-030")

            with self.assertRaises(SimulationError) as ctx_miss:
                build_vcd_index(Path(td) / "missing.vcd")
            self.assertEqual(ctx_miss.exception.code, "SIM-404")

    def test_streaming_recorder_and_indexed_window_slicing_large_run(self) -> None:
        c = SimCircuit(name="large_stream_dut")
        clk = c.add_net("clk", is_pi=True)
        se = c.add_net("scan_en", is_pi=True)
        d = c.add_net("d", is_pi=True)
        q = c.add_net("q", is_po=True)
        c.add_node("u_ff0", GateType.DFF, hier_instance="u_ff0", input_net_ids=(d, clk), output_net_id=q)
        kernel = EventSimulationKernel(c)

        with tempfile.TemporaryDirectory() as td:
            vcd_path = Path(td) / "large_run.vcd"
            rec = VcdStreamingRecorder(
                vcd_path,
                top_module="large_stream_dut",
                options=VcdOptions(
                    timescale="1ps",
                    include_internal_nets=False,
                    index_stride=50,
                    write_sidecar_index=True,
                ),
            )
            rec.attach_kernel(
                kernel,
                port_names=("clk", "scan_en", "d", "q"),
                clock_nets=("clk",),
                scan_enable_nets=("scan_en",),
                chain_cells={"chain_0": [{"bit_idx": 0, "cell_name": "u_ff0", "q_net": "q"}]},
            )
            kernel.set_pi("clk", "0")
            kernel.set_pi("scan_en", "0")
            kernel.set_pi("d", "0")
            kernel.advance(10)

            # Simulate 1,500 clock cycles (= 3,000+ timestamps) toggling d each cycle
            for cyc in range(1500):
                rec.record_phase("CAPTURE", cyc % 128, kernel.now_ps)
                kernel.set_pi("d", str((cyc + 1) & 1))
                kernel.advance(5)
                kernel.set_pi("clk", "1")
                kernel.advance(10)
                kernel.set_pi("clk", "0")
                kernel.advance(10)
                rec.record_strobe(ok=True, mismatch=False, time_ps=kernel.now_ps, active=True)

            stats = rec.close(final_time_ps=kernel.now_ps)
            self.assertTrue(vcd_path.is_file())
            self.assertIsNotNone(stats.index_path)
            self.assertTrue(stats.index_path.is_file())
            self.assertGreater(stats.transition_count, 4000)
            self.assertGreater(stats.checkpoint_count, 20)

            vcd_text = vcd_path.read_text(encoding="utf-8")
            self.assertIn("$timescale 1ps $end", vcd_text)
            self.assertIn("$scope module dut $end", vcd_text)
            self.assertIn("$scope module scan_chains $end", vcd_text)
            self.assertIn("$scope module tb_strobes $end", vcd_text)
            self.assertIn("$enddefinitions $end", vcd_text)
            self.assertIn("$dumpvars", vcd_text)

            # Index reader loads sidecar cleanly and slices a narrow late window
            idx = build_vcd_index(vcd_path, use_sidecar=True)
            reader = VcdIndexedReader(vcd_path, index=idx)
            late_start = stats.final_time_ps - 500
            late_end = stats.final_time_ps - 200
            sl = reader.slice_window(
                late_start,
                late_end,
                signals=("dut.clk", "dut.scan_chains.chain_0.u_ff0_Q", "tb_strobes.tb_strobe_ok"),
            )
            self.assertEqual(sl.start_time_ps, late_start)
            self.assertEqual(sl.end_time_ps, late_end)
            self.assertTrue(all(late_start <= tr.time_ps <= late_end for tr in sl.transitions))
            self.assertGreater(len(sl.transitions), 10)
            # Sub-linear seek: scanned only a tiny fraction of total VCD bytes
            self.assertLess(sl.bytes_scanned, stats.bytes_written // 5)
            # Value lookup matches exact sliced window value
            self.assertIn(reader.get_signal_value_at("dut.scan_chains.chain_0.u_ff0_Q", late_end), ("0", "1"))
            self.assertEqual(reader.get_signal_value_at("tb_strobes.tb_strobe_ok", late_end), "1")

            # Direct convenience helper with max_points decimation check
            sl_cap = slice_vcd_window(vcd_path, 0, stats.final_time_ps, signals=("dut.clk",), max_points=25)
            self.assertTrue(sl_cap.truncated)
            self.assertEqual(len(sl_cap.transitions), 25)

    def test_m087_end_to_end_vcd_captures_ports_clocks_scan_en_chains_and_strobes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "p69_scan.v"
            dut_v.write_text(
                """
                module p69_scan(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
                  GEN_XOR2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_p = tmp / "p69_setup"
            tb_par = tmp / "tb_par.v"
            tb_ser = tmp / "tb_ser.v"
            vcd_par = tmp / "par_wave.vcd"
            vcd_ser = tmp / "ser_wave.vcd"

            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design p69_scan
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_p.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_p.with_suffix('.vg').as_posix()}"
                    set_current_design p69_scan
                    dofile "{setup_p.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_par.as_posix()}" -verilog -parallel -replace
                    write_patterns "{tb_ser.as_posix()}" -verilog -serial -replace
                    """
                )
                # Confirm Verilog testbench includes `ifdef VCD` block for external sims
                tb_text = tb_par.read_text(encoding="utf-8")
                self.assertIn("`ifdef VCD", tb_text)
                self.assertIn('$dumpfile("p69_scan.vcd")', tb_text)

                # 0) With VCD disabled (default), no VCD is produced
                rt2.eval(f'run_testbench_simulations "{tb_par.as_posix()}"')
                st_off = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_off["passed"])
                self.assertNotIn("vcd_path", st_off)

                # 1) Parallel VCD via -store_simulation_waveforms on
                rt2.eval(f'set_simulation_options -store_simulation_waveforms on -vcd_path "{vcd_par.as_posix()}"')
                out_par = rt2.eval(f'run_testbench_simulations "{tb_par.as_posix()}"')
                self.assertIn("no error between simulated and expected patterns", out_par)
                self.assertTrue(vcd_par.is_file())

                st_par = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertTrue(st_par["passed"])
                self.assertEqual(Path(st_par["vcd_path"]), vcd_par)
                self.assertGreater(st_par["vcd_stats"]["transition_count"], 10)

                idx_par = build_vcd_index(vcd_par)
                keys_par = set(idx_par.signal_keys())
                # Verify all M087 categories: DUT ports, clocks, scan_en, scan chains, compare strobes
                for req_sig in ("dut.a0", "dut.a1", "dut.y", "dut.clk", "dut.ts_se", "tb_strobes.tb_strobe_active", "tb_strobes.tb_strobe_ok", "tb_strobes.tb_mismatch"):
                    self.assertIn(req_sig, keys_par, msg=f"Missing required signal {req_sig} in VCD: {sorted(keys_par)}")
                chain_vars = idx_par.variables_by_role("scan_cell")
                self.assertEqual(len(chain_vars), 2)
                self.assertTrue(any("u_f0_Q" in v.signal_key for v in chain_vars))
                self.assertTrue(any("u_f1_Q" in v.signal_key for v in chain_vars))

                # Confirm tb_strobe_active pulsed 1 and tb_mismatch remained 0 across clean run
                r_par = VcdIndexedReader(vcd_par, index=idx_par)
                strobe_hits = r_par.find_transitions("tb_strobes.tb_strobe_active", value="1")
                self.assertGreater(len(strobe_hits), 0)
                mismatch_hits = r_par.find_transitions("tb_strobes.tb_mismatch", value="1")
                self.assertEqual(mismatch_hits, [])

                # 2) Serial VCD activated via +define+VCD plusarg while store_simulation_waveforms is off
                rt2.eval("set_simulation_options -store_simulation_waveforms off")
                out_ser = rt2.eval(
                    f'run_testbench_simulations "{tb_ser.as_posix()}" -plusargs "+define+VCD +VCD_PATH={vcd_ser.as_posix()}"'
                )
                self.assertIn("no error between simulated and expected patterns", out_ser)
                self.assertTrue(vcd_ser.is_file())
                idx_ser = build_vcd_index(vcd_ser)
                ser_keys = set(idx_ser.signal_keys())
                self.assertTrue(any("ts_si" in k for k in ser_keys))
                self.assertTrue(any("ts_so" in k for k in ser_keys))
                self.assertIn("dut.ts_se", ser_keys)
                self.assertEqual(len(idx_ser.variables_by_role("scan_cell")), 2)

                r_ser = VcdIndexedReader(vcd_ser, index=idx_ser)
                # Confirm clock and scan_en actually toggled cleanly during serial shift!
                clk_edges = r_ser.find_transitions("dut.clk", value="1")
                se_high = r_ser.find_transitions("dut.ts_se", value="1")
                self.assertGreater(len(clk_edges), 4)
                self.assertGreater(len(se_high), 0)

    def test_vcd_mismatch_strobe_compare_and_shell_waveform_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dut_v = tmp / "p69_cmp.v"
            dut_v.write_text(
                """
                module p69_cmp(clk, a0, a1, y);
                  input clk, a0, a1;
                  output y;
                  wire q0, q1;
                  GEN_DFF  u_f0 (.D(a0), .CK(clk), .Q(q0));
                  GEN_DFF  u_f1 (.D(a1), .CK(clk), .Q(q1));
                  GEN_AND2 u_y  (.A(q0), .B(q1), .Y(y));
                endmodule
                """,
                encoding="utf-8",
            )
            setup_p = tmp / "cmp_setup"
            tb_ok = tmp / "tb_ok.v"
            tb_bad = tmp / "tb_bad.v"
            vcd_gold = tmp / "gold.vcd"
            vcd_fail = tmp / "fail.vcd"

            with TessentShellRuntime() as rt:
                load_generic_stdcell_library(rt.cell_registry)
                rt.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{dut_v.as_posix()}"
                    set_current_design p69_cmp
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{setup_p.as_posix()}" -verilog -replace
                    """
                )

            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    set_context patterns -scan
                    read_verilog "{setup_p.with_suffix('.vg').as_posix()}"
                    set_current_design p69_cmp
                    dofile "{setup_p.with_suffix('.dofile').as_posix()}"
                    set_system_mode analysis -ignore_errors
                    create_faults
                    create_patterns -auto
                    write_patterns "{tb_ok.as_posix()}" -verilog -parallel -replace
                    write_patterns "{tb_bad.as_posix()}" -verilog -parallel -replace
                    """
                )
                # Shell VCD options + write_vcd on golden TB before mutating tb_bad.0.vec
                vopts = rt2.eval("set_vcd_options -timescale 10ps -include_internal_nets on -index_stride 32")
                self.assertIn("timescale=10ps", vopts)
                self.assertIn("internal_nets on", rt2.eval("get_vcd_options"))

                w_out = rt2.eval(f'write_vcd "{vcd_gold.as_posix()}"')
                self.assertIn("write_vcd wrote", w_out)
                self.assertTrue(vcd_gold.is_file())
                self.assertEqual(VcdIndexedReader(vcd_gold).find_transitions("tb_strobes.tb_mismatch", value="1"), [])

                # Inject an expected-PO bit flip in tb_bad.0.vec so compare strobe fails cleanly
                vec_bad = Path(f"{tb_bad}.0.vec")
                vec_lines = vec_bad.read_text(encoding="utf-8").splitlines()
                patched: list[str] = []
                flipped = False
                for raw_line in vec_lines:
                    s = raw_line.strip()
                    if s.startswith("PO_EXP ") and not flipped:
                        bit = s[7:].strip()
                        if bit and bit[-1] in ("0", "1"):
                            opp = "0" if bit.endswith("1") else "1"
                            patched.append(f"  PO_EXP {bit[:-1]}{opp}")
                            flipped = True
                        else:
                            patched.append(raw_line)
                    elif s.startswith("UNLOAD ") and not flipped:
                        parts = s.split(None, 2)
                        if len(parts) == 3 and parts[2][-1] in ("0", "1"):
                            opp = "0" if parts[2].endswith("1") else "1"
                            patched.append(f"  UNLOAD {parts[1]} {parts[2][:-1]}{opp}")
                            flipped = True
                        else:
                            patched.append(raw_line)
                    else:
                        patched.append(raw_line)
                self.assertTrue(flipped)
                vec_bad.write_text("\n".join(patched) + "\n", encoding="utf-8")

                # Run failing TB with -vcd -vcd_path
                rt2.eval(f'run_testbench_simulations "{tb_bad.as_posix()}" -vcd -vcd_path "{vcd_fail.as_posix()}"')
                st_fail = json.loads(rt2.eval("check_testbench_simulations -get_status_dictionary"))
                self.assertFalse(st_fail["passed"])
                self.assertTrue(vcd_fail.is_file())
                self.assertGreater(len(VcdIndexedReader(vcd_fail).find_transitions("tb_strobes.tb_mismatch", value="1")), 0)

                # Verify compare_simulation_waveforms catches tb_mismatch divergence
                cmp_res = json.loads(
                    rt2.eval(
                        f'compare_simulation_waveforms "{vcd_gold.as_posix()}" "{vcd_fail.as_posix()}" -json'
                    )
                )
                self.assertFalse(cmp_res["matched"])
                self.assertIsNotNone(cmp_res["first_mismatch_time_ps"])

                cmp_same = compare_vcd_files(vcd_gold, vcd_gold)
                self.assertTrue(cmp_same.matched)

                # Wave Generator commands end-to-end
                ld_out = rt2.eval(f'load_waveform_vcd "{vcd_fail.as_posix()}"')
                self.assertIn("load_waveform_vcd loaded", ld_out)
                self.assertIn("add_waveform_signals added", rt2.eval('add_waveform_signals -signals "dut.clk tb_strobes.tb_mismatch"'))
                self.assertIn("radix=hex", rt2.eval("set_waveform_radix -radix hex -signal tb_strobes.tb_pattern_id"))

                jump_mm = json.loads(rt2.eval("jump_waveform_mismatch -window_ps 500 -json"))
                self.assertIn("mismatch_time_ps", jump_mm)
                jump_t = json.loads(rt2.eval(f"jump_waveform_time {jump_mm['mismatch_time_ps']} -window_ps 400 -json"))
                self.assertLessEqual(jump_t["start_time_ps"], jump_mm["mismatch_time_ps"])

                self.assertIn("placed at t=100ps", rt2.eval("add_waveform_cursor 100 -name c1"))
                self.assertIn("delta=150ps", rt2.eval("add_waveform_cursor 250 -name c2"))
                self.assertIn("cleared 2 cursor", rt2.eval("clear_waveform_cursors"))
                self.assertIn("removed 1 signal", rt2.eval('remove_waveform_signals -signals "dut.clk"'))


if __name__ == "__main__":
    unittest.main()
