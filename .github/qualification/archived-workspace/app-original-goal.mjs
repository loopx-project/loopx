import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {chromium} from "playwright";

const [origin, evidence, initial] = process.argv.slice(2);
const browser = await chromium.launch({headless:true, executablePath:process.env.R2_CHROMIUM_PATH,
  args:["--disable-background-networking","--no-first-run"]});
const browserContext = await browser.newContext({locale:"zh-CN", viewport:{width:1440,height:900}});
await browserContext.route("**/*", route => new URL(route.request().url()).origin === origin
  ? route.continue() : route.abort());
const page = await browserContext.newPage();
page.setDefaultTimeout(22_000);
const observed = {ok:false, requests:[], browser_errors:[]};
page.on("pageerror", error => observed.browser_errors.push(error.message));
page.on("response", response => {
  const path = new URL(response.url()).pathname;
  if ((path.startsWith("/api/actions") || path.startsWith("/api/chat/")) && !path.endsWith("/events") && observed.requests.length < 120)
    observed.requests.push([response.request().method(), path, response.status()]);
});
function waitPost(predicate) {
  return page.waitForResponse(response => response.request().method() === "POST"
    && predicate(new URL(response.url()).pathname), {timeout:40_000});
}
const dashboard = origin + "/chat/?statusUrl=%2Fstatus.json";
try {
  await page.goto(dashboard, {waitUntil:"domcontentloaded"});
  const personal = page.getByRole("navigation", {name:"管家视图"});
  if (!(await personal.count())) {
    const switchLink = page.locator(".personal-manager-link").first();
    if (await switchLink.count()) await switchLink.click();
  }
  await personal.getByRole("button", {name:"对话",exact:true}).click();
  const composer = page.getByLabel("向 LoopX 发送消息");
  await composer.fill(initial);
  const pendingPreview = waitPost(path => path === "/api/actions/preview");
  // Consume rejection below if the UI fails before a request can be sent.
  pendingPreview.catch(() => {});
  await page.getByRole("button", {name:"发送",exact:true}).click();
  const card = page.getByRole("region", {name:"目标草稿"}).last();
  await card.waitFor({timeout:38_000});
  const previewResponse = await pendingPreview;
  observed.preview = await previewResponse.json();
  observed.preview_input = previewResponse.request().postDataJSON();
  assert.ok(previewResponse.ok(), JSON.stringify(observed.preview));
  const proposal = observed.preview.proposal;
  const parameters = proposal.normalized_parameters;
  assert.equal(parameters.permission, "read_only");
  assert.equal(parameters.start_execution, true);
  assert.equal(parameters.workspace_ref, "r2-workspace-fixture");
  assert.equal(parameters.heartbeat.enabled, false);
  assert.equal(proposal.action_kind, "goal.create");
  assert.equal(proposal.status, "preview_ready");
  const creatingPath = "/api/actions/" + proposal.proposal_id + "/apply";
  const start = card.getByRole("button", {name:"创建并开始",exact:true});
  await start.waitFor();
  const applied = waitPost(path => path === creatingPath);
  applied.catch(() => {});
  await start.click();
  const appliedResponse = await applied;
  observed.applied = await appliedResponse.json();
  assert.ok(appliedResponse.ok(), JSON.stringify(observed.applied));
  await card.getByRole("button", {name:"打开首轮对话",exact:true}).waitFor();
  const receipt = observed.applied.proposal.receipt;
  assert.equal(receipt.outcome, "goal_created");
  assert.equal(receipt.original_task_request.todo_id, receipt.resource_ids.todo_ids[0]);
  assert.equal(receipt.original_task_request.session_id, receipt.resource_ids.session_id);
  assert.equal(receipt.original_task_request.agent_id, receipt.resource_ids.managed_agent_id);
  assert.equal(receipt.resource_ids.todo_ids.length, 1);

  await page.reload({waitUntil:"domcontentloaded"});
  await personal.getByRole("button", {name:"对话",exact:true}).click();
  await card.getByRole("button", {name:"打开首轮对话",exact:true}).waitFor();
  assert.equal(observed.requests.filter(([method,path]) => method === "POST" && path === creatingPath).length, 1);
  observed.applied_once_across_reload = true;
  observed.ok = true;
} catch (error) {
  observed.error = String(error);
  observed.url = page.url();
  observed.body = (await page.locator("body").innerText({timeout:1800}).catch(() => "")).slice(-3600);
  throw error;
} finally {
  await writeFile(evidence, JSON.stringify(observed, null, 2) + "\n");
  await browser.close();
}
