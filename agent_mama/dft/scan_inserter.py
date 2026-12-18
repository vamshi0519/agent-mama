"""Stage G Scan Mode, Chain Family & Constraint Planner (Phase 46, M058).

Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_scan``, ``drc_rules_trace``).
Must not import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from typing import Any, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    BitRef,
    CellDef,
    CellRole,
    DesignIR,
    FlatModel,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
    ScanChain,
    ScanElement,
    ScanMode,
)
from agent_mama.dft.drc_engine import DrcContext
from agent_mama.dft.drc_rules_scan import ScanElementClassifier, ScannabilityReport
from agent_mama.dft.drc_rules_trace import ScanChainTracer, ScanSegmentSpec
from agent_mama.dft.testability_fixer import (
    _ensure_signal_in_module,
    _ensure_top_input_port,
    _lookup_instance_in_design,
    _resolve_mux_cell,
)
from agent_mama.errors import TessentCommandError


MAX_SCAN_MODES: int = 64
VALID_CLOCK_EDGE_POLICIES: frozenset[str] = frozenset({"mixed", "posedge", "negedge"})
VALID_LOCKUP_CELL_TYPES: frozenset[str] = frozenset({"latch", "flop"})
VALID_PIPELINE_EDGES: frozenset[str] = frozenset({"posedge", "negedge"})


# =============================================================================
# Phase 46 Configuration & Planning Models
# =============================================================================


@dataclass(slots=True)
class ScanInsertionOptions:
    """Global scan chain planning & stitching constraints (``set_scan_insertion_options``)."""

    chain_count: int | None = None
    chain_length: int | None = None
    single_clock_domain_chains: bool = False
    single_clock_edge_chains: bool = False
    single_power_domain_chains: bool = False
    single_cluster_chains: bool = False
    single_class_chains: bool = False
    single_attribute_set_chains: bool = False
    order_falling_before_rising: bool = True
    preserve_segments: bool = True
    clock_edge_policy: str = "mixed"  # mixed | posedge | negedge

    def __post_init__(self) -> None:
        if self.chain_count is not None and self.chain_count < 1:
            raise TessentCommandError(
                f"Invalid -chain_count '{self.chain_count}'; must be >= 1.",
                code="CMD-005",
            )
        if self.chain_length is not None and self.chain_length < 1:
            raise TessentCommandError(
                f"Invalid -chain_length '{self.chain_length}'; must be >= 1.",
                code="CMD-005",
            )
        pol = self.clock_edge_policy.strip().lower()
        if pol not in VALID_CLOCK_EDGE_POLICIES:
            raise TessentCommandError(
                f"Invalid -clock_edge_policy '{self.clock_edge_policy}'; allowed: {sorted(VALID_CLOCK_EDGE_POLICIES)}.",
                code="CMD-005",
            )
        self.clock_edge_policy = pol

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanChainFamilySpec:
    """Named scan chain family with independent count/length/pin/splitting rules."""

    name: str
    chain_count: int | None = None
    chain_length: int | None = None
    si_template: str | None = None
    so_template: str | None = None
    scan_enable: str | None = None
    filter_pattern: str | None = None
    single_clock_domain_chains: bool | None = None
    single_clock_edge_chains: bool | None = None
    single_power_domain_chains: bool | None = None
    single_cluster_chains: bool | None = None
    single_class_chains: bool | None = None
    single_attribute_set_chains: bool | None = None

    def __post_init__(self) -> None:
        if self.chain_count is not None and self.chain_count < 1:
            raise TessentCommandError(
                f"Invalid chain_count '{self.chain_count}' for family '{self.name}'.",
                code="CMD-005",
            )
        if self.chain_length is not None and self.chain_length < 1:
            raise TessentCommandError(
                f"Invalid chain_length '{self.chain_length}' for family '{self.name}'.",
                code="CMD-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanEnableSpec:
    """Global scan-enable configuration (``set_scan_enable``)."""

    signal_name: str = "ts_se"
    active_polarity: str = "1"  # "1" | "0"

    def __post_init__(self) -> None:
        pol = str(self.active_polarity).strip()
        if pol not in ("0", "1"):
            raise TessentCommandError(
                f"Invalid scan_enable polarity '{self.active_polarity}'; expected 0 or 1.",
                code="CMD-005",
            )
        self.active_polarity = pol

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScanSignalTemplates:
    """Naming templates for synthesized scan ports/nets (``set_scan_signals``)."""

    scan_in_prefix: str = "ts_si"
    scan_out_prefix: str = "ts_so"
    lockup_prefix: str = "ts_lockup"
    clock_prefix: str = "ts_clk"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ScanPinMapping:
    """Explicit top-level SI/SO pin assignment for a scan chain (``set_scan_pins``)."""

    chain_key: str
    scan_in: str | None = None
    scan_out: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class LockupOptions:
    """Lockup cell insertion rules across domain/edge crossings (``set_lockup_options``)."""

    insert_lockups: bool = True
    lockup_cell_type: str = "latch"  # latch | flop
    clock_domain_lockup: bool = True
    edge_lockup: bool = True

    def __post_init__(self) -> None:
        ct = self.lockup_cell_type.strip().lower()
        if ct not in VALID_LOCKUP_CELL_TYPES:
            raise TessentCommandError(
                f"Invalid lockup cell type '{self.lockup_cell_type}'; allowed: {sorted(VALID_LOCKUP_CELL_TYPES)}.",
                code="CMD-005",
            )
        self.lockup_cell_type = ct

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SiPipeliningOptions:
    """SI/SO pipeline stage configuration (``set_si_pipelining``)."""

    si_stages: int = 0
    so_stages: int = 0
    pipeline_type: str = "posedge"  # posedge | negedge

    def __post_init__(self) -> None:
        if self.si_stages < 0 or self.so_stages < 0:
            raise TessentCommandError("SI/SO pipeline stages must be >= 0.", code="CMD-005")
        pt = self.pipeline_type.strip().lower()
        if pt not in VALID_PIPELINE_EDGES:
            raise TessentCommandError(
                f"Invalid pipeline_type '{self.pipeline_type}'; allowed: {sorted(VALID_PIPELINE_EDGES)}.",
                code="CMD-005",
            )
        self.pipeline_type = pt

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class VirtualChainElement:
    """Ordered member inside a planned virtual scan chain."""

    gate_id: int
    hier_instance: str
    cell_name: str
    clock_domain: str
    clock_edge: str
    power_domain: str | None = None
    cluster: str | None = None
    scan_class: str | None = None
    attribute_set: str | None = None
    segment_name: str | None = None
    lockup_after: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class VirtualChainSpec:
    """Planned virtual scan chain ready for preview or Phase 47 stitching."""

    name: str
    mode_name: str
    family_name: str
    scan_in: str
    scan_out: str
    scan_enable: str
    elements: list[VirtualChainElement] = field(default_factory=list)
    clock_domains: tuple[str, ...] = ()
    clock_edges: tuple[str, ...] = ()
    power_domains: tuple[str, ...] = ()
    predicted_lockups: int = 0
    split_key: str = ""

    @property
    def length(self) -> int:
        return len(self.elements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode_name": self.mode_name,
            "family_name": self.family_name,
            "scan_in": self.scan_in,
            "scan_out": self.scan_out,
            "scan_enable": self.scan_enable,
            "length": self.length,
            "clock_domains": list(self.clock_domains),
            "clock_edges": list(self.clock_edges),
            "power_domains": list(self.power_domains),
            "predicted_lockups": self.predicted_lockups,
            "split_key": self.split_key,
            "elements": [e.to_dict() for e in self.elements],
        }


@dataclass(slots=True)
class VirtualScanModePlan:
    """Per-mode planned chains."""

    mode_name: str
    is_internal: bool = True
    chains: list[VirtualChainSpec] = field(default_factory=list)


@dataclass(slots=True)
class ScanPlanReport:
    """Complete virtual chain allocation report produced by ``analyze_scan_chains``."""

    design_name: str
    total_scannable: int = 0
    total_non_scannable: int = 0
    total_segments: int = 0
    mode_plans: dict[str, VirtualScanModePlan] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def all_chains(self) -> list[VirtualChainSpec]:
        out: list[VirtualChainSpec] = []
        for mp in self.mode_plans.values():
            out.extend(mp.chains)
        return out

    def format_chains_report(self, target_chain: str | None = None, *, verbose: bool = False) -> str:
        chains = self.all_chains
        if target_chain:
            chains = [c for c in chains if c.name == target_chain]
        if not chains:
            return "// No planned scan chains available."
        lines = [
            f"// Planned Scan Chains ({len(chains)} chain(s) across {len(self.mode_plans)} mode(s), "
            f"scannable={self.total_scannable}, non_scannable={self.total_non_scannable}):"
        ]
        for ch in chains:
            clks = ",".join(ch.clock_domains) or "<none>"
            edges = ",".join(ch.clock_edges) or "<none>"
            pwrs = ",".join(ch.power_domains)
            pwr_part = f" pwr={pwrs}" if pwrs else ""
            lines.append(
                f"  Chain {ch.name} (mode={ch.mode_name}, family={ch.family_name}): "
                f"len={ch.length} SI={ch.scan_in} SO={ch.scan_out} SE={ch.scan_enable} "
                f"clks={clks} edges={edges}{pwr_part} lockups={ch.predicted_lockups}"
            )
            if verbose:
                seq = " -> ".join(
                    f"{e.hier_instance}({e.clock_domain}/{e.clock_edge})" + (" [LOCKUP]" if e.lockup_after else "")
                    for e in ch.elements
                )
                lines.append(f"    order: {ch.scan_in} -> {seq} -> {ch.scan_out}")
        return "\n".join(lines)

    def format_scan_volume_report(self, *, pattern_count: int = 100) -> str:
        chains = self.all_chains
        if not chains:
            return "// Scan Volume: 0 planned/traced scan cells."
        max_len = max(c.length for c in chains)
        total_flops = sum(c.length for c in chains)
        total_lockups = sum(c.predicted_lockups for c in chains)
        total_shift_cycles = max_len * max(1, pattern_count)
        return (
            f"// Scan Volume Estimate:\n"
            f"  chains={len(chains)} total_scan_cells={total_flops} non_scan={self.total_non_scannable}\n"
            f"  max_chain_length={max_len} min_chain_length={min(c.length for c in chains)} "
            f"predicted_lockups={total_lockups}\n"
            f"  est_shift_cycles_per_pattern={max_len} est_total_cycles({pattern_count}_pats)={total_shift_cycles}"
        )


# =============================================================================
# Allocation Units & Planning Engine (Non-Mutating)
# =============================================================================


@dataclass(slots=True)
class _AllocUnit:
    elements: list[VirtualChainElement]
    split_key: tuple[str | None, ...]
    clock_domain: str
    clock_edge: str
    sort_name: str
    is_segment: bool = False

    @property
    def length(self) -> int:
        return len(self.elements)


class ScanChainPlanner:
    """Computes non-mutating virtual scan chain partitions across modes and families."""

    def __init__(
        self,
        *,
        options: ScanInsertionOptions | None = None,
        scan_enable: ScanEnableSpec | None = None,
        signal_templates: ScanSignalTemplates | None = None,
        lockup_options: LockupOptions | None = None,
        si_pipelining: SiPipeliningOptions | None = None,
    ) -> None:
        self.options = options or ScanInsertionOptions()
        self.scan_enable = scan_enable or ScanEnableSpec()
        self.signal_templates = signal_templates or ScanSignalTemplates()
        self.lockup_options = lockup_options or LockupOptions()
        self.si_pipelining = si_pipelining or SiPipeliningOptions()
        self.families: dict[str, ScanChainFamilySpec] = {}
        self.scan_pins: dict[str, ScanPinMapping] = {}

    def register_mode(
        self,
        scan_modes: dict[str, ScanMode],
        mode_name: str,
        *,
        enable_pin: str | None = None,
        enable_polarity: str = "1",
        is_internal: bool = True,
        chain_families: Sequence[str] = (),
        edt_instance: str | None = None,
    ) -> ScanMode:
        """Register or update a :class:`ScanMode`, enforcing the 64-mode capacity limit."""
        if mode_name not in scan_modes and len(scan_modes) >= MAX_SCAN_MODES:
            raise TessentCommandError(
                f"Cannot create scan mode '{mode_name}': maximum of {MAX_SCAN_MODES} scan modes exceeded.",
                code="CMD-018",
            )
        enable_map = {enable_pin: str(enable_polarity)} if enable_pin else {}
        fams = tuple(dict.fromkeys(str(f) for f in chain_families)) if chain_families else ("default",)
        existing = scan_modes.get(mode_name)
        mode = ScanMode(
            name=mode_name,
            mode_enable=enable_map,
            chains=list(existing.chains) if existing else [],
            chain_families=fams,
            is_internal=is_internal,
            edt_instance=edt_instance,
        )
        scan_modes[mode_name] = mode
        return mode

    def plan(
        self,
        ctx: DrcContext,
        *,
        segments: Mapping[str, ScanSegmentSpec] | None = None,
        scannability: ScannabilityReport | None = None,
    ) -> ScanPlanReport:
        """Allocate virtual balanced scan chains without mutating ``ctx.design``."""
        fm = ctx.flat_model
        design = ctx.design
        design_name = fm.design_name if fm else (design.top_module if design else "<none>")
        cls_rep = scannability or ScanElementClassifier().classify(ctx)
        report = ScanPlanReport(
            design_name=design_name,
            total_scannable=len(cls_rep.scannable_elements),
            total_non_scannable=len(cls_rep.non_scannable_elements),
        )
        if fm is None or design is None:
            return report

        candidates = [
            el for el in cls_rep.scannable_elements if not el.is_non_scannable and el.scan_role != "lockup"
        ]
        inst_attrs = _collect_extended_instance_attrs(design)
        seg_map = dict(segments or {})
        report.total_segments = len(seg_map)

        # Resolve target scan modes (default single "internal" mode if none defined yet)
        if ctx.scan_modes:
            target_modes = dict(ctx.scan_modes)
        else:
            target_modes = {"internal": ScanMode(name="internal", chain_families=tuple(self.families.keys()) or ("default",))}

        for mode_name, mode in target_modes.items():
            mode_plan = VirtualScanModePlan(mode_name=mode_name, is_internal=mode.is_internal)
            fam_names = list(mode.chain_families) if mode.chain_families else (list(self.families.keys()) or ["default"])

            # Filter elements per family if custom families declare filter_pattern
            assigned_to_custom: set[int] = set()
            family_slices: list[tuple[str, ScanChainFamilySpec | None, list[ScanElement]]] = []
            for fn in fam_names:
                fam_spec = self.families.get(fn)
                if fam_spec is not None and fam_spec.filter_pattern:
                    matched = [
                        el for el in candidates if fam_spec.filter_pattern in el.hier_instance
                    ]
                    assigned_to_custom.update(el.gate_id for el in matched)
                    family_slices.append((fn, fam_spec, matched))
                elif fn == "default":
                    family_slices.append((fn, fam_spec, []))
                else:
                    family_slices.append((fn, fam_spec, list(candidates)))

            # Remaining un-assigned candidates fall into 'default' (or all if single default family)
            rem = [el for el in candidates if el.gate_id not in assigned_to_custom]
            for idx_s, (fn, fspec, slice_els) in enumerate(family_slices):
                if fn == "default" and not slice_els:
                    family_slices[idx_s] = (fn, fspec, rem)

            chain_global_idx = 0
            for fn, fspec, slice_els in family_slices:
                if not slice_els:
                    continue
                eff_opts = _merge_family_options(self.options, fspec)
                units = _build_alloc_units(
                    slice_els,
                    inst_attrs=inst_attrs,
                    segments=seg_map if eff_opts.preserve_segments else {},
                    opts=eff_opts,
                )
                planned_chains, chain_global_idx = _partition_and_order_units(
                    units=units,
                    opts=eff_opts,
                    lockup_opts=self.lockup_options,
                    mode_name=mode_name,
                    family_name=fn,
                    family_spec=fspec,
                    se_spec=self.scan_enable,
                    templates=self.signal_templates,
                    pin_map=self.scan_pins,
                    start_idx=chain_global_idx,
                )
                mode_plan.chains.extend(planned_chains)

            report.mode_plans[mode_name] = mode_plan

        return report


# =============================================================================
# Internal Helpers
# =============================================================================


def _lookup_inst(design: DesignIR, hier_inst: str) -> Instance | None:
    parts = [p for p in hier_inst.strip("/").split("/") if p]
    if not parts or design.top_module not in design.modules:
        return None
    cur = design.modules[design.top_module]
    for step in parts[:-1]:
        sub_inst = cur.instances.get(step)
        if sub_inst is None or sub_inst.cell_or_module not in design.modules:
            return None
        cur = design.modules[sub_inst.cell_or_module]
    return cur.instances.get(parts[-1])


def _collect_extended_instance_attrs(design: DesignIR) -> dict[str, dict[str, str]]:
    """Collect ``cluster``, ``scan_class``, and ``attribute_set`` labels from DesignIR."""
    out: dict[str, dict[str, str]] = {}
    if design.top_module not in design.modules:
        return out

    def _walk(mod_name: str, prefix: str) -> None:
        mod = design.modules.get(mod_name)
        if mod is None:
            return
        for iname, inst in mod.instances.items():
            hp = f"{prefix}/{iname}" if prefix else iname
            if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                _walk(inst.cell_or_module, hp)
            else:
                attrs = inst.attributes
                out[hp] = {
                    "cluster": str(attrs.get("cluster") or attrs.get("scan_cluster") or mod_name),
                    "scan_class": str(attrs.get("class") or attrs.get("scan_class") or "default"),
                    "attribute_set": str(attrs.get("attribute_set") or attrs.get("scan_attribute_set") or "default"),
                }

    _walk(design.top_module, "")
    return out


def _merge_family_options(base: ScanInsertionOptions, fam: ScanChainFamilySpec | None) -> ScanInsertionOptions:
    if fam is None:
        return base
    return ScanInsertionOptions(
        chain_count=fam.chain_count if fam.chain_count is not None else base.chain_count,
        chain_length=fam.chain_length if fam.chain_length is not None else base.chain_length,
        single_clock_domain_chains=(
            fam.single_clock_domain_chains
            if fam.single_clock_domain_chains is not None
            else base.single_clock_domain_chains
        ),
        single_clock_edge_chains=(
            fam.single_clock_edge_chains
            if fam.single_clock_edge_chains is not None
            else base.single_clock_edge_chains
        ),
        single_power_domain_chains=(
            fam.single_power_domain_chains
            if fam.single_power_domain_chains is not None
            else base.single_power_domain_chains
        ),
        single_cluster_chains=(
            fam.single_cluster_chains
            if fam.single_cluster_chains is not None
            else base.single_cluster_chains
        ),
        single_class_chains=(
            fam.single_class_chains
            if fam.single_class_chains is not None
            else base.single_class_chains
        ),
        single_attribute_set_chains=(
            fam.single_attribute_set_chains
            if fam.single_attribute_set_chains is not None
            else base.single_attribute_set_chains
        ),
        order_falling_before_rising=base.order_falling_before_rising,
        preserve_segments=base.preserve_segments,
        clock_edge_policy=base.clock_edge_policy,
    )


def _element_split_key(
    el: ScanElement,
    ext: Mapping[str, str],
    opts: ScanInsertionOptions,
) -> tuple[str | None, ...]:
    clk = el.clock_domain or "<default>"
    edge = el.clock_edge or "posedge"
    pwr = el.power_domain or "DEFAULT"
    cluster = ext.get("cluster", "top")
    sclass = ext.get("scan_class", "default")
    aset = ext.get("attribute_set", "default")
    return (
        clk if opts.single_clock_domain_chains else None,
        edge if opts.single_clock_edge_chains else None,
        pwr if opts.single_power_domain_chains else None,
        cluster if opts.single_cluster_chains else None,
        sclass if opts.single_class_chains else None,
        aset if opts.single_attribute_set_chains else None,
    )


def _to_virtual_element(
    el: ScanElement,
    ext: Mapping[str, str],
    *,
    segment_name: str | None = None,
) -> VirtualChainElement:
    return VirtualChainElement(
        gate_id=el.gate_id,
        hier_instance=el.hier_instance,
        cell_name=el.cell_name,
        clock_domain=el.clock_domain or "<default>",
        clock_edge=el.clock_edge or "posedge",
        power_domain=el.power_domain,
        cluster=ext.get("cluster"),
        scan_class=ext.get("scan_class"),
        attribute_set=ext.get("attribute_set"),
        segment_name=segment_name,
    )


def _build_alloc_units(
    elements: Sequence[ScanElement],
    *,
    inst_attrs: Mapping[str, dict[str, str]],
    segments: Mapping[str, ScanSegmentSpec],
    opts: ScanInsertionOptions,
) -> list[_AllocUnit]:
    """Group pre-existing scan segment instances together and wrap remaining flops individually."""
    seg_buckets: dict[str, list[VirtualChainElement]] = {}
    seg_split_ref: dict[str, tuple[str | None, ...]] = {}
    used_gids: set[int] = set()

    for sname in sorted(segments):
        seg = segments[sname]
        matched: list[tuple[ScanElement, dict[str, str]]] = []
        for el in elements:
            if el.gate_id in used_gids:
                continue
            if el.hier_instance == sname or el.hier_instance.startswith(f"{sname}/"):
                matched.append((el, inst_attrs.get(el.hier_instance, {})))
        if matched:
            matched.sort(key=lambda pair: pair[0].hier_instance)
            ves = []
            for el, ext in matched:
                used_gids.add(el.gate_id)
                ves.append(_to_virtual_element(el, ext, segment_name=sname))
            first_el, first_ext = matched[0]
            seg_buckets[sname] = ves
            seg_split_ref[sname] = _element_split_key(first_el, first_ext, opts)

    units: list[_AllocUnit] = []
    for sname, ves in seg_buckets.items():
        units.append(
            _AllocUnit(
                elements=ves,
                split_key=seg_split_ref[sname],
                clock_domain=ves[0].clock_domain,
                clock_edge=ves[0].clock_edge,
                sort_name=sname,
                is_segment=True,
            )
        )

    for el in elements:
        if el.gate_id in used_gids:
            continue
        ext = inst_attrs.get(el.hier_instance, {})
        ve = _to_virtual_element(el, ext)
        units.append(
            _AllocUnit(
                elements=[ve],
                split_key=_element_split_key(el, ext, opts),
                clock_domain=ve.clock_domain,
                clock_edge=ve.clock_edge,
                sort_name=ve.hier_instance,
                is_segment=False,
            )
        )
    return units


def _apportion_chain_counts(
    bucket_weights: Sequence[int],
    requested_total: int,
) -> list[int]:
    """Distribute ``requested_total`` chains proportionally across non-empty buckets."""
    n = len(bucket_weights)
    if n == 0:
        return []
    total_w = sum(bucket_weights)
    if requested_total < n:
        raise TessentCommandError(
            f"Requested -chain_count {requested_total} cannot satisfy {n} split constraint bucket(s).",
            code="CMD-018",
        )
    counts = [1] * n
    rem = requested_total - n
    while rem > 0:
        # Allocate extra chain to bucket with highest average elements-per-chain
        best = max(range(n), key=lambda i: (bucket_weights[i] / counts[i], -i))
        counts[best] += 1
        rem -= 1
    _ = total_w
    return counts


def _partition_and_order_units(
    *,
    units: Sequence[_AllocUnit],
    opts: ScanInsertionOptions,
    lockup_opts: LockupOptions,
    mode_name: str,
    family_name: str,
    family_spec: ScanChainFamilySpec | None,
    se_spec: ScanEnableSpec,
    templates: ScanSignalTemplates,
    pin_map: Mapping[str, ScanPinMapping],
    start_idx: int,
) -> tuple[list[VirtualChainSpec], int]:
    buckets: dict[tuple[str | None, ...], list[_AllocUnit]] = {}
    for u in units:
        buckets.setdefault(u.split_key, []).append(u)

    sorted_keys = sorted(buckets.keys(), key=lambda k: tuple("" if x is None else x for x in k))
    bucket_weights = [sum(u.length for u in buckets[k]) for k in sorted_keys]

    if opts.chain_length is not None:
        bucket_counts = [max(1, math.ceil(w / opts.chain_length)) for w in bucket_weights]
    elif opts.chain_count is not None:
        bucket_counts = _apportion_chain_counts(bucket_weights, opts.chain_count)
    else:
        bucket_counts = [1] * len(sorted_keys)

    chains: list[VirtualChainSpec] = []
    idx = start_idx

    for key, k_chains in zip(sorted_keys, bucket_counts):
        b_units = sorted(
            buckets[key],
            key=lambda u: (0 if (opts.order_falling_before_rising and u.clock_edge == "negedge") else 1, u.clock_domain, u.sort_name),
        )
        # Pack segments first, then balance remaining singletons evenly (greedy min-load bin packing)
        k_chains = min(k_chains, max(1, len(b_units)))
        bins: list[list[_AllocUnit]] = [[] for _ in range(k_chains)]
        bin_loads: list[int] = [0] * k_chains

        # Respect sequential edge grouping while keeping loads balanced within +/-1
        seg_units = [u for u in b_units if u.is_segment]
        single_units = [u for u in b_units if not u.is_segment]
        for su in seg_units:
            b_idx = min(range(k_chains), key=lambda bi: (bin_loads[bi], bi))
            bins[b_idx].append(su)
            bin_loads[b_idx] += su.length
        for uu in single_units:
            b_idx = min(range(k_chains), key=lambda bi: (bin_loads[bi], bi))
            bins[b_idx].append(uu)
            bin_loads[b_idx] += uu.length

        for b_idx in range(k_chains):
            if not bins[b_idx]:
                continue
            flat_els: list[VirtualChainElement] = []
            # Order units inside each chain: falling-edge before rising-edge when mixed
            ordered_units = sorted(
                bins[b_idx],
                key=lambda u: (
                    0 if (opts.order_falling_before_rising and u.clock_edge == "negedge") else 1,
                    u.clock_domain,
                    u.sort_name,
                ),
            )
            for u in ordered_units:
                flat_els.extend(u.elements)

            # Predict lockup transitions along adjacent elements
            annotated: list[VirtualChainElement] = []
            lockup_cnt = 0
            for pos, el in enumerate(flat_els):
                need_lk = False
                if lockup_opts.insert_lockups and pos + 1 < len(flat_els):
                    nxt = flat_els[pos + 1]
                    dom_cross = lockup_opts.clock_domain_lockup and (el.clock_domain != nxt.clock_domain)
                    edge_cross = lockup_opts.edge_lockup and (el.clock_edge == "posedge" and nxt.clock_edge == "negedge")
                    need_lk = dom_cross or edge_cross
                if need_lk:
                    lockup_cnt += 1
                annotated.append(
                    VirtualChainElement(
                        gate_id=el.gate_id,
                        hier_instance=el.hier_instance,
                        cell_name=el.cell_name,
                        clock_domain=el.clock_domain,
                        clock_edge=el.clock_edge,
                        power_domain=el.power_domain,
                        cluster=el.cluster,
                        scan_class=el.scan_class,
                        attribute_set=el.attribute_set,
                        segment_name=el.segment_name,
                        lockup_after=need_lk,
                    )
                )

            cname = f"{family_name}_c{idx}" if family_name != "default" else f"chain_{idx}"
            pm = pin_map.get(cname) or pin_map.get(str(idx))
            si_default = (
                f"{family_spec.si_template}{idx}"
                if (family_spec and family_spec.si_template)
                else f"{templates.scan_in_prefix}[{idx}]"
            )
            so_default = (
                f"{family_spec.so_template}{idx}"
                if (family_spec and family_spec.so_template)
                else f"{templates.scan_out_prefix}[{idx}]"
            )
            si_pin = pm.scan_in if (pm and pm.scan_in) else si_default
            so_pin = pm.scan_out if (pm and pm.scan_out) else so_default
            se_pin = (family_spec.scan_enable if (family_spec and family_spec.scan_enable) else None) or se_spec.signal_name

            chains.append(
                VirtualChainSpec(
                    name=cname,
                    mode_name=mode_name,
                    family_name=family_name,
                    scan_in=si_pin,
                    scan_out=so_pin,
                    scan_enable=se_pin,
                    elements=annotated,
                    clock_domains=tuple(dict.fromkeys(e.clock_domain for e in annotated)),
                    clock_edges=tuple(dict.fromkeys(e.clock_edge for e in annotated)),
                    power_domains=tuple(dict.fromkeys(e.power_domain for e in annotated if e.power_domain)),
                    predicted_lockups=lockup_cnt,
                    split_key=",".join(str(x) for x in key if x is not None),
                )
            )
            idx += 1

    return chains, idx


def plan_scan_chains(
    ctx: DrcContext,
    *,
    options: ScanInsertionOptions | None = None,
    segments: Mapping[str, ScanSegmentSpec] | None = None,
) -> ScanPlanReport:
    """Convenience entry point to compute virtual scan chains without mutating ``DesignIR``."""
    return ScanChainPlanner(options=options).plan(ctx, segments=segments)


# =============================================================================
# Phase 47: FF-to-SDFF Replacement & Multi-Mode Chain Stitching (ScanInserter)
# =============================================================================


@dataclass(slots=True)
class ScanInsertionResult:
    """Summary of FF-to-SDFF replacement and hierarchical/multi-mode chain stitching."""

    replaced_flops: int = 0
    preserved_segments: int = 0
    preserved_hard_modules: int = 0
    stitched_chains: int = 0
    stitched_modes: int = 0
    mode_muxes_inserted: int = 0
    shared_so_muxes_inserted: int = 0
    ports_added: list[str] = field(default_factory=list)
    stitched_chain_names: list[str] = field(default_factory=list)
    stitched_segment_names: list[str] = field(default_factory=list)

    def format_summary(self) -> str:
        return (
            f"replaced_flops={self.replaced_flops}, stitched_chains={self.stitched_chains}, "
            f"stitched_modes={self.stitched_modes}, segments_preserved={self.preserved_segments}, "
            f"mode_muxes={self.mode_muxes_inserted}, shared_so_muxes={self.shared_so_muxes_inserted}"
        )


@dataclass(slots=True)
class _Endpoint:
    """Resolved scan hop endpoint (standalone SDFF or atomic segment instance)."""

    key: str
    is_segment: bool
    mod: ModuleDef
    inst: Instance | None
    in_pin: str
    out_pin: str
    out_ref: tuple[BitRef, ...]
    gate_id: int = -1


class ScanInserter:
    """Replaces FFs with library SDFFs and stitches single/multi-mode hierarchical chains."""

    def insert(
        self,
        design: DesignIR,
        flat_model: FlatModel,
        *,
        cell_registry: CellLibraryRegistry | None,
        planner: ScanChainPlanner,
        scan_modes: dict[str, ScanMode],
        segments: Mapping[str, ScanSegmentSpec] | None = None,
        si_connections: Sequence[str] = (),
        so_connections: Sequence[str] = (),
        existing_plan: ScanPlanReport | None = None,
    ) -> ScanInsertionResult:
        res = ScanInsertionResult()
        top_mod = design.get_top_module()
        before_ports = set(top_mod.ports.keys())
        seg_map = dict(segments or {})

        drc_ctx = DrcContext(
            design=design,
            flat_model=flat_model,
            cell_registry=cell_registry,
            scan_modes=scan_modes,
        )
        plan = existing_plan or planner.plan(drc_ctx, segments=seg_map)
        all_planned = plan.all_chains
        if not all_planned:
            return res

        # 0. Apply explicit -si_connections / -so_connections overrides per chain index
        _apply_io_connection_overrides(all_planned, si_connections, so_connections)

        # 1. Identify hard modules / dont_touch blocks & segment member instances
        hard_insts, hard_mods = _collect_hard_blocks(design)
        res.preserved_hard_modules = len(hard_mods)
        seg_member_insts: set[str] = set()
        for ch in all_planned:
            for el in ch.elements:
                if el.segment_name:
                    seg_member_insts.add(el.hier_instance)

        # 2. Allocate top-level SI/SO/SE ports on top_mod
        _allocate_top_scan_ports(design, top_mod, all_planned)

        # 3. Replace non-scan DFFs with library SDFF equivalents (skipping segments & hard blocks)
        replaced_set: set[str] = set()
        endpoints: dict[str, _Endpoint] = {}
        counter = int(design.attributes.get("_scan_edit_counter", 1))
        mux_cell, mux_in0, mux_in1, mux_sel, mux_out = _resolve_mux_cell(cell_registry)
        buf_cell, buf_in, buf_out = _resolve_buf_cell(cell_registry)

        for ch in all_planned:
            for el in ch.elements:
                ep_key = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
                if ep_key in endpoints:
                    continue
                if el.segment_name:
                    ep, counter = _resolve_segment_endpoint(
                        design, top_mod, el.segment_name, seg_map[el.segment_name], ep_key, el.gate_id, counter
                    )
                    if ep is not None:
                        endpoints[ep_key] = ep
                        res.preserved_segments += 1
                        res.stitched_segment_names.append(el.segment_name)
                    continue

                if el.hier_instance in hard_insts:
                    continue
                found = _lookup_instance_in_design(design, el.hier_instance)
                if found is None:
                    continue
                mod, inst = found
                if mod.name in hard_mods or mod.is_blackbox:
                    continue

                si_pin, se_pin, q_pin, was_replaced, counter = _convert_or_prepare_sdff(
                    design=design,
                    mod=mod,
                    inst=inst,
                    se_signal=ch.scan_enable,
                    cell_registry=cell_registry,
                    idx=counter,
                )
                if was_replaced and el.hier_instance not in replaced_set:
                    replaced_set.add(el.hier_instance)
                    res.replaced_flops += 1
                q_ref = inst.connections[q_pin]
                endpoints[ep_key] = _Endpoint(
                    key=ep_key,
                    is_segment=False,
                    mod=mod,
                    inst=inst,
                    in_pin=si_pin,
                    out_pin=q_pin,
                    out_ref=q_ref,
                    gate_id=el.gate_id,
                )

        # 4. Collect per-mode SI predecessors & per-SO tail drivers
        dst_mode_sources: dict[tuple[str, str], list[tuple[str, ModuleDef, tuple[BitRef, ...], _Endpoint]]] = {}
        so_mode_tails: dict[str, list[tuple[str, ModuleDef, tuple[BitRef, ...], str]]] = {}

        for mname, mplan in plan.mode_plans.items():
            for ch in mplan.chains:
                hops = _unique_chain_endpoints(ch, endpoints)
                if not hops:
                    continue
                si_ref = _port_name_to_bitref(top_mod, ch.scan_in)
                prev_mod, prev_ref = top_mod, si_ref
                for hop in hops:
                    if hop.is_segment and hop.inst is None:
                        # Top-level external segment: chain tail continues from seg.scan_out
                        prev_mod, prev_ref = hop.mod, hop.out_ref
                        continue
                    dst_mode_sources.setdefault((hop.key, hop.in_pin), []).append(
                        (mname, prev_mod, prev_ref, hop)
                    )
                    prev_mod, prev_ref = hop.mod, hop.out_ref
                so_mode_tails.setdefault(ch.scan_out, []).append((mname, prev_mod, prev_ref, ch.scan_enable))

        # 5. Wire every scan endpoint's SI input (single-mode direct OR multi-mode GEN_MUX2)
        for (_ep_key, pin_name), entries in dst_mode_sources.items():
            target_ep = entries[0][3]
            dst_mod = target_ep.mod
            dst_inst = target_ep.inst
            if dst_inst is None:
                continue

            bridged: list[tuple[str, tuple[BitRef, ...]]] = []
            for mname, src_mod, src_ref, _ in entries:
                bref, counter = _bridge_signal_across_hierarchy(
                    design=design,
                    src_mod=src_mod,
                    src_ref=src_ref,
                    dst_mod=dst_mod,
                    buf_cell=buf_cell,
                    buf_in=buf_in,
                    buf_out=buf_out,
                    idx=counter,
                )
                bridged.append((mname, bref))

            distinct_sigs = list(dict.fromkeys((r[0].net_name, r[0].bit, r[0].const_val) for _, r in bridged))
            if len(distinct_sigs) == 1:
                dst_inst.connections[pin_name] = bridged[0][1]
            else:
                muxed_ref, added_m, counter = _build_mode_mux_chain(
                    design=design,
                    mod=dst_mod,
                    bridged=bridged,
                    scan_modes=scan_modes,
                    mux_cell=mux_cell,
                    mux_in0=mux_in0,
                    mux_in1=mux_in1,
                    mux_sel=mux_sel,
                    mux_out=mux_out,
                    prefix="ts_mode_mux",
                    idx=counter,
                )
                res.mode_muxes_inserted += added_m
                dst_inst.connections[pin_name] = muxed_ref

        # 6. Wire top-level scan_out ports (with multi-mode MUX + shared functional pin MUX!)
        for so_name, tail_entries in so_mode_tails.items():
            bridged_tails: list[tuple[str, tuple[BitRef, ...]]] = []
            for mname, tail_mod, tail_ref, _ in tail_entries:
                bref, counter = _bridge_signal_across_hierarchy(
                    design=design,
                    src_mod=tail_mod,
                    src_ref=tail_ref,
                    dst_mod=top_mod,
                    buf_cell=buf_cell,
                    buf_in=buf_in,
                    buf_out=buf_out,
                    idx=counter,
                )
                bridged_tails.append((mname, bref))

            distinct_tails = list(dict.fromkeys((r[0].net_name, r[0].bit, r[0].const_val) for _, r in bridged_tails))
            if len(distinct_tails) == 1:
                final_tail_ref = bridged_tails[0][1]
            else:
                final_tail_ref, added_m, counter = _build_mode_mux_chain(
                    design=design,
                    mod=top_mod,
                    bridged=bridged_tails,
                    scan_modes=scan_modes,
                    mux_cell=mux_cell,
                    mux_in0=mux_in0,
                    mux_in1=mux_in1,
                    mux_sel=mux_sel,
                    mux_out=mux_out,
                    prefix="ts_so_mode_mux",
                    idx=counter,
                )
                res.mode_muxes_inserted += added_m

            so_ref = _port_name_to_bitref(top_mod, so_name)
            se_sig = tail_entries[0][3]
            used_shared_mux, counter = _drive_top_scan_out(
                top_mod=top_mod,
                so_name=so_name,
                so_ref=so_ref,
                tail_ref=final_tail_ref,
                scan_enable=se_sig,
                mux_cell=mux_cell,
                mux_in0=mux_in0,
                mux_in1=mux_in1,
                mux_sel=mux_sel,
                mux_out=mux_out,
                buf_cell=buf_cell,
                buf_in=buf_in,
                buf_out=buf_out,
                idx=counter,
            )
            if used_shared_mux:
                res.shared_so_muxes_inserted += 1

        # 7. Sync concrete ScanChain objects back into session.scan_modes
        res.stitched_modes = len(plan.mode_plans)
        sc_attr = design.attributes.setdefault("scan_chains", {})
        for mname, mplan in plan.mode_plans.items():
            mode_obj = scan_modes.setdefault(mname, ScanMode(name=mname, is_internal=mplan.is_internal))
            new_chains: list[ScanChain] = []
            for ch in mplan.chains:
                sc = ScanChain(
                    name=ch.name,
                    scan_in=ch.scan_in,
                    scan_out=ch.scan_out,
                    scan_enable=ch.scan_enable,
                    mode_name=mname,
                    family_name=ch.family_name,
                    clock_domain=ch.clock_domains[0] if ch.clock_domains else None,
                )
                for el in ch.elements:
                    if el.gate_id >= 0:
                        sc.element_gate_ids.append(el.gate_id)
                new_chains.append(sc)
                res.stitched_chains += 1
                res.stitched_chain_names.append(ch.name)
                sc_attr[ch.name] = {
                    "scan_in": ch.scan_in,
                    "scan_out": ch.scan_out,
                    "scan_enable": ch.scan_enable,
                    "mode_name": mname,
                    "clock_domain": sc.clock_domain,
                    "length": ch.length,
                }
            mode_obj.chains = new_chains

        design.attributes["_scan_edit_counter"] = counter
        design.attributes["_scan_stitched"] = True
        res.ports_added = sorted(set(top_mod.ports.keys()) - before_ports)
        return res


def _resolve_buf_cell(reg: CellLibraryRegistry | None) -> tuple[str, str, str]:
    if reg is not None and reg.cell_count > 0:
        try:
            cdef = reg.get_dft_cell("buf")
            ins = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.INPUT]
            outs = [pn for pn, pd in cdef.pins.items() if pd.direction == PinDirection.OUTPUT]
            if ins and outs:
                return cdef.name, ins[0], outs[0]
        except Exception:
            pass
    return "GEN_BUF", "A", "Y"


def _apply_io_connection_overrides(
    chains: Sequence[VirtualChainSpec],
    si_conns: Sequence[str],
    so_conns: Sequence[str],
) -> None:
    if si_conns:
        for i, ch in enumerate(chains):
            if i < len(si_conns) and si_conns[i]:
                ch.scan_in = str(si_conns[i])
    if so_conns:
        for i, ch in enumerate(chains):
            if i < len(so_conns) and so_conns[i]:
                ch.scan_out = str(so_conns[i])


def _collect_hard_blocks(design: DesignIR) -> tuple[set[str], set[str]]:
    hard_mods = {
        mname
        for mname, m in design.modules.items()
        if m.is_blackbox or m.attributes.get("is_hard_module") or m.attributes.get("dont_touch")
    }
    hard_insts: set[str] = set()
    if design.top_module in design.modules:
        def _walk(mname: str, prefix: str) -> None:
            m = design.modules.get(mname)
            if m is None:
                return
            is_h = mname in hard_mods
            for iname, inst in m.instances.items():
                hp = f"{prefix}/{iname}" if prefix else iname
                if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                    if is_h or inst.dont_touch or inst.attributes.get("is_hard_module"):
                        hard_mods.add(inst.cell_or_module)
                    _walk(inst.cell_or_module, hp)
                elif is_h or inst.dont_touch or inst.attributes.get("is_hard_module"):
                    hard_insts.add(hp)
        _walk(design.top_module, "")
    return hard_insts, hard_mods


def _parse_bus_pin(pin_name: str) -> tuple[str, int | None]:
    if "[" in pin_name and pin_name.endswith("]"):
        base, idx_s = pin_name[:-1].split("[", 1)
        try:
            return base, int(idx_s)
        except ValueError:
            pass
    return pin_name, None


def _allocate_top_scan_ports(
    design: DesignIR,
    top_mod: ModuleDef,
    chains: Sequence[VirtualChainSpec],
) -> None:
    bus_max: dict[tuple[str, PinDirection], int] = {}
    scalars: list[tuple[str, PinDirection]] = []
    for ch in chains:
        for pname, pdir in ((ch.scan_in, PinDirection.INPUT), (ch.scan_out, PinDirection.OUTPUT)):
            base, bit = _parse_bus_pin(pname)
            if bit is not None:
                key = (base, pdir)
                bus_max[key] = max(bus_max.get(key, 0), bit)
            else:
                scalars.append((base, pdir))

    for (base, pdir), msb in bus_max.items():
        if base in top_mod.ports:
            existing = top_mod.ports[base]
            cur_msb = existing.bit_range.msb if existing.bit_range else 0
            new_msb = max(cur_msb, msb)
            top_mod.ports[base] = Port(name=base, direction=existing.direction, bit_range=BitRange(msb=new_msb, lsb=0))
            top_mod.nets[base] = Net(name=base, bit_range=BitRange(msb=new_msb, lsb=0))
        else:
            top_mod.ports[base] = Port(name=base, direction=pdir, bit_range=BitRange(msb=msb, lsb=0))
            top_mod.nets[base] = Net(name=base, bit_range=BitRange(msb=msb, lsb=0))

    for sname, pdir in scalars:
        if sname not in top_mod.ports:
            top_mod.ports[sname] = Port(name=sname, direction=pdir)
        if sname not in top_mod.nets:
            top_mod.nets[sname] = Net(name=sname)

    # Register unique scan_enable ports
    se_sigs = {ch.scan_enable for ch in chains if ch.scan_enable}
    dsigs = design.attributes.setdefault("dft_signals", {})
    for se in sorted(se_sigs):
        _ensure_top_input_port(top_mod, se)
        if se not in dsigs:
            dsigs[se] = {"signal_type": "scan_enable", "port_name": se, "active_polarity": "1"}


def _port_name_to_bitref(top_mod: ModuleDef, pin_name: str) -> tuple[BitRef, ...]:
    base, bit = _parse_bus_pin(pin_name)
    if bit is not None and base in top_mod.ports and top_mod.ports[base].bit_range is not None:
        return (BitRef(net_name=base, bit=bit),)
    return (BitRef(net_name=pin_name),)


def _convert_or_prepare_sdff(
    *,
    design: DesignIR,
    mod: ModuleDef,
    inst: Instance,
    se_signal: str,
    cell_registry: CellLibraryRegistry | None,
    idx: int,
) -> tuple[str, str, str, bool, int]:
    orig_cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry else None
    was_replaced = False
    target_cdef = orig_cdef

    if orig_cdef is not None and orig_cdef.role != CellRole.SDFF:
        sdff_cdef = cell_registry.get_scan_equivalent(orig_cdef.name) if cell_registry else None
        if sdff_cdef is not None:
            inst.cell_or_module = sdff_cdef.name
            target_cdef = sdff_cdef
            was_replaced = True

    si_pin, se_pin, q_pin = "SI", "SE", "Q"
    if target_cdef is not None:
        si_p = next((p.name for p in target_cdef.pins.values() if p.is_scan_in), None)
        se_p = next((p.name for p in target_cdef.pins.values() if p.is_scan_enable), None)
        so_p = next((p.name for p in target_cdef.pins.values() if p.is_scan_out), None)
        out_p = next((p.name for p in target_cdef.pins.values() if p.direction == PinDirection.OUTPUT), "Q")
        si_pin = si_p or ("SI" if "SI" in target_cdef.pins else si_pin)
        se_pin = se_p or ("SE" if "SE" in target_cdef.pins else se_pin)
        q_pin = so_p or out_p

    local_se = _ensure_signal_in_module(design, mod, se_signal)
    inst.connections[se_pin] = (BitRef(net_name=local_se),)

    q_refs = inst.connections.get(q_pin)
    if not q_refs or q_refs[0].is_constant or not q_refs[0].net_name:
        q_net = f"ts_scan_q_{idx}_n"
        while q_net in mod.nets:
            idx += 1
            q_net = f"ts_scan_q_{idx}_n"
        mod.nets[q_net] = Net(name=q_net)
        inst.connections[q_pin] = (BitRef(net_name=q_net),)
        idx += 1

    return si_pin, se_pin, q_pin, was_replaced, idx


def _resolve_segment_endpoint(
    design: DesignIR,
    top_mod: ModuleDef,
    seg_name: str,
    seg: ScanSegmentSpec,
    ep_key: str,
    gate_id: int,
    idx: int,
) -> tuple[_Endpoint | None, int]:
    found = _lookup_instance_in_design(design, seg_name)
    if found is not None:
        _parent_mod, seg_inst = found
        sub_mod = design.modules.get(seg_inst.cell_or_module)
        if sub_mod is not None:
            si_p = seg.scan_in.split("/")[-1]
            so_p = seg.scan_out.split("/")[-1]
            in_p = next((pn for pn in sub_mod.ports if pn == si_p or pn.lower() == "si"), si_p)
            out_p = next((pn for pn in sub_mod.ports if pn == so_p or pn.lower() == "so"), so_p)
            # Wire segment scan_out into _parent_mod if unconnected
            out_refs = seg_inst.connections.get(out_p)
            if not out_refs or out_refs[0].is_constant:
                seg_net = f"ts_seg_so_{idx}_n"
                while seg_net in _parent_mod.nets:
                    idx += 1
                    seg_net = f"ts_seg_so_{idx}_n"
                _parent_mod.nets[seg_net] = Net(name=seg_net)
                out_refs = (BitRef(net_name=seg_net),)
                seg_inst.connections[out_p] = out_refs
                idx += 1
            return _Endpoint(
                key=ep_key,
                is_segment=True,
                mod=_parent_mod,
                inst=seg_inst,
                in_pin=in_p,
                out_pin=out_p,
                out_ref=out_refs,
                gate_id=gate_id,
            ), idx

    return _Endpoint(
        key=ep_key,
        is_segment=True,
        mod=top_mod,
        inst=None,
        in_pin=seg.scan_in,
        out_pin=seg.scan_out,
        out_ref=(BitRef(net_name=seg.scan_out),),
        gate_id=gate_id,
    ), idx


def _unique_chain_endpoints(ch: VirtualChainSpec, endpoints: Mapping[str, _Endpoint]) -> list[_Endpoint]:
    seen: set[str] = set()
    out: list[_Endpoint] = []
    for el in ch.elements:
        k = f"seg:{el.segment_name}" if el.segment_name else f"cell:{el.hier_instance}"
        if k in seen or k not in endpoints:
            continue
        seen.add(k)
        out.append(endpoints[k])
    return out


def _module_chain_from_top(design: DesignIR, target: ModuleDef) -> list[tuple[ModuleDef, Instance | None]]:
    top_mod = design.get_top_module()
    if target is top_mod:
        return [(top_mod, None)]
    queue: list[list[tuple[ModuleDef, Instance | None]]] = [[(top_mod, None)]]
    visited: set[str] = set()
    while queue:
        path = queue.pop(0)
        cur_mod, _ = path[-1]
        if cur_mod is target:
            return path
        if cur_mod.name in visited:
            continue
        visited.add(cur_mod.name)
        for inst in cur_mod.instances.values():
            if inst.cell_or_module in design.modules and not inst.is_leaf_cell:
                child = design.modules[inst.cell_or_module]
                queue.append(path + [(child, inst)])
    return [(top_mod, None), (target, None)]


def _alloc_unique_bridge_name(design: DesignIR, idx: int) -> tuple[str, int]:
    all_names = {n for m in design.modules.values() for n in (*m.ports.keys(), *m.nets.keys())}
    name = f"ts_scan_link_{idx}"
    while name in all_names:
        idx += 1
        name = f"ts_scan_link_{idx}"
    return name, idx + 1


def _bridge_signal_across_hierarchy(
    *,
    design: DesignIR,
    src_mod: ModuleDef,
    src_ref: tuple[BitRef, ...],
    dst_mod: ModuleDef,
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int]:
    """Bridge ``src_ref`` in ``src_mod`` to an equivalent signal inside ``dst_mod``."""
    if src_mod is dst_mod:
        return src_ref, idx

    src_path = _module_chain_from_top(design, src_mod)
    dst_path = _module_chain_from_top(design, dst_mod)
    lca_i = 0
    while (
        lca_i + 1 < len(src_path)
        and lca_i + 1 < len(dst_path)
        and src_path[lca_i + 1][0] is dst_path[lca_i + 1][0]
    ):
        lca_i += 1
    lca_mod = src_path[lca_i][0]

    # Fast direct downward pass when source sits at LCA (e.g. top_mod -> submod)
    if src_mod is lca_mod and src_ref[0].bit is None and src_ref[0].net_name:
        sig = src_ref[0].net_name
        # Only propagate directly if sig already reaches top or lca_mod matches top
        if lca_mod is design.get_top_module() and sig in lca_mod.ports and lca_mod.ports[sig].direction == PinDirection.INPUT:
            local_sig = _ensure_signal_in_module(design, dst_mod, sig)
            return (BitRef(net_name=local_sig),), idx

    link_name, idx = _alloc_unique_bridge_name(design, idx)

    # Export UP from src_mod -> lca_mod
    if src_mod is lca_mod:
        lca_mod.nets[link_name] = Net(name=link_name)
        b_inst = f"ts_scan_buf_{idx}"
        lca_mod.instances[b_inst] = Instance(
            name=b_inst,
            cell_or_module=buf_cell,
            connections={buf_in: src_ref, buf_out: (BitRef(net_name=link_name),)},
        )
        idx += 1
    else:
        src_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.OUTPUT)
        src_mod.nets[link_name] = Net(name=link_name)
        b_inst = f"ts_scan_buf_{idx}"
        src_mod.instances[b_inst] = Instance(
            name=b_inst,
            cell_or_module=buf_cell,
            connections={buf_in: src_ref, buf_out: (BitRef(net_name=link_name),)},
        )
        idx += 1
        for k in range(len(src_path) - 1, lca_i, -1):
            _, inst_in_parent = src_path[k]
            parent_mod = src_path[k - 1][0]
            if link_name not in parent_mod.nets:
                parent_mod.nets[link_name] = Net(name=link_name)
            if k - 1 > lca_i and link_name not in parent_mod.ports:
                parent_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.OUTPUT)
            if inst_in_parent is not None:
                inst_in_parent.connections[link_name] = (BitRef(net_name=link_name),)

    # Import DOWN from lca_mod -> dst_mod
    for k in range(lca_i + 1, len(dst_path)):
        child_mod, inst_in_parent = dst_path[k]
        parent_mod = dst_path[k - 1][0]
        if link_name not in parent_mod.nets:
            parent_mod.nets[link_name] = Net(name=link_name)
        if link_name not in child_mod.ports:
            child_mod.ports[link_name] = Port(name=link_name, direction=PinDirection.INPUT)
        if link_name not in child_mod.nets:
            child_mod.nets[link_name] = Net(name=link_name)
        if inst_in_parent is not None:
            inst_in_parent.connections[link_name] = (BitRef(net_name=link_name),)

    return (BitRef(net_name=link_name),), idx


def _build_mode_mux_chain(
    *,
    design: DesignIR,
    mod: ModuleDef,
    bridged: Sequence[tuple[str, tuple[BitRef, ...]]],
    scan_modes: Mapping[str, ScanMode],
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    prefix: str,
    idx: int,
) -> tuple[tuple[BitRef, ...], int, int]:
    acc_ref = bridged[0][1]
    added = 0
    for mname, nxt_ref in bridged[1:]:
        mode_obj = scan_modes.get(mname)
        if mode_obj and mode_obj.mode_enable:
            epin, epol = next(iter(mode_obj.mode_enable.items()))
        else:
            epin, epol = f"ts_mode_{mname}", "1"
        l_sel = _ensure_signal_in_module(design, mod, epin)
        out_net = f"{prefix}_{idx}_n"
        while out_net in mod.nets:
            idx += 1
            out_net = f"{prefix}_{idx}_n"
        mod.nets[out_net] = Net(name=out_net)
        m_inst = f"{prefix}_{idx}"
        in0_r, in1_r = (acc_ref, nxt_ref) if str(epol) == "1" else (nxt_ref, acc_ref)
        mod.instances[m_inst] = Instance(
            name=m_inst,
            cell_or_module=mux_cell,
            connections={
                mux_in0: in0_r,
                mux_in1: in1_r,
                mux_sel: (BitRef(net_name=l_sel),),
                mux_out: (BitRef(net_name=out_net),),
            },
        )
        acc_ref = (BitRef(net_name=out_net),)
        added += 1
        idx += 1
    return acc_ref, added, idx


def _drive_top_scan_out(
    *,
    top_mod: ModuleDef,
    so_name: str,
    so_ref: tuple[BitRef, ...],
    tail_ref: tuple[BitRef, ...],
    scan_enable: str,
    mux_cell: str,
    mux_in0: str,
    mux_in1: str,
    mux_sel: str,
    mux_out: str,
    buf_cell: str,
    buf_in: str,
    buf_out: str,
    idx: int,
) -> tuple[bool, int]:
    """Connect ``tail_ref`` to ``so_ref``; wrap existing functional driver with SE-mux if shared."""
    target_key = (so_ref[0].net_name, so_ref[0].bit)
    existing_drv: list[tuple[Instance, str]] = []
    for inst in top_mod.instances.values():
        if inst.name.startswith(("ts_so_", "ts_mode_", "ts_scan_")):
            continue
        for pn, rs in inst.connections.items():
            if pn.upper() in ("Y", "Z", "ZN", "Q", "QN", "SO", "OUT") and rs:
                if (rs[0].net_name, rs[0].bit) == target_key:
                    existing_drv.append((inst, pn))

    if existing_drv:
        func_net = f"ts_func_orig_{idx}_n"
        while func_net in top_mod.nets:
            idx += 1
            func_net = f"ts_func_orig_{idx}_n"
        top_mod.nets[func_net] = Net(name=func_net)
        for inst, pn in existing_drv:
            inst.connections[pn] = (BitRef(net_name=func_net),)
        if (tail_ref[0].net_name, tail_ref[0].bit) == target_key:
            tail_ref = (BitRef(net_name=func_net),)
        mux_inst = f"ts_so_mux_{idx}"
        top_mod.instances[mux_inst] = Instance(
            name=mux_inst,
            cell_or_module=mux_cell,
            connections={
                mux_in0: (BitRef(net_name=func_net),),
                mux_in1: tail_ref,
                mux_sel: (BitRef(net_name=scan_enable),),
                mux_out: so_ref,
            },
        )
        return True, idx + 1

    buf_inst = f"ts_so_buf_{idx}"
    top_mod.instances[buf_inst] = Instance(
        name=buf_inst,
        cell_or_module=buf_cell,
        connections={buf_in: tail_ref, buf_out: so_ref},
    )
    return False, idx + 1


def insert_scan_chains(
    design: DesignIR,
    flat_model: FlatModel,
    *,
    cell_registry: CellLibraryRegistry | None,
    scan_modes: dict[str, ScanMode],
    planner: ScanChainPlanner | None = None,
    segments: Mapping[str, ScanSegmentSpec] | None = None,
    si_connections: Sequence[str] = (),
    so_connections: Sequence[str] = (),
) -> ScanInsertionResult:
    """Convenience entry point to replace FFs with SDFFs and stitch scan chains."""
    return ScanInserter().insert(
        design,
        flat_model,
        cell_registry=cell_registry,
        planner=planner or ScanChainPlanner(),
        scan_modes=scan_modes,
        segments=segments,
        si_connections=si_connections,
        so_connections=so_connections,
    )
