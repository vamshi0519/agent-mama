# Phase 77 Implementation Plan: Visualizer Backend Server & Live Shell Bridge

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release (Phases 77–84)
> **Phase:** Phase 77 — Visualizer Backend Server & Live Shell Bridge
> **Milestones Covered:** `M099`
> **Status:** Completed
> **Primary Modules:** `agent_mama/shell/commands_visualizer.py`, `agent_mama/ui/server.py`, `agent_mama/ui/__init__.py`, `agent_mama/shell/dispatcher.py`, `agent_mama/cli.py`, `tests/test_phase77_visualizer_server.py`

---

## 1. Goal & Scope

Build the **Tessent Visualizer Backend Server & Bidirectional Live Shell Bridge** cleanly obeying Agent MAMA's strict zero-dependency (`pyproject.toml: dependencies = []`) and acyclic Layer-3 / Layer-5 boundaries (**Milestone M099**):

1. **Layer-3 Shell Visualizer Controller & State Synchronization (`agent_mama/shell/commands_visualizer.py`, `dispatcher.py`):**
   - **Canonical 13-Pane Window Model (`VISUALIZER_WINDOWS`):** Manage visibility, docking layout, and active focus across all 13 Tessent Visualizer panes (`instance_browser`, `library_browser`, `drc_browser`, `flat_schematic`, `hierarchical_schematic`, `hdl_viewer`, `wave_generator`, `pin_data`, `diagnosis_reports`, `transcript`, `search_instances`, `search_pins`, `search_gate_pins`).
   - **Live Session State & Preferences (`VisualizerState`, `VisualizerPreferences`, `build_visualizer_snapshot`):**
     - Themes: `"dark"` (default), `"light"`, `"high-contrast"` + font/grid/symbol settings (`set_visualizer_preferences` / `get_visualizer_preferences`).
     - Schematic view controls: `set_gate_level` (`-design` / `-primitive`), `set_gate_report` (propagating `GateReportOptions` shift/capture/type/pin annotations), and `defer_schematic_updates` (`on` / `off` queueing batched edits and flushing updates upon `off` or `refresh_visualizer`).
     - Cross-probe selection: `select_visualizer_objects`, `clear_visualizer_selection`, `get_visualizer_selection`.
     - Window & layout management: `open_visualizer` (`-display`, `-port`, `-host`, `-theme`, `-no_browser`), `close_visualizer`, `open_visualizer_window`, `close_visualizer_window`, `list_visualizer_windows`, `get_visualizer_status`, `refresh_visualizer`, `save_visualizer_layout`, `restore_visualizer_layout`.
   - **Event & Transcript Bridge:** Thread-safe pub-sub listener list on `VisualizerBridge` + lightweight notification hook inside `CommandDispatcher.dispatch_argv` pushing incremental updates (`state.updated`, `transcript.append`, `schematic.deferred_flush`) to attached Layer-5 server clients on every CLI command.
   - **Plug-in Server Factory Pattern:** Layer-3 `VisualizerBridge` invokes an optional injected `server_factory` callback attached by Layer 5 (`agent_mama/ui/server.py` / `agent_mama/cli.py`), guaranteeing zero Layer-3 -> Layer-5 static import violations (`test_phase01_architecture.py`).

2. **Layer-5 Pure-Stdlib HTTP + RFC 6455 WebSocket + JSON-RPC 2.0 Server (`agent_mama/ui/server.py`, `agent_mama/ui/__init__.py`, `agent_mama/cli.py`):**
   - **`VisualizerServer` (HTTP + WebSocket + JSON-RPC 2.0 on `127.0.0.1:<port>`):**
     - Implemented purely with Python stdlib (`http.server.ThreadingHTTPServer`, `socket`, `hashlib`, `base64`, `threading`, `json`) — zero third-party packages.
     - **REST / Static Endpoints:** `GET /` and `GET /static/*` serving `agent_mama/ui/static/`, `GET /api/status`, `GET /api/state`.
     - **JSON-RPC 2.0 Endpoint (`POST /api/rpc`) & Live WebSocket (`GET /ws` RFC 6455 Upgrade):**
       - Supports incoming GUI JSON-RPC calls: `ping`, `get_state`, `get_status`, `eval_command`, `open_window`, `close_window`, `set_preferences`, `set_gate_level`, `set_gate_report`, `defer_updates`, `select_objects`, `clear_selection`, `refresh`.
       - **GUI -> Shell Guarantee:** UI interaction methods (`open_window`, `set_preferences`, `select_objects`, `set_gate_level`, `set_gate_report`, `eval_command`) translate into and execute real Tessent shell commands via `dispatcher.eval(...)` under a reentrant thread lock so every GUI action logs authentic `// command:` + timestamp entries into `TranscriptLogger`.
       - **Shell -> GUI Guarantee:** CLI executions on `dispatcher` immediately broadcast JSON-RPC notifications (`method: "state.updated"`, `method: "transcript.append"`) over all open WebSocket connections (respecting `defer_schematic_updates` until resumed/flushed).
   - **Auto-Attachment (`attach_visualizer_to_runtime` / CLI integration):** Bind `VisualizerServer` factory onto `TessentShellRuntime` cleanly inside `agent_mama/ui/server.py` and `agent_mama/cli.py` so `open_visualizer` in CLI or embedded sessions starts the live HTTP/WS server seamlessly.

> **Layering Constraint:**
> - `agent_mama/shell/commands_visualizer.py` is **Layer 3** (`agent_mama.shell`): imports only stdlib, Layer 0 (`errors`, `knowledge`), Layer 1 (`core`), Layer 2 (`dft` read-only types), and `agent_mama.shell`. Never imports `ui` or `agents`.
> - `agent_mama/ui/server.py` and `agent_mama/cli.py` are **Layer 5**: may import `shell`, `core`, `dft`, `errors`, `logging_config` cleanly.

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Layer-3 Visualizer Controller & Shell Commands (`agent_mama/shell/commands_visualizer.py`, `dispatcher.py`)
1. Define `VisualizerPreferences`, `VisualizerSelection`, `VisualizerBridge`, `VISUALIZER_WINDOWS`, and `build_visualizer_snapshot(dispatcher)` in `agent_mama/shell/commands_visualizer.py`.
2. Implement `register_visualizer_commands(dispatcher)` binding/updating:
   - `open_visualizer`, `close_visualizer`, `open_visualizer_window`, `close_visualizer_window`, `list_visualizer_windows`,
   - `set_visualizer_preferences`, `get_visualizer_preferences`, `get_visualizer_status`, `refresh_visualizer`,
   - `set_gate_level`, `set_gate_report` (broadcast-aware), `defer_schematic_updates`,
   - `select_visualizer_objects`, `clear_visualizer_selection`, `get_visualizer_selection`, `save_visualizer_layout`, `restore_visualizer_layout`.
3. Wire `self.visualizer_bridge = VisualizerBridge(...)` and `register_visualizer_commands(self)` cleanly in `CommandDispatcher.__init__`, plus post-command notification inside `CommandDispatcher.dispatch_argv` (updating transcript & broadcasting state deltas).

### Step 2: Implement Layer-5 Pure-Stdlib HTTP + WebSocket + JSON-RPC Server (`agent_mama/ui/server.py`, `agent_mama/ui/__init__.py`, `agent_mama/cli.py`)
1. Implement complete RFC 6455 WebSocket handshake (`Sec-WebSocket-Accept`), text frame reader/writer (handling small `<126`, 16-bit `126`, masked client->server frames, close/ping/pong frames cleanly), and client connection registry.
2. Implement `VisualizerServer` (`start(host, port)`, `stop()`, `url`, `ws_url`, `port`, `broadcast(method, params)`) handling HTTP REST, static file serving (`agent_mama/ui/static/`), JSON-RPC 2.0 `POST /api/rpc`, and WebSocket `GET /ws`.
3. Implement `attach_visualizer_server(dispatcher)` attaching `VisualizerServer` factory onto `dispatcher.visualizer_bridge` so `open_visualizer` / `close_visualizer` directly manage the live TCP socket server, and hook into `agent_mama/cli.py` CLI runtime startup.
4. Provide a small stdlib `VisualizerWsTestClient` helper inside `agent_mama/ui/server.py` (or test utility) for clean WebSocket + JSON-RPC verification without external deps.

### Step 3: Write Phase 77 & Milestone M099 Verification Suite (`tests/test_phase77_visualizer_server.py`)
1. **Visualizer Lifecycle, `-display`, Themes & `defer_schematic_updates`:**
   - Test `list_visualizer_windows` (all 13 canonical panes), `open_visualizer -display drc_browser,flat_schematic -port 0 -no_browser`, `open_visualizer_window`, `close_visualizer_window`, `set_visualizer_preferences -theme dark|light|high-contrast`, `set_gate_level -primitive|-design`, `set_gate_report shift capture`, `save_visualizer_layout` / `restore_visualizer_layout`, and `close_visualizer`.
2. **Bidirectional GUI ↔ Shell Sync (`M099`):**
   - Connect a real RFC 6455 WebSocket client to `/ws` AND send JSON-RPC `POST /api/rpc` calls (`select_objects`, `set_preferences`, `open_window`, `set_gate_level`, `eval_command`):
     - Verify every GUI RPC action executes real Tessent commands and appends authentic `// command:` + timestamped lines to `TranscriptLogger`!
     - Verify executing CLI commands (`read_verilog`/`add_clocks`, `check_design_rules`, `set_gate_report`, `defer_schematic_updates on` -> batched edits -> `defer_schematic_updates off`) pushes live `transcript.append` and `state.updated` WebSocket frames to connected GUI clients!
3. **Architecture & Regression Verification:**
   - Verify strict layer boundaries & zero third-party deps via `test_phase01_architecture.py`, `test_phase42_stage_f_finale.py` (especially `set_gate_report`), `test_phase77_visualizer_server.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/shell/commands_visualizer.py` (new — Layer-3 `VisualizerState`, `VisualizerBridge`, snapshot builder, and all core Visualizer commands)
- `agent_mama/shell/dispatcher.py` (attach `visualizer_bridge`, register Visualizer commands, post-command observer broadcast)
- `agent_mama/ui/server.py` (new — Layer-5 pure-stdlib HTTP + RFC 6455 WebSocket + JSON-RPC 2.0 `VisualizerServer` & bidirectional sync)
- `agent_mama/ui/__init__.py` (export `VisualizerServer`, `attach_visualizer_server`)
- `agent_mama/cli.py` (auto-attach `attach_visualizer_server` onto interactive/batch CLI runtimes)
- `tests/test_phase77_visualizer_server.py` (new — Phase 77 & Milestone M099 unit + live WebSocket/RPC integration tests)
