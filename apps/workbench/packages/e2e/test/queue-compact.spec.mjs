import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

const shots = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;

async function openThread(page, mobile) {
  if (mobile) await page.locator('.menu-btn').click();
  await page.getByTestId('sidebar-seg-chat').click();
  await page.locator('.thread-item', { hasText: '排队收起' }).click();
}

test('several queued messages take one summary row on a phone, expand in a scrolling list, and still edit back', async () => {
  if (shots) mkdirSync(shots, { recursive: true });
  const daemon = await startDaemon();
  let browser;
  try {
    browser = await launchBrowser();
    const post = async (path, body) => {
      const response = await api(daemon, path, { method: 'POST', body: JSON.stringify(body) });
      const text = await response.text();
      assert.ok(response.ok, `${path}: ${response.status} ${text}`);
      return text ? JSON.parse(text) : {};
    };
    const thread = await post('/api/threads', { agent: 'pi', cwd: daemon.workdir, title: '排队收起' });
    await post(`/api/threads/${thread.id}/turns`, { text: '排队收起的初始对话：先给页面留一段真实内容。' });
    const deadline = Date.now() + 20_000;
    while ((await (await api(daemon, `/api/threads/${thread.id}`)).json()).status === 'running') {
      assert.ok(Date.now() < deadline, 'first turn finished');
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    // "slow" stays running until the daemon stops, leaving room for a real queue.
    await post(`/api/threads/${thread.id}/turns`, { text: 'slow' });
    const messages = [
      '第一条排队消息：多跑几轮，看看手机上的长中文内容会不会把对话区挤没。',
      '第二条排队消息：check the expanded queue with a very long English word supercalifragilisticexpialidocious and more words after it.',
      '第三条排队消息：看看怎么优化，我要睡觉了，明天再验收。',
    ];
    for (const text of messages) await post(`/api/threads/${thread.id}/turns`, { text, queue: true });

    // Desktop keeps every row: there is enough room and no disclosure is needed.
    const desktop = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: 'light' });
    try {
      const page = await desktop.newPage();
      await openUi(page, daemon);
      await openThread(page, false);
      await page.locator('.queue-entry').nth(2).waitFor();
      assert.equal(await page.locator('.queue-summary').count(), 0);
      assert.equal(await page.locator('.queue-entry').count(), 3);
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'queue-desktop-before.png') });
    } finally {
      await desktop.close();
    }

    const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, colorScheme: 'dark' });
    try {
      const page = await phone.newPage();
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await openUi(page, daemon);
      await openThread(page, true);
      const summary = page.locator('.queue-summary');
      await summary.waitFor();
      assert.match(await summary.innerText(), /3 条排队消息/);
      assert.equal(await summary.getAttribute('aria-expanded'), 'false');
      assert.equal(await page.locator('.queue-entry').count(), 0, 'details stay closed by default');

      const measure = () => page.evaluate(() => {
        const box = document.querySelector('.composer-box')?.getBoundingClientRect();
        return {
          composer: box?.height ?? 0,
          top: box?.top ?? 0,
          queue: document.querySelector('.queue')?.getBoundingClientRect().height ?? 0,
        };
      });
      const collapsed = await measure();
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'queue-phone-collapsed.png') });

      await summary.click();
      await page.locator('.queue-entry').nth(2).waitFor();
      assert.equal(await summary.getAttribute('aria-expanded'), 'true');
      assert.equal(await page.locator('.queue-entry').count(), 3);
      const expanded = await measure();
      assert.ok(expanded.composer - collapsed.composer >= 70, `composer grows to show the rows: ${JSON.stringify({ collapsed, expanded })}`);
      assert.ok(collapsed.top - expanded.top >= 50, `the conversation keeps more room when collapsed: ${JSON.stringify({ collapsed, expanded })}`);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 1, `no horizontal overflow: ${overflow}px`);
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'queue-phone-expanded.png') });

      // Editing still takes the exact message back into the box, now from the expanded list.
      await page.locator('.queue-entry').nth(1).getByRole('button', { name: '撤回到输入框里编辑' }).click();
      await page.waitForFunction(() => document.querySelector('.composer textarea')?.value.includes('第二条排队消息'));
      await page.waitForFunction(() => document.querySelectorAll('.queue-entry').length === 2);
      assert.equal(await page.locator('.queue-entry').count(), 2);
      assert.deepEqual(errors, []);
    } finally {
      await phone.close();
    }
  } finally {
    await browser?.close();
    await daemon.stop();
  }
});
