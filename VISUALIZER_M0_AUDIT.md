# Agent MAMA Visualizer — M0 Frontend Audit

**Audit ID:** AM-VIS-M0-001  
**Status:** INITIAL REMOTE-SOURCE AUDIT — LOCAL RUNTIME BASELINE PENDING  
**Audit branch:** `audit/visualizer-m0-frontend`  
**Base:** `main`  
**Date:** 2026-12-21

## 1. Scope and protection boundary

This audit is restricted to the existing Visualizer frontend assets and their current UI organization.

**Backend protection is mandatory.** No backend files, Python server code, WebSocket/JSON-RPC implementation, API contracts, DesignIR/FlatModel, DRC/scan/fault/ATPG engines, or backend tests were modified by this audit. Future work must reuse existing backend behavior and data contracts. If a frontend feature appears to require backend changes, stop and request explicit project-owner approval.

## 2. Frontend source inventory

The following existing assets were inspected on `main`:

| Asset | Main branch size | Current responsibility |
|---|---:|---|
| `agent_mama/ui/static/index.html` | 249 lines | Visualizer shell, dock zones, and 13 pane templates |
| `agent_mama/ui/static/app.js` | 614 lines | Pane orchestration, UI events, snapshot rendering, cross-probing, and RPC client |
| `agent_mama/ui/static/styles.css` | 320 lines | Themes, dock layout, pane and control styling |
| `agent_mama/ui/static/schematic.js` | 634 lines | Flat and hierarchical schematic rendering and interactions |
| `agent_mama/ui/static/waveform.js` | 462 lines | VCD waveform and pattern-vector UI |

The main-branch HTML defines 13 panes: Instance Browser, Library Browser, DRC Browser, Flat Schematic, Hierarchical Schematic, HDL Viewer, Wave Generator, Pin Data, Diagnosis Reports, Transcript, Search Instances, Search Pins, and Search Gate Pins.

## 3. Existing frontend capabilities observed

- Four dock zones (left, center, right, bottom), pane tabs, pane visibility controls, and dock movement.
- Dark, light, and high-contrast theme selection.
- Existing instance, library, DRC, pin, gate-pin, and instance-search views.
- Flat and hierarchical schematic views, with selection/cross-probing hooks.
- HDL source display and editor UI.
- Waveform and pattern-vector views.
- Transcript and diagnosis views.
- UI controls for refresh, layout save/restore, and pane selection.

This is a source inspection only; it does not establish that every interaction works correctly in a running browser.

## 4. Hierarchical Instance Browser work already present on a feature branch

The existing branch `feat/visualizer-hierarchy-001` contains an initial hierarchical Instance Browser implementation. Compared with `main`, its changes are limited to these three frontend assets:

- `agent_mama/ui/static/app.js`: +130 / -13 lines
- `agent_mama/ui/static/index.html`: +3 / -0 lines
- `agent_mama/ui/static/styles.css`: +78 / -0 lines

The branch adds path-based tree construction, expand/collapse state, Expand All, Collapse All, Reset filter, module/cell labels, scan badges, and selection via the existing cross-probe function.

The branch comparison reports that it has **3 commits ahead and 2 commits behind** `main`. Its file-level diff contains only the three frontend assets listed above. It is therefore not safe to merge as-is without reconciling the branch with the current `main` history and reviewing the resulting diff.

## 5. Initial review observations and risks

1. The main-branch Instance Browser currently renders a flat table. The hierarchy enhancement exists on a separate feature branch and is not yet part of `main`.
2. The hierarchy implementation synthesizes intermediate tree nodes from instance-path strings. This must be checked against real design snapshots, including the repository's actual path separator conventions and escaped/array identifiers.
3. Filtering uses the existing `filter_instances` RPC method and then builds the visible tree from returned rows. Validate ancestor visibility, empty results, reset behavior, and Expand/Collapse behavior after filtering.
4. The hierarchy UI calls the existing `crossProbe` function for selection. Validate that selecting both intermediate module nodes and leaf cells resolves to the intended design object.
5. No browser-level interaction run was performed as part of this remote-source audit. A source diff alone is not acceptance evidence.

## 6. Test and validation status

| Validation item | Status |
|---|---|
| Inspect main-branch frontend source | Completed |
| Inspect existing hierarchy feature-branch source | Completed |
| Confirm hierarchy branch file scope | Completed — frontend files only |
| Check GitHub Actions pull-request runs for the hierarchy commit | No runs returned |
| JavaScript syntax check in a local runtime | Not run |
| Browser smoke test | Not run |
| Expand/Collapse/Filter/Reset interaction test | Not run |
| Cross-probe against a live design snapshot | Not run |
| Responsive/theme regression test | Not run |

**M0 is not complete.** Local runtime and browser validation remain required. No tests are being reported as passed.

## 7. Required next checks before M0 sign-off

1. Run the existing Visualizer locally using the current `main` baseline.
2. Record browser console errors and verify all 13 panes load.
3. Exercise dock tabs, pane open/close/move, theme switching, and layout controls.
4. Validate the existing hierarchy feature branch against representative hierarchical designs:
   - a four-block hierarchy;
   - the 18-flop / three-chain design;
   - an integrated SoC hierarchy, when available.
5. Exercise expand/collapse, filter, reset, selection, and cross-probing.
6. Reconcile the feature branch with current `main` in a new or updated frontend-only branch; inspect the final changed-file list before any PR is considered.
7. Record exact commands, outputs, and screenshots/evidence before declaring M0 complete.

## 8. Change-control declaration

This audit introduced no application-code changes. It does not approve merging `feat/visualizer-hierarchy-001`, and it does not declare M0 or M1 complete.

All subsequent implementation work must remain frontend-only under the locked plan `VISUALIZER_REPLICA_PLAN_LOCKED.md`.
