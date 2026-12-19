"""Phase 56 / Milestone M070 verification tests.

Verifies At-Speed Transition Delay ATPG Engine & SDC Exception Masking
(``agent_mama/atpg/transition_atpg.py``, ``atpg_engine.py``, ``shell/dispatcher.py``):
- **Launch-on-Capture (`LOC` / Broadside):** ``PatternType.LOC_TRANSITION`` 2-cycle
  ``V1 -> V2`` pattern synthesis & simulation for ``STR`` / ``STF`` faults.
- **Launch-on-Shift (`LOS` / ``set_skewed_load on``):** ``PatternType.LOS_TRANSITION``
  1-bit shift launch reaching transition states unreachable under functional ``LOC``.
- **`set_transition_holdpi` & Named Capture Procedures (`NCP`):** Constant PI hold
  enforcement across ``V1``/``V2`` and capture procedure metadata binding.
- **SDC Exception Masking (`read_sdc`, `add_false_paths`, `add_multicycle_paths`):**
  Strobe masking of false-path and multicycle-path capture endpoints preventing
  false ``DS`` credits (classifying exception-only faults cleanly as ``FaultClass.AU_TC``).
- **Milestone M070**: Both LOC and LOS transition ATPG generate valid 2-cycle
  delay patterns and respect SDC exception masking.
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
    TransitionAtpgOptions,
    simulate_transition_patterns,
)
from agent_mama.core import (
    FaultClass,
    FaultType,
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


def _build_loc_vs_los_scan_circuit() -> tuple[FlatModel, ScanMode]:
    """2-flop chain where ``ff1`` captures constant ``0`` functionally (blocking ``1`` launch in LOC),
    while ``LOS`` shifts ``ff0(t=0)`` directly into ``ff1(t=1)`` so ``(ff0=0, ff1=1)`` launches cleanly!
    """
    fm = FlatModel(design_name="loc_los_top")
    clk = fm.add_gate(GateType.PI, "clk", hier_pin="clk")
    si = fm.add_gate(GateType.PI, "si", hier_pin="si")
    d0 = fm.add_gate(GateType.PI, "d0", hier_pin="d0")
    t0 = fm.add_gate(GateType.TIE0, "tie_zero")

    # ff0 functional D = d0; ff1 functional D = 0 (cannot launch ff1=1 in LOC!)
    ff0 = fm.add_gate(GateType.DFF, "u_ff0", fanins=(clk, d0), hier_instance="u_ff0", hier_pin="u_ff0/Q")
    ff1 = fm.add_gate(GateType.DFF, "u_ff1", fanins=(clk, t0), hier_instance="u_ff1", hier_pin="u_ff1/Q")

    # Downstream cone requiring ff1=1 (e.g., INV(ff0) & ff1 -> STR on u_and/Y)
    inv0 = fm.add_gate(GateType.INV, "u_inv0", fanins=(ff0,), hier_instance="u_inv0", hier_pin="u_inv0/Y")
    g_and = fm.add_gate(GateType.AND, "u_and", fanins=(inv0, ff1), hier_instance="u_and", hier_pin="u_and/Y")
    g_obs = fm.add_gate(GateType.AND, "u_obs", fanins=(d0, ff0), hier_instance="u_obs", hier_pin="u_obs/Y")

    fm.add_gate(GateType.PO, "y_los", fanins=(g_and,), hier_pin="y_los")
    fm.add_gate(GateType.PO, "y_loc", fanins=(g_obs,), hier_pin="y_loc")
    fm.rebuild_fanouts()

    sm = ScanMode(
        name="internal",
        chains=[ScanChain(name="chain_0", scan_in="si", scan_out="ff1", element_gate_ids=[ff0, ff1])],
    )
    return fm, sm


class Phase56TransitionAtpgTests(unittest.TestCase):
    """Verify M070 LOC & LOS 2-cycle transition ATPG, holdpi/NCP, and SDC masking."""

    def test_m070_loc_vs_los_transition_generation_and_verification(self) -> None:
        fm, sm = _build_loc_vs_los_scan_circuit()

        # 1) LOC cannot set ff1(V2)=1 since functional ff1.D is tied 0 -> u_and/Y STR is unreachable in LOC!
        f_loc, _ = FaultManager(FaultManagerOptions(fault_type="transition", fault_mode="full")).create_faults(fm)
        eng_loc = AtpgEngine(
            AtpgOptions(
                transition=TransitionAtpgOptions(mode="loc", skewed_load=False, x_fill_mode="0", seed=3)
            )
        )
        rep_loc = eng_loc.create_patterns(
            fm,
            f_loc,
            design_name="loc_los_top",
            scan_modes=[sm],
            clock_off_states={"clk": "0"},
            fault_type="transition",
        )
        self.assertIsNotNone(rep_loc.transition_result)
        self.assertEqual(rep_loc.progress_rows[-1].stage, "LOC-Trans")
        u_and_str_loc = [f for f in f_loc if f.hier_pin == "u_and/Y" and f.fault_type == FaultType.STR]
        self.assertEqual(len(u_and_str_loc), 1)
        self.assertNotEqual(u_and_str_loc[0].fault_class, FaultClass.DS)
        self.assertTrue(
            all(p.pattern_type == PatternType.LOC_TRANSITION and p.cycles == 2 for p in rep_loc.transition_result.patterns)
        )

        # 2) LOS (skewed_load=True) shifts ff0(V1)=1 -> ff1(V2)=1 and si=0 -> ff0(V2)=0: detects u_and/Y STR!
        f_los, _ = FaultManager(FaultManagerOptions(fault_type="transition", fault_mode="full")).create_faults(fm)
        eng_los = AtpgEngine(
            AtpgOptions(
                transition=TransitionAtpgOptions(mode="los", skewed_load=True, x_fill_mode="0", seed=3)
            )
        )
        rep_los = eng_los.create_patterns(
            fm,
            f_los,
            design_name="loc_los_top",
            scan_modes=[sm],
            clock_off_states={"clk": "0"},
            fault_type="transition",
        )
        self.assertIsNotNone(rep_los.transition_result)
        self.assertEqual(rep_los.progress_rows[-1].stage, "LOS-Trans")
        u_and_str_los = [f for f in f_los if f.hier_pin == "u_and/Y" and f.fault_type == FaultType.STR]
        self.assertEqual(u_and_str_los[0].fault_class, FaultClass.DS)
        self.assertTrue(
            all(
                p.pattern_type == PatternType.LOS_TRANSITION and p.cycles == 2 and len(p.frames) == 2
                for p in rep_los.transition_result.patterns
            )
        )

        # Re-verify emitted LOS patterns through independent Pattern serialization + simulate_transition_patterns
        reloaded = [Pattern.from_dict(p.to_dict()) for p in rep_los.transition_result.patterns]
        f_chk, _ = FaultManager(FaultManagerOptions(fault_type="transition", fault_mode="full")).create_faults(fm)
        sim_chk = simulate_transition_patterns(fm, f_chk, reloaded, scan_modes=[sm])
        u_and_chk = [f for f in f_chk if f.hier_pin == "u_and/Y" and f.fault_type == FaultType.STR]
        self.assertEqual(u_and_chk[0].fault_class, FaultClass.DS)
        self.assertGreater(sim_chk.detected_ds, 0)

    def test_m070_transition_holdpi_ncp_and_sdc_exception_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vp = tmp / "trans_sdc.v"
            vp.write_text(
                """
                module trans_sdc(clk, a, b, fp_in, mc_in, y_fast, y_fp, y_mc);
                  input clk, a, b, fp_in, mc_in;
                  output y_fast, y_fp, y_mc;
                  wire w_fast, q_fast, w_fp, q_fp, w_mc, q_mc;
                  GEN_AND2 u_fast (.A(a), .B(b), .Y(w_fast));
                  GEN_DFF  u_ff_f (.D(w_fast), .CK(clk), .Q(q_fast));
                  GEN_AND2 u_outf (.A(q_fast), .B(b), .Y(y_fast));

                  GEN_AND2 u_fp_g (.A(fp_in), .B(a), .Y(w_fp));
                  GEN_DFF  u_ff_fp(.D(w_fp), .CK(clk), .Q(q_fp));
                  GEN_BUF  u_ob_fp(.A(q_fp), .Y(y_fp));

                  GEN_AND2 u_mc_g (.A(mc_in), .B(b), .Y(w_mc));
                  GEN_DFF  u_ff_mc(.D(w_mc), .CK(clk), .Q(q_mc));
                  GEN_BUF  u_ob_mc(.A(q_mc), .Y(y_mc));
                endmodule
                """,
                encoding="utf-8",
            )
            sdc_path = tmp / "timing.sdc"
            sdc_path.write_text(
                """
                create_clock -name clk -period 10 [get_ports clk]
                set_false_path -from [get_pins u_ff_fp/Q] -to [get_ports y_fp]
                set_multicycle_path 2 -setup -from [get_pins u_ff_mc/Q] -to [get_ports y_mc]
                """,
                encoding="utf-8",
            )
            atpg_base = tmp / "m070_atpg"

            # Stage G scan insertion
            with TessentShellRuntime() as rt1:
                load_generic_stdcell_library(rt1.cell_registry)
                rt1.eval(
                    f"""
                    set_context dft -scan
                    read_verilog "{vp.as_posix()}"
                    set_current_design trans_sdc
                    add_clocks 0 clk -period 100
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -scan on
                    write_atpg_setup "{atpg_base.as_posix()}" -verilog -replace
                    """
                )

            # Stage H: Transition LOC with SDC masking + NCP + holdpi
            with TessentShellRuntime() as rt2:
                load_generic_stdcell_library(rt2.cell_registry)
                rt2.eval(
                    f"""
                    read_verilog "{(tmp / 'm070_atpg.vg').as_posix()}"
                    set_current_design trans_sdc
                    dofile "{(tmp / 'm070_atpg.dofile').as_posix()}"
                    read_sdc "{sdc_path.as_posix()}"
                    set_fault_type transition
                    set_skewed_load off
                    set_transition_holdpi on
                    set_capture_procedure ncp_fast -timeplate tp1
                    set_system_mode analysis -ignore_errors
                    create_faults
                    """
                )
                self.assertEqual(rt2.eval("get_fault_type"), "transition")
                self.assertEqual(rt2.eval("get_skewed_load"), "off")
                self.assertEqual(rt2.eval("get_transition_holdpi"), "on")
                self.assertEqual(rt2.eval("get_atpg_transition_mode"), "loc")
                sdc_mask_rep = rt2.eval("get_atpg_sdc_masking")
                self.assertIn("false_path", sdc_mask_rep)
                self.assertIn("multicycle_path", sdc_mask_rep)
                self.assertEqual(rt2.eval("get_atpg_launch_capture_ratio"), "1")
                self.assertIn("ncp_fast", rt2.eval("report_capture_procedures"))

                with self.assertRaises(TessentCommandError):
                    rt2.eval("set_skewed_load invalid_mode")

                prog = rt2.eval("create_patterns -auto")
                self.assertIn("LOC-Trans", prog)
                self.assertIn("Transition ATPG:", prog)

                # Under holdpi=on, V1.pi_values MUST match V2.pi_values on every LOC/LOS pattern!
                tr_pats = [p for p in rt2.session.pattern_set.patterns if p.pattern_type == PatternType.LOC_TRANSITION]
                self.assertGreater(len(tr_pats), 0)
                for p in tr_pats:
                    self.assertEqual(p.procedure_name, "ncp_fast")
                    self.assertEqual(p.frames[0]["pi_values"], p.frames[1]["pi_values"])

                # With false_path + multicycle_path loaded, AU.TC must appear on exception-masked paths,
                # and fast path u_outf still achieves DS detection!
                fp_classes = {f.fault_class for f in rt2.session.faults if "u_ob_fp" in f.hier_pin}
                mc_classes = {f.fault_class for f in rt2.session.faults if "u_ob_mc" in f.hier_pin}
                fast_classes = {f.fault_class for f in rt2.session.faults if "u_outf" in f.hier_pin}
                self.assertIn(FaultClass.AU_TC, fp_classes | mc_classes)
                self.assertNotIn(FaultClass.DS, fp_classes)
                self.assertNotIn(FaultClass.DS, mc_classes)
                self.assertIn(FaultClass.DS, fast_classes)

                # Clearing SDC exceptions & holdpi unlocks DS on previously masked cones!
                rt2.eval("set_system_mode setup -force; reset_sdc; set_transition_holdpi off; set_skewed_load on; set_system_mode analysis -ignore_errors")
                self.assertEqual(rt2.eval("get_atpg_transition_mode"), "los")
                rt2.eval("delete_faults; create_faults")
                prog_los = rt2.eval("create_patterns -auto")
                self.assertIn("LOS-Trans", prog_los)
                fp_after = {f.fault_class for f in rt2.session.faults if "u_ob_fp" in f.hier_pin}
                mc_after = {f.fault_class for f in rt2.session.faults if "u_ob_mc" in f.hier_pin}
                self.assertIn(FaultClass.DS, fp_after)
                self.assertIn(FaultClass.DS, mc_after)

                # Verify standalone simulate_patterns dispatches transition simulator cleanly
                rt2.eval("delete_faults; create_faults")
                sim_tr = rt2.eval("simulate_patterns -source internal")
                self.assertIn("transition", sim_tr)
                self.assertIn("DS+=", sim_tr)


if __name__ == "__main__":
    unittest.main()
