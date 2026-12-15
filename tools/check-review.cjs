// Creates one review in the selected test instance. Use a disposable --work-dir.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { signIn } = require("./keycloak-login.cjs");

const [url, pdf, route] = process.argv.slice(2);
const title = "Вал 1 · проверка " + Date.now();
const click = (page, name) => page.getByRole("button", { name, exact: true }).click();

async function open(page, review = false) {
  await page.locator(review ? "#review-queue" : "#works-button").click();
  const row = page.locator(".work-row").filter({ hasText: title });
  await click(row, "Открыть");
  await page.locator("#works-dialog").waitFor({ state: "hidden" });
  await page.locator(".work-toolbar").waitFor();
}

async function warnsOnExit(page) {
  return page.evaluate(() => !window.dispatchEvent(new Event("beforeunload", { cancelable: true })));
}

async function editAndSubmit(page, version) {
  await page.locator("[data-go=report]").click();
  await page.locator("#report-note").fill("Сверка по листу · версия " + version);
  await click(page, "Сохранить комментарий");
  assert(await warnsOnExit(page));
  await click(page, "Сохранить версию");
  await page.locator("#saved").filter({ hasText: "версия " + version }).waitFor();
  assert.equal(await warnsOnExit(page), false);
  await click(page, "Отправить на проверку");
  await page.locator(".work-status").filter({ hasText: "На проверке" }).waitFor();
  assert(await page.locator("#report-note").evaluate(note => note.readOnly));
  assert(await page.locator("#edit-stamp").isHidden());
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  const errors = [];
  const engineer = await browser.newPage({ viewport: { width: 1366, height: 768 } });
  const senior = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  try {
    for (const page of [engineer, senior]) {
      page.setDefaultTimeout(60000);
      page.on("pageerror", error => errors.push(error.message));
      await page.route("**/api/**", request => {
        const path = new URL(request.request().url()).pathname;
        if (/^\/api\/(session|status|logout|preview|process-variants|checks|work(\/[a-f0-9]{32}(\/(sheet|save|submit|return|approve))?|\/engineers)?)$/.test(path)) {
          return request.continue();
        }
        errors.push(path);
        return request.abort();
      });
    }
    await signIn(engineer, url);
    await signIn(senior, url, "EH_SENIOR");
    assert(await engineer.locator("#review-queue").isHidden());
    assert(await senior.locator("#review-queue").isVisible());
    await senior.locator("#upload").setInputFiles(pdf);
    await senior.locator("#open-route").waitFor();
    await senior.locator("#route-file").setInputFiles(route);
    await senior.locator(".operation-scroll tr[data-operation]").first().waitFor();
    await senior.locator("#share-work").click();
    await senior.locator(".work-form select[name=assignee]").waitFor();
    await senior.locator(".work-form input[name=title]").fill(title);
    const select = senior.locator(".work-form select[name=assignee]");
    const account = (await engineer.locator("#account").innerText()).split(" · ")[0];
    await select.selectOption({ label: account });
    await click(senior, "Создать из локального черновика");
    await senior.locator(".work-toolbar").waitFor();
    await open(engineer);
    await editAndSubmit(engineer, 2);
    console.log("Assigned and submitted v2");
    await open(senior, true);
    await senior.locator("[data-go=process]").click();
    await senior.locator('[data-operation="010"]').click();
    await senior.locator("#selection").waitFor();
    await senior.locator(".work-return summary").click();
    await senior.locator(".work-return .operation-message").waitFor();
    await senior.locator(".work-return select[name=operation]").selectOption("030");
    await senior.locator(".work-return textarea").fill("Уточните отметку сверки.");
    await click(senior, "Вернуть");
    await senior.locator(".work-status").filter({ hasText: "На доработке" }).waitFor();
    await open(engineer);
    await click(engineer.locator(".work-note"), "Операция 030");
    await engineer.locator('[data-operation="030"][aria-selected=true]').waitFor();
    await click(engineer.locator(".work-note"), "Открыть выноску");
    await engineer.locator("#selection").waitFor();
    assert.equal(await engineer.locator("#pick").textContent(), await senior.locator("#pick").textContent());
    await editAndSubmit(engineer, 3);
    await open(senior, true);
    await click(senior, "Утвердить версию");
    await senior.locator(".work-status").filter({ hasText: "Утверждено" }).waitFor();
    await senior.locator("[data-go=report]").click();
    assert.match(await senior.locator(".engineer-view").innerText(), /Утверждена версия 3/);
    await click(senior, "История");
    const events = senior.locator(".work-history-entry");
    await events.getByRole("button", { name: "Операция 030" }).waitFor();
    assert.equal(await events.count(), 8);
    await click(events.filter({ hasText: "Возврат на доработку" }), "Открыть версию 2");
    await senior.locator("#works-dialog").waitFor({ state: "hidden" });
    await senior.locator("[data-go=report]").click();
    assert.match(await senior.locator(".engineer-view").innerText(), /История · версия 2/);
    assert.equal(await senior.locator("#report-note").inputValue(), "Сверка по листу · версия 2");
    console.log("Returned with callout, resubmitted and approved v3. History v2 intact.");
    assert(await senior.evaluate(async () => Boolean(await (await import("/draft.js")).readDraft())));
    await senior.locator("#logout").click();
    await senior.locator("#kc-logout").click();
    await senior.locator("#login").waitFor();
    assert(await senior.locator("main").isHidden());
    await signIn(senior, url);
    await senior.waitForFunction(() => document.getElementById("connection").dataset.online);
    assert(await senior.locator("#resume").isHidden());
    assert.equal(await senior.evaluate(async () => (await import("/draft.js")).readDraft()), undefined);
    assert.deepEqual(errors, []);
    console.log("Logout and same-browser account isolation OK");
  } finally {
    for (const page of [senior, engineer]) {
      if (!page.isClosed()) {
        for (const message of await page.locator("#works-error:visible, #notice[data-error=true]:visible").allTextContents()) console.log(message);
      }
    }
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.name, error.stack.split("\n").find(line => line.includes("at ") && line.includes("check-review.cjs")));
  process.exitCode = 1;
});
