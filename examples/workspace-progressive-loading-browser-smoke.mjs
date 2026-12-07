#!/usr/bin/env node
// A delayed or failed Goal must not hide the Workspace or its ready peers.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanupBrowserSmoke, launchBrowser, loadPlaywright, waitForHttp } from "./dashboard-browser-smoke-support.mjs";
import { resolveTestPython } from "../scripts/test-python.mjs";
import { legacyDashboardPath } from "./legacy-dashboard-paths.mjs";
const root = fileURLToPath(new URL("../", import.meta.url));
process.env.LOOPX_PLAYWRIGHT_PACKAGE ??= legacyDashboardPath(root, "node_modules/playwright");
const require = createRequire(import.meta.url);
const port = Number(process.env.LOOPX_PROGRESSIVE_PORT ?? "5204");
const origin = `http://127.0.0.1:${port}`;
const directory = { ok: true, schema_version: "loopx_workspace_directory_v1", registry_revision: "r1",
  goals: ["slow", "ready", "retry", "archived"].map((id) => ({ id, display_name: `${id} project`, activation_state: id === "archived" ? "stopped" : "active", registry_member: true })) };
function snapshot(id, readyText = "Review public evidence") {
  const payload = structuredClone(require(resolve(root, "examples/status.example.json")));
  payload.run_history.goals = [{ ...payload.run_history.goals[0], id, display_name: `${id} project`, activation_state: id === "archived" ? "stopped" : "active", registry_member: true }];
  for (const item of payload.attention_queue.items) item.goal_id = id;
  if (id === "ready") {
    const native = { done: false, text: readyText, todo_id: "todo_native_ready" };
    payload.attention_queue.items[0].agent_todos.items.unshift(native);
    payload.attention_queue.items[0].project_asset = {
      owner: "agent", gate: "none", next_action: "review", stop_condition: "accepted",
      agent_todos: { items: [{ ...native, index: null }],
        recent_completed_advancement_items: [{ ...native, text: "Completed public evidence", todo_id: "todo_native_done", done: true }] },
    };
    payload.todo_index.items.unshift({ ...native, index: null, goal_id: id });
  }
  payload.workspace_registry_revision = directory.registry_revision;
  return payload;
}
const server = spawn(resolveTestPython(), ["-m", "http.server", String(port), "--bind", "127.0.0.1", "--directory", resolve(root, "loopx/web")], { stdio: "ignore" });
let browser;
let releaseSlow;
const slowGate = new Promise((done) => { releaseSlow = done; });
try {
  await waitForHttp(`${origin}/chat/`);
  browser = process.env.LOOPX_PROGRESSIVE_ENGINE === "webkit"
    ? await loadPlaywright().webkit.launch({ headless: true })
    : process.platform === "win32" ? await loadPlaywright().chromium.launch({ headless: true })
    : await launchBrowser(loadPlaywright().chromium);
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  let readyFailures = 1;
  let retryFails = true;
  let revisionMismatch = false;
  let active = 0;
  let peak = 0;
  const requested = [];
  await page.route("**/status.json*", async (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("view") === "workspace-directory") {
      return route.fulfill({ json: directory });
    }
    const id = url.searchParams.get("goal_id");
    assert.ok(id, "supported server must not receive an aggregate status request");
    requested.push(id); active++; peak = Math.max(peak, active);
    if (id === "slow") await slowGate;
    active--;
    if (id === "ready" && readyFailures-- > 0) return route.fulfill({ status: 503, json: { ok: false } });
    return route.fulfill(id === "retry" && retryFails ? { status: 503, json: { ok: false } } : { json: revisionMismatch && id === "retry" ? { ...snapshot(id), workspace_registry_revision: "changed" } : snapshot(id) });
  });
  await page.route("**/api/**", (route) => route.fulfill({ status: 503, json: { ok: false } }));
  const start = Date.now();
  await page.goto(`${origin}/chat/?statusUrl=${encodeURIComponent(`${origin}/status.json`)}`);
  await page.locator('.personal-goal-link').filter({ hasText: "ready project" }).waitFor();
  const directoryMs = Date.now() - start;
  await page.locator('.personal-goal-link').filter({ hasText: "ready project" }).click();
  await page.waitForFunction(() => !document.querySelector('[data-testid="goal-status-loading"]'));
  assert.equal(await page.locator('.personal-goal-link').filter({ hasText: "slow project" }).innerText().then((s) => /加载|Loading/.test(s)), true);
  await page.locator('.personal-goal-link').filter({ hasText: "retry project" }).click();
  await page.getByTestId("goal-status-loading").getByRole("button").waitFor();
  assert.ok(requested.includes("retry"), "a blocked first Goal must not block the queue");
  assert.equal(requested.filter((id) => id === "retry").length, 3, "ordinary 5xx retains three attempts");
  const out = resolve(root, "output/playwright/workspace-progressive");
  await mkdir(out, { recursive: true });
  await page.screenshot({ path: resolve(out, "partial-desktop.png") });
  releaseSlow();
  await page.waitForFunction(() => [...document.querySelectorAll('.personal-goal-link')].find((el) => el.textContent.includes('slow project'))?.textContent.match(/加载|Loading/) === null);
  await page.waitForFunction(() => [...document.querySelectorAll('.personal-goal-link')].find((el) => el.textContent.includes('ready project'))?.textContent.match(/加载|Loading/) === null);
  retryFails = false;
  revisionMismatch = true;
  const beforeRevisionRetry = requested.filter((id) => id === "retry").length;
  const revisionRead = page.waitForResponse((response) => new URL(response.url()).searchParams.get("goal_id") === "retry"
    && requested.filter((id) => id === "retry").length >= beforeRevisionRetry + 2);
  await page.getByTestId("goal-status-loading").getByRole("button").click();
  await revisionRead;
  await page.getByTestId("goal-status-loading").getByRole("button").waitFor();
  revisionMismatch = false;
  await page.getByTestId("goal-status-loading").getByRole("button").click();
  await page.getByTestId("goal-status-loading").waitFor({ state: "hidden" });
  assert.ok(requested.filter((id) => id === "ready").length >= 2, "a transient service error should recover automatically");
  assert.ok(!requested.includes("archived"), "stopped history must not compete with the active first screen");
  await page.locator(".personal-stopped-goals summary").click();
  await Promise.all([
    page.waitForResponse((response) => response.url().includes("goal_id=archived")),
    page.locator('.personal-goal-link').filter({ hasText: "archived project" }).click(),
  ]);
  await page.getByTestId("goal-status-loading").waitFor({ state: "hidden" });
  assert.ok(requested.includes("archived"), "selected stopped Goal loads on demand");
  assert.ok(peak <= 2, `bounded fanout exceeded: ${peak}`);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: resolve(out, "ready-mobile.png") });
  assert.deepEqual(errors, []);
  for (const locale of ["zh-CN", "en"]) {
    const accessPage = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    await accessPage.addInitScript((value) => localStorage.setItem("loopx-pw-locale", value), locale);
    accessPage.on("pageerror", (error) => errors.push(error.message));
    const accessDirectory = { ...directory, goals: ["ready", "access"].map((id) => ({
      id, display_name: `${id} project`, activation_state: "active", registry_member: true,
    })) };
    const counts = { ready: 0, access: 0 };
    let denied = true;
    let readyText = "Review public evidence";
    let historyText = "Completed public evidence";
    let historyRequests = 0;
    await accessPage.route("**/status.json*", (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.has("view")) return route.fulfill({ json: accessDirectory });
      const id = url.searchParams.get("goal_id");
      assert.ok(id in counts);
      counts[id]++;
      return route.fulfill(id === "access" && denied
        ? { status: 500, json: { ok: false, error_code: "workspace_status_access_denied" } }
        : { json: snapshot(id, readyText) });
    });
    await accessPage.route("**/api/**", (route) => route.fulfill({ status: 503, json: { ok: false } }));
    await accessPage.route("**/api/chat/completed-todos?*", (route) => {
      historyRequests++;
      return route.fulfill({ json: { ok: true, total: 1, next_cursor: null, items: [{
        todo_id: "todo_native_done", text: historyText, claimed_by: null,
        evidence: "Verified public evidence", priority: "P2", task_class: "advancement_task", done: true, status: "done",
      }] } });
    });
    await accessPage.goto(`${origin}/chat/`);
    await accessPage.locator(".personal-goal-link").filter({ hasText: "ready project" }).click();
    await accessPage.getByTestId("goal-status-loading").waitFor({ state: "hidden" });
    await accessPage.locator(".personal-goal-link").filter({ hasText: "access project" }).click();
    const panel = accessPage.getByTestId("goal-status-loading");
    await panel.getByRole("button").waitFor();
    assert.match(await panel.innerText(), locale === "en" ? /account running that source/ : /来源运行账户/);
    await accessPage.screenshot({ path: resolve(out, `access-${locale}-desktop.png`) });
    await accessPage.setViewportSize({ width: 390, height: 844 });
    await accessPage.screenshot({ path: resolve(out, `access-${locale}-mobile.png`) });
    // Outwait the first backoff: terminal access failures must not retry themselves.
    await accessPage.waitForTimeout(1_200);
    assert.deepEqual(counts, { ready: 1, access: 1 });
    await accessPage.setViewportSize({ width: 1440, height: 960 });
    // A workspace refresh must observe external Todo changes even while a
    // different Goal still fails. Directory lifecycle identity is unchanged.
    await accessPage.locator(".personal-goal-link").filter({ hasText: "ready project" }).click();
    await accessPage.locator(".personal-goal-tabs").getByRole("button", { name: locale === "en" ? "Tasks" : "任务", exact: true }).click();
    await accessPage.locator('[data-goal-panel="tasks"]').getByText(readyText, { exact: true }).waitFor();
    const history = accessPage.getByTestId("completed-task-lane");
    await history.getByText(historyText, { exact: true }).waitFor();
    await accessPage.getByRole("button", { name: locale === "en" ? "List" : "列表", exact: true }).click();
    const expandHistory = history.getByRole("button", { name: locale === "en" ? /Completed/ : /已完成/ }).first();
    await expandHistory.click();
    assert.equal(await expandHistory.getAttribute("aria-expanded"), "true");
    const beforeHistoryRefresh = historyRequests;
    readyText = "Review updated public evidence";
    historyText = "Updated completed public evidence";
    await accessPage.getByRole("button", { name: locale === "en" ? "Refresh status" : "刷新状态", exact: true }).click();
    await accessPage.locator('[data-goal-panel="tasks"]').getByText(readyText, { exact: true }).waitFor({ timeout: 5_000 });
    await history.getByText(historyText, { exact: true }).waitFor();
    assert.equal(await history.getByText("Completed public evidence", { exact: true }).count(), 0);
    assert.equal(await expandHistory.getAttribute("aria-expanded"), "true", "refresh preserves list expansion");
    assert.ok(historyRequests > beforeHistoryRefresh, "full refresh opens a fresh history cursor even at equal count");
    assert.deepEqual(counts, { ready: 2, access: 2 }, "workspace refresh re-reads successful peers despite a failed Goal");
    await accessPage.locator(".personal-goal-link").filter({ hasText: "access project" }).click();
    denied = false;
    await panel.getByRole("button").click();
    await panel.waitFor({ state: "hidden" });
    assert.deepEqual(counts, { ready: 2, access: 3 }, "manual retry preserves successful peers at the same revision");
    denied = true;
    await accessPage.getByRole("button", { name: locale === "en" ? "Refresh status" : "刷新状态", exact: true }).click();
    await panel.getByRole("button").waitFor();
    assert.deepEqual(counts, { ready: 3, access: 4 }, "a failed re-read exposes its error instead of presenting the retained snapshot as current");
    await accessPage.close();
  }
  // An active-first fallback is incomplete even when it contains no Goals.
  // Loading or failed stopped history cannot disprove a bookmarked Goal.
  for (const activeIds of [[], ["ready"]]) {
    const archivePage = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    archivePage.on("pageerror", (error) => errors.push(error.message));
    let releaseArchive;
    const archiveGate = new Promise((done) => { releaseArchive = done; });
    let archiveFails = true;
    let mutations = 0;
    const scoped = (scope) => {
      const ids = scope === "stopped" ? ["archived"] : activeIds;
      const payload = snapshot("archived");
      payload.run_history.goals = ids.flatMap((id) => snapshot(id).run_history.goals);
      payload.attention_queue.items = [];
      payload.todo_index.items = [];
      payload.goal_projection = { schema_version: "loopx_goal_projection_scope_v0", scope,
        complete: false, projected_goal_count: ids.length, registry_goal_count: activeIds.length + 1,
        registry_revision: directory.registry_revision };
      return payload;
    };
    await archivePage.route("**/status.json*", async (route) => {
      const query = new URL(route.request().url()).searchParams;
      if (query.has("view")) return route.fulfill({ status: 404 });
      const scope = query.get("goal_activation");
      assert.ok(scope === "active" || scope === "stopped");
      if (scope === "stopped") {
        await archiveGate;
        if (archiveFails) return route.fulfill({ status: 503, json: { ok: false } });
      }
      return route.fulfill({ json: scoped(scope) });
    });
    await archivePage.route("**/api/**", (route) => {
      if (route.request().method() !== "GET") mutations++;
      return route.fulfill({ status: 503, json: { ok: false } });
    });
    try {
      await archivePage.goto(`${origin}/chat/?goalId=archived&view=research`);
      await archivePage.locator(".personal-stopped-goals").waitFor();
      await archivePage.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
      await archivePage.screenshot({ path: resolve(out, `stopped-loading-${activeIds.length}.png`) });
      assert.equal(new URL(archivePage.url()).searchParams.get("goalId"), "archived", "pending history must preserve the deep link, including an empty active projection");
      releaseArchive();
      await archivePage.locator(".personal-stopped-goal-error button").waitFor();
      assert.equal(new URL(archivePage.url()).searchParams.get("goalId"), "archived", "failed history is unknown, not an absent Goal");
      archiveFails = false;
      await archivePage.locator(".personal-stopped-goal-error button").click();
      await archivePage.locator(".personal-channel-title h1").filter({ hasText: "archived project" }).waitFor();
      assert.equal(new URL(archivePage.url()).searchParams.get("view"), "research");
      assert.match(await archivePage.locator(".personal-channel-title h1").innerText(), /archived project/);
      assert.match(await archivePage.locator('.personal-goal-tabs button[aria-current="page"]').innerText(), /研究|Research/);
      await archivePage.screenshot({ path: resolve(out, `stopped-recovered-${activeIds.length}.png`) });
      await archivePage.setViewportSize({ width: 390, height: 844 });
      assert.ok(await archivePage.locator(".personal-channel-title h1").isVisible());
      await archivePage.screenshot({ path: resolve(out, `stopped-recovered-${activeIds.length}-narrow.png`) });
      await archivePage.setViewportSize({ width: 1440, height: 960 });
      await archivePage.reload();
      await archivePage.locator(".personal-channel-title h1").filter({ hasText: "archived project" }).waitFor();
      assert.equal(new URL(archivePage.url()).searchParams.get("goalId"), "archived", "reload preserves the stopped Goal without activating it");
      await archivePage.goto(`${origin}/chat/?goalId=absent&view=research`);
      await archivePage.waitForURL((url) => !url.searchParams.get("goalId"));
      assert.equal(mutations, 0, "bookmark recovery must remain read-only");
    } finally {
      releaseArchive();
      await archivePage.close();
    }
  }
  const researchPage = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  researchPage.on("pageerror", (error) => errors.push(error.message));
  const researchDirectory = { ...directory, goals: ["parent", "case-a", "case-b", "other"].map((id) => ({
    id, display_name: `${id} project`, registry_member: true, activation_state: "active",
    ...(id.startsWith("case-") ? { parent_goal_id: "parent" } : {}),
  })) };
  let releaseParent;
  const parentGate = new Promise((done) => { releaseParent = done; });
  let parentDenied = true;
  let childDenied = true;
  const exploreReads = [];
  try {
    await researchPage.route("**/status.json*", async (route) => {
      const query = new URL(route.request().url()).searchParams;
      if (query.has("view")) return route.fulfill({ json: researchDirectory });
      const id = query.get("goal_id");
      const row = researchDirectory.goals.find((goal) => goal.id === id);
      assert.ok(row);
      if (id === "parent") {
        await parentGate;
        if (parentDenied) return route.fulfill({ status: 403, json: { ok: false, error_code: "workspace_status_access_denied" } });
      }
      const status = snapshot(id);
      Object.assign(status.run_history.goals[0], row);
      return route.fulfill({ json: status });
    });
    await researchPage.route("**/api/**", (route) => route.fulfill({ status: 503, json: { ok: false } }));
    await researchPage.route("**/api/chat/explore-results?*", (route) => {
      const query = new URL(route.request().url()).searchParams;
      const goal = query.get("goal_id"), view = query.get("view");
      exploreReads.push({ goal, view, method: route.request().method() });
      if (view === "history-timing" && ["case-a", "case-b"].includes(goal)) {
        if (goal === "case-b" && childDenied) return route.fulfill({ status: 403, json: { ok: false } });
        return route.fulfill({ json: { ok: true, goal_id: goal, source_namespace: null,
          first_recorded_at: "2026-01-01T00:00:00Z", last_recorded_at: "2026-01-01T00:15:00Z",
          untimed_record_count: 0, strategy_recorded_at: null } });
      }
      return route.fulfill({ status: 503, json: { ok: false } });
    });
    await researchPage.goto(`${origin}/chat/?goalId=parent&view=research`);
    const cards = researchPage.locator(".research-child-goals button");
    const caseButton = cards.filter({ hasText: "case-a project" });
    const notice = researchPage.getByTestId("goal-status-loading");
    await caseButton.waitFor();
    await notice.waitFor();
    assert.equal(await cards.count(), 2, "directory navigation must stay in the selected Goal hierarchy");
    await researchPage.screenshot({ path: resolve(out, "research-parent-pending-desktop.png") });
    await caseButton.locator('time[datetime="2026-01-01T00:15:00Z"]').waitFor();
    assert.match(await caseButton.innerText(), /2026-01-01 08:00[\s\S]*2026-01-01 08:15/, "child clocks use their own dated records in Beijing time while the parent is pending");
    const deniedChild = cards.filter({ hasText: "case-b project" });
    await deniedChild.locator(".research-child-timing").filter({ hasText: /无法读取时间|Time unavailable/ }).waitFor();
    assert.equal(await deniedChild.locator("time").count(), 0, "a denied child must not borrow another child's clock");
    assert.ok(exploreReads.every(({ goal, view, method }) => goal.startsWith("case-") && view === "history-timing" && method === "GET"), "parent loading permits only independent child timing reads");
    await researchPage.screenshot({ path: resolve(out, "research-child-timing-pending-desktop.png") });
    await researchPage.setViewportSize({ width: 390, height: 844 });
    assert.equal(await researchPage.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await researchPage.screenshot({ path: resolve(out, "research-child-timing-pending-narrow.png") });
    await caseButton.press("Enter");
    await researchPage.waitForURL((url) => url.searchParams.get("goalId") === "case-a" && url.searchParams.get("view") === "research");
    await researchPage.locator(".research-parent-goal").waitFor();
    releaseParent();
    await researchPage.locator(".research-parent-goal").click();
    await notice.getByRole("button").waitFor();
    await caseButton.waitFor();
    await caseButton.locator('time[datetime="2026-01-01T00:15:00Z"]').waitFor();
    assert.ok(exploreReads.every(({ goal, method }) => goal !== "parent" && method === "GET"), "a denied parent must not open its own research evidence");
    await researchPage.screenshot({ path: resolve(out, "research-child-timing-denied-narrow.png") });
    parentDenied = false;
    childDenied = false;
    await notice.getByRole("button").click();
    await notice.waitFor({ state: "hidden" });
    await researchPage.getByRole("button", {name: /^(刷新状态|Refresh status)$/}).click();
    await caseButton.locator(".research-child-timing").waitFor();
    await deniedChild.locator('time[datetime="2026-01-01T00:15:00Z"]').waitFor();
    assert.equal(await cards.count(), 2);
  } finally {
    releaseParent();
    await researchPage.close();
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ ok: true, directory_ms: directoryMs, peak_concurrent_requests: peak, checks: ["directory-before-slow-goal", "ready-peer-usable", "queue-progress", "isolated-failure", "registry-revision-fence", "retry", "service-restart-recovery", "lazy-stopped-goals", "access-no-auto-retry", "access-manual-recovery-preserves-peers", "full-refresh-observes-external-todo", "full-refresh-invalidates-completed-history", "failed-reread-replaces-stale-snapshot", "stopped-deep-link-loading-error-retry-reload", "absent-goal-after-complete-read", "read-only-bookmark-recovery", "research-navigation-before-parent-snapshot", "research-child-timing-independent-of-parent", "research-child-timing-denial-and-recovery", "research-navigation-during-denial-and-recovery", "bilingual-access", "mobile", "no-render-errors"] }));
} finally {
  releaseSlow();
  await cleanupBrowserSmoke({ browser, server, fixturePaths: [] });
}
