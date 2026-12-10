function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function field(name, label, value, options = null) {
  const wrapper = element("label", "", "editor-field");
  const input = element(options ? "select" : "input");
  input.name = name;
  if (options) {
    for (const [key, title] of [["", "Выберите…"], ...options]) {
      const option = element("option", title);
      option.value = key;
      input.append(option);
    }
  } else {
    input.maxLength = 500;
    if (name === "count") input.inputMode = "numeric";
  }
  input.value = value || "";
  wrapper.append(element("span", label), input);
  return wrapper;
}

function submitButton(label, value, className = "") {
  const button = element("button", label, `button small ${className}`);
  button.type = "submit";
  button.value = value;
  return button;
}

export function operationForm(resources, saved, save) {
  const form = element("form", "", "operation-form");
  const fields = saved?.fields || {};
  const status = element("p", "", "operation-message");
  status.setAttribute("role", "status");
  const buttons = element("div", "", "actions");
  buttons.append(submitButton("Сохранить черновик", "draft"),
    submitButton("Подтвердить операцию", "confirm", "primary"));

  form.append(
    element("h4", "Черновик операции"),
    field("scope", "Исполнение и вид на листе", fields.scope),
    field("count", "Количество отверстий", fields.count || resources.thread.count),
    field("hole", "Тип и глубина отверстия", fields.hole),
    field("setup", "Установ и доступ к отверстиям", fields.setup),
    field("preparation", "Подготовка отверстий", fields.preparation, [
      ["drill", "Просверлить под резьбу"], ["existing", "Проверить подготовленные отверстия"],
    ]),
    field("threading", "Получение резьбы", fields.threading, [
      ["cut", "Режущий метчик"], ["form", "Бесстружечный метчик"],
    ]),
    field("machine", "Станок", fields.machine,
      resources.machines.map((machine) => [machine.id, `${machine.model} · ${machine.shop}`])),
    field("tool", "Метчик", fields.tool, resources.tools.map((tool) => [
      tool.id, `${tool.name}${tool.status === "no_stock" ? " · нет остатка" : ""}`,
    ])),
    field("resource_evidence", "Что подтверждает совместимость станка и метчика", fields.resource_evidence),
    field("author", "Технолог · имя или роль", fields.author),
    field("note", "Комментарий технолога", fields.note),
    buttons,
    status,
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    values.confirm = event.submitter?.value === "confirm";
    for (const control of form.elements) control.disabled = true;
    status.textContent = "Проверяю поля операции…";
    try {
      await save(values);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      for (const control of form.elements) control.disabled = false;
    }
  });
  return form;
}

export function operationSummary(operation, stale, openRegion) {
  const panel = element("section", "", "operation-summary");
  const heading = stale ? "Операция требует повторной сверки"
    : operation.status === "confirmed" ? "Операция подтверждена технологом" : "Сохранённый черновик операции";
  panel.append(element("h3", heading));
  const signature = element("button", operation.dimension.raw, "button small");
  signature.type = "button";
  signature.disabled = !operation.dimension.region;
  signature.addEventListener("click", () => openRegion(operation.dimension.region));
  panel.append(signature);
  const summary = [
    operation.fields.scope, operation.dimension.feature,
    operation.fields.hole, operation.fields.setup, operation.fields.author,
  ].filter(Boolean);
  panel.append(element("p", summary.join(" · ")));
  const transitions = element("ol");
  for (const transition of operation.transitions) {
    const count = transition.count ? ` · ${transition.count} отв.` : "";
    transitions.append(element("li", transition.name + count));
  }
  panel.append(transitions);
  if (operation.machine) {
    const { model, shop, source } = operation.machine;
    panel.append(element("p", `${model} · ${shop} · ${source.document}, стр. ${source.page}`));
  }
  if (operation.tool) {
    const { name, quantity, unit, source } = operation.tool;
    panel.append(element("p", `${name} · ${source.document}, строка ${source.row} · ${quantity} ${unit} на ${source.date}`));
  }
  for (const text of [operation.fields.resource_evidence, operation.fields.note]) {
    if (text) panel.append(element("p", text));
  }
  if (operation.missing.length) {
    const list = element("ul");
    for (const question of operation.missing) list.append(element("li", question));
    panel.append(element("h4", "Что уточнить технологу"), list);
  }
  return panel;
}
