"""Phase 31 / Milestone M039 verification tests.

Verifies the ``.testproc`` / ``.proc`` Parser, Validator, Simulator & Generator:
- Parsing both Tessent ``=...end;`` and braced ``{...}`` syntax for ``timeplate``
  (``period``, ``force_pi``, ``measure_po``, ``pulse``, ``offset``), standard
  procedures (``test_setup``, ``load_unload``, ``shift``, ``capture``,
  ``seq_transparent``, ``test_end``, ``shadow_observe``), ``apply shift``,
  ``cycle``, ``call``, and Named Capture Procedures (``NCPs``).
- Timing & semantic verification (``validate_procfile`` / ``check_testproc_timing``)
  catching strobe-pulse overlap, period overflow, call cycles, and ``DesignIR``
  pin-direction mismatches (``PROC-001``..``PROC-004``).
- Cycle-accurate waveform simulation (``simulate_test_sequence`` / ``M039``)
  across multi-cycle ``test_setup -> load_unload -> ncp -> capture -> test_end``.
- ``DesignIR`` / ``.tcd`` -> ``.testproc`` synthesis and Tessent Shell Tcl execution.
"""

from __future__ import annotations

from array import array
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    DesignAbstraction,
    DesignIR,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ProcfileManager,
    ScanChain,
    ScanMode,
    format_procfile,
    generate_procfile_from_design,
    parse_procfile_text,
    simulate_procedure,
    simulate_test_sequence,
    validate_procfile,
)
from agent_mama.errors import ProcfileError, TessentModeError
from agent_mama.shell import TessentShellRuntime


_SAMPLE_TESTPROC = """
// Sample multi-timeplate & multi-procedure Tessent .testproc file
pin_constraint scan_mode 1;

timeplate tp_std =
  period 100;
  force_pi 0;
  measure_po 40;
  pulse clk 50 20 1;
  offset d_in 5;
end;

timeplate tp_fast {
  period 50;
  force_pi 0;
  measure_po 15;
  pulse clk 25 10 1;
}

procedure test_setup {
  timeplate tp_std;
  cycle {
    force clk 0;
    force rst_n 1;
    force se 0;
  }
}

procedure shift =
  timeplate tp_std;
  cycle {
    force se 1;
    force si0 X;
    measure so0 X;
    pulse clk;
  }
end;

procedure load_unload {
  timeplate tp_std;
  cycle {
    force clk 0;
    force se 1;
  }
  apply shift 4;
}

procedure capture {
  timeplate tp_std;
  cycle {
    force se 0;
    force _pi;
    measure _po;
    pulse clk;
  }
}

named_capture_procedure ncp_loc {
  timeplate tp_fast;
  cycle {
    force se 0;
    force _pi;
    pulse clk;
  }
  cycle {
    measure _po;
    pulse clk;
  }
}

procedure seq_transparent {
  timeplate tp_std;
  call test_setup;
  cycle {
    force se 0;
  }
}

procedure shadow_observe {
  timeplate tp_std;
  cycle {
    measure _po;
  }
}

procedure test_end {
  timeplate tp_std;
  cycle {
    force clk 0;
    force se 0;
  }
}
"""


def _build_proc_design() -> DesignIR:
    ports = {
        "clk": Port(name="clk", direction=PinDirection.INPUT),
        "rst_n": Port(name="rst_n", direction=PinDirection.INPUT),
        "se": Port(name="se", direction=PinDirection.INPUT),
        "si0": Port(name="si0", direction=PinDirection.INPUT),
        "d_in": Port(name="d_in", direction=PinDirection.INPUT),
        "scan_mode": Port(name="scan_mode", direction=PinDirection.INPUT),
        "so0": Port(name="so0", direction=PinDirection.OUTPUT),
    }
    nets = {p: Net(name=p) for p in ports}
    mod = ModuleDef(name="proc_top", abstraction=DesignAbstraction.GATE, ports=ports, nets=nets)
    ir = DesignIR(top_module="proc_top", modules={"proc_top": mod})
    ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
    ir.attributes["dft_signals"] = {"se": {"signal_type": "scan_enable", "active_polarity": 1}}
    return ir


class Phase31ProcfileEngineTests(unittest.TestCase):
    """Verify Phase 31 `.testproc` parser, validator, simulator (M039) & generator."""

    def test_parse_format_and_roundtrip_standard_and_ncp(self) -> None:
        doc = parse_procfile_text(_SAMPLE_TESTPROC, filename="sample.testproc")
        self.assertEqual(set(doc.timeplates.keys()), {"tp_std", "tp_fast"})
        self.assertEqual(
            set(doc.procedures.keys()),
            {"test_setup", "shift", "load_unload", "capture", "seq_transparent", "shadow_observe", "test_end"},
        )
        self.assertIn("ncp_loc", doc.capture_procedures)
        self.assertEqual(doc.pin_constraints["scan_mode"], "1")
        self.assertEqual(doc.timeplates["tp_std"].pulses["clk"].offset, 50.0)
        self.assertEqual(doc.timeplates["tp_std"].offsets["d_in"], 5.0)

        design = _build_proc_design()
        ok, issues = validate_procfile(doc, design=design, raise_on_error=True)
        self.assertTrue(ok)
        self.assertEqual(issues, [])

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "roundtrip.testproc"
            mgr = ProcfileManager()
            mgr.document = doc
            rendered = mgr.write_procfile(out_path, replace=True)
            self.assertIn("timeplate tp_std", rendered)
            self.assertIn("named_capture_procedure ncp_loc", rendered)

            # Overwrite protection without replace=True
            with self.assertRaises(ProcfileError) as err_over:
                mgr.write_procfile(out_path, replace=False)
            self.assertEqual(err_over.exception.code, "PROC-004")

            # Reload serialized file and re-verify
            mgr2 = ProcfileManager()
            reloaded = mgr2.read_procfile(out_path)
            self.assertEqual(set(reloaded.timeplates.keys()), set(doc.timeplates.keys()))
            self.assertEqual(set(reloaded.procedures.keys()), set(doc.procedures.keys()))
            self.assertEqual(set(reloaded.capture_procedures.keys()), {"ncp_loc"})
            self.assertTrue(validate_procfile(reloaded, design=design, raise_on_error=True)[0])

    def test_validation_timing_hazards_and_pin_directions(self) -> None:
        # 1) Syntax error returns PROC-001 with line span
        with self.assertRaises(ProcfileError) as err_syn:
            parse_procfile_text("timeplate tp_bad {\n  period 100;\n", filename="bad.testproc")
        self.assertEqual(err_syn.exception.code, "PROC-001")
        self.assertEqual(err_syn.exception.span.file, "bad.testproc")

        # 2) Measure-vs-pulse collision and pulse exceeding period raise PROC-002
        bad_timing = """
        timeplate tp_hazard {
          period 100;
          force_pi 0;
          measure_po 55;
          pulse clk 50 60 1;
        }
        """
        doc_hazard = parse_procfile_text(bad_timing)
        ok, msgs = validate_procfile(doc_hazard, raise_on_error=False)
        self.assertFalse(ok)
        self.assertTrue(any("exceeds period" in m for m in msgs))
        self.assertTrue(any("overlaps pulse" in m for m in msgs))
        with self.assertRaises(ProcfileError) as err_tim:
            validate_procfile(doc_hazard, raise_on_error=True)
        self.assertEqual(err_tim.exception.code, "PROC-002")

        # 3) Recursive call cycle, missing apply target, & wrong pin direction vs DesignIR raise PROC-003
        bad_sem = """
        timeplate tp0 { period 100; force_pi 0; measure_po 20; pulse clk 50 20; }
        procedure p_a {
          timeplate tp0;
          call p_b;
          cycle { force so0 1; measure d_in 0; }
        }
        procedure p_b {
          call p_a;
          apply missing_shift;
        }
        """
        doc_sem = parse_procfile_text(bad_sem)
        ok2, msgs2 = validate_procfile(doc_sem, design=_build_proc_design(), raise_on_error=False)
        self.assertFalse(ok2)
        joined = "\n".join(msgs2)
        self.assertIn("Recursive procedure call cycle", joined)
        self.assertIn("missing_shift", joined)
        self.assertIn("OUTPUT port 'so0'", joined)
        self.assertIn("INPUT-only port 'd_in'", joined)

    def test_m039_cycle_accurate_waveform_simulation(self) -> None:
        doc = parse_procfile_text(_SAMPLE_TESTPROC)
        doc.shift_constraints["rst_n"] = "1"
        doc.capture_constraints["d_in"] = "1"

        timeline = simulate_test_sequence(
            doc,
            sequence=("test_setup", "load_unload", "ncp_loc", "capture", "test_end"),
            shift_count=4,
            scan_in_vectors={"si0": "1011"},
            pi_vectors={"d_in": "0"},
        )
        # Cycles: test_setup(1) + load_unload preamble(1) + 4 shifts(4) + ncp_loc(2) + capture(1) + test_end(1) = 10
        self.assertEqual(timeline.cycle_count, 10)
        # Duration: 8 tp_std cycles (800ns) + 2 tp_fast cycles in ncp_loc (100ns) = 900ns
        self.assertAlmostEqual(timeline.total_duration_ns, 900.0, places=4)

        # Verify 4 shift cycles (indices 2, 3, 4, 5) carry exact scan-in bit sequence '1','0','1','1' & clock edges
        shift_cycles = timeline.cycles[2:6]
        self.assertEqual([c.end_pin_states["si0"] for c in shift_cycles], ["1", "0", "1", "1"])
        first_shift_events = shift_cycles[0].events
        self.assertTrue(any(e.pin == "clk" and e.action == "pulse_rise" and e.time_ns == 50.0 and e.value == "1" for e in first_shift_events))
        self.assertTrue(any(e.pin == "clk" and e.action == "pulse_fall" and e.time_ns == 70.0 and e.value == "0" for e in first_shift_events))
        self.assertTrue(any(e.pin == "so0" and e.action == "measure" and e.time_ns == 40.0 for e in first_shift_events))

        # Verify capture_constraints applied during ncp_loc (uses tp_fast 50ns period!)
        ncp_cycle0 = timeline.cycles[6]
        self.assertEqual(ncp_cycle0.period, 50.0)
        self.assertEqual(ncp_cycle0.end_pin_states["d_in"], "1")
        self.assertIn("clk", timeline.pin_history)
        self.assertGreater(len(timeline.pin_history["clk"]), 8)

        # Standalone single-procedure simulation sanity check
        cap_tl = simulate_procedure(doc, "capture", pi_vectors={"d_in": "1"})
        self.assertEqual(cap_tl.cycle_count, 1)
        self.assertEqual(cap_tl.cycles[0].end_pin_states["d_in"], "1")

    def test_tcd_to_procfile_synthesis_and_tcl_shell_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            proc_path = Path(tmpdir) / "proc_top.testproc"

            # Direct synthesis helper test
            design = _build_proc_design()
            modes = {
                "m0": ScanMode(
                    name="m0",
                    mode_enable={"scan_mode": "1"},
                    chains=[ScanChain(name="c0", scan_in="si0", scan_out="so0", scan_enable="se", element_gate_ids=array("I", [1, 2, 3]))],
                )
            }
            synth_doc = generate_procfile_from_design(design, scan_modes=modes, period=80.0)
            self.assertIn("gen_tp1", synth_doc.timeplates)
            self.assertEqual(synth_doc.timeplates["gen_tp1"].measure_po, 32.0)
            self.assertTrue(validate_procfile(synth_doc, design=design, raise_on_error=True)[0])

            # Pass 1: Tcl session synthesizes & writes .testproc in ANALYSIS>
            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.session.design = design
                sh1.session.scan_modes = modes
                sh1.eval("set_context dft -scan")

                # write_procfile forbidden in SETUP>
                with self.assertRaises(TessentModeError):
                    sh1.eval(f'write_procfile "{proc_path.as_posix()}" -replace')

                sh1.eval("set_system_mode analysis")
                # read_procfile forbidden outside SETUP>
                with self.assertRaises(TessentModeError):
                    sh1.eval(f'read_procfile "{proc_path.as_posix()}"')

                sh1.eval(f'write_procfile "{proc_path.as_posix()}" -period 80.0 -replace')
                self.assertTrue(proc_path.exists())
                self.assertEqual(sh1.eval("check_testproc_timing"), "PASS")

            # Pass 2: Fresh patterns -scan session reads & extends .testproc
            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.session.design = _build_proc_design()
                sh2.eval("set_context patterns -scan")
                loaded_list = sh2.eval(f'read_procfile "{proc_path.as_posix()}"')
                self.assertIn("load_unload", loaded_list)
                self.assertIn("shift", loaded_list)

                sh2.eval('add_timeplate tp_extra -period 40 -force_pi 0 -measure_po 12 -pulse {clk 20 10 1} -replace')
                self.assertIn("tp_extra", sh2.eval("report_timeplates"))

                sh2.eval('set_capture_procedure ncp_fast -timeplate tp_extra -body "cycle { force se 0; measure _po; pulse clk; }" -replace')
                self.assertIn("ncp_fast", sh2.eval("report_capture_procedures"))
                self.assertIn("ncp_fast", sh2.eval("report_procedures"))

                sh2.eval("add_shift_constraints rst_n 1")
                sh2.eval("add_capture_constraints scan_mode 1")
                sh2.eval("add_test_setup_sequences scan_mode 1")
                sh2.eval("set_occ_capture_cycles 4")
                self.assertEqual(sh2.eval("get_occ_capture_cycles"), "4")
                self.assertEqual(sh2.eval("validate_procfile"), "PASS")


if __name__ == "__main__":
    unittest.main()
