"""Tests for Phase 79 — Interactive Flat & Hierarchical Schematic Engine + DRC Callouts (M101)."""

from __future__ import annotations

import json
import os
import tempfile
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
from agent_mama.errors import SourceSpan
from agent_mama.shell.dispatcher import TessentShellRuntime
from agent_mama.ui.server import VisualizerWsClient, attach_visualizer_server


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


def _build_schematic_demo(hdl_file: str) -> tuple[DesignIR, list[CellDef], FlatModel]:
    inv_cell = CellDef(
        name="INVX1",
        library="stdcell_lib",
        role=CellRole.INV,
        pins={
            "A": PinDef(name="A", direction=PinDirection.INPUT),
            "Y": PinDef(name="Y", direction=PinDirection.OUTPUT, function="!A"),
        },
    )
    sdff_cell = CellDef(
        name="SDFFX1",
        library="stdcell_lib",
        role=CellRole.SDFF,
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

    top_mod = ModuleDef(
        name="top",
        abstraction=DesignAbstraction.GATE,
        span=SourceSpan(file=hdl_file, line=1, col=1),
        ports={
            "clk": Port(name="clk", direction=PinDirection.INPUT),
            "in0": Port(name="in0", direction=PinDirection.INPUT),
            "out0": Port(name="out0", direction=PinDirection.OUTPUT),
        },
        nets={"clk": Net("clk"), "in0": Net("in0"), "n1": Net("n1"), "out0": Net("out0")},
        instances={
            "u_inv0": Instance(
                name="u_inv0",
                cell_or_module="INVX1",
                is_leaf_cell=True,
                connections={"A": (BitRef("in0"),), "Y": (BitRef("n1"),)},
                span=SourceSpan(file=hdl_file, line=3, col=3),
            ),
            "u_ff0": Instance(
                name="u_ff0",
                cell_or_module="SDFFX1",
                is_leaf_cell=True,
                connections={"D": (BitRef("n1"),), "CK": (BitRef("clk"),), "Q": (BitRef("out0"),)},
                span=SourceSpan(file=hdl_file, line=4, col=3),
            ),
        },
    )
    design = DesignIR(top_module="top", modules={"top": top_mod}, design_libraries=["stdcell_lib"])

    g_in = FlatGate(gate_id=0, gate_type=GateType.PI, name="in0", fanouts=(2,), hier_pin="in0")
    g_clk = FlatGate(gate_id=1, gate_type=GateType.PI, name="clk", fanouts=(3,), hier_pin="clk")
    g_inv = FlatGate(
        gate_id=2,
        gate_type=GateType.INV,
        name="u_inv0",
        fanins=(0,),
        fanouts=(3,),
        hier_instance="u_inv0",
        hier_pin="u_inv0/Y",
        cell_name="INVX1",
    )
    g_dff = FlatGate(
        gate_id=3,
        gate_type=GateType.DFF,
        name="u_ff0",
        fanins=(2, 1),
        fanouts=(4,),
        hier_instance="u_ff0",
        hier_pin="u_ff0/CK",
        cell_name="SDFFX1",
        init_val="0",
    )
    g_out = FlatGate(gate_id=4, gate_type=GateType.PO, name="out0", fanins=(3,), hier_pin="out0")
    fm = FlatModel(
        design_name="top",
        gates=[g_in, g_clk, g_inv, g_dff, g_out],
        pi_ids=(0, 1),
        po_ids=(4,),
        dff_ids=(3,),
        topo_order=(0, 1, 2, 3, 4),
        gate_levels=(0, 0, 1, 2, 3),
        hier_to_gate_id={"u_inv0": 2, "u_ff0": 3},
    )
    return design, [inv_cell, sdff_cell], fm


class TestPhase79SchematicViewer(unittest.TestCase):
    """Verify Phase 79 SVG Schematic Engine, Shell Commands, and M101 DRC Callouts."""

    def setUp(self) -> None:
        self._hdl_tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".v", delete=False, encoding="utf-8"
        )
        self._hdl_tmp.write(
            "module top(input clk, input in0, output out0);\n"
            "  wire n1;\n"
            "  INVX1 u_inv0(.A(in0), .Y(n1));\n"
            "  SDFFX1 u_ff0(.D(n1), .CK(clk), .Q(out0));\n"
            "endmodule\n"
        )
        self._hdl_tmp.close()
        self.hdl_path = self._hdl_tmp.name

        self.sh = TessentShellRuntime()
        design, cells, fm = _build_schematic_demo(self.hdl_path)
        self.sh.session.design = design
        self.sh.session.flat_model = fm
        self.sh.cell_registry.register_cells(cells)
        self.sh.session.drc_violations = [
            DrcViolation(
                occurrence_id="C1-1",
                rule_id="C1",
                family="C",
                severity="error",
                message="Uncontrolled clock on u_ff0/CK",
                hier_instance="u_ff0",
                hier_pin="u_ff0/CK",
                gate_id=3,
                clock_name="clk",
            )
        ]
        self.sh.eval("set_system_mode analysis -ignore_errors")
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
        if os.path.exists(self.hdl_path):
            os.unlink(self.hdl_path)

    def test_01_schematic_js_asset_and_ieee_sugiyama_capabilities(self) -> None:
        status, hdrs, sch_js = _http_get(f"{self.base_url}/schematic.js")
        self.assertEqual(status, 200)
        self.assertIn("application/javascript", hdrs.get("content-type", ""))
        for token in (
            "computeSugiyamaLayout",
            "SchematicController",
            "HIGHLIGHT_COLORS",
            "SDFF",
            "DLAT",
            "ICG",
            "MUX2",
            "TSD",
            "RAM",
            "sch-minimap",
            "sch-callout",
            "callout-collapsed",
            "contextmenu",
        ):
            self.assertIn(token, sch_js)

        _, _, html = _http_get(f"{self.base_url}/")
        for btn_id in ("btn-sch-fit", "btn-sch-clear", "btn-sch-dofile", "btn-sch-svg"):
            self.assertIn(btn_id, html)

        _, _, css = _http_get(f"{self.base_url}/styles.css")
        self.assertIn(".sch-callout", css)
        self.assertIn(".sch-minimap", css)
        self.assertIn(".sch-ctx-menu", css)

    def test_02_shell_schematic_trace_highlight_callout_dofile_and_svg(self) -> None:
        tr_fwd = json.loads(self.sh.eval("add_schematic_connections -forward -color 3 -json u_inv0"))
        self.assertEqual(tr_fwd["color"], 3)
        self.assertIn(2, tr_fwd["gate_ids"])
        self.assertIn(3, tr_fwd["gate_ids"])

        tr_bwd = json.loads(self.sh.eval("add_schematic_connections -backward -color 5 -json u_ff0"))
        self.assertEqual(tr_bwd["mode"], "backward")
        self.assertIn(0, tr_bwd["gate_ids"])

        path_res = json.loads(self.sh.eval("add_schematic_path -from in0 -to out0 -color 2 -json"))
        self.assertEqual(path_res["from"], "in0")
        self.assertEqual(path_res["to"], "out0")
        self.assertGreaterEqual(len(path_res["gate_ids"]), 3)

        for col in range(1, 9):
            hl = json.loads(self.sh.eval(f"highlight_schematic_objects -color {col} -json u_inv0"))
            self.assertEqual(hl["color"], col)

        co = json.loads(
            self.sh.eval(
                "add_schematic_callout -id note1 -title {Clock Note} -text {Verify clk mux} -severity warning -json u_ff0"
            )
        )
        self.assertEqual(co["id"], "note1")
        self.assertTrue(co["expanded"])

        self.sh.eval("collapse_schematic_cone u_ff0")
        self.assertIn(3, self.sh.dispatcher.visualizer_bridge.collapsed_cones)
        self.sh.eval("expand_schematic_cone u_ff0")
        self.assertNotIn(3, self.sh.dispatcher.visualizer_bridge.collapsed_cones)

        self.sh.eval("set_schematic_symbol_style compact")
        self.sh.eval("set_schematic_symbol_style ieee")
        self.sh.eval("set_schematic_layout_options -direction LR -layer_spacing 160 -node_spacing 80")
        opts = json.loads(self.sh.eval("get_schematic_layout_options -json"))
        self.assertEqual(opts["layer_spacing"], 160)

        with tempfile.TemporaryDirectory() as td:
            do_path = os.path.join(td, "sch_state.do")
            svg_path = os.path.join(td, "sch.svg")
            self.sh.eval(f"write_schematic_dofile -file {{{do_path}}}")
            self.sh.eval(f"export_schematic_svg -file {{{svg_path}}}")

            with open(do_path, encoding="utf-8") as dfh:
                do_txt = dfh.read()
            self.assertIn("add_schematic_connections", do_txt)
            self.assertIn("add_schematic_path", do_txt)
            self.assertIn("add_schematic_callout", do_txt)

            with open(svg_path, encoding="utf-8") as sfh:
                svg_txt = sfh.read()
            self.assertIn("<svg", svg_txt)
            self.assertIn("u_ff0", svg_txt)

        self.sh.eval("clear_schematic")
        snap = json.loads(_http_get(f"{self.base_url}/api/state")[2])
        self.assertEqual(snap["schematic"]["highlights"], {})
        self.assertEqual(snap["schematic"]["callouts"], [])

    def test_03_m101_drc_click_cone_callout_gate_report_and_hdl_cross_probe(self) -> None:
        ws = VisualizerWsClient("127.0.0.1", self.port, timeout=4.0)
        try:
            welcome = ws.recv_json()
            self.assertEqual(welcome["method"], "state.init")

            # Enable shift + capture gate_report badges via RPC
            ws.send_rpc("gr-1", "set_gate_report", {"flags": ["shift", "capture"]})
            while True:
                msg = ws.recv_json()
                if msg.get("id") == "gr-1":
                    break

            # Simulate clicking DRC 'C1-1' in drc_browser -> analyze_drc -> analyze_drc_violation
            st_drc, body_drc = _http_post_json(
                f"{self.base_url}/api/rpc",
                {
                    "id": "drc-click-1",
                    "method": "analyze_drc",
                    "params": {"occurrence_id": "C1-1"},
                },
            )
            self.assertEqual(st_drc, 200)
            self.assertIn("C1", body_drc["result"]["output"])

            snap = json.loads(_http_get(f"{self.base_url}/api/state")[2])
            sch = snap["schematic"]
            drc_an = sch["drc_analysis"]
            self.assertIsNotNone(drc_an)
            self.assertEqual(drc_an["occurrence_id"], "C1-1")
            self.assertIn(3, drc_an["seed_gate_ids"])
            self.assertTrue(len(drc_an["nodes"]) >= 1)
            self.assertIsNotNone(drc_an["hdl_span"])
            self.assertEqual(
                os.path.abspath(drc_an["hdl_span"]["file"]),
                os.path.abspath(self.hdl_path),
            )
            self.assertEqual(drc_an["hdl_span"]["line"], 4)

            # DRC Callout Box auto-populated for failing violation
            callouts = sch["callouts"]
            self.assertTrue(any(c.get("id") == "drc:C1-1" for c in callouts))
            c_box = next(c for c in callouts if c.get("id") == "drc:C1-1")
            self.assertTrue(c_box["expanded"])

            # gate_report values attached onto flat schematic nodes
            dff_node = next(n for n in sch["flat"]["nodes"] if n.get("gate_id") == 3)
            self.assertEqual(dff_node["cone_role"], "seed")
            self.assertIsNotNone(dff_node["shift_value"])

            # Cross-probe resolved HDL span into hdl_viewer via RPC
            st_hdl, body_hdl = _http_post_json(
                f"{self.base_url}/api/rpc",
                {
                    "id": "hdl-probe-1",
                    "method": "open_hdl",
                    "params": {
                        "file": drc_an["hdl_span"]["file"],
                        "line": drc_an["hdl_span"]["line"],
                    },
                },
            )
            self.assertEqual(st_hdl, 200)
            hdl_out = json.loads(body_hdl["result"]["output"])
            self.assertEqual(hdl_out["line"], 4)

            snap_after = json.loads(_http_get(f"{self.base_url}/api/state")[2])
            self.assertEqual(snap_after["hdl"]["line"], 4)
            self.assertIn("SDFFX1 u_ff0", snap_after["hdl"]["content"])
        finally:
            ws.close()


if __name__ == "__main__":
    unittest.main()
