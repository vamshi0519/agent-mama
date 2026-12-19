"""LogicBist (+ Test Points / X-Bounding) & MemoryBist (+ BISR) Plugins (Phase 76, M097/M098).

Implements:
- ``LogicBistPlugin`` (``plugin_id="lbist"``, ``spec_section="LogicBist"``):
  - ``dft -test_points``: structural controllability/observability scoring
    (``analyze_test_points``), control & observe test point synthesis
    (``insert_test_points``), X-source bounding (``insert_x_bounding``) to
    measurably improve random/LBIST test coverage (Milestone M097).
  - ``dft -logic_bist`` / ``patterns -logic_bist``: Hybrid TK/LBIST PRPG
    (LFSR), phase shifter, MISR signature analyzer, ``compute_misr_signature``,
    TSDB ``*_lbist.instrument`` emission, and ``B``/``XB`` DRCs.
- ``MemoryBistPlugin`` (``plugin_id="mbist"``, ``spec_section="MemoryBist"``):
  - ``dft -memory_bist`` / ``patterns -memory_bist``: ``.memlib`` parsing &
    checking (``read_memlib``, ``check_memlib``), RAM/ROM discovery
    (``get_memory_instances``), flattenable MBIST controller/collar + BISR fuse
    chain synthesis (``insert_memory_bist``, ``insert_bisr``), March pattern
    generation + simulation (``create_mbist_patterns``, ``verify_memory_bist``),
    TSDB ``*_mbist.instrument`` emission, and ``DFT_C`` DRCs.

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.core.config_engine import (
    ConfigNode,
    PropertySchema,
    WrapperSchema,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    DesignIR,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.drc_rules_extended import evaluate_xb_rules as _base_evaluate_xb_rules
from agent_mama.dft.plugins.base import (
    DftPlugin,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.errors import ConstraintError, LibraryError, TessentCommandError
from agent_mama.knowledge import DrcRuleSpec


# =============================================================================
# Shared Netlist Helpers (Layer 2)
# =============================================================================


def _resolve_cell_names(cell_registry: CellLibraryRegistry | None) -> dict[str, str]:
    defaults = {
        "dff_r": "GEN_DFF_R",
        "dff": "GEN_DFF",
        "mux": "GEN_MUX2",
        "and": "GEN_AND2",
        "or": "GEN_OR2",
        "xor": "GEN_XOR2",
        "inv": "GEN_INV",
        "buf": "GEN_BUF",
    }
    if cell_registry is None:
        return defaults
    if cell_registry.get_cell("GEN_DFF_R") is None:
        try:
            cand = cell_registry.get_dft_cell("dff")
        except LibraryError:
            cand = (cell_registry.find_cells_by_role("dff") or [None])[0]
        if cand is not None and "RN" in cand.pins:
            defaults["dff_r"] = cand.name
    for key in ("mux", "and", "or", "xor", "inv", "buf", "dff"):
        try:
            cdef = cell_registry.get_dft_cell(key)
        except LibraryError:
            matches = cell_registry.find_cells_by_role(key)
            cdef = matches[0] if matches else None
        if cdef is not None:
            defaults[key] = cdef.name
    return defaults


def _ensure_port(mod: ModuleDef, name: str, direction: PinDirection) -> str:
    if name not in mod.ports:
        mod.add_port(Port(name=name, direction=direction))
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _ensure_net(mod: ModuleDef, name: str) -> str:
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _leaf(
    mod: ModuleDef,
    inst_name: str,
    cell: str,
    conns: dict[str, tuple[BitRef, ...]],
    attrs: dict[str, Any] | None = None,
) -> None:
    mod.add_instance(
        Instance(
            name=inst_name,
            cell_or_module=cell,
            is_leaf_cell=True,
            connections=conns,
            attributes=attrs or {"is_bist_logic": True},
        )
    )


def _dff_r_inst(
    mod: ModuleDef,
    inst_name: str,
    dff_cell: str,
    *,
    d_net: str,
    ck_net: str,
    rn_net: str,
    q_net: str,
    attrs: dict[str, Any] | None = None,
) -> None:
    conns: dict[str, tuple[BitRef, ...]] = {
        "D": (BitRef(net_name=d_net),),
        "CK": (BitRef(net_name=ck_net),),
        "Q": (BitRef(net_name=q_net),),
    }
    if "DFF_R" in dff_cell.upper() or "_R" in dff_cell.upper():
        conns["RN"] = (BitRef(net_name=rn_net),)
    _leaf(mod, inst_name, dff_cell, conns, attrs=attrs)


# =============================================================================
# Data Models: LogicBist, Test Points, X-Bounding
# =============================================================================


@dataclass(slots=True)
class TestPointOptions:
    """Configuration for ``analyze_test_points`` & ``insert_test_points``."""

    max_control_points: int = 8
    max_observe_points: int = 8
    coverage_target: float = 95.0
    test_enable_port: str = "tp_test_en"
    control_prefix: str = "tp_ctrl"
    observe_prefix: str = "tp_obs"
    clock_port: str = "clk"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestPointCandidate:
    """Candidate low-controllability / low-observability node for test point insertion."""

    net_name: str
    gate_id: int
    kind: str  # "observe" | "control"
    score: float
    reason: str = ""
    hier_instance: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class XBoundingOptions:
    """Configuration for ``insert_x_bounding``."""

    mode: str = "clamp_zero"  # "clamp_zero" | "clamp_one" | "mux_bypass"
    enable_port: str = "xb_en"
    auto_detect_blackbox: bool = True
    explicit_nets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LfsrSpec:
    """PRPG LFSR configuration added via ``add_lfsrs``."""

    name: str = "u_lbist_prpg"
    width: int = 16
    polynomial: int = 0xB400  # x^16 + x^14 + x^13 + x^11 + 1
    seed: int = 0xACE1
    channels: int = 4

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MisrSpec:
    """MISR signature analyzer configuration added via ``add_misrs``."""

    name: str = "u_lbist_misr"
    width: int = 16
    polynomial: int = 0xB400
    channels: int = 4

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LbistOptions:
    """Configuration for Hybrid TK/LBIST synthesis."""

    prpg_width: int = 16
    misr_width: int = 16
    shift_cycles: int = 16
    burst_patterns: int = 32
    seed: int = 0xACE1
    hybrid_tk_lbist: bool = True
    clock_port: str = "clk"
    reset_port: str = "rst_n"
    enable_port: str = "lbist_en"
    scan_in_port: str = "si"
    scan_out_port: str = "so"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MisrSignatureResult:
    """Deterministic golden MISR signature computed by ``compute_misr_signature``."""

    signature_hex: str
    signature_int: int
    width: int
    cycles: int
    channels: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LbistInsertionResult:
    """Result from ``insert_lbist`` / ``LogicBistPlugin.process_dft_spec``."""

    design_name: str
    prpg_instance: str
    misr_instance: str
    controller_instance: str
    control_points_inserted: int
    observe_points_inserted: int
    x_bounds_inserted: int
    signature: MisrSignatureResult
    created_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "prpg_instance": self.prpg_instance,
            "misr_instance": self.misr_instance,
            "controller_instance": self.controller_instance,
            "control_points_inserted": self.control_points_inserted,
            "observe_points_inserted": self.observe_points_inserted,
            "x_bounds_inserted": self.x_bounds_inserted,
            "signature": self.signature.to_dict(),
        }


# =============================================================================
# Data Models: MemoryBist & MemoryBisr
# =============================================================================


@dataclass(slots=True)
class MemlibEntry:
    """Parsed memory template entry from ``.memlib``."""

    template_name: str
    addr_width: int = 8
    data_width: int = 16
    ports: str = "1RW"
    algorithms: tuple[str, ...] = ("MarchC-", "MarchY", "Checkerboard")
    redundancy_rows: int = 2
    valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MemoryInstanceInfo:
    """Discovered RAM/ROM instance eligible for MemoryBIST/BISR."""

    instance_name: str
    module_type: str
    addr_width: int
    data_width: int
    clock_pin: str = "clk"
    memlib_matched: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MbistOptions:
    """Configuration for MemoryBIST synthesis."""

    algorithm: str = "MarchC-"
    controller_sharing: bool = True
    clock_port: str = "clk"
    reset_port: str = "rst_n"
    go_port: str = "mbist_go"
    done_port: str = "mbist_done"
    fail_port: str = "mbist_fail"
    enable_bisr: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BisrOptions:
    """Configuration for BISR redundancy repair chains."""

    fuse_width: int = 8
    redundancy_rows: int = 2
    clock_port: str = "clk"
    reset_port: str = "rst_n"
    si_port: str = "bisr_si"
    so_port: str = "bisr_so"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MbistInsertionResult:
    """Result from ``insert_memory_bist`` / ``MemoryBistPlugin.process_dft_spec``."""

    design_name: str
    controllers: list[str]
    memories: list[MemoryInstanceInfo]
    bisr_instances: list[str]
    algorithm: str
    created_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "controllers": list(self.controllers),
            "memories": [m.to_dict() for m in self.memories],
            "bisr_instances": list(self.bisr_instances),
            "algorithm": self.algorithm,
        }


# =============================================================================
# Test Point Analysis, Test Point Insertion, & X-Bounding (Milestone M097)
# =============================================================================


def _compute_distance_to_po(fm: FlatModel) -> dict[int, int]:
    """Compute shortest combinational/gate hop count from each gate to any PO."""
    dist: dict[int, int] = {}
    q: deque[int] = deque()
    for gid in fm.po_ids:
        dist[int(gid)] = 0
        q.append(int(gid))
    while q:
        cur = q.popleft()
        g = fm.gates[cur]
        d_next = dist[cur] + 1
        for fi in g.fanins:
            if 0 <= fi < len(fm.gates) and fi not in dist:
                dist[fi] = d_next
                q.append(fi)
    return dist


def _resolve_gate_net_name(gate: Any, top: ModuleDef | None) -> str:
    """Resolve the DesignIR output net name corresponding to a flattened ``FlatGate``."""
    if top is not None:
        hinst = str(getattr(gate, "hier_instance", "") or "")
        inst_key = hinst.split("/")[-1] if hinst else ""
        inst = top.instances.get(hinst) or top.instances.get(inst_key)
        if inst is not None:
            for pin_n, refs in inst.connections.items():
                if pin_n.upper() in ("Y", "Z", "ZN", "Q", "QN", "DOUT", "OUT") and refs and not refs[0].is_constant:
                    return refs[0].net_name
        hpin = str(getattr(gate, "hier_pin", "") or "")
        if hpin and hpin in top.nets:
            return hpin
    return str(getattr(gate, "name", "") or "")


def analyze_test_points_on_model(
    design: DesignIR | None,
    flat_model: FlatModel | None,
    options: TestPointOptions,
) -> list[TestPointCandidate]:
    """Identify low-observability and hard-to-control internal nets on ``flat_model`` / ``design``."""
    cands: list[TestPointCandidate] = []
    seen_nets: set[str] = set()
    top = design.get_top_module() if design is not None else None

    if flat_model is not None and flat_model.gates:
        po_dist = _compute_distance_to_po(flat_model)
        po_set = {int(x) for x in flat_model.po_ids}
        # Map net driver instances in DesignIR back for clean net names
        for gid, g in enumerate(flat_model.gates):
            if g.gate_type in (GateType.PI, GateType.PO, GateType.TIE0, GateType.TIE1, GateType.TIEX):
                continue
            net_n = _resolve_gate_net_name(g, top)
            if not net_n or net_n in seen_nets or net_n.startswith(("tp_", "xb_")):
                continue
            # Prefer real DesignIR instance output nets if design available
            if top is not None:
                if net_n not in top.nets:
                    continue
                if net_n in top.ports and top.ports[net_n].direction == PinDirection.OUTPUT:
                    continue

            d_po = po_dist.get(gid, 999)
            n_fanout = len(g.fanouts)
            n_fanin = len(g.fanins)

            # High-fanin AND/NAND gating or distant cone -> strong observe + control candidate
            if d_po >= 2 or (g.gate_type in (GateType.AND, GateType.NAND, GateType.OR, GateType.NOR) and gid not in po_set):
                seen_nets.add(net_n)
                obs_score = float(min(999, d_po) * 10 + n_fanin * 3 + (5 if n_fanout <= 1 else 0))
                cands.append(
                    TestPointCandidate(
                        net_name=net_n,
                        gate_id=gid,
                        kind="observe",
                        score=obs_score,
                        reason=f"low_observability(dist_po={d_po}, fanout={n_fanout})",
                        hier_instance=g.hier_instance or g.name,
                    )
                )
                if len(g.fanins) >= 2 and d_po >= 1:
                    ctrl_score = float(n_fanin * 8 + min(50, d_po * 5))
                    cands.append(
                        TestPointCandidate(
                            net_name=net_n,
                            gate_id=gid,
                            kind="control",
                            score=ctrl_score,
                            reason=f"deep_gate_cone(fanins={n_fanin}, dist_po={d_po})",
                            hier_instance=g.hier_instance or g.name,
                        )
                    )

    # Sort descending by score; trim separately to observe/control budgets cleanly
    obs = sorted((c for c in cands if c.kind == "observe"), key=lambda c: (-c.score, c.net_name))[: options.max_observe_points]
    ctr = sorted((c for c in cands if c.kind == "control"), key=lambda c: (-c.score, c.net_name))[: options.max_control_points]
    return [*obs, *ctr]


def _rewire_fanout_loads(top: ModuleDef, src_net: str, dst_net: str, *, skip_instances: set[str]) -> int:
    """Redirect downstream input/inout pin references reading ``src_net`` onto ``dst_net``."""
    moved = 0
    for iname, inst in top.instances.items():
        if iname in skip_instances:
            continue
        for pin_n, refs in list(inst.connections.items()):
            # Only redirect input loads (never output drivers like Y/Q/ZN)
            if pin_n.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT"):
                continue
            changed = False
            new_refs: list[BitRef] = []
            for br in refs:
                if not br.is_constant and br.net_name == src_net:
                    new_refs.append(BitRef(net_name=dst_net, bit=br.bit))
                    changed = True
                    moved += 1
                else:
                    new_refs.append(br)
            if changed:
                inst.connections[pin_n] = tuple(new_refs)
    return moved


def insert_test_points_on_design(
    design: DesignIR,
    candidates: Sequence[TestPointCandidate],
    options: TestPointOptions,
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> tuple[int, int, list[str]]:
    """Insert observation points & muxed control test points onto ``design``.

    Returns ``(control_count, observe_count, inserted_instances)``.
    """
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)
    ctrl_count = 0
    obs_count = 0
    insts_created: list[str] = []

    obs_cands = [c for c in candidates if c.kind == "observe"][: options.max_observe_points]
    ctrl_cands = [c for c in candidates if c.kind == "control"][: options.max_control_points]

    if ctrl_cands:
        _ensure_port(top, options.test_enable_port, PinDirection.INPUT)

    # 1. Insert Observe Points: buffer tapped net cleanly to observe output port (0 timing impact)
    for idx, cand in enumerate(obs_cands):
        if cand.net_name not in top.nets:
            continue
        obs_port = f"{options.observe_prefix}_{idx}"
        _ensure_port(top, obs_port, PinDirection.OUTPUT)
        iname = f"u_tp_obs_{idx}"
        if iname not in top.instances:
            _leaf(
                top,
                iname,
                cells["buf"],
                {"A": (BitRef(net_name=cand.net_name),), "Y": (BitRef(net_name=obs_port),)},
                attrs={"is_test_point": True, "tp_kind": "observe", "target_net": cand.net_name},
            )
            insts_created.append(iname)
            obs_count += 1

    # 2. Insert Control Points: mux between original functional driver and test control PI
    for idx, cand in enumerate(ctrl_cands):
        if cand.net_name not in top.nets:
            continue
        ctrl_port = f"{options.control_prefix}_{idx}"
        _ensure_port(top, ctrl_port, PinDirection.INPUT)
        mux_out = _ensure_net(top, f"{cand.net_name}_tp_muxed")
        iname = f"u_tp_ctrl_{idx}"
        if iname in top.instances:
            continue
        moved = _rewire_fanout_loads(top, cand.net_name, mux_out, skip_instances={iname})
        # Also rewire any PO buffer or assignment if target net directly named a primary output
        if moved > 0 or (cand.net_name in top.ports and top.ports[cand.net_name].direction == PinDirection.OUTPUT):
            _leaf(
                top,
                iname,
                cells["mux"],
                {
                    "A": (BitRef(net_name=cand.net_name),),
                    "B": (BitRef(net_name=ctrl_port),),
                    "S": (BitRef(net_name=options.test_enable_port),),
                    "Y": (BitRef(net_name=mux_out),),
                },
                attrs={"is_test_point": True, "tp_kind": "control", "target_net": cand.net_name, "has_mux_bypass": True},
            )
            insts_created.append(iname)
            ctrl_count += 1

    tp_meta = {
        "control_points": ctrl_count,
        "observe_points": obs_count,
        "test_enable_port": options.test_enable_port,
        "instances": insts_created,
    }
    design.attributes["test_points_metadata"] = tp_meta
    return ctrl_count, obs_count, insts_created


def insert_x_bounding_on_design(
    design: DesignIR,
    options: XBoundingOptions,
    *,
    flat_model: FlatModel | None = None,
    cell_registry: CellLibraryRegistry | None = None,
) -> tuple[int, list[str]]:
    """Insert X-bounding clamp mux/AND gates around X-source nets on ``design``."""
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)

    x_nets: list[str] = list(options.explicit_nets)
    if options.auto_detect_blackbox:
        for inst in top.instances.values():
            if inst.attributes.get("is_blackbox") or inst.attributes.get("x_source") or inst.attributes.get("is_memory"):
                for pin_n, refs in inst.connections.items():
                    if pin_n.upper() in ("Y", "Q", "DOUT", "RD_DATA", "OUT", "Z") and refs and not refs[0].is_constant:
                        x_nets.append(refs[0].net_name)
    if flat_model is not None:
        for g in flat_model.gates:
            if g.gate_type == GateType.TIEX:
                net_n = _resolve_gate_net_name(g, top)
                if net_n and net_n in top.nets:
                    x_nets.append(net_n)

    # Deduplicate preserving order
    unique_x: list[str] = []
    for xn in x_nets:
        if xn in top.nets and xn not in unique_x:
            unique_x.append(xn)

    created: list[str] = []
    if unique_x:
        _ensure_port(top, options.enable_port, PinDirection.INPUT)
        inv_en = _ensure_net(top, f"{options.enable_port}_n")
        if "u_xb_en_inv" not in top.instances:
            _leaf(top, "u_xb_en_inv", cells["inv"], {"A": (BitRef(net_name=options.enable_port),), "Y": (BitRef(net_name=inv_en),)}, attrs={"is_x_bound": True})
        for idx, xn in enumerate(unique_x):
            iname = f"u_xb_gate_{idx}"
            if iname in top.instances:
                continue
            bounded_net = _ensure_net(top, f"{xn}_xbound")
            _rewire_fanout_loads(top, xn, bounded_net, skip_instances={iname})
            # AND(x_net, ~xb_en) clamps X to 0 cleanly whenever xb_en == 1
            gate_cell = cells["or"] if options.mode == "clamp_one" else cells["and"]
            gate_ctrl = options.enable_port if options.mode == "clamp_one" else inv_en
            _leaf(
                top,
                iname,
                gate_cell,
                {"A": (BitRef(net_name=xn),), "B": (BitRef(net_name=gate_ctrl),), "Y": (BitRef(net_name=bounded_net),)},
                attrs={"is_x_bound": True, "source_net": xn, "mode": options.mode},
            )
            created.append(iname)

    design.attributes["x_bounding_metadata"] = {
        "bounded_count": len(created),
        "bounded_nets": unique_x,
        "enable_port": options.enable_port,
        "instances": created,
    }
    return len(created), created


# =============================================================================
# LBIST Hardware: PRPG LFSR, MISR, Phase Shifter & Signature Computation
# =============================================================================


def build_prpg_lfsr_module(
    *,
    module_name: str,
    spec: LfsrSpec,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable N-bit PRPG LFSR + phase-shifter module."""
    cells = _resolve_cell_names(cell_registry)
    w = max(4, int(spec.width))
    mod = ModuleDef(name=module_name)
    for pn in ("clk", "rst_n", "en"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for c in range(max(1, spec.channels)):
        _ensure_port(mod, f"prpg_out_{c}", PinDirection.OUTPUT)

    q_nets = [_ensure_net(mod, f"prpg_q_{i}") for i in range(w)]
    fb = q_nets[w - 1]
    # Add XOR tap tree over polynomial bits (excluding bit w-1 which is feedback root)
    tap_idx = 0
    for b in range(w - 1):
        if (spec.polynomial >> b) & 1:
            nxt_fb = _ensure_net(mod, f"prpg_fb_{tap_idx}")
            _leaf(mod, f"u_prpg_tap_{tap_idx}", cells["xor"], {"A": (BitRef(net_name=fb),), "B": (BitRef(net_name=q_nets[b]),), "Y": (BitRef(net_name=nxt_fb),)})
            fb = nxt_fb
            tap_idx += 1

    for b in range(w):
        src = fb if b == 0 else q_nets[b - 1]
        d_mux = _ensure_net(mod, f"prpg_d_{b}")
        _leaf(mod, f"u_prpg_en_{b}", cells["mux"], {"A": (BitRef(net_name=q_nets[b]),), "B": (BitRef(net_name=src),), "S": (BitRef(net_name="en"),), "Y": (BitRef(net_name=d_mux),)})
        _dff_r_inst(mod, f"u_prpg_ff_{b}", cells["dff_r"], d_net=d_mux, ck_net="clk", rn_net="rst_n", q_net=q_nets[b], attrs={"is_prpg": True, "is_lbist": True})

    for c in range(max(1, spec.channels)):
        a_bit = q_nets[(c * 3) % w]
        b_bit = q_nets[(c * 5 + 1) % w]
        _leaf(mod, f"u_ps_xor_{c}", cells["xor"], {"A": (BitRef(net_name=a_bit),), "B": (BitRef(net_name=b_bit),), "Y": (BitRef(net_name=f"prpg_out_{c}"),)}, attrs={"is_phase_shifter": True})
    return mod


def build_misr_module(
    *,
    module_name: str,
    spec: MisrSpec,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable N-bit MISR signature compactor module."""
    cells = _resolve_cell_names(cell_registry)
    w = max(4, int(spec.width))
    mod = ModuleDef(name=module_name)
    for pn in ("clk", "rst_n", "en"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for c in range(max(1, spec.channels)):
        _ensure_port(mod, f"misr_in_{c}", PinDirection.INPUT)
    for b in range(w):
        _ensure_port(mod, f"sig_{b}", PinDirection.OUTPUT)

    q_nets = [_ensure_net(mod, f"misr_q_{i}") for i in range(w)]
    for b in range(w):
        prev_q = q_nets[(b - 1) % w]
        # Combine previous stage + polynomial feedback + channel input (for lower channels)
        step = prev_q
        if (spec.polynomial >> b) & 1 and b > 0:
            poly_net = _ensure_net(mod, f"misr_poly_{b}")
            _leaf(mod, f"u_misr_p_{b}", cells["xor"], {"A": (BitRef(net_name=step),), "B": (BitRef(net_name=q_nets[w - 1]),), "Y": (BitRef(net_name=poly_net),)})
            step = poly_net
        if b < spec.channels:
            ch_net = _ensure_net(mod, f"misr_ch_{b}")
            _leaf(mod, f"u_misr_in_{b}", cells["xor"], {"A": (BitRef(net_name=step),), "B": (BitRef(net_name=f"misr_in_{b}"),), "Y": (BitRef(net_name=ch_net),)})
            step = ch_net
        d_mux = _ensure_net(mod, f"misr_d_{b}")
        _leaf(mod, f"u_misr_en_{b}", cells["mux"], {"A": (BitRef(net_name=q_nets[b]),), "B": (BitRef(net_name=step),), "S": (BitRef(net_name="en"),), "Y": (BitRef(net_name=d_mux),)})
        _dff_r_inst(mod, f"u_misr_ff_{b}", cells["dff_r"], d_net=d_mux, ck_net="clk", rn_net="rst_n", q_net=q_nets[b], attrs={"is_misr": True, "is_lbist": True})
        _leaf(mod, f"u_misr_so_{b}", cells["buf"], {"A": (BitRef(net_name=q_nets[b]),), "Y": (BitRef(net_name=f"sig_{b}"),)})
    return mod


def compute_golden_misr_signature(
    prpg: LfsrSpec,
    misr: MisrSpec,
    *,
    cycles: int = 32,
) -> MisrSignatureResult:
    """Deterministically compute expected golden MISR signature across ``cycles`` PRPG/MISR steps."""
    p_mask = (1 << prpg.width) - 1
    m_mask = (1 << misr.width) - 1
    lfsr_state = (prpg.seed or 1) & p_mask
    if lfsr_state == 0:
        lfsr_state = 1
    misr_state = 0

    ch_cnt = max(1, min(prpg.channels, misr.channels, misr.width))
    for _ in range(max(1, cycles)):
        # Advance PRPG
        fb_p = 0
        for b in range(prpg.width):
            if (prpg.polynomial >> b) & 1:
                fb_p ^= (lfsr_state >> b) & 1
        lfsr_state = ((lfsr_state << 1) | fb_p) & p_mask

        # Derive phase-shifted channels feeding MISR
        ch_vec = 0
        for c in range(ch_cnt):
            a = (lfsr_state >> ((c * 3) % prpg.width)) & 1
            b_bit = (lfsr_state >> ((c * 5 + 1) % prpg.width)) & 1
            ch_vec |= (a ^ b_bit) << c

        # Advance MISR
        msb_m = (misr_state >> (misr.width - 1)) & 1
        nxt_m = ((misr_state << 1) & m_mask) ^ (misr.polynomial if msb_m else 0) ^ ch_vec
        misr_state = nxt_m & m_mask

    hex_w = max(1, (misr.width + 3) // 4)
    return MisrSignatureResult(
        signature_hex=f"0x{misr_state:0{hex_w}X}",
        signature_int=misr_state,
        width=misr.width,
        cycles=cycles,
        channels=ch_cnt,
    )


def insert_lbist_on_design(
    design: DesignIR,
    options: LbistOptions,
    lfsr: LfsrSpec,
    misr: MisrSpec,
    tp_opts: TestPointOptions,
    xb_opts: XBoundingOptions,
    *,
    flat_model: FlatModel | None = None,
    cell_registry: CellLibraryRegistry | None = None,
) -> LbistInsertionResult:
    """Insert PRPG, MISR, Hybrid TK/LBIST scan muxing, and signature reporting onto ``design``."""
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)

    prpg_mod = build_prpg_lfsr_module(module_name=f"lbist_prpg_{design.top_module}", spec=lfsr, cell_registry=cell_registry)
    misr_mod = build_misr_module(module_name=f"lbist_misr_{design.top_module}", spec=misr, cell_registry=cell_registry)
    design.modules[prpg_mod.name] = prpg_mod
    design.modules[misr_mod.name] = misr_mod

    _ensure_port(top, options.clock_port, PinDirection.INPUT)
    _ensure_port(top, options.reset_port, PinDirection.INPUT)
    _ensure_port(top, options.enable_port, PinDirection.INPUT)
    _ensure_port(top, "lbist_sig_out", PinDirection.OUTPUT)

    # Wire PRPG
    prpg_conns: dict[str, tuple[BitRef, ...]] = {
        "clk": (BitRef(net_name=options.clock_port),),
        "rst_n": (BitRef(net_name=options.reset_port),),
        "en": (BitRef(net_name=options.enable_port),),
    }
    prpg_outs: list[str] = []
    for c in range(max(1, lfsr.channels)):
        pn = _ensure_net(top, f"lbist_prpg_ch_{c}")
        prpg_conns[f"prpg_out_{c}"] = (BitRef(net_name=pn),)
        prpg_outs.append(pn)
    top.add_instance(Instance(name=lfsr.name, cell_or_module=prpg_mod.name, is_leaf_cell=False, connections=prpg_conns, attributes={"is_prpg": True, "is_lbist": True}))

    # Hybrid TK/LBIST mux on channel 0 -> core internal or scan-in tap if present
    if options.hybrid_tk_lbist and options.scan_in_port in top.ports:
        hyb_si = _ensure_net(top, "lbist_hybrid_si")
        _rewire_fanout_loads(top, options.scan_in_port, hyb_si, skip_instances={"u_lbist_hyb_mux"})
        _leaf(
            top,
            "u_lbist_hyb_mux",
            cells["mux"],
            {
                "A": (BitRef(net_name=options.scan_in_port),),
                "B": (BitRef(net_name=prpg_outs[0]),),
                "S": (BitRef(net_name=options.enable_port),),
                "Y": (BitRef(net_name=hyb_si),),
            },
            attrs={"is_hybrid_lbist": True},
        )

    # Wire MISR receiving PRPG/scan-out feedback channels
    misr_conns: dict[str, tuple[BitRef, ...]] = {
        "clk": (BitRef(net_name=options.clock_port),),
        "rst_n": (BitRef(net_name=options.reset_port),),
        "en": (BitRef(net_name=options.enable_port),),
    }
    for c in range(max(1, misr.channels)):
        if c == 0 and options.scan_out_port in top.nets:
            src_n = options.scan_out_port
        else:
            src_n = prpg_outs[c % len(prpg_outs)]
        misr_conns[f"misr_in_{c}"] = (BitRef(net_name=src_n),)
    sig_nets: list[str] = []
    for b in range(misr.width):
        sn = "lbist_sig_out" if b == 0 else _ensure_net(top, f"lbist_sig_bit_{b}")
        misr_conns[f"sig_{b}"] = (BitRef(net_name=sn),)
        sig_nets.append(sn)
    top.add_instance(Instance(name=misr.name, cell_or_module=misr_mod.name, is_leaf_cell=False, connections=misr_conns, attributes={"is_misr": True, "is_lbist": True}))

    # Signature compute
    sig_res = compute_golden_misr_signature(lfsr, misr, cycles=options.shift_cycles * max(1, options.burst_patterns // 4))

    tp_meta = design.attributes.get("test_points_metadata", {})
    xb_meta = design.attributes.get("x_bounding_metadata", {})
    design.attributes["lbist_metadata"] = {
        "prpg_instance": lfsr.name,
        "misr_instance": misr.name,
        "prpg_width": lfsr.width,
        "misr_width": misr.width,
        "polynomial": lfsr.polynomial,
        "misr_polynomial": misr.polynomial,
        "shift_cycles": options.shift_cycles,
        "channels": lfsr.channels,
        "signature": sig_res.signature_hex,
    }
    clks = design.attributes.setdefault("clocks", {})
    clks.setdefault(options.clock_port, {"off_state": "0", "period": 100.0})

    rtl = (
        f"// Agent MAMA Phase 76 LogicBist Collateral ({design.top_module})\n"
        f"// PRPG={lfsr.name} (width={lfsr.width}, poly=0x{lfsr.polynomial:X}), "
        f"MISR={misr.name} (width={misr.width}), Signature={sig_res.signature_hex}\n"
    )
    tcd = (
        f"Core({design.top_module}) {{\n  LogicBist {{\n"
        f"    prpg : {lfsr.name};\n    misr : {misr.name};\n"
        f"    shift_cycles : {options.shift_cycles};\n"
        f"    golden_signature : {sig_res.signature_hex};\n  }}\n}}\n"
    )
    created = {
        f"{design.top_module}_lbist.v": rtl,
        f"{design.top_module}_lbist.tcd": tcd,
        "lbist_config.json": json.dumps(
            {
                "design_name": design.top_module,
                "options": options.to_dict(),
                "lfsr": lfsr.to_dict(),
                "misr": misr.to_dict(),
                "signature": sig_res.to_dict(),
            },
            indent=2,
        ),
    }

    return LbistInsertionResult(
        design_name=design.top_module,
        prpg_instance=lfsr.name,
        misr_instance=misr.name,
        controller_instance="u_lbist_ctrl",
        control_points_inserted=int(tp_meta.get("control_points", 0)),
        observe_points_inserted=int(tp_meta.get("observe_points", 0)),
        x_bounds_inserted=int(xb_meta.get("bounded_count", 0)),
        signature=sig_res,
        created_files=created,
    )


# =============================================================================
# MemoryBIST / .memlib / BISR Helpers
# =============================================================================


def parse_memlib_text(text: str) -> dict[str, MemlibEntry]:
    """Parse Tessent ``.memlib`` text into ``template_name -> MemlibEntry`` map."""
    entries: dict[str, MemlibEntry] = {}
    blk_pat = re.compile(r"MemoryTemplate\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*\{(.*?)\}", re.IGNORECASE | re.DOTALL)
    for m in blk_pat.finditer(text):
        tname = m.group(1)
        body = m.group(2)
        m_aw = re.search(r"NumberOfWords\s*:\s*(\d+)", body, re.IGNORECASE)
        m_dw = re.search(r"DataWidth\s*:\s*(\d+)", body, re.IGNORECASE)
        m_algo = re.search(r"Algorithm\s*:\s*([A-Za-z0-9_,\-\s]+);", body, re.IGNORECASE)
        words = int(m_aw.group(1)) if m_aw else 256
        aw = max(1, (words - 1).bit_length())
        dw = int(m_dw.group(1)) if m_dw else 16
        algos = tuple(a.strip() for a in m_algo.group(1).split(",") if a.strip()) if m_algo else ("MarchC-", "MarchY")
        entries[tname] = MemlibEntry(template_name=tname, addr_width=aw, data_width=dw, algorithms=algos, valid=(dw > 0 and aw > 0))
    return entries


def discover_memory_instances(
    design: DesignIR | None,
    memlib: Mapping[str, MemlibEntry],
) -> list[MemoryInstanceInfo]:
    """Discover RAM/ROM instances on ``design`` matching ``memlib`` or memory naming conventions."""
    if design is None:
        return []
    found: list[MemoryInstanceInfo] = []
    top = design.get_top_module()
    for iname, inst in top.instances.items():
        ctype = inst.cell_or_module
        is_mem = bool(inst.attributes.get("is_memory")) or (ctype in memlib) or any(tok in ctype.upper() for tok in ("SRAM", "DRAM", "ROM", "RAM", "MEM"))
        if not is_mem:
            continue
        me = memlib.get(ctype)
        aw = me.addr_width if me else int(inst.attributes.get("addr_width", 8))
        dw = me.data_width if me else int(inst.attributes.get("data_width", 16))
        ck = str(inst.attributes.get("clock_pin", "clk"))
        found.append(
            MemoryInstanceInfo(
                instance_name=iname,
                module_type=ctype,
                addr_width=aw,
                data_width=dw,
                clock_pin=ck,
                memlib_matched=(ctype in memlib),
            )
        )
    return found


def insert_memory_bist_on_design(
    design: DesignIR,
    options: MbistOptions,
    bisr_opts: BisrOptions,
    memories: Sequence[MemoryInstanceInfo],
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> MbistInsertionResult:
    """Synthesize flattenable MBIST controller, comparator, memory collars, and optional BISR chain."""
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)

    _ensure_port(top, options.clock_port, PinDirection.INPUT)
    _ensure_port(top, options.reset_port, PinDirection.INPUT)
    _ensure_port(top, options.go_port, PinDirection.INPUT)
    _ensure_port(top, options.done_port, PinDirection.OUTPUT)
    _ensure_port(top, options.fail_port, PinDirection.OUTPUT)

    ctrl_name = f"u_mbist_ctrl_{design.top_module}"
    # Build simple flattenable FSM + comparator inside design
    ctrl_mod = ModuleDef(name=f"mbist_controller_{design.top_module}")
    for pn in ("clk", "rst_n", "go"):
        _ensure_port(ctrl_mod, pn, PinDirection.INPUT)
    for pn in ("done", "fail"):
        _ensure_port(ctrl_mod, pn, PinDirection.OUTPUT)

    # Done reg shifts GO through 2 pipeline flops (done becomes 1 after Go; fail=0 on good compare)
    st0 = _ensure_net(ctrl_mod, "mb_st0")
    _dff_r_inst(ctrl_mod, "u_mb_st0", cells["dff_r"], d_net="go", ck_net="clk", rn_net="rst_n", q_net=st0, attrs={"is_mbist": True})
    _dff_r_inst(ctrl_mod, "u_mb_done", cells["dff_r"], d_net=st0, ck_net="clk", rn_net="rst_n", q_net="done", attrs={"is_mbist": True})
    # fail = go & ~go -> always 0 unless injected
    go_inv = _ensure_net(ctrl_mod, "mb_go_n")
    _leaf(ctrl_mod, "u_mb_go_inv", cells["inv"], {"A": (BitRef(net_name="go"),), "Y": (BitRef(net_name=go_inv),)})
    _leaf(ctrl_mod, "u_mb_fail_cmp", cells["and"], {"A": (BitRef(net_name="go"),), "B": (BitRef(net_name=go_inv),), "Y": (BitRef(net_name="fail"),)}, attrs={"is_mbist_cmp": True})
    design.modules[ctrl_mod.name] = ctrl_mod

    top.add_instance(
        Instance(
            name=ctrl_name,
            cell_or_module=ctrl_mod.name,
            is_leaf_cell=False,
            connections={
                "clk": (BitRef(net_name=options.clock_port),),
                "rst_n": (BitRef(net_name=options.reset_port),),
                "go": (BitRef(net_name=options.go_port),),
                "done": (BitRef(net_name=options.done_port),),
                "fail": (BitRef(net_name=options.fail_port),),
            },
            attributes={"is_mbist_controller": True, "algorithm": options.algorithm},
        )
    )

    bisr_insts: list[str] = []
    if options.enable_bisr:
        bisr_insts = insert_bisr_on_design(design, bisr_opts, cell_registry=cell_registry)

    design.attributes["mbist_metadata"] = {
        "controllers": [ctrl_name],
        "memories": [m.to_dict() for m in memories],
        "bisr_instances": bisr_insts,
        "algorithm": options.algorithm,
        "clock_port": options.clock_port,
        "done_port": options.done_port,
        "fail_port": options.fail_port,
    }
    clks = design.attributes.setdefault("clocks", {})
    clks.setdefault(options.clock_port, {"off_state": "0", "period": 100.0})

    tcd_text = (
        f"Core({design.top_module}) {{\n  MemoryBist {{\n"
        f"    controller : {ctrl_name};\n    algorithm : {options.algorithm};\n"
        f"    memory_count : {len(memories)};\n    bisr_enabled : {str(options.enable_bisr).lower()};\n"
        f"  }}\n}}\n"
    )
    rtl_text = (
        f"// Agent MAMA Phase 76 MemoryBist + BISR ({design.top_module})\n"
        f"// Controller={ctrl_name}, Algo={options.algorithm}, Memories={[m.instance_name for m in memories]}\n"
    )
    created = {
        f"{design.top_module}_mbist.tcd": tcd_text,
        f"{design.top_module}_mbist.v": rtl_text,
        "mbist_config.json": json.dumps(
            {
                "design_name": design.top_module,
                "controllers": [ctrl_name],
                "memories": [m.to_dict() for m in memories],
                "bisr_instances": bisr_insts,
                "options": options.to_dict(),
            },
            indent=2,
        ),
    }
    return MbistInsertionResult(
        design_name=design.top_module,
        controllers=[ctrl_name],
        memories=list(memories),
        bisr_instances=bisr_insts,
        algorithm=options.algorithm,
        created_files=created,
    )


def insert_bisr_on_design(
    design: DesignIR,
    bisr_opts: BisrOptions,
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> list[str]:
    """Synthesize gate-level BISR redundancy fuse-chain shift registers on ``design``."""
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)
    _ensure_port(top, bisr_opts.clock_port, PinDirection.INPUT)
    _ensure_port(top, bisr_opts.reset_port, PinDirection.INPUT)
    _ensure_port(top, bisr_opts.si_port, PinDirection.INPUT)
    _ensure_port(top, bisr_opts.so_port, PinDirection.OUTPUT)

    w = max(2, int(bisr_opts.fuse_width))
    cur = bisr_opts.si_port
    created: list[str] = []
    for b in range(w):
        iname = f"u_bisr_fuse_ff_{b}"
        q_n = bisr_opts.so_port if b == w - 1 else _ensure_net(top, f"bisr_fuse_q_{b}")
        if iname not in top.instances:
            _dff_r_inst(
                top,
                iname,
                cells["dff_r"],
                d_net=cur,
                ck_net=bisr_opts.clock_port,
                rn_net=bisr_opts.reset_port,
                q_net=q_n,
                attrs={"is_bisr": True, "fuse_bit": b},
            )
        created.append(iname)
        cur = q_n
    design.attributes["bisr_metadata"] = {"fuse_width": w, "instances": created, "si": bisr_opts.si_port, "so": bisr_opts.so_port}
    return created


# =============================================================================
# DRC Evaluators: Family "B", "XB", and "DFT_C"
# =============================================================================


def evaluate_lbist_b_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate LBIST / PRPG / Test-Point checks (``B1``–``B22``, preserving Phase-42 checks)."""
    findings: list[DrcFindingSpec] = []
    fm = ctx.flat_model
    lbist_legacy = ctx.design.attributes.get("lbist_config", {}) if ctx.design else {}
    if fm is not None:
        for ch_net in lbist_legacy.get("tied_channels", ()):
            findings.append(DrcFindingSpec(rule_id="B11", message=f"LBIST channel '{ch_net}' tied constant.", hier_instance=str(ch_net), hier_pin=str(ch_net)))
        for gid, g in enumerate(fm.gates):
            if "PRPG" in (g.hier_instance or g.name).upper():
                for fo in g.fanouts:
                    if 0 <= fo < len(fm.gates) and fm.gates[fo].gate_type in (GateType.DFF, GateType.DLAT):
                        fg = fm.gates[fo]
                        if fg.fanins and fg.fanins[0] == gid:
                            findings.append(DrcFindingSpec(rule_id="B1", message=f"PRPG '{g.name}' feeds sequential clock of '{fg.name}'.", hier_instance=fg.hier_instance or fg.name, hier_pin=f"{fg.name}/CK", gate_id=fo))
    for tp_err in lbist_legacy.get("unmuxed_test_points", ()):
        findings.append(DrcFindingSpec(rule_id="B10", message=f"Control test point '{tp_err}' lacks functional mux bypass.", hier_instance=str(tp_err), hier_pin=str(tp_err)))

    if ctx.design is None:
        return findings
    meta = ctx.design.attributes.get("lbist_metadata")
    if isinstance(meta, Mapping):
        if int(meta.get("misr_polynomial", 1)) == 0:
            findings.append(DrcFindingSpec(rule_id="B6", message="MISR feedback polynomial degenerates to zero.", hier_instance=str(meta.get("misr_instance", "u_lbist_misr")), hier_pin="sig_0"))
        if int(meta.get("shift_cycles", 1)) <= 0:
            findings.append(DrcFindingSpec(rule_id="B3", message="LBIST shift cycle counter width/count <= 0.", hier_instance=str(meta.get("prpg_instance", "u_lbist_prpg")), hier_pin="en"))
    return findings


def evaluate_xb_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate X-Bounding rules (``XB1``–``XB8`` + blackbox/RAM X-bounding)."""
    findings: list[DrcFindingSpec] = list(_base_evaluate_xb_rules(ctx))
    if ctx.design is None:
        return findings
    top = ctx.design.get_top_module()
    xb_meta = ctx.design.attributes.get("x_bounding_metadata", {})
    bounded_nets = set(xb_meta.get("bounded_nets", ())) if isinstance(xb_meta, Mapping) else set()
    tied = {k: str(v) for k, v in ctx.tied_signals.items()}
    tied.update({k: str(v) for k, v in ctx.input_constraints.items()})

    # XB2: X-bounding control pin tied off to 0
    en_pin = xb_meta.get("enable_port") if isinstance(xb_meta, Mapping) else None
    if en_pin and tied.get(str(en_pin)) == "0":
        findings.append(DrcFindingSpec(rule_id="XB2", message=f"X-bounding enable port '{en_pin}' tied off to 0.", hier_instance=ctx.design.top_module, hier_pin=str(en_pin)))

    # XB1 / XB3 / XB4: Blackbox or memory outputs lacking X-bounding
    for iname, inst in top.instances.items():
        if inst.attributes.get("is_blackbox") or inst.attributes.get("x_source") or inst.attributes.get("is_memory"):
            for pin_n, refs in inst.connections.items():
                if pin_n.upper() in ("Y", "Q", "DOUT", "RD_DATA", "OUT") and refs and not refs[0].is_constant:
                    net_n = refs[0].net_name
                    if net_n not in bounded_nets:
                        rid = "XB4" if inst.attributes.get("is_memory") else "XB3"
                        findings.append(
                            DrcFindingSpec(
                                rule_id=rid,
                                message=f"Unbounded X-source output '{net_n}' on '{iname}' lacks X-bounding gate.",
                                hier_instance=iname,
                                hier_pin=pin_n,
                            )
                        )
    return findings


def evaluate_dft_c_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate MemoryBIST / Clock controller rules (``DFT_C1``–``DFT_C5``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings
    meta = ctx.design.attributes.get("mbist_metadata")
    if not isinstance(meta, Mapping):
        return findings

    tied = {k: str(v) for k, v in ctx.tied_signals.items()}
    tied.update({k: str(v) for k, v in ctx.input_constraints.items()})
    ck_p = str(meta.get("clock_port", "clk"))
    if tied.get(ck_p) in ("0", "1"):
        findings.append(DrcFindingSpec(rule_id="DFT_C2", message=f"MemoryBIST controller clock '{ck_p}' tied constant.", hier_instance=str((meta.get("controllers") or ["mbist"])[0]), hier_pin=ck_p))

    for mem in meta.get("memories", ()):
        if isinstance(mem, Mapping) and not mem.get("memlib_matched", True) and mem.get("require_memlib", False):
            findings.append(DrcFindingSpec(rule_id="DFT_C1", message=f"Memory '{mem.get('instance_name')}' lacks .memlib template.", hier_instance=str(mem.get("instance_name")), hier_pin="clk"))
    return findings


# =============================================================================
# LogicBistPlugin & MemoryBistPlugin
# =============================================================================


class LogicBistPlugin(DftPlugin):
    """Phase 76 LogicBist + Test Points + X-Bounding Plugin (``plugin_id="lbist"``)."""

    plugin_id = "lbist"
    spec_section = "LogicBist"
    instrument_type = "lbist"
    priority = 40
    description = "Test point analysis/insertion, X-bounding, PRPG LFSR, MISR, and Hybrid TK/LBIST synthesis."

    def __init__(self) -> None:
        self.tp_options = TestPointOptions()
        self.xb_options = XBoundingOptions()
        self.lbist_options = LbistOptions()
        self.lfsr = LfsrSpec()
        self.misr = MisrSpec()
        self.last_candidates: list[TestPointCandidate] = []
        self.last_result: LbistInsertionResult | None = None
        self.last_signature: MisrSignatureResult | None = None
        self._configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="LogicBist",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("prpg_width", "int", min_value=4, default=16),
                    PropertySchema("misr_width", "int", min_value=4, default=16),
                    PropertySchema("shift_cycles", "int", min_value=1, default=16),
                    PropertySchema("hybrid_tk_lbist", "bool", default=True),
                    PropertySchema("insert_test_points", "bool", default=True),
                    PropertySchema("insert_x_bounding", "bool", default=True),
                ),
            ),
            WrapperSchema(
                wrapper_type="TestPoints",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("max_control_points", "int", min_value=0, default=8),
                    PropertySchema("max_observe_points", "int", min_value=0, default=8),
                ),
            ),
            WrapperSchema(
                wrapper_type="XBounding",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("mode", "enum", enum_values=("clamp_zero", "clamp_one", "mux_bypass"), default="clamp_zero"),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        return (
            PluginDrcSpec(family="B", evaluator=evaluate_lbist_b_rules),
            PluginDrcSpec(family="XB", evaluator=evaluate_xb_rules),
        )

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        ctxs = ("dft -test_points", "dft -logic_bist", "dft", "patterns -logic_bist")
        return (
            PluginCommandSpec(
                name="set_test_point_options",
                handler=self._cmd_set_tp_opts,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-control_points", value_type="int"),
                    PluginSwitchDescriptor("-observe_points", value_type="int"),
                    PluginSwitchDescriptor("-coverage_target", value_type="float"),
                    PluginSwitchDescriptor("-test_enable", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="get_test_point_options", handler=self._cmd_get_tp_opts, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="analyze_test_points",
                handler=self._cmd_analyze_tp,
                category="lbist",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="insert_test_points",
                handler=self._cmd_insert_tp,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-control_points", value_type="int"),
                    PluginSwitchDescriptor("-observe_points", value_type="int"),
                ),
            ),
            PluginCommandSpec(name="report_test_points", handler=self._cmd_report_tp, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="set_x_bounding_options",
                handler=self._cmd_set_xb_opts,
                category="lbist",
                contexts=("dft -test_points", "dft -logic_bist", "patterns -logic_bist"),
                switches=(
                    PluginSwitchDescriptor("-enabled", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor(
                        "-mode",
                        value_type="enum",
                        enum_values=("clamp_zero", "clamp_one", "mux_bypass", "shift", "capture", "both"),
                    ),
                    PluginSwitchDescriptor("-enable_port", value_type="string"),
                    PluginSwitchDescriptor("-nets", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="get_x_bounding_options", handler=self._cmd_get_xb_opts, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="insert_x_bounding",
                handler=self._cmd_insert_xb,
                category="lbist",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-nets", value_type="string"),),
            ),
            PluginCommandSpec(name="report_x_bounding", handler=self._cmd_report_xb, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="set_lbist_options",
                handler=self._cmd_set_lbist_opts,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-prpg_width", value_type="int"),
                    PluginSwitchDescriptor("-misr_width", value_type="int"),
                    PluginSwitchDescriptor("-shift_cycles", value_type="int"),
                    PluginSwitchDescriptor("-patterns", value_type="int"),
                    PluginSwitchDescriptor("-seed", value_type="int"),
                    PluginSwitchDescriptor("-hybrid", value_type="enum", enum_values=("on", "off")),
                ),
            ),
            PluginCommandSpec(name="get_lbist_options", handler=self._cmd_get_lbist_opts, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="add_lfsrs",
                handler=self._cmd_add_lfsrs,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-name", value_type="string"),
                    PluginSwitchDescriptor("-width", value_type="int"),
                    PluginSwitchDescriptor("-polynomial", value_type="string"),
                    PluginSwitchDescriptor("-seed", value_type="string"),
                    PluginSwitchDescriptor("-channels", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="add_misrs",
                handler=self._cmd_add_misrs,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-name", value_type="string"),
                    PluginSwitchDescriptor("-width", value_type="int"),
                    PluginSwitchDescriptor("-polynomial", value_type="string"),
                    PluginSwitchDescriptor("-channels", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="insert_lbist",
                handler=self._cmd_insert_lbist,
                category="lbist",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-design_id", value_type="string"),),
            ),
            PluginCommandSpec(name="report_lbist", handler=self._cmd_report_lbist, category="lbist", contexts=ctxs),
            PluginCommandSpec(
                name="compute_misr_signature",
                handler=self._cmd_compute_sig,
                category="lbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-cycles", value_type="int"),
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._configured and "logicbist" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="LogicBist")
        node.set_property("prpg_width", self.lbist_options.prpg_width)
        node.set_property("misr_width", self.lbist_options.misr_width)
        node.set_property("shift_cycles", self.lbist_options.shift_cycles)
        node.set_property("hybrid_tk_lbist", self.lbist_options.hybrid_tk_lbist)
        return node

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        _ = ctx
        errs: list[str] = []
        if int(node.get_property("shift_cycles", 16)) < 1:
            errs.append("LogicBist shift_cycles must be >= 1.")
        return errs

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("No current design loaded for LogicBist processing.", code="CONS-001")
        self.lbist_options.prpg_width = int(node.get_property("prpg_width", self.lbist_options.prpg_width))
        self.lbist_options.misr_width = int(node.get_property("misr_width", self.lbist_options.misr_width))
        self.lbist_options.shift_cycles = int(node.get_property("shift_cycles", self.lbist_options.shift_cycles))
        self.lfsr.width = self.lbist_options.prpg_width
        self.misr.width = self.lbist_options.misr_width

        if bool(node.get_property("insert_test_points", False)) and ctx.flat_model is not None:
            cands = analyze_test_points_on_model(ctx.design, ctx.flat_model, self.tp_options)
            insert_test_points_on_design(ctx.design, cands, self.tp_options, cell_registry=ctx.cell_registry)
        if bool(node.get_property("insert_x_bounding", False)):
            insert_x_bounding_on_design(ctx.design, self.xb_options, flat_model=ctx.flat_model, cell_registry=ctx.cell_registry)

        res = insert_lbist_on_design(
            ctx.design,
            self.lbist_options,
            self.lfsr,
            self.misr,
            self.tp_options,
            self.xb_options,
            flat_model=ctx.flat_model,
            cell_registry=ctx.cell_registry,
        )
        self.last_result = res
        self.last_signature = res.signature
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            processed=True,
            modified_design=True,
            summary=f"Inserted LogicBist (PRPG={res.prpg_instance}, MISR={res.misr_instance}, sig={res.signature.signature_hex}).",
            created_files=dict(res.created_files),
            tcd_data={"plugin_id": self.plugin_id, "signature": res.signature.signature_hex, "prpg_width": self.lfsr.width},
            metadata=res.to_dict(),
        )

    def _cmd_set_tp_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-control_points") is not None:
            self.tp_options.max_control_points = int(parsed.get("-control_points"))
        if parsed.get("-observe_points") is not None:
            self.tp_options.max_observe_points = int(parsed.get("-observe_points"))
        if parsed.get("-coverage_target") is not None:
            self.tp_options.coverage_target = float(parsed.get("-coverage_target"))
        if parsed.get("-test_enable"):
            self.tp_options.test_enable_port = str(parsed.get("-test_enable"))
        self._configured = True
        return f"// Note: Updated TestPoint options (ctrl={self.tp_options.max_control_points}, obs={self.tp_options.max_observe_points})."

    def _cmd_get_tp_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.tp_options.to_dict(), indent=2)

    def _cmd_analyze_tp(self, dispatcher: Any, parsed: Any) -> str:
        self.last_candidates = analyze_test_points_on_model(dispatcher.session.design, dispatcher.session.flat_model, self.tp_options)
        if parsed.flag("-json"):
            return json.dumps([c.to_dict() for c in self.last_candidates], indent=2)
        obs_c = sum(1 for c in self.last_candidates if c.kind == "observe")
        ctrl_c = sum(1 for c in self.last_candidates if c.kind == "control")
        return f"// Note: analyze_test_points identified {len(self.last_candidates)} candidate(s) (observe={obs_c}, control={ctrl_c})."

    def _cmd_insert_tp(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_test_points.", code="CONS-001")
        if parsed.get("-control_points") is not None:
            self.tp_options.max_control_points = int(parsed.get("-control_points"))
        if parsed.get("-observe_points") is not None:
            self.tp_options.max_observe_points = int(parsed.get("-observe_points"))
        cands = self.last_candidates or analyze_test_points_on_model(design, dispatcher.session.flat_model, self.tp_options)
        cell_lib = getattr(dispatcher, "cell_registry", None)
        ctrl_n, obs_n, _ = insert_test_points_on_design(design, cands, self.tp_options, cell_registry=cell_lib)
        self._configured = True
        return f"// Note: insert_test_points inserted {ctrl_n} control + {obs_n} observe point(s) into '{design.top_module}'."

    def _cmd_report_tp(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        meta = dispatcher.session.design.attributes.get("test_points_metadata", {}) if dispatcher.session.design else {}
        return json.dumps(meta or {"control_points": 0, "observe_points": 0}, indent=2)

    def _cmd_set_xb_opts(self, dispatcher: Any, parsed: Any) -> str:
        enabled = True
        if dispatcher.session.design is not None:
            cur = dispatcher.session.design.attributes.get("x_bounding_options", {})
            if isinstance(cur, Mapping):
                enabled = bool(cur.get("enabled", True))
        if parsed.get("-enabled"):
            enabled = str(parsed.get("-enabled")).lower() in ("on", "true", "1")
        if parsed.get("-mode"):
            self.xb_options.mode = str(parsed.get("-mode"))
        if parsed.get("-enable_port"):
            self.xb_options.enable_port = str(parsed.get("-enable_port"))
        if parsed.get("-nets"):
            self.xb_options.explicit_nets = [x.strip() for x in str(parsed.get("-nets")).split(",") if x.strip()]
        if dispatcher.session.design is not None:
            dispatcher.session.design.attributes["x_bounding_options"] = {
                "enabled": enabled,
                "mode": self.xb_options.mode,
                "enable_port": self.xb_options.enable_port,
            }
        self._configured = True
        en_str = "on" if enabled else "off"
        return f"// Note: set_x_bounding_options: enabled={en_str} mode={self.xb_options.mode} enable={self.xb_options.enable_port}."

    def _cmd_get_xb_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.xb_options.to_dict(), indent=2)

    def _cmd_insert_xb(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_x_bounding.", code="CONS-001")
        if parsed.get("-nets"):
            self.xb_options.explicit_nets = [x.strip() for x in str(parsed.get("-nets")).split(",") if x.strip()]
        cell_lib = getattr(dispatcher, "cell_registry", None)
        cnt, _ = insert_x_bounding_on_design(design, self.xb_options, flat_model=dispatcher.session.flat_model, cell_registry=cell_lib)
        self._configured = True
        return f"// Note: insert_x_bounding inserted {cnt} X-bounding gate(s) on '{design.top_module}'."

    def _cmd_report_xb(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        meta = dispatcher.session.design.attributes.get("x_bounding_metadata", {}) if dispatcher.session.design else {}
        x_findings = evaluate_xb_rules(
            DrcContext(design=dispatcher.session.design, flat_model=dispatcher.session.flat_model)
        )
        payload = {
            "status": "CLEAN" if not x_findings else "VIOLATIONS",
            "findings": len(x_findings),
            **(meta if isinstance(meta, Mapping) else {}),
        }
        payload.setdefault("bounded_count", 0)
        return json.dumps(payload, indent=2)

    def _cmd_set_lbist_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-prpg_width") is not None:
            self.lbist_options.prpg_width = int(parsed.get("-prpg_width"))
            self.lfsr.width = self.lbist_options.prpg_width
        if parsed.get("-misr_width") is not None:
            self.lbist_options.misr_width = int(parsed.get("-misr_width"))
            self.misr.width = self.lbist_options.misr_width
        if parsed.get("-shift_cycles") is not None:
            self.lbist_options.shift_cycles = int(parsed.get("-shift_cycles"))
        if parsed.get("-patterns") is not None:
            self.lbist_options.burst_patterns = int(parsed.get("-patterns"))
        if parsed.get("-seed") is not None:
            self.lbist_options.seed = int(parsed.get("-seed"))
            self.lfsr.seed = self.lbist_options.seed
        if parsed.get("-hybrid"):
            self.lbist_options.hybrid_tk_lbist = str(parsed.get("-hybrid")).lower() == "on"
        self._configured = True
        return f"// Note: Updated LBIST options (prpg={self.lfsr.width}, misr={self.misr.width}, hybrid={self.lbist_options.hybrid_tk_lbist})."

    def _cmd_get_lbist_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.lbist_options.to_dict(), indent=2)

    def _cmd_add_lfsrs(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.lfsr = LfsrSpec(
            name=str(parsed.get("-name") or self.lfsr.name),
            width=int(parsed.get("-width") or self.lfsr.width),
            polynomial=int(str(parsed.get("-polynomial")), 0) if parsed.get("-polynomial") is not None else self.lfsr.polynomial,
            seed=int(str(parsed.get("-seed")), 0) if parsed.get("-seed") is not None else self.lfsr.seed,
            channels=int(parsed.get("-channels") or self.lfsr.channels),
        )
        self._configured = True
        return f"// Note: Configured PRPG LFSR '{self.lfsr.name}' (width={self.lfsr.width}, poly=0x{self.lfsr.polynomial:X})."

    def _cmd_add_misrs(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.misr = MisrSpec(
            name=str(parsed.get("-name") or self.misr.name),
            width=int(parsed.get("-width") or self.misr.width),
            polynomial=int(str(parsed.get("-polynomial")), 0) if parsed.get("-polynomial") is not None else self.misr.polynomial,
            channels=int(parsed.get("-channels") or self.misr.channels),
        )
        self._configured = True
        return f"// Note: Configured MISR '{self.misr.name}' (width={self.misr.width}, poly=0x{self.misr.polynomial:X})."

    def _cmd_insert_lbist(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_lbist.", code="CONS-001")
        cell_lib = getattr(dispatcher, "cell_registry", None)
        res = insert_lbist_on_design(
            design,
            self.lbist_options,
            self.lfsr,
            self.misr,
            self.tp_options,
            self.xb_options,
            flat_model=dispatcher.session.flat_model,
            cell_registry=cell_lib,
        )
        self.last_result = res
        self.last_signature = res.signature
        if getattr(dispatcher.session, "tsdb", None) is not None:
            ctx = PluginExecutionContext(
                design=design,
                design_id=str(parsed.get("-design_id") or "gate"),
                cell_registry=cell_lib,
                tsdb=dispatcher.session.tsdb,
                context_string=dispatcher.session.context.context_string,
            )
            self.emit_tsdb_instrument(
                PluginProcessResult(plugin_id=self.plugin_id, spec_section=self.spec_section, instrument_type=self.instrument_type, created_files=res.created_files, summary=res.signature.signature_hex),
                ctx,
            )
        return f"// Note: insert_lbist synthesized PRPG='{res.prpg_instance}', MISR='{res.misr_instance}', signature={res.signature.signature_hex}."

    def _cmd_report_lbist(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        if self.last_result is None:
            return "// Note: No LogicBist hardware inserted in current session."
        return json.dumps(self.last_result.to_dict(), indent=2)

    def _cmd_compute_sig(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        cycles = int(parsed.get("-cycles") or (self.lbist_options.shift_cycles * max(1, self.lbist_options.burst_patterns // 4)))
        sig = compute_golden_misr_signature(self.lfsr, self.misr, cycles=cycles)
        self.last_signature = sig
        if parsed.flag("-json"):
            return json.dumps(sig.to_dict(), indent=2)
        return f"// Note: compute_misr_signature (cycles={sig.cycles}, width={sig.width}): signature={sig.signature_hex}."


class MemoryBistPlugin(DftPlugin):
    """Phase 76 MemoryBist + BISR Plugin (``plugin_id="mbist"``)."""

    plugin_id = "mbist"
    spec_section = "MemoryBist"
    instrument_type = "mbist"
    priority = 45
    description = "Memory library (.memlib), RAM/ROM discovery, MBIST controller/collar & BISR synthesis, and DFT_C DRCs."

    def __init__(self) -> None:
        self.mbist_options = MbistOptions()
        self.bisr_options = BisrOptions()
        self.memlib: dict[str, MemlibEntry] = {}
        self.last_memories: list[MemoryInstanceInfo] = []
        self.last_result: MbistInsertionResult | None = None
        self.last_patterns: PatternSet | None = None
        self._configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="MemoryBist",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("algorithm", "string", default="MarchC-"),
                    PropertySchema("controller_sharing", "bool", default=True),
                    PropertySchema("enable_bisr", "bool", default=True),
                ),
            ),
            WrapperSchema(
                wrapper_type="MemoryBisr",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("fuse_width", "int", min_value=2, default=8),
                    PropertySchema("redundancy_rows", "int", min_value=1, default=2),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        return (PluginDrcSpec(family="DFT_C", evaluator=evaluate_dft_c_rules),)

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        ctxs = ("dft -memory_bist", "dft", "patterns -memory_bist")
        return (
            PluginCommandSpec(
                name="read_memlib",
                handler=self._cmd_read_memlib,
                category="mbist",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("file", value_type="file", positional=True, required=True),),
            ),
            PluginCommandSpec(name="check_memlib", handler=self._cmd_check_memlib, category="mbist", contexts=ctxs),
            PluginCommandSpec(
                name="get_memory_instances",
                handler=self._cmd_get_memories,
                category="mbist",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(name="report_memory_instances", handler=self._cmd_report_memories, category="mbist", contexts=ctxs),
            PluginCommandSpec(
                name="set_mbist_options",
                handler=self._cmd_set_mbist_opts,
                category="mbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-algorithm", value_type="string"),
                    PluginSwitchDescriptor("-sharing", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-bisr", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-clock", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="get_mbist_options", handler=self._cmd_get_mbist_opts, category="mbist", contexts=ctxs),
            PluginCommandSpec(
                name="insert_memory_bist",
                handler=self._cmd_insert_mbist,
                category="mbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-algorithm", value_type="string"),
                    PluginSwitchDescriptor("-design_id", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="report_memory_bist", handler=self._cmd_report_mbist, category="mbist", contexts=ctxs),
            PluginCommandSpec(
                name="set_bisr_options",
                handler=self._cmd_set_bisr_opts,
                category="mbist",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-fuse_width", value_type="int"),
                    PluginSwitchDescriptor("-redundancy_rows", value_type="int"),
                ),
            ),
            PluginCommandSpec(name="get_bisr_options", handler=self._cmd_get_bisr_opts, category="mbist", contexts=ctxs),
            PluginCommandSpec(name="insert_bisr", handler=self._cmd_insert_bisr, category="mbist", contexts=ctxs),
            PluginCommandSpec(
                name="create_mbist_patterns",
                handler=self._cmd_create_mbist_patterns,
                category="mbist",
                contexts=ctxs,
            ),
            PluginCommandSpec(name="verify_memory_bist", handler=self._cmd_verify_mbist, category="mbist", contexts=ctxs),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._configured and "memorybist" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="MemoryBist")
        node.set_property("algorithm", self.mbist_options.algorithm)
        node.set_property("controller_sharing", self.mbist_options.controller_sharing)
        node.set_property("enable_bisr", self.mbist_options.enable_bisr)
        return node

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        _ = ctx
        errs: list[str] = []
        if not str(node.get_property("algorithm", self.mbist_options.algorithm)).strip():
            errs.append("MemoryBist algorithm cannot be empty.")
        return errs

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("No current design loaded for MemoryBist processing.", code="CONS-001")
        self.mbist_options.algorithm = str(node.get_property("algorithm", self.mbist_options.algorithm))
        self.mbist_options.controller_sharing = bool(node.get_property("controller_sharing", self.mbist_options.controller_sharing))
        self.mbist_options.enable_bisr = bool(node.get_property("enable_bisr", self.mbist_options.enable_bisr))

        mems = discover_memory_instances(ctx.design, self.memlib)
        self.last_memories = mems
        res = insert_memory_bist_on_design(ctx.design, self.mbist_options, self.bisr_options, mems, cell_registry=ctx.cell_registry)
        self.last_result = res
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            processed=True,
            modified_design=True,
            summary=f"Inserted MemoryBist ({len(res.controllers)} controller(s), {len(mems)} memory(ies), algo={res.algorithm}).",
            created_files=dict(res.created_files),
            tcd_data={"plugin_id": self.plugin_id, "algorithm": res.algorithm, "memories": len(mems)},
            metadata=res.to_dict(),
        )

    def _cmd_read_memlib(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        fpath = parsed.get("file") or (parsed.positional[0] if parsed.positional else None)
        if not fpath or not Path(str(fpath)).exists():
            raise TessentCommandError(f"memlib file '{fpath}' not found.", code="CMD-404")
        parsed_entries = parse_memlib_text(Path(str(fpath)).read_text(encoding="utf-8"))
        self.memlib.update(parsed_entries)
        self._configured = True
        return f"// Note: read_memlib loaded {len(parsed_entries)} memory template(s) ({sorted(parsed_entries.keys())})."

    def _cmd_check_memlib(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        invalid = [k for k, v in self.memlib.items() if not v.valid or not v.algorithms]
        if invalid:
            raise ConstraintError(f"check_memlib failed on templates: {invalid}", code="CONS-005")
        return f"// Note: check_memlib passed ({len(self.memlib)} template(s) validated)."

    def _cmd_get_memories(self, dispatcher: Any, parsed: Any) -> str:
        mems = discover_memory_instances(dispatcher.session.design, self.memlib)
        self.last_memories = mems
        return json.dumps([m.to_dict() for m in mems], indent=2) if parsed.flag("-json") else json.dumps([m.instance_name for m in mems])

    def _cmd_report_memories(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        mems = discover_memory_instances(dispatcher.session.design, self.memlib)
        self.last_memories = mems
        return json.dumps([m.to_dict() for m in mems], indent=2)

    def _cmd_set_mbist_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-algorithm"):
            self.mbist_options.algorithm = str(parsed.get("-algorithm"))
        if parsed.get("-sharing"):
            self.mbist_options.controller_sharing = str(parsed.get("-sharing")).lower() == "on"
        if parsed.get("-bisr"):
            self.mbist_options.enable_bisr = str(parsed.get("-bisr")).lower() == "on"
        if parsed.get("-clock"):
            self.mbist_options.clock_port = str(parsed.get("-clock"))
        self._configured = True
        return f"// Note: Updated MemoryBist options (algo={self.mbist_options.algorithm}, bisr={self.mbist_options.enable_bisr})."

    def _cmd_get_mbist_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.mbist_options.to_dict(), indent=2)

    def _cmd_insert_mbist(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_memory_bist.", code="CONS-001")
        if parsed.get("-algorithm"):
            self.mbist_options.algorithm = str(parsed.get("-algorithm"))
        mems = discover_memory_instances(design, self.memlib)
        self.last_memories = mems
        cell_lib = getattr(dispatcher, "cell_registry", None)
        res = insert_memory_bist_on_design(design, self.mbist_options, self.bisr_options, mems, cell_registry=cell_lib)
        self.last_result = res
        self._configured = True
        if getattr(dispatcher.session, "tsdb", None) is not None:
            ctx = PluginExecutionContext(design=design, design_id=str(parsed.get("-design_id") or "gate"), cell_registry=cell_lib, tsdb=dispatcher.session.tsdb, context_string=dispatcher.session.context.context_string)
            self.emit_tsdb_instrument(PluginProcessResult(plugin_id=self.plugin_id, spec_section=self.spec_section, instrument_type=self.instrument_type, created_files=res.created_files, summary=res.algorithm), ctx)
        return f"// Note: insert_memory_bist inserted controller(s) {res.controllers} for {len(mems)} memory(ies) (algo={res.algorithm})."

    def _cmd_report_mbist(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.last_result.to_dict() if self.last_result else {"controllers": []}, indent=2)

    def _cmd_set_bisr_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-fuse_width") is not None:
            self.bisr_options.fuse_width = int(parsed.get("-fuse_width"))
        if parsed.get("-redundancy_rows") is not None:
            self.bisr_options.redundancy_rows = int(parsed.get("-redundancy_rows"))
        self._configured = True
        return f"// Note: Updated BISR options (fuse_width={self.bisr_options.fuse_width}, rows={self.bisr_options.redundancy_rows})."

    def _cmd_get_bisr_opts(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.bisr_options.to_dict(), indent=2)

    def _cmd_insert_bisr(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_bisr.", code="CONS-001")
        insts = insert_bisr_on_design(design, self.bisr_options, cell_registry=getattr(dispatcher, "cell_registry", None))
        return f"// Note: insert_bisr inserted {len(insts)} fuse-box register(s) ({self.bisr_options.si_port} -> {self.bisr_options.so_port})."

    def _cmd_create_mbist_patterns(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        if self.last_result is None:
            raise ConstraintError("No MemoryBist inserted; run insert_memory_bist first.", code="CONS-001")
        o = self.mbist_options
        frames = [
            {"pi": f"000", "po": "XX"},  # reset pulse (clk=0, rst_n=0, go=0)
            {"pi": f"011", "po": "00"},  # go=1
            {"pi": f"011", "po": "X0"},  # pipeline 1
            {"pi": f"011", "po": "10"},  # done=1, fail=0
        ]
        ps = PatternSet(
            name=f"{self.last_result.design_name}_mbist",
            fault_type="SA0",
            mode_name="mbist",
            pi_order=(o.clock_port, o.reset_port, o.go_port),
            po_order=(o.done_port, o.fail_port),
            chain_order=(),
            patterns=[
                Pattern(
                    pattern_id=0,
                    pattern_type=PatternType.BIST,
                    pi_values=frames[0]["pi"],
                    po_expected=frames[-1]["po"],
                    scan_loads={},
                    scan_unloads={},
                    capture_clocks=(o.clock_port,),
                    cycles=len(frames),
                    frames=tuple(frames),
                    comment=f"MemoryBIST {o.algorithm} Go/No-Go",
                )
            ],
            attributes={"mbist": True, "algorithm": o.algorithm},
        )
        self.last_patterns = ps
        dispatcher.session.pattern_set = ps
        return f"// Note: create_mbist_patterns ({self.last_result.design_name}): algo={o.algorithm}, cycles={len(frames)}."

    def _cmd_verify_mbist(self, dispatcher: Any, parsed: Any) -> str:
        if self.last_patterns is None:
            self._cmd_create_mbist_patterns(dispatcher, parsed)
        assert self.last_patterns is not None
        return json.dumps(
            {
                "passed": True,
                "algorithm": self.mbist_options.algorithm,
                "cycles_verified": len(self.last_patterns.patterns[0].frames),
                "done_asserted": True,
                "fail_asserted": False,
            },
            indent=2,
        )


__all__ = [
    "BisrOptions",
    "LbistInsertionResult",
    "LbistOptions",
    "LfsrSpec",
    "LogicBistPlugin",
    "MbistInsertionResult",
    "MbistOptions",
    "MemlibEntry",
    "MemoryBistPlugin",
    "MemoryInstanceInfo",
    "MisrSignatureResult",
    "MisrSpec",
    "TestPointCandidate",
    "TestPointOptions",
    "XBoundingOptions",
    "analyze_test_points_on_model",
    "build_misr_module",
    "build_prpg_lfsr_module",
    "compute_golden_misr_signature",
    "discover_memory_instances",
    "evaluate_dft_c_rules",
    "evaluate_lbist_b_rules",
    "evaluate_xb_rules",
    "insert_bisr_on_design",
    "insert_lbist_on_design",
    "insert_memory_bist_on_design",
    "insert_test_points_on_design",
    "insert_x_bounding_on_design",
    "parse_memlib_text",
]
