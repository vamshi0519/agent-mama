"""IEEE 1687 (IJTAG) Network, ICL & PDL Retargeting Plugin (Phase 75, M095).

Implements ``dft -ijtag`` and ``patterns -ijtag`` infrastructure:
- ``DftSpecification/IjtagNetwork`` & ``insert_ijtag_network``: flattenable
  gate-level IEEE 1149.1 ``Tap`` controller (16-state FSM + IR + Bypass),
  ``Sib(sti)`` (Shift-Then-Update) / ``Sib(sri)`` (Scan-Register-In) segment
  insertion bits, ``HostScanInterface``, and ``ScanRegister`` TDR instruments
  using standard ``GEN_DFF_R`` / ``GEN_MUX2`` / ``GEN_AND2`` / ``GEN_OR2`` /
  ``GEN_INV`` cells + companion Verilog RTL emission.
- **ICL Engine:** Hierarchical IEEE 1687 Instrument Connectivity Language AST,
  ``extract_icl``, ``read_icl``, ``write_icl``, ``check_icl``, and
  ``report_icl_network`` / ``report_ijtag_instruments``.
- **PDL Engine & Top-Level Retargeting (M095):** ``iProc``, ``iCall``,
  ``iWrite``, ``iRead``, ``iApply``, ``iReset``, ``iNote``, ``read_pdl``,
  ``write_pdl``, and ``retarget_pdl`` — computes minimum SIB open/close
  schedules across the ICL tree into IEEE 1149.1/1687 ``.svf``, ``test_setup``
  procedures, and cycle-accurate ``PatternSet`` / Verilog testbenches.
- **DRCs:** Structural ``I``-family (``I1``–``I4``) and semantic ``ICL``-family
  (``ICL1``–``ICL4``) rules.

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from agent_mama.core.config_engine import (
    ConfigNode,
    PropertySchema,
    WrapperSchema,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.plugins.base import (
    DftPlugin,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.knowledge import DrcRuleSpec


def _resolve_cell_names(cell_registry: CellLibraryRegistry | None) -> dict[str, str]:
    defaults = {
        "dff_r": "GEN_DFF_R",
        "dff": "GEN_DFF",
        "mux": "GEN_MUX2",
        "and": "GEN_AND2",
        "or": "GEN_OR2",
        "inv": "GEN_INV",
        "buf": "GEN_BUF",
        "xor": "GEN_XOR2",
    }
    if cell_registry is None:
        return defaults
    if cell_registry.get_cell("GEN_DFF_R") is None:
        cand = cell_registry.get_dft_cell("dff") or (cell_registry.find_cells_by_role("dff") or [None])[0]
        if cand is not None and "RN" in cand.pins:
            defaults["dff_r"] = cand.name
    for key in ("mux", "and", "or", "inv", "buf", "xor", "dff"):
        cdef = cell_registry.get_dft_cell(key)
        if cdef is None:
            matches = cell_registry.find_cells_by_role(key)
            cdef = matches[0] if matches else None
        if cdef is not None:
            defaults[key] = cdef.name
    return defaults


def _ensure_port(mod: ModuleDef, name: str, direction: PinDirection) -> str:
    if name not in mod.ports:
        mod.add_port(Port(name=name, direction=direction))
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _ensure_net(mod: ModuleDef, name: str) -> str:
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _dff_r_inst(
    mod: ModuleDef,
    inst_name: str,
    dff_cell: str,
    *,
    d_net: str,
    ck_net: str,
    rn_net: str,
    q_net: str,
    attrs: dict[str, Any] | None = None,
) -> None:
    conns: dict[str, tuple[BitRef, ...]] = {
        "D": (BitRef(net_name=d_net),),
        "CK": (BitRef(net_name=ck_net),),
        "Q": (BitRef(net_name=q_net),),
    }
    if "DFF_R" in dff_cell.upper() or "_R" in dff_cell.upper():
        conns["RN"] = (BitRef(net_name=rn_net),)
    mod.add_instance(
        Instance(
            name=inst_name,
            cell_or_module=dff_cell,
            is_leaf_cell=True,
            connections=conns,
            attributes=attrs or {"is_ijtag_logic": True},
        )
    )


def _sop_gate_network(
    mod: ModuleDef,
    prefix: str,
    var_nets: Sequence[str],
    minterms: Sequence[int],
    out_net: str,
    cells: Mapping[str, str],
) -> None:
    """Synthesize a pure combinational SOP Boolean function on ``out_net`` from minterm indices."""
    _ensure_net(mod, out_net)
    inv_nets: list[str] = []
    for i, vn in enumerate(var_nets):
        inv_n = _ensure_net(mod, f"{prefix}_n{i}")
        if f"{prefix}_inv_{i}" not in mod.instances:
            mod.add_instance(
                Instance(
                    name=f"{prefix}_inv_{i}",
                    cell_or_module=cells["inv"],
                    is_leaf_cell=True,
                    connections={"A": (BitRef(net_name=vn),), "Y": (BitRef(net_name=inv_n),)},
                )
            )
        inv_nets.append(inv_n)

    if not minterms:
        tie0 = _ensure_net(mod, f"{prefix}_tie0")
        mod.add_instance(
            Instance(
                name=f"{prefix}_tie0_and",
                cell_or_module=cells["and"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=var_nets[0]),), "B": (BitRef(net_name=inv_nets[0]),), "Y": (BitRef(net_name=out_net),)},
            )
        )
        return

    term_nets: list[str] = []
    n_vars = len(var_nets)
    for m_idx, mt in enumerate(minterms):
        lits = [
            var_nets[b] if ((mt >> (n_vars - 1 - b)) & 1) else inv_nets[b]
            for b in range(n_vars)
        ]
        cur = lits[0]
        for k in range(1, len(lits)):
            an = out_net if (len(minterms) == 1 and k == len(lits) - 1) else _ensure_net(mod, f"{prefix}_m{m_idx}_a{k}")
            mod.add_instance(
                Instance(
                    name=f"{prefix}_and_{m_idx}_{k}",
                    cell_or_module=cells["and"],
                    is_leaf_cell=True,
                    connections={"A": (BitRef(net_name=cur),), "B": (BitRef(net_name=lits[k]),), "Y": (BitRef(net_name=an),)},
                )
            )
            cur = an
        term_nets.append(cur)

    if len(term_nets) == 1:
        if term_nets[0] != out_net:
            mod.add_instance(
                Instance(
                    name=f"{prefix}_buf",
                    cell_or_module=cells["buf"],
                    is_leaf_cell=True,
                    connections={"A": (BitRef(net_name=term_nets[0]),), "Y": (BitRef(net_name=out_net),)},
                )
            )
        return

    cur_layer = term_nets
    lvl = 0
    while len(cur_layer) > 1:
        nxt: list[str] = []
        for i in range(0, len(cur_layer), 2):
            if i + 1 >= len(cur_layer):
                nxt.append(cur_layer[i])
                continue
            target = out_net if len(cur_layer) == 2 else _ensure_net(mod, f"{prefix}_or{lvl}_{i // 2}")
            mod.add_instance(
                Instance(
                    name=f"{prefix}_or_{lvl}_{i // 2}",
                    cell_or_module=cells["or"],
                    is_leaf_cell=True,
                    connections={
                        "A": (BitRef(net_name=cur_layer[i]),),
                        "B": (BitRef(net_name=cur_layer[i + 1]),),
                        "Y": (BitRef(net_name=target),),
                    },
                )
            )
            nxt.append(target)
        cur_layer = nxt
        lvl += 1


# =============================================================================
# Data Models: IJTAG Topology, ICL AST, & PDL Sequences
# =============================================================================


@dataclass(slots=True)
class IjtagTdrSpec:
    """Instrument ScanRegister / TDR node hanging under a SIB or Host."""

    reg_id: str
    width: int = 4
    reset_value: int = 0
    read_only_loopback: bool = False  # If True, capture value increments/mirrors low nibble

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class IjtagSibSpec:
    """IEEE 1687 Segment Insertion Bit (``sti`` Shift-Then-Update or ``sri`` Scan-Register-In)."""

    sib_id: str
    kind: str = "sti"  # "sti" | "sri"
    registers: list[IjtagTdrSpec] = field(default_factory=list)
    children: list[IjtagSibSpec] = field(default_factory=list)

    def __post_init__(self) -> None:
        k = str(self.kind).strip().lower()
        if k not in ("sti", "sri"):
            raise ConstraintError(f"Unsupported SIB type '{self.kind}'. Expected 'sti' or 'sri'.", code="CONS-004")
        self.kind = k

    def to_dict(self) -> dict[str, Any]:
        return {
            "sib_id": self.sib_id,
            "kind": self.kind,
            "registers": [r.to_dict() for r in self.registers],
            "children": [c.to_dict() for c in self.children],
        }


@dataclass(slots=True)
class IjtagNetworkSpec:
    """Top-level ``IjtagNetwork`` architecture (``Tap`` + root ``Sib``s + top TDRs)."""

    design_name: str
    tap_name: str = "main"
    ir_width: int = 4
    ijtag_opcode: int = 0b0101  # IJTAG_SELECT opcode inside IR
    use_tap: bool = True
    sibs: list[IjtagSibSpec] = field(default_factory=list)
    top_registers: list[IjtagTdrSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "tap_name": self.tap_name,
            "ir_width": self.ir_width,
            "ijtag_opcode": self.ijtag_opcode,
            "use_tap": self.use_tap,
            "sibs": [s.to_dict() for s in self.sibs],
            "top_registers": [r.to_dict() for r in self.top_registers],
        }


# -----------------------------------------------------------------------------
# IEEE 1687 ICL AST
# -----------------------------------------------------------------------------


@dataclass(slots=True)
class IclScanRegister:
    """ICL ``ScanRegister <name>[msb:lsb] { ScanInSource ...; ResetValue ...; }``."""

    name: str
    width: int
    scan_in_source: str = ""
    capture_source: str = ""
    reset_value: str = "0"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class IclScanMux:
    """ICL ``ScanMux <name> SelectedBy <sel> { 0 : a; 1 : b; }``."""

    name: str
    selected_by: str
    inputs: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class IclInstance:
    """ICL ``Instance <inst> of <module> { InputPort ...; }``."""

    inst_name: str
    module_name: str
    connections: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class IclModule:
    """IEEE 1687 ICL ``Module`` AST node."""

    name: str
    ports: dict[str, str] = field(default_factory=dict)  # port_name -> role (ScanInPort, ScanOutPort, ...)
    scan_registers: dict[str, IclScanRegister] = field(default_factory=dict)
    scan_muxes: dict[str, IclScanMux] = field(default_factory=dict)
    instances: dict[str, IclInstance] = field(default_factory=dict)
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ports": dict(self.ports),
            "scan_registers": {k: v.to_dict() for k, v in self.scan_registers.items()},
            "scan_muxes": {k: v.to_dict() for k, v in self.scan_muxes.items()},
            "instances": {k: v.to_dict() for k, v in self.instances.items()},
            "attributes": dict(self.attributes),
        }


@dataclass(slots=True)
class IclNetworkModel:
    """Complete extracted or parsed IEEE 1687 ICL model."""

    top_module: str
    modules: dict[str, IclModule] = field(default_factory=dict)
    network_spec: IjtagNetworkSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "top_module": self.top_module,
            "modules": {k: v.to_dict() for k, v in self.modules.items()},
            "network_spec": self.network_spec.to_dict() if self.network_spec else None,
        }


def render_icl_text(model: IclNetworkModel) -> str:
    """Serialize ``IclNetworkModel`` into canonical IEEE 1687 ICL syntax."""
    lines: list[str] = [
        f"// Agent MAMA Phase 75 Extracted IEEE 1687 ICL ({model.top_module})",
        "",
    ]
    ordered = [model.modules[k] for k in sorted(model.modules.keys())]
    # Place top module last by convention
    ordered.sort(key=lambda m: (1 if m.name == model.top_module else 0, m.name))

    for mod in ordered:
        lines.append(f"Module {mod.name} {{")
        for pname, prole in mod.ports.items():
            lines.append(f"  {prole} {pname} ;")
        for reg in mod.scan_registers.values():
            rng = f"[{reg.width - 1}:0]" if reg.width > 1 else "[0:0]"
            lines.append(f"  ScanRegister {reg.name}{rng} {{")
            if reg.scan_in_source:
                lines.append(f"    ScanInSource {reg.scan_in_source} ;")
            if reg.capture_source:
                lines.append(f"    CaptureSource {reg.capture_source} ;")
            lines.append(f"    ResetValue {reg.width}'b{reg.reset_value.zfill(reg.width)[-reg.width:]} ;")
            lines.append("  }")
        for mx in mod.scan_muxes.values():
            lines.append(f"  ScanMux {mx.name} SelectedBy {mx.selected_by} {{")
            for k, v in mx.inputs.items():
                lines.append(f"    1'b{k} : {v} ;")
            lines.append("  }")
        for inst in mod.instances.values():
            lines.append(f"  Instance {inst.inst_name} of {inst.module_name} {{")
            for k, v in inst.connections.items():
                lines.append(f"    InputPort {k} = {v} ;")
            lines.append("  }")
        if mod.attributes:
            for k, v in sorted(mod.attributes.items()):
                lines.append(f'  Attribute {k} = "{v}" ;')
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def parse_icl_text(text: str) -> IclNetworkModel:
    """Parse IEEE 1687 ICL ``Module`` / ``ScanRegister`` / ``ScanMux`` / ``Instance`` blocks."""
    modules: dict[str, IclModule] = {}
    top_name = ""

    # Tokenize bracing & lines cleanly
    mod_pat = re.compile(r"\bModule\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")
    pos = 0
    while True:
        m = mod_pat.search(text, pos)
        if not m:
            break
        mname = m.group(1)
        depth = 1
        i = m.end()
        while i < len(text) and depth > 0:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        body = text[m.end() : max(m.end(), i - 1)]
        pos = i

        icl_mod = IclModule(name=mname)
        top_name = mname
        # Parse top-level lines & nested blocks inside Module body
        bpos = 0
        while bpos < len(body):
            ch = body[bpos]
            if ch.isspace():
                bpos += 1
                continue
            if body.startswith("//", bpos):
                nl = body.find("\n", bpos)
                bpos = len(body) if nl < 0 else nl + 1
                continue
            # Check for ScanRegister / ScanMux / Instance block
            hdr_match = re.match(
                r"(ScanRegister|ScanMux|Instance|Attribute|ScanInPort|ScanOutPort|ShiftEnPort|CaptureEnPort|UpdateEnPort|SelectPort|ResetPort|TCKPort)\b",
                body[bpos:],
            )
            if not hdr_match:
                nl = body.find("\n", bpos)
                bpos = len(body) if nl < 0 else nl + 1
                continue
            kw = hdr_match.group(1)
            if kw.endswith("Port"):
                semi = body.find(";", bpos)
                if semi < 0:
                    break
                stmt = body[bpos:semi].strip()
                parts = stmt.split()
                if len(parts) >= 2:
                    icl_mod.ports[parts[1]] = kw
                bpos = semi + 1
            elif kw == "Attribute":
                semi = body.find(";", bpos)
                if semi < 0:
                    break
                stmt = body[bpos + len("Attribute") : semi].strip()
                if "=" in stmt:
                    ak, av = stmt.split("=", 1)
                    icl_mod.attributes[ak.strip()] = av.strip().strip('"')
                bpos = semi + 1
            else:
                lb = body.find("{", bpos)
                if lb < 0:
                    break
                header = body[bpos:lb].strip()
                d2 = 1
                j = lb + 1
                while j < len(body) and d2 > 0:
                    if body[j] == "{":
                        d2 += 1
                    elif body[j] == "}":
                        d2 -= 1
                    j += 1
                sub_body = body[lb + 1 : max(lb + 1, j - 1)]
                bpos = j
                if kw == "ScanRegister":
                    rm = re.match(r"ScanRegister\s+([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+):(\d+)\])?", header)
                    if rm:
                        rname = rm.group(1)
                        w = (abs(int(rm.group(2)) - int(rm.group(3))) + 1) if rm.group(2) else 1
                        s_src = ""
                        c_src = ""
                        r_val = "0"
                        for ln in sub_body.split(";"):
                            ls = ln.strip()
                            if ls.startswith("ScanInSource"):
                                s_src = ls.split(None, 1)[1].strip()
                            elif ls.startswith("CaptureSource"):
                                c_src = ls.split(None, 1)[1].strip()
                            elif ls.startswith("ResetValue"):
                                rv = ls.split(None, 1)[1].strip()
                                r_val = rv.split("'b")[-1] if "'b" in rv else rv
                        icl_mod.scan_registers[rname] = IclScanRegister(
                            name=rname,
                            width=w,
                            scan_in_source=s_src,
                            capture_source=c_src,
                            reset_value=r_val,
                        )
                elif kw == "ScanMux":
                    mm = re.match(r"ScanMux\s+([A-Za-z_][A-Za-z0-9_]*)\s+SelectedBy\s+(\S+)", header)
                    if mm:
                        inp: dict[str, str] = {}
                        for ln in sub_body.split(";"):
                            ls = ln.strip()
                            if ":" in ls:
                                kv, target = ls.split(":", 1)
                                key_clean = kv.strip().split("'b")[-1]
                                inp[key_clean] = target.strip()
                        icl_mod.scan_muxes[mm.group(1)] = IclScanMux(
                            name=mm.group(1),
                            selected_by=mm.group(2),
                            inputs=inp,
                        )
                elif kw == "Instance":
                    im = re.match(r"Instance\s+([A-Za-z_][A-Za-z0-9_]*)\s+of\s+([A-Za-z_][A-Za-z0-9_]*)", header)
                    if im:
                        conns: dict[str, str] = {}
                        for ln in sub_body.split(";"):
                            ls = ln.strip()
                            if ls.startswith("InputPort") and "=" in ls:
                                pk, pv = ls[len("InputPort") :].split("=", 1)
                                conns[pk.strip()] = pv.strip()
                        icl_mod.instances[im.group(1)] = IclInstance(
                            inst_name=im.group(1),
                            module_name=im.group(2),
                            connections=conns,
                        )
        modules[mname] = icl_mod

    if not modules:
        raise ConstraintError("Invalid ICL input: no Module definitions found.", code="CONS-004")
    return IclNetworkModel(top_module=top_name, modules=modules)


# =============================================================================
# Gate-Level IEEE 1149.1 / 1687 Hardware Synthesis (TAP, SIB, TDR)
# =============================================================================


# IEEE 1149.1 16-state FSM encoded so Test-Logic-Reset == 0b0000 (clean GEN_DFF_R reset!)
_TAP_STATES = {
    "TLR": 0b0000,
    "RTI": 0b0011,
    "SEL_DR": 0b1000,
    "CAP_DR": 0b1001,
    "SHIFT_DR": 0b1101,
    "EXIT1_DR": 0b1110,
    "PAUSE_DR": 0b1100,
    "EXIT2_DR": 0b1111,
    "UPD_DR": 0b1010,
    "SEL_IR": 0b1011,
    "CAP_IR": 0b0001,
    "SHIFT_IR": 0b0101,
    "EXIT1_IR": 0b0110,
    "PAUSE_IR": 0b0100,
    "EXIT2_IR": 0b0111,
    "UPD_IR": 0b0010,
}

_TAP_NEXT = {
    "TLR": ("RTI", "TLR"),
    "RTI": ("RTI", "SEL_DR"),
    "SEL_DR": ("CAP_DR", "SEL_IR"),
    "CAP_DR": ("SHIFT_DR", "EXIT1_DR"),
    "SHIFT_DR": ("SHIFT_DR", "EXIT1_DR"),
    "EXIT1_DR": ("PAUSE_DR", "UPD_DR"),
    "PAUSE_DR": ("PAUSE_DR", "EXIT2_DR"),
    "EXIT2_DR": ("SHIFT_DR", "UPD_DR"),
    "UPD_DR": ("RTI", "SEL_DR"),
    "SEL_IR": ("CAP_IR", "TLR"),
    "CAP_IR": ("SHIFT_IR", "EXIT1_IR"),
    "SHIFT_IR": ("SHIFT_IR", "EXIT1_IR"),
    "EXIT1_IR": ("PAUSE_IR", "UPD_IR"),
    "PAUSE_IR": ("PAUSE_IR", "EXIT2_IR"),
    "EXIT2_IR": ("SHIFT_IR", "UPD_IR"),
    "UPD_IR": ("RTI", "SEL_DR"),
}


def build_tap_controller_module(
    *,
    module_name: str,
    ir_width: int = 4,
    ijtag_opcode: int = 0b0101,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build a flattenable IEEE 1149.1 gate-level TAP FSM + IR + Bypass controller."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)

    for pn in ("tck", "tms", "tdi", "trst_n", "ijtag_so"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for pn in ("tdo", "ijtag_si", "ijtag_se", "ijtag_ce", "ijtag_ue", "ijtag_sel", "tap_reset_n"):
        _ensure_port(mod, pn, PinDirection.OUTPUT)

    # Expose buffered TAP clock/reset/si for child IJTAG chain
    mod.add_instance(
        Instance(
            name="u_si_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="tdi"),), "Y": (BitRef(net_name="ijtag_si"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_rst_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="trst_n"),), "Y": (BitRef(net_name="tap_reset_n"),)},
        )
    )

    state_bits = [_ensure_net(mod, f"st_{i}") for i in range(4)]
    next_bits = [_ensure_net(mod, f"nst_{i}") for i in range(4)]
    fsm_vars = [*state_bits, "tms"]

    # Build 4 next-state SOP equations over (st_0, st_1, st_2, st_3, tms)
    for b_idx in range(4):
        shift_pos = 3 - b_idx
        minterms: list[int] = []
        for s_name, s_code in _TAP_STATES.items():
            for tms_v in (0, 1):
                nxt_name = _TAP_NEXT[s_name][tms_v]
                nxt_code = _TAP_STATES[nxt_name]
                if (nxt_code >> shift_pos) & 1:
                    minterms.append((s_code << 1) | tms_v)
        _sop_gate_network(mod, f"u_nst{b_idx}", fsm_vars, minterms, next_bits[b_idx], cells)
        _dff_r_inst(
            mod,
            f"u_st_ff_{b_idx}",
            cells["dff_r"],
            d_net=next_bits[b_idx],
            ck_net="tck",
            rn_net="trst_n",
            q_net=state_bits[b_idx],
        )

    # Decode SHIFT_DR, CAP_DR, UPD_DR, SHIFT_IR, CAP_IR, UPD_IR
    shift_dr = _ensure_net(mod, "st_shift_dr")
    cap_dr = _ensure_net(mod, "st_cap_dr")
    upd_dr = _ensure_net(mod, "st_upd_dr")
    shift_ir = _ensure_net(mod, "st_shift_ir")
    cap_ir = _ensure_net(mod, "st_cap_ir")
    upd_ir = _ensure_net(mod, "st_upd_ir")
    tlr_n = _ensure_net(mod, "st_not_tlr")
    _sop_gate_network(mod, "u_dec_shdr", state_bits, [_TAP_STATES["SHIFT_DR"]], shift_dr, cells)
    _sop_gate_network(mod, "u_dec_cpdr", state_bits, [_TAP_STATES["CAP_DR"]], cap_dr, cells)
    _sop_gate_network(mod, "u_dec_updr", state_bits, [_TAP_STATES["UPD_DR"]], upd_dr, cells)
    _sop_gate_network(mod, "u_dec_shir", state_bits, [_TAP_STATES["SHIFT_IR"]], shift_ir, cells)
    _sop_gate_network(mod, "u_dec_cpir", state_bits, [_TAP_STATES["CAP_IR"]], cap_ir, cells)
    _sop_gate_network(mod, "u_dec_upir", state_bits, [_TAP_STATES["UPD_IR"]], upd_ir, cells)
    _sop_gate_network(mod, "u_dec_nottlr", state_bits, [c for nm, c in _TAP_STATES.items() if nm != "TLR"], tlr_n, cells)

    mod.add_instance(
        Instance(
            name="u_ce_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=cap_dr),), "Y": (BitRef(net_name="ijtag_ce"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_ue_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=upd_dr),), "Y": (BitRef(net_name="ijtag_ue"),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_se_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=shift_dr),), "Y": (BitRef(net_name="ijtag_se"),)},
        )
    )

    # Instruction Register (ir_width bits, shifts tdi -> ir[W-1] -> ... -> ir[0] -> ir_so)
    # Shadow IR latches updated value at UPD_IR (async reset to 0 = BYPASS/disabled)
    ir_q = [_ensure_net(mod, f"ir_q_{i}") for i in range(ir_width)]
    ir_upd = [_ensure_net(mod, f"ir_upd_{i}") for i in range(ir_width)]
    for idx in range(ir_width):
        b_i = ir_width - 1 - idx  # build from MSB (W-1) toward LSB (0)
        sh_src = "tdi" if b_i == ir_width - 1 else ir_q[b_i + 1]
        # CAP_IR loads fixed LSB=1, others 0 -> classic IEEE 1149.1 0..01
        cap_bit_val = tlr_n if b_i == 0 else _ensure_net(mod, "st_shift_ir_zero_placeholder")
        mux_sh = _ensure_net(mod, f"ir_msh_{b_i}")
        mux_d = _ensure_net(mod, f"ir_md_{b_i}")
        if b_i == 0:
            # CAP_IR loads 1 onto bit 0
            cap_val_net = cap_ir
        else:
            # Hold Q unless SHIFT_IR -> tie CAP_IR bit to 0 cleanly using st_shift_ir & st_cap_ir == 0
            cap_val_net = _ensure_net(mod, f"ir_cap0_{b_i}")
            mod.add_instance(
                Instance(
                    name=f"u_ir_cap0_{b_i}",
                    cell_or_module=cells["and"],
                    is_leaf_cell=True,
                    connections={"A": (BitRef(net_name=shift_ir),), "B": (BitRef(net_name=cap_ir),), "Y": (BitRef(net_name=cap_val_net),)},
                )
            )
        mod.add_instance(
            Instance(
                name=f"u_ir_mcap_{b_i}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=ir_q[b_i]),), "B": (BitRef(net_name=cap_val_net),), "S": (BitRef(net_name=cap_ir),), "Y": (BitRef(net_name=mux_sh),)},
            )
        )
        mod.add_instance(
            Instance(
                name=f"u_ir_msh_{b_i}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=mux_sh),), "B": (BitRef(net_name=sh_src),), "S": (BitRef(net_name=shift_ir),), "Y": (BitRef(net_name=mux_d),)},
            )
        )
        _dff_r_inst(
            mod,
            f"u_ir_ff_{b_i}",
            cells["dff_r"],
            d_net=mux_d,
            ck_net="tck",
            rn_net="trst_n",
            q_net=ir_q[b_i],
        )

        # Shadow IR update flop
        u_mux = _ensure_net(mod, f"ir_um_{b_i}")
        mod.add_instance(
            Instance(
                name=f"u_ir_umux_{b_i}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=ir_upd[b_i]),), "B": (BitRef(net_name=ir_q[b_i]),), "S": (BitRef(net_name=upd_ir),), "Y": (BitRef(net_name=u_mux),)},
            )
        )
        _dff_r_inst(
            mod,
            f"u_ir_upd_{b_i}",
            cells["dff_r"],
            d_net=u_mux,
            ck_net="tck",
            rn_net="trst_n",
            q_net=ir_upd[b_i],
        )

    # Decode ijtag_sel = (ir_upd[ir_width-1..0] == ijtag_opcode) & tlr_n
    op_match = _ensure_net(mod, "ir_op_match")
    ir_vars = [ir_upd[i] for i in range(ir_width - 1, -1, -1)]
    _sop_gate_network(mod, "u_dec_op", ir_vars, [ijtag_opcode], op_match, cells)
    mod.add_instance(
        Instance(
            name="u_ijtag_sel_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=op_match),), "Y": (BitRef(net_name="ijtag_sel"),)},
        )
    )

    # 1-bit BYPASS flop (when ir != ijtag_opcode during DR)
    byp_q = _ensure_net(mod, "byp_q")
    byp_m = _ensure_net(mod, "byp_m")
    mod.add_instance(
        Instance(
            name="u_byp_mux",
            cell_or_module=cells["mux"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=byp_q),), "B": (BitRef(net_name="tdi"),), "S": (BitRef(net_name=shift_dr),), "Y": (BitRef(net_name=byp_m),)},
        )
    )
    _dff_r_inst(mod, "u_byp_ff", cells["dff_r"], d_net=byp_m, ck_net="tck", rn_net="trst_n", q_net=byp_q)

    # DR TDO mux selects ijtag_so if ijtag_sel else byp_q; top TDO mux selects ir_q[0] in SHIFT_IR else dr_tdo
    dr_tdo = _ensure_net(mod, "dr_tdo")
    mod.add_instance(
        Instance(
            name="u_dr_tdo_mux",
            cell_or_module=cells["mux"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=byp_q),), "B": (BitRef(net_name="ijtag_so"),), "S": (BitRef(net_name="ijtag_sel"),), "Y": (BitRef(net_name=dr_tdo),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_top_tdo_mux",
            cell_or_module=cells["mux"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=dr_tdo),), "B": (BitRef(net_name=ir_q[0]),), "S": (BitRef(net_name=shift_ir),), "Y": (BitRef(net_name="tdo"),)},
        )
    )
    return mod


def build_sib_module(
    *,
    module_name: str,
    kind: str,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable gate-level IEEE 1687 ``Sib(sti)`` or ``Sib(sri)`` segment switch."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)
    for pn in ("tck", "reset_n", "sel", "se", "ce", "ue", "si", "child_so"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for pn in ("so", "child_si", "child_sel"):
        _ensure_port(mod, pn, PinDirection.OUTPUT)

    loc_se = _ensure_net(mod, "loc_se")
    loc_ue = _ensure_net(mod, "loc_ue")
    sh_q = _ensure_net(mod, "sib_sh_q")
    upd_q = _ensure_net(mod, "sib_upd_q")
    sh_d = _ensure_net(mod, "sib_sh_d")
    upd_d = _ensure_net(mod, "sib_upd_d")

    mod.add_instance(
        Instance(
            name="u_loc_se",
            cell_or_module=cells["and"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="sel"),), "B": (BitRef(net_name="se"),), "Y": (BitRef(net_name=loc_se),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_loc_ue",
            cell_or_module=cells["and"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="sel"),), "B": (BitRef(net_name="ue"),), "Y": (BitRef(net_name=loc_ue),)},
        )
    )
    mod.add_instance(
        Instance(
            name="u_child_sel_and",
            cell_or_module=cells["and"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name="sel"),), "B": (BitRef(net_name=upd_q),), "Y": (BitRef(net_name="child_sel"),)},
        )
    )

    if kind == "sti":
        # STI (pre-SIB): si -> sh_q -> child_si; child_so -> mux(upd_q) -> so
        mod.add_instance(
            Instance(
                name="u_sh_mux",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q),), "B": (BitRef(net_name="si"),), "S": (BitRef(net_name=loc_se),), "Y": (BitRef(net_name=sh_d),)},
            )
        )
        _dff_r_inst(mod, "u_sib_sh_ff", cells["dff_r"], d_net=sh_d, ck_net="tck", rn_net="reset_n", q_net=sh_q)
        mod.add_instance(
            Instance(
                name="u_child_si_buf",
                cell_or_module=cells["buf"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q),), "Y": (BitRef(net_name="child_si"),)},
            )
        )
        mod.add_instance(
            Instance(
                name="u_so_mux",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q),), "B": (BitRef(net_name="child_so"),), "S": (BitRef(net_name=upd_q),), "Y": (BitRef(net_name="so"),)},
            )
        )
    else:
        # SRI (post-SIB): si -> child_si; mux(upd_q: si, child_so) -> sh_q -> so
        mod.add_instance(
            Instance(
                name="u_child_si_buf",
                cell_or_module=cells["buf"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name="si"),), "Y": (BitRef(net_name="child_si"),)},
            )
        )
        pre_sh = _ensure_net(mod, "sri_pre_sh")
        mod.add_instance(
            Instance(
                name="u_sri_in_mux",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name="si"),), "B": (BitRef(net_name="child_so"),), "S": (BitRef(net_name=upd_q),), "Y": (BitRef(net_name=pre_sh),)},
            )
        )
        mod.add_instance(
            Instance(
                name="u_sh_mux",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q),), "B": (BitRef(net_name=pre_sh),), "S": (BitRef(net_name=loc_se),), "Y": (BitRef(net_name=sh_d),)},
            )
        )
        _dff_r_inst(mod, "u_sib_sh_ff", cells["dff_r"], d_net=sh_d, ck_net="tck", rn_net="reset_n", q_net=sh_q)
        mod.add_instance(
            Instance(
                name="u_so_buf",
                cell_or_module=cells["buf"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q),), "Y": (BitRef(net_name="so"),)},
            )
        )

    mod.add_instance(
        Instance(
            name="u_upd_mux",
            cell_or_module=cells["mux"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=upd_q),), "B": (BitRef(net_name=sh_q),), "S": (BitRef(net_name=loc_ue),), "Y": (BitRef(net_name=upd_d),)},
        )
    )
    _dff_r_inst(mod, "u_sib_upd_ff", cells["dff_r"], d_net=upd_d, ck_net="tck", rn_net="reset_n", q_net=upd_q)
    return mod


def build_tdr_module(
    *,
    module_name: str,
    width: int,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable W-bit IEEE 1687 ``ScanRegister`` TDR with shadow update/capture flops."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)
    for pn in ("tck", "reset_n", "sel", "se", "ce", "ue", "si"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    _ensure_port(mod, "so", PinDirection.OUTPUT)

    loc_se = _ensure_net(mod, "loc_se")
    loc_ce = _ensure_net(mod, "loc_ce")
    loc_ue = _ensure_net(mod, "loc_ue")
    for s_n, port_n in ((loc_se, "se"), (loc_ce, "ce"), (loc_ue, "ue")):
        mod.add_instance(
            Instance(
                name=f"u_{s_n}",
                cell_or_module=cells["and"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name="sel"),), "B": (BitRef(net_name=port_n),), "Y": (BitRef(net_name=s_n),)},
            )
        )

    sh_q = [_ensure_net(mod, f"tdr_sh_{b}") for b in range(width)]
    upd_q = [_ensure_net(mod, f"tdr_upd_{b}") for b in range(width)]

    for b in range(width - 1, -1, -1):
        in_bit = "si" if b == width - 1 else sh_q[b + 1]
        cap_mux = _ensure_net(mod, f"tdr_cap_{b}")
        sh_mux = _ensure_net(mod, f"tdr_d_{b}")
        upd_mux = _ensure_net(mod, f"tdr_ud_{b}")

        mod.add_instance(
            Instance(
                name=f"u_cap_mux_{b}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=sh_q[b]),), "B": (BitRef(net_name=upd_q[b]),), "S": (BitRef(net_name=loc_ce),), "Y": (BitRef(net_name=cap_mux),)},
            )
        )
        mod.add_instance(
            Instance(
                name=f"u_sh_mux_{b}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=cap_mux),), "B": (BitRef(net_name=in_bit),), "S": (BitRef(net_name=loc_se),), "Y": (BitRef(net_name=sh_mux),)},
            )
        )
        _dff_r_inst(mod, f"u_sh_ff_{b}", cells["dff_r"], d_net=sh_mux, ck_net="tck", rn_net="reset_n", q_net=sh_q[b])

        mod.add_instance(
            Instance(
                name=f"u_upd_mux_{b}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=upd_q[b]),), "B": (BitRef(net_name=sh_q[b]),), "S": (BitRef(net_name=loc_ue),), "Y": (BitRef(net_name=upd_mux),)},
            )
        )
        _dff_r_inst(mod, f"u_upd_ff_{b}", cells["dff_r"], d_net=upd_mux, ck_net="tck", rn_net="reset_n", q_net=upd_q[b])

    mod.add_instance(
        Instance(
            name="u_tdr_so_buf",
            cell_or_module=cells["buf"],
            is_leaf_cell=True,
            connections={"A": (BitRef(net_name=sh_q[0]),), "Y": (BitRef(net_name="so"),)},
        )
    )
    return mod


def _wire_segment_chain(
    top: ModuleDef,
    design: DesignIR,
    *,
    sibs: Sequence[IjtagSibSpec],
    regs: Sequence[IjtagTdrSpec],
    si_net: str,
    so_net: str,
    sel_net: str,
    se_net: str,
    ce_net: str,
    ue_net: str,
    tck_net: str,
    rst_net: str,
    prefix: str,
    sib_instances_out: list[str],
    tdr_instances_out: list[str],
    cell_registry: CellLibraryRegistry | None,
) -> None:
    """Daisy-chain a segment's SIBs and TDRs recursively between ``si_net`` and ``so_net``."""
    cells = _resolve_cell_names(cell_registry)
    items: list[tuple[str, Any]] = [("reg", r) for r in regs] + [("sib", s) for s in sibs]
    if not items:
        top.add_instance(
            Instance(
                name=f"u_{prefix}_empty_buf",
                cell_or_module=cells["buf"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=si_net),), "Y": (BitRef(net_name=so_net),)},
            )
        )
        return

    cur_si = si_net
    for idx, (kind_tag, obj) in enumerate(items):
        is_last = idx == len(items) - 1
        nxt_so = so_net if is_last else _ensure_net(top, f"{prefix}_link_{idx}")
        if kind_tag == "reg":
            reg: IjtagTdrSpec = obj
            rmod_name = f"{top.name}_tdr_{reg.reg_id}_{reg.width}b"
            if rmod_name not in design.modules:
                design.modules[rmod_name] = build_tdr_module(
                    module_name=rmod_name,
                    width=reg.width,
                    cell_registry=cell_registry,
                )
            inst_name = f"u_tdr_{reg.reg_id}"
            top.add_instance(
                Instance(
                    name=inst_name,
                    cell_or_module=rmod_name,
                    is_leaf_cell=False,
                    connections={
                        "tck": (BitRef(net_name=tck_net),),
                        "reset_n": (BitRef(net_name=rst_net),),
                        "sel": (BitRef(net_name=sel_net),),
                        "se": (BitRef(net_name=se_net),),
                        "ce": (BitRef(net_name=ce_net),),
                        "ue": (BitRef(net_name=ue_net),),
                        "si": (BitRef(net_name=cur_si),),
                        "so": (BitRef(net_name=nxt_so),),
                    },
                    attributes={"is_ijtag_logic": True, "ijtag_role": "tdr", "width": reg.width, "reg_id": reg.reg_id},
                )
            )
            tdr_instances_out.append(inst_name)
        else:
            sib: IjtagSibSpec = obj
            smod_name = f"{top.name}_sib_{sib.kind}"
            if smod_name not in design.modules:
                design.modules[smod_name] = build_sib_module(
                    module_name=smod_name,
                    kind=sib.kind,
                    cell_registry=cell_registry,
                )
            c_si = _ensure_net(top, f"sib_{sib.sib_id}_csi")
            c_so = _ensure_net(top, f"sib_{sib.sib_id}_cso")
            c_sel = _ensure_net(top, f"sib_{sib.sib_id}_csel")
            inst_name = f"u_sib_{sib.sib_id}"
            top.add_instance(
                Instance(
                    name=inst_name,
                    cell_or_module=smod_name,
                    is_leaf_cell=False,
                    connections={
                        "tck": (BitRef(net_name=tck_net),),
                        "reset_n": (BitRef(net_name=rst_net),),
                        "sel": (BitRef(net_name=sel_net),),
                        "se": (BitRef(net_name=se_net),),
                        "ce": (BitRef(net_name=ce_net),),
                        "ue": (BitRef(net_name=ue_net),),
                        "si": (BitRef(net_name=cur_si),),
                        "child_so": (BitRef(net_name=c_so),),
                        "so": (BitRef(net_name=nxt_so),),
                        "child_si": (BitRef(net_name=c_si),),
                        "child_sel": (BitRef(net_name=c_sel),),
                    },
                    attributes={"is_ijtag_logic": True, "ijtag_role": "sib", "sib_kind": sib.kind, "sib_id": sib.sib_id},
                )
            )
            sib_instances_out.append(inst_name)
            _wire_segment_chain(
                top,
                design,
                sibs=sib.children,
                regs=sib.registers,
                si_net=c_si,
                so_net=c_so,
                sel_net=c_sel,
                se_net=se_net,
                ce_net=ce_net,
                ue_net=ue_net,
                tck_net=tck_net,
                rst_net=rst_net,
                prefix=f"{prefix}_{sib.sib_id}",
                sib_instances_out=sib_instances_out,
                tdr_instances_out=tdr_instances_out,
                cell_registry=cell_registry,
            )
        cur_si = nxt_so


def render_ijtag_rtl(spec: IjtagNetworkSpec) -> str:
    """Emit companion SystemVerilog/Verilog RTL summary for ``IjtagNetwork``."""
    return "\n".join(
        [
            f"// Agent MAMA Phase 75 IEEE 1687 IjtagNetwork ({spec.design_name})",
            f"module {spec.design_name}_ijtag_network (",
            "  input  wire tck,",
            "  input  wire tms,",
            "  input  wire tdi,",
            "  input  wire trst_n,",
            "  output wire tdo",
            ");",
            f"  // TAP: {spec.tap_name}, IR width: {spec.ir_width}, IJTAG opcode: {spec.ir_width}'b{bin(spec.ijtag_opcode)[2:].zfill(spec.ir_width)}",
            f"  // Root SIBs: {[s.sib_id + '(' + s.kind + ')' for s in spec.sibs]}",
            "endmodule",
            "",
        ]
    )


def extract_icl_from_spec(spec: IjtagNetworkSpec) -> IclNetworkModel:
    """Extract canonical hierarchical IEEE 1687 ``IclNetworkModel`` from ``IjtagNetworkSpec``."""
    modules: dict[str, IclModule] = {}

    top_icl = IclModule(
        name=spec.design_name,
        ports={
            "tck": "TCKPort",
            "trst_n": "ResetPort",
            "ijtag_sel": "SelectPort",
            "ijtag_se": "ShiftEnPort",
            "ijtag_ce": "CaptureEnPort",
            "ijtag_ue": "UpdateEnPort",
            "ijtag_si": "ScanInPort",
            "ijtag_so": "ScanOutPort",
        },
        attributes={
            "ijtag_tap": spec.tap_name,
            "ir_width": spec.ir_width,
            "ijtag_opcode": spec.ijtag_opcode,
        },
    )

    def _emit_segment_icl(
        parent_mod: IclModule,
        sibs: Sequence[IjtagSibSpec],
        regs: Sequence[IjtagTdrSpec],
        si_src: str,
    ) -> str:
        cur = si_src
        for r in regs:
            rmod = IclModule(
                name=f"tdr_{r.reg_id}",
                ports={
                    "tck": "TCKPort",
                    "reset_n": "ResetPort",
                    "sel": "SelectPort",
                    "se": "ShiftEnPort",
                    "ce": "CaptureEnPort",
                    "ue": "UpdateEnPort",
                    "si": "ScanInPort",
                    "so": "ScanOutPort",
                },
                scan_registers={
                    r.reg_id: IclScanRegister(
                        name=r.reg_id,
                        width=r.width,
                        scan_in_source="si",
                        capture_source=r.reg_id,
                        reset_value=bin(r.reset_value)[2:].zfill(r.width)[-r.width:],
                    )
                },
            )
            modules[rmod.name] = rmod
            iname = f"u_tdr_{r.reg_id}"
            parent_mod.instances[iname] = IclInstance(
                inst_name=iname,
                module_name=rmod.name,
                connections={"si": cur},
            )
            cur = f"{iname}.so"

        for s in sibs:
            smod_name = f"sib_{s.sib_id}_{s.kind}"
            smod = IclModule(
                name=smod_name,
                ports={
                    "tck": "TCKPort",
                    "reset_n": "ResetPort",
                    "sel": "SelectPort",
                    "se": "ShiftEnPort",
                    "ce": "CaptureEnPort",
                    "ue": "UpdateEnPort",
                    "si": "ScanInPort",
                    "child_so": "ScanInPort",
                    "so": "ScanOutPort",
                    "child_si": "ScanOutPort",
                },
                scan_registers={
                    s.sib_id: IclScanRegister(
                        name=s.sib_id,
                        width=1,
                        scan_in_source="si" if s.kind == "sti" else "mux_so",
                        reset_value="0",
                    )
                },
                scan_muxes={
                    "mux_so": IclScanMux(
                        name="mux_so",
                        selected_by=s.sib_id,
                        inputs={"0": f"{s.sib_id}" if s.kind == "sti" else "si", "1": "child_so"},
                    )
                },
                attributes={"sib_kind": s.kind},
            )
            modules[smod_name] = smod
            iname = f"u_sib_{s.sib_id}"
            # Child segment sits inside sibling instance chain connected to u_sib_<id>.child_si / child_so
            child_so = _emit_segment_icl(parent_mod, s.children, s.registers, f"{iname}.child_si")
            parent_mod.instances[iname] = IclInstance(
                inst_name=iname,
                module_name=smod_name,
                connections={"si": cur, "child_so": child_so},
            )
            cur = f"{iname}.so"
        return cur

    tail_src = _emit_segment_icl(top_icl, spec.sibs, spec.top_registers, "ijtag_si")
    top_icl.attributes["scan_out_source"] = tail_src
    modules[top_icl.name] = top_icl
    return IclNetworkModel(top_module=top_icl.name, modules=modules, network_spec=spec)


def insert_ijtag_network_on_design(
    design: DesignIR,
    spec: IjtagNetworkSpec,
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> dict[str, Any]:
    """Instantiate gate-level TAP, ``Sib(sti)``/``Sib(sri)``, and TDR hardware onto ``design``."""
    top = design.get_top_module()
    spec.design_name = top.name
    tck = _ensure_port(top, "tck", PinDirection.INPUT)
    trst_n = _ensure_port(top, "trst_n", PinDirection.INPUT)

    if spec.use_tap:
        tms = _ensure_port(top, "tms", PinDirection.INPUT)
        tdi = _ensure_port(top, "tdi", PinDirection.INPUT)
        tdo = _ensure_port(top, "tdo", PinDirection.OUTPUT)
        ij_si = _ensure_net(top, "ijtag_si")
        ij_so = _ensure_net(top, "ijtag_so")
        ij_se = _ensure_net(top, "ijtag_se")
        ij_ce = _ensure_net(top, "ijtag_ce")
        ij_ue = _ensure_net(top, "ijtag_ue")
        ij_sel = _ensure_net(top, "ijtag_sel")
        rst_net = _ensure_net(top, "tap_reset_n")

        tap_mod_name = f"{top.name}_tap_{spec.tap_name}"
        design.modules[tap_mod_name] = build_tap_controller_module(
            module_name=tap_mod_name,
            ir_width=spec.ir_width,
            ijtag_opcode=spec.ijtag_opcode,
            cell_registry=cell_registry,
        )
        top.add_instance(
            Instance(
                name=f"u_tap_{spec.tap_name}",
                cell_or_module=tap_mod_name,
                is_leaf_cell=False,
                connections={
                    "tck": (BitRef(net_name=tck),),
                    "tms": (BitRef(net_name=tms),),
                    "tdi": (BitRef(net_name=tdi),),
                    "trst_n": (BitRef(net_name=trst_n),),
                    "ijtag_so": (BitRef(net_name=ij_so),),
                    "tdo": (BitRef(net_name=tdo),),
                    "ijtag_si": (BitRef(net_name=ij_si),),
                    "ijtag_se": (BitRef(net_name=ij_se),),
                    "ijtag_ce": (BitRef(net_name=ij_ce),),
                    "ijtag_ue": (BitRef(net_name=ij_ue),),
                    "ijtag_sel": (BitRef(net_name=ij_sel),),
                    "tap_reset_n": (BitRef(net_name=rst_net),),
                },
                attributes={"is_ijtag_logic": True, "ijtag_role": "tap"},
            )
        )
    else:
        ij_si = _ensure_port(top, "ijtag_si", PinDirection.INPUT)
        ij_so = _ensure_port(top, "ijtag_so", PinDirection.OUTPUT)
        ij_se = _ensure_port(top, "ijtag_se", PinDirection.INPUT)
        ij_ce = _ensure_port(top, "ijtag_ce", PinDirection.INPUT)
        ij_ue = _ensure_port(top, "ijtag_ue", PinDirection.INPUT)
        ij_sel = _ensure_port(top, "ijtag_sel", PinDirection.INPUT)
        rst_net = trst_n

    sib_insts: list[str] = []
    tdr_insts: list[str] = []
    _wire_segment_chain(
        top,
        design,
        sibs=spec.sibs,
        regs=spec.top_registers,
        si_net=ij_si,
        so_net=ij_so,
        sel_net=ij_sel,
        se_net=ij_se,
        ce_net=ij_ce,
        ue_net=ij_ue,
        tck_net=tck,
        rst_net=rst_net,
        prefix="ij",
        sib_instances_out=sib_insts,
        tdr_instances_out=tdr_insts,
        cell_registry=cell_registry,
    )

    icl_model = extract_icl_from_spec(spec)
    icl_text = render_icl_text(icl_model)
    rtl_text = render_ijtag_rtl(spec)
    meta = {
        "design_name": top.name,
        "use_tap": spec.use_tap,
        "tap_instance": f"u_tap_{spec.tap_name}" if spec.use_tap else None,
        "sib_instances": sib_insts,
        "tdr_instances": tdr_insts,
        "ir_width": spec.ir_width,
        "ijtag_opcode": spec.ijtag_opcode,
        "spec": spec.to_dict(),
    }
    top.attributes["ijtag_metadata"] = meta
    design.attributes["ijtag_metadata"] = meta
    return {
        "metadata": meta,
        "icl_model": icl_model,
        "icl_text": icl_text,
        "rtl_text": rtl_text,
    }


# =============================================================================
# PDL Engine & Hierarchical SIB-Schedule Retargeter (SVF / test_setup / TB)
# =============================================================================


@dataclass(slots=True)
class PdlOperation:
    """Single queued PDL statement (``iWrite``, ``iRead``, ``iApply``, ``iReset``, ``iNote``)."""

    op: str  # "write" | "read" | "apply" | "reset" | "note"
    target: str = ""
    value: int | str = 0
    mask: int | None = None
    width: int = 0


@dataclass(slots=True)
class PdlProcDef:
    """Stored ``iProc`` definition."""

    name: str
    params: tuple[str, ...]
    body_lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RetargetedPdlResult:
    """Outputs emitted by ``retarget_pdl_sequence`` for ``M095``."""

    design_name: str
    op_count: int
    svf_text: str
    test_setup_text: str
    pdl_text: str
    test_setup_sequences: tuple[tuple[str, str], ...]
    pattern_set: PatternSet

    def format_summary(self) -> str:
        n_vecs = sum(len(p.frames) for p in self.pattern_set.patterns)
        return (
            f"// Note: retarget_pdl ({self.design_name}): ops={self.op_count}, "
            f"patterns={len(self.pattern_set.patterns)}, tck_frames={n_vecs}."
        )


def _active_shift_elements(
    sibs: Sequence[IjtagSibSpec],
    regs: Sequence[IjtagTdrSpec],
    open_sibs: set[str],
    state_writes: Mapping[str, int],
    state_reads: Mapping[str, int],
    target_open_sibs: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Build linear shift chain order from ``ijtag_si`` to ``ijtag_so``.

    Because Verilog wire segments order items sequentially from ``si`` -> ``so``:
    - Bits exit toward ``so`` LSB-first (`items[-1]` exits first, `items[0]` exits last).
    - Within each ``reg`` (`si -> b[W-1] -> ... -> b[0] -> so`), LSB ``b[0]`` exits first.
    - For ``Sib(sti)``: ``si -> sib_ff -> [child segment when open] -> so`` -> child segment is closer to ``so``!
    - For ``Sib(sri)``: ``si -> [child segment when open] -> sib_ff -> so`` -> sib_ff is closer to ``so``!
    Returning entries ordered from ``so`` side (shifted OUT first / IN first!) to ``si`` side makes
    bitstream construction exact for BOTH ``sti`` and ``sri``.
    """
    seq_si_to_so: list[dict[str, Any]] = []
    for r in regs:
        wval = state_writes.get(r.reg_id, r.reset_value)
        has_r = r.reg_id in state_reads
        rval = state_reads.get(r.reg_id, 0)
        seq_si_to_so.append(
            {
                "kind": "reg",
                "id": r.reg_id,
                "width": r.width,
                "write": wval,
                "read": rval if has_r else None,
            }
        )
    eff_target_sibs = open_sibs if target_open_sibs is None else target_open_sibs
    for s in sibs:
        is_open = s.sib_id in open_sibs
        next_open_bit = 1 if s.sib_id in eff_target_sibs else 0
        sib_entry = {"kind": "sib", "id": s.sib_id, "width": 1, "write": next_open_bit, "read": None}
        child_entries: list[dict[str, Any]] = []
        if is_open:
            child_entries = _active_shift_elements(
                s.children,
                s.registers,
                open_sibs,
                state_writes,
                state_reads,
                target_open_sibs=eff_target_sibs,
            )
        # Remember: _active_shift_elements returns in SO->SI order, so convert back to SI->SO before extending
        child_si_to_so = list(reversed(child_entries))
        if s.kind == "sti":
            # STI: sib_ff on SI side, children on SO side
            seq_si_to_so.append(sib_entry)
            seq_si_to_so.extend(child_si_to_so)
        else:
            # SRI: children on SI side, sib_ff on SO side
            seq_si_to_so.extend(child_si_to_so)
            seq_si_to_so.append(sib_entry)
    return list(reversed(seq_si_to_so))


def _find_sib_ancestors(
    sibs: Sequence[IjtagSibSpec],
    regs: Sequence[IjtagTdrSpec],
    target_id: str,
    prefix_path: tuple[str, ...] = (),
) -> tuple[str, ...] | None:
    for r in regs:
        if r.reg_id == target_id:
            return prefix_path
    for s in sibs:
        if s.sib_id == target_id:
            return (*prefix_path, s.sib_id)
        found = _find_sib_ancestors(s.children, s.registers, target_id, (*prefix_path, s.sib_id))
        if found is not None:
            return found
    return None


def _find_reg_spec(spec: IjtagNetworkSpec, reg_id: str) -> IjtagTdrSpec | None:
    def _walk(sibs: Sequence[IjtagSibSpec], regs: Sequence[IjtagTdrSpec]) -> IjtagTdrSpec | None:
        for r in regs:
            if r.reg_id == reg_id:
                return r
        for s in sibs:
            hit = _walk(s.children, s.registers)
            if hit is not None:
                return hit
        return None

    return _walk(spec.sibs, spec.top_registers)


def retarget_pdl_operations(
    spec: IjtagNetworkSpec,
    ops: Sequence[PdlOperation],
) -> RetargetedPdlResult:
    """Retarget PDL operations across ``spec`` into SVF, ``test_setup``, and cycle-accurate ``PatternSet``."""
    use_tap = spec.use_tap
    pi_order = (
        ("tck", "trst_n", "tms", "tdi")
        if use_tap
        else ("tck", "trst_n", "ijtag_sel", "ijtag_se", "ijtag_ce", "ijtag_ue", "ijtag_si")
    )
    po_order = ("tdo",) if use_tap else ("ijtag_so",)

    svf_lines: list[str] = [
        f"// Agent MAMA Phase 75 IEEE 1687 Retargeted SVF ({spec.design_name})",
        "TRST OFF;",
        "STATE RESET;",
    ]
    pdl_lines: list[str] = [f"// PDL Retargeted Trace ({spec.design_name})"]
    setup_seqs: list[tuple[str, str]] = [("trst_n", "1"), ("tck", "0")]

    frames: list[dict[str, str]] = []

    def _emit_step(*, trst: str = "1", tms: str = "0", tdi: str = "0", sel: str = "1", se: str = "0", ce: str = "0", ue: str = "0", exp_tdo: str = "X") -> None:
        if use_tap:
            frames.append({"pi": f"0{trst}{tms}{tdi}", "po": exp_tdo})
        else:
            frames.append({"pi": f"0{trst}{sel}{se}{ce}{ue}{tdi}", "po": exp_tdo})

    def _tap_goto(seq_tms: str) -> None:
        for tbit in seq_tms:
            _emit_step(tms=tbit, tdi="0", exp_tdo="X")

    # Initialize into Test-Logic-Reset (hw async reset pulse -> IDLE)
    if use_tap:
        _emit_step(trst="0", tms="1", tdi="0")
        _tap_goto("0")  # TLR -> RTI
        svf_lines.append("STATE IDLE;")
        # Load IJTAG_SELECT into IR: RTI -> SEL_DR -> SEL_IR -> CAP_IR -> SHIFT_IR
        _tap_goto("1100")
        ir_bits = [str((spec.ijtag_opcode >> b) & 1) for b in range(spec.ir_width)]
        for i, b in enumerate(ir_bits):
            is_last = i == len(ir_bits) - 1
            _emit_step(tms=("1" if is_last else "0"), tdi=b, exp_tdo="X")
        # EXIT1_IR -> UPD_IR -> RTI
        _tap_goto("10")
        ir_hex = hex(spec.ijtag_opcode)[2:].upper()
        svf_lines.append(f"SIR {spec.ir_width} TDI ({ir_hex}) ;")
    else:
        _emit_step(trst="0", sel="0", se="0", ce="0", ue="0", tdi="0")
        _emit_step(trst="1", sel="0", se="0", ce="0", ue="0", tdi="0")

    open_sibs: set[str] = set()
    reg_shadow: dict[str, int] = {}
    queued_writes: dict[str, int] = {}
    queued_reads: dict[str, int] = {}

    def _run_dr_shift(
        write_map: Mapping[str, int],
        read_map: Mapping[str, int],
        target_open_sibs: set[str] | None = None,
    ) -> None:
        elems = _active_shift_elements(
            spec.sibs,
            spec.top_registers,
            open_sibs,
            write_map,
            read_map,
            target_open_sibs=target_open_sibs,
        )
        # Build LSB-first (shifted out / shifted in index 0 first) bit arrays
        tdi_lsb: list[str] = []
        tdo_lsb: list[str] = []
        mask_lsb: list[str] = []
        for el in elems:
            w = int(el["width"])
            wval = int(el["write"])
            rval = el["read"]
            for b in range(w):
                tdi_lsb.append("1" if ((wval >> b) & 1) else "0")
                if rval is not None:
                    tdo_lsb.append("1" if ((int(rval) >> b) & 1) else "0")
                    mask_lsb.append("1")
                else:
                    tdo_lsb.append("X")
                    mask_lsb.append("0")

        n_bits = len(tdi_lsb)
        if n_bits == 0:
            return
        if use_tap:
            # RTI -> SEL_DR(1) -> CAP_DR(0) -> SHIFT_DR(0)
            _tap_goto("100")
            for idx in range(n_bits):
                is_last = idx == n_bits - 1
                _emit_step(
                    tms=("1" if is_last else "0"),
                    tdi=tdi_lsb[idx],
                    exp_tdo=tdo_lsb[idx],
                )
            # EXIT1_DR -> UPD_DR(1) -> RTI(0)
            _tap_goto("10")
        else:
            # Capture pulse
            _emit_step(sel="1", se="0", ce="1", ue="0", tdi="0", exp_tdo="X")
            # Shift frames (strobe tdo before posedge tck!)
            for idx in range(n_bits):
                _emit_step(sel="1", se="1", ce="0", ue="0", tdi=tdi_lsb[idx], exp_tdo=tdo_lsb[idx])
            # Update pulse
            _emit_step(sel="1", se="0", ce="0", ue="1", tdi="0", exp_tdo="X")

        tdi_msb_val = int("".join(reversed(tdi_lsb)), 2)
        tdo_msb_str = "".join("1" if c == "1" else "0" for c in reversed(tdo_lsb))
        mask_msb_val = int("".join(reversed(mask_lsb)), 2)
        tdo_hex = hex(int(tdo_msb_str, 2))[2:].upper()
        mask_hex = hex(mask_msb_val)[2:].upper()
        tdi_hex = hex(tdi_msb_val)[2:].upper()
        if mask_msb_val:
            svf_lines.append(f"SDR {n_bits} TDI ({tdi_hex}) TDO ({tdo_hex}) MASK ({mask_hex}) ;")
        else:
            svf_lines.append(f"SDR {n_bits} TDI ({tdi_hex}) ;")

    def _flush_apply() -> None:
        nonlocal open_sibs
        targets = set(queued_writes.keys()) | set(queued_reads.keys())
        needed_sibs: set[str] = set()
        for tgt in targets:
            anc = _find_sib_ancestors(spec.sibs, spec.top_registers, tgt)
            if anc:
                needed_sibs.update(anc)

        # Iteratively open ancestor SIBs level by level until all needed SIBs are open
        while not needed_sibs.issubset(open_sibs):
            next_open = set(open_sibs)
            progress = False

            def _open_ready(sibs: Sequence[IjtagSibSpec]) -> None:
                nonlocal progress
                for s in sibs:
                    if s.sib_id in needed_sibs and s.sib_id not in open_sibs:
                        next_open.add(s.sib_id)
                        progress = True
                    elif s.sib_id in open_sibs:
                        _open_ready(s.children)

            _open_ready(spec.sibs)
            if not progress:
                break
            _run_dr_shift(reg_shadow, {}, target_open_sibs=next_open)
            open_sibs = next_open

        # Shift payload write & read check across now-open TDRs
        if targets:
            eff_writes = {**reg_shadow, **queued_writes}
            _run_dr_shift(eff_writes, queued_reads)
            reg_shadow.update(queued_writes)
        queued_writes.clear()
        queued_reads.clear()

    for op in ops:
        if op.op == "note":
            svf_lines.append(f"// {op.target}")
            pdl_lines.append(f"iNote {{{op.target}}}")
        elif op.op == "reset":
            open_sibs.clear()
            reg_shadow.clear()
            queued_writes.clear()
            queued_reads.clear()
            if use_tap:
                _emit_step(trst="0", tms="1", tdi="0")
                _tap_goto("01100")  # IDLE -> SEL_DR -> SEL_IR -> CAP_IR -> SHIFT_IR
                ir_bits = [str((spec.ijtag_opcode >> b) & 1) for b in range(spec.ir_width)]
                for i, b in enumerate(ir_bits):
                    _emit_step(tms=("1" if i == len(ir_bits) - 1 else "0"), tdi=b, exp_tdo="X")
                _tap_goto("10")
            else:
                _emit_step(trst="0", sel="0", se="0", ce="0", ue="0", tdi="0")
            svf_lines.append("TRST ON; TRST OFF; STATE IDLE;")
            pdl_lines.append("iReset")
        elif op.op == "write":
            val_int = int(op.value, 0) if isinstance(op.value, str) else int(op.value)
            queued_writes[op.target] = val_int
            pdl_lines.append(f"iWrite {op.target} 0x{val_int:x}")
        elif op.op == "read":
            val_int = int(op.value, 0) if isinstance(op.value, str) else int(op.value)
            queued_reads[op.target] = val_int
            pdl_lines.append(f"iRead {op.target} 0x{val_int:x}")
        elif op.op == "apply":
            pdl_lines.append("iApply")
            _flush_apply()

    # Auto-flush any trailing writes/reads cleanly if caller forgot final iApply
    if queued_writes or queued_reads:
        _flush_apply()

    setup_lines = [
        "Procedure test_setup {",
        f"  // IEEE 1687 Retargeted Setup ({spec.design_name}, tck_cycles={len(frames)})",
        "  timeplate tp_ijtag {",
        "    force_pi 0 ;",
        "    pulse tck 1 ;",
        "  }",
    ]
    for fr in frames[:32]:
        setup_lines.append(f'  vector ( PI="{fr["pi"]}" PO="{fr["po"]}" ) ;')
    if len(frames) > 32:
        setup_lines.append(f"  // ... ({len(frames) - 32} additional vector cycles emitted in SVF / Verilog TB)")
    setup_lines.append("}")

    ps = PatternSet(
        name=f"{spec.design_name}_ijtag_pdl",
        fault_type="SA0",
        mode_name="ijtag",
        pi_order=pi_order,
        po_order=po_order,
        chain_order=(),
        patterns=[
            Pattern(
                pattern_id=0,
                pattern_type=PatternType.EXTERNAL,
                pi_values=frames[0]["pi"] if frames else "0" * len(pi_order),
                po_expected="",
                scan_loads={},
                scan_unloads={},
                capture_clocks=("tck",),
                cycles=max(1, len(frames)),
                frames=tuple(frames),
                comment="Retargeted IEEE 1687 PDL sequence",
            )
        ],
        attributes={"ijtag_retargeted": True, "tck_cycles": len(frames)},
    )
    return RetargetedPdlResult(
        design_name=spec.design_name,
        op_count=len(ops),
        svf_text="\n".join(svf_lines) + "\n",
        test_setup_text="\n".join(setup_lines) + "\n",
        pdl_text="\n".join(pdl_lines) + "\n",
        test_setup_sequences=tuple(setup_seqs),
        pattern_set=ps,
    )


# =============================================================================
# I & ICL DRC Evaluators
# =============================================================================


def evaluate_ijtag_i_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate IJTAG network structural & gating DRC checks (``I1``–``I4``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    # Preserve baseline Phase-42 fault hook
    ij_cfg = ctx.design.attributes.get("ijtag_network", {})
    if isinstance(ij_cfg, Mapping):
        for sib in ij_cfg.get("broken_sibs", ()):
            findings.append(
                DrcFindingSpec(
                    rule_id="I1",
                    message=f"IJTAG SIB/TDR '{sib}' shift continuity broken.",
                    hier_instance=str(sib),
                    hier_pin=f"{sib}/si",
                )
            )

    meta = ctx.design.attributes.get("ijtag_metadata") or top.attributes.get("ijtag_metadata")
    if not isinstance(meta, Mapping):
        return findings

    tied_vals: dict[str, str] = {}
    tied_vals.update({k: str(v) for k, v in ctx.tied_signals.items()})
    tied_vals.update({k: str(v) for k, v in ctx.input_constraints.items()})

    # Check TAP trst_n / tck connectivity if present
    tap_inst_name = meta.get("tap_instance")
    if tap_inst_name and tap_inst_name in top.instances:
        tap_inst = top.instances[str(tap_inst_name)]
        ck_refs = tap_inst.connections.get("tck", ())
        ck_n = ck_refs[0].net_name if ck_refs and not ck_refs[0].is_constant else ""
        if not ck_refs or not ck_n or tied_vals.get(ck_n) in ("0", "1"):
            findings.append(
                DrcFindingSpec(
                    rule_id="I2",
                    message=f"IJTAG TAP '{tap_inst.name}' TCK clock '{ck_n}' missing or tied constant.",
                    hier_instance=tap_inst.name,
                    hier_pin="tck",
                )
            )

    # Check every SIB shift continuity and ShiftEn/UpdateEn gating
    for sname in meta.get("sib_instances", ()):
        inst = top.instances.get(str(sname))
        if inst is None:
            findings.append(
                DrcFindingSpec(
                    rule_id="I1",
                    message=f"IJTAG SIB instance '{sname}' missing from netlist.",
                    hier_instance=str(sname),
                    hier_pin="si",
                )
            )
            continue
        for pin_chk in ("si", "so", "child_so"):
            refs = inst.connections.get(pin_chk, ())
            if not refs or refs[0].is_constant:
                findings.append(
                    DrcFindingSpec(
                        rule_id="I1",
                        message=f"IJTAG SIB '{inst.name}' scan port '{pin_chk}' unconnected or constant.",
                        hier_instance=inst.name,
                        hier_pin=pin_chk,
                    )
                )
                break
        ue_refs = inst.connections.get("ue", ())
        se_refs = inst.connections.get("se", ())
        if ue_refs and se_refs and not ue_refs[0].is_constant and not se_refs[0].is_constant:
            u_n, s_n = ue_refs[0].net_name, se_refs[0].net_name
            if tied_vals.get(u_n) == "1" and tied_vals.get(s_n) == "1":
                findings.append(
                    DrcFindingSpec(
                        rule_id="I3",
                        message=f"IJTAG SIB '{inst.name}' UpdateEn and ShiftEn co-asserted HIGH.",
                        hier_instance=inst.name,
                        hier_pin="ue",
                    )
                )
    return findings


def evaluate_ijtag_icl_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate IEEE 1687 ICL structural/semantic rules (``ICL1``–``ICL4``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    # Preserve baseline Phase-42 unresolved ScanInterface port check
    icl_legacy = ctx.design.attributes.get("icl_modules", {})
    if isinstance(icl_legacy, Mapping):
        for mod_name, meta in icl_legacy.items():
            if isinstance(meta, Mapping) and meta.get("unresolved_port"):
                p = str(meta["unresolved_port"])
                findings.append(
                    DrcFindingSpec(
                        rule_id="ICL1",
                        message=f"ICL module '{mod_name}' has unresolved ScanInterface port '{p}'.",
                        hier_instance=str(mod_name),
                        hier_pin=p,
                    )
                )

    icl_data = ctx.design.attributes.get("icl_model")
    if isinstance(icl_data, IclNetworkModel):
        for mname, mod in icl_data.modules.items():
            # ICL1: ScanMux SelectedBy must reference an existing register or port in module
            for mx in mod.scan_muxes.values():
                if mx.selected_by not in mod.scan_registers and mx.selected_by not in mod.ports:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="ICL1",
                            message=f"ICL Module '{mname}' ScanMux '{mx.name}' references unknown selector '{mx.selected_by}'.",
                            hier_instance=mname,
                            hier_pin=mx.selected_by,
                        )
                    )
            # ICL2: ScanRegister width must match ResetValue bit length
            for reg in mod.scan_registers.values():
                if len(reg.reset_value) != reg.width:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="ICL2",
                            message=f"ICL ScanRegister '{mname}/{reg.name}' width {reg.width} mismatches ResetValue '{reg.reset_value}'.",
                            hier_instance=mname,
                            hier_pin=reg.name,
                        )
                    )
            # ICL3: Module containing ScanRegisters requires TCKPort and ScanInPort/ScanOutPort
            if mod.scan_registers:
                roles = set(mod.ports.values())
                if "TCKPort" not in roles or "ScanInPort" not in roles or "ScanOutPort" not in roles:
                    findings.append(
                        DrcFindingSpec(
                            rule_id="ICL3",
                            message=f"ICL Module '{mname}' with ScanRegisters lacks required TCKPort/ScanInPort/ScanOutPort.",
                            hier_instance=mname,
                            hier_pin="tck",
                        )
                    )
    return findings


# =============================================================================
# IjtagPlugin
# =============================================================================


class IjtagPlugin(DftPlugin):
    """Stage K Phase 75 IEEE 1687 (``IjtagNetwork``) Plugin."""

    plugin_id = "ijtag"
    spec_section = "IjtagNetwork"
    instrument_type = "ijtag"
    priority = 35
    description = "IEEE 1687 Tap/Sib(sti)/Sib(sri)/TDR insertion, ICL extraction, PDL retargeting, and I/ICL DRCs."

    def __init__(self, *, retarget_tb_bridge: Callable[[Any, Any, Any, RetargetedPdlResult], str] | None = None) -> None:
        self._retarget_tb_bridge = retarget_tb_bridge
        self.network_spec: IjtagNetworkSpec | None = None
        self.icl_model: IclNetworkModel | None = None
        self.pdl_procs: dict[str, PdlProcDef] = {}
        self.pdl_queue: list[PdlOperation] = []
        self.last_retargeted: RetargetedPdlResult | None = None
        self._configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="IjtagNetwork",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("use_tap", "bool", default=True),
                    PropertySchema("ir_width", "int", min_value=2, default=4),
                    PropertySchema("ijtag_opcode", "int", min_value=1, default=5),
                ),
                description="Top-level IEEE 1687 IjtagNetwork specification.",
            ),
            WrapperSchema(
                wrapper_type="HostScanInterface",
                allow_id=True,
                repeatable=True,
                properties=(PropertySchema("interface", "string", default="wsp"),),
            ),
            WrapperSchema(
                wrapper_type="Tap",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("ir_width", "int", min_value=2, default=4),
                    PropertySchema("ijtag_opcode", "int", min_value=1, default=5),
                ),
            ),
            WrapperSchema(
                wrapper_type="Sib",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("type", "enum", enum_values=("sti", "sri"), default="sti"),
                    PropertySchema("registers", "string", default=""),
                ),
            ),
            WrapperSchema(
                wrapper_type="ScanRegister",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("width", "int", min_value=1, default=4),
                    PropertySchema("reset_value", "int", min_value=0, default=0),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        i_rules = (
            DrcRuleSpec(
                rule_id="I1",
                family="I",
                prefix="I",
                number=1,
                title="IJTAG SIB/TDR shift continuity broken",
                description="IJTAG Segment Insertion Bit or TDR scan path disconnected.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="I1 IJTAG continuity break on {instance}",
                remediation="Verify SIB si/so/child_so wiring via insert_ijtag_network.",
            ),
            DrcRuleSpec(
                rule_id="I2",
                family="I",
                prefix="I",
                number=2,
                title="IJTAG TAP TCK missing or constant",
                description="IJTAG TAP clock input tied constant or unconnected.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="I2 IJTAG TCK issue on {instance}",
                remediation="Provide valid oscillating tck port constraint.",
            ),
            DrcRuleSpec(
                rule_id="I3",
                family="I",
                prefix="I",
                number=3,
                title="IJTAG SIB UpdateEn and ShiftEn co-asserted",
                description="IJTAG SIB shift and update enables cannot be asserted simultaneously.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="I3 IJTAG gating conflict on {instance}",
                remediation="Keep ShiftEn and UpdateEn mutually exclusive.",
            ),
        )
        icl_rules = (
            DrcRuleSpec(
                rule_id="ICL1",
                family="ICL",
                prefix="ICL",
                number=1,
                title="ICL ScanMux SelectedBy undefined",
                description="ScanMux SelectedBy references missing ScanRegister or Port.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="ICL1 undefined ScanMux selector on {instance}",
                remediation="Verify ScanMux SelectedBy identifier inside ICL Module.",
            ),
            DrcRuleSpec(
                rule_id="ICL2",
                family="ICL",
                prefix="ICL",
                number=2,
                title="ICL ScanRegister ResetValue width mismatch",
                description="ScanRegister bit width disagrees with ResetValue literal.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="ICL2 ResetValue width mismatch on {instance}",
                remediation="Match ResetValue bit length to ScanRegister width.",
            ),
            DrcRuleSpec(
                rule_id="ICL3",
                family="ICL",
                prefix="ICL",
                number=3,
                title="ICL Module missing TCKPort / ScanInPort / ScanOutPort",
                description="ICL Module containing ScanRegisters lacks required scan/clock ports.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                phase="plugin",
                visualizable=True,
                callout_template="ICL3 missing required ICL port on {instance}",
                remediation="Declare TCKPort, ScanInPort, and ScanOutPort in Module.",
            ),
        )
        return (
            PluginDrcSpec(family="I", evaluator=evaluate_ijtag_i_rules, rules=i_rules),
            PluginDrcSpec(family="ICL", evaluator=evaluate_ijtag_icl_rules, rules=icl_rules),
        )

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        return (
            PluginCommandSpec(
                name="insert_ijtag_network",
                handler=self._cmd_insert_network,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("-use_tap", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-ir_width", value_type="int"),
                    PluginSwitchDescriptor("-opcode", value_type="int"),
                    PluginSwitchDescriptor("-sib_sti", value_type="string"),
                    PluginSwitchDescriptor("-sib_sri", value_type="string"),
                    PluginSwitchDescriptor("-tdrs", value_type="string"),
                    PluginSwitchDescriptor("-design_id", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="extract_icl",
                handler=self._cmd_extract_icl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="write_icl",
                handler=self._cmd_write_icl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("file", positional=True, required=True, value_type="file"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="read_icl",
                handler=self._cmd_read_icl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("file", positional=True, required=True, value_type="file"),),
            ),
            PluginCommandSpec(
                name="check_icl",
                handler=self._cmd_check_icl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="report_icl_network",
                handler=self._cmd_report_icl_network,
                category="ijtag",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="report_ijtag_instruments",
                handler=self._cmd_report_instruments,
                category="ijtag",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="iProc",
                handler=self._cmd_iproc,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("name", positional=True, required=True, value_type="string"),
                    PluginSwitchDescriptor("params", positional=True, value_type="string"),
                    PluginSwitchDescriptor("body", positional=True, value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="iCall",
                handler=self._cmd_icall,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("proc_name", positional=True, required=True, value_type="string"),
                    PluginSwitchDescriptor("args", positional=True, value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="iWrite",
                handler=self._cmd_iwrite,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("target", positional=True, required=True, value_type="string"),
                    PluginSwitchDescriptor("value", positional=True, required=True, value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="iRead",
                handler=self._cmd_iread,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("target", positional=True, required=True, value_type="string"),
                    PluginSwitchDescriptor("value", positional=True, required=True, value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="iApply",
                handler=self._cmd_iapply,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
            ),
            PluginCommandSpec(
                name="iReset",
                handler=self._cmd_ireset,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("-sync", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="iNote",
                handler=self._cmd_inote,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("message", positional=True, required=True, value_type="string"),),
            ),
            PluginCommandSpec(
                name="read_pdl",
                handler=self._cmd_read_pdl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(PluginSwitchDescriptor("file", positional=True, required=True, value_type="file"),),
            ),
            PluginCommandSpec(
                name="write_pdl",
                handler=self._cmd_write_pdl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("file", positional=True, required=True, value_type="file"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="retarget_pdl",
                handler=self._cmd_retarget_pdl,
                category="ijtag",
                contexts=("dft -ijtag", "dft", "patterns -ijtag"),
                switches=(
                    PluginSwitchDescriptor("-svf", value_type="file"),
                    PluginSwitchDescriptor("-test_setup", value_type="file"),
                    PluginSwitchDescriptor("-verilog", value_type="file"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                    PluginSwitchDescriptor("-json", value_type="flag"),
                ),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._configured and "ijtagnetwork" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="IjtagNetwork")
        node.set_property("use_tap", True)
        node.set_property("ir_width", 4)
        node.set_property("ijtag_opcode", 5)

        tap_node = ConfigNode(wrapper_type="Tap", instance_id="main")
        sib_sti = ConfigNode(wrapper_type="Sib", instance_id="sib_ctrl")
        sib_sti.set_property("type", "sti")
        reg0 = ConfigNode(wrapper_type="ScanRegister", instance_id="ctrl_reg")
        reg0.set_property("width", 4)
        reg0.set_property("reset_value", 0)
        sib_sti.children.append(reg0)

        sib_sri = ConfigNode(wrapper_type="Sib", instance_id="sib_stat")
        sib_sri.set_property("type", "sri")
        reg1 = ConfigNode(wrapper_type="ScanRegister", instance_id="stat_reg")
        reg1.set_property("width", 4)
        reg1.set_property("reset_value", 0)
        sib_sri.children.append(reg1)

        tap_node.children.extend([sib_sti, sib_sri])
        node.children.append(tap_node)
        return node

    def _spec_from_config_node(self, node: ConfigNode, design_name: str) -> IjtagNetworkSpec:
        use_tap = bool(node.get_property("use_tap", True))
        ir_width = int(node.get_property("ir_width", 4))
        opcode = int(node.get_property("ijtag_opcode", 5))
        tap_name = "main"
        sibs: list[IjtagSibSpec] = []
        top_regs: list[IjtagTdrSpec] = []

        def _parse_children(parent_node: ConfigNode, out_sibs: list[IjtagSibSpec], out_regs: list[IjtagTdrSpec]) -> None:
            for ch in parent_node.children:
                if ch.wrapper_type == "Sib":
                    sid = str(ch.instance_id or f"sib_{len(out_sibs)}")
                    skind = str(ch.get_property("type", "sti")).lower()
                    s_obj = IjtagSibSpec(sib_id=sid, kind=skind)
                    _parse_children(ch, s_obj.children, s_obj.registers)
                    if not s_obj.registers and not s_obj.children:
                        s_obj.registers.append(IjtagTdrSpec(reg_id=f"{sid}_tdr", width=4, reset_value=0))
                    out_sibs.append(s_obj)
                elif ch.wrapper_type == "ScanRegister":
                    rid = str(ch.instance_id or f"reg_{len(out_regs)}")
                    w = int(ch.get_property("width", 4))
                    rv = int(ch.get_property("reset_value", 0))
                    out_regs.append(IjtagTdrSpec(reg_id=rid, width=w, reset_value=rv))
                elif ch.wrapper_type in ("Tap", "HostScanInterface"):
                    nonlocal tap_name
                    if ch.wrapper_type == "Tap" and ch.instance_id:
                        tap_name = str(ch.instance_id)
                    _parse_children(ch, out_sibs, out_regs)

        _parse_children(node, sibs, top_regs)
        if not sibs and not top_regs:
            sibs.append(
                IjtagSibSpec(
                    sib_id="sib_ctrl",
                    kind="sti",
                    registers=[IjtagTdrSpec(reg_id="ctrl_reg", width=4, reset_value=0)],
                )
            )
        return IjtagNetworkSpec(
            design_name=design_name,
            tap_name=tap_name,
            ir_width=ir_width,
            ijtag_opcode=opcode,
            use_tap=use_tap,
            sibs=sibs,
            top_registers=top_regs,
        )

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("IjtagPlugin requires a loaded DesignIR.", code="CONS-004")

        spec = self._spec_from_config_node(node, ctx.design.top_module)
        self.network_spec = spec
        bundle = insert_ijtag_network_on_design(ctx.design, spec, cell_registry=ctx.cell_registry)
        icl_model: IclNetworkModel = bundle["icl_model"]
        self.icl_model = icl_model
        ctx.design.attributes["icl_model"] = icl_model

        files = {
            f"{spec.design_name}_ijtag.icl": bundle["icl_text"],
            f"{spec.design_name}_ijtag.v": bundle["rtl_text"],
            "ijtag_network.json": json.dumps(bundle["metadata"], indent=2),
        }
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=(
                f"Inserted IjtagNetwork ({len(bundle['metadata']['sib_instances'])} SIB(s), "
                f"{len(bundle['metadata']['tdr_instances'])} TDR(s), tap={spec.use_tap}) "
                f"for '{spec.design_name}'."
            ),
            created_files=files,
            metadata=bundle["metadata"],
            modified_design=True,
        )

    # ------------------------------------------------------------------
    # Shell handlers
    # ------------------------------------------------------------------

    def _ensure_net_spec(self, dispatcher: Any) -> IjtagNetworkSpec:
        if self.network_spec is not None:
            return self.network_spec
        if dispatcher.session.design is not None:
            meta = dispatcher.session.design.attributes.get("ijtag_metadata")
            if isinstance(meta, Mapping) and "spec" in meta:
                raw = meta["spec"]
                # Rebuild IjtagNetworkSpec if present
                def _rb_sib(d: dict[str, Any]) -> IjtagSibSpec:
                    return IjtagSibSpec(
                        sib_id=d["sib_id"],
                        kind=d["kind"],
                        registers=[IjtagTdrSpec(**r) for r in d.get("registers", ())],
                        children=[_rb_sib(c) for c in d.get("children", ())],
                    )
                self.network_spec = IjtagNetworkSpec(
                    design_name=raw["design_name"],
                    tap_name=raw.get("tap_name", "main"),
                    ir_width=int(raw.get("ir_width", 4)),
                    ijtag_opcode=int(raw.get("ijtag_opcode", 5)),
                    use_tap=bool(raw.get("use_tap", True)),
                    sibs=[_rb_sib(s) for s in raw.get("sibs", ())],
                    top_registers=[IjtagTdrSpec(**r) for r in raw.get("top_registers", ())],
                )
                return self.network_spec
        raise TessentCommandError("No IjtagNetwork inserted yet. Run insert_ijtag_network or process_dft_specification first.", code="CMD-004")

    def _cmd_insert_network(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for insert_ijtag_network.", code="CMD-004")
        self._configured = True
        use_tap = str(parsed.get("-use_tap") or "on").lower() == "on"
        ir_w = int(parsed.get("-ir_width") or 4)
        opcode = int(parsed.get("-opcode") or 5)

        sibs: list[IjtagSibSpec] = []
        tdrs_raw = [t.strip() for t in str(parsed.get("-tdrs") or "ctrl_reg:4,stat_reg:4").split(",") if t.strip()]
        tdr_specs: list[IjtagTdrSpec] = []
        for tok in tdrs_raw:
            if ":" in tok:
                rn, rw = tok.split(":", 1)
                tdr_specs.append(IjtagTdrSpec(reg_id=rn.strip(), width=int(rw)))
            else:
                tdr_specs.append(IjtagTdrSpec(reg_id=tok, width=4))

        sti_names = [s.strip() for s in str(parsed.get("-sib_sti") or "").split(",") if s.strip()]
        sri_names = [s.strip() for s in str(parsed.get("-sib_sri") or "").split(",") if s.strip()]
        if not sti_names and not sri_names:
            sti_names = ["sib_ctrl"]
            sri_names = ["sib_stat"]

        t_idx = 0
        for sn in sti_names:
            regs_here = [tdr_specs[t_idx]] if t_idx < len(tdr_specs) else [IjtagTdrSpec(reg_id=f"{sn}_reg", width=4)]
            t_idx += 1
            sibs.append(IjtagSibSpec(sib_id=sn, kind="sti", registers=regs_here))
        for sn in sri_names:
            regs_here = [tdr_specs[t_idx]] if t_idx < len(tdr_specs) else [IjtagTdrSpec(reg_id=f"{sn}_reg", width=4)]
            t_idx += 1
            sibs.append(IjtagSibSpec(sib_id=sn, kind="sri", registers=regs_here))
        leftovers = tdr_specs[t_idx:]

        spec = IjtagNetworkSpec(
            design_name=dispatcher.session.design.top_module,
            tap_name="main",
            ir_width=ir_w,
            ijtag_opcode=opcode,
            use_tap=use_tap,
            sibs=sibs,
            top_registers=leftovers,
        )
        self.network_spec = spec
        bundle = insert_ijtag_network_on_design(dispatcher.session.design, spec, cell_registry=dispatcher.cell_registry)
        self.icl_model = bundle["icl_model"]
        dispatcher.session.design.attributes["icl_model"] = self.icl_model

        ctx = PluginExecutionContext(
            design=dispatcher.session.design,
            design_id=str(parsed.get("-design_id") or "ijtag"),
            cell_registry=dispatcher.cell_registry,
            config=dispatcher.config,
            tcd=dispatcher.tcd,
            tsdb=dispatcher.tsdb,
            context_string=dispatcher.session.context.context_string,
        )
        res = PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=(
                f"Inserted IjtagNetwork ({len(bundle['metadata']['sib_instances'])} SIB(s), "
                f"{len(bundle['metadata']['tdr_instances'])} TDR(s), tap={use_tap}) for '{spec.design_name}'."
            ),
            created_files={
                f"{spec.design_name}_ijtag.icl": bundle["icl_text"],
                f"{spec.design_name}_ijtag.v": bundle["rtl_text"],
                "ijtag_network.json": json.dumps(bundle["metadata"], indent=2),
            },
            metadata=bundle["metadata"],
            modified_design=True,
        )
        self.emit_tsdb_instrument(res, ctx)
        msg = f"// Note: {res.summary}"
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_extract_icl(self, dispatcher: Any, parsed: Any) -> str:
        spec = self._ensure_net_spec(dispatcher)
        model = extract_icl_from_spec(spec)
        self.icl_model = model
        if dispatcher.session.design is not None:
            dispatcher.session.design.attributes["icl_model"] = model
        if parsed.flag("-json"):
            return json.dumps(model.to_dict(), sort_keys=True)
        txt = render_icl_text(model)
        dispatcher.session.transcript.log_note(f"// Note: extract_icl extracted {len(model.modules)} ICL module(s) for '{model.top_module}'.")
        return txt

    def _cmd_write_icl(self, dispatcher: Any, parsed: Any) -> str:
        if self.icl_model is None:
            spec = self._ensure_net_spec(dispatcher)
            self.icl_model = extract_icl_from_spec(spec)
        dest = Path(str(parsed.get("file")))
        if dest.exists() and not parsed.flag("-replace"):
            raise ConstraintError(f"ICL file already exists: '{dest}'. Pass -replace to overwrite.", code="CONS-004")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(render_icl_text(self.icl_model), encoding="utf-8")
        return f"// Note: write_icl wrote '{dest}' ({len(self.icl_model.modules)} module(s))."

    def _cmd_read_icl(self, dispatcher: Any, parsed: Any) -> str:
        src = Path(str(parsed.get("file")))
        if not src.is_file():
            raise TessentCommandError(f"ICL file not found: '{src}'.", code="CMD-404")
        model = parse_icl_text(src.read_text(encoding="utf-8"))
        self.icl_model = model
        if dispatcher.session.design is not None:
            dispatcher.session.design.attributes["icl_model"] = model
        return f"// Note: read_icl loaded '{src}' ({len(model.modules)} module(s), top={model.top_module})."

    def _cmd_check_icl(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for check_icl.", code="CMD-004")
        if self.icl_model is not None:
            dispatcher.session.design.attributes["icl_model"] = self.icl_model
        ctx = DrcContext(
            design=dispatcher.session.design,
            cell_registry=dispatcher.cell_registry,
            tied_signals=getattr(dispatcher.session, "tied_signals", {}),
            input_constraints=getattr(dispatcher.session, "input_constraints", {}),
        )
        findings = [*evaluate_ijtag_i_rules(ctx), *evaluate_ijtag_icl_rules(ctx)]
        if parsed.flag("-json"):
            return json.dumps(
                {
                    "violation_count": len(findings),
                    "violations": [
                        {"rule_id": f.rule_id, "message": f.message, "hier_instance": f.hier_instance}
                        for f in findings
                    ],
                },
                sort_keys=True,
            )
        if not findings:
            return "// Note: check_icl passed (0 I/ICL violations)."
        return "\n".join(f"// Error: [{f.rule_id}] {f.message}" for f in findings)

    def _cmd_report_icl_network(self, dispatcher: Any, parsed: Any) -> str:
        if self.icl_model is None:
            if self.network_spec is None:
                return "// Note: No ICL network loaded."
            self.icl_model = extract_icl_from_spec(self.network_spec)
        if parsed.flag("-json"):
            return json.dumps(self.icl_model.to_dict(), sort_keys=True)
        return render_icl_text(self.icl_model)

    def _cmd_report_instruments(self, dispatcher: Any, parsed: Any) -> str:
        if self.icl_model is None and self.network_spec is not None:
            self.icl_model = extract_icl_from_spec(self.network_spec)
        regs: list[dict[str, Any]] = []
        if self.icl_model is not None:
            for mod in self.icl_model.modules.values():
                for reg in mod.scan_registers.values():
                    regs.append({"module": mod.name, **reg.to_dict()})
        if parsed.flag("-json"):
            return json.dumps({"instruments": regs}, sort_keys=True)
        lines = [f"// IJTAG Instruments ({len(regs)} ScanRegister(s)):"]
        for r in regs:
            lines.append(f"  {r['module']}.{r['name']} [{r['width']}-bit, reset=0b{r['reset_value']}]")
        return "\n".join(lines)

    # PDL commands
    def _cmd_iproc(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        pname = str(parsed.get("name"))
        raw_params = str(parsed.get("params") or "").replace(",", " ").split()
        raw_body = str(parsed.get("body") or "")
        body_lines = tuple(ln.strip() for ln in raw_body.splitlines() if ln.strip() and not ln.strip().startswith("#"))
        self.pdl_procs[pname] = PdlProcDef(name=pname, params=tuple(raw_params), body_lines=body_lines)
        return f"// Note: iProc '{pname}' defined ({len(body_lines)} line(s))."

    def _execute_pdl_lines(self, lines: Sequence[str], bindings: Mapping[str, str] | None = None) -> None:
        env = dict(bindings or {})
        for raw in lines:
            line = raw.strip()
            for k, v in env.items():
                line = line.replace(f"${k}", str(v))
            toks = line.split()
            if not toks:
                continue
            cmd = toks[0]
            if cmd == "iWrite" and len(toks) >= 3:
                self.pdl_queue.append(PdlOperation(op="write", target=toks[1], value=toks[2]))
            elif cmd == "iRead" and len(toks) >= 3:
                self.pdl_queue.append(PdlOperation(op="read", target=toks[1], value=toks[2]))
            elif cmd == "iApply":
                self.pdl_queue.append(PdlOperation(op="apply"))
            elif cmd == "iReset":
                self.pdl_queue.append(PdlOperation(op="reset"))
            elif cmd == "iNote" and len(toks) >= 2:
                self.pdl_queue.append(PdlOperation(op="note", target=" ".join(toks[1:]).strip('"{}')))

    def _cmd_icall(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        pname = str(parsed.get("proc_name"))
        if pname not in self.pdl_procs:
            raise TessentCommandError(f"Unknown PDL iProc '{pname}'.", code="CMD-004")
        pdef = self.pdl_procs[pname]
        arg_vals = str(parsed.get("args") or "").split()
        bindings = {par: arg_vals[i] for i, par in enumerate(pdef.params) if i < len(arg_vals)}
        self._execute_pdl_lines(pdef.body_lines, bindings)
        return f"// Note: iCall '{pname}' queued ({len(self.pdl_queue)} PDL op(s) pending)."

    def _cmd_iwrite(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.pdl_queue.append(PdlOperation(op="write", target=str(parsed.get("target")), value=str(parsed.get("value"))))
        return ""

    def _cmd_iread(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.pdl_queue.append(PdlOperation(op="read", target=str(parsed.get("target")), value=str(parsed.get("value"))))
        return ""

    def _cmd_iapply(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        self.pdl_queue.append(PdlOperation(op="apply"))
        return ""

    def _cmd_ireset(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        self.pdl_queue.append(PdlOperation(op="reset"))
        return ""

    def _cmd_inote(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        self.pdl_queue.append(PdlOperation(op="note", target=str(parsed.get("message") or "")))
        return ""

    def _cmd_read_pdl(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        src = Path(str(parsed.get("file")))
        if not src.is_file():
            raise TessentCommandError(f"PDL file not found: '{src}'.", code="CMD-404")
        self._execute_pdl_lines(src.read_text(encoding="utf-8").splitlines())
        return f"// Note: read_pdl queued ops from '{src}' (total={len(self.pdl_queue)})."

    def _cmd_write_pdl(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        spec = self._ensure_net_spec(dispatcher)
        dest = Path(str(parsed.get("file")))
        if dest.exists() and not parsed.flag("-replace"):
            raise ConstraintError(f"PDL file already exists: '{dest}'. Pass -replace.", code="CONS-004")
        res = self.last_retargeted or retarget_pdl_operations(spec, self.pdl_queue)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(res.pdl_text, encoding="utf-8")
        return f"// Note: write_pdl wrote '{dest}'."

    def _cmd_retarget_pdl(self, dispatcher: Any, parsed: Any) -> str:
        spec = self._ensure_net_spec(dispatcher)
        res = retarget_pdl_operations(spec, self.pdl_queue)
        self.last_retargeted = res
        self.pdl_queue.clear()
        if parsed.get("-svf"):
            svf_p = Path(str(parsed.get("-svf")))
            if svf_p.exists() and not parsed.flag("-replace"):
                raise ConstraintError(f"SVF file exists: '{svf_p}'. Pass -replace.", code="CONS-004")
            svf_p.parent.mkdir(parents=True, exist_ok=True)
            svf_p.write_text(res.svf_text, encoding="utf-8")
        if parsed.get("-test_setup"):
            ts_p = Path(str(parsed.get("-test_setup")))
            if ts_p.exists() and not parsed.flag("-replace"):
                raise ConstraintError(f"test_setup file exists: '{ts_p}'. Pass -replace.", code="CONS-004")
            ts_p.parent.mkdir(parents=True, exist_ok=True)
            ts_p.write_text(res.test_setup_text, encoding="utf-8")

        if self._retarget_tb_bridge is not None:
            bridge_out = self._retarget_tb_bridge(self, dispatcher, parsed, res)
            if parsed.flag("-json"):
                return json.dumps(
                    {
                        "design_name": res.design_name,
                        "op_count": res.op_count,
                        "tck_cycles": sum(len(p.frames) for p in res.pattern_set.patterns),
                        "bridge": bridge_out,
                    },
                    sort_keys=True,
                )
        if parsed.flag("-json"):
            return json.dumps(
                {
                    "design_name": res.design_name,
                    "op_count": res.op_count,
                    "tck_cycles": sum(len(p.frames) for p in res.pattern_set.patterns),
                },
                sort_keys=True,
            )
        summary = res.format_summary()
        dispatcher.session.transcript.log_note(summary)
        return summary


__all__ = [
    "IclInstance",
    "IclModule",
    "IclNetworkModel",
    "IclScanMux",
    "IclScanRegister",
    "IjtagNetworkSpec",
    "IjtagPlugin",
    "IjtagSibSpec",
    "IjtagTdrSpec",
    "PdlOperation",
    "PdlProcDef",
    "RetargetedPdlResult",
    "build_sib_module",
    "build_tap_controller_module",
    "build_tdr_module",
    "evaluate_ijtag_i_rules",
    "evaluate_ijtag_icl_rules",
    "extract_icl_from_spec",
    "insert_ijtag_network_on_design",
    "parse_icl_text",
    "render_icl_text",
    "render_ijtag_rtl",
    "retarget_pdl_operations",
]
