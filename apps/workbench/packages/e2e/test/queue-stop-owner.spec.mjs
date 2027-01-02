import { test } from 'node:test';
import assert from 'node:assert/strict';
import { api, startDaemon, openUi, launchBrowser } from '../harness.mjs';

const queuedText = 'unsent alpha queue';
const mention = { id: 'claude', kind: 'agent', label: 'Claude Code', task: 'queued task' };
const newerMention = { id: 'pi', kind: 'agent', label: 'Pi', task: 'draft task' };
const note = { quote: 'keep this quote', comment: 'keep this note' };
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');

for (const scenario of ['switch', 'detached', 'remount', 'in-flight-send', 'replaced-login']) {
  test('Stop returns the queue only once to the original draft: ' + scenario, { timeout: 60000 }, async () => {
    const daemon = await startDaemon();
    let browser;
    const get = async path => (await api(daemon, path)).json();
    const post = async (path, body) => {
      const response = await api(daemon, path, { method: 'POST', body: JSON.stringify(body) });
      assert.ok(response.ok, String(response.status) + ': ' + (response.ok ? '' : await response.text()));
      return response.json();
    };
    const pending = Promise.withResolvers();
    const release = Promise.withResolvers();
    const sendPending = Promise.withResolvers();
    const sendRelease = Promise.withResolvers();
    try {
      const a = await post('/api/threads', { agent: 'pi', cwd: daemon.workdir, title: 'Alpha owner' });
      const b = await post('/api/threads', { agent: 'pi', cwd: daemon.workdir, title: 'Beta destination' });
      const path = '/api/threads/' + a.id;
      const switchThread = scenario === 'switch';
      const aNote = switchThread ? [note] : [];
      const aMentions = switchThread ? [newerMention] : [];
      await post(path + '/turns', { text: 'slow' });
      await post(path + '/turns', { text: queuedText, queue: true, ...(switchThread ? { mentions: [mention] } : {}) });
      assert.deepEqual((await get(path)).queued.map(q => q.text), [queuedText]);

      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
      page.setDefaultTimeout(7000);
      await page.addInitScript(({ id, notes, mentions }) => {
        localStorage.setItem('calli.sidebar.kindFilter', 'ordinary');
        localStorage.setItem('calli_onboard_dismissed', '1');
        localStorage.setItem('calli.drafts', JSON.stringify({ [id]: { text: '', notes, mentions, at: Date.now() } }));
      }, { id: a.id, notes: aNote, mentions: aMentions });
      await openUi(page, daemon);
      await page.getByTestId('sidebar-seg-chat').click();
      const box = page.locator('.composer textarea').first();
      const open = async title => {
        await page.locator('.thread-item', { hasText: title }).click();
        await page.locator('.topbar-title-pill', { hasText: title }).waitFor();
      };
      const newText = 'new alpha draft';
      const draft = id => page.evaluate(id => JSON.parse(localStorage.getItem('calli.drafts') || '{}')[id], id);
      await open('Beta destination');
      await box.fill('beta draft');
      await open('Alpha owner');
      if (scenario !== 'in-flight-send') await box.fill(newText);
      if (switchThread) {
        await page.locator('.composer input[type=file]').setInputFiles({ name: 'keep.png', mimeType: 'image/png', buffer: png });
        await page.locator('.composer .attachment img').waitFor();
      }
      await page.route('**' + path + '/cancel', async route => {
        const response = await route.fetch();
        assert.ok(response.ok());
        pending.resolve(await response.json());
        await release.promise;
        await route.fulfill({ response });
      });
      await page.locator('.composer .send-btn.stop').click();
      const receipt = await pending.promise;
      assert.deepEqual(receipt.dropped, [queuedText]);
      assert.deepEqual(receipt.mentions ?? [], switchThread ? [mention] : []);
      assert.deepEqual((await get(path)).queued, [], 'the real daemon already retired the queue');

      const goAway = async () => {
        const previous = await box.elementHandle();
        await page.getByTestId('sidebar-seg-steward').click();
        await page.waitForFunction(el => !el.isConnected, previous);
      };
      const back = async () => {
        await page.getByTestId('sidebar-seg-chat').click();
        assert.equal(await box.inputValue(), '', 'the newly mounted chat must not inherit the old receipt');
        await open('Alpha owner');
      };
      if (switchThread) await open('Beta destination');
      else if (scenario === 'detached') await goAway();
      else if (scenario === 'in-flight-send') {
        await page.route('**' + path + '/turns', async route => {
          assert.equal(route.request().postDataJSON().text, 'sent while stopping');
          const response = await route.fetch();
          assert.ok(response.ok());
          sendPending.resolve();
          await sendRelease.promise;
          await route.fulfill({ response });
        });
        await page.locator('.composer .send-btn.stop').waitFor({ state: 'detached' });
        await box.fill('sent while stopping');
        await page.locator('.composer .send-btn:not(.stop)').click();
        await sendPending.promise;
        await box.fill(newText);
      }
      if (scenario === 'replaced-login') {
        // Return to exactly the same token, but through a different login generation.
        await page.evaluate(() => { location.hash = 'token=invalid-test-login'; });
        await page.locator('.demo-bar').waitFor();
        await page.evaluate(token => { location.hash = 'token=' + token; }, daemon.token);
        await page.locator('.demo-bar').waitFor({ state: 'detached' });
        await page.getByTestId('sidebar-seg-chat').click();
        await open('Alpha owner');
        const response = page.waitForResponse(r => r.url().endsWith(path + '/cancel'));
        release.resolve();
        assert.ok((await response).ok());
        await page.evaluate(() => new Promise(resolve => setTimeout(resolve, 0)));
        assert.equal(await box.inputValue(), newText, 'an earlier login must not restore into the replacement');
        assert.equal((await draft(a.id)).text, newText);
        return;
      }
      release.resolve();
      const expected = queuedText + '\n\n' + newText;
      await page.waitForFunction(({ id, value }) => {
        const stored = JSON.parse(localStorage.getItem('calli.drafts') || '{}')[id];
        return (stored?.followUp ?? stored)?.text === value;
      }, { id: a.id, value: expected }).catch(error => {
        if (error.name !== 'TimeoutError') throw error;
      });
      const recovered = await draft(a.id);
      assert.equal((recovered?.followUp ?? recovered)?.text, expected, "the daemon's returned queue belongs to A's durable draft");

      if (switchThread) {
        assert.equal(await box.inputValue(), 'beta draft');
        const sent = page.waitForResponse(r => r.url().endsWith('/api/threads/' + b.id + '/turns') && r.request().method() === 'POST');
        await page.locator('.composer .send-btn:not(.stop)').click();
        assert.equal((await sent).request().postDataJSON().text, 'beta draft');
        await page.waitForFunction(async ({ url, token }) => {
          const events = await (await fetch(url, { headers: { Authorization: 'Bearer ' + token } })).json();
          return events.some(e => e.type === 'message.delta' && e.data.text === 'there beta draft');
        }, { url: '/api/threads/' + b.id + '/events', token: daemon.token });
        assert.deepEqual((await get('/api/threads/' + b.id + '/events')).filter(e => e.type === 'turn.started').map(e => e.data.displayText ?? e.data.text), ['beta draft']);
        await open('Alpha owner');
        assert.deepEqual((await draft(a.id)).mentions, [mention, newerMention]);
        assert.deepEqual((await draft(a.id)).notes, [note]);
        await page.locator('.composer .attachment img').waitFor();
      } else if (scenario === 'detached') await back();
      else if (scenario === 'in-flight-send') {
        assert.equal((await draft(a.id)).sending.text, 'sent while stopping');
        sendRelease.resolve();
        await page.waitForFunction(id => !JSON.parse(localStorage.getItem('calli.drafts') || '{}')[id]?.sending, a.id);
        await page.waitForFunction(async ({ url, token }) => {
          const events = await (await fetch(url, { headers: { Authorization: 'Bearer ' + token } })).json();
          return events.some(e => e.type === 'message.delta' && e.data.text === 'there sent while stopping');
        }, { url: path + '/events', token: daemon.token });
        const starts = (await get(path + '/events')).filter(e => e.type === 'turn.started');
        assert.deepEqual(starts.map(e => e.data.displayText ?? e.data.text), ['slow', 'sent while stopping']);
        // The daemon can add context, but the returned queue must stay out of the actual send.
        assert.ok(!starts[1].data.text.includes(queuedText));
      }

      assert.equal(await box.inputValue(), queuedText + '\n\n' + newText);
      // Clearing after consuming the receipt must be final, even after a whole composer lifetime.
      await box.fill('');
      await goAway();
      await back();
      assert.equal(await box.inputValue(), '');
    } finally {
      release.resolve();
      sendRelease.resolve();
      await browser?.close();
      await daemon.stop();
    }
  });
}
