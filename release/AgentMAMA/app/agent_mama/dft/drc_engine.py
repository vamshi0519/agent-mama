"""Core Stage F DRC Engine Framework (Evaluators, Handling Overrides & Waivers).

Stage F Phase 37 (Milestone M047) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): imports Python stdlib, Layer 0
(``agent_mama.errors``, ``agent_mama.knowledge``), Layer 1 (``agent_mama.core``),
and sibling ``agent_mama.dft`` modules only. Must not import ``atpg``, ``sim``,
``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    DesignIR,
    DrcViolation,
    FlatModel,
    PatternSet,
    ScanMode,
)
from agent_mama.core.procfile_engine import ProcFileDocument
from agent_mama.dft.learning import LearningResult
from agent_mama.errors import DrcViolationError, SourceSpan
from agent_mama.knowledge import DrcKnowledgeBase, DrcRuleSpec, get_default_drc_kb


@dataclass(slots=True)
class DrcAnalysisOptions:
    """Configuration options controlling ``check_design_rules`` execution."""

    auto_check_on_analysis: bool = True
    atpg_analysis: bool = False
    atpg_analysis_rules: frozenset[str] = frozenset()
    max_occurrences_per_rule: int = 100
    verbose: bool = False

    def uses_atpg_analysis(self, rule_id: str) -> bool:
        """Return True if global or per-rule ``-atpg_analysis`` is enabled."""
        return self.atpg_analysis or rule_id.upper() in self.atpg_analysis_rules


@dataclass(slots=True)
class DrcContext:
    """Read-only snapshot of active design, constraints, libraries & procedures for DRC."""

    design: DesignIR | None = None
    flat_model: FlatModel | None = None
    cell_registry: CellLibraryRegistry | None = None
    scan_modes: Mapping[str, ScanMode] = field(default_factory=dict)
    procfile: ProcFileDocument | None = None
    learning: LearningResult | None = None
    tied_signals: Mapping[str, str] = field(default_factory=dict)
    input_constraints: Mapping[str, str] = field(default_factory=dict)
    cell_constraints: Mapping[str, str] = field(default_factory=dict)
    pattern_set: PatternSet | None = None
    context_string: str = "dft -scan"
    tsdb_dir: Path | None = None
    handling_overrides: dict[str, str] = field(default_factory=dict)
    waived_occurrences: set[str] = field(default_factory=set)
    options: DrcAnalysisOptions = field(default_factory=DrcAnalysisOptions)


@dataclass(slots=True)
class DrcFindingSpec:
    """Raw candidate DRC finding produced by a rule evaluator prior to handling/waiver resolution."""

    rule_id: str
    message: str
    hier_instance: str | None = None
    hier_pin: str | None = None
    net_name: str | None = None
    gate_id: int | None = None
    clock_name: str | None = None
    chain_name: str | None = None
    cone_gate_ids: tuple[int, ...] = ()
    callout_fields: dict[str, Any] = field(default_factory=dict)
    span: SourceSpan | None = None


DrcEvaluatorFn = Callable[[DrcContext], Sequence[DrcFindingSpec]]


@dataclass(slots=True)
class DrcRunReport:
    """Aggregated report returned by :meth:`DrcEngine.check_design_rules`."""

    violations: list[DrcViolation] = field(default_factory=list)
    checked_families: tuple[str, ...] = ()
    error_count: int = 0
    warning_count: int = 0
    note_count: int = 0
    waived_count: int = 0

    @property
    def has_fatal_errors(self) -> bool:
        return self.error_count > 0

    def format_tessent(self) -> str:
        """Render all non-ignored violations in authentic Tessent diagnostic format."""
        lines: list[str] = []
        for v in self.violations:
            tag = "[WAIVED] " if v.waived else ""
            loc = v.hier_pin or v.hier_instance or v.chain_name or v.clock_name
            loc_str = f" ({loc})" if loc else ""
            lines.append(f"// {v.severity}: [{v.rule_id}] ({v.occurrence_id}) {tag}{v.message}{loc_str}")
        lines.append(
            f"// DRC Summary: errors={self.error_count}, warnings={self.warning_count}, "
            f"notes={self.note_count}, waived={self.waived_count}"
        )
        return "\n".join(lines)


class DrcEngine:
    """Extensible Stage F DRC engine coordinating evaluators, KB policies, and waivers."""

    def __init__(
        self,
        *,
        drc_kb: DrcKnowledgeBase | None = None,
        options: DrcAnalysisOptions | None = None,
    ) -> None:
        self.drc_kb = drc_kb or get_default_drc_kb()
        self.options = options or DrcAnalysisOptions()
        self._evaluators: list[tuple[str, DrcEvaluatorFn]] = []
        self._plugin_evaluators: set[int] = set()
        self._plugin_rules: dict[str, DrcRuleSpec] = {}

    def register_evaluator(self, family: str, evaluator: DrcEvaluatorFn) -> None:
        """Register or replace a DRC rule-family evaluation function (e.g. ``'G'``, ``'P'``, ``'R'``)."""
        for f, fn in self._evaluators:
            if f == family:
                self._plugin_evaluators.discard(id(fn))
        self._evaluators = [(f, fn) for f, fn in self._evaluators if f != family]
        self._evaluators.append((family, evaluator))

    def register_plugin_evaluator(self, family: str, evaluator: DrcEvaluatorFn) -> None:
        """Register a modular plugin DRC evaluator alongside peer plugins in ``family``.

        Replaces any legacy non-plugin evaluator in ``family`` and deduplicates
        same-named re-registrations, allowing multiple Stage K plugins (e.g.,
        ``WrapperPlugin`` for R1-R5 and ``OccPlugin`` for R18/R19/R27/R28) to
        coexist cleanly inside the same DRC family.
        """
        qname = getattr(evaluator, "__qualname__", repr(evaluator))
        kept: list[tuple[str, DrcEvaluatorFn]] = []
        for f, fn in self._evaluators:
            if f != family:
                kept.append((f, fn))
                continue
            if id(fn) in self._plugin_evaluators and getattr(fn, "__qualname__", repr(fn)) != qname:
                kept.append((f, fn))
            else:
                self._plugin_evaluators.discard(id(fn))
        kept.append((family, evaluator))
        self._plugin_evaluators.add(id(evaluator))
        self._evaluators = kept

    def register_plugin_rule(self, rule_spec: DrcRuleSpec) -> None:
        """Dynamically register a plugin-provided ``DrcRuleSpec`` without mutating shared KB."""
        self._plugin_rules[rule_spec.rule_id.upper()] = rule_spec

    def get_rule_spec(self, rule_id: str) -> DrcRuleSpec:
        """Resolve a rule specification checking plugin rules before built-in KB."""
        key = rule_id.strip().upper()
        if key in self._plugin_rules:
            return self._plugin_rules[key]
        return self.drc_kb.get_rule(rule_id)

    def registered_families(self) -> tuple[str, ...]:
        fams = list(fam for fam, _ in self._evaluators)
        for rs in self._plugin_rules.values():
            fams.append(rs.family)
        return tuple(dict.fromkeys(fams))

    def registered_family_coverage(self) -> dict[str, Any]:
        """Compare registered evaluators against all 23 families in ``DrcKnowledgeBase``."""
        kb_fams = set(self.drc_kb.families)
        reg_fams = set(self.registered_families())
        return {
            "kb_count": len(kb_fams),
            "registered_count": len(reg_fams),
            "missing": tuple(sorted(kb_fams - reg_fams)),
            "complete": kb_fams.issubset(reg_fams),
        }

    def effective_handling(
        self,
        rule_id: str,
        overrides: Mapping[str, str] | None = None,
    ) -> tuple[str, str, str]:
        """Return ``(canonical_rule_id, family, handling)`` honoring session overrides."""
        spec = self.get_rule_spec(rule_id)
        if overrides and spec.rule_id in overrides:
            return spec.rule_id, spec.family, overrides[spec.rule_id]
        return spec.rule_id, spec.family, spec.default_handling

    def check_design_rules(
        self,
        ctx: DrcContext,
        *,
        rule_filter: str | None = None,
        ignore_errors: bool = False,
        raise_on_error: bool = False,
    ) -> DrcRunReport:
        """Execute registered DRC evaluators and materialize ``DrcViolation`` occurrences."""
        raw_findings: list[DrcFindingSpec] = []
        used_families: list[str] = []
        rf_upper = rule_filter.strip().upper() if rule_filter else None

        for fam, evaluator in self._evaluators:
            fam_up = fam.upper()
            fam_parts = fam_up.split("/")
            if rf_upper and not any(
                rf_upper == part
                or (rf_upper.startswith(part) and (len(rf_upper) == len(part) or rf_upper[len(part)].isdigit()))
                or part.startswith(rf_upper)
                for part in fam_parts
            ) and not any(
                rs.family.upper() == fam_up
                and (rs.rule_id.upper().startswith(rf_upper) or rf_upper.startswith(rs.prefix.upper()))
                for rs in self._plugin_rules.values()
            ):
                continue
            used_families.append(fam)
            raw_findings.extend(evaluator(ctx))

        occ_counters: dict[str, int] = {}
        violations: list[DrcViolation] = []
        err_cnt = 0
        warn_cnt = 0
        note_cnt = 0
        waived_cnt = 0

        for f in raw_findings:
            canon_id, family, handling = self.effective_handling(f.rule_id, ctx.handling_overrides)
            if rf_upper and not (canon_id.upper() == rf_upper or canon_id.upper().startswith(rf_upper)):
                continue
            if handling == "Ignore":
                continue

            cnt = occ_counters.get(canon_id, 0) + 1
            if cnt > ctx.options.max_occurrences_per_rule:
                continue
            occ_counters[canon_id] = cnt
            occ_id = f"{canon_id}-{cnt}"
            is_waived = occ_id in ctx.waived_occurrences or canon_id in ctx.waived_occurrences

            callout_txt: str | None = None
            if f.callout_fields:
                if canon_id.upper() in self._plugin_rules:
                    pspec = self._plugin_rules[canon_id.upper()]
                    try:
                        callout_txt = pspec.callout_template.format(**f.callout_fields)
                    except KeyError:
                        callout_txt = f"{canon_id}: {f.message}"
                else:
                    callout_txt = self.drc_kb.render_callout(canon_id, **f.callout_fields)

            v = DrcViolation(
                occurrence_id=occ_id,
                rule_id=canon_id,
                family=family,
                severity=handling,
                message=f.message,
                hier_instance=f.hier_instance,
                hier_pin=f.hier_pin,
                net_name=f.net_name,
                gate_id=f.gate_id,
                clock_name=f.clock_name,
                chain_name=f.chain_name,
                cone_gate_ids=f.cone_gate_ids,
                callout_text=callout_txt,
                waived=is_waived,
                span=f.span,
            )
            violations.append(v)

            if is_waived:
                waived_cnt += 1
            elif handling == "Error":
                err_cnt += 1
            elif handling == "Warning":
                warn_cnt += 1
            else:
                note_cnt += 1

        report = DrcRunReport(
            violations=violations,
            checked_families=tuple(dict.fromkeys(used_families)),
            error_count=err_cnt,
            warning_count=warn_cnt,
            note_count=note_cnt,
            waived_count=waived_cnt,
        )
        if report.has_fatal_errors and raise_on_error and not ignore_errors:
            raise DrcViolationError(
                f"DRC check failed with {report.error_count} error(s):\n{report.format_tessent()}",
                code="DRC-001",
            )
        return report


def format_drc_violations(violations: Sequence[DrcViolation]) -> str:
    """Format an existing list of ``DrcViolation`` objects in Tessent report style."""
    if not violations:
        return "// Note: 0 DRC violations."
    rep = DrcRunReport(
        violations=list(violations),
        error_count=sum(1 for v in violations if v.severity == "Error" and not v.waived),
        warning_count=sum(1 for v in violations if v.severity == "Warning" and not v.waived),
        note_count=sum(1 for v in violations if v.severity == "Note" and not v.waived),
        waived_count=sum(1 for v in violations if v.waived),
    )
    return rep.format_tessent()


__all__ = [
    "DrcAnalysisOptions",
    "DrcContext",
    "DrcEngine",
    "DrcEvaluatorFn",
    "DrcFindingSpec",
    "DrcRunReport",
    "format_drc_violations",
]
