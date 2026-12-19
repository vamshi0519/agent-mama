# Milestone M077 Implementation Plan: WGL Parallel & Serial Round-Trip Grading Parity

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M077`
> **Phase Link:** Phase 61 — WGL (Wave Generation Language) Writer & Round-Trip Parser
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M077:** WGL files round-trip cleanly through `read_patterns` + `simulate_patterns`.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M077-1` | Parallel & Serial WGL emission | `write_patterns <file>.wgl -wgl [-parallel \| -serial]` emits complete WGL (`waveform`, `signal`, `timeplate`, `scanchain`, `pattern`, `vector`, `end ;`), unrolling serial shift cycles for `-serial` and compact `scanstate` loads for `-parallel` |
| `M077-2` | Validating `read_patterns` WGL parser | Loads both `-parallel` and `-serial` WGL back into `PatternSet` and rejects mismatched signals, directions, `scanchain` lengths, and misaligned `vector` widths |
| `M077-3` | Identical fault grading parity | Reloading `-parallel` and `-serial` WGL via `read_patterns` and grading via `simulate_patterns -source external` yields exact same `DS`, `Test Coverage`, and `Fault Coverage` for Stuck-At and Transition |
| `M077-4` | Appendix A `.param` & Stage E compatibility | `WGL_HEADER_TEXT`, `WGL_TIMEUNIT`, `WGL_MAX_CYCLE_PER_PATTERN`, `ALL_EXCLUDE_UNUSED`, and `-replace` (`CONS-004`) preserve Stage E Phase 34 `test_m043` assertions |

---

## 3. Target Files
- `agent_mama/atpg/wgl_io.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `tests/test_phase61_wgl_io.py`
