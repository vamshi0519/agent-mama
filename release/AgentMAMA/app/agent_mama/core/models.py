"""Core Intermediate Representation (IR) for Agent MAMA (Design, Flat, Scan, Fault, Pattern & DRC).

Layer 1 module: imports Python stdlib and Layer 0 (``agent_mama.errors``) only.
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import json
from typing import Any, Iterable, Iterator

from agent_mama.errors import ElaborationError, FlatteningError, SourceSpan

IR_SCHEMA_VERSION = "1.0"
VALID_CONST_VALUES = frozenset({"0", "1", "X", "Z"})


class PinDirection(str, Enum):
    """Electrical port/pin direction."""

    INPUT = "input"
    OUTPUT = "output"
    INOUT = "inout"
    INTERNAL = "internal"
    SUPPLY0 = "supply0"
    SUPPLY1 = "supply1"


class CellRole(str, Enum):
    """Normalized functional/DFT role for library cells."""

    UNKNOWN = "unknown"
    BUF = "buf"
    INV = "inv"
    AND = "and"
    OR = "or"
    NAND = "nand"
    NOR = "nor"
    XOR = "xor"
    XNOR = "xnor"
    MUX = "mux"
    AOI = "aoi"
    OAI = "oai"
    DFF = "dff"
    SDFF = "sdff"
    DLAT = "dlat"
    ICG = "icg"
    LOCKUP_LATCH = "lockup_latch"
    LOCKUP_FLOP = "lockup_flop"
    TRISTATE = "tristate"
    BUS_KEEPER = "bus_keeper"
    TIE0 = "tie0"
    TIE1 = "tie1"
    RAM = "ram"
    PAD = "pad"
    BLACKBOX = "blackbox"
    COMPOSITE = "composite"


class DesignAbstraction(str, Enum):
    """Abstraction classification for elaborated modules."""

    UNKNOWN = "unknown"
    GATE = "gate"
    RTL = "rtl"
    MIXED = "mixed"
    BLACKBOX = "blackbox"


def _span_to_dict(span: SourceSpan | None) -> dict[str, Any] | None:
    if span is None:
        return None
    return {"file": span.file, "line": span.line, "col": span.col}


def _span_from_dict(raw: dict[str, Any] | None) -> SourceSpan | None:
    if raw is None:
        return None
    return SourceSpan(
        file=raw.get("file"),
        line=raw.get("line"),
        col=raw.get("col"),
    )


def _normalize_attr_pairs(attrs: Any) -> tuple[tuple[str, Any], ...]:
    if not attrs:
        return ()
    if isinstance(attrs, dict):
        return tuple(sorted((str(k), v) for k, v in attrs.items()))
    return tuple((str(k), v) for k, v in attrs)


@dataclass(frozen=True, slots=True)
class BitRange:
    """Inclusive Verilog bus range ``[msb:lsb]``."""

    msb: int
    lsb: int

    @property
    def width(self) -> int:
        return abs(self.msb - self.lsb) + 1

    @property
    def is_descending(self) -> bool:
        return self.msb >= self.lsb

    @property
    def indices(self) -> tuple[int, ...]:
        step = -1 if self.msb >= self.lsb else 1
        return tuple(range(self.msb, self.lsb + step, step))

    def contains(self, index: int) -> bool:
        low, high = min(self.msb, self.lsb), max(self.msb, self.lsb)
        return low <= index <= high

    def to_dict(self) -> dict[str, int]:
        return {"msb": self.msb, "lsb": self.lsb}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BitRange:
        return cls(msb=int(raw["msb"]), lsb=int(raw["lsb"]))


@dataclass(frozen=True, slots=True)
class BitRef:
    """Canonical single-bit signal reference or 4-state logic constant."""

    net_name: str = ""
    bit: int | None = None
    const_val: str | None = None

    def __post_init__(self) -> None:
        if self.const_val is not None:
            norm = self.const_val.upper()
            if norm not in VALID_CONST_VALUES:
                raise ElaborationError(
                    f"Invalid BitRef constant '{self.const_val}'. Expected 0/1/X/Z.",
                    code="ELAB-002",
                )
            object.__setattr__(self, "const_val", norm)
            if self.net_name:
                raise ElaborationError(
                    "Constant BitRef cannot also specify net_name.",
                    code="ELAB-003",
                )
        elif not self.net_name:
            raise ElaborationError(
                "BitRef must specify either net_name or const_val.",
                code="ELAB-004",
            )

    @property
    def is_constant(self) -> bool:
        return self.const_val is not None

    @property
    def full_name(self) -> str:
        if self.const_val is not None:
            return f"1'b{self.const_val.lower()}"
        if self.bit is None:
            return self.net_name
        return f"{self.net_name}[{self.bit}]"

    def to_dict(self) -> dict[str, Any]:
        return {
            "net_name": self.net_name,
            "bit": self.bit,
            "const_val": self.const_val,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BitRef:
        return cls(
            net_name=str(raw.get("net_name", "")),
            bit=raw.get("bit"),
            const_val=raw.get("const_val"),
        )


@dataclass(frozen=True, slots=True)
class ParameterDef:
    """Verilog/SystemVerilog parameter or localparam definition."""

    name: str
    value: Any
    param_type: str = "integer"
    is_local: bool = False
    bit_range: BitRange | None = None
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "param_type": self.param_type,
            "is_local": self.is_local,
            "bit_range": self.bit_range.to_dict() if self.bit_range else None,
            "span": _span_to_dict(self.span),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ParameterDef:
        br = raw.get("bit_range")
        return cls(
            name=str(raw["name"]),
            value=raw["value"],
            param_type=str(raw.get("param_type", "integer")),
            is_local=bool(raw.get("is_local", False)),
            bit_range=BitRange.from_dict(br) if br else None,
            span=_span_from_dict(raw.get("span")),
        )


@dataclass(frozen=True, slots=True)
class TimingArc:
    """Cell pin timing arc or sequential setup/hold check."""

    related_pin: str
    timing_type: str = "combinational"
    timing_sense: str = "unate"
    when: str | None = None
    rise_delay: tuple[float, float, float] | None = None
    fall_delay: tuple[float, float, float] | None = None
    setup_time: float | None = None
    hold_time: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "related_pin": self.related_pin,
            "timing_type": self.timing_type,
            "timing_sense": self.timing_sense,
            "when": self.when,
            "rise_delay": list(self.rise_delay) if self.rise_delay is not None else None,
            "fall_delay": list(self.fall_delay) if self.fall_delay is not None else None,
            "setup_time": self.setup_time,
            "hold_time": self.hold_time,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TimingArc:
        rd = raw.get("rise_delay")
        fd = raw.get("fall_delay")
        return cls(
            related_pin=str(raw["related_pin"]),
            timing_type=str(raw.get("timing_type", "combinational")),
            timing_sense=str(raw.get("timing_sense", "unate")),
            when=raw.get("when"),
            rise_delay=tuple(float(x) for x in rd) if rd is not None else None,  # type: ignore[arg-type]
            fall_delay=tuple(float(x) for x in fd) if fd is not None else None,  # type: ignore[arg-type]
            setup_time=raw.get("setup_time"),
            hold_time=raw.get("hold_time"),
        )


@dataclass(frozen=True, slots=True)
class PinDef:
    """Standard-cell pin signature, boolean function, DFT roles, and timing arcs."""

    name: str
    direction: PinDirection
    function: str | None = None
    three_state: str | None = None
    bit_range: BitRange | None = None
    is_clock: bool = False
    is_async_set: bool = False
    is_async_reset: bool = False
    is_scan_in: bool = False
    is_scan_out: bool = False
    is_scan_enable: bool = False
    is_test_enable: bool = False
    is_output_enable: bool = False
    timing_arcs: tuple[TimingArc, ...] = ()
    attributes: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.direction, PinDirection):
            object.__setattr__(self, "direction", PinDirection(self.direction))
        object.__setattr__(self, "attributes", _normalize_attr_pairs(self.attributes))

    def attr_dict(self) -> dict[str, Any]:
        return dict(self.attributes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "direction": self.direction.value,
            "function": self.function,
            "three_state": self.three_state,
            "bit_range": self.bit_range.to_dict() if self.bit_range else None,
            "is_clock": self.is_clock,
            "is_async_set": self.is_async_set,
            "is_async_reset": self.is_async_reset,
            "is_scan_in": self.is_scan_in,
            "is_scan_out": self.is_scan_out,
            "is_scan_enable": self.is_scan_enable,
            "is_test_enable": self.is_test_enable,
            "is_output_enable": self.is_output_enable,
            "timing_arcs": [arc.to_dict() for arc in self.timing_arcs],
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PinDef:
        br = raw.get("bit_range")
        return cls(
            name=str(raw["name"]),
            direction=PinDirection(raw["direction"]),
            function=raw.get("function"),
            three_state=raw.get("three_state"),
            bit_range=BitRange.from_dict(br) if br else None,
            is_clock=bool(raw.get("is_clock", False)),
            is_async_set=bool(raw.get("is_async_set", False)),
            is_async_reset=bool(raw.get("is_async_reset", False)),
            is_scan_in=bool(raw.get("is_scan_in", False)),
            is_scan_out=bool(raw.get("is_scan_out", False)),
            is_scan_enable=bool(raw.get("is_scan_enable", False)),
            is_test_enable=bool(raw.get("is_test_enable", False)),
            is_output_enable=bool(raw.get("is_output_enable", False)),
            timing_arcs=tuple(TimingArc.from_dict(a) for a in raw.get("timing_arcs", ())),
            attributes=_normalize_attr_pairs(raw.get("attributes")),
        )


@dataclass(frozen=True, slots=True)
class Port:
    """Hierarchical module port declaration."""

    name: str
    direction: PinDirection
    bit_range: BitRange | None = None
    is_signed: bool = False
    span: SourceSpan | None = None
    attributes: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.direction, PinDirection):
            object.__setattr__(self, "direction", PinDirection(self.direction))
        object.__setattr__(self, "attributes", _normalize_attr_pairs(self.attributes))

    @property
    def width(self) -> int:
        return self.bit_range.width if self.bit_range else 1

    def attr_dict(self) -> dict[str, Any]:
        return dict(self.attributes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "direction": self.direction.value,
            "bit_range": self.bit_range.to_dict() if self.bit_range else None,
            "is_signed": self.is_signed,
            "span": _span_to_dict(self.span),
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Port:
        br = raw.get("bit_range")
        return cls(
            name=str(raw["name"]),
            direction=PinDirection(raw["direction"]),
            bit_range=BitRange.from_dict(br) if br else None,
            is_signed=bool(raw.get("is_signed", False)),
            span=_span_from_dict(raw.get("span")),
            attributes=_normalize_attr_pairs(raw.get("attributes")),
        )


@dataclass(slots=True)
class CellDef:
    """Normalized standard-cell definition loaded from .tcelllib, .lib, or .v."""

    name: str
    library: str = "default"
    role: CellRole = CellRole.UNKNOWN
    pins: dict[str, PinDef] = field(default_factory=dict)
    non_scan_equiv: str | None = None
    scan_equiv: str | None = None
    area: float = 0.0
    footprint: str | None = None
    dont_use: bool = False
    is_sequential: bool = False
    is_scan: bool = False
    ff_state_pins: tuple[str, str] | None = None
    latch_state_pins: tuple[str, str] | None = None
    assertions: tuple[str, ...] = ()
    primitives: tuple[dict[str, Any], ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)
    span: SourceSpan | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.role, CellRole):
            self.role = CellRole(self.role)

    def get_pin(self, name: str) -> PinDef | None:
        return self.pins.get(name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": IR_SCHEMA_VERSION,
            "name": self.name,
            "library": self.library,
            "role": self.role.value,
            "pins": {k: v.to_dict() for k, v in self.pins.items()},
            "non_scan_equiv": self.non_scan_equiv,
            "scan_equiv": self.scan_equiv,
            "area": self.area,
            "footprint": self.footprint,
            "dont_use": self.dont_use,
            "is_sequential": self.is_sequential,
            "is_scan": self.is_scan,
            "ff_state_pins": list(self.ff_state_pins) if self.ff_state_pins else None,
            "latch_state_pins": list(self.latch_state_pins) if self.latch_state_pins else None,
            "assertions": list(self.assertions),
            "primitives": [dict(p) for p in self.primitives],
            "attributes": dict(self.attributes),
            "span": _span_to_dict(self.span),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CellDef:
        ff = raw.get("ff_state_pins")
        lt = raw.get("latch_state_pins")
        return cls(
            name=str(raw["name"]),
            library=str(raw.get("library", "default")),
            role=CellRole(raw.get("role", CellRole.UNKNOWN.value)),
            pins={k: PinDef.from_dict(v) for k, v in raw.get("pins", {}).items()},
            non_scan_equiv=raw.get("non_scan_equiv"),
            scan_equiv=raw.get("scan_equiv"),
            area=float(raw.get("area", 0.0)),
            footprint=raw.get("footprint"),
            dont_use=bool(raw.get("dont_use", False)),
            is_sequential=bool(raw.get("is_sequential", False)),
            is_scan=bool(raw.get("is_scan", False)),
            ff_state_pins=(str(ff[0]), str(ff[1])) if ff else None,
            latch_state_pins=(str(lt[0]), str(lt[1])) if lt else None,
            assertions=tuple(str(a) for a in raw.get("assertions", ())),
            primitives=tuple(dict(p) for p in raw.get("primitives", ())),
            attributes=dict(raw.get("attributes", {})),
            span=_span_from_dict(raw.get("span")),
        )

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_json(cls, payload: str) -> CellDef:
        return cls.from_dict(json.loads(payload))


@dataclass(slots=True)
class Net:
    """Hierarchical net declaration inside a ModuleDef."""

    name: str
    bit_range: BitRange | None = None
    is_supply0: bool = False
    is_supply1: bool = False
    is_tri: bool = False
    span: SourceSpan | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def width(self) -> int:
        return self.bit_range.width if self.bit_range else 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "bit_range": self.bit_range.to_dict() if self.bit_range else None,
            "is_supply0": self.is_supply0,
            "is_supply1": self.is_supply1,
            "is_tri": self.is_tri,
            "span": _span_to_dict(self.span),
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Net:
        br = raw.get("bit_range")
        return cls(
            name=str(raw["name"]),
            bit_range=BitRange.from_dict(br) if br else None,
            is_supply0=bool(raw.get("is_supply0", False)),
            is_supply1=bool(raw.get("is_supply1", False)),
            is_tri=bool(raw.get("is_tri", False)),
            span=_span_from_dict(raw.get("span")),
            attributes=dict(raw.get("attributes", {})),
        )


@dataclass(slots=True)
class Instance:
    """Leaf-cell or sub-module instantiation inside a ModuleDef."""

    name: str
    cell_or_module: str
    is_leaf_cell: bool = True
    connections: dict[str, tuple[BitRef, ...]] = field(default_factory=dict)
    parameter_overrides: dict[str, Any] = field(default_factory=dict)
    dont_touch: bool = False
    span: SourceSpan | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.connections = {
            pin: tuple(refs) for pin, refs in self.connections.items()
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "cell_or_module": self.cell_or_module,
            "is_leaf_cell": self.is_leaf_cell,
            "connections": {
                pin: [ref.to_dict() for ref in refs]
                for pin, refs in self.connections.items()
            },
            "parameter_overrides": dict(self.parameter_overrides),
            "dont_touch": self.dont_touch,
            "span": _span_to_dict(self.span),
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Instance:
        conns = {
            pin: tuple(BitRef.from_dict(item) for item in refs)
            for pin, refs in raw.get("connections", {}).items()
        }
        return cls(
            name=str(raw["name"]),
            cell_or_module=str(raw["cell_or_module"]),
            is_leaf_cell=bool(raw.get("is_leaf_cell", True)),
            connections=conns,
            parameter_overrides=dict(raw.get("parameter_overrides", {})),
            dont_touch=bool(raw.get("dont_touch", False)),
            span=_span_from_dict(raw.get("span")),
            attributes=dict(raw.get("attributes", {})),
        )


@dataclass(slots=True)
class ModuleDef:
    """Hierarchical RTL or gate-level module definition."""

    name: str
    abstraction: DesignAbstraction = DesignAbstraction.GATE
    ports: dict[str, Port] = field(default_factory=dict)
    parameters: dict[str, ParameterDef] = field(default_factory=dict)
    nets: dict[str, Net] = field(default_factory=dict)
    instances: dict[str, Instance] = field(default_factory=dict)
    is_blackbox: bool = False
    is_hard_module: bool = False
    rtl_summary: dict[str, Any] | None = None
    span: SourceSpan | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.abstraction, DesignAbstraction):
            self.abstraction = DesignAbstraction(self.abstraction)

    def add_port(self, port: Port) -> None:
        self.ports[port.name] = port

    def add_net(self, net: Net) -> None:
        self.nets[net.name] = net

    def add_instance(self, instance: Instance) -> None:
        self.instances[instance.name] = instance

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "abstraction": self.abstraction.value,
            "ports": {k: v.to_dict() for k, v in self.ports.items()},
            "parameters": {k: v.to_dict() for k, v in self.parameters.items()},
            "nets": {k: v.to_dict() for k, v in self.nets.items()},
            "instances": {k: v.to_dict() for k, v in self.instances.items()},
            "is_blackbox": self.is_blackbox,
            "is_hard_module": self.is_hard_module,
            "rtl_summary": dict(self.rtl_summary) if self.rtl_summary is not None else None,
            "span": _span_to_dict(self.span),
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ModuleDef:
        rtl_sum = raw.get("rtl_summary")
        return cls(
            name=str(raw["name"]),
            abstraction=DesignAbstraction(raw.get("abstraction", DesignAbstraction.GATE.value)),
            ports={k: Port.from_dict(v) for k, v in raw.get("ports", {}).items()},
            parameters={k: ParameterDef.from_dict(v) for k, v in raw.get("parameters", {}).items()},
            nets={k: Net.from_dict(v) for k, v in raw.get("nets", {}).items()},
            instances={k: Instance.from_dict(v) for k, v in raw.get("instances", {}).items()},
            is_blackbox=bool(raw.get("is_blackbox", False)),
            is_hard_module=bool(raw.get("is_hard_module", False)),
            rtl_summary=dict(rtl_sum) if rtl_sum is not None else None,
            span=_span_from_dict(raw.get("span")),
            attributes=dict(raw.get("attributes", {})),
        )


@dataclass(slots=True)
class DesignIR:
    """Top-level hierarchical design container."""

    top_module: str
    modules: dict[str, ModuleDef] = field(default_factory=dict)
    design_libraries: list[str] = field(default_factory=list)
    timescale: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def get_top_module(self) -> ModuleDef:
        if self.top_module not in self.modules:
            raise ElaborationError(
                f"Top-level module '{self.top_module}' is not present in DesignIR.",
                code="ELAB-404",
            )
        return self.modules[self.top_module]

    def iter_hierarchy(self) -> Iterator[tuple[str, Instance, ModuleDef | None]]:
        """Yield ``(hier_path, instance, sub_module_or_none)`` via cycle-safe DFS."""
        top = self.get_top_module()

        def walk(mod: ModuleDef, prefix: str, active_stack: set[str]) -> Iterator[tuple[str, Instance, ModuleDef | None]]:
            for inst in mod.instances.values():
                hier_path = f"{prefix}/{inst.name}" if prefix else inst.name
                sub_mod = None if inst.is_leaf_cell else self.modules.get(inst.cell_or_module)
                yield hier_path, inst, sub_mod
                if sub_mod is not None and sub_mod.name not in active_stack:
                    active_stack.add(sub_mod.name)
                    yield from walk(sub_mod, hier_path, active_stack)
                    active_stack.remove(sub_mod.name)

        yield from walk(top, "", {top.name})

    def resolve_instance(self, hier_path: str) -> Instance:
        """Resolve a slash-separated hierarchical instance path from ``top_module``."""
        parts = [p for p in hier_path.strip("/").split("/") if p]
        if not parts:
            raise ElaborationError("Empty hierarchical instance path.", code="ELAB-405")

        curr_mod = self.get_top_module()
        for idx, seg in enumerate(parts):
            inst = curr_mod.instances.get(seg)
            if inst is None:
                raise ElaborationError(
                    f"Instance '{seg}' not found in module '{curr_mod.name}' (path '{hier_path}').",
                    code="ELAB-406",
                )
            if idx == len(parts) - 1:
                return inst
            if inst.is_leaf_cell or inst.cell_or_module not in self.modules:
                raise ElaborationError(
                    f"Cannot descend into leaf/unresolved instance '{seg}' in path '{hier_path}'.",
                    code="ELAB-407",
                )
            curr_mod = self.modules[inst.cell_or_module]
        raise ElaborationError(f"Failed to resolve path '{hier_path}'.", code="ELAB-406")

    def validate_hierarchy(self) -> list[str]:
        """Verify top-module existence, detect recursive cycles, and check sub-module ports."""
        errors: list[str] = []
        if self.top_module not in self.modules:
            return [f"Missing top_module '{self.top_module}'."]

        # Cycle detection across module instantiation edges.
        color: dict[str, int] = {}

        def dfs(mod_name: str) -> None:
            color[mod_name] = 1
            mod = self.modules[mod_name]
            for inst in mod.instances.values():
                if inst.is_leaf_cell:
                    continue
                child = inst.cell_or_module
                if child not in self.modules:
                    continue
                state = color.get(child, 0)
                if state == 1:
                    errors.append(f"Recursive instantiation cycle: {mod_name} -> {child}.")
                elif state == 0:
                    dfs(child)
            color[mod_name] = 2

        dfs(self.top_module)

        for mod in self.modules.values():
            for inst in mod.instances.values():
                if not inst.is_leaf_cell and inst.cell_or_module in self.modules:
                    sub = self.modules[inst.cell_or_module]
                    if not sub.is_blackbox:
                        for pin_name in inst.connections:
                            if pin_name not in sub.ports:
                                errors.append(
                                    f"Instance '{mod.name}/{inst.name}' connects unknown port '{pin_name}' on module '{sub.name}'."
                                )
        return errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": IR_SCHEMA_VERSION,
            "top_module": self.top_module,
            "modules": {k: v.to_dict() for k, v in self.modules.items()},
            "design_libraries": list(self.design_libraries),
            "timescale": self.timescale,
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DesignIR:
        return cls(
            top_module=str(raw["top_module"]),
            modules={k: ModuleDef.from_dict(v) for k, v in raw.get("modules", {}).items()},
            design_libraries=[str(lib) for lib in raw.get("design_libraries", ())],
            timescale=raw.get("timescale"),
            attributes=dict(raw.get("attributes", {})),
        )

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_json(cls, payload: str) -> DesignIR:
        return cls.from_dict(json.loads(payload))


# =============================================================================
# Part 2: Flattened Primitive, Scan, Fault, Pattern & DRC IR
# =============================================================================


class GateType(str, Enum):
    """Canonical flattened primitive gate types (Stage F–J)."""

    PI = "PI"
    PO = "PO"
    DFF = "DFF"
    DLAT = "DLAT"
    AND = "AND"
    OR = "OR"
    NAND = "NAND"
    NOR = "NOR"
    XOR = "XOR"
    XNOR = "XNOR"
    INV = "INV"
    BUF = "BUF"
    MUX = "MUX"
    TSD = "TSD"
    BUS = "BUS"
    ZHOLD = "ZHOLD"
    TIE0 = "TIE0"
    TIE1 = "TIE1"
    TIEX = "TIEX"
    RAM = "RAM"


SOURCE_GATE_TYPES = frozenset(
    {
        GateType.PI,
        GateType.DFF,
        GateType.DLAT,
        GateType.RAM,
        GateType.TIE0,
        GateType.TIE1,
        GateType.TIEX,
    }
)
SEQUENTIAL_GATE_TYPES = frozenset({GateType.DFF, GateType.DLAT, GateType.RAM})


@dataclass(slots=True)
class FlatGate:
    """Single flattened primitive gate identified by dense integer ``gate_id``."""

    gate_id: int
    gate_type: GateType
    name: str
    fanins: tuple[int, ...] = ()
    fanouts: tuple[int, ...] = ()
    hier_instance: str | None = None
    hier_pin: str | None = None
    cell_name: str | None = None
    clock_polarity: int = 0
    init_val: str = "X"

    def __post_init__(self) -> None:
        if not isinstance(self.gate_type, GateType):
            self.gate_type = GateType(self.gate_type)
        self.fanins = tuple(int(x) for x in self.fanins)
        self.fanouts = tuple(int(x) for x in self.fanouts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "gate_type": self.gate_type.value,
            "name": self.name,
            "fanins": list(self.fanins),
            "fanouts": list(self.fanouts),
            "hier_instance": self.hier_instance,
            "hier_pin": self.hier_pin,
            "cell_name": self.cell_name,
            "clock_polarity": self.clock_polarity,
            "init_val": self.init_val,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FlatGate:
        return cls(
            gate_id=int(raw["gate_id"]),
            gate_type=GateType(raw["gate_type"]),
            name=str(raw["name"]),
            fanins=tuple(int(x) for x in raw.get("fanins", ())),
            fanouts=tuple(int(x) for x in raw.get("fanouts", ())),
            hier_instance=raw.get("hier_instance"),
            hier_pin=raw.get("hier_pin"),
            cell_name=raw.get("cell_name"),
            clock_polarity=int(raw.get("clock_polarity", 0)),
            init_val=str(raw.get("init_val", "X")),
        )


def _new_uint_array(values: Iterable[int] = ()) -> array[int]:
    return array("I", (int(v) for v in values))


@dataclass(slots=True)
class FlatModel:
    """Memory-efficient flattened gate-level model backed by dense integer IDs."""

    design_name: str
    gates: list[FlatGate] = field(default_factory=list)
    pi_ids: array[int] = field(default_factory=_new_uint_array)
    po_ids: array[int] = field(default_factory=_new_uint_array)
    dff_ids: array[int] = field(default_factory=_new_uint_array)
    dlat_ids: array[int] = field(default_factory=_new_uint_array)
    ram_ids: array[int] = field(default_factory=_new_uint_array)
    topo_order: array[int] = field(default_factory=_new_uint_array)
    gate_levels: array[int] = field(default_factory=_new_uint_array)
    hier_to_gate_id: dict[str, int] = field(default_factory=dict)

    @property
    def gate_count(self) -> int:
        return len(self.gates)

    def add_gate(
        self,
        gate_type: GateType | str,
        name: str,
        *,
        fanins: tuple[int, ...] = (),
        hier_instance: str | None = None,
        hier_pin: str | None = None,
        cell_name: str | None = None,
        clock_polarity: int = 0,
        init_val: str = "X",
    ) -> int:
        """Append a primitive gate and register its dense ID in category indices."""
        gtype = gate_type if isinstance(gate_type, GateType) else GateType(gate_type)
        gid = len(self.gates)
        gate = FlatGate(
            gate_id=gid,
            gate_type=gtype,
            name=name,
            fanins=fanins,
            hier_instance=hier_instance,
            hier_pin=hier_pin,
            cell_name=cell_name,
            clock_polarity=clock_polarity,
            init_val=init_val,
        )
        self.gates.append(gate)
        if gtype == GateType.PI:
            self.pi_ids.append(gid)
        elif gtype == GateType.PO:
            self.po_ids.append(gid)
        elif gtype == GateType.DFF:
            self.dff_ids.append(gid)
        elif gtype == GateType.DLAT:
            self.dlat_ids.append(gid)
        elif gtype == GateType.RAM:
            self.ram_ids.append(gid)

        if hier_pin:
            self.hier_to_gate_id[hier_pin] = gid
        elif hier_instance:
            self.hier_to_gate_id[hier_instance] = gid
        return gid

    def rebuild_fanouts(self) -> None:
        """Recompute outgoing ``fanouts`` tuples across all gates in O(V + E)."""
        n = len(self.gates)
        buckets: list[list[int]] = [[] for _ in range(n)]
        for gate in self.gates:
            for src in gate.fanins:
                if src < 0 or src >= n:
                    raise FlatteningError(
                        f"Gate {gate.gate_id} ('{gate.name}') references invalid fanin ID {src}.",
                        code="FLAT-002",
                    )
                buckets[src].append(gate.gate_id)
        for gid, outs in enumerate(buckets):
            self.gates[gid].fanouts = tuple(outs)

    def compute_topo_order(self) -> array[int]:
        """Compute combinational topological order and logic levels (breaking at sequential boundaries)."""
        n = len(self.gates)
        if n == 0:
            self.topo_order = _new_uint_array()
            self.gate_levels = _new_uint_array()
            return self.topo_order

        self.rebuild_fanouts()
        indeg = [0] * n
        levels = [0] * n
        queue: deque[int] = deque()

        for gate in self.gates:
            if gate.gate_type in SOURCE_GATE_TYPES:
                indeg[gate.gate_id] = 0
                queue.append(gate.gate_id)
            else:
                comb_deps = sum(
                    1
                    for fi in gate.fanins
                    if self.gates[fi].gate_type not in SEQUENTIAL_GATE_TYPES
                )
                indeg[gate.gate_id] = comb_deps
                if comb_deps == 0:
                    queue.append(gate.gate_id)

        order: list[int] = []
        visited = [False] * n
        while queue:
            gid = queue.popleft()
            if visited[gid]:
                continue
            visited[gid] = True
            order.append(gid)

            g = self.gates[gid]
            is_seq_source = g.gate_type in SEQUENTIAL_GATE_TYPES
            if g.gate_type not in SOURCE_GATE_TYPES:
                if g.fanins:
                    levels[gid] = 1 + max(levels[fi] for fi in g.fanins)

            for fo in g.fanouts:
                fo_gate = self.gates[fo]
                if fo_gate.gate_type in SOURCE_GATE_TYPES:
                    continue
                if not is_seq_source:
                    indeg[fo] -= 1
                    if indeg[fo] <= 0 and not visited[fo]:
                        queue.append(fo)

        # Deterministic fallback for gates trapped in combinational feedback loops.
        if len(order) < n:
            for gid in range(n):
                if not visited[gid]:
                    order.append(gid)
                    g = self.gates[gid]
                    if g.fanins and g.gate_type not in SOURCE_GATE_TYPES:
                        levels[gid] = 1 + max(levels[fi] for fi in g.fanins)

        self.topo_order = _new_uint_array(order)
        self.gate_levels = _new_uint_array(levels)
        return self.topo_order

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": IR_SCHEMA_VERSION,
            "design_name": self.design_name,
            "gates": [g.to_dict() for g in self.gates],
            "pi_ids": list(self.pi_ids),
            "po_ids": list(self.po_ids),
            "dff_ids": list(self.dff_ids),
            "dlat_ids": list(self.dlat_ids),
            "ram_ids": list(self.ram_ids),
            "topo_order": list(self.topo_order),
            "gate_levels": list(self.gate_levels),
            "hier_to_gate_id": dict(self.hier_to_gate_id),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FlatModel:
        return cls(
            design_name=str(raw["design_name"]),
            gates=[FlatGate.from_dict(g) for g in raw.get("gates", ())],
            pi_ids=_new_uint_array(raw.get("pi_ids", ())),
            po_ids=_new_uint_array(raw.get("po_ids", ())),
            dff_ids=_new_uint_array(raw.get("dff_ids", ())),
            dlat_ids=_new_uint_array(raw.get("dlat_ids", ())),
            ram_ids=_new_uint_array(raw.get("ram_ids", ())),
            topo_order=_new_uint_array(raw.get("topo_order", ())),
            gate_levels=_new_uint_array(raw.get("gate_levels", ())),
            hier_to_gate_id={str(k): int(v) for k, v in raw.get("hier_to_gate_id", {}).items()},
        )

    def to_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_json(cls, payload: str) -> FlatModel:
        return cls.from_dict(json.loads(payload))


@dataclass(slots=True)
class ScanElement:
    """Scannability, clock/power domain, and chain placement record for a sequential cell."""

    gate_id: int
    hier_instance: str
    cell_name: str
    is_non_scannable: bool = False
    is_non_scannable_reason: str | None = None
    non_scan_class: str | None = None
    scan_role: str = "scan"
    clock_domain: str | None = None
    clock_edge: str = "posedge"
    power_domain: str | None = None
    chain_name: str | None = None
    chain_position: int | None = None
    lockup_after: bool = False
    bit_width: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "hier_instance": self.hier_instance,
            "cell_name": self.cell_name,
            "is_non_scannable": self.is_non_scannable,
            "is_non_scannable_reason": self.is_non_scannable_reason,
            "non_scan_class": self.non_scan_class,
            "scan_role": self.scan_role,
            "clock_domain": self.clock_domain,
            "clock_edge": self.clock_edge,
            "power_domain": self.power_domain,
            "chain_name": self.chain_name,
            "chain_position": self.chain_position,
            "lockup_after": self.lockup_after,
            "bit_width": self.bit_width,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ScanElement:
        return cls(
            gate_id=int(raw["gate_id"]),
            hier_instance=str(raw["hier_instance"]),
            cell_name=str(raw["cell_name"]),
            is_non_scannable=bool(raw.get("is_non_scannable", False)),
            is_non_scannable_reason=raw.get("is_non_scannable_reason"),
            non_scan_class=raw.get("non_scan_class"),
            scan_role=str(raw.get("scan_role", "scan")),
            clock_domain=raw.get("clock_domain"),
            clock_edge=str(raw.get("clock_edge", "posedge")),
            power_domain=raw.get("power_domain"),
            chain_name=raw.get("chain_name"),
            chain_position=raw.get("chain_position"),
            lockup_after=bool(raw.get("lockup_after", False)),
            bit_width=int(raw.get("bit_width", 1)),
        )


@dataclass(slots=True)
class ScanChain:
    """Ordered scan chain definition using array-backed gate IDs."""

    name: str
    scan_in: str
    scan_out: str
    scan_enable: str | None = None
    element_gate_ids: array[int] = field(default_factory=_new_uint_array)
    inversion_count: int = 0
    lockup_count: int = 0
    mode_name: str = "internal"
    family_name: str = "default"
    clock_domain: str | None = None

    @property
    def length(self) -> int:
        return len(self.element_gate_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "scan_in": self.scan_in,
            "scan_out": self.scan_out,
            "scan_enable": self.scan_enable,
            "element_gate_ids": list(self.element_gate_ids),
            "inversion_count": self.inversion_count,
            "lockup_count": self.lockup_count,
            "mode_name": self.mode_name,
            "family_name": self.family_name,
            "clock_domain": self.clock_domain,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ScanChain:
        return cls(
            name=str(raw["name"]),
            scan_in=str(raw["scan_in"]),
            scan_out=str(raw["scan_out"]),
            scan_enable=raw.get("scan_enable"),
            element_gate_ids=_new_uint_array(raw.get("element_gate_ids", ())),
            inversion_count=int(raw.get("inversion_count", 0)),
            lockup_count=int(raw.get("lockup_count", 0)),
            mode_name=str(raw.get("mode_name", "internal")),
            family_name=str(raw.get("family_name", "default")),
            clock_domain=raw.get("clock_domain"),
        )


@dataclass(slots=True)
class ScanMode:
    """Scan mode configuration grouping chains, enable signals, and optional EDT instance."""

    name: str
    mode_enable: dict[str, str] = field(default_factory=dict)
    chains: list[ScanChain] = field(default_factory=list)
    chain_families: tuple[str, ...] = ("default",)
    is_internal: bool = True
    edt_instance: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode_enable": dict(self.mode_enable),
            "chains": [c.to_dict() for c in self.chains],
            "chain_families": list(self.chain_families),
            "is_internal": self.is_internal,
            "edt_instance": self.edt_instance,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ScanMode:
        return cls(
            name=str(raw["name"]),
            mode_enable={str(k): str(v) for k, v in raw.get("mode_enable", {}).items()},
            chains=[ScanChain.from_dict(c) for c in raw.get("chains", ())],
            chain_families=tuple(str(f) for f in raw.get("chain_families", ("default",))),
            is_internal=bool(raw.get("is_internal", True)),
            edt_instance=raw.get("edt_instance"),
        )


class FaultType(str, Enum):
    """Supported ATPG fault models."""

    SA0 = "SA0"
    SA1 = "SA1"
    STR = "STR"
    STF = "STF"
    TOGGLE = "TOGGLE"
    IDDQ = "IDDQ"


class FaultClass(str, Enum):
    """Official Tessent fault classification taxonomy."""

    DS = "DS"
    DI = "DI"
    DR = "DR"
    DF = "DF"
    PT = "PT"
    PU = "PU"
    AU = "AU"
    AU_PC = "AU.PC"
    AU_CC = "AU.CC"
    AU_TC = "AU.TC"
    UC = "UC"
    UO = "UO"
    UU = "UU"
    TI = "TI"
    BL = "BL"
    RE = "RE"
    ND = "ND"


_DETECTED_CLASSES = frozenset({FaultClass.DS, FaultClass.DI, FaultClass.DR, FaultClass.DF})
_UNTESTABLE_EXCLUDED_CLASSES = frozenset({FaultClass.UU, FaultClass.TI, FaultClass.BL, FaultClass.RE})
_ATPG_UNTESTABLE_CLASSES = frozenset({FaultClass.AU, FaultClass.AU_PC, FaultClass.AU_CC, FaultClass.AU_TC})


@dataclass(slots=True)
class Fault:
    """Single fault site (collapsed or uncollapsed) mapped to a flat gate pin."""

    fault_id: int
    gate_id: int
    pin_index: int
    hier_pin: str
    fault_type: FaultType
    fault_class: FaultClass = FaultClass.ND
    equivalent_count: int = 1
    detected_pattern_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.fault_type, FaultType):
            self.fault_type = FaultType(self.fault_type)
        if not isinstance(self.fault_class, FaultClass):
            self.fault_class = FaultClass(self.fault_class)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fault_id": self.fault_id,
            "gate_id": self.gate_id,
            "pin_index": self.pin_index,
            "hier_pin": self.hier_pin,
            "fault_type": self.fault_type.value,
            "fault_class": self.fault_class.value,
            "equivalent_count": self.equivalent_count,
            "detected_pattern_id": self.detected_pattern_id,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Fault:
        return cls(
            fault_id=int(raw["fault_id"]),
            gate_id=int(raw["gate_id"]),
            pin_index=int(raw["pin_index"]),
            hier_pin=str(raw["hier_pin"]),
            fault_type=FaultType(raw["fault_type"]),
            fault_class=FaultClass(raw.get("fault_class", FaultClass.ND.value)),
            equivalent_count=int(raw.get("equivalent_count", 1)),
            detected_pattern_id=raw.get("detected_pattern_id"),
        )


@dataclass(frozen=True, slots=True)
class FaultStatistics:
    """Tessent-compatible fault coverage, test coverage, and ATPG effectiveness summary."""

    total_faults: int
    testable_faults: int
    detected_faults: int
    possible_detected_credit: float
    test_coverage_pct: float
    fault_coverage_pct: float
    atpg_effectiveness_pct: float
    by_class: dict[str, int]

    @classmethod
    def from_faults(
        cls,
        faults: Iterable[Fault],
        *,
        possible_credit: float = 0.5,
    ) -> FaultStatistics:
        counts: dict[str, int] = {fc.value: 0 for fc in FaultClass}
        total = 0
        detected = 0
        pt_count = 0
        excluded = 0
        au_count = 0

        for fault in faults:
            w = fault.equivalent_count
            total += w
            counts[fault.fault_class.value] += w
            if fault.fault_class in _DETECTED_CLASSES:
                detected += w
            elif fault.fault_class == FaultClass.PT:
                pt_count += w
            elif fault.fault_class in _UNTESTABLE_EXCLUDED_CLASSES:
                excluded += w
            elif fault.fault_class in _ATPG_UNTESTABLE_CLASSES:
                au_count += w

        credit = possible_credit * pt_count
        testable = max(0, total - excluded)
        effective_detected = detected + credit
        fault_cov = (100.0 * effective_detected / total) if total > 0 else 0.0
        test_cov = (100.0 * effective_detected / testable) if testable > 0 else 0.0
        atpg_eff = (100.0 * (effective_detected + excluded + au_count) / total) if total > 0 else 0.0

        return cls(
            total_faults=total,
            testable_faults=testable,
            detected_faults=detected,
            possible_detected_credit=credit,
            test_coverage_pct=round(test_cov, 2),
            fault_coverage_pct=round(fault_cov, 2),
            atpg_effectiveness_pct=round(atpg_eff, 2),
            by_class={k: v for k, v in counts.items() if v > 0},
        )


class PatternType(str, Enum):
    """ATPG and external test pattern classifications."""

    CHAIN_TEST = "chain_test"
    BASIC_SCAN = "basic_scan"
    CLOCK_SEQUENTIAL = "clock_sequential"
    MULTIPLE_LOAD = "multiple_load"
    LOC_TRANSITION = "loc_transition"
    LOS_TRANSITION = "los_transition"
    BIST = "bist"
    EXTERNAL = "external"


@dataclass(slots=True)
class Pattern:
    """Single scan/functional test vector including PI forces, PO measures, and chain loads."""

    pattern_id: int
    pattern_type: PatternType = PatternType.BASIC_SCAN
    pi_values: str = ""
    po_expected: str = ""
    scan_loads: dict[str, str] = field(default_factory=dict)
    scan_unloads: dict[str, str] = field(default_factory=dict)
    capture_clocks: tuple[str, ...] = ()
    procedure_name: str | None = None
    cycles: int = 1
    frames: tuple[dict[str, Any], ...] = ()
    comment: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.pattern_type, PatternType):
            self.pattern_type = PatternType(self.pattern_type)
        if self.frames and not isinstance(self.frames, tuple):
            self.frames = tuple(dict(fr) for fr in self.frames)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "pattern_id": self.pattern_id,
            "pattern_type": self.pattern_type.value,
            "pi_values": self.pi_values,
            "po_expected": self.po_expected,
            "scan_loads": dict(self.scan_loads),
            "scan_unloads": dict(self.scan_unloads),
            "capture_clocks": list(self.capture_clocks),
            "procedure_name": self.procedure_name,
            "cycles": self.cycles,
            "comment": self.comment,
        }
        if self.frames:
            out["frames"] = [dict(fr) for fr in self.frames]
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Pattern:
        return cls(
            pattern_id=int(raw["pattern_id"]),
            pattern_type=PatternType(raw.get("pattern_type", PatternType.BASIC_SCAN.value)),
            pi_values=str(raw.get("pi_values", "")),
            po_expected=str(raw.get("po_expected", "")),
            scan_loads={str(k): str(v) for k, v in raw.get("scan_loads", {}).items()},
            scan_unloads={str(k): str(v) for k, v in raw.get("scan_unloads", {}).items()},
            capture_clocks=tuple(str(c) for c in raw.get("capture_clocks", ())),
            procedure_name=raw.get("procedure_name"),
            cycles=int(raw.get("cycles", 1)),
            frames=tuple(dict(fr) for fr in raw.get("frames", ())),
            comment=raw.get("comment"),
        )


@dataclass(slots=True)
class PatternSet:
    """Ordered collection of test patterns with pin and chain signature headers."""

    name: str
    fault_type: FaultType = FaultType.SA0
    mode_name: str = "internal"
    pi_order: tuple[str, ...] = ()
    po_order: tuple[str, ...] = ()
    chain_order: tuple[str, ...] = ()
    patterns: list[Pattern] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.fault_type, FaultType):
            self.fault_type = FaultType(self.fault_type)

    @property
    def pattern_count(self) -> int:
        return len(self.patterns)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ir_version": IR_SCHEMA_VERSION,
            "name": self.name,
            "fault_type": self.fault_type.value,
            "mode_name": self.mode_name,
            "pi_order": list(self.pi_order),
            "po_order": list(self.po_order),
            "chain_order": list(self.chain_order),
            "patterns": [p.to_dict() for p in self.patterns],
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PatternSet:
        return cls(
            name=str(raw["name"]),
            fault_type=FaultType(raw.get("fault_type", FaultType.SA0.value)),
            mode_name=str(raw.get("mode_name", "internal")),
            pi_order=tuple(str(p) for p in raw.get("pi_order", ())),
            po_order=tuple(str(p) for p in raw.get("po_order", ())),
            chain_order=tuple(str(c) for c in raw.get("chain_order", ())),
            patterns=[Pattern.from_dict(p) for p in raw.get("patterns", ())],
            attributes=dict(raw.get("attributes", {})),
        )

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_json(cls, payload: str) -> PatternSet:
        return cls.from_dict(json.loads(payload))


@dataclass(slots=True)
class DrcViolation:
    """Recorded DRC rule occurrence with Visualizer cone trace and callout payload."""

    occurrence_id: str
    rule_id: str
    family: str
    severity: str
    message: str
    hier_instance: str | None = None
    hier_pin: str | None = None
    net_name: str | None = None
    gate_id: int | None = None
    clock_name: str | None = None
    chain_name: str | None = None
    cone_gate_ids: tuple[int, ...] = ()
    callout_text: str | None = None
    waived: bool = False
    span: SourceSpan | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "rule_id": self.rule_id,
            "family": self.family,
            "severity": self.severity,
            "message": self.message,
            "hier_instance": self.hier_instance,
            "hier_pin": self.hier_pin,
            "net_name": self.net_name,
            "gate_id": self.gate_id,
            "clock_name": self.clock_name,
            "chain_name": self.chain_name,
            "cone_gate_ids": list(self.cone_gate_ids),
            "callout_text": self.callout_text,
            "waived": self.waived,
            "span": _span_to_dict(self.span),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DrcViolation:
        return cls(
            occurrence_id=str(raw["occurrence_id"]),
            rule_id=str(raw["rule_id"]),
            family=str(raw["family"]),
            severity=str(raw["severity"]),
            message=str(raw["message"]),
            hier_instance=raw.get("hier_instance"),
            hier_pin=raw.get("hier_pin"),
            net_name=raw.get("net_name"),
            gate_id=raw.get("gate_id"),
            clock_name=raw.get("clock_name"),
            chain_name=raw.get("chain_name"),
            cone_gate_ids=tuple(int(x) for x in raw.get("cone_gate_ids", ())),
            callout_text=raw.get("callout_text"),
            waived=bool(raw.get("waived", False)),
            span=_span_from_dict(raw.get("span")),
        )


__all__ = [
    "BitRange",
    "BitRef",
    "CellDef",
    "CellRole",
    "DesignAbstraction",
    "DesignIR",
    "DrcViolation",
    "Fault",
    "FaultClass",
    "FaultStatistics",
    "FaultType",
    "FlatGate",
    "FlatModel",
    "GateType",
    "IR_SCHEMA_VERSION",
    "Instance",
    "ModuleDef",
    "Net",
    "ParameterDef",
    "Pattern",
    "PatternSet",
    "PatternType",
    "PinDef",
    "PinDirection",
    "Port",
    "SEQUENTIAL_GATE_TYPES",
    "SOURCE_GATE_TYPES",
    "ScanChain",
    "ScanElement",
    "ScanMode",
    "TimingArc",
    "VALID_CONST_VALUES",
]
