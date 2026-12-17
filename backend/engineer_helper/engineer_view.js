// Shared by the workspace and the self-contained HTML report. Keep stored keys intact.
const calculationLabels = {
  piece: "Тшт", setup: "Тпз", batch: "Время партии", unit: "Тшт-к", batch_size: "Размер партии",
  main: "Основное время", auxiliary: "Вспомогательное время", load: "Загрузка",
  cycle: "Цикл оборудования", minutes: "Время приёма", count: "Повторы", before: "Размер до обработки",
  after: "Размер после обработки", approach: "Подвод", overrun: "Перебег", length: "Рабочий ход",
  feed: "Подача", speed: "Скорость резания", passes: "Число проходов", diameter: "Диаметр",
  service_rest_percent: "Обслуживание и отдых", service: "Обслуживание", rest: "Отдых",
  setup_total: "Наладка", prepare: "Подготовка", finish: "Завершение", seconds: "Длительность",
  supplements: "Обслуживание и отдых", teeth: "Число зубьев", occupancy: "Занятость оборудования", loads: "Загрузки",
  rpm: "Частота вращения", allowance: "Припуск", depth: "Глубина резания",
  travel: "Путь инструмента", minute_feed: "Минутная подача", rpm_limit: "Предел оборотов",
  rpm_min: "Минимум оборотов", feed_limit: "Предел подачи", diameter_limit: "Предельный диаметр",
  stroke_mm: "Ход станка", start_speed: "Начальная скорость", end_speed: "Конечная скорость",
  actual_speed: "Фактическая скорость", service_percent: "Обслуживание", rest_percent: "Отдых",
  handling_gross: "Установка и снятие с добавками", transition_time: "Время на проход",
  mount: "Установка детали", remove: "Снятие детали", adjust: "Наладка оборудования",
  measure: "Измерение", position: "Перемещение инструмента", change: "Смена инструмента",
};

export function parameterTitle(key, actions = []) {
  const parts = key.split(".");
  const [type, first, second, pass, index] = parts;
  const name = parts.at(-1);
  const label = Object.hasOwn(calculationLabels, name) ? calculationLabels[name] : "Параметр расчёта";
  if (type === "action") {
    const action = actions?.find(item => item.action === first)?.name ||
      (Object.hasOwn(calculationLabels, first) ? calculationLabels[first] : "Действие");
    return second ? action + " · " + label : action;
  }
  const scope = type === "step" ? "Установ " + first + ", переход " + second
    : type === "setup" && first ? "Установ " + first : "";
  return [scope, pass === "pass" && "Проход " + index, label].filter(Boolean).join(" · ");
}

const terms = {
  needs_review: "требуется проверка", review_required: "требуется проверка",
  length_refs: "выноски длины", key_no_alignment: "патрон с ключом без выверки",
  manual_vise: "ручные тиски", table_unclamped: "на столе без крепления",
  radial_two_bolts: "крепление двумя болтами", spline_centres: "установка в центрах",
  "change_fixture=true": "со сменой приспособления", "change_fixture=false": "без смены приспособления",
  "higher_shoulder=true": "есть более высокий уступ", "higher_shoulder=false": "нет более высокого уступа",
  "edge=start": "со стороны начала", "edge=end": "со стороны конца",
  higher_shoulder: "более высокий уступ", light_interrupt: "слабое прерывистое резание",
  "assume_p3=true": "принято допущение о группе P3", swing_mm: "Диаметр над станиной",
};

export function engineeringText(value) {
  return String(value ?? "")
    .split(/(https?:\/\/\S+)/g)
    .map((part, index) => index % 2 ? part : translateFields(part))
    .join("");
}

function translateFields(text) {
  return text
    .replace(/\b(?:step\.\d+\.\d+(?:\.pass\.\d+)?|setup\.\d+|operation|order|action)\.[a-z_]+(?:\.(?:seconds|count))?\b/g,
      key => /\.(?:pdf|xlsx|doc|djvu)$/.test(key) ? key : parameterTitle(key))
    .replace(/(^| · )(piece|setup|batch|unit|main)(?= · |$)/g, (_, prefix, key) => prefix + calculationLabels[key])
    .replace(/\bbefore и after\b/g, "до и после обработки")
    .replace(/по handbook\b/g, "по справочнику")
    .replace(/см\. conditions\b/g, "см. условия обработки")
    .replace(/в previous\b/g, "на предыдущем переходе")
    .replace(/по designation\b/g, "по обозначению")
    .replace(/в action указано/g, "в описании операции указано")
    .replace(/\blabels содержат/g, "подписи содержат")
    .replace(/\b[a-z][a-z0-9_]*(?:=(?:true|false|start|end))?\b/g, key =>
      Object.hasOwn(terms, key) ? terms[key] : key.includes("_") && Object.hasOwn(calculationLabels, key)
        ? calculationLabels[key] : key);
}

export function missingDetails(lines = []) {
  const inputs = new Map();
  const reasons = new Set();
  const dependent = new Set();
  for (const line of lines) {
    const match = /^(Установ \d+(?:, переход \d+)?) · (.+)$/.exec(line);
    if (match) {
      if (!inputs.has(match[1])) inputs.set(match[1], new Set());
      inputs.get(match[1]).add(engineeringText(match[2]));
    } else if (/^(?:step|setup|operation|order|action|main|piece|batch|unit)(?:\.| · )/.test(line)) {
      dependent.add(engineeringText(line));
    } else if (line) {
      reasons.add(engineeringText(line));
    }
  }
  const groups = [...inputs].map(([scope, fields]) => scope + " · " + [...fields].join(" · "));
  return { primary: [...groups, ...reasons], dependent: [...dependent] };
}

export function pieceGuidance(run, op, time, restriction) {
  if (run.stale || run.draft.status === "stale" || run.draft.decisions_pending) {
    return "Тшт требует пересборки. " + (restriction || "Пересоберите маршрут по PDF.");
  }
  if (time?.piece != null) return "";
  const allMissing = [...new Set([...(time?.missing || []), ...(op.calculation?.missing || [])])];
  const missing = allMissing
    .filter(text => !/Тпз|подготовка, мин|завершение, мин|размер партии|^(operation|step|setup|main|piece|batch|unit|order|action)\b/i.test(text));
  const reason = missing.find(text => /переход \d+/.test(text)) || missing[0] ||
    op.direct_issues?.[0] || op.hold || missingDetails(allMissing).dependent[0] ||
    (op.calculation ? "Нет итоговой оценки" : "Нет расчёта");
  let step = op.calculation ? "Откройте «Все параметры» → «Изменить параметры» и уточните данные."
    : "Откройте «Все параметры» → «Рассчитать режимы и время».";
  if (!op.setups || /разбивки труда|состав переходов/i.test(reason)) {
    step = "В «Править маршрут» уточните переходы операции.";
  }
  return "Тшт не рассчитано. " + reason.replace(/^(\d+)\/(\d+)\/(\d+) · /, "Переход $2.$3 · ") +
    " — " + (restriction || step);
}

// Shared by the report tab, print layout and portable local files.
function sameConflict(a, b) {
  const overlap = key => a[key]?.some(value => b[key]?.includes(value));
  if (!overlap("drawing_refs") && !overlap("surface_ids")) return false;
  if (a.surface_ids?.length && b.surface_ids?.length && !overlap("surface_ids")) return false;
  const normalize = text => text.trim().replace(/\s+/g, " ").replace(/[Ø∅]/g, "⌀")
    .replace(/Н(?=\d)/g, "H").replace(/н(?=\d)/g, "h").replace(/(\d)\.(?=\d)/g, "$1,");
  if (normalize(a.title) === normalize(b.title)) return true;
  // Only fold paraphrases when the drawing itself establishes the disputed counts.
  const [drawing, other] = a.source === "drawing" ? [a, b] : [b, a];
  if (drawing.source !== "drawing" || other.source !== "qwen" || !overlap("drawing_refs")) return false;
  const match = normalize(drawing.title).match(/^Уточнить (количество (?:сфер|отверстий) ⌀\S+)\. На виде — (\d+), в требованиях — (\d+)\./);
  if (!match) return false;
  const title = normalize(other.title);
  const prefix = title.match(/^(?:Уточнить )?([Кк]оличество (?:сфер|отверстий) ⌀[\d,]+[a-zа-яA-ZА-Я]*\d*)[ :;.]/);
  if (!prefix || prefix[1].replace(/^К/, "к") !== match[1]) return false;
  const counts = title.slice(prefix[0].length).match(/\d+/g) || [];
  return counts.includes(match[2]) && counts.includes(match[3]);
}

export function groupFindings(findings) {
  const groups = [];
  for (const item of findings) {
    const group = item.kind === "conflict" && groups.find(rows =>
      rows[0].kind === "conflict" && rows.every(row => sameConflict(row, item)));
    if (group) group.push(item);
    else groups.push([item]);
  }
  return groups.map(rows => {
    if (rows.length === 1) return rows[0];
    const union = key => [...new Set(rows.flatMap(row => row[key] || []))];
    return {
      ...rows[0], members: rows,
      drawing_refs: union("drawing_refs"), surface_ids: union("surface_ids"),
      operation_numbers: union("operation_numbers"), impact: union("impact").join(" "),
    };
  });
}

export function issueTitles(issue) {
  return (issue.members || [issue]).map(item => item.title);
}

export function issueDecision(draft, issue) {
  return draft.decisions?.find(item => issueTitles(issue).includes(item.issue));
}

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
  return { ...draft, evidence, findings: draft.findings && groupFindings(draft.findings) };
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

export function openConflicts(draft, number) {
  return (draft.findings || []).filter(issue => issue.kind === "conflict" &&
    issue.operation_numbers.includes(number) && !issueDecision(draft, issue));
}

export function disputedPiece(draft) {
  const { rows, modes } = draft.standard;
  const excluded = new Set(modes.assistant.excluded?.piece || []);
  const values = new Map();
  for (const row of rows) {
    if (!Number.isFinite(row.piece) || excluded.has(row.number)) continue;
    if (openConflicts(draft, row.number).length) values.set(row.number, row.piece);
  }
  const minutes = [...values.values()].reduce((sum, value) => sum + value, 0);
  const total = modes.assistant.totals.piece;
  return { numbers: [...values.keys()], minutes, share: total > 0 ? minutes / total : null };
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
  const names = calculationLabels;
  function clean(value) {
    return engineeringText(value)
      .replace(/\b(?:pdf|text|sheet)\d+\b/gi, id => evidence[id]?.label || "выноска")
      .replace(/\b\d{3}\/[A-Z]\d+\b/g, "ресурс участка")
      .replace(/\bS\d{2,}\b/g, id => surfaces.get(id) || "поверхность");
  }
  function add(parent, tag, content, verbatim = false) {
    const node = document.createElement(tag);
    if (content != null) node.textContent = verbatim ? content : clean(content);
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
        const button = add(group, "button", ref.label, true);
        button.type = "button";
        button.onclick = () => openDrawing(id);
      } else add(group, "span", ref.label, true);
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
    const reason = op.hold || op.direct_issues?.[0] || priority || first || row.missing[0] || "Уточнить исходные данные";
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
  const disputed = disputedPiece(draft);
  if (data.coverage.piece && disputed.numbers.length) {
    const share = disputed.share == null ? "" : " (" +
      disputed.share.toLocaleString("ru-RU", { style: "percent", maximumFractionDigits: 1 }) + ")";
    const summary = add(panel, "div");
    summary.className = "conflict disputed-piece";
    add(summary, "strong", "Из рассчитанного Тшт требуют согласования " +
      totalsFormat.format(disputed.minutes) + " мин/шт." + share);
    add(summary, "div", "Открытые противоречия · " + disputed.numbers.length + " из " +
      data.coverage.piece + " рассчитанных операций · " + disputed.numbers.join(", "));
    add(summary, "small", "Это время уже входит в сумму Тшт.");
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
      const decision = issueDecision(draft, issue);
      const warning = add(details, "p", (decision ? "Решение · " + decision.note + " · " : "Противоречие · ") + clean(issue.title), true);
      warning.className = decision ? "" : "conflict";
      if (issue.members) add(details, "p", issue.impact);
      for (const comment of draft.issue_comments || []) {
        if (issueTitles(issue).includes(comment.issue)) add(details, "p", comment.author + " · " + comment.note, true);
      }
      drawing(details, issue.drawing_refs);
    }
    for (const warning of new Set(row.warnings || [])) add(details, "p", warning);
    if (row.machines.length) add(details, "p", "Оборудование · " + row.machines.join(", "));
    if (row.tools.length) add(details, "p", "Инструмент · " + row.tools.join(", "));
    if (op.explanation) add(details, "p", "Комментарий Qwen · " + op.explanation);
    if (row.missing.length) {
      const { primary, dependent } = missingDetails(row.missing);
      add(details, "p", "Требуется уточнить · " + blocker(op, row));
      const list = fold(details, "Ограничения расчёта");
      for (const issue of primary.length ? primary : dependent) add(list, "p", issue);
    }
    showCalculation(details, op, row);
  }
  return panel;
}
