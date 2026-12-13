// Shared by the report tab, print layout and portable local files.
export function requirementView(draft, groups) {
  if (!draft?.evidence) return draft;
  const key = item => JSON.stringify([item.label, item.box]);
  const index = new Map();
  for (const group of draft.corrections ? [] : groups || []) {
    for (const line of group.lines) index.set(key(line), group);
  }
  // Keep original IDs and saved versions intact, including references to a middle line.
  const evidence = { ...draft.evidence };
  for (const [id, item] of Object.entries(evidence)) {
    if (item.section !== "annotation") continue;
    const group = item.lines ? item : index.get(key(item));
    if (!group) continue;
    const label = group.label.replace(/^(\d+\.)(?=[^\s\d])/, "$1 ")
      .replace(/(\d)(мм|шт\.)/g, "$1 $2")
      .replace(/ ([а-я]\)) /gi, "\n$1 ");
    evidence[id] = { ...item, ...group, label };
  }
  return { ...draft, evidence };
}

export function distinctRefs(ids, evidence) {
  const seen = new Set();
  return [...new Set(ids)].filter(id => {
    const item = evidence[id];
    if (!item?.lines) return true;
    const key = JSON.stringify([item.label, item.box]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function engineerView(draft, openDrawing, reviewStatus) {
  const panel = document.createElement("section");
  panel.className = "engineer-view";
  const styles = document.createElement("style");
  styles.textContent = `
    .engineer-view { min-width:0; max-width:100%; overflow-wrap:anywhere; font-size:.91rem; line-height:1.5 }
    .engineer-view h2, .engineer-view h3 { margin:.85em 0 .4em; color:#145fa8; font-weight:680 }
    .engineer-view p { margin:.6em 0 }
    .engineer-view .conflict { border-left:3px solid #ba3f32; background:#fff0eb; padding:8px; color:#85271c }
    .engineer-view .drawing-refs { display:flex; flex-wrap:wrap; gap:4px }
    .engineer-view .drawing-refs button, .engineer-view .drawing-refs span { max-width:100%; overflow-wrap:anywhere; white-space:pre-line }
    .engineer-view .engineer-scroll tbody tr:hover { background:#edf5ff }
    .engineer-view .engineer-scroll th { color:#243444; font-weight:600 }
    .engineer-view .engineer-scroll td { vertical-align:middle }
    .engineer-view details { border:1px solid #c6cfd9; padding:.7em; margin:.5em 0; border-radius:3px; background:white }
    .engineer-view summary { cursor:pointer; font-weight:620; color:#203b59 }
    .engineer-view button, .drawing-refs span { display:inline-block; padding:.3em .55em; margin:2px; font:inherit; text-align:left;
      border:1px solid #afc2d6; border-radius:3px; background:white; color:#145fa8; cursor:pointer }
    .engineer-view button:hover { background:#e8f2fd }
    .engineer-kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(175px,100%),1fr)); gap:8px }
    .engineer-kpis>div { padding:12px; background:#e8f2fd; color:#243444; border-radius:3px; break-inside:avoid }
    .engineer-kpis strong { display:block; font-size:1.5em; color:#145fa8; font-variant-numeric:tabular-nums }
    .engineer-scroll { overflow:auto }
    .engineer-scroll table { width:100%; font-size:.89em; border-collapse:collapse; font-variant-numeric:tabular-nums }
    .engineer-scroll th { text-align:left; background:#e4ebf3 }
    .engineer-scroll td, .engineer-scroll th { padding:.45em; border-bottom:1px solid #d5dee8; min-width:4em; overflow-wrap:normal }
    .engineer-scroll td:first-child { min-width:10em }
    @media print {
      .engineer-view { font-size:9pt }
      .engineer-view button { display:inline; color:inherit; border:none; padding:0 }
      .engineer-view details::details-content { content-visibility:visible }
      .engineer-scroll { overflow:visible }
      .engineer-scroll table { table-layout:fixed; font-size:7pt }
      .engineer-scroll td, .engineer-scroll th { min-width:0; overflow-wrap:anywhere }
    }`;
  panel.append(styles);
  const standard = draft.standard;
  const data = standard.modes.assistant;
  const rows = standard.rows;
  const evidence = draft.evidence || {};
  const surfaces = new Map(draft.surfaces.map(surface => [surface.id, surface.name]));
  const format = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
  const totalsFormat = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const number = value => value == null ? "—" : format.format(value);
  const statuses = { calculated: "По источникам", estimate: "Инженерная оценка", incomplete: "Недостаточно данных" };
  const labels = { piece: "Тшт", setup: "Тпз", unit: "Тшт-к", batch: "Партия" };
  const names = {
    ...labels, main: "Основное время", auxiliary: "Вспомогательное время", load: "Загрузка",
    cycle: "Цикл оборудования", minutes: "Время приёма", count: "Повторы", before: "До обработки",
    after: "После обработки", approach: "Подвод", overrun: "Перебег", length: "Длина",
    feed: "Подача", speed: "Скорость", passes: "Проходы", diameter: "Диаметр",
    service_rest_percent: "Обслуживание и отдых", service: "Обслуживание", rest: "Отдых",
    setup_total: "Наладка", prepare: "Подготовка", finish: "Завершение", batch_size: "Размер партии",
    supplements: "Добавки", teeth: "Число зубьев", occupancy: "Занятость оборудования",
    rpm: "Частота вращения", allowance: "Припуск", depth: "Глубина резания",
    travel: "Рабочий ход", minute_feed: "Минутная подача"
  };
  function clean(value) {
    return String(value ?? "")
      .replace(/\b(?:pdf|text|sheet)\d+\b/gi, id => evidence[id]?.label || "выноска")
      .replace(/\b\d{3}\/[A-Z]\d+\b/g, "ресурс участка")
      .replace(/\bS\d{2,}\b/g, id => surfaces.get(id) || "поверхность")
      .replace(/\b(?:step|setup|operation|order|action)\.[\w.]+/g, key => names[key.split(".").at(-1)] || "параметр")
      .replace(/\b(?:piece|setup|batch|unit|main)\b/g, key => names[key]);
  }
  function add(parent, tag, content) {
    const node = document.createElement(tag);
    if (content != null) node.textContent = clean(content);
    parent.append(node);
    return node;
  }
  function table(parent, titles, entries) {
    const scroll = add(parent, "div");
    scroll.className = "engineer-scroll";
    const grid = add(scroll, "table");
    const header = grid.createTHead().insertRow();
    for (const title of titles) add(header, "th", title);
    const body = grid.createTBody();
    for (const items of entries) {
      const row = body.insertRow();
      for (const value of items) add(row, "td", value ?? "—");
    }
    return body;
  }
  function fold(parent, title) {
    const details = add(parent, "details");
    add(details, "summary", title);
    return details;
  }
  function drawing(parent, ids) {
    const group = add(parent, "div");
    group.className = "drawing-refs";
    for (const id of distinctRefs(ids, evidence)) {
      const ref = evidence[id];
      if (!ref) continue;
      if (openDrawing && ref.box) {
        const button = add(group, "button", ref.label);
        button.type = "button";
        button.onclick = () => openDrawing(id);
      } else add(group, "span", ref.label);
    }
  }
  function showCalculation(parent, op, row) {
    const calc = op.calculation;
    if (!calc) return;
    const graph = calc.parameters || {};
    const fields = calc.fields;
    const entries = [];
    const refs = new Set(op.drawing_refs);
    for (const [i, setup] of fields.setups.entries()) {
      for (const [j, step] of setup.transitions.entries()) {
        const result = calc.setups[i].transitions[j];
        const phase = {pilot: "Сверление под резьбу · ", tap: "Метчик · "}[step.phase] || "";
        const description = phase + (step.assumptions?.minutes?.action || evidence[step.drawing_ref]?.label || op.title);
        for (const id of [step.drawing_ref, ...(step.length_source?.refs || []), ...(step.action_refs || [])]) refs.add(id);
        entries.push([i + 1 + "." + (j + 1), description, number(step.count), number(step.before), number(step.after),
          number(step.length), number(step.approach), number(step.overrun), number(step.passes),
          number(step.speed), number(step.feed), number(result.minutes)]);
      }
    }
    if (entries.length) {
      add(parent, "h4", "Переходы");
      const cutting = entries.some(entry => entry.slice(3, 11).some(value => value !== "—"));
      const headings = ["№", "Работа или размер", "Повторы", "До, мм", "После, мм", "Длина, мм",
        "Подвод, мм", "Перебег, мм", "Проходы", "Скорость, м/мин", "Подача", "То, мин"];
      const pick = items => cutting ? items : [items[0], items[1], items[2], items.at(-1)];
      table(parent, pick(headings), entries.map(pick));
      if (row.piece == null) add(parent, "p", "Отдельные переходы показаны для сверки. Полное Тшт не рассчитано.");
    }
    if (refs.size) drawing(fold(parent, "Выноски на чертеже"), refs);
    if (fields.actions?.length) {
      const actions = fold(parent, "Действия и наладка");
      table(actions, ["Приём", "Секунды", "Повторы", "Минуты", "Учёт", "Проверка"], fields.actions.map(item =>
        [item.name, number(item.seconds), number(item.count), number(item.minutes),
          item.scope === "batch" ? "На партию" : "На деталь", item.verify]));
    }
    const proof = fold(parent, "Источники, допущения и формулы");
    for (const setup of fields.setups) {
      for (const step of setup.transitions) {
        const card = step.pilot_card;
        if (card && step.phase === "pilot") add(proof, "p", card.source + " · Ø" + number(card.pilot_mm) +
          " +" + number(card.upper_mm) + " мм · шаг " + number(card.pitch_mm) + " мм");
        if (step.reverse_basis) add(proof, "p", "Обратный ход метчика · " + step.reverse_basis);
      }
    }
    for (const note of Object.values(op.retrieval?.readings || {})) {
      add(proof, "h4", note.document + " · " + note.edition + " · с. " + note.page);
      add(proof, "p", "Интерпретация Qwen · " + note.method);
      add(proof, "p", "Требуется сверка · " + note.verify);
    }
    for (const line of [fields.conditions, fields.time_basis?.document, ...(fields.time_basis?.references || [])]) {
      if (line) add(proof, "p", line);
    }
    const values = [];
    for (const [key, item] of Object.entries(graph)) {
      if (item.value == null || item.status === "incomplete") continue;
      const parts = key.split(".");
      const name = names[parts.at(-1)];
      if (!name || parts[0] === "action") continue;
      const prefix = parts[0] === "step" ? parts.slice(1, 3).join(".") + " · " :
        parts[0] === "setup" && parts.length > 1 ? "Установ " + parts[1] + " · " : "";
      const pass = parts[3] === "pass" ? "Проход " + parts[4] + " · " : "";
      const affects = [...new Set((item.affects || []).map(field => names[field.split(".").at(-1)]).filter(Boolean))];
      const source = item.source;
      const address = source ? [source.metadata?.title, source.table, source.sheet || "с. " + source.page,
        source.row, source.column].filter(Boolean).join(" · ") : "";
      values.push([prefix + pass + name, number(item.value) + " " + item.unit, statuses[item.status],
        [address, item.reason, item.alternative].filter(Boolean).join(" · ") || "—", item.verify || "—", affects.join(", ") || "—"]);
    }
    if (values.length) table(proof, ["Величина", "Значение", "Статус", "Основание", "Проверка", "Влияет на"], values);
  }
  function availableMain(op, row) {
    const total = data.components?.main?.values[row.number];
    if (total != null) return number(total);
    if (!op.calculation || op.hold) return "—";
    const { fields, parameters } = op.calculation;
    const values = [];
    let planned = 0;
    for (const [i, group] of fields.setups.entries()) {
      for (const [j, step] of group.transitions.entries()) {
        if (step.parallel) return "—";
        planned++;
        const item = parameters?.["step." + (i + 1) + "." + (j + 1) + ".main"];
        if (!step.issues?.length && ["estimate", "calculated"].includes(item?.status) &&
            Number.isFinite(item.value)) values.push(item.value);
      }
    }
    if (!values.length) return "—";
    const sum = values.reduce((a, b) => a + b, 0);
    return number(sum) + " мин · частично (" + values.length + " из " + planned + " записанных переходов)";
  }
  function blocker(op, row) {
    if (row.piece != null) return statuses[row.status];
    const priority = row.missing.find(issue => /^\d+\/\d+\/\d+ · /.test(issue));
    const first = row.missing.find(issue => !/^(?:operation|step|setup|main|piece|batch|unit|order|action)\b/.test(issue));
    const reason = op.hold || op.direct_issues?.[0] || priority || first || "Уточнить исходные данные";
    return reason.replace(/^\d+\/(\d+)\/(\d+) · /, "Переход $1.$2 · ");
  }
  add(panel, "h2", data.partial ? "Частичная сумма" : "Трудоёмкость детали");
  add(panel, "p", (reviewStatus || "Черновик") + " · " + rows.length + " операций. Прочерк означает, что данных недостаточно.");
  const grid = add(panel, "div");
  grid.className = "engineer-kpis";
  for (const [key, title] of Object.entries(labels)) {
    const box = add(grid, "div");
    add(box, "span", title + (["setup", "batch"].includes(key) ? " · мин/партию" : " · мин/шт."));
    add(box, "strong", data.totals[key] == null ? "—" : totalsFormat.format(data.totals[key]));
    const count = data.coverage[key];
    add(box, "small", count + " из " + rows.length + " · " +
      (!count ? statuses.incomplete : count > standard.modes.sources.coverage[key] ? statuses.estimate : statuses.calculated));
  }
  if (data.partial) {
    add(panel, "p", "Охват показателей различается. Время изготовления всей детали пока неизвестно.");
    const skipped = fold(panel, "Что исключено из сумм");
    for (const [key, ids] of Object.entries(data.excluded)) {
      if (ids.length) add(skipped, "p", labels[key] + " · " + ids.join(", "));
    }
  }
  add(panel, "h3", "Маршрут и время");
  const body = table(panel, ["Операция", "То", "Тв", "Тшт", "Тпз", "Партия, шт.", "Тшт-к", "Статус или причина пропуска"], rows.map((row, i) =>
    [row.number + " · " + row.title, availableMain(draft.operations[i], row),
      number(data.components?.["operation.auxiliary"]?.values[row.number]), number(row.piece),
      number(row.setup), number(row.batch_size), number(row.unit), blocker(draft.operations[i], row)]));
  add(panel, "p", "Время в минутах. То и Тв входят в Тшт. Выберите операцию для проверки расчёта.");
  if (data.partial) add(panel, "p", "Частичное То суммирует доступные переходы для сверки. Оно не включено в итоговые показатели.");
  if (draft.blank) add(panel, "p", "Заготовка · " + draft.blank);
  for (const [i, op] of draft.operations.entries()) {
    const row = rows[i];
    const details = fold(panel, op.number + " · " + op.title + " · " + statuses[row.status]);
    const cell = body.rows[i].cells[0];
    const label = cell.textContent;
    cell.replaceChildren();
    const jump = add(cell, "button", label);
    jump.type = "button";
    jump.onclick = () => {
      details.open = true;
      details.scrollIntoView({block:"start"});
      details.querySelector("summary").focus({preventScroll:true});
    };
    add(details, "p", op.action);
    for (const issue of draft.findings || []) {
      if (issue.kind !== "conflict" || !issue.operation_numbers.includes(op.number)) continue;
      const decision = draft.decisions?.find(item => item.issue === issue.title);
      const warning = add(details, "p", (decision ? "Решение · " + decision.note + " · " : "Противоречие · ") + issue.title);
      warning.className = decision ? "" : "conflict";
      drawing(details, issue.drawing_refs);
    }
    for (const warning of new Set(row.warnings || [])) add(details, "p", warning);
    if (row.machines.length) add(details, "p", "Оборудование · " + row.machines.join(", "));
    if (row.tools.length) add(details, "p", "Инструмент · " + row.tools.join(", "));
    if (op.explanation) add(details, "p", "Комментарий Qwen · " + op.explanation);
    if (row.missing.length) {
      const issues = [...new Set(row.missing.filter(issue => !/^(?:operation|step|setup|main|piece|batch|unit|order|action)\b/.test(issue)))];
      add(details, "p", "Требуется уточнить · " + blocker(op, row));
      const list = fold(details, "Ограничения расчёта");
      for (const issue of issues) add(list, "p", issue);
    }
    showCalculation(details, op, row);
  }
  return panel;
}
