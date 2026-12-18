# Milestone M048 Implementation Plan — Scan Chain / Segment Tracing & Shadow/Latch Analysis

- **Milestone ID:** `M048`
- **Stage & Phase:** Stage F — Phase 38
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_38_implementation_plan.md](../phases/phase_38_implementation_plan.md)
- **Brain Artifact Plan:** [phase_38_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_38_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L272):**
Both pre-inserted scan chains and scan segments trace accurately, identifying shadow/copy cells and `T3`/`T` failures with cone paths.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 2** (`agent_mama/dft/drc_rules_trace.py`): imports only Python stdlib, Layer 0 (`errors`), Layer 1 (`core`), and sibling `dft` modules.
2. Every visualizable `T`/`D` violation populates `DrcViolation.cone_gate_ids` cleanly so Phase 42 `analyze_drc_violation` can render exact failing paths.
3. Honors KB contexts & modes for `add_scan_chains` (`SETUP>`), `report_scan_chains` (`ANALYSIS>`/`INSERTION>`), and `analyze_scan_chains` (`dft -scan`, `ANALYSIS>`).

---

## 2. Planned Files & Symbols

- `agent_mama/dft/drc_rules_trace.py`:
  - `ScanSegmentSpec`, `ShadowRelationship`, `TransparentLatchInfo`, `TracedChainReport`, `ScanTraceResult`, `ScanChainTracer`, `evaluate_t_rules`, `evaluate_d_rules`
- `agent_mama/dft/__init__.py`: Export Phase 38 symbols.
- `agent_mama/shell/dispatcher.py`: Handlers & switch specs for `add_scan_chains`, `delete_scan_chains`, `report_scan_chains`, `add_scan_segments`, `delete_scan_segments`, `report_scan_segments`, `analyze_scan_chains`, `verify_scan_chains`, `report_shadow_cells`, `report_transparent_latches`, `set_scan_chain_order`, `get_scan_chain_order`.
- `tests/test_phase38_trace.py`: `M048` verification suite.

---

## 3. Acceptance Matrix (`tests/test_phase38_trace.py`)

- Accurate sensitized `SO -> SI` trace of full scan chains & pre-inserted scan segments (`ScanSegmentSpec`) yielding ordered `traced_gate_ids` and exact inversion parity.
- Detection of `T1`–`T10` failures (broken path `T1`, stuck output `T2`, blocked combinational/clock-gater `T3` with non-empty `cone_gate_ids`, missing shift clock pulse `T4`, inactive `scan_enable` `T5`, async set/reset `T6`, length mismatch `T7`, duplicate membership `T9`, cross-clock lockup `T10`).
- Accurate `D1`–`D12` classification of master/shadow/remote/copy/extra elements and transparent latches (`D6`, `D11`), plus full `python -m unittest discover -s tests -v` pass with zero regressions.
