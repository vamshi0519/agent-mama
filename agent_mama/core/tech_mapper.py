"""Native Technology Mapper & Structural Netlist Optimizer (Stage C, Phase 20).

Layer 1 module: maps generic RTL-cell netlists (``AND2``, ``OR2``, ``INV``,
``BUF``, ``MUX2``, ``PosedgeDff*``, ``NegedgeDff*``, ``DLAT``, etc.) and
structural built-in gates onto the user's loaded ``.tcelllib``/``.lib``
standard-cell library without hardcoded vendor or cell names. Performs
constant propagation, buffer/inverter peephole cleanup, multi-input gate
decomposition, universal-gate fallbacks, dead-logic elimination, and strict
``dont_touch`` / ``tessent_persistent_cell_`` anchor preservation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import itertools
from typing import Any, Mapping, Sequence

from agent_mama.core.cell_lowering import CellSubGraph, _eval_gate_4val, lower_cell
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    CellDef,
    CellRole,
    DesignAbstraction,
    DesignIR,
    GateType,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
)
from agent_mama.errors import LibraryError, SourceSpan, SynthesisError


def is_persistent_anchor(inst: Instance) -> bool:
    """Return True if ``inst`` is protected from optimization and remapping."""
    if inst.dont_touch or bool(inst.attributes.get("dont_touch", False)):
        return True
    if inst.name.startswith("tessent_persistent_cell_"):
        return True
    if inst.cell_or_module.startswith("tessent_persistent_cell_"):
        return True
    if not inst.is_leaf_cell:
        return True
    return False


# =============================================================================
# Options, Profiles & Result Structures
# =============================================================================


@dataclass(frozen=True, slots=True)
class TechMapOptions:
    """Configuration knobs for optimization and technology mapping."""

    optimize_constants: bool = True
    eliminate_buffers: bool = True
    eliminate_dead_logic: bool = True
    respect_dont_use: bool = True
    preserve_primary_output_drivers: bool = True


@dataclass(frozen=True, slots=True)
class CombCellSpec:
    """Normalized combinational standard-cell mapping target."""

    cell: CellDef
    role: CellRole
    input_pins: tuple[str, ...]
    output_pin: str
    # For MUX2 cells: explicit ordered pins (S, D0, D1) derived by truth-table signature
    mux_pins: tuple[str, str, str] | None = None


@dataclass(frozen=True, slots=True)
class SeqCellSpec:
    """Normalized sequential DFF / DLAT standard-cell mapping target."""

    cell: CellDef
    is_latch: bool
    clock_pin: str
    clock_edge: str  # "posedge" | "negedge"
    data_pin: str
    output_pin: str
    reset_pin: str | None = None
    reset_active_low: bool = True
    set_pin: str | None = None
    set_active_low: bool = True
    enable_active_low: bool = False  # For DLAT clock/gate polarity


@dataclass(slots=True)
class TechMapResult:
    """Mapping and optimization metrics for a single module."""

    module_def: ModuleDef
    mapped_gate_count: int
    mapped_flop_count: int
    mapped_latch_count: int
    total_area: float
    removed_constants_or_dead: int
    preserved_anchors: tuple[str, ...]
    diagnostics: list[str] = field(default_factory=list)


# =============================================================================
# Dynamic Library Capability Profiler
# =============================================================================


class LibraryCellProfile:
    """Indexes lowest-area standard cells dynamically from ``CellLibraryRegistry``."""

    def __init__(
        self,
        registry: CellLibraryRegistry,
        *,
        respect_dont_use: bool = True,
    ) -> None:
        self.registry = registry
        self.respect_dont_use = respect_dont_use
        # role -> sorted list of CombCellSpec (by area, arity, name)
        self.comb_by_role: dict[CellRole, list[CombCellSpec]] = {}
        # (role, arity) -> sorted list of CombCellSpec
        self.comb_by_arity: dict[tuple[CellRole, int], list[CombCellSpec]] = {}
        self.dff_specs: list[SeqCellSpec] = []
        self.dlat_specs: list[SeqCellSpec] = []
        self._build_profile()

    def _is_usable(self, cell: CellDef) -> bool:
        if self.respect_dont_use and cell.dont_use:
            return False
        if cell.is_scan:
            return False
        return True

    def _identify_mux2_pins(self, cell: CellDef, in_pins: list[str]) -> tuple[str, str, str] | None:
        if len(in_pins) != 3:
            return None
        try:
            sg = lower_cell(cell)
        except LibraryError:
            return None
        if not sg.output_nodes:
            return None
        out_pin = next(iter(sg.output_nodes))
        # Try all 6 permutations (s, d0, d1) against canonical MUX2(s, d0, d1) = d1 if s else d0
        for perm in itertools.permutations(in_pins, 3):
            s_p, d0_p, d1_p = perm
            ok = True
            for s_v in ("0", "1"):
                for d0_v in ("0", "1"):
                    for d1_v in ("0", "1"):
                        res = sg.evaluate_combinational({s_p: s_v, d0_p: d0_v, d1_p: d1_v})[out_pin]
                        expected = d1_v if s_v == "1" else d0_v
                        if res != expected:
                            ok = False
                            break
                    if not ok:
                        break
                if not ok:
                    break
            if ok:
                return perm
        return None

    def _build_profile(self) -> None:
        cells = sorted(
            (c for c in self.registry.list_cells() if self._is_usable(c)),
            key=lambda c: (c.area, len(c.pins), c.name),
        )
        comb_roles = {
            CellRole.BUF,
            CellRole.INV,
            CellRole.AND,
            CellRole.OR,
            CellRole.NAND,
            CellRole.NOR,
            CellRole.XOR,
            CellRole.XNOR,
            CellRole.MUX,
            CellRole.TIE0,
            CellRole.TIE1,
        }
        for cell in cells:
            in_pins = [
                p.name
                for p in cell.pins.values()
                if p.direction in (PinDirection.INPUT, PinDirection.INOUT)
            ]
            out_pins = [
                p.name
                for p in cell.pins.values()
                if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)
            ]
            if not out_pins:
                continue

            if cell.role in comb_roles:
                mux_pins = None
                if cell.role == CellRole.MUX:
                    mux_pins = self._identify_mux2_pins(cell, in_pins)
                    if mux_pins is None and len(in_pins) != 3:
                        continue
                spec = CombCellSpec(
                    cell=cell,
                    role=cell.role,
                    input_pins=tuple(in_pins),
                    output_pin=out_pins[0],
                    mux_pins=mux_pins,
                )
                self.comb_by_role.setdefault(cell.role, []).append(spec)
                self.comb_by_arity.setdefault((cell.role, len(in_pins)), []).append(spec)
                continue

            if cell.role == CellRole.DFF:
                seq_spec = self._profile_seq_cell(cell, is_latch=False)
                if seq_spec is not None:
                    self.dff_specs.append(seq_spec)
            elif cell.role in (CellRole.DLAT, CellRole.LOCKUP_LATCH):
                seq_spec = self._profile_seq_cell(cell, is_latch=True)
                if seq_spec is not None:
                    self.dlat_specs.append(seq_spec)

    def _profile_seq_cell(self, cell: CellDef, *, is_latch: bool) -> SeqCellSpec | None:
        in_pins = {
            p.name: p
            for p in cell.pins.values()
            if p.direction in (PinDirection.INPUT, PinDirection.INOUT)
        }
        out_pins = [
            p.name
            for p in cell.pins.values()
            if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT)
        ]
        if not in_pins or not out_pins:
            return None

        # Prefer non-inverted Q output pin if present
        q_pin = out_pins[0]
        for op in out_pins:
            pdef = cell.pins[op]
            fn = (pdef.function or "").strip()
            if fn in ("IQ", "Q") or op.upper() == "Q":
                q_pin = op
                break

        clk_pin: str | None = None
        clk_edge = "posedge"
        rst_pin: str | None = None
        rst_low = True
        set_pin: str | None = None
        set_low = True
        d_pin: str | None = None
        en_low = False

        # First inspect PinDef attributes and flags
        for pname, p in in_pins.items():
            attr = p.attr_dict()
            if p.is_clock:
                clk_pin = pname
                clk_meta = str(attr.get("clock", "")).lower()
                if "fall" in clk_meta or "neg" in clk_meta or any(
                    "falling" in (arc.timing_type or "").lower() for arc in p.timing_arcs
                ):
                    clk_edge = "negedge"
            elif p.is_async_reset:
                rst_pin = pname
                rmeta = str(attr.get("reset", "")).lower()
                rst_low = "high" not in rmeta
            elif p.is_async_set:
                set_pin = pname
                smeta = str(attr.get("set", "")).lower()
                set_low = "high" not in smeta

        # Refine via lower_cell primitive fanins (D, CK, SET, RST) and polarity
        try:
            sg = lower_cell(cell)
            seq_node = next(
                (n for n in sg.nodes if n.gate_type in (GateType.DFF, GateType.DLAT)),
                None,
            )
            if seq_node is not None:
                if seq_node.clock_polarity < 0:
                    clk_edge = "negedge"

                def unwrap_pi(nid: int) -> tuple[str | None, bool]:
                    cur = sg.nodes[nid]
                    inv = False
                    if cur.gate_type == GateType.INV and cur.fanins:
                        inv = True
                        cur = sg.nodes[cur.fanins[0]]
                    if cur.gate_type == GateType.PI:
                        for pname_pi, pi_id in sg.input_nodes.items():
                            if pi_id == cur.node_id:
                                return pname_pi, inv
                    return None, inv

                if len(seq_node.fanins) >= 2:
                    dp, _ = unwrap_pi(seq_node.fanins[0])
                    if dp:
                        d_pin = dp
                    cp, c_inv = unwrap_pi(seq_node.fanins[1])
                    if cp:
                        clk_pin = cp
                        if is_latch:
                            en_low = c_inv
                        elif c_inv:
                            clk_edge = "negedge"
                if len(seq_node.fanins) >= 4:
                    sp, s_inv = unwrap_pi(seq_node.fanins[2])
                    if sp:
                        set_pin = sp
                        set_low = s_inv
                    rp, r_inv = unwrap_pi(seq_node.fanins[3])
                    if rp:
                        rst_pin = rp
                        rst_low = r_inv
        except LibraryError:
            pass

        # Fallback heuristics for clock/data pin if PinDef metadata minimal
        reserved = {p for p in (clk_pin, rst_pin, set_pin) if p is not None}
        remaining = [p for p in in_pins if p not in reserved]
        if clk_pin is None and len(remaining) >= 2:
            # Prefer common gate/enable/clock pin names before arbitrary ordering
            for cand in remaining:
                if cand.upper() in ("CK", "CLK", "CP", "CKN", "G", "EN", "GN"):
                    clk_pin = cand
                    break
            if clk_pin is None:
                clk_pin = remaining[-1]
            reserved.add(clk_pin)
            remaining = [p for p in in_pins if p not in reserved]
        if d_pin is None and remaining:
            d_pin = remaining[0]
        if clk_pin is None or d_pin is None:
            return None

        return SeqCellSpec(
            cell=cell,
            is_latch=is_latch,
            clock_pin=clk_pin,
            clock_edge=clk_edge,
            data_pin=d_pin,
            output_pin=q_pin,
            reset_pin=rst_pin,
            reset_active_low=rst_low,
            set_pin=set_pin,
            set_active_low=set_low,
            enable_active_low=en_low,
        )

    def get_comb(self, role: CellRole, arity: int | None = None) -> CombCellSpec | None:
        if arity is not None:
            specs = self.comb_by_arity.get((role, arity))
            if specs:
                return specs[0]
            return None
        specs = self.comb_by_role.get(role)
        return specs[0] if specs else None

    def available_arities(self, role: CellRole) -> list[int]:
        """Return sorted available input arities ``>= 2`` for ``role``."""
        arities = [
            ar
            for (r, ar), specs in self.comb_by_arity.items()
            if r == role and ar >= 2 and specs
        ]
        return sorted(arities, reverse=True)

    def select_dff(
        self,
        *,
        clock_edge: str,
        need_reset: bool,
        need_set: bool,
    ) -> SeqCellSpec | None:
        """Select lowest-cost compatible DFF cell (preferring exact pin match, allowing polarity adaptation)."""
        exact: list[tuple[int, float, str, SeqCellSpec]] = []
        adaptable: list[tuple[int, float, str, SeqCellSpec]] = []

        for spec in self.dff_specs:
            has_r = spec.reset_pin is not None
            has_s = spec.set_pin is not None
            # Never pick a cell lacking a requested async control
            if (need_reset and not has_r) or (need_set and not has_s):
                continue
            # Prefer matching exact reset/set presence, edge, and active-low polarity
            extra_pins = (1 if (has_r and not need_reset) else 0) + (
                1 if (has_s and not need_set) else 0
            )
            edge_mismatch = 0 if spec.clock_edge == clock_edge else 1
            pol_mismatch = (
                (1 if (need_reset and not spec.reset_active_low) else 0)
                + (1 if (need_set and not spec.set_active_low) else 0)
            )
            score = extra_pins * 10 + edge_mismatch * 5 + pol_mismatch * 2
            entry = (score, spec.cell.area, spec.cell.name, spec)
            if score == 0:
                exact.append(entry)
            else:
                adaptable.append(entry)

        if exact:
            exact.sort()
            return exact[0][3]
        if adaptable:
            adaptable.sort()
            return adaptable[0][3]
        return None


# =============================================================================
# Structural Netlist Optimizer (Constant Prop, BUF/INV Cleanup & Dead Logic)
# =============================================================================

_GENERIC_NAME_TO_ROLE: dict[str, tuple[GateType, bool]] = {
    "TIE0": (GateType.TIE0, False),
    "TIE1": (GateType.TIE1, False),
    "TIEX": (GateType.TIEX, False),
    "BUF": (GateType.BUF, False),
    "INV": (GateType.INV, False),
    "NOT": (GateType.INV, False),
    "AND": (GateType.AND, False),
    "AND2": (GateType.AND, False),
    "NAND": (GateType.NAND, False),
    "NAND2": (GateType.NAND, False),
    "OR": (GateType.OR, False),
    "OR2": (GateType.OR, False),
    "NOR": (GateType.NOR, False),
    "NOR2": (GateType.NOR, False),
    "XOR": (GateType.XOR, False),
    "XOR2": (GateType.XOR, False),
    "XNOR": (GateType.XNOR, False),
    "XNOR2": (GateType.XNOR, False),
    "MUX2": (GateType.MUX, False),
}


def _evaluate_leaf_const_and_pass(
    inst: Instance,
    const_map: Mapping[str, str],
) -> tuple[str | None, BitRef | None]:
    """Check if generic leaf gate folds to a constant bit or pass-through signal."""
    cu = inst.cell_or_module.upper()
    entry = _GENERIC_NAME_TO_ROLE.get(cu)
    if entry is None:
        return None, None
    gtype, _ = entry

    def ref_val(br: BitRef) -> str | None:
        if br.is_constant:
            return (br.const_val or "X").upper()
        return const_map.get(br.full_name)

    def first_pin(pin_names: Sequence[str]) -> BitRef | None:
        for pn in pin_names:
            refs = inst.connections.get(pn)
            if refs:
                return refs[0]
        return None

    if gtype == GateType.TIE0:
        return "0", None
    if gtype == GateType.TIE1:
        return "1", None
    if gtype == GateType.TIEX:
        return "X", None
    if gtype == GateType.BUF:
        a = first_pin(("A", "A1", "I"))
        if a is None:
            return None, None
        av = ref_val(a)
        if av in ("0", "1"):
            return av, None
        return None, a
    if gtype == GateType.INV:
        a = first_pin(("A", "A1", "I"))
        if a is None:
            return None, None
        av = ref_val(a)
        if av in ("0", "1"):
            return ("1" if av == "0" else "0"), None
        return None, None
    if gtype == GateType.MUX:
        s = first_pin(("S",))
        d0 = first_pin(("D0", "A"))
        d1 = first_pin(("D1", "B"))
        if not (s and d0 and d1):
            return None, None
        sv, d0v, d1v = ref_val(s), ref_val(d0), ref_val(d1)
        if sv == "0":
            return (d0v, None) if d0v in ("0", "1") else (None, d0)
        if sv == "1":
            return (d1v, None) if d1v in ("0", "1") else (None, d1)
        if d0 == d1:
            return (d0v, None) if d0v in ("0", "1") else (None, d0)
        if d0v is not None and d0v == d1v and d0v in ("0", "1"):
            return d0v, None
        return None, None

    # N-input logic gates (AND/NAND/OR/NOR/XOR/XNOR)
    in_refs = [
        refs[0]
        for pn, refs in inst.connections.items()
        if pn != "Y" and refs
    ]
    if not in_refs:
        return None, None
    vals = [ref_val(r) for r in in_refs]

    if gtype in (GateType.AND, GateType.NAND):
        if "0" in vals:
            return ("0" if gtype == GateType.AND else "1"), None
        non_ones = [r for r, v in zip(in_refs, vals) if v != "1"]
        if not non_ones:
            return ("1" if gtype == GateType.AND else "0"), None
        if len(non_ones) == 1 and gtype == GateType.AND:
            return None, non_ones[0]
    elif gtype in (GateType.OR, GateType.NOR):
        if "1" in vals:
            return ("1" if gtype == GateType.OR else "0"), None
        non_zeros = [r for r, v in zip(in_refs, vals) if v != "0"]
        if not non_zeros:
            return ("0" if gtype == GateType.OR else "1"), None
        if len(non_zeros) == 1 and gtype == GateType.OR:
            return None, non_zeros[0]
    elif gtype in (GateType.XOR, GateType.XNOR) and all(v in ("0", "1") for v in vals):
        parity = sum(1 for v in vals if v == "1") & 1
        out_b = parity if gtype == GateType.XOR else (1 ^ parity)
        return str(out_b), None
    return None, None


def optimize_structural_module(
    module_def: ModuleDef,
    options: TechMapOptions,
) -> tuple[ModuleDef, int]:
    """Propagate constants, eliminate redundant BUFs/dead logic, and preserve anchors."""
    instances = {
        name: Instance(
            name=inst.name,
            cell_or_module=inst.cell_or_module,
            is_leaf_cell=inst.is_leaf_cell,
            connections=dict(inst.connections),
            parameter_overrides=dict(inst.parameter_overrides),
            dont_touch=inst.dont_touch,
            span=inst.span,
            attributes=dict(inst.attributes),
        )
        for name, inst in module_def.instances.items()
    }
    nets = {
        name: Net(
            name=n.name,
            bit_range=n.bit_range,
            is_supply0=n.is_supply0,
            is_supply1=n.is_supply1,
            is_tri=n.is_tri,
            span=n.span,
            attributes=dict(n.attributes),
        )
        for name, n in module_def.nets.items()
    }

    output_port_bits: set[str] = set()
    for p in module_def.ports.values():
        if p.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
            if p.bit_range is None:
                output_port_bits.add(p.name)
            else:
                for b in p.bit_range.indices:
                    output_port_bits.add(f"{p.name}[{b}]")

    const_map: dict[str, str] = {}
    for n in nets.values():
        if n.is_supply0 or n.is_supply1:
            c = "0" if n.is_supply0 else "1"
            if n.bit_range is None:
                const_map[n.name] = c
            else:
                for b in n.bit_range.indices:
                    const_map[f"{n.name}[{b}]"] = c

    removed = 0

    def rewrite_all_inputs(src_key: str, replacement: BitRef) -> None:
        for inst in instances.values():
            if is_persistent_anchor(inst):
                continue
            new_conns = {}
            changed = False
            for pn, refs in inst.connections.items():
                if pn in ("Y", "Q", "QN"):
                    new_conns[pn] = refs
                    continue
                nrefs = tuple(
                    replacement if (not r.is_constant and r.full_name == src_key) else r
                    for r in refs
                )
                if nrefs != refs:
                    changed = True
                new_conns[pn] = nrefs
            if changed:
                inst.connections = new_conns

    # 1) Constant propagation + pass-through collapsing across non-anchor gates
    if options.optimize_constants:
        changed = True
        while changed:
            changed = False
            for iname in list(instances):
                inst = instances.get(iname)
                if inst is None or is_persistent_anchor(inst):
                    continue
                cu = inst.cell_or_module.upper()
                if cu in ("TIE0", "TIE1") and "Y" in inst.connections:
                    yrefs = inst.connections["Y"]
                    if yrefs and yrefs[0].full_name in output_port_bits:
                        continue
                yrefs = inst.connections.get("Y", ())
                if len(yrefs) != 1 or yrefs[0].is_constant:
                    continue
                yref = yrefs[0]
                ykey = yref.full_name
                cval, pass_ref = _evaluate_leaf_const_and_pass(inst, const_map)
                if cval in ("0", "1"):
                    if const_map.get(ykey) != cval:
                        const_map[ykey] = cval
                        rewrite_all_inputs(ykey, BitRef(const_val=cval))
                        changed = True
                    if ykey in output_port_bits and cu not in ("BUF", "TIE0", "TIE1"):
                        inst.cell_or_module = "BUF"
                        inst.connections = {"A": (BitRef(const_val=cval),), "Y": (yref,)}
                        changed = True
                    elif ykey not in output_port_bits:
                        del instances[iname]
                        removed += 1
                        changed = True
                elif pass_ref is not None and not pass_ref.is_constant:
                    if ykey not in output_port_bits or cu != "BUF":
                        if ykey in output_port_bits:
                            inst.cell_or_module = "BUF"
                            inst.connections = {"A": (pass_ref,), "Y": (yref,)}
                        else:
                            rewrite_all_inputs(ykey, pass_ref)
                            del instances[iname]
                            removed += 1
                        changed = True

    # 2) Redundant BUF & double-INV peephole cleanup
    if options.eliminate_buffers:
        # Internal non-output BUFs
        for iname in list(instances):
            inst = instances.get(iname)
            if inst is None or is_persistent_anchor(inst):
                continue
            if inst.cell_or_module.upper() != "BUF":
                continue
            yrefs = inst.connections.get("Y", ())
            arefs = inst.connections.get("A", ())
            if len(yrefs) == 1 and len(arefs) == 1 and not yrefs[0].is_constant:
                if yrefs[0].full_name not in output_port_bits:
                    rewrite_all_inputs(yrefs[0].full_name, arefs[0])
                    del instances[iname]
                    removed += 1

        # Double INV cancellation on non-anchor internal nets
        net_loads: dict[str, list[str]] = {}
        for iname, inst in instances.items():
            for pn, refs in inst.connections.items():
                if pn in ("Y", "Q", "QN"):
                    continue
                for r in refs:
                    if not r.is_constant:
                        net_loads.setdefault(r.full_name, []).append(iname)

        for iname in list(instances):
            inst = instances.get(iname)
            if inst is None or is_persistent_anchor(inst):
                continue
            if inst.cell_or_module.upper() not in ("INV", "NOT"):
                continue
            a_ref = next(iter(inst.connections.get("A", inst.connections.get("A1", ()))), None)
            y_ref = next(iter(inst.connections.get("Y", ())), None)
            if a_ref is None or y_ref is None or a_ref.is_constant or y_ref.is_constant:
                continue
            if y_ref.full_name in output_port_bits:
                continue
            # Check if every consumer of y_ref is also a non-anchor INV
            consumers = net_loads.get(y_ref.full_name, [])
            if consumers and all(
                cid in instances
                and not is_persistent_anchor(instances[cid])
                and instances[cid].cell_or_module.upper() in ("INV", "NOT")
                for cid in consumers
            ):
                for cid in consumers:
                    cinst = instances[cid]
                    cy_ref = next(iter(cinst.connections.get("Y", ())), None)
                    if cy_ref is not None and not cy_ref.is_constant:
                        if cy_ref.full_name in output_port_bits:
                            cinst.cell_or_module = "BUF"
                            cinst.connections = {"A": (a_ref,), "Y": (cy_ref,)}
                        else:
                            rewrite_all_inputs(cy_ref.full_name, a_ref)
                            del instances[cid]
                            removed += 1
                del instances[iname]
                removed += 1

    # 3) Dead-logic elimination (preserve all outputs, sequential inputs, anchors)
    if options.eliminate_dead_logic:
        driver_by_bit: dict[str, list[str]] = {}
        for iname, inst in instances.items():
            out_pins = ("Y", "Q", "QN") if inst.is_leaf_cell else tuple(inst.connections.keys())
            for pn in out_pins:
                for br in inst.connections.get(pn, ()):
                    if not br.is_constant:
                        driver_by_bit.setdefault(br.full_name, []).append(iname)

        needed_insts: set[str] = set()
        work_bits: list[str] = list(output_port_bits)

        for iname, inst in instances.items():
            cu = inst.cell_or_module.upper()
            is_seq = (
                cu.startswith(("POSEDGEDFF", "NEGEDGEDFF"))
                or cu in ("DLAT", "DFF", "SDFF")
                or inst.attributes.get("is_sequential", False)
            )
            if is_seq or is_persistent_anchor(inst):
                needed_insts.add(iname)
                for pn, refs in inst.connections.items():
                    if pn not in ("Y", "Q", "QN"):
                        for br in refs:
                            if not br.is_constant:
                                work_bits.append(br.full_name)

        seen_bits: set[str] = set()
        while work_bits:
            bk = work_bits.pop()
            if bk in seen_bits:
                continue
            seen_bits.add(bk)
            for dname in driver_by_bit.get(bk, ()):
                if dname not in needed_insts:
                    needed_insts.add(dname)
                    dinst = instances[dname]
                    for pn, refs in dinst.connections.items():
                        if pn not in ("Y", "Q", "QN"):
                            for br in refs:
                                if not br.is_constant and br.full_name not in seen_bits:
                                    work_bits.append(br.full_name)

        for iname in list(instances):
            if iname not in needed_insts:
                del instances[iname]
                removed += 1

        # Prune dangling synthesized internal nets not referenced by remaining instances or ports
        live_net_names: set[str] = set(module_def.ports.keys())
        for inst in instances.values():
            for refs in inst.connections.values():
                for br in refs:
                    if not br.is_constant and br.net_name:
                        live_net_names.add(br.net_name)
        for nname in list(nets):
            if nname not in live_net_names and nets[nname].attributes.get("synthesized_wire"):
                del nets[nname]

    opt_mod = ModuleDef(
        name=module_def.name,
        abstraction=module_def.abstraction,
        ports=dict(module_def.ports),
        parameters=dict(module_def.parameters),
        nets=nets,
        instances=instances,
        is_blackbox=module_def.is_blackbox,
        is_hard_module=module_def.is_hard_module,
        rtl_summary=dict(module_def.rtl_summary) if module_def.rtl_summary else None,
        span=module_def.span,
        attributes=dict(module_def.attributes),
    )
    return opt_mod, removed


# =============================================================================
# Native Standard-Cell Technology Mapper
# =============================================================================


class TechnologyMapper:
    """Maps generic/built-in gate-level ``ModuleDef``s onto ``CellLibraryRegistry``."""

    def __init__(
        self,
        registry: CellLibraryRegistry,
        *,
        options: TechMapOptions | None = None,
    ) -> None:
        self.registry = registry
        self.options = options or TechMapOptions()
        self.profile = LibraryCellProfile(
            registry, respect_dont_use=self.options.respect_dont_use
        )

    def map_module(self, module_def: ModuleDef) -> TechMapResult:
        if module_def.is_blackbox:
            return TechMapResult(
                module_def=module_def,
                mapped_gate_count=0,
                mapped_flop_count=0,
                mapped_latch_count=0,
                total_area=0.0,
                removed_constants_or_dead=0,
                preserved_anchors=(),
            )

        work_mod, removed_cnt = optimize_structural_module(module_def, self.options)
        nets = dict(work_mod.nets)
        new_instances: dict[str, Instance] = {}
        preserved_anchors: list[str] = []
        diagnostics: list[str] = []
        wire_seq = 0
        inst_seq = 0

        def new_wire(span: SourceSpan | None = None) -> BitRef:
            nonlocal wire_seq
            while True:
                wname = f"__tm_w{wire_seq}"
                wire_seq += 1
                if wname not in nets:
                    nets[wname] = Net(name=wname, span=span, attributes={"mapped_wire": True})
                    return BitRef(net_name=wname)

        def emit_cell_inst(
            prefix: str,
            cell: CellDef,
            conns: dict[str, tuple[BitRef, ...]],
            span: SourceSpan | None = None,
            extra_attrs: Mapping[str, Any] | None = None,
        ) -> Instance:
            nonlocal inst_seq
            while True:
                iname = f"{prefix}_{inst_seq}"
                inst_seq += 1
                if iname not in new_instances and iname not in work_mod.instances:
                    inst = Instance(
                        name=iname,
                        cell_or_module=cell.name,
                        is_leaf_cell=True,
                        connections=conns,
                        span=span,
                        attributes={"library": cell.library, **(extra_attrs or {})},
                    )
                    new_instances[iname] = inst
                    return inst

        def map_inv(a_ref: BitRef, out_ref: BitRef | None, span: SourceSpan | None) -> BitRef:
            y = out_ref or new_wire(span)
            inv_spec = self.profile.get_comb(CellRole.INV, 1)
            if inv_spec is not None:
                emit_cell_inst(
                    "u_inv",
                    inv_spec.cell,
                    {inv_spec.input_pins[0]: (a_ref,), inv_spec.output_pin: (y,)},
                    span=span,
                )
                return y
            nand_spec = self.profile.get_comb(CellRole.NAND, 2)
            if nand_spec is not None:
                emit_cell_inst(
                    "u_inv_nand",
                    nand_spec.cell,
                    {nand_spec.input_pins[0]: (a_ref,), nand_spec.input_pins[1]: (a_ref,), nand_spec.output_pin: (y,)},
                    span=span,
                )
                return y
            nor_spec = self.profile.get_comb(CellRole.NOR, 2)
            if nor_spec is not None:
                emit_cell_inst(
                    "u_inv_nor",
                    nor_spec.cell,
                    {nor_spec.input_pins[0]: (a_ref,), nor_spec.input_pins[1]: (a_ref,), nor_spec.output_pin: (y,)},
                    span=span,
                )
                return y
            raise SynthesisError(
                "No INV or universal NAND2/NOR2 inverter cell available in loaded library.",
                code="SYNTH-301",
                span=span,
            )

        def map_buf(a_ref: BitRef, out_ref: BitRef | None, span: SourceSpan | None) -> BitRef:
            y = out_ref or new_wire(span)
            buf_spec = self.profile.get_comb(CellRole.BUF, 1)
            if buf_spec is not None:
                emit_cell_inst(
                    "u_buf",
                    buf_spec.cell,
                    {buf_spec.input_pins[0]: (a_ref,), buf_spec.output_pin: (y,)},
                    span=span,
                )
                return y
            # Synthesize BUF via two inverters or AND2(A, A)
            inv_w = map_inv(a_ref, None, span)
            return map_inv(inv_w, y, span)

        def map_tie(val: str, out_ref: BitRef, span: SourceSpan | None) -> None:
            role = CellRole.TIE0 if val == "0" else CellRole.TIE1
            tspec = self.profile.get_comb(role)
            if tspec is not None:
                emit_cell_inst("u_tie", tspec.cell, {tspec.output_pin: (out_ref,)}, span=span)
                return
            map_buf(BitRef(const_val=val), out_ref, span)

        def map_2input(
            role: CellRole,
            a_ref: BitRef,
            b_ref: BitRef,
            out_ref: BitRef | None,
            span: SourceSpan | None,
        ) -> BitRef:
            y = out_ref or new_wire(span)
            spec = self.profile.get_comb(role, 2)
            if spec is not None:
                emit_cell_inst(
                    f"u_{role.value}",
                    spec.cell,
                    {spec.input_pins[0]: (a_ref,), spec.input_pins[1]: (b_ref,), spec.output_pin: (y,)},
                    span=span,
                )
                return y

            if role == CellRole.AND:
                if self.profile.get_comb(CellRole.NAND, 2) is not None:
                    mid = map_2input(CellRole.NAND, a_ref, b_ref, None, span)
                    return map_inv(mid, y, span)
                if self.profile.get_comb(CellRole.NOR, 2) is not None:
                    ia = map_inv(a_ref, None, span)
                    ib = map_inv(b_ref, None, span)
                    return map_2input(CellRole.NOR, ia, ib, y, span)
            elif role == CellRole.OR:
                if self.profile.get_comb(CellRole.NOR, 2) is not None:
                    mid = map_2input(CellRole.NOR, a_ref, b_ref, None, span)
                    return map_inv(mid, y, span)
                if self.profile.get_comb(CellRole.NAND, 2) is not None:
                    ia = map_inv(a_ref, None, span)
                    ib = map_inv(b_ref, None, span)
                    return map_2input(CellRole.NAND, ia, ib, y, span)
            elif role == CellRole.NAND:
                if self.profile.get_comb(CellRole.AND, 2) is not None:
                    mid = map_2input(CellRole.AND, a_ref, b_ref, None, span)
                    return map_inv(mid, y, span)
                if self.profile.get_comb(CellRole.NOR, 2) is not None:
                    mid = map_2input(CellRole.NOR, map_inv(a_ref, None, span), map_inv(b_ref, None, span), None, span)
                    return map_inv(mid, y, span)
            elif role == CellRole.NOR:
                if self.profile.get_comb(CellRole.OR, 2) is not None:
                    mid = map_2input(CellRole.OR, a_ref, b_ref, None, span)
                    return map_inv(mid, y, span)
                if self.profile.get_comb(CellRole.NAND, 2) is not None:
                    mid = map_2input(CellRole.NAND, map_inv(a_ref, None, span), map_inv(b_ref, None, span), None, span)
                    return map_inv(mid, y, span)
            elif role == CellRole.XOR:
                if self.profile.get_comb(CellRole.XNOR, 2) is not None:
                    mid = map_2input(CellRole.XNOR, a_ref, b_ref, None, span)
                    return map_inv(mid, y, span)
                if self.profile.get_comb(CellRole.NAND, 2) is not None:
                    # Standard 4-NAND XOR structure
                    t = map_2input(CellRole.NAND, a_ref, b_ref, None, span)
                    u = map_2input(CellRole.NAND, a_ref, t, None, span)
                    v = map_2input(CellRole.NAND, b_ref, t, None, span)
                    return map_2input(CellRole.NAND, u, v, y, span)
                ia = map_inv(a_ref, None, span)
                ib = map_inv(b_ref, None, span)
                p1 = map_2input(CellRole.AND, a_ref, ib, None, span)
                p2 = map_2input(CellRole.AND, ia, b_ref, None, span)
                return map_2input(CellRole.OR, p1, p2, y, span)
            elif role == CellRole.XNOR:
                mid = map_2input(CellRole.XOR, a_ref, b_ref, None, span)
                return map_inv(mid, y, span)

            raise SynthesisError(
                f"Loaded cell library lacks '{role.value}' and any universal basis fallback.",
                code="SYNTH-301",
                span=span,
            )

        def map_nary(
            role: CellRole,
            inputs: list[BitRef],
            out_ref: BitRef,
            span: SourceSpan | None,
        ) -> None:
            if len(inputs) == 1:
                if role in (CellRole.NAND, CellRole.NOR, CellRole.XNOR):
                    map_inv(inputs[0], out_ref, span)
                else:
                    map_buf(inputs[0], out_ref, span)
                return

            exact_spec = self.profile.get_comb(role, len(inputs))
            if exact_spec is not None:
                conns = {exact_spec.input_pins[i]: (inputs[i],) for i in range(len(inputs))}
                conns[exact_spec.output_pin] = (out_ref,)
                emit_cell_inst(f"u_{role.value}", exact_spec.cell, conns, span=span)
                return

            # Positive base role reduces in a balanced tree, then optionally invert at root for NAND/NOR/XNOR
            is_inverted = role in (CellRole.NAND, CellRole.NOR, CellRole.XNOR)
            pos_role = {
                CellRole.AND: CellRole.AND,
                CellRole.NAND: CellRole.AND,
                CellRole.OR: CellRole.OR,
                CellRole.NOR: CellRole.OR,
                CellRole.XOR: CellRole.XOR,
                CellRole.XNOR: CellRole.XOR,
            }[role]

            avail = self.profile.available_arities(pos_role)
            cur = list(inputs)
            while len(cur) > 1:
                nxt: list[BitRef] = []
                # Pick largest direct cell <= len(cur) if available, else 2-input decomposition
                chunk_k = next((k for k in avail if k <= len(cur)), 2)
                pos = 0
                while pos < len(cur):
                    rem = len(cur) - pos
                    if rem == 1:
                        nxt.append(cur[pos])
                        pos += 1
                    elif chunk_k <= rem and self.profile.get_comb(pos_role, chunk_k) is not None and (
                        not is_inverted or rem > chunk_k or len(nxt) > 0
                    ):
                        spec_k = self.profile.get_comb(pos_role, chunk_k)
                        assert spec_k is not None
                        is_final = (not is_inverted) and pos == 0 and rem == chunk_k and not nxt
                        target_y = out_ref if is_final else new_wire(span)
                        conns = {spec_k.input_pins[j]: (cur[pos + j],) for j in range(chunk_k)}
                        conns[spec_k.output_pin] = (target_y,)
                        emit_cell_inst(f"u_{pos_role.value}", spec_k.cell, conns, span=span)
                        nxt.append(target_y)
                        pos += chunk_k
                    else:
                        is_final = (not is_inverted) and pos == 0 and rem == 2 and not nxt
                        target_y = out_ref if is_final else new_wire(span)
                        mapped_y = map_2input(pos_role, cur[pos], cur[pos + 1], target_y, span)
                        nxt.append(mapped_y)
                        pos += 2
                cur = nxt

            final_pos = cur[0]
            if is_inverted:
                map_inv(final_pos, out_ref, span)
            elif final_pos != out_ref:
                map_buf(final_pos, out_ref, span)

        def map_mux2(
            s_ref: BitRef,
            d0_ref: BitRef,
            d1_ref: BitRef,
            out_ref: BitRef,
            span: SourceSpan | None,
        ) -> None:
            mspec = self.profile.get_comb(CellRole.MUX, 3)
            if mspec is not None and mspec.mux_pins is not None:
                s_p, d0_p, d1_p = mspec.mux_pins
                emit_cell_inst(
                    "u_mux",
                    mspec.cell,
                    {s_p: (s_ref,), d0_p: (d0_ref,), d1_p: (d1_ref,), mspec.output_pin: (out_ref,)},
                    span=span,
                )
                return
            is_ref = map_inv(s_ref, None, span)
            lo = map_2input(CellRole.AND, is_ref, d0_ref, None, span)
            hi = map_2input(CellRole.AND, s_ref, d1_ref, None, span)
            map_2input(CellRole.OR, lo, hi, out_ref, span)

        def map_dff(inst: Instance) -> None:
            cu = inst.cell_or_module.upper()
            clk_edge = "negedge" if cu.startswith("NEGEDGEDFF") else "posedge"
            rn_ref = next(iter(inst.connections.get("RN", ())), None)
            sn_ref = next(iter(inst.connections.get("SN", ())), None)
            ck_ref = next(
                iter(inst.connections.get("CK", inst.connections.get("CKN", ()))),
                None,
            )
            d_ref = next(iter(inst.connections.get("D", ())), None)
            q_ref = next(iter(inst.connections.get("Q", ())), None)
            if ck_ref is None or d_ref is None or q_ref is None:
                raise SynthesisError(
                    f"Malformed generic DFF instance '{inst.name}' missing CK/D/Q connections.",
                    code="SYNTH-302",
                    span=inst.span,
                )

            spec = self.profile.select_dff(
                clock_edge=clk_edge,
                need_reset=(rn_ref is not None),
                need_set=(sn_ref is not None),
            )
            if spec is None:
                raise SynthesisError(
                    f"No compatible standard-cell DFF found in library for '{cu}'.",
                    code="SYNTH-301",
                    span=inst.span,
                )

            eff_ck = ck_ref if spec.clock_edge == clk_edge else map_inv(ck_ref, None, inst.span)
            conns: dict[str, tuple[BitRef, ...]] = {
                spec.clock_pin: (eff_ck,),
                spec.data_pin: (d_ref,),
                spec.output_pin: (q_ref,),
            }
            if spec.reset_pin is not None:
                if rn_ref is not None:
                    eff_r = rn_ref if spec.reset_active_low else map_inv(rn_ref, None, inst.span)
                else:
                    eff_r = BitRef(const_val="1" if spec.reset_active_low else "0")
                conns[spec.reset_pin] = (eff_r,)
            if spec.set_pin is not None:
                if sn_ref is not None:
                    eff_s = sn_ref if spec.set_active_low else map_inv(sn_ref, None, inst.span)
                else:
                    eff_s = BitRef(const_val="1" if spec.set_active_low else "0")
                conns[spec.set_pin] = (eff_s,)

            emit_cell_inst("u_dff", spec.cell, conns, span=inst.span, extra_attrs=inst.attributes)

        def map_dlat(inst: Instance) -> None:
            g_ref = next(iter(inst.connections.get("G", ())), None)
            d_ref = next(iter(inst.connections.get("D", ())), None)
            q_ref = next(iter(inst.connections.get("Q", ())), None)
            if g_ref is None or d_ref is None or q_ref is None:
                raise SynthesisError(
                    f"Malformed DLAT instance '{inst.name}'.",
                    code="SYNTH-302",
                    span=inst.span,
                )
            if not self.profile.dlat_specs:
                raise SynthesisError(
                    "No standard-cell DLAT latch available in loaded library.",
                    code="SYNTH-301",
                    span=inst.span,
                )
            # Prefer non-inverted latch gate polarity
            spec = min(
                self.profile.dlat_specs,
                key=lambda s: (1 if s.enable_active_low else 0, s.cell.area, s.cell.name),
            )
            eff_g = g_ref if not spec.enable_active_low else map_inv(g_ref, None, inst.span)
            emit_cell_inst(
                "u_lat",
                spec.cell,
                {spec.clock_pin: (eff_g,), spec.data_pin: (d_ref,), spec.output_pin: (q_ref,)},
                span=inst.span,
                extra_attrs=inst.attributes,
            )

        # Iterate all instances in the optimized netlist
        for iname, inst in work_mod.instances.items():
            if is_persistent_anchor(inst):
                preserved_anchors.append(iname)
                new_instances[iname] = inst
                continue

            # Already a valid library cell (not generic/built-in)? Keep intact
            existing_cell = self.registry.get_cell(inst.cell_or_module)
            if existing_cell is not None and inst.cell_or_module.upper() not in _GENERIC_NAME_TO_ROLE:
                new_instances[iname] = inst
                continue

            cu = inst.cell_or_module.upper()
            if cu.startswith(("POSEDGEDFF", "NEGEDGEDFF")):
                map_dff(inst)
                continue
            if cu == "DLAT":
                map_dlat(inst)
                continue

            y_ref = next(iter(inst.connections.get("Y", ())), None)
            if cu in ("TIE0", "TIE1"):
                if y_ref is not None and not y_ref.is_constant:
                    map_tie("0" if cu == "TIE0" else "1", y_ref, inst.span)
                continue
            if y_ref is None or y_ref.is_constant:
                continue

            if cu == "BUF":
                a_ref = next(iter(inst.connections.get("A", inst.connections.get("A1", ()))), None)
                if a_ref is not None:
                    map_buf(a_ref, y_ref, inst.span)
                continue
            if cu in ("INV", "NOT"):
                a_ref = next(iter(inst.connections.get("A", inst.connections.get("A1", ()))), None)
                if a_ref is not None:
                    map_inv(a_ref, y_ref, inst.span)
                continue
            if cu == "MUX2":
                s_r = next(iter(inst.connections.get("S", ())), None)
                d0_r = next(iter(inst.connections.get("D0", ())), None)
                d1_r = next(iter(inst.connections.get("D1", ())), None)
                if s_r and d0_r and d1_r:
                    map_mux2(s_r, d0_r, d1_r, y_ref, inst.span)
                continue

            entry = _GENERIC_NAME_TO_ROLE.get(cu)
            if entry is not None:
                role = {
                    GateType.AND: CellRole.AND,
                    GateType.OR: CellRole.OR,
                    GateType.NAND: CellRole.NAND,
                    GateType.NOR: CellRole.NOR,
                    GateType.XOR: CellRole.XOR,
                    GateType.XNOR: CellRole.XNOR,
                }[entry[0]]
                in_refs = [
                    refs[0]
                    for pn, refs in sorted(
                        inst.connections.items(),
                        key=lambda kv: (
                            (0, int(kv[0][1:]))
                            if len(kv[0]) >= 2 and kv[0][0] == "A" and kv[0][1:].isdigit()
                            else (1, kv[0])
                        ),
                    )
                    if pn != "Y" and refs
                ]
                if in_refs:
                    map_nary(role, in_refs, y_ref, inst.span)
                continue

            # Unknown unmapped instance
            raise SynthesisError(
                f"Cannot technology-map unknown gate/cell '{inst.cell_or_module}' in '{work_mod.name}'.",
                code="SYNTH-303",
                span=inst.span,
            )

        # Compute mapped counts & total cell area
        mapped_gates = 0
        mapped_flops = 0
        mapped_latches = 0
        total_area = 0.0
        for inst in new_instances.values():
            if not inst.is_leaf_cell:
                continue
            cdef = self.registry.get_cell(inst.cell_or_module)
            if cdef is not None:
                total_area += cdef.area
                if cdef.role in (CellRole.DFF, CellRole.SDFF, CellRole.LOCKUP_FLOP):
                    mapped_flops += 1
                elif cdef.role in (CellRole.DLAT, CellRole.LOCKUP_LATCH):
                    mapped_latches += 1
                else:
                    mapped_gates += 1

        mapped_mod = ModuleDef(
            name=work_mod.name,
            abstraction=DesignAbstraction.GATE,
            ports=dict(work_mod.ports),
            parameters=dict(work_mod.parameters),
            nets=nets,
            instances=new_instances,
            is_blackbox=work_mod.is_blackbox,
            is_hard_module=work_mod.is_hard_module,
            rtl_summary={
                **(work_mod.rtl_summary or {}),
                "tech_mapped": True,
                "mapped_gate_count": mapped_gates,
                "mapped_flop_count": mapped_flops,
                "mapped_latch_count": mapped_latches,
                "mapped_area": round(total_area, 4),
                "preserved_anchor_count": len(preserved_anchors),
            },
            span=work_mod.span,
            attributes={**work_mod.attributes, "tech_mapped": True},
        )
        return TechMapResult(
            module_def=mapped_mod,
            mapped_gate_count=mapped_gates,
            mapped_flop_count=mapped_flops,
            mapped_latch_count=mapped_latches,
            total_area=round(total_area, 4),
            removed_constants_or_dead=removed_cnt,
            preserved_anchors=tuple(sorted(preserved_anchors)),
            diagnostics=diagnostics,
        )


def map_module_to_library(
    module_def: ModuleDef,
    registry: CellLibraryRegistry,
    *,
    options: TechMapOptions | None = None,
) -> TechMapResult:
    """Optimize and technology-map a single ``ModuleDef`` onto ``registry``."""
    return TechnologyMapper(registry, options=options).map_module(module_def)


def map_design_to_library(
    design_ir: DesignIR,
    registry: CellLibraryRegistry,
    *,
    options: TechMapOptions | None = None,
) -> tuple[DesignIR, dict[str, TechMapResult]]:
    """Optimize and technology-map all modules in ``design_ir`` onto ``registry``."""
    mapper = TechnologyMapper(registry, options=options)
    results: dict[str, TechMapResult] = {}
    new_modules: dict[str, ModuleDef] = {}
    for mname, mod in design_ir.modules.items():
        if mod.is_blackbox:
            new_modules[mname] = mod
            continue
        res = mapper.map_module(mod)
        new_modules[mname] = res.module_def
        results[mname] = res

    mapped_ir = DesignIR(
        top_module=design_ir.top_module,
        modules=new_modules,
        design_libraries=list(design_ir.design_libraries),
        timescale=design_ir.timescale,
        attributes={**design_ir.attributes, "tech_mapped": True},
    )
    return mapped_ir, results


def verify_mapped_design(
    design_ir: DesignIR,
    registry: CellLibraryRegistry,
) -> list[str]:
    """Verify 100% of leaf instances in non-blackbox modules are valid library cells."""
    errors: list[str] = []
    for mname, mod in design_ir.modules.items():
        if mod.is_blackbox:
            continue
        for iname, inst in mod.instances.items():
            if not inst.is_leaf_cell:
                continue
            cell = registry.get_cell(inst.cell_or_module)
            if cell is None:
                errors.append(
                    f"Module '{mname}' instance '{iname}' uses unmapped cell '{inst.cell_or_module}'."
                )
                continue
            for pin_name in inst.connections:
                if pin_name not in cell.pins:
                    errors.append(
                        f"Module '{mname}' instance '{iname}' connects unknown pin '{pin_name}' on cell '{cell.name}'."
                    )
    return errors


def simulate_mapped_module(
    module_def: ModuleDef,
    registry: CellLibraryRegistry,
    cycles: Sequence[Mapping[str, Any]],
    *,
    initial_state: Mapping[str, str] | None = None,
) -> list[dict[str, int]]:
    """Simulate a technology-mapped ``ModuleDef`` using ``lower_cell`` for every leaf cell."""
    seq_state: dict[str, str] = dict(initial_state or {})
    cell_subgraphs: dict[str, CellSubGraph] = {}
    comb_insts: list[Instance] = []
    seq_insts: list[tuple[Instance, CellSubGraph]] = []

    for inst in module_def.instances.values():
        if not inst.is_leaf_cell:
            continue
        cdef = registry.get_cell(inst.cell_or_module)
        if cdef is None:
            raise SynthesisError(
                f"Cannot simulate unmapped cell '{inst.cell_or_module}' on '{inst.name}'.",
                code="SYNTH-304",
            )
        sg = cell_subgraphs.get(cdef.name)
        if sg is None:
            sg = lower_cell(cdef)
            cell_subgraphs[cdef.name] = sg
        has_seq = any(n.gate_type in (GateType.DFF, GateType.DLAT) for n in sg.nodes)
        if has_seq:
            seq_insts.append((inst, sg))
        else:
            comb_insts.append(inst)

    # Topological sort over combinational leaf instances
    driver_by_bit: dict[str, Instance] = {}
    for inst in comb_insts:
        sg = cell_subgraphs[inst.cell_or_module]
        for out_p in sg.output_nodes:
            for br in inst.connections.get(out_p, ()):
                if not br.is_constant and br.net_name is not None:
                    driver_by_bit[br.full_name] = inst

    topo_comb: list[Instance] = []
    visited: set[str] = set()

    def visit(inst: Instance) -> None:
        if inst.name in visited:
            return
        visited.add(inst.name)
        sg = cell_subgraphs[inst.cell_or_module]
        for in_p in sg.input_nodes:
            for br in inst.connections.get(in_p, ()):
                if not br.is_constant and br.net_name is not None:
                    drv = driver_by_bit.get(br.full_name)
                    if drv is not None:
                        visit(drv)
        topo_comb.append(inst)

    for inst in comb_insts:
        visit(inst)

    def read_pin(bit_vals: Mapping[str, str], br: BitRef) -> str:
        if br.is_constant:
            return (br.const_val or "X").upper()
        return bit_vals.get(br.full_name, "X")

    def eval_comb(inst: Instance, bit_vals: dict[str, str]) -> None:
        sg = cell_subgraphs[inst.cell_or_module]
        env: dict[str, str] = {}
        for in_p in sg.input_nodes:
            refs = inst.connections.get(in_p, ())
            env[in_p] = read_pin(bit_vals, refs[0]) if refs else "X"
        outs = sg.evaluate_combinational(env)
        for out_p, oval in outs.items():
            for br in inst.connections.get(out_p, ()):
                if not br.is_constant:
                    bit_vals[br.full_name] = oval

    def eval_seq_node_inputs(inst: Instance, sg: CellSubGraph, bit_vals: Mapping[str, str]) -> dict[int, str]:
        vals = ["X"] * len(sg.nodes)
        for in_p, nid in sg.input_nodes.items():
            refs = inst.connections.get(in_p, ())
            vals[nid] = read_pin(bit_vals, refs[0]) if refs else "X"
        for node in sg.nodes:
            if node.gate_type in (GateType.PI, GateType.PO, GateType.DFF, GateType.DLAT):
                continue
            vals[node.node_id] = _eval_gate_4val(node.gate_type, [vals[fi] for fi in node.fanins])
        return dict(enumerate(vals))

    def bind_seq_outputs(inst: Instance, sg: CellSubGraph, bit_vals: dict[str, str]) -> None:
        qval = seq_state.get(inst.name, "0")
        for out_p in sg.output_nodes:
            for br in inst.connections.get(out_p, ()):
                if not br.is_constant:
                    bit_vals[br.full_name] = qval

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
                    bit_vals[key] = padded[p_i].upper()
            else:
                iv = int(raw_v)
                for p_i, b in enumerate(indices):
                    shift = w - 1 - p_i
                    key = f"{pname}[{b}]" if b is not None else pname
                    bit_vals[key] = "1" if ((iv >> shift) & 1) else "0"

        for inst, sg in seq_insts:
            bind_seq_outputs(inst, sg, bit_vals)
        for inst in topo_comb:
            eval_comb(inst, bit_vals)

        # Async controls immediately update sequential state before clock edge
        for inst, sg in seq_insts:
            nvals = eval_seq_node_inputs(inst, sg, bit_vals)
            seq_node = next(n for n in sg.nodes if n.gate_type in (GateType.DFF, GateType.DLAT))
            if seq_node.gate_type == GateType.DFF and len(seq_node.fanins) >= 4:
                set_v = nvals[seq_node.fanins[2]]
                rst_v = nvals[seq_node.fanins[3]]
                if rst_v == "1" and set_v == "1":
                    prio = inst.attributes.get("async_priority", "reset_over_set")
                    seq_state[inst.name] = "0" if prio == "reset_over_set" else "1"
                elif rst_v == "1":
                    seq_state[inst.name] = "0"
                elif set_v == "1":
                    seq_state[inst.name] = "1"
            bind_seq_outputs(inst, sg, bit_vals)

        for inst in topo_comb:
            eval_comb(inst, bit_vals)

        if tick:
            next_vals: dict[str, str] = {}
            for inst, sg in seq_insts:
                nvals = eval_seq_node_inputs(inst, sg, bit_vals)
                seq_node = next(n for n in sg.nodes if n.gate_type in (GateType.DFF, GateType.DLAT))
                if seq_node.gate_type == GateType.DFF:
                    d_v = nvals[seq_node.fanins[0]]
                    set_v = nvals[seq_node.fanins[2]] if len(seq_node.fanins) >= 4 else "0"
                    rst_v = nvals[seq_node.fanins[3]] if len(seq_node.fanins) >= 4 else "0"
                    if rst_v != "1" and set_v != "1":
                        next_vals[inst.name] = d_v
                elif seq_node.gate_type == GateType.DLAT:
                    d_v = nvals[seq_node.fanins[0]]
                    g_v = nvals[seq_node.fanins[1]]
                    if g_v == "1":
                        next_vals[inst.name] = d_v
            seq_state.update(next_vals)
            for inst, sg in seq_insts:
                bind_seq_outputs(inst, sg, bit_vals)
            for inst in topo_comb:
                eval_comb(inst, bit_vals)

        out_row: dict[str, int] = {}
        for pname, port in module_def.ports.items():
            if port.direction != PinDirection.OUTPUT:
                continue
            indices = port.bit_range.indices if port.bit_range is not None else (None,)
            acc = 0
            for b in indices:
                key = f"{pname}[{b}]" if b is not None else pname
                acc = (acc << 1) | (1 if bit_vals.get(key, "0") == "1" else 0)
            out_row[pname] = acc
        results.append(out_row)
    return results


__all__ = [
    "CombCellSpec",
    "LibraryCellProfile",
    "SeqCellSpec",
    "TechMapOptions",
    "TechMapResult",
    "TechnologyMapper",
    "is_persistent_anchor",
    "map_design_to_library",
    "map_module_to_library",
    "optimize_structural_module",
    "simulate_mapped_module",
    "verify_mapped_design",
]
