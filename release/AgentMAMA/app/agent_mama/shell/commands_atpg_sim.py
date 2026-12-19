"""Stage H ATPG Testability Reporting & Fault Analysis Shell Helpers (Phase 58, M072/M073).

Layer 3 module (`agent_mama/shell/``): translates parsed Tessent shell commands
(`report_statistics`, `analyze_fault`) against ``CommandDispatcher`` runtime
state (`session`, `fault_manager`, `fault_simulator`, `atpg_engine`, `sdc`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from agent_mama.atpg.analyzer import analyze_fault_target
from agent_mama.atpg.fault_manager import StatisticsReportOptions, format_statistics_report
from agent_mama.atpg.pattern_grader import (
    GradingOptions,
    PatternFilterSpec,
    apply_pattern_filter,
    grade_patterns,
    verify_patterns_compatibility,
)
from agent_mama.atpg.pattern_io import (
    BINARY_MAGIC,
    PatternIoOptions,
    read_ascii_patterns,
    read_binary_patterns,
    read_patdb_patterns,
    render_ascii_pat_text,
    write_ascii_patterns,
    write_binary_patterns,
    write_patdb_patterns,
)
from agent_mama.atpg.stil_io import (
    StilOptions,
    read_stil_patterns,
    render_stil_text,
    write_stil_patterns,
)
from agent_mama.atpg.verilog_tb_writer import (
    VALID_PATTERN_SET_KINDS,
    VerilogTestbenchOptions,
    render_verilog_testbench_source,
    write_verilog_testbench,
)
from agent_mama.atpg.wgl_io import (
    WglOptions,
    read_wgl_patterns,
    render_wgl_text,
    write_wgl_patterns,
)
from agent_mama.core.models import FaultStatistics, FaultType, Pattern, PatternSet
from agent_mama.core.patterns_spec import (
    PatternsSpecExecutionReport,
    PatternsSpecification,
    PatternsStepExecutionResult,
    SdfInfo,
)
from agent_mama.errors import SimulationError, TessentCommandError
from agent_mama.sim.mismatch_analyzer import (
    DiagnosisOptions,
    DiagnosisReport,
    FailureEntry,
    MismatchAnalyzer,
    failures_from_simulation_result,
    format_diagnosis_report,
    format_mismatch_sources,
    read_failures_file,
    write_diagnosis_report,
    write_failures_file,
)
from agent_mama.sim.simulator import (
    MonitorOptions,
    SdfFile,
    SimulationOptions,
    SimulationResult,
    TestbenchSimulator,
    load_testbench_bundle,
    parse_plusargs,
    read_sdf_file,
)
from agent_mama.sim.vcd_writer import (
    VcdIndex,
    VcdIndexedReader,
    VcdOptions,
    build_vcd_index,
    compare_vcd_files,
    parse_vcd_timescale_ps,
)


def execute_report_statistics(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_statistics`` across active fault list, hierarchy & clock domains."""
    dispatcher._ensure_flat_model_ready()
    assert dispatcher.session.flat_model is not None

    tied_pis, tied_gates, _, blocked_ids, _ = dispatcher._collect_atpg_context_maps()
    _ = tied_pis
    if not dispatcher.session.faults:
        dispatcher.session.faults, _ = dispatcher.fault_manager.create_faults(
            dispatcher.session.flat_model,
            design=dispatcher.session.design,
            tied_gate_values=tied_gates,
            blocked_gate_ids=blocked_ids,
        )

    det_val = parsed.get("-Detailed_analysis")
    det_opt = parsed.get("detail_opt")
    det_flag = parsed.flag("-Detailed_analysis")
    det_di = (
        parsed.flag("-DI")
        or (isinstance(det_val, str) and det_val.strip().upper() == "DI")
        or (isinstance(det_opt, str) and det_opt.strip().upper() == "DI")
    )
    opts = StatisticsReportOptions(
        detailed_analysis=bool(det_flag or det_val is not None or det_di),
        detailed_di=bool(det_di),
        hierarchy=parsed.flag("-Hierarchy"),
        clock_domains=parsed.flag("-Clock_domains"),
        csv_format=parsed.flag("-CSV"),
        possible_credit=dispatcher.fault_simulator.options.possible_credit,
    )
    known_clocks: list[str] = []
    if dispatcher.session.design is not None and isinstance(dispatcher.session.design.attributes.get("clocks"), dict):
        known_clocks = sorted(str(k) for k in dispatcher.session.design.attributes["clocks"])

    design_name = dispatcher.session.design.top_module if dispatcher.session.design is not None else "design"
    report = format_statistics_report(
        dispatcher.session.faults,
        flat_model=dispatcher.session.flat_model,
        options=opts,
        scan_modes=list(dispatcher.session.scan_modes.values()),
        known_clocks=known_clocks,
        design_name=design_name,
    )
    dispatcher.session.transcript.log_raw(report)
    return report


def execute_analyze_fault(dispatcher: Any, parsed: Any) -> str:
    """Execute ``analyze_fault <pin> [-stuck {0|1} | -transition {rise|fall}]``."""
    dispatcher._ensure_flat_model_ready()
    assert dispatcher.session.flat_model is not None

    pin = parsed.get("pin")
    if not pin:
        raise TessentCommandError("analyze_fault requires a target <pin>.", code="CMD-006")

    tied_pis, tied_gates, clock_offs, blocked_ids, _ = dispatcher._collect_atpg_context_maps()
    if not dispatcher.session.faults:
        dispatcher.session.faults, _ = dispatcher.fault_manager.create_faults(
            dispatcher.session.flat_model,
            design=dispatcher.session.design,
            tied_gate_values=tied_gates,
            blocked_gate_ids=blocked_ids,
        )

    stuck_arg = parsed.get("-stuck")
    trans_arg = parsed.get("-transition")
    if trans_arg is not None:
        tv = str(trans_arg).strip().lower()
        ftype = FaultType.STR if tv in ("rise", "str", "r", "01") else FaultType.STF
    elif stuck_arg is not None:
        sv = str(stuck_arg).strip()
        if sv not in ("0", "1"):
            raise TessentCommandError(f"Invalid -stuck value '{sv}'; expected 0 or 1.", code="CMD-005")
        ftype = FaultType.SA0 if sv == "0" else FaultType.SA1
    elif dispatcher.fault_manager.options.fault_type == "transition":
        ftype = FaultType.STR
    else:
        ftype = FaultType.SA0

    abort_lim = (
        int(parsed.get("-abort_limit"))
        if parsed.get("-abort_limit") is not None
        else dispatcher.atpg_engine.options.podem.abort_limit
    )
    mapped_excs = (
        dispatcher.sdc.map_to_flat_model(dispatcher.session.flat_model)
        if (dispatcher.sdc.document.false_paths or dispatcher.sdc.document.multicycle_paths)
        else ()
    )

    fid_arg = parsed.get("-fault_id")
    rep = analyze_fault_target(
        dispatcher.session.flat_model,
        dispatcher.session.faults,
        pin=str(pin),
        fault_type=ftype,
        scan_modes=list(dispatcher.session.scan_modes.values()),
        tied_pi_values=tied_pis,
        tied_gate_values=tied_gates,
        clock_off_states=clock_offs,
        input_constraints=dispatcher.input_constraints,
        cell_constraints=dispatcher.cell_constraints,
        atpg_constraints=dispatcher.atpg_constraints,
        blocked_gate_ids=blocked_ids,
        mapped_sdc_exceptions=mapped_excs,
        abort_limit=abort_lim,
        skewed_load=dispatcher.atpg_engine.options.transition.skewed_load,
        collapse_groups=dispatcher.fault_manager.last_collapse_groups,
        fault_id=int(fid_arg) if fid_arg is not None else None,
    )
    show_cones = True if not parsed.flag("-no_cones") else False
    out = rep.format_report(show_cones=show_cones)
    dispatcher.session.transcript.log_raw(out)
    return out


def _parse_pattern_sets(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ("chain", "scan")
    tokens: list[str] = []
    items = raw if isinstance(raw, (list, tuple)) else (raw,)
    for item in items:
        for tok in str(item).replace(",", " ").split():
            low = tok.strip().lower()
            if not low:
                continue
            if low == "all":
                return ("chain", "scan")
            if low not in VALID_PATTERN_SET_KINDS:
                raise TessentCommandError(
                    f"Invalid -pattern_sets token '{tok}'; expected 'chain' and/or 'scan'.",
                    code="CMD-005",
                )
            if low not in tokens:
                tokens.append(low)
    return tuple(tokens) if tokens else ("chain", "scan")


def execute_write_patterns(dispatcher: Any, parsed: Any) -> str:
    """Execute ``write_patterns`` supporting Phase 59 Verilog TB bundles + legacy formats."""
    fmt = "verilog"
    if parsed.flag("-stil"):
        fmt = "stil"
    elif parsed.flag("-wgl"):
        fmt = "wgl"
    elif parsed.flag("-ascii"):
        fmt = "ascii"
    elif parsed.flag("-binary"):
        fmt = "binary"
    elif parsed.flag("-patdb"):
        fmt = "patdb"

    unused = tuple(str(x) for x in (parsed.options.get("-exclude_unused") or ()))
    dest_file = parsed.get("file")

    padding = "pad0"
    pad_flags = sum(
        1 for f in ("-NOPadding", "-PAD0", "-PAD1") if parsed.flag(f)
    )
    if pad_flags > 1:
        raise TessentCommandError(
            "Options -NOPadding, -PAD0, and -PAD1 are mutually exclusive.",
            code="CMD-005",
        )
    if parsed.flag("-NOPadding"):
        padding = "none"
    elif parsed.flag("-PAD1"):
        padding = "pad1"
    elif parsed.flag("-PAD0"):
        padding = "pad0"

    if parsed.flag("-parallel") and parsed.flag("-serial"):
        raise TessentCommandError(
            "Options -parallel and -serial are mutually exclusive.",
            code="CMD-005",
        )

    begin_raw = parsed.get("-Begin")
    end_raw = parsed.get("-End")
    range_raw = parsed.get("-Range")
    sample_raw = parsed.get("-Sample")
    max_loads_raw = parsed.get("-MAXloads")
    raw_psets = parsed.options.get("-pattern_sets")
    cli_psets = _parse_pattern_sets(raw_psets) if raw_psets else None

    base_filter = getattr(dispatcher, "pattern_filter", None)
    if not isinstance(base_filter, PatternFilterSpec):
        base_filter = PatternFilterSpec()
    merged_filter = base_filter.merged_with(
        begin=int(begin_raw) if begin_raw is not None else None,
        end=int(end_raw) if end_raw is not None else None,
        range_spec=str(range_raw) if range_raw is not None else None,
        sample=int(sample_raw) if sample_raw is not None else None,
        pattern_sets=cli_psets,
    )
    active_pset = (
        apply_pattern_filter(
            dispatcher.session.pattern_set,
            PatternFilterSpec(pattern_type=merged_filter.pattern_type),
        )
        if merged_filter.pattern_type
        else dispatcher.session.pattern_set
    )

    scan_modes = list(dispatcher.session.scan_modes.values())
    test_proc = dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None
    param_doc = dispatcher.paramfile.document if hasattr(dispatcher, "paramfile") else None

    if fmt == "stil":
        stil_ver = str(parsed.get("-stil_version") or "2005")
        s_opts = StilOptions(
            version=stil_ver,
            serial=parsed.flag("-serial"),
            begin=merged_filter.begin,
            end=merged_filter.end,
            sample=merged_filter.sample,
            pattern_sets=merged_filter.pattern_sets,
            padding=padding,
            exclude_unused=unused,
            replace=parsed.flag("-replace"),
        )
        if dest_file is None:
            return render_stil_text(
                active_pset,
                options=s_opts,
                design=dispatcher.session.design,
                flat_model=dispatcher.session.flat_model,
                scan_modes=scan_modes,
                test_proc=test_proc,
                param_doc=param_doc,
            )
        s_res = write_stil_patterns(
            active_pset,
            stil_path=Path(str(dest_file)),
            options=s_opts,
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            scan_modes=scan_modes,
            test_proc=test_proc,
            param_doc=param_doc,
        )
        msg = s_res.format_summary()
        dispatcher.session.transcript.log_raw(msg)
        return msg

    if fmt == "wgl":
        w_opts = WglOptions(
            serial=parsed.flag("-serial"),
            begin=merged_filter.begin,
            end=merged_filter.end,
            sample=merged_filter.sample,
            pattern_sets=merged_filter.pattern_sets,
            padding=padding,
            exclude_unused=unused,
            replace=parsed.flag("-replace"),
        )
        if dest_file is None:
            return render_wgl_text(
                active_pset,
                options=w_opts,
                design=dispatcher.session.design,
                flat_model=dispatcher.session.flat_model,
                scan_modes=scan_modes,
                test_proc=test_proc,
                param_doc=param_doc,
            )
        w_res = write_wgl_patterns(
            active_pset,
            wgl_path=Path(str(dest_file)),
            options=w_opts,
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            scan_modes=scan_modes,
            test_proc=test_proc,
            param_doc=param_doc,
        )
        msg = w_res.format_summary()
        dispatcher.session.transcript.log_raw(msg)
        return msg

    if fmt in ("ascii", "binary", "patdb"):
        p_opts = PatternIoOptions(
            serial=parsed.flag("-serial"),
            begin=merged_filter.begin,
            end=merged_filter.end,
            sample=merged_filter.sample,
            pattern_sets=merged_filter.pattern_sets,
            padding=padding,
            exclude_unused=unused,
            replace=parsed.flag("-replace"),
        )
        if fmt == "ascii":
            if dest_file is None:
                return render_ascii_pat_text(
                    active_pset,
                    options=p_opts,
                    design=dispatcher.session.design,
                    flat_model=dispatcher.session.flat_model,
                    scan_modes=scan_modes,
                    test_proc=test_proc,
                    param_doc=param_doc,
                )
            res = write_ascii_patterns(
                active_pset,
                ascii_path=Path(str(dest_file)),
                options=p_opts,
                design=dispatcher.session.design,
                flat_model=dispatcher.session.flat_model,
                scan_modes=scan_modes,
                test_proc=test_proc,
                param_doc=param_doc,
            )
        elif fmt == "binary":
            if dest_file is None:
                raise TessentCommandError("write_patterns -binary requires an output <file> path.", code="CMD-006")
            res = write_binary_patterns(
                active_pset,
                binary_path=Path(str(dest_file)),
                options=p_opts,
                design=dispatcher.session.design,
                scan_modes=scan_modes,
                param_doc=param_doc,
            )
        else:
            if dest_file is None:
                raise TessentCommandError("write_patterns -patdb requires an output <file> path.", code="CMD-006")
            res = write_patdb_patterns(
                active_pset,
                patdb_path=Path(str(dest_file)),
                options=p_opts,
                design=dispatcher.session.design,
                scan_modes=scan_modes,
                param_doc=param_doc,
            )
        msg = res.format_summary()
        dispatcher.session.transcript.log_raw(msg)
        return msg

    opts = VerilogTestbenchOptions(
        serial=parsed.flag("-serial"),
        begin=merged_filter.begin,
        end=merged_filter.end,
        sample=merged_filter.sample,
        pattern_sets=merged_filter.pattern_sets,
        max_loads=int(max_loads_raw) if max_loads_raw is not None else None,
        padding=padding,
        exclude_unused=unused,
        replace=parsed.flag("-replace"),
    )

    if parsed.flag("-serial") and active_pset is not None:
        comp_ps = active_pset.attributes.get("edt_compressed_ps")
        ext_modes = active_pset.attributes.get("edt_ext_scan_modes")
        if comp_ps is not None:
            active_pset = comp_ps
            if ext_modes:
                scan_modes = list(ext_modes)
            opts = VerilogTestbenchOptions(
                serial=opts.serial,
                begin=opts.begin,
                end=opts.end,
                sample=opts.sample,
                pattern_sets=opts.pattern_sets,
                max_loads=opts.max_loads,
                padding="none",
                exclude_unused=opts.exclude_unused,
                replace=opts.replace,
            )

    if dest_file is None:
        return render_verilog_testbench_source(
            active_pset,
            options=opts,
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            scan_modes=scan_modes,
            test_proc=test_proc,
            param_doc=param_doc,
        )

    bundle = write_verilog_testbench(
        active_pset,
        verilog_path=Path(str(dest_file)),
        options=opts,
        design=dispatcher.session.design,
        flat_model=dispatcher.session.flat_model,
        scan_modes=scan_modes,
        test_proc=test_proc,
        param_doc=param_doc,
    )
    dispatcher.last_tb_path = bundle.verilog_path
    summary = bundle.format_summary()
    dispatcher.session.transcript.log_raw(summary)
    return summary


def execute_read_patterns(dispatcher: Any, parsed: Any) -> str:
    """Execute ``read_patterns <file> [-stil] [-external] [-ignore_errors]`` (Phase 60)."""
    src_raw = parsed.get("file")
    if not src_raw:
        raise TessentCommandError("read_patterns requires a pattern <file> path.", code="CMD-006")
    src = Path(str(src_raw))
    if not src.is_file():
        raise TessentCommandError(f"Pattern file not found: '{src}'.", code="CMD-404")

    fmt = ""
    if parsed.flag("-stil"):
        fmt = "stil"
    elif parsed.flag("-wgl"):
        fmt = "wgl"
    elif parsed.flag("-ascii"):
        fmt = "ascii"
    elif parsed.flag("-binary"):
        fmt = "binary"
    elif parsed.flag("-patdb"):
        fmt = "patdb"
    else:
        ext = src.suffix.lower()
        if ext in (".stil", ".stf"):
            fmt = "stil"
        elif ext == ".wgl":
            fmt = "wgl"
        elif ext in (".pat", ".ascii"):
            fmt = "ascii"
        elif ext == ".patdb":
            fmt = "patdb"
        else:
            raw_head = src.read_bytes()[:256]
            if raw_head.startswith(BINARY_MAGIC):
                fmt = "binary"
            elif raw_head.startswith(b"\x1f\x8b"):
                fmt = "patdb"
            else:
                head = raw_head.decode("utf-8", errors="ignore")
                if "STIL" in head:
                    fmt = "stil"
                elif head.lstrip().startswith("waveform "):
                    fmt = "wgl"
                elif "Header_Data" in head or "# ASCII Pattern File" in head or "# PI:" in head:
                    fmt = "ascii"

    scan_modes = list(dispatcher.session.scan_modes.values())
    if fmt == "stil":
        pset, doc = read_stil_patterns(
            src,
            design=dispatcher.session.design,
            scan_modes=scan_modes,
            ignore_errors=parsed.flag("-ignore_errors"),
        )
        dispatcher.session.pattern_set = pset
        dispatcher.session.unsaved_patterns = False
        msg = (
            f"// Note: read_patterns: loaded {pset.pattern_count} pattern(s) "
            f"(format=STIL-{doc.stil_version}, chains={len(pset.chain_order)}, "
            f"fault_type={pset.fault_type.value}, validation=PASS)."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    if fmt == "wgl":
        pset, doc = read_wgl_patterns(
            src,
            design=dispatcher.session.design,
            scan_modes=scan_modes,
            ignore_errors=parsed.flag("-ignore_errors"),
        )
        dispatcher.session.pattern_set = pset
        dispatcher.session.unsaved_patterns = False
        msg = (
            f"// Note: read_patterns: loaded {pset.pattern_count} pattern(s) "
            f"(format=WGL-{doc.wgl_mode}, chains={len(pset.chain_order)}, "
            f"vectors={doc.total_vector_rows}, fault_type={pset.fault_type.value}, validation=PASS)."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    if fmt == "ascii":
        pset, doc = read_ascii_patterns(
            src,
            design=dispatcher.session.design,
            scan_modes=scan_modes,
            ignore_errors=parsed.flag("-ignore_errors"),
        )
        dispatcher.session.pattern_set = pset
        dispatcher.session.unsaved_patterns = False
        msg = (
            f"// Note: read_patterns: loaded {pset.pattern_count} pattern(s) "
            f"(format=ASCII, chains={len(pset.chain_order)}, "
            f"fault_type={pset.fault_type.value}, validation=PASS)."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    if fmt == "binary":
        pset = read_binary_patterns(
            src,
            design=dispatcher.session.design,
            scan_modes=scan_modes,
            ignore_errors=parsed.flag("-ignore_errors"),
        )
        dispatcher.session.pattern_set = pset
        dispatcher.session.unsaved_patterns = False
        msg = (
            f"// Note: read_patterns: loaded {pset.pattern_count} pattern(s) "
            f"(format=BINARY, chains={len(pset.chain_order)}, "
            f"fault_type={pset.fault_type.value}, validation=PASS)."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    if fmt == "patdb":
        pset = read_patdb_patterns(
            src,
            design=dispatcher.session.design,
            scan_modes=scan_modes,
            ignore_errors=parsed.flag("-ignore_errors"),
        )
        dispatcher.session.pattern_set = pset
        dispatcher.session.unsaved_patterns = False
        msg = (
            f"// Note: read_patterns: loaded {pset.pattern_count} pattern(s) "
            f"(format=PATDB, chains={len(pset.chain_order)}, "
            f"fault_type={pset.fault_type.value}, validation=PASS)."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    raise TessentCommandError(
        f"Unsupported or unrecognized pattern format '{fmt or src.suffix}' in read_patterns.",
        code="CMD-005",
    )


def _sync_patterns_specs_from_config(dispatcher: Any) -> None:
    """Import any ``PatternsSpecification`` wrappers defined via ``read_config_data``."""
    cfg_roots = dispatcher.config.roots if hasattr(dispatcher, "config") else ()
    design_name = dispatcher.session.design.top_module if dispatcher.session.design is not None else "design"
    for node in cfg_roots:
        if node.wrapper_type == "PatternsSpecification":
            spec = PatternsSpecification.from_config_node(node, default_design=design_name)
            dispatcher.patterns_spec.specifications[spec.patterns_id] = spec


def execute_create_patterns_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``create_patterns_specification`` to build a declarative spec DOM."""
    _sync_patterns_specs_from_config(dispatcher)
    design_id = str(parsed.get("-design_id") or "gate")
    pattern_id = str(parsed.get("-pattern_id") or "patterns_0")

    raw_fts = parsed.options.get("-fault_type")
    if not raw_fts:
        fault_types: tuple[str, ...] = (dispatcher.fault_manager.options.fault_type,)
    else:
        fts: list[str] = []
        items = raw_fts if isinstance(raw_fts, (list, tuple)) else (raw_fts,)
        for item in items:
            for tok in str(item).replace(",", " ").split():
                if tok.strip():
                    fts.append(tok.strip().lower())
        fault_types = tuple(fts) if fts else ("stuck",)

    has_serial = parsed.flag("-serial")
    has_parallel = parsed.flag("-parallel") or not has_serial

    extras: list[str] = []
    for fmt_flag, fmt_name in (("-stil", "stil"), ("-wgl", "wgl"), ("-ascii", "ascii"), ("-patdb", "patdb")):
        if parsed.flag(fmt_flag):
            extras.append(fmt_name)

    sdf_path = parsed.get("-sdf")
    sdf_info = SdfInfo(typ_sdf=str(sdf_path)) if sdf_path else None
    max_loads = int(parsed.get("-max_loads")) if parsed.get("-max_loads") is not None else None

    spec = dispatcher.patterns_spec.create_specification(
        dispatcher.session.design,
        scan_modes=dispatcher.session.scan_modes,
        design_id=design_id,
        patterns_id=pattern_id,
        fault_types=fault_types,
        parallel=has_parallel,
        serial=has_serial,
        extra_formats=extras,
        skewed_load=parsed.flag("-skewed_load"),
        sdf_info=sdf_info,
        max_loads=max_loads,
        replace=parsed.flag("-replace"),
    )

    if hasattr(dispatcher, "config") and hasattr(dispatcher.config, "roots"):
        node = spec.to_config_node()
        dispatcher.config.roots = [
            n for n in dispatcher.config.roots
            if not (n.wrapper_type == "PatternsSpecification" and n.instance_id == node.instance_id)
        ]
        dispatcher.config.roots.append(node)

    msg = (
        f"// Note: create_patterns_specification: created '{spec.patterns_id}' "
        f"(design={spec.design_name}_{spec.design_id}, steps={len(spec.patterns[0].test_steps) if spec.patterns else 0})."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_report_patterns_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_patterns_specification``."""
    _sync_patterns_specs_from_config(dispatcher)
    out = dispatcher.patterns_spec.format_report(parsed.get("-pattern_id"))
    dispatcher.session.transcript.log_raw(out)
    return out


def execute_check_patterns_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``check_patterns_specification``."""
    _sync_patterns_specs_from_config(dispatcher)
    spec = dispatcher.patterns_spec.get_specification(parsed.get("-pattern_id"))
    lines = dispatcher.patterns_spec.check_specification(
        spec,
        design=dispatcher.session.design,
        scan_modes=dispatcher.session.scan_modes,
    )
    out = "\n".join(lines)
    dispatcher.session.transcript.log_note(out)
    return out


def execute_delete_patterns_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``delete_patterns_specification``."""
    pid = parsed.get("-pattern_id")
    deleted = dispatcher.patterns_spec.delete_specification(pid, delete_all=parsed.flag("-all"))
    if hasattr(dispatcher, "config") and hasattr(dispatcher.config, "roots"):
        if parsed.flag("-all") or pid is None:
            dispatcher.config.roots = [n for n in dispatcher.config.roots if n.wrapper_type != "PatternsSpecification"]
        else:
            dispatcher.config.roots = [
                n
                for n in dispatcher.config.roots
                if not (n.wrapper_type == "PatternsSpecification" and str(n.get_property("patterns_id", "")) == str(pid))
            ]
    return f"deleted={deleted}"


def execute_process_patterns_specification(dispatcher: Any, parsed: Any) -> str:
    """Execute ``process_patterns_specification`` multi-step ATPG & testbench generation (M079)."""
    dispatcher._ensure_flat_model_ready()
    assert dispatcher.session.flat_model is not None

    _sync_patterns_specs_from_config(dispatcher)
    spec = dispatcher.patterns_spec.get_specification(parsed.get("-pattern_id"))
    if not parsed.flag("-ignore_errors"):
        dispatcher.patterns_spec.check_specification(
            spec,
            design=dispatcher.session.design,
            scan_modes=dispatcher.session.scan_modes,
        )

    tied_pis, tied_gates, clock_offs, blocked_ids, has_constraints = dispatcher._collect_atpg_context_maps()
    mapped_excs = (
        dispatcher.sdc.map_to_flat_model(dispatcher.session.flat_model)
        if (dispatcher.sdc.document.false_paths or dispatcher.sdc.document.multicycle_paths)
        else ()
    )
    if not dispatcher.atpg_engine.options.transition.capture_clocks and clock_offs:
        dispatcher.atpg_engine.options.transition.capture_clocks = tuple(sorted(clock_offs))

    tsdb_root = Path(str(parsed.get("-tsdb_outdir") or dispatcher.tsdb.output_dir))
    pat_dir = tsdb_root / "patterns" / f"{spec.design_name}_{spec.design_id}.patterns_{spec.patterns_id}"
    pat_dir.mkdir(parents=True, exist_ok=True)
    replace_files = parsed.flag("-replace") or True

    orig_fault_type = dispatcher.fault_manager.options.fault_type
    orig_abort = dispatcher.atpg_engine.options.podem.abort_limit
    orig_skew = dispatcher.atpg_engine.options.transition.skewed_load
    orig_hold_pi = dispatcher.atpg_engine.options.transition.hold_pi
    orig_seq_depth = dispatcher.atpg_engine.options.sequential.sequential_depth
    orig_latches = dispatcher.atpg_engine.options.sequential.transparent_latches
    orig_rand = dispatcher.atpg_engine.options.random.enabled

    step_results: list[PatternsStepExecutionResult] = []
    combined_patterns: list[Pattern] = []
    last_step_pset: PatternSet | None = None
    last_step_faults = dispatcher.session.faults

    scan_modes_list = list(dispatcher.session.scan_modes.values())
    test_proc = dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None
    param_doc = dispatcher.paramfile.document if hasattr(dispatcher, "paramfile") else None

    try:
        for pat_blk in spec.patterns:
            sim_opts = pat_blk.simulation_options or spec.simulation_options
            blk_adv = pat_blk.advanced_options or spec.advanced_options

            for step in pat_blk.test_steps:
                adv = step.advanced_options or blk_adv
                dispatcher.fault_manager.options.fault_type = step.fault_type
                dispatcher.atpg_engine.options.podem.abort_limit = adv.abort_limit
                dispatcher.atpg_engine.options.transition.skewed_load = (
                    step.skewed_load if step.skewed_load is not None else adv.skewed_load
                )
                dispatcher.atpg_engine.options.transition.hold_pi = adv.hold_pi
                dispatcher.atpg_engine.options.sequential.sequential_depth = (
                    adv.sequential_depth if adv.sequential_depth > 1 else 0
                )
                dispatcher.atpg_engine.options.sequential.transparent_latches = adv.transparent_latches
                dispatcher.atpg_engine.options.random.enabled = adv.random_patterns

                step_faults, _ = dispatcher.fault_manager.create_faults(
                    dispatcher.session.flat_model,
                    design=dispatcher.session.design,
                    tied_gate_values=tied_gates,
                    blocked_gate_ids=blocked_ids,
                )
                run_rep = dispatcher.atpg_engine.create_patterns(
                    dispatcher.session.flat_model,
                    step_faults,
                    design_name=spec.design_name,
                    scan_modes=scan_modes_list,
                    tied_pi_values=tied_pis,
                    tied_gate_values=tied_gates,
                    clock_off_states=clock_offs,
                    has_atpg_constraints=has_constraints,
                    has_cell_constraints=bool(dispatcher.cell_constraints),
                    mapped_sdc_exceptions=mapped_excs,
                    simulator=dispatcher.fault_simulator,
                    fault_type=step.fault_type,
                    mode_name=step.scan_mode,
                )
                step_pset = run_rep.pattern_set
                last_step_pset = step_pset
                last_step_faults = step_faults
                stats = FaultStatistics.from_faults(
                    step_faults,
                    possible_credit=dispatcher.fault_simulator.options.possible_credit,
                )

                for p in step_pset.patterns:
                    combined_patterns.append(
                        Pattern(
                            pattern_id=len(combined_patterns),
                            pattern_type=p.pattern_type,
                            pi_values=p.pi_values,
                            po_expected=p.po_expected,
                            scan_loads=dict(p.scan_loads),
                            scan_unloads=dict(p.scan_unloads),
                            capture_clocks=p.capture_clocks,
                            procedure_name=p.procedure_name,
                            cycles=p.cycles,
                            frames=p.frames,
                            comment=f"step={step.step_id}",
                        )
                    )

                step_files: list[str] = []
                if sim_opts.generate_verilog_testbench:
                    if sim_opts.parallel:
                        v_par = pat_dir / f"{step.step_id}_parallel.v"
                        b_par = write_verilog_testbench(
                            step_pset,
                            verilog_path=v_par,
                            options=VerilogTestbenchOptions(
                                serial=False,
                                max_loads=sim_opts.max_loads,
                                replace=replace_files,
                            ),
                            design=dispatcher.session.design,
                            flat_model=dispatcher.session.flat_model,
                            scan_modes=scan_modes_list,
                            test_proc=test_proc,
                            param_doc=param_doc,
                        )
                        step_files.extend(
                            str(p.name)
                            for p in (b_par.verilog_path, *b_par.vec_paths, b_par.cfg_path, b_par.po_name_path, b_par.chain_name_path)
                        )
                    if sim_opts.serial:
                        v_ser = pat_dir / f"{step.step_id}_serial.v"
                        b_ser = write_verilog_testbench(
                            step_pset,
                            verilog_path=v_ser,
                            options=VerilogTestbenchOptions(
                                serial=True,
                                max_loads=sim_opts.max_loads,
                                replace=replace_files,
                            ),
                            design=dispatcher.session.design,
                            flat_model=dispatcher.session.flat_model,
                            scan_modes=scan_modes_list,
                            test_proc=test_proc,
                            param_doc=param_doc,
                        )
                        step_files.extend(
                            str(p.name)
                            for p in (b_ser.verilog_path, *b_ser.vec_paths, b_ser.cfg_path, b_ser.po_name_path, b_ser.chain_name_path)
                        )

                for efmt in sim_opts.extra_formats:
                    if efmt == "stil":
                        sp = pat_dir / f"{step.step_id}.stil"
                        write_stil_patterns(
                            step_pset,
                            stil_path=sp,
                            options=StilOptions(replace=replace_files),
                            design=dispatcher.session.design,
                            flat_model=dispatcher.session.flat_model,
                            scan_modes=scan_modes_list,
                            test_proc=test_proc,
                            param_doc=param_doc,
                        )
                        step_files.append(sp.name)
                    elif efmt == "wgl":
                        wp = pat_dir / f"{step.step_id}.wgl"
                        write_wgl_patterns(
                            step_pset,
                            wgl_path=wp,
                            options=WglOptions(serial=sim_opts.serial and not sim_opts.parallel, replace=replace_files),
                            design=dispatcher.session.design,
                            flat_model=dispatcher.session.flat_model,
                            scan_modes=scan_modes_list,
                            test_proc=test_proc,
                            param_doc=param_doc,
                        )
                        step_files.append(wp.name)
                    elif efmt == "ascii":
                        ap = pat_dir / f"{step.step_id}.pat"
                        write_ascii_patterns(
                            step_pset,
                            ascii_path=ap,
                            options=PatternIoOptions(replace=replace_files),
                            design=dispatcher.session.design,
                            flat_model=dispatcher.session.flat_model,
                            scan_modes=scan_modes_list,
                            test_proc=test_proc,
                            param_doc=param_doc,
                        )
                        step_files.append(ap.name)
                    elif efmt == "patdb":
                        dp = pat_dir / f"{step.step_id}.patdb"
                        write_patdb_patterns(
                            step_pset,
                            patdb_path=dp,
                            options=PatternIoOptions(replace=replace_files),
                            design=dispatcher.session.design,
                            scan_modes=scan_modes_list,
                            param_doc=param_doc,
                        )
                        step_files.append(dp.name)

                step_results.append(
                    PatternsStepExecutionResult(
                        step_id=step.step_id,
                        fault_type=step.fault_type,
                        scan_mode=step.scan_mode,
                        pattern_count=step_pset.pattern_count,
                        detected_faults=stats.detected_faults,
                        total_faults=stats.total_faults,
                        test_coverage_pct=stats.test_coverage_pct,
                        fault_coverage_pct=stats.fault_coverage_pct,
                        generated_files=tuple(step_files),
                    )
                )
    finally:
        dispatcher.fault_manager.options.fault_type = orig_fault_type
        dispatcher.atpg_engine.options.podem.abort_limit = orig_abort
        dispatcher.atpg_engine.options.transition.skewed_load = orig_skew
        dispatcher.atpg_engine.options.transition.hold_pi = orig_hold_pi
        dispatcher.atpg_engine.options.sequential.sequential_depth = orig_seq_depth
        dispatcher.atpg_engine.options.sequential.transparent_latches = orig_latches
        dispatcher.atpg_engine.options.random.enabled = orig_rand

    merged_pset = PatternSet(
        name=spec.design_name,
        fault_type=last_step_pset.fault_type if last_step_pset is not None else FaultType.SA0,
        mode_name=last_step_pset.mode_name if last_step_pset is not None else "internal",
        pi_order=last_step_pset.pi_order if last_step_pset is not None else (),
        po_order=last_step_pset.po_order if last_step_pset is not None else (),
        chain_order=last_step_pset.chain_order if last_step_pset is not None else (),
        patterns=combined_patterns,
    )
    dispatcher.session.faults = last_step_faults
    dispatcher.session.pattern_set = merged_pset
    dispatcher.session.unsaved_patterns = False

    (pat_dir / "patterns.json").write_text(merged_pset.to_json(indent=2), encoding="utf-8")

    clk_periods: dict[str, float] = {}
    if dispatcher.session.design is not None and isinstance(dispatcher.session.design.attributes.get("clocks"), dict):
        for cn, cs in dispatcher.session.design.attributes["clocks"].items():
            clk_periods[str(cn)] = float(cs.get("period", 100.0)) if isinstance(cs, dict) else 100.0

    report: PatternsSpecExecutionReport = dispatcher.patterns_spec.write_spec_and_dictionary(
        spec,
        tsdb_outdir=tsdb_root,
        step_results=step_results,
        design=dispatcher.session.design,
        scan_modes=dispatcher.session.scan_modes,
        clock_periods=clk_periods,
        pi_order=merged_pset.pi_order,
        po_order=merged_pset.po_order,
        chain_order=merged_pset.chain_order,
    )
    summary = report.format_summary()
    dispatcher.session.transcript.log_note(summary)
    return summary


def execute_simulate_patterns(dispatcher: Any, parsed: Any) -> str:
    """Execute ``simulate_patterns [-source ...] [-store_patterns ...]`` (Phase 64, M080)."""
    dispatcher._ensure_flat_model_ready()
    assert dispatcher.session.flat_model is not None

    tied_pis, tied_gates, clock_offs, blocked_ids, _ = dispatcher._collect_atpg_context_maps()
    if not dispatcher.session.faults:
        dispatcher.session.faults, _ = dispatcher.fault_manager.create_faults(
            dispatcher.session.flat_model,
            design=dispatcher.session.design,
            tied_gate_values=tied_gates,
            blocked_gate_ids=blocked_ids,
        )

    src = str(parsed.get("-source") or "internal").strip().lower()
    store_mode = str(parsed.get("-store_patterns") or "all").strip().lower()
    cnt_raw = parsed.get("-patterns")
    pat_cnt = int(cnt_raw) if cnt_raw is not None else None
    seed_raw = parsed.get("-seed")
    seed_val = (
        int(seed_raw)
        if seed_raw is not None
        else int(getattr(dispatcher.atpg_engine.options.random, "seed", 1))
    )
    pset_name = str(parsed.get("-pattern_set")) if parsed.get("-pattern_set") is not None else None

    opts = GradingOptions(
        source=src,
        store_patterns=store_mode,
        pattern_count=pat_cnt,
        seed=seed_val,
        pattern_set_name=pset_name,
    )

    mapped_excs = (
        dispatcher.sdc.map_to_flat_model(dispatcher.session.flat_model)
        if (dispatcher.sdc.document.false_paths or dispatcher.sdc.document.multicycle_paths)
        else ()
    )
    design_name = dispatcher.session.design.top_module if dispatcher.session.design is not None else "design"

    res = grade_patterns(
        dispatcher.session.flat_model,
        dispatcher.session.faults,
        options=opts,
        pattern_set=dispatcher.session.pattern_set,
        design_name=design_name,
        scan_modes=list(dispatcher.session.scan_modes.values()),
        tied_pi_values=tied_pis,
        tied_gate_values=tied_gates,
        clock_off_states=clock_offs,
        mapped_sdc_exceptions=mapped_excs,
        sdc_masking=dispatcher.atpg_engine.options.transition.sdc_masking,
        transparent_latches=dispatcher.atpg_engine.options.sequential.transparent_latches,
        simulator=dispatcher.fault_simulator,
        atpg_engine=dispatcher.atpg_engine,
        fault_type_str=dispatcher.fault_manager.options.fault_type,
    )

    if store_mode == "none":
        dispatcher.session.pattern_set = None
        dispatcher.session.unsaved_patterns = False
    elif res.retained_pattern_set is not None and (src in ("random", "bist") or store_mode == "effective"):
        dispatcher.session.pattern_set = res.retained_pattern_set
        dispatcher.session.unsaved_patterns = True

    msg = res.format_summary()
    if src == "random":
        bsize = max(1, int(getattr(dispatcher.atpg_engine.options.random, "batch_size", 64)))
        batches = max(1, (res.patterns_simulated + bsize - 1) // bsize)
        msg = f"{msg} patterns={res.patterns_simulated} (batches={batches})"
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_verify_patterns(dispatcher: Any, parsed: Any) -> str:
    """Execute ``verify_patterns [-ignore_errors] [-no_cache]`` (Phase 64, M080)."""
    dispatcher._ensure_flat_model_ready()
    assert dispatcher.session.flat_model is not None

    _, _, clock_offs, _, _ = dispatcher._collect_atpg_context_maps()
    test_proc = dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None
    cache = None if parsed.flag("-no_cache") else getattr(dispatcher, "pattern_verify_cache", None)

    report = verify_patterns_compatibility(
        dispatcher.session.flat_model,
        dispatcher.session.pattern_set,
        design=dispatcher.session.design,
        scan_modes=list(dispatcher.session.scan_modes.values()),
        clock_off_states=clock_offs,
        test_proc=test_proc,
        startup_cache=cache,
        ignore_errors=parsed.flag("-ignore_errors"),
    )
    msg = report.format_report()
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_set_pattern_filtering(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_pattern_filtering`` updating session write filter (Phase 64, M081)."""
    base = (
        PatternFilterSpec()
        if parsed.flag("-reset") or not isinstance(getattr(dispatcher, "pattern_filter", None), PatternFilterSpec)
        else dispatcher.pattern_filter
    )
    raw_psets = parsed.options.get("-pattern_sets")
    cli_psets = _parse_pattern_sets(raw_psets) if raw_psets else None
    begin_raw = parsed.get("-Begin")
    end_raw = parsed.get("-End")
    range_raw = parsed.get("-Range") or parsed.get("range")
    sample_raw = parsed.get("-Sample")
    ptype_raw = parsed.get("-pattern_type")

    new_filt = base.merged_with(
        begin=int(begin_raw) if begin_raw is not None else None,
        end=int(end_raw) if end_raw is not None else None,
        range_spec=str(range_raw) if range_raw is not None else None,
        sample=int(sample_raw) if sample_raw is not None else None,
        pattern_sets=cli_psets,
        pattern_type=str(ptype_raw).strip().lower() if ptype_raw is not None else None,
    )
    dispatcher.pattern_filter = new_filt
    msg = new_filt.format_summary()
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_get_pattern_filtering(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_pattern_filtering`` returning active filter state (Phase 64, M081)."""
    _ = parsed
    filt = getattr(dispatcher, "pattern_filter", None)
    if not isinstance(filt, PatternFilterSpec):
        filt = PatternFilterSpec()
    return filt.format_summary()


def execute_reset_pattern_filtering(dispatcher: Any, parsed: Any) -> str:
    """Execute ``reset_pattern_filtering`` clearing active pattern filters (Phase 64, M081)."""
    _ = parsed
    dispatcher.pattern_filter = None
    msg = "// Pattern Filtering: reset (all patterns active)"
    dispatcher.session.transcript.log_note(msg)
    return msg


def _collect_plusargs_from_parsed(parsed: Any) -> list[str]:
    tokens: list[str] = []
    raw_p = parsed.get("-plusargs")
    if raw_p:
        tokens.extend(str(raw_p).replace(",", " ").split())
    for opt, key in (
        ("-STARTPAT", "STARTPAT"),
        ("-ENDPAT", "ENDPAT"),
        ("-CONFIG", "CONFIG"),
        ("-vcd_path", "VCD_PATH"),
    ):
        val = parsed.get(opt)
        if val is not None:
            tokens.append(f"+{key}={val}")
    for flag, key in (
        ("-CHAINTEST", "CHAINTEST"),
        ("-SKIP_SETUP", "SKIP_SETUP"),
        ("-END_AFTER_SETUP", "END_AFTER_SETUP"),
        ("-clock_monitor", "SIM_CLOCK_MONITOR"),
        ("-parallel_monitor", "SIM_PARALLEL_MONITOR"),
        ("-shift_debug", "SIM_SHIFT_DEBUG"),
        ("-vcd", "DEFINE+VCD"),
    ):
        if parsed.flag(flag):
            tokens.append(f"+{key}=1")
    return tokens


def execute_run_testbench_simulations(dispatcher: Any, parsed: Any) -> str:
    """Execute ``run_testbench_simulations`` natively on parallel/serial bundles (Phase 66, M084)."""
    dispatcher._ensure_flat_model_ready()
    if getattr(dispatcher.session, "flat_model", None) is None and getattr(dispatcher.session, "design", None) is not None:
        dispatcher._ensure_flat_model_ready()

    tied_pis, _, clock_offs, _, _ = dispatcher._collect_atpg_context_maps()
    scan_modes = list(dispatcher.session.scan_modes.values())
    test_proc = dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None
    param_doc = dispatcher.paramfile.document if hasattr(dispatcher, "paramfile") else None

    plus_tokens = _collect_plusargs_from_parsed(parsed)
    pargs = parse_plusargs(plus_tokens)
    sim_opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    sim_engine: TestbenchSimulator = getattr(dispatcher, "testbench_simulator", TestbenchSimulator(sim_opts))

    target_raw = parsed.get("file") or parsed.get("-tb_file")
    tb_targets: list[Path] = []
    if target_raw:
        tb_targets.append(Path(str(target_raw)))
    elif getattr(dispatcher, "last_tb_path", None) is not None and Path(dispatcher.last_tb_path).exists() and not (parsed.flag("-serial") or parsed.flag("-parallel") or parsed.flag("-both")):
        tb_targets.append(Path(dispatcher.last_tb_path))
    elif dispatcher.session.pattern_set is not None:
        sim_dir = Path(dispatcher.session.tsdb_dir) / "sim_tb"
        sim_dir.mkdir(parents=True, exist_ok=True)
        modes_to_run = (
            ("parallel", "serial")
            if parsed.flag("-both")
            else (("serial",) if parsed.flag("-serial") else ("parallel",))
        )
        for m in modes_to_run:
            vpath = sim_dir / f"auto_tb_{m}.v"
            bundle = write_verilog_testbench(
                dispatcher.session.pattern_set,
                verilog_path=vpath,
                options=VerilogTestbenchOptions(serial=(m == "serial"), replace=True),
                design=dispatcher.session.design,
                flat_model=dispatcher.session.flat_model,
                scan_modes=scan_modes,
                test_proc=test_proc,
                param_doc=param_doc,
            )
            tb_targets.append(bundle.verilog_path)
    else:
        raise TessentCommandError(
            "No Verilog testbench bundle or patterns loaded. Run write_patterns -verilog or create_patterns first.",
            code="CMD-004",
        )

    results: list[SimulationResult] = []
    logs: list[str] = []
    sdf_doc: SdfFile | None = getattr(dispatcher, "sdf_document", None)
    sdf_arg = parsed.get("-sdf")
    if sdf_arg:
        sdf_doc = read_sdf_file(Path(str(sdf_arg)))
        dispatcher.sdf_document = sdf_doc
    corner_arg = parsed.get("-sdf_corner")
    if corner_arg is not None:
        sim_opts = SimulationOptions(
            default_gate_delay_ps=sim_opts.default_gate_delay_ps,
            default_seq_delay_ps=sim_opts.default_seq_delay_ps,
            default_clock_period_ns=sim_opts.default_clock_period_ns,
            max_mismatches=sim_opts.max_mismatches,
            enable_vcd=sim_opts.enable_vcd,
            vcd_path=sim_opts.vcd_path,
            plusargs=sim_opts.plusargs,
            monitors=sim_opts.monitors,
            sdf_file=sim_opts.sdf_file,
            sdf_corner=str(corner_arg).strip().lower(),
            enable_timing_checks=sim_opts.enable_timing_checks,
            fail_on_timing_violation=sim_opts.fail_on_timing_violation,
        )

    for tb_p in tb_targets:
        res = sim_engine.run_bundle(
            tb_p,
            design=dispatcher.session.design,
            cell_registry=dispatcher.cell_registry,
            flat_model=dispatcher.session.flat_model,
            plusargs=pargs,
            clock_off_states=clock_offs,
            tied_pi_values=tied_pis,
            sdf=sdf_doc,
            options=sim_opts,
        )
        results.append(res)
        logs.extend(res.compilation_log)
        logs.extend(res.pattern_logs)

    dispatcher.last_tb_path = tb_targets[-1]
    dispatcher.last_simulation_result = results[-1]
    dispatcher.simulation_logs = logs
    summaries = "\n".join(r.format_summary() for r in results)
    dispatcher.session.transcript.log_note(summaries)
    return summaries


def execute_check_testbench_simulations(dispatcher: Any, parsed: Any) -> str:
    """Execute ``check_testbench_simulations [-report_status] [-get_status_dictionary]``."""
    import json as _json

    res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
    if res is None:
        raise TessentCommandError(
            "No testbench simulation results available. Run run_testbench_simulations first.",
            code="CMD-004",
        )
    if parsed.flag("-get_status_dictionary"):
        return _json.dumps(res.to_status_dictionary(), sort_keys=True)
    if not res.passed and not parsed.flag("-ignore_errors") and not parsed.flag("-report_status"):
        raise SimulationError(
            f"Testbench simulation FAILED ({len(res.mismatches)} mismatch(es) across {res.patterns_failed} pattern(s)).",
            code="SIM-011",
        )
    status_lbl = "PASS" if res.passed else "FAIL"
    msg = f"// check_testbench_simulations: {status_lbl} | {res.format_summary()}"
    if parsed.flag("-report_status"):
        vcd_part = f" vcd={res.vcd_path}" if res.vcd_path is not None else ""
        detail_line = (
            f"//   top_module={res.top_module} mode={res.mode} status={status_lbl} "
            f"patterns={res.patterns_simulated} passed={res.patterns_passed} failed={res.patterns_failed} "
            f"mismatches={len(res.mismatches)} timing_violations={len(res.timing_violations)} "
            f"elapsed={res.elapsed_ps}ps{vcd_part}"
        )
        msg = f"{msg}\n{detail_line}"
    dispatcher.session.transcript.log_note(msg)
    return msg


def _parse_bool_arg(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "on", "yes")


def execute_set_simulation_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_simulation_options`` updating kernel/TB & monitor defaults."""
    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    gd = parsed.get("-default_gate_delay_ps")
    sd = parsed.get("-default_seq_delay_ps")
    mm = parsed.get("-max_mismatches")
    wvf = parsed.get("-store_simulation_waveforms")
    vcd = parsed.get("-vcd_path")
    pa = parsed.get("-plusargs")

    cur_m = cur.monitors
    cm_raw = parsed.get("-clock_monitor")
    pm_raw = parsed.get("-parallel_monitor")
    sd_raw = parsed.get("-shift_debug")
    tol_raw = parsed.get("-clock_tolerance_pct")
    cyc_raw = parsed.get("-clock_monitor_cycles")

    new_mon = MonitorOptions(
        clock_monitor=_parse_bool_arg(cm_raw) if cm_raw is not None else cur_m.clock_monitor,
        parallel_monitor=_parse_bool_arg(pm_raw) if pm_raw is not None else cur_m.parallel_monitor,
        shift_debug=_parse_bool_arg(sd_raw) if sd_raw is not None else cur_m.shift_debug,
        clock_tolerance_pct=float(tol_raw) if tol_raw is not None else cur_m.clock_tolerance_pct,
        clock_monitor_cycles=int(cyc_raw) if cyc_raw is not None else cur_m.clock_monitor_cycles,
        fail_on_clock_violation=cur_m.fail_on_clock_violation,
        stop_on_first_shift_bug=cur_m.stop_on_first_shift_bug,
        occ_clock_periods_ps=dict(cur_m.occ_clock_periods_ps),
    )

    enable_vcd = cur.enable_vcd
    if wvf is not None:
        enable_vcd = _parse_bool_arg(wvf)
    new_opts = SimulationOptions(
        default_gate_delay_ps=int(gd) if gd is not None else cur.default_gate_delay_ps,
        default_seq_delay_ps=int(sd) if sd is not None else cur.default_seq_delay_ps,
        default_clock_period_ns=cur.default_clock_period_ns,
        max_mismatches=int(mm) if mm is not None else cur.max_mismatches,
        enable_vcd=enable_vcd,
        vcd_path=Path(str(vcd)) if vcd is not None else cur.vcd_path,
        plusargs=parse_plusargs(pa) if pa is not None else cur.plusargs,
        monitors=new_mon,
        sdf_file=cur.sdf_file,
        sdf_corner=cur.sdf_corner,
        enable_timing_checks=cur.enable_timing_checks,
        fail_on_timing_violation=cur.fail_on_timing_violation,
    )
    dispatcher.simulation_options = new_opts
    dispatcher.testbench_simulator = TestbenchSimulator(new_opts)
    msg = (
        f"// Note: set_simulation_options: gate_delay={new_opts.default_gate_delay_ps}ps, "
        f"seq_delay={new_opts.default_seq_delay_ps}ps, max_mismatches={new_opts.max_mismatches}, "
        f"vcd={'on' if new_opts.enable_vcd else 'off'}, "
        f"clock_monitor={'on' if new_mon.clock_monitor else 'off'}, "
        f"parallel_monitor={'on' if new_mon.parallel_monitor else 'off'}, "
        f"shift_debug={'on' if new_mon.shift_debug else 'off'}."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_get_simulation_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_simulation_options`` returning active simulation options."""
    _ = parsed
    opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    m = opts.monitors
    return (
        f"gate_delay_ps {opts.default_gate_delay_ps} seq_delay_ps {opts.default_seq_delay_ps} "
        f"max_mismatches {opts.max_mismatches} enable_vcd {'on' if opts.enable_vcd else 'off'} "
        f"clock_monitor {'on' if m.clock_monitor else 'off'} "
        f"parallel_monitor {'on' if m.parallel_monitor else 'off'} "
        f"shift_debug {'on' if m.shift_debug else 'off'} "
        f"clock_tolerance_pct {m.clock_tolerance_pct} clock_monitor_cycles {m.clock_monitor_cycles}"
    )


def execute_report_simulation_logs(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_simulation_logs`` returning compilation_log and pattern trace."""
    _ = parsed
    res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
    if res is None:
        logs: Sequence[str] = getattr(dispatcher, "simulation_logs", ())
        return "\n".join(logs) if logs else "// Note: No simulation logs recorded yet."
    return "\n".join([*res.compilation_log, *res.pattern_logs, res.format_summary()])


def execute_read_sdf(dispatcher: Any, parsed: Any) -> str:
    """Execute ``read_sdf <file> [-corner {min|typ|max}] [-disable_timing_checks]`` (Phase 68, M086)."""
    src = parsed.get("file") or parsed.get("-file")
    if not src:
        raise TessentCommandError("read_sdf requires an SDF <file> path.", code="CMD-006")
    sdf_path = Path(str(src))
    doc = read_sdf_file(sdf_path)
    dispatcher.sdf_document = doc

    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    corner = str(parsed.get("-corner") or cur.sdf_corner).strip().lower()
    en_tc = False if parsed.flag("-disable_timing_checks") else cur.enable_timing_checks
    new_opts = SimulationOptions(
        default_gate_delay_ps=cur.default_gate_delay_ps,
        default_seq_delay_ps=cur.default_seq_delay_ps,
        default_clock_period_ns=cur.default_clock_period_ns,
        max_mismatches=cur.max_mismatches,
        enable_vcd=cur.enable_vcd,
        vcd_path=cur.vcd_path,
        plusargs=cur.plusargs,
        monitors=cur.monitors,
        sdf_file=sdf_path,
        sdf_corner=corner,
        enable_timing_checks=en_tc,
        fail_on_timing_violation=cur.fail_on_timing_violation,
    )
    dispatcher.simulation_options = new_opts
    dispatcher.testbench_simulator = TestbenchSimulator(new_opts)
    msg = doc.format_summary()
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_report_sdf(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_sdf`` summarizing loaded SDF annotations."""
    _ = parsed
    doc: SdfFile | None = getattr(dispatcher, "sdf_document", None)
    if doc is None:
        return "// Note: No SDF file currently loaded in session."
    opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    return (
        f"{doc.format_summary()}\n"
        f"//   corner={opts.sdf_corner}, timing_checks={'on' if opts.enable_timing_checks else 'off'}, "
        f"fail_on_violation={'on' if opts.fail_on_timing_violation else 'off'}"
    )


def execute_delete_sdf(dispatcher: Any, parsed: Any) -> str:
    """Execute ``delete_sdf`` clearing active SDF timing data."""
    _ = parsed
    dispatcher.sdf_document = None
    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    new_opts = SimulationOptions(
        default_gate_delay_ps=cur.default_gate_delay_ps,
        default_seq_delay_ps=cur.default_seq_delay_ps,
        default_clock_period_ns=cur.default_clock_period_ns,
        max_mismatches=cur.max_mismatches,
        enable_vcd=cur.enable_vcd,
        vcd_path=cur.vcd_path,
        plusargs=cur.plusargs,
        monitors=cur.monitors,
        sdf_file=None,
        sdf_corner=cur.sdf_corner,
        enable_timing_checks=cur.enable_timing_checks,
        fail_on_timing_violation=cur.fail_on_timing_violation,
    )
    dispatcher.simulation_options = new_opts
    dispatcher.testbench_simulator = TestbenchSimulator(new_opts)
    msg = "// Note: delete_sdf cleared loaded SDF timing annotations."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_set_sdf_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_sdf_options`` configuring corner and timing-check enforcement."""
    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    corner_raw = parsed.get("-corner")
    tc_raw = parsed.get("-timing_checks")
    fail_raw = parsed.get("-fail_on_violation")

    corner = str(corner_raw).strip().lower() if corner_raw is not None else cur.sdf_corner
    en_tc = _parse_bool_arg(tc_raw) if tc_raw is not None else cur.enable_timing_checks
    fail_v = _parse_bool_arg(fail_raw) if fail_raw is not None else cur.fail_on_timing_violation
    new_opts = SimulationOptions(
        default_gate_delay_ps=cur.default_gate_delay_ps,
        default_seq_delay_ps=cur.default_seq_delay_ps,
        default_clock_period_ns=cur.default_clock_period_ns,
        max_mismatches=cur.max_mismatches,
        enable_vcd=cur.enable_vcd,
        vcd_path=cur.vcd_path,
        plusargs=cur.plusargs,
        monitors=cur.monitors,
        sdf_file=cur.sdf_file,
        sdf_corner=corner,
        enable_timing_checks=en_tc,
        fail_on_timing_violation=fail_v,
    )
    dispatcher.simulation_options = new_opts
    dispatcher.testbench_simulator = TestbenchSimulator(new_opts)
    msg = (
        f"// Note: set_sdf_options: corner={corner}, "
        f"timing_checks={'on' if en_tc else 'off'}, "
        f"fail_on_violation={'on' if fail_v else 'off'}."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_get_sdf_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_sdf_options`` querying active SDF annotation settings."""
    _ = parsed
    opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    return (
        f"corner {opts.sdf_corner} "
        f"timing_checks {'on' if opts.enable_timing_checks else 'off'} "
        "fail_on_violation {'on' if opts.fail_on_timing_violation else 'off'}"
    )


def _apply_sim_options(dispatcher: Any, **overrides: Any) -> SimulationOptions:
    """Return updated ``SimulationOptions`` preserving unmodified fields and updating dispatcher."""
    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    new_opts = SimulationOptions(
        default_gate_delay_ps=overrides.get("default_gate_delay_ps", cur.default_gate_delay_ps),
        default_seq_delay_ps=overrides.get("default_seq_delay_ps", cur.default_seq_delay_ps),
        default_clock_period_ns=overrides.get("default_clock_period_ns", cur.default_clock_period_ns),
        max_mismatches=overrides.get("max_mismatches", cur.max_mismatches),
        enable_vcd=overrides.get("enable_vcd", cur.enable_vcd),
        vcd_path=overrides.get("vcd_path", cur.vcd_path),
        plusargs=overrides.get("plusargs", cur.plusargs),
        monitors=overrides.get("monitors", cur.monitors),
        sdf_file=overrides.get("sdf_file", cur.sdf_file),
        sdf_corner=overrides.get("sdf_corner", cur.sdf_corner),
        enable_timing_checks=overrides.get("enable_timing_checks", cur.enable_timing_checks),
        fail_on_timing_violation=overrides.get("fail_on_timing_violation", cur.fail_on_timing_violation),
        vcd_options=overrides.get("vcd_options", cur.vcd_options),
    )
    dispatcher.simulation_options = new_opts
    dispatcher.testbench_simulator = TestbenchSimulator(new_opts)
    return new_opts


def execute_set_vcd_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_vcd_options`` configuring VCD scope, timescale, and windowing."""
    cur: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    cur_v: VcdOptions = cur.vcd_options

    ts_raw = parsed.get("-timescale")
    ts = parse_vcd_timescale_ps(str(ts_raw))[0] if ts_raw is not None else cur_v.timescale
    filt_raw = parsed.get("-signal_filters")
    filters = (
        tuple(tok.strip() for tok in str(filt_raw).replace(",", " ").split() if tok.strip())
        if filt_raw is not None
        else cur_v.signal_filters
    )
    start_raw = parsed.get("-start_time_ps")
    end_raw = parsed.get("-end_time_ps")
    stride_raw = parsed.get("-index_stride")

    new_vcd_opts = VcdOptions(
        timescale=ts,
        include_ports=_parse_bool_arg(parsed.get("-include_ports")) if parsed.get("-include_ports") is not None else cur_v.include_ports,
        include_clocks=_parse_bool_arg(parsed.get("-include_clocks")) if parsed.get("-include_clocks") is not None else cur_v.include_clocks,
        include_scan_chains=_parse_bool_arg(parsed.get("-include_scan_chains")) if parsed.get("-include_scan_chains") is not None else cur_v.include_scan_chains,
        include_internal_nets=_parse_bool_arg(parsed.get("-include_internal_nets")) if parsed.get("-include_internal_nets") is not None else cur_v.include_internal_nets,
        include_tb_strobes=_parse_bool_arg(parsed.get("-include_tb_strobes")) if parsed.get("-include_tb_strobes") is not None else cur_v.include_tb_strobes,
        signal_filters=filters,
        start_time_ps=int(start_raw) if start_raw is not None else cur_v.start_time_ps,
        end_time_ps=int(end_raw) if end_raw is not None else cur_v.end_time_ps,
        index_stride=max(1, int(stride_raw)) if stride_raw is not None else cur_v.index_stride,
        write_sidecar_index=cur_v.write_sidecar_index,
    )

    en_raw = parsed.get("-enable")
    fpath_raw = parsed.get("-file")
    eff_enable = _parse_bool_arg(en_raw) if en_raw is not None else cur.enable_vcd
    eff_path = Path(str(fpath_raw)) if fpath_raw is not None else cur.vcd_path
    _apply_sim_options(dispatcher, enable_vcd=eff_enable, vcd_path=eff_path, vcd_options=new_vcd_opts)

    msg = (
        f"// Note: set_vcd_options: timescale={new_vcd_opts.timescale}, "
        f"scan_chains={'on' if new_vcd_opts.include_scan_chains else 'off'}, "
        f"internal_nets={'on' if new_vcd_opts.include_internal_nets else 'off'}, "
        f"tb_strobes={'on' if new_vcd_opts.include_tb_strobes else 'off'}, "
        f"enable={'on' if eff_enable else 'off'}."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_get_vcd_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_vcd_options`` querying active VCD dump settings."""
    _ = parsed
    opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    v = opts.vcd_options
    return (
        f"enable {'on' if opts.enable_vcd else 'off'} timescale {v.timescale} "
        f"include_ports {'on' if v.include_ports else 'off'} "
        f"include_clocks {'on' if v.include_clocks else 'off'} "
        f"include_scan_chains {'on' if v.include_scan_chains else 'off'} "
        f"include_internal_nets {'on' if v.include_internal_nets else 'off'} "
        f"include_tb_strobes {'on' if v.include_tb_strobes else 'off'} "
        f"index_stride {v.index_stride}"
    )


def execute_write_vcd(dispatcher: Any, parsed: Any) -> str:
    """Execute ``write_vcd`` streaming/exporting an IEEE 1364 ``.vcd`` dump."""
    dispatcher._ensure_flat_model_ready()
    target_raw = parsed.get("file") or parsed.get("-file")
    out_path = (
        Path(str(target_raw))
        if target_raw
        else Path(dispatcher.session.tsdb_dir) / "sim_tb" / f"{dispatcher.session.design.top_module if dispatcher.session.design else 'design'}.vcd"
    )
    cur_opts: SimulationOptions = getattr(dispatcher, "simulation_options", SimulationOptions())
    cur_v = cur_opts.vcd_options
    v_opts = VcdOptions(
        timescale=parse_vcd_timescale_ps(str(parsed.get("-timescale")))[0] if parsed.get("-timescale") is not None else cur_v.timescale,
        include_ports=cur_v.include_ports,
        include_clocks=cur_v.include_clocks,
        include_scan_chains=cur_v.include_scan_chains,
        include_internal_nets=True if parsed.flag("-include_internal") else cur_v.include_internal_nets,
        include_tb_strobes=cur_v.include_tb_strobes,
        signal_filters=(
            tuple(tok.strip() for tok in str(parsed.get("-signals")).replace(",", " ").split() if tok.strip())
            if parsed.get("-signals") is not None
            else cur_v.signal_filters
        ),
        start_time_ps=int(parsed.get("-start_time_ps")) if parsed.get("-start_time_ps") is not None else cur_v.start_time_ps,
        end_time_ps=int(parsed.get("-end_time_ps")) if parsed.get("-end_time_ps") is not None else cur_v.end_time_ps,
        index_stride=cur_v.index_stride,
        write_sidecar_index=True,
    )

    last_tb = getattr(dispatcher, "last_tb_path", None)
    if (last_tb is None or not Path(last_tb).exists()) and dispatcher.session.pattern_set is None:
        raise TessentCommandError(
            "No testbench bundle or patterns available to export VCD. Run create_patterns or write_patterns -verilog first.",
            code="CMD-004",
        )
    if last_tb is None or not Path(last_tb).exists():
        sim_dir = Path(dispatcher.session.tsdb_dir) / "sim_tb"
        sim_dir.mkdir(parents=True, exist_ok=True)
        scan_modes = list(dispatcher.session.scan_modes.values())
        test_proc = dispatcher.procfile.document if hasattr(dispatcher, "procfile") else None
        param_doc = dispatcher.paramfile.document if hasattr(dispatcher, "paramfile") else None
        bundle = write_verilog_testbench(
            dispatcher.session.pattern_set,
            verilog_path=sim_dir / "write_vcd_tb.v",
            options=VerilogTestbenchOptions(serial=False, replace=True),
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            scan_modes=scan_modes,
            test_proc=test_proc,
            param_doc=param_doc,
        )
        last_tb = bundle.verilog_path

    if getattr(dispatcher.session, "flat_model", None) is None and getattr(dispatcher.session, "design", None) is not None:
        dispatcher._ensure_flat_model_ready()

    tied_pis, _, clock_offs, _, _ = dispatcher._collect_atpg_context_maps()
    run_opts = SimulationOptions(
        default_gate_delay_ps=cur_opts.default_gate_delay_ps,
        default_seq_delay_ps=cur_opts.default_seq_delay_ps,
        default_clock_period_ns=cur_opts.default_clock_period_ns,
        max_mismatches=cur_opts.max_mismatches,
        enable_vcd=True,
        vcd_path=out_path,
        plusargs=cur_opts.plusargs,
        monitors=cur_opts.monitors,
        sdf_file=cur_opts.sdf_file,
        sdf_corner=cur_opts.sdf_corner,
        enable_timing_checks=cur_opts.enable_timing_checks,
        fail_on_timing_violation=cur_opts.fail_on_timing_violation,
        vcd_options=v_opts,
    )
    res = TestbenchSimulator(run_opts).run_bundle(
        Path(last_tb),
        design=dispatcher.session.design,
        cell_registry=dispatcher.cell_registry,
        flat_model=dispatcher.session.flat_model,
        clock_off_states=clock_offs,
        tied_pi_values=tied_pis,
        sdf=getattr(dispatcher, "sdf_document", None),
        options=run_opts,
    )
    dispatcher.last_simulation_result = res
    st = res.vcd_stats
    msg = (
        f"// Note: write_vcd wrote '{out_path}' "
        f"({st.variable_count if st else 0} signal(s), "
        f"{st.transition_count if st else 0} transition(s), "
        f"{st.final_time_ps if st else res.elapsed_ps}ps)."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def _get_waveform_state(dispatcher: Any) -> dict[str, Any]:
    state = getattr(dispatcher, "waveform_state", None)
    if not isinstance(state, dict):
        state = {
            "vcd_path": None,
            "index": None,
            "displayed_signals": [],
            "radix_map": {},
            "default_radix": "bin",
            "viewport_start_ps": 0,
            "viewport_end_ps": 10000,
            "cursors": [],
        }
        dispatcher.waveform_state = state
    return state


def _require_loaded_vcd(dispatcher: Any) -> tuple[dict[str, Any], VcdIndexedReader]:
    state = _get_waveform_state(dispatcher)
    vpath = state.get("vcd_path")
    idx: VcdIndex | None = state.get("index")
    if not vpath:
        res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
        if res is not None and res.vcd_path is not None and Path(res.vcd_path).is_file():
            vpath = Path(res.vcd_path)
            idx = build_vcd_index(vpath, use_sidecar=True)
            state["vcd_path"] = vpath
            state["index"] = idx
        else:
            raise TessentCommandError(
                "No VCD file loaded in Wave Generator. Run load_waveform_vcd <file> first.",
                code="CMD-004",
            )
    return state, VcdIndexedReader(vpath, index=idx)


def _split_sig_tokens(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        out: list[str] = []
        for item in val:
            out.extend(str(item).replace(",", " ").split())
        return [x.strip() for x in out if x.strip()]
    return [x.strip() for x in str(val).replace(",", " ").split() if x.strip()]


def execute_load_waveform_vcd(dispatcher: Any, parsed: Any) -> str:
    """Execute ``load_waveform_vcd`` loading and indexing a ``.vcd`` into Wave Generator."""
    raw = parsed.get("file") or parsed.get("-file")
    if not raw:
        res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
        if res is not None and res.vcd_path is not None:
            raw = str(res.vcd_path)
    if not raw:
        raise TessentCommandError("load_waveform_vcd requires a .vcd file path.", code="CMD-002")
    idx = build_vcd_index(Path(str(raw)), use_sidecar=True, write_sidecar=True)
    state = _get_waveform_state(dispatcher)
    state["vcd_path"] = idx.vcd_path
    state["index"] = idx
    state["displayed_signals"] = list(idx.signal_keys()[:32])
    state["viewport_start_ps"] = idx.min_time_ps
    state["viewport_end_ps"] = idx.max_time_ps
    msg = (
        f"// Note: load_waveform_vcd loaded '{idx.vcd_path}' "
        f"({len(idx.variables)} signal(s), span=[{idx.min_time_ps}..{idx.max_time_ps}]ps, "
        f"{len(idx.checkpoints)} checkpoint(s))."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_add_waveform_signals(dispatcher: Any, parsed: Any) -> str:
    """Execute ``add_waveform_signals`` adding matching signals to the active display list."""
    state, reader = _require_loaded_vcd(dispatcher)
    sels = _split_sig_tokens(parsed.get("signals") or parsed.get("-signals"))
    if not sels:
        raise TessentCommandError("add_waveform_signals requires signal names or patterns.", code="CMD-002")
    resolved = reader.resolve_signal_keys(sels)
    cur: list[str] = list(state["displayed_signals"])
    added = 0
    for k in resolved:
        if k not in cur:
            cur.append(k)
            added += 1
    state["displayed_signals"] = cur
    return f"// Note: add_waveform_signals added {added} signal(s) (total displayed={len(cur)})."


def execute_remove_waveform_signals(dispatcher: Any, parsed: Any) -> str:
    """Execute ``remove_waveform_signals`` removing signals from active display list."""
    state, reader = _require_loaded_vcd(dispatcher)
    sels = _split_sig_tokens(parsed.get("signals") or parsed.get("-signals"))
    to_remove = set(reader.resolve_signal_keys(sels))
    before = len(state["displayed_signals"])
    state["displayed_signals"] = [k for k in state["displayed_signals"] if k not in to_remove]
    removed = before - len(state["displayed_signals"])
    return f"// Note: remove_waveform_signals removed {removed} signal(s) (remaining={len(state['displayed_signals'])})."


def execute_set_waveform_radix(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_waveform_radix`` updating radix display format (hex, bin, dec, signed)."""
    state, reader = _require_loaded_vcd(dispatcher)
    radix = str(parsed.get("-radix") or parsed.get("radix") or "hex").strip().lower()
    if radix not in ("hex", "bin", "dec", "signed"):
        raise TessentCommandError(f"Invalid waveform radix '{radix}'. Expected hex, bin, dec, or signed.", code="CMD-003")
    sig_raw = parsed.get("-signal") or parsed.get("signal")
    if sig_raw:
        keys = reader.resolve_signal_keys(_split_sig_tokens(sig_raw))
        for k in keys:
            state["radix_map"][k] = radix
        return f"// Note: set_waveform_radix applied radix={radix} to {len(keys)} signal(s)."
    state["default_radix"] = radix
    return f"// Note: set_waveform_radix set default radix={radix}."


def execute_jump_waveform_time(dispatcher: Any, parsed: Any) -> str:
    """Execute ``jump_waveform_time`` slicing and centering the viewport at a timestamp."""
    import json as _json

    state, reader = _require_loaded_vcd(dispatcher)
    t_raw = parsed.get("time_ps") if parsed.get("time_ps") is not None else parsed.get("-time_ps")
    if t_raw is None:
        raise TessentCommandError("jump_waveform_time requires a target time_ps.", code="CMD-002")
    center_ps = int(t_raw)
    win_raw = parsed.get("-window_ps")
    half_w = max(1, int(win_raw) // 2) if win_raw is not None else 1000
    t0 = max(reader.index.min_time_ps, center_ps - half_w)
    t1 = min(max(reader.index.max_time_ps, center_ps + half_w), center_ps + half_w)
    state["viewport_start_ps"] = t0
    state["viewport_end_ps"] = t1
    sl = reader.slice_window(t0, t1, signals=state["displayed_signals"] or None)
    if parsed.flag("-json"):
        return _json.dumps(sl.to_dict(), sort_keys=True)
    return (
        f"// Note: jump_waveform_time centered at t={center_ps}ps window=[{t0}..{t1}]ps "
        f"({len(sl.transitions)} transition(s) across {len(sl.signals)} signal(s))."
    )


def execute_jump_waveform_mismatch(dispatcher: Any, parsed: Any) -> str:
    """Execute ``jump_waveform_mismatch`` locating and centering on failing pattern strobe."""
    import json as _json

    state, reader = _require_loaded_vcd(dispatcher)
    pat_filter = int(parsed.get("-pattern_id")) if parsed.get("-pattern_id") is not None else None
    win_raw = parsed.get("-window_ps")
    half_w = max(1, int(win_raw) // 2) if win_raw is not None else 1000

    mismatch_time_ps: int | None = None
    # Prefer VCD tb_mismatch pulse, or match requested pattern_id from SimulationResult
    if pat_filter is None:
        hits = reader.find_transitions("tb_strobes.tb_mismatch", value="1")
        if hits:
            mismatch_time_ps = hits[0][0]
    if mismatch_time_ps is None:
        res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
        if res is not None and res.mismatches:
            for mm in res.mismatches:
                if pat_filter is None or mm.pattern_id == pat_filter:
                    mismatch_time_ps = mm.time_ps
                    break
    if mismatch_time_ps is None:
        return "// Note: jump_waveform_mismatch: 0 mismatch events found in loaded VCD/simulation."

    t0 = max(reader.index.min_time_ps, mismatch_time_ps - half_w)
    t1 = mismatch_time_ps + half_w
    state["viewport_start_ps"] = t0
    state["viewport_end_ps"] = t1
    sl = reader.slice_window(t0, t1, signals=state["displayed_signals"] or None)
    if parsed.flag("-json"):
        payload = sl.to_dict()
        payload["mismatch_time_ps"] = mismatch_time_ps
        return _json.dumps(payload, sort_keys=True)
    return (
        f"// Note: jump_waveform_mismatch located failure at t={mismatch_time_ps}ps "
        f"(window=[{t0}..{t1}]ps, {len(sl.transitions)} transition(s))."
    )


def execute_add_waveform_cursor(dispatcher: Any, parsed: Any) -> str:
    """Execute ``add_waveform_cursor`` placing a measurement cursor in Wave Generator."""
    state, _ = _require_loaded_vcd(dispatcher)
    t_raw = parsed.get("time_ps") if parsed.get("time_ps") is not None else parsed.get("-time_ps")
    if t_raw is None:
        raise TessentCommandError("add_waveform_cursor requires time_ps.", code="CMD-002")
    t_ps = int(t_raw)
    name = str(parsed.get("-name") or f"C{len(state['cursors']) + 1}")
    state["cursors"].append({"name": name, "time_ps": t_ps})
    delta_txt = ""
    if len(state["cursors"]) >= 2:
        delta = t_ps - state["cursors"][-2]["time_ps"]
        delta_txt = f" (delta={delta}ps)"
    return f"// Note: add_waveform_cursor '{name}' placed at t={t_ps}ps{delta_txt}."


def execute_clear_waveform_cursors(dispatcher: Any, parsed: Any) -> str:
    """Execute ``clear_waveform_cursors`` removing all active waveform measurement cursors."""
    _ = parsed
    state = _get_waveform_state(dispatcher)
    count = len(state["cursors"])
    state["cursors"].clear()
    return f"// Note: clear_waveform_cursors cleared {count} cursor(s)."


def execute_compare_simulation_waveforms(dispatcher: Any, parsed: Any) -> str:
    """Execute ``compare_simulation_waveforms`` diffing two ``.vcd`` traces."""
    import json as _json

    left = parsed.get("left_vcd") or parsed.get("-left")
    right = parsed.get("right_vcd") or parsed.get("-right")
    if not left or not right:
        raise TessentCommandError("compare_simulation_waveforms requires two .vcd file paths.", code="CMD-002")
    sigs = _split_sig_tokens(parsed.get("-signals"))
    start_raw = parsed.get("-start_time_ps")
    end_raw = parsed.get("-end_time_ps")
    max_d_raw = parsed.get("-max_diffs")
    rep = compare_vcd_files(
        Path(str(left)),
        Path(str(right)),
        signals=sigs or None,
        start_time_ps=int(start_raw) if start_raw is not None else None,
        end_time_ps=int(end_raw) if end_raw is not None else None,
        max_diffs=int(max_d_raw) if max_d_raw is not None else 100,
    )
    if parsed.flag("-json"):
        return _json.dumps(
            {
                "matched": rep.matched,
                "first_mismatch_time_ps": rep.first_mismatch_time_ps,
                "compared_signals": list(rep.compared_signals),
                "differences": [
                    {
                        "time_ps": d.time_ps,
                        "signal": d.signal_key,
                        "left": d.left_value,
                        "right": d.right_value,
                    }
                    for d in rep.differences
                ],
            },
            sort_keys=True,
        )
    summary = rep.format_summary()
    dispatcher.session.transcript.log_note(summary)
    return summary


def _collect_chain_cells_for_diagnosis(dispatcher: Any) -> dict[str, Any]:
    last_tb = getattr(dispatcher, "last_tb_path", None)
    if last_tb is not None and Path(last_tb).exists():
        try:
            bundle = load_testbench_bundle(Path(last_tb))
            if bundle.chain_cells:
                return dict(bundle.chain_cells)
        except Exception:
            pass
    return {}


def _run_diagnosis_analysis(
    dispatcher: Any,
    parsed: Any,
    *,
    failures: Sequence[FailureEntry] | None = None,
) -> DiagnosisReport:
    opts: DiagnosisOptions = getattr(dispatcher, "diagnosis_options", DiagnosisOptions())
    max_depth = parsed.get("-max_cone_depth")
    cyc_tol = parsed.get("-cycle_tolerance")
    max_susp = parsed.get("-max_suspects")
    eff_opts = DiagnosisOptions(
        max_cone_depth=int(max_depth) if max_depth is not None else opts.max_cone_depth,
        cycle_tolerance=int(cyc_tol) if cyc_tol is not None else opts.cycle_tolerance,
        max_suspects=int(max_susp) if max_susp is not None else opts.max_suspects,
        include_vcd_trace=opts.include_vcd_trace,
    )

    res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
    loaded_f: tuple[FailureEntry, ...] | None = getattr(dispatcher, "loaded_failures", None)
    eff_failures = failures if failures is not None else (
        failures_from_simulation_result(res, chain_cells=_collect_chain_cells_for_diagnosis(dispatcher))
        if res is not None and res.mismatches
        else (loaded_f if loaded_f is not None else None)
    )
    if res is None and eff_failures is None:
        raise TessentCommandError(
            "No simulation results or failure log loaded. Run run_testbench_simulations or read_failures first.",
            code="CMD-004",
        )

    vcd_raw = parsed.get("-vcd")
    if not vcd_raw:
        wstate = getattr(dispatcher, "waveform_state", None)
        if isinstance(wstate, dict) and wstate.get("vcd_path"):
            vcd_raw = str(wstate["vcd_path"])
        elif res is not None and res.vcd_path is not None:
            vcd_raw = str(res.vcd_path)

    if getattr(dispatcher.session, "flat_model", None) is None and getattr(dispatcher.session, "design", None) is not None:
        dispatcher._ensure_flat_model_ready()

    tied_pis, _, clock_offs, _, _ = dispatcher._collect_atpg_context_maps()
    analyzer = MismatchAnalyzer(eff_opts)
    report = analyzer.analyze(
        sim_result=res,
        failures=eff_failures,
        flat_model=dispatcher.session.flat_model,
        design=dispatcher.session.design,
        scan_modes=dispatcher.session.scan_modes,
        cell_registry=dispatcher.cell_registry,
        vcd_path=Path(str(vcd_raw)) if vcd_raw else None,
        drc_violations=dispatcher.session.drc_violations,
        clock_off_states=clock_offs,
        tied_pi_values=tied_pis,
        chain_cells=_collect_chain_cells_for_diagnosis(dispatcher),
    )
    dispatcher.last_diagnosis_report = report
    return report


def execute_analyze_simulation_mismatches(dispatcher: Any, parsed: Any) -> str:
    """Execute ``analyze_simulation_mismatches`` tracing failing cycles to root causes."""
    import json as _json

    rep = _run_diagnosis_analysis(dispatcher, parsed)
    if parsed.flag("-json"):
        return _json.dumps(rep.to_dict(), sort_keys=True)
    out = format_diagnosis_report(rep)
    dispatcher.session.transcript.log_note(out)
    return out


def execute_diagnose_failures(dispatcher: Any, parsed: Any) -> str:
    """Execute ``diagnose_failures`` running tester/simulation failure log diagnosis."""
    import json as _json

    fail_raw = parsed.get("-file") or parsed.get("file")
    failures = read_failures_file(Path(str(fail_raw))) if fail_raw else None
    if failures is not None:
        dispatcher.loaded_failures = failures
    rep = _run_diagnosis_analysis(dispatcher, parsed, failures=failures)
    if parsed.flag("-json"):
        return _json.dumps(rep.to_dict(), sort_keys=True)
    out = format_diagnosis_report(rep)
    dispatcher.session.transcript.log_note(out)
    return out


def execute_report_mismatch_sources(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_mismatch_sources`` listing failing cycles, cells, and suspect gate cones."""
    import json as _json

    rep: DiagnosisReport | None = getattr(dispatcher, "last_diagnosis_report", None)
    if rep is None:
        rep = _run_diagnosis_analysis(dispatcher, parsed)
    if parsed.flag("-json"):
        return _json.dumps([m.to_dict() for m in rep.mismatch_sources], sort_keys=True)
    out = format_mismatch_sources(rep)
    dispatcher.session.transcript.log_note(out)
    return out


def execute_write_failures(dispatcher: Any, parsed: Any) -> str:
    """Execute ``write_failures`` exporting observed mismatches to a failure log file."""
    target = parsed.get("file") or parsed.get("-file")
    if not target:
        raise TessentCommandError("write_failures requires a destination file path.", code="CMD-002")
    res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
    loaded_f: tuple[FailureEntry, ...] | None = getattr(dispatcher, "loaded_failures", None)
    if res is not None:
        failures = failures_from_simulation_result(res, chain_cells=_collect_chain_cells_for_diagnosis(dispatcher))
        top_mod = res.top_module
    elif loaded_f is not None:
        failures = loaded_f
        top_mod = dispatcher.session.design.top_module if dispatcher.session.design else "design"
    else:
        raise TessentCommandError(
            "No simulation mismatches or failures loaded to write. Run run_testbench_simulations first.",
            code="CMD-004",
        )
    out_path = write_failures_file(failures, Path(str(target)), top_module=top_mod)
    msg = f"// Note: write_failures exported {len(failures)} failure record(s) to '{out_path}'."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_read_failures(dispatcher: Any, parsed: Any) -> str:
    """Execute ``read_failures`` importing a simulation or tester failure log file."""
    target = parsed.get("file") or parsed.get("-file")
    if not target:
        raise TessentCommandError("read_failures requires a failure log file path.", code="CMD-002")
    failures = read_failures_file(Path(str(target)))
    dispatcher.loaded_failures = failures
    msg = f"// Note: read_failures loaded {len(failures)} failure record(s) from '{target}'."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_write_diagnosis(dispatcher: Any, parsed: Any) -> str:
    """Execute ``write_diagnosis`` persisting the active diagnosis report to disk."""
    target = parsed.get("file") or parsed.get("-file")
    if not target:
        raise TessentCommandError("write_diagnosis requires a destination file path.", code="CMD-002")
    rep: DiagnosisReport | None = getattr(dispatcher, "last_diagnosis_report", None)
    if rep is None:
        rep = _run_diagnosis_analysis(dispatcher, parsed)
    fmt = str(parsed.get("-format") or ("json" if str(target).lower().endswith(".json") else "text"))
    out_path = write_diagnosis_report(rep, Path(str(target)), fmt=fmt)
    msg = f"// Note: write_diagnosis wrote diagnosis report ({len(rep.suspects)} suspect(s), fmt={fmt}) to '{out_path}'."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_display_diagnosis_report(dispatcher: Any, parsed: Any) -> str:
    """Execute ``display_diagnosis_report`` displaying cached or fresh diagnosis results."""
    import json as _json

    rep: DiagnosisReport | None = getattr(dispatcher, "last_diagnosis_report", None)
    if rep is None:
        rep = _run_diagnosis_analysis(dispatcher, parsed)
    if parsed.flag("-json"):
        return _json.dumps(rep.to_dict(), sort_keys=True)
    out = format_diagnosis_report(rep)
    dispatcher.session.transcript.log_note(out)
    return out


def execute_set_diagnosis_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``set_diagnosis_options`` configuring suspect cone depth, tolerance, and VCD trace."""
    cur: DiagnosisOptions = getattr(dispatcher, "diagnosis_options", DiagnosisOptions())
    depth = parsed.get("-max_cone_depth")
    tol = parsed.get("-cycle_tolerance")
    ms = parsed.get("-max_suspects")
    vcd_tr = parsed.get("-include_vcd_trace")
    new_opts = DiagnosisOptions(
        max_cone_depth=max(1, int(depth)) if depth is not None else cur.max_cone_depth,
        cycle_tolerance=max(0, int(tol)) if tol is not None else cur.cycle_tolerance,
        max_suspects=max(1, int(ms)) if ms is not None else cur.max_suspects,
        include_vcd_trace=_parse_bool_arg(vcd_tr) if vcd_tr is not None else cur.include_vcd_trace,
    )
    dispatcher.diagnosis_options = new_opts
    msg = (
        f"// Note: set_diagnosis_options: max_cone_depth={new_opts.max_cone_depth}, "
        f"cycle_tolerance={new_opts.cycle_tolerance}, max_suspects={new_opts.max_suspects}, "
        f"include_vcd_trace={'on' if new_opts.include_vcd_trace else 'off'}."
    )
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_get_diagnosis_options(dispatcher: Any, parsed: Any) -> str:
    """Execute ``get_diagnosis_options`` querying active diagnosis settings."""
    _ = parsed
    opts: DiagnosisOptions = getattr(dispatcher, "diagnosis_options", DiagnosisOptions())
    return (
        f"max_cone_depth {opts.max_cone_depth} cycle_tolerance {opts.cycle_tolerance} "
        f"max_suspects {opts.max_suspects} include_vcd_trace {'on' if opts.include_vcd_trace else 'off'}"
    )


def execute_clear_diagnosis(dispatcher: Any, parsed: Any) -> str:
    """Execute ``clear_diagnosis`` clearing cached diagnosis report & failure logs."""
    _ = parsed
    dispatcher.last_diagnosis_report = None
    dispatcher.loaded_failures = None
    msg = "// Note: clear_diagnosis: cleared cached diagnosis report and loaded failures."
    dispatcher.session.transcript.log_note(msg)
    return msg


def execute_report_timing_violations(dispatcher: Any, parsed: Any) -> str:
    """Execute ``report_timing_violations`` printing $setup/$hold records from last run."""
    _ = parsed
    res: SimulationResult | None = getattr(dispatcher, "last_simulation_result", None)
    if res is None:
        return "// Note: No timing simulation results recorded yet."
    if not res.timing_violations:
        return "// Note: 0 timing violations recorded."
    lines = [f"// Timing Violations ({len(res.timing_violations)}):"]
    lines.extend(tv.format_line() for tv in res.timing_violations)
    return "\n".join(lines)


__all__ = [
    "execute_add_waveform_cursor",
    "execute_add_waveform_signals",
    "execute_analyze_fault",
    "execute_analyze_simulation_mismatches",
    "execute_check_patterns_specification",
    "execute_check_testbench_simulations",
    "execute_clear_diagnosis",
    "execute_clear_waveform_cursors",
    "execute_compare_simulation_waveforms",
    "execute_create_patterns_specification",
    "execute_delete_patterns_specification",
    "execute_delete_sdf",
    "execute_diagnose_failures",
    "execute_display_diagnosis_report",
    "execute_get_diagnosis_options",
    "execute_get_pattern_filtering",
    "execute_get_sdf_options",
    "execute_get_simulation_options",
    "execute_get_vcd_options",
    "execute_jump_waveform_mismatch",
    "execute_jump_waveform_time",
    "execute_load_waveform_vcd",
    "execute_process_patterns_specification",
    "execute_read_failures",
    "execute_read_patterns",
    "execute_read_sdf",
    "execute_remove_waveform_signals",
    "execute_report_mismatch_sources",
    "execute_report_patterns_specification",
    "execute_report_sdf",
    "execute_report_simulation_logs",
    "execute_report_statistics",
    "execute_report_timing_violations",
    "execute_reset_pattern_filtering",
    "execute_run_testbench_simulations",
    "execute_set_diagnosis_options",
    "execute_set_pattern_filtering",
    "execute_set_sdf_options",
    "execute_set_simulation_options",
    "execute_set_vcd_options",
    "execute_set_waveform_radix",
    "execute_simulate_patterns",
    "execute_verify_patterns",
    "execute_write_diagnosis",
    "execute_write_failures",
    "execute_write_patterns",
    "execute_write_vcd",
]
