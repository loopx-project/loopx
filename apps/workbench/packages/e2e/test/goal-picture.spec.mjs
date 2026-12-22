import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { api, launchBrowser, openUi, repoRoot, startDaemon } from '../harness.mjs';

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const picture = { name: 'reference.png', mimeType: 'image/png', buffer: Buffer.from(PNG, 'base64') };
const sample = join(repoRoot, 'daemon/test/fixtures/sample-video.mp4');

test('a Goal started with a picture and a video is created at once on Core managed_runtime: the picture rides natively and the video streams into staging before apply', async () => {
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
        const previews = [], applies = [], stagedUploads = [];
        let created;
        await page.route('**/api/loopx/capabilities', route => route.fulfill({ json: { agents: [{ agent: 'codex', goalAgentId: 'codex', available: true, managedLaunch: {}, permissions: [{ id: 'read_only', available: true, isDefault: true }] }] } }));
        await page.route('**/api/loopx/workspaces', route => route.fulfill({ json: { workspaces: [{ ref: 'fixture-workspace', title: 'Review workspace', path: daemon.workdir }] } }));
        await page.route('**/api/loopx/launch/uploads/**', route => {
          stagedUploads.push(route.request().url());
          return route.fulfill({ status: 201, json: { id: 'staged-video-fixture' } });
        });
        await page.route('**/api/loopx/launch/preview', route => {
          previews.push(route.request().postDataJSON());
          return route.fulfill({ json: { proposalId: 'proposal-fixture', goalId: 'goal-fixture', title: 'Review release', workspace: daemon.workdir, agent: 'codex', goalAgent: 'codex', permission: 'read_only', executionOwner: 'core_turn' } });
        });
        await page.route('**/api/loopx/launch/apply', async route => {
          applies.push(route.request().postDataJSON());
          created = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'codex', cwd: daemon.workdir, title: 'Review release' }) })).json();
          return route.fulfill({ json: { threadId: created.id, goalId: 'goal-fixture' } });
        });
        await openUi(page, daemon);
        if (mobile) await page.locator('.menu-btn').click();
        const sidebar = page.locator('.sidebar');
        if ((await sidebar.getByTestId('sidebar-seg-loop').getAttribute('aria-pressed')) !== 'true') {
          await sidebar.getByTestId('sidebar-seg-loop').click();
        }
        await sidebar.getByRole('button', { name: '新建loop', exact: true }).click();
        await page.locator('.composer-context').waitFor();
        const answer = () => page.locator('.row.assistant').last();
        const picker = page.locator('.composer input[type=file]');
        await picker.setInputFiles(picture);
        await page.locator('.composer .attachments .attachment img').waitFor();
        await picker.setInputFiles(sample);
        await page.getByRole('button', { name: '预览视频：sample-video.mp4', exact: true }).waitFor();
        const draft = `把参考图换成新的 ${mobile} ${colorScheme}`;
        await page.locator('.composer textarea').fill(draft);
        if (mobile) await page.locator('.composer .send-btn').click(); else await page.locator('.composer textarea').press('Enter');
        await page.locator('.topbar-title').filter({ hasText: 'Review release' }).waitFor({ timeout: 15_000 });
        assert.equal(await page.locator('.goal-confirm').count(), 0, 'no dialog asks again');
        assert.equal(await page.locator('.banner[role=alert]').count(), 0, 'nothing says a Goal cannot start with a picture');
        assert.equal(await page.getByText('暂不支持', { exact: false }).count(), 0);
        assert.equal(stagedUploads.length, 1, 'video streamed into staging before apply');
        assert.match(stagedUploads[0], /\/api\/loopx\/launch\/uploads\/[0-9a-f-]+\/videos$/i);
        assert.equal(applies.length, 1, 'one Goal');
        assert.deepEqual(applies[0].images, [{ data: PNG, mimeType: 'image/png' }], 'the picture rides natively on the launch');
        assert.deepEqual(applies[0].stagedUploads?.videos, ['staged-video-fixture'], 'the staged video rides directly into Turn 1');
        assert.deepEqual(previews, [{ agent: 'codex', cwd: daemon.workdir, permission: 'read_only', executionOwner: 'core_turn', objective: draft }], 'the words as typed are reviewed on Core managed_runtime');
        assert.equal(await page.locator('.composer .attachment, .composer .video-attachment').count(), 0, 'nothing of the draft is left behind');
        const threads = await (await api(daemon, '/api/threads')).json();
        assert.equal(threads.length, goals + 1, 'one Goal, one conversation');
        goals = threads.length;
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
          mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
          await page.screenshot({ path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `goal-picture-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        }
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await daemon.stop(); }
});
