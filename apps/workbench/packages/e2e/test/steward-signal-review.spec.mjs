import test from 'node:test';
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { mkdir } from 'node:fs/promises';
import { Store } from '../../daemon/dist/store.js';
import { routerSourceRef } from '../../daemon/dist/router-signal-receipts.js';
import { api, launchBrowser, startDaemon } from '../harness.mjs';

test('home, the steward and the todos bookmark expose and reconcile a source without a matter', async () => {
  const hub = await startDaemon();
  const store = new Store(hub.dataDir);
  const browser = await launchBrowser();
  try {
    const key = 'lark-message:om_synthetic_review';
    const payload = {summary: '核对季度材料', source: {type: 'lark-message', ref: 'om_synthetic_review',
      from: '示例同事', url: 'https://example.invalid/source/om_synthetic_review'}};
    store.insertSignal(key, payload, {outcome: 'unconfirmed', reason: 'original-turn-missing'});
    store.insertSignal('lark-message:confirmed', {summary: '已经确认的兄弟消息'}, {outcome: 'router'});
    const threadId = '11111111-1111-4111-8111-111111111111';
    store.createThread({id: threadId, agent:'pi', cwd:hub.workdir, title:'原接收对话', permissionMode:'ask', model:null, effort:null});
    for (const [width, height, theme, path] of [[1440, 900, 'light', '/'], [1440, 900, 'dark', '/#/steward'], [390, 844, 'light', '/#/steward'], [390, 844, 'dark', '/#/todos']]) {
      const context = await browser.newContext({viewport:{width,height}, colorScheme: theme});
      try {
        await context.addInitScript(({token, theme}) => {
          localStorage.setItem('calli.token', token);
          localStorage.setItem('calli.appearance', JSON.stringify({mode: theme, palette: 'paper'}));
        }, {token:hub.token,theme});
        const page = await context.newPage();
        // Only the unrelated Core conversation is synthetic. The signal requests go to the running Hub.
        if (path === '/#/steward') {
          await page.route('**/api/loopx/status.json*', route => route.fulfill({json: {run_history: {goals: []}, served_at: new Date().toISOString()}}));
          await page.route('**/api/loopx/api/chat/sessions', route => route.fulfill({json: {session_id: 'review-session'}}));
          await page.route('**/api/loopx/api/chat/sessions/review-session', route => route.fulfill({json: {messages: []}}));
        }
        const requests = [];
        page.on('request', req => requests.push({method:req.method(),url:new URL(req.url())}));
        await page.goto(hub.base + path);
        if (path === '/') await page.locator('.sidebar-inner').waitFor({state:'attached'});
        else await page.locator('.steward-page.is-chat').waitFor();
        if (path === '/#/steward') await page.locator('.steward-composer textarea:not([disabled])').waitFor();
        const entry = page.getByRole('button', {name: '1 条飞书消息待核对'});
        await entry.waitFor({timeout:12000});
        const header = await page.locator('.main > .topbar').boundingBox();
        const button = await entry.boundingBox();
        assert.ok(button && (!header || button.y >= header.y + header.height - 1), 'the floating header leaves the review entry fully visible');
        const listReads = () => requests.filter(r => r.url.pathname === '/api/personal/signals' && !r.url.searchParams.has('view'));
        assert.equal(listReads().length, 0);
        const shots = process.env.LOOPX_WORKBENCH_SIGNAL_REVIEW_SHOTS;
        if (shots) {
          await mkdir(shots, {recursive:true});
          await page.getByText('正在读取对话…', {exact:true}).waitFor({state:'hidden'});
          await page.evaluate(() => document.fonts.ready);
          await page.screenshot({path:join(shots, `default-${width}-${theme}.png`), animations:'disabled'});
        }
        await entry.click();
        const dialog = page.getByRole('dialog', {name:'飞书待核对'});
        await dialog.getByText(payload.summary, {exact:true}).waitFor();
        assert.equal(await dialog.getByText('已经确认的兄弟消息').count(), 0);
        assert.equal(await dialog.getByRole('link', {name:'查看飞书来源'}).getAttribute('href'), payload.source.url);
        assert.equal(listReads().length, 1);
        if (shots) await page.screenshot({path:join(shots, `source-${width}-${theme}.png`), animations:'disabled'});
        await dialog.getByRole('button', {name:'核对回执'}).click();
        await dialog.getByRole('status').filter({hasText:'原回执仍未确认'}).waitFor();
        if (path === '/#/todos') {
          const turnId = '22222222-2222-4222-8222-222222222222';
          store.transaction(() => {
            store.routerSignals.record([key],threadId,turnId,'started',hub.workdir);
            store.appendEvent(threadId,turnId,'turn.started',{routerSignalRefs:[routerSourceRef(key)]});
            store.appendEvent(threadId,turnId,'turn.done',{stopReason:'end_turn'});
          });
          await dialog.getByRole('button', {name:'核对回执'}).click();
          await dialog.getByRole('status').filter({hasText:'送了助手'}).waitFor();
          await dialog.getByRole('button', {name:'关闭'}).click();
          await entry.waitFor({state:'detached'});
          assert.equal((await (await api(hub,'/api/personal/signals?outcome=unconfirmed&view=count')).json()).count,0);
        }
        assert.equal(store.listTodos().length, 0);
      } finally { await context.close(); }
    }
  } finally { await browser.close(); store.close(); await hub.stop(); }
});
