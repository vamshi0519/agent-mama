# Milestone M060 Implementation Plan: Lockup Insertion, SI/SO Pipelining & Race-Free Shift Verification

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M060`
> **Phase Link:** Phase 48 — Lockup Latch/Flop & SI/SO Pipelining Insertion (`insert_test_logic` Part 2)
> **Status:** Completed (`Ran 182 tests in 5.714s`, `OK`)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M060:** Multi-clock and mixed-edge designs pass post-insertion chain tracing (`T`-rules) and serial shift simulation without hold-time races.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M060-1` | Multi-clock design (`CLK1` -> `CLK2`) with default lockups | `GEN_LOCKUP_L` inserted at domain crossing, clocked on launch clock `CLK1`; `T10` passes with `lockup_count >= 1` |
| `M060-2` | Mixed-edge design (`posedge` -> `negedge` on same clock) | Lockup automatically inserted on rising-to-falling boundary (and skipped when `edge_lockup=False`) |
| `M060-3` | Lockup flop selection (`-lockup_cell_type flop`) | `GEN_LOCKUP_F` (`CellRole.LOCKUP_FLOP`) inserted; `ScanInsertionResult.lockup_flops_inserted > 0` |
| `M060-4` | `SI` / `SO` pipeline stage insertion (`-si_pipelining`, `-si_pipelining_type`) | Pipeline flops cleanly stitched at chain head/tail, clocked on scan clock, passing chain trace |
| `M060-5` | Post-insertion serial shift simulation (multi-clock & mixed-edge) | Shifting `0`, `1`, and alternating vectors through `SI -> ... -> SO` completes with exact expected bit sequence and no hold races |
| `M060-6` | Full test suite (`python -m unittest discover -s tests -v`) | All existing tests + new Phase 48 / `M060` tests pass with zero failures |

---

## 3. Target Files

- `agent_mama/dft/scan_inserter.py` — Lockup latch/flop insertion, `SI`/`SO` pipeline stage insertion, and `ScanInsertionResult` reporting
- `agent_mama/dft/drc_rules_trace.py` — Verify post-insertion `T`-rule tracing (`T10` + `lockup_count`) and shift simulation with inserted `GEN_LOCKUP_L` / `GEN_LOCKUP_F` and pipeline cells
- `agent_mama/shell/dispatcher.py` — `-lockup_cell_type`, `-si_pipelining`, `-si_pipelining_type` CLI switches and reporting
- `tests/test_phase48_lockup_pipelining.py` — Dedicated unit & end-to-end verification tests for Phase 48 / `M060`
