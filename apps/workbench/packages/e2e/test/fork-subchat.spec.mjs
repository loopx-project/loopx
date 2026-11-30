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

  // Reply-footer (...) menu contains "接力继续" right beside the thumb.
  await page.locator('.message-actions button[aria-label="更多消息操作"]').last().click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  const card = page.locator('.fork-subchat-dialog');
  await card.waitFor();

  // Codex composer sheet: clean "接力继续" heading, no jargon, 2 buttons.
  assert.equal((await card.locator('#fork-card-title').innerText()).trim(), '接力继续');
  assert.equal(await card.getByText(/轻量|省 Token/).count(), 0);
  await card.getByRole('button', { name: '接力继续' }).waitFor();
  await card.getByRole('button', { name: '取消' }).waitFor();

  const shotDir = process.env.LOOCHAT_FORK_SHOTS;
  if (shotDir) {
    mkdirSync(shotDir, { recursive: true });
    await page.waitForTimeout(250);
    await page.screenshot({ path: `${shotDir}/desktop-card-light.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${shotDir}/desktop-card-dark.png`, animations: 'disabled' });
    await page.evaluate(() => { document.documentElement.dataset.theme = 'light'; });
  }

  // Typing a note inside the composer switches the primary button to "接力并发送".
  await card.locator('.fork-composer textarea').fill('子话题讨论');
  await card.getByRole('button', { name: '接力并发送' }).click();
  await card.waitFor({ state: 'detached', timeout: 10_000 });

  // Opens new handoff thread nested under parent topic with 12px handoff icon; anchor never leaks.
  await page.locator('.markdown').filter({ hasText: '子话题讨论' }).last().waitFor({ timeout: 10_000 });
  assert.equal(await page.locator('.row.user').count(), 1, 'no root turns replayed');
  assert.equal(await page.locator('.row.user').filter({ hasText: '<loochat-fork-anchor>' }).count(), 0);
  await page.locator('.sidebar-inner .handover-member .handover-member-badge .fork-kind-ico[aria-label="接力继续"]').first().waitFor({ timeout: 10_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '子话题讨论' }).locator('.handover-member-badge .agent-mark').first().waitFor({ timeout: 5_000 });

  // Reopen from root via topbar ... -> 接力继续, switch Agent to agy, and click "接力继续".
  await page.locator('.sidebar-inner').getByText('主线重构').first().click();
  await page.locator('.topbar-more').click();
  await page.getByRole('menuitem', { name: '接力继续', exact: true }).click();
  await card.waitFor();
  await card.locator('.fork-composer-bar .agent-btn').click();
  await page.locator('.pop-panel .pop-item', { hasText: /Antigravity|agy/i }).first().click();
  await card.getByRole('button', { name: '接力继续' }).click();
  await card.waitFor({ state: 'detached', timeout: 10_000 });

  // Continues immediately on the switched agent (agy) with 0-token anchor + paired loochat history.
  await page.locator('.topbar-title', { hasText: '主线重构（继续）' }).waitFor({ timeout: 10_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '主线重构（继续）' }).locator('.handover-member-badge .agent-mark[aria-label*="Antigravity"]').first().waitFor({ timeout: 5_000 });
  await page.locator('.markdown').filter({ hasText: 'echo:接着上面的事情继续做' }).last().waitFor({ timeout: 10_000 });
  assert.equal(await page.locator('.row.user').filter({ hasText: '<loochat-fork-anchor>' }).count(), 0);

  const allThreads = await (await api(daemon, '/api/threads')).json();
  const continued = allThreads.find((t) => t.title === '主线重构（继续）');
  assert.ok(continued, 'continued handoff thread exists');
  assert.equal(continued.agent, 'agy');
  assert.equal(continued.forkGroup, root.id);
  assert.equal(continued.forkKind, 'handoff');
  const contEvents = await (await api(daemon, `/api/threads/${continued.id}/events`)).json();
  const firstStart = contEvents.find((e) => e.type === 'turn.started');
  assert.match(String(firstStart.data.text), /<loochat-fork-anchor>/);
  assert.match(String(firstStart.data.text), /主线第一轮讨论方案 A 与 C/);
  assert.match(String(firstStart.data.text), new RegExp(`loochat history ${root.id} --turns 6`));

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
    await pPage.locator('.fork-subchat-dialog').waitFor();
    assert.equal(await pPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false, 'no horizontal overflow on phone card');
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

  // Clicking reply-footer fork icon performs 1-click native fork with zero modal, grouped under parent topic.
  await page.locator('.message-actions button[aria-label="分叉"]').last().click();
  assert.equal(await page.locator('.fork-subchat-dialog').count(), 0);
  await page.locator('.topbar-title', { hasText: '两轮对话（分叉）' }).waitFor({ timeout: 10_000 });
  await page.getByText('hi there 第一轮问题').waitFor({ timeout: 5_000 });
  const topicToggle = page.locator('.sidebar-inner .handover-group', { hasText: '两轮对话' }).locator('.handover-toggle').first();
  await topicToggle.locator('.stack-line .stack-chip').first().waitFor({ timeout: 5_000 });
  assert.equal(await topicToggle.getByText(/并行/).count(), 0, 'drawer toggle uses Coding Agent icon stack instead of text label');
  await page.locator('.sidebar-inner .handover-member .handover-member-badge .fork-kind-ico[aria-label="原生分叉"]').first().waitFor({ timeout: 5_000 });
  await page.locator('.sidebar-inner .handover-member', { hasText: '两轮对话（分叉）' }).locator('.handover-member-badge .agent-mark').first().waitFor({ timeout: 5_000 });

  const shotDir = process.env.LOOCHAT_FORK_SHOTS;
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

    const card = page.locator('.fork-subchat-dialog');
    await card.waitFor();
    await card.locator('.fork-composer textarea').fill('运行中子话题');
    await card.getByRole('button', { name: '接力并发送' }).click();
    await card.waitFor({ state: 'detached', timeout: 10_000 });
    await page.locator('.markdown').filter({ hasText: '运行中子话题' }).last().waitFor({ timeout: 10_000 });

    // Sidebar context menu opens "接力继续" while source is running.
    const rootRow = page.locator('.sidebar-inner .thread-row', { hasText: '长任务主线' }).first();
    await rootRow.click({ button: 'right' });
    await page.locator('.menu-float').getByRole('menuitem', { name: '接力继续', exact: true }).click();
    await card.waitFor({ timeout: 5_000 });
    await card.getByRole('button', { name: '取消' }).click();
    await card.waitFor({ state: 'detached', timeout: 5_000 });
  } finally {
    await api(daemon, `/api/threads/${runningThread.id}/cancel`, { method: 'POST' }).catch(() => undefined);
  }
});

test('packaged fresh upgrade migrates project handoffs titled 助手 and already-grouped handoffs while keeping persisted assistants ungrouped', { timeout: 120_000 }, async () => {
  const upgradeRoot = mkdtempSync(join(tmpdir(), 'loochat-legacy-upgrade-e2e-'));
  const dataDir = join(upgradeRoot, 'data');
  const workdir = join(upgradeRoot, 'work');
  const shotDir = process.env.LOOCHAT_LEGACY_SHOTS_DIR;
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  const startUpgradeDaemon = () => startDaemon({ LOOCHAT_DATA_DIR: dataDir, LOOCHAT_WORKDIRS: workdir });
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

  const startUpgradeDaemon = () => startDaemon({ LOOCHAT_DATA_DIR: dataDir, LOOCHAT_WORKDIRS: workdir });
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
