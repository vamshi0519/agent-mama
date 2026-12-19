"""Phase 49 / Milestone M061 verification tests.

Verifies ATPG Setup, .tcd, .testproc, ScanDEF & TSDB Emission:
- ``write_atpg_setup <base>`` (<base>.dofile with ``tessent_scan_setup <mode>``,
  <base>.testproc, per-mode .testproc, <base>.tcd, <base>_verify.dofile).
- ``write_scan_order`` (.scandef) and ``write_scan_setup`` replayable script.
- ``insert_test_logic -write_in_tsdb on`` persisting full TSDB collateral
  (.vg, .v_interface, .tcd, .scandef, .testproc, .icl, .pdl, .sdc, .tsdb_info).
- Milestone M061: Immediate downstream ``patterns -scan`` loading via
  ``dofile <base>.dofile``, ``tessent_scan_setup <mode>``, ``import_scan_mode``,
  and TSDB ``read_design`` with clean DRC & chain trace verification.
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
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell import TessentShellRuntime


def _build_mc_reset_design() -> DesignIR:
    top = ModuleDef(
        name="mc_top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk1": Port("clk1", PinDirection.INPUT),
            "clk2": Port("clk2", PinDirection.INPUT),
            "rst_n": Port("rst_n", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "dout": Port("dout", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk1", "clk2", "rst_n", "din", "dout", "q0", "q1", "q2")},
        instances={
            "u0": Instance("u0", "GEN_DFF_R", connections={"D": (BitRef("din"),), "CK": (BitRef("clk1"),), "RN": (BitRef("rst_n"),), "Q": (BitRef("q0"),)}),
            "u1": Instance("u1", "GEN_DFF_R", connections={"D": (BitRef("q0"),), "CK": (BitRef("clk1"),), "RN": (BitRef("rst_n"),), "Q": (BitRef("q1"),)}),
            "u2": Instance("u2", "GEN_DFF_R", connections={"D": (BitRef("q1"),), "CK": (BitRef("clk2"),), "RN": (BitRef("rst_n"),), "Q": (BitRef("q2"),)}),
            "u3": Instance("u3", "GEN_DFF_R", connections={"D": (BitRef("q2"),), "CK": (BitRef("clk2"),), "RN": (BitRef("rst_n"),), "Q": (BitRef("dout"),)}),
        },
    )
    return DesignIR(top_module="mc_top", modules={"mc_top": top})


def _build_multimode_design() -> DesignIR:
    top = ModuleDef(
        name="mm_chip",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port("clk", PinDirection.INPUT),
            "din": Port("din", PinDirection.INPUT),
            "dout": Port("dout", PinDirection.OUTPUT),
        },
        nets={n: Net(n) for n in ("clk", "din", "dout", "q0", "q1", "q2")},
        instances={
            "u0": Instance("u0", "GEN_DFF", connections={"D": (BitRef("din"),), "CK": (BitRef("clk"),), "Q": (BitRef("q0"),)}),
            "u1": Instance("u1", "GEN_DFF", connections={"D": (BitRef("q0"),), "CK": (BitRef("clk"),), "Q": (BitRef("q1"),)}),
            "u2": Instance("u2", "GEN_DFF", connections={"D": (BitRef("q1"),), "CK": (BitRef("clk"),), "Q": (BitRef("q2"),)}),
            "u3": Instance("u3", "GEN_DFF", connections={"D": (BitRef("q2"),), "CK": (BitRef("clk"),), "Q": (BitRef("dout"),)}),
        },
    )
    return DesignIR(top_module="mm_chip", modules={"mm_chip": top})


class Phase49AtpgSetupTests(unittest.TestCase):
    """Verify write_atpg_setup, ScanDEF, write_scan_setup, TSDB & M061 ATPG handoff."""

    def _new_rt(self, design: DesignIR | None = None) -> TessentShellRuntime:
        rt = TessentShellRuntime()
        load_generic_stdcell_library(rt.cell_registry)
        if design is not None:
            rt.session.design = design
        return rt

    def test_m061_single_mode_atpg_setup_tsdb_and_downstream_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tsdb_dir = tmp / "tsdb_outdir"
            atpg_base = tmp / "mc_atpg"
            vg_path = tmp / "mc_scanned.vg"
            scandef_path = tmp / "mc_order.scandef"
            scan_setup_path = tmp / "scan_setup.do"

            # 1. Scan insertion + TSDB + collateral generation
            with self._new_rt(_build_mc_reset_design()) as rt1:
                rt1.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context dft -scan
                    add_clocks 0 clk1 -period 100 -shift -capture
                    add_clocks 0 clk2 -period 100 -shift -capture
                    add_async_reset_signals 1 rst_n
                    set_scan_enable se -polarity 1
                    set_scan_insertion_options -chain_count 1
                    set_system_mode analysis -ignore_errors
                    insert_test_logic -write_in_tsdb on -design_id scan_v1
                    write_design -output_file "{vg_path.as_posix()}" -replace
                    write_atpg_setup "{atpg_base.as_posix()}" -scandef -verilog -design_id scan_v1
                    write_scan_order "{scandef_path.as_posix()}" -order ordered -replace
                    write_scan_setup "{scan_setup_path.as_posix()}" -replace
                    """
                )

                # Overwrite guard rejects second call without -replace
                with self.assertRaises(TessentCommandError):
                    rt1.eval(f'write_atpg_setup "{atpg_base.as_posix()}"')
                rt1.eval(f'write_atpg_setup "{atpg_base.as_posix()}" -scandef -verilog -design_id scan_v1 -replace')

            # Verify TSDB directory contains complete collateral including .testproc
            dft_dir = tsdb_dir / "dft_inserted_designs" / "mc_top_scan_v1.dft_inserted_design"
            self.assertTrue(dft_dir.is_dir())
            for ext in ("vg", "v_interface", "tcd", "scandef", "testproc", "icl", "pdl", "sdc", "tsdb_info"):
                self.assertTrue((dft_dir / f"mc_top_scan_v1.{ext}").is_file(), f"Missing TSDB file .{ext}")

            # Verify standalone write_atpg_setup files & contents
            dofile_p = tmp / "mc_atpg.dofile"
            testproc_p = tmp / "mc_atpg.testproc"
            tcd_p = tmp / "mc_atpg.tcd"
            verify_p = tmp / "mc_atpg_verify.dofile"
            self.assertTrue(dofile_p.is_file())
            self.assertTrue(testproc_p.is_file())
            self.assertTrue(tcd_p.is_file())
            self.assertTrue(verify_p.is_file())
            self.assertIn("proc tessent_scan_setup", dofile_p.read_text(encoding="utf-8"))
            self.assertIn("length : 5;", tcd_p.read_text(encoding="utf-8"))
            self.assertIn("apply shift 5", testproc_p.read_text(encoding="utf-8"))
            self.assertIn("+ ORDERED", scandef_path.read_text(encoding="utf-8"))

            # 2. Fresh patterns -scan session loads emitted .vg + .dofile (.tcd + .testproc + import_scan_mode)
            with self._new_rt() as rt2:
                rt2.eval(
                    f"""
                    read_verilog "{vg_path.as_posix()}"
                    set_current_design mc_top
                    dofile "{dofile_p.as_posix()}"
                    set_system_mode analysis
                    """
                )
                self.assertEqual(rt2.session.context.full_display, "patterns -scan")
                self.assertIn("internal", rt2.session.scan_modes)
                self.assertEqual(len(rt2.session.scan_modes["internal"].chains), 1)
                drc_out = rt2.eval("check_design_rules")
                self.assertIn("errors=0", drc_out)
                ver_out = rt2.eval("verify_scan_chains -simulate_shift")
                self.assertIn("lockups=1", ver_out)
                self.assertIn("passed=True", ver_out)

            # 3. Fresh patterns -scan session loads directly from TSDB via read_design
            with self._new_rt() as rt3:
                rt3.eval(
                    f"""
                    set_tsdb_output_directory "{tsdb_dir.as_posix()}"
                    set_context patterns -scan
                    read_design mc_top -design_id scan_v1
                    """
                )
                self.assertIsNotNone(rt3.session.design)
                self.assertIn("internal", rt3.session.scan_modes)
                self.assertIn("clk1", rt3.session.design.attributes.get("clocks", {}))

            # 4. Replay write_scan_setup script in fresh dft -scan session
            with self._new_rt(_build_mc_reset_design()) as rt4:
                rt4.eval(f'dofile "{scan_setup_path.as_posix()}"')
                self.assertEqual(rt4.session.context.full_display, "dft -scan")
                self.assertIn("clk1", rt4.session.design.attributes.get("clocks", {}))
                self.assertEqual(rt4.dispatcher.scan_planner.scan_enable.signal_name, "se")

    def test_m061_multimode_write_atpg_setup_and_verify_dofile_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vg_path = tmp / "mm_chip_scanned.vg"
            atpg_base = tmp / "mm_atpg"

            with self._new_rt(_build_multimode_design()) as rt1:
                rt1.eval(
                    f"""
                    set_context dft -scan
                    add_clocks 0 clk -period 100 -shift -capture
                    set_scan_enable scan_en -polarity 1
                    create_scan_chain_family fam1 -chain_count 1
                    create_scan_chain_family fam2 -chain_count 2
                    add_scan_mode m_single -enable_pin mode_dual -enable_polarity 0 -chain_families {{fam1}}
                    add_scan_mode m_dual -enable_pin mode_dual -enable_polarity 1 -chain_families {{fam2}}
                    set_system_mode analysis -ignore_errors
                    insert_test_logic
                    write_design -output_file "{vg_path.as_posix()}" -replace
                    write_atpg_setup "{atpg_base.as_posix()}" -scandef -replace
                    """
                )

            self.assertTrue((tmp / "mm_atpg.testproc").is_file())
            self.assertTrue((tmp / "mm_atpg_m_dual.testproc").is_file())
            verify_dofile = tmp / "mm_atpg_verify.dofile"
            self.assertIn("foreach m {m_single m_dual}", verify_dofile.read_text(encoding="utf-8"))

            # Execute generated multi-mode verification dofile in fresh runtime (patterns -scan)
            with self._new_rt() as rt2:
                rt2.eval(
                    f"""
                    read_verilog "{vg_path.as_posix()}"
                    set_current_design mm_chip
                    dofile "{verify_dofile.as_posix()}"
                    """
                )
                self.assertEqual(rt2.session.context.full_display, "patterns -scan")
                # Both modes configured and verified without raising DRC errors
                ver_single = rt2.eval("tessent_scan_setup m_single; set_system_mode analysis; verify_scan_chains")
                self.assertIn("fam1_c0", ver_single)
                ver_dual = rt2.eval("tessent_scan_setup m_dual; set_system_mode analysis; verify_scan_chains")
                self.assertIn("fam2_c1", ver_dual)


if __name__ == "__main__":
    unittest.main()
