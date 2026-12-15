import assert from "node:assert/strict";
import test from "node:test";
import { groupFindings, issueDecision, pieceGuidance } from "../backend/engineer_helper/engineer_view.js";

test("piece guidance selects the transition and ignores missing batch setup", () => {
  const run = { draft: {} };
  const op = { setups: [], calculation: {} };
  const row = { piece: null, missing: ["Источник Тпз", "Установ 1, переход 2 · Проходы"] };
  assert.match(pieceGuidance(run, op, row), /переход 2 · Проходы.*Изменить параметры/);
  assert.equal(pieceGuidance(run, op, { piece: 0 }), "");
  assert.match(pieceGuidance({ ...run, stale: true }, op, row), /Пересоберите/);
});

const drawing = {
  kind: "conflict", source: "drawing", title: "Уточнить количество сфер ⌀12H6. На виде — 5, в требованиях — 6.",
  drawing_refs: ["a", "b"], operation_numbers: ["010"], surface_ids: ["S01"], impact: "Сверить состав",
};
const audit = {
  ...drawing, source: "qwen", title: "Количество сфер ⌀12Н6: 5+1=6",
  drawing_refs: ["b", "c"], operation_numbers: ["015"], impact: "Сверить контроль",
};

test("combine only matching counts and keep both sources and decisions", () => {
  const unrelated = [
    { ...audit, title: "Количество сфер ⌀12H6: 5 или 8" },
    { ...audit, title: "Количество сфер ⌀12h6: 5 или 6" },
    { ...audit, surface_ids: ["S02"] },
    { ...audit, title: "Допуск сфер ⌀12Н6: 5 или 6" },
  ];
  const result = groupFindings([drawing, audit, ...unrelated]);
  assert.equal(result.length, 5);
  assert.deepEqual(result[0].drawing_refs, ["a", "b", "c"]);
  assert.deepEqual(result[0].operation_numbers, ["010", "015"]);
  assert.deepEqual(result[0].members, [drawing, audit]);
  const decision = { issue: audit.title, note: "Сверено" };
  assert.equal(issueDecision({ decisions: [decision] }, result[0]), decision);
  assert.deepEqual(drawing.drawing_refs, ["a", "b"]);
});
