"""Scan Chain Tracing (``T1``–``T27``) & Shadow / Transparent Latch Analysis (``D1``–``D14``).

Stage F Phase 38 (Milestone M048) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``learning``). Must not import ``atpg``,
``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    CellRole,
    FlatGate,
    FlatModel,
    GateType,
    PinDirection,
    ScanChain,
    ScanElement,
    ScanMode,
)
from agent_mama.core.procfile_engine import ApplyStmt, ForceStmt, PulseStmt
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.drc_rules_gp import _iter_proc_pin_stmts, _registered_clocks, _registered_scan_enables


_LOCKUP_ROLES: frozenset[CellRole] = frozenset({CellRole.LOCKUP_LATCH, CellRole.LOCKUP_FLOP})
_ASYNC_SET_NAMES: frozenset[str] = frozenset({"SET", "SETN", "PRE", "PRESET", "SD", "SDN", "S"})
_ASYNC_RST_NAMES: frozenset[str] = frozenset({"RST", "RSTN", "RSTB", "CLR", "CLRN", "CD", "CDN", "RN", "RB", "RESET", "R"})
_CLOCK_PIN_NAMES: frozenset[str] = frozenset({"CK", "CLK", "CP", "C", "G", "EN"})
_ACTIVE_LOW_PINS: frozenset[str] = frozenset({"SETN", "SDN", "RSTN", "RSTB", "CLRN", "CDN", "RN", "RB", "SE_N", "SEN_N", "RESET_N"})


# =============================================================================
# Data Models
# =============================================================================


@dataclass(slots=True)
class ScanSegmentSpec:
    """Bottom-up pre-inserted scan segment registered before full-chip chain stitch."""

    name: str
    scan_in: str
    scan_out: str
    scan_enable: str | None = None
    expected_length: int | None = None
    clock_domain: str | None = None
    mode_name: str = "internal"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "scan_in": self.scan_in,
            "scan_out": self.scan_out,
            "scan_enable": self.scan_enable,
            "expected_length": self.expected_length,
            "clock_domain": self.clock_domain,
            "mode_name": self.mode_name,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ScanSegmentSpec:
        exp = data.get("expected_length")
        return cls(
            name=str(data["name"]),
            scan_in=str(data["scan_in"]),
            scan_out=str(data["scan_out"]),
            scan_enable=str(data["scan_enable"]) if data.get("scan_enable") else None,
            expected_length=int(exp) if exp is not None else None,
            clock_domain=str(data["clock_domain"]) if data.get("clock_domain") else None,
            mode_name=str(data.get("mode_name", "internal")),
        )


@dataclass(slots=True)
class ShadowRelationship:
    """Classified relationship between a scan element and a coupled sequential element."""

    master_gate_id: int
    master_instance: str
    shadow_gate_id: int
    shadow_instance: str
    relationship: str  # "shadow" | "remote_copy" | "copy_inverted" | "extra" | "non_scan"
    master_clock: str | None = None
    shadow_clock: str | None = None
    hold_required: bool = False
    inverted_polarity: bool = False


@dataclass(slots=True)
class TransparentLatchInfo:
    """Summary of a detected latch element along scan or functional datapaths."""

    gate_id: int
    hier_instance: str
    cell_name: str
    enable_net: str | None = None
    non_scan_class: str = "TLA"
    has_seq_transparent: bool = False
    is_lockup: bool = False


@dataclass(slots=True)
class TracedChainReport:
    """Complete backward trace result for one scan chain or scan segment."""

    name: str
    kind: str  # "chain" | "segment"
    scan_in: str
    scan_out: str
    scan_enable: str | None = None
    traced_gate_ids: tuple[int, ...] = ()
    traced_instances: tuple[str, ...] = ()
    inversion_count: int = 0
    inversion_parity_resolved: bool = True
    lockup_count: int = 0
    clock_domains: tuple[str, ...] = ()
    trace_complete: bool = False
    blocking_gate_id: int | None = None
    blocking_reason: str | None = None
    blocking_cone_gate_ids: tuple[int, ...] = ()


@dataclass(slots=True)
class ScanTraceResult:
    """Aggregated Stage F trace, element, shadow, latch, and DRC finding report."""

    chain_reports: dict[str, TracedChainReport] = field(default_factory=dict)
    segment_reports: dict[str, TracedChainReport] = field(default_factory=dict)
    scan_elements: dict[int, ScanElement] = field(default_factory=dict)
    shadow_relationships: list[ShadowRelationship] = field(default_factory=list)
    transparent_latches: list[TransparentLatchInfo] = field(default_factory=list)
    shift_values: dict[int, str] = field(default_factory=dict)
    active_shift_clocks: set[str] = field(default_factory=set)
    active_scan_enables: set[str] = field(default_factory=set)
    t_findings: list[DrcFindingSpec] = field(default_factory=list)
    d_findings: list[DrcFindingSpec] = field(default_factory=list)

    def format_chains_report(
        self,
        target_name: str | None = None,
        *,
        verbose: bool = False,
        mode_by_chain: Mapping[str, str] | None = None,
    ) -> str:
        """Render Tessent-style summary of traced scan chains."""
        items = (
            {target_name: self.chain_reports[target_name]}
            if target_name and target_name in self.chain_reports
            else self.chain_reports
        )
        if not items:
            return "// No scan chains traced."
        lines: list[str] = [f"// Scan Chains Report ({len(items)} chain(s)):"]
        for name, rep in sorted(items.items()):
            status = "PASS" if rep.trace_complete else f"BLOCKED ({rep.blocking_reason or 'trace failed'})"
            inv_str = str(rep.inversion_count) if rep.inversion_parity_resolved else "unresolved"
            mode_str = f" mode={mode_by_chain[name]}" if (mode_by_chain and name in mode_by_chain) else ""
            clks_str = f" clks={','.join(rep.clock_domains)}" if rep.clock_domains else ""
            lines.append(
                f"Chain {name}{mode_str}: SI={rep.scan_in} SO={rep.scan_out} SE={rep.scan_enable or '<none>'} "
                f"len={len(rep.traced_gate_ids)} inv={inv_str} lockups={rep.lockup_count}{clks_str} status={status}"
            )
            if rep.traced_instances:
                lines.append("  cells (SI->SO): " + " -> ".join(rep.traced_instances))
            if verbose and rep.traced_gate_ids:
                details = []
                for gid, hinst in zip(rep.traced_gate_ids, rep.traced_instances):
                    se_el = self.scan_elements.get(gid)
                    if se_el is not None:
                        details.append(f"{hinst}({se_el.clock_domain or '?'}/{se_el.clock_edge or 'posedge'})")
                    else:
                        details.append(hinst)
                lines.append(f"  order: {rep.scan_in} -> {' -> '.join(details)} -> {rep.scan_out}")
        return "\n".join(lines)

    def format_segments_report(self, target_name: str | None = None) -> str:
        """Render summary of traced scan segments."""
        items = (
            {target_name: self.segment_reports[target_name]}
            if target_name and target_name in self.segment_reports
            else self.segment_reports
        )
        if not items:
            return "// No scan segments traced."
        lines: list[str] = [f"// Scan Segments Report ({len(items)} segment(s)):"]
        for name, rep in sorted(items.items()):
            status = "PASS" if rep.trace_complete else f"BLOCKED ({rep.blocking_reason or 'trace failed'})"
            lines.append(
                f"Segment {name}: SI={rep.scan_in} SO={rep.scan_out} SE={rep.scan_enable or '<none>'} "
                f"len={len(rep.traced_gate_ids)} inv={rep.inversion_count} status={status}"
            )
        return "\n".join(lines)

    def format_shadow_report(self) -> str:
        """Render shadow, remote copy, extra, and non-scan sequential elements."""
        if not self.shadow_relationships:
            return "// No shadow, copy, or extra sequential relationships detected."
        lines = [f"// Shadow / Copy / Extra Cells ({len(self.shadow_relationships)}):"]
        for r in self.shadow_relationships:
            lines.append(
                f"{r.relationship}: shadow={r.shadow_instance} (clk={r.shadow_clock or '?'}) "
                f"<- master={r.master_instance} (clk={r.master_clock or '?'})"
                f"{' [inverted]' if r.inverted_polarity else ''}"
                f"{' [hold_req]' if r.hold_required else ''}"
            )
        return "\n".join(lines)

    def format_transparent_latches_report(self) -> str:
        """Render detected transparent / lockup latch summary."""
        if not self.transparent_latches:
            return "// No transparent latches detected."
        lines = [f"// Transparent Latches ({len(self.transparent_latches)}):"]
        for lat in self.transparent_latches:
            lines.append(
                f"{lat.hier_instance} ({lat.cell_name}): class={lat.non_scan_class} "
                f"enable={lat.enable_net or '<none>'} lockup={lat.is_lockup} "
                f"seq_transparent={lat.has_seq_transparent}"
            )
        return "\n".join(lines)


# =============================================================================
# Combinational & Sequential Pin Helpers
# =============================================================================


def _eval_4val_comb(gate: FlatGate, ins: list[str]) -> str:
    """Evaluate 4-value combinational primitive logic during shift."""
    gt = gate.gate_type
    if gt == GateType.TIE0:
        return "0"
    if gt == GateType.TIE1:
        return "1"
    if gt == GateType.TIEX:
        return "X"
    if gt in (GateType.BUF, GateType.PO):
        return ins[0] if ins else "X"
    if gt == GateType.INV:
        v = ins[0] if ins else "X"
        return "1" if v == "0" else ("0" if v == "1" else "X")
    if gt == GateType.AND:
        if "0" in ins:
            return "0"
        return "1" if ins and all(v == "1" for v in ins) else "X"
    if gt == GateType.NAND:
        if "0" in ins:
            return "1"
        return "0" if ins and all(v == "1" for v in ins) else "X"
    if gt == GateType.OR:
        if "1" in ins:
            return "1"
        return "0" if ins and all(v == "0" for v in ins) else "X"
    if gt == GateType.NOR:
        if "1" in ins:
            return "0"
        return "1" if ins and all(v == "0" for v in ins) else "X"
    if gt == GateType.XOR:
        if not ins or any(v not in ("0", "1") for v in ins):
            return "X"
        return "1" if (sum(1 for v in ins if v == "1") & 1) else "0"
    if gt == GateType.XNOR:
        if not ins or any(v not in ("0", "1") for v in ins):
            return "X"
        return "0" if (sum(1 for v in ins if v == "1") & 1) else "1"
    if gt == GateType.MUX and len(ins) >= 3:
        sel, d0, d1 = ins[0], ins[1], ins[2]
        if sel == "0":
            return d0
        if sel == "1":
            return d1
        return d0 if d0 in ("0", "1") and d0 == d1 else "X"
    if gt in (GateType.TSD, GateType.BUS):
        if len(ins) >= 2:
            data, en = ins[0], ins[1]
            return data if en == "1" else ("Z" if en == "0" else "X")
        return ins[0] if ins else "X"
    return "X"


def _resolve_gate_id(fm: FlatModel, name: str | None) -> int | None:
    """Resolve a port, hierarchical instance, hierarchical pin, or flat gate name to ``gate_id``."""
    if not name:
        return None
    if name in fm.hier_to_gate_id:
        return fm.hier_to_gate_id[name]
    base = name.removesuffix("[0]")
    if base in fm.hier_to_gate_id:
        return fm.hier_to_gate_id[base]
    for gid, gate in enumerate(fm.gates):
        if gate.hier_pin == name or gate.hier_instance == name or gate.name == name:
            return gid
    return None


def _strip_bus(name: str) -> str:
    return name.split("[", 1)[0] if "[" in name else name


def _collect_cone_backward(fm: FlatModel, start_gid: int, *, max_gates: int = 32) -> tuple[int, ...]:
    """Collect a deterministic upstream cone of gate IDs for visualizer callouts."""
    visited: list[int] = []
    seen: set[int] = set()
    stack: list[int] = [start_gid]
    while stack and len(visited) < max_gates:
        gid = stack.pop(0)
        if gid in seen or gid < 0 or gid >= len(fm.gates):
            continue
        seen.add(gid)
        visited.append(gid)
        gate = fm.gates[gid]
        if gate.gate_type in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX):
            continue
        for fi in gate.fanins:
            if fi not in seen:
                stack.append(fi)
    return tuple(visited)


def _trace_through_buffers(fm: FlatModel, gid: int) -> tuple[int, int]:
    """Walk backward through BUF/INV proxy wrappers returning ``(root_gid, inv_parity)``."""
    inv = 0
    curr = gid
    seen: set[int] = set()
    while curr not in seen and 0 <= curr < len(fm.gates):
        seen.add(curr)
        g = fm.gates[curr]
        if g.gate_type == GateType.BUF and g.fanins:
            curr = g.fanins[0]
        elif g.gate_type == GateType.INV and g.fanins:
            inv ^= 1
            curr = g.fanins[0]
        else:
            break
    return curr, inv


def _normalize_pin_suffix(hier_pin: str | None) -> str:
    if not hier_pin:
        return ""
    return hier_pin.rsplit("/", 1)[-1].split("[", 1)[0].upper()


# =============================================================================
# ScanChainTracer Engine
# =============================================================================


class ScanChainTracer:
    """Sensitized shift-mode simulator, backward ``SO -> SI`` tracer, and ``D1``–``D14`` classifier."""

    def __init__(self, *, extra_segments: Mapping[str, ScanSegmentSpec] | None = None) -> None:
        self.extra_segments: dict[str, ScanSegmentSpec] = dict(extra_segments or {})

    # ------------------------------------------------------------------
    # Public Entry Point
    # ------------------------------------------------------------------

    def trace(self, ctx: DrcContext) -> ScanTraceResult:
        """Run shift simulation, scan chain & segment tracing, and shadow/latch analysis."""
        result = ScanTraceResult()
        fm = ctx.flat_model
        if fm is None or not fm.gates:
            return result

        # Gather all declared chains (from ScanMode dict + design attributes fallback)
        chains = self._collect_chains(ctx)
        segments = self._collect_segments(ctx)

        # 1. Sensitized shift simulation across FlatModel
        (
            shift_vals,
            active_clks,
            pulsing_pi_gids,
            active_se_names,
            se_pi_gids,
            shift_cycles,
        ) = self._simulate_shift(ctx, fm, chains, segments)
        result.shift_values = shift_vals
        result.active_shift_clocks = active_clks
        result.active_scan_enables = active_se_names

        # Precompute PI -> chain fanout sharing for T11
        si_usage: dict[int, list[str]] = {}
        for ch in chains:
            si_gid = _resolve_gate_id(fm, ch.scan_in)
            if si_gid is not None:
                si_usage.setdefault(si_gid, []).append(ch.name)
        for si_gid, names in si_usage.items():
            if len(names) > 1:
                g = fm.gates[si_gid]
                result.t_findings.append(
                    self._finding(
                        "T11",
                        f"Scan input '{g.name}' fans out to multiple scan chains ({', '.join(names)}) without mux isolation.",
                        chain=names[0],
                        instance=g.hier_instance or g.name,
                        pin=g.hier_pin or g.name,
                        gate_id=si_gid,
                        cone=(si_gid,),
                    )
                )

        # 2. Trace every declared ScanChain (SO -> SI)
        seq_membership: dict[int, list[str]] = {}
        traced_seq_set: set[int] = set()
        for ch in chains:
            attr_len = self._attr_chain_len(ctx, ch.name)
            expected_len = attr_len if attr_len is not None else (
                len(ch.element_gate_ids) if len(ch.element_gate_ids) > 0 else None
            )
            rep = self._trace_target(
                ctx=ctx,
                fm=fm,
                name=ch.name,
                kind="chain",
                scan_in=ch.scan_in,
                scan_out=ch.scan_out,
                scan_enable=ch.scan_enable,
                expected_length=expected_len,
                expected_inv=self._attr_chain_inv(ctx, ch.name),
                shift_vals=shift_vals,
                active_clks=active_clks,
                pulsing_pi_gids=pulsing_pi_gids,
                active_se_names=active_se_names,
                se_pi_gids=se_pi_gids,
                shift_cycles=shift_cycles,
                findings=result.t_findings,
                scan_elements=result.scan_elements,
            )
            result.chain_reports[ch.name] = rep
            # Update live ScanChain metadata when trace succeeded cleanly
            ch.inversion_count = rep.inversion_count
            ch.lockup_count = rep.lockup_count
            if rep.traced_gate_ids and rep.trace_complete:
                ch.element_gate_ids = array("i", rep.traced_gate_ids)
                if rep.clock_domains:
                    ch.clock_domain = rep.clock_domains[0]
            for sgid in rep.traced_gate_ids:
                seq_membership.setdefault(sgid, []).append(ch.name)
                traced_seq_set.add(sgid)

        # 3. Trace bottom-up ScanSegmentSpec targets (SO -> SI)
        for seg in segments:
            rep = self._trace_target(
                ctx=ctx,
                fm=fm,
                name=seg.name,
                kind="segment",
                scan_in=seg.scan_in,
                scan_out=seg.scan_out,
                scan_enable=seg.scan_enable,
                expected_length=seg.expected_length,
                expected_inv=None,
                shift_vals=shift_vals,
                active_clks=active_clks,
                pulsing_pi_gids=pulsing_pi_gids,
                active_se_names=active_se_names,
                se_pi_gids=se_pi_gids,
                shift_cycles=shift_cycles,
                findings=result.t_findings,
                scan_elements=result.scan_elements,
            )
            result.segment_reports[seg.name] = rep
            traced_seq_set.update(rep.traced_gate_ids)

        # T9: Check overlapping scan cells across chains
        for sgid, ch_names in seq_membership.items():
            if len(ch_names) > 1:
                gate = fm.gates[sgid]
                result.t_findings.append(
                    self._finding(
                        "T9",
                        f"Scan cell '{gate.hier_instance or gate.name}' appears in multiple overlapping chains: {', '.join(ch_names)}.",
                        chain=ch_names[0],
                        instance=gate.hier_instance or gate.name,
                        pin=gate.hier_pin or gate.name,
                        gate_id=sgid,
                        cone=(sgid,),
                    )
                )

        # 4. Classify Shadow, Copy, Remote, Extra, Non-Scan, & Transparent Latches (D1-D14)
        self._analyze_d_rules(
            ctx=ctx,
            fm=fm,
            traced_seq_set=traced_seq_set,
            shift_vals=shift_vals,
            result=result,
        )
        return result

    # ------------------------------------------------------------------
    # Target Collection
    # ------------------------------------------------------------------

    @staticmethod
    def _collect_chains(ctx: DrcContext) -> list[ScanChain]:
        chains: list[ScanChain] = []
        seen: set[str] = set()
        for mode in ctx.scan_modes.values():
            raw_chains = mode.chains.values() if isinstance(mode.chains, Mapping) else mode.chains
            for ch in raw_chains:
                if ch.name not in seen:
                    seen.add(ch.name)
                    chains.append(ch)
        if ctx.design is not None:
            raw_chains = ctx.design.attributes.get("scan_chains", {})
            if isinstance(raw_chains, Mapping):
                for cname, meta in raw_chains.items():
                    if cname not in seen and isinstance(meta, Mapping) and meta.get("scan_in") and meta.get("scan_out"):
                        seen.add(cname)
                        chains.append(
                            ScanChain(
                                name=str(cname),
                                scan_in=str(meta["scan_in"]),
                                scan_out=str(meta["scan_out"]),
                                scan_enable=str(meta["scan_enable"]) if meta.get("scan_enable") else None,
                                mode_name=str(meta.get("mode_name", "internal")),
                                clock_domain=str(meta["clock_domain"]) if meta.get("clock_domain") else None,
                            )
                        )
        return chains

    def _collect_segments(self, ctx: DrcContext) -> list[ScanSegmentSpec]:
        merged: dict[str, ScanSegmentSpec] = {}
        if ctx.design is not None:
            raw_segs = ctx.design.attributes.get("scan_segments", {})
            if isinstance(raw_segs, Mapping):
                for sname, sdata in raw_segs.items():
                    if isinstance(sdata, ScanSegmentSpec):
                        merged[sname] = sdata
                    elif isinstance(sdata, Mapping):
                        payload = dict(sdata)
                        payload.setdefault("name", sname)
                        if payload.get("scan_in") and payload.get("scan_out"):
                            merged[sname] = ScanSegmentSpec.from_dict(payload)
        merged.update(self.extra_segments)
        return list(merged.values())

    @staticmethod
    def _attr_chain_len(ctx: DrcContext, chain_name: str) -> int | None:
        if ctx.design is None:
            return None
        meta = ctx.design.attributes.get("scan_chains", {}).get(chain_name)
        if isinstance(meta, Mapping) and meta.get("length") is not None:
            return int(meta["length"])
        return None

    @staticmethod
    def _attr_chain_inv(ctx: DrcContext, chain_name: str) -> int | None:
        if ctx.design is None:
            return None
        meta = ctx.design.attributes.get("scan_chains", {}).get(chain_name)
        if isinstance(meta, Mapping) and meta.get("expected_inversion") is not None:
            return int(meta["expected_inversion"]) & 1
        return None

    # ------------------------------------------------------------------
    # Shift Mode Simulation
    # ------------------------------------------------------------------

    def _simulate_shift(
        self,
        ctx: DrcContext,
        fm: FlatModel,
        chains: Sequence[ScanChain],
        segments: Sequence[ScanSegmentSpec],
    ) -> tuple[dict[int, str], set[str], set[int], set[str], set[int], int | None]:
        """Compute shift-phase sensitized 4-valued node states across ``FlatModel``."""
        reg_clocks = _registered_clocks(ctx)
        reg_se = _registered_scan_enables(ctx)

        pi_forced: dict[str, str] = {}
        active_clocks: set[str] = set()
        pulsed_any_proc = False
        se_forced: dict[str, str] = {}
        shift_cycles: int | None = None

        # 1. Seed initial tied/constrained values (also re-asserted after procfile forces)
        # 2. Extract load_unload + shift waveforms from .testproc
        if ctx.procfile is not None and (
            "load_unload" in ctx.procfile.procedures or "shift" in ctx.procfile.procedures
        ):
            for pname in ("load_unload", "shift"):
                proc = ctx.procfile.procedures.get(pname)
                if proc is None:
                    continue
                for st in _iter_proc_pin_stmts(proc):
                    if isinstance(st, ApplyStmt) and st.target == "shift":
                        shift_cycles = st.count
                        continue
                    if isinstance(st, ForceStmt) and not st.pin.startswith("_"):
                        tbase = _strip_bus(st.pin)
                        pi_forced[tbase] = str(st.value).upper()
                        if tbase in reg_se:
                            se_forced[tbase] = str(st.value).upper()
                    elif isinstance(st, PulseStmt) and not st.pin.startswith("_"):
                        tbase = _strip_bus(st.pin)
                        pulsed_any_proc = True
                        active_clocks.add(tbase)
                # Explicit pulse definitions from timeplate when shift has cycles without named pulse
                if pname == "shift" and not active_clocks and proc.timeplate_name and proc.timeplate_name in ctx.procfile.timeplates:
                    tp = ctx.procfile.timeplates[proc.timeplate_name]
                    # Only if shift explicitly did `pulse <pin>` (already captured above); keep off otherwise.
                    _ = tp
        else:
            # No procfile attached (e.g. direct flat_model trace): treat declared clocks as active
            # unless tied/constrained off, and treat declared scan_enables as active unless forced 0.
            active_clocks.update(reg_clocks.keys())
            def _se_pol(name: str) -> str:
                entry = reg_se.get(name)
                if isinstance(entry, Mapping):
                    return str(entry.get("active_polarity", "1"))
                return str(entry) if entry is not None else "1"

            for ch in chains:
                if ch.clock_domain:
                    active_clocks.add(ch.clock_domain)
                if ch.scan_enable:
                    se_forced.setdefault(_strip_bus(ch.scan_enable), _se_pol(_strip_bus(ch.scan_enable)))
            for seg in segments:
                if seg.clock_domain:
                    active_clocks.add(seg.clock_domain)
                if seg.scan_enable:
                    se_forced.setdefault(_strip_bus(seg.scan_enable), _se_pol(_strip_bus(seg.scan_enable)))
            for se_name in reg_se:
                se_forced.setdefault(se_name, _se_pol(se_name))

        # Hard-tied signals and input constraints override procedure force statements
        for pname, val in ctx.tied_signals.items():
            tbase = _strip_bus(pname)
            pi_forced[tbase] = str(val).upper()
            if tbase in reg_se:
                se_forced[tbase] = pi_forced[tbase]
        for pname, cval in ctx.input_constraints.items():
            norm = str(cval).upper().removeprefix("CT")
            if norm in ("0", "1", "X", "Z"):
                tbase = _strip_bus(pname)
                pi_forced[tbase] = norm
                if tbase in reg_se:
                    se_forced[tbase] = norm

        # Non-pulsed clocks stay at off_state unless explicitly forced
        for cname, cmeta in reg_clocks.items():
            if cname not in active_clocks and cname not in pi_forced:
                off = str(cmeta.get("off_state", "0")) if isinstance(cmeta, Mapping) else "0"
                pi_forced[cname] = off

        # Determine active scan enables matching registered active polarity
        active_se_names: set[str] = set()
        for se_name, val in se_forced.items():
            entry = reg_se.get(se_name)
            expected = str(entry.get("active_polarity", "1")) if isinstance(entry, Mapping) else (str(entry) if entry is not None else "1")
            if val == expected:
                active_se_names.add(se_name)

        # Scan inputs carry symbolic shift data ("S"), NOT fixed constant 0/1 unless tied
        si_pi_names: set[str] = {_strip_bus(ch.scan_in) for ch in chains} | {
            _strip_bus(seg.scan_in) for seg in segments
        }

        vals: dict[int, str] = {}
        pulsing_pi_gids: set[int] = set()
        se_pi_gids: set[int] = set()

        for gid in fm.pi_ids:
            g = fm.gates[gid]
            base = _strip_bus(g.hier_pin or g.name)
            if base in active_clks_lookup(active_clocks, g):
                pulsing_pi_gids.add(gid)
            if base in reg_se or any(base == _strip_bus(ch.scan_enable or "") for ch in chains) or any(
                base == _strip_bus(s.scan_enable or "") for s in segments
            ):
                se_pi_gids.add(gid)
            if base in pi_forced:
                vals[gid] = pi_forced[base]
            elif base in se_forced:
                vals[gid] = se_forced[base]
            elif base in si_pi_names:
                vals[gid] = "S"  # Sensitizable shift stimulus
            else:
                vals[gid] = "X"

        # Seed learning static constants (only 0/1, do not clobber explicit force overrides)
        if ctx.learning is not None:
            for gid, cval in ctx.learning.constant_gates.items():
                if gid not in vals or vals[gid] == "X":
                    vals[gid] = cval

        # Apply cell constraints
        if ctx.cell_constraints:
            for cname, cval in ctx.cell_constraints.items():
                gid = _resolve_gate_id(fm, cname)
                if gid is not None:
                    norm = str(cval).upper().removeprefix("CT")
                    if norm in ("0", "1", "X", "Z"):
                        vals[gid] = norm

        # Two-pass combinational propagation across topo_order (handles symbolic "S" cleanly)
        order = list(fm.topo_order) if fm.topo_order else list(range(len(fm.gates)))
        for _pass in range(2):
            for gid in order:
                gate = fm.gates[gid]
                if gate.gate_type == GateType.PI:
                    continue
                if gid in vals and gate.hier_instance in ctx.cell_constraints:
                    continue
                if gate.gate_type == GateType.TIE0:
                    vals[gid] = "0"
                    continue
                if gate.gate_type == GateType.TIE1:
                    vals[gid] = "1"
                    continue
                if gate.gate_type == GateType.TIEX:
                    vals[gid] = "X"
                    continue
                if gate.gate_type == GateType.DFF:
                    # Sequential state carries shift stimulus "S" unless forced constant
                    vals.setdefault(gid, "X")
                    continue
                if gate.gate_type == GateType.DLAT:
                    # Evaluate transparent / ICG latch behavior if enable is constant 0 or 1
                    ins = [vals.get(fi, "X") for fi in gate.fanins]
                    if len(ins) >= 2:
                        d_v, en_v = ins[0], ins[1]
                        if d_v in ("0", "1") and (en_v in ("1", "S") or _is_icg_latch(gate, fm)):
                            vals[gid] = d_v
                        else:
                            vals.setdefault(gid, "X")
                    else:
                        vals.setdefault(gid, "X")
                    continue
                ins = [vals.get(fi, "X") for fi in gate.fanins]
                vals[gid] = _eval_comb_with_shift(gate, ins)

        _ = pulsed_any_proc
        return vals, active_clocks, pulsing_pi_gids, active_se_names, se_pi_gids, shift_cycles

    # ------------------------------------------------------------------
    # Single Chain / Segment Backward Tracer
    # ------------------------------------------------------------------

    def _trace_target(
        self,
        *,
        ctx: DrcContext,
        fm: FlatModel,
        name: str,
        kind: str,
        scan_in: str,
        scan_out: str,
        scan_enable: str | None,
        expected_length: int | None,
        expected_inv: int | None,
        shift_vals: dict[int, str],
        active_clks: set[str],
        pulsing_pi_gids: set[int],
        active_se_names: set[str],
        se_pi_gids: set[int],
        shift_cycles: int | None,
        findings: list[DrcFindingSpec],
        scan_elements: dict[int, ScanElement],
    ) -> TracedChainReport:
        si_gid = _resolve_gate_id(fm, scan_in)
        so_gid = _resolve_gate_id(fm, scan_out)

        if si_gid is None or so_gid is None:
            missing = scan_out if so_gid is None else scan_in
            findings.append(
                self._finding(
                    "T1",
                    f"Scan {kind} '{name}' endpoint '{missing}' cannot be resolved in flat model.",
                    chain=name,
                    instance=missing,
                    pin=missing,
                )
            )
            return TracedChainReport(
                name=name,
                kind=kind,
                scan_in=scan_in,
                scan_out=scan_out,
                scan_enable=scan_enable,
                trace_complete=False,
                blocking_reason=f"missing endpoint '{missing}'",
            )

        # T12: Check multi-driver unresolvable PO driver
        so_gate = fm.gates[so_gid]
        if len(so_gate.fanins) > 1 and so_gate.gate_type != GateType.BUS:
            findings.append(
                self._finding(
                    "T12",
                    f"Scan output '{scan_out}' on {kind} '{name}' has multiple unresolved drivers.",
                    chain=name,
                    instance=scan_out,
                    pin=scan_out,
                    gate_id=so_gid,
                    cone=(so_gid,),
                )
            )

        # T2: Check SO constant logic 0/1/TIEX during shift
        so_val = shift_vals.get(so_gid, "X")
        if so_val in ("0", "1") or (
            so_gate.fanins and fm.gates[so_gate.fanins[0]].gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX)
        ):
            cone = _collect_cone_backward(fm, so_gid)
            findings.append(
                self._finding(
                    "T2",
                    f"Scan {kind} '{name}' output '{scan_out}' is fixed at constant logic '{so_val}' during shift.",
                    chain=name,
                    instance=scan_out,
                    pin=scan_out,
                    gate_id=so_gid,
                    cone=cone,
                )
            )

        # Backward walk from SO -> SI
        curr: int | None = so_gate.fanins[0] if (so_gate.gate_type == GateType.PO and so_gate.fanins) else so_gid
        visited: set[int] = set()
        traced_seq_rev: list[int] = []
        inv_count = 0
        parity_resolved = True
        lockup_count = 0
        blocking_gid: int | None = None
        blocking_reason: str | None = None
        blocking_cone: tuple[int, ...] = ()
        reached_si = False

        while curr is not None and 0 <= curr < len(fm.gates):
            if curr == si_gid:
                reached_si = True
                break
            if curr in visited:
                cone = _collect_cone_backward(fm, curr)
                findings.append(
                    self._finding(
                        "T15",
                        f"Combinational feedback loop encountered while tracing {kind} '{name}' at '{fm.gates[curr].name}'.",
                        chain=name,
                        instance=fm.gates[curr].hier_instance or fm.gates[curr].name,
                        pin=fm.gates[curr].hier_pin or fm.gates[curr].name,
                        gate_id=curr,
                        cone=cone,
                    )
                )
                blocking_gid = curr
                blocking_reason = "combinational feedback loop"
                blocking_cone = cone
                break
            visited.add(curr)
            gate = fm.gates[curr]

            # Endpoint / Source gates
            if gate.gate_type == GateType.PI:
                blocking_gid = curr
                blocking_reason = f"trace terminated at wrong primary input '{gate.name}' instead of '{scan_in}'"
                blocking_cone = (curr,)
                break
            if gate.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
                blocking_gid = curr
                blocking_reason = f"trace terminated at constant {gate.gate_type.value}"
                blocking_cone = (curr,)
                break
            if gate.gate_type == GateType.RAM:
                cone = _collect_cone_backward(fm, curr)
                findings.append(
                    self._finding(
                        "T14",
                        f"Memory/RAM primitive '{gate.hier_instance or gate.name}' lies on scan shift path of {kind} '{name}'.",
                        chain=name,
                        instance=gate.hier_instance or gate.name,
                        pin=gate.hier_pin or gate.name,
                        gate_id=curr,
                        cone=cone,
                    )
                )
                blocking_gid = curr
                blocking_reason = "RAM primitive on scan path"
                blocking_cone = cone
                break

            # Transparent Buffer / Inverter
            if gate.gate_type in (GateType.BUF, GateType.PO):
                if not gate.fanins:
                    blocking_gid = curr
                    blocking_reason = f"floating buffer '{gate.name}'"
                    break
                curr = gate.fanins[0]
                continue

            if gate.gate_type == GateType.INV:
                if not gate.fanins:
                    blocking_gid = curr
                    blocking_reason = f"floating inverter '{gate.name}'"
                    break
                inv_count += 1
                curr = gate.fanins[0]
                continue

            # Bidirectional / Tristate Bus
            if gate.gate_type == GateType.TSD:
                if len(gate.fanins) >= 2:
                    data_in, en_in = gate.fanins[0], gate.fanins[1]
                    en_v = shift_vals.get(en_in, "X")
                    if en_v != "1":
                        cone = _collect_cone_backward(fm, curr)
                        findings.append(
                            self._finding(
                                "T13",
                                f"Tri-state / bidirectional element '{gate.hier_instance or gate.name}' lacks active shift enable (en={en_v}).",
                                chain=name,
                                instance=gate.hier_instance or gate.name,
                                pin=gate.hier_pin or gate.name,
                                gate_id=curr,
                                cone=cone,
                            )
                        )
                        blocking_gid = curr
                        blocking_reason = f"tristate disabled (en={en_v})"
                        blocking_cone = cone
                        break
                    curr = data_in
                    continue
                curr = gate.fanins[0] if gate.fanins else None
                continue

            if gate.gate_type == GateType.BUS:
                active_drivers = [
                    fi for fi in gate.fanins if shift_vals.get(fi, "X") not in ("Z",)
                ]
                chosen = next((fi for fi in active_drivers if self._can_reach_target(fm, fi, si_gid)), active_drivers[0] if active_drivers else None)
                curr = chosen
                continue

            # Multiplexer (Lowered SDFF MUX or Mode MUX)
            if gate.gate_type == GateType.MUX and len(gate.fanins) >= 3:
                sel_gid, d0_gid, d1_gid = gate.fanins[0], gate.fanins[1], gate.fanins[2]
                sel_val = shift_vals.get(sel_gid, "X")
                d0_reaches = self._can_reach_target(fm, d0_gid, si_gid)
                d1_reaches = self._can_reach_target(fm, d1_gid, si_gid)
                is_se_mux = self._is_scan_enable_cone(fm, sel_gid, se_pi_gids, scan_enable)
                if sel_val == "1":
                    if not d1_reaches and d0_reaches:
                        cone = (curr,) + _collect_cone_backward(fm, sel_gid)
                        rule = "T5" if is_se_mux else "T3"
                        msg = (
                            f"Scan cell MUX '{gate.hier_instance or gate.name}' selected functional D path while scan shift expects SI."
                            if rule == "T5"
                            else f"Mux '{gate.hier_instance or gate.name}' blocked scan shift path (sel=1 selected non-SI branch)."
                        )
                        findings.append(self._finding(rule, msg, chain=name, instance=gate.hier_instance or gate.name, pin=gate.hier_pin or gate.name, gate_id=curr, cone=cone))
                        blocking_gid, blocking_reason, blocking_cone = curr, msg, cone
                        break
                    curr = d1_gid
                    continue
                if sel_val == "0":
                    if d0_reaches and not is_se_mux:
                        curr = d0_gid
                        continue
                    cone = (curr,) + _collect_cone_backward(fm, sel_gid)
                    rule = "T5" if (is_se_mux or d1_reaches) else "T3"
                    msg = (
                        f"Scan enable fails to assert shift path at '{gate.hier_instance or gate.name}' (sel=0 during shift)."
                        if rule == "T5"
                        else f"Combinational mux '{gate.hier_instance or gate.name}' blocked shift path (sel=0)."
                    )
                    findings.append(self._finding(rule, msg, chain=name, instance=gate.hier_instance or gate.name, pin=gate.hier_pin or gate.name, gate_id=curr, cone=cone))
                    blocking_gid, blocking_reason, blocking_cone = curr, msg, cone
                    break
                # sel_val is "X" / unconstrained
                cone = (curr,) + _collect_cone_backward(fm, sel_gid)
                rule = "T5" if is_se_mux else "T3"
                msg = (
                    f"Scan enable signal is unconstrained ('{sel_val}') at '{gate.hier_instance or gate.name}' during load_unload/shift."
                )
                findings.append(self._finding(rule, msg, chain=name, instance=gate.hier_instance or gate.name, pin=gate.hier_pin or gate.name, gate_id=curr, cone=cone))
                blocking_gid, blocking_reason, blocking_cone = curr, msg, cone
                break

            # Combinational Blocking Logic (AND / NAND / OR / NOR / XOR / XNOR)
            if gate.gate_type in (GateType.AND, GateType.NAND, GateType.OR, GateType.NOR):
                is_inverting = gate.gate_type in (GateType.NAND, GateType.NOR)
                ctrl_val = "0" if gate.gate_type in (GateType.AND, GateType.NAND) else "1"
                # Check if any input holds controlling constant value during shift
                blocking_ins = [fi for fi in gate.fanins if shift_vals.get(fi, "X") == ctrl_val]
                if blocking_ins:
                    cone = (curr,) + _collect_cone_backward(fm, blocking_ins[0])
                    msg = (
                        f"Scan shift path blocked by {gate.gate_type.value} gate '{gate.hier_instance or gate.name}' "
                        f"(controlling input '{fm.gates[blocking_ins[0]].name}'={ctrl_val})."
                    )
                    findings.append(
                        self._finding(
                            "T3",
                            msg,
                            chain=name,
                            instance=gate.hier_instance or gate.name,
                            pin=gate.hier_pin or gate.name,
                            gate_id=curr,
                            cone=cone,
                        )
                    )
                    blocking_gid, blocking_reason, blocking_cone = curr, msg, cone
                    break
                if is_inverting:
                    inv_count += 1
                non_ctrl = "1" if gate.gate_type in (GateType.AND, GateType.NAND) else "0"
                next_fi = next(
                    (
                        fi
                        for fi in gate.fanins
                        if shift_vals.get(fi) != non_ctrl and self._can_reach_target(fm, fi, si_gid)
                    ),
                    None,
                )
                if next_fi is None:
                    next_fi = next((fi for fi in gate.fanins if self._can_reach_target(fm, fi, si_gid)), None)
                if next_fi is None:
                    # Pick sensitizable "S" fanin if exists, else first non-constant
                    next_fi = next(
                        (fi for fi in gate.fanins if shift_vals.get(fi) in ("S", "X")),
                        gate.fanins[0] if gate.fanins else None,
                    )
                curr = next_fi
                continue

            if gate.gate_type in (GateType.XOR, GateType.XNOR):
                side_vals = [shift_vals.get(fi, "X") for fi in gate.fanins]
                si_branch = next((fi for fi in gate.fanins if self._can_reach_target(fm, fi, si_gid)), gate.fanins[0] if gate.fanins else None)
                other_vals = [shift_vals.get(fi, "X") for fi in gate.fanins if fi != si_branch]
                if any(ov not in ("0", "1") for ov in other_vals):
                    parity_resolved = False
                    findings.append(
                        self._finding(
                            "T8",
                            f"Scan chain '{name}' inversion parity cannot be resolved through {gate.gate_type.value} '{gate.hier_instance or gate.name}'.",
                            chain=name,
                            instance=gate.hier_instance or gate.name,
                            pin=gate.hier_pin or gate.name,
                            gate_id=curr,
                            cone=_collect_cone_backward(fm, curr),
                        )
                    )
                else:
                    ones = sum(1 for ov in other_vals if ov == "1")
                    if gate.gate_type == GateType.XNOR:
                        ones += 1
                    if ones & 1:
                        inv_count += 1
                curr = si_branch
                continue

            # Sequential Cells: DFF / DLAT
            if gate.gate_type in (GateType.DFF, GateType.DLAT):
                next_data_gid, err_info = self._validate_seq_cell_shift(
                    ctx=ctx,
                    fm=fm,
                    chain_name=name,
                    seq_gid=curr,
                    si_gid=si_gid,
                    scan_enable=scan_enable,
                    shift_vals=shift_vals,
                    active_clks=active_clks,
                    pulsing_pi_gids=pulsing_pi_gids,
                    se_pi_gids=se_pi_gids,
                    findings=findings,
                    scan_elements=scan_elements,
                )
                traced_seq_rev.append(curr)
                if self._is_lockup_gate(ctx, gate):
                    lockup_count += 1
                if err_info is not None:
                    blocking_gid, blocking_reason, blocking_cone = err_info
                    break
                curr = next_data_gid
                continue

            blocking_gid = curr
            blocking_reason = f"unsupported gate type {gate.gate_type.value}"
            break

        traced_seq = tuple(reversed(traced_seq_rev))
        traced_instances = tuple(fm.gates[g].hier_instance or fm.gates[g].name for g in traced_seq)

        # Tag ScanElements with SI -> SO position & chain ownership
        clk_domains: list[str] = []
        for idx, sgid in enumerate(traced_seq):
            el = scan_elements.get(sgid)
            if el is not None:
                el.chain_name = name
                el.chain_position = idx
                if el.clock_domain and el.clock_domain not in clk_domains:
                    clk_domains.append(el.clock_domain)

        # Check T10: cross-clock / cross-edge transitions lacking lockup element
        for idx in range(len(traced_seq) - 1):
            g_a, g_b = traced_seq[idx], traced_seq[idx + 1]
            el_a = scan_elements.get(g_a)
            el_b = scan_elements.get(g_b)
            if el_a is None or el_b is None:
                continue
            is_lock_a = self._is_lockup_gate(ctx, fm.gates[g_a])
            is_lock_b = self._is_lockup_gate(ctx, fm.gates[g_b])
            if is_lock_a or is_lock_b:
                el_a.lockup_after = is_lock_b
                continue
            dom_mismatch = bool(el_a.clock_domain and el_b.clock_domain and el_a.clock_domain != el_b.clock_domain)
            edge_mismatch = el_a.clock_edge == "posedge" and el_b.clock_edge == "negedge"
            if dom_mismatch or edge_mismatch:
                findings.append(
                    self._finding(
                        "T10",
                        f"Missing lockup cell on {kind} '{name}' between '{el_a.hier_instance}' "
                        f"({el_a.clock_domain or '?'}/{el_a.clock_edge}) and '{el_b.hier_instance}' "
                        f"({el_b.clock_domain or '?'}/{el_b.clock_edge}).",
                        chain=name,
                        instance=el_a.hier_instance,
                        pin=el_a.hier_instance,
                        gate_id=g_a,
                        cone=(g_a, g_b),
                    )
                )

        # Check T1 if backward trace did not reach SI cleanly
        if not reached_si:
            findings.append(
                self._finding(
                    "T1",
                    f"Scan {kind} '{name}' trace broken between '{scan_out}' and '{scan_in}': "
                    f"{blocking_reason or 'path does not reach scan_in'}.",
                    chain=name,
                    instance=fm.gates[blocking_gid].hier_instance if blocking_gid is not None else scan_out,
                    pin=fm.gates[blocking_gid].hier_pin if blocking_gid is not None else scan_out,
                    gate_id=blocking_gid if blocking_gid is not None else so_gid,
                    cone=blocking_cone,
                )
            )

        # Check T7: Length mismatch when trace completed
        if reached_si and expected_length is not None and len(traced_seq) != expected_length:
            findings.append(
                self._finding(
                    "T7",
                    f"Scan {kind} '{name}' declared length ({expected_length}) mismatches traced sequential cells ({len(traced_seq)}).",
                    chain=name,
                    instance=traced_instances[0] if traced_instances else scan_out,
                    pin=scan_out,
                    gate_id=so_gid,
                    cone=traced_seq,
                )
            )

        # Check T8: Expected inversion parity mismatch
        if reached_si and expected_inv is not None and (inv_count & 1) != (expected_inv & 1):
            parity_resolved = False
            findings.append(
                self._finding(
                    "T8",
                    f"Scan {kind} '{name}' traced inversion parity ({inv_count & 1}) differs from expected ({expected_inv & 1}).",
                    chain=name,
                    instance=scan_out,
                    pin=scan_out,
                    gate_id=so_gid,
                )
            )

        # Check T16: Shift cycle count smaller than traced chain length
        if reached_si and shift_cycles is not None and traced_seq and shift_cycles < len(traced_seq):
            findings.append(
                self._finding(
                    "T16",
                    f"Shift cycle count ({shift_cycles}) in load_unload is less than traced chain '{name}' length ({len(traced_seq)}).",
                    chain=name,
                    instance=scan_out,
                    pin=scan_out,
                    gate_id=so_gid,
                )
            )

        return TracedChainReport(
            name=name,
            kind=kind,
            scan_in=scan_in,
            scan_out=scan_out,
            scan_enable=scan_enable,
            traced_gate_ids=traced_seq,
            traced_instances=traced_instances,
            inversion_count=inv_count,
            inversion_parity_resolved=parity_resolved,
            lockup_count=lockup_count,
            clock_domains=tuple(clk_domains),
            trace_complete=reached_si and blocking_gid is None,
            blocking_gate_id=blocking_gid,
            blocking_reason=blocking_reason,
            blocking_cone_gate_ids=blocking_cone,
        )

    # ------------------------------------------------------------------
    # Sequential Cell Inspection (Clock, Async Set/Reset, SE/SI Mux)
    # ------------------------------------------------------------------

    def _validate_seq_cell_shift(
        self,
        *,
        ctx: DrcContext,
        fm: FlatModel,
        chain_name: str,
        seq_gid: int,
        si_gid: int,
        scan_enable: str | None,
        shift_vals: dict[int, str],
        active_clks: set[str],
        pulsing_pi_gids: set[int],
        se_pi_gids: set[int],
        findings: list[DrcFindingSpec],
        scan_elements: dict[int, ScanElement],
    ) -> tuple[int | None, tuple[int, str, tuple[int, ...]] | None]:
        """Inspect one sequential cell's clock, async control, and scan-mux inputs."""
        gate = fm.gates[seq_gid]
        inst = gate.hier_instance or gate.name
        cell_def = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None

        # Classify whether fanins reflect lowered cell vs design-level SDFF/DFF/DLAT
        d_gid, clk_gid, se_gid, si_pin_gid, set_gid, rst_gid = self._extract_seq_fanins(fm, gate, cell_def)

        # Record ScanElement
        clk_dom = self._resolve_clock_domain(fm, clk_gid) if clk_gid is not None else None
        clk_edge = "negedge" if gate.clock_polarity < 0 else "posedge"
        role_str = "lockup" if self._is_lockup_gate(ctx, gate) else ("transparent_latch" if gate.gate_type == GateType.DLAT else "scan")
        scan_elements[seq_gid] = ScanElement(
            gate_id=seq_gid,
            hier_instance=inst,
            cell_name=gate.cell_name or gate.gate_type.value,
            scan_role=role_str,
            clock_domain=clk_dom,
            clock_edge=clk_edge,
        )

        # D10: Clock and data shorted together
        if clk_gid is not None and d_gid is not None:
            r_clk, _ = _trace_through_buffers(fm, clk_gid)
            r_d, _ = _trace_through_buffers(fm, d_gid)
            if r_clk == r_d:
                findings.append(
                    self._finding(
                        "D10",
                        f"Sequential cell '{inst}' clock and data pins are shorted together.",
                        chain=chain_name,
                        instance=inst,
                        pin=inst,
                        gate_id=seq_gid,
                        cone=(seq_gid, clk_gid, d_gid),
                        detail="clock == data",
                    )
                )

        # T3 (Clock Gater) & T4 (Missing Shift Clock Pulse)
        if clk_gid is not None:
            clk_err = self._check_clock_path(
                fm=fm,
                chain_name=chain_name,
                seq_gid=seq_gid,
                inst=inst,
                clk_gid=clk_gid,
                shift_vals=shift_vals,
                pulsing_pi_gids=pulsing_pi_gids,
                active_clks=active_clks,
                findings=findings,
                is_latch=(gate.gate_type == GateType.DLAT),
            )
            if clk_err is not None:
                return None, clk_err

        # T6: Async Set or Reset overriding shifted data during shift
        for ctrl_label, ctrl_gid in (("set", set_gid), ("reset", rst_gid)):
            if ctrl_gid is None:
                continue
            cval = shift_vals.get(ctrl_gid, "X")
            # Determine polarity if design-level direct pin
            is_low_pin = _is_async_active_low(fm, gate, ctrl_gid)
            active_asserted = (cval == "0") if is_low_pin else (cval == "1")
            if active_asserted:
                cone = (seq_gid,) + _collect_cone_backward(fm, ctrl_gid)
                msg = (
                    f"Async {ctrl_label} overrides shifted data on '{inst}' during shift."
                )
                findings.append(
                    self._finding(
                        "T6",
                        msg,
                        chain=chain_name,
                        instance=inst,
                        pin=f"{inst}/{ctrl_label}",
                        gate_id=seq_gid,
                        cone=cone,
                    )
                )
                return None, (seq_gid, msg, cone)

        # Follow scan-in branch on design-level SDFF (or plain D / MUX for lowered primitive SDFF)
        if se_gid is not None and si_pin_gid is not None:
            se_val = shift_vals.get(se_gid, "X")
            if se_val != "1":
                cone = (seq_gid,) + _collect_cone_backward(fm, se_gid)
                msg = (
                    f"Scan enable '{fm.gates[se_gid].name}' evaluates to '{se_val}' instead of '1' on SDFF '{inst}' during shift."
                )
                findings.append(
                    self._finding(
                        "T5",
                        msg,
                        chain=chain_name,
                        instance=inst,
                        pin=f"{inst}/SE",
                        gate_id=seq_gid,
                        cone=cone,
                    )
                )
                return None, (seq_gid, msg, cone)
            return si_pin_gid, None

        return d_gid, None

    def _extract_seq_fanins(
        self, fm: FlatModel, gate: FlatGate, cell_def: Any
    ) -> tuple[int | None, int | None, int | None, int | None, int | None, int | None]:
        """Return ``(d_gid, clk_gid, se_gid, si_gid, set_gid, rst_gid)`` for any DFF/SDFF/DLAT."""
        ins = list(gate.fanins)
        if not ins:
            return None, None, None, None, None, None

        # Heuristic 1: Lowered template DFF/DLAT (from cell_lowering) has fanins=(d_id, clk_id, set_id, rst_id)
        # where clk_id or set_id/d_id comes from __in_ proxy wrappers or MUX scan muxes.
        first = fm.gates[ins[0]]
        has_in_proxy = any("__in_" in fm.gates[gid].name for gid in ins if 0 <= gid < len(fm.gates))
        is_lowered = bool(
            has_in_proxy or (cell_def is not None and first.gate_type == GateType.MUX)
        )
        # Also detect standalone lowered DFF without registry when MUX sits on D and clk follows it
        if not is_lowered and first.gate_type == GateType.MUX and len(ins) == 4 and self._looks_like_clock_gate(fm, ins[1]):
            is_lowered = True

        if is_lowered:
            d_gid = ins[0]
            clk_gid = ins[1] if len(ins) > 1 else None
            set_gid = ins[2] if len(ins) > 2 else None
            rst_gid = ins[3] if len(ins) > 3 else None
            # Only report non-TIE0 set/rst if meaningful
            if set_gid is not None and fm.gates[set_gid].gate_type == GateType.TIE0:
                set_gid = None
            if rst_gid is not None and fm.gates[rst_gid].gate_type == GateType.TIE0:
                rst_gid = None
            return d_gid, clk_gid, None, None, set_gid, rst_gid

        # Flattener design-level / builtin primitive ordering: [CK/CLK/CP/G/EN, D, SI, SE, ... async ...]
        cname_up = (gate.cell_name or "").upper()
        clk_gid = ins[0]
        d_gid = ins[1] if len(ins) > 1 else None
        si_gid: int | None = None
        se_gid: int | None = None
        set_gid: int | None = None
        rst_gid: int | None = None

        is_sdff = "SDFF" in cname_up or (cell_def is not None and cell_def.role == CellRole.SDFF)
        if is_sdff and len(ins) >= 4:
            si_gid = ins[2]
            se_gid = ins[3]
            rem = ins[4:]
        elif not is_sdff and len(ins) >= 4 and self._looks_like_se_gate(fm, ins[3]):
            si_gid = ins[2]
            se_gid = ins[3]
            rem = ins[4:]
        else:
            rem = ins[2:]

        for extra_gid in rem:
            p_up = _normalize_pin_suffix(fm.gates[extra_gid].hier_pin or fm.gates[extra_gid].name)
            if any(tok in p_up for tok in ("SET", "PRE", "SD")):
                set_gid = extra_gid
            elif any(tok in p_up for tok in ("RST", "CLR", "CD", "RESET")):
                rst_gid = extra_gid
            elif rst_gid is None:
                rst_gid = extra_gid
        return d_gid, clk_gid, se_gid, si_gid, set_gid, rst_gid

    def _check_clock_path(
        self,
        *,
        fm: FlatModel,
        chain_name: str,
        seq_gid: int,
        inst: str,
        clk_gid: int,
        shift_vals: dict[int, str],
        pulsing_pi_gids: set[int],
        active_clks: set[str],
        findings: list[DrcFindingSpec],
        is_latch: bool,
    ) -> tuple[int, str, tuple[int, ...]] | None:
        """Trace backward along sequential cell clock cone detecting ICG blocks (T3) or dead clocks (T4)."""
        root_gid, _ = _trace_through_buffers(fm, clk_gid)
        rg = fm.gates[root_gid]

        # Direct PI clock -> check shift pulsing
        if rg.gate_type == GateType.PI:
            clk_name = _strip_bus(rg.hier_pin or rg.name)
            if root_gid not in pulsing_pi_gids and clk_name not in active_clks:
                cone = (seq_gid, clk_gid, root_gid) if clk_gid != root_gid else (seq_gid, root_gid)
                msg = f"Scan cell '{inst}' clock '{clk_name}' fails to pulse during shift procedure."
                findings.append(
                    self._finding(
                        "T4",
                        msg,
                        chain=chain_name,
                        instance=inst,
                        pin=f"{inst}/CK",
                        gate_id=seq_gid,
                        clock_name=clk_name,
                        cone=cone,
                    )
                )
                return (seq_gid, msg, cone)
            return None

        # Constant tied clock
        if rg.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
            cone = (seq_gid,) + _collect_cone_backward(fm, clk_gid)
            msg = f"Scan cell '{inst}' clock is tied to constant {rg.gate_type.value} and cannot pulse."
            findings.append(
                self._finding(
                    "T4",
                    msg,
                    chain=chain_name,
                    instance=inst,
                    pin=f"{inst}/CK",
                    gate_id=seq_gid,
                    cone=cone,
                )
            )
            return (seq_gid, msg, cone)

        # Clock Gater (AND / NAND / OR / NOR / MUX / ICG DLAT)
        if rg.gate_type in (GateType.AND, GateType.NAND, GateType.OR, GateType.NOR):
            ctrl_val = "0" if rg.gate_type in (GateType.AND, GateType.NAND) else "1"
            blocked_side: list[int] = []
            for fi in rg.fanins:
                froot, _ = _trace_through_buffers(fm, fi)
                fval = shift_vals.get(fi, "X")
                if froot in pulsing_pi_gids:
                    continue
                if fval == ctrl_val or (
                    fm.gates[froot].gate_type == GateType.DLAT and shift_vals.get(fi, "X") != ("1" if ctrl_val == "0" else "0")
                ):
                    blocked_side.append(fi)
            if blocked_side:
                en_cone = _collect_cone_backward(fm, blocked_side[0])
                cone = tuple(dict.fromkeys((seq_gid, root_gid) + en_cone))
                msg = (
                    f"Scan cell '{inst}' clock path blocked by clock gater '{rg.hier_instance or rg.name}' "
                    f"(gating enable '{fm.gates[blocked_side[0]].name}'={shift_vals.get(blocked_side[0], 'X')})."
                )
                findings.append(
                    self._finding(
                        "T3",
                        msg,
                        chain=chain_name,
                        instance=rg.hier_instance or inst,
                        pin=rg.hier_pin or f"{inst}/CK",
                        gate_id=root_gid,
                        cone=cone,
                    )
                )
                return (root_gid, msg, cone)
            # Check underlying clock input passes pulsing clock
            for fi in rg.fanins:
                froot, _ = _trace_through_buffers(fm, fi)
                if froot in pulsing_pi_gids:
                    return None

        if rg.gate_type == GateType.DLAT or _is_icg_latch(rg, fm):
            # ICG cell modeled directly or as latch gate
            if is_latch:
                # Lockup latch / transparent latch gated on clock
                return None
            en_val = shift_vals.get(rg.fanins[0], "X") if rg.fanins else "X"
            if en_val != "1":
                cone = (seq_gid,) + _collect_cone_backward(fm, root_gid)
                msg = f"Integrated clock gater '{rg.hier_instance or rg.name}' blocks shift clock to '{inst}' (enable={en_val})."
                findings.append(
                    self._finding(
                        "T3",
                        msg,
                        chain=chain_name,
                        instance=rg.hier_instance or inst,
                        pin=rg.hier_pin or f"{inst}/CK",
                        gate_id=root_gid,
                        cone=cone,
                    )
                )
                return (root_gid, msg, cone)

        # Fallback: verify at least one PI clock in the clock cone pulses
        cone = _collect_cone_backward(fm, clk_gid)
        if not any(g in pulsing_pi_gids for g in cone):
            msg = f"Scan cell '{inst}' clock cone contains no pulsing shift clock."
            findings.append(
                self._finding(
                    "T4",
                    msg,
                    chain=chain_name,
                    instance=inst,
                    pin=f"{inst}/CK",
                    gate_id=seq_gid,
                    cone=(seq_gid,) + cone,
                )
            )
            return (seq_gid, msg, (seq_gid,) + cone)
        return None

    # ------------------------------------------------------------------
    # Shadow, Copy, Extra, Non-Scan, & Transparent Latch Analysis (D1-D14)
    # ------------------------------------------------------------------

    def _analyze_d_rules(
        self,
        *,
        ctx: DrcContext,
        fm: FlatModel,
        traced_seq_set: set[int],
        shift_vals: dict[int, str],
        result: ScanTraceResult,
    ) -> None:
        """Inspect untraced & coupled sequential cells for ``D1``–``D14``."""
        has_seq_transparent_proc = (
            ctx.procfile is not None and "seq_transparent" in ctx.procfile.procedures
        )
        non_scan_cfg: dict[str, Any] = {}
        if ctx.design is not None and isinstance(ctx.design.attributes.get("non_scan_cells"), Mapping):
            non_scan_cfg = dict(ctx.design.attributes["non_scan_cells"])

        for seq_gid in list(fm.dff_ids) + list(fm.dlat_ids):
            gate = fm.gates[seq_gid]
            inst = gate.hier_instance or gate.name
            cell_def = ctx.cell_registry.get_cell(gate.cell_name) if (ctx.cell_registry and gate.cell_name) else None

            # Transparent latch inspection (D6, D11)
            if gate.gate_type == GateType.DLAT and not _is_icg_latch(gate, fm):
                is_lockup = self._is_lockup_gate(ctx, gate)
                if not is_lockup:
                    _, en_gid, _, _, _, _ = self._extract_seq_fanins(fm, gate, cell_def)
                    en_name = fm.gates[en_gid].name if en_gid is not None else None
                    result.transparent_latches.append(
                        TransparentLatchInfo(
                            gate_id=seq_gid,
                            hier_instance=inst,
                            cell_name=gate.cell_name or "DLAT",
                            enable_net=en_name,
                            non_scan_class="TLA",
                            has_seq_transparent=has_seq_transparent_proc,
                            is_lockup=False,
                        )
                    )
                    result.d_findings.append(
                        self._finding(
                            "D6",
                            f"Transparent latch '{inst}' detected along datapath (enable={en_name or '<unknown>'}).",
                            instance=inst,
                            pin=f"{inst}/G",
                            gate_id=seq_gid,
                            detail=f"TLA enable={en_name or '?'}",
                        )
                    )
                    result.d_findings.append(
                        self._finding(
                            "D5",
                            f"Transparent latch '{inst}' classified as non-scan (TLA).",
                            instance=inst,
                            pin=f"{inst}/Q",
                            gate_id=seq_gid,
                            detail="TLA",
                        )
                    )
                    if not has_seq_transparent_proc:
                        result.d_findings.append(
                            self._finding(
                                "D11",
                                f"Transparent latch '{inst}' lacks 'seq_transparent' procedure for capture.",
                                instance=inst,
                                pin=f"{inst}/Q",
                                gate_id=seq_gid,
                                detail="missing seq_transparent",
                            )
                        )
                continue

            if seq_gid in traced_seq_set:
                # Traced scan cell checks: D13 (multi-bit), D14 (retention save/restore)
                if gate.cell_name and any(tok in gate.cell_name.upper() for tok in ("RET", "SRDFF", "SAVE")):
                    for fi in gate.fanins:
                        fn = fm.gates[fi].name.upper()
                        if any(k in fn for k in ("SAVE", "RESTORE", "RETN")) and shift_vals.get(fi) == "1":
                            result.d_findings.append(
                                self._finding(
                                    "D14",
                                    f"Retention scan cell '{inst}' save/restore signal '{fm.gates[fi].name}' active during shift.",
                                    instance=inst,
                                    pin=fm.gates[fi].hier_pin or inst,
                                    gate_id=seq_gid,
                                    detail="retention control active",
                                )
                            )
                continue

            # Ignore ICG internal latches
            if _is_icg_latch(gate, fm):
                continue

            # Untraced DFF: classify relative to traced scan cells!
            d_gid, clk_gid, _, _, _, _ = self._extract_seq_fanins(fm, gate, cell_def)
            if clk_gid is not None and d_gid is not None:
                r_clk, _ = _trace_through_buffers(fm, clk_gid)
                r_d, _ = _trace_through_buffers(fm, d_gid)
                if r_clk == r_d:
                    result.d_findings.append(
                        self._finding(
                            "D10",
                            f"Sequential cell '{inst}' clock and data pins are shorted together.",
                            instance=inst,
                            pin=inst,
                            gate_id=seq_gid,
                            cone=(seq_gid, clk_gid, d_gid),
                            detail="clock == data",
                        )
                    )
            clk_dom = self._resolve_clock_domain(fm, clk_gid) if clk_gid is not None else None
            master_info = self._find_driving_scan_master(fm, d_gid, traced_seq_set)

            if master_info is not None:
                master_gid, inv_from_master, has_comb_logic = master_info
                m_gate = fm.gates[master_gid]
                m_inst = m_gate.hier_instance or m_gate.name
                m_el = result.scan_elements.get(master_gid)
                m_clk = m_el.clock_domain if m_el else None

                # Emit D1 on master scan element
                result.d_findings.append(
                    self._finding(
                        "D1",
                        f"Scan cell '{m_inst}' acts as master element for '{inst}'.",
                        instance=m_inst,
                        pin=f"{m_inst}/Q",
                        gate_id=master_gid,
                        detail=f"feeds {inst}",
                    )
                )

                if not has_comb_logic and not inv_from_master:
                    # Identical / Copy relationship (D2, D8 if clk differs)
                    rel = "remote_copy"
                    result.shadow_relationships.append(
                        ShadowRelationship(
                            master_gate_id=master_gid,
                            master_instance=m_inst,
                            shadow_gate_id=seq_gid,
                            shadow_instance=inst,
                            relationship=rel,
                            master_clock=m_clk,
                            shadow_clock=clk_dom,
                            hold_required=(clk_dom != m_clk),
                            inverted_polarity=False,
                        )
                    )
                    result.d_findings.append(
                        self._finding(
                            "D2",
                            f"Untraced element '{inst}' classified as copy/remote element of scan master '{m_inst}'.",
                            instance=inst,
                            pin=f"{inst}/D",
                            gate_id=seq_gid,
                            detail=f"copy of {m_inst}",
                        )
                    )
                    if clk_dom and m_clk and clk_dom != m_clk:
                        result.d_findings.append(
                            self._finding(
                                "D8",
                                f"Shadow/copy cell '{inst}' clock '{clk_dom}' differs from master '{m_inst}' shift clock '{m_clk}'.",
                                instance=inst,
                                pin=f"{inst}/CK",
                                gate_id=seq_gid,
                                detail=f"{clk_dom} != {m_clk}",
                            )
                        )
                elif not has_comb_logic and inv_from_master:
                    result.shadow_relationships.append(
                        ShadowRelationship(
                            master_gate_id=master_gid,
                            master_instance=m_inst,
                            shadow_gate_id=seq_gid,
                            shadow_instance=inst,
                            relationship="copy_inverted",
                            master_clock=m_clk,
                            shadow_clock=clk_dom,
                            hold_required=False,
                            inverted_polarity=True,
                        )
                    )
                    result.d_findings.append(
                        self._finding(
                            "D9",
                            f"Copy cell '{inst}' Q/QN polarity is inverted relative to scan master '{m_inst}'.",
                            instance=inst,
                            pin=f"{inst}/D",
                            gate_id=seq_gid,
                            detail=f"inverted from {m_inst}",
                        )
                    )
                else:
                    # Shadow element with combinational shadow update cone (D3)
                    result.shadow_relationships.append(
                        ShadowRelationship(
                            master_gate_id=master_gid,
                            master_instance=m_inst,
                            shadow_gate_id=seq_gid,
                            shadow_instance=inst,
                            relationship="shadow",
                            master_clock=m_clk,
                            shadow_clock=clk_dom,
                            hold_required=True,
                            inverted_polarity=inv_from_master,
                        )
                    )
                    result.d_findings.append(
                        self._finding(
                            "D3",
                            f"Shadow element '{inst}' driven by scan master '{m_inst}' requires hold handling.",
                            instance=inst,
                            pin=f"{inst}/D",
                            gate_id=seq_gid,
                            detail=f"master={m_inst}",
                        )
                    )
                    if clk_dom and m_clk and clk_dom != m_clk:
                        result.d_findings.append(
                            self._finding(
                                "D8",
                                f"Shadow cell '{inst}' update clock '{clk_dom}' differs from master '{m_inst}' shift clock '{m_clk}'.",
                                instance=inst,
                                pin=f"{inst}/CK",
                                gate_id=seq_gid,
                                detail=f"{clk_dom} != {m_clk}",
                            )
                        )
            else:
                # Untraced non-scan element: D5 (or explicit non_scan classification)
                ns_class = non_scan_cfg.get(inst, "TLA" if gate.gate_type == GateType.DLAT else "INIT")
                result.shadow_relationships.append(
                    ShadowRelationship(
                        master_gate_id=seq_gid,
                        master_instance=inst,
                        shadow_gate_id=seq_gid,
                        shadow_instance=inst,
                        relationship="non_scan",
                        master_clock=clk_dom,
                        shadow_clock=clk_dom,
                    )
                )
                result.d_findings.append(
                    self._finding(
                        "D5",
                        f"Untraced sequential cell '{inst}' classified as non-scan ({ns_class}).",
                        instance=inst,
                        pin=f"{inst}/Q",
                        gate_id=seq_gid,
                        detail=str(ns_class),
                    )
                )

    # ------------------------------------------------------------------
    # Low-Level Predicates
    # ------------------------------------------------------------------

    def _find_driving_scan_master(
        self, fm: FlatModel, start_gid: int | None, traced_seq_set: set[int]
    ) -> tuple[int, bool, bool] | None:
        """Walk upstream through combinational cone looking for a traced scan cell driver."""
        if start_gid is None or not traced_seq_set:
            return None
        queue: list[tuple[int, int, bool]] = [(start_gid, 0, False)]
        seen: set[int] = set()
        while queue and len(seen) < 64:
            gid, inv, comb = queue.pop(0)
            if gid in seen or gid < 0 or gid >= len(fm.gates):
                continue
            seen.add(gid)
            if gid in traced_seq_set:
                return gid, bool(inv & 1), comb
            g = fm.gates[gid]
            if g.gate_type in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX, GateType.DFF, GateType.DLAT):
                continue
            next_inv = inv ^ (1 if g.gate_type in (GateType.INV, GateType.NAND, GateType.NOR) else 0)
            next_comb = comb or (g.gate_type not in (GateType.BUF, GateType.INV, GateType.PO))
            for fi in g.fanins:
                queue.append((fi, next_inv, next_comb))
        return None

    def _can_reach_target(self, fm: FlatModel, start_gid: int, target_gid: int) -> bool:
        """Breadth-limited combinational/sequential reachability from ``start_gid`` back to ``target_gid``."""
        if start_gid == target_gid:
            return True
        stack = [start_gid]
        seen: set[int] = set()
        while stack and len(seen) < 256:
            gid = stack.pop()
            if gid == target_gid:
                return True
            if gid in seen or gid < 0 or gid >= len(fm.gates):
                continue
            seen.add(gid)
            g = fm.gates[gid]
            if g.gate_type in (GateType.PI, GateType.TIE0, GateType.TIE1, GateType.TIEX):
                continue
            for fi in g.fanins:
                if fi not in seen:
                    stack.append(fi)
        return False

    def _is_scan_enable_cone(
        self, fm: FlatModel, sel_gid: int, se_pi_gids: set[int], scan_enable: str | None
    ) -> bool:
        root, _ = _trace_through_buffers(fm, sel_gid)
        if root in se_pi_gids:
            return True
        rg = fm.gates[root]
        base = _strip_bus(rg.hier_pin or rg.name)
        if scan_enable and base == _strip_bus(scan_enable):
            return True
        return any(tok in base.upper() for tok in ("SE", "SCAN_EN", "SHIFT_EN"))

    def _looks_like_clock_gate(self, fm: FlatModel, gid: int) -> bool:
        root, _ = _trace_through_buffers(fm, gid)
        rg = fm.gates[root]
        name_up = (rg.hier_pin or rg.name).upper()
        pin_suf = _normalize_pin_suffix(rg.hier_pin)
        return pin_suf in _CLOCK_PIN_NAMES or "CLK" in name_up or "CK" in name_up

    def _looks_like_se_gate(self, fm: FlatModel, gid: int) -> bool:
        root, _ = _trace_through_buffers(fm, gid)
        rg = fm.gates[root]
        name_up = (rg.hier_pin or rg.name).upper()
        pin_suf = _normalize_pin_suffix(rg.hier_pin)
        return pin_suf in ("SE", "SEN") or "SE" in name_up or "SCAN_EN" in name_up

    @staticmethod
    def _resolve_clock_domain(fm: FlatModel, clk_gid: int | None) -> str | None:
        if clk_gid is None:
            return None
        root, _ = _trace_through_buffers(fm, clk_gid)
        rg = fm.gates[root]
        if rg.gate_type == GateType.PI:
            return _strip_bus(rg.hier_pin or rg.name)
        # Walk up gater cone to find clock PI
        for gid in _collect_cone_backward(fm, root, max_gates=16):
            g = fm.gates[gid]
            if g.gate_type == GateType.PI and any(tok in g.name.upper() for tok in ("CLK", "CK")):
                return _strip_bus(g.hier_pin or g.name)
        return _strip_bus(rg.name)

    @staticmethod
    def _is_lockup_gate(ctx: DrcContext, gate: FlatGate) -> bool:
        if ctx.cell_registry and gate.cell_name:
            cdef = ctx.cell_registry.get_cell(gate.cell_name)
            if cdef is not None and cdef.role in _LOCKUP_ROLES:
                return True
        cname_up = (gate.cell_name or "").upper()
        iname_up = (gate.hier_instance or gate.name).upper()
        return "LOCKUP" in cname_up or "LOCKUP" in iname_up or "LOCK" in cname_up or "LOCK" in iname_up

    @staticmethod
    def _finding(
        rule_id: str,
        message: str,
        *,
        chain: str | None = None,
        instance: str | None = None,
        pin: str | None = None,
        gate_id: int | None = None,
        clock_name: str | None = None,
        cone: tuple[int, ...] = (),
        detail: str = "",
    ) -> DrcFindingSpec:
        return DrcFindingSpec(
            rule_id=rule_id,
            message=message,
            hier_instance=instance,
            hier_pin=pin,
            gate_id=gate_id,
            clock_name=clock_name,
            chain_name=chain,
            cone_gate_ids=cone,
            callout_fields={
                "chain": chain or "<none>",
                "instance": instance or "<none>",
                "pin": pin or "<none>",
                "detail": detail or message,
            },
        )


def active_clks_lookup(active_clocks: set[str], gate: FlatGate) -> set[str]:
    _ = gate
    return active_clocks


def _is_icg_latch(gate: FlatGate, fm: FlatModel) -> bool:
    cname_up = (gate.cell_name or "").upper()
    iname_up = (gate.hier_instance or gate.name).upper()
    if "ICG" in cname_up or "CLKGAT" in cname_up or "ICG" in iname_up:
        return True
    # Check if latch Q exclusively feeds an AND/NAND gate alongside a clock
    for fo in gate.fanouts:
        if 0 <= fo < len(fm.gates) and fm.gates[fo].gate_type in (GateType.AND, GateType.NAND):
            if any("CLK" in fm.gates[fi].name.upper() or "CK" in fm.gates[fi].name.upper() for fi in fm.gates[fo].fanins):
                return True
    return False


def _is_async_active_low(fm: FlatModel, seq_gate: FlatGate, ctrl_gid: int) -> bool:
    cname_up = (seq_gate.cell_name or "").upper()
    pin_name = (fm.gates[ctrl_gid].hier_pin or fm.gates[ctrl_gid].name).rsplit("/", 1)[-1].upper()
    if pin_name in _ACTIVE_LOW_PINS or pin_name.endswith("_N") or pin_name.endswith("_B"):
        return True
    if "RSTN" in cname_up or "CLRN" in cname_up:
        return True
    return False


def _eval_comb_with_shift(gate: FlatGate, ins: list[str]) -> str:
    """Propagate 4-val constants alongside symbolic shift sensitivity ``'S'``."""
    if not ins:
        return _eval_4val_comb(gate, ins)
    if "S" not in ins:
        return _eval_4val_comb(gate, ins)

    gt = gate.gate_type
    if gt in (GateType.BUF, GateType.INV, GateType.PO):
        return "S"
    if gt == GateType.AND:
        if "0" in ins:
            return "0"
        return "S" if all(v in ("1", "S") for v in ins) else "X"
    if gt == GateType.NAND:
        if "0" in ins:
            return "1"
        return "S" if all(v in ("1", "S") for v in ins) else "X"
    if gt == GateType.OR:
        if "1" in ins:
            return "1"
        return "S" if all(v in ("0", "S") for v in ins) else "X"
    if gt == GateType.NOR:
        if "1" in ins:
            return "0"
        return "S" if all(v in ("0", "S") for v in ins) else "X"
    if gt in (GateType.XOR, GateType.XNOR):
        return "S" if all(v in ("0", "1", "S") for v in ins) else "X"
    if gt == GateType.MUX and len(ins) >= 3:
        sel, d0, d1 = ins[0], ins[1], ins[2]
        if sel == "0":
            return d0
        if sel == "1":
            return d1
        return "X"
    if gt in (GateType.TSD, GateType.BUS):
        if len(ins) >= 2:
            data, en = ins[0], ins[1]
            return data if en == "1" else ("Z" if en == "0" else "X")
        return "S"
    return "X"


# =============================================================================
# DRC Evaluators Registered on DrcEngine
# =============================================================================


def evaluate_t_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Run Scan Chain Tracer and return all ``T1``–``T27`` findings."""
    tracer = ScanChainTracer()
    res = tracer.trace(ctx)
    return res.t_findings


def evaluate_d_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Run Shadow/Copy/Extra/Transparent-Latch analysis and return ``D1``–``D14`` findings."""
    tracer = ScanChainTracer()
    res = tracer.trace(ctx)
    return res.d_findings
