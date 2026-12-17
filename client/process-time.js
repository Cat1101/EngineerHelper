import { button, element, field, openDialog } from "./process-editor.js";
import { evidenceLines, parameterLines, searchLines, standardPanel } from "./route-standard.js";
import { missingDetails } from "./engineer-view.js";
import { showSource } from "./knowledge.js";

const methods = {
  turning: "Наружное точение",
  boring: "Расточка",
  drilling: "Сверление",
  milling: "Фрезерование плоскости",
  grinding: "Продольное шлифование",
  threading: "Однозаходная резьба",
  splines: "Шлицефрезерование",
  blank: "Получение заготовки",
  heat_treatment: "Групповая термообработка",
  fitting: "Доводка",
  deburring: "Зачистка",
  marking: "Маркировка",
  inspection: "Контроль",
  timed: "Прямой хронометраж",
};
const format = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
const direct = new Set(["blank", "heat_treatment", "fitting", "deburring", "marking", "inspection", "timed"]);
const longitudinal = new Set(["grinding", "splines"]);

export function metricText(metric) {
  const value = metric.value == null ? "нет данных" : format.format(metric.value) + " " + metric.unit;
  return metric.name + " · " + value + " · " + metric.formula;
}

export function timeInputs(data) {
  const value = input => input === "" || input == null ? "—" : String(input).replace(".", ",");
  const lines = [
    "Тв / Тобс / Тотд · " + [data.auxiliary, data.service, data.rest].map(value).join(" / ") + " мин/шт.",
  ];
  if (data.service_rest_percent) lines.push("Обслуживание и отдых · " + value(data.service_rest_percent) + "% от оперативного времени");
  if (data.zero_reason) lines.push(data.zero_reason);
  if (data.supplement) {
    const labels = { auxiliary: "Тв", service: "обслуживание", rest: "отдых",
      prepare: "подготовка", finish: "завершение" };
    const fields = data.supplement.fields.map(field => {
      const [key, setup] = field.split("_");
      return (labels[key] || key) + (setup ? " на установе " + setup : "");
    });
    lines.push("Допущения по времени · " + fields.join(", ") + " · " + data.supplement.reason);
  }
  data.setups.forEach((setup, i) => {
    if (setup.setup_id) lines.push("Наладка · " + setup.setup_id);
    if (setup.zero_reason) lines.push(setup.zero_reason);
    const timing = setup.setup_total ? "комплекс Тпз " + value(setup.setup_total) + " мин/партию" :
      "подготовка " + value(setup.prepare) + " мин, завершение " + value(setup.finish) + " мин";
    lines.push("Установ " + (i + 1) + " · " + timing);
    setup.transitions.forEach((step, j) => {
      const inputs = ["Переход " + (j + 1), step.surface_id, methods[step.method], "k = " + value(step.count)];
      if (step.parallel) inputs.push("Группа перекрытия " + step.parallel);
      if (direct.has(step.method)) {
        inputs.push("t = " + value(step.minutes) + " мин");
        if (step.load || step.method === "heat_treatment") inputs.push("Загрузка " + value(step.load) + " шт.", "Цикл " + value(step.cycle) + " мин");
      }
      else {
        inputs.push(value(step.before) + " → " + value(step.after) + " мм",
          "D = " + value(step.diameter) + " мм", "V = " + value(step.speed) + " м/мин",
          "L = " + value(step.length) + " мм", "i = " + value(step.passes));
        if (step.method === "milling") inputs.push("fz = " + value(step.feed) + " мм/зуб", "z = " + value(step.teeth));
        else inputs.push("f = " + value(step.feed) + (longitudinal.has(step.method) ? " мм/мин" : " мм/об"));
        if ("approach" in step) inputs.push("Подвод " + value(step.approach) + " мм", "Перебег " + value(step.overrun) + " мм");
        if (step.rpm_limit) inputs.push("Предел " + value(step.rpm_limit) + " об/мин");
        if (step.feed_limit) inputs.push("Предел " + value(step.feed_limit) + " мм/мин");
      }
      lines.push(inputs.filter(Boolean).join(" · "));
    });
  });
  return lines;
}

function table(metrics) {
  const grid = element("dl", "", "time-metrics");
  for (const metric of metrics) {
    const term = element("dt", metric.name);
    term.append(element("small", metric.formula));
    const value = metric.value == null ? "Нет данных" : format.format(metric.value) + " " + metric.unit;
    grid.append(term, element("dd", value));
  }
  return grid;
}

function freshFields(op) {
  const method = methods[op.kind] ? op.kind : "timed";
  return {
    scenario: false,
    setups: op.setups.map((setup, i) => ({
      transitions: setup.transitions.map((_, j) => ({
        method, surface_id: op.work?.[i]?.[j]?.surface_id || (op.surface_ids?.length === 1 ? op.surface_ids[0] : ""),
        drawing_ref: op.work?.[i]?.[j]?.drawing_ref,
        count: op.work?.[i]?.[j]?.count,
      })),
    })),
  };
}

function numbers(row, labels) {
  const group = element("div", "", "route-grid");
  for (const [key, title] of Object.entries(labels)) {
    group.append(field(title, row, key, { numeric: true, limit: 24 }));
  }
  return group;
}

function reference(label, row, key) {
  return field(label, row, key, { long: true, limit: 600 });
}

function transitionForm(step, title, surfaces) {
  const panel = element("section", "", "transition-time");
  const parameters = element("div", "", "route-grid");
  function refresh() {
    const milling = step.method === "milling";
    if (direct.has(step.method)) {
      const heat = step.method === "heat_treatment";
      parameters.replaceChildren(numbers(step, {
        minutes: heat ? "Труд на загрузку, мин" : "Время приёма, мин", count: "Повторения k",
        ...(heat ? { load: "Загрузка, шт.", cycle: "Цикл оборудования, мин" } : {}),
      }));
    } else {
      parameters.replaceChildren(numbers(step, {
        before: milling ? "Высота до, мм" : "Диаметр до, мм",
        after: milling ? "Высота после, мм" : "Диаметр после, мм",
        diameter: "Диаметр резания D, мм",
        speed: "Скорость V, м/мин",
        feed: milling ? "Подача fz, мм/зуб" : longitudinal.has(step.method) ? "Подача, мм/мин" : "Подача f, мм/об",
        ...(milling ? { teeth: "Зубья z, шт." } : {}),
        length: "approach" in step ? "Зона резания, мм" : "Ход L с врезанием, мм",
        approach: "Подвод, мм", overrun: "Перебег, мм",
        passes: "Равные проходы i",
        count: "Повторения k",
        rpm_limit: "Предел станка, об/мин (если известен)",
        feed_limit: "Предел подачи, мм/мин",
      }));
      if (["threading", "grinding"].includes(step.method)) {
        const direction = { value: step.internal ? "inside" : "outside" };
        parameters.append(field("Направление", direction, "value", {
          choices: { inside: "Внутреннее", outside: "Наружное" },
          change: value => { step.internal = value === "inside"; },
        }));
      }
    }
  }
  const header = element("div", "", "route-grid");
  const basis = reference("Основание размера, режима и рабочего хода", step, "mode_reference");
  header.append(field("Метод", step, "method", { choices: methods, change: () => {
    const { method, surface_id, drawing_ref, count, parallel } = step;
    for (const key of Object.keys(step)) delete step[key];
    Object.assign(step, { method, surface_id, drawing_ref, count, parallel });
    basis.querySelector("textarea").value = "";
    refresh();
  } }));
  if (Object.keys(surfaces).length > 1) header.append(field("Поверхность", step, "surface_id", { choices: surfaces }));
  refresh();
  panel.append(element("strong", title), header, parameters, field("Группа одновременных действий", step, "parallel"), basis,
    reference("Основание нулевого размера или хода", step, "zero_reason"));
  return panel;
}

export function calculationLabel(result) {
  if (result.fields.scenario) {
    const state = result.missing.length ? "Неполный сценарий Qwen" : "Сценарий Qwen";
    return state + " · допущения требуют проверки";
  }
  return result.missing.length ? "Неполный расчёт" : "Расчёт по данным технолога";
}

function editTime(op, draft, controls) {
  let inputs = structuredClone(op.calculation?.fields || freshFields(op));
  const surfaces = { "": "Без привязки" };
  for (const item of draft.surfaces || []) {
    if (!op.surface_ids.includes(item.id)) continue;
    const labels = item.dimension_refs.map(key => draft.evidence[key]?.label).filter(Boolean);
    surfaces[item.id] = item.id + " · " + item.name + " · " + labels.join(", ");
  }
  const info = {};
  const { content } = openDialog(op.number + " · Расчёт времени", "Рассчитать и сохранить", () =>
    controls.calculate(op, inputs, info), () => [inputs, info]);
  function render() {
    content.replaceChildren(element("p", "Мелкосерийное производство · загрузка 0,75. Размер партии меняется во всём маршруте. Одинаковый ID наладки в пределах операции учитывается один раз. Пустое поле означает отсутствие данных."));
    content.append(
      reference("Причина изменения", info, "reason"));
    if (inputs.scenario) {
      content.append(element("p", "Условия обработки предложены Qwen. При редактировании сценарий остаётся оценкой.", "scenario-note"),
        button("Очистить допущения и ввести свои данные", () => {
          inputs = freshFields(op);
          render();
        }));
    }
    content.append(numbers(inputs, {
      batch_size: "Партия N, шт.", auxiliary: "Вспомогательное Тв, мин/шт.",
      service: "Обслуживание Тобс, мин/шт.", rest: "Отдых Тотд, мин/шт.",
      service_rest_percent: "Общий процент вместо Тобс и Тотд",
    }), reference("Основание нулевого времени", inputs, "zero_reason"),
    reference("Источник размера партии", inputs, "batch_reference"),
    reference("Источник составляющих Тшт", inputs, "piece_reference"));
    op.setups.forEach((setup, index) => {
      const row = inputs.setups[index];
      const section = element("fieldset", "", "setup-editor");
      section.append(element("legend", (index + 1) + " · " + setup.name),
        field("ID общей наладки", row, "setup_id"), reference("Основание нулевого времени", row, "zero_reason"),
        numbers(row, { setup_total: "Комплекс Тпз вместо двух составляющих, мин/партию",
          prepare: "Подготовка, мин/партию", finish: "Завершение, мин/партию" }),
        reference("Источник Тпз", row, "setup_reference"));
      setup.transitions.forEach((text, position) => {
        section.append(transitionForm(row.transitions[position], (position + 1) + ". " + text, surfaces));
      });
      content.append(section);
    });
  }
  render();
}

function decide(op, controls) {
  const info = { action: "accept" };
  const options = { accept: "Принять сценарий с допущениями", reject: "Отклонить и исключить из сумм" };
  if (controls.knowledge) options.source = "Выбрать ячейку справочника";
  const { content } = openDialog(op.number + " · Решение технолога", "Сохранить решение",
    () => controls.calculate(op, undefined, info), () => info);
  const lookup = element("section");
  function refresh() {
    lookup.replaceChildren();
    delete info.id;
    if (info.action !== "source") return;
    info.parameter = "auxiliary";
    const results = element("section");
    const choices = { auxiliary: "Тв без добавок", service_rest_percent: "Обслуживание и отдых, %", setup_total: "Комплекс Тпз" };
    const target = field("Показатель", info, "parameter", { choices, change: () => {
      delete info.id;
      results.replaceChildren();
    } });
    const find = button("Найти применимые строки", async () => {
      delete info.id;
      find.disabled = true;
      target.querySelector("select").disabled = true;
      results.textContent = "Проверка условий…";
      try {
        const found = await controls.calculate(op, undefined, { action: "candidates", parameter: info.parameter });
        results.replaceChildren(element("p", found.matches.length ? "Выберите строку" : "Нет подходящих строк"));
        for (const [group, items] of Object.entries(found)) {
          for (const item of items) {
            const label = element("label");
            if (group === "matches") {
              const radio = element("input");
              radio.type = "radio";
              radio.name = "source-id";
              radio.onchange = () => { info.id = item.id; };
              label.append(radio);
            }
            label.append(document.createTextNode([item.document_id, item.edition, item.raw, item.unit,
              ...(item.rejected || []), ...(item.missing || [])].join(" · ")));
            results.append(label, button("Открыть источник", () => showSource(item.id)));
          }
        }
      } catch (error) {
        results.textContent = error.message;
      } finally {
        find.disabled = false;
        target.querySelector("select").disabled = false;
      }
    });
    lookup.append(target, find, results);
  }
  content.append(element("p", "Принятые допущения сохранят статус оценки. Отклонение снимет расчёт операции. Предыдущие входы останутся в истории."),
    field("Действие", info, "action", { choices: options, change: refresh }), lookup,
    reference("Основание", info, "reason"));
  if (controls.knowledge) {
    const changes = element("section");
    content.append(button("Сверить редакции маршрута", async () => {
      try {
        const data = await controls.calculate(op, undefined, { action: "changes" });
        changes.replaceChildren(element("p", data.changes.length ?
          "Изменились основания. Выберите новую строку в нужной операции." : "Обновлений для выбранных ячеек нет."));
        for (const change of data.changes) {
          const label = change.number + " · " + change.parameter + " · " + change.old.edition +
            " → " + (change.edition || "снято с публикации");
          changes.append(element("p", label), button("Было · " + change.old.raw, () => showSource(change.old.id)));
          for (const hit of change.matches) {
            changes.append(button("Стало · " + hit.raw, () => showSource(hit.id)));
          }
          if (!change.matches.length) changes.append(element("p", "Нет применимой замены"));
        }
      } catch (error) {
        changes.textContent = error.message;
      }
    }), changes);
  }
}

function parameterPanel(op, draft, controls) {
  const inputs = element("details", "", "parameter-list");
  inputs.append(element("summary", "Параметры и основания"));
  const items = parameterLines(op);
  const byKey = new Map(items.map(item => [item.key, item]));
  const nodes = new Map();
  for (const item of items) {
    const line = element("div");
    line.dataset.status = item.state;
    line.dataset.parameter = item.key;
    const refs = item.refs.filter(key => draft.evidence?.[key]?.box);
    const note = element("small", item.id ? item.note : item.summary);
    const extra = element("section", "", "parameter-basis");
    extra.hidden = true;
    const show = () => {
      if (item.id) return showSource(item.id);
      extra.hidden = !extra.hidden;
      value.setAttribute("aria-expanded", String(!extra.hidden));
      if (!extra.hidden && refs.length) controls.openEvidence(refs[0]);
    };
    const value = button(item.value, show);
    nodes.set(item.key, { line, value });
    value.setAttribute("aria-label", item.title + " · " + item.value);
    if (!item.id) value.setAttribute("aria-expanded", "false");
    if (item.verify) extra.append(element("p", "Проверка · " + item.verify));
    if (item.alternative) extra.append(element("p", "Альтернатива · " + item.alternative));
    for (const key of refs) {
      const link = button("Чертёж · " + draft.evidence[key].label, () => controls.openEvidence(key));
      link.dataset.region = key;
      link.setAttribute("aria-pressed", "false");
      extra.append(link);
    }
    for (const url of item.links) {
      const link = element("a", new URL(url).hostname);
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      extra.append(link);
    }
    for (const [heading, keys] of [["Исходные значения", item.dependencies], ["Влияет на", item.affects]]) {
      if (keys.length) extra.append(element("strong", heading));
      for (const key of keys) {
        const input = byKey.get(key);
        if (!input) continue;
        extra.append(button(input.title + " · " + input.value, () => {
          const target = nodes.get(key);
          target.line.scrollIntoView({ block: "center" });
          target.value.focus({ preventScroll: true });
        }));
      }
    }
    if (!extra.childElementCount && !item.id) extra.append(element("p", "Нет дополнительных оснований"));
    line.append(element("span", item.title), value, note, extra);
    inputs.append(line);
  }
  return inputs;
}

function missingPanel(lines) {
  const { primary, dependent } = missingDetails(lines);
  const panel = element("div", "", "missing-inputs");
  if (!primary.length && !dependent.length) {
    panel.append(element("p", "Проверьте параметры переходов и источники времени."));
  }
  for (const reason of primary.slice(0, 3)) panel.append(element("p", reason));
  function more(title, items) {
    if (!items.length) return;
    const details = element("details");
    details.append(element("summary", title + " · " + items.length));
    for (const item of items) details.append(element("p", item));
    panel.append(details);
  }
  more("Другие ограничения", primary.slice(3));
  more("Связанные показатели расчёта", dependent);
  return panel;
}

export function calculationPanel(op, draft, controls) {
  const section = element("section", "", "time-section");
  const result = op.calculation;
  const edit = button(result ? "Изменить параметры" : "Рассчитать режимы и время", () => editTime(op, draft, controls));
  edit.disabled = controls.pending || controls.stale || draft.decisions_pending;
  if (result) {
    const data = result.fields;
    const title = element("strong", calculationLabel(result), data.scenario ? "scenario-note" : "");
    const row = draft.standard?.rows.find(item => item.number === op.number);
    if (row?.status === "incomplete") {
      section.append(element("strong", "Время операции не подтверждено", "scenario-note"));
      section.append(missingPanel(row.missing));
    } else {
      section.append(title, table(result.summary));
    }
    const details = element("details", "", "time-proof");
    details.append(element("summary", "Переходы, формулы и источники"), element("p", result.method),
      element("p", "Мелкосерийное производство · загрузка 0,75 · партия " + (data.batch_size || "—") + " шт."),
      element("p", "Партия · " + (data.batch_reference || "Источник не указан")),
      element("p", "Составляющие Тшт · " + (data.piece_reference || "Источник не указан")));
    for (const text of timeInputs(data)) details.append(element("p", text, "audit-muted"));
    result.setups.forEach((setup, i) => {
      details.append(element("strong", op.setups[i].name), element("p", "Наладка · " + (setup.reference || "Источник не указан")));
      setup.transitions.forEach((step, j) => {
        const input = data.setups[i].transitions[j];
        details.append(element("strong", [input.surface_id, methods[input.method], op.setups[i].transitions[j]].filter(Boolean).join(" · ")),
          table(step.metrics), element("p", step.reference || "Источник не указан"));
      });
    });
    for (const line of evidenceLines(op)) details.append(element("p", line, "audit-muted"));
    if (result.parameters) details.append(parameterPanel(op, draft, controls));
    const logs = searchLines(op);
    if (logs.length) {
      const log = element("details", "", "search-log");
      log.append(element("summary", "Технический журнал поиска по справочникам"));
      for (const line of logs) log.append(element("p", line, "audit-muted"));
      details.append(log);
    }
    section.append(details);
    if (result.missing.length && !row) {
      const missing = element("details");
      missing.open = true;
      missing.append(element("summary", "Недостающие данные · " + result.missing.length));
      missing.append(missingPanel(result.missing));
      section.append(missing);
    }
  }
  if (controls.readOnly) {
    section.append(element("p", controls.blocked, "action-reason"));
    return section;
  }
  section.append(edit);
  if (edit.disabled) section.append(element("p", controls.blocked, "action-reason"));
  if (result?.fields.scenario && draft.parameter_version) {
    const decision = button("Решение технолога", () => decide(op, controls));
    decision.disabled = edit.disabled;
    const actions = element("div", "", "actions");
    actions.append(decision);
    section.append(actions);
  }
  return section;
}

export function timeOverview(draft) {
  if (draft.status === "stale" || draft.decisions_pending) {
    return element("p", "Прежние итоги сняты. Пересоберите маршрут для нового расчёта.", "scenario-note");
  }
  if (draft.standard) return standardPanel(draft);
  const panel = element("details", "", "audit-section");
  const selected = draft.operations.filter(op => op.calculation);
  panel.append(element("summary", "Расчёты · " + selected.length + " из " + draft.operations.length));
  const body = element("div", "", "audit-body");
  body.append(element("p", "Выберите операцию, чтобы задать параметры каждого перехода. Оценки Qwen не являются заводскими нормами."));
  for (const op of draft.operations) {
    const item = button(op.number + " · " + op.title, () => {
      const target = document.getElementById("operation-" + op.number);
      target.open = true;
      const link = target.querySelector(".time-section > button");
      link.focus();
      link.scrollIntoView({ block: "center" });
    });
    body.append(item);
    if (op.calculation) {
      const result = op.calculation;
      body.append(element("small", calculationLabel(result)), table(result.summary.slice(1, 4)));
      if (result.missing.length) body.append(element("small", result.missing.join(" · "), "route-error"));
    }
  }
  panel.append(body);
  return panel;
}
