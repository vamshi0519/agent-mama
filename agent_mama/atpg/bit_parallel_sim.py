"""64-Bit Bit-Parallel 4-Value Combinational & Scan Fault Simulator (Phase 52, M066).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), and Layer 1 (``agent_mama.core``).
Must not import sibling Layer 2 packages (``dft``, ``sim``) or higher layers
(``shell``, ``agents``, ``ui``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import heapq
from typing import Iterable, Mapping, NamedTuple, Sequence

from agent_mama.core.models import (
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatGate,
    FlatModel,
    GateType,
    Pattern,
    PatternSet,
    ScanMode,
)
from agent_mama.errors import TessentCommandError


WORD_WIDTH: int = 64
ALL_64: int = (1 << WORD_WIDTH) - 1
_DETECT_SKIP_CLASSES: frozenset[FaultClass] = frozenset(
    {
        FaultClass.DS,
        FaultClass.DI,
        FaultClass.DR,
        FaultClass.DF,
        FaultClass.RE,
        FaultClass.TI,
        FaultClass.BL,
        FaultClass.UU,
        FaultClass.AU,
        FaultClass.AU_PC,
        FaultClass.AU_CC,
        FaultClass.AU_TC,
    }
)


# =============================================================================
# 64-Bit 4-Value Vector Algebra (val, x_mask, z_mask)
# =============================================================================


class Word4(NamedTuple):
    """64-lane 4-value bit-plane vector: `'0'=(0,0,0)`, `'1'=(1,0,0)`, `'X'=(0,1,0)`, `'Z'=(0,0,1)`."""

    v: int
    x: int
    z: int


def make_const_word(ch: str, mask: int = ALL_64) -> Word4:
    """Broadcast a single 4-value scalar (`0`, `1`, `X`, `Z`) across all lanes in ``mask``."""
    u = ch.upper()
    if u == "0":
        return Word4(0, 0, 0)
    if u == "1":
        return Word4(mask, 0, 0)
    if u == "Z":
        return Word4(0, 0, mask)
    return Word4(0, mask, 0)


def pack_lane_chars(chars: Sequence[str]) -> Word4:
    """Pack up to 64 single-bit `'0'/'1'/'X'/'Z'` characters into one ``Word4``."""
    if len(chars) > WORD_WIDTH:
        raise TessentCommandError(f"Batch exceeds {WORD_WIDTH} lanes: {len(chars)}.", code="ATPG-001")
    v = 0
    x = 0
    z = 0
    for lane, raw in enumerate(chars):
        bit = 1 << lane
        u = raw.upper()
        if u == "1":
            v |= bit
        elif u == "0":
            pass
        elif u == "Z":
            z |= bit
        else:
            x |= bit
    return Word4(v, x, z)


def unpack_word(word: Word4, num_lanes: int) -> str:
    """Unpack ``num_lanes`` LSBs of ``word`` into an `'0'/'1'/'X'/'Z'` string."""
    out: list[str] = []
    v, x, z = word
    for lane in range(num_lanes):
        bit = 1 << lane
        if z & bit:
            out.append("Z")
        elif x & bit:
            out.append("X")
        elif v & bit:
            out.append("1")
        else:
            out.append("0")
    return "".join(out)


def pack_pattern_batch(
    patterns: Sequence[Pattern],
    *,
    flat_model: FlatModel,
    pi_index_map: Mapping[int, int],
    dff_chain_loc: Mapping[int, tuple[str, int]],
    tied_values: Mapping[int, str],
) -> tuple[int, dict[int, Word4], dict[int, Word4]]:
    """Pack up to 64 ``Pattern`` vectors into PI and initial DFF ``Word4`` tables."""
    n = len(patterns)
    mask = (1 << n) - 1
    pi_words: dict[int, Word4] = {}
    for gid, pos in pi_index_map.items():
        chars = [
            p.pi_values[pos] if pos < len(p.pi_values) else "X"
            for p in patterns
        ]
        pi_words[gid] = pack_lane_chars(chars)

    # Unmapped PIs use tied_values or 'X'
    for gid in flat_model.pi_ids:
        if gid not in pi_words:
            pi_words[gid] = make_const_word(tied_values.get(gid, "X"), mask)

    dff_words: dict[int, Word4] = {}
    for gid in flat_model.dff_ids:
        if gid in tied_values:
            dff_words[gid] = make_const_word(tied_values[gid], mask)
            continue
        loc = dff_chain_loc.get(gid)
        if loc is not None:
            cname, cpos = loc
            chars = []
            for p in patterns:
                s = p.scan_loads.get(cname, "")
                chars.append(s[cpos] if cpos < len(s) else "X")
            dff_words[gid] = pack_lane_chars(chars)
        else:
            gkey = f"dff_{gid}"
            if any(gkey in p.scan_loads for p in patterns):
                dff_words[gid] = pack_lane_chars([p.scan_loads.get(gkey, "X")[0] for p in patterns])
            else:
                dff_words[gid] = make_const_word(flat_model.gates[gid].init_val, mask)

    return mask, pi_words, dff_words


def eval_gate_word4(gt: GateType, operands: Sequence[Word4], mask: int) -> Word4:
    """Evaluate a 4-value primitive across up to 64 parallel pattern lanes."""
    if gt == GateType.TIE0:
        return Word4(0, 0, 0)
    if gt == GateType.TIE1:
        return Word4(mask, 0, 0)
    if gt == GateType.TIEX:
        return Word4(0, mask, 0)

    if gt in (GateType.AND, GateType.NAND):
        if not operands:
            return Word4(0, mask, 0)
        any_0 = 0
        all_1 = mask
        for vi, xi, zi in operands:
            known = mask & ~xi & ~zi
            any_0 |= (~vi) & known
            all_1 &= vi & known
        unk = mask & ~any_0 & ~all_1
        if gt == GateType.NAND:
            return Word4(any_0 & mask, unk, 0)
        return Word4(all_1 & mask, unk, 0)

    if gt in (GateType.OR, GateType.NOR):
        if not operands:
            return Word4(0, mask, 0)
        any_1 = 0
        all_0 = mask
        for vi, xi, zi in operands:
            known = mask & ~xi & ~zi
            any_1 |= vi & known
            all_0 &= (~vi) & known
        unk = mask & ~any_1 & ~all_0
        if gt == GateType.NOR:
            return Word4(all_0 & mask, unk, 0)
        return Word4(any_1 & mask, unk, 0)

    if gt in (GateType.XOR, GateType.XNOR):
        if not operands:
            return Word4(0, mask, 0)
        parity = 0
        any_unk = 0
        for vi, xi, zi in operands:
            parity ^= vi
            any_unk |= xi | zi
        any_unk &= mask
        known = mask & ~any_unk
        out_v = ((~parity) if gt == GateType.XNOR else parity) & known
        return Word4(out_v, any_unk, 0)

    if gt in (GateType.BUF, GateType.PO):
        if not operands:
            return Word4(0, mask, 0)
        vi, xi, zi = operands[0]
        known = mask & ~xi & ~zi
        return Word4(vi & known, (xi | zi) & mask, 0)

    if gt == GateType.INV:
        if not operands:
            return Word4(0, mask, 0)
        vi, xi, zi = operands[0]
        known = mask & ~xi & ~zi
        return Word4((~vi) & known, (xi | zi) & mask, 0)

    if gt == GateType.MUX and len(operands) >= 3:
        vs, xs, zs = operands[0]
        v0, x0, z0 = operands[1]
        v1, x1, z1 = operands[2]
        s0 = mask & ~vs & ~xs & ~zs
        s1 = mask & vs & ~xs & ~zs
        s_unk = mask & (xs | zs)

        d0_known = mask & ~x0 & ~z0
        d1_known = mask & ~x1 & ~z1
        eq_known = s_unk & d0_known & d1_known & ~(v0 ^ v1)

        out_v = (s0 & v0 & d0_known) | (s1 & v1 & d1_known) | (eq_known & v0)
        out_z = (s0 & z0) | (s1 & z1)
        out_x = (s0 & x0) | (s1 & x1) | (s_unk & ~eq_known)
        return Word4(out_v & mask, out_x & mask, out_z & mask)

    if gt == GateType.TSD and len(operands) >= 2:
        vd, xd, zd = operands[0]
        voe, xoe, zoe = operands[1]
        oe1 = mask & voe & ~xoe & ~zoe
        oe0 = mask & ~voe & ~xoe & ~zoe
        oe_unk = mask & (xoe | zoe)
        d_known = mask & ~xd & ~zd
        out_v = oe1 & vd & d_known
        out_z = oe0 | (oe1 & zd)
        out_x = (oe1 & xd) | oe_unk
        return Word4(out_v & mask, out_x & mask, out_z & mask)

    if gt == GateType.BUS:
        if not operands:
            return Word4(0, 0, mask)
        saw_0 = 0
        saw_1 = 0
        saw_x = 0
        for vi, xi, zi in operands:
            known = mask & ~xi & ~zi
            saw_0 |= (~vi) & known
            saw_1 |= vi & known
            saw_x |= xi & mask
        conflict = ((saw_0 & saw_1) | saw_x) & mask
        out_z = mask & ~saw_0 & ~saw_1 & ~saw_x
        out_v = saw_1 & ~conflict & ~out_z
        return Word4(out_v & mask, conflict, out_z & mask)

    if gt == GateType.ZHOLD:
        if not operands:
            return Word4(0, mask, 0)
        vi, xi, zi = operands[0]
        known = mask & ~xi & ~zi
        return Word4(vi & known, (xi | zi) & mask, 0)

    return Word4(0, mask, 0)


def eval_gate_scalar(gt: GateType, in_vals: Sequence[str]) -> str:
    """Brute-force single-pattern 4-value primitive evaluator (reference check)."""
    n = len(in_vals)
    if n == 1:
        v0 = in_vals[0]
        if gt in (GateType.BUF, GateType.PO, GateType.ZHOLD):
            return v0 if (v0 == "0" or v0 == "1") else "X"
        if gt == GateType.INV:
            return "1" if v0 == "0" else ("0" if v0 == "1" else "X")
        if gt in (GateType.AND, GateType.OR, GateType.XOR):
            return v0 if (v0 == "0" or v0 == "1") else "X"
        if gt in (GateType.NAND, GateType.NOR, GateType.XNOR):
            return "1" if v0 == "0" else ("0" if v0 == "1" else "X")
    elif n == 2:
        a, b = in_vals[0], in_vals[1]
        if gt == GateType.AND:
            if a == "0" or b == "0":
                return "0"
            return "1" if (a == "1" and b == "1") else "X"
        if gt == GateType.NAND:
            if a == "0" or b == "0":
                return "1"
            return "0" if (a == "1" and b == "1") else "X"
        if gt == GateType.OR:
            if a == "1" or b == "1":
                return "1"
            return "0" if (a == "0" and b == "0") else "X"
        if gt == GateType.NOR:
            if a == "1" or b == "1":
                return "0"
            return "1" if (a == "0" and b == "0") else "X"
        if gt == GateType.XOR:
            if (a == "0" or a == "1") and (b == "0" or b == "1"):
                return "0" if a == b else "1"
            return "X"
        if gt == GateType.XNOR:
            if (a == "0" or a == "1") and (b == "0" or b == "1"):
                return "1" if a == b else "0"
            return "X"
    if gt == GateType.TIE0:
        return "0"
    if gt == GateType.TIE1:
        return "1"
    if gt == GateType.TIEX:
        return "X"
    if gt in (GateType.BUF, GateType.PO):
        return in_vals[0] if (in_vals and in_vals[0] in ("0", "1")) else "X"
    if gt == GateType.INV:
        if not in_vals or in_vals[0] not in ("0", "1"):
            return "X"
        return "1" if in_vals[0] == "0" else "0"
    if gt in (GateType.AND, GateType.NAND):
        if not in_vals:
            return "X"
        if "0" in in_vals:
            res = "0"
        elif all(v == "1" for v in in_vals):
            res = "1"
        else:
            res = "X"
        return ("1" if res == "0" else ("0" if res == "1" else "X")) if gt == GateType.NAND else res
    if gt in (GateType.OR, GateType.NOR):
        if not in_vals:
            return "X"
        if "1" in in_vals:
            res = "1"
        elif all(v == "0" for v in in_vals):
            res = "0"
        else:
            res = "X"
        return ("1" if res == "0" else ("0" if res == "1" else "X")) if gt == GateType.NOR else res
    if gt in (GateType.XOR, GateType.XNOR):
        if not in_vals or any(v not in ("0", "1") for v in in_vals):
            return "X"
        p = sum(1 for v in in_vals if v == "1") & 1
        res = "1" if p else "0"
        return ("1" if res == "0" else "0") if gt == GateType.XNOR else res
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


# =============================================================================
# Topology & Fault Simulation Options / Results
# =============================================================================


def _dff_data_pin_index(flat_model: FlatModel, dg: int) -> int:
    """Resolve data-input (D) fanin slot index across (CK, D) and (D, CK, SET, RST) conventions."""
    fanins = flat_model.gates[dg].fanins
    if not fanins:
        return -1
    if len(fanins) == 1:
        return 0
    n_gates = len(flat_model.gates)
    for idx, fi in enumerate(fanins):
        if 0 <= fi < n_gates:
            fg = flat_model.gates[fi]
            hp = (fg.hier_pin or "").upper()
            nm = fg.name.upper()
            if hp.endswith(("/D", "/D_IN")) or "/MUX" in nm or nm.endswith("/__IN_D"):
                return idx
    if 0 <= fanins[1] < n_gates:
        f1 = flat_model.gates[fanins[1]]
        hp1 = (f1.hier_pin or "").upper()
        nm1 = f1.name.upper()
        if hp1.endswith(("/CK", "/CLK", "/CP")) or nm1 in ("CLK", "CLOCK") or nm1.endswith(("/__IN_CK", "/__IN_CLK")):
            return 0
    if 0 <= fanins[0] < n_gates:
        f0 = flat_model.gates[fanins[0]]
        hp0 = (f0.hier_pin or "").upper()
        nm0 = f0.name.upper()
        if hp0.endswith(("/CK", "/CLK", "/CP")) or nm0 in ("CLK", "CLOCK") or nm0.endswith(("/__IN_CK", "/__IN_CLK")):
            return 1
    return 0 if len(fanins) >= 4 else 1


def _build_comb_topo_order(flat_model: FlatModel) -> tuple[list[int], dict[int, int]]:
    """Compute combinational evaluation order cutting at sequential boundaries."""
    n = len(flat_model.gates)
    seq_sources = {GateType.PI, GateType.DFF, GateType.DLAT, GateType.RAM, GateType.TIE0, GateType.TIE1, GateType.TIEX}
    indeg = [0] * n
    for g in flat_model.gates:
        if g.gate_type in seq_sources:
            continue
        cnt = 0
        for fi in g.fanins:
            if 0 <= fi < n and flat_model.gates[fi].gate_type not in seq_sources:
                cnt += 1
        indeg[g.gate_id] = cnt

    queue = [gid for gid in range(n) if flat_model.gates[gid].gate_type not in seq_sources and indeg[gid] == 0]
    order: list[int] = []
    seen = [False] * n
    head = 0
    while head < len(queue):
        gid = queue[head]
        head += 1
        if seen[gid]:
            continue
        seen[gid] = True
        order.append(gid)
        for fo in flat_model.gates[gid].fanouts:
            if 0 <= fo < n and not seen[fo] and flat_model.gates[fo].gate_type not in seq_sources:
                indeg[fo] -= 1
                if indeg[fo] <= 0:
                    queue.append(fo)

    # Append any remaining cycle members deterministically
    for gid in range(n):
        if not seen[gid] and flat_model.gates[gid].gate_type not in seq_sources:
            order.append(gid)

    rank = {gid: idx for idx, gid in enumerate(order)}
    return order, rank


@dataclass(slots=True)
class FaultSimOptions:
    """Configuration for 64-bit bit-parallel fault simulation."""

    possible_credit: float = 0.5  # set_possible_credit default 50%
    posdet_min_count: int = 1
    drop_on_detect: bool = True
    detect_at_pos: bool = True
    detect_at_scan_cells: bool = True
    batch_size: int = WORD_WIDTH

    def __post_init__(self) -> None:
        self.possible_credit = float(self.possible_credit)
        if not (0.0 <= self.possible_credit <= 1.0):
            raise TessentCommandError(
                f"Invalid possible_credit '{self.possible_credit}'; expected 0.0 <= c <= 1.0.",
                code="CMD-005",
            )
        self.posdet_min_count = max(1, int(self.posdet_min_count))
        self.batch_size = max(1, min(WORD_WIDTH, int(self.batch_size)))


@dataclass(slots=True)
class FaultSimResult:
    """Aggregated summary produced by ``BitParallelFaultSimulator.simulate``."""

    patterns_simulated: int
    batches_run: int
    newly_detected_ds: int
    possible_detected_pt: int
    possible_untested_pu: int
    remaining_nd: int
    posdet_hits: dict[int, int] = field(default_factory=dict)
    statistics: FaultStatistics | None = None

    def format_summary(self) -> str:
        cov = self.statistics.test_coverage_pct if self.statistics else 0.0
        fcov = self.statistics.fault_coverage_pct if self.statistics else 0.0
        return (
            f"simulate_patterns: patterns={self.patterns_simulated} (batches={self.batches_run}), "
            f"DS+={self.newly_detected_ds}, PT={self.possible_detected_pt}, PU={self.possible_untested_pu}, "
            f"ND={self.remaining_nd}, test_coverage={cov:.2f}%, fault_coverage={fcov:.2f}%"
        )


# =============================================================================
# 64-Bit Bit-Parallel Selective-Trace Fault Simulator
# =============================================================================


class BitParallelFaultSimulator:
    """Evaluates up to 64 patterns in parallel per pass with selective-trace fault dropping."""

    def __init__(self, options: FaultSimOptions | None = None) -> None:
        self.options = options or FaultSimOptions()

    def simulate(
        self,
        flat_model: FlatModel,
        faults: Sequence[Fault],
        patterns: Sequence[Pattern] | PatternSet,
        *,
        pi_order: Sequence[str] = (),
        scan_modes: Sequence[ScanMode] = (),
        tied_gate_values: Mapping[int, str] | None = None,
    ) -> FaultSimResult:
        """Simulate ``patterns`` in 64-vector batches, updating ``faults`` with ``DS``/``PT``/``PU``."""
        if isinstance(patterns, PatternSet):
            pat_list = list(patterns.patterns)
            eff_pi_order = tuple(patterns.pi_order) if patterns.pi_order else tuple(pi_order)
        else:
            pat_list = list(patterns)
            eff_pi_order = tuple(pi_order)

        if not pat_list or not flat_model.gates:
            stats = FaultStatistics.from_faults(faults, possible_credit=self.options.possible_credit)
            return FaultSimResult(
                patterns_simulated=0,
                batches_run=0,
                newly_detected_ds=0,
                possible_detected_pt=sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PT),
                possible_untested_pu=sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PU),
                remaining_nd=sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND),
                statistics=stats,
            )

        # Build PI -> pi_values index map
        pi_index_map: dict[int, int] = {}
        if eff_pi_order:
            name_to_pos = {pname: idx for idx, pname in enumerate(eff_pi_order)}
            for gid in flat_model.pi_ids:
                g = flat_model.gates[gid]
                if g.name in name_to_pos:
                    pi_index_map[gid] = name_to_pos[g.name]
                elif g.hier_pin and g.hier_pin in name_to_pos:
                    pi_index_map[gid] = name_to_pos[g.hier_pin]
        else:
            for idx, gid in enumerate(flat_model.pi_ids):
                pi_index_map[gid] = idx

        # Build scan DFF location map & observable capture DFFs
        dff_chain_loc: dict[int, tuple[str, int]] = {}
        scan_dff_set: set[int] = set()
        for sm in scan_modes:
            for ch in sm.chains:
                for cpos, dg in enumerate(ch.element_gate_ids):
                    dff_chain_loc[dg] = (ch.name, cpos)
                    scan_dff_set.add(dg)
        if not scan_dff_set and flat_model.dff_ids:
            # Allow generic basic scan simulation using scan_loads keys 'dff_<gid>' or all DFFs
            scan_dff_set = {int(g) for g in flat_model.dff_ids}

        obs_pos = [int(g) for g in flat_model.po_ids] if self.options.detect_at_pos else []
        obs_dffs = [int(g) for g in sorted(scan_dff_set)] if self.options.detect_at_scan_cells else []
        obs_dff_set = set(obs_dffs)

        # Map each combinational gate that directly feeds an observable DFF D-pin
        dff_data_pin: dict[int, int] = {}
        for dg in obs_dffs:
            dp = _dff_data_pin_index(flat_model, dg)
            if dp >= 0:
                dff_data_pin[dg] = dp

        tied_map: dict[int, str] = dict(tied_gate_values or {})
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                tied_map[g.gate_id] = "0"
            elif g.gate_type == GateType.TIE1:
                tied_map[g.gate_id] = "1"

        topo_order, topo_rank = _build_comb_topo_order(flat_model)
        posdet_hits: dict[int, int] = {}
        newly_ds = 0
        batches = 0
        active_faults: list[Fault] = [f for f in faults if f.fault_class not in _DETECT_SKIP_CLASSES]

        bsize = self.options.batch_size
        n_gates = len(flat_model.gates)

        for start in range(0, len(pat_list), bsize):
            batch = pat_list[start : start + bsize]
            batches += 1
            n_lanes = len(batch)
            mask, pi_words, dff_words = pack_pattern_batch(
                batch,
                flat_model=flat_model,
                pi_index_map=pi_index_map,
                dff_chain_loc=dff_chain_loc,
                tied_values=tied_map,
            )

            # 1. Fault-free (good circuit) 64-lane evaluation
            good: list[Word4] = [Word4(0, mask, 0)] * n_gates
            for gid in flat_model.pi_ids:
                good[gid] = pi_words.get(gid, Word4(0, mask, 0))
            for gid in flat_model.dff_ids:
                good[gid] = dff_words.get(gid, make_const_word(flat_model.gates[gid].init_val, mask))
            for gid in range(n_gates):
                g = flat_model.gates[gid]
                if g.gate_type == GateType.TIE0:
                    good[gid] = Word4(0, 0, 0)
                elif g.gate_type == GateType.TIE1:
                    good[gid] = Word4(mask, 0, 0)
                elif g.gate_type == GateType.TIEX:
                    good[gid] = Word4(0, mask, 0)
                elif g.gate_type in (GateType.DLAT, GateType.RAM):
                    good[gid] = make_const_word(tied_map.get(gid, g.init_val), mask)

            for gid in topo_order:
                g = flat_model.gates[gid]
                ops = [good[fi] if 0 <= fi < n_gates else Word4(0, mask, 0) for fi in g.fanins]
                good[gid] = eval_gate_word4(g.gate_type, ops, mask)

            # 2. Event-driven selective trace per undetected active fault
            next_active: list[Fault] = []
            for fault in active_faults:
                fgid = fault.gate_id
                if fgid < 0 or fgid >= n_gates:
                    next_active.append(fault)
                    continue

                fword = self._stuck_word(fault.fault_type, mask)
                if fword is None:
                    next_active.append(fault)
                    continue

                fault_vals: dict[int, Word4] = {}
                target_gate = flat_model.gates[fgid]

                if fault.pin_index == -1:
                    if fault_vals.get(fgid, good[fgid]) != fword:
                        fault_vals[fgid] = fword
                        self._propagate_selective_trace(
                            start_gate_id=fgid,
                            good=good,
                            fault_vals=fault_vals,
                            flat_model=flat_model,
                            topo_rank=topo_rank,
                            mask=mask,
                        )
                else:
                    # Input-pin fault injection: override only operand at pin_index on target gate
                    if target_gate.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM):
                        # Input fault at capture DFF data pin -> directly faulty capture on that DFF!
                        pass
                    else:
                        ops = [
                            fword
                            if idx == fault.pin_index
                            else (fault_vals.get(fi, good[fi]) if 0 <= fi < n_gates else Word4(0, mask, 0))
                            for idx, fi in enumerate(target_gate.fanins)
                        ]
                        new_w = eval_gate_word4(target_gate.gate_type, ops, mask)
                        if new_w != good[fgid]:
                            fault_vals[fgid] = new_w
                            self._propagate_selective_trace(
                                start_gate_id=fgid,
                                good=good,
                                fault_vals=fault_vals,
                                flat_model=flat_model,
                                topo_rank=topo_rank,
                                mask=mask,
                            )

                # 3. Check observation points (POs and captured DFF D-pins)
                det_mask = 0
                pos_mask = 0

                for po_gid in obs_pos:
                    gw = good[po_gid]
                    fw = fault_vals.get(po_gid, gw)
                    if gw != fw:
                        g_known = mask & ~gw.x & ~gw.z
                        f_known = mask & ~fw.x & ~fw.z
                        det_mask |= g_known & f_known & (gw.v ^ fw.v)
                        pos_mask |= g_known & ~f_known

                for d_gid in obs_dffs:
                    dp_idx = dff_data_pin.get(d_gid)
                    if dp_idx is None:
                        continue
                    src_gid = flat_model.gates[d_gid].fanins[dp_idx]
                    gw = good[src_gid] if 0 <= src_gid < n_gates else Word4(0, mask, 0)
                    if fgid == d_gid and fault.pin_index == dp_idx:
                        fw = fword
                    else:
                        fw = fault_vals.get(src_gid, gw)
                    if gw != fw:
                        g_known = mask & ~gw.x & ~gw.z
                        f_known = mask & ~fw.x & ~fw.z
                        det_mask |= g_known & f_known & (gw.v ^ fw.v)
                        pos_mask |= g_known & ~f_known

                if det_mask & mask:
                    lsb = det_mask & -det_mask
                    lane = lsb.bit_length() - 1
                    fault.fault_class = FaultClass.DS
                    fault.detected_pattern_id = batch[lane].pattern_id
                    newly_ds += fault.equivalent_count
                    if not self.options.drop_on_detect:
                        next_active.append(fault)
                elif pos_mask & mask:
                    hits = posdet_hits.get(fault.fault_id, 0) + (pos_mask & mask).bit_count()
                    posdet_hits[fault.fault_id] = hits
                    if hits >= self.options.posdet_min_count:
                        fault.fault_class = FaultClass.PT
                    elif fault.fault_class == FaultClass.ND:
                        fault.fault_class = FaultClass.PU
                    next_active.append(fault)
                else:
                    next_active.append(fault)

            active_faults = next_active
            if self.options.drop_on_detect and not active_faults:
                break

        # Re-read counts across entire fault list cleanly
        pt_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PT)
        pu_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.PU)
        nd_cnt = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.ND)
        stats = FaultStatistics.from_faults(faults, possible_credit=self.options.possible_credit)
        return FaultSimResult(
            patterns_simulated=len(pat_list),
            batches_run=batches,
            newly_detected_ds=newly_ds,
            possible_detected_pt=pt_cnt,
            possible_untested_pu=pu_cnt,
            remaining_nd=nd_cnt,
            posdet_hits=posdet_hits,
            statistics=stats,
        )

    def populate_expected_responses(
        self,
        flat_model: FlatModel,
        patterns: Sequence[Pattern],
        *,
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        scan_modes: Sequence[ScanMode] = (),
        tied_gate_values: Mapping[int, str] | None = None,
    ) -> None:
        """Compute fault-free ``PO`` and capture ``scan_unloads`` on each ``Pattern``."""
        if not patterns or not flat_model.gates:
            return

        pi_index_map: dict[int, int] = {}
        if pi_order:
            name_to_pos = {pname: idx for idx, pname in enumerate(pi_order)}
            for gid in flat_model.pi_ids:
                g = flat_model.gates[gid]
                if g.name in name_to_pos:
                    pi_index_map[gid] = name_to_pos[g.name]
                elif g.hier_pin and g.hier_pin in name_to_pos:
                    pi_index_map[gid] = name_to_pos[g.hier_pin]
        else:
            for idx, gid in enumerate(flat_model.pi_ids):
                pi_index_map[gid] = idx

        po_gids: list[int] = []
        if po_order:
            name_to_gid = {}
            for gid in flat_model.po_ids:
                g = flat_model.gates[gid]
                if g.hier_pin:
                    name_to_gid[g.hier_pin] = int(gid)
                name_to_gid[g.name] = int(gid)
            po_gids = [name_to_gid[pn] for pn in po_order if pn in name_to_gid]
        if not po_gids:
            po_gids = [int(g) for g in flat_model.po_ids]

        dff_chain_loc: dict[int, tuple[str, int]] = {}
        chains_flat: list[ScanChain] = []
        for sm in scan_modes:
            for ch in sm.chains:
                chains_flat.append(ch)
                for cpos, dg in enumerate(ch.element_gate_ids):
                    dff_chain_loc[dg] = (ch.name, cpos)

        tied_map: dict[int, str] = dict(tied_gate_values or {})
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                tied_map[g.gate_id] = "0"
            elif g.gate_type == GateType.TIE1:
                tied_map[g.gate_id] = "1"

        topo_order, _ = _build_comb_topo_order(flat_model)
        n_gates = len(flat_model.gates)

        for start in range(0, len(patterns), self.options.batch_size):
            batch = patterns[start : start + self.options.batch_size]
            mask, pi_words, dff_words = pack_pattern_batch(
                batch,
                flat_model=flat_model,
                pi_index_map=pi_index_map,
                dff_chain_loc=dff_chain_loc,
                tied_values=tied_map,
            )
            good: list[Word4] = [Word4(0, mask, 0)] * n_gates
            for gid in flat_model.pi_ids:
                good[gid] = pi_words.get(gid, Word4(0, mask, 0))
            for gid in flat_model.dff_ids:
                good[gid] = dff_words.get(gid, make_const_word(flat_model.gates[gid].init_val, mask))
            for gid in range(n_gates):
                g = flat_model.gates[gid]
                if g.gate_type == GateType.TIE0:
                    good[gid] = Word4(0, 0, 0)
                elif g.gate_type == GateType.TIE1:
                    good[gid] = Word4(mask, 0, 0)
                elif g.gate_type == GateType.TIEX:
                    good[gid] = Word4(0, mask, 0)
                elif g.gate_type in (GateType.DLAT, GateType.RAM):
                    good[gid] = make_const_word(tied_map.get(gid, g.init_val), mask)

            for gid in topo_order:
                g = flat_model.gates[gid]
                ops = [good[fi] if 0 <= fi < n_gates else Word4(0, mask, 0) for fi in g.fanins]
                good[gid] = eval_gate_word4(g.gate_type, ops, mask)

            n_lanes = len(batch)
            po_strs = [unpack_word(good[pg], n_lanes) for pg in po_gids]
            for lane, pat in enumerate(batch):
                pat.po_expected = "".join(s[lane] for s in po_strs)

            if chains_flat:
                for ch in chains_flat:
                    d_strs: list[str] = []
                    for dg in ch.element_gate_ids:
                        dp = _dff_data_pin_index(flat_model, dg)
                        src = flat_model.gates[dg].fanins[dp] if dp >= 0 else -1
                        w = good[src] if 0 <= src < n_gates else Word4(0, mask, 0)
                        d_strs.append(unpack_word(w, n_lanes))
                    for lane, pat in enumerate(batch):
                        pat.scan_unloads[ch.name] = "".join(s[lane] for s in d_strs)

    @staticmethod
    def _stuck_word(ftype: FaultType, mask: int) -> Word4 | None:
        if ftype in (FaultType.SA0, FaultType.STR):
            return Word4(0, 0, 0)
        if ftype in (FaultType.SA1, FaultType.STF):
            return Word4(mask, 0, 0)
        return None

    @staticmethod
    def _propagate_selective_trace(
        *,
        start_gate_id: int,
        good: Sequence[Word4],
        fault_vals: dict[int, Word4],
        flat_model: FlatModel,
        topo_rank: Mapping[int, int],
        mask: int,
    ) -> None:
        n_gates = len(flat_model.gates)
        heap: list[tuple[int, int]] = []
        in_heap: set[int] = set()
        for fo in flat_model.gates[start_gate_id].fanouts:
            if fo in topo_rank and fo not in in_heap:
                heapq.heappush(heap, (topo_rank[fo], fo))
                in_heap.add(fo)

        while heap:
            _, cur_gid = heapq.heappop(heap)
            in_heap.discard(cur_gid)
            g = flat_model.gates[cur_gid]
            ops = [
                fault_vals.get(fi, good[fi]) if 0 <= fi < n_gates else Word4(0, mask, 0)
                for fi in g.fanins
            ]
            new_w = eval_gate_word4(g.gate_type, ops, mask)
            if new_w == good[cur_gid]:
                fault_vals.pop(cur_gid, None)
                continue
            prev_w = fault_vals.get(cur_gid, good[cur_gid])
            fault_vals[cur_gid] = new_w
            if new_w != prev_w:
                for fo in g.fanouts:
                    if fo in topo_rank and fo not in in_heap:
                        heapq.heappush(heap, (topo_rank[fo], fo))
                        in_heap.add(fo)


# =============================================================================
# Scalar Brute-Force Reference Simulator (Verification Oracle for M066)
# =============================================================================


def simulate_reference_scalar(
    flat_model: FlatModel,
    faults: Sequence[Fault],
    patterns: Sequence[Pattern] | PatternSet,
    *,
    pi_order: Sequence[str] = (),
    scan_modes: Sequence[ScanMode] = (),
    tied_gate_values: Mapping[int, str] | None = None,
    possible_credit: float = 0.5,
) -> list[tuple[int, FaultClass, int | None]]:
    """Independent scalar single-pattern 4-value reference fault simulator (M066 oracle)."""
    _ = possible_credit
    if isinstance(patterns, PatternSet):
        pat_list = list(patterns.patterns)
        eff_pi_order = tuple(patterns.pi_order) if patterns.pi_order else tuple(pi_order)
    else:
        pat_list = list(patterns)
        eff_pi_order = tuple(pi_order)

    pi_index_map: dict[int, int] = {}
    if eff_pi_order:
        name_to_pos = {pname: idx for idx, pname in enumerate(eff_pi_order)}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            if g.name in name_to_pos:
                pi_index_map[gid] = name_to_pos[g.name]
            elif g.hier_pin and g.hier_pin in name_to_pos:
                pi_index_map[gid] = name_to_pos[g.hier_pin]
    else:
        for idx, gid in enumerate(flat_model.pi_ids):
            pi_index_map[gid] = idx

    dff_chain_loc: dict[int, tuple[str, int]] = {}
    scan_dff_set: set[int] = set()
    for sm in scan_modes:
        for ch in sm.chains:
            for cpos, dg in enumerate(ch.element_gate_ids):
                dff_chain_loc[dg] = (ch.name, cpos)
                scan_dff_set.add(dg)
    if not scan_dff_set and flat_model.dff_ids:
        scan_dff_set = {int(g) for g in flat_model.dff_ids}

    obs_pos = [int(g) for g in flat_model.po_ids]
    obs_dffs = [int(g) for g in sorted(scan_dff_set)]
    dff_data_pin = {
        dg: (1 if len(flat_model.gates[dg].fanins) >= 2 else 0)
        for dg in obs_dffs
        if flat_model.gates[dg].fanins
    }

    tied_map: dict[int, str] = dict(tied_gate_values or {})
    for g in flat_model.gates:
        if g.gate_type == GateType.TIE0:
            tied_map[g.gate_id] = "0"
        elif g.gate_type == GateType.TIE1:
            tied_map[g.gate_id] = "1"

    topo_order, _ = _build_comb_topo_order(flat_model)
    n_gates = len(flat_model.gates)
    clones = [Fault.from_dict(f.to_dict()) for f in faults]
    active = [f for f in clones if f.fault_class not in _DETECT_SKIP_CLASSES]

    for pat in pat_list:
        good_s = ["X"] * n_gates
        for gid in flat_model.pi_ids:
            pos = pi_index_map.get(gid)
            if pos is not None and pos < len(pat.pi_values):
                good_s[gid] = pat.pi_values[pos].upper()
            else:
                good_s[gid] = tied_map.get(gid, "X")
        for gid in flat_model.dff_ids:
            if gid in tied_map:
                good_s[gid] = tied_map[gid]
            elif gid in dff_chain_loc:
                cname, cpos = dff_chain_loc[gid]
                sl = pat.scan_loads.get(cname, "")
                good_s[gid] = sl[cpos].upper() if cpos < len(sl) else "X"
            elif f"dff_{gid}" in pat.scan_loads:
                good_s[gid] = pat.scan_loads[f"dff_{gid}"][0].upper()
            else:
                good_s[gid] = flat_model.gates[gid].init_val.upper()
        for gid in range(n_gates):
            g = flat_model.gates[gid]
            if g.gate_type == GateType.TIE0:
                good_s[gid] = "0"
            elif g.gate_type == GateType.TIE1:
                good_s[gid] = "1"
            elif g.gate_type == GateType.TIEX:
                good_s[gid] = "X"
            elif g.gate_type in (GateType.DLAT, GateType.RAM):
                good_s[gid] = tied_map.get(gid, g.init_val).upper()

        for gid in topo_order:
            g = flat_model.gates[gid]
            ins = [good_s[fi] if 0 <= fi < n_gates else "X" for fi in g.fanins]
            good_s[gid] = eval_gate_scalar(g.gate_type, ins)

        next_active: list[Fault] = []
        for f in active:
            if f.fault_id < 0 or f.gate_id < 0 or f.gate_id >= n_gates:
                next_active.append(f)
                continue
            if f.fault_type in (FaultType.SA0, FaultType.STR):
                fch = "0"
            elif f.fault_type in (FaultType.SA1, FaultType.STF):
                fch = "1"
            else:
                next_active.append(f)
                continue

            fs = list(good_s)
            if f.pin_index == -1:
                fs[f.gate_id] = fch
            elif flat_model.gates[f.gate_id].gate_type not in (GateType.DFF, GateType.DLAT, GateType.RAM):
                tg = flat_model.gates[f.gate_id]
                ins = [fch if idx == f.pin_index else fs[fi] for idx, fi in enumerate(tg.fanins)]
                fs[f.gate_id] = eval_gate_scalar(tg.gate_type, ins)

            start_rank = 0
            for gid in topo_order[start_rank:]:
                g = flat_model.gates[gid]
                if gid == f.gate_id:
                    continue
                ins = [fs[fi] if 0 <= fi < n_gates else "X" for fi in g.fanins]
                fs[gid] = eval_gate_scalar(g.gate_type, ins)

            det = False
            pos = False
            for po_gid in obs_pos:
                gv, fv = good_s[po_gid], fs[po_gid]
                if gv in ("0", "1"):
                    if fv in ("0", "1") and gv != fv:
                        det = True
                        break
                    if fv in ("X", "Z"):
                        pos = True
            if not det:
                for dg in obs_dffs:
                    dp = dff_data_pin.get(dg)
                    if dp is None:
                        continue
                    src = flat_model.gates[dg].fanins[dp]
                    gv = good_s[src] if 0 <= src < n_gates else "X"
                    fv = fch if (f.gate_id == dg and f.pin_index == dp) else (fs[src] if 0 <= src < n_gates else "X")
                    if gv in ("0", "1"):
                        if fv in ("0", "1") and gv != fv:
                            det = True
                            break
                        if fv in ("X", "Z"):
                            pos = True

            if det:
                f.fault_class = FaultClass.DS
                f.detected_pattern_id = pat.pattern_id
            elif pos:
                f.fault_class = FaultClass.PT
                next_active.append(f)
            else:
                next_active.append(f)
        active = next_active

    return [(f.fault_id, f.fault_class, f.detected_pattern_id) for f in clones]


__all__ = [
    "ALL_64",
    "BitParallelFaultSimulator",
    "FaultSimOptions",
    "FaultSimResult",
    "WORD_WIDTH",
    "Word4",
    "eval_gate_scalar",
    "eval_gate_word4",
    "make_const_word",
    "pack_lane_chars",
    "pack_pattern_batch",
    "simulate_reference_scalar",
    "unpack_word",
]
