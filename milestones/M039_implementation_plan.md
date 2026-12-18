# Milestone M039 Implementation Plan — Cycle-Accurate `.testproc` Waveform Engine

- **Milestone ID:** `M039`
- **Stage & Phase:** Stage E — Phase 31
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_31_implementation_plan.md](../phases/phase_31_implementation_plan.md)
- **Brain Artifact Plan:** [phase_31_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_31_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L231):**
Arbitrary `.testproc` waveforms simulate cycle-accurately during DRC, ATPG, and testbench generation.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 1** (`agent_mama/core/procfile_engine.py`): depends solely on Python stdlib, Layer 0 (`errors`), and sibling Layer 1 modules (`models`, `tcd_engine`); zero imports from `dft`, `atpg`, `sim`, `shell`, `agents`, or `ui`.
2. Context & mode rules honored strictly (`read_procfile` in `SETUP>`, `write_procfile` in `ANALYSIS>`/`INSERTION>`).
3. All parser, timing-geometry, and reference diagnostics emit `ProcfileError` (`PROC-001`..`PROC-004`) with `SourceSpan` where applicable.

---

## 2. Planned Files & Symbols

- `agent_mama/core/procfile_engine.py`:
  - `PulseSpec`, `TimeplateSpec`, `ForceStmt`, `MeasureStmt`, `PulseStmt`, `CycleStmt`, `ApplyStmt`, `CallStmt`, `ProcedureSpec`, `ProcFileDocument`
  - `TimingEvent`, `CycleWaveform`, `WaveformTimeline`
  - `parse_procfile_text`, `format_procfile`, `validate_procfile`, `simulate_procedure`, `simulate_test_sequence`, `generate_procfile_from_design`, `ProcfileManager`
- `agent_mama/core/__init__.py`: Export all Phase 31 public types & helpers.
- `agent_mama/shell/dispatcher.py`: Handlers & supplemental switch specs for `.testproc`, `timeplate`, `procedure`, capture/shift/test_setup constraints, and ATPG/OCC timing options.
- `tests/test_phase31_procfile_engine.py`: Verification suite for `M039`.

---

## 3. Acceptance Matrix (`tests/test_phase31_procfile_engine.py`)

- Lossless parse/format round-trip for `timeplate` (`period`, `force_pi`, `measure_po`, `pulse`, `offset`), standard procedures (`test_setup`, `load_unload`, `shift`, `capture`, `seq_transparent`, `test_end`, `shadow_observe`), and Named Capture Procedures (`NCPs`).
- Timing validation (`check_testproc_timing` / `validate_procfile`) detecting `pulse + width > period`, `measure_po` inside clock active pulse window, undefined timeplate/procedure references, and pin direction conflicts (`PROC-002` / `PROC-003`).
- Cycle-accurate simulation (`simulate_test_sequence`) producing deterministic nanosecond-resolution `TimingEvent` timelines for shift unrolling (`apply shift`), multi-cycle capture/NCPs, and constraint overrides.
- Interoperability with Phase 30 `.tcd` + `CommandDispatcher` Tcl workflow and full `python -m unittest discover -s tests -v` pass with zero regressions.
