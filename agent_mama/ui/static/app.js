/* Agent MAMA Tessent Visualizer 13-Window Controller & WebSocket/JSON-RPC Client (Phase 78-80, M100-M102) */
import { SchematicController } from "/schematic.js";
import { WaveformController } from "/waveform.js";

const WINDOWS_META = [
  ["instance_browser", "Instance Browser", "left"],
  ["library_browser", "Library Browser", "left"],
  ["drc_browser", "DRC Browser", "left"],
  ["search_instances", "Search Instances", "left"],
  ["search_pins", "Search Pins", "left"],
  ["search_gate_pins", "Search Gate Pins", "left"],
  ["flat_schematic", "Flat Schematic", "center"],
  ["hierarchical_schematic", "Hierarchical Schematic", "center"],
  ["hdl_viewer", "HDL Viewer", "center"],
  ["wave_generator", "Wave Generator", "center"],
  ["pin_data", "Pin Data", "right"],
  ["diagnosis_reports", "Diagnosis Reports", "right"],
  ["transcript", "Transcript", "bottom"],
];

const DOCK_ZONES = ["left", "center", "right", "bottom"];

const state = {
  snapshot: null,
  paneDock: Object.fromEntries(WINDOWS_META.map(([id, , dock]) => [id, dock])),
  activeTab: { left: "instance_browser", center: "flat_schematic", right: "pin_data", bottom: "transcript" },
  openWindows: new Set(WINDOWS_META.map(([id]) => id)),
  panes: {},
  ws: null,
  rpcSeq: 1,
  pendingRpc: new Map(),
  searchInstRows: [],
  searchPinRows: [],
  searchGatePinRows: [],
  filteredInstRows: null,
  filteredLibRows: null,
  filteredDrcText: null,
  expandedInstancePaths: new Set(),
  hierarchyInitialized: false,
};

function escHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function rpcCall(method, params = {}) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    const id = state.rpcSeq++;
    return new Promise((resolve, reject) => {
      state.pendingRpc.set(id, { resolve, reject });
      state.ws.send(JSON.stringify({ jsonrpc: "2.0", id, method, params }));
      setTimeout(() => {
        if (state.pendingRpc.has(id)) {
          state.pendingRpc.delete(id);
          reject(new Error(`RPC timeout: ${method}`));
        }
      }, 6000);
    });
  }
  const resp = await fetch("/api/rpc", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: state.rpcSeq++, method, params }),
  });
  const payload = await resp.json();
  if (payload.error) throw new Error(payload.error.message || "RPC error");
  return payload.result;
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${location.host}/ws`;
  const wsBadge = document.getElementById("ws-status");
  try {
    const ws = new WebSocket(wsUrl);
    state.ws = ws;
    ws.onopen = () => {
      wsBadge.textContent = "Connected";
      wsBadge.className = "ws-dot ws-connected";
    };
    ws.onclose = () => {
      wsBadge.textContent = "Offline";
      wsBadge.className = "ws-dot ws-disconnected";
      setTimeout(connectWebSocket, 1500);
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id !== undefined && state.pendingRpc.has(msg.id)) {
        const p = state.pendingRpc.get(msg.id);
        state.pendingRpc.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message));
        else p.resolve(msg.result);
        return;
      }
      if (msg.method === "state.init" && msg.params) {
        applySnapshot(msg.params);
      } else if (msg.method === "state.updated" && msg.params?.snapshot) {
        applySnapshot(msg.params.snapshot);
      } else if (msg.method === "state.refreshed" && msg.params?.snapshot) {
        applySnapshot(msg.params.snapshot);
      } else if (msg.method === "transcript.append" && msg.params?.line !== undefined) {
        appendTranscriptLine(msg.params.line);
      } else if (msg.method === "pin_data.updated" && state.snapshot) {
        state.snapshot.pin_data = msg.params.pin_data;
        renderPinData();
      } else if ((msg.method === "hdl.opened" || msg.method === "hdl.scrolled") && state.snapshot) {
        state.snapshot.hdl = {
          ...(state.snapshot.hdl || {}),
          file: msg.params.file ?? state.snapshot.hdl?.file,
          line: msg.params.line ?? state.snapshot.hdl?.line ?? 1,
          content: msg.params.content ?? state.snapshot.hdl?.content ?? "",
        };
        renderHdlViewer();
      } else if (msg.method === "schematic.updated" || msg.method === "schematic.viewport" || msg.method === "drc.analyzed" || msg.method === "waveform.updated") {
        fetch("/api/state").then((r) => r.json()).then((snap) => applySnapshot(snap)).catch(() => {});
      }
    };
  } catch {
    wsBadge.textContent = "Offline";
  }
}

function appendTranscriptLine(line) {
  const pre = document.getElementById("transcript-log");
  if (!pre) return;
  pre.textContent += (pre.textContent ? "\n" : "") + line;
  pre.scrollTop = pre.scrollHeight;
}

function renderAllDocks() {
  const pool = document.getElementById("pane-pool");
  for (const el of Object.values(state.panes)) {
    el.classList.add("hidden");
    pool.appendChild(el);
  }

  for (const zone of DOCK_ZONES) {
    const tabBar = document.querySelector(`[data-tabs-for="${zone}"]`);
    const body = document.querySelector(`[data-body-for="${zone}"]`);
    tabBar.innerHTML = "";
    const inZone = WINDOWS_META.filter(([id]) => state.openWindows.has(id) && state.paneDock[id] === zone);
    if (inZone.length && !inZone.some(([id]) => id === state.activeTab[zone])) {
      state.activeTab[zone] = inZone[0][0];
    }
    for (const [id, title] of inZone) {
      const btn = document.createElement("div");
      btn.className = "dock-tab" + (state.activeTab[zone] === id ? " active" : "");
      btn.innerHTML = `<span class="tab-title">${escHtml(title)}</span>` +
        `<button class="tab-action" title="Move dock" data-move="${id}">⇄</button>` +
        `<button class="tab-action" title="Close pane" data-close="${id}">×</button>`;
      btn.addEventListener("click", (e) => {
        if (e.target.dataset.close) {
          state.openWindows.delete(id);
          rpcCall("close_window", { window: id }).catch(() => {});
          renderAllDocks();
          renderWindowsPopover();
          return;
        }
        if (e.target.dataset.move) {
          const curIdx = DOCK_ZONES.indexOf(state.paneDock[id]);
          const nxt = DOCK_ZONES[(curIdx + 1) % DOCK_ZONES.length];
          state.paneDock[id] = nxt;
          state.activeTab[nxt] = id;
          renderAllDocks();
          return;
        }
        state.activeTab[zone] = id;
        renderAllDocks();
      });
      tabBar.appendChild(btn);
    }

    body.innerHTML = "";
    const activeId = state.activeTab[zone];
    if (activeId && state.openWindows.has(activeId) && state.paneDock[activeId] === zone && state.panes[activeId]) {
      const paneEl = state.panes[activeId];
      paneEl.classList.remove("hidden");
      body.appendChild(paneEl);
    }
  }
}

function renderWindowsPopover() {
  const pop = document.getElementById("windows-menu-popover");
  pop.innerHTML = "";
  for (const [id, title] of WINDOWS_META) {
    const row = document.createElement("label");
    row.className = "popover-item";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.checked = state.openWindows.has(id);
    chk.addEventListener("change", () => {
      if (chk.checked) {
        state.openWindows.add(id);
        state.activeTab[state.paneDock[id]] = id;
        rpcCall("open_window", { window: id }).catch(() => {});
      } else {
        state.openWindows.delete(id);
        rpcCall("close_window", { window: id }).catch(() => {});
      }
      renderAllDocks();
    });
    row.append(title, chk);
    pop.appendChild(row);
  }
}

async function crossProbe(targetPath, kind = "instance") {
  const params = kind === "pin" ? { pins: [targetPath] } : { instances: [targetPath] };
  await rpcCall("select_objects", params).catch(() => {});
  await rpcCall("inspect_pin", { target: targetPath }).catch(() => {});
}

function applySnapshot(snap) {
  state.snapshot = snap;
  const viz = snap.visualizer || {};
  const prefs = viz.preferences || {};

  if (prefs.theme) {
    document.documentElement.setAttribute("data-theme", prefs.theme);
    document.getElementById("theme-select").value = prefs.theme;
  }
  if (prefs.gate_level) {
    document.getElementById("gate-level-select").value = prefs.gate_level;
  }
  document.getElementById("defer-updates-chk").checked = Boolean(prefs.defer_schematic_updates);
  document.getElementById("design-badge").textContent = snap.design?.name || "No Design";
  document.getElementById("context-badge").textContent = `${snap.context} [${snap.mode}]`;

  if (Array.isArray(viz.open_windows) && viz.open_windows.length) {
    // Keep any manually docked panes synced while showing backend-opened panes
    for (const w of viz.open_windows) state.openWindows.add(w);
  }

  renderInstanceBrowser();
  renderLibraryBrowser();
  renderDrcBrowser();
  renderSchematics();
  renderHdlViewer();
  renderWaveHost();
  renderPinData();
  renderDiagnosis();
  if (Array.isArray(snap.transcript_tail)) {
    const pre = document.getElementById("transcript-log");
    pre.textContent = snap.transcript_tail.join("\n");
    pre.scrollTop = pre.scrollHeight;
  }
  renderAllDocks();
  renderWindowsPopover();
}

function buildInstanceHierarchy(rows) {
  const roots = [];
  const byPath = new Map();

  for (const row of rows) {
    const rawPath = String(row.path || "").trim();
    if (!rawPath) continue;
    const separator = rawPath.includes("/") ? "/" : (rawPath.includes(".") ? "." : "/");
    const parts = rawPath.split(separator).filter(Boolean);
    let parent = null;

    parts.forEach((part, index) => {
      const key = parts.slice(0, index + 1).join(separator);
      let node = byPath.get(key);
      if (!node) {
        node = { key, label: part, children: [], data: null, depth: index };
        byPath.set(key, node);
        if (parent) parent.children.push(node);
        else roots.push(node);
      }
      if (index === parts.length - 1) node.data = row;
      parent = node;
    });
  }

  const sortNodes = (nodes) => {
    nodes.sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }));
    nodes.forEach((node) => sortNodes(node.children));
  };
  sortNodes(roots);
  return roots;
}

function visitInstanceNodes(nodes, callback) {
  for (const node of nodes) {
    callback(node);
    visitInstanceNodes(node.children, callback);
  }
}

function setHierarchyExpanded(expanded) {
  const rows = state.filteredInstRows ?? state.snapshot?.hierarchy?.nodes ?? [];
  const roots = buildInstanceHierarchy(rows);
  state.expandedInstancePaths.clear();
  if (expanded) {
    visitInstanceNodes(roots, (node) => {
      if (node.children.length) state.expandedInstancePaths.add(node.key);
    });
  }
  state.hierarchyInitialized = true;
  renderInstanceBrowser();
}

function renderInstanceBrowser() {
  const el = document.getElementById("inst-tree-list");
  const rows = state.filteredInstRows ?? state.snapshot?.hierarchy?.nodes ?? [];
  const roots = buildInstanceHierarchy(rows);
  const selected = new Set(state.snapshot?.visualizer?.selection?.instances || []);

  if (!state.hierarchyInitialized) {
    visitInstanceNodes(roots, (node) => {
      if (node.children.length) state.expandedInstancePaths.add(node.key);
    });
    state.hierarchyInitialized = true;
  }
  if (state.filteredInstRows !== null) {
    visitInstanceNodes(roots, (node) => {
      if (node.children.length) state.expandedInstancePaths.add(node.key);
    });
  }

  function renderNode(node) {
    const hasChildren = node.children.length > 0;
    const expanded = state.expandedInstancePaths.has(node.key);
    const data = node.data || {};
    const path = data.path || node.key;
    const isLeaf = data.is_leaf !== undefined ? Boolean(data.is_leaf) : !hasChildren;
    const kind = isLeaf ? "CELL" : "MODULE";
    const cell = data.cell || data.module || (isLeaf ? "Leaf cell" : "Hierarchical module");
    const isSelected = selected.has(path) || selected.has(node.key);
    const scanBadge = data.is_scan ? '<span class="hier-scan-badge">SCAN</span>' : "";
    const toggle = hasChildren
      ? '<button type="button" class="hier-toggle" data-hier-toggle="' + escHtml(node.key) +
        '" aria-label="' + (expanded ? "Collapse " : "Expand ") + escHtml(node.label) +
        '" aria-expanded="' + String(expanded) + '">' + (expanded ? "▾" : "▸") + '</button>'
      : '<span class="hier-toggle-spacer" aria-hidden="true">·</span>';
    let html = '<div class="hier-tree-item">';
    html += '<div class="hier-tree-row' + (isSelected ? " selected" : "") + '" style="--tree-depth:' +
      node.depth + '" role="treeitem" aria-selected="' + String(isSelected) + '">';
    html += toggle;
    html += '<button type="button" class="hier-instance-select" data-probe-inst="' + escHtml(path) +
      '" title="' + escHtml(path) + '">';
    html += '<span class="hier-instance-name">' + escHtml(node.label) + '</span>';
    html += '<span class="hier-kind-badge">' + kind + '</span>' + scanBadge;
    html += '<span class="hier-cell-name">' + escHtml(cell) + '</span>';
    html += '</button></div>';
    if (hasChildren && expanded) {
      html += '<div class="hier-tree-children" role="group">' + node.children.map(renderNode).join("") + '</div>';
    }
    html += '</div>';
    return html;
  }

  el.innerHTML = roots.length
    ? '<div class="hier-tree" role="tree" aria-label="Design instance hierarchy">' + roots.map(renderNode).join("") + '</div>'
    : '<div class="muted">No instances loaded.</div>';

  el.querySelectorAll("[data-hier-toggle]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const key = button.dataset.hierToggle;
      if (state.expandedInstancePaths.has(key)) state.expandedInstancePaths.delete(key);
      else state.expandedInstancePaths.add(key);
      renderInstanceBrowser();
    });
  });
  el.querySelectorAll("[data-probe-inst]").forEach((button) => {
    button.addEventListener("click", () => {
      const path = button.dataset.probeInst;
      crossProbe(path, "instance");
    });
  });
}

function renderLibraryBrowser() {
  const el = document.getElementById("lib-cells-list");
  const rows = state.filteredLibRows ?? state.snapshot?.library?.details ?? [];
  el.innerHTML = rows.length
    ? `<table><thead><tr><th>Cell</th><th>Role</th><th>Scan</th><th>Pins</th></tr></thead><tbody>${rows
        .map(
          (c) =>
            `<tr><td>${escHtml(c.name)}</td><td>${escHtml(c.role)}</td><td>${c.is_scan ? "✓" : ""}</td><td>${(c.pins || []).join(", ")}</td></tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No library cells loaded.</div>`;
}

async function openHdlSpan(file, line = 1) {
  if (!file) return;
  await rpcCall("open_hdl", { file, line: Number(line || 1) }).catch(() => {});
  state.openWindows.add("hdl_viewer");
  state.activeTab[state.paneDock["hdl_viewer"]] = "hdl_viewer";
  renderAllDocks();
}

const schematicCtrl = new SchematicController({
  rpcCall: (m, p) => rpcCall(m, p),
  crossProbe: (tgt, kind) => crossProbe(tgt, kind),
  openHdl: (f, l) => openHdlSpan(f, l),
});

async function probeDrcViolation(occId, fallbackPinOrInst) {
  try {
    await rpcCall("analyze_drc", { occurrence_id: occId });
    state.openWindows.add("flat_schematic");
    state.activeTab[state.paneDock["flat_schematic"]] = "flat_schematic";
    renderAllDocks();
    const res = await fetch("/api/state");
    const snap = await res.json();
    applySnapshot(snap);
    const hdlSpan = snap?.schematic?.drc_analysis?.hdl_span;
    if (hdlSpan && hdlSpan.file) {
      await openHdlSpan(hdlSpan.file, hdlSpan.line);
    }
  } catch {
    if (fallbackPinOrInst) {
      await crossProbe(fallbackPinOrInst, fallbackPinOrInst.includes("/") ? "pin" : "instance");
    }
  }
}

function renderDrcBrowser() {
  const el = document.getElementById("drc-table-wrap");
  const rows = state.snapshot?.drc?.violations ?? [];
  const activeOcc = state.snapshot?.schematic?.drc_analysis?.occurrence_id;
  el.innerHTML = rows.length
    ? `<table><thead><tr><th>ID</th><th>Sev</th><th>Target</th><th>Message</th></tr></thead><tbody>${rows
        .map(
          (v) =>
            `<tr class="clickable ${activeOcc === v.occurrence_id ? "selected" : ""}" data-drc-occ="${escHtml(v.occurrence_id || v.rule_id)}" data-probe-drc="${escHtml(v.hier_pin || v.hier_instance || "")}">` +
            `<td>${escHtml(v.occurrence_id || v.rule_id)}</td>` +
            `<td class="sev-${escHtml(v.severity)}">${escHtml(v.severity)}</td>` +
            `<td>${escHtml(v.hier_pin || v.hier_instance)}</td>` +
            `<td>${escHtml(v.message)}</td></tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">0 DRC violations recorded.</div>`;
  el.querySelectorAll("[data-drc-occ]").forEach((tr) =>
    tr.addEventListener("click", () => probeDrcViolation(tr.dataset.drcOcc, tr.dataset.probeDrc))
  );
}

function renderSchematics() {
  const snap = state.snapshot;
  const lvl = snap?.visualizer?.preferences?.gate_level || "primitive";
  const gatesCnt = snap?.design?.flattened_gates ?? 0;
  document.getElementById("sch-summary-lbl").textContent = `Gates: ${gatesCnt} | Level: ${lvl}`;

  schematicCtrl.renderFlat(document.getElementById("flat-schematic-canvas"), snap);
  schematicCtrl.renderHierarchical(
    document.getElementById("hier-schematic-canvas"),
    document.getElementById("hier-breadcrumb"),
    snap
  );
}

function renderHdlViewer() {
  const hdl = state.snapshot?.hdl || {};
  if (hdl.file) document.getElementById("hdl-file-path").value = hdl.file;
  if (hdl.line) document.getElementById("hdl-line-num").value = hdl.line;
  const lines = String(hdl.content || "").split("\n");
  const pre = document.getElementById("hdl-line-view");
  pre.innerHTML = lines
    .map(
      (ln, idx) =>
        `<span class="code-line ${idx + 1 === Number(hdl.line) ? "active-line" : ""}">${String(idx + 1).padStart(4, " ")} | ${escHtml(ln)}</span>`
    )
    .join("\n");
  const ed = document.getElementById("hdl-editor-buf");
  if (!ed.dataset.dirty && hdl.content) ed.value = hdl.content;
}

const waveformCtrl = new WaveformController({
  rpcCall: (m, p) => rpcCall(m, p),
  crossProbeSchematic: async (sig) => {
    const clean = String(sig).replace(/\[.*\]$/, "");
    await crossProbe(clean, clean.includes("/") ? "pin" : "instance");
    await rpcCall("highlight_schematic", { objects: [clean], color: 5 }).catch(() => {});
    state.openWindows.add("flat_schematic");
    state.activeTab[state.paneDock["flat_schematic"]] = "flat_schematic";
    renderAllDocks();
  },
});

function renderWaveHost() {
  waveformCtrl.render(state.snapshot);
}

function renderPinData() {
  const el = document.getElementById("pin-data-body");
  const pd = state.snapshot?.pin_data;
  if (!pd) {
    el.innerHTML = `<div class="muted">Select any instance, pin, or DRC to inspect details.</div>`;
    return;
  }
  el.innerHTML = `<table><tbody>${Object.entries(pd)
    .map(([k, v]) => `<tr><th>${escHtml(k)}</th><td>${escHtml(typeof v === "object" ? JSON.stringify(v) : v)}</td></tr>`)
    .join("")}</tbody></table>`;
}

function renderDiagnosis() {
  const el = document.getElementById("diagnosis-body");
  const sim = state.snapshot?.last_simulation;
  if (!sim) {
    el.innerHTML = `<div class="muted">No testbench simulation executed yet.</div>`;
    return;
  }
  el.innerHTML =
    `<div>Status: <strong>${sim.passed ? "PASS" : "FAIL"}</strong> (mismatches=${sim.mismatch_count})</div>` +
    `<pre>${escHtml((sim.mismatches || []).join("\n"))}</pre>`;
}

function renderSearchTable(targetId, rows, cols, clickAttr) {
  const el = document.getElementById(targetId);
  el.innerHTML = rows.length
    ? `<table><thead><tr>${cols.map((c) => `<th>${escHtml(c)}</th>`).join("")}</tr></thead><tbody>${rows
        .map(
          (r) =>
            `<tr class="clickable" ${clickAttr ? `data-srch-hit="${escHtml(r[clickAttr])}"` : ""}>` +
            cols.map((c) => `<td>${escHtml(r[c])}</td>`).join("") +
            `</tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">0 matches.</div>`;
  if (clickAttr) {
    el.querySelectorAll("[data-srch-hit]").forEach((tr) =>
      tr.addEventListener("click", () => crossProbe(tr.dataset.srchHit, clickAttr === "pin" ? "pin" : "instance"))
    );
  }
}

function initResizeGutters() {
  const rootStyle = document.documentElement.style;
  document.querySelectorAll("[data-resize]").forEach((gutter) => {
    gutter.addEventListener("pointerdown", (startEv) => {
      startEv.preventDefault();
      const side = gutter.dataset.resize;
      const move = (ev) => {
        if (side === "left") rootStyle.setProperty("--left-w", `${Math.max(180, Math.min(600, ev.clientX))}px`);
        else if (side === "right") rootStyle.setProperty("--right-w", `${Math.max(180, Math.min(600, window.innerWidth - ev.clientX))}px`);
        else if (side === "bottom") rootStyle.setProperty("--bottom-h", `${Math.max(120, Math.min(480, window.innerHeight - ev.clientY))}px`);
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    });
  });
}

function wireToolbarAndPaneEvents() {
  document.getElementById("theme-select").addEventListener("change", (e) =>
    rpcCall("set_preferences", { theme: e.target.value })
  );
  document.getElementById("gate-level-select").addEventListener("change", (e) =>
    rpcCall("set_gate_level", { level: e.target.value })
  );
  document.getElementById("defer-updates-chk").addEventListener("change", (e) =>
    rpcCall("defer_updates", { enabled: e.target.checked })
  );
  document.getElementById("btn-refresh").addEventListener("click", () => rpcCall("refresh"));
  document.getElementById("btn-save-layout").addEventListener("click", () =>
    rpcCall("eval_command", { command: "save_visualizer_layout default" })
  );
  document.getElementById("btn-restore-layout").addEventListener("click", () =>
    rpcCall("eval_command", { command: "restore_visualizer_layout default" })
  );
  document.getElementById("btn-windows-menu").addEventListener("click", () =>
    document.getElementById("windows-menu-popover").classList.toggle("hidden")
  );
  document.getElementById("btn-gr-shift").addEventListener("click", () =>
    rpcCall("set_gate_report", { flags: ["shift"] })
  );
  document.getElementById("btn-gr-capture").addEventListener("click", () =>
    rpcCall("set_gate_report", { flags: ["capture"] })
  );
  document.getElementById("btn-sch-fit")?.addEventListener("click", () => schematicCtrl.fit());
  document.getElementById("btn-sch-clear")?.addEventListener("click", () => rpcCall("clear_schematic", {}));
  document.getElementById("btn-sch-dofile")?.addEventListener("click", () => rpcCall("write_schematic_dofile", {}));
  document.getElementById("btn-sch-svg")?.addEventListener("click", () => rpcCall("export_schematic_svg", {}));

  document.getElementById("btn-wave-load")?.addEventListener("click", () => {
    const fp = document.getElementById("wave-vcd-path")?.value?.trim();
    waveformCtrl.localSlice = null;
    rpcCall("load_vcd", fp ? { file: fp } : {});
  });
  document.getElementById("wave-radix-select")?.addEventListener("change", (e) => {
    const targetSig = document.getElementById("wave-sig-radix-target")?.value?.trim();
    rpcCall("set_waveform_radix", targetSig ? { radix: e.target.value, signal: targetSig } : { radix: e.target.value });
  });
  document.getElementById("btn-wave-cursor")?.addEventListener("click", () => {
    const t = Number(document.getElementById("wave-cursor-time")?.value || 0);
    rpcCall("add_waveform_cursor", { time_ps: t });
  });
  document.getElementById("btn-wave-clear-cur")?.addEventListener("click", () =>
    rpcCall("clear_waveform_cursors", {})
  );
  document.getElementById("btn-wave-jump-mm")?.addEventListener("click", () => {
    const mms = state.snapshot?.waveform?.mismatches || [];
    waveformCtrl.localSlice = null;
    waveformCtrl.jumpToMismatch(mms[0] || {});
  });
  document.getElementById("btn-wave-clkmon")?.addEventListener("click", () =>
    rpcCall("report_clock_monitors", {})
  );

  document.getElementById("btn-filter-inst").addEventListener("click", async () => {
    const res = await rpcCall("filter_instances", {
      pattern: document.getElementById("inst-filter-pat").value,
      scan_only: document.getElementById("inst-scan-only").checked,
    });
    state.filteredInstRows = JSON.parse(res.output || "[]");
    renderInstanceBrowser();
  });

  document.getElementById("btn-expand-inst").addEventListener("click", () => setHierarchyExpanded(true));
  document.getElementById("btn-collapse-inst").addEventListener("click", () => setHierarchyExpanded(false));
  document.getElementById("btn-reset-inst-filter").addEventListener("click", () => {
    state.filteredInstRows = null;
    document.getElementById("inst-filter-pat").value = "";
    document.getElementById("inst-scan-only").checked = false;
    renderInstanceBrowser();
  });

  document.getElementById("btn-filter-lib").addEventListener("click", async () => {
    const res = await rpcCall("filter_library", {
      pattern: document.getElementById("lib-filter-pat").value,
      role: document.getElementById("lib-role-select").value,
      scan_only: document.getElementById("lib-scan-only").checked,
    });
    state.filteredLibRows = JSON.parse(res.output || "[]");
    renderLibraryBrowser();
  });

  document.getElementById("btn-filter-drc").addEventListener("click", () =>
    rpcCall("filter_drc", {
      family: document.getElementById("drc-family-filter").value,
      severity: document.getElementById("drc-severity-filter").value,
      visualizable_only: document.getElementById("drc-vis-only").checked,
    })
  );

  document.getElementById("btn-hdl-open").addEventListener("click", () =>
    rpcCall("open_hdl", {
      file: document.getElementById("hdl-file-path").value,
      line: Number(document.getElementById("hdl-line-num").value || 1),
    })
  );
  document.getElementById("btn-hdl-step").addEventListener("click", async () => {
    const ed = document.getElementById("hdl-editor-buf");
    const lines = ed.value.split("\n");
    const lineNum = Math.max(1, Number(document.getElementById("hdl-line-num").value || 1));
    const cmd = (lines[lineNum - 1] || "").trim();
    if (cmd && !cmd.startsWith("//") && !cmd.startsWith("#")) {
      await rpcCall("eval_command", { command: cmd });
    }
    const nxt = Math.min(lines.length, lineNum + 1);
    document.getElementById("hdl-line-num").value = nxt;
    await rpcCall("scroll_hdl", { line: nxt });
  });
  document.getElementById("btn-hdl-run").addEventListener("click", () => {
    const script = document.getElementById("hdl-editor-buf").value.trim();
    if (script) rpcCall("eval_command", { command: script });
  });

  document.getElementById("btn-inspect-pin").addEventListener("click", () => {
    const t = document.getElementById("pin-inspect-input").value.trim();
    if (t) rpcCall("inspect_pin", { target: t });
  });

  document.getElementById("transcript-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("transcript-input");
    const cmd = inp.value.trim();
    if (!cmd) return;
    inp.value = "";
    await rpcCall("eval_command", { command: cmd });
  });

  document.getElementById("btn-srch-inst").addEventListener("click", async () => {
    const res = await rpcCall("search_instances", {
      pattern: document.getElementById("srch-inst-pat").value,
      regex: document.getElementById("srch-inst-rx").checked,
    });
    state.searchInstRows = JSON.parse(res.output || "[]");
    renderSearchTable("srch-inst-results", state.searchInstRows, ["path", "cell", "is_leaf"], "path");
  });

  document.getElementById("btn-srch-pin").addEventListener("click", async () => {
    const res = await rpcCall("search_pins", {
      pattern: document.getElementById("srch-pin-pat").value,
      regex: document.getElementById("srch-pin-rx").checked,
    });
    state.searchPinRows = JSON.parse(res.output || "[]");
    renderSearchTable("srch-pin-results", state.searchPinRows, ["pin", "direction", "net"], "pin");
  });

  document.getElementById("btn-srch-gpin").addEventListener("click", async () => {
    const res = await rpcCall("search_gate_pins", {
      pattern: document.getElementById("srch-gpin-pat").value,
      regex: document.getElementById("srch-gpin-rx").checked,
    });
    state.searchGatePinRows = JSON.parse(res.output || "[]");
    renderSearchTable("srch-gpin-results", state.searchGatePinRows, ["gate_id", "gate_type", "hier_pin"], "hier_pin");
  });
}

function bootstrap() {
  document.querySelectorAll("#pane-pool .viz-pane").forEach((el) => {
    state.panes[el.dataset.window] = el;
  });
  renderAllDocks();
  renderWindowsPopover();
  initResizeGutters();
  wireToolbarAndPaneEvents();
  fetch("/api/state")
    .then((r) => r.json())
    .then((snap) => applySnapshot(snap))
    .catch(() => {});
  connectWebSocket();
}

window.addEventListener("DOMContentLoaded", bootstrap);
