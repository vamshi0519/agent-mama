"""Stage I Declarative PatternsSpecification DOM & Multi-Step Orchestration Models (Phase 63, M079).

Provides strongly-typed Configuration DOM models and TSDB persistence helpers for
Tessent's declarative ATPG + testbench generation flow:
  - ``PatternsSpecification``
  - ``Patterns``
  - ``SimulationOptions``
  - ``AdvancedOptions``
  - ``TestStep``
  - ``SdfInfo``
  - ``PatternsSpecManager`` (``create_patterns_specification``,
    ``check_patterns_specification``, ``report_patterns_specification``,
    ``delete_patterns_specification``, ``simulation.data_dictionary`` emission)

Strictly **Layer 1** (``agent_mama/core/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), and sibling Layer 1 modules. Must not import
``dft``, ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.config_engine import ConfigNode, ConfigProperty, format_config_node
from agent_mama.core.models import DesignIR, ScanMode
from agent_mama.errors import ConstraintError, TessentCommandError

VALID_SPEC_FAULT_TYPES: frozenset[str] = frozenset({"stuck", "transition", "iddq", "path_delay"})
VALID_COMPRESSION_MODES: frozenset[str] = frozenset({"off", "low", "medium", "high"})
VALID_XFILL_MODES: frozenset[str] = frozenset({"random", "x", "0", "1", "adjacent"})
VALID_EXTRA_FORMATS: frozenset[str] = frozenset({"stil", "wgl", "ascii", "patdb"})


def _parse_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("on", "true", "yes", "1"):
        return True
    if s in ("off", "false", "no", "0"):
        return False
    return default


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class SdfInfo:
    """Timing SDF back-annotation configuration embedded in ``SimulationOptions``."""

    min_sdf: str = ""
    max_sdf: str = ""
    typ_sdf: str = ""
    sdf_scope: str = ""
    delay_mode: str = "typical"  # "minimum" | "maximum" | "typical"

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_sdf": self.min_sdf,
            "max_sdf": self.max_sdf,
            "typ_sdf": self.typ_sdf,
            "sdf_scope": self.sdf_scope,
            "delay_mode": self.delay_mode,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SdfInfo:
        return cls(
            min_sdf=str(raw.get("min_sdf", "")),
            max_sdf=str(raw.get("max_sdf", "")),
            typ_sdf=str(raw.get("typ_sdf", "")),
            sdf_scope=str(raw.get("sdf_scope", "")),
            delay_mode=str(raw.get("delay_mode", "typical")),
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="SdfInfo")
        if self.min_sdf:
            node.set_property("min_sdf", self.min_sdf)
        if self.max_sdf:
            node.set_property("max_sdf", self.max_sdf)
        if self.typ_sdf:
            node.set_property("typ_sdf", self.typ_sdf)
        if self.sdf_scope:
            node.set_property("sdf_scope", self.sdf_scope)
        node.set_property("delay_mode", self.delay_mode)
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode) -> SdfInfo:
        return cls(
            min_sdf=str(node.get_property("min_sdf", "")),
            max_sdf=str(node.get_property("max_sdf", "")),
            typ_sdf=str(node.get_property("typ_sdf", "")),
            sdf_scope=str(node.get_property("sdf_scope", "")),
            delay_mode=str(node.get_property("delay_mode", "typical")),
        )


@dataclass(frozen=True, slots=True)
class SimulationOptions:
    """Verilog testbench, simulation mode, and format emission options."""

    generate_verilog_testbench: bool = True
    parallel: bool = True
    serial: bool = False
    max_loads: int | None = None
    extra_formats: tuple[str, ...] = ()
    run_simulation: bool = False
    sdf_info: SdfInfo | None = None

    def __post_init__(self) -> None:
        for fmt in self.extra_formats:
            if fmt.lower() not in VALID_EXTRA_FORMATS:
                raise ConstraintError(
                    f"Unsupported pattern format '{fmt}' in SimulationOptions; expected {sorted(VALID_EXTRA_FORMATS)}.",
                    code="CONS-005",
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "generate_verilog_testbench": self.generate_verilog_testbench,
            "parallel": self.parallel,
            "serial": self.serial,
            "max_loads": self.max_loads,
            "extra_formats": list(self.extra_formats),
            "run_simulation": self.run_simulation,
            "sdf_info": self.sdf_info.to_dict() if self.sdf_info is not None else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SimulationOptions:
        sdf_raw = raw.get("sdf_info")
        return cls(
            generate_verilog_testbench=_parse_bool(raw.get("generate_verilog_testbench"), True),
            parallel=_parse_bool(raw.get("parallel"), True),
            serial=_parse_bool(raw.get("serial"), False),
            max_loads=int(raw["max_loads"]) if raw.get("max_loads") is not None else None,
            extra_formats=tuple(str(f).lower() for f in raw.get("extra_formats", ())),
            run_simulation=_parse_bool(raw.get("run_simulation"), False),
            sdf_info=SdfInfo.from_dict(sdf_raw) if isinstance(sdf_raw, Mapping) else None,
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="SimulationOptions")
        node.set_property("generate_verilog_testbench", self.generate_verilog_testbench)
        node.set_property("parallel", self.parallel)
        node.set_property("serial", self.serial)
        if self.max_loads is not None:
            node.set_property("max_loads", self.max_loads)
        if self.extra_formats:
            node.set_property("extra_formats", list(self.extra_formats))
        node.set_property("run_simulation", self.run_simulation)
        if self.sdf_info is not None:
            node.children.append(self.sdf_info.to_config_node())
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode) -> SimulationOptions:
        sdf_node = next((c for c in node.children if c.wrapper_type == "SdfInfo"), None)
        extras_raw = node.get_property("extra_formats", ())
        if isinstance(extras_raw, str):
            extras = tuple(t.strip().lower() for t in extras_raw.replace(",", " ").split() if t.strip())
        elif isinstance(extras_raw, (list, tuple)):
            extras = tuple(str(t).strip().lower() for t in extras_raw if str(t).strip())
        else:
            extras = ()
        ml = node.get_property("max_loads")
        return cls(
            generate_verilog_testbench=_parse_bool(node.get_property("generate_verilog_testbench"), True),
            parallel=_parse_bool(node.get_property("parallel"), True),
            serial=_parse_bool(node.get_property("serial"), False),
            max_loads=int(ml) if ml is not None else None,
            extra_formats=extras,
            run_simulation=_parse_bool(node.get_property("run_simulation"), False),
            sdf_info=SdfInfo.from_config_node(sdf_node) if sdf_node is not None else None,
        )


@dataclass(frozen=True, slots=True)
class AdvancedOptions:
    """ATPG engine tuning knobs for ``PatternsSpecification`` / ``TestStep``."""

    abort_limit: int = 100
    compression: str = "medium"  # "off" | "low" | "medium" | "high"
    x_fill: str = "random"  # "random" | "x" | "0" | "1" | "adjacent"
    n_detect: int = 1
    skewed_load: bool = False
    hold_pi: bool = False
    sequential_depth: int = 1
    transparent_latches: bool = False
    random_patterns: bool = True

    def __post_init__(self) -> None:
        if self.compression not in VALID_COMPRESSION_MODES:
            raise ConstraintError(
                f"Invalid compression effort '{self.compression}'; expected {sorted(VALID_COMPRESSION_MODES)}.",
                code="CONS-005",
            )
        if self.x_fill not in VALID_XFILL_MODES:
            raise ConstraintError(
                f"Invalid X-fill policy '{self.x_fill}'; expected {sorted(VALID_XFILL_MODES)}.",
                code="CONS-005",
            )
        if self.abort_limit < 0 or self.n_detect < 1:
            raise ConstraintError(
                f"Invalid abort_limit={self.abort_limit} or n_detect={self.n_detect}.",
                code="CONS-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "abort_limit": self.abort_limit,
            "compression": self.compression,
            "x_fill": self.x_fill,
            "n_detect": self.n_detect,
            "skewed_load": self.skewed_load,
            "hold_pi": self.hold_pi,
            "sequential_depth": self.sequential_depth,
            "transparent_latches": self.transparent_latches,
            "random_patterns": self.random_patterns,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> AdvancedOptions:
        return cls(
            abort_limit=int(raw.get("abort_limit", 100)),
            compression=str(raw.get("compression", "medium")).lower(),
            x_fill=str(raw.get("x_fill", "random")).lower(),
            n_detect=int(raw.get("n_detect", 1)),
            skewed_load=_parse_bool(raw.get("skewed_load"), False),
            hold_pi=_parse_bool(raw.get("hold_pi"), False),
            sequential_depth=int(raw.get("sequential_depth", 1)),
            transparent_latches=_parse_bool(raw.get("transparent_latches"), False),
            random_patterns=_parse_bool(raw.get("random_patterns"), True),
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="AdvancedOptions")
        node.set_property("abort_limit", self.abort_limit)
        node.set_property("compression", self.compression)
        node.set_property("x_fill", self.x_fill)
        node.set_property("n_detect", self.n_detect)
        node.set_property("skewed_load", self.skewed_load)
        node.set_property("hold_pi", self.hold_pi)
        node.set_property("sequential_depth", self.sequential_depth)
        node.set_property("transparent_latches", self.transparent_latches)
        node.set_property("random_patterns", self.random_patterns)
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode) -> AdvancedOptions:
        return cls(
            abort_limit=int(node.get_property("abort_limit", 100)),
            compression=str(node.get_property("compression", "medium")).lower(),
            x_fill=str(node.get_property("x_fill", "random")).lower(),
            n_detect=int(node.get_property("n_detect", 1)),
            skewed_load=_parse_bool(node.get_property("skewed_load"), False),
            hold_pi=_parse_bool(node.get_property("hold_pi"), False),
            sequential_depth=int(node.get_property("sequential_depth", 1)),
            transparent_latches=_parse_bool(node.get_property("transparent_latches"), False),
            random_patterns=_parse_bool(node.get_property("random_patterns"), True),
        )


@dataclass(frozen=True, slots=True)
class TestStep:
    """Single execution step inside a ``Patterns`` block (e.g., stuck or transition)."""

    step_id: str = "step0"
    name: str = "atpg_step"
    fault_type: str = "stuck"
    scan_mode: str = "internal"
    pattern_type: str = "basic_scan"
    pattern_count: int | None = None
    skewed_load: bool | None = None
    advanced_options: AdvancedOptions | None = None

    def __post_init__(self) -> None:
        if self.fault_type not in VALID_SPEC_FAULT_TYPES:
            raise ConstraintError(
                f"Invalid fault_type '{self.fault_type}' in TestStep '{self.step_id}'.",
                code="CONS-005",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "name": self.name,
            "fault_type": self.fault_type,
            "scan_mode": self.scan_mode,
            "pattern_type": self.pattern_type,
            "pattern_count": self.pattern_count,
            "skewed_load": self.skewed_load,
            "advanced_options": self.advanced_options.to_dict() if self.advanced_options is not None else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> TestStep:
        adv_raw = raw.get("advanced_options")
        return cls(
            step_id=str(raw.get("step_id", "step0")),
            name=str(raw.get("name", "atpg_step")),
            fault_type=str(raw.get("fault_type", "stuck")).lower(),
            scan_mode=str(raw.get("scan_mode", "internal")),
            pattern_type=str(raw.get("pattern_type", "basic_scan")),
            pattern_count=int(raw["pattern_count"]) if raw.get("pattern_count") is not None else None,
            skewed_load=_parse_bool(raw["skewed_load"]) if raw.get("skewed_load") is not None else None,
            advanced_options=AdvancedOptions.from_dict(adv_raw) if isinstance(adv_raw, Mapping) else None,
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="TestStep", instance_id=self.step_id)
        node.set_property("name", self.name)
        node.set_property("fault_type", self.fault_type)
        node.set_property("scan_mode", self.scan_mode)
        node.set_property("pattern_type", self.pattern_type)
        if self.pattern_count is not None:
            node.set_property("pattern_count", self.pattern_count)
        if self.skewed_load is not None:
            node.set_property("skewed_load", self.skewed_load)
        if self.advanced_options is not None:
            node.children.append(self.advanced_options.to_config_node())
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode, idx: int = 0) -> TestStep:
        adv_node = next((c for c in node.children if c.wrapper_type == "AdvancedOptions"), None)
        pc = node.get_property("pattern_count")
        sk = node.get_property("skewed_load")
        sid = node.instance_id or str(node.get_property("step_id", f"step{idx}"))
        return cls(
            step_id=sid,
            name=str(node.get_property("name", sid)),
            fault_type=str(node.get_property("fault_type", "stuck")).lower(),
            scan_mode=str(node.get_property("scan_mode", "internal")),
            pattern_type=str(node.get_property("pattern_type", "basic_scan")),
            pattern_count=int(pc) if pc is not None else None,
            skewed_load=_parse_bool(sk) if sk is not None else None,
            advanced_options=AdvancedOptions.from_config_node(adv_node) if adv_node is not None else None,
        )


@dataclass(slots=True)
class Patterns:
    """``Patterns(<id>)`` container holding ordered ``TestStep`` sequences."""

    patterns_id: str = "patterns_0"
    fault_type: str = "stuck"
    scan_mode: str = "internal"
    test_steps: list[TestStep] = field(default_factory=list)
    simulation_options: SimulationOptions | None = None
    advanced_options: AdvancedOptions | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "patterns_id": self.patterns_id,
            "fault_type": self.fault_type,
            "scan_mode": self.scan_mode,
            "test_steps": [ts.to_dict() for ts in self.test_steps],
            "simulation_options": self.simulation_options.to_dict() if self.simulation_options else None,
            "advanced_options": self.advanced_options.to_dict() if self.advanced_options else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Patterns:
        sim_raw = raw.get("simulation_options")
        adv_raw = raw.get("advanced_options")
        return cls(
            patterns_id=str(raw.get("patterns_id", "patterns_0")),
            fault_type=str(raw.get("fault_type", "stuck")).lower(),
            scan_mode=str(raw.get("scan_mode", "internal")),
            test_steps=[TestStep.from_dict(ts) for ts in raw.get("test_steps", ())],
            simulation_options=SimulationOptions.from_dict(sim_raw) if isinstance(sim_raw, Mapping) else None,
            advanced_options=AdvancedOptions.from_dict(adv_raw) if isinstance(adv_raw, Mapping) else None,
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="Patterns", instance_id=self.patterns_id)
        node.set_property("fault_type", self.fault_type)
        node.set_property("scan_mode", self.scan_mode)
        for ts in self.test_steps:
            node.children.append(ts.to_config_node())
        if self.simulation_options is not None:
            node.children.append(self.simulation_options.to_config_node())
        if self.advanced_options is not None:
            node.children.append(self.advanced_options.to_config_node())
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode, idx: int = 0) -> Patterns:
        sim_node = next((c for c in node.children if c.wrapper_type == "SimulationOptions"), None)
        adv_node = next((c for c in node.children if c.wrapper_type == "AdvancedOptions"), None)
        steps = [
            TestStep.from_config_node(c, i)
            for i, c in enumerate(n for n in node.children if n.wrapper_type == "TestStep")
        ]
        pid = node.instance_id or f"patterns_{idx}"
        ft = str(node.get_property("fault_type", "stuck")).lower()
        sm = str(node.get_property("scan_mode", "internal"))
        if not steps:
            steps = [TestStep(step_id=f"{pid}_s0", name=f"{ft}_{sm}", fault_type=ft, scan_mode=sm)]
        return cls(
            patterns_id=pid,
            fault_type=ft,
            scan_mode=sm,
            test_steps=steps,
            simulation_options=SimulationOptions.from_config_node(sim_node) if sim_node is not None else None,
            advanced_options=AdvancedOptions.from_config_node(adv_node) if adv_node is not None else None,
        )


@dataclass(slots=True)
class PatternsSpecification:
    """Top-level ``PatternsSpecification(<design_name>, <patterns_id>)`` DOM tree (Phase 63)."""

    design_name: str
    design_id: str = "gate"
    patterns_id: str = "patterns_0"
    patterns: list[Patterns] = field(default_factory=list)
    simulation_options: SimulationOptions = field(default_factory=SimulationOptions)
    advanced_options: AdvancedOptions = field(default_factory=AdvancedOptions)
    created_at: str = field(default_factory=_utc_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "design_id": self.design_id,
            "patterns_id": self.patterns_id,
            "patterns": [p.to_dict() for p in self.patterns],
            "simulation_options": self.simulation_options.to_dict(),
            "advanced_options": self.advanced_options.to_dict(),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> PatternsSpecification:
        sim_raw = raw.get("simulation_options")
        adv_raw = raw.get("advanced_options")
        return cls(
            design_name=str(raw.get("design_name", "design")),
            design_id=str(raw.get("design_id", "gate")),
            patterns_id=str(raw.get("patterns_id", "patterns_0")),
            patterns=[Patterns.from_dict(p) for p in raw.get("patterns", ())],
            simulation_options=SimulationOptions.from_dict(sim_raw) if isinstance(sim_raw, Mapping) else SimulationOptions(),
            advanced_options=AdvancedOptions.from_dict(adv_raw) if isinstance(adv_raw, Mapping) else AdvancedOptions(),
            created_at=str(raw.get("created_at", _utc_iso())),
        )

    def to_config_node(self) -> ConfigNode:
        node = ConfigNode(wrapper_type="PatternsSpecification", instance_id=f"{self.design_name},{self.patterns_id}")
        node.set_property("design_name", self.design_name)
        node.set_property("design_id", self.design_id)
        node.set_property("patterns_id", self.patterns_id)
        node.children.append(self.simulation_options.to_config_node())
        node.children.append(self.advanced_options.to_config_node())
        for p in self.patterns:
            node.children.append(p.to_config_node())
        return node

    @classmethod
    def from_config_node(cls, node: ConfigNode, *, default_design: str = "design") -> PatternsSpecification:
        inst_parts = [x.strip() for x in (node.instance_id or "").split(",") if x.strip()]
        dname = str(node.get_property("design_name", inst_parts[0] if inst_parts else default_design))
        did = str(node.get_property("design_id", "gate"))
        pid = str(node.get_property("patterns_id", inst_parts[1] if len(inst_parts) > 1 else "patterns_0"))
        sim_node = next((c for c in node.children if c.wrapper_type == "SimulationOptions"), None)
        adv_node = next((c for c in node.children if c.wrapper_type == "AdvancedOptions"), None)
        sim_opts = SimulationOptions.from_config_node(sim_node) if sim_node is not None else SimulationOptions()
        adv_opts = AdvancedOptions.from_config_node(adv_node) if adv_node is not None else AdvancedOptions()

        pat_blocks = [
            Patterns.from_config_node(c, i)
            for i, c in enumerate(n for n in node.children if n.wrapper_type == "Patterns")
        ]
        # Support top-level TestStep children directly under PatternsSpecification too
        top_steps = [
            TestStep.from_config_node(c, i)
            for i, c in enumerate(n for n in node.children if n.wrapper_type == "TestStep")
        ]
        if top_steps:
            pat_blocks.append(
                Patterns(
                    patterns_id=pid,
                    fault_type=top_steps[0].fault_type,
                    scan_mode=top_steps[0].scan_mode,
                    test_steps=top_steps,
                )
            )
        if not pat_blocks:
            ft = str(node.get_property("fault_type", "stuck")).lower()
            pat_blocks.append(
                Patterns(
                    patterns_id=pid,
                    fault_type=ft,
                    test_steps=[TestStep(step_id="step0", name=f"{ft}_default", fault_type=ft)],
                )
            )

        return cls(
            design_name=dname,
            design_id=did,
            patterns_id=pid,
            patterns=pat_blocks,
            simulation_options=sim_opts,
            advanced_options=adv_opts,
        )


@dataclass(frozen=True, slots=True)
class PatternsStepExecutionResult:
    """Captured coverage and generated artifacts from a single executed ``TestStep``."""

    step_id: str
    fault_type: str
    scan_mode: str
    pattern_count: int
    detected_faults: int
    total_faults: int
    test_coverage_pct: float
    fault_coverage_pct: float
    generated_files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "fault_type": self.fault_type,
            "scan_mode": self.scan_mode,
            "pattern_count": self.pattern_count,
            "detected_faults": self.detected_faults,
            "total_faults": self.total_faults,
            "test_coverage_pct": self.test_coverage_pct,
            "fault_coverage_pct": self.fault_coverage_pct,
            "generated_files": list(self.generated_files),
        }


@dataclass(frozen=True, slots=True)
class PatternsSpecExecutionReport:
    """Full summary of ``process_patterns_specification`` execution (M079)."""

    design_name: str
    design_id: str
    patterns_id: str
    patterns_dir: Path
    spec_file: Path
    data_dictionary_path: Path
    step_results: tuple[PatternsStepExecutionResult, ...]
    generated_files: tuple[str, ...]

    def format_summary(self) -> str:
        total_pats = sum(r.pattern_count for r in self.step_results)
        return (
            f"// Note: process_patterns_specification (design={self.design_name}, "
            f"pattern_id={self.patterns_id}, steps={len(self.step_results)}, "
            f"patterns={total_pats}, files={len(self.generated_files)}): "
            f"wrote '{self.data_dictionary_path.name}' in '{self.patterns_dir.name}'."
        )


class PatternsSpecManager:
    """Manages declarative ``PatternsSpecification`` trees and TSDB persistence."""

    def __init__(self) -> None:
        self.specifications: dict[str, PatternsSpecification] = {}
        self.last_execution: PatternsSpecExecutionReport | None = None

    def clear(self) -> None:
        self.specifications.clear()
        self.last_execution = None

    def create_specification(
        self,
        design: DesignIR | None,
        *,
        scan_modes: Mapping[str, ScanMode] = (),
        design_id: str = "gate",
        patterns_id: str = "patterns_0",
        fault_types: Sequence[str] = ("stuck",),
        parallel: bool = True,
        serial: bool = False,
        extra_formats: Sequence[str] = (),
        skewed_load: bool = False,
        sdf_info: SdfInfo | None = None,
        max_loads: int | None = None,
        replace: bool = False,
    ) -> PatternsSpecification:
        dname = design.top_module if design is not None else "design"
        if patterns_id in self.specifications and not replace:
            raise ConstraintError(
                f"PatternsSpecification '{patterns_id}' already exists. Pass -replace to overwrite.",
                code="CONS-004",
            )
        default_mode = next(iter(scan_modes.keys()), "internal")
        steps: list[TestStep] = []
        for idx, ft in enumerate(fault_types):
            ft_low = str(ft).strip().lower()
            steps.append(
                TestStep(
                    step_id=f"step_{idx}",
                    name=f"{ft_low}_{default_mode}",
                    fault_type=ft_low,
                    scan_mode=default_mode,
                    pattern_type="los_transition" if (ft_low == "transition" and skewed_load) else (
                        "loc_transition" if ft_low == "transition" else "basic_scan"
                    ),
                    skewed_load=skewed_load if ft_low == "transition" else None,
                )
            )
        sim_opts = SimulationOptions(
            generate_verilog_testbench=True,
            parallel=parallel,
            serial=serial,
            max_loads=max_loads,
            extra_formats=tuple(str(f).lower() for f in extra_formats),
            sdf_info=sdf_info,
        )
        adv_opts = AdvancedOptions(skewed_load=skewed_load)
        pat_block = Patterns(
            patterns_id=patterns_id,
            fault_type=steps[0].fault_type if steps else "stuck",
            scan_mode=default_mode,
            test_steps=steps,
            simulation_options=sim_opts,
            advanced_options=adv_opts,
        )
        spec = PatternsSpecification(
            design_name=dname,
            design_id=design_id,
            patterns_id=patterns_id,
            patterns=[pat_block],
            simulation_options=sim_opts,
            advanced_options=adv_opts,
        )
        self.specifications[patterns_id] = spec
        return spec

    def get_specification(self, patterns_id: str | None = None) -> PatternsSpecification:
        if not self.specifications:
            raise TessentCommandError(
                "No PatternsSpecification is currently defined. Run create_patterns_specification first.",
                code="CMD-004",
            )
        if patterns_id is not None:
            if patterns_id not in self.specifications:
                raise TessentCommandError(
                    f"PatternsSpecification '{patterns_id}' not found.",
                    code="CMD-004",
                )
            return self.specifications[patterns_id]
        last_key = list(self.specifications.keys())[-1]
        return self.specifications[last_key]

    def delete_specification(self, patterns_id: str | None = None, *, delete_all: bool = False) -> int:
        if delete_all or patterns_id is None:
            cnt = len(self.specifications)
            self.specifications.clear()
            return cnt
        if patterns_id in self.specifications:
            del self.specifications[patterns_id]
            return 1
        return 0

    def check_specification(
        self,
        spec: PatternsSpecification,
        *,
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] = (),
    ) -> list[str]:
        issues: list[str] = []
        if not spec.patterns:
            issues.append(f"PatternsSpecification '{spec.patterns_id}' has no Patterns blocks.")
        for pb in spec.patterns:
            if not pb.test_steps:
                issues.append(f"Patterns block '{pb.patterns_id}' has no TestStep entries.")
            for step in pb.test_steps:
                if step.fault_type not in VALID_SPEC_FAULT_TYPES:
                    issues.append(f"Step '{step.step_id}' has unsupported fault_type '{step.fault_type}'.")
                if scan_modes and step.scan_mode not in scan_modes:
                    issues.append(
                        f"Step '{step.step_id}' references unknown scan_mode '{step.scan_mode}' "
                        f"(available: {sorted(scan_modes)})."
                    )
        if design is not None and spec.design_name != design.top_module:
            issues.append(
                f"Specification design_name '{spec.design_name}' differs from current design '{design.top_module}'."
            )
        if issues:
            raise ConstraintError("; ".join(issues), code="CONS-005")
        return [
            f"PASS: PatternsSpecification '{spec.patterns_id}' validated "
            f"({len(spec.patterns)} block(s), {sum(len(p.test_steps) for p in spec.patterns)} step(s))."
        ]

    def format_report(self, patterns_id: str | None = None) -> str:
        specs = (
            [self.get_specification(patterns_id)]
            if patterns_id is not None
            else list(self.specifications.values())
        )
        if not specs:
            return "// No active PatternsSpecification definitions."
        return "\n".join(format_config_node(sp.to_config_node()) for sp in specs)

    def write_spec_and_dictionary(
        self,
        spec: PatternsSpecification,
        *,
        tsdb_outdir: str | Path,
        step_results: Sequence[PatternsStepExecutionResult],
        design: DesignIR | None = None,
        scan_modes: Mapping[str, ScanMode] = (),
        clock_periods: Mapping[str, float] = (),
        pi_order: Sequence[str] = (),
        po_order: Sequence[str] = (),
        chain_order: Sequence[str] = (),
    ) -> PatternsSpecExecutionReport:
        """Write ``patterns_spec_<pid>`` and ``simulation.data_dictionary`` in TSDB ``patterns/``."""
        root = Path(tsdb_outdir) / "patterns"
        root.mkdir(parents=True, exist_ok=True)
        stem = f"{spec.design_name}_{spec.design_id}"
        spec_file = root / f"{stem}.patterns_spec_{spec.patterns_id}"
        pat_dir = root / f"{stem}.patterns_{spec.patterns_id}"
        pat_dir.mkdir(parents=True, exist_ok=True)

        spec_payload = spec.to_dict()
        spec_file.write_text(json.dumps(spec_payload, indent=2), encoding="utf-8")

        all_files: list[str] = []
        for sr in step_results:
            for gf in sr.generated_files:
                if gf not in all_files:
                    all_files.append(gf)

        (pat_dir / ".tsdb_info").write_text(
            json.dumps(
                {
                    "kind": "patterns",
                    "design_name": spec.design_name,
                    "design_id": spec.design_id,
                    "pattern_id": spec.patterns_id,
                    "created_at": _utc_iso(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        chains_meta: dict[str, Any] = {}
        for sm_name, sm in scan_modes.items():
            for ch in sm.chains:
                chains_meta[ch.name] = {
                    "scan_mode": sm_name,
                    "scan_in": ch.scan_in,
                    "scan_out": ch.scan_out,
                    "scan_enable": ch.scan_enable,
                    "length": ch.length,
                    "clock_domain": ch.clock_domain,
                }

        data_dict_path = pat_dir / "simulation.data_dictionary"
        data_dict = {
            "design_name": spec.design_name,
            "design_id": spec.design_id,
            "pattern_id": spec.patterns_id,
            "created_at": _utc_iso(),
            "simulation_options": spec.simulation_options.to_dict(),
            "advanced_options": spec.advanced_options.to_dict(),
            "sdf_info": spec.simulation_options.sdf_info.to_dict() if spec.simulation_options.sdf_info else None,
            "clock_periods": dict(clock_periods),
            "pi_order": list(pi_order),
            "po_order": list(po_order),
            "chain_order": list(chain_order),
            "chains": chains_meta,
            "test_steps": [sr.to_dict() for sr in step_results],
            "generated_files": list(all_files),
        }
        data_dict_path.write_text(json.dumps(data_dict, indent=2), encoding="utf-8")

        report = PatternsSpecExecutionReport(
            design_name=spec.design_name,
            design_id=spec.design_id,
            patterns_id=spec.patterns_id,
            patterns_dir=pat_dir,
            spec_file=spec_file,
            data_dictionary_path=data_dict_path,
            step_results=tuple(step_results),
            generated_files=tuple(all_files),
        )
        self.last_execution = report
        return report


__all__ = [
    "AdvancedOptions",
    "Patterns",
    "PatternsSpecExecutionReport",
    "PatternsSpecManager",
    "PatternsSpecification",
    "PatternsStepExecutionResult",
    "SdfInfo",
    "SimulationOptions",
    "TestStep",
    "VALID_COMPRESSION_MODES",
    "VALID_EXTRA_FORMATS",
    "VALID_SPEC_FAULT_TYPES",
    "VALID_XFILL_MODES",
]
