import { button, element, field, openDialog } from "./process-editor.js";
import { evidenceLines, parameterLines, standardPanel } from "./route-standard.js";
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
  panel.append(element("strong", title), header, parameters, field("Группа одновременных действий", step, "parallel"), basis);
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
  const { content } = openDialog(op.number + " · Расчёт времени", "Рассчитать и сохранить", () =>
    controls.calculate(op, inputs));
  function render() {
    content.replaceChildren(element("p", "Мелкосерийное производство · загрузка 0,75. Размер партии меняется во всём маршруте. Одинаковый ID наладки в пределах операции учитывается один раз. Пустое поле означает отсутствие данных."));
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
      for (const reason of row.missing) section.append(element("p", reason));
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
    if (result.parameters) {
      const inputs = element("details", "", "parameter-list");
      inputs.append(element("summary", "Параметры и основания"));
      for (const item of parameterLines(op)) {
        const line = element("div");
        line.dataset.status = item.state;
        const value = item.id ? button(item.value, () => showSource(item.id)) : element("strong", item.value);
        line.append(element("span", item.title), value, element("small", item.note));
        inputs.append(line);
      }
      details.append(inputs);
    }
    section.append(details);
    if (result.missing.length && !row) {
      const missing = element("details");
      missing.open = true;
      missing.append(element("summary", "Недостающие данные · " + result.missing.length));
      for (const item of result.missing) missing.append(element("p", item));
      section.append(missing);
    }
  }
  section.append(edit);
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
