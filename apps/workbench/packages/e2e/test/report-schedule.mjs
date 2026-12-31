import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api, linkDaemon } from '../harness.mjs';
const { origin, goalId, kind, remote } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const control = async command => { assert.ok((await fetch(origin + '/fixture/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ command }) })).ok); };
let hub, browser, node, stub, machine, finalCron; const localConfigurationRequests=[];
try {
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, ...(process.env.LOOPX_SCHEDULE_WEB_DIR ? { LOOPX_WORKBENCH_WEB_DIR: process.env.LOOPX_SCHEDULE_WEB_DIR } : {}), LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }) });
  if (remote) {
    node = hub;
    stub = createServer((req,res)=>{if(req.url.includes('goal-configuration'))localConfigurationRequests.push(req.url);res.writeHead(503,{'Content-Type':'application/json'});res.end(JSON.stringify({ok:false,error:'Synthetic hub has no Core'}));});
    await new Promise(resolve=>stub.listen(0,'127.0.0.1',resolve));
    hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`});
    machine = await linkDaemon(hub,node,'fixture-node');
  }
  const target = node ?? hub;
  const response = await api(target, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: target.workdir, title: 'Synthetic report work' }) });
  assert.equal(response.status, 201); const bound = await response.json();
  const cronResponse = await api(target, '/api/schedules', { method: 'POST', body: JSON.stringify({ name: 'Separate thread cron', agent: 'pi', cwd: target.workdir, prompt: 'Synthetic independent check', cron: '0 9 * * 1', mode: 'new', enabled: false }) });
  assert.equal(cronResponse.status, 201);
  const originalCron = await (await api(target, '/api/schedules')).json();
  browser = await launchBrowser();
  for (const width of process.env.LOOPX_SCHEDULE_WIDTH ? [Number(process.env.LOOPX_SCHEDULE_WIDTH)] : [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: width === 390 ? 'dark' : 'light' });
    try {
      const page = await context.newPage();
      // Only the thread-to-Goal display projection is synthetic; all configuration requests use real Core.
      await page.route('**/*threads*', async route => {
        const url = new URL(route.request().url());
        url.pathname=url.pathname.replace(/^\/api\/hosts\/[^/]+\/proxy/, '/api');
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({ response: res });
        const raw = await res.json();
        const enrich = row => row.id === bound.id ? { ...row, loopxInfo: { goalId, goalTitle: 'Synthetic reporting Goal', basis: 'core', source: 'fixture' } } : row;
        await route.fulfill({ response: res, json: Array.isArray(raw) ? raw.map(enrich) : enrich(raw) });
      });
      await openUi(page, hub);
      const choose = async name => {
        const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:name});
        await tab.waitFor({state:'attached'});
        if (!await tab.isVisible()) await page.locator('.menu-btn').click();
        await tab.click();
      };
      if(remote) await choose('fixture-node');
      const routed=[];page.on('request',r=>{if(r.url().includes('/goal-configuration'))routed.push(new URL(r.url()).pathname);});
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
      const nextTime = kind === 'weekday' ? '15:00' : width === 1280 ? '08:25' : '09:35';
      const selectedDays = kind === 'weekday' ? 'MO,TU,WE,TH,FR' : 'WE';
      const selectDays = async () => {
        if (kind === 'weekday') {
          const weekdays = panel.getByRole('button', {name:'仅工作日',exact:true});
          if (!await weekdays.count()) {
            const beforeShots = process.env.LOOPX_SCHEDULE_SHOTS ?? '.local/report-schedule-before';
            await mkdir(beforeShots, {recursive:true});
            await panel.scrollIntoViewIfNeeded();
            await page.screenshot({path:`${beforeShots}/weekday-before-${width}.png`});
          }
          assert.equal(await weekdays.count(),1,'weekday editing is available from the existing report panel');
          // Clearing all selected days is reversible and cannot preview an empty schedule.
          for (const button of await panel.locator('.report-schedule-days button[aria-pressed="true"]').all()) await button.click();
          assert.ok(await panel.getByRole('button',{name:'预览更改',exact:true}).isDisabled());
          await weekdays.focus(); await page.keyboard.press('Enter');
        } else {
          for (const button of await panel.locator('.report-schedule-days button[aria-pressed]').all()) {
            const wanted = await button.innerText() === '周三';
            if ((await button.getAttribute('aria-pressed') === 'true') !== wanted) await button.click();
          }
        }
      };
      await time.fill(nextTime);
      await panel.getByLabel('每周', { exact: true }).check();
      await selectDays();
      if (kind === 'weekday' && process.env.LOOPX_SCHEDULE_SHOTS) {
        await mkdir(process.env.LOOPX_SCHEDULE_SHOTS, {recursive:true});
        await page.screenshot({path:`${process.env.LOOPX_SCHEDULE_SHOTS}/schedule-edit-${width}.png`});
      }
      const preview = panel.getByRole('button', { name: '预览更改', exact: true });
      const confirm = panel.getByRole('button', { name: '确认保存排程', exact: true });
      const keyboardPreview = async () => {
        await preview.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
        if (!await confirm.evaluate(el => el === document.activeElement)) await page.keyboard.press('Tab');
        assert.ok(await confirm.evaluate(el => el === document.activeElement), 'forward Tab reaches explicit confirmation');
      };
      await keyboardPreview();
      await page.keyboard.press('Tab');
      const edit = panel.getByRole('button', { name: '继续编辑', exact: true });
      assert.ok(await edit.evaluate(el => el === document.activeElement));
      await page.keyboard.press('Enter'); await time.waitFor();
      assert.ok(await time.evaluate(el => el === document.activeElement), 'returning to editing restores the relevant field');
      assert.equal(await time.inputValue(), nextTime);
      assert.equal(await panel.getByLabel('每周', {exact:true}).isChecked(), true);
      assert.equal(await panel.getByRole('button', {name:'周三',exact:true}).getAttribute('aria-pressed'), 'true');
      assert.deepEqual((await inspect()).configuration, before.configuration, 'preview and returning to edit never write');
      assert.equal((await inspect()).calls.slice(before.calls.length).filter(c => c.path.endsWith('/apply')).length, 0);
      await keyboardPreview();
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
      if(remote) {
        await page.goto(`${hub.base}/#/steward`);
        await choose('本机');
        assert.equal(await page.getByRole('button',{name:'确认保存排程',exact:true}).count(),0);
        await choose('fixture-node');
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=reports`);
        await page.getByText('战报排程',{exact:true}).click();await time.waitFor();
        assert.equal(await confirm.count(),0,'old preview is gone after selecting another machine');
        await time.fill(nextTime);await panel.getByLabel('每周',{exact:true}).check();await selectDays();
        await keyboardPreview();
      }
      await confirm.hover();
      assert.ok(await confirm.evaluate(el => getComputedStyle(el).color !== getComputedStyle(el).backgroundColor), 'hover keeps confirmation text visible');
      await page.keyboard.press('Enter');
      await panel.getByText('配置已保存并核对；未来送达仍以回执为准。', { exact: true }).waitFor();
      await time.waitFor(); assert.equal(await time.inputValue(), nextTime);
      const saved = await inspect();
      if (kind === 'weekday') assert.equal(saved.next_due,'2026-12-21T07:00:00Z','Core skips the weekend after Friday 15:00 Asia/Shanghai');
      assert.equal(saved.configuration.schedule.rrule, `FREQ=WEEKLY;BYDAY=${selectedDays};BYHOUR=${Number(nextTime.slice(0,2))};BYMINUTE=${Number(nextTime.slice(3))}`);
      assert.deepEqual({...saved.configuration, schedule:undefined}, {...before.configuration, schedule:undefined});
      assert.equal(saved.configuration.schedule.schedule_id,before.configuration.schedule.schedule_id);
      assert.equal(saved.configuration.schedule.start_date,before.configuration.schedule.start_date);
      await page.reload();
      await page.locator('.sidebar-inner').waitFor({ state: 'attached' });
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=reports`);
      await page.getByText('战报排程', { exact: true }).click(); await time.waitFor();
      assert.equal(await time.inputValue(), nextTime);
      // A person can leave a pending preview: its late response must not reclaim focus.
      for (const close of [false, true]) {
        await time.fill('10:05');
        let release; const held = new Promise(resolve => { release = resolve; });
        let reached; const arrived = new Promise(resolve => { reached = resolve; });
        await page.route('**/goal-configuration/preview', async route => {
          const response = await route.fetch(); reached(); await held; await route.fulfill({response});
        }, {times:1});
        await preview.focus(); await page.keyboard.press('Enter'); await arrived;
        const summary = panel.locator('summary'); await summary.focus();
        if (close) { await page.keyboard.press('Enter'); await page.waitForFunction(() => !document.querySelector('.report-schedule').open); }
        release();
        if (!close) {
          await confirm.waitFor();
          assert.ok(await summary.evaluate(el => el === document.activeElement), 'a late preview does not take focus back');
          await edit.click(); await time.waitFor();
        } else {
          await page.waitForTimeout(100);
          assert.equal(await confirm.count(),0,'closed preview cannot remount confirmation');
          assert.ok(await summary.evaluate(el => el === document.activeElement), 'closed preview keeps summary focus');
          await page.keyboard.press('Enter'); await time.waitFor();
          assert.equal(await time.inputValue(), nextTime, 'reopening reads saved Core values, not the discarded preview');
        }
        assert.deepEqual((await inspect()).configuration, saved.configuration, 'leaving a preview never writes');
      }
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
      if(remote) assert(routed.every(path=>path.startsWith(`/api/hosts/${machine.id}/proxy/loopx/api/chat/goal-configuration`)));
      if(remote && width===390) {
        finalCron=await(await api(target,'/api/schedules')).json();
        await node.stop();node=undefined;
        await page.waitForFunction(()=>!document.querySelector('.report-schedule input'),{},{timeout:20000});
        assert.equal(await confirm.count(),0,'offline target has no actionable old confirmation');
      }

    } finally { for(const page of context.pages()) await page.unrouteAll({behavior:'ignoreErrors'}); await context.close(); }
  }
  assert.deepEqual(finalCron ?? await (await api(target, '/api/schedules')).json(), originalCron, 'thread cron is unchanged');
  assert.deepEqual(localConfigurationRequests,[]);
  console.log(`PASS ${kind} remote=${Boolean(remote)}: packaged schedule read/preview/confirm/reload and rejection controls`);
} finally { await browser?.close(); await hub?.stop();await node?.stop();await new Promise(resolve=>stub?stub.close(resolve):resolve()); }
