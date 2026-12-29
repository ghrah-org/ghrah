// SPDX-License-Identifier: Apache-2.0
// 每个阶段使用新的浏览器上下文，只访问验收实例。所有输入均为虚构配置。
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const [playwright, url, sample, stage, python, work] = process.argv.slice(2);
const { chromium, expect } = createRequire(import.meta.url)(playwright);
const original = ["baseline", "restored"].includes(stage);
const adding = stage === "candidate";
const added = adding || stage === "resumed" || stage === "restarted";
const shot = join(work, "browser-" + stage + ".png");

function sdk(action, body = {}) {
  const script = fileURLToPath(new URL("./desktop_agentconf.py", import.meta.url));
  return JSON.parse(execFileSync(python, ["-IB", script, work, action], { input: JSON.stringify(body) }));
}

async function settings(page) {
  async function post(action, data = {}) {
    const response = await page.request.post(url + "/api/agentconf/" + action, { data });
    assert.ok(response.ok(), action + " " + response.status());
    assert.ok(!/local-(provider|mcp|header|discovery)-fixture/.test(await response.text()), "配置读面泄漏测试凭据");
    return response.json();
  }
  const status = await post("status");
  const discovery = !original && !sample.endsWith("-web");
  assert.equal(status.browser_actions.includes("provider_discover"), discovery);
  if (stage === "baseline") {
    await post("provider-create", { config: {
      name: "原有连接", provider_type: "openai", base_url: "https://model.invalid/v1", api_key: "local-provider-fixture",
    } });
    await post("endpoint-create", { config: {
      name: "旧模型", provider_name: "原有连接", model_name: "demo", api_format: "openai.chat_completions",
    } });
    const identity = await post("mcp-provider-create", { config: {
      name: "旧工具身份", api_key: "local-mcp-fixture",
      default_binding: { target: "http_header", name: "Authorization", value_template: "Bearer {{auth}}" },
    } });
    await post("mcp-server-create", { config: {
      name: "旧 MCP 服务", transport: "streamable_http",
      settings: { url: "https://tool.invalid/mcp", headers: { "X-Test": "local-header-fixture" } },
      auth: { mode: "provider", provider_id: identity.id, binding_mode: "inherit" },
    } });
  }
  let queries = 0;
  // 真实页面在本次发现请求上使用候选安装代的服务实现，网络读取由固定结果替代。
  await page.route("**/api/agentconf/provider-discover", async route => {
    assert.ok(discovery && adding);
    queries++;
    await route.fulfill({ json: sdk("discover", route.request().postDataJSON()) });
  });
  const button = (area, name) => area.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog", { name: "实例设置", exact: true });
  async function open() {
    await page.goto(url);
    await page.locator(".project-profile .instance-menu-trigger").click();
    await page.getByRole("menuitem", { name: "模型与 MCP 管理" }).click();
    await expect(dialog.locator(".connections-note")).toBeVisible();
  }
  await open();
  if (!original) {
    const card = dialog.getByRole("article").filter({ hasText: "原有连接" });
    await expect(card).toContainText("已配置密钥");
    await button(card, "管理模型").click();
    const manage = dialog.getByRole("dialog", { name: "管理模型供应商" });
    await expect(manage.getByRole("checkbox", { name: "旧模型" })).toBeChecked();
    if (discovery) await expect(button(manage, "重新获取")).toBeEnabled();
    else await expect(manage).toContainText("未开放自动获取");
    await button(manage, "取消").click();
    if (adding) {
      await button(dialog, "添加供应商").click();
      await button(dialog, "阿里云百炼").click();
      const form = dialog.getByRole("dialog", { name: "配置模型供应商" });
      await form.getByLabel("服务入口").selectOption("token-plan-team");
      await expect(form.locator("code")).toHaveText("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1");
      await button(form, "返回选择供应商").click();
      if (await button(dialog, "放弃更改").count()) await button(dialog, "放弃更改").click();
      await button(dialog, "DeepSeek").click();
      await form.getByLabel("密钥", { exact: true }).fill("local-discovery-fixture");
      if (discovery) {
        await button(form, "获取模型列表").click();
        await expect(form).toContainText("匹配能力档案 1");
        await expect(form.getByRole("checkbox", { name: "deepseek-chat" })).toBeChecked();
      } else {
        await form.getByLabel("模型 ID").fill("manual-test");
      }
      await button(form, "保存").click();
      await expect(form).not.toBeVisible();
    }
    if (added) {
      const newCard = dialog.getByRole("article").filter({ hasText: "DeepSeek" });
      await expect(newCard).toContainText(discovery ? "deepseek-chat" : "manual-test");
      await expect(newCard).toContainText("已启用 1 个模型");
    }
    await page.screenshot({ path: shot });
    await button(dialog, "高级管理").click();
  } else await page.screenshot({ path: shot });
  await button(dialog, "原有连接").click();
  const detail = dialog.getByRole("dialog", { name: "提供商详情" });
  await expect(detail.getByLabel("密钥", { exact: true })).toHaveValue("");
  await open();
  await dialog.getByRole("tab", { name: original ? "MCP" : "MCP 供应商", exact: true }).click();
  if (!original) await dialog.getByRole("tab", { name: "MCP 服务", exact: true }).click();
  await expect(button(dialog, "旧 MCP 服务")).toBeVisible();
  await page.screenshot({ path: join(work, "mcp-" + stage + ".png") });
  const identities = [];
  for (const [kind, name] of [["provider","原有连接"], ["endpoint","旧模型"], ["mcp-provider","旧工具身份"], ["mcp-server","旧 MCP 服务"]]) {
    const list = await post(kind + "-list");
    const row = list.items.find(item => item.name === name);
    assert.ok(row && row.revision === 1, kind);
    const item = await post(kind + "-get", { id: row.id });
    if (kind.endsWith("provider")) assert.equal(item.api_key_configured, true);
    if (kind === "endpoint") assert.equal(item.provider_id, identities[0]);
    if (kind === "mcp-server") {
      const resolved = await post("mcp-server-resolve", { id: row.id });
      assert.equal(resolved.auth.provider_id, identities[2]);
      assert.equal(resolved.auth.binding.name, "Authorization");
      assert.equal(item.settings.headers["X-Test"], "**********");
    }
    identities.push(row.id);
  }
  assert.deepEqual(sdk(added ? "added" : "check"), identities);
  assert.equal(queries, adding && discovery ? 1 : 0);
  let saved = null;
  if (added) {
    const provider = (await post("provider-list")).items.find(row => row.name === "DeepSeek");
    const [model] = (await post("endpoint-list", { provider_name: provider.name })).items;
    assert.equal(model.provider_id, provider.id);
    if (discovery) assert.equal(model.capabilities_key, "deepseek/deepseek-chat");
    saved = { provider: provider.id, endpoint: model.id, model: model.model_name, capabilities: model.capabilities_key };
  }
  return { original: identities, added: saved, discovery, queries, credentialsPreserved: true, mcpBinding: "Authorization" };
}

async function editor(page) {
  const formats = [];
  for (const ending of ["LF", "CRLF"]) {
    await page.goto(url + "/desktop");
    const text = "第一行" + (ending === "LF" ? "\n" : "\r\n") + "第二行";
    await page.evaluate(async ({ text, ending }) => {
      const dir = await navigator.storage.getDirectory();
      const handle = await dir.getFileHandle(ending + ".txt", { create: true });
      const stream = await handle.createWritable();
      await stream.write(text);
      await stream.close();
      window.showOpenFilePicker = async () => [handle];
    }, { text, ending });
    await page.getByRole("navigation", { name: "Dock" }).getByRole("button", { name: "文本编辑器", exact: true }).click();
    const app = page.locator(".obs-editor");
    await app.getByRole("button", { name: "打开文件" }).click();
    await expect(app.getByRole("textbox")).toHaveValue("第一行\n第二行");
    const format = app.locator(".obs-editor-format");
    if (original) await expect(format).toHaveCount(0);
    else await expect(format).toHaveText("UTF-8 · " + ending);
    const bytes = await page.evaluate(async () => Array.from(new Uint8Array(await (await (await window.showOpenFilePicker())[0].getFile()).arrayBuffer())));
    assert.deepEqual(bytes, [...Buffer.from(text)]);
    formats.push({ ending, label: await format.allTextContents(), unchanged: true });
    await page.screenshot({ path: join(work, ending + "-" + stage + ".png") });
  }
  return { original: "text-editor", added: null, formats };
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const results = await (sample.endsWith("editor") ? editor(page) : settings(page));
  assert.deepEqual(errors, []);
  console.log(JSON.stringify(results));
} finally {
  await browser.close();
}
