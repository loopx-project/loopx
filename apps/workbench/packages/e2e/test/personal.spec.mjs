import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { startDaemon, launchBrowser, openUi, api, closeSettings } from '../harness.mjs';

describe('legacy assistant workspace', { skip: 'LoopX Workbench replaces the legacy assistant and plans pages with the steward and Goals.' }, () => {

const wait = async fn => { for (let i = 0; i < 300; i++) { if (await fn()) return; await new Promise(r => setTimeout(r, 50)); } throw new Error('timed out'); };
const json = async (daemon, path, method = 'GET', body) => {
  const response = await api(daemon, path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, `${method} ${path}: ${response.status} ${response.ok ? '' : await response.text()}`);
  return response.status === 204 ? null : response.json();
};
const plans = async page => { await page.evaluate(() => { location.hash = '#/todos'; }); await page.locator('.todos-page').waitFor(); };

test('personal plans, delegation, proposals, lazy details, follow-up, wishes and push settings work in Chromium', async () => {
  const files = mkdtempSync(join(tmpdir(), 'loochat-push-ui-'));
  const config = join(files, 'config'), log = join(files, 'log'); writeFileSync(config, '{}'); writeFileSync(log, '');
  const daemon = await startDaemon({ HOME: files, LOOPX_WORKBENCH_LARK_CLI: resolve(import.meta.dirname, '../../daemon/test/fixtures/fake-lark-cli.mjs'), FAKE_LARK_CONFIG: config, FAKE_LARK_LOG: log }, { workdir: join(files, 'personal') });
  const browser = await launchBrowser();
  const shots = resolve(import.meta.dirname, '../shots/personal'); mkdirSync(shots, { recursive: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: 'light' });
    const page = await context.newPage();
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    const requests = []; page.on('request', r => requests.push(new URL(r.url()).pathname + new URL(r.url()).search));
    await openUi(page, daemon); await plans(page);
    // Defaults are immediately usable; delegation no longer opens setup first.
    const defaults = await json(daemon, '/api/personal/settings');
    assert.equal(defaults.directoryIsDefault, true); assert.equal(defaults.agent, 'pi'); assert.equal(defaults.model, null);
    await page.getByLabel('新计划', { exact: true }).fill('帮我安排周末行程');
    await page.getByRole('button', { name: '交给 agent', exact: true }).click(); await page.getByRole('menuitem', { name: '新开私人对话', exact: true }).click();
    await page.locator('.todos-page').waitFor({ state: 'detached' });
    assert.equal(await page.getByRole('region', { name: '私人设置' }).count(), 0);
    await plans(page); await page.locator('.personal-summary').click();
    let dialog = page.getByRole('region', { name: '私人设置' });
    await dialog.getByRole('button', { name: `${defaults.directoryDisplay}（默认）`, exact: true }).click();
    await page.getByRole('button', { name: '可用目录', exact: true }).click();
    assert.equal(await page.locator('.project-browser-folder', { hasText: defaults.directory }).count(), 0);
    const firstFolder = (await page.locator('.project-browser-folder').first().innerText()).split('\n')[0];
    await page.locator('.project-browser-folder').first().click();
    await page.getByRole('button', { name: `选择 ${firstFolder}`, exact: true }).click();
    await dialog.getByRole('button', { name: '实例默认模型', exact: true }).click();
    await page.getByRole('menuitemradio', { name: 'Plain', exact: true }).click();
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    const saved = await json(daemon, '/api/personal/settings');
    assert.equal(saved.directoryIsDefault, false); assert.equal(saved.directory, daemon.workdir); assert.equal(saved.model, 'fake/plain');
    // The private picker can restore its default without adding it as a project root.
    await page.locator('.personal-summary').click();
    await dialog.locator('.personal-directory').click();
    await page.getByRole('button', { name: '默认目录', exact: true }).click();
    await page.getByRole('button', { name: `选择 ${defaults.directory.split('/').pop()}`, exact: true }).click();
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    assert.equal((await json(daemon, '/api/personal/settings')).directoryIsDefault, true);
    assert.ok(!(await json(daemon, '/api/config')).workdirs.includes(defaults.directory));
    let todos = await json(daemon, '/api/todos');
    const delegated = todos.find(t => t.text === '帮我安排周末行程');
    assert.equal(delegated.threads.length, 1); assert.equal(delegated.threads[0].cwd, defaults.directory);
    await page.evaluate(id => { location.hash = `#/thread/${id}`; }, delegated.threads[0].id);
    await page.locator('.topbar-title', { hasText: delegated.text }).waitFor();
    assert.ok(await page.locator('.group-name', { hasText: '私人' }).count());
    await wait(async () => (await json(daemon, `/api/threads/${delegated.threads[0].id}`)).status !== 'running');
    await plans(page);
    await page.getByLabel('新计划', { exact: true }).fill('联系房东确认日期'); await page.getByLabel('新计划', { exact: true }).press('Enter');
    const existing = page.locator('.todo', { hasText: '联系房东确认日期' }); await existing.waitFor(); assert.equal(await existing.locator('.todo-details-toggle').count(), 0); await existing.hover();
    await existing.getByRole('button', { name: '交给 agent', exact: true }).click(); await page.getByRole('menuitem', { name: '新开私人对话', exact: true }).click();
    await page.locator('.todos-page').waitFor({ state: 'detached' });
    todos = await json(daemon, '/api/todos'); assert.equal(todos.find(t => t.text === '联系房东确认日期').threads.length, 1);
    for (const text of ['周五前交报销', '确认合同修改']) await json(daemon, '/api/todos', 'POST', { text });
    const thread = await json(daemon, '/api/threads', 'POST', { agent: 'pi', cwd: defaults.directory, title: '报销与安排' });
    await json(daemon, `/api/threads/${thread.id}/turns`, 'POST', { text: 'personal-ui' });
    await wait(async () => (await json(daemon, `/api/threads/${thread.id}`)).status !== 'running');
    await page.evaluate(id => { location.hash = `#/thread/${id}`; }, thread.id);
    await page.locator('.agent-notice', { hasText: '凭证已整理好，等你确认。' }).waitFor();
    for (const title of ['周五前交报销', '确认合同修改', '预约护照续签', '查收快递']) assert.ok(await page.locator('.agent-notice', { hasText: `待你确认：${title} · 去计划页` }).count());
    await page.locator('.agent-notice a', { hasText: '去计划页' }).first().click();
    await page.locator('.todo-proposals').waitFor();
    const proposal = text => page.locator('.todo-proposal', { hasText: text });
    await proposal('确认合同修改').getByRole('button', { name: '忽略' }).click();
    await proposal('查收快递').getByRole('button', { name: '忽略' }).click();
    for (const mobile of [false, true]) for (const theme of ['light', 'dark']) {
      const ctx = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 800 }, colorScheme: theme, isMobile: mobile });
      const screen = await ctx.newPage(); await openUi(screen, daemon); await plans(screen);
      await screen.locator('.todo-proposals').waitFor();
      await screen.screenshot({ animations: 'disabled', path: join(shots, `proposals-${mobile ? 'mobile' : 'desktop'}-${theme}.png`) });
      await ctx.close();
    }
    await proposal('周五前交报销').getByRole('button', { name: '标为完成' }).click();
    await proposal('预约护照续签').getByRole('button', { name: '添加', exact: true }).click();
    await page.locator('.todo-proposals').waitFor({ state: 'detached' });
    todos = await json(daemon, '/api/todos'); assert.ok(todos.find(t => t.text === '周五前交报销').done); assert.ok(!todos.find(t => t.text === '确认合同修改').done); assert.ok(!todos.find(t => t.text === '预约护照续签').proposed); assert.ok(!todos.some(t => t.text === '查收快递'));
    const noted = todos.find(t => t.text === '核对报销凭证');
    assert.ok(!requests.some(path => path === `/api/todos/${noted.id}/note`), 'collapsed notes do not load');
    assert.ok(!requests.includes('/api/wishes'), 'collapsed wishes do not load');
    const row = page.locator(`.todo[data-id="${noted.id}"]`);
    await row.getByRole('button', { name: '接续说明', exact: true }).click();
    await row.getByText('核对金额与日期', { exact: true }).waitFor();
    assert.equal(await row.locator('.todo-note-section strong').first().innerText(), '下一步');
    await row.getByRole('button', { name: '设跟进', exact: true }).click();
    await page.getByRole('menuitem', { name: '明天上午 9 点', exact: true }).click();
    await wait(async () => Boolean((await json(daemon, '/api/todos')).find(t => t.id === noted.id).followUpAt));
    await row.getByRole('button', { name: '接续说明', exact: true }).click();
    assert.equal(await row.locator('.todo-details').count(), 0);
    await page.getByRole('button', { name: '顺带 1 条', exact: true }).click(); await page.getByText('顺路看看周末的展览', { exact: true }).waitFor();
    await page.getByRole('button', { name: '配置', exact: true }).click(); await page.locator('.settings-nav').getByRole('button', { name: '推送', exact: true }).click();
    dialog = page.getByRole('region', { name: '推送', exact: true }); await dialog.getByText('Lark CLI 已就绪 · 机器人', { exact: true }).waitFor();
    await dialog.getByRole('switch', { name: '推送到飞书', exact: true }).click();
    await dialog.getByLabel('LoopX 地址').fill('https://example.test');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await dialog.getByRole('status').filter({ hasText: '已保存' }).waitFor();
    assert.ok((await json(daemon, '/api/push/settings')).enabled);
    await closeSettings(page);
    await page.getByRole('button', { name: '配置', exact: true }).click(); await page.locator('.settings-nav').getByRole('button', { name: '推送', exact: true }).click();
    assert.ok(!requests.includes('/api/push/status'), 'records are requested only when expanded');
    await dialog.getByRole('button', { name: '发一条测试', exact: true }).click();
    await wait(() => readFileSync(log, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line)).some(entry => entry.args[0] === 'im'));
    await dialog.getByRole('button', { name: /^最近：/ }).click(); await dialog.locator('.push-records').getByText('已发', { exact: true }).waitFor();
    await closeSettings(page);
    assert.deepEqual(errors, []);
    await json(daemon, `/api/todos/${delegated.id}`, 'DELETE');
    await json(daemon, `/api/todos/${todos.find(t => t.text === '联系房东确认日期').id}`, 'DELETE');
    await json(daemon, `/api/todos/${todos.find(t => t.text === '确认合同修改').id}`, 'PATCH', { state: 'waiting', waitingOn: '对方回复', dueAt: new Date(Date.now() - 86400000).toISOString() });
    await context.close();

    // Visual checks use real Chromium in each target viewport and color scheme.
    for (const mobile of [false, true]) for (const theme of ['light', 'dark']) {
      const ctx = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 800 }, colorScheme: theme, isMobile: mobile });
      const screen = await ctx.newPage(); await openUi(screen, daemon); await plans(screen);
      const suffix = `${mobile ? 'mobile' : 'desktop'}-${theme}`;
      await screen.locator('.personal-summary').waitFor();
      assert.ok((await screen.locator('.personal-summary').innerText()).includes(`${defaults.directoryDisplay}（默认）`));
      await screen.getByRole('button', { name: '顺带 1 条', exact: true }).waitFor();
      await screen.screenshot({ animations: 'disabled', path: join(shots, `plans-${suffix}.png`) });
      await screen.locator(`.todo[data-id="${noted.id}"] .todo-details-toggle`).click(); await screen.getByText('核对金额与日期', { exact: true }).waitFor();
      if (mobile) await screen.locator('.todo-details').scrollIntoViewIfNeeded();
      const row = screen.locator(`.todo[data-id="${noted.id}"]`);
      const titleBox = await row.locator('.todo-text').boundingBox(), actionBox = await row.locator('.todo-delegate').boundingBox();
      assert.ok(actionBox && titleBox && actionBox.y < titleBox.y + titleBox.height && titleBox.y < actionBox.y + actionBox.height, 'delegation stays on the title row');
      assert.match(await row.locator('.todo-note-source').innerText(), / · 报销与安排 · 修改跟进$/);
      assert.ok(!(await row.locator('.todo-note-source').innerText()).includes('跟进：'));
      await screen.screenshot({ animations: 'disabled', path: join(shots, `details-${suffix}.png`) });
      await screen.locator(`.todo[data-id="${noted.id}"] .todo-details-toggle`).click();
      await screen.getByRole('button', { name: '顺带 1 条', exact: true }).click();
      await screen.getByText('顺路看看周末的展览', { exact: true }).waitFor();
      await screen.screenshot({ animations: 'disabled', path: join(shots, `wishes-${suffix}.png`) });
      await screen.locator('.personal-summary').click(); await screen.getByRole('region', { name: '私人设置' }).getByRole('button', { name: 'Plain', exact: true }).waitFor();
      await screen.screenshot({ animations: 'disabled', path: join(shots, `settings-${suffix}.png`) });
      await closeSettings(screen);
      if (mobile) await screen.locator('.topbar .icon-btn').first().click();
      await screen.getByRole('button', { name: '配置', exact: true }).click(); await screen.locator('.settings-nav').getByRole('button', { name: '推送', exact: true }).click();
      await screen.getByText('Lark CLI 已就绪 · 机器人', { exact: true }).waitFor();
      assert.equal(await screen.locator('.push-settings .settings-hint').innerText(), mobile ? '需要你时，用飞书机器人私聊你。' : '需要你时，用飞书机器人私聊你。不发对话内容；agent 主动通知会附上它写给你的那句话。');
      await screen.screenshot({ animations: 'disabled', path: join(shots, `push-${suffix}.png`) });
      const saveBounds = await screen.getByRole('region', { name: '推送', exact: true }).getByRole('button', { name: '保存', exact: true }).boundingBox();
      assert.ok(saveBounds.y + saveBounds.height <= (mobile ? 844 : 800), JSON.stringify(saveBounds));
      await closeSettings(screen);
      await screen.evaluate(id => { location.hash = `#/thread/${id}`; }, thread.id);
      await screen.locator('.agent-notice', { hasText: '凭证已整理好，等你确认。' }).waitFor();
      await screen.screenshot({ animations: 'disabled', path: join(shots, `notice-${suffix}.png`) });
      assert.ok(await screen.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await ctx.close();
    }
  } finally { await browser.close(); await daemon.stop(); rmSync(files, { recursive: true, force: true }); }
});

});
