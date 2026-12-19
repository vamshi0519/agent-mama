"""Tessent Shell command knowledge base loader, validator, and prefix resolver.

Layer 0 module: depends solely on Python stdlib and ``agent_mama.errors``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Sequence

from agent_mama.errors import KnowledgeError, TessentCommandError

VALID_CHAPTERS = frozenset({"Ch.2", "Ch.3", "Ch.4", "Ch.5", "Ch.6"})
VALID_MODES = frozenset({"setup", "analysis", "insertion"})
VALID_VALUE_TYPES = frozenset(
    {
        "flag",
        "string",
        "int",
        "float",
        "bool",
        "enum",
        "list",
        "collection",
        "expr",
        "file",
        "dir",
    }
)

DEFAULT_COMMANDS_KB_PATH = Path(__file__).resolve().parent / "commands_kb.json"


@dataclass(frozen=True, slots=True)
class SwitchSpec:
    """Metadata for a single command switch or positional argument."""

    name: str
    positional: bool
    required: bool
    repeatable: bool
    min_prefix: str
    value_type: str
    enum_values: tuple[str, ...]
    description: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "positional": self.positional,
            "required": self.required,
            "repeatable": self.repeatable,
            "min_prefix": self.min_prefix,
            "value_type": self.value_type,
            "enum_values": list(self.enum_values),
            "description": self.description,
        }


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Normalized metadata for one Tessent Shell command."""

    name: str
    chapter: str
    category: str
    min_prefix: str
    aliases: tuple[str, ...]
    contexts: tuple[str, ...]
    modes: tuple[str, ...]
    summary: str
    usage: str
    switches: tuple[SwitchSpec, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "chapter": self.chapter,
            "category": self.category,
            "min_prefix": self.min_prefix,
            "aliases": list(self.aliases),
            "contexts": list(self.contexts),
            "modes": list(self.modes),
            "summary": self.summary,
            "usage": self.usage,
            "switches": [sw.to_dict() for sw in self.switches],
        }


def compute_min_prefixes(names: Sequence[str], *, min_len: int = 1) -> dict[str, str]:
    """Compute shortest unique prefix for each name (exact match fallback if shadowed)."""
    lowered = [n.lower() for n in names]
    result: dict[str, str] = {}
    for orig, name in zip(names, lowered):
        chosen = orig
        start = min(max(1, min_len), len(name))
        for k in range(start, len(name) + 1):
            prefix = name[:k]
            # Unique if no other distinct entry starts with this prefix.
            if not any(other != name and other.startswith(prefix) for other in lowered):
                chosen = orig[:k]
                break
        result[orig] = chosen
    return result


class CommandKnowledgeBase:
    """In-memory index of Tessent Shell commands with deterministic minimum typing."""

    def __init__(
        self,
        *,
        schema_version: str,
        source: str,
        contexts: tuple[str, ...],
        commands: dict[str, CommandSpec],
    ) -> None:
        self.schema_version = schema_version
        self.source = source
        self.contexts = contexts
        self._commands: dict[str, CommandSpec] = {
            k.lower(): v for k, v in sorted(commands.items(), key=lambda item: item[0].lower())
        }
        self._alias_to_cmd: dict[str, str] = {}
        for cmd_key, spec in self._commands.items():
            for alias in spec.aliases:
                self._alias_to_cmd[alias.lower()] = cmd_key

    @property
    def command_count(self) -> int:
        """Total number of canonical commands loaded."""
        return len(self._commands)

    @property
    def commands(self) -> dict[str, CommandSpec]:
        """Read-only view of canonical command specs keyed by lowercase name."""
        return dict(self._commands)

    def has_command(self, name_or_prefix: str) -> bool:
        """Return True if token resolves unambiguously to a command."""
        try:
            self.resolve_command(name_or_prefix)
            return True
        except (KnowledgeError, TessentCommandError):
            return False

    def resolve_command(
        self,
        name_or_prefix: str,
        *,
        allow_prefix: bool = True,
    ) -> CommandSpec:
        """Resolve a command name, alias, or minimum-typing prefix deterministically.

        Exact matches (case-insensitive) always take precedence over prefix matches
        so commands that are prefixes of longer commands (e.g. ``read_design`` vs
        ``read_design_sources``) resolve cleanly.
        """
        token = name_or_prefix.strip().lower()
        if not token:
            raise KnowledgeError("Command token cannot be empty.", code="KB-002")

        if token in self._commands:
            return self._commands[token]
        if token in self._alias_to_cmd:
            return self._commands[self._alias_to_cmd[token]]

        if not allow_prefix:
            raise TessentCommandError(
                f"Unknown Tessent command '{name_or_prefix}'.",
                code="CMD-001",
            )

        matched_keys: set[str] = set()
        for cmd_key in self._commands:
            if cmd_key.startswith(token):
                matched_keys.add(cmd_key)
        for alias, target_key in self._alias_to_cmd.items():
            if alias.startswith(token):
                matched_keys.add(target_key)

        if not matched_keys:
            raise TessentCommandError(
                f"Unknown Tessent command '{name_or_prefix}'.",
                code="CMD-001",
            )

        sorted_matches = sorted(matched_keys)
        if len(sorted_matches) == 1:
            return self._commands[sorted_matches[0]]

        raise TessentCommandError(
            f"Ambiguous command prefix '{name_or_prefix}'; matches: {', '.join(sorted_matches)}.",
            code="CMD-002",
            hint="Type additional characters to disambiguate the command.",
        )

    def resolve_switch(
        self,
        command: CommandSpec | str,
        switch_token: str,
        *,
        allow_prefix: bool = True,
    ) -> SwitchSpec:
        """Resolve a command ``-Switch`` by exact match or unambiguous prefix."""
        spec = self.resolve_command(command) if isinstance(command, str) else command
        token = switch_token.strip().lower()
        if not token.startswith("-"):
            raise TessentCommandError(
                f"Expected '-' switch prefix, got '{switch_token}' for '{spec.name}'.",
                code="CMD-003",
            )

        named_switches = [sw for sw in spec.switches if not sw.positional]
        for sw in named_switches:
            if sw.name.lower() == token:
                return sw

        if not allow_prefix:
            raise TessentCommandError(
                f"Unknown switch '{switch_token}' for command '{spec.name}'.",
                code="CMD-003",
            )

        matches = sorted(
            (sw for sw in named_switches if sw.name.lower().startswith(token)),
            key=lambda s: s.name.lower(),
        )
        if not matches:
            raise TessentCommandError(
                f"Unknown switch '{switch_token}' for command '{spec.name}'.",
                code="CMD-003",
            )
        if len(matches) == 1:
            return matches[0]

        match_names = ", ".join(m.name for m in matches)
        raise TessentCommandError(
            f"Ambiguous switch '{switch_token}' for command '{spec.name}'; matches: {match_names}.",
            code="CMD-004",
        )

    def list_commands(
        self,
        *,
        category: str | None = None,
        chapter: str | None = None,
        context: str | None = None,
        mode: str | None = None,
    ) -> list[CommandSpec]:
        """Filter commands by chapter, category, context, or system mode."""
        results: list[CommandSpec] = []
        mode_l = mode.lower() if mode else None
        for spec in self._commands.values():
            if category and spec.category != category:
                continue
            if chapter and spec.chapter != chapter:
                continue
            if mode_l and mode_l not in spec.modes:
                continue
            if context and "*" not in spec.contexts and context not in spec.contexts:
                continue
            results.append(spec)
        return results

    def format_help(self, name_or_prefix: str) -> str:
        """Return Tessent-style offline help text for a command."""
        spec = self.resolve_command(name_or_prefix)
        lines = [
            f"Command: {spec.name} ({spec.chapter}, {spec.category})",
            f"Min Prefix: {spec.min_prefix}",
            f"Contexts: {', '.join(spec.contexts)}",
            f"System Modes: {', '.join(m.upper() for m in spec.modes)}",
            f"Summary: {spec.summary}",
            f"Usage: {spec.usage}",
        ]
        if spec.aliases:
            lines.append(f"Aliases: {', '.join(spec.aliases)}")
        if spec.switches:
            lines.append("Arguments / Switches:")
            for sw in spec.switches:
                enum_note = f" {{{'|'.join(sw.enum_values)}}}" if sw.enum_values else ""
                req = " [required]" if sw.required else ""
                lines.append(
                    f"  {sw.name:<28} ({sw.value_type}{enum_note}, min: {sw.min_prefix}){req} - {sw.description}"
                )
        return "\n".join(lines)


def _parse_command_spec(name: str, raw: dict[str, Any]) -> CommandSpec:
    switches: list[SwitchSpec] = []
    for sw_raw in raw.get("switches", ()):
        switches.append(
            SwitchSpec(
                name=str(sw_raw["name"]),
                positional=bool(sw_raw.get("positional", False)),
                required=bool(sw_raw.get("required", False)),
                repeatable=bool(sw_raw.get("repeatable", False)),
                min_prefix=str(sw_raw.get("min_prefix", sw_raw["name"])),
                value_type=str(sw_raw.get("value_type", "string")),
                enum_values=tuple(str(v) for v in sw_raw.get("enum_values", ())),
                description=str(sw_raw.get("description", "")),
            )
        )
    return CommandSpec(
        name=str(raw.get("name", name)),
        chapter=str(raw["chapter"]),
        category=str(raw["category"]),
        min_prefix=str(raw["min_prefix"]),
        aliases=tuple(str(a) for a in raw.get("aliases", ())),
        contexts=tuple(str(c) for c in raw.get("contexts", ("*",))),
        modes=tuple(str(m).lower() for m in raw.get("modes", ())),
        summary=str(raw["summary"]),
        usage=str(raw["usage"]),
        switches=tuple(switches),
    )


def validate_commands_kb(
    raw_data: dict[str, Any],
    *,
    expected_count: int | None = None,
) -> list[str]:
    """Validate raw JSON payload and verify prefix resolution determinism.

    Returns a list of human-readable validation errors (empty if valid).
    """
    errors: list[str] = []
    for top_key in ("schema_version", "source", "command_count", "contexts", "commands"):
        if top_key not in raw_data:
            errors.append(f"Missing top-level key '{top_key}'.")
    if errors:
        return errors

    raw_commands = raw_data["commands"]
    if not isinstance(raw_commands, dict):
        return ["Top-level 'commands' must be a JSON object."]

    declared_count = raw_data["command_count"]
    if declared_count != len(raw_commands):
        errors.append(
            f"Declared command_count ({declared_count}) != actual ({len(raw_commands)})."
        )
    if expected_count is not None and len(raw_commands) != expected_count:
        errors.append(
            f"Expected {expected_count} commands, found {len(raw_commands)}."
        )

    parsed: dict[str, CommandSpec] = {}
    seen_aliases: dict[str, str] = {}

    for key, entry in raw_commands.items():
        if not isinstance(entry, dict):
            errors.append(f"Command '{key}' entry must be an object.")
            continue
        req_fields = ("name", "chapter", "category", "min_prefix", "contexts", "modes", "summary", "usage", "switches")
        missing = [f for f in req_fields if f not in entry]
        if missing:
            errors.append(f"Command '{key}' missing required fields: {', '.join(missing)}.")
            continue

        if entry["name"] != key:
            errors.append(f"Command key '{key}' does not match name '{entry['name']}'.")
        if entry["chapter"] not in VALID_CHAPTERS:
            errors.append(f"Command '{key}' has invalid chapter '{entry['chapter']}'.")
        if not entry["summary"].strip() or not entry["usage"].strip():
            errors.append(f"Command '{key}' has empty summary or usage.")

        modes = entry["modes"]
        if not isinstance(modes, list) or not modes:
            errors.append(f"Command '{key}' must specify at least one valid mode.")
        else:
            bad_modes = [m for m in modes if str(m).lower() not in VALID_MODES]
            if bad_modes:
                errors.append(f"Command '{key}' has invalid modes: {bad_modes}.")

        seen_sw: set[str] = set()
        for sw in entry["switches"]:
            sw_name = sw.get("name", "")
            if not sw_name:
                errors.append(f"Command '{key}' contains a switch with empty name.")
                continue
            sw_l = sw_name.lower()
            if sw_l in seen_sw:
                errors.append(f"Command '{key}' defines duplicate switch '{sw_name}'.")
            seen_sw.add(sw_l)
            vtype = sw.get("value_type")
            if vtype not in VALID_VALUE_TYPES:
                errors.append(f"Command '{key}' switch '{sw_name}' has invalid value_type '{vtype}'.")
            if vtype == "enum" and not sw.get("enum_values"):
                errors.append(f"Command '{key}' enum switch '{sw_name}' must define enum_values.")

        for alias in entry.get("aliases", ()):
            al = str(alias).lower()
            if al in seen_aliases:
                errors.append(f"Duplicate alias '{alias}' on '{key}' and '{seen_aliases[al]}'.")
            seen_aliases[al] = key

        parsed[key] = _parse_command_spec(key, entry)

    if errors:
        return errors

    kb = CommandKnowledgeBase(
        schema_version=str(raw_data["schema_version"]),
        source=str(raw_data["source"]),
        contexts=tuple(str(c) for c in raw_data["contexts"]),
        commands=parsed,
    )

    for cmd_name, spec in parsed.items():
        if not cmd_name.lower().startswith(spec.min_prefix.lower()):
            errors.append(f"Command '{cmd_name}' min_prefix '{spec.min_prefix}' is not a prefix of its name.")
            continue
        try:
            resolved = kb.resolve_command(spec.min_prefix)
            if resolved.name != cmd_name:
                errors.append(
                    f"Command '{cmd_name}' min_prefix '{spec.min_prefix}' resolved to '{resolved.name}'."
                )
        except (KnowledgeError, TessentCommandError) as exc:
            errors.append(f"Command '{cmd_name}' min_prefix '{spec.min_prefix}' failed: {exc.message}")

        for sw in spec.switches:
            if sw.positional:
                continue
            if not sw.name.lower().startswith(sw.min_prefix.lower()):
                errors.append(
                    f"Command '{cmd_name}' switch '{sw.name}' min_prefix '{sw.min_prefix}' is not a prefix."
                )
                continue
            try:
                resolved_sw = kb.resolve_switch(spec, sw.min_prefix)
                if resolved_sw.name != sw.name:
                    errors.append(
                        f"Command '{cmd_name}' switch '{sw.name}' min_prefix '{sw.min_prefix}' resolved to '{resolved_sw.name}'."
                    )
            except (KnowledgeError, TessentCommandError) as exc:
                errors.append(
                    f"Command '{cmd_name}' switch '{sw.name}' min_prefix '{sw.min_prefix}' failed: {exc.message}"
                )

    return errors


def load_commands_kb(path: str | Path | None = None) -> CommandKnowledgeBase:
    """Load and validate ``commands_kb.json`` from disk."""
    kb_path = Path(path) if path is not None else DEFAULT_COMMANDS_KB_PATH
    if not kb_path.is_file():
        raise KnowledgeError(
            f"Command knowledge base file not found: {kb_path}",
            code="KB-404",
        )
    try:
        raw_data = json.loads(kb_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise KnowledgeError(
            f"Failed to parse command knowledge base '{kb_path}': {exc}",
            code="KB-003",
        ) from exc

    errors = validate_commands_kb(raw_data)
    if errors:
        preview = "; ".join(errors[:5])
        raise KnowledgeError(
            f"Command knowledge base validation failed ({len(errors)} error(s)): {preview}",
            code="KB-004",
        )

    commands = {
        name: _parse_command_spec(name, entry)
        for name, entry in raw_data["commands"].items()
    }
    return CommandKnowledgeBase(
        schema_version=str(raw_data["schema_version"]),
        source=str(raw_data["source"]),
        contexts=tuple(str(c) for c in raw_data["contexts"]),
        commands=commands,
    )


@lru_cache(maxsize=1)
def get_default_commands_kb() -> CommandKnowledgeBase:
    """Return cached default ``CommandKnowledgeBase`` instance."""
    return load_commands_kb(DEFAULT_COMMANDS_KB_PATH)


__all__ = [
    "CommandKnowledgeBase",
    "CommandSpec",
    "DEFAULT_COMMANDS_KB_PATH",
    "SwitchSpec",
    "VALID_CHAPTERS",
    "VALID_MODES",
    "VALID_VALUE_TYPES",
    "compute_min_prefixes",
    "get_default_commands_kb",
    "load_commands_kb",
    "validate_commands_kb",
]
