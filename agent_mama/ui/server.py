"""Pure-Stdlib Local HTTP + RFC 6455 WebSocket + JSON-RPC 2.0 Visualizer Server (Phase 77, M099).

Layer 5 module (``agent_mama/ui/``): zero third-party dependencies. Serves
static workspace assets, REST ``/api/status`` & ``/api/state``, JSON-RPC 2.0
``POST /api/rpc``, and full-duplex WebSocket ``/ws`` streaming live shell
updates and dispatching GUI actions back as real Tessent commands into
``TranscriptLogger``.
"""

from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import socket
import struct
import threading
from typing import Any, Mapping
from urllib.parse import unquote, urlparse

from agent_mama.shell.commands_visualizer import (
    VisualizerBridge,
    build_visualizer_snapshot,
    get_pattern_vectors_page,
    slice_waveform_window,
)


_STATIC_MIME_MAP: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


STATIC_DIR = Path(__file__).resolve().parent / "static"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_DEFAULT_SHELL_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Agent MAMA — Tessent Visualizer</title></head>
<body><h1>Agent MAMA Tessent Visualizer</h1><div id="status">Backend Server Ready (Phase 77)</div></body>
</html>
"""


# =============================================================================
# RFC 6455 WebSocket Framing Helpers (Stdlib)
# =============================================================================


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket closed")
        buf.extend(chunk)
    return bytes(buf)


def send_ws_frame(sock: socket.socket, text: str, *, opcode: int = 0x1, mask: bool = False) -> None:
    """Encode and transmit a single RFC 6455 WebSocket frame."""
    payload = text.encode("utf-8") if opcode == 0x1 else text.encode("latin1")
    length = len(payload)
    mask_bit = 0x80 if mask else 0x00
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if mask:
        mkey = os.urandom(4)
        header.extend(mkey)
        masked = bytes(b ^ mkey[i % 4] for i, b in enumerate(payload))
        sock.sendall(bytes(header) + masked)
    else:
        sock.sendall(bytes(header) + payload)


def recv_ws_frame(sock: socket.socket) -> tuple[int, str]:
    """Read and decode a single RFC 6455 WebSocket frame returning ``(opcode, text)``."""
    b0, b1 = _recv_exact(sock, 2)
    opcode = b0 & 0x0F
    is_masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(sock, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(sock, 8))
    mkey = _recv_exact(sock, 4) if is_masked else b""
    raw = _recv_exact(sock, length) if length else b""
    if is_masked:
        raw = bytes(b ^ mkey[i % 4] for i, b in enumerate(raw))
    return opcode, raw.decode("utf-8", errors="replace")


# =============================================================================
# Lightweight Stdlib WebSocket Client (Self-Test & Local Agent Use)
# =============================================================================


class VisualizerWsClient:
    """Minimal pure-stdlib RFC 6455 WebSocket client for loopback connections."""

    def __init__(self, host: str, port: int, path: str = "/ws", timeout: float = 3.0) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        hdr_buf = bytearray()
        while b"\r\n\r\n" not in hdr_buf:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("Handshake closed")
            hdr_buf.extend(chunk)
        status_line = hdr_buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if "101" not in status_line:
            raise ConnectionError(f"WebSocket upgrade rejected: {status_line}")

    def send_rpc(self, rpc_id: int | str, method: str, params: dict[str, Any] | None = None) -> None:
        msg = json.dumps({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}})
        send_ws_frame(self.sock, msg, opcode=0x1, mask=True)

    def recv_json(self, timeout: float = 3.0) -> dict[str, Any]:
        self.sock.settimeout(timeout)
        while True:
            op, txt = recv_ws_frame(self.sock)
            if op == 0x8:
                raise ConnectionError("WebSocket peer closed")
            if op == 0x9:
                send_ws_frame(self.sock, "", opcode=0xA, mask=True)
                continue
            if op == 0x1:
                return json.loads(txt)

    def close(self) -> None:
        try:
            send_ws_frame(self.sock, "", opcode=0x8, mask=True)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass

    def __enter__(self) -> VisualizerWsClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


# =============================================================================
# Visualizer Server (HTTP + WebSocket + JSON-RPC 2.0)
# =============================================================================


class _WsConnection:
    __slots__ = ("sock", "lock", "closed")

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.lock = threading.Lock()
        self.closed = False

    def send_json(self, payload: Mapping[str, Any]) -> bool:
        if self.closed:
            return False
        text = json.dumps(payload)
        with self.lock:
            if self.closed:
                return False
            try:
                send_ws_frame(self.sock, text, opcode=0x1, mask=False)
                return True
            except Exception:
                self.closed = True
                return False


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class VisualizerServer:
    """Interactive Tessent Visualizer HTTP + WebSocket + JSON-RPC 2.0 host."""

    def __init__(self, dispatcher: Any, *, static_dir: Path | None = None) -> None:
        self.dispatcher = dispatcher
        self.static_dir = static_dir or STATIC_DIR
        self._httpd: _ReusableThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._exec_lock = threading.RLock()
        self._clients_lock = threading.Lock()
        self._clients: list[_WsConnection] = []
        self._subscribed = False
        self.host: str = "127.0.0.1"
        self.port: int = 0

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    @property
    def ws_url(self) -> str:
        return f"ws://{self.host}:{self.port}/ws"

    def start(self, host: str = "127.0.0.1", port: int = 0) -> dict[str, Any]:
        """Start the background HTTP/WebSocket server if not already running."""
        if self._httpd is not None:
            return {"host": self.host, "port": self.port, "url": self.url, "ws_url": self.ws_url}

        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                _ = (format, args)

            def _send_json(self, code: int, data: Any) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                route = parsed.path

                if route == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                    ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
                    if not ws_key:
                        self.send_error(400, "Missing Sec-WebSocket-Key")
                        return
                    accept = base64.b64encode(
                        hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
                    ).decode("ascii")
                    self.send_response(101, "Switching Protocols")
                    self.send_header("Upgrade", "websocket")
                    self.send_header("Connection", "Upgrade")
                    self.send_header("Sec-WebSocket-Accept", accept)
                    self.end_headers()
                    self.close_connection = True
                    server_ref._serve_websocket(self.connection)
                    return

                if route == "/api/status":
                    self._send_json(200, server_ref.dispatcher.visualizer_bridge.status_dict())
                    return

                if route == "/api/state":
                    with server_ref._exec_lock:
                        snap = build_visualizer_snapshot(server_ref.dispatcher)
                    self._send_json(200, snap)
                    return

                rel = "index.html" if route == "/" else unquote(route.lstrip("/"))
                if rel.startswith("static/"):
                    rel = rel[len("static/") :]
                target = (server_ref.static_dir / rel).resolve()
                if str(target).startswith(str(server_ref.static_dir.resolve())) and target.is_file():
                    ctype = _STATIC_MIME_MAP.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0]
                    raw = target.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype or "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                raw = _DEFAULT_SHELL_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path != "/api/rpc":
                    self.send_error(404, "Not Found")
                    return
                clen = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(clen) if clen > 0 else b"{}"
                try:
                    req = json.loads(body.decode("utf-8"))
                except Exception as exc:
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                    return
                resp = server_ref._dispatch_rpc_payload(req)
                self._send_json(200, resp)

        self._httpd = _ReusableThreadingHTTPServer((host, int(port)), _Handler)
        self.host, self.port = self._httpd.server_address[:2]
        self._subscribe_hooks()
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="AgentMamaVisualizerServer",
            daemon=True,
        )
        self._thread.start()
        return {"host": self.host, "port": self.port, "url": self.url, "ws_url": self.ws_url}

    def stop(self) -> None:
        """Stop listening sockets and unsubscribe shell listeners cleanly."""
        self._unsubscribe_hooks()
        with self._clients_lock:
            for c in self._clients:
                c.closed = True
                try:
                    send_ws_frame(c.sock, "", opcode=0x8, mask=False)
                except Exception:
                    pass
                try:
                    c.sock.close()
                except Exception:
                    pass
            self._clients.clear()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            try:
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _subscribe_hooks(self) -> None:
        if self._subscribed:
            return
        bridge: VisualizerBridge = self.dispatcher.visualizer_bridge
        bridge.subscribe(self._on_bridge_event)
        self.dispatcher.session.transcript.add_listener(self._on_transcript_line)
        self._subscribed = True

    def _unsubscribe_hooks(self) -> None:
        if not self._subscribed:
            return
        try:
            self.dispatcher.visualizer_bridge.unsubscribe(self._on_bridge_event)
        except Exception:
            pass
        try:
            self.dispatcher.session.transcript.remove_listener(self._on_transcript_line)
        except Exception:
            pass
        self._subscribed = False

    def _on_bridge_event(self, method: str, params: dict[str, Any]) -> None:
        self.broadcast(method, params)

    def _on_transcript_line(self, line: str) -> None:
        self.broadcast("transcript.append", {"line": line})

    def broadcast(self, method: str, params: dict[str, Any]) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        with self._clients_lock:
            alive: list[_WsConnection] = []
            for conn in self._clients:
                if conn.send_json(payload):
                    alive.append(conn)
            self._clients = alive

    def _serve_websocket(self, sock: socket.socket) -> None:
        conn = _WsConnection(sock)
        with self._clients_lock:
            self._clients.append(conn)
        try:
            with self._exec_lock:
                snap = build_visualizer_snapshot(self.dispatcher)
            conn.send_json({"jsonrpc": "2.0", "method": "state.init", "params": snap})
            sock.settimeout(None)
            while not conn.closed:
                op, text = recv_ws_frame(sock)
                if op == 0x8:
                    break
                if op == 0x9:
                    with conn.lock:
                        send_ws_frame(sock, "", opcode=0xA, mask=False)
                    continue
                if op != 0x1:
                    continue
                try:
                    req = json.loads(text)
                except Exception as exc:
                    conn.send_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                    continue
                resp = self._dispatch_rpc_payload(req)
                conn.send_json(resp)
        except (ConnectionError, OSError):
            pass
        finally:
            conn.closed = True
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)

    def _gui_to_tessent_command(self, method: str, params: Mapping[str, Any]) -> str | None:
        """Translate structured GUI actions into real Tcl/Tessent shell commands."""
        m = method.strip()
        if m == "eval_command":
            return str(params.get("command", "")).strip()
        if m == "open_window":
            return f"open_visualizer_window {params.get('window', '')}"
        if m == "close_window":
            return f"close_visualizer_window {params.get('window', '')}"
        if m == "set_preferences":
            parts = ["set_visualizer_preferences"]
            if params.get("theme"):
                parts.append(f"-theme {params['theme']}")
            if params.get("font_size") is not None:
                parts.append(f"-font_size {int(params['font_size'])}")
            if params.get("grid_snap") is not None:
                parts.append(f"-grid_snap {'on' if params['grid_snap'] else 'off'}")
            if params.get("symbol_style"):
                parts.append(f"-symbol_style {params['symbol_style']}")
            return " ".join(parts)
        if m == "set_gate_level":
            lvl = str(params.get("level", "primitive")).lstrip("-")
            return f"set_gate_level -{lvl}"
        if m == "set_gate_report":
            flags = " ".join(str(x) for x in params.get("flags", ()))
            rst = "-reset " if params.get("reset") else ""
            return f"set_gate_report {rst}{flags}".strip()
        if m == "defer_updates":
            return f"defer_schematic_updates {'on' if params.get('enabled') else 'off'}"
        if m == "select_objects":
            parts = ["select_visualizer_objects"]
            if params.get("append"):
                parts.append("-append")
            for k in ("instances", "pins", "nets"):
                vals = params.get(k)
                if vals:
                    joined = ",".join(str(x) for x in vals) if isinstance(vals, (list, tuple)) else str(vals)
                    parts.append(f"-{k} {{{joined}}}")
            return " ".join(parts)
        if m == "clear_selection":
            return "clear_visualizer_selection"
        if m == "refresh":
            return "refresh_visualizer"
        if m == "filter_instances":
            parts = ["filter_instance_browser", "-json"]
            if params.get("pattern"):
                parts.append(f"-pattern {{{params['pattern']}}}")
            if params.get("scan_only"):
                parts.append("-scan_only")
            if params.get("clock"):
                parts.append(f"-clock {{{params['clock']}}}")
            return " ".join(parts)
        if m == "filter_library":
            parts = ["filter_library_browser", "-json"]
            if params.get("pattern"):
                parts.append(f"-pattern {{{params['pattern']}}}")
            if params.get("role"):
                parts.append(f"-role {{{params['role']}}}")
            if params.get("scan_only"):
                parts.append("-scan_only")
            return " ".join(parts)
        if m == "filter_drc":
            parts = ["filter_drc_browser"]
            for k in ("family", "severity", "rule"):
                if params.get(k):
                    parts.append(f"-{k} {{{params[k]}}}")
            if params.get("visualizable_only"):
                parts.append("-visualizable_only")
            return " ".join(parts)
        if m in ("search_instances", "search_pins", "search_gate_pins"):
            parts = [m, "-json"]
            if params.get("regex"):
                parts.append("-regex")
            pat = params.get("pattern") or "*"
            parts.append(f"-pattern {{{pat}}}")
            return " ".join(parts)
        if m == "inspect_pin":
            tgt = params.get("target") or params.get("pin") or params.get("instance") or ""
            return f"inspect_pin_data -json {{{tgt}}}"
        if m == "open_hdl":
            fp = params.get("file", "")
            ln = int(params.get("line", 1))
            return f"open_hdl_file -json -line {ln} {{{fp}}}"
        if m == "scroll_hdl":
            return f"scroll_hdl_to_line {int(params.get('line', 1))}"
        if m == "analyze_drc":
            occ = params.get("occurrence_id") or params.get("rule_id") or ""
            return f"analyze_drc_violation {{{occ}}}"
        if m == "add_schematic_connections":
            parts = ["add_schematic_connections", "-json"]
            direction = str(params.get("direction", "forward")).lower()
            if direction == "backward":
                parts.append("-backward")
            elif direction == "forward":
                parts.append("-forward")
            if params.get("to"):
                parts.append(f"-to {{{params['to']}}}")
            if params.get("depth") is not None:
                parts.append(f"-depth {int(params['depth'])}")
            if params.get("color") is not None:
                parts.append(f"-color {int(params['color'])}")
            tgt = params.get("from") or params.get("target") or ""
            if tgt:
                parts.append(f"{{{tgt}}}")
            return " ".join(parts)
        if m == "add_schematic_path":
            parts = ["add_schematic_path", "-json"]
            if params.get("from"):
                parts.append(f"-from {{{params['from']}}}")
            if params.get("to"):
                parts.append(f"-to {{{params['to']}}}")
            if params.get("color") is not None:
                parts.append(f"-color {int(params['color'])}")
            return " ".join(parts)
        if m == "add_schematic_callout":
            parts = ["add_schematic_callout", "-json"]
            if params.get("id"):
                parts.append(f"-id {{{params['id']}}}")
            if params.get("title"):
                parts.append(f"-title {{{params['title']}}}")
            if params.get("text"):
                parts.append(f"-text {{{params['text']}}}")
            if params.get("severity"):
                parts.append(f"-severity {{{params['severity']}}}")
            if params.get("remediation"):
                parts.append(f"-remediation {{{params['remediation']}}}")
            if params.get("collapsed"):
                parts.append("-collapsed")
            parts.append(f"{{{params.get('target', '')}}}")
            return " ".join(parts)
        if m == "remove_schematic_callout":
            cid = params.get("id") or params.get("target") or ""
            return f"remove_schematic_callout {{{cid}}}"
        if m == "clear_schematic_callouts":
            return "clear_schematic_callouts"
        if m == "highlight_schematic":
            col = int(params.get("color", 1))
            objs = params.get("objects") or []
            if isinstance(objs, str):
                objs = [objs]
            joined = " ".join(f"{{{x}}}" for x in objs if x)
            return f"highlight_schematic_objects -json -color {col} {joined}".strip()
        if m == "unhighlight_schematic":
            objs = params.get("objects") or []
            if isinstance(objs, str):
                objs = [objs]
            joined = " ".join(f"{{{x}}}" for x in objs if x)
            return f"unhighlight_schematic_objects {joined}".strip()
        if m == "clear_schematic_highlights":
            return "clear_schematic_highlights"
        if m == "expand_cone":
            return f"expand_schematic_cone {{{params.get('target', '')}}}"
        if m == "collapse_cone":
            return f"collapse_schematic_cone {{{params.get('target', '')}}}"
        if m == "fit_schematic":
            return "fit_schematic"
        if m == "zoom_schematic":
            if params.get("reset"):
                return "zoom_schematic -reset"
            return f"zoom_schematic -factor {float(params.get('factor', 1.0))}"
        if m == "set_schematic_layout":
            parts = ["set_schematic_layout_options"]
            if params.get("direction"):
                parts.append(f"-direction {params['direction']}")
            if params.get("layer_spacing") is not None:
                parts.append(f"-layer_spacing {int(params['layer_spacing'])}")
            if params.get("node_spacing") is not None:
                parts.append(f"-node_spacing {int(params['node_spacing'])}")
            return " ".join(parts)
        if m == "clear_schematic":
            return "clear_schematic"
        if m == "remove_schematic_objects":
            objs = params.get("objects") or []
            if isinstance(objs, str):
                objs = [objs]
            joined = " ".join(f"{{{x}}}" for x in objs if x)
            return f"remove_schematic_objects {joined}".strip()
        if m == "write_schematic_dofile":
            fp = params.get("file")
            return f"write_schematic_dofile -file {{{fp}}}" if fp else "write_schematic_dofile"
        if m == "export_schematic_svg":
            fp = params.get("file")
            return f"export_schematic_svg -file {{{fp}}}" if fp else "export_schematic_svg"
        if m == "load_vcd":
            fp = params.get("file")
            return f"load_waveform_vcd -file {{{fp}}}" if fp else "load_waveform_vcd"
        if m == "add_waveform_signals":
            sigs = params.get("signals") or []
            joined = ",".join(str(x) for x in sigs) if isinstance(sigs, (list, tuple)) else str(sigs)
            return f"add_waveform_signals -signals {{{joined}}}"
        if m == "remove_waveform_signals":
            sigs = params.get("signals") or []
            joined = ",".join(str(x) for x in sigs) if isinstance(sigs, (list, tuple)) else str(sigs)
            return f"remove_waveform_signals -signals {{{joined}}}"
        if m == "set_waveform_radix":
            radix = str(params.get("radix", "hex")).lower()
            sig = params.get("signal")
            return f"set_waveform_radix -radix {radix} -signal {{{sig}}}" if sig else f"set_waveform_radix -radix {radix}"
        if m == "add_waveform_cursor":
            t_ps = int(params.get("time_ps", 0))
            name = params.get("name")
            return f"add_waveform_cursor -time_ps {t_ps} -name {{{name}}}" if name else f"add_waveform_cursor -time_ps {t_ps}"
        if m == "clear_waveform_cursors":
            return "clear_waveform_cursors"
        if m == "jump_waveform_time":
            t_ps = int(params.get("time_ps", 0))
            win = int(params.get("window_ps", 2000))
            return f"jump_waveform_time -time_ps {t_ps} -window_ps {win} -json"
        if m == "jump_waveform_mismatch":
            parts = ["jump_waveform_mismatch", "-json"]
            if params.get("pattern_id") is not None:
                parts.append(f"-pattern_id {int(params['pattern_id'])}")
            if params.get("window_ps") is not None:
                parts.append(f"-window_ps {int(params['window_ps'])}")
            return " ".join(parts)
        if m == "compare_waveforms":
            l = params.get("left", "")
            r = params.get("right", "")
            return f"compare_simulation_waveforms -left {{{l}}} -right {{{r}}} -json"
        if m == "read_patterns":
            fp = params.get("file", "")
            fmt = str(params.get("format", "")).strip().lower().lstrip("-")
            fmt_flag = f" -{fmt}" if fmt in ("stil", "wgl", "ascii", "binary", "patdb") else ""
            return f"read_patterns{fmt_flag} {{{fp}}}"
        if m == "report_clock_monitors":
            return "report_clock_monitors -json"
        return None

    def _dispatch_rpc_payload(self, req: Mapping[str, Any]) -> dict[str, Any]:
        rpc_id = req.get("id")
        method = str(req.get("method", ""))
        params = req.get("params") or {}
        if not isinstance(params, Mapping):
            params = {}

        try:
            with self._exec_lock:
                bridge: VisualizerBridge = self.dispatcher.visualizer_bridge
                if method == "ping":
                    res: Any = {"pong": True, "revision": bridge.revision}
                elif method == "get_status":
                    res = bridge.status_dict()
                elif method == "get_state":
                    res = build_visualizer_snapshot(self.dispatcher)
                elif method == "get_waveform_slice":
                    sigs = params.get("signals")
                    res = slice_waveform_window(
                        self.dispatcher,
                        start_ps=params.get("start_ps"),
                        end_ps=params.get("end_ps"),
                        signals=list(sigs) if isinstance(sigs, (list, tuple)) else None,
                        max_points=int(params.get("max_points", 8000)),
                    )
                elif method == "get_pattern_vectors":
                    res = get_pattern_vectors_page(
                        self.dispatcher,
                        offset=int(params.get("offset", 0)),
                        limit=int(params.get("limit", 50)),
                    )
                else:
                    tcl_cmd = self._gui_to_tessent_command(method, params)
                    if not tcl_cmd:
                        return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Unknown RPC method '{method}'."}}
                    out = self.dispatcher.tcl.eval(tcl_cmd, filename="<visualizer-gui>")
                    res = {
                        "executed_command": tcl_cmd,
                        "output": out,
                        "revision": bridge.revision,
                        "status": bridge.status_dict(),
                    }
            return {"jsonrpc": "2.0", "id": rpc_id, "result": res}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32000, "message": str(exc)}}


def attach_visualizer_server(dispatcher: Any) -> VisualizerServer:
    """Attach a Layer-5 ``VisualizerServer`` onto ``dispatcher.visualizer_bridge``."""
    server = VisualizerServer(dispatcher)
    bridge: VisualizerBridge = dispatcher.visualizer_bridge
    bridge.server_starter = server.start
    bridge.server_stopper = server.stop
    dispatcher.visualizer_server = server
    return server


__all__ = [
    "STATIC_DIR",
    "VisualizerServer",
    "VisualizerWsClient",
    "attach_visualizer_server",
    "recv_ws_frame",
    "send_ws_frame",
]
