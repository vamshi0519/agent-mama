"""Offline Tessent command and DRC knowledge base package (Stage A Phases 02-03).

Layer 0 package: must not import core, dft, atpg, sim, shell, agents, or ui.
"""

from __future__ import annotations

from pathlib import Path

from agent_mama.knowledge.command_kb import (
    DEFAULT_COMMANDS_KB_PATH,
    VALID_CHAPTERS,
    VALID_MODES,
    VALID_VALUE_TYPES,
    CommandKnowledgeBase,
    CommandSpec,
    SwitchSpec,
    compute_min_prefixes,
    get_default_commands_kb,
    load_commands_kb,
    validate_commands_kb,
)
from agent_mama.knowledge.drc_kb import (
    DEFAULT_DRC_KB_PATH,
    MIN_DRC_RULE_COUNT,
    VALID_DRC_FAMILIES,
    VALID_DRC_HANDLINGS,
    DrcFamilySpec,
    DrcKnowledgeBase,
    DrcRuleSpec,
    get_default_drc_kb,
    load_drc_kb,
    validate_drc_kb,
)

KNOWLEDGE_DIR = Path(__file__).resolve().parent

__all__ = [
    "CommandKnowledgeBase",
    "CommandSpec",
    "DEFAULT_COMMANDS_KB_PATH",
    "DEFAULT_DRC_KB_PATH",
    "DrcFamilySpec",
    "DrcKnowledgeBase",
    "DrcRuleSpec",
    "KNOWLEDGE_DIR",
    "MIN_DRC_RULE_COUNT",
    "SwitchSpec",
    "VALID_CHAPTERS",
    "VALID_DRC_FAMILIES",
    "VALID_DRC_HANDLINGS",
    "VALID_MODES",
    "VALID_VALUE_TYPES",
    "compute_min_prefixes",
    "get_default_commands_kb",
    "get_default_drc_kb",
    "load_commands_kb",
    "load_drc_kb",
    "validate_commands_kb",
    "validate_drc_kb",
]
