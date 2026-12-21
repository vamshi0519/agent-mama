# Agent MAMA — Visualizer Replica Development Plan

**Document ID:** AM-VIS-PLAN-001  
**Version:** 1.1  
**Status:** LOCKED — approved for execution  
**Approved:** 2026-12-21  
**Amendment:** v1.1 — frontend-only scope restriction  
**Repository:** https://github.com/vamshi0519/agent-mama  
**Scope:** Incremental development of the Agent MAMA Visualizer

---

## 1. Purpose and objective

Develop a Tessent-inspired DFT Visualizer within the existing Agent MAMA application. The Visualizer will support practical exploration and debugging of hierarchical designs, schematics, DRC results, scan architecture, faults, and ATPG results.

This plan extends the existing Agent MAMA frontend, backend, DesignIR, FlatModel, DRC, scan, ATPG, and visualization infrastructure. It does not authorize creating a duplicate application or replacing the existing master implementation plan.

The target is a useful, testable Tessent-inspired experience. Exact feature parity with Siemens Tessent is not assumed unless independently demonstrated.

## 2. Guiding principles

1. Inspect the existing implementation before changing code.
2. Reuse existing data models, APIs, server endpoints, and UI components where practical.
3. Avoid duplicate implementations and unnecessary architectural rewrites.
4. Keep changes scoped to one milestone at a time.
5. Develop on dedicated feature branches and submit pull requests for review.
6. Do not merge implementation changes into `main` until required tests pass and the project owner approves.
7. Report real test output, known failures, limitations, and evidence. A commit alone does not establish completion.
8. Preserve existing project documentation and unrelated work. This document supplements, and does not replace, `IMPLEMENTATION_PLAN.md` or `PROJECT_OVERVIEW.md`.

## 3. Development roadmap

### M0 — Existing implementation audit and baseline

**Objective:** Establish the actual state of the current Visualizer before expanding it.

**Work:**
- Inspect frontend, backend, server, bridge, and snapshot/data-flow architecture.
- Inventory existing panes, interactions, APIs, and cross-probing behavior.
- Inspect DesignIR and FlatModel data available to the UI.
- Map existing hierarchy, schematic, DRC, scan, fault, ATPG, waveform, and transcript capabilities.
- Run the relevant existing test suites and record baseline failures.

**Deliverables:** Architecture and feature inventory, gap list, baseline test report, and dependency map.

**Acceptance:** Every planned feature is classified as existing, partial, missing, or blocked, with source locations and test evidence where available.

### M1 — Hierarchical design navigation

**Objective:** Navigate from the SoC/top module through submodules to individual instances and cells.

**Work:**
- Hierarchical instance tree with expand/collapse.
- Expand All, Collapse All, and reset-filter controls.
- Instance search and filtering.
- Module/cell identity and useful object properties.
- Selection synchronization with existing schematic and HDL cross-probing.

**Deliverable:** Functional hierarchy browser integrated into the existing workspace.

**Acceptance:** A representative hierarchical design can be expanded, searched, selected, and cross-probed without breaking existing UI behavior. The current hierarchy-browser implementation must be validated before this milestone is declared complete.

### M2 — Schematic visualization and connectivity tracing

**Objective:** Make design structure and signal connectivity explorable.

**Work:**
- Flat and hierarchical schematic navigation.
- Gate/cell symbols, pins, ports, and buses using available design data.
- Net selection and highlighting.
- Fan-in, fan-out, and path tracing.
- Zoom, pan, fit-to-view, and selection synchronization.
- Navigation between hierarchy, schematic, and HDL views.

**Deliverable:** Interactive schematic and connectivity-debug workflow.

**Acceptance:** Selected cells, pins, and nets resolve to the correct design objects; tracing results match the underlying connectivity model.

### M3 — DRC visualization and debugging

**Objective:** Connect DRC findings to the design objects that caused them.

**Work:**
- DRC violation list with rule, family, severity, and message.
- Filtering and grouping by rule family and severity.
- Violation selection and schematic highlighting.
- Display available rule details and remediation context.
- Cross-probing to affected instances, pins, nets, or HDL locations where supported.

**Deliverable:** Interactive DRC browser integrated with schematic and hierarchy views.

**Acceptance:** Test violations can be filtered, selected, and mapped to the correct design objects. Displayed rule information must come from Agent MAMA's actual DRC data.

### M4 — Scan architecture visualization

**Objective:** Visualize scan groups, chains, scan cells, and connectivity.

**Work:**
- Scan group and scan chain browser.
- Scan-in and scan-out endpoints.
- Ordered scan-cell membership and chain length.
- Scan-cell properties and SI/SO connectivity.
- Highlight a selected chain and cross-probe its cells in the schematic.
- Identify missing, disconnected, or inconsistent chain information when the underlying model reports it.

**Deliverable:** Interactive scan architecture viewer.

**Acceptance:** Chain membership, ordering, endpoints, and displayed connectivity agree with the scan model and generated reports. Validate first with the existing 18-flop, three-chain design.

### M5 — Fault visualization

**Objective:** Associate fault records with design locations and fault-model information.

**Work:**
- Fault list and filters.
- SA0 and SA1 locations.
- Fault class and subclass display, including AU and other classes supported by the current fault model.
- Fault selection and schematic highlighting.
- Detection/undetected/aborted status where available.
- Cross-probing to relevant gates, pins, and nets.

**Deliverable:** Interactive fault browser.

**Acceptance:** Displayed fault identity, classification, location, and status match the fault database and reports. Unsupported or unavailable fields must be identified rather than inferred.

### M6 — ATPG analysis visualization

**Objective:** Explore ATPG patterns, coverage, and fault-detection results.

**Work:**
- Pattern and pattern-set summaries.
- Test and fault coverage summaries using actual run results.
- Pattern-to-fault associations where available.
- Detected, undetected, and aborted fault views.
- Cross-probing from selected faults/patterns to scan and schematic views.
- Links to relevant reports, logs, and diagnosis data.

**Deliverable:** ATPG analysis viewer integrated with fault and scan visualization.

**Acceptance:** Displayed statistics and associations match the corresponding Agent MAMA run data and reports.

### M7 — Workspace integration, usability, and stabilization

**Objective:** Make the integrated Visualizer reliable for repeated engineering use.

**Work:**
- Synchronized selection across relevant panes.
- Save/restore workspace layout if supported by the existing architecture.
- Keyboard navigation and usability improvements.
- Performance profiling and large-design handling.
- Export of selected views or reports where practical.
- Documentation, regression testing, and release checklist.

**Deliverable:** Integrated Visualizer workspace with documented limitations and test evidence.

**Acceptance:** The agreed end-to-end workflows pass regression testing on the representative designs below.

## 4. Representative validation designs

Validation will increase in complexity:

1. **18-flop scan design:** Three scan chains; use to validate scan membership, order, endpoints, and highlighting.
2. **Four-block hierarchical design:** Use to validate hierarchy navigation and independent/chained block connectivity.
3. **Integrated SoC design:** Use to validate hierarchy, schematic cross-probing, and scan/DFT views across block boundaries.

Test fixtures must remain test data. Do not hardcode their structure or names into production logic.

## 5. Milestone quality gates

A milestone is complete only when all applicable gates are satisfied:

| Gate | Required evidence |
|---|---|
| G1 — Implementation | Scoped code changes reviewed |
| G2 — Functional | Acceptance scenarios exercised |
| G3 — Regression | Relevant existing and new tests run; failures reported |
| G4 — Evidence | Actual test output and reproducible design/run evidence recorded |
| G5 — Approval | Project owner reviews and approves the milestone |

If a gate fails, the milestone remains in progress. Do not bypass tests or relabel failures as passes.

## 6. GitHub workflow and change control

For each implementation milestone:

1. Inspect the relevant source files and current branch state.
2. Prepare a minimal change plan and identify impacted tests.
3. Create or use a dedicated feature branch.
4. Implement only the approved milestone scope.
5. Run targeted tests, then relevant regression tests.
6. Record exact commands, exit codes, results, and known failures.
7. Open a pull request with a concise implementation and validation report.
8. Wait for project-owner review and approval before merging.

Documentation-only amendments to this locked plan must be versioned and reviewed. Implementation work must not silently change the plan's scope or acceptance criteria.

## 7. Explicitly deferred items

The initial roadmap does not promise:
- Exact reproduction of every proprietary Siemens Tessent Visualizer feature.
- Integration with a licensed Siemens Tessent installation.
- Compatibility with proprietary internal databases or undocumented formats.
- Features for which Agent MAMA has no reliable source data.
- Premature large-scale optimization before functional correctness is established.

Deferred items may be proposed through a versioned plan amendment.

## 8. Relationship to existing project documents

This is a Visualizer-specific execution plan. The repository's existing `IMPLEMENTATION_PLAN.md` remains the master long-run plan, and `PROJECT_OVERVIEW.md` remains the project overview. If a conflict is found, stop and raise it for owner review; do not silently rewrite either document.

## 9. Lock declaration

**Version 1.0 is locked for execution as of 2026-12-21, at the project owner's direction.**

The roadmap, milestone order, guiding principles, and acceptance gates are the approved baseline. Any material change to scope, order, or acceptance criteria requires a new versioned amendment (for example, v1.1), a clear change summary, and explicit project-owner approval.

Locking this document does not mean that any development milestone has been completed. Milestone completion requires the evidence and approval defined above.


---

## 10. Binding scope restriction — frontend/Visualizer only

**This restriction overrides any broader wording elsewhere in this plan.**

All implementation work under this plan is limited to the existing Visualizer frontend: its UI, presentation, layout, styling, and client-side interactions in the existing frontend assets.

### Prohibited changes

Do not modify:
- Python backend code or backend modules.
- HTTP/WebSocket server implementation or server behavior.
- JSON-RPC handlers, backend commands, or API contracts.
- DesignIR, FlatModel, database/storage structures, or other backend data models.
- DRC, scan, fault, ATPG, simulation, synthesis, or other engines.
- Backend configuration, dependencies, or backend tests.

The existing backend must be treated as a read-only, fixed provider of data and services. It may be inspected read-only when necessary to understand the existing frontend contract, but it must not be edited.

### Frontend integration rule

The Visualizer may consume only data and operations already exposed by the current backend interfaces. Do not add, change, or extend backend endpoints or payloads to support a UI feature.

If a proposed Visualizer feature cannot be implemented using the existing frontend assets and existing backend interfaces, stop that feature, document the exact limitation and the backend capability it would require, and ask the project owner for explicit written approval before considering any backend change. Until such approval is given, leave the backend untouched and defer that feature or provide a frontend-only alternative.

### Frontend-only acceptance gate

Every pull request under this plan must:
1. List the exact files changed.
2. Demonstrate that all changed files are within the approved frontend/Visualizer scope.
3. Confirm that no backend, server, API, data-model, engine, or backend-test files were modified.
4. Include relevant frontend validation and regression evidence.
5. Be reviewed and approved by the project owner before merge.

A change that violates this restriction is out of scope and must not be merged under this plan.

## 11. Amendment and lock declaration

**Version 1.1 is locked for execution as of 2026-12-21.** It adds the mandatory frontend-only restriction and supersedes any conflicting scope interpretation in version 1.0. All other roadmap milestones remain subject to the restriction above.

Any future change to this restriction requires a new versioned amendment and the project owner's explicit approval.
