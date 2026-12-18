# Milestone M038 Implementation Plan — `.tcd` Engine & `import_scan_mode` Auto-Config

- **Milestone ID:** `M038`
- **Stage & Phase:** Stage E — Phase 30
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_30_implementation_plan.md](../phases/phase_30_implementation_plan.md)
- **Brain Artifact Plan:** [phase_30_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_30_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L226):**
`.tcd` written by Scan Insertion automatically configures `patterns -scan` via `import_scan_mode` with clocks, scan chains, `load_unload`, and `shift` procedures.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/tcd_engine.py`), importing only Python stdlib, Layer 0 (`errors`), and sibling Layer 1 modules (`config_engine`, `models`, `library_parser`); zero Layer 2/3 imports.
2. Context & mode rules strictly honored (`read_core_descriptions` in `SETUP>`, `write_core_description` in `ANALYSIS>`/`INSERTION>`, `import_scan_mode` in `patterns -scan` + `SETUP>`).
3. Verifies pin existence/directions against `DesignIR` via `verify_tcd_scan`.

---

## 2. Planned Files & Symbols

- `agent_mama/core/tcd_engine.py`: `TcdCoreDescription`, `TcdScanModeSpec`, `TcdScanChainSpec`, `TcdClockSpec`, `TcdTestEnSpec`, `TcdModeEnSpec`, `TcdScanEnSpec`, `TcdSetResetSpec`, `ImportedScanModeBundle`, `TcdManager`, `verify_tcd_scan`, `import_scan_mode_from_tcd`
- `agent_mama/core/tsdb.py`: Canonical Ch. 11 `.tcd` interoperability
- `agent_mama/shell/dispatcher.py`: Handlers & supplemental switches for 20 `.tcd` / `scan_mode` commands
- `tests/test_phase30_tcd_engine.py`: M038 verification suite

---

## 3. Acceptance Matrix (`tests/test_phase30_tcd_engine.py`)

- Lossless round-trip of `Core(mod)/DesignInfo` + `Core(mod)/Scan` (`module_type`, `TestEn`, `Mode`, `ModeEn`, `ScanEn`, `Clock`, `ClockOut`, `SetReset`, `ScanChain`).
- `verify_tcd_scan` catching missing pins, reversed pin directions, and malformed clocks/chains (`CONS-005`).
- Full two-session `dft -scan` (`write_core_description`) -> `patterns -scan` (`read_core_descriptions` + `import_scan_mode`) flow automatically configuring `ScanMode`, `ScanChain`, clocks, DFT signals, `load_unload`, and `shift` procedures (`M038`), plus full `python -m unittest discover -s tests -v`.
