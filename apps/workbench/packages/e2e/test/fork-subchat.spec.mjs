import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

let daemon;
let browser;
let page;

const waitTurnDone = async (id, count = 1) => {
  for (let i = 0; i < 200; i++) {
    const [t, evs] = await Promise.all([
      (await api(daemon, `/api/threads/${id}`)).json(),
      (await api(daemon, `/api/threads/${id}/events`)).json(),
    ]);
    if (t.status === 'idle' && evs.filter((e) => e.type === 'turn.done').length >= count) return;
    await new Promise((r) => setTimeout(r, 25));
  }
  throw new Error(`thread ${id} did not finish turn ${count}`);
};

before(async () => {
  daemon = await startDaemon();
  browser = await launchBrowser();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  page = await ctx.newPage();
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
});

test('Scheme A: flat Fork & Handoff menu, reply-footer (...) handoff, 12px topic drawer icons, promote-to-topic, and phone layout', async () => {
  const root = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '主线重构' }) })).json();
  await api(daemon, `/api/threads/${root.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '主线第一轮讨论方案 A 与 C' }) });
  await waitTurnDone(root.id, 1);

  await openUi(page, daemon);
  await page.locator('.sidebar-inner').getByText('主线重构').first().click();
  await page.getByText('hi there 主线第一轮讨论方案 A 与 C').waitFor({ timeout: 10_000 });

  // Page menu has flat top-level "分叉" and "接力继续" (no "分叉与交接" or legacy "交接"), and "复制交接信息" inside "复制".
  await page.locator('.topbar-more').click();
  assert.equal(await page.getByRole('menuitem', { name: '分叉与交接' }).count(), 0);
  assert.equal(await page.getByRole('menuitem', { name: '交接', exact: true }).count(), 0);
  await page.getByRole('menuitem', { name: '分叉', exact: true }).waitFor();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).waitFor();
  await page.getByRole('menuitem', { name: '复制' }).click();
  await page.locator('.menu-branch').getByRole('menuitem', { name: '复制交接信息' }).waitFor();
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');

  // Record settled main composer width right before entering inline handoff mode to assert parity.
  const mainBox = await page.locator('.composer-box').boundingBox();
  assert.ok(mainBox && mainBox.width >= 600, `expected wide main composer, got ${mainBox?.width}`);

  // Reply-footer (...) menu enters inline handoff composer directly at the bottom (zero modal scrim).
  await page.locator('.message-actions button[aria-label="更多消息操作"]').last().click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  const box = page.locator('.handoff-composer');
  await box.waitFor();
  assert.equal(await page.locator('.dialog-scrim').count(), 0, 'inline handoff stays without a modal scrim');

  // Reuses exact New Thread Composer width, top AgentPicker + exit, and native bottom-right ModelPicker + circular send.
  const handoffRect = await box.locator('.composer-box').boundingBox();
  assert.ok(handoffRect && Math.abs(handoffRect.width - mainBox.width) <= 4, `handoff width ${handoffRect?.width} should match main composer ${mainBox.width}`);
  await box.locator('.composer-context .agent-btn').waitFor();
  await box.locator('.composer-bar .model-control-trigger').waitFor();
  assert.equal(await box.locator('.composer-permission').count(), 0);
  assert.equal(await box.getByText(/轻量|省 Token/).count(), 0);
  await box.getByRole('button', { name: '接力继续' }).waitFor();
  await box.getByRole('button', { name: '取消' }).waitFor();

  const shotDir = process.env.LOOPX_WORKBENCH_FORK_SHOTS;
  if (shotDir) {
    mkdirSync(shotDir, { recursive: true });
    await page.waitForTimeout(250);
    await page.screenshot({ path: `${shotDir}/desktop-card-light.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${shotDir}/desktop-card-dark.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'light'; });
  }

  // Typing a note inside the inline composer switches the circular send label to "接力并发送".
  await box.locator('textarea').fill('子话题讨论');
  await box.getByRole('button', { name: '接力并发送' }).click();
  await box.waitFor({ state: 'detached', timeout: 10_000 });

  // Opens new handoff thread nested under parent topic with 12px handoff icon; anchor never leaks.
  await page.locator('.markdown').filter({ hasText: '子话题讨论' }).last().waitFor({ timeout: 10_000 });
  assert.equal(await page.locator('.row.user').count(), 1, 'no root turns replayed');
  assert.equal(await page.locator('.row.user').filter({ hasText: '<loopx-context kind="fork-anchor">' }).count(), 0);
  await page.locator('.sidebar-inner .handover-member .handover-member-badge .fork-kind-ico[aria-label="接力继续"]').first().waitFor({ timeout: 10_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '子话题讨论' }).locator('.handover-member-badge .agent-mark').first().waitFor({ timeout: 5_000 });

  // Reopen from root via topbar ... -> 接力继续, switch Agent to agy, and click empty circular send ("接力继续").
  await page.locator('.sidebar-inner').getByText('主线重构').first().click();
  await page.locator('.topbar-more').click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  await box.waitFor();
  await box.locator('.composer-context .agent-btn').click();
  await page.locator('.pop-panel .pop-item', { hasText: /Antigravity|agy/i }).first().click();
  await box.getByRole('button', { name: '接力继续' }).click();
  await box.waitFor({ state: 'detached', timeout: 10_000 });

  // Continues immediately on the switched agent (agy) with 0-token anchor + paired loopx-context history.
  await page.locator('.topbar-title', { hasText: '主线重构（继续）' }).waitFor({ timeout: 10_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '主线重构（继续）' }).locator('.handover-member-badge .agent-mark[aria-label*="Antigravity"]').first().waitFor({ timeout: 5_000 });
  await page.locator('.markdown').filter({ hasText: 'echo:接着上面的事情继续做' }).last().waitFor({ timeout: 10_000 });
  assert.equal(await page.locator('.row.user').filter({ hasText: '<loopx-context kind="fork-anchor">' }).count(), 0);

  const allThreads = await (await api(daemon, '/api/threads')).json();
  const continued = allThreads.find((t) => t.title === '主线重构（继续）');
  assert.ok(continued, 'continued handoff thread exists');
  assert.equal(continued.agent, 'agy');
  assert.equal(continued.forkGroup, root.id);
  assert.equal(continued.forkKind, 'handoff');
  const contEvents = await (await api(daemon, `/api/threads/${continued.id}/events`)).json();
  const firstStart = contEvents.find((e) => e.type === 'turn.started');
  assert.match(String(firstStart.data.text), /<loopx-context kind="fork-anchor">/);
  assert.match(String(firstStart.data.text), /主线第一轮讨论方案 A 与 C/);
  assert.match(String(firstStart.data.text), new RegExp(`loopx-context history ${root.id} --turns 6`));

  // Promote a derived child out to a standalone top-level topic via right-click menu.
  const childRow = page.locator('.sidebar-inner .handover-member', { hasText: '子话题讨论' }).first();
  await childRow.click({ button: 'right' });
  await page.locator('.menu-float').getByRole('menuitem', { name: '移出为独立话题', exact: true }).click();
  await page.locator('.sidebar-inner .thread-row', { hasText: '子话题讨论' }).first().waitFor({ timeout: 10_000 });

  // Phone viewport check: open card on 390px phone in light & dark, verify zero horizontal overflow.
  const phoneCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  try {
    const pPage = await phoneCtx.newPage();
    await openUi(pPage, daemon);
    await pPage.locator('.topbar button').first().click();
    await pPage.locator('.sidebar-inner').getByText('主线重构').first().click();
    await pPage.locator('.topbar-more').click();
    await pPage.getByRole('menuitem', { name: '接力继续', exact: true }).click();
    await pPage.locator('.handoff-composer').waitFor();
    assert.equal(await pPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false, 'no horizontal overflow on phone handoff composer');
    if (shotDir) {
      await pPage.waitForTimeout(300);
      await pPage.screenshot({ path: `${shotDir}/phone-card-light.png`, animations: 'disabled' });
      await pPage.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
      await pPage.waitForTimeout(200);
      await pPage.screenshot({ path: `${shotDir}/phone-card-dark.png`, animations: 'disabled' });
    }
  } finally {
    await phoneCtx.close();
  }
});

test('reply-footer fork icon does Codex 1-click native fork and nests under parent topic with 12px fork icon', async () => {
  const { execFileSync } = await import('node:child_process');
  const { writeFileSync } = await import('node:fs');
  const { join } = await import('node:path');
  execFileSync('git', ['init', '-b', 'main'], { cwd: daemon.workdir, stdio: 'ignore' });
  execFileSync('git', ['config', 'user.email', 'test@example.com'], { cwd: daemon.workdir, stdio: 'ignore' });
  execFileSync('git', ['config', 'user.name', 'Test'], { cwd: daemon.workdir, stdio: 'ignore' });
  writeFileSync(join(daemon.workdir, 'README.md'), 'hello\n');
  execFileSync('git', ['add', 'README.md'], { cwd: daemon.workdir, stdio: 'ignore' });
  execFileSync('git', ['commit', '-m', 'init'], { cwd: daemon.workdir, stdio: 'ignore' });

  const topic = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '两轮对话' }) })).json();
  await api(daemon, `/api/threads/${topic.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '第一轮问题' }) });
  await waitTurnDone(topic.id, 1);

  await openUi(page, daemon);
  await page.locator('.sidebar-inner').getByText('两轮对话').first().click();
  await page.getByText('hi there 第一轮问题').waitFor({ timeout: 10_000 });

  // Inside a git repo, opening handoff exposes the native WorkspacePicker ("当前目录" / "新建 worktree") on the top bar.
  await page.locator('.topbar-more').click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  const hbox = page.locator('.handoff-composer');
  await hbox.waitFor();
  await hbox.locator('.composer-context .workspace-btn').waitFor();
  await page.keyboard.press('Escape');
  await hbox.waitFor({ state: 'detached', timeout: 5_000 });

  // Clicking reply-footer fork icon performs 1-click native fork with zero handoff bar, grouped under parent topic.
  await page.locator('.message-actions button[aria-label="分叉"]').last().click();
  assert.equal(await page.locator('.handoff-composer').count(), 0);
  await page.locator('.topbar-title', { hasText: '两轮对话（分叉）' }).waitFor({ timeout: 10_000 });
  await page.getByText('hi there 第一轮问题').waitFor({ timeout: 5_000 });
  const topicToggle = page.locator('.sidebar-inner .handover-group', { hasText: '两轮对话' }).locator('.handover-toggle').first();
  await topicToggle.locator('.stack-line .stack-chip').first().waitFor({ timeout: 5_000 });
  assert.equal(await topicToggle.getByText(/并行/).count(), 0, 'drawer toggle uses Coding Agent icon stack instead of text label');
  await page.locator('.sidebar-inner .handover-member .handover-member-badge .fork-kind-ico[aria-label="原生分叉"]').first().waitFor({ timeout: 5_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '两轮对话（分叉）' }).locator('.handover-member-badge .agent-mark').first().waitFor({ timeout: 5_000 });

  const shotDir = process.env.LOOPX_WORKBENCH_FORK_SHOTS;
  if (shotDir) {
    mkdirSync(shotDir, { recursive: true });
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${shotDir}/desktop-drawer-light.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${shotDir}/desktop-drawer-dark.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'light'; });

    const phoneCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    try {
      const pPage = await phoneCtx.newPage();
      await openUi(pPage, daemon);
      await pPage.locator('.topbar button').first().click();
      const pToggle = pPage.locator('.sidebar-inner .handover-group', { hasText: '两轮对话' }).locator('.handover-toggle').first();
      await pToggle.locator('.stack-line .stack-chip').first().waitFor({ timeout: 5_000 });
      if ((await pToggle.getAttribute('aria-expanded')) !== 'true') await pToggle.click();
      await pPage.locator('.sidebar-inner .handover-member .fork-kind-ico[aria-label="原生分叉"]').first().waitFor({ timeout: 5_000 });
      assert.equal(await pPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false, 'no horizontal overflow on expanded phone drawer');
      await pPage.waitForTimeout(200);
      await pPage.screenshot({ path: `${shotDir}/phone-drawer-light.png`, animations: 'disabled' });
      await pPage.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
      await pPage.waitForTimeout(200);
      await pPage.screenshot({ path: `${shotDir}/phone-drawer-dark.png`, animations: 'disabled' });
    } finally {
      await phoneCtx.close();
    }
  }

  const forked = (await (await api(daemon, '/api/threads')).json()).find((t) => t.title === '两轮对话（分叉）');
  assert.equal(forked.forkGroup, topic.id);
  assert.equal(forked.forkKind, 'fork');
});

test('handoff works while running and fork is disabled in menu', { timeout: 120_000 }, async () => {
  const runningThread = await (await api(daemon, '/api/threads', {
    method: 'POST',
    body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '长任务主线' }),
  })).json();
  await api(daemon, `/api/threads/${runningThread.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '第一轮结果' }) });
  await waitTurnDone(runningThread.id, 1);
  await api(daemon, `/api/threads/${runningThread.id}/turns`, { method: 'POST', body: JSON.stringify({ text: 'slow 持续运行中' }) });
  for (let i = 0; i < 100; i++) {
    const t = await (await api(daemon, `/api/threads/${runningThread.id}`)).json();
    if (t.status === 'running') break;
    await new Promise((r) => setTimeout(r, 20));
  }

  try {
    await openUi(page, daemon);
    await page.locator('.sidebar-inner').getByText('长任务主线').first().click();
    await page.getByText('hi there 第一轮结果').waitFor({ timeout: 10_000 });

    // While running: top-level "分叉" is disabled, while "接力继续" is enabled.
    await page.locator('.topbar-more').click();
    assert.equal(await page.getByRole('menuitem', { name: '分叉', exact: true }).isDisabled(), true);
    const handoffMenu = page.getByRole('menuitem', { name: '接力继续', exact: true });
    assert.equal(await handoffMenu.isDisabled(), false);
    await handoffMenu.click();

    const box = page.locator('.handoff-composer');
    await box.waitFor();
    await box.locator('textarea').fill('运行中子话题');
    await box.getByRole('button', { name: '接力并发送' }).click();
    await box.waitFor({ state: 'detached', timeout: 10_000 });
    await page.locator('.markdown').filter({ hasText: '运行中子话题' }).last().waitFor({ timeout: 10_000 });

    // Sidebar context menu opens target thread and activates inline handoff composer while source is running.
    const rootRow = page.locator('.sidebar-inner .thread-row', { hasText: '长任务主线' }).first();
    await rootRow.click({ button: 'right' });
    await page.locator('.menu-float').getByRole('menuitem', { name: '接力继续', exact: true }).click();
    await page.locator('.topbar-title', { hasText: '长任务主线' }).waitFor({ timeout: 5_000 });
    await box.waitFor({ timeout: 5_000 });
    await box.getByRole('button', { name: '取消' }).click();
    await box.waitFor({ state: 'detached', timeout: 5_000 });
  } finally {
    await api(daemon, `/api/threads/${runningThread.id}/cancel`, { method: 'POST' }).catch(() => undefined);
  }
});

test('packaged fresh upgrade migrates project handoffs titled 助手 and already-grouped handoffs while keeping persisted assistants ungrouped', { timeout: 120_000 }, async () => {
  const upgradeRoot = mkdtempSync(join(tmpdir(), 'loochat-legacy-upgrade-e2e-'));
  const dataDir = join(upgradeRoot, 'data');
  const workdir = join(upgradeRoot, 'work');
  const shotDir = process.env.LOOPX_WORKBENCH_LEGACY_SHOTS_DIR;
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  const startUpgradeDaemon = () => startDaemon({ LOOPX_WORKBENCH_DATA_DIR: dataDir, LOOPX_WORKBENCH_WORKDIRS: workdir });
  let seedDaemon;
  let boot1;
  let boot2;
  try {
    seedDaemon = await startUpgradeDaemon();
    const mk = async (title) => (await api(seedDaemon, '/api/threads', {
      method: 'POST',
      body: JSON.stringify({ agent: 'pi', cwd: workdir, title }),
    })).json();
    const projAssistant = await mk('助手');
    const projAssistantNext = await mk('助手（接手）');
    const topicRoot = await mk('需求评审与架构梳理主题根');
    const forkChild = await mk('子方案分叉');
    const groupedNext = await mk('子方案分叉（接手）');
    const detached = await mk('显式分离的独立接力');
    const realAssistant1 = await mk('自定义私人管家');
    const realAssistant2 = await mk('自定义私人管家（接手）');
    await seedDaemon.stop();
    seedDaemon = null;

    // Seed a pre-migration origin/main DB (no migration marker):
    // 1) ordinary project thread titled "助手（接手）" must fold into the "助手" topic drawer
    // 2) already-grouped handoff must preserve topicRoot and backfill forkedFrom & forkKind='handoff'
    // 3) real personalRouter assistant with custom title must keep lineage only and never fold into a drawer
    // 4) detached legacy handover stays independent
    const db = new DatabaseSync(join(dataDir, 'hub.db'));
    const setLegacy = db.prepare('UPDATE threads SET forked_from = ?, fork_group = ?, fork_kind = ?, handover = ? WHERE id = ?');
    setLegacy.run(null, null, null, JSON.stringify({ sourceId: projAssistant.id, title: '助手', agent: 'pi', mode: 'continue' }), projAssistantNext.id);
    setLegacy.run(topicRoot.id, topicRoot.id, 'fork', null, forkChild.id);
    setLegacy.run(null, topicRoot.id, null, JSON.stringify({ sourceId: forkChild.id, title: '子方案分叉', agent: 'pi', mode: 'continue' }), groupedNext.id);
    setLegacy.run(null, null, null, JSON.stringify({ sourceId: topicRoot.id, title: topicRoot.title, agent: 'pi', mode: 'continue', detached: true }), detached.id);
    setLegacy.run(null, null, null, JSON.stringify({ sourceId: realAssistant1.id, title: '自定义私人管家', agent: 'pi', mode: 'branch' }), realAssistant2.id);
    db.prepare("INSERT OR REPLACE INTO hub_settings (key, value) VALUES ('personalRouter', ?)").run(
      JSON.stringify({ threadId: realAssistant2.id, introduced: true, lastReply: null, lastReplyAt: null, retiring: [realAssistant1.id] }),
    );
    db.prepare("DELETE FROM hub_settings WHERE key = 'migration.legacyHandoversToForkGroup'").run();
    db.close();

    // Boot 1: fresh migration runs automatically on startup.
    boot1 = await startUpgradeDaemon();
    const verifyApi = async (hub, { expectGroupedNextPromoted = false } = {}) => {
      const list = await (await api(hub, '/api/threads')).json();
      const byId = new Map(list.map((t) => [t.id, t]));
      assert.equal(byId.get(projAssistantNext.id)?.forkedFrom, projAssistant.id);
      assert.equal(byId.get(projAssistantNext.id)?.forkGroup, projAssistant.id);
      assert.equal(byId.get(projAssistantNext.id)?.forkKind, 'handoff');

      assert.equal(byId.get(groupedNext.id)?.forkedFrom, forkChild.id);
      assert.equal(byId.get(groupedNext.id)?.forkGroup, expectGroupedNextPromoted ? null : topicRoot.id);
      assert.equal(byId.get(groupedNext.id)?.forkKind, expectGroupedNextPromoted ? null : 'handoff');

      assert.equal(byId.get(detached.id)?.forkedFrom, null);
      assert.equal(byId.get(detached.id)?.forkGroup, null);
      assert.equal(byId.get(detached.id)?.forkKind, null);

      assert.equal(byId.get(realAssistant2.id)?.forkedFrom, realAssistant1.id);
      assert.equal(byId.get(realAssistant2.id)?.forkGroup, null);
      assert.equal(byId.get(realAssistant2.id)?.forkKind, null);
    };
    await verifyApi(boot1);

    // Real browser verification across desktop (1200x900) and phone (390x844), light & dark.
    for (const phone of [false, true]) {
      for (const colorScheme of ['light', 'dark']) {
        const ctx = await browser.newContext({
          viewport: phone ? { width: 390, height: 844 } : { width: 1200, height: 900 },
          isMobile: phone,
          hasTouch: phone,
          colorScheme,
        });
        const p = await ctx.newPage();
        try {
          await openUi(p, boot1);
          if (phone) await p.locator('.menu-btn').click();
          const sidebar = p.locator('.sidebar-inner');
          assert.equal(await sidebar.locator('> .thread-row .thread-title, .project-group > .thread-row .thread-title').filter({ hasText: /^助手（接手）$/ }).count(), 0);
          const assistantGroup = sidebar.locator('.handover-group').filter({ has: p.locator(':scope > .thread-row .thread-title', { hasText: /^助手$/ }) }).first();
          await assistantGroup.locator('.handover-toggle').click();
          const assistantChild = assistantGroup.locator('.handover-member', { hasText: '助手（接手）' });
          await assistantChild.waitFor({ timeout: 5_000 });
          await assistantChild.locator('.fork-kind-ico[aria-label="接力继续"]').waitFor({ timeout: 5_000 });

          const topicGroup = sidebar.locator('.handover-group').filter({ has: p.locator(':scope > .thread-row .thread-title', { hasText: topicRoot.title }) }).first();
          await topicGroup.locator('.handover-toggle').click();
          const groupedChild = topicGroup.locator('.handover-member', { hasText: '子方案分叉（接手）' });
          await groupedChild.waitFor({ timeout: 5_000 });
          await groupedChild.locator('.fork-kind-ico[aria-label="接力继续"]').waitFor({ timeout: 5_000 });
          await topicGroup.locator('.handover-member').filter({ has: p.locator('.handover-member-name', { hasText: /^子方案分叉$/ }) }).locator('.fork-kind-ico[aria-label="原生分叉"]').waitFor({ timeout: 5_000 });

          await sidebar.locator('.thread-title', { hasText: /^显式分离的独立接力$/ }).waitFor({ timeout: 5_000 });
          assert.equal(await sidebar.locator('.handover-group').filter({ has: p.locator(':scope > .thread-row .thread-title', { hasText: /^自定义私人管家$/ }) }).count(), 0);

          const overflow = await p.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
          assert.equal(overflow, false, `no horizontal overflow on ${phone ? 'phone' : 'desktop'} ${colorScheme}`);
          if (shotDir) {
            await p.screenshot({ path: join(shotDir, `legacy-migration-${phone ? 'phone' : 'desktop'}-${colorScheme}.png`) });
          }
        } finally {
          await ctx.close();
        }
      }
    }

    // Real HTTP promote via PATCH /api/threads/:id { forkGroup: null } persists detached across restarts.
    const promoteRes = await api(boot1, `/api/threads/${groupedNext.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ forkGroup: null }),
    });
    assert.equal(promoteRes.status, 200);
    await verifyApi(boot1, { expectGroupedNextPromoted: true });

    // Boot 2: second startup on the migrated DB is strictly idempotent and preserves the HTTP promotion.
    await boot1.stop();
    boot1 = null;
    boot2 = await startUpgradeDaemon();
    await verifyApi(boot2, { expectGroupedNextPromoted: true });
    await boot2.stop();
    boot2 = null;
  } finally {
    await seedDaemon?.stop().catch(() => undefined);
    await boot1?.stop().catch(() => undefined);
    await boot2?.stop().catch(() => undefined);
    rmSync(upgradeRoot, { recursive: true, force: true });
  }
});

test('packaged v1 upgrade clears v1-grouped custom assistants and preserves promoted same-titled handoffs across restarts', { timeout: 120_000 }, async () => {
  const upgradeRoot = mkdtempSync(join(tmpdir(), 'loochat-v1-upgrade-e2e-'));
  const dataDir = join(upgradeRoot, 'data');
  const workdir = join(upgradeRoot, 'work');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  const startUpgradeDaemon = () => startDaemon({ LOOPX_WORKBENCH_DATA_DIR: dataDir, LOOPX_WORKBENCH_WORKDIRS: workdir });
  let seedDaemon;
  let boot1;
  let boot2;
  try {
    seedDaemon = await startUpgradeDaemon();
    const mk = async (title) => (await api(seedDaemon, '/api/threads', {
      method: 'POST',
      body: JSON.stringify({ agent: 'pi', cwd: workdir, title }),
    })).json();
    const projAssistant = await mk('助手');
    const v1SkippedSameTitle = await mk('助手（接手）');
    const topicRoot = await mk('需求评审与架构梳理主题根');
    const forkChild = await mk('子方案分叉');
    const groupedNext = await mk('子方案分叉（接手）');
    const promotedSameTitle = await mk('助手（接手）');
    const promotedNormal = await mk('已移出的历史接力');
    const promotedGrouped = await mk('已移出的分叉接力');
    const realAssistant1 = await mk('自定义私人管家');
    const realAssistant2 = await mk('自定义私人管家（接手）');
    await seedDaemon.stop();
    seedDaemon = null;

    // Seed a real v1 DB (migration.legacyHandoversToForkGroup = true) containing both:
    // - a v1-skipped "助手（接手）" row, and
    // - an ordinary v1 handoff renamed to "助手（接手）" and promoted via PATCH { forkGroup: null }.
    // Plus a custom-titled personal assistant mistakenly grouped by v1 and an already-grouped handoff.
    const db = new DatabaseSync(join(dataDir, 'hub.db'));
    const setLegacy = db.prepare('UPDATE threads SET forked_from = ?, fork_group = ?, fork_kind = ?, handover = ? WHERE id = ?');
    setLegacy.run(projAssistant.id, null, null, JSON.stringify({ sourceId: projAssistant.id, title: '助手', agent: 'pi', mode: 'continue' }), v1SkippedSameTitle.id);
    setLegacy.run(topicRoot.id, topicRoot.id, 'fork', null, forkChild.id);
    setLegacy.run(null, topicRoot.id, null, JSON.stringify({ sourceId: forkChild.id, title: '子方案分叉', agent: 'pi', mode: 'continue' }), groupedNext.id);
    setLegacy.run(topicRoot.id, null, null, JSON.stringify({ sourceId: topicRoot.id, title: topicRoot.title, agent: 'pi', mode: 'continue' }), promotedSameTitle.id);
    setLegacy.run(topicRoot.id, null, null, JSON.stringify({ sourceId: topicRoot.id, title: topicRoot.title, agent: 'pi', mode: 'continue' }), promotedNormal.id);
    setLegacy.run(null, null, null, JSON.stringify({ sourceId: forkChild.id, title: '子方案分叉', agent: 'pi', mode: 'continue' }), promotedGrouped.id);
    setLegacy.run(realAssistant1.id, realAssistant1.id, 'handoff', JSON.stringify({ sourceId: realAssistant1.id, title: '自定义私人管家', agent: 'pi', mode: 'branch' }), realAssistant2.id);
    db.prepare("UPDATE threads SET title_by = 'user' WHERE id = ?").run(promotedSameTitle.id);
    db.prepare("INSERT OR REPLACE INTO hub_settings (key, value) VALUES ('personalRouter', ?)").run(
      JSON.stringify({ threadId: realAssistant2.id, introduced: true, lastReply: null, lastReplyAt: null, retiring: [realAssistant1.id] }),
    );
    db.prepare("INSERT OR REPLACE INTO hub_settings (key, value) VALUES ('migration.legacyHandoversToForkGroup', 'true')").run();
    db.close();

    const verifyV1Api = async (hub) => {
      const list = await (await api(hub, '/api/threads')).json();
      const byId = new Map(list.map((t) => [t.id, t]));

      // Both ambiguous ungrouped rows with editable title "助手（接手）" conservatively stay standalone.
      assert.equal(byId.get(promotedSameTitle.id)?.forkedFrom, topicRoot.id);
      assert.equal(byId.get(promotedSameTitle.id)?.forkGroup, null);
      assert.equal(byId.get(promotedSameTitle.id)?.forkKind, null);

      assert.equal(byId.get(v1SkippedSameTitle.id)?.forkedFrom, projAssistant.id);
      assert.equal(byId.get(v1SkippedSameTitle.id)?.forkGroup, null);
      assert.equal(byId.get(v1SkippedSameTitle.id)?.forkKind, null);

      assert.equal(byId.get(promotedNormal.id)?.forkedFrom, topicRoot.id);
      assert.equal(byId.get(promotedNormal.id)?.forkGroup, null);
      assert.equal(byId.get(promotedNormal.id)?.forkKind, null);

      assert.equal(byId.get(promotedGrouped.id)?.forkedFrom, forkChild.id);
      assert.equal(byId.get(promotedGrouped.id)?.forkGroup, null);
      assert.equal(byId.get(promotedGrouped.id)?.forkKind, null);

      // Still-grouped handoff preserves topicRoot and backfills forkedFrom & forkKind='handoff'.
      assert.equal(byId.get(groupedNext.id)?.forkGroup, topicRoot.id);
      assert.equal(byId.get(groupedNext.id)?.forkedFrom, forkChild.id);
      assert.equal(byId.get(groupedNext.id)?.forkKind, 'handoff');

      // Custom-titled personal assistant mistakenly grouped by v1 is cleared back to ungrouped lineage.
      assert.equal(byId.get(realAssistant2.id)?.forkedFrom, realAssistant1.id);
      assert.equal(byId.get(realAssistant2.id)?.forkGroup, null);
      assert.equal(byId.get(realAssistant2.id)?.forkKind, null);
    };

    // Boot 1 and Boot 2: identical results across restarts.
    boot1 = await startUpgradeDaemon();
    await verifyV1Api(boot1);
    await boot1.stop();
    boot1 = null;

    boot2 = await startUpgradeDaemon();
    await verifyV1Api(boot2);
    await boot2.stop();
    boot2 = null;
  } finally {
    await seedDaemon?.stop().catch(() => undefined);
    await boot1?.stop().catch(() => undefined);
    await boot2?.stop().catch(() => undefined);
    rmSync(upgradeRoot, { recursive: true, force: true });
  }
});

test('inline handoff composer supports pasting and picking images, blocks text-only models via native ModelPicker, and sends image-only handoffs', async () => {
  const PNG_1X1_B64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=';
  const root = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '接力贴图主线' }) })).json();
  await api(daemon, `/api/threads/${root.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '主线先分析截图上下文' }) });
  await waitTurnDone(root.id, 1);

  await openUi(page, daemon);
  await page.locator('.sidebar-inner').getByText('接力贴图主线').first().click();
  await page.getByText('hi there 主线先分析截图上下文').waitFor({ timeout: 10_000 });

  await page.locator('.topbar-more').click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  const box = page.locator('.handoff-composer');
  await box.waitFor();

  await box.locator('.model-control-trigger').click();
  const effortSwitch = page.locator('.pop-panel .effort-model');
  if (await effortSwitch.count()) await effortSwitch.click();
  await page.getByRole('menuitemradio', { name: /^Plain\b/ }).waitFor({ timeout: 5_000 });
  await page.keyboard.press('Escape');

  await box.locator('.composer-box').evaluate((el, b64) => {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const file = new File([bytes], 'pasted.png', { type: 'image/png' });
    const dt = new DataTransfer();
    dt.items.add(file);
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
  }, PNG_1X1_B64);

  await box.locator('.attachments .attachment img').first().waitFor({ timeout: 5_000 });
  await box.getByRole('button', { name: '接力并发送' }).waitFor({ timeout: 5_000 });

  await box.locator('.model-control-trigger').click();
  if (await page.locator('.pop-panel .effort-model').count()) await page.locator('.pop-panel .effort-model').click();
  await page.getByRole('menuitemradio', { name: /^Plain\b/ }).click();
  await page.keyboard.press('Escape');
  assert.equal(await box.locator('.composer-add').isDisabled(), true);
  await box.getByRole('button', { name: '接力并发送' }).click();
  await page.getByText('Plain 不能读图片，请换一个模型', { exact: true }).waitFor({ timeout: 5_000 });

  await box.locator('.model-control-trigger').click();
  if (await page.locator('.pop-panel .effort-model').count()) await page.locator('.pop-panel .effort-model').click();
  await page.getByRole('menuitemradio', { name: /^Think\b/ }).click();
  await page.keyboard.press('Escape');
  assert.equal(await box.locator('.composer-add').isDisabled(), false);

  await box.locator('.attachment-remove').first().click();
  assert.equal(await box.locator('.attachment').count(), 0);
  await box.getByRole('button', { name: '接力继续' }).waitFor({ timeout: 5_000 });

  await box.locator('input[type="file"]').setInputFiles({
    name: 'picked.png',
    mimeType: 'image/png',
    buffer: Buffer.from(PNG_1X1_B64, 'base64'),
  });
  await box.locator('.attachments .attachment img').first().waitFor({ timeout: 5_000 });
  const sendBtn = box.getByRole('button', { name: '接力并发送' });
  await sendBtn.waitFor({ timeout: 5_000 });
  await sendBtn.click();
  await box.waitFor({ state: 'detached', timeout: 10_000 });

  await page.locator('.topbar-title', { hasText: '接力贴图主线（继续）' }).waitFor({ timeout: 10_000 });
  await page.locator('.row.user .sent-images img').first().waitFor({ timeout: 10_000 });
  assert.equal(await page.locator('.row.user').filter({ hasText: '<loopx-context kind="fork-anchor">' }).count(), 0);

  const created = (await (await api(daemon, '/api/threads')).json()).find((t) => t.title === '接力贴图主线（继续）');
  assert.ok(created, 'image-only handoff thread exists');
  await waitTurnDone(created.id, 1);
  const events = await (await api(daemon, `/api/threads/${created.id}/events`)).json();
  const start = events.find((e) => e.type === 'turn.started');
  assert.equal(start?.data?.images?.length, 1);
  assert.match(String(start?.data?.text ?? ''), /<loopx-context kind="fork-anchor">/);
});

test('inline handoff composer discards delayed model refresh from the previous agent after switching agents', async () => {
  const root = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '切换竞态主线' }) })).json();
  await api(daemon, `/api/threads/${root.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '验证切 Agent 时延迟模型刷新' }) });
  await waitTurnDone(root.id, 1);

  await openUi(page, daemon);
  await page.locator('.sidebar-inner').getByText('切换竞态主线').first().click();
  await page.getByText('hi there 验证切 Agent 时延迟模型刷新').waitFor({ timeout: 10_000 });

  await page.locator('.topbar-more').click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  const box = page.locator('.handoff-composer');
  await box.waitFor();

  // Hold the real pi refresh response so it resolves AFTER switching to Antigravity (agy).
  let releasePiRefresh = null;
  let piRefreshCaptured = null;
  const piCaptured = new Promise((resolve) => { piRefreshCaptured = resolve; });
  const piGate = new Promise((resolve) => { releasePiRefresh = resolve; });

  const routePattern = '**/api/agents/pi/models?refresh=1';
  await page.route(routePattern, async (route) => {
    const response = await route.fetch();
    const body = await response.body();
    piRefreshCaptured?.();
    await piGate;
    await route.fulfill({ response, body });
  });

  try {
    // Open pi's model picker to trigger the delayed refresh, then close it and switch to Antigravity.
    await box.locator('.model-control-trigger').click();
    await piCaptured;
    await page.keyboard.press('Escape');

    await box.locator('.composer-context .agent-btn').click();
    await page.locator('.pop-panel .pop-item', { hasText: /Antigravity|agy/i }).first().click();

    // Wait for Antigravity's own catalog ("Fast") to load and appear on the picker trigger.
    await box.locator('.model-control-trigger', { hasText: /Fast/ }).waitFor({ timeout: 10_000 });

    // Release the stale pi refresh response and verify Antigravity's model stays intact.
    releasePiRefresh?.();
    await page.waitForTimeout(300);

    const agentLabel = (await box.locator('.composer-context .agent-btn').innerText()).trim();
    assert.match(agentLabel, /Antigravity|agy/i);
    const triggerText = (await box.locator('.model-control-trigger').innerText()).trim();
    assert.match(triggerText, /Fast/, `expected Antigravity model Fast to stay selected, got "${triggerText}"`);
    assert.doesNotMatch(triggerText, /Think/, `stale pi model Think must not overwrite Antigravity, got "${triggerText}"`);

    // Open the picker once more (with fresh agy catalog) and verify pi's Think is absent while Fast is present.
    await box.locator('.model-control-trigger').click();
    if (await page.locator('.pop-panel .effort-model').count()) await page.locator('.pop-panel .effort-model').click();
    await page.getByRole('menuitemradio', { name: /^Fast\b/ }).waitFor({ timeout: 5_000 });
    assert.equal(await page.getByRole('menuitemradio', { name: /^Think\b/ }).count(), 0);
    await page.keyboard.press('Escape');
    await box.getByRole('button', { name: '取消' }).click();
    await box.waitFor({ state: 'detached', timeout: 5_000 });
  } finally {
    releasePiRefresh?.();
    await page.unroute(routePattern);
  }
});

test('inline handoff composer accepts the initial catalog load when a newer refresh for the same agent fails', async () => {
  const root = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '同Agent刷新失败主线' }) })).json();
  await api(daemon, `/api/threads/${root.id}/turns`, { method: 'POST', body: JSON.stringify({ text: '验证同 Agent 刷新失败后保留首读' }) });
  await waitTurnDone(root.id, 1);

  // Use a fresh browser context so localStorage does not carry a cached agy catalog from earlier tests.
  const freshCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const freshPage = await freshCtx.newPage();

  let armed = false;
  let releaseAgyInit = null;
  let agyInitCaptured = null;
  let agyRefreshFailed = null;
  const initCaptured = new Promise((resolve) => { agyInitCaptured = resolve; });
  const initGate = new Promise((resolve) => { releaseAgyInit = resolve; });
  const refreshFailed = new Promise((resolve) => { agyRefreshFailed = resolve; });
  let failNextRefresh = true;
  let initHeld = false;
  let initSettled = Promise.resolve();

  const routePattern = '**/api/agents/agy/models*';
  await freshPage.route(routePattern, async (route) => {
    const url = new URL(route.request().url());
    if (!armed) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
      return;
    }
    if (url.searchParams.get('refresh') === '1' && failNextRefresh) {
      failNextRefresh = false;
      agyRefreshFailed?.();
      await route.abort('failed');
      return;
    }
    if (!url.searchParams.has('refresh') && !initHeld) {
      initHeld = true;
      let done = null;
      initSettled = new Promise((resolve) => { done = resolve; });
      try {
        const response = await route.fetch();
        const body = await response.body();
        agyInitCaptured?.();
        await initGate;
        await route.fulfill({ response, body }).catch(() => undefined);
      } finally {
        done?.();
      }
      return;
    }
    await route.continue();
  });

  try {
    await openUi(freshPage, daemon);
    await freshPage.locator('.sidebar-inner').getByText('同Agent刷新失败主线').first().click();
    await freshPage.getByText('hi there 验证同 Agent 刷新失败后保留首读').waitFor({ timeout: 10_000 });

    await freshPage.locator('.topbar-more').click();
    await freshPage.getByRole('menuitem', { name: '接力继续', exact: true }).click();
    const box = freshPage.locator('.handoff-composer');
    await box.waitFor();

    armed = true;
    await box.locator('.composer-context .agent-btn').click();
    await freshPage.locator('.pop-panel .pop-item', { hasText: /Antigravity|agy/i }).first().click();
    await initCaptured;

    // Open the model picker while initial load is still pending, causing refresh=1 to fail.
    await box.locator('.model-control-trigger').click();
    await refreshFailed;
    await freshPage.keyboard.press('Escape');
    await freshPage.waitForTimeout(150);
    assert.doesNotMatch((await box.locator('.model-control-trigger').innerText()).trim(), /Fast/);

    // Release the earlier HTTP 200 initial load; Fast must appear instead of staying on default model.
    releaseAgyInit?.();
    await initSettled;
    await box.locator('.model-control-trigger', { hasText: /Fast/ }).waitFor({ timeout: 10_000 });

    const triggerText = (await box.locator('.model-control-trigger').innerText()).trim();
    assert.match(triggerText, /Fast/, `expected initial agy catalog Fast to commit after failed refresh, got "${triggerText}"`);

    await box.getByRole('button', { name: '取消' }).click();
    await box.waitFor({ state: 'detached', timeout: 5_000 });
  } finally {
    releaseAgyInit?.();
    await initSettled;
    await freshPage.unroute(routePattern).catch(() => undefined);
    await freshCtx.close();
  }
});
