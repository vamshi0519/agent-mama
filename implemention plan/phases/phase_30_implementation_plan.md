# Phase 30 Implementation Plan — Tessent Core Description (`.tcd` / `.tcd_scan`) Engine

- **Phase:** Phase 30 (Stage E Part 2)
- **Milestone Covered:** [`M038`](../milestones/M038_implementation_plan.md)
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_30_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_30_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 30 delivers `agent_mama/core/tcd_engine.py` on top of Phase 29's `config_engine.py`, implementing Ch. 11 `Core(module_name)/Scan` and `Core(module_name)/DesignInfo` `.tcd`/`.tcd_scan` parsing, extraction, verification (`verify_tcd_scan`), writing (`write_core_description`), and `patterns -scan` auto-configuration (`import_scan_mode`).

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/core/tcd_engine.py` | **Create** | Ch. 11 dataclasses (`TcdCoreDescription`, `TcdScanModeSpec`, `TcdScanChainSpec`, `TcdClockSpec`, etc.), `TcdManager`, `verify_tcd_scan`, `import_scan_mode_from_tcd` |
| `agent_mama/core/tsdb.py` | **Modify** | Support canonical Ch. 11 `.tcd` text format alongside TSDB scan-mode metadata |
| `agent_mama/core/__init__.py` | **Modify** | Export Phase 30 `.tcd` engine APIs |
| `agent_mama/shell/dispatcher.py` | **Modify** | Bind `TcdManager`, supplemental switches, and handlers for 20 `.tcd` / `scan_mode` commands |
| `tests/test_phase30_tcd_engine.py` | **Create** | Milestone `M038` TCD round-trip, `verify_tcd_scan`, and `dft -scan` -> `patterns -scan` auto-config suite |

## 3. Planned Commands & Ch. 11 Coverage

- **Ch. 11 `.tcd` Constructs:** `Core(module_name)/DesignInfo`, `Core(module_name)/Scan` (`module_type`, `TestEn`, `Mode`, `ModeEn`, `ScanEn`, `Clock`, `ClockOut`, `SetReset`, `ScanChain`).
- **Commands Wired (`CommandDispatcher`):**
  `read_core_descriptions`, `write_core_description`, `verify_tcd_scan`, `validate_tcd`, `import_scan_mode`, `create_core_description`, `extract_core_description`, `merge_core_descriptions`, `delete_core_descriptions`, `get_core_descriptions`, `report_core_descriptions`, `report_tcd_clocks`, `report_tcd_modes`, `report_tcd_scan_chains`, `set_tcd_options`, `get_tcd_options`, `add_scan_mode`, `delete_scan_mode`, `get_scan_modes`, `report_scan_modes`.

## 4. Planned Verification

Verify in `tests/test_phase30_tcd_engine.py`:
1. Parse/write round-trip fidelity on full multi-mode Ch. 11 `.tcd` specs.
2. `verify_tcd_scan` port existence, direction compatibility, and conflict diagnostics.
3. End-to-end **Milestone M038** handoff: `dft -scan` writes `.tcd` -> `patterns -scan` runs `read_core_descriptions` + `import_scan_mode` auto-populating clocks, scan chains, `load_unload`, and `shift` procedures, plus full `python -m unittest discover -s tests -v`.
