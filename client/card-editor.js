export const TITLE_FIELDS = {
  name: "Наименование",
  designation: "Обозначение",
  material_grade: "Материал",
  material_standard: "Стандарт материала",
  scale: "Масштаб",
  mass: "Масса",
};

export const GEAR_FIELDS = {
  module: "Модуль",
  tooth_count: "Число зубьев",
  reference_profile: "Исходный контур",
  shift_coefficient: "Коэффициент смещения",
  accuracy_standard: "ГОСТ степени точности",
  accuracy: "Степень точности",
  pitch_diameter: "Делительный диаметр",
};

export const RECORD_GROUPS = {
  dimensions: ["Размерные подписи", "Размер", "Добавить размер"],
  geometric_tolerances: ["Геометрические допуски", "Геометрический допуск", "Добавить допуск"],
  requirements: ["Технические требования", "Техническое требование", "Добавить требование"],
  roughness: ["Шероховатость", "Шероховатость", "Добавить шероховатость"],
  local_requirements: ["Местные обозначения", "Местное обозначение", "Добавить обозначение"],
};

const STOCK_FORMS = {
  unknown: "Не указана", round: "Круг", sheet: "Лист", strip: "Полоса", casting: "Отливка", other: "Другая",
};

const DIMENSION_KINDS = {
  size: "Линейный размер", external_diameter: "Наружный диаметр",
  hole_diameter: "Диаметр отверстия", angle: "Угол", other: "Другое",
};

export function editorFields(card, { section, index }) {
  if (section === "stamp") {
    return [
      ...Object.entries(TITLE_FIELDS).map(([key, label]) => [key, label, card.title[key]?.raw]),
      ["stock_raw", "Заготовка по чертежу", card.stock?.raw],
      ["stock_form", "Форма заготовки", card.stock?.form || "unknown", { options: STOCK_FORMS }],
      ["cast_mass_kg", "Масса отливки до обработки, кг", card.stock?.cast_mass_kg],
    ];
  }
  if (section === "gear_table") {
    return Object.entries(GEAR_FIELDS).map(([key, label]) => [key, label, card.gear_table?.fields[key]]);
  }
  const item = card[section]?.[index];
  const fields = [["raw", "Как написано на чертеже", item?.raw, { required: true, multiline: section === "requirements" }]];
  if (section === "dimensions" || section === "geometric_tolerances") {
    fields.push(["feature", "К чему относится", item?.feature, { required: true }]);
  }
  if (section === "dimensions") {
    fields.push(
      ["kind", "Вид размера", item?.kind || "size", { options: DIMENSION_KINDS }],
      ["upper", "Верхнее отклонение", item?.deviations?.upper],
      ["lower", "Нижнее отклонение", item?.deviations?.lower],
    );
  }
  return fields;
}

function correctedField(existing, raw) {
  if ((existing?.raw || "") === raw) return existing ?? null;
  return raw ? { raw, region: existing?.region || "", source: "engineer" } : null;
}

export function applyEdit(card, { section, index }, values) {
  const edited = structuredClone(card);
  if (section === "stamp") {
    for (const key of Object.keys(TITLE_FIELDS)) {
      edited.title[key] = correctedField(card.title[key], values[key]);
    }
    const raw = values.stock_raw || (values.stock_form === "casting" ? "Отливка" : "");
    const stock = correctedField(card.stock, raw);
    edited.stock = stock ? { ...stock, form: values.stock_form } : null;
    if (edited.stock && values.stock_form !== card.stock?.form) edited.stock.source = "engineer";
    if (edited.stock) {
      delete edited.stock.cast_mass_kg;
      if (values.stock_form === "casting" && values.cast_mass_kg) {
        edited.stock.cast_mass_kg = values.cast_mass_kg;
        if (values.cast_mass_kg !== card.stock?.cast_mass_kg) edited.stock.source = "engineer";
      }
    }
    return edited;
  }
  if (section === "gear_table") {
    const fields = { ...card.gear_table?.fields };
    for (const key of Object.keys(GEAR_FIELDS)) {
      if (values[key]) fields[key] = values[key];
      else delete fields[key];
    }
    edited.gear_table = Object.keys(fields).length
      ? { ...card.gear_table, region: card.gear_table?.region || "", fields, source: "engineer" }
      : null;
    return edited;
  }
  const items = edited[section] ??= [];
  if (values === null) {
    items.splice(index, 1);
    return edited;
  }
  const item = { ...items[index], raw: values.raw, region: items[index]?.region || "", source: "engineer" };
  if (item.region.startsWith("pdf")) item.original_region = item.region;
  if (values.region) item.region = values.region;
  if (item.raw !== items[index]?.raw || values.region) delete item.pdf_association;
  if (item.pdf_raw && item.raw !== items[index]?.raw) item.text_status = "engineer_reviewed";
  if (section === "dimensions" || section === "geometric_tolerances") item.feature = values.feature;
  if (section === "dimensions") {
    item.kind = values.kind;
    if (values.upper || values.lower) {
      item.deviations = { upper: values.upper, lower: values.lower };
    } else {
      delete item.deviations;
    }
  }
  if (index === null) items.push(item);
  else items[index] = item;
  return edited;
}

export function processChanges(drawing) {
  const { card, original_card: original, regions, source } = drawing;
  if (!original) return null;
  const retained = new Set(card.dimensions.filter(item => item.source !== "engineer").map(item => item.region));
  const removed = original.dimensions
    .filter(item => item.source === "pdf_text" && !retained.has(item.region))
    .map(({ region, raw }) => ({ region, raw }));
  const records = [];
  for (const section of Object.keys(RECORD_GROUPS)) {
    for (const item of card[section] || []) {
      if (item.source !== "engineer") continue;
      const { raw, kind, feature, deviations, region, original_region } = item;
      const box = regions[region]?.box;
      records.push({ section, raw, kind, feature, deviations, region, original_region, box });
    }
  }
  for (const [field, item] of Object.entries(card.title)) {
    if (item?.source === "engineer") records.push({ section: field, raw: item.raw });
  }
  if (card.stock?.source === "engineer") {
    const { raw, form, cast_mass_kg } = card.stock;
    records.push({ section: "stock", raw, form, cast_mass_kg });
  }
  if (card.gear_table?.source === "engineer") {
    for (const [field, raw] of Object.entries(card.gear_table.fields)) {
      records.push({ section: field, raw });
    }
  }
  if (!removed.length && !records.length) return null;
  return { sha256: source.sha256, page: source.page, removed, records };
}

export function dimensionDescription(item) {
  const details = [item.feature];
  if (item.deviations?.upper) details.push(`Верхнее отклонение ${item.deviations.upper}`);
  if (item.deviations?.lower) details.push(`Нижнее отклонение ${item.deviations.lower}`);
  return details.filter(Boolean).join(" · ");
}
