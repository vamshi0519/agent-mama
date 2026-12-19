# Milestone M096 Implementation Plan: BoundaryScan Compliant `.bsdl` & Boundary-Scan Testbench

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M096`
> **Phase Link:** Phase 75 (Part B) — BoundaryScan (IEEE 1149.1/1149.6) Plugin (`agent_mama/dft/plugins/bscan_plugin.py`)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M096:** BoundaryScan generates compliant `.bsdl` and boundary-scan testbench.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M096-1` | `BoundaryScan` TAP + `BC_1`/`BC_2`/`BC_4`/`BC_7` insertion & `.tcd_bscan` / TSDB emission | Inserts flattenable IEEE 1149.1 TAP + IR + boundary scan chain into `DesignIR`, respects `linkage` exclusions and `compliance_enable` constraints, and persists `.tcd_bscan` + `.bsdl` in `tsdb_outdir/instruments/<design>_<id>_bscan.instrument/` |
| `M096-2` | Compliant `.bsdl` generation, round-trip & compliance audit (`write_bsdl`, `read_bsdl`, `check_bsdl`) | Emits IEEE 1149.1-compliant BSDL matching design ports, `PIN_MAP`, TAP pins, instruction opcodes (`BYPASS`=all-1s, `EXTEST`, `INTEST`, `SAMPLE`/`PRELOAD`, `IDCODE`), and contiguous `BOUNDARY_REGISTER` cells; passes `check_bsdl` cleanly and catches faulted BSDL/opcode configs under `BSCAN` DRC rules |
| `M096-3` | Boundary-scan vector & SVF generation (`create_boundary_scan_patterns`) | Produces cycle-accurate `EXTEST`, `INTEST`, `SAMPLE`/`PRELOAD`, `IDCODE`, and `BYPASS` vectors (`PatternSet` + optional `.svf`) through the TAP FSM |
| `M096-4` | Self-checking boundary-scan Verilog testbench simulation pass | Writes executable Verilog testbench (`-verilog`) passing `run_testbench_simulations` against the inserted gate-level TAP + boundary-scan hardware with zero mismatches |

---

## 3. Target Files
- `agent_mama/dft/plugins/bscan_plugin.py`
- `agent_mama/dft/plugins/__init__.py`
- `agent_mama/shell/commands_dft_spec.py`
- `tests/test_phase75_bscan_plugin.py`
