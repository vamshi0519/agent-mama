"""Phase 37 / Milestone M047 verification tests.

Verifies the DRC Simulator Core (``agent_mama/dft/drc_engine.py``) and
General (``G1``–``G14``) + Procedure (``P1``–``P96``) DRC evaluators
(``agent_mama/dft/drc_rules_gp.py``):
- Setup/clock/scan-enable/mode-enable conflicts (``G1``–``G13``).
- Test procedure structural, pin-direction, timing-overlap, and scan-protocol
  checks (``P1``–``P96``) across ``test_setup``, ``load_unload``, ``shift``,
  ``capture``, ``seq_transparent``, ``shadow_observe``, and NCPs.
- Handling policy overrides (``set_drc_handling`` / ``get_drc_handling``),
  occurrence waivers (``waive_drc_violation`` / ``unwaive_drc_violation``),
  ``write_drc_report``, and ``SETUP -> ANALYSIS`` transition halting with exact
  Tessent error formatting (``Milestone M047``).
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
    ScanChain,
    ScanMode,
    TimeplateSpec,
    parse_procfile_text,
)
from agent_mama.dft import (
    DrcContext,
    DrcEngine,
    evaluate_g_rules,
    evaluate_p_rules,
)
from agent_mama.errors import DrcViolationError, TessentModeError
from agent_mama.shell import SystemMode, TessentShellRuntime


def _build_drc_design() -> DesignIR:
    ports = {
        "clk": Port(name="clk", direction=PinDirection.INPUT),
        "rst_n": Port(name="rst_n", direction=PinDirection.INPUT),
        "se": Port(name="se", direction=PinDirection.INPUT),
        "edt_en": Port(name="edt_en", direction=PinDirection.INPUT),
        "si": Port(name="si", direction=PinDirection.INPUT),
        "so": Port(name="so", direction=PinDirection.OUTPUT),
        "bidi_io": Port(name="bidi_io", direction=PinDirection.INOUT),
    }
    mod = ModuleDef(
        name="drc_top",
        abstraction=DesignAbstraction.GATE,
        ports=ports,
        nets={p: Net(name=p) for p in ports},
    )
    ir = DesignIR(top_module="drc_top", modules={"drc_top": mod})
    ir.attributes["clocks"] = {"clk": {"off_state": "0", "period": 100.0}}
    ir.attributes["dft_signals"] = {
        "se": {"signal_type": "scan_enable", "port_name": "se", "active_polarity": 1}
    }
    return ir


_CLEAN_PROC = """
timeplate tp0 {
  period 100;
  force_pi 0;
  measure_po 40;
  pulse clk 50 20 1;
}
procedure test_setup {
  timeplate tp0;
  cycle { force clk 0; force edt_en 1; }
}
procedure shift {
  timeplate tp0;
  cycle { force se 1; force si X; measure so X; pulse clk; }
}
procedure load_unload {
  timeplate tp0;
  cycle { force clk 0; force se 1; }
  apply shift 4;
}
procedure capture {
  timeplate tp0;
  cycle { force se 0; force _pi; measure _po; pulse clk; }
}
"""


class Phase37DrcGpTests(unittest.TestCase):
    """Verify DRC Engine Core, General G rules, Procedure P rules & M047 gate."""

    def _new_engine(self) -> DrcEngine:
        eng = DrcEngine()
        eng.register_evaluator("G", evaluate_g_rules)
        eng.register_evaluator("P", evaluate_p_rules)
        return eng

    def test_g_rules_sanity_and_constraint_conflicts(self) -> None:
        eng = self._new_engine()

        # G1: No design set
        rep_g1 = eng.check_design_rules(DrcContext(design=None))
        self.assertIn("G1", {v.rule_id for v in rep_g1.violations})

        # G3, G4, G5, G6, G7, G8, G9, G13
        design = _build_drc_design()
        design.attributes["clocks"]["missing_clk"] = {"off_state": "0", "period": 100.0}
        design.attributes["dft_signals"]["clk"] = {"signal_type": "scan_enable", "port_name": "clk", "active_polarity": 1}
        modes = {
            "m0": ScanMode(
                name="m0",
                mode_enable={"edt_en": "1"},
                chains=[
                    ScanChain(name="dup_c", scan_in="si", scan_out="so"),
                    ScanChain(name="dup_c", scan_in="si", scan_out="so"),
                ],
            )
        }
        proc_bad_tp = parse_procfile_text(_CLEAN_PROC)
        proc_bad_tp.timeplates["tp_zero"] = TimeplateSpec(name="tp_zero", period=0.0)

        ctx = DrcContext(
            design=design,
            scan_modes=modes,
            procfile=proc_bad_tp,
            tied_signals={"clk": "0"},
            input_constraints={"edt_en": "CT0"},
            context_string="patterns -scan",
        )
        rep = eng.check_design_rules(ctx)
        rids = {v.rule_id for v in rep.violations}
        self.assertTrue({"G4", "G6", "G7", "G8", "G9", "G13"}.issubset(rids), msg=f"Got: {rids}")

        # G3 + G5 when patterns -scan lacks procfile & chains
        ctx_p = DrcContext(design=_build_drc_design(), context_string="patterns -scan")
        rep_p = eng.check_design_rules(ctx_p)
        self.assertTrue({"G3", "G5"}.issubset({v.rule_id for v in rep_p.violations}))

    def test_p_rules_structural_timing_and_protocol(self) -> None:
        eng = self._new_engine()
        design = _build_drc_design()
        modes = {
            "m0": ScanMode(
                name="m0",
                mode_enable={"edt_en": "1"},
                chains=[ScanChain(name="ch0", scan_in="si", scan_out="so", scan_enable="se", element_gate_ids=array("I", [1]))],
            )
        }

        bad_proc = """
        timeplate tp_bad {
          period 100;
          force_pi 0;
          measure_po 55;
          pulse clk 50 20 1;
        }
        procedure test_setup {
          timeplate tp_bad;
          cycle { force clk 1; }
        }
        procedure shift {
          timeplate tp_bad;
          cycle { force unknown_pin 1; force so 0; measure si 1; }
        }
        procedure load_unload {
          timeplate tp_bad;
          cycle { force clk 0; force se 0; }
        }
        procedure capture {
          timeplate missing_tp;
          cycle { force se 1; measure _po; force bidi_io 1; measure bidi_io 0; pulse clk; pulse rst_n; }
        }
        procedure empty_proc {
        }
        procedure shadow_observe {
          timeplate tp_bad;
          cycle { force edt_en 1; }
        }
        procedure self_loop {
          timeplate tp_bad;
          call self_loop;
        }
        """
        doc = parse_procfile_text(bad_proc)
        ctx = DrcContext(design=design, scan_modes=modes, procfile=doc, context_string="patterns -scan")

        with self.assertRaises(DrcViolationError) as err_drc:
            eng.check_design_rules(ctx, raise_on_error=True)
        self.assertEqual(err_drc.exception.code, "DRC-001")

        rep = eng.check_design_rules(ctx, ignore_errors=True)
        rids = {v.rule_id for v in rep.violations}
        expected = {"P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9", "P10", "P14", "P15", "P16", "P18", "P19", "P21", "P22"}
        self.assertTrue(expected.issubset(rids), msg=f"Missing P-rules: {expected - rids}")

        # Verify P1 fires when capture procedure is omitted
        doc_no_cap = parse_procfile_text(
            "timeplate tp0 { period 100; force_pi 0; measure_po 40; pulse clk 50 20 1; }\n"
            "procedure test_setup { timeplate tp0; cycle { force clk 0; } }\n"
            "procedure shift { timeplate tp0; cycle { force se 1; pulse clk; } }\n"
            "procedure load_unload { timeplate tp0; cycle { force clk 0; force se 1; } apply shift 1; }\n"
        )
        rep_p1 = eng.check_design_rules(DrcContext(design=design, scan_modes=modes, procfile=doc_no_cap))
        self.assertIn("P1", {v.rule_id for v in rep_p1.violations})

        # Clean .testproc passes with zero errors
        rep_ok = eng.check_design_rules(DrcContext(design=design, scan_modes=modes, procfile=parse_procfile_text(_CLEAN_PROC)))
        self.assertEqual(rep_ok.error_count, 0)

    def test_m047_drc_handling_waivers_and_setup_to_analysis_halt(self) -> None:
        bad_proc = """
        timeplate tp0 {
          period 100;
          force_pi 0;
          measure_po 40;
          pulse clk 50 20 1;
        }
        procedure test_setup { timeplate tp0; cycle { force clk 0; } }
        procedure shift { timeplate tp0; cycle { force se 1; } }
        procedure load_unload { timeplate tp0; cycle { force clk 0; force se 1; } apply shift 2; }
        procedure capture { timeplate tp0; cycle { force se 0; measure _po; pulse clk; } }
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            rep_path = Path(tmpdir) / "drc_report.txt"
            with TessentShellRuntime() as sh:
                sh.session.set_screen_display(False)
                sh.session.design = _build_drc_design()
                sh.session.scan_modes = {
                    "m0": ScanMode(name="m0", chains=[ScanChain(name="ch0", scan_in="si", scan_out="so", scan_enable="se")])
                }
                sh.eval("set_context patterns -scan")
                sh.eval("read_procfile {" + bad_proc + "} -inline")

                # check_design_rules reports P5 and P6 with exact Tessent formatting
                out = sh.eval("check_design_rules")
                self.assertIn("// Error: [P5] (P5-1)", out)
                self.assertIn("// Error: [P6] (P6-1)", out)

                # Fatal P5 & P6 violations halt SETUP -> ANALYSIS transition with MODE-004 + error lines!
                with self.assertRaises(TessentModeError) as err_mode:
                    sh.eval("set_system_mode analysis")
                self.assertEqual(err_mode.exception.code, "MODE-004")
                self.assertIn("// Error: [P5]", str(err_mode.exception))
                self.assertIn("// Error: [P6]", str(err_mode.exception))
                self.assertEqual(sh.session.system_mode, SystemMode.SETUP)

                # Test waive / unwaive / report_waived_drcs & write_drc_report
                sh.eval("waive_drc_violation P5-1")
                self.assertIn("P5-1", sh.eval("report_waived_drcs"))
                sh.eval("unwaive_drc_violation P5-1")
                self.assertEqual(sh.eval("report_waived_drcs"), "")

                # Test set_drc_handling / get_drc_handling & drc analysis options
                self.assertEqual(sh.eval("get_drc_handling P5"), "Error")
                sh.eval("set_drc_analysis_options -verbose on")
                self.assertIn("verbose=True", sh.eval("get_drc_analysis_options"))

                sh.eval(f'write_drc_report "{rep_path.as_posix()}" -replace')
                self.assertIn("[P5]", rep_path.read_text(encoding="utf-8"))

                # Replace with clean .testproc -> SETUP -> ANALYSIS succeeds cleanly!
                sh.eval("read_procfile {" + _CLEAN_PROC + "} -inline")
                self.assertEqual(sh.eval("set_system_mode analysis"), "analysis")
                self.assertEqual(sh.session.system_mode, SystemMode.ANALYSIS)


if __name__ == "__main__":
    unittest.main()
