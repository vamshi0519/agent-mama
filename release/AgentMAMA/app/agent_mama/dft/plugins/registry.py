"""DFT Plugin Registry & Topological ``DftSpecification`` Orchestrator (Phase 71, M091).

Coordinates plugin registration, dependency/priority execution ordering,
dynamic DRC/schema binding, and ``create_dft_specification`` /
``validate_dft_specification`` / ``process_dft_specification`` dispatch cleanly.

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``), Layer 1 (``core``), sibling ``dft.drc_engine``, and
``dft.plugins.base``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``,
or ``ui``.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Iterable, Sequence

from agent_mama.core.config_engine import ConfigManager, ConfigNode, ConfigSchemaRegistry
from agent_mama.dft.drc_engine import DrcEngine
from agent_mama.dft.plugins.base import (
    DftPlugin,
    DftSpecificationReport,
    PluginExecutionContext,
    PluginProcessResult,
)
from agent_mama.errors import ConstraintError, TessentCommandError


class DftPluginRegistry:
    """Central registry managing modular DFT IP plugins & ``DftSpecification`` dispatch."""

    def __init__(self) -> None:
        self._plugins: dict[str, DftPlugin] = {}
        self._by_section: dict[str, DftPlugin] = {}

    def clear(self) -> None:
        self._plugins.clear()
        self._by_section.clear()

    def register(self, plugin: DftPlugin, *, replace: bool = False) -> DftPlugin:
        """Register a ``DftPlugin`` instance indexing both ``plugin_id`` and ``spec_section``."""
        pid = (plugin.plugin_id or "").strip()
        if not pid:
            raise ConstraintError("Plugin must define a non-empty 'plugin_id'.", code="CONS-004")
        if pid in self._plugins and not replace:
            raise ConstraintError(f"DFT plugin '{pid}' is already registered.", code="CONS-004")
        section = (plugin.spec_section or pid).strip()
        if section in self._by_section and self._by_section[section].plugin_id != pid and not replace:
            raise ConstraintError(
                f"DftSpecification section '{section}' is already claimed by plugin '{self._by_section[section].plugin_id}'.",
                code="CONS-004",
            )
        if pid in self._plugins:
            old = self._plugins[pid]
            old_sec = (old.spec_section or old.plugin_id).strip()
            self._by_section.pop(old_sec, None)

        self._plugins[pid] = plugin
        self._by_section[section] = plugin
        return plugin

    def unregister(self, plugin_id: str) -> bool:
        plugin = self._plugins.pop(plugin_id, None)
        if plugin is None:
            return False
        sec = (plugin.spec_section or plugin.plugin_id).strip()
        if self._by_section.get(sec) is plugin:
            self._by_section.pop(sec, None)
        return True

    def get(self, plugin_id: str) -> DftPlugin | None:
        return self._plugins.get(plugin_id)

    def get_for_section(self, section_name: str) -> DftPlugin | None:
        if section_name in self._by_section:
            return self._by_section[section_name]
        low = section_name.strip().lower()
        for k, pl in self._by_section.items():
            if k.lower() == low:
                return pl
        return None

    def list_plugins(self) -> tuple[DftPlugin, ...]:
        return tuple(
            sorted(self._plugins.values(), key=lambda p: (p.priority, p.plugin_id))
        )

    def bind_plugin_drcs(self, plugin: DftPlugin, drc_engine: DrcEngine) -> int:
        """Bind all ``PluginDrcSpec`` rules & evaluators from one plugin onto ``drc_engine``."""
        count = 0
        for dspec in plugin.register_drcs():
            for rspec in dspec.rules:
                drc_engine.register_plugin_rule(rspec)
            if hasattr(drc_engine, "register_plugin_evaluator"):
                drc_engine.register_plugin_evaluator(dspec.family, dspec.evaluator)
            else:
                drc_engine.register_evaluator(dspec.family, dspec.evaluator)
            count += 1
        return count

    def bind_drc_engine(self, drc_engine: DrcEngine) -> int:
        """Bind DRCs from all currently registered plugins onto ``drc_engine``."""
        total = 0
        for plugin in self.list_plugins():
            total += self.bind_plugin_drcs(plugin, drc_engine)
        return total

    def bind_plugin_schemas(self, plugin: DftPlugin, schemas: ConfigSchemaRegistry) -> int:
        """Register custom ``WrapperSchema`` definitions from one plugin."""
        count = 0
        for ws in plugin.config_schemas():
            schemas.register_schema(ws)
            count += 1
        return count

    def bind_config_schemas(self, schemas: ConfigSchemaRegistry) -> int:
        """Register all plugin schemas onto ``schemas``."""
        total = 0
        for plugin in self.list_plugins():
            total += self.bind_plugin_schemas(plugin, schemas)
        return total

    def resolve_execution_order(
        self,
        plugin_ids: Iterable[str] | None = None,
    ) -> tuple[DftPlugin, ...]:
        """Topologically sort plugins honoring ``dependencies`` and ``(priority, plugin_id)``."""
        selected = (
            [self._plugins[pid] for pid in plugin_ids if pid in self._plugins]
            if plugin_ids is not None
            else list(self._plugins.values())
        )
        sel_ids = {p.plugin_id for p in selected}
        indegree: dict[str, int] = {p.plugin_id: 0 for p in selected}
        adj: dict[str, list[str]] = {p.plugin_id: [] for p in selected}

        for p in selected:
            for dep in p.dependencies:
                if dep in sel_ids and dep != p.plugin_id:
                    adj[dep].append(p.plugin_id)
                    indegree[p.plugin_id] += 1

        # Kahn's algorithm picking smallest (priority, plugin_id) among 0-indegree nodes
        ready = sorted(
            [pid for pid, deg in indegree.items() if deg == 0],
            key=lambda pid: (self._plugins[pid].priority, pid),
        )
        q: deque[str] = deque(ready)
        ordered: list[DftPlugin] = []

        while q:
            cur = q.popleft()
            ordered.append(self._plugins[cur])
            newly_ready: list[str] = []
            for nxt in adj[cur]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    newly_ready.append(nxt)
            if newly_ready:
                merged = list(q) + newly_ready
                merged.sort(key=lambda pid: (self._plugins[pid].priority, pid))
                q = deque(merged)

        if len(ordered) != len(selected):
            cyclic = sorted(pid for pid, deg in indegree.items() if deg > 0)
            raise ConstraintError(
                f"Cyclic plugin dependency detected among: {', '.join(cyclic)}.",
                code="CONS-004",
            )
        return tuple(ordered)

    def create_dft_specification(
        self,
        config_mgr: ConfigManager,
        ctx: PluginExecutionContext,
        *,
        design_name: str | None = None,
        design_id: str | None = None,
        sections: Sequence[str] = (),
        replace: bool = False,
    ) -> ConfigNode:
        """Create/scaffold a ``DftSpecification`` tree populated by active plugins."""
        dname = design_name or (ctx.design.top_module if ctx.design is not None else "design")
        did = design_id or ctx.design_id or "gate"

        existing = next(
            (
                r
                for r in config_mgr.roots
                if r.wrapper_type == "DftSpecification" and (r.instance_id == dname or dname is None)
            ),
            None,
        )
        if existing is not None:
            if not replace:
                raise TessentCommandError(
                    f"DftSpecification({dname}) already exists. Pass -replace to overwrite.",
                    code="CMD-004",
                )
            config_mgr.roots.remove(existing)

        root = ConfigNode(wrapper_type="DftSpecification", instance_id=dname)
        root.set_property("design_id", did)

        # Ensure plugin schemas are registered before applying defaults
        self.bind_config_schemas(config_mgr.schemas)

        wanted_low = {s.strip().lower() for s in sections if s.strip()}
        ctx.options["requested_sections"] = tuple(sorted(wanted_low))
        for plugin in self.resolve_execution_order():
            sec_name = (plugin.spec_section or plugin.plugin_id).strip()
            if wanted_low and sec_name.lower() not in wanted_low and plugin.plugin_id.lower() not in wanted_low:
                continue
            child = plugin.create_dft_spec(ctx)
            if child is not None:
                root.children.append(child)

        config_mgr.roots.append(root)
        config_mgr.apply_all_defaults()
        return root

    def validate_dft_specification(
        self,
        spec_node: ConfigNode,
        ctx: PluginExecutionContext,
        *,
        config_mgr: ConfigManager | None = None,
        strict_unknown: bool = False,
    ) -> tuple[bool, list[str]]:
        """Validate ``DftSpecification`` tree syntax + plugin-level semantic checks."""
        errs: list[str] = []
        if spec_node.wrapper_type != "DftSpecification":
            errs.append(f"[CONS-003] Expected DftSpecification node, got '{spec_node.wrapper_type}'.")
            return False, errs

        if config_mgr is not None:
            self.bind_config_schemas(config_mgr.schemas)
            config_mgr.schemas.validate_node(
                spec_node,
                path_prefix="",
                strict_unknown=strict_unknown,
                errors=errs,
            )

        for child in spec_node.children:
            plugin = self.get_for_section(child.wrapper_type)
            if plugin is None:
                if strict_unknown:
                    errs.append(
                        f"[CONS-004] No registered DFT plugin found for DftSpecification/{child.wrapper_type}."
                    )
                continue
            errs.extend(plugin.validate_dft_spec(child, ctx))

        return (len(errs) == 0), errs

    def process_dft_specification(
        self,
        spec_node: ConfigNode,
        ctx: PluginExecutionContext,
        *,
        sections: Sequence[str] = (),
        strict_unknown: bool = False,
    ) -> DftSpecificationReport:
        """Execute plugins matching ``spec_node`` children in dependency/priority order."""
        ok, errs = self.validate_dft_specification(
            spec_node,
            ctx,
            config_mgr=ctx.config,
            strict_unknown=strict_unknown,
        )
        if not ok:
            raise ConstraintError(
                "DftSpecification validation failed:\n  " + "\n  ".join(errs),
                code="CONS-004",
            )

        wanted_low = {s.strip().lower() for s in sections if s.strip()}
        # Map child nodes per plugin (preserving spec_node child order cleanly)
        plugin_to_nodes: dict[str, list[ConfigNode]] = {}
        skipped: list[str] = []
        for child in spec_node.children:
            if wanted_low and child.wrapper_type.lower() not in wanted_low:
                skipped.append(child.wrapper_type)
                continue
            pl = self.get_for_section(child.wrapper_type)
            if pl is None:
                skipped.append(child.wrapper_type)
                continue
            plugin_to_nodes.setdefault(pl.plugin_id, []).append(child)

        ordered_plugins = self.resolve_execution_order(plugin_to_nodes.keys())
        executed_ids: list[str] = []
        results: list[PluginProcessResult] = []
        inst_dirs: dict[str, Path] = {}

        did_prop = spec_node.get_property("design_id")
        if did_prop:
            ctx.design_id = str(did_prop)
        ctx.spec_node = spec_node

        for plugin in ordered_plugins:
            for cnode in plugin_to_nodes.get(plugin.plugin_id, ()):
                res = plugin.process_dft_spec(cnode, ctx)
                results.append(res)
                if res.skipped or not res.processed:
                    skipped.append(cnode.wrapper_type)
                    continue
                executed_ids.append(plugin.plugin_id)
                emitted_dir = plugin.emit_tsdb_instrument(res, ctx)
                if emitted_dir is not None:
                    inst_key = res.instrument_type or plugin.instrument_type or plugin.plugin_id
                    inst_dirs[inst_key] = emitted_dir

        dname = ctx.design.top_module if ctx.design is not None else (spec_node.instance_id or "design")
        return DftSpecificationReport(
            spec_key=spec_node.key,
            design_name=dname,
            design_id=ctx.design_id,
            plugins_executed=tuple(executed_ids),
            skipped_sections=tuple(skipped),
            instrument_dirs=inst_dirs,
            results=tuple(results),
        )


__all__ = ["DftPluginRegistry"]
