"use strict";

const diagnosis = document.getElementById("diagnostic-title");
const detail = document.getElementById("diagnostic-detail");
let fetching = false;

const element = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
};
const timestamp = iso => {
  const date = new Date(iso);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat("pt-BR", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
    minute: "2-digit", second: "2-digit", timeZone: "UTC", hourCycle: "h23"
  }).format(date) + " UTC" : "horário não disponível";
};
const categoryName = k => new Map([
  ["shell", "Terminal"], ["patch", "Edição de código"], ["mcp", "MCP"],
  ["agent", "Agente"], ["other", "Outra"], ["unavailable", "Não informada"]
]).get(k ?? "unavailable") ?? "Não informada";
const outcomes = new Map([
  ["success", "Sucesso informado"], ["error", "Falha informada"], ["unknown", "Não informado"]
]);
const fullNumber = new Intl.NumberFormat("pt-BR");
const fraction = new Intl.NumberFormat("pt-BR", {maximumFractionDigits: 2});
const duration = ms => {
  if (!Number.isFinite(ms)) return "Não informada";
  if (ms < 1000) return fraction.format(ms) + " ms";
  if (ms < 60000) return fraction.format(ms / 1000) + " s";
  if (ms < 3600000) return fraction.format(ms / 60000) + " min";
  return fraction.format(ms / 3600000) + " h";
};
const count = n => fullNumber.format(n);
const durationSources = new Map([
  ["reported", "informada pela ferramenta"],
  ["hook_interval", "intervalo entre hooks"],
  ["unavailable", "origem não informada"]
]);
const durationCoverage = s => s.duration_count
  ? duration(s.duration_ms_total) + " · " + count(s.duration_count) + "/" + count(s.events) + " medidas"
  : "Não informado";
const taskName = val => val ? "Tarefa " + val : "Sem identificação";

function renderTable(id, rows, columns) {
  const body = document.querySelector("#" + id + " tbody");
  if (!rows.length) {
    const tr = element("tr");
    const td = element("td", "Sem chamadas de operação registradas.", "table-empty");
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
    ? "A soma inclui apenas chamadas com medição. O intervalo entre hooks pode incluir espera e aprovações; não é tempo de CPU nem tempo corrido da tarefa."
    : "Não há uma leitura válida e completa do arquivo de operações.";
  const sources = Object.entries(summary.duration_sources ?? {}).filter(([, n]) => n > 0)
    .map(([k,n]) => count(n) + " " + durationSources.get(k)).join("; ");
  if (sources) note.textContent += " Origem das medições: " + sources + ".";
  if (data.duplicate_deliveries) note.textContent += " Entregas duplicadas fora das métricas: " + count(data.duplicate_deliveries) + ".";
  let taskText = "O identificador da tarefa é anônimo. Eventos sem identificação ficam agrupados.";
  if (data.task_count > data.tasks.length) {
    taskText += " Mostrando " + count(data.tasks.length) + " dos " + count(data.task_count) + " grupos mais recentes.";
  }
  tasksNote.textContent = taskText;
  const metrics = [["Chamadas", count(summary.events)], ["Falhas informadas", count(summary.failures)],
    ["Sem resultado", count(summary.unknown_outcomes)], ["Tempo medido", durationCoverage(summary)]];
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
    outcomes.get(r.outcome) ?? "Não informado", Number.isFinite(r.duration_ms) ?
      duration(r.duration_ms) + " · " + durationSources.get(r.duration_source ?? "unavailable") : "Não informada"
  ]), 5);
}

function render(snapshot) {
  const real = snapshot.modes.real;
  let title = "Nenhum evento real observado";
  let info = "Isso não confirma se o hook foi carregado pelo Codex.";
  if (snapshot.log_state === "missing") {
    title = "Aguardando o primeiro registro";
    info = "O arquivo ainda não existe. O painel não confirma se o hook está ativo.";
  } else if (snapshot.log_state === "unavailable") {
    title = "Arquivo de eventos inacessível";
    info = "Confira a permissão de leitura e o caminho usado ao abrir este painel.";
  } else if (snapshot.log_state === "too_large") {
    title = "Arquivo não examinado";
    info = "O tamanho excede o limite deste painel. Não é possível confirmar contagens.";
  } else if (real.post_tool_use > 0) {
    title = "PostToolUse real registrado";
    info = "O painel recebeu uma chamada. A janela de captura abaixo informa se ele pode receber novas chamadas.";
  } else if (real.session_starts > 0) {
    title = "Sessão registrada; falta a chamada de ferramenta";
    info = "Chegou SessionStart, mas nenhum PostToolUse aceito. Confira se a ferramenta foi usada e se o evento não foi filtrado.";
  } else if (real.ignored > 0) {
    title = "O hook recebeu eventos, mas o filtro os ignorou";
    info = "Nenhuma chamada passou pelo filtro desta sessão.";
  }
  const session = snapshot.session;
  if (session.state === "armed") info += " Captura local habilitada até " + timestamp(session.expires_at) + "; isso não prova a aprovação do hook no Codex.";
  if (session.state === "expired") info += " A janela local de captura expirou.";
  if (session.state === "off") info += " A sessão local de captura não está habilitada.";
  if (snapshot.log_at_limit) info += " O arquivo atingiu o limite do coletor. Novos eventos não serão gravados até arquivar o registro atual.";
  if (snapshot.integrity_issues) info += " Linhas rejeitadas: " + snapshot.integrity_issues + ".";
  if (snapshot.pending_line) info += " Última linha incompleta; ela não entra na contagem.";
  diagnosis.textContent = title;
  detail.textContent = info;
  renderOperations(snapshot.operations, snapshot.log_state === "ready" && !real.integrity_issues && !real.pending_line);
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
  } catch {
    diagnosis.textContent = "Sem conexão com o painel local";
    detail.textContent = "As contagens na tela não foram atualizadas.";
  } finally {
    fetching = false;
  }
}

void refresh();
setInterval(refresh, 2000);
