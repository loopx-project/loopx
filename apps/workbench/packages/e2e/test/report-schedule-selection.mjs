/** Packaged UI selection only: synthetic reads, no preview, save or scheduler. */
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api } from '../harness.mjs';

const goalId = 'selection-fixture';
const posts = [];
let source = 'daily';
const server = createServer((req, res) => {
  const send = body => { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };
  if (req.method !== 'GET') {
    posts.push(req.url); res.writeHead(405); res.end(); return;
  }
  if (req.url.startsWith('/status.json')) return send({ served_at: '2026-12-23T00:00:00Z', run_history: { goals: [{
    id: goalId, display_name: 'Synthetic reporting Goal', status: 'active', activation_state: 'active', registered_agents: ['fixture-agent'],
  }] } });
  if (req.url.startsWith('/api/chat/goal-configuration?')) return send({ ok: true, goal_id: goalId, revision: 'fixture',
    capability_catalog: { capabilities: [{ capability_id: 'periodic_report', configuration_editor: { writable_scopes: ['goal'] }, current: {
      enabled: false, review_required: true, profile_preset: 'weekly-progress', route_ref: 'managed-session:fixture', timezone: 'UTC',
      schedule: { schema_version: 'periodic_report_schedule_v0', schedule_id: 'fixture', timezone: 'UTC',
        rrule: `FREQ=${source === 'daily' ? 'DAILY' : 'WEEKLY;BYDAY=MO,WE'};BYHOUR=9;BYMINUTE=30` },
    } }] } });
  send({ ok: true, goal_id: goalId, items: [], reports: [], total: 0 });
});
let hub, browser;
try {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${server.address().port}`,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }) });
  const response = await api(hub, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: hub.workdir, title: 'Synthetic report selection' }) });
  assert.equal(response.status, 201); const bound = await response.json();
  browser = await launchBrowser();
  for (const width of [1280, 390]) for (const colorScheme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme });
    try {
      const page = await context.newPage(); page.setDefaultTimeout(15000);
      await page.route('**/*threads*', async route => {
        const url = new URL(route.request().url());
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({ response: res });
        const raw = await res.json();
        const enrich = row => row.id === bound.id ? { ...row, loopxInfo: { goalId, goalTitle: 'Synthetic reporting Goal', basis: 'core', source: 'fixture' } } : row;
        await route.fulfill({ response: res, json: Array.isArray(raw) ? raw.map(enrich) : enrich(raw) });
      });
      await openUi(page, hub);
      source = 'daily';
      await page.goto(`${hub.base}/#/steward?goal=${goalId}&section=reports`);
      await page.getByText('战报排程', { exact: true }).click();
      const panel = page.locator('.report-schedule');
      await panel.getByLabel('当地时间', { exact: true }).waitFor();
      const selected = () => panel.locator('.report-schedule-days button[aria-pressed="true"]').allTextContents();
      const weekly = panel.getByLabel('每周', { exact: true });
      const daily = panel.getByLabel('每天', { exact: true });
      await weekly.check();
      // Deliberately do not clear any days first: match the caller's single click.
      const wednesday = panel.getByRole('button', { name: '周三', exact: true });
      await wednesday.focus(); await page.keyboard.press('Enter');
      assert.deepEqual(await selected(), ['周三'], 'daily to weekly must select only the clicked Wednesday');
      await panel.getByRole('button', { name: '周五', exact: true }).click();
      await daily.check(); await weekly.check();
      assert.deepEqual(await selected(), ['周三', '周五'], 'explicit multi-day draft survives frequency toggles');
      if (process.env.LOOPX_SCHEDULE_SHOTS) {
        await mkdir(process.env.LOOPX_SCHEDULE_SHOTS, { recursive: true });
        await panel.scrollIntoViewIfNeeded();
        await page.screenshot({ path: join(process.env.LOOPX_SCHEDULE_SHOTS, `selection-${width}-${colorScheme}.png`) });
      }
      source = 'weekly';
      const loaded = page.waitForResponse(response => response.url().includes('/goal-configuration?'));
      await panel.getByRole('button', { name: '重新读取', exact: true }).click(); await loaded;
      await page.waitForFunction(() => document.querySelector('.report-schedule-days button')?.getAttribute('aria-pressed') === 'true');
      assert.deepEqual(await selected(), ['周一', '周三'], 'existing weekly selections remain');
      assert.equal(posts.length, 0, 'selection-only interaction never previews or saves');
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      console.log(`PASS ${width}/${colorScheme}: direct Wednesday, explicit draft, existing multi-day, zero POST`);
    } finally { await context.close(); }
  }
} finally {
  await browser?.close(); await hub?.stop();
  await new Promise(resolve => server.close(resolve));
}
