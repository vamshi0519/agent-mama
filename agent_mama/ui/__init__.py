"""Tessent Visualizer backend server and 13-pane interactive workspace assets.

Layer 5 package: presentation layer interfacing with shell, core, and agents.
"""

from __future__ import annotations

from pathlib import Path

from agent_mama.ui.desktop import (
    find_edge_app_executable,
    launch_visualizer_desktop,
    resolve_runtime_root,
)
from agent_mama.ui.server import (
    VisualizerServer,
    VisualizerWsClient,
    attach_visualizer_server,
    recv_ws_frame,
    send_ws_frame,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

__all__ = [
    "STATIC_DIR",
    "VisualizerServer",
    "VisualizerWsClient",
    "attach_visualizer_server",
    "find_edge_app_executable",
    "launch_visualizer_desktop",
    "recv_ws_frame",
    "resolve_runtime_root",
    "send_ws_frame",
]
