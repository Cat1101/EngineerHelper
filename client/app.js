import { historyPanel, queuePanel, workPanel } from "./work.js";
import { api, session, senior } from "./api.js";
import { applyEdit, dimensionDescription, editorFields, GEAR_FIELDS, processChanges, RECORD_GROUPS, TITLE_FIELDS } from "./card-editor.js";
import { readDraft, saveDraft } from "./draft.js";
import { operationForm, operationSummary } from "./operation.js";
import { plantLookup } from "./plant-resources.js";
import { processPanel } from "./process-draft.js";
import { engineerRoute } from "./process-editor.js";
import { calculationLabel, metricText, timeInputs } from "./process-time.js";
import { evidenceLines, parameterLines, standardPanel } from "./route-standard.js";
import { distinctRefs, engineeringText, engineerView, requirementView } from "./engineer-view.js";
import { inspector, related, routeTable, surfaceRefs } from "./route-workspace.js";

const byId = (id) => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role="tab"]')];
const ui = {
  worksDialog: byId("works-dialog"),
  worksPanel: byId("works-panel"),
  workControls: byId("work-controls"),
  shareWork: byId("share-work"),
  localButton: byId("local-button"),
  name: byId("drawing-name"),
  meta: byId("drawing-meta"),
  connection: byId("connection"),
  upload: byId("upload"),
  uploadButton: byId("upload-button"),
  pdfPageForm: byId("pdf-page-form"),
  pdfPage: byId("pdf-page"),
  workspace: byId("workspace"),
  notice: byId("notice"),
  fileName: byId("file-name"),
  sheet: byId("sheet"),
  image: byId("sheet-image"),
  selection: byId("selection"),
  caption: byId("sheet-caption"),
  viewport: byId("viewport"),
  stamp: byId("stamp"),
  check: byId("stock-check"),
  cardStatus: byId("card-status"),
  fallbackActions: byId("fallback-actions"),
  retryAnalysis: byId("retry-analysis"),
  manualCard: byId("manual-card"),
  cardTabs: byId("card-tabs"),
  cardActions: byId("card-actions"),
  attachPdf: byId("attach-pdf"),
  originalPdf: byId("original-pdf"),
  reviewNotice: byId("review-notice"),
  details: byId("details"),
  resume: byId("resume"),
  undo: byId("undo"),
  editor: byId("card-editor"),
  editorTitle: byId("editor-title"),
  editorFields: byId("editor-fields"),
  editorOriginal: byId("editor-original"),
  editorError: byId("editor-error"),
  editorSave: byId("editor-save"),
  editorCancel: byId("editor-cancel"),
  editorLocation: byId("editor-location"),
  editorDelete: byId("editor-delete"),
  printReport: byId("print-report"),
  zoomIn: byId("zoom-in"),
  zoomOut: byId("zoom-out"),
  zoomReset: byId("zoom-reset"),
};

let workState = null;
let workPending = false;
let workEngineers = [];
let workFilter = "";
let queueData = null;
let sourceFile = null;
let current = null;
let activeTab = "dimensions";
let selected = null;
let zoom = 100;
let isBusy = false;
let previewUrl = null;
let previous = null;
let edit = null;
let savingEdit = false;
let pdfFile = null;
let pdfReviewPending = false;
let pendingSheet = null;
const plantRequests = new WeakSet();
const processRequests = new WeakSet();
const processErrors = new WeakMap();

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

function reviewNotice(text = "") {
  ui.reviewNotice.textContent = text;
  ui.reviewNotice.hidden = !text;
}

function action(label, run, className = "button small") {
  const button = node("button", className, label);
  button.type = "button";
  button.addEventListener("click", run);
  return button;
}

const localWrites = new WeakMap();
let savedSnapshot = "";

function hasPendingChanges() {
  if (!session) return false;
  if (workState?.unsaved || savingEdit || localWrites.has(current)) return true;
  if (edit && (edit.box || JSON.stringify([...new FormData(ui.editor)]) !== edit.initial)) return true;
  const report = byId("report-note");
  if (report && current && report.value.trim() !== current.review_state.note) return true;
  if (ui.workControls.querySelector(".work-return textarea")?.value.trim()) return true;
  if ([...document.querySelectorAll(".decision-field textarea")].some(input =>
    input.value.trim() !== input.defaultValue.trim())) return true;
  return [...document.querySelectorAll("dialog[open]")].some(dialog => dialog.hasChanges?.());
}

window.addEventListener("beforeunload", event => {
  if (!hasPendingChanges()) return;
  event.preventDefault();
  event.returnValue = true;
});

async function persistDraft() {
  if (workState) {
    if (!canEdit()) return false;
    workState.unsaved = savedSnapshot !== JSON.stringify(draftSnapshot());
    renderWork();
    return true;
  }
  const drawing = current;
  const write = {};
  localWrites.set(drawing, write);
  byId("saved").textContent = "Сохранение…";
  try {
    await saveDraft(drawing);
    if (localWrites.get(drawing) !== write) return true;
    localWrites.delete(drawing);
    if (drawing === current) byId("saved").textContent = "Сохранено локально";
    return true;
  } catch {
    if (drawing !== current || localWrites.get(drawing) !== write) return false;
    byId("saved").textContent = "Не сохранено";
    reviewNotice("Браузер не сохранил черновик. Скачайте карточку во вкладке «Отчёт».");
    return false;
  }
}

function setBusy(value) {
  isBusy = value;
  ui.uploadButton.disabled = value;
  for (const control of ui.pdfPageForm.elements) control.disabled = value;
  ui.retryAnalysis.disabled = value;
  ui.manualCard.disabled = value;
  ui.uploadButton.textContent = value ? "Идёт анализ…" : "Открыть чертёж";
}

async function json(url, options) {
  const response = await api(url, options);
  const type = response.headers.get("Content-Type") || "";
  if (!type.includes("application/json")) {
    throw new Error("Сервер анализа недоступен.");
  }
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error || `Ошибка ${response.status}`), { status: response.status });
  return result;
}

function workRestriction() {
  if (!workState) return "";
  const { work, conflict, viewed_version: viewed } = workState;
  if (conflict || viewed !== work.version) return "Открыта старая версия. Нажмите «Открыть актуальное состояние».";
  if (work.status === "approved") return "Версия утверждена. Для изменений создайте новую работу.";
  if (work.status === "in_review") return work.actions.includes("approve")
    ? "Версия на проверке. Для правок верните её исполнителю."
    : "Версия на проверке. Дождитесь решения старшего технолога.";
  if (!canEdit()) return work.actions.includes("assign")
    ? "Правки и отправка доступны исполнителю. Назначьте исполнителя."
    : "Правки и отправка доступны исполнителю. Запросите назначение у старшего технолога.";
  return "";
}

function canEdit() {
  return !workState || (!workState.conflict && workState.viewed_version === workState.work.version
    && workState.work.actions.includes("save"));
}

function draftSnapshot() {
  const { image, filename, ...snapshot } = current;
  return snapshot;
}

function workPost(path, fields, headers = {}) {
  return json(path, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(fields) });
}

function sharedPath(action = "") {
  return `/api/work/${workState.work.id}${action ? `/${action}` : ""}`;
}

function canLeaveDrawing() {
  if (edit || workPending || savingEdit || isBusy || pdfReviewPending || processRequests.has(current)) return false;
  return !workState?.unsaved || confirm("Оставить несохранённые изменения и открыть другую версию?");
}

function clearDrawing() {
  closeEditor(false);
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  current = null;
  previous = null;
  pdfFile = null;
  sourceFile = null;
  pendingSheet = null;
  selected = null;
  ui.image.removeAttribute("src");
  ui.workspace.hidden = true;
  ui.pdfPageForm.hidden = true;
  ui.workControls.hidden = true;
  ui.workControls.replaceChildren();
  ui.printReport.hidden = true;
  ui.printReport.replaceChildren();
  clearWorkspace();
  ui.details.replaceChildren();
  delete ui.workspace.dataset.tab;
  activeTab = "dimensions";
  for (const id of ["saved", "variant-name", "pick", "page-state"]) byId(id).textContent = "";
  ui.viewport.scrollTo(0, 0);
  ui.cardTabs.hidden = true;
  reviewNotice();
}

function showLocal() {
  if (!canLeaveDrawing() || !session?.roles.length) return;
  clearDrawing();
  workState = null;
  queueData = null;
  ui.worksPanel.replaceChildren();

  ui.localButton.hidden = true;
  ui.uploadButton.hidden = false;
  ui.shareWork.hidden = true;
  ui.name.textContent = "Рабочее место технолога";
  ui.meta.textContent = "";
  ui.meta.hidden = false;
  notice();
  readDraft().then((draft) => {
    if (!workState && !queueData && !current && !isBusy) ui.resume.hidden = !draft;
  }).catch(() => {});
}

async function showQueue(imported = null) {
  if (workPending || savingEdit || isBusy) return;
  if (edit) return notice("Завершите правку карточки.", true);
  byId("works-error").hidden = true;
  if (!ui.worksDialog.open) ui.worksDialog.showModal();
  queueData = { imported, works: [], engineers: null, filter: workFilter, message: "Загружаю работы…", pending: true };
  renderQueue();
  const owner = session;
  const load = queueData;
  try {
    const [results, roster] = await Promise.all([
      json(`/api/work?${new URLSearchParams({ status: workFilter })}`),
      owner.roles.includes("senior_engineer") ? json("/api/work/engineers") : Promise.resolve(null),
    ]);
    if (load !== queueData || owner !== session) return;
    workEngineers = roster?.engineers || [];
    Object.assign(load, { works: results.works, engineers: roster?.engineers,
      message: roster && !workEngineers.length ? "Инженер появится в списке после первого входа." : "", pending: false });
  } catch (error) {
    if (load !== queueData || owner !== session) return;
    Object.assign(load, { message: error.message, pending: false });
  }
  renderQueue();
}

function renderQueue() {
  ui.worksPanel.replaceChildren(queuePanel(queueData, {
    filter: (status) => { workFilter = status; showQueue(queueData.imported); },
    open: openWork,
    create: createWork,
  }));
}

async function createWork(data) {
  if (workPending || !queueData || !session) return;
  const imported = queueData.imported;
  const chosen = data.get("file");
  const file = chosen?.size ? chosen : imported?.file;
  const type = file && uploadType(file);
  if (!file || !type || file.size > 16 * 1024 * 1024) {
    workError("Выберите PDF, PNG или JPEG размером до 16 МБ.");
    return;
  }
  data.set("file", file.type === type ? file : file.slice(0, file.size, type), file.name);
  if (imported) data.set("snapshot", JSON.stringify(imported.snapshot));
  workPending = true;
  ui.worksDialog.querySelector("button").disabled = true;
  ui.worksPanel.inert = true;
  notice();
  let created;
  try {
    ({ work: created } = await json("/api/work", { method: "POST", body: data }));
  } catch (error) {
    workError(error.message);
  } finally {
    workPending = false;
    ui.worksDialog.querySelector("button").disabled = false;
    ui.worksPanel.inert = false;
  }
  if (created) await openWork(created.id);
}

async function openWork(id, version, reference) {
  if (!canLeaveDrawing() || !session) return;
  workPending = true;
  ui.worksDialog.querySelector("button").disabled = true;
  ui.worksPanel.inert = true;
  ui.workspace.inert = true;
  ui.workControls.inert = true;
  const previousTab = reference ? "process" : workState ? activeTab : "dimensions";
  try {
    const state = await json(`/api/work/${id}${version ? `?version=${version}` : ""}`);
    clearDrawing();
    queueData = null;
    workState = state;
    const { snapshot, work } = state;
    if (reference?.variant) snapshot.process_variant = reference.variant;
    ui.worksPanel.replaceChildren();
    ui.uploadButton.hidden = true;
    ui.resume.hidden = true;
    ui.shareWork.hidden = true;
    ui.localButton.hidden = false;
    ui.worksDialog.close();
    notice();
    show(snapshot, work.filename);
    savedSnapshot = JSON.stringify(draftSnapshot());
    if (previousTab !== "dimensions") setTab(previousTab);
    if (reference) followReference(reference);
  } catch (error) {
    workError(error.message);
  } finally {
    workPending = false;
    ui.worksDialog.querySelector("button").disabled = false;
    ui.worksPanel.inert = false;
    ui.workspace.inert = false;
    ui.workControls.inert = false;
    renderWork();
  }
}

function followReference(reference) {
  if (!reference.jumpToOperation) return selectRegion(reference.region);
  const op = activeProcess(current).draft?.operations.find(item => item.number === reference.operation);
  if (op) chooseOperation(op);
  else notice("Операция отсутствует. Откройте исходную версию в истории.", true);
}

function showWorkReference(reference) {
  if (reference.version === workState.viewed_version && (!reference.variant || reference.variant === current.process_variant)) {
    ui.worksDialog.close();
    setTab("process");
    followReference(reference);
  } else {
    openWork(workState.work.id, reference.version, reference);
  }
}

function staleRouteName(drawing) {
  const outdated = (draft, stale) => draft && (stale || draft.stale ||
    draft.status === "stale" || draft.decisions_pending);
  if (outdated(drawing?.process_draft, drawing.process_stale)) return "Маршрут";
  for (const [id, run] of Object.entries(drawing?.process_runs || {})) {
    if (outdated(run.draft, run.stale)) {
      return drawing.process_variants?.find(item => item.id === id)?.name || "Маршрут исполнения";
    }
  }
  return "";
}

function renderWork() {
  if (!workState) return;
  byId("saved").textContent = workState.conflict ? "Конфликт версий" :
    workState.unsaved ? "Есть правки" : "На сервере · версия " + workState.viewed_version;
  const lastComment = ui.workControls.querySelector('textarea[name="comment"]')?.value;
  const returnOpen = ui.workControls.querySelector(".work-return")?.open;
  const lastOperation = ui.workControls.querySelector(".work-return select");
  const card = current?.card;
  const canAnalyze = canEdit() && workState.work.version === 1 && current?.manual
    && !card.dimensions.length && !card.requirements.length;
  ui.workControls.hidden = false;
  const selectedBox = current?.regions[selected]?.box || (current && activeProcess(current).draft?.evidence?.[selected]?.box);
  ui.workControls.replaceChildren(workPanel(workState, {
    staleRoute: current && staleRouteName(current),
    operations: current && activeProcess(current).draft?.operations,
    engineers: workEngineers, pending: workPending || processRequests.has(current),
    reason: processRequests.has(current) ? "Дождитесь окончания сборки маршрута."
      : workPending ? "Дождитесь ответа сервера."
      : workRestriction() || (workState.unsaved ? "Перед отправкой сохраните версию." : ""),
    selected: selectedBox ? selected : null, canAnalyze,
  }, {
    latest: () => openWork(workState.work.id),
    change: changeWork,
    reference: showWorkReference,
    analyze: analyzeSharedWork,
    save: () => changeWork("save", { snapshot: draftSnapshot() }),
  }));
  const history = action("История", () => {
    byId("works-error").hidden = true;
    ui.worksPanel.replaceChildren(node("h2", "", "История работы"), historyPanel(workState.history, {
      version: version => openWork(workState.work.id, version), reference: showWorkReference,
    }));
    ui.worksDialog.showModal();
  });
  ui.workControls.querySelector(".work-title").append(history);
  const returnForm = ui.workControls.querySelector(".work-return");
  const operation = returnForm?.querySelector("select");
  if (operation) {
    operation.dataset.variant = current.process_variant || "";
    if (lastOperation?.dataset.variant === operation.dataset.variant) operation.value = lastOperation.value;
  }
  if (returnForm && returnOpen) {
    returnForm.open = true;
    returnForm.querySelector("textarea").value = lastComment || "";
  }
}

async function changeWork(action, fields = {}) {
  if (!workState || workPending || workState.conflict || !session) return false;
  if (edit || savingEdit || processRequests.has(current) || pdfReviewPending) {
    notice("Завершите правку карточки перед сменой версии.", true);
    return false;
  }
  if (action !== "save" && workState.unsaved) return false;
  const savedContent = action === "save" ? JSON.stringify(fields.snapshot) : "";
  workPending = true;
  ui.workspace.inert = true;
  ui.workControls.inert = true;
  try {
    const variant = action === "return" ? current.process_variant : undefined;
    const data = await workPost(sharedPath(action), { ...fields, variant, revision: workState.work.revision });
    Object.assign(workState, data, { viewed_version: data.work.version });
    if (action === "save") {
      savedSnapshot = savedContent;
      workState.unsaved = savedContent !== JSON.stringify(draftSnapshot());
    }
    if (action !== "save") {
      previous = null;
      closeEditor(false);
    }
    if (current) renderCardHeader();
    if (action !== "save") renderDetails();
    notice(action === "save" ? `Сохранена версия ${data.work.version}.` : "Работа обновлена.");
    return true;
  } catch (error) {
    if (error.status === 409 || error.status === 403) {
      workState.conflict = true;
      closeEditor(false);
      renderCardHeader();
      renderDetails();
    }
    workError(error.message);
    return false;
  } finally {
    workPending = false;
    ui.workspace.inert = false;
    ui.workControls.inert = false;
    renderWork();
  }
}

async function analyzeSharedWork() {
  if (!canEdit() || workPending) return;
  const state = workState;
  workPending = true;
  ui.workspace.inert = true;
  renderWork();
  notice("Сервер обрабатывает лист…");
  let recognized;
  try {
    recognized = await workPost(sharedPath("analyze"), { revision: state.work.revision });
  } catch (error) {
    workError(error.message);
  } finally {
    workPending = false;
    ui.workspace.inert = false;
    renderWork();
  }
  if (recognized && state === workState) {
    show({ ...current, ...recognized, manual: false }, state.work.filename);
    await persistDraft();
  }
}

function workError(message) {
  if (!ui.worksDialog.open) return notice(message, true);
  byId("works-error").textContent = message;
  byId("works-error").hidden = false;
}

ui.worksDialog.addEventListener("close", () => { queueData = null; });
ui.worksDialog.addEventListener("cancel", event => { if (workPending) event.preventDefault(); });
byId("works-button").onclick = () => {
  workFilter = "";
  showQueue();
};
byId("review-queue").hidden = !senior;
byId("review-queue").onclick = () => {
  workFilter = "in_review";
  showQueue();
};
ui.localButton.onclick = showLocal;
ui.shareWork.onclick = () => {
  if (!current || workState) return;
  saveReportNote();
  workFilter = "";
  showQueue({ title: current.card.title.name?.raw || current.filename,
    page: current.source?.page || 1, file: pdfFile || sourceFile, snapshot: draftSnapshot() });
};

function stockLabel(stock) {
  if (!stock?.raw) return "";
  const forms = { round: "Круг", sheet: "Лист", strip: "Полоса", casting: "Отливка" };
  const form = forms[stock.form];
  const label = !form || stock.raw.toLowerCase().startsWith(form.toLowerCase())
    ? stock.raw : `${form} ${stock.raw}`;
  return stock.cast_mass_kg ? `${label} · ${stock.cast_mass_kg} кг` : label;
}

function showPreview(file, isPdf) {
  clearWorkspace();
  ui.shareWork.hidden = true;
  for (const id of ["saved", "variant-name", "pick", "page-state"]) byId(id).textContent = "";
  delete ui.workspace.dataset.tab;
  byId("focus-region").disabled = true;
  byId("passport").open = false;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = isPdf ? null : URL.createObjectURL(file);
  current = null;
  previous = null;
  closeEditor(false);
  reviewNotice();
  ui.resume.hidden = true;
  ui.printReport.hidden = true;
  selected = null;
  ui.image.hidden = isPdf;
  if (previewUrl) ui.image.src = previewUrl;
  else ui.image.removeAttribute("src");
  ui.name.textContent = file.name;
  ui.meta.hidden = true;
  ui.fileName.textContent = file.name;
  ui.selection.hidden = true;
  ui.caption.hidden = true;
  ui.stamp.hidden = true;
  ui.check.hidden = true;
  ui.cardActions.hidden = true;
  ui.fallbackActions.hidden = true;
  ui.cardTabs.hidden = true;
  ui.details.hidden = true;
  ui.cardStatus.textContent = isPdf ? "Открываю страницу PDF…"
    : "YOLO ищет области, Qwen читает подписи. Анализ может занять несколько минут.";
  ui.cardStatus.dataset.error = "false";
  ui.cardStatus.hidden = false;
  ui.workspace.hidden = false;
  ui.viewport.scrollTo(0, 0);
  setZoom(100);
}

function show(result, filename) {
  byId("page-state").textContent = "Лист " + (result.source?.page || 1);
  current = { review_state: { checked: false, note: "" }, ...result, filename };
  ui.fileName.textContent = filename;
  ui.workspace.hidden = false;
  ui.resume.hidden = true;
  ui.image.src = result.image;
  ui.image.hidden = false;
  if (result.source?.page) {
    ui.fileName.textContent = `${filename} · стр. ${result.source.page}`;
  }
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  ui.cardStatus.hidden = true;
  ui.fallbackActions.hidden = true;
  ui.cardActions.hidden = false;
  ui.caption.hidden = false;
  ui.cardTabs.hidden = false;
  ui.details.hidden = false;
  setZoom(100);
  renderCardHeader();
  setTab("dimensions");
  selectRegion(null, false);
  if (current.pdf_text && (!current.process_variants || (workState && !current.pdf_text.requirements))) {
    loadProcessVariants(current);
  }
}

function renderCardHeader() {
  const { card, filename, model } = current;
  const { title } = card;
  const type = { part_drawing: "Чертёж детали", assembly_drawing: "Сборочный чертёж" };
  ui.name.textContent = title.name?.raw || filename;
  ui.meta.textContent = [type[card.document_type] || "Чертёж", title.designation?.raw,
    model || (current.pdf_text ? "Текстовый слой PDF"
      : current.manual ? "Карточка заполнена вручную" : "")]
    .filter(Boolean).join(" · ");
  ui.meta.hidden = false;
  ui.attachPdf.hidden = !current.pdf_text || Boolean(pdfFile || workState);
  ui.shareWork.hidden = Boolean(workState);
  ui.undo.hidden = !canEdit();
  byId("edit-stamp").hidden = !canEdit();
  ui.undo.disabled = !previous;
  renderStamp();
  renderCheck();
}

function renderStamp() {
  const { title, stock } = current.card;
  const fields = [
    ["Материал", [title.material_grade?.raw, title.material_standard?.raw].filter(Boolean).join(" "), title.material_grade?.region || title.material_standard?.region, [title.material_grade, title.material_standard]],
    ["Заготовка", stockLabel(stock), stock?.region, [stock]],
    ["Масштаб", title.scale?.raw, title.scale?.region, [title.scale]],
    ["Масса", title.mass?.raw, title.mass?.region, [title.mass]],
  ];
  ui.stamp.replaceChildren();
  for (const [label, raw, region, sources] of fields) {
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
    if (sources.some((item) => item?.source === "engineer")) value.append(manualLabel());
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
  if (check?.source) {
    const { source, minimum_kg: minimum, maximum_kg: maximum } = check;
    ui.check.append(node("span", "record-extra",
      `${source.shop} · ${minimum}–${maximum} кг · ${source.document}, стр. ${source.page}`));
  }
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

function manualLabel() {
  return node("span", "manual-label", "Вручную");
}

function resourceLine(parent, heading, detail) {
  const entry = node("div", "resource-entry");
  entry.append(node("strong", "", heading), node("p", "record-extra", detail));
  parent.append(entry);
}

function showResources(panel, result) {
  panel.replaceChildren(node("h4", "", "Кандидаты из каталогов"));
  const { thread, machines, tools, sources_loaded: sources, checks } = result;
  const count = thread.count ? `Повторов по подписи — ${thread.count}.` : "Уточните количество отверстий.";
  panel.append(node("p", "", `${count} Сверьте исполнение и выноску на листе.`));
  if (!sources.machines) {
    panel.append(node("p", "", "Каталог оборудования не подключён."));
  } else if (!machines.length) {
    panel.append(node("p", "", "В каталоге нет кандидатов для сверления."));
  }
  for (const machine of machines) {
    resourceLine(panel, `${machine.model} · ${machine.shop}`,
      `${machine.source.document}, стр. ${machine.source.page}. ${machine.evidence} Проверьте установ и возможности модели.`);
  }
  if (!sources.tools) {
    panel.append(node("p", "", "Складская ведомость не подключена."));
  } else if (!tools.length) {
    panel.append(node("p", "", "Метчики с такими параметрами в ведомости не найдены."));
  }
  for (const tool of tools) {
    const source = tool.source;
    const type = tool.forming ? "Бесстружечное исполнение. " : "";
    resourceLine(panel, tool.name,
      `${type}Остаток на ${source.date} — ${tool.quantity} ${tool.unit}. ` +
      `${source.document}, лист «${source.sheet}», строка ${source.row}. Проверьте ${tool.checks.join(", ").toLowerCase()}.`);
  }
  const list = node("ul");
  list.append(...checks.map((check) => node("li", "", check)));
  panel.append(node("h4", "", "Вопросы к операции"), list);
}

function resourceLookup(container, item, index) {
  const panel = node("div", "resource-results");
  panel.setAttribute("aria-live", "polite");
  const button = action("Подобрать ресурсы", async () => {
    const drawing = current;
    const dimension = { raw: item.raw, feature: item.feature, region: item.region };
    if (item.region) selectRegion(item.region);
    button.disabled = true;
    panel.replaceChildren(node("p", "", "Идёт поиск в каталогах…"));
    try {
      const result = await json("./api/operation-resources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dimension }),
      });
      if (current !== drawing || !panel.isConnected) return;
      showResources(panel, result);
      const saved = drawing.operation;
      const sameSignature = saved?.index === index && saved.dimension.raw === dimension.raw
        && saved.dimension.region === dimension.region;
      panel.append(operationForm(result, sameSignature ? saved : null, async (fields) => {
        const operation = await json("./api/operation-draft", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dimension, fields }),
        });
        if (current !== drawing || !panel.isConnected) return;
        const history = drawing.operation_history || [];
        drawing.operation_history = saved ? [...history, saved] : history;
        drawing.operation = { ...operation, index, saved_at: new Date().toISOString() };
        drawing.operation_stale = false;
        renderDetails();
        ui.details.querySelector(".operation-summary button")?.focus();
        await persistDraft();
      }));
    } catch (error) {
      panel.replaceChildren(node("p", "", error.message));
    } finally {
      button.disabled = false;
    }
  });
  container.append(button, panel);
}

const recordQueries = new WeakMap();

function recordSearch() {
  const records = [...ui.details.querySelectorAll(".editable-record")];
  if (!records.length) return;
  const drawing = current;
  const tab = activeTab;
  const queries = recordQueries.get(drawing) || {};
  recordQueries.set(drawing, queries);
  const bar = node("div", "record-search");
  const input = node("input");
  input.type = "search";
  input.placeholder = tab === "dimensions" ? "Найти размер или допуск" : "Найти требование или обозначение";
  input.setAttribute("aria-label", input.placeholder);
  input.value = queries[tab] || "";
  const count = node("span");
  count.setAttribute("role", "status");
  const empty = node("p", "empty", "Совпадений нет. Измените запрос или очистите поиск.");
  const normalize = text => text.toLowerCase().replace(/[⌀ø]/g, "ø").replace(/м(?=\s*\d)/g, "m")
    .replace(/(\d)\.(?=\d)/g, "$1,").replace(/\s+/g, "");
  const values = records.map(record => normalize(record.querySelector(".record").textContent));
  function filter() {
    const query = normalize(input.value);
    queries[tab] = input.value;
    let matches = 0;
    records.forEach((record, i) => {
      record.hidden = !values[i].includes(query);
      if (!record.hidden) matches++;
    });
    for (const group of ui.details.querySelectorAll(".record-group")) {
      const visible = group.querySelectorAll(".editable-record:not([hidden])").length;
      group.hidden = Boolean(query) && !visible;
      group.querySelector(".group-count").textContent = " · " + visible;
    }
    count.textContent = matches + " из " + records.length;
    empty.hidden = matches > 0;
  }
  input.oninput = filter;
  input.onkeydown = event => {
    if (event.key === "Escape" && input.value) {
      event.preventDefault();
      event.stopPropagation();
      input.value = "";
      filter();
    }
    if (event.key === "Enter") {
      const first = ui.details.querySelector(".editable-record:not([hidden]) button.record");
      first?.click();
      first?.focus();
    }
  };
  bar.append(input, count);
  ui.details.prepend(bar, empty);
  filter();
}

function routeRequirements() {
  const run = activeProcess(current);
  if (run.stale || run.draft?.status === "stale" || !run.draft?.surfaces?.length) return;
  const draft = displayDraft(current);
  const refs = draft.surfaces.flatMap(surface => surface.requirement_refs || []);
  const keys = distinctRefs(refs, draft.evidence).filter(key => draft.evidence[key]?.label);
  if (!keys.length) return;
  const group = node("section", "record-group route-requirements");
  const header = node("h3", "group-title", "Требования из маршрута");
  header.append(node("span", "group-count", " · " + keys.length));
  group.append(header, node("p", "record-hint", "Здесь только требования, связанные с поверхностями. Полный текст сверяйте по чертежу."));
  for (const key of keys) {
    const item = draft.evidence[key];
    const wrapper = node("div", "editable-record");
    const record = node(item.box ? "button" : "div", "record single");
    record.append(node("span", "record-value", item.label));
    if (item.box) {
      record.type = "button";
      record.dataset.region = key;
      record.setAttribute("aria-pressed", String(selected === key));
      record.onclick = () => locate(key);
    }
    wrapper.append(record);
    group.append(wrapper);
  }
  ui.details.append(group);
}

function editableGroup(section) {
  const [title, , addLabel] = RECORD_GROUPS[section];
  const records = current.card[section] || [];
  const group = node("section", "record-group");
  const header = node("div", "group-header");
  const heading = node("h3", "group-title", title);
  heading.append(node("span", "group-count", " · " + records.length));
  header.append(heading);
  if (canEdit()) header.append(action(addLabel, (event) => openEditor(section, null, event.currentTarget)));
  ui.details.append(group);
  group.append(header);
  if (!records.length) group.append(node("p", "empty", "В карточке нет записей. Сверьте с чертежом."));
  const unbound = item => item.source === "pdf_text" &&
    item.feature === "Привязку к элементу нужно проверить по выноске.";
  if (records.some(unbound)) {
    group.append(node("p", "record-hint", "Выберите подпись, чтобы найти её на листе. Сверьте текст и привязку к элементу."));
  }
  for (const [index, item] of records.entries()) {
    const wrapper = node("div", "editable-record");
    const association = item.pdf_association;
    const proposal = association?.status === "linked"
      ? ["Привязка Qwen", association.view, association.feature, association.evidence].filter(Boolean).join(" · ")
      : association?.status === "excluded" ? "Qwen предлагает исключить запись после сверки."
      : association ? "Qwen оставила привязку на сверку." : "";
    const reading = association?.visual_reading ? `Чтение Qwen · ${association.visual_reading}` : "";
    const description = dimensionDescription(unbound(item) ? { ...item, feature: "" } : item);
    const detail = [description, proposal, reading, ...(association?.questions || [])]
      .filter(Boolean).join("\n");
    const record = row(item.raw || "Надпись не прочитана", engineeringText(detail), item.region, true);
    if (item.source === "engineer") record.querySelector(".record-value").append(manualLabel());
    if (item.text_status === "needs_review") {
      record.querySelector(".record-value").append(node("span", "manual-label", "Сверить текст"));
    }
    const button = action("Править", (event) => openEditor(section, index, event.currentTarget), "record-edit");
    button.setAttribute("aria-label", "Править " + (item.raw || "запись"));
    const buttons = node("div", "record-actions");
    if (canEdit()) buttons.append(button);
    if (canEdit() && item.source === "pdf_text" && current.pdf_text && (pdfFile || workState)) {
      const review = action("Сверить Qwen", () => verifyPdfDimensions([item.region]), "record-edit");
      review.setAttribute("aria-label", "Сверить Qwen " + (item.raw || "запись"));
      review.disabled = pdfReviewPending;
      buttons.append(review);
    }
    wrapper.append(record, buttons);
    group.append(wrapper);
  }
}

async function verifyPdfDimensions(regions) {
  if (!canEdit() || (!pdfFile && !workState) || !current?.pdf_text || pdfReviewPending || savingEdit) return;
  const drawing = current;
  const query = new URLSearchParams({ page: drawing.source.page });
  for (const region of regions) query.append("region", region);
  if (regions.length === 1) selectRegion(regions[0]);
  pdfReviewPending = true;
  reviewNotice("Qwen проверяет привязку по выноскам…");
  renderDetails();
  try {
    const response = workState ? await workPost(sharedPath("geometry"), { regions, revision: workState.work.revision }) : await json(`./api/pdf-geometry?${query}`, {
      method: "POST", headers: { "Content-Type": "application/pdf" }, body: pdfFile,
    });
    if (current !== drawing || response.source.sha256 !== drawing.source.sha256
      || response.source.page !== drawing.source.page) return;
    for (const item of drawing.card.dimensions) {
      if (item.source === "pdf_text" && response.associations[item.region]) {
        item.pdf_association = response.associations[item.region];
      }
    }
    drawing.pdf_geometry_model = response.model;
    reviewNotice(response.errors?.length
      ? "Часть выносок осталась на сверке из-за ошибки Qwen. Исходный текст PDF сохранён."
      : "Предложения Qwen добавлены. Исходный текст PDF сохранён.");
    await persistDraft();
  } catch (error) {
    if (current === drawing) reviewNotice(error.message);
  } finally {
    pdfReviewPending = false;
    renderDetails();
    if (current === drawing && regions.length === 1) selectRegion(regions[0], false);
  }
}

async function attachPdf(file) {
  if (!file || !current?.pdf_text || file.size > 16 * 1024 * 1024) return;
  const drawing = current;
  try {
    const bytes = await file.arrayBuffer();
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const hash = Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("");
    if (current !== drawing) return;
    if (hash !== drawing.source.sha256) {
      reviewNotice("Выбран другой PDF. Укажите исходный файл этой карточки.");
      return;
    }
    if (drawing.layout_issue === undefined || !drawing.pdf_text.requirements) {
      const preview = await json(`./api/preview?page=${drawing.source.page}`, {
        method: "POST", headers: { "Content-Type": "application/pdf" }, body: file,
      });
      if (current !== drawing) return;
      drawing.process_variants = preview.process_variants || [];
      if (preview.pdf_text) drawing.pdf_text = preview.pdf_text;
      drawing.layout_issue = preview.layout_issue || "";
      if (!drawing.process_variants.some(item => item.id === drawing.process_variant)) {
        drawing.process_variant = "";
      }
    }
    pdfFile = file;
    ui.pdfPage.value = drawing.source.page;
    ui.pdfPageForm.hidden = false;
    renderCardHeader();
    renderDetails();
    reviewNotice("Исходный PDF подключён. Можно сверять выноски.");
  } catch {
    if (current === drawing) reviewNotice("Не удалось прочитать исходный PDF.");
  }
}

function plantContext(drawing) {
  const { card } = drawing;
  const labels = card.dimensions.filter((item) => item.region === selected || item.source === "engineer"
    || item.pdf_association?.status === "linked" || /[MМ]\d/.test(item.raw));
  const dimensions = [...new Set(labels.map((item) => {
    const feature = item.pdf_association?.feature || item.feature;
    return [item.raw, feature, item.source === "engineer" ? "введено инженером" : "требует сверки"]
      .filter(Boolean).join(" · ");
  }))].slice(0, 14);
  return [
    [drawing.filename, `лист ${drawing.source?.page || 1}`, card.title.name?.raw].filter(Boolean).join(" · "),
    card.title.material?.raw && `Материал ${card.title.material.raw}`,
    card.stock?.raw && `Заготовка ${card.stock.raw}`,
    ...dimensions,
    ...card.operations.map((item) => item.reason).filter(Boolean).slice(0, 5),
  ].filter(Boolean).join("\n").slice(0, 1200);
}

async function findPlantResources(drawing, panel, question, useQwen) {
  if (plantRequests.has(drawing)) return null;
  plantRequests.add(drawing);
  try {
    const result = await json("./api/plant-resources", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, context: useQwen ? plantContext(drawing) : "", use_qwen: useQwen }),
    });
    if (drawing !== current) return null;
    drawing.plant_lookup = result;
    drawing.plant_lookup_stale = false;
    await persistDraft();
    return result;
  } finally {
    plantRequests.delete(drawing);
    if (drawing === current && activeTab === "equipment" && !panel.isConnected) renderDetails();
  }
}

const buildStates = new WeakMap();

function trackBuild(drawing) {
  const headers = { "X-Build-Id": crypto.randomUUID().replaceAll("-", "") };
  const started = performance.now();
  const state = { stage: "Отправка запроса", time: "0:00", headers };
  buildStates.set(drawing, state);
  let busy = false;
  function tick() {
    const seconds = Math.floor((performance.now() - started) / 1000);
    state.time = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    const target = ui.details.querySelector("[data-build-status]");
    if (drawing === current && target) target.textContent = state.stage + " · " + state.time;
  }
  const timer = setInterval(async () => {
    tick();
    if (busy) return;
    busy = true;
    try {
      const { stage } = await json("./api/process-progress", { headers });
      if (!state.done && stage) state.stage = stage;
    } catch {
      if (!state.done) state.stage = "Этап недоступен. Ожидаем ответ сервера";
    } finally {
      busy = false;
    }
  }, 1000);
  state.finish = failed => {
    clearInterval(timer);
    state.done = true;
    state.stage = failed ? "Ошибка сборки" : "Сборка завершена";
    tick();
  };
  return state;
}

async function buildProcess(drawing) {
  if (!canEdit() || (!pdfFile && !workState) || processRequests.has(drawing) || drawing !== current) return;
  const { page, sha256 } = drawing.source;
  const variant = drawing.process_variant;
  if (drawing.process_variants?.length && !variant) return;
  const previousDraft = activeProcess(drawing).draft;
  if (previousDraft && !confirm("Пересобрать маршрут? Будет отправлен платный запрос к Qwen. После сборки потребуется повторная сверка.")) return;
  processRequests.add(drawing);
  const build = trackBuild(drawing);
  if (workState) renderWork();
  processErrors.delete(drawing);
  renderDetails();
  try {
    const query = new URLSearchParams({ page });
    if (variant) query.set("variant", variant);
    let changes = processChanges(drawing);
    if (previousDraft?.decisions?.length || previousDraft?.edited) {
      changes ||= { sha256, page, records: [], removed: [] };
      changes.decisions = previousDraft.decisions;
      if (previousDraft.edited) changes.route = engineerRoute(previousDraft);
      changes.variant = variant || "";
    }
    let result;
    if (workState) {
      result = await workPost(sharedPath("process"), { variant, changes, revision: workState.work.revision }, build.headers);
    } else {
      const request = { method: "POST", body: pdfFile, headers: build.headers };
      if (changes) {
        request.body = new FormData();
        request.body.append("pdf", pdfFile);
        request.body.append("changes", JSON.stringify(changes));
      } else {
        request.headers["Content-Type"] = "application/pdf";
      }
      result = await json(`./api/process-draft?${query}`, request);
    }
    if (drawing !== current) return;
    if (result.source.sha256 !== sha256 || result.source.page !== page) {
      throw new Error("Черновик относится к другому листу. Подключите исходный PDF.");
    }
    if ((result.variant?.id || "") !== (variant || "")) {
      throw new Error("Ответ относится к другому исполнению. Повторите построение.");
    }
    if (previousDraft) {
      result.issue_comments = previousDraft.issue_comments || [];
      result.history = [...(previousDraft.history || []), {
        action: "Пересборка", author: result.model, at: new Date().toISOString(),
        note: "Сформирована новая версия. Требуется повторная сверка.",
      }];
      drawing.review_state.checked = false;
    }
    storeProcess(drawing, result);
    await persistDraft();
  } catch (error) {
    processErrors.set(drawing, error.message);
  } finally {
    build.finish(processErrors.has(drawing));
    processRequests.delete(drawing);
    if (workState) renderWork();
    if (drawing === current && activeTab === "process") renderDetails();
  }
}

function storeProcess(drawing, result, imported = false) {
  const variant = result.variant?.id;
  if (variant) {
    drawing.process_variant = variant;
    drawing.process_runs = {
      ...drawing.process_runs, [variant]: { draft: result, review: {}, stale: false, imported },
    };
  } else {
    drawing.process_draft = result;
    drawing.process_review = {};
    drawing.process_stale = false;
    drawing.process_imported = imported;
  }
}

async function openSavedRoute(file) {
  const drawing = current;
  if (!canEdit() || !file || !drawing?.pdf_text) return;
  try {
    const data = JSON.parse(await file.text());
    if (drawing !== current || processRequests.has(drawing)) return;
    const run = data.process_runs?.[data.process_variant];
    const draft = run?.draft || data.process_draft || data;
    if (draft.source?.sha256 !== drawing.source.sha256 || draft.source?.page !== drawing.source.page) {
      throw new Error("Маршрут относится к другому PDF или листу.");
    }
    const variants = drawing.process_variants;
    const id = draft.variant?.id;
    if (!variants || (variants.length ? !variants.some(v => v.id === id) : id)) {
      throw new Error("Проверьте исполнение чертежа и повторите загрузку.");
    }
    if (run?.stale || data.process_stale || draft.corrections || processChanges(drawing) || edit) {
      throw new Error("Для загрузки нужен исходный лист без правок и актуальный маршрут.");
    }
    if (id ? drawing.process_runs?.[id]?.draft : drawing.process_draft) {
      throw new Error("Для этого исполнения уже есть маршрут. Откройте исходный PDF отдельно.");
    }
    if (!draft.operations?.length || !draft.evidence || draft.status === "approved" || draft.approval || draft.approved || draft.localReview) {
      throw new Error("Выберите непустой черновой маршрут до согласования.");
    }
    // Validate compatibility with both views before mutating the working drawing.
    const preview = { ...drawing };
    storeProcess(preview, draft, true);
    renderProcess(preview);
    if (draft.standard?.modes) engineerView(draft);
    storeProcess(drawing, draft, true);
    drawing.review_state.checked = false;
    processErrors.delete(drawing);
    selectRegion(null, false);
    setTab("process");
    notice();
    await persistDraft();
  } catch (error) {
    notice(error instanceof TypeError || error instanceof SyntaxError
      ? "Откройте файл маршрута EngineerHelper в формате JSON." : error.message, true);
  }
}

async function loadProcessVariants(drawing) {
  const { page, sha256 } = drawing.source;
  try {
    const query = new URLSearchParams({ page, sha256 });
    const result = await json(workState ? sharedPath("variants") : `./api/process-variants?${query}`);
    if (drawing !== current) return;
    drawing.process_variants = result.variants;
    if (result.requirements) drawing.pdf_text.requirements = result.requirements;
    byId("open-route").hidden = !canEdit();
  } catch (error) {
    processErrors.set(drawing, error.message);
  } finally {
    if (drawing === current && activeTab === "process") renderDetails();
  }
}

function activeProcess(drawing) {
  if (drawing.pdf_text && !drawing.process_variants) return {};
  if (drawing.process_variants?.length) return drawing.process_runs?.[drawing.process_variant] || {};
  return { draft: drawing.process_draft, review: drawing.process_review, stale: drawing.process_stale,
    imported: drawing.process_imported };
}

function displayDraft(drawing) {
  const { draft, stale } = activeProcess(drawing);
  if (!draft || stale || draft.source?.sha256 !== drawing.source?.sha256 ||
      draft.source?.page !== drawing.source?.page) return draft;
  return requirementView(draft, drawing.pdf_text?.requirements?.[draft.variant?.id || ""]);
}

function withdrawStandard(draft) {
  if (!draft.standard) return;
  delete draft.standard;
  draft.operations = draft.operations.map(op => {
    const { calculation, explanation, ...current } = op;
    return calculation ? { ...current, previous_calculation: calculation } : current;
  });
}

function invalidateProcess(draft) {
  if (!draft) return draft;
  const { localReview, ...previousDraft } = draft;
  withdrawStandard(previousDraft);
  const history = [...(draft.history || [])];
  if (localReview) history.push({
    action: "Сверка снята", author: session.display_name,
    note: "Изменилась карточка детали. Требуется пересборка.",
    at: new Date().toISOString(),
  });
  return { ...previousDraft, status: "stale", history };
}

function staleProcessRuns(runs) {
  if (!runs) return runs;
  return Object.fromEntries(Object.entries(runs).map(([id, run]) => [
    id, { ...run, draft: invalidateProcess(run.draft), review: {}, stale: true },
  ]));
}

function renderProcess(drawing) {
  const hasText = Boolean(drawing.pdf_text && drawing.source?.format === "pdf");
  const variant = drawing.process_variants?.find((item) => item.id === drawing.process_variant);
  const run = activeProcess(drawing);
  function record(action, author, note) {
    const event = { action, author, note, at: new Date().toISOString() };
    (run.draft.history ||= []).push(event);
    return event;
  }
  function withdrawApproval(note) {
    if (!run.draft.localReview) return;
    record("Сверка снята", session.display_name, note);
    delete run.draft.localReview;
    run.draft.status = "draft";
  }
  const chooseVariant = Boolean(drawing.process_variants?.length && !variant);
  const blocked = workRestriction() || (processRequests.has(drawing) ? "Дождитесь окончания сборки маршрута."
    : run.stale ? "Карточка изменилась. Пересоберите маршрут по PDF."
    : run.draft?.decisions_pending ? "Есть новые решения. Нажмите «Пересобрать по PDF»."
    : "");
  return processPanel(displayDraft(drawing), run.review || {}, {
    build: buildStates.get(drawing),
    blocked,
    readOnly: !canEdit(),
    approvedWork: workState?.work.approved_version === workState?.viewed_version &&
      workState?.work.status === "approved" ? workState.work : null,
    available: canEdit() && hasText && Boolean(pdfFile || workState) && Boolean(drawing.process_variants) && !chooseVariant && !drawing.layout_issue,
    pending: processRequests.has(drawing),
    error: processErrors.get(drawing) || drawing.layout_issue,
    stale: Boolean(run.stale),
    unavailableMessage: drawing.layout_issue ? "" : chooseVariant ? "Выберите исполнение для построения маршрута."
      : hasText && !drawing.process_variants ? "Проверяем исполнения листа."
      : hasText ? "Для пересборки подключите исходный PDF."
      : "Для черновика откройте PDF чертежа с текстовым слоем.",
    variants: drawing.process_variants || [],
    variant,
    showView: () => highlightView(variant),
    choose: (identity) => {
      drawing.process_variant = identity;
      if (workState) renderWork();
      buildStates.delete(drawing);
      processErrors.delete(drawing);
      renderDetails();
      selectRegion(null, false);
      highlightView(drawing.process_variants.find(item => item.id === identity));
      ui.details.querySelector("#process-variant")?.focus();
      if (canEdit()) persistDraft();
    },
    start: () => buildProcess(drawing),
    openEvidence: locate,
    knowledge: document.getElementById("knowledge-button")?.hidden === false,
    plantArchive: ui.connection.dataset.plantArchive === "true",
    calculate: async (operation, fields, decision = {}) => {
      const { history, standard, ...draft } = run.draft;
      const requestVersion = draft.time_history?.length;
      const revised = await json(decision.action ? "./api/time-decision" : "./api/route-time", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ draft, fields, number: operation.number, ...decision }),
      });
      if (current !== drawing || run.stale || processRequests.has(drawing) ||
          requestVersion !== run.draft.time_history?.length || !run.draft.operations.includes(operation)) {
        throw new Error("Состояние чертежа изменилось. Откройте расчёт заново.");
      }
      if (["candidates", "changes"].includes(decision.action)) return revised;
      withdrawApproval("Изменены параметры расчёта " + operation.number);
      delete revised.localReview;
      Object.assign(run.draft, revised);
      const calculation = revised.operations.find(item => item.number === operation.number).calculation;
      record("Пересчёт " + operation.number, session.display_name,
        decision.reason || (calculation ? calculationLabel(calculation) : "Сценарий отклонён"));
      drawing.review_state.checked = false;
      run.review = {};
      if (!variant) drawing.process_review = {};
      renderDetails();
      const target = document.getElementById("operation-" + operation.number);
      target.open = true;
      target.querySelector(".time-section").scrollIntoView({ block: "nearest" });
      await persistDraft();
    },
    revise: async changes => {
      const { history = [], ...draft } = run.draft;
      const revised = await json("./api/process-revision", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ draft, ...changes }),
      });
      if (current !== drawing || run.stale || processRequests.has(drawing)) {
        throw new Error("Состояние чертежа изменилось. Откройте редактор заново.");
      }
      revised.history = [...history, ...revised.history];
      delete revised.localReview;
      run.draft = revised;
      run.review = {};
      if (!variant) {
        drawing.process_draft = revised;
        drawing.process_review = {};
      }
      drawing.review_state.checked = false;
      renderDetails();
      await persistDraft();
    },
    approve: ({note}) => {
      run.draft.localReview = record("Локальная сверка", session.display_name, note);
      renderDetails();
      persistDraft();
    },
    comment: (issue, note) => {
      if (!note || !canEdit() || current !== drawing || run.stale || processRequests.has(drawing)) return;
      const event = record("Комментарий к замечанию", session.display_name, issue + " — " + note);
      (run.draft.issue_comments ||= []).push({ issue, note, author: event.author, at: event.at });
      persistDraft();
      return event.author;
    },
    decide: (issue, note) => {
      if (!canEdit() || current !== drawing || run.stale || processRequests.has(drawing)) return;
      if (!confirm("Изменить решение? Расчёты и сверки будут сняты. Для обновления отдельно нажмите «Пересобрать по PDF».")) return;
      const draft = run.draft;
      withdrawApproval("Изменено решение по замечанию.");
      record("Решение по замечанию", session.display_name, issue + " — " + (note || "решение снято"));
      draft.decisions = (draft.decisions || []).filter(item => item.issue !== issue);
      if (note) draft.decisions.push({ issue, note });
      draft.decisions_pending = true;
      processErrors.delete(drawing);
      buildStates.delete(drawing);
      withdrawStandard(draft);
      run.review = {};
      if (!variant) drawing.process_review = {};
      drawing.review_state.checked = false;
      renderDetails();
      persistDraft();
    },
    check: (number, checked) => {
      if (current !== drawing || run.stale) return;
      const review = { ...run.review, [number]: checked };
      const withdrawn = !checked && run.draft.localReview;
      if (withdrawn) withdrawApproval("Снята сверка " + number);
      if (variant) {
        run.review = review;
      } else {
        drawing.process_review = review;
        run.review = review;
      }
      if (withdrawn) renderDetails();
      else renderWorkspace();
      persistDraft();
    },
  });
}

function highlightView(variant) {
  if (!variant?.view_box) return;
  const [width, height] = current.size;
  const box = variant.view_box.map((edge, index) => edge * (index % 2 ? height / 1698 : width / 2400));
  paintSelection(box);
  ui.caption.textContent = `Основной вид · ${variant.name}`;
}

function renderDetails() {
  ui.details.replaceChildren();
  if (!current) return;
  ui.workspace.dataset.tab = activeTab;
  byId("quick-section").value = activeTab;
  const variant = current.process_variants?.find(item => item.id === current.process_variant);
  byId("open-route").hidden = !canEdit() || !current.pdf_text || !current.process_variants || processRequests.has(current);
  byId("variant-name").textContent = [variant?.name, activeProcess(current).imported && "Сохранённый расчёт"]
    .filter(Boolean).join(" · ");
  byId("card-panel-title").textContent = tabs.find(item => item.dataset.tab === activeTab).textContent;
  const { card, machine_hints: machines } = current;
  if (activeTab === "dimensions") {
    editableGroup("dimensions");
    editableGroup("geometric_tolerances");
    recordSearch();
    const gear = card.gear_table;
    const gearAction = action(gear ? "Править таблицу венца" : "Добавить параметры венца",
      (event) => openEditor("gear_table", null, event.currentTarget));
    if (gear) {
      group("Параметры венца", Object.entries(gear.fields).map(([key, raw]) => row(raw, GEAR_FIELDS[key] || key, gear.region)));
      if (gear.source === "engineer") ui.details.append(manualLabel());
    }
    if (canEdit()) ui.details.append(gearAction);
  } else if (activeTab === "requirements") {
    routeRequirements();
    editableGroup("requirements");
    editableGroup("roughness");
    editableGroup("local_requirements");
    recordSearch();
    group("Сверить по листу", card.review?.map((text) => row(text, "", null, true)));
  } else if (activeTab === "equipment") {
    const drawing = current;
    const panel = plantLookup(drawing.plant_lookup, drawing.plant_lookup_stale, plantRequests.has(drawing),
      (question, useQwen) => findPlantResources(drawing, panel, question, useQwen), !canEdit());
    ui.details.append(panel);
    if (current.operation) {
      ui.details.append(operationSummary(current.operation, current.operation_stale, selectRegion));
    }
    group("Предварительный подбор", machines?.map((item) => row(
      item.operation, [item.candidate, item.reason, item.checks].filter(Boolean).join(" · "), item.region, true,
    )));
    const threaded = card.document_type === "part_drawing"
      ? [...card.dimensions.entries()].filter(([, item]) => /[MМ]\d{1,3}/.test(item.raw)) : [];
    if (threaded.length) {
      ui.details.append(node("h3", "group-title", "Поиск по резьбовой подписи"));
      for (const [index, item] of threaded) {
        const container = node("section", "resource-lookup");
        container.append(row(item.raw, item.feature, item.region));
        if (canEdit()) resourceLookup(container, item, index);
        ui.details.append(container);
      }
    }
  } else if (activeTab === "process") {
    ui.details.append(renderProcess(current));
  } else {
    renderReportControls();
  }
  if (!ui.details.children.length) ui.details.append(node("p", "empty", "Раздел пока пуст."));
  renderWorkspace();
}

function setTab(tab, focus = false) {
  const card = ui.details.parentElement;
  const positions = scrollPositions.get(current) || {};
  if (current) scrollPositions.set(current, positions);
  if (ui.workspace.dataset.tab) {
    positions[activeTab] = card.scrollTop;
    if (activeTab === "process") {
      const dock = ui.workspace.querySelector(".route-dock");
      positions.route = dock && {
        draft: activeProcess(current).draft,
        ref: selected,
        number: dock.querySelector('[aria-selected=true]')?.dataset.operation,
        top: dock.querySelector(".operation-scroll").scrollTop,
        filtered: dock.querySelector("input").checked,
        folded: dock.classList.contains("folded"),
        indexOpen: byId("dimension-index")?.open,
      };
    }
    if (activeTab !== "report") {
      positions.sheet = { left: ui.viewport.scrollLeft, top: ui.viewport.scrollTop, height: ui.viewport.clientHeight, zoom };
    }
  }
  if (activeTab === "report") saveReportNote();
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
  const saved = positions.route;
  if (tab === "process" && saved && saved.draft === activeProcess(current).draft) {
    const dock = ui.workspace.querySelector(".route-dock");
    const op = saved.draft.operations.find(item => item.number === saved.number);
    if (op && saved.ref === selected) chooseOperation(op);
    if (byId("dimension-index")) byId("dimension-index").open = saved.indexOpen;
    if (dock.querySelector("input").checked !== saved.filtered) dock.querySelector("input").click();
    if (dock.classList.contains("folded") !== saved.folded) dock.querySelector("button").click();
    dock.querySelector(".operation-scroll").scrollTop = saved.top;
  }
  if (positions.sheet && tab !== "report") {
    showRelations(selected);
    setZoom(positions.sheet.zoom);
    ui.viewport.scrollTo(positions.sheet.left, positions.sheet.top);
    if (selected && positions.sheet.height !== ui.viewport.clientHeight) selectRegion(selected);
  }
  card.scrollTop = positions[tab] || 0;
}

function openEditor(section, index, trigger) {
  if (!canEdit()) return;
  if (!current) return;
  if (edit) {
    ui.editorTitle.focus();
    return;
  }
  edit = { section, index, trigger };
  const item = index === null ? null : current.card[section]?.[index];
  const labels = { stamp: "Штамп и заготовка", gear_table: "Параметры венца" };
  ui.editorTitle.textContent = labels[section] || RECORD_GROUPS[section][1];
  ui.editorFields.replaceChildren();
  for (const [key, title, value, options = {}] of editorFields(current.card, edit)) {
    const label = node("label", "editor-field");
    const input = node(options.options ? "select" : options.multiline ? "textarea" : "input");
    input.name = key;
    const labelText = node("span", "", title);
    labelText.id = `editor-label-${key}`;
    input.setAttribute("aria-labelledby", labelText.id);
    if (options.options) {
      for (const [value, text] of Object.entries(options.options)) {
        const option = node("option", "", text);
        option.value = value;
        input.append(option);
      }
    } else {
      input.maxLength = options.multiline ? 6000 : 500;
      input.required = Boolean(options.required);
    }
    input.value = value ?? "";
    label.append(labelText, input);
    ui.editorFields.append(label);
  }
  edit.initial = JSON.stringify([...new FormData(ui.editor)]);
  ui.editorOriginal.textContent = item?.raw ? `Текущая запись · ${item.raw}` : "";
  ui.editorOriginal.hidden = !item?.raw;
  ui.editorDelete.hidden = !item;
  ui.editorLocation.hidden = !RECORD_GROUPS[section];
  ui.editorError.hidden = true;
  ui.editor.hidden = false;
  if (item?.region) selectRegion(item.region);
  else if (section === "gear_table") selectRegion(current.card.gear_table?.region);
  ui.editorTitle.focus();
}

function closeEditor(restoreFocus = true) {
  ui.editor.hidden = true;
  delete ui.image.dataset.marking;
  if (edit?.marking || edit?.box) selectRegion(selected, false);
  if (restoreFocus && edit) {
    const fallback = tabs.find((button) => button.dataset.tab === activeTab);
    (edit.trigger?.isConnected ? edit.trigger : fallback).focus();
  }
  edit = null;
}

function startMarking() {
  if (!canEdit() || !edit || savingEdit) return;
  edit.marking = true;
  edit.corner = null;
  edit.box = null;
  ui.image.dataset.marking = "true";
  ui.selection.hidden = true;
  ui.caption.textContent = "Нажмите на первый угол области с подписью.";
}

function markLocation(event) {
  if (!edit?.marking || savingEdit) return;
  const bounds = ui.image.getBoundingClientRect();
  const [width, height] = current.size;
  const x = Math.round((event.clientX - bounds.left) / bounds.width * width);
  const y = Math.round((event.clientY - bounds.top) / bounds.height * height);
  if (!edit.corner) {
    edit.corner = [x, y];
    ui.caption.textContent = "Нажмите на противоположный угол.";
    return;
  }
  const [firstX, firstY] = edit.corner;
  if (Math.abs(firstX - x) < 2 || Math.abs(firstY - y) < 2) {
    ui.caption.textContent = "Выберите угол дальше от первой точки.";
    return;
  }
  edit.box = [Math.min(firstX, x), Math.min(firstY, y), Math.max(firstX, x), Math.max(firstY, y)];
  edit.marking = false;
  delete ui.image.dataset.marking;
  paintSelection(edit.box);
  ui.caption.textContent = "Область выбрана. Сохраните запись для привязки.";
}

async function saveEdit(remove = false) {
  if (!canEdit() || !edit || savingEdit) return;
  const fields = [...new FormData(ui.editor)];
  const values = remove ? null : Object.fromEntries(fields.map(([key, value]) => [key, value.trim()]));
  if (!remove && [...ui.editorFields.querySelectorAll("[required]")].some((input) => !values[input.name])) {
    ui.editorError.textContent = "Заполните подпись и описание записи.";
    ui.editorError.hidden = false;
    return;
  }
  const { card: oldCard, regions: oldRegions, stock_check, machine_hints } = current;
  let regions = oldRegions;
  if (edit.box && values) {
    values.region = `manual-${crypto.randomUUID()}`;
    const regionClass = edit.section === "dimensions" ? "dimension" : edit.section;
    regions = { ...oldRegions, [values.region]: { box: edit.box, class: regionClass } };
  }
  const card = applyEdit(oldCard, edit, values);
  if (JSON.stringify(card) === JSON.stringify(oldCard)) {
    closeEditor();
    return;
  }
  const needsChecks = edit.section === "dimensions" || edit.section === "stamp";
  savingEdit = true;
  ui.editorError.hidden = true;
  for (const control of ui.editor.elements) control.disabled = true;
  ui.uploadButton.disabled = true;
  ui.undo.disabled = true;
  try {
    const checks = needsChecks ? await json("./api/checks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card, regions }),
    }) : {};
    previous = { card: oldCard, regions: oldRegions, stock_check, machine_hints };
    current = {
      ...current, ...checks, card, regions, original_card: current.original_card || oldCard,
      operation_stale: Boolean(current.operation),
      plant_lookup_stale: Boolean(current.plant_lookup),
      process_stale: Boolean(current.process_draft),
      process_draft: invalidateProcess(current.process_draft),
      process_review: {},
      process_runs: staleProcessRuns(current.process_runs),
      review_state: { ...current.review_state, checked: false },
    };
    const oldFocus = edit.trigger;
    closeEditor(false);
    renderCardHeader();
    renderDetails();
    selectRegion(remove ? null : (values.region || selected), false);
    const fallback = tabs.find((button) => button.dataset.tab === activeTab);
    (oldFocus?.isConnected ? oldFocus : fallback).focus({ preventScroll: true });
    reviewNotice(remove ? "Запись убрана из карточки." : "Правка внесена в карточку.");
    await persistDraft();
  } catch (error) {
    ui.editorError.textContent = error.message;
    ui.editorError.hidden = false;
  } finally {
    savingEdit = false;
    for (const control of ui.editor.elements) control.disabled = false;
    ui.uploadButton.disabled = false;
    ui.undo.disabled = !previous;
  }
}

async function undoEdit() {
  if (!canEdit() || !previous || savingEdit) return;
  closeEditor(false);
  current = {
    ...current, ...previous, operation_stale: Boolean(current.operation),
    plant_lookup_stale: Boolean(current.plant_lookup),
    process_stale: Boolean(current.process_draft),
    process_draft: invalidateProcess(current.process_draft),
    process_review: {},
    process_runs: staleProcessRuns(current.process_runs),
    review_state: { ...current.review_state, checked: false },
  };
  previous = null;
  renderCardHeader();
  renderDetails();
  selectRegion(null, false);
  reviewNotice("Последняя правка отменена.");
  await persistDraft();
}

function routeStatus(draft) {
  if (workState && workState.work.status === "approved" &&
      workState.viewed_version === workState.work.approved_version) {
    return "Утверждена версия " + workState.viewed_version;
  }
  if (workState && workState.viewed_version !== workState.work.version) {
    return "История · версия " + workState.viewed_version;
  }
  return draft.localReview ? "Сверено локально" : "Черновик";
}

function renderReportControls() {
  const report = node("div", "report-controls");
  const checkedLabel = node("label", "check-label", "Сверено с чертежом");
  const checked = node("input");
  checked.type = "checkbox";
  checked.checked = current.review_state.checked;
  checked.disabled = !canEdit();
  checkedLabel.prepend(checked);
  const noteLabel = node("label", "editor-field", "Комментарий инженера к отчёту");
  const note = node("textarea");
  note.id = "report-note";
  note.readOnly = !canEdit();
  note.value = current.review_state.note;
  note.maxLength = 6000;
  noteLabel.append(note);
  const reportActions = node("div", "actions");
  if (canEdit()) reportActions.append(
    action("Сохранить комментарий", async () => {
      saveReportNote();
      if (await persistDraft()) reviewNotice(workState ? "Комментарий добавлен. Сохраните версию." : "Комментарий сохранён.");
    }, "button"));
  reportActions.append(
    action("Печать / PDF", () => window.print(), "button primary"),
    action("Скачать JSON", download, "button"),
  );
  checked.addEventListener("change", () => {
    current.review_state.checked = checked.checked;
    persistDraft();
  });
  note.addEventListener("blur", saveReportNote);
  report.append(checkedLabel, noteLabel, reportActions);
  const { stale } = activeProcess(current);
  const draft = displayDraft(current);
  if (draft?.standard?.modes && !stale && !draft.decisions_pending) {
    report.prepend(engineerView(draft, key => showReportDetail(draft.evidence[key]), routeStatus(draft)));
  } else {
    const reason = stale || draft?.decisions_pending
      ? "Сводка времени скрыта. Пересоберите маршрут с последними изменениями."
      : draft ? "В маршруте пока нет сводки времени. Проверьте параметры операций."
      : "Для сводки времени соберите маршрут или загрузите сохранённый расчёт.";
    const help = node("div", "report-help");
    help.append(node("p", "", reason), action("Открыть техпроцесс", () => setTab("process")));
    report.prepend(help);
  }
  ui.details.append(report);
}

async function showReportDetail(field) {
  const image = ui.image;
  await image.decode();
  const dialog = node("dialog", "drawing-detail");
  const header = node("header");
  header.append(node("strong", "", field.label), action("Вернуться к отчёту", () => dialog.close()));
  const canvas = node("canvas");
  const [x, y, right, bottom] = field.box;
  canvas.width = Math.max(900, (right - x) * 2, (bottom - y) * 4);
  canvas.height = canvas.width * 0.6;
  const left = Math.max(0, Math.min(image.naturalWidth - canvas.width, (x + right - canvas.width) / 2));
  const top = Math.max(0, Math.min(image.naturalHeight - canvas.height, (y + bottom - canvas.height) / 2));
  const context = canvas.getContext("2d");
  context.drawImage(image, -left, -top);
  context.strokeStyle = "#145fa8";
  context.lineWidth = 3;
  context.strokeRect(x - left - 6, y - top - 6, right - x + 12, bottom - y + 12);
  dialog.append(header, canvas);
  dialog.onclose = () => dialog.remove();
  document.body.append(dialog);
  dialog.showModal();
}

function saveReportNote() {
  const note = byId("report-note");
  if (!canEdit() || !current || !note || current.review_state.note === note.value.trim()) return;
  current.review_state.note = note.value.trim();
  persistDraft();
}

function buildPrintReport() {
  if (!current) return;
  saveReportNote();
  const { card, review_state: review, filename, image, stock_check: check, machine_hints: machines } = current;
  const page = ui.printReport;
  page.replaceChildren(
    node("h1", "", card.title.name?.raw || filename),
    node("p", "print-meta", `${filename} · ${review.checked ? "Сверено с чертежом" : "Черновик"}`),
  );
  const sheet = node("img", "print-sheet");
  sheet.src = image;
  sheet.alt = "Чертёж детали";
  page.append(sheet);
  printSection(page, "Штамп и заготовка", [
    ...Object.entries(TITLE_FIELDS).map(([field, label]) => [label, card.title[field]?.raw]),
    ["Заготовка", stockLabel(card.stock)],
  ].filter(([, value]) => value).map(([label, value]) => `${label} — ${value}`));
  if (check?.status !== "not_applicable" && check?.message) {
    printSection(page, "Проверка заготовки", [check.message]);
  }
  for (const [key, [title]] of Object.entries(RECORD_GROUPS)) {
    printSection(page, title, (card[key] || []).map((item) => [
      item.raw, dimensionDescription(item), item.source === "engineer" ? "Вручную" : "",
    ].filter(Boolean).join(" · ")));
  }
  printSection(page, "Параметры венца", Object.entries(card.gear_table?.fields || {}).map(
    ([key, value]) => `${GEAR_FIELDS[key] || key} — ${value}`,
  ));
  printSection(page, "Предварительный подбор станков", machines.map((item) => [
    item.operation, item.candidate, item.status, item.reason, item.checks,
  ].filter(Boolean).join(" · ")));
  printSection(page, "Сверить по листу", card.review);
  const { review: marks, stale } = activeProcess(current);
  const draft = displayDraft(current);
  if (draft?.surfaces) {
    const title = draft.variant?.name || "Текущее исполнение";
    const state = stale || draft.decisions_pending ? "Требуется пересборка"
      : routeStatus(draft);
    const showTime = !stale && !draft.decisions_pending;
    const engineering = showTime && draft.standard?.modes;
    if (engineering) {
      const report = engineerView(draft, null, routeStatus(draft));
      for (const section of report.querySelectorAll("details")) section.open = true;
      page.append(report);
    } else {
      if (draft.blank) printSection(page, "Заготовка маршрута", [draft.blank]);
      if (draft.standard && showTime) page.append(standardPanel(draft, true));
    }
    printSection(page, "Правки и локальная сверка", draft.history?.map(event => [
      new Date(event.at).toLocaleString("ru-RU"), event.action, event.author, event.note,
    ].join(" · ")));
    const labels = keys => distinctRefs(keys, draft.evidence).map(key => draft.evidence[key]?.label).filter(Boolean).join(", ");
    printSection(page, title + " · " + state, draft.surfaces.map(surface => [
      surface.name, labels(surface.dimension_refs), labels(surface.tolerance_refs),
      labels(surface.roughness_refs), labels(surface.requirement_refs),
      surface.operation_numbers.join(", "), marks?.[surface.id] ? "Сверено" : "На сверку",
    ].filter(Boolean).join(" · ")));
    if (draft.audit_status !== "reviewed") page.append(node("p", "", "Проверка маршрута неполная."));
    printSection(page, "Замечания", draft.findings?.map(item => [
      item.title, item.impact, labels(item.drawing_refs), item.operation_numbers.join(", "),
    ].join(" · ")));
    printSection(page, "Решения технолога", draft.decisions?.map(item => item.issue + " — " + item.note));
    if (!engineering) printSection(page, "Маршрут и ограничения", draft.operations.map(op => [
      op.number, op.title, op.setups?.map(item => item.name + " · " + item.transitions.join(" → ")).join(" / ") || op.action,
      op.machine_note, op.tool_note, ...op.sources.filter(item => op.machines.includes(item.id) || op.tools.includes(item.id)).map(item => item.name || item.text),
      op.hold, op.feasibility?.shop, op.feasibility?.tooling,
      op.feasibility?.limits, ...op.feasibility?.actions || [],
    ].filter(Boolean).join(" · ")));
    for (const op of engineering ? [] : draft.operations) {
      const result = op.calculation;
      if (!result || stale || draft.decisions_pending) continue;
      const lines = [
        result.method, "Загрузка 0,75 · партия " + (result.fields.batch_size || "—") + " шт.",
        result.fields.batch_reference, result.fields.piece_reference, ...timeInputs(result.fields),
        ...(draft.standard?.excluded.includes(op.number)
          ? ["Время операции не подтверждено"]
          : result.summary.map(metricText)),
        ...evidenceLines(op),
        ...parameterLines(op).map(item => [item.title, item.value, item.note].join(" · ")),
      ];
      result.setups.forEach((setup, index) => {
        lines.push(op.setups[index].name, setup.reference);
        for (const step of setup.transitions) lines.push(step.reference, ...step.metrics.map(metricText));
      });
      printSection(page, op.number + " · " + calculationLabel(result), [...lines, ...result.missing].filter(Boolean).map(engineeringText));
    }
  }
  if (draft) labelReferences(page, draft);
  printSection(page, "Комментарий инженера", review.note ? [review.note] : []);
  page.hidden = false;
}

function printSection(page, title, lines) {
  if (!lines?.length) return;
  const list = node("ul");
  list.append(...lines.map((line) => node("li", "", line)));
  page.append(node("h2", "", title), list);
}

function selectRegion(region, scroll = true) {
  selected = region;
  if (workState) renderWork();
  showRelations(region);
  for (const entry of ui.details.querySelectorAll("[data-region]")) {
    entry.setAttribute("aria-pressed", String(entry.dataset.region === region));
  }
  const processEvidence = current ? displayDraft(current)?.evidence[region] : undefined;
  const nativeEvidence = current?.regions[region];
  const binding = processEvidence?.binding || nativeEvidence?.binding;
  const selectedBox = binding?.box || processEvidence?.box || nativeEvidence?.box;
  byId("focus-region").disabled = !selectedBox;
  byId("pick").textContent = processEvidence?.label || nativeEvidence?.raw || "";
  if (!selectedBox) {
    ui.selection.hidden = true;
    ui.caption.textContent = "Выберите запись в карточке, чтобы увидеть её на листе.";
    return;
  }
  paintSelection(selectedBox, Boolean(processEvidence?.lines));
  if (binding) paintBinding(binding.path);
  if (binding && processEvidence?.box) {
    const [x, y, right, bottom] = processEvidence.box;
    const [w, h] = current.size;
    const box = node("span", "callout");
    Object.assign(box.style, { left: x / w * 100 + "%", top: y / h * 100 + "%",
      width: (right - x) / w * 100 + "%", height: (bottom - y) / h * 100 + "%" });
    ui.selection.append(box);
  }
  const value = ui.details.querySelector('[aria-pressed="true"] .record-value');
  const label = value?.textContent || processEvidence?.label;
  ui.caption.textContent = label ? `Выделено на чертеже · ${label}` : "Выделена область на чертеже.";
  if (scroll) {
    const a = ui.viewport.getBoundingClientRect();
    const sheet = ui.sheet.getBoundingClientRect();
    const [width, height] = current.size;
    const [left, top, right, bottom] = selectedBox;
    const b = {
      left: sheet.left + left * sheet.width / width,
      right: sheet.left + right * sheet.width / width,
      top: sheet.top + top * sheet.height / height,
      bottom: sheet.top + bottom * sheet.height / height,
    };
    if (b.left < a.left || b.right > a.right || b.top < a.top || b.bottom > a.bottom) {
      ui.viewport.scrollBy({
        left: (b.left + b.right - a.left - a.right) / 2,
        top: (b.top + b.bottom - a.top - a.bottom) / 2,
      });
    }
  }
}

function paintSelection(box, requirement = false) {
  const [width, height] = current.size;
  const [left, top, right, bottom] = box;
  const percent = (value, total) => `${100 * value / total}%`;
  Object.assign(ui.selection.style, {
    left: percent(left, width), top: percent(top, height),
    width: percent(right - left, width), height: percent(bottom - top, height),
  });
  ui.selection.replaceChildren();
  ui.selection.classList.remove("selection-vector");
  ui.selection.classList.toggle("selection-requirement", requirement);
  ui.selection.hidden = false;
}

function paintBinding(path) {
  const [canvasWidth, canvasHeight] = current.size;
  ui.selection.classList.add("selection-vector");
  Object.assign(ui.selection.style, { left: "0", top: "0", width: "100%", height: "100%" });
  for (let index = 1; index < path.length; index += 1) {
    const [x, y] = path[index - 1];
    const [endX, endY] = path[index];
    const dx = endX - x;
    const dy = endY - y;
    const stroke = node("span", "selection-line");
    Object.assign(stroke.style, {
      left: `${100 * x / canvasWidth}%`,
      top: `${100 * y / canvasHeight}%`,
      width: `${100 * Math.hypot(dx, dy) / canvasWidth}%`,
      transform: `rotate(${Math.atan2(dy, dx)}rad)`,
    });
    ui.selection.append(stroke);
  }
  for (const [x, y] of [path[0], path[path.length - 1]]) {
    const point = node("span", "selection-point");
    point.style.left = `${100 * x / canvasWidth}%`;
    point.style.top = `${100 * y / canvasHeight}%`;
    ui.selection.append(point);
  }
}

function setZoom(value, pointer) {
  const view = ui.viewport;
  const rect = view.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const old = ui.sheet.getBoundingClientRect();
  const x = pointer?.clientX ?? rect.left + view.clientWidth / 2;
  const y = pointer?.clientY ?? rect.top + view.clientHeight / 2;
  const ratio = ui.image.naturalWidth / ui.image.naturalHeight || 1;
  const fit = Math.min(rect.width - 32, (rect.height - 32) * ratio);
  zoom = Math.max(100, Math.min(800, Math.round(value)));
  ui.sheet.style.width = fit > 0 ? fit * zoom / 100 + "px" : "100%";
  const next = ui.sheet.getBoundingClientRect();
  if (zoom === 100) view.scrollTo(0, 0);
  else if (old.width && old.height) {
    view.scrollBy(next.left + (x - old.left) * next.width / old.width - x,
      next.top + (y - old.top) * next.height / old.height - y);
  }
  byId("scale").textContent = "Масштаб " + zoom + "%";
  ui.zoomReset.textContent = `${zoom}%`;
  ui.zoomIn.disabled = ui.workspace.hidden || zoom === 800;
  ui.zoomOut.disabled = ui.workspace.hidden || zoom === 100;
}

function uploadType(file) {
  if (file.type) return file.type;
  if (/\.pdf$/i.test(file.name)) return "application/pdf";
  if (/\.png$/i.test(file.name)) return "image/png";
  if (/\.jpe?g$/i.test(file.name)) return "image/jpeg";
  return "";
}

async function upload(file, page = 1) {
  if (!file || isBusy || savingEdit || workState || workPending) return;
  const contentType = uploadType(file);
  if (!["application/pdf", "image/png", "image/jpeg"].includes(contentType)) {
    notice("Поддерживаются PDF, PNG и JPEG.", true);
    return;
  }
  if (file.size > 16 * 1024 * 1024) {
    notice("Размер файла превышает 16 МБ.", true);
    return;
  }
  const isPdf = contentType === "application/pdf";
  const suffix = isPdf ? `?page=${page}` : "";
  const request = { method: "POST", headers: { "Content-Type": contentType }, body: file };
  pendingSheet = { file, page, suffix, request, preview: null };
  sourceFile = file;
  pdfFile = isPdf ? file : null;
  ui.pdfPage.value = page;
  ui.pdfPageForm.hidden = !isPdf;
  setBusy(true);
  notice();
  showPreview(file, isPdf);
  try {
    if (isPdf) {
      const preview = await json(`./api/preview${suffix}`, request);
      pendingSheet.preview = preview;
      if (preview.pdf_text) {
        show(preview, file.name);
        pendingSheet = null;
        notice("Подписи извлечены из текстового слоя PDF.");
        await persistDraft();
        return;
      }
      ui.image.src = preview.image;
      ui.image.hidden = false;
      ui.fileName.textContent = `${file.name} · стр. ${page}`;
      ui.cardStatus.textContent = "YOLO ищет области, Qwen читает подписи.";
    }
    const result = await json(`./api/analyze${suffix}`, request);
    show(result, file.name);
    pendingSheet = null;
    notice("Черновая карточка готова.");
    await persistDraft();
  } catch (error) {
    ui.cardStatus.textContent = error.message;
    ui.cardStatus.dataset.error = "true";
    ui.fallbackActions.hidden = false;
    ui.manualCard.hidden = isPdf && !pendingSheet.preview;
    readDraft().then((draft) => {
      if (draft && !current && !isBusy) ui.resume.hidden = false;
    }).catch(() => {});
  } finally {
    setBusy(false);
  }
}

async function openManualCard() {
  if (!pendingSheet || isBusy) return;
  const { file, suffix, request, preview } = pendingSheet;
  setBusy(true);
  try {
    const sheet = preview || await json(`./api/preview${suffix}`, request);
    const title = Object.fromEntries(Object.keys(TITLE_FIELDS).map((field) => [field, null]));
    const card = {
      document_type: "part_drawing", title, stock: null,
      dimensions: [], requirements: [], operations: [], review: [],
    };
    show({
      ...sheet, card, manual: true, regions: {}, machine_hints: [],
      stock_check: { status: "not_applicable" },
    }, file.name);
    pendingSheet = null;
    notice("Добавьте подписи и требования по листу.");
    await persistDraft();
  } catch (error) {
    ui.cardStatus.textContent = error.message;
  } finally {
    setBusy(false);
  }
}

function download() {
  if (!current) return;
  saveReportNote();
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
    const directions = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1 };
    if (!(event.key in directions)) return;
    event.preventDefault();
    const next = (index + directions[event.key] + tabs.length) % tabs.length;
    setTab(tabs[next].dataset.tab, true);
  });
}
ui.uploadButton.addEventListener("click", () => ui.upload.click());
byId("open-route").onclick = () => byId("route-file").click();
byId("route-file").onchange = event => {
  openSavedRoute(event.target.files[0]);
  event.target.value = "";
};
ui.attachPdf.addEventListener("click", () => ui.originalPdf.click());
ui.originalPdf.addEventListener("change", () => {
  const file = ui.originalPdf.files[0];
  ui.originalPdf.value = "";
  attachPdf(file);
});
ui.upload.addEventListener("change", () => {
  const file = ui.upload.files[0];
  ui.upload.value = "";
  upload(file);
});
ui.pdfPageForm.addEventListener("submit", (event) => {
  event.preventDefault();
  upload(pdfFile, ui.pdfPage.valueAsNumber);
});
ui.retryAnalysis.addEventListener("click", () => {
  if (pendingSheet) upload(pendingSheet.file, pendingSheet.page);
});
ui.manualCard.addEventListener("click", openManualCard);
ui.zoomOut.addEventListener("click", () => setZoom(zoom - 25));
ui.zoomIn.addEventListener("click", () => setZoom(zoom + 25));
ui.zoomReset.addEventListener("click", () => setZoom(100));
ui.undo.addEventListener("click", undoEdit);
byId("edit-stamp").addEventListener("click", (event) => openEditor("stamp", null, event.currentTarget));
ui.editor.addEventListener("submit", (event) => {
  event.preventDefault();
  saveEdit();
});
ui.editorCancel.addEventListener("click", () => closeEditor());
ui.editorLocation.addEventListener("click", startMarking);
ui.image.addEventListener("click", markLocation);
ui.editorDelete.addEventListener("click", () => saveEdit(true));
ui.resume.addEventListener("click", async () => {
  try {
    const draft = await readDraft();
    if (draft && !isBusy && !current) {
      pendingSheet = null;
      pdfFile = null;
      ui.pdfPageForm.hidden = true;
      show(draft, draft.filename);
      byId("saved").textContent = "Сохранено локально";
    }
  } catch {
    notice("Браузер не открыл сохранённый черновик.", true);
  }
});
byId("tree-content").append(ui.cardTabs);
const symbols = {
  dimensions: "M3 4v16M21 4v16M3 12h18M8 8l-5 4 5 4M16 8l5 4-5 4",
  requirements: "M5 4h14v16H5zM8 9h8M8 13h8M8 17h4",
  equipment: "M2 5h6v10H2zM8 10h10M18 7h4v8h-4zM4 15v4h16v-4",
  process: "M3 4h7v5H3zM14 15h7v5h-7zM6 9v9h8M10 6h8v9",
  report: "M4 3h16v18H4zM4 9h16M4 15h16M10 9v12",
  sheet: "M3 5h18v14H3zM12 15h9M12 15v4",
  surfaces: "M3 7l9-4 9 4-9 4zM3 12l9 4 9-4M3 17l9 4 9-4",
  checks: "M3 12l6 6L21 5",
  sections: "M3 4h18v16H3zM10 4v16M5 8h3M5 12h3M5 16h3",
};
function addSymbol(button, key) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", symbols[key]);
  svg.append(path);
  button.prepend(svg);
}
const quickSection = byId("quick-section");
for (const tab of tabs) {
  quickSection.add(new Option(tab.textContent, tab.dataset.tab));
  addSymbol(tab, tab.dataset.tab);
}
quickSection.onchange = () => setTab(quickSection.value);
byId("route-overview").onclick = () => {
  resetOperation();
  ui.details.parentElement.scrollTop = 0;
  ui.details.focus({ preventScroll: true });
};
const sheetButton = action("Чертёж", () => {
  if (activeTab === "report") setTab("dimensions");
  setZoom(100);
}, "tree-command");
addSymbol(sheetButton, "sheet");
ui.cardTabs.before(sheetButton);
ui.cardTabs.setAttribute("aria-orientation", "vertical");
for (const button of document.querySelectorAll("[data-go]")) {
  button.onclick = () => setTab(button.dataset.go);
}
byId("print").onclick = () => window.print();
byId("fit").onclick = () => sheetButton.click();
byId("focus-region").onclick = () => {
  if (activeTab === "report") setTab("process");
  locate(selected);
};
function updateDemoView() {
  document.body.classList.toggle("present", location.hash === "#demo");
}
updateDemoView();
window.addEventListener("hashchange", updateDemoView);
addSymbol(byId("tree-toggle"), "sections");

function toggleTree(collapse) {
  ui.workspace.classList.toggle("collapsed", collapse);
  byId("tree-toggle").setAttribute("aria-expanded", String(!collapse));
}
const narrow = matchMedia("(max-width: 1400px)");
toggleTree(narrow.matches);
narrow.onchange = () => toggleTree(narrow.matches);
byId("tree-toggle").onclick = () => toggleTree(!ui.workspace.classList.contains("collapsed"));
for (const handle of document.querySelectorAll(".splitter")) {
  const key = "--" + handle.dataset.panel;
  const left = key === "--tree";
  const restore = width => ui.workspace.style.setProperty(key, width + "px");
  try {
    const width = Number(localStorage.getItem(key));
    if (width > 0) restore(width);
  } catch { /* Session-only layout. */ }
  handle.onpointerdown = event => handle.setPointerCapture(event.pointerId);
  handle.onpointermove = event => {
    if (!handle.hasPointerCapture(event.pointerId)) return;
    restore(left ? event.clientX : innerWidth - event.clientX);
  };
  handle.onpointerup = () => {
    try { localStorage.setItem(key, handle.parentElement.offsetWidth); } catch { /* Optional. */ }
  };
}
new ResizeObserver(() => setZoom(zoom)).observe(ui.viewport);
ui.image.addEventListener("load", () => setZoom(zoom));
ui.viewport.onwheel = event => {
  if (!event.ctrlKey) return;
  event.preventDefault();
  setZoom(zoom - Math.sign(event.deltaY) * 25, event);
};
ui.image.draggable = false;
let pan;
let dragged = false;
ui.image.onpointerdown = event => {
  dragged = false;
  if (ui.image.hasAttribute("data-marking") || event.button > 1) return;
  ui.image.setPointerCapture(event.pointerId);
  pan = { x: event.clientX, y: event.clientY, left: ui.viewport.scrollLeft, top: ui.viewport.scrollTop };
};
ui.image.onpointermove = event => {
  if (pan && Math.hypot(pan.x - event.clientX, pan.y - event.clientY) > 4) dragged = true;
  if (pan) ui.viewport.scrollTo(pan.left + pan.x - event.clientX, pan.top + pan.y - event.clientY);
};
ui.image.onlostpointercapture = () => { pan = null; };
window.addEventListener("beforeprint", buildPrintReport);
readDraft().then((draft) => {
  ui.resume.hidden = !draft || Boolean(current) || isBusy;
}).catch(() => {});
setZoom(100);
json("./api/status").then((status) => {
  byId("knowledge-button").hidden = !status.knowledge;
  ui.connection.dataset.plantArchive = String(status.plant_archive === true);
  ui.connection.dataset.online = String(status.available);
  ui.connection.textContent = status.available ? "Анализ доступен" : "Сервер подключён · анализ недоступен";
  if (!status.available) ui.connection.title = "Для анализа проверьте ключ и веса модели.";
}).catch(() => {
  ui.connection.textContent = "Сервер анализа недоступен";
});

const scrollPositions = new WeakMap();
const surfaceButton = action("Поверхности", () => reveal(".surface-map"), "tree-command");
const auditButton = action("Проверки", () => reveal(".audit-findings"), "tree-command");
addSymbol(surfaceButton, "surfaces");
addSymbol(auditButton, "checks");
ui.cardTabs.after(surfaceButton, auditButton);

function clearWorkspace() {
  ui.workspace.querySelector(".route-dock")?.remove();
  byId("properties").hidden = true;
  byId("related").hidden = true;
  ui.details.hidden = false;
}

function renderWorkspace() {
  const draft = displayDraft(current);
  const old = ui.workspace.querySelector(".route-dock");
  const offset = old?.querySelector(".operation-scroll").scrollTop || 0;
  const folded = old?.classList.contains("folded");
  const filter = old?.querySelector("input").checked;
  clearWorkspace();
  surfaceButton.hidden = !draft?.surfaces;
  auditButton.hidden = !draft?.findings;
  const run = activeProcess(current);
  byId("dimension-index")?.remove();
  if (draft) renderDimensionIndex(draft);
  if (!draft || activeTab !== "process") return;
  labelReferences(ui.details, draft);
  const dock = routeTable({ ...run, draft }, chooseOperation);
  ui.workspace.append(dock);
  if (folded) dock.querySelector("button").click();
  if (filter) dock.querySelector("input").click();
  dock.querySelector(".operation-scroll").scrollTop = offset;
  showRelations(selected);
}

function labelReferences(panel, draft) {
  const names = new Map(draft.surfaces?.map(item => [item.id, item.name]));
  const walker = document.createTreeWalker(panel, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode;
    if (text.parentElement.closest("style,script,textarea,option,.search-log")) continue;
    if (text.parentElement.closest(".process-operation-body, .op-properties, .audit-entry, .standard-group") &&
        !text.parentElement.closest("a, .process-evidence, .resource-entry, form")) {
      text.data = engineeringText(text.data);
    }
    if (!/\b(?:(?:pdf|text|sheet)\d+|S\d{2,}|\d{3}\/[A-Z]\d+)\b/.test(text.data)) continue;
    text.data = text.data.replace(/\b(?:pdf|text|sheet)\d+\b/g, id => draft.evidence[id]?.label || "выноска")
      .replace(/\bS\d{2,}\b/g, id => names.get(id) || "поверхность")
      .replace(/\b\d{3}\/[A-Z]\d+\b/g, "ресурс участка");
  }
}

function renderDimensionIndex(draft) {
  const index = node("details");
  index.id = "dimension-index";
  index.append(node("summary", "", "Размеры маршрута"));
  const keys = new Set(draft.surfaces?.flatMap(item => item.dimension_refs));
  for (const key of keys) {
    const item = draft.evidence[key];
    if (!item?.box) continue;
    const link = action(item.label, () => {
      if (activeTab === "report") setTab("process");
      resetOperation();
      locate(key);
    }, "tree-command");
    link.dataset.region = key;
    index.append(link);
  }
  if (index.childElementCount > 1) auditButton.after(index);
}

function resetOperation() {
  byId("properties").hidden = true;
  ui.details.hidden = false;
  ui.workspace.querySelector('[data-operation][aria-selected=true]')?.removeAttribute("aria-selected");
}

function reveal(selector) {
  if (activeTab !== "process") setTab("process");
  const target = ui.details.querySelector(selector);
  if (!target) return;
  resetOperation();
  for (let parent = target; parent; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS") parent.open = true;
  }
  target.scrollIntoView({ block: "start" });
}

function openIssue(issue) {
  reveal(".audit-findings");
  const entry = [...ui.details.querySelectorAll(".audit-findings .audit-entry")]
    .find(item => item.issue === issue || item.issue.members?.includes(issue.members?.[0] || issue));
  if (!entry) return;
  entry.open = true;
  entry.scrollIntoView({ block: "start" });
  locate(issue.drawing_refs.find(key => activeProcess(current).draft.evidence[key]?.box));
}

function showRelations(ref) {
  for (const link of document.querySelectorAll("#dimension-index button")) {
    link.setAttribute("aria-pressed", String(link.dataset.region === ref));
  }
  const strip = byId("related");
  strip.replaceChildren();
  strip.hidden = true;
  const draft = current && activeProcess(current).draft;
  if (!ref || !draft || activeTab === "report") return;
  const { operations, surfaces } = related(draft, ref);
  for (const surface of surfaces) {
    strip.append(action(surface.name, () => {
      reveal("#surface-" + CSS.escape(surface.id));
      locate(ref);
    }));
  }
  for (const op of operations) {
    strip.append(action(op.number + " · " + op.title, () => chooseOperation(op)));
  }
  if (!operations.length) strip.append(node("span", "", "У выноски нет связанной операции в маршруте."));
  strip.hidden = false;
}

function locate(ref) {
  if (!current) return;
  const item = displayDraft(current)?.evidence?.[ref] || current.regions[ref];
  selectRegion(ref, false);
  if (!item?.box) return;
  const [x, y, right, bottom] = item.box;
  const [width, height] = current.size;
  const view = ui.viewport;
  const nativeZoom = width / Math.max(1, ui.sheet.offsetWidth) * zoom;
  const target = Math.min(700, nativeZoom);
  const fitting = nativeZoom * Math.min((view.clientWidth - 48) / (right - x),
    (view.clientHeight - 48) / (bottom - y));
  setZoom(item.lines ? Math.min(fitting, Math.max(zoom, target)) : Math.max(zoom, target));
  view.scrollTo((x + right) / 2 / width * ui.sheet.offsetWidth - view.clientWidth / 2 + 12,
    (y + bottom) / 2 / height * ui.sheet.offsetHeight - view.clientHeight / 2 + 12);
}

function chooseOperation(op) {
  if (activeTab !== "process") setTab("process");
  const run = activeProcess(current);
  const { draft } = run;
  const surfaces = (draft.surfaces || []).filter(item => op.surface_ids?.includes(item.id));
  const keys = [...op.drawing_refs, ...surfaces.flatMap(surfaceRefs)];
  const ref = keys.includes(selected) && draft.evidence[selected]?.box
    ? selected : keys.find(key => draft.evidence[key]?.box);
  const dock = ui.workspace.querySelector(".route-dock");
  if (dock?.classList.contains("folded")) dock.querySelector("button").click();
  for (const row of ui.workspace.querySelectorAll("[data-operation]")) {
    row.setAttribute("aria-selected", String(row.dataset.operation === op.number));
    if (row.dataset.operation === op.number) {
      if (row.hidden) dock.querySelector("input").click();
      row.scrollIntoView({ block: "nearest" });
    }
  }
  const properties = byId("properties");
  properties.replaceChildren(inspector({ ...run, draft: displayDraft(current) }, op, ref, {
    restriction: workRestriction() || (processRequests.has(current) ? "Дождитесь окончания сборки." : ""),
    locate: key => {
      locate(key);
      chooseOperation(op);
    },
    edit: () => reveal("#operation-" + CSS.escape(op.number)),
    issue: openIssue,
  }));
  properties.hidden = false;
  labelReferences(properties, draft);
  ui.details.hidden = true;
  ui.details.parentElement.scrollTop = 0;
  locate(ref);
  if (!ref) ui.caption.textContent = "Нет привязки операции к области чертежа.";
}

ui.image.addEventListener("click", event => {
  if (!current || dragged || edit || ui.image.hasAttribute("data-marking")) return;
  const rect = ui.image.getBoundingClientRect();
  const x = (event.clientX - rect.left) / rect.width * current.size[0];
  const y = (event.clientY - rect.top) / rect.height * current.size[1];
  const items = { ...current.regions, ...activeProcess(current).draft?.evidence };
  const hit = Object.entries(items).filter(([, item]) => {
    if (!item.box) return false;
    const [left, top, right, bottom] = item.box;
    return x >= left && x <= right && y >= top && y <= bottom;
  }).sort(([, a], [, b]) => {
    const area = item => (item.box[2] - item.box[0]) * (item.box[3] - item.box[1]);
    return area(a) - area(b);
  })[0];
  if (!hit) return;
  resetOperation();
  locate(hit[0]);
});

document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
  if (edit) {
    if (!savingEdit) closeEditor();
    return;
  }
  if (!current) return;
  resetOperation();
  selectRegion(null, false);
});
