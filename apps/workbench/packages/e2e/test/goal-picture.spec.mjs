import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { api, launchBrowser, openUi, repoRoot, startDaemon } from '../harness.mjs';

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const picture = { name: 'reference.png', mimeType: 'image/png', buffer: Buffer.from(PNG, 'base64') };
const sample = join(repoRoot, 'daemon/test/fixtures/sample-video.mp4');

test('a Goal started with a picture and a file is created at once: the picture rides on its launch, the file follows as a message of its own, and nothing says it cannot be done', async () => {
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
        const previews = [], applies = [];
        let created;
        await page.route('**/api/loopx/capabilities', route => route.fulfill({ json: { agents: [{ agent: 'codex', available: true, permissions: [{ id: 'read_only', available: true, isDefault: true }] }] } }));
        await page.route('**/api/loopx/workspaces', route => route.fulfill({ json: { workspaces: [{ ref: 'fixture-workspace', title: 'Review workspace', path: daemon.workdir }] } }));
        await page.route('**/api/loopx/launch/preview', route => {
          previews.push(route.request().postDataJSON());
          return route.fulfill({ json: { proposalId: 'proposal-fixture', goalId: 'goal-fixture', title: 'Review release', workspace: daemon.workdir, agent: 'codex', goalAgent: 'codex', permission: 'read_only' } });
        });
        await page.route('**/api/loopx/launch/apply', async route => {
          applies.push(route.request().postDataJSON());
          created = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'codex', cwd: daemon.workdir, title: 'Review release' }) })).json();
          return route.fulfill({ json: { threadId: created.id, goalId: 'goal-fixture' } });
        });
        await openUi(page, daemon);
        if (mobile) await page.locator('.menu-btn').click();
        await page.locator('.sidebar').getByRole('button', { name: '新建', exact: true }).click();
        await page.getByRole('menuitem', { name: '新 loop', exact: true }).click();
        await page.locator('.wb-composer-foot').waitFor();
        const answer = () => page.locator('.row.assistant').last();
        const picker = page.locator('.composer input[type=file]');
        await picker.setInputFiles(picture);
        await page.locator('.composer .attachments .attachment img').waitFor();
        await picker.setInputFiles(sample);
        await page.getByRole('button', { name: '预览视频：sample-video.mp4', exact: true }).waitFor();
        const draft = `把参考图换成新的 ${mobile} ${colorScheme}`;
        await page.locator('.composer textarea').fill(draft);
        // The file that follows the Goal arrives as a turn of the new conversation.
        const followed = page.waitForResponse(response => response.url().endsWith('/turns') && response.request().method() === 'POST' && response.request().postData()?.includes('附上这个 loop'), { timeout: 30_000 });
        if (mobile) await page.locator('.composer .send-btn').click(); else await page.locator('.composer textarea').press('Enter');
        await page.locator('.topbar-title').filter({ hasText: 'Review release' }).waitFor({ timeout: 15_000 });
        assert.equal(await page.locator('.goal-confirm').count(), 0, 'no dialog asks again');
        assert.equal(await page.locator('.banner[role=alert]').count(), 0, 'nothing says a Goal cannot start with a picture');
        assert.equal(await page.getByText('暂不支持', { exact: false }).count(), 0);
        assert.equal(applies.length, 1, 'one Goal');
        assert.deepEqual(applies[0].images, [{ data: PNG, mimeType: 'image/png' }], 'the picture rides on the launch, as a picture sent in a turn does');
        assert.deepEqual(previews, [{ agent: 'codex', cwd: daemon.workdir, permission: 'read_only', objective: draft }], 'the words as typed are what is reviewed');
        assert.equal(await page.locator('.composer .attachment, .composer .video-attachment').count(), 0, 'nothing of the draft is left behind');
        // The file could not ride on the launch: it is uploaded to the new conversation and sent after it, said in so many words.
        const followUp = (await followed).request().postDataJSON();
        await page.getByRole('button', { name: '播放视频：sample-video.mp4', exact: true }).waitFor({ timeout: 15_000 });
        assert.equal(followUp.videos.length, 1);
        assert.equal(followUp.queue, true);
        assert.match(followUp.text, /附上这个 loop 相关的文件/);
        // The path the agent is given for the stored file is a link in its answer, not cut short by the
        // conversation id in it.
        const named = answer().locator('a.file-link');
        await named.first().waitFor({ timeout: 5_000 });
        assert.match(await named.first().innerText(), /\.mp4$/);
        const threads = await (await api(daemon, '/api/threads')).json();
        assert.equal(threads.length, goals + 1, 'one Goal, one conversation: the file is a message in it, not another Goal');
        goals = threads.length;
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
          mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
          await page.locator('.row.assistant').first().waitFor({ timeout: 15_000 });
          await page.screenshot({ path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `goal-picture-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        }
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await daemon.stop(); }
});
