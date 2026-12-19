"""Stage H Fault List Generator, Structural Collapsing & I/O Manager (Phase 51, M065).

Strictly **Layer 2** (``agent_mama/atpg/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), and Layer 1 (``agent_mama.core``).
Must not import sibling Layer 2 packages (``dft``, ``sim``) or higher layers
(``shell``, ``agents``, ``ui``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import csv
import gzip
import io
from pathlib import Path
import random
from typing import Any, Iterable, Mapping, Sequence

from agent_mama.core.models import (
    DesignIR,
    Fault,
    FaultClass,
    FaultStatistics,
    FaultType,
    FlatGate,
    FlatModel,
    GateType,
    ScanMode,
)
from agent_mama.errors import TessentCommandError


VALID_FAULT_MODELS: frozenset[str] = frozenset({"stuck", "transition", "toggle", "iddq"})
VALID_FAULT_MODES: frozenset[str] = frozenset({"full", "collapsed"})
_PORT_LIKE_GATES: frozenset[GateType] = frozenset({GateType.PI, GateType.PO})
_OBSERVABLE_SINKS: frozenset[GateType] = frozenset({GateType.PO, GateType.DFF, GateType.DLAT, GateType.RAM})


# =============================================================================
# Configuration & Diagnostic Models
# =============================================================================


@dataclass(slots=True)
class NofaultSpec:
    """Exclusion rule registered by ``add_nofaults``."""

    target: str
    stuck_only: str | None = None  # "0", "1", or None for all fault types

    def __post_init__(self) -> None:
        self.target = self.target.strip()
        if not self.target:
            raise TessentCommandError("add_nofaults target cannot be empty.", code="CMD-005")
        if self.stuck_only is not None:
            s = str(self.stuck_only).strip()
            if s not in ("0", "1"):
                raise TessentCommandError(
                    f"Invalid -stuck value '{self.stuck_only}'; expected '0' or '1'.",
                    code="CMD-005",
                )
            self.stuck_only = s

    def matches(self, *, hier_pin: str, hier_instance: str | None, cell_name: str | None, fault_type: FaultType) -> bool:
        if self.stuck_only is not None:
            if self.stuck_only == "0" and fault_type not in (FaultType.SA0, FaultType.STR):
                return False
            if self.stuck_only == "1" and fault_type not in (FaultType.SA1, FaultType.STF):
                return False

        tgt = self.target
        if hier_pin == tgt:
            return True
        if hier_instance:
            if hier_instance == tgt or hier_instance.startswith(f"{tgt}/"):
                return True
        if cell_name and cell_name == tgt:
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FaultSamplingOptions:
    """Statistical fault sampling settings (``set_fault_sampling``)."""

    percentage: float = 100.0
    seed: int = 1

    def __post_init__(self) -> None:
        self.percentage = float(self.percentage)
        self.seed = int(self.seed)
        if not (0.0 < self.percentage <= 100.0):
            raise TessentCommandError(
                f"Invalid fault sampling percentage '{self.percentage}'; must satisfy 0 < p <= 100.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FaultManagerOptions:
    """Configuration options controlling fault list generation & collapsing."""

    fault_type: str = "stuck"  # stuck | transition | toggle | iddq
    fault_mode: str = "collapsed"  # full | collapsed
    sampling: FaultSamplingOptions = field(default_factory=FaultSamplingOptions)
    collapse_stem_wires: bool = True

    def __post_init__(self) -> None:
        self.fault_type = self.fault_type.strip().lower()
        self.fault_mode = self.fault_mode.strip().lower()
        if self.fault_type not in VALID_FAULT_MODELS:
            raise TessentCommandError(
                f"Invalid fault type '{self.fault_type}'; expected one of {sorted(VALID_FAULT_MODELS)}.",
                code="CMD-005",
            )
        if self.fault_mode not in VALID_FAULT_MODES:
            raise TessentCommandError(
                f"Invalid fault mode '{self.fault_mode}'; expected one of {sorted(VALID_FAULT_MODES)}.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "fault_type": self.fault_type,
            "fault_mode": self.fault_mode,
            "sampling": self.sampling.to_dict(),
            "collapse_stem_wires": self.collapse_stem_wires,
        }


@dataclass(frozen=True, slots=True)
class CollapseGroup:
    """Equivalence class record mapping representative ``fault_id`` to collapsed members."""

    fault_id: int
    representative_pin: str
    fault_type: FaultType
    member_pins: tuple[str, ...]

    @property
    def equivalent_count(self) -> int:
        return len(self.member_pins)


@dataclass(slots=True)
class FaultGenerationReport:
    """Summary of generated, collapsed, excluded, and pre-classified faults."""

    fault_type: str
    fault_mode: str
    uncollapsed_total: int
    active_site_count: int
    total_weighted_faults: int
    excluded_nofaults: int
    sampled_out: int
    preclassified_counts: dict[str, int] = field(default_factory=dict)
    collapse_groups: list[CollapseGroup] = field(default_factory=list)

    def format_summary(self) -> str:
        pre = ", ".join(f"{k}={v}" for k, v in sorted(self.preclassified_counts.items())) or "none"
        return (
            f"create_faults ({self.fault_type}/{self.fault_mode}): "
            f"sites={self.active_site_count}, weighted={self.total_weighted_faults}, "
            f"uncollapsed={self.uncollapsed_total}, nofault_excluded={self.excluded_nofaults}, "
            f"sampled_out={self.sampled_out}, preclassified=[{pre}]"
        )


@dataclass(slots=True)
class FaultListCompareResult:
    """Difference between two fault lists (``compare_fault_lists``)."""

    added: list[tuple[str, str, str]] = field(default_factory=list)
    removed: list[tuple[str, str, str]] = field(default_factory=list)
    class_changed: list[tuple[str, str, str, str]] = field(default_factory=list)
    identical_count: int = 0

    def format_report(self) -> str:
        lines = [
            f"// Fault List Comparison: identical={self.identical_count}, "
            f"added={len(self.added)}, removed={len(self.removed)}, class_changed={len(self.class_changed)}"
        ]
        for pin, ftype, fcls in self.added[:20]:
            lines.append(f"  + {pin} {ftype} {fcls}")
        for pin, ftype, fcls in self.removed[:20]:
            lines.append(f"  - {pin} {ftype} {fcls}")
        for pin, ftype, old_c, new_c in self.class_changed[:20]:
            lines.append(f"  ~ {pin} {ftype}: {old_c} -> {new_c}")
        return "\n".join(lines)


# =============================================================================
# Internal Pin & Equivalence Helpers
# =============================================================================


@dataclass(frozen=True, slots=True)
class _RawSite:
    gate_id: int
    pin_index: int  # -1 for output, >= 0 for input fanin position
    hier_pin: str
    hier_instance: str | None
    cell_name: str | None
    fault_type: FaultType


def _types_for_model(model: str) -> tuple[FaultType, ...]:
    if model == "stuck":
        return (FaultType.SA0, FaultType.SA1)
    if model == "transition":
        return (FaultType.STR, FaultType.STF)
    if model == "toggle":
        return (FaultType.TOGGLE,)
    if model == "iddq":
        return (FaultType.IDDQ,)
    raise TessentCommandError(f"Unsupported fault model '{model}'.", code="CMD-005")


def _extract_gate_input_pin_names(design: DesignIR | None, flat_model: FlatModel) -> dict[int, list[str]]:
    """Resolve real Verilog/library input & output pin names per flattened gate when available."""
    out: dict[int, list[str]] = {}
    if design is None or design.top_module not in design.modules:
        return out

    def _walk(mod_name: str, prefix: str) -> None:
        mod = design.modules.get(mod_name)
        if mod is None:
            return
        for iname, inst in mod.instances.items():
            hp = f"{prefix}/{iname}" if prefix else iname
            if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                _walk(inst.cell_or_module, hp)
                continue
            gid = flat_model.hier_to_gate_id.get(hp)
            if gid is None or gid < 0 or gid >= len(flat_model.gates):
                continue
            gate = flat_model.gates[gid]
            in_names: list[str] = []
            # Exclude known output pin name from input pin list cleanly
            out_pin_tail = gate.hier_pin.rsplit("/", 1)[-1] if gate.hier_pin and "/" in gate.hier_pin else "Y"
            candidates = [pn for pn in inst.connections if pn != out_pin_tail and pn.upper() not in ("Q", "QN", "SO", "Y", "Z", "ZN", "OUT", "ECK")]
            if gate.gate_type in (GateType.DFF, GateType.DLAT):
                ordered: list[str] = []
                for ck_k in ("CK", "CLK", "CP", "G", "EN", "D", "SI", "SE"):
                    for pn in candidates:
                        if pn.upper() == ck_k and pn not in ordered:
                            ordered.append(pn)
                for pn in candidates:
                    if pn not in ordered:
                        ordered.append(pn)
                in_names = ordered
            else:
                in_names = sorted(candidates)
            if len(in_names) == len(gate.fanins):
                out[gid] = in_names

    _walk(design.top_module, "")
    return out


def _enumerate_pin_sites(
    flat_model: FlatModel,
    *,
    fault_model: str,
    input_pin_names: Mapping[int, Sequence[str]],
) -> list[_RawSite]:
    ftypes = _types_for_model(fault_model)
    sites: list[_RawSite] = []

    for gate in flat_model.gates:
        if gate.gate_type == GateType.PO:
            continue
        if gate.gate_type == GateType.PI:
            # Include primary input stem explicitly when branching to >1 fanout sinks
            if len(gate.fanouts) <= 1:
                continue
            stem_pin = gate.hier_pin or gate.name
            for ft in ftypes:
                sites.append(
                    _RawSite(
                        gate_id=gate.gate_id,
                        pin_index=-1,
                        hier_pin=stem_pin,
                        hier_instance=gate.hier_instance or gate.name,
                        cell_name=gate.cell_name,
                        fault_type=ft,
                    )
                )
            continue

        base = gate.hier_instance or gate.name
        out_pin = gate.hier_pin or (f"{base}/Y" if gate.gate_type not in (GateType.DFF, GateType.DLAT) else f"{base}/Q")
        for ft in ftypes:
            sites.append(
                _RawSite(
                    gate_id=gate.gate_id,
                    pin_index=-1,
                    hier_pin=out_pin,
                    hier_instance=gate.hier_instance,
                    cell_name=gate.cell_name,
                    fault_type=ft,
                )
            )

        pnames = input_pin_names.get(gate.gate_id)
        for idx, _ in enumerate(gate.fanins):
            pname = pnames[idx] if (pnames is not None and idx < len(pnames)) else f"in{idx}"
            in_pin = f"{base}/{pname}"
            for ft in ftypes:
                sites.append(
                    _RawSite(
                        gate_id=gate.gate_id,
                        pin_index=idx,
                        hier_pin=in_pin,
                        hier_instance=gate.hier_instance,
                        cell_name=gate.cell_name,
                        fault_type=ft,
                    )
                )
    return sites


def _compute_unused_gates(flat_model: FlatModel) -> set[int]:
    """Identify gates with no topological path to any PO/sequential observation endpoint."""
    can_observe: set[int] = set()
    stack = [
        g.gate_id
        for g in flat_model.gates
        if g.gate_type in _OBSERVABLE_SINKS
    ]
    can_observe.update(stack)
    while stack:
        gid = stack.pop()
        for fi in flat_model.gates[gid].fanins:
            if 0 <= fi < len(flat_model.gates) and fi not in can_observe:
                can_observe.add(fi)
                stack.append(fi)
    return {
        g.gate_id
        for g in flat_model.gates
        if g.gate_id not in can_observe and g.gate_type not in _PORT_LIKE_GATES
    }


def _gate_controlling_equivalence(
    gate: FlatGate,
    fault_type: FaultType,
) -> tuple[FaultType, FaultType] | None:
    """Return ``(input_equiv_type, output_equiv_type)`` if ``fault_type`` on inputs ≡ output."""
    gt = gate.gate_type
    if fault_type not in (FaultType.SA0, FaultType.SA1, FaultType.STR, FaultType.STF):
        return None
    is_zero_side = fault_type in (FaultType.SA0, FaultType.STR)
    inv_ft = {
        FaultType.SA0: FaultType.SA1,
        FaultType.SA1: FaultType.SA0,
        FaultType.STR: FaultType.STF,
        FaultType.STF: FaultType.STR,
    }[fault_type]

    if gt == GateType.BUF:
        return (fault_type, fault_type)
    if gt == GateType.INV:
        return (fault_type, inv_ft)
    if gt == GateType.AND and is_zero_side:
        return (fault_type, fault_type)
    if gt == GateType.NAND and is_zero_side:
        return (fault_type, inv_ft)
    if gt == GateType.OR and not is_zero_side:
        return (fault_type, fault_type)
    if gt == GateType.NOR and not is_zero_side:
        return (fault_type, inv_ft)
    return None


def _collapse_raw_sites(
    sites: list[_RawSite],
    flat_model: FlatModel,
    *,
    collapse_stem_wires: bool,
) -> list[list[_RawSite]]:
    """Group ``sites`` into structural fault equivalence classes via Union-Find."""
    n = len(sites)
    parent = list(range(n))
    index_by_key: dict[tuple[int, int, FaultType], int] = {
        (s.gate_id, s.pin_index, s.fault_type): i for i, s in enumerate(sites)
    }

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            # Prefer keeping output/earlier pin representative deterministically
            if rb < ra:
                ra, rb = rb, ra
            parent[rb] = ra

    # 1. Intra-gate controlling-value & inverter/buffer equivalences
    for gate in flat_model.gates:
        if gate.gate_type in _PORT_LIKE_GATES:
            continue
        k = len(gate.fanins)
        if k == 0:
            continue
        for ftype in (FaultType.SA0, FaultType.SA1, FaultType.STR, FaultType.STF):
            eq = _gate_controlling_equivalence(gate, ftype)
            if eq is None:
                continue
            in_ft, out_ft = eq
            out_idx = index_by_key.get((gate.gate_id, -1, out_ft))
            if out_idx is None:
                continue
            for pin_idx in range(k):
                in_idx = index_by_key.get((gate.gate_id, pin_idx, in_ft))
                if in_idx is not None:
                    _union(out_idx, in_idx)

    # 2. Single-fanout net wire equivalence: driver output ≡ single sink input
    if collapse_stem_wires:
        for gate in flat_model.gates:
            k = len(gate.fanins)
            for pin_idx, drv_gid in enumerate(gate.fanins):
                if not (0 <= drv_gid < len(flat_model.gates)):
                    continue
                drv = flat_model.gates[drv_gid]
                if drv.gate_type == GateType.PI or len(drv.fanouts) != 1:
                    continue
                for ftype in (FaultType.SA0, FaultType.SA1, FaultType.STR, FaultType.STF, FaultType.TOGGLE, FaultType.IDDQ):
                    out_idx = index_by_key.get((drv_gid, -1, ftype))
                    in_idx = index_by_key.get((gate.gate_id, pin_idx, ftype))
                    if out_idx is not None and in_idx is not None:
                        _union(out_idx, in_idx)

    buckets: dict[int, list[_RawSite]] = {}
    for i, s in enumerate(sites):
        buckets.setdefault(_find(i), []).append(s)

    # Keep deterministic ordering by earliest original raw index
    return [buckets[root] for root in sorted(buckets)]


# =============================================================================
# Public Fault Manager Engine
# =============================================================================


class FaultManager:
    """Manages fault generation, structural collapsing, exclusions, and fault-file I/O."""

    def __init__(self, options: FaultManagerOptions | None = None) -> None:
        self.options = options or FaultManagerOptions()
        self.nofaults: list[NofaultSpec] = []
        self.last_generation_report: FaultGenerationReport | None = None
        self.last_collapse_groups: list[CollapseGroup] = []

    def add_nofault(self, target: str, *, stuck_only: str | None = None) -> NofaultSpec:
        spec = NofaultSpec(target=target, stuck_only=stuck_only)
        for existing in self.nofaults:
            if existing.target == spec.target and existing.stuck_only == spec.stuck_only:
                return existing
        self.nofaults.append(spec)
        return spec

    def delete_nofaults(self, targets: Sequence[str] = (), *, clear_all: bool = False) -> list[str]:
        if clear_all or not targets:
            removed = [n.target for n in self.nofaults]
            self.nofaults.clear()
            return removed
        drop = set(targets)
        removed = [n.target for n in self.nofaults if n.target in drop]
        self.nofaults = [n for n in self.nofaults if n.target not in drop]
        return removed

    def format_nofaults_report(self) -> str:
        if not self.nofaults:
            return "// No nofault exclusions defined."
        lines = [f"// Nofault Exclusions ({len(self.nofaults)}):"]
        for spec in self.nofaults:
            pol = f" -stuck {spec.stuck_only}" if spec.stuck_only is not None else ""
            lines.append(f"  {spec.target}{pol}")
        return "\n".join(lines)

    def create_faults(
        self,
        flat_model: FlatModel,
        *,
        design: DesignIR | None = None,
        tied_gate_values: Mapping[int, str] | None = None,
        blocked_gate_ids: set[int] | frozenset[int] | None = None,
    ) -> tuple[list[Fault], FaultGenerationReport]:
        """Generate collapsed or full faults with exclusions, sampling, and static pre-classification."""
        if not flat_model.gates:
            rep = FaultGenerationReport(
                fault_type=self.options.fault_type,
                fault_mode=self.options.fault_mode,
                uncollapsed_total=0,
                active_site_count=0,
                total_weighted_faults=0,
                excluded_nofaults=0,
                sampled_out=0,
            )
            self.last_generation_report = rep
            self.last_collapse_groups = []
            return [], rep

        in_pin_names = _extract_gate_input_pin_names(design, flat_model)
        raw_sites = _enumerate_pin_sites(
            flat_model,
            fault_model=self.options.fault_type,
            input_pin_names=in_pin_names,
        )
        uncollapsed_total = len(raw_sites)

        # Apply add_nofaults exclusions BEFORE collapsing so excluded sites do not absorb neighbors
        filtered_sites: list[_RawSite] = []
        excluded_count = 0
        for s in raw_sites:
            if any(
                nf.matches(
                    hier_pin=s.hier_pin,
                    hier_instance=s.hier_instance,
                    cell_name=s.cell_name,
                    fault_type=s.fault_type,
                )
                for nf in self.nofaults
            ):
                excluded_count += 1
            else:
                filtered_sites.append(s)

        if self.options.fault_mode == "collapsed":
            groups = _collapse_raw_sites(
                filtered_sites,
                flat_model,
                collapse_stem_wires=self.options.collapse_stem_wires,
            )
        else:
            groups = [[s] for s in filtered_sites]

        # Build tied value map (incorporating GateType.TIE0 / TIE1 directly)
        tied_map: dict[int, str] = dict(tied_gate_values or {})
        for g in flat_model.gates:
            if g.gate_type == GateType.TIE0:
                tied_map.setdefault(g.gate_id, "0")
            elif g.gate_type == GateType.TIE1:
                tied_map.setdefault(g.gate_id, "1")
        blocked_set = set(blocked_gate_ids or ())
        unused_gates = _compute_unused_gates(flat_model)

        faults: list[Fault] = []
        cgroups: list[CollapseGroup] = []
        pre_counts: dict[str, int] = {}

        for fid, grp in enumerate(groups):
            member_classes = [
                self._classify_static_untestable(
                    m,
                    flat_model=flat_model,
                    tied_map=tied_map,
                    blocked_set=blocked_set,
                    unused_gates=unused_gates,
                )
                for m in grp
            ]
            if all(mc == FaultClass.UU for mc in member_classes):
                fcls = FaultClass.UU
            elif FaultClass.TI in member_classes:
                fcls = FaultClass.TI
            elif all(mc == FaultClass.BL for mc in member_classes) or member_classes[0] == FaultClass.BL:
                fcls = FaultClass.BL
            else:
                fcls = member_classes[0]

            rep_site = grp[0]
            if fcls == FaultClass.TI:
                rep_site = next(
                    (m for m, mc in zip(grp, member_classes) if mc == FaultClass.TI),
                    grp[0],
                )
            if fcls != FaultClass.ND:
                pre_counts[fcls.value] = pre_counts.get(fcls.value, 0) + len(grp)

            faults.append(
                Fault(
                    fault_id=fid,
                    gate_id=rep_site.gate_id,
                    pin_index=rep_site.pin_index,
                    hier_pin=rep_site.hier_pin,
                    fault_type=rep_site.fault_type,
                    fault_class=fcls,
                    equivalent_count=len(grp),
                )
            )
            cgroups.append(
                CollapseGroup(
                    fault_id=fid,
                    representative_pin=rep_site.hier_pin,
                    fault_type=rep_site.fault_type,
                    member_pins=tuple(s.hier_pin for s in grp),
                )
            )

        # Deterministic statistical fault sampling
        sampled_out = 0
        pct = self.options.sampling.percentage
        if pct < 100.0 and faults:
            target_k = max(1, round(len(faults) * (pct / 100.0)))
            rng = random.Random(self.options.sampling.seed)
            kept_indices = sorted(rng.sample(range(len(faults)), k=min(target_k, len(faults))))
            sampled_out = len(faults) - len(kept_indices)
            faults = [
                Fault(
                    fault_id=new_id,
                    gate_id=faults[old_id].gate_id,
                    pin_index=faults[old_id].pin_index,
                    hier_pin=faults[old_id].hier_pin,
                    fault_type=faults[old_id].fault_type,
                    fault_class=faults[old_id].fault_class,
                    equivalent_count=faults[old_id].equivalent_count,
                )
                for new_id, old_id in enumerate(kept_indices)
            ]
            cgroups = [
                CollapseGroup(
                    fault_id=new_id,
                    representative_pin=cgroups[old_id].representative_pin,
                    fault_type=cgroups[old_id].fault_type,
                    member_pins=cgroups[old_id].member_pins,
                )
                for new_id, old_id in enumerate(kept_indices)
            ]

        total_weighted = sum(f.equivalent_count for f in faults)
        rep = FaultGenerationReport(
            fault_type=self.options.fault_type,
            fault_mode=self.options.fault_mode,
            uncollapsed_total=uncollapsed_total,
            active_site_count=len(faults),
            total_weighted_faults=total_weighted,
            excluded_nofaults=excluded_count,
            sampled_out=sampled_out,
            preclassified_counts=pre_counts,
            collapse_groups=cgroups,
        )
        self.last_generation_report = rep
        self.last_collapse_groups = cgroups
        return faults, rep

    def _classify_static_untestable(
        self,
        site: _RawSite,
        *,
        flat_model: FlatModel,
        tied_map: Mapping[int, str],
        blocked_set: set[int],
        unused_gates: set[int],
    ) -> FaultClass:
        # 1. Unused / dangling logic
        if site.gate_id in unused_gates:
            return FaultClass.UU

        # 2. Constant / tied line excitation impossibility
        line_gid = site.gate_id
        if site.pin_index >= 0:
            fanins = flat_model.gates[site.gate_id].fanins
            if site.pin_index < len(fanins):
                line_gid = fanins[site.pin_index]
        tied_val = tied_map.get(line_gid)
        if tied_val in ("0", "1"):
            ft = site.fault_type
            if tied_val == "0" and ft in (FaultType.SA0, FaultType.STR, FaultType.TOGGLE, FaultType.IDDQ):
                return FaultClass.TI
            if tied_val == "1" and ft in (FaultType.SA1, FaultType.STF, FaultType.TOGGLE, FaultType.IDDQ):
                return FaultClass.TI

        # 3. Phase 36 blocked cone propagation
        if site.gate_id in blocked_set:
            return FaultClass.BL

        return FaultClass.ND


# =============================================================================
# External Fault File I/O, Diffing & Reporting
# =============================================================================


def format_faults_text(faults: Sequence[Fault], *, design_name: str = "") -> str:
    """Serialize faults in Tessent-compatible ``.faults`` text format."""
    lines = [
        f"// Agent MAMA Tessent Fault List (design={design_name or 'unknown'}, sites={len(faults)})",
        "// columns: <hier_pin> <fault_type> <fault_class> equiv=<weight> pat=<detected_pattern_id>",
    ]
    for f in faults:
        pat_str = str(f.detected_pattern_id) if f.detected_pattern_id is not None else "-"
        lines.append(
            f"{f.hier_pin}  {f.fault_type.value:<6s}  {f.fault_class.value:<5s}  equiv={f.equivalent_count}  pat={pat_str}"
        )
    return "\n".join(lines) + "\n"


def parse_faults_text(
    text: str,
    *,
    flat_model: FlatModel | None = None,
) -> list[Fault]:
    """Parse Tessent-compatible ``.faults`` text back into ``Fault`` objects."""
    parsed: list[Fault] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            raise TessentCommandError(
                f"Malformed fault entry at line {line_no}: '{raw_line}'",
                code="CMD-016",
            )
        hier_pin = parts[0]
        raw_type = parts[1].upper()
        type_alias = {
            "0": FaultType.SA0,
            "1": FaultType.SA1,
            "SA0": FaultType.SA0,
            "SA1": FaultType.SA1,
            "STR": FaultType.STR,
            "STF": FaultType.STF,
            "TOGGLE": FaultType.TOGGLE,
            "IDDQ": FaultType.IDDQ,
        }
        if raw_type not in type_alias:
            raise TessentCommandError(
                f"Unknown fault type '{parts[1]}' at line {line_no}.",
                code="CMD-016",
            )
        ftype = type_alias[raw_type]

        fclass = FaultClass.ND
        equiv = 1
        pat_id: int | None = None
        for tok in parts[2:]:
            if tok.startswith("equiv="):
                try:
                    equiv = max(1, int(tok.split("=", 1)[1]))
                except ValueError as exc:
                    raise TessentCommandError(f"Invalid equiv token '{tok}' at line {line_no}.", code="CMD-016") from exc
            elif tok.startswith("pat="):
                val = tok.split("=", 1)[1]
                if val not in ("-", "None", "none"):
                    try:
                        pat_id = int(val)
                    except ValueError as exc:
                        raise TessentCommandError(f"Invalid pat token '{tok}' at line {line_no}.", code="CMD-016") from exc
            else:
                try:
                    fclass = FaultClass(tok.upper())
                except ValueError as exc:
                    raise TessentCommandError(
                        f"Unknown fault class '{tok}' at line {line_no}.",
                        code="CMD-016",
                    ) from exc

        gid = -1
        pin_idx = -1
        if flat_model is not None:
            gid = flat_model.hier_to_gate_id.get(hier_pin, -1)
            if gid == -1 and "/" in hier_pin:
                gid = flat_model.hier_to_gate_id.get(hier_pin.rsplit("/", 1)[0], -1)
            if gid == -1 and hier_pin.endswith(".out"):
                base = hier_pin[:-4]
                gid = next((g.gate_id for g in flat_model.gates if g.name == base or g.hier_instance == base), -1)

        parsed.append(
            Fault(
                fault_id=len(parsed),
                gate_id=gid,
                pin_index=pin_idx,
                hier_pin=hier_pin,
                fault_type=ftype,
                fault_class=fclass,
                equivalent_count=equiv,
                detected_pattern_id=pat_id,
            )
        )
    return parsed


def write_faults_file(
    path: str | Path,
    faults: Sequence[Fault],
    *,
    design_name: str = "",
    replace: bool = False,
) -> Path:
    """Write faults to ``.faults`` or compressed ``.faults.gz`` file."""
    dest = Path(path)
    if dest.exists() and not replace:
        raise TessentCommandError(
            f"Fault file already exists: '{dest}'. Pass -replace to overwrite.",
            code="CMD-017",
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = format_faults_text(faults, design_name=design_name)
    if dest.suffix.lower() == ".gz":
        with gzip.open(dest, "wt", encoding="utf-8") as fh:
            fh.write(text)
    else:
        dest.write_text(text, encoding="utf-8")
    return dest


def read_faults_file(
    path: str | Path,
    *,
    flat_model: FlatModel | None = None,
) -> list[Fault]:
    """Read faults from plain ``.faults`` or compressed ``.faults.gz`` file."""
    src = Path(path)
    if not src.exists():
        raise TessentCommandError(f"Fault file not found: '{src}'.", code="CMD-016")
    if src.suffix.lower() == ".gz":
        with gzip.open(src, "rt", encoding="utf-8") as fh:
            text = fh.read()
    else:
        text = src.read_text(encoding="utf-8")
    return parse_faults_text(text, flat_model=flat_model)


def compare_fault_lists(
    lhs: Sequence[Fault],
    rhs: Sequence[Fault],
) -> FaultListCompareResult:
    """Compare two fault sequences keyed by ``(hier_pin, fault_type)``."""
    lhs_map = {(f.hier_pin, f.fault_type.value): f.fault_class.value for f in lhs}
    rhs_map = {(f.hier_pin, f.fault_type.value): f.fault_class.value for f in rhs}

    res = FaultListCompareResult()
    for key in sorted(set(lhs_map) | set(rhs_map)):
        pin, ftype = key
        if key not in lhs_map:
            res.added.append((pin, ftype, rhs_map[key]))
        elif key not in rhs_map:
            res.removed.append((pin, ftype, lhs_map[key]))
        elif lhs_map[key] != rhs_map[key]:
            res.class_changed.append((pin, ftype, lhs_map[key], rhs_map[key]))
        else:
            res.identical_count += 1
    return res


def format_fault_classes_report(
    faults: Sequence[Fault],
    *,
    possible_credit: float = 0.5,
) -> str:
    """Render breakdown across Tessent fault classes and coverage formulas."""
    if not faults:
        return "// Fault Classes Report: 0 faults."
    stats = FaultStatistics.from_faults(faults, possible_credit=possible_credit)
    lines = [
        f"// Fault Classes Report (total={stats.total_faults}, testable={stats.testable_faults}, "
        f"detected={stats.detected_faults}, sites={len(faults)}):",
        f"  test_coverage={stats.test_coverage_pct:.2f}%  fault_coverage={stats.fault_coverage_pct:.2f}%  "
        f"atpg_effectiveness={stats.atpg_effectiveness_pct:.2f}%",
    ]
    for fcls in FaultClass:
        cnt = stats.by_class.get(fcls.value, 0)
        if cnt:
            lines.append(f"  {fcls.value:<6s}: {cnt}")
    return "\n".join(lines)


@dataclass(slots=True)
class StatisticsReportOptions:
    """Formatting options for Tessent ``report_statistics`` (M073)."""

    detailed_analysis: bool = False
    detailed_di: bool = False
    hierarchy: bool = False
    clock_domains: bool = False
    csv_format: bool = False
    possible_credit: float = 0.5


def _infer_scope(hier_pin: str, *, top_name: str = "<top>") -> str:
    if "/" not in hier_pin:
        return top_name
    prefix = hier_pin.rsplit("/", 1)[0]
    if "/" in prefix:
        return prefix.split("/", 1)[0]
    return prefix or top_name


def _map_gate_clock_domains(
    flat_model: FlatModel | None,
    scan_modes: Sequence[ScanMode],
    known_clocks: Sequence[str] = (),
) -> dict[int, str]:
    """Map gate_ids to scan clock domains via backward walk from scan chain endpoints."""
    if flat_model is None or not flat_model.gates:
        return {}
    domain_map: dict[int, str] = {}
    queue: list[tuple[int, str]] = []
    default_clk = known_clocks[0] if known_clocks else "<comb/async>"

    for sm in scan_modes:
        for ch in sm.chains:
            dom = ch.clock_domain or default_clk
            for dg in ch.element_gate_ids:
                dg_i = int(dg)
                if 0 <= dg_i < len(flat_model.gates) and dg_i not in domain_map:
                    domain_map[dg_i] = dom
                    queue.append((dg_i, dom))

    # Propagate domain labels backwards through combinational fanins to attribute upstream logic
    head = 0
    while head < len(queue):
        gid, dom = queue[head]
        head += 1
        for fi in flat_model.gates[gid].fanins:
            if 0 <= fi < len(flat_model.gates) and fi not in domain_map:
                domain_map[fi] = dom
                if flat_model.gates[fi].gate_type not in (GateType.PI, GateType.DFF, GateType.DLAT):
                    queue.append((fi, dom))

    # Propagate forward onto PO cones not claimed by another clock domain
    for gid in flat_model.po_ids:
        if gid not in domain_map:
            domain_map[int(gid)] = "<comb_po>"
    return domain_map


def format_statistics_report(
    faults: Sequence[Fault],
    *,
    flat_model: FlatModel | None = None,
    options: StatisticsReportOptions | None = None,
    scan_modes: Sequence[ScanMode] = (),
    known_clocks: Sequence[str] = (),
    design_name: str = "design",
) -> str:
    """Format Tessent-compatible ``report_statistics`` across classes, hierarchy & clock domains (M073)."""
    opts = options or StatisticsReportOptions()
    stats = FaultStatistics.from_faults(faults, possible_credit=opts.possible_credit)

    # Aggregate site counts & weighted counts per FaultClass
    site_by_cls: dict[str, int] = {fc.value: 0 for fc in FaultClass}
    wght_by_cls: dict[str, int] = {fc.value: 0 for fc in FaultClass}
    for f in faults:
        key = f.fault_class.value
        site_by_cls[key] += 1
        wght_by_cls[key] += f.equivalent_count

    if opts.detailed_di:
        # Separate representative DS faults (1 per DS site) from equivalent DI faults (equiv - 1)
        ds_sites = site_by_cls[FaultClass.DS.value]
        ds_wght = wght_by_cls[FaultClass.DS.value]
        extra_di = max(0, ds_wght - ds_sites)
        if extra_di > 0:
            wght_by_cls[FaultClass.DS.value] = ds_sites
            wght_by_cls[FaultClass.DI.value] += extra_di
            site_by_cls[FaultClass.DI.value] += extra_di

    if opts.csv_format:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Scope", "Class", "Sites", "Weighted", "Test_Cov_Pct", "Fault_Cov_Pct", "ATPG_Eff_Pct"])
        for fc in FaultClass:
            sc = site_by_cls[fc.value]
            wc = wght_by_cls[fc.value]
            if wc or opts.detailed_analysis:
                writer.writerow([
                    design_name,
                    fc.value,
                    sc,
                    wc,
                    f"{stats.test_coverage_pct:.2f}",
                    f"{stats.fault_coverage_pct:.2f}",
                    f"{stats.atpg_effectiveness_pct:.2f}",
                ])
        if opts.hierarchy:
            by_scope: dict[str, list[Fault]] = {}
            for f in faults:
                by_scope.setdefault(_infer_scope(f.hier_pin, top_name="<top>"), []).append(f)
            for sc_name, sc_faults in sorted(by_scope.items()):
                sc_st = FaultStatistics.from_faults(sc_faults, possible_credit=opts.possible_credit)
                writer.writerow([
                    f"hier:{sc_name}",
                    "ALL",
                    len(sc_faults),
                    sc_st.total_faults,
                    f"{sc_st.test_coverage_pct:.2f}",
                    f"{sc_st.fault_coverage_pct:.2f}",
                    f"{sc_st.atpg_effectiveness_pct:.2f}",
                ])
        return buf.getvalue().rstrip("\r\n")

    lines = [
        f"// Fault Statistics Report (design={design_name}):",
        "// ----------------------------------------------------------------------",
        f"// Total Faults (weighted) : {stats.total_faults} (collapsed sites={len(faults)})",
        f"// Testable Faults         : {stats.testable_faults}",
        f"// Detected Faults (DS/DI) : {stats.detected_faults}",
        f"// Possible Credit         : {opts.possible_credit * 100.0:.1f}% (credit={stats.possible_detected_credit:.2f})",
        f"// Test Coverage           : {stats.test_coverage_pct:.2f}%",
        f"// Fault Coverage          : {stats.fault_coverage_pct:.2f}%",
        f"// ATPG Effectiveness      : {stats.atpg_effectiveness_pct:.2f}%",
        "//",
        "// Fault_Class   Code       Sites   Weighted   Share(%)",
        "// ----------------------------------------------------",
    ]

    primary_order = [
        FaultClass.DS,
        FaultClass.DI,
        FaultClass.DR,
        FaultClass.DF,
        FaultClass.PT,
        FaultClass.PU,
        FaultClass.AU,
        FaultClass.AU_PC,
        FaultClass.AU_CC,
        FaultClass.AU_TC,
        FaultClass.UC,
        FaultClass.UO,
        FaultClass.UU,
        FaultClass.TI,
        FaultClass.BL,
        FaultClass.RE,
        FaultClass.ND,
    ]
    label_map = {
        FaultClass.DS: "Det_Sim",
        FaultClass.DI: "Det_Imp",
        FaultClass.DR: "Det_Rob",
        FaultClass.DF: "Det_Func",
        FaultClass.PT: "Pos_Det",
        FaultClass.PU: "Pos_Unt",
        FaultClass.AU: "ATPG_Unt",
        FaultClass.AU_PC: "AU_PinCon",
        FaultClass.AU_CC: "AU_CellCn",
        FaultClass.AU_TC: "AU_TimExc",
        FaultClass.UC: "Unctrl_Ab",
        FaultClass.UO: "Unobs_Ab",
        FaultClass.UU: "Unused",
        FaultClass.TI: "Tied",
        FaultClass.BL: "Blocked",
        FaultClass.RE: "Redundant",
        FaultClass.ND: "Not_Det",
    }

    total_w = max(1, stats.total_faults)
    au_sub = wght_by_cls[FaultClass.AU_PC.value] + wght_by_cls[FaultClass.AU_CC.value] + wght_by_cls[FaultClass.AU_TC.value]

    for fc in primary_order:
        sc = site_by_cls[fc.value]
        wc = wght_by_cls[fc.value]
        if fc in (FaultClass.AU_PC, FaultClass.AU_CC, FaultClass.AU_TC) and not opts.detailed_analysis and wc == 0:
            continue
        if fc == FaultClass.AU and not opts.detailed_analysis:
            # Show combined AU total when summary mode is active
            sc_tot = sc + site_by_cls[FaultClass.AU_PC.value] + site_by_cls[FaultClass.AU_CC.value] + site_by_cls[FaultClass.AU_TC.value]
            wc_tot = wc + au_sub
            if wc_tot == 0:
                continue
            share = 100.0 * wc_tot / total_w
            lines.append(f"   {label_map[fc]:<12s}  {fc.value:<6s}  {sc_tot:>7d}   {wc_tot:>8d}   {share:>6.2f}%")
            continue
        if wc == 0 and not opts.detailed_analysis:
            continue
        share = 100.0 * wc / total_w
        lines.append(f"   {label_map[fc]:<12s}  {fc.value:<6s}  {sc:>7d}   {wc:>8d}   {share:>6.2f}%")

    if opts.hierarchy:
        by_scope: dict[str, list[Fault]] = {}
        for f in faults:
            by_scope.setdefault(_infer_scope(f.hier_pin, top_name="<top>"), []).append(f)
        lines.append("//")
        lines.append("// Hierarchical Coverage Breakdown:")
        lines.append("// Instance_Scope              Sites   Weighted   Det(+)   Test_Cov(%)   Fault_Cov(%)")
        lines.append("// ----------------------------------------------------------------------------------")
        for sc_name, sc_faults in sorted(by_scope.items()):
            sc_st = FaultStatistics.from_faults(sc_faults, possible_credit=opts.possible_credit)
            lines.append(
                f"   {sc_name:<26s}  {len(sc_faults):>5d}   {sc_st.total_faults:>8d}   "
                f"{sc_st.detected_faults:>6d}   {sc_st.test_coverage_pct:>10.2f}%   {sc_st.fault_coverage_pct:>11.2f}%"
            )

    if opts.clock_domains:
        dom_map = _map_gate_clock_domains(flat_model, scan_modes, known_clocks=known_clocks)
        fallback_dom = known_clocks[0] if known_clocks else "<comb/async>"
        by_dom: dict[str, list[Fault]] = {}
        for f in faults:
            d = dom_map.get(f.gate_id, fallback_dom)
            by_dom.setdefault(d, []).append(f)
        lines.append("//")
        lines.append("// Clock-Domain Coverage Breakdown:")
        lines.append("// Clock_Domain                Sites   Weighted   Det(+)   Test_Cov(%)   Fault_Cov(%)")
        lines.append("// ----------------------------------------------------------------------------------")
        for d_name, d_faults in sorted(by_dom.items()):
            d_st = FaultStatistics.from_faults(d_faults, possible_credit=opts.possible_credit)
            lines.append(
                f"   {d_name:<26s}  {len(d_faults):>5d}   {d_st.total_faults:>8d}   "
                f"{d_st.detected_faults:>6d}   {d_st.test_coverage_pct:>10.2f}%   {d_st.fault_coverage_pct:>11.2f}%"
            )

    return "\n".join(lines)


def format_faults_report(
    faults: Sequence[Fault],
    *,
    class_filter: str | None = None,
    type_filter: str | None = None,
    pattern_filter: str | None = None,
    limit: int = 200,
) -> str:
    """Render tabular listing of faults matching optional filters."""
    items = list(faults)
    if class_filter:
        cf = class_filter.strip().upper()
        items = [f for f in items if f.fault_class.value.upper() == cf or f.fault_class.value.upper().startswith(f"{cf}.")]
    if type_filter:
        tf = type_filter.strip().upper()
        items = [f for f in items if f.fault_type.value.upper() == tf]
    if pattern_filter:
        items = [f for f in items if pattern_filter in f.hier_pin]

    if not items:
        return "// Faults Report: <empty selection>"
    lines = [f"// Faults Report (matched={len(items)} of {len(faults)} sites):"]
    for f in items[:limit]:
        pat = f" pat={f.detected_pattern_id}" if f.detected_pattern_id is not None else ""
        lines.append(
            f"  #{f.fault_id:<5d} {f.hier_pin:<28s} type={f.fault_type.value:<6s} "
            f"class={f.fault_class.value:<5s} equiv={f.equivalent_count}{pat}"
        )
    if len(items) > limit:
        lines.append(f"  ... ({len(items) - limit} more truncated)")
    return "\n".join(lines)


__all__ = [
    "CollapseGroup",
    "FaultGenerationReport",
    "FaultListCompareResult",
    "FaultManager",
    "FaultManagerOptions",
    "FaultSamplingOptions",
    "NofaultSpec",
    "StatisticsReportOptions",
    "VALID_FAULT_MODELS",
    "VALID_FAULT_MODES",
    "compare_fault_lists",
    "format_fault_classes_report",
    "format_faults_report",
    "format_faults_text",
    "format_statistics_report",
    "parse_faults_text",
    "read_faults_file",
    "write_faults_file",
]
