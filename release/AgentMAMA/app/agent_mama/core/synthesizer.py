"""Native pure-Python RTL synthesizer (Pass-1/2 RTL AST -> generic RTL-cell netlist).

Layer 1 module: Phase 18 covers combinational control & datapath lowering
(``assign``, ``always_comb``, ``always @(*)``, ``always_latch``, ``if/else``,
``case/casex/casez``, datapath arithmetic, comparators, barrel shifters,
and inferred latches); Phase 19 adds sequential ``always_ff`` lowering.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.core.cell_lowering import _eval_gate_4val
from agent_mama.core.elaborator import (
    ConstVal,
    ElaborationResult,
    UnrolledModuleArtifact,
    eval_const_expr,
    parse_verilog_literal_bits,
)
from agent_mama.core.models import (
    BitRange,
    BitRef,
    DesignAbstraction,
    DesignIR,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
)
from agent_mama.core.verilog_parser import (
    AlwaysBlock,
    AssignStmt,
    BinaryExpr,
    BlockStmt,
    CallExpr,
    CaseStmt,
    ConcatExpr,
    ContinuousAssign,
    ForStmt,
    IdentExpr,
    IfStmt,
    IndexExpr,
    LiteralExpr,
    NullStmt,
    RepeatExpr,
    SliceExpr,
    TernaryExpr,
    UnaryExpr,
)
from agent_mama.errors import SourceSpan, SynthesisError

CONST_0 = 0
CONST_1 = 1
CONST_X = 2
CONST_Z = 3

_CONST_NODE_CHARS: dict[int, str] = {
    CONST_0: "0",
    CONST_1: "1",
    CONST_X: "X",
    CONST_Z: "Z",
}
_CHAR_CONST_NODES: dict[str, int] = {
    "0": CONST_0,
    "1": CONST_1,
    "x": CONST_X,
    "X": CONST_X,
    "z": CONST_Z,
    "Z": CONST_Z,
}
_BIT_CHARS: dict[str, str] = {
    "0": "0",
    "1": "1",
    "x": "X",
    "X": "X",
    "z": "Z",
    "Z": "Z",
}

_MAX_COMB_LOOP_ITERS = 65_536


# =============================================================================
# Diagnostics & Result Structures
# =============================================================================


@dataclass(frozen=True, slots=True)
class InferredLatchInfo:
    """Metadata describing an inferred level-sensitive latch (``DLAT``)."""

    module_name: str
    signal: str
    explicit_latch: bool
    span: SourceSpan | None = None

    def format_diagnostic(self) -> str:
        loc = f" ({self.span.format()})" if self.span and self.span.format() else ""
        if self.explicit_latch:
            return f"// Note: [SYNTH-102] Synthesized explicit always_latch on '{self.module_name}::{self.signal}'.{loc}"
        return (
            f"// Warning: [SYNTH-101] Inferred latch (DLAT) on incomplete combinational "
            f"assignment to '{self.module_name}::{self.signal}'.{loc}"
        )


@dataclass(frozen=True, slots=True)
class ExprVec:
    """Ordered MSB-to-LSB generic bit-ID vector plus Verilog signedness."""

    bits: tuple[int, ...]
    is_signed: bool = False

    @property
    def width(self) -> int:
        return len(self.bits)


@dataclass(slots=True)
class _GenericNode:
    """Single node inside :class:`GenericNetlistBuilder`."""

    node_id: int
    cell_type: str  # TIE0/TIE1/TIEX/TIEZ/PI/BUF/INV/AND2/OR2/NAND2/NOR2/XOR2/XNOR2/MUX2/DLAT/PosedgeDff*/NegedgeDff*
    name: str
    inputs: dict[str, int] = field(default_factory=dict)
    source_ref: BitRef | None = None
    is_sequential: bool = False
    attributes: dict[str, Any] = field(default_factory=dict)
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class SequentialRegisterInfo:
    """Summary of one synthesized sequential register/bit-vector."""

    module_name: str
    signal: str
    width: int
    clock_signal: str
    clock_edge: str  # "posedge" | "negedge"
    async_reset: str | None = None
    async_set: str | None = None
    primitive_types: tuple[str, ...] = ()


@dataclass(slots=True)
class RtlSynthesisResult:
    """Complete combinational + sequential synthesis result for one module."""

    module_def: ModuleDef
    gate_count: int
    latch_count: int
    dff_count: int
    inferred_latches: tuple[InferredLatchInfo, ...]
    registers: tuple[SequentialRegisterInfo, ...]
    diagnostics: list[str]


@dataclass(slots=True)
class CombinationalSynthesisResult:
    """Result returned after lowering one RTL module into a generic gate netlist."""

    module_def: ModuleDef
    gate_count: int
    latch_count: int
    inferred_latches: tuple[InferredLatchInfo, ...]
    diagnostics: list[str]
    dff_count: int = 0
    registers: tuple[SequentialRegisterInfo, ...] = ()


# =============================================================================
# Hash-Consed Generic RTL-Cell Netlist Builder
# =============================================================================


class GenericNetlistBuilder:
    """Builds constant-folded, hash-consed generic combinational/latch netlists."""

    def __init__(self, module_name: str) -> None:
        self.module_name = module_name
        self.nodes: list[_GenericNode] = [
            _GenericNode(CONST_0, "TIE0", "__const_0"),
            _GenericNode(CONST_1, "TIE1", "__const_1"),
            _GenericNode(CONST_X, "TIEX", "__const_x"),
            _GenericNode(CONST_Z, "TIEZ", "__const_z"),
        ]
        self._cse: dict[tuple[Any, ...], int] = {}
        self._pi_map: dict[tuple[str, int | None], int] = {}
        self._outputs: dict[tuple[str, int | None], int] = {}
        self._latches: list[tuple[tuple[str, int | None], int]] = []
        self._dffs: list[tuple[tuple[str, int | None], int]] = []

    def new_pi(self, net_name: str, bit: int | None = None, *, span: SourceSpan | None = None) -> int:
        key = (net_name, bit)
        if key in self._pi_map:
            return self._pi_map[key]
        nid = len(self.nodes)
        label = f"{net_name}[{bit}]" if bit is not None else net_name
        self.nodes.append(
            _GenericNode(
                nid,
                "PI",
                label,
                source_ref=BitRef(net_name=net_name, bit=bit),
                span=span,
            )
        )
        self._pi_map[key] = nid
        return nid

    def emit_buf(self, a: int) -> int:
        if a in _CONST_NODE_CHARS:
            return a
        key = ("BUF", a)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(_GenericNode(nid, "BUF", f"__synth_buf_{nid}", {"A": a}))
        self._cse[key] = nid
        return nid

    def emit_inv(self, a: int) -> int:
        if a == CONST_0:
            return CONST_1
        if a == CONST_1:
            return CONST_0
        if a in (CONST_X, CONST_Z):
            return CONST_X
        node_a = self.nodes[a]
        if node_a.cell_type == "INV":
            return node_a.inputs["A"]
        key = ("INV", a)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(_GenericNode(nid, "INV", f"__synth_inv_{nid}", {"A": a}))
        self._cse[key] = nid
        return nid

    def emit_and2(self, a: int, b: int) -> int:
        if a == CONST_0 or b == CONST_0:
            return CONST_0
        if a == CONST_1:
            return b
        if b == CONST_1:
            return a
        if a == b:
            return a
        if self.nodes[a].cell_type == "INV" and self.nodes[a].inputs["A"] == b:
            return CONST_0
        if self.nodes[b].cell_type == "INV" and self.nodes[b].inputs["A"] == a:
            return CONST_0
        if a in (CONST_X, CONST_Z) or b in (CONST_X, CONST_Z):
            return CONST_X
        lo, hi = (a, b) if a <= b else (b, a)
        key = ("AND2", lo, hi)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(_GenericNode(nid, "AND2", f"__synth_and_{nid}", {"A": lo, "B": hi}))
        self._cse[key] = nid
        return nid

    def emit_or2(self, a: int, b: int) -> int:
        if a == CONST_1 or b == CONST_1:
            return CONST_1
        if a == CONST_0:
            return b
        if b == CONST_0:
            return a
        if a == b:
            return a
        if self.nodes[a].cell_type == "INV" and self.nodes[a].inputs["A"] == b:
            return CONST_1
        if self.nodes[b].cell_type == "INV" and self.nodes[b].inputs["A"] == a:
            return CONST_1
        if a in (CONST_X, CONST_Z) or b in (CONST_X, CONST_Z):
            return CONST_X
        lo, hi = (a, b) if a <= b else (b, a)
        key = ("OR2", lo, hi)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(_GenericNode(nid, "OR2", f"__synth_or_{nid}", {"A": lo, "B": hi}))
        self._cse[key] = nid
        return nid

    def emit_xor2(self, a: int, b: int) -> int:
        if a == CONST_0:
            return b
        if b == CONST_0:
            return a
        if a == CONST_1:
            return self.emit_inv(b)
        if b == CONST_1:
            return self.emit_inv(a)
        if a == b:
            return CONST_0
        if self.nodes[a].cell_type == "INV" and self.nodes[a].inputs["A"] == b:
            return CONST_1
        if self.nodes[b].cell_type == "INV" and self.nodes[b].inputs["A"] == a:
            return CONST_1
        if a in (CONST_X, CONST_Z) or b in (CONST_X, CONST_Z):
            return CONST_X
        lo, hi = (a, b) if a <= b else (b, a)
        key = ("XOR2", lo, hi)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(_GenericNode(nid, "XOR2", f"__synth_xor_{nid}", {"A": lo, "B": hi}))
        self._cse[key] = nid
        return nid

    def emit_nand2(self, a: int, b: int) -> int:
        return self.emit_inv(self.emit_and2(a, b))

    def emit_nor2(self, a: int, b: int) -> int:
        return self.emit_inv(self.emit_or2(a, b))

    def emit_xnor2(self, a: int, b: int) -> int:
        return self.emit_inv(self.emit_xor2(a, b))

    def emit_mux2(self, sel: int, d0: int, d1: int) -> int:
        if sel == CONST_0:
            return d0
        if sel == CONST_1:
            return d1
        if d0 == d1:
            return d0
        if d0 == CONST_0 and d1 == CONST_1:
            return sel
        if d0 == CONST_1 and d1 == CONST_0:
            return self.emit_inv(sel)
        if d1 == CONST_0:
            return self.emit_and2(self.emit_inv(sel), d0)
        if d0 == CONST_0:
            return self.emit_and2(sel, d1)
        if d1 == CONST_1:
            return self.emit_or2(sel, d0)
        if d0 == CONST_1:
            return self.emit_or2(self.emit_inv(sel), d1)
        key = ("MUX2", sel, d0, d1)
        if key in self._cse:
            return self._cse[key]
        nid = len(self.nodes)
        self.nodes.append(
            _GenericNode(nid, "MUX2", f"__synth_mux_{nid}", {"S": sel, "D0": d0, "D1": d1})
        )
        self._cse[key] = nid
        return nid

    def emit_dlat(
        self,
        enable: int,
        data: int,
        target_key: tuple[str, int | None],
        *,
        span: SourceSpan | None = None,
    ) -> int:
        nid = len(self.nodes)
        label = f"{target_key[0]}[{target_key[1]}]" if target_key[1] is not None else target_key[0]
        self.nodes.append(
            _GenericNode(
                nid,
                "DLAT",
                f"__synth_dlat_{label}_{nid}",
                {"G": enable, "D": data},
                is_sequential=True,
                span=span,
            )
        )
        self._latches.append((target_key, nid))
        return nid

    def allocate_dff(
        self,
        target_key: tuple[str, int | None],
        *,
        span: SourceSpan | None = None,
    ) -> int:
        """Pre-allocate a sequential DFF node so combinational/FSM loops can read its Q."""
        nid = len(self.nodes)
        label = f"{target_key[0]}[{target_key[1]}]" if target_key[1] is not None else target_key[0]
        self.nodes.append(
            _GenericNode(
                nid,
                "PosedgeDff",
                f"__synth_dff_{label}_{nid}",
                {},
                is_sequential=True,
                span=span,
            )
        )
        self._dffs.append((target_key, nid))
        return nid

    def finalize_dff(
        self,
        dff_nid: int,
        *,
        cell_type: str,
        clock_node: int,
        data_node: int,
        clock_edge: str,
        rn_node: int | None = None,
        sn_node: int | None = None,
        extra_attrs: Mapping[str, Any] | None = None,
    ) -> None:
        """Bind clock, data, async reset/set inputs and cell type on an allocated DFF."""
        node = self.nodes[dff_nid]
        node.cell_type = cell_type
        ck_pin = "CKN" if clock_edge == "negedge" else "CK"
        conns: dict[str, int] = {ck_pin: clock_node, "D": data_node}
        if rn_node is not None:
            conns["RN"] = rn_node
        if sn_node is not None:
            conns["SN"] = sn_node
        node.inputs = conns
        if extra_attrs:
            node.attributes.update(extra_attrs)

    def bind_output(self, net_name: str, bit: int | None, node_id: int) -> None:
        self._outputs[(net_name, bit)] = node_id

    def reduce_and(self, bits: Sequence[int]) -> int:
        acc = CONST_1
        for b in bits:
            acc = self.emit_and2(acc, b)
        return acc

    def reduce_or(self, bits: Sequence[int]) -> int:
        acc = CONST_0
        for b in bits:
            acc = self.emit_or2(acc, b)
        return acc

    def reduce_xor(self, bits: Sequence[int]) -> int:
        acc = CONST_0
        for b in bits:
            acc = self.emit_xor2(acc, b)
        return acc

    def to_module_def(
        self,
        base_module: ModuleDef,
        *,
        preserve_instances: Mapping[str, Instance] | None = None,
        inferred_latches: Sequence[InferredLatchInfo] = (),
        registers: Sequence[SequentialRegisterInfo] = (),
    ) -> tuple[ModuleDef, int, int, int]:
        """Materialize reachable combinational, latch, and DFF logic into a generic ``ModuleDef``."""
        nets: dict[str, Net] = {
            k: Net(
                name=v.name,
                bit_range=v.bit_range,
                is_supply0=v.is_supply0,
                is_supply1=v.is_supply1,
                is_tri=v.is_tri,
                span=v.span,
                attributes=dict(v.attributes),
            )
            for k, v in base_module.nets.items()
        }
        instances: dict[str, Instance] = dict(preserve_instances or {})

        # Mark reachable nodes backwards from bound outputs, latches, and DFFs
        needed: set[int] = set()
        stack: list[int] = list(self._outputs.values())
        for _tkey, nid in self._latches:
            stack.append(nid)
        for _tkey, nid in self._dffs:
            stack.append(nid)
        while stack:
            nid = stack.pop()
            if nid in needed:
                continue
            needed.add(nid)
            for inp in self.nodes[nid].inputs.values():
                if inp not in needed:
                    stack.append(inp)

        def node_ref(nid: int) -> BitRef:
            n = self.nodes[nid]
            if n.cell_type == "TIE0":
                return BitRef(const_val="0")
            if n.cell_type == "TIE1":
                return BitRef(const_val="1")
            if n.cell_type in ("TIEX", "TIEZ"):
                return BitRef(const_val=_CONST_NODE_CHARS[nid])
            if n.cell_type == "PI":
                assert n.source_ref is not None
                return n.source_ref
            wname = f"__n{nid}"
            if wname not in nets:
                nets[wname] = Net(name=wname, span=n.span, attributes={"synthesized_wire": True})
            return BitRef(net_name=wname)

        gate_count = 0
        latch_count = 0
        dff_count = 0
        for nid in sorted(needed):
            n = self.nodes[nid]
            if n.cell_type in ("TIE0", "TIE1", "TIEX", "TIEZ", "PI"):
                continue
            out_ref = node_ref(nid)
            conns = {pin: (node_ref(in_id),) for pin, in_id in n.inputs.items()}
            conns["Q" if n.is_sequential else "Y"] = (out_ref,)
            inst_name = f"g_synth_{nid}"
            while inst_name in instances:
                inst_name = f"_{inst_name}"
            instances[inst_name] = Instance(
                name=inst_name,
                cell_or_module=n.cell_type,
                is_leaf_cell=True,
                connections=conns,
                span=n.span,
                attributes=dict(n.attributes),
            )
            if n.cell_type == "DLAT":
                latch_count += 1
            elif n.cell_type.startswith(("PosedgeDff", "NegedgeDff")):
                dff_count += 1
            else:
                gate_count += 1

        # Connect every bound output (port or internal driven target) via BUF
        for b_idx, ((net_name, bit), src_nid) in enumerate(
            sorted(self._outputs.items(), key=lambda x: (x[0][0], -1 if x[0][1] is None else x[0][1]))
        ):
            if net_name not in nets:
                nets[net_name] = Net(name=net_name)
            dst_ref = BitRef(net_name=net_name, bit=bit)
            inst_name = f"g_out_{b_idx}"
            while inst_name in instances:
                inst_name = f"_{inst_name}"
            instances[inst_name] = Instance(
                name=inst_name,
                cell_or_module="BUF",
                is_leaf_cell=True,
                connections={"A": (node_ref(src_nid),), "Y": (dst_ref,)},
            )
            gate_count += 1

        has_rtl_child = False
        new_mod = ModuleDef(
            name=base_module.name,
            abstraction=DesignAbstraction.MIXED if has_rtl_child else DesignAbstraction.GATE,
            ports=dict(base_module.ports),
            parameters=dict(base_module.parameters),
            nets=nets,
            instances=instances,
            is_blackbox=base_module.is_blackbox,
            is_hard_module=base_module.is_hard_module,
            rtl_summary={
                **(base_module.rtl_summary or {}),
                "synthesized_combinational": True,
                "synthesized_sequential": (dff_count > 0),
                "generic_gate_count": gate_count,
                "generic_latch_count": latch_count,
                "generic_dff_count": dff_count,
                "inferred_latch_signals": [l.signal for l in inferred_latches if not l.explicit_latch],
                "sequential_register_signals": [r.signal for r in registers],
            },
            span=base_module.span,
            attributes={
                **base_module.attributes,
                "synthesized_combinational": True,
                "synthesized_sequential": (dff_count > 0),
            },
        )
        return new_mod, gate_count, latch_count, dff_count


# =============================================================================
# Combinational Control & Datapath Lowering Engine
# =============================================================================


class CombinationalLowerer:
    """Lowers continuous assigns and combinational/latch procedural blocks into generic gates."""

    def __init__(
        self,
        module_def: ModuleDef,
        artifact: UnrolledModuleArtifact,
    ) -> None:
        self.mod = module_def
        self.art = artifact
        self.builder = GenericNetlistBuilder(module_def.name)
        self.const_env: dict[str, ConstVal] = {**artifact.eval_params, **artifact.local_params}
        self.inferred_latches: list[InferredLatchInfo] = []
        self.diagnostics: list[str] = []

        # Map signal bits to their active read source (initially PI for ports & child inst outputs)
        self._signal_bits: dict[tuple[str, int | None], int] = {}
        self._net_signed: dict[str, bool] = {}
        for pname, port in self.mod.ports.items():
            self._net_signed[pname] = port.is_signed
        for nname, net in self.mod.nets.items():
            if nname not in self._net_signed:
                self._net_signed[nname] = bool(net.attributes.get("signed", False))

        self._init_initial_signal_map()

    def _init_initial_signal_map(self) -> None:
        # 1) Module nets / ports start as PI or tie constants (supply0/1)
        for nname, net in self.mod.nets.items():
            indices: tuple[int | None, ...] = (
                net.bit_range.indices if net.bit_range is not None else (None,)
            )
            for b in indices:
                if net.is_supply0:
                    self._signal_bits[(nname, b)] = CONST_0
                elif net.is_supply1:
                    self._signal_bits[(nname, b)] = CONST_1
                else:
                    self._signal_bits[(nname, b)] = self.builder.new_pi(nname, b, span=net.span)

        # 2) Any child sub-module / leaf gate outputs feeding internal nets act as combinational sources
        for inst in self.mod.instances.values():
            if "Y" in inst.connections and inst.cell_or_module.upper() in ("AND", "OR", "NAND", "NOR", "XOR", "XNOR", "BUF", "NOT"):
                for br in inst.connections["Y"]:
                    if not br.is_constant and br.net_name is not None:
                        self._signal_bits[(br.net_name, br.bit)] = self.builder.new_pi(
                            br.net_name, br.bit, span=inst.span
                        )

    def _norm_key(self, net_name: str, bit: int | None) -> tuple[str, int | None]:
        net = self.mod.nets.get(net_name)
        if net is None or net.bit_range is None:
            return (net_name, None)
        return (net_name, bit)

    def _get_net_vec(self, net_name: str, span: SourceSpan | None = None) -> ExprVec:
        net = self.mod.nets.get(net_name)
        is_s = self._net_signed.get(net_name, False)
        if net is None:
            bit = self._signal_bits.setdefault(
                (net_name, None), self.builder.new_pi(net_name, None, span=span)
            )
            return ExprVec((bit,), is_signed=is_s)
        if net.bit_range is None:
            bit = self._signal_bits.setdefault(
                (net_name, None), self.builder.new_pi(net_name, None, span=span)
            )
            return ExprVec((bit,), is_signed=is_s)
        bits = tuple(
            self._signal_bits.setdefault((net_name, b), self.builder.new_pi(net_name, b, span=span))
            for b in net.bit_range.indices
        )
        return ExprVec(bits, is_signed=is_s)

    def _fit_vec(
        self,
        vec: ExprVec,
        target_width: int,
        *,
        is_signed: bool | None = None,
    ) -> ExprVec:
        signed = vec.is_signed if is_signed is None else is_signed
        if target_width <= 0 or vec.width == target_width:
            return ExprVec(vec.bits, is_signed=signed)
        if vec.width > target_width:
            return ExprVec(vec.bits[-target_width:], is_signed=signed)
        pad_bit = vec.bits[0] if (signed and vec.bits) else CONST_0
        pad = (pad_bit,) * (target_width - vec.width)
        return ExprVec(pad + vec.bits, is_signed=signed)

    # ------------------------------------------------------------------
    # LValue Bit Target Resolution
    # ------------------------------------------------------------------

    def _resolve_lvalue_keys(self, lhs: Any) -> list[tuple[str, int | None]]:
        if isinstance(lhs, IdentExpr):
            net = self.mod.nets.get(lhs.name)
            if net is None or net.bit_range is None:
                return [(lhs.name, None)]
            return [(lhs.name, b) for b in net.bit_range.indices]

        if isinstance(lhs, IndexExpr) and isinstance(lhs.target, IdentExpr):
            net = self.mod.nets.get(lhs.target.name)
            idx = eval_const_expr(lhs.index, self.const_env).as_int(lhs.span)
            if net is None or net.bit_range is None:
                return [(lhs.target.name, None)] if idx == 0 else []
            return [(lhs.target.name, idx)] if net.bit_range.contains(idx) else []

        if isinstance(lhs, SliceExpr) and isinstance(lhs.target, IdentExpr):
            net = self.mod.nets.get(lhs.target.name)
            left = eval_const_expr(lhs.left, self.const_env).as_int(lhs.span)
            right = eval_const_expr(lhs.right, self.const_env).as_int(lhs.span)
            br = net.bit_range if net is not None else None
            ascending = br is not None and not br.is_descending
            if lhs.mode == ":":
                step = 1 if left <= right else -1
                indices = list(range(left, right + step, step))
            elif lhs.mode == "+:":
                indices = (
                    list(range(left, left + right))
                    if ascending
                    else list(range(left + right - 1, left - 1, -1))
                )
            else:
                indices = (
                    list(range(left - right + 1, left + 1))
                    if ascending
                    else list(range(left, left - right, -1))
                )
            if br is None:
                return [(lhs.target.name, None)] if indices == [0] else []
            return [(lhs.target.name, b) for b in indices if br.contains(b)]

        if isinstance(lhs, ConcatExpr):
            out: list[tuple[str, int | None]] = []
            for p in lhs.parts:
                out.extend(self._resolve_lvalue_keys(p))
            return out

        raise SynthesisError(
            f"Unsupported combinational LHS target '{type(lhs).__name__}' in module '{self.mod.name}'.",
            code="SYNTH-103",
            span=getattr(lhs, "span", None),
        )

    # ------------------------------------------------------------------
    # Combinational Expression Lowering
    # ------------------------------------------------------------------

    def lower_expr(
        self,
        expr: Any,
        *,
        ctx_width: int | None = None,
        ctx_signed: bool | None = None,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None = None,
    ) -> ExprVec:
        if isinstance(expr, LiteralExpr):
            bits = parse_verilog_literal_bits(expr.raw, target_width=ctx_width, span=expr.span)
            is_s = "'s" in expr.raw.lower()
            node_bits = tuple(_CHAR_CONST_NODES.get(b, CONST_X) for b in bits)
            res = ExprVec(node_bits, is_signed=is_s)
            if ctx_width is not None and res.width != ctx_width:
                return self._fit_vec(res, ctx_width, is_signed=ctx_signed if ctx_signed is not None else is_s)
            return res

        if isinstance(expr, IdentExpr):
            if expr.name in self.const_env:
                cv = self.const_env[expr.name]
                iv = cv.as_int(expr.span)
                w = ctx_width or cv.width or max(1, iv.bit_length())
                bits = tuple(CONST_1 if ((iv >> b) & 1) else CONST_0 for b in range(w - 1, -1, -1))
                return ExprVec(bits, is_signed=cv.is_signed)

            vec = self._read_net_from_frame(expr.name, frame, expr.span)
            if ctx_width is not None and vec.width != ctx_width:
                return self._fit_vec(
                    vec, ctx_width, is_signed=ctx_signed if ctx_signed is not None else vec.is_signed
                )
            return vec

        if isinstance(expr, IndexExpr):
            return self._lower_index(expr, frame)

        if isinstance(expr, SliceExpr):
            return self._lower_slice(expr, frame)

        if isinstance(expr, ConcatExpr):
            parts: list[int] = []
            for p in expr.parts:
                # Concat parts are self-determined!
                pv = self.lower_expr(p, frame=frame)
                parts.extend(pv.bits)
            res = ExprVec(tuple(parts), is_signed=False)
            if ctx_width is not None and res.width != ctx_width:
                return self._fit_vec(res, ctx_width, is_signed=False)
            return res

        if isinstance(expr, RepeatExpr):
            cnt = eval_const_expr(expr.count, self.const_env).as_int(expr.span)
            inner = self.lower_expr(ConcatExpr(expr.parts, expr.span), frame=frame)
            bits = inner.bits * max(0, cnt)
            res = ExprVec(bits, is_signed=False)
            if ctx_width is not None and res.width != ctx_width:
                return self._fit_vec(res, ctx_width, is_signed=False)
            return res

        if isinstance(expr, CallExpr):
            if expr.name == "$signed" and len(expr.args) == 1:
                inner = self.lower_expr(expr.args[0], ctx_width=ctx_width, ctx_signed=True, frame=frame)
                return ExprVec(inner.bits, is_signed=True)
            if expr.name == "$unsigned" and len(expr.args) == 1:
                inner = self.lower_expr(expr.args[0], ctx_width=ctx_width, ctx_signed=False, frame=frame)
                return ExprVec(inner.bits, is_signed=False)
            # Constant function evaluation fallback ($clog2, etc.)
            cv = eval_const_expr(expr, self.const_env)
            iv = cv.as_int(expr.span)
            w = ctx_width or cv.width or max(1, iv.bit_length())
            return ExprVec(tuple(CONST_1 if ((iv >> b) & 1) else CONST_0 for b in range(w - 1, -1, -1)))

        if isinstance(expr, UnaryExpr):
            return self._lower_unary(expr, ctx_width=ctx_width, ctx_signed=ctx_signed, frame=frame)

        if isinstance(expr, BinaryExpr):
            return self._lower_binary(expr, ctx_width=ctx_width, ctx_signed=ctx_signed, frame=frame)

        if isinstance(expr, TernaryExpr):
            cond_v = self.lower_expr(expr.cond, frame=frame)
            cond_b = self.builder.reduce_or(cond_v.bits) if cond_v.width > 1 else cond_v.bits[0]
            t_raw = self.lower_expr(expr.true_expr, ctx_width=ctx_width, frame=frame)
            f_raw = self.lower_expr(expr.false_expr, ctx_width=ctx_width, frame=frame)
            is_s = t_raw.is_signed and f_raw.is_signed
            w = ctx_width or max(t_raw.width, f_raw.width)
            tv = self._fit_vec(t_raw, w, is_signed=is_s)
            fv = self._fit_vec(f_raw, w, is_signed=is_s)
            out_bits = tuple(self.builder.emit_mux2(cond_b, fv.bits[i], tv.bits[i]) for i in range(w))
            return ExprVec(out_bits, is_signed=is_s)

        raise SynthesisError(
            f"Unsupported combinational expression '{type(expr).__name__}' in '{self.mod.name}'.",
            code="SYNTH-104",
            span=getattr(expr, "span", None),
        )

    def _read_net_from_frame(
        self,
        net_name: str,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None,
        span: SourceSpan | None,
    ) -> ExprVec:
        base = self._get_net_vec(net_name, span=span)
        if frame is None:
            return base
        net = self.mod.nets.get(net_name)
        indices: tuple[int | None, ...] = (
            net.bit_range.indices if (net is not None and net.bit_range is not None) else (None,)
        )
        out: list[int] = []
        for pos, b in enumerate(indices):
            key = self._norm_key(net_name, b)
            if key in frame:
                w_cond, val_bit = frame[key]
                if w_cond == CONST_1:
                    out.append(val_bit)
                elif w_cond == CONST_0:
                    out.append(base.bits[pos])
                else:
                    out.append(self.builder.emit_mux2(w_cond, base.bits[pos], val_bit))
            else:
                out.append(base.bits[pos])
        return ExprVec(tuple(out), is_signed=base.is_signed)

    def _lower_index(
        self,
        expr: IndexExpr,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None,
    ) -> ExprVec:
        if isinstance(expr.target, IdentExpr):
            tvec = self._read_net_from_frame(expr.target.name, frame, expr.span)
            net = self.mod.nets.get(expr.target.name)
            br = net.bit_range if net is not None else None
        else:
            tvec = self.lower_expr(expr.target, frame=frame)
            br = BitRange(tvec.width - 1, 0) if tvec.width > 1 else None

        try:
            idx = eval_const_expr(expr.index, self.const_env).as_int(expr.span)
            if br is None:
                return ExprVec((tvec.bits[0],) if idx == 0 else (CONST_X,))
            if not br.contains(idx):
                return ExprVec((CONST_X,))
            pos = br.indices.index(idx)
            return ExprVec((tvec.bits[pos],))
        except SynthesisError:
            raise
        except Exception:
            # Dynamic runtime index into vector -> MUX tree
            sel_vec = self.lower_expr(expr.index, frame=frame)
            return self._dynamic_bit_select(tvec, br, sel_vec)

    def _dynamic_bit_select(
        self,
        tvec: ExprVec,
        br: BitRange | None,
        sel_vec: ExprVec,
    ) -> ExprVec:
        indices = br.indices if br is not None else (0,)
        idx_to_bit = {indices[p]: tvec.bits[p] for p in range(len(indices))}
        sel_w = min(sel_vec.width, 16)
        n_entries = 1 << sel_w
        if sel_w == 0:
            return ExprVec((idx_to_bit.get(0, CONST_X),))
        stage = [idx_to_bit.get(i, CONST_X) for i in range(n_entries)]
        for s_bit_idx in range(sel_w):
            sel_b = sel_vec.bits[-1 - s_bit_idx]
            nxt: list[int] = []
            for j in range(0, len(stage), 2):
                nxt.append(self.builder.emit_mux2(sel_b, stage[j], stage[j + 1]))
            stage = nxt
        return ExprVec((stage[0],))

    def _lower_slice(
        self,
        expr: SliceExpr,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None,
    ) -> ExprVec:
        if isinstance(expr.target, IdentExpr):
            tvec = self._read_net_from_frame(expr.target.name, frame, expr.span)
            net = self.mod.nets.get(expr.target.name)
            br = net.bit_range if net is not None else None
        else:
            tvec = self.lower_expr(expr.target, frame=frame)
            br = BitRange(tvec.width - 1, 0) if tvec.width > 1 else None

        right = eval_const_expr(expr.right, self.const_env).as_int(expr.span)
        ascending = br is not None and not br.is_descending
        try:
            left = eval_const_expr(expr.left, self.const_env).as_int(expr.span)
            if expr.mode == ":":
                step = 1 if left <= right else -1
                sel_indices = list(range(left, right + step, step))
            elif expr.mode == "+:":
                sel_indices = (
                    list(range(left, left + right))
                    if ascending
                    else list(range(left + right - 1, left - 1, -1))
                )
            else:
                sel_indices = (
                    list(range(left - right + 1, left + 1))
                    if ascending
                    else list(range(left, left - right, -1))
                )
            out: list[int] = []
            for idx in sel_indices:
                if br is None:
                    out.append(tvec.bits[0] if idx == 0 else CONST_X)
                elif br.contains(idx):
                    out.append(tvec.bits[br.indices.index(idx)])
                else:
                    out.append(CONST_X)
            return ExprVec(tuple(out))
        except Exception:
            # Dynamic indexed part-select base +: W or base -: W
            if expr.mode not in ("+:", "-:") or right <= 0:
                raise
            base_vec = self.lower_expr(expr.left, frame=frame)
            out_bits: list[int] = []
            indices = br.indices if br is not None else (0,)
            idx_to_bit = {indices[p]: tvec.bits[p] for p in range(len(indices))}
            offsets = range(right - 1, -1, -1) if expr.mode == "+:" else range(0, -right, -1)
            if ascending:
                offsets = range(0, right) if expr.mode == "+:" else range(-right + 1, 1)
            for off in offsets:
                if off == 0:
                    out_bits.append(self._dynamic_bit_select(tvec, br, base_vec).bits[0])
                else:
                    shifted = self._add_const(base_vec, off)
                    out_bits.append(self._dynamic_bit_select(tvec, br, shifted).bits[0])
            _ = idx_to_bit
            return ExprVec(tuple(out_bits))

    def _add_const(self, vec: ExprVec, delta: int) -> ExprVec:
        w = max(vec.width, abs(delta).bit_length() + 1)
        a = self._fit_vec(vec, w, is_signed=True)
        mask = (1 << w) - 1
        dval = delta & mask
        b = ExprVec(tuple(CONST_1 if ((dval >> i) & 1) else CONST_0 for i in range(w - 1, -1, -1)))
        s, _ = self._ripple_add(a.bits, b.bits, CONST_0)
        return ExprVec(s, is_signed=vec.is_signed)

    def _lower_unary(
        self,
        expr: UnaryExpr,
        *,
        ctx_width: int | None,
        ctx_signed: bool | None,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None,
    ) -> ExprVec:
        op = expr.op
        if op == "!":
            v = self.lower_expr(expr.operand, frame=frame)
            bit = self.builder.emit_inv(self.builder.reduce_or(v.bits))
            return self._fit_vec(ExprVec((bit,)), ctx_width or 1, is_signed=False)
        if op in ("&", "~&", "|", "~|", "^", "^~", "~^"):
            v = self.lower_expr(expr.operand, frame=frame)
            if op == "&":
                bit = self.builder.reduce_and(v.bits)
            elif op == "~&":
                bit = self.builder.emit_inv(self.builder.reduce_and(v.bits))
            elif op == "|":
                bit = self.builder.reduce_or(v.bits)
            elif op == "~|":
                bit = self.builder.emit_inv(self.builder.reduce_or(v.bits))
            elif op == "^":
                bit = self.builder.reduce_xor(v.bits)
            else:
                bit = self.builder.emit_inv(self.builder.reduce_xor(v.bits))
            return self._fit_vec(ExprVec((bit,)), ctx_width or 1, is_signed=False)

        v = self.lower_expr(expr.operand, ctx_width=ctx_width, ctx_signed=ctx_signed, frame=frame)
        if op == "+":
            return v
        if op == "~":
            return ExprVec(tuple(self.builder.emit_inv(b) for b in v.bits), is_signed=v.is_signed)
        if op == "-":
            inv_bits = tuple(self.builder.emit_inv(b) for b in v.bits)
            zeros = (CONST_0,) * v.width
            neg_bits, _ = self._ripple_add(zeros, inv_bits, CONST_1)
            return ExprVec(neg_bits, is_signed=v.is_signed)
        raise SynthesisError(f"Unsupported unary operator '{op}'.", code="SYNTH-104", span=expr.span)

    def _lower_binary(
        self,
        expr: BinaryExpr,
        *,
        ctx_width: int | None,
        ctx_signed: bool | None,
        frame: Mapping[tuple[str, int | None], tuple[int, int]] | None,
    ) -> ExprVec:
        op = expr.op

        # Self-determined 1-bit logical ops
        if op in ("&&", "||"):
            lv = self.lower_expr(expr.left, frame=frame)
            rv = self.lower_expr(expr.right, frame=frame)
            lb = self.builder.reduce_or(lv.bits) if lv.width > 1 else lv.bits[0]
            rb = self.builder.reduce_or(rv.bits) if rv.width > 1 else rv.bits[0]
            bit = self.builder.emit_and2(lb, rb) if op == "&&" else self.builder.emit_or2(lb, rb)
            return self._fit_vec(ExprVec((bit,)), ctx_width or 1, is_signed=False)

        # Shift operators: LHS width is context-determined, RHS shift amount is unsigned self-determined
        if op in ("<<", "<<<", ">>", ">>>"):
            lhs = self.lower_expr(expr.left, ctx_width=ctx_width, ctx_signed=ctx_signed, frame=frame)
            try:
                sh_amt = eval_const_expr(expr.right, self.const_env).as_int(expr.span)
                return self._const_shift(lhs, op, sh_amt)
            except SynthesisError:
                raise
            except Exception:
                rhs = self.lower_expr(expr.right, frame=frame)
                return self._barrel_shift(lhs, op, rhs)

        # Self-determined operand sizing for comparisons
        if op in ("==", "!=", "===", "!==", "==?", "!=?", "<", "<=", ">", ">="):
            l_raw = self.lower_expr(expr.left, frame=frame)
            r_raw = self.lower_expr(expr.right, frame=frame)
            both_signed = l_raw.is_signed and r_raw.is_signed
            w = max(l_raw.width, r_raw.width)
            lv = self._fit_vec(l_raw, w, is_signed=both_signed)
            rv = self._fit_vec(r_raw, w, is_signed=both_signed)
            bit = self._compare_vecs(lv, rv, op, both_signed)
            return self._fit_vec(ExprVec((bit,)), ctx_width or 1, is_signed=False)

        # Context-determined bitwise & arithmetic ops
        l_raw = self.lower_expr(expr.left, ctx_width=ctx_width, frame=frame)
        r_raw = self.lower_expr(expr.right, ctx_width=ctx_width, frame=frame)
        both_signed = l_raw.is_signed and r_raw.is_signed
        out_signed = both_signed if ctx_signed is None else ctx_signed
        w = ctx_width or max(l_raw.width, r_raw.width)
        lv = self._fit_vec(l_raw, w, is_signed=both_signed)
        rv = self._fit_vec(r_raw, w, is_signed=both_signed)

        if op == "&":
            return ExprVec(tuple(self.builder.emit_and2(lv.bits[i], rv.bits[i]) for i in range(w)), is_signed=out_signed)
        if op == "|":
            return ExprVec(tuple(self.builder.emit_or2(lv.bits[i], rv.bits[i]) for i in range(w)), is_signed=out_signed)
        if op == "^":
            return ExprVec(tuple(self.builder.emit_xor2(lv.bits[i], rv.bits[i]) for i in range(w)), is_signed=out_signed)
        if op in ("^~", "~^"):
            return ExprVec(tuple(self.builder.emit_xnor2(lv.bits[i], rv.bits[i]) for i in range(w)), is_signed=out_signed)
        if op == "+":
            s, _ = self._ripple_add(lv.bits, rv.bits, CONST_0)
            return ExprVec(s, is_signed=out_signed)
        if op == "-":
            inv_r = tuple(self.builder.emit_inv(b) for b in rv.bits)
            s, _ = self._ripple_add(lv.bits, inv_r, CONST_1)
            return ExprVec(s, is_signed=out_signed)
        if op == "*":
            return self._mul_vecs(lv, rv, out_signed=out_signed)
        if op in ("/", "%"):
            return self._divmod_vecs(lv, rv, op, both_signed, out_signed, expr.span)

        raise SynthesisError(f"Unsupported binary operator '{op}'.", code="SYNTH-104", span=expr.span)

    def _ripple_add(
        self,
        a: Sequence[int],
        b: Sequence[int],
        cin: int,
    ) -> tuple[tuple[int, ...], int]:
        w = len(a)
        res = [CONST_0] * w
        c = cin
        for i in range(w - 1, -1, -1):
            ai, bi = a[i], b[i]
            p = self.builder.emit_xor2(ai, bi)
            res[i] = self.builder.emit_xor2(p, c)
            c = self.builder.emit_or2(self.builder.emit_and2(ai, bi), self.builder.emit_and2(p, c))
        return tuple(res), c

    def _mul_vecs(self, lv: ExprVec, rv: ExprVec, *, out_signed: bool) -> ExprVec:
        w = lv.width
        acc = (CONST_0,) * w
        for sh in range(w):
            r_bit = rv.bits[w - 1 - sh]
            if r_bit == CONST_0:
                continue
            pp = tuple(
                (self.builder.emit_and2(lv.bits[i + sh], r_bit) if (i + sh < w) else CONST_0)
                for i in range(w)
            )
            acc, _ = self._ripple_add(acc, pp, CONST_0)
        return ExprVec(acc, is_signed=out_signed)

    def _divmod_vecs(
        self,
        lv: ExprVec,
        rv: ExprVec,
        op: str,
        both_signed: bool,
        out_signed: bool,
        span: SourceSpan | None,
    ) -> ExprVec:
        w = lv.width
        # Fast power-of-2 constant optimization
        if all(b in (CONST_0, CONST_1) for b in rv.bits) and not both_signed:
            dval = 0
            for b in rv.bits:
                dval = (dval << 1) | (1 if b == CONST_1 else 0)
            if dval == 0:
                return ExprVec((CONST_X,) * w)
            if dval & (dval - 1) == 0:
                k = dval.bit_length() - 1
                if op == "/":
                    return self._const_shift(lv, ">>", k)
                bits = tuple(
                    lv.bits[i] if (w - 1 - i) < k else CONST_0 for i in range(w)
                )
                return ExprVec(bits, is_signed=out_signed)

        if w > 16:
            raise SynthesisError(
                f"Dynamic division/modulo width {w} exceeds bounded combinational limit (16).",
                code="SYNTH-105",
                span=span,
            )

        # Unsigned restoring divider over W iterations (with sign wrapping for signed ops)
        if both_signed and w > 0:
            l_sign = lv.bits[0]
            r_sign = rv.bits[0]
            l_neg, _ = self._ripple_add((CONST_0,) * w, tuple(self.builder.emit_inv(b) for b in lv.bits), CONST_1)
            r_neg, _ = self._ripple_add((CONST_0,) * w, tuple(self.builder.emit_inv(b) for b in rv.bits), CONST_1)
            num_bits = tuple(self.builder.emit_mux2(l_sign, lv.bits[i], l_neg[i]) for i in range(w))
            den_bits = tuple(self.builder.emit_mux2(r_sign, rv.bits[i], r_neg[i]) for i in range(w))
        else:
            l_sign = CONST_0
            r_sign = CONST_0
            num_bits = lv.bits
            den_bits = rv.bits

        rem = [CONST_0] * w
        quot = [CONST_0] * w
        for step in range(w):
            # Shift rem left by 1, bringing in num_bits[step] at LSB
            trial_rem = tuple(rem[1:] + [num_bits[step]])
            # Subtract den_bits from trial_rem: diff, cout (cout == 1 iff trial_rem >= den)
            inv_den = tuple(self.builder.emit_inv(b) for b in den_bits)
            diff, cout = self._ripple_add(trial_rem, inv_den, CONST_1)
            quot[step] = cout
            rem = [self.builder.emit_mux2(cout, trial_rem[i], diff[i]) for i in range(w)]

        raw = tuple(quot) if op == "/" else tuple(rem)
        if both_signed and w > 0:
            flip = self.builder.emit_xor2(l_sign, r_sign) if op == "/" else l_sign
            raw_neg, _ = self._ripple_add((CONST_0,) * w, tuple(self.builder.emit_inv(b) for b in raw), CONST_1)
            raw = tuple(self.builder.emit_mux2(flip, raw[i], raw_neg[i]) for i in range(w))
        return ExprVec(raw, is_signed=out_signed)

    def _const_shift(self, lhs: ExprVec, op: str, sh: int) -> ExprVec:
        w = lhs.width
        if sh <= 0:
            return lhs
        if op in ("<<", "<<<"):
            if sh >= w:
                return ExprVec((CONST_0,) * w, is_signed=lhs.is_signed)
            return ExprVec(lhs.bits[sh:] + (CONST_0,) * sh, is_signed=lhs.is_signed)
        fill = lhs.bits[0] if (op == ">>>" and lhs.is_signed and lhs.bits) else CONST_0
        if sh >= w:
            return ExprVec((fill,) * w, is_signed=lhs.is_signed)
        return ExprVec((fill,) * sh + lhs.bits[:-sh], is_signed=lhs.is_signed)

    def _barrel_shift(self, lhs: ExprVec, op: str, rhs: ExprVec) -> ExprVec:
        w = lhs.width
        cur = lhs
        # Cap shift control bits to log2(w)+1, saturating upper bits via OR check
        max_stages = max(1, (w - 1).bit_length() + 1)
        for st in range(min(rhs.width, max_stages)):
            sbit = rhs.bits[-1 - st]
            amt = 1 << st
            shifted = self._const_shift(cur, op, amt)
            cur = ExprVec(
                tuple(self.builder.emit_mux2(sbit, cur.bits[i], shifted.bits[i]) for i in range(w)),
                is_signed=lhs.is_signed,
            )
        if rhs.width > max_stages:
            overflow = self.builder.reduce_or(rhs.bits[: rhs.width - max_stages])
            sat = self._const_shift(cur, op, w)
            cur = ExprVec(
                tuple(self.builder.emit_mux2(overflow, cur.bits[i], sat.bits[i]) for i in range(w)),
                is_signed=lhs.is_signed,
            )
        return cur

    def _compare_vecs(self, lv: ExprVec, rv: ExprVec, op: str, both_signed: bool) -> int:
        w = lv.width
        if op in ("==", "!=", "===", "!=="):
            eq_bits = [self.builder.emit_xnor2(lv.bits[i], rv.bits[i]) for i in range(w)]
            eq = self.builder.reduce_and(eq_bits)
            return eq if op in ("==", "===") else self.builder.emit_inv(eq)

        if op in ("==?", "!=?"):
            eq_bits = []
            for i in range(w):
                if rv.bits[i] in (CONST_X, CONST_Z):
                    continue
                eq_bits.append(self.builder.emit_xnor2(lv.bits[i], rv.bits[i]))
            eq = self.builder.reduce_and(eq_bits)
            return eq if op == "==?" else self.builder.emit_inv(eq)

        la = lv.bits
        rb = rv.bits
        if both_signed and w > 0:
            # Offset binary flips MSB so unsigned comparator yields exact signed comparison
            la = (self.builder.emit_inv(la[0]),) + la[1:]
            rb = (self.builder.emit_inv(rb[0]),) + rb[1:]

        if op in ("<", ">="):
            _, cout = self._ripple_add(la, tuple(self.builder.emit_inv(b) for b in rb), CONST_1)
            return self.builder.emit_inv(cout) if op == "<" else cout
        if op in (">", "<="):
            _, cout = self._ripple_add(rb, tuple(self.builder.emit_inv(b) for b in la), CONST_1)
            return self.builder.emit_inv(cout) if op == ">" else cout
        raise SynthesisError(f"Unsupported comparator '{op}'.", code="SYNTH-104")

    # ------------------------------------------------------------------
    # Procedural SSA Lowering (`always_comb`, `always @(*)`, `always_latch`)
    # ------------------------------------------------------------------

    def _case_match_bit(
        self,
        kind: str,
        sel: ExprVec,
        pat: ExprVec,
    ) -> int:
        w = max(sel.width, pat.width)
        both_signed = sel.is_signed and pat.is_signed
        sv = self._fit_vec(sel, w, is_signed=both_signed)
        pv = self._fit_vec(pat, w, is_signed=both_signed)
        eq_bits: list[int] = []
        for i in range(w):
            sb, pb = sv.bits[i], pv.bits[i]
            if kind == "casex" and (pb in (CONST_X, CONST_Z) or sb in (CONST_X, CONST_Z)):
                continue
            if kind == "casez" and (pb == CONST_Z or sb == CONST_Z):
                continue
            eq_bits.append(self.builder.emit_xnor2(sb, pb))
        return self.builder.reduce_and(eq_bits)

    def _lower_stmt(
        self,
        stmt: Any,
        frame: dict[tuple[str, int | None], tuple[int, int]],
    ) -> None:
        if stmt is None or isinstance(stmt, NullStmt):
            return
        if isinstance(stmt, BlockStmt):
            for s in stmt.stmts:
                self._lower_stmt(s, frame)
            return
        if isinstance(stmt, AssignStmt):
            keys = self._resolve_lvalue_keys(stmt.lhs)
            if not keys:
                return
            rhs_vec = self.lower_expr(stmt.rhs, ctx_width=len(keys), frame=frame)
            rhs_fit = self._fit_vec(rhs_vec, len(keys))
            for idx, key in enumerate(keys):
                frame[key] = (CONST_1, rhs_fit.bits[idx])
            return
        if isinstance(stmt, IfStmt):
            cond_v = self.lower_expr(stmt.cond, frame=frame)
            cond_b = self.builder.reduce_or(cond_v.bits) if cond_v.width > 1 else cond_v.bits[0]
            then_frame = dict(frame)
            else_frame = dict(frame)
            self._lower_stmt(stmt.then_branch, then_frame)
            if stmt.else_branch is not None:
                self._lower_stmt(stmt.else_branch, else_frame)
            all_keys = set(then_frame.keys()) | set(else_frame.keys())
            for k in all_keys:
                tw, tv = then_frame.get(k, (CONST_0, CONST_X))
                ew, ev = else_frame.get(k, (CONST_0, CONST_X))
                frame[k] = (
                    self.builder.emit_mux2(cond_b, ew, tw),
                    self.builder.emit_mux2(cond_b, ev, tv),
                )
            return
        if isinstance(stmt, CaseStmt):
            sel_vec = self.lower_expr(stmt.expr, frame=frame)
            items = [it for it in stmt.items if not it.is_default]
            default_item = next((it for it in stmt.items if it.is_default), None)

            def apply_case_tail(idx: int, cur_frame: dict[tuple[str, int | None], tuple[int, int]]) -> None:
                if idx >= len(items):
                    if default_item is not None:
                        self._lower_stmt(default_item.body, cur_frame)
                    return
                citem = items[idx]
                matches = [
                    self._case_match_bit(stmt.kind, sel_vec, self.lower_expr(pat, ctx_width=sel_vec.width, frame=cur_frame))
                    for pat in citem.patterns
                ]
                cond_b = self.builder.reduce_or(matches)
                t_frame = dict(cur_frame)
                e_frame = dict(cur_frame)
                self._lower_stmt(citem.body, t_frame)
                apply_case_tail(idx + 1, e_frame)
                for k in set(t_frame.keys()) | set(e_frame.keys()):
                    tw, tv = t_frame.get(k, (CONST_0, CONST_X))
                    ew, ev = e_frame.get(k, (CONST_0, CONST_X))
                    cur_frame[k] = (
                        self.builder.emit_mux2(cond_b, ew, tw),
                        self.builder.emit_mux2(cond_b, ev, tv),
                    )

            apply_case_tail(0, frame)
            return
        if isinstance(stmt, ForStmt):
            if stmt.init is None or not isinstance(stmt.init.lhs, IdentExpr):
                raise SynthesisError(
                    "Procedural for-loop requires scalar loop index initializer.",
                    code="SYNTH-106",
                    span=stmt.span,
                )
            var_name = stmt.init.lhs.name
            saved = self.const_env.get(var_name)
            try:
                init_val = eval_const_expr(stmt.init.rhs, self.const_env)
                self.const_env[var_name] = init_val
                iters = 0
                while eval_const_expr(stmt.cond, self.const_env).as_bool():
                    iters += 1
                    if iters > _MAX_COMB_LOOP_ITERS:
                        raise SynthesisError(
                            f"Combinational for-loop exceeded {_MAX_COMB_LOOP_ITERS} iterations.",
                            code="SYNTH-106",
                            span=stmt.span,
                        )
                    self._lower_stmt(stmt.body, frame)
                    if stmt.step is not None and isinstance(stmt.step.lhs, IdentExpr):
                        self.const_env[stmt.step.lhs.name] = eval_const_expr(
                            stmt.step.rhs, self.const_env
                        )
            finally:
                if saved is None:
                    self.const_env.pop(var_name, None)
                else:
                    self.const_env[var_name] = saved
            return

        raise SynthesisError(
            f"Unsupported combinational statement '{type(stmt).__name__}' in '{self.mod.name}'.",
            code="SYNTH-104",
            span=getattr(stmt, "span", None),
        )

    # ------------------------------------------------------------------
    # Module Lowering Driver
    # ------------------------------------------------------------------

    @staticmethod
    def is_combinational_always(blk: AlwaysBlock) -> bool:
        if blk.kind in ("always_comb", "always_latch"):
            return True
        if blk.is_star:
            return True
        if blk.sensitivity and all(si.edge is None for si in blk.sensitivity):
            return True
        return False

    def lower(self) -> CombinationalSynthesisResult:
        # Topologically order continuous assigns so out-of-order assign chains wire accurately
        assigns = list(self.art.assigns)
        if len(assigns) > 1:
            writers: dict[str, list[int]] = {}
            lhs_names_per_assign: list[set[str]] = []
            for a_idx, ca in enumerate(assigns):
                lnames = {k[0] for k in self._resolve_lvalue_keys(ca.lhs)}
                lhs_names_per_assign.append(lnames)
                for n in lnames:
                    writers.setdefault(n, []).append(a_idx)

            def _expr_idents(e: Any, acc: set[str]) -> None:
                if e is None or isinstance(e, LiteralExpr):
                    return
                if isinstance(e, IdentExpr):
                    acc.add(e.name)
                elif isinstance(e, (IndexExpr, SliceExpr)):
                    if isinstance(e.target, IdentExpr):
                        acc.add(e.target.name)
                elif isinstance(e, (ConcatExpr, RepeatExpr)):
                    for p in e.parts:
                        _expr_idents(p, acc)
                elif isinstance(e, UnaryExpr):
                    _expr_idents(e.operand, acc)
                elif isinstance(e, BinaryExpr):
                    _expr_idents(e.left, acc)
                    _expr_idents(e.right, acc)
                elif isinstance(e, TernaryExpr):
                    _expr_idents(e.cond, acc)
                    _expr_idents(e.true_expr, acc)
                    _expr_idents(e.false_expr, acc)

            ordered_assigns: list[ContinuousAssign] = []
            visited_a: set[int] = set()
            visiting_a: set[int] = set()

            def visit_assign(idx: int) -> None:
                if idx in visited_a or idx in visiting_a:
                    return
                visiting_a.add(idx)
                rhs_names: set[str] = set()
                _expr_idents(assigns[idx].rhs, rhs_names)
                for rname in rhs_names:
                    for w_idx in writers.get(rname, ()):
                        if w_idx != idx:
                            visit_assign(w_idx)
                visiting_a.remove(idx)
                visited_a.add(idx)
                ordered_assigns.append(assigns[idx])

            for i in range(len(assigns)):
                visit_assign(i)
            assigns = ordered_assigns

        for ca in assigns:
            keys = self._resolve_lvalue_keys(ca.lhs)
            if not keys:
                continue
            rhs_vec = self.lower_expr(ca.rhs, ctx_width=len(keys))
            rhs_fit = self._fit_vec(rhs_vec, len(keys))
            for idx, key in enumerate(keys):
                bit_id = rhs_fit.bits[idx]
                self._signal_bits[key] = bit_id
                self.builder.bind_output(key[0], key[1], bit_id)

        # Lower combinational and latch always blocks
        for blk in self.art.always_blocks:
            if not self.is_combinational_always(blk):
                continue
            frame: dict[tuple[str, int | None], tuple[int, int]] = {}
            self._lower_stmt(blk.body, frame)
            explicit_latch = blk.kind == "always_latch"

            # Emit per-signal latch warning once per signal base name rather than per bit spam
            warned_signals: set[str] = set()
            for key, (w_cond, val_bit) in sorted(frame.items(), key=lambda x: (x[0][0], -1 if x[0][1] is None else x[0][1])):
                if w_cond == CONST_1:
                    out_bit = val_bit
                elif w_cond == CONST_0:
                    continue
                else:
                    out_bit = self.builder.emit_dlat(w_cond, val_bit, key, span=blk.span)
                    if key[0] not in warned_signals:
                        warned_signals.add(key[0])
                        info = InferredLatchInfo(
                            module_name=self.mod.name,
                            signal=key[0],
                            explicit_latch=explicit_latch,
                            span=blk.span,
                        )
                        self.inferred_latches.append(info)
                        self.diagnostics.append(info.format_diagnostic())
                self._signal_bits[key] = out_bit
                self.builder.bind_output(key[0], key[1], out_bit)

        # Preserve any non-gate behavioral module's pre-existing structural child instances
        # while omitting primitive gate instances only if replaced (here preserve all non-conflicting ones)
        preserved = dict(self.mod.instances)
        new_mod, g_cnt, l_cnt, _d_cnt = self.builder.to_module_def(
            self.mod,
            preserve_instances=preserved,
            inferred_latches=self.inferred_latches,
        )
        return CombinationalSynthesisResult(
            module_def=new_mod,
            gate_count=g_cnt,
            latch_count=l_cnt,
            inferred_latches=tuple(self.inferred_latches),
            diagnostics=list(self.diagnostics),
        )


@dataclass(slots=True)
class _AsyncControlBranch:
    signal: str
    active_high: bool
    stmt: Any


@dataclass(slots=True)
class _ExtractedSeqBlock:
    block: AlwaysBlock
    clock_signal: str
    clock_edge: str
    async_branches: list[_AsyncControlBranch]
    sync_body: Any
    target_keys: list[tuple[str, int | None]]


class RtlSynthesizer(CombinationalLowerer):
    """Unified Phase 18 + Phase 19 combinational and sequential RTL synthesizer."""

    def __init__(
        self,
        module_def: ModuleDef,
        artifact: UnrolledModuleArtifact,
    ) -> None:
        super().__init__(module_def, artifact)
        self.registers: list[SequentialRegisterInfo] = []

    @staticmethod
    def _unwrap_single_block(stmt: Any) -> Any:
        while isinstance(stmt, BlockStmt) and len(stmt.stmts) == 1:
            stmt = stmt.stmts[0]
        return stmt

    @staticmethod
    def _extract_async_cond(
        cond: Any,
        edge_map: Mapping[str, str],
    ) -> tuple[str, bool] | None:
        """Match ``sig``, ``!sig``, ``~sig``, ``sig == 0/1``, ``sig != 0`` against edge sensitivity."""
        if isinstance(cond, IdentExpr) and cond.name in edge_map:
            return cond.name, True
        if isinstance(cond, UnaryExpr) and cond.op in ("!", "~") and isinstance(cond.operand, IdentExpr):
            if cond.operand.name in edge_map:
                return cond.operand.name, False
        if isinstance(cond, BinaryExpr) and cond.op in ("==", "===", "!=", "!=="):
            id_node: IdentExpr | None = None
            lit_node: LiteralExpr | None = None
            if isinstance(cond.left, IdentExpr) and isinstance(cond.right, LiteralExpr):
                id_node, lit_node = cond.left, cond.right
            elif isinstance(cond.right, IdentExpr) and isinstance(cond.left, LiteralExpr):
                id_node, lit_node = cond.right, cond.left
            if id_node is not None and lit_node is not None and id_node.name in edge_map:
                bits = parse_verilog_literal_bits(lit_node.raw, span=lit_node.span)
                val = 1 if any(b == "1" for b in bits) else 0
                is_eq = cond.op in ("==", "===")
                active_high = (val == 1) if is_eq else (val == 0)
                return id_node.name, active_high
        return None

    def _collect_nba_keys(self, stmt: Any, out: dict[tuple[str, int | None], None]) -> None:
        if stmt is None or isinstance(stmt, NullStmt):
            return
        if isinstance(stmt, BlockStmt):
            for s in stmt.stmts:
                self._collect_nba_keys(s, out)
        elif isinstance(stmt, AssignStmt):
            if not stmt.blocking:
                for k in self._resolve_lvalue_keys(stmt.lhs):
                    out.setdefault(k, None)
        elif isinstance(stmt, IfStmt):
            self._collect_nba_keys(stmt.then_branch, out)
            if stmt.else_branch is not None:
                self._collect_nba_keys(stmt.else_branch, out)
        elif isinstance(stmt, CaseStmt):
            for it in stmt.items:
                self._collect_nba_keys(it.body, out)
        elif isinstance(stmt, ForStmt):
            # Evaluate loop bounds statically to collect all indexed slice targets (e.g. shift_reg[i])
            if stmt.init is not None and isinstance(stmt.init.lhs, IdentExpr):
                vname = stmt.init.lhs.name
                saved = self.const_env.get(vname)
                try:
                    self.const_env[vname] = eval_const_expr(stmt.init.rhs, self.const_env)
                    iters = 0
                    while eval_const_expr(stmt.cond, self.const_env).as_bool():
                        iters += 1
                        if iters > _MAX_COMB_LOOP_ITERS:
                            break
                        self._collect_nba_keys(stmt.body, out)
                        if stmt.step is not None and isinstance(stmt.step.lhs, IdentExpr):
                            self.const_env[vname] = eval_const_expr(stmt.step.rhs, self.const_env)
                finally:
                    if saved is None:
                        self.const_env.pop(vname, None)
                    else:
                        self.const_env[vname] = saved
            else:
                self._collect_nba_keys(stmt.body, out)

    def _extract_sequential_block(self, blk: AlwaysBlock) -> _ExtractedSeqBlock:
        edge_map: dict[str, str] = {}
        for si in blk.sensitivity:
            if si.edge in ("posedge", "negedge") and isinstance(si.expr, IdentExpr):
                edge_map[si.expr.name] = si.edge
        if not edge_map:
            raise SynthesisError(
                f"Sequential always block in '{self.mod.name}' lacks clock sensitivity.",
                code="SYNTH-201",
                span=blk.span,
            )

        async_branches: list[_AsyncControlBranch] = []
        used_async: set[str] = set()
        curr = self._unwrap_single_block(blk.body)
        while isinstance(curr, IfStmt):
            matched = self._extract_async_cond(curr.cond, edge_map)
            if matched is None:
                break
            sig_name, active_high = matched
            used_async.add(sig_name)
            async_branches.append(
                _AsyncControlBranch(signal=sig_name, active_high=active_high, stmt=curr.then_branch)
            )
            curr = self._unwrap_single_block(curr.else_branch) if curr.else_branch is not None else None

        clocks = [(sig, edge) for sig, edge in edge_map.items() if sig not in used_async]
        if len(clocks) != 1:
            raise SynthesisError(
                f"Expected single clock signal after async control extraction in '{self.mod.name}', got {clocks}.",
                code="SYNTH-201",
                span=blk.span,
            )
        clk_sig, clk_edge = clocks[0]
        target_dict: dict[tuple[str, int | None], None] = {}
        self._collect_nba_keys(blk.body, target_dict)
        return _ExtractedSeqBlock(
            block=blk,
            clock_signal=clk_sig,
            clock_edge=clk_edge,
            async_branches=async_branches,
            sync_body=curr,
            target_keys=list(target_dict.keys()),
        )

    def _lower_seq_stmt(
        self,
        stmt: Any,
        temp_frame: dict[tuple[str, int | None], tuple[int, int]],
        nba_frame: dict[tuple[str, int | None], tuple[int, int]],
    ) -> None:
        if stmt is None or isinstance(stmt, NullStmt):
            return
        if isinstance(stmt, BlockStmt):
            for s in stmt.stmts:
                self._lower_seq_stmt(s, temp_frame, nba_frame)
            return
        if isinstance(stmt, AssignStmt):
            keys = self._resolve_lvalue_keys(stmt.lhs)
            if not keys:
                return
            rhs_vec = self.lower_expr(stmt.rhs, ctx_width=len(keys), frame=temp_frame)
            rhs_fit = self._fit_vec(rhs_vec, len(keys))
            target = temp_frame if stmt.blocking else nba_frame
            for idx, key in enumerate(keys):
                target[key] = (CONST_1, rhs_fit.bits[idx])
            return
        if isinstance(stmt, IfStmt):
            cond_v = self.lower_expr(stmt.cond, frame=temp_frame)
            cond_b = self.builder.reduce_or(cond_v.bits) if cond_v.width > 1 else cond_v.bits[0]
            t_temp, t_nba = dict(temp_frame), dict(nba_frame)
            e_temp, e_nba = dict(temp_frame), dict(nba_frame)
            self._lower_seq_stmt(stmt.then_branch, t_temp, t_nba)
            if stmt.else_branch is not None:
                self._lower_seq_stmt(stmt.else_branch, e_temp, e_nba)
            for frm_dst, frm_t, frm_e in ((temp_frame, t_temp, e_temp), (nba_frame, t_nba, e_nba)):
                for k in set(frm_t.keys()) | set(frm_e.keys()):
                    tw, tv = frm_t.get(k, (CONST_0, CONST_X))
                    ew, ev = frm_e.get(k, (CONST_0, CONST_X))
                    frm_dst[k] = (
                        self.builder.emit_mux2(cond_b, ew, tw),
                        self.builder.emit_mux2(cond_b, ev, tv),
                    )
            return
        if isinstance(stmt, CaseStmt):
            sel_vec = self.lower_expr(stmt.expr, frame=temp_frame)
            items = [it for it in stmt.items if not it.is_default]
            default_item = next((it for it in stmt.items if it.is_default), None)

            def apply_seq_case_tail(
                idx: int,
                c_temp: dict[tuple[str, int | None], tuple[int, int]],
                c_nba: dict[tuple[str, int | None], tuple[int, int]],
            ) -> None:
                if idx >= len(items):
                    if default_item is not None:
                        self._lower_seq_stmt(default_item.body, c_temp, c_nba)
                    return
                citem = items[idx]
                matches = [
                    self._case_match_bit(
                        stmt.kind, sel_vec, self.lower_expr(pat, ctx_width=sel_vec.width, frame=c_temp)
                    )
                    for pat in citem.patterns
                ]
                cond_b = self.builder.reduce_or(matches)
                tt, tn = dict(c_temp), dict(c_nba)
                et, en = dict(c_temp), dict(c_nba)
                self._lower_seq_stmt(citem.body, tt, tn)
                apply_seq_case_tail(idx + 1, et, en)
                for frm_dst, frm_t, frm_e in ((c_temp, tt, et), (c_nba, tn, en)):
                    for k in set(frm_t.keys()) | set(frm_e.keys()):
                        tw, tv = frm_t.get(k, (CONST_0, CONST_X))
                        ew, ev = frm_e.get(k, (CONST_0, CONST_X))
                        frm_dst[k] = (
                            self.builder.emit_mux2(cond_b, ew, tw),
                            self.builder.emit_mux2(cond_b, ev, tv),
                        )

            apply_seq_case_tail(0, temp_frame, nba_frame)
            return
        if isinstance(stmt, ForStmt):
            if stmt.init is None or not isinstance(stmt.init.lhs, IdentExpr):
                raise SynthesisError(
                    "Sequential for-loop requires scalar loop index initializer.",
                    code="SYNTH-106",
                    span=stmt.span,
                )
            vname = stmt.init.lhs.name
            saved = self.const_env.get(vname)
            try:
                self.const_env[vname] = eval_const_expr(stmt.init.rhs, self.const_env)
                iters = 0
                while eval_const_expr(stmt.cond, self.const_env).as_bool():
                    iters += 1
                    if iters > _MAX_COMB_LOOP_ITERS:
                        raise SynthesisError(
                            f"Sequential for-loop exceeded {_MAX_COMB_LOOP_ITERS} iterations.",
                            code="SYNTH-106",
                            span=stmt.span,
                        )
                    self._lower_seq_stmt(stmt.body, temp_frame, nba_frame)
                    if stmt.step is not None and isinstance(stmt.step.lhs, IdentExpr):
                        self.const_env[stmt.step.lhs.name] = eval_const_expr(
                            stmt.step.rhs, self.const_env
                        )
            finally:
                if saved is None:
                    self.const_env.pop(vname, None)
                else:
                    self.const_env[vname] = saved
            return

        raise SynthesisError(
            f"Unsupported sequential statement '{type(stmt).__name__}' in '{self.mod.name}'.",
            code="SYNTH-202",
            span=getattr(stmt, "span", None),
        )

    def _collect_expr_idents(self, e: Any, acc: set[str]) -> None:
        if e is None or isinstance(e, LiteralExpr):
            return
        if isinstance(e, IdentExpr):
            acc.add(e.name)
        elif isinstance(e, (IndexExpr, SliceExpr)):
            if isinstance(e.target, IdentExpr):
                acc.add(e.target.name)
            if isinstance(e, IndexExpr):
                self._collect_expr_idents(e.index, acc)
        elif isinstance(e, (ConcatExpr, RepeatExpr)):
            for p in e.parts:
                self._collect_expr_idents(p, acc)
        elif isinstance(e, UnaryExpr):
            self._collect_expr_idents(e.operand, acc)
        elif isinstance(e, BinaryExpr):
            self._collect_expr_idents(e.left, acc)
            self._collect_expr_idents(e.right, acc)
        elif isinstance(e, TernaryExpr):
            self._collect_expr_idents(e.cond, acc)
            self._collect_expr_idents(e.true_expr, acc)
            self._collect_expr_idents(e.false_expr, acc)
        elif isinstance(e, CallExpr):
            for a in e.args:
                self._collect_expr_idents(a, acc)

    def _collect_stmt_rw_names(self, stmt: Any, writes: set[str], reads: set[str]) -> None:
        if stmt is None or isinstance(stmt, NullStmt):
            return
        if isinstance(stmt, BlockStmt):
            for s in stmt.stmts:
                self._collect_stmt_rw_names(s, writes, reads)
        elif isinstance(stmt, AssignStmt):
            for k in self._resolve_lvalue_keys(stmt.lhs):
                writes.add(k[0])
            self._collect_expr_idents(stmt.rhs, reads)
        elif isinstance(stmt, IfStmt):
            self._collect_expr_idents(stmt.cond, reads)
            self._collect_stmt_rw_names(stmt.then_branch, writes, reads)
            if stmt.else_branch is not None:
                self._collect_stmt_rw_names(stmt.else_branch, writes, reads)
        elif isinstance(stmt, CaseStmt):
            self._collect_expr_idents(stmt.expr, reads)
            for it in stmt.items:
                for p in it.patterns:
                    self._collect_expr_idents(p, reads)
                self._collect_stmt_rw_names(it.body, writes, reads)
        elif isinstance(stmt, ForStmt):
            if stmt.init is not None:
                self._collect_expr_idents(stmt.init.rhs, reads)
            self._collect_expr_idents(stmt.cond, reads)
            self._collect_stmt_rw_names(stmt.body, writes, reads)

    def lower_all(self) -> RtlSynthesisResult:
        """Lower sequential DFF blocks, continuous assigns, and combinational/latch blocks."""
        # 1) Extract sequential always_ff blocks & allocate Q outputs up front
        seq_blocks: list[_ExtractedSeqBlock] = []
        reg_q_nodes: dict[tuple[str, int | None], int] = {}
        comb_always: list[AlwaysBlock] = []

        for blk in self.art.always_blocks:
            if self.is_combinational_always(blk):
                comb_always.append(blk)
            else:
                seq_spec = self._extract_sequential_block(blk)
                seq_blocks.append(seq_spec)
                for key in seq_spec.target_keys:
                    if key not in reg_q_nodes:
                        qnid = self.builder.allocate_dff(key, span=blk.span)
                        reg_q_nodes[key] = qnid
                        self._signal_bits[key] = qnid

        # 2) Topologically order combinational units (assign + always_comb/always @(*))
        #    so assign->always_comb and always_comb->assign both see fresh drivers.
        comb_units: list[tuple[str, Any, set[str], set[str]]] = []
        for ca in self.art.assigns:
            wset = {k[0] for k in self._resolve_lvalue_keys(ca.lhs)}
            rset: set[str] = set()
            self._collect_expr_idents(ca.rhs, rset)
            comb_units.append(("assign", ca, wset, rset))
        for cblk in comb_always:
            wset, rset = set(), set()
            self._collect_stmt_rw_names(cblk.body, wset, rset)
            comb_units.append(("always", cblk, wset, rset))

        unit_writers: dict[str, list[int]] = {}
        for uid, (_, _, wset, _) in enumerate(comb_units):
            for wname in wset:
                unit_writers.setdefault(wname, []).append(uid)

        ordered_units: list[tuple[str, Any]] = []
        visited_u: set[int] = set()
        visiting_u: set[int] = set()

        def visit_unit(uid: int) -> None:
            if uid in visited_u or uid in visiting_u:
                return
            visiting_u.add(uid)
            _, payload, _, rset = comb_units[uid]
            for rname in rset:
                if rname in {k[0] for k in reg_q_nodes}:
                    # Reading registered Q closes feedback edge naturally without cycle
                    pass
                for wid in unit_writers.get(rname, ()):
                    if wid != uid:
                        visit_unit(wid)
            visiting_u.remove(uid)
            visited_u.add(uid)
            ordered_units.append((comb_units[uid][0], payload))

        for uid in range(len(comb_units)):
            visit_unit(uid)

        for kind, unit in ordered_units:
            if kind == "assign":
                ca = unit
                keys = self._resolve_lvalue_keys(ca.lhs)
                if not keys:
                    continue
                rhs_vec = self.lower_expr(ca.rhs, ctx_width=len(keys))
                rhs_fit = self._fit_vec(rhs_vec, len(keys))
                for idx, key in enumerate(keys):
                    bit_id = rhs_fit.bits[idx]
                    self._signal_bits[key] = bit_id
                    self.builder.bind_output(key[0], key[1], bit_id)
            else:
                blk = unit
                frame: dict[tuple[str, int | None], tuple[int, int]] = {}
                self._lower_stmt(blk.body, frame)
                explicit_latch = blk.kind == "always_latch"
                warned_signals: set[str] = set()
                for key, (w_cond, val_bit) in sorted(
                    frame.items(), key=lambda x: (x[0][0], -1 if x[0][1] is None else x[0][1])
                ):
                    if w_cond == CONST_1:
                        out_bit = val_bit
                    elif w_cond == CONST_0:
                        continue
                    else:
                        out_bit = self.builder.emit_dlat(w_cond, val_bit, key, span=blk.span)
                        if key[0] not in warned_signals:
                            warned_signals.add(key[0])
                            info = InferredLatchInfo(
                                module_name=self.mod.name,
                                signal=key[0],
                                explicit_latch=explicit_latch,
                                span=blk.span,
                            )
                            self.inferred_latches.append(info)
                            self.diagnostics.append(info.format_diagnostic())
                    self._signal_bits[key] = out_bit
                    self.builder.bind_output(key[0], key[1], out_bit)

        # 3) Lower sequential always_ff blocks now that combinational next-state logic is ready
        for spec in seq_blocks:
            clk_node = self._get_net_vec(spec.clock_signal, span=spec.block.span).bits[0]

            # Lower peeled async branches -> per-bit reset/set active-low signal + value
            bit_async_reset: dict[tuple[str, int | None], tuple[str, int]] = {}
            bit_async_set: dict[tuple[str, int | None], tuple[str, int]] = {}
            for abr in spec.async_branches:
                raw_ctrl = self._get_net_vec(abr.signal, span=spec.block.span).bits[0]
                act_low = raw_ctrl if not abr.active_high else self.builder.emit_inv(raw_ctrl)
                a_temp: dict[tuple[str, int | None], tuple[int, int]] = {}
                a_nba: dict[tuple[str, int | None], tuple[int, int]] = {}
                self._lower_seq_stmt(abr.stmt, a_temp, a_nba)
                for k, (wc, vb) in a_nba.items():
                    if wc == CONST_0:
                        continue
                    if vb == CONST_0:
                        bit_async_reset.setdefault(k, (abr.signal, act_low))
                    elif vb == CONST_1:
                        bit_async_set.setdefault(k, (abr.signal, act_low))

            # Lower synchronous body
            s_temp: dict[tuple[str, int | None], tuple[int, int]] = {}
            s_nba: dict[tuple[str, int | None], tuple[int, int]] = {}
            if spec.sync_body is not None:
                self._lower_seq_stmt(spec.sync_body, s_temp, s_nba)

            # Group register info by base signal name for reporting
            per_sig_meta: dict[str, dict[str, Any]] = {}
            prefix = "Negedge" if spec.clock_edge == "negedge" else "Posedge"

            for key in spec.target_keys:
                q_nid = reg_q_nodes[key]
                w_cond, val_bit = s_nba.get(key, (CONST_0, q_nid))
                if w_cond == CONST_1:
                    d_node = val_bit
                elif w_cond == CONST_0:
                    d_node = q_nid
                else:
                    d_node = self.builder.emit_mux2(w_cond, q_nid, val_bit)

                rst_entry = bit_async_reset.get(key)
                set_entry = bit_async_set.get(key)
                rn_node = rst_entry[1] if rst_entry is not None else None
                sn_node = set_entry[1] if set_entry is not None else None

                if rn_node is not None and sn_node is not None:
                    ctype = f"{prefix}DffSetReset"
                elif rn_node is not None:
                    ctype = f"{prefix}DffReset"
                elif sn_node is not None:
                    ctype = f"{prefix}DffSet"
                else:
                    ctype = f"{prefix}Dff"

                self.builder.finalize_dff(
                    q_nid,
                    cell_type=ctype,
                    clock_node=clk_node,
                    data_node=d_node,
                    clock_edge=spec.clock_edge,
                    rn_node=rn_node,
                    sn_node=sn_node,
                    extra_attrs={
                        "clock_edge": spec.clock_edge,
                        "async_priority": "reset_over_set"
                        if (rn_node is not None and sn_node is not None)
                        else None,
                    },
                )
                # Bind Q onto net/port if registered net is an output port or net observed by testbench
                if key[0] in self.mod.ports and self.mod.ports[key[0]].direction == PinDirection.OUTPUT:
                    self.builder.bind_output(key[0], key[1], q_nid)

                smeta = per_sig_meta.setdefault(
                    key[0],
                    {"width": 0, "prims": [], "rst": None, "set": None},
                )
                smeta["width"] += 1
                if ctype not in smeta["prims"]:
                    smeta["prims"].append(ctype)
                if rst_entry is not None:
                    smeta["rst"] = rst_entry[0]
                if set_entry is not None:
                    smeta["set"] = set_entry[0]

            for sig_name, smeta in per_sig_meta.items():
                self.registers.append(
                    SequentialRegisterInfo(
                        module_name=self.mod.name,
                        signal=sig_name,
                        width=smeta["width"],
                        clock_signal=spec.clock_signal,
                        clock_edge=spec.clock_edge,
                        async_reset=smeta["rst"],
                        async_set=smeta["set"],
                        primitive_types=tuple(smeta["prims"]),
                    )
                )

        preserved = dict(self.mod.instances)
        new_mod, g_cnt, l_cnt, d_cnt = self.builder.to_module_def(
            self.mod,
            preserve_instances=preserved,
            inferred_latches=self.inferred_latches,
            registers=self.registers,
        )
        return RtlSynthesisResult(
            module_def=new_mod,
            gate_count=g_cnt,
            latch_count=l_cnt,
            dff_count=d_cnt,
            inferred_latches=tuple(self.inferred_latches),
            registers=tuple(self.registers),
            diagnostics=list(self.diagnostics),
        )


def synthesize_rtl_module(
    module_def: ModuleDef,
    artifact: UnrolledModuleArtifact,
) -> RtlSynthesisResult:
    """Lower combinational and sequential RTL in one module into generic cells."""
    return RtlSynthesizer(module_def, artifact).lower_all()


def synthesize_rtl_design(
    elab_result: ElaborationResult,
) -> tuple[DesignIR, dict[str, RtlSynthesisResult]]:
    """Lower all behavioral ``RTL``/``MIXED`` modules (comb + sequential) in ``elab_result``."""
    ir = elab_result.design_ir
    synth_results: dict[str, RtlSynthesisResult] = {}
    new_modules: dict[str, ModuleDef] = {}

    for mname, mod in ir.modules.items():
        art = elab_result.unrolled_modules.get(mname)
        if mod.is_blackbox or art is None or (not art.assigns and not art.always_blocks):
            new_modules[mname] = mod
            continue
        res = synthesize_rtl_module(mod, art)
        new_modules[mname] = res.module_def
        synth_results[mname] = res

    out_ir = DesignIR(
        top_module=ir.top_module,
        modules=new_modules,
        design_libraries=list(ir.design_libraries),
        timescale=ir.timescale,
        attributes={**ir.attributes, "rtl_synthesized": True},
    )
    return out_ir, synth_results


def synthesize_combinational_module(
    module_def: ModuleDef,
    artifact: UnrolledModuleArtifact,
) -> CombinationalSynthesisResult:
    """Lower combinational RTL / latches in one elaborated module into generic cells."""
    return CombinationalLowerer(module_def, artifact).lower()


def synthesize_combinational_design(
    elab_result: ElaborationResult,
) -> tuple[DesignIR, dict[str, CombinationalSynthesisResult]]:
    """Lower all combinational ``RTL``/``MIXED`` modules in ``elab_result``."""
    ir = elab_result.design_ir
    synth_results: dict[str, CombinationalSynthesisResult] = {}
    new_modules: dict[str, ModuleDef] = {}

    for mname, mod in ir.modules.items():
        art = elab_result.unrolled_modules.get(mname)
        if mod.is_blackbox or art is None or (not art.assigns and not art.always_blocks):
            new_modules[mname] = mod
            continue
        has_comb_always = any(
            CombinationalLowerer.is_combinational_always(b) for b in art.always_blocks
        )
        if not art.assigns and not has_comb_always:
            new_modules[mname] = mod
            continue
        res = synthesize_combinational_module(mod, art)
        has_seq = any(not CombinationalLowerer.is_combinational_always(b) for b in art.always_blocks)
        if has_seq:
            res.module_def.abstraction = DesignAbstraction.MIXED
        new_modules[mname] = res.module_def
        synth_results[mname] = res

    out_ir = DesignIR(
        top_module=ir.top_module,
        modules=new_modules,
        design_libraries=list(ir.design_libraries),
        timescale=ir.timescale,
        attributes={**ir.attributes, "combinational_synthesized": True},
    )
    return out_ir, synth_results


# =============================================================================
# Built-in 4-Valued Generic Netlist Evaluator (Truth-Table Verification)
# =============================================================================

_NAME_TO_GATE_TYPE: dict[str, GateType] = {
    "TIE0": GateType.TIE0,
    "TIE1": GateType.TIE1,
    "TIEX": GateType.TIEX,
    "BUF": GateType.BUF,
    "INV": GateType.INV,
    "NOT": GateType.INV,
    "AND": GateType.AND,
    "AND2": GateType.AND,
    "NAND": GateType.NAND,
    "NAND2": GateType.NAND,
    "OR": GateType.OR,
    "OR2": GateType.OR,
    "NOR": GateType.NOR,
    "NOR2": GateType.NOR,
    "XOR": GateType.XOR,
    "XOR2": GateType.XOR,
    "XNOR": GateType.XNOR,
    "XNOR2": GateType.XNOR,
    "MUX2": GateType.MUX,
    "DLAT": GateType.DLAT,
}


def evaluate_generic_module(
    module_def: ModuleDef,
    vectors: Sequence[Mapping[str, int | str]],
    *,
    initial_latch_state: Mapping[str, str] | None = None,
) -> list[dict[str, int]]:
    """Simulate a combinational/latch generic ``ModuleDef`` across input vectors.

    Each input vector maps primary input port names to either integer values or
    4-state bit strings (e.g. ``"10x1"`` MSB-to-LSB). Returns a list of output
    dictionaries mapping primary output port names to integer values (when 0/1).
    """
    latch_state: dict[str, str] = dict(initial_latch_state or {})
    comb_insts: list[Instance] = []
    latch_insts: list[Instance] = []
    for inst in module_def.instances.values():
        if not inst.is_leaf_cell:
            continue
        if inst.cell_or_module.upper() == "DLAT":
            latch_insts.append(inst)
        else:
            comb_insts.append(inst)

    # Topological sort over net bits driven by comb_insts
    driver_of_bit: dict[str, Instance] = {}
    for inst in comb_insts:
        y_refs = inst.connections.get("Y", ())
        for br in y_refs:
            if not br.is_constant and br.net_name is not None:
                driver_of_bit[br.full_name] = inst

    topo_comb: list[Instance] = []
    visited_inst: set[str] = set()

    def visit(inst: Instance) -> None:
        if inst.name in visited_inst:
            return
        visited_inst.add(inst.name)
        for pin, refs in inst.connections.items():
            if pin == "Y":
                continue
            for br in refs:
                if not br.is_constant and br.net_name is not None:
                    drv = driver_of_bit.get(br.full_name)
                    if drv is not None:
                        visit(drv)
        topo_comb.append(inst)

    for inst in comb_insts:
        visit(inst)

    def read_ref(bit_vals: Mapping[str, str], br: BitRef) -> str:
        if br.is_constant:
            return _BIT_CHARS.get(br.const_val or "X", "X")
        return bit_vals.get(br.full_name, "X")

    def eval_inst(inst: Instance, bit_vals: dict[str, str]) -> None:
        cname = inst.cell_or_module.upper()
        gtype = _NAME_TO_GATE_TYPE.get(cname)
        if gtype is None:
            return
        if gtype == GateType.MUX:
            s = read_ref(bit_vals, inst.connections["S"][0])
            d0 = read_ref(bit_vals, inst.connections["D0"][0])
            d1 = read_ref(bit_vals, inst.connections["D1"][0])
            out = _eval_gate_4val(GateType.MUX, [s, d0, d1])
        elif gtype in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            out = _eval_gate_4val(gtype, [])
        else:
            in_pins = [p for p in sorted(inst.connections) if p != "Y"]
            ins = [read_ref(bit_vals, inst.connections[p][0]) for p in in_pins]
            out = _eval_gate_4val(gtype, ins)
        for yref in inst.connections.get("Y", ()):
            if not yref.is_constant:
                bit_vals[yref.full_name] = out

    results: list[dict[str, int]] = []
    for vec in vectors:
        bit_vals: dict[str, str] = {}
        # Initialize supplies
        for nname, net in module_def.nets.items():
            if net.is_supply0 or net.is_supply1:
                ch = "0" if net.is_supply0 else "1"
                if net.bit_range is None:
                    bit_vals[nname] = ch
                else:
                    for b in net.bit_range.indices:
                        bit_vals[f"{nname}[{b}]"] = ch

        # Set primary inputs
        for pname, port in module_def.ports.items():
            if port.direction != PinDirection.INPUT:
                continue
            raw_v = vec.get(pname, 0)
            indices = port.bit_range.indices if port.bit_range is not None else (None,)
            w = len(indices)
            if isinstance(raw_v, str):
                padded = raw_v.rjust(w, "0")[-w:]
                for p_i, b in enumerate(indices):
                    key = f"{pname}[{b}]" if b is not None else pname
                    bit_vals[key] = _BIT_CHARS.get(padded[p_i], "X")
            else:
                iv = int(raw_v)
                for p_i, b in enumerate(indices):
                    shift = w - 1 - p_i
                    key = f"{pname}[{b}]" if b is not None else pname
                    bit_vals[key] = "1" if ((iv >> shift) & 1) else "0"

        # Seed existing latch states onto their Q nets first
        for li in latch_insts:
            qref = li.connections["Q"][0]
            bit_vals[qref.full_name] = latch_state.get(li.name, "0")

        # 2-pass evaluate (allows upstream comb -> latch -> downstream comb in one step)
        for _ in range(2):
            for inst in topo_comb:
                eval_inst(inst, bit_vals)
            for li in latch_insts:
                g = read_ref(bit_vals, li.connections["G"][0])
                d = read_ref(bit_vals, li.connections["D"][0])
                qref = li.connections["Q"][0]
                if g == "1":
                    latch_state[li.name] = d
                elif li.name not in latch_state:
                    latch_state[li.name] = "0"
                bit_vals[qref.full_name] = latch_state[li.name]
            for inst in topo_comb:
                eval_inst(inst, bit_vals)

        # Read primary outputs as integers
        out_row: dict[str, int] = {}
        for pname, port in module_def.ports.items():
            if port.direction != PinDirection.OUTPUT:
                continue
            indices = port.bit_range.indices if port.bit_range is not None else (None,)
            acc = 0
            for b in indices:
                key = f"{pname}[{b}]" if b is not None else pname
                ch = bit_vals.get(key, "0")
                acc = (acc << 1) | (1 if ch == "1" else 0)
            out_row[pname] = acc
        results.append(out_row)
    return results


def simulate_generic_cycles(
    module_def: ModuleDef,
    cycles: Sequence[Mapping[str, Any]],
    *,
    initial_state: Mapping[str, str] | None = None,
) -> list[dict[str, int]]:
    """Simulate a generic combinational+sequential ``ModuleDef`` cycle-by-cycle.

    Each entry in ``cycles`` provides input values for that cycle and triggers a
    clock capture edge unless ``cyc.get("_tick", True)`` is ``False`` (useful
    for verifying immediate asynchronous reset/set before any clock edge).
    """
    dff_state: dict[str, str] = dict(initial_state or {})
    latch_state: dict[str, str] = {}
    comb_insts: list[Instance] = []
    latch_insts: list[Instance] = []
    dff_insts: list[Instance] = []

    for inst in module_def.instances.values():
        if not inst.is_leaf_cell:
            continue
        cu = inst.cell_or_module.upper()
        if cu == "DLAT":
            latch_insts.append(inst)
        elif cu.startswith(("POSEDGEDFF", "NEGEDGEDFF")):
            dff_insts.append(inst)
        else:
            comb_insts.append(inst)

    driver_of_bit: dict[str, Instance] = {}
    for inst in comb_insts:
        for br in inst.connections.get("Y", ()):
            if not br.is_constant and br.net_name is not None:
                driver_of_bit[br.full_name] = inst

    topo_comb: list[Instance] = []
    visited: set[str] = set()

    def visit(inst: Instance) -> None:
        if inst.name in visited:
            return
        visited.add(inst.name)
        for pin, refs in inst.connections.items():
            if pin == "Y":
                continue
            for br in refs:
                if not br.is_constant and br.net_name is not None:
                    drv = driver_of_bit.get(br.full_name)
                    if drv is not None:
                        visit(drv)
        topo_comb.append(inst)

    for inst in comb_insts:
        visit(inst)

    def read_ref(bit_vals: Mapping[str, str], br: BitRef) -> str:
        if br.is_constant:
            return _BIT_CHARS.get(br.const_val or "X", "X")
        return bit_vals.get(br.full_name, "X")

    def eval_comb_inst(inst: Instance, bit_vals: dict[str, str]) -> None:
        gtype = _NAME_TO_GATE_TYPE.get(inst.cell_or_module.upper())
        if gtype is None:
            return
        if gtype == GateType.MUX:
            s = read_ref(bit_vals, inst.connections["S"][0])
            d0 = read_ref(bit_vals, inst.connections["D0"][0])
            d1 = read_ref(bit_vals, inst.connections["D1"][0])
            out = _eval_gate_4val(GateType.MUX, [s, d0, d1])
        elif gtype in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            out = _eval_gate_4val(gtype, [])
        else:
            in_pins = [p for p in sorted(inst.connections) if p != "Y"]
            ins = [read_ref(bit_vals, inst.connections[p][0]) for p in in_pins]
            out = _eval_gate_4val(gtype, ins)
        for yref in inst.connections.get("Y", ()):
            if not yref.is_constant:
                bit_vals[yref.full_name] = out

    def apply_async_controls(bit_vals: dict[str, str]) -> None:
        for di in dff_insts:
            rn_refs = di.connections.get("RN")
            sn_refs = di.connections.get("SN")
            rn_low = rn_refs is not None and read_ref(bit_vals, rn_refs[0]) == "0"
            sn_low = sn_refs is not None and read_ref(bit_vals, sn_refs[0]) == "0"
            if rn_low and sn_low:
                prio = di.attributes.get("async_priority", "reset_over_set")
                dff_state[di.name] = "0" if prio == "reset_over_set" else "1"
            elif rn_low:
                dff_state[di.name] = "0"
            elif sn_low:
                dff_state[di.name] = "1"
            qref = di.connections["Q"][0]
            bit_vals[qref.full_name] = dff_state.get(di.name, "0")

    results: list[dict[str, int]] = []
    for cyc in cycles:
        tick = bool(cyc.get("_tick", True))
        bit_vals: dict[str, str] = {}
        for nname, net in module_def.nets.items():
            if net.is_supply0 or net.is_supply1:
                ch = "0" if net.is_supply0 else "1"
                if net.bit_range is None:
                    bit_vals[nname] = ch
                else:
                    for b in net.bit_range.indices:
                        bit_vals[f"{nname}[{b}]"] = ch

        for pname, port in module_def.ports.items():
            if port.direction != PinDirection.INPUT:
                continue
            raw_v = cyc.get(pname, 0)
            indices = port.bit_range.indices if port.bit_range is not None else (None,)
            w = len(indices)
            if isinstance(raw_v, str):
                padded = raw_v.rjust(w, "0")[-w:]
                for p_i, b in enumerate(indices):
                    key = f"{pname}[{b}]" if b is not None else pname
                    bit_vals[key] = _BIT_CHARS.get(padded[p_i], "X")
            else:
                iv = int(raw_v)
                for p_i, b in enumerate(indices):
                    shift = w - 1 - p_i
                    key = f"{pname}[{b}]" if b is not None else pname
                    bit_vals[key] = "1" if ((iv >> shift) & 1) else "0"

        for di in dff_insts:
            qref = di.connections["Q"][0]
            bit_vals[qref.full_name] = dff_state.get(di.name, "0")
        for li in latch_insts:
            qref = li.connections["Q"][0]
            bit_vals[qref.full_name] = latch_state.get(li.name, "0")

        # 1) Propagate async control cones & evaluate immediate async reset/set
        for inst in topo_comb:
            eval_comb_inst(inst, bit_vals)
        apply_async_controls(bit_vals)
        for inst in topo_comb:
            eval_comb_inst(inst, bit_vals)

        # 2) Clock capture edge (when tick=True and async reset/set inactive)
        if tick and dff_insts:
            next_q: dict[str, str] = {}
            for di in dff_insts:
                rn_refs = di.connections.get("RN")
                sn_refs = di.connections.get("SN")
                rn_low = rn_refs is not None and read_ref(bit_vals, rn_refs[0]) == "0"
                sn_low = sn_refs is not None and read_ref(bit_vals, sn_refs[0]) == "0"
                if rn_low or sn_low:
                    continue
                dval = read_ref(bit_vals, di.connections["D"][0])
                next_q[di.name] = dval
            for dname, nval in next_q.items():
                dff_state[dname] = nval
            for di in dff_insts:
                qref = di.connections["Q"][0]
                bit_vals[qref.full_name] = dff_state.get(di.name, "0")
            for inst in topo_comb:
                eval_comb_inst(inst, bit_vals)

        for li in latch_insts:
            g = read_ref(bit_vals, li.connections["G"][0])
            d = read_ref(bit_vals, li.connections["D"][0])
            qref = li.connections["Q"][0]
            if g == "1":
                latch_state[li.name] = d
            elif li.name not in latch_state:
                latch_state[li.name] = "0"
            bit_vals[qref.full_name] = latch_state[li.name]
        if latch_insts:
            for inst in topo_comb:
                eval_comb_inst(inst, bit_vals)

        out_row: dict[str, int] = {}
        for pname, port in module_def.ports.items():
            if port.direction != PinDirection.OUTPUT:
                continue
            indices = port.bit_range.indices if port.bit_range is not None else (None,)
            acc = 0
            for b in indices:
                key = f"{pname}[{b}]" if b is not None else pname
                ch = bit_vals.get(key, "0")
                acc = (acc << 1) | (1 if ch == "1" else 0)
            out_row[pname] = acc
        results.append(out_row)
    return results


_PLAIN_VERILOG_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _fmt_verilog_id(name: str) -> str:
    if _PLAIN_VERILOG_ID_RE.match(name):
        return name
    return f"\\{name} "


def _fmt_bitref(br: BitRef) -> str:
    if br.is_constant:
        ch = (br.const_val or "X").lower()
        return f"1'b{ch}"
    if br.bit is None:
        return _fmt_verilog_id(br.net_name)
    return f"{_fmt_verilog_id(br.net_name)}[{br.bit}]"


def _fmt_bitref_tuple(refs: Sequence[BitRef]) -> str:
    if not refs:
        return ""
    if len(refs) == 1:
        return _fmt_bitref(refs[0])
    return "{" + ", ".join(_fmt_bitref(r) for r in refs) + "}"


def render_module_verilog(module_def: ModuleDef) -> str:
    """Render an elaborated/synthesized ``ModuleDef`` as structural Verilog ``.vg`` text."""
    lines: list[str] = []
    port_decls: list[str] = []
    for port in module_def.ports.values():
        dir_kw = port.direction.value
        signed_kw = "signed " if port.is_signed else ""
        rng = f"[{port.bit_range.msb}:{port.bit_range.lsb}] " if port.bit_range else ""
        port_decls.append(f"  {dir_kw} {signed_kw}{rng}{_fmt_verilog_id(port.name)}")

    header_ports = "(\n" + ",\n".join(port_decls) + "\n)" if port_decls else "()"
    lines.append(f"module {_fmt_verilog_id(module_def.name)} {header_ports};")

    port_names = set(module_def.ports.keys())
    for net in module_def.nets.values():
        if net.name in port_names:
            continue
        kind = "supply0" if net.is_supply0 else ("supply1" if net.is_supply1 else ("tri" if net.is_tri else "wire"))
        rng = f"[{net.bit_range.msb}:{net.bit_range.lsb}] " if net.bit_range else ""
        lines.append(f"  {kind} {rng}{_fmt_verilog_id(net.name)};")

    if not module_def.is_blackbox:
        for inst in module_def.instances.values():
            conn_parts = [
                f".{_fmt_verilog_id(pin)}({_fmt_bitref_tuple(refs)})"
                for pin, refs in inst.connections.items()
            ]
            lines.append(
                f"  {_fmt_verilog_id(inst.cell_or_module)} {_fmt_verilog_id(inst.name)} "
                f"({', '.join(conn_parts)});"
            )

    lines.append("endmodule")
    return "\n".join(lines)


def render_design_verilog(
    design_ir: DesignIR,
    *,
    banner: str = "// Generated by Agent MAMA Native RTL Synthesizer (yosys-free)",
) -> str:
    """Render all modules in ``design_ir`` bottom-up into a standalone ``.vg`` netlist."""
    blocks: list[str] = [banner]
    if design_ir.timescale:
        blocks.append(f"`timescale {design_ir.timescale}")
    ordered_names = [m for m in design_ir.modules if m != design_ir.top_module]
    if design_ir.top_module in design_ir.modules:
        ordered_names.append(design_ir.top_module)
    for mname in ordered_names:
        blocks.append(render_module_verilog(design_ir.modules[mname]))
    return "\n\n".join(blocks) + "\n"


@dataclass(slots=True)
class RtlSynthesisOptions:
    """Configuration options managed by ``set_rtl_synthesis_options``."""

    output_dir: Path = field(default_factory=lambda: Path("synthesis_outdir"))
    run_tech_map: bool = True
    run_optimize: bool = True
    run_equivalence_check: bool = True
    equivalence_vectors: int = 128
    equivalence_cycles: int = 32
    emit_vg_files: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_dir": str(self.output_dir),
            "run_tech_map": self.run_tech_map,
            "run_optimize": self.run_optimize,
            "run_equivalence_check": self.run_equivalence_check,
            "equivalence_vectors": self.equivalence_vectors,
            "equivalence_cycles": self.equivalence_cycles,
            "emit_vg_files": self.emit_vg_files,
        }


__all__ = [
    "CONST_0",
    "CONST_1",
    "CONST_X",
    "CONST_Z",
    "CombinationalLowerer",
    "CombinationalSynthesisResult",
    "ExprVec",
    "GenericNetlistBuilder",
    "InferredLatchInfo",
    "RtlSynthesisOptions",
    "RtlSynthesisResult",
    "RtlSynthesizer",
    "SequentialRegisterInfo",
    "evaluate_generic_module",
    "render_design_verilog",
    "render_module_verilog",
    "simulate_generic_cycles",
    "synthesize_combinational_design",
    "synthesize_combinational_module",
    "synthesize_rtl_design",
    "synthesize_rtl_module",
]
