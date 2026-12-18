# Milestone M006 Implemented Plan — Session State Machine & Context/Mode Guardrails

- **Milestone ID:** `M006`
- **Stage & Phase:** Stage A — Phase 06
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_06_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_06_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** State-machine matrix verified against all Tessent context/mode rules (`SETUP` ↔ `ANALYSIS` ↔ `INSERTION`, `-force` unsaved checks, `reset_design`/`delete_design`).

**Architectural Invariants Enforced:**
1. Strictly Layer 3 (`agent_mama.shell.session`, importing only Layer 0/1; never importing `agents` or `ui`).
2. Authentic Tessent prompt formatting (`SETUP>`, `ANALYSIS>`, `INSERTION>`) and strict command context/mode gating using `commands_kb.json`.
3. Protective `-force` and unsaved-state checks on destructive transitions (`INSERTION -> SETUP/ANALYSIS`, `reset_design`, `delete_design`, `set_context` mid-flow).

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/shell/session.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/shell/session.py) | `SystemMode`, `DesignLevelFlag`, `ContextSpec`, `TessentSession` state machine & guardrails |
| [agent_mama/shell/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/shell/__init__.py) | Exports `SystemMode`, `DesignLevelFlag`, `ContextSpec`, `TessentSession` |
| [agent_mama_main.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama_main.py) | Instantiates `TessentSession` in `-shell`/`tessent_mode` |
| [tests/test_phase06_session.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase06_session.py) | M006 verification tests |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Context & Mode Enums (`session.py`)
- `SystemMode(str, Enum)`: `SETUP`, `ANALYSIS`, `INSERTION`.
- `DesignLevelFlag(str, Enum)`: `DEFAULT`, `RTL`, `NO_RTL`.
- `DFT_SUBCONTEXTS` (8 valid options incl. `None`) and `PATTERNS_SUBCONTEXTS` (8 valid options incl. `None`).
- `ContextSpec` (`frozen=True, slots=True`): `context_string`, `full_display`, `matches_allowed()`.

### 3.2 `TessentSession` State Machine & Guardrails
- Context manager (`__enter__`/`__exit__`/`close()`) owning session state (`context`, `system_mode`, `design`, `unsaved_patterns`, `unsaved_design_edits`, `drc_overrides`, `command_history`).
- `prompt` property renders `<MODE>>` (`SETUP>`, `ANALYSIS>`, `INSERTION>`).
- `set_context(context, sub_context=None, *, design_level=DesignLevelFlag.DEFAULT, force=False)`: validates context/sub-context/RTL combinations (`CMD-011`, `CTX-001`..`CTX-004`, `MODE-002`) and forces `SETUP` check unless `force=True`.
- `set_system_mode(target_mode, *, force=False, ignore_errors=False)`: enforces transition matrix (`G1` when design missing on `SETUP -> ANALYSIS`, `MODE-003`..`MODE-007` for invalid transitions, unsaved pattern/edit checks requiring `force=True`, fatal DRC checks bypassed only via `ignore_errors=True` or `force=True`).
- `reset_design(*, force=False)` (`MODE-008`) and `delete_design(*, force=False)` reset/clear active design state with `-force` protection.
- `validate_command(command_spec)` enforces context (`CTX-001`) and system mode (`MODE-001`).
- `handle_error(exc)` logs structured errors cleanly via transcript.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Boundary-Scan Sub-Context Alias:** `set_context("patterns", sub_context="-boundary_scan")` normalizes `"-boundary_scan"` to canonical `"-bscan"`.
2. **Unconditional Design Requirement for `ANALYSIS`:** `set_system_mode(SystemMode.ANALYSIS)` requires `self.design is not None` unconditionally (no `allow_empty_design` keyword argument); `ignore_errors=True` or `force=True` bypasses `has_fatal_drc_errors`.
3. **CLI Integration Detail:** `agent_mama_main.py` creates a `TessentSession` in `-shell`/`tessent_mode` to verify readiness, while CLI `-logfile`/`-replace` flags configure Python logging via `configure_logging()` rather than `session.set_logfile_handling()`.

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase06_session.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase06_session.py) (`TestPhase06Session`, 3/3 M006 tests passing):
- `test_m006_set_context_valid_and_invalid_combinations`
- `test_m006_mode_transition_matrix_and_force_guardrails`
- `test_m006_command_context_and_mode_gating`

---

## 6. Downstream Dependencies & Readiness

Directly bound into `CommandDispatcher` (`M029`) and `TessentShellRuntime` (`M029`) for live context/mode gating across all 903 Tessent commands, and ready for Stage D–G flow transitions.
