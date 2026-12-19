"""Tessent 23-family DRC knowledge base loader, validator, and indexed lookup.

Layer 0 module: depends solely on Python stdlib and ``agent_mama.errors``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from agent_mama.errors import DrcViolationError, KnowledgeError

VALID_DRC_HANDLINGS = frozenset({"Error", "Warning", "Note", "Ignore"})
VALID_DRC_FAMILIES: tuple[str, ...] = (
    "A",
    "ASSERT",
    "B",
    "C",
    "D",
    "DFT_C",
    "DFT_S",
    "E",
    "F",
    "FN/FP/FG",
    "G",
    "I",
    "ICL",
    "K",
    "P",
    "R",
    "S",
    "SSN_ICL",
    "SSN_R",
    "T",
    "V",
    "W",
    "XB",
)
MIN_DRC_RULE_COUNT = 556

DEFAULT_DRC_KB_PATH = Path(__file__).resolve().parent / "drc_kb.json"

_OCCURRENCE_SUFFIX_RE = re.compile(r"^(.+)-\d+$")
_RULE_ID_RE = re.compile(r"^([A-Z][A-Z_]*)(\d+)$")


class _SafeFormatDict(dict[str, Any]):
    """Dictionary returning ``<key>`` placeholder when a callout field is omitted."""

    def __missing__(self, key: str) -> str:
        return f"<{key}>"


@dataclass(frozen=True, slots=True)
class DrcFamilySpec:
    """Metadata describing one of the 23 Tessent DRC rule families."""

    name: str
    title: str
    description: str
    sub_prefixes: tuple[str, ...]
    contexts: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "sub_prefixes": list(self.sub_prefixes),
            "contexts": list(self.contexts),
        }


@dataclass(frozen=True, slots=True)
class DrcRuleSpec:
    """Normalized metadata for a single Tessent DRC rule."""

    rule_id: str
    family: str
    prefix: str
    number: int
    title: str
    description: str
    default_handling: str
    overridable: bool
    allowed_handlings: tuple[str, ...]
    contexts: tuple[str, ...]
    phase: str
    visualizable: bool
    callout_template: str
    remediation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "family": self.family,
            "prefix": self.prefix,
            "number": self.number,
            "title": self.title,
            "description": self.description,
            "default_handling": self.default_handling,
            "overridable": self.overridable,
            "allowed_handlings": list(self.allowed_handlings),
            "contexts": list(self.contexts),
            "phase": self.phase,
            "visualizable": self.visualizable,
            "callout_template": self.callout_template,
            "remediation": self.remediation,
        }


class DrcKnowledgeBase:
    """Fast O(1) indexed store of Tessent's 23 DRC families and 556+ rules."""

    def __init__(
        self,
        *,
        schema_version: str,
        source: str,
        families: dict[str, DrcFamilySpec],
        rules: dict[str, DrcRuleSpec],
    ) -> None:
        self.schema_version = schema_version
        self.source = source
        self._families: dict[str, DrcFamilySpec] = dict(sorted(families.items()))
        self._rules: dict[str, DrcRuleSpec] = {
            r.rule_id.upper(): r
            for r in sorted(rules.values(), key=lambda spec: (spec.prefix, spec.number))
        }

        # Pre-built O(1) secondary indices
        self._by_family: dict[str, list[DrcRuleSpec]] = {fam: [] for fam in self._families}
        self._by_prefix: dict[str, list[DrcRuleSpec]] = {}
        self._prefix_to_family: dict[str, str] = {}
        self._by_context: dict[str, list[DrcRuleSpec]] = {}

        for fam_name, fam_spec in self._families.items():
            self._prefix_to_family[fam_name.upper()] = fam_name
            for sub in fam_spec.sub_prefixes:
                self._prefix_to_family[sub.upper()] = fam_name

        for rule in self._rules.values():
            self._by_family.setdefault(rule.family, []).append(rule)
            self._by_prefix.setdefault(rule.prefix.upper(), []).append(rule)
            for ctx in rule.contexts:
                self._by_context.setdefault(ctx.lower(), []).append(rule)

    @property
    def family_count(self) -> int:
        return len(self._families)

    @property
    def rule_count(self) -> int:
        return len(self._rules)

    @property
    def families(self) -> dict[str, DrcFamilySpec]:
        return dict(self._families)

    @property
    def rules(self) -> dict[str, DrcRuleSpec]:
        return dict(self._rules)

    @staticmethod
    def normalize_rule_id(rule_id_or_occurrence: str) -> str:
        """Normalize ``c1-1`` or ``T3-12`` to canonical rule ID (``C1``, ``T3``)."""
        token = rule_id_or_occurrence.strip().upper()
        match = _OCCURRENCE_SUFFIX_RE.match(token)
        if match:
            return match.group(1)
        return token

    def get_rule(self, rule_id_or_occurrence: str) -> DrcRuleSpec:
        """O(1) lookup by rule ID or occurrence ID (e.g. ``C1`` or ``C1-1``)."""
        token = rule_id_or_occurrence.strip().upper()
        if not token:
            raise KnowledgeError("DRC rule ID cannot be empty.", code="KB-010")
        if token in self._rules:
            return self._rules[token]

        base = self.normalize_rule_id(token)
        if base in self._rules:
            return self._rules[base]

        raise KnowledgeError(
            f"Unknown DRC rule ID '{rule_id_or_occurrence}'.",
            code="KB-011",
        )

    def has_rule(self, rule_id_or_occurrence: str) -> bool:
        try:
            self.get_rule(rule_id_or_occurrence)
            return True
        except KnowledgeError:
            return False

    def get_family(self, family_or_prefix: str) -> DrcFamilySpec:
        """Resolve a family name (e.g. ``FN/FP/FG``) or sub-prefix (e.g. ``FN``)."""
        key = family_or_prefix.strip().upper()
        if key in self._prefix_to_family:
            return self._families[self._prefix_to_family[key]]
        if key == "FN_FP_FG" and "FN/FP/FG" in self._families:
            return self._families["FN/FP/FG"]
        raise KnowledgeError(
            f"Unknown DRC family '{family_or_prefix}'.",
            code="KB-012",
        )

    def get_rules_by_family(self, family_or_prefix: str) -> list[DrcRuleSpec]:
        """Return rules for a canonical family or specific sub-prefix (``FN``, ``FP``, ``FG``)."""
        key = family_or_prefix.strip().upper()
        if key == "FN_FP_FG":
            key = "FN/FP/FG"
        fam_spec = self.get_family(key)
        # If caller queried a sub-prefix like 'FN' inside 'FN/FP/FG', narrow to that prefix.
        if key != fam_spec.name.upper() and key in self._by_prefix:
            return list(self._by_prefix[key])
        return list(self._by_family.get(fam_spec.name, ()))

    def get_rules_by_context(self, context: str) -> list[DrcRuleSpec]:
        """Return all rules active in the given Tessent context (including ``*`` rules)."""
        ctx_l = context.strip().lower()
        seen: dict[str, DrcRuleSpec] = {}
        for r in self._by_context.get("*", ()):
            seen[r.rule_id] = r
        if ctx_l != "*":
            for r in self._by_context.get(ctx_l, ()):
                seen[r.rule_id] = r
        return sorted(seen.values(), key=lambda spec: (spec.prefix, spec.number))

    def list_rules(
        self,
        *,
        family: str | None = None,
        context: str | None = None,
        default_handling: str | None = None,
        overridable: bool | None = None,
        visualizable: bool | None = None,
        phase: str | None = None,
    ) -> list[DrcRuleSpec]:
        """Filter DRC rules using pre-built indices."""
        if family is not None:
            candidates = self.get_rules_by_family(family)
        elif context is not None:
            candidates = self.get_rules_by_context(context)
        else:
            candidates = list(self._rules.values())

        ctx_l = context.strip().lower() if context else None
        handling_norm = default_handling.capitalize() if default_handling else None
        phase_l = phase.strip().lower() if phase else None

        results: list[DrcRuleSpec] = []
        for rule in candidates:
            if ctx_l and "*" not in rule.contexts and ctx_l not in (c.lower() for c in rule.contexts):
                continue
            if handling_norm and rule.default_handling != handling_norm:
                continue
            if overridable is not None and rule.overridable != overridable:
                continue
            if visualizable is not None and rule.visualizable != visualizable:
                continue
            if phase_l and rule.phase.lower() != phase_l:
                continue
            results.append(rule)
        return results

    def validate_handling_override(self, rule_id: str, target_handling: str) -> str:
        """Validate ``set_drc_handling`` target severity against rule policy."""
        spec = self.get_rule(rule_id)
        normalized = target_handling.strip().capitalize()
        if normalized not in VALID_DRC_HANDLINGS:
            raise KnowledgeError(
                f"Invalid DRC handling '{target_handling}'. Expected one of {sorted(VALID_DRC_HANDLINGS)}.",
                code="KB-013",
            )
        if not spec.overridable and normalized != spec.default_handling:
            raise DrcViolationError(
                f"DRC rule '{spec.rule_id}' is not overridable (locked at {spec.default_handling}).",
                code=spec.rule_id,
            )
        if normalized not in spec.allowed_handlings:
            raise DrcViolationError(
                f"DRC rule '{spec.rule_id}' cannot be set to '{normalized}'; allowed: {', '.join(spec.allowed_handlings)}.",
                code=spec.rule_id,
            )
        return normalized

    def render_callout(self, rule_id_or_occurrence: str, **fields: Any) -> str:
        """Format Visualizer DRC callout text safely even with partial fields."""
        spec = self.get_rule(rule_id_or_occurrence)
        safe_fields = _SafeFormatDict({k: v for k, v in fields.items() if v is not None})
        return spec.callout_template.format_map(safe_fields)

    def format_rule_help(self, rule_id_or_occurrence: str) -> str:
        """Return Tessent ``report_drc_rules`` style detail block for one rule."""
        spec = self.get_rule(rule_id_or_occurrence)
        lines = [
            f"Rule: {spec.rule_id} (Family: {spec.family}, Phase: {spec.phase})",
            f"Title: {spec.title}",
            f"Default Handling: {spec.default_handling} (Overridable: {'Yes' if spec.overridable else 'No'})",
            f"Allowed Handlings: {', '.join(spec.allowed_handlings)}",
            f"Contexts: {', '.join(spec.contexts)}",
            f"Visualizable: {'Yes' if spec.visualizable else 'No'}",
            f"Description: {spec.description}",
            f"Remediation: {spec.remediation}",
        ]
        return "\n".join(lines)


def _parse_family_spec(name: str, raw: dict[str, Any]) -> DrcFamilySpec:
    return DrcFamilySpec(
        name=str(raw.get("name", name)),
        title=str(raw["title"]),
        description=str(raw["description"]),
        sub_prefixes=tuple(str(p) for p in raw.get("sub_prefixes", (name,))),
        contexts=tuple(str(c) for c in raw.get("contexts", ("*",))),
    )


def _parse_rule_spec(rule_id: str, raw: dict[str, Any]) -> DrcRuleSpec:
    return DrcRuleSpec(
        rule_id=str(raw.get("rule_id", rule_id)),
        family=str(raw["family"]),
        prefix=str(raw["prefix"]),
        number=int(raw["number"]),
        title=str(raw["title"]),
        description=str(raw["description"]),
        default_handling=str(raw["default_handling"]),
        overridable=bool(raw["overridable"]),
        allowed_handlings=tuple(str(h) for h in raw["allowed_handlings"]),
        contexts=tuple(str(c) for c in raw.get("contexts", ("*",))),
        phase=str(raw["phase"]),
        visualizable=bool(raw["visualizable"]),
        callout_template=str(raw["callout_template"]),
        remediation=str(raw["remediation"]),
    )


def validate_drc_kb(
    raw_data: dict[str, Any],
    *,
    min_rules: int = MIN_DRC_RULE_COUNT,
) -> list[str]:
    """Validate ``drc_kb.json`` schema, 23-family completeness, and rule fields."""
    errors: list[str] = []
    for top_key in ("schema_version", "source", "family_count", "rule_count", "families", "rules"):
        if top_key not in raw_data:
            errors.append(f"Missing top-level key '{top_key}'.")
    if errors:
        return errors

    raw_families = raw_data["families"]
    raw_rules = raw_data["rules"]
    if not isinstance(raw_families, dict) or not isinstance(raw_rules, dict):
        return ["Top-level 'families' and 'rules' must be JSON objects."]

    if raw_data["family_count"] != len(raw_families):
        errors.append(
            f"Declared family_count ({raw_data['family_count']}) != actual ({len(raw_families)})."
        )
    if set(raw_families.keys()) != set(VALID_DRC_FAMILIES):
        missing = sorted(set(VALID_DRC_FAMILIES) - set(raw_families.keys()))
        extra = sorted(set(raw_families.keys()) - set(VALID_DRC_FAMILIES))
        errors.append(f"Family mismatch (missing={missing}, extra={extra}).")

    if raw_data["rule_count"] != len(raw_rules):
        errors.append(
            f"Declared rule_count ({raw_data['rule_count']}) != actual ({len(raw_rules)})."
        )
    if len(raw_rules) < min_rules:
        errors.append(f"Expected at least {min_rules} DRC rules, found {len(raw_rules)}.")

    for fam_key, fam_entry in raw_families.items():
        if not isinstance(fam_entry, dict):
            errors.append(f"Family '{fam_key}' entry must be an object.")
            continue
        for req in ("name", "title", "description", "sub_prefixes", "contexts"):
            if req not in fam_entry:
                errors.append(f"Family '{fam_key}' missing '{req}'.")

    seen_upper: set[str] = set()
    family_counts: dict[str, int] = {fam: 0 for fam in raw_families}

    req_rule_fields = (
        "rule_id",
        "family",
        "prefix",
        "number",
        "title",
        "description",
        "default_handling",
        "overridable",
        "allowed_handlings",
        "contexts",
        "phase",
        "visualizable",
        "callout_template",
        "remediation",
    )

    for key, entry in raw_rules.items():
        if not isinstance(entry, dict):
            errors.append(f"Rule '{key}' entry must be an object.")
            continue
        missing = [f for f in req_rule_fields if f not in entry]
        if missing:
            errors.append(f"Rule '{key}' missing required fields: {', '.join(missing)}.")
            continue

        if entry["rule_id"] != key:
            errors.append(f"Rule key '{key}' does not match rule_id '{entry['rule_id']}'.")
        upper_id = key.upper()
        if upper_id in seen_upper:
            errors.append(f"Duplicate rule_id '{key}' (case-insensitive).")
        seen_upper.add(upper_id)

        m = _RULE_ID_RE.match(upper_id)
        if not m:
            errors.append(f"Rule '{key}' does not follow <PREFIX><NUMBER> format.")
        else:
            if entry["prefix"].upper() != m.group(1) or int(entry["number"]) != int(m.group(2)):
                errors.append(f"Rule '{key}' prefix/number mismatch ({entry['prefix']}, {entry['number']}).")

        fam = entry["family"]
        if fam not in raw_families:
            errors.append(f"Rule '{key}' references unknown family '{fam}'.")
        else:
            family_counts[fam] += 1
            sub_prefixes = raw_families[fam].get("sub_prefixes", ())
            if entry["prefix"] not in sub_prefixes:
                errors.append(f"Rule '{key}' prefix '{entry['prefix']}' not in family '{fam}' sub_prefixes.")

        default_h = entry["default_handling"]
        allowed_h = entry["allowed_handlings"]
        if default_h not in VALID_DRC_HANDLINGS:
            errors.append(f"Rule '{key}' has invalid default_handling '{default_h}'.")
        if not isinstance(allowed_h, list) or not allowed_h:
            errors.append(f"Rule '{key}' must define non-empty allowed_handlings.")
        else:
            bad_h = [h for h in allowed_h if h not in VALID_DRC_HANDLINGS]
            if bad_h:
                errors.append(f"Rule '{key}' has invalid allowed_handlings: {bad_h}.")
            if default_h not in allowed_h:
                errors.append(f"Rule '{key}' default_handling '{default_h}' missing from allowed_handlings.")
            if not entry["overridable"] and allowed_h != [default_h]:
                errors.append(f"Non-overridable rule '{key}' must only allow [{default_h}].")

        for txt_field in ("title", "description", "callout_template", "remediation", "phase"):
            if not str(entry[txt_field]).strip():
                errors.append(f"Rule '{key}' has empty '{txt_field}'.")

        if not isinstance(entry["contexts"], list) or not entry["contexts"]:
            errors.append(f"Rule '{key}' must specify at least one context.")

    empty_families = [fam for fam, cnt in family_counts.items() if cnt == 0]
    if empty_families:
        errors.append(f"Families with zero rules: {empty_families}.")

    return errors


def load_drc_kb(path: str | Path | None = None) -> DrcKnowledgeBase:
    """Load and validate ``drc_kb.json`` from disk."""
    kb_path = Path(path) if path is not None else DEFAULT_DRC_KB_PATH
    if not kb_path.is_file():
        raise KnowledgeError(
            f"DRC knowledge base file not found: {kb_path}",
            code="KB-404",
        )
    try:
        raw_data = json.loads(kb_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise KnowledgeError(
            f"Failed to parse DRC knowledge base '{kb_path}': {exc}",
            code="KB-014",
        ) from exc

    errors = validate_drc_kb(raw_data)
    if errors:
        preview = "; ".join(errors[:5])
        raise KnowledgeError(
            f"DRC knowledge base validation failed ({len(errors)} error(s)): {preview}",
            code="KB-015",
        )

    families = {
        fam_name: _parse_family_spec(fam_name, entry)
        for fam_name, entry in raw_data["families"].items()
    }
    rules = {
        rule_id: _parse_rule_spec(rule_id, entry)
        for rule_id, entry in raw_data["rules"].items()
    }
    return DrcKnowledgeBase(
        schema_version=str(raw_data["schema_version"]),
        source=str(raw_data["source"]),
        families=families,
        rules=rules,
    )


@lru_cache(maxsize=1)
def get_default_drc_kb() -> DrcKnowledgeBase:
    """Return cached default ``DrcKnowledgeBase`` instance."""
    return load_drc_kb(DEFAULT_DRC_KB_PATH)


__all__ = [
    "DEFAULT_DRC_KB_PATH",
    "DrcFamilySpec",
    "DrcKnowledgeBase",
    "DrcRuleSpec",
    "MIN_DRC_RULE_COUNT",
    "VALID_DRC_FAMILIES",
    "VALID_DRC_HANDLINGS",
    "get_default_drc_kb",
    "load_drc_kb",
    "validate_drc_kb",
]
