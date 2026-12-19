"""Scannability Rules (``S1``–``S10``) & Non-Scan Cell Classification (``D5``).

Stage F Phase 40 (Milestone M050) implementation.
Strictly **Layer 2** (``agent_mama/dft/``): depends solely on Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
Layer 2 modules (``drc_engine``, ``drc_rules_clock``, ``drc_rules_trace``).
Must not import ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    CellDef,
    CellRole,
    FlatGate,
    FlatModel,
    GateType,
    PinDirection,
    ScanElement,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.drc_rules_clock import (
    ClockRuleAnalyzer,
    _extract_functional_seq_pins,
    _is_icg_cell,
)
from agent_mama.dft.drc_rules_trace import ScanChainTracer, _strip_bus, _trace_through_buffers


_CLOCK_INFER_ERRS: frozenset[str] = frozenset({"C1", "C2", "C21"})
_RESET_INFER_ERRS: frozenset[str] = frozenset({"C6", "C7", "C8"})


# =============================================================================
# Report Data Model
# =============================================================================


@dataclass(slots=True)
class ScannabilityReport:
    """Classified scannable vs. non-scannable sequential elements and S/D5 diagnostics."""

    scannable_elements: list[ScanElement] = field(default_factory=list)
    non_scannable_elements: list[ScanElement] = field(default_factory=list)
    all_elements: dict[int, ScanElement] = field(default_factory=dict)
    s_findings: list[DrcFindingSpec] = field(default_factory=list)
    d5_findings: list[DrcFindingSpec] = field(default_factory=list)
    scan_cell_mapping: dict[str, str] = field(default_factory=dict)
    multibit_cells: list[ScanElement] = field(default_factory=list)

    def format_scan_elements_report(
        self,
        *,
        scannable_only: bool = False,
        non_scannable_only: bool = False,
        reason_filter: str | None = None,
        name_pattern: str | None = None,
    ) -> str:
        """Render ``report_scan_elements`` distinguishing scannable vs. non-scannable flops."""
        items = list(self.all_elements.values())
        if scannable_only:
            items = [e for e in items if not e.is_non_scannable]
        elif non_scannable_only:
            items = [e for e in items if e.is_non_scannable]
        if reason_filter:
            rf = reason_filter.strip().lower()
            items = [e for e in items if (e.is_non_scannable_reason or "").lower() == rf]
        if name_pattern:
            items = [e for e in items if name_pattern in e.hier_instance or name_pattern in e.cell_name]

        sc_cnt = sum(1 for e in self.all_elements.values() if not e.is_non_scannable)
        ns_cnt = sum(1 for e in self.all_elements.values() if e.is_non_scannable)
        if not items:
            return f"// Scan Elements Report (scannable={sc_cnt}, non_scannable={ns_cnt}): <empty selection>"

        lines = [
            f"// Scan Elements Report (total={len(self.all_elements)}, scannable={sc_cnt}, non_scannable={ns_cnt}):"
        ]
        for el in sorted(items, key=lambda e: e.hier_instance):
            status = "NON_SCAN" if el.is_non_scannable else "SCANNABLE"
            reason = f" reason={el.is_non_scannable_reason}" if el.is_non_scannable_reason else ""
            ns_cls = f" class={el.non_scan_class}" if el.non_scan_class else ""
            clk = el.clock_domain or "<unknown>"
            pdom = f" pwr={el.power_domain}" if el.power_domain else ""
            ch = f" chain={el.chain_name}" if el.chain_name else ""
            role = f" role={el.scan_role}" if el.scan_role else " role=scan"
            lines.append(
                f"  {el.hier_instance} ({el.cell_name}): {status}{reason}{ns_cls} "
                f"{role.strip()} clk={clk} edge={el.clock_edge}{pdom}{ch} bits={el.bit_width}"
            )
        return "\n".join(lines)

    def format_nonscan_report(
        self,
        *,
        class_filter: str | None = None,
        name_pattern: str | None = None,
    ) -> str:
        """Render ``report_nonscan_elements`` grouped with non-scan class & reason."""
        items = list(self.non_scannable_elements)
        if class_filter:
            cf = class_filter.strip().upper()
            items = [e for e in items if (e.non_scan_class or "").upper() == cf]
        if name_pattern:
            items = [e for e in items if name_pattern in e.hier_instance or name_pattern in e.cell_name]
        if not items:
            return "// No non-scan elements matching criteria."
        lines = [f"// Non-Scan Elements Report ({len(items)} element(s)):"]
        for el in sorted(items, key=lambda e: e.hier_instance):
            lines.append(
                f"  {el.hier_instance} ({el.cell_name}): class={el.non_scan_class or 'EXCLUDED'} "
                f"reason={el.is_non_scannable_reason or 'unspecified'}"
            )
        return "\n".join(lines)

    def format_cell_mapping_report(self) -> str:
        """Render ``report_scan_cell_mapping`` (non-scan DFF -> paired SDFF)."""
        if not self.scan_cell_mapping:
            return "// No non-scan to scan-cell mappings active."
        lines = [f"// Scan Cell Mapping ({len(self.scan_cell_mapping)} pair(s)):"]
        for dff_name, sdff_name in sorted(self.scan_cell_mapping.items()):
            lines.append(f"  {dff_name} -> {sdff_name}")
        return "\n".join(lines)

    def format_multibit_report(self) -> str:
        """Render ``report_multibit_scan_cells`` summary."""
        if not self.multibit_cells:
            return "// No multi-bit scan cells detected."
        by_inst: dict[str, ScanElement] = {}
        for el in self.multibit_cells:
            by_inst.setdefault(el.hier_instance, el)
        lines = [f"// Multi-Bit Scan Cells ({len(by_inst)}):"]
        for el in sorted(by_inst.values(), key=lambda e: e.hier_instance):
            status = "NON_SCAN" if el.is_non_scannable else "SCANNABLE"
            lines.append(f"  {el.hier_instance} ({el.cell_name}): {status} bits={el.bit_width}")
        return "\n".join(lines)


# =============================================================================
# Scannability Classifier (S1-S10 & D5)
# =============================================================================


class ScanElementClassifier:
    """Evaluates every sequential cell in ``FlatModel`` for ``S1``–``S10`` and ``D5``."""

    def classify(self, ctx: DrcContext) -> ScannabilityReport:
        report = ScannabilityReport()
        fm = ctx.flat_model
        if fm is None or (not fm.dff_ids and not fm.dlat_ids):
            return report

        # Collect library pairing info (S1, S2)
        lib_reg = ctx.cell_registry
        has_lib = lib_reg is not None and lib_reg.cell_count > 0
        diag_by_dff = {}
        if has_lib:
            diag_by_dff = {d.dff_name: d for d in lib_reg.scan_diagnostics}

        # Collect active clock/reset hazards (C1..C21 -> S3, S4, S6, S8) respecting -atpg_analysis
        clk_rep = ClockRuleAnalyzer().analyze(ctx)
        gate_hazards: dict[int, set[str]] = {}
        for f in clk_rep.findings:
            if f.gate_id is not None:
                gate_hazards.setdefault(f.gate_id, set()).add(f.rule_id)

        # Gather user exclusions (S5), explicit nonscan_cells (D5), and instance metadata
        exclusions, non_scan_map, inst_meta, dont_touch_mods = self._collect_design_metadata(ctx)
        chain_family_edge = self._chain_family_edge_policy(ctx)
        tracer = ScanChainTracer()
        shift_vals, _, _, _, _, _ = tracer._simulate_shift(ctx, fm, [], [])

        all_seq = list(fm.dff_ids) + list(fm.dlat_ids)
        for seq_gid in all_seq:
            gate = fm.gates[seq_gid]
            cdef = lib_reg.get_cell(gate.cell_name) if (has_lib and gate.cell_name) else None
            if _is_icg_cell(gate, fm, cdef):
                continue

            inst = gate.hier_instance or gate.name
            cname = gate.cell_name or gate.gate_type.value
            _, clk_gid, _, _ = _extract_functional_seq_pins(fm, gate, cdef)
            clk_dom = tracer._resolve_clock_domain(fm, clk_gid) if clk_gid is not None else None
            clk_edge = "negedge" if gate.clock_polarity < 0 else "posedge"

            meta = inst_meta.get(inst, {})
            pdom = meta.get("power_domain_name")

            is_non_scan = False
            reason: str | None = None
            ns_class: str | None = None
            role = "lockup" if tracer._is_lockup_gate(ctx, gate) else "scan"

            # Skip Lockup cells cleanly from scannability error buckets
            if role == "lockup":
                el = ScanElement(
                    gate_id=seq_gid,
                    hier_instance=inst,
                    cell_name=cname,
                    is_non_scannable=False,
                    scan_role="lockup",
                    clock_domain=clk_dom,
                    clock_edge=clk_edge,
                    power_domain=pdom,
                )
                report.all_elements[seq_gid] = el
                report.scannable_elements.append(el)
                continue

            # 1. Explicit User Scan Exclusions (S5)
            if inst in exclusions or gate.name in exclusions or meta.get("exclude_scan"):
                is_non_scan = True
                reason = "user_specified"
                ns_class = non_scan_map.get(inst, "USER")
                report.s_findings.append(_s_finding("S5", f"Sequential cell '{inst}' excluded via add_scan_exclusions/attribute.", inst, seq_gid))

            # 2. Hard / dont_touch Instance or Parent Module (S7)
            elif meta.get("dont_touch") or meta.get("module_name") in dont_touch_mods:
                is_non_scan = True
                reason = "dont_touch"
                ns_class = "DONT_TOUCH"
                report.s_findings.append(_s_finding("S7", f"Sequential cell '{inst}' is inside a dont_touch module or instance.", inst, seq_gid))

            # 3. Transparent Latches (D5: TLA)
            elif gate.gate_type == GateType.DLAT:
                is_non_scan = True
                reason = "transparent_latch"
                ns_class = non_scan_map.get(inst, "TLA")
                role = "transparent_latch"
                report.d5_findings.append(
                    _d5_finding(f"Transparent latch '{inst}' classified as non-scan ({ns_class}).", inst, seq_gid, ns_class)
                )

            else:
                hazards = gate_hazards.get(seq_gid, set())

                # 4. Inferred from Clock / Async Reset DRCs (S3, S4, S6, S8)
                if hazards & _CLOCK_INFER_ERRS:
                    is_non_scan = True
                    reason = "inferred_from_drc"
                    ns_class = non_scan_map.get(inst, "DRC_EXCLUDED")
                    report.s_findings.append(
                        _s_finding(
                            "S3",
                            f"Sequential cell '{inst}' excluded due to uncontrollable clock ({', '.join(sorted(hazards & _CLOCK_INFER_ERRS))}).",
                            inst,
                            seq_gid,
                        )
                    )
                if hazards & _RESET_INFER_ERRS:
                    is_non_scan = True
                    reason = "inferred_from_drc"
                    ns_class = ns_class or non_scan_map.get(inst, "DRC_EXCLUDED")
                    report.s_findings.append(
                        _s_finding(
                            "S4",
                            f"Sequential cell '{inst}' excluded due to uncontrollable async set/reset ({', '.join(sorted(hazards & _RESET_INFER_ERRS))}).",
                            inst,
                            seq_gid,
                        )
                    )
                if "C13" in hazards or self._feeds_downstream_clock(
                    fm, seq_gid, cell_registry=lib_reg, shift_vals=shift_vals
                ):
                    is_non_scan = True
                    reason = reason or "functional_only_or_divider"
                    ns_class = ns_class or "FUNCTIONAL_LOCKED"
                    report.s_findings.append(
                        _s_finding("S6", f"Sequential cell '{inst}' drives a downstream clock divider or functional-only path.", inst, seq_gid)
                    )
                if chain_family_edge and chain_family_edge != "mixed" and clk_edge != chain_family_edge:
                    is_non_scan = True
                    reason = reason or "unsupported_clock_polarity"
                    report.s_findings.append(
                        _s_finding(
                            "S8",
                            f"Sequential cell '{inst}' edge '{clk_edge}' unsupported by chain family '{chain_family_edge}'.",
                            inst,
                            seq_gid,
                        )
                    )

                # 5. Library Scan-Equivalent Checks (S1, S2, S9, S10)
                if has_lib and gate.cell_name and cdef is not None:
                    is_mb = _is_multibit_cell(cdef)
                    if cdef.role == CellRole.DFF:
                        scan_eq = lib_reg.get_scan_equivalent(cdef.name)
                        if is_mb and (scan_eq is None or not _is_multibit_cell(scan_eq)):
                            is_non_scan = True
                            reason = reason or "missing_multibit_scan_model"
                            report.s_findings.append(
                                _s_finding("S9", f"Multi-bit flop '{inst}' ({cdef.name}) lacks matching multi-bit SDFF.", inst, seq_gid)
                            )
                        elif scan_eq is None:
                            is_non_scan = True
                            reason = reason or "missing_scan_model"
                            report.s_findings.append(
                                _s_finding("S1", f"Sequential cell '{inst}' ({cdef.name}) lacks scan-equivalent SDFF in loaded libraries.", inst, seq_gid)
                            )
                        else:
                            report.scan_cell_mapping[cdef.name] = scan_eq.name
                            diag = diag_by_dff.get(cdef.name)
                            if diag is not None and diag.rule_id == "S2":
                                report.s_findings.append(
                                    _s_finding(
                                        "S2",
                                        f"Cell '{inst}' ({cdef.name}) has multiple candidate scan equivalents ({', '.join(diag.candidates)}) without explicit mapping.",
                                        inst,
                                        seq_gid,
                                    )
                                )
                            if pdom and _lacks_power_domain_compatible_scan(ctx, pdom, scan_eq):
                                is_non_scan = True
                                reason = reason or "power_domain_scan_incompatible"
                                report.s_findings.append(
                                    _s_finding("S10", f"Cell '{inst}' in power domain '{pdom}' lacks compatible isolation/retention SDFF.", inst, seq_gid)
                                )

            # 6. Explicit or Constant Non-Scan Classification (D5: TIE0/1/X, INIT0/1/X)
            explicit_cls = non_scan_map.get(inst) or non_scan_map.get(gate.name)
            inferred_const_cls = _infer_tie_init_class(ctx, fm, seq_gid, is_non_scan)
            if explicit_cls and explicit_cls not in ("USER", "DONT_TOUCH", "TLA"):
                is_non_scan = True
                reason = reason or "user_specified"
                ns_class = explicit_cls
                report.d5_findings.append(
                    _d5_finding(f"Sequential cell '{inst}' designated non-scan ({explicit_cls}).", inst, seq_gid, explicit_cls)
                )
            elif inferred_const_cls is not None and not is_non_scan:
                is_non_scan = True
                reason = "constant_output" if inferred_const_cls.startswith("TIE") else "init_state"
                ns_class = inferred_const_cls
                report.d5_findings.append(
                    _d5_finding(f"Sequential cell '{inst}' inferred non-scan ({inferred_const_cls}).", inst, seq_gid, inferred_const_cls)
                )
            elif is_non_scan and ns_class is None:
                ns_class = inferred_const_cls or "NON_SCAN"

            if not is_non_scan and gate.cell_name and "SDFF" not in cname.upper() and cdef and cdef.is_scan:
                report.scan_cell_mapping[cdef.name] = cdef.name

            bit_w = _cell_bit_width(cdef) if cdef is not None else 1
            el = ScanElement(
                gate_id=seq_gid,
                hier_instance=inst,
                cell_name=cname,
                is_non_scannable=is_non_scan,
                is_non_scannable_reason=reason,
                non_scan_class=ns_class,
                scan_role="non_scan" if is_non_scan else "scan",
                clock_domain=clk_dom,
                clock_edge=clk_edge,
                power_domain=pdom,
                bit_width=bit_w,
            )
            report.all_elements[seq_gid] = el
            if is_non_scan:
                report.non_scannable_elements.append(el)
            else:
                report.scannable_elements.append(el)
            if cdef is not None and _is_multibit_cell(cdef):
                report.multibit_cells.append(el)

        return report

    # ------------------------------------------------------------------
    # Internal Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _collect_design_metadata(
        ctx: DrcContext,
    ) -> tuple[set[str], dict[str, str], dict[str, dict[str, Any]], set[str]]:
        exclusions: set[str] = set()
        non_scan_map: dict[str, str] = {}
        inst_meta: dict[str, dict[str, Any]] = {}
        dont_touch_mods: set[str] = set()
        if ctx.design is None:
            return exclusions, non_scan_map, inst_meta, dont_touch_mods

        raw_excl = ctx.design.attributes.get("scan_exclusions", [])
        if isinstance(raw_excl, (list, tuple, set)):
            exclusions.update(str(x) for x in raw_excl)
        elif isinstance(raw_excl, Mapping):
            exclusions.update(str(k) for k in raw_excl.keys())

        raw_ns = ctx.design.attributes.get("non_scan_cells", {})
        if isinstance(raw_ns, Mapping):
            for k, v in raw_ns.items():
                non_scan_map[str(k)] = str(v).upper()

        dt_cfg = ctx.design.attributes.get("dont_touch_instances", set())
        if isinstance(dt_cfg, (list, tuple, set)):
            for x in dt_cfg:
                inst_meta.setdefault(str(x), {})["dont_touch"] = True

        # Walk DesignIR modules recursively to pick up per-instance & per-module flags
        def _walk(mod_name: str, prefix: str) -> None:
            mod = ctx.design.modules.get(mod_name)
            if mod is None:
                return
            is_mod_dt = bool(mod.attributes.get("dont_touch"))
            if is_mod_dt:
                dont_touch_mods.add(mod_name)
            for iname, inst_obj in mod.instances.items():
                hpath = f"{prefix}/{iname}" if prefix else iname
                sub = ctx.design.modules.get(inst_obj.cell_or_module)
                if sub is not None:
                    _walk(inst_obj.cell_or_module, hpath)
                else:
                    attrs = dict(inst_obj.attributes)
                    attrs["module_name"] = mod_name
                    if is_mod_dt or attrs.get("dont_touch"):
                        attrs["dont_touch"] = True
                    inst_meta[hpath] = attrs
                    inst_meta.setdefault(iname, attrs)

        if ctx.design.top_module in ctx.design.modules:
            _walk(ctx.design.top_module, "")
        return exclusions, non_scan_map, inst_meta, dont_touch_mods

    @staticmethod
    def _chain_family_edge_policy(ctx: DrcContext) -> str | None:
        if ctx.design is None:
            return None
        opts = ctx.design.attributes.get("scan_insertion_options", {})
        if isinstance(opts, Mapping):
            return opts.get("clock_edge_policy")
        return None

    @staticmethod
    def _feeds_downstream_clock(
        fm: FlatModel,
        seq_gid: int,
        *,
        cell_registry: Any = None,
        shift_vals: Mapping[int, str] | None = None,
    ) -> bool:
        """Return True if output of ``seq_gid`` reaches another sequential gate's clock pin."""
        stack: list[tuple[int, int]] = [(fo, seq_gid) for fo in fm.gates[seq_gid].fanouts]
        seen: set[int] = {seq_gid}
        while stack and len(seen) < 64:
            gid, prev = stack.pop()
            if gid < 0 or gid >= len(fm.gates):
                continue
            g = fm.gates[gid]
            if shift_vals:
                if g.gate_type == GateType.MUX and len(g.fanins) >= 3:
                    sv = shift_vals.get(g.fanins[0], "X")
                    if sv == "1" and prev == g.fanins[1] and prev != g.fanins[2]:
                        continue
                    if sv == "0" and prev == g.fanins[2] and prev != g.fanins[1]:
                        continue
                elif g.gate_type in (GateType.AND, GateType.NAND) and any(
                    shift_vals.get(fi) == "0" and fi != prev for fi in g.fanins
                ):
                    continue
                elif g.gate_type in (GateType.OR, GateType.NOR) and any(
                    shift_vals.get(fi) == "1" and fi != prev for fi in g.fanins
                ):
                    continue
            if gid in seen:
                continue
            seen.add(gid)
            if g.gate_type in (GateType.DFF, GateType.DLAT):
                cdef = cell_registry.get_cell(g.cell_name) if (cell_registry and g.cell_name) else None
                _, clk_gid, _, _ = _extract_functional_seq_pins(fm, g, cdef)
                if clk_gid is not None and (clk_gid == seq_gid or clk_gid in seen):
                    return True
                continue
            if g.gate_type in (GateType.BUF, GateType.INV, GateType.AND, GateType.NAND, GateType.OR, GateType.NOR, GateType.MUX):
                for fo in g.fanouts:
                    stack.append((fo, gid))
        return False


def _cell_bit_width(cdef: CellDef) -> int:
    bw = int(cdef.attributes.get("bit_width") or 1)
    if bw > 1:
        return bw
    data_outs = [
        p
        for p in cdef.pins.values()
        if p.direction == PinDirection.OUTPUT
        and not p.name.upper().startswith("QN")
        and not p.is_scan_out
        and not p.attr_dict().get("inverted")
    ]
    if len(data_outs) >= 2:
        return len(data_outs)
    nu = cdef.name.upper()
    for tok, w in (("_2B", 2), ("_4B", 4), ("_8B", 8), ("MBFF2", 2), ("MSDFF2", 2), ("MBFF4", 4), ("MSDFF4", 4)):
        if tok in nu:
            return w
    return 1


def _is_multibit_cell(cdef: CellDef) -> bool:
    if int(cdef.attributes.get("bit_width") or 1) > 1 or cdef.attributes.get("multibit"):
        return True
    if _cell_bit_width(cdef) > 1:
        return True
    nu = cdef.name.upper()
    return any(tok in nu for tok in ("MBFF", "MSDFF", "MBIT", "_2B", "_4B", "_8B"))


def _lacks_power_domain_compatible_scan(ctx: DrcContext, pdom: str, scan_eq: CellDef) -> bool:
    if ctx.design is None:
        return False
    pdomains = ctx.design.attributes.get("power_domains", {})
    meta = pdomains.get(pdom) if isinstance(pdomains, Mapping) else None
    if isinstance(meta, Mapping) and meta.get("requires_retention_scan"):
        return not bool(scan_eq.attributes.get("is_retention") or "RET" in scan_eq.name.upper())
    return False


def _infer_tie_init_class(ctx: DrcContext, fm: FlatModel, seq_gid: int, already_non_scan: bool) -> str | None:
    if ctx.learning is not None and seq_gid in ctx.learning.constant_gates:
        cval = ctx.learning.constant_gates[seq_gid]
        if cval == "0":
            return "TIE0"
        if cval == "1":
            return "TIE1"
        return "TIEX"
    gate = fm.gates[seq_gid]
    # Check if sequential output directly held constant by cell constraint
    inst = gate.hier_instance or gate.name
    if inst in ctx.cell_constraints:
        cv = str(ctx.cell_constraints[inst]).upper().removeprefix("CT")
        return {"0": "TIE0", "1": "TIE1"}.get(cv, "TIEX")
    # If D tied constant TIE0/TIE1/TIEX on non-scan element -> INIT0/1/X
    if already_non_scan and gate.fanins and len(gate.fanins) >= 2:
        d_root, _ = _trace_through_buffers(fm, gate.fanins[1])
        dg = fm.gates[d_root]
        if dg.gate_type == GateType.TIE0:
            return "INIT0"
        if dg.gate_type == GateType.TIE1:
            return "INIT1"
    return None


def _s_finding(rule_id: str, message: str, inst: str, gate_id: int) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id=rule_id,
        message=message,
        hier_instance=inst,
        hier_pin=inst,
        gate_id=gate_id,
        cone_gate_ids=(gate_id,),
        callout_fields={"instance": inst},
    )


def _d5_finding(message: str, inst: str, gate_id: int, detail: str) -> DrcFindingSpec:
    return DrcFindingSpec(
        rule_id="D5",
        message=message,
        hier_instance=inst,
        hier_pin=f"{inst}/Q",
        gate_id=gate_id,
        cone_gate_ids=(gate_id,),
        callout_fields={"instance": inst, "detail": detail},
    )


# =============================================================================
# Public API & DRC Evaluators
# =============================================================================


def classify_scan_elements(ctx: DrcContext) -> ScannabilityReport:
    """Classify all sequential cells in ``ctx.flat_model`` and return :class:`ScannabilityReport`."""
    return ScanElementClassifier().classify(ctx)


def evaluate_s_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate scannability rules ``S1``–``S10`` and return findings for ``DrcEngine``."""
    return ScanElementClassifier().classify(ctx).s_findings
