// Run against a local instance with a saved draft and its original vector PDF.
const assert = require("node:assert/strict");
const { signIn } = require("./keycloak-login.cjs");
const fs = require("node:fs");
const { chromium } = require("playwright");

async function check(browser, url, pdf, json) {
  const draft = JSON.parse(fs.readFileSync(json, "utf8"));
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(60000);
  await page.route("**/api/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (["/api/session", "/api/status", "/api/preview", "/api/process-variants"].includes(path)) return route.continue();
    errors.push("Unexpected request " + path);
    return route.abort();
  });
  await signIn(page, url);
  await page.locator("#upload").setInputFiles(pdf);
  await page.locator("#open-route").waitFor();
  await page.locator("#route-file").setInputFiles(json);
  const rows = page.locator(".operation-scroll tbody tr");
  await rows.first().waitFor();
  assert.equal(await rows.count(), draft.operations.length);
  const warns = () => page.evaluate(() =>
    !window.dispatchEvent(new Event("beforeunload", { cancelable: true })));
  await page.getByRole("button", { name: "Править маршрут" }).click();
  await page.locator(".route-dialog input[name=note]").fill("Пробная правка");
  assert(await warns());
  await page.locator(".route-dialog").getByRole("button", { name: "Отмена" }).click();
  await page.locator(".route-dialog").waitFor({ state: "hidden" });
  assert.equal(await warns(), false);
  const expected = draft.standard.rows;
  const format = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
  for (const [i, record] of expected.entries()) {
    const cells = await rows.nth(i).locator("td").allTextContents();
    assert.equal(cells[0], record.number);
    for (const [key, index] of [["piece", 3], ["setup", 4]]) {
      assert.equal(cells[index], record[key] == null ? "—" : format.format(record[key]));
    }
  }

  const operation = draft.operations.find(op => op.drawing_refs.some(key => draft.evidence[key]?.box));
  const conflicts = new Set(draft.findings.filter(issue => issue.kind === "conflict" &&
    !draft.decisions?.some(item => item.issue === issue.title)).flatMap(issue => issue.operation_numbers));
  const disputed = expected.filter(row => row.piece != null && conflicts.has(row.number) &&
    !draft.standard.modes.assistant.excluded.piece.includes(row.number));
  const missing = expected.find(row => row.piece == null);
  const position = () => page.locator("#viewport").evaluate(view => [view.scrollLeft, view.scrollTop]);
  for (const [width, height] of [[1920, 1080], [1366, 768]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.locator("#present").count(), 0);
    const sections = page.getByRole("button", { name: "Разделы", exact: true });
    const expanded = await page.locator("#sections").isVisible();
    await sections.click();
    assert.equal(await page.locator("#sections").isVisible(), !expanded);
    await sections.click();
    await page.evaluate(() => { location.hash = "demo"; });
    await page.locator("body.present").waitFor();
    if (missing) {
      await page.locator(`[data-operation="${missing.number}"]`).click();
      await page.locator("#properties .piece-guidance").waitFor();
    }
    if (disputed.length) {
      await page.locator(`[data-operation="${disputed[0].number}"]`).click();
      await page.locator("#properties .disputed-warning").waitFor();
    }
    await page.keyboard.press("Escape");
    await page.evaluate(() => { location.hash = ""; });
    await page.locator("body.present").waitFor({ state: "detached" });
    await page.locator(`[data-operation="${operation.number}"]`).click();
    await page.locator("#selection").waitFor();
    await page.waitForFunction(() => document.getElementById("sheet-image").naturalWidth > 0);
    const start = await position();
    assert(await page.evaluate(() => {
      const area = selector => document.querySelector(selector).getBoundingClientRect();
      return document.documentElement.scrollWidth <= innerWidth &&
        area(".drawing-panel").right <= area(".card-panel").left &&
        area(".drawing-panel").bottom <= area(".route-dock").top &&
        area(".route-dock").bottom <= innerHeight;
    }));
    await page.locator("[data-go=report]").click();
    const report = page.locator(".engineer-view");
    await report.waitFor();
    const counts = draft.standard.modes.assistant.coverage;
    const totals = draft.standard.modes.assistant.totals;
    const minutes = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (disputed.length) {
      const text = await report.locator(".disputed-piece").innerText();
      assert(text.includes(minutes.format(disputed.reduce((sum, item) => sum + item.piece, 0))));
      assert(text.includes(disputed.length + " из " + counts.piece));
    }
    assert.deepEqual(await report.locator(".engineer-kpis strong").allTextContents(),
      ["piece", "setup", "unit", "batch"].map(key => totals[key] == null ? "—" : minutes.format(totals[key])));
    assert((await report.locator(".engineer-kpis small").first().innerText())
      .startsWith(counts.piece + " из " + expected.length));
    assert.doesNotMatch(await report.innerText(), /\b(pdf|text|sheet)\d+\b/);
    await page.locator("[data-go=process]").click();
    await page.locator("#properties").waitFor();
    assert.deepEqual(await position(), start);
    await page.keyboard.press("Escape");
    assert(await page.locator("#properties").isHidden());
  }
  const printed = await page.pdf({ format: "A4" });
  assert(printed.length > 10000);
  assert(await page.locator("#print-report").textContent());
  await page.reload();
  await page.locator("#resume").click();
  await page.locator("[data-go=process]").click();
  assert.equal(await rows.count(), expected.length);
  assert.deepEqual(errors, []);
  console.log(pdf, expected.length, "operations OK");
  await page.close();
}

async function main() {
  const [url, ...files] = process.argv.slice(2);
  assert(url && files.length && files.length % 2 === 0, "Pass URL followed by PDF and draft.json pairs");
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    for (let i = 0; i < files.length; i += 2) await check(browser, url, files[i], files[i + 1]);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.name, error.stack.split("\n").find(line => line.includes("at ") && line.includes("check-workspace.cjs")));
  process.exitCode = 1;
});
