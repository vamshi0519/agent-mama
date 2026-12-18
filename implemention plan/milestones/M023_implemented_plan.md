# Milestone M023 Implemented Plan — Native RTL Lowering: Sequential Elements & Async/Sync Controls

- **Milestone ID:** `M023`
- **Stage & Phase:** Stage C — Phase 19
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_19_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_19_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** FSMs, counters, pipelines, and shift registers synthesize cleanly with exact clock/reset/enable preservation.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.synthesizer`, pure Python stdlib).
2. Accurate extraction of `posedge`/`negedge` clocks, async set/reset polarity and priority, synchronous reset/enable muxes, and multi-bit/array register preservation.
3. Co-synthesis of combinational + sequential blocks within the same module (`lower_all()`).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/synthesizer.py) | Lines 138–163, 382–428, 1509–2072, 2291–2477: `RtlSynthesizer`, `SequentialRegisterInfo`, `RtlSynthesisResult`, `simulate_generic_cycles` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports sequential synthesis classes and functions |
| [tests/test_phase19_seq_synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase19_seq_synthesizer.py) | M023 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

- **Sequential Dataclasses:** `SequentialRegisterInfo`, `RtlSynthesisResult`, `_AsyncControlBranch`, `_ExtractedSeqBlock`.
- **Generic Sequential Primitives (`GenericNetlistBuilder.allocate_dff` / `finalize_dff`):** `PosedgeDff`, `PosedgeDffReset`, `PosedgeDffSet`, `PosedgeDffSetReset`, `NegedgeDff`, `NegedgeDffReset`, `NegedgeDffSet`, `NegedgeDffSetReset`.
- **`RtlSynthesizer` (subclass of `CombinationalLowerer`):**
  - `lower_all()` topologically orders continuous `assign`s and combinational `always` blocks together (`comb_units`) alongside pre-allocated `DFF` `Q` nodes so closed-loop FSM next-state/output logic synthesizes cleanly.
  - Entrypoints: `synthesize_rtl_module()`, `synthesize_rtl_design()`, `simulate_generic_cycles()`.
- **Error Codes:** `SYNTH-201` (missing clock or multi-clock ambiguity), `SYNTH-202` (unsupported sequential statement).

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Internal Extraction Classes:** `phase_19_plan.md` named `AlwaysSeqSpec` and `SequentialControlSpec`; the implemented internal descriptors are `_AsyncControlBranch` and `_ExtractedSeqBlock`.
2. **Unified Combinational + Sequential Topological Pass:** `RtlSynthesizer.lower_all()` orders continuous `assign`s and combinational `always` blocks together into unified `comb_units` with pre-allocated `DFF` outputs.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase19_seq_synthesizer.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase19_seq_synthesizer.py) (`TestPhase19SeqSynthesizer`, 4/4 tests passing):
- `test_async_set_reset_polarity_non_zero_init_and_negedge_dff`
- `test_counter_with_sync_reset_and_clock_enable`
- `test_shift_register_for_loop_and_pipeline`
- `test_closed_loop_moore_fsm_sequence_detector`

---

## 6. Downstream Dependencies & Readiness

Feeds generic sequential + combinational netlists into `TechnologyMapper` (`M024`), `SynthesisManager` (`M025`), and `verify_rtl_equivalence` (`M026`).
