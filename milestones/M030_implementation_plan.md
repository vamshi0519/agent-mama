# Milestone M030 Implementation Plan — Design Object Collections & Attribute Query Engine

- **Milestone ID:** `M030`
- **Stage & Phase:** Stage D — Phase 24
- **Status:** Implemented & Verified (`python -m unittest discover -s tests -v`: 95 passed)
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_24_implementation_plan.md](../phases/phase_24_implementation_plan.md)
- **Brain Artifact Plan:** [phase_24_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_24_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion (`IMPLEMENTATION_PLAN.md` L186):**
Complex Tessent introspection queries (e.g., `[get_scan_elements -filter is_non_scannable==true]`) execute accurately on any design.

**Architectural Invariants to Enforce:**
1. Strictly **Layer 3** (`agent_mama.shell.collections`), importing only Layer 0/1/2 + sibling `shell` modules; zero imports of `agents` or `ui`, and 100% pure Python stdlib.
2. Preserves all 903 KB checks (`M029`) while adding `_default_supplemental_switches()` schemas for collection commands and bridging `get_dft_signal` and `foreach_in_collection` into `TessentShellRuntime`.
3. Queries operate seamlessly across raw `DesignIR` hierarchies, `FlatModel` gate graphs, `CellLibraryRegistry` stdcell metadata, and `TessentSession.scan_modes` / `ScanElement` states.

---

## 2. Planned Files & Module Ownership

| File | Action | Role |
|---|---|---|
| `agent_mama/shell/collections.py` | **Create** | Collection handles, filter AST engine, design/connectivity/scan object introspection (`CollectionManager`) |
| `agent_mama/shell/dispatcher.py` | **Modify** | Supplemental switch schemas + command handler bindings for all Phase 24 commands |
| `agent_mama/shell/tcl_interpreter.py` | **Modify** | Active-frame loop execution support for `foreach_in_collection` (`break` / `continue` / `return`) |
| `agent_mama/shell/__init__.py` | **Modify** | Export collection & filter API symbols |
| `tests/test_phase24_collections.py` | **Create** | M030 verification & end-to-end Tcl query suite |

---

## 3. Planned Symbols, Filter Grammar & Command Surface

### 3.1 Core Data Types & Registry
- `ObjectKind` (`module`, `instance`, `pin`, `port`, `net`, `gate_pin`, `clock`, `scan_element`, `dft_signal`, `lib_cell`)
- `DesignObject(kind, full_name, name, target, builtin_attrs)` with dynamic/built-in attribute lookup (`get_attr`, `has_attr`)
- `TessentCollection(handle, objects, object_kind)` + `CollectionRegistry` (`register`, `resolve`, `clear`)

### 3.2 Filter Equation Grammar (`parse_filter_expr` / `evaluate_filter_expr`)
- Logical connectives: `&&` (`-and`), `||` (`-or`), `!` (`-not`), parentheses `(...)`
- Comparison operators: `==`, `!=`, `=~`, `!~`, `<`, `<=`, `>`, `>=`
- Predicate helpers: `defined(attr)`, `undefined(attr)`
- Matching modes: glob wildcards (`*`, `?`) by default, `-regexp` for regex, `-nocase` for case-insensitive matching

### 3.3 Planned Command Handlers (Bound to `CommandDispatcher` & `TclInterpreter`)
- **Design & Connectivity Getters (12):**
  `get_modules`, `get_instances`, `get_cells`, `get_pins`, `get_ports`, `get_nets`, `get_gate_pins`, `get_fanins`, `get_fanouts`, `get_clocks`, `get_scan_elements`, `get_dft_signal`
- **Collection Algebra & Iteration (12 core + 6 KB aliases):**
  `filter_collection`, `foreach_in_collection`, `add_to_collection`, `remove_from_collection`, `sort_collection`, `sizeof_collection`, `index_collection`, `compare_collections`, `copy_collection`, `range_collection`, `get_name_list`, `get_single_name` (plus `is_collection`, `collection_to_list`, `intersect_collections`, `union_collections`, `subtract_collections`, `unique_collection`)

---

## 4. Acceptance Verification Matrix (`tests/test_phase24_collections.py`)

1. **Filter Parser & Algebra Tests:** All operators (`==`, `!=`, `=~`, `!~`, `<`, `<=`, `>`, `>=`, `&&`, `||`, `!`), grouping, `-regexp`, `-nocase`, invalid syntax diagnostics.
2. **Design & Cone Traversal Tests:** Multi-module elaborated & synthesized netlist queries across `get_modules`, `get_instances`, `get_pins`, `get_ports`, `get_nets`, `get_gate_pins`, `get_fanins`, `get_fanouts`, `get_clocks`, `get_dft_signal`.
3. **Collection Manipulation & Loop Tests:** `add_to_collection`, `remove_from_collection`, `sort_collection` (`-descending`), `sizeof_collection`, `index_collection`, `compare_collections`, `copy_collection`, `range_collection`, `get_name_list`, `get_single_name`, and `foreach_in_collection` with `break`/`continue`.
4. **M030 Acceptance Check:** Nested Tessent Tcl queries including `[get_scan_elements -filter is_non_scannable==true]` and minimum-typing abbreviations through `TessentShellRuntime`, plus full `python -m unittest discover -s tests -v` regression check.
