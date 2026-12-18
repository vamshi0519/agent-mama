"""Phase 32 / Milestone M040 verification tests.

Verifies the SDC Timing Constraints Parser, Cone Mapper & Post-DFT Emitter:
- Parsing ``create_clock``, ``create_generated_clock``, ``set_clock_groups``,
  ``set_false_path``, ``set_multicycle_path``, ``set_case_analysis``,
  ``set_input_delay``, and ``set_output_delay`` with bracketed object queries.
- Consistency validation (``check_sdc_consistency``) & lossless round-trip.
- Flattened combinational cone mapping on ``FlatModel`` (``M040``): isolating
  exact ``start_gate_ids``, ``through_gate_ids``, ``end_gate_ids``,
  ``blocked_cone_gate_ids``, and ``get_atpg_sdc_masking``.
- Post-DFT ``extract_sdc`` and ``write_core_timing_constraints`` Tcl flow.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.core import (
    DesignAbstraction,
    DesignIR,
    FlatModel,
    GateType,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ScanMode,
    SdcClockSpec,
    SdcDocument,
    SdcManager,
    check_sdc_consistency,
    map_sdc_exceptions_to_flat_model,
    parse_sdc_text,
)
from agent_mama.errors import ConstraintError, TessentContextError, TessentModeError
from agent_mama.shell import TessentShellRuntime


_SAMPLE_SDC = """
# Multi-clock SDC sample with continuations & exceptions
set_sdc_version 2.1
current_design sdc_top

create_clock -name clk_a -period 10.0 -waveform {0 5} [get_ports clk_a]
create_clock -name clk_b -period 20.0 -waveform {0 10} [get_ports clk_b]
create_generated_clock -name clk_div2 -master_clock clk_a \\
    -source [get_ports clk_a] -divide_by 2 [get_pins u_div/Q]

set_case_analysis 1 [get_ports test_mode]

set_false_path -from [get_clocks clk_a] -through [get_pins u_path_x] -to [get_clocks clk_b]
set_multicycle_path 2 -setup -from [get_pins u_dom_a/u_ff_side] -to [get_pins u_dom_b/u_ff_cap]
set_input_delay 1.5 -clock clk_a [get_ports data_in]
set_output_delay 2.0 -clock clk_b [get_ports data_out]
"""


def _build_sdc_design() -> DesignIR:
    ports = {
        "clk_a": Port(name="clk_a", direction=PinDirection.INPUT),
        "clk_b": Port(name="clk_b", direction=PinDirection.INPUT),
        "test_mode": Port(name="test_mode", direction=PinDirection.INPUT),
        "edt_en": Port(name="edt_en", direction=PinDirection.INPUT),
        "data_in": Port(name="data_in", direction=PinDirection.INPUT),
        "data_out": Port(name="data_out", direction=PinDirection.OUTPUT),
    }
    nets = {p: Net(name=p) for p in ports}
    mod = ModuleDef(name="sdc_top", abstraction=DesignAbstraction.GATE, ports=ports, nets=nets)
    ir = DesignIR(top_module="sdc_top", modules={"sdc_top": mod})
    ir.attributes["clocks"] = {
        "clk_a": {"period": 10.0, "off_state": "0"},
        "clk_b": {"period": 20.0, "off_state": "0"},
    }
    ir.attributes["dft_signals"] = {
        "test_mode": {"signal_type": "test_enable", "port_name": "test_mode", "active_polarity": 1}
    }
    return ir


def _build_dual_clock_flat_model() -> tuple[FlatModel, dict[str, int]]:
    """Build a FlatModel with a false path via u_path_x and a parallel multicycle path via u_bypass."""
    fm = FlatModel(design_name="sdc_top")
    g_clka = fm.add_gate(GateType.PI, "clk_a", hier_pin="clk_a")
    g_clkb = fm.add_gate(GateType.PI, "clk_b", hier_pin="clk_b")
    g_din = fm.add_gate(GateType.PI, "data_in", hier_pin="data_in")

    # Domain A launch flip-flops driven by clk_a
    g_ff0 = fm.add_gate(
        GateType.DFF, "u_ff0", fanins=(g_clka, g_din), hier_instance="u_dom_a/u_ff0", hier_pin="u_dom_a/u_ff0"
    )
    g_ff_side = fm.add_gate(
        GateType.DFF, "u_ff_side", fanins=(g_clka, g_din), hier_instance="u_dom_a/u_ff_side", hier_pin="u_dom_a/u_ff_side"
    )

    # Path 1: u_ff0 -> u_path_x -> u_merge -> u_ff_cap
    g_path_x = fm.add_gate(GateType.AND, "u_path_x", fanins=(g_ff0, g_din), hier_instance="u_path_x", hier_pin="u_path_x")
    g_merge = fm.add_gate(GateType.OR, "u_merge", fanins=(g_path_x, g_ff0), hier_instance="u_merge", hier_pin="u_merge")

    # Path 2 (parallel, NOT through u_path_x): u_ff_side -> u_bypass -> u_ff_cap
    g_bypass = fm.add_gate(GateType.BUF, "u_bypass", fanins=(g_ff_side,), hier_instance="u_bypass", hier_pin="u_bypass")

    # Domain B capture flip-flop driven by clk_b capturing both cones
    g_ff_cap = fm.add_gate(
        GateType.DFF,
        "u_ff_cap",
        fanins=(g_clkb, g_merge, g_bypass),
        hier_instance="u_dom_b/u_ff_cap",
        hier_pin="u_dom_b/u_ff_cap",
    )
    g_dout = fm.add_gate(GateType.PO, "data_out", fanins=(g_ff_cap,), hier_pin="data_out")
    fm.rebuild_fanouts()
    ids = {
        "clk_a": g_clka,
        "clk_b": g_clkb,
        "ff0": g_ff0,
        "ff_side": g_ff_side,
        "path_x": g_path_x,
        "merge": g_merge,
        "bypass": g_bypass,
        "ff_cap": g_ff_cap,
        "dout": g_dout,
    }
    return fm, ids


class Phase32SdcParserTests(unittest.TestCase):
    """Verify Phase 32 SDC parser, cone mapper (M040) & post-DFT emitter."""

    def test_sdc_parse_consistency_and_roundtrip_emission(self) -> None:
        doc = parse_sdc_text(_SAMPLE_SDC, filename="sample.sdc")
        self.assertEqual(set(doc.clocks.keys()), {"clk_a", "clk_b"})
        self.assertEqual(doc.clocks["clk_a"].period, 10.0)
        self.assertIn("clk_div2", doc.generated_clocks)
        self.assertEqual(doc.generated_clocks["clk_div2"].divide_by, 2)
        self.assertEqual(len(doc.case_analyses), 1)
        self.assertEqual(doc.case_analyses[0].value, "1")
        self.assertEqual(len(doc.false_paths), 1)
        self.assertEqual(doc.false_paths[0].through_specs, (("u_path_x",),))
        self.assertEqual(len(doc.multicycle_paths), 1)
        self.assertEqual(doc.multicycle_paths[0].cycles, 2)
        self.assertEqual(len(doc.input_delays), 1)
        self.assertEqual(len(doc.output_delays), 1)

        design = _build_sdc_design()
        ok, errs = check_sdc_consistency(doc, design, raise_on_error=True)
        self.assertTrue(ok)
        self.assertEqual(errs, [])

        # Clock group expansion test
        doc_cg = parse_sdc_text(
            "create_clock -name c1 -period 10 [get_ports clk_a]\n"
            "create_clock -name c2 -period 15 [get_ports clk_b]\n"
            "set_clock_groups -asynchronous -group {c1} -group {c2}\n"
        )
        self.assertEqual(len(doc_cg.false_paths), 2)

        # Consistency failures
        bad_doc = SdcDocument(clocks={"bad_clk": SdcClockSpec(name="bad_clk", period=10.0, targets=("missing_p",), waveform=(0.0, 12.0))})
        with self.assertRaises(ConstraintError) as err_cons:
            check_sdc_consistency(bad_doc, design, raise_on_error=True)
        self.assertEqual(err_cons.exception.code, "CONS-003")

        # Write + overwrite protection + reload round-trip
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "out.sdc"
            mgr = SdcManager()
            mgr.document = doc
            emitted = mgr.write_sdc(out_path, design_name="sdc_top", replace=True)
            self.assertIn("create_generated_clock -name clk_div2", emitted)

            with self.assertRaises(ConstraintError) as err_ow:
                mgr.write_sdc(out_path, replace=False)
            self.assertEqual(err_ow.exception.code, "CONS-004")

            mgr2 = SdcManager()
            reloaded = mgr2.read_sdc(out_path)
            self.assertEqual(set(reloaded.clocks.keys()), {"clk_a", "clk_b"})
            self.assertEqual(len(reloaded.false_paths), 1)
            self.assertEqual(reloaded.multicycle_paths[0].cycles, 2)

    def test_m040_flat_model_exception_cone_mapping(self) -> None:
        doc = parse_sdc_text(_SAMPLE_SDC)
        fm, ids = _build_dual_clock_flat_model()

        cones = map_sdc_exceptions_to_flat_model(doc, fm)
        self.assertEqual(len(cones), 2)

        fp_cone, mcp_cone = cones[0], cones[1]
        self.assertEqual(fp_cone.kind, "false_path")
        self.assertTrue(fp_cone.mask_strobe)
        # False path traverses ff0 -> path_x -> merge -> ff_cap, excluding parallel bypass!
        self.assertIn(ids["ff0"], fp_cone.blocked_cone_gate_ids)
        self.assertIn(ids["path_x"], fp_cone.blocked_cone_gate_ids)
        self.assertIn(ids["merge"], fp_cone.blocked_cone_gate_ids)
        self.assertIn(ids["ff_cap"], fp_cone.blocked_cone_gate_ids)
        self.assertNotIn(ids["bypass"], fp_cone.blocked_cone_gate_ids)

        # Multicycle path traces u_ff_side -> bypass -> ff_cap cleanly
        self.assertEqual(mcp_cone.kind, "multicycle_path")
        self.assertEqual(mcp_cone.cycles, 2)
        self.assertIn(ids["ff_side"], mcp_cone.blocked_cone_gate_ids)
        self.assertIn(ids["bypass"], mcp_cone.blocked_cone_gate_ids)
        self.assertIn(ids["ff_cap"], mcp_cone.blocked_cone_gate_ids)
        self.assertNotIn(ids["path_x"], mcp_cone.blocked_cone_gate_ids)

        # Exception handling toggle
        doc.exceptions_handling = "ignore_false_paths"
        cones2 = map_sdc_exceptions_to_flat_model(doc, fm)
        self.assertFalse(cones2[0].mask_strobe)
        self.assertTrue(cones2[1].mask_strobe)

    def test_post_dft_extract_sdc_and_tcl_dispatcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            post_sdc_path = Path(tmpdir) / "post_dft_core.sdc"
            fm, _ = _build_dual_clock_flat_model()

            # Pass 1: dft -scan session reads functional SDC, extracts post-DFT constraints, exports
            with TessentShellRuntime() as sh1:
                sh1.session.set_screen_display(False)
                sh1.session.design = _build_sdc_design()
                sh1.session.flat_model = fm
                sh1.session.scan_modes = {"m_edt": ScanMode(name="m_edt", mode_enable={"edt_en": "1"})}

                sh1.eval("set_context dft -scan")
                clks = sh1.eval("read_sdc {" + _SAMPLE_SDC + "} -inline")
                self.assertIn("clk_a", clks)
                self.assertEqual(sh1.eval("check_sdc_consistency"), "PASS")

                sh1.eval("extract_sdc")
                applied_ca = sh1.eval("set_case_analysis_from_sdc")
                self.assertIn("test_mode=1", applied_ca)
                self.assertIn("edt_en=1", applied_ca)

                fp_id = sh1.eval("add_false_paths -from clk_b -to clk_a")
                self.assertIn(fp_id, sh1.eval("report_false_paths"))
                mcp_id = sh1.eval("add_multicycle_paths 3 -from clk_a -to clk_b")
                self.assertIn("x3", sh1.eval("report_multicycle_paths"))

                sh1.eval("set_timing_exceptions_handling mask_strobe")
                self.assertEqual(sh1.eval("get_timing_exceptions_handling"), "mask_strobe")
                with self.assertRaises(TessentContextError):
                    sh1.eval("get_atpg_sdc_masking")

                # write_core_timing_constraints emits re-parseable post-DFT SDC
                sh1.eval("set_system_mode analysis")
                sh1.eval(f'write_core_timing_constraints "{post_sdc_path.as_posix()}" -replace')
                self.assertTrue(post_sdc_path.exists())
                post_txt = post_sdc_path.read_text(encoding="utf-8")
                self.assertIn("# Post-DFT Core Timing Constraints", post_txt)
                self.assertIn("edt_en", post_txt)

                # read_sdc is rejected in INSERTION>
                sh1.eval("set_system_mode insertion")
                with self.assertRaises(TessentModeError):
                    sh1.eval(f'read_sdc "{post_sdc_path.as_posix()}"')

            # Pass 2: fresh patterns -scan session reloads emitted post-DFT SDC
            with TessentShellRuntime() as sh2:
                sh2.session.set_screen_display(False)
                sh2.session.design = _build_sdc_design()
                sh2.session.flat_model = fm
                sh2.eval("set_context patterns -scan")
                sh2.eval(f'read_sdc "{post_sdc_path.as_posix()}"')
                self.assertEqual(sh2.eval("check_sdc_consistency"), "PASS")
                self.assertIn("clk_div2", sh2.eval("report_sdc_clocks"))
                self.assertEqual(len(sh2.sdc.mapped_cones), 4)
                mask_report = sh2.eval("get_atpg_sdc_masking")
                self.assertIn("false_path", mask_report)
                self.assertIn("multicycle_path", mask_report)
                sh2.eval("delete_false_paths")
                self.assertEqual(sh2.eval("report_false_paths"), "")
                sh2.eval("reset_sdc")
                self.assertEqual(sh2.eval("report_sdc_clocks"), "")


if __name__ == "__main__":
    unittest.main()
