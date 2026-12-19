"""Native IEEE 1364 VCD Waveform Generator, Live Streamer & Indexed Slicer (Phase 69, M087).

Implements:
- ``VcdStreamingRecorder``: Zero-buffer incremental IEEE 1364 ``.vcd`` emitter that
  attaches ``EventSimulationKernel`` watchers across DUT ports, clocks, ``scan_en``,
  hierarchical scan-chain flops, optional internal nets, and synthetic testbench
  compare/phase strobes (``tb_strobes``).
- ``VcdIndex`` / ``VcdIndexedReader``: Sparse checkpoint byte-offset indexer (with
  optional ``.vcd.idx`` JSON sidecar) supporting fast ``O(log K + W)`` UI window
  slicing across large simulation runs.
- ``compare_vcd_files``: Cycle/timestamp waveform comparator locating the earliest
  divergence point across two ``.vcd`` dumps.

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), Layer 1 (``agent_mama.core``), and sibling
``agent_mama.sim.event_kernel``.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatch
import json
from pathlib import Path
from typing import Any, IO, Iterable, Mapping, Sequence

from agent_mama.errors import SimulationError
from agent_mama.sim.event_kernel import EventSimulationKernel, normalize_logic4

# Printable ASCII range '!' (33) .. '~' (126) used for IEEE 1364 VCD identifier codes
_VCD_ID_BASE = 94
_VCD_ID_OFFSET = 33

_TIMESCALE_PS_MAP: dict[str, tuple[str, int]] = {
    "1s": ("1s", 1_000_000_000_000),
    "100ms": ("100ms", 100_000_000_000),
    "10ms": ("10ms", 10_000_000_000),
    "1ms": ("1ms", 1_000_000_000),
    "100us": ("100us", 100_000_000),
    "10us": ("10us", 10_000_000),
    "1us": ("1us", 1_000_000),
    "100ns": ("100ns", 100_000),
    "10ns": ("10ns", 10_000),
    "1ns": ("1ns", 1_000),
    "100ps": ("100ps", 100),
    "10ps": ("10ps", 10),
    "1ps": ("1ps", 1),
}

TB_PHASE_CODES: dict[str, int] = {
    "IDLE": 0,
    "SETUP": 0,
    "LOAD": 1,
    "FORCE_PI": 2,
    "PO_STROBE": 3,
    "CAPTURE": 4,
    "UNLOAD": 5,
    "DONE": 6,
}


def encode_vcd_id(index: int) -> str:
    """Encode zero-based variable index to compact IEEE 1364 printable ASCII code."""
    if index < 0:
        raise ValueError(f"VCD identifier index must be >= 0, got {index}")
    digits: list[str] = []
    n = index
    while True:
        digits.append(chr(_VCD_ID_OFFSET + (n % _VCD_ID_BASE)))
        n = (n // _VCD_ID_BASE) - 1
        if n < 0:
            break
    digits.reverse()
    return "".join(digits)


def parse_vcd_timescale_ps(token: str) -> tuple[str, int]:
    """Parse VCD timescale string (e.g. ``'1ps'``, ``'1ns/1ps'``, ``'1 ns'``) -> ``(norm_tok, ps)``."""
    raw = token.strip().lower()
    if "/" in raw:
        # Take precision denominator if testbench timescale like "1ns/1ps" is given
        _, prec = raw.split("/", 1)
        raw = prec.strip()
    compact = "".join(raw.split())
    if compact in _TIMESCALE_PS_MAP:
        return _TIMESCALE_PS_MAP[compact]
    raise SimulationError(
        f"Unsupported VCD timescale '{token}'. Expected one of: {', '.join(_TIMESCALE_PS_MAP)}.",
        code="SIM-030",
    )


def _sanitize_vcd_name(name: str) -> str:
    tok = name.strip().replace(" ", "_").replace("\t", "_").replace("\n", "_")
    return tok or "sig"


def _norm_vcd_scalar(val: str | int | None) -> str:
    return normalize_logic4(val).lower()


def _int_to_vcd_bits(value: int, width: int) -> str:
    mask = (1 << width) - 1
    return format(int(value) & mask, f"0{width}b")


def _format_vcd_value_line(code: str, value: str, width: int) -> str:
    if width <= 1:
        return f"{_norm_vcd_scalar(value)}{code}"
    raw = value.strip().lower()
    if len(raw) < width:
        pad_char = "x" if raw.startswith("x") else ("z" if raw.startswith("z") else "0")
        raw = pad_char * (width - len(raw)) + raw
    elif len(raw) > width:
        raw = raw[-width:]
    cleaned = "".join(ch if ch in ("0", "1", "x", "z") else "x" for ch in raw)
    return f"b{cleaned} {code}"


def _sidecar_path_for_vcd(vcd_path: Path) -> Path:
    return Path(f"{vcd_path}.idx")


def _matches_filters(name: str, filters: Sequence[str]) -> bool:
    if not filters:
        return True
    return any(fnmatch(name, pat) or pat == name for pat in filters)


@dataclass(frozen=True, slots=True)
class VcdOptions:
    """Configuration controlling IEEE 1364 ``.vcd`` generation and indexing."""

    timescale: str = "1ps"
    include_ports: bool = True
    include_clocks: bool = True
    include_scan_chains: bool = True
    include_internal_nets: bool = False
    include_tb_strobes: bool = True
    signal_filters: tuple[str, ...] = ()
    start_time_ps: int | None = None
    end_time_ps: int | None = None
    index_stride: int = 64
    write_sidecar_index: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "timescale": self.timescale,
            "include_ports": self.include_ports,
            "include_clocks": self.include_clocks,
            "include_scan_chains": self.include_scan_chains,
            "include_internal_nets": self.include_internal_nets,
            "include_tb_strobes": self.include_tb_strobes,
            "signal_filters": list(self.signal_filters),
            "start_time_ps": self.start_time_ps,
            "end_time_ps": self.end_time_ps,
            "index_stride": self.index_stride,
            "write_sidecar_index": self.write_sidecar_index,
        }


@dataclass(frozen=True, slots=True)
class VcdVarSpec:
    """Single IEEE 1364 ``$var`` channel inside a hierarchical ``$scope``."""

    code: str
    vcd_type: str  # "wire" | "reg"
    width: int
    name: str
    scope_path: tuple[str, ...]
    signal_key: str
    role: str = "port"  # "port"|"clock"|"scan_en"|"scan_cell"|"internal"|"tb_strobe"
    net_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "vcd_type": self.vcd_type,
            "width": self.width,
            "name": self.name,
            "scope_path": list(self.scope_path),
            "signal_key": self.signal_key,
            "role": self.role,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VcdVarSpec:
        return cls(
            code=str(data["code"]),
            vcd_type=str(data.get("vcd_type", "wire")),
            width=int(data.get("width", 1)),
            name=str(data["name"]),
            scope_path=tuple(str(x) for x in data.get("scope_path", ())),
            signal_key=str(data["signal_key"]),
            role=str(data.get("role", "port")),
        )


@dataclass(frozen=True, slots=True)
class VcdCheckpoint:
    """Sparse byte-offset timestamp snapshot enabling O(log K) window seeking."""

    time_ps: int
    byte_offset: int
    state_snapshot: dict[str, str]  # signal_key -> formatted value string ('0'/'1'/'x'/'z' or bitstring)

    def to_dict(self) -> dict[str, Any]:
        return {
            "time_ps": self.time_ps,
            "byte_offset": self.byte_offset,
            "state": dict(self.state_snapshot),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VcdCheckpoint:
        return cls(
            time_ps=int(data["time_ps"]),
            byte_offset=int(data["byte_offset"]),
            state_snapshot={str(k): str(v) for k, v in dict(data.get("state", {})).items()},
        )


@dataclass(frozen=True, slots=True)
class VcdWriteStats:
    """Summary metrics produced after finalizing a streamed ``.vcd`` dump."""

    vcd_path: Path
    index_path: Path | None
    timescale: str
    timescale_ps: int
    variable_count: int
    transition_count: int
    checkpoint_count: int
    final_time_ps: int
    bytes_written: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "vcd_path": str(self.vcd_path),
            "index_path": str(self.index_path) if self.index_path else None,
            "timescale": self.timescale,
            "timescale_ps": self.timescale_ps,
            "variable_count": self.variable_count,
            "transition_count": self.transition_count,
            "checkpoint_count": self.checkpoint_count,
            "final_time_ps": self.final_time_ps,
            "bytes_written": self.bytes_written,
        }


@dataclass(frozen=True, slots=True)
class VcdIndex:
    """Parsed metadata + sparse checkpoint table for fast `.vcd` window slicing."""

    vcd_path: Path
    timescale: str
    timescale_ps: int
    variables: tuple[VcdVarSpec, ...]
    checkpoints: tuple[VcdCheckpoint, ...]
    min_time_ps: int
    max_time_ps: int
    total_transitions: int
    header_end_offset: int
    file_size_bytes: int
    file_mtime_ns: int

    def signal_keys(self) -> tuple[str, ...]:
        return tuple(v.signal_key for v in self.variables)

    def variables_by_role(self, role: str) -> tuple[VcdVarSpec, ...]:
        return tuple(v for v in self.variables if v.role == role)

    def find_variable(self, name_or_key: str) -> VcdVarSpec | None:
        for v in self.variables:
            if v.signal_key == name_or_key or v.name == name_or_key:
                return v
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "vcd_path": str(self.vcd_path),
            "timescale": self.timescale,
            "timescale_ps": self.timescale_ps,
            "min_time_ps": self.min_time_ps,
            "max_time_ps": self.max_time_ps,
            "total_transitions": self.total_transitions,
            "header_end_offset": self.header_end_offset,
            "file_size_bytes": self.file_size_bytes,
            "file_mtime_ns": self.file_mtime_ns,
            "variables": [v.to_dict() for v in self.variables],
            "checkpoints": [c.to_dict() for c in self.checkpoints],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, vcd_path: Path | None = None) -> VcdIndex:
        return cls(
            vcd_path=vcd_path or Path(str(data["vcd_path"])),
            timescale=str(data.get("timescale", "1ps")),
            timescale_ps=int(data.get("timescale_ps", 1)),
            variables=tuple(VcdVarSpec.from_dict(v) for v in data.get("variables", ())),
            checkpoints=tuple(VcdCheckpoint.from_dict(c) for c in data.get("checkpoints", ())),
            min_time_ps=int(data.get("min_time_ps", 0)),
            max_time_ps=int(data.get("max_time_ps", 0)),
            total_transitions=int(data.get("total_transitions", 0)),
            header_end_offset=int(data.get("header_end_offset", 0)),
            file_size_bytes=int(data.get("file_size_bytes", 0)),
            file_mtime_ns=int(data.get("file_mtime_ns", 0)),
        )


@dataclass(frozen=True, slots=True)
class VcdTransition:
    """Single decoded signal transition within a sliced window."""

    time_ps: int
    signal_key: str
    value: str
    width: int = 1


@dataclass(frozen=True, slots=True)
class VcdWindowSlice:
    """Result returned by ``VcdIndexedReader.slice_window`` for UI & query consumption."""

    vcd_path: Path
    start_time_ps: int
    end_time_ps: int
    timescale_ps: int
    signals: tuple[str, ...]
    initial_values: dict[str, str]
    transitions: tuple[VcdTransition, ...]
    truncated: bool = False
    checkpoints_searched: int = 0
    bytes_scanned: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "vcd_path": str(self.vcd_path),
            "start_time_ps": self.start_time_ps,
            "end_time_ps": self.end_time_ps,
            "timescale_ps": self.timescale_ps,
            "signals": list(self.signals),
            "initial_values": dict(self.initial_values),
            "transition_count": len(self.transitions),
            "transitions": [
                {"time_ps": t.time_ps, "signal": t.signal_key, "value": t.value}
                for t in self.transitions
            ],
            "truncated": self.truncated,
            "bytes_scanned": self.bytes_scanned,
        }


@dataclass(frozen=True, slots=True)
class VcdCompareDifference:
    """Single signal divergence detected between two VCD dumps."""

    time_ps: int
    signal_key: str
    left_value: str
    right_value: str


@dataclass(frozen=True, slots=True)
class VcdCompareReport:
    """Comparison summary between two VCD files."""

    matched: bool
    compared_signals: tuple[str, ...]
    first_mismatch_time_ps: int | None
    differences: tuple[VcdCompareDifference, ...]

    def format_summary(self) -> str:
        if self.matched:
            return (
                f"// Note: compare_simulation_waveforms: MATCH "
                f"({len(self.compared_signals)} signal(s) compared, 0 divergences)."
            )
        first = self.differences[0]
        return (
            f"// Note: compare_simulation_waveforms: DIVERGENCE at t={self.first_mismatch_time_ps}ps "
            f"({first.signal_key}: left={first.left_value} vs right={first.right_value}; "
            f"{len(self.differences)} difference(s) across {len(self.compared_signals)} signal(s))."
        )


def _assign_role(
    name: str,
    *,
    clock_set: set[str],
    scan_en_set: set[str],
) -> str:
    if name in clock_set:
        return "clock"
    if name in scan_en_set:
        return "scan_en"
    return "port"


class VcdStreamingRecorder:
    """Incremental IEEE 1364 ``.vcd`` emitter & watcher attached to ``EventSimulationKernel``."""

    def __init__(
        self,
        output_path: str | Path,
        *,
        top_module: str = "dut",
        tb_name: str | None = None,
        options: VcdOptions | None = None,
    ) -> None:
        self.output_path = Path(output_path)
        self.top_module = top_module
        self.tb_name = tb_name or f"{_sanitize_vcd_name(top_module)}_tb"
        self.options = options or VcdOptions()
        self.timescale, self.timescale_ps = parse_vcd_timescale_ps(self.options.timescale)

        self._vars: list[VcdVarSpec] = []
        self._code_to_var: dict[str, VcdVarSpec] = {}
        self._signal_to_var: dict[str, VcdVarSpec] = {}
        self._net_to_vars: dict[str, list[VcdVarSpec]] = {}
        self._current_state: dict[str, str] = {}  # code -> formatted scalar/bit value
        self._last_emitted: dict[str, str] = {}  # code -> last written formatted value

        self._kernel: EventSimulationKernel | None = None
        self._attached_nets: list[tuple[str, Any]] = []
        self._fh: IO[str] | None = None
        self._started = False
        self._closed = False
        self._bytes_written = 0
        self._header_end_offset = 0
        self._dumpvars_written = False

        self._pending_time_ps: int | None = None
        self._pending_changes: dict[str, str] = {}  # code -> value
        self._written_timestamps = 0
        self._transition_count = 0
        self._min_time_ps: int | None = None
        self._max_time_ps = 0
        self._checkpoints: list[VcdCheckpoint] = []

        self._tb_vars: dict[str, VcdVarSpec] = {}
        self._auto_clear_strobe_at_ps: int | None = None

    @property
    def variables(self) -> tuple[VcdVarSpec, ...]:
        return tuple(self._vars)

    def _next_code(self) -> str:
        return encode_vcd_id(len(self._vars))

    def register_variable(
        self,
        *,
        name: str,
        scope_path: Sequence[str],
        width: int = 1,
        vcd_type: str = "wire",
        role: str = "port",
        net_name: str | None = None,
        initial_value: str = "x",
    ) -> VcdVarSpec:
        """Register one signal variable prior to opening/writing the VCD header."""
        if self._started:
            raise SimulationError(
                "Cannot register new VCD variables after VCD header has been emitted.",
                code="SIM-031",
            )
        clean_name = _sanitize_vcd_name(name)
        scope_t = tuple(_sanitize_vcd_name(s) for s in scope_path)
        signal_key = ".".join((*scope_t, clean_name))
        if signal_key in self._signal_to_var:
            return self._signal_to_var[signal_key]

        code = self._next_code()
        spec = VcdVarSpec(
            code=code,
            vcd_type=vcd_type,
            width=max(1, int(width)),
            name=clean_name,
            scope_path=scope_t,
            signal_key=signal_key,
            role=role,
            net_name=net_name,
        )
        self._vars.append(spec)
        self._code_to_var[code] = spec
        self._signal_to_var[signal_key] = spec
        if net_name is not None:
            self._net_to_vars.setdefault(net_name, []).append(spec)
        self._current_state[code] = self._normalize_var_value(spec, initial_value)
        return spec

    def _normalize_var_value(self, spec: VcdVarSpec, value: str | int | None) -> str:
        if spec.width <= 1:
            return _norm_vcd_scalar(value)
        if isinstance(value, int) and not isinstance(value, bool):
            return _int_to_vcd_bits(value, spec.width)
        raw = str(value if value is not None else "x").strip().lower()
        if len(raw) < spec.width:
            pad_char = "x" if raw.startswith("x") else ("z" if raw.startswith("z") else "0")
            raw = pad_char * (spec.width - len(raw)) + raw
        elif len(raw) > spec.width:
            raw = raw[-spec.width:]
        return "".join(ch if ch in ("0", "1", "x", "z") else "x" for ch in raw)

    def attach_kernel(
        self,
        kernel: EventSimulationKernel,
        *,
        port_names: Sequence[str] = (),
        clock_nets: Sequence[str] = (),
        scan_enable_nets: Sequence[str] = (),
        chain_cells: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        """Discover DUT ports, clocks, scan_en, scan-chain flops, and attach watchers."""
        self._kernel = kernel
        net_map = kernel.circuit.name_to_net_id
        clk_set = {c for c in clock_nets if c}
        se_set = {s for s in scan_enable_nets if s}
        watched_net_names: set[str] = set()

        # 1. DUT ports, clocks & scan_en
        ordered_dut: list[str] = []
        seen_dut: set[str] = set()
        if self.options.include_ports:
            for p in port_names:
                if p in net_map and p not in seen_dut:
                    ordered_dut.append(p)
                    seen_dut.add(p)
        if self.options.include_clocks:
            for ck in clock_nets:
                if ck in net_map and ck not in seen_dut:
                    ordered_dut.append(ck)
                    seen_dut.add(ck)
        for se in scan_enable_nets:
            if se in net_map and se not in seen_dut:
                ordered_dut.append(se)
                seen_dut.add(se)

        for sig in ordered_dut:
            role = _assign_role(sig, clock_set=clk_set, scan_en_set=se_set)
            if not _matches_filters(f"dut.{sig}", self.options.signal_filters) and not _matches_filters(
                sig, self.options.signal_filters
            ):
                continue
            init_v = kernel.measure(sig)
            self.register_variable(
                name=sig,
                scope_path=("dut",),
                width=1,
                vcd_type="wire",
                role=role,
                net_name=sig,
                initial_value=init_v,
            )
            watched_net_names.add(sig)

        # 2. Scan-chain flops (dut.scan_chains.<chain_name>.<cell>_Q)
        if self.options.include_scan_chains and chain_cells:
            for cname, entries in chain_cells.items():
                for entry in entries:
                    cell_label = str(entry.get("cell_name") or f"cell_{entry.get('bit_idx', 0)}")
                    q_net = entry.get("q_net")
                    if not q_net or str(q_net) not in net_map:
                        continue
                    q_net_str = str(q_net)
                    var_name = _sanitize_vcd_name(f"{cell_label}_Q")
                    skey = f"dut.scan_chains.{_sanitize_vcd_name(cname)}.{var_name}"
                    if not _matches_filters(skey, self.options.signal_filters) and not _matches_filters(
                        var_name, self.options.signal_filters
                    ):
                        continue
                    self.register_variable(
                        name=var_name,
                        scope_path=("dut", "scan_chains", cname),
                        width=1,
                        vcd_type="wire",
                        role="scan_cell",
                        net_name=q_net_str,
                        initial_value=kernel.measure(q_net_str),
                    )
                    watched_net_names.add(q_net_str)

        # 3. Optional internal nets
        if self.options.include_internal_nets:
            for nname in sorted(net_map.keys()):
                if nname in seen_dut or nname in watched_net_names:
                    continue
                skey = f"dut.internal.{nname}"
                if not _matches_filters(skey, self.options.signal_filters) and not _matches_filters(
                    nname, self.options.signal_filters
                ):
                    continue
                self.register_variable(
                    name=nname,
                    scope_path=("dut", "internal"),
                    width=1,
                    vcd_type="wire",
                    role="internal",
                    net_name=nname,
                    initial_value=kernel.measure(nname),
                )
                watched_net_names.add(nname)

        # 4. Synthetic testbench compare/phase strobe channels
        if self.options.include_tb_strobes:
            tb_specs = [
                ("tb_pattern_id", 16, "0"),
                ("tb_phase", 4, "0"),
                ("tb_strobe_active", 1, "0"),
                ("tb_strobe_ok", 1, "1"),
                ("tb_mismatch", 1, "0"),
            ]
            for vname, width, init_s in tb_specs:
                spec = self.register_variable(
                    name=vname,
                    scope_path=("tb_strobes",),
                    width=width,
                    vcd_type="reg",
                    role="tb_strobe",
                    net_name=None,
                    initial_value=init_s,
                )
                self._tb_vars[vname] = spec

        self.start(initial_time_ps=kernel.now_ps)

        # Attach kernel watchers to all tracked circuit nets
        for net_n in sorted(watched_net_names):
            def _cb(sig_name: str, _old: str, new_val: str, time_ps: int) -> None:
                self._on_net_transition(sig_name, new_val, time_ps)

            kernel.add_watcher(net_n, _cb)
            self._attached_nets.append((net_n, _cb))

    def _write_line(self, text: str) -> None:
        if self._fh is None:
            return
        line = text + "\n"
        self._fh.write(line)
        self._bytes_written += len(line.encode("utf-8"))

    def start(self, *, initial_time_ps: int = 0) -> None:
        """Open file stream and emit IEEE 1364 VCD header & initial ``$dumpvars``."""
        if self._started:
            return
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        # Always write LF newlines so byte offsets match binary rb-mode seek/tell on Windows & POSIX
        self._fh = self.output_path.open("w", encoding="utf-8", newline="\n")
        self._started = True
        self._bytes_written = 0

        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        self._write_line("$date")
        self._write_line(f"  {now_utc}")
        self._write_line("$end")
        self._write_line("$version")
        self._write_line("  agent_mama Native VCD Waveform Generator (IEEE 1364-2005)")
        self._write_line("$end")
        self._write_line(f"$timescale {self.timescale} $end")

        # Emit hierarchical scope tree
        self._write_line(f"$scope module {self.tb_name} $end")
        scope_tree: dict[str, Any] = {}
        for spec in self._vars:
            node = scope_tree
            for part in spec.scope_path:
                node = node.setdefault(part, {})
            node.setdefault("__vars__", []).append(spec)

        def _emit_scope(sub_name: str, node: dict[str, Any]) -> None:
            self._write_line(f"$scope module {sub_name} $end")
            for vspec in node.get("__vars__", ()):
                self._write_line(
                    f"$var {vspec.vcd_type} {vspec.width} {vspec.code} {vspec.name} $end"
                )
            for child_name, child_node in node.items():
                if child_name == "__vars__":
                    continue
                _emit_scope(child_name, child_node)
            self._write_line("$upscope $end")

        for top_sub, top_node in scope_tree.items():
            _emit_scope(top_sub, top_node)

        self._write_line("$upscope $end")
        self._write_line("$enddefinitions $end")
        self._header_end_offset = self._bytes_written

        eff_start = self.options.start_time_ps
        if eff_start is None or initial_time_ps >= eff_start:
            self._emit_dumpvars(initial_time_ps)

    def _emit_dumpvars(self, time_ps: int) -> None:
        if self._dumpvars_written:
            return
        self._dumpvars_written = True
        self._min_time_ps = time_ps
        self._max_time_ps = time_ps
        ticks = time_ps // self.timescale_ps
        if time_ps > 0:
            self._write_line(f"#{ticks}")
        self._write_line("$dumpvars")
        for spec in self._vars:
            val = self._current_state[spec.code]
            self._write_line(_format_vcd_value_line(spec.code, val, spec.width))
            self._last_emitted[spec.code] = val
        self._write_line("$end")
        self._record_checkpoint(time_ps)

    def _record_checkpoint(self, time_ps: int) -> None:
        snapshot = {
            spec.signal_key: self._current_state[spec.code]
            for spec in self._vars
        }
        self._checkpoints.append(
            VcdCheckpoint(
                time_ps=time_ps,
                byte_offset=self._bytes_written,
                state_snapshot=snapshot,
            )
        )

    def _on_net_transition(self, net_name: str, new_val: str, time_ps: int) -> None:
        specs = self._net_to_vars.get(net_name)
        if not specs:
            return
        for spec in specs:
            self._record_var_value(spec, new_val, time_ps)

    def record_signal_value(self, signal_key: str, new_val: str | int, time_ps: int) -> None:
        """Manually push a value change for any registered ``signal_key`` or ``tb_strobe``."""
        spec = self._signal_to_var.get(signal_key)
        if spec is None:
            spec = self._tb_vars.get(signal_key)
        if spec is not None:
            self._record_var_value(spec, new_val, time_ps)

    def record_phase(self, phase: str, pattern_id: int, time_ps: int) -> None:
        """Record active testbench phase & pattern ID on synthetic ``tb_strobes`` channels."""
        if not self._tb_vars:
            return
        code_val = TB_PHASE_CODES.get(phase.upper(), 0)
        if "tb_pattern_id" in self._tb_vars:
            self._record_var_value(self._tb_vars["tb_pattern_id"], int(pattern_id), time_ps)
        if "tb_phase" in self._tb_vars:
            self._record_var_value(self._tb_vars["tb_phase"], code_val, time_ps)

    def record_strobe(
        self,
        *,
        ok: bool,
        mismatch: bool,
        time_ps: int,
        active: bool = True,
    ) -> None:
        """Record PO / scan-unload compare strobe outcome at ``time_ps``."""
        if not self._tb_vars:
            return
        if "tb_strobe_active" in self._tb_vars:
            self._record_var_value(self._tb_vars["tb_strobe_active"], "1" if active else "0", time_ps)
        if "tb_strobe_ok" in self._tb_vars:
            self._record_var_value(self._tb_vars["tb_strobe_ok"], "1" if ok else "0", time_ps)
        if "tb_mismatch" in self._tb_vars:
            self._record_var_value(self._tb_vars["tb_mismatch"], "1" if mismatch else "0", time_ps)
        self._auto_clear_strobe_at_ps = (time_ps + self.timescale_ps) if active else None

    def _maybe_emit_strobe_clear(self, before_time_ps: int) -> None:
        if self._auto_clear_strobe_at_ps is None or before_time_ps < self._auto_clear_strobe_at_ps:
            return
        clear_t = self._auto_clear_strobe_at_ps
        self._auto_clear_strobe_at_ps = None
        end_w = self.options.end_time_ps
        if end_w is not None and clear_t > end_w:
            return
        if self._pending_time_ps is not None and clear_t > self._pending_time_ps:
            self._flush_pending()
        for vname, val in (("tb_strobe_active", "0"), ("tb_strobe_ok", "1"), ("tb_mismatch", "0")):
            spec = self._tb_vars.get(vname)
            if spec is not None:
                self._buffer_var_value(spec, val, clear_t)

    def _buffer_var_value(self, spec: VcdVarSpec, norm_val: str, time_ps: int) -> None:
        if self._pending_time_ps is not None and time_ps > self._pending_time_ps:
            self._flush_pending()
        self._current_state[spec.code] = norm_val
        self._pending_time_ps = max(time_ps, self._pending_time_ps or 0)
        if self._last_emitted.get(spec.code) != norm_val:
            self._pending_changes[spec.code] = norm_val
        else:
            self._pending_changes.pop(spec.code, None)

    def _record_var_value(self, spec: VcdVarSpec, raw_val: str | int, time_ps: int) -> None:
        if self._closed or not self._started:
            return
        end_w = self.options.end_time_ps
        if end_w is not None and time_ps > end_w:
            return
        norm_val = self._normalize_var_value(spec, raw_val)
        start_w = self.options.start_time_ps
        if start_w is not None and time_ps < start_w:
            # Maintain accurate pre-window state before emitting window dumpvars
            self._current_state[spec.code] = norm_val
            return

        if not self._dumpvars_written:
            self._emit_dumpvars(time_ps)

        self._maybe_emit_strobe_clear(time_ps)
        self._buffer_var_value(spec, norm_val, time_ps)

    def _flush_pending(self) -> None:
        if self._pending_time_ps is None:
            return
        if self._pending_changes:
            t_ps = self._pending_time_ps
            if self._written_timestamps > 0 and self._written_timestamps % max(1, self.options.index_stride) == 0:
                self._record_checkpoint(t_ps)
            ticks = t_ps // self.timescale_ps
            self._write_line(f"#{ticks}")
            for code, val in self._pending_changes.items():
                spec = self._code_to_var[code]
                self._write_line(_format_vcd_value_line(code, val, spec.width))
                self._last_emitted[code] = val
                self._transition_count += 1
            self._written_timestamps += 1
            if self._min_time_ps is None or t_ps < self._min_time_ps:
                self._min_time_ps = t_ps
            if t_ps > self._max_time_ps:
                self._max_time_ps = t_ps
        self._pending_changes.clear()
        self._pending_time_ps = None

    def close(self, *, final_time_ps: int | None = None) -> VcdWriteStats:
        """Flush remaining transitions, detach watchers, and optionally write ``.vcd.idx``."""
        if self._closed:
            idx_p = _sidecar_path_for_vcd(self.output_path) if self.options.write_sidecar_index else None
            return VcdWriteStats(
                vcd_path=self.output_path,
                index_path=idx_p if (idx_p and idx_p.is_file()) else None,
                timescale=self.timescale,
                timescale_ps=self.timescale_ps,
                variable_count=len(self._vars),
                transition_count=self._transition_count,
                checkpoint_count=len(self._checkpoints),
                final_time_ps=self._max_time_ps,
                bytes_written=self._bytes_written,
            )

        if self._kernel is not None:
            for net_n, cb in self._attached_nets:
                self._kernel.remove_watcher(net_n, cb)
            self._attached_nets.clear()

        if self._started and not self._dumpvars_written:
            self._emit_dumpvars(self.options.start_time_ps or 0)

        self._flush_pending()
        if self._auto_clear_strobe_at_ps is not None:
            self._maybe_emit_strobe_clear(self._auto_clear_strobe_at_ps)
            self._flush_pending()
        eff_final = final_time_ps if final_time_ps is not None else self._max_time_ps
        end_w = self.options.end_time_ps
        if end_w is not None and eff_final > end_w:
            eff_final = end_w
        if eff_final > self._max_time_ps and self._fh is not None:
            self._write_line(f"#{eff_final // self.timescale_ps}")
            self._max_time_ps = eff_final

        if self._fh is not None:
            self._fh.flush()
            self._fh.close()
            self._fh = None
        self._closed = True

        idx_path: Path | None = None
        if self.options.write_sidecar_index and self.output_path.is_file():
            st = self.output_path.stat()
            index_obj = VcdIndex(
                vcd_path=self.output_path,
                timescale=self.timescale,
                timescale_ps=self.timescale_ps,
                variables=tuple(self._vars),
                checkpoints=tuple(self._checkpoints),
                min_time_ps=self._min_time_ps if self._min_time_ps is not None else 0,
                max_time_ps=self._max_time_ps,
                total_transitions=self._transition_count,
                header_end_offset=self._header_end_offset,
                file_size_bytes=st.st_size,
                file_mtime_ns=st.st_mtime_ns,
            )
            idx_path = _sidecar_path_for_vcd(self.output_path)
            idx_path.write_text(json.dumps(index_obj.to_dict(), separators=(",", ":")), encoding="utf-8")

        return VcdWriteStats(
            vcd_path=self.output_path,
            index_path=idx_path,
            timescale=self.timescale,
            timescale_ps=self.timescale_ps,
            variable_count=len(self._vars),
            transition_count=self._transition_count,
            checkpoint_count=len(self._checkpoints),
            final_time_ps=self._max_time_ps,
            bytes_written=self._bytes_written,
        )


def _infer_var_role(scope_path: Sequence[str], var_name: str) -> str:
    joined = ".".join(scope_path).lower()
    lname = var_name.lower()
    if "tb_strobe" in joined or lname.startswith("tb_"):
        return "tb_strobe"
    if "scan_chain" in joined:
        return "scan_cell"
    if "internal" in joined:
        return "internal"
    if "clk" in lname or "clock" in lname:
        return "clock"
    if "scan_en" in lname or lname == "se":
        return "scan_en"
    return "port"


def _parse_value_change_token(line: str, code_to_var: Mapping[str, VcdVarSpec]) -> tuple[VcdVarSpec, str] | None:
    s = line.strip()
    if not s:
        return None
    ch0 = s[0]
    if ch0 in ("b", "B", "r", "R"):
        parts = s[1:].split(None, 1)
        if len(parts) != 2:
            return None
        val_tok, code = parts[0].lower(), parts[1].strip()
        spec = code_to_var.get(code)
        if spec is None:
            return None
        if len(val_tok) < spec.width and ch0 in ("b", "B"):
            pad = "x" if val_tok.startswith("x") else ("z" if val_tok.startswith("z") else "0")
            val_tok = pad * (spec.width - len(val_tok)) + val_tok
        return spec, val_tok
    if ch0 in ("0", "1", "x", "X", "z", "Z"):
        code = s[1:].strip()
        spec = code_to_var.get(code)
        if spec is None:
            return None
        return spec, ch0.lower()
    return None


def build_vcd_index(
    vcd_path: str | Path,
    *,
    index_stride: int = 64,
    use_sidecar: bool = True,
    write_sidecar: bool = False,
) -> VcdIndex:
    """Parse an IEEE 1364 ``.vcd`` file cleanly and build/load its checkpoint byte index."""
    path = Path(vcd_path)
    if not path.is_file():
        raise SimulationError(f"VCD waveform file not found: '{path}'.", code="SIM-404")

    stat = path.stat()
    sidecar = _sidecar_path_for_vcd(path)
    if use_sidecar and sidecar.is_file():
        try:
            cached = json.loads(sidecar.read_text(encoding="utf-8"))
            if (
                int(cached.get("file_size_bytes", -1)) == stat.st_size
                and int(cached.get("file_mtime_ns", -1)) == stat.st_mtime_ns
            ):
                return VcdIndex.from_dict(cached, vcd_path=path)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    timescale = "1ps"
    timescale_ps = 1
    scope_stack: list[str] = []
    variables: list[VcdVarSpec] = []
    code_to_var: dict[str, VcdVarSpec] = {}
    checkpoints: list[VcdCheckpoint] = []
    header_end_offset = 0
    found_enddefinitions = False

    with path.open("rb") as fh:
        # 1. Header scan
        header_tokens: list[tuple[int, str]] = []
        while True:
            off = fh.tell()
            raw = fh.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if line.startswith("$enddefinitions"):
                found_enddefinitions = True
                header_end_offset = fh.tell()
                break
            header_tokens.append((off, line))

        if not found_enddefinitions:
            raise SimulationError(
                f"Invalid VCD file '{path}': missing '$enddefinitions $end'.",
                code="SIM-030",
            )

        # Parse multi-line/single-line header directives
        full_hdr = "\n".join(t for _, t in header_tokens)
        words = full_hdr.split()
        idx = 0
        n_w = len(words)
        while idx < n_w:
            tok = words[idx]
            if tok == "$timescale":
                ts_parts: list[str] = []
                idx += 1
                while idx < n_w and words[idx] != "$end":
                    ts_parts.append(words[idx])
                    idx += 1
                if ts_parts:
                    timescale, timescale_ps = parse_vcd_timescale_ps(" ".join(ts_parts))
            elif tok == "$scope":
                # $scope <type> <identifier> $end
                if idx + 2 < n_w:
                    scope_stack.append(words[idx + 2])
                while idx < n_w and words[idx] != "$end":
                    idx += 1
            elif tok == "$upscope":
                if scope_stack:
                    scope_stack.pop()
                while idx < n_w and words[idx] != "$end":
                    idx += 1
            elif tok == "$var":
                # $var <type> <size> <code> <ref> [$end]
                vparts: list[str] = []
                idx += 1
                while idx < n_w and words[idx] != "$end":
                    vparts.append(words[idx])
                    idx += 1
                if len(vparts) >= 4:
                    vtype = vparts[0]
                    width = int(vparts[1])
                    code = vparts[2]
                    ref = vparts[3]
                    eff_scope = tuple(scope_stack[1:] if len(scope_stack) > 1 else scope_stack)
                    skey = ".".join((*eff_scope, ref)) if eff_scope else ref
                    spec = VcdVarSpec(
                        code=code,
                        vcd_type=vtype,
                        width=width,
                        name=ref,
                        scope_path=eff_scope,
                        signal_key=skey,
                        role=_infer_var_role(eff_scope, ref),
                    )
                    if code not in code_to_var:
                        variables.append(spec)
                        code_to_var[code] = spec
            elif tok in ("$date", "$version", "$comment"):
                while idx < n_w and words[idx] != "$end":
                    idx += 1
            idx += 1

        # 2. Value-change body pass collecting checkpoints
        state_by_key: dict[str, str] = {v.signal_key: ("x" * v.width if v.width > 1 else "x") for v in variables}
        min_time_ps: int | None = None
        max_time_ps = 0
        current_time_ps = 0
        total_transitions = 0
        timestamp_count = 0
        in_dump_block = False

        while True:
            line_off = fh.tell()
            raw = fh.readline()
            if not raw:
                break
            s = raw.decode("utf-8", errors="replace").strip()
            if not s:
                continue
            if s.startswith("#"):
                try:
                    ticks = int(s[1:].strip())
                except ValueError as exc:
                    raise SimulationError(
                        f"Malformed VCD timestamp '{s}' in '{path}'.",
                        code="SIM-030",
                    ) from exc
                current_time_ps = ticks * timescale_ps
                if min_time_ps is None:
                    min_time_ps = current_time_ps
                if current_time_ps > max_time_ps:
                    max_time_ps = current_time_ps
                if timestamp_count % max(1, index_stride) == 0:
                    checkpoints.append(
                        VcdCheckpoint(
                            time_ps=current_time_ps,
                            byte_offset=line_off,
                            state_snapshot=dict(state_by_key),
                        )
                    )
                timestamp_count += 1
                continue
            if s.startswith("$"):
                if s.startswith(("$dumpvars", "$dumpall", "$dumpon", "$dumpoff")):
                    in_dump_block = True
                    if not checkpoints:
                        checkpoints.append(
                            VcdCheckpoint(
                                time_ps=current_time_ps,
                                byte_offset=line_off,
                                state_snapshot=dict(state_by_key),
                            )
                        )
                elif s.startswith("$end"):
                    in_dump_block = False
                continue

            parsed_vc = _parse_value_change_token(s, code_to_var)
            if parsed_vc is not None:
                spec, val = parsed_vc
                state_by_key[spec.signal_key] = val
                if not in_dump_block:
                    total_transitions += 1

    index_obj = VcdIndex(
        vcd_path=path,
        timescale=timescale,
        timescale_ps=timescale_ps,
        variables=tuple(variables),
        checkpoints=tuple(checkpoints),
        min_time_ps=min_time_ps if min_time_ps is not None else 0,
        max_time_ps=max_time_ps,
        total_transitions=total_transitions,
        header_end_offset=header_end_offset,
        file_size_bytes=stat.st_size,
        file_mtime_ns=stat.st_mtime_ns,
    )
    if write_sidecar:
        sidecar.write_text(json.dumps(index_obj.to_dict(), separators=(",", ":")), encoding="utf-8")
    return index_obj


class VcdIndexedReader:
    """Fast checkpoint-indexed reader supporting O(log K + W) UI window slicing."""

    def __init__(self, vcd_path: str | Path, *, index: VcdIndex | None = None) -> None:
        self.vcd_path = Path(vcd_path)
        self.index = index or build_vcd_index(self.vcd_path, use_sidecar=True)
        self._code_to_var = {v.code: v for v in self.index.variables}
        self._key_to_var = {v.signal_key: v for v in self.index.variables}
        self._name_to_vars: dict[str, list[VcdVarSpec]] = {}
        for v in self.index.variables:
            self._name_to_vars.setdefault(v.name, []).append(v)

    def resolve_signal_keys(self, signals: Sequence[str] | None = None) -> tuple[str, ...]:
        """Resolve user signal selectors (full key, leaf name, or glob pattern) cleanly."""
        if not signals:
            return self.index.signal_keys()
        resolved: list[str] = []
        seen: set[str] = set()
        all_keys = self.index.signal_keys()
        for sel in signals:
            if sel in self._key_to_var:
                if sel not in seen:
                    resolved.append(sel)
                    seen.add(sel)
                continue
            if sel in self._name_to_vars:
                for v in self._name_to_vars[sel]:
                    if v.signal_key not in seen:
                        resolved.append(v.signal_key)
                        seen.add(v.signal_key)
                continue
            for skey in all_keys:
                if fnmatch(skey, sel) and skey not in seen:
                    resolved.append(skey)
                    seen.add(skey)
        return tuple(resolved)

    def slice_window(
        self,
        start_time_ps: int,
        end_time_ps: int,
        *,
        signals: Sequence[str] | None = None,
        max_points: int | None = None,
    ) -> VcdWindowSlice:
        """Binary-search nearest prior checkpoint and stream only transitions in ``[start, end]``."""
        if end_time_ps < start_time_ps:
            start_time_ps, end_time_ps = end_time_ps, start_time_ps

        target_signals = self.resolve_signal_keys(signals)
        target_set = set(target_signals)

        # Binary search checkpoints for largest cp.time_ps <= start_time_ps
        cps = self.index.checkpoints
        cp_times = [c.time_ps for c in cps]
        pos = bisect_right(cp_times, start_time_ps) - 1
        if pos >= 0:
            cp = cps[pos]
            seek_offset = cp.byte_offset
            cur_time_ps = cp.time_ps
            state: dict[str, str] = {k: cp.state_snapshot.get(k, "x") for k in target_set}
        else:
            seek_offset = self.index.header_end_offset
            cur_time_ps = 0
            state = {
                k: ("x" * self._key_to_var[k].width if self._key_to_var[k].width > 1 else "x")
                for k in target_set
            }

        initial_values: dict[str, str] = dict(state)
        captured_initial = False
        in_dump_block = False
        transitions: list[VcdTransition] = []
        truncated = False
        bytes_scanned = 0

        with self.vcd_path.open("rb") as fh:
            fh.seek(seek_offset)
            while True:
                raw = fh.readline()
                if not raw:
                    break
                bytes_scanned += len(raw)
                s = raw.decode("utf-8", errors="replace").strip()
                if not s:
                    continue
                if s.startswith("#"):
                    ticks = int(s[1:].strip())
                    next_time_ps = ticks * self.index.timescale_ps
                    if not captured_initial and next_time_ps >= start_time_ps:
                        initial_values = dict(state)
                        captured_initial = True
                    if next_time_ps > end_time_ps:
                        break
                    cur_time_ps = next_time_ps
                    continue
                if s.startswith("$"):
                    if s.startswith(("$dumpvars", "$dumpall", "$dumpon", "$dumpoff")):
                        in_dump_block = True
                    elif s.startswith("$end"):
                        in_dump_block = False
                        if not captured_initial and cur_time_ps >= start_time_ps:
                            initial_values = dict(state)
                            captured_initial = True
                    continue

                parsed_vc = _parse_value_change_token(s, self._code_to_var)
                if parsed_vc is None:
                    continue
                spec, val = parsed_vc
                if spec.signal_key not in target_set:
                    continue

                state[spec.signal_key] = val
                if in_dump_block:
                    if not captured_initial:
                        initial_values[spec.signal_key] = val
                    continue
                if cur_time_ps < start_time_ps:
                    continue
                if cur_time_ps <= end_time_ps:
                    if max_points is not None and len(transitions) >= max_points:
                        truncated = True
                        break
                    transitions.append(
                        VcdTransition(
                            time_ps=cur_time_ps,
                            signal_key=spec.signal_key,
                            value=val,
                            width=spec.width,
                        )
                    )

        if not captured_initial:
            initial_values = dict(state)

        return VcdWindowSlice(
            vcd_path=self.vcd_path,
            start_time_ps=start_time_ps,
            end_time_ps=end_time_ps,
            timescale_ps=self.index.timescale_ps,
            signals=target_signals,
            initial_values=initial_values,
            transitions=tuple(transitions),
            truncated=truncated,
            checkpoints_searched=pos + 1 if pos >= 0 else 0,
            bytes_scanned=bytes_scanned,
        )

    def get_signal_value_at(self, signal_key: str, time_ps: int) -> str:
        """Return exact resolved value of ``signal_key`` at ``time_ps``."""
        keys = self.resolve_signal_keys((signal_key,))
        if not keys:
            raise SimulationError(f"Signal '{signal_key}' not found in VCD '{self.vcd_path}'.", code="SIM-032")
        sl = self.slice_window(time_ps, time_ps, signals=(keys[0],))
        val = sl.initial_values.get(keys[0], "x")
        for tr in sl.transitions:
            if tr.signal_key == keys[0] and tr.time_ps <= time_ps:
                val = tr.value
        return val

    def find_transitions(
        self,
        signal_key: str,
        *,
        value: str | None = None,
        start_time_ps: int | None = None,
        end_time_ps: int | None = None,
    ) -> list[tuple[int, str]]:
        """Find timestamps where ``signal_key`` transitions (optionally filtered by target value)."""
        keys = self.resolve_signal_keys((signal_key,))
        if not keys:
            return []
        t0 = start_time_ps if start_time_ps is not None else self.index.min_time_ps
        t1 = end_time_ps if end_time_ps is not None else self.index.max_time_ps
        sl = self.slice_window(t0, t1, signals=(keys[0],))
        want = value.strip().lower() if value is not None else None
        out: list[tuple[int, str]] = []
        for tr in sl.transitions:
            if want is None or tr.value == want:
                out.append((tr.time_ps, tr.value))
        return out


def slice_vcd_window(
    vcd_path: str | Path,
    start_time_ps: int,
    end_time_ps: int,
    *,
    signals: Sequence[str] | None = None,
    max_points: int | None = None,
) -> VcdWindowSlice:
    """Convenience helper opening ``VcdIndexedReader`` and slicing ``[start_time_ps, end_time_ps]``."""
    return VcdIndexedReader(vcd_path).slice_window(
        start_time_ps,
        end_time_ps,
        signals=signals,
        max_points=max_points,
    )


def compare_vcd_files(
    left_vcd: str | Path,
    right_vcd: str | Path,
    *,
    signals: Sequence[str] | None = None,
    start_time_ps: int | None = None,
    end_time_ps: int | None = None,
    max_diffs: int = 100,
) -> VcdCompareReport:
    """Compare two ``.vcd`` traces across shared signals and return earliest divergences."""
    r_left = VcdIndexedReader(left_vcd)
    r_right = VcdIndexedReader(right_vcd)

    right_keys = set(r_right.resolve_signal_keys(signals))
    shared = tuple(k for k in r_left.resolve_signal_keys(signals) if k in right_keys)
    if not shared:
        return VcdCompareReport(matched=True, compared_signals=(), first_mismatch_time_ps=None, differences=())

    t0 = max(
        start_time_ps if start_time_ps is not None else min(r_left.index.min_time_ps, r_right.index.min_time_ps),
        0,
    )
    t1 = (
        end_time_ps
        if end_time_ps is not None
        else max(r_left.index.max_time_ps, r_right.index.max_time_ps)
    )
    sl_l = r_left.slice_window(t0, t1, signals=shared)
    sl_r = r_right.slice_window(t0, t1, signals=shared)

    l_by_t: dict[int, list[VcdTransition]] = {}
    r_by_t: dict[int, list[VcdTransition]] = {}
    for tr in sl_l.transitions:
        l_by_t.setdefault(tr.time_ps, []).append(tr)
    for tr in sl_r.transitions:
        r_by_t.setdefault(tr.time_ps, []).append(tr)

    state_l = dict(sl_l.initial_values)
    state_r = dict(sl_r.initial_values)
    diffs: list[VcdCompareDifference] = []

    all_times = sorted({t0, *l_by_t.keys(), *r_by_t.keys()})
    for t in all_times:
        changed: set[str] = set()
        if t == t0:
            changed.update(shared)
        for tr in l_by_t.get(t, ()):
            state_l[tr.signal_key] = tr.value
            changed.add(tr.signal_key)
        for tr in r_by_t.get(t, ()):
            state_r[tr.signal_key] = tr.value
            changed.add(tr.signal_key)
        for skey in sorted(changed):
            lv = state_l.get(skey, "x")
            rv = state_r.get(skey, "x")
            if lv != rv:
                diffs.append(VcdCompareDifference(time_ps=t, signal_key=skey, left_value=lv, right_value=rv))
                if len(diffs) >= max_diffs:
                    break
        if len(diffs) >= max_diffs:
            break

    return VcdCompareReport(
        matched=not diffs,
        compared_signals=shared,
        first_mismatch_time_ps=diffs[0].time_ps if diffs else None,
        differences=tuple(diffs),
    )


__all__ = [
    "TB_PHASE_CODES",
    "VcdCheckpoint",
    "VcdCompareDifference",
    "VcdCompareReport",
    "VcdIndex",
    "VcdIndexedReader",
    "VcdOptions",
    "VcdStreamingRecorder",
    "VcdTransition",
    "VcdVarSpec",
    "VcdWindowSlice",
    "VcdWriteStats",
    "build_vcd_index",
    "compare_vcd_files",
    "encode_vcd_id",
    "parse_vcd_timescale_ps",
    "slice_vcd_window",
]
