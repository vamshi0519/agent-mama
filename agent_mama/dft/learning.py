"""Static Learning & Implication / Blocked-Cone Analyzer (Tessent Ch. 3).

Stage F Phase 36 (Milestone M046) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): imports Python stdlib, Layer 0
(``agent_mama.errors``), and Layer 1 (``agent_mama.core.models``) only.
Must not import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    FlatGate,
    FlatModel,
    GateType,
    SEQUENTIAL_GATE_TYPES,
)
from agent_mama.errors import DrcViolationError, TessentCommandError

_VALID_LEARN_REPORT_FLAGS: frozenset[str] = frozenset(
    {
        "all",
        "none",
        "equivalence",
        "logic_behavior",
        "implications",
        "forbidden_values",
        "dominance",
        "constrained_gates",
        "blocked_gates",
    }
)


@dataclass(frozen=True, slots=True)
class ImplicationEdge:
    """Learned static logic implication ``source_gate=source_val -> target_gate=target_val``."""

    source_gate: int
    source_val: str
    target_gate: int
    target_val: str
    kind: str = "direct"  # direct | contrapositive | backward


@dataclass(frozen=True, slots=True)
class EquivalenceClass:
    """Group of gates proven functionally equivalent or inverse-equivalent."""

    class_id: int
    root_gate: int
    members: tuple[tuple[int, bool], ...]  # (gate_id, is_inverted_vs_root)


@dataclass(slots=True)
class GateLearnInfo:
    """Per-gate static learning classification summary."""

    gate_id: int
    constant_val: str | None = None
    is_tied: bool = False
    is_constrained: bool = False
    forbidden_values: tuple[str, ...] = ()
    is_blocked: bool = False
    blocked_reason: str | None = None
    dominators: tuple[int, ...] = ()


@dataclass(slots=True)
class LearningOptions:
    """Options controlling ``set_static_learning`` and ``set_learn_report``."""

    enabled: bool = True
    max_depth: int = 16
    discover_equivalence: bool = True
    discover_implications: bool = True
    discover_dominance: bool = True
    report_flags: frozenset[str] = field(default_factory=lambda: frozenset({"all"}))


@dataclass(slots=True)
class LearningResult:
    """Complete output of Tessent Ch. 3 static circuit learning prior to DRC & ATPG (M046)."""

    gate_count: int
    tied_signals: dict[int, str] = field(default_factory=dict)
    input_constraints: dict[int, str] = field(default_factory=dict)
    cell_constraints: dict[int, str] = field(default_factory=dict)
    constant_gates: dict[int, str] = field(default_factory=dict)
    equivalence_classes: list[EquivalenceClass] = field(default_factory=list)
    implications: list[ImplicationEdge] = field(default_factory=list)
    forbidden_values: dict[int, tuple[str, ...]] = field(default_factory=dict)
    dominators: dict[int, tuple[int, ...]] = field(default_factory=dict)
    constrained_cones: set[int] = field(default_factory=set)
    forbidden_cones: set[int] = field(default_factory=set)
    blocked_cones: set[int] = field(default_factory=set)
    gate_info: dict[int, GateLearnInfo] = field(default_factory=dict)

    def format_report(self, report_flags: frozenset[str] | None = None) -> str:
        """Render a filtered Tessent-compatible ``report_learning`` summary."""
        flags = report_flags if report_flags is not None else frozenset({"all"})
        if "none" in flags:
            return "// Static learning reporting disabled (none)."
        show_all = "all" in flags
        lines: list[str] = [
            f"// Static Learning Summary: gates={self.gate_count}, "
            f"constants={len(self.constant_gates)}, tied={len(self.tied_signals)}, "
            f"constrained={len(self.constrained_cones)}, eq_classes={len(self.equivalence_classes)}, "
            f"implications={len(self.implications)}, forbidden={len(self.forbidden_values)}, "
            f"blocked={len(self.blocked_cones)}"
        ]
        if show_all or "constrained_gates" in flags or "logic_behavior" in flags:
            lines.append(
                f"  Tied signals ({len(self.tied_signals)}): {dict(sorted(self.tied_signals.items()))}"
            )
            lines.append(
                f"  Constrained cones ({len(self.constrained_cones)}): {sorted(self.constrained_cones)}"
            )
        if show_all or "equivalence" in flags:
            lines.append(f"  Equivalence classes: {len(self.equivalence_classes)}")
            for eq in self.equivalence_classes[:10]:
                lines.append(f"    EC{eq.class_id} root={eq.root_gate}: members={list(eq.members)}")
        if show_all or "implications" in flags:
            lines.append(f"  Implications: {len(self.implications)}")
            for imp in self.implications[:15]:
                lines.append(
                    f"    g{imp.source_gate}={imp.source_val} -> g{imp.target_gate}={imp.target_val} ({imp.kind})"
                )
        if show_all or "forbidden_values" in flags:
            lines.append(f"  Forbidden values ({len(self.forbidden_values)}): {dict(sorted(self.forbidden_values.items()))}")
        if show_all or "dominance" in flags:
            lines.append(f"  Dominator relations: {len(self.dominators)} gate(s)")
        if show_all or "blocked_gates" in flags:
            lines.append(f"  Blocked cones ({len(self.blocked_cones)}): {sorted(self.blocked_cones)}")
        return "\n".join(lines)


# =============================================================================
# 4-Value Gate Evaluation & Constraint Helpers
# =============================================================================


def _inv_bit(val: str) -> str:
    if val == "0":
        return "1"
    if val == "1":
        return "0"
    return "X"


def _eval_4val_gate(gate: FlatGate, in_vals: Sequence[str]) -> str:
    gt = gate.gate_type
    if gt == GateType.TIE0:
        return "0"
    if gt == GateType.TIE1:
        return "1"
    if gt == GateType.TIEX:
        return "X"
    if gt == GateType.PI:
        return "X"
    if gt == GateType.PO:
        return in_vals[0] if in_vals else "X"
    if gt == GateType.BUF:
        return in_vals[0] if in_vals else "X"
    if gt == GateType.INV:
        return _inv_bit(in_vals[0] if in_vals else "X")
    if gt in (GateType.AND, GateType.NAND):
        if "0" in in_vals:
            res = "0"
        elif in_vals and all(v == "1" for v in in_vals):
            res = "1"
        else:
            res = "X"
        return _inv_bit(res) if gt == GateType.NAND else res
    if gt in (GateType.OR, GateType.NOR):
        if "1" in in_vals:
            res = "1"
        elif in_vals and all(v == "0" for v in in_vals):
            res = "0"
        else:
            res = "X"
        return _inv_bit(res) if gt == GateType.NOR else res
    if gt in (GateType.XOR, GateType.XNOR):
        if not in_vals or any(v not in ("0", "1") for v in in_vals):
            return "X"
        parity = sum(1 for v in in_vals if v == "1") & 1
        res = str(parity)
        return _inv_bit(res) if gt == GateType.XNOR else res
    if gt == GateType.MUX and len(in_vals) >= 3:
        sel, d0, d1 = in_vals[0], in_vals[1], in_vals[2]
        if sel == "0":
            return d0
        if sel == "1":
            return d1
        if d0 == d1 and d0 in ("0", "1"):
            return d0
        return "X"
    if gt == GateType.TSD and len(in_vals) >= 2:
        data, oe = in_vals[0], in_vals[1]
        if oe == "0":
            return "Z"
        if oe == "1":
            return data
        return "X"
    if gt == GateType.BUS:
        active = [v for v in in_vals if v != "Z"]
        if not active:
            return "Z"
        uniq = set(active)
        if len(uniq) == 1 and next(iter(uniq)) in ("0", "1"):
            return next(iter(uniq))
        return "X"
    if gt == GateType.ZHOLD:
        return in_vals[0] if (in_vals and in_vals[0] in ("0", "1")) else "X"
    return "X"


def _backward_unique_implications(gate: FlatGate, target_val: str, cur_vals: Mapping[int, str] | list[str]) -> list[tuple[int, str]]:
    """Deduce uniquely forced fanin values given ``gate = target_val`` (0 or 1)."""
    if target_val not in ("0", "1") or not gate.fanins:
        return []
    gt = gate.gate_type
    out: list[tuple[int, str]] = []
    get_v = cur_vals.__getitem__ if isinstance(cur_vals, list) else (lambda k: cur_vals.get(k, "X"))
    if gt in (GateType.BUF, GateType.PO):
        out.append((gate.fanins[0], target_val))
    elif gt == GateType.INV:
        out.append((gate.fanins[0], _inv_bit(target_val)))
    elif (gt == GateType.AND and target_val == "1") or (gt == GateType.NAND and target_val == "0"):
        for fi in gate.fanins:
            out.append((fi, "1"))
    elif (gt == GateType.OR and target_val == "0") or (gt == GateType.NOR and target_val == "1"):
        for fi in gate.fanins:
            out.append((fi, "0"))
    elif (gt == GateType.AND and target_val == "0") or (gt == GateType.NAND and target_val == "1"):
        # If all but one fanin are known "1", the lone remaining fanin must be "0".
        non_one = [fi for fi in gate.fanins if get_v(fi) != "1"]
        if len(non_one) == 1:
            out.append((non_one[0], "0"))
    elif (gt == GateType.OR and target_val == "1") or (gt == GateType.NOR and target_val == "0"):
        non_zero = [fi for fi in gate.fanins if get_v(fi) != "0"]
        if len(non_zero) == 1:
            out.append((non_zero[0], "1"))
    elif gt in (GateType.XOR, GateType.XNOR):
        unknown = [fi for fi in gate.fanins if get_v(fi) not in ("0", "1")]
        if len(unknown) == 1:
            known_par = sum(1 for fi in gate.fanins if fi != unknown[0] and get_v(fi) == "1") & 1
            desired = int(target_val) ^ (1 if gt == GateType.XNOR else 0)
            out.append((unknown[0], str(desired ^ known_par)))
    return out


def _resolve_gate_target(flat_model: FlatModel, name: str) -> int | None:
    if name in flat_model.hier_to_gate_id:
        return flat_model.hier_to_gate_id[name]
    for g in flat_model.gates:
        if g.name == name or g.hier_instance == name or g.hier_pin == name:
            return g.gate_id
    return None


def _propagate_constants(
    flat_model: FlatModel,
    seeds: Mapping[int, str],
) -> tuple[dict[int, str], set[tuple[int, str]]]:
    """Fixed-point forward + backward combinational propagation; also detects conflicts."""
    gates = flat_model.gates
    vals: list[str] = ["X"] * len(gates)
    assigned: list[int] = []
    for k, v in seeds.items():
        if vals[k] == "X":
            assigned.append(k)
        vals[k] = v
    conflicts: set[tuple[int, str]] = set()
    q: deque[int] = deque(seeds.keys())

    while q:
        gid = q.popleft()
        g = gates[gid]
        # Forward update to fanouts
        for fo in g.fanouts:
            fg = gates[fo]
            if fg.gate_type in SEQUENTIAL_GATE_TYPES:
                continue
            eval_v = _eval_4val_gate(fg, [vals[fi] for fi in fg.fanins])
            if eval_v in ("0", "1"):
                prev = vals[fo]
                if prev != "X" and prev != eval_v:
                    conflicts.add((fo, eval_v))
                elif prev == "X":
                    vals[fo] = eval_v
                    assigned.append(fo)
                    q.append(fo)

        # Backward unique justification if g has a known 0/1 value
        cur_v = vals[gid]
        if cur_v in ("0", "1") and g.gate_type not in SEQUENTIAL_GATE_TYPES and g.gate_type != GateType.PI:
            for bf, bv in _backward_unique_implications(g, cur_v, vals):
                prev = vals[bf]
                if prev != "X" and prev != bv:
                    conflicts.add((bf, bv))
                elif prev == "X":
                    vals[bf] = bv
                    assigned.append(bf)
                    q.append(bf)
    return {gid: vals[gid] for gid in assigned if vals[gid] != "X"}, conflicts


# =============================================================================
# Blocked-Edge Helper & Dominance Solver
# =============================================================================


def _is_input_edge_blocked(
    fanin_gid: int,
    fanin_pos: int,
    gate: FlatGate,
    constants: Mapping[int, str],
) -> str | None:
    """Return blocking reason string if ``fanin_gid`` is completely masked by side inputs on ``gate``."""
    gt = gate.gate_type
    if gt in (GateType.AND, GateType.NAND):
        for idx, other in enumerate(gate.fanins):
            if idx != fanin_pos and constants.get(other) == "0":
                return f"controlling 0 on {gt.value} '{gate.name}' sibling g{other}"
    elif gt in (GateType.OR, GateType.NOR):
        for idx, other in enumerate(gate.fanins):
            if idx != fanin_pos and constants.get(other) == "1":
                return f"controlling 1 on {gt.value} '{gate.name}' sibling g{other}"
    elif gt == GateType.MUX and len(gate.fanins) >= 3:
        sel_val = constants.get(gate.fanins[0])
        if sel_val == "0" and fanin_pos == 2:
            return f"MUX '{gate.name}' select fixed to 0 (blocks d1)"
        if sel_val == "1" and fanin_pos == 1:
            return f"MUX '{gate.name}' select fixed to 1 (blocks d0)"
    elif gt == GateType.TSD and len(gate.fanins) >= 2:
        if fanin_pos == 0 and constants.get(gate.fanins[1]) == "0":
            return f"TSD '{gate.name}' output enable fixed to 0"
    return None


# =============================================================================
# StaticLearningEngine
# =============================================================================


class StaticLearningEngine:
    """Tessent Ch. 3 static learning engine over flattened primitive ``FlatModel``."""

    def __init__(self, *, options: LearningOptions | None = None) -> None:
        self.options = options or LearningOptions()

    def set_learn_report(self, flags: Sequence[str] | str) -> frozenset[str]:
        items = [flags] if isinstance(flags, str) else list(flags)
        norm = frozenset(it.strip().lower() for it in items if it.strip())
        invalid = norm - _VALID_LEARN_REPORT_FLAGS
        if invalid:
            raise TessentCommandError(
                f"Invalid learn report flag(s): {', '.join(sorted(invalid))}. "
                f"Allowed: {', '.join(sorted(_VALID_LEARN_REPORT_FLAGS))}.",
                code="CMD-005",
            )
        self.options.report_flags = norm or frozenset({"all"})
        return self.options.report_flags

    def analyze(
        self,
        flat_model: FlatModel,
        *,
        tied_signals: Mapping[str, str] | None = None,
        input_constraints: Mapping[str, str] | None = None,
        cell_constraints: Mapping[str, str] | None = None,
        options: LearningOptions | None = None,
    ) -> LearningResult:
        """Run full 6-stage static learning on ``flat_model`` (Milestone M046)."""
        opts = options or self.options
        flat_model.rebuild_fanouts()

        # ---------------- Stage 1: Tied & Constrained Constant Propagation ----------------
        tied_seeds: dict[int, str] = {}
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                tied_seeds[g.gate_id] = "0"
            elif g.gate_type == GateType.TIE1:
                tied_seeds[g.gate_id] = "1"

        for name, val in (tied_signals or {}).items():
            gid = _resolve_gate_target(flat_model, name)
            if gid is not None and val in ("0", "1"):
                tied_seeds[gid] = val

        tied_prop, _ = _propagate_constants(flat_model, tied_seeds)

        inp_con_gids: dict[int, str] = {}
        for name, val in (input_constraints or {}).items():
            gid = _resolve_gate_target(flat_model, name)
            norm = val.upper()
            if norm.startswith("CT"):
                norm = norm[2:]
            if gid is not None and norm in ("0", "1"):
                inp_con_gids[gid] = norm

        cell_con_gids: dict[int, str] = {}
        for name, val in (cell_constraints or {}).items():
            gid = _resolve_gate_target(flat_model, name)
            if gid is not None and val in ("0", "1"):
                cell_con_gids[gid] = val

        all_seeds = {**tied_prop, **inp_con_gids, **cell_con_gids}
        constants, seed_conflicts = _propagate_constants(flat_model, all_seeds)
        if seed_conflicts:
            bad_g = next(iter(seed_conflicts))[0]
            raise DrcViolationError(
                f"Conflicting static constraints / tied signals at gate g{bad_g} ('{flat_model.gates[bad_g].name}').",
                code="DRC-010",
            )

        constrained_cones = set(constants.keys()) - set(tied_prop.keys())

        # ---------------- Stage 2: Equivalence & Complement Hashing ----------------
        eq_classes: list[EquivalenceClass] = []
        canon_map: dict[int, tuple[int, bool]] = {g.gate_id: (g.gate_id, False) for g in flat_model.gates}
        if opts.enabled and opts.discover_equivalence:
            order = list(flat_model.topo_order) if len(flat_model.topo_order) == flat_model.gate_count else [
                g.gate_id for g in flat_model.gates
            ]
            cse_table: dict[tuple[Any, ...], tuple[int, bool]] = {}
            groups: dict[int, list[tuple[int, bool]]] = {}

            for gid in order:
                if gid in constants:
                    continue
                g = flat_model.gates[gid]
                gt = g.gate_type
                if gt == GateType.BUF and len(g.fanins) >= 1:
                    r, inv = canon_map.get(g.fanins[0], (g.fanins[0], False))
                    canon_map[gid] = (r, inv)
                elif gt == GateType.INV and len(g.fanins) >= 1:
                    r, inv = canon_map.get(g.fanins[0], (g.fanins[0], False))
                    canon_map[gid] = (r, not inv)
                elif gt in (GateType.AND, GateType.NAND) and len(g.fanins) >= 1:
                    non_const = [fi for fi in g.fanins if constants.get(fi) != "1"]
                    if len(non_const) == 1 and all(constants.get(fi) == "1" for fi in g.fanins if fi != non_const[0]):
                        r, inv = canon_map.get(non_const[0], (non_const[0], False))
                        canon_map[gid] = (r, not inv if gt == GateType.NAND else inv)
                    else:
                        sig_key = (gt.value, tuple(sorted(canon_map.get(fi, (fi, False)) for fi in g.fanins)))
                        if sig_key in cse_table:
                            canon_map[gid] = cse_table[sig_key]
                        else:
                            cse_table[sig_key] = (gid, False)
                elif gt in (GateType.OR, GateType.NOR) and len(g.fanins) >= 1:
                    non_const = [fi for fi in g.fanins if constants.get(fi) != "0"]
                    if len(non_const) == 1 and all(constants.get(fi) == "0" for fi in g.fanins if fi != non_const[0]):
                        r, inv = canon_map.get(non_const[0], (non_const[0], False))
                        canon_map[gid] = (r, not inv if gt == GateType.NOR else inv)
                    else:
                        sig_key = (gt.value, tuple(sorted(canon_map.get(fi, (fi, False)) for fi in g.fanins)))
                        if sig_key in cse_table:
                            canon_map[gid] = cse_table[sig_key]
                        else:
                            cse_table[sig_key] = (gid, False)
                elif gt == GateType.MUX and len(g.fanins) >= 3:
                    sv = constants.get(g.fanins[0])
                    if sv == "0":
                        canon_map[gid] = canon_map.get(g.fanins[1], (g.fanins[1], False))
                    elif sv == "1":
                        canon_map[gid] = canon_map.get(g.fanins[2], (g.fanins[2], False))

                r, inv = canon_map[gid]
                groups.setdefault(r, [])
                if (gid, inv) not in groups[r]:
                    groups[r].append((gid, inv))

            cls_idx = 0
            for root_id in sorted(groups):
                members = groups[root_id]
                if len(members) >= 2:
                    cls_idx += 1
                    eq_classes.append(
                        EquivalenceClass(
                            class_id=cls_idx,
                            root_gate=root_id,
                            members=tuple(members),
                        )
                    )

        # ---------------- Stage 3: Direct + Contrapositive Implications & Forbidden Values ----------------
        implications: list[ImplicationEdge] = []
        forbidden_map: dict[int, list[str]] = {}
        forbidden_cones: set[int] = set()

        if opts.enabled and opts.discover_implications:
            seen_edges: set[tuple[int, str, int, str, str]] = set()
            probe_cap = 32 if flat_model.gate_count > 1500 else 400
            candidates = [
                g.gate_id
                for g in flat_model.gates
                if g.gate_id not in constants and g.gate_type != GateType.PO
            ][:probe_cap]

            for gid in candidates:
                if gid in constants:
                    continue
                for val in ("0", "1"):
                    trial_seeds = {**constants, gid: val}
                    sim_vals, conflicts = _propagate_constants(flat_model, trial_seeds)
                    # Check if asserting gid=val forces a contradiction or requires non-existent justification
                    if conflicts:
                        lst = forbidden_map.setdefault(gid, [])
                        if val not in lst:
                            lst.append(val)
                        forbidden_cones.add(gid)
                        opp = _inv_bit(val)
                        if gid not in constants:
                            constants[gid] = opp
                            constants, _ = _propagate_constants(flat_model, constants)
                        continue

                    new_entries = [
                        (tg, tv)
                        for tg, tv in sim_vals.items()
                        if tg not in constants and tg != gid and flat_model.gates[tg].gate_type != GateType.PO
                    ]
                    for tg, tv in new_entries[: opts.max_depth]:
                        ek = (gid, val, tg, tv, "direct")
                        if ek not in seen_edges:
                            seen_edges.add(ek)
                            implications.append(
                                ImplicationEdge(
                                    source_gate=gid,
                                    source_val=val,
                                    target_gate=tg,
                                    target_val=tv,
                                    kind="direct",
                                )
                            )
                        cp_ek = (tg, _inv_bit(tv), gid, _inv_bit(val), "contrapositive")
                        if cp_ek not in seen_edges:
                            seen_edges.add(cp_ek)
                            implications.append(
                                ImplicationEdge(
                                    source_gate=tg,
                                    source_val=_inv_bit(tv),
                                    target_gate=gid,
                                    target_val=_inv_bit(val),
                                    kind="contrapositive",
                                )
                            )

        # ---------------- Stage 4: Structural Post-Dominator Analysis ----------------
        dominators: dict[int, tuple[int, ...]] = {}
        if opts.enabled and opts.discover_dominance:
            obs_roots: set[int] = (
                {int(x) for x in flat_model.po_ids}
                | {int(x) for x in flat_model.dff_ids}
                | {int(x) for x in flat_model.dlat_ids}
                | {int(x) for x in flat_model.ram_ids}
            )
            dom_sets: dict[int, set[int]] = {eid: {eid} for eid in obs_roots}
            rev_order = (
                list(reversed(flat_model.topo_order))
                if len(flat_model.topo_order) == flat_model.gate_count
                else list(reversed(range(flat_model.gate_count)))
            )
            for gid in rev_order:
                if gid in obs_roots:
                    continue
                g = flat_model.gates[gid]
                valid_fos = [fo for fo in g.fanouts if fo in dom_sets]
                if valid_fos:
                    common = set(dom_sets[valid_fos[0]])
                    for fo in valid_fos[1:]:
                        common &= dom_sets[fo]
                    dom_sets[gid] = {gid} | common
                    non_self = tuple(sorted(d for d in common if d != gid))
                    if non_self:
                        dominators[gid] = non_self

        # ---------------- Stage 5: Unobservable / Blocked-Cone Classifier ----------------
        obs_endpoints: set[int] = (
            {int(x) for x in flat_model.po_ids}
            | {int(x) for x in flat_model.dff_ids}
            | {int(x) for x in flat_model.dlat_ids}
            | {int(x) for x in flat_model.ram_ids}
        )
        unblocked: set[int] = set(obs_endpoints)
        edge_reasons: dict[int, str] = {}
        bq: deque[int] = deque(obs_endpoints)

        while bq:
            gid = bq.popleft()
            g = flat_model.gates[gid]
            for idx, fi in enumerate(g.fanins):
                reason = _is_input_edge_blocked(fi, idx, g, constants)
                if reason is not None:
                    edge_reasons.setdefault(fi, reason)
                    continue
                if fi not in unblocked:
                    unblocked.add(fi)
                    if flat_model.gates[fi].gate_type not in SEQUENTIAL_GATE_TYPES:
                        bq.append(fi)

        blocked_cones: set[int] = set()
        for g in flat_model.gates:
            gid = g.gate_id
            if g.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
                continue
            if gid not in unblocked and gid not in obs_endpoints:
                blocked_cones.add(gid)

        # Build per-gate summary lookup table
        gate_info: dict[int, GateLearnInfo] = {}
        for g in flat_model.gates:
            gid = g.gate_id
            fvals = tuple(sorted(forbidden_map.get(gid, ())))
            gate_info[gid] = GateLearnInfo(
                gate_id=gid,
                constant_val=constants.get(gid),
                is_tied=(gid in tied_prop),
                is_constrained=(gid in constrained_cones or gid in inp_con_gids or gid in cell_con_gids),
                forbidden_values=fvals,
                is_blocked=(gid in blocked_cones),
                blocked_reason=edge_reasons.get(gid) if gid in blocked_cones else None,
                dominators=dominators.get(gid, ()),
            )

        return LearningResult(
            gate_count=flat_model.gate_count,
            tied_signals=dict(tied_prop),
            input_constraints=dict(inp_con_gids),
            cell_constraints=dict(cell_con_gids),
            constant_gates=dict(constants),
            equivalence_classes=eq_classes,
            implications=implications,
            forbidden_values={k: tuple(sorted(v)) for k, v in forbidden_map.items()},
            dominators=dominators,
            constrained_cones=constrained_cones,
            forbidden_cones=forbidden_cones,
            blocked_cones=blocked_cones,
            gate_info=gate_info,
        )


def run_static_learning(
    flat_model: FlatModel,
    *,
    tied_signals: Mapping[str, str] | None = None,
    input_constraints: Mapping[str, str] | None = None,
    cell_constraints: Mapping[str, str] | None = None,
    options: LearningOptions | None = None,
) -> LearningResult:
    """Convenience wrapper executing :class:`StaticLearningEngine` on ``flat_model``."""
    return StaticLearningEngine(options=options).analyze(
        flat_model,
        tied_signals=tied_signals,
        input_constraints=input_constraints,
        cell_constraints=cell_constraints,
    )


__all__ = [
    "EquivalenceClass",
    "GateLearnInfo",
    "ImplicationEdge",
    "LearningOptions",
    "LearningResult",
    "StaticLearningEngine",
    "run_static_learning",
]
