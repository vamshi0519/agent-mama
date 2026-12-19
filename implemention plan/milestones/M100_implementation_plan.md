# Milestone M100 Implementation Plan: Dockable 13-Window Visualizer & Cross-Probing

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M100`
> **Phase Link:** Phase 78 — Dockable 13-Window Tessent Visualizer Shell & Browsers (`agent_mama/ui/static/`)
> **Status:** Completed (Verified against Phase 78 & M100 test suite)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M100:** All 13 Visualizer panes open, dock, resize, search, filter, and cross-probe cleanly across `dark`, `light`, and `high-contrast` themes.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M100-1` | All 13 Visualizer panes present, toggleable, dockable & resizable | `index.html` + `styles.css` + `app.js` serve cleanly over HTTP (`/`, `/styles.css`, `/app.js`) with all 13 canonical window containers (`instance_browser` .. `search_gate_pins`), dock zone switching (`left`/`center`/`right`/`bottom`), split-gutter resizing, and `open_visualizer -display all` |
| `M100-2` | Three full CSS themes (`dark`, `light`, `high-contrast`) | `styles.css` defines custom-property palettes for `dark`, `light`, and `high-contrast`, switchable cleanly via UI theme selector and `set_visualizer_preferences -theme ...` |
| `M100-3` | Live browser filtering & glob/regex searches | `filter_instance_browser`, `filter_library_browser`, `filter_drc_browser`, `search_instances`, `search_pins`, and `search_gate_pins` filter/query live `DesignIR`, `CellLibraryRegistry`, `DrcViolation`, and `FlatModel` data via both Tcl and WebSocket/HTTP RPC |
| `M100-4` | `hdl_viewer`, `pin_data` & cross-probe synchronization | `inspect_pin_data`, `open_hdl_file`, and `scroll_hdl_to_line` inspect selected objects, open/scroll `.v`/`.do`/`.testproc`/`.tcd` sources, support run/step execution from `hdl_viewer`, and log real Tessent commands to Transcript |

---

## 3. Target Files
- `agent_mama/ui/static/index.html`
- `agent_mama/ui/static/styles.css`
- `agent_mama/ui/static/app.js`
- `agent_mama/shell/commands_visualizer.py`
- `agent_mama/ui/server.py`
- `tests/test_phase78_visualizer_ui.py`
