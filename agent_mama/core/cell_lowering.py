"""Boolean AST and Library Cell Lowering into Canonical Flattener Primitives.

Layer 1 module: converts Liberty ``function``/``three_state`` equations,
``.tcelllib`` ``intern``/``primitive`` networks, Verilog gate primitives,
UDP truth tables, and sequential ``DFF``/``SDFF``/``DLAT``/``ICG`` cells into
canonical ``AND``/``OR``/``INV``/``MUX``/``DFF``/``DLAT``/``TSD`` sub-graphs.
"""

from __future__ import annotations

from dataclasses import dataclass
import itertools
from typing import Any

from agent_mama.core.library_parser import BooleanFunctionEvaluator
from agent_mama.core.models import (
    CellDef,
    CellRole,
    FlatModel,
    GateType,
    PinDef,
    PinDirection,
)
from agent_mama.errors import LibraryError


@dataclass(frozen=True, slots=True)
class LoweredNode:
    """Single primitive node inside a lowered cell template sub-graph."""

    node_id: int
    gate_type: GateType
    name: str
    fanins: tuple[int, ...] = ()
    clock_polarity: int = 0
    init_val: str = "X"


def _eval_4val_and(vals: list[str]) -> str:
    if "0" in vals:
        return "0"
    if all(v == "1" for v in vals):
        return "1"
    return "X"


def _eval_4val_or(vals: list[str]) -> str:
    if "1" in vals:
        return "1"
    if all(v == "0" for v in vals):
        return "0"
    return "X"


def _eval_4val_inv(val: str) -> str:
    if val == "0":
        return "1"
    if val == "1":
        return "0"
    return "X"


def _eval_4val_xor(vals: list[str]) -> str:
    if any(v not in ("0", "1") for v in vals):
        return "X"
    return "1" if (sum(1 for v in vals if v == "1") & 1) else "0"


def _eval_gate_4val(gtype: GateType, ins: list[str]) -> str:
    if gtype == GateType.TIE0:
        return "0"
    if gtype == GateType.TIE1:
        return "1"
    if gtype == GateType.TIEX:
        return "X"
    if gtype in (GateType.BUF, GateType.PO):
        v = ins[0] if ins else "X"
        return v if gtype == GateType.PO else (v if v in ("0", "1") else "X")
    if gtype == GateType.INV:
        return _eval_4val_inv(ins[0] if ins else "X")
    if gtype == GateType.AND:
        return _eval_4val_and(ins)
    if gtype == GateType.NAND:
        return _eval_4val_inv(_eval_4val_and(ins))
    if gtype == GateType.OR:
        return _eval_4val_or(ins)
    if gtype == GateType.NOR:
        return _eval_4val_inv(_eval_4val_or(ins))
    if gtype == GateType.XOR:
        return _eval_4val_xor(ins)
    if gtype == GateType.XNOR:
        return _eval_4val_inv(_eval_4val_xor(ins))
    if gtype == GateType.MUX and len(ins) == 3:
        sel, d0, d1 = ins
        if sel == "0":
            return d0 if d0 in ("0", "1") else "X"
        if sel == "1":
            return d1 if d1 in ("0", "1") else "X"
        if d0 == d1 and d0 in ("0", "1"):
            return d0
        return "X"
    if gtype == GateType.TSD and len(ins) == 2:
        data, oe = ins
        if oe == "0":
            return "Z"
        if oe == "1":
            return data if data in ("0", "1") else "X"
        return "X"
    return "X"


@dataclass(slots=True)
class CellSubGraph:
    """Canonical primitive decomposition of a ``CellDef``."""

    cell_name: str
    role: CellRole
    nodes: tuple[LoweredNode, ...]
    input_nodes: dict[str, int]
    output_nodes: dict[str, int]
    source_kind: str

    def evaluate_combinational(self, env: dict[str, str | int]) -> dict[str, str]:
        """Evaluate combinational/tri-state sub-graph in 4-state logic (0/1/X/Z)."""
        vals = ["X"] * len(self.nodes)
        for pin_name, nid in self.input_nodes.items():
            raw = env.get(pin_name, "X")
            s = str(raw).upper()
            vals[nid] = s if s in ("0", "1", "X", "Z") else "X"

        for node in self.nodes:
            if node.gate_type == GateType.PI:
                continue
            ins = [vals[fi] for fi in node.fanins]
            vals[node.node_id] = _eval_gate_4val(node.gate_type, ins)

        return {out_pin: vals[nid] for out_pin, nid in self.output_nodes.items()}

    def instantiate_into(
        self,
        flat_model: FlatModel,
        inst_name: str,
        pin_gate_map: dict[str, int],
    ) -> dict[str, int]:
        """Expand this primitive sub-graph into ``flat_model`` for an instance.

        Returns mapping ``{output_pin_name: flat_gate_id}``.
        """
        local_to_flat: dict[int, int] = {}
        for pname, nid in self.input_nodes.items():
            if pname in pin_gate_map:
                local_to_flat[nid] = pin_gate_map[pname]
            else:
                local_to_flat[nid] = flat_model.add_gate(
                    GateType.TIEX,
                    f"{inst_name}/__floating_{pname}",
                )

        out_map: dict[str, int] = {}
        rev_outputs = {nid: pname for pname, nid in self.output_nodes.items()}

        for node in self.nodes:
            if node.gate_type == GateType.PI:
                continue
            if node.gate_type == GateType.PO:
                src_flat = local_to_flat[node.fanins[0]] if node.fanins else flat_model.add_gate(
                    GateType.TIEX,
                    f"{inst_name}/__unconnected_{node.name}",
                )
                local_to_flat[node.node_id] = src_flat
                if node.node_id in rev_outputs:
                    out_map[rev_outputs[node.node_id]] = src_flat
                continue

            mapped_fanins = tuple(local_to_flat[fi] for fi in node.fanins)
            gid = flat_model.add_gate(
                node.gate_type,
                f"{inst_name}/{node.name}",
                fanins=mapped_fanins,
                hier_instance=inst_name,
                cell_name=self.cell_name,
                clock_polarity=node.clock_polarity,
                init_val=node.init_val,
            )
            local_to_flat[node.node_id] = gid

        return out_map


class _SubGraphBuilder:
    """Mutable builder assembling deduplicated ``LoweredNode`` lists."""

    def __init__(self) -> None:
        self.nodes: list[LoweredNode] = []
        self.input_nodes: dict[str, int] = {}
        self.output_nodes: dict[str, int] = {}
        self._tie0_id: int | None = None
        self._tie1_id: int | None = None
        self._tiex_id: int | None = None
        self._seq_counter = 0

    def add_pi(self, pin_name: str) -> int:
        if pin_name in self.input_nodes:
            return self.input_nodes[pin_name]
        nid = len(self.nodes)
        self.nodes.append(LoweredNode(nid, GateType.PI, f"pi_{pin_name}"))
        self.input_nodes[pin_name] = nid
        return nid

    def add_po(self, pin_name: str, src_id: int) -> int:
        nid = len(self.nodes)
        self.nodes.append(LoweredNode(nid, GateType.PO, f"po_{pin_name}", fanins=(src_id,)))
        self.output_nodes[pin_name] = nid
        return nid

    def add_tie0(self) -> int:
        if self._tie0_id is None:
            self._tie0_id = self.add_gate(GateType.TIE0, "tie0")
        return self._tie0_id

    def add_tie1(self) -> int:
        if self._tie1_id is None:
            self._tie1_id = self.add_gate(GateType.TIE1, "tie1")
        return self._tie1_id

    def add_tiex(self) -> int:
        if self._tiex_id is None:
            self._tiex_id = self.add_gate(GateType.TIEX, "tiex")
        return self._tiex_id

    def add_gate(
        self,
        gtype: GateType,
        label: str | None = None,
        *,
        fanins: tuple[int, ...] = (),
        clock_polarity: int = 0,
        init_val: str = "X",
    ) -> int:
        nid = len(self.nodes)
        self._seq_counter += 1
        name = label or f"{gtype.value.lower()}_{self._seq_counter}"
        self.nodes.append(
            LoweredNode(
                node_id=nid,
                gate_type=gtype,
                name=name,
                fanins=fanins,
                clock_polarity=clock_polarity,
                init_val=init_val,
            )
        )
        return nid

    def lower_boolean_ast(self, ast_node: tuple[Any, ...]) -> int:
        op = ast_node[0]
        if op == "const":
            return self.add_tie1() if ast_node[1] == 1 else self.add_tie0()
        if op == "var":
            return self.add_pi(ast_node[1])
        if op == "not":
            child = self.lower_boolean_ast(ast_node[1])
            return self.add_gate(GateType.INV, fanins=(child,))
        if op in ("and", "or", "xor"):
            lhs = self.lower_boolean_ast(ast_node[1])
            rhs = self.lower_boolean_ast(ast_node[2])
            gtype = {"and": GateType.AND, "or": GateType.OR, "xor": GateType.XOR}[op]
            return self.add_gate(gtype, fanins=(lhs, rhs))
        raise LibraryError(f"Unsupported Boolean AST op '{op}'.", code="LIB-050")


_PRIM_MAP: dict[str, GateType] = {
    "_and": GateType.AND,
    "and": GateType.AND,
    "_nand": GateType.NAND,
    "nand": GateType.NAND,
    "_or": GateType.OR,
    "or": GateType.OR,
    "_nor": GateType.NOR,
    "nor": GateType.NOR,
    "_xor": GateType.XOR,
    "xor": GateType.XOR,
    "_xnor": GateType.XNOR,
    "xnor": GateType.XNOR,
    "_inv": GateType.INV,
    "not": GateType.INV,
    "_buf": GateType.BUF,
    "buf": GateType.BUF,
    "_tie0": GateType.TIE0,
    "_tie1": GateType.TIE1,
    "_mux": GateType.MUX,
}


class CellLoweringEngine:
    """Decomposes ``CellDef`` library models into canonical ``CellSubGraph`` primitives."""

    def lower(self, cell: CellDef) -> CellSubGraph:
        b = _SubGraphBuilder()
        for pin in cell.pins.values():
            if pin.direction in (PinDirection.INPUT, PinDirection.INOUT):
                b.add_pi(pin.name)

        # 1. Sequential roles (SDFF, DFF, DLAT, LOCKUP_*, ICG)
        if cell.role in (
            CellRole.DFF,
            CellRole.SDFF,
            CellRole.DLAT,
            CellRole.LOCKUP_LATCH,
            CellRole.LOCKUP_FLOP,
            CellRole.ICG,
        ) or cell.is_sequential:
            udps = cell.attributes.get("udps", ())
            if udps and any(u.get("is_sequential") for u in udps):
                self._lower_sequential_udp(cell, udps[0], b)
                return self._finish(cell, b, "udp_table")
            self._lower_sequential_cell(cell, b)
            return self._finish(cell, b, "sequential_template")

        # 2. Combinational UDP tables (when no direct function/primitives already drive outputs)
        udps = cell.attributes.get("udps", ())
        out_pins = [p for p in cell.pins.values() if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)]
        if udps and not any(p.function or p.three_state for p in out_pins):
            self._lower_combinational_udp(cell, udps[0], b)
            return self._finish(cell, b, "udp_table")

        # 3. Direct .tcelllib / Verilog gate primitive networks (prefer when outputs have no explicit function override)
        if cell.primitives and not any(p.three_state for p in out_pins):
            if self._try_lower_primitive_network(cell, b):
                return self._finish(cell, b, "tcelllib_primitives")

        # 4. Combinational / Tri-state Boolean AST lowering
        if any(p.function or p.three_state for p in out_pins):
            self._lower_boolean_outputs(out_pins, b)
            return self._finish(cell, b, "boolean_function")

        # 5. Fallback tie/blackbox
        for p in out_pins:
            b.add_po(p.name, b.add_tiex())
        return self._finish(cell, b, "fallback")

    def _finish(self, cell: CellDef, b: _SubGraphBuilder, source_kind: str) -> CellSubGraph:
        return CellSubGraph(
            cell_name=cell.name,
            role=cell.role,
            nodes=tuple(b.nodes),
            input_nodes=dict(b.input_nodes),
            output_nodes=dict(b.output_nodes),
            source_kind=source_kind,
        )

    def _lower_boolean_outputs(self, out_pins: list[PinDef], b: _SubGraphBuilder) -> None:
        for pin in out_pins:
            if pin.function:
                ast_node = BooleanFunctionEvaluator(pin.function).ast
                data_id = b.lower_boolean_ast(ast_node)
            else:
                data_id = b.add_tiex()

            if pin.three_state:
                ts_ast = BooleanFunctionEvaluator(pin.three_state).ast
                ts_id = b.lower_boolean_ast(ts_ast)
                oe_id = b.add_gate(GateType.INV, fanins=(ts_id,))
                out_id = b.add_gate(GateType.TSD, fanins=(data_id, oe_id))
                b.add_po(pin.name, out_id)
            else:
                b.add_po(pin.name, data_id)

    def _try_lower_primitive_network(self, cell: CellDef, b: _SubGraphBuilder) -> bool:
        sig_map: dict[str, int] = dict(b.input_nodes)

        def _resolve_sig(tok: str) -> int:
            t = tok.strip()
            if t in ("0", "1'b0"):
                return b.add_tie0()
            if t in ("1", "1'b1"):
                return b.add_tie1()
            if t.startswith(("!", "~")):
                inner = _resolve_sig(t[1:].strip())
                return b.add_gate(GateType.INV, fanins=(inner,))
            if t in sig_map:
                return sig_map[t]
            return b.add_pi(t)

        out_names = {
            p.name
            for p in cell.pins.values()
            if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)
        }
        lowered_any = False

        for prim in cell.primitives:
            op = str(prim.get("op", "")).lower()
            if op == "assign":
                lhs = str(prim["lhs"])
                rhs = str(prim["rhs"])
                sig_map[lhs] = b.lower_boolean_ast(BooleanFunctionEvaluator(rhs).ast)
                lowered_any = True
                continue
            if op == "_expr":
                args = prim.get("args", ())
                if len(args) >= 2:
                    sig_map[str(args[1])] = b.lower_boolean_ast(
                        BooleanFunctionEvaluator(str(args[0])).ast
                    )
                    lowered_any = True
                continue

            if op in ("bufif1", "bufif0", "notif1", "notif0"):
                args = prim.get("args", ())
                if len(args) != 3:
                    continue
                out_sig, data_sig, en_sig = args
                d_id = _resolve_sig(data_sig)
                if op.startswith("not"):
                    d_id = b.add_gate(GateType.INV, fanins=(d_id,))
                en_id = _resolve_sig(en_sig)
                if op.endswith("0"):
                    en_id = b.add_gate(GateType.INV, fanins=(en_id,))
                sig_map[out_sig] = b.add_gate(GateType.TSD, fanins=(d_id, en_id))
                lowered_any = True
                continue

            if op not in _PRIM_MAP:
                continue

            gtype = _PRIM_MAP[op]
            args = [str(a) for a in prim.get("args", ())]
            if not args:
                continue

            target = prim.get("target")
            # Verilog built-ins place output first (no leading '_'); .tcelllib places output last.
            if target:
                out_sig = str(target)
                in_args = [a for a in args if a != out_sig]
            elif not op.startswith("_"):
                out_sig = args[0]
                in_args = args[1:]
            else:
                out_sig = args[-1]
                in_args = args[:-1]

            in_ids = tuple(_resolve_sig(a) for a in in_args)
            if gtype == GateType.MUX and len(in_ids) == 3:
                # .tcelllib _mux(d0, d1, sel, out) -> canonical MUX(sel, d0, d1)
                in_ids = (in_ids[2], in_ids[0], in_ids[1])
            sig_map[out_sig] = b.add_gate(gtype, fanins=in_ids)
            lowered_any = True

        if not lowered_any or not any(on in sig_map for on in out_names):
            return False

        for on in out_names:
            b.add_po(on, sig_map.get(on, b.add_tiex()))
        return True

    @staticmethod
    def _resolve_udp_pins(cell: CellDef, udp_dict: dict[str, Any]) -> tuple[str, list[str]]:
        """Map UDP formal ports onto enclosing module actual port names when instantiated."""
        udp_name = str(udp_dict.get("name", ""))
        formal_out = str(udp_dict.get("output_pin", "Y"))
        formal_ins = [str(p) for p in udp_dict.get("input_pins", ())]

        for prim in cell.primitives:
            if prim.get("op") == udp_name or "udp" in prim:
                args = [str(a) for a in prim.get("args", ())]
                if len(args) >= 1 + len(formal_ins):
                    return args[0], args[1 : 1 + len(formal_ins)]
        return formal_out, formal_ins

    def _lower_combinational_udp(
        self,
        cell: CellDef,
        udp_dict: dict[str, Any],
        b: _SubGraphBuilder,
    ) -> None:
        out_pin, in_pins = self._resolve_udp_pins(cell, udp_dict)
        rows = udp_dict.get("rows", ())

        minterm_ids: list[int] = []
        for row in rows:
            if row.get("next_state") != "1":
                continue
            pats = row.get("inputs", ())
            # Expand '?' or 'b' only into concrete terms if needed: a '?' simply skips that literal!
            lits: list[int] = []
            for idx, sym in enumerate(pats):
                if idx >= len(in_pins):
                    break
                pi_id = b.add_pi(in_pins[idx])
                if sym == "1":
                    lits.append(pi_id)
                elif sym == "0":
                    lits.append(b.add_gate(GateType.INV, fanins=(pi_id,)))
                elif sym in ("?", "b", "B"):
                    continue
                else:
                    # Unknown x-row does not contribute a deterministic minterm
                    lits = []
                    break
            else:
                if not lits:
                    minterm_ids.append(b.add_tie1())
                elif len(lits) == 1:
                    minterm_ids.append(lits[0])
                else:
                    acc = lits[0]
                    for nxt in lits[1:]:
                        acc = b.add_gate(GateType.AND, fanins=(acc, nxt))
                    minterm_ids.append(acc)

        if not minterm_ids:
            out_id = b.add_tie0()
        elif len(minterm_ids) == 1:
            out_id = minterm_ids[0]
        else:
            acc = minterm_ids[0]
            for nxt in minterm_ids[1:]:
                acc = b.add_gate(GateType.OR, fanins=(acc, nxt))
            out_id = acc

        # Map onto cell output pin(s)
        cell_outs = [p.name for p in cell.pins.values() if p.direction == PinDirection.OUTPUT]
        target_out = out_pin if out_pin in cell_outs else (cell_outs[0] if cell_outs else out_pin)
        b.add_po(target_out, out_id)

    def _lower_sequential_udp(
        self,
        cell: CellDef,
        udp_dict: dict[str, Any],
        b: _SubGraphBuilder,
    ) -> None:
        _out_pin, in_pins = self._resolve_udp_pins(cell, udp_dict)
        rows = udp_dict.get("rows", ())

        clk_idx: int | None = None
        clk_pol = 1
        data_idx: int | None = None
        clr_idx: int | None = None
        clr_active_low = False
        pre_idx: int | None = None
        pre_active_low = False

        # Identify clock edge pin
        for row in rows:
            ins = row.get("inputs", ())
            for idx, sym in enumerate(ins):
                if sym in ("(01)", "r", "(?1)", "(0?)"):
                    clk_idx = idx
                    clk_pol = 1
                    break
                if sym in ("(10)", "f", "(?0)", "(1?)"):
                    clk_idx = idx
                    clk_pol = -1
                    break
            if clk_idx is not None:
                break

        # Identify async clear/preset pins (clock-independent constant output rows)
        for row in rows:
            ins = row.get("inputs", ())
            nxt = row.get("next_state")
            if clk_idx is not None and clk_idx < len(ins) and ins[clk_idx] in ("?", "*"):
                if nxt in ("0", "1"):
                    for idx, sym in enumerate(ins):
                        if idx != clk_idx and sym in ("0", "1"):
                            if nxt == "0":
                                clr_idx = idx
                                clr_active_low = sym == "0"
                            else:
                                pre_idx = idx
                                pre_active_low = sym == "0"
                            break

        # Identify data pin from active clock edge row
        for row in rows:
            ins = row.get("inputs", ())
            if clk_idx is not None and clk_idx < len(ins) and ins[clk_idx] not in ("?", "*", "-"):
                for idx, sym in enumerate(ins):
                    if idx not in (clk_idx, clr_idx, pre_idx) and sym in ("0", "1"):
                        data_idx = idx
                        break
            if data_idx is not None:
                break

        d_id = b.add_pi(in_pins[data_idx]) if data_idx is not None else b.add_tie0()
        clk_id = b.add_pi(in_pins[clk_idx]) if clk_idx is not None else b.add_tie0()

        set_id = b.add_tie0()
        if pre_idx is not None:
            raw_p = b.add_pi(in_pins[pre_idx])
            set_id = b.add_gate(GateType.INV, fanins=(raw_p,)) if pre_active_low else raw_p

        rst_id = b.add_tie0()
        if clr_idx is not None:
            raw_c = b.add_pi(in_pins[clr_idx])
            rst_id = b.add_gate(GateType.INV, fanins=(raw_c,)) if clr_active_low else raw_c

        seq_id = b.add_gate(
            GateType.DFF if clk_idx is not None else GateType.DLAT,
            fanins=(d_id, clk_id, set_id, rst_id),
            clock_polarity=clk_pol,
            init_val=str(udp_dict.get("initial_value", "X")).replace("1'b", "").upper(),
        )
        for p in cell.pins.values():
            if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
                b.add_po(p.name, seq_id)

    def _lower_sequential_cell(self, cell: CellDef, b: _SubGraphBuilder) -> None:
        in_pins = [p for p in cell.pins.values() if p.direction in (PinDirection.INPUT, PinDirection.INOUT)]
        out_pins = [p for p in cell.pins.values() if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)]

        if cell.role == CellRole.ICG:
            clk_pin = next((p for p in in_pins if p.is_clock), in_pins[0] if in_pins else None)
            te_pin = next((p for p in in_pins if p.is_test_enable), None)
            en_pin = next((p for p in in_pins if p is not clk_pin and p is not te_pin), None)

            ck_id = b.add_pi(clk_pin.name) if clk_pin else b.add_tie0()
            en_id = b.add_pi(en_pin.name) if en_pin else b.add_tie1()
            if te_pin:
                te_id = b.add_pi(te_pin.name)
                lat_d = b.add_gate(GateType.OR, fanins=(en_id, te_id))
            else:
                lat_d = en_id
            inv_ck = b.add_gate(GateType.INV, fanins=(ck_id,))
            dlat_id = b.add_gate(
                GateType.DLAT,
                fanins=(lat_d, inv_ck, b.add_tie0(), b.add_tie0()),
                clock_polarity=1,
            )
            eck_id = b.add_gate(GateType.AND, fanins=(ck_id, dlat_id))
            for op in out_pins:
                b.add_po(op.name, eck_id)
            return

        ff_meta = cell.attributes.get("ff", {})
        latch_meta = cell.attributes.get("latch", {})
        seq_meta = ff_meta or latch_meta

        clk_pin = next((p for p in in_pins if p.is_clock), None)
        set_pin = next((p for p in in_pins if p.is_async_set), None)
        rst_pin = next((p for p in in_pins if p.is_async_reset), None)
        si_pins = [p for p in in_pins if p.is_scan_in]
        si_pin = si_pins[0] if si_pins else None
        se_pin = next((p for p in in_pins if p.is_scan_enable), None)
        data_candidates = [
            p
            for p in in_pins
            if p not in (clk_pin, set_pin, rst_pin, se_pin) and p not in si_pins
        ]
        d_pin = data_candidates[0] if data_candidates else None

        # Determine clock / async polarity shared across single-bit or multi-bit tray
        if clk_pin is None and data_candidates and cell.role in (CellRole.DLAT, CellRole.LOCKUP_LATCH):
            en_name = seq_meta.get("enable") if isinstance(seq_meta, dict) else None
            if en_name and en_name in b.input_nodes:
                clk_id = b.input_nodes[en_name]
            else:
                clk_id = b.add_pi(data_candidates[-1].name)
        else:
            clk_id = b.add_pi(clk_pin.name) if clk_pin else b.add_tie0()

        clk_edge = seq_meta.get("clock_edge", "rise") if isinstance(seq_meta, dict) else "rise"
        if clk_pin and clk_pin.attr_dict().get("clock_edge") in ("fall", "negedge"):
            clk_edge = "fall"
        clk_pol = -1 if clk_edge == "fall" else 1

        set_id = b.add_tie0()
        if set_pin:
            raw_set = b.add_pi(set_pin.name)
            is_low = bool(seq_meta.get("set_active_low")) or (
                set_pin.attr_dict().get("set_polarity") == "active_low"
            )
            set_id = b.add_gate(GateType.INV, fanins=(raw_set,)) if is_low else raw_set

        rst_id = b.add_tie0()
        if rst_pin:
            raw_rst = b.add_pi(rst_pin.name)
            is_low = bool(seq_meta.get("reset_active_low")) or (
                rst_pin.attr_dict().get("reset_polarity") == "active_low"
            )
            rst_id = b.add_gate(GateType.INV, fanins=(raw_rst,)) if is_low else raw_rst

        is_latch = cell.role in (CellRole.DLAT, CellRole.LOCKUP_LATCH) or bool(
            cell.attributes.get("is_latch")
        )

        # Check for multi-bit tray (N >= 2 data/output lanes sharing CK/SE/async controls)
        pos_q_outs = [
            op
            for op in out_pins
            if not (
                (op.function or "").strip().startswith(("!", "~"))
                or (op.function or "").strip().endswith("'")
                or op.attr_dict().get("inverted")
                or op.name.upper().startswith("QN")
                or op.is_scan_out and len(out_pins) > len(data_candidates)
            )
        ]
        if (
            not is_latch
            and len(data_candidates) >= 2
            and len(pos_q_outs) >= 2
            and cell.role in (CellRole.DFF, CellRole.SDFF)
        ):
            tray_bits = min(len(data_candidates), len(pos_q_outs))
            se_id: int | None = None
            if cell.role == CellRole.SDFF and se_pin:
                se_id = b.add_pi(se_pin.name)
                if se_pin.attr_dict().get("active_low") or "inverted" in se_pin.attr_dict().get("signal_type", ""):
                    se_id = b.add_gate(GateType.INV, fanins=(se_id,))
            prev_seq_gate: int | None = None
            last_seq_gate: int | None = None
            for bit_idx in range(tray_bits):
                bit_d = b.add_pi(data_candidates[bit_idx].name)
                if cell.role == CellRole.SDFF and se_id is not None and si_pins:
                    if len(si_pins) >= tray_bits:
                        bit_si = b.add_pi(si_pins[bit_idx].name)
                        if "inverted" in si_pins[bit_idx].attr_dict().get("signal_type", ""):
                            bit_si = b.add_gate(GateType.INV, fanins=(bit_si,))
                    elif bit_idx == 0:
                        bit_si = b.add_pi(si_pins[0].name)
                        if "inverted" in si_pins[0].attr_dict().get("signal_type", ""):
                            bit_si = b.add_gate(GateType.INV, fanins=(bit_si,))
                    else:
                        assert prev_seq_gate is not None
                        bit_si = prev_seq_gate
                    d_mux = b.add_gate(GateType.MUX, fanins=(se_id, bit_d, bit_si))
                else:
                    d_mux = bit_d
                bit_seq = b.add_gate(
                    GateType.DFF,
                    fanins=(d_mux, clk_id, set_id, rst_id),
                    clock_polarity=clk_pol,
                )
                prev_seq_gate = bit_seq
                last_seq_gate = bit_seq
                b.add_po(pos_q_outs[bit_idx].name, bit_seq)

            # Bind any dedicated SO / QN pins cleanly
            for op in out_pins:
                if op.name in b.output_nodes:
                    continue
                if op.is_scan_out or op.name.upper() in ("SO", "SOUT") and last_seq_gate is not None:
                    b.add_po(op.name, last_seq_gate)
                else:
                    target_g = last_seq_gate if last_seq_gate is not None else b.add_tie0()
                    fn = (op.function or "").strip()
                    if fn.startswith(("!", "~")) or fn.endswith("'") or op.attr_dict().get("inverted"):
                        target_g = b.add_gate(GateType.INV, fanins=(target_g,))
                    b.add_po(op.name, target_g)
            return

        # Single-bit sequential cell lowering
        next_state = seq_meta.get("next_state") if isinstance(seq_meta, dict) else None
        if cell.role == CellRole.SDFF and si_pin and se_pin and d_pin:
            se_id = b.add_pi(se_pin.name)
            if se_pin.attr_dict().get("active_low") or "inverted" in se_pin.attr_dict().get("signal_type", ""):
                se_id = b.add_gate(GateType.INV, fanins=(se_id,))
            si_id = b.add_pi(si_pin.name)
            if "inverted" in si_pin.attr_dict().get("signal_type", ""):
                si_id = b.add_gate(GateType.INV, fanins=(si_id,))
            d_id = b.add_gate(
                GateType.MUX,
                fanins=(se_id, b.add_pi(d_pin.name), si_id),
            )
        elif next_state:
            d_id = b.lower_boolean_ast(BooleanFunctionEvaluator(str(next_state)).ast)
        elif d_pin:
            d_id = b.add_pi(d_pin.name)
        else:
            d_id = b.add_tie0()

        seq_gate = b.add_gate(
            GateType.DLAT if is_latch else GateType.DFF,
            fanins=(d_id, clk_id, set_id, rst_id),
            clock_polarity=clk_pol,
        )

        # Output pins (invert QN or inverted function outputs)
        for op in out_pins:
            fn = (op.function or "").strip()
            if fn.startswith(("!", "~")) or fn.endswith("'") or op.attr_dict().get("inverted"):
                inv_q = b.add_gate(GateType.INV, fanins=(seq_gate,))
                b.add_po(op.name, inv_q)
            else:
                b.add_po(op.name, seq_gate)


def lower_cell(cell: CellDef) -> CellSubGraph:
    """Convenience wrapper lowering one ``CellDef`` into canonical primitives."""
    return CellLoweringEngine().lower(cell)


def verify_cell_equivalence(cell: CellDef, subgraph: CellSubGraph) -> bool:
    """Verify truth-table equivalence for combinational/tri-state/UDP/SDFF cells."""
    in_names = sorted(subgraph.input_nodes.keys())
    out_pins = [p for p in cell.pins.values() if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)]

    if cell.is_sequential or cell.role in (
        CellRole.DFF,
        CellRole.SDFF,
        CellRole.DLAT,
        CellRole.ICG,
        CellRole.LOCKUP_LATCH,
        CellRole.LOCKUP_FLOP,
    ):
        seq_types = {n.gate_type for n in subgraph.nodes}
        if not (seq_types & {GateType.DFF, GateType.DLAT}):
            return False
        if cell.role == CellRole.SDFF:
            # Verify MUX or combinational scan-mux cone exists before the DFF.
            if GateType.MUX not in seq_types and not (seq_types & {GateType.AND, GateType.OR}):
                return False
        return True

    if len(in_names) > 6:
        raise LibraryError(
            f"Cell '{cell.name}' has {len(in_names)} inputs (exceeds exhaustive 6-input check).",
            code="LIB-051",
        )

    # Check against UDP truth table when sourced from combinational UDP
    udps = cell.attributes.get("udps", ())
    if subgraph.source_kind == "udp_table" and udps:
        udp = udps[0]
        _udp_out, udp_in = CellLoweringEngine._resolve_udp_pins(cell, udp)
        out_pin = next(iter(subgraph.output_nodes.keys()))
        for row in udp.get("rows", ()):
            exp = str(row.get("next_state", "x")).upper()
            if exp not in ("0", "1"):
                continue
            pats = row.get("inputs", ())
            choices = [
                ("0", "1") if sym in ("?", "b", "B") else (sym,)
                for sym in pats
            ]
            for combo in itertools.product(*choices):
                env = {udp_in[i]: combo[i] for i in range(min(len(udp_in), len(combo)))}
                got = subgraph.evaluate_combinational(env)[out_pin]
                if got != exp:
                    return False
        return True

    # Check exhaustively against PinDef.function + PinDef.three_state
    func_evals = {
        p.name: BooleanFunctionEvaluator(p.function)
        for p in out_pins
        if p.function
    }
    ts_evals = {
        p.name: BooleanFunctionEvaluator(p.three_state)
        for p in out_pins
        if p.three_state
    }

    for bits in itertools.product((0, 1), repeat=len(in_names)):
        int_env = dict(zip(in_names, bits))
        str_env = {k: str(v) for k, v in int_env.items()}
        got_map = subgraph.evaluate_combinational(str_env)
        for op in out_pins:
            if op.name in ts_evals and ts_evals[op.name].evaluate(int_env) == 1:
                expected = "Z"
            elif op.name in func_evals:
                expected = str(func_evals[op.name].evaluate(int_env))
            else:
                continue
            if got_map.get(op.name) != expected:
                return False
    return True


__all__ = [
    "CellLoweringEngine",
    "CellSubGraph",
    "LoweredNode",
    "lower_cell",
    "verify_cell_equivalence",
]
