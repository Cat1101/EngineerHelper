function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function submitButton(label, mode, primary = false) {
  const button = element("button", label, primary ? "button primary small" : "button small");
  button.type = "submit";
  button.value = mode;
  return button;
}

export function sourceEntry(item) {
  const entry = element("li", "", "resource-entry");
  entry.id = `plant-source-${item.id}`;
  entry.tabIndex = -1;
  if (item.kind === "pdf") {
    const link = element("a", `${item.document} · стр. ${item.page}`);
    link.href = `./api/plant-document?id=${encodeURIComponent(item.source_id)}#page=${item.page}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    entry.append(link, element("p", item.text));
  } else {
    const { document, sheet, row, date, warehouse, file_id: fileId } = item.source;
    const amount = item.quantity == null ? "Остаток неизвестен" :
      "Остаток " + new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 20 }).format(item.quantity) + " " + (item.unit || "");
    const location = element("p", `${sheet}, строка ${row}`);
    if (fileId) {
      const link = element("a", document);
      link.href = `./api/plant-inventory?id=${encodeURIComponent(fileId)}`;
      location.prepend(link, " · ");
    } else {
      location.prepend(`${document} · `);
    }
    entry.append(
      element("strong", item.name),
      element("p", [amount, warehouse, date].filter(Boolean).join(" · ")),
      location,
    );
    if (item.match === "unknown_tolerance") entry.append(element("p", "Допуск в строке не указан. Сверьте применимость."));
  }
  return entry;
}

function renderResults(target, result, stale, readOnly) {
  if (!result) return;
  const selected = new Set(result.advice?.stock_ids || []);
  const machines = new Set(result.advice?.items?.flatMap((item) => item.sources) || []);
  const found = result.sources || [];
  const byId = new Map(found.map((item) => [item.id, item]));
  const otherSources = found.filter((item) => !selected.has(item.id) && !machines.has(item.id));
  const sources = element("details");
  const sourceList = element("ul");
  for (const item of otherSources) sourceList.append(sourceEntry(item));
  sources.append(element("summary", `Источники поиска · ${otherSources.length}`), sourceList);
  sources.open = !machines.size && !selected.size;

  if (stale) target.append(element("p", "Карточка изменилась. Повторите подбор по актуальным данным.", "operation-message"));
  if (result.error) target.append(element("p", result.error, "operation-message"));
  if (!found.length) {
    const hint = readOnly ? "" : " Укажите модель станка или размер инструмента и нажмите «Искать по словам».";
    target.append(element("p", "Совпадений нет." + hint, "operation-message"));
  } else if (result.model && !machines.size && !selected.size) {
    target.append(element("p", "Ни одна позиция не выбрана. Сверьте найденные записи с условиями операции.", "operation-message"));
  }

  if (machines.size) {
    const list = element("ul");
    for (const id of machines) {
      const source = byId.get(id);
      if (source?.kind === "pdf") list.append(sourceEntry(source));
    }
    target.append(element("h4", "Кандидаты из PDF"), list);
  }
  if (selected.size) {
    const list = element("ul");
    for (const item of found) {
      if (selected.has(item.id)) list.append(sourceEntry(item));
    }
    target.append(element("h4", "Складские позиции, выбранные Qwen"), list);
  }
  if (result.advice?.checks?.length) {
    const list = element("ul");
    for (const check of result.advice.checks) list.append(element("li", check));
    target.append(element("h4", "Сверить технологу"), list);
  }
  if (otherSources.length) target.append(sources);

  if (!result.queries?.length) return;
  const queries = element("details");
  const queriesList = element("ul");
  for (const query of result.queries) {
    const source = query.tool === "search_equipment" ? "PDF" : "Excel";
    queriesList.append(element("li", `${source} · ${query.query} · ${query.matches}`));
  }
  queries.append(element("summary", "Запросы к источникам"), queriesList);
  target.append(queries);
}

export function plantLookup(saved, stale, pending, search, readOnly = false) {
  const panel = element("section", "", "operation-summary plant-lookup");
  const form = element("form");
  const label = element("label", "Что подобрать", "editor-field");
  const input = element("input");
  input.name = "question";
  input.maxLength = 500;
  input.required = true;
  input.placeholder = "Станок для расточки и метчик М8";
  input.value = saved?.question || "";
  label.append(input);
  const actions = element("div", "", "actions");
  actions.append(submitButton("Подобрать с Qwen", "qwen", true), submitButton("Искать по словам", "local"));
  const status = element("p", pending ? "Ищу в документах завода…" : "", "operation-message");
  status.setAttribute("role", "status");
  form.append(label, actions, status);
  panel.append(element("h3", "Документация и склад"));
  if (!readOnly) panel.append(form);
  const results = element("div", "", "plant-results");
  panel.append(results);
  results.setAttribute("aria-live", "polite");
  renderResults(results, saved, stale, readOnly);

  for (const control of form.elements) control.disabled = pending;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) {
      status.textContent = "Введите запрос для подбора.";
      return;
    }
    for (const control of form.elements) control.disabled = true;
    status.textContent = "Ищу в документах завода…";
    try {
      const result = await search(question, event.submitter?.value !== "local");
      if (result) {
        results.replaceChildren();
        renderResults(results, result, false, readOnly);
      }
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      for (const control of form.elements) control.disabled = false;
    }
  });
  return panel;
}
