import { button, element } from "./process-editor.js";

const format = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
const statusNames = { calculated: "По источникам", incomplete: "Недостаточно данных", estimate: "Инженерная оценка" };
const measures = ["piece", "setup", "batch_size", "batch", "unit"];
const modeTitles = { sources: "Только источники", assistant: "Помощник" };
const labels = { piece: "Тшт", setup: "Тпз", batch: "Партия", unit: "Тшт-к" };
const parameters = { ...labels, batch_size: "Партия", auxiliary: "Тв", service: "Обслуживание",
  service_percent: "Обслуживание", rest_percent: "Отдых", handling_gross: "Установка и снятие с добавками",
  transition_time: "Вспомогательное время на проход",
  rest: "Отдых", service_rest_percent: "Обслуживание и отдых", prepare: "Подготовка",
  finish: "Завершение", setup_total: "Комплекс Тпз", before: "До обработки", after: "После обработки",
  length: "Длина", diameter: "Диаметр", approach: "Подвод", overrun: "Перебег", passes: "Проходы",
  count: "Повторы", minutes: "Время", speed: "Скорость", feed: "Подача", main: "Основное время",
  load: "Загрузка", cycle: "Цикл", teeth: "Зубья", rpm_limit: "Предел оборотов",
  rpm_min: "Минимум оборотов", feed_limit: "Предел подачи", diameter_limit: "Предел диаметра",
  stroke_mm: "Ход станка", seconds: "Длительность", allowance: "Припуск на сторону",
  depth: "Глубина за проход", travel: "Путь инструмента", supplements: "Обслуживание и отдых",
  start_speed: "Начальная скорость", end_speed: "Конечная скорость", rpm: "Частота вращения",
  actual_speed: "Фактическая скорость", minute_feed: "Минутная подача", loads: "Загрузки",
  occupancy: "Занятость оборудования" };
const origins = { drawing: "Чертёж", document: "Документ", model: "Qwen",
  engineer: "Технолог", derived: "Расчёт" };

export function parameterLines(op) {
  const rows = [];
  for (const [key, item] of Object.entries(op.calculation?.parameters || {})) {
    const name = key.split(".").at(-1);
    const scope = key.startsWith("step.") ? "Переход " + key.split(".").slice(1, 3).join(".") :
      key.startsWith("setup.") ? "Установ " + key.split(".")[1] :
      key.startsWith("action.") ? op.calculation.fields.actions?.find(a => a.action === key.split(".")[1])?.name : "";
    const pass = key.includes(".pass.") ? "Проход " + key.split(".")[4] : "";
    const title = [scope, pass, parameters[name] || name].filter(Boolean).join(" · ");
    const value = item.status === "incomplete" ? "—" : number(item.value) + " " + item.unit;
    const reference = item.source ? [item.source.metadata.title, item.source.table,
      item.source.sheet || "с. " + item.source.page, item.source.row + "/" + item.source.column].join(" · ") : null;
    const proposed = typeof item.proposal === "number" && item.proposal !== item.value ?
      "Предложение Qwen · " + number(item.proposal) + " " + item.unit : "";
    const links = (item.evidence_ids || []).filter(id =>
      /^https:\/\/(www\.kennametal\.com|www\.tallk\.ru|ru\.djvu\.online|meganorm\.ru)\//.test(id));
    const refs = [...new Set([...(item.drawing_refs || []), ...(item.evidence_ids || [])])];
    const summary = [statusNames[item.status], origins[item.origin], reference, proposed, item.reason,
      ...item.issues].filter(Boolean).join(" · ");
    const note = [summary, item.verify, item.alternative].filter(Boolean).join(" · ");
    rows.push({ key, title, value, summary, note, state: item.status, id: item.source?.id, links, refs,
      dependencies: item.depends || [], affects: item.affects || [], verify: item.verify, alternative: item.alternative });
  }
  return rows;
}

export function searchLines(op) {
  const search = op.retrieval;
  if (!search) return [];
  const lines = ["Поиск · " + search.stop];
  for (const check of search.visual_checks || []) lines.push(check.message);
  if (search.requests != null) {
    lines.push(["Запросов " + search.requests, "токенов " + search.tokens,
      search.cost_rub == null ? "Стоимость неизвестна" : number(search.cost_rub) + " ₽",
      number(search.seconds) + " с"].join(" · "));
  }
  for (const [question, scope] of Object.entries(search.remaining || {})) {
    lines.push("Уточнить · " + question + " · " + scope.join(", "));
  }
  for (const target of search.prefetch_errors || []) {
    lines.push("Не удалось заранее проверить таблицу · " + target);
  }
  for (const row of [...(search.initial_tables || []), ...search.events.flat()]) {
    if (row.result.error) lines.push(row.result.error);
    lines.push(...(row.result.issues || []));
    for (const key of ["matches", "unknown", "rejected"]) {
      for (const hit of row.result[key] || []) {
        const status = { matches: "Кандидат", unknown: "Уточнить", rejected: "Отклонено" }[key];
        lines.push([status, hit.document_id || hit.document, hit.key || "с. " + hit.page, hit.text, hit.use,
          ...(hit.rejected || []), ...(hit.missing || [])].filter(Boolean).join(" · "));
      }
    }
  }
  return [...new Set(lines)];
}
const captions = ["Операция", "Станок", "Инструмент", "Тшт", "Тпз", "N", "Партия", "Тшт-к", "Статус"];

function number(value) {
  return value == null || value === "" ? "—" : format.format(Number(String(value).replace(",", ".")));
}

function location(source) {
  return [source.document, source.page && "с. " + source.page,
    source.table && "табл. " + source.table, source.sheet, source.row && "строка " + source.row,
    source.date].filter(Boolean).join(" · ");
}

export function evidenceLines(op) {
  const reviews = Object.entries(op.diameter_review || {}).map(([zone, review]) => {
    const outcome = review.accepted ? "Принята согласованная оценка Qwen" : "Оставлены исходные размеры";
    return ["Сверка диаметров", zone, outcome, ...review.issues].join(" · ");
  });
  const toolIds = new Set(op.tools);
  for (const setup of op.calculation?.fields.setups || []) {
    for (const step of setup.transitions) {
      if (step.resource?.tool_id) toolIds.add(step.resource.tool_id);
    }
  }
  const sources = op.sources.filter(item => op.machines.includes(item.id) || toolIds.has(item.id));
  const result = sources.map(item => [item.id, item.name || item.text, location(item.source || item)].join(" · "));
  result.push(...searchLines(op));
  if (op.action_review) {
    const review = op.action_review;
    result.push("Уточнение Qwen · принято исправлений " + review.accepted.length +
      " · причины первого отказа · " + review.issues.join(" · "));
  }
  for (const issue of op.action_issues || []) result.push("Требует проверки · " + issue);
  const fields = op.calculation?.fields;
  if (fields?.time_basis?.batch_setups) {
    result.push("Ручные действия и способы проверки предложены Qwen. Сверьте массы, размеры и условия наладки с технологом.");
  }
  for (const action of fields?.actions || []) {
    result.push(["Оценка", action.name, number(action.seconds) + " с × " + action.count +
      " = " + number(action.minutes) + (action.scope === "batch" ? " мин/партию" : " мин/шт."),
      action.reason, action.verify, action.alternative].join(" · "));
  }
  if (op.explanation) result.push("Комментарий Qwen · " + op.explanation);
  const profile = fields?.machine_table;
  if (profile) result.push(profile.model + " · " + location(profile) + " · " + profile.limits.rpm_min +
    "…" + profile.limits.rpm_limit + " об/мин");
  if (profile?.url) result.push(profile.url);
  if (fields?.conditions) result.push("Условия · " + fields.conditions);
  if (op.calculation?.status === "estimate" && fields?.action_scenarios) {
    for (const [key, scenario] of Object.entries(fields.action_scenarios)) {
      const label = { main: "Основной вариант", minimum: "Минимум", maximum: "Максимум" }[key];
      result.push(label + " · оценка Тшт-к " + number(scenario.value) + " мин/шт. · " + scenario.basis);
    }
  }
  const basis = fields?.time_basis;
  if (basis) result.push(basis.method, basis.document, basis.url, ...basis.references);
  for (const norm of fields?.norms || []) {
    result.push([location(norm), number(norm.value) + " " + norm.unit, norm.fixture,
      norm.capacity && number(norm.capacity) + " мм", norm.tool_count && norm.tool_count + " инстр."].filter(Boolean).join(" · "));
  }
  for (const [i, setup] of (fields?.setups || []).entries()) {
    for (const [j, step] of setup.transitions.entries()) {
      const prefix = [i + 1, j + 1].join(".") + " · ";
      if (step.zones) result.push(prefix + "Общий проход · " +
        step.zones.map(zone => zone.surface_id + " / " + zone.drawing_ref).join(", ") +
        " · " + step.common_basis + " · время учтено один раз");
      const mode = step.mode_table || step.mode_candidate;
      if (step.mode_candidate) result.push(prefix + "Кандидат без начисления времени");
      if (mode?.passes) result.push(prefix + "Проходов по карте " + mode.passes.length +
        ", предложено " + number(mode.requested));
      const length = step.length_source;
      if (length) result.push(prefix + "Длина |" + length.formula + "| мм · " + length.reason);
      if (mode) result.push(prefix + mode.insert + " · " + mode.reference, mode.source, mode.settings);
      const resource = step.resource;
      if (resource) {
        const name = resource.tool_id || (resource.status === "cooperation" ? "Кооперация" : "Проверить закупку");
        result.push(prefix + [name, resource.basis].filter(Boolean).join(" · "));
        for (const [id, reason] of Object.entries(resource.rejected || {})) {
          result.push(prefix + id + " · исключён · " + reason);
        }
      }
      for (const issue of step.issues || []) result.push(prefix + issue);
    }
  }
  return [...reviews, ...result];
}

function section(title, content, print) {
  const group = element(print ? "section" : "details", "", "standard-group");
  group.append(element(print ? "h3" : "summary", title));
  for (const line of content) group.append(element("p", line));
  return group;
}

function stockLines(stock) {
  if (!stock) return [];
  const source = stock.capability || {};
  const message = stock.within_limits == null ? "Диапазон не проверен" :
    stock.within_limits ? "В пределах участка" : "Вне диапазона участка";
  return [
    [stock.material, stock.dimensions, stock.tolerance].filter(Boolean).join(" · "),
    stock.basis, "Масса до обработки " + number(stock.mass_kg) + " кг · готовая деталь " + number(stock.finished_kg) + " кг",
    stock.mass_basis, [message, location(source), source.text].filter(Boolean).join(" · "),
    ...(stock.missing || []),
  ].filter(Boolean);
}

function chainLines(draft) {
  const lines = [];
  for (const surface of draft.surfaces || []) {
    const title = surface.id + " · " + surface.name;
    const chains = draft.standard.coverage.chains?.[surface.id];
    if (!chains) lines.push(title + " · " + (surface.exclusion || "Нет назначения"));
    for (const chain of chains || []) {
      lines.push([title, ...Object.values(chain.labels),
        chain.target_mm && "Цель " + chain.target_mm.map(number).join("…") + " мм",
        "Суммарное изменение " + number(chain.change_mm) + " мм", ...chain.issues].filter(Boolean).join(" · "));
      for (const step of chain.steps) {
        lines.push([step.key, step.drawing_ref, number(step.before) + " → " + number(step.after) + " мм",
          "на сторону " + number(step.side_mm) + " мм",
          step.diameter_mm != null && "на диаметр " + number(step.diameter_mm) + " мм",
          step.basis].filter(Boolean).join(" · "));
      }
    }
  }
  return lines;
}

function openOperation(number, parameter) {
  const target = document.getElementById("operation-" + number);
  if (!target) return;
  target.open = true;
  const entry = parameter && target.querySelector('[data-parameter="' + parameter + '"] > button');
  if (entry) {
    for (let parent = entry.parentElement; parent; parent = parent.parentElement) {
      if (parent.tagName === "DETAILS") parent.open = true;
    }
    if (entry.getAttribute("aria-expanded") === "false") entry.click();
    entry.scrollIntoView({ block: "center" });
    entry.focus({ preventScroll: true });
    return;
  }
  target.querySelector(".time-section > button")?.focus({ preventScroll: true });
  target.scrollIntoView({ block: "start" });
}

function resourceLabel(items) {
  return items.map(value => value.match(/Модель: ([^·]+)/)?.[1]?.trim() || value).join(", ") || "—";
}

function appendModeTotals(grid, standard, mode) {
  const data = standard.modes[mode];
  const row = grid.createTFoot().insertRow();
  const heading = row.insertCell();
  heading.colSpan = 3;
  heading.textContent = modeTitles[mode];
  for (const key of measures) {
    const cell = row.insertCell();
    if (key === "batch_size") {
      cell.textContent = data.coverage.batch ? number(standard.batch_size) : "—";
    } else {
      cell.textContent = number(data.totals[key]);
      cell.append(element("small", data.coverage[key] + " из " + standard.rows.length));
    }
  }
  row.insertCell().textContent = data.partial ? "Частичная сумма" : "Итого";
}

function summaryTable(standard, print, mode = "assistant") {
  const grid = element("table", "", "standard-table");
  grid.createCaption().textContent = "Время в минутах · N в штуках · прочерк означает отсутствие данных";
  const header = grid.createTHead().insertRow();
  for (const title of captions) header.append(element("th", title));
  const body = grid.createTBody();
  for (const item of standard.rows) {
    const row = body.insertRow();
    const name = item.number + " · " + item.title;
    const first = row.insertCell();
    first.append(print ? element("strong", name) : button(name, () => openOperation(item.number)));
    for (const list of [item.machines, item.tools]) {
      const cell = row.insertCell();
      cell.textContent = resourceLabel(list);
      cell.title = list.join("\n");
    }
    for (const key of measures) {
      const state = item.states?.[key];
      const cell = row.insertCell();
      const allowed = mode === "assistant" || state === "calculated";
      cell.textContent = allowed ? number(item[key]) : "—";
      if (state && item[key] != null) {
        if (allowed && !print) {
          const field = key === "batch_size" ? "order.batch_size" : key;
          cell.replaceChildren(button(number(item[key]), () => openOperation(item.number, field)));
        }
        cell.dataset.status = state;
        cell.append(element("small", allowed ? statusNames[state] : "Исключено"));
      }
    }
    row.insertCell().textContent = mode === "sources" && item.status === "estimate"
      ? "Есть допущения" : statusNames[item.status];
    row.dataset.status = item.status;
  }
  const wrap = element("div", "", "standard-scroll");
  wrap.append(grid);
  if (standard.modes) {
    appendModeTotals(grid, standard, "sources");
    if (mode === "assistant") appendModeTotals(grid, standard, "assistant");
    return wrap;
  }
  const total = grid.createTFoot().insertRow();
  const heading = total.insertCell();
  heading.colSpan = 3;
  heading.textContent = standard.partial ? "Частичная сумма" : "Итого по детали";
  for (const key of measures) {
    total.insertCell().textContent = number(key === "batch_size" ? standard.batch_size : standard.totals[key]);
  }
  total.insertCell().textContent = standard.estimate ? "Оценка" : standard.partial ? "Неполно" : "По источникам";
  return wrap;
}

function showTable(data, mode) {
  const dialog = element("dialog", "", "standard-dialog");
  const close = button("Закрыть", () => dialog.close());
  const grid = summaryTable(data, false, mode);
  grid.addEventListener("click", event => {
    if (event.target.closest("button")) dialog.close();
  }, true);
  dialog.append(close, element("h2", "Нормирование по операциям"), grid);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  document.body.append(dialog);
  dialog.showModal();
}

export function highlights(standard, mode, print) {
  const data = standard.modes[mode];
  const panel = element("div", "", "time-highlights");
  panel.append(element("strong", data.partial ? "Частичная сумма" : "Трудоёмкость детали"));
  const grid = element("div", "", "time-kpis");
  function metric(key, label, value, status, entries) {
    const box = element("div");
    const unit = ["batch", "setup"].includes(key) ? " мин/партию" : " мин/шт.";
    box.append(element("span", label), element("strong", value == null ? "—" : number(value) + unit),
      element("small", entries.length + " из " + standard.rows.length + " операций · " + statusNames[status]));
    if (entries.length && !print) {
      const links = element("details");
      links.append(element("summary", "Состав суммы"));
      for (const [id, minutes] of entries) {
        links.append(button(id + " · " + number(minutes), () => openOperation(id, key)));
      }
      box.append(links);
    }
    grid.append(box);
  }
  for (const key of ["piece", "setup", "unit", "batch"]) {
    const count = data.coverage[key];
    const estimated = count > standard.modes.sources.coverage[key];
    const entries = standard.rows.filter(row => !data.excluded[key].includes(row.number));
    metric(key, labels[key], data.totals[key], !count ? "incomplete" : estimated ? "estimate" : "calculated",
      entries.map(row => [row.number, row[key]]));
  }
  for (const [key, item] of Object.entries(data.components || {})) {
    metric(key, key === "main" ? "То · основное" : "Тв · вспомогательное", item.total, item.status, Object.entries(item.values));
  }
  panel.append(grid);
  if (data.components) panel.append(element("p", "То и Тв входят в Тшт. Повторно их не прибавляют."));
  return panel;
}

function comparison(data, print) {
  const content = element("div");
  const result = element("div");
  function show(mode) {
    result.replaceChildren(highlights(data, mode, print));
    if (!print) result.append(button("Открыть таблицу на весь экран", () => showTable(data, mode)));
    result.append(summaryTable(data, print, mode));
    for (const key of mode === "sources" ? ["sources"] : ["sources", "assistant"]) {
      const lines = Object.entries(data.modes[key].excluded)
        .filter(([, numbers]) => numbers.length)
        .map(([name, numbers]) => labels[name] + " · " + numbers.join(", "));
      if (lines.length) result.append(section(modeTitles[key] + " · исключены по показателям", lines, print));
    }
  }
  if (!print) {
    const label = element("label", "Режим расчёта ");
    const selector = element("select");
    for (const [value, title] of Object.entries(modeTitles)) selector.add(new Option(title, value));
    selector.value = "assistant";
    selector.addEventListener("change", () => show(selector.value));
    label.append(selector);
    content.append(label);
  }
  content.append(element("p", "Под суммой указан охват операций. Помощник включает подтверждённые значения и оценки."), result);
  show("assistant");
  return content;
}

export function standardPanel(draft, print = false) {
  const data = draft.standard;
  const panel = element(print ? "section" : "details", "", "audit-section route-standard");
  if (!print && data.modes) panel.open = true;
  const count = data.coverage.times;
  const heading = "Нормирование · " + count.complete + " из " + count.total + " операций";
  panel.append(element(print ? "h2" : "summary", heading));
  const body = element("div", "", "standard-body");
  const counters = element("div", "", "standard-counts");
  for (const [key, title] of Object.entries({ allowances: "Припуски", modes: "Режимы", times: "Тшт и Тпз" })) {
    const item = data.coverage[key];
    const box = element("span", title);
    box.append(element("strong", item.complete + " / " + item.total));
    counters.append(box);
  }
  body.append(counters, element("p", "По источникам · " + data.source_count + " операций. Остальные строки требуют проверки исходных данных."));
  if (draft.retrieval) {
    const search = draft.retrieval;
    body.append(element("p", "Поиск Qwen · запросов " + search.requests + " · токенов " + search.tokens +
      " · " + number(search.cost_rub) + " ₽ · " + number(search.seconds) + " с"));
  }
  if (draft.time_history?.length) {
    const lines = [];
    for (const event of [...draft.time_history].reverse()) {
      const action = { edit: "Правка", accept: "Принят сценарий", reject: "Отклонён сценарий", source: "Смена источника" }[event.action];
      lines.push(["№" + event.version, event.number, action, event.author, event.at, event.reason].join(" · "));
      for (const [scope, values] of Object.entries({ ...event.operations, "Сумма по детали": event.totals })) {
        for (const [key, change] of Object.entries(values)) {
          lines.push(scope + " · " + labels[key] + " · " + number(change.before) + " → " + number(change.after) + " мин");
        }
      }
    }
    body.append(section("Изменения расчёта · " + draft.time_history.length, lines, print));
  }
  if (draft.status === "stale" || draft.decisions_pending) {
    body.append(element("strong", "Устаревший расчёт · пересоберите маршрут"));
  } else if (data.modes) {
    body.prepend(comparison(data, print));
  } else {
    if (!print) {
      const description = data.partial ? "Частичная сумма" : "Итого по детали";
      body.append(element("strong", description + (data.estimate ? " · оценка" : "")),
        element("p", "Тшт " + number(data.totals.piece) + " мин · Тпз " + number(data.totals.setup) +
          " мин · Тшт-к " + number(data.totals.unit) + " мин"),
        button("Открыть таблицу на весь экран", () => showTable(data)));
    }
    body.append(summaryTable(data, print));
  }
  if (!data.modes && data.excluded.length) body.append(element("p", "Исключены из суммы · " + data.excluded.join(", "), "scenario-note"));
  const limits = [...data.issues];
  for (const row of data.rows) {
    for (const text of [...row.missing, ...row.warnings]) limits.push(row.number + " · " + text);
  }
  if (limits.length) body.append(section("Что требуется для подтверждения", limits, print));
  if (draft.stock) body.append(section("Заготовка и возможности участка", stockLines(draft.stock), print));
  body.append(section("Цепочки размеров", chainLines(draft), print));
  if (draft.preliminary) {
    body.append(section("Предварительный маршрут", draft.preliminary.map(op =>
      [op.number, op.title, op.action, ...op.setups.map(setup => setup.name + " · " + setup.transitions.join(" → "))].join(" · ")), print));
  }
  panel.append(body);
  return panel;
}
