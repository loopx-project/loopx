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
    goal_objective: 'Verify one-click workspace allow and chat open.',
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
      agents: [{ id: 'codex', adapter: 'codex', command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-codex.mjs')] }],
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

test('workspace_not_allowed shows concrete path and recovers in one click across 390/1280 light/dark', { timeout: 120000 }, async () => {
  const cases = [
    { name: 'phone-light', width: 390, height: 844, mobile: true, colorScheme: 'light' },
    { name: 'phone-dark', width: 390, height: 844, mobile: true, colorScheme: 'dark' },
    { name: 'desktop-light', width: 1280, height: 900, mobile: false, colorScheme: 'light' },
    { name: 'desktop-dark', width: 1280, height: 900, mobile: false, colorScheme: 'dark' },
  ];

  for (const cell of cases) {
    // Ensure outsideDir is removed from allowed workdirs and any prior bound thread is cleaned up before each cell.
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
    page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
    page.on('console', (message) => {
      if (message.type() === 'error' && !/status of 400|status of 502/.test(message.text())) {
        errors.push(`console.error: ${message.text()}`);
      }
    });

    try {
      await openUi(page, daemon);
      await page.addStyleTag({ content: '*,*::before,*::after{transition:none!important;animation:none!important}' });
      await page.goto(`${daemon.base}/#/goals/outside-goal`);

      const openChatBtn = page.getByTestId('managed-goal-open-main');
      await openChatBtn.waitFor({ state: 'visible' });
      await openChatBtn.click();

      const banner = page.locator('.banner[role="alert"]');
      await banner.waitFor({ state: 'visible' });
      const bannerText = await banner.innerText();
      assert.ok(bannerText.includes(outsideDir), `${cell.name}: banner should display concrete directory ${outsideDir}, got: ${bannerText}`);

      const allowBtn = page.getByTestId('banner-allow-workdir-open');
      await allowBtn.waitFor({ state: 'visible' });

      // Assert zero horizontal overflow and that the banner & action button sit completely within viewport.
      const layout = await page.evaluate(() => {
        const b = document.querySelector('.banner')?.getBoundingClientRect();
        const btn = document.querySelector('[data-testid="banner-allow-workdir-open"]')?.getBoundingClientRect();
        return {
          overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          innerWidth: window.innerWidth,
          innerHeight: window.innerHeight,
          banner: b ? { left: b.left, right: b.right, top: b.top, bottom: b.bottom } : null,
          btn: btn ? { left: btn.left, right: btn.right, top: btn.top, bottom: btn.bottom } : null,
        };
      });
      assert.equal(layout.overflow, false, `${cell.name}: no horizontal overflow with error banner`);
      assert.ok(layout.banner && layout.banner.left >= -1 && layout.banner.right <= layout.innerWidth + 1, `${cell.name}: banner fits viewport width`);
      assert.ok(layout.btn && layout.btn.left >= -1 && layout.btn.right <= layout.innerWidth + 1 && layout.btn.bottom <= layout.innerHeight + 1, `${cell.name}: allow button fits viewport`);

      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `f1-banner-${cell.name}.png`), animations: 'disabled' });
      }

      // One-click recovery: adds outsideDir to workdirs and opens the Goal conversation immediately.
      await allowBtn.click();
      await page.locator('.composer textarea').waitFor({ state: 'visible' });
      await banner.waitFor({ state: 'detached' });

      const workdirsRes = await (await api(daemon, '/api/config')).json();
      assert.ok(workdirsRes.workdirs.includes(outsideDir), `${cell.name}: outsideDir persisted in /api/config workdirs`);
      const threadsAfter = await (await api(daemon, '/api/threads')).json();
      assert.ok(threadsAfter.some((thread) => thread.cwd === outsideDir), `${cell.name}: joined Goal thread created in outsideDir`);
      assert.deepEqual(errors, [], `${cell.name}: zero unexpected runtime errors`);
    } finally {
      await context.close();
    }
  }
});
