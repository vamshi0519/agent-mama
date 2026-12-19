"""Tessent Core Description (``.tcd`` / ``.tcd_scan``) Engine (Stage E, Phase 30).

Layer 1 module: imports Python stdlib, Layer 0 (``errors``), and sibling Layer 1
modules (``models``, ``config_engine``, ``library_parser``) only.
Implements Ch. 11 ``Core(module_name)/DesignInfo`` & ``Core(module_name)/Scan``
(``module_type``, ``TestEn``, ``Mode``, ``ModeEn``, ``ScanEn``, ``Clock``,
``ClockOut``, ``SetReset``, ``ScanChain``), ``read_core_descriptions``,
``write_core_description``, ``verify_tcd_scan``, and ``import_scan_mode``
(Milestone M038).
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.config_engine import (
    ConfigNode,
    format_config_trees,
    parse_config_text,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    DesignIR,
    PinDirection,
    ScanChain,
    ScanMode,
)
from agent_mama.errors import ConstraintError, TessentCommandError


# =============================================================================
# Ch. 11 Strongly Typed TCD Models
# =============================================================================


@dataclass(frozen=True, slots=True)
class TcdTestEnSpec:
    pin: str
    polarity: str = "active_high"
    timing_mode: str = "async"


@dataclass(frozen=True, slots=True)
class TcdModeEnSpec:
    pin: str
    polarity: str = "active_high"


@dataclass(frozen=True, slots=True)
class TcdScanEnSpec:
    pin: str
    active_polarity: str = "active_high"


@dataclass(frozen=True, slots=True)
class TcdClockSpec:
    pin: str
    off_state: str = "0"
    period: float = 10.0
    capture_edge: str = "posedge"


@dataclass(frozen=True, slots=True)
class TcdClockOutSpec:
    pin: str
    source_clock: str | None = None


@dataclass(frozen=True, slots=True)
class TcdSetResetSpec:
    pin: str
    active_polarity: str = "active_low"


@dataclass(frozen=True, slots=True)
class TcdScanChainSpec:
    chain_id: str
    scan_in_pin: str
    scan_out_pin: str
    length: int = 0
    inversion: int = 0
    scan_enable_pin: str | None = None
    clock_pin: str | None = None


@dataclass(slots=True)
class TcdScanModeSpec:
    mode_id: str
    mode_type: str = "internal"
    traceable: bool = True
    mode_enables: list[TcdModeEnSpec] = field(default_factory=list)
    scan_enables: list[TcdScanEnSpec] = field(default_factory=list)
    clocks: list[TcdClockSpec] = field(default_factory=list)
    clock_outs: list[TcdClockOutSpec] = field(default_factory=list)
    set_resets: list[TcdSetResetSpec] = field(default_factory=list)
    chains: list[TcdScanChainSpec] = field(default_factory=list)


@dataclass(slots=True)
class TcdDesignInfo:
    design_name: str
    design_id: str = ""
    top_module: str | None = None
    extra_props: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TcdCoreDescription:
    """In-memory representation of ``Core(module_name)/DesignInfo & Scan``."""

    core_name: str
    module_type: str = "block"
    include_elements: tuple[str, ...] = ()
    design_info: TcdDesignInfo | None = None
    test_enables: list[TcdTestEnSpec] = field(default_factory=list)
    clocks: list[TcdClockSpec] = field(default_factory=list)
    clock_outs: list[TcdClockOutSpec] = field(default_factory=list)
    set_resets: list[TcdSetResetSpec] = field(default_factory=list)
    scan_enables: list[TcdScanEnSpec] = field(default_factory=list)
    scan_modes: dict[str, TcdScanModeSpec] = field(default_factory=dict)
    ungrouped_chains: list[TcdScanChainSpec] = field(default_factory=list)
    source_file: Path | None = None


@dataclass(slots=True)
class ImportedScanModeBundle:
    """Result returned by ``import_scan_mode_from_tcd`` to configure ``patterns -scan``."""

    core_name: str
    scan_modes: dict[str, ScanMode]
    clocks: dict[str, dict[str, Any]]
    dft_signals: dict[str, dict[str, Any]]
    procedures: dict[str, dict[str, Any]]
    scan_chains_count: int


# =============================================================================
# Ch. 11 Conversion: ConfigNode <-> TcdCoreDescription
# =============================================================================


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        return [str(x) for x in val]
    return [str(val)]


def _parse_scan_block_children(
    node: ConfigNode,
    *,
    test_enables: list[TcdTestEnSpec] | None = None,
    mode_enables: list[TcdModeEnSpec] | None = None,
    scan_enables: list[TcdScanEnSpec] | None = None,
    clocks: list[TcdClockSpec] | None = None,
    clock_outs: list[TcdClockOutSpec] | None = None,
    set_resets: list[TcdSetResetSpec] | None = None,
    chains: list[TcdScanChainSpec] | None = None,
) -> None:
    for ch in node.children:
        wt = ch.wrapper_type
        if wt == "TestEn" and test_enables is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            pols = [str(p.value) for p in ch.get_properties("polarity")]
            tmodes = [str(p.value) for p in ch.get_properties("timing_mode")]
            for i, pin_v in enumerate(pins):
                test_enables.append(
                    TcdTestEnSpec(
                        pin=pin_v,
                        polarity=pols[i] if i < len(pols) else (pols[-1] if pols else "active_high"),
                        timing_mode=tmodes[i] if i < len(tmodes) else (tmodes[-1] if tmodes else "async"),
                    )
                )
        elif wt == "ModeEn" and mode_enables is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            pols = [str(p.value) for p in ch.get_properties("polarity")]
            for i, pin_v in enumerate(pins):
                mode_enables.append(
                    TcdModeEnSpec(
                        pin=pin_v,
                        polarity=pols[i] if i < len(pols) else (pols[-1] if pols else "active_high"),
                    )
                )
        elif wt == "ScanEn" and scan_enables is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            pols = [str(p.value) for p in (ch.get_properties("active_polarity") or ch.get_properties("polarity"))]
            for i, pin_v in enumerate(pins):
                scan_enables.append(
                    TcdScanEnSpec(
                        pin=pin_v,
                        active_polarity=pols[i] if i < len(pols) else (pols[-1] if pols else "active_high"),
                    )
                )
        elif wt == "Clock" and clocks is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            offs = ch.get_properties("off_state")
            pers = ch.get_properties("period")
            edges = ch.get_properties("capture_edge")
            for i, pin_v in enumerate(pins):
                off_raw = offs[i].value if i < len(offs) else (offs[-1].value if offs else "0")
                per_raw = pers[i].value if i < len(pers) else (pers[-1].value if pers else 10.0)
                edg_raw = edges[i].value if i < len(edges) else (edges[-1].value if edges else "posedge")
                clocks.append(
                    TcdClockSpec(
                        pin=pin_v,
                        off_state=str(int(off_raw) if isinstance(off_raw, (int, bool)) else off_raw),
                        period=float(per_raw),
                        capture_edge=str(edg_raw),
                    )
                )
        elif wt == "ClockOut" and clock_outs is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            srcs = ch.get_properties("source_clock")
            for i, pin_v in enumerate(pins):
                clock_outs.append(
                    TcdClockOutSpec(
                        pin=pin_v,
                        source_clock=str(srcs[i].value) if i < len(srcs) else (str(srcs[-1].value) if srcs else None),
                    )
                )
        elif wt == "SetReset" and set_resets is not None:
            pins = [str(p.value) for p in ch.get_properties("pin")] or ([ch.instance_id] if ch.instance_id else [])
            pols = [str(p.value) for p in ch.get_properties("active_polarity")]
            for i, pin_v in enumerate(pins):
                set_resets.append(
                    TcdSetResetSpec(
                        pin=pin_v,
                        active_polarity=pols[i] if i < len(pols) else (pols[-1] if pols else "active_low"),
                    )
                )
        elif wt == "ScanChain" and chains is not None:
            chains.append(
                TcdScanChainSpec(
                    chain_id=str(ch.instance_id or ch.get_property("name", f"ch{len(chains)}")),
                    scan_in_pin=str(ch.get_property("scan_in_pin", ch.get_property("scan_in", ""))),
                    scan_out_pin=str(ch.get_property("scan_out_pin", ch.get_property("scan_out", ""))),
                    length=int(ch.get_property("length", 0)),
                    inversion=int(ch.get_property("inversion", 0)),
                    scan_enable_pin=ch.get_property("scan_enable_pin"),
                    clock_pin=ch.get_property("clock_pin"),
                )
            )


def tcd_from_config_nodes(
    nodes: Sequence[ConfigNode],
    *,
    source_file: Path | None = None,
) -> list[TcdCoreDescription]:
    """Decode parsed ``Core(name)/{DesignInfo, Scan}`` config trees into ``TcdCoreDescription``."""
    cores: list[TcdCoreDescription] = []
    for root in nodes:
        if root.wrapper_type != "Core":
            continue
        core_name = root.instance_id or str(root.get_property("design_name", "top"))
        core = TcdCoreDescription(core_name=core_name, source_file=source_file)

        di_node = root.find_child("DesignInfo")
        if di_node is not None:
            known = {"design_name", "design_id", "top_module"}
            extra = {
                p.name: p.value for p in di_node.properties if p.name not in known
            }
            core.design_info = TcdDesignInfo(
                design_name=str(di_node.get_property("design_name", core_name)),
                design_id=str(di_node.get_property("design_id", "")),
                top_module=di_node.get_property("top_module"),
                extra_props=extra,
            )

        scan_node = root.find_child("Scan")
        if scan_node is not None:
            core.module_type = str(scan_node.get_property("module_type", "block"))
            core.include_elements = tuple(_as_list(scan_node.get_property("include_elements")))
            _parse_scan_block_children(
                scan_node,
                test_enables=core.test_enables,
                scan_enables=core.scan_enables,
                clocks=core.clocks,
                clock_outs=core.clock_outs,
                set_resets=core.set_resets,
                chains=core.ungrouped_chains,
            )
            for ch in scan_node.children:
                if ch.wrapper_type != "Mode":
                    continue
                mid = ch.instance_id or f"mode{len(core.scan_modes)}"
                mspec = TcdScanModeSpec(
                    mode_id=mid,
                    mode_type=str(ch.get_property("type", "internal")),
                    traceable=bool(ch.get_property("traceable", True)),
                )
                _parse_scan_block_children(
                    ch,
                    mode_enables=mspec.mode_enables,
                    scan_enables=mspec.scan_enables,
                    clocks=mspec.clocks,
                    clock_outs=mspec.clock_outs,
                    set_resets=mspec.set_resets,
                    chains=mspec.chains,
                )
                core.scan_modes[mid] = mspec

        cores.append(core)
    return cores


def _emit_scan_signals_into(
    parent: ConfigNode,
    *,
    mode_enables: Sequence[TcdModeEnSpec] = (),
    scan_enables: Sequence[TcdScanEnSpec] = (),
    clocks: Sequence[TcdClockSpec] = (),
    clock_outs: Sequence[TcdClockOutSpec] = (),
    set_resets: Sequence[TcdSetResetSpec] = (),
    chains: Sequence[TcdScanChainSpec] = (),
) -> None:
    for me in mode_enables:
        n = ConfigNode("ModeEn")
        n.set_property("pin", me.pin)
        n.set_property("polarity", me.polarity)
        parent.children.append(n)
    for se in scan_enables:
        n = ConfigNode("ScanEn")
        n.set_property("pin", se.pin)
        n.set_property("active_polarity", se.active_polarity)
        parent.children.append(n)
    for clk in clocks:
        n = ConfigNode("Clock")
        n.set_property("pin", clk.pin)
        n.set_property("off_state", str(clk.off_state))
        if clk.period != 10.0:
            n.set_property("period", clk.period)
        parent.children.append(n)
    for cout in clock_outs:
        n = ConfigNode("ClockOut")
        n.set_property("pin", cout.pin)
        if cout.source_clock:
            n.set_property("source_clock", cout.source_clock)
        parent.children.append(n)
    for sr in set_resets:
        n = ConfigNode("SetReset")
        n.set_property("pin", sr.pin)
        n.set_property("active_polarity", sr.active_polarity)
        parent.children.append(n)
    for ch in chains:
        n = ConfigNode("ScanChain", ch.chain_id)
        n.set_property("scan_in_pin", ch.scan_in_pin)
        n.set_property("scan_out_pin", ch.scan_out_pin)
        if ch.length > 0:
            n.set_property("length", ch.length)
        if ch.inversion:
            n.set_property("inversion", ch.inversion)
        if ch.scan_enable_pin:
            n.set_property("scan_enable_pin", ch.scan_enable_pin)
        if ch.clock_pin:
            n.set_property("clock_pin", ch.clock_pin)
        parent.children.append(n)


def tcd_to_config_node(core: TcdCoreDescription) -> ConfigNode:
    """Convert ``TcdCoreDescription`` into a canonical ``Core(name)`` ``ConfigNode``."""
    root = ConfigNode("Core", core.core_name)

    if core.design_info is not None:
        di = ConfigNode("DesignInfo")
        di.set_property("design_name", core.design_info.design_name)
        if core.design_info.design_id:
            di.set_property("design_id", core.design_info.design_id)
        if core.design_info.top_module:
            di.set_property("top_module", core.design_info.top_module)
        for k, v in core.design_info.extra_props.items():
            di.set_property(k, v)
        root.children.append(di)

    scan = ConfigNode("Scan")
    scan.set_property("module_type", core.module_type)
    if core.include_elements:
        scan.set_property("include_elements", list(core.include_elements))

    for te in core.test_enables:
        n = ConfigNode("TestEn")
        n.set_property("pin", te.pin)
        n.set_property("polarity", te.polarity)
        if te.timing_mode != "async":
            n.set_property("timing_mode", te.timing_mode)
        scan.children.append(n)

    _emit_scan_signals_into(
        scan,
        scan_enables=core.scan_enables,
        clocks=core.clocks,
        clock_outs=core.clock_outs,
        set_resets=core.set_resets,
        chains=core.ungrouped_chains,
    )

    for mname, mspec in core.scan_modes.items():
        mnode = ConfigNode("Mode", mname)
        mnode.set_property("type", mspec.mode_type)
        mnode.set_property("traceable", mspec.traceable)
        _emit_scan_signals_into(
            mnode,
            mode_enables=mspec.mode_enables,
            scan_enables=mspec.scan_enables,
            clocks=mspec.clocks,
            clock_outs=mspec.clock_outs,
            set_resets=mspec.set_resets,
            chains=mspec.chains,
        )
        scan.children.append(mnode)

    root.children.append(scan)
    return root


# =============================================================================
# Semantic Verification (verify_tcd_scan) & Auto-Config (import_scan_mode)
# =============================================================================


def _port_exists_and_dir(
    design: DesignIR | None,
    core_name: str,
    pin_name: str,
    expected_dirs: tuple[PinDirection, ...],
    diagnostics: list[str],
    context_label: str,
) -> None:
    if not pin_name:
        diagnostics.append(f"[CONS-005] Missing pin name for {context_label} on Core({core_name}).")
        return
    if design is None or core_name not in design.modules:
        return
    mod = design.modules[core_name]
    if pin_name not in mod.ports:
        diagnostics.append(
            f"[CONS-005] {context_label} pin '{pin_name}' not found among ports of '{core_name}'."
        )
        return
    port = mod.ports[pin_name]
    if port.direction not in expected_dirs and port.direction != PinDirection.INOUT:
        exp_txt = "/".join(d.value for d in expected_dirs)
        diagnostics.append(
            f"[CONS-005] {context_label} pin '{pin_name}' has direction '{port.direction.value}'; expected '{exp_txt}'."
        )


def verify_tcd_scan(
    core: TcdCoreDescription,
    design: DesignIR | None = None,
    *,
    raise_on_error: bool = False,
) -> tuple[bool, list[str]]:
    """Verify Ch. 11 ``Core/Scan`` port existence, directions, clocks, and chains."""
    diags: list[str] = []
    if core.module_type not in ("block", "sub_block", "chip", "core"):
        diags.append(f"[CONS-005] Invalid module_type '{core.module_type}' on Core({core.core_name}).")

    for te in core.test_enables:
        _port_exists_and_dir(design, core.core_name, te.pin, (PinDirection.INPUT,), diags, "TestEn")
    for se in core.scan_enables:
        _port_exists_and_dir(design, core.core_name, se.pin, (PinDirection.INPUT,), diags, "ScanEn")
    for clk in core.clocks:
        if clk.off_state not in ("0", "1"):
            diags.append(f"[CONS-005] Clock '{clk.pin}' has invalid off_state '{clk.off_state}'; expected '0' or '1'.")
        _port_exists_and_dir(design, core.core_name, clk.pin, (PinDirection.INPUT,), diags, "Clock")
    for sr in core.set_resets:
        _port_exists_and_dir(design, core.core_name, sr.pin, (PinDirection.INPUT,), diags, "SetReset")
    for cout in core.clock_outs:
        _port_exists_and_dir(design, core.core_name, cout.pin, (PinDirection.OUTPUT,), diags, "ClockOut")

    for mid, mspec in core.scan_modes.items():
        if mspec.mode_type not in ("internal", "external", "edt", "bscan"):
            diags.append(f"[CONS-005] Mode({mid}) has invalid type '{mspec.mode_type}'.")
        for me in mspec.mode_enables:
            _port_exists_and_dir(design, core.core_name, me.pin, (PinDirection.INPUT,), diags, f"Mode({mid})/ModeEn")
        for se in mspec.scan_enables:
            _port_exists_and_dir(design, core.core_name, se.pin, (PinDirection.INPUT,), diags, f"Mode({mid})/ScanEn")
        for clk in mspec.clocks:
            if clk.off_state not in ("0", "1"):
                diags.append(f"[CONS-005] Mode({mid})/Clock '{clk.pin}' has invalid off_state '{clk.off_state}'.")
            _port_exists_and_dir(design, core.core_name, clk.pin, (PinDirection.INPUT,), diags, f"Mode({mid})/Clock")
        for sr in mspec.set_resets:
            _port_exists_and_dir(design, core.core_name, sr.pin, (PinDirection.INPUT,), diags, f"Mode({mid})/SetReset")

        seen_chains: set[str] = set()
        for ch in mspec.chains:
            if ch.chain_id in seen_chains:
                diags.append(f"[CONS-005] Duplicate ScanChain({ch.chain_id}) inside Mode({mid}).")
            seen_chains.add(ch.chain_id)
            _port_exists_and_dir(design, core.core_name, ch.scan_in_pin, (PinDirection.INPUT,), diags, f"ScanChain({ch.chain_id}).scan_in_pin")
            _port_exists_and_dir(design, core.core_name, ch.scan_out_pin, (PinDirection.OUTPUT,), diags, f"ScanChain({ch.chain_id}).scan_out_pin")

    ok = len(diags) == 0
    if not ok and raise_on_error:
        raise ConstraintError("verify_tcd_scan failed:\n  " + "\n  ".join(diags), code="CONS-005")
    return ok, diags


def _pol_bit(polarity: str) -> str:
    low = polarity.strip().lower()
    return "0" if low in ("0", "active_low", "low", "false") else "1"


def import_scan_mode_from_tcd(
    core: TcdCoreDescription,
    *,
    mode_name: str | None = None,
    prefix: str = "",
) -> ImportedScanModeBundle:
    """Convert Ch. 11 ``Core/Scan`` into ATPG-ready ``ScanMode``, clocks, DFT signals, and ``load_unload``/``shift`` procedures."""
    target_modes = (
        {mode_name: core.scan_modes[mode_name]}
        if (mode_name and mode_name in core.scan_modes)
        else dict(core.scan_modes)
    )
    if mode_name and mode_name not in core.scan_modes:
        raise ConstraintError(
            f"Scan mode '{mode_name}' not found in Core({core.core_name}).",
            code="CONS-002",
        )
    if not target_modes and core.ungrouped_chains:
        target_modes = {
            "default": TcdScanModeSpec(
                mode_id="default",
                clocks=list(core.clocks),
                scan_enables=list(core.scan_enables),
                set_resets=list(core.set_resets),
                chains=list(core.ungrouped_chains),
            )
        }

    scan_modes: dict[str, ScanMode] = {}
    clocks: dict[str, dict[str, Any]] = {}
    dft_signals: dict[str, dict[str, Any]] = {}
    procedures: dict[str, dict[str, Any]] = {}
    total_chains = 0

    for te in core.test_enables:
        dft_signals[te.pin] = {
            "signal_type": "test_enable",
            "port_name": te.pin,
            "active_polarity": _pol_bit(te.polarity),
        }
    for clk in core.clocks:
        clocks[clk.pin] = {
            "sources": [clk.pin],
            "off_state": clk.off_state,
            "period": clk.period,
            "edge": "negedge" if clk.off_state == "1" else "posedge",
        }
    for se in core.scan_enables:
        dft_signals[se.pin] = {
            "signal_type": "scan_enable",
            "port_name": se.pin,
            "active_polarity": _pol_bit(se.active_polarity),
        }

    for mid, mspec in target_modes.items():
        eff_clocks = [*core.clocks, *mspec.clocks]
        eff_scan_ens = [*core.scan_enables, *mspec.scan_enables]
        eff_resets = [*core.set_resets, *mspec.set_resets]
        default_se = eff_scan_ens[0].pin if eff_scan_ens else None

        for clk in eff_clocks:
            clocks[clk.pin] = {
                "sources": [clk.pin],
                "off_state": clk.off_state,
                "period": clk.period,
                "edge": "negedge" if clk.off_state == "1" else "posedge",
            }
        for se in eff_scan_ens:
            dft_signals[se.pin] = {
                "signal_type": "scan_enable",
                "port_name": se.pin,
                "active_polarity": _pol_bit(se.active_polarity),
            }
        for sr in eff_resets:
            dft_signals[sr.pin] = {
                "signal_type": "set_reset",
                "port_name": sr.pin,
                "active_polarity": _pol_bit(sr.active_polarity),
            }
        for me in mspec.mode_enables:
            dft_signals[me.pin] = {
                "signal_type": "scan_mode_enable",
                "port_name": me.pin,
                "active_polarity": _pol_bit(me.polarity),
            }

        chains_out: list[ScanChain] = []
        max_len = 0
        for ch in mspec.chains:
            se_pin = ch.scan_enable_pin or default_se
            sc = ScanChain(
                name=f"{prefix}{ch.chain_id}" if prefix else ch.chain_id,
                scan_in=ch.scan_in_pin,
                scan_out=ch.scan_out_pin,
                scan_enable=se_pin,
                element_gate_ids=array("I"),
                inversion_count=ch.inversion,
                mode_name=mid,
                clock_domain=ch.clock_pin or (eff_clocks[0].pin if eff_clocks else None),
            )
            chains_out.append(sc)
            total_chains += 1
            max_len = max(max_len, ch.length)
            dft_signals[ch.scan_in_pin] = {
                "signal_type": "scan_in",
                "port_name": ch.scan_in_pin,
                "chain_name": sc.name,
            }
            dft_signals[ch.scan_out_pin] = {
                "signal_type": "scan_out",
                "port_name": ch.scan_out_pin,
                "chain_name": sc.name,
            }

        mode_key = f"{prefix}{mid}" if prefix else mid
        scan_modes[mode_key] = ScanMode(
            name=mode_key,
            mode_enable={me.pin: _pol_bit(me.polarity) for me in mspec.mode_enables},
            chains=chains_out,
            is_internal=(mspec.mode_type in ("internal", "edt", "occ")),
        )

        # Auto-synthesize shift & load_unload procedures ready for DRC / ATPG / Phase 31 .testproc
        clk_forces = {c.pin: c.off_state for c in eff_clocks}
        clk_pulses = [c.pin for c in eff_clocks]
        se_forces = {se.pin: _pol_bit(se.active_polarity) for se in eff_scan_ens}
        se_off = {se.pin: ("0" if _pol_bit(se.active_polarity) == "1" else "1") for se in eff_scan_ens}
        mode_forces = {
            **{te.pin: _pol_bit(te.polarity) for te in core.test_enables},
            **{me.pin: _pol_bit(me.polarity) for me in mspec.mode_enables},
        }
        procedures["test_setup"] = {
            "mode": mode_key,
            "force": {**clk_forces, **mode_forces},
        }
        procedures["shift"] = {
            "mode": mode_key,
            "force_pi": True,
            "measure_po": True,
            "scan_en": se_forces,
            "pulse": clk_pulses,
        }
        procedures["load_unload"] = {
            "mode": mode_key,
            "pre_force": {**clk_forces, **mode_forces, **se_forces},
            "apply_shift_count": max_len,
            "scan_ins": [c.scan_in for c in chains_out],
            "scan_outs": [c.scan_out for c in chains_out],
            "post_force": se_off,
        }

    return ImportedScanModeBundle(
        core_name=core.core_name,
        scan_modes=scan_modes,
        clocks=clocks,
        dft_signals=dft_signals,
        procedures=procedures,
        scan_chains_count=total_chains,
    )


# =============================================================================
# TCD Manager
# =============================================================================


class TcdManager:
    """Manages loaded Ch. 11 ``.tcd`` descriptions, extraction, verification, and import."""

    def __init__(self) -> None:
        self.cores: dict[str, TcdCoreDescription] = {}
        self.options: dict[str, Any] = {
            "auto_verify": True,
            "default_module_type": "block",
        }

    def clear(self) -> None:
        self.cores.clear()

    def set_options(self, **kwargs: Any) -> dict[str, Any]:
        for k, v in kwargs.items():
            if v is not None:
                self.options[k] = v
        return dict(self.options)

    def read_core_descriptions(
        self,
        source: str | Path,
        *,
        is_text: bool = False,
        merge: bool = True,
    ) -> list[TcdCoreDescription]:
        if is_text:
            text = str(source)
            src_path: Path | None = None
            fname = "<tcd>"
        else:
            p = Path(source)
            if not p.is_file():
                raise TessentCommandError(f"Core description file not found: '{p}'.", code="CMD-404")
            text = p.read_text(encoding="utf-8")
            src_path = p
            fname = str(p)

        nodes = parse_config_text(text, filename=fname)
        loaded = tcd_from_config_nodes(nodes, source_file=src_path)
        if not merge:
            self.cores.clear()
        for c in loaded:
            if c.core_name in self.cores and merge:
                self._merge_core(self.cores[c.core_name], c)
            else:
                self.cores[c.core_name] = c
        return loaded

    @staticmethod
    def _merge_core(dst: TcdCoreDescription, src: TcdCoreDescription) -> None:
        dst.module_type = src.module_type or dst.module_type
        if src.design_info is not None:
            dst.design_info = src.design_info
        dst.test_enables.extend(src.test_enables)
        dst.clocks.extend(src.clocks)
        dst.clock_outs.extend(src.clock_outs)
        dst.set_resets.extend(src.set_resets)
        dst.scan_enables.extend(src.scan_enables)
        dst.ungrouped_chains.extend(src.ungrouped_chains)
        for mid, mspec in src.scan_modes.items():
            dst.scan_modes[mid] = mspec

    def extract_from_design(
        self,
        design: DesignIR,
        *,
        scan_modes: Mapping[str, ScanMode] | None = None,
        module_name: str | None = None,
        module_type: str | None = None,
        design_id: str = "gate",
    ) -> TcdCoreDescription:
        mname = module_name or design.top_module
        core = TcdCoreDescription(
            core_name=mname,
            module_type=module_type or str(self.options.get("default_module_type", "block")),
            design_info=TcdDesignInfo(
                design_name=design.top_module,
                design_id=design_id,
                top_module=design.top_module,
            ),
        )
        # Clocks from design attributes
        clks = design.attributes.get("clocks")
        if isinstance(clks, dict):
            for cname, meta in clks.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {}
                core.clocks.append(
                    TcdClockSpec(
                        pin=cname,
                        off_state=str(meta_d.get("off_state", "0")),
                        period=float(meta_d.get("period", 10.0)),
                    )
                )
        # DFT signals from design attributes
        dft_sigs = design.attributes.get("dft_signals")
        seen_rsts: set[str] = set()
        if isinstance(dft_sigs, dict):
            for sname, meta in dft_sigs.items():
                meta_d = dict(meta) if isinstance(meta, dict) else {}
                stype = str(meta_d.get("signal_type", "")).lower()
                pol = "active_low" if str(meta_d.get("active_polarity", "1")) in ("0", "active_low") else "active_high"
                if stype == "test_enable":
                    core.test_enables.append(TcdTestEnSpec(pin=sname, polarity=pol))
                elif stype == "scan_enable":
                    core.scan_enables.append(TcdScanEnSpec(pin=sname, active_polarity=pol))
                elif stype in ("set_reset", "async_reset", "async_set", "reset", "set"):
                    seen_rsts.add(sname)
                    core.set_resets.append(TcdSetResetSpec(pin=sname, active_polarity=pol))

        async_rsts = design.attributes.get("async_reset_signals")
        if isinstance(async_rsts, dict):
            for rname, rmeta in async_rsts.items():
                if rname in seen_rsts:
                    continue
                off_s = str(rmeta.get("off_state", "0")) if isinstance(rmeta, dict) else "0"
                pol = "active_low" if off_s == "1" else "active_high"
                core.set_resets.append(TcdSetResetSpec(pin=rname, active_polarity=pol))
                seen_rsts.add(rname)

        raw_sc_attrs = design.attributes.get("scan_chains")
        sc_attrs_map = raw_sc_attrs if isinstance(raw_sc_attrs, Mapping) else {}

        # Scan modes & chains
        for mkey, sm in (scan_modes or {}).items():
            mspec = TcdScanModeSpec(
                mode_id=mkey,
                mode_type="internal" if sm.is_internal else "external",
            )
            for mp, mpol in sm.mode_enable.items():
                mspec.mode_enables.append(
                    TcdModeEnSpec(
                        pin=mp,
                        polarity="active_low" if str(mpol) in ("0", "active_low") else "active_high",
                    )
                )
            seen_se: set[str] = set()
            for ch in sm.chains:
                if ch.scan_enable and ch.scan_enable not in seen_se:
                    seen_se.add(ch.scan_enable)
                    mspec.scan_enables.append(TcdScanEnSpec(pin=ch.scan_enable))
                sc_meta = sc_attrs_map.get(ch.name)
                attr_len = (
                    int(sc_meta["length"])
                    if isinstance(sc_meta, Mapping) and sc_meta.get("length") is not None
                    else None
                )
                ch_len = attr_len if attr_len is not None else len(ch.element_gate_ids)
                clk_pin = ch.clock_domain or (
                    str(sc_meta["clock_domain"])
                    if isinstance(sc_meta, Mapping) and sc_meta.get("clock_domain")
                    else None
                )
                mspec.chains.append(
                    TcdScanChainSpec(
                        chain_id=ch.name,
                        scan_in_pin=ch.scan_in,
                        scan_out_pin=ch.scan_out,
                        length=ch_len,
                        inversion=ch.inversion_count,
                        scan_enable_pin=ch.scan_enable,
                        clock_pin=clk_pin,
                    )
                )
            core.scan_modes[mkey] = mspec

        self.cores[mname] = core
        return core

    def write_core_description(
        self,
        path: str | Path | None = None,
        *,
        core_name: str | None = None,
        replace: bool = False,
    ) -> str:
        targets = (
            [self.cores[core_name]]
            if (core_name and core_name in self.cores)
            else list(self.cores.values())
        )
        if not targets:
            raise ConstraintError("No core description available to write.", code="CONS-002")
        nodes = [tcd_to_config_node(c) for c in targets]
        rendered = format_config_trees(nodes)
        if path is not None:
            p = Path(path)
            if p.exists() and not replace:
                raise TessentCommandError(
                    f"TCD file already exists: '{p}'. Pass -replace to overwrite.",
                    code="CMD-017",
                )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(rendered, encoding="utf-8")
        return rendered

    def format_summary(self, core_name: str | None = None) -> str:
        targets = (
            [self.cores[core_name]]
            if (core_name and core_name in self.cores)
            else list(self.cores.values())
        )
        lines: list[str] = [f"// Loaded Core Descriptions: {len(targets)}"]
        for c in targets:
            lines.append(
                f"//   Core({c.core_name}) type={c.module_type} "
                f"clocks={len(c.clocks)} modes={len(c.scan_modes)}"
            )
        return "\n".join(lines)
