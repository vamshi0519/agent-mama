"""Phase 77 & Milestone M099 Verification Tests: Visualizer Backend Server & Live Shell Bridge."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from urllib.request import Request, urlopen

from agent_mama.core import load_generic_stdcell_library
from agent_mama.core.models import BitRef, DesignIR, Instance, ModuleDef, Net, PinDirection, Port
from agent_mama.shell import TessentShellRuntime
from agent_mama.shell.commands_visualizer import VISUALIZER_WINDOWS
from agent_mama.ui import VisualizerWsClient, attach_visualizer_server


def _build_viz_dut(name: str = "viz_dut") -> DesignIR:
    mod = ModuleDef(name=name)
    for pn in ("clk", "d_in", "si", "se"):
        mod.add_port(Port(name=pn, direction=PinDirection.INPUT))
        mod.add_net(Net(name=pn))
    mod.add_port(Port(name="q_out", direction=PinDirection.OUTPUT))
    mod.add_net(Net(name="q_out"))
    mod.add_instance(
        Instance(
            name="u_ff0",
            cell_or_module="GEN_SDFF",
            is_leaf_cell=True,
            connections={
                "D": (BitRef(net_name="d_in"),),
                "SI": (BitRef(net_name="si"),),
                "SE": (BitRef(net_name="se"),),
                "CK": (BitRef(net_name="clk"),),
                "Q": (BitRef(net_name="q_out"),),
            },
        )
    )
    return DesignIR(top_module=name, modules={name: mod})


class TestPhase77VisualizerServer(unittest.TestCase):
    """Verify Phase 77 Visualizer commands, stdlib HTTP/WS server, and Milestone M099 sync."""

    def test_visualizer_commands_windows_themes_and_defer_updates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            layout_file = Path(td) / "viz_layout.json"
            with TessentShellRuntime() as sh:
                attach_visualizer_server(sh.dispatcher)
                wins = json.loads(sh.eval("list_visualizer_windows -json"))
                self.assertEqual([w["window"] for w in wins], list(VISUALIZER_WINDOWS))
                self.assertEqual(len(wins), 13)

                st = json.loads(
                    sh.eval("open_visualizer -display drc_browser,flat_schematic,transcript -port 0 -theme dark -no_browser -json")
                )
                try:
                    self.assertTrue(st["is_open"])
                    self.assertGreater(st["port"], 0)
                    self.assertEqual(st["open_windows"], ["drc_browser", "flat_schematic", "transcript"])

                    sh.eval("open_visualizer_window wave_generator")
                    self.assertIn("wave_generator", sh.dispatcher.visualizer_bridge.open_windows)
                    sh.eval("close_visualizer_window wave_generator")
                    self.assertNotIn("wave_generator", sh.dispatcher.visualizer_bridge.open_windows)

                    for theme in ("light", "high-contrast", "dark"):
                        sh.eval(f"set_visualizer_preferences -theme {theme} -font_size 14 -symbol_style compact")
                        prefs = json.loads(sh.eval("get_visualizer_preferences -json"))
                        self.assertEqual(prefs["theme"], theme)
                        self.assertEqual(prefs["font_size"], 14)

                    # Test defer_schematic_updates queueing + flush on off
                    rev_before = sh.dispatcher.visualizer_bridge.revision
                    sh.eval("defer_schematic_updates on")
                    sh.eval("set_gate_level -design")
                    sh.eval("set_gate_report shift capture")
                    self.assertGreaterEqual(len(sh.dispatcher.visualizer_bridge.deferred_events), 2)
                    flush_msg = sh.eval("defer_schematic_updates off")
                    self.assertIn("flushed", flush_msg)
                    self.assertEqual(len(sh.dispatcher.visualizer_bridge.deferred_events), 0)
                    self.assertGreater(sh.dispatcher.visualizer_bridge.revision, rev_before)

                    # Layout save & restore
                    sh.eval(f"save_visualizer_layout custom_pane -file {layout_file.as_posix()}")
                    sh.eval("open_visualizer_window pin_data")
                    sh.eval("restore_visualizer_layout custom_pane")
                    self.assertNotIn("pin_data", sh.dispatcher.visualizer_bridge.open_windows)
                finally:
                    sh.eval("close_visualizer")
                    self.assertFalse(sh.dispatcher.visualizer_bridge.is_open)

    def test_m099_bidirectional_ws_and_jsonrpc_gui_shell_sync(self) -> None:
        """Milestone M099: Every GUI action logs real commands to Transcript, and CLI updates open WS clients live."""
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "m099.log"
            with TessentShellRuntime() as sh:
                load_generic_stdcell_library(sh.cell_registry)
                sh.session.set_logfile_handling(log_file, replace=True)
                sh.session.design = _build_viz_dut("m099_soc")
                attach_visualizer_server(sh.dispatcher)

                st = json.loads(
                    sh.eval("open_visualizer -display instance_browser,drc_browser,flat_schematic,transcript -port 0 -no_browser -json")
                )
                try:
                    port = int(st["port"])
                    with VisualizerWsClient("127.0.0.1", port) as ws:
                        # 1. Verify initial state.init frame received immediately upon WebSocket connect
                        init_msg = ws.recv_json(timeout=3.0)
                        self.assertEqual(init_msg["method"], "state.init")
                        self.assertEqual(init_msg["params"]["design"]["name"], "m099_soc")

                        # 2. GUI -> Shell over WebSocket JSON-RPC
                        ws.send_rpc(1, "set_preferences", {"theme": "high-contrast"})
                        ws.send_rpc(2, "open_window", {"window": "hdl_viewer"})
                        ws.send_rpc(3, "select_objects", {"instances": ["u_ff0"], "pins": ["u_ff0/CK"]})
                        ws.send_rpc(4, "eval_command", {"command": "add_clocks 0 clk -period 100"})

                        replies: dict[int, dict] = {}
                        while len(replies) < 4:
                            frame = ws.recv_json(timeout=3.0)
                            if "id" in frame and frame["id"] in (1, 2, 3, 4):
                                replies[int(frame["id"])] = frame
                        for rid in (1, 2, 3, 4):
                            self.assertIn("result", replies[rid], f"RPC {rid} failed: {replies[rid]}")

                        # 3. GUI -> Shell over HTTP POST /api/rpc & REST GET /api/state
                        rpc_req = Request(
                            f"http://127.0.0.1:{port}/api/rpc",
                            data=json.dumps({"jsonrpc": "2.0", "id": 99, "method": "set_gate_level", "params": {"level": "design"}}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urlopen(rpc_req, timeout=3.0) as resp:
                            rpc_res = json.loads(resp.read().decode("utf-8"))
                            self.assertEqual(rpc_res["result"]["executed_command"], "set_gate_level -design")

                        with urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3.0) as resp:
                            state_json = json.loads(resp.read().decode("utf-8"))
                            self.assertEqual(state_json["visualizer"]["preferences"]["theme"], "high-contrast")
                            self.assertIn("hdl_viewer", state_json["visualizer"]["open_windows"])
                            self.assertEqual(state_json["visualizer"]["selection"]["instances"], ["u_ff0"])

                        # Confirm every GUI action emitted authentic // command: entries into TranscriptLogger & logfile
                        log_txt = log_file.read_text(encoding="utf-8")
                        self.assertIn("// command: set_visualizer_preferences -theme high-contrast", log_txt)
                        self.assertIn("// command: open_visualizer_window hdl_viewer", log_txt)
                        self.assertIn("// command: select_visualizer_objects -instances u_ff0 -pins u_ff0/CK", log_txt)
                        self.assertIn("// command: add_clocks 0 clk -period 100", log_txt)
                        self.assertIn("// command: set_gate_level -design", log_txt)

                        # 4. Shell -> GUI live WebSocket broadcast when CLI executes commands
                        sh.eval("set_system_mode analysis -ignore_errors")
                        sh.eval("check_design_rules -ignore_errors")

                        seen_cli_state = False
                        seen_cli_transcript = False
                        for _ in range(40):
                            pkt = ws.recv_json(timeout=2.0)
                            if pkt.get("method") == "transcript.append" and "check_design_rules" in pkt["params"].get("line", ""):
                                seen_cli_transcript = True
                            if pkt.get("method") == "state.updated" and pkt["params"].get("command") == "check_design_rules":
                                seen_cli_state = True
                            if seen_cli_state and seen_cli_transcript:
                                break
                        self.assertTrue(seen_cli_transcript, "Expected live transcript.append over WebSocket for CLI command")
                        self.assertTrue(seen_cli_state, "Expected live state.updated over WebSocket for CLI command")
                finally:
                    sh.eval("close_visualizer")


if __name__ == "__main__":
    unittest.main()
