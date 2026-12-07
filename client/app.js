const byId = (id) => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role="tab"]')];
const ui = {
  name: byId("drawing-name"),
  meta: byId("drawing-meta"),
  connection: byId("connection"),
  upload: byId("upload"),
  uploadButton: byId("upload-button"),
  demoButton: byId("demo-button"),
  notice: byId("notice"),
  fileName: byId("file-name"),
  sheet: byId("sheet"),
  image: byId("sheet-image"),
  selection: byId("selection"),
  caption: byId("sheet-caption"),
  viewport: byId("viewport"),
  stamp: byId("stamp"),
  check: byId("stock-check"),
  details: byId("details"),
  download: byId("export"),
  zoomIn: byId("zoom-in"),
  zoomOut: byId("zoom-out"),
  zoomReset: byId("zoom-reset"),
};

let current = null;
let activeTab = "dimensions";
let selected = null;
let zoom = 100;
let isBusy = false;

function node(tag, className = "", text = "") {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function notice(text = "", isError = false) {
  ui.notice.textContent = text;
  ui.notice.dataset.error = String(isError);
  ui.notice.hidden = !text;
}

function setBusy(value) {
  isBusy = value;
  ui.uploadButton.disabled = value;
  ui.demoButton.disabled = value;
  ui.uploadButton.textContent = value ? "Идёт анализ…" : "Открыть чертёж";
}

async function json(url, options) {
  const response = await fetch(url, options);
  const type = response.headers.get("Content-Type") || "";
  if (!type.includes("application/json")) {
    throw new Error("Сервер анализа недоступен.");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Ошибка ${response.status}`);
  return result;
}

async function loadDemo() {
  try {
    const result = await json("./demo/card.json");
    show(result, "Демонстрационный лист", true);
    notice();
  } catch (error) {
    notice(`Демонстрационный лист не загрузился. ${error.message}`, true);
  }
}

function stockLabel(stock) {
  if (!stock?.raw) return "";
  const forms = { round: "Круг", sheet: "Лист", strip: "Полоса" };
  const form = forms[stock.form];
  if (!form || stock.raw.toLowerCase().startsWith(form.toLowerCase())) return stock.raw;
  return `${form} ${stock.raw}`;
}

function show(result, filename, demo = false) {
  current = { ...result, filename, demo };
  selected = null;
  const { card, image } = result;
  const { title } = card;
  const type = { part_drawing: "Чертёж детали", assembly_drawing: "Сборочный чертёж" };
  ui.name.textContent = title.name?.raw || filename;
  ui.meta.textContent = [type[card.document_type] || "Чертёж", title.designation?.raw, demo ? "Демо" : result.model]
    .filter(Boolean).join(" · ");
  ui.fileName.textContent = filename;
  ui.image.src = image;
  ui.sheet.hidden = false;
  ui.download.disabled = false;
  setZoom(100);
  renderStamp();
  renderCheck();
  setTab("dimensions");
  selectRegion(demo ? result.stock_check?.evidence?.[1] : null, false);
}

function renderStamp() {
  const { title, stock } = current.card;
  const fields = [
    ["Материал", [title.material_grade?.raw, title.material_standard?.raw].filter(Boolean).join(" "), title.material_grade?.region || title.material_standard?.region],
    ["Заготовка", stockLabel(stock), stock?.region],
    ["Масштаб", title.scale?.raw, title.scale?.region],
    ["Масса", title.mass?.raw, title.mass?.region],
  ];
  ui.stamp.replaceChildren();
  for (const [label, raw, region] of fields) {
    if (!raw) continue;
    const field = node("div");
    const value = node("dd");
    if (region && current.regions[region]) {
      const link = node("button", "stamp-value", raw);
      link.type = "button";
      link.addEventListener("click", () => selectRegion(region));
      value.append(link);
    } else {
      value.textContent = raw;
    }
    field.append(node("dt", "", label), value);
    ui.stamp.append(field);
  }
  ui.stamp.hidden = !ui.stamp.children.length;
}

function renderCheck() {
  const check = current.stock_check;
  ui.check.hidden = !check?.message || check.status === "not_applicable";
  ui.check.dataset.status = check?.status || "";
  ui.check.textContent = check?.message || "";
}

function row(value, detail, region, wide = false) {
  const clickable = Boolean(region && current.regions[region]);
  const element = node(clickable ? "button" : "div", wide ? "record single" : "record");
  if (clickable) {
    element.type = "button";
    element.dataset.region = region;
    element.setAttribute("aria-pressed", String(region === selected));
    element.addEventListener("click", () => selectRegion(region));
  }
  element.append(node("span", "record-value", value));
  if (detail) element.append(node("span", "record-extra", detail));
  return element;
}

function group(title, records) {
  if (!records?.length) return;
  if (title) ui.details.append(node("h3", "group-title", title));
  ui.details.append(...records);
}

function renderDetails() {
  ui.details.replaceChildren();
  if (!current) return;
  const { card, machine_hints: machines } = current;
  if (activeTab === "dimensions") {
    group("Размерные подписи", card.dimensions?.map((item) => row(item.raw, item.feature, item.region)));
    group("Геометрические допуски", card.geometric_tolerances?.map((item) => row(item.raw, item.feature, item.region)));
    const gear = card.gear_table;
    if (gear) {
      const labels = {
        module: "Модуль", tooth_count: "Число зубьев", reference_profile: "Исходный контур",
        shift_coefficient: "Смещение", accuracy_standard: "ГОСТ степени точности",
        accuracy: "Степень точности", pitch_diameter: "Делительный диаметр",
      };
      group("Параметры венца", Object.entries(gear.fields).map(([key, raw]) => row(raw, labels[key] || key, gear.region)));
    }
  } else if (activeTab === "requirements") {
    group("Технические требования", card.requirements?.map((item) => row(item.raw, "", item.region, true)));
    group("Шероховатость", card.roughness?.map((item) => row(item.raw, "", item.region, true)));
    group("Местные обозначения", card.local_requirements?.map((item) => row(item.raw, "", item.region, true)));
    group("Сверить по листу", card.review?.map((text) => row(text, "", null, true)));
  } else {
    group("Предварительный подбор", machines?.map((item) => row(
      item.operation, [item.candidate, item.reason, item.checks].filter(Boolean).join(" · "), item.region, true,
    )));
  }
  if (!ui.details.children.length) ui.details.append(node("p", "empty", "Раздел пока пуст."));
}

function setTab(tab, focus = false) {
  activeTab = tab;
  for (const button of tabs) {
    const active = button.dataset.tab === tab;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    if (active) {
      ui.details.setAttribute("aria-labelledby", button.id);
      if (focus) button.focus();
    }
  }
  renderDetails();
}

function selectRegion(region, scroll = true) {
  selected = region;
  for (const entry of ui.details.querySelectorAll("[data-region]")) {
    entry.setAttribute("aria-pressed", String(entry.dataset.region === region));
  }
  const selectedBox = current?.regions[region]?.box;
  if (!selectedBox) {
    ui.selection.hidden = true;
    ui.caption.textContent = "Выберите запись в карточке, чтобы увидеть её на листе.";
    return;
  }
  const [width, height] = current.size;
  const [left, top, right, bottom] = selectedBox;
  const percent = (value, total) => `${100 * value / total}%`;
  Object.assign(ui.selection.style, {
    left: percent(left, width), top: percent(top, height),
    width: percent(right - left, width), height: percent(bottom - top, height),
  });
  ui.selection.hidden = false;
  const value = ui.details.querySelector('[aria-pressed="true"] .record-value');
  ui.caption.textContent = value ? `Выделено на чертеже · ${value.textContent}` : "Выделена область на чертеже.";
  if (scroll) {
    const a = ui.viewport.getBoundingClientRect();
    const b = ui.selection.getBoundingClientRect();
    if (b.left < a.left || b.right > a.right || b.top < a.top || b.bottom > a.bottom) {
      ui.viewport.scrollBy({
        left: b.left + b.width / 2 - a.left - a.width / 2,
        top: b.top + b.height / 2 - a.top - a.height / 2,
      });
    }
  }
}

function setZoom(value) {
  zoom = Math.max(100, Math.min(300, value));
  ui.sheet.style.width = `${zoom}%`;
  ui.zoomReset.textContent = `${zoom}%`;
  ui.zoomIn.disabled = !current || zoom === 300;
  ui.zoomOut.disabled = !current || zoom === 100;
}

async function upload(file) {
  if (!file || isBusy) return;
  if (!["image/png", "image/jpeg"].includes(file.type)) {
    notice("Поддерживаются PNG и JPEG. PDF можно сначала экспортировать в изображение.", true);
    return;
  }
  if (file.size > 16 * 1024 * 1024) {
    notice("Размер файла превышает 16 МБ.", true);
    return;
  }
  setBusy(true);
  notice("YOLO ищет области, Qwen читает подписи. Анализ может занять несколько минут.");
  try {
    const result = await json("./api/analyze", {
      method: "POST", headers: { "Content-Type": file.type }, body: file,
    });
    show(result, file.name);
    notice("Черновая карточка готова.");
  } catch (error) {
    notice(error.message, true);
  } finally {
    setBusy(false);
    ui.upload.value = "";
  }
}

function download() {
  if (!current) return;
  const { image, ...payload } = current;
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = node("a");
  link.href = url;
  link.download = `${current.filename.replace(/\.[^.]+$/, "")}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

for (const [index, button] of tabs.entries()) {
  button.addEventListener("click", () => setTab(button.dataset.tab));
  button.addEventListener("keydown", (event) => {
    const directions = { ArrowLeft: -1, ArrowRight: 1 };
    if (!(event.key in directions)) return;
    event.preventDefault();
    const next = (index + directions[event.key] + tabs.length) % tabs.length;
    setTab(tabs[next].dataset.tab, true);
  });
}
ui.uploadButton.addEventListener("click", () => ui.upload.click());
ui.upload.addEventListener("change", () => upload(ui.upload.files[0]));
ui.demoButton.addEventListener("click", loadDemo);
ui.zoomOut.addEventListener("click", () => setZoom(zoom - 25));
ui.zoomIn.addEventListener("click", () => setZoom(zoom + 25));
ui.zoomReset.addEventListener("click", () => setZoom(100));
ui.download.addEventListener("click", download);
setZoom(100);
loadDemo();
json("./api/status").then((status) => {
  ui.connection.dataset.online = String(status.available);
  ui.connection.textContent = status.available ? "Анализ доступен" : "Сервер без ключа или весов";
}).catch(() => {
  ui.connection.textContent = "Режим демонстрации";
});
