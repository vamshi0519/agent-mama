"""Modular DFT IP Plugin SDK & Base Lifecycle Contracts (Phase 71, M091).

Defines the Layer-2 ``DftPlugin`` interface and pure metadata descriptors for
commands, DRCs, ``DftSpecification`` schemas, execution context, and TSDB
instrument persistence:
- ``register_commands()`` -> ``Sequence[PluginCommandSpec]``
- ``register_drcs()`` -> ``Sequence[PluginDrcSpec]``
- ``config_schemas()`` -> ``Sequence[WrapperSchema]``
- ``create_dft_spec(ctx)`` -> optional section ``ConfigNode``
- ``validate_dft_spec(node, ctx)`` -> semantic error messages
- ``process_dft_spec(node, ctx)`` -> ``PluginProcessResult``
- ``emit_tsdb_instrument(result, ctx)`` -> ``tsdb_outdir/instruments/*.instrument/``

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python
stdlib, Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft.drc_engine``. Never imports ``atpg``, ``sim``, ``shell``,
``agents``, or ``ui``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from agent_mama.core.config_engine import ConfigManager, ConfigNode, WrapperSchema
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import DesignIR, FlatModel, ScanMode
from agent_mama.core.tcd_engine import TcdManager
from agent_mama.core.tsdb import TsdbManager
from agent_mama.dft.drc_engine import DrcEvaluatorFn
from agent_mama.knowledge.drc_kb import DrcRuleSpec


@dataclass(frozen=True, slots=True)
class PluginSwitchDescriptor:
    """Layer-2 command switch metadata converted into Layer-3 ``SwitchSpec`` on attach."""

    name: str
    value_type: str = "string"  # "flag"|"string"|"int"|"float"|"enum"|"list"|"file"|"collection"
    enum_values: tuple[str, ...] = ()
    positional: bool = False
    required: bool = False
    repeatable: bool = False
    help_text: str = ""


@dataclass(frozen=True, slots=True)
class PluginCommandSpec:
    """Command registration payload returned by ``DftPlugin.register_commands()``."""

    name: str
    handler: Callable[[Any, Any], Any]
    chapter: str = "Ch.5"
    category: str = "plugin"
    contexts: tuple[str, ...] = ("*",)
    modes: tuple[str, ...] = ("setup", "analysis", "insertion")
    summary: str = ""
    usage: str = ""
    min_prefix: str | None = None
    aliases: tuple[str, ...] = ()
    switches: tuple[PluginSwitchDescriptor, ...] = ()


@dataclass(frozen=True, slots=True)
class PluginDrcSpec:
    """DRC family evaluator + optional rule definitions returned by ``DftPlugin.register_drcs()``."""

    family: str
    evaluator: DrcEvaluatorFn
    rules: tuple[DrcRuleSpec, ...] = ()


@dataclass(slots=True)
class PluginExecutionContext:
    """Execution context passed across ``DftPlugin`` lifecycle hooks."""

    design: DesignIR | None = None
    design_id: str = "gate"
    flat_model: FlatModel | None = None
    scan_modes: dict[str, ScanMode] = field(default_factory=dict)
    cell_registry: CellLibraryRegistry | None = None
    config: ConfigManager | None = None
    tcd: TcdManager | None = None
    tsdb: TsdbManager | None = None
    spec_node: ConfigNode | None = None
    context_string: str = "dft"
    options: dict[str, Any] = field(default_factory=dict)
    shared_state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PluginProcessResult:
    """Structured result emitted by ``DftPlugin.process_dft_spec()``."""

    plugin_id: str
    spec_section: str
    instrument_type: str
    processed: bool = True
    skipped: bool = False
    summary: str = ""
    created_files: dict[str, str | bytes] = field(default_factory=dict)
    tcd_data: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    modified_design: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "spec_section": self.spec_section,
            "instrument_type": self.instrument_type,
            "processed": self.processed,
            "skipped": self.skipped,
            "summary": self.summary,
            "created_files": sorted(self.created_files.keys()),
            "metadata": dict(self.metadata),
            "modified_design": self.modified_design,
        }


@dataclass(frozen=True, slots=True)
class DftSpecificationReport:
    """Aggregated orchestration report returned by ``DftPluginRegistry.process_dft_specification()``."""

    spec_key: str
    design_name: str
    design_id: str
    plugins_executed: tuple[str, ...]
    skipped_sections: tuple[str, ...]
    instrument_dirs: dict[str, Path]
    results: tuple[PluginProcessResult, ...]

    def format_summary(self) -> str:
        inst_names = ", ".join(f"{k}->{v.name}" for k, v in self.instrument_dirs.items()) or "none"
        return (
            f"// Note: process_dft_specification ({self.spec_key}, design={self.design_name}, "
            f"id={self.design_id}): executed={len(self.plugins_executed)} plugin(s) "
            f"[{', '.join(self.plugins_executed) or 'none'}], instruments=[{inst_names}]."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_key": self.spec_key,
            "design_name": self.design_name,
            "design_id": self.design_id,
            "plugins_executed": list(self.plugins_executed),
            "skipped_sections": list(self.skipped_sections),
            "instrument_dirs": {k: str(v) for k, v in self.instrument_dirs.items()},
            "results": [r.to_dict() for r in self.results],
        }


class DftPlugin(ABC):
    """Abstract base class for all modular Stage K DFT IP plugins."""

    plugin_id: str = ""
    spec_section: str = ""
    instrument_type: str = ""
    priority: int = 100
    dependencies: tuple[str, ...] = ()
    description: str = ""

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        """Return custom commands/switches to bind on the shell dispatcher."""
        return ()

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        """Return DRC family evaluators and optional rules to bind on ``DrcEngine``."""
        return ()

    def config_schemas(self) -> Sequence[WrapperSchema]:
        """Return optional ``ConfigSchemaRegistry`` schemas for ``DftSpecification`` sections."""
        return ()

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        """Build default ``DftSpecification`` section subtree for this plugin."""
        _ = ctx
        sec = self.spec_section or self.plugin_id
        return ConfigNode(wrapper_type=sec) if sec else None

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        """Validate plugin-specific ``ConfigNode`` semantics; return list of error strings."""
        _ = (node, ctx)
        return []

    @abstractmethod
    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        """Synthesize/insert this plugin's DFT IP against ``ctx.design`` / ``ctx``."""

    def emit_tsdb_instrument(
        self,
        result: PluginProcessResult,
        ctx: PluginExecutionContext,
    ) -> Path | None:
        """Persist instrument collateral into ``tsdb_outdir/instruments/``."""
        if ctx.tsdb is None or result.skipped or not result.processed:
            return None
        dname = ctx.design.top_module if ctx.design is not None else "design"
        itype = result.instrument_type or self.instrument_type or self.plugin_id or "dft"
        tcd_payload: dict[str, Any] = dict(result.tcd_data) if result.tcd_data is not None else {
            "plugin_id": self.plugin_id,
            "spec_section": result.spec_section,
            "instrument_type": itype,
            "design_name": dname,
            "design_id": ctx.design_id,
        }
        return ctx.tsdb.write_instrument_container(
            design_name=dname,
            design_id=ctx.design_id,
            instrument_type=itype,
            context=ctx.context_string,
            files=result.created_files,
            tcd_data=tcd_payload,
            metadata={"plugin_id": self.plugin_id, "summary": result.summary, **result.metadata},
            replace=bool(ctx.options.get("replace", True)),
        )


__all__ = [
    "DftPlugin",
    "DftSpecificationReport",
    "PluginCommandSpec",
    "PluginDrcSpec",
    "PluginExecutionContext",
    "PluginProcessResult",
    "PluginSwitchDescriptor",
]
