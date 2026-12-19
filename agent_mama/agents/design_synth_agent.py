"""Layer-4 Design & Synthesis Agent (Phase 81, M103).

Audits loaded RTL or gate-level Verilog designs, auto-runs native RTL
synthesis when needed, and discovers clocks, async set/resets, ICGs,
bidirectional ports, and RAM/blackbox boundaries with zero design-specific
hardcoding.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.models import (
    CellRole,
    DesignAbstraction,
    DesignIR,
    PinDirection,
)


_SEQ_CLOCK_PIN_NAMES = frozenset({"CK", "CLK", "CP", "C", "GCLK", "ECK"})
_SEQ_RESET_PIN_NAMES = frozenset({"RN", "RST", "RSTN", "RST_N", "CLR", "CLRN", "CD", "RESET", "ARST"})
_SEQ_SET_PIN_NAMES = frozenset({"SN", "SET", "SETN", "PRE", "PREN", "PRESET", "SD", "ASET"})
_BUF_INV_ROLES = frozenset({CellRole.BUF, CellRole.INV, CellRole.MUX, CellRole.ICG, CellRole.AND, CellRole.OR})


@dataclass(slots=True)
class ClockCandidate:
    """Discovered clock root port with inferred off-state and sink flops."""

    port: str
    off_state: str = "0"
    period_ns: float = 100.0
    sink_instances: list[str] = field(default_factory=list)
    gated_by_icg: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ResetCandidate:
    """Discovered async reset/set port with inferred inactive off-state."""

    port: str
    off_state: str = "1"
    kind: str = "reset"  # "reset" | "set"
    sink_instances: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DesignAuditReport:
    """Structured design & synthesis topology summary produced by ``DesignSynthAgent``."""

    top_module: str
    initial_abstraction: str
    synthesized_rtl: bool
    sequential_count: int
    scan_flop_count: int
    combinational_count: int
    clocks: list[ClockCandidate] = field(default_factory=list)
    async_resets: list[ResetCandidate] = field(default_factory=list)
    icg_instances: list[str] = field(default_factory=list)
    bidi_ports: list[str] = field(default_factory=list)
    tristate_instances: list[str] = field(default_factory=list)
    ram_instances: list[str] = field(default_factory=list)
    blackbox_modules: list[str] = field(default_factory=list)
    input_ports: list[str] = field(default_factory=list)
    output_ports: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "top_module": self.top_module,
            "initial_abstraction": self.initial_abstraction,
            "synthesized_rtl": self.synthesized_rtl,
            "sequential_count": self.sequential_count,
            "scan_flop_count": self.scan_flop_count,
            "combinational_count": self.combinational_count,
            "clocks": [c.to_dict() for c in self.clocks],
            "async_resets": [r.to_dict() for r in self.async_resets],
            "icg_instances": list(self.icg_instances),
            "bidi_ports": list(self.bidi_ports),
            "tristate_instances": list(self.tristate_instances),
            "ram_instances": list(self.ram_instances),
            "blackbox_modules": list(self.blackbox_modules),
            "input_ports": list(self.input_ports),
            "output_ports": list(self.output_ports),
            "notes": list(self.notes),
        }


def _select_top_module_from_elaborator(runtime: Any) -> str:
    elab = getattr(getattr(runtime, "dispatcher", None), "elaborator", None)
    libs = getattr(elab, "_libraries", None)
    if not isinstance(libs, Mapping):
        return ""
    work = libs.get("work") or {}
    if not work:
        for lib_map in libs.values():
            if isinstance(lib_map, Mapping) and lib_map:
                work = lib_map
                break
    if not work:
        return ""
    instantiated: set[str] = set()
    for mod_ast in work.values():
        for item in getattr(mod_ast, "items", ()) or getattr(mod_ast, "instances", ()):
            ref = getattr(item, "module_name", None) or getattr(item, "cell_or_module", None)
            if ref:
                instantiated.add(str(ref))
    roots = [name for name in work if name not in instantiated]
    return roots[-1] if roots else list(work.keys())[-1]


def _select_top_module_name(design: DesignIR | None) -> str:
    if design is None or not design.modules:
        return ""
    if design.top_module and design.top_module in design.modules:
        return design.top_module
    referenced: set[str] = set()
    for mod in design.modules.values():
        for inst in mod.instances.values():
            if not inst.is_leaf_cell:
                referenced.add(inst.cell_or_module)
    roots = [name for name in design.modules if name not in referenced]
    return roots[0] if roots else next(iter(design.modules))


def _infer_reset_off_state(port_name: str, pin_name: str) -> str:
    pn = pin_name.upper()
    pt = port_name.lower()
    if pn in ("RN", "SN", "CLRN", "PREN", "RSTN", "SETN", "CD", "SD") or pn.endswith("_N") or pt.endswith(("_n", "_b", "_bar", "rstn")):
        return "1"
    return "0"


def _trace_port_fanout_to_seq_pins(
    design: DesignIR,
    cell_registry: Any,
    start_port: str,
    *,
    max_hops: int = 8,
) -> tuple[list[tuple[str, str, str]], bool]:
    """BFS from a top-module input port through netlist instances toward sequential pins.

    Returns ``(hits, passed_icg)`` where each hit is ``(hier_inst, pin_name, kind)``
    with kind in ``{"clock", "reset", "set"}``.
    """
    top = design.get_top_module()
    # Map net_name -> list[(inst_name, pin_name, inst)] inside top_module
    net_sinks: dict[str, list[tuple[str, str, Any]]] = {}
    for inst in top.instances.values():
        for pin_n, refs in inst.connections.items():
            for ref in refs:
                if not ref.is_constant and ref.net_name:
                    net_sinks.setdefault(ref.net_name, []).append((inst.name, pin_n, inst))

    hits: list[tuple[str, str, str]] = []
    passed_icg = False
    visited_nets: set[str] = {start_port}
    q: deque[tuple[str, int]] = deque([(start_port, 0)])

    while q:
        net_n, hops = q.popleft()
        if hops > max_hops:
            continue
        for inst_n, pin_n, inst in net_sinks.get(net_n, ()):
            cdef = cell_registry.get_cell(inst.cell_or_module) if cell_registry is not None else None
            pdef = cdef.pins.get(pin_n) if cdef is not None else None
            pin_up = pin_n.upper()

            is_seq_cell = bool(cdef.is_sequential) if cdef is not None else (
                any(k in inst.cell_or_module.upper() for k in ("DFF", "SDFF", "DLAT", "RAM"))
            )
            is_icg = (cdef is not None and cdef.role == CellRole.ICG) or "ICG" in inst.cell_or_module.upper()
            if is_icg:
                passed_icg = True

            is_clk_pin = (pdef is not None and pdef.is_clock) or (is_seq_cell and pin_up in _SEQ_CLOCK_PIN_NAMES) or (is_icg and pin_up in _SEQ_CLOCK_PIN_NAMES)
            is_rst_pin = (pdef is not None and pdef.is_async_reset) or (is_seq_cell and pin_up in _SEQ_RESET_PIN_NAMES)
            is_set_pin = (pdef is not None and pdef.is_async_set) or (is_seq_cell and pin_up in _SEQ_SET_PIN_NAMES)

            if is_clk_pin:
                hits.append((inst_n, pin_n, "clock"))
            if is_rst_pin:
                hits.append((inst_n, pin_n, "reset"))
            if is_set_pin:
                hits.append((inst_n, pin_n, "set"))

            # Propagate through clock-tree combinational/ICG elements to downstream flops
            propagate = not is_seq_cell and (
                cdef is None or cdef.role in _BUF_INV_ROLES or is_icg
            )
            if propagate:
                for out_pin_n, out_refs in inst.connections.items():
                    out_pdef = cdef.pins.get(out_pin_n) if cdef is not None else None
                    is_out = (out_pdef is not None and out_pdef.direction == PinDirection.OUTPUT) or (
                        out_pin_n.upper() in ("Y", "Z", "ZN", "GCLK", "ECK", "Q", "OUT")
                    )
                    if not is_out:
                        continue
                    for oref in out_refs:
                        if not oref.is_constant and oref.net_name and oref.net_name not in visited_nets:
                            visited_nets.add(oref.net_name)
                            q.append((oref.net_name, hops + 1))

    return hits, passed_icg


class DesignSynthAgent:
    """Autonomous Design Elaboration, RTL Synthesis & Topology Discovery Agent."""

    name: str = "DesignSynthAgent"

    def load_inputs(
        self,
        runtime: Any,
        *,
        verilog_files: Sequence[str | Path] = (),
        cell_libraries: Sequence[str | Path] = (),
        top_module: str | None = None,
        tsdb_dir: str | Path | None = None,
    ) -> None:
        """Load libraries and RTL/gate Verilog into ``runtime`` safely."""
        if tsdb_dir:
            runtime.eval(f"set_tsdb_output_directory {{{Path(tsdb_dir)}}}")
        runtime.eval("set_context dft -scan -force")

        for lib in cell_libraries:
            p = Path(lib)
            ext = p.suffix.lower()
            if ext == ".lib":
                runtime.eval(f"read_liberty {{{p}}}")
            else:
                runtime.eval(f"read_cell_library {{{p}}}")

        for vf in verilog_files:
            p = Path(vf)
            fmt = " -format sv" if p.suffix.lower() == ".sv" else ""
            runtime.eval(f"read_verilog{fmt} {{{p}}}")

        if top_module:
            runtime.eval(f"set_current_design {top_module}")
        else:
            inferred = _select_top_module_name(runtime.session.design) or _select_top_module_from_elaborator(runtime)
            if inferred:
                runtime.eval(f"set_current_design {inferred}")

    def audit_design(self, runtime: Any, *, auto_synthesize_rtl: bool = True, synth_output_dir: str | Path | None = None) -> DesignAuditReport:
        """Inspect loaded design, synthesize RTL if needed, and build ``DesignAuditReport``."""
        design: DesignIR | None = runtime.session.design
        if design is None or not design.modules:
            raise RuntimeError("DesignSynthAgent: no design loaded in runtime session.")

        top_name = _select_top_module_name(design)
        top_m = design.modules[top_name]
        init_abs = top_m.abstraction.value if hasattr(top_m.abstraction, "value") else str(top_m.abstraction)
        synthesized = False
        notes: list[str] = []

        needs_synth = (
            top_m.abstraction in (DesignAbstraction.RTL, DesignAbstraction.MIXED)
            or bool(top_m.rtl_summary)
            or any(
                m.abstraction in (DesignAbstraction.RTL, DesignAbstraction.MIXED)
                for m in design.modules.values()
            )
        )
        if auto_synthesize_rtl and needs_synth:
            out_opt = f" -output_directory {{{Path(synth_output_dir)}}}" if synth_output_dir else ""
            res_txt = runtime.eval(f"run_synthesis{out_opt}")
            synthesized = True
            notes.append(f"RTL detected ({init_abs}); native run_synthesis completed: {res_txt.strip()}")
            design = runtime.session.design
            top_name = _select_top_module_name(design)
            top_m = design.modules[top_name]

        cell_reg = getattr(runtime, "cell_registry", None)
        seq_cnt = 0
        scan_cnt = 0
        comb_cnt = 0
        icg_insts: list[str] = []
        tri_insts: list[str] = []
        ram_insts: list[str] = []
        bb_mods: set[str] = {m.name for m in design.modules.values() if m.is_blackbox}

        for hp, inst, sub_m in design.iter_hierarchy():
            if not inst.is_leaf_cell:
                continue
            cdef = cell_reg.get_cell(inst.cell_or_module) if cell_reg is not None else None
            cu = inst.cell_or_module.upper()
            if cdef is not None:
                if cdef.role == CellRole.ICG:
                    icg_insts.append(hp)
                elif cdef.role == CellRole.TRISTATE:
                    tri_insts.append(hp)
                elif cdef.role == CellRole.RAM:
                    ram_insts.append(hp)
                if cdef.is_sequential:
                    seq_cnt += 1
                    if cdef.is_scan:
                        scan_cnt += 1
                else:
                    comb_cnt += 1
            else:
                if "ICG" in cu:
                    icg_insts.append(hp)
                elif "TSD" in cu or "TRI" in cu:
                    tri_insts.append(hp)
                elif "RAM" in cu:
                    ram_insts.append(hp)
                if any(k in cu for k in ("SDFF", "DFF", "DLAT")):
                    seq_cnt += 1
                    if "SDFF" in cu:
                        scan_cnt += 1
                else:
                    comb_cnt += 1

        in_ports: list[str] = []
        out_ports: list[str] = []
        bidi_ports: list[str] = []
        for p in top_m.ports.values():
            if p.direction == PinDirection.INPUT:
                in_ports.append(p.name)
            elif p.direction == PinDirection.OUTPUT:
                out_ports.append(p.name)
            elif p.direction == PinDirection.INOUT:
                bidi_ports.append(p.name)

        clocks: list[ClockCandidate] = []
        resets: list[ResetCandidate] = []
        seen_clks: set[str] = set()
        seen_rsts: set[str] = set()

        for pname in in_ports:
            hits, passed_icg = _trace_port_fanout_to_seq_pins(design, cell_reg, pname)
            clk_sinks = sorted({h[0] for h in hits if h[2] == "clock"})
            rst_hits = [(h[0], h[1], h[2]) for h in hits if h[2] in ("reset", "set")]
            if clk_sinks or (
                not hits and any(tok in pname.lower() for tok in ("clk", "clock", "tck"))
            ):
                if pname not in seen_clks:
                    seen_clks.add(pname)
                    clocks.append(
                        ClockCandidate(
                            port=pname,
                            off_state="0",
                            period_ns=100.0,
                            sink_instances=clk_sinks,
                            gated_by_icg=passed_icg,
                        )
                    )
            if rst_hits:
                kind = rst_hits[0][2]
                off_s = _infer_reset_off_state(pname, rst_hits[0][1])
                if pname not in seen_rsts:
                    seen_rsts.add(pname)
                    resets.append(
                        ResetCandidate(
                            port=pname,
                            off_state=off_s,
                            kind=kind,
                            sink_instances=sorted({x[0] for x in rst_hits}),
                        )
                    )

        notes.append(
            f"Audited '{top_name}': seq={seq_cnt}, comb={comb_cnt}, "
            f"clocks={[c.port for c in clocks]}, resets={[r.port for r in resets]}, "
            f"icgs={len(icg_insts)}, bidis={bidi_ports}."
        )
        return DesignAuditReport(
            top_module=top_name,
            initial_abstraction=init_abs,
            synthesized_rtl=synthesized,
            sequential_count=seq_cnt,
            scan_flop_count=scan_cnt,
            combinational_count=comb_cnt,
            clocks=clocks,
            async_resets=resets,
            icg_instances=icg_insts,
            bidi_ports=bidi_ports,
            tristate_instances=tri_insts,
            ram_instances=ram_insts,
            blackbox_modules=sorted(bb_mods),
            input_ports=in_ports,
            output_ports=out_ports,
            notes=notes,
        )
