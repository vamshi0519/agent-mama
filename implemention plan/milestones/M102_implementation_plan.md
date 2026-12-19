# Milestone M102 Implementation Plan: Smooth Parallel, Serial & SDF VCD Waveforms + Mismatch Cross-Probing

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M102`
> **Phase Link:** Phase 80 — Interactive Waveform Viewer (`wave_generator`) & Pattern Loader UI (`agent_mama/ui/static/waveform.js`)
> **Status:** Completed (Verified against Phase 80 & M102 test suite)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M102:** Parallel, Serial, and SDF VCD waveforms render smoothly with interactive cycle/mismatch cross-probing.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M102-1` | High-Speed Canvas VCD Viewer + Signal Tree & Radix (`hex`/`bin`/`dec`) | `GET /waveform.js` serves cleanly (`application/javascript`), Signal Tree displays VCD scopes/signals, `set_waveform_radix` switches bus formatting (`hex`/`bin`/`dec`/`signed`), and `get_waveform_slice` streams windowed transitions cleanly for Canvas rendering |
| `M102-2` | Parallel, Serial & SDF VCD + `.testproc` Cycle Grid & Cursors | Loading Parallel, Serial, and SDF VCD traces renders cycle boundaries from `.testproc` `timeplate`, supports `add_waveform_cursor` / `clear_waveform_cursors` with `Δt` readout, and exposes SDF timing alerts cleanly |
| `M102-3` | Clock Monitor Badges & `read_patterns` Vector Table Inspector | `wave_generator` displays `MonitorReport` (`clock_edges_checked`, `clock_violations`, `shift_mismatches`) pass/fail badges (`report_clock_monitors`), and `read_patterns` + `get_pattern_vectors` populate the paginated PI/PO/scan vector inspector |
| `M102-4` | Interactive Mismatch Click-to-Jump & Schematic Cross-Probe | Invoking `jump_waveform_mismatch` centers the waveform viewport on the failing pattern/cycle timestamp and cross-probes/highlights the failing signal in `flat_schematic` (`select_objects` + `highlight_schematic`) |

---

## 3. Target Files
- `agent_mama/ui/static/waveform.js`
- `agent_mama/ui/static/app.js`
- `agent_mama/ui/static/index.html`
- `agent_mama/ui/static/styles.css`
- `agent_mama/shell/commands_visualizer.py`
- `agent_mama/ui/server.py`
- `tests/test_phase80_waveform_viewer.py`
