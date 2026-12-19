"""Tests for Phase 80 — Interactive Waveform Viewer (wave_generator) & Pattern Loader UI (M102)."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib.request import Request, urlopen

from agent_mama.core.models import (
    BitRef,
    DesignAbstraction,
    DesignIR,
    FaultType,
    FlatGate,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
)
from agent_mama.core.procfile_engine import PulseSpec, TimeplateSpec
from agent_mama.shell.dispatcher import TessentShellRuntime
from agent_mama.sim.monitors import MonitorReport
from agent_mama.sim.simulator import SimulationMismatchDetail, SimulationResult
from agent_mama.ui.server import attach_visualizer_server


def _http_get(url: str) -> tuple[int, dict[str, str], str]:
    with urlopen(url, timeout=5.0) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, headers, resp.read().decode("utf-8")


def _http_post_json(url: str, payload: dict) -> tuple[int, dict]:
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=5.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _write_demo_vcd(path: Path, *, mode_tag: str = "parallel") -> None:
    content = (
        f"$comment Phase 80 {mode_tag} simulation trace $end\n"
        "$timescale 1ps $end\n"
        "$scope module top $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 4 \" bus_data [3:0] $end\n"
        "$var wire 1 # u_ff0 $end\n"
        "$upscope $end\n"
        "$scope module tb_strobes $end\n"
        "$var wire 1 $ tb_mismatch $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "$dumpvars\n"
        "0!\n"
        "b0000 \"\n"
        "0#\n"
        "0$\n"
        "$end\n"
        "#10000\n"
        "1!\n"
        "b1010 \"\n"
        "1#\n"
        "#20000\n"
        "0!\n"
        "b1111 \"\n"
        "#35000\n"
        "1!\n"
        "1$\n"
        "0#\n"
        "#40000\n"
        "0$\n"
        "0!\n"
    )
    path.write_text(content, encoding="utf-8")


class TestPhase80WaveformViewer(unittest.TestCase):
    """Verify Canvas VCD viewer, radix formatting, Cycle Grid, Clock Monitors, Patterns & M102."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

        self.vcd_parallel = self.tmp_dir / "sim_parallel.vcd"
        self.vcd_serial = self.tmp_dir / "sim_serial.vcd"
        self.vcd_sdf = self.tmp_dir / "sim_sdf.vcd"
        _write_demo_vcd(self.vcd_parallel, mode_tag="parallel")
        _write_demo_vcd(self.vcd_serial, mode_tag="serial")
        _write_demo_vcd(self.vcd_sdf, mode_tag="sdf")

        self.sh = TessentShellRuntime()
        self.sh.eval("set_context patterns -scan")

        top_mod = ModuleDef(
            name="top",
            abstraction=DesignAbstraction.GATE,
            ports={
                "clk": Port("clk", PinDirection.INPUT),
                "in0": Port("in0", PinDirection.INPUT),
                "out0": Port("out0", PinDirection.OUTPUT),
            },
            nets={"clk": Net("clk"), "in0": Net("in0"), "out0": Net("out0")},
            instances={
                "u_ff0": Instance(
                    name="u_ff0",
                    cell_or_module="SDFFX1",
                    is_leaf_cell=True,
                    connections={"D": (BitRef("in0"),), "CK": (BitRef("clk"),), "Q": (BitRef("out0"),)},
                )
            },
        )
        self.sh.session.design = DesignIR(top_module="top", modules={"top": top_mod})
        self.sh.session.flat_model = FlatModel(
            design_name="top",
            gates=[
                FlatGate(gate_id=0, gate_type=GateType.PI, name="in0", fanouts=(1,), hier_pin="in0"),
                FlatGate(
                    gate_id=1,
                    gate_type=GateType.DFF,
                    name="u_ff0",
                    fanins=(0,),
                    fanouts=(),
                    hier_instance="u_ff0",
                    hier_pin="u_ff0/Q",
                    cell_name="SDFFX1",
                ),
            ],
            pi_ids=(0,),
            dff_ids=(1,),
            hier_to_gate_id={"u_ff0": 1},
        )

        # Configure .testproc Timeplate cycle grid
        self.sh.dispatcher.procfile.document.timeplates["tp_fast"] = TimeplateSpec(
            name="tp_fast",
            period=10.0,
            force_pi=0.0,
            measure_po=8.0,
            time_unit="ns",
            pulses={"clk": PulseSpec(pin="clk", offset=4.0, width=2.0, off_state="0")},
        )

        # Populate PatternSet for Pattern Vector Table inspection
        self.sh.session.pattern_set = PatternSet(
            name="pat_main",
            fault_type=FaultType.SA0,
            mode_name="internal",
            pi_order=("in0", "clk"),
            po_order=("out0",),
            chain_order=("c0",),
            patterns=[
                Pattern(
                    pattern_id=0,
                    pattern_type=PatternType.BASIC_SCAN,
                    pi_values="10",
                    po_expected="1",
                    scan_loads={"c0": "1"},
                    scan_unloads={"c0": "1"},
                    cycles=2,
                ),
                Pattern(
                    pattern_id=1,
                    pattern_type=PatternType.BASIC_SCAN,
                    pi_values="01",
                    po_expected="0",
                    scan_loads={"c0": "0"},
                    scan_unloads={"c0": "0"},
                    cycles=2,
                ),
            ],
        )

        # Populate SimulationResult with MonitorReport and mismatch at t=35000ps
        self.sh.dispatcher.last_simulation_result = SimulationResult(
            top_module="top",
            mode="parallel",
            passed=False,
            setup_only=False,
            patterns_simulated=2,
            patterns_passed=1,
            patterns_failed=1,
            mismatches=[
                SimulationMismatchDetail(
                    pattern_id=1,
                    kind="po_mismatch",
                    signal="u_ff0",
                    bit_index=0,
                    expected="1",
                    actual="0",
                    time_ps=35000,
                )
            ],
            pattern_records=[],
            compilation_log=[],
            pattern_logs=[],
            elapsed_ps=40000,
            monitor_report=MonitorReport(
                clock_violations=["clk glitch at cycle 1"],
                shift_mismatches=[],
                shift_traces=[],
                clock_edges_checked=6,
                shift_cycles_checked=4,
            ),
            vcd_path=self.vcd_parallel,
        )

        self.server = attach_visualizer_server(self.sh.dispatcher)
        opened = json.loads(self.sh.eval("open_visualizer -port 0 -no_browser -json"))
        self.port = int(opened["port"])
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        try:
            self.sh.eval("close_visualizer")
        except Exception:
            pass
        if getattr(self, "server", None) is not None:
            self.server.stop()
        self._tmp.cleanup()

    def test_01_waveform_js_static_asset_and_markup_controls(self) -> None:
        st, hdrs, wave_js = _http_get(f"{self.base_url}/waveform.js")
        self.assertEqual(st, 200)
        self.assertIn("application/javascript", hdrs.get("content-type", ""))
        for token in (
            "formatBusValue",
            "WaveformController",
            "get_waveform_slice",
            "get_pattern_vectors",
            "jump_waveform_mismatch",
            "add_waveform_cursor",
            "radix_map",
            "read_patterns",
            "timeplates",
        ):
            self.assertIn(token, wave_js)

        _, _, app_js = _http_get(f"{self.base_url}/app.js")
        self.assertIn("set_waveform_radix", app_js)

        _, _, html = _http_get(f"{self.base_url}/")
        for cid in (
            "wave-vcd-path",
            "btn-wave-load",
            "wave-radix-select",
            "btn-wave-cursor",
            "btn-wave-clear-cur",
            "btn-wave-jump-mm",
            "btn-wave-clkmon",
        ):
            self.assertIn(cid, html)

        _, _, css = _http_get(f"{self.base_url}/styles.css")
        self.assertIn(".wave-canvas", css)
        self.assertIn(".cm-badge", css)
        self.assertIn(".wave-mm-item", css)

    def test_02_m102_parallel_serial_sdf_vcd_radix_timeplate_cursors_and_monitors(self) -> None:
        for mode_name, vcd_file in (
            ("parallel", self.vcd_parallel),
            ("serial", self.vcd_serial),
            ("sdf", self.vcd_sdf),
        ):
            self.sh.dispatcher.last_simulation_result = dataclasses.replace(
                self.sh.dispatcher.last_simulation_result,
                mode=mode_name,
                vcd_path=vcd_file,
            )
            st_load, body_load = _http_post_json(
                f"{self.base_url}/api/rpc",
                {"id": f"load-{mode_name}", "method": "load_vcd", "params": {"file": str(vcd_file)}},
            )
            self.assertEqual(st_load, 200)
            self.assertIn("loaded", body_load["result"]["output"])

            snap = json.loads(_http_get(f"{self.base_url}/api/state")[2])
            wv = snap["waveform"]
            self.assertTrue(wv["loaded"])
            self.assertEqual(wv["sim_mode"], mode_name)
            self.assertGreaterEqual(len(wv["signals"]), 4)
            self.assertEqual(wv["timeplates"][0]["period_ps"], 10000)

        # Bus radix formatting via RPC + windowed slice streaming
        for r in ("hex", "bin", "dec", "signed"):
            st_r, _ = _http_post_json(
                f"{self.base_url}/api/rpc",
                {"id": f"rad-{r}", "method": "set_waveform_radix", "params": {"radix": r, "signal": "top.bus_data"}},
            )
            self.assertEqual(st_r, 200)

        st_sl, body_sl = _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "sl-1", "method": "get_waveform_slice", "params": {"start_ps": 0, "end_ps": 40000}},
        )
        self.assertEqual(st_sl, 200)
        sl = body_sl["result"]
        self.assertTrue(sl["loaded"])
        self.assertGreaterEqual(sl["transition_count"], 5)

        # Time cursors & Clock Monitor pass/fail report
        _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "cur-1", "method": "add_waveform_cursor", "params": {"time_ps": 10000, "name": "C1"}},
        )
        _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "cur-2", "method": "add_waveform_cursor", "params": {"time_ps": 35000, "name": "C2"}},
        )
        snap_cur = json.loads(_http_get(f"{self.base_url}/api/state")[2])
        self.assertEqual(len(snap_cur["waveform"]["cursors"]), 2)
        self.assertEqual(snap_cur["waveform"]["clock_monitor"]["clock_violation_count"], 1)
        self.assertFalse(snap_cur["waveform"]["clock_monitor"]["passed"])

        cm_json = json.loads(self.sh.eval("report_clock_monitors -json"))
        self.assertEqual(cm_json["clock_edges_checked"], 6)
        self.assertFalse(cm_json["passed"])

    def test_03_m102_pattern_vector_table_and_mismatch_schematic_cross_probe(self) -> None:
        _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "load-p", "method": "load_vcd", "params": {"file": str(self.vcd_parallel)}},
        )

        # Paginated PatternSet vectors for wave_generator Pattern Inspector
        st_pv, body_pv = _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "pv-1", "method": "get_pattern_vectors", "params": {"offset": 0, "limit": 1}},
        )
        self.assertEqual(st_pv, 200)
        pv = body_pv["result"]
        self.assertTrue(pv["loaded"])
        self.assertEqual(pv["total"], 2)
        self.assertEqual(len(pv["vectors"]), 1)
        self.assertEqual(pv["vectors"][0]["pi_values"], "10")

        # Click-to-jump mismatch + cross-probe highlight onto flat_schematic
        st_jm, body_jm = _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "jm-1", "method": "jump_waveform_mismatch", "params": {"pattern_id": 1}},
        )
        self.assertEqual(st_jm, 200)
        jm_out = json.loads(body_jm["result"]["output"])
        self.assertEqual(jm_out["mismatch_time_ps"], 35000)

        # Synchronize failing signal 'u_ff0' to Schematic Viewer + Pin Data
        _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "hl-mm", "method": "highlight_schematic", "params": {"objects": ["u_ff0"], "color": 5}},
        )
        _http_post_json(
            f"{self.base_url}/api/rpc",
            {"id": "pin-mm", "method": "inspect_pin", "params": {"target": "u_ff0"}},
        )
        snap = json.loads(_http_get(f"{self.base_url}/api/state")[2])
        self.assertEqual(snap["schematic"]["highlights"].get("u_ff0"), 5)
        self.assertEqual(snap["pin_data"]["instance"], "u_ff0")


if __name__ == "__main__":
    unittest.main()
