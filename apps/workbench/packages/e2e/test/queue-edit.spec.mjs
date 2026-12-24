import { test } from 'node:test';
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, repoRoot } from '../harness.mjs';

const sample = join(repoRoot, 'daemon/test/fixtures/sample-video.mp4');

// Leave the request paused until the test explicitly continues it or delivers the real response.
async function pauseNext(page, pattern) {
  const { promise, resolve, reject } = Promise.withResolvers();
  // Keep interception enabled while several responses are held at once.
  let paused = false;
  await page.route(pattern, route => {
    if (paused) return route.continue();
    paused = true;
    resolve(route);
  });
  return async () => {
    const timeout = setTimeout(() => reject(new Error(`No request for ${pattern}`)), 15_000);
    try { return await promise; } finally { clearTimeout(timeout); }
  };
}

test('taking a waiting message back is immediate: the row goes and the text is in the box before the thread list reloads', async () => {
  const daemon = await startDaemon();
  let browser;
  try {
    browser = await launchBrowser();
    const thread = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '撤回排队' }) })).json();
    await api(daemon, `/api/threads/${thread.id}/turns`, { method: 'POST', body: JSON.stringify({ text: 'slow' }) });
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    await openUi(page, daemon);
    await page.getByTestId('sidebar-seg-chat').click();
    await page.locator('.thread-item', { hasText: '撤回排队' }).click();
    await page.locator('.composer input[type=file]').setInputFiles(sample);
    await page.locator('.composer textarea').fill('主要是支持不用登录官方配置的 Claude Code');
    await page.getByRole('button', { name: '排队发送', exact: true }).click();
    await page.locator('.queue-item').waitFor();

    // A slow thread list and a slow video download, as on a big hub over a VPN.
    const list = Promise.withResolvers();
    await page.route(url => url.pathname === '/api/threads', async route => {
      await list.promise;
      await route.continue();
    });
    const video = await pauseNext(page, '**/attachments/**');
    await page.getByRole('button', { name: '撤回到输入框里编辑', exact: true }).click();
    await page.locator('.queue-item').waitFor({ state: 'detached', timeout: 1000 });
    await page.waitForFunction(() => document.querySelector('.composer textarea')?.value.includes('Claude Code'), null, { timeout: 1500 });
    assert.equal(await page.locator('.queue-item').count(), 0, 'the row does not come back while the list is still loading');
    await (await video()).continue();
    await page.getByRole('button', { name: '预览视频：sample-video.mp4', exact: true }).waitFor();
    // The new sidebar entry proves the UI has applied the refreshed list.
    const marker = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'List refreshed' }) });
    assert.ok(marker.ok);
    list.resolve();
    await page.locator('.thread-item', { hasText: 'List refreshed' }).waitFor();
    assert.equal(await page.locator('.queue-item').count(), 0);
  } finally { await browser?.close(); await daemon.stop(); }
});

for (const { destination, sending, addFile, dropReply } of [
  { destination: 'C' },
  { destination: 'A' },
  { destination: 'C', sending: 'succeeds' },
  { destination: 'C', sending: 'fails' },
  { destination: 'A', sending: 'succeeds' },
  { destination: 'A', sending: 'fails' },
  { destination: 'C', sending: 'pending' },
  { destination: 'C', sending: 'queued' },
  { destination: 'C', sending: 'queued', dropReply: true },
  { destination: 'A', sending: 'fails', addFile: true },
]) {
  const scenario = sending === 'pending' ? 'reload before another send settles'
    : dropReply ? 'lost POST reply after the daemon queued another send without reloading'
    : sending === 'queued' ? 'reload after the daemon queued another send but before its reply'
    : addFile ? 'add a file before another send fails'
    : `reply in B and video in ${destination}${sending ? ` before another send ${sending}` : ''}`;
  test(`queue edit belongs to A: ${scenario}`, async () => {
    const daemon = await startDaemon();
    let browser;
    try {
      browser = await launchBrowser();
      const post = async (path, body) => {
        const response = await api(daemon, path, { method: 'POST', body: JSON.stringify(body) });
        assert.ok(response.ok);
        return response.json();
      };
      const create = title => post('/api/threads', { agent: 'pi', cwd: daemon.workdir, title });
      const a = await create('Thread A');
      await create('Thread B');
      await create('Thread C');
      const path = `/api/threads/${a.id}`;
      const queue = async () => (await (await api(daemon, path)).json()).queued;
      await post(`${path}/turns`, { text: 'slow' });
      const keep = await post(`${path}/turns`, { text: 'still waiting', queue: true });

      const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
      await openUi(page, daemon);
      await page.getByTestId('sidebar-seg-chat').click();
      const box = page.locator('.composer textarea');
      const open = async name => {
        const title = `Thread ${name}`;
        await page.locator('.thread-item', { hasText: title }).click();
        await page.locator('.topbar-title', { hasText: title }).waitFor();
      };
      for (const name of ['B', 'C']) {
        await open(name);
        await box.fill(`draft ${name}`);
      }
      await open('A');
      const files = page.locator('.composer input[type=file]');
      await files.setInputFiles(sample);
      await files.setInputFiles({ name: 'pixel.png', mimeType: 'image/png', buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j6r0AAAAASUVORK5CYII=', 'base64') });
      await box.fill('take me back');
      await page.getByRole('button', { name: '排队发送', exact: true }).click();
      const row = page.locator('.queue-item', { hasText: 'take me back' });
      await row.waitFor();
      const target = (await queue()).find(item => item.text === 'take me back');
      assert.equal(target.images, 1);
      assert.equal(target.videos, 1);
      const remove = await pauseNext(page, `**${path}/queue/${target.id}`);
      const video = await pauseNext(page, `**${path}/attachments/*`);
      const remaining = [keep.id];
      let finishSend;
      if (sending) {
        // The recovery copy for a different send and the edited draft must survive independently.
        const pending = await pauseNext(page, `**${path}/turns`);
        await box.fill('another message');
        await page.getByRole('button', { name: '排队发送', exact: true }).click();
        const send = await pending();
        if (sending === 'fails') {
          finishSend = () => send.fulfill({ status: 409, json: { error: 'send rejected' } });
        } else if (sending === 'succeeds' || sending === 'queued') {
          const enqueue = async () => {
            const response = await send.fetch();
            assert.ok(response.ok());
            const accepted = await response.json();
            assert.equal(accepted.queued, true);
            remaining.push(accepted.id);
            return response;
          };
          if (sending === 'queued') {
            await enqueue(); // The daemon has accepted the send, but the browser has no reply.
            if (dropReply) finishSend = () => send.abort();
          } else finishSend = async () => send.fulfill({ response: await enqueue() });
        }
      }
      const remount = async () => {
        const original = await box.elementHandle();
        await page.getByTestId('sidebar-seg-steward').click();
        await page.locator('.steward-page').waitFor();
        assert.equal(await original.evaluate(input => input.isConnected), false);
        await page.getByTestId('sidebar-seg-chat').click();
      };
      const remountFirst = destination === 'A' && sending === 'succeeds';
      if (remountFirst) {
        await remount();
        await open('A');
      }
      await box.fill('draft A');

      const sends = [];
      page.on('request', request => {
        if (request.method() === 'POST' && request.url().endsWith('/turns')) sends.push(request.url());
      });
      await row.getByRole('button', { name: '撤回到输入框里编辑' }).click();
      const deletion = await remove();
      assert.equal(deletion.request().method(), 'DELETE');
      const response = await deletion.fetch();
      assert.ok(response.ok());
      assert.deepEqual((await queue()).map(item => item.id), remaining);
      await box.fill('draft A updated');
      if (destination === 'A' && !remountFirst) await remount();
      await open('B');
      assert.equal(await box.inputValue(), 'draft B');
      await deletion.fulfill({ response });

      const download = await video();
      const attachment = await download.fetch();
      assert.ok(attachment.ok());
      const restored = 'take me back\n\ndraft A updated';
      await open(destination);
      if (destination === 'A') {
        assert.equal(await box.inputValue(), restored);
        await box.fill(`${restored} again`);
      }
      // Network completion alone does not tell us when the browser has prepared the returned File.
      await page.evaluate(() => {
        const create = URL.createObjectURL;
        URL.createObjectURL = file => {
          const url = create(file);
          if (file.name === 'sample-video.mp4') {
            URL.createObjectURL = create;
            window.videoReady = true;
          }
          return url;
        };
      });
      await download.fulfill({ response: attachment });
      await page.waitForFunction(() => window.videoReady);
      if (sending === 'pending' || sending === 'queued') {
        // Capture the recovery record while the POST is held on either side of the daemon.
        const saved = await page.evaluate(id => {
          const drafts = JSON.parse(localStorage.getItem('calli.drafts') ?? '{}');
          return drafts[Object.keys(drafts).find(key => key === id || key.endsWith(':' + id))];
        }, a.id);
        if (dropReply) {
          await open('A');
          await finishSend();
          await page.getByRole('button', { name: '排队发送', exact: true, disabled: false }).waitFor();
          assert.equal(await page.locator('.composer .attachment-view').count(), 1);
          assert.deepEqual(await page.locator('.composer .video-name').allTextContents(), ['sample-video.mp4']);
        } else {
          await page.reload();
          await page.getByTestId('sidebar-seg-chat').click();
          await open('A');
        }
        if (sending === 'queued') {
          await page.locator('.queue-item', { hasText: 'another message', has: page.locator('.queue-remove') }).waitFor();
          assert.deepEqual(sends, []);
          const before = await box.inputValue();
          // The end-of-document shortcut differs on macOS. Type at an explicit caret.
          await box.focus();
          await box.evaluate(el => el.setSelectionRange(el.value.length, el.value.length));
          await box.pressSequentially(' revised');
          const next = page.waitForResponse(r => r.url().endsWith(`${path}/turns`) && r.request().method() === 'POST');
          await page.getByRole('button', { name: '排队发送', exact: true }).click();
          const response = await next;
          assert.ok(response.ok());
          const sent = await response.json();
          const revised = `${restored} revised`;
          assert.deepEqual([before, response.request().postDataJSON().text], [restored, revised]);
          assert.deepEqual((await queue()).map(item => [item.id, item.text]), [
            [keep.id, 'still waiting'], [remaining[1], 'another message'], [sent.id, revised],
          ]);
          assert.equal(sends.length, 1);
          // With no operation receipt, only the user can dismiss the separate recovery copy.
          await page.locator('.queue-summary', { hasText: 'another message' }).press('Enter');
          const dialog = page.getByRole('dialog', { name: '投递待确认' });
          assert.equal(await dialog.locator('.dialog-message').innerText(), 'another message');
          await dialog.getByRole('button', { name: '丢弃草稿' }).click();
          assert.equal(await box.inputValue(), '');
          assert.equal(sends.length, 1);
          return;
        }
        assert.deepEqual([saved?.text, saved?.sending?.text, saved?.followUp?.text, await box.inputValue()],
          ['another message', 'another message', restored, restored]);
        const pending = page.locator('.composer .queue-item', { hasText: 'another message' });
        await pending.getByRole('button', { name: '编辑', exact: true }).click();
        assert.equal(await box.inputValue(), `another message\n\n${restored}`);
        assert.deepEqual((await queue()).map(item => item.id), remaining);
        assert.deepEqual(sends, []);
        return;
      }
      if (addFile) {
        await files.setInputFiles({ name: 'follow-up.txt', mimeType: 'text/plain', buffer: Buffer.from('new draft') });
        await page.locator('.composer .file-card', { hasText: 'follow-up.txt' }).waitFor();
      }
      const queueButton = page.getByRole('button', { name: /^(正在发送|排队发送)$/ });
      const waiting = destination === 'A' && finishSend
        ? [await queueButton.isDisabled(), await queueButton.getAttribute('aria-label')] : undefined;
      const edited = destination === 'A' ? `${restored} again` : restored;
      const expected = sending === 'fails' ? `another message\n\n${edited}` : edited;
      if (finishSend) {
        await finishSend();
        if (destination === 'C') await page.locator('.composer .send-btn:enabled').waitFor();
        else if (sending === 'succeeds') await page.locator('.queue-item', { hasText: 'another message' }).waitFor();
        else await page.waitForFunction(value => document.querySelector('.composer textarea')?.value === value, expected);
      }
      if (addFile) assert.deepEqual(await page.locator('.composer .video-name').allTextContents(), ['sample-video.mp4', 'follow-up.txt']);
      if (waiting !== undefined) {
        assert.deepEqual(waiting, [true, '正在发送'], 'the reopened draft cannot replace the pending send');
        assert.equal(await queueButton.isEnabled(), true, 'settlement releases the reopened draft');
        assert.equal(await queueButton.getAttribute('aria-label'), '排队发送');
      }
      const read = async name => {
        await open(name);
        return {
          text: await box.inputValue(),
          images: await page.locator('.composer .attachment-view').count(),
          videos: await page.locator('.composer .video-name').allTextContents(),
        };
      };
      assert.deepEqual([await read('B'), await read('C'), await read('A')], [
        { text: 'draft B', images: 0, videos: [] },
        { text: 'draft C', images: 0, videos: [] },
        { text: expected, images: 1, videos: addFile ? ['sample-video.mp4', 'follow-up.txt'] : ['sample-video.mp4'] },
      ]);
      assert.deepEqual((await queue()).map(item => item.id), remaining);
      assert.deepEqual(sends, []);
    } finally { await browser?.close(); await daemon.stop(); }
  });
}
