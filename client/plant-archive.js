import { api, senior } from "./api.js";
import { button, element, field, openDialog } from "./process-editor.js";

const captions = {
  material: "Материал", state: "Состояние", process: "Обработка", machine: "Станок",
  production: "Производство", fixture: "Базирование", form: "Заготовка", dimensions: "Размеры",
  diameter: "Диаметр", length: "Длина", mass_kg: "Масса", turning_phase: "Стадия точения", zones: "Число зон",
};
const value = number => number == null ? "—" : number.toLocaleString("ru-RU", { maximumFractionDigits: 4 });

async function request(payload) {
  const response = await api("./api/experience", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Запрос к архиву не выполнен");
  return result;
}

function showExamples(output, matches) {
  if (!matches.length) output.append(element("p", "Подходящих согласованных операций пока нет."));
  for (const item of matches) {
    const changed = Object.entries(item.different).map(([key, pair]) =>
      captions[key] + " · " + (pair[0] ?? "—") + " → " + (pair[1] ?? "—"));
    output.append(element("h3", "Заказ " + item.job + " · " + item.number),
      element("p", "Совпадают · " + item.same.map(key => captions[key]).join(", ")),
      element("p", "Различия · " + (changed.join(", ") || "не выявлены по записанным условиям")),
      element("p", (item.status === "estimate" ? "Оценка " : "Расчёт ") + value(item.piece) +
        " мин/шт. · фактически " + value(item.actual) + " мин/шт. · замеров " + item.samples),
      element("p", item.verify));
    if (item.decision) output.append(element("p", "Опубликованное решение · " +
      item.decision.reason + " · " + item.publication.author + " · " + item.publication.recorded));
  }
}

function review(output, result, draft, change) {
  output.append(element("h3", "Отложенные заказы"));
  if (!result.validation.length) output.append(element("p", "Нет заказов для независимой проверки."));
  for (const row of result.validation) {
    const section = element("details");
    const title = draft.operation_kinds?.[row.process] || row.process;
    section.append(element("summary", title + " · сопоставлено операций " + row.operations + " из " +
      row.total + " · заказов " + row.paired_jobs + " из " + row.jobs),
      element("p", "Замеров " + row.samples + " · без расчёта " + row.missing_time +
        " оп. · без замера " + row.missing_observation + " оп."));
    if (row.operations) {
      section.append(element("p", "Средняя абсолютная ошибка " + value(row.mae_minutes) +
        " мин/шт. · среднее отклонение расчёта от замера " + value(row.bias_minutes) + " мин/шт."));
    } else {
      section.append(element("p", "Нет пар расчёта и замера. Ошибка не определена."));
    }
    for (const item of row.cases) {
      section.append(element("p", "Заказ " + item.job + " · " + item.number +
        " · Тшт " + value(item.piece) + " мин/шт. · среднее по замерам " +
        value(item.actual) + " мин/шт. (" + item.samples + ") · отклонение " +
        value(item.error_minutes) + " мин/шт."));
    }
    output.append(section);
  }
  output.append(element("h3", "Повторяющиеся решения"));
  if (!result.decisions.length) output.append(element("p", "Совпадений в разных заказах пока нет."));
  for (const item of result.decisions) {
    const decision = JSON.parse(item.decision);
    const description = Object.entries(item.conditions).filter(([, val]) => val != null)
      .map(([key, val]) => captions[key] + " · " + val).join(", ");
    const active = item.latest?.active;
    output.append(element("strong", decision.reason + " · заказов " + item.jobs),
      element("p", description));
    if (item.latest) output.append(element("small", [active ? "Опубликовано" : "Отозвано",
      item.latest.author, item.latest.recorded, item.latest.reason].join(" · ")));
    output.append(button(active ? "Отозвать решение" : "Опубликовать решение",
      () => change(active ? "withdraw" : "publish", item.id)));
  }
}

export function plantArchive(draft, approvedWork) {
  const numbers = Object.fromEntries(draft.operations.map(op => [op.number, op.number + " · " + op.title]));
  const info = { mode: "analogues", number: draft.operations[0]?.number, split: "reference" };
  const labels = { analogues: "Поиск аналогов", observe: "Добавить замер" };
  if (senior) labels.review = "Проверка и публикация";
  if (senior && approvedWork) labels.archive = "Записать согласованный маршрут";
  const inputs = element("section");
  const output = element("section");
  const { content, footer } = openDialog("Архив предприятия", "Найти аналоги", async () => {
    const payload = { ...info, action: info.mode };
    if (info.mode === "analogues") payload.draft = draft;
    if (info.mode === "archive") Object.assign(payload, { work_id: approvedWork.id, revision: approvedWork.revision, variant: draft.variant?.id });
    const result = await request(payload);
    output.replaceChildren();
    if (info.mode === "analogues") showExamples(output, result.matches);
    if (info.mode === "archive") output.append(element("p", "Записано операций · " + result.operations));
    if (info.mode === "observe") output.append(element("p", "Сохранён замер · " + value(result.minutes) + " мин/шт."));
    if (info.mode === "review") review(output, result, draft, change);
    return false;
  });
  async function change(action, id) {
    try {
      await request({ action, id, reason: info.reason });
      const result = await request({ action: "review" });
      output.replaceChildren();
      review(output, result, draft, change);
    } catch (error) {
      output.prepend(element("p", error.message, "route-error"));
    }
  }
  function refresh() {
    inputs.replaceChildren();
    output.replaceChildren();
    const mode = info.mode;
    footer.querySelector(".primary").textContent = {
      analogues: "Найти аналоги", archive: "Записать в архив", observe: "Сохранить замер", review: "Показать решения",
    }[mode];
    if (mode !== "review") inputs.append(field("Номер заказа", info, "job"));
    if (mode === "archive" || mode === "analogues") inputs.append(field("Состояние материала", info, "state"));
    if (mode === "archive") inputs.append(field("Назначение заказа", info, "split", {
      choices: { reference: "Поиск аналогов", holdout: "Только проверка точности" },
    }));
    if (mode === "analogues") inputs.append(field("Операция", info, "number", { choices: numbers }));
    if (mode === "observe") {
      const observed = field("Дата и время наблюдения", info, "observed");
      observed.querySelector("input").type = "datetime-local";
      inputs.append(field("Номер операции в заказе", info, "number"), observed,
        field("Фактическое штучное время, мин", info, "minutes", { numeric: true }));
    }
    if (mode === "observe" || mode === "review") {
      inputs.append(field("Основание записи", info, "reason", { long: true }));
    }
  }
  content.append(element("p", "Локальный архив. Расчёты и фактические замеры хранятся отдельно. Новый заказ сохраняется после согласования маршрута."),
    field("Действие", info, "mode", { choices: labels, change: refresh }), inputs, output);
  refresh();
}
