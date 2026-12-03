import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {chromium} from "playwright";

const [origin, evidence, goal, sessionId, expected] = process.argv.slice(2);
const chrome = await chromium.launch({headless:true, executablePath:process.env.R2_CHROMIUM_PATH,
  args:["--disable-background-networking","--no-first-run"]});
const context = await chrome.newContext({locale:"zh-CN", viewport:{width:1440,height:900}});
await context.route("**/*", route => new URL(route.request().url()).origin === origin
  ? route.continue() : route.abort());
const page = await context.newPage();
page.setDefaultTimeout(18_000);
const observed = {ok:false, native_turn_writes:0};
page.on("request", request => {
  if (new URL(request.url()).pathname.endsWith("/native-turn") && request.method() !== "GET") observed.native_turn_writes += 1;
});
async function readConversation(language) {
  await page.getByText("已记录原始任务。", {exact:true}).waitFor();
  await page.getByText(expected, {exact:true}).waitFor();
  assert.equal(await page.getByText(expected, {exact:true}).count(), 1);
  const status = page.locator(".goal-loopx-task-check[data-status='passed']");
  await status.waitFor();
  const text = await status.innerText();
  if (language === "zh-CN") {
    assert.match(text, /最近一次独立检查已通过/);
    observed.quota_visible_zh = text.includes("本次完成消耗 1 次运行额度");
  } else {
    assert.match(text, /Latest independent check passed/);
    observed.quota_visible_en = text.includes("1 quota slot used for this completion");
  }
  return text;
}
try {
  await page.goto(origin + "/chat/?statusUrl=%2Fstatus.json", {waitUntil:"domcontentloaded"});
  const manager = page.getByRole("navigation", {name:"管家视图"});
  if (!(await manager.count())) {
    const managerLink = page.locator(".personal-manager-link").first();
    if (await managerLink.count()) await managerLink.click();
  }
  await manager.getByRole("button", {name:"对话", exact:true}).click();
  const card = page.getByRole("region", {name:"目标草稿"}).last();
  const readback = page.waitForResponse(response =>
    response.request().method() === "GET" && new URL(response.url()).pathname === "/api/chat/sessions/" + sessionId
      && response.status() === 200);
  readback.catch(() => {});
  await card.getByRole("button", {name:"打开首轮对话", exact:true}).click();
  await readback;
  observed.desktop_status = await readConversation("zh-CN");
  const selected = new URL(page.url());
  assert.equal(selected.searchParams.get("goalId"), goal);
  observed.original_session_readback = sessionId;
  observed.verified_result_visible_in_original_conversation = true;
  await page.reload({waitUntil:"domcontentloaded"});
  assert.equal(await readConversation("zh-CN"), observed.desktop_status);
  observed.reload_readback = true;
  await page.setViewportSize({width:390,height:844});
  observed.narrow_status = await readConversation("zh-CN");
  observed.narrow_quota_visible_zh = observed.narrow_status.includes("本次完成消耗 1 次运行额度");
  await page.setViewportSize({width:1440,height:900});
  await page.getByRole("navigation", {name:"Goal 视图"}).getByRole("button", {name:"任务",exact:true}).click();
  await page.getByRole("group", {name:"任务状态筛选"}).getByRole("button", {name:"已完成",exact:true}).click();
  await page.getByText("按完成标准推进：检查 squares.json 的平方值并返回原文件的证据编号", {exact:false}).first().waitFor();
  observed.original_todo_visible_in_completed_filter = true;
  await page.evaluate(() => localStorage.setItem("loopx-pw-locale", "en"));
  await page.goto(selected.toString(), {waitUntil:"domcontentloaded"});
  observed.english_status = await readConversation("en");
  await page.reload({waitUntil:"domcontentloaded"});
  assert.equal(await readConversation("en"), observed.english_status);
  assert.equal(observed.native_turn_writes, 0);
  observed.ok = true;
} catch (error) {
  observed.error = String(error);
  observed.url = page.url();
  observed.body = (await page.locator("body").innerText({timeout:1200}).catch(() => "")).slice(-3300);
  throw error;
} finally {
  await writeFile(evidence, JSON.stringify(observed, null, 2) + "\n");
  await chrome.close();
}
