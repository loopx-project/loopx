import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { crc32, deflateSync } from 'node:zlib';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

/** A solid PNG of one colour. Large enough for the corner pill, which stays off tiny pictures. */
function png(width, height, [r, g, b]) {
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc32(body));
    return Buffer.concat([len, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4);
  header[8] = 8; header[9] = 2;
  const rows = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) rows.set([r, g, b], y * (width * 3 + 1) + 1 + x * 3);
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', header), chunk('IDAT', deflateSync(rows)), chunk('IEND', Buffer.alloc(0))]);
}

async function waitIdle(daemon, threadId) {
  const deadline = Date.now() + 20_000;
  while ((await (await api(daemon, `/api/threads/${threadId}`)).json()).status === 'running') {
    assert.ok(Date.now() < deadline, 'turn finished in time');
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

/** The conversation in the list, which sits under the chats tab; a phone lists them behind the menu button. */
async function openThread(page, mobile) {
  if (mobile) await page.locator('.menu-btn').click();
  await page.getByTestId('sidebar-seg-chat').click();
  await page.locator('.thread-item', { hasText: '请核对这两张图' }).click();
}

/** Every quoted picture shows as a real thumbnail, wherever the notes are drawn. */
const thumbsLoaded = (page, scope, count) => page.waitForFunction(({ root, n }) => {
  const images = [...document.querySelectorAll(`${root} .note-thumb img`)];
  return images.length === n && images.every((img) => img.complete && img.naturalWidth > 0);
}, { root: scope, n: count });

test('a picture is quoted from its corner and from the full-size view, keeps its notes across a reload, and reaches the model with the next message (desktop & phone, light & dark)', async () => {
  const shots = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;
  let daemon, browser;
  const files = [];
  try {
    daemon = await startDaemon();
    browser = await launchBrowser();
    if (shots) mkdirSync(shots, { recursive: true });
    // Two pictures the agent's answer names, in the thread's folder.
    const darkName = 'metrics-dark.png';
    const lightName = 'arch-light.png';
    const dark = join(daemon.workdir, darkName);
    const light = join(daemon.workdir, lightName);
    files.push(dark, light);
    writeFileSync(dark, png(320, 200, [24, 25, 27]));
    writeFileSync(light, png(320, 200, [245, 246, 248]));
    // Two attached to the message itself, large enough that the pill in a corner leaves their middle free to open.
    const darkShot = png(200, 150, [24, 25, 27]).toString('base64');
    const lightShot = png(200, 150, [245, 246, 248]).toString('base64');

    const post = (path, body) => api(daemon, path, { method: 'POST', body: JSON.stringify(body) });
    const thread = await (await post('/api/threads', { agent: 'pi', cwd: daemon.workdir })).json();
    // The fake agent answers with what it was sent, so the answer names both files in a list.
    await post(`/api/threads/${thread.id}/turns`, {
      text: `请核对这两张图：\n\n- 深色看板：${darkName}\n- 白底图：${lightName}`,
      images: [{ data: darkShot, mimeType: 'image/png' }, { data: lightShot, mimeType: 'image/png' }],
    });
    await waitIdle(daemon, thread.id);

    for (const mobile of [false, true]) {
      for (const colorScheme of ['light', 'dark']) {
        const context = await browser.newContext({
          viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 960 },
          isMobile: mobile,
          hasTouch: mobile,
          colorScheme,
        });
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', (error) => errors.push(error.message));
        const shot = async (name, locator) => {
          if (!shots) return;
          if (locator) await locator.scrollIntoViewIfNeeded();
          await page.screenshot({ animations: 'disabled', path: join(shots, `image-quote-${mobile ? 'phone' : 'desktop'}-${colorScheme}-${name}.png`) });
        };
        try {
          await openUi(page, daemon);
          await openThread(page, mobile);

          const answer = page.locator('.row.assistant').first();
          await answer.locator('.file-image img').nth(1).waitFor();
          await shot('before', answer);
          const firstPicture = answer.locator('.file-images .img-frame').first();

          // 1. A picture in an answer is quoted from the pill in its corner.
          if (!mobile) {
            await firstPicture.hover();
            await firstPicture.locator('.img-quote-btn').waitFor({ state: 'visible' });
          } else {
            // Without a hover the pill stays up, with a touch-sized button and no download.
            const box = await firstPicture.locator('.img-quote-btn').boundingBox();
            assert.ok(box && box.width >= 32 && box.height >= 32, `touch target too small: ${JSON.stringify(box)}`);
            assert.equal(await firstPicture.locator('.img-dl-btn').isVisible(), false, 'no download in the corner on a phone');
          }
          await shot('pill');
          await firstPicture.locator('.img-quote-btn').click();

          const notes = page.locator('.composer .notes .note-strip');
          await notes.first().waitFor();
          assert.equal(await notes.count(), 1);
          assert.equal(await firstPicture.locator('.img-quoted-badge').textContent(), '1');
          await thumbsLoaded(page, '.composer .notes', 1);
          // The note takes a comment of its own.
          await notes.first().locator('.note-edit-btn').click();
          const edit = notes.first().locator('.note-edit-input');
          await edit.fill('等待时长口径待核对');
          await edit.press('Enter');
          assert.equal(await notes.first().locator('.note-comment').textContent(), '等待时长口径待核对');

          // 2. The full-size view says so for a quoted picture, and quotes one that is not yet.
          await firstPicture.locator('.img-open').click();
          await page.locator('.lightbox').waitFor();
          assert.match(await page.locator('.lightbox-bar .lightbox-quote').getAttribute('class'), /quoted/);
          await page.locator('.lightbox-close').click();
          const sentPicture = page.locator('.row.user').first().locator('.sent-images .img-frame').nth(1);
          await sentPicture.locator('.sent-image').click();
          await page.locator('.lightbox').waitFor();
          await page.waitForFunction(() => document.querySelector('.lightbox img')?.naturalWidth > 0);
          const quoteButton = page.locator('.lightbox-bar .lightbox-quote');
          assert.doesNotMatch(await quoteButton.getAttribute('class'), /quoted/);
          await shot('lightbox');
          await quoteButton.click();
          await page.locator('.lightbox').waitFor({ state: 'detached' });
          await notes.nth(1).waitFor();
          assert.equal(await notes.count(), 2, 'the full-size view quoted the second picture');
          await thumbsLoaded(page, '.composer .notes', 2);
          assert.equal(await sentPicture.locator('.img-quoted-badge').textContent(), '2');

          // 3. A reload loses nothing: the draft comes back with its notes and thumbnails.
          await page.waitForTimeout(600); // the draft is written down once typing pauses
          await page.reload();
          await openThread(page, mobile);
          await notes.nth(1).waitFor();
          assert.equal(await notes.first().locator('.note-comment').textContent(), '等待时长口径待核对');
          await thumbsLoaded(page, '.composer .notes', 2);
          assert.equal(await answer.locator('.file-images .img-frame.is-quoted').count(), 1, 'the quoted answer picture is still marked');
          const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
          assert.ok(overflow <= 1, `horizontal overflow ${overflow}px on ${mobile ? 'phone' : 'desktop'}/${colorScheme}`);
          await shot('notes');
          assert.deepEqual(errors, []);

          // 4. Sent once, on the desktop in light: the notes go with the message, and both pictures reach the model.
          if (!mobile && colorScheme === 'light') {
            await page.locator('.composer textarea').fill('帮我核对这两张引用图');
            await page.locator('.composer .send-btn').click();

            const sent = page.locator('.row.user').last();
            await sent.locator('.notes-chip').waitFor();
            assert.equal(await sent.locator('.sent-images').count(), 0, 'a quoted picture is not attached a second time');
            await sent.locator('.notes-chip').click();
            const strips = sent.locator('.sent-notes .note-strip');
            await strips.first().waitFor();
            assert.equal(await strips.count(), 2);
            await thumbsLoaded(page, '.row.user .sent-notes', 2);
            await shot('sent');
            // A thumbnail in a sent message opens at full size too.
            await strips.first().locator('.note-thumb').click();
            await page.locator('.lightbox').waitFor();
            await page.locator('.lightbox-close').click();

            // The fake agent reports the pictures it was given; a quoted attachment reaches the
            // model as another image without being saved as a new attachment of this turn.
            await page.waitForFunction(() => [...document.querySelectorAll('.row.assistant')].some((row) =>
              row.textContent.includes('帮我核对这两张引用图') && row.textContent.includes('images:2:image/png,image/png;')));
            const reply = await page.locator('.row.assistant', { hasText: '帮我核对这两张引用图' }).last().innerText();
            assert.match(reply, /images:2:image\/png,image\/png;/);

            // The stored message keeps the readable note refs (the daemon expands them only in
            // the prompt it sends to the agent), so a reload still draws the right thumbnails.
            const events = await (await api(daemon, `/api/threads/${thread.id}/events?after=0`)).json();
            const started = [...events].reverse().find((event) =>
              event.type === 'turn.started' && String(event.data?.displayText ?? '').includes('帮我核对这两张引用图'));
            assert.ok(started, 'the quoted turn is in the stored log');
            assert.match(started.data.displayText, /图片：metrics-dark\.png/);
            assert.match(started.data.displayText, /图片：attachment:[0-9a-f-]{36}/);
          }
        } finally {
          await context.close();
        }
      }
    }
  } finally {
    await browser?.close();
    await daemon?.stop();
    for (const file of files) rmSync(file, { force: true });
  }
});
