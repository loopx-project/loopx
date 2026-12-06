import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { Store } from '../../daemon/dist/store.js';
import { api, launchBrowser, startDaemon } from '../harness.mjs';

test('the shipped Steward exposes pending Worker sources per matter and reaches the next page', async () => {
  const hub = await startDaemon();
  const store = new Store(hub.dataDir);
  const browser = await launchBrowser();
  const matter = 'review-matter', sibling = 'confirmed-matter';
  const stamp = '2026-11-01T12:00:00.000Z';
  const shots = process.env.LOOPX_WORKBENCH_WORKER_REVIEW_SHOTS;
  const addSource = n => {
    const suffix = String(n).padStart(3, '0'), ref = 'om_example_' + suffix;
    store.insertSignal('lark-message:' + ref, {
      summary: '材料记录 ' + suffix, source: { type: 'lark-message', ref, ...(n === 51 ? {} : { url: 'https://example.invalid/message/' + ref }) },
    }, { outcome: 'unconfirmed', matterIds: [matter, sibling],
      workerStates: [{ matterId: matter, state: 'unconfirmed' }],
      deliveries: [{ matterId: sibling, threadId: 'sibling-worker' }] }, stamp);
  };
  try {
    store.createTodo(matter, '核对季度材料', null, {});
    store.createTodo(sibling, '已确认的兄弟事项', null, {});
    addSource(1);
    store.insertSignal('lark-message:router-only', { summary: '助手待核对', source: { type: 'lark-message', ref: 'router-only' } },
      { outcome: 'unconfirmed', reason: 'original-turn-missing' }, stamp);
    if (shots) await mkdir(shots, { recursive: true });
    for (const [route, width, height, theme, paged] of [
      ['/', 1440, 900, 'light', false], ['/#/steward', 1440, 900, 'dark', false],
      ['/#/todos', 390, 844, 'light', false], ['/', 390, 844, 'dark', true],
    ]) {
      if (paged) for (let n = 2; n <= 51; n++) addSource(n);
      const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme });
      try {
        await context.addInitScript(({ token, theme }) => {
          localStorage.setItem('calli.token', token);
          localStorage.setItem('calli.appearance', JSON.stringify({ mode: theme, palette: 'paper' }));
        }, { token: hub.token, theme });
        const page = await context.newPage();
        // Only the independent Core chat is synthetic. The browser reads all Todos and signals from the Hub.
        await page.route('**/api/loopx/status.json*', r => r.fulfill({ json: { run_history: { goals: [] }, served_at: new Date().toISOString() } }));
        await page.route('**/api/loopx/api/chat/sessions', r => r.fulfill({ json: { session_id: 'review-session' } }));
        await page.route('**/api/loopx/api/chat/sessions/review-session', r => r.fulfill({ json: { messages: [] } }));
        const reads = [];
        page.on('request', req => {
          const url = new URL(req.url());
          if (url.pathname.startsWith('/api/personal/signals') && url.searchParams.get('view') !== 'count') reads.push(url);
        });
        let indexRecovery;
        if (paged) await page.route('**/api/todos', async r => {
          if (!indexRecovery) return r.fulfill({ status: 503, json: { error: 'temporary failure' } });
          await indexRecovery;
          return r.continue();
        });
        await page.goto(hub.base + route);
        if (paged) {
          await page.getByRole('button', { name: '未能读取飞书投递状态' }).click();
          const retry = page.getByRole('region', { name: '飞书投递待核对' }).getByRole('alert').getByRole('button');
          let restoreConnection;
          indexRecovery = new Promise(resolve => { restoreConnection = resolve; });
          try { await retry.click(); } finally { restoreConnection(); }
          await page.getByRole('button', { name: /核对季度材料/ }).waitFor();
          await page.unroute('**/api/todos');
          await page.keyboard.press('Escape');
        }
        const entry = page.getByRole('button', { name: (paged ? '51' : '1') + ' 条投递待核对', exact: true });
        const routerEntry = page.getByRole('button', { name: '1 条飞书消息待核对', exact: true });
        await entry.waitFor();
        await routerEntry.waitFor();
        if (route !== '/') await page.locator('.steward-composer textarea:not([disabled])').waitFor();
        assert.equal(reads.length, 0);
        await page.evaluate(() => document.fonts.ready);
        for (const button of [entry, routerEntry]) assert.ok(await button.evaluate(el => {
          const r = el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
        }), 'both review buttons must be clickable when Router and Worker deliveries coexist');
        const shot = async name => { if (shots) await page.screenshot({ path: join(shots, name + '-' + width + '-' + theme + '.png'), animations: 'disabled' }); };
        await shot('entry');
        if (route === '/#/steward') await page.locator('button.topbar-overview').click();
        else await entry.click();
        const group = page.getByRole('region', { name: '飞书投递待核对' });
        await group.waitFor();
        const subject = group.getByRole('button', { name: /核对季度材料/ });
        await subject.waitFor();
        assert.equal(await group.getByText('已确认的兄弟事项').count(), 0);
        assert.equal(reads.length, 0, 'opening the overview reads only matter counts');
        await shot('overview');
        await subject.click();
        await group.getByText('材料记录 001', { exact: true }).waitFor();
        const sources = group.locator('[data-signal-key]');
        assert.equal(await sources.count(), paged ? 50 : 1);
        assert.equal(await sources.first().getByRole('link', { name: '打开原文' }).getAttribute('href'), 'https://example.invalid/message/om_example_001');
        assert.equal(reads.length, 1);
        assert.equal(reads[0].searchParams.get('matterId'), matter);
        await shot('source');
        if (paged) {
          const next = group.getByRole('button', { name: '下一页来源' });
          await page.route('**/api/personal/signals?*cursor=*', r => r.fulfill({ status: 503, json: { error: 'temporary failure' } }), { times: 1 });
          await next.click();
          await group.getByRole('alert').getByRole('button').click();
          await group.getByText('材料记录 051', { exact: true }).waitFor();
          assert.equal(await sources.count(), 1);
          assert.ok(await sources.getByText('om_example_051', { exact: true }).isVisible());
          assert.equal(await sources.getByRole('link').count(), 0);
          assert.equal(await next.count(), 0);
          assert.equal(reads.at(-1).searchParams.get('cursor'), reads.at(-2).searchParams.get('cursor'));
          await shot('last-page');
          await group.getByRole('button', { name: '上一页来源' }).click();
          await group.getByText('材料记录 001', { exact: true }).waitFor();
          assert.equal(await sources.count(), 50);
          await next.click();
          await group.getByText('材料记录 051', { exact: true }).waitFor();
          // Announce a changed Hub projection over its normal Todo event stream.
          addSource(52);
          const update = await api(hub, '/api/todos/' + sibling, { method: 'PATCH', body: JSON.stringify({ touch: true }) });
          assert.equal(update.status, 200);
          await group.getByRole('button', { name: /52 条投递待核对/ }).waitFor();
          await group.getByText('材料记录 001', { exact: true }).waitFor();
        }
        assert.ok(reads.every(url => url.pathname === '/api/personal/signals' && url.searchParams.get('matterId') === matter));
        if (width === 390) {
          await page.keyboard.press('Escape');
          await routerEntry.click();
          await page.getByRole('dialog', { name: '飞书待核对' }).getByText('助手待核对', { exact: true }).waitFor();
        }
      } finally { await context.close(); }
    }
    const todos = await (await api(hub, '/api/todos')).json();
    assert.equal(todos.find(t => t.id === matter).unconfirmedWorkerDeliveries, 52);
    assert.equal(todos.find(t => t.id === sibling).unconfirmedWorkerDeliveries, undefined);
    assert.equal(store.db.prepare("SELECT COUNT(*) AS n FROM events WHERE type='turn.started'").get().n, 0);
  } finally { await browser.close(); store.close(); await hub.stop(); }
});
