"""Tessent ``INSERTION>`` Netlist Editing & ECO Engine (Stage D, Phase 25).

Layer 3 module: implements hierarchical ``DesignIR`` mutations for
``create_module``, ``create_instance``, ``create_net``, ``create_pin``,
``create_port``, ``create_connections``, ``move_connections``,
``intercept_connection``, ``insert_buffer``, ``replace_instances``,
``uniquify_instances``, ``rename_*``, ``delete_*``, and connectivity validation
mapped to Milestone M031.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Sequence

from agent_mama.core.attributes import AttributeRegistry
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRange,
    BitRef,
    DesignAbstraction,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    PinDirection,
    Port,
)
from agent_mama.core.verilog_writer import (
    WriteDesignOptions,
    decompile_design,
    write_design as _write_design_core,
)
from agent_mama.errors import TessentCommandError
from agent_mama.shell.collections import CollectionManager, ObjectKind
from agent_mama.shell.session import TessentSession


_CONST_RE = re.compile(r"^\d+'[bB]([01xXzZ])$")
_BIT_REF_RE = re.compile(r"^(.+)\[(\d+)\]$")


def parse_bitref_token(token: str) -> BitRef:
    """Parse a scalar net name, indexed bit ``sig[3]``, or constant ``1'b0``."""
    s = token.strip()
    m_const = _CONST_RE.match(s)
    if m_const:
        return BitRef(const_val=m_const.group(1).upper())
    if s in ("0", "1"):
        return BitRef(const_val=s)
    m_bit = _BIT_REF_RE.match(s)
    if m_bit:
        return BitRef(net_name=m_bit.group(1).strip(), bit=int(m_bit.group(2)))
    return BitRef(net_name=s)


def _bit_range(msb: int | None, lsb: int | None) -> BitRange | None:
    if msb is None and lsb is None:
        return None
    m = 0 if msb is None else int(msb)
    l = 0 if lsb is None else int(lsb)
    return BitRange(msb=m, lsb=l)


@dataclass(slots=True)
class NetlistConnectivityReport:
    """Summary emitted by ``validate_netlist_connectivity``."""

    is_valid: bool
    missing_modules: list[str] = field(default_factory=list)
    dangling_ports: list[str] = field(default_factory=list)
    undriven_nets: list[str] = field(default_factory=list)
    unconnected_pins: list[str] = field(default_factory=list)

    def format_report(self) -> str:
        lines = [
            f"// Netlist Connectivity Status: {'PASS' if self.is_valid else 'FAIL'}",
            f"//   missing_modules  : {len(self.missing_modules)}",
            f"//   undriven_nets    : {len(self.undriven_nets)}",
            f"//   dangling_ports   : {len(self.dangling_ports)}",
            f"//   unconnected_pins : {len(self.unconnected_pins)}",
        ]
        for label, items in (
            ("Missing modules", self.missing_modules),
            ("Undriven nets", self.undriven_nets),
            ("Dangling ports", self.dangling_ports),
            ("Unconnected pins", self.unconnected_pins),
        ):
            if items:
                lines.append(f"//   {label}: {', '.join(items[:10])}")
        return "\n".join(lines)


class NetlistEditor:
    """Performs structural ``INSERTION>`` edits directly on ``DesignIR``."""

    def __init__(
        self,
        *,
        session: TessentSession,
        cell_registry: CellLibraryRegistry,
        collections: CollectionManager,
        attributes: AttributeRegistry,
    ) -> None:
        self.session = session
        self.cell_registry = cell_registry
        self.collections = collections
        self.attributes = attributes
        self._auto_seq = 0

    def _next_id(self) -> int:
        self._auto_seq += 1
        return self._auto_seq

    def _require_design(self) -> DesignIR:
        if self.session.design is None:
            self.session.design = DesignIR(
                top_module="top",
                modules={"top": ModuleDef(name="top", abstraction=DesignAbstraction.GATE)},
            )
        return self.session.design

    def _mark_dirty(
        self,
        module: ModuleDef | None = None,
        *,
        created: bool = False,
    ) -> None:
        self.session.unsaved_modules = True
        self.collections.clear()
        if module is not None:
            module.attributes["_modified"] = True
            if created:
                module.attributes["_created"] = True

    def _resolve_target_names(self, ref: Any) -> list[str]:
        if ref is None:
            return []
        if self.collections.registry.is_collection_handle(ref):
            return [o.full_name for o in self.collections.registry.resolve_objects(ref)]
        if isinstance(ref, (list, tuple)):
            out: list[str] = []
            for item in ref:
                out.extend(self._resolve_target_names(item))
            return out
        s = str(ref).strip()
        if not s:
            return []
        return [s]

    def _get_module(self, module_name: str | None = None) -> ModuleDef:
        design = self._require_design()
        mname = module_name or design.top_module
        if mname not in design.modules:
            raise TessentCommandError(f"Module '{mname}' not found in design.", code="CMD-016")
        return design.modules[mname]

    def _resolve_hier_parent_and_leaf(
        self,
        path: str,
        *,
        module_name: str | None = None,
    ) -> tuple[ModuleDef, str]:
        """Resolve ``path`` (e.g. ``u_sub/u_ff0``) into ``(owning_ModuleDef, leaf_name)``."""
        design = self._require_design()
        if module_name is not None:
            return self._get_module(module_name), path
        parts = [p for p in path.split("/") if p]
        if not parts:
            raise TessentCommandError("Empty hierarchical object path.", code="CMD-016")
        cur_mod = design.get_top_module()
        for seg in parts[:-1]:
            if seg not in cur_mod.instances:
                raise TessentCommandError(
                    f"Hierarchy segment '{seg}' not found while resolving '{path}'.",
                    code="CMD-016",
                )
            sub_name = cur_mod.instances[seg].cell_or_module
            if sub_name not in design.modules:
                raise TessentCommandError(
                    f"Sub-module '{sub_name}' for instance '{seg}' not present in DesignIR.",
                    code="CMD-016",
                )
            cur_mod = design.modules[sub_name]
        return cur_mod, parts[-1]

    def _resolve_pin_path(
        self, pin_path: str
    ) -> tuple[ModuleDef, Instance, str, str]:
        """Resolve ``[sub/]inst/pin`` -> ``(parent_mod, inst, pin_name, hier_inst_path)``."""
        if "/" not in pin_path:
            raise TessentCommandError(
                f"Pin path '{pin_path}' must use '<instance>/<pin>' format.",
                code="CMD-016",
            )
        inst_path, _, pin_name = pin_path.rpartition("/")
        parent_mod, inst_leaf = self._resolve_hier_parent_and_leaf(inst_path)
        if inst_leaf not in parent_mod.instances:
            raise TessentCommandError(
                f"Instance '{inst_path}' not found in module '{parent_mod.name}'.",
                code="CMD-016",
            )
        return parent_mod, parent_mod.instances[inst_leaf], pin_name, inst_path

    # ------------------------------------------------------------------
    # Module, Port, Net, Pin & Instance CRUD
    # ------------------------------------------------------------------

    def create_module(self, name: str, *, blackbox: bool = False, replace: bool = False) -> str:
        design = self.session.design
        if design is None:
            mod = ModuleDef(name=name, abstraction=DesignAbstraction.BLACKBOX if blackbox else DesignAbstraction.GATE, is_blackbox=blackbox)
            self.session.design = DesignIR(top_module=name, modules={name: mod})
            self._mark_dirty(mod, created=True)
            return name
        if name in design.modules and not replace:
            raise TessentCommandError(f"Module '{name}' already exists.", code="CMD-016")
        mod = ModuleDef(
            name=name,
            abstraction=DesignAbstraction.BLACKBOX if blackbox else DesignAbstraction.GATE,
            is_blackbox=blackbox,
        )
        design.modules[name] = mod
        self._mark_dirty(mod, created=True)
        return name

    def delete_module(self, name: str, *, force: bool = False) -> str:
        design = self._require_design()
        if name not in design.modules:
            raise TessentCommandError(f"Module '{name}' not found.", code="CMD-016")
        if name == design.top_module and not force:
            raise TessentCommandError(
                f"Cannot delete top module '{name}' without -force.",
                code="CMD-016",
            )
        del design.modules[name]
        self.attributes.remove_object_key("module", name)
        if design.top_module == name:
            design.top_module = next(iter(design.modules), "")
        self._mark_dirty()
        return name

    def create_port(
        self,
        names: Sequence[str] | str,
        *,
        direction: str = "input",
        msb: int | None = None,
        lsb: int | None = None,
        is_signed: bool = False,
        module_name: str | None = None,
    ) -> list[str]:
        pdir = PinDirection(direction.lower())
        br = _bit_range(msb, lsb)
        created: list[str] = []
        for raw_name in self._resolve_target_names(names):
            mod, leaf = self._resolve_hier_parent_and_leaf(raw_name, module_name=module_name)
            if leaf in mod.ports:
                raise TessentCommandError(
                    f"Port '{leaf}' already exists in module '{mod.name}'.",
                    code="CMD-016",
                )
            mod.add_port(Port(name=leaf, direction=pdir, bit_range=br, is_signed=is_signed))
            if leaf not in mod.nets:
                mod.add_net(Net(name=leaf, bit_range=br))
            created.append(leaf)
            self._mark_dirty(mod)
        return created

    def delete_port(self, ports: Any, *, module_name: str | None = None) -> list[str]:
        deleted: list[str] = []
        for raw in self._resolve_target_names(ports):
            mod, leaf = self._resolve_hier_parent_and_leaf(raw, module_name=module_name)
            if leaf not in mod.ports:
                raise TessentCommandError(
                    f"Port '{leaf}' not found in module '{mod.name}'.",
                    code="CMD-016",
                )
            del mod.ports[leaf]
            self.attributes.remove_object_key("port", raw)
            deleted.append(leaf)
        self._mark_dirty()
        return deleted

    def create_net(
        self,
        names: Any,
        *,
        msb: int | None = None,
        lsb: int | None = None,
        module_name: str | None = None,
    ) -> list[str]:
        br = _bit_range(msb, lsb)
        created: list[str] = []
        for raw in self._resolve_target_names(names):
            mod, leaf = self._resolve_hier_parent_and_leaf(raw, module_name=module_name)
            if leaf in mod.nets:
                raise TessentCommandError(
                    f"Net '{leaf}' already exists in module '{mod.name}'.",
                    code="CMD-016",
                )
            mod.add_net(Net(name=leaf, bit_range=br))
            created.append(leaf)
            self._mark_dirty(mod)
        return created

    def delete_net(self, nets: Any, *, module_name: str | None = None) -> list[str]:
        deleted: list[str] = []
        for raw in self._resolve_target_names(nets):
            mod, leaf = self._resolve_hier_parent_and_leaf(raw, module_name=module_name)
            if leaf not in mod.nets:
                raise TessentCommandError(
                    f"Net '{leaf}' not found in module '{mod.name}'.",
                    code="CMD-016",
                )
            del mod.nets[leaf]
            # Strip references to deleted net from instances inside mod
            for inst in mod.instances.values():
                for pin in list(inst.connections.keys()):
                    kept = tuple(r for r in inst.connections[pin] if r.is_constant or r.net_name != leaf)
                    inst.connections[pin] = kept
            self.attributes.remove_object_key("net", raw)
            deleted.append(leaf)
        self._mark_dirty()
        return deleted

    def create_pin(
        self,
        pin_paths: Any,
        *,
        direction: str = "input",
        msb: int | None = None,
        lsb: int | None = None,
    ) -> list[str]:
        design = self._require_design()
        pdir = PinDirection(direction.lower())
        br = _bit_range(msb, lsb)
        created: list[str] = []
        for raw in self._resolve_target_names(pin_paths):
            parent_mod, inst, pin_name, inst_path = self._resolve_pin_path(raw)
            if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                sub = design.modules[inst.cell_or_module]
                if pin_name not in sub.ports:
                    sub.add_port(Port(name=pin_name, direction=pdir, bit_range=br))
                    if pin_name not in sub.nets:
                        sub.add_net(Net(name=pin_name, bit_range=br))
            inst.connections.setdefault(pin_name, ())
            created.append(f"{inst_path}/{pin_name}")
        self._mark_dirty()
        return created

    def delete_pin(self, pin_paths: Any) -> list[str]:
        design = self._require_design()
        deleted: list[str] = []
        for raw in self._resolve_target_names(pin_paths):
            _, inst, pin_name, inst_path = self._resolve_pin_path(raw)
            inst.connections.pop(pin_name, None)
            if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                sub = design.modules[inst.cell_or_module]
                sub.ports.pop(pin_name, None)
            self.attributes.remove_object_key("pin", f"{inst_path}/{pin_name}")
            deleted.append(f"{inst_path}/{pin_name}")
        self._mark_dirty()
        return deleted

    def create_instance(
        self,
        inst_path: str,
        cell_or_module: str,
        *,
        module_name: str | None = None,
        parameters: dict[str, Any] | None = None,
        dont_touch: bool = False,
    ) -> str:
        design = self._require_design()
        mod, leaf = self._resolve_hier_parent_and_leaf(inst_path, module_name=module_name)
        if leaf in mod.instances:
            raise TessentCommandError(
                f"Instance '{leaf}' already exists in module '{mod.name}'.",
                code="CMD-016",
            )
        cell = self.cell_registry.get_cell(cell_or_module)
        sub_mod = design.modules.get(cell_or_module)
        if cell is None and sub_mod is None:
            raise TessentCommandError(
                f"Cell or module '{cell_or_module}' not found in libraries or design.",
                code="CMD-016",
            )
        is_leaf = True if cell is not None else bool(sub_mod and sub_mod.is_blackbox)
        conns: dict[str, tuple[BitRef, ...]] = {}
        if cell is not None:
            conns = {pname: () for pname in cell.pins}
        elif sub_mod is not None:
            conns = {pname: () for pname in sub_mod.ports}

        mod.add_instance(
            Instance(
                name=leaf,
                cell_or_module=cell_or_module,
                is_leaf_cell=is_leaf,
                connections=conns,
                parameter_overrides=dict(parameters or {}),
                dont_touch=dont_touch,
            )
        )
        self._mark_dirty(mod)
        return inst_path

    def delete_instance(self, insts: Any, *, module_name: str | None = None) -> list[str]:
        deleted: list[str] = []
        for raw in self._resolve_target_names(insts):
            mod, leaf = self._resolve_hier_parent_and_leaf(raw, module_name=module_name)
            if leaf not in mod.instances:
                raise TessentCommandError(
                    f"Instance '{leaf}' not found in module '{mod.name}'.",
                    code="CMD-016",
                )
            del mod.instances[leaf]
            self.attributes.remove_object_key("instance", raw)
            self.attributes.remove_object_key("scan_element", raw)
            deleted.append(raw)
        self._mark_dirty()
        return deleted

    # ------------------------------------------------------------------
    # ECO Connectivity, Interception, Buffering, Swap & Uniquify
    # ------------------------------------------------------------------

    def create_connections(
        self,
        pin_or_from: Any,
        net_or_to: Any,
    ) -> str:
        """Connect a pin/port to a net/BitRef, or wire pin -> pin via a shared net."""
        from_names = self._resolve_target_names(pin_or_from)
        to_names = self._resolve_target_names(net_or_to)
        if not from_names or not to_names:
            raise TessentCommandError("create_connections requires source and target operands.", code="CMD-006")

        src = from_names[0]
        dst = to_names[0]

        # Pin-to-pin wiring: create/reuse shared net on driver pin
        if "/" in src and "/" in dst:
            p_mod, s_inst, s_pin, _ = self._resolve_pin_path(src)
            t_mod, t_inst, t_pin, _ = self._resolve_pin_path(dst)
            if p_mod is not t_mod:
                raise TessentCommandError(
                    f"Cross-module direct pin wiring '{src}' -> '{dst}' requires connect_hierarchy_pins.",
                    code="CMD-016",
                )
            existing = s_inst.connections.get(s_pin, ())
            if existing and not existing[0].is_constant:
                shared = existing[0]
            else:
                nname = f"n_conn_{self._next_id()}"
                p_mod.add_net(Net(name=nname))
                shared = BitRef(net_name=nname)
                s_inst.connections[s_pin] = (shared,)
            t_inst.connections[t_pin] = (shared,)
            self._mark_dirty()
            return shared.full_name

        # Normal pin <-> net/constant connection
        if "/" in src:
            pin_ref, net_tok = src, dst
        elif "/" in dst:
            pin_ref, net_tok = dst, src
        else:
            raise TessentCommandError(
                f"At least one endpoint of create_connections must be '<instance>/<pin>' (got '{src}', '{dst}').",
                code="CMD-016",
            )

        mod, inst, pin_name, _ = self._resolve_pin_path(pin_ref)
        bref = parse_bitref_token(net_tok)
        if not bref.is_constant and bref.net_name not in mod.nets:
            mod.add_net(Net(name=bref.net_name))
        inst.connections[pin_name] = (bref,)
        self._mark_dirty()
        return bref.full_name

    def disconnect_pin(self, pin_paths: Any) -> list[str]:
        cleared: list[str] = []
        for raw in self._resolve_target_names(pin_paths):
            _, inst, pin_name, inst_path = self._resolve_pin_path(raw)
            inst.connections[pin_name] = ()
            cleared.append(f"{inst_path}/{pin_name}")
        self._mark_dirty()
        return cleared

    def delete_connections(self, refs: Any) -> list[str]:
        removed: list[str] = []
        for raw in self._resolve_target_names(refs):
            if "/" in raw:
                mod, leaf = self._resolve_hier_parent_and_leaf(raw)
                if leaf in mod.nets:
                    for inst in mod.instances.values():
                        for pin, refs_t in list(inst.connections.items()):
                            inst.connections[pin] = tuple(
                                r for r in refs_t if r.is_constant or r.net_name != leaf
                            )
                    removed.append(raw)
                    continue
            if "/" in raw:
                self.disconnect_pin(raw)
                removed.append(raw)
            else:
                mod = self._get_module()
                if raw in mod.nets:
                    for inst in mod.instances.values():
                        for pin, refs_t in list(inst.connections.items()):
                            inst.connections[pin] = tuple(
                                r for r in refs_t if r.is_constant or r.net_name != raw
                            )
                    removed.append(raw)
        self._mark_dirty()
        return removed

    def move_connections(self, from_ref: Any, to_ref: Any) -> int:
        """Move connections from a source net or pin onto a target net."""
        src_list = self._resolve_target_names(from_ref)
        dst_list = self._resolve_target_names(to_ref)
        if not src_list or not dst_list:
            raise TessentCommandError("move_connections requires -from and -to.", code="CMD-006")
        src = src_list[0]
        dst = dst_list[0]
        dst_bref = parse_bitref_token(dst.rsplit("/", 1)[-1] if "/" in dst else dst)

        moved = 0
        if "/" in src and src.rpartition("/")[0] in {
            p for p, _, _, _ in self.collections._walk_instances(hierarchical=True)
        }:
            mod, s_inst, s_pin, _ = self._resolve_pin_path(src)
            old_refs = s_inst.connections.get(s_pin, ())
            s_inst.connections[s_pin] = ()
            t_mod, t_inst, t_pin, _ = self._resolve_pin_path(dst)
            t_inst.connections[t_pin] = old_refs
            self._mark_dirty()
            return 1

        mod, net_leaf = self._resolve_hier_parent_and_leaf(src)
        if not dst_bref.is_constant and dst_bref.net_name not in mod.nets:
            mod.add_net(Net(name=dst_bref.net_name))
        for inst in mod.instances.values():
            for pin, refs_t in list(inst.connections.items()):
                new_t = tuple(
                    dst_bref if (not r.is_constant and r.net_name == net_leaf) else r
                    for r in refs_t
                )
                if new_t != refs_t:
                    inst.connections[pin] = new_t
                    moved += 1
        self._mark_dirty()
        return moved

    def intercept_connection(
        self,
        target_pin: str,
        *,
        cell_name: str,
        instance_name: str | None = None,
        input_pin: str = "A",
        output_pin: str = "Y",
        net_name: str | None = None,
    ) -> str:
        """Insert a cell on an existing connection edge cleanly without losing connectivity."""
        pin_list = self._resolve_target_names(target_pin)
        if not pin_list:
            raise TessentCommandError("intercept_connection requires target pin.", code="CMD-006")
        tpin_path = pin_list[0]
        parent_mod, inst, pin_name, inst_path = self._resolve_pin_path(tpin_path)

        prefix = inst_path.rpartition("/")[0]
        new_inst_leaf = (
            instance_name.rsplit("/", 1)[-1]
            if instance_name
            else f"u_intc_{self._next_id()}"
        )
        new_inst_full = f"{prefix}/{new_inst_leaf}" if prefix else new_inst_leaf
        interm_net = net_name or f"n_{new_inst_leaf}_{self._next_id()}"
        if interm_net not in parent_mod.nets:
            parent_mod.add_net(Net(name=interm_net))

        orig_refs = inst.connections.get(pin_name, ())
        pdir, _ = self.collections._infer_pin_dir(
            pin_name, inst, self.cell_registry.get_cell(inst.cell_or_module)
        )

        self.create_instance(new_inst_full, cell_name)
        new_inst = parent_mod.instances[new_inst_leaf]
        if pdir == PinDirection.OUTPUT.value:
            # Intercept output driver pin: target.out -> interm_net -> new.in -> new.out -> orig_refs
            inst.connections[pin_name] = (BitRef(net_name=interm_net),)
            new_inst.connections[input_pin] = (BitRef(net_name=interm_net),)
            new_inst.connections[output_pin] = orig_refs
        else:
            # Intercept input load pin: orig_refs -> new.in -> new.out(interm_net) -> target.in
            new_inst.connections[input_pin] = orig_refs
            new_inst.connections[output_pin] = (BitRef(net_name=interm_net),)
            inst.connections[pin_name] = (BitRef(net_name=interm_net),)

        self._mark_dirty(parent_mod)
        return new_inst_full

    def insert_buffer(
        self,
        pins: Any,
        *,
        cell_name: str = "GEN_BUF",
        instance_prefix: str = "u_buf_",
        net_prefix: str = "n_buf_",
    ) -> list[str]:
        cell = self.cell_registry.get_cell(cell_name)
        in_p, out_p = "A", "Y"
        if cell is not None:
            for pname, pdef in cell.pins.items():
                if pdef.direction == PinDirection.INPUT:
                    in_p = pname
                    break
            for pname, pdef in cell.pins.items():
                if pdef.direction == PinDirection.OUTPUT:
                    out_p = pname
                    break

        inserted: list[str] = []
        for p in self._resolve_target_names(pins):
            seq = self._next_id()
            inst_nm = f"{instance_prefix}{seq}"
            net_nm = f"{net_prefix}{seq}"
            created = self.intercept_connection(
                p,
                cell_name=cell_name,
                instance_name=inst_nm,
                input_pin=in_p,
                output_pin=out_p,
                net_name=net_nm,
            )
            inserted.append(created)
        return inserted

    def replace_instances(
        self,
        insts: Any,
        new_cell_name: str,
        *,
        pin_map: dict[str, str] | None = None,
        preserve_connections: bool = True,
    ) -> list[str]:
        design = self._require_design()
        new_cell = self.cell_registry.get_cell(new_cell_name)
        new_mod = design.modules.get(new_cell_name)
        if new_cell is None and new_mod is None:
            raise TessentCommandError(
                f"Replacement cell/module '{new_cell_name}' not found.",
                code="CMD-016",
            )
        pmap = pin_map or {}
        replaced: list[str] = []
        for raw in self._resolve_target_names(insts):
            parent_mod, leaf = self._resolve_hier_parent_and_leaf(raw)
            if leaf not in parent_mod.instances:
                raise TessentCommandError(f"Instance '{raw}' not found.", code="CMD-016")
            inst = parent_mod.instances[leaf]
            old_conns = dict(inst.connections)
            inst.cell_or_module = new_cell_name
            inst.is_leaf_cell = True if new_cell is not None else bool(new_mod and new_mod.is_blackbox)

            new_conns: dict[str, tuple[BitRef, ...]] = {}
            target_pins = (
                list(new_cell.pins.keys())
                if new_cell is not None
                else (list(new_mod.ports.keys()) if new_mod is not None else [])
            )
            for pname in target_pins:
                new_conns[pname] = ()
            if preserve_connections:
                for old_p, refs in old_conns.items():
                    mapped_p = pmap.get(old_p, old_p)
                    if not target_pins or mapped_p in new_conns:
                        new_conns[mapped_p] = refs
            inst.connections = new_conns
            replaced.append(raw)
            self._mark_dirty(parent_mod)
        return replaced

    def uniquify_instances(self, targets: Any = None, *, prefix: str = "") -> list[str]:
        design = self._require_design()
        target_set = set(self._resolve_target_names(targets)) if targets else None
        # Count instantiations of every sub-module across DesignIR
        usage: dict[str, list[tuple[ModuleDef, Instance, str]]] = {}
        for path, _, parent_mod, inst in self.collections._walk_instances(hierarchical=True):
            if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                usage.setdefault(inst.cell_or_module, []).append((parent_mod, inst, path))

        created_mods: list[str] = []
        for mod_name, refs in list(usage.items()):
            if len(refs) <= 1 and not target_set:
                continue
            orig_mod = design.modules[mod_name]
            for idx, (parent_mod, inst, hier_path) in enumerate(refs):
                if target_set is not None and hier_path not in target_set and mod_name not in target_set:
                    continue
                if idx == 0 and target_set is None:
                    continue
                new_mod_name = f"{prefix}{mod_name}_{inst.name}_{self._next_id()}"
                while new_mod_name in design.modules:
                    new_mod_name = f"{prefix}{mod_name}_{inst.name}_{self._next_id()}"
                cloned = deepcopy(orig_mod)
                cloned.name = new_mod_name
                cloned.attributes["_created"] = True
                cloned.attributes["_modified"] = True
                design.modules[new_mod_name] = cloned
                inst.cell_or_module = new_mod_name
                self._mark_dirty(parent_mod)
                created_mods.append(new_mod_name)
        self._mark_dirty()
        return created_mods

    # ------------------------------------------------------------------
    # Renaming Commands
    # ------------------------------------------------------------------

    def rename_module(self, old_name: str, new_name: str) -> str:
        design = self._require_design()
        if old_name not in design.modules:
            raise TessentCommandError(f"Module '{old_name}' not found.", code="CMD-016")
        if new_name in design.modules:
            raise TessentCommandError(f"Module '{new_name}' already exists.", code="CMD-016")
        mod = design.modules.pop(old_name)
        mod.name = new_name
        design.modules[new_name] = mod
        if design.top_module == old_name:
            design.top_module = new_name
        for m in design.modules.values():
            for inst in m.instances.values():
                if not inst.is_leaf_cell and inst.cell_or_module == old_name:
                    inst.cell_or_module = new_name
        self.attributes.rename_object_key("module", old_name, new_name)
        self._mark_dirty()
        return new_name

    def rename_instance(self, old_path: str, new_name: str) -> str:
        parent_mod, old_leaf = self._resolve_hier_parent_and_leaf(old_path)
        if old_leaf not in parent_mod.instances:
            raise TessentCommandError(f"Instance '{old_path}' not found.", code="CMD-016")
        new_leaf = new_name.rsplit("/", 1)[-1]
        if new_leaf in parent_mod.instances:
            raise TessentCommandError(f"Target instance '{new_leaf}' already exists.", code="CMD-016")
        inst = parent_mod.instances.pop(old_leaf)
        inst.name = new_leaf
        parent_mod.instances[new_leaf] = inst
        prefix = old_path.rpartition("/")[0]
        new_path = f"{prefix}/{new_leaf}" if prefix else new_leaf
        self.attributes.rename_object_key("instance", old_path, new_path)
        self.attributes.rename_object_key("scan_element", old_path, new_path)
        self._mark_dirty(parent_mod)
        return new_path

    def rename_net(self, old_path: str, new_name: str) -> str:
        mod, old_leaf = self._resolve_hier_parent_and_leaf(old_path)
        if old_leaf not in mod.nets:
            raise TessentCommandError(f"Net '{old_path}' not found.", code="CMD-016")
        new_leaf = new_name.rsplit("/", 1)[-1]
        if new_leaf in mod.nets:
            raise TessentCommandError(f"Target net '{new_leaf}' already exists.", code="CMD-016")
        net = mod.nets.pop(old_leaf)
        net.name = new_leaf
        mod.nets[new_leaf] = net
        for inst in mod.instances.values():
            for pin, refs in list(inst.connections.items()):
                inst.connections[pin] = tuple(
                    BitRef(net_name=new_leaf, bit=r.bit)
                    if (not r.is_constant and r.net_name == old_leaf)
                    else r
                    for r in refs
                )
        prefix = old_path.rpartition("/")[0]
        new_path = f"{prefix}/{new_leaf}" if prefix else new_leaf
        self.attributes.rename_object_key("net", old_path, new_path)
        self._mark_dirty()
        return new_path

    def rename_port(self, old_path: str, new_name: str) -> str:
        mod, old_leaf = self._resolve_hier_parent_and_leaf(old_path)
        if old_leaf not in mod.ports:
            raise TessentCommandError(f"Port '{old_path}' not found.", code="CMD-016")
        new_leaf = new_name.rsplit("/", 1)[-1]
        if new_leaf in mod.ports:
            raise TessentCommandError(f"Target port '{new_leaf}' already exists.", code="CMD-016")
        old_port = mod.ports.pop(old_leaf)
        new_port = Port(
            name=new_leaf,
            direction=old_port.direction,
            bit_range=old_port.bit_range,
            is_signed=old_port.is_signed,
            span=old_port.span,
            attributes=old_port.attributes,
        )
        mod.ports[new_leaf] = new_port
        if old_leaf in mod.nets and new_leaf not in mod.nets:
            net = mod.nets.pop(old_leaf)
            net.name = new_leaf
            mod.nets[new_leaf] = net
            for inst in mod.instances.values():
                for pin, refs in list(inst.connections.items()):
                    inst.connections[pin] = tuple(
                        BitRef(net_name=new_leaf, bit=r.bit)
                        if (not r.is_constant and r.net_name == old_leaf)
                        else r
                        for r in refs
                    )
        self.attributes.rename_object_key("port", old_path, new_leaf)
        self._mark_dirty()
        return new_leaf

    def rename_pin(self, old_pin_path: str, new_pin_name: str) -> str:
        design = self._require_design()
        _, inst, old_pin, inst_path = self._resolve_pin_path(old_pin_path)
        if old_pin not in inst.connections:
            raise TessentCommandError(f"Pin '{old_pin_path}' not found.", code="CMD-016")
        if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
            sub = design.modules[inst.cell_or_module]
            if old_pin in sub.ports:
                old_p = sub.ports.pop(old_pin)
                sub.ports[new_pin_name] = Port(
                    name=new_pin_name,
                    direction=old_p.direction,
                    bit_range=old_p.bit_range,
                    is_signed=old_p.is_signed,
                    span=old_p.span,
                    attributes=old_p.attributes,
                )
        refs = inst.connections.pop(old_pin)
        inst.connections[new_pin_name] = refs
        new_full = f"{inst_path}/{new_pin_name}"
        self.attributes.rename_object_key("pin", old_pin_path, new_full)
        self._mark_dirty()
        return new_full

    def validate_netlist_connectivity(self) -> NetlistConnectivityReport:
        design = self._require_design()
        missing_mods: list[str] = []
        dangling_ports: list[str] = []
        undriven_nets: list[str] = []
        unconnected_pins: list[str] = []

        for mname, mod in design.modules.items():
            if mod.is_blackbox:
                continue
            net_drivers: dict[str, int] = {n: 0 for n in mod.nets}
            for port in mod.ports.values():
                if port.direction in (PinDirection.INPUT, PinDirection.INOUT):
                    net_drivers[port.name] = net_drivers.get(port.name, 0) + 1
            for inst in mod.instances.values():
                if not inst.is_leaf_cell and inst.cell_or_module not in design.modules:
                    missing_mods.append(f"{mname}/{inst.name}:{inst.cell_or_module}")
                cell = self.cell_registry.get_cell(inst.cell_or_module)
                for pname, refs in inst.connections.items():
                    if not refs:
                        unconnected_pins.append(f"{mname}/{inst.name}/{pname}")
                        continue
                    pdir, _ = self.collections._infer_pin_dir(pname, inst, cell)
                    if pdir in (PinDirection.OUTPUT.value, PinDirection.INOUT.value):
                        for r in refs:
                            if not r.is_constant:
                                net_drivers[r.net_name] = net_drivers.get(r.net_name, 0) + 1
            for nname, drv_cnt in net_drivers.items():
                if drv_cnt == 0 and any(
                    not r.is_constant and r.net_name == nname
                    for inst in mod.instances.values()
                    for refs in inst.connections.values()
                    for r in refs
                ):
                    undriven_nets.append(f"{mname}/{nname}")

        is_ok = not (missing_mods or undriven_nets)
        return NetlistConnectivityReport(
            is_valid=is_ok,
            missing_modules=missing_mods,
            dangling_ports=dangling_ports,
            undriven_nets=undriven_nets,
            unconnected_pins=unconnected_pins,
        )

    def render_verilog(self, *, output_file: str | None = None) -> str:
        design = self._require_design()
        if output_file is not None:
            res = _write_design_core(
                design,
                WriteDesignOptions(output_file=Path(output_file), replace=True),
                cell_registry=self.cell_registry,
                tsdb_dir=self.session.tsdb_dir,
            )
            return res.verilog_text
        return decompile_design(design, cell_registry=self.cell_registry)
