/* Agent MAMA High-Speed Canvas VCD Waveform Viewer & Pattern Loader UI (Phase 80, M102) */

function escHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/**
 * Format VCD binary string according to requested radix (hex | bin | dec | signed).
 */
export function formatBusValue(rawVal, width = 1, radix = "bin") {
  const s = String(rawVal ?? "x").trim().toLowerCase();
  if (width <= 1) return s.toUpperCase();
  if (s.includes("x") || s.includes("z")) return s.toUpperCase();
  const clean = s.replace(/[^01]/g, "");
  if (!clean) return s.toUpperCase();
  if (radix === "bin") return `${width}'b${clean}`;
  let big;
  try {
    big = BigInt("0b" + clean);
  } catch {
    return s;
  }
  if (radix === "hex") return "0x" + big.toString(16).toUpperCase();
  if (radix === "signed") {
    const signBit = 1n << BigInt(Math.max(0, width - 1));
    if (big & signBit) big -= 1n << BigInt(width);
    return big.toString(10);
  }
  return big.toString(10);
}

/**
 * Interactive HTML5 Canvas VCD Waveform & read_patterns Vector Table Controller.
 */
export class WaveformController {
  constructor({ rpcCall, crossProbeSchematic }) {
    this.rpcCall = rpcCall;
    this.crossProbeSchematic = crossProbeSchematic;
    this.activeTab = "wave"; // "wave" | "patterns"
    this.selectedSignal = null;
    this.patternOffset = 0;
    this.patternLimit = 50;
    this.localSlice = null;
    this.localViewStart = null;
    this.localViewEnd = null;
    this.patternPage = null;
  }

  _themeTokens() {
    const cs = getComputedStyle(document.documentElement);
    return {
      bg: cs.getPropertyValue("--bg-input").trim() || "#111827",
      panel: cs.getPropertyValue("--bg-panel").trim() || "#1e293b",
      border: cs.getPropertyValue("--border").trim() || "#334155",
      text: cs.getPropertyValue("--text-main").trim() || "#e2e8f0",
      muted: cs.getPropertyValue("--text-muted").trim() || "#94a3b8",
      accent: cs.getPropertyValue("--accent").trim() || "#38bdf8",
    };
  }

  async jumpToMismatch(mm) {
    const params = mm?.pattern_id !== undefined ? { pattern_id: Number(mm.pattern_id) } : {};
    await this.rpcCall("jump_waveform_mismatch", params).catch(() => {});
    if (mm?.signal) {
      await this.crossProbeSchematic(mm.signal).catch(() => {});
    }
  }

  async fetchWindowSlice(startPs, endPs, signals = null) {
    this.localViewStart = Math.max(0, Math.round(startPs));
    this.localViewEnd = Math.max(this.localViewStart + 10, Math.round(endPs));
    const sl = await this.rpcCall("get_waveform_slice", {
      start_ps: this.localViewStart,
      end_ps: this.localViewEnd,
      signals,
    });
    this.localSlice = sl;
    return sl;
  }

  render(snap) {
    const wave = snap?.waveform || {};
    const statusLbl = document.getElementById("wave-status-lbl");
    const badgesEl = document.getElementById("wave-badges-host");
    const bodyEl = document.getElementById("wave-host-body");
    if (!bodyEl) return;

    const cm = wave.clock_monitor || {};
    const modeTag = String(wave.sim_mode || "none").toUpperCase();
    const cmBadge = cm.available
      ? `<span class="cm-badge ${cm.passed ? "cm-pass" : "cm-fail"}">ClkMon ${cm.passed ? "PASS" : "FAIL"} (edges=${cm.clock_edges_checked}, clkV=${cm.clock_violation_count}, sdfV=${cm.timing_violation_count})</span>`
      : `<span class="cm-badge cm-idle">ClkMon IDLE</span>`;
    const cursorArr = wave.cursors || [];
    let deltaTag = "";
    if (cursorArr.length >= 2) {
      const d = cursorArr[cursorArr.length - 1].time_ps - cursorArr[cursorArr.length - 2].time_ps;
      deltaTag = `<span class="cm-badge">Δt=${d}ps</span>`;
    }
    if (badgesEl) {
      badgesEl.innerHTML = `<span class="pill">${escHtml(modeTag)}</span>${cmBadge}${deltaTag}`;
    }
    if (statusLbl) {
      statusLbl.textContent = wave.loaded
        ? `VCD: ${wave.vcd_path} [${wave.min_time_ps}..${wave.max_time_ps}]ps`
        : "No VCD loaded";
    }

    const activeSlice = this.localSlice || wave.window_slice || {};
    const t0 = this.localViewStart ?? activeSlice.start_time_ps ?? wave.viewport_start_ps ?? 0;
    const t1 = Math.max(t0 + 10, this.localViewEnd ?? activeSlice.end_time_ps ?? wave.viewport_end_ps ?? 10000);

    bodyEl.innerHTML = `
      <div class="wave-subtabs">
        <button type="button" class="btn btn-sm ${this.activeTab === "wave" ? "btn-primary" : ""}" data-wtab="wave">VCD Waveforms</button>
        <button type="button" class="btn btn-sm ${this.activeTab === "patterns" ? "btn-primary" : ""}" data-wtab="patterns">Pattern Vectors (${wave.pattern_set?.total ?? 0})</button>
      </div>
      <div class="${this.activeTab === "wave" ? "wave-split" : "hidden"}">
        <aside class="wave-sig-tree">
          <div class="wave-sec-hdr">Signals (${(wave.signals || []).length})</div>
          <div id="wave-sig-list" class="wave-sig-list"></div>
          <div class="wave-sec-hdr">Mismatches (${(wave.mismatches || []).length})</div>
          <div id="wave-mm-list" class="wave-mm-list"></div>
        </aside>
        <div class="wave-canvas-wrap">
          <canvas id="wave-canvas" class="wave-canvas"></canvas>
        </div>
      </div>
      <div class="${this.activeTab === "patterns" ? "wave-pat-wrap" : "hidden"}">
        <div class="pane-toolbar">
          <input id="pat-file-path" type="text" placeholder="Pattern file (.stil/.wgl/.pat)..." />
          <select id="pat-fmt-select">
            <option value="">Auto</option>
            <option value="stil">STIL</option>
            <option value="wgl">WGL</option>
            <option value="ascii">ASCII</option>
          </select>
          <button id="btn-pat-load" class="btn btn-sm btn-primary" type="button">read_patterns</button>
          <button id="btn-pat-prev" class="btn btn-sm" type="button">◀ Prev</button>
          <button id="btn-pat-next" class="btn btn-sm" type="button">Next ▶</button>
        </div>
        <div id="pat-table-host" class="pane-scroll table-wrap"></div>
      </div>
    `;

    bodyEl.querySelectorAll("[data-wtab]").forEach((btn) =>
      btn.addEventListener("click", () => {
        this.activeTab = btn.dataset.wtab;
        this.render(snap);
      })
    );

    this._renderSignalTree(wave);
    this._renderMismatchList(wave);
    if (this.activeTab === "wave") {
      this._drawWaveformCanvas(wave, activeSlice, t0, t1);
    } else {
      this._renderPatternTable(wave.pattern_set || {});
    }
  }

  _renderSignalTree(wave) {
    const listEl = document.getElementById("wave-sig-list");
    if (!listEl) return;
    const displayed = new Set(wave.displayed_signals || []);
    const sigs = wave.signals || [];
    const radixMap = wave.radix_map || {};
    const defRadix = wave.default_radix || "bin";

    if (!sigs.length) {
      listEl.innerHTML = `<div class="muted">Load a .vcd file to populate Signal Tree.</div>`;
      return;
    }

    listEl.innerHTML = sigs
      .map((s) => {
        const chk = displayed.has(s.key) ? "checked" : "";
        const r = radixMap[s.key] || defRadix;
        return `<div class="wave-sig-row ${this.selectedSignal === s.key ? "selected" : ""}" data-sig="${escHtml(s.key)}">` +
          `<label class="wave-sig-chk"><input type="checkbox" ${chk} data-sig-vis="${escHtml(s.key)}" /> ` +
          `<span>${escHtml(s.scope ? s.scope + "." + s.name : s.name)}</span>` +
          (s.width > 1 ? `<span class="muted">[${s.width - 1}:0] (${escHtml(r)})</span>` : "") +
          `</label></div>`;
      })
      .join("");

    listEl.querySelectorAll("[data-sig-vis]").forEach((cb) =>
      cb.addEventListener("change", (ev) => {
        const k = ev.target.dataset.sigVis;
        this.localSlice = null;
        this.rpcCall(ev.target.checked ? "add_waveform_signals" : "remove_waveform_signals", { signals: [k] });
      })
    );
    listEl.querySelectorAll("[data-sig]").forEach((row) =>
      row.addEventListener("click", () => {
        this.selectedSignal = row.dataset.sig;
        const inp = document.getElementById("wave-sig-radix-target");
        if (inp) inp.value = this.selectedSignal;
      })
    );
  }

  _renderMismatchList(wave) {
    const mmEl = document.getElementById("wave-mm-list");
    if (!mmEl) return;
    const rows = wave.mismatches || [];
    mmEl.innerHTML = rows.length
      ? rows
          .map(
            (m, i) =>
              `<button type="button" class="wave-mm-item" data-mm-idx="${i}">` +
              `Pat ${m.pattern_id} @${m.time_ps}ps — ${escHtml(m.signal)} (exp=${escHtml(m.expected)}, got=${escHtml(m.actual)})` +
              `</button>`
          )
          .join("")
      : `<div class="muted">0 mismatches.</div>`;
    mmEl.querySelectorAll("[data-mm-idx]").forEach((btn) =>
      btn.addEventListener("click", () => {
        this.localSlice = null;
        this.jumpToMismatch(rows[Number(btn.dataset.mmIdx)]);
      })
    );
  }

  _drawWaveformCanvas(wave, slice, t0, t1) {
    const canvas = document.getElementById("wave-canvas");
    if (!canvas) return;
    const wrap = canvas.parentElement;
    const w = Math.max(420, wrap.clientWidth || 640);
    const sigKeys = slice.signals?.length ? slice.signals : wave.displayed_signals || [];
    const laneH = 34;
    const rulerH = 26;
    const labelW = 140;
    const h = Math.max(180, rulerH + Math.max(1, sigKeys.length) * laneH + 16);

    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    const pal = this._themeTokens();
    const span = Math.max(1, t1 - t0);
    const plotW = Math.max(100, w - labelW - 12);
    const toX = (t) => labelW + ((t - t0) / span) * plotW;

    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, w, h);

    // Header ruler + .testproc timeplate cycle grid
    ctx.fillStyle = pal.panel;
    ctx.fillRect(0, 0, w, rulerH);
    ctx.strokeStyle = pal.border;
    ctx.beginPath();
    ctx.moveTo(0, rulerH);
    ctx.lineTo(w, rulerH);
    ctx.stroke();

    const tp = (wave.timeplates || [])[0];
    const cycPeriod = tp && tp.period_ps > 0 ? tp.period_ps : Math.max(100, Math.round(span / 8));
    const firstCyc = Math.floor(t0 / cycPeriod);
    const lastCyc = Math.ceil(t1 / cycPeriod);
    ctx.font = "10px Consolas, monospace";
    for (let c = firstCyc; c <= lastCyc && c - firstCyc <= 80; c++) {
      const cx = toX(c * cycPeriod);
      if (cx < labelW) continue;
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = pal.border;
      ctx.beginPath();
      ctx.moveTo(cx, rulerH);
      ctx.lineTo(cx, h);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = pal.muted;
      ctx.fillText(`C${c}(${c * cycPeriod})`, cx + 3, 16);
    }

    // Group transitions by signal
    const metaByKey = new Map((wave.signals || []).map((s) => [s.key, s]));
    const transMap = new Map(sigKeys.map((k) => [k, []]));
    for (const tr of slice.transitions || []) {
      if (transMap.has(tr.signal)) transMap.get(tr.signal).push(tr);
    }

    sigKeys.forEach((sigKey, idx) => {
      const yTop = rulerH + idx * laneH;
      const yHi = yTop + 7;
      const yMid = yTop + laneH / 2;
      const yLo = yTop + laneH - 7;
      const meta = metaByKey.get(sigKey) || { name: sigKey, width: 1 };
      const width = Number(meta.width || 1);
      const radix = (wave.radix_map || {})[sigKey] || wave.default_radix || "bin";

      // Label gutter
      ctx.fillStyle = idx % 2 === 0 ? pal.panel : pal.bg;
      ctx.fillRect(0, yTop, labelW - 4, laneH);
      ctx.fillStyle = pal.text;
      ctx.fillText(String(meta.name || sigKey).slice(0, 18), 6, yMid + 4);

      let events = [
        { time_ps: t0, value: (slice.initial_values || {})[sigKey] ?? "x" },
        ...(transMap.get(sigKey) || []),
        { time_ps: t1, value: null },
      ];

      // Per-pixel column decimation for dense 10k+ cycle VCD waveforms
      if (width <= 1 && events.length > 400) {
        const decimated = [events[0]];
        let lastPx = Math.round(toX(events[0].time_ps));
        for (let i = 1; i < events.length - 1; i++) {
          const px = Math.round(toX(events[i].time_ps));
          if (px !== lastPx || i === events.length - 2) {
            decimated.push(events[i]);
            lastPx = px;
          }
        }
        decimated.push(events[events.length - 1]);
        events = decimated;
      }

      for (let i = 0; i < events.length - 1; i++) {
        const cur = events[i];
        const nxt = events[i + 1];
        const x1 = Math.max(labelW, toX(cur.time_ps));
        const x2 = Math.min(w - 4, toX(nxt.time_ps));
        if (x2 <= x1) continue;
        const vStr = String(cur.value ?? "x").toLowerCase();

        if (width <= 1) {
          const isX = vStr.includes("x");
          const isZ = vStr.includes("z");
          const yVal = isX || isZ ? yMid : vStr === "1" ? yHi : yLo;
          ctx.strokeStyle = isX ? "#ef4444" : isZ ? "#f59e0b" : vStr === "1" ? "#10b981" : "#64748b";
          ctx.lineWidth = 1.8;
          ctx.beginPath();
          ctx.moveTo(x1, yVal);
          ctx.lineTo(x2, yVal);
          ctx.stroke();
          if (i + 1 < events.length - 1 && nxt.value !== null) {
            const nv = String(nxt.value).toLowerCase();
            const ny = nv.includes("x") || nv.includes("z") ? yMid : nv === "1" ? yHi : yLo;
            ctx.beginPath();
            ctx.moveTo(x2, yVal);
            ctx.lineTo(x2, ny);
            ctx.stroke();
          }
        } else {
          ctx.strokeStyle = pal.accent;
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.moveTo(x1, yMid);
          ctx.lineTo(Math.min(x2, x1 + 4), yHi);
          ctx.lineTo(Math.max(x1 + 4, x2 - 4), yHi);
          ctx.lineTo(x2, yMid);
          ctx.lineTo(Math.max(x1 + 4, x2 - 4), yLo);
          ctx.lineTo(Math.min(x2, x1 + 4), yLo);
          ctx.closePath();
          ctx.stroke();
          if (x2 - x1 > 28) {
            ctx.fillStyle = pal.text;
            ctx.fillText(formatBusValue(vStr, width, radix).slice(0, 14), x1 + 6, yMid + 4);
          }
        }
      }
    });

    // Mismatch red strobe markers
    for (const mm of wave.mismatches || []) {
      const mx = toX(mm.time_ps);
      if (mx < labelW || mx > w) continue;
      ctx.save();
      ctx.strokeStyle = "#ef4444";
      ctx.lineWidth = 2;
      ctx.setLineDash([4, 2]);
      ctx.beginPath();
      ctx.moveTo(mx, rulerH);
      ctx.lineTo(mx, h);
      ctx.stroke();
      ctx.restore();
    }

    // Time Cursors
    for (const cur of wave.cursors || []) {
      const cx = toX(cur.time_ps);
      if (cx < labelW || cx > w) continue;
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(cx, 0);
      ctx.lineTo(cx, h);
      ctx.stroke();
      ctx.fillStyle = "#f59e0b";
      ctx.fillText(`${cur.name}:${cur.time_ps}`, cx + 3, h - 4);
    }

    // Interactive click-to-place cursor + wheel zoom
    canvas.onclick = (ev) => {
      const rect = canvas.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      if (px < labelW) return;
      const tClick = Math.round(t0 + ((px - labelW) / plotW) * span);
      this.rpcCall("add_waveform_cursor", { time_ps: tClick }).catch(() => {});
    };
    canvas.onwheel = async (ev) => {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 0.75 : 1.35;
      const mid = (t0 + t1) / 2;
      const half = Math.max(50, (span * factor) / 2);
      await this.fetchWindowSlice(Math.max(wave.min_time_ps || 0, mid - half), mid + half).catch(() => {});
      this._drawWaveformCanvas(wave, this.localSlice || slice, this.localViewStart ?? t0, this.localViewEnd ?? t1);
    };
  }

  _renderPatternTable(ps) {
    const host = document.getElementById("pat-table-host");
    const page = this.patternPage || ps;
    const vecs = page.vectors || [];
    if (host) {
      host.innerHTML = vecs.length
        ? `<div class="muted">PatternSet: ${escHtml(page.name || "-")} | Fault: ${escHtml(page.fault_type || "-")} | Showing ${vecs.length} / ${page.total}</div>` +
          `<table><thead><tr><th>ID</th><th>Type</th><th>PI Values</th><th>PO Expected</th><th>Cycles</th></tr></thead><tbody>` +
          vecs
            .map(
              (v) =>
                `<tr class="clickable" data-pat-id="${v.pattern_id}">` +
                `<td>${v.pattern_id}</td><td>${escHtml(v.pattern_type)}</td>` +
                `<td><code>${escHtml(v.pi_values)}</code></td><td><code>${escHtml(v.po_expected)}</code></td>` +
                `<td>${v.cycles}</td></tr>`
            )
            .join("") +
          `</tbody></table>`
        : `<div class="muted">No PatternSet loaded. Use read_patterns above to load .stil / .wgl / .pat vectors.</div>`;

      host.querySelectorAll("[data-pat-id]").forEach((tr) =>
        tr.addEventListener("click", () => {
          const pid = Number(tr.dataset.patId);
          this.rpcCall("jump_waveform_mismatch", { pattern_id: pid }).catch(() => {});
        })
      );
    }

    document.getElementById("btn-pat-load")?.addEventListener("click", () => {
      const fp = document.getElementById("pat-file-path")?.value?.trim();
      const fmt = document.getElementById("pat-fmt-select")?.value || "";
      if (fp) this.rpcCall("read_patterns", { file: fp, format: fmt });
    });
    document.getElementById("btn-pat-prev")?.addEventListener("click", async () => {
      this.patternOffset = Math.max(0, this.patternOffset - this.patternLimit);
      this.patternPage = await this.rpcCall("get_pattern_vectors", { offset: this.patternOffset, limit: this.patternLimit });
      this._renderPatternTable(ps);
    });
    document.getElementById("btn-pat-next")?.addEventListener("click", async () => {
      if (this.patternOffset + this.patternLimit < (page.total || 0)) {
        this.patternOffset += this.patternLimit;
        this.patternPage = await this.rpcCall("get_pattern_vectors", { offset: this.patternOffset, limit: this.patternLimit });
        this._renderPatternTable(ps);
      }
    });
  }
}
