/* Agent MAMA Interactive Flat & Hierarchical SVG Schematic Engine + DRC Callouts (Phase 79, M101) */

const SVG_NS = "http://www.w3.org/2000/svg";

export const HIGHLIGHT_COLORS = {
  1: "#f59e0b", // Amber
  2: "#22d3ee", // Cyan
  3: "#a855f7", // Purple
  4: "#10b981", // Emerald
  5: "#f43f5e", // Rose
  6: "#3b82f6", // Blue
  7: "#eab308", // Gold
  8: "#ec4899", // Pink
};

const SYMBOL_W = 86;
const SYMBOL_H = 44;

function svgEl(tag, attrs = {}, text = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) el.setAttribute(k, String(v));
  }
  if (text !== null) el.textContent = String(text);
  return el;
}

function escText(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/**
 * Sugiyama layered graph layout:
 * 1) Cycle-break sequential feedback edges via DFS
 * 2) Topological rank/layer assignment
 * 3) 2-sweep barycentric crossing minimization
 * 4) Coordinate assignment with configurable spacing
 */
export function computeSugiyamaLayout(nodes, edges, opts = {}) {
  const layerSpacing = Number(opts.layer_spacing || 156);
  const nodeSpacing = Number(opts.node_spacing || 76);
  const idList = nodes.map((n) => n.id);
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const outAdj = new Map(idList.map((id) => [id, []]));
  const inAdj = new Map(idList.map((id) => [id, []]));

  for (const e of edges) {
    if (!nodeMap.has(e.src) || !nodeMap.has(e.dst) || e.src === e.dst) continue;
    outAdj.get(e.src).push(e.dst);
  }

  // 1) Remove feedback back-edges using DFS recursion stack
  const color = new Map(); // 0=unvisited, 1=visiting, 2=done
  const dagEdges = [];
  function dfs(u) {
    color.set(u, 1);
    for (const v of outAdj.get(u) || []) {
      const c = color.get(v) || 0;
      if (c === 0) {
        dagEdges.push([u, v]);
        dfs(v);
      } else if (c === 2) {
        dagEdges.push([u, v]);
      }
    }
    color.set(u, 2);
  }
  for (const id of idList) {
    if (!color.has(id)) dfs(id);
  }

  const dagOut = new Map(idList.map((id) => [id, []]));
  const dagIn = new Map(idList.map((id) => [id, []]));
  const indeg = new Map(idList.map((id) => [id, 0]));
  for (const [u, v] of dagEdges) {
    dagOut.get(u).push(v);
    dagIn.get(v).push(u);
    indeg.set(v, (indeg.get(v) || 0) + 1);
  }

  // 2) Topological rank assignment
  const layer = new Map(idList.map((id) => [id, 0]));
  const q = idList.filter((id) => (indeg.get(id) || 0) === 0);
  let qi = 0;
  while (qi < q.length) {
    const u = q[qi++];
    for (const v of dagOut.get(u) || []) {
      layer.set(v, Math.max(layer.get(v) || 0, (layer.get(u) || 0) + 1));
      indeg.set(v, (indeg.get(v) || 0) - 1);
      if (indeg.get(v) === 0) q.push(v);
    }
  }

  const layers = [];
  for (const id of idList) {
    const l = layer.get(id) || 0;
    while (layers.length <= l) layers.push([]);
    layers[l].push(id);
  }

  // 3) 2-sweep barycentric crossing minimization
  const indexInLayer = new Map();
  const refreshIdx = () => {
    layers.forEach((grp) => grp.forEach((id, idx) => indexInLayer.set(id, idx)));
  };
  refreshIdx();

  for (let pass = 0; pass < 2; pass++) {
    for (let l = 1; l < layers.length; l++) {
      layers[l].sort((a, b) => {
        const pa = dagIn.get(a) || [];
        const pb = dagIn.get(b) || [];
        const ba = pa.length ? pa.reduce((s, x) => s + (indexInLayer.get(x) || 0), 0) / pa.length : 9999;
        const bb = pb.length ? pb.reduce((s, x) => s + (indexInLayer.get(x) || 0), 0) / pb.length : 9999;
        return ba - bb;
      });
      refreshIdx();
    }
    for (let l = layers.length - 2; l >= 0; l--) {
      layers[l].sort((a, b) => {
        const ca = dagOut.get(a) || [];
        const cb = dagOut.get(b) || [];
        const ba = ca.length ? ca.reduce((s, x) => s + (indexInLayer.get(x) || 0), 0) / ca.length : 9999;
        const bb = cb.length ? cb.reduce((s, x) => s + (indexInLayer.get(x) || 0), 0) / cb.length : 9999;
        return ba - bb;
      });
      refreshIdx();
    }
  }

  // 4) Position assignment
  const pos = new Map();
  const maxRows = layers.reduce((m, g) => Math.max(m, g.length), 1);
  const totalH = Math.max(260, maxRows * nodeSpacing + 90);
  const totalW = Math.max(460, layers.length * layerSpacing + 140);

  layers.forEach((grp, lIdx) => {
    const colH = grp.length * nodeSpacing;
    const yStart = Math.max(42, (totalH - colH) / 2);
    grp.forEach((id, rIdx) => {
      pos.set(id, {
        x: 48 + lIdx * layerSpacing,
        y: yStart + rIdx * nodeSpacing,
        w: SYMBOL_W,
        h: SYMBOL_H,
        layer: lIdx,
      });
    });
  });

  return { pos, width: totalW, height: totalH, layers };
}

/**
 * IEEE 91-1984 / compact SVG gate symbol geometry inside (0..86, 0..44) local box.
 */
function buildSymbolShape(gateType, style = "ieee") {
  const gt = String(gateType || "BUF").toUpperCase();
  const g = svgEl("g", { class: "sch-symbol-shape" });

  if (style === "compact" || gt === "RAM" || gt === "DFF" || gt === "SDFF" || gt === "DLAT" || gt === "ICG") {
    g.appendChild(svgEl("rect", { x: 8, y: 2, width: 70, height: 40, rx: gt === "ICG" ? 6 : 3, class: "sch-body" }));
    if (gt === "DFF" || gt === "SDFF") {
      // IEEE clock triangle on lower-left pin
      g.appendChild(svgEl("polyline", { points: "8,28 16,32 8,36", class: "sch-clk-tri" }));
    }
    if (gt === "SDFF") {
      g.appendChild(svgEl("text", { x: 14, y: 15, class: "sch-pin-lbl" }, "D / SI"));
    } else if (gt === "ICG") {
      g.appendChild(svgEl("text", { x: 43, y: 16, "text-anchor": "middle", class: "sch-pin-lbl" }, "ICG"));
    } else if (gt === "RAM") {
      g.appendChild(svgEl("line", { x1: 8, y1: 12, x2: 78, y2: 12, class: "sch-detail-line" }));
    }
    return g;
  }

  if (gt === "PI" || gt === "PO") {
    const pts = gt === "PI" ? "10,10 64,10 78,22 64,34 10,34" : "10,22 24,10 76,10 76,34 24,34";
    g.appendChild(svgEl("polygon", { points: pts, class: "sch-body" }));
    return g;
  }

  if (gt === "MUX" || gt === "MUX2") {
    g.appendChild(svgEl("polygon", { points: "18,2 68,10 68,34 18,42", class: "sch-body" }));
    return g;
  }

  if (gt === "INV" || gt === "BUF" || gt === "TSD") {
    g.appendChild(svgEl("polygon", { points: "14,4 66,22 14,40", class: "sch-body" }));
    if (gt === "INV") g.appendChild(svgEl("circle", { cx: 71, cy: 22, r: 4.5, class: "sch-bubble" }));
    if (gt === "TSD") g.appendChild(svgEl("line", { x1: 40, y1: 2, x2: 40, y2: 13, class: "sch-detail-line" }));
    return g;
  }

  if (gt === "AND" || gt === "NAND") {
    g.appendChild(svgEl("path", { d: "M 14 4 L 46 4 A 18 18 0 0 1 46 40 L 14 40 Z", class: "sch-body" }));
    if (gt === "NAND") g.appendChild(svgEl("circle", { cx: 69, cy: 22, r: 4.5, class: "sch-bubble" }));
    return g;
  }

  if (gt === "OR" || gt === "NOR" || gt === "XOR" || gt === "XNOR") {
    if (gt === "XOR" || gt === "XNOR") {
      g.appendChild(svgEl("path", { d: "M 10 4 Q 20 22 10 40", class: "sch-detail-line", fill: "none" }));
    }
    g.appendChild(svgEl("path", { d: "M 16 4 Q 26 22 16 40 L 44 40 Q 64 36 68 22 Q 64 8 44 4 Z", class: "sch-body" }));
    if (gt === "NOR" || gt === "XNOR") g.appendChild(svgEl("circle", { cx: 73, cy: 22, r: 4.5, class: "sch-bubble" }));
    return g;
  }

  g.appendChild(svgEl("rect", { x: 10, y: 4, width: 66, height: 36, rx: 4, class: "sch-body" }));
  return g;
}

/**
 * Interactive Schematic Controller for Flat + Hierarchical Views & DRC Callouts.
 */
export class SchematicController {
  constructor({ rpcCall, crossProbe, openHdl }) {
    this.rpcCall = rpcCall;
    this.crossProbe = crossProbe;
    this.openHdl = openHdl;
    this.zoom = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.hierScope = null;
    this.ctxMenu = null;
    this._ensureContextMenu();
  }

  _ensureContextMenu() {
    let menu = document.getElementById("sch-context-menu");
    if (!menu) {
      menu = document.createElement("div");
      menu.id = "sch-context-menu";
      menu.className = "popover sch-ctx-menu hidden";
      document.body.appendChild(menu);
    }
    this.ctxMenu = menu;
    window.addEventListener("click", () => menu.classList.add("hidden"));
  }

  _showContextMenu(clientX, clientY, node, selectedFirst) {
    const menu = this.ctxMenu;
    const target = node.hier_instance || node.name || node.id;
    const swatches = Object.entries(HIGHLIGHT_COLORS)
      .map(
        ([idx, col]) =>
          `<button type="button" class="hl-swatch" data-ctx-hl="${idx}" style="background:${col}" title="Highlight color ${idx}"></button>`
      )
      .join("");

    menu.innerHTML = `
      <div class="ctx-header">${escText(node.gate_type)}: ${escText(target)}</div>
      <button type="button" class="ctx-btn" data-ctx-act="forward">Trace Forward (add_schematic_connections)</button>
      <button type="button" class="ctx-btn" data-ctx-act="backward">Trace Backward (add_schematic_connections)</button>
      ${selectedFirst && selectedFirst !== target ? `<button type="button" class="ctx-btn" data-ctx-act="path">Trace Path from ${escText(selectedFirst)}</button>` : ""}
      <button type="button" class="ctx-btn" data-ctx-act="${node.collapsed ? "expand" : "collapse"}">${node.collapsed ? "Expand Cone" : "Collapse Cone"}</button>
      <div class="ctx-swatch-row">${swatches}<button type="button" class="btn btn-sm" data-ctx-act="unhl">Off</button></div>
      <button type="button" class="ctx-btn" data-ctx-act="callout">Add Callout Box</button>
      <button type="button" class="ctx-btn" data-ctx-act="inspect">Inspect Pin Data</button>
      ${node.span ? `<button type="button" class="ctx-btn" data-ctx-act="hdl">Open in HDL Viewer</button>` : ""}
      <button type="button" class="ctx-btn" data-ctx-act="dofile">Write Schematic Dofile</button>
    `;
    menu.style.left = `${Math.min(window.innerWidth - 250, clientX)}px`;
    menu.style.top = `${Math.min(window.innerHeight - 280, clientY)}px`;
    menu.classList.remove("hidden");

    menu.querySelectorAll("[data-ctx-hl]").forEach((btn) =>
      btn.addEventListener("click", () => {
        this.rpcCall("highlight_schematic", { objects: [target], color: Number(btn.dataset.ctxHl) });
      })
    );
    menu.querySelectorAll("[data-ctx-act]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const act = btn.dataset.ctxAct;
        if (act === "forward" || act === "backward") {
          await this.rpcCall("add_schematic_connections", { target, direction: act });
        } else if (act === "path" && selectedFirst) {
          await this.rpcCall("add_schematic_path", { from: selectedFirst, to: target });
        } else if (act === "expand") {
          await this.rpcCall("expand_cone", { target });
        } else if (act === "collapse") {
          await this.rpcCall("collapse_cone", { target });
        } else if (act === "unhl") {
          await this.rpcCall("unhighlight_schematic", { objects: [target] });
        } else if (act === "callout") {
          await this.rpcCall("add_schematic_callout", { target, title: node.gate_type, text: `Pinned note on ${target}` });
        } else if (act === "inspect") {
          await this.crossProbe(node.hier_pin || target, node.hier_pin ? "pin" : "instance");
        } else if (act === "hdl" && node.span) {
          await this.openHdl(node.span.file, node.span.line);
        } else if (act === "dofile") {
          await this.rpcCall("write_schematic_dofile", {});
        }
      })
    );
  }

  fit() {
    this.zoom = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.rpcCall("fit_schematic", {}).catch(() => {});
  }

  renderFlat(container, snap) {
    if (!container) return;
    const sch = snap?.schematic;
    const flat = sch?.flat || { nodes: [], edges: [] };
    const nodes = flat.nodes || [];
    const edges = flat.edges || [];
    const callouts = sch?.callouts || [];
    const gr = snap?.gate_report || {};
    const style = snap?.visualizer?.preferences?.symbol_style || "ieee";
    const selInsts = new Set(snap?.visualizer?.selection?.instances || []);
    const selPins = new Set(snap?.visualizer?.selection?.pins || []);

    if (!nodes.length) {
      container.innerHTML = `<div class="muted">Flat Schematic Canvas Ready (load design or click a DRC to trace failing cone).</div>`;
      return;
    }

    const layout = computeSugiyamaLayout(nodes, edges, sch?.layout_options || {});
    container.innerHTML = "";
    container.classList.add("sch-stage-host");

    const svg = svgEl("svg", {
      class: "sch-svg",
      viewBox: `0 0 ${layout.width} ${layout.height}`,
      "data-testid": "flat-schematic-svg",
    });

    const defs = svgEl("defs");
    const marker = svgEl("marker", { id: "sch-arrow", viewBox: "0 0 10 10", refX: "8", refY: "5", markerWidth: "6", markerHeight: "6", orient: "auto" });
    marker.appendChild(svgEl("path", { d: "M 0 1 L 8 5 L 0 9 z", class: "sch-arrowhead" }));
    defs.appendChild(marker);
    svg.appendChild(defs);

    const viewport = svgEl("g", {
      class: "sch-viewport",
      transform: `translate(${this.panX} ${this.panY}) scale(${this.zoom})`,
    });
    svg.appendChild(viewport);

    // Track traced edges & colors
    const edgeColorMap = new Map();
    for (const tr of [...(sch?.traced_connections || []), ...(sch?.traced_paths || [])]) {
      for (const [u, v] of tr.edges || []) {
        edgeColorMap.set(`gate:${u}->gate:${v}`, tr.color || 1);
      }
    }
    const fanoutCounts = new Map();
    edges.forEach((e) => fanoutCounts.set(e.src, (fanoutCounts.get(e.src) || 0) + 1));

    // Manhattan Orthogonal Wire Routing
    const wiresGroup = svgEl("g", { class: "sch-wires" });
    edges.forEach((e, idx) => {
      const sp = layout.pos.get(e.src);
      const dp = layout.pos.get(e.dst);
      if (!sp || !dp) return;
      const sx = sp.x + sp.w - 4;
      const sy = sp.y + sp.h / 2;
      const ex = dp.x + 8;
      const ey = dp.y + dp.h / 2;
      const channelOffset = ((idx % 5) - 2) * 8;
      let d;
      if (sx <= ex) {
        const mx = Math.round((sx + ex) / 2 + channelOffset);
        d = `M ${sx} ${sy} L ${mx} ${sy} L ${mx} ${ey} L ${ex} ${ey}`;
      } else {
        // Sequential feedback loop route neatly underneath
        const loopY = Math.max(sp.y, dp.y) + sp.h + 18 + (idx % 3) * 8;
        d = `M ${sx} ${sy} L ${sx + 16} ${sy} L ${sx + 16} ${loopY} L ${ex - 16} ${loopY} L ${ex - 16} ${ey} L ${ex} ${ey}`;
      }
      const trCol = edgeColorMap.get(`${e.src}->${e.dst}`);
      const wireAttrs = {
        d,
        class: `sch-wire${trCol ? " sch-wire-traced" : ""}`,
        "marker-end": "url(#sch-arrow)",
      };
      if (trCol && HIGHLIGHT_COLORS[trCol]) wireAttrs.stroke = HIGHLIGHT_COLORS[trCol];
      wiresGroup.appendChild(svgEl("path", wireAttrs));
      if ((fanoutCounts.get(e.src) || 0) > 1) {
        wiresGroup.appendChild(svgEl("circle", { cx: sx + 8, cy: sy, r: 3, class: "sch-junction" }));
      }
    });
    viewport.appendChild(wiresGroup);

    // Gate Symbol Nodes + Gate Report Badges
    const firstSelected = Array.from(selInsts)[0] || null;
    const nodesGroup = svgEl("g", { class: "sch-nodes" });
    for (const n of nodes) {
      const p = layout.pos.get(n.id);
      if (!p) continue;
      const isSel = selInsts.has(n.hier_instance) || selInsts.has(n.name) || (n.hier_pin && selPins.has(n.hier_pin));
      const coneClass = n.cone_role ? ` cone-${n.cone_role}` : "";
      const g = svgEl("g", {
        class: `sch-node${isSel ? " selected" : ""}${coneClass}${n.collapsed ? " collapsed" : ""}`,
        transform: `translate(${p.x} ${p.y})`,
        "data-node-id": n.id,
        "data-inst": n.hier_instance || n.name,
      });

      const sym = buildSymbolShape(n.gate_type, style);
      if (n.highlight_color && HIGHLIGHT_COLORS[n.highlight_color]) {
        sym.style.stroke = HIGHLIGHT_COLORS[n.highlight_color];
        sym.style.strokeWidth = "2.5";
      }
      g.appendChild(sym);

      // Gate Type & Instance Name Labels (zoom LOD: hide verbose labels below 0.45x)
      const lowDetail = this.zoom < 0.45;
      g.appendChild(svgEl("text", { x: p.w / 2, y: 26, "text-anchor": "middle", class: "sch-gate-type" }, n.gate_type));
      if (!lowDetail) {
        g.appendChild(svgEl("text", { x: p.w / 2, y: p.h + 13, "text-anchor": "middle", class: "sch-inst-lbl" }, n.hier_instance || n.name));
      }

      // Gate Report Pin Badges (shift / capture)
      if (!lowDetail && ((gr.shift !== false && n.shift_value) || (gr.capture && n.capture_value))) {
        const badges = [];
        if (gr.shift !== false && n.shift_value) badges.push(`S:${n.shift_value}`);
        if (gr.capture && n.capture_value) badges.push(`C:${n.capture_value}`);
        const badgeText = badges.join(" ");
        const bg = svgEl("rect", { x: p.w - 6, y: -11, width: Math.max(24, badgeText.length * 6.5 + 8), height: 15, rx: 3, class: "sch-badge-bg" });
        const tx = svgEl("text", { x: p.w - 2, y: 0, class: "sch-badge-txt" }, badgeText);
        g.appendChild(bg);
        g.appendChild(tx);
      }

      g.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const tgt = n.hier_pin || n.hier_instance || n.name;
        this.crossProbe(tgt, n.hier_pin ? "pin" : "instance");
        if (n.span) this.openHdl(n.span.file, n.span.line).catch(() => {});
      });
      g.addEventListener("contextmenu", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        this._showContextMenu(ev.clientX, ev.clientY, n, firstSelected);
      });
      nodesGroup.appendChild(g);
    }
    viewport.appendChild(nodesGroup);
    container.appendChild(svg);

    if (flat.lod_truncated && flat.total_gates) {
      const lodBadge = document.createElement("div");
      lodBadge.className = "sch-lod-badge muted";
      lodBadge.textContent = `LOD: showing ${nodes.length} of ${flat.total_gates} gates`;
      container.appendChild(lodBadge);
    }

    // Floating Expandable / Collapsible DRC Callout Boxes
    if (callouts.length) {
      const overlay = document.createElement("div");
      overlay.className = "sch-callouts-layer";
      for (const c of callouts) {
        const box = document.createElement("div");
        box.className = `sch-callout sev-${c.severity || "error"} ${c.expanded === false ? "callout-collapsed" : "callout-expanded"}`;
        box.dataset.calloutId = c.id;
        box.innerHTML =
          `<div class="callout-head">` +
          `<strong>${escText(c.title || "Callout")}</strong>` +
          `<span class="callout-actions">` +
          (c.hdl_span ? `<button type="button" class="btn-icon" data-co-hdl title="Open in HDL Viewer">HDL</button>` : "") +
          `<button type="button" class="btn-icon" data-co-toggle title="Toggle">▾</button>` +
          `<button type="button" class="btn-icon" data-co-close title="Dismiss">×</button>` +
          `</span></div>` +
          `<div class="callout-body">${escText(c.text || "")}` +
          (c.remediation ? `<div class="callout-rem">Fix: ${escText(c.remediation)}</div>` : "") +
          `</div>`;
        box.querySelector("[data-co-toggle]").addEventListener("click", () => {
          box.classList.toggle("callout-collapsed");
          box.classList.toggle("callout-expanded");
        });
        box.querySelector("[data-co-close]").addEventListener("click", () => {
          this.rpcCall("remove_schematic_callout", { id: c.id }).catch(() => {});
        });
        const hdlBtn = box.querySelector("[data-co-hdl]");
        if (hdlBtn && c.hdl_span) {
          hdlBtn.addEventListener("click", () => this.openHdl(c.hdl_span.file, c.hdl_span.line));
        }
        overlay.appendChild(box);
      }
      container.appendChild(overlay);
    }

    // Minimap Corner Viewport Widget
    const minimap = document.createElement("div");
    minimap.className = "sch-minimap";
    const mmSvg = svgEl("svg", { viewBox: `0 0 ${layout.width} ${layout.height}`, class: "sch-minimap-svg" });
    for (const n of nodes) {
      const p = layout.pos.get(n.id);
      if (!p) continue;
      mmSvg.appendChild(
        svgEl("rect", {
          x: p.x,
          y: p.y,
          width: p.w,
          height: p.h,
          class: `mm-node${n.cone_role === "seed" ? " mm-seed" : ""}`,
        })
      );
    }
    const mmView = svgEl("rect", {
      x: Math.max(0, -this.panX / this.zoom),
      y: Math.max(0, -this.panY / this.zoom),
      width: layout.width / this.zoom,
      height: layout.height / this.zoom,
      class: "mm-viewport",
    });
    mmSvg.appendChild(mmView);
    minimap.appendChild(mmSvg);
    container.appendChild(minimap);

    // Wheel Zoom & Drag Pan on SVG Canvas
    svg.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 0.9;
      this.zoom = Math.max(0.25, Math.min(3.5, this.zoom * factor));
      viewport.setAttribute("transform", `translate(${this.panX} ${this.panY}) scale(${this.zoom})`);
    });
    svg.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || ev.target.closest(".sch-node")) return;
      const sx = ev.clientX;
      const sy = ev.clientY;
      const px0 = this.panX;
      const py0 = this.panY;
      const move = (mEv) => {
        this.panX = px0 + (mEv.clientX - sx);
        this.panY = py0 + (mEv.clientY - sy);
        viewport.setAttribute("transform", `translate(${this.panX} ${this.panY}) scale(${this.zoom})`);
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    });
  }

  renderHierarchical(container, breadcrumbEl, snap) {
    if (!container) return;
    const hier = snap?.schematic?.hierarchical;
    const modules = hier?.modules || [];
    if (!modules.length) {
      if (breadcrumbEl) breadcrumbEl.textContent = "Top: -";
      container.innerHTML = `<div class="muted">No hierarchical modules loaded.</div>`;
      return;
    }
    const activeName = this.hierScope && modules.some((m) => m.name === this.hierScope)
      ? this.hierScope
      : hier.top_module || modules[0].name;
    const mod = modules.find((m) => m.name === activeName) || modules[0];

    if (breadcrumbEl) {
      breadcrumbEl.innerHTML = `Scope: <strong>${escText(mod.name)}</strong>` +
        (mod.name !== hier.top_module ? ` <button type="button" id="btn-hier-top" class="btn btn-sm">Back to ${escText(hier.top_module)}</button>` : "");
      const backBtn = breadcrumbEl.querySelector("#btn-hier-top");
      if (backBtn) {
        backBtn.addEventListener("click", () => {
          this.hierScope = hier.top_module;
          this.renderHierarchical(container, breadcrumbEl, snap);
        });
      }
    }

    const children = mod.children || [];
    const subNodes = [
      ...mod.ports.filter((p) => p.direction === "input").map((p) => ({ id: `in:${p.name}`, name: p.name, gate_type: "PI", hier_instance: p.name })),
      ...children.map((ch) => ({
        id: `ch:${ch.name}`,
        name: ch.name,
        gate_type: ch.is_leaf ? ch.cell_or_module : `MOD:${ch.cell_or_module}`,
        hier_instance: ch.name,
        is_submod: !ch.is_leaf,
        target_mod: ch.cell_or_module,
        span: ch.span,
      })),
      ...mod.ports.filter((p) => p.direction !== "input").map((p) => ({ id: `out:${p.name}`, name: p.name, gate_type: "PO", hier_instance: p.name })),
    ];

    const subEdges = [];
    const inPorts = subNodes.filter((n) => n.gate_type === "PI");
    const outPorts = subNodes.filter((n) => n.gate_type === "PO");
    const mid = subNodes.filter((n) => n.gate_type !== "PI" && n.gate_type !== "PO");
    if (inPorts.length && mid.length) {
      inPorts.forEach((pi, i) => subEdges.push({ src: pi.id, dst: mid[i % mid.length].id }));
    }
    if (outPorts.length && mid.length) {
      outPorts.forEach((po, i) => subEdges.push({ src: mid[i % mid.length].id, dst: po.id }));
    }

    const layout = computeSugiyamaLayout(subNodes, subEdges, { layer_spacing: 170, node_spacing: 74 });
    container.innerHTML = "";
    const svg = svgEl("svg", { class: "sch-svg", viewBox: `0 0 ${layout.width} ${layout.height}` });
    for (const e of subEdges) {
      const sp = layout.pos.get(e.src);
      const dp = layout.pos.get(e.dst);
      if (!sp || !dp) continue;
      const sx = sp.x + sp.w;
      const sy = sp.y + sp.h / 2;
      const ex = dp.x;
      const ey = dp.y + dp.h / 2;
      const mx = Math.round((sx + ex) / 2);
      svg.appendChild(svgEl("path", { d: `M ${sx} ${sy} L ${mx} ${sy} L ${mx} ${ey} L ${ex} ${ey}`, class: "sch-wire" }));
    }
    for (const n of subNodes) {
      const p = layout.pos.get(n.id);
      if (!p) continue;
      const g = svgEl("g", { class: `sch-node${n.is_submod ? " sch-submod" : ""}`, transform: `translate(${p.x} ${p.y})` });
      g.appendChild(svgEl("rect", { x: 0, y: 0, width: p.w + 16, height: p.h, rx: 4, class: "sch-body" }));
      g.appendChild(svgEl("text", { x: (p.w + 16) / 2, y: 18, "text-anchor": "middle", class: "sch-gate-type" }, n.gate_type));
      g.appendChild(svgEl("text", { x: (p.w + 16) / 2, y: 34, "text-anchor": "middle", class: "sch-inst-lbl" }, n.name));
      g.addEventListener("click", () => {
        if (n.is_submod && modules.some((m) => m.name === n.target_mod)) {
          this.hierScope = n.target_mod;
          this.renderHierarchical(container, breadcrumbEl, snap);
        } else {
          this.crossProbe(n.name, "instance");
          if (n.span) this.openHdl(n.span.file, n.span.line).catch(() => {});
        }
      });
      svg.appendChild(g);
    }
    container.appendChild(svg);
  }
}
