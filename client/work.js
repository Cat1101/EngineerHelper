export const statusLabels = {
  draft: "Черновик", in_review: "На проверке", changes_requested: "На доработке", approved: "Утверждено",
};

const nextSteps = {
  draft: "Подготовить карточку", in_review: "Решение старшего инженера",
  changes_requested: "Исправить по замечаниям", approved: "Работа завершена",
};

const eventLabels = {
  create: "Создание", assign: "Назначение", save: "Сохранение версии",
  submit: "Отправка на проверку", return: "Возврат на доработку", approve: "Утверждение",
};

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function button(text, click, className = "button small") {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", click);
  return element;
}

function field(label, control) {
  const element = node("label", label, "editor-field");
  element.append(control);
  return element;
}

function engineerSelect(engineers, current = "", optional = false) {
  const select = node("select");
  select.name = "assignee";
  select.required = !optional;
  const empty = node("option", optional ? "Без исполнителя" : "Выберите инженера");
  empty.value = "";
  select.append(empty);
  for (const engineer of engineers) {
    const option = node("option", engineer.name);
    option.value = engineer.id;
    select.append(option);
  }
  select.value = current;
  return select;
}

function submitForm(form, label, run, pending) {
  const submit = node("button", label, "button primary small");
  submit.type = "submit";
  form.append(submit);
  if (pending) for (const control of form.elements) control.disabled = true;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(new FormData(form));
  });
}

export function queuePanel({ works, engineers, filter, imported, message, pending }, controls) {
  const panel = node("section", "", "work-queue");
  const heading = node("div", "", "heading");
  const name = node("div");
  name.append(node("h2", filter === "in_review" ? "На проверке" : engineers ? "Все работы" : "Мои работы"));
  const select = node("select");
  for (const [value, label] of [["", "Все статусы"], ...Object.entries(statusLabels)]) {
    const option = node("option", label);
    option.value = value;
    select.append(option);
  }
  select.value = filter;
  select.addEventListener("change", () => controls.filter(select.value));
  heading.append(name, field("Статус", select));
  panel.append(heading);
  if (message) {
    const status = node("p", message, "notice");
    status.setAttribute("role", "status");
    panel.append(status);
  }

  const form = node("form", "", "work-form panel");
  const title = node("input");
  title.name = "title";
  title.required = true;
  title.maxLength = 200;
  title.value = imported?.title || "";
  const file = node("input");
  file.type = "file";
  file.name = "file";
  file.accept = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";
  file.required = !imported?.file;
  const page = node("input");
  page.name = "page";
  page.type = "number";
  page.min = "1";
  page.max = "9999";
  page.required = true;
  page.value = imported?.page || 1;
  page.readOnly = Boolean(imported);
  form.append(field("Название", title), field(imported?.file ? `Исходный файл · ${imported.file.name}` : "Исходный файл", file),
    field("Страница PDF", page));
  if (engineers) form.append(field("Исполнитель", engineerSelect(engineers, "", true)));
  submitForm(form, imported ? "Создать из локального черновика" : "Создать работу", controls.create, pending);
  if (!filter || imported) panel.append(form);

  const list = node("ul", "", "work-list");
  for (const work of works) {
    const entry = node("li", "", "panel work-row");
    const text = node("div");
    text.append(node("strong", work.title), node("p", `${work.assignee_name || "Без исполнителя"} · ${nextSteps[work.status]}`, "operation-message"));
    entry.append(text, node("span", statusLabels[work.status], "work-status"),
      button("Открыть", () => controls.open(work.id)));
    list.append(entry);
  }
  panel.append(list);
  if (!works.length && !pending) panel.append(node("p", "В списке пока нет работ.", "empty"));
  return panel;
}

function referenceButtons(reference, controls) {
  const links = [];
  if (reference?.region) links.push(button("Открыть выноску", () => controls.reference(reference)));
  if (reference?.operation) links.push(button("Операция " + reference.operation,
    () => controls.reference({ ...reference, jumpToOperation: true })));
  return links;
}

export function workPanel(state, { engineers, pending, selected, canAnalyze, reason, staleRoute, operations }, controls) {
  const { work, viewed_version: viewed, history, conflict, unsaved } = state;
  const panel = node("section", "", "panel work-toolbar");
  const header = node("div", "", "work-title");
  header.append(node("strong", work.title), node("span", viewed === work.version ? statusLabels[work.status] : "История", "work-status"),
    node("span", `Исполнитель · ${work.assignee_name || "Без исполнителя"}`, "operation-message"),
    node("span", `Версия ${viewed}${work.approved_version ? ` · утверждена версия ${work.approved_version}` : ""}`, "operation-message"));
  const source = node("a", "Скачать исходный чертёж", "button small login-link");
  source.href = `/api/work/${work.id}/source`;
  header.append(source);
  panel.append(header);
  for (const op of Object.values(state.cowork_operations || {})) {
    const details = node("details");
    details.append(node("summary", "Предложение по " + op.raw), node("p", op.proposal),
      node("p", [op.machine?.model, op.tool?.name, op.author.display_name, "По версии " + op.source_version].filter(Boolean).join(" · ")));
    for (const resource of [op.machine, op.tool]) {
      if (!resource?.source) continue;
      const src = resource.source;
      const label = src.page ? src.document + ", стр. " + src.page
        : src.document + ", " + src.sheet + ", строка " + src.row + ", " + src.date;
      if (resource.url) {
        const link = node("a", label);
        const url = new URL(resource.url, location.origin);
        if (url.origin === location.origin && ["/api/plant-document", "/api/plant-inventory"].includes(url.pathname)) {
          link.href = url.href;
          const line = node("p");
          line.append(link);
          details.append(line);
          continue;
        }
      }
      details.append(node("p", label));
    }
    panel.append(details);
  }

  const returnNote = history.find((event) => event.action === "return");
  if (returnNote && work.status === "changes_requested") {
    const note = node("p", returnNote.comment, "notice work-note");
    note.append(...referenceButtons(returnNote.reference, controls));
    panel.append(note);
  }
  const actions = node("div", "", "actions");
  if (viewed !== work.version || conflict) actions.append(button("Открыть актуальное состояние", controls.latest));
  if (viewed === work.version && !conflict && unsaved && work.actions.includes("save")) {
    actions.append(button("Сохранить версию", controls.save, "button primary small"));
  }
  if (viewed === work.version && !conflict && !unsaved) {
    if (canAnalyze) actions.append(button("Распознать лист", controls.analyze));
    for (const [action, title] of [["submit", "Отправить на проверку"], ["approve", "Утвердить версию"]]) {
      if (!work.actions.includes(action)) continue;
      const control = button(title, () => controls.change(action), "button primary small");
      actions.append(control);
      if (staleRoute) {
        control.disabled = true;
        reason = staleRoute + " · " + (action === "approve"
          ? "Верните работу на доработку для пересборки по PDF."
          : "Пересоберите по PDF и сохраните версию перед отправкой.");
      }
    }
    if (work.actions.includes("assign") && engineers?.length) {
      const form = node("form", "", "work-inline-form");
      form.append(field("Назначить исполнителя", engineerSelect(engineers, work.assignee || "")));
      submitForm(form, "Назначить", (data) => controls.change("assign", { assignee: data.get("assignee") }), pending);
      actions.append(form);
    }
    if (work.actions.includes("return")) {
      const details = node("details", "", "work-return");
      details.append(node("summary", "Вернуть на доработку"));
      const form = node("form", "", "work-inline-form");
      const comment = node("textarea");
      comment.name = "comment";
      comment.required = true;
      comment.maxLength = 2000;
      form.append(field("Замечание", comment));
      if (operations?.length) {
        const select = node("select");
        select.name = "operation";
        select.append(new Option("Без привязки", ""));
        for (const op of operations) select.append(new Option(op.number + " · " + op.title, op.number));
        form.append(field("Операция", select));
      }
      if (selected) form.append(node("p", "К замечанию будет прикреплена выбранная выноска.", "operation-message"));
      submitForm(form, "Вернуть", (data) => controls.change("return", {
        comment: data.get("comment"), region: selected, operation: data.get("operation") || undefined,
      }), pending);
      details.append(form);
      actions.append(details);
    }
  }
  if (pending) for (const control of actions.querySelectorAll("button")) control.disabled = true;
  if (reason) actions.append(node("p", reason, "action-reason"));
  panel.append(actions);
  return panel;
}

export function historyPanel(history, controls) {
  const list = node("ol", "", "work-history");
  const format = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });
  for (const event of history) {
    const entry = node("li", "", "panel work-history-entry");
    entry.append(node("strong", eventLabels[event.action]),
      node("p", [event.actor.display_name, format.format(new Date(event.at)), event.assignee_name].filter(Boolean).join(" · "), "operation-message"));
    if (event.comment) entry.append(node("p", event.comment, "work-note"));
    const actions = node("div", "", "actions");
    actions.append(button(`Открыть версию ${event.version}`, () => controls.version(event.version)));
    actions.append(...referenceButtons(event.reference, controls));
    entry.append(actions);
    list.append(entry);
  }
  return list;
}
