"""Tests for Phase 78 — Dockable 13-Window Tessent Visualizer Shell & Browsers (M100)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from urllib.request import Request, urlopen

from agent_mama.core.models import (
    BitRef,
    CellDef,
    CellRole,
    DesignAbstraction,
    DesignIR,
    DrcViolation,
    FlatGate,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDef,
    PinDirection,
    Port,
)
from agent_mama.shell.dispatcher import TessentShellRuntime
from agent_mama.ui.server import VisualizerWsClient, attach_visualizer_server


ALL_13_WINDOWS = (
    "instance_browser",
    "library_browser",
    "drc_browser",
    "flat_schematic",
    "hierarchical_schematic",
    "hdl_viewer",
    "wave_generator",
    "pin_data",
    "diagnosis_reports",
    "transcript",
    "search_instances",
    "search_pins",
    "search_gate_pins",
)


def _build_demo_design_and_cells() -> tuple[DesignIR, list[CellDef], FlatModel]:
    inv_cell = CellDef(
        name="INVX1",
        library="stdcell_lib",
        role=CellRole.INV,
        area=1.5,
        pins={
            "A": PinDef(name="A", direction=PinDirection.INPUT),
            "Y": PinDef(name="Y", direction=PinDirection.OUTPUT, function="!A"),
        },
    )
    sdff_cell = CellDef(
        name="SDFFX1",
        library="stdcell_lib",
        role=CellRole.SDFF,
        area=6.0,
        is_sequential=True,
        is_scan=True,
        pins={
            "D": PinDef(name="D", direction=PinDirection.INPUT),
            "SI": PinDef(name="SI", direction=PinDirection.INPUT, is_scan_in=True),
            "SE": PinDef(name="SE", direction=PinDirection.INPUT, is_scan_enable=True),
            "CK": PinDef(name="CK", direction=PinDirection.INPUT, is_clock=True),
            "Q": PinDef(name="Q", direction=PinDirection.OUTPUT, is_scan_out=True),
        },
    )

    sub_mod = ModuleDef(
        name="sub_block",
        abstraction=DesignAbstraction.GATE,
        ports={
            "in_sig": Port(name="in_sig", direction=PinDirection.INPUT),
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "out_sig": Port(name="out_sig", direction=PinDirection.OUTPUT),
        },
        nets={
            "in_sig": Net(name="in_sig"),
            "clk": Net(name="clk"),
            "out_sig": Net(name="out_sig"),
        },
        instances={
            "u_sub_inv": Instance(
                name="u_sub_inv",
                cell_or_module="INVX1",
                is_leaf_cell=True,
                connections={
                    "A": (BitRef("in_sig"),),
                    "Y": (BitRef("out_sig"),),
                },
            ),
        },
    )

    top_mod = ModuleDef(
        name="top",
        abstraction=DesignAbstraction.GATE,
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "in0": Port(name="in0", direction=PinDirection.INPUT),
            "scan_in": Port(name="scan_in", direction=PinDirection.INPUT),
            "scan_en": Port(name="scan_en", direction=PinDirection.INPUT),
            "out0": Port(name="out0", direction=PinDirection.OUTPUT),
        },
        nets={
            "clk": Net(name="clk"),
            "in0": Net(name="in0"),
            "scan_in": Net(name="scan_in"),
            "scan_en": Net(name="scan_en"),
            "n1": Net(name="n1"),
            "out0": Net(name="out0"),
        },
        instances={
            "u_inv0": Instance(
                name="u_inv0",
                cell_or_module="INVX1",
                is_leaf_cell=True,
                connections={
                    "A": (BitRef("in0"),),
                    "Y": (BitRef("n1"),),
                },
            ),
            "u_ff0": Instance(
                name="u_ff0",
                cell_or_module="SDFFX1",
                is_leaf_cell=True,
                connections={
                    "D": (BitRef("n1"),),
                    "SI": (BitRef("scan_in"),),
                    "SE": (BitRef("scan_en"),),
                    "CK": (BitRef("clk"),),
                    "Q": (BitRef("out0"),),
                },
            ),
            "u_sub": Instance(
                name="u_sub",
                cell_or_module="sub_block",
                is_leaf_cell=False,
                connections={
                    "in_sig": (BitRef("in0"),),
                    "clk": (BitRef("clk"),),
                    "out_sig": (BitRef("n1"),),
                },
            ),
        },
    )

    design = DesignIR(
        top_module="top",
        modules={"top": top_mod, "sub_block": sub_mod},
        design_libraries=["stdcell_lib"],
    )

    g_pi = FlatGate(gate_id=0, gate_type=GateType.PI, name="in0", fanouts=(1,), hier_pin="in0")
    g_inv = FlatGate(
        gate_id=1,
        gate_type=GateType.INV,
        name="u_inv0",
        fanins=(0,),
        fanouts=(2,),
        hier_instance="u_inv0",
        hier_pin="u_inv0/Y",
        cell_name="INVX1",
    )
    g_dff = FlatGate(
        gate_id=2,
        gate_type=GateType.DFF,
        name="u_ff0",
        fanins=(1,),
        fanouts=(3,),
        hier_instance="u_ff0",
        hier_pin="u_ff0/Q",
        cell_name="SDFFX1",
    )
    g_po = FlatGate(gate_id=3, gate_type=GateType.PO, name="out0", fanins=(2,), hier_pin="out0")
    fm = FlatModel(
        design_name="top",
        gates=[g_pi, g_inv, g_dff, g_po],
        pi_ids=(0,),
        po_ids=(3,),
        dff_ids=(2,),
        topo_order=(0, 1, 2, 3),
        gate_levels=(0, 1, 2, 3),
        hier_to_gate_id={"u_inv0": 1, "u_ff0": 2},
    )
    return design, [inv_cell, sdff_cell], fm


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


class TestPhase78VisualizerUI(unittest.TestCase):
    """Verify 13-window dockable Visualizer UI, themes, browsers, searches, and HDL viewer."""

    def setUp(self) -> None:
        self.sh = TessentShellRuntime()
        design, cells, fm = _build_demo_design_and_cells()
        self.sh.session.design = design
        self.sh.session.flat_model = fm
        self.sh.cell_registry.register_cells(cells)
        self.sh.session.drc_violations = [
            DrcViolation(
                occurrence_id="C1-1",
                rule_id="C1",
                family="clock",
                severity="error",
                message="Uncontrolled clock on u_ff0/CK",
                hier_instance="u_ff0",
                hier_pin="u_ff0/CK",
            ),
            DrcViolation(
                occurrence_id="S1-1",
                rule_id="S1",
                family="scan",
                severity="warning",
                message="Scan chain shift check on u_ff0",
                hier_instance="u_ff0",
            ),
        ]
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

    def test_01_static_assets_and_13_window_markup(self) -> None:
        status_html, hdr_html, html = _http_get(f"{self.base_url}/")
        self.assertEqual(status_html, 200)
        self.assertIn("text/html", hdr_html.get("content-type", ""))
        self.assertEqual(hdr_html.get("cache-control"), "no-store")
        for win in ALL_13_WINDOWS:
            self.assertIn(f'data-window="{win}"', html)
        for dock in ("left", "center", "right", "bottom"):
            self.assertIn(f'data-dock-zone="{dock}"', html)

        status_css, hdr_css, css = _http_get(f"{self.base_url}/styles.css")
        self.assertEqual(status_css, 200)
        self.assertIn("text/css", hdr_css.get("content-type", ""))
        self.assertIn('data-theme="dark"', css)
        self.assertIn('data-theme="light"', css)
        self.assertIn('data-theme="high-contrast"', css)

        status_js, hdr_js, js = _http_get(f"{self.base_url}/app.js")
        self.assertEqual(status_js, 200)
        self.assertIn("application/javascript", hdr_js.get("content-type", ""))
        for win in ALL_13_WINDOWS:
            self.assertIn(win, js)
        self.assertIn("/api/rpc", js)
        self.assertIn("/ws", js)

    def test_02_initial_snapshot_exposes_all_browser_data(self) -> None:
        status, _, raw = _http_get(f"{self.base_url}/api/state")
        self.assertEqual(status, 200)
        snap = json.loads(raw)
        self.assertEqual(snap["design"]["name"], "top")
        self.assertEqual(snap["design"]["instance_count"], 3)
        self.assertEqual(snap["design"]["flattened_gates"], 4)
        self.assertGreaterEqual(len(snap["hierarchy"]["nodes"]), 3)
        self.assertEqual(snap["library"]["cell_count"], 2)
        self.assertGreaterEqual(len(snap["library"]["details"]), 2)
        self.assertEqual(snap["drc"]["total"], 2)
        self.assertIn("hdl", snap)
        self.assertIn("pin_data", snap)
        self.assertEqual(len(snap["visualizer"]["available_windows"]), 13)

    def test_03_shell_browser_search_and_pin_commands(self) -> None:
        inst_res = json.loads(
            self.sh.eval("filter_instance_browser -pattern *ff* -scan_only -json")
        )
        self.assertEqual(len(inst_res), 1)
        self.assertEqual(inst_res[0]["path"], "u_ff0")
        self.assertTrue(inst_res[0]["is_scan"])

        lib_res = json.loads(
            self.sh.eval("filter_library_browser -role sdff -scan_only -json")
        )
        self.assertEqual(len(lib_res), 1)
        self.assertEqual(lib_res[0]["name"], "SDFFX1")

        search_i = json.loads(self.sh.eval("search_instances -pattern *inv* -json"))
        names_i = {item["path"] for item in search_i}
        self.assertIn("u_inv0", names_i)
        self.assertIn("u_sub/u_sub_inv", names_i)

        search_i_re = json.loads(
            self.sh.eval("search_instances -pattern {^u_ff[0-9]$} -regex -json")
        )
        self.assertEqual([item["name"] for item in search_i_re], ["u_ff0"])

        search_p = json.loads(self.sh.eval("search_pins -pattern */CK -json"))
        self.assertEqual(len(search_p), 1)
        self.assertEqual(search_p[0]["pin"], "u_ff0/CK")
        self.assertEqual(search_p[0]["net"], "clk")

        search_gp = json.loads(self.sh.eval("search_gate_pins -pattern u_inv0/* -json"))
        self.assertGreaterEqual(len(search_gp), 1)
        self.assertTrue(any("u_inv0" in json.dumps(item) for item in search_gp))

        pin_info = json.loads(self.sh.eval("inspect_pin_data u_ff0/CK -json"))
        self.assertTrue(pin_info["found"])
        self.assertEqual(pin_info["kind"], "instance_pin")
        self.assertEqual(pin_info["cell"], "SDFFX1")
        self.assertEqual(pin_info["net"], "clk")

        port_info = json.loads(self.sh.eval("inspect_pin_data out0 -json"))
        self.assertTrue(port_info["found"])
        self.assertEqual(port_info["kind"], "top_port")
        self.assertEqual(port_info["direction"], "output")

    def test_04_hdl_open_and_scroll_shell_and_ws_broadcast(self) -> None:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".v", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(
                "module top(input clk, input in0, output out0);\n"
                "  wire n1;\n"
                "  INVX1 u_inv0(.A(in0), .Y(n1));\n"
                "  SDFFX1 u_ff0(.D(n1), .CK(clk), .Q(out0));\n"
                "endmodule\n"
            )
            hdl_path = fh.name

        try:
            ws = VisualizerWsClient("127.0.0.1", self.port, timeout=4.0)
            try:
                welcome = ws.recv_json()
                self.assertEqual(welcome["method"], "state.init")

                ws.send_rpc("hdl-1", "open_hdl", {"file": hdl_path, "line": 4})
                seen_methods: set[str] = set()
                hdl_rpc_result = None
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and (
                    hdl_rpc_result is None or not seen_methods
                ):
                    msg = ws.recv_json()
                    if msg.get("id") == "hdl-1":
                        hdl_rpc_result = msg["result"]
                    if "method" in msg:
                        seen_methods.add(msg["method"])

                self.assertIsNotNone(hdl_rpc_result)
                payload = json.loads(hdl_rpc_result["output"])
                self.assertEqual(payload["line"], 4)
                self.assertEqual(payload["lines"], 5)
                self.assertTrue(
                    "hdl.opened" in seen_methods or "state.updated" in seen_methods,
                    f"Expected hdl.opened or state.updated in {seen_methods}",
                )

                ws.send_rpc("hdl-2", "scroll_hdl", {"line": 3})
                scroll_res = None
                deadline2 = time.monotonic() + 3.0
                while time.monotonic() < deadline2 and scroll_res is None:
                    msg = ws.recv_json()
                    if msg.get("id") == "hdl-2":
                        scroll_res = msg["result"]

                self.assertIsNotNone(scroll_res)
                self.assertIn("line 3", scroll_res["output"])

                _, _, raw = _http_get(f"{self.base_url}/api/state")
                state = json.loads(raw)
                self.assertEqual(state["hdl"]["line"], 3)
                self.assertEqual(
                    os.path.abspath(state["hdl"]["file"]), os.path.abspath(hdl_path)
                )
                self.assertIn("SDFFX1 u_ff0", state["hdl"]["content"])
            finally:
                ws.close()
        finally:
            if os.path.exists(hdl_path):
                os.unlink(hdl_path)

    def test_05_rpc_cross_probe_themes_and_13_window_docking_m100(self) -> None:
        st_filt, body_filt = _http_post_json(
            f"{self.base_url}/api/rpc",
            {
                "id": "r1",
                "method": "filter_instances",
                "params": {"pattern": "*inv*", "scan_only": False},
            },
        )
        self.assertEqual(st_filt, 200)
        res_filt = body_filt["result"]
        self.assertEqual(len(json.loads(res_filt["output"])), 2)

        st_drc, body_drc = _http_post_json(
            f"{self.base_url}/api/rpc",
            {
                "id": "r-drc",
                "method": "filter_drc",
                "params": {"family": "clock"},
            },
        )
        self.assertEqual(st_drc, 200)
        res_drc = body_drc["result"]
        self.assertIn("C1", res_drc["output"])

        st_pin, body_pin = _http_post_json(
            f"{self.base_url}/api/rpc",
            {
                "id": "r2",
                "method": "inspect_pin",
                "params": {"target": "u_inv0/Y"},
            },
        )
        self.assertEqual(st_pin, 200)
        pin_out = json.loads(body_pin["result"]["output"])
        self.assertTrue(pin_out["found"])
        self.assertEqual(pin_out["net"], "n1")

        # Verify all 3 themes
        for theme in ("light", "high-contrast", "dark"):
            st_th, body_th = _http_post_json(
                f"{self.base_url}/api/rpc",
                {
                    "id": f"theme-{theme}",
                    "method": "set_preferences",
                    "params": {"theme": theme},
                },
            )
            self.assertEqual(st_th, 200)
            self.assertEqual(
                body_th["result"]["status"]["preferences"]["theme"], theme
            )
            snap = json.loads(_http_get(f"{self.base_url}/api/state")[2])
            self.assertEqual(snap["visualizer"]["preferences"]["theme"], theme)

        # Verify all 13 windows can open, save layout, close, and restore layout
        for win in ALL_13_WINDOWS:
            st_o, body_o = _http_post_json(
                f"{self.base_url}/api/rpc",
                {
                    "id": f"open-{win}",
                    "method": "open_window",
                    "params": {"window": win},
                },
            )
            self.assertEqual(st_o, 200)
            self.assertIn(win, body_o["result"]["status"]["open_windows"])

        snap_all = json.loads(_http_get(f"{self.base_url}/api/state")[2])
        for win in ALL_13_WINDOWS:
            self.assertIn(win, snap_all["visualizer"]["open_windows"])

        self.sh.eval("save_visualizer_layout m100_layout")
        _, body_c = _http_post_json(
            f"{self.base_url}/api/rpc",
            {
                "id": "close-search",
                "method": "close_window",
                "params": {"window": "search_gate_pins"},
            },
        )
        self.assertNotIn("search_gate_pins", body_c["result"]["status"]["open_windows"])

        self.sh.eval("restore_visualizer_layout m100_layout")
        snap_restored = json.loads(_http_get(f"{self.base_url}/api/state")[2])
        self.assertIn("search_gate_pins", snap_restored["visualizer"]["open_windows"])


if __name__ == "__main__":
    unittest.main()
