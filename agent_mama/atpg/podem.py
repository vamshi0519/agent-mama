"""Stage H Deterministic 5-Value PODEM / FAN ATPG Solver (Phase 54, M068).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
modules within ``agent_mama.atpg``. Must not import ``dft``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
import time
from typing import Any, Mapping, Sequence

from agent_mama.atpg.bit_parallel_sim import (
    BitParallelFaultSimulator,
    _build_comb_topo_order,
    _dff_data_pin_index,
    eval_gate_scalar,
)
from agent_mama.core.models import (
    Fault,
    FaultClass,
    FaultType,
    FlatGate,
    FlatModel,
    GateType,
    Pattern,
    PatternType,
    ScanMode,
)
from agent_mama.errors import TessentCommandError


_INF_COST: int = 10**9


# =============================================================================
# Configuration & Outcome Models
# =============================================================================


@dataclass(slots=True)
class PodemOptions:
    """PODEM / FAN deterministic ATPG resource limits and heuristics."""

    abort_limit: int = 200
    max_patterns: int = 0  # 0 = unlimited
    cpu_time_limit: float = 0.0  # 0.0 = unlimited (seconds)
    use_unique_sensitization: bool = True
    x_fill_mode: str = "random"  # random | 0 | 1 | X
    seed: int = 1
    collateral_batch_size: int = 1

    def __post_init__(self) -> None:
        self.abort_limit = int(self.abort_limit)
        self.max_patterns = int(self.max_patterns)
        self.cpu_time_limit = float(self.cpu_time_limit)
        self.x_fill_mode = self.x_fill_mode.strip().lower()
        if self.x_fill_mode == "x":
            self.x_fill_mode = "X"
        if self.abort_limit < 0:
            raise TessentCommandError("Invalid -abort_limit; must be >= 0.", code="CMD-005")
        if self.max_patterns < 0:
            raise TessentCommandError("Invalid -patterns; must be >= 0.", code="CMD-005")
        if self.cpu_time_limit < 0.0:
            raise TessentCommandError("Invalid -cpu_time; must be >= 0.", code="CMD-005")
        if self.x_fill_mode not in ("random", "0", "1", "X"):
            raise TessentCommandError(f"Invalid x_fill_mode '{self.x_fill_mode}'.", code="CMD-005")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AtpgConstraintSpec:
    """ATPG pin/internal signal constraint enforced during PODEM justification."""

    signal: str
    value: str  # "0" or "1"
    module: str | None = None

    def __post_init__(self) -> None:
        self.signal = self.signal.strip()
        self.value = str(self.value).strip().upper()
        if self.value not in ("0", "1"):
            raise TessentCommandError(
                f"Invalid ATPG constraint value '{self.value}'; expected '0' or '1'.",
                code="CMD-005",
            )


@dataclass(frozen=True, slots=True)
class ScoapMetrics:
    """Combinational SCOAP controllability (``cc0``, ``cc1``) and observability (``co``)."""

    cc0: tuple[int, ...]
    cc1: tuple[int, ...]
    co: tuple[int, ...]


@dataclass(slots=True)
class PodemFaultOutcome:
    """Per-fault solver outcome from single-fault PODEM/FAN invocation."""

    fault_id: int
    fault_class: FaultClass
    pi_assignments: dict[int, str] = field(default_factory=dict)
    dff_assignments: dict[int, str] = field(default_factory=dict)
    backtracks: int = 0
    excited: bool = False
    reason: str = ""


@dataclass(slots=True)
class PodemRunResult:
    """Aggregated deterministic ATPG / redundancy proof summary (M068)."""

    patterns: list[Pattern] = field(default_factory=list)
    detected_ds: int = 0
    redundant_re: int = 0
    untestable_au: int = 0
    aborted_uc: int = 0
    aborted_uo: int = 0
    total_backtracks: int = 0
    outcomes: list[PodemFaultOutcome] = field(default_factory=list)

    def format_summary(self) -> str:
        return (
            f"PODEM: patterns={len(self.patterns)}, DS+={self.detected_ds}, "
            f"RE={self.redundant_re}, AU={self.untestable_au}, "
            f"UC={self.aborted_uc}, UO={self.aborted_uo}, backtracks={self.total_backtracks}"
        )


# =============================================================================
# SCOAP Controllability & Observability Calculator
# =============================================================================


def compute_scoap(
    flat_model: FlatModel,
    *,
    obs_pos: Sequence[int] = (),
    obs_dff_data_srcs: Sequence[int] = (),
    fixed_values: Mapping[int, str] | None = None,
) -> ScoapMetrics:
    """Compute combinational SCOAP (CC0, CC1, CO) over ``FlatModel``."""
    fixed_values = fixed_values or {}
    n = len(flat_model.gates)
    cc0 = [_INF_COST] * n
    cc1 = [_INF_COST] * n
    co = [_INF_COST] * n

    for gid in range(n):
        g = flat_model.gates[gid]
        if gid in fixed_values:
            fv = fixed_values[gid]
            if fv == "0":
                cc0[gid], cc1[gid] = 1, _INF_COST
            elif fv == "1":
                cc0[gid], cc1[gid] = _INF_COST, 1
            continue
        if g.gate_type == GateType.TIE0:
            cc0[gid], cc1[gid] = 1, _INF_COST
        elif g.gate_type == GateType.TIE1:
            cc0[gid], cc1[gid] = _INF_COST, 1
        elif g.gate_type in (GateType.PI, GateType.DFF):
            cc0[gid] = 1
            cc1[gid] = 1

    topo_order, _ = _build_comb_topo_order(flat_model)
    for gid in topo_order:
        if gid in fixed_values:
            continue
        g = flat_model.gates[gid]
        gt = g.gate_type
        ins = [fi for fi in g.fanins if 0 <= fi < n]
        if not ins:
            continue
        if gt in (GateType.BUF, GateType.PO, GateType.ZHOLD):
            cc0[gid] = min(_INF_COST, cc0[ins[0]] + 1)
            cc1[gid] = min(_INF_COST, cc1[ins[0]] + 1)
        elif gt == GateType.INV:
            cc0[gid] = min(_INF_COST, cc1[ins[0]] + 1)
            cc1[gid] = min(_INF_COST, cc0[ins[0]] + 1)
        elif gt == GateType.AND:
            cc0[gid] = min(_INF_COST, min(cc0[fi] for fi in ins) + 1)
            cc1[gid] = min(_INF_COST, sum(cc1[fi] for fi in ins) + 1)
        elif gt == GateType.NAND:
            cc1[gid] = min(_INF_COST, min(cc0[fi] for fi in ins) + 1)
            cc0[gid] = min(_INF_COST, sum(cc1[fi] for fi in ins) + 1)
        elif gt == GateType.OR:
            cc1[gid] = min(_INF_COST, min(cc1[fi] for fi in ins) + 1)
            cc0[gid] = min(_INF_COST, sum(cc0[fi] for fi in ins) + 1)
        elif gt == GateType.NOR:
            cc0[gid] = min(_INF_COST, min(cc1[fi] for fi in ins) + 1)
            cc1[gid] = min(_INF_COST, sum(cc0[fi] for fi in ins) + 1)
        elif gt in (GateType.XOR, GateType.XNOR):
            c0, c1 = cc0[ins[0]], cc1[ins[0]]
            for fi in ins[1:]:
                nc0 = min(c0 + cc0[fi], c1 + cc1[fi])
                nc1 = min(c0 + cc1[fi], c1 + cc0[fi])
                c0, c1 = min(_INF_COST, nc0), min(_INF_COST, nc1)
            if gt == GateType.XNOR:
                c0, c1 = c1, c0
            cc0[gid] = min(_INF_COST, c0 + 1)
            cc1[gid] = min(_INF_COST, c1 + 1)
        elif gt == GateType.MUX and len(ins) >= 3:
            sel, d0, d1 = ins[0], ins[1], ins[2]
            cc0[gid] = min(_INF_COST, min(cc0[sel] + cc0[d0], cc1[sel] + cc0[d1]) + 1)
            cc1[gid] = min(_INF_COST, min(cc0[sel] + cc1[d0], cc1[sel] + cc1[d1]) + 1)
        elif gt == GateType.TSD and len(ins) >= 2:
            d, oe = ins[0], ins[1]
            cc0[gid] = min(_INF_COST, cc0[d] + cc1[oe] + 1)
            cc1[gid] = min(_INF_COST, cc1[d] + cc1[oe] + 1)
        elif gt == GateType.BUS:
            cc0[gid] = min(_INF_COST, min(cc0[fi] for fi in ins) + 1)
            cc1[gid] = min(_INF_COST, min(cc1[fi] for fi in ins) + 1)

    for pg in obs_pos:
        if 0 <= pg < n:
            co[pg] = 0
    for dg_src in obs_dff_data_srcs:
        if 0 <= dg_src < n:
            co[dg_src] = min(co[dg_src], 1)

    # Backward CO sweep
    for gid in reversed(topo_order):
        if co[gid] >= _INF_COST:
            continue
        g = flat_model.gates[gid]
        gt = g.gate_type
        ins = [fi for fi in g.fanins if 0 <= fi < n]
        base = co[gid] + 1
        if gt in (GateType.BUF, GateType.PO, GateType.INV, GateType.ZHOLD, GateType.BUS):
            for fi in ins:
                co[fi] = min(co[fi], base)
        elif gt in (GateType.AND, GateType.NAND):
            tot_1 = sum(cc1[fi] for fi in ins)
            for fi in ins:
                side = tot_1 - cc1[fi]
                co[fi] = min(co[fi], min(_INF_COST, base + side))
        elif gt in (GateType.OR, GateType.NOR):
            tot_0 = sum(cc0[fi] for fi in ins)
            for fi in ins:
                side = tot_0 - cc0[fi]
                co[fi] = min(co[fi], min(_INF_COST, base + side))
        elif gt in (GateType.XOR, GateType.XNOR):
            for fi in ins:
                side = sum(min(cc0[oj], cc1[oj]) for oj in ins if oj != fi)
                co[fi] = min(co[fi], min(_INF_COST, base + side))
        elif gt == GateType.MUX and len(ins) >= 3:
            sel, d0, d1 = ins[0], ins[1], ins[2]
            co[d0] = min(co[d0], min(_INF_COST, base + cc0[sel]))
            co[d1] = min(co[d1], min(_INF_COST, base + cc1[sel]))
            co[sel] = min(co[sel], min(_INF_COST, base + min(cc0[d0] + cc1[d1], cc1[d0] + cc0[d1])))
        elif gt == GateType.TSD and len(ins) >= 2:
            d, oe = ins[0], ins[1]
            co[d] = min(co[d], min(_INF_COST, base + cc1[oe]))
            co[oe] = min(co[oe], min(_INF_COST, base + min(cc0[d], cc1[d])))

    return ScoapMetrics(cc0=tuple(cc0), cc1=tuple(cc1), co=tuple(co))


# =============================================================================
# 5-Value Roth Evaluation & PODEM Search Kernel
# =============================================================================


def _combine_gf(g: str, f: str) -> str:
    if g == "1" and f == "0":
        return "D"
    if g == "0" and f == "1":
        return "D'"
    if g == f and g in ("0", "1"):
        return g
    return "X"


def _v5_good(v: str) -> str:
    if v in ("1", "D"):
        return "1"
    if v in ("0", "D'"):
        return "0"
    return v


def _v5_faulty(v: str) -> str:
    if v in ("1", "D'"):
        return "1"
    if v in ("0", "D"):
        return "0"
    return v


def _eval_v5_gate(gt: GateType, in_vals: Sequence[str]) -> str:
    g_out = eval_gate_scalar(gt, [_v5_good(x) for x in in_vals])
    f_out = eval_gate_scalar(gt, [_v5_faulty(x) for x in in_vals])
    return _combine_gf(g_out, f_out)


_V5_STATES: tuple[str, ...] = ("0", "1", "X", "D", "D'")
_V5_UNARY_GATES: tuple[GateType, ...] = (GateType.BUF, GateType.PO, GateType.INV, GateType.ZHOLD)
_V5_BIN_GATES: tuple[GateType, ...] = (
    GateType.AND,
    GateType.NAND,
    GateType.OR,
    GateType.NOR,
    GateType.XOR,
    GateType.XNOR,
)
_V5_UNARY_LUT: dict[GateType, dict[str, str]] = {
    gt: {a: _eval_v5_gate(gt, (a,)) for a in _V5_STATES}
    for gt in _V5_UNARY_GATES
}
_V5_BIN_LUT: dict[GateType, dict[tuple[str, str], str]] = {
    gt: {(a, b): _eval_v5_gate(gt, (a, b)) for a in _V5_STATES for b in _V5_STATES}
    for gt in _V5_BIN_GATES
}


class _SharedPodemContext:
    """Precomputed circuit topology & 5-value lookup tables shared across faults in generate()."""

    __slots__ = (
        "n_gates",
        "topo_set",
        "base_vals",
        "topo_entries",
        "obs_dff_entries",
        "obs_dff_src_to_dff",
        "controllable_all",
        "init_assign",
    )

    def __init__(
        self,
        flat_model: FlatModel,
        topo_order: Sequence[int],
        controllable_all: set[int],
        obs_dff_data_pin: Mapping[int, int],
        fixed_values: Mapping[int, str],
    ) -> None:
        n_gates = len(flat_model.gates)
        self.n_gates = n_gates
        self.topo_set = set(topo_order)
        self.controllable_all = controllable_all
        self.init_assign = {
            gid: val
            for gid, val in fixed_values.items()
            if gid in controllable_all and (val == "0" or val == "1")
        }
        base_vals = ["X"] * n_gates
        for gid in flat_model.pi_ids:
            if gid in fixed_values:
                base_vals[gid] = fixed_values[gid]
        for gid in flat_model.dff_ids:
            if gid in fixed_values:
                base_vals[gid] = fixed_values[gid]
        for gid, g in enumerate(flat_model.gates):
            gt = g.gate_type
            if gt == GateType.TIE0:
                base_vals[gid] = "0"
            elif gt == GateType.TIE1:
                base_vals[gid] = "1"
            elif gt == GateType.TIEX:
                base_vals[gid] = "X"
            elif gt in (GateType.DLAT, GateType.RAM):
                base_vals[gid] = fixed_values.get(gid, "X")
        self.base_vals = base_vals

        entries = []
        for gid in topo_order:
            g = flat_model.gates[gid]
            gt = g.gate_type
            fanins = tuple(g.fanins)
            all_valid = all(0 <= fi < n_gates for fi in fanins)
            nf = len(fanins)
            bin_lut = _V5_BIN_LUT.get(gt) if (all_valid and nf == 2) else None
            unary_lut = _V5_UNARY_LUT.get(gt) if (all_valid and nf == 1) else None
            f0 = fanins[0] if nf >= 1 else -1
            f1 = fanins[1] if nf >= 2 else -1
            f2 = fanins[2] if nf >= 3 else -1
            entries.append((gid, gt, fanins, all_valid, bin_lut, unary_lut, f0, f1, f2))
        self.topo_entries = tuple(entries)

        self.obs_dff_entries = tuple(
            (dg, dp, flat_model.gates[dg].fanins[dp])
            for dg, dp in obs_dff_data_pin.items()
            if dp < len(flat_model.gates[dg].fanins)
        )
        src_to_dff: dict[int, list[int]] = {}
        for dg, dp, src in self.obs_dff_entries:
            src_to_dff.setdefault(src, []).append(dg)
        self.obs_dff_src_to_dff = src_to_dff


def _controlling_value(gt: GateType) -> str | None:
    if gt in (GateType.AND, GateType.NAND):
        return "0"
    if gt in (GateType.OR, GateType.NOR):
        return "1"
    return None


def _non_controlling_value(gt: GateType) -> str | None:
    if gt in (GateType.AND, GateType.NAND):
        return "1"
    if gt in (GateType.OR, GateType.NOR):
        return "0"
    return None


def _gate_inversion(gt: GateType) -> bool:
    return gt in (GateType.INV, GateType.NAND, GateType.NOR, GateType.XNOR)


class _SingleFaultPodemSolver:
    """5-value recursive PODEM / FAN solver targeting one fault site."""

    def __init__(
        self,
        *,
        flat_model: FlatModel,
        fault: Fault,
        topo_order: Sequence[int],
        topo_rank: Mapping[int, int],
        scoap: ScoapMetrics,
        controllable_pis: set[int],
        controllable_dffs: set[int],
        obs_pos: Sequence[int],
        obs_dff_data_pin: Mapping[int, int],
        fixed_values: Mapping[int, str],
        abort_limit: int,
        deadline: float | None,
        use_unique_sensitization: bool,
        shared_ctx: _SharedPodemContext | None = None,
    ) -> None:
        self.fm = flat_model
        self.fault = fault
        self.topo_order = topo_order
        self.topo_rank = topo_rank
        self.scoap = scoap
        self.controllable_pis = controllable_pis
        self.controllable_dffs = controllable_dffs
        self.obs_pos = obs_pos if isinstance(obs_pos, set) else set(obs_pos)
        self.obs_dff_data_pin = obs_dff_data_pin
        self.fixed_values = fixed_values
        self.abort_limit = abort_limit
        self.deadline = deadline
        self.use_unique_sensitization = use_unique_sensitization

        self.backtracks = 0
        self.aborted = False
        self.ever_excited = False
        self.solved_pi: dict[int, str] = {}
        self.solved_dff: dict[int, str] = {}

        self.stuck_val = "0" if fault.fault_type in (FaultType.SA0, FaultType.STR) else "1"
        self.excite_val = "1" if self.stuck_val == "0" else "0"

        if shared_ctx is not None:
            self.controllable_all = shared_ctx.controllable_all
            self.obs_dff_src_to_dff = shared_ctx.obs_dff_src_to_dff
            self.n_gates = shared_ctx.n_gates
            self.assign = dict(shared_ctx.init_assign)
            self._topo_set = shared_ctx.topo_set
            self._base_vals = shared_ctx.base_vals
            self._topo_entries = shared_ctx.topo_entries
            self._obs_dff_entries = shared_ctx.obs_dff_entries
        else:
            ctx = _SharedPodemContext(
                flat_model,
                topo_order,
                controllable_pis | controllable_dffs,
                obs_dff_data_pin,
                fixed_values,
            )
            self.controllable_all = ctx.controllable_all
            self.obs_dff_src_to_dff = ctx.obs_dff_src_to_dff
            self.n_gates = ctx.n_gates
            self.assign = dict(ctx.init_assign)
            self._topo_set = ctx.topo_set
            self._base_vals = ctx.base_vals
            self._topo_entries = ctx.topo_entries
            self._obs_dff_entries = ctx.obs_dff_entries

    def solve(self) -> tuple[bool, bool, int]:
        """Run PODEM. Returns ``(found, aborted, backtracks)``."""
        ok = self._search()
        if ok:
            self.solved_pi = {g: v for g, v in self.assign.items() if g in self.controllable_pis}
            self.solved_dff = {g: v for g, v in self.assign.items() if g in self.controllable_dffs}
        return ok, self.aborted, self.backtracks

    def _compute_state(self) -> tuple[list[str], bool, bool, list[int]]:
        """Evaluate 5-value circuit under ``self.assign``.

        Returns ``(vals, detected, site_conflict, d_frontier)``.
        """
        vals = self._base_vals[:]
        for gid, val in self.assign.items():
            vals[gid] = val

        fgid = self.fault.gate_id
        fpin = self.fault.pin_index
        d_gates: list[int] = []

        # Inject D / D' directly when fault targets a PI / DFF / TIE output (outside topo_order)
        if fpin == -1 and fgid not in self._topo_set:
            v = _combine_gf(_v5_good(vals[fgid]), self.stuck_val)
            vals[fgid] = v
            if v == "D" or v == "D'":
                d_gates.append(fgid)

        fixed_values = self.fixed_values
        n_gates = self.n_gates
        for gid, gt, fanins, all_valid, bin_lut, unary_lut, f0, f1, f2 in self._topo_entries:
            if gid != fgid:
                if bin_lut is not None:
                    v = bin_lut[(vals[f0], vals[f1])]
                elif unary_lut is not None:
                    v = unary_lut[vals[f0]]
                elif gt == GateType.MUX and f2 >= 0 and all_valid:
                    sel = vals[f0]
                    if sel == "0":
                        v = vals[f1]
                    elif sel == "1":
                        v = vals[f2]
                    else:
                        v = _eval_v5_gate(gt, [vals[fi] for fi in fanins])
                else:
                    in_v5 = [vals[fi] for fi in fanins] if all_valid else [vals[fi] if 0 <= fi < n_gates else "X" for fi in fanins]
                    v = _eval_v5_gate(gt, in_v5)
            else:
                in_v5 = [vals[fi] for fi in fanins] if all_valid else [vals[fi] if 0 <= fi < n_gates else "X" for fi in fanins]
                if fpin == -1:
                    g_out = eval_gate_scalar(gt, [_v5_good(x) for x in in_v5])
                    v = _combine_gf(g_out, self.stuck_val)
                else:
                    g_out = eval_gate_scalar(gt, [_v5_good(x) for x in in_v5])
                    f_in = [
                        self.stuck_val if idx == fpin else _v5_faulty(x)
                        for idx, x in enumerate(in_v5)
                    ]
                    f_out = eval_gate_scalar(gt, f_in)
                    v = _combine_gf(g_out, f_out)

            if gid in fixed_values:
                fv = fixed_values[gid]
                if fv == "0" or fv == "1":
                    gv = _v5_good(v)
                    if (gv == "0" or gv == "1") and gv != fv:
                        return vals, False, True, []
                    if gid != fgid:
                        v = fv
            vals[gid] = v
            if v == "D" or v == "D'":
                d_gates.append(gid)

        # Check detection at POs and observable scan DFF D-pins
        for po_gid in self.obs_pos:
            pv = vals[po_gid]
            if pv == "D" or pv == "D'":
                return vals, True, False, []
        for dg, dp, src_gid in self._obs_dff_entries:
            if dg == fgid and fpin == dp:
                g_src = _v5_good(vals[src_gid])
                if g_src == self.excite_val:
                    self.ever_excited = True
                    return vals, True, False, []
                if g_src == self.stuck_val:
                    return vals, False, True, []
            else:
                sv = vals[src_gid]
                if sv == "D" or sv == "D'":
                    return vals, True, False, []

        # Excitation status & D-frontier
        if fpin == -1:
            fv_cur = vals[fgid]
            if fv_cur == "D" or fv_cur == "D'":
                self.ever_excited = True
            elif fv_cur == self.stuck_val:
                return vals, False, True, []
        else:
            tg = self.fm.gates[fgid]
            if fpin < len(tg.fanins):
                src = tg.fanins[fpin]
                if vals[src] == self.stuck_val:
                    return vals, False, True, []
                if tg.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM):
                    if vals[src] == self.excite_val:
                        self.ever_excited = True
                else:
                    fv_cur = vals[fgid]
                    if fv_cur == "D" or fv_cur == "D'":
                        self.ever_excited = True
                    elif fv_cur == "0" or fv_cur == "1":
                        # Fault site masked completely by already-assigned side inputs!
                        if vals[src] == self.excite_val:
                            return vals, False, True, []

        if not d_gates:
            return vals, False, False, []

        gates = self.fm.gates
        d_front_set: set[int] = set()
        for dg in d_gates:
            for fo in gates[dg].fanouts:
                if vals[fo] == "X" and fo in self._topo_set:
                    d_front_set.add(fo)
        d_frontier = sorted(d_front_set, key=self.topo_rank.__getitem__)

        return vals, False, False, d_frontier

    def _x_path_exists(self, vals: Sequence[str], d_frontier: Sequence[int]) -> bool:
        """Return True if at least one D-frontier gate can reach an observation endpoint via X/D/D'."""
        if not d_frontier:
            return False
        seen: set[int] = set(d_frontier)
        stack = list(d_frontier)
        while stack:
            cur = stack.pop()
            if cur in self.obs_pos or cur in self.obs_dff_src_to_dff:
                return True
            for fo in self.fm.gates[cur].fanouts:
                if fo in self.obs_pos:
                    if vals[fo] in ("X", "D", "D'"):
                        return True
                    continue
                if fo in self.obs_dff_src_to_dff and vals[cur] in ("X", "D", "D'"):
                    return True
                if fo < self.n_gates and fo not in seen and vals[fo] in ("X", "D", "D'"):
                    seen.add(fo)
                    stack.append(fo)
        return False

    def _get_objective(self, vals: Sequence[str], d_frontier: Sequence[int]) -> tuple[int, str] | None:
        fgid = self.fault.gate_id
        fpin = self.fault.pin_index

        if fpin == -1:
            if vals[fgid] not in ("D", "D'"):
                return (fgid, self.excite_val)
        else:
            tg = self.fm.gates[fgid]
            src = tg.fanins[fpin]
            if vals[src] not in (self.excite_val, "D", "D'"):
                return (src, self.excite_val)
            # Src is excited, ensure combinational target gate sensitizes through fpin
            if tg.gate_type not in (GateType.DFF, GateType.DLAT, GateType.RAM) and vals[fgid] not in ("D", "D'"):
                sens_obj = self._pick_sensitizing_input(tg, fpin, vals)
                if sens_obj is not None:
                    return sens_obj
                return None

        if not d_frontier or not self._x_path_exists(vals, d_frontier):
            return None

        # FAN unique sensitization: if single D-frontier gate, force unassigned non-controlling side input
        if self.use_unique_sensitization and len(d_frontier) == 1:
            dgate = self.fm.gates[d_frontier[0]]
            nc = _non_controlling_value(dgate.gate_type)
            unassigned = [fi for fi in dgate.fanins if vals[fi] == "X"]
            if nc is not None and unassigned:
                # Pick hardest-to-justify side input first to detect conflicts early
                target_in = max(
                    unassigned,
                    key=lambda g: self.scoap.cc0[g] if nc == "0" else self.scoap.cc1[g],
                )
                return (target_in, nc)

        # Standard SCOAP-guided D-frontier selection (lowest observability cost CO)
        ordered_df = sorted(d_frontier, key=lambda g: self.scoap.co[g])
        for dg_id in ordered_df:
            dgate = self.fm.gates[dg_id]
            nc = _non_controlling_value(dgate.gate_type)
            unassigned = [fi for fi in dgate.fanins if vals[fi] == "X"]
            if not unassigned:
                continue
            if nc is not None:
                best_in = min(
                    unassigned,
                    key=lambda g: self.scoap.cc0[g] if nc == "0" else self.scoap.cc1[g],
                )
                return (best_in, nc)
            # XOR / XNOR / MUX / TSD / BUS: pick easiest known polarity on unassigned control/side input
            best_in = min(unassigned, key=lambda g: min(self.scoap.cc0[g], self.scoap.cc1[g]))
            if dgate.gate_type == GateType.TSD and len(dgate.fanins) >= 2 and dgate.fanins[1] == best_in:
                return (best_in, "1")
            pref = "0" if self.scoap.cc0[best_in] <= self.scoap.cc1[best_in] else "1"
            return (best_in, pref)

        return None

    def _pick_sensitizing_input(self, gate: FlatGate, fault_pin_pos: int, vals: Sequence[str]) -> tuple[int, str] | None:
        nc = _non_controlling_value(gate.gate_type)
        unassigned = [
            fi
            for idx, fi in enumerate(gate.fanins)
            if idx != fault_pin_pos and vals[fi] == "X"
        ]
        if not unassigned:
            return None
        if nc is not None:
            best_in = min(
                unassigned,
                key=lambda g: self.scoap.cc0[g] if nc == "0" else self.scoap.cc1[g],
            )
            return (best_in, nc)
        if gate.gate_type == GateType.TSD and fault_pin_pos == 0 and len(gate.fanins) >= 2 and vals[gate.fanins[1]] == "X":
            return (gate.fanins[1], "1")
        best_in = min(unassigned, key=lambda g: min(self.scoap.cc0[g], self.scoap.cc1[g]))
        pref = "0" if self.scoap.cc0[best_in] <= self.scoap.cc1[best_in] else "1"
        return (best_in, pref)

    def _backtrace(self, obj_gid: int, obj_val: str, vals: Sequence[str]) -> tuple[int, str] | None:
        """Trace ``(obj_gid, obj_val)`` back to an unassigned ``PI`` or ``PPI``."""
        cur = obj_gid
        val = obj_val
        visited: set[int] = set()

        while cur not in self.controllable_all:
            if cur in visited or cur < 0 or cur >= self.n_gates:
                return None
            visited.add(cur)
            g = self.fm.gates[cur]
            gt = g.gate_type
            if gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.PI, GateType.DFF, GateType.DLAT, GateType.RAM):
                return None

            cval = _controlling_value(gt)
            if _gate_inversion(gt):
                val = "0" if val == "1" else "1"

            unassigned = [fi for fi in g.fanins if 0 <= fi < self.n_gates and vals[fi] == "X"]
            if not unassigned:
                return None

            # After removing optional output inversion, ``val`` is the required input-side value
            need_val_after_inv = val
            # Determine whether ALL inputs are required or ANY input suffices (AND=1 needs all, AND=0 needs any)
            if gt == GateType.MUX and len(g.fanins) >= 3:
                sel, d0, d1 = g.fanins[0], g.fanins[1], g.fanins[2]
                if vals[sel] == "X":
                    cur = sel
                    val = "0" if self.scoap.cc0[sel] + self.scoap.cc0[d0] <= self.scoap.cc1[sel] + self.scoap.cc0[d1] else "1"
                elif vals[sel] in ("0", "D'") and vals[d0] == "X":
                    cur = d0
                elif vals[sel] in ("1", "D") and vals[d1] == "X":
                    cur = d1
                else:
                    return None
                continue

            if gt in (GateType.XOR, GateType.XNOR):
                cur = min(unassigned, key=lambda gid: min(self.scoap.cc0[gid], self.scoap.cc1[gid]))
                val = "0" if self.scoap.cc0[cur] <= self.scoap.cc1[cur] else "1"
                continue

            if gt == GateType.TSD and len(g.fanins) >= 2:
                if vals[g.fanins[1]] == "X":
                    cur, val = g.fanins[1], "1"
                elif vals[g.fanins[0]] == "X":
                    cur = g.fanins[0]
                else:
                    return None
                continue

            if cval is not None:
                # For controlling target (AND->0, OR->1), any easiest input suffices;
                # for non-controlling (AND->1, OR->0), pick hardest unassigned input first!
                if need_val_after_inv == cval:
                    cur = min(unassigned, key=lambda gid: self.scoap.cc0[gid] if val == "0" else self.scoap.cc1[gid])
                else:
                    cur = max(unassigned, key=lambda gid: self.scoap.cc0[gid] if val == "0" else self.scoap.cc1[gid])
            else:
                cur = min(unassigned, key=lambda gid: self.scoap.cc0[gid] if val == "0" else self.scoap.cc1[gid])

        if cur in self.assign:
            return None
        return (cur, val)

    def _search(self) -> bool:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.aborted = True
            return False

        vals, detected, conflict, d_frontier = self._compute_state()
        if detected:
            return True
        if conflict:
            return False

        # If fault is already excited on D-frontier, ensure X-path still exists
        if self.fault.pin_index == -1 and vals[self.fault.gate_id] in ("D", "D'"):
            if not self._x_path_exists(vals, d_frontier):
                return False

        obj = self._get_objective(vals, d_frontier)
        if obj is None:
            return False

        bt = self._backtrace(obj[0], obj[1], vals)
        if bt is None:
            return False

        pi_gid, pi_val = bt
        alt_val = "1" if pi_val == "0" else "0"

        # Primary choice
        self.assign[pi_gid] = pi_val
        if self._search():
            return True
        del self.assign[pi_gid]

        if self.aborted:
            return False

        self.backtracks += 1
        if self.backtracks > self.abort_limit:
            self.aborted = True
            return False

        # Alternate choice
        self.assign[pi_gid] = alt_val
        if self._search():
            return True
        del self.assign[pi_gid]

        return False


# =============================================================================
# PODEM Generator & Redundancy Prover
# =============================================================================


class PodemGenerator:
    """5-value PODEM / FAN deterministic pattern generator & redundancy prover (M068)."""

    def __init__(self, options: PodemOptions | None = None) -> None:
        self.options = options or PodemOptions()

    def generate(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        *,
        scan_modes: Sequence[ScanMode] = (),
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        tied_pi_values: Mapping[str, str] | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        clock_off_states: Mapping[str, str] | None = None,
        has_atpg_constraints: bool = False,
        has_cell_constraints: bool = False,
        simulator: BitParallelFaultSimulator | None = None,
        start_pattern_id: int = 0,
        prove_only: bool = False,
        sequential_pending: bool = False,
    ) -> PodemRunResult:
        """Solve remaining ``ND`` faults deterministically or prove ``RE`` / ``AU`` / ``UC`` / ``UO``."""
        res = PodemRunResult()
        if not flat_model.gates:
            return res

        sim = simulator or BitParallelFaultSimulator()
        eff_pi = tuple(pi_order) if pi_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
        )
        eff_po = tuple(po_order) if po_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
        )

        # Map controllable PIs and scan DFFs
        pi_ids = [int(g) for g in flat_model.pi_ids]
        dff_chain_loc: dict[int, tuple[str, int]] = {}
        scan_dffs: list[int] = []
        for sm in scan_modes:
            for ch in sm.chains:
                for pos, dg in enumerate(ch.element_gate_ids):
                    dff_chain_loc[dg] = (ch.name, pos)
                    if dg not in scan_dffs:
                        scan_dffs.append(dg)
        if not scan_dffs and not scan_modes and not sequential_pending:
            scan_dffs = [int(g) for g in flat_model.dff_ids]

        obs_pos = [int(g) for g in flat_model.po_ids]
        obs_dff_dp: dict[int, int] = {}
        obs_dff_srcs: list[int] = []
        for dg in scan_dffs:
            dp = _dff_data_pin_index(flat_model, dg)
            if dp >= 0:
                obs_dff_dp[dg] = dp
                obs_dff_srcs.append(flat_model.gates[dg].fanins[dp])

        # Merge fixed signals (clocks off, tied PIs/gates)
        fixed_all: dict[int, str] = dict(tied_gate_values or {})
        fixed_unconstrained: dict[int, str] = {}
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                fixed_all[g.gate_id] = "0"
                fixed_unconstrained[g.gate_id] = "0"
            elif g.gate_type == GateType.TIE1:
                fixed_all[g.gate_id] = "1"
                fixed_unconstrained[g.gate_id] = "1"

        pi_name_to_gid: dict[str, int] = {}
        for gid in pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = gid
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = gid

        for pname, pval in dict(clock_off_states or {}).items():
            gid = pi_name_to_gid.get(pname)
            if gid is not None and str(pval) in ("0", "1"):
                fixed_all[gid] = str(pval)
                fixed_unconstrained[gid] = str(pval)

        for pname, pval in dict(tied_pi_values or {}).items():
            gid = pi_name_to_gid.get(pname)
            if gid is not None and str(pval) in ("0", "1"):
                fixed_all[gid] = str(pval)

        topo_order, topo_rank = _build_comb_topo_order(flat_model)
        scoap = compute_scoap(
            flat_model,
            obs_pos=obs_pos,
            obs_dff_data_srcs=obs_dff_srcs,
            fixed_values=fixed_all,
        )

        controllable_pis = set(pi_ids) - set(fixed_all)
        controllable_dffs = set(scan_dffs) - set(fixed_all)
        rng = random.Random(self.options.seed)
        deadline = (
            time.monotonic() + self.options.cpu_time_limit
            if self.options.cpu_time_limit > 0.0
            else None
        )

        targets = [
            f
            for f in faults
            if (f.fault_class in (FaultClass.ND, FaultClass.UC, FaultClass.UO) if prove_only else f.fault_class == FaultClass.ND)
        ]

        pending_cubes: list[tuple[Fault, Pattern]] = []
        next_pid = start_pattern_id
        chains_in_order = [ch for sm in scan_modes for ch in sm.chains]

        def _flush_pending() -> None:
            if not pending_cubes:
                return
            pats = [p for _, p in pending_cubes]
            sim.populate_expected_responses(
                flat_model,
                pats,
                pi_order=eff_pi,
                po_order=eff_po,
                scan_modes=scan_modes,
                tied_gate_values=fixed_all,
            )
            sim_res = sim.simulate(
                flat_model,
                faults,
                pats,
                pi_order=eff_pi,
                scan_modes=scan_modes,
                tied_gate_values=fixed_all,
            )
            res.detected_ds += sim_res.newly_detected_ds
            res.patterns.extend(pats)
            pending_cubes.clear()

        shared_ctx = _SharedPodemContext(
            flat_model,
            topo_order,
            controllable_pis | controllable_dffs,
            obs_dff_dp,
            fixed_all,
        )
        obs_pos_set = set(obs_pos)
        for fault in targets:
            # Skip fault already collaterally dropped by earlier batch OR pending cube simulation
            if pending_cubes and len(pending_cubes) >= self.options.collateral_batch_size:
                _flush_pending()
            if fault.fault_class == FaultClass.DS:
                continue
            if self.options.max_patterns > 0 and (len(res.patterns) + len(pending_cubes)) >= self.options.max_patterns:
                break
            if fault.fault_type not in (FaultType.SA0, FaultType.SA1):
                continue

            solver = _SingleFaultPodemSolver(
                flat_model=flat_model,
                fault=fault,
                topo_order=topo_order,
                topo_rank=topo_rank,
                scoap=scoap,
                controllable_pis=controllable_pis,
                controllable_dffs=controllable_dffs,
                obs_pos=obs_pos_set,
                obs_dff_data_pin=obs_dff_dp,
                fixed_values=fixed_all,
                abort_limit=self.options.abort_limit,
                deadline=deadline,
                use_unique_sensitization=self.options.use_unique_sensitization,
                shared_ctx=shared_ctx,
            )
            found, aborted, bts = solver.solve()
            res.total_backtracks += bts

            if found:
                if prove_only:
                    res.outcomes.append(
                        PodemFaultOutcome(
                            fault_id=fault.fault_id,
                            fault_class=fault.fault_class,
                            pi_assignments=solver.solved_pi,
                            dff_assignments=solver.solved_dff,
                            backtracks=bts,
                            excited=True,
                            reason="testable",
                        )
                    )
                    continue

                # Check if pending_cubes has yet to run; if remaining fault wasn't dropped, emit cube
                pat = self._cube_to_pattern(
                    pattern_id=next_pid,
                    flat_model=flat_model,
                    pi_order=eff_pi,
                    chains=chains_in_order,
                    scan_dffs=scan_dffs,
                    fixed_all=fixed_all,
                    solved_pi=solver.solved_pi,
                    solved_dff=solver.solved_dff,
                    rng=rng,
                )
                next_pid += 1
                pending_cubes.append((fault, pat))
                res.outcomes.append(
                    PodemFaultOutcome(
                        fault_id=fault.fault_id,
                        fault_class=FaultClass.DS,
                        pi_assignments=solver.solved_pi,
                        dff_assignments=solver.solved_dff,
                        backtracks=bts,
                        excited=True,
                        reason="detected",
                    )
                )
                # Flush immediately when collateral batch limit reached, or single-cube at small targets
                if len(pending_cubes) >= self.options.collateral_batch_size:
                    _flush_pending()
            elif aborted:
                fcls = FaultClass.UO if solver.ever_excited else FaultClass.UC
                fault.fault_class = fcls
                if fcls == FaultClass.UO:
                    res.aborted_uo += fault.equivalent_count
                else:
                    res.aborted_uc += fault.equivalent_count
                res.outcomes.append(
                    PodemFaultOutcome(
                        fault_id=fault.fault_id,
                        fault_class=fcls,
                        backtracks=bts,
                        excited=solver.ever_excited,
                        reason="abort_limit_exceeded",
                    )
                )
            else:
                # Unsatisfiable search space: distinguish ATPG constraints (AU.*) vs true structural redundancy (RE)
                is_au = False
                if has_atpg_constraints or has_cell_constraints or bool(tied_pi_values):
                    unc_solver = _SingleFaultPodemSolver(
                        flat_model=flat_model,
                        fault=fault,
                        topo_order=topo_order,
                        topo_rank=topo_rank,
                        scoap=compute_scoap(
                            flat_model,
                            obs_pos=obs_pos,
                            obs_dff_data_srcs=obs_dff_srcs,
                            fixed_values=fixed_unconstrained,
                        ),
                        controllable_pis=set(pi_ids) - set(fixed_unconstrained),
                        controllable_dffs=set(scan_dffs) - set(fixed_unconstrained),
                        obs_pos=obs_pos,
                        obs_dff_data_pin=obs_dff_dp,
                        fixed_values=fixed_unconstrained,
                        abort_limit=self.options.abort_limit,
                        deadline=deadline,
                        use_unique_sensitization=self.options.use_unique_sensitization,
                    )
                    unc_found, _, _ = unc_solver.solve()
                    is_au = unc_found

                if is_au:
                    fcls = FaultClass.AU_CC if has_cell_constraints else FaultClass.AU_PC
                    fault.fault_class = fcls
                    res.untestable_au += fault.equivalent_count
                    res.outcomes.append(
                        PodemFaultOutcome(
                            fault_id=fault.fault_id,
                            fault_class=fcls,
                            backtracks=bts,
                            excited=solver.ever_excited,
                            reason="blocked_by_atpg_constraints",
                        )
                    )
                elif not sequential_pending:
                    fault.fault_class = FaultClass.RE
                    res.redundant_re += fault.equivalent_count
                    res.outcomes.append(
                        PodemFaultOutcome(
                            fault_id=fault.fault_id,
                            fault_class=FaultClass.RE,
                            backtracks=bts,
                            excited=solver.ever_excited,
                            reason="proven_redundant",
                        )
                    )

        if pending_cubes and not prove_only:
            _flush_pending()

        return res

    def _cube_to_pattern(
        self,
        *,
        pattern_id: int,
        flat_model: FlatModel,
        pi_order: Sequence[str],
        chains: Sequence[Any],
        scan_dffs: Sequence[int],
        fixed_all: Mapping[int, str],
        solved_pi: Mapping[int, str],
        solved_dff: Mapping[int, str],
        rng: random.Random,
    ) -> Pattern:
        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = gid
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = gid

        def _fill_bit() -> str:
            if self.options.x_fill_mode == "0":
                return "0"
            if self.options.x_fill_mode == "1":
                return "1"
            if self.options.x_fill_mode == "X":
                return "X"
            return rng.choice(("0", "1"))

        pi_chars: list[str] = []
        for pname in pi_order:
            gid = pi_name_to_gid.get(pname)
            if gid is not None and gid in solved_pi:
                pi_chars.append(solved_pi[gid])
            elif gid is not None and gid in fixed_all and fixed_all[gid] in ("0", "1"):
                pi_chars.append(fixed_all[gid])
            else:
                pi_chars.append(_fill_bit())

        scan_loads: dict[str, str] = {}
        chains_with_elems = [ch for ch in chains if len(ch.element_gate_ids) > 0]
        if chains_with_elems:
            for ch in chains_with_elems:
                bits = []
                for gid in ch.element_gate_ids:
                    if gid in solved_dff:
                        bits.append(solved_dff[gid])
                    elif gid in fixed_all and fixed_all[gid] in ("0", "1"):
                        bits.append(fixed_all[gid])
                    else:
                        bits.append(_fill_bit())
                scan_loads[ch.name] = "".join(bits)
        else:
            for dg in scan_dffs:
                if dg in solved_dff:
                    scan_loads[f"dff_{dg}"] = solved_dff[dg]
                elif dg in fixed_all and fixed_all[dg] in ("0", "1"):
                    scan_loads[f"dff_{dg}"] = fixed_all[dg]

        return Pattern(
            pattern_id=pattern_id,
            pattern_type=PatternType.BASIC_SCAN,
            pi_values="".join(pi_chars),
            scan_loads=scan_loads,
            cycles=1,
            comment="PODEM deterministic test vector",
        )


__all__ = [
    "AtpgConstraintSpec",
    "PodemFaultOutcome",
    "PodemGenerator",
    "PodemOptions",
    "PodemRunResult",
    "ScoapMetrics",
    "compute_scoap",
]
