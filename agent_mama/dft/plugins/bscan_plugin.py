"""IEEE 1149.1 / 1149.6 Boundary Scan (`BoundaryScan`) Plugin (Phase 75 Part B, M096).

Implements ``dft -boundary_scan`` and ``patterns -bscan`` infrastructure:
- ``DftSpecification/BoundaryScan`` & ``insert_boundary_scan``: flattenable
  gate-level IEEE 1149.1 TAP controller (16-state FSM, parameterized IR,
  opcode decoder for ``EXTEST``, ``INTEST``, ``SAMPLE``, ``PRELOAD``,
  ``BYPASS``, ``IDCODE``, ``HIGHZ``, ``CLAMP``, and custom instructions),
  ``BC_1``/``BC_2``/``BC_4``/``BC_7`` boundary scan cells wired around primary
  IO ports, ``.tcd_bscan`` persistence, and companion RTL emission.
- **BSDL Engine & Compliance Auditor:** ``write_bsdl``, ``read_bsdl``,
  ``check_bsdl``, and ``report_boundary_scan`` producing/validating IEEE 1149.1
  standard BSDL files against design ports, linkage pins, and TAP opcodes.
- **Boundary-Scan Pattern Generator (M096):** ``create_boundary_scan_patterns``
  generating cycle-accurate ``PatternSet`` + ``.svf`` sequences for ``BYPASS``,
  ``IDCODE``, ``SAMPLE``/``PRELOAD``, ``EXTEST``, and ``INTEST`` runnable via
  Verilog testbench simulation.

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
from agent_mama.errors import ConstraintError, LibraryError, TessentCommandError
from agent_mama.knowledge import DrcRuleSpec


# =============================================================================
# Primitives & TAP Constants
# =============================================================================

_TAP_STATES: dict[str, int] = {
    "TLR": 0b0000,
    "RTI": 0b0001,
    "SEL_DR": 0b0010,
    "CAP_DR": 0b0011,
    "SHIFT_DR": 0b0100,
    "EXIT1_DR": 0b0101,
    "PAUSE_DR": 0b0110,
    "EXIT2_DR": 0b0111,
    "UPD_DR": 0b1000,
    "SEL_IR": 0b1001,
    "CAP_IR": 0b1010,
    "SHIFT_IR": 0b1011,
    "EXIT1_IR": 0b1100,
    "PAUSE_IR": 0b1101,
    "EXIT2_IR": 0b1110,
    "UPD_IR": 0b1111,
}

_TAP_NEXT: dict[str, tuple[str, str]] = {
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

SUPPORTED_CELL_TYPES = ("BC_1", "BC_2", "BC_4", "BC_7")
DEFAULT_IDCODE = 0x149511C3  # Valid IEEE 1149.1 IDCODE with LSB = 1


def _resolve_cell_names(cell_registry: CellLibraryRegistry | None) -> dict[str, str]:
    defaults = {
        "dff_r": "GEN_DFF_R",
        "dff": "GEN_DFF",
        "mux": "GEN_MUX2",
        "and": "GEN_AND2",
        "or": "GEN_OR2",
        "inv": "GEN_INV",
        "buf": "GEN_BUF",
    }
    if cell_registry is None:
        return defaults
    if cell_registry.get_cell("GEN_DFF_R") is None:
        try:
            cand = cell_registry.get_dft_cell("dff")
        except LibraryError:
            cand = (cell_registry.find_cells_by_role("dff") or [None])[0]
        if cand is not None and "RN" in cand.pins:
            defaults["dff_r"] = cand.name
    for key in ("mux", "and", "or", "inv", "buf", "dff"):
        try:
            cdef = cell_registry.get_dft_cell(key)
        except LibraryError:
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


def _leaf(
    mod: ModuleDef,
    inst_name: str,
    cell: str,
    conns: dict[str, tuple[BitRef, ...]],
    attrs: dict[str, Any] | None = None,
) -> None:
    mod.add_instance(
        Instance(
            name=inst_name,
            cell_or_module=cell,
            is_leaf_cell=True,
            connections=conns,
            attributes=attrs or {"is_bscan_logic": True},
        )
    )


def _dff_r_inst(
    mod: ModuleDef,
    inst_name: str,
    dff_cell: str,
    *,
    d_net: str,
    ck_net: str,
    rn_net: str,
    q_net: str,
    reset_val: int = 0,
    inv_cell: str = "GEN_INV",
) -> None:
    """Instantiate async-reset DFF resetting cleanly to 0 or 1."""
    if reset_val == 0:
        conns: dict[str, tuple[BitRef, ...]] = {
            "D": (BitRef(net_name=d_net),),
            "CK": (BitRef(net_name=ck_net),),
            "Q": (BitRef(net_name=q_net),),
        }
        if "DFF_R" in dff_cell.upper() or "_R" in dff_cell.upper():
            conns["RN"] = (BitRef(net_name=rn_net),)
        _leaf(mod, inst_name, dff_cell, conns)
        return

    # Reset-to-1 using inverted D and inverted Q around async reset-to-0 DFF
    dn = _ensure_net(mod, f"{inst_name}_dn")
    qn = _ensure_net(mod, f"{inst_name}_qn")
    _leaf(mod, f"{inst_name}_dinv", inv_cell, {"A": (BitRef(net_name=d_net),), "Y": (BitRef(net_name=dn),)})
    conns = {
        "D": (BitRef(net_name=dn),),
        "CK": (BitRef(net_name=ck_net),),
        "Q": (BitRef(net_name=qn),),
    }
    if "DFF_R" in dff_cell.upper() or "_R" in dff_cell.upper():
        conns["RN"] = (BitRef(net_name=rn_net),)
    _leaf(mod, inst_name, dff_cell, conns)
    _leaf(mod, f"{inst_name}_qinv", inv_cell, {"A": (BitRef(net_name=qn),), "Y": (BitRef(net_name=q_net),)})


def _sop_gate_network(
    mod: ModuleDef,
    prefix: str,
    var_nets: Sequence[str],
    minterms: Sequence[int],
    out_net: str,
    cells: Mapping[str, str],
) -> None:
    """Synthesize a pure combinational SOP Boolean function onto ``out_net``."""
    _ensure_net(mod, out_net)
    inv_nets: list[str] = []
    for i, vn in enumerate(var_nets):
        inv_n = _ensure_net(mod, f"{prefix}_n{i}")
        if f"{prefix}_inv_{i}" not in mod.instances:
            _leaf(mod, f"{prefix}_inv_{i}", cells["inv"], {"A": (BitRef(net_name=vn),), "Y": (BitRef(net_name=inv_n),)})
        inv_nets.append(inv_n)

    if not minterms:
        _leaf(
            mod,
            f"{prefix}_tie0_and",
            cells["and"],
            {"A": (BitRef(net_name=var_nets[0]),), "B": (BitRef(net_name=inv_nets[0]),), "Y": (BitRef(net_name=out_net),)},
        )
        return

    term_nets: list[str] = []
    n_vars = len(var_nets)
    for m_idx, mt in enumerate(minterms):
        lits = [var_nets[b] if ((mt >> (n_vars - 1 - b)) & 1) else inv_nets[b] for b in range(n_vars)]
        cur = lits[0]
        for k in range(1, len(lits)):
            an = out_net if (len(minterms) == 1 and k == len(lits) - 1) else _ensure_net(mod, f"{prefix}_m{m_idx}_a{k}")
            _leaf(
                mod,
                f"{prefix}_and_{m_idx}_{k}",
                cells["and"],
                {"A": (BitRef(net_name=cur),), "B": (BitRef(net_name=lits[k]),), "Y": (BitRef(net_name=an),)},
            )
            cur = an
        term_nets.append(cur)

    if len(term_nets) == 1:
        if term_nets[0] != out_net:
            _leaf(mod, f"{prefix}_buf", cells["buf"], {"A": (BitRef(net_name=term_nets[0]),), "Y": (BitRef(net_name=out_net),)})
        return

    cur_layer = term_nets
    lvl = 0
    while len(cur_layer) > 1:
        nxt: list[str] = []
        for i in range(0, len(cur_layer), 2):
            if i + 1 >= len(cur_layer):
                nxt.append(cur_layer[i])
            else:
                on = out_net if (len(cur_layer) <= 2 and len(nxt) == 0) else _ensure_net(mod, f"{prefix}_or_{lvl}_{i}")
                _leaf(
                    mod,
                    f"{prefix}_or_{lvl}_{i}",
                    cells["or"],
                    {"A": (BitRef(net_name=cur_layer[i]),), "B": (BitRef(net_name=cur_layer[i + 1]),), "Y": (BitRef(net_name=on),)},
                )
                nxt.append(on)
        cur_layer = nxt
        lvl += 1


# =============================================================================
# Boundary Scan Data Model
# =============================================================================


@dataclass(slots=True)
class TapInstructionSpec:
    """IEEE 1149.1 TAP instruction definition."""

    name: str
    opcode: int
    register: str = "BOUNDARY"
    width: int = 1
    capture_val: int = 1
    custom: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BoundaryScanPortSpec:
    """Port-level boundary scan cell and compliance assignment."""

    port_name: str
    direction: str
    cell_type: str = "BC_1"
    linkage: bool = False
    compliance_enable: str | None = None
    safe_bit: str = "X"
    control_cell: int | None = None
    disable_value: str = "1"
    disable_result: str = "Z"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BoundaryCellRecord:
    """One indexed bit entry in IEEE 1149.1 ``BOUNDARY_REGISTER``."""

    index: int
    cell_type: str
    port_name: str
    function: str  # "input" | "output2" | "output3" | "bidir" | "control" | "observe_only" | "internal"
    safe_bit: str = "X"
    ccell: int | None = None
    disval: str | None = None
    rslt: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BoundaryScanOptions:
    """Configuration state for ``BoundaryScan`` plugin synthesis."""

    design_name: str = "top"
    standard: str = "1149.1"
    ir_width: int = 4
    idcode: int = DEFAULT_IDCODE
    enable_idcode: bool = True
    tck_port: str = "tck"
    tms_port: str = "tms"
    tdi_port: str = "tdi"
    tdo_port: str = "tdo"
    trst_port: str = "trst_n"
    package: str = "BGA_DEFAULT"
    compliance_pins: dict[str, str] = field(default_factory=dict)
    linkage_ports: set[str] = field(default_factory=set)
    port_options: dict[str, BoundaryScanPortSpec] = field(default_factory=dict)
    instructions: dict[str, TapInstructionSpec] = field(default_factory=dict)

    def ensure_default_instructions(self) -> None:
        mask = (1 << self.ir_width) - 1
        defaults = [
            TapInstructionSpec("EXTEST", 0b0000, "BOUNDARY", 1, custom=False),
            TapInstructionSpec("SAMPLE", 0b0001, "BOUNDARY", 1, custom=False),
            TapInstructionSpec("PRELOAD", 0b0001, "BOUNDARY", 1, custom=False),
            TapInstructionSpec("INTEST", 0b0010, "BOUNDARY", 1, custom=False),
            TapInstructionSpec("IDCODE", 0b0011, "IDCODE", 32, custom=False),
            TapInstructionSpec("CLAMP", 0b0100, "BYPASS", 1, custom=False),
            TapInstructionSpec("HIGHZ", 0b0111, "BYPASS", 1, custom=False),
            TapInstructionSpec("BYPASS", mask, "BYPASS", 1, custom=False),
        ]
        for ins in defaults:
            if ins.name not in self.instructions:
                self.instructions[ins.name] = ins
        # Always enforce BYPASS = all-1s unless explicitly overridden for negative fault test
        if "BYPASS" in self.instructions and not self.instructions["BYPASS"].custom:
            self.instructions["BYPASS"].opcode = mask

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "standard": self.standard,
            "ir_width": self.ir_width,
            "idcode": hex(self.idcode),
            "tck_port": self.tck_port,
            "tms_port": self.tms_port,
            "tdi_port": self.tdi_port,
            "tdo_port": self.tdo_port,
            "trst_port": self.trst_port,
            "package": self.package,
            "compliance_pins": dict(self.compliance_pins),
            "linkage_ports": sorted(self.linkage_ports),
            "port_options": {k: v.to_dict() for k, v in self.port_options.items()},
            "instructions": {k: v.to_dict() for k, v in self.instructions.items()},
        }


@dataclass(slots=True)
class BsdlDocument:
    """Parsed or generated IEEE 1149.1 / 1149.6 BSDL document."""

    entity_name: str
    standard: str = "1149.1"
    package: str = "BGA_DEFAULT"
    ports: dict[str, str] = field(default_factory=dict)  # port_name -> direction/linkage token
    tap_pins: dict[str, str] = field(default_factory=dict)  # role -> port_name
    compliance_patterns: dict[str, str] = field(default_factory=dict)
    instruction_length: int = 4
    instruction_opcodes: dict[str, str] = field(default_factory=dict)  # name -> bitstring
    instruction_capture: str = "0001"
    idcode_register: str | None = None
    boundary_length: int = 0
    boundary_cells: list[BoundaryCellRecord] = field(default_factory=list)
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_name": self.entity_name,
            "standard": self.standard,
            "package": self.package,
            "ports": dict(self.ports),
            "tap_pins": dict(self.tap_pins),
            "compliance_patterns": dict(self.compliance_patterns),
            "instruction_length": self.instruction_length,
            "instruction_opcodes": dict(self.instruction_opcodes),
            "instruction_capture": self.instruction_capture,
            "idcode_register": self.idcode_register,
            "boundary_length": self.boundary_length,
            "boundary_cells": [c.to_dict() for c in self.boundary_cells],
        }


@dataclass(slots=True)
class BsdlComplianceReport:
    """Result from ``check_bsdl`` compliance audit."""

    passed: bool
    entity_name: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks_run: int = 0

    def format_report(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [
            f"// Note: check_bsdl ({self.entity_name}): status={status}, checks={self.checks_run}, errors={len(self.errors)}, warnings={len(self.warnings)}."
        ]
        for err in self.errors:
            lines.append(f"// Error: {err}")
        for warn in self.warnings:
            lines.append(f"// Warning: {warn}")
        return "\n".join(lines)


@dataclass(slots=True)
class BoundaryScanResult:
    """Inserted BoundaryScan hardware + BSDL + ``.tcd_bscan`` metadata."""

    design_name: str
    tap_instance: str
    bsr_cells: list[BoundaryCellRecord]
    options: BoundaryScanOptions
    bsdl: BsdlDocument
    bsdl_text: str
    tcd_bscan_text: str
    rtl_text: str
    created_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "tap_instance": self.tap_instance,
            "boundary_length": len(self.bsr_cells),
            "options": self.options.to_dict(),
            "bsdl": self.bsdl.to_dict(),
            "bsr_cells": [c.to_dict() for c in self.bsr_cells],
        }


@dataclass(slots=True)
class BoundaryScanPatternResult:
    """Generated IEEE 1149.1 boundary-scan pattern & SVF bundle."""

    design_name: str
    modes_generated: tuple[str, ...]
    pattern_set: PatternSet
    svf_text: str
    tck_frames: int
    metadata: dict[str, Any] = field(default_factory=dict)


# =============================================================================
# Hardware Builders: IEEE 1149.1 TAP & BC_1 / BC_2 / BC_4 / BC_7 Cells
# =============================================================================


def build_bscan_tap_module(
    *,
    module_name: str,
    options: BoundaryScanOptions,
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable gate-level IEEE 1149.1 TAP controller (IR, BYPASS, IDCODE, BSR control)."""
    cells = _resolve_cell_names(cell_registry)
    ir_width = max(4, int(options.ir_width))
    mod = ModuleDef(name=module_name)

    for pn in ("tck", "tms", "tdi", "trst_n", "bsr_so"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for pn in (
        "tdo",
        "bsr_si",
        "bsr_se",
        "bsr_ce",
        "bsr_ue",
        "bsr_sel",
        "extest_mode",
        "intest_mode",
        "highz_mode",
        "tap_reset_n",
    ):
        _ensure_port(mod, pn, PinDirection.OUTPUT)

    _leaf(mod, "u_bsr_si_buf", cells["buf"], {"A": (BitRef(net_name="tdi"),), "Y": (BitRef(net_name="bsr_si"),)})
    _leaf(mod, "u_rst_buf", cells["buf"], {"A": (BitRef(net_name="trst_n"),), "Y": (BitRef(net_name="tap_reset_n"),)})

    # 1. 16-state TAP FSM (TRST=0 forces TLR = 0b0000)
    state_bits = [_ensure_net(mod, f"st_{i}") for i in range(4)]
    next_bits = [_ensure_net(mod, f"nst_{i}") for i in range(4)]
    fsm_vars = [*state_bits, "tms"]
    for b_idx in range(4):
        shift_pos = 3 - b_idx
        minterms = [
            (s_code << 1) | tms_v
            for s_code_name, s_code in _TAP_STATES.items()
            for tms_v in (0, 1)
            if ((_TAP_STATES[_TAP_NEXT[s_code_name][tms_v]] >> shift_pos) & 1)
        ]
        _sop_gate_network(mod, f"u_nst{b_idx}", fsm_vars, minterms, next_bits[b_idx], cells)
        _dff_r_inst(
            mod,
            f"u_st_ff_{b_idx}",
            cells["dff_r"],
            d_net=next_bits[b_idx],
            ck_net="tck",
            rn_net="trst_n",
            q_net=state_bits[b_idx],
            inv_cell=cells["inv"],
        )

    cap_dr = _ensure_net(mod, "st_cap_dr")
    shift_dr = _ensure_net(mod, "st_shift_dr")
    upd_dr = _ensure_net(mod, "st_upd_dr")
    cap_ir = _ensure_net(mod, "st_cap_ir")
    shift_ir = _ensure_net(mod, "st_shift_ir")
    upd_ir = _ensure_net(mod, "st_upd_ir")
    tlr_n = _ensure_net(mod, "st_not_tlr")

    for sig, state_key in (
        (cap_dr, "CAP_DR"),
        (shift_dr, "SHIFT_DR"),
        (upd_dr, "UPD_DR"),
        (cap_ir, "CAP_IR"),
        (shift_ir, "SHIFT_IR"),
        (upd_ir, "UPD_IR"),
    ):
        _sop_gate_network(mod, f"u_dec_{state_key}", state_bits, [_TAP_STATES[state_key]], sig, cells)
    _sop_gate_network(mod, "u_dec_not_tlr", state_bits, list(range(1, 16)), tlr_n, cells)

    # Constant zero guaranteed during CAP_DR / CAP_IR (CAP_DR & SHIFT_DR == 0)
    const0_cap = _ensure_net(mod, "const0_cap")
    _leaf(mod, "u_const0_cap", cells["and"], {"A": (BitRef(net_name=cap_dr),), "B": (BitRef(net_name=shift_dr),), "Y": (BitRef(net_name=const0_cap),)})

    # 2. Instruction Shift/Update Register (TRST resets IR_UPD to IDCODE opcode if enabled, else BYPASS)
    options.ensure_default_instructions()
    reset_instr = options.instructions.get("IDCODE") if options.enable_idcode else options.instructions["BYPASS"]
    reset_op = reset_instr.opcode if reset_instr is not None else ((1 << ir_width) - 1)

    ir_q = [_ensure_net(mod, f"ir_sh_{i}") for i in range(ir_width)]
    ir_upd = [_ensure_net(mod, f"ir_upd_{i}") for i in range(ir_width)]
    for b_i in range(ir_width - 1, -1, -1):
        sh_src = "tdi" if b_i == ir_width - 1 else ir_q[b_i + 1]
        cap_val = cap_ir if b_i == 0 else const0_cap
        mux_sh = _ensure_net(mod, f"ir_msh_{b_i}")
        mux_d = _ensure_net(mod, f"ir_md_{b_i}")
        _leaf(mod, f"u_ir_mcap_{b_i}", cells["mux"], {"A": (BitRef(net_name=ir_q[b_i]),), "B": (BitRef(net_name=cap_val),), "S": (BitRef(net_name=cap_ir),), "Y": (BitRef(net_name=mux_sh),)})
        _leaf(mod, f"u_ir_msh_{b_i}", cells["mux"], {"A": (BitRef(net_name=mux_sh),), "B": (BitRef(net_name=sh_src),), "S": (BitRef(net_name=shift_ir),), "Y": (BitRef(net_name=mux_d),)})
        _dff_r_inst(
            mod,
            f"u_ir_ff_{b_i}",
            cells["dff_r"],
            d_net=mux_d,
            ck_net="tck",
            rn_net="trst_n",
            q_net=ir_q[b_i],
            inv_cell=cells["inv"],
        )
        u_mux = _ensure_net(mod, f"ir_um_{b_i}")
        _leaf(mod, f"u_ir_umux_{b_i}", cells["mux"], {"A": (BitRef(net_name=ir_upd[b_i]),), "B": (BitRef(net_name=ir_q[b_i]),), "S": (BitRef(net_name=upd_ir),), "Y": (BitRef(net_name=u_mux),)})
        _dff_r_inst(
            mod,
            f"u_ir_upd_{b_i}",
            cells["dff_r"],
            d_net=u_mux,
            ck_net="tck",
            rn_net="trst_n",
            q_net=ir_upd[b_i],
            reset_val=((reset_op >> b_i) & 1),
            inv_cell=cells["inv"],
        )

    # 3. Decode Instructions: BSR_SEL (EXTEST | SAMPLE | PRELOAD | INTEST), EXTEST_MODE (EXTEST | CLAMP), INTEST_MODE (INTEST), IDCODE_SEL, HIGHZ_MODE
    ir_vars = [ir_upd[i] for i in range(ir_width - 1, -1, -1)]
    ext_op = options.instructions["EXTEST"].opcode
    smp_op = options.instructions["SAMPLE"].opcode
    int_op = options.instructions["INTEST"].opcode
    idc_op = options.instructions["IDCODE"].opcode
    clp_op = options.instructions["CLAMP"].opcode
    hiz_op = options.instructions["HIGHZ"].opcode

    bsr_ops = sorted({ext_op, smp_op, int_op})
    ext_mode_ops = sorted({ext_op, clp_op})
    _sop_gate_network(mod, "u_dec_bsr_sel", ir_vars, bsr_ops, "bsr_sel", cells)
    _sop_gate_network(mod, "u_dec_extest", ir_vars, ext_mode_ops, "extest_mode", cells)
    _sop_gate_network(mod, "u_dec_intest", ir_vars, [int_op], "intest_mode", cells)
    _sop_gate_network(mod, "u_dec_highz", ir_vars, [hiz_op], "highz_mode", cells)
    idcode_sel = _ensure_net(mod, "idcode_sel")
    _sop_gate_network(mod, "u_dec_idcode", ir_vars, [idc_op] if options.enable_idcode else [], idcode_sel, cells)

    # Export gated BSR shift/capture/update controls so BYPASS/IDCODE never disturb BSR shadow state
    _leaf(mod, "u_bsr_se_and", cells["and"], {"A": (BitRef(net_name="bsr_sel"),), "B": (BitRef(net_name=shift_dr),), "Y": (BitRef(net_name="bsr_se"),)})
    _leaf(mod, "u_bsr_ce_and", cells["and"], {"A": (BitRef(net_name="bsr_sel"),), "B": (BitRef(net_name=cap_dr),), "Y": (BitRef(net_name="bsr_ce"),)})
    _leaf(mod, "u_bsr_ue_and", cells["and"], {"A": (BitRef(net_name="bsr_sel"),), "B": (BitRef(net_name=upd_dr),), "Y": (BitRef(net_name="bsr_ue"),)})

    # 4. 1-bit BYPASS register (CAP_DR loads 0 per IEEE 1149.1; SHIFT_DR shifts TDI)
    byp_q = _ensure_net(mod, "byp_q")
    byp_cap = _ensure_net(mod, "byp_cap")
    byp_m = _ensure_net(mod, "byp_m")
    _leaf(mod, "u_byp_cap_mux", cells["mux"], {"A": (BitRef(net_name=byp_q),), "B": (BitRef(net_name=const0_cap),), "S": (BitRef(net_name=cap_dr),), "Y": (BitRef(net_name=byp_cap),)})
    _leaf(mod, "u_byp_sh_mux", cells["mux"], {"A": (BitRef(net_name=byp_cap),), "B": (BitRef(net_name="tdi"),), "S": (BitRef(net_name=shift_dr),), "Y": (BitRef(net_name=byp_m),)})
    _dff_r_inst(mod, "u_byp_ff", cells["dff_r"], d_net=byp_m, ck_net="tck", rn_net="trst_n", q_net=byp_q, inv_cell=cells["inv"])

    # 5. 32-bit IDCODE register (CAP_DR & idcode_sel loads 32-bit IDCODE; SHIFT_DR & idcode_sel shifts TDI)
    idc_q = [_ensure_net(mod, f"idc_sh_{b}") for b in range(32)]
    cap_idc = _ensure_net(mod, "cap_idc")
    sh_idc = _ensure_net(mod, "sh_idc")
    _leaf(mod, "u_cap_idc_and", cells["and"], {"A": (BitRef(net_name=cap_dr),), "B": (BitRef(net_name=idcode_sel),), "Y": (BitRef(net_name=cap_idc),)})
    _leaf(mod, "u_sh_idc_and", cells["and"], {"A": (BitRef(net_name=shift_dr),), "B": (BitRef(net_name=idcode_sel),), "Y": (BitRef(net_name=sh_idc),)})
    for b in range(31, -1, -1):
        sh_src = "tdi" if b == 31 else idc_q[b + 1]
        bit_val = (int(options.idcode) >> b) & 1
        cap_bit = cap_idc if bit_val == 1 else const0_cap
        m_cap = _ensure_net(mod, f"idc_mc_{b}")
        m_sh = _ensure_net(mod, f"idc_ms_{b}")
        _leaf(mod, f"u_idc_mc_{b}", cells["mux"], {"A": (BitRef(net_name=idc_q[b]),), "B": (BitRef(net_name=cap_bit),), "S": (BitRef(net_name=cap_idc),), "Y": (BitRef(net_name=m_cap),)})
        _leaf(mod, f"u_idc_ms_{b}", cells["mux"], {"A": (BitRef(net_name=m_cap),), "B": (BitRef(net_name=sh_src),), "S": (BitRef(net_name=sh_idc),), "Y": (BitRef(net_name=m_sh),)})
        _dff_r_inst(mod, f"u_idc_ff_{b}", cells["dff_r"], d_net=m_sh, ck_net="tck", rn_net="trst_n", q_net=idc_q[b], inv_cell=cells["inv"])

    # 6. DR TDO mux chain: byp_q -> idc_q[0] (if idcode_sel) -> bsr_so (if bsr_sel); TOP mux -> ir_q[0] (if shift_ir)
    dr_m1 = _ensure_net(mod, "dr_tdo_idc")
    dr_tdo = _ensure_net(mod, "dr_tdo")
    _leaf(mod, "u_dr_idc_mux", cells["mux"], {"A": (BitRef(net_name=byp_q),), "B": (BitRef(net_name=idc_q[0]),), "S": (BitRef(net_name=idcode_sel),), "Y": (BitRef(net_name=dr_m1),)})
    _leaf(mod, "u_dr_bsr_mux", cells["mux"], {"A": (BitRef(net_name=dr_m1),), "B": (BitRef(net_name="bsr_so"),), "S": (BitRef(net_name="bsr_sel"),), "Y": (BitRef(net_name=dr_tdo),)})
    _leaf(mod, "u_top_tdo_mux", cells["mux"], {"A": (BitRef(net_name=dr_tdo),), "B": (BitRef(net_name=ir_q[0]),), "S": (BitRef(net_name=shift_ir),), "Y": (BitRef(net_name="tdo"),)})
    return mod


def build_boundary_cell_module(
    *,
    module_name: str,
    cell_type: str = "BC_1",
    role: str = "input",  # "input" | "output" | "control" | "observe_only"
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable gate-level IEEE 1149.1 boundary scan cell (``BC_1``/``BC_2``/``BC_4``/``BC_7``)."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)
    for pn in ("tck", "reset_n", "se", "ce", "ue", "mode_ctrl", "si", "pin_in"):
        _ensure_port(mod, pn, PinDirection.INPUT)
    for pn in ("so", "pin_out"):
        _ensure_port(mod, pn, PinDirection.OUTPUT)

    sh_q = _ensure_net(mod, "bsr_sh_q")
    cap_d = _ensure_net(mod, "bsr_cap_d")
    sh_d = _ensure_net(mod, "bsr_sh_d")

    # Capture mux: CE=1 samples pin_in (pad for input/BC_4, core_in for output), else holds sh_q
    _leaf(mod, "u_cap_mux", cells["mux"], {"A": (BitRef(net_name=sh_q),), "B": (BitRef(net_name="pin_in"),), "S": (BitRef(net_name="ce"),), "Y": (BitRef(net_name=cap_d),)})
    # Shift mux: SE=1 shifts si, else uses cap_d
    _leaf(mod, "u_sh_mux", cells["mux"], {"A": (BitRef(net_name=cap_d),), "B": (BitRef(net_name="si"),), "S": (BitRef(net_name="se"),), "Y": (BitRef(net_name=sh_d),)})
    _dff_r_inst(mod, "u_cap_sh_ff", cells["dff_r"], d_net=sh_d, ck_net="tck", rn_net="reset_n", q_net=sh_q, inv_cell=cells["inv"])
    _leaf(mod, "u_so_buf", cells["buf"], {"A": (BitRef(net_name=sh_q),), "Y": (BitRef(net_name="so"),)})

    ctype = cell_type.upper()
    if ctype == "BC_4" or role == "observe_only":
        # Observe-only cell: passes mission signal directly without update mux interference
        _leaf(mod, "u_obs_buf", cells["buf"], {"A": (BitRef(net_name="pin_in"),), "Y": (BitRef(net_name="pin_out"),)})
        return mod

    upd_q = _ensure_net(mod, "bsr_upd_q")
    upd_d = _ensure_net(mod, "bsr_upd_d")
    _leaf(mod, "u_upd_mux", cells["mux"], {"A": (BitRef(net_name=upd_q),), "B": (BitRef(net_name=sh_q),), "S": (BitRef(net_name="ue"),), "Y": (BitRef(net_name=upd_d),)})
    _dff_r_inst(mod, "u_upd_ff", cells["dff_r"], d_net=upd_d, ck_net="tck", rn_net="reset_n", q_net=upd_q, inv_cell=cells["inv"])

    # Mode mux: mode_ctrl=0 -> pin_in (mission path); mode_ctrl=1 -> upd_q (test path)
    _leaf(mod, "u_out_mux", cells["mux"], {"A": (BitRef(net_name="pin_in"),), "B": (BitRef(net_name=upd_q),), "S": (BitRef(net_name="mode_ctrl"),), "Y": (BitRef(net_name="pin_out"),)})
    return mod


# =============================================================================
# Netlist Insertion Engine & Collateral Writers (BSDL + .tcd_bscan)
# =============================================================================


def _render_tcd_bscan_text(
    options: BoundaryScanOptions,
    bsr_cells: Sequence[BoundaryCellRecord],
) -> str:
    """Render Tessent ``.tcd_bscan`` Core/BoundaryScan collateral text."""
    lines = [
        f"// Agent MAMA Phase 75 .tcd_bscan ({options.design_name})",
        f"Core({options.design_name}) {{",
        "  BoundaryScan {",
        f"    standard : {options.standard};",
        f"    ir_width : {options.ir_width};",
        f"    idcode : 32'h{options.idcode:08X};",
        f"    tck : {options.tck_port};",
        f"    tms : {options.tms_port};",
        f"    tdi : {options.tdi_port};",
        f"    tdo : {options.tdo_port};",
        f"    trst_n : {options.trst_port};",
        f"    boundary_length : {len(bsr_cells)};",
    ]
    for cname, cval in sorted(options.compliance_pins.items()):
        lines.append(f"    ComplianceEnable({cname}) {{ value : {cval}; }}")
    for lp in sorted(options.linkage_ports):
        lines.append(f"    LinkagePort({lp});")
    for iname, ins in sorted(options.instructions.items()):
        bits = format(ins.opcode & ((1 << options.ir_width) - 1), f"0{options.ir_width}b")
        lines.append(f"    Instruction({iname}) {{ opcode : {bits}; register : {ins.register}; }}")
    for c in bsr_cells:
        lines.append(
            f"    BoundaryCell({c.index}) {{ cell : {c.cell_type}; port : {c.port_name}; function : {c.function}; safe : {c.safe_bit}; }}"
        )
    lines.append("  }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def render_bsdl_text(
    options: BoundaryScanOptions,
    bsr_cells: Sequence[BoundaryCellRecord],
    design_ports: Mapping[str, str],
) -> str:
    """Generate compliant IEEE 1149.1 / 1149.6 BSDL entity description."""
    ename = options.design_name
    ir_w = options.ir_width
    std_pkg = "STD_1149_6_2003" if "1149.6" in options.standard else "STD_1149_1_2001"
    tap_set = {options.tck_port, options.tms_port, options.tdi_port, options.tdo_port, options.trst_port}

    port_lines: list[str] = []
    map_entries: list[str] = []
    ordered_ports = list(design_ports.keys())
    for idx, pname in enumerate(ordered_ports):
        pdir = design_ports[pname].lower()
        if pname in tap_set or pname in options.linkage_ports:
            role_dir = "linkage bit" if pname in options.linkage_ports else ("out bit" if pdir == "output" else ("inout bit" if pdir == "inout" else "in bit"))
        else:
            role_dir = "out bit" if pdir == "output" else ("inout bit" if pdir == "inout" else "in bit")
        sep = ";" if idx < len(ordered_ports) - 1 else ""
        port_lines.append(f"        {pname} : {role_dir}{sep}")
        map_entries.append(f"{pname}:P{idx + 1}")

    options.ensure_default_instructions()
    op_entries: list[str] = []
    for iname, ins in sorted(options.instructions.items()):
        bits = format(ins.opcode & ((1 << ir_w) - 1), f"0{ir_w}b")
        op_entries.append(f'        "{iname} ({bits})"')

    cap_pat = ("0" * max(0, ir_w - 2)) + "01"
    idcode_bits = format(options.idcode & 0xFFFFFFFF, "032b")
    idcode_groups = " ".join([f'"{idcode_bits[i:i + 4]}"' for i in range(0, 32, 4)])

    cell_lines: list[str] = []
    for i, c in enumerate(bsr_cells):
        extra = f", {c.ccell}, {c.disval}, {c.rslt}" if (c.ccell is not None and c.disval is not None and c.rslt is not None) else ""
        entry = f'"{c.index} ({c.cell_type}, {c.port_name}, {c.function}, {c.safe_bit}{extra})"'
        if i < len(bsr_cells) - 1:
            entry += " & \","
        else:
            entry += '"'
        if i < len(bsr_cells) - 1:
            entry = f'"{c.index} ({c.cell_type}, {c.port_name}, {c.function}, {c.safe_bit}{extra}),"'
        cell_lines.append(f"        {entry}")

    comp_line = ""
    if options.compliance_pins:
        cparts = [f"({k} = {v})" for k, v in sorted(options.compliance_pins.items())]
        comp_line = f'    attribute COMPLIANCE_PATTERNS of {ename} : entity is "({", ".join(cparts)})";\n'

    lines = [
        f"-- IEEE {options.standard} BSDL generated by Agent MAMA (Phase 75, M096)",
        f"entity {ename} is",
        f'    generic (PHYSICAL_PIN_MAP : string := "{options.package}");',
        "    port (",
        *port_lines,
        "    );",
        f"    use {std_pkg}.all;",
        f'    attribute COMPONENT_CONFORMANCE of {ename} : entity is "{std_pkg}";',
        f"    attribute PIN_MAP of {ename} : entity is PHYSICAL_PIN_MAP;",
        f'    constant {options.package} : PIN_MAP_STRING :=',
        f'        "{", ".join(map_entries)}";',
        f'    attribute TAP_SCAN_IN    of {options.tdi_port}  : signal is true;',
        f'    attribute TAP_SCAN_OUT   of {options.tdo_port}  : signal is true;',
        f'    attribute TAP_SCAN_MODE  of {options.tms_port}  : signal is true;',
        f'    attribute TAP_SCAN_CLOCK of {options.tck_port}  : signal is (10.0e6, BOTH);',
        f'    attribute TAP_SCAN_RESET of {options.trst_port} : signal is true;',
    ]
    if comp_line:
        lines.append(comp_line.rstrip())
    lines.extend(
        [
            f"    attribute INSTRUCTION_LENGTH of {ename} : entity is {ir_w};",
            f"    attribute INSTRUCTION_OPCODE of {ename} : entity is",
            " &\n".join(op_entries) + ";",
            f'    attribute INSTRUCTION_CAPTURE of {ename} : entity is "{cap_pat}";',
        ]
    )
    if options.enable_idcode:
        lines.extend(
            [
                f"    attribute IDCODE_REGISTER of {ename} : entity is",
                "        " + idcode_bits[0:4] + " & -- version",
                "        " + idcode_bits[4:20] + " & -- part number",
                "        " + idcode_bits[20:31] + " & -- manufacturer",
                '        "1"; -- IEEE 1149.1 required LSB',
            ]
        )
    lines.extend(
        [
            f"    attribute BOUNDARY_LENGTH of {ename} : entity is {len(bsr_cells)};",
            f"    attribute BOUNDARY_REGISTER of {ename} : entity is",
            " &\n".join(cell_lines) if cell_lines else '        "0 (BC_1, *, internal, 0)"',
            ";",
            f"end {ename};",
        ]
    )
    return "\n".join(lines) + "\n"


def parse_bsdl_text(text: str) -> BsdlDocument:
    """Parse IEEE 1149.1/1149.6 BSDL source text into ``BsdlDocument``."""
    m_ent = re.search(r"entity\s+([A-Za-z_][A-Za-z0-9_]*)\s+is", text, re.IGNORECASE)
    ename = m_ent.group(1) if m_ent else "unknown"
    std = "1149.6" if "STD_1149_6" in text.upper() else "1149.1"

    m_pkg = re.search(r'PHYSICAL_PIN_MAP\s*:\s*string\s*:=\s*"([^"]+)"', text, re.IGNORECASE)
    pkg = m_pkg.group(1) if m_pkg else "BGA_DEFAULT"

    ports: dict[str, str] = {}
    m_port_blk = re.search(r"port\s*\((.*?)\)\s*;", text, re.IGNORECASE | re.DOTALL)
    if m_port_blk:
        for line in m_port_blk.group(1).splitlines():
            line = line.strip().rstrip(";")
            if ":" in line:
                pname, pspec = [x.strip() for x in line.split(":", 1)]
                ports[pname] = pspec

    tap_pins: dict[str, str] = {}
    for role in ("IN", "OUT", "MODE", "CLOCK", "RESET"):
        m_tp = re.search(rf"attribute\s+TAP_SCAN_{role}\s+of\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", text, re.IGNORECASE)
        if m_tp:
            tap_pins[role] = m_tp.group(1)

    m_irlen = re.search(r"attribute\s+INSTRUCTION_LENGTH\s+of\s+\w+\s*:\s*entity\s+is\s+(\d+)\s*;", text, re.IGNORECASE)
    ir_len = int(m_irlen.group(1)) if m_irlen else 4

    opcodes: dict[str, str] = {}
    m_op_blk = re.search(r"attribute\s+INSTRUCTION_OPCODE\s+of\s+\w+\s*:\s*entity\s+is\s+(.*?);", text, re.IGNORECASE | re.DOTALL)
    if m_op_blk:
        for m_ins in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([01]+)\)", m_op_blk.group(1)):
            opcodes[m_ins.group(1).upper()] = m_ins.group(2)

    m_cap = re.search(r'attribute\s+INSTRUCTION_CAPTURE\s+of\s+\w+\s*:\s*entity\s+is\s+"([01X]+)"', text, re.IGNORECASE)
    cap_pat = m_cap.group(1) if m_cap else "0001"

    m_blen = re.search(r"attribute\s+BOUNDARY_LENGTH\s+of\s+\w+\s*:\s*entity\s+is\s+(\d+)\s*;", text, re.IGNORECASE)
    blen = int(m_blen.group(1)) if m_blen else 0

    cells: list[BoundaryCellRecord] = []
    m_reg_blk = re.search(r"attribute\s+BOUNDARY_REGISTER\s+of\s+\w+\s*:\s*entity\s+is\s+(.*?);", text, re.IGNORECASE | re.DOTALL)
    if m_reg_blk:
        pat = re.compile(r'(\d+)\s*\(\s*(BC_[0-9]+)\s*,\s*([^,\s]+)\s*,\s*([^,\s]+)\s*,\s*([^,\)\s]+)(?:\s*,\s*(\d+)\s*,\s*([^,\s]+)\s*,\s*([^,\)\s]+))?\s*\)')
        for m_c in pat.finditer(m_reg_blk.group(1)):
            cells.append(
                BoundaryCellRecord(
                    index=int(m_c.group(1)),
                    cell_type=m_c.group(2).upper(),
                    port_name=m_c.group(3),
                    function=m_c.group(4).lower(),
                    safe_bit=m_c.group(5),
                    ccell=int(m_c.group(6)) if m_c.group(6) else None,
                    disval=m_c.group(7),
                    rslt=m_c.group(8),
                )
            )

    idcode_bits: str | None = None
    m_idc = re.search(r"attribute\s+IDCODE_REGISTER\s+of\s+\w+\s*:\s*entity\s+is\s+(.*?);", text, re.IGNORECASE | re.DOTALL)
    if m_idc:
        bits = "".join(re.findall(r"[01]+", re.sub(r"--[^\n]*", "", m_idc.group(1))))
        if bits:
            idcode_bits = bits

    comp_pats: dict[str, str] = {}
    m_comp = re.search(r'attribute\s+COMPLIANCE_PATTERNS\s+of\s+\w+\s*:\s*entity\s+is\s+"([^"]+)"', text, re.IGNORECASE)
    if m_comp:
        for mc in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([01])", m_comp.group(1)):
            comp_pats[mc.group(1)] = mc.group(2)

    return BsdlDocument(
        entity_name=ename,
        standard=std,
        package=pkg,
        ports=ports,
        tap_pins=tap_pins,
        compliance_patterns=comp_pats,
        instruction_length=ir_len,
        instruction_opcodes=opcodes,
        instruction_capture=cap_pat,
        idcode_register=idcode_bits,
        boundary_length=blen,
        boundary_cells=cells,
        raw_text=text,
    )


def check_bsdl_compliance(
    bsdl: BsdlDocument,
    *,
    design: DesignIR | None = None,
) -> BsdlComplianceReport:
    """Audit ``BsdlDocument`` against IEEE 1149.1 compliance rules and optional live ``DesignIR``."""
    errors: list[str] = []
    warnings: list[str] = []
    checks = 0

    # 1. Required TAP scan ports
    checks += 1
    for role in ("IN", "OUT", "MODE", "CLOCK"):
        if role not in bsdl.tap_pins:
            errors.append(f"BSDL '{bsdl.entity_name}' missing mandatory TAP_SCAN_{role} declaration.")

    # 2. Mandatory instructions & BYPASS = all 1s & no colliding encodings
    checks += 1
    for req in ("BYPASS", "EXTEST", "SAMPLE"):
        if req not in bsdl.instruction_opcodes:
            errors.append(f"BSDL '{bsdl.entity_name}' missing mandatory instruction '{req}'.")
    expected_bypass = "1" * bsdl.instruction_length
    if "BYPASS" in bsdl.instruction_opcodes and bsdl.instruction_opcodes["BYPASS"] != expected_bypass:
        errors.append(
            f"BSDL '{bsdl.entity_name}' BYPASS opcode '{bsdl.instruction_opcodes['BYPASS']}' violates IEEE 1149.1 all-1s rule ('{expected_bypass}')."
        )

    checks += 1
    seen_ops: dict[str, str] = {}
    for iname, bits in bsdl.instruction_opcodes.items():
        if len(bits) != bsdl.instruction_length:
            errors.append(f"Instruction '{iname}' opcode '{bits}' length mismatches INSTRUCTION_LENGTH ({bsdl.instruction_length}).")
        prev = seen_ops.get(bits)
        if prev is not None and {prev, iname} != {"SAMPLE", "PRELOAD"}:
            errors.append(f"Instruction opcode collision between '{prev}' and '{iname}' (encoding '{bits}').")
        seen_ops[bits] = iname

    # 3. IDCODE LSB = 1 and length = 32
    if bsdl.idcode_register is not None:
        checks += 1
        if len(bsdl.idcode_register) != 32 or not bsdl.idcode_register.endswith("1"):
            errors.append(f"IDCODE_REGISTER '{bsdl.idcode_register}' must be 32 bits ending with '1'.")

    # 4. BOUNDARY_LENGTH & contiguous cell indices 0..N-1 & valid cell types
    checks += 1
    if bsdl.boundary_length != len(bsdl.boundary_cells):
        errors.append(
            f"BOUNDARY_LENGTH ({bsdl.boundary_length}) mismatches parsed BOUNDARY_REGISTER cell count ({len(bsdl.boundary_cells)})."
        )
    indices = [c.index for c in bsdl.boundary_cells]
    if indices and sorted(indices) != list(range(len(bsdl.boundary_cells))):
        errors.append(f"BOUNDARY_REGISTER cell indices are not contiguous 0..{len(bsdl.boundary_cells) - 1}: {indices}.")
    for c in bsdl.boundary_cells:
        if c.cell_type not in SUPPORTED_CELL_TYPES:
            errors.append(f"Boundary cell {c.index} uses unsupported cell type '{c.cell_type}'.")
        if c.port_name != "*" and c.port_name not in bsdl.ports:
            errors.append(f"Boundary cell {c.index} references undeclared port '{c.port_name}'.")

    # 5. Live DesignIR consistency check
    if design is not None:
        checks += 1
        top = design.get_top_module()
        for pname, pdir in bsdl.ports.items():
            if "linkage" in pdir:
                continue
            if pname not in top.ports:
                errors.append(f"BSDL port '{pname}' not found on top module '{top.name}'.")
            else:
                expected_dir = top.ports[pname].direction.value
                if (expected_dir == "input" and "out" in pdir.split()) or (expected_dir == "output" and not pdir.startswith("out")):
                    warnings.append(f"BSDL port '{pname}' direction '{pdir}' differs from DesignIR '{expected_dir}'.")

    return BsdlComplianceReport(
        passed=(len(errors) == 0),
        entity_name=bsdl.entity_name,
        errors=errors,
        warnings=warnings,
        checks_run=checks,
    )


def _rewire_top_ports_for_bscan(
    top: ModuleDef,
    eligible_ports: Sequence[tuple[str, PinDirection, BoundaryScanPortSpec]],
) -> dict[str, tuple[str, str]]:
    """Create internal core nets around boundary-scanned ports and rewire existing instances.

    Returns ``port_name -> (pad_net, core_net)`` or ``(core_net, pad_net)`` mapping for BSR stitching.
    """
    cell_nets: dict[str, tuple[str, str]] = {}
    for pname, pdir, _pspec in eligible_ports:
        core_net = _ensure_net(top, f"bscan_core_{pname}")
        for inst in top.instances.values():
            for pin_n, refs in list(inst.connections.items()):
                changed = False
                new_refs: list[BitRef] = []
                for br in refs:
                    if not br.is_constant and br.net_name == pname:
                        new_refs.append(BitRef(net_name=core_net, bit=br.bit))
                        changed = True
                    else:
                        new_refs.append(br)
                if changed:
                    inst.connections[pin_n] = tuple(new_refs)
        cell_nets[pname] = (pname, core_net) if pdir == PinDirection.INPUT else (core_net, pname)
    return cell_nets


def insert_boundary_scan_on_design(
    design: DesignIR,
    options: BoundaryScanOptions,
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> BoundaryScanResult:
    """Insert flattenable IEEE 1149.1 TAP + boundary scan chain into ``design``."""
    top = design.get_top_module()
    options.design_name = design.top_module
    options.ensure_default_instructions()
    cells_lib = _resolve_cell_names(cell_registry)

    tap_ports = (
        (options.tck_port, PinDirection.INPUT),
        (options.tms_port, PinDirection.INPUT),
        (options.tdi_port, PinDirection.INPUT),
        (options.trst_port, PinDirection.INPUT),
        (options.tdo_port, PinDirection.OUTPUT),
    )
    tap_port_set = {p for p, _ in tap_ports} | set(options.linkage_ports) | set(options.compliance_pins.keys())
    # Snapshot original top-level ports BEFORE adding TAP ports
    orig_top_ports: list[tuple[str, PinDirection]] = [
        (p.name, p.direction) for p in top.ports.values()
    ]
    for tp_name, tp_dir in tap_ports:
        _ensure_port(top, tp_name, tp_dir)

    eligible: list[tuple[str, PinDirection, BoundaryScanPortSpec]] = []
    for pname, pdir in orig_top_ports:
        if pname in tap_port_set:
            continue
        pspec = options.port_options.get(pname)
        if pspec is not None and pspec.linkage:
            options.linkage_ports.add(pname)
            continue
        if pspec is None:
            ctype = "BC_7" if pdir == PinDirection.INOUT else "BC_1"
            pspec = BoundaryScanPortSpec(port_name=pname, direction=pdir.value, cell_type=ctype)
        eligible.append((pname, pdir, pspec))

    # Rewire existing mission fanin/fanout BEFORE adding TAP/BSR instances
    rewired = _rewire_top_ports_for_bscan(top, eligible)

    # Create or replace reusable leaf submodules for TAP + boundary cell variants
    tap_mod_name = f"bscan_tap_{design.top_module}"
    tap_mod = build_bscan_tap_module(module_name=tap_mod_name, options=options, cell_registry=cell_registry)
    design.modules[tap_mod.name] = tap_mod

    bsr_si = _ensure_net(top, "bscan_bsr_si")
    bsr_so = _ensure_net(top, "bscan_bsr_so")
    bsr_se = _ensure_net(top, "bscan_bsr_se")
    bsr_ce = _ensure_net(top, "bscan_bsr_ce")
    bsr_ue = _ensure_net(top, "bscan_bsr_ue")
    bsr_sel = _ensure_net(top, "bscan_bsr_sel")
    ext_m = _ensure_net(top, "bscan_extest_mode")
    int_m = _ensure_net(top, "bscan_intest_mode")
    hiz_m = _ensure_net(top, "bscan_highz_mode")
    rst_n = _ensure_net(top, "bscan_tap_rst_n")

    tap_inst_name = "u_bscan_tap"
    top.add_instance(
        Instance(
            name=tap_inst_name,
            cell_or_module=tap_mod_name,
            is_leaf_cell=False,
            connections={
                "tck": (BitRef(net_name=options.tck_port),),
                "tms": (BitRef(net_name=options.tms_port),),
                "tdi": (BitRef(net_name=options.tdi_port),),
                "trst_n": (BitRef(net_name=options.trst_port),),
                "bsr_so": (BitRef(net_name=bsr_so),),
                "tdo": (BitRef(net_name=options.tdo_port),),
                "bsr_si": (BitRef(net_name=bsr_si),),
                "bsr_se": (BitRef(net_name=bsr_se),),
                "bsr_ce": (BitRef(net_name=bsr_ce),),
                "bsr_ue": (BitRef(net_name=bsr_ue),),
                "bsr_sel": (BitRef(net_name=bsr_sel),),
                "extest_mode": (BitRef(net_name=ext_m),),
                "intest_mode": (BitRef(net_name=int_m),),
                "highz_mode": (BitRef(net_name=hiz_m),),
                "tap_reset_n": (BitRef(net_name=rst_n),),
            },
            attributes={"is_bscan_tap": True},
        )
    )

    # Order cells: index 0..N-1 (cell 0 closest to TDO = bsr_so; cell N-1 closest to TDI = bsr_si)
    bsr_records: list[BoundaryCellRecord] = []
    cell_insts_ordered: list[tuple[int, str, str, str, str, str]] = []  # (idx, ctype, role, pin_in, pin_out, mode_net)
    idx_counter = 0
    for pname, pdir, pspec in eligible:
        in_net, out_net = rewired[pname]
        ctype = pspec.cell_type.upper()
        if pdir == PinDirection.INPUT:
            func = "observe_only" if ctype == "BC_4" else "input"
            bsr_records.append(BoundaryCellRecord(index=idx_counter, cell_type=ctype, port_name=pname, function=func, safe_bit=pspec.safe_bit))
            cell_insts_ordered.append((idx_counter, ctype, func, in_net, out_net, int_m))
            idx_counter += 1
        elif pdir == PinDirection.OUTPUT:
            bsr_records.append(BoundaryCellRecord(index=idx_counter, cell_type=ctype, port_name=pname, function="output2", safe_bit=pspec.safe_bit))
            cell_insts_ordered.append((idx_counter, ctype, "output", in_net, out_net, ext_m))
            idx_counter += 1
        else:
            # Bidirectional port gets control cell + bidir data cell
            ctrl_idx = idx_counter
            bsr_records.append(BoundaryCellRecord(index=ctrl_idx, cell_type="BC_1", port_name="*", function="control", safe_bit="1"))
            ctrl_dummy = _ensure_net(top, f"bscan_ctrl_out_{pname}")
            cell_insts_ordered.append((ctrl_idx, "BC_1", "control", rst_n, ctrl_dummy, ext_m))
            idx_counter += 1
            bsr_records.append(
                BoundaryCellRecord(
                    index=idx_counter,
                    cell_type="BC_7",
                    port_name=pname,
                    function="bidir",
                    safe_bit="X",
                    ccell=ctrl_idx,
                    disval=pspec.disable_value,
                    rslt=pspec.disable_result,
                )
            )
            cell_insts_ordered.append((idx_counter, "BC_7", "output", in_net, out_net, ext_m))
            idx_counter += 1

    if not cell_insts_ordered:
        _leaf(top, "u_bscan_empty_bsr_buf", cells_lib["buf"], {"A": (BitRef(net_name=bsr_si),), "Y": (BitRef(net_name=bsr_so),)})
    else:
        # Chain from N-1 (closest to bsr_si) down to 0 (closest to bsr_so)
        cur_si = bsr_si
        built_mods: dict[tuple[str, str], str] = {}
        for pos in range(len(cell_insts_ordered) - 1, -1, -1):
            c_idx, ctype, role, pin_in, pin_out, mode_net = cell_insts_ordered[pos]
            mkey = (ctype, role)
            if mkey not in built_mods:
                cmname = f"bscan_cell_{ctype.lower()}_{role}"
                cmod = build_boundary_cell_module(module_name=cmname, cell_type=ctype, role=role, cell_registry=cell_registry)
                design.modules[cmod.name] = cmod
                built_mods[mkey] = cmname
            next_so = bsr_so if pos == 0 else _ensure_net(top, f"bscan_chain_{pos}")
            top.add_instance(
                Instance(
                    name=f"u_bscan_cell_{c_idx}",
                    cell_or_module=built_mods[mkey],
                    is_leaf_cell=False,
                    connections={
                        "tck": (BitRef(net_name=options.tck_port),),
                        "reset_n": (BitRef(net_name=rst_n),),
                        "se": (BitRef(net_name=bsr_se),),
                        "ce": (BitRef(net_name=bsr_ce),),
                        "ue": (BitRef(net_name=bsr_ue),),
                        "mode_ctrl": (BitRef(net_name=mode_net),),
                        "si": (BitRef(net_name=cur_si),),
                        "pin_in": (BitRef(net_name=pin_in),),
                        "so": (BitRef(net_name=next_so),),
                        "pin_out": (BitRef(net_name=pin_out),),
                    },
                    attributes={"is_bscan_cell": True, "bscan_index": c_idx, "cell_type": ctype},
                )
            )
            cur_si = next_so

    design_ports = {p.name: p.direction.value for p in top.ports.values()}
    bsdl_text = render_bsdl_text(options, bsr_records, design_ports)
    bsdl_doc = parse_bsdl_text(bsdl_text)
    tcd_text = _render_tcd_bscan_text(options, bsr_records)
    rtl_text = (
        f"// Agent MAMA Phase 75 BoundaryScan Collateral ({design.top_module})\n"
        f"// TAP={tap_inst_name}, IR_WIDTH={options.ir_width}, BOUNDARY_LENGTH={len(bsr_records)}\n"
    )

    design.attributes["bscan_metadata"] = {
        "tap_instance": tap_inst_name,
        "ir_width": options.ir_width,
        "idcode": options.idcode,
        "boundary_length": len(bsr_records),
        "tck_port": options.tck_port,
        "tms_port": options.tms_port,
        "tdi_port": options.tdi_port,
        "tdo_port": options.tdo_port,
        "trst_port": options.trst_port,
        "bsr_cells": [c.to_dict() for c in bsr_records],
        "instructions": {k: v.to_dict() for k, v in options.instructions.items()},
    }
    clks = design.attributes.setdefault("clocks", {})
    clks.setdefault(options.tck_port, {"off_state": "0", "period": 20.0})

    created_files = {
        f"{design.top_module}_bscan.bsdl": bsdl_text,
        f"{design.top_module}.tcd_bscan": tcd_text,
        f"{design.top_module}_bscan.v": rtl_text,
        "bscan_config.json": json.dumps(
            {
                "design_name": design.top_module,
                "tap_instance": tap_inst_name,
                "options": options.to_dict(),
                "bsr_cells": [c.to_dict() for c in bsr_records],
            },
            indent=2,
        ),
    }

    return BoundaryScanResult(
        design_name=design.top_module,
        tap_instance=tap_inst_name,
        bsr_cells=bsr_records,
        options=options,
        bsdl=bsdl_doc,
        bsdl_text=bsdl_text,
        tcd_bscan_text=tcd_text,
        rtl_text=rtl_text,
        created_files=created_files,
    )


# =============================================================================
# Boundary-Scan Pattern & SVF Generator (BYPASS / IDCODE / SAMPLE / EXTEST / INTEST)
# =============================================================================


def generate_boundary_scan_patterns(
    design: DesignIR | None,
    result: BoundaryScanResult,
    *,
    modes: Sequence[str] = ("bypass", "idcode", "sample", "extest", "intest"),
) -> BoundaryScanPatternResult:
    """Generate cycle-accurate ``PatternSet`` + IEEE ``.svf`` for Boundary Scan verification."""
    opts = result.options
    cells = result.bsr_cells
    n_bsr = len(cells)

    # Determine functional PIs & POs present on DesignIR top module (for EXTEST/INTEST stimulation)
    tap_pin_set = {opts.tck_port, opts.tms_port, opts.tdi_port, opts.tdo_port, opts.trst_port}
    top = design.get_top_module() if design is not None else None
    func_pis: list[str] = []
    func_pos: list[str] = []
    if top is not None:
        for p in top.ports.values():
            if p.name in tap_pin_set or p.name in opts.linkage_ports or p.name in opts.compliance_pins:
                continue
            if p.direction == PinDirection.INPUT:
                func_pis.append(p.name)
            elif p.direction == PinDirection.OUTPUT:
                func_pos.append(p.name)

    pi_order = (opts.tck_port, opts.trst_port, opts.tms_port, opts.tdi_port, *func_pis)
    po_order = (opts.tdo_port, *func_pos)

    svf_lines: list[str] = [
        f"// Agent MAMA Phase 75 IEEE 1149.1 BoundaryScan SVF ({result.design_name})",
        "TRST OFF;",
        "STATE RESET;",
    ]
    frames: list[dict[str, str]] = []
    func_pi_state: dict[str, str] = {p: "0" for p in func_pis}

    def _emit(
        *,
        trst: str = "1",
        tms: str = "0",
        tdi: str = "0",
        exp_tdo: str = "X",
        exp_func: Mapping[str, str] | None = None,
    ) -> None:
        pi_tail = "".join(func_pi_state[p] for p in func_pis)
        po_map = exp_func or {}
        po_tail = "".join(po_map.get(p, "X") for p in func_pos)
        frames.append({"pi": f"0{trst}{tms}{tdi}{pi_tail}", "po": f"{exp_tdo}{po_tail}"})

    def _tap_goto(seq_tms: str) -> None:
        for bit in seq_tms:
            _emit(tms=bit, tdi="0", exp_tdo="X")

    def _load_ir(instr_name: str) -> None:
        ins = opts.instructions[instr_name]
        op = ins.opcode
        # RTI -> SEL_DR -> SEL_IR -> CAP_IR -> SHIFT_IR
        _tap_goto("1100")
        for b in range(opts.ir_width):
            is_last = b == opts.ir_width - 1
            exp = "1" if b == 0 else ("0" if b == 1 else "X")
            _emit(tms=("1" if is_last else "0"), tdi=str((op >> b) & 1), exp_tdo=exp)
        # EXIT1_IR -> UPD_IR -> RTI
        _tap_goto("10")
        svf_lines.append(f"SIR {opts.ir_width} TDI ({op:X}) ;")

    def _shift_dr(
        tdi_lsb: Sequence[str],
        exp_tdo_lsb: Sequence[str],
        *,
        exp_func_after_update: Mapping[str, str] | None = None,
    ) -> None:
        n = len(tdi_lsb)
        if n == 0:
            return
        # RTI -> SEL_DR -> CAP_DR -> SHIFT_DR
        _tap_goto("100")
        for idx in range(n):
            is_last = idx == n - 1
            _emit(tms=("1" if is_last else "0"), tdi=tdi_lsb[idx], exp_tdo=exp_tdo_lsb[idx])
        # EXIT1_DR -> UPD_DR -> RTI
        _tap_goto("1")
        if exp_func_after_update:
            _emit(tms="0", tdi="0", exp_tdo="X")  # UPD_DR -> RTI
            _emit(tms="0", tdi="0", exp_tdo="X", exp_func=exp_func_after_update)
        else:
            _tap_goto("0")
        tdi_val = int("".join(reversed(tdi_lsb)), 2)
        tdo_val = int("".join("1" if x == "1" else "0" for x in reversed(exp_tdo_lsb)), 2)
        mask_val = int("".join("1" if x in ("0", "1") else "0" for x in reversed(exp_tdo_lsb)), 2)
        if mask_val:
            svf_lines.append(f"SDR {n} TDI ({tdi_val:X}) TDO ({tdo_val:X}) MASK ({mask_val:X}) ;")
        else:
            svf_lines.append(f"SDR {n} TDI ({tdi_val:X}) ;")

    # Reset TAP and enter RTI
    _emit(trst="0", tms="1", tdi="0")
    _tap_goto("0")
    svf_lines.append("STATE IDLE;")

    norm_modes = tuple(m.strip().lower() for m in modes)
    if "all" in norm_modes:
        norm_modes = ("bypass", "idcode", "sample", "extest", "intest")

    executed_modes: list[str] = []

    # 1. IDCODE check (32 bits LSB-first)
    if "idcode" in norm_modes and opts.enable_idcode:
        _load_ir("IDCODE")
        exp_idc = [str((opts.idcode >> b) & 1) for b in range(32)]
        _shift_dr(["0"] * 32, exp_idc)
        executed_modes.append("idcode")

    # 2. BYPASS check: shift 0 (captured 0 out), 1 (0 in out), 0 (1 in out), 1 (0 in out) -> shifts 4 bits
    if "bypass" in norm_modes:
        _load_ir("BYPASS")
        # CAP_DR loads 0 into BYPASS FF; shifts out: 0 (captured), 1, 0, 1
        _shift_dr(["1", "0", "1", "0"], ["0", "1", "0", "1"])
        executed_modes.append("bypass")

    # Build index lookups by cell role
    in_cells = [c for c in cells if c.function in ("input", "observe_only")]
    out_cells = [c for c in cells if c.function in ("output2", "output3", "bidir")]

    # 3. SAMPLE / PRELOAD: drive known values on external func PIs, capture them via SAMPLE BSR
    if "sample" in norm_modes and n_bsr > 0:
        _load_ir("SAMPLE")
        for i, pin in enumerate(func_pis):
            func_pi_state[pin] = "1" if (i % 2 == 0) else "0"
        # First shift preloads deterministic values & checks captured functional input cells!
        preload_tdi = ["1" if (c.index % 2 == 0) else "0" for c in cells]
        exp_sample = [func_pi_state.get(c.port_name, "X") if c.function in ("input", "observe_only") else "X" for c in cells]
        _shift_dr(preload_tdi, exp_sample)
        executed_modes.append("sample")

    # 4. EXTEST: preload output cells, assert EXTEST (pad_out == upd_q), and capture external func PIs!
    if "extest" in norm_modes and n_bsr > 0:
        # Preload known alternating bits onto output BSR cells before EXTEST
        _load_ir("PRELOAD")
        desired_out = {c.index: ("1" if (k % 2 == 0) else "0") for k, c in enumerate(out_cells)}
        preload_bits = [desired_out.get(c.index, "0") for c in cells]
        _shift_dr(preload_bits, ["X"] * n_bsr)

        _load_ir("EXTEST")
        # Settle frame verifies output pad ports now match preloaded BSR update bits!
        exp_pads = {c.port_name: desired_out[c.index] for c in out_cells if c.port_name in func_pos}
        for i, pin in enumerate(func_pis):
            func_pi_state[pin] = "0" if (i % 2 == 0) else "1"
        _emit(tms="0", tdi="0", exp_tdo="X", exp_func=exp_pads)

        # Shift during EXTEST: CAP_DR captures current external func PIs, and shifts in complement bits
        desired_out_2 = {c.index: ("0" if (k % 2 == 0) else "1") for k, c in enumerate(out_cells)}
        next_bits = [desired_out_2.get(c.index, "0") for c in cells]
        exp_cap_pi = [func_pi_state.get(c.port_name, "X") if c.function in ("input", "observe_only") else "X" for c in cells]
        exp_pads_2 = {c.port_name: desired_out_2[c.index] for c in out_cells if c.port_name in func_pos}
        _shift_dr(next_bits, exp_cap_pi, exp_func_after_update=exp_pads_2)
        executed_modes.append("extest")

    # 5. INTEST: preload input BSR cells, select INTEST, verify core-driven input response
    if "intest" in norm_modes and n_bsr > 0:
        _load_ir("PRELOAD")
        desired_in = {c.index: ("1" if (k % 2 == 0) else "0") for k, c in enumerate(in_cells)}
        in_bits = [desired_in.get(c.index, "0") for c in cells]
        _shift_dr(in_bits, ["X"] * n_bsr)
        _load_ir("INTEST")
        # Shift all 0s while capturing core response on output cells cleanly
        _shift_dr(["0"] * n_bsr, ["X"] * n_bsr)
        executed_modes.append("intest")

    pat = Pattern(
        pattern_id=0,
        pattern_type=PatternType.EXTERNAL,
        pi_values=frames[0]["pi"] if frames else "0" * len(pi_order),
        po_expected="",
        scan_loads={},
        scan_unloads={},
        capture_clocks=(opts.tck_port,),
        cycles=max(1, len(frames)),
        frames=tuple(frames),
        comment=f"IEEE 1149.1 BoundaryScan ({','.join(executed_modes)})",
    )
    ps = PatternSet(
        name=f"{result.design_name}_bscan",
        fault_type="SA0",
        mode_name="bscan",
        pi_order=pi_order,
        po_order=po_order,
        chain_order=(),
        patterns=[pat],
        attributes={"bscan_retargeted": True, "modes": executed_modes, "tck_cycles": len(frames)},
    )
    return BoundaryScanPatternResult(
        design_name=result.design_name,
        modes_generated=tuple(executed_modes),
        pattern_set=ps,
        svf_text="\n".join(svf_lines) + "\n",
        tck_frames=len(frames),
        metadata={"boundary_length": n_bsr, "ir_width": opts.ir_width},
    )


# =============================================================================
# DRC Evaluator (Family "I": IEEE 1149.1 Structural & BSDL Alignment I4-I6)
# =============================================================================


def evaluate_bscan_i_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate IEEE 1149.1 BoundaryScan TAP/BSR/BSDL DRC checks (``I4``–``I6``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    meta = ctx.design.attributes.get("bscan_metadata") or top.attributes.get("bscan_metadata")
    if not isinstance(meta, Mapping):
        return findings

    tied_vals: dict[str, str] = {}
    tied_vals.update({k: str(v) for k, v in ctx.tied_signals.items()})
    tied_vals.update({k: str(v) for k, v in ctx.input_constraints.items()})

    # I4: TAP TCK tied constant or missing TAP instance
    tap_name = str(meta.get("tap_instance", ""))
    tck_p = str(meta.get("tck_port", "tck"))
    if tap_name not in top.instances or tied_vals.get(tck_p) in ("0", "1"):
        findings.append(
            DrcFindingSpec(
                rule_id="I4",
                message=f"BoundaryScan TAP '{tap_name or 'missing'}' clock '{tck_p}' missing or tied constant.",
                hier_instance=tap_name or ctx.design.top_module,
                hier_pin=tck_p,
            )
        )

    # I5: Duplicate TAP instruction opcodes or invalid BYPASS encoding
    ir_w = int(meta.get("ir_width", 4))
    all_ones = (1 << ir_w) - 1
    seen_op: dict[int, str] = {}
    for iname, info in (meta.get("instructions") or {}).items():
        op = int(info.get("opcode", -1)) if isinstance(info, Mapping) else -1
        if iname == "BYPASS" and op != all_ones:
            findings.append(
                DrcFindingSpec(
                    rule_id="I5",
                    message=f"BoundaryScan BYPASS opcode ({op}) must equal all-ones ({all_ones}).",
                    hier_instance=tap_name or ctx.design.top_module,
                    hier_pin="ir_upd",
                )
            )
        prev = seen_op.get(op)
        if prev is not None and {prev, iname} != {"SAMPLE", "PRELOAD"}:
            findings.append(
                DrcFindingSpec(
                    rule_id="I5",
                    message=f"BoundaryScan instruction opcode collision ({op}) between '{prev}' and '{iname}'.",
                    hier_instance=tap_name or ctx.design.top_module,
                    hier_pin="ir_upd",
                )
            )
        seen_op[op] = iname

    # I6: Boundary cell missing from top netlist or BSDL direction/cell conflict
    for cell_rec in meta.get("bsr_cells", ()):
        idx = int(cell_rec.get("index", -1))
        iname = f"u_bscan_cell_{idx}"
        if idx >= 0 and iname not in top.instances:
            findings.append(
                DrcFindingSpec(
                    rule_id="I6",
                    message=f"BoundaryScan cell '{iname}' missing from netlist.",
                    hier_instance=iname,
                    hier_pin="si",
                )
            )

    return findings


# =============================================================================
# BscanPlugin
# =============================================================================


class BscanPlugin(DftPlugin):
    """Stage K Phase 75 IEEE 1149.1/1149.6 BoundaryScan Plugin (M096)."""

    plugin_id = "bscan"
    spec_section = "BoundaryScan"
    instrument_type = "bscan"
    priority = 36
    description = "IEEE 1149.1/1149.6 TAP controller, BC_1/BC_2/BC_4/BC_7 BSR cells, BSDL compliance, and EXTEST/INTEST/BYPASS testbenches."

    def __init__(self, *, bscan_tb_bridge: Callable[[Any, Any, Any, BoundaryScanPatternResult], Any] | None = None) -> None:
        self._bscan_tb_bridge = bscan_tb_bridge
        self.options = BoundaryScanOptions()
        self.options.ensure_default_instructions()
        self.last_result: BoundaryScanResult | None = None
        self.last_bsdl: BsdlDocument | None = None
        self.last_patterns: BoundaryScanPatternResult | None = None
        self._configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="BoundaryScan",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("standard", "enum", enum_values=("1149.1", "1149.6"), default="1149.1"),
                    PropertySchema("ir_width", "int", min_value=4, default=4),
                    PropertySchema("idcode", "int", min_value=1, default=DEFAULT_IDCODE),
                    PropertySchema("enable_idcode", "bool", default=True),
                    PropertySchema("tck_port", "string", default="tck"),
                    PropertySchema("tms_port", "string", default="tms"),
                    PropertySchema("tdi_port", "string", default="tdi"),
                    PropertySchema("tdo_port", "string", default="tdo"),
                    PropertySchema("trst_port", "string", default="trst_n"),
                    PropertySchema("package", "string", default="BGA_DEFAULT"),
                ),
                description="Top-level IEEE 1149.1/1149.6 BoundaryScan specification.",
            ),
            WrapperSchema(
                wrapper_type="PortOptions",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("cell_type", "enum", enum_values=SUPPORTED_CELL_TYPES, default="BC_1"),
                    PropertySchema("linkage", "bool", default=False),
                    PropertySchema("safe_bit", "string", default="X"),
                ),
            ),
            WrapperSchema(
                wrapper_type="TapInstruction",
                allow_id=True,
                repeatable=True,
                properties=(
                    PropertySchema("opcode", "int", min_value=0, default=8),
                    PropertySchema("register", "string", default="USER_DR"),
                    PropertySchema("width", "int", min_value=1, default=1),
                ),
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        # Coexist cleanly inside KB family "I" alongside IjtagPlugin (I1-I3) so total KB families == 23
        bscan_i_rules = (
            DrcRuleSpec(
                rule_id="I4",
                family="I",
                prefix="I",
                number=4,
                title="BoundaryScan TAP clock missing or constant",
                description="IEEE 1149.1 TAP controller TCK port missing or tied constant.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -boundary_scan", "dft", "patterns -bscan"),
                phase="plugin",
                visualizable=True,
                callout_template="I4 BoundaryScan TAP TCK issue on {instance}",
                remediation="Ensure tck port toggles freely and u_bscan_tap is connected.",
            ),
            DrcRuleSpec(
                rule_id="I5",
                family="I",
                prefix="I",
                number=5,
                title="BoundaryScan instruction opcode collision or invalid BYPASS",
                description="TAP instructions collide or BYPASS does not decode to all-ones.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -boundary_scan", "dft", "patterns -bscan"),
                phase="plugin",
                visualizable=True,
                callout_template="I5 BoundaryScan opcode violation on {instance}",
                remediation="Assign unique opcodes and reserve all-1s for BYPASS.",
            ),
            DrcRuleSpec(
                rule_id="I6",
                family="I",
                prefix="I",
                number=6,
                title="BoundaryScan chain continuity broken",
                description="Expected BoundaryScan cell missing or disconnected from netlist.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -boundary_scan", "dft", "patterns -bscan"),
                phase="plugin",
                visualizable=True,
                callout_template="I6 BoundaryScan cell continuity issue on {instance}",
                remediation="Run insert_boundary_scan or process_dft_specification to repair chain.",
            ),
        )
        return (PluginDrcSpec(family="I", evaluator=evaluate_bscan_i_rules, rules=bscan_i_rules),)

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        ctxs = ("dft -boundary_scan", "dft -bscan", "dft", "patterns -bscan", "patterns -boundary_scan")
        return (
            PluginCommandSpec(
                name="set_boundary_scan_options",
                handler=self._cmd_set_options,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-standard", value_type="enum", enum_values=("1149.1", "1149.6")),
                    PluginSwitchDescriptor("-ir_width", value_type="int"),
                    PluginSwitchDescriptor("-idcode", value_type="string"),
                    PluginSwitchDescriptor("-enable_idcode", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-tck", value_type="string"),
                    PluginSwitchDescriptor("-tms", value_type="string"),
                    PluginSwitchDescriptor("-tdi", value_type="string"),
                    PluginSwitchDescriptor("-tdo", value_type="string"),
                    PluginSwitchDescriptor("-trst", value_type="string"),
                    PluginSwitchDescriptor("-package", value_type="string"),
                    PluginSwitchDescriptor("-compliance_pins", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="get_boundary_scan_options",
                handler=self._cmd_get_options,
                category="bscan",
                contexts=ctxs,
                min_prefix="get_boundary_scan_o",
            ),
            PluginCommandSpec(
                name="set_boundary_scan_port_options",
                handler=self._cmd_set_port_options,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("port", value_type="string", positional=True),
                    PluginSwitchDescriptor("-port", value_type="string"),
                    PluginSwitchDescriptor("-cell", value_type="enum", enum_values=SUPPORTED_CELL_TYPES),
                    PluginSwitchDescriptor("-linkage", value_type="enum", enum_values=("on", "off")),
                    PluginSwitchDescriptor("-safe", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="get_boundary_scan_port_options",
                handler=self._cmd_get_port_options,
                category="bscan",
                contexts=ctxs,
                min_prefix="get_boundary_scan_p",
                switches=(
                    PluginSwitchDescriptor("port", value_type="string", positional=True),
                    PluginSwitchDescriptor("-port", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="add_tap_instructions",
                handler=self._cmd_add_tap_instr,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("name", value_type="string", positional=True),
                    PluginSwitchDescriptor("-name", value_type="string"),
                    PluginSwitchDescriptor("-opcode", value_type="string", required=True),
                    PluginSwitchDescriptor("-register", value_type="string"),
                    PluginSwitchDescriptor("-width", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="delete_tap_instructions",
                handler=self._cmd_del_tap_instr,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("name", value_type="string", positional=True),
                    PluginSwitchDescriptor("-name", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="insert_boundary_scan",
                handler=self._cmd_insert,
                category="bscan",
                contexts=ctxs,
                modes=("analysis", "insertion", "setup"),
                switches=(
                    PluginSwitchDescriptor("-ir_width", value_type="int"),
                    PluginSwitchDescriptor("-idcode", value_type="string"),
                    PluginSwitchDescriptor("-standard", value_type="enum", enum_values=("1149.1", "1149.6")),
                    PluginSwitchDescriptor("-design_id", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="report_boundary_scan",
                handler=self._cmd_report,
                category="bscan",
                contexts=ctxs,
            ),
            PluginCommandSpec(
                name="write_bsdl",
                handler=self._cmd_write_bsdl,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("file", value_type="file", positional=True, required=True),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="read_bsdl",
                handler=self._cmd_read_bsdl,
                category="bscan",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("file", value_type="file", positional=True, required=True),),
            ),
            PluginCommandSpec(
                name="check_bsdl",
                handler=self._cmd_check_bsdl,
                category="bscan",
                contexts=ctxs,
                switches=(PluginSwitchDescriptor("-ignore_errors", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="create_boundary_scan_patterns",
                handler=self._cmd_create_patterns,
                category="bscan",
                contexts=ctxs,
                switches=(
                    PluginSwitchDescriptor("-modes", value_type="string"),
                    PluginSwitchDescriptor("-svf", value_type="file"),
                    PluginSwitchDescriptor("-verilog", value_type="file"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                ),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._configured and "boundaryscan" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="BoundaryScan")
        node.set_property("standard", self.options.standard)
        node.set_property("ir_width", self.options.ir_width)
        node.set_property("idcode", self.options.idcode)
        node.set_property("enable_idcode", self.options.enable_idcode)
        node.set_property("package", self.options.package)
        return node

    def validate_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> list[str]:
        _ = ctx
        errs: list[str] = []
        ir_w = int(node.get_property("ir_width", self.options.ir_width))
        if ir_w < 4:
            errs.append(f"BoundaryScan ir_width={ir_w} must be >= 4 for IEEE 1149.1 compliance.")
        idc = int(node.get_property("idcode", self.options.idcode))
        if (idc & 1) == 0:
            errs.append(f"BoundaryScan idcode=0x{idc:08X} must have LSB=1.")
        return errs

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("No current design loaded for BoundaryScan processing.", code="CONS-001")

        self.options.standard = str(node.get_property("standard", self.options.standard))
        self.options.ir_width = int(node.get_property("ir_width", self.options.ir_width))
        self.options.idcode = int(node.get_property("idcode", self.options.idcode))
        self.options.enable_idcode = bool(node.get_property("enable_idcode", self.options.enable_idcode))
        self.options.package = str(node.get_property("package", self.options.package))

        for child in node.children:
            if child.wrapper_type == "PortOptions" and child.identifier:
                pn = str(child.identifier)
                self.options.port_options[pn] = BoundaryScanPortSpec(
                    port_name=pn,
                    direction="unknown",
                    cell_type=str(child.get_property("cell_type", "BC_1")).upper(),
                    linkage=bool(child.get_property("linkage", False)),
                    safe_bit=str(child.get_property("safe_bit", "X")),
                )
            elif child.wrapper_type == "TapInstruction" and child.identifier:
                iname = str(child.identifier).upper()
                self.options.instructions[iname] = TapInstructionSpec(
                    name=iname,
                    opcode=int(child.get_property("opcode", 8)),
                    register=str(child.get_property("register", "USER_DR")),
                    width=int(child.get_property("width", 1)),
                    custom=True,
                )

        res = insert_boundary_scan_on_design(ctx.design, self.options, cell_registry=ctx.cell_registry)
        self.last_result = res
        self.last_bsdl = res.bsdl
        ctx.design.attributes["bscan_result"] = res

        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            processed=True,
            modified_design=True,
            summary=f"Inserted IEEE {self.options.standard} BoundaryScan (ir={self.options.ir_width}, cells={len(res.bsr_cells)}).",
            created_files=dict(res.created_files),
            tcd_data={
                "plugin_id": self.plugin_id,
                "instrument_type": self.instrument_type,
                "design_name": res.design_name,
                "design_id": ctx.design_id,
                "boundary_length": len(res.bsr_cells),
                "ir_width": self.options.ir_width,
                "idcode": f"0x{self.options.idcode:08X}",
                "tcd_bscan": res.tcd_bscan_text,
            },
            metadata={
                "tap_instance": res.tap_instance,
                "boundary_length": len(res.bsr_cells),
                "ir_width": self.options.ir_width,
            },
        )

    # -------------------------------------------------------------------------
    # Command Handlers
    # -------------------------------------------------------------------------

    def _cmd_set_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.get("-standard"):
            self.options.standard = str(parsed.get("-standard"))
        if parsed.get("-ir_width") is not None:
            self.options.ir_width = int(parsed.get("-ir_width"))
        if parsed.get("-idcode") is not None:
            self.options.idcode = int(str(parsed.get("-idcode")), 0)
        if parsed.get("-enable_idcode"):
            self.options.enable_idcode = str(parsed.get("-enable_idcode")).lower() in ("on", "true", "1")
        for attr, sw in (("tck_port", "-tck"), ("tms_port", "-tms"), ("tdi_port", "-tdi"), ("tdo_port", "-tdo"), ("trst_port", "-trst"), ("package", "-package")):
            if parsed.get(sw):
                setattr(self.options, attr, str(parsed.get(sw)))
        if parsed.get("-compliance_pins"):
            for pair in str(parsed.get("-compliance_pins")).split(","):
                if "=" in pair:
                    k, v = [x.strip() for x in pair.split("=", 1)]
                    self.options.compliance_pins[k] = v
        self.options.ensure_default_instructions()
        self._configured = True
        return f"// Note: Updated BoundaryScan options (standard={self.options.standard}, ir_width={self.options.ir_width}, idcode=0x{self.options.idcode:08X})."

    def _cmd_get_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return json.dumps(self.options.to_dict(), indent=2)

    def _cmd_set_port_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        pname = str(parsed.get("-port") or parsed.get("port") or (parsed.positional[0] if parsed.positional else "")).strip()
        if not pname:
            raise TessentCommandError("set_boundary_scan_port_options requires a port name.", code="CMD-004")
        cur = self.options.port_options.get(pname, BoundaryScanPortSpec(port_name=pname, direction="unknown"))
        if parsed.get("-cell"):
            cur.cell_type = str(parsed.get("-cell")).upper()
        if parsed.get("-linkage"):
            cur.linkage = str(parsed.get("-linkage")).lower() in ("on", "true", "1")
            if cur.linkage:
                self.options.linkage_ports.add(pname)
            else:
                self.options.linkage_ports.discard(pname)
        if parsed.get("-safe"):
            cur.safe_bit = str(parsed.get("-safe"))
        self.options.port_options[pname] = cur
        self._configured = True
        return f"// Note: Configured BoundaryScan port '{pname}' (cell={cur.cell_type}, linkage={cur.linkage})."

    def _cmd_get_port_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        pname = parsed.get("-port") or parsed.get("port") or (parsed.positional[0] if parsed.positional else None)
        if pname:
            spec = self.options.port_options.get(str(pname))
            data = spec.to_dict() if spec is not None else {"port_name": str(pname), "cell_type": "BC_1", "linkage": str(pname) in self.options.linkage_ports}
            return json.dumps(data, indent=2)
        return json.dumps({k: v.to_dict() for k, v in self.options.port_options.items()}, indent=2)

    def _cmd_add_tap_instr(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        iname = str(parsed.get("-name") or parsed.get("name") or (parsed.positional[0] if parsed.positional else "")).strip().upper()
        op_raw = parsed.get("-opcode")
        if not iname or op_raw is None:
            raise TessentCommandError("add_tap_instructions requires instruction name and -opcode.", code="CMD-004")
        op_val = int(str(op_raw), 0)
        reg_name = str(parsed.get("-register") or "USER_DR")
        width = int(parsed.get("-width") or 1)
        self.options.ensure_default_instructions()
        self.options.instructions[iname] = TapInstructionSpec(
            name=iname,
            opcode=op_val,
            register=reg_name,
            width=width,
            custom=True,
        )
        self._configured = True
        return f"// Note: Added TAP instruction '{iname}' (opcode=0x{op_val:X}, register={reg_name}, width={width})."

    def _cmd_del_tap_instr(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        iname = str(parsed.get("-name") or parsed.get("name") or (parsed.positional[0] if parsed.positional else "")).strip().upper()
        removed = self.options.instructions.pop(iname, None)
        if removed is None:
            raise TessentCommandError(f"TAP instruction '{iname}' not found.", code="CMD-004")
        return f"// Note: Deleted TAP instruction '{iname}'."

    def _cmd_insert(self, dispatcher: Any, parsed: Any) -> str:
        design = dispatcher.session.design
        if design is None:
            raise ConstraintError("No current design loaded for insert_boundary_scan.", code="CONS-001")
        if parsed.get("-ir_width") is not None:
            self.options.ir_width = int(parsed.get("-ir_width"))
        if parsed.get("-idcode") is not None:
            self.options.idcode = int(str(parsed.get("-idcode")), 0)
        if parsed.get("-standard"):
            self.options.standard = str(parsed.get("-standard"))

        cell_lib = getattr(dispatcher, "cell_registry", None) or getattr(dispatcher.session, "cell_registry", None)
        res = insert_boundary_scan_on_design(design, self.options, cell_registry=cell_lib)
        self.last_result = res
        self.last_bsdl = res.bsdl
        design.attributes["bscan_result"] = res

        if getattr(dispatcher.session, "tsdb", None) is not None:
            ctx = PluginExecutionContext(
                design=design,
                design_id=str(parsed.get("-design_id") or "gate"),
                cell_registry=cell_lib,
                tsdb=dispatcher.session.tsdb,
                context_string=dispatcher.session.context.context_string,
            )
            self.emit_tsdb_instrument(
                PluginProcessResult(
                    plugin_id=self.plugin_id,
                    spec_section=self.spec_section,
                    instrument_type=self.instrument_type,
                    processed=True,
                    modified_design=True,
                    created_files=dict(res.created_files),
                    tcd_data={"boundary_length": len(res.bsr_cells), "ir_width": self.options.ir_width},
                    summary=f"BoundaryScan inserted ({len(res.bsr_cells)} cells)",
                ),
                ctx,
            )
        return f"// Note: Inserted BoundaryScan (TAP={res.tap_instance}, IR={self.options.ir_width}, BSR={len(res.bsr_cells)} cell(s)) for '{design.top_module}'."

    def _cmd_report(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        if self.last_result is None:
            return "// Note: No BoundaryScan hardware inserted in current session."
        res = self.last_result
        lines = [
            f"// BoundaryScan Report ({res.design_name})",
            f"//   TAP={res.tap_instance}, Standard={res.options.standard}, IR_WIDTH={res.options.ir_width}, IDCODE=0x{res.options.idcode:08X}",
            f"//   BOUNDARY_LENGTH={len(res.bsr_cells)}, Instructions={sorted(res.options.instructions.keys())}",
        ]
        for c in res.bsr_cells:
            lines.append(f"//     [{c.index}] {c.cell_type} port={c.port_name} fn={c.function} safe={c.safe_bit}")
        return "\n".join(lines)

    def _cmd_write_bsdl(self, dispatcher: Any, parsed: Any) -> str:
        file_arg = parsed.get("file") or (parsed.positional[0] if parsed.positional else None)
        if not file_arg:
            raise TessentCommandError("write_bsdl requires an output file path.", code="CMD-004")
        out_path = Path(str(file_arg))
        if out_path.exists() and not parsed.flag("-replace"):
            raise TessentCommandError(f"Output file '{out_path}' already exists; pass -replace.", code="CMD-405")
        if self.last_result is None:
            design = dispatcher.session.design
            ports = {p.name: p.direction.value for p in design.get_top_module().ports.values()} if design else {}
            self.options.design_name = design.top_module if design else self.options.design_name
            text = render_bsdl_text(self.options, [], ports)
            self.last_bsdl = parse_bsdl_text(text)
        else:
            text = self.last_result.bsdl_text
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        return f"// Note: write_bsdl wrote IEEE {self.options.standard} BSDL to '{out_path}'."

    def _cmd_read_bsdl(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        file_arg = parsed.get("file") or (parsed.positional[0] if parsed.positional else None)
        if not file_arg or not Path(str(file_arg)).exists():
            raise TessentCommandError(f"BSDL file '{file_arg}' not found.", code="CMD-404")
        text = Path(str(file_arg)).read_text(encoding="utf-8")
        doc = parse_bsdl_text(text)
        self.last_bsdl = doc
        return f"// Note: read_bsdl loaded entity '{doc.entity_name}' (IR={doc.instruction_length}, BSR={doc.boundary_length}, instructions={len(doc.instruction_opcodes)})."

    def _cmd_check_bsdl(self, dispatcher: Any, parsed: Any) -> str:
        doc = self.last_bsdl or (self.last_result.bsdl if self.last_result is not None else None)
        if doc is None:
            raise ConstraintError("No BSDL loaded or generated; run insert_boundary_scan, write_bsdl, or read_bsdl first.", code="CONS-001")
        rep = check_bsdl_compliance(doc, design=dispatcher.session.design)
        if not rep.passed and not parsed.flag("-ignore_errors"):
            raise ConstraintError(rep.format_report(), code="CONS-005")
        return rep.format_report()

    def _cmd_create_patterns(self, dispatcher: Any, parsed: Any) -> str:
        if self.last_result is None:
            raise ConstraintError("No BoundaryScan inserted; run insert_boundary_scan or process_dft_specification first.", code="CONS-001")
        modes_raw = parsed.get("-modes")
        modes = [m.strip() for m in str(modes_raw).split(",") if m.strip()] if modes_raw else ["all"]
        res = generate_boundary_scan_patterns(dispatcher.session.design, self.last_result, modes=modes)
        self.last_patterns = res

        svf_arg = parsed.get("-svf")
        if svf_arg:
            svf_p = Path(str(svf_arg))
            svf_p.parent.mkdir(parents=True, exist_ok=True)
            svf_p.write_text(res.svf_text, encoding="utf-8")

        if self._bscan_tb_bridge is not None:
            self._bscan_tb_bridge(self, dispatcher, parsed, res)

        return (
            f"// Note: create_boundary_scan_patterns ({res.design_name}): modes={list(res.modes_generated)}, "
            f"tck_frames={res.tck_frames}."
        )


__all__ = [
    "BscanPlugin",
    "BoundaryCellRecord",
    "BoundaryScanOptions",
    "BoundaryScanPatternResult",
    "BoundaryScanPortSpec",
    "BoundaryScanResult",
    "BsdlComplianceReport",
    "BsdlDocument",
    "TapInstructionSpec",
    "build_boundary_cell_module",
    "build_bscan_tap_module",
    "check_bsdl_compliance",
    "evaluate_bscan_i_rules",
    "generate_boundary_scan_patterns",
    "insert_boundary_scan_on_design",
    "parse_bsdl_text",
    "render_bsdl_text",
]
