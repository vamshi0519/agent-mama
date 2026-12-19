"""IEEE 1497 Standard Delay Format (.sdf) Parser & Timing Back-Annotator (Phase 68, M086).

Parses IEEE 1497 ``.sdf`` files (``DELAYFILE``, ``TIMESCALE``, ``CELL``,
``INSTANCE``, ``IOPATH``, ``INTERCONNECT``, ``TIMINGCHECK`` ``SETUP``/``HOLD``/
``RECOVERY``/``REMOVAL``/``WIDTH``, ``min:typ:max`` triplets) and back-annotates
rise/fall gate delays, per-input-pin interconnect skews, and sequential timing
constraints directly onto ``EventSimulationKernel``.

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
``agent_mama.sim.event_kernel``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from agent_mama.core.models import GateType
from agent_mama.errors import SimulationError
from agent_mama.sim.event_kernel import (
    EventSimulationKernel,
    SimNode,
    TimingCheckSpec,
    TimingViolationRecord,
)

VALID_SDF_CORNERS: frozenset[str] = frozenset({"min", "typ", "max"})

_TIMESCALE_UNITS_PS: dict[str, float] = {
    "s": 1e12,
    "ms": 1e9,
    "us": 1e6,
    "ns": 1000.0,
    "ps": 1.0,
    "fs": 0.001,
}

_TS_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(fs|ps|ns|us|ms|s)\s*$", re.IGNORECASE)


def _strip_sdf_comments(text: str) -> str:
    # Remove /* ... */ block comments and // ... line comments while preserving quotes
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            i += 1
        elif not in_str and ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise SimulationError("Unterminated /* comment in SDF file.", code="SIM-020")
            i = end + 2
        elif not in_str and ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            if nl < 0:
                break
            out.append("\n")
            i = nl + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _tokenize_sdf(text: str, filename: str) -> list[str]:
    clean = _strip_sdf_comments(text)
    tokens: list[str] = []
    i = 0
    n = len(clean)
    while i < n:
        ch = clean[i]
        if ch.isspace():
            i += 1
        elif ch in ("(", ")"):
            tokens.append(ch)
            i += 1
        elif ch == '"':
            j = i + 1
            while j < n and clean[j] != '"':
                if clean[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            if j >= n:
                raise SimulationError(f"Unterminated string literal in '{filename}'.", code="SIM-020")
            tokens.append(clean[i : j + 1])
            i = j + 1
        else:
            j = i
            while j < n and not clean[j].isspace() and clean[j] not in ("(", ")"):
                j += 1
            tokens.append(clean[i:j])
            i = j
    return tokens


def _parse_sexprs(tokens: Sequence[str], filename: str) -> list[Any]:
    stack: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            lst: list[Any] = []
            stack[-1].append(lst)
            stack.append(lst)
        elif tok == ")":
            if len(stack) == 1:
                raise SimulationError(f"Unexpected ')' in SDF '{filename}'.", code="SIM-020")
            stack.pop()
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise SimulationError(f"Unclosed '(' in SDF '{filename}'.", code="SIM-020")
    return stack[0]


def _unquote(tok: Any) -> str:
    s = str(tok).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def parse_timescale_ps(expr: Any) -> float:
    """Convert SDF TIMESCALE atom (e.g. ``1ns``, ``100 ps``, ``10ps``) into ps multiplier."""
    if isinstance(expr, list):
        raw = " ".join(_unquote(x) for x in expr)
    else:
        raw = _unquote(expr)
    m = _TS_RE.match(raw)
    if not m:
        raise SimulationError(f"Invalid SDF TIMESCALE value '{raw}'.", code="SIM-020")
    mag = float(m.group(1))
    unit = m.group(2).lower()
    return mag * _TIMESCALE_UNITS_PS[unit]


@dataclass(frozen=True, slots=True)
class SdfTriplet:
    """IEEE 1497 ``min:typ:max`` delay triplet stored in raw SDF timescale units."""

    min_val: float | None = None
    typ_val: float | None = None
    max_val: float | None = None

    @classmethod
    def from_sexpr(cls, expr: Any) -> SdfTriplet:
        if not isinstance(expr, list) or not expr:
            return cls(0.0, 0.0, 0.0)
        raw = "".join(_unquote(x) for x in expr).strip()
        if not raw:
            return cls(0.0, 0.0, 0.0)
        if ":" in raw:
            parts = raw.split(":")
            if len(parts) != 3:
                raise SimulationError(f"Malformed SDF delay triplet '{raw}'.", code="SIM-020")
            vals = [float(p) if p.strip() != "" else None for p in parts]
            return cls(vals[0], vals[1], vals[2])
        v = float(raw)
        return cls(v, v, v)

    def select(self, corner: str = "typ") -> float:
        c = corner.strip().lower()
        if c not in VALID_SDF_CORNERS:
            raise SimulationError(
                f"Invalid SDF corner '{corner}'; expected one of {sorted(VALID_SDF_CORNERS)}.",
                code="SIM-020",
            )
        if c == "min":
            order = (self.min_val, self.typ_val, self.max_val)
        elif c == "max":
            order = (self.max_val, self.typ_val, self.min_val)
        else:
            order = (self.typ_val, self.max_val, self.min_val)
        for v in order:
            if v is not None:
                return v
        return 0.0

    def to_ps(self, *, corner: str = "typ", timescale_ps: float = 1.0) -> int:
        return max(0, int(round(self.select(corner) * timescale_ps)))


def _parse_port_edge(expr: Any) -> tuple[str, str]:
    """Parse ``pin`` or ``(posedge pin)`` / ``(negedge pin)`` into ``(pin_name, edge)``."""
    if isinstance(expr, list) and len(expr) >= 2:
        edge = _unquote(expr[0]).lower()
        pin = _unquote(expr[1])
        return pin, edge
    return _unquote(expr), "any"


@dataclass(frozen=True, slots=True)
class SdfIoPathDelay:
    """``(IOPATH input_port output_port rise [fall])`` specification."""

    input_port: str
    output_port: str
    rise: SdfTriplet
    fall: SdfTriplet | None = None
    is_incremental: bool = False


@dataclass(frozen=True, slots=True)
class SdfInterconnectDelay:
    """``(INTERCONNECT src_pin dst_pin rise [fall])`` specification."""

    source_pin: str
    dest_pin: str
    rise: SdfTriplet
    fall: SdfTriplet | None = None
    is_incremental: bool = False


@dataclass(frozen=True, slots=True)
class SdfTimingCheck:
    """``SETUP`` / ``HOLD`` / ``RECOVERY`` / ``REMOVAL`` / ``WIDTH`` constraint."""

    kind: str
    data_pin: str
    clock_pin: str
    clock_edge: str
    limit: SdfTriplet


@dataclass(frozen=True, slots=True)
class SdfCell:
    """Parsed SDF ``(CELL ...)`` annotation record."""

    celltype: str
    instance: str
    iopaths: tuple[SdfIoPathDelay, ...] = ()
    interconnects: tuple[SdfInterconnectDelay, ...] = ()
    timing_checks: tuple[SdfTimingCheck, ...] = ()


@dataclass(frozen=True, slots=True)
class SdfFile:
    """Top-level parsed IEEE 1497 SDF AST."""

    filename: str
    sdfversion: str = "3.0"
    design: str = ""
    vendor: str = ""
    program: str = ""
    timescale_ps: float = 1000.0  # default 1ns if omitted (IEEE 1497 standard)
    cells: tuple[SdfCell, ...] = ()

    @property
    def iopath_count(self) -> int:
        return sum(len(c.iopaths) for c in self.cells)

    @property
    def interconnect_count(self) -> int:
        return sum(len(c.interconnects) for c in self.cells)

    @property
    def timingcheck_count(self) -> int:
        return sum(len(c.timing_checks) for c in self.cells)

    def format_summary(self) -> str:
        return (
            f"// Note: SDF '{self.design or self.filename}' (version={self.sdfversion}, "
            f"timescale_ps={self.timescale_ps:g}, cells={len(self.cells)}, "
            f"iopaths={self.iopath_count}, interconnects={self.interconnect_count}, "
            f"timingchecks={self.timingcheck_count})."
        )


def _parse_delay_block(
    items: Sequence[Any],
    *,
    is_incremental: bool,
    iopaths: list[SdfIoPathDelay],
    interconnects: list[SdfInterconnectDelay],
) -> None:
    for entry in items:
        if not isinstance(entry, list) or not entry:
            continue
        kw = _unquote(entry[0]).upper()
        if kw in ("ABSOLUTE", "INCREMENT"):
            _parse_delay_block(
                entry[1:],
                is_incremental=(kw == "INCREMENT"),
                iopaths=iopaths,
                interconnects=interconnects,
            )
        elif kw == "IOPATH" and len(entry) >= 4:
            in_p, _ = _parse_port_edge(entry[1])
            out_p, _ = _parse_port_edge(entry[2])
            rise = SdfTriplet.from_sexpr(entry[3])
            fall = SdfTriplet.from_sexpr(entry[4]) if len(entry) >= 5 else None
            iopaths.append(
                SdfIoPathDelay(
                    input_port=in_p,
                    output_port=out_p,
                    rise=rise,
                    fall=fall,
                    is_incremental=is_incremental,
                )
            )
        elif kw == "INTERCONNECT" and len(entry) >= 4:
            src_p = _unquote(entry[1])
            dst_p = _unquote(entry[2])
            rise = SdfTriplet.from_sexpr(entry[3])
            fall = SdfTriplet.from_sexpr(entry[4]) if len(entry) >= 5 else None
            interconnects.append(
                SdfInterconnectDelay(
                    source_pin=src_p,
                    dest_pin=dst_p,
                    rise=rise,
                    fall=fall,
                    is_incremental=is_incremental,
                )
            )


def _parse_timingcheck_block(items: Sequence[Any], checks: list[SdfTimingCheck]) -> None:
    for entry in items:
        if not isinstance(entry, list) or not entry:
            continue
        kw = _unquote(entry[0]).upper()
        if kw in ("SETUP", "HOLD", "RECOVERY", "REMOVAL") and len(entry) >= 4:
            data_pin, _ = _parse_port_edge(entry[1])
            clk_pin, clk_edge = _parse_port_edge(entry[2])
            lim = SdfTriplet.from_sexpr(entry[3])
            checks.append(
                SdfTimingCheck(
                    kind=kw,
                    data_pin=data_pin,
                    clock_pin=clk_pin,
                    clock_edge=clk_edge,
                    limit=lim,
                )
            )
        elif kw == "WIDTH" and len(entry) >= 3:
            clk_pin, clk_edge = _parse_port_edge(entry[1])
            lim = SdfTriplet.from_sexpr(entry[2])
            checks.append(
                SdfTimingCheck(
                    kind="WIDTH",
                    data_pin=clk_pin,
                    clock_pin=clk_pin,
                    clock_edge=clk_edge,
                    limit=lim,
                )
            )


def parse_sdf_text(text: str, *, filename: str = "<sdf>") -> SdfFile:
    """Parse IEEE 1497 SDF source text into a structured ``SdfFile``."""
    tokens = _tokenize_sdf(text, filename)
    roots = _parse_sexprs(tokens, filename)
    if not roots or not isinstance(roots[0], list) or not roots[0]:
        raise SimulationError(f"Expected top-level (DELAYFILE ...) in SDF '{filename}'.", code="SIM-020")
    delayfile = roots[0]
    if _unquote(delayfile[0]).upper() != "DELAYFILE":
        raise SimulationError(
            f"Expected DELAYFILE root in SDF '{filename}', got '{_unquote(delayfile[0])}'.",
            code="SIM-020",
        )

    sdfver = "3.0"
    design = ""
    vendor = ""
    program = ""
    timescale_ps = 1000.0
    cells: list[SdfCell] = []

    for node in delayfile[1:]:
        if not isinstance(node, list) or not node:
            continue
        kw = _unquote(node[0]).upper()
        if kw == "SDFVERSION" and len(node) >= 2:
            sdfver = _unquote(node[1])
        elif kw == "DESIGN" and len(node) >= 2:
            design = _unquote(node[1])
        elif kw == "VENDOR" and len(node) >= 2:
            vendor = _unquote(node[1])
        elif kw == "PROGRAM" and len(node) >= 2:
            program = _unquote(node[1])
        elif kw == "TIMESCALE" and len(node) >= 2:
            timescale_ps = parse_timescale_ps(node[1:] if len(node) > 2 else node[1])
        elif kw == "CELL":
            celltype = ""
            instance = "*"
            iopaths: list[SdfIoPathDelay] = []
            interconnects: list[SdfInterconnectDelay] = []
            tchecks: list[SdfTimingCheck] = []
            for sub in node[1:]:
                if not isinstance(sub, list) or not sub:
                    continue
                skw = _unquote(sub[0]).upper()
                if skw == "CELLTYPE" and len(sub) >= 2:
                    celltype = _unquote(sub[1])
                elif skw == "INSTANCE":
                    instance = _unquote(sub[1]) if len(sub) >= 2 else "*"
                elif skw == "DELAY":
                    _parse_delay_block(
                        sub[1:],
                        is_incremental=False,
                        iopaths=iopaths,
                        interconnects=interconnects,
                    )
                elif skw == "TIMINGCHECK":
                    _parse_timingcheck_block(sub[1:], tchecks)
            cells.append(
                SdfCell(
                    celltype=celltype,
                    instance=instance.replace(".", "/"),
                    iopaths=tuple(iopaths),
                    interconnects=tuple(interconnects),
                    timing_checks=tuple(tchecks),
                )
            )

    return SdfFile(
        filename=filename,
        sdfversion=sdfver,
        design=design,
        vendor=vendor,
        program=program,
        timescale_ps=timescale_ps,
        cells=tuple(cells),
    )


def read_sdf_file(path: str | Path) -> SdfFile:
    """Read and parse an IEEE 1497 ``.sdf`` file from disk."""
    p = Path(path)
    if not p.is_file():
        raise SimulationError(f"SDF file not found: '{p}'.", code="SIM-404")
    return parse_sdf_text(p.read_text(encoding="utf-8"), filename=str(p))


@dataclass(frozen=True, slots=True)
class SdfAnnotationReport:
    """Summary of SDF delays and timing checks annotated onto ``EventSimulationKernel``."""

    corner: str
    iopaths_applied: int
    interconnects_applied: int
    timingchecks_applied: int
    timing_checks_enabled: bool

    def format_summary(self) -> str:
        return (
            f"// Note: apply_sdf (corner={self.corner}, checks={'on' if self.timing_checks_enabled else 'off'}): "
            f"iopaths={self.iopaths_applied}, interconnects={self.interconnects_applied}, "
            f"timingchecks={self.timingchecks_applied}."
        )


def _norm_inst_path(path: str) -> str:
    return path.strip().lstrip("/").replace(".", "/")


def _nodes_for_instance(kernel: EventSimulationKernel, inst_path: str) -> list[SimNode]:
    norm = _norm_inst_path(inst_path)
    if not norm or norm == "*":
        return list(kernel.circuit.nodes)
    exact = [nd for nd in kernel.circuit.nodes if _norm_inst_path(nd.hier_instance) == norm]
    if exact:
        return exact
    return [
        nd
        for nd in kernel.circuit.nodes
        if _norm_inst_path(nd.hier_instance).endswith("/" + norm)
    ]


def _resolve_cell_pin_watch(
    nodes: Sequence[SimNode],
    pin_name: str,
) -> tuple[SimNode | None, int, tuple[int, int, str] | None]:
    """Locate ``(watch_node, pin_idx, guard_pin)`` for a cell pin such as ``D``, ``SI``, ``CK``."""
    pname = pin_name.strip().upper()
    mux_nodes = [nd for nd in nodes if nd.gate_type == GateType.MUX]
    dff_nodes = [nd for nd in nodes if nd.gate_type in (GateType.DFF, GateType.DLAT)]

    if mux_nodes and dff_nodes:
        mx = mux_nodes[-1]
        # cell_lowering GEN_SDFF uses MUX(SE=0, D=1, SI=2)
        if pname in ("SE", "SCAN_EN"):
            return mx, 0, None
        if pname in ("D", "DATA"):
            return mx, 1, (mx.node_id, 0, "0")
        if pname in ("SI", "SIN", "SCAN_IN"):
            return mx, 2, (mx.node_id, 0, "1")

    if dff_nodes:
        ff = dff_nodes[-1]
        if pname in ("D", "DATA", "SI", "SIN"):
            return ff, 0, None
        if pname in ("CK", "CLK", "CP", "G", "GN", "CKN"):
            return ff, 1, None
        if pname in ("SN", "S", "SET"):
            return ff, 2, None
        if pname in ("RN", "R", "CLR", "RST", "RESET"):
            return ff, 3, None

    for nd in nodes:
        if nd.input_net_ids:
            idx = 0
            if pname in ("B", "IN1", "D0"):
                idx = 1 if len(nd.input_net_ids) > 1 else 0
            elif pname in ("C", "IN2", "D1"):
                idx = 2 if len(nd.input_net_ids) > 2 else 0
            return nd, idx, None
    return None, -1, None


def apply_sdf(
    kernel: EventSimulationKernel,
    sdf_file: SdfFile,
    *,
    corner: str = "typ",
    enable_timing_checks: bool = True,
) -> SdfAnnotationReport:
    """Back-annotate parsed ``sdf_file`` delays & checks onto ``kernel``."""
    c_norm = corner.strip().lower()
    if c_norm not in VALID_SDF_CORNERS:
        raise SimulationError(
            f"Invalid SDF corner '{corner}'; expected one of {sorted(VALID_SDF_CORNERS)}.",
            code="SIM-020",
        )

    kernel.enable_timing_checks = enable_timing_checks
    ts_ps = sdf_file.timescale_ps
    io_applied = 0
    ic_applied = 0
    tc_applied = 0

    for cell in sdf_file.cells:
        inst_nodes = _nodes_for_instance(kernel, cell.instance)

        # 1) Annotate IOPATH rise/fall propagation delays onto output-driving nodes
        if cell.iopaths and inst_nodes:
            # Prefer last node / sequential node in cell subgraph for output path
            seq_nodes_io = [nd for nd in inst_nodes if nd.gate_type in (GateType.DFF, GateType.DLAT)]
            out_nodes = seq_nodes_io or ([inst_nodes[-1]] if inst_nodes else [])
            if seq_nodes_io:
                for sub_nd in inst_nodes:
                    if sub_nd not in seq_nodes_io and sub_nd.gate_type == GateType.MUX:
                        sub_nd.prop_delay_ps = 0
                        sub_nd.rise_delay_ps = 0
                        sub_nd.fall_delay_ps = 0
            for io in cell.iopaths:
                r_ps = io.rise.to_ps(corner=c_norm, timescale_ps=ts_ps)
                f_ps = (io.fall.to_ps(corner=c_norm, timescale_ps=ts_ps) if io.fall is not None else r_ps)
                avg_ps = (r_ps + f_ps) // 2
                for target_nd in out_nodes:
                    if io.is_incremental:
                        base_r = target_nd.rise_delay_ps if target_nd.rise_delay_ps is not None else target_nd.prop_delay_ps
                        base_f = target_nd.fall_delay_ps if target_nd.fall_delay_ps is not None else target_nd.prop_delay_ps
                        target_nd.rise_delay_ps = base_r + r_ps
                        target_nd.fall_delay_ps = base_f + f_ps
                        target_nd.prop_delay_ps = (target_nd.rise_delay_ps + target_nd.fall_delay_ps) // 2
                    else:
                        target_nd.rise_delay_ps = r_ps
                        target_nd.fall_delay_ps = f_ps
                        target_nd.prop_delay_ps = avg_ps
                    io_applied += 1

        # 2) Annotate INTERCONNECT delays onto specific destination instance pins
        for ic in cell.interconnects:
            r_ps = ic.rise.to_ps(corner=c_norm, timescale_ps=ts_ps)
            f_ps = ic.fall.to_ps(corner=c_norm, timescale_ps=ts_ps) if ic.fall is not None else r_ps
            d_ps = max(r_ps, f_ps)
            dst_norm = _norm_inst_path(ic.dest_pin)
            if "/" in dst_norm:
                dst_inst, dst_pin = dst_norm.rsplit("/", 1)
                if cell.instance not in ("*", "") and not dst_inst.startswith(_norm_inst_path(cell.instance)):
                    dst_inst = f"{_norm_inst_path(cell.instance)}/{dst_inst}"
                dst_nodes = _nodes_for_instance(kernel, dst_inst)
                wnode, pidx, _ = _resolve_cell_pin_watch(dst_nodes, dst_pin)
                if wnode is not None and pidx >= 0:
                    prev = wnode.pin_delays_ps.get(pidx, 0)
                    kernel.set_pin_delay(wnode.node_id, pidx, (prev + d_ps) if ic.is_incremental else d_ps)
                    ic_applied += 1
            elif dst_norm in kernel.circuit.name_to_net_id:
                net_id = kernel.circuit.resolve_net_id(dst_norm)
                net = kernel.circuit.nets[net_id]
                new_wd = (net.wire_delay_ps + d_ps) if ic.is_incremental else d_ps
                kernel.set_net_delay(net_id, new_wd)
                ic_applied += 1

        # 3) Annotate TIMINGCHECK SETUP / HOLD constraints onto sequential nodes
        if cell.timing_checks and inst_nodes:
            seq_nodes = [nd for nd in inst_nodes if nd.gate_type in (GateType.DFF, GateType.DLAT)]
            if seq_nodes:
                tgt_seq = seq_nodes[-1]
                for tc in cell.timing_checks:
                    if tc.kind not in ("SETUP", "HOLD"):
                        continue
                    lim_ps = tc.limit.to_ps(corner=c_norm, timescale_ps=ts_ps)
                    wnode, wpidx, guard = _resolve_cell_pin_watch(inst_nodes, tc.data_pin)
                    if wnode is None or wpidx < 0:
                        continue
                    spec = TimingCheckSpec(
                        kind=tc.kind,
                        limit_ps=lim_ps,
                        data_pin_name=tc.data_pin,
                        clock_pin_name=tc.clock_pin,
                        watch_node_id=wnode.node_id,
                        watch_pin_idx=wpidx,
                        target_node_id=tgt_seq.node_id,
                        clock_edge=tc.clock_edge,
                        guard_pin=guard,
                    )
                    kernel.add_timing_check(spec)
                    tc_applied += 1

    return SdfAnnotationReport(
        corner=c_norm,
        iopaths_applied=io_applied,
        interconnects_applied=ic_applied,
        timingchecks_applied=tc_applied,
        timing_checks_enabled=enable_timing_checks,
    )


__all__ = [
    "SdfAnnotationReport",
    "SdfCell",
    "SdfFile",
    "SdfInterconnectDelay",
    "SdfIoPathDelay",
    "SdfTimingCheck",
    "SdfTriplet",
    "TimingViolationRecord",
    "VALID_SDF_CORNERS",
    "apply_sdf",
    "parse_sdf_text",
    "parse_timescale_ps",
    "read_sdf_file",
]
