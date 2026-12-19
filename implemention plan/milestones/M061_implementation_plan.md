# Milestone M061 Implementation Plan: ATPG Collateral Emission & Downstream `import_scan_mode` Handoff

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M061`
> **Phase Link:** Phase 49 — ATPG Setup, `.tcd`, `.testproc`, ScanDEF & TSDB Emission (`write_atpg_setup`)
> **Status:** Completed (`Ran 184 tests in 7.394s`, `OK`)

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M061:** Emitted `.v` + `.tcd` + `.testproc` + `.dofile` + `.scandef` + TSDB artifacts pass immediate downstream ATPG loading (`import_scan_mode`).

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M061-1` | `write_atpg_setup <base>` single-mode & multi-mode emission | Creates `<base>.dofile` (`tessent_scan_setup <mode>`), `<base>.testproc`, `<base>.tcd`, and `<base>_verify.dofile` cleanly; enforces `-replace` overwrite guard |
| `M061-2` | `write_scan_order` (`.scandef`) on stitched design | Emits IEEE/LEF-DEF ScanDEF with `-order ordered|floating` preserving stitched chains and round-tripping cleanly with `read_scan_order` |
| `M061-3` | `write_scan_setup <file>` emission | Emits standalone Tcl configuration script capturing scan enable, signals, lockups, pipelining, clocks, and modes |
| `M061-4` | `insert_test_logic -write_in_tsdb on` | Automatically writes `.vg`, `.v_interface`, `.tcd`, `.scandef`, `.testproc`, `.icl`, `.pdl`, `.sdc`, `.tsdb_info` into `tsdb_outdir/dft_inserted_designs/` |
| `M061-5` | Fresh `patterns -scan` downstream handoff (`import_scan_mode`) | New `TessentShellRuntime` loads emitted `.vg` + `.tcd` + `.testproc` + executes `.dofile` / `import_scan_mode`, transitions to `ANALYSIS>`, and passes `check_design_rules` & `verify_scan_chains` |
| `M061-6` | Full test suite (`python -m unittest discover -s tests`) | All existing tests plus Phase 49 / `M061` tests pass with zero failures |

---

## 3. Target Files

- `agent_mama/core/tcd_engine.py` — Accurate stitched chain length/clock/set-reset extraction & roundtrip into `import_scan_mode_from_tcd`
- `agent_mama/core/tsdb.py` — Persist `.testproc` alongside `.vg`/`.tcd`/`.scandef` in `dft_inserted_designs`
- `agent_mama/dft/scan_inserter.py` — `AtpgSetupBundle`, `generate_atpg_setup`, `render_scan_setup_script`, and multi-mode verification dofile builder
- `agent_mama/shell/dispatcher.py` — Register and handle `write_atpg_setup`, `write_scan_setup`, and `insert_test_logic -write_in_tsdb on`
- `tests/test_phase49_atpg_setup.py` — End-to-end ATPG collateral & `import_scan_mode` verification tests for Phase 49 / `M061`
