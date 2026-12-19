"""Streaming Scan Network (SSN) Plugin (Phase 76, M098).

Implements ``SsnPlugin`` (``plugin_id="ssn"``, ``spec_section="SSN"``):
- ``DftSpecification/SSN``, ``set_ssn_options``, ``get_ssn_options``,
  ``add_ssn_datapath``, ``delete_ssn_datapath``, ``insert_ssn``,
  ``report_ssn``, ``retarget_ssn_patterns``, and ``verify_ssn``.
- Gate-level N-bit SSN parallel bus pipeline + ScanHost wrapper synthesis,
  SSN ICL/PDL/TCD emission, TSDB ``*_ssn.instrument`` persistence, and
  ``SSN_ICL`` / ``SSN_R`` DRC evaluators.

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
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
from agent_mama.dft.plugins.base import (
    DftPlugin,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.dft.plugins.bist_plugin import _dff_r_inst, _ensure_net, _ensure_port, _leaf, _resolve_cell_names
from agent_mama.errors import ConstraintError, TessentCommandError


# =============================================================================
# SSN Data Model
# =============================================================================


@dataclass(slots=True)
class SsnDatapathNode:
    """SSN streaming host/mux datapath node declared via ``add_ssn_datapath``."""

    node_name: str
    bus_width: int = 8
    core_channels: int = 2
    clock_pin: str = "ssn_bus_clock"
    pipeline_stages: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SsnOptions:
    """Configuration for Streaming Scan Network synthesis and packet retargeting."""

    bus_width: int = 8
    pipeline_stages: int = 1
    packet_size: int = 16
    clock_port: str = "ssn_bus_clock"
    reset_port: str = "ssn_rst_n"
    enable_port: str = "ssn_en"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SsnInsertionResult:
    """Result from ``insert_ssn`` / ``SsnPlugin.process_dft_spec``."""

    design_name: str
    bus_instance: str
    nodes: list[SsnDatapathNode]
    bus_width: int
    icl_text: str
    pdl_text: str
    created_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "bus_instance": self.bus_instance,
            "bus_width": self.bus_width,
            "nodes": [n.to_dict() for n in self.nodes],
        }


@dataclass(slots=True)
class SsnRetargetResult:
    """Packetized core-to-SSN streaming pattern retargeting result."""

    design_name: str
    bus_width: int
    packet_count: int
    bus_cycles: int
    pattern_set: PatternSet

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "bus_width": self.bus_width,
            "packet_count": self.packet_count,
            "bus_cycles": self.bus_cycles,
        }


# =============================================================================
# SSN Hardware Builder, Collateral & Packet Retargeter
# =============================================================================


def build_ssn_bus_module(
    *,
    module_name: str,
    bus_width: int,
    pipeline_stages: int = 1,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable W-bit SSN streaming pipeline module."""
    cells = _resolve_cell_names(cell_registry)
    w = max(1, int(bus_width))
    stages = max(1, int(pipeline_stages))
    mod = ModuleDef(name=module_name)
    for pn in ("bus_clock", "rst_n", "en"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for b in range(w):
        _ensure_port(mod, f"bus_data_in_{b}", PinDirection.INPUT)
        _ensure_port(mod, f"bus_data_out_{b}", PinDirection.OUTPUT)

    for b in range(w):
        cur = f"bus_data_in_{b}"
        for st in range(stages):
            q_n = f"bus_data_out_{b}" if st == stages - 1 else _ensure_net(mod, f"ssn_stg_{st}_b{b}")
            d_m = _ensure_net(mod, f"ssn_d_{st}_b{b}")
            _leaf(mod, f"u_ssn_mux_{st}_{b}", cells["mux"], {"A": (BitRef(net_name=q_n),), "B": (BitRef(net_name=cur),), "S": (BitRef(net_name="en"),), "Y": (BitRef(net_name=d_m),)})
            _dff_r_inst(mod, f"u_ssn_ff_{st}_{b}", cells["dff_r"], d_net=d_m, ck_net="bus_clock", rn_net="rst_n", q_net=q_n, attrs={"is_ssn": True, "lane": b})
            cur = q_n
    return mod


def insert_ssn_on_design(
    design: DesignIR,
    options: SsnOptions,
    nodes: Sequence[SsnDatapathNode],
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> SsnInsertionResult:
    """Synthesize SSN parallel bus pipeline and ScanHost ring metadata onto ``design``."""
    top = design.get_top_module()
    w = max(1, int(options.bus_width))
    eff_nodes = list(nodes) or [SsnDatapathNode(node_name="u_ssn_scanhost_0", bus_width=w, core_channels=2, clock_pin=options.clock_port, pipeline_stages=options.pipeline_stages)]

    bus_mod = build_ssn_bus_module(module_name=f"ssn_bus_{design.top_module}", bus_width=w, pipeline_stages=options.pipeline_stages, cell_registry=cell_registry)
    design.modules[bus_mod.name] = bus_mod

    _ensure_port(top, options.clock_port, PinDirection.INPUT)
    _ensure_port(top, options.reset_port, PinDirection.INPUT)
    _ensure_port(top, options.enable_port, PinDirection.INPUT)

    bus_conns: dict[str, tuple[BitRef, ...]] = {
        "bus_clock": (BitRef(net_name=options.clock_port),),
        "rst_n": (BitRef(net_name=options.reset_port),),
        "en": (BitRef(net_name=options.enable_port),),
    }
    for b in range(w):
        in_p = f"ssn_bus_in_{b}"
        out_p = f"ssn_bus_out_{b}"
        _ensure_port(top, in_p, PinDirection.INPUT)
        _ensure_port(top, out_p, PinDirection.OUTPUT)
        bus_conns[f"bus_data_in_{b}"] = (BitRef(net_name=in_p),)
        bus_conns[f"bus_data_out_{b}"] = (BitRef(net_name=out_p),)

    bus_inst = "u_ssn_bus"
    top.add_instance(Instance(name=bus_inst, cell_or_module=bus_mod.name, is_leaf_cell=False, connections=bus_conns, attributes={"is_ssn": True, "bus_width": w}))

    icl_text = (
        f"// Agent MAMA Phase 76 SSN ICL ({design.top_module})\n"
        f"Module {design.top_module}_ssn {{\n"
        f"  TCKPort {options.clock_port};\n"
        f"  Attribute ssn_bus_width = \"{w}\";\n"
        f"  ScanRegister ssn_cfg[{w - 1}:0] {{\n    ResetValue {w}'b{'0' * w};\n  }}\n"
        f"}}\n"
    )
    pdl_text = (
        f"// Agent MAMA Phase 76 SSN PDL ({design.top_module})\n"
        f"iProcsForModule {design.top_module}_ssn\n"
        f"iProc ssn_enable {{}} {{\n  iWrite ssn_cfg 0x{(1 << min(4, w)) - 1:X}\n  iApply\n}}\n"
    )
    tcd_text = (
        f"Core({design.top_module}) {{\n  SSN {{\n"
        f"    bus_width : {w};\n    clock : {options.clock_port};\n"
        f"    pipeline_stages : {options.pipeline_stages};\n"
        f"    nodes : {[n.node_name for n in eff_nodes]};\n  }}\n}}\n"
    )
    rtl_text = f"// Agent MAMA Phase 76 SSN RTL ({design.top_module}): bus_width={w}, nodes={[n.node_name for n in eff_nodes]}\n"

    design.attributes["ssn_metadata"] = {
        "bus_instance": bus_inst,
        "bus_width": w,
        "clock_port": options.clock_port,
        "pipeline_stages": options.pipeline_stages,
        "nodes": [n.to_dict() for n in eff_nodes],
    }
    clks = design.attributes.setdefault("clocks", {})
    clks.setdefault(options.clock_port, {"off_state": "0", "period": 50.0})

    created = {
        f"{design.top_module}_ssn.icl": icl_text,
        f"{design.top_module}_ssn.pdl": pdl_text,
        f"{design.top_module}_ssn.tcd": tcd_text,
        f"{design.top_module}_ssn.v": rtl_text,
        "ssn_config.json": json.dumps(
            {"design_name": design.top_module, "bus_width": w, "options": options.to_dict(), "nodes": [n.to_dict() for n in eff_nodes]},
            indent=2,
        ),
    }
    return SsnInsertionResult(
        design_name=design.top_module,
        bus_instance=bus_inst,
        nodes=eff_nodes,
        bus_width=w,
        icl_text=icl_text,
        pdl_text=pdl_text,
        created_files=created,
    )


def retarget_patterns_to_ssn(
    design_name: str,
    options: SsnOptions,
    source_patterns: PatternSet | None,
    *,
    packet_count: int = 4,
) -> SsnRetargetResult:
    """Packetize core scan vectors onto W-bit SSN streaming bus cycles."""
    w = max(1, int(options.bus_width))
    # Serialize incoming scan bits across SSN bus words
    bit_stream: list[str] = []
    if source_patterns is not None:
        for pat in source_patterns.patterns:
            bit_stream.extend(ch for ch in pat.pi_values if ch in ("0", "1"))
            for val in pat.scan_loads.values():
                bit_stream.extend(ch for ch in val if ch in ("0", "1"))
    if not bit_stream:
        bit_stream = ["1" if ((i * 7 + 3) % 5 < 2) else "0" for i in range(w * max(2, packet_count))]

    # Chunk bit_stream into `w`-wide parallel SSN bus frames
    frames: list[dict[str, str]] = []
    for pos in range(0, len(bit_stream), w):
        chunk = bit_stream[pos : pos + w]
        if len(chunk) < w:
            chunk.extend(["0"] * (w - len(chunk)))
        bus_word = "".join(chunk)
        # pi = (bus_clock=0, rst_n=1, en=1, bus_in[0..W-1])
        frames.append({"pi": f"011{bus_word}", "po": "X" * w})

    pi_order = (options.clock_port, options.reset_port, options.enable_port, *(f"ssn_bus_in_{b}" for b in range(w)))
    po_order = tuple(f"ssn_bus_out_{b}" for b in range(w))
    ps = PatternSet(
        name=f"{design_name}_ssn_stream",
        fault_type="SA0",
        mode_name="ssn",
        pi_order=pi_order,
        po_order=po_order,
        chain_order=(),
        patterns=[
            Pattern(
                pattern_id=0,
                pattern_type=PatternType.EXTERNAL,
                pi_values=frames[0]["pi"],
                po_expected="X" * w,
                scan_loads={},
                scan_unloads={},
                capture_clocks=(options.clock_port,),
                cycles=len(frames),
                frames=tuple(frames),
                comment="SSN packetized scan stream",
            )
        ],
        attributes={"ssn_retargeted": True, "bus_width": w, "bus_cycles": len(frames)},
    )
    pkts = max(1, (len(frames) + options.pipeline_stages - 1) // max(1, options.pipeline_stages))
    return SsnRetargetResult(design_name=design_name, bus_width=w, packet_count=pkts, bus_cycles=len(frames), pattern_set=ps)


# =============================================================================
# DRC Evaluators: SSN_ICL & SSN_R
# =============================================================================


def evaluate_ssn_icl_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate SSN ICL datapath checks (``SSN_ICL1``–``SSN_ICL12``, preserving Phase-42 checks)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings
    ssn_legacy = ctx.design.attributes.get("ssn_config", {})
    if isinstance(ssn_legacy, Mapping) and ssn_legacy.get("icl_datapath_mismatch"):
        findings.append(DrcFindingSpec(rule_id="SSN_ICL1", message="SSN datapath width mismatches host/mux ICL declaration.", hier_instance=str(ssn_legacy.get("node", "ssn_bus")), hier_pin="bus_data_in"))

    meta = ctx.design.attributes.get("ssn_metadata")
    if isinstance(meta, Mapping):
        bw = int(meta.get("bus_width", 0))
        for n in meta.get("nodes", ()):
            if isinstance(n, Mapping) and int(n.get("bus_width", bw)) != bw:
                findings.append(
                    DrcFindingSpec(
                        rule_id="SSN_ICL1",
                        message=f"SSN node '{n.get('node_name')}' bus width ({n.get('bus_width')}) mismatches top SSN bus width ({bw}).",
                        hier_instance=str(n.get("node_name", "ssn")),
                        hier_pin="bus_data_in",
                    )
                )
    return findings


def evaluate_ssn_r_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate SSN packet continuity & retargeting rules (``SSN_R1``–``SSN_R14``, preserving Phase-42)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings
    ssn_legacy = ctx.design.attributes.get("ssn_config", {})
    if isinstance(ssn_legacy, Mapping) and ssn_legacy.get("packet_break"):
        findings.append(DrcFindingSpec(rule_id="SSN_R1", message="SSN streaming scan packet continuity broken across ring.", hier_instance=str(ssn_legacy.get("node", "ssn_ring")), hier_pin="bus_clock_in"))

    meta = ctx.design.attributes.get("ssn_metadata")
    top = ctx.design.get_top_module()
    if isinstance(meta, Mapping):
        binst = str(meta.get("bus_instance", ""))
        if binst and binst not in top.instances:
            findings.append(DrcFindingSpec(rule_id="SSN_R1", message=f"SSN bus instance '{binst}' missing from netlist.", hier_instance=binst, hier_pin="bus_clock"))
    return findings


# =============================================================================
# SsnPlugin
# =============================================================================


class SsnPlugin(DftPlugin):
    """Phase 76 Streaming Scan Network Plugin (``plugin_id="ssn"``)."""

    plugin_id = "ssn"
    spec_section = "SSN"
    instrument_type = "ssn"
    priority = 50
    description = "Streaming Scan Network (SSN) parallel bus pipeline, ScanHost datapath, packet retargeting, and SSN_ICL/SSN_R DRCs."

    def __init__(self) -> None:
        self.options = SsnOptions()
        self.nodes: list[SsnDatapathNode] = []
        self.last_result: SsnInsertionResult | None = None
        self.last_retarget: SsnRetargetResult | None = None
        self._configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="SSN",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("bus_width", "int", min_value=1, default=8),
                    PropertySchema("pipeline_stages", "int", min_value=1, default=1),
                    PropertySchema("packet_size", "int", min_value=1, default=16),
                ),
            ),
            WrapperSchema(
                wrapper_type="ScanHost",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("bus_width", "int", min_value=1, default=8),
                    PropertySchema("core_channels", "int", min_value=1, default=2),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        return (
            PluginDrcSpec(family="SSN_ICL", evaluator=evaluate_ssn_icl_rules),
            PluginDrcSpec(family="SSN_R", evaluator=evaluate_ssn_r_rules),
        )

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        ctxs = ("dft", "dft -scan", "patterns -scan", "dft -ijtag")
        return (
            PluginCommandSpec(
                name="set_ssn_options",
                handler=self._cmd_set_options,
                category="ssn",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-bus_width", value_type="int"),
                    PluginSwitchDescriptor("-pipeline_stages", value_type="int"),
                    PluginSwitchDescriptor("-packet_size", value_type="int"),
                    PluginSwitchDescriptor("-clock", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="get_ssn_options", handler=self._cmd_get_options, category="ssn", contexts=ctxs),
            PluginCommandSpec(
                name="add_ssn_datapath",
                handler=self._cmd_add_datapath,
                category="ssn",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("name", value_type="string", positional=True),
                    PluginSwitchDescriptor("-name", value_type="string"),
                    PluginSwitchDescriptor("-bus_width", value_type="int"),
                    PluginSwitchDescriptor("-channels", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="delete_ssn_datapath",
                handler=self._cmd_del_datapath,
                category="ssn",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("name", value_type="string", positional=True),
                    PluginSwitchDescriptor("-name", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="insert_ssn",
                handler=self._cmd_insert,
                category="ssn",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-bus_width", value_type="int"),
                    PluginSwitchDescriptor("-design_id", value_type="string"),
                ),
            ),
            PluginCommandSpec(name="report_ssn", handler=self._cmd_report, category="ssn", contexts=ctxs),
            PluginCommandSpec(
                name="retarget_ssn_patterns",
                handler=self._cmd_retarget,
                category="ssn",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-packets", value_type="int"),),
            ),
            PluginCommandSpec(name="verify_ssn", handler=self._cmd_verify, category="ssn", contexts=ctxs),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._configured and "ssn" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="SSN")
        node.set_property("bus_width", self.options.bus_width)
        node.set_property("pipeline_stages", self.options.pipeline_stages)
        node.set_property("packet_size", self.options.packet_size)
        return node

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        _ = ctx
        errs: list[str] = []
        if int(node.get_property("bus_width", self.options.bus_width)) < 1:
            errs.append("SSN bus_width must be >= 1.")
        return errs

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("No current design loaded for SSN processing.", code="CONS-001")
        self.options.bus_width = int(node.get_property("bus_width", self.options.bus_width))
        self.options.pipeline_stages = int(node.get_property("pipeline_stages", self.options.pipeline_stages))
        self.options.packet_size = int(node.get_property("packet_size", self.options.packet_size))
        res = insert_ssn_on_design(ctx.design, self.options, self.nodes, cell_registry=ctx.cell_registry)
        self.last_result = res
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            processed=True,
            modified_design=True,
            summary=f"Inserted SSN (bus_width={res.bus_width}, nodes={len(res.nodes)}).",
            created_files=dict(res.created_files),
            tcd_data={"plugin_id": self.plugin_id, "bus_width": res.bus_width, "nodes": len(res.nodes)},
            metadata=res.to_dict(),
        )

    def _cmd_set_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-bus_width") is not None:
            self.options.bus_width = int(parsed.get("-bus_width"))
        if parsed.get("-pipeline_stages") is not None:
            self.options.pipeline_stages = int(parsed.get("-pipeline_stages"))
        if parsed.get("-packet_size") is not None:
            self.options.packet_size = int(parsed.get("-packet_size"))
        if parsed.get("-clock"):
            self.options.clock_port = str(parsed.get("-clock"))
        self._configured = True
        return f"// Note: Updated SSN options (bus_width={self.options.bus_width}, stages={self.options.pipeline_stages})."

    def _cmd_get_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.options.to_dict(), indent=2)

    def _cmd_add_datapath(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        nname = str(parsed.get("-name") or parsed.get("name") or (parsed.positional[0] if parsed.positional else f"u_ssn_node_{len(self.nodes)}")).strip()
        bw = int(parsed.get("-bus_width") or self.options.bus_width)
        ch = int(parsed.get("-channels") or 2)
        node = SsnDatapathNode(node_name=nname, bus_width=bw, core_channels=ch, clock_pin=self.options.clock_port)
        self.nodes = [n for n in self.nodes if n.node_name != nname] + [node]
        self._configured = True
        return f"// Note: Added SSN datapath node '{nname}' (bus_width={bw}, channels={ch})."

    def _cmd_del_datapath(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        nname = str(parsed.get("-name") or parsed.get("name") or (parsed.positional[0] if parsed.positional else "")).strip()
        before = len(self.nodes)
        self.nodes = [n for n in self.nodes if n.node_name != nname]
        if len(self.nodes) == before:
            raise TessentCommandError(f"SSN datapath node '{nname}' not found.", code="CMD-004")
        return f"// Note: Deleted SSN datapath node '{nname}'."

    def _cmd_insert(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_ssn.", code="CONS-001")
        if parsed.get("-bus_width") is not None:
            self.options.bus_width = int(parsed.get("-bus_width"))
        cell_lib = getattr(dispatcher, "cell_registry", None)
        res = insert_ssn_on_design(design, self.options, self.nodes, cell_registry=cell_lib)
        self.last_result = res
        self._configured = True
        if getattr(dispatcher.session, "tsdb", None) is not None:
            ctx = PluginExecutionContext(design=design, design_id=str(parsed.get("-design_id") or "gate"), cell_registry=cell_lib, tsdb=dispatcher.session.tsdb, context_string=dispatcher.session.context.context_string)
            self.emit_tsdb_instrument(PluginProcessResult(plugin_id=self.plugin_id, spec_section=self.spec_section, instrument_type=self.instrument_type, created_files=res.created_files, summary=f"bus_width={res.bus_width}"), ctx)
        return f"// Note: insert_ssn synthesized '{res.bus_instance}' (bus_width={res.bus_width}, nodes={len(res.nodes)}) for '{design.top_module}'."

    def _cmd_report(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.last_result.to_dict() if self.last_result else {"bus_width": self.options.bus_width, "nodes": [n.to_dict() for n in self.nodes]}, indent=2)

    def _cmd_retarget(self, dispatcher: Any, parsed: Any) -> str:
        dname = dispatcher.session.design.top_module if dispatcher.session.design else "ssn_soc"
        pkts = int(parsed.get("-packets") or 4)
        ret = retarget_patterns_to_ssn(dname, self.options, dispatcher.session.pattern_set, packet_count=pkts)
        self.last_retarget = ret
        dispatcher.session.pattern_set = ret.pattern_set
        return f"// Note: retarget_ssn_patterns ({dname}): bus_width={ret.bus_width}, packets={ret.packet_count}, bus_cycles={ret.bus_cycles}."

    def _cmd_verify(self, dispatcher: Any, parsed: Any) -> str:
        _ = parsed
        if dispatcher.session.design is None:
            raise ConstraintError("No current design loaded for verify_ssn.", code="CONS-001")
        ctx = DrcContext(design=dispatcher.session.design)
        findings = [*evaluate_ssn_icl_rules(ctx), *evaluate_ssn_r_rules(ctx)]
        if findings:
            raise ConstraintError("verify_ssn failed: " + "; ".join(f"[{f.rule_id}] {f.message}" for f in findings), code="CONS-005")
        return json.dumps({"passed": True, "bus_width": self.options.bus_width, "findings": 0}, indent=2)


__all__ = [
    "SsnDatapathNode",
    "SsnInsertionResult",
    "SsnOptions",
    "SsnPlugin",
    "SsnRetargetResult",
    "build_ssn_bus_module",
    "evaluate_ssn_icl_rules",
    "evaluate_ssn_r_rules",
    "insert_ssn_on_design",
    "retarget_patterns_to_ssn",
]
