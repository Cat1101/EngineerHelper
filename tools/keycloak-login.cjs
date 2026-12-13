const assert = require("node:assert/strict");

async function signIn(page, url, prefix = "EH") {
  const username = process.env[prefix + "_USER"];
  const password = process.env[prefix + "_PASSWORD"];
  const issuer = new URL(process.env.OIDC_ISSUER);
  assert(username && password, "Set " + prefix + "_USER and " + prefix + "_PASSWORD");
  await page.goto(url);
  await page.locator('#login[href="/auth/login"]').click();
  await page.waitForURL(target => target.origin === issuer.origin &&
    target.pathname.startsWith(issuer.pathname + "/"));
  await page.locator("#username").fill(username);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await page.waitForURL(new URL("/", url).href);
  await page.locator("main:not([hidden])").waitFor();
}

module.exports = { signIn };
