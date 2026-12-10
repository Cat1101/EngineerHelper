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

  const timing = element("fieldset", "", "operation-time");
  timing.append(
    element("legend", "Исходные данные для нормирования"),
    field("mode_reference", "Режимы и рабочие ходы по переходам · ссылка или запись", fields.mode_reference),
    field("piece_reference", "Методика Тшт и исходные минуты · источник", fields.piece_reference),
    field("setup_reference", "Состав наладки и исходные минуты Тпз · источник", fields.setup_reference),
    field("batch_size", "Размер партии, шт.", fields.batch_size),
  );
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
    timing,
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

function addTimeReadiness(panel, timing, fields, stale) {
  if (!timing) return;
  const section = element("section", "", "operation-time");
  section.append(element("h4", "Готовность к нормированию"));
  if (stale) {
    section.append(element("p", "Обновите операцию и повторите проверку входных данных."));
    panel.append(section);
    return;
  }
  for (const [label, result] of [["Тшт", timing.piece], ["Тпз", timing.setup]]) {
    const text = result.missing.length ? "Нужны исходные данные" : "Входы указаны, ожидается расчёт нормировщика";
    section.append(element("p", `${label} · ${result.unit} · ${text}`));
    const list = element("ul");
    for (const item of result.missing) list.append(element("li", `${item.input} · ${item.owner}`));
    if (list.childElementCount) section.append(list);
  }
  const sources = [fields.mode_reference, fields.piece_reference, fields.setup_reference].filter(Boolean);
  if (sources.length) {
    const list = element("ul");
    for (const source of sources) list.append(element("li", source));
    section.append(element("h4", "Указанные источники"), list);
  }
  const batch = timing.batch_size ? `Размер партии · ${timing.batch_size} шт.`
    : "Размер партии понадобится для расчёта времени на всю партию.";
  section.append(element("p", batch));
  panel.append(section);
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
  addTimeReadiness(panel, operation.time_readiness, operation.fields, stale);
  return panel;
}
