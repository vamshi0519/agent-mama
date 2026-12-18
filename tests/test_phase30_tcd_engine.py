"""Phase 30 / Milestone M038 verification tests.

Verifies the Ch. 11 Tessent Core Description (``.tcd`` / ``.tcd_scan``) Engine:
- Canonical Ch. 11 ``Core(<mod>)/DesignInfo`` & ``Core(<mod>)/Scan`` parsing,
  round-trip serialization, and schema conformance.
- Pin-direction, port-existence, clock off-state, and duplicate scan chain
  verification (``verify_tcd_scan`` / ``CONS-005``).
- Multi-pass Tcl handoff from ``dft -scan`` (``add_scan_mode``,
  ``write_core_description``, ``write_tsdb_data``) into ``patterns -scan``
  (``read_core_descriptions``, ``import_scan_mode``, ``read_design``) restoring
  clocks, DFT signals, scan chains, scan modes, and shift/load_unload
  procedures (``Milestone M038``).
"""

from __future__ import annotations

from array import array
from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    BitRef,
    ConfigManager,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ScanChain,
    TcdClockOutSpec,
    TcdClockSpec,
    TcdCoreDescription,
    TcdDesignInfo,
    TcdManager,
    TcdModeEnSpec,
    TcdScanChainSpec,
    TcdScanEnSpec,
    TcdScanModeSpec,
    TcdSetResetSpec,
    TcdTestEnSpec,
    import_scan_mode_from_tcd,
    tcd_from_config_nodes,
    tcd_to_config_node,
    verify_tcd_scan,
)
from agent_mama.errors import ConstraintError, TessentCommandError, TessentContextError, TessentModeError
from agent_mama.shell import TessentShellRuntime


_SAMPLE_CH11_TCD = """
// Tessent Core Description (Ch. 11) for block_top
Core(block_top)/DesignInfo {
  design_name : block_top;
  design_id : gate;
  top_module : block_top;
}

Core(block_top)/Scan {
  module_type : block;
  include_elements : {u_sub0, u_sub1};
  TestEn {
    pin : test_en;
    polarity : active_high;
    timing_mode : async;
  }
  Mode(internal_fast) {
    type : internal;
    traceable : on;
    ModeEn {
      pin : mode_en;
      polarity : active_high;
    }
    ScanEn {
      pin : se;
      active_polarity : active_high;
    }
    Clock {
      pin : clk;
      off_state : "0";
      period : 10.0;
      capture_edge : posedge;
    }
    ClockOut {
      pin : clk_out;
      source_clock : clk;
    }
    SetReset {
      pin : rst_n;
      active_polarity : active_low;
    }
    ScanChain(chain0) {
      scan_in_pin : si0;
      scan_out_pin : so0;
      length : 8;
      inversion : 0;
      scan_enable_pin : se;
      clock_pin : clk;
    }
  }
  Mode(edt_ext) {
    type : edt;
    traceable : off;
    ModeEn {
      pin : edt_en;
      polarity : active_high;
    }
    ScanChain(edt_ch0) {
      scan_in_pin : edt_si0;
      scan_out_pin : edt_so0;
      length : 16;
      inversion : 1;
    }
  }
}
"""


def _build_block_top_design() -> DesignIR:
    ports = {
        "clk": Port(name="clk", direction=PinDirection.INPUT),
        "rst_n": Port(name="rst_n", direction=PinDirection.INPUT),
        "test_en": Port(name="test_en", direction=PinDirection.INPUT),
        "mode_en": Port(name="mode_en", direction=PinDirection.INPUT),
        "edt_en": Port(name="edt_en", direction=PinDirection.INPUT),
        "se": Port(name="se", direction=PinDirection.INPUT),
        "si0": Port(name="si0", direction=PinDirection.INPUT),
        "edt_si0": Port(name="edt_si0", direction=PinDirection.INPUT),
        "d": Port(name="d", direction=PinDirection.INPUT),
        "so0": Port(name="so0", direction=PinDirection.OUTPUT),
        "edt_so0": Port(name="edt_so0", direction=PinDirection.OUTPUT),
        "clk_out": Port(name="clk_out", direction=PinDirection.OUTPUT),
    }
    nets = {name: Net(name=name) for name in ports}
    mod = ModuleDef(
        name="block_top",
        abstraction=DesignAbstraction.GATE,
        ports=ports,
        nets=nets,
        instances={
            "u_ff0": Instance(
                name="u_ff0",
                cell_or_module="GEN_SDFF",
                connections={
                    "CK": (BitRef("clk"),),
                    "D": (BitRef("d"),),
                    "SE": (BitRef("se"),),
                    "SI": (BitRef("si0"),),
                    "Q": (BitRef("so0"),),
                },
            )
        },
    )
    return DesignIR(top_module="block_top", modules={"block_top": mod})


class Phase30TcdEngineTests(unittest.TestCase):
    """Verify Ch. 11 `.tcd` parser, validator, TSDB integration, and M038 flow."""

    def test_ch11_tcd_parse_write_and_schema_roundtrip(self) -> None:
        mgr = TcdManager()
        cores = mgr.read_core_descriptions(_SAMPLE_CH11_TCD, is_text=True)
        self.assertEqual(len(cores), 1)
        core = cores[0]
        self.assertEqual(core.core_name, "block_top")
        self.assertEqual(core.module_type, "block")
        self.assertEqual(core.include_elements, ("u_sub0", "u_sub1"))
        self.assertIsNotNone(core.design_info)
        self.assertEqual(core.design_info.design_id, "gate")
        self.assertEqual(len(core.test_enables), 1)
        self.assertEqual(core.test_enables[0].pin, "test_en")
        self.assertEqual(set(core.scan_modes.keys()), {"internal_fast", "edt_ext"})

        fast = core.scan_modes["internal_fast"]
        self.assertEqual(fast.mode_type, "internal")
        self.assertTrue(fast.traceable)
        self.assertEqual(fast.clocks[0].pin, "clk")
        self.assertEqual(fast.clocks[0].off_state, "0")
        self.assertEqual(fast.clock_outs[0].source_clock, "clk")
        self.assertEqual(fast.set_resets[0].active_polarity, "active_low")
        self.assertEqual(fast.chains[0].chain_id, "chain0")
        self.assertEqual(fast.chains[0].length, 8)
        self.assertEqual(fast.chains[0].scan_enable_pin, "se")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "block_top.tcd"
            serialized = mgr.write_core_description(out_path, core_name="block_top", replace=True)
            self.assertIn("Core(block_top) {", serialized)
            self.assertIn("DesignInfo {", serialized)
            self.assertIn("Scan {", serialized)

            # Verify written file validates cleanly against Ch. 10/11 config schema.
            cfg_mgr = ConfigManager()
            cfg_mgr.read_config_data(
                out_path.read_text(encoding="utf-8"),
                is_text=True,
                validate=True,
                strict_unknown=False,
            )

            # Reload into a clean TcdManager and verify equality of key attributes.
            mgr2 = TcdManager()
            reloaded = mgr2.read_core_descriptions(out_path)
            self.assertEqual(len(reloaded), 1)
            r = reloaded[0]
            self.assertEqual(r.core_name, core.core_name)
            self.assertEqual(set(r.scan_modes.keys()), set(core.scan_modes.keys()))
            self.assertEqual(r.scan_modes["internal_fast"].chains[0].scan_in_pin, "si0")
            self.assertEqual(r.scan_modes["edt_ext"].chains[0].inversion, 1)

            # Calling without replace=True when file exists must raise CMD-017.
            with self.assertRaises(TessentCommandError) as err_rep:
                mgr.write_core_description(out_path, core_name="block_top", replace=False)
            self.assertEqual(err_rep.exception.code, "CMD-017")

    def test_verify_tcd_scan_pin_directions_and_diagnostics(self) -> None:
        mgr = TcdManager()
        core = mgr.read_core_descriptions(_SAMPLE_CH11_TCD, is_text=True)[0]
        design = _build_block_top_design()

        ok, issues = verify_tcd_scan(core, design, raise_on_error=True)
        self.assertTrue(ok)
        self.assertEqual(issues, [])

        # Wrong pin directions, missing port, invalid off_state, duplicate chain ID.
        bad_mode = TcdScanModeSpec(
            mode_id="broken",
            mode_type="internal",
            clocks=(TcdClockSpec(pin="so0", off_state="Z"),),
            scan_enables=(TcdScanEnSpec(pin="missing_se"),),
            chains=(
                TcdScanChainSpec(chain_id="dup", scan_in_pin="so0", scan_out_pin="si0", length=4),
                TcdScanChainSpec(chain_id="dup", scan_in_pin="si0", scan_out_pin="so0", length=4),
            ),
        )
        bad_core = TcdCoreDescription(
            core_name="block_top",
            design_info=TcdDesignInfo(design_name="block_top"),
            scan_modes={"broken": bad_mode},
        )
        ok_bad, bad_issues = verify_tcd_scan(bad_core, design, raise_on_error=False)
        self.assertFalse(ok_bad)
        joined = "\n".join(bad_issues)
        self.assertIn("missing_se", joined)
        self.assertIn("off_state", joined)
        self.assertIn("Duplicate ScanChain", joined)
        self.assertIn("scan_out_pin", joined)

        with self.assertRaises(ConstraintError) as ctx:
            verify_tcd_scan(bad_core, design, raise_on_error=True)
        self.assertEqual(ctx.exception.code, "CONS-005")

        # Programmatic node conversion helper round-trip
        node = tcd_to_config_node(core)
        rebuilt = tcd_from_config_nodes([node])[0]
        self.assertEqual(rebuilt.core_name, "block_top")

    def test_m038_dft_scan_write_core_description_to_patterns_import_scan_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tsdb_root = Path(tmpdir) / "tsdb_outdir"
            tcd_file = Path(tmpdir) / "block_top_handoff.tcd"

            # Pass 1: dft -scan elaboration, scan/clock setup, ANALYSIS>, write_core_description + write_tsdb_data
            with TessentShellRuntime() as rt1:
                rt1.session.set_screen_display(False)
                rt1.session.design = _build_block_top_design()
                rt1.session.design.attributes["clocks"] = {
                    "clk": {"off_state": "0", "period": 10.0, "capture_edge": "posedge"}
                }
                rt1.session.design.attributes["dft_signals"] = {
                    "se": {"signal_type": "scan_enable", "port_name": "se", "active_polarity": 1}
                }
                rt1.eval(f'set_tsdb_output_directory "{tsdb_root.as_posix()}"')
                rt1.eval("set_context dft -scan")
                rt1.eval("add_scan_mode scan_mode0 -internal -enable_pin edt_en -enable_polarity 1")
                rt1.session.scan_modes["scan_mode0"].chains.append(
                    ScanChain(
                        name="chain0",
                        scan_in="si0",
                        scan_out="so0",
                        scan_enable="se",
                        element_gate_ids=array("I", [1, 2, 3, 4]),
                    )
                )

                # Verify read_core_descriptions is rejected outside SETUP>
                rt1.eval("set_system_mode analysis")
                with self.assertRaises(TessentModeError):
                    rt1.eval(f'read_core_descriptions "{tcd_file.as_posix()}"')

                # Verify import_scan_mode is rejected in dft -scan (wrong context)
                with self.assertRaises(TessentContextError):
                    rt1.eval("import_scan_mode scan_mode0")

                rt1.eval(f'write_core_description "{tcd_file.as_posix()}" -replace')
                self.assertTrue(tcd_file.exists())
                tcd_text = tcd_file.read_text(encoding="utf-8")
                self.assertIn("Core(block_top) {", tcd_text)
                self.assertIn("Mode(scan_mode0)", tcd_text)

                rt1.eval("write_tsdb_data -replace")

            # Pass 2: fresh patterns -scan session imports .tcd explicitly via read_core_descriptions + import_scan_mode
            with TessentShellRuntime() as rt2:
                rt2.session.set_screen_display(False)
                rt2.session.design = _build_block_top_design()
                rt2.eval("set_context patterns -scan")
                rt2.eval(f'read_core_descriptions "{tcd_file.as_posix()}"')
                rt2.eval("verify_tcd_scan block_top")
                imported = rt2.eval("import_scan_mode scan_mode0 -core block_top -prefix p0_")
                self.assertIn("p0_scan_mode0", imported)
                self.assertIn("p0_scan_mode0", rt2.session.scan_modes)

                # Verify clocks, dft_signals, scan_chains, and synthesized procedures populated
                clocks_out = rt2.eval("get_name_list [get_clocks]")
                self.assertIn("clk", clocks_out)
                se_sig = rt2.eval("get_name_list [get_dft_signal]")
                self.assertIn("se", se_sig)
                imported_mode = rt2.session.scan_modes["p0_scan_mode0"]
                self.assertEqual(len(imported_mode.chains), 1)
                self.assertEqual(imported_mode.chains[0].scan_in, "si0")
                procs = rt2.session.design.attributes.get("tcd_procedures", {})
                self.assertEqual(set(procs.keys()), {"test_setup", "load_unload", "shift"})
                self.assertEqual(procs["shift"]["pulse"], ["clk"])
                self.assertEqual(procs["load_unload"]["apply_shift_count"], 4)
                self.assertEqual(procs["load_unload"]["scan_ins"], ["si0"])

                # Direct core helper sanity check
                bundle = import_scan_mode_from_tcd(rt2.dispatcher.tcd.cores["block_top"], mode_name="scan_mode0")
                self.assertEqual(bundle.scan_chains_count, 1)

            # Pass 3: fresh patterns -scan session uses TSDB read_design and gets Ch. 11 .tcd automatically
            with TessentShellRuntime() as rt3:
                rt3.session.set_screen_display(False)
                rt3.eval(f'set_tsdb_output_directory "{tsdb_root.as_posix()}"')
                rt3.eval("set_context patterns -scan")
                rt3.eval("read_design block_top")
                self.assertIsNotNone(rt3.session.design)
                self.assertIn("scan_mode0", rt3.session.scan_modes)
                self.assertEqual(len(rt3.session.scan_modes["scan_mode0"].chains), 1)
                self.assertIn("tcd_procedures", rt3.session.design.attributes)

    def test_tcl_tcd_shell_commands_and_options(self) -> None:
        with TessentShellRuntime() as rt:
            rt.session.set_screen_display(False)
            rt.session.design = _build_block_top_design()
            rt.eval("set_context dft -scan")

            rt.eval("set_tcd_options -default_module_type chip")
            self.assertIn("chip", rt.eval("get_tcd_options default_module_type"))

            rt.eval("create_core_description ip_sub -module_type block")
            rt.eval("read_core_descriptions {" + _SAMPLE_CH11_TCD + "} -inline")
            cores = rt.eval("get_core_descriptions")
            self.assertIn("ip_sub", cores)
            self.assertIn("block_top", cores)

            rep = rt.eval("report_core_descriptions block_top")
            self.assertIn("Core(block_top)", rep)
            self.assertIn("clk", rt.eval("report_tcd_clocks block_top"))
            self.assertIn("internal_fast", rt.eval("report_tcd_modes block_top"))
            self.assertIn("chain0", rt.eval("report_tcd_scan_chains block_top"))

            rt.eval("add_scan_mode m_custom -internal -enable_pin test_en -enable_polarity 1")
            self.assertIn("m_custom", rt.eval("get_scan_modes"))
            rt.eval("set_system_mode analysis")
            self.assertIn("m_custom", rt.eval("report_scan_modes m_custom"))
            rt.eval("set_system_mode setup")
            rt.eval("delete_scan_mode m_custom")
            self.assertNotIn("m_custom", rt.eval("get_scan_modes"))

            rt.eval("delete_core_descriptions ip_sub")
            self.assertNotIn("ip_sub", rt.eval("get_core_descriptions"))

            extracted = rt.eval("extract_core_description block_top")
            self.assertEqual(extracted, "block_top")


if __name__ == "__main__":
    unittest.main()
