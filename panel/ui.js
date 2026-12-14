"use strict";

const diagnosis = document.getElementById("diagnostic-title");
const detail = document.getElementById("diagnostic-detail");
let fetching = false;
const picker = document.getElementById("language");
const locales = new Map([
  ["en", ["en-US", 0]], ["pt-BR", ["pt-BR", 1]], ["es", ["es-ES", 2]]
]);
const storageKey = "agent-hook-tracker.language";
let language = "en";
let latest = null;
let offline = false;
let formatters;

const text = (key, values = {}) => translations[key][locales.get(language)[1]]
  .replace(/\{([a-z]+)\}/g, (_, name) => values[name]);

function applyLanguage(value) {
  language = locales.has(value) ? value : "en";
  picker.value = language;
  document.documentElement.lang = language;
  const [locale] = locales.get(language);
  formatters = {
    time: new Intl.DateTimeFormat(locale, {
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
      minute: "2-digit", second: "2-digit", timeZone: "UTC", hourCycle: "h23"
    }),
    full: new Intl.NumberFormat(locale),
    fraction: new Intl.NumberFormat(locale, {maximumFractionDigits: 2})
  };
  for (const node of document.querySelectorAll("[data-text]")) {
    node.textContent = text(node.dataset.text);
  }
  for (const node of document.querySelectorAll("[data-label]")) {
    node.setAttribute("aria-label", text(node.dataset.label));
  }
  if (latest) render(latest);
  if (offline) renderOffline();
}

const element = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
};
const timestamp = iso => {
  const date = new Date(iso ?? NaN);
  return Number.isFinite(date.getTime()) ? formatters.time.format(date) + " UTC" : text("noTime");
};
const categories = new Map([
  ["shell", "shell"], ["patch", "patch"], ["agent", "agent"], ["other", "other"]
]);
const categoryName = value => value === "mcp" ? "MCP" : text(categories.get(value) ?? "notSpecified");
const outcomes = new Map([["success", "success"], ["error", "error"], ["unknown", "notReported"]]);
const duration = ms => {
  if (!Number.isFinite(ms)) return text("notSpecified");
  const format = formatters.fraction.format;
  if (ms < 1000) return format(ms) + " ms";
  if (ms < 60000) return format(ms / 1000) + " s";
  if (ms < 3600000) return format(ms / 60000) + " min";
  return format(ms / 3600000) + " h";
};
const count = n => formatters.full.format(n);
const durationSources = new Map([["reported", "reportedSource"], ["hook_interval", "intervalSource"]]);
const durationSource = value => text(durationSources.get(value) ?? "unknownSource");
const durationCoverage = s => s.duration_count
  ? duration(s.duration_ms_total) + " · " + text("measuredCount", {
    measured: count(s.duration_count), total: count(s.events)
  })
  : text("notReported");
const taskName = val => val ? text("anonymousTask", {id: val}) : text("missingId");

function renderTable(id, rows, columns) {
  const body = document.querySelector("#" + id + " tbody");
  if (!rows.length) {
    const tr = element("tr");
    const td = element("td", text("empty"), "table-empty");
    td.colSpan = columns;
    tr.append(td);
    body.replaceChildren(tr);
    return;
  }
  body.replaceChildren(...rows.map((data) => {
    const tr = element("tr");
    data.forEach((text, i) => {
      const cell = element(i === 0 ? "th" : "td", text);
      if (i === 0) cell.scope = "row";
      tr.append(cell);
    });
    return tr;
  }));
}

function renderOperations(data, available) {
  const note = document.getElementById("operations-detail");
  const tasksNote = document.getElementById("tasks-detail");
  const summary = data.summary;
  note.textContent = available
    ? text("measureNote")
    : text("noData");
  const sources = Object.entries(summary.duration_sources ?? {}).filter(([, n]) => n > 0)
    .map(([k,n]) => count(n) + " " + durationSource(k)).join("; ");
  if (sources) note.textContent += " " + text("sources", {sources});
  if (data.duplicate_deliveries) note.textContent += " " + text("duplicates", {count: count(data.duplicate_deliveries)});
  let taskText = text("taskNote");
  if (data.task_count > data.tasks.length) {
    taskText += " " + text("showing", {shown: count(data.tasks.length), total: count(data.task_count)});
  }
  tasksNote.textContent = taskText;
  const metrics = [[text("calls"), count(summary.events)], [text("reportedFailures"), count(summary.failures)],
    [text("unknownOutcome"), count(summary.unknown_outcomes)], [text("measuredTime"), durationCoverage(summary)]];
  document.getElementById("operations-metrics").replaceChildren(...metrics.map(([label, amount]) => {
    const tile = element("div", undefined, "metric");
    tile.append(element("small", label), element("strong", available ? amount : "—"));
    return tile;
  }));
  renderTable("task-table", data.tasks.map(s => [
    taskName(s.task_id), Object.entries(s.categories).filter(([, n]) => n).map(([key,n]) => categoryName(key) + " " + count(n)).join(", "),
    count(s.events), count(s.failures), count(s.unknown_outcomes), durationCoverage(s), timestamp(s.last_at)
  ]), 7);
  renderTable("category-table", data.categories.filter(s => s.events > 0).map(s => [
    categoryName(s.tool_category), count(s.events), count(s.failures), count(s.unknown_outcomes), durationCoverage(s)
  ]), 5);
  renderTable("recent-table", data.recent.map(r => [
    timestamp(r.timestamp), taskName(r.task_id), categoryName(r.tool_category),
    text(outcomes.get(r.outcome) ?? "notReported"), Number.isFinite(r.duration_ms) ?
      duration(r.duration_ms) + " · " + durationSource(r.duration_source) : text("notSpecified")
  ]), 5);
}

function render(snapshot) {
  const real = snapshot.modes.real;
  let title = text("noReal");
  let info = text("notProof");
  if (snapshot.log_state === "missing") {
    title = text("missing");
    info = text("missingInfo");
  } else if (snapshot.log_state === "unavailable") {
    title = text("unavailable");
    info = text("unavailableInfo");
  } else if (snapshot.log_state === "too_large") {
    title = text("tooLarge");
    info = text("tooLargeInfo");
  } else if (real.post_tool_use > 0) {
    title = text("recorded");
    info = text("recordedInfo");
  } else if (real.session_starts > 0) {
    title = text("onlySession");
    info = text("onlySessionInfo");
  } else if (real.ignored > 0) {
    title = text("ignored");
    info = text("ignoredInfo");
  }
  const session = snapshot.session;
  if (session.state === "armed") info += " " + text("armed", {time: timestamp(session.expires_at)});
  if (session.state === "expired") info += " " + text("expired");
  if (session.state === "off") info += " " + text("off");
  if (snapshot.log_at_limit) info += " " + text("limit");
  if (snapshot.integrity_issues) info += " " + text("rejected", {count: count(snapshot.integrity_issues)});
  if (snapshot.pending_line) info += " " + text("pending");
  diagnosis.textContent = title;
  detail.textContent = info;
  renderOperations(snapshot.operations, snapshot.log_state === "ready" && !real.integrity_issues && !real.pending_line);
}

function renderOffline() {
  diagnosis.textContent = text("offline");
  detail.textContent = text("offlineInfo");
}

async function refresh() {
  if (fetching) return;
  fetching = true;
  try {
    const response = await fetch("/api/status", {cache: "no-store"});
    if (!response.ok) throw new Error("status");
    const parsed = await response.json();
    if (parsed.format !== 1) throw new Error("schema");
    render(parsed);
    latest = parsed;
    offline = false;
  } catch {
    offline = true;
    renderOffline();
  } finally {
    fetching = false;
  }
}

let restored = null;
try {
  restored = localStorage.getItem(storageKey);
} catch {
  // The dashboard still works if the browser disallows storage.
}
applyLanguage(restored);
picker.addEventListener("change", () => {
  applyLanguage(picker.value);
  try {
    localStorage.setItem(storageKey, language);
  } catch {
    // The current page still uses the selected language.
  }
});

void refresh();
setInterval(refresh, 2000);
