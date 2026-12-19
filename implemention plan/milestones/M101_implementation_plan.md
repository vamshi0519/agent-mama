# Milestone M101 Implementation Plan: Interactive Schematic Cone + DRC Callouts & HDL Cross-Probe

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M101`
> **Phase Link:** Phase 79 — Interactive Flat & Hierarchical Schematic Engine + DRC Callouts (`agent_mama/ui/static/schematic.js`)
> **Status:** Completed (Verified against Phase 79 & M101 test suite)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M101:** Clicking any DRC in `drc_browser` renders the failing cone + DRC Callout Box + `gate_report` values and cross-probes to `hdl_viewer`.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M101-1` | Custom Sugiyama + Manhattan SVG Schematic Engine (`schematic.js`) | `GET /schematic.js` serves cleanly (`application/javascript`), rendering IEEE symbols (`DFF`, `SDFF`, `DLAT`, `ICG`, `MUX2`, `AND`, `OR`, `INV`, `TSD`, `RAM`), orthogonal Manhattan wires, zoom/pan, and minimap across `dark`, `light`, and `high-contrast` themes |
| `M101-2` | Interactive Trace, Path, Highlight (8 Colors), & Dofile Export | `add_schematic_connections` (`-forward`/`-backward`/`-to`), `add_schematic_path`, `highlight_schematic_objects` (colors `1..8`), `add_schematic_callout`, `expand_schematic_cone` / `collapse_schematic_cone`, `write_schematic_dofile`, and `export_schematic_svg` execute cleanly via shell & RPC |
| `M101-3` | DRC Browser Click -> Failing Cone + Callout Box + `gate_report` Values | Selecting/clicking a DRC (`analyze_drc` -> `analyze_drc_violation`) populates `schematic.drc_analysis` (`nodes`, `edges`, `table7_1` callout box) and renders gate pin `shift`/`capture` `gate_report` badges |
| `M101-4` | Simultaneous HDL Cross-Probing | Triggering DRC/gate inspection resolves instance/module `SourceSpan` and updates `hdl_viewer` (`open_hdl` / `scroll_hdl`) cleanly |

---

## 3. Target Files
- `agent_mama/ui/static/schematic.js`
- `agent_mama/ui/static/app.js`
- `agent_mama/ui/static/index.html`
- `agent_mama/ui/static/styles.css`
- `agent_mama/shell/commands_visualizer.py`
- `agent_mama/ui/server.py`
- `tests/test_phase79_schematic_viewer.py`
