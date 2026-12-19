"""Native 4-state (0/1/X/Z) event-driven Verilog simulation kernel (Phase 65, M083).

Implements a standalone ``heapq`` discrete-event simulation kernel for gate-level
netlists (``DesignIR`` + ``CellLibraryRegistry``) and flattened ATPG models
(``FlatModel``) with zero external simulators:
- IEEE 1364 4-state algebra (``0``, ``1``, ``X``, ``Z``) and multi-driver / tri-state
  bus resolution (including ``BUS`` / ``ZHOLD`` keeper retention).
- Deterministic ``(time_ps, delta_rank, seq_id)`` priority queue supporting both
  inertial pulse rejection (``DelayMode.INERTIAL``) and transport propagation
  (``DelayMode.TRANSPORT``).
- Combinational, edge-triggered flip-flop (``DFF`` / ``SDFF``), level-sensitive latch
  (``DLAT``), and ``RAM`` primitives, plus direct compilation from hierarchical
  ``DesignIR`` + lowered ``CellDef`` models and ``FlatModel``.
- Procedural testbench stimulus and inspection hooks (``force``, ``release``,
  ``pulse``, ``measure``, ``expect``, ``wait_until``, ``wait_cycles``, watchers).

Strictly **Layer 2** (``agent_mama/sim/``): imports only Python stdlib,
Layer 0 (``agent_mama.errors``), and Layer 1 (``agent_mama.core``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import heapq
from typing import Any, Callable, Iterable, Mapping, Sequence

from agent_mama.core.cell_lowering import CellSubGraph, LoweredNode, lower_cell
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    CellDef,
    DesignIR,
    FlatGate,
    FlatModel,
    GateType,
    Instance,
    ModuleDef,
    PinDirection,
)
from agent_mama.errors import SimulationError, TessentCommandError

# Primitive name mapping for structural gate-level Verilog instantiations
_BUILTIN_GATE_MAP: dict[str, tuple[GateType, bool]] = {
    # name -> (GateType, invert_enable_for_tristate)
    "and": (GateType.AND, False),
    "nand": (GateType.NAND, False),
    "or": (GateType.OR, False),
    "nor": (GateType.NOR, False),
    "xor": (GateType.XOR, False),
    "xnor": (GateType.XNOR, False),
    "buf": (GateType.BUF, False),
    "not": (GateType.INV, False),
    "inv": (GateType.INV, False),
    "mux": (GateType.MUX, False),
    "mux2": (GateType.MUX, False),
    "bufif1": (GateType.TSD, False),
    "bufif0": (GateType.TSD, True),
    "tsd": (GateType.TSD, False),
    "dff": (GateType.DFF, False),
    "dlat": (GateType.DLAT, False),
    "tie0": (GateType.TIE0, False),
    "tie1": (GateType.TIE1, False),
    "tiex": (GateType.TIEX, False),
    "bus": (GateType.BUS, False),
    "zhold": (GateType.ZHOLD, False),
}

_COMBINATIONAL_GATE_TYPES: frozenset[GateType] = frozenset(
    {
        GateType.AND,
        GateType.NAND,
        GateType.OR,
        GateType.NOR,
        GateType.XOR,
        GateType.XNOR,
        GateType.INV,
        GateType.BUF,
        GateType.MUX,
        GateType.TSD,
        GateType.TIE0,
        GateType.TIE1,
        GateType.TIEX,
        GateType.PO,
    }
)


class Logic4(str, Enum):
    """IEEE 1364 4-state logic scalar."""

    ZERO = "0"
    ONE = "1"
    X = "X"
    Z = "Z"


class DelayMode(str, Enum):
    """Propagation delay scheduling discipline."""

    INERTIAL = "inertial"
    TRANSPORT = "transport"


@dataclass(frozen=True, slots=True)
class MeasureMismatch:
    """Recorded strobe expectation mismatch."""

    time_ps: int
    signal: str
    expected: str
    actual: str


@dataclass(frozen=True, slots=True)
class TimingCheckSpec:
    """Sequential ``$setup`` / ``$hold`` timing constraint attached to a ``SimNode``."""

    kind: str  # "SETUP" | "HOLD"
    limit_ps: int
    data_pin_name: str
    clock_pin_name: str
    watch_node_id: int
    watch_pin_idx: int
    target_node_id: int
    clock_edge: str = "posedge"  # "posedge" | "negedge" | "any"
    guard_pin: tuple[int, int, str] | None = None  # optional (node_id, pin_idx, req_val)


@dataclass(frozen=True, slots=True)
class TimingViolationRecord:
    """Recorded ``$setup`` / ``$hold`` violation detected during timing simulation."""

    kind: str  # "SETUP" | "HOLD"
    hier_instance: str
    node_name: str
    data_pin: str
    clock_pin: str
    observed_ps: int
    limit_ps: int
    time_ps: int

    def format_line(self) -> str:
        lbl = self.hier_instance or self.node_name
        return (
            f"// [SDF_TIMING] {self.kind} violation on '{lbl}' ({self.data_pin} vs {self.clock_pin}) "
            f"at {self.time_ps}ps: observed={self.observed_ps}ps < limit={self.limit_ps}ps"
        )


@dataclass(order=True, frozen=True, slots=True)
class SimEvent:
    """Single discrete transition event on the ``heapq`` priority time wheel."""

    time_ps: int
    delta_rank: int
    seq_id: int
    net_id: int = field(compare=False)
    driver_key: str = field(compare=False)
    new_value: str = field(compare=False)
    delay_mode: DelayMode = field(compare=False, default=DelayMode.INERTIAL)
    token: int = field(compare=False, default=0)
    target_node_id: int = field(compare=False, default=-1)
    target_pin_idx: int = field(compare=False, default=-1)


WatcherCallback = Callable[[str, str, str, int], None]


def normalize_logic4(value: str | int | Logic4 | None) -> str:
    """Normalize scalar value to ``'0'``, ``'1'``, ``'X'``, or ``'Z'``."""
    if value is None:
        return "X"
    if isinstance(value, Logic4):
        return value.value
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return "1" if value != 0 else "0"
    tok = str(value).strip().upper()
    if tok in ("0", "L"):
        return "0"
    if tok in ("1", "H"):
        return "1"
    if tok == "Z":
        return "Z"
    return "X"


def match_strobe(actual: str, expected: str) -> bool:
    """Compare 4-state vector ``actual`` against strobe pattern ``expected`` (``X`` masks)."""
    a = str(actual).strip().upper()
    e = str(expected).strip().upper()
    if len(a) != len(e):
        return False
    for ac, ec in zip(a, e):
        na = normalize_logic4(ac)
        if ec in ("X", "?"):
            continue
        ne = normalize_logic4(ec)
        if na != ne:
            return False
    return True


def resolve_drivers(
    driver_values: Iterable[str],
    *,
    prev_state: str = "X",
    is_bus_holder: bool = False,
) -> str:
    """Resolve multiple 4-state drivers onto a single net using IEEE 1364 rules.

    - ``Z`` yields to any driven strength.
    - Multiple uniform strong drivers (``0+0`` or ``1+1``) resolve to ``0``/``1``.
    - Opposing strong drivers (``0+1``) or any ``X`` resolve to ``X``.
    - All-``Z`` resolves to ``Z``, or retains ``prev_state`` when ``is_bus_holder=True``.
    """
    seen_zero = False
    seen_one = False
    for raw in driver_values:
        val = normalize_logic4(raw)
        if val == "X":
            return "X"
        if val == "0":
            seen_zero = True
        elif val == "1":
            seen_one = True
    if seen_zero and seen_one:
        return "X"
    if seen_zero:
        return "0"
    if seen_one:
        return "1"
    if is_bus_holder:
        return prev_state if prev_state in ("0", "1") else "X"
    return "Z"


def _invert4(val: str) -> str:
    if val == "0":
        return "1"
    if val == "1":
        return "0"
    return "X"


def _and4(vals: Sequence[str]) -> str:
    if not vals:
        return "X"
    if "0" in vals:
        return "0"
    if all(v == "1" for v in vals):
        return "1"
    return "X"


def _or4(vals: Sequence[str]) -> str:
    if not vals:
        return "X"
    if "1" in vals:
        return "1"
    if all(v == "0" for v in vals):
        return "0"
    return "X"


def _xor4(vals: Sequence[str]) -> str:
    if not vals:
        return "X"
    ones = 0
    for v in vals:
        if v not in ("0", "1"):
            return "X"
        if v == "1":
            ones += 1
    return "1" if (ones & 1) else "0"


def eval_combinational_gate(
    gate_type: GateType,
    inputs: Sequence[str],
    *,
    prev_state: str = "X",
) -> str:
    """Evaluate a combinational or tri-state ``GateType`` in IEEE 4-state logic."""
    ins = [normalize_logic4(v) for v in inputs]
    if gate_type == GateType.TIE0:
        return "0"
    if gate_type == GateType.TIE1:
        return "1"
    if gate_type == GateType.TIEX:
        return "X"
    if gate_type == GateType.BUF:
        v = ins[0] if ins else "X"
        return v if v in ("0", "1") else "X"
    if gate_type == GateType.PO:
        return ins[0] if ins else "X"
    if gate_type == GateType.INV:
        return _invert4(ins[0] if ins else "X")
    if gate_type == GateType.AND:
        return _and4(ins)
    if gate_type == GateType.NAND:
        return _invert4(_and4(ins))
    if gate_type == GateType.OR:
        return _or4(ins)
    if gate_type == GateType.NOR:
        return _invert4(_or4(ins))
    if gate_type == GateType.XOR:
        return _xor4(ins)
    if gate_type == GateType.XNOR:
        return _invert4(_xor4(ins))
    if gate_type == GateType.MUX:
        if len(ins) < 3:
            return "X"
        sel, d0, d1 = ins[0], ins[1], ins[2]
        if sel == "0":
            return d0 if d0 in ("0", "1") else "X"
        if sel == "1":
            return d1 if d1 in ("0", "1") else "X"
        return d0 if (d0 == d1 and d0 in ("0", "1")) else "X"
    if gate_type == GateType.TSD:
        data = ins[0] if len(ins) >= 1 else "X"
        oe = ins[1] if len(ins) >= 2 else "1"
        if oe == "0":
            return "Z"
        if oe == "1":
            return data if data in ("0", "1") else "X"
        return "X"
    if gate_type == GateType.BUS:
        return resolve_drivers(ins, is_bus_holder=False)
    if gate_type == GateType.ZHOLD:
        return resolve_drivers(ins, prev_state=prev_state, is_bus_holder=True)
    return "X"


@dataclass(slots=True)
class SimNet:
    """Simulated net supporting multi-driver resolution, forcing, and watchers."""

    net_id: int
    name: str
    aliases: list[str] = field(default_factory=list)
    value: str = "X"
    drivers: dict[str, str] = field(default_factory=dict)
    forced_value: str | None = None
    is_bus_holder: bool = False
    wire_delay_ps: int = 0
    delay_mode: DelayMode = DelayMode.INERTIAL
    fanout_nodes: list[int] = field(default_factory=list)
    is_pi: bool = False
    is_po: bool = False


@dataclass(slots=True)
class SimNode:
    """Simulated structural/sequential primitive node."""

    node_id: int
    name: str
    gate_type: GateType
    input_net_ids: tuple[int, ...] = ()
    output_net_id: int | None = None
    driver_key: str = ""
    prop_delay_ps: int = 10
    rise_delay_ps: int | None = None
    fall_delay_ps: int | None = None
    delay_mode: DelayMode = DelayMode.INERTIAL
    clock_polarity: int = 1  # +1 posedge / active-high, -1 negedge / active-low
    init_val: str = "X"
    hier_instance: str = ""
    cell_name: str = ""
    # Sequential / memory internal state
    seq_state: str = "X"
    prev_clock: str = "X"
    ram_words: dict[int, int] = field(default_factory=dict)
    # Phase 68 SDF back-annotation & timing checks
    pin_delays_ps: dict[int, int] = field(default_factory=dict)
    pin_shadow_vals: dict[int, str] = field(default_factory=dict)
    last_input_change_ps: dict[int, int] = field(default_factory=dict)
    last_clk_edge_ps: int | None = None
    timing_checks: list[TimingCheckSpec] = field(default_factory=list)
    hold_subscribers: list[TimingCheckSpec] = field(default_factory=list)


class SimCircuit:
    """Compiled structural network ready for ``EventSimulationKernel``."""

    def __init__(self, name: str = "design") -> None:
        self.name = name
        self.nets: list[SimNet] = []
        self.nodes: list[SimNode] = []
        self.name_to_net_id: dict[str, int] = {}
        self.node_name_to_id: dict[str, int] = {}
        self.pi_nets: list[int] = []
        self.po_nets: list[int] = []

    def add_net(
        self,
        name: str,
        *,
        aliases: Sequence[str] = (),
        is_bus_holder: bool = False,
        wire_delay_ps: int = 0,
        is_pi: bool = False,
        is_po: bool = False,
    ) -> int:
        if name in self.name_to_net_id:
            nid = self.name_to_net_id[name]
            net = self.nets[nid]
            net.is_bus_holder = net.is_bus_holder or is_bus_holder
            net.is_pi = net.is_pi or is_pi
            net.is_po = net.is_po or is_po
            for al in aliases:
                if al and al not in self.name_to_net_id:
                    self.name_to_net_id[al] = nid
                    net.aliases.append(al)
            return nid

        nid = len(self.nets)
        net = SimNet(
            net_id=nid,
            name=name,
            aliases=list(aliases),
            is_bus_holder=is_bus_holder,
            wire_delay_ps=wire_delay_ps,
            is_pi=is_pi,
            is_po=is_po,
        )
        self.nets.append(net)
        self.name_to_net_id[name] = nid
        for al in aliases:
            if al and al not in self.name_to_net_id:
                self.name_to_net_id[al] = nid
        if is_pi and nid not in self.pi_nets:
            self.pi_nets.append(nid)
        if is_po and nid not in self.po_nets:
            self.po_nets.append(nid)
        return nid

    def alias_net(self, net_id: int, alias: str) -> None:
        if not alias:
            return
        net = self.nets[net_id]
        if alias not in self.name_to_net_id:
            self.name_to_net_id[alias] = net_id
            net.aliases.append(alias)

    def add_node(
        self,
        name: str,
        gate_type: GateType,
        *,
        input_net_ids: Sequence[int] = (),
        output_net_id: int | None = None,
        prop_delay_ps: int = 10,
        delay_mode: DelayMode = DelayMode.INERTIAL,
        clock_polarity: int = 1,
        init_val: str = "X",
        hier_instance: str = "",
        cell_name: str = "",
    ) -> int:
        node_id = len(self.nodes)
        norm_pol = -1 if clock_polarity < 0 else 1
        norm_init = normalize_logic4(init_val) if init_val in ("0", "1") else "X"
        node = SimNode(
            node_id=node_id,
            name=name,
            gate_type=gate_type,
            input_net_ids=tuple(input_net_ids),
            output_net_id=output_net_id,
            driver_key=f"n{node_id}:{name}",
            prop_delay_ps=max(0, int(prop_delay_ps)),
            delay_mode=delay_mode,
            clock_polarity=norm_pol,
            init_val=norm_init,
            hier_instance=hier_instance,
            cell_name=cell_name,
            seq_state=norm_init,
        )
        self.nodes.append(node)
        self.node_name_to_id[name] = node_id
        for in_id in node.input_net_ids:
            if node_id not in self.nets[in_id].fanout_nodes:
                self.nets[in_id].fanout_nodes.append(node_id)
        return node_id

    def resolve_net_id(self, target: str | int) -> int:
        if isinstance(target, int):
            if 0 <= target < len(self.nets):
                return target
            raise SimulationError(f"Unknown net id {target}.", code="SIM-001")
        key = str(target).strip()
        if key in self.name_to_net_id:
            return self.name_to_net_id[key]
        # Fallback match stripping leading slashes or checking leaf suffix uniquely
        stripped = key.lstrip("/")
        if stripped in self.name_to_net_id:
            return self.name_to_net_id[stripped]
        matches = [nid for nm, nid in self.name_to_net_id.items() if nm.endswith("/" + stripped)]
        uniq = sorted(set(matches))
        if len(uniq) == 1:
            return uniq[0]
        raise SimulationError(
            f"Signal '{target}' not found in compiled simulation circuit '{self.name}'.",
            code="SIM-001",
        )


def compile_flat_model(
    flat_model: FlatModel,
    *,
    default_gate_delay_ps: int = 10,
    default_seq_delay_ps: int = 20,
) -> SimCircuit:
    """Compile a Layer 1 ``FlatModel`` into an executable ``SimCircuit``."""
    circ = SimCircuit(name=flat_model.design_name)
    pi_set = set(flat_model.pi_ids)
    po_set = set(flat_model.po_ids)

    gate_to_net: dict[int, int] = {}
    for gate in flat_model.gates:
        aliases: list[str] = []
        if gate.hier_pin:
            aliases.append(gate.hier_pin)
        nid = circ.add_net(
            gate.name,
            aliases=aliases,
            is_bus_holder=(gate.gate_type == GateType.ZHOLD),
            is_pi=(gate.gate_id in pi_set or gate.gate_type == GateType.PI),
            is_po=(gate.gate_id in po_set or gate.gate_type == GateType.PO),
        )
        gate_to_net[gate.gate_id] = nid

    for gate in flat_model.gates:
        if gate.gate_type == GateType.PI:
            continue
        in_nets = tuple(gate_to_net[fi] for fi in gate.fanins)
        out_net = gate_to_net[gate.gate_id]
        is_alias_buf = gate.gate_type == GateType.BUF and "/__in_" in gate.name
        is_seq = gate.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM)
        delay = (
            default_seq_delay_ps
            if is_seq
            else (
                0
                if (is_alias_buf or gate.gate_type in (GateType.PO, GateType.TIE0, GateType.TIE1, GateType.TIEX))
                else default_gate_delay_ps
            )
        )
        cpol = gate.clock_polarity if gate.clock_polarity != 0 else 1
        if gate.gate_type == GateType.DLAT and (gate.cell_name or "").upper() in ("GEN_LOCKUP_L", "LOCKUP_LATCH"):
            cpol = -1
        circ.add_node(
            name=f"g{gate.gate_id}_{gate.name}",
            gate_type=gate.gate_type,
            input_net_ids=in_nets,
            output_net_id=out_net,
            prop_delay_ps=delay,
            clock_polarity=cpol,
            init_val=gate.init_val,
            hier_instance=gate.hier_instance or "",
            cell_name=gate.cell_name or "",
        )

    return circ


class _NetUnion:
    """Disjoint-set union merging alias/port nets into shared multi-driver ``SimNet`` objects."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}
        self.names: dict[str, list[str]] = {}
        self.is_pi: set[str] = set()
        self.is_po: set[str] = set()
        self.is_bus: set[str] = set()

    def ensure(self, key: str) -> str:
        if key not in self.parent:
            self.parent[key] = key
            self.names[key] = [key]
        return key

    def find(self, key: str) -> str:
        self.ensure(key)
        root = key
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[key] != root:
            nxt = self.parent[key]
            self.parent[key] = root
            key = nxt
        return root

    def union(self, a: str, b: str) -> str:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return ra
        # Prefer shorter / top-level canonical names as root
        if len(rb) < len(ra):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.names[ra].extend(self.names.pop(rb, ()))
        if rb in self.is_pi:
            self.is_pi.add(ra)
        if rb in self.is_po:
            self.is_po.add(ra)
        if rb in self.is_bus:
            self.is_bus.add(ra)
        return ra


@dataclass(slots=True)
class _PendingNodeSpec:
    name: str
    gate_type: GateType
    input_keys: tuple[str, ...]
    output_key: str | None
    prop_delay_ps: int
    clock_polarity: int
    init_val: str
    hier_instance: str
    cell_name: str


def _extract_port_token(raw_expr: Any) -> str:
    """Extract scalar net/bit name or constant value from ``BitRef``, tuple, or string."""
    item = raw_expr
    if isinstance(item, (tuple, list)) and len(item) >= 1:
        item = item[0]
    cval = getattr(item, "const_val", None)
    if cval is not None:
        return str(cval).strip()
    nname = getattr(item, "net_name", None)
    if nname is not None:
        bit = getattr(item, "bit", None)
        return f"{nname}[{bit}]" if bit is not None else str(nname)
    return str(item).strip()


def _parse_inst_port_ref(raw_expr: Any, scope: str, unions: _NetUnion) -> str:
    tok = _extract_port_token(raw_expr)
    if tok in ("1'b0", "0", "'0"):
        key = "__const_0__"
        unions.ensure(key)
        return key
    if tok in ("1'b1", "1", "'1"):
        key = "__const_1__"
        unions.ensure(key)
        return key
    if tok in ("1'bx", "1'bX", "X", "x", "'x", "'X"):
        key = "__const_x__"
        unions.ensure(key)
        return key
    if tok in ("1'bz", "1'bZ", "Z", "z", "'z", "'Z"):
        key = "__const_z__"
        unions.ensure(key)
        return key
    full = tok if not scope else f"{scope}/{tok}"
    unions.ensure(full)
    return full


def _instantiate_lowered_cell_into_specs(
    subgraph: CellSubGraph,
    cell: CellDef | None,
    inst: Instance,
    scope: str,
    unions: _NetUnion,
    pending_nodes: list[_PendingNodeSpec],
    *,
    default_gate_delay_ps: int,
    default_seq_delay_ps: int,
) -> None:
    inst_prefix = inst.name if not scope else f"{scope}/{inst.name}"
    conns: dict[str, Any] = {str(k): v for k, v in inst.connections.items()}

    # Bind external pin connections to net keys
    pin_keys: dict[str, str] = {}
    if cell is not None:
        ordered_pins = list(cell.pins.keys())
    else:
        ordered_pins = list(conns.keys())

    # Map ordered positional connections ($0, $1, ...) if used by parser
    for p_idx, pname in enumerate(ordered_pins):
        expr = conns.get(pname) or conns.get(f"${p_idx}")
        if expr is not None:
            pin_keys[pname] = _parse_inst_port_ref(expr, scope, unions)
    for k, expr in conns.items():
        if k not in pin_keys and not k.startswith("$"):
            pin_keys[k] = _parse_inst_port_ref(expr, scope, unions)

    local_keys: dict[int, str] = {}
    for pname, lid in subgraph.input_nodes.items():
        if pname in pin_keys:
            local_keys[lid] = pin_keys[pname]
        else:
            missing_k = f"{inst_prefix}/__float_{pname}"
            unions.ensure(missing_k)
            local_keys[lid] = missing_k

    rev_outs = {lid: pname for pname, lid in subgraph.output_nodes.items()}
    for node in subgraph.nodes:
        if node.gate_type == GateType.PI:
            continue
        if node.gate_type == GateType.PO:
            out_pname = rev_outs.get(node.node_id, node.name)
            ext_key = pin_keys.get(out_pname)
            if node.fanins and ext_key is not None:
                # Re-point driver of src node directly onto ext_key (shared net preserves tri-state!)
                src_lid = node.fanins[0]
                old_src_key = local_keys.get(src_lid)
                if old_src_key is not None and old_src_key.startswith(f"{inst_prefix}/__n"):
                    for pn in reversed(pending_nodes):
                        if pn.output_key == old_src_key:
                            pn.output_key = ext_key
                            break
                    unions.union(old_src_key, ext_key)
                else:
                    pending_nodes.append(
                        _PendingNodeSpec(
                            name=f"{inst_prefix}/__po_{out_pname}",
                            gate_type=GateType.BUF,
                            input_keys=(local_keys[src_lid],),
                            output_key=ext_key,
                            prop_delay_ps=0,
                            clock_polarity=1,
                            init_val="X",
                            hier_instance=inst_prefix,
                            cell_name=inst.cell_or_module,
                        )
                    )
            continue

        in_ks = tuple(local_keys[fi] for fi in node.fanins)
        out_k = f"{inst_prefix}/__n{node.node_id}_{node.name}"
        unions.ensure(out_k)
        local_keys[node.node_id] = out_k
        is_seq = node.gate_type in (GateType.DFF, GateType.DLAT, GateType.RAM)
        delay = (
            default_seq_delay_ps
            if is_seq
            else (0 if node.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX) else default_gate_delay_ps)
        )
        cpol = node.clock_polarity
        if node.gate_type == GateType.DLAT and cell is not None:
            cname_up = cell.name.upper()
            if cname_up in ("GEN_LOCKUP_L", "LOCKUP_LATCH") or any(
                pr.get("op") == "_dlat" and len(pr.get("args", ())) >= 3 and str(pr["args"][2]).strip().startswith(("!", "~"))
                for pr in getattr(cell, "primitives", ())
            ):
                cpol = -1
        pending_nodes.append(
            _PendingNodeSpec(
                name=f"{inst_prefix}/{node.name}",
                gate_type=node.gate_type,
                input_keys=in_ks,
                output_key=out_k,
                prop_delay_ps=delay,
                clock_polarity=cpol,
                init_val=node.init_val,
                hier_instance=inst_prefix,
                cell_name=inst.cell_or_module,
            )
        )


def _instantiate_builtin_primitive_into_specs(
    inst: Instance,
    scope: str,
    unions: _NetUnion,
    pending_nodes: list[_PendingNodeSpec],
    *,
    default_gate_delay_ps: int,
    default_seq_delay_ps: int,
) -> None:
    prim_name = inst.cell_or_module.strip().lower()
    gtype, inv_oe = _BUILTIN_GATE_MAP[prim_name]
    inst_prefix = inst.name if not scope else f"{scope}/{inst.name}"
    conns = inst.connections

    if "$0" in conns:
        ordered = [conns[f"${i}"] for i in range(len(conns)) if f"${i}" in conns]
        out_key = _parse_inst_port_ref(ordered[0], scope, unions)
        in_keys = [_parse_inst_port_ref(e, scope, unions) for e in ordered[1:]]
    else:
        out_expr = conns.get("Y") or conns.get("Q") or conns.get("Z") or next(iter(conns.values()))
        out_key = _parse_inst_port_ref(out_expr, scope, unions)
        in_keys = [
            _parse_inst_port_ref(e, scope, unions)
            for k, e in conns.items()
            if k not in ("Y", "Q", "Z")
        ]

    if inv_oe and len(in_keys) >= 2:
        # Active-low enable (bufif0): insert inverter before TSD enable
        inv_key = f"{inst_prefix}/__oe_inv"
        unions.ensure(inv_key)
        pending_nodes.append(
            _PendingNodeSpec(
                name=f"{inst_prefix}/__oe_inv_gate",
                gate_type=GateType.INV,
                input_keys=(in_keys[1],),
                output_key=inv_key,
                prop_delay_ps=0,
                clock_polarity=1,
                init_val="X",
                hier_instance=inst_prefix,
                cell_name=prim_name,
            )
        )
        in_keys[1] = inv_key

    is_seq = gtype in (GateType.DFF, GateType.DLAT, GateType.RAM)
    pending_nodes.append(
        _PendingNodeSpec(
            name=inst_prefix,
            gate_type=gtype,
            input_keys=tuple(in_keys),
            output_key=out_key,
            prop_delay_ps=default_seq_delay_ps if is_seq else default_gate_delay_ps,
            clock_polarity=1,
            init_val="X",
            hier_instance=inst_prefix,
            cell_name=inst.cell_or_module,
        )
    )


def compile_design(
    design: DesignIR,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    top_module: str | None = None,
    default_gate_delay_ps: int = 10,
    default_seq_delay_ps: int = 20,
) -> SimCircuit:
    """Compile a hierarchical gate-level ``DesignIR`` + ``CellLibraryRegistry`` into ``SimCircuit``.

    Preserves shared multi-driver nets (tri-state buses / keepers) and lowers
    arbitrary library cells cleanly using ``agent_mama.core.cell_lowering.lower_cell``.
    """
    top_name = top_module or design.top_module
    if not top_name or top_name not in design.modules:
        raise SimulationError(
            f"Top module '{top_name}' not found in DesignIR.",
            code="SIM-002",
        )

    unions = _NetUnion()
    pending_nodes: list[_PendingNodeSpec] = []
    sub_cache: dict[str, CellSubGraph] = {}

    def _visit_module(mod: ModuleDef, scope: str, port_bindings: Mapping[str, str] | None = None) -> None:
        ports_iter = mod.ports.values() if isinstance(mod.ports, Mapping) else mod.ports
        for port in ports_iter:
            pkey = port.name if not scope else f"{scope}/{port.name}"
            unions.ensure(pkey)
            if port_bindings is None:
                if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
                    unions.is_pi.add(unions.find(pkey))
                if port.direction in (PinDirection.OUTPUT, PinDirection.INOUT):
                    unions.is_po.add(unions.find(pkey))
                if port.direction == PinDirection.INOUT:
                    unions.is_bus.add(unions.find(pkey))
            elif port.name in port_bindings:
                unions.union(port_bindings[port.name], pkey)

        for nname in mod.nets:
            nkey = nname if not scope else f"{scope}/{nname}"
            unions.ensure(nkey)

        # Connect module-level continuous assigns if recorded in net/attributes
        for assign_lhs, assign_rhs in mod.attributes.get("continuous_assigns", ()):
            lhs_k = _parse_inst_port_ref(assign_lhs, scope, unions)
            rhs_k = _parse_inst_port_ref(assign_rhs, scope, unions)
            pending_nodes.append(
                _PendingNodeSpec(
                    name=f"{scope or mod.name}/__assign_{lhs_k}",
                    gate_type=GateType.BUF,
                    input_keys=(rhs_k,),
                    output_key=lhs_k,
                    prop_delay_ps=0,
                    clock_polarity=1,
                    init_val="X",
                    hier_instance=scope,
                    cell_name="assign",
                )
            )

        for inst in mod.instances.values():
            sub_mod = design.modules.get(inst.cell_or_module)
            if sub_mod is not None and not inst.is_leaf_cell:
                child_scope = inst.name if not scope else f"{scope}/{inst.name}"
                bindings: dict[str, str] = {}
                conns = inst.connections
                sub_ports = sub_mod.ports.values() if isinstance(sub_mod.ports, Mapping) else sub_mod.ports
                for p_idx, p in enumerate(sub_ports):
                    expr = conns.get(p.name) or conns.get(f"${p_idx}")
                    if expr is not None:
                        bindings[p.name] = _parse_inst_port_ref(expr, scope, unions)
                _visit_module(sub_mod, child_scope, bindings)
                continue

            cell_def = cell_registry.get_cell(inst.cell_or_module) if cell_registry is not None else None
            if cell_def is not None:
                sg = sub_cache.get(cell_def.name)
                if sg is None:
                    sg = lower_cell(cell_def)
                    sub_cache[cell_def.name] = sg
                _instantiate_lowered_cell_into_specs(
                    sg,
                    cell_def,
                    inst,
                    scope,
                    unions,
                    pending_nodes,
                    default_gate_delay_ps=default_gate_delay_ps,
                    default_seq_delay_ps=default_seq_delay_ps,
                )
                continue

            prim_key = inst.cell_or_module.strip().lower()
            if prim_key in _BUILTIN_GATE_MAP:
                _instantiate_builtin_primitive_into_specs(
                    inst,
                    scope,
                    unions,
                    pending_nodes,
                    default_gate_delay_ps=default_gate_delay_ps,
                    default_seq_delay_ps=default_seq_delay_ps,
                )
                continue

            raise SimulationError(
                f"Unresolved cell/module '{inst.cell_or_module}' at instance '{scope}/{inst.name}'.",
                code="SIM-003",
            )

    _visit_module(design.modules[top_name], "")

    circ = SimCircuit(name=top_name)
    root_to_nid: dict[str, int] = {}

    for root in list(unions.names.keys()):
        all_names = unions.names[root]
        r_can = unions.find(root)
        nid = circ.add_net(
            root,
            aliases=[n for n in all_names if n != root],
            is_bus_holder=(r_can in unions.is_bus),
            is_pi=(r_can in unions.is_pi),
            is_po=(r_can in unions.is_po),
        )
        root_to_nid[r_can] = nid

    # Wire built-in constant generators if referenced
    const_map = {
        "__const_0__": GateType.TIE0,
        "__const_1__": GateType.TIE1,
        "__const_x__": GateType.TIEX,
    }
    for ckey, cgtype in const_map.items():
        if ckey in unions.parent:
            cid = root_to_nid[unions.find(ckey)]
            circ.add_node(ckey, cgtype, output_net_id=cid, prop_delay_ps=0)
    if "__const_z__" in unions.parent:
        zid = root_to_nid[unions.find("__const_z__")]
        circ.nets[zid].is_bus_holder = True
        circ.nets[zid].value = "Z"

    for pn in pending_nodes:
        in_nids = tuple(root_to_nid[unions.find(k)] for k in pn.input_keys)
        out_nid = root_to_nid[unions.find(pn.output_key)] if pn.output_key is not None else None
        circ.add_node(
            name=pn.name,
            gate_type=pn.gate_type,
            input_net_ids=in_nids,
            output_net_id=out_nid,
            prop_delay_ps=pn.prop_delay_ps,
            clock_polarity=pn.clock_polarity,
            init_val=pn.init_val,
            hier_instance=pn.hier_instance,
            cell_name=pn.cell_name,
        )

    return circ


class EventSimulationKernel:
    """Standalone ``heapq`` 4-state event-driven Verilog simulation kernel (Phase 65)."""

    def __init__(
        self,
        circuit: SimCircuit,
        *,
        max_delta_cycles: int = 10_000,
    ) -> None:
        self.circuit = circuit
        self.max_delta_cycles = max_delta_cycles
        self.now_ps: int = 0
        self._heap: list[SimEvent] = []
        self._seq_counter: int = 0
        self._delta_cycle: int = 0
        self._active_tokens: dict[tuple[int, str], int] = {}
        self._pin_tokens: dict[tuple[int, int], int] = {}
        self._watchers: dict[int, list[WatcherCallback]] = {}
        self.mismatches: list[MeasureMismatch] = []
        self.timing_violations: list[TimingViolationRecord] = []
        self.enable_timing_checks: bool = True
        self._initialized: bool = False
        self.events_processed: int = 0
        self.initialize()

    @classmethod
    def from_flat_model(
        cls,
        flat_model: FlatModel,
        *,
        default_gate_delay_ps: int = 10,
        default_seq_delay_ps: int = 20,
    ) -> EventSimulationKernel:
        return cls(
            compile_flat_model(
                flat_model,
                default_gate_delay_ps=default_gate_delay_ps,
                default_seq_delay_ps=default_seq_delay_ps,
            )
        )

    @classmethod
    def from_design(
        cls,
        design: DesignIR,
        *,
        cell_registry: CellLibraryRegistry | None = None,
        top_module: str | None = None,
        default_gate_delay_ps: int = 10,
        default_seq_delay_ps: int = 20,
    ) -> EventSimulationKernel:
        return cls(
            compile_design(
                design,
                cell_registry=cell_registry,
                top_module=top_module,
                default_gate_delay_ps=default_gate_delay_ps,
                default_seq_delay_ps=default_seq_delay_ps,
            )
        )

    def initialize(self) -> None:
        """Reset simulation time, queues, and settle initial ties/constants at t=0."""
        self.now_ps = 0
        self._heap.clear()
        self._seq_counter = 0
        self._delta_cycle = 0
        self._active_tokens.clear()
        self._pin_tokens.clear()
        self.mismatches.clear()
        self.timing_violations.clear()
        self.events_processed = 0
        self._initialized = False

        for net in self.circuit.nets:
            net.drivers.clear()
            net.forced_value = None
            net.value = "Z" if net.name == "__const_z__" else "X"
        for node in self.circuit.nodes:
            node.seq_state = node.init_val
            node.prev_clock = "X"
            node.ram_words.clear()
            node.pin_shadow_vals.clear()
            node.last_input_change_ps.clear()
            node.last_clk_edge_ps = None

        # Schedule constant ties and initial node evaluations cleanly
        for node in self.circuit.nodes:
            if node.gate_type in (GateType.TIE0, GateType.TIE1, GateType.TIEX):
                self._evaluate_node(node, allow_seq=False, delta_only=True)
            elif node.gate_type in (GateType.DFF, GateType.DLAT) and node.init_val in ("0", "1"):
                if node.output_net_id is not None:
                    self._schedule_driver(
                        node.output_net_id,
                        node.driver_key,
                        node.init_val,
                        delay_ps=0,
                        delay_mode=DelayMode.INERTIAL,
                    )
        self.run_deltas()
        self._initialized = True

    # ------------------------------------------------------------------
    # Back-annotation & Observation Hooks (Phases 67/68/69 Ready)
    # ------------------------------------------------------------------

    def set_node_delay(
        self,
        node_name: str,
        delay_ps: int,
        *,
        rise_delay_ps: int | None = None,
        fall_delay_ps: int | None = None,
        delay_mode: DelayMode | None = None,
    ) -> None:
        nid = self.circuit.node_name_to_id.get(node_name)
        if nid is None:
            raise SimulationError(f"Simulation node '{node_name}' not found.", code="SIM-001")
        node = self.circuit.nodes[nid]
        node.prop_delay_ps = max(0, int(delay_ps))
        if rise_delay_ps is not None:
            node.rise_delay_ps = max(0, int(rise_delay_ps))
        if fall_delay_ps is not None:
            node.fall_delay_ps = max(0, int(fall_delay_ps))
        if delay_mode is not None:
            node.delay_mode = delay_mode

    def set_pin_delay(self, node_id: int, pin_idx: int, delay_ps: int) -> None:
        """Annotate interconnect arrival delay (ps) onto ``node_id`` input ``pin_idx``."""
        if not (0 <= node_id < len(self.circuit.nodes)):
            raise SimulationError(f"Unknown simulation node id {node_id}.", code="SIM-001")
        node = self.circuit.nodes[node_id]
        if pin_idx < 0 or pin_idx >= len(node.input_net_ids):
            return
        d = max(0, int(delay_ps))
        if d > 0:
            node.pin_delays_ps[pin_idx] = d
        else:
            node.pin_delays_ps.pop(pin_idx, None)

    def add_timing_check(self, spec: TimingCheckSpec) -> None:
        """Register a ``$setup`` or ``$hold`` timing check onto target/watch nodes."""
        if not (0 <= spec.target_node_id < len(self.circuit.nodes)):
            return
        if not (0 <= spec.watch_node_id < len(self.circuit.nodes)):
            return
        tgt = self.circuit.nodes[spec.target_node_id]
        watch = self.circuit.nodes[spec.watch_node_id]
        if spec.kind.upper() == "SETUP":
            tgt.timing_checks.append(spec)
        elif spec.kind.upper() == "HOLD":
            watch.hold_subscribers.append(spec)

    def set_net_delay(
        self,
        target: str | int,
        wire_delay_ps: int,
        *,
        delay_mode: DelayMode | None = None,
    ) -> None:
        nid = self.circuit.resolve_net_id(target)
        net = self.circuit.nets[nid]
        net.wire_delay_ps = max(0, int(wire_delay_ps))
        if delay_mode is not None:
            net.delay_mode = delay_mode

    def add_watcher(self, target: str | int, callback: WatcherCallback) -> None:
        nid = self.circuit.resolve_net_id(target)
        self._watchers.setdefault(nid, []).append(callback)

    def remove_watcher(self, target: str | int, callback: WatcherCallback) -> None:
        nid = self.circuit.resolve_net_id(target)
        cbs = self._watchers.get(nid)
        if cbs and callback in cbs:
            cbs.remove(callback)

    # ------------------------------------------------------------------
    # Procedural Stimulus API (drive, force, release, pulse, measure, wait)
    # ------------------------------------------------------------------

    def drive(
        self,
        target: str | int,
        value: str | int | Logic4,
        *,
        delay_ps: int = 0,
        transport: bool = False,
        driver_key: str = "__tb__",
    ) -> None:
        """Schedule or immediately apply a testbench driver update on ``target``."""
        nid = self.circuit.resolve_net_id(target)
        val = normalize_logic4(value)
        mode = DelayMode.TRANSPORT if transport else DelayMode.INERTIAL
        self._schedule_driver(nid, driver_key, val, delay_ps=delay_ps, delay_mode=mode)
        if delay_ps == 0:
            self.run_deltas()

    def set_pi(self, target: str | int, value: str | int | Logic4) -> None:
        """Drive a primary input / port immediately in the current delta."""
        self.drive(target, value, delay_ps=0, driver_key="__tb__")

    def force(self, target: str | int, value: str | int | Logic4) -> None:
        """Immediately force ``target`` to ``value``, overriding all drivers."""
        nid = self.circuit.resolve_net_id(target)
        net = self.circuit.nets[nid]
        val = normalize_logic4(value)
        net.forced_value = val
        self._commit_net_resolution(net)
        self.run_deltas()

    def release(self, target: str | int) -> None:
        """Release procedural ``force`` on ``target`` and restore resolved drivers."""
        nid = self.circuit.resolve_net_id(target)
        net = self.circuit.nets[nid]
        net.forced_value = None
        self._commit_net_resolution(net)
        self.run_deltas()

    def preload_dff(
        self,
        node_id: int,
        value: str | int | Logic4,
        *,
        prev_clock: str | None = None,
    ) -> None:
        """Deposit a parallel scan-load state onto sequential ``DFF`` node ``node_id``."""
        if not (0 <= node_id < len(self.circuit.nodes)):
            raise SimulationError(f"Unknown simulation node id {node_id}.", code="SIM-001")
        node = self.circuit.nodes[node_id]
        val = normalize_logic4(value)
        node.seq_state = val
        if prev_clock is not None:
            node.prev_clock = normalize_logic4(prev_clock)
        if node.output_net_id is not None:
            net = self.circuit.nets[node.output_net_id]
            key = (net.net_id, node.driver_key)
            self._active_tokens[key] = self._active_tokens.get(key, 0) + 1
            net.drivers[node.driver_key] = val
            self._commit_net_resolution(net)
            self.run_deltas()

    def read_dff(self, node_id: int) -> str:
        """Return current 4-state latched value on sequential node ``node_id``."""
        if not (0 <= node_id < len(self.circuit.nodes)):
            raise SimulationError(f"Unknown simulation node id {node_id}.", code="SIM-001")
        return self.circuit.nodes[node_id].seq_state

    def pulse(
        self,
        target: str | int,
        start_val: str | int | Logic4,
        pulse_val: str | int | Logic4,
        end_val: str | int | Logic4,
        *,
        start_delay_ps: int = 0,
        width_ps: int = 50,
        transport: bool = True,
        driver_key: str = "__tb__",
    ) -> None:
        """Schedule a clean deterministic pulse waveform on ``target``."""
        nid = self.circuit.resolve_net_id(target)
        mode = DelayMode.TRANSPORT if transport else DelayMode.INERTIAL
        d_start = max(0, int(start_delay_ps))
        d_width = max(1, int(width_ps))
        if d_start > 0:
            self._schedule_driver(
                nid,
                driver_key,
                normalize_logic4(start_val),
                delay_ps=0,
                delay_mode=mode,
            )
            self.run_deltas()
        self._schedule_driver(
            nid,
            driver_key,
            normalize_logic4(pulse_val),
            delay_ps=d_start,
            delay_mode=mode,
        )
        self._schedule_driver(
            nid,
            driver_key,
            normalize_logic4(end_val),
            delay_ps=d_start + d_width,
            delay_mode=mode,
        )
        if d_start == 0:
            self.run_deltas()

    def measure(self, target: str | int) -> str:
        """Return current 4-state scalar value (``'0'|'1'|'X'|'Z'``) of ``target``."""
        nid = self.circuit.resolve_net_id(target)
        return self.circuit.nets[nid].value

    def measure_vector(self, targets: Sequence[str | int]) -> str:
        """Measure ordered vector of nets concatenated MSB..LSB string."""
        return "".join(self.measure(t) for t in targets)

    def expect(self, target: str | int, expected: str, *, raise_on_mismatch: bool = False) -> bool:
        """Verify ``target`` against 4-state ``expected`` (``X`` acts as mask)."""
        actual = self.measure(target)
        ok = match_strobe(actual, expected)
        if not ok:
            mm = MeasureMismatch(
                time_ps=self.now_ps,
                signal=str(target),
                expected=normalize_logic4(expected),
                actual=actual,
            )
            self.mismatches.append(mm)
            if raise_on_mismatch:
                raise SimulationError(
                    f"Measure mismatch on '{target}' at {self.now_ps}ps: expected={mm.expected}, actual={actual}.",
                    code="SIM-010",
                )
        return ok

    # ------------------------------------------------------------------
    # Event-Wheel Execution & Wait Loops
    # ------------------------------------------------------------------

    def _schedule_driver(
        self,
        net_id: int,
        driver_key: str,
        new_value: str,
        *,
        delay_ps: int,
        delay_mode: DelayMode,
    ) -> None:
        net = self.circuit.nets[net_id]
        eff_delay = max(0, int(delay_ps)) + max(0, int(net.wire_delay_ps))
        target_time = self.now_ps + eff_delay
        delta_rank = (self._delta_cycle + 1) if eff_delay == 0 else 0

        key = (net_id, driver_key)
        tok = self._active_tokens.get(key, 0) + 1
        if delay_mode == DelayMode.INERTIAL:
            # Invalidate any unconsumed inertial event on this same driver/net pair
            self._active_tokens[key] = tok
            # If the driver's currently committed state already equals new_value and there
            # was no other future change pending after cancelling the prior pulse, skip emitting.
            cur_driver = net.drivers.get(driver_key)
            if cur_driver == new_value:
                return

        self._seq_counter += 1
        ev = SimEvent(
            time_ps=target_time,
            delta_rank=delta_rank,
            seq_id=self._seq_counter,
            net_id=net_id,
            driver_key=driver_key,
            new_value=normalize_logic4(new_value),
            delay_mode=delay_mode,
            token=tok if delay_mode == DelayMode.INERTIAL else 0,
        )
        heapq.heappush(self._heap, ev)

    def _node_prop_delay(self, node: SimNode, new_val: str, *, delta_only: bool) -> int:
        if delta_only:
            return 0
        if new_val == "1" and node.rise_delay_ps is not None:
            return node.rise_delay_ps
        if new_val == "0" and node.fall_delay_ps is not None:
            return node.fall_delay_ps
        return node.prop_delay_ps

    def _read_node_inputs(self, node: SimNode) -> list[str]:
        if not node.pin_shadow_vals:
            return [self.circuit.nets[nid].value for nid in node.input_net_ids]
        return [
            node.pin_shadow_vals.get(idx, self.circuit.nets[nid].value)
            for idx, nid in enumerate(node.input_net_ids)
        ]

    def _guard_allows(self, spec: TimingCheckSpec) -> bool:
        if spec.guard_pin is None:
            return True
        gnid, gpidx, req = spec.guard_pin
        if not (0 <= gnid < len(self.circuit.nodes)):
            return True
        gnode = self.circuit.nodes[gnid]
        gvals = self._read_node_inputs(gnode)
        if 0 <= gpidx < len(gvals):
            return gvals[gpidx] == req
        return True

    def _handle_pin_arrival(
        self,
        node: SimNode,
        pin_idx: int,
        new_val: str,
        *,
        evaluate: bool = True,
    ) -> None:
        prev_val = node.pin_shadow_vals.get(pin_idx, new_val)
        node.pin_shadow_vals[pin_idx] = new_val
        if self._initialized:
            node.last_input_change_ps[pin_idx] = self.now_ps
            if self.enable_timing_checks and node.hold_subscribers:
                for spec in node.hold_subscribers:
                    if spec.watch_pin_idx != pin_idx or spec.limit_ps <= 0:
                        continue
                    if not self._guard_allows(spec):
                        continue
                    tgt = self.circuit.nodes[spec.target_node_id]
                    if tgt.last_clk_edge_ps is None:
                        continue
                    elapsed = self.now_ps - tgt.last_clk_edge_ps
                    if 0 <= elapsed < spec.limit_ps:
                        self.timing_violations.append(
                            TimingViolationRecord(
                                kind="HOLD",
                                hier_instance=tgt.hier_instance,
                                node_name=tgt.name,
                                data_pin=spec.data_pin_name,
                                clock_pin=spec.clock_pin_name,
                                observed_ps=elapsed,
                                limit_ps=spec.limit_ps,
                                time_ps=self.now_ps,
                            )
                        )
                        tgt.seq_state = "X"
                        if tgt.output_net_id is not None:
                            self._schedule_driver(
                                tgt.output_net_id,
                                tgt.driver_key,
                                "X",
                                delay_ps=0,
                                delay_mode=tgt.delay_mode,
                            )
        if evaluate:
            self._evaluate_node(node, allow_seq=True, delta_only=False)

    def _commit_net_resolution(self, net: SimNet) -> None:
        old_val = net.value
        if net.forced_value is not None:
            new_val = net.forced_value
        elif not net.drivers:
            new_val = "Z" if net.is_bus_holder else "X"
        else:
            new_val = resolve_drivers(
                net.drivers.values(),
                prev_state=old_val,
                is_bus_holder=net.is_bus_holder,
            )

        if new_val == old_val:
            return

        net.value = new_val
        for cb in self._watchers.get(net.net_id, ()):
            cb(net.name, old_val, new_val, self.now_ps)
        for fo_nid in net.fanout_nodes:
            node = self.circuit.nodes[fo_nid]
            matching_pins = [idx for idx, iid in enumerate(node.input_net_ids) if iid == net.net_id]
            delayed_any = False
            for pidx in matching_pins:
                pdelay = node.pin_delays_ps.get(pidx, 0)
                if pdelay > 0 and self._initialized:
                    delayed_any = True
                    # Snapshot old value if this pin hasn't been shadowed yet
                    node.pin_shadow_vals.setdefault(pidx, old_val)
                    ptok = self._pin_tokens.get((fo_nid, pidx), 0) + 1
                    self._pin_tokens[(fo_nid, pidx)] = ptok
                    self._seq_counter += 1
                    heapq.heappush(
                        self._heap,
                        SimEvent(
                            time_ps=self.now_ps + pdelay,
                            delta_rank=0,
                            seq_id=self._seq_counter,
                            net_id=net.net_id,
                            driver_key="__pin__",
                            new_value=new_val,
                            delay_mode=DelayMode.TRANSPORT,
                            token=ptok,
                            target_node_id=fo_nid,
                            target_pin_idx=pidx,
                        ),
                    )
                else:
                    self._handle_pin_arrival(node, pidx, new_val, evaluate=False)
            if not delayed_any or any(node.pin_delays_ps.get(pidx, 0) == 0 for pidx in matching_pins):
                self._evaluate_node(node, allow_seq=True, delta_only=False)

    def _evaluate_node(
        self,
        node: SimNode,
        *,
        allow_seq: bool,
        delta_only: bool,
    ) -> None:
        if node.output_net_id is None and node.gate_type != GateType.RAM:
            return
        in_vals = self._read_node_inputs(node)

        if node.gate_type in _COMBINATIONAL_GATE_TYPES or node.gate_type in (GateType.BUS, GateType.ZHOLD):
            prev_out = self.circuit.nets[node.output_net_id].value if node.output_net_id is not None else "X"
            res = eval_combinational_gate(node.gate_type, in_vals, prev_state=prev_out)
            if node.output_net_id is not None:
                self._schedule_driver(
                    node.output_net_id,
                    node.driver_key,
                    res,
                    delay_ps=self._node_prop_delay(node, res, delta_only=delta_only),
                    delay_mode=node.delay_mode,
                )
            return

        if node.gate_type == GateType.DFF:
            d_val = in_vals[0] if len(in_vals) >= 1 else "X"
            clk_val = in_vals[1] if len(in_vals) >= 2 else "X"
            set_val = in_vals[2] if len(in_vals) >= 3 else "0"
            rst_val = in_vals[3] if len(in_vals) >= 4 else "0"

            prev_clk = node.prev_clock
            node.prev_clock = clk_val
            if not allow_seq:
                return

            if rst_val == "1" and set_val != "1":
                new_q = "0"
            elif set_val == "1" and rst_val != "1":
                new_q = "1"
            elif set_val == "1" and rst_val == "1":
                new_q = "X"
            else:
                posedge = node.clock_polarity >= 0
                triggered = (
                    (prev_clk == "0" and clk_val == "1")
                    if posedge
                    else (prev_clk == "1" and clk_val == "0")
                )
                ambig = (
                    clk_val != prev_clk
                    and (clk_val == "X" or prev_clk == "X")
                )
                if triggered:
                    node.last_clk_edge_ps = self.now_ps
                    setup_violated = False
                    if self.enable_timing_checks and node.timing_checks:
                        for spec in node.timing_checks:
                            if spec.kind != "SETUP" or spec.limit_ps <= 0:
                                continue
                            if not self._guard_allows(spec):
                                continue
                            wnode = self.circuit.nodes[spec.watch_node_id]
                            last_d = wnode.last_input_change_ps.get(spec.watch_pin_idx)
                            if last_d is not None:
                                margin = self.now_ps - last_d
                                if 0 <= margin < spec.limit_ps:
                                    setup_violated = True
                                    self.timing_violations.append(
                                        TimingViolationRecord(
                                            kind="SETUP",
                                            hier_instance=node.hier_instance,
                                            node_name=node.name,
                                            data_pin=spec.data_pin_name,
                                            clock_pin=spec.clock_pin_name,
                                            observed_ps=margin,
                                            limit_ps=spec.limit_ps,
                                            time_ps=self.now_ps,
                                        )
                                    )
                    new_q = "X" if setup_violated else (d_val if d_val in ("0", "1") else "X")
                elif ambig and d_val != node.seq_state:
                    new_q = "X"
                else:
                    return

            node.seq_state = new_q
            if node.output_net_id is not None:
                self._schedule_driver(
                    node.output_net_id,
                    node.driver_key,
                    new_q,
                    delay_ps=self._node_prop_delay(node, new_q, delta_only=delta_only),
                    delay_mode=node.delay_mode,
                )
            return

        if node.gate_type == GateType.DLAT:
            d_val = in_vals[0] if len(in_vals) >= 1 else "X"
            en_val = in_vals[1] if len(in_vals) >= 2 else "X"
            set_val = in_vals[2] if len(in_vals) >= 3 else "0"
            rst_val = in_vals[3] if len(in_vals) >= 4 else "0"

            if not allow_seq:
                return
            if rst_val == "1" and set_val != "1":
                new_q = "0"
            elif set_val == "1" and rst_val != "1":
                new_q = "1"
            elif set_val == "1" and rst_val == "1":
                new_q = "X"
            else:
                active_lvl = "1" if node.clock_polarity >= 0 else "0"
                if en_val == active_lvl:
                    new_q = d_val if d_val in ("0", "1") else "X"
                elif en_val in ("X", "Z") and d_val != node.seq_state:
                    new_q = "X"
                else:
                    return

            node.seq_state = new_q
            if node.output_net_id is not None:
                self._schedule_driver(
                    node.output_net_id,
                    node.driver_key,
                    new_q,
                    delay_ps=self._node_prop_delay(node, new_q, delta_only=delta_only),
                    delay_mode=node.delay_mode,
                )
            return

        if node.gate_type == GateType.RAM and allow_seq:
            # Expected RAM port convention: (din, clk_or_we, we, addr...)
            d_val = in_vals[0] if len(in_vals) >= 1 else "X"
            clk_val = in_vals[1] if len(in_vals) >= 2 else "1"
            we_val = in_vals[2] if len(in_vals) >= 3 else "1"
            addr_bits = in_vals[3:]
            prev_clk = node.prev_clock
            node.prev_clock = clk_val

            addr_known = bool(addr_bits) and all(b in ("0", "1") for b in addr_bits)
            addr_idx = int("".join(addr_bits), 2) if addr_known else 0

            if clk_val == "1" and prev_clk == "0" and we_val == "1" and addr_known:
                node.ram_words[addr_idx] = 1 if d_val == "1" else 0
            new_q = ("1" if node.ram_words.get(addr_idx, 0) else "0") if addr_known else "X"
            node.seq_state = new_q
            if node.output_net_id is not None:
                self._schedule_driver(
                    node.output_net_id,
                    node.driver_key,
                    new_q,
                    delay_ps=self._node_prop_delay(node, new_q, delta_only=delta_only),
                    delay_mode=node.delay_mode,
                )

    def _pop_next_valid_event(self) -> SimEvent | None:
        while self._heap:
            ev = heapq.heappop(self._heap)
            if ev.target_node_id < 0 and ev.delay_mode == DelayMode.INERTIAL:
                if ev.token != self._active_tokens.get((ev.net_id, ev.driver_key), 0):
                    continue
            return ev
        return None

    def _apply_event(self, ev: SimEvent) -> None:
        if ev.time_ps > self.now_ps:
            self.now_ps = ev.time_ps
            self._delta_cycle = 0
        else:
            self._delta_cycle = max(self._delta_cycle, ev.delta_rank)
            if self._delta_cycle > self.max_delta_cycles:
                raise SimulationError(
                    f"Delta-cycle limit ({self.max_delta_cycles}) exceeded at {self.now_ps}ps (zero-delay combinational loop).",
                    code="SIM-004",
                )
        self.events_processed += 1
        if ev.target_node_id >= 0:
            node = self.circuit.nodes[ev.target_node_id]
            self._handle_pin_arrival(node, ev.target_pin_idx, ev.new_value, evaluate=True)
            return
        net = self.circuit.nets[ev.net_id]
        net.drivers[ev.driver_key] = ev.new_value
        self._commit_net_resolution(net)

    def run_deltas(self) -> int:
        """Process all remaining 0-delay delta events at ``self.now_ps``."""
        count = 0
        while True:
            ev = self._pop_next_valid_event()
            if ev is None:
                break
            if ev.time_ps > self.now_ps:
                heapq.heappush(self._heap, ev)
                break
            self._apply_event(ev)
            count += 1
        return count

    def step(self) -> SimEvent | None:
        """Pop and process the next single event on the time wheel."""
        ev = self._pop_next_valid_event()
        if ev is None:
            return None
        self._apply_event(ev)
        return ev

    def run_until(self, target_time_ps: int) -> int:
        """Advance simulation processing all events with ``time_ps <= target_time_ps``."""
        count = 0
        while True:
            ev = self._pop_next_valid_event()
            if ev is None:
                break
            if ev.time_ps > target_time_ps:
                heapq.heappush(self._heap, ev)
                break
            self._apply_event(ev)
            count += 1
        if target_time_ps > self.now_ps:
            self.now_ps = target_time_ps
            self._delta_cycle = 0
        return count

    def advance(self, duration_ps: int) -> int:
        """Advance simulation time by ``duration_ps`` picoseconds."""
        return self.run_until(self.now_ps + max(0, int(duration_ps)))

    def wait_until(
        self,
        predicate: Callable[[EventSimulationKernel], bool],
        *,
        timeout_ps: int = 1_000_000,
    ) -> int:
        """Step events cleanly until ``predicate(self)`` returns ``True`` or timeout elapses."""
        deadline = self.now_ps + max(0, int(timeout_ps))
        if predicate(self):
            return self.now_ps
        while True:
            ev = self._pop_next_valid_event()
            if ev is None or ev.time_ps > deadline:
                if ev is not None:
                    heapq.heappush(self._heap, ev)
                raise SimulationError(
                    f"wait_until timed out after {timeout_ps}ps at t={self.now_ps}ps.",
                    code="SIM-005",
                )
            self._apply_event(ev)
            if predicate(self):
                return self.now_ps

    def wait_cycles(
        self,
        clock_net: str | int,
        cycles: int = 1,
        *,
        edge: str = "posedge",
        period_ps: int | None = None,
    ) -> int:
        """Wait for ``cycles`` clock edges (or drive ``cycles`` pulses if ``period_ps`` given)."""
        nid = self.circuit.resolve_net_id(clock_net)
        want_posedge = edge.lower() in ("posedge", "rise", "1")
        if period_ps is not None:
            half = max(1, int(period_ps) // 2)
            for _ in range(max(0, int(cycles))):
                first = "0" if want_posedge else "1"
                second = "1" if want_posedge else "0"
                self.set_pi(nid, first)
                self.advance(half)
                self.set_pi(nid, second)
                self.advance(half)
            return self.now_ps

        seen = 0
        prev = self.measure(nid)
        while seen < cycles:
            ev = self._pop_next_valid_event()
            if ev is None:
                raise SimulationError(
                    f"wait_cycles ran out of scheduled events after {seen}/{cycles} edges on '{clock_net}'.",
                    code="SIM-005",
                )
            self._apply_event(ev)
            cur = self.measure(nid)
            hit = (prev == "0" and cur == "1") if want_posedge else (prev == "1" and cur == "0")
            prev = cur
            if hit:
                seen += 1
        return self.now_ps

    def snapshot(self) -> dict[str, str]:
        """Return mapping of primary/named net values at current simulation timestamp."""
        return {net.name: net.value for net in self.circuit.nets if not net.name.startswith("__")}


__all__ = [
    "DelayMode",
    "EventSimulationKernel",
    "Logic4",
    "MeasureMismatch",
    "SimCircuit",
    "SimEvent",
    "SimNet",
    "SimNode",
    "TimingCheckSpec",
    "TimingViolationRecord",
    "WatcherCallback",
    "compile_design",
    "compile_flat_model",
    "eval_combinational_gate",
    "match_strobe",
    "normalize_logic4",
    "resolve_drivers",
]
