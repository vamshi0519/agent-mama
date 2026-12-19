"""Stage K Modular DFT Plugin & ``DftSpecification`` Shell Helpers (Phase 71, M091).

Layer 3 module (``agent_mama/shell/``): converts Layer-2 ``PluginCommandSpec``,
``PluginDrcSpec``, and ``DftPluginRegistry`` operations into Tessent shell
commands and runtime attachments on ``CommandDispatcher``.
"""

from __future__ import annotations

import json as _json
from pathlib import Path
from typing import Any, Sequence

from agent_mama.atpg.bit_parallel_sim import eval_gate_scalar
from agent_mama.atpg.pattern_io import (
    PatternIoOptions,
    read_patdb_patterns,
    write_patdb_patterns,
)
from agent_mama.atpg.verilog_tb_writer import (
    VerilogTestbenchOptions,
    write_verilog_testbench,
)
from agent_mama.core.config_engine import ConfigNode, format_config_trees
from agent_mama.core.models import GateType, Pattern, PatternSet, PatternType, ScanChain, ScanMode
from agent_mama.core.procfile_engine import CycleStmt, ForceStmt, MeasureStmt, ProcedureSpec, PulseStmt
from agent_mama.dft.plugins import (
    BoundaryScanPatternResult,
    BscanPlugin,
    CoreInstanceMapping,
    DftPlugin,
    DftSpecificationReport,
    EdtPlugin,
    IjtagPlugin,
    LogicBistPlugin,
    MemoryBistPlugin,
    OccPlugin,
    PluginCommandSpec,
    PluginExecutionContext,
    PluginSwitchDescriptor,
    RetargetMapping,
    RetargetedPdlResult,
    SsnPlugin,
    WrapperPlugin,
    compress_edt_pattern_set,
    retarget_core_pattern_set,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.knowledge import CommandSpec, SwitchSpec, compute_min_prefixes


def _to_switch_specs(descriptors: Sequence[PluginSwitchDescriptor]) -> tuple[SwitchSpec, ...]:
    named = [d.name for d in descriptors if not d.positional]
    min_map = compute_min_prefixes(named, min_len=2) if named else {}
    out: list[SwitchSpec] = []
    for d in descriptors:
        mp = d.name if d.positional else min_map.get(d.name, d.name)
        out.append(
            SwitchSpec(
                name=d.name,
                positional=d.positional,
                required=d.required,
                repeatable=d.repeatable,
                min_prefix=mp,
                value_type=d.value_type,
                enum_values=d.enum_values,
                description=d.help_text,
            )
        )
    return tuple(out)


def _bind_plugin_command(dispatcher: Any, cmd: PluginCommandSpec) -> str:
    """Attach one ``PluginCommandSpec`` dynamically onto ``CommandDispatcher``."""
    sw_tuple = _to_switch_specs(cmd.switches)

    def _wrapped(parsed: Any, _fn: Any = cmd.handler) -> Any:
        return _fn(dispatcher, parsed)

    try:
        kb_spec = dispatcher.commands_kb.resolve_command(cmd.name, allow_prefix=False)
        canon = kb_spec.name.lower()
        dispatcher._handlers[canon] = _wrapped
        if sw_tuple:
            dispatcher._supplemental_switches[canon] = sw_tuple
        return canon
    except TessentCommandError:
        canon = cmd.name.lower()
        mp = cmd.min_prefix or cmd.name.lower()
        spec = CommandSpec(
            name=cmd.name,
            chapter=cmd.chapter,
            category=cmd.category,
            min_prefix=mp,
            aliases=cmd.aliases,
            contexts=cmd.contexts,
            modes=cmd.modes,
            summary=cmd.summary or f"Plugin command '{cmd.name}'.",
            usage=cmd.usage or cmd.name,
            switches=sw_tuple,
        )
        dispatcher._dynamic_specs[canon] = spec
        dispatcher._handlers[canon] = _wrapped
        if sw_tuple:
            dispatcher._supplemental_switches[canon] = sw_tuple
        return canon


def register_plugin_on_dispatcher(
    dispatcher: Any,
    plugin: DftPlugin,
    *,
    replace: bool = False,
) -> DftPlugin:
    """Register a ``DftPlugin`` and bind all its commands, DRCs, and schemas dynamically."""
    dispatcher.plugin_registry.register(plugin, replace=replace)
    dispatcher.plugin_registry.bind_plugin_drcs(plugin, dispatcher.drc_engine)
    dispatcher.plugin_registry.bind_plugin_schemas(plugin, dispatcher.config.schemas)
    for cmd in plugin.register_commands():
        _bind_plugin_command(dispatcher, cmd)
    return plugin


def _build_plugin_exec_ctx(dispatcher: Any, *, spec_node: ConfigNode | None = None, options: dict[str, Any] | None = None) -> PluginExecutionContext:
    did_prop = spec_node.get_property("design_id") if spec_node is not None else None
    dname_id = str(did_prop) if did_prop else "gate"
    return PluginExecutionContext(
        design=dispatcher.session.design,
        design_id=dname_id,
        flat_model=dispatcher.session.flat_model,
        scan_modes=dispatcher.session.scan_modes,
        cell_registry=dispatcher.cell_registry,
        config=dispatcher.config,
        tcd=dispatcher.tcd,
        tsdb=dispatcher.tsdb,
        spec_node=spec_node,
        context_string=dispatcher.session.context.context_string,
        options=options or {},
    )


def _find_dft_spec_root(dispatcher: Any, design_name: str | None = None) -> ConfigNode | None:
    target = design_name or (
        dispatcher.session.design.top_module if dispatcher.session.design is not None else None
    )
    matches = [r for r in dispatcher.config.roots if r.wrapper_type == "DftSpecification"]
    if not matches:
        return None
    if target is not None:
        for r in matches:
            if r.instance_id == target:
                return r
    return matches[-1]


def _split_section_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for item in raw:
            out.extend(str(item).replace(",", " ").split())
        return [x.strip() for x in out if x.strip()]
    return [x.strip() for x in str(raw).replace(",", " ").split() if x.strip()]


def execute_create_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``create_dft_specification`` scaffolding active plugin sections."""
    dname = parsed.get("-design") or (
        dispatcher.session.design.top_module if dispatcher.session.design is not None else "design"
    )
    did = str(parsed.get("-design_id") or "gate")
    sections = _split_section_tokens(parsed.get("-sections") or parsed.get("-plugins"))
    ctx = _build_plugin_exec_ctx(dispatcher, options={"replace": parsed.flag("-replace")})
    root = dispatcher.plugin_registry.create_dft_specification(
        dispatcher.config,
        ctx,
        design_name=dname,
        design_id=did,
        sections=sections,
        replace=parsed.flag("-replace"),
    )
    dispatcher.session.transcript.log_note(f"// Note: create_dft_specification created '{root.key}' ({len(root.children)} section(s)).")
    return root.key


def execute_get_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_dft_specification`` returning active root handle."""
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        raise TessentCommandError(
            "No DftSpecification defined in session. Run create_dft_specification first.",
            code="CMD-004",
        )
    return root.key


def execute_set_dft_specification_requirements(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_dft_specification_requirements`` updating top-level properties."""
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        raise TessentCommandError(
            "No DftSpecification defined in session. Run create_dft_specification first.",
            code="CMD-004",
        )
    updated: list[str] = []
    if parsed.get("-design_id") is not None:
        root.set_property("design_id", str(parsed.get("-design_id")))
        updated.append(f"design_id={parsed.get('-design_id')}")
    if parsed.get("-reuse_existing_scan") is not None:
        val = str(parsed.get("-reuse_existing_scan")).strip().lower() in ("on", "true", "1", "yes")
        root.set_property("reuse_existing_scan", val)
        updated.append(f"reuse_existing_scan={val}")
    if parsed.get("-use_default_edt_clock") is not None:
        val = str(parsed.get("-use_default_edt_clock")).strip().lower() in ("on", "true", "1", "yes")
        root.set_property("use_default_edt_clock", val)
        updated.append(f"use_default_edt_clock={val}")
    pname = parsed.get("-property")
    pval = parsed.get("-value")
    if pname is not None and pval is not None:
        root.set_property(str(pname), pval)
        updated.append(f"{pname}={pval}")
    msg = f"// Note: set_dft_specification_requirements ({root.key}): {', '.join(updated) or 'no changes'}."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_validate_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``validate_dft_specification`` checking schema and plugin constraints."""
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        raise TessentCommandError(
            "No DftSpecification defined in session. Run create_dft_specification first.",
            code="CMD-004",
        )
    ctx = _build_plugin_exec_ctx(dispatcher, spec_node=root)
    ok, errs = dispatcher.plugin_registry.validate_dft_specification(
        root,
        ctx,
        config_mgr=dispatcher.config,
        strict_unknown=parsed.flag("-strict"),
    )
    if not ok and not parsed.flag("-ignore_errors"):
        raise ConstraintError("DftSpecification validation failed:\n  " + "\n  ".join(errs), code="CONS-004")
    return "PASS" if ok else f"FAIL ({len(errs)} error(s))"


def execute_report_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_dft_specification`` printing full tree."""
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        return "// Note: No DftSpecification defined."
    return format_config_trees([root])


def execute_write_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``write_dft_specification`` persisting tree to disk."""
    target = parsed.get("file") or parsed.get("-file")
    if not target:
        raise TessentCommandError("write_dft_specification requires a file path.", code="CMD-002")
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        raise TessentCommandError("No DftSpecification defined to write.", code="CMD-004")
    return dispatcher.config.write_config_data(
        Path(str(target)),
        root_pattern=root.key,
        replace=parsed.flag("-replace"),
    )


def execute_read_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``read_dft_specification`` loading a ``.dft_spec`` file."""
    target = parsed.get("file") or parsed.get("-file")
    if not target:
        raise TessentCommandError("read_dft_specification requires a file path.", code="CMD-002")
    dispatcher.plugin_registry.bind_config_schemas(dispatcher.config.schemas)
    nodes = dispatcher.config.read_config_data(
        Path(str(target)),
        merge=not parsed.flag("-replace"),
        validate=parsed.flag("-validate"),
        strict_unknown=parsed.flag("-strict"),
    )
    return " ".join(n.key for n in nodes)


def execute_delete_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``delete_dft_specification`` removing ``DftSpecification`` roots."""
    design_name = parsed.get("-design")
    before = len(dispatcher.config.roots)
    dispatcher.config.roots = [
        r
        for r in dispatcher.config.roots
        if not (r.wrapper_type == "DftSpecification" and (design_name is None or r.instance_id == design_name))
    ]
    removed = before - len(dispatcher.config.roots)
    return f"// Note: delete_dft_specification removed {removed} specification(s)."


def execute_process_dft_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``process_dft_specification`` synthesizing & persisting TSDB instruments."""
    root = _find_dft_spec_root(dispatcher, parsed.get("-design"))
    if root is None:
        raise TessentCommandError(
            "No DftSpecification defined in session. Run create_dft_specification first.",
            code="CMD-004",
        )
    sections = _split_section_tokens(parsed.get("-sections") or parsed.get("-plugins"))
    ctx = _build_plugin_exec_ctx(
        dispatcher,
        spec_node=root,
        options={"replace": not parsed.flag("-no_replace")},
    )
    rep: DftSpecificationReport = dispatcher.plugin_registry.process_dft_specification(
        root,
        ctx,
        sections=sections,
        strict_unknown=parsed.flag("-strict"),
    )
    dispatcher.last_dft_spec_report = rep
    # Synchronize OCC plugin clocks and simulation monitor fast periods when executed
    occ_res = next((r for r in rep.results if r.plugin_id == "occ" and r.processed and not r.skipped), None)
    if occ_res is not None and isinstance(occ_res.metadata, dict):
        from agent_mama.sim import SimulationOptions

        if not hasattr(dispatcher, "simulation_options"):
            dispatcher.simulation_options = SimulationOptions()
        clks = dispatcher.session.design.attributes.setdefault("clocks", {}) if dispatcher.session.design is not None else {}
        for ctrl in occ_res.metadata.get("controllers", ()):
            fclk = ctrl.get("fast_clock")
            sclk = ctrl.get("slow_clock")
            f_ps = int(ctrl.get("fast_period_ps", 2000))
            s_ps = int(ctrl.get("slow_period_ps", 20000))
            if fclk:
                clks[str(fclk)] = {
                    "off_state": "0",
                    "period": round(f_ps / 1000.0, 3),
                    "is_occ": True,
                }
                dispatcher.simulation_options.monitors.occ_clock_periods_ps[str(fclk)] = f_ps
            if sclk:
                clks.setdefault(
                    str(sclk),
                    {"off_state": "0", "period": round(s_ps / 1000.0, 3)},
                )
    if parsed.flag("-json"):
        return _json.dumps(rep.to_dict(), sort_keys=True)
    summary = rep.format_summary()
    dispatcher.session.transcript.log_note(summary)
    return summary


def retarget_patdb_bridge(plugin: WrapperPlugin, dispatcher: Any, parsed: Any) -> str:
    """Layer-3 bridge implementing ``retarget_core_patterns`` with ``.patdb`` & ``.tcd`` I/O."""
    core_pat_arg = parsed.get("-core_patdb")
    if core_pat_arg:
        core_ps = read_patdb_patterns(Path(str(core_pat_arg)))
    elif dispatcher.session.pattern_set is not None:
        core_ps = dispatcher.session.pattern_set
    else:
        raise TessentCommandError(
            "retarget_core_patterns requires -core_patdb <path> or loaded core pattern_set.",
            code="CMD-004",
        )

    core_tcd_arg = parsed.get("-core_tcd")
    if core_tcd_arg:
        dispatcher.tcd.read_core_descriptions(Path(str(core_tcd_arg)))

    core_name = core_ps.name
    tcd_core = dispatcher.tcd.cores.get(core_name) or next(iter(dispatcher.tcd.cores.values()), None)
    core_inst = str(parsed.get("-core_instance") or (f"u_{core_name}"))
    top_chain = str(parsed.get("-top_chain") or "top_chain_0")
    bit_offset = int(parsed.get("-offset")) if parsed.get("-offset") is not None else 0

    # Derive top ModeEn requirements and chain length mapping from core TCD or scan_modes
    mode_enables: dict[str, str] = {}
    core_chain_lens: dict[str, int] = {}
    if tcd_core is not None and "internal" in tcd_core.scan_modes:
        imode = tcd_core.scan_modes["internal"]
        for me in imode.mode_enables:
            mode_enables[me.pin] = "1" if "high" in me.polarity.lower() or me.polarity == "1" else "0"
        if "external" in tcd_core.scan_modes:
            for me in tcd_core.scan_modes["external"].mode_enables:
                mode_enables.setdefault(me.pin, "0")
        for ch in imode.chains:
            core_chain_lens[ch.chain_id] = max(1, ch.length)
    else:
        mode_enables = {"wrp_int_en": "1", "wrp_ext_en": "0"}

    for ch_id in core_ps.chain_order:
        pat_len = max((len(p.scan_loads.get(ch_id, "")) for p in core_ps.patterns), default=1)
        core_chain_lens[ch_id] = max(core_chain_lens.get(ch_id, 1), pat_len)

    if not core_chain_lens:
        core_chain_lens["chain_0"] = 1

    # Check top design / scan_modes if present
    top_design = (
        dispatcher.session.design.top_module
        if dispatcher.session.design is not None
        else f"top_{core_name}"
    )
    top_chains = list(core_chain_lens.keys())
    chain_map: dict[str, tuple[str, int, int]] = {}
    for idx, c_ch in enumerate(top_chains):
        t_ch = top_chain if (len(top_chains) == 1) else f"{top_chain}_{idx}"
        top_len = max(bit_offset + core_chain_lens[c_ch], core_chain_lens[c_ch])
        chain_map[c_ch] = (t_ch, bit_offset, top_len)

    top_chain_order = tuple(dict.fromkeys(v[0] for v in chain_map.values()))
    top_pi_order = tuple(dict.fromkeys([*mode_enables.keys(), *core_ps.pi_order]))
    top_po_order = tuple(core_ps.po_order)

    mapping = RetargetMapping(
        top_design=top_design,
        top_pi_order=top_pi_order,
        top_po_order=top_po_order,
        top_chain_order=top_chain_order,
        core_mappings=(
            CoreInstanceMapping(
                core_instance=core_inst,
                core_name=tcd_core.core_name if tcd_core else core_name,
                chain_map=chain_map,
                top_mode_enables=mode_enables,
                boundary_pin_map={},
            ),
        ),
    )

    ret_res = retarget_core_pattern_set(core_ps, mapping, target_name=top_design)
    plugin.last_retarget_mapping = mapping
    dispatcher.session.pattern_set = ret_res.pattern_set

    out_arg = parsed.get("-out_patdb")
    out_path_str: str | None = None
    if out_arg:
        io_res = write_patdb_patterns(
            ret_res.pattern_set,
            patdb_path=Path(str(out_arg)),
            options=PatternIoOptions(replace=parsed.flag("-replace")),
            design=dispatcher.session.design,
        )
        out_path_str = str(io_res.path)

    ret_res = type(ret_res)(
        top_design=ret_res.top_design,
        pattern_count=ret_res.pattern_count,
        top_chain_count=ret_res.top_chain_count,
        mapped_cores=ret_res.mapped_cores,
        pattern_set=ret_res.pattern_set,
        mapping=ret_res.mapping,
        output_path=out_path_str,
    )
    plugin.last_retarget_result = ret_res

    if parsed.flag("-json"):
        return _json.dumps(
            {
                "top_design": ret_res.top_design,
                "pattern_count": ret_res.pattern_count,
                "top_chain_count": ret_res.top_chain_count,
                "mapped_cores": list(ret_res.mapped_cores),
                "output_path": out_path_str,
                "mapping": mapping.to_dict(),
            },
            sort_keys=True,
        )
    summary = ret_res.format_summary()
    dispatcher.session.transcript.log_note(summary)
    return summary


def _eval_good_capture_for_loads(
    flat_model: Any,
    pi_order: Sequence[str],
    pi_values: str,
    po_order: Sequence[str],
    scan_chains: Sequence[ScanChain],
    scan_loads: Mapping[str, str],
) -> tuple[str, dict[str, str]]:
    """Compute exact good-machine capture ``(po_expected, scan_unloads)`` for resolved 0/1 scan loads."""
    n_gates = len(flat_model.gates)
    vals = ["X"] * n_gates
    pi_map = {p: i for i, p in enumerate(pi_order)}
    for gid in getattr(flat_model, "pi_ids", ()):
        pname = flat_model.gates[gid].name
        idx = pi_map.get(pname)
        if idx is not None and idx < len(pi_values):
            vals[gid] = pi_values[idx]
    dff_val_map: dict[int, str] = {}
    for ch in scan_chains:
        bits = scan_loads.get(ch.name, "")
        for bidx, gid in enumerate(ch.element_gate_ids):
            if bidx < len(bits):
                vals[int(gid)] = bits[bidx]
                dff_val_map[int(gid)] = bits[bidx]
    for gid in getattr(flat_model, "topo_order", ()):
        g = flat_model.gates[gid]
        if g.gate_type in (GateType.PI, GateType.DFF, GateType.DLAT, GateType.RAM):
            continue
        in_vals = [vals[fi] if 0 <= fi < n_gates else "X" for fi in g.fanins]
        vals[gid] = eval_gate_scalar(g.gate_type, in_vals)

    po_bits: list[str] = []
    name_to_po = {flat_model.gates[gid].name: gid for gid in getattr(flat_model, "po_ids", ())}
    for poname in po_order:
        pgid = name_to_po.get(poname)
        if pgid is not None:
            v = vals[pgid]
            po_bits.append(v if v in ("0", "1") else "X")
        else:
            po_bits.append("X")

    scan_unloads: dict[str, str] = {}
    for ch in scan_chains:
        ubits: list[str] = []
        for gid in ch.element_gate_ids:
            g = flat_model.gates[int(gid)]
            d_fi = g.fanins[0] if g.fanins else -1
            dv = vals[d_fi] if 0 <= d_fi < n_gates else "X"
            ubits.append(dv if dv in ("0", "1") else "X")
        scan_unloads[ch.name] = "".join(ubits)
    return "".join(po_bits), scan_unloads


def postprocess_edt_atpg_patterns(dispatcher: Any, pset: PatternSet) -> PatternSet:
    """When active mode is compressed ``edt``, encode external channel streams & compacted unloads."""
    edt_plugin = dispatcher.plugin_registry.get("edt")
    if edt_plugin is None or getattr(edt_plugin, "last_codec", None) is None or dispatcher.session.design is None:
        return pset
    if pset.mode_name != "edt":
        return pset
    sm = dispatcher.session.scan_modes.get("edt")
    fm = dispatcher.session.flat_model
    if sm is None or fm is None:
        return pset

    codec = edt_plugin.last_codec
    meta = dispatcher.session.design.attributes.get("edt_metadata") or {}
    byp_pin = str(meta.get("edt_bypass_pin", "edt_bypass"))
    upd_pin = str(meta.get("edt_update_pin", "edt_update"))
    se_pin = str(meta.get("scan_enable", "se"))

    comp_res = compress_edt_pattern_set(
        pset,
        codec,
        edt_bypass_pin=byp_pin,
        edt_update_pin=upd_pin,
        bypass_mode=False,
    )
    pi_idx = {p: i for i, p in enumerate(pset.pi_order)}
    fixed_int_pats: list[Pattern] = []
    fixed_comp_pats: list[Pattern] = []
    for ip, cp in zip(comp_res.internal_pattern_set.patterns, comp_res.compressed_pattern_set.patterns):
        if ip.pattern_type == PatternType.CHAIN_TEST:
            fixed_int_pats.append(ip)
            fixed_comp_pats.append(cp)
            continue
        # Ensure capture scan_enable is forced "0" during good-machine evaluation
        eval_pi = list(ip.pi_values)
        if se_pin in pi_idx:
            eval_pi[pi_idx[se_pin]] = "0"
        if byp_pin in pi_idx:
            eval_pi[pi_idx[byp_pin]] = "0"
        if upd_pin in pi_idx:
            eval_pi[pi_idx[upd_pin]] = "0"
        eval_pi_str = "".join(eval_pi)
        po_exp, exact_unloads = _eval_good_capture_for_loads(
            fm,
            ip.pi_order if hasattr(ip, "pi_order") else pset.pi_order,
            eval_pi_str,
            pset.po_order,
            sm.chains,
            ip.scan_loads,
        )
        comp_unloads = codec.compact_internal_unloads(exact_unloads)
        fixed_int_pats.append(
            Pattern(
                pattern_id=ip.pattern_id,
                pattern_type=ip.pattern_type,
                pi_values=eval_pi_str,
                po_expected=po_exp,
                scan_loads=ip.scan_loads,
                scan_unloads=exact_unloads,
                capture_clocks=ip.capture_clocks,
                procedure_name=ip.procedure_name,
                cycles=ip.cycles,
                frames=ip.frames,
                comment=ip.comment,
            )
        )
        fixed_comp_pats.append(
            Pattern(
                pattern_id=cp.pattern_id,
                pattern_type=cp.pattern_type,
                pi_values=eval_pi_str,
                po_expected=po_exp,
                scan_loads=cp.scan_loads,
                scan_unloads=comp_unloads,
                capture_clocks=cp.capture_clocks,
                procedure_name=cp.procedure_name,
                cycles=cp.cycles,
                frames=cp.frames,
                comment=cp.comment,
            )
        )

    ext_chains = [
        ScanChain(
            name=f"edt_ch{m}",
            scan_in=codec.channels_in_names[m],
            scan_out=codec.channels_out_names[m if m < len(codec.channels_out_names) else 0],
            scan_enable=se_pin,
            mode_name="edt",
            clock_domain=str(meta.get("edt_clock", "clk")),
        )
        for m in range(max(codec.m_in, codec.m_out))
    ]
    comp_ps = PatternSet(
        name=pset.name,
        fault_type=pset.fault_type,
        mode_name=pset.mode_name,
        pi_order=pset.pi_order,
        po_order=pset.po_order,
        chain_order=tuple(c.name for c in ext_chains),
        patterns=fixed_comp_pats,
        attributes={**dict(comp_res.compressed_pattern_set.attributes), "compression_ratio": comp_res.compression_ratio},
    )
    out_ps = PatternSet(
        name=pset.name,
        fault_type=pset.fault_type,
        mode_name=pset.mode_name,
        pi_order=pset.pi_order,
        po_order=pset.po_order,
        chain_order=codec.internal_chain_names,
        patterns=fixed_int_pats,
        attributes={
            **dict(pset.attributes),
            "edt_compressed_ps": comp_ps,
            "edt_ext_scan_modes": [ScanMode(name="edt", mode_enable=dict(sm.mode_enable), chains=ext_chains, is_internal=True, edt_instance=sm.edt_instance)],
            "edt_compression_ratio": comp_res.compression_ratio,
        },
    )
    return out_ps


def _populate_tap_test_setup_and_tb(
    dispatcher: Any,
    parsed: Any,
    pattern_set: PatternSet,
    *,
    test_setup_sequences: Sequence[Any] = (),
    proc_attrs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Populate ``session.pattern_set``, ``test_setup`` procedure, and optional Verilog TB."""
    dispatcher.session.pattern_set = pattern_set
    first_clks = pattern_set.patterns[0].capture_clocks if pattern_set.patterns else ()
    tck_pin = first_clks[0] if first_clks else "tck"

    if dispatcher.session.design is not None:
        clks = dispatcher.session.design.attributes.setdefault("clocks", {})
        clks.setdefault(tck_pin, {"off_state": "0", "period": 20.0})

    if hasattr(dispatcher, "procfile") and getattr(dispatcher.procfile, "document", None) is not None:
        doc = dispatcher.procfile.document
        if test_setup_sequences:
            doc.test_setup_sequences.extend(test_setup_sequences)
        stmts = []
        pi_order = pattern_set.pi_order
        po_order = pattern_set.po_order
        for fr in pattern_set.patterns[0].frames if pattern_set.patterns else ():
            actions: list[Any] = []
            f_pi = str(fr.get("pi", ""))
            f_po = str(fr.get("po", ""))
            for idx, p in enumerate(pi_order):
                if p != tck_pin and idx < len(f_pi):
                    actions.append(ForceStmt(pin=p, value=f_pi[idx]))
            for idx, p in enumerate(po_order):
                if idx < len(f_po) and f_po[idx] in ("0", "1", "H", "L"):
                    actions.append(MeasureStmt(pin=p, value=f_po[idx]))
            actions.append(PulseStmt(pin=tck_pin))
            stmts.append(CycleStmt(actions=tuple(actions)))
        attrs = dict(proc_attrs or {})
        attrs.setdefault("tck_cycles", len(stmts))
        doc.procedures["test_setup"] = ProcedureSpec(
            name="test_setup",
            kind="standard",
            statements=stmts,
            attributes=attrs,
        )

    tb_out: str | None = None
    v_arg = parsed.get("-verilog")
    if v_arg:
        v_path = Path(str(v_arg))
        opts = VerilogTestbenchOptions(serial=False, replace=parsed.flag("-replace"))
        bundle = write_verilog_testbench(
            pattern_set,
            verilog_path=v_path,
            options=opts,
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            scan_modes=list(dispatcher.session.scan_modes.values()),
            test_proc=dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None,
        )
        dispatcher.last_tb_path = bundle.verilog_path
        tb_out = str(bundle.verilog_path)

    return {"verilog_tb": tb_out, "test_setup_cycles": len(pattern_set.patterns[0].frames) if pattern_set.patterns else 0}


def retarget_pdl_tb_bridge(
    plugin: IjtagPlugin,
    dispatcher: Any,
    parsed: Any,
    res: RetargetedPdlResult,
) -> dict[str, Any]:
    """Layer-3 bridge populating ``test_setup``, ``session.pattern_set``, and optional Verilog TB."""
    _ = plugin
    return _populate_tap_test_setup_and_tb(
        dispatcher,
        parsed,
        res.pattern_set,
        test_setup_sequences=res.test_setup_sequences,
        proc_attrs={"ijtag_retargeted": True},
    )


def bscan_pattern_tb_bridge(
    plugin: BscanPlugin,
    dispatcher: Any,
    parsed: Any,
    res: BoundaryScanPatternResult,
) -> dict[str, Any]:
    """Layer-3 bridge attaching BoundaryScan ``PatternSet``, ``test_setup``, and Verilog TB."""
    _ = plugin
    return _populate_tap_test_setup_and_tb(
        dispatcher,
        parsed,
        res.pattern_set,
        proc_attrs={"bscan_retargeted": True, "modes": list(res.modes_generated)},
    )


def register_builtin_dft_plugins(dispatcher: Any) -> None:
    """Attach built-in Stage K modular DFT plugins (Phases 72–76) cleanly onto ``dispatcher``."""
    wrapper = WrapperPlugin(patdb_io_bridge=retarget_patdb_bridge)
    register_plugin_on_dispatcher(dispatcher, wrapper, replace=True)
    occ = OccPlugin()
    register_plugin_on_dispatcher(dispatcher, occ, replace=True)
    edt = EdtPlugin()
    register_plugin_on_dispatcher(dispatcher, edt, replace=True)
    ijtag = IjtagPlugin(retarget_tb_bridge=retarget_pdl_tb_bridge)
    register_plugin_on_dispatcher(dispatcher, ijtag, replace=True)
    bscan = BscanPlugin(bscan_tb_bridge=bscan_pattern_tb_bridge)
    register_plugin_on_dispatcher(dispatcher, bscan, replace=True)
    lbist = LogicBistPlugin()
    register_plugin_on_dispatcher(dispatcher, lbist, replace=True)
    mbist = MemoryBistPlugin()
    register_plugin_on_dispatcher(dispatcher, mbist, replace=True)
    ssn = SsnPlugin()
    register_plugin_on_dispatcher(dispatcher, ssn, replace=True)


__all__ = [
    "bscan_pattern_tb_bridge",
    "execute_create_dft_specification",
    "execute_delete_dft_specification",
    "execute_get_dft_specification",
    "execute_process_dft_specification",
    "execute_read_dft_specification",
    "execute_report_dft_specification",
    "execute_set_dft_specification_requirements",
    "execute_validate_dft_specification",
    "execute_write_dft_specification",
    "register_builtin_dft_plugins",
    "register_plugin_on_dispatcher",
    "retarget_patdb_bridge",
    "retarget_pdl_tb_bridge",
]
