import { sourceEntry } from "./plant-resources.js";

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function button(text, onClick, className = "button small") {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", onClick);
  return element;
}

function list(title, entries) {
  const section = node("section", "", "process-list");
  const items = node("ul");
  for (const entry of entries) items.append(entry);
  section.append(node("h4", title), items);
  return section;
}

function operationEntry(operation, draft, review, controls) {
  const entry = node("li", "", "process-operation");
  const detail = node("details");
  const done = Boolean(review[operation.number]);
  const counts = [operation.machines.length && `Станки ${operation.machines.length}`,
    operation.tools.length && `Инструмент ${operation.tools.length}`].filter(Boolean);
  const summary = node("summary");
  summary.append(
    node("span", operation.number, "process-number"),
    node("strong", operation.title),
    node("span", done ? "Сверено" : operation.hold ? "Согласовать" : counts.join(" · ") || "На сверку", "process-operation-meta"),
  );
  const body = node("div", "", "process-operation-body");
  if (operation.hold) body.append(node("p", operation.hold, "operation-message process-message"));
  body.append(node("p", operation.action, "process-action"));

  if (operation.drawing_refs.length) {
    const strip = node("div", "", "actions process-evidence");
    for (const key of operation.drawing_refs) {
      const item = draft.evidence[key];
      strip.append(item.box ? button(item.label, () => controls.openEvidence(key)) : node("span", item.label));
    }
    body.append(strip);
  }

  const selected = new Set([...operation.machines, ...operation.tools]);
  const equipment = operation.sources.filter((item) => operation.machines.includes(item.id));
  const warehouse = operation.sources.filter((item) => operation.tools.includes(item.id));
  const other = operation.sources.filter((item) => !selected.has(item.id));
  if (equipment.length) body.append(list("Кандидаты из PDF", equipment.map(sourceEntry)));
  if (warehouse.length) body.append(list("Позиции из Excel", warehouse.map(sourceEntry)));
  if (other.length) {
    const results = node("details", "", "process-other-sources");
    results.append(node("summary", `Другие результаты поиска · ${other.length}`));
    const items = node("ul");
    for (const item of other) items.append(sourceEntry(item));
    results.append(items);
    body.append(results);
  }
  if (!selected.size && !["deburring", "inspection", "marking"].includes(operation.kind)) {
    body.append(node("p", "Ресурсы для операции требуют подбора технологом.", "operation-message"));
  }
  if (operation.checks.length) {
    body.append(list("Что сверить", operation.checks.map((text) => node("li", text))));
  }

  const label = node("label", "Операция сверена технологом", "check-label");
  const checkbox = node("input");
  checkbox.type = "checkbox";
  checkbox.checked = done;
  checkbox.disabled = controls.stale;
  checkbox.addEventListener("change", () => {
    controls.check(operation.number, checkbox.checked);
    summary.lastElementChild.textContent = checkbox.checked ? "Сверено"
      : operation.hold ? "Согласовать" : counts.join(" · ") || "На сверку";
  });
  label.prepend(checkbox);
  body.append(label);
  detail.append(summary, body);
  entry.append(detail);
  return entry;
}

export function processPanel(draft, review, controls) {
  const panel = node("section", "", "process-panel");
  const header = node("div", "", "process-header");
  const intro = node("div", "", "process-intro");
  intro.append(node("h3", "Черновик техпроцесса"));
  if (draft) {
    intro.append(node("p", `${draft.operations.length} операций · ${draft.model}`, "operation-message"));
  }
  const run = button(draft ? "Пересобрать по PDF" : "Собрать по PDF", controls.start, "button primary small");
  run.disabled = !controls.available || controls.pending;
  header.append(intro, run);
  panel.append(header);

  if (controls.variants.length) {
    const field = node("label", "Исполнение", "editor-field process-variant-field");
    field.htmlFor = "process-variant";
    const select = node("select");
    select.id = "process-variant";
    const placeholder = node("option", "Выберите исполнение");
    placeholder.value = "";
    select.append(placeholder);
    for (const item of controls.variants) {
      const option = node("option", item.name);
      option.value = item.id;
      select.append(option);
    }
    select.value = controls.variant?.id || "";
    select.disabled = controls.pending;
    select.addEventListener("change", () => controls.choose(select.value));
    field.append(select);
    panel.append(field);
    if (controls.variant) panel.append(node("p", controls.variant.description, "operation-message process-variant-description"));
    if (controls.variant?.view_box) panel.append(button("Показать вид", controls.showView));
  }

  const messages = [
    controls.pending ? "Qwen читает лист, строит маршрут и ищет ресурсы…" : "",
    controls.error,
    controls.stale ? "Карточка изменилась. Пересоберите маршрут с правками инженера." : "",
    !controls.stale && draft?.corrections ? `Учтено правок инженера · ${draft.corrections}` : "",
    !controls.available ? controls.unavailableMessage : "",
    draft?.warning,
  ].filter(Boolean);
  for (const message of messages) {
    const status = node("p", message, "operation-message process-message");
    status.setAttribute("role", "status");
    panel.append(status);
  }
  if (!draft) return panel;

  if (draft.variant?.lengths.length) {
    const dimensions = node("div", "", "actions process-variant-length");
    for (const dimension of draft.variant.lengths) {
      dimensions.append(button(`Номинальная длина · ${dimension.label} мм`, () => controls.openEvidence(dimension.id)));
    }
    panel.append(dimensions);
  }

  if (draft.bound_refs?.length) {
    const anchors = node("details", "", "process-sheet-checks process-bound-annotations");
    anchors.append(node("summary", `Размерные линии и выноски · ${draft.bound_refs.length}`));
    const items = node("ul");
    const leaderNumbers = new Map();
    for (const key of draft.bound_refs) {
      const { label, binding } = draft.evidence[key];
      let category = binding.kind === "diameter" ? "диаметр" : "линейный размер";
      if (binding.kind === "thread_leader") {
        const number = (leaderNumbers.get(label) || 0) + 1;
        leaderNumbers.set(label, number);
        category = `выноска ${number}`;
      }
      const item = node("li");
      const link = button(`${label} · ${category}`, () => controls.openEvidence(key));
      link.dataset.region = key;
      link.setAttribute("aria-pressed", "false");
      item.append(link);
      items.append(item);
    }
    anchors.append(items);
    panel.append(anchors);
  }

  const missing = [];
  if (!draft.sources_loaded.equipment) missing.push("PDF оборудования");
  if (!draft.sources_loaded.inventory) missing.push("складской Excel");
  if (missing.length) panel.append(node("p", `Источники не подключены · ${missing.join(", ")}`, "operation-message"));
  if (draft.checks.length) {
    const checks = node("details", "", "process-sheet-checks");
    checks.append(node("summary", "Перед запуском в работу"));
    const items = node("ul");
    for (const text of draft.checks) items.append(node("li", text));
    checks.append(items);
    panel.append(checks);
  }
  const operations = node("ol", "", "process-operations");
  for (const item of draft.operations) operations.append(operationEntry(item, draft, review, controls));
  panel.append(operations);
  return panel;
}
