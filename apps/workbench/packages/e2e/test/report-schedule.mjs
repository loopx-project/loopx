import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api } from '../harness.mjs';
const { origin, goalId, kind } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const control = async command => { assert.ok((await fetch(origin + '/fixture/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ command }) })).ok); };
let hub, browser;
try {
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }) });
  const response = await api(hub, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: hub.workdir, title: 'Synthetic report work' }) });
  assert.equal(response.status, 201); const bound = await response.json();
  const cronResponse = await api(hub, '/api/schedules', { method: 'POST', body: JSON.stringify({ name: 'Separate thread cron', agent: 'pi', cwd: hub.workdir, prompt: 'Synthetic independent check', cron: '0 9 * * 1', mode: 'new', enabled: false }) });
  assert.equal(cronResponse.status, 201);
  const originalCron = await (await api(hub, '/api/schedules')).json();
  browser = await launchBrowser();
  for (const width of [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: width === 390 ? 'dark' : 'light' });
    try {
      const page = await context.newPage();
      // Only the thread-to-Goal display projection is synthetic; all configuration requests use real Core.
      await page.route('**/api/threads**', async route => {
        const url = new URL(route.request().url());
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({ response: res });
        const raw = await res.json();
        const enrich = row => row.id === bound.id ? { ...row, loopxInfo: { goalId, goalTitle: 'Synthetic reporting Goal', basis: 'core', source: 'fixture' } } : row;
        await route.fulfill({ response: res, json: Array.isArray(raw) ? raw.map(enrich) : enrich(raw) });
      });
      await openUi(page, hub);
      const before = await inspect();
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=reports`);
      await page.getByText('战报排程', { exact: true }).click();
      const panel = page.locator('.report-schedule');
      const reload = panel.getByRole('button', { name: '重新读取', exact: true });
      await reload.waitFor();
      await page.waitForFunction(() => !document.querySelector(".report-schedule button.ghost")?.disabled);
      if (await panel.getByRole("alert").count()) throw new Error(await panel.innerText());
      if (kind === 'task') {
        await panel.getByText('当前配置不支持此编辑器；内容保持不变。', { exact: true }).waitFor();
        assert.equal(await panel.locator('input').count(), 0);
        assert.deepEqual((await inspect()).configuration, before.configuration);
        continue;
      }
      const time = panel.getByLabel('当地时间', { exact: true });
      await time.waitFor();
      const afterOpen = await inspect();
      assert.deepEqual(afterOpen.configuration, before.configuration);
      assert.equal(afterOpen.calls.slice(before.calls.length).filter(c => c.method === 'POST').length, 0);
      const nextTime = width === 1280 ? '08:25' : '09:35';
      await time.fill(nextTime);
      await panel.getByLabel('每周', { exact: true }).check();
      await panel.getByRole('button', { name: '周三', exact: true }).click();
      await panel.getByRole('button', { name: '预览更改', exact: true }).click();
      const confirm = panel.getByRole('button', { name: '确认保存排程', exact: true });
      await confirm.waitFor();
      assert.deepEqual((await inspect()).configuration, before.configuration, 'preview is read-only');
      if (process.env.LOOPX_SCHEDULE_SHOTS) {
        await mkdir(process.env.LOOPX_SCHEDULE_SHOTS, { recursive: true });
        await panel.scrollIntoViewIfNeeded();
        for (const colorScheme of ['light', 'dark']) {
          await page.emulateMedia({ colorScheme });
          await page.waitForFunction(() => document.querySelector('.goal-reports')?.getAttribute('aria-busy') === 'false');
          await page.screenshot({ path: join(process.env.LOOPX_SCHEDULE_SHOTS, `schedule-${width}-${colorScheme}.png`), animations: 'disabled' });
        }
        const box = await confirm.boundingBox();
        assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 844, 'confirmation fits visible panel');
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal overflow');
      }
      await confirm.hover();
      assert.ok(await confirm.evaluate(el => getComputedStyle(el).color !== getComputedStyle(el).backgroundColor), 'hover keeps confirmation text visible');
      await confirm.click();
      await panel.getByText('配置已保存并核对；未来送达仍以回执为准。', { exact: true }).waitFor();
      await time.waitFor(); assert.equal(await time.inputValue(), nextTime);
      const saved = await inspect();
      assert.equal(saved.configuration.schedule.rrule, `FREQ=WEEKLY;BYDAY=WE;BYHOUR=${Number(nextTime.slice(0,2))};BYMINUTE=${Number(nextTime.slice(3))}`);
      await page.reload();
      await page.locator('.sidebar-inner').waitFor({ state: 'attached' });
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=reports`);
      await page.getByText('战报排程', { exact: true }).click(); await time.waitFor();
      assert.equal(await time.inputValue(), nextTime);
      // Intervening authoritative change makes the old preview unusable.
      await time.fill('10:15'); await panel.getByRole('button', { name: '预览更改', exact: true }).click(); await confirm.waitFor();
      await control('conflict'); await confirm.click();
      await panel.getByRole('alert').waitFor(); assert.equal(await confirm.count(), 0); assert.equal(await time.count(), 0);
      assert.equal((await inspect()).configuration.schedule.rrule, 'FREQ=DAILY;BYHOUR=11;BYMINUTE=0');
      await reload.click(); await time.waitFor(); assert.equal(await time.inputValue(), '11:00');
      // Explicitly substituted owner refusal; real guard behavior has separate native tests.
      await control('pending'); await time.fill('12:00'); await panel.getByRole('button', { name: '预览更改', exact: true }).click();
      await panel.getByRole('alert').waitFor(); assert.equal(await time.count(), 0);
      assert.equal((await inspect()).configuration.schedule.rrule, 'FREQ=DAILY;BYHOUR=11;BYMINUTE=0');
      await control('recover'); await reload.click(); await time.waitFor();
      await time.fill('13:20'); await panel.getByRole('button', { name: '预览更改', exact: true }).click(); await confirm.waitFor();
      await control('partial'); await confirm.click();
      await panel.getByRole('alert').filter({ hasText: '已在本地写入' }).waitFor();
      assert.equal(await time.count(), 0); assert.equal(await confirm.count(), 0);
      if (process.env.LOOPX_SCHEDULE_SHOTS && width === 390) {
        await panel.scrollIntoViewIfNeeded();
        await page.screenshot({ path: join(process.env.LOOPX_SCHEDULE_SHOTS, 'schedule-partial-phone.png'), animations: 'disabled' });
      }
      assert.equal((await inspect()).configuration.schedule.rrule, 'FREQ=DAILY;BYHOUR=13;BYMINUTE=20');
      const count = (await inspect()).calls.filter(c => c.path.endsWith('/apply')).length;
      await control('recover'); await reload.click(); await time.waitFor(); assert.equal(await time.inputValue(), '13:20');
      assert.equal((await inspect()).calls.filter(c => c.path.endsWith('/apply')).length, count, 'reload does not replay writes');
    } finally { await context.close(); }
  }
  assert.deepEqual(await (await api(hub, '/api/schedules')).json(), originalCron, 'thread cron is unchanged');
  console.log(`PASS ${kind}: packaged schedule read/preview/confirm/reload and rejection controls`);
} finally { await browser?.close(); await hub?.stop(); }
