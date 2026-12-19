"""Tessent Shell Data Base (``tsdb_outdir/``) Lifecycle Engine (Stage D, Phase 27).

Layer 1 module: imports Python stdlib, Layer 0 (``errors``), and sibling Layer 1
(``models``, ``library_parser``, ``elaborator``, ``verilog_writer``) only.
Manages TSDB output/search directories, all four container hierarchies
(``instruments/``, ``dft_inserted_designs/``, ``patterns/``,
``logic_test_cores/``), duplicate-container conflict detection, stale cleanup,
``write_tsdb_data``, and multi-pass ``read_design`` handoff (Milestone M033).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import gzip
import json
from pathlib import Path
import re
import shutil
from typing import Any, Mapping, Sequence

from agent_mama.core.elaborator import DesignElaborationManager
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    DesignIR,
    Fault,
    FlatModel,
    PatternSet,
    ScanMode,
)
from agent_mama.core.procfile_engine import (
    format_procfile,
    generate_procfile_from_design,
)
from agent_mama.core.scandef_param import (
    ScanDefManager,
    build_scandef_from_design,
    format_scandef,
)
from agent_mama.core.tcd_engine import (
    TcdManager,
    import_scan_mode_from_tcd,
)
from agent_mama.core.verilog_writer import WriteDesignOptions, decompile_design
from agent_mama.errors import TsdbError


VALID_TSDB_CONFLICT_POLICIES = frozenset({"error", "replace"})
_INSTRUMENT_DIR_RE = re.compile(r"^(.+)_([^_]+)_([^_]+)\.instrument$")
_DFT_DESIGN_DIR_RE = re.compile(r"^(.+?)(?:_([^_]+))?\.dft_inserted_design$")
_PAT_DIR_RE = re.compile(r"^(.+)_([^_]+)\.patterns_(.+)$")
_PAT_SPEC_RE = re.compile(r"^(.+)_([^_]+)\.patterns_spec_(.+)$")
_ATPG_MODE_RE = re.compile(r"^(.+)\.atpg_mode_(.+)$")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_gz_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    with gzip.open(path, "wb") as fh:
        fh.write(raw)


def _read_gz_json(path: Path) -> Any:
    with gzip.open(path, "rb") as fh:
        return json.loads(fh.read().decode("utf-8"))


@dataclass(frozen=True, slots=True)
class TsdbCleanupOptions:
    """Cleanup and overwrite policies managed by ``set_tsdb_cleanup_options``."""

    stale_cleanup: bool = True
    conflict_policy: str = "error"  # error | replace

    def __post_init__(self) -> None:
        if self.conflict_policy not in VALID_TSDB_CONFLICT_POLICIES:
            raise TsdbError(
                f"Invalid TSDB conflict_policy '{self.conflict_policy}'.",
                code="TSDB-001",
            )


@dataclass(frozen=True, slots=True)
class TsdbContainerInfo:
    """Metadata descriptor for a discovered TSDB container."""

    kind: str  # instrument | dft_inserted_design | patterns | logic_test_core
    design_name: str
    design_id: str
    path: Path
    context: str = ""
    qualifier: str = ""  # instrument type, pattern_id, or atpg_mode
    created_at: str = ""
    files: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "design_name": self.design_name,
            "design_id": self.design_id,
            "path": str(self.path),
            "context": self.context,
            "qualifier": self.qualifier,
            "created_at": self.created_at,
            "files": list(self.files),
        }


@dataclass(slots=True)
class TsdbReadDesignResult:
    """Artifacts restored by ``read_design`` from a TSDB container."""

    design: DesignIR
    design_id: str
    container_path: Path
    vg_path: Path
    scan_modes: dict[str, ScanMode] = field(default_factory=dict)
    flat_model: FlatModel | None = None
    faults: list[Fault] = field(default_factory=list)
    pattern_set: PatternSet | None = None
    tsdb_info: dict[str, Any] = field(default_factory=dict)


class TsdbManager:
    """Manages Tessent Shell Data Base (``tsdb_outdir/``) read/write workflows."""

    def __init__(
        self,
        *,
        output_dir: str | Path = "tsdb_outdir",
        search_dirs: Sequence[str | Path] = (),
    ) -> None:
        self.output_dir = Path(output_dir)
        self.search_dirs: list[Path] = [Path(p) for p in search_dirs]
        self.opened_tsdb_paths: dict[Path, bool] = {}  # Path -> read_only
        self.cleanup_options = TsdbCleanupOptions()

    # ------------------------------------------------------------------
    # Directory Lifecycle & Cleanup Options
    # ------------------------------------------------------------------

    def set_tsdb_output_directory(self, path: str | Path) -> Path:
        self.output_dir = Path(path)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return self.output_dir

    def get_tsdb_output_directory(self) -> Path:
        return self.output_dir

    def set_tsdb_search_directories(
        self,
        paths: Sequence[str | Path],
        *,
        append: bool = False,
    ) -> list[Path]:
        norm = [Path(p) for p in paths]
        if append:
            existing = {p.resolve() if p.exists() else p for p in self.search_dirs}
            for p in norm:
                key = p.resolve() if p.exists() else p
                if key not in existing:
                    self.search_dirs.append(p)
                    existing.add(key)
        else:
            self.search_dirs = norm
        return list(self.search_dirs)

    def get_tsdb_search_directories(self) -> list[Path]:
        roots: list[Path] = [self.output_dir]
        seen = {str(self.output_dir)}
        for p in self.search_dirs:
            if str(p) not in seen:
                roots.append(p)
                seen.add(str(p))
        for p in self.opened_tsdb_paths:
            if str(p) not in seen:
                roots.append(p)
                seen.add(str(p))
        return roots

    def open_tsdb(self, path: str | Path | None = None, *, read_only: bool = False) -> Path:
        target = Path(path) if path is not None else self.output_dir
        if read_only and not target.exists():
            raise TsdbError(f"TSDB directory not found: '{target}'.", code="TSDB-404")
        if not read_only:
            target.mkdir(parents=True, exist_ok=True)
        self.opened_tsdb_paths[target] = read_only
        return target

    def close_tsdb(self, path: str | Path | None = None) -> list[Path]:
        if path is None:
            closed = list(self.opened_tsdb_paths.keys())
            self.opened_tsdb_paths.clear()
            return closed
        target = Path(path)
        self.opened_tsdb_paths.pop(target, None)
        return [target]

    def set_tsdb_cleanup_options(
        self,
        *,
        stale_cleanup: bool | None = None,
        conflict_policy: str | None = None,
    ) -> TsdbCleanupOptions:
        self.cleanup_options = TsdbCleanupOptions(
            stale_cleanup=(
                self.cleanup_options.stale_cleanup
                if stale_cleanup is None
                else bool(stale_cleanup)
            ),
            conflict_policy=conflict_policy or self.cleanup_options.conflict_policy,
        )
        return self.cleanup_options

    # ------------------------------------------------------------------
    # Discovery & Introspection
    # ------------------------------------------------------------------

    def _scan_root(self, root: Path) -> list[TsdbContainerInfo]:
        items: list[TsdbContainerInfo] = []
        if not root.exists():
            return items

        # 1) instruments/<design>_<id>_<type>.instrument/
        inst_root = root / "instruments"
        if inst_root.is_dir():
            for child in sorted(inst_root.iterdir()):
                if not child.is_dir():
                    continue
                m = _INSTRUMENT_DIR_RE.match(child.name)
                if not m:
                    continue
                meta = self._read_tsdb_info_file(child)
                items.append(
                    TsdbContainerInfo(
                        kind="instrument",
                        design_name=meta.get("design_name", m.group(1)),
                        design_id=meta.get("design_id", m.group(2)),
                        path=child,
                        context=str(meta.get("context", "")),
                        qualifier=meta.get("instrument_type", m.group(3)),
                        created_at=str(meta.get("created_at", "")),
                        files=tuple(sorted(f.name for f in child.iterdir() if f.is_file())),
                        metadata=meta,
                    )
                )

        # 2) dft_inserted_designs/<design>_<id>.dft_inserted_design/
        dft_root = root / "dft_inserted_designs"
        if dft_root.is_dir():
            for child in sorted(dft_root.iterdir()):
                if not child.is_dir():
                    continue
                m = _DFT_DESIGN_DIR_RE.match(child.name)
                if not m:
                    continue
                meta = self._read_tsdb_info_file(child)
                items.append(
                    TsdbContainerInfo(
                        kind="dft_inserted_design",
                        design_name=meta.get("design_name", m.group(1)),
                        design_id=meta.get("design_id", m.group(2) or "default"),
                        path=child,
                        context=str(meta.get("context", "")),
                        created_at=str(meta.get("created_at", "")),
                        files=tuple(sorted(f.name for f in child.iterdir() if f.is_file())),
                        metadata=meta,
                    )
                )

        # 3) patterns/<design>_<id>.patterns_<pid>/
        pat_root = root / "patterns"
        if pat_root.is_dir():
            for child in sorted(pat_root.iterdir()):
                if not child.is_dir():
                    continue
                m = _PAT_DIR_RE.match(child.name)
                if not m:
                    continue
                meta = self._read_tsdb_info_file(child)
                items.append(
                    TsdbContainerInfo(
                        kind="patterns",
                        design_name=meta.get("design_name", m.group(1)),
                        design_id=meta.get("design_id", m.group(2)),
                        path=child,
                        context=str(meta.get("context", "patterns -scan")),
                        qualifier=meta.get("pattern_id", m.group(3)),
                        created_at=str(meta.get("created_at", "")),
                        files=tuple(sorted(f.name for f in child.iterdir() if f.is_file())),
                        metadata=meta,
                    )
                )

        # 4) logic_test_cores/<design>.logic_test_core/<design>.atpg_mode_<mode>/
        ltc_root = root / "logic_test_cores"
        if ltc_root.is_dir():
            for core_dir in sorted(ltc_root.iterdir()):
                if not core_dir.is_dir() or not core_dir.name.endswith(".logic_test_core"):
                    continue
                for mode_dir in sorted(core_dir.iterdir()):
                    if not mode_dir.is_dir():
                        continue
                    m = _ATPG_MODE_RE.match(mode_dir.name)
                    if not m:
                        continue
                    meta = self._read_tsdb_info_file(mode_dir)
                    items.append(
                        TsdbContainerInfo(
                            kind="logic_test_core",
                            design_name=meta.get("design_name", m.group(1)),
                            design_id=meta.get("design_id", "default"),
                            path=mode_dir,
                            context=str(meta.get("context", "patterns -scan")),
                            qualifier=meta.get("atpg_mode", m.group(2)),
                            created_at=str(meta.get("created_at", "")),
                            files=tuple(sorted(f.name for f in mode_dir.iterdir() if f.is_file())),
                            metadata=meta,
                        )
                    )

        return items

    @staticmethod
    def _read_tsdb_info_file(container_dir: Path) -> dict[str, Any]:
        for cand in sorted(container_dir.glob("*.tsdb_info")):
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
        plain = container_dir / ".tsdb_info"
        if plain.is_file():
            try:
                return json.loads(plain.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
        return {}

    def get_tsdb_info(
        self,
        *,
        design_name: str | None = None,
        design_id: str | None = None,
        kind: str | None = None,
    ) -> list[TsdbContainerInfo]:
        results: list[TsdbContainerInfo] = []
        seen_paths: set[Path] = set()
        for root in self.get_tsdb_search_directories():
            for item in self._scan_root(root):
                resolved = item.path.resolve() if item.path.exists() else item.path
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                if design_name and not fnmatchcase(item.design_name, design_name):
                    continue
                if design_id and not fnmatchcase(item.design_id, design_id):
                    continue
                if kind and item.kind != kind:
                    continue
                results.append(item)
        return results

    def get_tsdb_list(
        self,
        *,
        design_name: str | None = None,
        design_id: str | None = None,
        kind: str | None = None,
    ) -> list[str]:
        return [
            str(item.path)
            for item in self.get_tsdb_info(
                design_name=design_name, design_id=design_id, kind=kind
            )
        ]

    def verify_tsdb(self, path: str | Path | None = None) -> tuple[bool, list[str]]:
        target = Path(path) if path is not None else self.output_dir
        issues: list[str] = []
        if not target.is_dir():
            return False, [f"TSDB directory does not exist: {target}"]
        containers = self._scan_root(target)
        for c in containers:
            if c.kind == "dft_inserted_design":
                has_vg = any(f.endswith(".vg") for f in c.files)
                has_info = any(f.endswith(".tsdb_info") for f in c.files)
                if not has_vg:
                    issues.append(f"Missing .vg netlist in {c.path}")
                if not has_info:
                    issues.append(f"Missing .tsdb_info metadata in {c.path}")
        return len(issues) == 0, issues

    def report_tsdb(self, *, design_name: str | None = None) -> str:
        items = self.get_tsdb_info(design_name=design_name)
        lines = [
            f"// TSDB Output Directory : {self.output_dir}",
            f"// Search Directories    : {', '.join(str(p) for p in self.get_tsdb_search_directories())}",
            f"// Discovered Containers : {len(items)}",
        ]
        for it in items:
            qual = f" [{it.qualifier}]" if it.qualifier else ""
            lines.append(
                f"//   {it.kind}: {it.design_name} (id={it.design_id}){qual} -> {it.path}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Stale Cleanup & Container Deletion
    # ------------------------------------------------------------------

    def clean_tsdb(
        self,
        *,
        design_name: str | None = None,
        design_id: str | None = None,
        remove_temp_only: bool = False,
    ) -> list[Path]:
        """Remove stale temporary artifacts or targeted TSDB containers."""
        removed: list[Path] = []
        if not self.output_dir.exists():
            return removed

        for tmp in sorted(self.output_dir.rglob("*.tmp")):
            if tmp.is_file():
                tmp.unlink()
                removed.append(tmp)

        if remove_temp_only:
            return removed

        for item in self._scan_root(self.output_dir):
            if design_name and not fnmatchcase(item.design_name, design_name):
                continue
            if design_id and not fnmatchcase(item.design_id, design_id):
                continue
            shutil.rmtree(item.path, ignore_errors=True)
            removed.append(item.path)

        # Also clean matching patterns_spec_<pid> files
        pat_root = self.output_dir / "patterns"
        if pat_root.is_dir():
            for child in sorted(pat_root.iterdir()):
                m = _PAT_SPEC_RE.match(child.name)
                if m:
                    if design_name and not fnmatchcase(m.group(1), design_name):
                        continue
                    if design_id and not fnmatchcase(m.group(2), design_id):
                        continue
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                    removed.append(child)
        return removed

    def delete_tsdb_data(
        self,
        *,
        design_name: str | None = None,
        design_id: str | None = None,
        kind: str | None = None,
    ) -> list[Path]:
        deleted: list[Path] = []
        for item in self._scan_root(self.output_dir):
            if design_name and not fnmatchcase(item.design_name, design_name):
                continue
            if design_id and not fnmatchcase(item.design_id, design_id):
                continue
            if kind and item.kind != kind:
                continue
            shutil.rmtree(item.path, ignore_errors=True)
            deleted.append(item.path)
        return deleted

    def copy_tsdb_design(
        self,
        design_name: str,
        *,
        source_id: str,
        target_id: str,
        replace: bool = False,
    ) -> Path:
        matches = [
            c
            for c in self.get_tsdb_info(
                design_name=design_name, design_id=source_id, kind="dft_inserted_design"
            )
        ]
        if not matches:
            raise TsdbError(
                f"TSDB design '{design_name}' with design_id '{source_id}' not found.",
                code="TSDB-404",
            )
        src_dir = matches[0].path
        dst_dir = (
            self.output_dir
            / "dft_inserted_designs"
            / f"{design_name}_{target_id}.dft_inserted_design"
        )
        if dst_dir.exists() and not replace:
            raise TsdbError(
                f"Destination TSDB container already exists: '{dst_dir}'. Pass -replace to overwrite.",
                code="TSDB-001",
            )
        if dst_dir.exists():
            shutil.rmtree(dst_dir)
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_dir, dst_dir)

        old_prefix = f"{design_name}_{source_id}."
        new_prefix = f"{design_name}_{target_id}."
        for f in sorted(dst_dir.iterdir()):
            if f.is_file() and f.name.startswith(old_prefix):
                renamed = f.with_name(new_prefix + f.name[len(old_prefix) :])
                f.rename(renamed)
                if renamed.name.endswith(".tsdb_info"):
                    meta = self._read_tsdb_info_file(dst_dir)
                    meta["design_id"] = target_id
                    meta["created_at"] = _utc_iso()
                    _write_json(renamed, meta)
        return dst_dir

    def write_instrument_container(
        self,
        *,
        design_name: str,
        design_id: str = "gate",
        instrument_type: str,
        context: str = "dft",
        files: Mapping[str, str | bytes] | None = None,
        tcd_data: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        replace: bool = True,
    ) -> Path:
        """Persist a single ``tsdb_outdir/instruments/<design>_<id>_<type>.instrument/`` container."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        safe_type = instrument_type.strip().replace("_", "-") or "dft"
        stem = f"{design_name}_{design_id}"
        inst_dir = self.output_dir / "instruments" / f"{stem}_{safe_type}.instrument"
        self._prepare_target_container(
            inst_dir,
            design_name=design_name,
            design_id=design_id,
            kind="instrument",
            replace=replace,
        )
        info_payload: dict[str, Any] = {
            "schema_version": "1.0",
            "design_name": design_name,
            "design_id": design_id,
            "instrument_type": safe_type,
            "raw_instrument_type": instrument_type,
            "context": context,
            "created_at": _utc_iso(),
        }
        if metadata:
            info_payload.update(dict(metadata))
        _write_json(inst_dir / f"{stem}_{safe_type}.tsdb_info", info_payload)
        if tcd_data is not None:
            _write_json(inst_dir / f"{safe_type}.tcd", dict(tcd_data))
        for rel_name, content in (files or {}).items():
            target = inst_dir / rel_name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(str(content), encoding="utf-8")
        return inst_dir

    # ------------------------------------------------------------------
    # Write Multi-Pass Containers (write_tsdb_data)
    # ------------------------------------------------------------------

    def _prepare_target_container(
        self,
        container_dir: Path,
        *,
        design_name: str,
        design_id: str,
        kind: str,
        replace: bool,
    ) -> None:
        # Detect duplicate (design, design_id) containers in external search dirs if writing elsewhere
        if kind == "dft_inserted_design":
            external_dups = [
                c
                for c in self.get_tsdb_info(
                    design_name=design_name,
                    design_id=design_id,
                    kind="dft_inserted_design",
                )
                if c.path.resolve() != (container_dir.resolve() if container_dir.exists() else container_dir)
            ]
            if external_dups and not replace and self.cleanup_options.conflict_policy == "error":
                raise TsdbError(
                    f"Duplicate TSDB container conflict for ({design_name}, id={design_id}): "
                    f"already exists in search path '{external_dups[0].path}'.",
                    code="TSDB-002",
                )

        if container_dir.exists():
            allow_overwrite = replace or self.cleanup_options.conflict_policy == "replace"
            if not allow_overwrite:
                raise TsdbError(
                    f"TSDB container already exists: '{container_dir}'. Pass -replace to overwrite.",
                    code="TSDB-001",
                )
            if self.cleanup_options.stale_cleanup:
                shutil.rmtree(container_dir)
        container_dir.mkdir(parents=True, exist_ok=True)

    def write_tsdb_data(
        self,
        design: DesignIR,
        *,
        design_id: str = "gate",
        context: str = "dft -scan",
        scan_modes: Mapping[str, ScanMode] | None = None,
        flat_model: FlatModel | None = None,
        faults: Sequence[Fault] = (),
        pattern_set: PatternSet | None = None,
        instruments: Sequence[Mapping[str, Any]] = (),
        pattern_id: int | str = 0,
        atpg_mode: str = "edt",
        cell_registry: CellLibraryRegistry | None = None,
        replace: bool = False,
        interface_format: str = "v",
    ) -> TsdbContainerInfo:
        """Persist DFT-inserted design, instruments, patterns, and ATPG core collateral."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        dname = design.top_module
        stem = f"{dname}_{design_id}"
        dft_dir = (
            self.output_dir / "dft_inserted_designs" / f"{stem}.dft_inserted_design"
        )
        self._prepare_target_container(
            dft_dir,
            design_name=dname,
            design_id=design_id,
            kind="dft_inserted_design",
            replace=replace,
        )

        # 1) dft_inserted_designs collateral files
        modes_dict = {k: v.to_dict() for k, v in (scan_modes or {}).items()}
        source_dict = {
            mname: (mod.span.file if mod.span else None)
            for mname, mod in design.modules.items()
        }
        tsdb_info = {
            "schema_version": "1.0",
            "design_name": dname,
            "design_id": design_id,
            "top_module": design.top_module,
            "context": context,
            "created_at": _utc_iso(),
            "modules": sorted(design.modules.keys()),
            "scan_modes": modes_dict,
            "instruments": [dict(inst) for inst in instruments],
        }
        _write_json(dft_dir / f"{stem}.tsdb_info", tsdb_info)
        _write_json(dft_dir / f"{stem}.design_source_dictionary", source_dict)

        full_vg = decompile_design(
            design,
            options=WriteDesignOptions(banner=f"TSDB design={dname} id={design_id}"),
            cell_registry=cell_registry,
        )
        (dft_dir / f"{stem}.vg").write_text(full_vg, encoding="utf-8")

        iface_v = decompile_design(
            design,
            module_names=[design.top_module],
            options=WriteDesignOptions(interface_only=True, banner=f"Interface for {stem}"),
            cell_registry=cell_registry,
        )
        (dft_dir / f"{stem}.{interface_format}_interface").write_text(iface_v, encoding="utf-8")

        tcd_payload = {
            "core": dname,
            "design_id": design_id,
            "scan_modes": modes_dict,
        }
        tcd_mgr = TcdManager()
        tcd_mgr.extract_from_design(design, scan_modes=scan_modes, design_id=design_id)
        tcd_mgr.write_core_description(dft_dir / f"{stem}.tcd", replace=True)

        # Emit ScanDEF / testproc / ICL / PDL / SDC collateral files
        scandef_doc = build_scandef_from_design(
            design,
            scan_modes=scan_modes,
            flat_model=flat_model,
        )
        (dft_dir / f"{stem}.scandef").write_text(format_scandef(scandef_doc), encoding="utf-8")
        proc_doc = generate_procfile_from_design(
            design,
            scan_modes=scan_modes,
            core=tcd_mgr.cores.get(dname),
        )
        (dft_dir / f"{stem}.testproc").write_text(format_procfile(proc_doc), encoding="utf-8")
        (dft_dir / f"{stem}.icl").write_text(f"// ICL Module {dname} (id={design_id})\nModule {dname} {{}}\n", encoding="utf-8")
        (dft_dir / f"{stem}.pdl").write_text(f"# PDL Procedures for {stem}\niProcsForModule {dname}\n", encoding="utf-8")
        (dft_dir / f"{stem}.sdc").write_text(f"# SDC Constraints for {stem}\n", encoding="utf-8")

        # 2) Optional instruments/<design>_<id>_<type>.instrument/
        for inst_spec in instruments:
            itype = str(inst_spec.get("type", "dft"))
            self.write_instrument_container(
                design_name=dname,
                design_id=design_id,
                instrument_type=itype,
                context=context,
                tcd_data=dict(inst_spec),
                metadata={"spec": dict(inst_spec)},
                replace=replace,
            )

        # 3) Optional patterns/<design>_<id>.patterns_spec_<pid> & .patterns_<pid>/
        if pattern_set is not None:
            pid = str(pattern_id)
            spec_file = self.output_dir / "patterns" / f"{stem}.patterns_spec_{pid}"
            spec_file.parent.mkdir(parents=True, exist_ok=True)
            _write_json(
                spec_file,
                {
                    "design_name": dname,
                    "design_id": design_id,
                    "pattern_id": pid,
                    "pattern_count": pattern_set.pattern_count,
                    "fault_type": pattern_set.fault_type.value,
                },
            )
            pat_dir = self.output_dir / "patterns" / f"{stem}.patterns_{pid}"
            self._prepare_target_container(
                pat_dir,
                design_name=dname,
                design_id=design_id,
                kind="patterns",
                replace=replace,
            )
            _write_json(
                pat_dir / ".tsdb_info",
                {
                    "design_name": dname,
                    "design_id": design_id,
                    "pattern_id": pid,
                    "created_at": _utc_iso(),
                },
            )
            _write_json(
                pat_dir / "simulation.data_dictionary",
                {
                    "design_name": dname,
                    "design_id": design_id,
                    "pattern_id": pid,
                    "pi_order": list(pattern_set.pi_order),
                    "po_order": list(pattern_set.po_order),
                    "chain_order": list(pattern_set.chain_order),
                },
            )
            _write_json(pat_dir / "patterns.json", pattern_set.to_dict())

        # 4) Optional logic_test_cores/<design>.logic_test_core/<design>.atpg_mode_<mode>/
        if flat_model is not None or faults:
            ltc_mode_dir = (
                self.output_dir
                / "logic_test_cores"
                / f"{dname}.logic_test_core"
                / f"{dname}.atpg_mode_{atpg_mode}"
            )
            self._prepare_target_container(
                ltc_mode_dir,
                design_name=dname,
                design_id=design_id,
                kind="logic_test_core",
                replace=replace,
            )
            _write_json(
                ltc_mode_dir / ".tsdb_info",
                {
                    "design_name": dname,
                    "design_id": design_id,
                    "atpg_mode": atpg_mode,
                    "created_at": _utc_iso(),
                },
            )
            _write_gz_json(ltc_mode_dir / f"{dname}.tcd.gz", tcd_payload)
            if flat_model is not None:
                _write_gz_json(ltc_mode_dir / f"{dname}.flat.gz", flat_model.to_dict())
            if faults:
                _write_gz_json(
                    ltc_mode_dir / f"{dname}.faults.gz", [f.to_dict() for f in faults]
                )
            if pattern_set is not None:
                _write_gz_json(ltc_mode_dir / f"{dname}.patdb", pattern_set.to_dict())

        return TsdbContainerInfo(
            kind="dft_inserted_design",
            design_name=dname,
            design_id=design_id,
            path=dft_dir,
            context=context,
            created_at=tsdb_info["created_at"],
            files=tuple(sorted(f.name for f in dft_dir.iterdir() if f.is_file())),
            metadata=tsdb_info,
        )

    # ------------------------------------------------------------------
    # Multi-Pass Design Read Handoff (read_design)
    # ------------------------------------------------------------------

    def read_design(
        self,
        design_name: str,
        *,
        design_id: str | None = None,
        cell_registry: CellLibraryRegistry | None = None,
        elaborator: DesignElaborationManager | None = None,
        no_rtl: bool = False,
        atpg_mode: str | None = None,
    ) -> TsdbReadDesignResult:
        """Load a TSDB-stored design, TCD scan modes, flat model, faults, and patterns."""
        candidates = self.get_tsdb_info(
            design_name=design_name,
            design_id=design_id,
            kind="dft_inserted_design",
        )
        if not candidates:
            id_hint = f" (design_id={design_id})" if design_id else ""
            raise TsdbError(
                f"TSDB container not found for design '{design_name}'{id_hint}.",
                code="TSDB-404",
            )

        # Duplicate-container conflict detection across multiple TSDB roots for same (design, id)
        if design_id is not None and len(candidates) > 1:
            paths = ", ".join(str(c.path) for c in candidates)
            raise TsdbError(
                f"Duplicate TSDB containers found for '{design_name}' id='{design_id}': {paths}",
                code="TSDB-002",
            )
        if design_id is None and len(candidates) > 1:
            distinct_ids = {(c.design_name, c.design_id) for c in candidates}
            if len(distinct_ids) != len(candidates):
                paths = ", ".join(str(c.path) for c in candidates)
                raise TsdbError(
                    f"Ambiguous duplicate TSDB containers found for '{design_name}': {paths}",
                    code="TSDB-002",
                )
            # Pick deterministic latest by folder order when multiple distinct IDs exist
            candidates.sort(key=lambda c: (c.created_at, str(c.path)))
        chosen = candidates[-1]
        cdir = chosen.path
        meta = dict(chosen.metadata) or self._read_tsdb_info_file(cdir)

        vg_candidates = sorted(cdir.glob("*.vg"))
        if not vg_candidates:
            raise TsdbError(
                f"No compiled .vg netlist found inside TSDB container '{cdir}'.",
                code="TSDB-404",
            )
        vg_path = vg_candidates[0]

        mgr = elaborator or DesignElaborationManager(
            cell_registry=cell_registry or CellLibraryRegistry()
        )
        mgr.read_verilog([str(vg_path)], format_name="v")
        design_ir = mgr.set_current_design(design_name)

        # Restore scan_modes from canonical Ch. 11 .tcd (with JSON fallback) or .tsdb_info
        scan_modes: dict[str, ScanMode] = {}
        tcd_candidates = sorted(cdir.glob("*.tcd"))
        raw_modes: Mapping[str, Any] = {}
        if tcd_candidates:
            tcd_txt = tcd_candidates[0].read_text(encoding="utf-8")
            try:
                tcd_data = json.loads(tcd_txt)
                raw_modes = tcd_data.get("scan_modes", {})
            except json.JSONDecodeError:
                tcd_mgr = TcdManager()
                cores = tcd_mgr.read_core_descriptions(tcd_candidates[0])
                if cores and (cores[0].scan_modes or cores[0].ungrouped_chains):
                    bundle = import_scan_mode_from_tcd(cores[0])
                    scan_modes.update(bundle.scan_modes)
                    if bundle.clocks:
                        design_ir.attributes.setdefault("clocks", {}).update(bundle.clocks)
                    if bundle.dft_signals:
                        design_ir.attributes.setdefault("dft_signals", {}).update(bundle.dft_signals)
                    if bundle.procedures:
                        design_ir.attributes["tcd_procedures"] = dict(bundle.procedures)
        if not scan_modes:
            if not raw_modes:
                raw_modes = meta.get("scan_modes", {})
            for mname, sm_raw in raw_modes.items():
                scan_modes[mname] = ScanMode.from_dict(sm_raw)

        # Restore logic_test_core artifacts (.flat.gz, .faults.gz, .patdb) if present
        flat_model: FlatModel | None = None
        faults: list[Fault] = []
        pattern_set: PatternSet | None = None
        ltc_items = self.get_tsdb_info(
            design_name=design_name,
            kind="logic_test_core",
        )
        if atpg_mode:
            ltc_items = [c for c in ltc_items if c.qualifier == atpg_mode]
        if ltc_items:
            ltc_dir = ltc_items[-1].path
            flat_p = ltc_dir / f"{design_name}.flat.gz"
            if flat_p.is_file():
                flat_model = FlatModel.from_dict(_read_gz_json(flat_p))
            fault_p = ltc_dir / f"{design_name}.faults.gz"
            if fault_p.is_file():
                faults = [Fault.from_dict(r) for r in _read_gz_json(fault_p)]
            patdb_p = ltc_dir / f"{design_name}.patdb"
            if patdb_p.is_file():
                pattern_set = PatternSet.from_dict(_read_gz_json(patdb_p))

        return TsdbReadDesignResult(
            design=design_ir,
            design_id=chosen.design_id,
            container_path=cdir,
            vg_path=vg_path,
            scan_modes=scan_modes,
            flat_model=flat_model,
            faults=faults,
            pattern_set=pattern_set,
            tsdb_info=meta,
        )
