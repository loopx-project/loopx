import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, repoRoot } from '../harness.mjs';

let daemon;
let browser;
let core;
let outsideBase;
let outsideDir;
let shimDir;
const shotsDir = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;

before(async () => {
  outsideBase = mkdtempSync(join(tmpdir(), 'loopx-outside-goal-'));
  outsideDir = realpathSync(outsideBase);
  shimDir = mkdtempSync(join(tmpdir(), 'loopx-cli-shim-'));
  const fakeLoopx = join(shimDir, 'fake-loopx.mjs');
  writeFileSync(
    fakeLoopx,
    `#!/usr/bin/env node
const args = process.argv.slice(2);
if (args.includes('registry')) {
  console.log(JSON.stringify({ ok: true, goals: [{ id: 'outside-goal', repo: ${JSON.stringify(outsideDir)}, activation_state: 'active' }] }));
} else if (args.includes('bind-agent-thread')) {
  const flag = (name) => { const idx = args.indexOf(name); return idx >= 0 ? args[idx + 1] : ''; };
  console.log(JSON.stringify({
    ok: true,
    binding: { status: 'bound', host_surface: flag('--host-surface'), thread_id: flag('--thread-id'), agent_id: flag('--agent-id') },
    registration_readback: { verified: true },
    global_sync: { ok: true },
  }));
} else {
  console.log(JSON.stringify({
    goal_filter: 'outside-goal',
    run_history: { goals: [{ id: 'outside-goal', display_name: 'Outside workspace goal', status: 'active_state_agent_todo', activation_state: 'active' }] },
    attention_queue: { items: [{ goal_id: 'outside-goal', status: 'active_state_agent_todo', activation_state: 'active', user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 } }] },
  }));
}
`,
    { mode: 0o755 },
  );

  const goal = {
    id: 'outside-goal',
    display_name: 'Outside workspace goal',
    goal_objective: 'Verify Loop chat shield permission button and inline workspace authorization.',
    status: 'active_state_agent_todo',
    activation_state: 'active',
  };
  const counts = (items) => ({ items, total_count: items.length, open_count: items.length, done_count: 0 });
  const attention = {
    goal_id: 'outside-goal',
    status: 'active_state_agent_todo',
    activation_state: 'active',
    user_todos: counts([]),
    agent_todos: counts([]),
  };

  core = createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/status.json') {
      const id = url.searchParams.get('goal_id');
      res.end(JSON.stringify({
        served_at: new Date().toISOString(),
        ...(id ? { goal_filter: id } : {}),
        run_history: { goals: [goal] },
        attention_queue: { items: [attention] },
      }));
    } else if (url.pathname === '/api/chat/sessions') {
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'outside-goal', managed_agent_id: 'codex', goal_instance_id: null, sessions: [] }));
    } else if (url.pathname === '/api/chat/goal-results') {
      res.end(JSON.stringify({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] }));
    } else if (url.pathname === '/api/chat/goal-acceptance') {
      res.end(JSON.stringify({ ok: true, goal_id: 'outside-goal', provider_revision: 'rev-1', goal_acceptance_contract: { lifecycle_state: 'active', objective: goal.goal_objective, criteria: [] } }));
    } else if (url.pathname === '/api/actions') {
      res.end(JSON.stringify({ proposals: [] }));
    } else {
      res.end(JSON.stringify({ ok: true }));
    }
  });
  await new Promise((resolve) => core.listen(0, '127.0.0.1', resolve));

  daemon = await startDaemon({
    LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}`,
    LOOPX_WORKBENCH_LOOPX_CMD: `${process.execPath} ${fakeLoopx}`,
    LOOPX_WORKBENCH_LOOPX_REGISTRY: join(shimDir, 'registry.json'),
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({
      agents: [{ id: 'codex-local', adapter: 'codex', command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-codex.mjs')] }],
    }),
  });
  browser = await launchBrowser();
  if (shotsDir) mkdirSync(shotsDir, { recursive: true });
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
  core?.closeAllConnections?.();
  await new Promise((resolve) => (core ? core.close(resolve) : resolve()));
  if (outsideBase) rmSync(outsideBase, { recursive: true, force: true });
  if (shimDir) rmSync(shimDir, { recursive: true, force: true });
});

test('entering blocked Goal opens Loop chat with shield permission button to authorize folder and switch permission across 390/1280 light/dark', { timeout: 120000 }, async () => {
  const cases = [
    { name: 'phone-light', width: 390, height: 844, mobile: true, colorScheme: 'light' },
    { name: 'phone-dark', width: 390, height: 844, mobile: true, colorScheme: 'dark' },
    { name: 'desktop-light', width: 1280, height: 900, mobile: false, colorScheme: 'light' },
    { name: 'desktop-dark', width: 1280, height: 900, mobile: false, colorScheme: 'dark' },
  ];

  for (const cell of cases) {
    await api(daemon, `/api/workdirs?path=${encodeURIComponent(outsideDir)}`, { method: 'DELETE' });
    const existingThreads = await (await api(daemon, '/api/threads')).json();
    for (const thread of existingThreads) {
      await api(daemon, `/api/threads/${thread.id}`, { method: 'DELETE' });
    }

    const context = await browser.newContext({
      viewport: { width: cell.width, height: cell.height },
      isMobile: cell.mobile,
      hasTouch: cell.mobile,
      colorScheme: cell.colorScheme,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', (err) => errors.push(`pageerror: ${err.message}`));
    page.on('response', (res) => {
      if (res.status() >= 500) errors.push(`http ${res.status()}: ${res.url()}`);
    });
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return;
      // Intentional 400 workspace_not_allowed responses from join + joinCapabilities are expected in this test.
      if (msg.text().includes('status of 400 (Bad Request)')) return;
      errors.push(`console.error: ${msg.text()}`);
    });

    try {
      await openUi(page, daemon);
      await page.goto(`${daemon.base}/#/goals/outside-goal/overview`);
      const openChatBtn = page.locator('[data-testid="managed-goal-open-main"]');
      await openChatBtn.waitFor({ state: 'visible' });

      // Clicking "去对话" on an unauthorized-workspace Goal goes straight into Loop chat (NO overview red banner).
      await openChatBtn.click();
      const canvas = page.locator('[data-bound-canvas]');
      await canvas.waitFor({ state: 'visible' });
      assert.equal(await page.locator('.banner[role="alert"]').count(), 0, `${cell.name}: overview error banner must not appear`);

      // Fixed shield permission button on the left of the composer explicitly flags the unauthorized folder.
      const shield = page.locator('[data-testid="composer-goal-permission"]');
      await shield.waitFor({ state: 'visible' });
      assert.match((await shield.textContent()) ?? '', /当前目录未授权/);
      const sendBtn = page.locator('.send-btn');
      assert.equal(await sendBtn.isDisabled(), true, `${cell.name}: send must stay disabled before folder authorization`);

      const closedGeom = await page.evaluate(() => {
        const trigger = document.querySelector('[data-testid="composer-goal-permission"]');
        const tr = trigger.getBoundingClientRect();
        return {
          overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          right: tr.right,
          left: tr.left,
          bottom: tr.bottom,
          vw: window.innerWidth,
          vh: window.innerHeight,
        };
      });
      assert.ok(closedGeom.overflowX <= 1, `${cell.name}: horizontal overflow ${closedGeom.overflowX}px`);
      assert.ok(closedGeom.left >= 0 && closedGeom.right <= closedGeom.vw + 1, `${cell.name}: shield button clipped horizontally`);
      assert.ok(closedGeom.bottom <= closedGeom.vh + 1, `${cell.name}: shield button clipped vertically`);

      // Open the unified permission popover: shows folder checkbox with concrete path + disabled permission levels.
      await shield.click();
      const allowItem = page.locator('[data-testid="goal-permission-allow-workdir"]');
      await allowItem.waitFor({ state: 'visible' });
      assert.equal(await allowItem.getAttribute('aria-checked'), 'false');
      assert.ok(((await allowItem.textContent()) ?? '').includes(outsideDir), `${cell.name}: popover must display concrete path`);

      const popoverGeom = await page.evaluate(() => {
        const panel = document.querySelector('.pop-panel');
        const pr = panel.getBoundingClientRect();
        return {
          overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          left: pr.left,
          right: pr.right,
          top: pr.top,
          bottom: pr.bottom,
          vw: window.innerWidth,
          vh: window.innerHeight,
        };
      });
      assert.ok(popoverGeom.overflowX <= 1, `${cell.name}: popover horizontal overflow ${popoverGeom.overflowX}px`);
      assert.ok(popoverGeom.left >= -1 && popoverGeom.right <= popoverGeom.vw + 1, `${cell.name}: popover clipped horizontally`);
      assert.ok(popoverGeom.top >= -1 && popoverGeom.bottom <= popoverGeom.vh + 1, `${cell.name}: popover clipped vertically`);

      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `perm-unauthorized-${cell.name}.png`), animations: 'disabled' });
      }

      // Check the folder authorization box inside the same popover -> stays open, flips checked, and defaults straight to workspace_auto!
      await allowItem.click();
      await page.waitForFunction(() => {
        const el = document.querySelector('[data-testid="goal-permission-allow-workdir"]');
        return el?.getAttribute('aria-checked') === 'true';
      });
      const writeOption = page.locator('.pop-panel [role="menuitemradio"]').filter({ hasText: /工作区内自动|可写/ });
      await writeOption.waitFor({ state: 'visible' });
      await page.waitForFunction(() => {
        const btns = [...document.querySelectorAll('.pop-panel [role="menuitemradio"]')];
        const w = btns.find((b) => /工作区内自动|可写/.test(b.textContent ?? ''));
        return w && !w.hasAttribute('disabled') && w.getAttribute('aria-checked') === 'true';
      });
      await page.waitForFunction(() => {
        const btn = document.querySelector('[data-bound-canvas] .send-btn');
        return Boolean(btn) && !btn.hasAttribute('disabled');
      }, { timeout: 5000 });
      assert.match((await shield.textContent()) ?? '', /工作区内自动|可写/);
      assert.equal(await sendBtn.isDisabled(), false, `${cell.name}: send must unlock immediately with workspace_auto after folder auth`);

      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `perm-authorized-${cell.name}.png`), animations: 'disabled' });
      }

      // Click the already-selected workspace_auto row to close popover, then open the real bound Loop conversation!
      await writeOption.click();
      await sendBtn.click();
      await canvas.waitFor({ state: 'detached', timeout: 15000 });
      await page.locator('[data-goal-chat="true"]').waitFor({ state: 'visible', timeout: 15000 });

      // On mobile the existing conversation composer starts collapsed; focus textarea to inspect the left toolbar.
      if (cell.mobile) {
        await page.locator('.composer textarea').click();
      }
      const chatShield = page.locator('[data-testid="composer-goal-permission"]');
      await chatShield.waitFor({ state: 'visible', timeout: 15000 });
      assert.match((await chatShield.textContent()) ?? '', /工作区内自动|可写/);

      // Click the fixed composer shield button inside the Loop conversation to inspect & switch permission!
      await chatShield.click();
      const readOnlyInChat = page.locator('.pop-panel [role="menuitemradio"]').filter({ hasText: '只读' });
      await readOnlyInChat.waitFor({ state: 'visible' });
      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `perm-in-loop-chat-${cell.name}.png`), animations: 'disabled' });
      }
      await readOnlyInChat.click();
      await page.waitForFunction(() => {
        const el = document.querySelector('[data-testid="composer-goal-permission"]');
        return /只读/.test(el?.textContent ?? '');
      });
      // Switch back to workspace_auto in one click (verifying upgrade & leaving clean workspace_auto state for next cell).
      await chatShield.click();
      const backToWrite = page.locator('.pop-panel [role="menuitemradio"]').filter({ hasText: /工作区内自动|可写/ });
      await backToWrite.waitFor({ state: 'visible' });
      await backToWrite.click();
      await page.waitForFunction(() => {
        const el = document.querySelector('[data-testid="composer-goal-permission"]');
        return /工作区内自动|可写/.test(el?.textContent ?? '');
      });

      const workdirsRes = await api(daemon, '/api/config');
      const config = await workdirsRes.json();
      assert.ok(Array.isArray(config.workdirs) && config.workdirs.includes(outsideDir), `${cell.name}: outsideDir persisted`);
      assert.deepEqual(errors, [], `${cell.name}: unexpected browser errors: ${errors.join('; ')}`);
    } finally {
      await context.close();
    }
  }
});
