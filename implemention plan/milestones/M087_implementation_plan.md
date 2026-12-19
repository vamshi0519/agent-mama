# Milestone M087 Implementation Plan: Native IEEE 1364 VCD & Indexed Waveform Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M087`
> **Phase Link:** Phase 69 — Native VCD Waveform Generator & Streamer
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M087:** Generated `.vcd` dumps capture all DUT ports, clocks, `scan_en`, scan chains, and testbench compare strobes cleanly.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M087-1` | Standard IEEE 1364 `.vcd` dump emitter (`VcdStreamingRecorder`) | Emits valid `$timescale`, `$scope`, `$var`, `$dumpvars`, and sorted `#timestamp` value changes covering all DUT ports, clocks, `scan_en`, scan chains, and testbench compare strobes |
| `M087-2` | Activation via `+define+VCD` & `-store_simulation_waveforms on` | Controls VCD dumping seamlessly through `SimulationPlusargs`, `SimulationOptions`, `set_simulation_options`, `run_testbench_simulations -vcd`, and `` `ifdef VCD `` testbench output |
| `M087-3` | Indexed window slicing (`VcdIndex` / `VcdIndexedReader`) | Indexes large `.vcd` dumps cleanly and slices arbitrary `[start_ps, end_ps]` windows with exact initial signal states and bounded transitions |
| `M087-4` | Shell VCD & Wave Generator inspection commands | `write_vcd`, `set_vcd_options`, `get_vcd_options`, `load_waveform_vcd`, `add_waveform_signals`, `remove_waveform_signals`, `set_waveform_radix`, `jump_waveform_time`, `jump_waveform_mismatch`, `add_waveform_cursor`, `clear_waveform_cursors`, and `compare_simulation_waveforms` pass end-to-end |

---

## 3. Target Files
- `agent_mama/sim/vcd_writer.py`
- `agent_mama/sim/simulator.py`
- `agent_mama/sim/__init__.py`
- `agent_mama/atpg/verilog_tb_writer.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase69_vcd_writer.py`
