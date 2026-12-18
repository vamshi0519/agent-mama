"""Session, Design & Flat-Model Checkpointing Engine (Stage D, Phase 28).

Layer 1 module: imports Python stdlib, Layer 0 (``errors``), and sibling Layer 1
(``models``, ``attributes``) only. Implements ``write_flat_model``,
``read_flat_model``, ``write_design_checkpoint``, ``read_design_checkpoint``,
``restore_design``, and ``set_checkpointing_options`` with gzip compression
and SHA-256 integrity verification (Milestone M035).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_mama.core.attributes import AttributeRegistry
from agent_mama.core.models import (
    DesignIR,
    DrcViolation,
    Fault,
    FlatModel,
    PatternSet,
    ScanMode,
)
from agent_mama.errors import TsdbError


_FLAT_FORMAT_TAG = "agent_mama.flat_model.v1"
_CKPT_FORMAT_TAG = "agent_mama.design_checkpoint.v1"
_GZIP_MAGIC = b"\x1f\x8b"


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _compute_payload_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_envelope(
    path: Path,
    envelope: dict[str, Any],
    *,
    compress: bool,
    replace: bool,
) -> Path:
    if path.exists() and not replace:
        raise TsdbError(
            f"Checkpoint file already exists: '{path}'. Pass -replace to overwrite.",
            code="TSDB-001",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(envelope, indent=None if compress else 2).encode("utf-8")
    if compress:
        with gzip.open(path, "wb") as fh:
            fh.write(raw)
    else:
        path.write_bytes(raw)
    return path


def _read_envelope(
    path: Path,
    *,
    expected_format: str,
    verify_checksum: bool = True,
) -> dict[str, Any]:
    if not path.is_file():
        raise TsdbError(f"Checkpoint file not found: '{path}'.", code="TSDB-404")
    raw_bytes = path.read_bytes()
    try:
        if raw_bytes.startswith(_GZIP_MAGIC):
            raw_bytes = gzip.decompress(raw_bytes)
        env = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TsdbError(
            f"Corrupted checkpoint file '{path}': {exc}",
            code="TSDB-003",
        ) from exc

    if not isinstance(env, dict) or env.get("format") != expected_format:
        raise TsdbError(
            f"Invalid checkpoint format in '{path}'; expected '{expected_format}'.",
            code="TSDB-003",
        )
    if verify_checksum:
        expected_sha = str(env.get("sha256", ""))
        actual_sha = _compute_payload_sha256(env.get("payload"))
        if expected_sha != actual_sha:
            raise TsdbError(
                f"Checksum mismatch in checkpoint '{path}' (expected {expected_sha[:12]}, got {actual_sha[:12]}).",
                code="TSDB-003",
            )
    return env


@dataclass(frozen=True, slots=True)
class CheckpointingOptions:
    """Configuration options managed by ``set_checkpointing_options``."""

    enabled: bool = True
    compress: bool = True
    verify_checksum: bool = True
    auto_checkpoint_dir: Path | None = None
    checkpoint_on_mode_change: bool = False


@dataclass(frozen=True, slots=True)
class FlatModelCheckpointMetadata:
    """Integrity and dimensional summary stored with a flat-model checkpoint."""

    schema_version: str
    design_name: str
    gate_count: int
    pi_count: int
    po_count: int
    dff_count: int
    dlat_count: int
    has_topo_order: bool
    sha256: str
    created_at: str


@dataclass(slots=True)
class DesignCheckpointBundle:
    """Full restored design/session state returned by ``read_design_checkpoint``."""

    design: DesignIR | None
    flat_model: FlatModel | None = None
    scan_modes: dict[str, ScanMode] = field(default_factory=dict)
    faults: list[Fault] = field(default_factory=list)
    pattern_set: PatternSet | None = None
    drc_violations: list[DrcViolation] = field(default_factory=list)
    context_base: str = "dft"
    context_sub: str | None = None
    context_level: str = "default"
    system_mode: str = "setup"
    entered_analysis: bool = False
    has_fatal_drc_errors: bool = False
    attributes_payload: dict[str, Any] = field(default_factory=dict)
    sha256: str = ""
    created_at: str = ""


def write_flat_model(
    flat_model: FlatModel,
    path: str | Path,
    *,
    compress: bool = True,
    replace: bool = False,
) -> Path:
    """Serialize ``flat_model`` to a compressed/checksummed checkpoint file."""
    if len(flat_model.topo_order) != flat_model.gate_count and flat_model.gate_count > 0:
        flat_model.compute_topo_order()
    payload = flat_model.to_dict()
    sha = _compute_payload_sha256(payload)
    meta = {
        "schema_version": "1.0",
        "design_name": flat_model.design_name,
        "gate_count": flat_model.gate_count,
        "pi_count": len(flat_model.pi_ids),
        "po_count": len(flat_model.po_ids),
        "dff_count": len(flat_model.dff_ids),
        "dlat_count": len(flat_model.dlat_ids),
        "has_topo_order": len(flat_model.topo_order) == flat_model.gate_count,
        "sha256": sha,
        "created_at": _utc_iso(),
    }
    envelope = {
        "format": _FLAT_FORMAT_TAG,
        "sha256": sha,
        "metadata": meta,
        "payload": payload,
    }
    return _write_envelope(Path(path), envelope, compress=compress, replace=replace)


def read_flat_model(
    path: str | Path,
    *,
    verify_checksum: bool = True,
) -> tuple[FlatModel, FlatModelCheckpointMetadata]:
    """Reload a persisted ``FlatModel`` without re-running flattening/DRC."""
    env = _read_envelope(
        Path(path),
        expected_format=_FLAT_FORMAT_TAG,
        verify_checksum=verify_checksum,
    )
    fm = FlatModel.from_dict(env["payload"])
    m = env.get("metadata", {})
    meta = FlatModelCheckpointMetadata(
        schema_version=str(m.get("schema_version", "1.0")),
        design_name=str(m.get("design_name", fm.design_name)),
        gate_count=int(m.get("gate_count", fm.gate_count)),
        pi_count=int(m.get("pi_count", len(fm.pi_ids))),
        po_count=int(m.get("po_count", len(fm.po_ids))),
        dff_count=int(m.get("dff_count", len(fm.dff_ids))),
        dlat_count=int(m.get("dlat_count", len(fm.dlat_ids))),
        has_topo_order=bool(m.get("has_topo_order", True)),
        sha256=str(env.get("sha256", "")),
        created_at=str(m.get("created_at", "")),
    )
    return fm, meta


def _export_attributes_payload(attributes: AttributeRegistry | None) -> dict[str, Any]:
    if attributes is None:
        return {}
    return {
        "definitions": [d.to_dict() for d in attributes._definitions.values()],
        "global_inheritance": attributes._global_inheritance.to_dict(),
        "attr_inheritance": [r.to_dict() for r in attributes._attr_inheritance.values()],
        "values": [
            {"object_kind": k[0], "full_name": k[1], "attrs": v}
            for k, v in sorted(attributes._values.items())
        ],
    }


def _import_attributes_payload(
    attributes: AttributeRegistry,
    raw: Mapping[str, Any],
) -> None:
    from agent_mama.core.attributes import AttributeDefinition, AttributeInheritanceRule

    attributes.clear()
    for d_raw in raw.get("definitions", ()):
        defn = AttributeDefinition.from_dict(d_raw)
        attributes._definitions[defn.name] = defn
    if "global_inheritance" in raw:
        attributes._global_inheritance = AttributeInheritanceRule.from_dict(
            raw["global_inheritance"]
        )
    for r_raw in raw.get("attr_inheritance", ()):
        rule = AttributeInheritanceRule.from_dict(r_raw)
        attributes._attr_inheritance[rule.attr_name] = rule
    for item in raw.get("values", ()):
        key = (str(item["object_kind"]), str(item["full_name"]))
        dst = attributes._values.setdefault(key, {})
        for aname, aval in item.get("attrs", {}).items():
            dst[str(aname)] = aval


def write_design_checkpoint(
    path: str | Path,
    *,
    design: DesignIR | None,
    flat_model: FlatModel | None = None,
    scan_modes: Mapping[str, ScanMode] | None = None,
    faults: Sequence[Fault] = (),
    pattern_set: PatternSet | None = None,
    drc_violations: Sequence[DrcViolation] = (),
    context_base: str = "dft",
    context_sub: str | None = None,
    context_level: str = "default",
    system_mode: str = "setup",
    entered_analysis: bool = False,
    has_fatal_drc_errors: bool = False,
    attributes: AttributeRegistry | None = None,
    compress: bool = True,
    replace: bool = False,
) -> Path:
    """Persist complete design/session state into a single checkpoint archive."""
    if flat_model is not None and len(flat_model.topo_order) != flat_model.gate_count and flat_model.gate_count > 0:
        flat_model.compute_topo_order()
    payload = {
        "design": design.to_dict() if design is not None else None,
        "flat_model": flat_model.to_dict() if flat_model is not None else None,
        "scan_modes": {k: v.to_dict() for k, v in (scan_modes or {}).items()},
        "faults": [f.to_dict() for f in faults],
        "pattern_set": pattern_set.to_dict() if pattern_set is not None else None,
        "drc_violations": [v.to_dict() for v in drc_violations],
        "session_state": {
            "context_base": context_base,
            "context_sub": context_sub,
            "context_level": context_level,
            "system_mode": system_mode,
            "entered_analysis": bool(entered_analysis or (flat_model is not None)),
            "has_fatal_drc_errors": bool(has_fatal_drc_errors),
        },
        "attributes": _export_attributes_payload(attributes),
    }
    sha = _compute_payload_sha256(payload)
    envelope = {
        "format": _CKPT_FORMAT_TAG,
        "sha256": sha,
        "created_at": _utc_iso(),
        "payload": payload,
    }
    return _write_envelope(Path(path), envelope, compress=compress, replace=replace)


def read_design_checkpoint(
    path: str | Path,
    *,
    verify_checksum: bool = True,
    attributes: AttributeRegistry | None = None,
) -> DesignCheckpointBundle:
    """Reload a full session/design checkpoint archive cleanly."""
    env = _read_envelope(
        Path(path),
        expected_format=_CKPT_FORMAT_TAG,
        verify_checksum=verify_checksum,
    )
    payload = env["payload"]
    st = payload.get("session_state", {})
    raw_attr = payload.get("attributes", {})
    if attributes is not None and isinstance(raw_attr, Mapping) and raw_attr:
        _import_attributes_payload(attributes, raw_attr)

    return DesignCheckpointBundle(
        design=DesignIR.from_dict(payload["design"]) if payload.get("design") else None,
        flat_model=(
            FlatModel.from_dict(payload["flat_model"])
            if payload.get("flat_model")
            else None
        ),
        scan_modes={
            k: ScanMode.from_dict(v)
            for k, v in payload.get("scan_modes", {}).items()
        },
        faults=[Fault.from_dict(r) for r in payload.get("faults", ())],
        pattern_set=(
            PatternSet.from_dict(payload["pattern_set"])
            if payload.get("pattern_set")
            else None
        ),
        drc_violations=[
            DrcViolation.from_dict(v) for v in payload.get("drc_violations", ())
        ],
        context_base=str(st.get("context_base", "dft")),
        context_sub=st.get("context_sub"),
        context_level=str(st.get("context_level", "default")),
        system_mode=str(st.get("system_mode", "setup")),
        entered_analysis=bool(st.get("entered_analysis", False)),
        has_fatal_drc_errors=bool(st.get("has_fatal_drc_errors", False)),
        attributes_payload=dict(raw_attr) if isinstance(raw_attr, Mapping) else {},
        sha256=str(env.get("sha256", "")),
        created_at=str(env.get("created_at", "")),
    )


class CheckpointManager:
    """Stateful helper tracking ``set_checkpointing_options`` and reload metrics."""

    def __init__(self) -> None:
        self.options = CheckpointingOptions()
        self.last_reloaded_flat_path: Path | None = None
        self.last_restored_checkpoint: Path | None = None

    def set_options(
        self,
        *,
        enabled: bool | None = None,
        compress: bool | None = None,
        verify_checksum: bool | None = None,
        auto_checkpoint_dir: str | Path | None = None,
        checkpoint_on_mode_change: bool | None = None,
    ) -> CheckpointingOptions:
        self.options = CheckpointingOptions(
            enabled=self.options.enabled if enabled is None else bool(enabled),
            compress=self.options.compress if compress is None else bool(compress),
            verify_checksum=(
                self.options.verify_checksum
                if verify_checksum is None
                else bool(verify_checksum)
            ),
            auto_checkpoint_dir=(
                Path(auto_checkpoint_dir)
                if auto_checkpoint_dir is not None
                else self.options.auto_checkpoint_dir
            ),
            checkpoint_on_mode_change=(
                self.options.checkpoint_on_mode_change
                if checkpoint_on_mode_change is None
                else bool(checkpoint_on_mode_change)
            ),
        )
        return self.options
