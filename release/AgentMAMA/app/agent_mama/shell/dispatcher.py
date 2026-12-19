"""Tessent Shell 903-Command Minimum-Typing Dispatcher & Runtime Facade (Stage D, Phase 23).

Layer 3 module: binds ``CommandKnowledgeBase`` (903 commands), ``TessentSession``
context/mode validation, and ``TclInterpreter`` execution with shortest
unambiguous prefix matching, typed switch validation, ``dofile``, ``catch_output``,
``history``, ``help``, and concrete Stage A–C subsystem command handlers.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
from pathlib import Path
from typing import Any, Callable, Sequence

from agent_mama.atpg.atpg_engine import (
    AtpgEngine,
    ChainTestOptions,
    ContentionHandlingOptions,
    RandomPatternOptions,
)
from agent_mama.atpg.bit_parallel_sim import BitParallelFaultSimulator, FaultSimOptions
from agent_mama.atpg.compactor import (
    AtpgFillOptions,
    CompactionOptions,
    MultipleDetectionOptions,
    PatternCompactor,
    apply_atpg_fill,
    order_pattern_set,
)
from agent_mama.atpg.podem import (
    AtpgConstraintSpec,
    PodemGenerator,
    PodemOptions,
)
from agent_mama.atpg.seq_atpg import (
    SequentialAtpgOptions,
    simulate_sequential_patterns,
)
from agent_mama.atpg.transition_atpg import (
    TransitionAtpgOptions,
    simulate_transition_patterns,
)
from agent_mama.atpg.fault_manager import (
    FaultManager,
    FaultSamplingOptions,
    compare_fault_lists,
    format_fault_classes_report,
    format_faults_report,
    read_faults_file,
    write_faults_file,
)
from agent_mama.core.attributes import AttributeRegistry, resolve_object_parent_chain
from agent_mama.core.checkpoint import (
    CheckpointManager,
    read_design_checkpoint,
    read_flat_model,
    write_design_checkpoint,
    write_flat_model,
)
from agent_mama.core.config_engine import ConfigManager, format_config_trees
from agent_mama.core.elaborator import DesignElaborationManager, ElaborationOptions
from agent_mama.core.equivalence import SynthesisManager
from agent_mama.core.liberty_parser import register_liberty_parser
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import DrcViolation, FaultClass, FaultStatistics, ScanChain, ScanMode
from agent_mama.core.patterns_spec import PatternsSpecManager
from agent_mama.core.procfile_engine import ProcfileManager, PulseSpec
from agent_mama.core.scandef_param import ParameterFileManager, ScanDefManager
from agent_mama.core.sdc_upf_parser import SdcManager, UpfManager, check_sdc_consistency
from agent_mama.core.tcelllib_parser import register_tcelllib_parser, write_cell_library
from agent_mama.core.tcd_engine import TcdManager, import_scan_mode_from_tcd, verify_tcd_scan
from agent_mama.core.tsdb import TsdbManager
from agent_mama.core.verilog_cell_parser import register_verilog_cell_parser
from agent_mama.shell.commands_atpg_sim import (
    execute_add_waveform_cursor,
    execute_add_waveform_signals,
    execute_analyze_fault,
    execute_analyze_simulation_mismatches,
    execute_check_patterns_specification,
    execute_check_testbench_simulations,
    execute_clear_diagnosis,
    execute_clear_waveform_cursors,
    execute_compare_simulation_waveforms,
    execute_create_patterns_specification,
    execute_delete_patterns_specification,
    execute_delete_sdf,
    execute_diagnose_failures,
    execute_display_diagnosis_report,
    execute_get_diagnosis_options,
    execute_get_pattern_filtering,
    execute_get_sdf_options,
    execute_get_simulation_options,
    execute_get_vcd_options,
    execute_jump_waveform_mismatch,
    execute_jump_waveform_time,
    execute_load_waveform_vcd,
    execute_process_patterns_specification,
    execute_read_failures,
    execute_read_patterns,
    execute_read_sdf,
    execute_remove_waveform_signals,
    execute_report_mismatch_sources,
    execute_report_patterns_specification,
    execute_report_sdf,
    execute_report_simulation_logs,
    execute_report_statistics,
    execute_report_timing_violations,
    execute_reset_pattern_filtering,
    execute_run_testbench_simulations,
    execute_set_diagnosis_options,
    execute_set_pattern_filtering,
    execute_set_sdf_options,
    execute_set_simulation_options,
    execute_set_vcd_options,
    execute_set_waveform_radix,
    execute_simulate_patterns,
    execute_verify_patterns,
    execute_write_diagnosis,
    execute_write_failures,
    execute_write_patterns,
    execute_write_vcd,
)
from agent_mama.core.verilog_writer import WriteDesignOptions, write_design
from agent_mama.dft.drc_engine import (
    DrcContext,
    DrcEngine,
    DrcRunReport,
    format_drc_violations,
)
from agent_mama.dft.drc_rules_clock import (
    ClockRuleAnalyzer,
    evaluate_c_rules,
    evaluate_dft_cs_rules,
)
from agent_mama.dft.drc_rules_extended import (
    evaluate_a_rules,
    evaluate_assert_rules,
    evaluate_e_rules,
    evaluate_v_rules,
    evaluate_w_rules,
    evaluate_xb_rules,
)
from agent_mama.dft.drc_rules_gp import evaluate_g_rules, evaluate_p_rules
from agent_mama.dft.drc_rules_scan import (
    ScannabilityReport,
    classify_scan_elements,
    evaluate_s_rules,
)
from agent_mama.dft.drc_visualizer_bridge import (
    DrcVisualizationPayload,
    DrcVisualizerBridge,
    GateReportOptions,
    register_plugin_evaluators,
)
from agent_mama.dft.drc_rules_trace import (
    ScanChainTracer,
    ScanSegmentSpec,
    ScanTraceResult,
    evaluate_d_rules,
    evaluate_t_rules,
)
from agent_mama.dft.flattener import DesignFlattener, FlatteningOptions, FlatteningResult
from agent_mama.dft.learning import LearningResult, StaticLearningEngine
from agent_mama.dft.plugins import DftPlugin, DftPluginRegistry, bind_edt_chain_gate_ids
from agent_mama.dft.scan_inserter import (
    LockupOptions,
    MultibitScanOptions,
    ScanChainFamilySpec,
    ScanChainPlanner,
    ScanEnableSpec,
    ScanInserter,
    ScanInsertionOptions,
    ScanInsertionResult,
    ScanPinMapping,
    ScanPlanReport,
    ScanSignalTemplates,
    SiPipeliningOptions,
    format_traced_scan_volume_report,
    generate_atpg_setup,
    render_scan_setup_script,
    simulate_serial_shift,
)
from agent_mama.dft.testability_fixer import (
    BidiTristateAnalyzer,
    ClockGatingAnalyzer,
    LoopAnalysisReport,
    LoopAnalyzer,
    TestabilityFixer,
    TestabilityFixPlan,
    TestabilityFixResult,
)
from agent_mama.errors import (
    AgentMamaError,
    ConstraintError,
    DrcViolationError,
    ShellExitRequest,
    TessentCommandError,
    TessentContextError,
    TessentModeError,
)
from agent_mama.knowledge import CommandSpec, SwitchSpec, compute_min_prefixes
from agent_mama.shell.collections import CollectionManager
from agent_mama.shell.commands_dft_spec import (
    execute_create_dft_specification,
    execute_delete_dft_specification,
    execute_get_dft_specification,
    execute_process_dft_specification,
    execute_read_dft_specification,
    execute_report_dft_specification,
    execute_set_dft_specification_requirements,
    execute_validate_dft_specification,
    execute_write_dft_specification,
    postprocess_edt_atpg_patterns,
    register_builtin_dft_plugins,
    register_plugin_on_dispatcher,
)
from agent_mama.shell.commands_edit import NetlistEditor
from agent_mama.shell.commands_visualizer import VisualizerBridge, register_visualizer_commands
from agent_mama.shell.session import (
    ContextSpec,
    DesignLevelFlag,
    SystemMode,
    TessentSession,
)
from agent_mama.shell.tcl_interpreter import (
    TclInterpreter,
    format_tcl_list,
    parse_tcl_list,
)


@dataclass(frozen=True, slots=True)
class ParsedCommandArgs:
    """Validated command specification with coerced switches and positional arguments."""

    command: CommandSpec
    options: dict[str, Any]
    positionals: tuple[str, ...]
    raw_argv: tuple[str, ...]

    def get(self, switch_name: str, default: Any = None) -> Any:
        return self.options.get(switch_name, default)

    def flag(self, switch_name: str) -> bool:
        return bool(self.options.get(switch_name, False))


def _coerce_bool_token(raw: str, switch_name: str) -> bool:
    low = raw.strip().lower()
    if low in ("on", "true", "yes", "1"):
        return True
    if low in ("off", "false", "no", "0"):
        return False
    raise TessentCommandError(
        f"Invalid boolean value '{raw}' for switch '{switch_name}'; expected on/off/true/false.",
        code="CMD-005",
    )


def coerce_switch_value(sw: SwitchSpec, raw: str) -> Any:
    """Coerce a raw string token according to ``sw.value_type`` and ``sw.enum_values``."""
    vtype = sw.value_type
    if vtype == "flag":
        return True
    if vtype == "bool":
        return _coerce_bool_token(raw, sw.name)
    if vtype == "int":
        try:
            return int(raw, 0)
        except ValueError as exc:
            raise TessentCommandError(
                f"Expected integer for '{sw.name}', got '{raw}'.",
                code="CMD-005",
            ) from exc
    if vtype == "float":
        try:
            return float(raw)
        except ValueError as exc:
            raise TessentCommandError(
                f"Expected float for '{sw.name}', got '{raw}'.",
                code="CMD-005",
            ) from exc
    if vtype == "enum":
        low = raw.strip().lower()
        enum_lows = [ev.lower() for ev in sw.enum_values]
        if low in enum_lows:
            return sw.enum_values[enum_lows.index(low)]
        matches = [ev for ev in sw.enum_values if ev.lower().startswith(low)]
        if len(matches) == 1:
            return matches[0]
        raise TessentCommandError(
            f"Invalid value '{raw}' for '{sw.name}'. Allowed: {', '.join(sw.enum_values)}.",
            code="CMD-005",
        )
    if vtype == "list":
        return parse_tcl_list(raw) if ("{" in raw or " " in raw or "\t" in raw) else [raw]
    return raw


def _make_switches(raw_defs: Sequence[tuple[str, bool, bool, bool, str, tuple[str, ...], str]]) -> tuple[SwitchSpec, ...]:
    named_only = [d[0] for d in raw_defs if not d[1]]
    min_map = compute_min_prefixes(named_only, min_len=2) if named_only else {}
    out: list[SwitchSpec] = []
    for name, pos, req, rep, vtype, enums, desc in raw_defs:
        mp = name if pos else min_map.get(name, name)
        out.append(
            SwitchSpec(
                name=name,
                positional=pos,
                required=req,
                repeatable=rep,
                min_prefix=mp,
                value_type=vtype,
                enum_values=enums,
                description=desc,
            )
        )
    return tuple(out)


def _default_supplemental_switches() -> dict[str, tuple[SwitchSpec, ...]]:
    """Provide typed switch schemas for commands whose KB table uses compact empty switch lists."""
    return {
        "reset_design": _make_switches([("-force", False, False, False, "flag", (), "Force reset despite unsaved changes.")]),
        "delete_design": _make_switches([("-force", False, False, False, "flag", (), "Force delete despite unsaved changes.")]),
        "set_system_mode": _make_switches(
            [
                ("mode", True, True, False, "enum", ("setup", "analysis", "insertion"), "Target system mode."),
                ("-force", False, False, False, "flag", (), "Force mode transition bypassing guardrails."),
                ("-ignore_errors", False, False, False, "flag", (), "Allow ANALYSIS transition despite DRC errors."),
            ]
        ),
        "set_drc_handling": _make_switches(
            [
                ("rule_id", True, True, False, "string", (), "Target DRC rule ID."),
                ("handling", True, False, False, "enum", ("Error", "Warning", "Note", "Ignore"), "New severity handling."),
                ("-atpg_analysis", False, False, False, "bool", (), "Enable or disable ATPG-backed justification for this rule."),
            ]
        ),
        "report_drc_rules": _make_switches(
            [
                ("rule_id", True, False, False, "string", (), "Optional rule ID."),
                ("-family", False, False, False, "string", (), "Filter by DRC family."),
                ("-handling", False, False, False, "string", (), "Filter by handling severity."),
                ("-context", False, False, False, "string", (), "Filter by context ('current' or specific)."),
            ]
        ),
        "write_cell_library": _make_switches(
            [
                ("output_file", True, True, False, "file", (), "Destination .tcelllib output path."),
                ("-library", False, False, False, "string", (), "Specific library to export."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing output file."),
            ]
        ),
        "report_cell_models": _make_switches(
            [
                ("-role", False, False, False, "string", (), "Filter by cell role."),
                ("-library", False, False, False, "string", (), "Filter by library name."),
            ]
        ),
        "set_current_design": _make_switches(
            [
                ("module_name", True, True, False, "string", (), "Top-level design module name."),
                ("-parameters", False, False, False, "list", (), "Optional top parameter overrides {P V ...}."),
            ]
        ),
        "set_design_include_directories": _make_switches(
            [
                ("directories", True, True, True, "dir", (), "Verilog include directory paths."),
                ("-append", False, False, False, "flag", (), "Append rather than replace existing directories."),
            ]
        ),
        "set_design_macros": _make_switches(
            [
                ("macros", True, True, True, "string", (), "Macro definitions NAME or NAME=VALUE."),
                ("-replace", False, False, False, "flag", (), "Replace previously defined macros."),
            ]
        ),
        "set_logical_design_libraries": _make_switches(
            [("libraries", True, True, True, "string", (), "Ordered logical library names.")]
        ),
        "add_black_boxes": _make_switches(
            [("modules", True, True, True, "string", (), "Module names to black-box.")]
        ),
        "delete_black_boxes": _make_switches(
            [("modules", True, False, True, "string", (), "Module names to un-blackbox (all if omitted).")]
        ),
        "report_modules": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional wildcard module name filter.")]
        ),
        "catch_output": _make_switches(
            [("script", True, True, False, "string", (), "Tcl/Tessent script block to execute with captured output.")]
        ),
        "run_synthesis": _make_switches(
            [("-output_directory", False, False, False, "dir", (), "Synthesis output directory path.")]
        ),
        # Stage D Phase 24 Collection & Introspection Commands
        **{
            cmd: _make_switches(
                [
                    ("patterns", True, False, True, "string", (), "Optional name or wildcard pattern list."),
                    ("-filter", False, False, False, "string", (), "Boolean attribute filter equation."),
                    ("-hierarchical", False, False, False, "flag", (), "Traverse sub-modules recursively."),
                    ("-of_objects", False, False, False, "string", (), "Query objects related to another collection."),
                    ("-regexp", False, False, False, "flag", (), "Use regular expression pattern matching."),
                    ("-nocase", False, False, False, "flag", (), "Case-insensitive matching."),
                    ("-quiet", False, False, False, "flag", (), "Suppress warning messages on empty result."),
                ]
            )
            for cmd in (
                "get_modules",
                "get_instances",
                "get_pins",
                "get_ports",
                "get_nets",
                "get_gate_pins",
                "get_clocks",
                "get_scan_elements",
                "get_faults",
            )
        },
        "get_cells": _make_switches(
            [
                ("patterns", True, False, True, "string", (), "Optional instance or library cell pattern."),
                ("-filter", False, False, False, "string", (), "Boolean attribute filter equation."),
                ("-hierarchical", False, False, False, "flag", (), "Traverse sub-modules recursively."),
                ("-of_objects", False, False, False, "string", (), "Query cells/instances related to objects."),
                ("-library", False, False, False, "string", (), "Query library cells within named library."),
                ("-regexp", False, False, False, "flag", (), "Use regular expression matching."),
                ("-nocase", False, False, False, "flag", (), "Case-insensitive matching."),
                ("-quiet", False, False, False, "flag", (), "Suppress warning messages."),
            ]
        ),
        "get_fanins": _make_switches(
            [
                ("targets", True, False, True, "string", (), "Target pin, port, net, or collection handle."),
                ("-to", False, False, False, "string", (), "Sink pins/nets/collection for fanin trace."),
                ("-filter", False, False, False, "string", (), "Boolean attribute filter equation."),
                ("-levels", False, False, False, "int", (), "Maximum fanin traversal depth."),
                ("-only_cells", False, False, False, "flag", (), "Return driving instances instead of pins."),
                ("-stop_at_sequential", False, False, False, "flag", (), "Stop cone trace at flip-flops/latches."),
                ("-flat", False, False, False, "flag", (), "Flatten hierarchical net traversal."),
                ("-regexp", False, False, False, "flag", (), "Use regular expression matching."),
                ("-nocase", False, False, False, "flag", (), "Case-insensitive matching."),
                ("-quiet", False, False, False, "flag", (), "Suppress warning messages."),
            ]
        ),
        "get_fanouts": _make_switches(
            [
                ("targets", True, False, True, "string", (), "Source pin, port, net, or collection handle."),
                ("-from", False, False, False, "string", (), "Driver pins/nets/collection for fanout trace."),
                ("-filter", False, False, False, "string", (), "Boolean attribute filter equation."),
                ("-levels", False, False, False, "int", (), "Maximum fanout traversal depth."),
                ("-only_cells", False, False, False, "flag", (), "Return load instances instead of pins."),
                ("-stop_at_sequential", False, False, False, "flag", (), "Stop cone trace at flip-flops/latches."),
                ("-flat", False, False, False, "flag", (), "Flatten hierarchical net traversal."),
                ("-regexp", False, False, False, "flag", (), "Use regular expression matching."),
                ("-nocase", False, False, False, "flag", (), "Case-insensitive matching."),
                ("-quiet", False, False, False, "flag", (), "Suppress warning messages."),
            ]
        ),
        "filter_collection": _make_switches(
            [
                ("collection", True, True, False, "string", (), "Source collection handle."),
                ("expression", True, True, False, "string", (), "Boolean filter expression."),
                ("-regexp", False, False, False, "flag", (), "Use regular expression matching."),
                ("-nocase", False, False, False, "flag", (), "Case-insensitive matching."),
            ]
        ),
        "foreach_in_collection": _make_switches(
            [
                ("var_name", True, True, False, "string", (), "Loop iteration variable name."),
                ("collection", True, True, False, "string", (), "Collection handle to iterate."),
                ("body", True, True, False, "string", (), "Tcl loop body script."),
            ]
        ),
        "add_to_collection": _make_switches(
            [
                ("collection1", True, True, False, "string", (), "Base collection handle."),
                ("collection2", True, True, False, "string", (), "Collection handle to append."),
                ("-unique", False, False, False, "flag", (), "Deduplicate identical design objects."),
            ]
        ),
        "remove_from_collection": _make_switches(
            [
                ("collection1", True, True, False, "string", (), "Base collection handle."),
                ("collection2", True, True, False, "string", (), "Collection handle to subtract or intersect."),
                ("-intersect", False, False, False, "flag", (), "Keep only objects present in both."),
            ]
        ),
        "sort_collection": _make_switches(
            [
                ("collection", True, True, False, "string", (), "Collection handle to sort."),
                ("criteria", True, True, True, "string", (), "Attribute name(s) used as sort keys."),
                ("-descending", False, False, False, "flag", (), "Sort in descending order."),
            ]
        ),
        **{
            cmd: _make_switches(
                [("collection", True, True, False, "string", (), "Collection handle.")]
            )
            for cmd in (
                "sizeof_collection",
                "copy_collection",
                "get_name_list",
                "get_single_name",
                "is_collection",
                "collection_to_list",
                "unique_collection",
                "report_collection",
            )
        },
        "index_collection": _make_switches(
            [
                ("collection", True, True, False, "string", (), "Collection handle."),
                ("index", True, True, False, "int", (), "Zero-based (or negative) element index."),
            ]
        ),
        "range_collection": _make_switches(
            [
                ("collection", True, True, False, "string", (), "Collection handle."),
                ("start", True, False, False, "int", (), "Inclusive start index."),
                ("end", True, False, False, "int", (), "Inclusive end index."),
                ("-start", False, False, False, "int", (), "Inclusive start index."),
                ("-end", False, False, False, "int", (), "Inclusive end index."),
            ]
        ),
        "compare_collections": _make_switches(
            [
                ("collection1", True, True, False, "string", (), "First collection handle."),
                ("collection2", True, True, False, "string", (), "Second collection handle."),
                ("-order_dependent", False, False, False, "flag", (), "Compare element ordering strictly."),
            ]
        ),
        "intersect_collections": _make_switches(
            [
                ("collection1", True, True, False, "string", (), "First collection handle."),
                ("collection2", True, True, False, "string", (), "Second collection handle."),
            ]
        ),
        "subtract_collections": _make_switches(
            [
                ("collection1", True, True, False, "string", (), "Base collection handle."),
                ("collection2", True, True, False, "string", (), "Collection handle to subtract."),
            ]
        ),
        "union_collections": _make_switches(
            [("collections", True, True, True, "string", (), "Collection handles to union.")]
        ),
        # Stage D Phase 25 Dynamic Attribute System
        "register_attribute": _make_switches(
            [
                ("name", True, True, False, "string", (), "Attribute name."),
                ("-object_types", False, False, False, "list", (), "Allowed object types."),
                ("-value_type", False, False, False, "enum", ("string", "bool", "int", "float", "list", "enum", "any"), "Attribute value type."),
                ("-default", False, False, False, "string", (), "Default attribute value."),
                ("-enum_values", False, False, False, "list", (), "Allowed enum values."),
                ("-inherit", False, False, False, "enum", ("on", "off", "true", "false"), "Enable Ch. 9 inheritance."),
                ("-description", False, False, False, "string", (), "Attribute description."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing definition."),
            ]
        ),
        "get_registered_attributes": _make_switches(
            [
                ("pattern", True, False, False, "string", (), "Optional wildcard pattern."),
                ("-object_type", False, False, False, "string", (), "Filter by object type."),
            ]
        ),
        "set_attribute_value": _make_switches(
            [
                ("objects", True, True, False, "string", (), "Target object(s) or collection handle."),
                ("-name", False, True, False, "string", (), "Attribute name."),
                ("-value", False, True, False, "string", (), "Attribute value."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("objects", True, True, False, "string", (), "Target object name(s) or collection."),
                    ("-name", False, True, False, "string", (), "Attribute name."),
                    ("-value", False, True, False, "string", (), "Attribute value."),
                ]
            )
            for cmd in (
                "set_module_attribute",
                "set_instance_attribute",
                "set_pin_attribute",
                "set_port_attribute",
                "set_net_attribute",
            )
        },
        "get_attribute_value_list": _make_switches(
            [
                ("objects", True, True, False, "string", (), "Target object(s) or collection handle."),
                ("-name", False, True, False, "string", (), "Attribute name."),
                ("-no_inherit", False, False, False, "flag", (), "Disable Ch. 9 inheritance lookup."),
            ]
        ),
        "get_single_attribute_value": _make_switches(
            [
                ("objects", True, True, False, "string", (), "Target object(s) or collection handle."),
                ("-name", False, True, False, "string", (), "Attribute name."),
                ("-no_inherit", False, False, False, "flag", (), "Disable Ch. 9 inheritance lookup."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("objects", True, True, False, "string", (), "Target object name or collection."),
                    ("-name", False, True, False, "string", (), "Attribute name."),
                    ("-no_inherit", False, False, False, "flag", (), "Disable inheritance."),
                ]
            )
            for cmd in (
                "get_module_attribute",
                "get_instance_attribute",
                "get_pin_attribute",
                "get_port_attribute",
                "get_net_attribute",
            )
        },
        "reset_attribute_value": _make_switches(
            [
                ("objects", True, True, False, "string", (), "Target object(s) or collection handle."),
                ("-name", False, True, False, "string", (), "Attribute name."),
            ]
        ),
        "delete_attribute": _make_switches(
            [
                ("attr_name", True, True, False, "string", (), "Attribute name to delete."),
                ("-objects", False, False, False, "string", (), "Optional target object scope."),
            ]
        ),
        "copy_attributes": _make_switches(
            [
                ("src", True, True, False, "string", (), "Source object or collection."),
                ("dst", True, True, False, "string", (), "Destination object or collection."),
                ("-names", False, False, False, "list", (), "Optional subset of attribute names."),
            ]
        ),
        "check_attribute_value": _make_switches(
            [
                ("attr_name", True, True, False, "string", (), "Attribute name."),
                ("value", True, True, False, "string", (), "Candidate value to validate."),
                ("-object_type", False, False, False, "string", (), "Optional object type context."),
            ]
        ),
        "set_attribute_inheritance": _make_switches(
            [
                ("-attribute", False, False, False, "string", (), "Attribute name or '*'."),
                ("-enabled", False, False, False, "enum", ("on", "off", "true", "false"), "Enable/disable inheritance."),
                ("-override_policy", False, False, False, "enum", ("local_wins", "inherited", "append"), "Precedence policy."),
            ]
        ),
        "get_attribute_inheritance": _make_switches(
            [("attr_name", True, False, False, "string", (), "Attribute name or '*'.")]
        ),
        "report_attributes": _make_switches(
            [
                ("pattern", True, False, False, "string", (), "Optional attribute wildcard pattern."),
                ("-object_type", False, False, False, "string", (), "Optional object type filter."),
            ]
        ),
        "get_attributed_objects": _make_switches(
            [
                ("-name", False, False, False, "string", (), "Attribute name filter."),
                ("-object_type", False, False, False, "string", (), "Object type filter."),
            ]
        ),
        "write_attributes": _make_switches(
            [("output_file", True, True, False, "file", (), "Destination attributes JSON path.")]
        ),
        "read_attributes": _make_switches(
            [("input_file", True, True, False, "file", (), "Source attributes JSON path.")]
        ),
        **{
            cmd: _make_switches(
                [("objects", True, True, True, "string", (), "Target instances, modules, or collections.")]
            )
            for cmd in ("set_dont_touch", "reset_dont_touch", "get_dont_touch")
        },
        # Stage D Phase 25 INSERTION Netlist Editing Commands
        "create_module": _make_switches(
            [
                ("module_name", True, True, False, "string", (), "Module name."),
                ("-blackbox", False, False, False, "flag", (), "Mark created module as blackbox."),
                ("-replace", False, False, False, "flag", (), "Replace existing module."),
            ]
        ),
        "delete_module": _make_switches(
            [
                ("module_name", True, True, False, "string", (), "Module name."),
                ("-force", False, False, False, "flag", (), "Allow deleting current top module."),
            ]
        ),
        "create_port": _make_switches(
            [
                ("port_names", True, True, True, "string", (), "Port name(s)."),
                ("-direction", False, False, False, "enum", ("input", "output", "inout"), "Port direction."),
                ("-msb", False, False, False, "int", (), "Bus MSB index."),
                ("-lsb", False, False, False, "int", (), "Bus LSB index."),
                ("-signed", False, False, False, "flag", (), "Signed port flag."),
                ("-module", False, False, False, "string", (), "Owning module name."),
            ]
        ),
        "delete_port": _make_switches(
            [
                ("ports", True, True, True, "string", (), "Port name(s) or collection."),
                ("-module", False, False, False, "string", (), "Owning module name."),
            ]
        ),
        "create_net": _make_switches(
            [
                ("net_names", True, True, True, "string", (), "Net name(s)."),
                ("-msb", False, False, False, "int", (), "Bus MSB index."),
                ("-lsb", False, False, False, "int", (), "Bus LSB index."),
                ("-module", False, False, False, "string", (), "Owning module name."),
            ]
        ),
        "delete_net": _make_switches(
            [
                ("nets", True, True, True, "string", (), "Net name(s) or collection."),
                ("-module", False, False, False, "string", (), "Owning module name."),
            ]
        ),
        "create_pin": _make_switches(
            [
                ("pin_paths", True, True, True, "string", (), "Pin path(s) <inst>/<pin>."),
                ("-direction", False, False, False, "enum", ("input", "output", "inout"), "Pin direction."),
                ("-msb", False, False, False, "int", (), "Bus MSB index."),
                ("-lsb", False, False, False, "int", (), "Bus LSB index."),
            ]
        ),
        "delete_pin": _make_switches(
            [("pin_paths", True, True, True, "string", (), "Pin path(s) or collection.")]
        ),
        "create_instance": _make_switches(
            [
                ("instance_name", True, True, False, "string", (), "Instance path/name."),
                ("-module", False, True, False, "string", (), "Cell or sub-module name."),
                ("-parameters", False, False, False, "list", (), "Optional parameter overrides."),
                ("-dont_touch", False, False, False, "flag", (), "Set dont_touch flag."),
            ]
        ),
        "delete_instance": _make_switches(
            [
                ("instances", True, True, True, "string", (), "Instance name(s) or collection."),
                ("-module", False, False, False, "string", (), "Owning module name."),
            ]
        ),
        "create_connections": _make_switches(
            [
                ("endpoints", True, False, True, "string", (), "Pin and net endpoints."),
                ("-from", False, False, False, "string", (), "Source pin or net."),
                ("-to", False, False, False, "string", (), "Target pin or net."),
            ]
        ),
        "disconnect_pin": _make_switches(
            [("pins", True, True, True, "string", (), "Pin path(s) or collection.")]
        ),
        "delete_connections": _make_switches(
            [("refs", True, True, True, "string", (), "Pin or net references to disconnect.")]
        ),
        "move_connections": _make_switches(
            [
                ("-from", False, True, False, "string", (), "Source net or pin."),
                ("-to", False, True, False, "string", (), "Destination net or pin."),
            ]
        ),
        "intercept_connection": _make_switches(
            [
                ("target_pin", True, True, False, "string", (), "Pin whose connection is intercepted."),
                ("-cell", False, True, False, "string", (), "Cell or module name to insert."),
                ("-instance", False, False, False, "string", (), "New instance name."),
                ("-input_pin", False, False, False, "string", (), "Inserted cell input pin."),
                ("-output_pin", False, False, False, "string", (), "Inserted cell output pin."),
                ("-net", False, False, False, "string", (), "Intermediate net name."),
            ]
        ),
        "insert_buffer": _make_switches(
            [
                ("pins", True, True, True, "string", (), "Target pin path(s) or collection."),
                ("-cell", False, False, False, "string", (), "Buffer cell name."),
                ("-instance_prefix", False, False, False, "string", (), "Inserted buffer instance prefix."),
                ("-net_prefix", False, False, False, "string", (), "Intermediate net prefix."),
            ]
        ),
        "replace_instances": _make_switches(
            [
                ("instances", True, True, False, "string", (), "Target instance(s) or collection."),
                ("-new_cell", False, True, False, "string", (), "Replacement library cell or module."),
                ("-pin_map", False, False, False, "list", (), "Optional old/new pin pairs {CK CLK}."),
                ("-no_preserve", False, False, False, "flag", (), "Do not carry over existing pin connections."),
            ]
        ),
        "uniquify_instances": _make_switches(
            [
                ("targets", True, False, True, "string", (), "Optional target instances or modules."),
                ("-prefix", False, False, False, "string", (), "Prefix for cloned module names."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("old_name", True, True, False, "string", (), "Existing object name/path."),
                    ("new_name", True, True, False, "string", (), "New object name."),
                ]
            )
            for cmd in (
                "rename_module",
                "rename_instance",
                "rename_net",
                "rename_pin",
                "rename_port",
            )
        },
        "rename": _make_switches(
            [
                ("old_name", True, True, False, "string", (), "Existing object name/path."),
                ("new_name", True, True, False, "string", (), "New object name."),
                ("-type", False, False, False, "enum", ("instance", "module", "net", "pin", "port"), "Object kind."),
            ]
        ),
        "connect_hierarchy_pins": _make_switches(
            [
                ("inst_pin", True, True, False, "string", (), "Target hierarchical pin."),
                ("net_name", True, True, False, "string", (), "Net name to connect."),
            ]
        ),
        # Stage D Phase 26 Verilog Netlist Decompiler
        "write_design": _make_switches(
            [
                ("-output_file", False, False, False, "file", (), "Destination single Verilog file path."),
                ("-output_directory", False, False, False, "dir", (), "Destination directory for per-module Verilog files."),
                ("-original_location", False, False, False, "flag", (), "Write modules back to original source locations."),
                ("-interface", False, False, False, "flag", (), "Write empty interface stubs only."),
                ("-created", False, False, False, "flag", (), "Write only newly created modules."),
                ("-modified", False, False, False, "flag", (), "Write only modified modules."),
                ("-modules", False, False, False, "list", (), "Specific module name(s)/pattern(s) to write."),
                ("-hierarchical", False, False, False, "flag", (), "Include transitive child modules of -modules."),
                ("-exclude_modules", False, False, False, "list", (), "Module name(s)/pattern(s) to exclude."),
                ("-graybox", False, False, False, "flag", (), "Write boundary/sequential graybox abstraction."),
                ("-tsdb", False, False, False, "flag", (), "Write into TSDB dft_inserted_designs directory."),
                ("-banner", False, False, False, "string", (), "Custom header banner comment text."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing output file(s)."),
            ]
        ),
        "set_context": _make_switches(
            [
                ("context", True, True, False, "enum", ("dft", "patterns"), "Primary tool context."),
                ("-scan", False, False, False, "flag", (), "Select scan insertion or scan ATPG sub-context."),
                ("-edt", False, False, False, "flag", (), "Select EDT scan compression sub-context."),
                ("-test_points", False, False, False, "flag", (), "Select test point / LBIST analysis sub-context."),
                ("-ijtag", False, False, False, "flag", (), "Select IEEE 1687 IJTAG network sub-context."),
                ("-boundary_scan", False, False, False, "flag", (), "Select IEEE 1149.1/1149.6 boundary scan sub-context."),
                ("-bscan", False, False, False, "flag", (), "Alias for -boundary_scan sub-context."),
                ("-memory_bist", False, False, False, "flag", (), "Select MemoryBIST sub-context."),
                ("-logic_bist", False, False, False, "flag", (), "Select LogicBIST sub-context."),
                ("-scan_retargeting", False, False, False, "flag", (), "Select core-to-top scan pattern retargeting."),
                ("-scan_diagnosis", False, False, False, "flag", (), "Select scan failure diagnosis sub-context."),
                ("-rtl", False, False, False, "flag", (), "Allow behavioral RTL elaboration and synthesis."),
                ("-no_rtl", False, False, False, "flag", (), "Restrict design loading to gate-level netlists."),
                ("-force", False, False, False, "flag", (), "Force context switch when unsaved modules/patterns exist."),
            ]
        ),
        # Stage D Phase 27 TSDB Engine Commands
        "set_tsdb_output_directory": _make_switches(
            [("directory", True, True, False, "dir", (), "Destination TSDB root directory path.")]
        ),
        "set_tsdb_search_directories": _make_switches(
            [
                ("directories", True, True, True, "dir", (), "TSDB search directory paths."),
                ("-append", False, False, False, "flag", (), "Append rather than replace."),
            ]
        ),
        "open_tsdb": _make_switches(
            [
                ("directory", True, False, False, "dir", (), "TSDB directory to open (default: output dir)."),
                ("-read_only", False, False, False, "flag", (), "Open TSDB in read-only mode."),
            ]
        ),
        "close_tsdb": _make_switches(
            [("directory", True, False, False, "dir", (), "Optional specific TSDB directory to close.")]
        ),
        **{
            cmd: _make_switches(
                [
                    ("-design_name", False, False, False, "string", (), "Filter by design name."),
                    ("-design_id", False, False, False, "string", (), "Filter by design_id."),
                    ("-type", False, False, False, "string", (), "Container kind filter."),
                ]
            )
            for cmd in (
                "get_tsdb_info",
                "get_tsdb_list",
                "get_tsdb_design_info",
                "get_tsdb_instrument_info",
                "get_tsdb_pattern_info",
                "get_tsdb_logic_test_core_info",
            )
        },
        "read_design": _make_switches(
            [
                ("design_name", True, True, False, "string", (), "Top-level design name stored in TSDB."),
                ("-design_id", False, False, False, "string", (), "Specific TSDB design_id to read."),
                ("-no_rtl", False, False, False, "flag", (), "Read gate-level representation only."),
                ("-atpg_mode", False, False, False, "string", (), "Optional ATPG mode flat/fault DB to restore."),
            ]
        ),
        "write_tsdb_data": _make_switches(
            [
                ("-design_id", False, False, False, "string", (), "Identifier tag for TSDB container."),
                ("-pattern_id", False, False, False, "string", (), "Pattern set identifier."),
                ("-atpg_mode", False, False, False, "string", (), "ATPG logic test core mode name."),
                ("-replace", False, False, False, "flag", (), "Replace existing TSDB container cleanly."),
                ("-interface_format", False, False, False, "enum", ("v", "sv"), "Interface stub format."),
            ]
        ),
        "clean_tsdb": _make_switches(
            [
                ("-design_name", False, False, False, "string", (), "Optional design filter."),
                ("-design_id", False, False, False, "string", (), "Optional design_id filter."),
                ("-temp_only", False, False, False, "flag", (), "Remove stale temporary files only."),
            ]
        ),
        "delete_tsdb_data": _make_switches(
            [
                ("-design_name", False, False, False, "string", (), "Optional design filter."),
                ("-design_id", False, False, False, "string", (), "Optional design_id filter."),
                ("-type", False, False, False, "string", (), "Container kind filter."),
            ]
        ),
        "copy_tsdb_design": _make_switches(
            [
                ("design_name", True, True, False, "string", (), "Design name."),
                ("-source_id", False, True, False, "string", (), "Source design_id."),
                ("-target_id", False, True, False, "string", (), "Target design_id."),
                ("-replace", False, False, False, "flag", (), "Overwrite target container if present."),
            ]
        ),
        "set_tsdb_cleanup_options": _make_switches(
            [
                ("-stale_cleanup", False, False, False, "bool", (), "Clean stale container files on replace."),
                ("-conflict_policy", False, False, False, "enum", ("error", "replace"), "Duplicate container conflict handling."),
            ]
        ),
        "verify_tsdb": _make_switches(
            [("directory", True, False, False, "dir", (), "TSDB directory to verify.")]
        ),
        "report_tsdb": _make_switches(
            [("-design_name", False, False, False, "string", (), "Optional design name filter.")]
        ),
        # Stage D Phase 28 Checkpointing & Batch Exit Commands
        "write_flat_model": _make_switches(
            [
                ("filename", True, True, False, "file", (), "Destination .flat checkpoint path."),
                ("-no_compress", False, False, False, "flag", (), "Write uncompressed JSON envelope."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing flat model file."),
            ]
        ),
        "read_flat_model": _make_switches(
            [
                ("filename", True, True, False, "file", (), "Source .flat checkpoint path."),
                ("-no_verify", False, False, False, "flag", (), "Skip SHA-256 verification."),
            ]
        ),
        "set_checkpointing_options": _make_switches(
            [
                ("-enabled", False, False, False, "bool", (), "Enable/disable checkpointing."),
                ("-compress", False, False, False, "bool", (), "Enable gzip compression."),
                ("-verify_checksum", False, False, False, "bool", (), "Verify SHA-256 on restore."),
                ("-auto_checkpoint_dir", False, False, False, "dir", (), "Auto-checkpoint directory."),
                ("-checkpoint_on_mode_change", False, False, False, "bool", (), "Checkpoint on mode switch."),
            ]
        ),
        "write_design_checkpoint": _make_switches(
            [
                ("filename", True, True, False, "file", (), "Destination .ckpt file path."),
                ("-no_compress", False, False, False, "flag", (), "Write uncompressed checkpoint."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing checkpoint file."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("filename", True, True, False, "file", (), "Source .ckpt file path."),
                    ("-no_verify", False, False, False, "flag", (), "Skip SHA-256 verification."),
                ]
            )
            for cmd in ("read_design_checkpoint", "restore_design")
        },
        "exit": _make_switches(
            [
                ("code", True, False, False, "int", (), "Optional shell exit status code."),
                ("-force", False, False, False, "flag", (), "Exit immediately bypassing unsaved checks."),
            ]
        ),
        # Stage E Phase 29 Configuration Data Parser/Writer Engine
        "read_config_data": _make_switches(
            [
                ("source", True, True, False, "string", (), "Configuration file path or inline block."),
                ("-inline", False, False, False, "flag", (), "Treat positional source as inline config text."),
                ("-replace", False, False, False, "flag", (), "Replace rather than merge existing config trees."),
                ("-validate", False, False, False, "flag", (), "Validate parsed trees against metadata schemas."),
                ("-strict", False, False, False, "flag", (), "Reject unknown wrappers/properties on validate."),
            ]
        ),
        "write_config_data": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination config file path."),
                ("-pattern", False, False, False, "string", (), "Optional root wrapper pattern."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing file."),
                ("-include_defaults", False, False, False, "flag", (), "Include DefaultsSpecification blocks."),
            ]
        ),
        "report_config_data": _make_switches(
            [
                ("pattern", True, False, False, "string", (), "Optional config element path/pattern."),
                ("-levels", False, False, False, "int", (), "Maximum hierarchy print depth."),
            ]
        ),
        "display_specification": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional specification path/pattern.")]
        ),
        "report_config_syntax": _make_switches(
            [("wrapper", True, False, False, "string", (), "Optional wrapper type name.")]
        ),
        **{
            cmd: _make_switches(
                [
                    ("pattern", True, False, False, "string", (), "Optional config path filter."),
                    ("-strict", False, False, False, "flag", (), "Fail on unknown wrapper names."),
                ]
            )
            for cmd in ("check_config_data", "validate_config_data")
        },
        **{
            cmd: _make_switches(
                [
                    ("pattern", True, False, False, "string", (), "Element wildcard path pattern."),
                    ("-in_wrapper", False, False, False, "string", (), "Restrict search beneath base wrapper."),
                    ("-wrapper_type", False, False, False, "string", (), "Filter by wrapper type."),
                ]
            )
            for cmd in ("get_config_elements", "get_config_element_names")
        },
        "get_config_value": _make_switches(
            [
                ("element", True, True, False, "string", (), "Config element path (or path/property)."),
                ("property", True, False, False, "string", (), "Optional property name."),
                ("-name", False, False, False, "string", (), "Property name."),
            ]
        ),
        "set_config_value": _make_switches(
            [
                ("element", True, True, False, "string", (), "Config element path (or path/property)."),
                ("value", True, False, False, "string", (), "Positional value if -value omitted."),
                ("-name", False, False, False, "string", (), "Property name."),
                ("-value", False, False, False, "string", (), "New property value."),
            ]
        ),
        "add_config_element": _make_switches(
            [
                ("element", True, True, False, "string", (), "Wrapper(id) or sub-path to add."),
                ("-in_wrapper", False, False, False, "string", (), "Parent wrapper path."),
                ("-values", False, False, False, "list", (), "Optional initial {prop val ...} pairs."),
            ]
        ),
        "delete_config_element": _make_switches(
            [("element", True, True, False, "string", (), "Config element path to delete.")]
        ),
        "move_config_element": _make_switches(
            [
                ("source", True, True, False, "string", (), "Source config element path."),
                ("-to", False, True, False, "string", (), "Destination parent config element path."),
                ("-new_id", False, False, False, "string", (), "Optional new wrapper ID."),
            ]
        ),
        "copy_config_element": _make_switches(
            [
                ("source", True, True, False, "string", (), "Source config element path."),
                ("-to", False, False, False, "string", (), "Optional destination parent path."),
                ("-new_id", False, False, False, "string", (), "Optional new wrapper ID."),
            ]
        ),
        "read_defaults_specification": _make_switches(
            [
                ("source", True, True, False, "string", (), "DefaultsSpecification file path or text."),
                ("-inline", False, False, False, "flag", (), "Treat positional source as inline text."),
            ]
        ),
        "write_defaults_specification": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination defaults file path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing defaults file."),
            ]
        ),
        "report_defaults_specification": _make_switches([]),
        # Stage E Phase 30 TCD / ScanMode Engine Commands
        "read_core_descriptions": _make_switches(
            [
                ("source", True, True, False, "string", (), "Path or inline Ch. 11 .tcd/.tcd_scan text."),
                ("-inline", False, False, False, "flag", (), "Treat source as inline TCD text."),
                ("-replace", False, False, False, "flag", (), "Replace existing loaded core descriptions."),
            ]
        ),
        "merge_core_descriptions": _make_switches(
            [
                ("source", True, True, False, "string", (), "Additional .tcd file path or inline text."),
                ("-inline", False, False, False, "flag", (), "Treat source as inline text."),
            ]
        ),
        "write_core_description": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination .tcd path."),
                ("-core", False, False, False, "string", (), "Optional specific core module name."),
                ("-design_id", False, False, False, "string", (), "Optional design_id tag."),
                ("-module_type", False, False, False, "enum", ("block", "sub_block", "chip", "core"), "Ch. 11 module_type."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing .tcd file."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("core", True, False, False, "string", (), "Optional core module name."),
                    ("-no_error", False, False, False, "flag", (), "Return diagnostics string instead of raising."),
                ]
            )
            for cmd in ("verify_tcd_scan", "validate_tcd")
        },
        "import_scan_mode": _make_switches(
            [
                ("mode_name", True, False, False, "string", (), "Mode ID inside Core/Scan to import (all if omitted)."),
                ("-core", False, False, False, "string", (), "Source core name in loaded TCDs."),
                ("-prefix", False, False, False, "string", (), "Optional prefix for imported mode/chain names."),
                ("-fast_capture_mode", False, False, False, "enum", ("on", "off"), "Enable fast OCC capture clock propagation."),
            ]
        ),
        "create_core_description": _make_switches(
            [
                ("core_name", True, False, False, "string", (), "Core module name."),
                ("-module_type", False, False, False, "enum", ("block", "sub_block", "chip", "core"), "Ch. 11 module_type."),
                ("-design_id", False, False, False, "string", (), "Design ID."),
            ]
        ),
        "extract_core_description": _make_switches(
            [
                ("core_name", True, False, False, "string", (), "Optional module name."),
                ("-module_type", False, False, False, "enum", ("block", "sub_block", "chip", "core"), "Ch. 11 module_type."),
                ("-design_id", False, False, False, "string", (), "Design ID."),
            ]
        ),
        "delete_core_descriptions": _make_switches(
            [("core_name", True, False, False, "string", (), "Specific core name or all if omitted.")]
        ),
        **{
            cmd: _make_switches([("core", True, False, False, "string", (), "Optional core name filter.")])
            for cmd in (
                "get_core_descriptions",
                "report_core_descriptions",
                "report_tcd_clocks",
                "report_tcd_modes",
                "report_tcd_scan_chains",
            )
        },
        "set_tcd_options": _make_switches(
            [
                ("-auto_verify", False, False, False, "bool", (), "Enable automatic TCD verification."),
                ("-default_module_type", False, False, False, "enum", ("block", "sub_block", "chip", "core"), "Default module_type."),
            ]
        ),
        "get_tcd_options": _make_switches([]),
        "add_scan_mode": _make_switches(
            [
                ("mode_name", True, True, False, "string", (), "Scan mode name."),
                ("-internal", False, False, False, "flag", (), "Mark scan mode as internal."),
                ("-external", False, False, False, "flag", (), "Mark scan mode as external."),
                ("-enable_pin", False, False, False, "string", (), "Mode enable pin name."),
                ("-enable_polarity", False, False, False, "enum", ("0", "1"), "Active polarity of mode enable."),
                ("-chain_families", False, False, False, "list", (), "List of scan chain family names."),
                ("-edt_instance", False, False, False, "string", (), "Associated EDT instance."),
                ("-type", False, False, False, "string", (), "Optional mode type tag."),
            ]
        ),
        "delete_scan_mode": _make_switches(
            [("mode_name", True, False, False, "string", (), "Mode name to remove (or all if omitted).")]
        ),
        **{
            cmd: _make_switches([("pattern", True, False, False, "string", (), "Optional mode pattern.")])
            for cmd in ("get_scan_modes", "report_scan_modes")
        },
        # --- Phase 31: Test Procedure (.testproc) & Timing Commands ---
        "read_procfile": _make_switches(
            [
                ("source", True, True, False, "string", (), "Test procedure file path or inline text."),
                ("-inline", False, False, False, "flag", (), "Parse source argument directly as inline text."),
                ("-replace", False, False, False, "flag", (), "Replace existing procedures/timeplates."),
            ]
        ),
        "write_procfile": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination .testproc path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing procedure file."),
                ("-period", False, False, False, "float", (), "Cycle period used when synthesizing default procedures."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("-no_error", False, False, False, "flag", (), "Return diagnostic messages instead of raising."),
                    ("-skip_timing", False, False, False, "flag", (), "Skip intra-cycle timing hazard checks."),
                ]
            )
            for cmd in ("validate_procfile", "check_testproc_timing")
        },
        "add_timeplate": _make_switches(
            [
                ("name", True, True, False, "string", (), "Timeplate name."),
                ("-period", False, False, False, "float", (), "Tester cycle period."),
                ("-force_pi", False, False, False, "float", (), "Primary input force time."),
                ("-measure_po", False, False, False, "float", (), "Primary output strobe time."),
                ("-pulse", False, False, True, "list", (), "Clock pulse tuple {pin offset width [polarity]}."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing timeplate."),
            ]
        ),
        "set_timeplate_options": _make_switches(
            [("-default_period", False, False, False, "float", (), "Default timeplate cycle period.")]
        ),
        "get_timeplate_options": _make_switches([]),
        "add_procedure": _make_switches(
            [
                ("name", True, True, False, "string", (), "Procedure name."),
                ("-timeplate", False, False, False, "string", (), "Associated timeplate name."),
                ("-kind", False, False, False, "enum", ("standard", "named_capture", "custom"), "Procedure classification."),
                ("-body", False, False, False, "string", (), "Inline procedure body statements."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing procedure."),
            ]
        ),
        "set_capture_procedure": _make_switches(
            [
                ("name", True, True, False, "string", (), "Named capture procedure name."),
                ("-timeplate", False, False, False, "string", (), "Associated timeplate name."),
                ("-body", False, False, False, "string", (), "Inline capture procedure body."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing capture procedure."),
            ]
        ),
        **{
            cmd: _make_switches([("pattern", True, False, False, "string", (), "Optional procedure/timeplate filter.")])
            for cmd in ("report_timeplates", "report_procedures", "report_capture_procedures", "delete_procedures")
        },
        **{
            cmd: _make_switches(
                [
                    ("pin", True, True, False, "string", (), "Target port/signal name."),
                    ("value", True, False, False, "string", (), "Constraint value (0/1/X/Z)."),
                ]
            )
            for cmd in ("add_capture_constraints", "add_shift_constraints", "add_test_setup_sequences")
        },
        **{
            cmd: _make_switches([("pin", True, False, False, "string", (), "Target pin or omit to clear all.")])
            for cmd in ("delete_capture_constraints", "delete_shift_constraints", "delete_test_setup_sequences")
        },
        "set_atpg_timing_options": _make_switches(
            [("-mode", False, False, False, "string", (), "ATPG timing mode.")]
        ),
        "get_atpg_timing_options": _make_switches([]),
        "set_external_capture_options": _make_switches(
            [
                ("-mode", False, False, False, "string", (), "External capture option mode."),
                ("-pll_cycles", False, False, False, "int", (), "Number of PLL fast capture pulses per window."),
                ("-fast_capture_mode", False, False, False, "enum", ("on", "off"), "Enable or disable fast OCC capture."),
            ]
        ),
        "get_external_capture_options": _make_switches([]),
        "get_atpg_launch_capture_ratio": _make_switches([]),
        "set_occ_capture_cycles": _make_switches(
            [("cycles", True, True, False, "int", (), "Number of OCC capture cycles.")]
        ),
        "get_occ_capture_cycles": _make_switches([]),
        # --- Phase 32: SDC Timing Constraints & Exceptions ---
        "read_sdc": _make_switches(
            [
                ("source", True, True, False, "string", (), "SDC file path or inline constraint text."),
                ("-inline", False, False, False, "flag", (), "Treat source argument as inline SDC text."),
                ("-merge", False, False, False, "flag", (), "Merge into active SDC instead of replacing."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("output_file", True, False, False, "file", (), "Destination .sdc path."),
                    ("-replace", False, False, False, "flag", (), "Overwrite existing SDC file."),
                    ("-post_dft", False, False, False, "flag", (), "Emit post-DFT core timing constraints."),
                ]
            )
            for cmd in ("write_sdc", "write_core_timing_constraints")
        },
        "extract_sdc": _make_switches(
            [("-replace", False, False, False, "flag", (), "Replace existing SDC rather than merging.")]
        ),
        "check_sdc_consistency": _make_switches(
            [("-no_error", False, False, False, "flag", (), "Return diagnostics string without raising.")]
        ),
        "reset_sdc": _make_switches([]),
        "report_sdc_clocks": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional clock name pattern.")]
        ),
        "set_case_analysis_from_sdc": _make_switches([]),
        "add_false_paths": _make_switches(
            [
                ("-from", False, False, False, "list", (), "Startpoints / clocks."),
                ("-through", False, False, True, "list", (), "Through pins/nets/cells."),
                ("-to", False, False, False, "list", (), "Endpoints / clocks."),
            ]
        ),
        "add_multicycle_paths": _make_switches(
            [
                ("cycles", True, True, False, "int", (), "Cycle multiplier count."),
                ("-from", False, False, False, "list", (), "Startpoints / clocks."),
                ("-through", False, False, True, "list", (), "Through pins/nets/cells."),
                ("-to", False, False, False, "list", (), "Endpoints / clocks."),
                ("-setup", False, False, False, "flag", (), "Apply multiplier to setup checks."),
                ("-hold", False, False, False, "flag", (), "Apply multiplier to hold checks."),
            ]
        ),
        **{
            cmd: _make_switches([("exception_id", True, False, False, "string", (), "Specific exception ID or all if omitted.")])
            for cmd in ("delete_false_paths", "delete_multicycle_paths", "report_false_paths", "report_multicycle_paths")
        },
        "set_timing_exceptions_handling": _make_switches(
            [
                (
                    "mode",
                    True,
                    True,
                    False,
                    "enum",
                    ("mask_strobe", "apply", "ignore", "ignore_none", "ignore_false_paths", "ignore_multicycle_paths"),
                    "How ATPG/DRC handles SDC timing exceptions.",
                )
            ]
        ),
        "get_timing_exceptions_handling": _make_switches([]),
        "get_atpg_sdc_masking": _make_switches([]),
        # --- Phase 33: UPF / CPF Power-Aware Constraints ---
        **{
            cmd: _make_switches(
                [
                    ("source", True, True, False, "string", (), "UPF/CPF file path or inline script."),
                    ("-inline", False, False, False, "flag", (), "Parse source directly as inline text."),
                    ("-no_populate", False, False, False, "flag", (), "Skip automatic domain tag propagation."),
                ]
            )
            for cmd in ("read_upf", "read_cpf")
        },
        "check_power_domains": _make_switches(
            [("-no_error", False, False, False, "flag", (), "Return V-rule findings instead of raising.")]
        ),
        **{
            cmd: _make_switches([("pattern", True, False, False, "string", (), "Optional domain/rule filter.")])
            for cmd in (
                "report_power_domains",
                "report_isolation_cells",
                "report_level_shifters",
                "report_retention_cells",
            )
        },
        "set_power_domain_options": _make_switches(
            [
                ("-enforce_chain_split_by_domain", False, False, False, "bool", (), "Require split chains per power domain."),
                ("-auto_populate_attributes", False, False, False, "bool", (), "Auto-tag instances/nets/pins on read_upf/cpf."),
            ]
        ),
        "get_power_domain_options": _make_switches([]),
        "write_upf_summary": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Optional destination summary path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing summary file."),
            ]
        ),
        # --- Phase 34: ScanDEF & Parameter File Engines ---
        "write_scan_order": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination .scandef path."),
                ("-mode", False, False, False, "string", (), "Optional ScanMode name."),
                ("-order", False, False, False, "enum", ("floating", "ordered"), "Emit FLOATING or ORDERED chain entries."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing ScanDEF file."),
            ]
        ),
        "read_scan_order": _make_switches(
            [
                ("source", True, True, False, "string", (), "ScanDEF file path or inline LEF/DEF text."),
                ("-inline", False, False, False, "flag", (), "Treat source directly as inline ScanDEF text."),
            ]
        ),
        "set_parameter_file": _make_switches(
            [
                ("source", True, True, False, "string", (), "Appendix A .param file path or inline assignments."),
                ("-inline", False, False, False, "flag", (), "Treat source directly as inline .param text."),
                ("-merge", False, False, False, "flag", (), "Merge into active parameter overrides."),
            ]
        ),
        "get_parameter_file": _make_switches([]),
        **{
            cmd: _make_switches([("pattern", True, False, False, "string", (), "Optional parameter name filter.")])
            for cmd in ("report_parameter_file", "report_parameters")
        },
        "write_patterns": _make_switches(
            [
                ("file", True, False, False, "file", (), "Destination pattern file path."),
                ("-verilog", False, False, False, "flag", (), "Write Verilog self-checking testbench bundle."),
                ("-stil", False, False, False, "flag", (), "Write IEEE 1450 STIL patterns."),
                ("-stil_version", False, False, False, "enum", ("2005", "1999"), "STIL standard version (2005 or 1999)."),
                ("-wgl", False, False, False, "flag", (), "Write WGL patterns."),
                ("-ascii", False, False, False, "flag", (), "Write Tessent ASCII .pat patterns."),
                ("-binary", False, False, False, "flag", (), "Write CRC-verified compact binary patterns."),
                ("-patdb", False, False, False, "flag", (), "Write gzip-compressed .patdb pattern database."),
                ("-parallel", False, False, False, "flag", (), "Emit parallel-load simulation patterns."),
                ("-serial", False, False, False, "flag", (), "Emit serial shift simulation patterns."),
                ("-Begin", False, False, False, "int", (), "Inclusive starting pattern index."),
                ("-End", False, False, False, "int", (), "Inclusive ending pattern index."),
                ("-Range", False, False, False, "string", (), "Pattern range slice (start:end, start-end, start..end)."),
                ("-Sample", False, False, False, "int", (), "Sample every Nth pattern within range."),
                ("-pattern_sets", False, False, True, "string", (), "Select pattern sets (chain, scan)."),
                ("-MAXloads", False, False, False, "int", (), "Maximum patterns/loads per .vec chunk."),
                ("-NOPadding", False, False, False, "flag", (), "Disable chain-length vector padding."),
                ("-PAD0", False, False, False, "flag", (), "Pad shorter scan chain vectors with 0 (default)."),
                ("-PAD1", False, False, False, "flag", (), "Pad shorter scan chain vectors with 1."),
                ("-exclude_unused", False, False, True, "string", (), "Unused pin/signal names to prune under ALL_EXCLUDE_UNUSED."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing pattern and sidecar files."),
            ]
        ),
        "read_patterns": _make_switches(
            [
                ("file", True, True, False, "file", (), "External pattern file path to read."),
                ("-stil", False, False, False, "flag", (), "Parse input file as IEEE 1450 STIL."),
                ("-wgl", False, False, False, "flag", (), "Parse input file as WGL."),
                ("-ascii", False, False, False, "flag", (), "Parse input file as Tessent ASCII .pat."),
                ("-binary", False, False, False, "flag", (), "Parse input file as binary pattern file."),
                ("-patdb", False, False, False, "flag", (), "Parse input file as .patdb archive."),
                ("-external", False, False, False, "flag", (), "Treat loaded patterns as external test vectors."),
                ("-ignore_errors", False, False, False, "flag", (), "Ignore structural alignment mismatches."),
            ]
        ),
        "create_patterns_specification": _make_switches(
            [
                ("-design_id", False, False, False, "string", (), "Design ID qualifier for TSDB patterns/."),
                ("-pattern_id", False, False, False, "string", (), "Identifier for PatternsSpecification container."),
                ("-fault_type", False, False, True, "string", (), "Fault model(s) for TestStep sequence (stuck, transition, iddq)."),
                ("-parallel", False, False, False, "flag", (), "Enable parallel Verilog testbench generation."),
                ("-serial", False, False, False, "flag", (), "Enable serial shift Verilog testbench generation."),
                ("-stil", False, False, False, "flag", (), "Also emit IEEE 1450 STIL patterns."),
                ("-wgl", False, False, False, "flag", (), "Also emit WGL patterns."),
                ("-ascii", False, False, False, "flag", (), "Also emit Tessent ASCII .pat files."),
                ("-patdb", False, False, False, "flag", (), "Also emit gzip .patdb archives."),
                ("-skewed_load", False, False, False, "flag", (), "Enable LOS skewed-load for transition steps."),
                ("-sdf", False, False, False, "file", (), "Optional SDF file path stored in SdfInfo."),
                ("-max_loads", False, False, False, "int", (), "Maximum loads per .vec chunk."),
                ("-replace", False, False, False, "flag", (), "Overwrite an existing PatternsSpecification with the same ID."),
            ]
        ),
        "process_patterns_specification": _make_switches(
            [
                ("-pattern_id", False, False, False, "string", (), "Target PatternsSpecification ID to execute."),
                ("-tsdb_outdir", False, False, False, "file", (), "Override TSDB output root directory."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing generated pattern artifacts."),
                ("-ignore_errors", False, False, False, "flag", (), "Bypass strict specification validation checks."),
            ]
        ),
        "report_patterns_specification": _make_switches(
            [("-pattern_id", False, False, False, "string", (), "Optional PatternsSpecification ID filter.")]
        ),
        "check_patterns_specification": _make_switches(
            [("-pattern_id", False, False, False, "string", (), "Optional PatternsSpecification ID to validate.")]
        ),
        "delete_patterns_specification": _make_switches(
            [
                ("-pattern_id", False, False, False, "string", (), "Target PatternsSpecification ID to delete."),
                ("-all", False, False, False, "flag", (), "Delete all PatternsSpecification trees."),
            ]
        ),
        # --- Stage F Phase 35: Design Flattener (create_flat_model) ---
        "create_flat_model": _make_switches(
            [
                ("-gate_level", False, False, False, "enum", ("primitive", "design"), "Override gate level (primitive | design)."),
                ("-no_rtl", False, False, False, "flag", (), "Reject any RTL modules during flattening (FG8)."),
                ("-ignore_errors", False, False, False, "flag", (), "Return diagnostics without raising FlatteningError."),
            ]
        ),
        "delete_flat_model": _make_switches([]),
        "set_gate_level": _make_switches(
            [("level", True, True, False, "enum", ("design", "primitive"), "Target flattening gate level.")]
        ),
        "set_flat_model_options": _make_switches(
            [
                ("-gate_level", False, False, False, "enum", ("primitive", "design"), "Default gate level."),
                ("-max_gates", False, False, False, "int", (), "Gate count warning threshold (FG5)."),
                ("-allow_dangling_inputs", False, False, False, "bool", (), "Permit undriven inputs as TIEX warnings."),
                ("-ignore_errors", False, False, False, "bool", (), "Suppress raising FlatteningError on errors."),
            ]
        ),
        "get_flat_model_options": _make_switches([]),
        # --- Stage F Phase 36: Static Learning & Input/Tied Constraints ---
        "add_input_constraints": _make_switches(
            [
                ("arg1", True, True, False, "string", (), "Port name or constraint token (CT0/CT1/0/1)."),
                ("arg2", True, False, False, "string", (), "Constraint value or port name."),
                ("-C0", False, False, False, "flag", (), "Constrain primary input to logic 0 (CT0)."),
                ("-C1", False, False, False, "flag", (), "Constrain primary input to logic 1 (CT1)."),
            ]
        ),
        **{
            cmd: _make_switches(
                [
                    ("arg1", True, True, False, "string", (), "Target name or value (0/1)."),
                    ("arg2", True, False, False, "string", (), "Target value or name."),
                ]
            )
            for cmd in ("add_cell_constraints", "add_tied_signals")
        },
        **{
            cmd: _make_switches([("pin", True, False, False, "string", (), "Pin/cell pattern or all if omitted.")])
            for cmd in (
                "delete_input_constraints",
                "report_input_constraints",
                "delete_cell_constraints",
                "report_cell_constraints",
                "delete_tied_signals",
                "report_tied_signals",
            )
        },
        "set_static_learning": _make_switches(
            [
                ("mode", True, False, False, "enum", ("on", "off"), "Enable or disable static learning."),
                ("-max_depth", False, False, False, "int", (), "Maximum implication learning depth."),
            ]
        ),
        "get_static_learning": _make_switches([]),
        "set_learn_report": _make_switches(
            [("flags", True, True, True, "string", (), "Report categories (all, none, equivalence, implications, forbidden_values, dominance, constrained_gates, blocked_gates, logic_behavior).")]
        ),
        "report_learning": _make_switches([("-refresh", False, False, False, "flag", (), "Re-run static learning before reporting.")]),
        # --- Stage F Phase 37: DRC Engine Core (G & P1-P96) ---
        "get_drc_handling": _make_switches(
            [("rule_id", True, True, False, "string", (), "Target DRC rule ID.")]
        ),
        "check_design_rules": _make_switches(
            [
                ("-rule", False, False, False, "string", (), "Filter DRC rules by prefix or ID."),
                ("-ignore_errors", False, False, False, "flag", (), "Do not raise DrcViolationError on failures."),
            ]
        ),
        "report_drc_violations": _make_switches(
            [("rule_id", True, False, False, "string", (), "Optional DRC rule/occurrence filter.")]
        ),
        "clear_drc_violations": _make_switches([]),
        "waive_drc_violation": _make_switches(
            [("occurrence_id", True, True, False, "string", (), "Occurrence ID or rule ID to waive.")]
        ),
        "unwaive_drc_violation": _make_switches(
            [("occurrence_id", True, True, False, "string", (), "Occurrence ID or rule ID to unwaive.")]
        ),
        "report_waived_drcs": _make_switches([]),
        "set_drc_analysis_options": _make_switches(
            [
                ("-auto_check_on_analysis", False, False, False, "bool", (), "Run automatic DRC checks during SETUP->ANALYSIS."),
                ("-atpg_analysis", False, False, False, "bool", (), "Enable ATPG-backed DRC justification."),
                ("-verbose", False, False, False, "bool", (), "Enable verbose optional DRC checks."),
            ]
        ),
        "get_drc_analysis_options": _make_switches([]),
        "write_drc_report": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination DRC report file path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing report file."),
            ]
        ),
        "add_scan_chains": _make_switches(
            [
                ("chain_name", True, False, False, "string", (), "Scan chain name."),
                ("-scan_in", False, False, False, "string", (), "Scan input port or pin."),
                ("-scan_out", False, False, False, "string", (), "Scan output port or pin."),
                ("-scan_enable", False, False, False, "string", (), "Scan enable signal."),
                ("-mode", False, False, False, "string", (), "Scan mode name (default internal)."),
                ("-clock", False, False, False, "string", (), "Primary shift clock domain."),
                ("-length", False, False, False, "int", (), "Declared scan chain length."),
                ("-expected_inversion", False, False, False, "int", (), "Declared scan chain inversion parity (0/1)."),
            ]
        ),
        "delete_scan_chains": _make_switches(
            [
                ("chain_name", True, False, False, "string", (), "Scan chain name to delete."),
                ("-mode", False, False, False, "string", (), "Target scan mode name."),
                ("-all", False, False, False, "flag", (), "Delete all scan chains."),
            ]
        ),
        "report_scan_chains": _make_switches(
            [
                ("chain_name", True, False, False, "string", (), "Optional scan chain filter."),
                ("-mode", False, False, False, "string", (), "Optional scan mode filter."),
                ("-verbose", False, False, False, "flag", (), "Include detailed cell order."),
            ]
        ),
        "add_scan_segments": _make_switches(
            [
                ("segment_name", True, True, False, "string", (), "Scan segment name."),
                ("-scan_in", False, False, False, "string", (), "Segment scan input pin."),
                ("-scan_out", False, False, False, "string", (), "Segment scan output pin."),
                ("-scan_enable", False, False, False, "string", (), "Segment scan enable signal."),
                ("-length", False, False, False, "int", (), "Expected segment sequential cell count."),
                ("-clock", False, False, False, "string", (), "Segment shift clock domain."),
                ("-mode", False, False, False, "string", (), "Scan mode name."),
            ]
        ),
        "delete_scan_segments": _make_switches(
            [
                ("segment_name", True, False, False, "string", (), "Scan segment name to delete."),
                ("-all", False, False, False, "flag", (), "Delete all scan segments."),
            ]
        ),
        "report_scan_segments": _make_switches(
            [("segment_name", True, False, False, "string", (), "Optional scan segment filter.")]
        ),
        "analyze_scan_chains": _make_switches(
            [
                ("chain_name", True, False, False, "string", (), "Optional scan chain to analyze."),
                ("-ignore_errors", False, False, False, "flag", (), "Return output without raising DrcViolationError."),
                ("-verbose", False, False, False, "flag", (), "Include ordered elements per planned chain."),
                ("-plan", False, False, False, "flag", (), "Force virtual chain planning preview."),
            ]
        ),
        "verify_scan_chains": _make_switches(
            [
                ("chain_name", True, False, False, "string", (), "Optional scan chain to verify."),
                ("-ignore_errors", False, False, False, "flag", (), "Do not raise on trace errors."),
                ("-simulate_shift", False, False, False, "flag", (), "Run multi-phase serial shift & hold-race check."),
            ]
        ),
        "report_shadow_cells": _make_switches(
            [("instance", True, False, False, "string", (), "Optional instance filter.")]
        ),
        "report_transparent_latches": _make_switches(
            [("instance", True, False, False, "string", (), "Optional latch instance filter.")]
        ),
        "set_scan_chain_order": _make_switches(
            [
                ("chain_name", True, True, False, "string", (), "Target scan chain name."),
                ("-cells", False, False, False, "list", (), "Ordered list of scan cell instance names (SI->SO)."),
            ]
        ),
        "get_scan_chain_order": _make_switches(
            [("chain_name", True, False, False, "string", (), "Scan chain name.")]
        ),
        "analyze_drc_violation": _make_switches(
            [("occurrence_id", True, True, False, "string", (), "DRC occurrence ID (e.g. C3-1) or rule ID.")]
        ),
        "delete_clocks": _make_switches(
            [
                ("pins", True, False, True, "list", (), "Clock pin names to remove."),
                ("-all", False, False, False, "flag", (), "Delete all declared clocks."),
            ]
        ),
        "report_clocks": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional clock name filter.")]
        ),
        "add_async_reset_signals": _make_switches(
            [
                ("off_state", True, False, False, "enum", ("0", "1"), "Inactive async reset logic value."),
                ("pins", True, False, True, "list", (), "Async reset/set port names."),
            ]
        ),
        "delete_async_reset_signals": _make_switches(
            [
                ("pins", True, False, True, "list", (), "Async reset pins to remove."),
                ("-all", False, False, False, "flag", (), "Delete all async reset declarations."),
            ]
        ),
        "add_gated_clocks": _make_switches(
            [("instances", True, True, True, "list", (), "ICG / gated-clock instance or net names.")]
        ),
        "delete_gated_clocks": _make_switches(
            [("instances", True, False, True, "list", (), "Gated clock names to remove."), ("-all", False, False, False, "flag", (), "Delete all.")]
        ),
        "add_clock_muxes": _make_switches(
            [("instances", True, True, True, "list", (), "Clock mux instance names.")]
        ),
        "delete_clock_muxes": _make_switches(
            [("instances", True, False, True, "list", (), "Clock mux names to remove."), ("-all", False, False, False, "flag", (), "Delete all.")]
        ),
        "add_clock_groups": _make_switches(
            [
                ("-group", False, False, True, "list", (), "Async clock group members."),
                ("-asynchronous", False, False, False, "flag", (), "Mark clock groups asynchronous."),
                ("-logically_exclusive", False, False, False, "flag", (), "Mark clock groups logically exclusive."),
                ("-physically_exclusive", False, False, False, "flag", (), "Mark clock groups physically exclusive."),
            ]
        ),
        "delete_clock_groups": _make_switches(
            [("-all", False, False, False, "flag", (), "Delete all clock groups.")]
        ),
        "report_clock_groups": _make_switches([]),
        "add_clock_domain_crossings": _make_switches(
            [
                ("-from", False, False, False, "string", (), "Source clock domain."),
                ("-to", False, False, False, "string", (), "Destination clock domain."),
            ]
        ),
        "delete_clock_domain_crossings": _make_switches(
            [("-all", False, False, False, "flag", (), "Delete all CDC waivers.")]
        ),
        "report_scan_elements": _make_switches(
            [
                ("patterns", True, False, False, "string", (), "Optional instance/cell pattern filter."),
                ("-scannable", False, False, False, "flag", (), "Show only scannable elements."),
                ("-non_scannable", False, False, False, "flag", (), "Show only non-scannable elements."),
                ("-reason", False, False, False, "string", (), "Filter non-scannable elements by reason."),
            ]
        ),
        "report_nonscan_elements": _make_switches(
            [
                ("patterns", True, False, False, "string", (), "Optional instance/cell pattern filter."),
                ("-class", False, False, False, "string", (), "Filter by non-scan class (TIE0/1/X, INIT0/1/X, TLA)."),
            ]
        ),
        "add_nonscan_cells": _make_switches(
            [
                ("instances", True, True, True, "list", (), "Sequential instance name(s) to mark non-scan."),
                ("-class", False, False, False, "string", (), "Non-scan class (TIE0, TIE1, TIEX, INIT0, INIT1, INITX, TLA)."),
            ]
        ),
        "delete_nonscan_cells": _make_switches(
            [
                ("instances", True, False, True, "list", (), "Sequential instance name(s) to unmark."),
                ("-all", False, False, False, "flag", (), "Clear all non-scan cell designations."),
            ]
        ),
        "add_scan_exclusions": _make_switches(
            [("instances", True, True, True, "list", (), "Sequential instance name(s) to exclude from scan.")]
        ),
        "delete_scan_exclusions": _make_switches(
            [
                ("instances", True, False, True, "list", (), "Sequential instance name(s) to re-enable for scan."),
                ("-all", False, False, False, "flag", (), "Clear all scan exclusions."),
            ]
        ),
        "report_scan_exclusions": _make_switches([]),
        "report_scan_cell_mapping": _make_switches([]),
        "report_multibit_scan_cells": _make_switches([]),
        "add_write_controls": _make_switches(
            [
                ("pins", True, True, True, "list", (), "RAM write control signal pin names."),
                ("-off_state", False, False, False, "enum", ("0", "1"), "Inactive write-control logic level."),
            ]
        ),
        "delete_write_controls": _make_switches(
            [
                ("pins", True, False, True, "list", (), "Write-control pins to delete."),
                ("-all", False, False, False, "flag", (), "Delete all write-control declarations."),
            ]
        ),
        "add_tristate_busses": _make_switches(
            [("nets", True, True, True, "list", (), "Tri-state bus net names.")]
        ),
        "delete_tristate_busses": _make_switches(
            [
                ("nets", True, False, True, "list", (), "Tri-state bus net names to remove."),
                ("-all", False, False, False, "flag", (), "Clear declared tri-state busses."),
            ]
        ),
        "add_bus_keepers": _make_switches(
            [("nets", True, True, True, "list", (), "Tri-state bus nets with active bus keepers.")]
        ),
        "delete_bus_keepers": _make_switches(
            [
                ("nets", True, False, True, "list", (), "Bus keeper nets to remove."),
                ("-all", False, False, False, "flag", (), "Clear all bus keeper declarations."),
            ]
        ),
        "set_x_bounding_options": _make_switches(
            [
                ("-enabled", False, False, False, "bool", (), "Enable or disable X-bounding checks/insertion."),
                ("-mode", False, False, False, "string", (), "X-bounding control mode (capture/shift/both)."),
            ]
        ),
        "get_x_bounding_options": _make_switches([]),
        "report_x_bounding": _make_switches([]),
        "set_gate_report": _make_switches(
            [
                ("flags", True, False, True, "string", (), "Gate report annotation flags (shift, capture, type, pin, all, none)."),
                ("-reset", False, False, False, "flag", (), "Reset gate report state flags before applying."),
            ]
        ),
        "filter_drc_browser": _make_switches(
            [
                ("-family", False, False, False, "string", (), "Filter by DRC rule family."),
                ("-severity", False, False, False, "string", (), "Filter by violation severity."),
                ("-rule", False, False, False, "string", (), "Filter by rule ID prefix."),
                ("-waived", False, False, False, "bool", (), "Filter waived or unwaived occurrences."),
                ("-visualizable_only", False, False, False, "flag", (), "Return only visualizable DRC occurrences."),
            ]
        ),
        "report_loops": _make_switches(
            [
                ("-combinational", False, False, False, "flag", (), "Report combinational loops."),
                ("-sequential", False, False, False, "flag", (), "Report sequential feedback loops."),
                ("-all", False, False, False, "flag", (), "Report both combinational and sequential loops."),
                ("-max_loops", False, False, False, "int", (), "Maximum loops to enumerate."),
            ]
        ),
        "report_feedback_paths": _make_switches(
            [("instance", True, False, False, "string", (), "Optional instance/gate filter.")]
        ),
        "write_loops": _make_switches(
            [
                ("output_file", True, True, False, "file", (), "Destination loop report/script path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing output file."),
            ]
        ),
        "set_loop_handling": _make_switches(
            [
                ("mode", True, True, False, "enum", ("auto", "manual", "ignore", "error"), "Loop handling mode."),
                ("-control_signal", False, False, False, "string", (), "Test-mode MUX control pin (default test_en)."),
            ]
        ),
        "add_loop_breakers": _make_switches(
            [("targets", True, True, True, "list", (), "Pin/instance path(s) where loop-break MUXes attach.")]
        ),
        "delete_loop_breakers": _make_switches(
            [
                ("targets", True, False, True, "list", (), "Loop-breaker pins to remove."),
                ("-all", False, False, False, "flag", (), "Clear all declared loop breakers."),
            ]
        ),
        "set_test_logic": _make_switches(
            [
                ("-clock", False, False, False, "enum", ("on", "off"), "Fix internal/divider clocks."),
                ("-set", False, False, False, "enum", ("on", "off"), "Gate uncontrollable async sets."),
                ("-reset", False, False, False, "enum", ("on", "off"), "Gate uncontrollable async resets."),
                ("-ram_write", False, False, False, "enum", ("on", "off"), "Gate RAM write enables during shift."),
                ("-all", False, False, False, "enum", ("on", "off"), "Enable or disable all test-logic fixes."),
                ("-test_clock", False, False, False, "string", (), "Primary test clock signal name."),
                ("-test_signal", False, False, False, "string", (), "Test control signal (default test_en)."),
                ("-style", False, False, False, "enum", ("mux", "gate"), "Inserted testability style."),
            ]
        ),
        "set_test_logic_options": _make_switches(
            [
                ("-test_clock", False, False, False, "string", (), "Primary test clock signal name."),
                ("-test_signal", False, False, False, "string", (), "Test control signal name."),
                ("-style", False, False, False, "enum", ("mux", "gate"), "Test logic insertion style."),
                ("-ram_off_state", False, False, False, "enum", ("0", "1"), "Default RAM WE inactive polarity."),
            ]
        ),
        "report_test_logic": _make_switches(
            [("-planned", False, False, False, "flag", (), "Include planned unapplied fixes only.")]
        ),
        "set_clock_gating": _make_switches(
            [
                ("-connect", False, False, False, "enum", ("scan_enable", "test_enable", "or"), "ICG TE hookup target."),
                ("-polarity", False, False, False, "enum", ("auto", "active_high", "active_low"), "ICG enable polarity."),
                ("-auto", False, False, False, "enum", ("on", "off"), "Enable automatic ICG TE hookup."),
                ("-enable_signal", False, False, False, "string", (), "Scan-enable signal name."),
                ("-test_enable_signal", False, False, False, "string", (), "Test-enable signal name for TE/OR mode."),
            ]
        ),
        "set_clock_gating_enable": _make_switches(
            [
                ("signal", True, True, False, "string", (), "Global signal wired to ICG TE pins."),
                ("-test_enable", False, False, False, "string", (), "Optional auxiliary test_en signal."),
            ]
        ),
        "report_clock_gating": _make_switches(
            [
                ("pattern", True, False, False, "string", (), "Optional instance substring filter."),
                ("-unconnected", False, False, False, "flag", (), "Show only ICG cells needing TE hookup."),
            ]
        ),
        "add_clock_gating_cells": _make_switches(
            [("instances", True, True, True, "list", (), "ICG instance path(s) to register.")]
        ),
        "delete_clock_gating_cells": _make_switches(
            [
                ("instances", True, False, True, "list", (), "ICG instances to unregister."),
                ("-all", False, False, False, "flag", (), "Clear all custom ICG registrations."),
            ]
        ),
        "get_clock_gating_cells": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional ICG instance pattern.")]
        ),
        "set_reset_gating": _make_switches(
            [
                ("-enable", False, False, False, "enum", ("on", "off"), "Enable both async set and reset gating."),
                ("-set", False, False, False, "enum", ("on", "off"), "Enable async set test gating."),
                ("-reset", False, False, False, "enum", ("on", "off"), "Enable async reset test gating."),
                ("-inactive_state", False, False, False, "enum", ("0", "1", "auto"), "Forced inactive state."),
                ("-test_signal", False, False, False, "string", (), "Test control signal."),
                ("-style", False, False, False, "enum", ("mux", "gate"), "Reset gating style."),
            ]
        ),
        "set_ram_test_logic": _make_switches(
            [
                ("-write_disable", False, False, False, "enum", ("on", "off"), "Enable RAM write-disable gating."),
                ("-off_state", False, False, False, "enum", ("0", "1"), "Inactive WE value during shift."),
                ("-test_signal", False, False, False, "string", (), "Test control signal."),
            ]
        ),
        "set_bidi_gating": _make_switches(
            [
                ("-enable", False, False, False, "enum", ("on", "off"), "Enable bidirectional INOUT OE gating."),
                ("-direction", False, False, False, "enum", ("input", "output", "auto"), "Shift direction for bidi pins."),
                ("-control_signal", False, False, False, "string", (), "Control signal for bidi OE gating (default scan_en)."),
                ("-polarity", False, False, False, "enum", ("auto", "active_high", "active_low"), "OE active polarity."),
            ]
        ),
        "set_tristate_gating": _make_switches(
            [
                ("-enable", False, False, False, "enum", ("on", "off"), "Enable tri-state bus driver OE gating."),
                ("-mode", False, False, False, "enum", ("keep_first", "all_off", "mutex"), "Contention prevention strategy."),
                ("-control_signal", False, False, False, "string", (), "Control signal for tri-state gating (default scan_en)."),
                ("-insert_keeper", False, False, False, "enum", ("on", "off"), "Register bus keeper when mode=all_off."),
            ]
        ),
        "add_bidi_pins": _make_switches(
            [("pins", True, True, True, "list", (), "Bidirectional pin/port names to register for OE gating.")]
        ),
        "report_bidi_gating": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional instance/port filter.")]
        ),
        "get_tristate_cells": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional instance filter.")]
        ),
        "set_scan_insertion_options": _make_switches(
            [
                ("-chain_count", False, False, False, "int", (), "Target number of balanced scan chains."),
                ("-chain_length", False, False, False, "int", (), "Maximum flip-flop length per scan chain."),
                ("-single_clock_domain_chains", False, False, False, "enum", ("on", "off"), "Keep each chain in one clock domain."),
                ("-single_clock_edge_chains", False, False, False, "enum", ("on", "off"), "Separate posedge and negedge flops."),
                ("-single_power_domain_chains", False, False, False, "enum", ("on", "off"), "Keep each chain in one power domain."),
                ("-single_cluster_chains", False, False, False, "enum", ("on", "off"), "Keep each chain in one cluster."),
                ("-single_class_chains", False, False, False, "enum", ("on", "off"), "Keep each chain in one scan class."),
                ("-single_attribute_set_chains", False, False, False, "enum", ("on", "off"), "Split chains by attribute_set."),
                ("-order_falling_before_rising", False, False, False, "enum", ("on", "off"), "Place falling-edge cells before rising-edge."),
                ("-preserve_segments", False, False, False, "enum", ("on", "off"), "Keep add_scan_segments intact."),
                ("-clock_edge_policy", False, False, False, "enum", ("mixed", "posedge", "negedge"), "Allowed clock edge policy."),
                ("-lockup_cell_type", False, False, False, "enum", ("latch", "flop"), "Lockup cell kind (latch or flop)."),
                ("-si_pipelining", False, False, False, "string", (), "Enable or set SI/SO pipeline stages (on/off or integer)."),
                ("-si_pipelining_type", False, False, False, "enum", ("posedge", "negedge", "head", "tail", "both"), "Pipeline clock edge or head/tail placement."),
            ]
        ),
        "create_scan_chain_family": _make_switches(
            [
                ("family_name", True, True, False, "string", (), "Scan chain family identifier."),
                ("-chain_count", False, False, False, "int", (), "Chain count override for this family."),
                ("-chain_length", False, False, False, "int", (), "Max chain length override for this family."),
                ("-si_template", False, False, False, "string", (), "Scan-in port naming prefix."),
                ("-so_template", False, False, False, "string", (), "Scan-out port naming prefix."),
                ("-scan_enable", False, False, False, "string", (), "Dedicated scan enable signal for this family."),
                ("-filter", False, False, False, "string", (), "Instance/hierarchy substring filter."),
                ("-single_clock_domain_chains", False, False, False, "enum", ("on", "off"), "Family single clock domain rule."),
                ("-single_clock_edge_chains", False, False, False, "enum", ("on", "off"), "Family single clock edge rule."),
                ("-single_power_domain_chains", False, False, False, "enum", ("on", "off"), "Family single power domain rule."),
                ("-single_cluster_chains", False, False, False, "enum", ("on", "off"), "Family single cluster rule."),
                ("-single_class_chains", False, False, False, "enum", ("on", "off"), "Family single class rule."),
                ("-single_attribute_set_chains", False, False, False, "enum", ("on", "off"), "Family single attribute_set rule."),
            ]
        ),
        "delete_scan_chain_family": _make_switches(
            [
                ("family_name", True, False, False, "string", (), "Family name to remove (or -all)."),
                ("-all", False, False, False, "flag", (), "Clear all custom chain families."),
            ]
        ),
        "report_scan_chain_families": _make_switches(
            [("pattern", True, False, False, "string", (), "Optional family name filter.")]
        ),
        "set_scan_enable": _make_switches(
            [
                ("signal", True, False, False, "string", (), "Primary scan-enable port name."),
                ("-signal", False, False, False, "string", (), "Primary scan-enable port name."),
                ("-polarity", False, False, False, "enum", ("0", "1"), "Active polarity (0 or 1)."),
                ("-active_polarity", False, False, False, "enum", ("0", "1"), "Active polarity (0 or 1)."),
            ]
        ),
        "set_scan_signals": _make_switches(
            [
                ("-scan_in", False, False, False, "string", (), "Scan-in prefix template."),
                ("-scan_out", False, False, False, "string", (), "Scan-out prefix template."),
                ("-lockup", False, False, False, "string", (), "Lockup instance prefix template."),
                ("-clock", False, False, False, "string", (), "Test clock prefix template."),
            ]
        ),
        "set_scan_pins": _make_switches(
            [
                ("chain_key", True, True, False, "string", (), "Target chain name or index."),
                ("-scan_in", False, False, False, "string", (), "Explicit top-level scan-in port."),
                ("-scan_out", False, False, False, "string", (), "Explicit top-level scan-out port."),
            ]
        ),
        "set_lockup_options": _make_switches(
            [
                ("-insert", False, False, False, "enum", ("on", "off"), "Enable automatic lockup insertion."),
                ("-cell_type", False, False, False, "enum", ("latch", "flop"), "Lockup cell kind (latch or flop)."),
                ("-clock_domain", False, False, False, "enum", ("on", "off"), "Insert lockup across clock domains."),
                ("-edge", False, False, False, "enum", ("on", "off"), "Insert lockup on posedge->negedge boundary."),
            ]
        ),
        "set_si_pipelining": _make_switches(
            [
                ("-si_stages", False, False, False, "int", (), "Scan-in pipeline flop stages."),
                ("-so_stages", False, False, False, "int", (), "Scan-out pipeline flop stages."),
                ("-pipeline_type", False, False, False, "enum", ("posedge", "negedge"), "Pipeline flop clock edge."),
            ]
        ),
        "report_scan_volume": _make_switches(
            [("-patterns", False, False, False, "int", (), "Pattern count estimate for shift cycle calculation.")]
        ),
        "set_multibit_scan_options": _make_switches(
            [
                ("-enabled", False, False, False, "enum", ("on", "off"), "Enable or disable multi-bit scan tray stitching."),
                ("-internal_stitch", False, False, False, "enum", ("on", "off"), "Stitch bits internally in multi-SI trays."),
                ("-split_multibit", False, False, False, "enum", ("on", "off"), "Split multi-bit trays across chains."),
                ("-max_tray_bits", False, False, False, "int", (), "Maximum bits allowed per multi-bit scan tray."),
            ]
        ),
        "get_multibit_scan_options": _make_switches([]),
        "insert_test_logic": _make_switches(
            [
                ("-write_in_tsdb", False, False, False, "enum", ("on", "off"), "Persist scan-inserted design in tsdb_outdir."),
                ("-design_id", False, False, False, "string", (), "TSDB design_id when -write_in_tsdb on (default gate)."),
                ("-scan", False, False, False, "enum", ("on", "off"), "Perform FF-to-SDFF replacement & scan chain stitching."),
                ("-si_connections", False, False, False, "list", (), "Explicit top-level scan-in ports for stitched chains."),
                ("-so_connections", False, False, False, "list", (), "Explicit top-level scan-out ports for stitched chains."),
                ("-lockup_cell_type", False, False, False, "enum", ("latch", "flop"), "Override lockup cell kind (latch or flop)."),
                ("-si_pipelining", False, False, False, "string", (), "Enable or set SI/SO pipeline stages (on/off or integer)."),
                ("-si_pipelining_type", False, False, False, "enum", ("posedge", "negedge", "head", "tail", "both"), "Pipeline clock edge or head/tail placement."),
            ]
        ),
        "write_atpg_setup": _make_switches(
            [
                ("base_path", True, True, False, "file", (), "Output path basename for <base>.dofile/.testproc/.tcd."),
                ("-mode", False, False, False, "string", (), "Target scan mode name (defaults to primary/all modes)."),
                ("-design_id", False, False, False, "string", (), "Design ID embedded in generated .tcd."),
                ("-scandef", False, False, False, "flag", (), "Also emit <base>.scandef alongside ATPG setup files."),
                ("-verilog", False, False, False, "flag", (), "Also emit <base>.vg alongside ATPG setup files."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing generated collateral files."),
            ]
        ),
        "write_scan_setup": _make_switches(
            [
                ("output_file", True, False, False, "file", (), "Destination scan setup Tcl script path."),
                ("-mode", False, False, False, "string", (), "Restrict exported modes to specific ScanMode."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing output file."),
            ]
        ),
        # --- Stage H Phase 51: Fault List Generator, Collapsing & I/O ---
        "set_fault_type": _make_switches(
            [
                ("fault_type", True, True, False, "enum", ("stuck", "transition", "iddq", "toggle"), "Fault model name."),
            ]
        ),
        "get_fault_type": _make_switches([]),
        "set_fault_mode": _make_switches(
            [
                ("mode", True, True, False, "enum", ("full", "collapsed"), "Fault collapsing mode."),
            ]
        ),
        "get_fault_mode": _make_switches([]),
        "add_nofaults": _make_switches(
            [
                ("targets", True, True, True, "list", (), "Module, instance, or pin targets to exclude."),
                ("-stuck", False, False, False, "enum", ("0", "1"), "Restrict exclusion to stuck-at 0 or 1."),
            ]
        ),
        "delete_nofaults": _make_switches(
            [
                ("targets", True, False, True, "list", (), "Nofault targets to remove."),
                ("-all", False, False, False, "flag", (), "Clear all nofault exclusions."),
            ]
        ),
        "report_nofaults": _make_switches([]),
        "set_fault_sampling": _make_switches(
            [
                ("percentage", True, False, False, "float", (), "Sampling percentage (0 < p <= 100)."),
                ("-percentage", False, False, False, "float", (), "Sampling percentage (0 < p <= 100)."),
                ("-seed", False, False, False, "int", (), "Deterministic RNG seed."),
            ]
        ),
        "get_fault_sampling": _make_switches([]),
        "create_faults": _make_switches(
            [
                ("-no_learning", False, False, False, "flag", (), "Skip static TI/BL pre-classification from learning."),
            ]
        ),
        "delete_faults": _make_switches([]),
        "read_faults": _make_switches(
            [
                ("file", True, True, False, "file", (), "Path to external .faults or .faults.gz file."),
                ("-replace", False, False, False, "flag", (), "Replace current fault list in session."),
                ("-retain_code", False, False, False, "flag", (), "Retain imported fault class codes."),
            ]
        ),
        "write_faults": _make_switches(
            [
                ("file", True, True, False, "file", (), "Output .faults or .faults.gz path."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing fault file."),
            ]
        ),
        "set_fault_status": _make_switches(
            [
                ("target", True, True, False, "string", (), "Hier pin pattern or fault ID to update."),
                ("-class", False, False, False, "string", (), "Target fault class (DS, DI, AU, RE, TI, BL, UU, ND)."),
                ("-type", False, False, False, "string", (), "Optional fault type filter (SA0, SA1, STR, STF, TOGGLE, IDDQ)."),
            ]
        ),
        "report_fault_classes": _make_switches([]),
        "compare_fault_lists": _make_switches(
            [
                ("file1", True, True, False, "file", (), "Reference .faults or .faults.gz file."),
                ("file2", True, False, False, "file", (), "Second fault file (defaults to active session faults)."),
            ]
        ),
        "report_faults": _make_switches(
            [
                ("pattern", True, False, False, "string", (), "Optional pin pattern filter."),
                ("-class", False, False, False, "string", (), "Filter by Tessent fault class."),
                ("-type", False, False, False, "string", (), "Filter by fault type (SA0, SA1, STR, STF, TOGGLE, IDDQ)."),
                ("-module", False, False, False, "string", (), "Optional module/instance scope filter."),
            ]
        ),
        # --- Stage H Phase 52: 64-Bit Bit-Parallel Fault Simulation ---
        "set_possible_credit": _make_switches(
            [
                ("credit", True, False, False, "float", (), "Possible-detect credit percentage (0..100)."),
                ("-credit", False, False, False, "float", (), "Possible-detect credit percentage (0..100)."),
            ]
        ),
        "get_possible_credit": _make_switches([]),
        "simulate_patterns": _make_switches(
            [
                ("-source", False, False, False, "enum", ("internal", "random", "external", "bist"), "Pattern source to fault-simulate."),
                ("-store_patterns", False, False, False, "enum", ("all", "effective", "none"), "Pattern retention policy (all, effective, none)."),
                ("-pattern_set", False, False, False, "string", (), "Optional pattern set name."),
                ("-patterns", False, False, False, "int", (), "Pattern count for random/BIST simulation."),
                ("-seed", False, False, False, "int", (), "Deterministic PRNG seed for random/BIST simulation."),
            ]
        ),
        # --- Stage H Phase 53: Chain Test & Random Pattern ATPG ---
        "set_chain_test": _make_switches(
            [
                ("state", True, False, False, "enum", ("on", "off"), "Enable or disable chain test pattern."),
                ("-sequence", False, False, False, "string", (), "Repeating binary chain-test sequence (default 0011)."),
                ("-on", False, False, False, "flag", (), "Enable chain test generation."),
                ("-off", False, False, False, "flag", (), "Disable chain test generation."),
            ]
        ),
        "get_chain_test": _make_switches([]),
        "set_random_patterns": _make_switches(
            [
                ("state", True, False, False, "enum", ("on", "off"), "Enable or disable Phase 1 random pattern pass."),
                ("-enabled", False, False, False, "enum", ("on", "off"), "Enable or disable Phase 1 random pattern pass."),
                ("-batch_size", False, False, False, "int", (), "Patterns simulated per pass (default 64)."),
                ("-max_passes", False, False, False, "int", (), "Maximum random passes (default 16)."),
                ("-min_detect_pct", False, False, False, "float", (), "Stop cutoff % of remaining ND faults (default 0.5)."),
                ("-seed", False, False, False, "int", (), "Deterministic PRNG seed."),
                ("-skip_on_constraints", False, False, False, "enum", ("on", "off"), "Skip random pass when constraints exist."),
            ]
        ),
        "get_random_patterns": _make_switches([]),
        "set_contention_handling": _make_switches(
            [
                ("mode", True, False, False, "enum", ("off", "report", "prevent", "abort"), "Bus contention handling policy."),
                ("-bus", False, False, False, "enum", ("off", "report", "prevent", "abort"), "Bus contention handling policy."),
                ("-skip_random", False, False, False, "enum", ("on", "off"), "Skip Phase 1 random pass when prevention is active."),
            ]
        ),
        "get_contention_handling": _make_switches([]),
        "create_patterns": _make_switches(
            [
                ("-auto", False, False, False, "flag", (), "Run full enabled ATPG flow automatically."),
                ("-chain_test", False, False, False, "enum", ("on", "off"), "Override chain test generation."),
                ("-random", False, False, False, "enum", ("on", "off"), "Override Phase 1 random simulation."),
                ("-deterministic", False, False, False, "enum", ("on", "off"), "Override Phase 2 deterministic PODEM solver."),
            ]
        ),
        "report_patterns": _make_switches(
            [
                ("-summary", False, False, False, "flag", (), "Print compact summary only."),
                ("-type", False, False, False, "string", (), "Filter summary by PatternType (chain_test, basic_scan, ...)."),
            ]
        ),
        "delete_patterns": _make_switches([]),
        # --- Stage H Phase 54: Deterministic PODEM / FAN ATPG ---
        "set_abort_limit": _make_switches(
            [
                ("limit", True, False, False, "int", (), "Per-fault PODEM backtrack abort limit."),
                ("-limit", False, False, False, "int", (), "Per-fault PODEM backtrack abort limit."),
            ]
        ),
        "get_abort_limit": _make_switches([]),
        "set_atpg_limits": _make_switches(
            [
                ("-abort_limit", False, False, False, "int", (), "Per-fault backtrack abort limit."),
                ("-patterns", False, False, False, "int", (), "Maximum deterministic PODEM patterns (0=unlimited)."),
                ("-cpu_time", False, False, False, "float", (), "Deterministic CPU budget in seconds (0=unlimited)."),
                ("-x_fill", False, False, False, "enum", ("random", "0", "1", "X"), "Don't-care bit fill mode."),
                ("-unique_sensitization", False, False, False, "enum", ("on", "off"), "Enable FAN unique-sensitization implication."),
                ("-sequential", False, False, False, "int", (), "Maximum sequential unrolling depth (0..32)."),
                ("-ram_depth", False, False, False, "int", (), "Maximum RAM sequential write-read depth."),
            ]
        ),
        "get_atpg_limits": _make_switches([]),
        "get_atpg_sequential_depth": _make_switches([]),
        "get_atpg_ram_depth": _make_switches([]),
        "set_pattern_type": _make_switches(
            [
                ("mode", True, False, False, "enum", ("basic_scan", "clock_sequential", "multiple_load"), "Active pattern generation mode."),
                ("-sequential", False, False, False, "int", (), "Sequential time-frame capture depth (2..8+)."),
                ("-multiple_load", False, False, False, "enum", ("on", "off"), "Allow scan reload between sequential capture cycles."),
                ("-ram_sequential", False, False, False, "enum", ("on", "off"), "Enable RAM sequential write-read ATPG."),
                ("-transparent_latches", False, False, False, "enum", ("on", "off"), "Enable D6/seq_transparent latch propagation."),
            ]
        ),
        "get_pattern_type": _make_switches([]),
        "set_ram_sequential_options": _make_switches(
            [
                ("state", True, False, False, "enum", ("on", "off"), "Enable or disable RAM sequential ATPG."),
                ("-enabled", False, False, False, "enum", ("on", "off"), "Enable or disable RAM sequential ATPG."),
                ("-depth", False, False, False, "int", (), "Sequential RAM write-to-read frame depth."),
            ]
        ),
        "get_ram_sequential_options": _make_switches([]),
        "add_atpg_constraints": _make_switches(
            [
                ("arg1", True, True, False, "string", (), "Signal/pin name or binary value (0/1)."),
                ("arg2", True, False, False, "string", (), "Binary value (0/1) or signal/pin name."),
                ("-C0", False, False, False, "flag", (), "Constrain target signal to logic 0."),
                ("-C1", False, False, False, "flag", (), "Constrain target signal to logic 1."),
                ("-value", False, False, False, "enum", ("0", "1", "CT0", "CT1"), "Explicit binary constraint value."),
                ("-module", False, False, False, "string", (), "Optional module scope for internal signal constraint."),
            ]
        ),
        "delete_atpg_constraints": _make_switches(
            [
                ("signal", True, False, False, "string", (), "Signal name to delete (defaults to clearing all)."),
                ("-all", False, False, False, "flag", (), "Delete all ATPG constraints."),
            ]
        ),
        "report_atpg_constraints": _make_switches([]),
        "identify_redundant_faults": _make_switches(
            [
                ("-abort_limit", False, False, False, "int", (), "Optional override backtrack abort limit."),
                ("-report", False, False, False, "flag", (), "Include detailed list of proven RE/AU faults."),
            ]
        ),
        "report_aborted_faults": _make_switches(
            [
                ("-class", False, False, False, "enum", ("UC", "UO", "ALL"), "Filter aborted faults (UC, UO, or ALL)."),
            ]
        ),
        # --- Stage H Phase 56: Transition Delay ATPG (LOC & LOS) & SDC Masking ---
        "set_skewed_load": _make_switches(
            [
                ("state", True, False, False, "enum", ("on", "off"), "Enable Launch-on-Shift (LOS) transition ATPG."),
                ("-on", False, False, False, "flag", (), "Enable Launch-on-Shift (LOS)."),
                ("-off", False, False, False, "flag", (), "Disable Launch-on-Shift (use LOC)."),
            ]
        ),
        "get_skewed_load": _make_switches([]),
        "set_transition_holdpi": _make_switches(
            [
                ("state", True, False, False, "enum", ("on", "off"), "Hold primary inputs constant between V1 and V2."),
                ("-on", False, False, False, "flag", (), "Enable holdpi."),
                ("-off", False, False, False, "flag", (), "Disable holdpi."),
            ]
        ),
        "get_transition_holdpi": _make_switches([]),
        "get_atpg_transition_mode": _make_switches([]),
        "get_atpg_launch_capture_ratio": _make_switches([]),
        # --- Stage H Phase 57: Pattern Fill, Compaction, Ordering & N-Detect ---
        "set_atpg_fill": _make_switches(
            [
                ("mode", True, False, False, "enum", ("random", "x", "0", "1", "adjacent"), "X-fill policy."),
                ("-fill", False, False, False, "enum", ("random", "x", "0", "1", "adjacent"), "X-fill policy."),
                ("-seed", False, False, False, "int", (), "X-fill PRNG seed."),
            ]
        ),
        "get_atpg_x_fill_seed": _make_switches([]),
        "set_atpg_power_options": _make_switches(
            [
                ("-low_power", False, False, False, "enum", ("on", "off"), "Enable adjacent low-power X-fill."),
                ("-max_toggle", False, False, False, "float", (), "Target max shift toggle percentage (0..100)."),
            ]
        ),
        "get_atpg_power_options": _make_switches([]),
        "compress_patterns": _make_switches(
            [
                ("-effort", False, False, False, "enum", ("low", "medium", "high"), "Cube-merge search effort."),
                ("-reverse_sim", False, False, False, "enum", ("on", "off"), "Enable reverse-order fault simulation."),
                ("-static", False, False, False, "enum", ("on", "off"), "Enable static compatible-cube merging."),
                ("-dynamic", False, False, False, "enum", ("on", "off"), "Enable dynamic compaction mode."),
            ]
        ),
        "order_patterns": _make_switches(
            [
                ("metric", True, False, False, "enum", ("effectiveness", "power", "none"), "Ordering metric."),
                ("-metric", False, False, False, "enum", ("effectiveness", "power", "none"), "Ordering metric."),
            ]
        ),
        "set_multiple_detection": _make_switches(
            [
                ("count", True, False, False, "int", (), "N-detect target count per testable fault (1..64)."),
                ("-count", False, False, False, "int", (), "N-detect target count per testable fault."),
                ("-depth", False, False, False, "int", (), "Search diversification depth multiplier."),
            ]
        ),
        "get_multiple_detection": _make_switches([]),
        "get_atpg_n_detect_depth": _make_switches([]),
        "get_atpg_compaction_mode": _make_switches([]),
        "get_atpg_dynamic_compaction": _make_switches([]),
        "get_atpg_static_compaction": _make_switches([]),
        "get_atpg_reverse_sim": _make_switches([]),
        "get_atpg_pattern_order_metric": _make_switches([]),
        "get_atpg_merge_effort": _make_switches([]),
        # --- Stage H Phase 58: Testability Statistics & Fault Diagnostics ---
        "report_statistics": _make_switches(
            [
                ("detail_opt", True, False, False, "string", (), "Optional detail selector (e.g. DI)."),
                ("-Detailed_analysis", False, False, False, "flag", (), "Include granular sub-classes (AU.PC, AU.CC, AU.TC, DI, UC, UO)."),
                ("-DI", False, False, False, "flag", (), "Separate representative DS from collapsed equivalent DI counts."),
                ("-Hierarchy", False, False, False, "flag", (), "Include per-instance hierarchical coverage rollup."),
                ("-Clock_domains", False, False, False, "flag", (), "Include per-clock-domain coverage rollup."),
                ("-CSV", False, False, False, "flag", (), "Emit statistics in RFC-4180 CSV format."),
            ]
        ),
        "analyze_fault": _make_switches(
            [
                ("pin", True, True, False, "string", (), "Target hierarchical pin or gate path to diagnose."),
                ("-stuck", False, False, False, "string", (), "Target stuck-at polarity (0 or 1)."),
                ("-transition", False, False, False, "enum", ("rise", "fall", "str", "stf"), "Target transition polarity (rise or fall)."),
                ("-fault_id", False, False, False, "int", (), "Optional numeric fault_id to disambiguate duplicate pin paths."),
                ("-abort_limit", False, False, False, "int", (), "Backtrack budget for solver diagnostic probe."),
                ("-no_cones", False, False, False, "flag", (), "Suppress controllability/observability schematic cones."),
            ]
        ),
        # --- Stage I Phase 64: External Pattern Grading, Verification & Filtering ---
        "verify_patterns": _make_switches(
            [
                ("-ignore_errors", False, False, False, "flag", (), "Return verification report even on mismatch."),
                ("-no_cache", False, False, False, "flag", (), "Bypass startup verification cache."),
            ]
        ),
        "set_pattern_filtering": _make_switches(
            [
                ("range", True, False, False, "string", (), "Optional pattern range (start:end, start-end)."),
                ("-Range", False, False, False, "string", (), "Pattern range slice (start:end, start-end, start..end)."),
                ("-Begin", False, False, False, "int", (), "Inclusive starting pattern index."),
                ("-End", False, False, False, "int", (), "Inclusive ending pattern index."),
                ("-Sample", False, False, False, "int", (), "Sample every Nth pattern within range."),
                ("-pattern_sets", False, False, True, "string", (), "Select pattern sets (chain, scan, all)."),
                ("-pattern_type", False, False, False, "string", (), "Filter by PatternType value."),
                ("-reset", False, False, False, "flag", (), "Reset prior pattern filters before applying new options."),
            ]
        ),
        "get_pattern_filtering": _make_switches([]),
        "reset_pattern_filtering": _make_switches([]),
        # --- Stage J Phase 66: Native Verilog Testbench Runner ---
        "run_testbench_simulations": _make_switches(
            [
                ("file", True, False, False, "file", (), "Optional Verilog TB (.v) or .cfg file path."),
                ("-tb_file", False, False, False, "file", (), "Verilog TB (.v) or .cfg file path."),
                ("-parallel", False, False, False, "flag", (), "Run auto-emitted parallel testbench."),
                ("-serial", False, False, False, "flag", (), "Run auto-emitted serial testbench."),
                ("-both", False, False, False, "flag", (), "Run both parallel and serial testbenches."),
                ("-plusargs", False, False, False, "string", (), "Simulation plusargs string (+STARTPAT=..., etc.)."),
                ("-STARTPAT", False, False, False, "int", (), "First pattern_id to simulate."),
                ("-ENDPAT", False, False, False, "int", (), "Last pattern_id to simulate."),
                ("-CHAINTEST", False, False, False, "flag", (), "Simulate chain_test patterns only."),
                ("-SKIP_SETUP", False, False, False, "flag", (), "Skip setup preamble (+SKIP_SETUP=1)."),
                ("-END_AFTER_SETUP", False, False, False, "flag", (), "Exit right after setup phase (+END_AFTER_SETUP=1)."),
                ("-CONFIG", False, False, False, "file", (), "Override .cfg manifest (+CONFIG=file)."),
                ("-clock_monitor", False, False, False, "flag", (), "Enable runtime clock period & OCC monitor."),
                ("-parallel_monitor", False, False, False, "flag", (), "Enable per-shift internal scan cell monitor."),
                ("-shift_debug", False, False, False, "flag", (), "Emit per-shift scan vector debug traces."),
                ("-sdf", False, False, False, "file", (), "Optional IEEE 1497 SDF timing file."),
                ("-sdf_corner", False, False, False, "enum", ("min", "typ", "max"), "SDF timing corner selector."),
                ("-vcd", False, False, False, "flag", (), "Enable native IEEE 1364 VCD waveform dump (+define+VCD)."),
                ("-vcd_path", False, False, False, "file", (), "Optional destination VCD file path."),
            ]
        ),
        "check_testbench_simulations": _make_switches(
            [
                ("-report_status", False, False, False, "flag", (), "Report pass/fail summary without raising."),
                ("-get_status_dictionary", False, False, False, "flag", (), "Return JSON status dictionary."),
                ("-ignore_errors", False, False, False, "flag", (), "Return failure status without raising SIM-011."),
            ]
        ),
        "set_simulation_options": _make_switches(
            [
                ("-default_gate_delay_ps", False, False, False, "int", (), "Default gate propagation delay (ps)."),
                ("-default_seq_delay_ps", False, False, False, "int", (), "Default sequential clock-to-Q delay (ps)."),
                ("-max_mismatches", False, False, False, "int", (), "Maximum mismatch count before aborting."),
                ("-store_simulation_waveforms", False, False, False, "enum", ("on", "off"), "Enable/disable VCD dump."),
                ("-vcd_path", False, False, False, "file", (), "Destination VCD file path."),
                ("-plusargs", False, False, False, "string", (), "Default simulation plusargs string."),
                ("-clock_monitor", False, False, False, "enum", ("on", "off"), "Enable/disable clock period monitor."),
                ("-parallel_monitor", False, False, False, "enum", ("on", "off"), "Enable/disable parallel shift cell monitor."),
                ("-shift_debug", False, False, False, "enum", ("on", "off"), "Enable/disable per-shift scan debug tracing."),
                ("-clock_tolerance_pct", False, False, False, "float", (), "Allowed clock period tolerance percentage (default 1.0)."),
                ("-clock_monitor_cycles", False, False, False, "int", (), "Cycles monitored per clock (TESSENT_CLOCK_MONITOR_CYCLES)."),
            ]
        ),
        "get_simulation_options": _make_switches([]),
        "report_simulation_logs": _make_switches([]),
        # --- Stage J Phase 68: IEEE 1497 SDF Timing Back-Annotation ---
        "read_sdf": _make_switches(
            [
                ("file", True, False, False, "file", (), "Path to IEEE 1497 .sdf file."),
                ("-file", False, False, False, "file", (), "Path to IEEE 1497 .sdf file."),
                ("-corner", False, False, False, "enum", ("min", "typ", "max"), "Timing corner (min, typ, max)."),
                ("-disable_timing_checks", False, False, False, "flag", (), "Disable $setup/$hold violation checks."),
            ]
        ),
        "report_sdf": _make_switches([]),
        "delete_sdf": _make_switches([]),
        "set_sdf_options": _make_switches(
            [
                ("-corner", False, False, False, "enum", ("min", "typ", "max"), "Timing corner selector."),
                ("-timing_checks", False, False, False, "enum", ("on", "off"), "Enable/disable $setup/$hold checks."),
                ("-fail_on_violation", False, False, False, "enum", ("on", "off"), "Fail simulation on timing violations."),
            ]
        ),
        "get_sdf_options": _make_switches([]),
        "report_timing_violations": _make_switches([]),
        # --- Stage J Phase 69: Native VCD Waveform Generator & Streamer ---
        "set_vcd_options": _make_switches(
            [
                ("-timescale", False, False, False, "string", (), "VCD timescale unit (e.g. 1ps, 10ps, 100ps, 1ns)."),
                ("-include_ports", False, False, False, "enum", ("on", "off"), "Dump top-level DUT ports."),
                ("-include_clocks", False, False, False, "enum", ("on", "off"), "Dump clock nets."),
                ("-include_scan_chains", False, False, False, "enum", ("on", "off"), "Dump hierarchical scan chain cell Q nets."),
                ("-include_internal_nets", False, False, False, "enum", ("on", "off"), "Dump internal non-port circuit nets."),
                ("-include_tb_strobes", False, False, False, "enum", ("on", "off"), "Dump testbench compare/phase strobe channels."),
                ("-signal_filters", False, False, False, "string", (), "Glob filters for VCD signal selection."),
                ("-start_time_ps", False, False, False, "int", (), "Window start timestamp in ps."),
                ("-end_time_ps", False, False, False, "int", (), "Window end timestamp in ps."),
                ("-index_stride", False, False, False, "int", (), "Checkpoint index stride in timestamps."),
                ("-enable", False, False, False, "enum", ("on", "off"), "Enable/disable VCD dumping."),
                ("-file", False, False, False, "file", (), "Default VCD destination file path."),
            ]
        ),
        "get_vcd_options": _make_switches([]),
        "write_vcd": _make_switches(
            [
                ("file", True, False, False, "file", (), "Destination .vcd file path."),
                ("-file", False, False, False, "file", (), "Destination .vcd file path."),
                ("-timescale", False, False, False, "string", (), "VCD timescale unit."),
                ("-signals", False, False, False, "string", (), "Optional signal filter globs."),
                ("-start_time_ps", False, False, False, "int", (), "Optional start time (ps)."),
                ("-end_time_ps", False, False, False, "int", (), "Optional end time (ps)."),
                ("-include_internal", False, False, False, "flag", (), "Include internal circuit nets."),
            ]
        ),
        "compare_simulation_waveforms": _make_switches(
            [
                ("left_vcd", True, False, False, "file", (), "Reference/golden VCD file path."),
                ("right_vcd", True, False, False, "file", (), "Target/test VCD file path."),
                ("-left", False, False, False, "file", (), "Reference VCD file path."),
                ("-right", False, False, False, "file", (), "Target VCD file path."),
                ("-signals", False, False, False, "string", (), "Optional subset/glob of signals to compare."),
                ("-start_time_ps", False, False, False, "int", (), "Comparison start time (ps)."),
                ("-end_time_ps", False, False, False, "int", (), "Comparison end time (ps)."),
                ("-max_diffs", False, False, False, "int", (), "Maximum differences to collect."),
                ("-json", False, False, False, "flag", (), "Return comparison report as JSON."),
            ]
        ),
        "load_waveform_vcd": _make_switches(
            [
                ("file", True, False, False, "file", (), "Path to .vcd file."),
                ("-file", False, False, False, "file", (), "Path to .vcd file."),
            ]
        ),
        "add_waveform_signals": _make_switches(
            [
                ("signals", True, False, False, "string", (), "Signal names or globs to add."),
                ("-signals", False, False, False, "string", (), "Signal names or globs to add."),
            ]
        ),
        "remove_waveform_signals": _make_switches(
            [
                ("signals", True, False, False, "string", (), "Signal names or globs to remove."),
                ("-signals", False, False, False, "string", (), "Signal names or globs to remove."),
            ]
        ),
        "set_waveform_radix": _make_switches(
            [
                ("radix", True, False, False, "enum", ("hex", "bin", "dec", "signed"), "Display radix."),
                ("-radix", False, False, False, "enum", ("hex", "bin", "dec", "signed"), "Display radix."),
                ("signal", True, False, False, "string", (), "Optional target signal."),
                ("-signal", False, False, False, "string", (), "Optional target signal."),
            ]
        ),
        "jump_waveform_time": _make_switches(
            [
                ("time_ps", True, False, False, "int", (), "Target timestamp in ps."),
                ("-time_ps", False, False, False, "int", (), "Target timestamp in ps."),
                ("-window_ps", False, False, False, "int", (), "Slice window width in ps."),
                ("-json", False, False, False, "flag", (), "Return window slice as JSON."),
            ]
        ),
        "jump_waveform_mismatch": _make_switches(
            [
                ("-pattern_id", False, False, False, "int", (), "Optional failing pattern_id."),
                ("-window_ps", False, False, False, "int", (), "Slice window width in ps."),
                ("-json", False, False, False, "flag", (), "Return window slice as JSON."),
            ]
        ),
        "add_waveform_cursor": _make_switches(
            [
                ("time_ps", True, False, False, "int", (), "Cursor timestamp in ps."),
                ("-time_ps", False, False, False, "int", (), "Cursor timestamp in ps."),
                ("-name", False, False, False, "string", (), "Optional cursor label."),
            ]
        ),
        "clear_waveform_cursors": _make_switches([]),
        # --- Stage J Phase 70: Simulation Mismatch & Failure Diagnosis Analyzer ---
        "analyze_simulation_mismatches": _make_switches(
            [
                ("-max_cone_depth", False, False, False, "int", (), "Maximum backward cone depth."),
                ("-cycle_tolerance", False, False, False, "int", (), "Cycle tolerance window."),
                ("-max_suspects", False, False, False, "int", (), "Maximum ranked suspects."),
                ("-vcd", False, False, False, "file", (), "Optional VCD dump for state lookup."),
                ("-json", False, False, False, "flag", (), "Return diagnosis report as JSON."),
            ]
        ),
        "report_mismatch_sources": _make_switches(
            [
                ("-max_cone_depth", False, False, False, "int", (), "Maximum backward cone depth."),
                ("-vcd", False, False, False, "file", (), "Optional VCD dump for state lookup."),
                ("-json", False, False, False, "flag", (), "Return mismatch sources as JSON."),
            ]
        ),
        "write_failures": _make_switches(
            [
                ("file", True, False, False, "file", (), "Destination failure log file path."),
                ("-file", False, False, False, "file", (), "Destination failure log file path."),
            ]
        ),
        "read_failures": _make_switches(
            [
                ("file", True, False, False, "file", (), "Path to failure log file."),
                ("-file", False, False, False, "file", (), "Path to failure log file."),
            ]
        ),
        "diagnose_failures": _make_switches(
            [
                ("file", True, False, False, "file", (), "Optional failure log file path."),
                ("-file", False, False, False, "file", (), "Optional failure log file path."),
                ("-max_cone_depth", False, False, False, "int", (), "Maximum backward cone depth."),
                ("-vcd", False, False, False, "file", (), "Optional VCD dump for state lookup."),
                ("-json", False, False, False, "flag", (), "Return diagnosis report as JSON."),
            ]
        ),
        "write_diagnosis": _make_switches(
            [
                ("file", True, False, False, "file", (), "Destination diagnosis report path."),
                ("-file", False, False, False, "file", (), "Destination diagnosis report path."),
                ("-format", False, False, False, "enum", ("text", "json"), "Output format (text or json)."),
            ]
        ),
        "display_diagnosis_report": _make_switches(
            [
                ("-json", False, False, False, "flag", (), "Return diagnosis report as JSON."),
            ]
        ),
        "set_diagnosis_options": _make_switches(
            [
                ("-max_cone_depth", False, False, False, "int", (), "Maximum backward cone trace depth."),
                ("-cycle_tolerance", False, False, False, "int", (), "Cycle tolerance window."),
                ("-max_suspects", False, False, False, "int", (), "Maximum ranked suspects."),
                ("-include_vcd_trace", False, False, False, "enum", ("on", "off"), "Correlate VCD snapshots during analysis."),
            ]
        ),
        "get_diagnosis_options": _make_switches([]),
        "clear_diagnosis": _make_switches([]),
        # --- Stage K Phase 71: Modular DFT Plugin SDK & DftSpecification Dispatch ---
        "create_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
                ("-design_id", False, False, False, "string", (), "Target DFT design_id tag."),
                ("-sections", False, False, False, "string", (), "Optional plugin sections to include."),
                ("-plugins", False, False, False, "string", (), "Optional plugin IDs to scaffold."),
                ("-replace", False, False, False, "flag", (), "Replace existing DftSpecification."),
            ]
        ),
        "get_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
            ]
        ),
        "set_dft_specification_requirements": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
                ("-design_id", False, False, False, "string", (), "Target DFT design_id tag."),
                ("-reuse_existing_scan", False, False, False, "enum", ("on", "off"), "Reuse existing scan chains."),
                ("-use_default_edt_clock", False, False, False, "enum", ("on", "off"), "Use default EDT clock."),
                ("-property", False, False, False, "string", (), "Custom property name."),
                ("-value", False, False, False, "string", (), "Custom property value."),
            ]
        ),
        "validate_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
                ("-strict", False, False, False, "flag", (), "Reject unknown sections or properties."),
                ("-ignore_errors", False, False, False, "flag", (), "Return FAIL instead of raising CONS-004."),
            ]
        ),
        "report_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
            ]
        ),
        "write_dft_specification": _make_switches(
            [
                ("file", True, False, False, "file", (), "Destination .dft_spec file path."),
                ("-file", False, False, False, "file", (), "Destination .dft_spec file path."),
                ("-design", False, False, False, "string", (), "Target module/design name."),
                ("-replace", False, False, False, "flag", (), "Overwrite existing file."),
            ]
        ),
        "read_dft_specification": _make_switches(
            [
                ("file", True, False, False, "file", (), "Input .dft_spec file path."),
                ("-file", False, False, False, "file", (), "Input .dft_spec file path."),
                ("-replace", False, False, False, "flag", (), "Replace existing configuration trees."),
                ("-validate", False, False, False, "flag", (), "Validate loaded specification immediately."),
                ("-strict", False, False, False, "flag", (), "Strict validation mode."),
            ]
        ),
        "delete_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
            ]
        ),
        "process_dft_specification": _make_switches(
            [
                ("-design", False, False, False, "string", (), "Target module/design name."),
                ("-sections", False, False, False, "string", (), "Optional subset of sections to process."),
                ("-plugins", False, False, False, "string", (), "Optional subset of plugin IDs to process."),
                ("-strict", False, False, False, "flag", (), "Fail on unknown sections without registered plugin."),
                ("-no_replace", False, False, False, "flag", (), "Disallow overwriting existing TSDB instruments."),
                ("-json", False, False, False, "flag", (), "Return DftSpecificationReport as JSON."),
            ]
        ),
    }


CommandHandler = Callable[[ParsedCommandArgs], Any]


class CommandDispatcher:
    """Dispatches all 903 Tessent KB commands with prefix matching and mode/context checks."""

    def __init__(
        self,
        *,
        session: TessentSession | None = None,
        tcl: TclInterpreter | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        elaborator: DesignElaborationManager | None = None,
        synthesis_manager: SynthesisManager | None = None,
        strict_unimplemented: bool = False,
    ) -> None:
        self.session = session or TessentSession()
        if cell_registry is None:
            cell_registry = CellLibraryRegistry()
            register_liberty_parser(cell_registry)
            register_tcelllib_parser(cell_registry)
            register_verilog_cell_parser(cell_registry)
        self.cell_registry = cell_registry
        self.elaborator = elaborator or DesignElaborationManager(cell_registry=self.cell_registry)
        self.synthesis_manager = synthesis_manager or SynthesisManager()
        self.tsdb = TsdbManager(output_dir=self.session.tsdb_dir)
        self.checkpoints = CheckpointManager()
        self.config = ConfigManager()
        self.tcd = TcdManager()
        self.procfile = ProcfileManager()
        self.sdc = SdcManager()
        self.upf = UpfManager()
        self.scandef = ScanDefManager()
        self.paramfile = ParameterFileManager()
        self.patterns_spec = PatternsSpecManager()
        self.pattern_filter: Any = None
        self.pattern_verify_cache: dict[str, str] = {}
        self.last_tb_path: Any = None
        self.last_simulation_result: Any = None
        self.simulation_logs: list[str] = []
        self.sdf_document: Any = None
        self.waveform_state: Any = None
        self.loaded_failures: Any = None
        self.last_diagnosis_report: Any = None
        self.flattener = DesignFlattener(cell_registry=self.cell_registry)
        self.last_flattening_result: FlatteningResult | None = None
        self.learning_engine = StaticLearningEngine()
        self.last_learning_result: LearningResult | None = None
        self.drc_engine = DrcEngine(drc_kb=self.session.drc_kb)
        self.drc_engine.register_evaluator("G", evaluate_g_rules)
        self.drc_engine.register_evaluator("P", evaluate_p_rules)
        self.drc_engine.register_evaluator("T", evaluate_t_rules)
        self.drc_engine.register_evaluator("D", evaluate_d_rules)
        self.drc_engine.register_evaluator("C", evaluate_c_rules)
        self.drc_engine.register_evaluator("DFT_C", evaluate_dft_cs_rules)
        self.drc_engine.register_evaluator("DFT_S", lambda ctx: [])
        self.drc_engine.register_evaluator("S", evaluate_s_rules)
        self.drc_engine.register_evaluator("A", evaluate_a_rules)
        self.drc_engine.register_evaluator("ASSERT", evaluate_assert_rules)
        self.drc_engine.register_evaluator("E", evaluate_e_rules)
        self.drc_engine.register_evaluator("W", evaluate_w_rules)
        self.drc_engine.register_evaluator("V", evaluate_v_rules)
        self.drc_engine.register_evaluator("XB", evaluate_xb_rules)
        register_plugin_evaluators(self.drc_engine)
        self.drc_visualizer = DrcVisualizerBridge(drc_kb=self.session.drc_kb)
        self.gate_report_options = GateReportOptions()
        self.last_visualization_payload: DrcVisualizationPayload | None = None
        self.testability_fixer = TestabilityFixer()
        self.loop_analyzer = LoopAnalyzer()
        self.clock_gating_analyzer = ClockGatingAnalyzer()
        self.bidi_tristate_analyzer = BidiTristateAnalyzer()
        self.scan_planner = ScanChainPlanner()
        self.scan_inserter = ScanInserter()
        self.fault_manager = FaultManager()
        self.fault_simulator = BitParallelFaultSimulator()
        self.atpg_engine = AtpgEngine()
        self.last_loop_report: LoopAnalysisReport | None = None
        self.last_test_logic_result: TestabilityFixResult | None = None
        self.last_scan_plan: ScanPlanReport | None = None
        self.last_scan_insertion_result: ScanInsertionResult | None = None
        self.explicit_loop_breakers: list[str] = []
        self.explicit_icg_cells: list[str] = []
        self.explicit_bidi_pins: list[str] = []
        self.test_clock_explicit: bool = False
        self.last_drc_report: DrcRunReport | None = None
        self.waived_drc_occurrences: set[str] = set()
        self.atpg_analysis_rules: set[str] = set()
        self.last_analyzed_violation: DrcViolation | None = None
        self.last_scannability_report: ScannabilityReport | None = None
        self.scan_segments: dict[str, ScanSegmentSpec] = {}
        self.scan_chain_orders: dict[str, list[str]] = {}
        self.last_trace_result: ScanTraceResult | None = None
        self.input_constraints: dict[str, str] = {}
        self.cell_constraints: dict[str, str] = {}
        self.atpg_constraints: list[AtpgConstraintSpec] = []
        self.tied_signals: dict[str, str] = {}
        self.attributes = AttributeRegistry()
        self.collections = CollectionManager(
            session=self.session,
            cell_registry=self.cell_registry,
            attributes=self.attributes,
        )
        self.netlist_editor = NetlistEditor(
            session=self.session,
            cell_registry=self.cell_registry,
            collections=self.collections,
            attributes=self.attributes,
        )
        self.strict_unimplemented = strict_unimplemented
        self.dofile_abort_on_error: bool = True
        self.tcl = tcl or TclInterpreter(session=self.session)
        self.tcl.unknown_handler = self.dispatch_argv

        self._supplemental_switches = _default_supplemental_switches()
        self._dynamic_specs: dict[str, CommandSpec] = {}
        self._handlers: dict[str, CommandHandler] = {}
        self.plugin_registry = DftPluginRegistry()
        self.last_dft_spec_report: Any = None
        self._user_aliases: dict[str, list[str]] = {}
        self._register_builtin_handlers()
        register_builtin_dft_plugins(self)
        self.visualizer_bridge = VisualizerBridge(self)
        register_visualizer_commands(self)
        self.tcl.register_command("get_dft_signal", self._tcl_get_dft_signal)
        self.tcl.register_command("quit", self._tcl_quit)

        # Override Tcl placeholders whose canonical behavior belongs to Tessent CommandDispatcher
        for bridged in (
            "dofile",
            "set_dofile_abort",
            "catch_output",
            "history",
            "help",
            "echo",
            "setenv",
            "unsetenv",
            "printenv",
            "set_tcl_shell_options",
            "alias",
            "unalias",
        ):
            self.tcl.register_command(
                bridged, lambda args, _c=bridged: self.dispatch_argv([_c, *args])
            )

    @property
    def commands_kb(self):
        return self.session.commands_kb

    def register_handler(
        self,
        command_name: str,
        handler: CommandHandler,
        *,
        switches: Sequence[SwitchSpec] | None = None,
    ) -> None:
        canon = self.commands_kb.resolve_command(command_name, allow_prefix=False).name.lower()
        self._handlers[canon] = handler
        if switches is not None:
            self._supplemental_switches[canon] = tuple(switches)

    def register_plugin(self, plugin: DftPlugin, *, replace: bool = False) -> DftPlugin:
        """Dynamically attach a ``DftPlugin`` (commands, DRCs, schemas, TSDB dispatch)."""
        return register_plugin_on_dispatcher(self, plugin, replace=replace)

    # ------------------------------------------------------------------
    # Resolution, Switch Parsing & Dispatch
    # ------------------------------------------------------------------

    def resolve_and_validate(self, command_token: str) -> CommandSpec:
        """Resolve exact/abbreviated command token and enforce active context/mode."""
        allow_prefix = self.tcl.options.minimum_command_typing
        low_tok = command_token.lower()
        if low_tok in self._dynamic_specs:
            spec = self._dynamic_specs[low_tok]
        elif low_tok == "reset_pattern_filtering" or (
            allow_prefix
            and "reset_pattern_filtering".startswith(low_tok)
            and low_tok.startswith("reset_pattern_")
        ):
            spec = CommandSpec(
                name="reset_pattern_filtering",
                chapter="Ch.5",
                category="patterns",
                min_prefix="reset_pattern_f",
                aliases=(),
                contexts=("patterns -scan", "patterns"),
                modes=("setup", "analysis", "insertion"),
                summary="Clears active pattern filtering criteria.",
                usage="reset_pattern_filtering",
                switches=(),
            )
        else:
            try:
                spec = self.commands_kb.resolve_command(command_token, allow_prefix=allow_prefix)
            except TessentCommandError as exc:
                if allow_prefix and self._dynamic_specs:
                    matches = [s for n, s in self._dynamic_specs.items() if n.startswith(low_tok)]
                    if len(matches) == 1:
                        spec = matches[0]
                    elif len(matches) > 1:
                        raise TessentCommandError(
                            f"Ambiguous plugin command prefix '{command_token}': matches {', '.join(m.name for m in matches)}.",
                            code="CMD-002",
                        ) from exc
                    else:
                        raise
                else:
                    raise
        if not self.session.context.matches_allowed(spec.contexts):
            raise TessentContextError(
                f"Command '{spec.name}' is not allowed in context '{self.session.context.context_string}'.",
                code="CTX-001",
                hint=f"Valid contexts: {', '.join(spec.contexts)}",
            )
        if self.session.system_mode.value not in spec.modes:
            raise TessentModeError(
                f"Command '{spec.name}' is not allowed in {self.session.prompt} mode.",
                code="MODE-001",
                hint=f"Valid modes: {', '.join(m.upper() for m in spec.modes)}",
            )
        return spec

    def parse_args(self, spec: CommandSpec, raw_args: Sequence[str]) -> ParsedCommandArgs:
        """Parse switches and positional tokens against ``spec`` (or supplemental schema)."""
        effective_switches = self._supplemental_switches.get(spec.name.lower(), spec.switches)
        allow_prefix = self.tcl.options.minimum_command_typing

        # If KB command has no switch schema yet and no supplemental schema is registered,
        # record dashed switches & positional arguments flexibly without rejecting valid KB calls.
        if not effective_switches:
            opts: dict[str, Any] = {}
            pos: list[str] = []
            i = 0
            while i < len(raw_args):
                tok = raw_args[i]
                if tok.startswith("-") and len(tok) > 1 and tok != "--":
                    if i + 1 < len(raw_args) and not raw_args[i + 1].startswith("-"):
                        opts[tok] = raw_args[i + 1]
                        i += 2
                    else:
                        opts[tok] = True
                        i += 1
                else:
                    pos.append(tok)
                    i += 1
            return ParsedCommandArgs(
                command=spec,
                options=opts,
                positionals=tuple(pos),
                raw_argv=(spec.name, *raw_args),
            )

        effective_spec = CommandSpec(
            name=spec.name,
            chapter=spec.chapter,
            category=spec.category,
            min_prefix=spec.min_prefix,
            aliases=spec.aliases,
            contexts=spec.contexts,
            modes=spec.modes,
            summary=spec.summary,
            usage=spec.usage,
            switches=effective_switches,
        )
        pos_specs = [sw for sw in effective_switches if sw.positional]
        named_specs = {sw.name: sw for sw in effective_switches if not sw.positional}

        parsed_opts: dict[str, Any] = {}
        raw_pos: list[str] = []
        i = 0
        stop_switches = False
        while i < len(raw_args):
            tok = raw_args[i]
            if not stop_switches and tok == "--":
                stop_switches = True
                i += 1
                continue
            if (
                not stop_switches
                and tok.startswith("-")
                and len(tok) > 1
                and not tok[1:].isdigit()
            ):
                sw = self.commands_kb.resolve_switch(
                    effective_spec, tok, allow_prefix=allow_prefix
                )
                if sw.name in parsed_opts and not sw.repeatable:
                    raise TessentCommandError(
                        f"Switch '{sw.name}' specified multiple times for '{spec.name}'.",
                        code="CMD-007",
                    )
                if sw.value_type == "flag":
                    parsed_opts[sw.name] = True
                    i += 1
                else:
                    if i + 1 >= len(raw_args):
                        raise TessentCommandError(
                            f"Switch '{sw.name}' requires an argument for '{spec.name}'.",
                            code="CMD-005",
                        )
                    coerced = coerce_switch_value(sw, raw_args[i + 1])
                    if sw.repeatable:
                        prev = parsed_opts.get(sw.name, [])
                        prev.append(coerced)
                        parsed_opts[sw.name] = prev
                    else:
                        parsed_opts[sw.name] = coerced
                    i += 2
            else:
                raw_pos.append(tok)
                i += 1

        # Bind positional arguments onto SwitchSpec positionals
        pos_cursor = 0
        for psw in pos_specs:
            if pos_cursor >= len(raw_pos):
                if psw.required:
                    raise TessentCommandError(
                        f"Missing required argument '{psw.name}' for '{spec.name}'.",
                        code="CMD-006",
                        hint=f"Usage: {spec.usage}",
                    )
                continue
            if psw.repeatable:
                vals = [coerce_switch_value(psw, t) for t in raw_pos[pos_cursor:]]
                parsed_opts[psw.name] = vals
                pos_cursor = len(raw_pos)
            else:
                parsed_opts[psw.name] = coerce_switch_value(psw, raw_pos[pos_cursor])
                pos_cursor += 1

        if pos_cursor < len(raw_pos) and pos_specs:
            raise TessentCommandError(
                f"Unexpected extra positional arguments {raw_pos[pos_cursor:]} for '{spec.name}'.",
                code="CMD-006",
                hint=f"Usage: {spec.usage}",
            )

        for nsw in named_specs.values():
            if nsw.required and nsw.name not in parsed_opts:
                raise TessentCommandError(
                    f"Missing required switch '{nsw.name}' for '{spec.name}'.",
                    code="CMD-006",
                    hint=f"Usage: {spec.usage}",
                )

        return ParsedCommandArgs(
            command=spec,
            options=parsed_opts,
            positionals=tuple(raw_pos),
            raw_argv=(spec.name, *raw_args),
        )

    def dispatch_argv(self, argv: Sequence[str]) -> str:
        """Resolve, validate, and execute one Tessent command invocation."""
        if not argv:
            return ""
        cmd_tok = argv[0]
        rest = list(argv[1:])

        if cmd_tok.lower() in self._user_aliases:
            expanded = [*self._user_aliases[cmd_tok.lower()], *rest]
            cmd_tok, rest = expanded[0], expanded[1:]

        spec = self.resolve_and_validate(cmd_tok)
        parsed = self.parse_args(spec, rest)

        handler = self._handlers.get(spec.name.lower())
        if handler is not None:
            res = handler(parsed)
            res_str = "" if res is None else str(res)
            if spec.name.lower() not in ("get_visualizer_status", "get_visualizer_preferences", "get_visualizer_selection", "list_visualizer_windows", "open_visualizer", "close_visualizer", "open_visualizer_window", "close_visualizer_window", "set_visualizer_preferences", "select_visualizer_objects", "clear_visualizer_selection", "defer_schematic_updates", "refresh_visualizer", "set_gate_level"):
                self.visualizer_bridge.notify_command_executed(spec.name, argv, res_str)
            return res_str

        if self.strict_unimplemented:
            raise TessentCommandError(
                f"Command '{spec.name}' validated ({spec.category}) but has no runtime handler registered yet.",
                code="CMD-501",
            )
        self.session.transcript.log_note(
            f"Validated command '{spec.name}' [{self.session.context.full_display} | {self.session.prompt}]."
        )
        return ""
    def dispatch(self, command_line: str) -> str:
        """Execute a Tcl/Tessent command line or script string via ``TclInterpreter``."""
        return self.tcl.eval(command_line)

    # ------------------------------------------------------------------
    # Built-in Dispatcher Handlers (Stages A, B, C & Shell)
    # ------------------------------------------------------------------

    def _register_builtin_handlers(self) -> None:
        # Session, Context, Mode & Shell Controls
        self._handlers["set_context"] = self._h_set_context
        self._handlers["set_system_mode"] = self._h_set_system_mode
        self._handlers["reset_design"] = self._h_reset_design
        self._handlers["delete_design"] = self._h_delete_design
        self._handlers["set_tcl_shell_options"] = self._h_set_tcl_shell_options
        self._handlers["set_dofile_abort"] = self._h_set_dofile_abort
        self._handlers["dofile"] = self._h_dofile
        self._handlers["catch_output"] = self._h_catch_output
        self._handlers["history"] = self._h_history
        self._handlers["help"] = self._h_help
        self._handlers["echo"] = self._h_echo
        self._handlers["setenv"] = self._h_setenv
        self._handlers["unsetenv"] = self._h_unsetenv
        self._handlers["printenv"] = self._h_printenv
        self._handlers["alias"] = self._h_alias
        self._handlers["unalias"] = self._h_unalias
        self._handlers["set_logfile_handling"] = self._h_set_logfile_handling
        self._handlers["set_screen_display"] = self._h_set_screen_display
        self._handlers["set_drc_handling"] = self._h_set_drc_handling
        self._handlers["report_drc_rules"] = self._h_report_drc_rules

        # Stage B Cell Library Commands
        self._handlers["read_cell_library"] = self._h_read_cell_library
        self._handlers["read_liberty"] = self._h_read_liberty
        self._handlers["delete_cell_library"] = self._h_delete_cell_library
        self._handlers["write_cell_library"] = self._h_write_cell_library
        self._handlers["report_cell_models"] = self._h_report_cell_models
        self._handlers["report_dft_cell_selection_mapping"] = (
            lambda p: self.cell_registry.report_dft_cell_selection_mapping()
        )

        # Stage C Elaboration & Synthesis Commands
        self._handlers["read_verilog"] = self._h_read_verilog
        self._handlers["set_current_design"] = self._h_set_current_design
        self._handlers["set_design_include_directories"] = self._h_set_include_dirs
        self._handlers["set_design_macros"] = self._h_set_macros
        self._handlers["set_logical_design_libraries"] = self._h_set_logical_libs
        self._handlers["add_black_boxes"] = self._h_add_black_boxes
        self._handlers["delete_black_boxes"] = self._h_delete_black_boxes
        self._handlers["report_current_design"] = lambda p: self.elaborator.report_current_design()
        self._handlers["report_modules"] = lambda p: self.elaborator.report_modules(
            pattern=p.get("pattern")
        )
        self._handlers["report_black_boxes"] = lambda p: self.elaborator.report_black_boxes()
        self._handlers["report_design_sources"] = lambda p: self.elaborator.report_design_sources()
        self._handlers["run_synthesis"] = self._h_run_synthesis
        self._handlers["check_synthesis"] = self._h_check_synthesis
        self._handlers["report_synthesis_log"] = lambda p: self.synthesis_manager.report_synthesis_log()
        self._handlers["write_rtl_synthesis_report"] = (
            lambda p: self.synthesis_manager.write_rtl_synthesis_report(
                p.positionals[0] if p.positionals else None
            )
        )

        # Stage D Phase 24 Collection & Query Handlers
        self._handlers["get_modules"] = self._h_get_modules
        self._handlers["get_instances"] = self._h_get_instances
        self._handlers["get_cells"] = self._h_get_cells
        self._handlers["get_pins"] = self._h_get_pins
        self._handlers["get_ports"] = self._h_get_ports
        self._handlers["get_nets"] = self._h_get_nets
        self._handlers["get_gate_pins"] = self._h_get_gate_pins
        self._handlers["get_fanins"] = self._h_get_fanins
        self._handlers["get_fanouts"] = self._h_get_fanouts
        self._handlers["get_clocks"] = self._h_get_clocks
        self._handlers["get_scan_elements"] = self._h_get_scan_elements
        self._handlers["filter_collection"] = self._h_filter_collection
        self._handlers["foreach_in_collection"] = self._h_foreach_in_collection
        self._handlers["add_to_collection"] = self._h_add_to_collection
        self._handlers["remove_from_collection"] = self._h_remove_from_collection
        self._handlers["sort_collection"] = self._h_sort_collection
        self._handlers["sizeof_collection"] = lambda p: str(
            self.collections.sizeof_collection(p.get("collection"))
        )
        self._handlers["index_collection"] = lambda p: self.collections.index_collection(
            p.get("collection"), int(p.get("index"))
        ).handle
        self._handlers["range_collection"] = self._h_range_collection
        self._handlers["compare_collections"] = lambda p: str(
            self.collections.compare_collections(
                p.get("collection1"),
                p.get("collection2"),
                order_dependent=p.flag("-order_dependent"),
            )
        )
        self._handlers["copy_collection"] = lambda p: self.collections.copy_collection(
            p.get("collection")
        ).handle
        self._handlers["get_name_list"] = lambda p: format_tcl_list(
            self.collections.get_name_list(p.get("collection"))
        )
        self._handlers["get_single_name"] = lambda p: self.collections.get_single_name(
            p.get("collection")
        )
        self._handlers["is_collection"] = lambda p: (
            "1" if self.collections.registry.is_collection_handle(p.get("collection")) else "0"
        )
        self._handlers["collection_to_list"] = lambda p: format_tcl_list(
            self.collections.get_name_list(p.get("collection"))
        )
        self._handlers["intersect_collections"] = lambda p: self.collections.intersect_collections(
            p.get("collection1"), p.get("collection2")
        ).handle
        self._handlers["subtract_collections"] = lambda p: self.collections.subtract_collections(
            p.get("collection1"), p.get("collection2")
        ).handle
        self._handlers["union_collections"] = lambda p: self.collections.union_collections(
            *p.get("collections", ())
        ).handle
        self._handlers["unique_collection"] = lambda p: self.collections.unique_collection(
            p.get("collection")
        ).handle
        self._handlers["report_collection"] = lambda p: self.collections.report_collection(
            p.get("collection")
        )

        # Stage D Phase 25 Attribute Handlers
        self._handlers["register_attribute"] = self._h_register_attribute
        self._handlers["get_registered_attributes"] = self._h_get_registered_attributes
        self._handlers["set_attribute_value"] = self._h_set_attribute_value
        self._handlers["get_attribute_value_list"] = self._h_get_attribute_value_list
        self._handlers["get_single_attribute_value"] = self._h_get_single_attribute_value
        self._handlers["reset_attribute_value"] = self._h_reset_attribute_value
        self._handlers["delete_attribute"] = self._h_delete_attribute
        self._handlers["copy_attributes"] = self._h_copy_attributes
        self._handlers["check_attribute_value"] = self._h_check_attribute_value
        self._handlers["set_attribute_inheritance"] = self._h_set_attribute_inheritance
        self._handlers["get_attribute_inheritance"] = self._h_get_attribute_inheritance
        self._handlers["report_attributes"] = self._h_report_attributes
        self._handlers["get_attributed_objects"] = self._h_get_attributed_objects
        self._handlers["write_attributes"] = lambda p: str(
            self.attributes.write_attributes(p.get("output_file"))
        )
        self._handlers["read_attributes"] = lambda p: str(
            self.attributes.read_attributes(p.get("input_file"))
        )
        for kind_name in ("module", "instance", "pin", "port", "net"):
            self._handlers[f"set_{kind_name}_attribute"] = (
                lambda p, _k=kind_name: self._h_set_attribute_value(p, default_kind=_k)
            )
            self._handlers[f"get_{kind_name}_attribute"] = (
                lambda p, _k=kind_name: self._h_get_single_attribute_value(p, default_kind=_k)
            )
        self._handlers["set_dont_touch"] = self._h_set_dont_touch
        self._handlers["reset_dont_touch"] = self._h_reset_dont_touch
        self._handlers["get_dont_touch"] = self._h_get_dont_touch

        # Stage D Phase 25 INSERTION Netlist Edit Handlers
        self._handlers["create_module"] = lambda p: self.netlist_editor.create_module(
            p.get("module_name"), blackbox=p.flag("-blackbox"), replace=p.flag("-replace")
        )
        self._handlers["delete_module"] = lambda p: self.netlist_editor.delete_module(
            p.get("module_name"), force=p.flag("-force")
        )
        self._handlers["create_port"] = lambda p: format_tcl_list(
            self.netlist_editor.create_port(
                p.get("port_names"),
                direction=p.get("-direction", "input"),
                msb=p.get("-msb"),
                lsb=p.get("-lsb"),
                is_signed=p.flag("-signed"),
                module_name=p.get("-module"),
            )
        )
        self._handlers["delete_port"] = lambda p: format_tcl_list(
            self.netlist_editor.delete_port(p.get("ports"), module_name=p.get("-module"))
        )
        self._handlers["create_net"] = lambda p: format_tcl_list(
            self.netlist_editor.create_net(
                p.get("net_names"),
                msb=p.get("-msb"),
                lsb=p.get("-lsb"),
                module_name=p.get("-module"),
            )
        )
        self._handlers["delete_net"] = lambda p: format_tcl_list(
            self.netlist_editor.delete_net(p.get("nets"), module_name=p.get("-module"))
        )
        self._handlers["create_pin"] = lambda p: format_tcl_list(
            self.netlist_editor.create_pin(
                p.get("pin_paths"),
                direction=p.get("-direction", "input"),
                msb=p.get("-msb"),
                lsb=p.get("-lsb"),
            )
        )
        self._handlers["delete_pin"] = lambda p: format_tcl_list(
            self.netlist_editor.delete_pin(p.get("pin_paths"))
        )
        self._handlers["create_instance"] = self._h_create_instance
        self._handlers["delete_instance"] = lambda p: format_tcl_list(
            self.netlist_editor.delete_instance(
                p.get("instances"), module_name=p.get("-module")
            )
        )
        self._handlers["create_connections"] = self._h_create_connections
        self._handlers["disconnect_pin"] = lambda p: format_tcl_list(
            self.netlist_editor.disconnect_pin(p.get("pins"))
        )
        self._handlers["delete_connections"] = lambda p: format_tcl_list(
            self.netlist_editor.delete_connections(p.get("refs"))
        )
        self._handlers["move_connections"] = lambda p: str(
            self.netlist_editor.move_connections(p.get("-from"), p.get("-to"))
        )
        self._handlers["intercept_connection"] = lambda p: self.netlist_editor.intercept_connection(
            p.get("target_pin"),
            cell_name=p.get("-cell"),
            instance_name=p.get("-instance"),
            input_pin=p.get("-input_pin", "A"),
            output_pin=p.get("-output_pin", "Y"),
            net_name=p.get("-net"),
        )
        self._handlers["insert_buffer"] = lambda p: format_tcl_list(
            self.netlist_editor.insert_buffer(
                p.get("pins"),
                cell_name=p.get("-cell", "GEN_BUF"),
                instance_prefix=p.get("-instance_prefix", "u_buf_"),
                net_prefix=p.get("-net_prefix", "n_buf_"),
            )
        )
        self._handlers["replace_instances"] = self._h_replace_instances
        self._handlers["uniquify_instances"] = lambda p: format_tcl_list(
            self.netlist_editor.uniquify_instances(
                p.get("targets"), prefix=p.get("-prefix", "")
            )
        )
        self._handlers["rename_module"] = lambda p: self.netlist_editor.rename_module(
            p.get("old_name"), p.get("new_name")
        )
        self._handlers["rename_instance"] = lambda p: self.netlist_editor.rename_instance(
            p.get("old_name"), p.get("new_name")
        )
        self._handlers["rename_net"] = lambda p: self.netlist_editor.rename_net(
            p.get("old_name"), p.get("new_name")
        )
        self._handlers["rename_pin"] = lambda p: self.netlist_editor.rename_pin(
            p.get("old_name"), p.get("new_name")
        )
        self._handlers["rename_port"] = lambda p: self.netlist_editor.rename_port(
            p.get("old_name"), p.get("new_name")
        )
        self._handlers["rename"] = self._h_rename_generic
        self._handlers["connect_hierarchy_pins"] = lambda p: self.netlist_editor.create_connections(
            p.get("inst_pin"), p.get("net_name")
        )
        self._handlers["validate_netlist_connectivity"] = (
            lambda p: self.netlist_editor.validate_netlist_connectivity().format_report()
        )
        # Stage D Phase 26 Verilog Decompiler
        self._handlers["write_design"] = self._h_write_design

        # Stage D Phase 27 TSDB Engine
        self._handlers["set_tsdb_output_directory"] = self._h_set_tsdb_output_dir
        self._handlers["get_tsdb_output_directory"] = lambda p: str(self._sync_tsdb().get_tsdb_output_directory())
        self._handlers["set_tsdb_search_directories"] = self._h_set_tsdb_search_dirs
        self._handlers["get_tsdb_search_directories"] = lambda p: format_tcl_list(
            [str(d) for d in self._sync_tsdb().get_tsdb_search_directories()]
        )
        self._handlers["open_tsdb"] = lambda p: str(
            self._sync_tsdb().open_tsdb(p.get("directory"), read_only=p.flag("-read_only"))
        )
        self._handlers["close_tsdb"] = lambda p: format_tcl_list(
            [str(d) for d in self._sync_tsdb().close_tsdb(p.get("directory"))]
        )
        self._handlers["get_tsdb_info"] = self._h_get_tsdb_info
        self._handlers["get_tsdb_list"] = self._h_get_tsdb_list
        self._handlers["get_tsdb_design_info"] = lambda p: self._h_get_tsdb_info(p, fixed_kind="dft_inserted_design")
        self._handlers["get_tsdb_instrument_info"] = lambda p: self._h_get_tsdb_info(p, fixed_kind="instrument")
        self._handlers["get_tsdb_pattern_info"] = lambda p: self._h_get_tsdb_info(p, fixed_kind="patterns")
        self._handlers["get_tsdb_logic_test_core_info"] = lambda p: self._h_get_tsdb_info(p, fixed_kind="logic_test_core")
        self._handlers["read_design"] = self._h_read_design
        self._handlers["write_tsdb_data"] = self._h_write_tsdb_data
        self._handlers["clean_tsdb"] = lambda p: format_tcl_list(
            [
                str(x)
                for x in self._sync_tsdb().clean_tsdb(
                    design_name=p.get("-design_name"),
                    design_id=p.get("-design_id"),
                    remove_temp_only=p.flag("-temp_only"),
                )
            ]
        )
        self._handlers["delete_tsdb_data"] = lambda p: format_tcl_list(
            [
                str(x)
                for x in self._sync_tsdb().delete_tsdb_data(
                    design_name=p.get("-design_name"),
                    design_id=p.get("-design_id"),
                    kind=p.get("-type"),
                )
            ]
        )
        self._handlers["copy_tsdb_design"] = lambda p: str(
            self._sync_tsdb().copy_tsdb_design(
                p.get("design_name"),
                source_id=p.get("-source_id"),
                target_id=p.get("-target_id"),
                replace=p.flag("-replace"),
            )
        )
        self._handlers["set_tsdb_cleanup_options"] = lambda p: str(
            self._sync_tsdb().set_tsdb_cleanup_options(
                stale_cleanup=p.get("-stale_cleanup"),
                conflict_policy=p.get("-conflict_policy"),
            ).conflict_policy
        )
        self._handlers["verify_tsdb"] = self._h_verify_tsdb
        self._handlers["report_tsdb"] = lambda p: self._sync_tsdb().report_tsdb(
            design_name=p.get("-design_name")
        )

        # Stage D Phase 28 Checkpointing & Session Exit
        self._handlers["write_flat_model"] = self._h_write_flat_model
        self._handlers["read_flat_model"] = self._h_read_flat_model
        self._handlers["report_flat_model"] = self._h_report_flat_model
        self._handlers["set_checkpointing_options"] = self._h_set_checkpointing_options
        self._handlers["write_design_checkpoint"] = self._h_write_design_checkpoint
        self._handlers["read_design_checkpoint"] = self._h_restore_design
        self._handlers["restore_design"] = self._h_restore_design
        self._handlers["exit"] = self._h_exit

        # Stage E Phase 29 Configuration Data Engine
        self._handlers["read_config_data"] = self._h_read_config_data
        self._handlers["write_config_data"] = self._h_write_config_data
        self._handlers["report_config_data"] = self._h_report_config_data
        self._handlers["display_specification"] = lambda p: self._h_report_config_data(p)
        self._handlers["report_config_syntax"] = lambda p: self.config.schemas.report_syntax(
            p.get("wrapper")
        )
        self._handlers["check_config_data"] = self._h_validate_config_data
        self._handlers["validate_config_data"] = self._h_validate_config_data
        self._handlers["get_config_elements"] = self._h_get_config_elements
        self._handlers["get_config_element_names"] = self._h_get_config_elements
        self._handlers["get_config_value"] = self._h_get_config_value
        self._handlers["set_config_value"] = self._h_set_config_value
        self._handlers["add_config_element"] = self._h_add_config_element
        self._handlers["delete_config_element"] = lambda p: self.config.delete_config_element(
            p.get("element")
        )
        self._handlers["move_config_element"] = lambda p: self.config.move_config_element(
            p.get("source"), p.get("-to"), new_id=p.get("-new_id")
        )
        self._handlers["copy_config_element"] = lambda p: self.config.copy_config_element(
            p.get("source"), p.get("-to"), new_id=p.get("-new_id")
        )
        self._handlers["read_defaults_specification"] = self._h_read_defaults_spec
        self._handlers["write_defaults_specification"] = lambda p: self.config.write_defaults_specification(
            p.get("output_file"), replace=p.flag("-replace")
        )
        self._handlers["report_defaults_specification"] = lambda p: format_config_trees(
            self.config.defaults_roots
        )

        # Stage E Phase 30 TCD / ScanMode Engine
        self._handlers["read_core_descriptions"] = self._h_read_core_descriptions
        self._handlers["merge_core_descriptions"] = self._h_merge_core_descriptions
        self._handlers["write_core_description"] = self._h_write_core_description
        self._handlers["verify_tcd_scan"] = self._h_verify_tcd_scan
        self._handlers["validate_tcd"] = self._h_verify_tcd_scan
        self._handlers["import_scan_mode"] = self._h_import_scan_mode
        self._handlers["create_core_description"] = self._h_extract_or_create_tcd
        self._handlers["extract_core_description"] = self._h_extract_or_create_tcd
        self._handlers["delete_core_descriptions"] = self._h_delete_core_descriptions
        self._handlers["get_core_descriptions"] = lambda p: format_tcl_list(
            [k for k in sorted(self.tcd.cores) if not p.get("core") or k == p.get("core")]
        )
        self._handlers["report_core_descriptions"] = lambda p: self.tcd.format_summary(p.get("core"))
        self._handlers["report_tcd_clocks"] = self._h_report_tcd_clocks
        self._handlers["report_tcd_modes"] = self._h_report_tcd_modes
        self._handlers["report_tcd_scan_chains"] = self._h_report_tcd_chains
        self._handlers["set_tcd_options"] = lambda p: str(
            self.tcd.set_options(
                auto_verify=p.get("-auto_verify"),
                default_module_type=p.get("-default_module_type"),
            )
        )
        self._handlers["get_tcd_options"] = lambda p: format_tcl_list(
            [f"{k}={v}" for k, v in sorted(self.tcd.options.items())]
        )
        self._handlers["add_scan_mode"] = self._h_add_scan_mode
        self._handlers["delete_scan_mode"] = self._h_delete_scan_mode
        self._handlers["get_scan_modes"] = lambda p: format_tcl_list(sorted(self.session.scan_modes.keys()))
        self._handlers["report_scan_modes"] = self._h_report_scan_modes

        # Phase 31: Test Procedure (.testproc) & Timing
        self._handlers["read_procfile"] = self._h_read_procfile
        self._handlers["write_procfile"] = self._h_write_procfile
        self._handlers["validate_procfile"] = self._h_validate_procfile
        self._handlers["check_testproc_timing"] = self._h_validate_procfile
        self._handlers["add_timeplate"] = self._h_add_timeplate
        self._handlers["report_timeplates"] = self._h_report_timeplates
        self._handlers["set_timeplate_options"] = lambda p: self._h_set_proc_option(
            "default_period", p.get("-default_period")
        )
        self._handlers["get_timeplate_options"] = lambda p: str(
            self.procfile.document.options.get("default_period", 100.0)
        )
        self._handlers["add_procedure"] = self._h_add_procedure
        self._handlers["delete_procedures"] = self._h_delete_procedures
        self._handlers["report_procedures"] = self._h_report_procedures
        self._handlers["set_capture_procedure"] = self._h_set_capture_procedure
        self._handlers["report_capture_procedures"] = self._h_report_capture_procedures
        self._handlers["add_capture_constraints"] = self._h_add_capture_constraints
        self._handlers["delete_capture_constraints"] = self._h_delete_capture_constraints
        self._handlers["add_shift_constraints"] = self._h_add_shift_constraints
        self._handlers["delete_shift_constraints"] = self._h_delete_shift_constraints
        self._handlers["add_test_setup_sequences"] = self._h_add_test_setup_sequences
        self._handlers["delete_test_setup_sequences"] = self._h_delete_test_setup_sequences
        self._handlers["set_atpg_timing_options"] = lambda p: self._h_set_proc_option(
            "atpg_timing_mode", p.get("-mode")
        )
        self._handlers["get_atpg_timing_options"] = lambda p: str(
            self.procfile.document.options.get("atpg_timing_mode", "standard")
        )
        self._handlers["set_external_capture_options"] = self._h_set_external_capture_options
        self._handlers["get_external_capture_options"] = self._h_get_external_capture_options
        self._handlers["get_atpg_launch_capture_ratio"] = lambda p: str(
            self.procfile.document.options.get("launch_capture_ratio", 1)
        )
        self._handlers["set_occ_capture_cycles"] = lambda p: self._h_set_proc_option(
            "occ_capture_cycles", p.get("cycles")
        )
        self._handlers["get_occ_capture_cycles"] = lambda p: str(
            self.procfile.document.options.get("occ_capture_cycles", 2)
        )

        # Phase 32: SDC Timing Constraints & Exceptions
        self._handlers["read_sdc"] = self._h_read_sdc
        self._handlers["write_sdc"] = self._h_write_sdc
        self._handlers["write_core_timing_constraints"] = self._h_write_core_timing_constraints
        self._handlers["extract_sdc"] = self._h_extract_sdc
        self._handlers["check_sdc_consistency"] = self._h_check_sdc_consistency
        self._handlers["reset_sdc"] = lambda p: (self.sdc.reset(), "")[1]
        self._handlers["report_sdc_clocks"] = self._h_report_sdc_clocks
        self._handlers["set_case_analysis_from_sdc"] = self._h_set_case_analysis_from_sdc
        self._handlers["add_false_paths"] = self._h_add_false_paths
        self._handlers["delete_false_paths"] = lambda p: str(self.sdc.delete_false_paths(p.get("exception_id")))
        self._handlers["report_false_paths"] = self._h_report_false_paths
        self._handlers["add_multicycle_paths"] = self._h_add_multicycle_paths
        self._handlers["delete_multicycle_paths"] = lambda p: str(self.sdc.delete_multicycle_paths(p.get("exception_id")))
        self._handlers["report_multicycle_paths"] = self._h_report_multicycle_paths
        self._handlers["set_timing_exceptions_handling"] = lambda p: self.sdc.set_exceptions_handling(p.get("mode"))
        self._handlers["get_timing_exceptions_handling"] = lambda p: self.sdc.document.exceptions_handling
        self._handlers["get_atpg_sdc_masking"] = self._h_get_atpg_sdc_masking

        # Phase 33: UPF / CPF Power-Aware Constraints
        self._handlers["read_upf"] = lambda p: self._h_read_power_intent(p, fmt="upf")
        self._handlers["read_cpf"] = lambda p: self._h_read_power_intent(p, fmt="cpf")
        self._handlers["check_power_domains"] = self._h_check_power_domains
        self._handlers["report_power_domains"] = self._h_report_power_domains
        self._handlers["report_isolation_cells"] = self._h_report_isolation_cells
        self._handlers["report_level_shifters"] = self._h_report_level_shifters
        self._handlers["report_retention_cells"] = self._h_report_retention_cells
        self._handlers["set_power_domain_options"] = self._h_set_power_domain_options
        self._handlers["get_power_domain_options"] = lambda p: format_tcl_list(
            [f"{k}={v}" for k, v in sorted(self.upf.document.options.items())]
        )
        self._handlers["write_upf_summary"] = lambda p: self.upf.write_summary(
            p.get("output_file"), replace=p.flag("-replace")
        )

        # Phase 34: ScanDEF & Parameter File Engines
        self._handlers["write_scan_order"] = self._h_write_scan_order
        self._handlers["read_scan_order"] = self._h_read_scan_order
        self._handlers["set_parameter_file"] = self._h_set_parameter_file
        self._handlers["get_parameter_file"] = lambda p: str(self.paramfile.document.source_file or "")
        self._handlers["report_parameter_file"] = lambda p: self.paramfile.format_report(p.get("pattern"))
        self._handlers["report_parameters"] = lambda p: self.paramfile.format_report(p.get("pattern"))
        self._handlers["write_patterns"] = self._h_write_patterns
        self._handlers["read_patterns"] = self._h_read_patterns
        self._handlers["create_patterns_specification"] = self._h_create_patterns_specification
        self._handlers["process_patterns_specification"] = self._h_process_patterns_specification
        self._handlers["report_patterns_specification"] = self._h_report_patterns_specification
        self._handlers["check_patterns_specification"] = self._h_check_patterns_specification
        self._handlers["delete_patterns_specification"] = self._h_delete_patterns_specification

        # Stage F Phase 35: Design Flattener
        self._handlers["create_flat_model"] = self._h_create_flat_model
        self._handlers["delete_flat_model"] = self._h_delete_flat_model
        self._handlers["set_gate_level"] = self._h_set_gate_level
        self._handlers["set_flat_model_options"] = self._h_set_flat_model_options
        self._handlers["get_flat_model_options"] = lambda p: (
            f"gate_level={self.flattener.options.gate_level} "
            f"max_gates={self.flattener.options.max_gate_warning_threshold} "
            f"ignore_errors={self.flattener.options.ignore_errors}"
        )

        # Stage F Phase 36: Static Learning & Blocked-Cone Analyzer
        self._handlers["add_input_constraints"] = self._h_add_input_constraints
        self._handlers["delete_input_constraints"] = self._h_delete_input_constraints
        self._handlers["report_input_constraints"] = lambda p: "\n".join(
            f"{k}: CT{v}" for k, v in sorted(self.input_constraints.items())
        )
        self._handlers["add_cell_constraints"] = self._h_add_cell_constraints
        self._handlers["delete_cell_constraints"] = self._h_delete_cell_constraints
        self._handlers["report_cell_constraints"] = lambda p: "\n".join(
            f"{k}: {v}" for k, v in sorted(self.cell_constraints.items())
        )
        self._handlers["add_tied_signals"] = self._h_add_tied_signals
        self._handlers["delete_tied_signals"] = self._h_delete_tied_signals
        self._handlers["report_tied_signals"] = lambda p: "\n".join(
            f"{k}: {v}" for k, v in sorted(self.tied_signals.items())
        )
        self._handlers["set_static_learning"] = self._h_set_static_learning
        self._handlers["get_static_learning"] = lambda p: (
            f"enabled={'on' if self.learning_engine.options.enabled else 'off'} "
            f"max_depth={self.learning_engine.options.max_depth} "
            f"report={sorted(self.learning_engine.options.report_flags)}"
        )
        self._handlers["set_learn_report"] = self._h_set_learn_report
        self._handlers["report_learning"] = self._h_report_learning

        # Stage F Phase 37: DRC Engine Core (G & P1-P96)
        self._handlers["get_drc_handling"] = lambda p: self.session.get_drc_handling(p.get("rule_id"))
        self._handlers["check_design_rules"] = self._h_check_design_rules
        self._handlers["report_drc_violations"] = self._h_report_drc_violations
        self._handlers["clear_drc_violations"] = self._h_clear_drc_violations
        self._handlers["waive_drc_violation"] = self._h_waive_drc_violation
        self._handlers["unwaive_drc_violation"] = self._h_unwaive_drc_violation
        self._handlers["report_waived_drcs"] = lambda p: format_tcl_list(sorted(self.waived_drc_occurrences))
        self._handlers["set_drc_analysis_options"] = self._h_set_drc_analysis_options
        self._handlers["get_drc_analysis_options"] = lambda p: (
            f"auto_check_on_analysis={self.drc_engine.options.auto_check_on_analysis} "
            f"atpg_analysis={self.drc_engine.options.atpg_analysis} "
            f"verbose={self.drc_engine.options.verbose}"
        )
        self._handlers["write_drc_report"] = self._h_write_drc_report

        # Stage F Phase 38: Scan Chain Tracing (T1-T27) & Shadow/Latch Analysis (D1-D14)
        self._handlers["add_scan_chains"] = self._h_add_scan_chains
        self._handlers["delete_scan_chains"] = self._h_delete_scan_chains
        self._handlers["report_scan_chains"] = self._h_report_scan_chains
        self._handlers["add_scan_segments"] = self._h_add_scan_segments
        self._handlers["delete_scan_segments"] = self._h_delete_scan_segments
        self._handlers["report_scan_segments"] = self._h_report_scan_segments
        self._handlers["analyze_scan_chains"] = self._h_analyze_scan_chains
        self._handlers["verify_scan_chains"] = self._h_verify_scan_chains
        self._handlers["report_shadow_cells"] = self._h_report_shadow_cells
        self._handlers["report_transparent_latches"] = self._h_report_transparent_latches
        self._handlers["set_scan_chain_order"] = self._h_set_scan_chain_order
        self._handlers["get_scan_chain_order"] = self._h_get_scan_chain_order

        # Stage F Phase 39: Clock DRCs (C1-C30, DFT_C, DFT_S) & ATPG Backtraces
        self._handlers["analyze_drc_violation"] = self._h_analyze_drc_violation
        self._handlers["add_clocks"] = self._h_add_clocks
        self._handlers["delete_clocks"] = self._h_delete_clocks
        self._handlers["report_clocks"] = self._h_report_clocks
        self._handlers["add_async_reset_signals"] = self._h_add_async_reset_signals
        self._handlers["delete_async_reset_signals"] = self._h_delete_async_reset_signals
        self._handlers["add_gated_clocks"] = self._h_add_gated_clocks
        self._handlers["delete_gated_clocks"] = self._h_delete_gated_clocks
        self._handlers["add_clock_muxes"] = self._h_add_clock_muxes
        self._handlers["delete_clock_muxes"] = self._h_delete_clock_muxes
        self._handlers["add_clock_groups"] = self._h_add_clock_groups
        self._handlers["delete_clock_groups"] = self._h_delete_clock_groups
        self._handlers["report_clock_groups"] = self._h_report_clock_groups
        self._handlers["add_clock_domain_crossings"] = self._h_add_clock_domain_crossings
        self._handlers["delete_clock_domain_crossings"] = self._h_delete_clock_domain_crossings

        # Stage F Phase 40: Scannability Rules (S1-S10) & Non-Scan Classification (D5)
        self._handlers["report_scan_elements"] = self._h_report_scan_elements
        self._handlers["report_nonscan_elements"] = self._h_report_nonscan_elements
        self._handlers["add_nonscan_cells"] = self._h_add_nonscan_cells
        self._handlers["delete_nonscan_cells"] = self._h_delete_nonscan_cells
        self._handlers["add_scan_exclusions"] = self._h_add_scan_exclusions
        self._handlers["delete_scan_exclusions"] = self._h_delete_scan_exclusions
        self._handlers["report_scan_exclusions"] = self._h_report_scan_exclusions
        self._handlers["report_scan_cell_mapping"] = self._h_report_scan_cell_mapping
        self._handlers["report_multibit_scan_cells"] = self._h_report_multibit_scan_cells

        # Stage F Phase 41: A, ASSERT, E, W, V & XB Extended DRCs
        self._handlers["add_write_controls"] = self._h_add_write_controls
        self._handlers["delete_write_controls"] = self._h_delete_write_controls
        self._handlers["add_tristate_busses"] = self._h_add_tristate_busses
        self._handlers["delete_tristate_busses"] = self._h_delete_tristate_busses
        self._handlers["add_bus_keepers"] = self._h_add_bus_keepers
        self._handlers["delete_bus_keepers"] = self._h_delete_bus_keepers
        self._handlers["set_x_bounding_options"] = self._h_set_x_bounding_options
        self._handlers["get_x_bounding_options"] = self._h_get_x_bounding_options
        self._handlers["report_x_bounding"] = self._h_report_x_bounding

        # Stage F Phase 42: Visualizer Bridge (set_gate_report, filter_drc_browser)
        self._handlers["set_gate_report"] = self._h_set_gate_report
        self._handlers["filter_drc_browser"] = self._h_filter_drc_browser

        # Stage G Phase 43: Loop Analysis & Test-Mux Loop Breaking
        self._handlers["report_loops"] = self._h_report_loops
        self._handlers["report_feedback_paths"] = self._h_report_feedback_paths
        self._handlers["write_loops"] = self._h_write_loops
        self._handlers["set_loop_handling"] = self._h_set_loop_handling
        self._handlers["add_loop_breakers"] = self._h_add_loop_breakers
        self._handlers["delete_loop_breakers"] = self._h_delete_loop_breakers
        self._handlers["insert_test_logic"] = self._h_insert_test_logic

        # Stage G Phase 44: ICG Hookup & Clock/Set/Reset/RAM Test Logic
        self._handlers["set_test_logic"] = self._h_set_test_logic
        self._handlers["set_test_logic_options"] = self._h_set_test_logic_options
        self._handlers["get_test_logic_options"] = self._h_get_test_logic_options
        self._handlers["report_test_logic"] = self._h_report_test_logic
        self._handlers["set_clock_gating"] = self._h_set_clock_gating
        self._handlers["set_clock_gating_enable"] = self._h_set_clock_gating_enable
        self._handlers["get_clock_gating_enable"] = self._h_get_clock_gating_enable
        self._handlers["report_clock_gating"] = self._h_report_clock_gating
        self._handlers["get_clock_gating_cells"] = self._h_get_clock_gating_cells
        self._handlers["add_clock_gating_cells"] = self._h_add_clock_gating_cells
        self._handlers["delete_clock_gating_cells"] = self._h_delete_clock_gating_cells
        self._handlers["set_reset_gating"] = self._h_set_reset_gating
        self._handlers["get_reset_gating"] = self._h_get_reset_gating
        self._handlers["set_ram_test_logic"] = self._h_set_ram_test_logic
        self._handlers["report_ram_test_logic"] = self._h_report_ram_test_logic
        self._handlers["analyze_testability"] = self._h_analyze_testability
        self._handlers["insert_testability_logic"] = self._h_insert_testability_logic

        # Stage G Phase 45: Bidirectional & Tri-State Bus OE Gating
        self._handlers["set_bidi_gating"] = self._h_set_bidi_gating
        self._handlers["set_tristate_gating"] = self._h_set_tristate_gating
        self._handlers["add_bidi_pins"] = self._h_add_bidi_pins
        self._handlers["report_bidi_gating"] = self._h_report_bidi_gating
        self._handlers["get_tristate_cells"] = self._h_get_tristate_cells

        # Stage G Phase 46: Scan Mode, Chain Family & Constraint Planner
        self._handlers["set_scan_insertion_options"] = self._h_set_scan_insertion_options
        self._handlers["get_scan_insertion_options"] = self._h_get_scan_insertion_options
        self._handlers["create_scan_chain_family"] = self._h_create_scan_chain_family
        self._handlers["delete_scan_chain_family"] = self._h_delete_scan_chain_family
        self._handlers["report_scan_chain_families"] = self._h_report_scan_chain_families
        self._handlers["set_scan_enable"] = self._h_set_scan_enable
        self._handlers["get_scan_enable"] = self._h_get_scan_enable
        self._handlers["set_scan_signals"] = self._h_set_scan_signals
        self._handlers["get_scan_signals"] = self._h_get_scan_signals
        self._handlers["set_scan_pins"] = self._h_set_scan_pins
        self._handlers["get_scan_pins"] = self._h_get_scan_pins
        self._handlers["set_lockup_options"] = self._h_set_lockup_options
        self._handlers["get_lockup_options"] = self._h_get_lockup_options
        self._handlers["set_si_pipelining"] = self._h_set_si_pipelining
        self._handlers["get_si_pipelining"] = self._h_get_si_pipelining
        self._handlers["set_multibit_scan_options"] = self._h_set_multibit_scan_options
        self._handlers["get_multibit_scan_options"] = self._h_get_multibit_scan_options
        self._handlers["report_scan_volume"] = self._h_report_scan_volume
        self._handlers["write_atpg_setup"] = self._h_write_atpg_setup
        self._handlers["write_scan_setup"] = self._h_write_scan_setup

        # Stage H Phase 51: Fault List Generator, Collapsing & I/O
        self._handlers["set_fault_type"] = self._h_set_fault_type
        self._handlers["get_fault_type"] = self._h_get_fault_type
        self._handlers["set_fault_mode"] = self._h_set_fault_mode
        self._handlers["get_fault_mode"] = self._h_get_fault_mode
        self._handlers["add_nofaults"] = self._h_add_nofaults
        self._handlers["delete_nofaults"] = self._h_delete_nofaults
        self._handlers["report_nofaults"] = self._h_report_nofaults
        self._handlers["set_fault_sampling"] = self._h_set_fault_sampling
        self._handlers["get_fault_sampling"] = self._h_get_fault_sampling
        self._handlers["create_faults"] = self._h_create_faults
        self._handlers["delete_faults"] = self._h_delete_faults
        self._handlers["read_faults"] = self._h_read_faults
        self._handlers["write_faults"] = self._h_write_faults
        self._handlers["set_fault_status"] = self._h_set_fault_status
        self._handlers["report_fault_classes"] = self._h_report_fault_classes
        self._handlers["compare_fault_lists"] = self._h_compare_fault_lists
        self._handlers["report_faults"] = self._h_report_faults
        self._handlers["get_faults"] = self._h_get_faults

        # Stage H Phase 52: 64-Bit Bit-Parallel Fault Simulator
        self._handlers["set_possible_credit"] = self._h_set_possible_credit
        self._handlers["get_possible_credit"] = self._h_get_possible_credit
        self._handlers["simulate_patterns"] = self._h_simulate_patterns

        # Stage H Phase 53: Chain Test & Random Pattern ATPG
        self._handlers["set_chain_test"] = self._h_set_chain_test
        self._handlers["get_chain_test"] = self._h_get_chain_test
        self._handlers["set_random_patterns"] = self._h_set_random_patterns
        self._handlers["get_random_patterns"] = self._h_get_random_patterns
        self._handlers["set_contention_handling"] = self._h_set_contention_handling
        self._handlers["get_contention_handling"] = self._h_get_contention_handling
        self._handlers["create_patterns"] = self._h_create_patterns
        self._handlers["report_patterns"] = self._h_report_patterns
        self._handlers["delete_patterns"] = self._h_delete_patterns

        # Stage H Phase 54: Deterministic PODEM / FAN ATPG
        self._handlers["set_abort_limit"] = self._h_set_abort_limit
        self._handlers["get_abort_limit"] = self._h_get_abort_limit
        self._handlers["set_atpg_limits"] = self._h_set_atpg_limits
        self._handlers["get_atpg_limits"] = self._h_get_atpg_limits
        self._handlers["add_atpg_constraints"] = self._h_add_atpg_constraints
        self._handlers["delete_atpg_constraints"] = self._h_delete_atpg_constraints
        self._handlers["report_atpg_constraints"] = self._h_report_atpg_constraints
        self._handlers["identify_redundant_faults"] = self._h_identify_redundant_faults
        self._handlers["report_aborted_faults"] = self._h_report_aborted_faults

        # Stage H Phase 55: Sequential Time-Frame ATPG
        self._handlers["set_pattern_type"] = self._h_set_pattern_type
        self._handlers["get_pattern_type"] = self._h_get_pattern_type
        self._handlers["get_atpg_sequential_depth"] = self._h_get_atpg_sequential_depth
        self._handlers["get_atpg_ram_depth"] = self._h_get_atpg_ram_depth
        self._handlers["set_ram_sequential_options"] = self._h_set_ram_sequential_options
        self._handlers["get_ram_sequential_options"] = self._h_get_ram_sequential_options

        # Stage H Phase 56: Transition Delay ATPG (LOC & LOS) & SDC Masking
        self._handlers["set_skewed_load"] = self._h_set_skewed_load
        self._handlers["get_skewed_load"] = self._h_get_skewed_load
        self._handlers["set_transition_holdpi"] = self._h_set_transition_holdpi
        self._handlers["get_transition_holdpi"] = self._h_get_transition_holdpi
        self._handlers["get_atpg_transition_mode"] = self._h_get_atpg_transition_mode
        self._handlers["get_atpg_launch_capture_ratio"] = self._h_get_atpg_launch_capture_ratio

        # Stage H Phase 57: Pattern Fill, Compaction, Ordering & N-Detect
        self._handlers["set_atpg_fill"] = self._h_set_atpg_fill
        self._handlers["get_atpg_x_fill_seed"] = self._h_get_atpg_x_fill_seed
        self._handlers["set_atpg_power_options"] = self._h_set_atpg_power_options
        self._handlers["get_atpg_power_options"] = self._h_get_atpg_power_options
        self._handlers["compress_patterns"] = self._h_compress_patterns
        self._handlers["order_patterns"] = self._h_order_patterns
        self._handlers["set_multiple_detection"] = self._h_set_multiple_detection
        self._handlers["get_multiple_detection"] = self._h_get_multiple_detection
        self._handlers["get_atpg_n_detect_depth"] = self._h_get_atpg_n_detect_depth
        self._handlers["get_atpg_compaction_mode"] = self._h_get_atpg_compaction_mode
        self._handlers["get_atpg_dynamic_compaction"] = self._h_get_atpg_dynamic_compaction
        self._handlers["get_atpg_static_compaction"] = self._h_get_atpg_static_compaction
        self._handlers["get_atpg_reverse_sim"] = self._h_get_atpg_reverse_sim
        self._handlers["get_atpg_pattern_order_metric"] = self._h_get_atpg_pattern_order_metric
        self._handlers["get_atpg_merge_effort"] = self._h_get_atpg_merge_effort

        # Stage H Phase 58: Testability Statistics & Fault Diagnostics
        self._handlers["report_statistics"] = self._h_report_statistics
        self._handlers["analyze_fault"] = self._h_analyze_fault

        # Stage I Phase 64: External Pattern Grading, Verification & Filtering
        self._handlers["verify_patterns"] = self._h_verify_patterns
        self._handlers["set_pattern_filtering"] = self._h_set_pattern_filtering
        self._handlers["get_pattern_filtering"] = self._h_get_pattern_filtering
        self._handlers["reset_pattern_filtering"] = self._h_reset_pattern_filtering

        # Stage J Phase 66: Native Verilog Testbench Runner
        self._handlers["run_testbench_simulations"] = self._h_run_testbench_simulations
        self._handlers["check_testbench_simulations"] = self._h_check_testbench_simulations
        self._handlers["set_simulation_options"] = self._h_set_simulation_options
        self._handlers["get_simulation_options"] = self._h_get_simulation_options
        self._handlers["report_simulation_logs"] = self._h_report_simulation_logs

        # Stage J Phase 68: IEEE 1497 SDF Timing Back-Annotation
        self._handlers["read_sdf"] = self._h_read_sdf
        self._handlers["report_sdf"] = self._h_report_sdf
        self._handlers["delete_sdf"] = self._h_delete_sdf
        self._handlers["set_sdf_options"] = self._h_set_sdf_options
        self._handlers["get_sdf_options"] = self._h_get_sdf_options
        self._handlers["report_timing_violations"] = self._h_report_timing_violations

        # Stage J Phase 69: Native VCD Waveform Generator & Streamer
        self._handlers["set_vcd_options"] = self._h_set_vcd_options
        self._handlers["get_vcd_options"] = self._h_get_vcd_options
        self._handlers["write_vcd"] = self._h_write_vcd
        self._handlers["compare_simulation_waveforms"] = self._h_compare_simulation_waveforms
        self._handlers["load_waveform_vcd"] = self._h_load_waveform_vcd
        self._handlers["add_waveform_signals"] = self._h_add_waveform_signals
        self._handlers["remove_waveform_signals"] = self._h_remove_waveform_signals
        self._handlers["set_waveform_radix"] = self._h_set_waveform_radix
        self._handlers["jump_waveform_time"] = self._h_jump_waveform_time
        self._handlers["jump_waveform_mismatch"] = self._h_jump_waveform_mismatch
        self._handlers["add_waveform_cursor"] = self._h_add_waveform_cursor
        self._handlers["clear_waveform_cursors"] = self._h_clear_waveform_cursors

        # Stage J Phase 70: Simulation Mismatch & Failure Diagnosis Analyzer
        self._handlers["analyze_simulation_mismatches"] = self._h_analyze_simulation_mismatches
        self._handlers["report_mismatch_sources"] = self._h_report_mismatch_sources
        self._handlers["write_failures"] = self._h_write_failures
        self._handlers["read_failures"] = self._h_read_failures
        self._handlers["diagnose_failures"] = self._h_diagnose_failures
        self._handlers["write_diagnosis"] = self._h_write_diagnosis
        self._handlers["display_diagnosis_report"] = self._h_display_diagnosis_report
        self._handlers["set_diagnosis_options"] = self._h_set_diagnosis_options
        self._handlers["get_diagnosis_options"] = self._h_get_diagnosis_options
        self._handlers["clear_diagnosis"] = self._h_clear_diagnosis

        # Stage K Phase 71: Modular DFT Plugin SDK & DftSpecification Dispatch
        self._handlers["create_dft_specification"] = self._h_create_dft_specification
        self._handlers["get_dft_specification"] = self._h_get_dft_specification
        self._handlers["set_dft_specification_requirements"] = self._h_set_dft_specification_requirements
        self._handlers["validate_dft_specification"] = self._h_validate_dft_specification
        self._handlers["report_dft_specification"] = self._h_report_dft_specification
        self._handlers["write_dft_specification"] = self._h_write_dft_specification
        self._handlers["read_dft_specification"] = self._h_read_dft_specification
        self._handlers["delete_dft_specification"] = self._h_delete_dft_specification
        self._handlers["process_dft_specification"] = self._h_process_dft_specification

    # --- Shell / Context Handlers ---

    def _h_set_context(self, parsed: ParsedCommandArgs) -> str:
        base = parsed.get("context", "dft")
        sub_ctx: str | None = None
        for sw_name in (
            "-scan",
            "-edt",
            "-test_points",
            "-ijtag",
            "-boundary_scan",
            "-bscan",
            "-memory_bist",
            "-logic_bist",
            "-scan_retargeting",
            "-scan_diagnosis",
        ):
            if parsed.flag(sw_name):
                sub_ctx = sw_name
                break
        ctx = self.session.set_context(
            base,
            sub_context=sub_ctx,
            rtl=parsed.flag("-rtl"),
            no_rtl=parsed.flag("-no_rtl"),
            force=parsed.flag("-force"),
        )
        return ctx.full_display

    def _h_set_system_mode(self, parsed: ParsedCommandArgs) -> str:
        target_str = str(parsed.get("mode", "setup")).strip().lower()
        force = parsed.flag("-force")
        ignore_errs = parsed.flag("-ignore_errors")

        # Stage F Phase 37 (M047): Gate SETUP -> ANALYSIS on G & P1-P96 checks
        if (
            target_str == "analysis"
            and self.session.system_mode == SystemMode.SETUP
            and self.session.design is not None
            and self.drc_engine.options.auto_check_on_analysis
        ):
            ctx = self._build_drc_context()
            rep_g = self.drc_engine.check_design_rules(ctx, rule_filter="G", ignore_errors=True)
            rep_p = self.drc_engine.check_design_rules(ctx, rule_filter="P", ignore_errors=True)
            all_gp_viols = list(rep_g.violations) + list(rep_p.violations)
            has_proc = bool(self.procfile.document.procedures or self.procfile.document.timeplates)
            blocking = []
            for v in all_gp_viols:
                if v.waived or v.severity != "Error":
                    continue
                # On implicit SETUP -> ANALYSIS without loaded procfile, defer G3/G5 to explicit check_design_rules
                if not has_proc and v.rule_id in ("G3", "G5"):
                    continue
                blocking.append(v)

            if all_gp_viols and (has_proc or any(v.rule_id not in ("G3", "G5") for v in all_gp_viols)):
                self.session.drc_violations = all_gp_viols
                self.last_drc_report = rep_p if rep_p.violations else rep_g
            if blocking:
                self.session.has_fatal_drc_errors = True
                if not (force or ignore_errs):
                    msg = "\n".join(
                        f"// Error: [{v.rule_id}] ({v.occurrence_id}) {v.message}" for v in blocking
                    )
                    raise TessentModeError(
                        f"Cannot transition to ANALYSIS: {len(blocking)} fatal DRC error(s):\n{msg}",
                        code="MODE-004",
                        hint="Resolve DRC violations, downgrade via set_drc_handling, waive, or pass -ignore_errors/-force.",
                    )
            else:
                self.session.has_fatal_drc_errors = False

        mode = self.session.set_system_mode(
            target_str,
            force=force,
            ignore_errors=ignore_errs,
        )
        return mode.value

    def _h_reset_design(self, parsed: ParsedCommandArgs) -> str:
        self.session.reset_design(force=parsed.flag("-force"))
        self.collections.clear()
        self.attributes.clear()
        return ""
    def _h_delete_design(self, parsed: ParsedCommandArgs) -> str:
        self.session.delete_design(force=parsed.flag("-force"))
        self.collections.clear()
        self.attributes.clear()
        return ""
    def _h_set_tcl_shell_options(self, parsed: ParsedCommandArgs) -> str:
        if "-minimum_command_typing" in parsed.options:
            self.tcl.options.minimum_command_typing = (
                parsed.options["-minimum_command_typing"] == "on"
            )
        if "-legacy_dofile_comments" in parsed.options:
            self.tcl.options.legacy_dofile_comments = (
                parsed.options["-legacy_dofile_comments"] == "on"
            )
        return ""
    def _h_set_dofile_abort(self, parsed: ParsedCommandArgs) -> str:
        action = str(parsed.get("action", "on")).lower()
        self.dofile_abort_on_error = action != "off"
        return action

    def _h_dofile(self, parsed: ParsedCommandArgs) -> str:
        target = Path(parsed.get("filename"))
        if not target.is_file():
            raise TessentCommandError(
                f"Dofile not found: {target}",
                code="CMD-404",
            )
        abort_opt = parsed.get("-abort_dofile_on_error")
        abort = self.dofile_abort_on_error if abort_opt is None else (abort_opt == "on")
        echo_on = parsed.get("-echo", "off") == "on"

        from agent_mama.shell.tcl_interpreter import parse_tcl_script

        script = target.read_text(encoding="utf-8")
        cmds = parse_tcl_script(
            script,
            filename=str(target),
            legacy_dofile_comments=self.tcl.options.legacy_dofile_comments,
        )
        last_res = ""
        for cmd in cmds:
            if echo_on:
                preview = " ".join(w.text for w in cmd.words)
                self.session.transcript.log_raw(preview)
            try:
                last_res = self.tcl._exec_command(cmd)
            except Exception as exc:
                if abort:
                    raise
                if isinstance(exc, AgentMamaError):
                    self.session.handle_error(exc)
                else:
                    self.session.transcript.log_error(str(exc))
        return last_res

    def _h_catch_output(self, parsed: ParsedCommandArgs) -> str:
        script = str(parsed.get("script"))
        buf = io.StringIO()
        tr = self.session.transcript
        prev_stream = tr._stream
        prev_screen = tr._screen_display
        prev_stdout_len = len(self.tcl.stdout_buffer)
        tr._stream = buf
        tr._screen_display = True
        try:
            ret_val = self.tcl.eval(script)
        finally:
            tr._stream = prev_stream
            tr._screen_display = prev_screen

        new_stdout = self.tcl.stdout_buffer[prev_stdout_len:]
        del self.tcl.stdout_buffer[prev_stdout_len:]
        transcript_captured = buf.getvalue()
        if transcript_captured:
            return transcript_captured
        if new_stdout:
            return "".join(new_stdout)
        return ret_val

    def _h_history(self, parsed: ParsedCommandArgs) -> str:
        lines = [
            f"  {idx:4d}  {cmd}"
            for idx, cmd in enumerate(self.session.command_history, start=1)
        ]
        rendered = "\n".join(lines)
        if rendered:
            self.session.transcript.log_raw(rendered)
        return rendered

    def _h_help(self, parsed: ParsedCommandArgs) -> str:
        out = self.session.help(parsed.get("pattern"))
        self.session.transcript.log_raw(out)
        return out

    def _h_echo(self, parsed: ParsedCommandArgs) -> str:
        msg = " ".join(parsed.positionals)
        self.tcl._emit_output(msg, newline=True)
        return msg

    def _h_setenv(self, parsed: ParsedCommandArgs) -> str:
        return self.tcl._cmd_setenv(list(parsed.positionals))

    def _h_unsetenv(self, parsed: ParsedCommandArgs) -> str:
        return self.tcl._cmd_unsetenv(list(parsed.positionals))

    def _h_printenv(self, parsed: ParsedCommandArgs) -> str:
        return self.tcl._cmd_printenv(list(parsed.positionals))

    def _h_alias(self, parsed: ParsedCommandArgs) -> str:
        pos = parsed.positionals
        if not pos:
            lines = [f"{k} = {' '.join(v)}" for k, v in sorted(self._user_aliases.items())]
            return "\n".join(lines)
        if len(pos) == 1:
            return " ".join(self._user_aliases.get(pos[0].lower(), ()))
        name = pos[0].lower()
        body_tokens = parse_tcl_list(pos[1]) if len(pos) == 2 else list(pos[1:])
        self._user_aliases[name] = body_tokens
        return ""
    def _h_unalias(self, parsed: ParsedCommandArgs) -> str:
        for tok in parsed.positionals:
            self._user_aliases.pop(tok.lower(), None)
        return ""
    def _h_set_logfile_handling(self, parsed: ParsedCommandArgs) -> str:
        cmds_opt = parsed.get("-commands")
        cmds_flag = None if cmds_opt is None else (cmds_opt == "on")
        path = self.session.set_logfile_handling(
            parsed.get("file"),
            replace=parsed.flag("-replace"),
            append=parsed.flag("-append"),
            commands=cmds_flag,
        )
        return str(path)

    def _h_set_screen_display(self, parsed: ParsedCommandArgs) -> str:
        state = parsed.get("state") == "on"
        self.session.set_screen_display(state)
        return "on" if state else "off"

    def _h_set_drc_handling(self, parsed: ParsedCommandArgs) -> str:
        rule_id = parsed.get("rule_id")
        spec = self.session.drc_kb.get_rule(rule_id)
        canon_id = spec.rule_id
        if "-atpg_analysis" in parsed.options:
            if parsed.options["-atpg_analysis"]:
                self.atpg_analysis_rules.add(canon_id.upper())
            else:
                self.atpg_analysis_rules.discard(canon_id.upper())
            self.drc_engine.options.atpg_analysis_rules = frozenset(self.atpg_analysis_rules)
        handling = parsed.get("handling")
        if handling is not None:
            return self.session.set_drc_handling(canon_id, handling)
        return f"{canon_id} atpg_analysis={'on' if canon_id.upper() in self.atpg_analysis_rules else 'off'}"

    def _h_report_drc_rules(self, parsed: ParsedCommandArgs) -> str:
        out = self.session.report_drc_rules(
            parsed.get("rule_id"),
            family=parsed.get("-family"),
            handling=parsed.get("-handling"),
            context=parsed.get("-context"),
        )
        self.session.transcript.log_raw(out)
        return out

    # --- Stage B Handlers ---

    def _h_read_cell_library(self, parsed: ParsedCommandArgs) -> str:
        files = parsed.get("files", ())
        policy = "override" if parsed.flag("-replace") else "ignore"
        self.cell_registry.set_cell_library_options(duplicate_policy=policy)
        total = 0
        for f in files:
            loaded = self.cell_registry.read_cell_library(f)
            total += len(loaded)
        return str(total)

    def _h_read_liberty(self, parsed: ParsedCommandArgs) -> str:
        files = parsed.get("files", ())
        lib = parsed.get("-library")
        if parsed.flag("-replace"):
            self.cell_registry.set_cell_library_options(duplicate_policy="override")
        total = 0
        for f in files:
            loaded = self.cell_registry.read_liberty(f, library=lib)
            total += len(loaded)
        return str(total)

    def _h_delete_cell_library(self, parsed: ParsedCommandArgs) -> str:
        lib = parsed.positionals[0] if parsed.positionals else None
        return str(self.cell_registry.delete_cell_library(lib))

    def _h_write_cell_library(self, parsed: ParsedCommandArgs) -> str:
        out_path = Path(parsed.get("output_file"))
        if out_path.exists() and not parsed.flag("-replace"):
            raise TessentCommandError(
                f"Output file '{out_path}' exists; pass -replace to overwrite.",
                code="CMD-010",
            )
        write_cell_library(self.cell_registry, out_path, library=parsed.get("-library"))
        return str(out_path)

    def _h_report_cell_models(self, parsed: ParsedCommandArgs) -> str:
        out = self.cell_registry.report_cell_models(
            role=parsed.get("-role"),
            library=parsed.get("-library"),
        )
        self.session.transcript.log_raw(out)
        return out

    # --- Stage C Handlers ---

    def _h_set_include_dirs(self, parsed: ParsedCommandArgs) -> str:
        res = self.elaborator.set_design_include_directories(
            parsed.get("directories", ()),
            append=parsed.flag("-append"),
        )
        return " ".join(res)

    def _h_set_macros(self, parsed: ParsedCommandArgs) -> str:
        res = self.elaborator.set_design_macros(
            parsed.get("macros", ()),
            append=not parsed.flag("-replace"),
        )
        return " ".join(f"{k}={v}" for k, v in sorted(res.items()))

    def _h_set_logical_libs(self, parsed: ParsedCommandArgs) -> str:
        res = self.elaborator.set_logical_design_libraries(parsed.get("libraries", ()))
        return " ".join(res)

    def _h_add_black_boxes(self, parsed: ParsedCommandArgs) -> str:
        res = self.elaborator.add_black_boxes(parsed.get("modules", ()))
        return " ".join(res)

    def _h_delete_black_boxes(self, parsed: ParsedCommandArgs) -> str:
        mods = parsed.get("modules")
        res = self.elaborator.delete_black_boxes(mods)
        return " ".join(res)

    def _h_read_verilog(self, parsed: ParsedCommandArgs) -> str:
        files = parsed.get("files", ())
        mods = self.elaborator.read_verilog(
            files,
            library=parsed.get("-library", "work"),
            format_name=parsed.get("-format", "sv"),
            interface_only=parsed.flag("-interface_only"),
        )
        self.session.unsaved_modules = True
        return " ".join(mods)

    def _h_set_current_design(self, parsed: ParsedCommandArgs) -> str:
        top = parsed.get("module_name")
        param_pairs = parsed.get("-parameters")
        params: dict[str, Any] | None = None
        if param_pairs:
            params = {k: v for k, v in zip(param_pairs[::2], param_pairs[1::2])}
        mode_map = {
            DesignLevelFlag.DEFAULT: "default",
            DesignLevelFlag.RTL: "rtl",
            DesignLevelFlag.NO_RTL: "no_rtl",
        }
        opts = ElaborationOptions(
            design_level_mode=mode_map[self.session.context.design_level]
        )
        ir = self.elaborator.set_current_design(top, parameters=params, options=opts)
        self.session.design = ir
        return ir.top_module

    def _h_run_synthesis(self, parsed: ParsedCommandArgs) -> str:
        elab_res = self.elaborator.last_elaboration()
        if elab_res is None:
            raise TessentCommandError(
                "No elaborated design available; run set_current_design first.",
                code="CMD-405",
            )
        out_dir = parsed.get("-output_directory")
        st = self.synthesis_manager.run_synthesis(
            elab_res,
            cell_registry=self.cell_registry if self.cell_registry.cell_count > 0 else None,
            output_dir=out_dir,
        )
        synth_ir = self.synthesis_manager.last_synthesized_ir
        if synth_ir is not None:
            self.session.design = synth_ir
        return st["status"]

    def _h_check_synthesis(self, parsed: ParsedCommandArgs) -> str:
        st = self.synthesis_manager.check_synthesis()
        return st["status"]

    # --- Stage D Phase 24 Collection Handlers ---

    def _h_get_modules(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_modules(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle if len(col) or parsed.flag("-quiet") else col.handle

    def _h_get_instances(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_instances(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            hierarchical=parsed.flag("-hierarchical"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_cells(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_cells(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            hierarchical=parsed.flag("-hierarchical"),
            of_objects=parsed.get("-of_objects"),
            library=parsed.get("-library"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_pins(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_pins(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            hierarchical=parsed.flag("-hierarchical"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_ports(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_ports(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_nets(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_nets(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            hierarchical=parsed.flag("-hierarchical"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_gate_pins(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_gate_pins(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_fanins(self, parsed: ParsedCommandArgs) -> str:
        seeds = parsed.get("-to") if "-to" in parsed.options else parsed.get("targets")
        if seeds is None:
            raise TessentCommandError(
                "get_fanins requires target pin/net/collection via -to or positional argument.",
                code="CMD-006",
            )
        col = self.collections.get_fanins(
            seeds,
            filter_expr=parsed.get("-filter"),
            levels=parsed.get("-levels"),
            only_cells=parsed.flag("-only_cells"),
            stop_at_sequential=parsed.flag("-stop_at_sequential"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_fanouts(self, parsed: ParsedCommandArgs) -> str:
        seeds = parsed.get("-from") if "-from" in parsed.options else parsed.get("targets")
        if seeds is None:
            raise TessentCommandError(
                "get_fanouts requires source pin/net/collection via -from or positional argument.",
                code="CMD-006",
            )
        col = self.collections.get_fanouts(
            seeds,
            filter_expr=parsed.get("-filter"),
            levels=parsed.get("-levels"),
            only_cells=parsed.flag("-only_cells"),
            stop_at_sequential=parsed.flag("-stop_at_sequential"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_clocks(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_clocks(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_get_scan_elements(self, parsed: ParsedCommandArgs) -> str:
        if (
            self.session.design is not None
            and "scan_elements" not in self.session.design.attributes
            and self.session.flat_model is not None
        ):
            self._run_scannability_classification()
        col = self.collections.get_scan_elements(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            of_objects=parsed.get("-of_objects"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _tcl_get_dft_signal(self, raw_args: list[str]) -> str:
        spec = CommandSpec(
            name="get_dft_signal",
            chapter="Shell",
            category="collections",
            min_prefix="get_dft_s",
            aliases=(),
            contexts=("*",),
            modes=("setup", "analysis", "insertion"),
            summary="Return collection of DFT control signals.",
            usage="get_dft_signal [patterns] [-filter expr] [-regexp] [-nocase] [-quiet]",
            switches=_default_supplemental_switches()["get_scan_elements"],
        )
        parsed = self.parse_args(spec, raw_args)
        col = self.collections.get_dft_signal(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_filter_collection(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.filter_collection(
            parsed.get("collection"),
            str(parsed.get("expression")),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    def _h_foreach_in_collection(self, parsed: ParsedCommandArgs) -> str:
        var_name = str(parsed.get("var_name"))
        objs = self.collections.registry.resolve_objects(parsed.get("collection"))
        body = str(parsed.get("body"))
        handles = [
            self.collections.registry.register((obj,), kind=obj.kind).handle
            for obj in objs
        ]
        return self.tcl.run_foreach(var_name, handles, body)

    def _h_add_to_collection(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.add_to_collection(
            parsed.get("collection1"),
            parsed.get("collection2"),
            unique=parsed.flag("-unique"),
        )
        return col.handle

    def _h_remove_from_collection(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.remove_from_collection(
            parsed.get("collection1"),
            parsed.get("collection2"),
            intersect=parsed.flag("-intersect"),
        )
        return col.handle

    def _h_sort_collection(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.sort_collection(
            parsed.get("collection"),
            parsed.get("criteria"),
            descending=parsed.flag("-descending"),
        )
        return col.handle

    def _h_range_collection(self, parsed: ParsedCommandArgs) -> str:
        col_ref = parsed.get("collection")
        start = parsed.get("-start", parsed.get("start"))
        if start is None:
            raise TessentCommandError(
                "range_collection requires a start index.",
                code="CMD-006",
            )
        end = parsed.get("-end", parsed.get("end"))
        col = self.collections.range_collection(
            col_ref, int(start), int(end) if end is not None else None
        )
        return col.handle

    # --- Stage D Phase 25 Attribute & Netlist Edit Helpers ---

    def _resolve_attr_targets(
        self,
        objects_ref: Any,
        *,
        default_kind: str | None = None,
    ) -> list[tuple[str, str, Any, dict[str, Any]]]:
        if isinstance(objects_ref, (list, tuple)):
            out: list[tuple[str, str, Any, dict[str, Any]]] = []
            for item in objects_ref:
                out.extend(self._resolve_attr_targets(item, default_kind=default_kind))
            return out
        if self.collections.registry.is_collection_handle(objects_ref):
            objs = self.collections.registry.resolve_objects(objects_ref)
            return [(o.kind.value, o.full_name, o.target, o.builtin_attrs) for o in objs]

        tokens = parse_tcl_list(str(objects_ref)) if isinstance(objects_ref, str) else [str(objects_ref)]
        results: list[tuple[str, str, Any, dict[str, Any]]] = []
        design = self.session.design
        for tok in tokens:
            if design is not None:
                if default_kind == "module" or (default_kind is None and tok in design.modules):
                    mod = design.modules.get(tok)
                    if mod is not None:
                        results.append(("module", mod.name, mod, {}))
                        continue
                if default_kind == "design" and tok == design.top_module:
                    results.append(("design", design.top_module, design, {}))
                    continue
                if default_kind in (None, "instance"):
                    m_insts = self.collections.get_instances(tok, hierarchical=True)
                    if len(m_insts):
                        for o in m_insts:
                            results.append((o.kind.value, o.full_name, o.target, o.builtin_attrs))
                        continue
                if default_kind in (None, "pin"):
                    m_pins = self.collections.get_pins(tok, hierarchical=True)
                    if len(m_pins):
                        for o in m_pins:
                            results.append((o.kind.value, o.full_name, o.target, o.builtin_attrs))
                        continue
                if default_kind in (None, "port"):
                    m_ports = self.collections.get_ports(tok)
                    if len(m_ports):
                        for o in m_ports:
                            results.append((o.kind.value, o.full_name, o.target, o.builtin_attrs))
                        continue
                if default_kind in (None, "net"):
                    m_nets = self.collections.get_nets(tok, hierarchical=True)
                    if len(m_nets):
                        for o in m_nets:
                            results.append((o.kind.value, o.full_name, o.target, o.builtin_attrs))
                        continue
            results.append((default_kind or "instance", tok, None, {}))
        return results

    def _h_register_attribute(self, parsed: ParsedCommandArgs) -> str:
        inh_raw = str(parsed.get("-inherit", "on")).lower()
        defn = self.attributes.register_attribute(
            parsed.get("name"),
            object_types=parsed.get("-object_types", ("*",)),
            value_type=parsed.get("-value_type", "string"),
            default=parsed.get("-default"),
            enum_values=parsed.get("-enum_values", ()),
            inherit=inh_raw in ("on", "true", "1", "yes"),
            description=parsed.get("-description", ""),
            replace=True,
        )
        return defn.name

    def _h_get_registered_attributes(self, parsed: ParsedCommandArgs) -> str:
        defs = self.attributes.get_registered_attributes(
            pattern=parsed.get("pattern"),
            object_type=parsed.get("-object_type"),
        )
        return format_tcl_list([d.name for d in defs])

    def _h_set_attribute_value(
        self,
        parsed: ParsedCommandArgs,
        *,
        default_kind: str | None = None,
    ) -> str:
        attr_name = str(parsed.get("-name"))
        val = parsed.get("-value")
        targets = self._resolve_attr_targets(parsed.get("objects"), default_kind=default_kind)
        for okind, fname, tgt, _ in targets:
            self.attributes.set_value(okind, fname, attr_name, val, target=tgt)
        return str(len(targets))

    def _h_get_attribute_value_list(
        self,
        parsed: ParsedCommandArgs,
        *,
        default_kind: str | None = None,
    ) -> str:
        attr_name = str(parsed.get("-name"))
        include_inh = not parsed.flag("-no_inherit")
        targets = self._resolve_attr_targets(parsed.get("objects"), default_kind=default_kind)
        out: list[str] = []
        for okind, fname, tgt, b_attrs in targets:
            chain = resolve_object_parent_chain(
                self.session.design,
                self.cell_registry,
                okind,
                fname,
                target=tgt,
                builtin_attrs=b_attrs,
            )
            found, val = self.attributes.lookup_value(
                okind,
                fname,
                attr_name,
                target=tgt,
                parent_chain=chain,
                include_inherited=include_inh,
            )
            if found:
                out.append("true" if val is True else ("false" if val is False else str(val)))
            else:
                out.append("")
        return format_tcl_list(out)

    def _h_get_single_attribute_value(
        self,
        parsed: ParsedCommandArgs,
        *,
        default_kind: str | None = None,
    ) -> str:
        attr_name = str(parsed.get("-name"))
        include_inh = not parsed.flag("-no_inherit")
        targets = self._resolve_attr_targets(parsed.get("objects"), default_kind=default_kind)
        if len(targets) != 1:
            raise TessentCommandError(
                f"get_single_attribute_value expected 1 object, got {len(targets)}.",
                code="CMD-014",
            )
        okind, fname, tgt, b_attrs = targets[0]
        chain = resolve_object_parent_chain(
            self.session.design,
            self.cell_registry,
            okind,
            fname,
            target=tgt,
            builtin_attrs=b_attrs,
        )
        found, val = self.attributes.lookup_value(
            okind,
            fname,
            attr_name,
            target=tgt,
            parent_chain=chain,
            include_inherited=include_inh,
        )
        if not found or val is None:
            return ""
        if isinstance(val, bool):
            return "true" if val else "false"
        return str(val)

    def _h_reset_attribute_value(self, parsed: ParsedCommandArgs) -> str:
        attr_name = str(parsed.get("-name"))
        targets = self._resolve_attr_targets(parsed.get("objects"))
        for okind, fname, tgt, _ in targets:
            self.attributes.reset_value(okind, fname, attr_name, target=tgt)
        return str(len(targets))

    def _h_delete_attribute(self, parsed: ParsedCommandArgs) -> str:
        attr_name = str(parsed.get("attr_name"))
        obj_ref = parsed.get("-objects")
        if obj_ref is None:
            self.attributes.delete_attribute(attr_name)
        else:
            targets = [
                (k, fn, tgt) for k, fn, tgt, _ in self._resolve_attr_targets(obj_ref)
            ]
            self.attributes.delete_attribute(attr_name, objects=targets)
        return ""
    def _h_copy_attributes(self, parsed: ParsedCommandArgs) -> str:
        srcs = self._resolve_attr_targets(parsed.get("src"))
        dsts = self._resolve_attr_targets(parsed.get("dst"))
        if len(srcs) != 1:
            raise TessentCommandError(
                f"copy_attributes expects single source object, got {len(srcs)}.",
                code="CMD-014",
            )
        s = srcs[0]
        names = parsed.get("-names")
        count = 0
        for d in dsts:
            copied = self.attributes.copy_attributes(
                (s[0], s[1], s[2]), (d[0], d[1], d[2]), attr_names=names
            )
            count += len(copied)
        return str(count)

    def _h_check_attribute_value(self, parsed: ParsedCommandArgs) -> str:
        coerced = self.attributes.check_attribute_value(
            str(parsed.get("attr_name")),
            parsed.get("value"),
            object_type=parsed.get("-object_type"),
        )
        return "1" if coerced is not None else "1"

    def _h_set_attribute_inheritance(self, parsed: ParsedCommandArgs) -> str:
        en_raw = str(parsed.get("-enabled", "on")).lower()
        rule = self.attributes.set_attribute_inheritance(
            parsed.get("-attribute", "*"),
            enabled=en_raw in ("on", "true", "1", "yes"),
            override_policy=parsed.get("-override_policy", "local_wins"),
        )
        return f"{rule.attr_name}:{rule.override_policy}:{'on' if rule.enabled else 'off'}"

    def _h_get_attribute_inheritance(self, parsed: ParsedCommandArgs) -> str:
        rule = self.attributes.get_attribute_inheritance(parsed.get("attr_name", "*"))
        return f"{rule.attr_name} enabled={'on' if rule.enabled else 'off'} policy={rule.override_policy}"

    def _h_report_attributes(self, parsed: ParsedCommandArgs) -> str:
        return self.attributes.report_attributes(
            pattern=parsed.get("pattern"),
            object_kind=parsed.get("-object_type"),
        )

    def _h_get_attributed_objects(self, parsed: ParsedCommandArgs) -> str:
        items = self.attributes.get_attributed_objects(
            attr_name=parsed.get("-name"),
            object_kind=parsed.get("-object_type"),
        )
        return format_tcl_list([fname for _, fname in items])

    def _h_set_dont_touch(self, parsed: ParsedCommandArgs) -> str:
        targets = self._resolve_attr_targets(parsed.get("objects"))
        for okind, fname, tgt, _ in targets:
            self.attributes.set_value(okind, fname, "dont_touch", True, target=tgt)
        return str(len(targets))

    def _h_reset_dont_touch(self, parsed: ParsedCommandArgs) -> str:
        targets = self._resolve_attr_targets(parsed.get("objects"))
        for okind, fname, tgt, _ in targets:
            self.attributes.reset_value(okind, fname, "dont_touch", target=tgt)
        return str(len(targets))

    def _h_get_dont_touch(self, parsed: ParsedCommandArgs) -> str:
        targets = self._resolve_attr_targets(parsed.get("objects"))
        out: list[str] = []
        for okind, fname, tgt, b_attrs in targets:
            chain = resolve_object_parent_chain(
                self.session.design,
                self.cell_registry,
                okind,
                fname,
                target=tgt,
                builtin_attrs=b_attrs,
            )
            found, val = self.attributes.lookup_value(
                okind, fname, "dont_touch", target=tgt, parent_chain=chain, include_inherited=True
            )
            out.append("true" if (found and val) else "false")
        return format_tcl_list(out)

    def _h_create_instance(self, parsed: ParsedCommandArgs) -> str:
        param_pairs = parsed.get("-parameters")
        params: dict[str, Any] | None = None
        if param_pairs:
            params = {k: v for k, v in zip(param_pairs[::2], param_pairs[1::2])}
        return self.netlist_editor.create_instance(
            parsed.get("instance_name"),
            parsed.get("-module"),
            parameters=params,
            dont_touch=parsed.flag("-dont_touch"),
        )

    def _h_create_connections(self, parsed: ParsedCommandArgs) -> str:
        if "-from" in parsed.options and "-to" in parsed.options:
            return self.netlist_editor.create_connections(
                parsed.get("-from"), parsed.get("-to")
            )
        eps = parsed.get("endpoints", ())
        if len(eps) < 2:
            raise TessentCommandError(
                "create_connections requires two endpoints or -from/-to.",
                code="CMD-006",
            )
        return self.netlist_editor.create_connections(eps[0], eps[1])

    def _h_replace_instances(self, parsed: ParsedCommandArgs) -> str:
        pmap_pairs = parsed.get("-pin_map")
        pin_map: dict[str, str] | None = None
        if pmap_pairs:
            pin_map = {k: v for k, v in zip(pmap_pairs[::2], pmap_pairs[1::2])}
        res = self.netlist_editor.replace_instances(
            parsed.get("instances"),
            parsed.get("-new_cell"),
            pin_map=pin_map,
            preserve_connections=not parsed.flag("-no_preserve"),
        )
        return format_tcl_list(res)

    def _h_rename_generic(self, parsed: ParsedCommandArgs) -> str:
        old_n = str(parsed.get("old_name"))
        new_n = str(parsed.get("new_name"))
        rtype = parsed.get("-type")
        if rtype == "module":
            return self.netlist_editor.rename_module(old_n, new_n)
        if rtype == "net":
            return self.netlist_editor.rename_net(old_n, new_n)
        if rtype == "pin":
            return self.netlist_editor.rename_pin(old_n, new_n)
        if rtype == "port":
            return self.netlist_editor.rename_port(old_n, new_n)
        return self.netlist_editor.rename_instance(old_n, new_n)

    def _h_write_design(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError(
                "No current design set; run set_current_design before write_design.",
                code="CMD-405",
            )
        out_file = parsed.get("-output_file")
        out_dir = parsed.get("-output_directory")
        mods = parsed.get("-modules") or ()
        excl = parsed.get("-exclude_modules") or ()
        opts = WriteDesignOptions(
            output_file=Path(out_file) if out_file else None,
            output_directory=Path(out_dir) if out_dir else None,
            original_location=parsed.flag("-original_location"),
            interface_only=parsed.flag("-interface"),
            created_only=parsed.flag("-created"),
            modified_only=parsed.flag("-modified"),
            modules=tuple(str(m) for m in mods),
            hierarchical=parsed.flag("-hierarchical"),
            exclude_modules=tuple(str(m) for m in excl),
            graybox=parsed.flag("-graybox"),
            tsdb=parsed.flag("-tsdb"),
            banner=parsed.get("-banner"),
            replace=parsed.flag("-replace"),
        )
        res = write_design(
            self.session.design,
            opts,
            cell_registry=self.cell_registry,
            tsdb_dir=self.session.tsdb_dir,
        )
        if not (opts.interface_only or opts.graybox or opts.created_only or opts.modified_only or opts.modules):
            self.session.unsaved_modules = False
        self.session.transcript.log_note(
            f"write_design ({res.mode_summary}): wrote {len(res.written_modules)} module(s)."
        )
        if res.written_files:
            return format_tcl_list([str(p) for p in res.written_files])
        return res.verilog_text

    # --- Stage D Phase 27 TSDB Handlers ---

    def _sync_tsdb(self) -> TsdbManager:
        if Path(self.session.tsdb_dir) != self.tsdb.output_dir:
            self.tsdb.output_dir = Path(self.session.tsdb_dir)
        return self.tsdb

    def _h_set_tsdb_output_dir(self, parsed: ParsedCommandArgs) -> str:
        path = self.tsdb.set_tsdb_output_directory(parsed.get("directory"))
        self.session.tsdb_dir = path
        return str(path)

    def _h_set_tsdb_search_dirs(self, parsed: ParsedCommandArgs) -> str:
        dirs = self._sync_tsdb().set_tsdb_search_directories(
            parsed.get("directories", ()), append=parsed.flag("-append")
        )
        return format_tcl_list([str(d) for d in dirs])

    def _h_get_tsdb_info(
        self,
        parsed: ParsedCommandArgs,
        *,
        fixed_kind: str | None = None,
    ) -> str:
        items = self._sync_tsdb().get_tsdb_info(
            design_name=parsed.get("-design_name"),
            design_id=parsed.get("-design_id"),
            kind=fixed_kind or parsed.get("-type"),
        )
        lines = [
            f"{it.kind}:{it.design_name}:{it.design_id}:{it.qualifier}:{it.path}"
            for it in items
        ]
        return format_tcl_list(lines)

    def _h_get_tsdb_list(self, parsed: ParsedCommandArgs) -> str:
        paths = self._sync_tsdb().get_tsdb_list(
            design_name=parsed.get("-design_name"),
            design_id=parsed.get("-design_id"),
            kind=parsed.get("-type"),
        )
        return format_tcl_list(paths)

    def _h_write_tsdb_data(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError(
                "No current design set; run set_current_design before write_tsdb_data.",
                code="CMD-405",
            )
        tsdb = self._sync_tsdb()
        info = tsdb.write_tsdb_data(
            self.session.design,
            design_id=parsed.get("-design_id", "gate"),
            context=self.session.context.context_string,
            scan_modes=self.session.scan_modes,
            flat_model=self.session.flat_model,
            faults=self.session.faults,
            pattern_set=self.session.pattern_set,
            pattern_id=parsed.get("-pattern_id", 0),
            atpg_mode=parsed.get("-atpg_mode", "edt"),
            cell_registry=self.cell_registry,
            replace=parsed.flag("-replace"),
            interface_format=parsed.get("-interface_format", "v"),
        )
        self.session.unsaved_modules = False
        self.session.transcript.log_note(
            f"write_tsdb_data: stored '{info.design_name}' (id={info.design_id}) at {info.path}."
        )
        return str(info.path)

    def _h_read_design(self, parsed: ParsedCommandArgs) -> str:
        tsdb = self._sync_tsdb()
        res = tsdb.read_design(
            parsed.get("design_name"),
            design_id=parsed.get("-design_id"),
            cell_registry=self.cell_registry,
            elaborator=self.elaborator,
            no_rtl=parsed.flag("-no_rtl"),
            atpg_mode=parsed.get("-atpg_mode"),
        )
        self.session.design = res.design
        self.session.scan_modes = dict(res.scan_modes)
        self.session.flat_model = res.flat_model
        self.session.faults = list(res.faults)
        self.session.pattern_set = res.pattern_set
        self.session.unsaved_modules = False
        self.collections.clear()
        self.session.transcript.log_note(
            f"read_design: loaded '{res.design.top_module}' (id={res.design_id}) from {res.container_path}."
        )
        return str(res.container_path)

    def _h_verify_tsdb(self, parsed: ParsedCommandArgs) -> str:
        ok, issues = self._sync_tsdb().verify_tsdb(parsed.get("directory"))
        if ok:
            return "PASS"
        return "FAIL: " + "; ".join(issues)

    # --- Stage D Phase 28 Checkpointing & Exit Handlers ---

    def _h_write_flat_model(self, parsed: ParsedCommandArgs) -> str:
        if self.session.flat_model is None:
            raise TessentCommandError(
                "No flattened model available in active session to checkpoint.",
                code="CMD-405",
            )
        compress = self.checkpoints.options.compress and not parsed.flag("-no_compress")
        out_p = write_flat_model(
            self.session.flat_model,
            parsed.get("filename"),
            compress=compress,
            replace=parsed.flag("-replace"),
        )
        self.session.transcript.log_note(
            f"write_flat_model: saved '{self.session.flat_model.design_name}' "
            f"({self.session.flat_model.gate_count} gates) to {out_p}."
        )
        return str(out_p)

    def _h_read_flat_model(self, parsed: ParsedCommandArgs) -> str:
        p = Path(parsed.get("filename"))
        verify = self.checkpoints.options.verify_checksum and not parsed.flag("-no_verify")
        fm, meta = read_flat_model(p, verify_checksum=verify)
        self.session.flat_model = fm
        self.session._entered_analysis = True
        self.checkpoints.last_reloaded_flat_path = p
        self.session.transcript.log_note(
            f"read_flat_model: reloaded '{meta.design_name}' ({meta.gate_count} gates, "
            f"dffs={meta.dff_count}) without re-flattening."
        )
        return str(p)

    def _h_report_flat_model(self, parsed: ParsedCommandArgs) -> str:
        fm = self.session.flat_model
        if fm is None:
            return "// No flat_model loaded."
        diag_note = ""
        if self.last_flattening_result is not None:
            diag_note = (
                f", gate_level={self.flattener.options.gate_level}, "
                f"hier_pins={len(self.last_flattening_result.pin_to_gate_id)}, "
                f"warnings={self.last_flattening_result.warning_count}, "
                f"errors={self.last_flattening_result.error_count}"
            )
        return (
            f"// FlatModel: {fm.design_name}\n"
            f"//   gates={fm.gate_count}, pis={len(fm.pi_ids)}, pos={len(fm.po_ids)}, "
            f"dffs={len(fm.dff_ids)}, dlats={len(fm.dlat_ids)}, rams={len(fm.ram_ids)}{diag_note}"
        )

    def _h_create_flat_model(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No current design loaded; run read_verilog / set_current_design first.", code="CMD-404")
        base = self.flattener.options
        opts = FlatteningOptions(
            gate_level=str(parsed.get("-gate_level") or base.gate_level),
            context_no_rtl=parsed.flag("-no_rtl") or (self.session.context.design_level == DesignLevelFlag.NO_RTL),
            max_gate_warning_threshold=base.max_gate_warning_threshold,
            max_fanin_decomposition=base.max_fanin_decomposition,
            allow_dangling_inputs=base.allow_dangling_inputs,
            ignore_errors=parsed.flag("-ignore_errors") or base.ignore_errors,
        )
        res = self.flattener.flatten(self.session.design, options=opts)
        self.last_flattening_result = res
        self.session.flat_model = res.flat_model
        if self.session.design is not None and self.session.scan_modes:
            bind_edt_chain_gate_ids(res.flat_model, self.session.design, self.session.scan_modes)
        if self.session.design is not None:
            self.session.design.attributes["_flattening_diagnostics"] = list(res.diagnostics)
        if self.sdc.document.false_paths or self.sdc.document.multicycle_paths:
            self.sdc.map_to_flat_model(res.flat_model)
        if self.learning_engine.options.enabled:
            self.last_learning_result = self.learning_engine.analyze(
                res.flat_model,
                tied_signals=self.tied_signals,
                input_constraints=self.input_constraints,
                cell_constraints=self.cell_constraints,
            )
        self.session.transcript.log_note(
            f"create_flat_model ({opts.gate_level}): flattened '{res.flat_model.design_name}' "
            f"-> {res.flat_model.gate_count} primitive gates "
            f"(warnings={res.warning_count}, errors={res.error_count})."
        )
        return str(res.flat_model.gate_count)

    def _h_delete_flat_model(self, parsed: ParsedCommandArgs) -> str:
        self.session.flat_model = None
        self.last_flattening_result = None
        return ""
    def _h_set_gate_level(self, parsed: ParsedCommandArgs) -> str:
        lvl = str(parsed.get("level")).lower()
        self.flattener.options.gate_level = lvl
        return lvl

    def _h_set_flat_model_options(self, parsed: ParsedCommandArgs) -> str:
        o = self.flattener.options
        if "-gate_level" in parsed.options:
            o.gate_level = str(parsed.get("-gate_level")).lower()
        if "-max_gates" in parsed.options:
            o.max_gate_warning_threshold = int(parsed.get("-max_gates"))
        if "-allow_dangling_inputs" in parsed.options:
            o.allow_dangling_inputs = bool(parsed.get("-allow_dangling_inputs"))
        if "-ignore_errors" in parsed.options:
            o.ignore_errors = bool(parsed.get("-ignore_errors"))
        return f"gate_level={o.gate_level} max_gates={o.max_gate_warning_threshold} ignore_errors={o.ignore_errors}"

    def _h_set_checkpointing_options(self, parsed: ParsedCommandArgs) -> str:
        opts = self.checkpoints.set_options(
            enabled=parsed.get("-enabled"),
            compress=parsed.get("-compress"),
            verify_checksum=parsed.get("-verify_checksum"),
            auto_checkpoint_dir=parsed.get("-auto_checkpoint_dir"),
            checkpoint_on_mode_change=parsed.get("-checkpoint_on_mode_change"),
        )
        return f"enabled={opts.enabled} compress={opts.compress} verify={opts.verify_checksum}"

    def _h_write_design_checkpoint(self, parsed: ParsedCommandArgs) -> str:
        compress = self.checkpoints.options.compress and not parsed.flag("-no_compress")
        ctx = self.session.context
        out_p = write_design_checkpoint(
            parsed.get("filename"),
            design=self.session.design,
            flat_model=self.session.flat_model,
            scan_modes=self.session.scan_modes,
            faults=self.session.faults,
            pattern_set=self.session.pattern_set,
            drc_violations=self.session.drc_violations,
            context_base=ctx.base,
            context_sub=ctx.sub_context,
            context_level=ctx.design_level.value,
            system_mode=self.session.system_mode.value,
            entered_analysis=self.session._entered_analysis,
            has_fatal_drc_errors=self.session.has_fatal_drc_errors,
            attributes=self.attributes,
            compress=compress,
            replace=parsed.flag("-replace"),
        )
        self.session.unsaved_modules = False
        self.session.unsaved_patterns = False
        return str(out_p)

    def _h_restore_design(self, parsed: ParsedCommandArgs) -> str:
        p = Path(parsed.get("filename"))
        verify = self.checkpoints.options.verify_checksum and not parsed.flag("-no_verify")
        bundle = read_design_checkpoint(
            p, verify_checksum=verify, attributes=self.attributes
        )
        self.session.design = bundle.design
        self.session.flat_model = bundle.flat_model
        self.session.scan_modes = dict(bundle.scan_modes)
        self.session.faults = list(bundle.faults)
        self.session.pattern_set = bundle.pattern_set
        self.session.drc_violations = list(bundle.drc_violations)
        self.session.context = ContextSpec(
            base=bundle.context_base,
            sub_context=bundle.context_sub,
            design_level=DesignLevelFlag(bundle.context_level),
        )
        self.session.system_mode = SystemMode(bundle.system_mode)
        self.session._entered_analysis = bundle.entered_analysis
        self.session.has_fatal_drc_errors = bundle.has_fatal_drc_errors
        self.session.unsaved_modules = False
        self.session.unsaved_patterns = False
        self.collections.clear()
        self.checkpoints.last_restored_checkpoint = p
        self.session.transcript.log_note(
            f"restore_design: restored '{bundle.design.top_module if bundle.design else '<empty>'}' "
            f"[{self.session.context.full_display} | {self.session.prompt}] from {p}."
        )
        return str(p)

    def _h_exit(self, parsed: ParsedCommandArgs) -> str:
        code = int(parsed.get("code", 0) or 0)
        raise ShellExitRequest(code)

    def _tcl_quit(self, args: list[str]) -> str:
        code = int(args[0], 0) if args and not args[0].startswith("-") else 0
        raise ShellExitRequest(code)

    # --- Stage E Phase 29 Configuration Data Handlers ---

    def _h_read_config_data(self, parsed: ParsedCommandArgs) -> str:
        nodes = self.config.read_config_data(
            parsed.get("source"),
            is_text=parsed.flag("-inline"),
            merge=not parsed.flag("-replace"),
            validate=parsed.flag("-validate"),
            strict_unknown=parsed.flag("-strict"),
        )
        return format_tcl_list([n.key for n in nodes])

    def _h_write_config_data(self, parsed: ParsedCommandArgs) -> str:
        return self.config.write_config_data(
            parsed.get("output_file"),
            root_pattern=parsed.get("-pattern"),
            replace=parsed.flag("-replace"),
            include_defaults=parsed.flag("-include_defaults"),
        )

    def _h_report_config_data(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        levels = parsed.get("-levels")
        if pat:
            items = self.config.get_config_elements(pat)
            nodes = [n for _, n in items]
            return format_config_trees(nodes, max_depth=levels)
        return format_config_trees(self.config.roots, max_depth=levels)

    def _h_validate_config_data(self, parsed: ParsedCommandArgs) -> str:
        ok, errs = self.config.validate_config_data(
            path_pattern=parsed.get("pattern"),
            strict_unknown=parsed.flag("-strict"),
        )
        if not ok:
            raise ConstraintError(
                "Configuration validation failed:\n  " + "\n  ".join(errs),
                code="CONS-004",
            )
        return "PASS"

    def _h_get_config_elements(self, parsed: ParsedCommandArgs) -> str:
        names = self.config.get_config_element_names(
            parsed.get("pattern") or "*",
            base_path=parsed.get("-in_wrapper"),
            wrapper_type=parsed.get("-wrapper_type"),
        )
        return format_tcl_list(names)

    def _h_get_config_value(self, parsed: ParsedCommandArgs) -> str:
        elem = str(parsed.get("element"))
        prop = parsed.get("-name") or parsed.get("property")
        if prop is None and "/" in elem:
            # Allow compact path/property notation if tail matches an existing property
            parent, _, cand = elem.rpartition("/")
            try:
                val = self.config.get_config_value(parent, cand)
                return self._fmt_cfg_ret(val)
            except ConstraintError:
                pass
        val = self.config.get_config_value(elem, prop)
        return self._fmt_cfg_ret(val)

    @staticmethod
    def _fmt_cfg_ret(val: Any) -> str:
        if isinstance(val, bool):
            return "on" if val else "off"
        if isinstance(val, list):
            return format_tcl_list([str(x) for x in val])
        return str(val)

    def _h_set_config_value(self, parsed: ParsedCommandArgs) -> str:
        elem = str(parsed.get("element"))
        prop = parsed.get("-name")
        val = parsed.get("-value") if "-value" in parsed.options else parsed.get("value")
        if prop is None and "/" in elem:
            elem, _, prop = elem.rpartition("/")
        if prop is None or val is None:
            raise TessentCommandError(
                "set_config_value requires property name and value.",
                code="CMD-006",
            )
        res = self.config.set_config_value(elem, prop, val)
        return self._fmt_cfg_ret(res)

    def _h_add_config_element(self, parsed: ParsedCommandArgs) -> str:
        pairs = parsed.get("-values")
        vals: dict[str, Any] | None = None
        if pairs:
            vals = {k: v for k, v in zip(pairs[::2], pairs[1::2])}
        return self.config.add_config_element(
            parsed.get("element"),
            parent_path=parsed.get("-in_wrapper"),
            values=vals,
        )

    def _h_read_defaults_spec(self, parsed: ParsedCommandArgs) -> str:
        roots = self.config.read_defaults_specification(
            parsed.get("source"),
            is_text=parsed.flag("-inline"),
        )
        return format_tcl_list([r.key for r in roots])

    # --- Stage E Phase 30 TCD / ScanMode Handlers ---

    def _h_read_core_descriptions(self, parsed: ParsedCommandArgs) -> str:
        cores = self.tcd.read_core_descriptions(
            parsed.get("source"),
            is_text=parsed.flag("-inline"),
            merge=not parsed.flag("-replace"),
        )
        return format_tcl_list([c.core_name for c in cores])

    def _h_merge_core_descriptions(self, parsed: ParsedCommandArgs) -> str:
        cores = self.tcd.read_core_descriptions(
            parsed.get("source"),
            is_text=parsed.flag("-inline"),
            merge=True,
        )
        return format_tcl_list([c.core_name for c in cores])

    def _h_extract_or_create_tcd(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError(
                "No current design set; run set_current_design before extracting TCD.",
                code="CMD-405",
            )
        core = self.tcd.extract_from_design(
            self.session.design,
            scan_modes=self.session.scan_modes,
            module_name=parsed.get("core_name"),
            module_type=parsed.get("-module_type"),
            design_id=parsed.get("-design_id", "gate"),
        )
        return core.core_name

    def _h_write_core_description(self, parsed: ParsedCommandArgs) -> str:
        cname = parsed.get("-core")
        if cname is None and self.session.design is not None:
            cname = self.session.design.top_module
        if self.session.design is not None and (cname not in self.tcd.cores or not self.tcd.cores):
            self.tcd.extract_from_design(
                self.session.design,
                scan_modes=self.session.scan_modes,
                module_name=cname,
                module_type=parsed.get("-module_type"),
                design_id=parsed.get("-design_id", "gate"),
            )
        return self.tcd.write_core_description(
            parsed.get("output_file"),
            core_name=cname,
            replace=parsed.flag("-replace"),
        )

    def _resolve_target_tcd(self, core_name: str | None) -> Any:
        if core_name and core_name in self.tcd.cores:
            return self.tcd.cores[core_name]
        if self.session.design is not None and self.session.design.top_module in self.tcd.cores:
            return self.tcd.cores[self.session.design.top_module]
        if len(self.tcd.cores) == 1:
            return next(iter(self.tcd.cores.values()))
        if not self.tcd.cores:
            raise ConstraintError("No core description loaded; run read_core_descriptions first.", code="CONS-002")
        return next(iter(self.tcd.cores.values()))

    def _h_verify_tcd_scan(self, parsed: ParsedCommandArgs) -> str:
        core = self._resolve_target_tcd(parsed.get("core"))
        ok, diags = verify_tcd_scan(
            core,
            self.session.design,
            raise_on_error=not parsed.flag("-no_error"),
        )
        if ok:
            return "PASS"
        return "\n".join(diags)

    def _h_set_external_capture_options(self, parsed: ParsedCommandArgs) -> str:
        mode = parsed.get("-mode")
        pll_cycles = parsed.get("-pll_cycles")
        fcm = parsed.get("-fast_capture_mode")
        if mode is not None:
            self.procfile.document.options["external_capture_mode"] = str(mode)
        if pll_cycles is not None:
            cycs = int(pll_cycles)
            if cycs < 1:
                raise ConstraintError("pll_cycles must be >= 1.", code="CONS-004")
            self.procfile.document.options["pll_cycles"] = cycs
            self.procfile.document.options["occ_capture_cycles"] = cycs
        if fcm is not None:
            self.procfile.document.options["fast_capture_mode"] = str(fcm).lower() == "on"
        eff_mode = self.procfile.document.options.get("external_capture_mode", "auto")
        eff_cycs = self.procfile.document.options.get("pll_cycles", 2)
        eff_fcm = self.procfile.document.options.get("fast_capture_mode", False)
        return (
            f"// Note: set_external_capture_options: mode={eff_mode}, "
            f"pll_cycles={eff_cycs}, fast_capture_mode={'on' if eff_fcm else 'off'}."
        )

    def _h_get_external_capture_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        eff_mode = self.procfile.document.options.get("external_capture_mode", "auto")
        eff_cycs = self.procfile.document.options.get("pll_cycles", 2)
        eff_fcm = self.procfile.document.options.get("fast_capture_mode", False)
        return (
            f"mode {eff_mode} pll_cycles {eff_cycs} "
            f"fast_capture_mode {'on' if eff_fcm else 'off'}"
        )

    def _h_import_scan_mode(self, parsed: ParsedCommandArgs) -> str:
        core = self._resolve_target_tcd(parsed.get("-core"))
        bundle = import_scan_mode_from_tcd(
            core,
            mode_name=parsed.get("mode_name"),
            prefix=parsed.get("-prefix", ""),
        )
        self.session.scan_modes.update(bundle.scan_modes)
        fcm_arg = parsed.get("-fast_capture_mode")
        fast_cap = (
            str(fcm_arg).lower() == "on"
            if fcm_arg is not None
            else (core.module_type == "occ")
        )
        self.procfile.document.options["fast_capture_mode"] = fast_cap
        if fast_cap or core.module_type == "occ":
            if not hasattr(self, "simulation_options"):
                from agent_mama.sim import SimulationOptions

                self.simulation_options = SimulationOptions()
            for cname, cmeta in bundle.clocks.items():
                per_ps = int(round(float(cmeta.get("period", 10.0)) * 1000.0))
                self.simulation_options.monitors.occ_clock_periods_ps[cname] = per_ps
        if self.session.design is not None:
            clks = self.session.design.attributes.setdefault("clocks", {})
            for cname, cmeta in bundle.clocks.items():
                c_entry = dict(cmeta)
                if core.module_type == "occ" or fast_cap:
                    c_entry["is_occ"] = True
                clks[cname] = c_entry
            dsigs = self.session.design.attributes.setdefault("dft_signals", {})
            dsigs.update(bundle.dft_signals)
            self.session.design.attributes["tcd_procedures"] = dict(bundle.procedures)
        self.collections.clear()
        self.session.transcript.log_note(
            f"import_scan_mode: configured {len(bundle.scan_modes)} mode(s), "
            f"{bundle.scan_chains_count} chain(s), {len(bundle.clocks)} clock(s) "
            f"(fast_capture_mode={'on' if fast_cap else 'off'})."
        )
        return format_tcl_list(sorted(bundle.scan_modes.keys()))

    def _h_delete_core_descriptions(self, parsed: ParsedCommandArgs) -> str:
        cname = parsed.get("core_name")
        if cname is None:
            self.tcd.clear()
        else:
            self.tcd.cores.pop(cname, None)
        return ""
    def _h_report_tcd_clocks(self, parsed: ParsedCommandArgs) -> str:
        c = self._resolve_target_tcd(parsed.get("core"))
        clks = [*c.clocks, *[clk for m in c.scan_modes.values() for clk in m.clocks]]
        return "\n".join(f"Clock {k.pin} off_state={k.off_state} period={k.period}" for k in clks)

    def _h_report_tcd_modes(self, parsed: ParsedCommandArgs) -> str:
        c = self._resolve_target_tcd(parsed.get("core"))
        return "\n".join(
            f"Mode({mid}) type={m.mode_type} chains={len(m.chains)}"
            for mid, m in c.scan_modes.items()
        )

    def _h_report_tcd_chains(self, parsed: ParsedCommandArgs) -> str:
        c = self._resolve_target_tcd(parsed.get("core"))
        lines: list[str] = []
        for mid, m in c.scan_modes.items():
            for ch in m.chains:
                lines.append(f"{mid}:{ch.chain_id} si={ch.scan_in_pin} so={ch.scan_out_pin} len={ch.length}")
        return "\n".join(lines)

    def _h_add_scan_mode(self, parsed: ParsedCommandArgs) -> str:
        mname = str(parsed.get("mode_name"))
        epin = parsed.get("-enable_pin")
        epol = str(parsed.get("-enable_polarity", "1"))
        is_int = not parsed.flag("-external")
        raw_fams = parsed.get("-chain_families") or ()
        if isinstance(raw_fams, str):
            fams = [f.strip() for f in raw_fams.split(",") if f.strip()]
        else:
            fams = [str(f) for item in raw_fams for f in (item if isinstance(item, (list, tuple)) else [item])]
        mode = self.scan_planner.register_mode(
            self.session.scan_modes,
            mname,
            enable_pin=epin,
            enable_polarity=epol,
            is_internal=is_int,
            chain_families=fams,
            edt_instance=parsed.get("-edt_instance"),
        )
        if self.session.design is not None:
            sm_attr = self.session.design.attributes.setdefault("scan_modes", {})
            sm_attr[mname] = mode.to_dict()
        return mname

    def _h_delete_scan_mode(self, parsed: ParsedCommandArgs) -> str:
        mname = parsed.get("mode_name")
        if mname is None:
            self.session.scan_modes.clear()
            if self.session.design is not None:
                self.session.design.attributes["scan_modes"] = {}
        else:
            self.session.scan_modes.pop(mname, None)
            if self.session.design is not None and "scan_modes" in self.session.design.attributes:
                self.session.design.attributes["scan_modes"].pop(mname, None)
        return ""

    def _h_report_scan_modes(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        if not self.session.scan_modes:
            if self.last_scan_plan and self.last_scan_plan.mode_plans:
                lines = []
                for k, mp in sorted(self.last_scan_plan.mode_plans.items()):
                    if pat and pat not in k:
                        continue
                    cnames = ",".join(c.name for c in mp.chains) or "<none>"
                    tot_len = sum(c.length for c in mp.chains)
                    lines.append(
                        f"ScanMode {k}: internal={mp.is_internal} families=default "
                        f"chains={len(mp.chains)} bits={tot_len} chain_names=[{cnames}] enable={{}}"
                    )
                return "\n".join(lines) if lines else "// No matching scan modes."
            return "// No explicit scan modes declared (default internal mode active)."
        lines = []
        for k, v in sorted(self.session.scan_modes.items()):
            if pat and pat not in k:
                continue
            cnames = ",".join(c.name for c in v.chains) or "<none>"
            tot_len = sum(max(c.length, len(c.element_gate_ids)) for c in v.chains)
            lines.append(
                f"ScanMode {k}: internal={v.is_internal} families={','.join(v.chain_families)} "
                f"chains={len(v.chains)} bits={tot_len} chain_names=[{cnames}] enable={v.mode_enable or '{}'}"
            )
        return "\n".join(lines) if lines else "// No matching scan modes."

    # --- Phase 31: Test Procedure (.testproc) & Timing Handlers ---

    def _h_read_procfile(self, parsed: ParsedCommandArgs) -> str:
        replace_flag = True if ("-replace" in parsed.options or not self.procfile.document.procedures) else True
        doc = self.procfile.read_procfile(
            parsed.get("source", ""),
            is_text=parsed.flag("-inline"),
            replace=replace_flag,
        )
        self.session.transcript.log_note(
            f"read_procfile: loaded {len(doc.timeplates)} timeplate(s), "
            f"{len(doc.procedures)} procedure(s), {len(doc.capture_procedures)} capture procedure(s)."
        )
        return format_tcl_list(sorted([*doc.procedures.keys(), *doc.capture_procedures.keys()]))

    def _h_write_procfile(self, parsed: ParsedCommandArgs) -> str:
        period = float(parsed.get("-period", self.procfile.document.options.get("default_period", 100.0)))
        if "-period" in parsed.options:
            self.procfile.document.options["default_period"] = period
        core = None
        if self.session.design is not None:
            core = self.tcd.cores.get(self.session.design.top_module)
        if not self.procfile.document.timeplates and not self.procfile.document.procedures:
            self.procfile.generate_from_design(
                self.session.design,
                scan_modes=self.session.scan_modes,
                core=core,
                period=period,
            )
        return self.procfile.write_procfile(
            parsed.get("output_file"),
            replace=parsed.flag("-replace"),
            design=self.session.design,
            scan_modes=self.session.scan_modes,
            core=core,
        )

    def _h_validate_procfile(self, parsed: ParsedCommandArgs) -> str:
        ok, diags = self.procfile.validate(
            design=self.session.design,
            check_timing=not parsed.flag("-skip_timing"),
            raise_on_error=not parsed.flag("-no_error"),
        )
        return "PASS" if ok else "\n".join(diags)

    def _h_add_timeplate(self, parsed: ParsedCommandArgs) -> str:
        pulses: list[PulseSpec] = []
        raw_pulses = parsed.options.get("-pulse") or []
        if raw_pulses and not isinstance(raw_pulses[0], (list, tuple)):
            raw_pulses = [raw_pulses]
        for entry in raw_pulses:
            parts = [str(x) for x in entry]
            if len(parts) < 3:
                raise TessentCommandError(
                    "add_timeplate -pulse requires {pin offset width [polarity]}.",
                    code="CMD-005",
                )
            pol = parts[3] if len(parts) >= 4 else "1"
            off_s = "1" if pol == "0" else "0"
            pulses.append(
                PulseSpec(pin=parts[0], offset=float(parts[1]), width=float(parts[2]), off_state=off_s, polarity=pol)
            )
        tp = self.procfile.add_timeplate(
            parsed.get("name"),
            period=float(parsed.get("-period", self.procfile.document.options.get("default_period", 100.0))),
            force_pi=float(parsed.get("-force_pi", 0.0)),
            measure_po=float(parsed.get("-measure_po", 40.0)),
            pulses=pulses,
            replace=parsed.flag("-replace") or parsed.get("name") in self.procfile.document.timeplates,
        )
        return tp.name

    def _h_report_timeplates(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        lines = []
        for name, tp in sorted(self.procfile.document.timeplates.items()):
            if pat and pat not in name:
                continue
            p_names = ",".join(sorted(tp.pulses.keys()))
            lines.append(
                f"Timeplate {name}: period={tp.period} force_pi={tp.force_pi} measure_po={tp.measure_po} pulses=[{p_names}]"
            )
        return "\n".join(lines)

    def _h_add_procedure(self, parsed: ParsedCommandArgs) -> str:
        proc = self.procfile.add_procedure(
            parsed.get("name"),
            timeplate_name=parsed.get("-timeplate"),
            kind=parsed.get("-kind"),
            body_text=parsed.get("-body"),
            replace=True,
        )
        return proc.name

    def _h_set_capture_procedure(self, parsed: ParsedCommandArgs) -> str:
        proc = self.procfile.add_procedure(
            parsed.get("name"),
            timeplate_name=parsed.get("-timeplate"),
            kind="named_capture",
            body_text=parsed.get("-body"),
            replace=True,
        )
        self.atpg_engine.options.transition.capture_procedure = proc.name
        return proc.name

    def _h_delete_procedures(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        if pat is None:
            self.procfile.document.procedures.clear()
            self.procfile.document.capture_procedures.clear()
        else:
            self.procfile.document.procedures.pop(pat, None)
            self.procfile.document.capture_procedures.pop(pat, None)
        return ""
    def _h_report_procedures(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        all_p = {**self.procfile.document.procedures, **self.procfile.document.capture_procedures}
        lines = []
        for name, pr in sorted(all_p.items()):
            if pat and pat not in name:
                continue
            lines.append(
                f"Procedure {name} ({pr.kind}): timeplate={pr.timeplate_name} statements={len(pr.statements)}"
            )
        return "\n".join(lines)

    def _h_report_capture_procedures(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        lines = []
        for name, pr in sorted(self.procfile.document.capture_procedures.items()):
            if pat and pat not in name:
                continue
            lines.append(
                f"CaptureProcedure {name}: timeplate={pr.timeplate_name} statements={len(pr.statements)}"
            )
        return "\n".join(lines)

    def _h_add_capture_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        val = str(parsed.get("value", "0"))
        self.procfile.document.capture_constraints[pin] = val
        return f"{pin}={val}"

    def _h_delete_capture_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.procfile.document.capture_constraints.clear()
        else:
            self.procfile.document.capture_constraints.pop(pin, None)
        return ""
    def _h_add_shift_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        val = str(parsed.get("value", "0"))
        self.procfile.document.shift_constraints[pin] = val
        return f"{pin}={val}"

    def _h_delete_shift_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.procfile.document.shift_constraints.clear()
        else:
            self.procfile.document.shift_constraints.pop(pin, None)
        return ""
    def _h_add_test_setup_sequences(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        val = str(parsed.get("value", "1"))
        self.procfile.document.test_setup_sequences.append((pin, val))
        return f"{pin}={val}"

    def _h_delete_test_setup_sequences(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.procfile.document.test_setup_sequences.clear()
        else:
            self.procfile.document.test_setup_sequences = [
                pair for pair in self.procfile.document.test_setup_sequences if pair[0] != pin
            ]
        return ""
    def _h_set_proc_option(self, key: str, value: Any) -> str:
        if value is not None:
            self.procfile.document.options[key] = value
        return str(self.procfile.document.options.get(key, ""))

    # --- Phase 32: SDC Timing Constraints & Exceptions Handlers ---

    def _h_read_sdc(self, parsed: ParsedCommandArgs) -> str:
        doc = self.sdc.read_sdc(
            parsed.get("source", ""),
            is_text=parsed.flag("-inline"),
            merge=parsed.flag("-merge"),
        )
        if self.session.flat_model is not None:
            self.sdc.map_to_flat_model(self.session.flat_model)
        self.session.transcript.log_note(
            f"read_sdc: loaded {len(doc.clocks)} clock(s), {len(doc.generated_clocks)} gen_clock(s), "
            f"{len(doc.false_paths)} false_path(s), {len(doc.multicycle_paths)} multicycle_path(s)."
        )
        return format_tcl_list(sorted([*doc.clocks.keys(), *doc.generated_clocks.keys()]))

    def _h_write_sdc(self, parsed: ParsedCommandArgs) -> str:
        dname = self.session.design.top_module if self.session.design is not None else None
        return self.sdc.write_sdc(
            parsed.get("output_file"),
            design_name=dname,
            post_dft=parsed.flag("-post_dft"),
            replace=parsed.flag("-replace"),
        )

    def _h_write_core_timing_constraints(self, parsed: ParsedCommandArgs) -> str:
        dname = self.session.design.top_module if self.session.design is not None else None
        core = self.tcd.cores.get(dname) if dname else None
        self.sdc.extract_sdc(self.session.design, scan_modes=self.session.scan_modes, core=core)
        return self.sdc.write_sdc(
            parsed.get("output_file"),
            design_name=dname,
            post_dft=True,
            replace=parsed.flag("-replace"),
        )

    def _h_extract_sdc(self, parsed: ParsedCommandArgs) -> str:
        if parsed.flag("-replace"):
            self.sdc.reset()
        dname = self.session.design.top_module if self.session.design is not None else None
        core = self.tcd.cores.get(dname) if dname else None
        doc = self.sdc.extract_sdc(self.session.design, scan_modes=self.session.scan_modes, core=core)
        if self.session.flat_model is not None:
            self.sdc.map_to_flat_model(self.session.flat_model)
        return f"Extracted {len(doc.clocks)} clock(s), {len(doc.case_analyses)} case_analysis constraint(s)."

    def _h_check_sdc_consistency(self, parsed: ParsedCommandArgs) -> str:
        ok, diags = check_sdc_consistency(
            self.sdc.document,
            self.session.design,
            raise_on_error=not parsed.flag("-no_error"),
        )
        return "PASS" if ok else "\n".join(diags)

    def _h_report_sdc_clocks(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        lines = []
        for ck in self.sdc.document.clocks.values():
            if not pat or pat in ck.name:
                lines.append(f"Clock {ck.name}: period={ck.period} targets={list(ck.targets)}")
        for gk in self.sdc.document.generated_clocks.values():
            if not pat or pat in gk.name:
                lines.append(
                    f"GeneratedClock {gk.name}: source={gk.source} div={gk.divide_by} mult={gk.multiply_by}"
                )
        return "\n".join(lines)

    def _h_set_case_analysis_from_sdc(self, parsed: ParsedCommandArgs) -> str:
        applied: list[str] = []
        if self.session.design is not None:
            ca_map = self.session.design.attributes.setdefault("sdc_case_analysis", {})
            for ca in self.sdc.document.case_analyses:
                for tgt in ca.targets:
                    ca_map[tgt] = ca.value
                    applied.append(f"{tgt}={ca.value}")
        return format_tcl_list(applied)

    def _expand_sdc_spec_tokens(self, raw: Any) -> tuple[str, ...]:
        if raw is None:
            return ()
        items = raw if isinstance(raw, (list, tuple)) else [raw]
        out: list[str] = []
        for it in items:
            s = str(it).strip()
            if s.startswith("_col_"):
                try:
                    col = self.collections.registry.get(s)
                    for obj in col.objects:
                        fn = getattr(obj, "full_name", None) or getattr(obj, "name", None)
                        if fn:
                            out.append(str(fn))
                    continue
                except Exception:
                    pass
            if s:
                out.append(s)
        return tuple(out)

    def _h_add_false_paths(self, parsed: ParsedCommandArgs) -> str:
        from_sp = self._expand_sdc_spec_tokens(parsed.get("-from"))
        to_sp = self._expand_sdc_spec_tokens(parsed.get("-to"))
        thru_raw = parsed.options.get("-through") or ()
        thru_sp = [self._expand_sdc_spec_tokens(stage) for stage in thru_raw]
        exc = self.sdc.add_false_path(
            from_specs=from_sp,
            through_specs=thru_sp,
            to_specs=to_sp,
        )
        if self.session.flat_model is not None:
            self.sdc.map_to_flat_model(self.session.flat_model)
        return exc.exception_id

    def _h_add_multicycle_paths(self, parsed: ParsedCommandArgs) -> str:
        from_sp = self._expand_sdc_spec_tokens(parsed.get("-from"))
        to_sp = self._expand_sdc_spec_tokens(parsed.get("-to"))
        thru_raw = parsed.options.get("-through") or ()
        thru_sp = [self._expand_sdc_spec_tokens(stage) for stage in thru_raw]
        exc = self.sdc.add_multicycle_path(
            int(parsed.get("cycles", 2)),
            from_specs=from_sp,
            through_specs=thru_sp,
            to_specs=to_sp,
            setup=True if ("-setup" in parsed.options or not parsed.flag("-hold")) else False,
            hold=parsed.flag("-hold"),
        )
        if self.session.flat_model is not None:
            self.sdc.map_to_flat_model(self.session.flat_model)
        return exc.exception_id

    def _h_report_false_paths(self, parsed: ParsedCommandArgs) -> str:
        eid = parsed.get("exception_id")
        lines = []
        for fp in self.sdc.document.false_paths:
            if eid and fp.exception_id != eid:
                continue
            lines.append(
                f"{fp.exception_id}: from={list(fp.from_specs)} through={[list(t) for t in fp.through_specs]} to={list(fp.to_specs)}"
            )
        return "\n".join(lines)

    def _h_report_multicycle_paths(self, parsed: ParsedCommandArgs) -> str:
        eid = parsed.get("exception_id")
        lines = []
        for mcp in self.sdc.document.multicycle_paths:
            if eid and mcp.exception_id != eid:
                continue
            lines.append(
                f"{mcp.exception_id} (x{mcp.cycles}): from={list(mcp.from_specs)} through={[list(t) for t in mcp.through_specs]} to={list(mcp.to_specs)}"
            )
        return "\n".join(lines)

    def _h_get_atpg_sdc_masking(self, parsed: ParsedCommandArgs) -> str:
        if self.session.flat_model is not None and not self.sdc.mapped_cones:
            self.sdc.map_to_flat_model(self.session.flat_model)
        masked_ends: list[str] = []
        for cone in self.sdc.mapped_cones:
            if cone.mask_strobe and cone.blocked_cone_gate_ids:
                masked_ends.append(
                    f"{cone.exception_id}:{cone.kind}:gates={len(cone.blocked_cone_gate_ids)}:ends={list(cone.end_gate_ids)}"
                )
        return "\n".join(masked_ends)

    # --- Phase 33: UPF / CPF Power-Aware Handlers ---

    def _h_read_power_intent(self, parsed: ParsedCommandArgs, *, fmt: str) -> str:
        target_design = None if parsed.flag("-no_populate") else self.session.design
        doc = self.upf.read_power_intent(
            parsed.get("source", ""),
            fmt=fmt,
            is_text=parsed.flag("-inline"),
            design=target_design,
        )
        if target_design is not None:
            target_design.attributes["_upf_doc"] = doc
            for hp, inst, _ in target_design.iter_hierarchy():
                if "power_domain_name" in inst.attributes:
                    self.attributes.set_value(
                        "instance", hp, "power_domain_name", inst.attributes["power_domain_name"]
                    )
                    self.attributes.set_value(
                        "instance", hp, "power_domain_island", inst.attributes["power_domain_island"]
                    )
        self.session.transcript.log_note(
            f"read_{fmt}: loaded {len(doc.domains)} domain(s), "
            f"{len(doc.isolation_rules)} isolation rule(s), {len(doc.level_shifters)} level shifter(s), "
            f"{len(doc.retention_rules)} retention rule(s)."
        )
        return format_tcl_list(sorted(doc.domains.keys()))

    def _h_check_power_domains(self, parsed: ParsedCommandArgs) -> str:
        findings = self.upf.check_domains(
            self.session.design,
            scan_modes=self.session.scan_modes,
            raise_on_error=not parsed.flag("-no_error"),
        )
        if not findings:
            return "PASS"
        return "\n".join(f"[{f.rule_id}] {f.message}" for f in findings)

    def _h_report_power_domains(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        lines = []
        for dom in sorted(self.upf.document.domains.values(), key=lambda d: d.name):
            if pat and pat not in dom.name:
                continue
            lines.append(
                f"Domain {dom.name}: island={dom.island_name} voltage={dom.nominal_voltage}V "
                f"switchable={dom.is_switchable} supply={dom.primary_supply}"
            )
        return "\n".join(lines)

    def _h_report_isolation_cells(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        return "\n".join(
            f"Isolation {r.name}: domain={r.domain} clamp={r.clamp_value} signal={r.isolation_signal}"
            for r in sorted(self.upf.document.isolation_rules.values(), key=lambda x: x.name)
            if not pat or pat in r.name or pat in r.domain
        )

    def _h_report_level_shifters(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        return "\n".join(
            f"LevelShifter {r.name}: domain={r.domain} rule={r.rule} applies_to={r.applies_to}"
            for r in sorted(self.upf.document.level_shifters.values(), key=lambda x: x.name)
            if not pat or pat in r.name or pat in r.domain
        )

    def _h_report_retention_cells(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        return "\n".join(
            f"Retention {r.name}: domain={r.domain} save={r.save_signal} restore={r.restore_signal}"
            for r in sorted(self.upf.document.retention_rules.values(), key=lambda x: x.name)
            if not pat or pat in r.name or pat in r.domain
        )

    def _h_set_power_domain_options(self, parsed: ParsedCommandArgs) -> str:
        if "-enforce_chain_split_by_domain" in parsed.options:
            self.upf.document.options["enforce_chain_split_by_domain"] = parsed.options[
                "-enforce_chain_split_by_domain"
            ]
        if "-auto_populate_attributes" in parsed.options:
            self.upf.document.options["auto_populate_attributes"] = parsed.options[
                "-auto_populate_attributes"
            ]
        return format_tcl_list(
            [f"{k}={v}" for k, v in sorted(self.upf.document.options.items())]
        )

    # --- Phase 34: ScanDEF & Appendix A Parameter File Handlers ---

    def _h_write_scan_order(self, parsed: ParsedCommandArgs) -> str:
        return self.scandef.write_scan_order(
            parsed.get("output_file"),
            design=self.session.design,
            scan_modes=self.session.scan_modes,
            flat_model=self.session.flat_model,
            order_mode=str(parsed.get("-order", "floating")),
            mode_name=parsed.get("-mode"),
            replace=parsed.flag("-replace"),
        )

    def _h_read_scan_order(self, parsed: ParsedCommandArgs) -> str:
        doc, count = self.scandef.read_scan_order(
            parsed.get("source", ""),
            is_text=parsed.flag("-inline"),
            design=self.session.design,
            scan_modes=self.session.scan_modes,
            flat_model=self.session.flat_model,
        )
        self.session.transcript.log_note(
            f"read_scan_order: loaded {len(doc.chains)} ScanDEF chain(s), updated {count} element position(s)."
        )
        return format_tcl_list(sorted(doc.chains.keys()))

    def _h_set_parameter_file(self, parsed: ParsedCommandArgs) -> str:
        doc = self.paramfile.set_parameter_file(
            parsed.get("source", ""),
            is_text=parsed.flag("-inline"),
            merge=parsed.flag("-merge"),
        )
        self.session.transcript.log_note(
            f"set_parameter_file: applied {len(doc.values)} Appendix A parameter override(s)."
        )
        return format_tcl_list(sorted(doc.values.keys()))

    def _h_write_patterns(self, parsed: ParsedCommandArgs) -> str:
        return execute_write_patterns(self, parsed)

    def _h_read_patterns(self, parsed: ParsedCommandArgs) -> str:
        return execute_read_patterns(self, parsed)

    def _h_create_patterns_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_create_patterns_specification(self, parsed)

    def _h_process_patterns_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_process_patterns_specification(self, parsed)

    def _h_report_patterns_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_patterns_specification(self, parsed)

    def _h_check_patterns_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_check_patterns_specification(self, parsed)

    def _h_delete_patterns_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_delete_patterns_specification(self, parsed)

    # --- Stage F Phase 36: Static Learning & Constraint Handlers ---

    @staticmethod
    def _parse_constraint_pair(a1: str, a2: str | None, default_val: str = "0") -> tuple[str, str]:
        u1 = a1.strip().upper()
        if u1 in ("0", "1", "CT0", "CT1") and a2:
            val = u1[-1]
            return a2.strip(), val
        if a2:
            u2 = a2.strip().upper()
            val = u2[-1] if u2 in ("0", "1", "CT0", "CT1") else default_val
            return a1.strip(), val
        return a1.strip(), default_val

    def _h_add_input_constraints(self, parsed: ParsedCommandArgs) -> str:
        default_v = "1" if parsed.flag("-C1") else "0"
        pin, val = self._parse_constraint_pair(parsed.get("arg1"), parsed.get("arg2"), default_v)
        if parsed.flag("-C0"):
            val = "0"
        elif parsed.flag("-C1"):
            val = "1"
        self.input_constraints[pin] = val
        self.last_learning_result = None
        return f"{pin}=CT{val}"

    def _h_delete_input_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.input_constraints.clear()
        else:
            self.input_constraints.pop(pin, None)
        self.last_learning_result = None
        return ""
    def _h_add_cell_constraints(self, parsed: ParsedCommandArgs) -> str:
        cell_pin, val = self._parse_constraint_pair(parsed.get("arg1"), parsed.get("arg2"), "0")
        self.cell_constraints[cell_pin] = val
        self.last_learning_result = None
        return f"{cell_pin}={val}"

    def _h_delete_cell_constraints(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.cell_constraints.clear()
        else:
            self.cell_constraints.pop(pin, None)
        self.last_learning_result = None
        return ""
    def _h_add_tied_signals(self, parsed: ParsedCommandArgs) -> str:
        pin, val = self._parse_constraint_pair(parsed.get("arg1"), parsed.get("arg2"), "0")
        self.tied_signals[pin] = val
        self.last_learning_result = None
        return f"{pin}={val}"

    def _h_delete_tied_signals(self, parsed: ParsedCommandArgs) -> str:
        pin = parsed.get("pin")
        if pin is None:
            self.tied_signals.clear()
        else:
            self.tied_signals.pop(pin, None)
        self.last_learning_result = None
        return ""
    def _h_set_static_learning(self, parsed: ParsedCommandArgs) -> str:
        mode = parsed.get("mode")
        if mode is not None:
            self.learning_engine.options.enabled = (str(mode).lower() == "on")
        if "-max_depth" in parsed.options:
            self.learning_engine.options.max_depth = int(parsed.get("-max_depth"))
        return f"enabled={'on' if self.learning_engine.options.enabled else 'off'} max_depth={self.learning_engine.options.max_depth}"

    def _h_set_learn_report(self, parsed: ParsedCommandArgs) -> str:
        raw_flags = parsed.positionals
        flags = self.learning_engine.set_learn_report(raw_flags or ["all"])
        return format_tcl_list(sorted(flags))

    def _h_report_learning(self, parsed: ParsedCommandArgs) -> str:
        if self.session.flat_model is None:
            return "// No flat_model loaded; run create_flat_model first."
        if parsed.flag("-refresh") or self.last_learning_result is None:
            self.last_learning_result = self.learning_engine.analyze(
                self.session.flat_model,
                tied_signals=self.tied_signals,
                input_constraints=self.input_constraints,
                cell_constraints=self.cell_constraints,
            )
        return self.last_learning_result.format_report(self.learning_engine.options.report_flags)

    # --- Stage F Phase 37: DRC Engine Handlers ---

    def _build_drc_context(self) -> DrcContext:
        if self.session.design is not None:
            if self.upf.document.domains:
                self.session.design.attributes["_upf_doc"] = self.upf.document
            if self.sdc.document.false_paths and "false_paths" not in self.session.design.attributes:
                self.session.design.attributes["false_paths"] = [
                    fp.to_dict() for fp in self.sdc.document.false_paths
                ]
        return DrcContext(
            design=self.session.design,
            flat_model=self.session.flat_model,
            cell_registry=self.cell_registry,
            scan_modes=self.session.scan_modes,
            procfile=self.procfile.document,
            learning=self.last_learning_result,
            tied_signals=self.tied_signals,
            input_constraints=self.input_constraints,
            cell_constraints=self.cell_constraints,
            pattern_set=self.session.pattern_set,
            context_string=self.session.context.context_string,
            tsdb_dir=self.session.tsdb_dir,
            handling_overrides=self.session.drc_handling_overrides,
            waived_occurrences=self.waived_drc_occurrences,
            options=self.drc_engine.options,
        )

    def _h_check_design_rules(self, parsed: ParsedCommandArgs) -> str:
        rep = self.drc_engine.check_design_rules(
            self._build_drc_context(),
            rule_filter=parsed.get("-rule"),
            ignore_errors=parsed.flag("-ignore_errors"),
            raise_on_error=False,
        )
        self.last_drc_report = rep
        self.session.drc_violations = list(rep.violations)
        self.session.has_fatal_drc_errors = rep.has_fatal_errors
        out = rep.format_tessent()
        self.session.transcript.log_note(
            f"check_design_rules: errors={rep.error_count}, warnings={rep.warning_count}, "
            f"notes={rep.note_count}, waived={rep.waived_count}."
        )
        return out

    def _h_report_drc_violations(self, parsed: ParsedCommandArgs) -> str:
        rf = parsed.get("rule_id")
        viols = self.session.drc_violations
        if rf:
            rf_up = rf.strip().upper()
            viols = [
                v
                for v in viols
                if v.rule_id.upper() == rf_up
                or v.occurrence_id.upper() == rf_up
                or v.rule_id.upper().startswith(rf_up)
            ]
        return format_drc_violations(viols)

    def _h_clear_drc_violations(self, parsed: ParsedCommandArgs) -> str:
        self.session.drc_violations.clear()
        self.session.has_fatal_drc_errors = False
        self.last_drc_report = None
        return ""
    def _h_waive_drc_violation(self, parsed: ParsedCommandArgs) -> str:
        occ = parsed.get("occurrence_id")
        self.waived_drc_occurrences.add(occ)
        for v in self.session.drc_violations:
            if v.occurrence_id == occ or v.rule_id == occ:
                v.waived = True
        self.session.has_fatal_drc_errors = any(
            v.severity == "Error" and not v.waived for v in self.session.drc_violations
        )
        return occ

    def _h_unwaive_drc_violation(self, parsed: ParsedCommandArgs) -> str:
        occ = parsed.get("occurrence_id")
        self.waived_drc_occurrences.discard(occ)
        for v in self.session.drc_violations:
            if v.occurrence_id == occ or v.rule_id == occ:
                v.waived = False
        self.session.has_fatal_drc_errors = any(
            v.severity == "Error" and not v.waived for v in self.session.drc_violations
        )
        return ""
    def _h_set_drc_analysis_options(self, parsed: ParsedCommandArgs) -> str:
        o = self.drc_engine.options
        if "-auto_check_on_analysis" in parsed.options:
            o.auto_check_on_analysis = bool(parsed.options["-auto_check_on_analysis"])
        if "-atpg_analysis" in parsed.options:
            o.atpg_analysis = bool(parsed.options["-atpg_analysis"])
        if "-verbose" in parsed.options:
            o.verbose = bool(parsed.options["-verbose"])
        return f"auto_check_on_analysis={o.auto_check_on_analysis} atpg_analysis={o.atpg_analysis} verbose={o.verbose}"

    def _h_write_drc_report(self, parsed: ParsedCommandArgs) -> str:
        txt = format_drc_violations(self.session.drc_violations) + "\n"
        out_f = parsed.get("output_file")
        if out_f:
            dest = Path(out_f)
            if dest.exists() and not parsed.flag("-replace"):
                raise TessentCommandError(
                    f"DRC report already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CMD-017",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(txt, encoding="utf-8")
        return txt

    # --- Stage F Phase 38: Scan Chain Tracing & Shadow/Latch Handlers ---

    def _run_scan_trace(self) -> ScanTraceResult:
        if self.session.flat_model is None and self.session.design is not None:
            flat_res = self.flattener.flatten(self.session.design)
            self.last_flattening_result = flat_res
            self.session.flat_model = flat_res.flat_model
        stitched_segs = (
            set(self.session.design.attributes.get("_stitched_scan_segments", ()))
            if self.session.design is not None
            else set()
        )
        active_segs = {k: v for k, v in self.scan_segments.items() if k not in stitched_segs}
        if self.session.design is not None:
            self.session.design.attributes["scan_segments"] = {
                k: v.to_dict() for k, v in active_segs.items()
            }
        tracer = ScanChainTracer(extra_segments=active_segs)
        res = tracer.trace(self._build_drc_context())
        self.last_trace_result = res
        return res

    def _h_add_scan_chains(self, parsed: ParsedCommandArgs) -> str:
        cname = parsed.get("chain_name") or (parsed.positionals[0] if parsed.positionals else "chain0")
        scan_in = parsed.get("-scan_in") or (parsed.positionals[1] if len(parsed.positionals) > 1 else "")
        scan_out = parsed.get("-scan_out") or (parsed.positionals[2] if len(parsed.positionals) > 2 else "")
        scan_enable = parsed.get("-scan_enable")
        mode_name = str(parsed.get("-mode") or "internal")
        clk_dom = parsed.get("-clock")
        length = parsed.get("-length")
        exp_inv = parsed.get("-expected_inversion")
        if not scan_in or not scan_out:
            raise TessentCommandError(
                f"add_scan_chains '{cname}' requires -scan_in and -scan_out.",
                code="CMD-006",
            )
        mode = self.session.scan_modes.setdefault(mode_name, ScanMode(name=mode_name))
        ch = ScanChain(
            name=str(cname),
            scan_in=str(scan_in),
            scan_out=str(scan_out),
            scan_enable=str(scan_enable) if scan_enable else None,
            mode_name=mode_name,
            clock_domain=str(clk_dom) if clk_dom else None,
        )
        replaced = False
        for idx, existing in enumerate(mode.chains):
            if existing.name == ch.name:
                mode.chains[idx] = ch
                replaced = True
                break
        if not replaced:
            mode.chains.append(ch)
        if self.session.design is not None:
            sc_map = self.session.design.attributes.setdefault("scan_chains", {})
            sc_map[ch.name] = {
                "scan_in": ch.scan_in,
                "scan_out": ch.scan_out,
                "scan_enable": ch.scan_enable,
                "mode_name": mode_name,
                "clock_domain": ch.clock_domain,
                "length": length,
                "expected_inversion": exp_inv,
            }
        return ch.name

    def _h_delete_scan_chains(self, parsed: ParsedCommandArgs) -> str:
        cname = parsed.get("chain_name")
        mode_filter = parsed.get("-mode")
        if parsed.flag("-all") or cname is None:
            for mname, mode in self.session.scan_modes.items():
                if mode_filter and mname != mode_filter:
                    continue
                mode.chains.clear()
            if self.session.design is not None and not mode_filter:
                self.session.design.attributes["scan_chains"] = {}
            self.last_trace_result = None
            return ""
        for mname, mode in self.session.scan_modes.items():
            if mode_filter and mname != mode_filter:
                continue
            mode.chains = [c for c in mode.chains if c.name != cname]
        if self.session.design is not None and "scan_chains" in self.session.design.attributes:
            self.session.design.attributes["scan_chains"].pop(cname, None)
        self.last_trace_result = None
        return cname

    def _h_report_scan_chains(self, parsed: ParsedCommandArgs) -> str:
        target = parsed.get("chain_name")
        mode_filter = parsed.get("-mode")
        verbose = parsed.flag("-verbose")
        mode_by_chain = {
            c.name: mname
            for mname, m in self.session.scan_modes.items()
            for c in m.chains
        }
        has_explicit = any(m.chains for m in self.session.scan_modes.values())
        if not has_explicit and self.last_scan_plan is not None:
            return self.last_scan_plan.format_chains_report(target, verbose=verbose)
        res = self._run_scan_trace()
        if res.chain_reports:
            if mode_filter:
                filtered_reports = {
                    cn: cr for cn, cr in res.chain_reports.items() if mode_by_chain.get(cn) == mode_filter
                }
                orig_reports = res.chain_reports
                try:
                    res.chain_reports = filtered_reports
                    return res.format_chains_report(target, verbose=verbose, mode_by_chain=mode_by_chain)
                finally:
                    res.chain_reports = orig_reports
            return res.format_chains_report(target, verbose=verbose, mode_by_chain=mode_by_chain)
        if self.last_scan_plan is not None:
            return self.last_scan_plan.format_chains_report(target, verbose=verbose)
        rows: list[str] = []
        for mode_name, mode in self.session.scan_modes.items():
            if mode_filter and mode_name != mode_filter:
                continue
            for ch in sorted(mode.chains, key=lambda c: c.name):
                if target and ch.name != target:
                    continue
                rows.append(
                    f"Chain {ch.name} mode={mode_name}: SI={ch.scan_in} SO={ch.scan_out} SE={ch.scan_enable or '<none>'}"
                )
        return "\n".join(rows) if rows else "// No scan chains defined."

    def _h_add_scan_segments(self, parsed: ParsedCommandArgs) -> str:
        sname = str(parsed.get("segment_name"))
        scan_in = parsed.get("-scan_in") or (parsed.positionals[1] if len(parsed.positionals) > 1 else "")
        scan_out = parsed.get("-scan_out") or (parsed.positionals[2] if len(parsed.positionals) > 2 else "")
        if not scan_in or not scan_out:
            raise TessentCommandError(
                f"add_scan_segments '{sname}' requires -scan_in and -scan_out.",
                code="CMD-006",
            )
        seg = ScanSegmentSpec(
            name=sname,
            scan_in=str(scan_in),
            scan_out=str(scan_out),
            scan_enable=str(parsed.get("-scan_enable")) if parsed.get("-scan_enable") else None,
            expected_length=parsed.get("-length"),
            clock_domain=str(parsed.get("-clock")) if parsed.get("-clock") else None,
            mode_name=str(parsed.get("-mode") or "internal"),
        )
        self.scan_segments[sname] = seg
        if self.session.design is not None:
            seg_map = self.session.design.attributes.setdefault("scan_segments", {})
            seg_map[sname] = seg.to_dict()
        return sname

    def _h_delete_scan_segments(self, parsed: ParsedCommandArgs) -> str:
        sname = parsed.get("segment_name")
        if parsed.flag("-all") or sname is None:
            self.scan_segments.clear()
            if self.session.design is not None:
                self.session.design.attributes["scan_segments"] = {}
            self.last_trace_result = None
            return ""
        self.scan_segments.pop(sname, None)
        if self.session.design is not None and "scan_segments" in self.session.design.attributes:
            self.session.design.attributes["scan_segments"].pop(sname, None)
        self.last_trace_result = None
        return sname

    def _h_report_scan_segments(self, parsed: ParsedCommandArgs) -> str:
        target = parsed.get("segment_name")
        res = self._run_scan_trace()
        if res.segment_reports:
            return res.format_segments_report(target)
        rows = [
            f"Segment {k}: SI={v.scan_in} SO={v.scan_out}"
            for k, v in sorted(self.scan_segments.items())
            if not target or k == target
        ]
        return "\n".join(rows) if rows else "// No scan segments defined."

    def _h_analyze_scan_chains(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        has_explicit = any(m.chains for m in self.session.scan_modes.values())
        target = parsed.get("chain_name")
        res = self._run_scan_trace()
        ctx = self._build_drc_context()

        if has_explicit:
            rep_t = self.drc_engine.check_design_rules(ctx, rule_filter="T", ignore_errors=True, raise_on_error=False)
            rep_d = self.drc_engine.check_design_rules(ctx, rule_filter="D", ignore_errors=True, raise_on_error=False)
            combined = list(rep_t.violations) + list(rep_d.violations)
            kept = [v for v in self.session.drc_violations if v.family not in ("T", "D")]
            self.session.drc_violations = kept + combined
            fatal = [v for v in combined if v.severity == "Error" and not v.waived]
            self.session.has_fatal_drc_errors = any(
                v.severity == "Error" and not v.waived for v in self.session.drc_violations
            )
            report_txt = res.format_chains_report(target)
            if res.segment_reports:
                report_txt += "\n" + res.format_segments_report()
            if fatal and not parsed.flag("-ignore_errors"):
                detail = "\n".join(f"// Error: [{v.rule_id}] ({v.occurrence_id}) {v.message}" for v in fatal)
                raise DrcViolationError(
                    f"analyze_scan_chains failed with {len(fatal)} trace DRC error(s):\n{detail}",
                    code="DRC-T",
                )
            if parsed.flag("-plan"):
                plan = self.scan_planner.plan(ctx, segments=self.scan_segments)
                self.last_scan_plan = plan
                if self.session.design is not None:
                    self.session.design.attributes["planned_scan_chains"] = [c.to_dict() for c in plan.all_chains]
                report_txt += "\n" + plan.format_chains_report(target, verbose=parsed.flag("-verbose"))
            return report_txt

        # Virtual scan chain planning preview inside ANALYSIS> (Phase 46 / M058)
        plan = self.scan_planner.plan(ctx, segments=self.scan_segments)
        self.last_scan_plan = plan
        if self.session.design is not None:
            self.session.design.attributes["planned_scan_chains"] = [c.to_dict() for c in plan.all_chains]
        out = plan.format_chains_report(target, verbose=parsed.flag("-verbose"))
        if res.segment_reports:
            out += "\n" + res.format_segments_report()
        self.session.transcript.log_note(
            f"analyze_scan_chains: planned {len(plan.all_chains)} chain(s) across {len(plan.mode_plans)} mode(s)."
        )
        return out

    def _h_verify_scan_chains(self, parsed: ParsedCommandArgs) -> str:
        res = self._run_scan_trace()
        ctx = self._build_drc_context()
        rep_t = self.drc_engine.check_design_rules(ctx, rule_filter="T", ignore_errors=True, raise_on_error=False)
        fatal = [v for v in rep_t.violations if v.severity == "Error" and not v.waived]
        if fatal and not parsed.flag("-ignore_errors"):
            detail = "\n".join(f"// Error: [{v.rule_id}] ({v.occurrence_id}) {v.message}" for v in fatal)
            raise DrcViolationError(
                f"verify_scan_chains failed with {len(fatal)} trace DRC error(s):\n{detail}",
                code="DRC-T",
            )
        report = res.format_chains_report(parsed.get("chain_name"))
        if parsed.flag("-simulate_shift"):
            target_ch = parsed.get("chain_name")
            names = [target_ch] if target_ch else sorted(res.chain_reports.keys())
            sim_lines: list[str] = []
            for cname in names:
                sres = simulate_serial_shift(
                    self.session.design,
                    self.session.flat_model,
                    cell_registry=self.cell_registry,
                    scan_modes=self.session.scan_modes,
                    chain_name=cname,
                    tied_signals=self.tied_signals,
                )
                sim_lines.append(
                    f"// Shift Sim {cname}: passed={sres.passed} latency={sres.latency_cycles} "
                    f"lockups={sres.lockup_count} races={len(sres.hold_races)}"
                )
                if not sres.passed and not parsed.flag("-ignore_errors"):
                    msg = sres.hold_races[0].message if sres.hold_races else f"expected={sres.input_vector} got={sres.shifted_out}"
                    raise DrcViolationError(
                        f"verify_scan_chains -simulate_shift failed on '{cname}': {msg}",
                        code="DRC-T",
                    )
            if sim_lines:
                report = f"{report}\n" + "\n".join(sim_lines)
        return report

    def _h_report_shadow_cells(self, parsed: ParsedCommandArgs) -> str:
        res = self._run_scan_trace()
        flt = parsed.get("instance")
        if not flt:
            return res.format_shadow_report()
        lines = [ln for ln in res.format_shadow_report().splitlines() if flt in ln or ln.startswith("//")]
        return "\n".join(lines)

    def _h_report_transparent_latches(self, parsed: ParsedCommandArgs) -> str:
        res = self._run_scan_trace()
        flt = parsed.get("instance")
        if not flt:
            return res.format_transparent_latches_report()
        lines = [
            ln for ln in res.format_transparent_latches_report().splitlines() if flt in ln or ln.startswith("//")
        ]
        return "\n".join(lines)

    def _h_set_scan_chain_order(self, parsed: ParsedCommandArgs) -> str:
        from array import array as _array

        cname = str(parsed.get("chain_name"))
        cells = list(parsed.get("-cells") or parsed.positionals[1:] or [])
        self.scan_chain_orders[cname] = [str(c) for c in cells]
        fm = self.session.flat_model
        for mode in self.session.scan_modes.values():
            ch = next((c for c in mode.chains if c.name == cname), None)
            if ch is not None and fm is not None:
                gids: list[int] = []
                for inst in self.scan_chain_orders[cname]:
                    gid = fm.hier_to_gate_id.get(inst)
                    if gid is None:
                        gid = next(
                            (g.gate_id for g in fm.gates if g.hier_instance == inst or g.name == inst),
                            None,
                        )
                    if gid is not None:
                        gids.append(gid)
                if gids:
                    ch.element_gate_ids = _array("i", gids)
        return format_tcl_list(self.scan_chain_orders[cname])

    def _h_get_scan_chain_order(self, parsed: ParsedCommandArgs) -> str:
        cname = parsed.get("chain_name")
        if cname and cname in self.scan_chain_orders:
            return format_tcl_list(self.scan_chain_orders[cname])
        res = self.last_trace_result
        if res and cname and cname in res.chain_reports:
            return format_tcl_list(list(res.chain_reports[cname].traced_instances))
        if cname:
            for mode in self.session.scan_modes.values():
                ch = next((c for c in mode.chains if c.name == cname), None)
                if ch is not None and self.session.flat_model is not None:
                    fm = self.session.flat_model
                    return format_tcl_list(
                        [fm.gates[g].hier_instance or fm.gates[g].name for g in ch.element_gate_ids]
                    )
        return ""

    # --- Stage F Phase 39: Clock Setup & DRC Backtrace Handlers ---

    def _h_analyze_drc_violation(self, parsed: ParsedCommandArgs) -> str:
        target = str(parsed.get("occurrence_id", "")).strip()
        tok_up = target.upper()
        match = next(
            (
                v
                for v in self.session.drc_violations
                if v.occurrence_id.upper() == tok_up or v.rule_id.upper() == tok_up
            ),
            None,
        )
        if match is None:
            raise TessentCommandError(
                f"DRC violation '{target}' not found in active session violations.",
                code="CMD-404",
            )
        self.last_analyzed_violation = match
        payload = self.drc_visualizer.analyze_violation(
            match,
            self._build_drc_context(),
            gate_report=self.gate_report_options,
        )
        self.last_visualization_payload = payload
        return payload.format_text(self.gate_report_options)

    def _h_add_clocks(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded; read_design first.", code="CMD-004")
        off_state = str(parsed.get("off_state", "0"))
        raw_pins = parsed.get("pins") or ()
        flat_pins: list[str] = []
        for item in raw_pins:
            if isinstance(item, (list, tuple)):
                flat_pins.extend(str(p) for p in item)
            else:
                flat_pins.append(str(item))
        if not flat_pins and len(parsed.positionals) > 1:
            flat_pins = [str(p) for p in parsed.positionals[1:]]
        period = parsed.get("-period")
        clks = self.session.design.attributes.setdefault("clocks", {})
        for pin in flat_pins:
            clks[pin] = {
                "off_state": off_state,
                "period": float(period) if period is not None else 100.0,
                "shift": parsed.flag("-shift"),
                "capture": parsed.flag("-capture"),
            }
        return format_tcl_list(flat_pins)

    def _h_delete_clocks(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        clks = self.session.design.attributes.setdefault("clocks", {})
        if parsed.flag("-all") or not parsed.get("pins"):
            clks.clear()
            return ""
        removed: list[str] = []
        for item in parsed.get("pins") or ():
            names = item if isinstance(item, (list, tuple)) else [item]
            for nm in names:
                if nm in clks:
                    clks.pop(str(nm), None)
                    removed.append(str(nm))
        return format_tcl_list(removed)

    def _h_report_clocks(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return "// No active design."
        clks = self.session.design.attributes.get("clocks", {})
        flt = parsed.get("pattern")
        if not clks:
            return "// No clocks declared."
        lines = [f"// Declared Clocks ({len(clks)}):"]
        for name, meta in sorted(clks.items()):
            if flt and flt not in name:
                continue
            off = meta.get("off_state", "0") if isinstance(meta, dict) else "0"
            per = meta.get("period", "?") if isinstance(meta, dict) else "?"
            lines.append(f"Clock {name}: off_state={off} period={per}")
        return "\n".join(lines)

    def _h_add_async_reset_signals(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        off_state = str(parsed.get("off_state", "0"))
        raw_pins = parsed.get("pins") or parsed.positionals[1:] or ()
        flat_pins: list[str] = []
        for item in raw_pins:
            if isinstance(item, (list, tuple)):
                flat_pins.extend(str(p) for p in item)
            else:
                flat_pins.append(str(item))
        rsts = self.session.design.attributes.setdefault("async_reset_signals", {})
        for p in flat_pins:
            rsts[p] = {"off_state": off_state}
        return format_tcl_list(flat_pins)

    def _h_delete_async_reset_signals(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        rsts = self.session.design.attributes.setdefault("async_reset_signals", {})
        if parsed.flag("-all") or not parsed.get("pins"):
            rsts.clear()
            return ""
        for item in parsed.get("pins") or ():
            for p in (item if isinstance(item, (list, tuple)) else [item]):
                rsts.pop(str(p), None)
        return ""

    def _h_add_gated_clocks(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        gclks = self.session.design.attributes.setdefault("gated_clocks", {})
        added: list[str] = []
        for item in parsed.get("instances") or ():
            for nm in (item if isinstance(item, (list, tuple)) else [item]):
                gclks[str(nm)] = {"enabled": True}
                added.append(str(nm))
        return format_tcl_list(added)

    def _h_delete_gated_clocks(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        gclks = self.session.design.attributes.setdefault("gated_clocks", {})
        if parsed.flag("-all") or not parsed.get("instances"):
            gclks.clear()
            return ""
        for item in parsed.get("instances") or ():
            for nm in (item if isinstance(item, (list, tuple)) else [item]):
                gclks.pop(str(nm), None)
        return ""

    def _h_add_clock_muxes(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        muxes = self.session.design.attributes.setdefault("clock_muxes", {})
        added: list[str] = []
        for item in parsed.get("instances") or ():
            for nm in (item if isinstance(item, (list, tuple)) else [item]):
                muxes[str(nm)] = {"managed": True}
                added.append(str(nm))
        return format_tcl_list(added)

    def _h_delete_clock_muxes(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        muxes = self.session.design.attributes.setdefault("clock_muxes", {})
        if parsed.flag("-all") or not parsed.get("instances"):
            muxes.clear()
            return ""
        for item in parsed.get("instances") or ():
            for nm in (item if isinstance(item, (list, tuple)) else [item]):
                muxes.pop(str(nm), None)
        return ""

    def _h_add_clock_groups(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        grps = self.session.design.attributes.setdefault("clock_groups", [])
        raw_grps = parsed.get("-group") or ()
        if not raw_grps and parsed.positionals:
            raw_grps = [parse_tcl_list(p) if ("{" in p or " " in p) else [p] for p in parsed.positionals]
        added = []
        for g in raw_grps:
            clist = [str(c) for c in (g if isinstance(g, (list, tuple)) else [g])]
            if clist:
                grps.append(clist)
                added.append(format_tcl_list(clist))
        return format_tcl_list(added)

    def _h_delete_clock_groups(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is not None:
            self.session.design.attributes["clock_groups"] = []
        return ""

    def _h_report_clock_groups(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return "// No active design."
        grps = self.session.design.attributes.get("clock_groups", [])
        if not grps:
            return "// No clock groups declared."
        return "\n".join(f"Group {i}: {' '.join(g)}" for i, g in enumerate(grps))

    def _h_add_clock_domain_crossings(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        src = parsed.get("-from") or (parsed.positionals[0] if len(parsed.positionals) > 0 else "")
        dst = parsed.get("-to") or (parsed.positionals[1] if len(parsed.positionals) > 1 else "")
        if not src or not dst:
            raise TessentCommandError("add_clock_domain_crossings requires -from and -to.", code="CMD-006")
        cdcs = self.session.design.attributes.setdefault("clock_domain_crossings", [])
        cdcs.append({"from": str(src), "to": str(dst)})
        return f"{src} -> {dst}"

    def _h_delete_clock_domain_crossings(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is not None:
            self.session.design.attributes["clock_domain_crossings"] = []
        return ""

    # --- Stage F Phase 40: Scannability & Non-Scan Handlers ---

    def _run_scannability_classification(self) -> ScannabilityReport:
        if self.session.flat_model is None and self.session.design is not None:
            flat_res = self.flattener.flatten(self.session.design)
            self.last_flattening_result = flat_res
            self.session.flat_model = flat_res.flat_model
        rep = classify_scan_elements(self._build_drc_context())
        self.last_scannability_report = rep
        if self.session.design is not None and rep.all_elements:
            self.session.design.attributes["scan_elements"] = [
                el.to_dict() for el in rep.all_elements.values()
            ]
        return rep

    def _h_report_scan_elements(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_scannability_classification()
        has_explicit = any(m.chains for m in self.session.scan_modes.values())
        if has_explicit:
            trace_res = self._run_scan_trace()
            for cname, crep in trace_res.chain_reports.items():
                for pos, gid in enumerate(crep.traced_gate_ids):
                    el = rep.all_elements.get(gid)
                    if el is not None and not el.chain_name:
                        el.chain_name = cname
                        el.chain_position = pos
        elif self.last_scan_plan is not None:
            for ch in self.last_scan_plan.all_chains:
                for pos, vel in enumerate(ch.elements):
                    el = rep.all_elements.get(vel.gate_id)
                    if el is not None and not el.chain_name:
                        el.chain_name = ch.name
                        el.chain_position = pos
        return rep.format_scan_elements_report(
            scannable_only=parsed.flag("-scannable"),
            non_scannable_only=parsed.flag("-non_scannable"),
            reason_filter=parsed.get("-reason"),
            name_pattern=parsed.get("patterns"),
        )

    def _h_report_nonscan_elements(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_scannability_classification()
        return rep.format_nonscan_report(
            class_filter=parsed.get("-class"),
            name_pattern=parsed.get("patterns"),
        )

    def _h_add_nonscan_cells(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        cls = str(parsed.get("-class") or "INIT0").upper()
        ns_map = self.session.design.attributes.setdefault("non_scan_cells", {})
        added: list[str] = []
        for item in parsed.get("instances") or ():
            for inst in (item if isinstance(item, (list, tuple)) else [item]):
                ns_map[str(inst)] = cls
                added.append(str(inst))
        self.session.design.attributes.pop("scan_elements", None)
        return format_tcl_list(added)

    def _h_delete_nonscan_cells(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        ns_map = self.session.design.attributes.setdefault("non_scan_cells", {})
        if parsed.flag("-all") or not parsed.get("instances"):
            ns_map.clear()
            self.session.design.attributes.pop("scan_elements", None)
            return ""
        for item in parsed.get("instances") or ():
            for inst in (item if isinstance(item, (list, tuple)) else [item]):
                ns_map.pop(str(inst), None)
        self.session.design.attributes.pop("scan_elements", None)
        return ""

    def _h_add_scan_exclusions(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        excl = list(self.session.design.attributes.get("scan_exclusions", []))
        added: list[str] = []
        for item in parsed.get("instances") or ():
            for inst in (item if isinstance(item, (list, tuple)) else [item]):
                if str(inst) not in excl:
                    excl.append(str(inst))
                added.append(str(inst))
        self.session.design.attributes["scan_exclusions"] = excl
        self.session.design.attributes.pop("scan_elements", None)
        return format_tcl_list(added)

    def _h_delete_scan_exclusions(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        if parsed.flag("-all") or not parsed.get("instances"):
            self.session.design.attributes["scan_exclusions"] = []
            self.session.design.attributes.pop("scan_elements", None)
            return ""
        drop = {
            str(inst)
            for item in (parsed.get("instances") or ())
            for inst in (item if isinstance(item, (list, tuple)) else [item])
        }
        cur = [x for x in self.session.design.attributes.get("scan_exclusions", []) if x not in drop]
        self.session.design.attributes["scan_exclusions"] = cur
        self.session.design.attributes.pop("scan_elements", None)
        return ""

    def _h_report_scan_exclusions(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return "// No active design."
        excl = self.session.design.attributes.get("scan_exclusions", [])
        if not excl:
            return "// No scan exclusions declared."
        return "// Scan Exclusions:\n" + "\n".join(f"  {x}" for x in sorted(excl))

    def _h_report_scan_cell_mapping(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_scannability_classification()
        if not rep.scan_cell_mapping and self.cell_registry.cell_count > 0:
            return self.cell_registry.report_dft_cell_selection_mapping()
        return rep.format_cell_mapping_report()

    def _h_report_multibit_scan_cells(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_scannability_classification()
        return rep.format_multibit_report()

    # --- Stage F Phase 41: Extended DRC Setup & X-Bounding Handlers ---

    def _h_add_write_controls(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        off = str(parsed.get("-off_state") or "0")
        wcs = self.session.design.attributes.setdefault("write_controls", {})
        added: list[str] = []
        for item in parsed.get("pins") or ():
            for p in (item if isinstance(item, (list, tuple)) else [item]):
                wcs[str(p)] = {"off_state": off}
                added.append(str(p))
        return format_tcl_list(added)

    def _h_delete_write_controls(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        wcs = self.session.design.attributes.setdefault("write_controls", {})
        if parsed.flag("-all") or not parsed.get("pins"):
            wcs.clear()
            return ""
        for item in parsed.get("pins") or ():
            for p in (item if isinstance(item, (list, tuple)) else [item]):
                wcs.pop(str(p), None)
        return ""

    def _h_add_tristate_busses(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        tb = list(self.session.design.attributes.get("tristate_busses", []))
        added: list[str] = []
        for item in parsed.get("nets") or ():
            for n in (item if isinstance(item, (list, tuple)) else [item]):
                if str(n) not in tb:
                    tb.append(str(n))
                added.append(str(n))
        self.session.design.attributes["tristate_busses"] = tb
        return format_tcl_list(added)

    def _h_delete_tristate_busses(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        if parsed.flag("-all") or not parsed.get("nets"):
            self.session.design.attributes["tristate_busses"] = []
            return ""
        drop = {
            str(n)
            for item in (parsed.get("nets") or ())
            for n in (item if isinstance(item, (list, tuple)) else [item])
        }
        self.session.design.attributes["tristate_busses"] = [
            x for x in self.session.design.attributes.get("tristate_busses", []) if x not in drop
        ]
        return ""

    def _h_add_bus_keepers(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        bk = set(self.session.design.attributes.get("bus_keepers", set()))
        added: list[str] = []
        for item in parsed.get("nets") or ():
            for n in (item if isinstance(item, (list, tuple)) else [item]):
                bk.add(str(n))
                added.append(str(n))
        self.session.design.attributes["bus_keepers"] = sorted(bk)
        return format_tcl_list(added)

    def _h_delete_bus_keepers(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            return ""
        if parsed.flag("-all") or not parsed.get("nets"):
            self.session.design.attributes["bus_keepers"] = []
            return ""
        drop = {
            str(n)
            for item in (parsed.get("nets") or ())
            for n in (item if isinstance(item, (list, tuple)) else [item])
        }
        self.session.design.attributes["bus_keepers"] = [
            x for x in self.session.design.attributes.get("bus_keepers", []) if x not in drop
        ]
        return ""

    def _h_set_x_bounding_options(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        opts = self.session.design.attributes.setdefault(
            "x_bounding_options", {"enabled": True, "mode": "capture"}
        )
        if "-enabled" in parsed.options:
            opts["enabled"] = bool(parsed.options["-enabled"])
        if parsed.get("-mode") is not None:
            opts["mode"] = str(parsed.get("-mode"))
        return f"enabled={'on' if opts.get('enabled', True) else 'off'} mode={opts.get('mode', 'capture')}"

    def _h_get_x_bounding_options(self, parsed: ParsedCommandArgs) -> str:
        opts = (
            self.session.design.attributes.get("x_bounding_options", {})
            if self.session.design is not None
            else {}
        )
        en = opts.get("enabled", True) if isinstance(opts, dict) else True
        mode = opts.get("mode", "capture") if isinstance(opts, dict) else "capture"
        return f"enabled={'on' if en else 'off'} mode={mode}"

    def _h_report_x_bounding(self, parsed: ParsedCommandArgs) -> str:
        findings = evaluate_xb_rules(self._build_drc_context())
        if not findings:
            return "// X-Bounding Report: CLEAN (no unbounded X/Z observation paths)."
        lines = [f"// X-Bounding Report ({len(findings)} finding(s)):"]
        for f in findings:
            lines.append(f"  [{f.rule_id}] {f.message}")
        return "\n".join(lines)

    # --- Stage F Phase 42: Visualizer & DRC Browser Handlers ---

    def _h_set_gate_report(self, parsed: ParsedCommandArgs) -> str:
        tokens = [str(x) for x in (parsed.get("flags") or parsed.positionals or ())]
        if not tokens and not parsed.flag("-reset"):
            return (
                f"shift={self.gate_report_options.show_shift_values} "
                f"capture={self.gate_report_options.show_capture_values} "
                f"type={self.gate_report_options.show_gate_type} "
                f"pin={self.gate_report_options.show_hier_pin}"
            )
        self.gate_report_options.apply(tokens, reset=parsed.flag("-reset"))
        return (
            f"shift={self.gate_report_options.show_shift_values} "
            f"capture={self.gate_report_options.show_capture_values} "
            f"type={self.gate_report_options.show_gate_type} "
            f"pin={self.gate_report_options.show_hier_pin}"
        )

    def _h_filter_drc_browser(self, parsed: ParsedCommandArgs) -> str:
        filtered = self.drc_visualizer.filter_drc_browser(
            self.session.drc_violations,
            family=parsed.get("-family"),
            severity=parsed.get("-severity"),
            rule_id=parsed.get("-rule"),
            waived=parsed.options.get("-waived"),
            visualizable_only=parsed.flag("-visualizable_only"),
        )
        return format_drc_violations(filtered)

    # --- Stage G Phase 43: Loop Analysis & Test-Mux Loop Breaking ---

    def _run_loop_analysis(self, *, include_seq: bool = True, max_loops: int | None = None) -> LoopAnalysisReport:
        if self.session.flat_model is None and self.session.design is not None:
            flat_res = self.flattener.flatten(self.session.design)
            self.last_flattening_result = flat_res
            self.session.flat_model = flat_res.flat_model
        shift_vals: dict[int, str] | None = None
        if self.session.flat_model is not None and (self.tied_signals or self.input_constraints or self.cell_constraints):
            ctx = self._build_drc_context()
            ctx.learning = None
            shift_vals, _, _, _, _, _ = ScanChainTracer()._simulate_shift(
                ctx, self.session.flat_model, [], []
            )
        rep = self.loop_analyzer.analyze(
            self.session.flat_model,
            design=self.session.design,
            shift_values=shift_vals,
            handling_mode=self.testability_fixer.options.loop_handling,
            max_cycles=max_loops or self.testability_fixer.options.max_cycles,
            include_sequential=include_seq,
        )
        self.last_loop_report = rep
        return rep

    def _h_report_loops(self, parsed: ParsedCommandArgs) -> str:
        inc_comb = parsed.flag("-combinational") or parsed.flag("-all") or (not parsed.flag("-sequential"))
        inc_seq = parsed.flag("-sequential") or parsed.flag("-all")
        rep = self._run_loop_analysis(include_seq=inc_seq, max_loops=parsed.get("-max_loops"))
        return rep.format_loops_report(include_comb=inc_comb, include_seq=inc_seq)

    def _h_report_feedback_paths(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_loop_analysis(include_seq=True)
        return rep.format_feedback_paths_report(parsed.get("instance"))

    def _h_write_loops(self, parsed: ParsedCommandArgs) -> str:
        rep = self._run_loop_analysis(include_seq=True)
        txt = rep.render_write_loops_script()
        dest = Path(parsed.get("output_file"))
        if dest.exists() and not parsed.flag("-replace"):
            raise TessentCommandError(
                f"Loop output file already exists: '{dest}'. Pass -replace to overwrite.",
                code="CMD-017",
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(txt, encoding="utf-8")
        return str(dest)

    def _h_set_loop_handling(self, parsed: ParsedCommandArgs) -> str:
        mode = str(parsed.get("mode", "auto")).strip().lower()
        self.testability_fixer.options.loop_handling = mode
        self.testability_fixer.options.__post_init__()
        if parsed.get("-control_signal"):
            self.testability_fixer.options.loop_control_signal = str(parsed.get("-control_signal"))
        return f"handling={self.testability_fixer.options.loop_handling} ctrl={self.testability_fixer.options.loop_control_signal}"

    def _h_add_loop_breakers(self, parsed: ParsedCommandArgs) -> str:
        added: list[str] = []
        for item in parsed.get("targets") or ():
            for t in (item if isinstance(item, (list, tuple)) else [item]):
                if str(t) not in self.explicit_loop_breakers:
                    self.explicit_loop_breakers.append(str(t))
                added.append(str(t))
        return format_tcl_list(added)

    def _h_delete_loop_breakers(self, parsed: ParsedCommandArgs) -> str:
        if parsed.flag("-all") or not parsed.get("targets"):
            self.explicit_loop_breakers.clear()
            return ""
        drop = {
            str(t)
            for item in (parsed.get("targets") or ())
            for t in (item if isinstance(item, (list, tuple)) else [item])
        }
        self.explicit_loop_breakers = [x for x in self.explicit_loop_breakers if x not in drop]
        return ""

    def _ensure_flat_model_ready(self) -> None:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        if self.session.flat_model is None:
            flat_res = self.flattener.flatten(self.session.design)
            self.last_flattening_result = flat_res
            self.session.flat_model = flat_res.flat_model

    def _refresh_after_design_edit(self) -> None:
        flat_res = self.flattener.flatten(self.session.design)
        self.last_flattening_result = flat_res
        self.session.flat_model = flat_res.flat_model
        if self.learning_engine.options.enabled:
            self.last_learning_result = self.learning_engine.analyze(
                flat_res.flat_model,
                tied_signals=self.tied_signals,
                input_constraints=self.input_constraints,
                cell_constraints=self.cell_constraints,
            )
        else:
            self.last_learning_result = None
        self.last_drc_report = None
        self.last_scannability_report = None
        self.session.drc_violations.clear()
        self.session.faults.clear()
        self.session.has_fatal_drc_errors = False
        if self.session.design is not None:
            self.session.design.attributes.pop("scan_elements", None)

    def _run_test_logic_plan(self) -> TestabilityFixPlan:
        self._ensure_flat_model_ready()
        ctx = self._build_drc_context()
        return self.testability_fixer.plan_test_logic(ctx, explicit_icg_cells=self.explicit_icg_cells)

    def _execute_testability_insertion(
        self,
        *,
        transition_to_insertion: bool,
        run_scan: bool = False,
        si_connections: Sequence[str] = (),
        so_connections: Sequence[str] = (),
    ) -> str:
        self._ensure_flat_model_ready()
        shift_vals = None
        if self.tied_signals or self.input_constraints or self.cell_constraints:
            shift_vals, _, _, _, _, _ = ScanChainTracer()._simulate_shift(
                self._build_drc_context(), self.session.flat_model, [], []
            )
        loop_res = self.testability_fixer.apply_loop_fixes(
            self.session.design,
            self.session.flat_model,
            cell_registry=self.cell_registry,
            explicit_breakers=self.explicit_loop_breakers,
            shift_values=shift_vals,
        )
        if loop_res.loops_broken > 0:
            self._refresh_after_design_edit()

        tl_res = self.testability_fixer.apply_test_logic_fixes(
            self.session.design,
            self.session.flat_model,
            cell_registry=self.cell_registry,
            ctx=self._build_drc_context(),
            explicit_icg_cells=self.explicit_icg_cells,
            test_clock_explicit=self.test_clock_explicit,
        )
        tl_res = self.testability_fixer.apply_bidi_tristate_fixes(
            self.session.design,
            self.session.flat_model,
            cell_registry=self.cell_registry,
            procfile=self.procfile.document,
            explicit_bidi_pins=self.explicit_bidi_pins,
            result=tl_res,
        )
        self.last_test_logic_result = tl_res
        if tl_res.total_fixes > 0:
            if run_scan and (tl_res.resets_fixed > 0 or tl_res.sets_fixed > 0 or tl_res.clocks_fixed > 0):
                tctrl = self.testability_fixer.options.test_logic.test_control_signal
                self.tied_signals.setdefault(tctrl, "1")
                if self.session.design is not None:
                    dsigs = self.session.design.attributes.setdefault("dft_signals", {})
                    dsigs.setdefault(
                        tctrl,
                        {"signal_type": "test_mode", "port_name": tctrl, "active_polarity": "1"},
                    )
            self._refresh_after_design_edit()

        scan_res: ScanInsertionResult | None = None
        if run_scan:
            scan_res = self.scan_inserter.insert(
                self.session.design,
                self.session.flat_model,
                cell_registry=self.cell_registry,
                planner=self.scan_planner,
                scan_modes=self.session.scan_modes,
                segments=self.scan_segments,
                si_connections=si_connections,
                so_connections=so_connections,
                existing_plan=self.last_scan_plan,
                drc_context=self._build_drc_context(),
            )
            self.last_scan_insertion_result = scan_res
            if scan_res.stitched_segment_names and self.session.design is not None:
                cur_s = list(self.session.design.attributes.get("_stitched_scan_segments", []))
                for sn in scan_res.stitched_segment_names:
                    if sn not in cur_s:
                        cur_s.append(sn)
                self.session.design.attributes["_stitched_scan_segments"] = cur_s
            if scan_res.stitched_chains > 0 or scan_res.replaced_flops > 0 or scan_res.preserved_chains > 0:
                self._refresh_after_design_edit()
                self.last_scan_plan = None
                self.last_trace_result = None

        if transition_to_insertion and self.session.system_mode == SystemMode.ANALYSIS:
            self.session.set_system_mode("insertion")

        summary = loop_res.format_summary()
        if tl_res.total_fixes > 0:
            summary = f"{summary} | {tl_res.format_summary()}"
        if scan_res is not None and (
            scan_res.stitched_chains > 0 or scan_res.replaced_flops > 0 or scan_res.preserved_chains > 0
        ):
            summary = f"{summary} | {scan_res.format_summary()}"
        return summary

    def _h_set_test_logic(self, parsed: ParsedCommandArgs) -> str:
        tl = self.testability_fixer.options.test_logic
        if parsed.get("-all") is not None:
            flag_all = str(parsed.get("-all")).lower() == "on"
            tl.fix_clocks = flag_all
            tl.fix_set = flag_all
            tl.fix_reset = flag_all
            tl.fix_ram_write = flag_all
        if parsed.get("-clock") is not None:
            tl.fix_clocks = str(parsed.get("-clock")).lower() == "on"
        if parsed.get("-set") is not None:
            tl.fix_set = str(parsed.get("-set")).lower() == "on"
        if parsed.get("-reset") is not None:
            tl.fix_reset = str(parsed.get("-reset")).lower() == "on"
        if parsed.get("-ram_write") is not None:
            tl.fix_ram_write = str(parsed.get("-ram_write")).lower() == "on"
        if parsed.get("-test_clock"):
            tl.test_clock_signal = str(parsed.get("-test_clock"))
            self.test_clock_explicit = True
        if parsed.get("-test_signal"):
            tl.test_control_signal = str(parsed.get("-test_signal"))
        if parsed.get("-style"):
            tl.style = str(parsed.get("-style")).lower()
            tl.__post_init__()
        return (
            f"clock={'on' if tl.fix_clocks else 'off'} "
            f"set={'on' if tl.fix_set else 'off'} "
            f"reset={'on' if tl.fix_reset else 'off'} "
            f"ram_write={'on' if tl.fix_ram_write else 'off'} "
            f"style={tl.style} test_clock={tl.test_clock_signal} test_signal={tl.test_control_signal}"
        )

    def _h_set_test_logic_options(self, parsed: ParsedCommandArgs) -> str:
        tl = self.testability_fixer.options.test_logic
        if parsed.get("-test_clock"):
            tl.test_clock_signal = str(parsed.get("-test_clock"))
            self.test_clock_explicit = True
        if parsed.get("-test_signal"):
            tl.test_control_signal = str(parsed.get("-test_signal"))
        if parsed.get("-style"):
            tl.style = str(parsed.get("-style")).lower()
            tl.__post_init__()
        if parsed.get("-ram_off_state") is not None:
            tl.ram_write_off_state = str(parsed.get("-ram_off_state"))
        return format_tcl_list([item for k, v in tl.to_dict().items() for item in (str(k), str(v))])

    def _h_get_test_logic_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.testability_fixer.options.test_logic.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_report_test_logic(self, parsed: ParsedCommandArgs) -> str:
        plan = self._run_test_logic_plan()
        applied = ()
        if not parsed.flag("-planned") and self.session.design is not None:
            applied = self.session.design.attributes.get("_test_logic_applied", ())
        return plan.format_test_logic_report(applied=applied)

    def _h_set_clock_gating(self, parsed: ParsedCommandArgs) -> str:
        cg = self.testability_fixer.options.clock_gating
        if parsed.get("-connect"):
            cg.connect_mode = str(parsed.get("-connect")).lower()
        if parsed.get("-polarity"):
            cg.polarity = str(parsed.get("-polarity")).lower()
        if parsed.get("-auto") is not None:
            cg.enabled = str(parsed.get("-auto")).lower() == "on"
            cg.auto_detect = cg.enabled
        if parsed.get("-enable_signal"):
            cg.enable_signal = str(parsed.get("-enable_signal"))
        if parsed.get("-test_enable_signal"):
            cg.test_enable_signal = str(parsed.get("-test_enable_signal"))
        cg.__post_init__()
        return (
            f"auto={'on' if cg.enabled else 'off'} connect={cg.connect_mode} "
            f"polarity={cg.polarity} enable={cg.enable_signal}"
        )

    def _h_set_clock_gating_enable(self, parsed: ParsedCommandArgs) -> str:
        cg = self.testability_fixer.options.clock_gating
        cg.enable_signal = str(parsed.get("signal", "scan_en"))
        if parsed.get("-test_enable"):
            cg.test_enable_signal = str(parsed.get("-test_enable"))
        return cg.enable_signal

    def _h_get_clock_gating_enable(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.testability_fixer.options.clock_gating.enable_signal

    def _h_report_clock_gating(self, parsed: ParsedCommandArgs) -> str:
        plan = self._run_test_logic_plan()
        pat = parsed.get("pattern")
        unconn_only = parsed.flag("-unconnected")
        filtered = TestabilityFixPlan(
            icg_cells=[
                c
                for c in plan.icg_cells
                if (not pat or pat in c.hier_instance or pat in c.cell_name)
                and (not unconn_only or c.te_status != self.testability_fixer.options.clock_gating.connect_mode)
            ],
            icg_to_wire=list(plan.icg_to_wire),
        )
        return filtered.format_clock_gating_report()

    def _h_get_clock_gating_cells(self, parsed: ParsedCommandArgs) -> str:
        plan = self._run_test_logic_plan()
        pat = parsed.get("pattern")
        names = [
            c.hier_instance
            for c in plan.icg_cells
            if not pat or pat in c.hier_instance or pat in c.cell_name
        ]
        return format_tcl_list(sorted(names))

    def _h_add_clock_gating_cells(self, parsed: ParsedCommandArgs) -> str:
        added: list[str] = []
        for item in parsed.get("instances") or ():
            for inst in (item if isinstance(item, (list, tuple)) else [item]):
                s = str(inst)
                if s not in self.explicit_icg_cells:
                    self.explicit_icg_cells.append(s)
                added.append(s)
        return format_tcl_list(added)

    def _h_delete_clock_gating_cells(self, parsed: ParsedCommandArgs) -> str:
        if parsed.flag("-all") or not parsed.get("instances"):
            self.explicit_icg_cells.clear()
            return ""
        drop = {
            str(inst)
            for item in (parsed.get("instances") or ())
            for inst in (item if isinstance(item, (list, tuple)) else [item])
        }
        self.explicit_icg_cells = [x for x in self.explicit_icg_cells if x not in drop]
        return ""

    def _h_set_reset_gating(self, parsed: ParsedCommandArgs) -> str:
        tl = self.testability_fixer.options.test_logic
        if parsed.get("-enable") is not None:
            on = str(parsed.get("-enable")).lower() == "on"
            tl.fix_set = on
            tl.fix_reset = on
        if parsed.get("-set") is not None:
            tl.fix_set = str(parsed.get("-set")).lower() == "on"
        if parsed.get("-reset") is not None:
            tl.fix_reset = str(parsed.get("-reset")).lower() == "on"
        if parsed.get("-inactive_state") is not None:
            st = str(parsed.get("-inactive_state")).lower()
            tl.reset_inactive_override = None if st == "auto" else st
        if parsed.get("-test_signal"):
            tl.test_control_signal = str(parsed.get("-test_signal"))
        if parsed.get("-style"):
            tl.style = str(parsed.get("-style")).lower()
            tl.__post_init__()
        return (
            f"set={'on' if tl.fix_set else 'off'} reset={'on' if tl.fix_reset else 'off'} "
            f"inactive={tl.reset_inactive_override or 'auto'} style={tl.style}"
        )

    def _h_get_reset_gating(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        tl = self.testability_fixer.options.test_logic
        d = {
            "set": "on" if tl.fix_set else "off",
            "reset": "on" if tl.fix_reset else "off",
            "inactive_state": tl.reset_inactive_override or "auto",
            "test_signal": tl.test_control_signal,
            "style": tl.style,
        }
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_ram_test_logic(self, parsed: ParsedCommandArgs) -> str:
        tl = self.testability_fixer.options.test_logic
        if parsed.get("-write_disable") is not None:
            tl.fix_ram_write = str(parsed.get("-write_disable")).lower() == "on"
        if parsed.get("-off_state") is not None:
            tl.ram_write_off_state = str(parsed.get("-off_state"))
        if parsed.get("-test_signal"):
            tl.test_control_signal = str(parsed.get("-test_signal"))
        return (
            f"write_disable={'on' if tl.fix_ram_write else 'off'} "
            f"off_state={tl.ram_write_off_state} test_signal={tl.test_control_signal}"
        )

    def _h_report_ram_test_logic(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self._run_test_logic_plan().format_ram_test_logic_report()

    def _h_analyze_testability(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self._run_test_logic_plan().format_test_logic_report()

    def _h_insert_testability_logic(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        summary = self._execute_testability_insertion(transition_to_insertion=False)
        self.session.transcript.log_note(f"insert_testability_logic: {summary}")
        return summary

    def _apply_lockup_and_pipelining_switches(self, parsed: ParsedCommandArgs) -> None:
        if parsed.get("-lockup_cell_type"):
            self.scan_planner.lockup_options.lockup_cell_type = str(parsed.get("-lockup_cell_type")).lower()
            self.scan_planner.lockup_options.__post_init__()
            self.last_scan_plan = None

        pipe_raw = parsed.get("-si_pipelining")
        pt_raw = parsed.get("-si_pipelining_type")
        if pipe_raw is not None or pt_raw is not None:
            sp = self.scan_planner.si_pipelining
            placement: str | None = None
            if pt_raw is not None:
                pt = str(pt_raw).strip().lower()
                if pt in ("posedge", "negedge"):
                    sp.pipeline_type = pt
                elif pt in ("head", "tail", "both"):
                    placement = pt
            if pipe_raw is not None:
                s = str(pipe_raw).strip().lower()
                if s in ("off", "false", "no", "0"):
                    stages = 0
                elif s in ("on", "true", "yes"):
                    stages = max(1, sp.si_stages or sp.so_stages or 1)
                else:
                    try:
                        stages = int(s)
                    except ValueError as exc:
                        raise TessentCommandError(
                            f"Invalid -si_pipelining value '{pipe_raw}'; expected on, off, or integer >= 0.",
                            code="CMD-005",
                        ) from exc
                if stages == 0:
                    sp.si_stages = 0
                    sp.so_stages = 0
                elif placement == "tail":
                    sp.so_stages = stages
                elif placement == "both":
                    sp.si_stages = stages
                    sp.so_stages = stages
                else:
                    sp.si_stages = stages
            elif placement in ("head", "tail", "both"):
                if placement in ("head", "both") and sp.si_stages == 0:
                    sp.si_stages = 1
                if placement in ("tail", "both") and sp.so_stages == 0:
                    sp.so_stages = 1
            sp.__post_init__()
            self.last_scan_plan = None

    def _h_insert_test_logic(self, parsed: ParsedCommandArgs) -> str:
        self._apply_lockup_and_pipelining_switches(parsed)
        scan_opt = str(parsed.get("-scan") or "on").strip().lower()
        run_scan = scan_opt != "off"
        si_conns = [
            str(x)
            for item in (parsed.get("-si_connections") or ())
            for x in (item if isinstance(item, (list, tuple)) else [item])
        ]
        so_conns = [
            str(x)
            for item in (parsed.get("-so_connections") or ())
            for x in (item if isinstance(item, (list, tuple)) else [item])
        ]
        summary = self._execute_testability_insertion(
            transition_to_insertion=True,
            run_scan=run_scan,
            si_connections=si_conns,
            so_connections=so_conns,
        )
        write_tsdb = str(parsed.get("-write_in_tsdb") or "off").strip().lower() == "on"
        if write_tsdb and self.session.design is not None:
            design_id = str(parsed.get("-design_id") or "gate")
            self.tcd.extract_from_design(
                self.session.design,
                scan_modes=self.session.scan_modes,
                design_id=design_id,
            )
            cinfo = self.tsdb.write_tsdb_data(
                self.session.design,
                design_id=design_id,
                context=self.session.context.full_display,
                scan_modes=self.session.scan_modes,
                flat_model=self.session.flat_model,
                cell_registry=self.cell_registry,
                replace=True,
            )
            summary = f"{summary} | tsdb={cinfo.path}"
        self.session.transcript.log_note(f"insert_test_logic: {summary}")
        return summary

    # --- Stage G Phase 45: Bidirectional & Tri-State Gating Handlers ---

    def _h_set_bidi_gating(self, parsed: ParsedCommandArgs) -> str:
        bg = self.testability_fixer.options.bidi_gating
        if parsed.get("-enable") is not None:
            bg.enabled = str(parsed.get("-enable")).lower() == "on"
        else:
            bg.enabled = True
        if parsed.get("-direction"):
            bg.direction = str(parsed.get("-direction")).lower()
        if parsed.get("-control_signal"):
            bg.control_signal = str(parsed.get("-control_signal"))
        if parsed.get("-polarity"):
            bg.polarity = str(parsed.get("-polarity")).lower()
        bg.__post_init__()
        return (
            f"enable={'on' if bg.enabled else 'off'} direction={bg.direction} "
            f"control_signal={bg.control_signal} polarity={bg.polarity}"
        )

    def _h_set_tristate_gating(self, parsed: ParsedCommandArgs) -> str:
        tg = self.testability_fixer.options.tristate_gating
        if parsed.get("-enable") is not None:
            tg.enabled = str(parsed.get("-enable")).lower() == "on"
        else:
            tg.enabled = True
        if parsed.get("-mode"):
            tg.mode = str(parsed.get("-mode")).lower()
        if parsed.get("-control_signal"):
            tg.control_signal = str(parsed.get("-control_signal"))
        if parsed.get("-insert_keeper") is not None:
            tg.insert_keeper = str(parsed.get("-insert_keeper")).lower() == "on"
        tg.__post_init__()
        return (
            f"enable={'on' if tg.enabled else 'off'} mode={tg.mode} "
            f"control_signal={tg.control_signal} insert_keeper={'on' if tg.insert_keeper else 'off'}"
        )

    def _h_add_bidi_pins(self, parsed: ParsedCommandArgs) -> str:
        added: list[str] = []
        for item in parsed.get("pins") or ():
            for p in (item if isinstance(item, (list, tuple)) else [item]):
                s = str(p)
                if s not in self.explicit_bidi_pins:
                    self.explicit_bidi_pins.append(s)
                added.append(s)
        if self.session.design is not None:
            bpins = list(self.session.design.attributes.get("bidi_pins", []))
            for s in added:
                if s not in bpins:
                    bpins.append(s)
            self.session.design.attributes["bidi_pins"] = bpins
        return format_tcl_list(added)

    def _h_report_bidi_gating(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        rep = self.bidi_tristate_analyzer.analyze(
            self.session.flat_model,
            design=self.session.design,
            cell_registry=self.cell_registry,
            bidi_config=self.testability_fixer.options.bidi_gating,
            explicit_bidi_pins=self.explicit_bidi_pins,
        )
        pat = parsed.get("pattern")
        if pat:
            rep.bidi_sites = [s for s in rep.bidi_sites if pat in s.bus_or_port or pat in s.hier_instance]
            rep.tristate_bus_sites = [s for s in rep.tristate_bus_sites if pat in s.bus_or_port or pat in s.hier_instance]
        return rep.format_report()

    def _h_get_tristate_cells(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        rep = self.bidi_tristate_analyzer.analyze(
            self.session.flat_model,
            design=self.session.design,
            cell_registry=self.cell_registry,
            bidi_config=self.testability_fixer.options.bidi_gating,
            explicit_bidi_pins=self.explicit_bidi_pins,
        )
        pat = parsed.get("pattern")
        cells = [c for c in rep.tristate_cells if not pat or pat in c]
        return format_tcl_list(cells)

    # --- Stage G Phase 46: Scan Mode, Chain Family & Constraint Planner Handlers ---

    def _h_set_scan_insertion_options(self, parsed: ParsedCommandArgs) -> str:
        opt = self.scan_planner.options
        has_cnt = parsed.get("-chain_count") is not None
        has_len = parsed.get("-chain_length") is not None
        if has_cnt:
            opt.chain_count = int(parsed.get("-chain_count"))
            if not has_len:
                opt.chain_length = None
        if has_len:
            opt.chain_length = int(parsed.get("-chain_length"))
            if not has_cnt:
                opt.chain_count = None
        for sw, attr in (
            ("-single_clock_domain_chains", "single_clock_domain_chains"),
            ("-single_clock_edge_chains", "single_clock_edge_chains"),
            ("-single_power_domain_chains", "single_power_domain_chains"),
            ("-single_cluster_chains", "single_cluster_chains"),
            ("-single_class_chains", "single_class_chains"),
            ("-single_attribute_set_chains", "single_attribute_set_chains"),
            ("-order_falling_before_rising", "order_falling_before_rising"),
            ("-preserve_segments", "preserve_segments"),
        ):
            if parsed.get(sw) is not None:
                setattr(opt, attr, str(parsed.get(sw)).lower() == "on")
        if parsed.get("-clock_edge_policy"):
            opt.clock_edge_policy = str(parsed.get("-clock_edge_policy")).lower()
        opt.__post_init__()
        self._apply_lockup_and_pipelining_switches(parsed)
        self.last_scan_plan = None
        if self.session.design is not None:
            self.session.design.attributes["scan_insertion_options"] = opt.to_dict()
        d = opt.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_scan_insertion_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.options.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_create_scan_chain_family(self, parsed: ParsedCommandArgs) -> str:
        fname = str(parsed.get("family_name"))
        fam = ScanChainFamilySpec(
            name=fname,
            chain_count=int(parsed.get("-chain_count")) if parsed.get("-chain_count") is not None else None,
            chain_length=int(parsed.get("-chain_length")) if parsed.get("-chain_length") is not None else None,
            si_template=str(parsed.get("-si_template")) if parsed.get("-si_template") else None,
            so_template=str(parsed.get("-so_template")) if parsed.get("-so_template") else None,
            scan_enable=str(parsed.get("-scan_enable")) if parsed.get("-scan_enable") else None,
            filter_pattern=str(parsed.get("-filter")) if parsed.get("-filter") else None,
            single_clock_domain_chains=(
                str(parsed.get("-single_clock_domain_chains")).lower() == "on"
                if parsed.get("-single_clock_domain_chains") is not None
                else None
            ),
            single_clock_edge_chains=(
                str(parsed.get("-single_clock_edge_chains")).lower() == "on"
                if parsed.get("-single_clock_edge_chains") is not None
                else None
            ),
            single_power_domain_chains=(
                str(parsed.get("-single_power_domain_chains")).lower() == "on"
                if parsed.get("-single_power_domain_chains") is not None
                else None
            ),
            single_cluster_chains=(
                str(parsed.get("-single_cluster_chains")).lower() == "on"
                if parsed.get("-single_cluster_chains") is not None
                else None
            ),
            single_class_chains=(
                str(parsed.get("-single_class_chains")).lower() == "on"
                if parsed.get("-single_class_chains") is not None
                else None
            ),
            single_attribute_set_chains=(
                str(parsed.get("-single_attribute_set_chains")).lower() == "on"
                if parsed.get("-single_attribute_set_chains") is not None
                else None
            ),
        )
        self.scan_planner.families[fname] = fam
        if self.session.design is not None:
            fmap = self.session.design.attributes.setdefault("scan_chain_families", {})
            fmap[fname] = fam.to_dict()
        return fname

    def _h_delete_scan_chain_family(self, parsed: ParsedCommandArgs) -> str:
        fname = parsed.get("family_name")
        if parsed.flag("-all") or fname is None:
            self.scan_planner.families.clear()
            if self.session.design is not None:
                self.session.design.attributes["scan_chain_families"] = {}
            return ""
        self.scan_planner.families.pop(str(fname), None)
        if self.session.design is not None and "scan_chain_families" in self.session.design.attributes:
            self.session.design.attributes["scan_chain_families"].pop(str(fname), None)
        return str(fname)

    def _h_report_scan_chain_families(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        if not self.scan_planner.families:
            return "// No custom scan chain families defined."
        lines = [f"// Scan Chain Families ({len(self.scan_planner.families)}):"]
        for fname, fam in sorted(self.scan_planner.families.items()):
            if pat and pat not in fname:
                continue
            lines.append(
                f"  {fname}: count={fam.chain_count} len={fam.chain_length} "
                f"filter={fam.filter_pattern or '*'} se={fam.scan_enable or '<default>'}"
            )
        return "\n".join(lines)

    def _h_set_scan_enable(self, parsed: ParsedCommandArgs) -> str:
        sig = parsed.get("signal") or parsed.get("-signal") or self.scan_planner.scan_enable.signal_name
        pol = parsed.get("-polarity") or parsed.get("-active_polarity") or self.scan_planner.scan_enable.active_polarity
        spec = ScanEnableSpec(signal_name=str(sig), active_polarity=str(pol))
        self.scan_planner.scan_enable = spec
        self.testability_fixer.options.clock_gating.enable_signal = spec.signal_name
        if self.session.design is not None:
            dsigs = self.session.design.attributes.setdefault("dft_signals", {})
            dsigs[spec.signal_name] = {
                "signal_type": "scan_enable",
                "port_name": spec.signal_name,
                "active_polarity": spec.active_polarity,
            }
        return f"signal={spec.signal_name} polarity={spec.active_polarity}"

    def _h_get_scan_enable(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.scan_enable.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_scan_signals(self, parsed: ParsedCommandArgs) -> str:
        t = self.scan_planner.signal_templates
        if parsed.get("-scan_in"):
            t.scan_in_prefix = str(parsed.get("-scan_in"))
        if parsed.get("-scan_out"):
            t.scan_out_prefix = str(parsed.get("-scan_out"))
        if parsed.get("-lockup"):
            t.lockup_prefix = str(parsed.get("-lockup"))
        if parsed.get("-clock"):
            t.clock_prefix = str(parsed.get("-clock"))
        d = t.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_scan_signals(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.signal_templates.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_scan_pins(self, parsed: ParsedCommandArgs) -> str:
        ckey = str(parsed.get("chain_key"))
        pm = ScanPinMapping(
            chain_key=ckey,
            scan_in=str(parsed.get("-scan_in")) if parsed.get("-scan_in") else None,
            scan_out=str(parsed.get("-scan_out")) if parsed.get("-scan_out") else None,
        )
        self.scan_planner.scan_pins[ckey] = pm
        return ckey

    def _h_get_scan_pins(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return format_tcl_list(
            [
                item
                for k, v in sorted(self.scan_planner.scan_pins.items())
                for item in (k, f"{v.scan_in or ''}:{v.scan_out or ''}")
            ]
        )

    def _h_set_lockup_options(self, parsed: ParsedCommandArgs) -> str:
        lk = self.scan_planner.lockup_options
        if parsed.get("-insert") is not None:
            lk.insert_lockups = str(parsed.get("-insert")).lower() == "on"
        if parsed.get("-cell_type"):
            lk.lockup_cell_type = str(parsed.get("-cell_type")).lower()
        if parsed.get("-clock_domain") is not None:
            lk.clock_domain_lockup = str(parsed.get("-clock_domain")).lower() == "on"
        if parsed.get("-edge") is not None:
            lk.edge_lockup = str(parsed.get("-edge")).lower() == "on"
        lk.__post_init__()
        self.last_scan_plan = None
        d = lk.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_lockup_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.lockup_options.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_si_pipelining(self, parsed: ParsedCommandArgs) -> str:
        sp = self.scan_planner.si_pipelining
        if parsed.get("-si_stages") is not None:
            sp.si_stages = int(parsed.get("-si_stages"))
        if parsed.get("-so_stages") is not None:
            sp.so_stages = int(parsed.get("-so_stages"))
        if parsed.get("-pipeline_type"):
            sp.pipeline_type = str(parsed.get("-pipeline_type")).lower()
        sp.__post_init__()
        self.last_scan_plan = None
        d = sp.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_si_pipelining(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.si_pipelining.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_multibit_scan_options(self, parsed: ParsedCommandArgs) -> str:
        cur = self.scan_planner.multibit_options
        cand = MultibitScanOptions(
            enabled=(
                str(parsed.get("-enabled")).lower() == "on"
                if parsed.get("-enabled") is not None
                else cur.enabled
            ),
            internal_stitch=(
                str(parsed.get("-internal_stitch")).lower() == "on"
                if parsed.get("-internal_stitch") is not None
                else cur.internal_stitch
            ),
            split_multibit=(
                str(parsed.get("-split_multibit")).lower() == "on"
                if parsed.get("-split_multibit") is not None
                else cur.split_multibit
            ),
            max_tray_bits=(
                int(parsed.get("-max_tray_bits"))
                if parsed.get("-max_tray_bits") is not None
                else cur.max_tray_bits
            ),
        )
        self.scan_planner.multibit_options = cand
        self.last_scan_plan = None
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_multibit_scan_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.scan_planner.multibit_options.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_report_scan_volume(self, parsed: ParsedCommandArgs) -> str:
        pats = int(parsed.get("-patterns")) if parsed.get("-patterns") is not None else 100
        has_explicit = any(m.chains for m in self.session.scan_modes.values())
        if has_explicit:
            trace_res = self._run_scan_trace()
            if trace_res.chain_reports:
                cls_rep = self._run_scannability_classification()
                design_name = self.session.design.top_module if self.session.design is not None else ""
                return format_traced_scan_volume_report(
                    design_name=design_name,
                    total_scannable=len(cls_rep.scannable_elements),
                    total_non_scannable=len(cls_rep.non_scannable_elements),
                    chain_reports=trace_res.chain_reports,
                    pattern_count=pats,
                )
        if self.last_scan_plan is None:
            self._ensure_flat_model_ready()
            self.last_scan_plan = self.scan_planner.plan(
                self._build_drc_context(),
                segments=self.scan_segments,
            )
        return self.last_scan_plan.format_scan_volume_report(pattern_count=pats)

    def _h_write_atpg_setup(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        bundle = generate_atpg_setup(
            self.session.design,
            base_path=parsed.get("base_path"),
            scan_modes=self.session.scan_modes,
            flat_model=self.session.flat_model,
            cell_registry=self.cell_registry,
            mode_name=parsed.get("-mode"),
            design_id=str(parsed.get("-design_id") or "gate"),
            replace=parsed.flag("-replace"),
            emit_scandef=parsed.flag("-scandef"),
            emit_verilog=parsed.flag("-verilog"),
        )
        self.tcd.extract_from_design(
            self.session.design,
            scan_modes=self.session.scan_modes,
            design_id=str(parsed.get("-design_id") or "gate"),
        )
        msg = bundle.format_summary()
        self.session.transcript.log_note(msg)
        return msg

    def _h_write_scan_setup(self, parsed: ParsedCommandArgs) -> str:
        if self.session.design is None:
            raise TessentCommandError("No active design loaded.", code="CMD-004")
        script = render_scan_setup_script(
            self.session.design,
            planner=self.scan_planner,
            scan_modes=self.session.scan_modes,
            segments=self.scan_segments,
            mode_name=parsed.get("-mode"),
        )
        out = parsed.get("output_file")
        if out is not None:
            dest = Path(out)
            if dest.exists() and not parsed.flag("-replace"):
                raise TessentCommandError(
                    f"Output file already exists: '{dest}'. Pass -replace to overwrite.",
                    code="CMD-017",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(script, encoding="utf-8")
            self.session.transcript.log_note(f"write_scan_setup: wrote '{dest}'.")
            return str(dest)
        return script

    # --- Stage H Phase 51: Fault Manager Handlers ---

    def _h_set_fault_type(self, parsed: ParsedCommandArgs) -> str:
        ft = str(parsed.get("fault_type")).strip().lower()
        from agent_mama.atpg.fault_manager import VALID_FAULT_MODELS

        if ft not in VALID_FAULT_MODELS:
            raise TessentCommandError(
                f"Invalid fault type '{ft}'; expected one of {sorted(VALID_FAULT_MODELS)}.",
                code="CMD-005",
            )
        self.fault_manager.options.fault_type = ft
        return ft

    def _h_get_fault_type(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.fault_manager.options.fault_type

    def _h_set_fault_mode(self, parsed: ParsedCommandArgs) -> str:
        fm = str(parsed.get("mode")).strip().lower()
        from agent_mama.atpg.fault_manager import VALID_FAULT_MODES

        if fm not in VALID_FAULT_MODES:
            raise TessentCommandError(
                f"Invalid fault mode '{fm}'; expected one of {sorted(VALID_FAULT_MODES)}.",
                code="CMD-005",
            )
        self.fault_manager.options.fault_mode = fm
        return fm

    def _h_get_fault_mode(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.fault_manager.options.fault_mode

    def _h_add_nofaults(self, parsed: ParsedCommandArgs) -> str:
        stuck = str(parsed.get("-stuck")) if parsed.get("-stuck") is not None else None
        added: list[str] = []
        for item in parsed.get("targets") or ():
            for tgt in (item if isinstance(item, (list, tuple)) else [item]):
                spec = self.fault_manager.add_nofault(str(tgt), stuck_only=stuck)
                added.append(spec.target)
        return format_tcl_list(added)

    def _h_delete_nofaults(self, parsed: ParsedCommandArgs) -> str:
        if parsed.flag("-all") or not parsed.get("targets"):
            removed = self.fault_manager.delete_nofaults(clear_all=True)
            return format_tcl_list(removed)
        tgts = [
            str(tgt)
            for item in (parsed.get("targets") or ())
            for tgt in (item if isinstance(item, (list, tuple)) else [item])
        ]
        return format_tcl_list(self.fault_manager.delete_nofaults(tgts))

    def _h_report_nofaults(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.fault_manager.format_nofaults_report()

    def _h_set_fault_sampling(self, parsed: ParsedCommandArgs) -> str:
        cur = self.fault_manager.options.sampling
        raw_pct = parsed.get("-percentage") if parsed.get("-percentage") is not None else parsed.get("percentage")
        pct = float(raw_pct) if raw_pct is not None else cur.percentage
        seed = int(parsed.get("-seed")) if parsed.get("-seed") is not None else cur.seed
        cand = FaultSamplingOptions(percentage=pct, seed=seed)
        self.fault_manager.options.sampling = cand
        return f"percentage={cand.percentage} seed={cand.seed}"

    def _h_get_fault_sampling(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        s = self.fault_manager.options.sampling
        return format_tcl_list(["percentage", str(s.percentage), "seed", str(s.seed)])

    def _h_create_faults(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        assert self.session.flat_model is not None
        tied_vals: dict[int, str] = {}
        blocked_ids: set[int] = set()
        if not parsed.flag("-no_learning"):
            if self.last_learning_result is None and self.learning_engine.options.enabled:
                self.last_learning_result = self.learning_engine.analyze(
                    self.session.flat_model,
                    tied_signals=self.tied_signals,
                    input_constraints=self.input_constraints,
                    cell_constraints=self.cell_constraints,
                )
            if self.last_learning_result is not None:
                tied_vals.update(self.last_learning_result.constant_gates)
                tied_vals.update(self.last_learning_result.tied_signals)
                blocked_ids.update(self.last_learning_result.blocked_cones)

        faults, rep = self.fault_manager.create_faults(
            self.session.flat_model,
            design=self.session.design,
            tied_gate_values=tied_vals,
            blocked_gate_ids=blocked_ids,
        )
        self.session.faults = faults
        msg = rep.format_summary()
        self.session.transcript.log_note(msg)
        return msg

    def _h_delete_faults(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        cnt = len(self.session.faults)
        self.session.faults.clear()
        return f"deleted={cnt}"

    def _h_read_faults(self, parsed: ParsedCommandArgs) -> str:
        src = Path(parsed.get("file"))
        loaded = read_faults_file(src, flat_model=self.session.flat_model)
        if not parsed.flag("-retain_code"):
            for f in loaded:
                f.fault_class = FaultClass.ND
                f.detected_pattern_id = None
        if parsed.flag("-replace") or not self.session.faults:
            self.session.faults = loaded
        else:
            offset = len(self.session.faults)
            for idx, f in enumerate(loaded):
                f.fault_id = offset + idx
            self.session.faults.extend(loaded)
        msg = f"read_faults: loaded {len(loaded)} fault site(s) from '{src}'."
        self.session.transcript.log_note(msg)
        return msg

    def _h_write_faults(self, parsed: ParsedCommandArgs) -> str:
        design_name = self.session.design.top_module if self.session.design is not None else ""
        dest = write_faults_file(
            parsed.get("file"),
            self.session.faults,
            design_name=design_name,
            replace=parsed.flag("-replace"),
        )
        msg = f"write_faults: wrote {len(self.session.faults)} fault site(s) to '{dest}'."
        self.session.transcript.log_note(msg)
        return msg

    def _h_set_fault_status(self, parsed: ParsedCommandArgs) -> str:
        raw_cls = parsed.get("-class")
        if not raw_cls:
            raise TessentCommandError("set_fault_status requires -class.", code="CMD-006")
        try:
            new_cls = FaultClass(str(raw_cls).strip().upper())
        except ValueError as exc:
            raise TessentCommandError(f"Unknown fault class '{raw_cls}'.", code="CMD-005") from exc
        tgt = str(parsed.get("target"))
        tfilt = str(parsed.get("-type")).strip().upper() if parsed.get("-type") else None
        updated = 0
        for f in self.session.faults:
            if tfilt and f.fault_type.value.upper() != tfilt:
                continue
            if str(f.fault_id) == tgt or f.hier_pin == tgt or tgt in f.hier_pin:
                f.fault_class = new_cls
                updated += 1
        return f"updated={updated}"

    def _h_report_fault_classes(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return format_fault_classes_report(
            self.session.faults,
            possible_credit=self.fault_simulator.options.possible_credit,
        )

    def _h_compare_fault_lists(self, parsed: ParsedCommandArgs) -> str:
        f1 = read_faults_file(parsed.get("file1"), flat_model=self.session.flat_model)
        if parsed.get("file2") is not None:
            f2 = read_faults_file(parsed.get("file2"), flat_model=self.session.flat_model)
        else:
            f2 = self.session.faults
        return compare_fault_lists(f1, f2).format_report()

    def _h_report_faults(self, parsed: ParsedCommandArgs) -> str:
        pat = parsed.get("pattern")
        mod = parsed.get("-module")
        if mod and not pat:
            pat = mod
        return format_faults_report(
            self.session.faults,
            class_filter=parsed.get("-class"),
            type_filter=parsed.get("-type"),
            pattern_filter=pat,
        )

    def _h_get_faults(self, parsed: ParsedCommandArgs) -> str:
        col = self.collections.get_faults(
            parsed.get("patterns"),
            filter_expr=parsed.get("-filter"),
            regexp=parsed.flag("-regexp"),
            nocase=parsed.flag("-nocase"),
        )
        return col.handle

    # --- Stage H Phase 52: 64-Bit Bit-Parallel Fault Simulator Handlers ---

    def _h_set_possible_credit(self, parsed: ParsedCommandArgs) -> str:
        raw = parsed.get("-credit") if parsed.get("-credit") is not None else parsed.get("credit")
        if raw is None:
            raise TessentCommandError("set_possible_credit requires a percentage (0..100).", code="CMD-006")
        pct = float(raw)
        if not (0.0 <= pct <= 100.0):
            raise TessentCommandError(
                f"Invalid possible credit '{pct}%'; expected 0 <= credit <= 100.",
                code="CMD-005",
            )
        self.fault_simulator.options.possible_credit = pct / 100.0
        return f"{pct}%"

    def _h_get_possible_credit(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return f"{self.fault_simulator.options.possible_credit * 100.0:.1f}%"

    def _collect_atpg_context_maps(
        self,
    ) -> tuple[dict[str, str], dict[int, str], dict[str, str], set[int], bool]:
        """Extract tied PIs, tied gates, clock off-states, blocked IDs & constraint flag."""
        self._ensure_flat_model_ready()
        assert self.session.flat_model is not None

        if any(len(ch.element_gate_ids) == 0 and ch.scan_in for sm in self.session.scan_modes.values() for ch in sm.chains):
            self._run_scan_trace()

        tied_pis = dict(self.tied_signals)
        tied_pis.update(self.input_constraints)

        clock_offs: dict[str, str] = {}
        if self.session.design is not None:
            clks = self.session.design.attributes.get("clocks", {})
            if isinstance(clks, dict):
                for cname, meta in clks.items():
                    off = meta.get("off_state", "0") if isinstance(meta, dict) else "0"
                    clock_offs[str(cname)] = str(off)

        if self.last_learning_result is None and self.learning_engine.options.enabled:
            self.last_learning_result = self.learning_engine.analyze(
                self.session.flat_model,
                tied_signals=self.tied_signals,
                input_constraints=self.input_constraints,
                cell_constraints=self.cell_constraints,
            )

        tied_gates: dict[int, str] = {}
        blocked_ids: set[int] = set()
        if self.last_learning_result is not None:
            tied_gates.update(self.last_learning_result.constant_gates)
            tied_gates.update(self.last_learning_result.tied_signals)
            blocked_ids.update(self.last_learning_result.blocked_cones)

        # Merge explicit Phase 54 add_atpg_constraints onto PI & internal gate maps
        if self.atpg_constraints:
            fm = self.session.flat_model
            pi_set = set(fm.pi_ids)
            for spec in self.atpg_constraints:
                matched = False
                for g in fm.gates:
                    cand_names = {g.name}
                    if g.hier_pin:
                        cand_names.add(g.hier_pin)
                    if spec.module:
                        mod_pref = f"{spec.module}/"
                        is_match = any(c in (spec.signal, mod_pref + spec.signal) for c in cand_names)
                    else:
                        is_match = spec.signal in cand_names or any(c.endswith("/" + spec.signal) for c in cand_names)
                    if is_match:
                        matched = True
                        tied_gates[g.gate_id] = spec.value
                        if g.gate_id in pi_set:
                            tied_pis[g.hier_pin or g.name] = spec.value
                            tied_pis[spec.signal] = spec.value
                if not matched:
                    tied_pis[spec.signal] = spec.value

        has_constraints = bool(self.input_constraints or self.cell_constraints or self.atpg_constraints)
        return tied_pis, tied_gates, clock_offs, blocked_ids, has_constraints

    def _h_simulate_patterns(self, parsed: ParsedCommandArgs) -> str:
        return execute_simulate_patterns(self, parsed)

    def _h_verify_patterns(self, parsed: ParsedCommandArgs) -> str:
        return execute_verify_patterns(self, parsed)

    def _h_set_pattern_filtering(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_pattern_filtering(self, parsed)

    def _h_get_pattern_filtering(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_pattern_filtering(self, parsed)

    def _h_reset_pattern_filtering(self, parsed: ParsedCommandArgs) -> str:
        return execute_reset_pattern_filtering(self, parsed)

    def _h_run_testbench_simulations(self, parsed: ParsedCommandArgs) -> str:
        return execute_run_testbench_simulations(self, parsed)

    def _h_check_testbench_simulations(self, parsed: ParsedCommandArgs) -> str:
        return execute_check_testbench_simulations(self, parsed)

    def _h_set_simulation_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_simulation_options(self, parsed)

    def _h_get_simulation_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_simulation_options(self, parsed)

    def _h_report_simulation_logs(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_simulation_logs(self, parsed)

    def _h_read_sdf(self, parsed: ParsedCommandArgs) -> str:
        return execute_read_sdf(self, parsed)

    def _h_report_sdf(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_sdf(self, parsed)

    def _h_delete_sdf(self, parsed: ParsedCommandArgs) -> str:
        return execute_delete_sdf(self, parsed)

    def _h_set_sdf_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_sdf_options(self, parsed)

    def _h_get_sdf_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_sdf_options(self, parsed)

    def _h_report_timing_violations(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_timing_violations(self, parsed)

    def _h_set_vcd_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_vcd_options(self, parsed)

    def _h_get_vcd_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_vcd_options(self, parsed)

    def _h_write_vcd(self, parsed: ParsedCommandArgs) -> str:
        return execute_write_vcd(self, parsed)

    def _h_compare_simulation_waveforms(self, parsed: ParsedCommandArgs) -> str:
        return execute_compare_simulation_waveforms(self, parsed)

    def _h_load_waveform_vcd(self, parsed: ParsedCommandArgs) -> str:
        return execute_load_waveform_vcd(self, parsed)

    def _h_add_waveform_signals(self, parsed: ParsedCommandArgs) -> str:
        return execute_add_waveform_signals(self, parsed)

    def _h_remove_waveform_signals(self, parsed: ParsedCommandArgs) -> str:
        return execute_remove_waveform_signals(self, parsed)

    def _h_set_waveform_radix(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_waveform_radix(self, parsed)

    def _h_jump_waveform_time(self, parsed: ParsedCommandArgs) -> str:
        return execute_jump_waveform_time(self, parsed)

    def _h_jump_waveform_mismatch(self, parsed: ParsedCommandArgs) -> str:
        return execute_jump_waveform_mismatch(self, parsed)

    def _h_add_waveform_cursor(self, parsed: ParsedCommandArgs) -> str:
        return execute_add_waveform_cursor(self, parsed)

    def _h_clear_waveform_cursors(self, parsed: ParsedCommandArgs) -> str:
        return execute_clear_waveform_cursors(self, parsed)

    def _h_analyze_simulation_mismatches(self, parsed: ParsedCommandArgs) -> str:
        return execute_analyze_simulation_mismatches(self, parsed)

    def _h_report_mismatch_sources(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_mismatch_sources(self, parsed)

    def _h_write_failures(self, parsed: ParsedCommandArgs) -> str:
        return execute_write_failures(self, parsed)

    def _h_read_failures(self, parsed: ParsedCommandArgs) -> str:
        return execute_read_failures(self, parsed)

    def _h_diagnose_failures(self, parsed: ParsedCommandArgs) -> str:
        return execute_diagnose_failures(self, parsed)

    def _h_write_diagnosis(self, parsed: ParsedCommandArgs) -> str:
        return execute_write_diagnosis(self, parsed)

    def _h_display_diagnosis_report(self, parsed: ParsedCommandArgs) -> str:
        return execute_display_diagnosis_report(self, parsed)

    def _h_set_diagnosis_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_diagnosis_options(self, parsed)

    def _h_get_diagnosis_options(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_diagnosis_options(self, parsed)

    def _h_clear_diagnosis(self, parsed: ParsedCommandArgs) -> str:
        return execute_clear_diagnosis(self, parsed)

    def _h_create_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_create_dft_specification(self, parsed)

    def _h_get_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_get_dft_specification(self, parsed)

    def _h_set_dft_specification_requirements(self, parsed: ParsedCommandArgs) -> str:
        return execute_set_dft_specification_requirements(self, parsed)

    def _h_validate_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_validate_dft_specification(self, parsed)

    def _h_report_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_dft_specification(self, parsed)

    def _h_write_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_write_dft_specification(self, parsed)

    def _h_read_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_read_dft_specification(self, parsed)

    def _h_delete_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_delete_dft_specification(self, parsed)

    def _h_process_dft_specification(self, parsed: ParsedCommandArgs) -> str:
        return execute_process_dft_specification(self, parsed)

    # --- Stage H Phase 53: Chain Test & Random Pattern ATPG Handlers ---

    def _h_set_chain_test(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.chain_test
        en = cur.enabled
        if parsed.flag("-on"):
            en = True
        elif parsed.flag("-off"):
            en = False
        elif parsed.get("state") is not None:
            en = str(parsed.get("state")).lower() == "on"
        seq = str(parsed.get("-sequence")) if parsed.get("-sequence") is not None else cur.sequence
        cand = ChainTestOptions(enabled=en, sequence=seq)
        self.atpg_engine.options.chain_test = cand
        return format_tcl_list(["enabled", "on" if cand.enabled else "off", "sequence", cand.sequence])

    def _h_get_chain_test(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        c = self.atpg_engine.options.chain_test
        return format_tcl_list(["enabled", "on" if c.enabled else "off", "sequence", c.sequence])

    def _h_set_random_patterns(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.random
        raw_en = parsed.get("-enabled") if parsed.get("-enabled") is not None else parsed.get("state")
        en = (str(raw_en).lower() == "on") if raw_en is not None else cur.enabled
        cand = RandomPatternOptions(
            enabled=en,
            batch_size=int(parsed.get("-batch_size")) if parsed.get("-batch_size") is not None else cur.batch_size,
            max_passes=int(parsed.get("-max_passes")) if parsed.get("-max_passes") is not None else cur.max_passes,
            min_detect_pct=(
                float(parsed.get("-min_detect_pct"))
                if parsed.get("-min_detect_pct") is not None
                else cur.min_detect_pct
            ),
            seed=int(parsed.get("-seed")) if parsed.get("-seed") is not None else cur.seed,
            skip_on_constraints=(
                str(parsed.get("-skip_on_constraints")).lower() == "on"
                if parsed.get("-skip_on_constraints") is not None
                else cur.skip_on_constraints
            ),
        )
        self.atpg_engine.options.random = cand
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_random_patterns(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.atpg_engine.options.random.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_set_contention_handling(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.contention
        raw_m = parsed.get("-bus") if parsed.get("-bus") is not None else parsed.get("mode")
        mode = str(raw_m).lower() if raw_m is not None else cur.mode
        skip_r = (
            str(parsed.get("-skip_random")).lower() == "on"
            if parsed.get("-skip_random") is not None
            else cur.skip_random_on_contention
        )
        cand = ContentionHandlingOptions(mode=mode, skip_random_on_contention=skip_r)
        self.atpg_engine.options.contention = cand
        return format_tcl_list(["mode", cand.mode, "skip_random_on_contention", str(cand.skip_random_on_contention)])

    def _h_get_contention_handling(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        c = self.atpg_engine.options.contention
        return format_tcl_list(["mode", c.mode, "skip_random_on_contention", str(c.skip_random_on_contention)])

    def _h_create_patterns(self, parsed: ParsedCommandArgs) -> str:
        tied_pis, tied_gates, clock_offs, blocked_ids, has_constraints = self._collect_atpg_context_maps()
        assert self.session.flat_model is not None

        if not self.session.faults:
            self.session.faults, _ = self.fault_manager.create_faults(
                self.session.flat_model,
                design=self.session.design,
                tied_gate_values=tied_gates,
                blocked_gate_ids=blocked_ids,
            )

        orig_ct = self.atpg_engine.options.chain_test.enabled
        orig_rand = self.atpg_engine.options.random.enabled
        orig_det = self.atpg_engine.options.deterministic
        try:
            if parsed.get("-chain_test") is not None:
                self.atpg_engine.options.chain_test.enabled = str(parsed.get("-chain_test")).lower() == "on"
            if parsed.get("-random") is not None:
                self.atpg_engine.options.random.enabled = str(parsed.get("-random")).lower() == "on"
            if parsed.get("-deterministic") is not None:
                self.atpg_engine.options.deterministic = str(parsed.get("-deterministic")).lower() == "on"
            design_name = self.session.design.top_module if self.session.design is not None else "design"
            mapped_excs = (
                self.sdc.map_to_flat_model(self.session.flat_model)
                if (self.sdc.document.false_paths or self.sdc.document.multicycle_paths)
                else ()
            )
            if not self.atpg_engine.options.transition.capture_clocks and clock_offs:
                self.atpg_engine.options.transition.capture_clocks = tuple(sorted(clock_offs))
            if self.session.design is not None and self.session.scan_modes:
                bind_edt_chain_gate_ids(self.session.flat_model, self.session.design, self.session.scan_modes)

            eff_modes = list(self.session.scan_modes.values())
            eff_mode_name = next(iter(self.session.scan_modes), "internal")
            if self.session.design is not None and isinstance(self.session.design.attributes.get("edt_metadata"), dict):
                edt_plugin = self.plugin_registry.get("edt")
                byp_pin = str(self.session.design.attributes["edt_metadata"].get("edt_bypass_pin", "edt_bypass"))
                use_bypass = (
                    (edt_plugin is not None and getattr(edt_plugin, "bypass_mode_enabled", False))
                    or self.input_constraints.get(byp_pin) == "1"
                )
                if use_bypass and "edt_bypass" in self.session.scan_modes:
                    eff_mode_name = "edt_bypass"
                    eff_modes = [self.session.scan_modes["edt_bypass"]]
                elif "edt" in self.session.scan_modes:
                    eff_mode_name = "edt"
                    eff_modes = [self.session.scan_modes["edt"]]

            rep = self.atpg_engine.create_patterns(
                self.session.flat_model,
                self.session.faults,
                design_name=design_name,
                scan_modes=eff_modes,
                tied_pi_values=tied_pis,
                tied_gate_values=tied_gates,
                clock_off_states=clock_offs,
                has_atpg_constraints=has_constraints,
                has_cell_constraints=bool(self.cell_constraints),
                mapped_sdc_exceptions=mapped_excs,
                simulator=self.fault_simulator,
                fault_type=self.fault_manager.options.fault_type,
                mode_name=eff_mode_name,
            )
        finally:
            self.atpg_engine.options.chain_test.enabled = orig_ct
            self.atpg_engine.options.random.enabled = orig_rand
            self.atpg_engine.options.deterministic = orig_det

        final_ps = postprocess_edt_atpg_patterns(self, rep.pattern_set)
        self.session.pattern_set = final_ps
        self.session.unsaved_patterns = bool(final_ps.patterns)
        table = rep.format_progress_table()
        self.session.transcript.log_raw(table)
        return table

    def _h_report_patterns(self, parsed: ParsedCommandArgs) -> str:
        ps = self.session.pattern_set
        if ps is None or not ps.patterns:
            return "// No patterns stored in session."
        tfilt = str(parsed.get("-type")).strip().lower() if parsed.get("-type") else None
        pats = [p for p in ps.patterns if not tfilt or p.pattern_type.value == tfilt]
        by_type: dict[str, int] = {}
        for p in pats:
            by_type[p.pattern_type.value] = by_type.get(p.pattern_type.value, 0) + 1
        total_cycles = sum(p.cycles for p in pats)
        lines = [
            f"// Patterns Report (set={ps.name}, count={len(pats)}, chains={len(ps.chain_order)}, total_cycles={total_cycles}):",
            "  by_type: " + ", ".join(f"{k}={v}" for k, v in sorted(by_type.items())),
        ]
        if not parsed.flag("-summary"):
            for p in pats[:25]:
                lines.append(
                    f"  pat #{p.pattern_id:<4d} type={p.pattern_type.value:<12s} cycles={p.cycles:<4d} "
                    f"pi={p.pi_values or '<none>'} po={p.po_expected or '<none>'}"
                )
            if len(pats) > 25:
                lines.append(f"  ... ({len(pats) - 25} more truncated)")
        return "\n".join(lines)

    def _h_delete_patterns(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        cnt = len(self.session.pattern_set.patterns) if self.session.pattern_set is not None else 0
        self.session.pattern_set = None
        self.session.unsaved_patterns = False
        return f"deleted={cnt}"

    # --- Stage H Phase 54: Deterministic PODEM / FAN ATPG Handlers ---

    def _h_set_abort_limit(self, parsed: ParsedCommandArgs) -> str:
        raw_lim = parsed.get("-limit") if parsed.get("-limit") is not None else parsed.get("limit")
        if raw_lim is None:
            raise TessentCommandError("Missing abort limit integer for set_abort_limit.", code="CMD-005")
        cur = self.atpg_engine.options.podem
        cand = PodemOptions(
            abort_limit=int(raw_lim),
            max_patterns=cur.max_patterns,
            cpu_time_limit=cur.cpu_time_limit,
            use_unique_sensitization=cur.use_unique_sensitization,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
            collateral_batch_size=cur.collateral_batch_size,
        )
        self.atpg_engine.options.podem = cand
        cur_s = self.atpg_engine.options.sequential
        cur_s.abort_limit = cand.abort_limit
        self.atpg_engine.options.transition.abort_limit = cand.abort_limit
        return str(cand.abort_limit)

    def _h_get_abort_limit(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.podem.abort_limit)

    def _h_set_atpg_limits(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.podem
        cand = PodemOptions(
            abort_limit=int(parsed.get("-abort_limit")) if parsed.get("-abort_limit") is not None else cur.abort_limit,
            max_patterns=int(parsed.get("-patterns")) if parsed.get("-patterns") is not None else cur.max_patterns,
            cpu_time_limit=float(parsed.get("-cpu_time")) if parsed.get("-cpu_time") is not None else cur.cpu_time_limit,
            use_unique_sensitization=(
                str(parsed.get("-unique_sensitization")).lower() == "on"
                if parsed.get("-unique_sensitization") is not None
                else cur.use_unique_sensitization
            ),
            x_fill_mode=str(parsed.get("-x_fill")) if parsed.get("-x_fill") is not None else cur.x_fill_mode,
            seed=cur.seed,
            collateral_batch_size=cur.collateral_batch_size,
        )
        self.atpg_engine.options.podem = cand
        cur_s = self.atpg_engine.options.sequential
        cand_s = SequentialAtpgOptions(
            pattern_mode=cur_s.pattern_mode,
            sequential_depth=(
                int(parsed.get("-sequential"))
                if parsed.get("-sequential") is not None
                else cur_s.sequential_depth
            ),
            multiple_load=cur_s.multiple_load,
            ram_sequential=cur_s.ram_sequential,
            ram_depth=int(parsed.get("-ram_depth")) if parsed.get("-ram_depth") is not None else cur_s.ram_depth,
            transparent_latches=cur_s.transparent_latches,
            abort_limit=cand.abort_limit,
            max_patterns=cand.max_patterns,
            cpu_time_limit=cand.cpu_time_limit,
            x_fill_mode=cand.x_fill_mode,
            seed=cand.seed,
        )
        self.atpg_engine.options.sequential = cand_s
        cur_t = self.atpg_engine.options.transition
        cur_t.abort_limit = cand.abort_limit
        cur_t.max_patterns = cand.max_patterns
        cur_t.cpu_time_limit = cand.cpu_time_limit
        cur_t.x_fill_mode = cand.x_fill_mode
        if parsed.get("-x_fill") is not None:
            cur_f = self.atpg_engine.options.fill
            self.atpg_engine.options.fill = AtpgFillOptions(
                fill_mode=cand.x_fill_mode,
                seed=cur_f.seed,
                low_power=cur_f.low_power,
                max_toggle_pct=cur_f.max_toggle_pct,
            )
        d = cand.to_dict()
        d["sequential"] = cand_s.sequential_depth
        d["ram_depth"] = cand_s.ram_depth
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_atpg_limits(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.atpg_engine.options.podem.to_dict()
        s = self.atpg_engine.options.sequential
        d["sequential"] = s.sequential_depth
        d["ram_depth"] = s.ram_depth
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_add_atpg_constraints(self, parsed: ParsedCommandArgs) -> str:
        default_v = "1" if parsed.flag("-C1") else "0"
        sig, val = self._parse_constraint_pair(parsed.get("arg1"), parsed.get("arg2"), default_v)
        if parsed.flag("-C0"):
            val = "0"
        elif parsed.flag("-C1"):
            val = "1"
        elif parsed.get("-value") is not None:
            raw_v = str(parsed.get("-value")).strip().upper()
            val = raw_v[-1]
        mod = str(parsed.get("-module")).strip() if parsed.get("-module") is not None else None
        spec = AtpgConstraintSpec(signal=sig, value=val, module=mod)
        # Replace existing entry matching signal + module if present
        self.atpg_constraints = [c for c in self.atpg_constraints if not (c.signal == spec.signal and c.module == spec.module)]
        self.atpg_constraints.append(spec)
        scope = f"{spec.module}/" if spec.module else ""
        return f"{scope}{spec.signal}={spec.value}"

    def _h_delete_atpg_constraints(self, parsed: ParsedCommandArgs) -> str:
        sig = parsed.get("signal")
        if parsed.flag("-all") or sig is None:
            cnt = len(self.atpg_constraints)
            self.atpg_constraints.clear()
            return f"deleted={cnt}"
        before = len(self.atpg_constraints)
        self.atpg_constraints = [c for c in self.atpg_constraints if c.signal != sig]
        return f"deleted={before - len(self.atpg_constraints)}"

    def _h_report_atpg_constraints(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        if not self.atpg_constraints:
            return "// No ATPG constraints defined."
        lines = [f"// ATPG Constraints ({len(self.atpg_constraints)}):"]
        for c in self.atpg_constraints:
            scope = f" (module={c.module})" if c.module else ""
            lines.append(f"  {c.signal} = {c.value}{scope}")
        return "\n".join(lines)

    def _h_identify_redundant_faults(self, parsed: ParsedCommandArgs) -> str:
        tied_pis, tied_gates, clock_offs, blocked_ids, has_constraints = self._collect_atpg_context_maps()
        assert self.session.flat_model is not None
        if not self.session.faults:
            self.session.faults, _ = self.fault_manager.create_faults(
                self.session.flat_model,
                design=self.session.design,
                tied_gate_values=tied_gates,
                blocked_gate_ids=blocked_ids,
            )

        cur = self.atpg_engine.options.podem
        opts = PodemOptions(
            abort_limit=int(parsed.get("-abort_limit")) if parsed.get("-abort_limit") is not None else cur.abort_limit,
            max_patterns=0,
            cpu_time_limit=cur.cpu_time_limit,
            use_unique_sensitization=cur.use_unique_sensitization,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
            collateral_batch_size=cur.collateral_batch_size,
        )
        res = PodemGenerator(opts).generate(
            self.session.flat_model,
            self.session.faults,
            scan_modes=list(self.session.scan_modes.values()),
            tied_pi_values=tied_pis,
            tied_gate_values=tied_gates,
            clock_off_states=clock_offs,
            has_atpg_constraints=has_constraints,
            has_cell_constraints=bool(self.cell_constraints),
            simulator=self.fault_simulator,
            prove_only=True,
        )
        lines = [
            f"// Redundant Fault Identification (RE={res.redundant_re}, AU={res.untestable_au}, "
            f"UC={res.aborted_uc}, UO={res.aborted_uo}, backtracks={res.total_backtracks}):"
        ]
        if parsed.flag("-report"):
            for f in self.session.faults:
                if f.fault_class in (FaultClass.RE, FaultClass.AU, FaultClass.AU_PC, FaultClass.AU_CC, FaultClass.AU_TC):
                    lines.append(f"  {f.fault_type.value}  {f.fault_class.value:<5s}  {f.hier_pin}")
        msg = "\n".join(lines)
        self.session.transcript.log_note(msg)
        return msg

    def _h_report_aborted_faults(self, parsed: ParsedCommandArgs) -> str:
        flt = str(parsed.get("-class") or "ALL").strip().upper()
        target_classes = {FaultClass.UC, FaultClass.UO}
        if flt == "UC":
            target_classes = {FaultClass.UC}
        elif flt == "UO":
            target_classes = {FaultClass.UO}
        aborted = [f for f in self.session.faults if f.fault_class in target_classes]
        uc_cnt = sum(f.equivalent_count for f in aborted if f.fault_class == FaultClass.UC)
        uo_cnt = sum(f.equivalent_count for f in aborted if f.fault_class == FaultClass.UO)
        lines = [f"// Aborted Faults Report (total_faults={uc_cnt + uo_cnt}, UC={uc_cnt}, UO={uo_cnt}):"]
        for f in aborted[:50]:
            lines.append(f"  {f.fault_type.value:<4s}  {f.fault_class.value:<3s}  {f.hier_pin}")
        if len(aborted) > 50:
            lines.append(f"  ... ({len(aborted) - 50} more truncated)")
        return "\n".join(lines)

    # --- Stage H Phase 55: Sequential Time-Frame ATPG Handlers ---

    def _h_set_pattern_type(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.sequential
        mode = str(parsed.get("mode")).lower() if parsed.get("mode") is not None else cur.pattern_mode
        seq_d = int(parsed.get("-sequential")) if parsed.get("-sequential") is not None else cur.sequential_depth
        mult = (
            str(parsed.get("-multiple_load")).lower() == "on"
            if parsed.get("-multiple_load") is not None
            else (True if mode == "multiple_load" else cur.multiple_load)
        )
        ram_s = (
            str(parsed.get("-ram_sequential")).lower() == "on"
            if parsed.get("-ram_sequential") is not None
            else cur.ram_sequential
        )
        trans_l = (
            str(parsed.get("-transparent_latches")).lower() == "on"
            if parsed.get("-transparent_latches") is not None
            else cur.transparent_latches
        )
        if parsed.get("-sequential") is not None and parsed.get("mode") is None and seq_d >= 2:
            mode = "multiple_load" if mult else "clock_sequential"
        cand = SequentialAtpgOptions(
            pattern_mode=mode,
            sequential_depth=seq_d,
            multiple_load=mult,
            ram_sequential=ram_s,
            ram_depth=cur.ram_depth,
            transparent_latches=trans_l,
            abort_limit=cur.abort_limit,
            max_patterns=cur.max_patterns,
            cpu_time_limit=cur.cpu_time_limit,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
        )
        self.atpg_engine.options.sequential = cand
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_pattern_type(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.atpg_engine.options.sequential.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_atpg_sequential_depth(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.sequential.effective_depth)

    def _h_get_atpg_ram_depth(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.sequential.ram_depth)

    def _h_set_ram_sequential_options(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.sequential
        raw_en = parsed.get("-enabled") if parsed.get("-enabled") is not None else parsed.get("state")
        en = (str(raw_en).lower() == "on") if raw_en is not None else (True if parsed.get("-depth") is not None else cur.ram_sequential)
        depth = int(parsed.get("-depth")) if parsed.get("-depth") is not None else cur.ram_depth
        cand = SequentialAtpgOptions(
            pattern_mode=cur.pattern_mode,
            sequential_depth=cur.sequential_depth,
            multiple_load=cur.multiple_load,
            ram_sequential=en,
            ram_depth=depth,
            transparent_latches=cur.transparent_latches,
            abort_limit=cur.abort_limit,
            max_patterns=cur.max_patterns,
            cpu_time_limit=cur.cpu_time_limit,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
        )
        self.atpg_engine.options.sequential = cand
        return format_tcl_list(["ram_sequential", "on" if cand.ram_sequential else "off", "ram_depth", str(cand.ram_depth)])

    def _h_get_ram_sequential_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        c = self.atpg_engine.options.sequential
        return format_tcl_list(["ram_sequential", "on" if c.ram_sequential else "off", "ram_depth", str(c.ram_depth)])

    # --- Stage H Phase 56: Transition Delay ATPG (LOC & LOS) & SDC Masking ---

    def _h_set_skewed_load(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.transition
        if parsed.flag("-on"):
            sk = True
        elif parsed.flag("-off"):
            sk = False
        elif parsed.get("state") is not None:
            sk = str(parsed.get("state")).strip().lower() == "on"
        else:
            sk = cur.skewed_load
        mode = "los" if sk else "loc"
        cand = TransitionAtpgOptions(
            mode=mode,
            skewed_load=sk,
            hold_pi=cur.hold_pi,
            sdc_masking=cur.sdc_masking,
            capture_procedure=cur.capture_procedure,
            capture_clocks=cur.capture_clocks,
            launch_capture_ratio=cur.launch_capture_ratio,
            abort_limit=cur.abort_limit,
            max_patterns=cur.max_patterns,
            cpu_time_limit=cur.cpu_time_limit,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
        )
        self.atpg_engine.options.transition = cand
        return "on" if cand.skewed_load else "off"

    def _h_get_skewed_load(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return "on" if self.atpg_engine.options.transition.skewed_load else "off"

    def _h_set_transition_holdpi(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.transition
        if parsed.flag("-on"):
            hp = True
        elif parsed.flag("-off"):
            hp = False
        elif parsed.get("state") is not None:
            hp = str(parsed.get("state")).strip().lower() == "on"
        else:
            hp = cur.hold_pi
        cand = TransitionAtpgOptions(
            mode=cur.mode,
            skewed_load=cur.skewed_load,
            hold_pi=hp,
            sdc_masking=cur.sdc_masking,
            capture_procedure=cur.capture_procedure,
            capture_clocks=cur.capture_clocks,
            launch_capture_ratio=cur.launch_capture_ratio,
            abort_limit=cur.abort_limit,
            max_patterns=cur.max_patterns,
            cpu_time_limit=cur.cpu_time_limit,
            x_fill_mode=cur.x_fill_mode,
            seed=cur.seed,
        )
        self.atpg_engine.options.transition = cand
        return "on" if cand.hold_pi else "off"

    def _h_get_transition_holdpi(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return "on" if self.atpg_engine.options.transition.hold_pi else "off"

    def _h_get_atpg_transition_mode(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.atpg_engine.options.transition.mode

    def _h_get_atpg_launch_capture_ratio(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.transition.launch_capture_ratio)

    # --- Stage H Phase 57: Pattern Fill, Compaction, Ordering & N-Detect ---

    def _h_set_atpg_fill(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.fill
        raw_m = parsed.get("-fill") if parsed.get("-fill") is not None else parsed.get("mode")
        mode = str(raw_m).strip() if raw_m is not None else cur.fill_mode
        seed = int(parsed.get("-seed")) if parsed.get("-seed") is not None else cur.seed
        cand = AtpgFillOptions(
            fill_mode=mode,
            seed=seed,
            low_power=(mode.lower() == "adjacent") or cur.low_power,
            max_toggle_pct=cur.max_toggle_pct,
        )
        self.atpg_engine.options.fill = cand
        # Propagate underlying PODEM/Sequential/Transition X-fill defaults cleanly
        sub_fill = "random" if cand.effective_mode == "adjacent" else cand.effective_mode
        self.atpg_engine.options.podem.x_fill_mode = sub_fill
        self.atpg_engine.options.podem.seed = cand.seed
        self.atpg_engine.options.sequential.x_fill_mode = sub_fill
        self.atpg_engine.options.sequential.seed = cand.seed
        self.atpg_engine.options.transition.x_fill_mode = sub_fill
        self.atpg_engine.options.transition.seed = cand.seed
        if self.session.pattern_set is not None and self.session.pattern_set.patterns:
            self.session.pattern_set.patterns = apply_atpg_fill(self.session.pattern_set.patterns, cand)
            self.session.unsaved_patterns = True
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_atpg_x_fill_seed(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.fill.seed)

    def _h_set_atpg_power_options(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.fill
        lp = (
            str(parsed.get("-low_power")).lower() == "on"
            if parsed.get("-low_power") is not None
            else cur.low_power
        )
        max_tog = (
            float(parsed.get("-max_toggle"))
            if parsed.get("-max_toggle") is not None
            else cur.max_toggle_pct
        )
        cand = AtpgFillOptions(
            fill_mode="adjacent" if lp and cur.fill_mode == "random" else cur.fill_mode,
            seed=cur.seed,
            low_power=lp,
            max_toggle_pct=max_tog,
        )
        self.atpg_engine.options.fill = cand
        if self.session.pattern_set is not None and self.session.pattern_set.patterns:
            self.session.pattern_set.patterns = apply_atpg_fill(self.session.pattern_set.patterns, cand)
            self.session.unsaved_patterns = True
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_atpg_power_options(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.atpg_engine.options.fill.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_compress_patterns(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        assert self.session.flat_model is not None
        if self.session.pattern_set is None or not self.session.pattern_set.patterns:
            raise TessentCommandError(
                "No patterns loaded in session. Run create_patterns first.",
                code="CMD-004",
            )
        tied_pis, tied_gates, _, blocked_ids, _ = self._collect_atpg_context_maps()
        _ = tied_pis
        if not self.session.faults:
            self.session.faults, _ = self.fault_manager.create_faults(
                self.session.flat_model,
                design=self.session.design,
                tied_gate_values=tied_gates,
                blocked_gate_ids=blocked_ids,
            )

        cur_c = self.atpg_engine.options.compaction
        cand_c = CompactionOptions(
            compaction_mode="static",
            dynamic_compaction=(
                str(parsed.get("-dynamic")).lower() == "on"
                if parsed.get("-dynamic") is not None
                else cur_c.dynamic_compaction
            ),
            static_compaction=(
                str(parsed.get("-static")).lower() == "on"
                if parsed.get("-static") is not None
                else True
            ),
            reverse_sim=(
                str(parsed.get("-reverse_sim")).lower() == "on"
                if parsed.get("-reverse_sim") is not None
                else cur_c.reverse_sim
            ),
            merge_effort=str(parsed.get("-effort")) if parsed.get("-effort") is not None else cur_c.merge_effort,
            order_metric=cur_c.order_metric,
        )
        self.atpg_engine.options.compaction = cand_c

        mapped_excs = (
            self.sdc.map_to_flat_model(self.session.flat_model)
            if (self.sdc.document.false_paths or self.sdc.document.multicycle_paths)
            else ()
        )
        res = PatternCompactor(cand_c, self.atpg_engine.options.fill).compact_patterns(
            self.session.flat_model,
            self.session.faults,
            self.session.pattern_set,
            scan_modes=list(self.session.scan_modes.values()),
            tied_gate_values=tied_gates,
            mapped_sdc_exceptions=mapped_excs,
            possible_credit=self.fault_simulator.options.possible_credit,
            transparent_latches=self.atpg_engine.options.sequential.transparent_latches,
        )
        self.session.pattern_set = res.pattern_set
        self.session.unsaved_patterns = bool(res.pattern_set.patterns)
        st = res.statistics or FaultStatistics.from_faults(
            self.session.faults, possible_credit=self.fault_simulator.options.possible_credit
        )
        msg = (
            f"// Note: compress_patterns: {res.original_count} -> {res.compacted_count} patterns "
            f"(-{res.reduction_pct:.2f}%), merged={res.merged_cubes}, dropped={res.dropped_redundant}, "
            f"detected={res.detected_after} (before={res.detected_before}), "
            f"test_coverage={st.test_coverage_pct:.2f}%, "
            f"toggle={res.shift_toggle_pct_before:.1f}%->{res.shift_toggle_pct_after:.1f}%"
        )
        self.session.transcript.log_note(msg)
        return msg

    def _h_order_patterns(self, parsed: ParsedCommandArgs) -> str:
        self._ensure_flat_model_ready()
        assert self.session.flat_model is not None
        if self.session.pattern_set is None or not self.session.pattern_set.patterns:
            raise TessentCommandError(
                "No patterns loaded in session. Run create_patterns first.",
                code="CMD-004",
            )
        cur_c = self.atpg_engine.options.compaction
        metric = (
            str(parsed.get("-metric") or parsed.get("metric") or cur_c.order_metric)
            .strip()
            .lower()
        )
        cur_c.order_metric = CompactionOptions(order_metric=metric).order_metric
        _, tied_gates, _, _, _ = self._collect_atpg_context_maps()
        mapped_excs = (
            self.sdc.map_to_flat_model(self.session.flat_model)
            if (self.sdc.document.false_paths or self.sdc.document.multicycle_paths)
            else ()
        )
        self.session.pattern_set.patterns = order_pattern_set(
            self.session.flat_model,
            self.session.faults,
            self.session.pattern_set.patterns,
            metric=metric,
            pi_order=self.session.pattern_set.pi_order,
            po_order=self.session.pattern_set.po_order,
            scan_modes=list(self.session.scan_modes.values()),
            tied_gate_values=tied_gates,
            mapped_sdc_exceptions=mapped_excs,
            possible_credit=self.fault_simulator.options.possible_credit,
            transparent_latches=self.atpg_engine.options.sequential.transparent_latches,
        )
        self.session.unsaved_patterns = True
        return f"// Note: order_patterns: metric={metric}, count={len(self.session.pattern_set.patterns)}"

    def _h_set_multiple_detection(self, parsed: ParsedCommandArgs) -> str:
        cur = self.atpg_engine.options.multi_detect
        raw_c = parsed.get("-count") if parsed.get("-count") is not None else parsed.get("count")
        cnt = int(raw_c) if raw_c is not None else cur.n_detect
        depth = int(parsed.get("-depth")) if parsed.get("-depth") is not None else cur.n_detect_depth
        cand = MultipleDetectionOptions(n_detect=cnt, n_detect_depth=depth)
        self.atpg_engine.options.multi_detect = cand
        d = cand.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_multiple_detection(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        d = self.atpg_engine.options.multi_detect.to_dict()
        return format_tcl_list([item for k, v in d.items() for item in (str(k), str(v))])

    def _h_get_atpg_n_detect_depth(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return str(self.atpg_engine.options.multi_detect.n_detect_depth)

    def _h_get_atpg_compaction_mode(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.atpg_engine.options.compaction.compaction_mode

    def _h_get_atpg_dynamic_compaction(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return "on" if self.atpg_engine.options.compaction.dynamic_compaction else "off"

    def _h_get_atpg_static_compaction(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return "on" if self.atpg_engine.options.compaction.static_compaction else "off"

    def _h_get_atpg_reverse_sim(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return "on" if self.atpg_engine.options.compaction.reverse_sim else "off"

    def _h_get_atpg_pattern_order_metric(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.atpg_engine.options.compaction.order_metric

    def _h_get_atpg_merge_effort(self, parsed: ParsedCommandArgs) -> str:
        _ = parsed
        return self.atpg_engine.options.compaction.merge_effort

    # --- Stage H Phase 58: Testability Reporting & Fault Diagnostics ---

    def _h_report_statistics(self, parsed: ParsedCommandArgs) -> str:
        return execute_report_statistics(self, parsed)

    def _h_analyze_fault(self, parsed: ParsedCommandArgs) -> str:
        return execute_analyze_fault(self, parsed)


class TessentShellRuntime:
    """Integrated Stage D shell runtime uniting Session, TclInterpreter & CommandDispatcher."""

    def __init__(
        self,
        *,
        session: TessentSession | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        strict_unimplemented: bool = False,
    ) -> None:
        self.session = session or TessentSession()
        if cell_registry is None:
            cell_registry = CellLibraryRegistry()
            register_liberty_parser(cell_registry)
            register_tcelllib_parser(cell_registry)
            register_verilog_cell_parser(cell_registry)
        self.cell_registry = cell_registry
        self.dispatcher = CommandDispatcher(
            session=self.session,
            cell_registry=self.cell_registry,
            strict_unimplemented=strict_unimplemented,
        )
        self.tcl = self.dispatcher.tcl
        self.elaborator = self.dispatcher.elaborator
        self.synthesis_manager = self.dispatcher.synthesis_manager
        self.collections = self.dispatcher.collections
        self.attributes = self.dispatcher.attributes
        self.netlist_editor = self.dispatcher.netlist_editor
        self.tsdb = self.dispatcher.tsdb
        self.checkpoints = self.dispatcher.checkpoints
        self.config = self.dispatcher.config
        self.tcd = self.dispatcher.tcd
        self.procfile = self.dispatcher.procfile
        self.sdc = self.dispatcher.sdc
        self.upf = self.dispatcher.upf
        self.scandef = self.dispatcher.scandef
        self.paramfile = self.dispatcher.paramfile
        self.flattener = self.dispatcher.flattener
        self.learning_engine = self.dispatcher.learning_engine
        self.drc_engine = self.dispatcher.drc_engine
        self.fault_manager = self.dispatcher.fault_manager
        self.fault_simulator = self.dispatcher.fault_simulator
        self.atpg_engine = self.dispatcher.atpg_engine

    def eval(self, script: str, *, filename: str = "<shell>") -> str:
        return self.tcl.eval(script, filename=filename)

    def eval_file(self, path: str | Path) -> str:
        return self.tcl.eval_file(path)

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> TessentShellRuntime:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


__all__ = [
    "CommandDispatcher",
    "ParsedCommandArgs",
    "TessentShellRuntime",
    "coerce_switch_value",
]
