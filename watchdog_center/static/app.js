"use strict";

const $ = id => document.getElementById(id);
const number = new Intl.NumberFormat("ru-RU");
const date = new Intl.DateTimeFormat("ru-RU", {dateStyle: "short", timeStyle: "short"});
const coverage = {available: "Данные доступны", partial: "Неполная история", missing: "Нет данных"};
const health = {available: ["Доступен", "good"], stale: ["Устарел", "warn"], unavailable: ["Недоступен", "error"]};
let state;
let refreshing = false;
let historyRequest;
let chartRows = [];

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function write(id, text) {
  $(id).textContent = text;
}

function tokens(value) {
  return value == null ? "—" : number.format(BigInt(value));
}

function when(value) {
  if (value == null) return "—";
  const time = new Date(value * 1000);
  return Number.isNaN(time.getTime()) ? "—" : date.format(time);
}

function updateSelect(id, values, placeholder) {
  const select = $(id);
  const was = select.value;
  const choices = [...new Set(values)].sort((a, b) => a.localeCompare(b, "ru"));
  if (select.options.length === choices.length + 1 && choices.every((value, i) => select.options[i + 1].value === value)) return;
  select.replaceChildren(new Option(placeholder, ""), ...choices.map(value => new Option(value, value)));
  select.value = choices.includes(was) ? was : "";
}

function render() {
  if (!state) return;
  updateSelect("host", state.sources.map(source => source.host_id), "Все хосты");
  updateSelect("project", state.sources.map(source => source.project_id), "Все проекты");
  updateSelect("source", state.sources.map(source => source.id), "Все источники");
  const sources = state.sources.filter(source => (!$("host").value || source.host_id === $("host").value) &&
    (!$("project").value || source.project_id === $("project").value) && (!$("source").value || source.id === $("source").value));
  const bySource = new Map(sources.map(source => [source.id, source]));
  const query = $("query").value.trim().toLocaleLowerCase("ru");
  const chats = state.chats.filter(chat => bySource.has(chat.source_id) &&
    `${chat.title || ""} ${chat.chat_id}`.toLocaleLowerCase("ru").includes(query))
    .sort((a, b) => (b.last_activity_at ?? 0) - (a.last_activity_at ?? 0));
  const known = chats.filter(chat => chat.total_tokens != null);
  const partial = known.filter(chat => chat.usage_status === "partial").length;
  write("metric-sources", `${sources.filter(source => source.availability === "available").length} / ${sources.length}`);
  write("metric-sources-note", sources.some(source => source.availability !== "available") ? "Есть устаревшие или недоступные источники" : "");
  write("metric-chats", number.format(chats.length));
  write("metric-chats-note", `Расход известен для ${known.length} из ${chats.length}`);
  const total = sources.length === 1 && known.length ? known.reduce((sum, chat) => sum + BigInt(chat.total_tokens), 0n) : null;
  write("metric-tokens", tokens(total));
  write("metric-tokens-note", sources.length > 1 ? "Выберите источник для суммы" :
    (known.length < chats.length || partial ? "Сумма по доступным данным" : ""));
  const updated = sources.reduce((latest, source) => Math.max(latest, source.last_success_at ?? -1), -1);
  write("metric-updated", when(updated < 0 ? null : updated));

  $("source-rows").replaceChildren(...sources.map(source => {
    const item = node("li");
    const heading = node("div", null, "source-heading");
    const [label, tone] = health[source.availability] || ["Неизвестно", "muted"];
    heading.append(node("strong", source.id), node("span", label, tone));
    item.append(heading, node("p", `${source.host_id} · ${source.project_id}`, "muted"));
    if (source.error) item.append(node("small", source.error));
    return item;
  }));
  if (!sources.length) $("source-rows").append(node("li", state.sources.length ? "Источники по фильтрам не найдены" : "Нет снимков коллектора", "muted"));

  const focused = document.activeElement?.dataset.session;
  $("session-rows").replaceChildren(...chats.map(chat => {
    const row = node("tr");
    const name = node("td");
    const control = node("button", chat.title || chat.chat_id, "chat-button");
    control.type = "button";
    control.dataset.session = JSON.stringify([chat.source_id, chat.chat_id]);
    control.addEventListener("click", () => openHistory(chat));
    name.append(control);
    if (chat.title) name.append(node("p", chat.chat_id, "muted mono"));
    const usage = node("td", tokens(chat.total_tokens), "numeric");
    usage.append(node("p", coverage[chat.usage_status], "muted"));
    const source = bySource.get(chat.source_id);
    const location = node("td", source.id);
    location.append(node("p", `${source.host_id} · ${source.project_id}`, "muted"));
    row.append(name, usage, location, node("td", when(chat.last_activity_at), "numeric"));
    return row;
  }));
  if (focused) [...$("session-rows").querySelectorAll("button")]
    .find(button => button.dataset.session === focused)?.focus({preventScroll: true});
  $("session-table").hidden = !chats.length;
  $("empty").hidden = !!chats.length;
  write("empty", state.chats.length ? "Чаты по фильтрам не найдены" : "Видимых чатов пока нет");
}

function gib(value) {
  if (value == null) return "—";
  return `${(value / 2 ** 30).toLocaleString("ru-RU", {maximumFractionDigits: 1})} ГиБ`;
}

function memoryText(memory) {
  return memory ? `${gib(memory.total_bytes - memory.available_bytes)} из ${gib(memory.total_bytes)}` : "—";
}

function resourceMetric(label, value, note) {
  const metric = node("div", null, "metric");
  metric.append(node("span", label), node("strong", value));
  if (note) metric.append(node("small", note));
  return metric;
}

function resourceTable(columns, rows, label) {
  const shell = node("div", null, "scroll");
  shell.tabIndex = 0;
  shell.setAttribute("aria-label", label);
  const table = node("table");
  const header = table.createTHead().insertRow();
  for (const column of columns) {
    const cell = node("th", column);
    cell.scope = "col";
    header.append(cell);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.append(node("td", value ?? "—"));
  }
  shell.append(table);
  return shell;
}

function renderInfrastructure() {
  const resources = $("host-resources");
  const inventory = $("git-inventory");
  resources.replaceChildren();
  inventory.replaceChildren();
  for (const host of state.hosts || []) {
    const article = node("article", null, "host-card");
    article.append(node("h3", host.host_id), node("p", `Измерено ${when(host.observed_at)}${host.stale ? " · устарело" : ""}`,
      host.stale ? "warn" : "muted"));
    const metrics = node("div", null, "metrics");
    const percent = value => value == null ? "—" : `${value.toLocaleString("ru-RU")}%`;
    metrics.append(resourceMetric("CPU", percent(host.cpu?.busy_percent), host.cpu && `Ожидание ввода-вывода ${percent(host.cpu.io_wait_percent)}`),
      resourceMetric("RAM", memoryText(host.memory.ram)), resourceMetric("Swap", memoryText(host.memory.swap)),
      resourceMetric("Load average", host.load?.map(value => value.toLocaleString("ru-RU", {maximumFractionDigits: 2})).join(" / ") || "—", "1, 5 и 15 минут"),
      resourceMetric("Давление CPU / памяти / I/O", ["cpu", "memory", "io"].map(key => percent(host.pressure_avg10[key])).join(" / "), "PSI за 10 секунд"));
    article.append(metrics);
    if (host.disks.length) article.append(resourceTable(["Диск", "Занято", "Доступно", "Всего", "Свободные inode"],
      host.disks.map(({name, usage}) => [name, usage ? gib(usage.used_bytes) : "Недоступен", gib(usage?.available_bytes),
        gib(usage?.total_bytes), usage?.available_inodes == null ? null : number.format(usage.available_inodes)]), "Диски"));
    resources.append(article);

    for (const repository of host.repositories) {
      const card = node("article", null, "host-card");
      card.append(node("h3", repository.name), node("p", `${host.host_id}${host.stale ? " · снимок устарел" : ""}`, host.stale ? "warn" : "muted"));
      if (repository.worktrees?.length) {
        const rows = repository.worktrees.map(tree => [tree.path, tree.branch || (tree.detached ? "Detached HEAD" : "—"),
          tree.head?.slice(0, 12), [tree.locked && "Заблокирован", tree.prunable && "Prunable", tree.bare && "Bare"].filter(Boolean).join(" · ") || "—"]);
        card.append(resourceTable(["Рабочая копия", "Ветка", "Коммит", "Статус"], rows, "Рабочие копии Git"));
      } else {
        card.append(node("p", repository.worktrees ? "Рабочих копий нет" : "Репозиторий недоступен", "muted"));
      }
      inventory.append(card);
    }
  }
  if (!resources.childElementCount) resources.append(node("p", "Нет измерений хоста", "muted"));
  if (!inventory.childElementCount) inventory.append(node("p", "Нет снимков репозиториев", "muted"));
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const response = await fetch("/api/status");
    if (!response.ok) throw new Error("snapshot unavailable");
    state = await response.json();
    render();
    renderInfrastructure();
    write("status", `Панель обновлена ${when(Date.now() / 1000)}`);
  } catch {
    write("status", state ? "Не удалось обновить панель. Показан предыдущий снимок." : "Снимок недоступен");
  } finally {
    refreshing = false;
  }
}

function drawHistory() {
  const canvas = $("history-chart");
  const known = chartRows.filter(row => row.total_tokens != null);
  canvas.hidden = !known.length;
  if (!known.length) return;
  const {width, height} = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const styles = getComputedStyle(document.documentElement);
  const padding = 18;
  const first = chartRows[0].observed_at;
  const last = chartRows.at(-1).observed_at;
  const max = Math.max(1, ...known.map(row => Number(row.total_tokens)));
  ctx.strokeStyle = styles.getPropertyValue("--line");
  ctx.beginPath();
  ctx.moveTo(padding, height - padding);
  ctx.lineTo(width - padding, height - padding);
  ctx.stroke();
  ctx.strokeStyle = styles.getPropertyValue("--accent");
  ctx.fillStyle = ctx.strokeStyle;
  ctx.lineWidth = 2;
  ctx.beginPath();
  let previous = false;
  const points = [];
  for (const row of chartRows) {
    if (row.total_tokens == null) { previous = false; continue; }
    const x = last === first ? width / 2 : padding + (width - 2 * padding) * (row.observed_at - first) / (last - first);
    const y = height - padding - (height - 2 * padding) * Number(row.total_tokens) / max;
    if (previous) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    points.push([x, y]);
    previous = true;
  }
  ctx.stroke();
  for (const [x, y] of points) {
    ctx.beginPath();
    ctx.arc(x, y, 3, 0, Math.PI * 2);
    ctx.fill();
  }
}

async function openHistory(chat) {
  historyRequest?.abort();
  const request = new AbortController();
  historyRequest = request;
  write("history-title", chat.title || "История чата");
  write("history-id", chat.chat_id);
  write("history-status", "Чтение наблюдений");
  chartRows = [];
  $("history-chart").hidden = true;
  $("history-table").hidden = true;
  if (!$("history").open) $("history").showModal();
  const query = new URLSearchParams({source_id: chat.source_id, chat_id: chat.chat_id});
  try {
    const response = await fetch(`/api/history?${query}`, {signal: request.signal});
    if (!response.ok) throw new Error("history unavailable");
    const data = await response.json();
    if (request.signal.aborted) return;
    chartRows = data.observations;
    $("history-rows").replaceChildren(...[...chartRows].reverse().map(observation => {
      const row = node("tr");
      row.append(node("td", when(observation.observed_at)), node("td", tokens(observation.total_tokens), "numeric"),
        node("td", coverage[observation.usage_status]));
      return row;
    }));
    $("history-table").hidden = !chartRows.length;
    write("history-status", chartRows.length === 200 ? "Последние 200 наблюдений" : "Накопительные снимки потребления");
    drawHistory();
  } catch {
    if (!request.signal.aborted) write("history-status", "История недоступна");
  }
}

function updateNavigation() {
  const current = location.hash || "#overview";
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === current) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}

const savedTheme = localStorage.getItem("watchdog-theme");
if (savedTheme === "light" || savedTheme === "dark") document.documentElement.dataset.theme = savedTheme;
$("theme").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark" ||
    (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
  const next = dark ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("watchdog-theme", next);
  if ($("history").open) drawHistory();
});
$("refresh").addEventListener("click", refresh);
$("filters").addEventListener("submit", event => event.preventDefault());
$("filters").addEventListener("input", render);
$("history").addEventListener("close", () => historyRequest?.abort());
window.addEventListener("resize", () => { if ($("history").open) drawHistory(); });
window.addEventListener("hashchange", updateNavigation);
updateNavigation();
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 10000);
