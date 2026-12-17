import assert from "node:assert/strict";
import test from "node:test";
import {
  disputedPiece, engineeringText, groupFindings, issueDecision, missingDetails, parameterTitle, pieceGuidance,
} from "../backend/engineer_helper/engineer_view.js";

test("calculation labels preserve setup, transition and pass, leaving designations intact", () => {
  assert.equal(parameterTitle("step.2.3.pass.4.feed"), "Установ 2, переход 3 · Проход 4 · Подача");
  assert.equal(parameterTitle("action.mount", [{ action: "mount", name: "Установить вал" }]), "Установить вал");
  assert.equal(engineeringText("setup.1.prepare · Нет значения"), "Установ 1 · Подготовка · Нет значения");
  assert.equal(engineeringText("piece · Нет значения"), "Тшт · Нет значения");
  assert.equal(engineeringText("needs_review"), "требуется проверка");
  const raw = "Ø140h7 · M12-6H · HSSE-TiN · 1К625 · operation.pdf · https://example.org/step.1.1.speed";
  assert.equal(engineeringText(raw), raw);
});

test("missing inputs are grouped separately from downstream calculation errors", () => {
  const lines = Object.freeze([
    "Установ 1, переход 1 · Проходы", "Установ 1, переход 1 · Проходы",
    "Установ 1, переход 1 · Подвод, мм", "Установ 1, переход 2 · Проходы",
    "step.1.1.main · Нет значения", "piece · Нет значения",
  ]);
  const { primary, dependent } = missingDetails(lines);
  assert.deepEqual(primary, ["Установ 1, переход 1 · Проходы · Подвод, мм", "Установ 1, переход 2 · Проходы"]);
  assert.deepEqual(dependent, ["Установ 1, переход 1 · Основное время · Нет значения", "Тшт · Нет значения"]);
  const reason = pieceGuidance({ draft: {} }, { setups: [], calculation: {} }, { missing: ["step.1.2.speed · Нет значения"] });
  assert.match(reason, /переход 2 · Скорость резания/);
});

test("piece guidance selects the transition and ignores missing batch setup", () => {
  const run = { draft: {} };
  const op = { setups: [], calculation: {} };
  const row = { piece: null, missing: ["Источник Тпз", "Установ 1, переход 2 · Проходы"] };
  assert.match(pieceGuidance(run, op, row), /переход 2 · Проходы.*Изменить параметры/);
  assert.equal(pieceGuidance(run, op, { piece: 0 }), "");
  assert.match(pieceGuidance({ ...run, stale: true }, op, row), /Пересоберите/);
});

test("count each disputed operation once and omit excluded, absent and resolved times", () => {
  const draft = {
    standard: {
      rows: [2, 1, null, 3, 5].map((piece, i) => ({ number: String(i), piece })),
      modes: { assistant: { excluded: { piece: ["3"] }, totals: { piece: 8 } } },
    },
    findings: [
      { kind: "conflict", title: "A", operation_numbers: ["0", "2", "3"] },
      { kind: "conflict", title: "B", operation_numbers: ["0"] },
      { kind: "conflict", title: "C", operation_numbers: ["1"] },
      { kind: "coverage", title: "D", operation_numbers: ["4"] },
    ],
    decisions: [{ issue: "C", note: "Сверено" }],
  };
  assert.deepEqual(disputedPiece(draft), { numbers: ["0"], minutes: 2, share: 0.25 });
  draft.standard.modes.assistant.totals.piece = null;
  assert.equal(disputedPiece(draft).share, null);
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
