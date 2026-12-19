# Milestone M076 Implementation Plan: IEEE 1450.0 / 1450.1 STIL Round-Trip & Fault Grading Parity

> **Master Plan:** `C:\Users\NEELI\OneDrive\Desktop\agent_mama\IMPLEMENTATION_PLAN.md`
> **Milestone ID:** `M076`
> **Phase Link:** Phase 60 — STIL (`IEEE 1450.0` & `1450.1`) Writer & Round-Trip Parser
> **Status:** Completed

---

## 1. Milestone Statement (`IMPLEMENTATION_PLAN.md`)

> **Milestone M076:** STIL2005/STIL1999 patterns write out, parse back via `read_patterns`, and grade to identical fault coverage in `simulate_patterns`.

---

## 2. Verification & Deliverables Checklist

| Check ID | Deliverable / Verification Scenario | Expected Outcome |
|---|---|---|
| `M076-1` | Complete IEEE 1450.1 (2005) & 1450.0 (1999) STIL emission | `write_patterns <file>.stil -stil` emits valid `STIL`, `Header`, `Signals`, `SignalGroups`, `Timing`, `ScanStructures`, `Procedures`, `MacroDefs`, `PatternBurst`, and `Pattern` blocks for chain, scan, sequential, and transition vectors |
| `M076-2` | Validating `read_patterns` STIL parser | Parses STIL back into `PatternSet` and rejects mismatched signal names, chain count/names, `ScanLength`, or shift/`load_unload` bit alignment (`tshell_ref.pdf` pp. 1442–1443) |
| `M076-3` | Identical fault grading parity | Reloading written STIL via `read_patterns` and running `simulate_patterns -source external` yields exact same detected faults (`DS`), `Test Coverage`, and `Fault Coverage` as `create_patterns -auto` |
| `M076-4` | Appendix A `.param` & Stage E compatibility | `STIL_HEADER_TEXT`, `STIL_MINIMAL_WFC`, `STIL_USE_SCAN_GROUPS`, `ALL_EXCLUDE_UNUSED`, and `-replace` (`CONS-004`) preserve Stage E Phase 34 `test_m043` parity |

---

## 3. Target Files
- `agent_mama/atpg/stil_io.py`
- `agent_mama/atpg/__init__.py`
- `agent_mama/shell/commands_atpg_sim.py`
- `agent_mama/shell/dispatcher.py`
- `tests/test_phase60_stil_io.py`
