import { test } from 'node:test';
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { api, launchBrowser, openUi, repoRoot, startDaemon } from '../harness.mjs';

test('a Goal from the composer is created at once: a directory the core refuses opens the dialog, where cancelling keeps the draft; a failed creation is said in place and the next send confirms the same proposal', async () => {
  const daemon = await startDaemon({ LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{
    id: 'codex', adapter: 'codex', command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-codex.mjs')],
  }] }) });
  let browser, goals = 0;
  try {
    browser = await launchBrowser();
    for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 }, isMobile: mobile, hasTouch: mobile, colorScheme });
      try {
        const page = await context.newPage();
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        // What the core says: it refuses the directory, then takes the Goal but the creation fails, then all goes well.
        let mode = 'refused';
        const previews = [], applies = [];
        await page.route('**/api/loopx/capabilities', route => route.fulfill({ json: { agents: [{ agent: 'codex', goalAgentId: 'codex', available: true, managedLaunch: {}, permissions: [{ id: 'read_only', available: true, isDefault: true }] }] } }));
        await page.route('**/api/loopx/workspaces', route => route.fulfill({ json: { workspaces: [{ ref: 'fixture-workspace', title: 'Review workspace', path: daemon.workdir }] } }));
        await page.route('**/api/loopx/launch/preview', route => {
          previews.push(route.request().postDataJSON());
          if (mode === 'refused') return route.fulfill({ status: 409, json: { error: '这个目录还没有授权', code: 'workspace_not_granted' } });
          return route.fulfill({ json: { proposalId: 'proposal-fixture', goalId: 'goal-fixture', title: 'Review release', workspace: daemon.workdir, agent: 'codex', goalAgent: 'codex', permission: 'read_only', executionOwner: 'core_turn' } });
        });
        await page.route('**/api/loopx/launch/apply', async route => {
          applies.push(route.request().postDataJSON());
          if (mode === 'failing') return route.fulfill({ status: 503, json: { error: 'Fixture create failure' } });
          const thread = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'codex', cwd: daemon.workdir, title: 'Review release' }) })).json();
          return route.fulfill({ json: { threadId: thread.id, goalId: 'goal-fixture' } });
        });
        await openUi(page, daemon);
        if (mobile) await page.locator('.menu-btn').click();
        const sidebar = page.locator('.sidebar');
        if ((await sidebar.getByTestId('sidebar-seg-loop').getAttribute('aria-pressed')) !== 'true') {
          await sidebar.getByTestId('sidebar-seg-loop').click();
        }
        await sidebar.getByRole('button', { name: '新建loop', exact: true }).click();
        const foot = page.locator('.composer-context');
        await foot.waitFor();
        assert.match(await foot.innerText(), new RegExp(daemon.workdir.split('/').pop()), 'the directory chosen is shown where the words are typed');
        const box = page.locator('.composer textarea');
        const draft = `Review release ${mobile} ${colorScheme}`;
        await box.fill(draft);
        const dialog = page.getByRole('dialog', { name: '创建 LoopX Goal', exact: true });
        const banner = page.locator('.banner[role=alert]');
        const send = page.locator('.composer .send-btn');
        const settled = () => page.waitForFunction(() => !document.querySelector('.composer .send-btn')?.disabled);

        // The one thing the composer cannot fix itself, a directory the core has not granted, is chosen in the dialog:
        // it opens with the words, and cancelling there keeps the draft and reports no send failure.
        await send.click();
        await dialog.waitFor();
        await dialog.locator('.goal-confirm-error').getByText('这个目录还没有授权', { exact: true }).waitFor();
        await dialog.getByRole('button', { name: '取消', exact: true }).click();
        await dialog.waitFor({ state: 'detached' });
        await settled();
        assert.equal(await banner.count(), 0, 'cancellation is not a delivery error');
        assert.equal(await box.inputValue(), draft);
        const saved = await page.evaluate(() => Object.values(JSON.parse(localStorage.getItem('calli.drafts') ?? '{}')));
        assert.ok(saved.some(value => value.text?.startsWith('Review release') && value.sending === undefined), 'the retained draft is not marked in flight');
        assert.deepEqual(applies, [], 'cancelling never creates a Goal');

        // Anything else is no question at all: the Goal is created at once. A creation that fails is said where the
        // person is, the words stay, and the next send confirms the same proposal instead of reviewing another.
        mode = 'failing';
        await send.click();
        await banner.getByText('Fixture create failure', { exact: true }).waitFor();
        await settled();
        assert.equal(await dialog.count(), 0, 'no dialog for what was already chosen');
        assert.equal(await box.inputValue(), draft, 'the words stay for the next try');
        mode = 'created';
        await send.click();
        await page.locator('.topbar-title').filter({ hasText: 'Review release' }).waitFor({ timeout: 15_000 });
        assert.equal(await dialog.count(), 0);
        assert.equal(await box.inputValue(), '', 'sent: the composer is clear for what comes next');
        assert.deepEqual(applies.map(body => body.proposalId), ['proposal-fixture', 'proposal-fixture'], 'the same proposal is confirmed');
        assert.equal(previews.length, 3, 'reviewed once from the composer, confirmed once more without a second review');
        assert.deepEqual(previews[2], { agent: 'codex', cwd: daemon.workdir, permission: 'read_only', executionOwner: 'core_turn', objective: draft }, 'the words as typed are reviewed on Core managed_runtime');
        assert.deepEqual(Object.keys(applies[0]).sort(), ['agent', 'executionOwner', 'permission', 'proposalId'], 'nothing else rides on a launch without pictures');
        const threads = await (await api(daemon, '/api/threads')).json();
        assert.equal(threads.length, goals + 1, 'one Goal, one conversation');
        assert.equal(threads[0].title, 'Review release');
        goals = threads.length;
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await daemon.stop(); }
});
