"""Stage H Sequential Time-Frame Unrolling ATPG Engine (Phase 55, M069).

Implements bounded multi-time-frame expansion (``depth = 2..8+``) and 5-value
(``0/1/X/D/D'``) PODEM justification/propagation for:
- Non-scan ``DFF`` pipelines and partial-scan designs (``CLOCK_SEQUENTIAL`` / ``MULTIPLE_LOAD``).
- Transparent & clocked datapath latches (``GateType.DLAT``, DRC ``D6`` / ``seq_transparent``).
- Embedded ``GateType.RAM`` write-then-read sequences (``ram_sequential``).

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

from agent_mama.atpg.bit_parallel_sim import _build_comb_topo_order, _dff_data_pin_index, eval_gate_scalar
from agent_mama.atpg.podem import (
    _combine_gf,
    _eval_v5_gate,
    _gate_inversion,
    _non_controlling_value,
    _controlling_value,
    _v5_faulty,
    _v5_good,
    compute_scoap,
    ScoapMetrics,
)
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
    PatternType,
    ScanChain,
    ScanMode,
)
from agent_mama.errors import TessentCommandError


# =============================================================================
# Configuration & Summary Models
# =============================================================================


@dataclass(slots=True)
class SequentialAtpgOptions:
    """Configuration for multi-time-frame sequential ATPG (``set_pattern_type`` / ``set_atpg_limits``)."""

    pattern_mode: str = "basic_scan"  # basic_scan | clock_sequential | multiple_load
    sequential_depth: int = 0  # 0 = auto/off unless pattern_mode/ram requires >= 2
    multiple_load: bool = False
    ram_sequential: bool = False
    ram_depth: int = 2
    transparent_latches: bool = True
    abort_limit: int = 200
    max_patterns: int = 0  # 0 = unlimited
    cpu_time_limit: float = 0.0
    x_fill_mode: str = "random"  # random | 0 | 1 | X
    seed: int = 1

    def __post_init__(self) -> None:
        self.pattern_mode = str(self.pattern_mode).strip().lower()
        if self.pattern_mode not in ("basic_scan", "clock_sequential", "multiple_load"):
            raise TessentCommandError(
                f"Invalid pattern_mode '{self.pattern_mode}'; expected basic_scan, clock_sequential, or multiple_load.",
                code="CMD-005",
            )
        self.sequential_depth = int(self.sequential_depth)
        self.ram_depth = int(self.ram_depth)
        self.abort_limit = int(self.abort_limit)
        self.max_patterns = int(self.max_patterns)
        self.cpu_time_limit = float(self.cpu_time_limit)
        self.x_fill_mode = str(self.x_fill_mode).strip().lower()
        if self.x_fill_mode == "x":
            self.x_fill_mode = "X"
        if self.sequential_depth < 0 or self.sequential_depth > 32:
            raise TessentCommandError("Invalid -sequential depth; must be in 0..32.", code="CMD-005")
        if self.ram_depth < 1 or self.ram_depth > 32:
            raise TessentCommandError("Invalid -ram_depth; must be in 1..32.", code="CMD-005")
        if self.abort_limit < 0:
            raise TessentCommandError("Invalid -abort_limit; must be >= 0.", code="CMD-005")
        if self.x_fill_mode not in ("random", "0", "1", "X"):
            raise TessentCommandError(f"Invalid x_fill_mode '{self.x_fill_mode}'.", code="CMD-005")

    @property
    def effective_depth(self) -> int:
        """Maximum sequential time-frame depth to unroll when sequential solving runs."""
        d = self.sequential_depth
        if self.pattern_mode in ("clock_sequential", "multiple_load") and d < 2:
            d = 2
        if self.ram_sequential:
            d = max(d, self.ram_depth, 2)
        return d

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SeqAtpgRunResult:
    """Aggregated outcome from Phase 3 sequential time-frame ATPG (M069)."""

    patterns: list[Pattern] = field(default_factory=list)
    detected_ds: int = 0
    possible_detected_pt: int = 0
    possible_untested_pu: int = 0
    redundant_re: int = 0
    aborted_uc: int = 0
    aborted_uo: int = 0
    max_depth_used: int = 0
    total_backtracks: int = 0
    statistics: FaultStatistics | None = None


# =============================================================================
# Sequential Cell Pin Resolution Helpers
# =============================================================================


@dataclass(frozen=True, slots=True)
class _RamPins:
    data_in: int | None
    we_pin: int | None
    re_pin: int | None
    clk_pin: int | None
    addr_pins: tuple[int, ...]


def _resolve_latch_pins(flat_model: FlatModel, gid: int) -> tuple[int, int | None]:
    """Return ``(d_gid, en_gid)`` for a ``GateType.DLAT`` primitive."""
    g = flat_model.gates[gid]
    fanins = g.fanins
    if not fanins:
        return (-1, None)
    if len(fanins) == 1:
        return (fanins[0], None)

    n_gates = len(flat_model.gates)

    def _tok(fi: int) -> str:
        if 0 <= fi < n_gates:
            fg = flat_model.gates[fi]
            raw = (fg.hier_pin or fg.name).split("/")[-1].upper()
            return raw[5:] if raw.startswith("__IN_") else raw
        return ""

    d_idx: int | None = None
    en_gid: int | None = None
    en_idx: int | None = None
    for idx, fi in enumerate(fanins):
        tok = _tok(fi)
        if tok in ("D", "DI", "DIN", "MUX_2") and d_idx is None:
            d_idx = idx
        elif tok in ("G", "EN", "ENB", "GN", "CLK", "CK", "CP") and en_idx is None:
            en_idx = idx
            en_gid = fi

    if d_idx is None:
        if en_idx is not None:
            d_idx = 0 if en_idx != 0 else (1 if len(fanins) >= 2 else 0)
        else:
            d_idx = _dff_data_pin_index(flat_model, gid)
            if d_idx < 0 or d_idx >= len(fanins):
                d_idx = 0
    if en_gid is None:
        other = 1 - d_idx if d_idx in (0, 1) and len(fanins) >= 2 else (1 if d_idx == 0 else 0)
        if 0 <= other < len(fanins):
            en_gid = fanins[other]
    return (fanins[d_idx], en_gid)


def _resolve_ram_pins(flat_model: FlatModel, gid: int) -> _RamPins:
    """Resolve data, write-enable, read-enable, clock, and address pins on ``GateType.RAM``."""
    fanins = flat_model.gates[gid].fanins
    n_gates = len(flat_model.gates)

    def _pin_tag(fi: int) -> str:
        if 0 <= fi < n_gates:
            fg = flat_model.gates[fi]
            tok = (fg.hier_pin or fg.name).split("/")[-1].upper()
            if tok.startswith("__IN_"):
                tok = tok[5:]
            return tok
        return ""

    data_in: int | None = None
    we_pin: int | None = None
    re_pin: int | None = None
    clk_pin: int | None = None
    addrs: list[int] = []
    unmatched: list[int] = []

    for fi in fanins:
        tag = _pin_tag(fi)
        if tag in ("WE", "WEN", "WR", "WR_EN", "WEB", "W_EN") and we_pin is None:
            we_pin = fi
        elif tag in ("RE", "REN", "RD", "RD_EN", "REB", "R_EN") and re_pin is None:
            re_pin = fi
        elif tag in ("CK", "CLK", "CP", "CLKA", "CLKB") and clk_pin is None:
            clk_pin = fi
        elif (tag in ("D", "DI", "DIN", "WD", "WDATA", "D0", "DATA") or tag.startswith("DIN")) and data_in is None:
            data_in = fi
        elif tag in ("A", "AD", "ADDR", "A0", "A1", "A2", "A3") or tag.startswith(("ADDR", "A_")):
            addrs.append(fi)
        else:
            unmatched.append(fi)

    # Positional fallback if net names didn't encode explicit pin roles
    if data_in is None and we_pin is None and unmatched:
        # Fallback order: (D, WE[, RE, ADDR...])
        data_in = unmatched[0]
        if len(unmatched) >= 2:
            we_pin = unmatched[1]
        if len(unmatched) >= 3:
            re_pin = unmatched[2]
        if len(unmatched) >= 4:
            addrs.extend(unmatched[3:])
    else:
        for fi in unmatched:
            if data_in is None:
                data_in = fi
            elif we_pin is None:
                we_pin = fi
            elif re_pin is None:
                re_pin = fi
            else:
                addrs.append(fi)

    return _RamPins(
        data_in=data_in,
        we_pin=we_pin,
        re_pin=re_pin,
        clk_pin=clk_pin,
        addr_pins=tuple(addrs),
    )


def _eval_v5_mux(sel: str, d0: str, d1: str) -> str:
    return _eval_v5_gate(GateType.MUX, (sel, d0, d1))


# =============================================================================
# Persistent Multi-Frame Sequential Fault Simulator
# =============================================================================


def simulate_sequential_patterns(
    flat_model: FlatModel,
    faults: Sequence[Fault],
    patterns: Sequence[Pattern] | PatternSet,
    *,
    pi_order: Sequence[str] = (),
    po_order: Sequence[str] = (),
    scan_modes: Sequence[ScanMode] = (),
    tied_gate_values: Mapping[int, str] | None = None,
    possible_credit: float = 0.5,
    transparent_latches: bool = True,
) -> SeqAtpgRunResult:
    """Simulate multi-frame sequential patterns with persistent state across frames."""
    pat_list = list(patterns.patterns) if isinstance(patterns, PatternSet) else list(patterns)
    res = SeqAtpgRunResult()
    if not pat_list or not flat_model.gates:
        res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
        return res

    n_gates = len(flat_model.gates)
    eff_pi = tuple(pi_order) if pi_order else tuple(
        flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
    )
    eff_po = tuple(po_order) if po_order else tuple(
        flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
    )

    pi_index_map: dict[int, int] = {}
    name_to_pi_pos = {p: idx for idx, p in enumerate(eff_pi)}
    for gid in flat_model.pi_ids:
        g = flat_model.gates[gid]
        if g.hier_pin and g.hier_pin in name_to_pi_pos:
            pi_index_map[gid] = name_to_pi_pos[g.hier_pin]
        elif g.name in name_to_pi_pos:
            pi_index_map[gid] = name_to_pi_pos[g.name]

    po_name_map: dict[str, int] = {}
    for gid in flat_model.po_ids:
        g = flat_model.gates[gid]
        if g.hier_pin:
            po_name_map[g.hier_pin] = int(gid)
        po_name_map[g.name] = int(gid)
    obs_pos = [po_name_map[p] for p in eff_po if p in po_name_map] or [int(g) for g in flat_model.po_ids]

    dff_chain_loc: dict[int, tuple[str, int]] = {}
    scan_dff_set: set[int] = set()
    for sm in scan_modes:
        for ch in sm.chains:
            for cpos, dg in enumerate(ch.element_gate_ids):
                dff_chain_loc[dg] = (ch.name, cpos)
                scan_dff_set.add(dg)

    dff_d_pins = {int(dg): _dff_data_pin_index(flat_model, int(dg)) for dg in flat_model.dff_ids}
    latch_pins = {int(lg): _resolve_latch_pins(flat_model, int(lg)) for lg in flat_model.dlat_ids}
    ram_pins = {int(rg): _resolve_ram_pins(flat_model, int(rg)) for rg in flat_model.ram_ids}

    tied_map: dict[int, str] = dict(tied_gate_values or {})
    for g in flat_model.gates:
        if g.gate_type == GateType.TIE0:
            tied_map[g.gate_id] = "0"
        elif g.gate_type == GateType.TIE1:
            tied_map[g.gate_id] = "1"

    topo_order, _ = _build_comb_topo_order(flat_model)
    dlat_set = set(flat_model.dlat_ids)
    ram_set = set(flat_model.ram_ids)

    def _run_sequence(
        pat: Pattern,
        inject_fault: Fault | None = None,
    ) -> tuple[list[list[str]], list[dict[int, str]]]:
        """Execute all frames ``0..K-1`` under optional persistent stuck-at fault."""
        if pat.frames:
            frame_dicts = list(pat.frames)
        else:
            frame_dicts = [
                {
                    "pi_values": pat.pi_values,
                    "scan_loads": pat.scan_loads,
                }
            ]

        n_frames = len(frame_dicts)
        res.max_depth_used = max(res.max_depth_used, n_frames)

        # Persistent sequential machine state across frames
        dff_state: dict[int, str] = {}
        for dg in flat_model.dff_ids:
            if dg in scan_dff_set:
                loc = dff_chain_loc.get(dg)
                sbits = pat.scan_loads.get(loc[0], "") if loc else ""
                if loc and loc[1] < len(sbits):
                    dff_state[dg] = sbits[loc[1]]
                else:
                    dff_state[dg] = pat.scan_loads.get(f"dff_{dg}", "X")
            else:
                iv = str(flat_model.gates[dg].init_val).upper()
                dff_state[dg] = iv if iv in ("0", "1") else "X"

        latch_state: dict[int, str] = {
            int(lg): (str(flat_model.gates[lg].init_val).upper() if str(flat_model.gates[lg].init_val).upper() in ("0", "1") else "X")
            for lg in flat_model.dlat_ids
        }
        ram_mem: dict[int, dict[tuple[str, ...], str]] = {int(rg): {} for rg in flat_model.ram_ids}

        fgid = inject_fault.gate_id if inject_fault is not None else -1
        fpin = inject_fault.pin_index if inject_fault is not None else -1
        fval = (
            "0"
            if (inject_fault is not None and inject_fault.fault_type in (FaultType.SA0, FaultType.STR))
            else "1"
        )

        po_hist: list[list[str]] = []
        scan_cap_hist: list[dict[int, str]] = []

        for f_idx, fdict in enumerate(frame_dicts):
            pi_str = str(fdict.get("pi_values", pat.pi_values))
            if f_idx > 0 and "scan_loads" in fdict and isinstance(fdict["scan_loads"], Mapping):
                smap = fdict["scan_loads"]
                for dg in scan_dff_set:
                    loc = dff_chain_loc.get(dg)
                    sbits = smap.get(loc[0], "") if loc else ""
                    if loc and loc[1] < len(sbits):
                        dff_state[dg] = sbits[loc[1]]

            vals = ["X"] * n_gates
            for gid in flat_model.pi_ids:
                pidx = pi_index_map.get(gid)
                raw_ch = pi_str[pidx] if (pidx is not None and pidx < len(pi_str)) else "X"
                v = tied_map.get(gid, raw_ch if raw_ch in ("0", "1", "X", "Z") else "X")
                if gid == fgid and fpin == -1:
                    v = fval
                vals[gid] = v

            for gid in flat_model.dff_ids:
                v = tied_map.get(gid, dff_state.get(gid, "X"))
                if gid == fgid and fpin == -1:
                    v = fval
                vals[gid] = v

            for gid in range(n_gates):
                g = flat_model.gates[gid]
                if g.gate_type == GateType.TIE0:
                    vals[gid] = fval if (gid == fgid and fpin == -1) else "0"
                elif g.gate_type == GateType.TIE1:
                    vals[gid] = fval if (gid == fgid and fpin == -1) else "1"
                elif g.gate_type == GateType.TIEX:
                    vals[gid] = fval if (gid == fgid and fpin == -1) else "X"

            # Settle combinational logic + latches + RAM reads (2 passes handle latch-forward propagation)
            for _ in range(2):
                for lg in dlat_set:
                    if lg in tied_map:
                        vals[lg] = tied_map[lg]
                    else:
                        d_gid, en_gid = latch_pins[lg]
                        d_v = fval if (lg == fgid and fpin >= 0 and d_gid == flat_model.gates[lg].fanins[fpin]) else (vals[d_gid] if 0 <= d_gid < n_gates else "X")
                        en_v = "1" if en_gid is None else (fval if (lg == fgid and fpin >= 0 and en_gid == flat_model.gates[lg].fanins[fpin]) else vals[en_gid])
                        if flat_model.gates[lg].clock_polarity < 0:
                            en_v = "1" if en_v == "0" else ("0" if en_v == "1" else en_v)
                        if en_v == "1":
                            vals[lg] = d_v
                        elif en_v == "0":
                            vals[lg] = latch_state[lg]
                        elif transparent_latches and d_v == latch_state[lg]:
                            vals[lg] = d_v
                        else:
                            vals[lg] = "X"
                    if lg == fgid and fpin == -1:
                        vals[lg] = fval

                for rg in ram_set:
                    rp = ram_pins[rg]
                    if rg in tied_map:
                        vals[rg] = tied_map[rg]
                    else:
                        fanins = flat_model.gates[rg].fanins
                        def _rval(pin_g: int | None) -> str:
                            if pin_g is None or pin_g < 0 or pin_g >= n_gates:
                                return "X"
                            if rg == fgid and fpin >= 0 and fpin < len(fanins) and fanins[fpin] == pin_g:
                                return fval
                            return vals[pin_g]

                        re_v = "1" if rp.re_pin is None else _rval(rp.re_pin)
                        we_v = "0" if rp.we_pin is None else _rval(rp.we_pin)
                        akey = tuple(_rval(a) for a in rp.addr_pins)
                        if re_v == "1" and we_v != "1" and all(a in ("0", "1") for a in akey):
                            vals[rg] = ram_mem[rg].get(akey, "X")
                        else:
                            vals[rg] = "X"
                    if rg == fgid and fpin == -1:
                        vals[rg] = fval

                for gid in topo_order:
                    g = flat_model.gates[gid]
                    in_v = [
                        fval if (gid == fgid and idx == fpin) else (vals[fi] if 0 <= fi < n_gates else "X")
                        for idx, fi in enumerate(g.fanins)
                    ]
                    out_v = eval_gate_scalar(g.gate_type, in_v)
                    if gid == fgid and fpin == -1:
                        out_v = fval
                    elif gid in tied_map:
                        out_v = tied_map[gid]
                    vals[gid] = out_v

            po_hist.append([vals[pg] for pg in obs_pos])
            cap_map: dict[int, str] = {}
            for dg in scan_dff_set:
                dp = dff_d_pins.get(dg, -1)
                fanins = flat_model.gates[dg].fanins
                if 0 <= dp < len(fanins):
                    if dg == fgid and fpin == dp:
                        cap_map[dg] = fval
                    else:
                        cap_map[dg] = vals[fanins[dp]]
            scan_cap_hist.append(cap_map)

            # Advance persistent memory / DFF / latch state to next cycle
            next_dff = dict(dff_state)
            for dg in flat_model.dff_ids:
                if dg == fgid and fpin == -1:
                    next_dff[dg] = fval
                    continue
                dp = dff_d_pins.get(dg, -1)
                fanins = flat_model.gates[dg].fanins
                if 0 <= dp < len(fanins):
                    if dg == fgid and fpin == dp:
                        next_dff[dg] = fval
                    else:
                        next_dff[dg] = vals[fanins[dp]]
            dff_state = next_dff

            for lg in dlat_set:
                latch_state[lg] = fval if (lg == fgid and fpin == -1) else vals[lg]

            for rg in ram_set:
                rp = ram_pins[rg]
                fanins = flat_model.gates[rg].fanins
                def _wval(pin_g: int | None) -> str:
                    if pin_g is None or pin_g < 0 or pin_g >= n_gates:
                        return "X"
                    if rg == fgid and fpin >= 0 and fpin < len(fanins) and fanins[fpin] == pin_g:
                        return fval
                    return vals[pin_g]

                we_v = "0" if rp.we_pin is None else _wval(rp.we_pin)
                akey = tuple(_wval(a) for a in rp.addr_pins)
                if we_v == "1" and all(a in ("0", "1") for a in akey):
                    ram_mem[rg][akey] = _wval(rp.data_in)

        return po_hist, scan_cap_hist

    good_cache = [_run_sequence(pat, None) for pat in pat_list]
    # Populate expected PO & scan_unloads on Pattern
    for pat, (g_po_hist, g_cap_hist) in zip(pat_list, good_cache):
        if g_po_hist:
            pat.po_expected = "".join(g_po_hist[-1])
        if pat.frames and len(pat.frames) == len(g_po_hist):
            updated_frames = []
            for fdict, f_pos in zip(pat.frames, g_po_hist):
                nd = dict(fdict)
                nd["po_expected"] = "".join(f_pos)
                updated_frames.append(nd)
            pat.frames = tuple(updated_frames)
        if scan_modes and g_cap_hist:
            last_cap = g_cap_hist[-1]
            for sm in scan_modes:
                for ch in sm.chains:
                    if len(ch.element_gate_ids) > 0:
                        pat.scan_unloads[ch.name] = "".join(last_cap.get(dg, "X") for dg in ch.element_gate_ids)

    active_faults = [
        f
        for f in faults
        if f.fault_class not in (FaultClass.DS, FaultClass.DI, FaultClass.DR, FaultClass.DF, FaultClass.TI, FaultClass.BL, FaultClass.UU, FaultClass.RE)
        and f.fault_type in (FaultType.SA0, FaultType.SA1)
    ]

    for fault in active_faults:
        detected = False
        posdet = False
        det_pid: int | None = None

        for pat, (g_po_hist, g_cap_hist) in zip(pat_list, good_cache):
            f_po_hist, f_cap_hist = _run_sequence(pat, fault)
            for t_idx in range(len(g_po_hist)):
                for gv, fv in zip(g_po_hist[t_idx], f_po_hist[t_idx]):
                    if gv in ("0", "1") and fv in ("0", "1") and gv != fv:
                        detected = True
                        det_pid = pat.pattern_id
                        break
                    if gv in ("0", "1") and fv == "X":
                        posdet = True
                if detected:
                    break
                if t_idx == len(g_po_hist) - 1 or (pat.pattern_type == PatternType.MULTIPLE_LOAD):
                    for dg, gv in g_cap_hist[t_idx].items():
                        fv = f_cap_hist[t_idx].get(dg, "X")
                        if gv in ("0", "1") and fv in ("0", "1") and gv != fv:
                            detected = True
                            det_pid = pat.pattern_id
                            break
                        if gv in ("0", "1") and fv == "X":
                            posdet = True
                if detected:
                    break
            if detected:
                break

        if detected:
            fault.fault_class = FaultClass.DS
            fault.detected_pattern_id = det_pid
            res.detected_ds += fault.equivalent_count
        elif posdet:
            fault.fault_class = FaultClass.PT
            res.possible_detected_pt += fault.equivalent_count

    res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
    return res


# =============================================================================
# Time-Frame Expansion & Multi-Frame 5-Value PODEM Solver
# =============================================================================


@dataclass(slots=True)
class _UnrolledContext:
    """Expanded ``depth``-frame combinational DAG mirroring sequential boundaries."""

    depth: int
    n_base: int
    umodel: FlatModel
    topo_order: list[int]
    controllable_pis: set[int]
    obs_pos: set[int]
    obs_dff_srcs: dict[int, int]  # (unrolled_scan_dff_capture_gid -> frame_idx)
    fixed_values: dict[int, str]
    frame_pi_map: dict[tuple[int, int], int]  # (frame_idx, base_pi_gid) -> unrolled_gid
    frame_scan_map: dict[tuple[int, int], int]  # (frame_idx, base_dff_gid) -> unrolled_gid
    seq_pin_slots: dict[tuple[int, int], list[tuple[int, int]]]  # (base_seq_gid, base_fpin) -> [(unrolled_gid, slot)]
    scoap: ScoapMetrics


def _build_unrolled_context(
    flat_model: FlatModel,
    *,
    depth: int,
    scan_dffs: set[int],
    obs_pos_base: Sequence[int],
    dff_d_pins: Mapping[int, int],
    latch_pins: Mapping[int, tuple[int, int | None]],
    ram_pins: Mapping[int, _RamPins],
    fixed_base: Mapping[int, str],
    multiple_load: bool,
    ram_sequential: bool,
    transparent_latches: bool,
) -> _UnrolledContext:
    n_base = len(flat_model.gates)
    um = FlatModel(design_name=f"{flat_model.design_name}_k{depth}")
    gate_map: dict[tuple[int, int], int] = {}
    frame_pi_map: dict[tuple[int, int], int] = {}
    frame_scan_map: dict[tuple[int, int], int] = {}
    fixed_unrolled: dict[int, str] = {}
    controllable_pis: set[int] = set()
    obs_pos_unrolled: set[int] = set()
    obs_dff_srcs: dict[int, int] = {}
    seq_pin_slots: dict[tuple[int, int], list[tuple[int, int]]] = {}

    obs_po_set = set(obs_pos_base)
    dlat_set = set(flat_model.dlat_ids)
    ram_set = set(flat_model.ram_ids)

    def _get(t: int, base_gid: int) -> int:
        if 0 <= t < depth and 0 <= base_gid < n_base:
            return gate_map[(t, base_gid)]
        return um.add_gate(GateType.TIEX, f"t{t}_oob_{base_gid}")

    def _reg_pin_slot(base_gid: int, base_fi_gid: int | None, u_consumer: int, slot: int) -> None:
        if base_fi_gid is None or base_fi_gid < 0:
            return
        bg = flat_model.gates[base_gid]
        for idx, fi in enumerate(bg.fanins):
            if fi == base_fi_gid:
                seq_pin_slots.setdefault((base_gid, idx), []).append((u_consumer, slot))

    # Pass 1: allocate placeholder gates per frame (preserve base ordering cleanly)
    for t in range(depth):
        for gid in range(n_base):
            bg = flat_model.gates[gid]
            gt = bg.gate_type
            uname = f"f{t}_{bg.name}"

            if gt == GateType.PI:
                ug = um.add_gate(GateType.PI, uname, hier_pin=bg.hier_pin)
                frame_pi_map[(t, gid)] = ug
                if gid in fixed_base:
                    fixed_unrolled[ug] = fixed_base[gid]
                else:
                    controllable_pis.add(ug)
            elif gt == GateType.DFF:
                if gid in scan_dffs and (t == 0 or multiple_load):
                    ug = um.add_gate(GateType.PI, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                    frame_scan_map[(t, gid)] = ug
                    if gid in fixed_base:
                        fixed_unrolled[ug] = fixed_base[gid]
                    else:
                        controllable_pis.add(ug)
                elif t == 0:
                    iv = str(bg.init_val).upper()
                    init_gt = GateType.TIE0 if iv == "0" else (GateType.TIE1 if iv == "1" else GateType.TIEX)
                    ug = um.add_gate(init_gt, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                    if gid in fixed_base:
                        fixed_unrolled[ug] = fixed_base[gid]
                else:
                    ug = um.add_gate(GateType.BUF, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                    if gid in fixed_base:
                        fixed_unrolled[ug] = fixed_base[gid]
            elif gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
                ug = um.add_gate(gt, uname, hier_pin=bg.hier_pin)
            elif gt == GateType.DLAT:
                # Replaced by MUX / BUF expansion below
                ug = um.add_gate(GateType.BUF, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                if gid in fixed_base:
                    fixed_unrolled[ug] = fixed_base[gid]
            elif gt == GateType.RAM:
                ug = um.add_gate(GateType.TIEX, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin)
                if gid in fixed_base:
                    fixed_unrolled[ug] = fixed_base[gid]
            else:
                ug = um.add_gate(gt, uname, hier_instance=bg.hier_instance, hier_pin=bg.hier_pin, cell_name=bg.cell_name)
                if gid in fixed_base:
                    fixed_unrolled[ug] = fixed_base[gid]
                if gt == GateType.PO and gid in obs_po_set:
                    obs_pos_unrolled.add(ug)

            gate_map[(t, gid)] = ug

    # Pass 2: connect fanins including cross-frame DFF, DLAT MUX, and RAM write->read edges
    tie_x_gate = um.add_gate(GateType.TIEX, "__seq_uninit_X")
    tie_1_gate = um.add_gate(GateType.TIE1, "__seq_const_1")

    for t in range(depth):
        for gid in range(n_base):
            bg = flat_model.gates[gid]
            gt = bg.gate_type
            ug = gate_map[(t, gid)]

            if gt == GateType.PI or gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
                continue
            if gt == GateType.DFF:
                if gid in scan_dffs and (t == 0 or multiple_load):
                    continue
                if t == 0:
                    continue
                dp = dff_d_pins.get(gid, 0)
                if 0 <= dp < len(bg.fanins):
                    src_u = _get(t - 1, bg.fanins[dp])
                    um.gates[ug].fanins = (src_u,)
                    seq_pin_slots.setdefault((gid, dp), []).append((ug, 0))
                else:
                    um.gates[ug].gate_type = GateType.TIEX
                    um.gates[ug].fanins = ()
                continue
            if gt == GateType.DLAT:
                d_b, en_b = latch_pins[gid]
                d_u = _get(t, d_b) if d_b >= 0 else tie_x_gate
                prev_u = _get(t - 1, gid) if t > 0 else tie_x_gate
                if en_b is None:
                    um.gates[ug].gate_type = GateType.BUF
                    um.gates[ug].fanins = (d_u if transparent_latches else prev_u,)
                    if transparent_latches:
                        _reg_pin_slot(gid, d_b, ug, 0)
                else:
                    en_u = _get(t, en_b)
                    if bg.clock_polarity < 0:
                        inv_en = um.add_gate(GateType.INV, f"f{t}_{bg.name}_enn", fanins=(en_u,))
                        _reg_pin_slot(gid, en_b, inv_en, 0)
                        en_u = inv_en
                    else:
                        _reg_pin_slot(gid, en_b, ug, 0)
                    um.gates[ug].gate_type = GateType.MUX
                    # MUX(sel=en, d0=prev_u, d1=d_u): transparent when en=1, holds when en=0
                    um.gates[ug].fanins = (en_u, prev_u, d_u)
                    _reg_pin_slot(gid, d_b, ug, 2)
                continue
            if gt == GateType.RAM:
                if not ram_sequential or t == 0:
                    continue
                rp = ram_pins[gid]
                if rp.data_in is None:
                    continue
                cur_expr = tie_x_gate
                re_u = _get(t, rp.re_pin) if rp.re_pin is not None else tie_1_gate
                for tw in range(t):
                    we_w = _get(tw, rp.we_pin) if rp.we_pin is not None else tie_1_gate
                    cond_terms: list[tuple[int, int | None]] = [(re_u, rp.re_pin), (we_w, rp.we_pin)]
                    for ai, a_base in enumerate(rp.addr_pins):
                        eq_u = um.add_gate(
                            GateType.XNOR,
                            f"f{t}_{bg.name}_w{tw}_aeq{ai}",
                            fanins=(_get(t, a_base), _get(tw, a_base)),
                        )
                        _reg_pin_slot(gid, a_base, eq_u, 0)
                        _reg_pin_slot(gid, a_base, eq_u, 1)
                        cond_terms.append((eq_u, None))
                    hit_u = cond_terms[0][0]
                    for c_idx, (ct, pin_src) in enumerate(cond_terms[1:], 1):
                        and_g = um.add_gate(
                            GateType.AND,
                            f"f{t}_{bg.name}_w{tw}_hit{c_idx}",
                            fanins=(hit_u, ct),
                        )
                        if c_idx == 1 and cond_terms[0][1] is not None:
                            _reg_pin_slot(gid, cond_terms[0][1], and_g, 0)
                        if pin_src is not None:
                            _reg_pin_slot(gid, pin_src, and_g, 1)
                        hit_u = and_g
                    wdata_u = _get(tw, rp.data_in)
                    mux_rd = um.add_gate(
                        GateType.MUX,
                        f"f{t}_{bg.name}_w{tw}_rd",
                        fanins=(hit_u, cur_expr, wdata_u),
                    )
                    _reg_pin_slot(gid, rp.data_in, mux_rd, 2)
                    cur_expr = mux_rd
                um.gates[ug].gate_type = GateType.BUF
                um.gates[ug].fanins = (cur_expr,)
                continue

            um.gates[ug].fanins = tuple(_get(t, fi) for fi in bg.fanins)

        # Observable scan DFF data capture sources at end of frame
        if t == depth - 1 or multiple_load:
            for dg in scan_dffs:
                dp = dff_d_pins.get(dg, 0)
                dfanins = flat_model.gates[dg].fanins
                if 0 <= dp < len(dfanins):
                    obs_dff_srcs[_get(t, dfanins[dp])] = t

    um.rebuild_fanouts()
    topo_order, _ = _build_comb_topo_order(um)
    scoap = compute_scoap(
        um,
        obs_pos=sorted(obs_pos_unrolled),
        obs_dff_data_srcs=sorted(obs_dff_srcs.keys()),
        fixed_values=fixed_unrolled,
    )
    return _UnrolledContext(
        depth=depth,
        n_base=n_base,
        umodel=um,
        topo_order=topo_order,
        controllable_pis=controllable_pis,
        obs_pos=obs_pos_unrolled,
        obs_dff_srcs=obs_dff_srcs,
        fixed_values=fixed_unrolled,
        frame_pi_map=frame_pi_map,
        frame_scan_map=frame_scan_map,
        seq_pin_slots=seq_pin_slots,
        scoap=scoap,
    )


class _MultiFramePodemSolver:
    """5-value PODEM solver injecting permanent base fault across all ``K`` frames simultaneously."""

    def __init__(
        self,
        ctx: _UnrolledContext,
        fault: Fault,
        *,
        abort_limit: int = 200,
        deadline: float | None = None,
    ) -> None:
        self.ctx = ctx
        self.um = ctx.umodel
        self.fault = fault
        self.abort_limit = abort_limit
        self.deadline = deadline
        self.n_gates = len(self.um.gates)
        self.stuck_val = "0" if fault.fault_type in (FaultType.SA0, FaultType.STR) else "1"
        self.excite_val = "1" if self.stuck_val == "0" else "0"

        self.topo_set = set(ctx.topo_order)
        self.fault_sites: dict[int, int] = {
            t * ctx.n_base + fault.gate_id: t for t in range(ctx.depth)
        }
        self.pin_slot_overrides: dict[int, set[int]] = {}
        if fault.pin_index >= 0:
            for ug_cons, slot in ctx.seq_pin_slots.get((fault.gate_id, fault.pin_index), ()):
                self.pin_slot_overrides.setdefault(ug_cons, set()).add(slot)
        self.assign: dict[int, str] = {
            gid: val
            for gid, val in ctx.fixed_values.items()
            if gid in ctx.controllable_pis and val in ("0", "1")
        }
        self.backtracks = 0
        self.aborted = False
        self.ever_excited = False

    def solve(self) -> tuple[bool, bool, int]:
        ok = self._search()
        return ok, self.aborted, self.backtracks

    def _compute_state(self) -> tuple[list[str], bool, bool, list[int]]:
        vals = ["X"] * self.n_gates
        for gid in self.um.pi_ids:
            vals[gid] = self.assign.get(gid, self.ctx.fixed_values.get(gid, "X"))
        for gid in range(self.n_gates):
            gt = self.um.gates[gid].gate_type
            if gt == GateType.TIE0:
                vals[gid] = "0"
            elif gt == GateType.TIE1:
                vals[gid] = "1"
            elif gt == GateType.TIEX:
                vals[gid] = "X"

        fpin = self.fault.pin_index
        if fpin == -1:
            for ug in self.fault_sites:
                if ug not in self.topo_set:
                    vals[ug] = _combine_gf(_v5_good(vals[ug]), self.stuck_val)

        for gid in self.ctx.topo_order:
            g = self.um.gates[gid]
            in_v5 = [vals[fi] if 0 <= fi < self.n_gates else "X" for fi in g.fanins]
            if gid in self.pin_slot_overrides:
                ov_slots = self.pin_slot_overrides[gid]
                g_out = eval_gate_scalar(g.gate_type, [_v5_good(x) for x in in_v5])
                f_in = [
                    self.stuck_val if idx in ov_slots else _v5_faulty(x)
                    for idx, x in enumerate(in_v5)
                ]
                f_out = eval_gate_scalar(g.gate_type, f_in)
                vals[gid] = _combine_gf(g_out, f_out)
            elif gid in self.fault_sites:
                if fpin == -1:
                    g_out = eval_gate_scalar(g.gate_type, [_v5_good(x) for x in in_v5])
                    vals[gid] = _combine_gf(g_out, self.stuck_val)
                else:
                    g_out = eval_gate_scalar(g.gate_type, [_v5_good(x) for x in in_v5])
                    f_in = [
                        self.stuck_val if idx == fpin else _v5_faulty(x)
                        for idx, x in enumerate(in_v5)
                    ]
                    f_out = eval_gate_scalar(g.gate_type, f_in)
                    vals[gid] = _combine_gf(g_out, f_out)
            else:
                vals[gid] = _eval_v5_gate(g.gate_type, in_v5)

            if gid in self.ctx.fixed_values:
                fv = self.ctx.fixed_values[gid]
                if fv in ("0", "1"):
                    gv = _v5_good(vals[gid])
                    if gv in ("0", "1") and gv != fv:
                        return vals, False, True, []
                    if gid not in self.fault_sites:
                        vals[gid] = fv

        # Detection at any unrolled PO or observable scan capture input
        for pg in self.ctx.obs_pos:
            if vals[pg] in ("D", "D'"):
                return vals, True, False, []
        for sg in self.ctx.obs_dff_srcs:
            if vals[sg] in ("D", "D'"):
                return vals, True, False, []

        # Excitation tracking across unrolled copies
        any_excited = False
        all_conflict = True
        if self.pin_slot_overrides:
            for ug_c, slots in sorted(self.pin_slot_overrides.items(), reverse=True):
                tg_c = self.um.gates[ug_c]
                if vals[ug_c] in ("D", "D'"):
                    any_excited = True
                    all_conflict = False
                elif any(s < len(tg_c.fanins) and vals[tg_c.fanins[s]] != self.stuck_val for s in slots):
                    all_conflict = False
        else:
            for ug in self.fault_sites:
                if fpin == -1:
                    if vals[ug] in ("D", "D'"):
                        any_excited = True
                        all_conflict = False
                    elif vals[ug] == "X":
                        all_conflict = False
                else:
                    tg = self.um.gates[ug]
                    if fpin < len(tg.fanins):
                        src = tg.fanins[fpin]
                        if vals[ug] in ("D", "D'"):
                            any_excited = True
                            all_conflict = False
                        elif vals[src] != self.stuck_val:
                            all_conflict = False

        if any_excited:
            self.ever_excited = True
        elif all_conflict:
            return vals, False, True, []

        d_frontier: list[int] = []
        for gid in self.ctx.topo_order:
            if vals[gid] != "X":
                continue
            g = self.um.gates[gid]
            if any(0 <= fi < self.n_gates and vals[fi] in ("D", "D'") for fi in g.fanins):
                d_frontier.append(gid)
        return vals, False, False, d_frontier

    def _x_path_exists(self, vals: Sequence[str], d_frontier: Sequence[int]) -> bool:
        if not d_frontier:
            return False
        seen = set(d_frontier)
        stack = list(d_frontier)
        while stack:
            cur = stack.pop()
            if cur in self.ctx.obs_pos or cur in self.ctx.obs_dff_srcs:
                return True
            for fo in self.um.gates[cur].fanouts:
                if fo in self.ctx.obs_pos and vals[fo] in ("X", "D", "D'"):
                    return True
                if fo < self.n_gates and fo not in seen and vals[fo] in ("X", "D", "D'"):
                    seen.add(fo)
                    stack.append(fo)
        return False

    def _get_objective(self, vals: Sequence[str], d_frontier: Sequence[int]) -> tuple[int, str] | None:
        # Excite lowest-observability-cost (earliest/closest to PO) unexcited fault copy first
        fpin = self.fault.pin_index
        if fpin < 0:
            ordered_sites = sorted(
                (kv for kv in self.fault_sites.items() if self.ctx.scoap.co[kv[0]] < 10**8),
                key=lambda kv: (self.ctx.scoap.co[kv[0]], kv[1]),
            )
        else:
            def _site_co(kv: tuple[int, int]) -> int:
                tg = self.um.gates[kv[0]]
                if fpin < len(tg.fanins) and 0 <= tg.fanins[fpin] < self.n_gates:
                    return self.ctx.scoap.co[tg.fanins[fpin]]
                return self.ctx.scoap.co[kv[0]]

            ordered_sites = sorted(
                (kv for kv in self.fault_sites.items() if _site_co(kv) < 10**8),
                key=lambda kv: (_site_co(kv), kv[1]),
            )
        fpin = self.fault.pin_index
        any_d_exists = bool(d_frontier)

        if not any_d_exists:
            if self.pin_slot_overrides:
                for ug_c, slots in sorted(self.pin_slot_overrides.items(), key=lambda kv: self.ctx.scoap.co[kv[0]]):
                    if self.ctx.scoap.co[ug_c] >= 10**8:
                        continue
                    tg_c = self.um.gates[ug_c]
                    for s in slots:
                        if s < len(tg_c.fanins):
                            src = tg_c.fanins[s]
                            if vals[src] == "X":
                                return (src, self.excite_val)
                    if tg_c.gate_type == GateType.MUX and len(tg_c.fanins) >= 3 and vals[tg_c.fanins[0]] == "X":
                        return (tg_c.fanins[0], "1" if 2 in slots else "0")
            else:
                for ug, _ in ordered_sites:
                    if fpin == -1:
                        if vals[ug] == "X" and (
                            self.ctx.scoap.cc1[ug] < 10**8 if self.excite_val == "1" else self.ctx.scoap.cc0[ug] < 10**8
                        ):
                            return (ug, self.excite_val)
                    else:
                        tg = self.um.gates[ug]
                        if fpin < len(tg.fanins):
                            src = tg.fanins[fpin]
                            if vals[src] == "X":
                                return (src, self.excite_val)
                            nc = _non_controlling_value(tg.gate_type)
                            if nc is not None and vals[ug] == "X":
                                for idx, fi in enumerate(tg.fanins):
                                    if idx != fpin and vals[fi] == "X":
                                        return (fi, nc)
                            if tg.gate_type in (GateType.XOR, GateType.XNOR) and vals[ug] == "X":
                                for idx, fi in enumerate(tg.fanins):
                                    if idx != fpin and vals[fi] == "X" and min(self.ctx.scoap.cc0[fi], self.ctx.scoap.cc1[fi]) < 10**8:
                                        pref = "0" if self.ctx.scoap.cc0[fi] <= self.ctx.scoap.cc1[fi] else "1"
                                        return (fi, pref)

        if not d_frontier or not self._x_path_exists(vals, d_frontier):
            # Try exciting another copy at an earlier frame if current frontier is blocked
            for ug, _ in ordered_sites:
                if fpin == -1 and vals[ug] == "X":
                    return (ug, self.excite_val)
            return None

        # Unique sensitization when single gate on D-frontier
        if len(d_frontier) == 1:
            dg = self.um.gates[d_frontier[0]]
            nc = _non_controlling_value(dg.gate_type)
            unass = [fi for fi in dg.fanins if vals[fi] == "X"]
            if nc is not None and unass:
                tgt = max(unass, key=lambda g: self.ctx.scoap.cc0[g] if nc == "0" else self.ctx.scoap.cc1[g])
                return (tgt, nc)

        for dg_id in sorted(d_frontier, key=lambda g: self.ctx.scoap.co[g]):
            dg = self.um.gates[dg_id]
            nc = _non_controlling_value(dg.gate_type)
            unass = [fi for fi in dg.fanins if vals[fi] == "X"]
            if not unass:
                continue
            if nc is not None:
                return (
                    min(unass, key=lambda g: self.ctx.scoap.cc0[g] if nc == "0" else self.ctx.scoap.cc1[g]),
                    nc,
                )
            if dg.gate_type == GateType.MUX and len(dg.fanins) >= 3:
                sel, d0, d1 = dg.fanins[0], dg.fanins[1], dg.fanins[2]
                if vals[sel] in ("D", "D'"):
                    if vals[d0] in ("0", "1") and vals[d1] == "X":
                        return (d1, "1" if vals[d0] == "0" else "0")
                    if vals[d1] in ("0", "1") and vals[d0] == "X":
                        return (d0, "1" if vals[d1] == "0" else "0")
            best_in = min(unass, key=lambda g: min(self.ctx.scoap.cc0[g], self.ctx.scoap.cc1[g]))
            pref = "0" if self.ctx.scoap.cc0[best_in] <= self.ctx.scoap.cc1[best_in] else "1"
            return (best_in, pref)
        return None

    def _backtrace(self, obj_gid: int, obj_val: str, vals: Sequence[str]) -> tuple[int, str] | None:
        cur = obj_gid
        val = obj_val
        visited: set[int] = set()
        scoap = self.ctx.scoap

        while cur not in self.ctx.controllable_pis:
            if cur in visited or cur < 0 or cur >= self.n_gates:
                return None
            visited.add(cur)
            g = self.um.gates[cur]
            gt = g.gate_type
            if gt in (GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.PI):
                return None

            cval = _controlling_value(gt)
            if _gate_inversion(gt):
                val = "0" if val == "1" else "1"

            unass = [fi for fi in g.fanins if 0 <= fi < self.n_gates and vals[fi] == "X"]
            if not unass:
                return None

            if gt == GateType.MUX and len(g.fanins) >= 3:
                sel, d0, d1 = g.fanins[0], g.fanins[1], g.fanins[2]
                if vals[sel] in ("0", "D'") and vals[d0] == "X":
                    cur = d0
                elif vals[sel] in ("1", "D") and vals[d1] == "X":
                    cur = d1
                elif vals[sel] == "X":
                    # Prefer path (d0 vs d1) with valid controllable target (avoiding TIEX / INF cost)
                    c_d0 = scoap.cc0[d0] if val == "0" else scoap.cc1[d0]
                    c_d1 = scoap.cc0[d1] if val == "0" else scoap.cc1[d1]
                    if c_d1 + scoap.cc1[sel] <= c_d0 + scoap.cc0[sel]:
                        cur, val = sel, "1"
                    else:
                        cur, val = sel, "0"
                else:
                    return None
                continue

            if gt in (GateType.XOR, GateType.XNOR):
                cur = min(unass, key=lambda gid: min(scoap.cc0[gid], scoap.cc1[gid]))
                if len(unass) == 1:
                    known = [_v5_good(vals[fi]) for fi in g.fanins if fi != cur]
                    if all(k in ("0", "1") for k in known):
                        par = sum(1 for k in known if k == "1") % 2
                        need_par = int(val == "1") if gt == GateType.XOR else int(val == "0")
                        val = "1" if (par ^ need_par) else "0"
                        continue
                val = "0" if scoap.cc0[cur] <= scoap.cc1[cur] else "1"
                continue

            if cval is not None:
                if val == cval:
                    cur = min(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])
                else:
                    cur = max(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])
            else:
                cur = min(unass, key=lambda gid: scoap.cc0[gid] if val == "0" else scoap.cc1[gid])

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

        obj = self._get_objective(vals, d_frontier)
        if obj is None:
            return False

        bt = self._backtrace(obj[0], obj[1], vals)
        if bt is None:
            return False

        pi_gid, pi_val = bt
        alt_val = "1" if pi_val == "0" else "0"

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

        self.assign[pi_gid] = alt_val
        if self._search():
            return True
        del self.assign[pi_gid]
        return False


# =============================================================================
# Public Sequential ATPG Generator
# =============================================================================


class SequentialAtpgGenerator:
    """Iterative-deepening time-frame unrolling ATPG engine (Phase 55, M069)."""

    def __init__(self, options: SequentialAtpgOptions | None = None) -> None:
        self.options = options or SequentialAtpgOptions()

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
        start_pattern_id: int = 0,
        possible_credit: float = 0.5,
    ) -> SeqAtpgRunResult:
        """Generate multi-frame sequential vectors for non-scan DFF, DLAT, and RAM cones."""
        res = SeqAtpgRunResult()
        max_depth = self.options.effective_depth
        if not flat_model.gates or max_depth < 2:
            res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
            return res

        eff_pi = tuple(pi_order) if pi_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.pi_ids
        )
        eff_po = tuple(po_order) if po_order else tuple(
            flat_model.gates[g].hier_pin or flat_model.gates[g].name for g in flat_model.po_ids
        )

        chains_in_order: list[ScanChain] = [ch for sm in scan_modes for ch in sm.chains if len(ch.element_gate_ids) > 0]
        scan_dff_set: set[int] = {dg for ch in chains_in_order for dg in ch.element_gate_ids}
        non_scan_dffs = [int(dg) for dg in flat_model.dff_ids if dg not in scan_dff_set]
        if not non_scan_dffs and not flat_model.dlat_ids and not flat_model.ram_ids:
            # Purely full-scan circuit needs no multi-frame sequential pass
            res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
            return res

        fixed_base: dict[int, str] = dict(tied_gate_values or {})
        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = int(gid)
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = int(gid)
        for pn, pv in dict(tied_pi_values or {}).items():
            gid = pi_name_to_gid.get(pn)
            if gid is not None and str(pv) in ("0", "1"):
                fixed_base[gid] = str(pv)
        for cn, cv in dict(clock_off_states or {}).items():
            gid = pi_name_to_gid.get(cn)
            if gid is not None and str(cv) in ("0", "1"):
                fixed_base[gid] = str(cv)

        dff_d_pins = {int(dg): _dff_data_pin_index(flat_model, int(dg)) for dg in flat_model.dff_ids}
        latch_pins = {int(lg): _resolve_latch_pins(flat_model, int(lg)) for lg in flat_model.dlat_ids}
        ram_pins = {int(rg): _resolve_ram_pins(flat_model, int(rg)) for rg in flat_model.ram_ids}
        obs_pos_base = [int(g) for g in flat_model.po_ids]

        rng = random.Random(self.options.seed)
        deadline = (
            time.monotonic() + self.options.cpu_time_limit
            if self.options.cpu_time_limit > 0.0
            else None
        )

        unrolled_cache: dict[int, _UnrolledContext] = {}
        next_pid = start_pattern_id
        pending_targets = [
            f
            for f in faults
            if f.fault_class in (FaultClass.ND, FaultClass.UC, FaultClass.UO)
            and f.fault_type in (FaultType.SA0, FaultType.SA1)
        ]

        for fault in pending_targets:
            if fault.fault_class == FaultClass.DS:
                continue
            fg_base = flat_model.gates[fault.gate_id]
            if fg_base.gate_type in (GateType.DFF, GateType.DLAT) and fault.pin_index >= 0:
                dp_idx = dff_d_pins.get(fault.gate_id, 0)
                en_g = latch_pins[fault.gate_id][1] if fg_base.gate_type == GateType.DLAT else None
                if fault.pin_index != dp_idx and (en_g is None or fg_base.fanins[fault.pin_index] != en_g):
                    fault.fault_class = FaultClass.RE
                    res.redundant_re += fault.equivalent_count
                    continue
            if self.options.max_patterns > 0 and len(res.patterns) >= self.options.max_patterns:
                break

            solved_pat: Pattern | None = None
            last_aborted = False
            last_excited = False

            for depth in range(2, max_depth + 1):
                ctx = unrolled_cache.get(depth)
                if ctx is None:
                    ctx = _build_unrolled_context(
                        flat_model,
                        depth=depth,
                        scan_dffs=scan_dff_set,
                        obs_pos_base=obs_pos_base,
                        dff_d_pins=dff_d_pins,
                        latch_pins=latch_pins,
                        ram_pins=ram_pins,
                        fixed_base=fixed_base,
                        multiple_load=self.options.multiple_load,
                        ram_sequential=self.options.ram_sequential,
                        transparent_latches=self.options.transparent_latches,
                    )
                    unrolled_cache[depth] = ctx

                solver = _MultiFramePodemSolver(
                    ctx,
                    fault,
                    abort_limit=self.options.abort_limit,
                    deadline=deadline,
                )
                ok, aborted, bts = solver.solve()
                res.total_backtracks += bts
                last_aborted = aborted
                last_excited = last_excited or solver.ever_excited

                if ok:
                    res.max_depth_used = max(res.max_depth_used, depth)
                    solved_pat = self._fold_pattern(
                        pattern_id=next_pid,
                        ctx=ctx,
                        assign=solver.assign,
                        flat_model=flat_model,
                        pi_order=eff_pi,
                        chains=chains_in_order,
                        scan_dffs=sorted(scan_dff_set),
                        rng=rng,
                    )
                    next_pid += 1
                    break

            if solved_pat is not None:
                sim_res = simulate_sequential_patterns(
                    flat_model,
                    faults,
                    [solved_pat],
                    pi_order=eff_pi,
                    po_order=eff_po,
                    scan_modes=scan_modes,
                    tied_gate_values=fixed_base,
                    possible_credit=possible_credit,
                    transparent_latches=self.options.transparent_latches,
                )
                res.detected_ds += sim_res.detected_ds
                res.possible_detected_pt += sim_res.possible_detected_pt
                res.patterns.append(solved_pat)
            elif last_aborted:
                fcls = FaultClass.UO if last_excited else FaultClass.UC
                fault.fault_class = fcls
                if fcls == FaultClass.UO:
                    res.aborted_uo += fault.equivalent_count
                else:
                    res.aborted_uc += fault.equivalent_count
            else:
                # Classify permanent clock/tie/control-pin redundancies as RE without marking shallow datapath cones
                fg = flat_model.gates[fault.gate_id]
                is_const_or_ctrl = False
                if fault.gate_id in fixed_base or fg.gate_type in (GateType.TIE0, GateType.TIE1):
                    is_const_or_ctrl = True
                elif fg.gate_type in (GateType.DFF, GateType.DLAT) and fault.pin_index >= 0:
                    dp = dff_d_pins.get(fg.gate_id, 0)
                    en_g = latch_pins[fg.gate_id][1] if fg.gate_type == GateType.DLAT else None
                    if fault.pin_index != dp and (en_g is None or fg.fanins[fault.pin_index] != en_g):
                        is_const_or_ctrl = True
                elif fg.gate_type == GateType.BUF and len(fg.fanins) == 1 and fg.fanins[0] in fixed_base:
                    is_const_or_ctrl = True
                if is_const_or_ctrl:
                    fault.fault_class = FaultClass.RE

        res.redundant_re = sum(f.equivalent_count for f in faults if f.fault_class == FaultClass.RE)
        res.statistics = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
        return res

    def _fold_pattern(
        self,
        *,
        pattern_id: int,
        ctx: _UnrolledContext,
        assign: Mapping[int, str],
        flat_model: FlatModel,
        pi_order: Sequence[str],
        chains: Sequence[ScanChain],
        scan_dffs: Sequence[int],
        rng: random.Random,
    ) -> Pattern:
        def _fill_bit() -> str:
            if self.options.x_fill_mode == "0":
                return "0"
            if self.options.x_fill_mode == "1":
                return "1"
            if self.options.x_fill_mode == "X":
                return "X"
            return rng.choice(("0", "1"))

        pi_name_to_gid: dict[str, int] = {}
        for gid in flat_model.pi_ids:
            g = flat_model.gates[gid]
            pi_name_to_gid[g.name] = int(gid)
            if g.hier_pin:
                pi_name_to_gid[g.hier_pin] = int(gid)

        frame_dicts: list[dict[str, Any]] = []
        for t in range(ctx.depth):
            pi_chars = []
            for pname in pi_order:
                bgid = pi_name_to_gid.get(pname)
                ugid = ctx.frame_pi_map.get((t, bgid)) if bgid is not None else None
                if ugid is not None and ugid in assign:
                    pi_chars.append(assign[ugid])
                elif ugid is not None and ugid in ctx.fixed_values:
                    pi_chars.append(ctx.fixed_values[ugid])
                else:
                    pi_chars.append(_fill_bit())

            f_scans: dict[str, str] = {}
            if t == 0 or self.options.multiple_load:
                if chains:
                    for ch in chains:
                        bits = []
                        for dg in ch.element_gate_ids:
                            ug = ctx.frame_scan_map.get((t, dg))
                            if ug is not None and ug in assign:
                                bits.append(assign[ug])
                            elif ug is not None and ug in ctx.fixed_values:
                                bits.append(ctx.fixed_values[ug])
                            else:
                                bits.append(_fill_bit())
                        f_scans[ch.name] = "".join(bits)
                else:
                    for dg in scan_dffs:
                        ug = ctx.frame_scan_map.get((t, dg))
                        if ug is not None and ug in assign:
                            f_scans[f"dff_{dg}"] = assign[ug]

            fdict: dict[str, Any] = {"cycle": t, "pi_values": "".join(pi_chars)}
            if f_scans:
                fdict["scan_loads"] = f_scans
            frame_dicts.append(fdict)

        ptype = PatternType.MULTIPLE_LOAD if self.options.multiple_load else PatternType.CLOCK_SEQUENTIAL
        return Pattern(
            pattern_id=pattern_id,
            pattern_type=ptype,
            pi_values=frame_dicts[0]["pi_values"],
            scan_loads=dict(frame_dicts[0].get("scan_loads", {})),
            cycles=ctx.depth,
            frames=tuple(frame_dicts),
            comment=f"Sequential {ctx.depth}-frame ATPG vector",
        )


__all__ = [
    "SeqAtpgRunResult",
    "SequentialAtpgGenerator",
    "SequentialAtpgOptions",
    "simulate_sequential_patterns",
]
