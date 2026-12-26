import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { crc32, deflateSync } from 'node:zlib';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

/** A plain PNG of one colour, so which picture opened is told by its size. */
const png = (width, height, [r, g, b]) => {
  const raw = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) raw.set([r, g, b], y * (width * 3 + 1) + 1 + x * 3);
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    const size = Buffer.alloc(4); size.writeUInt32BE(data.length);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, sum]);
  };
  const head = Buffer.alloc(13); head.writeUInt32BE(width); head.writeUInt32BE(height, 4); head[8] = 8; head[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
};

test("every file, path and address a message names can be clicked, in an answer and in a person's own words: pictures open, files open, addresses open; what is not there stays words", async () => {
  let daemon, browser;
  try {
    daemon = await startDaemon();
    browser = await launchBrowser();
    const assets = join(daemon.workdir, 'assets');
    mkdirSync(assets, { recursive: true });
    writeFileSync(join(assets, 'icons.png'), png(64, 48, [232, 98, 44]));
    writeFileSync(join(assets, 'loopx-icon.png'), png(96, 32, [44, 128, 232]));
    writeFileSync(join(assets, 'favicon.svg'), '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40"><circle cx="20" cy="20" r="18" fill="#2ca048"/></svg>');
    writeFileSync(join(assets, 'notes.md'), '# Notes\n\n图标说明在这里。\n');
    const icons = join(assets, 'icons.png'), favicon = join(assets, 'favicon.svg'), loochat = join(assets, 'loopx-icon.png'), notes = join(assets, 'notes.md');
    // The report as it was sent: three pictures behind `file:` labels, across line breaks.
    const report = `图标做好了：\nfile: ${icons} file:\n${favicon} file:\n${loochat}\n拿去。`;
    const more = `说明在 ${notes}，线上文档 https://example.com/docs/icons 哦。`;
    const neither = `没有的是 /nonexistent/zzz.md，相对的 assets/favicon.svg 是有的。`;
    for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 }, isMobile: mobile, hasTouch: mobile, colorScheme });
      try {
        const page = await context.newPage();
        const errors = []; page.on('pageerror', error => errors.push(error.message));
        await openUi(page, daemon);
        if (mobile) await page.locator('.menu-btn').click();
        const sidebar = page.locator('.sidebar');
        if ((await sidebar.getByTestId('sidebar-seg-chat').getAttribute('aria-pressed')) !== 'true') {
          await sidebar.getByTestId('sidebar-seg-chat').click();
        }
        await sidebar.getByRole('button', { name: '新建对话', exact: true }).click();
        const box = page.locator('.composer textarea');
        const bubble = () => page.locator('.row.user').last().locator('.bubble');
        const answer = () => page.locator('.row.assistant').last();
        // A touch keyboard has the send button: Enter there is a new line.
        const say = async text => {
          await box.fill(text);
          if (mobile) await page.locator('.composer .send-btn').click(); else await box.press('Enter');
          await page.waitForFunction(() => !document.querySelector('.composer textarea')?.value, undefined, { timeout: 15_000 });
        };
        // The person's own words: the paths that are there are links, each shown without its `file:` label.
        await say(report);
        const mine = bubble();
        await mine.locator('a').nth(2).waitFor({ timeout: 15_000 });
        // A file link carries no href a browser could follow: it opens in the hub, like every file link in an answer.
        assert.deepEqual(await mine.locator('a').evaluateAll(links => links.map(a => [a.className, a.textContent])), [['file-link', icons], ['file-link', favicon], ['file-link', loochat]]);
        assert.ok(!(await mine.innerText()).includes('file:'), 'the labels gave way to the links');
        // A link is told apart from the words around it by its underline, in a person's own message as in an answer.
        const underlined = link => link.evaluate(a => getComputedStyle(a).textDecorationLine);
        assert.equal(await underlined(mine.locator('a.file-link').first()), 'underline');
        // The answer: the three pictures sit after the passage, each openable to its original, and nothing is left over as words.
        const pictures = answer().locator('.file-image img');
        await pictures.nth(2).waitFor({ timeout: 15_000 });
        await page.waitForFunction(() => { const last = [...document.querySelectorAll('.row.assistant')].at(-1); return [...last.querySelectorAll('.file-image img')].every(img => img.complete && img.naturalWidth > 0); });
        assert.equal(await pictures.count(), 3);
        assert.ok(!(await answer().innerText()).includes('file:'), 'the labels gave way to the pictures');
        for (const [index, width] of [[0, 64], [1, 40], [2, 96]]) {
          await pictures.nth(index).click();
          const opened = page.locator('.lightbox img');
          await opened.waitFor({ timeout: 5000 });
          await page.waitForFunction(() => { const img = document.querySelector('.lightbox img'); return img.complete && img.naturalWidth > 0; });
          assert.equal(await opened.evaluate(img => img.naturalWidth), width, `picture ${index} opens as its original`);
          await page.keyboard.press('Escape');
          await page.locator('.lightbox').waitFor({ state: 'detached' });
        }
        // A file and a web address: the file opens in the file viewer without leaving the conversation, the address is a link out.
        await say(more);
        await bubble().locator('a').nth(1).waitFor({ timeout: 15_000 });
        assert.deepEqual(await bubble().locator('a').evaluateAll(links => links.map(a => [a.className, a.textContent, a.getAttribute('href')])), [['file-link', notes, null], ['', 'https://example.com/docs/icons', 'https://example.com/docs/icons']]);
        const fileLink = answer().locator('a.file-link');
        await fileLink.waitFor({ timeout: 15_000 });
        assert.equal(await fileLink.count(), 1);
        assert.equal(await fileLink.innerText(), notes);
        assert.equal(await underlined(fileLink), 'underline');
        const address = answer().locator('a[href="https://example.com/docs/icons"]');
        assert.equal(await address.getAttribute('target'), '_blank');
        await fileLink.click();
        const panel = page.locator('.files-panel');
        await panel.getByText('图标说明在这里。', { exact: true }).waitFor({ timeout: 5000 });
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) await page.screenshot({ animations: 'disabled', path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `message-links-open-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        await panel.getByRole('button', { name: mobile ? '关闭' : '关闭文件', exact: true }).click();
        // A keyboard opens it the same way: Enter on the focused link.
        await fileLink.focus();
        await page.keyboard.press('Enter');
        await panel.getByText('图标说明在这里。', { exact: true }).waitFor({ timeout: 5000 });
        await panel.getByRole('button', { name: mobile ? '关闭' : '关闭文件', exact: true }).click();
        // What is not there stays words; a picture named relatively is found too.
        await say(neither);
        await bubble().locator('a').first().waitFor({ timeout: 15_000 });
        assert.deepEqual(await bubble().locator('a').evaluateAll(links => links.map(a => a.textContent)), ['assets/favicon.svg'], 'a picture named relatively is found; the missing one is not a link');
        await answer().locator('.file-image img').waitFor({ timeout: 15_000 });
        assert.ok((await answer().innerText()).includes('/nonexistent/zzz.md'), 'a missing file is not a link');
        assert.equal(await answer().locator('a.file-link').count(), 0);
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) await page.screenshot({ animations: 'disabled', path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `message-links-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        // A file beyond the conversation's folders, named by the person first and then by the answer: closed until an
        // answer names it, a link in both afterwards.
        const outside = join(tmpdir(), `loochat-outside-${process.pid}.txt`);
        writeFileSync(outside, 'from outside\n');
        try {
          await say(`看看 ${outside}`);
          const opened = answer().locator('a.file-link');
          await opened.waitFor({ timeout: 15_000 });
          assert.equal(await opened.innerText(), outside, 'the answer that names it opens it');
          await bubble().locator('a.file-link').waitFor({ timeout: 5_000 });
          assert.equal(await bubble().locator('a.file-link').innerText(), outside, 'and the person\'s own words with it');
        } finally { rmSync(outside, { force: true }); }
        // It is no moment's trick: after a reload the links are there again.
        await page.reload();
        if (mobile) await page.locator('.menu-btn').click();
        await page.locator('.thread-item').first().click();
        await page.locator('.row.assistant').nth(1).locator('a.file-link').waitFor({ timeout: 15_000 });
        await page.locator('.row.user').first().locator('.bubble a').nth(2).waitFor();
        assert.equal(await page.locator('.row.user').first().locator('.bubble a.file-link').count(), 3);
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
    const threads = await (await api(daemon, '/api/threads')).json();
    assert.equal(threads.length, 4, 'one conversation for each viewport');
  } finally { await browser?.close(); await daemon?.stop(); }
});
