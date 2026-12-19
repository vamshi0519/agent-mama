"""Dynamic Attribute Registry & Ch. 9 Inheritance Engine (Stage D, Phase 25).

Layer 1 module: imports Python stdlib, Layer 0 (``errors``), and sibling Layer 1
(``models``, ``library_parser``) only. Implements Tessent typed attribute
registration, inheritance across ``design -> module -> instance -> pin`` and
``instance -> scan_element``, validation, reporting, and persistence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import CellDef, DesignIR, Instance, ModuleDef, Net, PinDef, Port
from agent_mama.errors import TessentCommandError


VALID_ATTR_VALUE_TYPES = frozenset({"string", "bool", "int", "float", "list", "enum", "any"})
VALID_OVERRIDE_POLICIES = frozenset({"local_wins", "inherited", "append"})
VALID_OBJECT_TYPES = frozenset(
    {
        "design",
        "module",
        "instance",
        "pin",
        "port",
        "net",
        "gate_pin",
        "clock",
        "scan_element",
        "dft_signal",
        "lib_cell",
    }
)


@dataclass(frozen=True, slots=True)
class AttributeInheritanceRule:
    """Ch. 9 attribute inheritance configuration."""

    attr_name: str  # "*" or specific attribute name
    enabled: bool = True
    override_policy: str = "local_wins"
    chain: tuple[str, ...] = ("pin", "scan_element", "instance", "module", "lib_cell", "design")

    def __post_init__(self) -> None:
        if self.override_policy not in VALID_OVERRIDE_POLICIES:
            raise TessentCommandError(
                f"Invalid inheritance override_policy '{self.override_policy}'. "
                f"Allowed: {sorted(VALID_OVERRIDE_POLICIES)}.",
                code="CMD-015",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "attr_name": self.attr_name,
            "enabled": self.enabled,
            "override_policy": self.override_policy,
            "chain": list(self.chain),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AttributeInheritanceRule:
        return cls(
            attr_name=str(raw["attr_name"]),
            enabled=bool(raw.get("enabled", True)),
            override_policy=str(raw.get("override_policy", "local_wins")),
            chain=tuple(str(x) for x in raw.get("chain", ("pin", "scan_element", "instance", "module", "lib_cell", "design"))),
        )


@dataclass(frozen=True, slots=True)
class AttributeDefinition:
    """Registered dynamic attribute schema definition."""

    name: str
    object_types: tuple[str, ...] = ("*",)
    value_type: str = "string"
    default: Any = None
    enum_values: tuple[str, ...] = ()
    inherit: bool = True
    description: str = ""

    def __post_init__(self) -> None:
        if self.value_type not in VALID_ATTR_VALUE_TYPES:
            raise TessentCommandError(
                f"Invalid attribute value_type '{self.value_type}' for '{self.name}'.",
                code="CMD-015",
            )
        for ot in self.object_types:
            if ot != "*" and ot not in VALID_OBJECT_TYPES:
                raise TessentCommandError(
                    f"Invalid object_type '{ot}' for attribute '{self.name}'.",
                    code="CMD-015",
                )

    def supports_object_type(self, object_kind: str) -> bool:
        return "*" in self.object_types or object_kind in self.object_types

    def coerce(self, value: Any) -> Any:
        vt = self.value_type
        if vt == "any":
            return value
        if vt == "string":
            return str(value)
        if vt == "bool":
            if isinstance(value, bool):
                return value
            low = str(value).strip().lower()
            if low in ("true", "1", "on", "yes"):
                return True
            if low in ("false", "0", "off", "no"):
                return False
            raise TessentCommandError(
                f"Invalid boolean value '{value}' for attribute '{self.name}'.",
                code="CMD-015",
            )
        if vt == "int":
            try:
                if isinstance(value, bool):
                    raise ValueError("bool is not int")
                return int(value, 0) if isinstance(value, str) else int(value)
            except (TypeError, ValueError) as exc:
                raise TessentCommandError(
                    f"Expected integer value for attribute '{self.name}', got '{value}'.",
                    code="CMD-015",
                ) from exc
        if vt == "float":
            try:
                if isinstance(value, bool):
                    raise ValueError("bool is not float")
                return float(value)
            except (TypeError, ValueError) as exc:
                raise TessentCommandError(
                    f"Expected float value for attribute '{self.name}', got '{value}'.",
                    code="CMD-015",
                ) from exc
        if vt == "list":
            if isinstance(value, (list, tuple)):
                return list(value)
            raw = str(value).strip()
            return raw.split() if raw else []
        if vt == "enum":
            s = str(value).strip()
            if s in self.enum_values:
                return s
            low = s.lower()
            for ev in self.enum_values:
                if ev.lower() == low:
                    return ev
            raise TessentCommandError(
                f"Invalid value '{value}' for enum attribute '{self.name}'. Allowed: {', '.join(self.enum_values)}.",
                code="CMD-015",
            )
        return value

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "object_types": list(self.object_types),
            "value_type": self.value_type,
            "default": self.default,
            "enum_values": list(self.enum_values),
            "inherit": self.inherit,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AttributeDefinition:
        return cls(
            name=str(raw["name"]),
            object_types=tuple(str(x) for x in raw.get("object_types", ("*",))),
            value_type=str(raw.get("value_type", "string")),
            default=raw.get("default"),
            enum_values=tuple(str(x) for x in raw.get("enum_values", ())),
            inherit=bool(raw.get("inherit", True)),
            description=str(raw.get("description", "")),
        )


def _read_target_attr(target: Any, attr_name: str) -> tuple[bool, Any]:
    if target is None:
        return False, None
    if isinstance(target, dict):
        if attr_name in target:
            return True, target[attr_name]
        return False, None
    attrs = getattr(target, "attributes", None)
    if isinstance(attrs, dict) and attr_name in attrs:
        return True, attrs[attr_name]
    if isinstance(attrs, tuple):
        ad = dict(attrs)
        if attr_name in ad:
            return True, ad[attr_name]
    if attr_name == "dont_touch" and hasattr(target, "dont_touch"):
        val = getattr(target, "dont_touch")
        if val:
            return True, True
    return False, None


def _write_target_attr(target: Any, attr_name: str, value: Any) -> None:
    if target is None:
        return
    if isinstance(target, dict):
        target[attr_name] = value
        return
    if isinstance(target, (DesignIR, ModuleDef, Instance, Net)):
        target.attributes[attr_name] = value
        if attr_name == "dont_touch" and isinstance(target, Instance):
            target.dont_touch = bool(value)
    elif isinstance(target, Port):
        d = dict(target.attributes)
        d[attr_name] = value
        object.__setattr__(target, "attributes", tuple(sorted(d.items())))


def _delete_target_attr(target: Any, attr_name: str) -> None:
    if target is None:
        return
    if isinstance(target, dict):
        target.pop(attr_name, None)
        return
    if isinstance(target, (DesignIR, ModuleDef, Instance, Net)):
        target.attributes.pop(attr_name, None)
        if attr_name == "dont_touch" and isinstance(target, Instance):
            target.dont_touch = False
    elif isinstance(target, Port):
        d = dict(target.attributes)
        d.pop(attr_name, None)
        object.__setattr__(target, "attributes", tuple(sorted(d.items())))


def resolve_object_parent_chain(
    design: DesignIR | None,
    cell_registry: CellLibraryRegistry | None,
    object_kind: str,
    full_name: str,
    *,
    target: Any = None,
    builtin_attrs: dict[str, Any] | None = None,
) -> list[tuple[str, str, Any]]:
    """Compute Ch. 9 ancestor chain ``[(kind, full_name, ir_target), ...]`` from nearest to root."""
    chain: list[tuple[str, str, Any]] = []
    b_attrs = builtin_attrs or {}
    if design is None:
        return chain

    def _find_inst(hier_path: str) -> tuple[ModuleDef | None, Instance | None]:
        parts = [p for p in hier_path.split("/") if p]
        if not parts:
            return None, None
        cur_mod: ModuleDef | None = design.modules.get(design.top_module)
        for seg in parts[:-1]:
            if cur_mod is None or seg not in cur_mod.instances:
                return None, None
            inst = cur_mod.instances[seg]
            cur_mod = design.modules.get(inst.cell_or_module)
        if cur_mod is not None and parts[-1] in cur_mod.instances:
            return cur_mod, cur_mod.instances[parts[-1]]
        return cur_mod, None

    def _append_hier_chain(inst_path: str, *, include_self_inst: bool) -> None:
        parent_mod, inst_obj = _find_inst(inst_path)
        if include_self_inst:
            chain.append(("instance", inst_path, inst_obj))
        eff_inst = inst_obj if inst_obj is not None else (target if include_self_inst else None)
        if isinstance(eff_inst, Instance) and cell_registry is not None:
            cell = cell_registry.get_cell(eff_inst.cell_or_module)
            if cell is not None:
                chain.append(("lib_cell", f"{cell.library}/{cell.name}", cell))
        if parent_mod is not None:
            chain.append(("module", parent_mod.name, parent_mod))
        anc = inst_path.rpartition("/")[0]
        while anc:
            anc_pmod, anc_inst = _find_inst(anc)
            chain.append(("instance", anc, anc_inst))
            if anc_pmod is not None:
                chain.append(("module", anc_pmod.name, anc_pmod))
            anc = anc.rpartition("/")[0]

    if object_kind == "pin":
        inst_path = b_attrs.get("instance_name") or full_name.rpartition("/")[0]
        if inst_path:
            _append_hier_chain(inst_path, include_self_inst=True)

    elif object_kind == "scan_element":
        inst_path = b_attrs.get("hier_instance") or full_name
        _append_hier_chain(inst_path, include_self_inst=True)

    elif object_kind == "instance":
        _append_hier_chain(full_name, include_self_inst=False)

    elif object_kind in ("port", "net"):
        mod_name = b_attrs.get("module_name") or b_attrs.get("parent_module")
        prefix = full_name.rpartition("/")[0]
        if prefix:
            _, inst_obj = _find_inst(prefix)
            chain.append(("instance", prefix, inst_obj))
            if not mod_name and isinstance(inst_obj, Instance):
                mod_name = inst_obj.cell_or_module
        if mod_name and mod_name in design.modules:
            chain.append(("module", mod_name, design.modules[mod_name]))
        elif design.top_module in design.modules:
            chain.append(("module", design.top_module, design.modules[design.top_module]))

    if object_kind != "design":
        chain.append(("design", design.top_module, design))

    return chain


class AttributeRegistry:
    """Manages attribute schemas, assignments, inheritance rules, and serialization."""

    def __init__(self) -> None:
        self._definitions: dict[str, AttributeDefinition] = {}
        # Map (object_kind, full_name) -> {attr_name: value}
        self._values: dict[tuple[str, str], dict[str, Any]] = {}
        # Global + per-attribute Ch. 9 inheritance policies
        self._global_inheritance = AttributeInheritanceRule(attr_name="*")
        self._attr_inheritance: dict[str, AttributeInheritanceRule] = {}

        # Pre-register standard Tessent built-in inheritable attributes
        self.register_attribute(
            "dont_touch",
            object_types=("design", "module", "instance", "net", "pin", "scan_element"),
            value_type="bool",
            default=False,
            inherit=True,
            description="Prevent netlist optimization, buffering, or scan replacement.",
        )
        self.register_attribute(
            "power_domain",
            object_types=("design", "module", "instance", "scan_element", "port", "pin"),
            value_type="string",
            inherit=True,
            description="Target UPF/CPF power domain name.",
        )
        self.register_attribute(
            "power_domain_name",
            object_types=("design", "module", "instance", "net", "scan_element", "port", "pin"),
            value_type="string",
            inherit=True,
            description="Resolved UPF/CPF power domain name.",
        )
        self.register_attribute(
            "power_domain_island",
            object_types=("design", "module", "instance", "net", "scan_element", "port", "pin"),
            value_type="string",
            inherit=True,
            description="Resolved UPF/CPF voltage supply island name.",
        )

    def clear(self) -> None:
        self._values.clear()

    def register_attribute(
        self,
        name: str,
        *,
        object_types: Sequence[str] = ("*",),
        value_type: str = "string",
        default: Any = None,
        enum_values: Sequence[str] = (),
        inherit: bool = True,
        description: str = "",
        replace: bool = True,
    ) -> AttributeDefinition:
        key = name.strip()
        if not key:
            raise TessentCommandError("Attribute name cannot be empty.", code="CMD-015")
        if key in self._definitions and not replace:
            raise TessentCommandError(f"Attribute '{key}' is already registered.", code="CMD-015")
        defn = AttributeDefinition(
            name=key,
            object_types=tuple(str(t).strip().lower() for t in object_types) or ("*",),
            value_type=value_type.strip().lower(),
            default=default,
            enum_values=tuple(str(e) for e in enum_values),
            inherit=inherit,
            description=description,
        )
        if defn.default is not None:
            defn = AttributeDefinition(
                name=defn.name,
                object_types=defn.object_types,
                value_type=defn.value_type,
                default=defn.coerce(defn.default),
                enum_values=defn.enum_values,
                inherit=defn.inherit,
                description=defn.description,
            )
        self._definitions[key] = defn
        return defn

    def get_registered_attributes(
        self,
        pattern: str | None = None,
        *,
        object_type: str | None = None,
    ) -> list[AttributeDefinition]:
        out: list[AttributeDefinition] = []
        for defn in sorted(self._definitions.values(), key=lambda d: d.name):
            if pattern and not fnmatchcase(defn.name, pattern):
                continue
            if object_type and not defn.supports_object_type(object_type):
                continue
            out.append(defn)
        return out

    def set_attribute_inheritance(
        self,
        attr_name: str = "*",
        *,
        enabled: bool = True,
        override_policy: str = "local_wins",
    ) -> AttributeInheritanceRule:
        rule = AttributeInheritanceRule(
            attr_name=attr_name.strip() or "*",
            enabled=enabled,
            override_policy=override_policy,
        )
        if rule.attr_name == "*":
            self._global_inheritance = rule
        else:
            self._attr_inheritance[rule.attr_name] = rule
        return rule

    def get_attribute_inheritance(self, attr_name: str = "*") -> AttributeInheritanceRule:
        if attr_name != "*" and attr_name in self._attr_inheritance:
            return self._attr_inheritance[attr_name]
        return self._global_inheritance

    def check_attribute_value(
        self,
        attr_name: str,
        value: Any,
        *,
        object_type: str | None = None,
    ) -> Any:
        defn = self._definitions.get(attr_name)
        if defn is None:
            return value
        if object_type is not None and not defn.supports_object_type(object_type):
            raise TessentCommandError(
                f"Attribute '{attr_name}' is not valid on object type '{object_type}'. "
                f"Allowed: {', '.join(defn.object_types)}.",
                code="CMD-015",
            )
        return defn.coerce(value)

    def set_value(
        self,
        object_kind: str,
        full_name: str,
        attr_name: str,
        value: Any,
        *,
        target: Any = None,
    ) -> Any:
        coerced = self.check_attribute_value(attr_name, value, object_type=object_kind)
        self._values.setdefault((object_kind, full_name), {})[attr_name] = coerced
        _write_target_attr(target, attr_name, coerced)
        return coerced

    def reset_value(
        self,
        object_kind: str,
        full_name: str,
        attr_name: str,
        *,
        target: Any = None,
    ) -> None:
        key = (object_kind, full_name)
        if key in self._values:
            self._values[key].pop(attr_name, None)
            if not self._values[key]:
                del self._values[key]
        _delete_target_attr(target, attr_name)

    def delete_attribute(self, attr_name: str, *, objects: Iterable[tuple[str, str, Any]] | None = None) -> None:
        if objects is None:
            for key in list(self._values.keys()):
                self._values[key].pop(attr_name, None)
                if not self._values[key]:
                    del self._values[key]
            self._definitions.pop(attr_name, None)
            return
        for okind, fname, target in objects:
            self.reset_value(okind, fname, attr_name, target=target)

    def copy_attributes(
        self,
        src: tuple[str, str, Any],
        dst: tuple[str, str, Any],
        *,
        attr_names: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        skind, sname, starget = src
        dkind, dname, dtarget = dst
        combined = dict(_read_target_dict(starget))
        combined.update(self._values.get((skind, sname), {}))
        copied: dict[str, Any] = {}
        for k, v in combined.items():
            if attr_names and k not in attr_names:
                continue
            self.set_value(dkind, dname, k, v, target=dtarget)
            copied[k] = v
        return copied

    def lookup_value(
        self,
        object_kind: str,
        full_name: str,
        attr_name: str,
        *,
        target: Any = None,
        parent_chain: Sequence[tuple[str, str, Any]] = (),
        include_inherited: bool = True,
    ) -> tuple[bool, Any]:
        """Resolve an attribute with Ch. 9 inheritance and policy precedence."""
        rule = self.get_attribute_inheritance(attr_name)
        defn = self._definitions.get(attr_name)
        inherit_enabled = include_inherited and rule.enabled and (defn.inherit if defn else True)

        def _direct(kind: str, fname: str, tgt: Any) -> tuple[bool, Any]:
            if (kind, fname) in self._values and attr_name in self._values[(kind, fname)]:
                return True, self._values[(kind, fname)][attr_name]
            return _read_target_attr(tgt, attr_name)

        candidates: list[tuple[bool, Any]] = [_direct(object_kind, full_name, target)]
        if inherit_enabled:
            for p_kind, p_name, p_tgt in parent_chain:
                candidates.append(_direct(p_kind, p_name, p_tgt))

        if rule.override_policy == "inherited" and len(candidates) > 1:
            # Ancestor furthest from leaf wins if set; fallback to nearer / local
            for found, val in reversed(candidates[1:]):
                if found:
                    return True, val
            return candidates[0]

        if rule.override_policy == "append":
            collected: list[Any] = []
            for found, val in reversed(candidates):
                if found:
                    if isinstance(val, list):
                        collected.extend(val)
                    else:
                        collected.append(val)
            if collected:
                return True, collected
            return False, None

        # Default: 'local_wins'
        for found, val in candidates:
            if found:
                return True, val

        if defn is not None and defn.default is not None and defn.supports_object_type(object_kind):
            return True, defn.default
        return False, None

    def get_attributed_objects(
        self,
        *,
        attr_name: str | None = None,
        object_kind: str | None = None,
    ) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for (okind, fname), mapping in sorted(self._values.items()):
            if object_kind and okind != object_kind:
                continue
            if attr_name and attr_name not in mapping:
                continue
            if mapping:
                out.append((okind, fname))
        return out

    def rename_object_key(self, object_kind: str, old_full_name: str, new_full_name: str) -> None:
        old_key = (object_kind, old_full_name)
        if old_key in self._values:
            self._values[(object_kind, new_full_name)] = self._values.pop(old_key)

    def remove_object_key(self, object_kind: str, full_name: str) -> None:
        self._values.pop((object_kind, full_name), None)

    def report_attributes(
        self,
        *,
        pattern: str | None = None,
        object_kind: str | None = None,
    ) -> str:
        lines: list[str] = ["// Registered Attributes:"]
        for d in self.get_registered_attributes(pattern=pattern, object_type=object_kind):
            lines.append(
                f"//   {d.name} ({d.value_type}, types={','.join(d.object_types)}, "
                f"inherit={'on' if d.inherit else 'off'}, default={d.default!r})"
            )
        assigned = self.get_attributed_objects(attr_name=pattern if (pattern and "*" not in pattern and "?" not in pattern) else None, object_kind=object_kind)
        if assigned:
            lines.append("// Assigned Attribute Values:")
            for okind, fname in assigned:
                vals = self._values[(okind, fname)]
                pairs = ", ".join(
                    f"{k}={v!r}"
                    for k, v in sorted(vals.items())
                    if not pattern or fnmatchcase(k, pattern)
                )
                if pairs:
                    lines.append(f"//   [{okind}] {fname}: {pairs}")
        return "\n".join(lines)

    def write_attributes(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "definitions": [d.to_dict() for d in self._definitions.values()],
            "global_inheritance": self._global_inheritance.to_dict(),
            "attr_inheritance": [r.to_dict() for r in self._attr_inheritance.values()],
            "values": [
                {"object_kind": k[0], "full_name": k[1], "attrs": v}
                for k, v in sorted(self._values.items())
            ],
        }
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return p

    def read_attributes(self, path: str | Path) -> int:
        p = Path(path)
        if not p.is_file():
            raise TessentCommandError(f"Attribute file not found: {p}", code="CMD-404")
        raw = json.loads(p.read_text(encoding="utf-8"))
        for d_raw in raw.get("definitions", ()):
            defn = AttributeDefinition.from_dict(d_raw)
            self._definitions[defn.name] = defn
        if "global_inheritance" in raw:
            self._global_inheritance = AttributeInheritanceRule.from_dict(raw["global_inheritance"])
        for r_raw in raw.get("attr_inheritance", ()):
            rule = AttributeInheritanceRule.from_dict(r_raw)
            self._attr_inheritance[rule.attr_name] = rule
        count = 0
        for item in raw.get("values", ()):
            key = (str(item["object_kind"]), str(item["full_name"]))
            dst = self._values.setdefault(key, {})
            for aname, aval in item.get("attrs", {}).items():
                dst[str(aname)] = aval
                count += 1
        return count


def _read_target_dict(target: Any) -> dict[str, Any]:
    if target is None:
        return {}
    if isinstance(target, dict):
        return target
    attrs = getattr(target, "attributes", None)
    if isinstance(attrs, dict):
        return attrs
    if isinstance(attrs, tuple):
        return dict(attrs)
    return {}
