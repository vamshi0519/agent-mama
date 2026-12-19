"""Internal RTL-to-Gate Functional Equivalence Verifier (Stage C, Phase 21).

Layer 1 module: provides an independent AST-level 4-value RTL behavioral
reference simulator (:class:`RtlReferenceSimulator`) completely decoupled from
gate synthesis/tech-mapping, and :func:`verify_rtl_equivalence` to verify
combinational and sequential equivalence against generic or mapped netlists
(Milestone M026).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import random
from typing import Any, Mapping, Sequence

from agent_mama.core.elaborator import (
    ConstVal,
    ElaborationResult,
    UnrolledModuleArtifact,
    eval_const_expr,
    parse_verilog_literal_bits,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import BitRange, DesignIR, ModuleDef, PinDirection
from agent_mama.core.synthesizer import (
    CombinationalLowerer,
    RtlSynthesisOptions,
    render_design_verilog,
    simulate_generic_cycles,
    synthesize_rtl_design,
)
from agent_mama.core.tech_mapper import (
    TechMapOptions,
    map_design_to_library,
    simulate_mapped_module,
    verify_mapped_design,
)
from agent_mama.errors import SynthesisError
from agent_mama.core.verilog_parser import (
    AlwaysBlock,
    AssignStmt,
    BinaryExpr,
    BlockStmt,
    CallExpr,
    CaseStmt,
    ConcatExpr,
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


@dataclass(frozen=True, slots=True)
class EquivalenceMismatch:
    """Single observed discrepancy between pre-synthesis RTL and post-synthesis gate netlist."""

    step: int
    inputs: dict[str, int | str]
    expected_rtl: dict[str, int]
    actual_gate: dict[str, int]


@dataclass(frozen=True, slots=True)
class EquivalenceResult:
    """Summary returned by :func:`verify_rtl_equivalence`."""

    module_name: str
    equivalent: bool
    mode: str  # "exhaustive" | "sampled_combinational" | "sequential_cycles"
    vectors_tested: int
    cycles_tested: int
    mismatches: tuple[EquivalenceMismatch, ...] = ()
    summary: str = ""


# =============================================================================
# Independent 4-Value RTL Behavioral Reference Simulator
# =============================================================================


@dataclass(frozen=True, slots=True)
class _RtlVal:
    bits: tuple[str, ...]  # MSB-to-LSB of '0'|'1'|'X'|'Z'
    is_signed: bool = False

    @property
    def width(self) -> int:
        return len(self.bits)

    def has_xz(self) -> bool:
        return any(b in ("X", "Z") for b in self.bits)

    def as_uint(self) -> int:
        v = 0
        for b in self.bits:
            v = (v << 1) | (1 if b == "1" else 0)
        return v

    def as_int(self) -> int:
        u = self.as_uint()
        w = len(self.bits)
        if self.is_signed and w > 0 and (u & (1 << (w - 1))):
            return u - (1 << w)
        return u

    def as_bool(self) -> bool:
        return any(b == "1" for b in self.bits)


def _int_to_bits(val: int, width: int) -> tuple[str, ...]:
    mask = (1 << width) - 1
    iv = val & mask
    return tuple("1" if ((iv >> b) & 1) else "0" for b in range(width - 1, -1, -1))


def _fit_val(val: _RtlVal, width: int, *, is_signed: bool | None = None) -> _RtlVal:
    signed = val.is_signed if is_signed is None else is_signed
    if width <= 0 or val.width == width:
        return _RtlVal(val.bits, is_signed=signed)
    if val.width > width:
        return _RtlVal(val.bits[-width:], is_signed=signed)
    pad_b = val.bits[0] if (signed and val.bits) else "0"
    return _RtlVal(((pad_b,) * (width - val.width)) + val.bits, is_signed=signed)


class RtlReferenceSimulator:
    """Executes an elaborated RTL module directly from its unrolled ASTs."""

    def __init__(
        self,
        module_def: ModuleDef,
        artifact: UnrolledModuleArtifact,
    ) -> None:
        self.mod = module_def
        self.art = artifact
        self.const_env: dict[str, ConstVal] = {**artifact.eval_params, **artifact.local_params}
        self._net_meta: dict[str, tuple[BitRange | None, bool]] = {}
        for pname, port in self.mod.ports.items():
            self._net_meta[pname] = (port.bit_range, port.is_signed)
        for nname, net in self.mod.nets.items():
            if nname not in self._net_meta:
                self._net_meta[nname] = (net.bit_range, bool(net.attributes.get("signed", False)))

    def _default_state(self) -> dict[str, tuple[str, ...]]:
        st: dict[str, tuple[str, ...]] = {}
        for nname, net in self.mod.nets.items():
            w = net.width
            ch = "0" if net.is_supply0 else ("1" if net.is_supply1 else "0")
            st[nname] = (ch,) * w
        return st

    def _eval_expr(
        self,
        expr: Any,
        state: Mapping[str, tuple[str, ...]],
        *,
        ctx_width: int | None = None,
        ctx_signed: bool | None = None,
    ) -> _RtlVal:
        if isinstance(expr, LiteralExpr):
            raw_bits = tuple(
                b.upper() for b in parse_verilog_literal_bits(expr.raw, target_width=ctx_width, span=expr.span)
            )
            is_s = "'s" in expr.raw.lower()
            v = _RtlVal(raw_bits, is_signed=is_s)
            if ctx_width is not None and v.width != ctx_width:
                return _fit_val(v, ctx_width, is_signed=ctx_signed if ctx_signed is not None else is_s)
            return v

        if isinstance(expr, IdentExpr):
            if expr.name in self.const_env:
                cv = self.const_env[expr.name]
                iv = cv.as_int(expr.span)
                w = ctx_width or cv.width or max(1, iv.bit_length())
                return _RtlVal(_int_to_bits(iv, w), is_signed=cv.is_signed)
            br, is_s = self._net_meta.get(expr.name, (None, False))
            w = br.width if br is not None else 1
            bits = state.get(expr.name, ("0",) * w)
            v = _RtlVal(bits, is_signed=is_s)
            if ctx_width is not None and v.width != ctx_width:
                return _fit_val(v, ctx_width, is_signed=ctx_signed if ctx_signed is not None else is_s)
            return v

        if isinstance(expr, IndexExpr):
            if isinstance(expr.target, IdentExpr):
                tval = self._eval_expr(expr.target, state)
                br, _ = self._net_meta.get(expr.target.name, (None, False))
            else:
                tval = self._eval_expr(expr.target, state)
                br = BitRange(tval.width - 1, 0) if tval.width > 1 else None
            idx = self._eval_expr(expr.index, state).as_int()
            if br is None:
                return _RtlVal((tval.bits[0],) if idx == 0 else ("X",))
            if not br.contains(idx):
                return _RtlVal(("X",))
            return _RtlVal((tval.bits[br.indices.index(idx)],))

        if isinstance(expr, SliceExpr):
            if isinstance(expr.target, IdentExpr):
                tval = self._eval_expr(expr.target, state)
                br, _ = self._net_meta.get(expr.target.name, (None, False))
            else:
                tval = self._eval_expr(expr.target, state)
                br = BitRange(tval.width - 1, 0) if tval.width > 1 else None
            left = self._eval_expr(expr.left, state).as_int()
            right = eval_const_expr(expr.right, self.const_env).as_int(expr.span)
            ascending = br is not None and not br.is_descending
            if expr.mode == ":":
                step = 1 if left <= right else -1
                sel = list(range(left, right + step, step))
            elif expr.mode == "+:":
                sel = list(range(left, left + right)) if ascending else list(range(left + right - 1, left - 1, -1))
            else:
                sel = list(range(left - right + 1, left + 1)) if ascending else list(range(left, left - right, -1))
            out_b: list[str] = []
            for idx in sel:
                if br is None:
                    out_b.append(tval.bits[0] if idx == 0 else "X")
                elif br.contains(idx):
                    out_b.append(tval.bits[br.indices.index(idx)])
                else:
                    out_b.append("X")
            return _RtlVal(tuple(out_b))

        if isinstance(expr, ConcatExpr):
            bits: list[str] = []
            for p in expr.parts:
                bits.extend(self._eval_expr(p, state).bits)
            res = _RtlVal(tuple(bits), is_signed=False)
            if ctx_width is not None and res.width != ctx_width:
                return _fit_val(res, ctx_width, is_signed=False)
            return res

        if isinstance(expr, RepeatExpr):
            cnt = eval_const_expr(expr.count, self.const_env).as_int(expr.span)
            inner = self._eval_expr(ConcatExpr(expr.parts, expr.span), state)
            res = _RtlVal(inner.bits * max(0, cnt), is_signed=False)
            if ctx_width is not None and res.width != ctx_width:
                return _fit_val(res, ctx_width, is_signed=False)
            return res

        if isinstance(expr, CallExpr):
            if expr.name == "$signed" and len(expr.args) == 1:
                iv = self._eval_expr(expr.args[0], state, ctx_width=ctx_width, ctx_signed=True)
                return _RtlVal(iv.bits, is_signed=True)
            if expr.name == "$unsigned" and len(expr.args) == 1:
                iv = self._eval_expr(expr.args[0], state, ctx_width=ctx_width, ctx_signed=False)
                return _RtlVal(iv.bits, is_signed=False)
            cv = eval_const_expr(expr, self.const_env).as_int(expr.span)
            w = ctx_width or max(1, cv.bit_length())
            return _RtlVal(_int_to_bits(cv, w))

        if isinstance(expr, UnaryExpr):
            op = expr.op
            if op == "!":
                v = self._eval_expr(expr.operand, state)
                return _RtlVal(("0" if v.as_bool() else "1",))
            if op in ("&", "~&", "|", "~|", "^", "^~", "~^"):
                v = self._eval_expr(expr.operand, state)
                if op == "&":
                    b = "1" if all(x == "1" for x in v.bits) else "0"
                elif op == "~&":
                    b = "0" if all(x == "1" for x in v.bits) else "1"
                elif op == "|":
                    b = "1" if any(x == "1" for x in v.bits) else "0"
                elif op == "~|":
                    b = "0" if any(x == "1" for x in v.bits) else "1"
                elif op == "^":
                    b = "1" if (sum(1 for x in v.bits if x == "1") & 1) else "0"
                else:
                    b = "0" if (sum(1 for x in v.bits if x == "1") & 1) else "1"
                return _RtlVal((b,))
            v = self._eval_expr(expr.operand, state, ctx_width=ctx_width, ctx_signed=ctx_signed)
            if op == "+":
                return v
            if op == "~":
                return _RtlVal(
                    tuple("1" if x == "0" else ("0" if x == "1" else "X") for x in v.bits),
                    is_signed=v.is_signed,
                )
            if op == "-":
                return _RtlVal(_int_to_bits(-v.as_int(), v.width), is_signed=v.is_signed)

        if isinstance(expr, BinaryExpr):
            op = expr.op
            if op in ("&&", "||"):
                lv = self._eval_expr(expr.left, state)
                rv = self._eval_expr(expr.right, state)
                res = (lv.as_bool() and rv.as_bool()) if op == "&&" else (lv.as_bool() or rv.as_bool())
                return _RtlVal(("1" if res else "0",))
            if op in ("<<", "<<<", ">>", ">>>"):
                lhs = self._eval_expr(expr.left, state, ctx_width=ctx_width, ctx_signed=ctx_signed)
                sh = self._eval_expr(expr.right, state).as_uint()
                w = lhs.width
                if op in ("<<", "<<<"):
                    out_bits = _int_to_bits(lhs.as_uint() << sh, w)
                elif op == ">>":
                    out_bits = _int_to_bits(lhs.as_uint() >> sh, w)
                else:
                    out_bits = _int_to_bits(lhs.as_int() >> sh if lhs.is_signed else (lhs.as_uint() >> sh), w)
                return _RtlVal(out_bits, is_signed=lhs.is_signed)
            if op in ("==", "!=", "===", "!==", "==?", "!=?", "<", "<=", ">", ">="):
                lr = self._eval_expr(expr.left, state)
                rr = self._eval_expr(expr.right, state)
                both_s = lr.is_signed and rr.is_signed
                w = max(lr.width, rr.width)
                lv = _fit_val(lr, w, is_signed=both_s)
                rv = _fit_val(rr, w, is_signed=both_s)
                if op in ("==", "!=", "===", "!=="):
                    eq = lv.bits == rv.bits
                    b = eq if op in ("==", "===") else not eq
                elif op in ("==?", "!=?"):
                    eq = all(
                        (rv.bits[i] in ("X", "Z") or lv.bits[i] == rv.bits[i])
                        for i in range(w)
                    )
                    b = eq if op == "==?" else not eq
                else:
                    li = lv.as_int() if both_s else lv.as_uint()
                    ri = rv.as_int() if both_s else rv.as_uint()
                    b = {"<": li < ri, "<=": li <= ri, ">": li > ri, ">=": li >= ri}[op]
                return _RtlVal(("1" if b else "0",))

            lr = self._eval_expr(expr.left, state, ctx_width=ctx_width)
            rr = self._eval_expr(expr.right, state, ctx_width=ctx_width)
            both_s = lr.is_signed and rr.is_signed
            out_s = both_s if ctx_signed is None else ctx_signed
            w = ctx_width or max(lr.width, rr.width)
            lv = _fit_val(lr, w, is_signed=both_s)
            rv = _fit_val(rr, w, is_signed=both_s)
            li = lv.as_int() if both_s else lv.as_uint()
            ri = rv.as_int() if both_s else rv.as_uint()
            if op == "&":
                return _RtlVal(_int_to_bits(lv.as_uint() & rv.as_uint(), w), is_signed=out_s)
            if op == "|":
                return _RtlVal(_int_to_bits(lv.as_uint() | rv.as_uint(), w), is_signed=out_s)
            if op == "^":
                return _RtlVal(_int_to_bits(lv.as_uint() ^ rv.as_uint(), w), is_signed=out_s)
            if op in ("^~", "~^"):
                return _RtlVal(_int_to_bits(~(lv.as_uint() ^ rv.as_uint()), w), is_signed=out_s)
            if op == "+":
                return _RtlVal(_int_to_bits(li + ri, w), is_signed=out_s)
            if op == "-":
                return _RtlVal(_int_to_bits(li - ri, w), is_signed=out_s)
            if op == "*":
                return _RtlVal(_int_to_bits(li * ri, w), is_signed=out_s)
            if op == "/":
                if ri == 0:
                    return _RtlVal(("X",) * w)
                return _RtlVal(_int_to_bits(int(li / ri), w), is_signed=out_s)
            if op == "%":
                if ri == 0:
                    return _RtlVal(("X",) * w)
                r = li - int(li / ri) * ri
                return _RtlVal(_int_to_bits(r, w), is_signed=out_s)

        if isinstance(expr, TernaryExpr):
            c = self._eval_expr(expr.cond, state).as_bool()
            tv = self._eval_expr(expr.true_expr, state, ctx_width=ctx_width)
            fv = self._eval_expr(expr.false_expr, state, ctx_width=ctx_width)
            w = ctx_width or max(tv.width, fv.width)
            is_s = tv.is_signed and fv.is_signed
            chosen = _fit_val(tv if c else fv, w, is_signed=is_s)
            return chosen

        raise ValueError(f"Unsupported RTL reference expression '{type(expr).__name__}'.")

    def _lvalue_targets(self, lhs: Any) -> list[tuple[str, int]]:
        if isinstance(lhs, IdentExpr):
            br, _ = self._net_meta.get(lhs.name, (None, False))
            w = br.width if br is not None else 1
            return [(lhs.name, pos) for pos in range(w)]
        if isinstance(lhs, IndexExpr) and isinstance(lhs.target, IdentExpr):
            br, _ = self._net_meta.get(lhs.target.name, (None, False))
            idx = eval_const_expr(lhs.index, self.const_env).as_int(lhs.span)
            if br is None:
                return [(lhs.target.name, 0)] if idx == 0 else []
            return [(lhs.target.name, br.indices.index(idx))] if br.contains(idx) else []
        if isinstance(lhs, SliceExpr) and isinstance(lhs.target, IdentExpr):
            br, _ = self._net_meta.get(lhs.target.name, (None, False))
            left = eval_const_expr(lhs.left, self.const_env).as_int(lhs.span)
            right = eval_const_expr(lhs.right, self.const_env).as_int(lhs.span)
            asc = br is not None and not br.is_descending
            if lhs.mode == ":":
                step = 1 if left <= right else -1
                sel = list(range(left, right + step, step))
            elif lhs.mode == "+:":
                sel = list(range(left, left + right)) if asc else list(range(left + right - 1, left - 1, -1))
            else:
                sel = list(range(left - right + 1, left + 1)) if asc else list(range(left, left - right, -1))
            if br is None:
                return [(lhs.target.name, 0)] if sel == [0] else []
            return [(lhs.target.name, br.indices.index(idx)) for idx in sel if br.contains(idx)]
        if isinstance(lhs, ConcatExpr):
            out: list[tuple[str, int]] = []
            for p in lhs.parts:
                out.extend(self._lvalue_targets(p))
            return out
        return []

    def _write_bits(
        self,
        dst_state: dict[str, tuple[str, ...]],
        targets: Sequence[tuple[str, int]],
        bits: Sequence[str],
    ) -> None:
        by_sig: dict[str, list[str]] = {}
        for t_i, (sname, pos) in enumerate(targets):
            if t_i >= len(bits):
                break
            buf = by_sig.get(sname)
            if buf is None:
                br, _ = self._net_meta.get(sname, (None, False))
                w = br.width if br is not None else 1
                buf = list(dst_state.get(sname, ("0",) * w))
                by_sig[sname] = buf
            if 0 <= pos < len(buf):
                buf[pos] = bits[t_i]
        for sname, buf in by_sig.items():
            dst_state[sname] = tuple(buf)

    def _exec_stmt(
        self,
        stmt: Any,
        read_state: dict[str, tuple[str, ...]],
        nba_updates: dict[str, list[str]] | None,
    ) -> None:
        if stmt is None or isinstance(stmt, NullStmt):
            return
        if isinstance(stmt, BlockStmt):
            for s in stmt.stmts:
                self._exec_stmt(s, read_state, nba_updates)
            return
        if isinstance(stmt, AssignStmt):
            targets = self._lvalue_targets(stmt.lhs)
            if not targets:
                return
            val = _fit_val(self._eval_expr(stmt.rhs, read_state, ctx_width=len(targets)), len(targets))
            if stmt.blocking or nba_updates is None:
                self._write_bits(read_state, targets, val.bits)
            else:
                for t_i, (sname, pos) in enumerate(targets):
                    if t_i >= len(val.bits):
                        break
                    if sname not in nba_updates:
                        br, _ = self._net_meta.get(sname, (None, False))
                        w = br.width if br is not None else 1
                        nba_updates[sname] = list(read_state.get(sname, ("0",) * w))
                    if 0 <= pos < len(nba_updates[sname]):
                        nba_updates[sname][pos] = val.bits[t_i]
            return
        if isinstance(stmt, IfStmt):
            if self._eval_expr(stmt.cond, read_state).as_bool():
                self._exec_stmt(stmt.then_branch, read_state, nba_updates)
            elif stmt.else_branch is not None:
                self._exec_stmt(stmt.else_branch, read_state, nba_updates)
            return
        if isinstance(stmt, CaseStmt):
            sel = self._eval_expr(stmt.expr, read_state)
            for citem in stmt.items:
                if citem.is_default:
                    self._exec_stmt(citem.body, read_state, nba_updates)
                    return
                for pat in citem.patterns:
                    pv = _fit_val(
                        self._eval_expr(pat, read_state, ctx_width=sel.width),
                        sel.width,
                        is_signed=sel.is_signed,
                    )
                    if stmt.kind == "casex":
                        hit = all(
                            pv.bits[i] in ("X", "Z") or sel.bits[i] in ("X", "Z") or sel.bits[i] == pv.bits[i]
                            for i in range(sel.width)
                        )
                    elif stmt.kind == "casez":
                        hit = all(
                            pv.bits[i] == "Z" or sel.bits[i] == "Z" or sel.bits[i] == pv.bits[i]
                            for i in range(sel.width)
                        )
                    else:
                        hit = sel.bits == pv.bits
                    if hit:
                        self._exec_stmt(citem.body, read_state, nba_updates)
                        return
            return
        if isinstance(stmt, ForStmt) and stmt.init is not None and isinstance(stmt.init.lhs, IdentExpr):
            vname = stmt.init.lhs.name
            saved = self.const_env.get(vname)
            try:
                self.const_env[vname] = eval_const_expr(stmt.init.rhs, self.const_env)
                iters = 0
                while eval_const_expr(stmt.cond, self.const_env).as_bool():
                    iters += 1
                    if iters > 65_536:
                        break
                    self._exec_stmt(stmt.body, read_state, nba_updates)
                    if stmt.step is not None and isinstance(stmt.step.lhs, IdentExpr):
                        self.const_env[vname] = eval_const_expr(stmt.step.rhs, self.const_env)
            finally:
                if saved is None:
                    self.const_env.pop(vname, None)
                else:
                    self.const_env[vname] = saved

    def _eval_comb_fixed_point(self, state: dict[str, tuple[str, ...]]) -> None:
        comb_blocks = [
            b for b in self.art.always_blocks if CombinationalLowerer.is_combinational_always(b)
        ]
        # Fixed-point relaxation propagates assign -> always_comb -> assign chains cleanly
        for _ in range(max(4, len(self.art.assigns) + len(comb_blocks) + 2)):
            before = dict(state)
            for ca in self.art.assigns:
                targets = self._lvalue_targets(ca.lhs)
                if targets:
                    val = _fit_val(self._eval_expr(ca.rhs, state, ctx_width=len(targets)), len(targets))
                    self._write_bits(state, targets, val.bits)
            for blk in comb_blocks:
                self._exec_stmt(blk.body, state, None)
            if state == before:
                break

    def simulate_cycles(
        self,
        cycles: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, int]]:
        state = self._default_state()
        seq_blocks = [
            b for b in self.art.always_blocks if not CombinationalLowerer.is_combinational_always(b)
        ]

        # Extract async vs sync control peel identically to hardware async rules
        seq_async_info: list[tuple[AlwaysBlock, set[str], list[tuple[str, bool, Any]], Any]] = []
        for blk in seq_blocks:
            edge_map = {
                si.expr.name: si.edge
                for si in blk.sensitivity
                if si.edge in ("posedge", "negedge") and isinstance(si.expr, IdentExpr)
            }
            async_peels: list[tuple[str, bool, Any]] = []
            curr = blk.body
            while isinstance(curr, BlockStmt) and len(curr.stmts) == 1:
                curr = curr.stmts[0]
            while isinstance(curr, IfStmt):
                cond = curr.cond
                matched: tuple[str, bool] | None = None
                if isinstance(cond, IdentExpr) and cond.name in edge_map:
                    matched = (cond.name, True)
                elif (
                    isinstance(cond, UnaryExpr)
                    and cond.op in ("!", "~")
                    and isinstance(cond.operand, IdentExpr)
                    and cond.operand.name in edge_map
                ):
                    matched = (cond.operand.name, False)
                if matched is None:
                    break
                async_peels.append((matched[0], matched[1], curr.then_branch))
                curr = curr.else_branch
                while isinstance(curr, BlockStmt) and len(curr.stmts) == 1:
                    curr = curr.stmts[0]
            seq_async_info.append((blk, set(edge_map), async_peels, curr))

        results: list[dict[str, int]] = []
        for cyc in cycles:
            tick = bool(cyc.get("_tick", True))
            # Apply primary inputs
            for pname, port in self.mod.ports.items():
                if port.direction != PinDirection.INPUT:
                    continue
                raw = cyc.get(pname, 0)
                w = port.width
                if isinstance(raw, str):
                    padded = raw.rjust(w, "0")[-w:]
                    state[pname] = tuple(ch.upper() for ch in padded)
                else:
                    state[pname] = _int_to_bits(int(raw), w)

            # Evaluate comb + async controls immediately
            self._eval_comb_fixed_point(state)
            async_active_blocks: set[int] = set()
            for b_i, (blk, _, peels, _) in enumerate(seq_async_info):
                for sig, act_high, a_stmt in peels:
                    sig_bit = state.get(sig, ("0",))[0] == "1"
                    if sig_bit == act_high:
                        nba: dict[str, list[str]] = {}
                        self._exec_stmt(a_stmt, state, nba)
                        for k, buf in nba.items():
                            state[k] = tuple(buf)
                        async_active_blocks.add(b_i)
                        break

            self._eval_comb_fixed_point(state)

            if tick and seq_blocks:
                nba_all: dict[str, list[str]] = {}
                for b_i, (blk, _, _, sync_body) in enumerate(seq_async_info):
                    if b_i in async_active_blocks or sync_body is None:
                        continue
                    self._exec_stmt(sync_body, dict(state), nba_all)
                for k, buf in nba_all.items():
                    state[k] = tuple(buf)
                self._eval_comb_fixed_point(state)

            out_row: dict[str, int] = {}
            for pname, port in self.mod.ports.items():
                if port.direction != PinDirection.OUTPUT:
                    continue
                out_row[pname] = _RtlVal(state.get(pname, ("0",) * port.width)).as_uint()
            results.append(out_row)
        return results


# =============================================================================
# Vector Generator & Equivalence Checker
# =============================================================================


def _generate_test_vectors(
    mod: ModuleDef,
    art: UnrolledModuleArtifact,
    *,
    random_vectors: int = 128,
    seq_cycles: int = 32,
    seed: int = 2026,
) -> tuple[str, list[dict[str, int]]]:
    rng = random.Random(seed)
    in_ports = [p for p in mod.ports.values() if p.direction == PinDirection.INPUT]
    has_seq = any(not CombinationalLowerer.is_combinational_always(b) for b in art.always_blocks)
    has_latch = any(b.kind == "always_latch" for b in art.always_blocks)

    if not has_seq and not has_latch:
        total_bits = sum(p.width for p in in_ports)
        if total_bits <= 8:
            vectors: list[dict[str, int]] = []
            for code in range(1 << total_bits):
                row: dict[str, int] = {}
                shift = total_bits
                for p in in_ports:
                    shift -= p.width
                    row[p.name] = (code >> shift) & ((1 << p.width) - 1)
                vectors.append(row)
            return "exhaustive", vectors

        vectors = [
            {p.name: 0 for p in in_ports},
            {p.name: ((1 << p.width) - 1) for p in in_ports},
        ]
        for target_p in in_ports:
            for bit_i in range(min(target_p.width, 8)):
                row = {p.name: 0 for p in in_ports}
                row[target_p.name] = 1 << bit_i
                vectors.append(row)
        for _ in range(random_vectors):
            vectors.append({p.name: rng.randint(0, (1 << p.width) - 1) for p in in_ports})
        return "sampled_combinational", vectors

    # Sequential vector generation: identify likely reset/set/enable ports cleanly
    reset_low = [p.name for p in in_ports if p.name.lower() in ("rst_n", "rstn", "reset_n", "resetn", "cdn", "rn")]
    reset_high = [p.name for p in in_ports if p.name.lower() in ("rst", "reset", "clr", "srst")]
    set_low = [p.name for p in in_ports if p.name.lower() in ("set_n", "setn", "sn")]
    set_high = [p.name for p in in_ports if p.name.lower() in ("set", "set_p", "preset")]
    en_ports = [p.name for p in in_ports if p.name.lower() in ("en", "ce", "enable", "valid")]

    cycles: list[dict[str, int]] = []
    # Cycle 0: assert reset cleanly (inactive set)
    c0 = {p.name: rng.randint(0, (1 << p.width) - 1) for p in in_ports}
    for rn in reset_low:
        c0[rn] = 0
    for rp in reset_high:
        c0[rp] = 1
    for sn in set_low:
        c0[sn] = 1
    for sp in set_high:
        c0[sp] = 0
    cycles.append(c0)

    # Subsequent cycles: deassert reset/set, exercise enables + random datapath
    for step_idx in range(1, max(4, seq_cycles)):
        row = {p.name: rng.randint(0, (1 << p.width) - 1) for p in in_ports}
        for rn in reset_low:
            row[rn] = 0 if step_idx == seq_cycles // 2 else 1
        for rp in reset_high:
            row[rp] = 1 if step_idx == seq_cycles // 2 else 0
        for sn in set_low:
            row[sn] = 1
        for sp in set_high:
            row[sp] = 0
        for ep in en_ports:
            row[ep] = 0 if (step_idx % 5 == 0) else 1
        cycles.append(row)
    return "sequential_cycles", cycles


def verify_rtl_equivalence(
    rtl_module: ModuleDef,
    rtl_artifact: UnrolledModuleArtifact,
    gate_module: ModuleDef,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    random_vectors: int = 128,
    seq_cycles: int = 32,
    seed: int = 2026,
) -> EquivalenceResult:
    """Verify functional equivalence between RTL ASTs and a synthesized/mapped gate netlist."""
    mode, vectors = _generate_test_vectors(
        rtl_module,
        rtl_artifact,
        random_vectors=random_vectors,
        seq_cycles=seq_cycles,
        seed=seed,
    )
    rtl_sim = RtlReferenceSimulator(rtl_module, rtl_artifact)
    expected = rtl_sim.simulate_cycles(vectors)

    use_mapped = cell_registry is not None and not verify_mapped_design(
        DesignIR(top_module=gate_module.name, modules={gate_module.name: gate_module}),
        cell_registry,
    )
    if use_mapped and cell_registry is not None:
        actual = simulate_mapped_module(gate_module, cell_registry, vectors)
    else:
        actual = simulate_generic_cycles(gate_module, vectors)

    mismatches: list[EquivalenceMismatch] = []
    for idx, (inp, exp_row, act_row) in enumerate(zip(vectors, expected, actual)):
        if exp_row != act_row:
            mismatches.append(
                EquivalenceMismatch(
                    step=idx,
                    inputs=dict(inp),
                    expected_rtl=dict(exp_row),
                    actual_gate=dict(act_row),
                )
            )
            if len(mismatches) >= 10:
                break

    equiv = len(mismatches) == 0
    is_seq = mode == "sequential_cycles"
    n_vec = len(vectors)
    status_str = "EQUIVALENT" if equiv else f"NON-EQUIVALENT ({len(mismatches)} mismatches)"
    summary = (
        f"Module '{rtl_module.name}': {status_str} "
        f"[{mode}, {'cycles' if is_seq else 'vectors'}={n_vec}]"
    )
    return EquivalenceResult(
        module_name=rtl_module.name,
        equivalent=equiv,
        mode=mode,
        vectors_tested=0 if is_seq else n_vec,
        cycles_tested=n_vec if is_seq else 0,
        mismatches=tuple(mismatches),
        summary=summary,
    )


# =============================================================================
# Tessent-Compatible Synthesis Lifecycle Manager (Milestone M025)
# =============================================================================


class SynthesisManager:
    """Implements ``run_synthesis``, ``check_synthesis``, options, logs & reports."""

    def __init__(self, *, options: RtlSynthesisOptions | None = None) -> None:
        self._options = options or RtlSynthesisOptions()
        self._last_status: dict[str, Any] | None = None
        self._last_ir: DesignIR | None = None
        self._last_log: str = ""
        self._last_report: str = ""
        self._last_equiv_results: dict[str, EquivalenceResult] = {}

    @property
    def last_synthesized_ir(self) -> DesignIR | None:
        return self._last_ir

    @property
    def equivalence_results(self) -> dict[str, EquivalenceResult]:
        return dict(self._last_equiv_results)

    def set_rtl_synthesis_options(
        self,
        *,
        output_dir: str | Path | None = None,
        run_tech_map: bool | None = None,
        run_optimize: bool | None = None,
        run_equivalence_check: bool | None = None,
        equivalence_vectors: int | None = None,
        equivalence_cycles: int | None = None,
        emit_vg_files: bool | None = None,
    ) -> dict[str, Any]:
        if output_dir is not None:
            self._options.output_dir = Path(output_dir)
        if run_tech_map is not None:
            self._options.run_tech_map = bool(run_tech_map)
        if run_optimize is not None:
            self._options.run_optimize = bool(run_optimize)
        if run_equivalence_check is not None:
            self._options.run_equivalence_check = bool(run_equivalence_check)
        if equivalence_vectors is not None:
            self._options.equivalence_vectors = int(equivalence_vectors)
        if equivalence_cycles is not None:
            self._options.equivalence_cycles = int(equivalence_cycles)
        if emit_vg_files is not None:
            self._options.emit_vg_files = bool(emit_vg_files)
        return self._options.to_dict()

    def get_rtl_synthesis_options(self) -> dict[str, Any]:
        return self._options.to_dict()

    def run_synthesis(
        self,
        elab_result: ElaborationResult,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        output_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Run native pure-Python RTL->Gate synthesis, tech-mapping, equivalence & artifact IO."""
        opts = self._options
        outdir = Path(output_dir) if output_dir is not None else opts.output_dir
        outdir.mkdir(parents=True, exist_ok=True)

        log_lines: list[str] = [
            f"// Agent MAMA Native RTL Synthesis Log (yosys-free)",
            f"// Top Module : {elab_result.top_module}",
            f"// Output Dir : {outdir}",
        ]
        warnings: list[str] = []
        errors: list[str] = []

        # 1) RTL lowering (combinational + sequential)
        generic_ir, synth_results = synthesize_rtl_design(elab_result)
        for sres in synth_results.values():
            warnings.extend(sres.diagnostics)
            log_lines.append(
                f"// Lowered '{sres.module_def.name}': gates={sres.gate_count}, "
                f"dffs={sres.dff_count}, latches={sres.latch_count}"
            )

        # 2) Optional optimization & technology mapping onto loaded CellLibraryRegistry
        final_ir = generic_ir
        total_area = 0.0
        mapped_gates = 0
        mapped_flops = 0
        mapped_latches = 0

        if cell_registry is not None and opts.run_tech_map:
            t_opts = TechMapOptions(
                optimize_constants=opts.run_optimize,
                eliminate_buffers=opts.run_optimize,
                eliminate_dead_logic=opts.run_optimize,
            )
            final_ir, map_results = map_design_to_library(generic_ir, cell_registry, options=t_opts)
            unmapped_errs = verify_mapped_design(final_ir, cell_registry)
            if unmapped_errs:
                errors.extend(unmapped_errs)
            for mres in map_results.values():
                mapped_gates += mres.mapped_gate_count
                mapped_flops += mres.mapped_flop_count
                mapped_latches += mres.mapped_latch_count
                total_area += mres.total_area
                log_lines.append(
                    f"// Tech-Mapped '{mres.module_def.name}': gates={mres.mapped_gate_count}, "
                    f"flops={mres.mapped_flop_count}, area={mres.total_area:.2f}, "
                    f"pruned={mres.removed_constants_or_dead}"
                )
        else:
            for mdef in final_ir.modules.values():
                if not mdef.is_blackbox:
                    for inst in mdef.instances.values():
                        if not inst.is_leaf_cell:
                            continue
                        cu = inst.cell_or_module.upper()
                        if cu.startswith(("POSEDGEDFF", "NEGEDGEDFF")):
                            mapped_flops += 1
                        elif cu == "DLAT":
                            mapped_latches += 1
                        else:
                            mapped_gates += 1

        # 3) Equivalence verification on synthesized modules (self-contained or mapped)
        equiv_results: dict[str, EquivalenceResult] = {}
        equiv_passed = True
        equiv_vectors_total = 0
        if opts.run_equivalence_check:
            for mname, sres in synth_results.items():
                rtl_mod = elab_result.design_ir.modules[mname]
                rtl_art = elab_result.unrolled_modules[mname]
                # Standalone equivalence applies when sub-instances are purely internal gates/flops
                has_hier_child = any(not i.is_leaf_cell for i in rtl_mod.instances.values())
                if has_hier_child:
                    continue
                gate_mod = final_ir.modules[mname]
                eq_res = verify_rtl_equivalence(
                    rtl_mod,
                    rtl_art,
                    gate_mod,
                    cell_registry=cell_registry if opts.run_tech_map else None,
                    random_vectors=opts.equivalence_vectors,
                    seq_cycles=opts.equivalence_cycles,
                )
                equiv_results[mname] = eq_res
                equiv_vectors_total += eq_res.vectors_tested + eq_res.cycles_tested
                log_lines.append(f"// {eq_res.summary}")
                if not eq_res.equivalent:
                    equiv_passed = False
                    errors.append(eq_res.summary)

        # 4) Write synthesis artifacts to synthesis_outdir/
        vg_path = outdir / f"{elab_result.top_module}.vg"
        file_list_path = outdir / "file_list"
        log_path = outdir / "synthesis_tool.synthesis_log"
        report_path = outdir / "synthesis_report.txt"

        if opts.emit_vg_files:
            vg_text = render_design_verilog(final_ir)
            vg_path.write_text(vg_text, encoding="utf-8")
            file_list_path.write_text(f"{vg_path.resolve()}\n", encoding="utf-8")

        report_lines = [
            f"Agent MAMA Native RTL Synthesis Report",
            f"Top Module     : {final_ir.top_module}",
            f"Mapped Gates   : {mapped_gates}",
            f"Mapped Flops   : {mapped_flops}",
            f"Mapped Latches : {mapped_latches}",
            f"Total Area     : {round(total_area, 4):.4f}",
            f"Equiv Status   : {'PASS' if equiv_passed else 'FAIL'} ({equiv_vectors_total} vectors/cycles)",
            f"Warnings       : {len(warnings)}",
            f"Errors         : {len(errors)}",
        ]
        report_text = "\n".join(report_lines) + "\n"
        report_path.write_text(report_text, encoding="utf-8")

        status_str = "PASS" if not errors else "FAIL"
        log_lines.append(f"// Synthesis Status : {status_str}")
        log_text = "\n".join(log_lines) + "\n"
        log_path.write_text(log_text, encoding="utf-8")

        status_dict: dict[str, Any] = {
            "status": status_str,
            "top_module": final_ir.top_module,
            "outdir": str(outdir),
            "gate_netlist": str(vg_path) if opts.emit_vg_files else None,
            "file_list": str(file_list_path) if opts.emit_vg_files else None,
            "log_file": str(log_path),
            "report_file": str(report_path),
            "mapped_gate_count": mapped_gates,
            "mapped_flop_count": mapped_flops,
            "mapped_latch_count": mapped_latches,
            "total_area": round(total_area, 4),
            "equiv_passed": equiv_passed,
            "equiv_vectors_tested": equiv_vectors_total,
            "warnings": tuple(warnings),
            "errors": tuple(errors),
        }

        self._last_status = status_dict
        self._last_ir = final_ir
        self._last_log = log_text
        self._last_report = report_text
        self._last_equiv_results = equiv_results
        return dict(status_dict)

    def check_synthesis(self) -> dict[str, Any]:
        """Verify latest ``run_synthesis`` completion and return Tessent status dictionary."""
        if self._last_status is None:
            raise SynthesisError(
                "No synthesis run recorded (call run_synthesis first).",
                code="SYNTH-401",
            )
        st = dict(self._last_status)
        if st.get("gate_netlist") and not Path(st["gate_netlist"]).is_file():
            st["status"] = "FAIL"
            st["errors"] = (*st.get("errors", ()), f"Missing output gate netlist: {st['gate_netlist']}")
        return st

    def report_synthesis_log(self) -> str:
        if not self._last_log:
            return "// Note: No synthesis log available."
        return self._last_log

    def write_rtl_synthesis_report(self, output_path: str | Path | None = None) -> str:
        if not self._last_report:
            raise SynthesisError("No synthesis report available (call run_synthesis first).", code="SYNTH-401")
        if output_path is not None:
            p = Path(output_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(self._last_report, encoding="utf-8")
        return self._last_report


__all__ = [
    "EquivalenceMismatch",
    "EquivalenceResult",
    "RtlReferenceSimulator",
    "SynthesisManager",
    "verify_rtl_equivalence",
]
