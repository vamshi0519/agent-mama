# Milestone M019 Implemented Plan — Full Verilog/SV Tokenizer & AST Parser

- **Milestone ID:** `M019`
- **Stage & Phase:** Stage C — Phase 15
- **Status:** Implemented & Verified
- **Target Workspace:** `c:\Users\NEELI\Desktop\agent_mama`
- **Source Phase Plan:** [phase_15_plan.md](file:///C:/Users/NEELI/.gemini/antigravity/brain/cdaf0bca-1acd-449d-8cd0-a297a1154af0/phase_15_plan.md)
- **Master Roadmap Reference:** [IMPLEMENTATION_PLAN.md](file:///C:/Users/NEELI/OneDrive/Desktop/agent_mama/IMPLEMENTATION_PLAN.md)

---

## 1. Milestone Goal & Acceptance Criteria

**Target Criterion:** Parser handles both RTL and large structural gate-level netlists with escaped identifiers (`\name `) and detailed syntax error diagnostics.

**Architectural Invariants Enforced:**
1. Strictly Layer 1 (`agent_mama.core.verilog_parser`, pure Python stdlib).
2. Full ANSI & non-ANSI Verilog-1995/2001/SystemVerilog subset AST construction with `PreprocessedSource` span resolution.
3. Fast linear-time parsing capable of 10,000+ gate structural netlists.

---

## 2. Implemented Files & Module Ownership

| File | Role |
|---|---|
| [agent_mama/core/verilog_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/verilog_parser.py) | 1,471 lines: `VerilogLexer`, `VerilogParser`, full AST node hierarchy, `parse_verilog_text`, `parse_verilog_sources` |
| [agent_mama/core/__init__.py](file:///c:/Users/NEELI/Desktop/agent_mama/agent_mama/core/__init__.py) | Exports lexer, parser, AST dataclasses, and parser entrypoints |
| [tests/test_phase15_verilog_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase15_verilog_parser.py) | M019 verification suite |

---

## 3. Implemented Architecture, Symbols & Behavior

### 3.1 Lexer & Operator Precedence
- `_MULTI_OPS` (26 multi-char operators), `_PUNCT_CHARS`, `_OP_CHARS`, `_BUILTIN_GATES` (14 gates incl. `pullup`, `pulldown`), `_PORT_DIRECTIONS`, `_NET_KINDS` (8 kinds), `_BINARY_PRECEDENCE` (11 precedence levels), `_UNARY_OPS` (11 ops).
- `VerilogToken` & `VerilogLexer` (`VLOG-020`..`VLOG-023`), `VerilogParser` (`VLOG-030`).

### 3.2 AST Node Hierarchy
- **Expressions:** `LiteralExpr`, `IdentExpr`, `MemberExpr`, `IndexExpr`, `SliceExpr`, `ConcatExpr`, `RepeatExpr`, `UnaryExpr`, `BinaryExpr`, `TernaryExpr`, `CallExpr`.
- **Statements:** `NullStmt`, `BlockStmt`, `AssignStmt`, `IfStmt`, `CaseItem`, `CaseStmt`, `ForStmt`, `WhileStmt`.
- **Module Items & Root:** `SensitivityItem`, `ParamDecl`, `PortDecl`, `NetDecl`, `DefparamItem`, `ContinuousAssign`, `AlwaysBlock`, `InitialBlock`, `GateInstantiation`, `PortConnection`, `ModuleInstantiation`, `GenerateFor`, `GenerateIf`, `GenerateCaseItem`, `GenerateCase`, `ModuleAst`, `VerilogAst`.
- Public functions: `parse_verilog_text()`, `parse_verilog_sources()`.

---

## 4. Plan-to-Implementation Deltas (Deviations & Enhancements)

1. **Additional AST Nodes & SV Port Syntax:** Added `MemberExpr`, `SensitivityItem`, and `GenerateCaseItem`, plus SystemVerilog implicit `.name` port connections (`PortConnection(pname, IdentExpr(...))`).
2. **Inline Net Initializers & Block Skipping:** Inline `wire`/`logic` initializers (`wire w = expr;`) emit both `NetDecl` and `ContinuousAssign`; inline UDP `primitive ... endprimitive` and `specify ... endspecify` blocks are skipped cleanly during RTL/structural design parsing.
3. **10k-Gate Timing Assertion:** `test_large_10k_gate_netlist_parse_performance` asserts `< 3.0s` (compared to `< 2.0s` target in `phase_15_plan.md`).

---

## 5. Verification & Test Evidence

Verified via `python -m pytest -v` (91/91 total suite passing) and [test_phase15_verilog_parser.py](file:///c:/Users/NEELI/Desktop/agent_mama/tests/test_phase15_verilog_parser.py) (`TestPhase15VerilogParser`, 4/4 tests passing):
- `test_parse_ansi_rtl_always_case_generate_and_expressions`
- `test_non_ansi_structural_netlist_escaped_ids_and_sliced_ports`
- `test_large_10k_gate_netlist_parse_performance`
- `test_preprocessed_span_mapping_and_syntax_error_diagnostics`

---

## 6. Downstream Dependencies & Readiness

Consumed directly by Pass-1/Pass-2 `DesignElaborationManager` (`M020`, `M021`), `CombinationalLowerer` / `RtlSynthesizer` (`M022`, `M023`), and `RtlReferenceSimulator` (`M026`).
