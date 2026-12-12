// Explicit integration check: uv sync --extra test, npm ci (repository root), and Workbench build first.
// Uses the existing disposable SQLite report fixture, never a user's Goal or configuration.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { readFile, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
import { startDaemon, openUi, launchBrowser } from '../packages/e2e/harness.mjs';

const root = fileURLToPath(new URL('../../../', import.meta.url));
const fixture = spawn(resolve(root, '.venv/bin/python'), ['examples/personal-workspace-browser/material_search_fixture.py'], {
  cwd: root, env: { ...process.env, PYTHONPATH: root, LOOPX_USAGE_PING: '0' }, stdio: ['pipe', 'pipe', 'pipe'],
});
let stderr = '';
fixture.stderr.on('data', chunk => { stderr += chunk; });
const lines = createInterface({ input: fixture.stdout });
const pending = new Map();
lines.on('line', line => {
  try { const event = JSON.parse(line); pending.get(event.event)?.(event); } catch { /* non-protocol setup output */ }
});
function event(name) {
  return new Promise((resolveEvent, reject) => {
    const timer = setTimeout(() => { pending.delete(name); reject(new Error(`Fixture ${name} timed out: ${stderr.slice(-2000)}`)); }, 60_000);
    pending.set(name, value => { clearTimeout(timer); pending.delete(name); resolveEvent(value); });
  });
}
let hub, browser;
try {
  const ready = await event('ready');
  const read = await (await fetch(`${ready.origin}/api/chat/report-reviews/${ready.todo_id}?goal_id=research`)).json();
  assert.equal(read.ok, true);
  const original = read.artifacts.find(item => item.renderer_kind === 'markdown').content;
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: ready.origin });
  browser = await launchBrowser();
  for (const width of [1280, 390]) for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: theme });
    try {
      const page = await context.newPage();
      await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
      await openUi(page, hub);
      await page.goto(`${hub.base}/#/steward?goal=research&section=reports&report=${encodeURIComponent(ready.todo_id)}`);
      await page.locator('.goal-report-reader').waitFor({ timeout: 30_000 });
      await page.locator('.goal-report-toolbar').scrollIntoViewIfNeeded();
      if (process.env.LOOPX_REPORT_SHOTS) {
        await mkdir(process.env.LOOPX_REPORT_SHOTS, { recursive: true });
        await page.screenshot({ path: resolve(process.env.LOOPX_REPORT_SHOTS, `report-${width}-${theme}.png`) });
      }
      const download = page.getByRole('button', { name: '下载 Markdown', exact: true });
      await download.waitFor({ timeout: 5000 });
      const requests = [];
      page.on('request', request => requests.push(request.url()));
      for (let i = 0; i < 2; i++) {
        const saved = page.waitForEvent('download');
        await download.focus(); await page.keyboard.press('Enter');
        const file = await saved;
        assert.ok(file.suggestedFilename().endsWith(`-${read.review.bundle_sha256.slice(0, 12)}.md`));
        assert.equal(await readFile(await file.path(), 'utf8'), original);
      }
      assert.equal(requests.filter(url => url.includes('report-reviews')).length, 0, 'saving needs no new report read');
      await page.evaluate(() => {
        const original = URL.createObjectURL;
        URL.createObjectURL = () => { URL.createObjectURL = original; throw new Error('synthetic download failure'); };
      });
      await download.click();
      await page.getByText('下载未能开始，请重试。', { exact: true }).waitFor();
      const retry = page.waitForEvent('download'); await download.click();
      assert.equal(await readFile(await (await retry).path(), 'utf8'), original);
      assert.equal(await page.getByText('下载未能开始，请重试。', { exact: true }).count(), 0);
      assert.ok(await download.evaluate(el => { const r = el.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }));
      await page.goto(`${hub.base}/#/steward?goal=other&section=reports`);
      await page.locator('[data-goal-reports="other"]').waitFor();
      assert.equal(await page.getByRole('button', { name: '下载 Markdown', exact: true }).count(), 0);
      // A legal HTML-only readback must not offer a made-up Markdown conversion.
      await page.route('**/api/loopx/api/chat/report-reviews/*?*', async route => {
        const response = await route.fetch();
        const body = await response.json();
        body.artifacts = body.artifacts.filter(item => item.renderer_kind !== 'markdown');
        await route.fulfill({ response, json: body });
      });
      await page.goto(`${hub.base}/#/steward?goal=research&section=reports&report=${encodeURIComponent(ready.todo_id)}`);
      await page.locator('.goal-report-reader').waitFor();
      assert.equal(await page.getByRole('button', { name: '下载 Markdown', exact: true }).count(), 0);
    } finally { await context.close(); }
  }
  const inspected = event('inspect'); fixture.stdin.write('inspect\n');
  const result = await inspected;
  assert.equal(result.unchanged, true); assert.deepEqual(result.posts, []);
  console.log('PASS: real SQLite report bytes, repeated keyboard downloads, retry, Goal isolation, four viewports/themes; no mutations');
} finally {
  await browser?.close(); await hub?.stop(); fixture.stdin.end('stop\n'); lines.close();
}
