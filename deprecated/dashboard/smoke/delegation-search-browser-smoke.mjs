// Packaged Chat and real File/SQLite Inbox; synthetic data, no model or external effects.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdir, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {testPythonCommand} from '../../../scripts/test-python.mjs';
import {launchBrowser, loadPlaywright} from '../../../examples/dashboard-browser-smoke-support.mjs';
const repo = resolve(import.meta.dirname, '../../..');
const output = resolve(repo, 'output/playwright/delegation-search');
await mkdir(output, {recursive: true});
const fixturePath = resolve(repo, 'examples/personal-workspace-browser/steward_requests_fixture.py');
const command = testPythonCommand(`import runpy; runpy.run_path(${JSON.stringify(fixturePath)}, run_name="__main__")`, {repoRoot: repo});
const child = spawn(command.command, [...command.args, '--status-file', resolve(repo, 'examples/status.example.json'),
  '--long-history', '--canonical-storage', process.env.LOOPX_REQUEST_STORAGE ?? 'sqlite',
  ...(process.env.LOOPX_SEARCH_ASSETS ? ['--assets-dir', process.env.LOOPX_SEARCH_ASSETS] : [])],
  {cwd: repo, env: {...process.env, LOOPX_USAGE_PING: '0'}, stdio: ['pipe', 'pipe', 'pipe']});
const exited = once(child, 'exit');
let stderr = '';
child.stderr.on('data', value => stderr += value);
const queue = [], waiting = [];
createInterface({input: child.stdout}).on('line', line => {
  try {const value = JSON.parse(line); if (waiting.length) waiting.shift()(value); else queue.push(value);} catch { /* startup banner */ }
});
const next = () => new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error(`Fixture timeout: ${stderr}`)), 90000);
  const receive = value => {clearTimeout(timer); resolve(value);};
  if (queue.length) receive(queue.shift()); else waiting.push(receive);
});
async function fixture(action) {child.stdin.write(action + '\n'); return next();}
let browser, page;
try {
  const ready = await next(); assert.equal(ready.event, 'ready');
  const source = await fetch(ready.origin + '/api/chat/app-steward');
  assert.equal(source.status, 200, 'The fixture must install the real conversation source owner');
  assert.deepEqual(await source.json(), {ok: true, binding_id: null, session_id: null});
  browser = await launchBrowser(loadPlaywright().chromium);
  page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  await page.addInitScript(() => {if (!localStorage.getItem('loopx-pw-locale')) localStorage.setItem('loopx-pw-locale', 'zh-CN');});
  const writes = []; page.on('request', request => {if (request.method() !== 'GET') writes.push(new URL(request.url()).pathname);});
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  const inventoryRequests = [];
  page.on('request', request => {if (new URL(request.url()).pathname === '/api/chat/request-inventory') inventoryRequests.push(request);});
  // The fixture serves the conversation source owner, so the page reads the
  // real answer. An interception here would hide the later source refusal.
  await page.goto(ready.origin + '/chat/');
  await page.getByRole('navigation', {name: '管家视图'}).getByRole('button', {name: /^(Chat|对话)$/}).click();
  await page.getByText('复核迁移说明中的示例', {exact: true}).filter({visible: true}).first().waitFor();
  assert.equal(inventoryRequests.length, 0, 'A closed delegation reader must not scan the whole history');
  const trigger = page.getByRole('button', {name: /委派，.*条待跟进/});
  let releaseFirst, sawFirst;
  const firstSeen = new Promise(resolve => sawFirst = resolve);
  let firstRead = true;
  await page.route('**/api/chat/request-inventory?*', async route => {
    if (!firstRead) return route.continue();
    firstRead = false;
    const response = await route.fetch(); sawFirst();
    await new Promise(resolve => releaseFirst = resolve);
    return route.fulfill({response}).catch(() => {});
  });
  await trigger.click();
  const dialog = page.getByRole('dialog', {name: '委派', exact: true});
  await firstSeen;
  const loadingNext = dialog.getByRole('button', {name: '加载下一页', exact: true});
  assert.equal(await loadingNext.getAttribute('aria-disabled'), 'true');
  assert.ok(await loadingNext.evaluate(node => {const box = node.getBoundingClientRect(); return box.top >= 0 && box.bottom <= innerHeight;}));
  await page.screenshot({path: resolve(output, 'loading-pagination.png')});
  await fixture('conversation-arrival');
  await page.getByText('新的委派阅读测试消息。', {exact: true}).waitFor({state: 'attached'});
  assert.equal(inventoryRequests.length, 1, 'A conversation arrival cannot cancel and restart an in-flight inventory');
  releaseFirst();
  await dialog.locator('.conversation-request-row').first().waitFor();
  await page.unroute('**/api/chat/request-inventory?*');
  if (process.env.LOOPX_SEARCH_BEFORE === '1') {
    await page.screenshot({path: resolve(output, 'before-desktop.png')});
    await page.setViewportSize({width: 390, height: 844});
    await page.screenshot({path: resolve(output, 'before-narrow.png')});
  } else {
    const input = dialog.getByRole('searchbox', {name: '搜索委派'});
    const search = async text => {await input.fill(text); await dialog.getByRole('button', {name: '搜索', exact: true}).click();};
    const rows = count => page.waitForFunction(expected => document.querySelectorAll('.conversation-request-row').length === expected && document.querySelector('.conversation-requests-body')?.getAttribute('aria-busy') === 'false', count);
    const settled = () => page.waitForFunction(() => document.querySelector('.conversation-requests-body')?.getAttribute('aria-busy') === 'false');
    await settled(); await page.screenshot({path: resolve(output, 'after-desktop.png')});
    await rows(12);
    assert.ok(inventoryRequests.every(request => new URL(request.url()).searchParams.get('include_work') === 'false'),
      'Collapsed lists must not read Core linked work');
    await search('核对账单导出的字段映射'); await rows(1);
    await search('核对账单导出的字段映射'); await settled();
    await rows(1);
    assert.equal(await trigger.getAttribute('aria-label'), '委派，13 条待跟进');
    await dialog.locator('.conversation-request-row > summary').click();
    const workRead = page.waitForRequest(request => new URL(request.url()).searchParams.get('include_work') === 'true');
    await dialog.getByText('关联工作与记录', {exact: true}).click();
    assert.equal(new URL((await workRead).url()).searchParams.get('limit'), '1');
    await dialog.getByText(/请求版本 1 ·/).waitFor();
    const original = dialog.getByText('原对话', {exact: true});
    const articles = dialog.locator('.conversation-request-detail article');
    // Workspace startup may attempt Session admission with this synthetic
    // executor. It is rejected by the fixture. The original reader must add
    // no writes of its own; keep that boundary distinct from startup.
    const beforeOriginal = await fixture('inspect'), originalWrites = writes.length;
    await fixture('history-corrupt'); await original.click();
    await dialog.getByRole('alert').waitFor();
    assert.equal(await articles.count(), 0, 'A damaged original must not look like a complete conversation');
    await page.screenshot({path: resolve(output, 'original-unavailable.png')});
    await fixture('history-recover'); await original.click();
    let releaseHistory, sawHistory;
    let historyMode = 'hold';
    const seenHistory = new Promise(resolve => sawHistory = resolve);
    await page.route(`**/api/chat/sessions/${ready.session_id}?*`, async route => {
      const url = new URL(route.request().url());
      assert.ok(url.searchParams.get('turn_id'), 'Original reading must select its exact Turn');
      // The real owner serves one-message pages to exercise full-Turn staging
      // without fetching hundreds of unrelated messages to force a boundary.
      url.searchParams.set('message_limit', '1');
      if (!url.searchParams.has('message_cursor')) return route.fulfill({response: await route.fetch({url: url.href})});
      if (historyMode === 'fault') return route.fulfill({status: 503, json: {ok: false}});
      const response = await route.fetch({url: url.href});
      if (historyMode === 'wrong-turn' || historyMode === 'foreign-message') {
        const body = await response.json();
        if (historyMode === 'wrong-turn') body.message_page.turn_id = 'other-original';
        else body.messages[0].turn_id = 'other-original';
        return route.fulfill({json: body});
      }
      if (historyMode === 'hold') {sawHistory(); await new Promise(resolve => releaseHistory = resolve);}
      return route.fulfill({response}).catch(() => {});
    });
    await original.click(); await seenHistory;
    assert.equal(await articles.count(), 0, 'Do not show the first-page question before reading its second-page answer');
    releaseHistory(); historyMode = 'normal';
    await articles.nth(1).waitFor();
    const body = '核对账单导出的字段映射\n\n' + '完整原始要求。Original evidence. '.repeat(600) + '完整正文结束。';
    assert.equal(await articles.first().locator(':scope > .personal-md').innerText(), body);
    assert.equal(await articles.count(), 2, 'Both original messages appear once, without unrelated Turns');
    await page.screenshot({path: resolve(output, 'search-original.png')});
    await page.setViewportSize({width: 390, height: 844});
    await articles.nth(1).scrollIntoViewIfNeeded();
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await page.screenshot({path: resolve(output, 'original-narrow-end.png')});
    await page.setViewportSize({width: 1440, height: 1000});
    await original.click(); historyMode = 'fault'; await original.click();
    await dialog.getByRole('alert').waitFor(); assert.equal(await articles.count(), 0);
    for (const invalid of ['wrong-turn', 'foreign-message']) {
      await original.click(); historyMode = invalid; await original.click();
      await dialog.getByRole('alert').waitFor(); assert.equal(await articles.count(), 0);
    }
    await original.click(); historyMode = 'normal'; await original.click(); await articles.nth(1).waitFor();
    await original.click(); historyMode = 'hold';
    const lateHistory = new Promise(resolve => sawHistory = resolve);
    await original.click(); await lateHistory; await original.click();
    releaseHistory(); historyMode = 'normal';
    assert.equal(await articles.count(), 0, 'Closing cancels the full read, including its held later page');
    await original.click(); await articles.nth(1).waitFor();
    await page.unroute(`**/api/chat/sessions/${ready.session_id}?*`);
    const afterOriginal = await fixture('inspect');
    assert.equal(afterOriginal.posts, beforeOriginal.posts);
    assert.deepEqual(writes.slice(originalWrites), [], 'Reading, retrying and closing originals cannot submit an operation');

    // Use the real inventory and original Turn reader with the typed overlap
    // already exercised by collaboration_turn_context.test.ts.
    const inventoryRoute = '**/api/chat/request-inventory?*';
    await page.route(inventoryRoute, async route => {
      const response = await route.fetch();
      const data = await response.json();
      const row = data.rows[0];
      if (row) {
        row.control_state = 'effect_pending';
        row.agenda.step = 'reconcile_reservation';
        row.returns.push({phase: 'conclusion', status: 'explicit_unverified', error: 'manager_return_payload_conflict'});
      }
      await route.fulfill({response, json: data});
    });
    await dialog.getByRole('button', {name: '清空', exact: true}).click(); await rows(12);
    const conflicted = dialog.locator('.conversation-request-row').first();
    await conflicted.locator(':scope > summary').scrollIntoViewIfNeeded();
    await page.screenshot({path: resolve(output, 'return-verification-desktop.png')});
    await conflicted.getByText('原操作待收尾', {exact: false}).waitFor();
    await conflicted.getByText('回传待核对', {exact: true}).waitFor();
    assert.equal(await dialog.getByText('回传待核对', {exact: true}).count(), 1);
    await page.setViewportSize({width: 390, height: 844});
    await conflicted.locator(':scope > summary').scrollIntoViewIfNeeded();
    await page.screenshot({path: resolve(output, 'return-verification-narrow-summary.png')});
    if (await conflicted.getAttribute('open') === null) await conflicted.locator(':scope > summary').click();
    await conflicted.getByText('核对原对话', {exact: true}).click();
    await conflicted.locator('.conversation-request-detail article').nth(1).waitFor();
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await page.screenshot({path: resolve(output, 'return-verification-narrow.png')});
    assert.deepEqual(writes.slice(originalWrites), [], 'Return verification reads the original conversation without changing it');
    await page.unroute(inventoryRoute);
    await page.setViewportSize({width: 1440, height: 1000});
    await search('no matching request'); await settled();
    await dialog.getByText('未找到匹配的委派。', {exact: true}).waitFor();
    await dialog.getByRole('button', {name: '清空', exact: true}).click(); await settled();
    await rows(12);
    await page.setViewportSize({width: 390, height: 844});
    const more = dialog.getByRole('button', {name: '加载下一页', exact: true});
    assert.ok(await more.evaluate(node => {
      const box = node.getBoundingClientRect();
      return box.top >= 0 && box.bottom <= innerHeight;
    }), 'The next page must be reachable without scrolling through the current page');
    await more.focus(); await page.keyboard.press('Enter'); await settled();
    await rows(13);
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), '已显示 13 / 13',
      'Finishing keyboard pagination keeps focus on its result');
    await page.setViewportSize({width: 1440, height: 1000});
    await fixture('fault'); await search('reviewer'); await settled();
    await dialog.getByRole('alert').waitFor();
    await rows(0);
    await page.screenshot({path: resolve(output, 'read-failure.png')});
    await fixture('recover'); await dialog.getByRole('button', {name: '重试', exact: true}).click(); await settled();
    await rows(4);
    const inspected = await fixture('inspect');
    assert.equal(inspected.source_unchanged, true);
    assert.equal(inspected.chat_unchanged, true, 'History recovery restored the fixture journal; browsing leaves it unchanged');
    assert.equal(inspected.posts, beforeOriginal.posts);
    assert.equal(inspected.turn_count, 13, 'Reading original pages cannot execute another Turn');

    await fixture('local-source-unavailable');
    const denied = await fetch(`${ready.origin}/api/chat/request-inventory?session_id=${ready.session_id}`);
    assert.equal(denied.status, 400);
    assert.equal((await denied.json()).error_code, 'request_inventory_unavailable');
    await dialog.getByRole('button', {name: '刷新委派', exact: true}).click(); await settled();
    await dialog.getByRole('alert').waitFor(); await rows(0);
    assert.equal(await trigger.getAttribute('aria-label'), '委派，— 条待跟进');
    await dialog.getByText('记录数量未知', {exact: true}).waitFor();
    assert.equal(await dialog.getByRole('button', {name: '加载下一页', exact: true}).getAttribute('aria-disabled'), 'true');
    // Changing the filter must not turn the same missing source into a new
    // empty workspace, nor may an unsuccessful retry lose that distinction.
    await search('builder'); await settled(); await dialog.getByRole('alert').waitFor();
    // The failed filter's alert can outlive the click. Observe the retry's
    // actual manager lookup before allowing the fixture to recover.
    const [deniedRetry] = await Promise.all([
      page.waitForResponse(response => {
        const url = new URL(response.url());
        return url.pathname === '/api/chat/sessions' && url.searchParams.get('channel_id') === 'manager'
          || url.pathname === '/api/chat/request-inventory' && url.searchParams.get('search') === 'builder';
      }),
      dialog.getByRole('button', {name: '重试', exact: true}).click(),
    ]);
    if (new URL(deniedRetry.url()).pathname === '/api/chat/sessions') {
      assert.equal((await deniedRetry.json()).sessions.some(row => row.channel_id === 'manager'), false);
    } else {
      assert.equal(deniedRetry.status(), 400);
    }
    await settled(); await dialog.getByRole('alert').waitFor(); await rows(0);
    await fixture('local-source-recover');
    await dialog.getByRole('button', {name: '重试', exact: true}).click(); await settled(); await rows(9);
    await search('reviewer'); await rows(4);
    assert.equal((await fixture('inspect')).source_unchanged, true);
    await fixture('deliver'); await search('复核迁移说明中的示例'); await settled();
    await dialog.getByText('未找到匹配的委派。', {exact: true}).waitFor();
    await dialog.getByRole('button', {name: '全部记录', exact: true}).click(); await settled();
    await rows(1);
    await dialog.getByText('已回传', {exact: true}).waitFor();
    let release, observed;
    const seen = new Promise(resolve => observed = resolve), hold = new Promise(resolve => release = resolve);
    await page.route('**/api/chat/request-inventory?*', async route => {
      if (new URL(route.request().url()).searchParams.get('search') !== 'builder') return route.continue();
      const response = await route.fetch(); observed(); await hold;
      await route.fulfill({response}).catch(() => {});
    });
    await search('builder'); await seen;
    await dialog.getByRole('button', {name: '清空', exact: true}).click(); await settled();
    release(); await page.unroute('**/api/chat/request-inventory?*');
    assert.equal(await input.inputValue(), '');
    await rows(12);
    await page.keyboard.press('Escape'); assert.equal(await trigger.evaluate(node => node === document.activeElement), true);
    await trigger.click(); await settled(); await search('reviewer'); await settled();
    await page.keyboard.press('Escape');
    await page.locator('.personal-goal-link').first().click();
    await page.locator('.personal-manager-link').click();
    await trigger.click(); await rows(12);
    assert.equal(await input.inputValue(), '', 'a different workspace must not retain the query');
    await search('reviewer'); await rows(4);
    await page.setViewportSize({width: 390, height: 844});
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await page.screenshot({path: resolve(output, 'after-narrow.png')});
    await page.keyboard.press('Escape');
    await page.evaluate(() => localStorage.setItem('loopx-pw-locale', 'en'));
    await page.reload(); await page.getByRole('button', {name: /Delegations,.*awaiting follow-up/}).click();
    await page.getByRole('searchbox', {name: 'Search delegations'}).waitFor();
    await fixture('source-unavailable'); await page.reload();
    assert.equal((await fetch(ready.origin + '/api/chat/app-steward')).status, 409);
    await page.getByRole('alert').filter({hasText: 'The original steward conversation is unavailable.'}).waitFor();
    assert.equal(await page.getByRole('button', {name: /Delegations,.*awaiting follow-up/}).count(), 0);
    await fixture('source-recover'); await page.getByRole('button', {name: 'Retry history', exact: true}).click();
    await page.getByRole('button', {name: /Delegations,.*awaiting follow-up/}).click();
    await page.getByRole('searchbox', {name: 'Search delegations'}).waitFor();
    const english = page.getByRole('dialog', {name: 'Delegations', exact: true});
    await english.getByRole('button', {name: 'All records', exact: true}).click(); await rows(12);
    // A real return changes ordering and the snapshot while More is reading.
    // Rebuild from the beginning, but fulfill this click's requested extent;
    // the parent message refresh must not replace it with the old page count.
    await fixture('report-window');
    const nextPage = english.getByRole('button', {name: 'Load next page', exact: true});
    // A parent refresh can temporarily aria-disable paging after the fixture
    // returns. Click waits for actionability; raw Enter can be ignored while
    // busy. Keyboard activation and result focus are exercised above.
    await nextPage.click(); await rows(13);
    assert.equal(await english.getByRole('button', {name: 'Load next page', exact: true}).count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), '13 / 13 shown');
    await english.getByRole('button', {name: 'Awaiting follow-up', exact: true}).click(); await rows(11);
    // A useful reply can retain actual work even after delivery. Its later
    // append-only result resolves this request, without settling its neighbors.
    await fixture('report-partial');
    await english.getByRole('button', {name: 'Refresh delegations', exact: true}).click();
    await english.getByRole('searchbox', {name: 'Search delegations'}).fill('核对账单导出的字段映射');
    // Wait for the actual submit control: a refresh can start after the click
    // settles, so Enter while its submit button is disabled would be ignored.
    await english.getByRole('button', {name: 'Search', exact: true}).click();
    await rows(1);
    await english.getByText('Partial result returned', {exact: true}).waitFor();
    await english.locator('.conversation-request-row > summary').click();
    await english.getByRole('heading', {name: 'Remaining work', exact: true}).waitFor();
    assert.ok(await english.getByText('在隔离安装包中验证账单字段映射与失败恢复。', {exact: true}).isVisible());
    await fixture('complete-partial');
    await english.getByRole('button', {name: 'Refresh delegations', exact: true}).click(); await rows(0);
    await english.getByRole('button', {name: 'All records', exact: true}).click(); await rows(1);
    await english.getByText('Returned', {exact: true}).waitFor();
    // A slow filter read must not erase the last readable view or relabel its
    // rows/counts. Hold a real backend response, then challenge cancellation.
    await english.getByRole('button', {name: 'Clear', exact: true}).click(); await settled(); await rows(12);
    await page.setViewportSize({width: 390, height: 844});
    const allRecords = english.getByRole('button', {name: 'All records', exact: true});
    const followUp = english.getByRole('button', {name: 'Awaiting follow-up', exact: true});
    const shownBeforeSwitch = await english.locator('.conversation-request-row > summary > strong').allTextContents();
    const countBeforeSwitch = await english.locator('.conversation-requests-pagination [role=status]').innerText();
    async function holdFollowUp() {
      let seen, release, finished;
      const observed = new Promise(resolve => seen = resolve), held = new Promise(resolve => release = resolve);
      const completed = new Promise(resolve => finished = resolve);
      let heldOnce = false;
      await page.route('**/api/chat/request-inventory?*', async route => {
        if (new URL(route.request().url()).searchParams.get('view') !== 'unfinished' || heldOnce) return route.continue();
        heldOnce = true;
        const response = await route.fetch(); seen(); await held;
        try {await route.fulfill({response});} catch { /* cancelled read */ } finally {finished();}
      });
      return {observed, release, completed};
    }
    const delayedSwitch = await holdFollowUp();
    await followUp.click(); await delayedSwitch.observed;
    assert.deepEqual(await english.locator('.conversation-request-row > summary > strong').allTextContents(), shownBeforeSwitch);
    assert.equal(await english.locator('.conversation-requests-pagination [role=status]').innerText(), countBeforeSwitch);
    assert.equal(await allRecords.getAttribute('aria-pressed'), 'true', 'Selected tab describes the published rows');
    assert.equal(await followUp.getAttribute('aria-busy'), 'true', 'The requested view exposes its unfinished read');
    assert.ok(await english.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await page.screenshot({path: resolve(output, 'view-switch-narrow.png')});
    await allRecords.click(); await settled();
    delayedSwitch.release(); await delayedSwitch.completed;
    await page.unroute('**/api/chat/request-inventory?*');
    await rows(12); assert.equal(await allRecords.getAttribute('aria-pressed'), 'true');
    await followUp.click(); await rows(11);
    assert.equal(await followUp.getAttribute('aria-pressed'), 'true');
    await fixture('fault'); await allRecords.click(); await settled(); await rows(0);
    await english.getByRole('alert').waitFor();
    await english.getByText('Record count unknown', {exact: true}).waitFor();
    await fixture('recover'); await english.getByRole('button', {name: 'Retry', exact: true}).click(); await rows(12);
    const interruptedSwitch = await holdFollowUp();
    await followUp.click(); await interruptedSwitch.observed;
    await page.keyboard.press('Escape');
    interruptedSwitch.release(); await interruptedSwitch.completed;
    await page.unroute('**/api/chat/request-inventory?*');
    await page.getByRole('button', {name: /Delegations,.*awaiting follow-up/}).click();
    assert.equal(await allRecords.getAttribute('aria-pressed'), 'false', 'Reopening cannot briefly show a historical view as the default');
    await rows(11);
    assert.equal(writes.some(path => /request-(?:inventory|control)|team-work/.test(path)), false);
    assert.deepEqual(errors, []);
    console.log('PASS: packaged search, pre-pagination match, count, complete original across real pages, long body, corrupt journal and later-page failure/recovery, close/reopen, clear/paging, changed-snapshot More, partial/final returned history, stale response, Escape/focus, workspace isolation, narrow layout, English and source refusal/recovery; explicit fixture reports update return state, original-reader POST delta zero and no new Turns.');
  }
} catch (error) {
  if (page) {await page.screenshot({path: resolve(output, 'failure.png')}).catch(() => {}); await writeFile(resolve(output, 'failure.txt'), await page.locator('body').innerText());}
  throw error;
} finally {
  await page?.unrouteAll({behavior: 'ignoreErrors'});
  await browser?.close(); child.stdin.end('stop\n');
  let timer;
  try {
    const [code] = await Promise.race([exited, new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error('Owned fixture did not stop')), 15000);
    })]);
    assert.equal(code, 0, stderr);
  } finally {clearTimeout(timer);}
}
