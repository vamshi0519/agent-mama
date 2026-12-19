"""Hierarchical Gate-Level Design Flattener (``create_flat_model``).

Stage F Phase 35 (Milestone M045) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): imports Python stdlib, Layer 0
(``agent_mama.errors``), and Layer 1 (``agent_mama.core``) only. Must not
import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.core.cell_lowering import CellSubGraph, lower_cell
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    BitRef,
    CellDef,
    CellRole,
    DesignAbstraction,
    DesignIR,
    FlatGate,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    PinDirection,
    Port,
)
from agent_mama.errors import FlatteningError, Severity, SourceSpan


_VALID_GATE_LEVELS: frozenset[str] = frozenset({"primitive", "design"})

# Canonical primitive cell names recognized directly without a Liberty entry
_BUILTIN_PRIMITIVE_CELLS: dict[str, GateType] = {
    "AND": GateType.AND,
    "AND2": GateType.AND,
    "AND3": GateType.AND,
    "AND4": GateType.AND,
    "GEN_AND2": GateType.AND,
    "OR": GateType.OR,
    "OR2": GateType.OR,
    "OR3": GateType.OR,
    "OR4": GateType.OR,
    "GEN_OR2": GateType.OR,
    "NAND": GateType.NAND,
    "NAND2": GateType.NAND,
    "NAND3": GateType.NAND,
    "GEN_NAND2": GateType.NAND,
    "NOR": GateType.NOR,
    "NOR2": GateType.NOR,
    "NOR3": GateType.NOR,
    "GEN_NOR2": GateType.NOR,
    "XOR": GateType.XOR,
    "XOR2": GateType.XOR,
    "GEN_XOR2": GateType.XOR,
    "XNOR": GateType.XNOR,
    "XNOR2": GateType.XNOR,
    "GEN_XNOR2": GateType.XNOR,
    "INV": GateType.INV,
    "NOT": GateType.INV,
    "GEN_INV": GateType.INV,
    "BUF": GateType.BUF,
    "BUFF": GateType.BUF,
    "GEN_BUF": GateType.BUF,
    "MUX": GateType.MUX,
    "MUX2": GateType.MUX,
    "GEN_MUX2": GateType.MUX,
    "DFF": GateType.DFF,
    "GEN_DFF": GateType.DFF,
    "GEN_SDFF": GateType.DFF,
    "SDFF": GateType.DFF,
    "DLAT": GateType.DLAT,
    "LATCH": GateType.DLAT,
    "GEN_DLAT": GateType.DLAT,
    "TSD": GateType.TSD,
    "BUFIF1": GateType.TSD,
    "TRIBUF": GateType.TSD,
    "GEN_TRIBUF": GateType.TSD,
    "BUS": GateType.BUS,
    "ZHOLD": GateType.ZHOLD,
    "TIE0": GateType.TIE0,
    "TIELO": GateType.TIE0,
    "GEN_TIE0": GateType.TIE0,
    "TIE1": GateType.TIE1,
    "TIEHI": GateType.TIE1,
    "GEN_TIE1": GateType.TIE1,
    "TIEX": GateType.TIEX,
    "RAM": GateType.RAM,
    "SRAM": GateType.RAM,
}


@dataclass(slots=True)
class FlatteningOptions:
    """Configuration knobs controlling hierarchical design flattening."""

    gate_level: str = "primitive"  # "primitive" | "design"
    context_no_rtl: bool = False
    blackbox_modules: tuple[str, ...] = ()
    max_gate_warning_threshold: int = 500_000
    max_fanin_decomposition: int = 32
    allow_dangling_inputs: bool = True
    ignore_errors: bool = False

    def __post_init__(self) -> None:
        gl = self.gate_level.strip().lower()
        if gl not in _VALID_GATE_LEVELS:
            raise FlatteningError(
                f"Invalid gate_level '{self.gate_level}'; expected 'primitive' or 'design'.",
                code="FLAT-001",
            )
        self.gate_level = gl


@dataclass(frozen=True, slots=True)
class FlatteningDiagnostic:
    """Single ``FN`` / ``FP`` / ``FG`` flattening rule finding."""

    rule_id: str
    severity: Severity
    message: str
    hier_path: str | None = None
    span: SourceSpan | None = None

    def format_tessent(self) -> str:
        loc = f" ({self.hier_path})" if self.hier_path else ""
        return f"// {self.severity.value}: [{self.rule_id}] {self.message}{loc}"


@dataclass(slots=True)
class FlatteningResult:
    """Complete output of :func:`create_flat_model`, with bidirectional hier maps and diagnostics."""

    flat_model: FlatModel
    diagnostics: list[FlatteningDiagnostic] = field(default_factory=list)
    gate_to_hier_path: dict[int, tuple[str | None, str | None]] = field(default_factory=dict)
    pin_to_gate_id: dict[str, int] = field(default_factory=dict)
    gate_type_counts: dict[str, int] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for d in self.diagnostics if d.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for d in self.diagnostics if d.severity == Severity.WARNING)

    @property
    def rule_ids(self) -> set[str]:
        return {d.rule_id for d in self.diagnostics}


def _bit_range_contains(br: BitRange | None, idx: int | None) -> bool:
    if idx is None or br is None:
        return True
    lo, hi = min(br.msb, br.lsb), max(br.msb, br.lsb)
    return lo <= idx <= hi


def _bit_ref_key(ref: BitRef) -> tuple[str, int | None]:
    if ref.is_constant:
        return (f"__CONST_{ref.const_val}", None)
    return (ref.net_name, ref.bit_index)


class DesignFlattener:
    """Flattens a hierarchical ``DesignIR`` into a dense simulation :class:`FlatModel`."""

    def __init__(
        self,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        options: FlatteningOptions | None = None,
    ) -> None:
        self.cell_registry = cell_registry or CellLibraryRegistry()
        self.options = options or FlatteningOptions()

    def flatten(
        self,
        design: DesignIR,
        *,
        options: FlatteningOptions | None = None,
    ) -> FlatteningResult:
        opts = options or self.options
        top_mod = design.get_top_module()
        fm = FlatModel(design_name=top_mod.name)
        diags: list[FlatteningDiagnostic] = []
        bb_set = set(opts.blackbox_modules)

        def _emit(
            rule_id: str,
            sev: Severity,
            msg: str,
            *,
            hier_path: str | None = None,
            span: SourceSpan | None = None,
        ) -> None:
            diags.append(
                FlatteningDiagnostic(
                    rule_id=rule_id,
                    severity=sev,
                    message=msg,
                    hier_path=hier_path,
                    span=span,
                )
            )

        # Signal canonicalization using Union-Find across hierarchy port boundaries
        sig_parent: dict[str, str] = {}
        sig_drivers: dict[str, list[tuple[int, GateType]]] = {}
        pending_fanins: dict[int, list[str | int]] = {}  # gid -> list[sig_id or concrete int gid]
        po_sig_links: list[tuple[int, str]] = []  # (po_gid, sig_id)
        cell_meta_cache: dict[str, tuple[dict[str, PinDirection], list[tuple[str, Severity, str]]]] = {}
        seen_hier_insts: set[str] = set()
        lower_cache: dict[str, CellSubGraph] = {}

        def _sig_find(s: str) -> str:
            sig_parent.setdefault(s, s)
            cur = s
            while sig_parent[cur] != cur:
                sig_parent[cur] = sig_parent[sig_parent[cur]]
                cur = sig_parent[cur]
            return cur

        def _sig_union(a: str, b: str) -> str:
            ra, rb = _sig_find(a), _sig_find(b)
            if ra == rb:
                return ra
            # Keep top-level / constant root canonical when merging
            if rb.startswith("__CONST_") or (ra.count("::") > rb.count("::") and not ra.startswith("__CONST_")):
                sig_parent[ra] = rb
                return rb
            sig_parent[rb] = ra
            return ra

        def _scope_sig(scope: str, net_name: str, bit_idx: int | None) -> str:
            suffix = f"[{bit_idx}]" if bit_idx is not None else ""
            sname = f"{scope}::{net_name}{suffix}"
            _sig_find(sname)
            return sname

        def _resolve_bitref(scope: str, mod: ModuleDef, ref: BitRef, hp: str) -> str:
            if ref.is_constant:
                cval = (ref.const_val or "X").upper()
                cname = f"__CONST_{cval}"
                _sig_find(cname)
                return cname
            net = mod.nets.get(ref.net_name)
            port = mod.ports.get(ref.net_name)
            if ref.bit is not None:
                br = net.bit_range if net is not None else (port.bit_range if port is not None else None)
                if br is not None and not _bit_range_contains(br, ref.bit):
                    _emit(
                        "FN9",
                        Severity.ERROR,
                        f"Bit index [{ref.bit}] out of range for '{ref.net_name}' ({br.msb}:{br.lsb}).",
                        hier_path=hp,
                    )
            return _scope_sig(scope, ref.net_name, ref.bit)

        def _alloc_tie(val: str) -> int:
            gtype = {"0": GateType.TIE0, "1": GateType.TIE1}.get(val, GateType.TIEX)
            return fm.add_gate(gtype, f"__tie_{val}_{fm.gate_count}", init_val=val)

        # Register constant rails up front
        tie0_gid = fm.add_gate(GateType.TIE0, "__CONST_0", init_val="0")
        tie1_gid = fm.add_gate(GateType.TIE1, "__CONST_1", init_val="1")
        tiex_gid = fm.add_gate(GateType.TIEX, "__CONST_X", init_val="X")
        sig_drivers["__CONST_0"] = [(tie0_gid, GateType.TIE0)]
        sig_drivers["__CONST_1"] = [(tie1_gid, GateType.TIE1)]
        sig_drivers["__CONST_X"] = [(tiex_gid, GateType.TIEX)]
        sig_drivers["__CONST_Z"] = [(tiex_gid, GateType.TIEX)]

        # FG2 / FG3 / FG9 top-level port sanity checks
        in_ports = [p for p in top_mod.ports.values() if p.direction in (PinDirection.INPUT, PinDirection.INOUT)]
        out_ports = [p for p in top_mod.ports.values() if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)]
        if not in_ports:
            _emit("FG3", Severity.WARNING, f"Top-level module '{top_mod.name}' has no primary input ports.", hier_path=top_mod.name)
        if not out_ports:
            _emit("FG2", Severity.WARNING, f"Top-level module '{top_mod.name}' has no primary output ports.", hier_path=top_mod.name)
        lower_ports = [pn.lower() for pn in top_mod.ports]
        if len(set(lower_ports)) != len(lower_ports):
            _emit("FG9", Severity.ERROR, f"Duplicate top-level port names after case normalization in '{top_mod.name}'.", hier_path=top_mod.name)

        # Create PI / PO gates for top_module ports
        top_scope = top_mod.name
        for port in top_mod.ports.values():
            bits = list(range(min(port.bit_range.msb, port.bit_range.lsb), max(port.bit_range.msb, port.bit_range.lsb) + 1)) if port.bit_range else [None]
            for b in bits:
                pname_b = f"{port.name}[{b}]" if b is not None else port.name
                sig = _scope_sig(top_scope, port.name, b)
                if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
                    gid = fm.add_gate(GateType.PI, pname_b, hier_instance=pname_b, hier_pin=pname_b)
                    sig_drivers.setdefault(sig, []).append((gid, GateType.PI))
                if port.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
                    po_gid = fm.add_gate(GateType.PO, f"PO_{pname_b}", hier_instance=pname_b, hier_pin=pname_b)
                    po_sig_links.append((po_gid, sig))

        # Helper: lower or build primitive subgraph for a leaf cell instance
        def _instantiate_leaf(
            scope: str,
            mod: ModuleDef,
            inst: Instance,
            hier_path: str,
        ) -> None:
            if hier_path in seen_hier_insts:
                _emit("FP13", Severity.ERROR, f"Duplicate primitive instance path '{hier_path}'.", hier_path=hier_path)
            seen_hier_insts.add(hier_path)

            cname = inst.cell_or_module
            cell_def: CellDef | None = self.cell_registry.get_cell(cname) if self.cell_registry else None
            builtin_gt = _BUILTIN_PRIMITIVE_CELLS.get(cname.upper())

            # FN1: unknown cell / unresolved module
            if cell_def is None and builtin_gt is None:
                _emit("FN1", Severity.ERROR, f"Unresolved cell/module reference '{cname}'.", hier_path=hier_path, span=inst.span)
                return

            # Validate pin existence (FN3), fanin limit (FP5), & pin direction vs const/PI (FP12)
            known_pin_map: dict[str, PinDirection] = {}
            if cell_def is not None:
                cached_meta = cell_meta_cache.get(cname)
                if cached_meta is None:
                    c_pin_map: dict[str, PinDirection] = {}
                    c_fp_diags: list[tuple[str, Severity, str]] = []
                    for pdef in cell_def.pins.values():
                        c_pin_map[pdef.name] = pdef.direction
                    # FP checks on CellDef metadata
                    udps = cell_def.attributes.get("udps", ())
                    for udp in udps:
                        for row in udp.get("rows", ()):
                            ns = str(row.get("next_state", "x")).lower()
                            if ns not in ("0", "1", "x", "z", "-", "?"):
                                c_fp_diags.append(("FP4", Severity.ERROR, f"Cell '{cname}' UDP contains invalid state symbol '{ns}'."))
                    clk_pins = [p for p in cell_def.pins.values() if p.is_clock or p.name.upper() in ("CK", "CLK", "CP")]
                    out_pins = [p for p in cell_def.pins.values() if p.direction == PinDirection.OUTPUT]
                    if cell_def.role in (CellRole.LOCKUP_LATCH, CellRole.LOCKUP_FLOP):
                        if not clk_pins:
                            c_fp_diags.append(("FP10", Severity.WARNING, f"Lockup cell '{cname}' lacks explicit clock edge/pin."))
                    elif cell_def.role == CellRole.ICG:
                        if not (clk_pins and any(p.is_scan_enable or p.name.upper() in ("TE", "EN", "E") for p in cell_def.pins.values())):
                            c_fp_diags.append(("FP9", Severity.ERROR, f"ICG cell '{cname}' missing clock or latch enable signature."))
                    elif cell_def.role == CellRole.SDFF:
                        has_si = any(p.is_scan_in or p.name.upper() in ("SI", "SIN", "SD") for p in cell_def.pins.values())
                        has_se = any(p.is_scan_enable or p.name.upper() in ("SE", "SEN", "TE") for p in cell_def.pins.values())
                        if not (has_si and has_se):
                            c_fp_diags.append(("FP3", Severity.ERROR, f"Scan cell '{cname}' missing scan_in or scan_enable definition."))
                    elif cell_def.role == CellRole.DFF:
                        if not clk_pins:
                            c_fp_diags.append(("FP2", Severity.ERROR, f"Sequential cell '{cname}' lacks valid clock pin definition."))
                    elif cell_def.role == CellRole.DLAT:
                        if not any(p.is_clock or p.name.upper() in ("G", "EN", "GATE", "CLK") for p in cell_def.pins.values()):
                            c_fp_diags.append(("FP7", Severity.ERROR, f"Latch cell '{cname}' missing gate enable pin/polarity."))
                    elif cell_def.role in (CellRole.TIE0, CellRole.TIE1):
                        for p in out_pins:
                            if p.function and p.function.strip() not in ("0", "1", "1'b0", "1'b1"):
                                c_fp_diags.append(("FP8", Severity.ERROR, f"Tie cell '{cname}' output '{p.name}' function '{p.function}' not constant 0/1."))
                    elif cell_def.role == CellRole.TRISTATE:
                        if not any(p.three_state or p.name.upper() in ("OE", "EN", "E") for p in cell_def.pins.values()):
                            c_fp_diags.append(("FP6", Severity.ERROR, f"Tri-state cell '{cname}' missing enable pin mapping."))
                    cached_meta = (c_pin_map, c_fp_diags)
                    cell_meta_cache[cname] = cached_meta
                known_pin_map, cached_fp_diags = cached_meta
                for fp_rule, fp_sev, fp_msg in cached_fp_diags:
                    _emit(fp_rule, fp_sev, fp_msg, hier_path=hier_path)

            in_pin_sigs: dict[str, str] = {}
            out_pin_sigs: dict[str, str] = {}
            for pname, refs in inst.connections.items():
                if known_pin_map and pname not in known_pin_map:
                    _emit("FN3", Severity.ERROR, f"Cell '{cname}' connection targets nonexistent pin '{pname}'.", hier_path=f"{hier_path}/{pname}")
                    continue
                sig_list = [_resolve_bitref(scope, mod, r, f"{hier_path}/{pname}") for r in refs]
                if not sig_list:
                    continue
                if len(sig_list) > opts.max_fanin_decomposition:
                    _emit("FP5", Severity.WARNING, f"Pin '{hier_path}/{pname}' fanin count {len(sig_list)} exceeds threshold.", hier_path=hier_path)

                pdir = known_pin_map.get(pname)
                if pdir is None:
                    # Infer direction for builtin primitive cell pins
                    if pname.upper() in ("Y", "Z", "Q", "QN", "ZN", "DOUT", "OUT"):
                        pdir = PinDirection.OUTPUT
                    else:
                        pdir = PinDirection.INPUT

                if pdir == PinDirection.OUTPUT or (
                    pdir == PinDirection.INOUT
                    and cell_def is not None
                    and pname in cell_def.pins
                    and (
                        cell_def.pins[pname].three_state
                        or cell_def.pins[pname].function
                        or cell_def.role == CellRole.TRISTATE
                    )
                ):
                    if any(r.is_constant for r in refs):
                        _emit("FP12", Severity.ERROR, f"Output pin '{hier_path}/{pname}' cannot be tied to a constant.", hier_path=f"{hier_path}/{pname}")
                    out_pin_sigs[pname] = sig_list[0]
                else:
                    in_pin_sigs[pname] = sig_list[0]

            # Check FP2/FP3/FP6 on builtin primitives too when no CellDef loaded
            if cell_def is None and builtin_gt == GateType.DFF:
                if not any(k.upper() in ("CK", "CLK", "CP") for k in in_pin_sigs):
                    _emit("FP2", Severity.ERROR, f"Sequential instance '{hier_path}' lacks clock connection.", hier_path=hier_path)
                if "SDFF" in cname.upper() and not (
                    any(k.upper() in ("SI", "SIN") for k in in_pin_sigs) and any(k.upper() in ("SE", "SEN") for k in in_pin_sigs)
                ):
                    _emit("FP3", Severity.ERROR, f"Scan cell '{hier_path}' missing SI or SE connection.", hier_path=hier_path)

            # Determine input/output decomposition strategy
            if opts.gate_level == "primitive" and cell_def is not None and cell_def.role != CellRole.RAM:
                sg = lower_cache.get(cname)
                if sg is None:
                    try:
                        sg = lower_cell(cell_def)
                        lower_cache[cname] = sg
                    except Exception as exc:
                        _emit("FP1", Severity.ERROR, f"Failed lowering cell '{cname}': {exc}", hier_path=hier_path)
                        sg = None
                if sg is not None and sg.output_nodes:
                    # Instantiate CellSubGraph nodes with proxy zeroed fanins then record pending sig links
                    placeholder_in: dict[str, int] = {}
                    in_node_id_to_sig: dict[int, str] = {}
                    for ipin, nid in sg.input_nodes.items():
                        if ipin in sg.output_nodes and ipin in out_pin_sigs:
                            continue
                        proxy_gid = fm.add_gate(GateType.BUF, f"{hier_path}/__in_{ipin}", hier_instance=hier_path, hier_pin=f"{hier_path}/{ipin}", cell_name=cname)
                        placeholder_in[ipin] = proxy_gid
                        in_node_id_to_sig[proxy_gid] = in_pin_sigs.get(ipin, "__CONST_X")
                        if ipin not in in_pin_sigs:
                            _emit("FN5", Severity.WARNING, f"Dangling input pin '{ipin}' on leaf cell '{hier_path}'.", hier_path=f"{hier_path}/{ipin}")
                        pending_fanins[proxy_gid] = [in_node_id_to_sig[proxy_gid]]
                        fm.hier_to_gate_id[f"{hier_path}/{ipin}"] = proxy_gid

                    out_map = sg.instantiate_into(fm, hier_path, placeholder_in)
                    for opin, sg_gid in out_map.items():
                        fm.hier_to_gate_id[f"{hier_path}/{opin}"] = sg_gid
                        if opin in out_pin_sigs:
                            sig_drivers.setdefault(out_pin_sigs[opin], []).append((sg_gid, fm.gates[sg_gid].gate_type))
                    # Record hier_instance map pointing to primary output / first non-proxy gate
                    primary_gid = next(iter(out_map.values()))
                    fm.hier_to_gate_id[hier_path] = primary_gid
                    return
                elif sg is None and builtin_gt is None:
                    return

            # Design gate-level OR direct builtin primitive mapping
            gt = builtin_gt
            if gt is None and cell_def is not None:
                gt = {
                    CellRole.DFF: GateType.DFF,
                    CellRole.SDFF: GateType.DFF,
                    CellRole.DLAT: GateType.DLAT,
                    CellRole.LOCKUP_LATCH: GateType.DLAT,
                    CellRole.LOCKUP_FLOP: GateType.DFF,
                    CellRole.TRISTATE: GateType.TSD,
                    CellRole.TIE0: GateType.TIE0,
                    CellRole.TIE1: GateType.TIE1,
                    CellRole.RAM: GateType.RAM,
                    CellRole.INV: GateType.INV,
                    CellRole.BUF: GateType.BUF,
                    CellRole.MUX: GateType.MUX,
                }.get(cell_def.role, GateType.BUF)
            gt = gt or GateType.BUF

            # Ordered input signals (clock first for DFF/DLAT consistency)
            ordered_in_sigs: list[str] = []
            if gt in (GateType.DFF, GateType.DLAT):
                for ck_k in ("CK", "CLK", "CP", "G", "EN", "D", "SI", "SE"):
                    for pname, sig in in_pin_sigs.items():
                        if pname.upper() == ck_k and sig not in ordered_in_sigs:
                            ordered_in_sigs.append(sig)
                for pname, sig in in_pin_sigs.items():
                    if sig not in ordered_in_sigs:
                        ordered_in_sigs.append(sig)
            else:
                ordered_in_sigs = [in_pin_sigs[k] for k in sorted(in_pin_sigs.keys())]

            primary_opin = next(iter(out_pin_sigs.keys()), "Q" if gt in (GateType.DFF, GateType.DLAT) else "Y")
            gid = fm.add_gate(
                gt,
                hier_path,
                hier_instance=hier_path,
                hier_pin=f"{hier_path}/{primary_opin}",
                cell_name=cname,
            )
            pending_fanins[gid] = ordered_in_sigs
            fm.hier_to_gate_id[hier_path] = gid
            for pname in in_pin_sigs:
                fm.hier_to_gate_id.setdefault(f"{hier_path}/{pname}", gid)
            for opin, osig in out_pin_sigs.items():
                fm.hier_to_gate_id[f"{hier_path}/{opin}"] = gid
                sig_drivers.setdefault(osig, []).append((gid, gt))

        # Recursive hierarchy unrolling (Pass A)
        def _walk_module(
            mod: ModuleDef,
            scope: str,
            prefix: str,
            active_stack: list[str],
        ) -> None:
            if opts.context_no_rtl and mod.abstraction == DesignAbstraction.RTL:
                _emit("FG8", Severity.ERROR, f"Module '{mod.name}' has RTL abstraction inside -no_rtl context.", hier_path=prefix or mod.name, span=mod.span)
            if mod.rtl_summary and mod.rtl_summary.get("has_behavioral"):
                _emit("FP14", Severity.ERROR, f"Behavioral construct inside gate-level module '{mod.name}'.", hier_path=prefix or mod.name, span=mod.span)
            if mod.is_blackbox or mod.name in bb_set:
                if not mod.ports:
                    _emit("FN8", Severity.ERROR, f"Blackbox module '{mod.name}' has zero ports.", hier_path=prefix or mod.name)
                return
            if not mod.instances and not mod.ports:
                _emit("FG4", Severity.WARNING, f"Empty module definition '{mod.name}'.", hier_path=prefix or mod.name)
                return

            for inst in mod.instances.values():
                hp = f"{prefix}/{inst.name}" if prefix else inst.name
                if not inst.is_leaf_cell:
                    sub = design.modules.get(inst.cell_or_module)
                    if sub is None:
                        _emit("FN1", Severity.ERROR, f"Unresolved module '{inst.cell_or_module}' referenced by '{hp}'.", hier_path=hp, span=inst.span)
                        continue
                    if sub.name in active_stack:
                        _emit("FN6", Severity.ERROR, f"Recursive module instantiation cycle: {' -> '.join([*active_stack, sub.name])}.", hier_path=hp, span=inst.span)
                        continue
                    # FN7 basic parameter sanity check
                    for pk, pv in inst.parameter_overrides.items():
                        if pk in sub.parameters:
                            pdef = sub.parameters[pk]
                            if pdef.width is not None and isinstance(pv, str) and not pv.isdigit() and len(pv) > int(pdef.width) * 4:
                                _emit("FN7", Severity.WARNING, f"Parameter override '{pk}={pv}' incompatible with parameter width.", hier_path=hp)

                    child_scope = hp
                    # Stitch port connections between parent scope & child_scope
                    for cname, refs in inst.connections.items():
                        cport = sub.ports.get(cname)
                        if cport is None:
                            _emit("FN3", Severity.ERROR, f"Instance '{hp}' connects nonexistent port '{cname}' on '{sub.name}'.", hier_path=f"{hp}/{cname}")
                            continue
                        if len(refs) != cport.width and len(refs) != 1 and cport.width > 1:
                            _emit("FN2", Severity.ERROR, f"Port width mismatch on '{hp}/{cname}': expected {cport.width}, got {len(refs)}.", hier_path=f"{hp}/{cname}")
                        if cport.bit_range:
                            bits = list(range(min(cport.bit_range.msb, cport.bit_range.lsb), max(cport.bit_range.msb, cport.bit_range.lsb) + 1))
                        else:
                            bits = [None]
                        for idx, b in enumerate(bits):
                            ref = refs[idx] if idx < len(refs) else refs[0]
                            psig = _resolve_bitref(scope, mod, ref, f"{hp}/{cname}")
                            csig = _scope_sig(child_scope, cname, b)
                            _sig_union(psig, csig)
                            # FN10 check for direct constant tying onto child INOUT port
                            if cport.direction == PinDirection.INOUT and ref.is_constant:
                                _emit("FN10", Severity.ERROR, f"Inout port '{hp}/{cname}' tied directly to constant.", hier_path=f"{hp}/{cname}")

                    active_stack.append(sub.name)
                    _walk_module(sub, child_scope, hp, active_stack)
                    active_stack.pop()
                else:
                    _instantiate_leaf(scope, mod, inst, hp)

        _walk_module(top_mod, top_scope, "", [top_mod.name])

        # Pass B: Canonicalize all drivers across union-find groups, synthesize BUS for TSD, flag FN4
        canon_drivers: dict[str, list[tuple[int, GateType]]] = {}
        for raw_sig, dlist in sig_drivers.items():
            root = _sig_find(raw_sig)
            canon_drivers.setdefault(root, []).extend(dlist)

        resolved_sig_to_gid: dict[str, int] = {
            "__CONST_0": tie0_gid,
            "__CONST_1": tie1_gid,
            "__CONST_X": tiex_gid,
            "__CONST_Z": tiex_gid,
        }
        for root, dlist in canon_drivers.items():
            if root in resolved_sig_to_gid:
                continue
            unique_d: list[tuple[int, GateType]] = []
            seen_gids: set[int] = set()
            for gid, gt in dlist:
                if gid not in seen_gids:
                    seen_gids.add(gid)
                    unique_d.append((gid, gt))
            if len(unique_d) == 1:
                resolved_sig_to_gid[root] = unique_d[0][0]
            elif len(unique_d) > 1:
                tsd_or_bus = [g for g, gt in unique_d if gt in (GateType.TSD, GateType.BUS)]
                is_inout_net = any(
                    gt == GateType.PI and fm.gates[g].name.split("[", 1)[0] in top_mod.ports
                    and top_mod.ports[fm.gates[g].name.split("[", 1)[0]].direction == PinDirection.INOUT
                    for g, gt in unique_d
                )
                if all(gt in (GateType.TSD, GateType.BUS) for _, gt in unique_d):
                    bus_gid = fm.add_gate(
                        GateType.BUS,
                        f"__bus_{root}",
                        fanins=tuple(g for g, _ in unique_d),
                    )
                    resolved_sig_to_gid[root] = bus_gid
                elif is_inout_net and tsd_or_bus and all(gt in (GateType.TSD, GateType.BUS, GateType.PI) for _, gt in unique_d):
                    if len(tsd_or_bus) == 1:
                        resolved_sig_to_gid[root] = tsd_or_bus[0]
                    else:
                        bus_gid = fm.add_gate(
                            GateType.BUS,
                            f"__bus_{root}",
                            fanins=tuple(tsd_or_bus),
                        )
                        resolved_sig_to_gid[root] = bus_gid
                else:
                    _emit(
                        "FN4",
                        Severity.ERROR,
                        f"Multiply-driven non-bus net '{root}' with {len(unique_d)} drivers.",
                        hier_path=root,
                    )
                    resolved_sig_to_gid[root] = unique_d[0][0]

        # Wire all pending gate fanins & detect dangling input nets (FN5)
        for gid, sig_refs in pending_fanins.items():
            wired: list[int] = []
            for item in sig_refs:
                if isinstance(item, int):
                    wired.append(item)
                else:
                    root = _sig_find(item)
                    if root in resolved_sig_to_gid:
                        wired.append(resolved_sig_to_gid[root])
                    else:
                        if not opts.allow_dangling_inputs or not root.startswith("__"):
                            _emit("FN5", Severity.WARNING, f"Undriven signal '{root}' feeding gate '{fm.gates[gid].name}'.", hier_path=fm.gates[gid].hier_instance)
                        wired.append(tiex_gid)
            fm.gates[gid].fanins = tuple(wired)

        # Wire primary outputs & check floating PO (FG7) / constant-only POs (FG6)
        const_gids = {tie0_gid, tie1_gid, tiex_gid}
        po_const_count = 0
        for po_gid, sig in po_sig_links:
            root = _sig_find(sig)
            if root in resolved_sig_to_gid:
                drv = resolved_sig_to_gid[root]
                fm.gates[po_gid].fanins = (drv,)
                if drv in const_gids:
                    po_const_count += 1
            else:
                _emit("FG7", Severity.WARNING, f"Unconnected primary output '{fm.gates[po_gid].hier_pin}' left floating.", hier_path=fm.gates[po_gid].hier_pin)
                fm.gates[po_gid].fanins = (tiex_gid,)
                po_const_count += 1

        if po_sig_links and po_const_count == len(po_sig_links) and fm.gate_count > len(po_sig_links) + 3:
            _emit("FG6", Severity.WARNING, f"Constant-only primary outputs detected in '{top_mod.name}'.", hier_path=top_mod.name)

        # Global checks: FG1 (no sequential), FG5 (gate count threshold)
        if (len(fm.dff_ids) + len(fm.dlat_ids) + len(fm.ram_ids)) == 0:
            _emit("FG1", Severity.WARNING, f"Top-level design '{top_mod.name}' has zero sequential elements.", hier_path=top_mod.name)
        if fm.gate_count > opts.max_gate_warning_threshold:
            _emit("FG5", Severity.WARNING, f"Flat model gate count ({fm.gate_count}) exceeds threshold {opts.max_gate_warning_threshold}.", hier_path=top_mod.name)

        fm.rebuild_fanouts()
        try:
            fm.compute_topo_order()
        except FlatteningError:
            # Structural cycles are preserved for Phase 43 report_loops without aborting flattening
            pass

        gate_to_hier: dict[int, tuple[str | None, str | None]] = {}
        type_counts: dict[str, int] = {}
        for g in fm.gates:
            if g.hier_instance or g.hier_pin:
                gate_to_hier[g.gate_id] = (g.hier_instance, g.hier_pin)
            tkey = g.gate_type.value
            type_counts[tkey] = type_counts.get(tkey, 0) + 1

        result = FlatteningResult(
            flat_model=fm,
            diagnostics=diags,
            gate_to_hier_path=gate_to_hier,
            pin_to_gate_id=dict(fm.hier_to_gate_id),
            gate_type_counts=type_counts,
        )

        if result.error_count > 0 and not opts.ignore_errors:
            err_lines = [d.format_tessent() for d in diags if d.severity == Severity.ERROR]
            raise FlatteningError(
                f"Design flattening failed with {result.error_count} error(s):\n" + "\n".join(err_lines),
                code="FLAT-001",
            )
        return result


def create_flat_model(
    design: DesignIR,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    options: FlatteningOptions | None = None,
) -> FlatteningResult:
    """Convenience entry point to flatten ``design`` into a :class:`FlatteningResult`."""
    return DesignFlattener(cell_registry=cell_registry, options=options).flatten(design)


__all__ = [
    "DesignFlattener",
    "FlatteningDiagnostic",
    "FlatteningOptions",
    "FlatteningResult",
    "create_flat_model",
]
