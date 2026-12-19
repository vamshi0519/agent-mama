# Phase 79 Implementation Plan: Interactive Flat & Hierarchical Schematic Engine + DRC Callouts

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Stage:** Stage L — Tessent Visualizer (13 Windows), Multi-Agent Brain, QA & Standalone Release
> **Phase:** Phase 79 — Interactive Flat & Hierarchical Schematic Engine + DRC Callouts
> **Milestones Covered:** `M101`
> **Status:** Completed (Verified against Phase 79 & M101 test suite)
> **Primary Modules:** `agent_mama/ui/static/schematic.js`, `agent_mama/ui/static/app.js`, `agent_mama/ui/static/styles.css`, `agent_mama/shell/commands_visualizer.py`, `agent_mama/ui/server.py`, `tests/test_phase79_schematic_viewer.py`

---

## 1. Goal & Scope

Build the custom **interactive Flat & Hierarchical SVG/Canvas Schematic Engine + DRC Callout System** (`agent_mama/ui/static/schematic.js`) backed by Layer-3 schematic graph/callout/trace commands in `commands_visualizer.py` and WebSocket/JSON-RPC routing in `server.py` (**Milestone M101**):

1. **Sugiyama Layered Schematic Layout & Manhattan Orthogonal Routing (`agent_mama/ui/static/schematic.js`):**
   - Pure vanilla ES module (`ZERO` third-party libraries) implementing:
     - **Sugiyama Layered Graph Layout:** topological rank/layer assignment (with cycle-breaking for sequential feedback loops), barycentric edge-crossing minimization across layers, and deterministic `(x, y)` coordinate assignment for both **Flat Schematic** (`FlatModel` primitive gates + PI/PO/DFF/ICG/TSD/RAM) and **Hierarchical Schematic** (`DesignIR` module blocks + sub-module drill-down).
     - **Manhattan Orthogonal Wire Routing:** channelized vertical/horizontal trunk segments, port stubs, junction dots on multi-fanout nets, and clean signal labels.
     - **IEEE & Compact Logic Symbols:** distinct procedural SVG glyphs for `DFF`, `SDFF`, `DLAT`, `ICG`, `MUX2`/`MUX`, `AND`/`NAND`, `OR`/`NOR`, `XOR`/`XNOR`, `INV`, `BUF`, `TSD` (tri-state), `RAM`, and `PI`/`PO` primary ports.
     - **Interactive Viewport Controls:** wheel-zoom, drag-to-pan, fit-to-view, and synchronized corner **Minimap** viewport indicator across `dark`, `light`, and `high-contrast` CSS themes.
   - **Gate Report Pin Value Badges:** render live `gate_report` shift/capture/type/pin annotations directly on schematic gate pins and toggle cleanly with `set_gate_report` / UI toolbar buttons.
   - **DRC Callout Boxes (Expanded & Collapsed):** interactive floating SVG/HTML callout cards (`data-callout-id`) positioned beside failing seed/cone gates showing `occurrence_id`, `rule_id`, severity badge, `table7_1.callout_text`, and remediation hint, supporting collapsed hover-pill vs expanded card toggle (`add_schematic_callout`, `remove_schematic_callout`, `clear_schematic_callouts`).
   - **Right-Click Context Menu & 8 Highlight Colors:** right-click on any gate/pin/net opens a themed context menu triggering:
     - `Trace Forward` (`add_schematic_connections -forward`)
     - `Trace Backward` (`add_schematic_connections -backward`)
     - `Trace To Selected` (`add_schematic_connections -to`)
     - `Trace Path` (`add_schematic_path`)
     - `Expand Cone` / `Collapse Cone` (`expand_schematic_cone` / `collapse_schematic_cone`)
     - `Highlight Color 1..8` (`highlight_schematic_objects -color <1..8>`) / `Clear Highlights`
     - `Inspect Pin Data` / `Open in HDL Viewer` / `Write Schematic Dofile` (`write_schematic_dofile`) / `Export SVG` (`export_schematic_svg`).

2. **Layer-3 Schematic Graph, Trace, Highlight & Callout Commands (`agent_mama/shell/commands_visualizer.py`):**
   - Extend `VisualizerBridge` with stateful schematic overlay & trace tracking:
     - `schematic_objects` / `collapsed_cones`
     - `highlights` (`dict[str, int]` mapping gate/instance/net targets -> color index `1..8`)
     - `traced_connections` & `traced_paths`
     - `callouts` (active `add_schematic_callout` + auto-populated callouts when `analyze_drc_violation` runs)
     - `schematic_layout_options` (`direction`, `layer_spacing`, `node_spacing`, `orthogonal_routing`, `zoom`, `pan_x`, `pan_y`)
   - Implement and register KB schematic commands into `register_visualizer_commands(dispatcher)`:
     - `add_schematic_connections` (`-forward`, `-backward`, `-from`, `-to`, `-depth`, `-color`, `-json`)
     - `add_schematic_path` (`-from`, `-to`, `-color`, `-json`)
     - `add_schematic_callout` / `remove_schematic_callout` / `clear_schematic_callouts`
     - `highlight_schematic_objects` / `unhighlight_schematic_objects` / `clear_schematic_highlights`
     - `expand_schematic_cone` / `collapse_schematic_cone`
     - `fit_schematic`, `zoom_schematic`, `set_schematic_symbol_style`, `set_schematic_layout_options`, `get_schematic_layout_options`
     - `clear_schematic`, `remove_schematic_objects`, `write_schematic_dofile`, `export_schematic_svg`
   - Enrich `build_visualizer_snapshot(dispatcher)` with `"schematic"` payload containing:
     - `flat`: bounded deterministic subgraph nodes (`FlatGate` + `gate_report` shift/capture annotations) and edges ready for Sugiyama layout,
     - `hierarchical`: current scope module ports, sub-modules/leaf instances, and internal net connectivity,
     - `drc_analysis`: serialized `dispatcher.last_visualization_payload` (seed/backward/forward cone IDs, `nodes`, `edges`, `table7_1` callout details),
     - `highlights`, `traced_connections`, `traced_paths`, `callouts`, `layout_options`.

3. **Layer-5 RPC Translations & DRC-to-HDL Cross-Probing (`agent_mama/ui/server.py`, `agent_mama/ui/static/app.js`):**
   - Translate `analyze_drc`, `add_schematic_connections`, `add_schematic_path`, `add_schematic_callout`, `remove_schematic_callout`, `clear_schematic_callouts`, `highlight_schematic`, `clear_schematic_highlights`, `expand_cone`, `collapse_cone`, `write_schematic_dofile`, `export_schematic_svg`, `set_schematic_layout`, `clear_schematic`, and `fit_schematic` in `VisualizerServer._gui_to_tessent_command`.
   - Clicking any row in `drc_browser` triggers `analyze_drc` (logging `analyze_drc_violation <occurrence_id>`) AND cross-probes `pin_data` and `hdl_viewer` (resolving instance/module source `span` to `open_hdl` / `scroll_hdl`), switches focus cleanly to `flat_schematic`, and draws the failing cone + DRC Callout Box + `gate_report` badges.

> **Layering Constraint:** All schematic graph extraction, cone tracing, dofile export, SVG export metadata, and `VisualizerBridge` state reside strictly in **Layer 3** (`agent_mama/shell/commands_visualizer.py`, consuming Layer 1/2 models such as `DrcVisualizerBridge` and `FlatModel`, with zero imports from `ui`). Interactive Sugiyama/Manhattan SVG/Canvas rendering lives strictly in **Layer 5** (`agent_mama/ui/static/schematic.js` + `app.js` + `styles.css`).

---

## 2. Step-by-Step Implementation Plan

### Step 1: Extend Layer-3 `VisualizerBridge` & Schematic Commands (`agent_mama/shell/commands_visualizer.py`)
1. Add schematic state fields (`highlights`, `traced_connections`, `traced_paths`, `callouts`, `collapsed_cones`, `layout_options`) to `VisualizerBridge` and expose them cleanly in `status_dict()`.
2. Implement graph helpers over `FlatModel` and `DesignIR` (`_trace_flat_cone`, `_build_flat_schematic_subgraph`, `_build_hierarchical_schematic_graph`, `_render_backend_svg`) plus `DrcVisualizationPayload` synchronization inside `build_visualizer_snapshot`.
3. Implement and register all KB schematic handlers (`add_schematic_connections`, `add_schematic_path`, `add_schematic_callout`, `remove_schematic_callout`, `clear_schematic_callouts`, `highlight_schematic_objects`, `unhighlight_schematic_objects`, `clear_schematic_highlights`, `expand_schematic_cone`, `collapse_schematic_cone`, `fit_schematic`, `zoom_schematic`, `set_schematic_symbol_style`, `set_schematic_layout_options`, `get_schematic_layout_options`, `clear_schematic`, `remove_schematic_objects`, `write_schematic_dofile`, `export_schematic_svg`).
4. Ensure `analyze_drc_violation` broadcasts `"drc.analyzed"` / `"state.updated"` cleanly when executed via RPC or shell so live Visualizer clients auto-render the failing cone and callout box.

### Step 2: Update `VisualizerServer` RPC Routes (`agent_mama/ui/server.py`)
1. Add `_gui_to_tessent_command` mappings for `analyze_drc`, `add_schematic_connections`, `add_schematic_path`, `add_schematic_callout`, `remove_schematic_callout`, `clear_schematic_callouts`, `highlight_schematic`, `unhighlight_schematic`, `clear_schematic_highlights`, `expand_cone`, `collapse_cone`, `clear_schematic`, `fit_schematic`, `zoom_schematic`, `set_schematic_layout`, `write_schematic_dofile`, and `export_schematic_svg`.

### Step 3: Build Interactive Schematic Engine & Wire Frontend Integration (`agent_mama/ui/static/schematic.js`, `app.js`, `index.html`, `styles.css`)
1. Create `agent_mama/ui/static/schematic.js` implementing:
   - Sugiyama layered layout (`assignLayers`, crossing-minimization ordering, coordinate placement),
   - Manhattan orthogonal channel router with corner junctions,
   - IEEE & compact SVG gate symbol renderers (`DFF`, `SDFF`, `DLAT`, `ICG`, `MUX2`, `AND`, `NAND`, `OR`, `NOR`, `XOR`, `XNOR`, `INV`, `BUF`, `TSD`, `RAM`, `PI`/`PO`),
   - 8 highlight color classes (`hl-color-1`..`hl-color-8`), cone seed/backward/forward visual coding,
   - Zoom/pan transform + minimap overlay,
   - `gate_report` shift/capture/type/pin badges on pins,
   - Expandable/collapsible DRC Callout boxes (`expanded` & `collapsed` hover cards),
   - Right-click context menu dispatching schematic trace/highlight/callout/dofile/SVG commands,
   - Hierarchical module block schematic & click-to-drill-down breadcrumb navigation.
2. Update `index.html` (`<script type="module" src="/app.js">` + schematic toolbar controls such as Fit, Clear Traces/Highlights, Export SVG, Write Dofile), `styles.css` (IEEE SVG strokes/fills for `dark`/`light`/`high-contrast`, 8 highlight colors, callout box styling, context menu, minimap), and `app.js` (import `schematic.js` and wire `drc_browser` click -> `analyze_drc` + HDL `span` cross-probe).

### Step 4: Phase 79 & Milestone M101 Verification (`tests/test_phase79_schematic_viewer.py`)
1. Verify HTTP delivery of `/schematic.js` (`200 OK`, `application/javascript`) and presence of IEEE symbols, Sugiyama layout, Manhattan routing, 8 highlight colors, DRC callouts, and minimap in static assets.
2. Verify all newly registered schematic commands via Tcl shell (`add_schematic_connections -forward/-backward/-to`, `add_schematic_path`, `highlight_schematic_objects -color 1..8`, `add_schematic_callout`, `expand_schematic_cone` / `collapse_schematic_cone`, `write_schematic_dofile`, `export_schematic_svg`, `clear_schematic`).
3. Verify **Milestone M101** end-to-end over live WebSocket + HTTP JSON-RPC:
   - Execute `analyze_drc` (`analyze_drc_violation`) for a seeded DRC violation (`C1-1`) on a netlist with `FlatModel` + `DrcViolation` + HDL `SourceSpan`.
   - Confirm `/api/state` `schematic.drc_analysis` includes failing cone `nodes`, `edges`, `table7_1` callout details, and `gate_report` `shift_value`/`capture_value` annotations, alongside `callouts` and HDL cross-probe coordinates.
4. Run `test_phase79_schematic_viewer.py`, `test_phase78_visualizer_ui.py`, `test_phase77_visualizer_server.py`, `test_phase01_architecture.py`, and full `python -m unittest discover -s tests`.

---

## 3. Target Files
- `agent_mama/ui/static/schematic.js` (new — Sugiyama layout, Manhattan router, IEEE SVG gates, minimap, context menu, `gate_report` badges & DRC Callout boxes)
- `agent_mama/ui/static/app.js` (update — bind `schematic.js`, DRC click -> `analyze_drc` + HDL cross-probe, context menu RPCs)
- `agent_mama/ui/static/index.html` (update — schematic toolbar buttons & minimap/callout host elements)
- `agent_mama/ui/static/styles.css` (update — schematic SVG, 8 highlight colors, DRC callouts, minimap, context menu across 3 themes)
- `agent_mama/shell/commands_visualizer.py` (update — KB schematic/trace/callout/dofile/SVG commands + `build_visualizer_snapshot["schematic"]`)
- `agent_mama/ui/server.py` (update — JSON-RPC translations for schematic & `analyze_drc` actions)
- `tests/test_phase79_schematic_viewer.py` (new — Phase 79 & Milestone M101 verification suite)
