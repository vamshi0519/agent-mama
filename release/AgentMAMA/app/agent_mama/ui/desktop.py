"""Native Windows Desktop Visualizer Host for Agent MAMA (Phase 84, M106).

Layer 5 module (``agent_mama/ui/``): boots ``VisualizerServer`` on
``127.0.0.1:<port>``, resolves bundled static/KB paths across source,
portable-runtime, and PyInstaller frozen layouts, and launches a native
Edge/WebView2 ``--app`` window (with ``--smoke-test`` headless verification).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser

from agent_mama.shell import TessentShellRuntime
from agent_mama.shell.commands_visualizer import VISUALIZER_WINDOWS
from agent_mama.ui.server import VisualizerServer, attach_visualizer_server


def resolve_runtime_root() -> Path:
    """Resolve the base directory containing ``agent_mama`` assets."""
    env_home = os.environ.get("AGENT_MAMA_HOME")
    if env_home:
        p = Path(env_home).resolve()
        if p.exists():
            return p
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    return Path(__file__).resolve().parents[2]


def find_edge_app_executable() -> Path | None:
    """Locate Microsoft Edge (WebView2/Chromium host) on Windows."""
    which = shutil.which("msedge") or shutil.which("msedge.exe")
    if which:
        return Path(which)
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("LocalAppData", ""))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _verify_visualizer_http(url: str) -> dict[str, object]:
    """Verify HTTP ``/``, ``/api/status``, and ``/api/state`` on the live server."""
    with urllib.request.urlopen(f"{url}/", timeout=5.0) as resp:
        if resp.status != 200:
            raise RuntimeError(f"GET / returned HTTP {resp.status}")
        html_body = resp.read().decode("utf-8", errors="replace")
        if "Agent MAMA" not in html_body:
            raise RuntimeError("GET / did not return Agent MAMA Visualizer HTML")

    with urllib.request.urlopen(f"{url}/api/status", timeout=5.0) as resp:
        status_payload = json.loads(resp.read().decode("utf-8"))

    with urllib.request.urlopen(f"{url}/api/state", timeout=5.0) as resp:
        state_payload = json.loads(resp.read().decode("utf-8"))

    viz_state = state_payload.get("visualizer", {})
    avail_wins = viz_state.get("available_windows") or viz_state.get("open_windows", [])
    missing = [w for w in VISUALIZER_WINDOWS if w not in avail_wins]
    if missing:
        raise RuntimeError(f"Visualizer missing canonical windows: {missing}")

    return {
        "url": url,
        "status": status_payload.get("status", "ok"),
        "windows_count": len(avail_wins),
        "open_windows": list(viz_state.get("open_windows", [])),
        "available_windows": list(avail_wins),
    }


def launch_visualizer_desktop(
    *,
    smoke_test: bool = False,
    no_browser: bool = False,
    port: int = 0,
) -> int:
    """Boot the Tessent Visualizer server and optional native Windows app host."""
    static_dir = Path(__file__).resolve().parent / "static"
    if not static_dir.is_dir():
        alt_static = resolve_runtime_root() / "agent_mama" / "ui" / "static"
        if alt_static.is_dir():
            static_dir = alt_static

    with TessentShellRuntime() as sh:
        viz: VisualizerServer = attach_visualizer_server(sh.dispatcher)
        viz.static_dir = static_dir
        viz.start(host="127.0.0.1", port=port)
        try:
            url = f"http://127.0.0.1:{viz.port}"
            if smoke_test:
                info = _verify_visualizer_http(url)
                print(json.dumps(info, indent=2))
                return 0

            print(f"Agent MAMA Visualizer listening at {url} (13 panes ready)")
            if no_browser:
                try:
                    while True:
                        viz._stop_event.wait(1.0)
                        if viz._stop_event.is_set():
                            break
                except KeyboardInterrupt:
                    pass
                return 0

            edge_exe = find_edge_app_executable()
            if edge_exe is not None:
                with tempfile.TemporaryDirectory(prefix="agent_mama_edge_") as profile_dir:
                    proc = subprocess.Popen(
                        [
                            str(edge_exe),
                            f"--app={url}/",
                            "--new-window",
                            f"--user-data-dir={profile_dir}",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    try:
                        proc.wait()
                    except KeyboardInterrupt:
                        proc.terminate()
                return 0

            webbrowser.open(f"{url}/")
            try:
                input("Press Enter to stop Agent MAMA Visualizer...\n")
            except (EOFError, KeyboardInterrupt):
                pass
            return 0
        finally:
            viz.stop()
