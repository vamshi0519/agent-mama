# Milestone M106 Implementation Plan: Standalone AgentMAMA.exe Visualizer Launch

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M106`
> **Phase Link:** Phase 84 — Standalone Windows Packaging & Final Release Verification
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M106:** Standalone `AgentMAMA.exe` launches cleanly on Windows with all 13 Visualizer windows operational.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M106-1` | Standalone `AgentMAMA.exe` Binary | `release/AgentMAMA/AgentMAMA.exe` builds cleanly and launches without requiring Python on `PATH` |
| `M106-2` | Native Desktop Host (`agent_mama/ui/desktop.py`) | Starts `VisualizerServer` on `127.0.0.1:<port>`, serves bundled static UI (`index.html`, `app.js`, `schematic.js`, `waveform.js`, `styles.css`), and supports Edge/WebView2 `--app` host + `--smoke-test` |
| `M106-3` | All 13 Visualizer Windows Operational | Snapshot & HTTP/JSON-RPC endpoints verify all 13 canonical Visualizer windows (`instance_browser`, `library_browser`, `drc_browser`, `flat_schematic`, `hierarchical_schematic`, `hdl_viewer`, `wave_generator`, `pin_data`, `scan_chain_viewer`, `fault_browser`, `transcript_console`, `agent_chat`, `compare_view`) are registered and responsive |

---

## 3. Target Files
- `agent_mama/ui/desktop.py`
- `agent_mama/cli.py`
- `agent_mama_main.py`
- `build_release.py`
- `release/AgentMAMA/AgentMAMA.exe`
- `tests/test_phase84_release_packaging.py`
