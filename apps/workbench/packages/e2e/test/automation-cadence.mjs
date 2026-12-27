import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api, linkDaemon } from '../harness.mjs';
const { origin, goalId, remote } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
let hub, node, stub, browser; const fallback = [];
try {
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, ...(process.env.LOOPX_CADENCE_BASELINE_WEB ? { LOOPX_WORKBENCH_WEB_DIR: process.env.LOOPX_CADENCE_BASELINE_WEB } : {}), LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }) });
  if (remote) {
    node = hub;
    stub = createServer((req, res) => { if (req.url.includes('automation-cadence')) fallback.push(req.url); res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ ok: false, error: 'Synthetic hub has no Core' })); });
    await new Promise(resolve => stub.listen(0, '127.0.0.1', resolve));
    hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${stub.address().port}` });
    await linkDaemon(hub, node, 'fixture-node');
  }
  const target = node ?? hub;
  const response = await api(target, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: target.workdir, title: 'Synthetic cadence work' }) });
  assert.equal(response.status, 201); const bound = await response.json();
  browser = await launchBrowser();
  for (const width of [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: width === 390 ? 'dark' : 'light' });
    try {
      const page = await context.newPage();
      let editing = false; let permission = 'workspace_auto'; const editorPosts = [];
      page.on('request', request => {
        if (editing && request.method() === 'POST' && request.url().includes('/loopx/api/')) editorPosts.push(new URL(request.url()).pathname);
      });
      // Only the conversation binding projection is synthetic. All cadence IO crosses real Core.
      await page.route(/\/threads(?:\/[^/?]+)?(?:\?.*)?$/, async route => {
        const url = new URL(route.request().url()); url.pathname = url.pathname.replace(/^\/api\/hosts\/[^/]+\/proxy/, '/api');
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({ response: res });
        const raw = await res.json();
        const enrich = row => row.id === bound.id ? { ...row, loopx: { goalId, goalAgentId: 'synthetic-agent', permission, workspace: target.workdir, basis: 'workbench', source: 'fixture' }, loopxInfo: { goalId, goalTitle: 'Synthetic cadence Goal', basis: 'core', source: 'fixture' } } : row;
        await route.fulfill({ response: res, json: Array.isArray(raw) ? raw.map(enrich) : enrich(raw) });
      });
      await openUi(page, hub);
      const choose = async name => {
        const tab = page.getByRole('tab', { includeHidden: true }).filter({ hasText: name }); await tab.waitFor({ state: 'attached' });
        if (!await tab.isVisible()) await page.locator('.menu-btn').click(); await tab.click();
      };
      if (remote) await choose('fixture-node');
      const before = await inspect();
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
      const panel = page.locator('.goal-cadence'); const summary = panel.locator(':scope > summary');
      if (process.env.LOOPX_CADENCE_BASELINE_WEB) {
        await page.locator('.goal-governance').waitFor();
        assert.equal(await panel.count(), 0, 'base has no Goal execution-interval editor');
        if (process.env.LOOPX_CADENCE_SHOTS && !remote) {
          await mkdir(process.env.LOOPX_CADENCE_SHOTS, {recursive:true});
          await page.screenshot({path:join(process.env.LOOPX_CADENCE_SHOTS, `before-${width}.png`)});
        }
        console.log(`BASELINE ${width}: no interval editor`); continue;
      }
      await summary.waitFor();
      assert.equal((await inspect()).calls.length, before.calls.length, 'collapsed editor makes no cadence request');
      const shot = async name => {
        if (!process.env.LOOPX_CADENCE_SHOTS || remote) return;
        await mkdir(process.env.LOOPX_CADENCE_SHOTS, { recursive: true });
        await panel.scrollIntoViewIfNeeded();
        await page.screenshot({ path: join(process.env.LOOPX_CADENCE_SHOTS, `${name}-${width}.png`), animations: 'disabled' });
      };
      await shot('closed'); await summary.click();
      await panel.getByRole('button', { name: '在「Synthetic cadence work」中编辑间隔', exact: true }).click();
      await page.locator(`.goal-cadence[data-context-thread="${bound.id}"]`).waitFor();
      await summary.click();
      const input = panel.getByLabel('最小间隔（分钟）', { exact: true }); await input.waitFor(); editing = true;
      const preview = panel.getByRole('button', { name: '预览更改', exact: true });
      const confirm = panel.getByRole('button', { name: '确认保存间隔', exact: true });
      const reload = panel.getByRole('button', { name: '重新读取', exact: true });
      if (width === 1280) await panel.getByText('尚未设置 Goal 级间隔。', { exact: true }).waitFor();
      const initial = (await inspect()).cadence;
      const minutes = width === 1280 ? '60' : '90';
      if (width === 1280) await page.locator('[data-cadence-preset="60"]').click();
      else await input.fill(minutes);
      await shot('presets'); await preview.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
      const cadenceReads = async () => (await inspect()).calls.filter(call => call.method === 'GET' && call.path.includes('/automation-cadence')).length;
      const readsBeforeHelp = await cadenceReads();
      const help = panel.locator('.goal-cadence-about');
      await help.locator('summary').click(); await help.locator('p').first().waitFor();
      assert.equal(await input.inputValue(), minutes, 'help disclosure preserves the edited value and preview');
      assert.equal(await confirm.count(), 1, 'help disclosure does not cancel the preview');
      await help.locator('summary').click();
      assert.equal(await cadenceReads(), readsBeforeHelp, 'nested help toggle never reloads the outer cadence editor');
      assert.equal((await inspect()).cadence.configuration_revision, initial.configuration_revision, 'preview is non-writing');
      await preview.focus();
      await page.keyboard.press('Tab'); assert.ok(await confirm.evaluate(el => el === document.activeElement), 'forward Tab reaches explicit confirm');
      await page.keyboard.press('Tab'); await page.keyboard.press('Enter');
      assert.ok(await input.evaluate(el => el === document.activeElement)); assert.equal(await input.inputValue(), minutes);
      assert.equal((await inspect()).cadence.configuration_revision, initial.configuration_revision, 'return to editing is non-writing');
      await preview.focus(); await page.keyboard.press('Enter'); await confirm.waitFor(); await page.keyboard.press('Tab');
      await shot('confirm'); await page.keyboard.press('Enter');
      await panel.getByText('间隔已保存并从同一机器核对。', { exact: true }).waitFor();
      assert.equal((await inspect()).cadence.min_interval_minutes, Number(minutes));
      assert.equal((await inspect()).agent.min_interval_minutes, 240, 'stricter Agent rule remains');
      await summary.click(); await summary.click(); await input.waitFor(); assert.equal(await input.inputValue(), minutes);
      // A reduction needs deliberate consent, while zero is not the same as absent.
      await input.fill('0'); assert.equal(await preview.getAttribute('aria-disabled'), 'true'); await preview.focus(); await page.keyboard.press('Enter'); assert.equal(await confirm.count(), 0);
      await panel.getByRole('checkbox').check(); await preview.click(); await confirm.click();
      await panel.getByText('间隔已保存并从同一机器核对。', { exact: true }).waitFor();
      await panel.getByText('Goal 级间隔已明确设为 0（不限制）。', { exact: true }).waitFor();
      // Fresh Core revision makes an old preview fail closed, followed by explicit GET recovery.
      await input.fill('120'); await preview.click(); await confirm.waitFor();
      assert.ok((await fetch(origin + '/fixture/conflict', { method: 'POST' })).ok);
      await confirm.click(); await panel.getByRole('alert').waitFor(); assert.equal(await confirm.count(), 0);
      assert.equal((await inspect()).cadence.min_interval_minutes, 45);
      await reload.click(); await input.waitFor(); assert.equal(await input.inputValue(), '45');
      // The write commits but the browser loses its response. Recheck is GET-only, never retry POST.
      await input.fill('80'); await preview.click(); await confirm.waitFor();
      await page.route('**/automation-cadence/apply', async route => { await route.fetch(); await route.abort('failed'); }, { times: 1 });
      const writes = () => inspect().then(s => s.calls.filter(c => c.path.endsWith('/apply')).length);
      const count = await writes(); await confirm.click(); await panel.getByRole('alert').waitFor();
      assert.equal(await writes(), count + 1); assert.equal((await inspect()).cadence.min_interval_minutes, 80);
      assert.equal(await panel.getByText('间隔已保存并从同一机器核对。', { exact: true }).count(), 0);
      await reload.click(); await input.waitFor(); assert.equal(await input.inputValue(), '80'); assert.equal(await writes(), count + 1);
      // Closing while preview returns must not restore a confirmation or steal focus.
      await input.fill('100'); let release, arrived;
      const hold = new Promise(r => { release = r; }); const reached = new Promise(r => { arrived = r; });
      await page.route('**/automation-cadence/preview', async route => { const res = await route.fetch(); arrived(); await hold; await route.fulfill({ response: res }); }, { times: 1 });
      await preview.click(); await reached; await summary.click(); await summary.click(); release();
      await panel.getByText('先重新读取当前机器状态，再编辑。', {exact:true}).waitFor();
      assert.equal(await confirm.count(), 0); assert.ok(await summary.evaluate(el => el === document.activeElement));
      await reload.click(); await input.waitFor(); assert.equal(await input.inputValue(), '80');
      if (remote) {
        await input.fill('100'); await preview.click(); await confirm.waitFor();
        editing = false; await page.goto(`${hub.base}/#/steward`); await choose('本机'); assert.equal(await confirm.count(), 0);
        await choose('fixture-node'); await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
        await summary.click(); await panel.getByRole('button', { name: '在「Synthetic cadence work」中编辑间隔', exact: true }).click(); await page.locator(`.goal-cadence[data-context-thread="${bound.id}"]`).waitFor(); await summary.click(); await input.waitFor(); editing = true; assert.equal(await confirm.count(), 0); assert.equal(await input.inputValue(), '80');
      }
      for (const colorScheme of ['light', 'dark']) {
        await page.emulateMedia({ colorScheme }); await shot(colorScheme);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal overflow');
      }
      // An applied write with a held response retains its slot across collapse/reopen.
      // Closing the UI is not cancellation and may neither repeat POST nor claim success.
      const pendingValue = width === 1280 ? '81' : '82';
      await input.fill(pendingValue); await preview.click(); await confirm.waitFor();
      let releaseWrite, writeReached;
      const writeHeld = new Promise(resolve => { releaseWrite = resolve; });
      const writeArrived = new Promise(resolve => { writeReached = resolve; });
      await page.route('**/automation-cadence/apply', async route => {
        const res = await route.fetch(); assert.equal(res.status(), 200);
        writeReached(); await writeHeld; await route.fulfill({ response: res });
      }, { times: 1 });
      const beforePendingWrite = await writes();
      await confirm.click(); await writeArrived;
      assert.equal((await inspect()).cadence.min_interval_minutes, Number(pendingValue), 'write has already committed');
      for (let i = 0; i < 2; i++) {
        await summary.click(); await page.waitForFunction(() => !document.querySelector('.goal-cadence').open);
        await summary.click(); await page.waitForFunction(() => document.querySelector('.goal-cadence').open);
        assert.equal(await reload.isDisabled(), true, 'reopen cannot take the outstanding write slot');
        assert.equal(await confirm.count(), 0);
      }
      const writeFinished = page.waitForEvent('requestfinished', request => request.url().endsWith('/automation-cadence/apply'));
      releaseWrite(); await writeFinished;
      await panel.getByText('先重新读取当前机器状态，再编辑。', {exact:true}).waitFor();
      assert.equal(await writes(), beforePendingWrite + 1);
      assert.equal(await panel.getByText('间隔已保存并从同一机器核对。', {exact:true}).count(), 0);
      await reload.click(); await input.waitFor(); assert.equal(await input.inputValue(), pendingValue);
      assert.equal(await writes(), beforePendingWrite + 1, 'recovery only reads the committed result');
      // Pause the confirmed POST before Core, then unmount the editor through its parent.
      const outerValue = width === 1280 ? '83' : '84';
      await input.fill(outerValue); await preview.click(); await confirm.waitFor();
      let releaseOuter, outerReached;
      const outerHeld = new Promise(resolve => { releaseOuter = resolve; });
      const outerArrived = new Promise(resolve => { outerReached = resolve; });
      await page.route('**/automation-cadence/apply', async route => {
        outerReached(); await outerHeld;
        const res = await route.fetch(); assert.equal(res.status(), 200);
        if (width === 390) await route.abort('failed'); else await route.fulfill({ response: res });
      }, { times: 1 });
      const beforeOuter = await writes();
      const beforeOuterPreviews = (await inspect()).calls.filter(c => c.path.endsWith('/preview')).length;
      await confirm.click(); await outerArrived;
      assert.equal(await writes(), beforeOuter, 'POST has not reached Core');
      const governance = page.getByRole('button', { name: '目标治理', exact: true });
      await governance.click(); await panel.waitFor({state:'detached'});
      await governance.click(); await summary.click();
      await panel.getByRole('button', {name:'重新读取',exact:true}).waitFor();
      assert.equal(await reload.isDisabled(), true, 'new editor observes the outstanding confirmed operation');
      assert.equal(await input.count(), 0); assert.equal(await confirm.count(), 0);
      if (remote && width === 390) {
        // A real selector round trip recreates Api/view instances, not the pending owner.
        editing = false;
        await page.goto(`${hub.base}/#/steward`); await choose('本机');
        assert.equal(await confirm.count(), 0);
        await choose('fixture-node');
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
        await summary.click();
        await panel.getByRole('button', {name:'在「Synthetic cadence work」中编辑间隔',exact:true}).click();
        await page.locator(`.goal-cadence[data-context-thread="${bound.id}"]`).waitFor();
        await summary.click(); editing = true;
        await reload.waitFor();
        assert.equal(await reload.isDisabled(), true, 'returning to the same actual machine cannot bypass the pending owner');
        assert.equal(await input.count(), 0); assert.equal(await confirm.count(), 0);
      }
      const outerFinished = page.waitForEvent(width === 390 ? 'requestfailed' : 'requestfinished', request => request.url().endsWith('/automation-cadence/apply'));
      releaseOuter(); await outerFinished;
      await panel.getByText('先重新读取当前机器状态，再编辑。', {exact:true}).waitFor();
      assert.equal(await input.count(), 0); assert.equal(await confirm.count(), 0);
      assert.equal(await panel.getByText('间隔已保存并从同一机器核对。', {exact:true}).count(), 0);
      await reload.click(); await input.waitFor(); assert.equal(await input.inputValue(), outerValue);
      assert.equal(await writes(), beforeOuter + 1, 'parent reopen and recovery never replay POST');
      assert.equal((await inspect()).calls.filter(c => c.path.endsWith('/preview')).length, beforeOuterPreviews, 'reopen and recovery never replay preview');
      assert.ok(editorPosts.every(path => /\/automation-cadence\/(preview|apply)$/.test(path)), JSON.stringify(editorPosts));
      permission = 'read_only'; editing = false;
      await page.reload(); await page.locator('.sidebar-inner').waitFor({state:'attached'});
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
      await summary.waitFor(); await summary.click();
      await panel.getByText('只读查看；需要已有可写工作会话才能编辑。', { exact: true }).waitFor();
      assert.equal(await input.count(), 0); assert.equal(await confirm.count(), 0);
      console.log(`PASS ${remote ? 'relay' : 'local'} ${width}: preview, confirm, reduction, conflict, lost-response and reopen`);
    } finally { await context.close(); }
  }
  assert.deepEqual(fallback, [], 'selected relay never falls back to hub Core');
} finally { await browser?.close(); await hub?.stop(); if (node) await node.stop(); if (stub) await new Promise(r => stub.close(r)); }
