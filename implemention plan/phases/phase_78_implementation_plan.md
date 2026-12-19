# Phase 78 Implementation Plan: Dockable 13-Window Tessent Visualizer Shell & Browsers

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 78 — Dockable 13-Window Tessent Visualizer Shell & Browsers
> **Milestones Covered:** `M100`
> **Status:** Completed (Verified against Phase 78 & M100 test suite)
> **Primary Modules:** `agent_mama/ui/static/index.html`, `agent_mama/ui/static/styles.css`, `agent_mama/ui/static/app.js`, `agent_mama/shell/commands_visualizer.py`, `agent_mama/ui/server.py`, `tests/test_phase78_visualizer_ui.py`

---

## 1. Goal & Scope

Build the complete **100% offline, zero-dependency, dockable 13-window Tessent Visualizer workspace** (`index.html`, `styles.css`, `app.js`) backed by structured browser/search/HDL snapshot & query commands in `commands_visualizer.py` and `server.py` (**Milestone M100**):

1. **13-Window Dockable Workspace (`agent_mama/ui/static/index.html`, `styles.css`, `app.js`):**
   - Multi-dock CSS Grid layout (**Left Dock**, **Center Tabs/Split Canvas**, **Right Inspector Dock**, **Bottom Console Dock**) with interactive **drag-to-resize split gutters**, **dock-zone reassignment** (`left`/`center`/`right`/`bottom`), window open/close toggles (`open_visualizer_window` / `close_visualizer_window`), and saved layout persistence (`save_visualizer_layout` / `restore_visualizer_layout`).
   - **Three Full CSS Themes:** `dark` (`[data-theme="dark"]`), `light` (`[data-theme="light"]`), and `high-contrast` (`[data-theme="high-contrast"]`) synchronized bidirectionally with `set_visualizer_preferences -theme ...`.
   - **All 13 Canonical Tessent Visualizer Windows:**
     1. `instance_browser`: Expandable hierarchical module/instance tree with scan/clock/pattern filters (`filter_instance_browser`).
     2. `library_browser`: Loaded cell library browser displaying cell role, scan capability, and pin counts with role/scan filters (`filter_library_browser`).
     3. `drc_browser`: Live DRC violations table (`occurrence_id`, `rule_id`, `family`, `severity`, `hier_instance`, `waived`) with family/severity/visualizable filters (`filter_drc_browser`).
     4. `flat_schematic`: Interactive gate-level schematic viewport container with live gate/net/selection cards and `gate_level` / `gate_report` toolbar controls (host for Phase 79 Sugiyama SVG/Canvas engine).
     5. `hierarchical_schematic`: Hierarchical block & port view supporting sub-module selection & drill-down.
     6. `hdl_viewer`: Line-numbered Verilog/SV + `.do`/`.testproc`/`.tcd` viewer/editor (`open_hdl_file`, `scroll_hdl_to_line`) with **Run**, **Step Line**, and **Apply/Save** actions executing real commands on the backend shell.
     7. `wave_generator`: Interactive waveform workspace host displaying loaded signal channels, pattern set summary, and clock controls (host for Phase 80 Canvas VCD engine).
     8. `pin_data`: Detailed pin/net inspector populated by `inspect_pin_data` (direction, net, cell pin, constraints, tied value, shift/capture state).
     9. `diagnosis_reports`: Live simulation summary, fault-grading breakdown (`DS`, `AU`, `ND`, `test_coverage`), and mismatch diagnostics table.
     10. `transcript`: Live colorized Tessent transcript stream (`// command:`, `// Note:`, `// Warning:`, `// Error:`) with interactive Tcl command prompt sending `eval_command` over WebSocket.
     11. `search_instances`: Glob/regex search UI executing `search_instances`.
     12. `search_pins`: Glob/regex pin search UI executing `search_pins`.
     13. `search_gate_pins`: Flattened `FlatModel` primitive gate-pin search UI executing `search_gate_pins`.

2. **Layer-3 Browser, Search, & HDL Inspection Commands (`agent_mama/shell/commands_visualizer.py`):**
   - Implement and register KB commands powering all 13 UI panes cleanly (plus JSON-serializable structured fields inside `build_visualizer_snapshot`):
     - `filter_instance_browser` (`-hierarchy`, `-scan_only`, `-clock`, `-pattern`, `-json`)
     - `filter_library_browser` (`-role`, `-scan_only`, `-pattern`, `-json`)
     - `search_instances` (`pattern` / `-pattern`, `-regex`, `-json`)
     - `search_pins` (`pattern` / `-pattern`, `-regex`, `-json`)
     - `search_gate_pins` (`pattern` / `-pattern`, `-regex`, `-json`)
     - `inspect_pin_data` (`target` / `-pin`, `-instance`, `-json`)
     - `open_hdl_file` (`file` / `-file`, `-line`, `-json`) and `scroll_hdl_to_line` (`line` / `-line`)
   - Enrich `build_visualizer_snapshot` with `hierarchy`, `library_details`, `hdl`, `pin_data`, and `diagnosis` sections so connecting clients receive complete state on `state.init` and `state.updated`.

3. **Layer-5 Server Enhancements & Cross-Probe RPCs (`agent_mama/ui/server.py`):**
   - Guarantee explicit standards-compliant MIME types (`.html`, `.css`, `.js`, `.json`, `.svg`) independent of Windows registry defaults.
   - Route browser/search/HDL JSON-RPC methods (`filter_instances`, `filter_library`, `search_instances`, `search_pins`, `search_gate_pins`, `inspect_pin`, `open_hdl`, `scroll_hdl`, `step_hdl`) through `_gui_to_tessent_command` -> `dispatcher.tcl.eval(...)` so every GUI search, filter, and cross-probe action logs real Tessent commands into `TranscriptLogger`.

> **Layering Constraint:** All backend search/browser state builders live in **Layer 3** (`agent_mama/shell/commands_visualizer.py`, zero `ui` imports), while static HTML/CSS/JS assets and `VisualizerServer` MIME/RPC routing stay cleanly in **Layer 5** (`agent_mama/ui/`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Implement Browser, Search & HDL Shell Commands (`agent_mama/shell/commands_visualizer.py`)
1. Implement snapshot enrichment (`hierarchy` tree from `DesignIR`, `library_details` from `CellLibraryRegistry`, `hdl` state `active_file`/`content`/`cursor_line`, `pin_data` active inspection record, `diagnosis` fault/sim metrics).
2. Implement Layer-3 handlers for `filter_instance_browser`, `filter_library_browser`, `search_instances`, `search_pins`, `search_gate_pins`, `inspect_pin_data`, `open_hdl_file`, and `scroll_hdl_to_line`, binding all 8 into `register_visualizer_commands(dispatcher)`.

### Step 2: Update `VisualizerServer` Static MIME & RPC Routing (`agent_mama/ui/server.py`)
1. Add explicit static asset Content-Type map (`.html`, `.css`, `.js`, `.json`, `.svg`) in `do_GET`.
2. Add JSON-RPC -> Tessent command translations for `filter_instances`, `filter_library`, `filter_drc`, `search_instances`, `search_pins`, `search_gate_pins`, `inspect_pin`, `open_hdl`, and `scroll_hdl`.

### Step 3: Build Dockable 13-Window Frontend Workspace (`agent_mama/ui/static/index.html`, `styles.css`, `app.js`)
1. Build semantic `index.html` containing header toolbar (Context/Mode pill, Theme selector `dark`/`light`/`high-contrast`, Gate Level toggle, Gate Report badges, Defer Updates switch, 13-Window visibility menu, Layout Save/Restore), 4 dockable regions (`left`, `center`, `right`, `bottom`) with resize gutters, and dedicated markup containers for all 13 panes.
2. Build `styles.css` with complete CSS variables for `dark`, `light`, and `high-contrast` themes, responsive split-dock grid, tab strips, resize handles, scrollable tables, syntax-friendly monospace HDL & transcript styling, and selection highlight classes.
3. Build pure-vanilla ES module `app.js` implementing:
   - WebSocket (`/ws`) auto-connect + JSON-RPC 2.0 client (with HTTP `/api/rpc` fallback),
   - Dock/tab/move/resize layout manager cleanly supporting all 13 panes,
   - Live renderers for every pane (`instance_browser`, `library_browser`, `drc_browser`, `flat_schematic`, `hierarchical_schematic`, `hdl_viewer` run/step/edit, `wave_generator`, `pin_data`, `diagnosis_reports`, `transcript`, `search_instances`, `search_pins`, `search_gate_pins`),
   - Unified cross-probing handler clicking any instance/pin/DRC/search result -> highlighting & updating `pin_data`, `flat_schematic`, and `hdl_viewer` simultaneously via real backend commands.

### Step 4: Phase 78 & Milestone M100 Verification (`tests/test_phase78_visualizer_ui.py`)
1. Verify all 3 static assets (`index.html`, `styles.css`, `app.js`) serve over HTTP 200 with exact MIME types (`text/html`, `text/css`, `application/javascript`), contain all 13 canonical window containers (`data-window="<name>"`), and define all 3 themes (`dark`, `light`, `high-contrast`) in CSS.
2. Verify all browser/search/HDL commands (`filter_instance_browser`, `filter_library_browser`, `search_instances`, `search_pins`, `search_gate_pins`, `inspect_pin_data`, `open_hdl_file`, `scroll_hdl_to_line`) via BOTH Tcl shell AND live WebSocket / HTTP JSON-RPC round-trips (`M100`).
3. Verify dock layout reconfiguration, resizing/dock persistence across all 13 windows, HDL `open_hdl_file` + `scroll_hdl_to_line` cross-probing, strict Layer-3 / Layer-5 isolation (`test_phase01_architecture.py`), and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/ui/static/index.html` (new — 13-window dockable Visualizer HTML shell)
- `agent_mama/ui/static/styles.css` (new — `dark`/`light`/`high-contrast` themes & dockable split-pane layout CSS)
- `agent_mama/ui/static/app.js` (new — WebSocket/JSON-RPC UI controller, 13 pane renderers, dock/resize/filter/search & HDL editor logic)
- `agent_mama/shell/commands_visualizer.py` (update — browser/search/HDL snapshot builders & shell command handlers)
- `agent_mama/ui/server.py` (update — static MIME overrides + browser/search/HDL JSON-RPC routes)
- `tests/test_phase78_visualizer_ui.py` (new — Phase 78 & Milestone M100 verification suite)
