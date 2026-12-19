"""Tessent Shell state machine, Tcl interpreter, collections, and 903-command dispatcher.

Layer 3 package: orchestrates core, dft, atpg, and sim; must not import
agents or ui.
"""

from __future__ import annotations

from agent_mama.shell.collections import (
    CollectionManager,
    CollectionRegistry,
    DesignObject,
    ObjectKind,
    TessentCollection,
    evaluate_filter_expr,
    parse_filter_expr,
)
from agent_mama.shell.commands_edit import (
    NetlistConnectivityReport,
    NetlistEditor,
    parse_bitref_token,
)
from agent_mama.shell.dispatcher import (
    CommandDispatcher,
    ParsedCommandArgs,
    TessentShellRuntime,
    coerce_switch_value,
)
from agent_mama.shell.session import (
    DFT_SUBCONTEXTS,
    PATTERNS_SUBCONTEXTS,
    ContextSpec,
    DesignLevelFlag,
    SystemMode,
    TessentSession,
    TranscriptLogger,
)
from agent_mama.shell.tcl_interpreter import (
    TclInterpreter,
    TclShellOptions,
    eval_tcl_expr,
    format_tcl_elem,
    format_tcl_list,
    parse_tcl_list,
    parse_tcl_script,
)

__all__ = [
    "CollectionManager",
    "CollectionRegistry",
    "CommandDispatcher",
    "ContextSpec",
    "DFT_SUBCONTEXTS",
    "DesignLevelFlag",
    "DesignObject",
    "NetlistConnectivityReport",
    "NetlistEditor",
    "ObjectKind",
    "PATTERNS_SUBCONTEXTS",
    "ParsedCommandArgs",
    "SystemMode",
    "TclInterpreter",
    "TclShellOptions",
    "TessentCollection",
    "TessentSession",
    "TessentShellRuntime",
    "TranscriptLogger",
    "coerce_switch_value",
    "evaluate_filter_expr",
    "eval_tcl_expr",
    "format_tcl_elem",
    "format_tcl_list",
    "parse_filter_expr",
    "parse_tcl_list",
    "parse_tcl_script",
    "parse_bitref_token",
]
