import { api } from "./api.js";

export function element(tag, text = "", className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  return item;
}

export function button(text, handler, primary = false) {
  const control = element("button", text, primary ? "button primary small" : "button small");
  control.type = "button";
  control.addEventListener("click", handler);
  return control;
}

export function field(title, row, key, options = {}) {
  const label = element("label", title, "editor-field");
  const input = element(options.choices ? "select" : options.long ? "textarea" : "input");
  if (options.choices) {
    for (const [value, name] of Object.entries(options.choices)) {
      input.append(new Option(name, value));
    }
  } else {
    input.maxLength = options.limit || 500;
    if (options.numeric) input.inputMode = "decimal";
  }
  input.name = key;
  input.value = row[key] ?? "";
  input.addEventListener("input", () => {
    row[key] = input.value;
    options.change?.(input.value);
  });
  label.append(input);
  return label;
}

export function openDialog(title, submitText, submit, state) {
  const dialog = element("dialog", "", "route-dialog");
  if (state) {
    const initial = JSON.stringify(state());
    dialog.hasChanges = () => initial !== JSON.stringify(state());
  }
  const header = element("header");
  const content = element("section", "", "route-content");
  const footer = element("footer");
  const error = element("p", "", "route-error");
  error.setAttribute("role", "alert");
  const cancel = button("Отмена", () => dialog.close());
  const save = button(submitText, async () => {
    error.textContent = "";
    save.disabled = true;
    cancel.disabled = true;
    content.inert = true;
    try {
      if (await submit() !== false) dialog.close();
    } catch (reason) {
      error.textContent = reason.message;
    } finally {
      save.disabled = false;
      cancel.disabled = false;
      content.inert = false;
    }
  }, true);
  dialog.addEventListener("cancel", event => {
    if (save.disabled) event.preventDefault();
  });
  dialog.addEventListener("close", () => dialog.remove());
  header.append(element("h2", title));
  footer.append(error, cancel, save);
  dialog.append(header, content, footer);
  document.body.append(dialog);
  dialog.showModal();
  return { content, footer, dialog };
}

function choices(title, row, key, items) {
  const section = element("fieldset", "", "route-choices");
  section.append(element("legend", title));
  for (const [id, name] of items) {
    const label = element("label");
    const box = element("input");
    box.type = "checkbox";
    box.checked = row[key].includes(id);
    box.addEventListener("change", () => {
      if (box.checked) row[key].push(id);
      else row[key] = row[key].filter(value => value !== id);
    });
    label.append(box, document.createTextNode(name));
    section.append(label);
  }
  return section;
}

function orderControls(items, index, refresh, kind) {
  const controls = element("div", "", "actions order-controls");
  function move(delta) {
    const [item] = items.splice(index, 1);
    items.splice(index + delta, 0, item);
    refresh();
  }
  const up = button("↑", () => move(-1));
  const down = button("↓", () => move(1));
  up.disabled = index === 0;
  down.disabled = index === items.length - 1;
  up.title = "Поднять " + kind;
  down.title = "Опустить " + kind;
  const remove = button("Удалить", () => {
    items.splice(index, 1);
    refresh();
  });
  remove.disabled = items.length === 1;
  controls.append(up, down, remove);
  return controls;
}

function setupEditor(setups, refresh) {
  const panel = element("div", "", "setup-editor");
  setups.forEach((setup, index) => {
    const group = element("fieldset");
    group.append(element("legend", "Установ " + (index + 1)),
      orderControls(setups, index, refresh, "установ"),
      field("Базирование и закрепление", setup, "name", { limit: 200 }));
    setup.transitions.forEach((text, position) => {
      const row = element("div", "", "transition-editor");
      row.append(field("Переход " + (position + 1), setup.transitions, position, { long: true, limit: 1000 }),
        orderControls(setup.transitions, position, refresh, "переход"));
      group.append(row);
    });
    group.append(button("Добавить переход", () => {
      setup.transitions.push("");
      refresh();
    }));
    panel.append(group);
  });
  panel.append(button("Добавить установ", () => {
    setups.push({ name: "Установ " + (setups.length + 1), transitions: [""] });
    refresh();
  }));
  return panel;
}

export function operationFields(operation) {
  return {
    original: operation.number ?? null,
    kind: operation.kind,
    title: operation.title,
    setups: structuredClone(operation.setups || [{ name: "Установ 1", transitions: [operation.action] }]),
    surface_ids: [...(operation.surface_ids || [])],
    machines: [...(operation.machines || [])],
    tools: [...(operation.tools || [])],
    machine_note: operation.machine_note || "",
    tool_note: operation.tool_note || "",
  };
}

export function engineerRoute(draft) {
  return {
    blank: draft.blank,
    operations: draft.operations.map(op => ({
      title: op.title, kind: op.kind, setups: op.setups,
      surfaces: op.surface_ids.map(id => draft.surfaces.find(item => item.id === id)?.name),
      resources: op.sources.filter(item => op.machines.includes(item.id) || op.tools.includes(item.id))
        .map(item => item.text || item.name),
      machine: op.machine_note, tool: op.tool_note,
    })),
  };
}

function inventoryPicker(row, original, render) {
  const panel = element("fieldset", "", "route-choices");
  panel.append(element("legend", "Инструмент со склада"));
  const query = element("input");
  query.type = "search";
  query.maxLength = 160;
  query.placeholder = "Название инструмента";
  const output = element("div");
  const search = button("Найти на складе", async () => {
    if (!query.value.trim()) {
      output.textContent = "Введите название инструмента.";
      return;
    }
    search.disabled = true;
    output.textContent = "Поиск…";
    try {
      const response = await api("./api/inventory-search?q=" + encodeURIComponent(query.value.trim()));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      output.textContent = data.items.length ? "" : "Совпадений нет. Уточните название.";
      for (const item of data.items) {
        const entry = element("div", "", "stock-item");
        const assign = button("Назначить на операцию", () => {
          const known = original?.sources?.find(s => s.kind === "xlsx" &&
            s.source.file_id === item.source.file_id && s.source.sheet === item.source.sheet &&
            s.source.row === item.source.row && s.name === item.name);
          row.stock = known ? null : item;
          row.tools = [...new Set([...row.tools.filter(id => id !== "inventory"), known?.id || "inventory"])];
          render();
        });
        assign.disabled = item.quantity <= 0;
        entry.append(element("p", stockLabel(item)), assign);
        output.append(entry);
      }
    } catch (error) {
      output.textContent = error.message || "Не удалось получить ведомость.";
    } finally {
      search.disabled = false;
    }
  });
  query.addEventListener("keydown", event => {
    if (event.key === "Enter") search.click();
  });
  const manual = field("Инструмент вручную", row, "tool_note");
  manual.hidden = !row.tool_note;
  const showManual = button("Указать вручную", () => {
    manual.hidden = false;
    manual.querySelector("input").focus();
  });
  const actions = element("div", "", "actions");
  actions.append(query, search, showManual);
  panel.append(actions, manual, output);
  return panel;
}

function stockLabel(item) {
  const source = item.source;
  return item.name + " · остаток " + item.quantity + " " + item.unit +
    " · " + source.document + ", " + source.sheet + ", строка " + source.row + " · " + source.date;
}

function editRoute(draft, controls) {
  const operations = draft.operations.map(operationFields);
  const changes = { blank: draft.blank || "", author: "", note: "", operations };
  const { content } = openDialog("Редактор маршрута", "Сохранить маршрут", () => controls.revise({
    ...changes,
    operations: operations.map(({ stock, ...row }) => ({
      ...row, inventory_source: row.tools.includes("inventory") ? stock?.source : undefined,
    })),
  }), () => changes);
  const list = element("div", "", "revision-list");
  const expanded = new Set([operations[0]]);
  const kinds = draft.operation_kinds || Object.fromEntries(draft.operations.map(op => [op.kind, op.title]));
  function render() {
    list.replaceChildren();
    operations.forEach((row, index) => {
      const original = draft.operations.find(op => op.number === row.original);
      const section = element("section", "", "revision-row");
      const heading = element("div", "", "revision-heading");
      const toggle = button("", () => {
        if (expanded.has(row)) expanded.delete(row);
        else expanded.add(row);
        render();
      });
      const updateTitle = () => {
        const number = String((index + 1) * 5).padStart(3, "0");
        toggle.textContent = (expanded.has(row) ? "▾ " : "▸ ") + number + " · " + row.title;
        toggle.setAttribute("aria-expanded", expanded.has(row));
      };
      updateTitle();
      heading.append(toggle, orderControls(operations, index, render, "операцию"));
      section.append(heading);
      list.append(section);
      if (!expanded.has(row)) return;
      const fields = element("div", "", "route-grid");
      fields.append(field("Вид операции", row, "kind", { choices: kinds, change: value => {
        row.title = kinds[value];
        render();
      }}), field("Название операции", row, "title", { change: updateTitle, limit: 140 }));
      section.append(fields, setupEditor(row.setups, render));
      if (draft.surfaces?.length) {
        section.append(choices("Поверхности", row, "surface_ids",
          draft.surfaces.map(surface => [surface.id, surface.id + " · " + surface.name])));
      }
      for (const [type, key, title] of [["pdf", "machines", "Оборудование"], ["xlsx", "tools", "Инструмент"]]) {
        const available = (original?.sources || []).filter(item => item.kind === type);
        if (type === "xlsx" && row.stock) available.push({ ...row.stock, id: "inventory" });
        if (available.length) section.append(choices(title, row, key, available.map(item =>
          [item.id, item.text ? item.text + " · стр. " + item.page : stockLabel(item)])));
      }
      const manual = element("div", "", "route-grid");
      manual.append(field("Оборудование вручную", row, "machine_note"));
      section.append(manual, inventoryPicker(row, original, render));
    });
  }
  const add = button("Добавить операцию", () => {
    const kind = kinds.other ? "other" : Object.keys(kinds)[0];
    const row = operationFields({ kind, title: kinds[kind], action: "" });
    operations.push(row);
    expanded.add(row);
    render();
    list.lastElementChild.scrollIntoView();
  });
  content.append(field("Заготовка и основание выбора", changes, "blank", { long: true, limit: 600 }),
    element("p", "После правки программа снимет сверку и пересчитает маршрут. Параметры, потерявшие основание, останутся пустыми.", "audit-muted"), list, add,
    field("Основание правки", changes, "note", { limit: 600 }));
  render();
}

function approveRoute(draft, controls) {
  const decision = { author: "", note: "" };
  const { content } = openDialog("Локальная сверка", "Отметить", () => {
    if (!decision.note.trim()) throw new Error("Укажите основание решения.");
    controls.approve(decision);
  }, () => decision);
  const held = draft.operations.filter(op => op.hold).length;
  content.append(element("p", "Замечаний — " + (draft.findings?.length || 0) + ". Операций на согласовании — " + held + "."),
    element("p", "Отметка локальная. Версию утверждает старший технолог в разделе «Работы». Открытые замечания и ограничения остаются видимыми."),
    field("Основание сверки", decision, "note", { long: true, limit: 600 }));
}

export function routeToolbar(draft, controls) {
  const section = element("section", "", "route-tools");
  const actions = element("div", "", "actions");
  const edit = button("Править маршрут", () => editRoute(draft, controls));
  const approve = button("Отметить сверку", () => approveRoute(draft, controls));
  edit.disabled = controls.pending || controls.stale;
  approve.disabled = edit.disabled || draft.decisions_pending || Boolean(draft.sequence_check || draft.localReview);
  actions.append(edit, approve);
  if (!controls.readOnly) section.append(actions);
  if (!controls.readOnly && approve.disabled) {
    section.append(element("p", controls.blocked || (draft.sequence_check
      ? "Исправьте последовательность операций в редакторе маршрута."
      : "Локальная сверка уже выполнена."), "action-reason"));
  }
  section.append(element("p", "Заготовка · " + (draft.blank || "Требует уточнения")));
  if (draft.sequence_check) section.append(element("p", draft.sequence_check, "route-error"));
  if (draft.localReview && !controls.stale) {
    section.append(element("p", "Сверено локально · " + draft.localReview.author + " · " + draft.localReview.note, "process-message"));
  }
  if (draft.history?.length) {
    const history = element("details", "", "audit-section");
    history.append(element("summary", "История правок · " + draft.history.length));
    for (const item of [...draft.history].reverse()) {
      const entry = element("div", "", "audit-body");
      entry.append(element("strong", item.action + " · " + item.author),
        element("small", new Date(item.at).toLocaleString("ru-RU")), element("p", item.note));
      for (const [key, title] of [["before", "До правки"], ["after", "После правки"]]) {
        if (!item[key]) continue;
        const state = element("details");
        state.append(element("summary", title), element("p", item[key].blank));
        for (const op of item[key].operations) {
          state.append(element("strong", op.title));
          for (const setup of op.setups) state.append(element("p", setup.name + " · " + setup.transitions.join(" → ")));
          state.append(element("small", [...op.surface_ids, ...op.machines, ...op.tools, op.machine_note, op.tool_note].filter(Boolean).join(" · ")));
        }
        entry.append(state);
      }
      history.append(entry);
    }
    section.append(history);
  }
  return section;
}
