# Milestone M075 Implementation Plan: Self-Checking Parallel & Serial Verilog Testbench Suite

> **Master Plan:** `C:\Users\NEELI\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M075`
> **Phase Link:** Phase 59 — Verilog Self-Checking Testbench Writer (Parallel & Serial)
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M075:** Both `-parallel` and `-serial` Verilog testbenches + `.vec`/`.cfg`/`.name` files generate cleanly for any design.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M075-1` | 5-file Verilog testbench bundle | `write_patterns <pat>.v -verilog [-parallel \| -serial]` writes `<pat>.v`, `<pat>.v.<N>.vec`, `<pat>.v.cfg`, `<pat>.v.po.name`, and `<pat>.v.chain.name` without missing DUT ports or chain elements |
| `M075-2` | Plusargs, VCD & Debug Monitors | Generated `.v` embeds `STARTPAT`, `ENDPAT`, `CHAINTEST`, `END_AFTER_SETUP`, `SKIP_SETUP`, `CONFIG`, VCD/FSDB `$dumpfile`/`$fsdbDumpfile` hooks, Clock Period Monitoring (1% tolerance + `TESSENT_CLOCK_MONITOR_CYCLES`), `SIM_PARALLEL_MONITOR`, and `SIM_SHIFT_DEBUG` |
| `M075-3` | Filtering, Chunking & Padding Controls | `-Begin`/`-End`, `-Sample`, `-pattern_sets [chain] [scan]`, `-MAXloads` (`.v.0.vec`, `.v.1.vec`, ...), `-NOPadding`/`-PAD0`/`-PAD1`, `-exclude_unused`, and `-replace` (`CONS-004` guard) operate accurately in both parallel and serial modes |
| `M075-4` | Appendix A Compatibility | Reuses existing `ParameterFileDocument` settings cleanly so Stage E Phase 34 `test_m043` assertions continue passing verbatim |

---

## 3. Target Files
- `agent_mama/atpg/verilog_tb_writer.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase59_verilog_tb_writer.py`
