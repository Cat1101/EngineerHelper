import { button, element } from "./process-editor.js";

async function request(action, payload = {}) {
  const response = await fetch("/api/knowledge", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, ...payload }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Запрос не выполнен");
  return result;
}

function dialog(title) {
  const box = element("dialog", "", "knowledge-dialog");
  const heading = element("header");
  const body = element("section");
  heading.append(element("h2", title), button("Закрыть", () => box.close()));
  box.append(heading, body);
  box.addEventListener("close", () => box.remove(), { once: true });
  document.body.append(box);
  box.showModal();
  return body;
}

export async function showSource(id, preview = false) {
  const body = dialog("Первоисточник");
  body.textContent = "Открываю редакцию…";
  try {
    const source = await request("open", { id, preview });
    body.replaceChildren(element("h3", source.title + " · " + source.edition),
      element("p", source.text), element("small", "SHA-256 · " + source.sha256));
    for (const note of source.notes) body.append(element("p", note));
    for (const page of source.images) {
      const image = element("img");
      image.alt = "Страница " + page.page;
      if (page.page === source.page && page.focus != null) {
        image.onload = () => {
          const box = body.closest("dialog");
          if (box) box.scrollTop = image.offsetTop + image.height * page.focus - box.clientHeight / 2;
        };
      }
      image.src = page.image;
      body.append(element("h4", image.alt), image);
    }
    const grid = element("table");
    for (const record of source.rows) {
      const row = grid.insertRow();
      const selected = record.row === source.row && source.sheet === record.sheet;
      if (selected) row.className = "source-row";
      row.append(element("th", record.sheet + " · " + record.row));
      record.values.forEach((value, index) => {
        const cell = row.insertCell();
        cell.textContent = value || "Пусто";
        if (selected && source.column === index + 1) cell.className = "source-cell";
      });
    }
    if (source.rows.length) body.append(grid);
  } catch (error) {
    body.textContent = error.message;
  }
}

function showRecords(body, records, preview) {
  for (const item of records) {
    const label = [item.edition, item.sheet, item.row && "стр. " + item.row,
      item.page && "с. " + item.page, item.text].filter(Boolean).join(" · ");
    body.append(button(label, () => showSource(item.id, preview)));
  }
}

async function editions(body) {
  body.textContent = "Загружаю редакции…";
  try {
    const data = await request("list");
    body.replaceChildren();
    for (const item of data.editions) {
      const current = data.active.some(record => record.id === item.id);
      const group = element("section");
      group.append(element("h3", item.title + " · " + item.edition),
        element("p", (current ? "Активная" : "Неактивная") + " · " +
          (item.reviewed_by || "Ожидает проверки") + " · " + item.rights),
        element("small", item.sha256));
      const rows = element("div", "", "source-list");
      async function view(offset) {
        try {
          const preview = await request("preview", { id: item.id, offset });
          rows.replaceChildren();
          if (offset > 0) rows.append(button("Назад", () => view(offset - 50)));
          showRecords(rows, preview.items, true);
          if (preview.items.length === 50) rows.append(button("Далее", () => view(offset + 50)));
        } catch (error) {
          rows.textContent = error.message;
        }
      }
      group.append(button("Проверить структуру", () => view(0)));
      if (!current) {
        const author = element("input");
        author.placeholder = "Кто сверил структуру";
        group.append(author, button("Подтвердить и активировать", async () => {
          try {
            await request("activate", { id: item.id, author: author.value });
            await editions(body);
          } catch (error) {
            rows.textContent = error.message;
          }
        }));
      }
      group.append(rows);
      body.append(group);
    }
    if (!data.editions.length) body.textContent = "Справочники ещё не загружены";
  } catch (error) {
    body.textContent = error.message;
  }
}

function openLibrary() {
  const body = dialog("Справочники");
  const search = element("form");
  const query = element("input");
  query.type = "search";
  query.placeholder = "Модель станка, инструмент или вопрос";
  query.required = true;
  const submit = element("button", "Искать", "button primary");
  const rows = element("div", "", "source-list");
  search.append(query, submit, button("Редакции", () => editions(rows)));
  search.onsubmit = async event => {
    event.preventDefault();
    rows.textContent = "Поиск…";
    try {
      const result = await request("search", { question: query.value });
      rows.replaceChildren(element("p", result.matches.length ? "Найдено · " + result.matches.length : "Нет совпадений"));
      for (const issue of result.issues) rows.append(element("small", issue));
      showRecords(rows, result.matches, false);
    } catch (error) {
      rows.textContent = error.message;
    }
  };
  body.append(search, rows);
  query.focus();
}

const launch = document.getElementById("knowledge-button");
if (launch) {
  launch.onclick = openLibrary;
  fetch("/api/status").then(response => response.json()).then(data => {
    launch.hidden = !data.knowledge;
  }).catch(() => { launch.hidden = true; });
}
