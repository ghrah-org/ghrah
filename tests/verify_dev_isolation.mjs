// SPDX-License-Identifier: Apache-2.0
// 仅使用临时浏览器上下文，不保留日用界面截图和用户资料。
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const [playwright, daily, trial] = process.argv.slice(2);
const { chromium } = createRequire(import.meta.url)(playwright);
const browser = await chromium.launch();
try {
  const contexts = await Promise.all([browser.newContext(), browser.newContext()]);
  const pages = await Promise.all(contexts.map(context => context.newPage()));
  await Promise.all(pages.map(async (page, i) => {
    const url = [daily, trial][i];
    await page.goto(url + "/desktop");
    await page.getByRole("navigation", { name: "Dock" }).waitFor({ timeout: 12000 });
    assert.equal(new URL(page.url()).origin, url);
  }));
  await pages[1].evaluate(() => localStorage.setItem("dev-isolation-check", "trial"));
  assert.equal(await pages[0].evaluate(() => localStorage.getItem("dev-isolation-check")), null);
} finally {
  await browser.close();
}
