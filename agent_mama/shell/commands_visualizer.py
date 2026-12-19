"""Layer-3 Tessent Visualizer State Controller & Shell Command Bridge (Phase 77, M099).

Strictly **Layer 3** (``agent_mama/shell/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), Layer 2 (``dft``),
and sibling ``agent_mama.shell`` helpers. Never imports ``agent_mama.ui`` or
``agent_mama.agents``. Layer-5 UI HTTP/WebSocket transport injects itself via
``VisualizerBridge.server_adapter`` cleanly.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
import html as html_mod
import json
from pathlib import Path
import re
import threading
from typing import Any, Callable, Mapping, Sequence

from agent_mama.errors import TessentCommandError
from agent_mama.knowledge import CommandSpec, SwitchSpec, compute_min_prefixes


# Canonical 13 Tessent Visualizer panes (Phase 77 / 78)
VISUALIZER_WINDOWS: tuple[str, ...] = (
    "instance_browser",
    "library_browser",
    "drc_browser",
    "flat_schematic",
    "hierarchical_schematic",
    "hdl_viewer",
    "wave_generator",
    "pin_data",
    "diagnosis_reports",
    "transcript",
    "search_instances",
    "search_pins",
    "search_gate_pins",
)

VALID_THEMES: tuple[str, ...] = ("dark", "light", "high-contrast")
VALID_GATE_LEVELS: tuple[str, ...] = ("design", "primitive")
VALID_SYMBOL_STYLES: tuple[str, ...] = ("ieee", "compact")


@dataclass(slots=True)
class VisualizerPreferences:
    """User-configurable Visualizer workspace theme & schematic preferences."""

    theme: str = "dark"
    font_size: int = 12
    grid_snap: bool = True
    symbol_style: str = "ieee"
    gate_level: str = "primitive"
    defer_schematic_updates: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class VisualizerSelection:
    """Shared cross-probing object selection synchronized across Visualizer panes."""

    instances: list[str] = field(default_factory=list)
    pins: list[str] = field(default_factory=list)
    nets: list[str] = field(default_factory=list)
    active_rule_id: str | None = None

    def clear(self) -> None:
        self.instances.clear()
        self.pins.clear()
        self.nets.clear()
        self.active_rule_id = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_visualizer_snapshot(dispatcher: Any) -> dict[str, Any]:
    """Build a JSON-serializable snapshot of live ``dispatcher`` session state."""
    sess = dispatcher.session
    design = sess.design
    fm = sess.flat_model

    design_info: dict[str, Any] = {
        "loaded": design is not None,
        "name": design.top_module if design is not None else None,
        "modules": sorted(design.modules.keys()) if design is not None else [],
        "instance_count": len(design.get_top_module().instances) if design is not None else 0,
        "port_count": len(design.get_top_module().ports) if design is not None else 0,
        "flattened_gates": len(fm.gates) if fm is not None else 0,
    }

    cell_lib = getattr(dispatcher, "cell_registry", None)
    raw_cells = list(cell_lib.list_cells()) if hasattr(cell_lib, "list_cells") else []
    cells_list = sorted(getattr(c, "name", str(c)) for c in raw_cells)
    library_details = [
        {
            "name": getattr(c, "name", str(c)),
            "library": getattr(c, "library", "default"),
            "role": c.role.value if hasattr(getattr(c, "role", None), "value") else str(getattr(c, "role", "unknown")),
            "is_sequential": bool(getattr(c, "is_sequential", False)),
            "is_scan": bool(getattr(c, "is_scan", False)),
            "scan_equiv": getattr(c, "scan_equiv", None),
            "pins": sorted(getattr(c, "pins", {}).keys()),
        }
        for c in sorted(raw_cells, key=lambda x: getattr(x, "name", str(x)))[:300]
    ]

    hierarchy_rows: list[dict[str, Any]] = []
    top_ports: list[dict[str, Any]] = []
    if design is not None and design.top_module in design.modules:
        top_m = design.get_top_module()
        top_ports = [
            {"name": p.name, "direction": p.direction.value if hasattr(p.direction, "value") else str(p.direction)}
            for p in top_m.ports.values()
        ]
        for hpath, inst, sub_m in design.iter_hierarchy():
            hierarchy_rows.append(
                {
                    "path": hpath,
                    "name": inst.name,
                    "cell": inst.cell_or_module,
                    "is_leaf": bool(inst.is_leaf_cell),
                    "is_scan": bool(inst.attributes.get("is_scan_cell") or "SDFF" in inst.cell_or_module.upper()),
                    "module": sub_m.name if sub_m is not None else inst.cell_or_module,
                    "pins": sorted(inst.connections.keys()),
                }
            )
            if len(hierarchy_rows) >= 500:
                break

    drc_rows = [
        {
            "occurrence_id": v.occurrence_id,
            "rule_id": v.rule_id,
            "family": v.family,
            "severity": v.severity.value if hasattr(v.severity, "value") else str(v.severity),
            "message": v.message,
            "hier_instance": v.hier_instance,
            "hier_pin": v.hier_pin,
            "waived": bool(v.waived),
        }
        for v in sess.drc_violations
    ]

    gr_opts = getattr(dispatcher, "gate_report_options", None)
    gate_report = (
        {
            "shift": gr_opts.show_shift_values,
            "capture": gr_opts.show_capture_values,
            "type": gr_opts.show_gate_type,
            "pin": gr_opts.show_hier_pin,
        }
        if gr_opts is not None
        else {}
    )

    bridge = getattr(dispatcher, "visualizer_bridge", None)
    viz_meta = bridge.status_dict() if bridge is not None else {}

    hdl_payload: dict[str, Any] = {
        "file": bridge.hdl_file if bridge is not None else None,
        "line": bridge.hdl_line if bridge is not None else 1,
        "content": bridge.hdl_content if bridge is not None else "",
    }
    if not hdl_payload["content"] and design is not None and design.top_module in design.modules:
        top_m = design.get_top_module()
        port_s = ", ".join(top_m.ports.keys())
        preview_lines = [f"module {top_m.name} ({port_s});"]
        for p in top_m.ports.values():
            preview_lines.append(f"  {p.direction.value} {p.name};")
        for inst in list(top_m.instances.values())[:60]:
            preview_lines.append(f"  {inst.cell_or_module} {inst.name} (...);")
        preview_lines.append("endmodule")
        hdl_payload["file"] = hdl_payload["file"] or f"{top_m.name}.v"
        hdl_payload["content"] = "\n".join(preview_lines)

    sim_res = getattr(dispatcher, "last_simulation_result", None)
    if sim_res is not None:
        last_sim = {
            "passed": bool(getattr(sim_res, "passed", False)),
            "mismatch_count": len(getattr(sim_res, "mismatches", ())),
            "mismatches": [
                str(m) for m in list(getattr(sim_res, "mismatches", ()))[:50]
            ],
        }
    else:
        last_sim = None

    schematic_snap = _build_schematic_snapshot(dispatcher, bridge)
    waveform_snap = _build_waveform_snapshot(dispatcher)
    return {
        "revision": bridge.revision if bridge is not None else 0,
        "context": sess.context.full_display,
        "mode": sess.system_mode.value if hasattr(sess.system_mode, "value") else str(sess.system_mode),
        "design": design_info,
        "hierarchy": {"nodes": hierarchy_rows, "top_ports": top_ports},
        "library": {"cell_count": len(cells_list), "cells": cells_list[:200], "details": library_details},
        "drc": {
            "total": len(drc_rows),
            "violations": drc_rows[:500],
        },
        "scan_modes": sorted(sess.scan_modes.keys()),
        "fault_count": len(sess.faults),
        "has_pattern_set": sess.pattern_set is not None,
        "last_simulation": last_sim,
        "pin_data": bridge.last_pin_data if bridge is not None else None,
        "hdl": hdl_payload,
        "gate_report": gate_report,
        "schematic": schematic_snap,
        "waveform": waveform_snap,
        "transcript_tail": list(sess.transcript.history[-200:]),
        "visualizer": viz_meta,
    }


class VisualizerBridge:
    """Thread-safe Layer-3 Visualizer controller & pub-sub hub attached onto ``CommandDispatcher``."""

    def __init__(self, dispatcher: Any) -> None:
        self._dispatcher = dispatcher
        self._lock = threading.RLock()
        self.preferences = VisualizerPreferences()
        self.selection = VisualizerSelection()
        self.open_windows: list[str] = [
            "instance_browser",
            "drc_browser",
            "flat_schematic",
            "transcript",
        ]
        self.saved_layouts: dict[str, dict[str, Any]] = {}
        self.deferred_events: list[dict[str, Any]] = []
        self.revision: int = 0
        self.is_open: bool = False
        self.host: str = "127.0.0.1"
        self.port: int = 0
        self.url: str | None = None
        self.ws_url: str | None = None
        self.hdl_file: str | None = None
        self.hdl_line: int = 1
        self.hdl_content: str = ""
        self.last_pin_data: dict[str, Any] | None = None
        self.highlights: dict[str, int] = {}
        self.traced_connections: list[dict[str, Any]] = []
        self.traced_paths: list[dict[str, Any]] = []
        self.callouts: list[dict[str, Any]] = []
        self.collapsed_cones: set[int] = set()
        self.removed_objects: set[str] = set()
        self.dismissed_drc_callout_ids: set[str] = set()
        self.schematic_layout_options: dict[str, Any] = {
            "direction": "LR",
            "layer_spacing": 150,
            "node_spacing": 78,
            "orthogonal_routing": True,
            "zoom": 1.0,
            "pan_x": 0.0,
            "pan_y": 0.0,
        }
        self._callout_seq: int = 0

        # Optional Layer-5 transport callbacks injected by agent_mama.ui.server
        self.server_starter: Callable[[str, int], Mapping[str, Any]] | None = None
        self.server_stopper: Callable[[], None] | None = None
        self._subscribers: list[Callable[[str, dict[str, Any]], None]] = []

    def subscribe(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if fn not in self._subscribers:
                self._subscribers.append(fn)

    def unsubscribe(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if fn in self._subscribers:
                self._subscribers.remove(fn)

    def emit(self, method: str, params: dict[str, Any], *, deferrable: bool = False) -> None:
        with self._lock:
            if deferrable and self.preferences.defer_schematic_updates:
                self.deferred_events.append({"method": method, "params": params})
                return
            self.revision += 1
            payload = {**params, "revision": self.revision}
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(method, payload)
            except Exception:
                pass

    def notify_command_executed(self, command_name: str, argv: Sequence[str], result_text: str) -> None:
        """Broadcast live state update to Visualizer subscribers after CLI execution."""
        cmd_l = command_name.lower()
        is_sch_deferrable = cmd_l in ("set_gate_level", "set_gate_report")
        snap = build_visualizer_snapshot(self._dispatcher)
        self.emit(
            "state.updated",
            {
                "command": command_name,
                "argv": list(argv),
                "result_preview": result_text[:400],
                "snapshot": snap,
            },
            deferrable=is_sch_deferrable and self.preferences.defer_schematic_updates,
        )
        if cmd_l in (
            "load_waveform_vcd",
            "add_waveform_signals",
            "remove_waveform_signals",
            "set_waveform_radix",
            "add_waveform_cursor",
            "clear_waveform_cursors",
            "jump_waveform_time",
            "jump_waveform_mismatch",
            "read_patterns",
            "simulate_patterns",
            "run_testbench_simulations",
        ):
            self.emit("waveform.updated", {"command": command_name, "waveform": snap.get("waveform")})

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "is_open": self.is_open,
                "host": self.host,
                "port": self.port,
                "url": self.url,
                "ws_url": self.ws_url,
                "open_windows": list(self.open_windows),
                "available_windows": list(VISUALIZER_WINDOWS),
                "preferences": self.preferences.to_dict(),
                "selection": self.selection.to_dict(),
                "deferred_count": len(self.deferred_events),
                "revision": self.revision,
                "schematic_summary": {
                    "highlight_count": len(self.highlights),
                    "trace_count": len(self.traced_connections) + len(self.traced_paths),
                    "callout_count": len(self.callouts),
                    "collapsed_count": len(self.collapsed_cones),
                    "layout": dict(self.schematic_layout_options),
                },
            }


def _switch(
    name: str,
    *,
    positional: bool = False,
    required: bool = False,
    repeatable: bool = False,
    value_type: str = "string",
    enum_values: tuple[str, ...] = (),
    help_text: str = "",
) -> SwitchSpec:
    return SwitchSpec(
        name=name,
        positional=positional,
        required=required,
        repeatable=repeatable,
        min_prefix=name if positional else name,
        value_type=value_type,
        enum_values=enum_values,
        description=help_text,
    )


def _finalize_switch_prefixes(specs: Sequence[SwitchSpec]) -> tuple[SwitchSpec, ...]:
    named = [s.name for s in specs if not s.positional]
    min_map = compute_min_prefixes(named, min_len=2) if named else {}
    out: list[SwitchSpec] = []
    for s in specs:
        out.append(
            SwitchSpec(
                name=s.name,
                positional=s.positional,
                required=s.required,
                repeatable=s.repeatable,
                min_prefix=s.name if s.positional else min_map.get(s.name, s.name),
                value_type=s.value_type,
                enum_values=s.enum_values,
                description=s.description,
            )
        )
    return tuple(out)


def _norm_window_name(raw: str) -> str:
    w = raw.strip().lower().replace("-", "_")
    if w not in VISUALIZER_WINDOWS:
        raise TessentCommandError(
            f"Unknown Visualizer window '{raw}'. Valid panes: {', '.join(VISUALIZER_WINDOWS)}.",
            code="CMD-004",
        )
    return w


# =============================================================================
# Shell Handlers
# =============================================================================


def _h_open_visualizer(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.get("-theme"):
        th = str(parsed.get("-theme")).strip().lower()
        if th not in VALID_THEMES:
            raise TessentCommandError(f"Invalid Visualizer theme '{th}'.", code="CMD-005")
        b.preferences.theme = th

    disp_arg = parsed.get("-display")
    if disp_arg:
        tokens = [t.strip() for t in str(disp_arg).replace(",", " ").split() if t.strip()]
        if "all" in [t.lower() for t in tokens]:
            b.open_windows = list(VISUALIZER_WINDOWS)
        else:
            b.open_windows = [_norm_window_name(t) for t in tokens]

    req_host = str(parsed.get("-host") or b.host or "127.0.0.1")
    req_port = int(parsed.get("-port")) if parsed.get("-port") is not None else (b.port if b.port > 0 else 0)
    b.host = req_host

    if b.server_starter is not None:
        info = b.server_starter(req_host, req_port)
        b.host = str(info.get("host", req_host))
        b.port = int(info.get("port", req_port))
        b.url = str(info.get("url") or f"http://{b.host}:{b.port}/")
        b.ws_url = str(info.get("ws_url") or f"ws://{b.host}:{b.port}/ws")
    else:
        b.port = req_port
        b.url = f"http://{b.host}:{b.port}/" if b.port else None
        b.ws_url = f"ws://{b.host}:{b.port}/ws" if b.port else None

    b.is_open = True
    b.emit("visualizer.opened", {"status": b.status_dict()})
    msg = (
        f"// Note: open_visualizer active (url={b.url or 'in-process'}, "
        f"theme={b.preferences.theme}, windows={b.open_windows})."
    )
    dispatcher.session.transcript.log_note(msg)
    return json.dumps(b.status_dict(), indent=2) if parsed.flag("-json") else msg


def _h_close_visualizer(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if b.server_stopper is not None:
        b.server_stopper()
    b.is_open = False
    b.emit("visualizer.closed", {"is_open": False})
    msg = "// Note: close_visualizer closed interactive Tessent Visualizer session."
    dispatcher.session.transcript.log_note(msg)
    return msg


def _h_open_window(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    raw = parsed.get("-window") or parsed.get("window") or (parsed.positionals[0] if parsed.positionals else "")
    if not raw:
        raise TessentCommandError("open_visualizer_window requires a window name.", code="CMD-004")
    win = _norm_window_name(str(raw))
    if win not in b.open_windows:
        b.open_windows.append(win)
    b.emit("window.opened", {"window": win, "open_windows": list(b.open_windows)})
    return f"// Note: Opened Visualizer pane '{win}' (open={b.open_windows})."


def _h_close_window(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    raw = parsed.get("-window") or parsed.get("window") or (parsed.positionals[0] if parsed.positionals else "")
    if not raw:
        raise TessentCommandError("close_visualizer_window requires a window name.", code="CMD-004")
    win = _norm_window_name(str(raw))
    if win in b.open_windows:
        b.open_windows.remove(win)
    b.emit("window.closed", {"window": win, "open_windows": list(b.open_windows)})
    return f"// Note: Closed Visualizer pane '{win}' (open={b.open_windows})."


def _h_list_windows(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    data = [{"window": w, "open": w in b.open_windows} for w in VISUALIZER_WINDOWS]
    if parsed.flag("-json"):
        return json.dumps(data, indent=2)
    return "\n".join(f"{row['window']} : {'open' if row['open'] else 'closed'}" for row in data)


def _h_set_preferences(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.get("-theme"):
        th = str(parsed.get("-theme")).strip().lower()
        if th not in VALID_THEMES:
            raise TessentCommandError(f"Unsupported theme '{th}'; expected {VALID_THEMES}.", code="CMD-005")
        b.preferences.theme = th
    if parsed.get("-font_size") is not None:
        b.preferences.font_size = max(8, int(parsed.get("-font_size")))
    if parsed.get("-grid_snap") is not None:
        val = str(parsed.get("-grid_snap")).strip().lower()
        b.preferences.grid_snap = val in ("on", "true", "1", "yes")
    if parsed.get("-symbol_style"):
        st = str(parsed.get("-symbol_style")).strip().lower()
        if st not in VALID_SYMBOL_STYLES:
            raise TessentCommandError(f"Unsupported symbol_style '{st}'.", code="CMD-005")
        b.preferences.symbol_style = st
    b.emit("preferences.updated", {"preferences": b.preferences.to_dict()})
    return (
        f"// Note: set_visualizer_preferences (theme={b.preferences.theme}, "
        f"font_size={b.preferences.font_size}, symbol_style={b.preferences.symbol_style})."
    )


def _h_get_preferences(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.flag("-json"):
        return json.dumps(b.preferences.to_dict(), indent=2)
    return json.dumps(b.preferences.to_dict(), indent=2)


def _h_get_status(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    return json.dumps(b.status_dict(), indent=2) if parsed.flag("-json") else json.dumps(b.status_dict(), indent=2)


def _h_refresh_visualizer(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    flushed = len(b.deferred_events)
    b.deferred_events.clear()
    snap = build_visualizer_snapshot(dispatcher)
    b.emit("state.refreshed", {"flushed_events": flushed, "snapshot": snap}, deferrable=False)
    return f"// Note: refresh_visualizer synchronized all panes (flushed={flushed}, revision={b.revision})."


def _h_set_gate_level(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    level: str | None = None
    if parsed.flag("-design"):
        level = "design"
    elif parsed.flag("-primitive"):
        level = "primitive"
    elif parsed.positionals:
        tok = str(parsed.positionals[0]).strip().lstrip("-").lower()
        if tok in VALID_GATE_LEVELS:
            level = tok
    if level is None:
        return f"// Note: set_gate_level = {b.preferences.gate_level}"
    b.preferences.gate_level = level
    b.emit("gate_level.changed", {"gate_level": level}, deferrable=True)
    return f"// Note: set_gate_level set to '{level}'."


def _h_defer_schematic_updates(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    raw = str(parsed.get("mode") or (parsed.positionals[0] if parsed.positionals else "")).strip().lower()
    if raw not in ("on", "off", "true", "false", "1", "0"):
        return f"// Note: defer_schematic_updates = {'on' if b.preferences.defer_schematic_updates else 'off'}"
    en = raw in ("on", "true", "1")
    b.preferences.defer_schematic_updates = en
    if not en:
        flushed = list(b.deferred_events)
        b.deferred_events.clear()
        if flushed:
            b.emit("schematic.flushed", {"flushed_count": len(flushed), "snapshot": build_visualizer_snapshot(dispatcher)})
        return f"// Note: defer_schematic_updates off (flushed {len(flushed)} queued update(s))."
    return "// Note: defer_schematic_updates on (batching schematic redraws)."


def _h_select_objects(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if not parsed.flag("-append"):
        b.selection.clear()
    for key, attr in (("-instances", "instances"), ("-pins", "pins"), ("-nets", "nets")):
        val = parsed.get(key)
        if val:
            tgt = getattr(b.selection, attr)
            for item in str(val).replace(",", " ").split():
                if item and item not in tgt:
                    tgt.append(item)
    for pos in parsed.positionals:
        tok = str(pos).strip()
        if tok and tok not in b.selection.instances:
            b.selection.instances.append(tok)
    b.emit("selection.changed", {"selection": b.selection.to_dict()})
    return json.dumps(b.selection.to_dict(), indent=2)


def _h_clear_selection(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    b.selection.clear()
    b.emit("selection.changed", {"selection": b.selection.to_dict()})
    return "// Note: Cleared Visualizer cross-probe selection."


def _h_get_selection(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    return json.dumps(b.selection.to_dict(), indent=2)


def _h_save_layout(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    name = str(parsed.get("-name") or parsed.get("name") or (parsed.positionals[0] if parsed.positionals else "default"))
    layout = {
        "open_windows": list(b.open_windows),
        "preferences": b.preferences.to_dict(),
    }
    b.saved_layouts[name] = layout
    fpath = parsed.get("-file")
    if fpath:
        p = Path(str(fpath))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(layout, indent=2), encoding="utf-8")
    return f"// Note: Saved Visualizer layout '{name}' ({len(b.open_windows)} pane(s))."


def _h_restore_layout(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    fpath = parsed.get("-file")
    if fpath and Path(str(fpath)).is_file():
        layout = json.loads(Path(str(fpath)).read_text(encoding="utf-8"))
    else:
        name = str(parsed.get("-name") or parsed.get("name") or (parsed.positionals[0] if parsed.positionals else "default"))
        if name not in b.saved_layouts:
            raise TessentCommandError(f"Saved Visualizer layout '{name}' not found.", code="CMD-004")
        layout = b.saved_layouts[name]

    b.open_windows = [_norm_window_name(w) for w in layout.get("open_windows", ())]
    prefs = layout.get("preferences", {})
    if isinstance(prefs, Mapping):
        if prefs.get("theme") in VALID_THEMES:
            b.preferences.theme = str(prefs["theme"])
        if prefs.get("gate_level") in VALID_GATE_LEVELS:
            b.preferences.gate_level = str(prefs["gate_level"])
    b.emit("layout.restored", {"status": b.status_dict()})
    return f"// Note: Restored Visualizer layout ({len(b.open_windows)} pane(s), theme={b.preferences.theme})."


def _matches_query(text: str, pattern: str | None, *, use_regex: bool = False) -> bool:
    if not pattern:
        return True
    pat = str(pattern).strip()
    if not pat or pat == "*":
        return True
    if use_regex:
        try:
            return re.search(pat, text, re.IGNORECASE) is not None
        except re.error as exc:
            raise TessentCommandError(f"Invalid regular expression '{pat}': {exc}") from exc
    if any(ch in pat for ch in "*?["):
        return fnmatchcase(text.lower(), pat.lower())
    return pat.lower() in text.lower()


def _h_filter_instance_browser(dispatcher: Any, parsed: Any) -> str:
    design = dispatcher.session.design
    if design is None or design.top_module not in design.modules:
        return "[]" if parsed.flag("-json") else "// Note: No design loaded."
    pat = parsed.get("-pattern") or parsed.get("-hierarchy") or parsed.get("pattern") or (parsed.positionals[0] if parsed.positionals else "*")
    scan_only = parsed.flag("-scan_only")
    clk_filter = parsed.get("-clock")
    rows: list[dict[str, Any]] = []
    for hpath, inst, _sub in design.iter_hierarchy():
        if not _matches_query(hpath, str(pat)):
            continue
        is_scan = bool(inst.attributes.get("is_scan_cell") or "SDFF" in inst.cell_or_module.upper())
        if scan_only and not is_scan:
            continue
        if clk_filter:
            ck_refs = inst.connections.get("CK") or inst.connections.get("CLK") or inst.connections.get("clk") or ()
            ck_nets = {r.net_name for r in ck_refs if not r.is_constant}
            if str(clk_filter) not in ck_nets:
                continue
        rows.append({"path": hpath, "cell": inst.cell_or_module, "is_leaf": inst.is_leaf_cell, "is_scan": is_scan})
    if parsed.flag("-json"):
        return json.dumps(rows, indent=2)
    return "\n".join(f"{r['path']} ({r['cell']})" for r in rows) or "// Note: No matching instances."


def _h_filter_library_browser(dispatcher: Any, parsed: Any) -> str:
    cell_lib = getattr(dispatcher, "cell_registry", None)
    if cell_lib is None or not hasattr(cell_lib, "list_cells"):
        return "[]" if parsed.flag("-json") else "// Note: No cell library loaded."
    pat = parsed.get("-pattern") or parsed.get("pattern") or (parsed.positionals[0] if parsed.positionals else "*")
    role_f = str(parsed.get("-role") or "").strip().lower()
    scan_only = parsed.flag("-scan_only")
    rows: list[dict[str, Any]] = []
    for c in cell_lib.list_cells():
        if not _matches_query(c.name, str(pat)):
            continue
        rname = c.role.value if hasattr(c.role, "value") else str(c.role)
        if role_f and rname.lower() != role_f:
            continue
        if scan_only and not c.is_scan:
            continue
        rows.append({"name": c.name, "library": c.library, "role": rname, "is_scan": bool(c.is_scan), "pins": sorted(c.pins.keys())})
    rows.sort(key=lambda r: r["name"])
    if parsed.flag("-json"):
        return json.dumps(rows, indent=2)
    return "\n".join(f"{r['name']} [{r['role']}] scan={r['is_scan']}" for r in rows) or "// Note: No matching cells."


def _h_search_instances(dispatcher: Any, parsed: Any) -> str:
    design = dispatcher.session.design
    if design is None or design.top_module not in design.modules:
        return "[]" if parsed.flag("-json") else "// Note: No design loaded."
    pat = str(parsed.get("-pattern") or parsed.get("pattern") or (parsed.positionals[0] if parsed.positionals else "*"))
    use_rx = parsed.flag("-regex")
    rows = [
        {"path": hp, "name": inst.name, "cell": inst.cell_or_module, "is_leaf": inst.is_leaf_cell}
        for hp, inst, _ in design.iter_hierarchy()
        if _matches_query(hp, pat, use_regex=use_rx) or _matches_query(inst.cell_or_module, pat, use_regex=use_rx)
    ]
    return json.dumps(rows, indent=2) if parsed.flag("-json") else ("\n".join(f"{r['path']} ({r['cell']})" for r in rows) or "// Note: No instances matched.")


def _h_search_pins(dispatcher: Any, parsed: Any) -> str:
    design = dispatcher.session.design
    if design is None or design.top_module not in design.modules:
        return "[]" if parsed.flag("-json") else "// Note: No design loaded."
    pat = str(parsed.get("-pattern") or parsed.get("pattern") or (parsed.positionals[0] if parsed.positionals else "*"))
    use_rx = parsed.flag("-regex")
    rows: list[dict[str, Any]] = []
    top = design.get_top_module()
    for p in top.ports.values():
        if _matches_query(p.name, pat, use_regex=use_rx):
            rows.append({"pin": p.name, "direction": p.direction.value, "net": p.name, "top_port": True})
    for hp, inst, _ in design.iter_hierarchy():
        for pin_n, refs in inst.connections.items():
            full = f"{hp}/{pin_n}"
            if _matches_query(full, pat, use_regex=use_rx):
                net_s = refs[0].net_name if refs and not refs[0].is_constant else (refs[0].const_val if refs else "")
                rows.append({"pin": full, "direction": "pin", "net": net_s, "top_port": False})
    return json.dumps(rows, indent=2) if parsed.flag("-json") else ("\n".join(f"{r['pin']} -> {r['net']}" for r in rows) or "// Note: No pins matched.")


def _h_search_gate_pins(dispatcher: Any, parsed: Any) -> str:
    fm = dispatcher.session.flat_model
    if fm is None:
        return "[]" if parsed.flag("-json") else "// Note: No flat model present (run create_flat_model)."
    pat = str(parsed.get("-pattern") or parsed.get("pattern") or (parsed.positionals[0] if parsed.positionals else "*"))
    use_rx = parsed.flag("-regex")
    rows: list[dict[str, Any]] = []
    for gid, g in enumerate(fm.gates):
        label = g.hier_pin or g.hier_instance or g.name
        if _matches_query(label, pat, use_regex=use_rx) or _matches_query(g.name, pat, use_regex=use_rx):
            rows.append({"gate_id": gid, "gate_type": g.gate_type.value, "name": g.name, "hier_instance": g.hier_instance, "hier_pin": g.hier_pin})
    return json.dumps(rows, indent=2) if parsed.flag("-json") else ("\n".join(f"[{r['gate_id']}] {r['gate_type']} {r['hier_pin'] or r['name']}" for r in rows) or "// Note: No gate pins matched.")


def _h_inspect_pin_data(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    raw = str(parsed.get("-pin") or parsed.get("-instance") or parsed.get("target") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    if not raw and b.selection.pins:
        raw = b.selection.pins[0]
    elif not raw and b.selection.instances:
        raw = b.selection.instances[0]
    if not raw:
        raise TessentCommandError("inspect_pin_data requires a pin or instance path.", code="CMD-004")

    info: dict[str, Any] = {"target": raw, "found": False, "kind": "unknown", "attributes": {}}
    design = dispatcher.session.design
    if design is not None and design.top_module in design.modules:
        top = design.get_top_module()
        if raw in top.ports:
            p = top.ports[raw]
            info.update({"found": True, "kind": "top_port", "direction": p.direction.value, "net": p.name, "tied": dispatcher.tied_signals.get(p.name)})
        elif "/" in raw:
            inst_p, pin_n = raw.rsplit("/", 1)
            for hp, inst, _ in design.iter_hierarchy():
                if hp == inst_p or inst.name == inst_p:
                    refs = inst.connections.get(pin_n, ())
                    net_n = refs[0].net_name if refs and not refs[0].is_constant else (refs[0].const_val if refs else "")
                    info.update({"found": True, "kind": "instance_pin", "instance": hp, "cell": inst.cell_or_module, "pin": pin_n, "net": net_n, "attributes": dict(inst.attributes)})
                    break
        else:
            for hp, inst, _ in design.iter_hierarchy():
                if hp == raw or inst.name == raw:
                    conns = {k: (v[0].net_name if v and not v[0].is_constant else (v[0].const_val if v else "")) for k, v in inst.connections.items()}
                    info.update({"found": True, "kind": "instance", "instance": hp, "cell": inst.cell_or_module, "connections": conns, "attributes": dict(inst.attributes)})
                    break

    b.last_pin_data = info
    b.emit("pin_data.updated", {"pin_data": info})
    return json.dumps(info, indent=2)


def _h_open_hdl_file(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    fpath = parsed.get("-file") or parsed.get("file") or (parsed.positionals[0] if parsed.positionals else "")
    if not fpath or not Path(str(fpath)).is_file():
        raise TessentCommandError(f"HDL/script file '{fpath}' not found.", code="CMD-404")
    p = Path(str(fpath))
    content = p.read_text(encoding="utf-8")
    line = max(1, int(parsed.get("-line") or 1))
    b.hdl_file = str(p)
    b.hdl_line = line
    b.hdl_content = content
    b.emit("hdl.opened", {"file": b.hdl_file, "line": b.hdl_line, "content": content})
    return json.dumps({"file": b.hdl_file, "line": b.hdl_line, "lines": len(content.splitlines())}, indent=2)


def _h_scroll_hdl_to_line(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    line_raw = parsed.get("-line") or parsed.get("line") or (parsed.positionals[0] if parsed.positionals else None)
    if line_raw is None:
        raise TessentCommandError("scroll_hdl_to_line requires a line number.", code="CMD-004")
    b.hdl_line = max(1, int(line_raw))
    b.emit("hdl.scrolled", {"file": b.hdl_file, "line": b.hdl_line})
    return f"// Note: Scrolled HDL Viewer ({b.hdl_file or '<buffer>'}) to line {b.hdl_line}."


# =============================================================================
# Phase 79 Schematic Graph Builders, Cones, Callouts & Export Helpers (M101)
# =============================================================================


def _resolve_span_for_target(design: Any, hier_instance: str | None) -> dict[str, Any] | None:
    if design is None or design.top_module not in design.modules:
        return None
    if hier_instance:
        for hp, inst, sub_m in design.iter_hierarchy():
            if hp == hier_instance or inst.name == hier_instance:
                sp = inst.span or (sub_m.span if sub_m is not None else None)
                if sp is not None and sp.file:
                    return {"file": sp.file, "line": int(sp.line or 1), "col": int(sp.col or 1)}
    top_m = design.get_top_module()
    if top_m.span is not None and top_m.span.file:
        return {"file": top_m.span.file, "line": int(top_m.span.line or 1), "col": int(top_m.span.col or 1)}
    return None


def _resolve_flat_gate_ids(dispatcher: Any, target: str) -> list[int]:
    fm = dispatcher.session.flat_model
    if fm is None or not target:
        return []
    tok = target.strip()
    if tok.isdigit():
        gid = int(tok)
        return [gid] if 0 <= gid < len(fm.gates) else []
    mapped = getattr(fm, "hier_to_gate_id", {}).get(tok)
    if mapped is not None and 0 <= mapped < len(fm.gates):
        return [int(mapped)]
    inst_only = tok.split("/", 1)[0] if "/" in tok else tok
    hits: list[int] = []
    for gid, g in enumerate(fm.gates):
        if tok in (g.hier_pin, g.hier_instance, g.name) or g.hier_instance == inst_only:
            hits.append(gid)
    return hits


def _trace_cone_from_seeds(
    fm: Any,
    seeds: Sequence[int],
    *,
    direction: str = "forward",
    max_depth: int = 8,
    stop_ids: set[int] | None = None,
) -> tuple[list[int], list[tuple[int, int]]]:
    if fm is None or not seeds:
        return [], []
    if direction == "to" and stop_ids:
        # Compute nodes lying on bounded forward paths from seeds -> stop_ids
        fwd_parents: dict[int, list[int]] = {}
        reachable_fwd: set[int] = set(seeds)
        q = deque((s, 0) for s in seeds if 0 <= s < len(fm.gates))
        while q:
            gid, d = q.popleft()
            if d >= max_depth:
                continue
            for nxt in fm.gates[gid].fanouts:
                fwd_parents.setdefault(nxt, []).append(gid)
                if nxt not in reachable_fwd:
                    reachable_fwd.add(nxt)
                    q.append((nxt, d + 1))
        found_stops = reachable_fwd & stop_ids
        if not found_stops:
            return sorted(reachable_fwd), [
                (u, v) for u in reachable_fwd for v in fm.gates[u].fanouts if v in reachable_fwd
            ]
        on_path: set[int] = set(found_stops)
        rq = deque(found_stops)
        while rq:
            cur = rq.popleft()
            for prev in fwd_parents.get(cur, ()):
                if prev not in on_path:
                    on_path.add(prev)
                    rq.append(prev)
        edges = [(u, v) for u in on_path for v in fm.gates[u].fanouts if v in on_path]
        return sorted(on_path), edges

    visited: set[int] = {s for s in seeds if 0 <= s < len(fm.gates)}
    edges_set: set[tuple[int, int]] = set()
    q = deque((s, 0) for s in visited)
    while q:
        gid, depth = q.popleft()
        if depth >= max_depth:
            continue
        g = fm.gates[gid]
        if direction in ("forward", "both"):
            for nxt in g.fanouts:
                edges_set.add((gid, nxt))
                if nxt not in visited:
                    visited.add(nxt)
                    q.append((nxt, depth + 1))
        if direction in ("backward", "both"):
            for prev in g.fanins:
                edges_set.add((prev, gid))
                if prev not in visited:
                    visited.add(prev)
                    q.append((prev, depth + 1))
    return sorted(visited), sorted(edges_set)


def _highlight_lookup(bridge: VisualizerBridge | None, *keys: str | None) -> int | None:
    if bridge is None:
        return None
    for k in keys:
        if k and k in bridge.highlights:
            return bridge.highlights[k]
    return None


def _build_schematic_snapshot(dispatcher: Any, bridge: VisualizerBridge | None) -> dict[str, Any]:
    sess = dispatcher.session
    design = sess.design
    fm = sess.flat_model
    gr_opts = getattr(dispatcher, "gate_report_options", None)
    drc_payload = getattr(dispatcher, "last_visualization_payload", None)

    drc_dict: dict[str, Any] | None = None
    drc_node_map: dict[int, Any] = {}
    drc_roles: dict[int, str] = {}
    if drc_payload is not None:
        drc_dict = drc_payload.to_dict()
        for n in getattr(drc_payload, "nodes", ()):
            drc_node_map[n.gate_id] = n
            drc_roles[n.gate_id] = n.role
        # Attach source span cross-probe info if present on DesignIR
        seed_inst = None
        for n in getattr(drc_payload, "nodes", ()):
            if n.role == "seed" and n.hier_instance:
                seed_inst = n.hier_instance
                break
        if seed_inst is None:
            for v in sess.drc_violations:
                if v.occurrence_id == drc_payload.occurrence_id:
                    seed_inst = v.hier_instance
                    break
        drc_dict["hdl_span"] = _resolve_span_for_target(design, seed_inst)

    active_callouts: list[dict[str, Any]] = list(bridge.callouts) if bridge is not None else []
    dismissed = bridge.dismissed_drc_callout_ids if bridge is not None else set()
    if drc_dict is not None:
        auto_id = f"drc:{drc_dict['occurrence_id']}"
        if auto_id not in dismissed and not any(c.get("id") == auto_id for c in active_callouts):
            t7 = drc_dict.get("table7_1", {})
            seed_gid = (drc_dict.get("seed_gate_ids") or [None])[0]
            active_callouts.insert(
                0,
                {
                    "id": auto_id,
                    "target": drc_dict.get("occurrence_id"),
                    "gate_id": seed_gid,
                    "title": f"{drc_dict.get('occurrence_id')} [{drc_dict.get('rule_id')}]",
                    "text": t7.get("callout_text") or drc_dict.get("occurrence_id"),
                    "severity": drc_dict.get("severity", "error"),
                    "remediation": t7.get("remediation") or "",
                    "expanded": True,
                    "hdl_span": drc_dict.get("hdl_span"),
                },
            )

    flat_nodes: list[dict[str, Any]] = []
    flat_edges: list[dict[str, Any]] = []
    removed = bridge.removed_objects if bridge is not None else set()
    collapsed = bridge.collapsed_cones if bridge is not None else set()

    if fm is not None and fm.gates:
        # Include DRC cone + traced gates + up to 140 context gates deterministically
        priority_ids: list[int] = []
        seen: set[int] = set()
        for gid in drc_roles:
            if gid not in seen and 0 <= gid < len(fm.gates):
                seen.add(gid)
                priority_ids.append(gid)
        if bridge is not None:
            for tr in (*bridge.traced_connections, *bridge.traced_paths):
                for gid in tr.get("gate_ids", ()):
                    if gid not in seen and 0 <= gid < len(fm.gates):
                        seen.add(gid)
                        priority_ids.append(gid)
        for gid in range(min(len(fm.gates), 140)):
            if gid not in seen:
                seen.add(gid)
                priority_ids.append(gid)
                if len(priority_ids) >= 160:
                    break

        included = {
            gid
            for gid in priority_ids
            if f"gate:{gid}" not in removed
            and (fm.gates[gid].hier_instance or "") not in removed
            and fm.gates[gid].name not in removed
        }

        sim_res = getattr(dispatcher, "last_simulation_result", None)
        sim_vals = getattr(sim_res, "final_gate_values", None) if sim_res is not None else None

        for gid in sorted(included):
            g = fm.gates[gid]
            drc_n = drc_node_map.get(gid)
            shift_val = drc_n.shift_value if drc_n is not None else None
            cap_val = drc_n.capture_value if drc_n is not None else None
            if shift_val is None and g.init_val is not None and (gr_opts is None or gr_opts.show_shift_values):
                shift_val = str(g.init_val)
            if cap_val is None and sim_vals and gid < len(sim_vals) and gr_opts is not None and gr_opts.show_capture_values:
                cap_val = str(sim_vals[gid])
            hl_color = _highlight_lookup(bridge, f"gate:{gid}", g.hier_instance, g.hier_pin, g.name)
            flat_nodes.append(
                {
                    "id": f"gate:{gid}",
                    "gate_id": gid,
                    "gate_type": g.gate_type.value,
                    "name": g.name,
                    "hier_instance": g.hier_instance,
                    "hier_pin": g.hier_pin,
                    "cell_name": g.cell_name,
                    "cone_role": drc_roles.get(gid),
                    "shift_value": shift_val if (gr_opts is None or gr_opts.show_shift_values) else None,
                    "capture_value": cap_val if (gr_opts is None or gr_opts.show_capture_values) else None,
                    "highlight_color": hl_color,
                    "collapsed": gid in collapsed,
                    "span": _resolve_span_for_target(design, g.hier_instance),
                }
            )
            for dst in g.fanouts:
                if dst in included:
                    flat_edges.append({"src": f"gate:{gid}", "dst": f"gate:{dst}", "src_id": gid, "dst_id": dst})
    elif design is not None and design.top_module in design.modules:
        # Synthesize schematic nodes directly from hierarchical top-module ports & instances when unflattened
        top_m = design.get_top_module()
        net_driver: dict[str, str] = {}
        for p in top_m.ports.values():
            pid = f"port:{p.name}"
            if p.name in removed or pid in removed:
                continue
            dval = p.direction.value if hasattr(p.direction, "value") else str(p.direction)
            gtype = "PI" if dval == "input" else "PO"
            flat_nodes.append(
                {
                    "id": pid,
                    "gate_id": None,
                    "gate_type": gtype,
                    "name": p.name,
                    "hier_instance": p.name,
                    "hier_pin": p.name,
                    "cell_name": dval,
                    "cone_role": None,
                    "shift_value": None,
                    "capture_value": None,
                    "highlight_color": _highlight_lookup(bridge, pid, p.name),
                    "collapsed": False,
                    "span": _resolve_span_for_target(design, None),
                }
            )
            if dval in ("input", "inout"):
                net_driver[p.name] = pid

        inst_list = list(top_m.instances.values())[:120]
        for inst in inst_list:
            iid = f"inst:{inst.name}"
            if inst.name in removed or iid in removed:
                continue
            cu = inst.cell_or_module.upper()
            if "SDFF" in cu:
                gt = "SDFF"
            elif "DFF" in cu:
                gt = "DFF"
            elif "DLAT" in cu or "LAT" in cu:
                gt = "DLAT"
            elif "ICG" in cu:
                gt = "ICG"
            elif "MUX" in cu:
                gt = "MUX2"
            elif "NAND" in cu:
                gt = "NAND"
            elif "NOR" in cu:
                gt = "NOR"
            elif "XNOR" in cu:
                gt = "XNOR"
            elif "XOR" in cu:
                gt = "XOR"
            elif "AND" in cu:
                gt = "AND"
            elif "OR" in cu:
                gt = "OR"
            elif "INV" in cu:
                gt = "INV"
            elif "TSD" in cu or "TRI" in cu:
                gt = "TSD"
            elif "RAM" in cu or "MEM" in cu:
                gt = "RAM"
            else:
                gt = "BUF"
            flat_nodes.append(
                {
                    "id": iid,
                    "gate_id": None,
                    "gate_type": gt,
                    "name": inst.name,
                    "hier_instance": inst.name,
                    "hier_pin": None,
                    "cell_name": inst.cell_or_module,
                    "cone_role": None,
                    "shift_value": None,
                    "capture_value": None,
                    "highlight_color": _highlight_lookup(bridge, iid, inst.name),
                    "collapsed": False,
                    "span": _resolve_span_for_target(design, inst.name),
                }
            )
            for pin_n, refs in inst.connections.items():
                if pin_n in ("Y", "Q", "QN", "SO", "Z", "OUT", "out_sig") and refs and not refs[0].is_constant:
                    net_driver[refs[0].net_name] = iid

        for inst in inst_list:
            iid = f"inst:{inst.name}"
            for pin_n, refs in inst.connections.items():
                if pin_n in ("Y", "Q", "QN", "SO", "Z", "OUT", "out_sig"):
                    continue
                for r in refs:
                    if not r.is_constant and r.net_name in net_driver:
                        src_id = net_driver[r.net_name]
                        if src_id != iid:
                            flat_edges.append({"src": src_id, "dst": iid, "net": r.net_name, "pin": pin_n})
        for p in top_m.ports.values():
            dval = p.direction.value if hasattr(p.direction, "value") else str(p.direction)
            if dval == "output" and p.name in net_driver:
                flat_edges.append({"src": net_driver[p.name], "dst": f"port:{p.name}", "net": p.name, "pin": p.name})

    # Hierarchical block graph
    hier_modules: list[dict[str, Any]] = []
    if design is not None and design.top_module in design.modules:
        for mod_name, mod in list(design.modules.items())[:60]:
            hier_modules.append(
                {
                    "name": mod_name,
                    "is_top": mod_name == design.top_module,
                    "ports": [
                        {"name": p.name, "direction": p.direction.value if hasattr(p.direction, "value") else str(p.direction)}
                        for p in mod.ports.values()
                    ],
                    "children": [
                        {
                            "name": inst.name,
                            "cell_or_module": inst.cell_or_module,
                            "is_leaf": inst.is_leaf_cell,
                            "span": _resolve_span_for_target(design, inst.name),
                        }
                        for inst in list(mod.instances.values())[:100]
                    ],
                }
            )

    total_gates = (
        len(fm.gates)
        if fm is not None
        else (len(design.modules[design.top_module].instances) if design is not None and design.top_module in design.modules else 0)
    )
    return {
        "flat": {
            "nodes": flat_nodes,
            "edges": flat_edges,
            "total_gates": total_gates,
            "lod_truncated": total_gates > len(flat_nodes),
        },
        "hierarchical": {"top_module": design.top_module if design else None, "modules": hier_modules},
        "drc_analysis": drc_dict,
        "callouts": active_callouts,
        "highlights": dict(bridge.highlights) if bridge is not None else {},
        "traced_connections": list(bridge.traced_connections) if bridge is not None else [],
        "traced_paths": list(bridge.traced_paths) if bridge is not None else [],
        "collapsed_cones": sorted(collapsed),
        "layout_options": dict(bridge.schematic_layout_options) if bridge is not None else {},
    }


def _generate_backend_svg(schematic_snap: Mapping[str, Any], *, theme: str = "dark") -> str:
    nodes = list(schematic_snap.get("flat", {}).get("nodes", ()))
    edges = list(schematic_snap.get("flat", {}).get("edges", ()))
    callouts = list(schematic_snap.get("callouts", ()))

    bg = "#0f141c" if theme == "dark" else ("#000000" if theme == "high-contrast" else "#ffffff")
    fg = "#e5ecf4" if theme != "light" else "#1a202c"
    stroke = "#4b6280" if theme == "dark" else ("#00ffff" if theme == "high-contrast" else "#334155")

    id_to_node = {n["id"]: n for n in nodes}
    adj: dict[str, list[str]] = {n["id"]: [] for n in nodes}
    indeg: dict[str, int] = {n["id"]: 0 for n in nodes}
    for e in edges:
        if e["src"] in adj and e["dst"] in indeg:
            adj[e["src"]].append(e["dst"])
            indeg[e["dst"]] += 1

    layer: dict[str, int] = {n["id"]: 0 for n in nodes}
    q = deque([nid for nid, d in indeg.items() if d == 0])
    seen_q = set(q)
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            layer[v] = max(layer.get(v, 0), layer[u] + 1)
            if v not in seen_q:
                seen_q.add(v)
                q.append(v)

    by_layer: dict[int, list[dict[str, Any]]] = {}
    for n in nodes:
        by_layer.setdefault(layer.get(n["id"], 0), []).append(n)

    pos: dict[str, tuple[int, int]] = {}
    max_x, max_y = 320, 220
    for l_idx, group in sorted(by_layer.items()):
        for r_idx, n in enumerate(group):
            x = 40 + l_idx * 170
            y = 45 + r_idx * 84
            pos[n["id"]] = (x, y)
            max_x = max(max_x, x + 190)
            max_y = max(max_y, y + 110)

    svg_lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{max_x}" height="{max_y}" viewBox="0 0 {max_x} {max_y}">',
        f'  <rect width="100%" height="100%" fill="{bg}"/>',
    ]
    for e in edges:
        if e["src"] in pos and e["dst"] in pos:
            x1, y1 = pos[e["src"]]
            x2, y2 = pos[e["dst"]]
            sx, sy = x1 + 96, y1 + 22
            ex, ey = x2, y2 + 22
            mx = (sx + ex) // 2
            svg_lines.append(
                f'  <path d="M {sx} {sy} L {mx} {sy} L {mx} {ey} L {ex} {ey}" fill="none" stroke="{stroke}" stroke-width="1.6"/>'
            )

    for n in nodes:
        x, y = pos[n["id"]]
        hl = n.get("highlight_color")
        box_stroke = "#f59e0b" if hl else ("#ef4444" if n.get("cone_role") == "seed" else stroke)
        label = html_mod.escape(f"{n.get('gate_type', '')}: {n.get('name', '')}")
        svg_lines.append(f'  <g data-node-id="{html_mod.escape(n["id"])}">')
        svg_lines.append(
            f'    <rect x="{x}" y="{y}" width="96" height="44" rx="4" fill="none" stroke="{box_stroke}" stroke-width="1.8"/>'
        )
        svg_lines.append(
            f'    <text x="{x + 6}" y="{y + 26}" fill="{fg}" font-family="monospace" font-size="11">{label}</text>'
        )
        svg_lines.append("  </g>")

    for idx, c in enumerate(callouts[:6]):
        cx, cy = 40 + idx * 230, max_y - 46
        ctext = html_mod.escape(f"{c.get('title', 'DRC')}: {c.get('text', '')}"[:60])
        svg_lines.append(
            f'  <rect x="{cx}" y="{cy}" width="215" height="32" rx="4" fill="#3b0d11" stroke="#ef4444"/>'
        )
        svg_lines.append(
            f'  <text x="{cx + 6}" y="{cy + 20}" fill="#fecaca" font-family="monospace" font-size="10">{ctext}</text>'
        )

    svg_lines.append("</svg>")
    return "\n".join(svg_lines)


def _h_add_schematic_connections(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    fm = dispatcher.session.flat_model
    raw_tgt = str(parsed.get("-from") or parsed.get("target") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    if not raw_tgt and b.selection.instances:
        raw_tgt = b.selection.instances[0]
    elif not raw_tgt and b.selection.pins:
        raw_tgt = b.selection.pins[0]
    to_tgt = str(parsed.get("-to") or "").strip()
    direction = "to" if to_tgt else ("backward" if parsed.flag("-backward") else ("both" if not parsed.flag("-forward") and not to_tgt else "forward"))
    if parsed.flag("-forward"):
        direction = "forward"
    depth = max(1, int(parsed.get("-depth") or 8))
    color = max(1, min(8, int(parsed.get("-color") or (len(b.traced_connections) % 8) + 1)))

    seeds = _resolve_flat_gate_ids(dispatcher, raw_tgt)
    stops = set(_resolve_flat_gate_ids(dispatcher, to_tgt)) if to_tgt else None
    gate_ids, edge_pairs = _trace_cone_from_seeds(fm, seeds, direction=direction, max_depth=depth, stop_ids=stops)
    for gid in gate_ids:
        b.highlights[f"gate:{gid}"] = color
    if raw_tgt and not gate_ids:
        b.highlights[raw_tgt] = color
    entry = {
        "mode": direction,
        "target": raw_tgt,
        "to": to_tgt or None,
        "color": color,
        "gate_ids": gate_ids,
        "edges": [[u, v] for u, v in edge_pairs],
    }
    b.traced_connections.append(entry)
    b.emit("schematic.updated", {"action": "add_schematic_connections", "trace": entry, "status": b.status_dict()})
    if parsed.flag("-json"):
        return json.dumps(entry, indent=2)
    return f"// Note: add_schematic_connections ({direction}) added {len(gate_ids)} gate(s), {len(edge_pairs)} edge(s) in color {color}."


def _h_add_schematic_path(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    fm = dispatcher.session.flat_model
    src_t = str(parsed.get("-from") or (parsed.positionals[0] if len(parsed.positionals) >= 1 else "")).strip()
    dst_t = str(parsed.get("-to") or (parsed.positionals[1] if len(parsed.positionals) >= 2 else "")).strip()
    if not src_t or not dst_t:
        raise TessentCommandError("add_schematic_path requires -from and -to endpoints.", code="CMD-004")
    color = max(1, min(8, int(parsed.get("-color") or 2)))
    seeds = _resolve_flat_gate_ids(dispatcher, src_t)
    stops = set(_resolve_flat_gate_ids(dispatcher, dst_t))
    gate_ids, edge_pairs = _trace_cone_from_seeds(fm, seeds, direction="to", max_depth=16, stop_ids=stops)
    for gid in gate_ids:
        b.highlights[f"gate:{gid}"] = color
    entry = {
        "from": src_t,
        "to": dst_t,
        "color": color,
        "gate_ids": gate_ids,
        "edges": [[u, v] for u, v in edge_pairs],
    }
    b.traced_paths.append(entry)
    b.emit("schematic.updated", {"action": "add_schematic_path", "path": entry, "status": b.status_dict()})
    if parsed.flag("-json"):
        return json.dumps(entry, indent=2)
    return f"// Note: add_schematic_path traced {src_t} -> {dst_t} ({len(gate_ids)} gate(s), color {color})."


def _h_add_schematic_callout(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    target = str(parsed.get("-target") or parsed.get("target") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    if not target:
        raise TessentCommandError("add_schematic_callout requires a target object or DRC ID.", code="CMD-004")
    b._callout_seq += 1
    cid = str(parsed.get("-id") or f"callout-{b._callout_seq}")
    text = str(parsed.get("-text") or f"Annotation on {target}")
    title = str(parsed.get("-title") or target)
    severity = str(parsed.get("-severity") or "info")
    remediation = str(parsed.get("-remediation") or "")
    expanded = not parsed.flag("-collapsed")
    gate_ids = _resolve_flat_gate_ids(dispatcher, target)
    callout = {
        "id": cid,
        "target": target,
        "gate_id": gate_ids[0] if gate_ids else None,
        "title": title,
        "text": text,
        "severity": severity,
        "remediation": remediation,
        "expanded": expanded,
        "hdl_span": _resolve_span_for_target(dispatcher.session.design, target.split("/", 1)[0]),
    }
    b.callouts = [c for c in b.callouts if c.get("id") != cid]
    b.callouts.append(callout)
    b.emit("schematic.updated", {"action": "add_schematic_callout", "callout": callout, "status": b.status_dict()})
    if parsed.flag("-json"):
        return json.dumps(callout, indent=2)
    return f"// Note: Added schematic callout '{cid}' on '{target}'."


def _h_remove_schematic_callout(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    cid = str(parsed.get("-id") or parsed.get("callout_id") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    before = len(b.callouts)
    b.callouts = [c for c in b.callouts if c.get("id") != cid and c.get("target") != cid]
    if cid.startswith("drc:"):
        b.dismissed_drc_callout_ids.add(cid)
    b.emit("schematic.updated", {"action": "remove_schematic_callout", "id": cid, "status": b.status_dict()})
    return f"// Note: Removed callout '{cid}' (removed={before - len(b.callouts)})."


def _h_clear_schematic_callouts(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    n = len(b.callouts)
    b.callouts.clear()
    drc_p = getattr(dispatcher, "last_visualization_payload", None)
    if drc_p is not None:
        b.dismissed_drc_callout_ids.add(f"drc:{drc_p.occurrence_id}")
    b.emit("schematic.updated", {"action": "clear_schematic_callouts", "status": b.status_dict()})
    return f"// Note: Cleared {n} schematic callout(s)."


def _h_highlight_schematic_objects(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    color = max(1, min(8, int(parsed.get("-color") or 1)))
    objs: list[str] = [str(x).strip() for x in parsed.positionals if str(x).strip()]
    for sw in ("-objects", "-instances", "-nets"):
        raw = parsed.get(sw)
        if raw:
            objs.extend(x.strip() for x in str(raw).replace(",", " ").split() if x.strip())
    if not objs:
        raise TessentCommandError("highlight_schematic_objects requires at least one object name.", code="CMD-004")
    for obj in objs:
        b.highlights[obj] = color
        for gid in _resolve_flat_gate_ids(dispatcher, obj):
            b.highlights[f"gate:{gid}"] = color
    b.emit("schematic.updated", {"action": "highlight_schematic_objects", "highlights": dict(b.highlights)})
    if parsed.flag("-json"):
        return json.dumps({"color": color, "objects": objs, "highlights": b.highlights}, indent=2)
    return f"// Note: Highlighted {len(objs)} object(s) with color {color}."


def _h_unhighlight_schematic_objects(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    objs: list[str] = [str(x).strip() for x in parsed.positionals if str(x).strip()]
    for sw in ("-objects", "-instances", "-nets"):
        raw = parsed.get(sw)
        if raw:
            objs.extend(x.strip() for x in str(raw).replace(",", " ").split() if x.strip())
    removed = 0
    for obj in objs:
        if b.highlights.pop(obj, None) is not None:
            removed += 1
        for gid in _resolve_flat_gate_ids(dispatcher, obj):
            if b.highlights.pop(f"gate:{gid}", None) is not None:
                removed += 1
    b.emit("schematic.updated", {"action": "unhighlight_schematic_objects", "highlights": dict(b.highlights)})
    return f"// Note: Unhighlighted {removed} schematic target(s)."


def _h_clear_schematic_highlights(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    cnt = len(b.highlights)
    b.highlights.clear()
    b.emit("schematic.updated", {"action": "clear_schematic_highlights", "highlights": {}})
    return f"// Note: Cleared {cnt} schematic highlight(s)."


def _h_expand_schematic_cone(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    tgt = str(parsed.get("-target") or parsed.get("target") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    gids = _resolve_flat_gate_ids(dispatcher, tgt)
    for gid in gids:
        b.collapsed_cones.discard(gid)
    b.emit("schematic.updated", {"action": "expand_schematic_cone", "target": tgt, "collapsed_cones": sorted(b.collapsed_cones)})
    return f"// Note: Expanded schematic cone for '{tgt}'."


def _h_collapse_schematic_cone(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    tgt = str(parsed.get("-target") or parsed.get("target") or (parsed.positionals[0] if parsed.positionals else "")).strip()
    gids = _resolve_flat_gate_ids(dispatcher, tgt)
    for gid in gids:
        b.collapsed_cones.add(gid)
    b.emit("schematic.updated", {"action": "collapse_schematic_cone", "target": tgt, "collapsed_cones": sorted(b.collapsed_cones)})
    return f"// Note: Collapsed schematic cone for '{tgt}'."


def _h_fit_schematic(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    b.schematic_layout_options["zoom"] = 1.0
    b.schematic_layout_options["pan_x"] = 0.0
    b.schematic_layout_options["pan_y"] = 0.0
    b.emit("schematic.viewport", {"fit": True, "layout": dict(b.schematic_layout_options)})
    return "// Note: Fit schematic viewport to active contents."


def _h_zoom_schematic(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.flag("-reset"):
        z = 1.0
    else:
        raw = parsed.get("-factor") or parsed.get("factor") or (parsed.positionals[0] if parsed.positionals else "1.0")
        z = max(0.2, min(4.0, float(raw)))
    b.schematic_layout_options["zoom"] = z
    b.emit("schematic.viewport", {"zoom": z, "layout": dict(b.schematic_layout_options)})
    return f"// Note: Schematic zoom set to {z:.2f}x."


def _h_set_schematic_symbol_style(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    style = str(parsed.get("-style") or parsed.get("style") or (parsed.positionals[0] if parsed.positionals else "ieee")).strip().lower()
    if style not in VALID_SYMBOL_STYLES:
        raise TessentCommandError(f"Invalid schematic symbol style '{style}'. Valid: {', '.join(VALID_SYMBOL_STYLES)}.", code="CMD-004")
    b.preferences.symbol_style = style
    b.emit("preferences.updated", b.preferences.to_dict())
    return f"// Note: Schematic symbol style set to '{style}'."


def _h_set_schematic_layout_options(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.get("-direction"):
        b.schematic_layout_options["direction"] = str(parsed.get("-direction")).upper()
    if parsed.get("-layer_spacing") is not None:
        b.schematic_layout_options["layer_spacing"] = int(parsed.get("-layer_spacing"))
    if parsed.get("-node_spacing") is not None:
        b.schematic_layout_options["node_spacing"] = int(parsed.get("-node_spacing"))
    if parsed.get("-orthogonal_routing") is not None:
        b.schematic_layout_options["orthogonal_routing"] = str(parsed.get("-orthogonal_routing")).lower() not in ("off", "false", "0")
    b.emit("schematic.updated", {"action": "set_schematic_layout_options", "layout": dict(b.schematic_layout_options)})
    return f"// Note: Updated schematic layout options: {json.dumps(b.schematic_layout_options)}"


def _h_get_schematic_layout_options(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    if parsed.flag("-json"):
        return json.dumps(b.schematic_layout_options, indent=2)
    return json.dumps(b.schematic_layout_options)


def _h_clear_schematic(dispatcher: Any, parsed: Any) -> str:
    _ = parsed
    b: VisualizerBridge = dispatcher.visualizer_bridge
    b.highlights.clear()
    b.traced_connections.clear()
    b.traced_paths.clear()
    b.callouts.clear()
    b.collapsed_cones.clear()
    b.removed_objects.clear()
    b.dismissed_drc_callout_ids.clear()
    b.emit("schematic.updated", {"action": "clear_schematic", "status": b.status_dict()})
    return "// Note: Cleared all schematic traces, highlights, callouts, and overrides."


def _h_remove_schematic_objects(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    objs: list[str] = [str(x).strip() for x in parsed.positionals if str(x).strip()]
    raw = parsed.get("-objects")
    if raw:
        objs.extend(x.strip() for x in str(raw).replace(",", " ").split() if x.strip())
    for obj in objs:
        b.removed_objects.add(obj)
        for gid in _resolve_flat_gate_ids(dispatcher, obj):
            b.removed_objects.add(f"gate:{gid}")
    b.emit("schematic.updated", {"action": "remove_schematic_objects", "removed": sorted(b.removed_objects)})
    return f"// Note: Removed {len(objs)} object(s) from schematic viewport."


def _h_write_schematic_dofile(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    gr = getattr(dispatcher, "gate_report_options", None)
    lines = [
        "// Generated by Agent MAMA Tessent Visualizer (Phase 79)",
        f"set_visualizer_preferences -theme {b.preferences.theme} -symbol_style {b.preferences.symbol_style}",
        f"set_gate_level -{b.preferences.gate_level}",
    ]
    if gr is not None:
        flags = []
        if gr.show_shift_values:
            flags.append("shift")
        if gr.show_capture_values:
            flags.append("capture")
        if gr.show_gate_type:
            flags.append("type")
        if gr.show_hier_pin:
            flags.append("pin")
        if flags:
            lines.append(f"set_gate_report {' '.join(flags)}")
    for tr in b.traced_connections:
        flag = "-backward" if tr.get("mode") == "backward" else "-forward"
        lines.append(f"add_schematic_connections {flag} -color {tr.get('color', 1)} {{{tr.get('target', '')}}}")
    for p in b.traced_paths:
        lines.append(f"add_schematic_path -from {{{p.get('from', '')}}} -to {{{p.get('to', '')}}} -color {p.get('color', 2)}")
    for obj, col in sorted(b.highlights.items()):
        if not obj.startswith("gate:"):
            lines.append(f"highlight_schematic_objects -color {col} {{{obj}}}")
    for c in b.callouts:
        lines.append(f"add_schematic_callout -title {{{c.get('title', '')}}} -text {{{c.get('text', '')}}} {{{c.get('target', '')}}}")

    script_text = "\n".join(lines) + "\n"
    fpath = parsed.get("-file") or parsed.get("file") or (parsed.positionals[0] if parsed.positionals else None)
    if fpath:
        p = Path(str(fpath))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(script_text, encoding="utf-8")
        return f"// Note: Wrote schematic dofile to '{p}' ({len(lines)} lines)."
    return script_text


def _h_export_schematic_svg(dispatcher: Any, parsed: Any) -> str:
    b: VisualizerBridge = dispatcher.visualizer_bridge
    sch_snap = _build_schematic_snapshot(dispatcher, b)
    svg = _generate_backend_svg(sch_snap, theme=b.preferences.theme)
    fpath = parsed.get("-file") or parsed.get("file") or (parsed.positionals[0] if parsed.positionals else None)
    if fpath:
        p = Path(str(fpath))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(svg, encoding="utf-8")
        return f"// Note: Exported schematic SVG to '{p}' ({len(svg)} bytes)."
    return svg


# =============================================================================
# Phase 80 Waveform Viewer, Clock Monitor & Pattern Inspector Helpers (M102)
# =============================================================================


def _unit_scale_to_ps(unit: str | None) -> int:
    u = str(unit or "ns").strip().lower()
    if u == "ps":
        return 1
    if u == "us":
        return 1_000_000
    if u == "ms":
        return 1_000_000_000
    return 1000


def slice_waveform_window(
    dispatcher: Any,
    *,
    start_ps: int | None = None,
    end_ps: int | None = None,
    signals: Sequence[str] | None = None,
    max_points: int = 8000,
) -> dict[str, Any]:
    """Slice active VCD window safely using ``VcdIndexedReader`` checkpoint indexing."""
    ws = getattr(dispatcher, "waveform_state", None)
    if not isinstance(ws, Mapping) or ws.get("index") is None:
        return {"loaded": False, "signals": [], "transitions": [], "initial_values": {}}
    from agent_mama.sim import VcdIndexedReader

    idx = ws["index"]
    reader = VcdIndexedReader(idx.vcd_path, index=idx)
    t0 = int(start_ps if start_ps is not None else ws.get("viewport_start_ps", idx.min_time_ps))
    t1 = int(end_ps if end_ps is not None else ws.get("viewport_end_ps", idx.max_time_ps))
    sigs = list(signals) if signals is not None else list(ws.get("displayed_signals") or idx.signal_keys()[:32])
    sl = reader.slice_window(t0, t1, signals=sigs or None, max_points=max_points)
    out = sl.to_dict()
    out["loaded"] = True
    return out


def get_pattern_vectors_page(dispatcher: Any, *, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """Return paginated ``PatternSet`` table data for the wave_generator pattern inspector."""
    ps = getattr(dispatcher.session, "pattern_set", None)
    if ps is None:
        return {"loaded": False, "total": 0, "offset": 0, "limit": limit, "vectors": []}
    off = max(0, int(offset))
    lim = max(1, min(500, int(limit)))
    pats = ps.patterns[off : off + lim]
    rows = []
    for p in pats:
        rows.append(
            {
                "pattern_id": p.pattern_id,
                "pattern_type": p.pattern_type.value if hasattr(p.pattern_type, "value") else str(p.pattern_type),
                "pi_values": p.pi_values,
                "po_expected": p.po_expected,
                "scan_loads": dict(p.scan_loads),
                "scan_unloads": dict(p.scan_unloads),
                "capture_clocks": list(p.capture_clocks),
                "cycles": int(p.cycles),
            }
        )
    return {
        "loaded": True,
        "name": ps.name,
        "fault_type": ps.fault_type.value if hasattr(ps.fault_type, "value") else str(ps.fault_type),
        "mode_name": ps.mode_name,
        "total": len(ps.patterns),
        "offset": off,
        "limit": lim,
        "pi_order": list(ps.pi_order),
        "po_order": list(ps.po_order),
        "chain_order": list(ps.chain_order),
        "vectors": rows,
    }


def _clock_monitor_summary(sim_res: Any) -> dict[str, Any]:
    if sim_res is None:
        return {
            "available": False,
            "passed": True,
            "clock_edges_checked": 0,
            "shift_cycles_checked": 0,
            "clock_violation_count": 0,
            "shift_mismatch_count": 0,
            "timing_violation_count": 0,
            "clock_violations": [],
        }
    mr = getattr(sim_res, "monitor_report", None)
    clk_v = list(getattr(mr, "clock_violations", ())) if mr is not None else []
    sh_m = list(getattr(mr, "shift_mismatches", ())) if mr is not None else []
    t_v = list(getattr(sim_res, "timing_violations", ()))
    edges_chk = int(getattr(mr, "clock_edges_checked", 0)) if mr is not None else 0
    sh_chk = int(getattr(mr, "shift_cycles_checked", 0)) if mr is not None else 0
    passed = (len(clk_v) == 0) and (len(sh_m) == 0) and (len(t_v) == 0)
    return {
        "available": mr is not None or bool(t_v),
        "passed": passed,
        "clock_edges_checked": edges_chk,
        "shift_cycles_checked": sh_chk,
        "clock_violation_count": len(clk_v),
        "shift_mismatch_count": len(sh_m),
        "timing_violation_count": len(t_v),
        "clock_violations": [str(x) for x in clk_v[:30]],
        "timing_violations": [str(x) for x in t_v[:30]],
    }


def _build_waveform_snapshot(dispatcher: Any) -> dict[str, Any]:
    ws = getattr(dispatcher, "waveform_state", None)
    idx = ws.get("index") if isinstance(ws, Mapping) else None

    signals_catalog: list[dict[str, Any]] = []
    if idx is not None:
        vars_iter = idx.variables.values() if isinstance(idx.variables, Mapping) else idx.variables
        for var in list(vars_iter)[:250]:
            signals_catalog.append(
                {
                    "key": var.signal_key,
                    "name": var.name,
                    "scope": var.scope_path,
                    "width": int(var.width),
                    "var_type": var.vcd_type,
                    "role": var.role,
                    "net_name": var.net_name,
                }
            )

    window_slice = slice_waveform_window(dispatcher) if idx is not None else {
        "loaded": False,
        "signals": [],
        "transitions": [],
        "initial_values": {},
    }

    # .testproc timeplate cycle grid metadata
    timeplates_out: list[dict[str, Any]] = []
    pf = getattr(dispatcher, "procfile", None)
    doc = getattr(pf, "document", None) if pf is not None else None
    tp_map = getattr(doc, "timeplates", {}) if doc is not None else {}
    for tp_name, tp in tp_map.items():
        scale = _unit_scale_to_ps(getattr(tp, "time_unit", "ns"))
        raw_pulses = getattr(tp, "pulses", ())
        pulse_iter = raw_pulses.values() if isinstance(raw_pulses, Mapping) else raw_pulses
        timeplates_out.append(
            {
                "name": tp_name,
                "period_ps": int(round(float(getattr(tp, "period", 100.0) or 100.0) * scale)),
                "force_pi_ps": int(round(float(getattr(tp, "force_pi", 0.0) or 0.0) * scale)),
                "measure_po_ps": int(round(float(getattr(tp, "measure_po", 80.0) or 80.0) * scale)),
                "pulses": [
                    {
                        "pin": p.pin,
                        "offset_ps": int(round(float(p.offset) * scale)),
                        "width_ps": int(round(float(p.width) * scale)),
                        "off_state": str(p.off_state),
                    }
                    for p in pulse_iter
                ],
            }
        )

    sim_res = getattr(dispatcher, "last_simulation_result", None)
    mismatch_rows: list[dict[str, Any]] = []
    if sim_res is not None:
        for mm in list(getattr(sim_res, "mismatches", ()))[:200]:
            mismatch_rows.append(
                {
                    "pattern_id": getattr(mm, "pattern_id", 0),
                    "kind": getattr(mm, "kind", "po_mismatch"),
                    "signal": getattr(mm, "signal", ""),
                    "bit_index": getattr(mm, "bit_index", 0),
                    "expected": getattr(mm, "expected", ""),
                    "actual": getattr(mm, "actual", ""),
                    "time_ps": getattr(mm, "time_ps", 0),
                }
            )

    return {
        "loaded": idx is not None,
        "vcd_path": str(ws.get("vcd_path")) if isinstance(ws, Mapping) and ws.get("vcd_path") else None,
        "min_time_ps": int(idx.min_time_ps) if idx is not None else 0,
        "max_time_ps": int(idx.max_time_ps) if idx is not None else 0,
        "timescale_ps": int(idx.timescale_ps) if idx is not None else 1,
        "viewport_start_ps": int(ws.get("viewport_start_ps", 0)) if isinstance(ws, Mapping) else 0,
        "viewport_end_ps": int(ws.get("viewport_end_ps", 10000)) if isinstance(ws, Mapping) else 10000,
        "default_radix": str(ws.get("default_radix", "bin")) if isinstance(ws, Mapping) else "bin",
        "radix_map": dict(ws.get("radix_map", {})) if isinstance(ws, Mapping) else {},
        "cursors": list(ws.get("cursors", ())) if isinstance(ws, Mapping) else [],
        "displayed_signals": list(ws.get("displayed_signals", ())) if isinstance(ws, Mapping) else [],
        "signals": signals_catalog,
        "window_slice": window_slice,
        "timeplates": timeplates_out,
        "sim_mode": str(getattr(sim_res, "mode", "none")) if sim_res is not None else "none",
        "mismatches": mismatch_rows,
        "clock_monitor": _clock_monitor_summary(sim_res),
        "pattern_set": get_pattern_vectors_page(dispatcher, offset=0, limit=50),
    }


def _h_report_clock_monitors(dispatcher: Any, parsed: Any) -> str:
    summary = _clock_monitor_summary(getattr(dispatcher, "last_simulation_result", None))
    if parsed.flag("-json"):
        return json.dumps(summary, indent=2)
    status = "PASS" if summary["passed"] else "FAIL"
    return (
        f"// Note: Clock Monitor [{status}] — edges_checked={summary['clock_edges_checked']}, "
        f"shift_cycles={summary['shift_cycles_checked']}, "
        f"clock_violations={summary['clock_violation_count']}, "
        f"shift_mismatches={summary['shift_mismatch_count']}, "
        f"timing_violations={summary['timing_violation_count']}."
    )


def register_visualizer_commands(dispatcher: Any) -> None:
    """Attach Phase 77 Visualizer commands & controller onto ``dispatcher`` cleanly."""
    if not hasattr(dispatcher, "visualizer_bridge") or dispatcher.visualizer_bridge is None:
        dispatcher.visualizer_bridge = VisualizerBridge(dispatcher)

    specs_and_handlers: tuple[tuple[str, Any, tuple[SwitchSpec, ...], str], ...] = (
        (
            "open_visualizer",
            _h_open_visualizer,
            (
                _switch("-display", help_text="Comma/space-separated panes to open."),
                _switch("-port", value_type="int", help_text="TCP loopback port (0 for ephemeral)."),
                _switch("-host", help_text="Bind interface (default 127.0.0.1)."),
                _switch("-theme", value_type="enum", enum_values=VALID_THEMES),
                _switch("-no_browser", value_type="flag"),
                _switch("-json", value_type="flag"),
            ),
            "Opens the Tessent Visualizer interactive server & workspace.",
        ),
        ("close_visualizer", _h_close_visualizer, (), "Closes the active Tessent Visualizer server."),
        (
            "open_visualizer_window",
            _h_open_window,
            (_switch("window", positional=True), _switch("-window")),
            "Opens a Visualizer dock pane by identifier.",
        ),
        (
            "close_visualizer_window",
            _h_close_window,
            (_switch("window", positional=True), _switch("-window")),
            "Closes a Visualizer dock pane by identifier.",
        ),
        (
            "list_visualizer_windows",
            _h_list_windows,
            (_switch("-json", value_type="flag"),),
            "Lists all 13 Visualizer pane identifiers and open/closed state.",
        ),
        (
            "set_visualizer_preferences",
            _h_set_preferences,
            (
                _switch("-theme", value_type="enum", enum_values=VALID_THEMES),
                _switch("-font_size", value_type="int"),
                _switch("-grid_snap"),
                _switch("-symbol_style", value_type="enum", enum_values=VALID_SYMBOL_STYLES),
            ),
            "Configures Visualizer theme and display preferences.",
        ),
        (
            "get_visualizer_preferences",
            _h_get_preferences,
            (_switch("-json", value_type="flag"),),
            "Returns active Visualizer preferences.",
        ),
        (
            "get_visualizer_status",
            _h_get_status,
            (_switch("-json", value_type="flag"),),
            "Returns Visualizer running state, URL, and open panes.",
        ),
        ("refresh_visualizer", _h_refresh_visualizer, (), "Synchronizes all open Visualizer panes."),
        (
            "set_gate_level",
            _h_set_gate_level,
            (
                _switch("level", positional=True),
                _switch("-design", value_type="flag"),
                _switch("-primitive", value_type="flag"),
            ),
            "Switches schematic display between design and primitive gate level.",
        ),
        (
            "defer_schematic_updates",
            _h_defer_schematic_updates,
            (_switch("mode", positional=True),),
            "Defers schematic updates while batching edits.",
        ),
        (
            "select_visualizer_objects",
            _h_select_objects,
            (
                _switch("objects", positional=True, repeatable=True),
                _switch("-instances"),
                _switch("-pins"),
                _switch("-nets"),
                _switch("-append", value_type="flag"),
            ),
            "Synchronizes selected objects across Visualizer panes.",
        ),
        ("clear_visualizer_selection", _h_clear_selection, (), "Clears active cross-probe selection."),
        (
            "get_visualizer_selection",
            _h_get_selection,
            (_switch("-json", value_type="flag"),),
            "Returns current cross-probe selection.",
        ),
        (
            "save_visualizer_layout",
            _h_save_layout,
            (_switch("name", positional=True), _switch("-name"), _switch("-file", value_type="file")),
            "Saves current dock layout.",
        ),
        (
            "restore_visualizer_layout",
            _h_restore_layout,
            (_switch("name", positional=True), _switch("-name"), _switch("-file", value_type="file")),
            "Restores a saved dock layout.",
        ),
        (
            "filter_instance_browser",
            _h_filter_instance_browser,
            (
                _switch("pattern", positional=True),
                _switch("-pattern"),
                _switch("-hierarchy"),
                _switch("-clock"),
                _switch("-scan_only", value_type="flag"),
                _switch("-json", value_type="flag"),
            ),
            "Filters Instance Browser hierarchy.",
        ),
        (
            "filter_library_browser",
            _h_filter_library_browser,
            (
                _switch("pattern", positional=True),
                _switch("-pattern"),
                _switch("-role"),
                _switch("-scan_only", value_type="flag"),
                _switch("-json", value_type="flag"),
            ),
            "Filters Library Browser cells.",
        ),
        (
            "search_instances",
            _h_search_instances,
            (_switch("pattern", positional=True), _switch("-pattern"), _switch("-regex", value_type="flag"), _switch("-json", value_type="flag")),
            "Searches hierarchical instances by glob or regex.",
        ),
        (
            "search_pins",
            _h_search_pins,
            (_switch("pattern", positional=True), _switch("-pattern"), _switch("-regex", value_type="flag"), _switch("-json", value_type="flag")),
            "Searches pins by glob or regex.",
        ),
        (
            "search_gate_pins",
            _h_search_gate_pins,
            (_switch("pattern", positional=True), _switch("-pattern"), _switch("-regex", value_type="flag"), _switch("-json", value_type="flag")),
            "Searches flattened gate pins by glob or regex.",
        ),
        (
            "inspect_pin_data",
            _h_inspect_pin_data,
            (_switch("target", positional=True), _switch("-pin"), _switch("-instance"), _switch("-json", value_type="flag")),
            "Populates Pin Data inspector for selected object.",
        ),
        (
            "open_hdl_file",
            _h_open_hdl_file,
            (_switch("file", positional=True), _switch("-file", value_type="file"), _switch("-line", value_type="int"), _switch("-json", value_type="flag")),
            "Opens a source or script file in HDL Viewer.",
        ),
        (
            "scroll_hdl_to_line",
            _h_scroll_hdl_to_line,
            (_switch("line", positional=True), _switch("-line", value_type="int")),
            "Scrolls HDL Viewer to a source line.",
        ),
        (
            "add_schematic_connections",
            _h_add_schematic_connections,
            (
                _switch("target", positional=True),
                _switch("-from"),
                _switch("-to"),
                _switch("-forward", value_type="flag"),
                _switch("-backward", value_type="flag"),
                _switch("-depth", value_type="int"),
                _switch("-color", value_type="int"),
                _switch("-json", value_type="flag"),
            ),
            "Traces forward, backward, or pin-to-pin paths in the schematic.",
        ),
        (
            "add_schematic_path",
            _h_add_schematic_path,
            (
                _switch("from_target", positional=True),
                _switch("to_target", positional=True),
                _switch("-from"),
                _switch("-to"),
                _switch("-color", value_type="int"),
                _switch("-json", value_type="flag"),
            ),
            "Highlights a specific combinational or scan path in the schematic.",
        ),
        (
            "add_schematic_callout",
            _h_add_schematic_callout,
            (
                _switch("target", positional=True),
                _switch("-target"),
                _switch("-id"),
                _switch("-title"),
                _switch("-text"),
                _switch("-severity"),
                _switch("-remediation"),
                _switch("-collapsed", value_type="flag"),
                _switch("-json", value_type="flag"),
            ),
            "Displays an interactive DRC or diagnosis callout annotation box.",
        ),
        (
            "remove_schematic_callout",
            _h_remove_schematic_callout,
            (_switch("callout_id", positional=True), _switch("-id")),
            "Removes a schematic callout annotation box.",
        ),
        ("clear_schematic_callouts", _h_clear_schematic_callouts, (), "Clears all schematic callouts."),
        (
            "highlight_schematic_objects",
            _h_highlight_schematic_objects,
            (
                _switch("objects", positional=True, repeatable=True),
                _switch("-objects"),
                _switch("-instances"),
                _switch("-nets"),
                _switch("-color", value_type="int"),
                _switch("-json", value_type="flag"),
            ),
            "Applies one of 8 highlight colors to schematic gates/nets.",
        ),
        (
            "unhighlight_schematic_objects",
            _h_unhighlight_schematic_objects,
            (
                _switch("objects", positional=True, repeatable=True),
                _switch("-objects"),
                _switch("-instances"),
                _switch("-nets"),
            ),
            "Removes schematic highlight colors from specified objects.",
        ),
        ("clear_schematic_highlights", _h_clear_schematic_highlights, (), "Clears all schematic highlights."),
        (
            "expand_schematic_cone",
            _h_expand_schematic_cone,
            (_switch("target", positional=True), _switch("-target")),
            "Expands a collapsed schematic cone.",
        ),
        (
            "collapse_schematic_cone",
            _h_collapse_schematic_cone,
            (_switch("target", positional=True), _switch("-target")),
            "Collapses a schematic cone into a summary node.",
        ),
        ("fit_schematic", _h_fit_schematic, (), "Fits the active schematic graph to the viewport."),
        (
            "zoom_schematic",
            _h_zoom_schematic,
            (_switch("factor", positional=True), _switch("-factor"), _switch("-reset", value_type="flag")),
            "Adjusts schematic zoom factor.",
        ),
        (
            "set_schematic_symbol_style",
            _h_set_schematic_symbol_style,
            (_switch("style", positional=True), _switch("-style")),
            "Sets IEEE or compact schematic symbol rendering style.",
        ),
        (
            "set_schematic_layout_options",
            _h_set_schematic_layout_options,
            (
                _switch("-direction"),
                _switch("-layer_spacing", value_type="int"),
                _switch("-node_spacing", value_type="int"),
                _switch("-orthogonal_routing"),
            ),
            "Configures Sugiyama layered schematic layout options.",
        ),
        (
            "get_schematic_layout_options",
            _h_get_schematic_layout_options,
            (_switch("-json", value_type="flag"),),
            "Returns active schematic layout options.",
        ),
        ("clear_schematic", _h_clear_schematic, (), "Clears traces, highlights, and callouts from schematic."),
        (
            "remove_schematic_objects",
            _h_remove_schematic_objects,
            (_switch("objects", positional=True, repeatable=True), _switch("-objects")),
            "Hides specific objects from the active schematic viewport.",
        ),
        (
            "write_schematic_dofile",
            _h_write_schematic_dofile,
            (_switch("file", positional=True), _switch("-file", value_type="file")),
            "Saves current schematic highlight and trace state to a .dofile.",
        ),
        (
            "export_schematic_svg",
            _h_export_schematic_svg,
            (_switch("file", positional=True), _switch("-file", value_type="file")),
            "Exports the rendered schematic graph as standalone SVG.",
        ),
        (
            "report_clock_monitors",
            _h_report_clock_monitors,
            (_switch("-json", value_type="flag"),),
            "Reports Clock Monitor pass/fail counts and timing violation summaries.",
        ),
    )

    for cmd_name, handler, raw_switches, summary in specs_and_handlers:
        sw_tuple = _finalize_switch_prefixes(raw_switches)

        def _wrapped(p: Any, _fn: Any = handler) -> Any:
            return _fn(dispatcher, p)

        try:
            kb_spec = dispatcher.commands_kb.resolve_command(cmd_name, allow_prefix=False)
            canon = kb_spec.name.lower()
            dispatcher._handlers[canon] = _wrapped
            if sw_tuple:
                dispatcher._supplemental_switches[canon] = sw_tuple
        except TessentCommandError:
            canon = cmd_name.lower()
            spec = CommandSpec(
                name=cmd_name,
                chapter="Ch.15",
                category="visualizer",
                contexts=("*",),
                modes=("setup", "analysis", "insertion"),
                summary=summary,
                usage=cmd_name,
                min_prefix=canon,
                aliases=(),
                switches=sw_tuple,
            )
            dispatcher._dynamic_specs[canon] = spec
            dispatcher._handlers[canon] = _wrapped
            if sw_tuple:
                dispatcher._supplemental_switches[canon] = sw_tuple


__all__ = [
    "VALID_GATE_LEVELS",
    "VALID_SYMBOL_STYLES",
    "VALID_THEMES",
    "VISUALIZER_WINDOWS",
    "VisualizerBridge",
    "VisualizerPreferences",
    "VisualizerSelection",
    "build_visualizer_snapshot",
    "get_pattern_vectors_page",
    "register_visualizer_commands",
    "slice_waveform_window",
]
