# Milestone M099 Implementation Plan: Bidirectional GUI ↔ Shell Visualizer Synchronization

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M099`
> **Phase Link:** Phase 77 — Visualizer Backend Server & Live Shell Bridge (`agent_mama/ui/server.py`, `agent_mama/shell/commands_visualizer.py`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M099:** Every GUI action emits real Tessent commands to the Transcript, and every CLI command updates open Visualizer panes live.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M099-1` | Local HTTP + RFC 6455 WebSocket + JSON-RPC server (`open_visualizer`, `close_visualizer`) | Pure-stdlib server starts cleanly on loopback (`-port 0` / explicit port), honors `-display <panes>` for the 13 Visualizer windows, and exposes `/api/state`, `/api/rpc`, and `/ws` |
| `M099-2` | Preferences, gate level, gate report & update batching (`set_visualizer_preferences`, `set_gate_level`, `set_gate_report`, `defer_schematic_updates`) | Switches themes across `dark`, `light`, and `high-contrast`, toggles design/primitive gate display & shift/capture overlays, and buffers schematic redraws while `defer_schematic_updates on` until `off` |
| `M099-3` | GUI -> Shell command emission into Transcript | Every WebSocket / JSON-RPC GUI action (`open_window`, `set_preferences`, `select_objects`, `set_gate_level`, `eval_command`) executes a real Tessent command through `CommandDispatcher` and writes `// command:` + output into `TranscriptLogger` |
| `M099-4` | Shell -> GUI live WebSocket broadcast | Executing CLI commands (e.g., `add_clocks`, `check_design_rules`, `set_gate_report`) pushes real-time `transcript.append` & `state.updated` frames to connected WebSocket clients cleanly |

---

## 3. Target Files
- `agent_mama/shell/commands_visualizer.py`
- `agent_mama/shell/dispatcher.py`
- `agent_mama/ui/server.py`
- `agent_mama/ui/__init__.py`
- `agent_mama/cli.py`
- `tests/test_phase77_visualizer_server.py`
