import { sourceEntry } from "./plant-resources.js";
import { distinctRefs, issueTitles, issueDecision } from "./engineer-view.js";
import { routeToolbar } from "./process-editor.js";
import { plantArchive } from "./plant-archive.js";
import { calculationPanel, timeOverview } from "./process-time.js";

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

const surfaceFields = {
  dimension_refs: "Размеры и выноски",
  tolerance_refs: "Допуски",
  roughness_refs: "Шероховатость",
  requirement_refs: "Технические требования",
};

function evidenceLinks(refs, draft, controls) {
  const strip = node("div", "", "actions process-evidence");
  for (const key of distinctRefs(refs, draft.evidence)) {
    const item = draft.evidence[key];
    if (!item) continue;
    const label = item.label.replaceAll("\uf03e", ">");
    if (!item.box) {
      strip.append(node("span", label));
      continue;
    }
    const link = button(label, () => controls.openEvidence(key));
    link.dataset.region = key;
    link.setAttribute("aria-pressed", "false");
    strip.append(link);
  }
  if (!strip.childElementCount) strip.append(node("span", "Нет привязки", "audit-muted"));
  return strip;
}

function routeLinks(surfaceIds, numbers, draft) {
  const links = node("div", "", "actions route-links");
  function link(label, id) {
    links.append(button(label, () => {
      const target = document.getElementById(id);
      if (!target) return;
      if (id.startsWith("operation-")) {
        const row = [...document.querySelectorAll(".operation-scroll [data-operation]")]
          .find(item => item.dataset.operation === id.slice("operation-".length));
        if (row) {
          row.click();
          return;
        }
      }
      target.querySelector(".process-evidence [data-region]")?.click();
      for (let parent = target; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
      target.querySelector("summary").focus({ preventScroll: true });
      target.scrollIntoView({ block: "nearest" });
    }));
  }
  for (const id of surfaceIds) {
    const surface = draft.surfaces?.find(item => item.id === id);
    if (surface) link(surface.name, "surface-" + id);
  }
  for (const number of numbers) {
    const op = draft.operations.find(item => item.number === number);
    if (op) link(number + " · " + op.title, "operation-" + number);
  }
  return links;
}

function surfaceTree(draft, review, controls) {
  const tree = node("details", "", "audit-section surface-map");
  tree.append(node("summary", "Карта поверхностей · " + draft.surfaces.length));
  if (!draft.surfaces.length) tree.append(node("p", "Поверхности не выделены. Проверьте размеры и выноски на чертеже.", "empty"));
  for (const surface of draft.surfaces) {
    const entry = node("details", "", "audit-entry");
    entry.id = "surface-" + surface.id;
    const heading = node("summary");
    const status = node("span", "", "process-operation-meta");
    const refresh = () => {
      status.textContent = review[surface.id] ? "Сверено" : "На сверку";
    };
    refresh();
    heading.append(node("strong", surface.name), status);
    const body = node("div", "", "audit-body");
    if (surface.source === "callout") body.append(node("small", "Добавлено по выноске · проверьте назначение"));
    for (const [field, title] of Object.entries(surfaceFields)) {
      body.append(node("h4", title), evidenceLinks(surface[field], draft, controls));
    }
    body.append(node("h4", "Операции"), surface.operation_numbers.length
      ? routeLinks([], surface.operation_numbers, draft) : node("p", "Нет связанных операций"));
    const label = node("label", "Поверхность сверена", "check-label");
    const check = node("input");
    check.type = "checkbox";
    check.checked = Boolean(review[surface.id]);
    check.disabled = controls.readOnly || controls.stale || controls.pending || draft.decisions_pending;
    check.addEventListener("change", () => {
      controls.check(surface.id, check.checked);
      status.textContent = check.checked ? "Сверено" : "На сверку";
    });
    label.prepend(check);
    body.append(label);
    if (check.disabled) body.append(node("p", controls.blocked, "action-reason"));
    entry.append(heading, body);
    tree.append(entry);
  }
  return tree;
}

function commentField(issue, draft, controls) {
  const form = node("form", "", "decision-field");
  const list = node("div");
  const show = item => list.append(node("p", item.author + " · " + item.note, "work-note"));
  for (const item of draft.issue_comments || []) {
    if (issueTitles(issue).includes(item.issue)) show(item);
  }
  form.append(list);
  if (controls.readOnly || controls.stale || controls.pending) return form;
  const label = node("label", "Комментарий к замечанию", "editor-field");
  const input = node("textarea");
  input.rows = 2;
  input.maxLength = 600;
  input.placeholder = "Без пересборки и отправки в Qwen";
  const add = node("button", "Добавить комментарий", "button small");
  add.disabled = true;
  input.addEventListener("input", () => { add.disabled = !input.value.trim(); });
  form.addEventListener("submit", event => {
    event.preventDefault();
    const note = input.value.trim();
    const author = controls.comment(issue.title, note);
    if (!author) return;
    show({ author, note });
    input.value = "";
    add.disabled = true;
  });
  label.append(input);
  form.append(label, add);
  return form;
}

function decisionField(issue, draft, controls) {
  const form = node("form", "", "decision-field");
  const label = node("label", "Решение технолога", "editor-field");
  const input = node("textarea");
  input.rows = 2;
  input.maxLength = 600;
  input.placeholder = "Уточнение для пересборки маршрута";
  input.disabled = controls.readOnly || controls.stale || controls.pending;
  const original = draft.decisions?.find(item => item.issue === issue)?.note || "";
  input.defaultValue = original;
  const save = node("button", "Учесть при пересборке", "button small");
  save.disabled = true;
  input.addEventListener("input", () => {
    save.disabled = input.value.trim() === original;
    save.textContent = input.value.trim() ? "Учесть при пересборке" : "Снять решение";
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!save.disabled) controls.decide(issue, input.value.trim());
  });
  label.append(input);
  form.append(label);
  if (!controls.readOnly) form.append(save, node("p",
    "Решение снимает расчёты и сверки. Qwen получит его при отдельной пересборке по PDF.", "operation-message"));
  return form;
}

function auditPanel(draft, controls) {
  const panel = node("details", "", "audit-section audit-findings");
  const names = { conflict: "Противоречие", coverage: "Полнота маршрута", requirement: "Требование" };
  const issues = [...draft.findings].sort((a, b) => Number(b.kind === "conflict") - Number(a.kind === "conflict"));
  const conflicts = issues.filter(item => item.kind === "conflict" && !issueDecision(draft, item));
  const message = conflicts.length ? " · Противоречия " + conflicts.length : "";
  panel.append(node("summary", "Замечания · " + issues.length + message));
  if (!issues.length) panel.append(node("p", "В маршруте нет записанных замечаний. Сверьте операции с чертежом.", "empty"));
  panel.open = conflicts.length > 0;
  for (const issue of issues) {
    const entry = node("details", "", "audit-entry");
    entry.dataset.kind = issue.kind;
    entry.issue = issue;
    entry.open = conflicts[0] === issue;
    const heading = node("summary", issue.title);
    const decision = issueDecision(draft, issue);
    if (decision) heading.append(node("span", "Есть решение", "process-operation-meta"));
    const body = node("div", "", "audit-body");
    body.append(node("strong", names[issue.kind] || "Требуется проверка"));
    if (issue.members) {
      for (const item of issue.members) {
        const source = { drawing: "Чертёж", route: "Маршрут", qwen: "Проверка Qwen" }[item.source] || "Основание";
        body.append(node("p", source + " · " + (item.title === issue.title ? "" : item.title + ". ") + item.impact));
      }
    } else body.append(node("p", issue.impact));
    body.append(
      evidenceLinks(issue.drawing_refs, draft, controls),
      routeLinks(issue.surface_ids, issue.operation_numbers, draft),
      commentField(issue, draft, controls),
      decisionField(decision?.issue || issue.title, draft, controls));
    entry.append(heading, body);
    heading.addEventListener("click", () => {
      if (!entry.open) controls.openEvidence(issue.drawing_refs.find(key => draft.evidence[key]?.box));
    });
    panel.append(entry);
  }
  if (!issues.length) panel.append(node("p", "Замечания не получены. Сверьте результат с чертежом."));
  return panel;
}

function feasibilityPanel(draft) {
  const panel = node("details", "", "audit-section");
  panel.append(node("summary", "Оборудование и оснастка · " + draft.operations.length));
  for (const operation of draft.operations) {
    const assessment = operation.feasibility;
    if (!assessment) continue;
    const entry = node("details", "", "audit-entry");
    const heading = node("summary");
    heading.append(node("span", operation.number, "process-number"), node("strong", operation.title),
      node("span", assessment.status === "candidate" ? "Кандидаты" : "На подбор", "process-operation-meta"));
    const body = node("div", "", "audit-body");
    for (const [title, value] of [["Участок", assessment.shop], ["Оснастка", assessment.tooling], ["Ограничения", assessment.limits]]) {
      body.append(node("h4", title), node("p", value || "Нет данных. Сверьте с документацией участка."));
    }
    for (const action of assessment.actions) body.append(node("p", action, "operation-message"));
    const resources = operation.sources.filter(item => [...operation.machines, ...operation.tools, ...assessment.alternatives].includes(item.id));
    if (resources.length) {
      const links = node("div", "", "actions");
      for (const item of resources) {
        const name = assessment.alternatives.includes(item.id) ? "Альтернатива" : "Источник";
        const label = item.name || [item.document, item.page && "стр. " + item.page].filter(Boolean).join(" · ");
        links.append(button([name, label].filter(Boolean).join(" · "), () => {
          const source = document.getElementById("plant-source-" + item.id);
          if (!source) return;
          for (let parent = source.parentElement; parent; parent = parent.parentElement) {
            if (parent.tagName === "DETAILS") parent.open = true;
          }
          source.focus();
        }));
      }
      body.append(links);
    }
    body.append(routeLinks([], [operation.number], draft));
    entry.append(heading, body);
    panel.append(entry);
  }
  return panel;
}

function operationEntry(operation, draft, review, controls) {
  const entry = node("li", "", "process-operation");
  const detail = node("details");
  detail.id = "operation-" + operation.number;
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
  if (operation.needs_review && !done) body.append(node("p", "После правки проверьте переходы и совместимость ресурсов.", "operation-message"));
  if (operation.setups?.length) {
    for (const setup of operation.setups) {
      body.append(list(setup.name, setup.transitions.map(text => node("li", text))));
    }
  } else body.append(node("p", operation.action, "process-action"));
  if (operation.machine_note) body.append(node("p", "Оборудование · " + operation.machine_note));
  if (operation.tool_note) body.append(node("p", "Инструмент · " + operation.tool_note));

  if (operation.surface_ids?.length) body.append(routeLinks(operation.surface_ids, [], draft));
  if (operation.drawing_refs.length) body.append(evidenceLinks(operation.drawing_refs, draft, controls));

  const selected = new Set([...operation.machines, ...operation.tools]);
  const equipment = operation.sources.filter((item) => operation.machines.includes(item.id));
  const warehouse = operation.sources.filter((item) => operation.tools.includes(item.id));
  const alternatives = operation.sources.filter(item => operation.feasibility?.alternatives.includes(item.id));
  const other = operation.sources.filter((item) => !selected.has(item.id) && !alternatives.includes(item));
  if (alternatives.length) body.append(list("Альтернативы", alternatives.map(sourceEntry)));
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
  if (!selected.size && !operation.machine_note && !operation.tool_note && !["deburring", "inspection", "marking"].includes(operation.kind)) {
    body.append(node("p", "Ресурсы для операции требуют подбора технологом.", "operation-message"));
  }
  if (operation.checks.length) {
    body.append(list("Что сверить", operation.checks.map((text) => node("li", text))));
  }
  if (operation.setups) body.append(calculationPanel(operation, draft, controls));

  const label = node("label", "Операция сверена технологом", "check-label");
  const checkbox = node("input");
  checkbox.type = "checkbox";
  checkbox.checked = done;
  checkbox.disabled = controls.readOnly || controls.stale || controls.pending || draft.decisions_pending;
  checkbox.addEventListener("change", () => {
    controls.check(operation.number, checkbox.checked);
    summary.lastElementChild.textContent = checkbox.checked ? "Сверено"
      : operation.hold ? "Согласовать" : counts.join(" · ") || "На сверку";
  });
  label.prepend(checkbox);
  body.append(label);
  if (checkbox.disabled && !operation.setups) body.append(node("p", controls.blocked, "action-reason"));
  detail.append(summary, body);
  entry.append(detail);
  return entry;
}

export function processPanel(draft, review, controls) {
  const panel = node("section", "", "process-panel");
  const header = node("div", "", "process-header");
  const intro = node("div", "", "process-intro");
  intro.append(node("h3", controls.approvedWork ? "Утверждённая версия" : draft?.localReview && !controls.stale ? "Локальная сверка" : "Черновик техпроцесса"));
  if (draft) {
    intro.append(node("p", `${draft.operations.length} операций`, "operation-message"));
  }
  const run = button(draft ? "Пересобрать по PDF" : "Собрать по PDF", controls.start, "button primary small");
  run.disabled = !controls.available || controls.pending;
  header.append(intro);
  if (!controls.readOnly) header.append(run);
  panel.append(header);
  if (controls.readOnly) panel.append(node("p", controls.blocked, "action-reason"));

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

  if (controls.build) {
    const { stage, time } = controls.build;
    const status = node("p", stage + " · " + time, "operation-message process-message");
    status.dataset.buildStatus = "";
    panel.append(status);
  }
  const messages = [
    draft?.audit_status === "unavailable" ? "Проверка Qwen не завершена. Доступны локальные замечания." : "",
    draft?.audit_status === "partial" ? "Проверка неполная. Часть привязок не подтверждена." : "",
    draft?.decisions_pending ? "Решения сохранены. Пересоберите маршрут, чтобы учесть их." : "",
    controls.error,
    controls.stale ? "Карточка изменилась. Пересоберите маршрут с правками инженера." : "",
    !controls.stale && draft?.corrections ? `Учтено правок инженера · ${draft.corrections}` : "",
    !controls.available && !controls.readOnly ? controls.unavailableMessage : "",
    draft?.warning,
  ].filter(Boolean);
  for (const message of messages) {
    const status = node("p", message, "operation-message process-message");
    status.setAttribute("role", "status");
    panel.append(status);
  }
  if (!draft) return panel;
  panel.append(routeToolbar(draft, controls));
  if (draft.operations.every(item => item.setups)) panel.append(timeOverview(draft));
  if (controls.plantArchive && !controls.stale && !controls.pending && !draft.decisions_pending && draft.operations.length) {
    panel.append(button("Архив предприятия", () => plantArchive(draft, controls.approvedWork)));
  }
  if (draft.surfaces) panel.append(surfaceTree(draft, review, controls));
  if (draft.findings) panel.append(auditPanel(draft, controls));
  if (draft.decisions?.length) {
    const history = node("details", "", "audit-section");
    history.append(node("summary", "Решения технолога · " + draft.decisions.length));
    for (const item of draft.decisions) {
      const body = node("div", "", "audit-body");
      body.append(node("strong", item.issue), decisionField(item.issue, draft, controls));
      history.append(body);
    }
    panel.append(history);
  }
  if (draft.operations.some(item => item.feasibility)) panel.append(feasibilityPanel(draft));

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
