# Phase 24 Implementation Plan — Design Object Collections & Attribute Query Engine

- **Phase:** Phase 24 (Stage D Part 3)
- **Milestone Covered:** [`M030`](../milestones/M030_implementation_plan.md)
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 95 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Brain Artifact Plan:** [phase_24_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_24_plan.md)
- **Master Roadmap:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Phase Objectives & Scope

Phase 24 will deliver `agent_mama/shell/collections.py`, providing Tessent's first-class object collection model, handle registry, hierarchical/flattened design introspection queries, cone tracing (`get_fanins` / `get_fanouts`), and boolean attribute filter equation engine (`==`, `!=`, `=~`, `!~`, `<`, `<=`, `>`, `>=`, `&&`, `||`, `!`).

## 2. Target Files & Responsibilities

| File | Action | Responsibility |
|---|---|---|
| `agent_mama/shell/collections.py` | **Create** | `ObjectKind`, `DesignObject`, `TessentCollection`, `CollectionRegistry`, `parse_filter_expr`, `evaluate_filter_expr`, `CollectionManager` |
| `agent_mama/shell/dispatcher.py` | **Modify** | Wire `CollectionManager`, add supplemental switch schemas for collection commands, bind handlers + `get_dft_signal` / `foreach_in_collection` |
| `agent_mama/shell/tcl_interpreter.py` | **Modify** | Ensure `foreach_in_collection` cleanly supports Tcl frame variable binding + `break`/`continue` loop control |
| `agent_mama/shell/__init__.py` | **Modify** | Export Phase 24 collection & filter classes/functions in `__all__` |
| `tests/test_phase24_collections.py` | **Create** | Milestone `M030` unit & end-to-end Tcl introspection regression suite |

## 3. Planned Architecture

- **Opaque Collection Handles (`TessentCollection` + `CollectionRegistry`):**
  - Collection getters return deterministic handle strings (`_col_1`, `_col_2`, ...) stored in `CollectionRegistry` so Tcl command substitution (`[get_scan_elements ...]`, `[filter_collection $c ...]`, `[sizeof_collection $c]`) passes collections losslessly through Tcl variables.
  - Uniform `DesignObject` wrapper captures `ObjectKind` (`module`, `instance`, `pin`, `port`, `net`, `gate_pin`, `clock`, `scan_element`, `dft_signal`, `lib_cell`), hierarchical `full_name`, leaf `name`, underlying IR/library reference, and resolved built-in + custom attributes.
- **Boolean Filter Equation Engine:**
  - Safe recursive-descent parser & evaluator for `==`, `!=`, `=~`, `!~`, `<`, `<=`, `>`, `>=`, `&&` (`-and`), `||` (`-or`), `!` (`-not`), `( ... )`, and `defined(...)`/`undefined(...)`.
  - Supports glob wildcards (`*`, `?`) by default and regex (`-regexp`) / case-insensitivity (`-nocase`) flags.
- **23+ Collection & Introspection Commands:**
  - **Object Getters:** `get_modules`, `get_instances`, `get_cells`, `get_pins`, `get_ports`, `get_nets`, `get_gate_pins`, `get_fanins`, `get_fanouts`, `get_clocks`, `get_scan_elements`, `get_dft_signal`.
  - **Set, Order & Loop Operations:** `filter_collection`, `foreach_in_collection`, `add_to_collection`, `remove_from_collection`, `sort_collection`, `sizeof_collection`, `index_collection`, `compare_collections`, `copy_collection`, `range_collection`, `get_name_list`, `get_single_name` (plus compatible aliases `is_collection`, `collection_to_list`, `intersect_collections`, `union_collections`, `subtract_collections`, `unique_collection`).
- **Dispatcher Supplemental Switch Bindings:**
  - Since `commands_kb.json` currently has `switches = []` on these collection entries (and omits `get_dft_signal`), `_default_supplemental_switches()` in `dispatcher.py` will supply typed switch definitions (`-filter`, `-hierarchical`, `-of_objects`, `-regexp`, `-nocase`, `-quiet`, `-unique`, `-intersect`, `-descending`, `-flat`, `-only_cells`, `-stop_at_sequential`, `-levels`, etc.) so `M029` minimum-typing rules work identically for collection queries.

## 4. Planned Verification

- Create [test_phase24_collections.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase24_collections.py) testing:
  1. Filter expression parsing, operator precedence, wildcards/regex, and error paths.
  2. All object getters (`get_modules`, `get_instances`, `get_pins`, `get_ports`, `get_nets`, `get_gate_pins`, `get_fanins`, `get_fanouts`, `get_clocks`, `get_scan_elements`, `get_dft_signal`).
  3. All collection algebra, sorting, iteration (`foreach_in_collection` with `break`/`continue`), and name extraction (`get_name_list`, `get_single_name`).
  4. End-to-end **Milestone M030** Tcl queries (`[get_scan_elements -filter is_non_scannable==true]`) and full regression via `python -m unittest discover -s tests -v`.
