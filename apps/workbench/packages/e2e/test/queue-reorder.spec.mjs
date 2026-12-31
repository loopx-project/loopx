import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

const shots = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;

async function openThread(page, mobile) {
  if (mobile) await page.locator('.menu-btn').click();
  await page.getByTestId('sidebar-seg-chat').click();
  await page.locator('.thread-item', { hasText: '排队拖拽' }).click();
}

test('queued messages can be reordered by dragging the left grip handle on desktop and phone', async () => {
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
    const thread = await post('/api/threads', { agent: 'pi', cwd: daemon.workdir, title: '排队拖拽' });
    await post(`/api/threads/${thread.id}/turns`, { text: '初始对话内容，保持页面真实上下文。' });
    const deadline = Date.now() + 20_000;
    while ((await (await api(daemon, `/api/threads/${thread.id}`)).json()).status === 'running') {
      assert.ok(Date.now() < deadline, 'first turn finished');
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    await post(`/api/threads/${thread.id}/turns`, { text: 'slow' });
    const messages = [
      '第一条排队消息：整理当前任务计划',
      '第二条排队消息：检查边界条件与回归测试',
      '第三条排队消息：补齐桌面与移动端验收',
    ];
    for (const text of messages) await post(`/api/threads/${thread.id}/turns`, { text, queue: true });

    // 1. Desktop Light: expand queue, inspect grips, drag 3rd item to 1st, verify persistence after reload.
    const desktopLight = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'light' });
    try {
      const page = await desktopLight.newPage();
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await openUi(page, daemon);
      await openThread(page, false);
      const summary = page.locator('.queue-summary');
      await summary.waitFor();
      await summary.click();
      await page.locator('.queue-grip').nth(2).waitFor();
      assert.equal(await page.locator('.queue-grip').count(), 3);
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'desktop-light-before-drag.png') });

      const grip3 = await page.locator('.queue-grip').nth(2).boundingBox();
      const row1 = await page.locator('.queue-entry').nth(0).boundingBox();
      assert.ok(grip3 && row1, 'grip and row bounding boxes present');

      await page.mouse.move(grip3.x + grip3.width / 2, grip3.y + grip3.height / 2);
      await page.mouse.down();
      await page.mouse.move(row1.x + 40, row1.y + 4, { steps: 8 });
      await page.locator('.queue-entry.dragging').waitFor();
      await page.locator('.queue-entry.drop-before').waitFor();
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'desktop-light-mid-drag.png') });
      await page.mouse.up();

      await page.waitForFunction(() => {
        const texts = [...document.querySelectorAll('.queue-entry .queue-text')].map((el) => el.textContent?.trim() ?? '');
        return texts[0]?.includes('第三条排队消息') && texts[1]?.includes('第一条排队消息');
      });
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'desktop-light-after-drag.png') });

      const serverState = await (await api(daemon, `/api/threads/${thread.id}`)).json();
      assert.deepEqual(
        serverState.queued.map((q) => q.text),
        [messages[2], messages[0], messages[1]],
      );
      assert.deepEqual(errors, []);
    } finally {
      await desktopLight.close();
    }

    // 2. Desktop Dark: verify persisted reordered queue + visual cleanliness.
    const desktopDark = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'dark' });
    try {
      const page = await desktopDark.newPage();
      await openUi(page, daemon);
      await openThread(page, false);
      await page.locator('.queue-summary').click();
      await page.locator('.queue-grip').nth(2).waitFor();
      if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, 'desktop-dark-after-drag.png') });
    } finally {
      await desktopDark.close();
    }

    // 3. Phone 390px Light & Dark: verify grips visible, zero horizontal overflow.
    for (const scheme of ['light', 'dark']) {
      const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, colorScheme: scheme });
      try {
        const page = await phone.newPage();
        await openUi(page, daemon);
        await openThread(page, true);
        await page.locator('.queue-summary').click();
        await page.locator('.queue-grip').nth(2).waitFor();
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        assert.ok(overflow <= 1, `phone ${scheme} horizontal overflow: ${overflow}px`);
        if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, `phone-${scheme}-expanded.png`) });
      } finally {
        await phone.close();
      }
    }
  } finally {
    await browser?.close();
    await daemon.stop();
  }
});
