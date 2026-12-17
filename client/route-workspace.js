import { distinctRefs, missingDetails, openConflicts, pieceGuidance } from "./engineer-view.js";

const formatter = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
const number = value => value == null ? "—" : formatter.format(value);
const origins = { estimate: "Оценка", calculated: "По источнику", incomplete: "Нужны данные" };

function element(tag, text, css = "") {
  const item = document.createElement(tag);
  item.className = css;
  if (text != null) item.textContent = text;
  return item;
}

function button(label, click) {
  const item = element("button", label, "button small");
  item.type = "button";
  item.onclick = click;
  return item;
}

export function surfaceRefs(surface) {
  return ["dimension_refs", "tolerance_refs", "roughness_refs", "requirement_refs", "nitriding_refs"]
    .flatMap(key => surface[key] || []);
}

export function related(draft, ref) {
  const surfaces = (draft.surfaces || []).filter(item => surfaceRefs(item).includes(ref));
  const operations = draft.operations.filter(op => op.drawing_refs.includes(ref) ||
    surfaces.some(surface => surface.operation_numbers.includes(op.number) || op.surface_ids?.includes(surface.id)));
  return { surfaces, operations };
}

function machine(op) {
  const sources = op.machines.map(id => op.sources.find(item => item.id === id)?.text).filter(Boolean);
  return sources.map(text => {
    const model = text.match(/Модель:\s*([^·]+)/i)?.[1];
    const parts = text.split(" · ");
    return model?.trim() || (/^\d+$/.test(parts.at(-1)) ? parts.at(-2) : parts.at(-1));
  }).join(", ") || op.machine_note || "—";
}

function standard(run) {
  if (run.stale || run.draft.decisions_pending) return null;
  return run.draft.standard;
}

export function routeTable(run, choose) {
  const { draft, review } = run;
  const data = standard(run);
  const dock = element("section", null, "route-dock");
  const bar = element("div", null, "route-bar");
  const toggle = button("Свернуть", () => {
    const hidden = dock.classList.toggle("folded");
    toggle.textContent = hidden ? "Развернуть" : "Свернуть";
    toggle.setAttribute("aria-expanded", String(!hidden));
  });
  const count = data?.modes?.assistant?.coverage;
  const total = draft.operations.length;
  const state = run.stale || draft.decisions_pending ? "Требуется пересборка"
    : draft.localReview ? "Сверено локально" : "Черновик";
  const filter = element("label", "Требуют проверки");
  const check = element("input");
  check.type = "checkbox";
  filter.prepend(check);
  bar.append(element("strong", "Маршрут · " + state),
    element("span", "С учётом оценок", "mode-note"),
    element("span", count ? `Полное Тшт  ${count.piece} из ${total}   ·   Тпз  ${count.setup} из ${total}` : total + " операций"),
    filter, toggle);
  const scroll = element("div", null, "operation-scroll");
  const grid = element("table");
  const head = grid.createTHead().insertRow();
  for (const title of ["№", "Операция", "Станок", "Тшт, мин", "Тпз, мин", "Основание Тшт", "Проверка"]) {
    head.append(element("th", title));
  }
  const body = grid.createTBody();
  const empty = element("p", "Все операции сверены. Снимите фильтр «Требуют проверки», чтобы увидеть весь маршрут.", "empty");
  empty.hidden = true;
  for (const op of draft.operations) {
    const row = body.insertRow();
    const time = data?.rows?.find(item => item.number === op.number);
    const conflict = openConflicts(draft, op.number).length;
    const verified = review?.[op.number] && !run.stale && !draft.decisions_pending;
    const state = conflict ? "Противоречие" : verified ? "Сверено" : op.hold ? "Согласовать" : "На сверку";
    row.dataset.operation = op.number;
    row.dataset.check = conflict ? "conflict" : verified ? "done" : "review";
    row.tabIndex = 0;
    row.onclick = () => choose(op);
    row.onkeydown = event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(op);
      }
      if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
      event.preventDefault();
      const visible = [...body.rows].filter(item => !item.hidden);
      const next = visible[visible.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1)];
      next?.focus();
      next?.click();
    };
    for (const text of [String(op.number).padStart(3, "0"), op.title, machine(op), number(time?.piece),
      number(time?.setup), origins[time?.states?.piece] || "Нужны данные", state]) {
      const cell = row.insertCell();
      cell.textContent = text;
      cell.title = text;
    }
  }
  check.onchange = () => {
    for (const row of body.rows) row.hidden = check.checked && row.dataset.check === "done";
    empty.hidden = !check.checked || [...body.rows].some(row => !row.hidden);
  };
  scroll.append(grid, empty);
  dock.append(bar, scroll);
  return dock;
}

export function inspector(run, op, ref, actions) {
  const { draft } = run;
  const time = standard(run)?.rows?.find(item => item.number === op.number);
  const panel = element("div", null, "op-properties");
  const surface = (draft.surfaces || []).filter(item => op.surface_ids?.includes(item.id));
  const relevant = surface.filter(item => surfaceRefs(item).includes(ref));
  const label = draft.evidence[ref]?.label;
  const heading = element("div", null, "op-heading");
  heading.append(element("strong", op.number + " · " + op.title), button("Все параметры", actions.edit));
  panel.append(heading);
  if (label) {
    const link = button(label, () => actions.locate(ref));
    link.textContent = "Показать на чертеже · " + label;
    panel.append(link);
    if (relevant.length) panel.append(element("p", relevant.map(item => item.name).join(", ")));
  } else panel.append(element("p", "У операции нет выноски с координатами."));
  const issues = openConflicts(draft, op.number);
  if (issues.length) panel.append(button("Противоречия · " + issues.length, () => actions.issue(issues[0])));
  if (op.hold) panel.append(element("p", op.hold, "caution"));
  const grid = element("div", null, "op-values");
  for (const [key, title] of [["piece", "Тшт"], ["setup", "Тпз"], ["unit", "Тшт-к"]]) {
    const value = element("div", title + ", мин");
    value.append(element("strong", number(time?.[key])), element("small", origins[time?.states?.[key]] || "Нужны данные"));
    grid.append(value);
  }
  panel.append(grid);
  if (issues.length && time?.piece != null) {
    panel.append(element("p", "Предварительная оценка. Исходные данные требуют согласования.", "action-reason disputed-warning"));
  }
  const guidance = pieceGuidance(run, op, time, actions.restriction);
  if (guidance) panel.append(element("p", guidance, "action-reason piece-guidance"));
  if (time?.batch_size) panel.append(element("p", "Партия · " + number(time.batch_size) + " шт.   ·   Тпз на партию"));
  function group(title, opened) {
    const section = element("details");
    section.open = opened;
    section.append(element("summary", title));
    panel.append(section);
    return section;
  }
  const parameters = group("Параметры", true);
  for (const setup of op.setups || []) {
    parameters.append(element("strong", setup.name));
    for (const text of setup.transitions) {
      const line = element("p", text.replace(/ · S\d+ · /g, " · "));
      if (label && text.includes(label)) line.className = "current-transition";
      parameters.append(line);
    }
  }
  if (!op.setups?.length) parameters.append(element("p", op.action));
  const equipment = group("Оборудование и инструмент", true);
  const tools = op.tools.map(id => op.sources.find(item => item.id === id)?.name).filter(Boolean);
  const machineName = machine(op);
  equipment.append(element("strong", machineName === "—" ? "Станок не указан" : machineName),
    element("p", time?.tools?.join(", ") || tools.join(", ") || op.tool_note || "Инструмент не указан"));
  const basis = group("Основания", true);
  const { primary, dependent } = missingDetails(time?.missing);
  for (const warning of [...(time?.warnings || []), ...(primary.length ? primary : dependent).slice(0, 3)]) {
    basis.append(element("p", warning, "caution"));
  }
  const step = op.calculation?.fields?.setups?.[0]?.transitions?.[0];
  const feed = step?.assumptions?.feed;
  if (feed?.reason) basis.append(element("p", "Допущение · подача " + number(feed.value) + " " + feed.unit), element("p", feed.reason));
  for (const id of op.machines) {
    const item = op.sources.find(source => source.id === id);
    if (item?.document) basis.append(element("p", [item.document, item.page && "с. " + item.page].filter(Boolean).join(" · ")));
  }
  const refs = distinctRefs(op.drawing_refs, draft.evidence);
  if (basis.childElementCount === 1) basis.remove();
  if (!refs.length) return panel;
  const links = group("Выноски · " + refs.length, false);
  for (const key of refs) {
    const item = draft.evidence[key];
    if (item?.box) links.append(button(item.label, () => actions.locate(key)));
    else if (item?.label) links.append(element("p", item.label + " · без координат"));
  }
  return panel;
}
