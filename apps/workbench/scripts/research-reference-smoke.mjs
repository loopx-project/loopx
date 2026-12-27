// Real Core/SQLite history, prebuilt Workbench, synthetic measurements; no models.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'node:http';
import { startHistoryOwner } from '../../../examples/personal-workspace-browser/research-history.mjs';
import { startDaemon, openUi, launchBrowser, linkDaemon } from '../packages/e2e/harness.mjs';
const root = fileURLToPath(new URL('../../../', import.meta.url));
const dir = await mkdtemp(resolve(tmpdir(), 'research-reference-'));
const baseline = process.env.LOOPX_REFERENCE_BASELINE === '1';
const remote = process.env.LOOPX_REFERENCE_RELAY === '1';
const shots = process.env.LOOPX_REFERENCE_SHOTS;
let owner, hub, node, browser, unavailable, machine;
const fallback = [];
async function withinDeadline(promise) {
  let timer;
  try {
    return await Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('Read barrier did not settle within 30 seconds')), 30000);
    })]);
  } finally { clearTimeout(timer); }
}
try {
  const fixtures = [];
  for (const goal of ['reference-study', 'other-study']) {
    const file = resolve(dir, `${goal}.json`); fixtures.push(file);
    execFileSync(resolve(root, '.venv/bin/python'), ['-c', `
import json, sys
from loopx.capabilities.explore.result_log import build_explore_finding_event, build_explore_node_event
goal, file = sys.argv[1:]
events = [build_explore_node_event(goal_id=goal, node_id='question', title='Compare recorded experiments', status='blocked', blocked_reason='Awaiting follow-up', recorded_at='2026-12-01T00:00:00Z')]
for index, (candidate, quality, latency) in enumerate([('control', 5, 12), ('best-quality', 9, 10), ('best-latency', 7, 8), ('zero', 0, 0), ('unknown', None, None), ('control', 3, 14)]):
    evidence = f'result:synthetic-{index}'
    events.append(build_explore_finding_event(goal_id=goal, node_id='question', finding_id=f'recorded-{index}', title=f'Measurement-{index}', status='confirmed', summary='Synthetic recorded measurements', evidence_refs=[evidence], recorded_at=f'2026-12-{index+1:02}T01:00:00Z', measurements=[dict(metric=m, unit=u, higher_is_better=d, value=v, comparison_scope='fixed-sample', input_revision='input:fixed', evaluation_ref='method:fixed', candidate_ref=candidate, evidence_ref=evidence) for m,u,d,v in [('Quality','points',True,quality),('Latency','seconds',False,latency),('Fine higher','points',True,[0.500049,0.500051,0.500047,0,None,0.500049][index]),('Fine lower','points',False,[0.500049,0.500051,0.500047,0,None,0.500049][index])]]))
with open(file, 'w') as out: json.dump(dict(goal_id=goal, display_name='Synthetic experiment comparison', events=events), out)
`, goal, file], { cwd: root, env: { ...process.env, PYTHONPATH: root } });
  }
  owner = await startHistoryOwner(fixtures);
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: owner.base });
  if (remote) {
    node = hub;
    unavailable = createServer((req, res) => {
      if (req.url.includes('explore-results')) fallback.push(req.url);
      res.writeHead(503, { 'Content-Type': 'application/json' }); res.end('{"ok":false,"error":"Synthetic unavailable Core"}');
    });
    await new Promise(r => unavailable.listen(0, '127.0.0.1', r));
    hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${unavailable.address().port}` });
    machine = await linkDaemon(hub, node, 'fixture-node');
  }
  browser = await launchBrowser();
  for (const width of [1280, 390]) for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: theme });
    try {
      const page = await context.newPage(), reads = [], writes = [];
      page.on('request', req => { if (req.url().includes('/explore-results')) reads.push(req.url()); if (req.method() === 'POST') writes.push(req.url()); });
      await page.addInitScript(theme => localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'codex' })), theme);
      await openUi(page, hub);
      const selectHost = async name => {
        const tab = page.getByRole('tab', { includeHidden: true }).filter({ hasText: name });
        await tab.waitFor({ state: 'attached' });
        if (!await tab.isVisible()) await page.locator('.menu-btn').click();
        await tab.click();
      };
      if (remote) await selectHost('fixture-node');
      await page.goto(`${hub.base}/#/steward?goal=reference-study&section=research`);
      const group = metric => page.locator('.goal-research-group').filter({ has: page.locator('.goal-research-group-title > span:first-child', { hasText: metric }) });
      const quality = group('Quality'), latency = group('Latency');
      const row = (table, title) => table.locator('tbody tr').filter({ has: page.locator('td', { hasText: title }) });
      const delta = (table, title) => row(table, title).locator('td').nth(2).innerText();
      await quality.waitFor();
      await page.getByText('Synthetic experiment comparison', { exact: true }).first().waitFor();
      assert.equal(await delta(quality, 'Measurement-0'), '-4 points');
      const trigger = quality.getByRole('button', { name: /^比较参照:/ });
      if (shots) { await mkdir(shots, { recursive: true }); await quality.scrollIntoViewIfNeeded(); await page.screenshot({ path: resolve(shots, `${baseline ? 'before' : 'default'}-${width}-${theme}.png`) }); }
      if (baseline) {
        assert.equal(await trigger.count(), 0);
        console.log(`BASELINE ${width}/${theme}: only delta vs best; no reference selection`); continue;
      }
      let capturedMenu = false;
      const choose = async (table, title) => {
        const button = table.getByRole('button', { name: /^比较参照:/ });
        await button.focus(); await page.keyboard.press('Enter');
        const option = page.getByRole('button', { name: new RegExp(title) }).filter({ has: page.locator('.pop-item-hint') });
        const menu = page.getByRole('menu', { name: '比较参照', exact: true });
        await menu.waitFor();
        if (shots && !capturedMenu) { await page.screenshot({ path: resolve(shots, `menu-${width}-${theme}.png`) }); capturedMenu = true; }
        const bounds = await menu.boundingBox();
        assert(bounds.x >= 0 && bounds.x + bounds.width <= width + 1, 'reference menu fits viewport');
        const labels = await menu.locator('button:not(:disabled)').allTextContents();
        const index = labels.findIndex(label => label.includes(title)); assert(index >= 0);
        await page.keyboard.press('Home');
        for (let i = 0; i < index; i++) await page.keyboard.press('ArrowDown');
        assert(await option.evaluate(el => el === document.activeElement));
        await page.keyboard.press('Enter');
        assert(await button.evaluate(el => el === document.activeElement), 'selection restores trigger focus');
      };
      const readCount = reads.length;
      await choose(quality, 'Measurement-0');
      assert.equal(await delta(quality, 'Measurement-1'), '+4 points');
      assert.equal(await delta(quality, 'Measurement-0'), '0 points');
      assert.equal(await delta(quality, 'Measurement-4'), '—');
      assert(await row(quality, 'Measurement-1').evaluate(el => el.classList.contains('is-leader')));
      await choose(quality, 'Measurement-5'); // Same candidate, different recorded measurement.
      assert.equal(await delta(quality, 'Measurement-1'), '+6 points');
      await choose(quality, 'Measurement-3');
      assert.equal(await delta(quality, 'Measurement-1'), '+9 points');
      await choose(latency, 'Measurement-0');
      assert.equal(await delta(latency, 'Measurement-2'), '+4 seconds');
      assert.equal(await delta(latency, 'Measurement-5'), '-2 seconds');
      for (const [metric, higher] of [['Fine higher', true], ['Fine lower', false]]) {
        const fine = group(metric);
        await choose(fine, 'Measurement-0');
        assert.equal(await delta(fine, 'Measurement-1'), `${higher ? '+' : '-'}2e-6 points`);
        assert.equal(await delta(fine, 'Measurement-2'), `${higher ? '-' : '+'}2e-6 points`);
        assert.equal(await delta(fine, 'Measurement-0'), '0 points');
        assert.equal(await delta(fine, 'Measurement-5'), '0 points', 'equal independent records are truly zero');
        assert.equal(await delta(fine, 'Measurement-4'), '—');
        if (shots && higher) {
          await fine.scrollIntoViewIfNeeded();
          await page.screenshot({ path: resolve(shots, `fine-${width}-${theme}.png`) });
        }
      }
      await choose(quality, 'Measurement-0');
      assert.equal(reads.length, readCount, 'reference choice uses only retained measurements');
      const search = page.locator('.goal-research').getByRole('searchbox');
      await search.fill('Measurement-1');
      await quality.getByRole('status').waitFor();
      assert.equal(await delta(quality, 'Measurement-1'), '—', 'hidden reference is not replaced by best');
      await search.fill('');
      assert.equal(await delta(quality, 'Measurement-1'), '+4 points');
      await trigger.click();
      assert.equal(await page.getByRole('button', { name: /unknown.*Measurement-4/ }).isDisabled(), true);
      await page.keyboard.press('Escape');
      if (shots) { await quality.scrollIntoViewIfNeeded(); await page.screenshot({ path: resolve(shots, `reference-${width}-${theme}.png`) }); }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      let releaseRead, markReached, markSettled;
      const held = new Promise(resolve => { releaseRead = resolve; });
      const reached = new Promise(resolve => { markReached = resolve; });
      const settled = new Promise(resolve => { markSettled = resolve; });
      const pendingRead = async route => {
        const response = await route.fetch(); markReached(); await held;
        try { await route.fulfill({ response }); } catch { /* navigation may abort the browser request */ }
        finally { markSettled(); }
      };
      await page.route('**/explore-results?**', pendingRead, { times: 1 });
      await page.locator('.goal-research').getByRole('button', { name: '刷新', exact: true }).click();
      await withinDeadline(reached);
      await page.goto(`${hub.base}/#/steward?goal=other-study&section=research`);
      await quality.waitFor();
      assert.equal(await delta(quality, 'Measurement-1'), '0 points', 'other Goal does not inherit reference');
      await choose(quality, 'Measurement-5');
      releaseRead(); await withinDeadline(settled);
      assert.equal(await delta(quality, 'Measurement-1'), '+6 points', 'late old-Goal read does not replace current selection');
      if (remote) {
        await page.goto(`${hub.base}/#/machines`); await selectHost('本机'); await selectHost('fixture-node');
        await page.goto(`${hub.base}/#/steward?goal=reference-study&section=research`); await quality.waitFor();
        assert.equal(await delta(quality, 'Measurement-1'), '0 points', 'machine switch clears reference');
        assert(reads.every(url => new URL(url).pathname.startsWith(`/api/hosts/${machine.id}/proxy/loopx/`)));
        if (width === 390 && theme === 'dark') { await node.stop(); node = undefined; await quality.waitFor({ state: 'detached', timeout: 20000 }); }
      }
      assert.deepEqual(writes, []);
      console.log(`PASS ${remote ? 'relay' : 'local'} ${width}/${theme}: reference deltas, ranking, zero/unknown, duplicate candidate, filters, scope reset, keyboard, read-only`);
    } finally { await context.close(); }
  }
  assert.deepEqual(fallback, []);
  const state = await (await fetch(`${owner.base}/fixture/readback`)).json();
  assert.equal(state.mutation_attempts, 0); assert.equal(state.source_unchanged, true);
} finally {
  await browser?.close(); await hub?.stop(); await node?.stop(); await owner?.close();
  if (unavailable) await new Promise(r => unavailable.close(r));
  await rm(dir, { recursive: true, force: true });
}
