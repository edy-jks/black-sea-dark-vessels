"use strict";

/* ====================================================================== helpers */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

function h(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "shipdet-ui" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error(data.error || res.statusText || "Request failed");
  return data;
}

const fmtBytes = (n) => n >= 1e9 ? (n / 1e9).toFixed(2) + " GB" : n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? (n / 1e3).toFixed(0) + " KB" : n + " B";
const fmtNum = (x, d = 3) => (x === null || x === undefined || Number.isNaN(x)) ? "–" : Number(x).toFixed(d);
const fmtPct = (x) => (x === null || x === undefined) ? "–" : (x * 100).toFixed(0) + "%";
function fmtAgo(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  return Math.floor(s / 86400) + " d ago";
}
const fmtElapsed = (sec) => { sec = Math.max(0, Math.floor(sec)); return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0"); };
const shortScene = (id) => id ? id.split("_").slice(0, 5).join("_").replace("_IW_GRDH_1SDV", "") : "";

function toast(message, kind = "") {
  const t = h("div", { class: "toast " + kind, text: message });
  $("#toasts").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 7000 : 3500);
}

/* ====================================================================== state */
const state = {
  status: null, jobId: null, since: 0, pollTimer: null, jobInfo: null,
  queue: [], page: "pipeline", selectedScene: null, scenes: [],
};

const PAGES = {
  pipeline: ["Pipeline", "Run the steps in order. The output appears in the console at the bottom."],
  data: ["Data & scene", "Prepare the GFW reference data and choose the Sentinel-1 scene."],
  settings: ["Settings", "Detector and download parameters. Change one thing at a time."],
  results: ["Results", "Agreement between our detections and the public GFW detections."],
};

const STEPS = [
  { id: "gfw-summary", title: "GFW summary", desc: "Count the GFW detections per scene inside the study area." },
  { id: "search", title: "Search scenes", desc: "Find Sentinel-1 scenes in the Copernicus catalogue that cover the area." },
  { id: "fetch", title: "Fetch chip", desc: "Current scene: calibrate on the Copernicus server and download a small clipped GeoTIFF." },
  { id: "detect", title: "Detect vessels", desc: "Current scene: run the CFAR detector on the VV and VH bands." },
  { id: "validate", title: "Validate vs GFW", desc: "Current scene: match with GFW, compute precision and recall, draw figures and image crops." },
  { id: "batch", title: "Run all scenes", desc: "Fetch, detect and validate every scene that has GFW detections. Takes a few minutes per scene." },
  { id: "analyze", title: "Analyze all scenes", desc: "Pooled metrics, threshold sweep, recall by vessel length and the figures for the paper." },
  { id: "tests", title: "Run tests", desc: "Check that the code behaves as expected (pytest)." },
];
const STATE_LABEL = { ready: "Ready", done: "Done", error: "Failed", blocked: "Waiting", running: "Running" };

/* ====================================================================== navigation */
function showPage(name) {
  state.page = name;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === name));
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + name));
  $("#pageTitle").textContent = PAGES[name][0];
  $("#pageSub").textContent = PAGES[name][1];
  if (name === "data") loadData();
  if (name === "settings") loadSettings();
  if (name === "results") loadResults();
  $(".pages").scrollTop = 0;
}

/* ====================================================================== status + pipeline page */
async function refreshStatus() {
  try {
    state.status = await api("/api/status");
    renderStatus();
  } catch (e) {
    $("#envText").textContent = "Server not reachable";
  }
}

function renderStatus() {
  const s = state.status;
  if (!s) return;
  $("#envText").textContent = "Python " + s.python;

  const run = s.running;
  const pill = $("#runPill");
  pill.className = "pill " + (run ? "running" : "idle");
  $("#runText").textContent = run ? run.label + "…" : "Idle";
  $("#stopBtn").classList.toggle("hidden", !run);
  $("#chainBtn").disabled = !!run;

  $("#heroScene").textContent = s.scene.id || "Not chosen yet. Pick one on the Data & scene page.";
  const meta = [];
  if (s.scene.start) meta.push(s.scene.start.replace("T", " ").replace("Z", " UTC"));
  if (s.aoi) meta.push(`Area ${s.aoi.width_km} × ${s.aoi.height_km} km`);
  $("#heroMeta").textContent = meta.join("  ·  ");

  const box = $("#steps");
  box.replaceChildren(...STEPS.map((m, i) => {
    const st = s.steps[m.id];
    const isRunning = run && run.step === m.id;
    const stateName = isRunning ? "running" : st.state;
    const disabled = !!run || st.state === "blocked";
    return h("div", { class: "card step " + stateName },
      h("div", { class: "step-top" },
        h("div", { class: "step-n", text: String(i + 1) }),
        h("h4", { text: m.title }),
        h("span", { class: "badge " + stateName }, isRunning ? h("span", { class: "spinner" }) : null, STATE_LABEL[stateName])),
      h("p", { text: m.desc }),
      h("div", { class: "step-foot" },
        h("span", { class: st.state === "blocked" ? "hint" : "muted small-text", text: st.state === "blocked" ? st.hint : (st.info || "") }),
        h("button", { class: "btn " + (stateName === "ready" ? "primary" : "ghost") + " small", disabled, onclick: () => runStep(m.id) }, "Run")));
  }));

  $("#fileList").replaceChildren(...s.files.map((f) =>
    h("div", { class: "file-row" },
      h("span", { class: "fdot " + (f.exists ? "on" : "") }),
      h("div", {}, h("div", { class: "file-name", text: f.label }), h("div", { class: "file-path", text: f.path })),
      h("span", { class: "muted small-text", text: f.exists ? fmtBytes(f.size) : "missing" }),
      h("span", { class: "muted small-text", text: f.exists ? fmtAgo(f.mtime) : "" }))));
}

/* ====================================================================== running steps + console */
async function runStep(step, extra = {}) {
  try {
    const r = await api("/api/run", { step, ...extra });
    beginJob(r.id, r.label);
  } catch (e) {
    toast(e.message, "error");
  }
}

function beginJob(id, label) {
  state.jobId = id;
  state.since = 0;
  state.jobInfo = { label, started: Date.now() / 1000 };
  $("#console").replaceChildren();
  setDock(label, "running");
  $("#dock").classList.remove("collapsed");
  refreshStatus();
  poll();
}

async function poll() {
  clearTimeout(state.pollTimer);
  try {
    const j = await api(`/api/job?id=${state.jobId}&since=${state.since}`);
    appendLines(j.lines);
    setLive(j.live);
    state.since = j.next;
    state.jobInfo = { label: j.label, started: j.started, ended: j.ended };
    setDock(j.label, j.status);
    if (j.status === "running") {
      state.pollTimer = setTimeout(poll, 450);
    } else {
      onJobEnd(j);
    }
  } catch (e) {
    state.pollTimer = setTimeout(poll, 1500);
  }
}

function onJobEnd(j) {
  setLive("");
  if (j.status === "done") toast(j.label + " finished", "ok");
  else if (j.status === "cancelled") toast(j.label + " stopped");
  else toast(j.label + " failed. See the console for details.", "error");
  refreshStatus();
  if (state.page === "data") loadData();
  if (state.page === "results") loadResults();
  if (j.status === "done" && state.queue.length) {
    const next = state.queue.shift();
    setTimeout(() => runStep(next), 300);
  } else {
    state.queue = [];
  }
}

function lineClass(t) {
  if (/Traceback|Error|error|failed|FAILED|Could not/.test(t)) return "err";
  if (/WARNING|Warning|warning/.test(t)) return "warn";
  if (/^(Saved|Authorized successfully|TOTAL)|passed|finished|Authenticated/.test(t)) return "ok";
  return "";
}

function renderLine(text, cls) {
  const node = h("div", { class: "ln " + (cls || "") });
  const parts = text.split(/(https?:\/\/[^\s]+)/g);
  for (const part of parts) {
    if (/^https?:\/\//.test(part)) node.append(h("a", { href: part, target: "_blank", rel: "noopener" }, part));
    else node.append(document.createTextNode(part));
  }
  return node;
}

function appendLines(lines) {
  if (!lines.length) return;
  const box = $("#console");
  const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  const live = $("#liveLine");
  for (const l of lines) {
    const node = renderLine(l, lineClass(l));
    live ? box.insertBefore(node, live) : box.append(node);
  }
  if (stick) box.scrollTop = box.scrollHeight;
}

function setLive(text) {
  const box = $("#console");
  let live = $("#liveLine");
  if (!text) { if (live) live.remove(); return; }
  const fresh = renderLine(text, "live");
  fresh.id = "liveLine";
  live ? live.replaceWith(fresh) : box.append(fresh);
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 80) box.scrollTop = box.scrollHeight;
}

function setDock(label, status) {
  $("#dockLabel").textContent = label;
  $("#dockDot").className = "pdot " + status;
  updateElapsed();
}

function updateElapsed() {
  const info = state.jobInfo;
  const el = $("#dockTime");
  if (!info || !info.started) { el.textContent = ""; return; }
  const end = info.ended || Date.now() / 1000;
  el.textContent = fmtElapsed(end - info.started);
}

/* ====================================================================== data page */
async function loadData() {
  if (!state.status) await refreshStatus();
  renderRaw();
  try {
    const [sc, cand] = await Promise.all([api("/api/gfw-scenes"), api("/api/candidates")]);
    state.scenes = sc.scenes;
    renderScenes();
    renderCandidates(cand.rows);
    if (!state.selectedScene && state.scenes.length) {
      const cur = state.scenes.find((s) => s.current) || state.scenes[0];
      selectScene(cur.scene_id);
    } else if (state.selectedScene) {
      selectScene(state.selectedScene);
    }
  } catch (e) {
    toast(e.message, "error");
  }
}

function renderRaw() {
  const files = (state.status && state.status.raw_files) || [];
  const box = $("#rawList");
  if (!files.length) {
    box.replaceChildren(h("div", { class: "empty", text: "No files yet. Copy the monthly GFW files into data/cache/gfw_raw/" }));
    $("#extractBtn").disabled = true;
    return;
  }
  $("#extractBtn").disabled = false;
  box.replaceChildren(...files.map((f) =>
    h("label", { class: "check" },
      h("input", { type: "checkbox", value: f.name }),
      h("span", { class: "grow", text: f.name, title: f.name }),
      h("span", { class: "muted small-text", text: fmtBytes(f.size) }))));
}

function renderScenes() {
  const box = $("#sceneTable");
  if (!state.scenes.length) {
    box.replaceChildren(h("div", { class: "empty", text: "No GFW detections for the study area yet. Extract the area first." }));
    $("#preview").replaceChildren(h("div", { class: "empty", text: "Select a scene to see where its GFW detections are." }));
    return;
  }
  const max = Math.max(...state.scenes.map((s) => s.n));
  const rows = state.scenes.map((s) => h("tr", {
    class: "clickable" + (state.selectedScene === s.scene_id ? " selected" : ""),
    onclick: () => selectScene(s.scene_id),
  },
    h("td", { text: s.date }),
    h("td", { text: s.time + " UTC" }),
    h("td", { class: "mono", text: shortScene(s.scene_id), title: s.scene_id }),
    h("td", {}, h("span", { class: "bar", style: `width:${Math.max(6, (s.n / max) * 70)}px` }), String(s.n)),
    h("td", {}, s.unmatched ? h("span", { class: "badge bad", text: s.unmatched }) : h("span", { class: "muted", text: "0" })),
    h("td", { class: "num", text: s.mean_length_m ? s.mean_length_m + " m" : "–" }),
    h("td", {}, s.current
      ? h("span", { class: "badge ok", text: "✓ Selected" })
      : h("button", { class: "btn ghost small", onclick: (ev) => { ev.stopPropagation(); chooseScene(s.scene_id); } }, "Use this scene"))));
  box.replaceChildren(h("table", {},
    h("thead", {}, h("tr", {}, ...["Date", "Time", "Scene", "Detections", "Unmatched", "Mean length", ""].map((t) => h("th", { text: t })))),
    h("tbody", {}, rows)));
}

function renderCandidates(rows) {
  const box = $("#candTable");
  if (!rows.length) {
    box.replaceChildren(h("div", { class: "empty", text: "Run “Search scenes” to list the Sentinel-1 scenes that cover the area." }));
    return;
  }
  const cur = state.status && state.status.scene.start;
  box.replaceChildren(h("table", {},
    h("thead", {}, h("tr", {}, ...["Satellite", "Start (UTC)", "Orbit", "Covers area", ""].map((t) => h("th", { text: t })))),
    h("tbody", {}, rows.map((r) => {
      const start = String(r.start || "").replace(/\.\d+/, "");
      const same = cur && start === cur;
      return h("tr", {},
        h("td", { text: String(r.platform || "").replace(/^sentinel-/i, "Sentinel-").replace(/-(\d)([a-z])$/, (m, a, b) => "-" + a + b.toUpperCase()) }),
        h("td", { class: "mono", text: start.replace("T", " ").replace("Z", "") }),
        h("td", { text: r.orbit_state || "" }),
        h("td", {}, h("span", { class: "badge " + (String(r.covers_aoi) === "True" ? "ok" : "bad"), text: String(r.covers_aoi) === "True" ? "Yes" : "No" })),
        h("td", {}, same
          ? h("span", { class: "badge ok", text: "Selected" })
          : h("button", { class: "btn ghost small", onclick: () => chooseScene(r.scene_id, start, String(r.end || "").replace(/\.\d+/, "")) }, "Use this scene")));
    }))));
}

async function chooseScene(id, start, end) {
  try {
    await api("/api/set-scene", { scene_id: id, start, end });
    toast("Scene saved to the settings", "ok");
    await refreshStatus();
    loadData();
  } catch (e) {
    toast(e.message, "error");
  }
}

const CAT_COLORS = { cargo: "#4f6bf6", other: "#9b6bf0", fishing: "#14a35a", unmatched: "#e03e4c", unknown: "#98a2b3" };

async function selectScene(id) {
  state.selectedScene = id;
  $$("#sceneTable tbody tr").forEach((tr, i) => tr.classList.toggle("selected", state.scenes[i] && state.scenes[i].scene_id === id));
  try {
    const { points } = await api("/api/gfw-points?scene=" + encodeURIComponent(id));
    drawPreview(points, id);
  } catch (e) { /* ignore */ }
}

function drawPreview(points, id) {
  const aoi = state.status && state.status.aoi;
  const box = $("#preview");
  $("#previewTitle").textContent = shortScene(id);
  if (!aoi) { box.replaceChildren(h("div", { class: "empty", text: "Study area not available" })); return; }
  const W = 520, H = Math.round(W * (aoi.height_km / aoi.width_km)), pad = 26, padL = 46;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W + padL + pad} ${H + pad * 2}`);
  const add = (tag, attrs, text) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text) n.textContent = text;
    svg.append(n);
    return n;
  };
  add("rect", { x: padL, y: pad, width: W, height: H, rx: 10, fill: "none", stroke: "currentColor", "stroke-opacity": .25 });
  add("text", {
    x: padL + W / 2,
    y: 17,
    "font-size": 12,
    "font-weight": 650,
    "text-anchor": "middle",
    fill: "currentColor"
  }, "Study area · GFW vessel detections");

  add("text", {
    x: padL + W / 2,
    y: pad + 14,
    "font-size": 10.5,
    "text-anchor": "middle",
    fill: "currentColor",
    "fill-opacity": .55
  }, "North ↑");
  for (let i = 1; i < 4; i++) {
    add("line", { x1: padL + (W * i) / 4, y1: pad, x2: padL + (W * i) / 4, y2: pad + H, stroke: "currentColor", "stroke-opacity": .08 });
    add("line", { x1: padL, y1: pad + (H * i) / 4, x2: padL + W, y2: pad + (H * i) / 4, stroke: "currentColor", "stroke-opacity": .08 });
  }
  add("text", { x: padL, y: pad + H + 18, "font-size": 11, fill: "currentColor", "fill-opacity": .6 }, aoi.west.toFixed(2) + "° E");
  add("text", { x: padL + W, y: pad + H + 18, "font-size": 11, "text-anchor": "end", fill: "currentColor", "fill-opacity": .6 }, aoi.east.toFixed(2) + "° E");
  add("text", { x: padL - 6, y: pad + 4, "font-size": 11, "text-anchor": "end", fill: "currentColor", "fill-opacity": .6 }, aoi.north.toFixed(2));
  add("text", { x: padL - 6, y: pad + H, "font-size": 11, "text-anchor": "end", fill: "currentColor", "fill-opacity": .6 }, aoi.south.toFixed(2));
  const used = new Set();
  for (const p of points) {
    const x = padL + ((p.lon - aoi.west) / (aoi.east - aoi.west)) * W;
    const y = pad + H - ((p.lat - aoi.south) / (aoi.north - aoi.south)) * H;
    const length = p.length_m ? Math.min(28, 8 + p.length_m / 8) : 10;
    const width = Math.max(4, length * 0.22);
    const color = CAT_COLORS[p.category] || CAT_COLORS.unknown;

    used.add(p.category);

    // Small top-down vessel silhouette
    const vessel = add("g", {
      transform: `translate(${x.toFixed(1)} ${y.toFixed(1)})`,
      "fill-opacity": .82
    });

    add("path", {
      d: `
    M 0 ${-length / 2}
    L ${width / 2} ${length * 0.18}
    L ${width * 0.38} ${length / 2}
    L ${-width * 0.38} ${length / 2}
    L ${-width / 2} ${length * 0.18}
    Z
  `,
      fill: color,
      stroke: "#fff",
      "stroke-width": 1.2
    });

    vessel.append(svg.lastChild);

    vessel.append(
      Object.assign(document.createElementNS(ns, "title"), {
        textContent: `${p.category}${p.length_m ? ", " + Math.round(p.length_m) + " m" : ""}`
      })
    );
  }
  box.replaceChildren(svg);
  box.style.color = "var(--text)";
  $("#legend").replaceChildren(...[...used].map((c) => h("span", {}, h("i", { style: `background:${CAT_COLORS[c] || CAT_COLORS.unknown}` }), c)),
    h("span", { text: points.length + " detections · circle size = vessel length" }));
}

async function checkChip() {
  const box = $("#chipInfo");
  box.textContent = "Reading the chip…";
  try {
    const c = await api("/api/chip-stats");
    if (c.error) { box.replaceChildren(h("div", { class: "empty", text: c.error })); return; }
    const tiles = h("div", { class: "tiles" },
      ...[["Size", c.size_mb + " MB"], ["Pixels", `${c.width} × ${c.height}`], ["Pixel size", c.res_m + " m"], ["Bands", c.bands], ["CRS", c.crs]]
        .map(([k, v]) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: String(v) }))));
    const rows = c.stats.map((s) => {
      const plausible = s.median_db !== undefined && s.median_db < -5 && s.median_db > -40;
      return h("tr", {},
        h("td", { text: s.band }),
        h("td", { class: "num", text: s.nan_pct + " %" }),
        h("td", { class: "num", text: s.median_db !== undefined ? s.median_db + " dB" : "–" }),
        h("td", { class: "num", text: s.p1_db !== undefined ? s.p1_db + " dB" : "–" }),
        h("td", { class: "num", text: s.p999_db !== undefined ? s.p999_db + " dB" : "–" }),
        h("td", {}, h("span", { class: "badge " + (plausible && s.nan_pct < 5 ? "ok" : "warn"), text: plausible && s.nan_pct < 5 ? "Looks plausible" : "Check values" })));
    });
    box.replaceChildren(tiles, h("table", {},
      h("thead", {}, h("tr", {}, ...["Band", "No data", "Median", "1st pct", "99.9th pct", ""].map((t, i) => h("th", { class: i > 0 && i < 5 ? "num" : "", text: t })))),
      h("tbody", {}, rows)));
  } catch (e) {
    box.textContent = e.message;
  }
}

/* ====================================================================== settings page */
const SETTINGS = [
  {
    title: "Scene", fields: [
      { key: "pilot.scene_id", label: "Scene ID", wide: true, ph: "S1A_IW_GRDH_1SDV_..." },
      { key: "pilot.scene_start", label: "Scene start (UTC)", ph: "2026-06-15T15:52:29Z", hint: "Format YYYY-MM-DDTHH:MM:SSZ" },
      { key: "pilot.scene_end", label: "Scene end (UTC)", ph: "2026-06-15T15:52:54Z" },
      { key: "search.start", label: "Search from", ph: "YYYY-MM-DD" },
      { key: "search.end", label: "Search to", ph: "YYYY-MM-DD" },
    ]
  },
  {
    title: "Download", fields: [
      { key: "fetch.resolution_m", label: "Pixel size (m)", type: "number", step: 1, hint: "10 m is the finest. Larger pixels give a smaller file." },
    ]
  },
  {
    title: "Detector (CFAR)", fields: [
      { key: "cfar.guard_px", label: "Guard window (px)", type: "number", step: 2, hint: "Odd number. 41 px = 410 m at 10 m pixels." },
      { key: "cfar.background_px", label: "Background window (px)", type: "number", step: 2, hint: "Odd number, larger than the guard window." },
      { key: "cfar.k", label: "Threshold k", type: "number", step: 0.5, hint: "Higher = fewer false alarms, more missed vessels." },
      { key: "cfar.min_db.VV", label: "Minimum VV (dB)", type: "number", step: 0.5, hint: "Pixels darker than this are never flagged." },
      { key: "cfar.min_db.VH", label: "Minimum VH (dB)", type: "number", step: 0.5 },
      { key: "cfar.min_pixels", label: "Minimum pixels", type: "number", step: 1, hint: "Smaller groups are discarded." },
      { key: "cfar.max_pixels", label: "Maximum pixels", type: "number", step: 10 },
      { key: "cfar.merge_dilate_px", label: "Merge distance (px)", type: "number", step: 1, hint: "Flagged pixels this close are one vessel." },
    ]
  },
  {
    title: "Validation", fields: [
      { key: "validate.primary_distance_m", label: "Main match radius (m)", type: "number", step: 10, hint: "Must be one of the radii below." },
      { key: "validate.match_distances_m", label: "Match radii (m)", hint: "Comma separated, for example 100, 200, 300" },
    ]
  },
];

const dig = (obj, path) => path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);

async function loadSettings() {
  try {
    const { config } = await api("/api/config");
    const form = $("#settingsForm");
    form.replaceChildren(...SETTINGS.map((g) =>
      h("div", { class: "card form-card" },
        h("div", { class: "card-head" }, h("h3", { text: g.title })),
        h("div", { class: "form-grid" }, g.fields.map((f) => {
          let v = dig(config, f.key);
          if (Array.isArray(v)) v = v.join(", ");
          return h("div", { class: "field" + (f.wide ? " wide" : "") },
            h("label", { for: "f-" + f.key, text: f.label }),
            h("input", { id: "f-" + f.key, "data-key": f.key, "data-orig": v == null ? "" : String(v), type: f.type || "text", step: f.step, placeholder: f.ph || "", value: v == null ? "" : String(v) }),
            f.hint ? h("div", { class: "fh", text: f.hint }) : null);
        })))));
  } catch (e) {
    toast(e.message, "error");
  }
}

async function saveSettings() {
  const values = {};
  $$("#settingsForm input").forEach((inp) => {
    if (inp.value !== inp.dataset.orig) values[inp.dataset.key] = inp.value.trim();
  });
  if (!Object.keys(values).length) { toast("Nothing changed"); return; }
  try {
    await api("/api/config", { values });
    toast("Settings saved", "ok");
    loadSettings();
    refreshStatus();
  } catch (e) {
    toast(e.message, "error");
  }
}

/* ====================================================================== results page */
const fmtCell = (v) => v == null ? "–" : (typeof v === "number" && !Number.isInteger(v) ? v.toFixed(3) : String(v));

const collapseButton = (body, collapsed = true) => {
  const button = h("button", {
    class: "collapse-btn",
    type: "button",
    title: collapsed ? "Expand" : "Collapse",
    "aria-expanded": String(!collapsed)
  }, h("span", { class: "collapse-arrow", text: collapsed ? "↓" : "↑" }));

  button.addEventListener("click", (e) => {
    e.stopPropagation();
    const nowCollapsed = body.classList.toggle("collapsed");
    button.setAttribute("aria-expanded", String(!nowCollapsed));
    button.title = nowCollapsed ? "Expand" : "Collapse";
    button.querySelector(".collapse-arrow").textContent = nowCollapsed ? "↓" : "↑";
  });
  return button;
};

const metricRow = (name, v) => h("div", { class: "metric" },
  h("div", { class: "top" },
    h("span", { class: "name", text: name }),
    h("span", { class: "val", text: fmtPct(v) })),
  h("div", { class: "track" },
    h("div", { class: "fill", style: `width:${v == null ? 0 : Math.round(v * 100)}%` })));

function kpiCard(title, badge, m, extra = [], collapsed = true) {
  const body = h("div", { class: "collapsible-body" + (collapsed ? " collapsed" : "") },
    metricRow("Precision", m.precision),
    metricRow("Recall", m.recall),
    metricRow("F1 score", m.f1),
    h("div", { class: "counts" },
      h("span", { class: "badge ok", text: m.tp + " matched" }),
      h("span", { class: "badge bad", text: m.fp + " ours only" }),
      h("span", { class: "badge warn", text: m.fn + " GFW only" }),
      ...extra));

  return h("div", { class: "card kpi" },
    h("div", { class: "card-head kpi-head" },
      h("h3", {}, title, h("span", { class: "badge", text: badge })),
      collapseButton(body, collapsed)),
    body);
}

function tableNode(cols, rows) {
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, cols.map(([, t], i) => h("th", { class: i > 1 ? "num" : "", text: t })))),
    h("tbody", {}, rows.map((m) => h("tr", {}, cols.map(([k], i) =>
      h("td", { class: i > 1 ? "num" : "", text: fmtCell(m[k]) })))))));
}

function collapsibleCard(title, node, collapsed = true) {
  const body = h("div", { class: "collapsible-body" + (collapsed ? " collapsed" : "") }, node);
  return h("div", { class: "card" },
    h("div", { class: "card-head collapsible-head" },
      h("h3", { text: title }),
      collapseButton(body, collapsed)),
    body);
}

const galleryOf = (figs) => h("div", { class: "gallery" }, figs.map((f) =>
  h("div", { class: "card shot", onclick: () => openLightbox(f.url + "?t=" + f.mtime) },
    h("img", { src: f.url + "?t=" + f.mtime, alt: f.label, loading: "lazy" }),
    h("div", { class: "cap" },
      h("span", { text: f.label }),
      h("span", { class: "muted small-text", text: "Click to enlarge" })))));

const introBlock = (title, text) => h("div", { class: "results-intro" },
  h("h3", { text: title }),
  h("p", { class: "muted", text }));

const sectionHead = (title, sub) => h("div", { class: "section-head" },
  h("h2", { text: title }),
  h("p", { class: "muted", text: sub }));

const METRIC_COLS = [
  ["polarisation", "Band"], ["max_distance_m", "Radius (m)"], ["n_ours", "Ours"], ["n_gfw", "GFW"],
  ["tp", "TP"], ["fp", "FP"], ["fn", "FN"], ["precision", "Precision"], ["recall", "Recall"], ["f1", "F1"],
  ["recall_ais_matched", "Recall AIS-matched"], ["recall_ais_unmatched", "Recall AIS-unmatched"]
];
const SELECTED_COLS = [
  ["polarisation", "Band"], ["k_selected", "Chosen k"], ["tuning_scenes", "Tuning scenes"], ["test_scenes", "Test scenes"],
  ["test_n_gfw", "GFW vessels (test)"], ["test_precision", "Precision (test)"], ["test_recall", "Recall (test)"], ["test_f1", "F1 (test)"]
];
const PER_SCENE_COLS = [
  ["scene", "Scene"], ["polarisation", "Band"], ["n_ours", "Ours"], ["n_gfw", "GFW"], ["tp", "TP"], ["fp", "FP"], ["fn", "FN"],
  ["precision", "Precision"], ["recall", "Recall"], ["f1", "F1"]
];

async function loadResults() {
  const box = $("#resultsBody");
  try {
    const r = await api("/api/results");
    const S = r.summary;
    const sections = [];

    /* ---- all scenes: the headline result of the paper ---- */
    if (S.pooled.length) {
      sections.push(sectionHead("All scenes", `Pooled over every processed scene, match radius ${r.primary_distance_m} m`));
      sections.push(h("div", { class: "kpis" }, S.pooled.map((m) =>
        kpiCard(m.polarisation + " band",
          S.per_scene.filter((x) => x.polarisation === m.polarisation).length + " scenes", m, [], false))));
      if (S.selected.length) {
        sections.push(collapsibleCard("Threshold k chosen on the tuning scenes and checked on the other scenes",
          tableNode(SELECTED_COLS, S.selected), false));
      }
      if (S.figures.length) {
        sections.push(introBlock("Summary figures",
          "Precision and recall against the threshold, and recall by vessel length and category. Click an image to enlarge it."));
        sections.push(galleryOf(S.figures));
      }
      sections.push(collapsibleCard("Per scene", tableNode(PER_SCENE_COLS, S.per_scene), true));
    }

    /* ---- the scene currently chosen ---- */
    if (r.metrics.length || r.figures.length) {
      sections.push(sectionHead("Current scene", r.scene ? r.scene.split("_").slice(0, 5).join("_") : ""));
      if (r.figures.length) {
        sections.push(introBlock("Detection results",
          "These graphics show the detection results produced by the pipeline for this scene, including image crops of matched, extra and missed vessels. Click an image to enlarge it."));
        sections.push(galleryOf(r.figures));
      }
      const primary = r.metrics.filter((m) => m.max_distance_m === r.primary_distance_m);
      sections.push(h("div", { class: "kpis" }, primary.map((m) =>
        kpiCard(m.polarisation + " band", "match radius " + m.max_distance_m + " m", m,
          r.counts[m.polarisation] != null
            ? [h("span", { class: "badge", text: r.counts[m.polarisation] + " detections found" })]
            : [], true))));
      sections.push(collapsibleCard("All metrics", tableNode(METRIC_COLS, r.metrics), true));
    }

    if (!sections.length) {
      box.replaceChildren(h("div", { class: "card state-empty" },
        h("h3", { text: "No results yet" }),
        h("p", { class: "muted", text: "Run Detect and Validate for one scene, or Run all scenes and then Analyze all scenes on the Pipeline page. The numbers and figures will appear here." })));
      return;
    }

    sections.push(h("div", { class: "note" },
      h("b", {}, "How to read this. "),
      "GFW detections are a reference, not ground truth. “Ours only” also contains vessels GFW does not report (small boats), so precision is a lower bound. " +
      "The threshold k is chosen on the tuning scenes and reported on different scenes, so the test numbers are not tuned on themselves. " +
      "With only a few reference detections per scene these numbers show whether the pipeline works, not how good it is."));

    box.replaceChildren(...sections.map((n, i) => {
      if (i) n.style.marginTop = "18px";
      return n;
    }));
  } catch (e) {
    box.replaceChildren(
      h("div", { class: "card state-empty" },
        h("h3", { text: "Could not load results" }),
        h("p", { class: "muted", text: e.message })));
  }
}

function openLightbox(src) {
  $("#lightbox img").src = src;
  $("#lightbox").classList.remove("hidden");
}

/* ====================================================================== wiring */
function applyTheme(theme) {
  if (theme) document.documentElement.setAttribute("data-theme", theme);
  else document.documentElement.removeAttribute("data-theme");
}

function init() {
  try { applyTheme(localStorage.getItem("dw-theme")); } catch (_) { /* storage unavailable */ }

  $$(".nav-item").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));
  $("#chainBtn").addEventListener("click", () => { state.queue = ["validate"]; runStep("detect"); });
  $("#stopBtn").addEventListener("click", async () => { state.queue = []; try { await api("/api/cancel", {}); } catch (e) { toast(e.message, "error"); } });
  $("#extractBtn").addEventListener("click", () => {
    const files = $$("#rawList input:checked").map((i) => i.value);
    if (!files.length) { toast("Tick at least one file first", "error"); return; }
    runStep("extract", { files });
  });
  $("#searchBtn").addEventListener("click", () => runStep("search"));
  $("#chipBtn").addEventListener("click", checkChip);
  $("#saveBtn").addEventListener("click", saveSettings);
  $("#lightbox").addEventListener("click", () => $("#lightbox").classList.add("hidden"));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#lightbox").classList.add("hidden"); });

  $("#dockHead").addEventListener("click", () => $("#dock").classList.toggle("collapsed"));
  $("#copyBtn").addEventListener("click", async (e) => {
    e.stopPropagation();
    const text = $$("#console .ln").map((n) => n.textContent).join("\n");
    try { await navigator.clipboard.writeText(text); toast("Output copied", "ok"); } catch (_) { toast("Could not copy", "error"); }
  });
  $("#clearBtn").addEventListener("click", (e) => { e.stopPropagation(); $("#console").replaceChildren(); });
  $("#themeBtn").addEventListener("click", () => {
    const dark = document.documentElement.getAttribute("data-theme") === "dark" ||
      (!document.documentElement.getAttribute("data-theme") && matchMedia("(prefers-color-scheme: dark)").matches);
    const next = dark ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem("dw-theme", next); } catch (_) { /* ignore */ }
  });
  $("#quitBtn").addEventListener("click", async () => {
    if (!confirm("Stop the console? Running steps will be stopped.")) return;
    try { await api("/api/quit", {}); } catch (_) { /* server closes the connection */ }
    $("#goodbye").classList.remove("hidden");
  });

  showPage("pipeline");
  refreshStatus().then(async () => {
    const run = state.status && state.status.running;
    if (run) { /* a step is already running (page reloaded): follow it */
      beginJob(await currentJobId(), run.label);
    }
  });
  setInterval(() => { if (!state.status || !state.status.running) refreshStatus(); }, 5000);
  setInterval(updateElapsed, 1000);
}

async function currentJobId() {
  return state.status && state.status.running ? state.status.running.id : state.jobId;
}

init();