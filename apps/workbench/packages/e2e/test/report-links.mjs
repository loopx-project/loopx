// Built Workbench + real isolated SQLite/Core; only ordinary source availability is simulated.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
import { startDaemon, openUi, launchBrowser, linkDaemon } from '../harness.mjs';

const root = fileURLToPath(new URL('../../../../../', import.meta.url));
const fixture = spawn(resolve(root, '.venv/bin/python'), ['examples/personal-workspace-browser/material_search_fixture.py', '--report-links'], {
  cwd: root, env: { ...process.env, PYTHONPATH: root, LOOPX_USAGE_PING: '0' }, stdio: ['pipe', 'pipe', 'pipe'],
});
let stderr = '';
fixture.stderr.on('data', chunk => { stderr += chunk; });
const lines = createInterface({ input: fixture.stdout });
const pending = new Map();
lines.on('line', line => {
  try { const value = JSON.parse(line); pending.get(value.event)?.(value); } catch { /* setup output */ }
});
function event(name) {
  return new Promise((resolveEvent, reject) => {
    const timer = setTimeout(() => { pending.delete(name); reject(new Error(`Fixture ${name}: ${stderr.slice(-2000)}`)); }, 60_000);
    pending.set(name, value => { clearTimeout(timer); pending.delete(name); resolveEvent(value); });
  });
}
async function control(command) { const done = event(command); fixture.stdin.write(command + '\n'); return done; }
let hub, browser, node;
try {
  const ready = await event('ready');
  const read = async id => (await fetch(`${ready.origin}/api/chat/report-reviews/${id}?goal_id=research`)).json();
  const old = await read(ready.todo_id), newer = await read(ready.newer_todo_id);
  assert.equal(old.ok, true); assert.equal(newer.ok, true);
  assert.notEqual(old.review.bundle_sha256, newer.review.bundle_sha256);
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: ready.origin });
  node = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: ready.origin });
  const machine = await linkDaemon(hub, node, 'report-fixture-node');
  browser = await launchBrowser();
  for (const width of [1280, 390]) for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: theme });
    try {
      const page = await context.newPage();
      page.setDefaultTimeout(15_000);
      await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
      await openUi(page, hub);
      const url = id => `${hub.base}/#/steward?goal=research&section=reports&report=${encodeURIComponent(id)}`;
      const panel = page.locator('.goal-reports');
      const settled = () => page.waitForFunction(() => document.querySelector('.goal-reports')?.getAttribute('aria-busy') === 'false');
      const capture = async name => {
        if (!process.env.LOOPX_REPORT_LINK_SHOTS) return;
        await panel.scrollIntoViewIfNeeded();
        await mkdir(process.env.LOOPX_REPORT_LINK_SHOTS, { recursive: true });
        await page.screenshot({ path: resolve(process.env.LOOPX_REPORT_LINK_SHOTS, `${name}-${width}-${theme}.png`) });
      };
      // The ordinary in-app exact Goal+Todo URL must not silently become a list.
      await page.goto(url('todo_missing_report'));
      await panel.waitFor(); await settled();
      await capture('missing');
      assert.equal(await panel.getByRole('alert').count(), 1, 'missing linked report must be explained');
      assert.equal(await panel.locator('.goal-report-row').count(), 0, 'no implicit fallback list');
      assert.ok(page.url().includes('todo_missing_report'));
      assert.equal(await panel.locator('.goal-report-reader').count(), 0);
      await panel.getByRole('button', { name: '刷新', exact: true }).focus(); await page.keyboard.press('Enter');
      await panel.getByRole('alert').waitFor(); await settled();
      assert.equal(await panel.getByRole('alert').count(), 1, 'retry retains target');
      await panel.getByRole('button', { name: '返回列表', exact: true }).focus(); await page.keyboard.press('Enter'); await settled();
      assert.ok(await panel.locator('.goal-report-row').count() > 0);

      const reportReads = [];
      page.on('request', request => { if (request.url().includes('/report-reviews')) reportReads.push(request.url()); });
      await page.goto(url(ready.todo_id)); await page.reload();
      await panel.locator(`[data-report-id="${ready.todo_id}"]`).waitFor({ timeout: 30_000 });
      const iframe = panel.locator('iframe'); await iframe.waitFor();
      assert.notEqual(new URL(await iframe.getAttribute('src')).origin, hub.base);
      await page.frameLocator('.goal-reports iframe').getByText(old.document.title, { exact: true }).waitFor();
      assert.ok(reportReads.some(value => value.includes('cursor=')), 'old edition comes from later inventory page');
      await capture('older');
      await page.goto(url(ready.newer_todo_id));
      await panel.locator(`[data-report-id="${ready.newer_todo_id}"]`).waitFor();
      await page.frameLocator('.goal-reports iframe').getByText(newer.document.title, { exact: true }).waitFor();
      assert.equal(await panel.locator(`[data-report-id="${ready.todo_id}"]`).count(), 0);

      await control('fail'); await page.goto(url(ready.todo_id)); await settled();
      await panel.getByRole('alert').waitFor();
      assert.equal(await panel.locator('.goal-report-reader').count(), 0);
      await control('recover');
      await panel.getByRole('button', { name: '刷新', exact: true }).click();
      await panel.locator(`[data-report-id="${ready.todo_id}"]`).waitFor();
      // A normal unavailable/denied source stays explicit; retry reads the same target.
      await control('migration'); await page.reload();
      await panel.getByRole('status').filter({ hasText: '权威' }).waitFor();
      assert.equal(await panel.locator('.goal-report-reader').count(), 0);
      await control('recover');
      await panel.getByRole('button', { name: '刷新', exact: true }).click();
      await panel.locator(`[data-report-id="${ready.todo_id}"]`).waitFor();
      if (theme === 'light') {
        const denied = '**/report-reviews?*';
        await page.route(denied, route => route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: 'Synthetic source is not available to this reader' }) }));
        await page.reload(); await panel.getByRole('alert').waitFor();
        assert.equal(await panel.locator('.goal-report-reader').count(), 0);
        await page.unroute(denied);
        await panel.getByRole('button', { name: '刷新', exact: true }).click();
        await panel.locator(`[data-report-id="${ready.todo_id}"]`).waitFor();
        const choose = async name => {
          const tab = page.getByRole('tab', { includeHidden: true }).filter({ hasText: name });
          await tab.waitFor({ state: 'attached' });
          if (!await tab.isVisible()) await page.locator('.menu-btn').click();
          await tab.click();
        };
        let release, held;
        const released = new Promise(resolve => { release = resolve; });
        const waiting = new Promise(resolve => { held = resolve; });
        let intercept = true;
        await page.route('**/report-reviews?*', async route => {
          const path = new URL(route.request().url()).pathname;
          if (!intercept || path.startsWith('/api/hosts/')) return route.continue();
          intercept = false;
          const response = await route.fetch(); held(); await released;
          try { await route.fulfill({ response }); } catch { /* old page disposed */ }
        });
        await page.goto(url(ready.newer_todo_id));
        await Promise.race([waiting, new Promise((_, reject) => setTimeout(() => reject(new Error('Target inventory was not requested')), 15_000))]);
        if (width === 390) await page.goto(`${hub.base}/#/machines`);
        await choose('report-fixture-node');
        await page.goto(url(ready.todo_id));
        await panel.locator(`[data-report-id="${ready.todo_id}"]`).waitFor();
        const oldResponse = page.waitForResponse(response => response.url().includes('/api/loopx/api/chat/report-reviews?'));
        release(); await oldResponse;
        assert.equal(await panel.locator(`[data-report-id="${ready.newer_todo_id}"]`).count(), 0, 'late former-machine result cannot replace the selected edition');
        assert.equal(await panel.locator(`[data-report-id="${ready.todo_id}"]`).count(), 1);
        assert.ok(reportReads.some(value => value.includes(`/api/hosts/${machine.id}/proxy/loopx/api/chat/report-reviews`)), 'selected machine proxy is used');
        await page.unroute('**/report-reviews?*');
      }
      assert.deepEqual(await read(ready.todo_id), old);
      const state = await control('inspect');
      assert.equal(state.unchanged, true); assert.deepEqual(state.posts, []);
      console.log(JSON.stringify({ width, theme, old: ready.todo_id, newer: ready.newer_todo_id, unchanged: true, posts: 0 }));
    } finally { await context.close(); }
  }
} finally {
  await browser?.close(); await node?.stop(); await hub?.stop();
  fixture.stdin.end('stop\n'); lines.close();
}
