"""Unified Cell Library Manager and vendor-agnostic Cell Role Classifier.

Layer 1 module: imports Python stdlib, Layer 0 (``agent_mama.errors``), and
``agent_mama.core.models``. Contains zero hardcoded vendor cell or pin names.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Sequence

from agent_mama.core.models import CellDef, CellRole, PinDef, PinDirection
from agent_mama.errors import LibraryError

ParserCallback = Callable[[Path, str], Sequence[CellDef]]

VALID_DUPLICATE_POLICIES = frozenset({"replace", "no_overwrite", "error"})

_DFT_ROLE_SPECS: dict[str, tuple[CellRole, int | None, int | None]] = {
    "buf": (CellRole.BUF, 1, 1),
    "buffer": (CellRole.BUF, 1, 1),
    "inv": (CellRole.INV, 1, 1),
    "inverter": (CellRole.INV, 1, 1),
    "and2": (CellRole.AND, 2, 2),
    "and": (CellRole.AND, 2, None),
    "or2": (CellRole.OR, 2, 2),
    "or": (CellRole.OR, 2, None),
    "nand2": (CellRole.NAND, 2, 2),
    "nand": (CellRole.NAND, 2, None),
    "nor2": (CellRole.NOR, 2, 2),
    "nor": (CellRole.NOR, 2, None),
    "xor2": (CellRole.XOR, 2, 2),
    "xor": (CellRole.XOR, 2, None),
    "xnor2": (CellRole.XNOR, 2, 2),
    "xnor": (CellRole.XNOR, 2, None),
    "mux2": (CellRole.MUX, 3, 3),
    "mux": (CellRole.MUX, 3, None),
    "tristate": (CellRole.TRISTATE, 2, 2),
    "tie0": (CellRole.TIE0, 0, 0),
    "tie1": (CellRole.TIE1, 0, 0),
    "icg": (CellRole.ICG, None, None),
    "lockup_latch": (CellRole.LOCKUP_LATCH, None, None),
    "lockup_flop": (CellRole.LOCKUP_FLOP, None, None),
}


@dataclass(frozen=True, slots=True)
class ScanPairingDiagnostic:
    """``S1`` (missing scan equivalent) or ``S2`` (multiple candidates) warning/note."""

    rule_id: str
    severity: str
    dff_name: str
    selected_sdff: str | None
    candidates: tuple[str, ...]
    reason: str
    message: str


@dataclass(frozen=True, slots=True)
class ScanPairingResult:
    """Summary of automatic cross-library ``DFF`` <-> ``SDFF`` scan-equivalent pairing."""

    paired_map: dict[str, str]
    missing_scan_dffs: tuple[str, ...]
    ambiguous_dffs: tuple[str, ...]
    diagnostics: tuple[ScanPairingDiagnostic, ...]


def _is_neg_expr(expr: str) -> bool:
    s = expr.strip()
    return s.startswith(("!", "~")) or s.endswith("'")


def _seq_functional_signature(cell: CellDef) -> tuple[Any, ...]:
    """Compute functional signature for DFF/SDFF pairing independent of cell names."""
    ff_meta = cell.attributes.get("ff", {})
    tc_meta = cell.attributes.get("test_cell", {})
    tc_ff = tc_meta.get("ff", {}) if isinstance(tc_meta, dict) else {}
    behav_list = cell.attributes.get("behavioral_always", ())
    behav = behav_list[0] if isinstance(behav_list, (list, tuple)) and behav_list else {}

    clk_pin = next((p for p in cell.pins.values() if p.is_clock), None)
    clk_pin_edge = clk_pin.attr_dict().get("clock_edge") if clk_pin else None
    raw_edge = (
        ff_meta.get("clock_edge")
        or tc_ff.get("clock_edge")
        or behav.get("clock_edge")
        or clk_pin_edge
        or "rise"
    )
    clock_edge = "fall" if str(raw_edge).lower() in ("fall", "negedge", "falling") else "rise"

    set_pin = next((p for p in cell.pins.values() if p.is_async_set), None)
    rst_pin = next((p for p in cell.pins.values() if p.is_async_reset), None)
    has_set = set_pin is not None or ("preset" in ff_meta)
    has_reset = rst_pin is not None or ("clear" in ff_meta)

    set_low = bool(ff_meta.get("set_active_low", False)) or bool(behav.get("set_active_low", False))
    if set_pin is not None:
        sp = set_pin.attr_dict().get("set_polarity")
        if sp in ("active_low", "low", "0"):
            set_low = True

    reset_low = bool(ff_meta.get("reset_active_low", False)) or bool(behav.get("reset_active_low", False))
    if rst_pin is not None:
        rp = rst_pin.attr_dict().get("reset_polarity")
        if rp in ("active_low", "low", "0"):
            reset_low = True

    all_out_pins = [p for p in cell.pins.values() if p.direction == PinDirection.OUTPUT]
    non_so_outs = [p for p in all_out_pins if not p.is_scan_out]
    data_non_so = [p for p in non_so_outs if not (p.function and _is_neg_expr(p.function))]
    out_pins = non_so_outs if data_non_so else all_out_pins
    non_inv = sum(1 for p in out_pins if p.function and not _is_neg_expr(p.function))
    inv = sum(1 for p in out_pins if p.function and _is_neg_expr(p.function))
    out_sig = (non_inv, inv) if (non_inv or inv) else (len(out_pins), 0)

    return (clock_edge, has_set, set_low, has_reset, reset_low, out_sig)

_BOOL_TOKEN_RE = re.compile(
    r"\s*(?:(1'b[01])|(&&|\|\||[A-Za-z_][A-Za-z0-9_]*|[!~'&*|+\^()01]))"
)


class BooleanFunctionEvaluator:
    """Parser and truth-table analyzer for Liberty/.tcelllib Boolean functions."""

    def __init__(self, expr: str) -> None:
        self.expr = expr.strip()
        self._tokens = self._tokenize(self.expr)
        self._pos = 0
        self._ast = self._parse_or()
        if self._pos < len(self._tokens):
            raise LibraryError(
                f"Unexpected token '{self._tokens[self._pos]}' in Boolean expression '{self.expr}'.",
                code="LIB-010",
            )

    @property
    def ast(self) -> tuple[Any, ...]:
        """Read-only parsed Boolean AST tuple."""
        return self._ast

    @staticmethod
    def _tokenize(expr: str) -> list[str]:
        if not expr:
            raise LibraryError("Empty Boolean expression.", code="LIB-010")
        tokens: list[str] = []
        idx = 0
        n = len(expr)
        while idx < n:
            if expr[idx].isspace():
                idx += 1
                continue
            m = _BOOL_TOKEN_RE.match(expr, idx)
            if not m:
                raise LibraryError(
                    f"Invalid character '{expr[idx]}' in Boolean expression '{expr}'.",
                    code="LIB-010",
                )
            tok = m.group(1) or m.group(2)
            tokens.append(tok)
            idx = m.end()
        return tokens

    def _peek(self) -> str | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _consume(self) -> str:
        tok = self._tokens[self._pos]
        self._pos += 1
        return tok

    def _parse_or(self) -> tuple[Any, ...]:
        node = self._parse_xor()
        while self._peek() in ("|", "||", "+"):
            self._consume()
            rhs = self._parse_xor()
            node = ("or", node, rhs)
        return node

    def _parse_xor(self) -> tuple[Any, ...]:
        node = self._parse_and()
        while self._peek() == "^":
            self._consume()
            rhs = self._parse_and()
            node = ("xor", node, rhs)
        return node

    def _starts_unary(self, tok: str | None) -> bool:
        if tok is None:
            return False
        if tok in ("!", "~", "(", "0", "1", "1'b0", "1'b1"):
            return True
        return tok[0].isalpha() or tok[0] == "_"

    def _parse_and(self) -> tuple[Any, ...]:
        node = self._parse_unary()
        while True:
            nxt = self._peek()
            if nxt in ("&", "&&", "*"):
                self._consume()
                rhs = self._parse_unary()
                node = ("and", node, rhs)
            elif self._starts_unary(nxt):
                # Support Liberty space-separated implicit AND (e.g., "A !B").
                rhs = self._parse_unary()
                node = ("and", node, rhs)
            else:
                break
        return node

    def _parse_unary(self) -> tuple[Any, ...]:
        if self._peek() in ("!", "~"):
            self._consume()
            return ("not", self._parse_unary())
        return self._parse_postfix()

    def _parse_postfix(self) -> tuple[Any, ...]:
        node = self._parse_primary()
        while self._peek() == "'":
            self._consume()
            node = ("not", node)
        return node

    def _parse_primary(self) -> tuple[Any, ...]:
        tok = self._peek()
        if tok is None:
            raise LibraryError(
                f"Unexpected end of Boolean expression '{self.expr}'.",
                code="LIB-010",
            )
        if tok == "(":
            self._consume()
            inner = self._parse_or()
            if self._peek() != ")":
                raise LibraryError(
                    f"Missing closing ')' in Boolean expression '{self.expr}'.",
                    code="LIB-010",
                )
            self._consume()
            return inner
        self._consume()
        if tok in ("0", "1'b0"):
            return ("const", 0)
        if tok in ("1", "1'b1"):
            return ("const", 1)
        return ("var", tok)

    def variables(self) -> list[str]:
        """Return unique variable names in deterministic sorted order."""
        found: set[str] = set()

        def walk(node: tuple[Any, ...]) -> None:
            op = node[0]
            if op == "var":
                found.add(node[1])
            elif op == "not":
                walk(node[1])
            elif op in ("and", "or", "xor"):
                walk(node[1])
                walk(node[2])

        walk(self._ast)
        return sorted(found)

    def evaluate(self, env: dict[str, int]) -> int:
        """Evaluate parsed Boolean AST under a 0/1 variable assignment."""

        def eval_node(node: tuple[Any, ...]) -> int:
            op = node[0]
            if op == "const":
                return int(node[1])
            if op == "var":
                if node[1] not in env:
                    raise LibraryError(
                        f"Variable '{node[1]}' unbound when evaluating '{self.expr}'.",
                        code="LIB-011",
                    )
                return int(env[node[1]]) & 1
            if op == "not":
                return 1 ^ eval_node(node[1])
            if op == "and":
                return eval_node(node[1]) & eval_node(node[2])
            if op == "or":
                return eval_node(node[1]) | eval_node(node[2])
            if op == "xor":
                return eval_node(node[1]) ^ eval_node(node[2])
            raise LibraryError(f"Unsupported AST op '{op}'.", code="LIB-010")

        return eval_node(self._ast)

    def truth_table(self, var_order: Sequence[str] | None = None) -> tuple[list[str], list[int]]:
        """Compute full 2^N truth table for up to 6 variables."""
        vars_used = list(var_order) if var_order is not None else self.variables()
        if len(vars_used) > 6:
            raise LibraryError(
                f"Expression '{self.expr}' exceeds 6 variables for full truth-table analysis.",
                code="LIB-012",
            )
        rows: list[int] = []
        n = len(vars_used)
        for mask in range(1 << n):
            env = {
                vars_used[i]: (mask >> (n - 1 - i)) & 1
                for i in range(n)
            }
            rows.append(self.evaluate(env))
        return vars_used, rows

    def classify_combinational_role(self) -> CellRole:
        """Classify combinational role purely via mathematical truth-table equivalence."""
        vars_used = self.variables()
        if len(vars_used) > 6:
            return CellRole.COMPOSITE

        _, tt = self.truth_table(vars_used)
        # Drop any vacuous/unused variables so e.g. "(A | !A) & B" reduces cleanly.
        active_vars: list[str] = []
        n = len(vars_used)
        for i, v in enumerate(vars_used):
            bit = 1 << (n - 1 - i)
            depends = any(tt[m] != tt[m ^ bit] for m in range(1 << n) if (m & bit) == 0)
            if depends:
                active_vars.append(v)

        if len(active_vars) != n:
            active_set = set(active_vars)
            active_bit_positions = [n - 1 - i for i, v in enumerate(vars_used) if v in active_set]
            k = len(active_vars)
            reduced_tt: list[int] = []
            for a_mask in range(1 << k):
                full_mask = 0
                for pos, bit_idx in enumerate(active_bit_positions):
                    if (a_mask >> (k - 1 - pos)) & 1:
                        full_mask |= 1 << bit_idx
                reduced_tt.append(tt[full_mask])
            tt = reduced_tt
            n = k

        if n == 0:
            return CellRole.TIE1 if tt[0] == 1 else CellRole.TIE0

        if n == 1:
            if tt == [0, 1]:
                return CellRole.BUF
            if tt == [1, 0]:
                return CellRole.INV
            return CellRole.COMPOSITE

        num_rows = 1 << n
        all_ones_row = num_rows - 1
        ones_count = sum(tt)

        # Symmetric multi-input gates (permutation invariant).
        if ones_count == 1 and tt[all_ones_row] == 1:
            return CellRole.AND
        if ones_count == num_rows - 1 and tt[all_ones_row] == 0:
            return CellRole.NAND
        if ones_count == num_rows - 1 and tt[0] == 0:
            return CellRole.OR
        if ones_count == 1 and tt[0] == 1:
            return CellRole.NOR

        parity_xor = [bin(m).count("1") & 1 for m in range(num_rows)]
        if tt == parity_xor:
            return CellRole.XOR
        if tt == [1 ^ b for b in parity_xor]:
            return CellRole.XNOR

        # Permutation-invariant 2:1 MUX check on 3 active variables.
        if n == 3 and self._is_mux2_truth_table(tt):
            return CellRole.MUX

        # Check AOI / OAI pattern (output == 0 on all-1s or output == 1 on all-0s).
        if self._ast[0] == "not":
            inner = self._ast[1]
            if inner[0] == "or":
                return CellRole.AOI
            if inner[0] == "and":
                return CellRole.OAI

        return CellRole.COMPOSITE

    @staticmethod
    def _is_mux2_truth_table(tt: list[int]) -> bool:
        """Return True if 3-variable truth table equals ``(!S & A) | (S & B)`` under any pin order."""
        # Test each of the 3 variable indices as selector S.
        for s_idx in range(3):
            other = [i for i in range(3) if i != s_idx]
            a_idx, b_idx = other[0], other[1]
            for d0_idx, d1_idx in ((a_idx, b_idx), (b_idx, a_idx)):
                matches = True
                for mask in range(8):
                    bits = [(mask >> 2) & 1, (mask >> 1) & 1, mask & 1]
                    expected = bits[d1_idx] if bits[s_idx] else bits[d0_idx]
                    if tt[mask] != expected:
                        matches = False
                        break
                if matches:
                    return True
        return False


class CellRoleClassifier:
    """Classifies arbitrary library cells solely via functional and attribute inspection."""

    def classify(self, cell: CellDef, *, force: bool = False) -> CellDef:
        """Infer normalized ``CellRole`` and sequential/scan flags on ``CellDef``."""
        attrs = cell.attributes
        pins = cell.pins
        in_pins = [p for p in pins.values() if p.direction in (PinDirection.INPUT, PinDirection.INOUT)]
        out_pins = [p for p in pins.values() if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)]

        role = (
            cell.role
            if (not force and cell.role != CellRole.UNKNOWN)
            else self._infer_role(cell, attrs, in_pins, out_pins)
        )
        is_seq = cell.is_sequential or role in {
            CellRole.DFF,
            CellRole.SDFF,
            CellRole.DLAT,
            CellRole.ICG,
            CellRole.LOCKUP_LATCH,
            CellRole.LOCKUP_FLOP,
            CellRole.RAM,
        }
        is_scan = cell.is_scan or role == CellRole.SDFF

        if role == cell.role and is_seq == cell.is_sequential and is_scan == cell.is_scan:
            return cell

        return replace(
            cell,
            role=role,
            is_sequential=is_seq,
            is_scan=is_scan,
        )

    def _infer_role(
        self,
        cell: CellDef,
        attrs: dict[str, Any],
        in_pins: list[PinDef],
        out_pins: list[PinDef],
    ) -> CellRole:
        # 1. Explicit structural/attribute markers (never cell-name matching).
        if attrs.get("is_memory") or attrs.get("memory") or attrs.get("cell_type") == "ram":
            return CellRole.RAM
        if attrs.get("is_pad") or attrs.get("pad_type") or attrs.get("cell_type") == "pad":
            return CellRole.PAD
        if attrs.get("cell_type") == "bus_keeper":
            return CellRole.BUS_KEEPER
        if attrs.get("is_blackbox") or attrs.get("cell_type") == "blackbox":
            return CellRole.BLACKBOX

        # 2. Integrated Clock Gating (ICG) via Liberty attribute or pin roles.
        if (
            attrs.get("clock_gating_integrated_cell")
            or attrs.get("cell_type") == "icg"
            or (
                any(p.is_test_enable for p in in_pins)
                and any(p.is_clock for p in in_pins)
                and not any(p.is_scan_in for p in in_pins)
            )
        ):
            return CellRole.ICG

        # 3. Lockup elements (explicit lockup attribute / cell_type metadata).
        is_lockup = bool(attrs.get("is_lockup")) or attrs.get("cell_type") in ("lockup_latch", "lockup_flop")
        has_clock = any(p.is_clock for p in in_pins)
        has_scan_pins = any(p.is_scan_in for p in in_pins) and any(p.is_scan_enable for p in in_pins)
        is_latch_sig = bool(cell.latch_state_pins) or bool(attrs.get("is_latch")) or attrs.get("cell_type") == "dlat"
        is_ff_sig = bool(cell.ff_state_pins) or (cell.is_sequential and not is_latch_sig)

        if is_lockup:
            if attrs.get("cell_type") == "lockup_flop" or (is_ff_sig and not is_latch_sig):
                return CellRole.LOCKUP_FLOP
            return CellRole.LOCKUP_LATCH

        # 4. Scan and Non-Scan Sequential Cells.
        if cell.is_scan or has_scan_pins or attrs.get("cell_type") == "sdff":
            return CellRole.SDFF
        if is_latch_sig:
            return CellRole.DLAT
        if is_ff_sig or has_clock:
            return CellRole.DFF

        # 5. Tri-state drivers (output pin has three_state equation or output-enable pin).
        if any(p.three_state for p in out_pins) or any(p.is_output_enable for p in in_pins):
            return CellRole.TRISTATE
        if attrs.get("bus_keeper") or attrs.get("is_bus_keeper"):
            return CellRole.BUS_KEEPER

        # 6. Combinational cells via Boolean function truth-table analysis.
        func_outputs = [p for p in out_pins if p.function]
        if len(func_outputs) == 1 and func_outputs[0].function:
            try:
                evaluator = BooleanFunctionEvaluator(func_outputs[0].function)
                return evaluator.classify_combinational_role()
            except LibraryError:
                return CellRole.COMPOSITE
        if len(func_outputs) > 1:
            return CellRole.COMPOSITE

        return CellRole.UNKNOWN


@dataclass(slots=True)
class CellLibraryOptions:
    """Configuration options mirroring ``set_cell_library_options``."""

    duplicate_policy: str = "replace"
    auto_classify: bool = True
    respect_dont_use: bool = True

    def __post_init__(self) -> None:
        if self.duplicate_policy not in VALID_DUPLICATE_POLICIES:
            raise LibraryError(
                f"Invalid duplicate_policy '{self.duplicate_policy}'. Expected one of {sorted(VALID_DUPLICATE_POLICIES)}.",
                code="LIB-001",
            )


class CellLibraryRegistry:
    """Unified multi-library store and role index for arbitrary vendor cell libraries."""

    def __init__(
        self,
        *,
        options: CellLibraryOptions | None = None,
        classifier: CellRoleClassifier | None = None,
    ) -> None:
        self.options = options or CellLibraryOptions()
        self.classifier = classifier or CellRoleClassifier()
        self._libraries: dict[str, dict[str, CellDef]] = {}
        self._cells: dict[str, CellDef] = {}
        self._by_role: dict[CellRole, list[CellDef]] = {}
        self._parsers: dict[str, ParserCallback] = {}
        self._dft_cell_overrides: dict[str, str] = {}
        self._explicit_scan_equivs: dict[str, str] = {}
        self._explicit_non_scan_equivs: dict[str, str] = {}
        self._tcelllib_dft_selections: dict[str, list[str]] = {}
        self._last_scan_diagnostics: list[ScanPairingDiagnostic] = []

    @property
    def cell_count(self) -> int:
        return len(self._cells)

    def list_libraries(self) -> list[str]:
        return sorted(self._libraries.keys())

    def list_cells(self, *, library: str | None = None) -> list[CellDef]:
        """Return loaded ``CellDef`` models sorted by name (optionally filtered by library)."""
        source = (
            self._libraries.get(library, {}).values()
            if library is not None
            else self._cells.values()
        )
        return sorted(source, key=lambda c: c.name)

    @property
    def dft_cell_selections(self) -> dict[str, list[str]]:
        """Return effective DFT role-to-cell selection preferences."""
        merged: dict[str, list[str]] = {k: list(v) for k, v in self._tcelllib_dft_selections.items()}
        for k, v in self._dft_cell_overrides.items():
            if k in _DFT_ROLE_SPECS:
                merged[k] = [v]
        return merged

    def set_cell_library_options(
        self,
        *,
        duplicate_policy: str | None = None,
        auto_classify: bool | None = None,
        respect_dont_use: bool | None = None,
    ) -> CellLibraryOptions:
        """Update library duplicate handling and classification options."""
        self.options = CellLibraryOptions(
            duplicate_policy=duplicate_policy or self.options.duplicate_policy,
            auto_classify=self.options.auto_classify if auto_classify is None else bool(auto_classify),
            respect_dont_use=self.options.respect_dont_use if respect_dont_use is None else bool(respect_dont_use),
        )
        return self.options

    def register_parser(self, fmt: str, callback: ParserCallback) -> None:
        """Register a format parser callback (``tcelllib``, ``liberty``, ``verilog``)."""
        self._parsers[fmt.strip().lower()] = callback

    def _rebuild_indices(self) -> None:
        merged: dict[str, CellDef] = {}
        by_role: dict[CellRole, list[CellDef]] = {}
        for lib_cells in self._libraries.values():
            for cell_name, cell in lib_cells.items():
                merged[cell_name] = cell
        for cell in merged.values():
            by_role.setdefault(cell.role, []).append(cell)
        for role_list in by_role.values():
            role_list.sort(key=lambda c: (c.area, c.name))
        self._cells = merged
        self._by_role = by_role

    def register_cell(
        self,
        cell: CellDef,
        *,
        library: str | None = None,
        duplicate_policy: str | None = None,
    ) -> CellDef:
        """Classify (if enabled) and register a single ``CellDef``."""
        lib_name = library or cell.library or "default"
        policy = duplicate_policy or self.options.duplicate_policy
        if policy not in VALID_DUPLICATE_POLICIES:
            raise LibraryError(f"Invalid duplicate_policy '{policy}'.", code="LIB-001")

        normalized = replace(cell, library=lib_name)
        if self.options.auto_classify:
            normalized = self.classifier.classify(normalized)

        existing = self._cells.get(normalized.name)
        if existing is not None:
            if policy == "error":
                raise LibraryError(
                    f"Duplicate cell '{normalized.name}' already loaded from library '{existing.library}'.",
                    code="LIB-002",
                )
            if policy == "no_overwrite":
                return existing
            # 'replace': remove stale entry from earlier library before re-adding.
            old_lib = self._libraries.get(existing.library)
            if old_lib and normalized.name in old_lib and existing.library != lib_name:
                del old_lib[normalized.name]

        if normalized.role == CellRole.DFF and normalized.scan_equiv:
            self._explicit_scan_equivs[normalized.name] = normalized.scan_equiv
        if normalized.role == CellRole.SDFF and normalized.non_scan_equiv:
            self._explicit_non_scan_equivs[normalized.name] = normalized.non_scan_equiv
        self._libraries.setdefault(lib_name, {})[normalized.name] = normalized
        self._rebuild_indices()
        if normalized.role in (CellRole.DFF, CellRole.SDFF):
            self.pair_scan_equivalents()
        return self._cells[normalized.name]

    def register_cells(
        self,
        cells: Iterable[CellDef],
        *,
        library: str | None = None,
        duplicate_policy: str | None = None,
    ) -> list[CellDef]:
        """Classify and batch-register ``CellDef`` objects into the registry."""
        policy = duplicate_policy or self.options.duplicate_policy
        if policy not in VALID_DUPLICATE_POLICIES:
            raise LibraryError(f"Invalid duplicate_policy '{policy}'.", code="LIB-001")

        added: list[CellDef] = []
        for cell in cells:
            lib_name = library or cell.library or "default"
            normalized = replace(cell, library=lib_name)
            if self.options.auto_classify:
                normalized = self.classifier.classify(normalized)

            existing = self._cells.get(normalized.name)
            if existing is not None:
                if policy == "error":
                    raise LibraryError(
                        f"Duplicate cell '{normalized.name}' already loaded from library '{existing.library}'.",
                        code="LIB-002",
                    )
                if policy == "no_overwrite":
                    added.append(existing)
                    continue
                old_lib = self._libraries.get(existing.library)
                if old_lib and normalized.name in old_lib and existing.library != lib_name:
                    del old_lib[normalized.name]

            if normalized.role == CellRole.DFF and normalized.scan_equiv:
                self._explicit_scan_equivs[normalized.name] = normalized.scan_equiv
            if normalized.role == CellRole.SDFF and normalized.non_scan_equiv:
                self._explicit_non_scan_equivs[normalized.name] = normalized.non_scan_equiv
            self._libraries.setdefault(lib_name, {})[normalized.name] = normalized
            self._cells[normalized.name] = normalized
            added.append(normalized)

        self._rebuild_indices()
        if any(c.role in (CellRole.DFF, CellRole.SDFF) for c in added):
            self.pair_scan_equivalents()
            added = [self._cells[c.name] for c in added]
        return added

    def read_cell_library(
        self,
        path: str | Path,
        *,
        library: str | None = None,
        replace: bool = False,
        no_overwrite: bool = False,
    ) -> list[CellDef]:
        """Load a ``.tcelllib`` file via the registered ``tcelllib`` parser."""
        return self._load_via_parser(
            "tcelllib",
            Path(path),
            library=library,
            replace_existing=replace,
            no_overwrite=no_overwrite,
        )

    def read_liberty(
        self,
        path: str | Path,
        *,
        library: str | None = None,
        replace: bool = False,
    ) -> list[CellDef]:
        """Load an IEEE/Synopsys ``.lib`` file via the registered ``liberty`` parser."""
        return self._load_via_parser(
            "liberty",
            Path(path),
            library=library,
            replace_existing=replace,
            no_overwrite=False,
        )

    def _load_via_parser(
        self,
        fmt: str,
        file_path: Path,
        *,
        library: str | None,
        replace_existing: bool,
        no_overwrite: bool,
    ) -> list[CellDef]:
        if not file_path.is_file():
            raise LibraryError(
                f"Cell library file not found: {file_path}",
                code="LIB-404",
            )
        if fmt not in self._parsers:
            raise LibraryError(
                f"No parser registered for format '{fmt}' (install/complete Phases 08-10).",
                code="LIB-003",
            )
        lib_name = library or file_path.stem
        if replace_existing:
            self.delete_cell_library(lib_name)

        policy = "no_overwrite" if no_overwrite else self.options.duplicate_policy
        parsed = self._parsers[fmt](file_path, lib_name)
        return self.register_cells(parsed, library=lib_name, duplicate_policy=policy)

    def delete_cell_library(self, library: str | None = None) -> int:
        """Unload a named library (or all libraries when ``library is None``)."""
        if library is None:
            removed = len(self._cells)
            self._libraries.clear()
            self._cells.clear()
            self._by_role.clear()
            self._last_scan_diagnostics.clear()
            return removed

        if library not in self._libraries:
            return 0
        removed = len(self._libraries.pop(library))
        self._rebuild_indices()
        self.pair_scan_equivalents()
        return removed

    def import_dft_cell_selections(self, selections: dict[str, list[str]]) -> None:
        """Record preferred cell names parsed from ``.tcelllib`` ``dft_cell_selection``."""
        for key, cell_names in selections.items():
            norm_k = key.strip().lower()
            bucket = self._tcelllib_dft_selections.setdefault(norm_k, [])
            for cname in cell_names:
                if cname not in bucket:
                    bucket.append(cname)

    def set_dft_cell_selection_mapping(
        self,
        role_or_mapping: str | dict[str, str],
        cell_name: str | None = None,
        *,
        verify_exists: bool = True,
    ) -> dict[str, str]:
        """Override automatic DFT cell or ``DFF -> SDFF`` scan-equivalent mapping."""
        updates: dict[str, str]
        if isinstance(role_or_mapping, dict):
            updates = dict(role_or_mapping)
        else:
            if cell_name is None:
                raise LibraryError(
                    f"Missing target cell name for DFT mapping '{role_or_mapping}'.",
                    code="LIB-061",
                )
            updates = {role_or_mapping: cell_name}

        for key, target_name in updates.items():
            if verify_exists and target_name not in self._cells:
                raise LibraryError(
                    f"Target DFT cell '{target_name}' is not loaded in any cell library.",
                    code="LIB-062",
                )
            norm_key = key.strip().lower() if key.strip().lower() in _DFT_ROLE_SPECS else key.strip()
            self._dft_cell_overrides[norm_key] = target_name

        self.pair_scan_equivalents()
        return dict(self._dft_cell_overrides)

    def reset_dft_cell_selection_mapping(self, role_or_dff: str | None = None) -> None:
        """Clear one or all explicit ``set_dft_cell_selection_mapping`` overrides."""
        if role_or_dff is None:
            self._dft_cell_overrides.clear()
        else:
            key_l = role_or_dff.strip().lower()
            self._dft_cell_overrides.pop(key_l, None)
            self._dft_cell_overrides.pop(role_or_dff.strip(), None)
        self.pair_scan_equivalents()

    def add_cell_models(
        self,
        models: CellDef | Iterable[CellDef] | str | Path,
        *,
        library: str = "custom",
        fmt: str | None = None,
    ) -> list[CellDef]:
        """Add ``CellDef`` models (or load a library file) and refresh scan pairings."""
        if isinstance(models, (str, Path)):
            path = Path(models)
            inferred_fmt = fmt or {
                ".tcelllib": "tcelllib",
                ".lib": "liberty",
                ".v": "verilog",
                ".vg": "verilog",
            }.get(path.suffix.lower())
            if not inferred_fmt:
                raise LibraryError(
                    f"Cannot infer cell library format for '{path}'. Pass fmt='tcelllib'|'liberty'|'verilog'.",
                    code="LIB-063",
                )
            return self._load_via_parser(
                inferred_fmt,
                path,
                library=library,
                replace_existing=False,
                no_overwrite=False,
            )

        if isinstance(models, CellDef):
            return [self.register_cell(models, library=library)]
        return self.register_cells(models, library=library)

    def pair_scan_equivalents(self) -> ScanPairingResult:
        """Pair non-scan ``DFF``s to matching ``SDFF``s across all loaded libraries."""
        dffs = sorted(
            (c for c in self._cells.values() if c.role == CellRole.DFF),
            key=lambda c: c.name,
        )
        sdffs = sorted(
            (c for c in self._cells.values() if c.role == CellRole.SDFF),
            key=lambda c: c.name,
        )

        # Build lookup from explicit SDFF.non_scan_equiv declarations
        explicit_non_scan_reverse: dict[str, list[CellDef]] = {}
        sdffs_by_sig: dict[tuple[Any, ...], list[CellDef]] = {}
        for sdff in sdffs:
            explicit_ns = self._explicit_non_scan_equivs.get(sdff.name)
            if explicit_ns:
                explicit_non_scan_reverse.setdefault(explicit_ns, []).append(sdff)
            sdffs_by_sig.setdefault(_seq_functional_signature(sdff), []).append(sdff)

        paired_map: dict[str, str] = {}
        reverse_map: dict[str, str] = {}
        missing_dffs: list[str] = []
        ambiguous_dffs: list[str] = []
        diagnostics: list[ScanPairingDiagnostic] = []

        for dff in dffs:
            if dff.name in self._dft_cell_overrides:
                target = self._dft_cell_overrides[dff.name]
                if target in self._cells:
                    paired_map[dff.name] = target
                    reverse_map.setdefault(target, dff.name)
                    continue

            explicit_target = self._explicit_scan_equivs.get(dff.name)
            if explicit_target and explicit_target in self._cells:
                paired_map[dff.name] = explicit_target
                reverse_map.setdefault(explicit_target, dff.name)
                continue

            explicit_cands = explicit_non_scan_reverse.get(dff.name, [])
            if len(explicit_cands) == 1:
                chosen = explicit_cands[0]
                paired_map[dff.name] = chosen.name
                reverse_map.setdefault(chosen.name, dff.name)
                continue

            sig = _seq_functional_signature(dff)
            raw_cands = explicit_cands or sdffs_by_sig.get(sig, [])
            usable_cands = [
                c for c in raw_cands if not (self.options.respect_dont_use and c.dont_use)
            ] or list(raw_cands)

            if not usable_cands:
                missing_dffs.append(dff.name)
                diagnostics.append(
                    ScanPairingDiagnostic(
                        rule_id="S1",
                        severity="Warning",
                        dff_name=dff.name,
                        selected_sdff=None,
                        candidates=(),
                        reason="missing_scan_model",
                        message=(
                            f"S1 Warning: No scan-equivalent SDFF found for DFF '{dff.name}' "
                            f"(signature={sig})."
                        ),
                    )
                )
                continue

            def _rank(cand: CellDef) -> tuple[int, int, float, str]:
                fp_rank = 0 if (dff.footprint and cand.footprint and dff.footprint == cand.footprint) else 1
                lib_rank = 0 if cand.library == dff.library else 1
                return (fp_rank, lib_rank, abs(cand.area - dff.area), cand.name)

            usable_cands.sort(key=_rank)
            chosen = usable_cands[0]
            paired_map[dff.name] = chosen.name
            reverse_map.setdefault(chosen.name, dff.name)

            if len(usable_cands) > 1:
                cand_names = tuple(c.name for c in usable_cands)
                ambiguous_dffs.append(dff.name)
                diagnostics.append(
                    ScanPairingDiagnostic(
                        rule_id="S2",
                        severity="Note",
                        dff_name=dff.name,
                        selected_sdff=chosen.name,
                        candidates=cand_names,
                        reason="multiple_scan_equivalents",
                        message=(
                            f"S2 Note: Multiple SDFF candidates {cand_names} match '{dff.name}'; "
                            f"selected '{chosen.name}'."
                        ),
                    )
                )

        # Persist updated pairings back onto CellDef objects cleanly
        for lib_cells in self._libraries.values():
            for cname, cell in list(lib_cells.items()):
                new_scan = paired_map.get(cname, cell.scan_equiv)
                new_non_scan = cell.non_scan_equiv or reverse_map.get(cname)
                if new_scan != cell.scan_equiv or new_non_scan != cell.non_scan_equiv:
                    lib_cells[cname] = replace(cell, scan_equiv=new_scan, non_scan_equiv=new_non_scan)

        self._rebuild_indices()
        self._last_scan_diagnostics = diagnostics
        return ScanPairingResult(
            paired_map=paired_map,
            missing_scan_dffs=tuple(missing_dffs),
            ambiguous_dffs=tuple(ambiguous_dffs),
            diagnostics=tuple(diagnostics),
        )

    @property
    def scan_diagnostics(self) -> tuple[ScanPairingDiagnostic, ...]:
        """Return ``S1``/``S2`` diagnostics from the latest scan-pairing pass."""
        return tuple(self._last_scan_diagnostics)

    def get_scan_equivalent(self, dff_name: str) -> CellDef | None:
        """Return the paired ``SDFF`` ``CellDef`` for a non-scan ``DFF`` (or ``None``)."""
        cell = self._cells.get(dff_name)
        if cell is None:
            return None
        if cell.is_scan:
            return cell
        if cell.scan_equiv:
            return self._cells.get(cell.scan_equiv)
        return None

    def get_dft_cell(
        self,
        role_or_alias: str,
        *,
        dff_name: str | None = None,
        include_dont_use: bool = False,
    ) -> CellDef:
        """Resolve a test-logic or scan-equivalent cell from loaded libraries."""
        key = role_or_alias.strip().lower()
        if key == "scan_equiv":
            if not dff_name:
                raise LibraryError(
                    "get_dft_cell('scan_equiv', dff_name=...) requires dff_name.",
                    code="LIB-064",
                )
            sdff = self.get_scan_equivalent(dff_name)
            if sdff is None:
                raise LibraryError(
                    f"S1: No scan equivalent SDFF available for '{dff_name}'.",
                    code="S1",
                )
            return sdff

        if key in self._dft_cell_overrides:
            cname = self._dft_cell_overrides[key]
            if cname in self._cells:
                return self._cells[cname]

        if key in self._tcelllib_dft_selections:
            for cname in self._tcelllib_dft_selections[key]:
                if cname in self._cells:
                    cand = self._cells[cname]
                    if include_dont_use or not (self.options.respect_dont_use and cand.dont_use):
                        return cand

        if key in _DFT_ROLE_SPECS:
            role, min_in, max_in = _DFT_ROLE_SPECS[key]
        else:
            try:
                role = CellRole(key)
                min_in, max_in = None, None
            except ValueError as exc:
                raise LibraryError(
                    f"Unknown DFT cell role '{role_or_alias}'.",
                    code="LIB-060",
                ) from exc

        matches = self.find_cells_by_role(
            role,
            include_dont_use=include_dont_use,
            min_inputs=min_in,
            max_inputs=max_in,
        )
        if not matches:
            raise LibraryError(
                f"No library cell available for DFT role '{role_or_alias}'.",
                code="LIB-060",
            )
        return matches[0]

    def report_dft_cell_selection_mapping(self) -> str:
        """Format resolved test-logic cell selections, scan pairings, and S1/S2 warnings."""
        pairing = self.pair_scan_equivalents()
        roles_to_report = (
            "buf",
            "inv",
            "and2",
            "or2",
            "nand2",
            "nor2",
            "xor2",
            "mux2",
            "tie0",
            "tie1",
            "icg",
            "lockup_latch",
            "lockup_flop",
        )
        lines = [
            "DFT Cell Selection Mapping Report",
            f"{'Role':<16} {'Selected Cell':<24} {'Library':<14} Source",
            "-" * 72,
        ]
        for r in roles_to_report:
            src = "override" if r in self._dft_cell_overrides else (
                "tcelllib" if r in self._tcelllib_dft_selections else "auto(area)"
            )
            try:
                cell = self.get_dft_cell(r)
                lines.append(f"{r:<16} {cell.name:<24} {cell.library:<14} {src}")
            except LibraryError:
                lines.append(f"{r:<16} {'<none>':<24} {'-':<14} missing")

        lines.append("")
        lines.append(f"Scan Equivalent Pairings ({len(pairing.paired_map)} paired):")
        for dff_name, sdff_name in sorted(pairing.paired_map.items()):
            lines.append(f"  {dff_name:<24} -> {sdff_name}")

        if pairing.diagnostics:
            lines.append("")
            lines.append(f"Scan Mapping Diagnostics ({len(pairing.diagnostics)}):")
            for diag in pairing.diagnostics:
                lines.append(f"  {diag.message}")
        return "\n".join(lines)

    def get_cell(self, name: str) -> CellDef | None:
        return self._cells.get(name)

    def find_cells_by_role(
        self,
        role: CellRole | str,
        *,
        include_dont_use: bool = False,
        min_inputs: int | None = None,
        max_inputs: int | None = None,
    ) -> list[CellDef]:
        """Return matching library cells sorted by lowest area then name."""
        target = role if isinstance(role, CellRole) else CellRole(str(role).lower())
        candidates = list(self._by_role.get(target, ()))
        results: list[CellDef] = []
        for cell in candidates:
            if not include_dont_use and self.options.respect_dont_use and cell.dont_use:
                continue
            if min_inputs is not None or max_inputs is not None:
                in_count = sum(
                    1
                    for p in cell.pins.values()
                    if p.direction in (PinDirection.INPUT, PinDirection.INOUT)
                )
                if min_inputs is not None and in_count < min_inputs:
                    continue
                if max_inputs is not None and in_count > max_inputs:
                    continue
            results.append(cell)
        return results

    def report_cell_models(
        self,
        *,
        role: CellRole | str | None = None,
        library: str | None = None,
    ) -> str:
        """Format loaded cell models and inferred roles as a Tessent table."""
        target_role = (
            role if isinstance(role, CellRole) else CellRole(str(role).lower())
        ) if role is not None else None

        rows: list[CellDef] = []
        for cell in sorted(self._cells.values(), key=lambda c: (c.library, c.name)):
            if library is not None and cell.library != library:
                continue
            if target_role is not None and cell.role != target_role:
                continue
            rows.append(cell)

        lines = [
            f"Cell Models Report ({len(rows)} cells across {len(self._libraries)} libraries)",
            f"{'Cell':<22} {'Library':<14} {'Role':<14} {'Seq':<4} {'Scan':<5} {'Area':<7} Scan Equiv",
            "-" * 82,
        ]
        for cell in rows:
            equiv = cell.scan_equiv or cell.non_scan_equiv or "-"
            lines.append(
                f"{cell.name:<22} {cell.library:<14} {cell.role.value:<14} "
                f"{'Yes' if cell.is_sequential else 'No':<4} "
                f"{'Yes' if cell.is_scan else 'No':<5} "
                f"{cell.area:<7.2f} {equiv}"
            )
        return "\n".join(lines)


__all__ = [
    "BooleanFunctionEvaluator",
    "CellLibraryOptions",
    "CellLibraryRegistry",
    "CellRoleClassifier",
    "ParserCallback",
    "ScanPairingDiagnostic",
    "ScanPairingResult",
    "VALID_DUPLICATE_POLICIES",
]
