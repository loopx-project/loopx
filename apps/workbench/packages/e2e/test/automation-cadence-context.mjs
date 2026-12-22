// Legitimate persisted bindings on one isolated daemon; no route projection of permissions.
import assert from 'node:assert/strict';
import { readFile, writeFile, mkdtemp, rm, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { startDaemon, openUi, launchBrowser, api } from '../harness.mjs';
const { origin, goalId } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const posts = async () => (await inspect()).calls.filter(call => call.method === 'POST' && call.path.includes('automation-cadence')).length;
let daemon, browser;
const data = await mkdtemp(join(tmpdir(), 'cadence-context-'));
const workspace = join(data, 'project'); await mkdir(workspace);
const env = {
  LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, LOOPX_WORKBENCH_DATA_DIR: data,
  LOOPX_WORKBENCH_WORKDIRS: workspace,
  LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }),
};
try {
  daemon = await startDaemon(env);
  const made = [];
  for (const title of ['Context one', 'Context two', 'Archived context', 'Other Goal context']) {
    const response = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: workspace, title }) });
    assert.equal(response.status, 201); made.push(await response.json());
  }
  assert.equal((await api(daemon, `/api/threads/${made[2].id}`, { method: 'PATCH', body: JSON.stringify({ archived: true }) })).status, 200);
  const rows = (await (await api(daemon, '/api/threads')).json()).filter(row => made.slice(0, 2).some(thread => thread.id === row.id));
  await daemon.stop(); daemon = null;
  browser = await launchBrowser();
  for (const permissions of [['read_only', 'workspace_auto'], ['workspace_auto', 'read_only'], ['read_only', 'read_only'], ['read_only']]) {
    const records = [...rows.slice(0, permissions.length).map((row, i) => [row, goalId, permissions[i]]), [made[2], goalId, 'workspace_auto'], [made[3], 'other-synthetic-goal', 'workspace_auto']];
    await writeFile(join(data, 'loopx-threads.json'), JSON.stringify(Object.fromEntries(records.map(([row, goal, permission]) => [row.id, {
      goalId: goal, goalAgentId: 'pi', managedAgentId: null, goalInstanceId: null, workspace, permission, basis: 'workbench', goalTitle: 'Synthetic cadence Goal',
    }]))));
    daemon = await startDaemon(env);
    const actual = (await (await api(daemon, '/api/threads')).json()).filter(row => rows.slice(0, permissions.length).some(thread => thread.id === row.id));
    assert.deepEqual(actual.map(thread => thread.loopx.permission), permissions);
    for (const width of [1280, 390]) {
      const context = await browser.newContext({ viewport: { width, height: 844 }, colorScheme: width === 390 ? 'dark' : 'light' });
      try {
        const page = await context.newPage(); await openUi(page, daemon);
        const panel = page.locator('.goal-cadence');
        const field = panel.locator('input[type=text]');
        const summary = panel.locator(':scope > summary');
        const open = panel.getByRole('button').filter({ hasText: '中编辑间隔' });
        const ready = async () => { await panel.getByRole('button', { name: '重新读取', exact: true }).waitFor(); await page.waitForFunction(() => !document.querySelector('.goal-cadence button.ghost')?.disabled); };
        const goalLink = async () => {
          await page.goto(`${daemon.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
          await summary.click(); await ready();
        };
        await goalLink();
        assert.equal(await field.count(), 0, 'Goal link does not implicitly select a writable conversation');
        const writable = actual.filter(thread => thread.loopx.permission === 'workspace_auto');
        assert.equal(await open.count(), writable.length, 'archived and other-Goal bindings are not edit destinations');
        if (process.env.LOOPX_CADENCE_SHOTS && permissions.join('/') === 'read_only/workspace_auto') {
          await mkdir(process.env.LOOPX_CADENCE_SHOTS, { recursive: true });
          await panel.scrollIntoViewIfNeeded();
          await page.screenshot({ path: join(process.env.LOOPX_CADENCE_SHOTS, `context-${width}.png`), animations: 'disabled' });
        }
        const before = await posts();
        if (writable.length) {
          // Keep the same mounted editor: collapse/reopen cannot release the request lock early,
          // and a completed stale selection must release busy without replaying navigation.
          let releaseSelection, selectionReached;
          const selectionHeld = new Promise(resolve => { releaseSelection = resolve; });
          const selectionArrived = new Promise(resolve => { selectionReached = resolve; });
          const selectionPath = `/api/threads/${writable[0].id}`;
          await page.route(`**${selectionPath}`, async route => {
            const response = await route.fetch(); assert.equal(response.status(), 200);
            selectionReached(); await selectionHeld; await route.fulfill({ response });
          }, { times: 1 });
          const samePanel = await panel.elementHandle();
          await open.click(); await selectionArrived;
          await summary.click(); await page.waitForFunction(() => !document.querySelector('.goal-cadence').open);
          await summary.click(); await page.waitForFunction(() => document.querySelector('.goal-cadence').open);
          const reload = panel.getByRole('button', { name: '重新读取', exact: true });
          assert.equal(await reload.isDisabled(), true, 'pending selection still owns the request slot');
          const selectionFinished = page.waitForEvent('requestfinished', request => new URL(request.url()).pathname === selectionPath);
          releaseSelection(); await selectionFinished;
          // Rendering turns, not an arbitrary response delay: the network request has finished.
          await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          assert.ok(await samePanel.evaluate(node => node === document.querySelector('.goal-cadence')), 'same component DOM survives reopen');
          assert.equal(await panel.getAttribute('data-context-thread'), '', 'stale selection did not navigate');
          assert.equal(await posts(), before, 'collapse/reopen never previews or writes');
          await ready();
          await panel.getByText('先重新读取当前机器状态，再编辑。', { exact: true }).waitFor();
          assert.equal(await field.count(), 0, 'reopen requires an explicit fresh read');
          await reload.click(); await ready();
          assert.equal(await open.count(), writable.length);
          // A transient daemon read failure leaves this Goal link read-only, with no preview/write.
          await page.route(`**/api/threads/${writable[0].id}`, route => route.fulfill({ status: 503, json: { error: 'Synthetic binding unavailable' } }), { times: 1 });
          await open.click(); await panel.getByRole('alert').waitFor(); assert.equal(await field.count(), 0);
          assert.equal(await posts(), before);
          // Leaving the reader while a legitimate binding GET is pending cannot navigate it back.
          let release, reached, completed;
          const held = new Promise(resolve => { release = resolve; });
          const arrived = new Promise(resolve => { reached = resolve; });
          const delivered = new Promise(resolve => { completed = resolve; });
          await page.route(`**/api/threads/${writable[0].id}`, async route => {
            const response = await route.fetch(); reached(); await held; await route.fulfill({ response }); completed();
          }, { times: 1 });
          await open.click(); await arrived;
          await page.goto(`${daemon.base}/#/goals`); release(); await delivered;
          await page.locator('.goals-page').waitFor();
          assert.equal(await panel.count(), 0);
          await goalLink();
          await open.focus(); await page.keyboard.press('Enter');
          await page.locator(`.goal-cadence[data-context-thread="${writable[0].id}"]`).waitFor();
          await summary.click(); await field.waitFor(); await ready();
          assert.equal(await open.count(), 0);
          assert.equal(await posts(), before, 'explicit navigation and read never preview or write');
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
          // Editing in the explicitly selected writable conversation still uses the Core version guard.
          const current = (await inspect()).cadence.min_interval_minutes;
          await field.fill(String(current + 1));
          await page.route(`**/api/threads/${writable[0].id}`, route => route.fulfill({ status: 503, json: { error: 'Synthetic binding unavailable' } }), { times: 1 });
          await panel.getByRole('button', { name: '预览更改', exact: true }).click();
          await panel.getByRole('alert').waitFor();
          assert.equal(await posts(), before, 'failed context recheck makes no preview or write');
          assert.equal(await field.count(), 0);
          await panel.getByRole('button', { name: '重新读取', exact: true }).click(); await field.waitFor();
          await field.fill(String(current + 1));
          await panel.getByRole('button', { name: '预览更改', exact: true }).click();
          await panel.getByRole('button', { name: '确认保存间隔', exact: true }).waitFor();
          assert.equal((await inspect()).cadence.min_interval_minutes, current);
          await panel.getByRole('button', { name: '确认保存间隔', exact: true }).click();
          await panel.getByText('间隔已保存并从同一机器核对。', { exact: true }).waitFor();
          assert.equal((await inspect()).cadence.min_interval_minutes, current + 1);
        }
        // A selected read-only conversation stays read-only even when a writable one precedes it.
        const readOnly = actual.find(thread => thread.loopx.permission === 'read_only');
        const selectedDetails = async thread => {
          if (await page.getByTestId('goal-detail-scrim').isVisible()) await page.keyboard.press('Escape');
          await page.goto(`${daemon.base}/#/thread/${thread.id}`);
          await page.getByTestId('thread-open-goal-detail').click();
          await page.getByTestId('goal-reader-menu').click();
          await page.getByTestId('managed-goal-surface').click();
          await page.getByTestId('managed-goal-more').click();
          await page.getByTestId('managed-goal-more-governance').click();
          await summary.click(); await ready();
          assert.equal(await panel.getAttribute('data-context-thread'), thread.id);
        };
        const beforeSelection = await posts();
        await selectedDetails(readOnly);
        assert.equal(await field.count(), 0);
        assert.equal(await open.count(), writable.length);
        if (writable.length) { await selectedDetails(writable[0]); await field.waitFor(); }
        assert.equal(await posts(), beforeSelection, 'selected conversation detail never previews or writes');
        console.log(`PASS ${width} ${permissions.join('/')}: explicit context, read-only selection, archived/other Goal exclusion`);
      } finally { await context.close(); }
    }
    await daemon.stop(); daemon = null;
  }
} finally { await browser?.close(); await daemon?.stop(); await rm(data, { recursive: true, force: true }); }
