"""Hierarchical Verilog Netlist Decompiler — ``write_design`` (Stage D, Phase 26).

Layer 1 module: imports Python stdlib, Layer 0 (``errors``), and sibling Layer 1
(``models``, ``library_parser``) only. Decompiles ``DesignIR`` hierarchies into
standards-compliant structural Verilog supporting ``-output_file``,
``-output_directory``, ``-original_location``, ``-interface``, ``-created``,
``-modified``, ``-modules -hierarchical``, ``-exclude_modules``, ``-graybox``,
``-tsdb``, ``-banner``, and ``-replace`` (Milestone M032).
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
import re
from typing import Any, Iterable, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    CellRole,
    DesignIR,
    Instance,
    ModuleDef,
    Net,
    ParameterDef,
    PinDirection,
    Port,
)
from agent_mama.errors import TessentCommandError


_PLAIN_VERILOG_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_VERILOG_KEYWORDS = frozenset(
    {
        "module",
        "endmodule",
        "input",
        "output",
        "inout",
        "wire",
        "reg",
        "logic",
        "supply0",
        "supply1",
        "tri",
        "parameter",
        "localparam",
        "assign",
        "begin",
        "end",
        "if",
        "else",
        "case",
        "endcase",
        "for",
        "generate",
        "endgenerate",
        "genvar",
        "signed",
        "unsigned",
        "integer",
        "real",
    }
)
_GRAYBOX_ROLES = frozenset(
    {
        CellRole.DFF,
        CellRole.SDFF,
        CellRole.DLAT,
        CellRole.ICG,
        CellRole.LOCKUP_LATCH,
        CellRole.LOCKUP_FLOP,
        CellRole.RAM,
        CellRole.PAD,
        CellRole.BLACKBOX,
    }
)


def format_verilog_identifier(name: str) -> str:
    """Format a Verilog identifier, escaping non-standard or keyword names."""
    if _PLAIN_VERILOG_ID_RE.match(name) and name not in _VERILOG_KEYWORDS:
        return name
    safe = "".join(ch for ch in name if not ch.isspace()) or "_unnamed"
    return f"\\{safe} "


def _format_literal_value(val: Any) -> str:
    if isinstance(val, bool):
        return "1'b1" if val else "1'b0"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    s = str(val).strip()
    if re.match(r"^[0-9]+'[bBdDhHoO][0-9a-fA-FxXzZ_?]+$", s) or re.match(r"^-?\d+(\.\d+)?$", s):
        return s
    if (s.startswith('"') and s.endswith('"')) or _PLAIN_VERILOG_ID_RE.match(s):
        return s
    escaped = s.replace('"', '\\"')
    return f'"{escaped}"'


def format_bitref(br: BitRef) -> str:
    """Render a single ``BitRef`` (constant or scalar/indexed net bit)."""
    if br.is_constant:
        ch = (br.const_val or "X").lower()
        return f"1'b{ch}"
    base = format_verilog_identifier(br.net_name)
    if br.bit is None:
        return base
    return f"{base}[{br.bit}]"


def format_bitref_tuple(refs: Sequence[BitRef]) -> str:
    """Render a port/pin connection bit list as scalar or ``{a, b, ...}``."""
    if not refs:
        return ""
    if len(refs) == 1:
        return format_bitref(refs[0])
    return "{" + ", ".join(format_bitref(r) for r in refs) + "}"


def _format_param_decl(param: ParameterDef, *, keyword: str) -> str:
    rng = f"[{param.bit_range.msb}:{param.bit_range.lsb}] " if param.bit_range else ""
    dtype = (
        f"{param.param_type} "
        if param.param_type in ("integer", "real", "int", "logic", "bit")
        else ""
    )
    val_part = f" = {_format_literal_value(param.value)}" if param.value is not None else ""
    return f"{keyword} {dtype}{rng}{format_verilog_identifier(param.name)}{val_part}"


def _format_port_decl(port: Port) -> str:
    dir_kw = port.direction.value
    signed_kw = "signed " if port.is_signed else ""
    rng = f"[{port.bit_range.msb}:{port.bit_range.lsb}] " if port.bit_range else ""
    return f"  {dir_kw} {signed_kw}{rng}{format_verilog_identifier(port.name)}"


def _format_net_decl(net: Net) -> str:
    kind = (
        "supply0"
        if net.is_supply0
        else ("supply1" if net.is_supply1 else ("tri" if net.is_tri else "wire"))
    )
    rng = f"[{net.bit_range.msb}:{net.bit_range.lsb}] " if net.bit_range else ""
    return f"  {kind} {rng}{format_verilog_identifier(net.name)};"


def _is_graybox_kept_instance(
    inst: Instance,
    design: DesignIR,
    cell_registry: CellLibraryRegistry | None,
) -> bool:
    if not inst.is_leaf_cell:
        return True
    if inst.cell_or_module in design.modules and design.modules[inst.cell_or_module].is_blackbox:
        return True
    if cell_registry is not None:
        cell = cell_registry.get_cell(inst.cell_or_module)
        if cell is not None:
            return bool(cell.is_sequential or cell.is_scan or cell.role in _GRAYBOX_ROLES)
    upper = inst.cell_or_module.upper()
    return any(tok in upper for tok in ("DFF", "SDFF", "LAT", "ICG", "LOCKUP", "RAM", "PAD"))


def _format_instance(inst: Instance) -> str:
    param_txt = ""
    if inst.parameter_overrides:
        ov_parts = [
            f".{format_verilog_identifier(k)}({_format_literal_value(v)})"
            for k, v in inst.parameter_overrides.items()
        ]
        param_txt = f"#({', '.join(ov_parts)}) "

    conn_parts = [
        f".{format_verilog_identifier(pin)}({format_bitref_tuple(refs)})"
        for pin, refs in inst.connections.items()
    ]
    return (
        f"  {format_verilog_identifier(inst.cell_or_module)} "
        f"{param_txt}"
        f"{format_verilog_identifier(inst.name)} "
        f"({', '.join(conn_parts)});"
    )


@dataclass(frozen=True, slots=True)
class WriteDesignOptions:
    """Configuration options mirroring Tessent's ``write_design`` command."""

    output_file: Path | None = None
    output_directory: Path | None = None
    original_location: bool = False
    interface_only: bool = False
    created_only: bool = False
    modified_only: bool = False
    modules: tuple[str, ...] = ()
    hierarchical: bool = False
    exclude_modules: tuple[str, ...] = ()
    graybox: bool = False
    tsdb: bool = False
    banner: str | None = None
    replace: bool = False
    emit_timescale: bool = True


@dataclass(frozen=True, slots=True)
class WriteDesignResult:
    """Artifacts and module manifest emitted by ``write_design``."""

    written_files: tuple[Path, ...]
    written_modules: tuple[str, ...]
    verilog_text: str
    mode_summary: str


def _render_banner(banner: str | None, *, default_label: str = "Generated by Agent MAMA write_design") -> str:
    raw = default_label if banner is None else banner
    if not raw.strip():
        return ""
    out: list[str] = []
    for line in raw.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("//"):
            out.append(line)
        else:
            out.append(f"// {line}" if line else "//")
    return "\n".join(out)


def decompile_module(
    module_def: ModuleDef,
    design: DesignIR,
    *,
    interface_only: bool = False,
    graybox: bool = False,
    cell_registry: CellLibraryRegistry | None = None,
) -> str:
    """Decompile a single ``ModuleDef`` into clean structural Verilog."""
    lines: list[str] = []

    hdr_params = [p for p in module_def.parameters.values() if not p.is_local]
    local_params = [p for p in module_def.parameters.values() if p.is_local]

    param_hdr = ""
    if hdr_params:
        p_strs = [f"  {_format_param_decl(p, keyword='parameter')}" for p in hdr_params]
        param_hdr = "#(\n" + ",\n".join(p_strs) + "\n) "

    port_decls = [_format_port_decl(p) for p in module_def.ports.values()]
    ports_hdr = "(\n" + ",\n".join(port_decls) + "\n)" if port_decls else "()"
    lines.append(f"module {format_verilog_identifier(module_def.name)} {param_hdr}{ports_hdr};")

    if interface_only:
        lines.append("  // Interface stub emitted by write_design -interface")
        lines.append("endmodule")
        return "\n".join(lines)

    for lp in local_params:
        lines.append(f"  {_format_param_decl(lp, keyword='localparam')};")

    port_names = set(module_def.ports.keys())
    if graybox:
        kept_insts = [
            inst
            for inst in module_def.instances.values()
            if _is_graybox_kept_instance(inst, design, cell_registry)
        ]
        # Keep only nets referenced by kept graybox instances (plus non-port nets declared for them)
        referenced_nets = {
            r.net_name
            for inst in kept_insts
            for refs in inst.connections.values()
            for r in refs
            if not r.is_constant
        }
        lines.append("  // Graybox abstraction emitted by write_design -graybox")
        for net in module_def.nets.values():
            if net.name not in port_names and net.name in referenced_nets:
                lines.append(_format_net_decl(net))
        if not module_def.is_blackbox:
            for inst in kept_insts:
                lines.append(_format_instance(inst))
    else:
        for net in module_def.nets.values():
            if net.name not in port_names:
                lines.append(_format_net_decl(net))
        if not module_def.is_blackbox:
            for inst in module_def.instances.values():
                lines.append(_format_instance(inst))

    lines.append("endmodule")
    return "\n".join(lines)


def _match_patterns(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatchcase(name, pat) for pat in patterns)


def select_modules_to_write(
    design: DesignIR,
    options: WriteDesignOptions,
) -> list[str]:
    """Resolve bottom-up ordered list of module names matching ``options``."""
    all_names = [m for m in design.modules if m != design.top_module]
    if design.top_module in design.modules:
        all_names.append(design.top_module)

    if options.modules:
        seeds = [m for m in all_names if _match_patterns(m, options.modules)]
        selected_set: set[str] = set()
        ordered_rev: list[str] = []

        def _add_closure(mname: str) -> None:
            if mname in selected_set or mname not in design.modules:
                return
            selected_set.add(mname)
            mod = design.modules[mname]
            if options.hierarchical:
                for inst in mod.instances.values():
                    if not inst.is_leaf_cell and inst.cell_or_module in design.modules:
                        _add_closure(inst.cell_or_module)
            ordered_rev.append(mname)

        for s in seeds:
            _add_closure(s)
        candidates = [m for m in all_names if m in selected_set]
    else:
        candidates = list(all_names)

    if options.exclude_modules:
        candidates = [
            m for m in candidates if not _match_patterns(m, options.exclude_modules)
        ]

    if options.created_only or options.modified_only:
        filtered: list[str] = []
        for m in candidates:
            attrs = design.modules[m].attributes
            is_cr = bool(attrs.get("_created"))
            is_mod = bool(attrs.get("_modified"))
            if (options.created_only and is_cr) or (options.modified_only and is_mod):
                filtered.append(m)
        candidates = filtered

    return candidates


def decompile_design(
    design: DesignIR,
    *,
    module_names: Sequence[str] | None = None,
    options: WriteDesignOptions | None = None,
    cell_registry: CellLibraryRegistry | None = None,
) -> str:
    """Render selected modules of ``design`` bottom-up as standalone Verilog text."""
    opts = options or WriteDesignOptions()
    names = list(module_names) if module_names is not None else select_modules_to_write(design, opts)
    blocks: list[str] = []
    hdr = _render_banner(opts.banner)
    if hdr:
        blocks.append(hdr)
    if opts.emit_timescale and design.timescale:
        blocks.append(f"`timescale {design.timescale}")
    for mname in names:
        if mname in design.modules:
            blocks.append(
                decompile_module(
                    design.modules[mname],
                    design,
                    interface_only=opts.interface_only,
                    graybox=opts.graybox,
                    cell_registry=cell_registry,
                )
            )
    return "\n\n".join(blocks) + "\n"


def _write_text_guarded(path: Path, content: str, *, replace: bool) -> None:
    if path.exists() and not replace:
        raise TessentCommandError(
            f"Destination file already exists: '{path}'. Pass -replace to overwrite.",
            code="CMD-017",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def write_design(
    design: DesignIR,
    options: WriteDesignOptions | None = None,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    tsdb_dir: Path | None = None,
) -> WriteDesignResult:
    """Execute ``write_design`` writing Verilog netlist files per ``options``."""
    opts = options or WriteDesignOptions()
    dest_modes = sum(
        bool(x)
        for x in (
            opts.output_file is not None,
            opts.output_directory is not None,
            opts.original_location,
            opts.tsdb,
        )
    )
    if dest_modes > 1:
        raise TessentCommandError(
            "Options -output_file, -output_directory, -original_location, and -tsdb are mutually exclusive.",
            code="CMD-017",
        )

    selected = select_modules_to_write(design, opts)
    full_text = decompile_design(
        design,
        module_names=selected,
        options=opts,
        cell_registry=cell_registry,
    )
    written: list[Path] = []
    ext = ".v" if opts.interface_only else ".vg"

    if opts.output_file is not None:
        out_path = Path(opts.output_file)
        _write_text_guarded(out_path, full_text, replace=opts.replace)
        written.append(out_path)
        mode_desc = f"output_file={out_path}"

    elif opts.output_directory is not None:
        out_dir = Path(opts.output_directory)
        if out_dir.exists() and any(out_dir.iterdir()) and not opts.replace and not opts.modules:
            # Allow adding modules unless individual module target exists; per-file check still enforces -replace
            pass
        for mname in selected:
            mod_text = decompile_design(
                design,
                module_names=[mname],
                options=opts,
                cell_registry=cell_registry,
            )
            fpath = out_dir / f"{mname}{ext}"
            _write_text_guarded(fpath, mod_text, replace=opts.replace)
            written.append(fpath)
        mode_desc = f"output_directory={out_dir} ({len(written)} files)"

    elif opts.original_location:
        top_span = design.get_top_module().span if design.top_module in design.modules else None
        fallback_dir = Path(top_span.file).parent if (top_span and top_span.file) else Path.cwd()
        by_file: dict[Path, list[str]] = {}
        for mname in selected:
            mod = design.modules[mname]
            if mod.span and mod.span.file:
                target_path = Path(mod.span.file)
            else:
                target_path = fallback_dir / f"{mname}{ext}"
            by_file.setdefault(target_path, []).append(mname)
        for target_path, mod_list in by_file.items():
            chunk = decompile_design(
                design,
                module_names=mod_list,
                options=opts,
                cell_registry=cell_registry,
            )
            _write_text_guarded(target_path, chunk, replace=opts.replace)
            written.append(target_path)
        mode_desc = f"original_location ({len(written)} files)"

    elif opts.tsdb:
        base_tsdb = Path(tsdb_dir or "tsdb_outdir")
        cont_dir = base_tsdb / "dft_inserted_designs" / f"{design.top_module}.dft_inserted_design"
        out_path = cont_dir / f"{design.top_module}.vg"
        _write_text_guarded(out_path, full_text, replace=opts.replace)
        written.append(out_path)
        mode_desc = f"tsdb={out_path}"

    else:
        # In-memory / default return when no path flag specified
        mode_desc = f"stdout ({len(selected)} modules)"

    return WriteDesignResult(
        written_files=tuple(written),
        written_modules=tuple(selected),
        verilog_text=full_text,
        mode_summary=mode_desc,
    )
