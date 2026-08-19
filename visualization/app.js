"use strict";

const RUN_REFRESH_MS = 10 * 60 * 1000;

const state = {
  runsPayload: null,
  boardData: null,
  boardMetric: "overall",
  boardHarnesses: new Set(),
  boardSources: new Set(),
  boardFiltersInitialized: false,
  runDetails: new Map(),
  transcripts: new Map(),
  taskDefinitions: new Map(),
  compareData: null,
  compareRunIds: [],
  runSort: { key: "name", direction: "desc" },
  taskFilters: { modality: "all", grading: "all", anomaly: "all" },
  taskSort: { key: "task_id", direction: "asc" },
  taskPage: 1,
  pageSize: 40,
  transcriptQuery: "",
  lastRunsFingerprint: "",
  lastBoardFingerprint: "",
};

const app = document.getElementById("app");
const toastRegion = document.getElementById("toastRegion");

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "htmlFor") node.htmlFor = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "checked" || key === "disabled" || key === "open") node[key] = Boolean(value);
    else node.setAttribute(key, String(value));
  }
  const items = Array.isArray(children) ? children : [children];
  for (const child of items) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function svgEl(tag, attrs = {}, children = []) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "text") node.textContent = String(value);
    else node.setAttribute(key, String(value));
  }
  const items = Array.isArray(children) ? children : [children];
  for (const child of items) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function clear(node = app) { node.replaceChildren(); }
function safeObject(value) { return value && typeof value === "object" && !Array.isArray(value) ? value : {}; }
function safeArray(value) { return Array.isArray(value) ? value : []; }
function number(value, fallback = 0) { return Number.isFinite(Number(value)) ? Number(value) : fallback; }
function formatNumber(value, digits = 0) { return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: digits }).format(number(value)); }
function formatScore(value) { return number(value).toFixed(3).replace(/0+$/, "").replace(/\.$/, ""); }
function formatPercent(value) { return `${(number(value) * 100).toFixed(1)}%`; }
function formatTime(seconds) {
  const n = number(seconds);
  if (n >= 3600) return `${(n / 3600).toFixed(1)}h`;
  if (n >= 60) return `${(n / 60).toFixed(1)}m`;
  return `${n.toFixed(n < 10 ? 2 : 1)}s`;
}
function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}
function jsonText(value) { try { return JSON.stringify(value, null, 2); } catch { return String(value); } }
function lower(value) { return String(value ?? "").toLocaleLowerCase(); }

function scoreColor(value) {
  const score = Math.max(.1, Math.min(.9, number(value)));
  const stops = [
    { score: .1, rgb: [185, 28, 28] },
    { score: .5, rgb: [161, 98, 7] },
    { score: .9, rgb: [21, 128, 61] },
  ];
  const start = score <= .5 ? stops[0] : stops[1];
  const end = score <= .5 ? stops[1] : stops[2];
  const ratio = (score - start.score) / (end.score - start.score);
  const rgb = start.rgb.map((channel, index) => Math.round(channel + (end.rgb[index] - channel) * ratio));
  return `rgb(${rgb.join(", ")})`;
}

async function api(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" }, cache: "no-store" });
  let payload;
  try { payload = await response.json(); } catch { payload = { error: `HTTP ${response.status}` }; }
  if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  return payload;
}

function toast(message) {
  const node = el("div", { class: "toast", text: message });
  toastRegion.append(node);
  window.setTimeout(() => node.remove(), 4200);
}

function route() {
  const raw = location.hash.replace(/^#/, "") || "runs";
  const parts = raw.split("/").map(decodeURIComponent);
  if (parts[0] === "run" && parts[1] && parts[2] === "trial" && parts[3]) return { page: "trial", runId: parts[1], trialId: parts[3] };
  if (parts[0] === "run" && parts[1]) return { page: "run", runId: parts[1] };
  if (parts[0] === "board") return { page: "board" };
  if (parts[0] === "compare") return { page: "compare" };
  return { page: "runs" };
}

function setActiveNav(page) {
  const active = page === "compare" || page === "board" ? page : "runs";
  document.querySelectorAll("[data-nav]").forEach(node => node.classList.toggle("active", node.dataset.nav === active));
}

function pageHead(eyebrow, title, subtitle, actions = []) {
  return el("div", { class: "page-head" }, [
    el("div", {}, [el("span", { class: "eyebrow", text: eyebrow }), el("h1", { text: title }), el("p", { text: subtitle })]),
    el("div", { class: "head-actions" }, actions),
  ]);
}

function metricCard(label, value, hint, cls = "", valueStyle = "") {
  return el("article", { class: `metric-card ${cls}`.trim() }, [
    el("span", { class: "label", text: label }),
    el("strong", { class: "value", style: valueStyle, text: value }),
    el("span", { class: "hint", text: hint }),
  ]);
}

function badge(text, cls = "") { return el("span", { class: `badge ${cls}`.trim(), text }); }

function runLabel(run) { return `${run.name} · ${String(run.model).replace(/^custom\//, "")} · ${run.harness}`; }
function runTimeLabel(run) {
  const match = String(run.name || "").match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})/);
  if (match) return `${match[1]}-${match[2]}-${match[3]} ${match[4]}:${match[5]}`;
  return formatDate(run.timestamp || run.updated_at);
}

async function loadRuns({ silent = false } = {}) {
  try {
    const payload = await api("/api/runs");
    const fingerprint = safeArray(payload.runs).map(r => `${r.run_id}:${r.updated_at}:${r.total_runs}`).join("|");
    const changed = fingerprint !== state.lastRunsFingerprint;
    state.runsPayload = payload;
    state.lastRunsFingerprint = fingerprint;
    document.getElementById("liveText").textContent = `已刷新 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    if (changed && silent) {
      state.runDetails.clear();
      const current = route();
      if (current.page === "runs" || current.page === "run" || current.page === "compare") await renderRoute();
    }
    return payload;
  } catch (error) {
    document.getElementById("liveText").textContent = "刷新失败";
    if (!silent) throw error;
    toast(`自动刷新失败：${error.message}`);
    return null;
  }
}

async function loadBoard({ silent = false } = {}) {
  try {
    const payload = await api("/api/board");
    const oldHarnesses = safeArray(state.boardData?.filters?.harnesses);
    const oldSources = safeArray(state.boardData?.filters?.sources);
    const hadAllHarnesses = !state.boardFiltersInitialized || oldHarnesses.every(value => state.boardHarnesses.has(value));
    const hadAllSources = !state.boardFiltersInitialized || oldSources.every(value => state.boardSources.has(value));
    if (hadAllHarnesses) state.boardHarnesses = new Set(safeArray(payload.filters?.harnesses));
    if (hadAllSources) state.boardSources = new Set(safeArray(payload.filters?.sources));
    state.boardFiltersInitialized = true;
    const fingerprint = safeArray(payload.points)
      .map(point => `${point.point_id}:${point.updated_at}:${point.tasks_completed}:${jsonText(point.scores)}`)
      .join("|");
    const changed = fingerprint !== state.lastBoardFingerprint;
    state.boardData = payload;
    state.lastBoardFingerprint = fingerprint;
    document.getElementById("liveText").textContent = `已刷新 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    if (changed && silent && route().page === "board") await renderRoute();
    return payload;
  } catch (error) {
    document.getElementById("liveText").textContent = "刷新失败";
    if (!silent) throw error;
    toast(`Board 自动刷新失败：${error.message}`);
    return null;
  }
}

async function getRun(runId) {
  if (!state.runDetails.has(runId)) state.runDetails.set(runId, await api(`/api/runs/${encodeURIComponent(runId)}`));
  return state.runDetails.get(runId);
}

async function getTranscript(runId, trialId) {
  const key = `${runId}/${trialId}`;
  if (!state.transcripts.has(key)) state.transcripts.set(key, await api(`/api/runs/${encodeURIComponent(runId)}/trials/${encodeURIComponent(trialId)}/transcript`));
  return state.transcripts.get(key);
}

async function getTaskDefinition(runId, trialId) {
  const key = `${runId}/${trialId}`;
  if (!state.taskDefinitions.has(key)) state.taskDefinitions.set(key, await api(`/api/runs/${encodeURIComponent(runId)}/trials/${encodeURIComponent(trialId)}/task`));
  return state.taskDefinitions.get(key);
}

function warningNotice(warnings) {
  if (!safeArray(warnings).length) return document.createDocumentFragment();
  const first = warnings[0];
  return el("div", { class: "notice" }, [
    el("strong", { text: `有 ${warnings.length} 个数据提示` }),
    el("span", { text: `${first.path}: ${first.message}` }),
  ]);
}

function overallMetrics(runs) {
  const totalTasks = runs.reduce((sum, run) => sum + number(run.total_runs), 0);
  const weightedScore = totalTasks ? runs.reduce((sum, run) => sum + number(run.avg_score) * number(run.total_runs), 0) / totalTasks : 0;
  const passed = runs.reduce((sum, run) => sum + number(run.passed), 0);
  const errors = runs.reduce((sum, run) => sum + number(run.errors?.total), 0);
  const tokens = runs.reduce((sum, run) => sum + number(run.usage?.total_tokens), 0);
  return el("div", { class: "metrics-grid" }, [
    metricCard("Runs", formatNumber(runs.length), "检测到的结果文件"),
    metricCard("Trials", formatNumber(totalTasks), `${formatNumber(new Set(runs.map(r => r.model)).size)} 个模型`),
    metricCard("Weighted score", formatScore(weightedScore), "按 trial 数加权", "accent", `color:${scoreColor(weightedScore)}`),
    metricCard("Passed", formatNumber(passed), totalTasks ? formatPercent(passed / totalTasks) : "0%"),
    metricCard("Errors", formatNumber(errors), "执行状态错误", errors ? "danger" : ""),
    metricCard("Tokens", formatNumber(tokens), "prompt + completion"),
  ]);
}

const RUN_COLUMNS = [
  ["name", "Time"],
  ["model", "Model"],
  ["harness", "Harness"],
  ["avg_score", "Score"],
  ["pass_rate", "Pass rate"],
  ["total_runs", "Trials"],
  ["avg_execution_time", "Avg time"],
  ["updated_at", "Updated"],
];

const MODEL_COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

function modelDisplayName(model) {
  return String(model ?? "").replace(/^custom\//i, "");
}

function sortedRuns(runs) {
  const { key, direction } = state.runSort;
  const numeric = new Set(["avg_score", "pass_rate", "total_runs", "avg_execution_time"]);
  return [...runs].sort((a, b) => {
    const comparison = key === "model"
      ? MODEL_COLLATOR.compare(modelDisplayName(a.model), modelDisplayName(b.model))
      : numeric.has(key)
      ? number(a[key]) - number(b[key])
      : String(a[key] ?? "").localeCompare(String(b[key] ?? ""), "zh-CN");
    if (comparison) return comparison * (direction === "asc" ? 1 : -1);
    const tieBreak = String(a.harness ?? "").localeCompare(String(b.harness ?? ""), "zh-CN")
      || String(a.relative_path ?? "").localeCompare(String(b.relative_path ?? ""), "zh-CN");
    return tieBreak * (direction === "asc" ? 1 : -1);
  });
}

function runColumnHeader(key, label, rerender) {
  const active = state.runSort.key === key;
  return el("button", {
    class: "run-column-header",
    text: `${label}${active ? (state.runSort.direction === "asc" ? " ↑" : " ↓") : ""}`,
    "aria-label": `Sort by ${label}`,
    onClick: () => {
      state.runSort = active
        ? { key, direction: state.runSort.direction === "asc" ? "desc" : "asc" }
        : { key, direction: key === "name" || key === "updated_at" ? "desc" : "asc" };
      rerender();
    },
  });
}

function runCard(run) {
  const card = el("article", { class: "run-card", tabindex: "0", role: "link" }, [
    el("div", { class: "run-field run-time" }, [
      el("strong", { class: "mono", text: runTimeLabel(run) }),
      el("span", {
        class: run.has_user_only_transcript ? "run-file has-user-only-transcript" : "run-file",
        title: run.relative_path,
        text: run.relative_path,
      }),
    ]),
    el("div", { class: "run-field" }, [el("strong", { text: modelDisplayName(run.model) })]),
    el("div", { class: "run-field" }, [el("strong", { text: run.harness })]),
    el("div", { class: "run-stat" }, [el("strong", { class: "score", style: `color:${scoreColor(run.avg_score)}`, text: formatScore(run.avg_score) })]),
    el("div", { class: "run-stat" }, [el("strong", { text: formatPercent(run.pass_rate) })]),
    el("div", { class: "run-stat" }, [el("strong", { text: formatNumber(run.total_runs) })]),
    el("div", { class: "run-stat" }, [el("strong", { text: formatTime(run.avg_execution_time) })]),
    el("div", { class: "run-stat" }, [el("strong", { text: formatDate(run.updated_at) })]),
    el("span", { class: "chevron", text: "›" }),
  ]);
  const open = () => { location.hash = `run/${encodeURIComponent(run.run_id)}`; };
  card.addEventListener("click", open);
  card.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
  return card;
}

function runList(runs) {
  const sorted = sortedRuns(runs);
  const rerender = () => app.querySelector(".runs-panel")?.replaceWith(runList(runs));
  return el("section", { class: "panel runs-panel" }, [
    el("div", { class: "panel-head" }, [el("h2", { text: "Runs" }), el("span", { class: "subtle", text: `${runs.length} 个结果文件` })]),
    el("div", { class: "run-list" }, [
      el("div", { class: "run-list-header" }, [
        ...RUN_COLUMNS.map(([key, label]) => runColumnHeader(key, label, rerender)),
        el("span", { "aria-hidden": "true" }),
      ]),
      ...sorted.map(runCard),
    ]),
  ]);
}

async function renderRuns() {
  setActiveNav("runs");
  const payload = state.runsPayload || await loadRuns();
  const runs = safeArray(payload.runs);
  clear();
  app.append(
    pageHead("Local results", "Evaluation runs", `${payload.results_dir} · 原始文件只读`, [
      el("button", { class: "btn", text: "立即刷新", onClick: async () => { await loadRuns(); await renderRuns(); } }),
      el("a", { class: "btn primary", href: "#compare", text: "比较 runs" }),
    ]),
    warningNotice(payload.warnings),
    overallMetrics(runs),
  );
  if (!runs.length) {
    app.append(el("div", { class: "panel empty-state" }, [el("p", { text: "未发现符合 PawBench schema 的结果 JSON。" })]));
    return;
  }
  app.append(runList(runs));
}

const BOARD_METRIC_NAMES = { overall: "Overall", L1: "L1", L2: "L2", L3: "L3" };
const LOCAL_CHART_MIN_TASKS = 80;
const BOARD_HARNESS_COLORS = {
  openclaw: "#df7e8c",
  hermes: "#9277c8",
  qwenpaw: "#63a9d8",
};
const BOARD_PALETTE = ["#6cab91", "#7d9ed8", "#cf83aa", "#c38e73"];
const RUN_METRIC_COLORS = {
  overall: "#66758c",
  L1: "#348f78",
  L2: "#c9783f",
  L3: "#aa5d87",
};

function boardHarnessColor(harness, harnesses) {
  const key = lower(harness);
  if (BOARD_HARNESS_COLORS[key]) return BOARD_HARNESS_COLORS[key];
  return BOARD_PALETTE[Math.max(0, harnesses.indexOf(harness)) % BOARD_PALETTE.length];
}

function runMetricColor(metric) {
  return RUN_METRIC_COLORS[metric] || RUN_METRIC_COLORS.overall;
}

function harnessShapeClass(harness) {
  const shape = lower(harness);
  return ["openclaw", "hermes", "qwenpaw"].includes(shape) ? shape : "other";
}

function harnessMarker(node, harness, x, y, radius, attrs = {}) {
  const shape = lower(harness);
  if (shape === "hermes") {
    return node.append(svgEl("path", { d: `M ${x} ${y - radius} L ${x + radius} ${y} L ${x} ${y + radius} L ${x - radius} ${y} Z`, ...attrs }));
  }
  if (shape === "qwenpaw") {
    const side = radius * .9;
    return node.append(svgEl("path", { d: `M ${x} ${y - radius} L ${x + side} ${y + radius * .7} L ${x - side} ${y + radius * .7} Z`, ...attrs }));
  }
  if (shape !== "openclaw") {
    return node.append(svgEl("rect", { x: x - radius * .78, y: y - radius * .78, width: radius * 1.56, height: radius * 1.56, rx: 1.5, ...attrs }));
  }
  return node.append(svgEl("circle", { cx: x, cy: y, r: radius, ...attrs }));
}

function boardFilterToggle(group, value, label, onChange) {
  const input = el("input", { type: "checkbox", checked: group.has(value) });
  input.addEventListener("change", () => {
    if (input.checked) group.add(value);
    else group.delete(value);
    onChange();
  });
  return el("label", { class: "board-check" }, [input, el("span", { text: label })]);
}

function boardMetricSelector(onChange) {
  return el("div", { class: "board-segments", role: "group", "aria-label": "Board score metric" },
    Object.entries(BOARD_METRIC_NAMES).map(([metric, label]) => el("button", {
      class: `board-segment ${state.boardMetric === metric ? "active" : ""}`,
      type: "button",
      text: label,
      onClick: () => { state.boardMetric = metric; onChange(); },
    })),
  );
}

function boardTooltipContent(point) {
  const metrics = Object.entries(BOARD_METRIC_NAMES).map(([metric, label]) => {
    const value = point.scores?.[metric];
    return el("div", {}, [el("span", { text: label }), el("strong", { text: value === null || value === undefined ? "—" : formatPercent(value) })]);
  });
  const source = point.source === "local" ? "Local result" : "Submission";
  const sizeStatus = point.size?.size_status === "declared" ? "declared" : point.size?.size_status;
  return [
    el("div", { class: "board-tooltip-head" }, [
      el("strong", { text: point.display_name }),
      badge(`${point.harness} · ${source}`, "info"),
    ]),
    el("div", { class: "board-tooltip-scores" }, metrics),
    el("div", { class: "board-tooltip-meta" }, [
      el("span", { text: `Tasks  ${point.tasks_completed}/${point.tasks_total}${point.partial ? " · partial" : ""}` }),
      el("span", { text: `Size  ${point.size?.size_label || "Unknown"}${sizeStatus && sizeStatus !== "unknown" ? ` · ${sizeStatus}` : ""}` }),
      el("span", { text: `Updated  ${formatDate(point.updated_at)}` }),
      point.tasks_errored || point.tasks_missing ? el("span", { text: `Errors ${point.tasks_errored || 0} · missing ${point.tasks_missing || 0}` }) : null,
      point.run_id ? el("span", { class: "board-tooltip-action", text: "Click to open this run" }) : null,
    ]),
  ];
}

function boardChart(points, allHarnesses) {
  const width = 1120;
  const height = 620;
  const top = 34;
  const bottom = 510;
  const left = 72;
  const smallEnd = 590;
  const largeStart = 652;
  const largeEnd = 1030;
  const unknownX = 1072;
  const plotRight = 1082;
  const metric = state.boardMetric;
  const scored = points.filter(point => point.scores?.[metric] !== null && point.scores?.[metric] !== undefined && Number.isFinite(Number(point.scores[metric])));
  const maxScore = Math.max(...scored.map(point => number(point.scores[metric])), .4);
  const yMax = Math.min(1, Math.max(.5, (Math.ceil(maxScore * 10) + 1) / 10));
  const y = score => bottom - Math.max(0, Math.min(yMax, score)) / yMax * (bottom - top);
  const x = size => {
    const params = Number(size?.params_b);
    if (size?.region === "small" && Number.isFinite(params)) {
      return left + Math.log2(params / .5) / Math.log2(40 / .5) * (smallEnd - left);
    }
    if (size?.region === "large" && Number.isFinite(params)) {
      const clamped = Math.max(512, Math.min(5000, params));
      return largeStart + Math.log(clamped / 512) / Math.log(5000 / 512) * (largeEnd - largeStart);
    }
    return unknownX;
  };
  const svg = svgEl("svg", {
    class: "board-svg",
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": `${BOARD_METRIC_NAMES[metric]} by model parameter scale`,
  });

  const tickCount = Math.round(yMax * 10);
  for (let index = 0; index <= tickCount; index += 1) {
    const value = index / 10;
    const tickY = y(value);
    svg.append(
      svgEl("line", { class: "board-grid", x1: left, y1: tickY, x2: smallEnd, y2: tickY }),
      svgEl("line", { class: "board-grid", x1: largeStart, y1: tickY, x2: plotRight, y2: tickY }),
      svgEl("text", { class: "board-axis-label", x: left - 13, y: tickY + 4, "text-anchor": "end", text: `${Math.round(value * 100)}%` }),
    );
  }
  svg.append(svgEl("text", { class: "board-y-title", x: 17, y: (top + bottom) / 2, transform: `rotate(-90 17 ${(top + bottom) / 2})`, "text-anchor": "middle", text: "PawBench score" }));

  for (const value of [.5, 1, 2, 4, 8, 16, 32, 40]) {
    const tickX = x({ region: "small", params_b: value });
    svg.append(
      svgEl("line", { class: "board-tick", x1: tickX, y1: bottom, x2: tickX, y2: bottom + 6 }),
      svgEl("text", { class: "board-axis-label", x: tickX, y: bottom + 22, "text-anchor": "middle", text: `${value}B` }),
    );
  }
  svg.append(
    svgEl("line", { class: "board-axis", x1: left, y1: bottom, x2: smallEnd, y2: bottom }),
    svgEl("line", { class: "board-axis", x1: largeStart, y1: bottom, x2: plotRight, y2: bottom }),
    svgEl("path", { class: "board-axis", d: `M610 ${bottom - 5} l8 10 l8 -10 M620 ${bottom - 5} l8 10 l8 -10` }),
    svgEl("text", { class: "board-region-title", x: (left + smallEnd) / 2, y: bottom + 53, "text-anchor": "middle", text: "0.5B–40B · log2 scale" }),
    svgEl("text", { class: "board-region-title", x: (largeStart + largeEnd) / 2, y: bottom + 53, "text-anchor": "middle", text: "Large / MoE · compact estimated scale" }),
    svgEl("text", { class: "board-axis-label", x: unknownX, y: bottom + 22, "text-anchor": "middle", text: "Unknown/API" }),
  );

  const wrapper = el("div", { class: "board-chart-stage" });
  const tooltip = el("div", { class: "board-tooltip", hidden: "" });
  const showTooltip = (point, event, target) => {
    tooltip.replaceChildren(...boardTooltipContent(point));
    tooltip.hidden = false;
    const stageRect = wrapper.getBoundingClientRect();
    const targetRect = target.getBoundingClientRect();
    const clientX = event?.clientX || targetRect.right;
    const clientY = event?.clientY || targetRect.top;
    const leftPx = Math.max(10, Math.min(stageRect.width - 270, clientX - stageRect.left + 12));
    const topPx = Math.max(8, clientY - stageRect.top - 16);
    tooltip.style.left = `${leftPx}px`;
    tooltip.style.top = `${topPx}px`;
  };
  const hideTooltip = () => { tooltip.hidden = true; };

  const harnessOffsets = new Map(allHarnesses.map((harness, index) => [harness, (index - (allHarnesses.length - 1) / 2) * 10]));
  const groups = new Map();
  for (const point of scored) {
    const modelKey = lower(point.model).replace(/^custom\//, "");
    const list = groups.get(modelKey) || [];
    list.push(point);
    groups.set(modelKey, list);
  }
  const anchors = [...groups.values()].map(group => ({
    name: group[0].display_name,
    x: group.reduce((sum, point) => sum + x(point.size) + (harnessOffsets.get(point.harness) || 0) + (point.source === "local" ? -2 : 2), 0) / group.length,
    y: group.reduce((sum, point) => sum + y(number(point.scores[metric])), 0) / group.length,
  })).sort((a, b) => a.x - b.x || a.y - b.y);
  const occupied = [];
  const labels = anchors.map(anchor => {
    const labelWidth = Math.max(64, Math.min(150, anchor.name.length * 7));
    const candidates = [
      [14, -13], [14, 18], [-labelWidth - 14, -13], [-labelWidth - 14, 18],
      [14, -37], [14, 42], [-labelWidth - 14, -37], [-labelWidth - 14, 42],
      [-labelWidth / 2, -54], [-labelWidth / 2, 58],
    ];
    let placement = null;
    for (const [dx, dy] of candidates) {
      const rect = {
        x: Math.max(left, Math.min(plotRight - labelWidth, anchor.x + dx)),
        y: Math.max(top + 8, Math.min(bottom - 8, anchor.y + dy)),
        width: labelWidth,
        height: 17,
      };
      if (!occupied.some(other => rect.x < other.x + other.width && rect.x + rect.width > other.x && rect.y - 13 < other.y + other.height && rect.y + 4 > other.y - 13)) {
        placement = rect;
        break;
      }
    }
    placement ||= { x: anchor.x + 12, y: anchor.y - 12, width: labelWidth, height: 17 };
    occupied.push(placement);
    return { anchor, placement };
  });
  for (const { anchor, placement } of labels) {
    svg.append(svgEl("line", { class: "board-leader", x1: anchor.x, y1: anchor.y, x2: placement.x, y2: placement.y - 4 }));
  }

  for (const point of scored) {
    const pointX = x(point.size) + (harnessOffsets.get(point.harness) || 0) + (point.source === "local" ? -2 : 2);
    const pointY = y(number(point.scores[metric]));
    const color = boardHarnessColor(point.harness, allHarnesses);
    const group = svgEl("g", {
      class: `board-point ${point.source} ${point.partial ? "partial" : ""}`,
      tabindex: "0",
      role: point.run_id ? "link" : "img",
      "aria-label": `${point.display_name}, ${point.harness}, ${BOARD_METRIC_NAMES[metric]} ${formatPercent(point.scores[metric])}${point.partial ? ", partial" : ""}`,
    });
    group.append(svgEl("circle", { class: "board-hit", cx: pointX, cy: pointY, r: 13 }));
    if (point.source === "submission") {
      group.append(svgEl("path", { class: "board-mark", d: `M ${pointX} ${pointY - 7} L ${pointX + 7} ${pointY} L ${pointX} ${pointY + 7} L ${pointX - 7} ${pointY} Z`, fill: point.partial ? "white" : color, stroke: color }));
    } else {
      group.append(svgEl("circle", { class: "board-mark", cx: pointX, cy: pointY, r: 6.5, fill: point.partial ? "white" : color, stroke: color }));
    }
    group.addEventListener("pointerenter", event => showTooltip(point, event, group));
    group.addEventListener("pointermove", event => showTooltip(point, event, group));
    group.addEventListener("pointerleave", hideTooltip);
    group.addEventListener("focus", event => showTooltip(point, event, group));
    group.addEventListener("blur", hideTooltip);
    if (point.run_id) {
      const open = () => { location.hash = `run/${encodeURIComponent(point.run_id)}`; };
      group.addEventListener("click", open);
      group.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
    }
    svg.append(group);
  }
  for (const { anchor, placement } of labels) {
    svg.append(svgEl("text", { class: "board-model-label", x: placement.x, y: placement.y, text: anchor.name }));
  }

  if (!scored.length) {
    svg.append(svgEl("text", { class: "board-empty-label", x: width / 2, y: height / 2, "text-anchor": "middle", text: "No points match the current filters" }));
  }
  wrapper.append(svg, tooltip);
  return wrapper;
}

function boardLegend(harnesses) {
  return el("div", { class: "board-legend" }, [
    ...harnesses.map(harness => el("span", {}, [el("i", { style: `background:${boardHarnessColor(harness, harnesses)}` }), harness])),
    el("span", {}, [el("b", { class: "legend-shape circle" }), "local"]),
    el("span", {}, [el("b", { class: "legend-shape diamond" }), "submission"]),
    el("span", {}, [el("b", { class: "legend-shape partial" }), "partial"]),
  ]);
}

function compactTokens(value) {
  const amount = number(value);
  if (amount >= 1_000_000) return `${(amount / 1_000_000).toFixed(amount >= 10_000_000 ? 0 : 1)}M`;
  if (amount >= 1_000) return `${(amount / 1_000).toFixed(amount >= 100_000 ? 0 : 1)}k`;
  return formatNumber(amount);
}

function runMetricTooltip(point, valueLabel, valueFormatter) {
  return [
    el("div", { class: "board-tooltip-head" }, [
      el("strong", { text: point.display_name }),
      badge(`${point.harness} · ${point.metric === "overall" ? "Overall" : point.metric}`, "info"),
    ]),
    el("div", { class: "board-tooltip-scores token-tooltip-scores" }, [
      el("div", {}, [el("span", { text: "Score" }), el("strong", { text: formatPercent(point.score) })]),
      el("div", {}, [el("span", { text: valueLabel }), el("strong", { text: valueFormatter(point.metric_value) })]),
    ]),
    el("div", { class: "board-tooltip-meta" }, [
      el("span", { text: `${point.harness} · ${point.tasks} tasks` }),
      point.usage_estimated ? el("span", { text: "Token usage is estimated" }) : null,
      point.partial ? el("span", { text: `Partial run · ${point.tasks_completed}/${point.tasks_total}` }) : null,
      el("span", { class: "board-tooltip-action", text: "Click to open this run" }),
    ]),
  ];
}

function runMetricChart(localRuns, { metricsKey, valueKey, valueLabel, axisTitle, valueFormatter }) {
  const width = 1120;
  const height = 560;
  const left = 74;
  const right = 1080;
  const top = 28;
  const bottom = 470;
  const values = [];
  localRuns.forEach((run, modelIndex) => {
    for (const metric of ["overall", "L1", "L2", "L3"]) {
      const data = run[metricsKey]?.[metric];
      if (!data || !Number.isFinite(Number(data[valueKey])) || !Number.isFinite(Number(data.score))) continue;
      values.push({ ...run, ...data, metric, modelIndex, metric_value: data[valueKey] });
    }
  });
  const rawMin = values.length ? Math.min(...values.map(point => number(point.metric_value))) : 0;
  const rawMax = values.length ? Math.max(...values.map(point => number(point.metric_value))) : 1;
  const span = Math.max(1, rawMax - rawMin);
  const minTokens = Math.max(0, rawMin - span * .03);
  const maxTokens = rawMax + span * .03;
  const x = tokens => left + (maxTokens - tokens) / (maxTokens - minTokens) * (right - left);
  const y = score => bottom - Math.max(0, Math.min(1, score)) * (bottom - top);
  const svg = svgEl("svg", { class: "board-svg token-task-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `Local run score by descending ${valueLabel}` });

  for (let index = 0; index <= 5; index += 1) {
    const score = index / 5;
    const tickY = y(score);
    svg.append(
      svgEl("line", { class: "board-grid", x1: left, y1: tickY, x2: right, y2: tickY }),
      svgEl("text", { class: "board-axis-label", x: left - 13, y: tickY + 4, "text-anchor": "end", text: `${score * 100}%` }),
    );
  }
  for (let index = 0; index <= 5; index += 1) {
    const tokens = maxTokens - (maxTokens - minTokens) * index / 5;
    const tickX = x(tokens);
    svg.append(
      svgEl("line", { class: "board-tick", x1: tickX, y1: bottom, x2: tickX, y2: bottom + 6 }),
      svgEl("text", { class: "board-axis-label", x: tickX, y: bottom + 23, "text-anchor": "middle", text: valueFormatter(tokens) }),
    );
  }
  svg.append(
    svgEl("line", { class: "board-axis", x1: left, y1: bottom, x2: right, y2: bottom }),
    svgEl("text", { class: "board-y-title", x: 17, y: (top + bottom) / 2, transform: `rotate(-90 17 ${(top + bottom) / 2})`, "text-anchor": "middle", text: "Task score" }),
    svgEl("text", { class: "board-region-title", x: (left + right) / 2, y: bottom + 52, "text-anchor": "middle", text: axisTitle }),
  );

  const wrapper = el("div", { class: "board-chart-stage" });
  const tooltip = el("div", { class: "board-tooltip", hidden: "" });
  const show = (event, target) => {
    tooltip.hidden = false;
    const stage = wrapper.getBoundingClientRect();
    const targetRect = target.getBoundingClientRect();
    const clientX = event?.clientX || targetRect.right;
    const clientY = event?.clientY || targetRect.top;
    tooltip.style.left = `${Math.max(10, Math.min(stage.width - 270, clientX - stage.left + 12))}px`;
    tooltip.style.top = `${Math.max(8, clientY - stage.top - 16)}px`;
  };
  const hide = () => { tooltip.hidden = true; };
  const setRunHighlight = (runId, active) => {
    svg.querySelectorAll(`[data-run-id="${CSS.escape(runId)}"]`).forEach(node => node.classList.toggle("active", active));
  };
  for (const run of localRuns) {
    const overall = values.find(point => point.run_id === run.run_id && point.metric === "overall");
    if (!overall) continue;
    for (const metric of ["L1", "L2", "L3"]) {
      const slice = values.find(point => point.run_id === run.run_id && point.metric === metric);
      if (!slice) continue;
      svg.append(svgEl("line", {
        class: "run-connection",
        "data-run-id": run.run_id,
        x1: x(number(overall.metric_value)), y1: y(number(overall.score)),
        x2: x(number(slice.metric_value)), y2: y(number(slice.score)),
      }));
    }
  }
  for (const point of values) {
    const pointX = x(number(point.metric_value));
    const pointY = y(number(point.score));
    const overall = point.metric === "overall";
    const color = runMetricColor(point.metric);
    const dash = point.metric === "L2" ? "3 2" : point.metric === "L3" ? "1 2" : undefined;
    const group = svgEl("g", {
      class: `run-metric-point ${overall ? "overall" : "complexity"} ${point.partial ? "partial" : ""}`,
      "data-run-id": point.run_id,
      tabindex: "0",
      role: "link",
      "aria-label": `${point.display_name}, ${overall ? "Overall" : point.metric}, ${valueFormatter(point.metric_value)} ${valueLabel}, score ${formatPercent(point.score)}`,
    });
    group.append(
      svgEl("circle", { class: "board-hit", cx: pointX, cy: pointY, r: 12 }),
    );
    harnessMarker(group, point.harness, pointX, pointY, overall ? 7 : 4.5, {
      class: "run-metric-mark",
      fill: overall ? color : "#ffffff",
      stroke: color,
      "stroke-dasharray": dash,
    });
    group.addEventListener("pointerenter", event => { tooltip.replaceChildren(...runMetricTooltip(point, valueLabel, valueFormatter)); show(event, group); });
    group.addEventListener("pointermove", event => { tooltip.replaceChildren(...runMetricTooltip(point, valueLabel, valueFormatter)); show(event, group); });
    group.addEventListener("pointerenter", () => setRunHighlight(point.run_id, true));
    group.addEventListener("pointerleave", () => { setRunHighlight(point.run_id, false); hide(); });
    group.addEventListener("focus", event => { tooltip.replaceChildren(...runMetricTooltip(point, valueLabel, valueFormatter)); show(event, group); setRunHighlight(point.run_id, true); });
    group.addEventListener("blur", () => { setRunHighlight(point.run_id, false); hide(); });
    const open = () => { location.hash = `run/${encodeURIComponent(point.run_id)}`; };
    group.addEventListener("click", open);
    group.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
    svg.append(group);
  }
  const modelAnchors = new Map();
  for (const point of values.filter(point => point.metric === "overall")) {
    const key = lower(point.model).replace(/^custom\//, "");
    const group = modelAnchors.get(key) || { name: point.display_name, values: [] };
    group.values.push(point);
    modelAnchors.set(key, group);
  }
  const occupied = [];
  for (const group of [...modelAnchors.values()].sort((a, b) => a.name.localeCompare(b.name))) {
    const pointX = group.values.reduce((sum, point) => sum + x(number(point.metric_value)), 0) / group.values.length;
    const pointY = group.values.reduce((sum, point) => sum + y(number(point.score)), 0) / group.values.length;
    const labelWidth = Math.max(60, Math.min(145, group.name.length * 7));
    const candidates = [[11, -10], [11, 17], [-labelWidth - 11, -10], [-labelWidth - 11, 17], [11, -31], [-labelWidth - 11, -31]];
    let placement = candidates.map(([dx, dy]) => ({ x: pointX + dx, y: pointY + dy })).find(candidate =>
      candidate.x >= left && candidate.x + labelWidth <= right && candidate.y >= top && candidate.y <= bottom
      && !occupied.some(other => candidate.x < other.x + other.width && candidate.x + labelWidth > other.x && candidate.y - 12 < other.y + 5 && candidate.y + 5 > other.y - 12),
    );
    placement ||= { x: pointX + 11, y: pointY - 10 };
    occupied.push({ ...placement, width: labelWidth });
    svg.append(svgEl("text", { class: "run-metric-label", x: placement.x, y: placement.y, text: group.name }));
  }
  if (!values.length) svg.append(svgEl("text", { class: "board-empty-label", x: width / 2, y: height / 2, "text-anchor": "middle", text: `No local runs with ${valueLabel.toLowerCase()}` }));
  wrapper.append(svg, tooltip);
  return wrapper;
}

function runTokenChart(localRuns) {
  return runMetricChart(localRuns, {
    metricsKey: "token_metrics",
    valueKey: "tokens_per_task",
    valueLabel: "Tokens/task",
    axisTitle: "Tokens per task · descending",
    valueFormatter: compactTokens,
  });
}

function runTurnsChart(localRuns) {
  return runMetricChart(localRuns, {
    metricsKey: "turn_metrics",
    valueKey: "assistant_turns_per_task",
    valueLabel: "Assistant turns/task",
    axisTitle: "Assistant turns per task · descending",
    valueFormatter: value => number(value).toFixed(1).replace(/\.0$/, ""),
  });
}

function runMetricLegend(localRuns) {
  const harnesses = [...new Set(localRuns.map(run => run.harness))];
  return el("div", { class: "board-legend" }, [
    ...harnesses.map(harness => el("span", {}, [el("b", { class: `harness-legend ${harnessShapeClass(harness)}` }), harness])),
    el("span", {}, [el("b", { class: "token-legend-overall" }), "Overall"]),
    el("span", {}, [el("b", { class: "difficulty-legend l1" }), "L1"]),
    el("span", {}, [el("b", { class: "difficulty-legend l2" }), "L2"]),
    el("span", {}, [el("b", { class: "difficulty-legend l3" }), "L3"]),
  ]);
}

async function renderBoard() {
  setActiveNav("board");
  const payload = state.boardData || await loadBoard();
  const allHarnesses = safeArray(payload.filters?.harnesses);
  const allSources = safeArray(payload.filters?.sources);
  const points = safeArray(payload.points).filter(point => state.boardHarnesses.has(point.harness) && state.boardSources.has(point.source));
  const allLocal = safeArray(payload.points).filter(point => point.source === "local");
  const localVisible = allLocal.filter(point =>
    state.boardSources.has("local")
    && state.boardHarnesses.has(point.harness)
    && number(point.tasks_completed) > LOCAL_CHART_MIN_TASKS,
  );
  const localRuns = localVisible.filter(point => point.token_metrics?.overall);
  const localTurnRuns = localVisible.filter(point => point.turn_metrics?.overall);
  const insufficientLocalRuns = allLocal.filter(point => number(point.tasks_completed) <= LOCAL_CHART_MIN_TASKS).length;
  const rerender = () => renderBoard().catch(renderError);
  clear();
  app.append(
    pageHead("Model landscape", "PawBench Board", "Model scale and benchmark score · submissions + local results", [
      el("button", { class: "btn", text: "立即刷新", onClick: async () => { await loadBoard(); await renderBoard(); } }),
    ]),
    warningNotice(payload.warnings),
    el("section", { class: "panel board-panel" }, [
      el("div", { class: "board-toolbar" }, [
        el("div", { class: "board-control" }, [el("span", { text: "Score" }), boardMetricSelector(rerender)]),
        el("div", { class: "board-control" }, [el("span", { text: "Harness" }), el("div", { class: "board-checks" }, allHarnesses.map(harness => boardFilterToggle(state.boardHarnesses, harness, harness, rerender)))]),
        el("div", { class: "board-control" }, [el("span", { text: "Source" }), el("div", { class: "board-checks" }, allSources.map(source => boardFilterToggle(state.boardSources, source, source === "local" ? "Local" : "Submission", rerender)))]),
      ]),
      el("div", { class: "board-chart-head" }, [
        el("div", {}, [el("h2", { text: `${BOARD_METRIC_NAMES[state.boardMetric]} score` }), el("p", { text: `${points.length} visible points · model labels are grouped across harnesses` })]),
        boardLegend(allHarnesses),
      ]),
      boardChart(points, allHarnesses),
      el("div", { class: "board-footnote" }, [
        el("span", { text: "Large-model positions marked estimated are relative guides, not exact parameter claims." }),
        el("span", { text: "Local scores are recomputed from canonical PawBench tasks." }),
      ]),
    ]),
    el("section", { class: "panel board-panel task-token-panel" }, [
      el("div", { class: "board-chart-head" }, [
        el("div", {}, [
          el("h2", { text: "Local run efficiency" }),
          el("p", { text: `${localRuns.length} visible local runs · > ${LOCAL_CHART_MIN_TASKS} completed tasks · select harnesses above to filter` }),
        ]),
        runMetricLegend(localRuns),
      ]),
      runTokenChart(localRuns),
      el("div", { class: "board-footnote" }, [
        el("span", { text: `${insufficientLocalRuns ? `${insufficientLocalRuns} local run(s) with ≤ ${LOCAL_CHART_MIN_TASKS} completed tasks are excluded. ` : ""}The token axis runs from the observed maximum on the left to the observed minimum on the right.` }),
        el("span", { text: "Overall is filled; L1/L2/L3 are outlined. Hover a point to reveal its difficulty links." }),
      ]),
    ]),
    el("section", { class: "panel board-panel task-token-panel" }, [
      el("div", { class: "board-chart-head" }, [
        el("div", {}, [
          el("h2", { text: "Local run turns" }),
          el("p", { text: `${localTurnRuns.length} visible local runs · > ${LOCAL_CHART_MIN_TASKS} completed tasks · average assistant turns per task` }),
        ]),
        runMetricLegend(localTurnRuns),
      ]),
      runTurnsChart(localTurnRuns),
      el("div", { class: "board-footnote" }, [
        el("span", { text: `${insufficientLocalRuns ? `${insufficientLocalRuns} local run(s) with ≤ ${LOCAL_CHART_MIN_TASKS} completed tasks are excluded. ` : ""}Assistant turns are counted from transcript message events, then averaged by canonical task.` }),
        el("span", { text: "Overall is filled; L1/L2/L3 are outlined. Hover a point to reveal its difficulty links." }),
      ]),
    ]),
  );
}

function histogram(trials) {
  const bins = Array(10).fill(0);
  for (const trial of trials) {
    const score = Math.max(0, Math.min(.999999, number(trial.score)));
    bins[Math.floor(score * 10)] += 1;
  }
  const max = Math.max(...bins, 1);
  return el("div", { class: "chart-wrap" }, [
    el("div", { class: "histogram" }, bins.map((count, index) => el("div", { class: "bar", style: `height:${Math.max(2, count / max * 100)}%;background:${scoreColor((index + .5) / 10)}` }, [count ? el("span", { text: count }) : null]))),
    el("div", { class: "chart-axis" }, bins.map((_, index) => el("span", { text: `${index / 10}-${(index + 1) / 10}` }))),
  ]);
}

function readableLabel(value) {
  return String(value).replaceAll("_", " ");
}

function labelSlices(byLabel, dimension, emptyLabel) {
  const rows = Object.entries(safeObject(safeObject(byLabel)[dimension]))
    .map(([name, stats]) => ({ name, ...safeObject(stats) }))
    .sort((a, b) => number(b.total) - number(a.total) || String(a.name).localeCompare(String(b.name)));
  if (!rows.length) return el("div", { class: "empty-state compact" }, [el("p", { text: `没有可计算的 ${emptyLabel} 数据。` })]);
  return el("div", { class: "label-slices" }, rows.map(row => el("div", { class: "slice-row", title: row.name }, [
    el("span", { class: "name", text: readableLabel(row.name) }),
    el("span", { class: "count", text: `${formatNumber(row.total)} tasks` }),
    el("span", { class: "slice-track" }, [el("i", { style: `width:${Math.max(1, number(row.avg_score) * 100)}%;background:${scoreColor(row.avg_score)}` })]),
    el("strong", { class: "score", style: `color:${scoreColor(row.avg_score)}`, text: formatScore(row.avg_score) }),
  ])));
}

function difficultyComparison(byLabel) {
  const complexity = safeObject(safeObject(byLabel).complexity);
  const preferred = ["L1", "L2", "L3"];
  const levels = [
    ...preferred.filter(level => complexity[level]),
    ...Object.keys(complexity).filter(level => !preferred.includes(level)).sort(),
  ];
  if (!levels.length) return el("div", { class: "empty-state compact" }, [el("p", { text: "没有可计算的 L1 / L2 / L3 数据。" })]);
  return el("div", { class: "difficulty-grid" }, levels.map(level => {
    const stats = safeObject(complexity[level]);
    return el("article", { class: "difficulty-item" }, [
      el("div", { class: "difficulty-heading" }, [
        el("strong", { text: level }),
        el("span", { text: `${formatNumber(stats.total)} tasks` }),
      ]),
      el("strong", { class: "difficulty-score score", style: `color:${scoreColor(stats.avg_score)}`, text: formatScore(stats.avg_score) }),
      el("span", { class: "difficulty-track" }, [el("i", { style: `width:${Math.max(1, number(stats.avg_score) * 100)}%;background:${scoreColor(stats.avg_score)}` })]),
      el("small", { text: `${formatPercent(stats.pass_rate)} pass rate` }),
    ]);
  }));
}

function modalityComparison(byLabel) {
  const modalities = safeObject(safeObject(byLabel).modality);
  const types = ["text", "multimodal"].filter(type => modalities[type]);
  if (!types.length) return el("div", { class: "empty-state compact" }, [el("p", { text: "没有可计算的 modality 数据。" })]);
  return el("div", { class: "modality-grid" }, types.map(type => {
    const stats = safeObject(modalities[type]);
    const label = type === "multimodal" ? "Multimodal" : "Text";
    return el("article", { class: "modality-item" }, [
      el("div", {}, [el("strong", { text: label }), el("span", { text: `${formatNumber(stats.total)} tasks` })]),
      el("strong", { class: "modality-score score", style: `color:${scoreColor(stats.avg_score)}`, text: formatScore(stats.avg_score) }),
      el("small", { text: `${formatPercent(stats.pass_rate)} pass rate` }),
    ]);
  }));
}

function anomalyItems(value) {
  return safeArray(value).filter(item => item?.id !== "SHORT_TRANSCRIPT");
}

function anomalyIds(trial) {
  return anomalyItems(trial.anomaly?.items).map(item => item?.id).filter(Boolean);
}

function taskModality(trial) {
  const modality = lower(trial.labels?.modality);
  return modality === "multimodal" ? "multimodal" : modality === "text" ? "text" : "unknown";
}

function modalityLabel(trial) {
  const modality = taskModality(trial);
  return modality === "multimodal" ? "Multimodal" : modality === "text" ? "Text" : "Unknown";
}

function matchesTaskFilters(trial) {
  if (state.taskFilters.modality !== "all" && taskModality(trial) !== state.taskFilters.modality) return false;
  if (state.taskFilters.grading !== "all" && String(trial.grading_type) !== state.taskFilters.grading) return false;
  const hasAnomaly = anomalyIds(trial).length > 0 || Boolean(trial.anomaly?.is_anomalous);
  if (state.taskFilters.anomaly === "yes" && !hasAnomaly) return false;
  if (state.taskFilters.anomaly === "no" && hasAnomaly) return false;
  return true;
}

function sortedTrials(trials) {
  const filtered = trials.filter(matchesTaskFilters);
  const { key, direction } = state.taskSort;
  filtered.sort((a, b) => {
    if (key === "task_id") {
      const aMatch = String(a.task_id || "").match(/^T(\d+)/i);
      const bMatch = String(b.task_id || "").match(/^T(\d+)/i);
      const sequence = number(aMatch?.[1], Infinity) - number(bMatch?.[1], Infinity);
      if (sequence) return sequence * (direction === "asc" ? 1 : -1);
      return String(a.task_id ?? "").localeCompare(String(b.task_id ?? ""), "zh-CN") * (direction === "asc" ? 1 : -1);
    }
    let av = a[key], bv = b[key];
    if (key === "usage") { av = number(a.usage?.total_tokens); bv = number(b.usage?.total_tokens); }
    if (key === "modality") { av = taskModality(a); bv = taskModality(b); }
    if (typeof av === "number" || typeof bv === "number") return (number(av) - number(bv)) * (direction === "asc" ? 1 : -1);
    return String(av ?? "").localeCompare(String(bv ?? ""), "zh-CN") * (direction === "asc" ? 1 : -1);
  });
  return filtered;
}

function selectControl(label, value, options, onChange) {
  const select = el("select", { class: "select", "aria-label": label, onChange: event => onChange(event.target.value) }, options.map(option => el("option", { value: option[0], text: option[1] })));
  select.value = value;
  return select;
}

function taskToolbar(trials, rerender) {
  const modalities = [...new Set(trials.map(taskModality))].sort();
  const gradings = [...new Set(trials.map(t => String(t.grading_type || "unknown")))].sort();
  return el("div", { class: "toolbar" }, [
    selectControl("Modality", state.taskFilters.modality, [["all", "所有模态"], ...modalities.map(v => [v, v === "multimodal" ? "Multimodal" : v === "text" ? "Text" : "Unknown"])], value => { state.taskFilters.modality = value; state.taskPage = 1; rerender(); }),
    selectControl("评分类型", state.taskFilters.grading, [["all", "所有 grading"], ...gradings.map(v => [v, v])], value => { state.taskFilters.grading = value; state.taskPage = 1; rerender(); }),
    selectControl("异常", state.taskFilters.anomaly, [["all", "全部异常"], ["yes", "仅异常"], ["no", "无异常"]], value => { state.taskFilters.anomaly = value; state.taskPage = 1; rerender(); }),
  ]);
}

function sortableTh(label, key, rerender) {
  const active = state.taskSort.key === key;
  return el("th", { class: "sortable", text: `${label}${active ? (state.taskSort.direction === "asc" ? " ↑" : " ↓") : ""}`, onClick: () => {
    if (active) state.taskSort.direction = state.taskSort.direction === "asc" ? "desc" : "asc";
    else state.taskSort = { key, direction: key === "task_id" || key === "modality" ? "asc" : "desc" };
    rerender();
  } });
}

function trialRow(runId, trial) {
  const anomalies = anomalyIds(trial);
  const row = el("tr", { tabindex: "0" }, [
    el("td", { class: "task-cell" }, [
      el("strong", { text: trial.task_name }),
      el("small", { class: "mono", text: `${trial.task_id}${trial.source_benchmark ? ` · ${trial.source_benchmark}` : ""}${trial.source_task_id ? ` · ${trial.source_task_id}` : ""}${trial.run_index > 1 ? ` · run ${trial.run_index}` : ""}` }),
    ]),
    el("td", {}, [el("span", { class: "score", style: `color:${scoreColor(trial.score)}`, text: formatScore(trial.score) })]),
    el("td", {}, [badge(trial.passed ? "PASS" : "FAIL", trial.passed ? "good" : "bad")]),
    el("td", {}, [badge(modalityLabel(trial), "info")]),
    el("td", {}, [badge(String(trial.grading_type || "unknown"), "info")]),
    el("td", { text: formatTime(trial.execution_time) }),
    el("td", { text: formatNumber(trial.usage?.total_tokens) }),
    el("td", {}, anomalies.length ? [badge(anomalies.join(", "), "warn")] : [el("span", { class: "subtle", text: "—" })]),
  ]);
  const open = () => { location.hash = `run/${encodeURIComponent(runId)}/trial/${encodeURIComponent(trial.trial_id)}`; };
  row.addEventListener("click", open);
  row.addEventListener("keydown", event => { if (event.key === "Enter") open(); });
  return row;
}

function taskTable(run) {
  const trials = safeArray(run.trials);
  const filtered = sortedTrials(trials);
  const totalPages = Math.max(1, Math.ceil(filtered.length / state.pageSize));
  state.taskPage = Math.min(state.taskPage, totalPages);
  const start = (state.taskPage - 1) * state.pageSize;
  const page = filtered.slice(start, start + state.pageSize);
  const root = el("section", { class: "panel", id: "taskTable" });
  root.append(
    el("div", { class: "panel-head" }, [el("div", {}, [el("h2", { text: "Task trials" }), el("span", { class: "subtle", text: `${filtered.length} / ${trials.length}` })]), taskToolbar(trials, () => root.replaceWith(taskTable(run, root)))]),
    el("div", { class: "table-scroll" }, [
      el("table", {}, [
        el("thead", {}, [el("tr", {}, [
          sortableTh("Task", "task_id", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Score", "score", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Pass", "passed", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Modality", "modality", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Grading", "grading_type", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Time", "execution_time", () => root.replaceWith(taskTable(run, root))),
          sortableTh("Tokens", "usage", () => root.replaceWith(taskTable(run, root))),
          el("th", { text: "Anomaly" }),
        ])]),
        el("tbody", {}, page.length ? page.map(trial => trialRow(run.run_id, trial)) : [el("tr", {}, [el("td", { colspan: "8", class: "empty-state", text: "没有符合筛选条件的任务。" })])]),
      ]),
    ]),
    el("div", { class: "pager" }, [
      el("span", { text: `第 ${state.taskPage} / ${totalPages} 页 · ${filtered.length} 条` }),
      el("div", { class: "pager-buttons" }, [
        el("button", { class: "btn", text: "上一页", disabled: state.taskPage <= 1, onClick: () => { state.taskPage -= 1; root.replaceWith(taskTable(run, root)); } }),
        el("button", { class: "btn", text: "下一页", disabled: state.taskPage >= totalPages, onClick: () => { state.taskPage += 1; root.replaceWith(taskTable(run, root)); } }),
      ]),
    ]),
  );
  return root;
}

async function renderRun(runId) {
  setActiveNav("runs");
  const run = await getRun(runId);
  clear();
  app.append(
    el("a", { class: "back-link", href: "#runs", text: "← 返回 runs" }),
    pageHead("Run detail", runLabel(run), `${run.relative_path} · ${formatDate(run.timestamp)}`, [el("a", { class: "btn", href: "#compare", text: "加入对比" })]),
    el("div", { class: "metrics-grid" }, [
      metricCard("Average score", formatScore(run.avg_score), `${run.passed} passed`, "accent", `color:${scoreColor(run.avg_score)}`),
      metricCard("Pass rate", formatPercent(run.pass_rate), `${run.total_runs} trials`),
      metricCard("Total time", formatTime(run.total_time), `avg ${formatTime(run.avg_execution_time)}`),
      metricCard("Prompt tokens", formatNumber(run.usage?.prompt_tokens), "input tokens"),
      metricCard("Completion", formatNumber(run.usage?.completion_tokens), "output tokens"),
      metricCard("Errors", formatNumber(run.errors?.total), `${run.errors?.timed_out || 0} timed out`, run.errors?.total ? "danger" : ""),
    ]),
    el("section", { class: "panel analytics-panel" }, [
      el("div", { class: "panel-head" }, [el("h2", { text: "Performance breakdown" }), el("span", { class: "subtle", text: "average score" })]),
      el("div", { class: "analytics-grid" }, [
        el("div", { class: "analytics-column analytics-left" }, [
          el("div", { class: "analytics-section distribution-section" }, [
            el("div", { class: "section-label" }, [el("h3", { text: "Score distribution" }), el("span", { text: "10 buckets" })]),
            histogram(run.trials),
          ]),
          el("div", { class: "analytics-section capability-section" }, [
            el("div", { class: "section-label" }, [el("h3", { text: "Capabilities" }), el("span", { text: "task labels + result scores" })]),
            labelSlices(run.by_label, "capabilities", "capability"),
          ]),
        ]),
        el("div", { class: "analytics-column analytics-right" }, [
          el("div", { class: "analytics-section" }, [
            el("div", { class: "section-label" }, [el("h3", { text: "Difficulty" }), el("span", { text: "task labels + result scores" })]),
            difficultyComparison(run.by_label),
          ]),
          el("div", { class: "analytics-section scenario-section" }, [
            el("div", { class: "section-label" }, [el("h3", { text: "Scenario" }), el("span", { text: "task labels + result scores" })]),
            labelSlices(run.by_label, "scenario", "scenario"),
          ]),
        ]),
      ]),
      el("div", { class: "analytics-section modality-section" }, [
        el("div", { class: "section-label" }, [el("h3", { text: "Modality" }), el("span", { text: "average score by task modality" })]),
        modalityComparison(run.by_label),
      ]),
    ]),
    taskTable(run),
  );
}

function flattenLabels(value, prefix = "") {
  const tags = [];
  if (Array.isArray(value)) value.forEach(item => tags.push(`${prefix}${item}`));
  else if (value && typeof value === "object") for (const [key, nested] of Object.entries(value)) tags.push(...flattenLabels(nested, `${prefix}${key}:`));
  else if (value !== undefined && value !== null && value !== "") tags.push(`${prefix}${value}`);
  return tags;
}

function trialOverview(trial) {
  const labels = safeObject(trial.labels);
  const complexity = labels.complexity || "—";
  const scenario = labels.scenario || "—";
  const capabilities = safeArray(labels.capabilities).map(readableLabel);
  return el("section", { class: "trial-overview" }, [
    el("div", { class: "trial-stat" }, [
      el("span", { text: "Score" }),
      el("strong", { class: "score", style: `color:${scoreColor(trial.score)}`, text: `${formatScore(trial.score)} / ${formatScore(trial.max_score || 1)}` }),
      el("small", {}, [badge(trial.passed ? "PASS" : "FAIL", trial.passed ? "good" : "bad")]),
    ]),
    el("div", { class: "trial-stat" }, [
      el("span", { text: "Tokens" }),
      el("strong", { text: formatNumber(trial.usage?.total_tokens) }),
      el("small", { text: `${formatNumber(trial.usage?.prompt_tokens)} in · ${formatNumber(trial.usage?.completion_tokens)} out` }),
    ]),
    el("div", { class: "trial-stat" }, [
      el("span", { text: "Duration" }),
      el("strong", { text: formatTime(trial.execution_time) }),
      el("small", { text: trial.timed_out ? "timed out" : String(trial.status || "unknown") }),
    ]),
    el("div", { class: "trial-stat complexity-stat" }, [
      el("span", { text: "Complexity" }),
      el("strong", { text: complexity }),
      el("small", { text: "difficulty label" }),
    ]),
    el("div", { class: "trial-stat labels-stat" }, [
      el("span", { text: "Capabilities" }),
      el("div", { class: "tag-cloud" }, capabilities.length ? capabilities.map(value => badge(value)) : [el("small", { text: "No capabilities" })]),
      el("div", { class: "scenario-row" }, [
        el("span", { text: "Scenario" }),
        el("div", { class: "tag-cloud" }, [badge(scenario)]),
      ]),
    ]),
  ]);
}

function metadataPanel(trial, run) {
  const values = [
    ["PawBench ID", trial.task_id], ["Task name", trial.task_name],
    ["Source benchmark", trial.source_benchmark || "—"], ["Source name", trial.source_name || trial.source_task_id || "—"],
    ["Result / transcript key", trial.source_task_id || "—"], ["Run", run.name],
    ["Model", run.model], ["Harness", run.harness], ["Run index", trial.run_index],
    ["Status", trial.status || "unknown"], ["Timed out", trial.timed_out ? "Yes" : "No"],
    ["Transcript events", trial.transcript_length || 0], ["Token estimate", trial.usage?.estimated ? "Estimated" : "Reported"],
    ["Prompt tokens", formatNumber(trial.usage?.prompt_tokens)], ["Completion tokens", formatNumber(trial.usage?.completion_tokens)],
  ];
  return el("div", { class: "tab-document" }, [
    el("div", { class: "tab-document-head" }, [el("h2", { text: "Metadata" }), el("span", { text: `${run.model} · ${run.harness}` })]),
    el("div", { class: "metadata-list" }, values.map(([key, value]) => el("div", { class: "metadata-row" }, [el("span", { text: key }), el("strong", { text: value })]))),
  ]);
}

function formatBytes(value) {
  const size = number(value);
  if (size >= 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)} MB`;
  if (size >= 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${formatNumber(size)} B`;
}

function inlineMarkdown(text) {
  const root = document.createDocumentFragment();
  const pattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(([^)\n]+)\))/g;
  let cursor = 0;
  for (const match of String(text).matchAll(pattern)) {
    root.append(document.createTextNode(text.slice(cursor, match.index)));
    const token = match[0];
    if (token.startsWith("`")) root.append(el("code", { text: token.slice(1, -1) }));
    else if (token.startsWith("**")) root.append(el("strong", { text: token.slice(2, -2) }));
    else {
      const label = token.slice(1, token.indexOf("]("));
      const href = match[2].trim();
      root.append(/^https?:\/\//i.test(href) ? el("a", { href, target: "_blank", rel: "noopener noreferrer", text: label }) : document.createTextNode(label));
    }
    cursor = match.index + token.length;
  }
  root.append(document.createTextNode(text.slice(cursor)));
  return root;
}

function markdownContent(source) {
  const root = el("div", { class: "markdown-body" });
  const lines = String(source || "").replaceAll("\r\n", "\n").split("\n");
  const isBlockStart = (line, next = "") => /^\s*```|^#{1,6}\s+|^\s*(?:[-*+] |\d+\. )|^>\s?|^\s*---+\s*$/.test(line) || (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|?\s*:?-+/.test(next));
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }

    const fence = line.match(/^\s*```\s*([\w.+-]*)/);
    if (fence) {
      const code = [];
      index += 1;
      while (index < lines.length && !/^\s*```/.test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index += 1;
      root.append(el("pre", { class: "markdown-code", dataset: { language: fence[1] || "text" } }, [el("code", { text: code.join("\n") })]));
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.+)/);
    if (heading) {
      root.append(el(`h${Math.min(6, Math.max(4, heading[1].length + 1))}`, {}, [inlineMarkdown(heading[2])]));
      index += 1;
      continue;
    }

    if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|?\s*:?-+/.test(lines[index + 1] || "")) {
      const cells = value => value.trim().replace(/^\||\|$/g, "").split("|").map(cell => cell.trim());
      const headers = cells(line);
      index += 2;
      const rows = [];
      while (index < lines.length && /^\s*\|.*\|\s*$/.test(lines[index])) rows.push(cells(lines[index++]));
      root.append(el("div", { class: "markdown-table-wrap" }, [el("table", { class: "markdown-table" }, [
        el("thead", {}, [el("tr", {}, headers.map(value => el("th", {}, [inlineMarkdown(value)])))]),
        el("tbody", {}, rows.map(row => el("tr", {}, headers.map((_, cellIndex) => el("td", {}, [inlineMarkdown(row[cellIndex] || "")]))))),
      ])]));
      continue;
    }

    const listItem = line.match(/^\s*([-*+]|\d+\.)\s+(.+)/);
    if (listItem) {
      const ordered = /\d+\./.test(listItem[1]);
      const list = el(ordered ? "ol" : "ul");
      while (index < lines.length) {
        const item = lines[index].match(/^\s*([-*+]|\d+\.)\s+(.+)/);
        if (!item || /\d+\./.test(item[1]) !== ordered) break;
        const checkbox = item[2].match(/^\[([ xX])\]\s*(.*)/);
        list.append(el("li", { class: checkbox ? "markdown-check" : "" }, checkbox ? [el("span", { class: `check-box ${checkbox[1].trim() ? "checked" : ""}`, text: checkbox[1].trim() ? "✓" : "" }), inlineMarkdown(checkbox[2])] : [inlineMarkdown(item[2])]));
        index += 1;
      }
      root.append(list);
      continue;
    }

    if (/^>\s?/.test(line)) {
      const quote = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) quote.push(lines[index++].replace(/^>\s?/, ""));
      root.append(el("blockquote", {}, [inlineMarkdown(quote.join(" "))]));
      continue;
    }

    if (/^\s*---+\s*$/.test(line)) { root.append(el("hr")); index += 1; continue; }

    const paragraph = [line.trim()];
    index += 1;
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines[index], lines[index + 1])) paragraph.push(lines[index++].trim());
    root.append(el("p", {}, [inlineMarkdown(paragraph.join(" "))]));
  }
  return root;
}

function taskSection(name, source) {
  const cls = `task-section ${name === "Prompt" ? "prompt-section" : ""}`.trim();
  if (name === "Automated Checks") return el("details", { class: `${cls} collapsible-section` }, [
    el("summary", {}, [el("strong", { text: name }), el("span", { text: "展开代码与检查逻辑" })]),
    el("div", { class: "task-section-body" }, [markdownContent(source)]),
  ]);
  return el("section", { class: cls }, [el("h3", { text: name }), markdownContent(source)]);
}

function taskPanel(task, runId, trialId) {
  if (!task || task.status !== "ok") return el("div", { class: "tab-document" }, [
    el("div", { class: "tab-document-head" }, [el("h2", { text: "Task" }), el("span", { text: "Dataset definition unavailable" })]),
    el("div", { class: "empty-state" }, [el("p", { text: "在配置的数据集目录中没有找到这个 task ID。" })]),
  ]);
  const metadata = safeObject(task.metadata);
  const sections = safeObject(task.sections);
  const assets = safeArray(task.assets);
  const preferred = ["Prompt", "Expected Behavior", "Grading Criteria", "Automated Checks", "LLM Judge Rubric", "Additional Notes"];
  const names = [...preferred.filter(name => sections[name]), ...Object.keys(sections).filter(name => !preferred.includes(name))];
  const weights = Object.entries(safeObject(metadata.grading_weights)).map(([name, value]) => `${readableLabel(name)} ${formatPercent(value)}`);
  const metaBadges = [metadata.category, metadata.subcategory, metadata.grading_type, metadata.input_modality, metadata.external_dependency && metadata.external_dependency !== "none" ? metadata.external_dependency : null, metadata.timeout_seconds ? `${metadata.timeout_seconds}s timeout` : null, ...weights].filter(Boolean);
  return el("div", { class: "tab-document task-document" }, [
    el("div", { class: "tab-document-head task-document-head" }, [
      el("div", {}, [el("h2", { text: metadata.name || task.task_id }), el("span", { text: `${task.pawbench_id} · ${task.source_benchmark} · ${task.source_name}` })]),
      el("div", { class: "task-meta-badges" }, metaBadges.map(value => badge(value, value === metadata.grading_type ? "info" : ""))),
    ]),
    assets.length ? el("section", { class: "task-assets" }, [
      el("h3", { text: `Assets · ${assets.length}` }),
      el("div", { class: "asset-list" }, assets.map(asset => el("a", {
        class: "asset-link",
        href: `/api/runs/${encodeURIComponent(runId)}/trials/${encodeURIComponent(trialId)}/assets/${encodeURIComponent(asset.asset_id)}`,
        target: "_blank",
        rel: "noopener",
      }, [el("strong", { text: asset.name }), el("span", { text: `${asset.path} · ${formatBytes(asset.size)}` })]))),
    ]) : null,
    el("div", { class: "task-sections" }, names.map(name => taskSection(name, sections[name]))),
  ]);
}

function verifierPanel(trial, transcript) {
  const anomaly = safeObject(trial.anomaly);
  const anomalyEntries = [...anomalyItems(anomaly.items), ...anomalyItems(transcript?.viewer_anomalies)];
  const hasError = anomalyEntries.some(item => lower(item?.severity) === "error");
  const breakdown = Object.entries(safeObject(trial.breakdown)).sort();
  return el("div", { class: "tab-document" }, [
    el("div", { class: "tab-document-head" }, [el("h2", { text: "Verifier" }), badge(trial.grading_type || "unknown", "info")]),
    el("section", { class: "document-section" }, [
      el("h3", { text: "Grading breakdown" }),
      el("div", { class: "breakdown-list" }, breakdown.length ? breakdown.map(([key, value]) => el("div", { class: "breakdown-row" }, [
        el("span", { class: "key", title: key, text: key }),
        el("span", { class: "breakdown-track" }, [el("i", { style: `width:${Math.max(0, Math.min(100, number(value) * 100))}%;background:${scoreColor(value)}` })]),
        el("strong", { class: "score", style: `color:${scoreColor(value)}`, text: formatScore(value) }),
      ])) : [el("span", { class: "subtle", text: "No breakdown data" })]),
    ]),
    el("section", { class: "document-section" }, [el("h3", { text: "Grader notes" }), el("p", { class: "notes", text: trial.notes || "No grader notes." })]),
    el("section", { class: "document-section" }, [
      el("div", { class: "section-title-row" }, [el("h3", { text: "Anomaly" }), badge(hasError ? "error" : anomalyEntries.length ? "flagged" : "clean", hasError ? "bad" : anomalyEntries.length ? "warn" : "good")]),
      ...(anomalyEntries.length
        ? anomalyEntries.map(item => el("details", { class: "fold" }, [el("summary", { text: `${item.id || "ANOMALY"} · ${item.severity || "unknown"}` }), el("pre", { text: item.description || jsonText(item) })]))
        : [el("span", { class: "subtle", text: "No anomaly detected." })]),
    ]),
    trial.error ? el("section", { class: "document-section" }, [el("h3", { text: "Error" }), el("pre", { class: "notes", text: trial.error })]) : null,
  ]);
}

function contentText(content) {
  if (content === null || content === undefined) return "";
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return jsonText(content);
  return content.map(block => typeof block?.text === "string" ? block.text : jsonText(block)).join("\n");
}

function trajectorySteps(transcript) {
  const steps = [];
  let lastAssistant = null;
  for (const record of safeArray(transcript.events)) {
    const message = safeObject(safeObject(record.event).message);
    const role = lower(message.role || record.event?.type || "event");
    if (role === "toolresult" || role === "tool_result") {
      if (lastAssistant) lastAssistant.results.push(record);
      else steps.push({ record, results: [] });
      continue;
    }
    const step = { record, results: [] };
    steps.push(step);
    lastAssistant = role === "assistant" ? step : null;
  }
  return steps;
}

function usageSummary(usage) {
  if (!usage) return [];
  const input = number(usage.input ?? usage.prompt_tokens);
  const cached = number(usage.cacheRead ?? usage.cached_tokens);
  const output = number(usage.output ?? usage.completion_tokens);
  return [input ? `in ${formatNumber(input)}` : null, cached ? `cache ${formatNumber(cached)}` : null, output ? `out ${formatNumber(output)}` : null].filter(Boolean);
}

function toolResultText(record) {
  const message = safeObject(safeObject(record.event).message);
  return contentText(message.content);
}

function reasoningBlock(value, label = "REASONING") {
  const text = String(value || "").replace(/^\s*\[thinking\]\s*/i, "").trimEnd();
  return el("details", { class: "reasoning-row reasoning-markdown content-block", open: true }, [
    el("summary", {}, [el("strong", { text: label }), el("span", { text: "点击收起" })]),
    el("div", { class: "reasoning-body" }, [markdownContent(text)]),
  ]);
}

function trajectoryText(role, text) {
  if (!text) return null;
  if (lower(role) === "user") return el("div", { class: "trajectory-markdown user-markdown content-block" }, [markdownContent(text)]);
  return el("p", { class: "trajectory-text content-block", text });
}

function trajectoryStep(step, index, query) {
  const record = step.record;
  const event = safeObject(record.event);
  const message = safeObject(event.message);
  const role = String(message.role || event.type || "event");
  const card = el("article", { class: `trajectory-step ${lower(role)}` });
  const usage = usageSummary(message.usage);
  card.append(el("div", { class: "step-head" }, [
    el("span", { text: `#${index + 1}` }),
    el("strong", { text: role }),
    message.model ? el("span", { text: message.model }) : null,
    ...usage.map(value => el("span", { text: value })),
    message.timestamp ? el("time", { text: formatDate(message.timestamp) }) : null,
  ]));
  const body = el("div", { class: "step-body" });
  const content = message.content;
  if (Array.isArray(content)) {
    content.forEach(block => {
      const type = String(block?.type || "unknown");
      if (type === "text") {
        const text = String(block.text || "");
        const thinkPrefix = /^\s*\[thinking\]/i.test(text);
        if (thinkPrefix) body.append(reasoningBlock(text));
        else if (text.length > 10000) body.append(el("details", { class: "reasoning-row content-block" }, [
          el("summary", { text: `LONG TEXT · ${formatNumber(text.length)} chars` }),
          lower(role) === "user" ? el("div", { class: "trajectory-markdown user-markdown" }, [markdownContent(text)]) : el("pre", { text }),
        ]));
        else {
          const rendered = trajectoryText(role, text);
          if (rendered) body.append(rendered);
        }
      } else if (type === "thinking") {
        const thinking = block.thinking || block.text || jsonText(block);
        body.append(reasoningBlock(thinking));
      } else if (type === "toolCall" || type === "tool_call") {
        const name = block.name || block.function?.name || "unknown";
        body.append(el("details", { class: "trajectory-tool content-block" }, [el("summary", {}, [el("strong", { text: name }), el("code", { text: jsonText(block.arguments ?? block.function?.arguments ?? {}).replaceAll("\n", " ") })]), el("pre", { text: jsonText(block.arguments ?? block.function?.arguments ?? block) })]));
      } else {
        body.append(el("details", { class: "reasoning-row content-block" }, [el("summary", { text: type.toUpperCase() }), el("pre", { text: jsonText(block) })]));
      }
    });
  } else {
    const text = contentText(content);
    const rendered = trajectoryText(role, text);
    if (rendered) body.append(rendered);
  }
  step.results.forEach(result => {
    const resultMessage = safeObject(safeObject(result.event).message);
    const resultText = toolResultText(result);
    body.append(el("details", { class: "tool-result-row content-block" }, [
      el("summary", {}, [el("strong", { text: resultMessage.toolName || "tool result" }), el("span", { text: resultMessage.isError ? "error" : `${formatNumber(resultText.length)} chars` })]),
      el("pre", { text: resultText }),
    ]));
  });
  card.append(body);
  const haystack = lower(jsonText([event, ...step.results]));
  card.hidden = Boolean(query && !haystack.includes(lower(query)));
  return card;
}

function trajectoryPanel(transcript) {
  const root = el("div", { class: "tab-document trajectory-document" });
  const steps = trajectorySteps(transcript);
  const assistantSteps = steps.filter(step => lower(safeObject(safeObject(step.record.event).message).role) === "assistant").length;
  const search = el("input", { class: "input search", type: "search", placeholder: "Search trajectory…", value: state.transcriptQuery, "aria-label": "搜索 trajectory" });
  const count = el("span", { class: "subtle" });
  const list = el("div", { class: "trajectory-list" });
  const rawDetails = el("details", { class: "fold" }, [el("summary", { text: "Raw parsed JSONL" }), el("pre", { text: jsonText(transcript.events) })]);
  function renderEvents() {
    const query = state.transcriptQuery;
    const cards = steps.map((step, index) => trajectoryStep(step, index, query));
    const visible = cards.filter(card => !card.hidden).length;
    count.textContent = `${visible} / ${cards.length} steps`;
    list.replaceChildren(...cards);
    if (!cards.length) list.append(el("div", { class: "empty-state" }, [el("p", { text: transcript.status === "missing" ? "未找到该 trial 对应的 transcript 文件。" : "Trajectory 为空。" })]));
  }
  let debounce;
  search.addEventListener("input", event => { clearTimeout(debounce); debounce = setTimeout(() => { state.transcriptQuery = event.target.value; renderEvents(); }, 120); });
  root.append(el("div", { class: "tab-document-head" }, [el("div", {}, [el("h2", { text: "Trajectory" }), el("span", { text: `${assistantSteps} assistant steps · ${steps.length} turns` }), count]), search]));
  if (transcript.errors?.length) root.append(el("div", { class: "notice", style: "margin:15px", text: `${transcript.errors.length} 行 JSONL 无法解析；其余事件仍可查看。` }));
  root.append(list, el("div", { class: "raw-trajectory" }, [rawDetails]));
  renderEvents();
  return root;
}

function trialTabs(trial, run, transcript, task) {
  const root = el("section", { class: "panel trial-tabs" });
  const content = el("div", { class: "tab-content" });
  const tabs = [["task", "Task"], ["trajectory", "Trajectory"], ["metadata", "Metadata"], ["verifier", "Verifier"]];
  const buttons = tabs.map(([key, label]) => el("button", { class: "tab-button", text: label, onClick: () => show(key) }));
  function show(key) {
    buttons.forEach((button, index) => button.classList.toggle("active", tabs[index][0] === key));
    if (key === "task") content.replaceChildren(taskPanel(task, run.run_id, trial.trial_id));
    else if (key === "metadata") content.replaceChildren(metadataPanel(trial, run));
    else if (key === "verifier") content.replaceChildren(verifierPanel(trial, transcript));
    else content.replaceChildren(trajectoryPanel(transcript));
  }
  root.append(el("nav", { class: "tab-bar", "aria-label": "Trial detail sections" }, buttons), content);
  show("task");
  return root;
}

async function renderTrial(runId, trialId) {
  setActiveNav("runs");
  const run = await getRun(runId);
  const trial = safeArray(run.trials).find(item => item.trial_id === trialId);
  if (!trial) throw new Error("Trial 不存在，checkpoint 可能已更新。请返回 run 页面重新选择。");
  clear();
  app.append(
    el("a", { class: "back-link", href: `#run/${encodeURIComponent(runId)}`, text: "← 返回 run" }),
    pageHead("Task", trial.task_name, `${trial.task_id}${trial.source_benchmark ? ` · ${trial.source_benchmark}` : ""}${trial.source_task_id ? ` · ${trial.source_task_id}` : ""} · ${runLabel(run)}${trial.run_index > 1 ? ` · run ${trial.run_index}` : ""}`),
    trialOverview(trial),
    el("section", { class: "panel", id: "transcriptLoading" }, [el("div", { class: "loading-state" }, [el("span", { class: "spinner" }), el("p", { text: "按需加载 trajectory…" })])]),
  );
  const [transcriptResult, taskResult] = await Promise.allSettled([getTranscript(runId, trialId), getTaskDefinition(runId, trialId)]);
  const transcript = transcriptResult.status === "fulfilled" ? transcriptResult.value : { status: "error", events: [], errors: [{ message: transcriptResult.reason?.message || "Transcript load failed" }] };
  const task = taskResult.status === "fulfilled" ? taskResult.value : { status: "error", task_id: trial.task_id };
  document.getElementById("transcriptLoading").replaceWith(trialTabs(trial, run, transcript, task));
}

function comparisonSelector(runs, refresh) {
  return el("div", { class: "compare-select" }, runs.map(run => {
    const input = el("input", { type: "checkbox", value: run.run_id, checked: state.compareRunIds.includes(run.run_id), onChange: event => {
      if (event.target.checked) state.compareRunIds = [...state.compareRunIds, run.run_id];
      else state.compareRunIds = state.compareRunIds.filter(id => id !== run.run_id);
      refresh();
    } });
    return el("label", { class: "check-run" }, [input, el("span", {}, [el("strong", { text: runLabel(run) }), el("small", { text: `${formatScore(run.avg_score)} score · ${run.total_runs} trials` })]), badge(formatDate(run.timestamp))]);
  }));
}

function compareCell(cell) {
  if (!cell) return el("td", { class: "missing-cell", text: "missing" });
  const anomalies = safeArray(cell.anomaly_ids);
  return el("td", { class: "compare-cell" }, [
    el("strong", { class: "cell-score score", style: `color:${scoreColor(cell.score)}`, text: formatScore(cell.score) }),
    el("small", { text: `${cell.passed}/${cell.n_trials} pass · ${formatTime(cell.execution_time)}` }),
    el("small", { text: `${formatNumber(cell.prompt_tokens + cell.completion_tokens)} tokens${anomalies.length ? ` · ⚠ ${anomalies.join(",")}` : ""}` }),
    cell.n_trials > 1 ? el("details", { class: "fold" }, [el("summary", { text: `${cell.n_trials} trials · ${formatScore(cell.score_min)}–${formatScore(cell.score_max)}` }), el("pre", { text: jsonText(cell.trials) })]) : null,
  ]);
}

function comparisonTable(data) {
  const table = el("table");
  table.append(el("thead", {}, [el("tr", {}, [el("th", { text: "Task" }), ...data.runs.map(run => el("th", { text: runLabel(run) }))])]));
  table.append(el("tbody", {}, safeArray(data.rows).map(row => el("tr", {}, [
    el("td", { class: "task-cell" }, [el("strong", { text: row.task_name }), el("small", { class: "mono", text: row.task_id })]),
    ...data.runs.map(run => {
      const cell = row.runs?.[run.run_id];
      const td = compareCell(cell);
      if (cell?.trials?.[0]) td.addEventListener("click", () => { location.hash = `run/${encodeURIComponent(run.run_id)}/trial/${encodeURIComponent(cell.trials[0].trial_id)}`; });
      return td;
    }),
  ]))));
  return el("div", { class: "table-scroll" }, [table]);
}

async function renderCompare() {
  setActiveNav("compare");
  const payload = state.runsPayload || await loadRuns();
  const runs = safeArray(payload.runs);
  if (!state.compareRunIds.length) state.compareRunIds = runs.slice(0, 2).map(run => run.run_id);
  clear();
  const refresh = () => renderCompare().catch(renderError);
  const button = el("button", { class: "btn primary", text: "生成任务级对比", disabled: state.compareRunIds.length < 2, onClick: async () => {
    try {
      button.disabled = true; button.textContent = "加载中…";
      const query = state.compareRunIds.map(id => `run=${encodeURIComponent(id)}`).join("&");
      state.compareData = await api(`/api/compare?${query}`);
      await renderCompare();
    } catch (error) { toast(error.message); button.disabled = false; button.textContent = "生成任务级对比"; }
  } });
  app.append(
    pageHead("Cross-run analysis", "Compare runs", "按 task_id 对齐 score、pass、耗时、token 和异常", [button]),
    el("section", { class: "panel" }, [el("div", { class: "panel-head" }, [el("h2", { text: `选择 runs · 已选 ${state.compareRunIds.length}` }), el("span", { class: "subtle", text: "至少选择两个" })]), el("div", { class: "panel-body" }, [comparisonSelector(runs, refresh)])]),
  );
  const selected = state.compareData?.runs?.map(run => run.run_id).join("|") === state.compareRunIds.join("|");
  if (state.compareData && selected) app.append(el("section", { class: "panel" }, [el("div", { class: "panel-head" }, [el("h2", { text: "Task matrix" }), el("span", { class: "subtle", text: `${state.compareData.rows.length} 个 task_id` })]), comparisonTable(state.compareData)]));
}

function renderLoading() {
  clear();
  app.append(el("section", { class: "loading-state" }, [el("span", { class: "spinner" }), el("p", { text: "加载结果…" })]));
}

function renderError(error) {
  clear();
  app.append(el("section", { class: "panel empty-state" }, [el("div", {}, [el("h2", { text: "无法显示页面" }), el("p", { text: error.message || String(error) }), el("a", { class: "btn", href: "#runs", text: "返回 runs" })])]));
}

async function renderRoute() {
  const current = route();
  renderLoading();
  try {
    if (current.page === "board") await renderBoard();
    else if (!state.runsPayload) await loadRuns();
    if (current.page === "run") await renderRun(current.runId);
    else if (current.page === "trial") await renderTrial(current.runId, current.trialId);
    else if (current.page === "compare") await renderCompare();
    else if (current.page !== "board") await renderRuns();
  } catch (error) { renderError(error); }
}

window.addEventListener("hashchange", () => { state.transcriptQuery = ""; renderRoute(); });
window.addEventListener("DOMContentLoaded", async () => {
  await renderRoute();
  window.setInterval(() => {
    if (route().page === "board") loadBoard({ silent: true });
    else loadRuns({ silent: true });
  }, RUN_REFRESH_MS);
});
