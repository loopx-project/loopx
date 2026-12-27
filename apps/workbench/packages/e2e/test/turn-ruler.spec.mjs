import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, startNewThread } from '../harness.mjs';

test('ruler knows unloaded and folded turns without fetching their bodies', async () => {
  const daemon = await startDaemon();
  let browser;
  try {
    const thread = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: '轮次导航' }) })).json();
    const db = new DatabaseSync(join(daemon.dataDir, 'hub.db'));
    let seq = Number(db.prepare('SELECT MAX(seq) AS n FROM events WHERE thread_id=?').get(thread.id).n ?? 0);
    const insert = db.prepare('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)');
    for (let i = 1; i <= 45; i++) {
      for (const [type, data] of [['turn.started', { text: `问题 ${i}` }], ['message.delta', { text: `回答 ${i}` }], ['turn.done', {}]]) {
        insert.run(thread.id, ++seq, `turn-${i}`, type, new Date().toISOString(), JSON.stringify(data));
      }
    }
    db.close();
    const initial = await (await api(daemon, `/api/threads/${thread.id}/history`)).json();
    assert.equal(initial.turnIds.length, 45);
    assert.equal(initial.events.filter(e => e.type === 'turn.started').length, 8);
    browser = await launchBrowser();
    for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 }, isMobile: mobile, hasTouch: mobile, colorScheme });
      try {
        const page = await context.newPage();
        const requests = [];
        const errors = [];
        page.on('request', req => requests.push(req.url()));
        page.on('pageerror', error => errors.push(String(error)));
        await openUi(page, daemon);
        if (mobile) await page.locator('.menu-btn').click();
        await page.getByTestId('sidebar-seg-chat').click();
        await page.locator('.thread-item', { hasText: '轮次导航' }).click();
        await page.locator('[data-turn="turn-45"]').waitFor();
        await page.waitForFunction(() => document.querySelectorAll('.turn-ruler .tick').length === 45);
        // Wait for the mobile sidebar transition before measuring or capturing the layout.
        await page.waitForTimeout(400);
        assert.equal(await page.locator('[data-turn]').count(), 8);
        assert.equal(requests.filter(url => url.includes('before=')).length, 0);
        const picker = page.getByRole('combobox', { name: '跳转到对话轮次' });
        if (!mobile) {
          assert.equal(await picker.count(), 0);
          const first = page.getByRole('button', { name: '跳到第 1 轮', exact: true });
          await first.focus();
          await page.getByText('尚未加载，点击查看', { exact: true }).waitFor();
          assert.equal(requests.filter(url => url.includes('before=')).length, 0);
          if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
            mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
            await page.screenshot({ path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `ruler-placeholder-${colorScheme}.png`) });
          }
          await first.click();
          await page.locator('[data-turn="turn-1"]').waitFor();
          await page.waitForFunction(() => {
            const row = document.querySelector('[data-turn="turn-1"]');
            const box = row.getBoundingClientRect();
            return box.top >= 0 && box.bottom < innerHeight;
          });
          assert.equal(await page.locator('.turn-ruler .tick').count(), 45);
          assert.equal(requests.filter(url => /\/history\/(work|detail)/.test(url)).length, 0);
        } else {
          assert.equal(await page.locator('.turn-ruler').isVisible(), false);
          assert.equal(await picker.isVisible(), true);
          assert.equal(await picker.locator('option:not([disabled])').count(), 45);
          await picker.focus();
          assert.equal(requests.filter(url => url.includes('before=')).length, 0);
          await picker.selectOption({ label: '跳到第 1 轮' });
          await page.locator('[data-turn="turn-1"]').waitFor();
          await page.waitForFunction(() => {
            const box = document.querySelector('[data-turn="turn-1"]').getBoundingClientRect();
            return box.top >= 0 && box.bottom < innerHeight;
          });
          assert.equal(await picker.inputValue(), '');
          await picker.selectOption({ label: '跳到第 45 轮' });
          await page.waitForFunction(() => {
            const box = document.querySelector('[data-turn="turn-45"]')?.getBoundingClientRect();
            return box && box.top >= 0 && box.bottom < innerHeight;
          });
        }
        assert.deepEqual(errors, []);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
          mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
          await page.screenshot({ path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `ruler-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        }
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await daemon.stop(); }
});

test('ruler never stacks duplicate instances, compresses tick pitch, or highlights multiple active ticks across thread switches, new thread, dirty ids, and streaming completion', async () => {
  const daemon = await startDaemon();
  let browser;
  try {
    const tAlpha = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Session Alpha' }) })).json();
    const tBeta = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Session Beta' }) })).json();
    const tGamma = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Session Gamma' }) })).json();
    const tDirty = await (await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Session Dirty' }) })).json();

    const db = new DatabaseSync(join(daemon.dataDir, 'hub.db'));
    const insert = db.prepare('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)');
    const seed = (threadId, count, prefix) => {
      let seq = Number(db.prepare('SELECT MAX(seq) AS n FROM events WHERE thread_id=?').get(threadId).n ?? 0);
      for (let i = 1; i <= count; i++) {
        for (const [type, data] of [['turn.started', { text: `${prefix} question ${i}` }], ['message.delta', { text: `${prefix} answer ${i}` }], ['turn.done', {}]]) {
          insert.run(threadId, ++seq, `${prefix}-turn-${i}`, type, new Date().toISOString(), JSON.stringify(data));
        }
      }
    };
    seed(tAlpha.id, 39, 'alpha');
    seed(tBeta.id, 38, 'beta');
    seed(tGamma.id, 52, 'gamma');
    let dirtySeq = Number(db.prepare('SELECT MAX(seq) AS n FROM events WHERE thread_id=?').get(tDirty.id).n ?? 0);
    for (let i = 1; i <= 54; i++) {
      const turnId = i % 10 === 0 ? null : i % 11 === 0 ? '' : i % 13 === 0 ? 'dup-turn' : `dirty-turn-${i}`;
      for (const [type, data] of [['turn.started', { text: `dirty question ${i}` }], ['message.delta', { text: `dirty answer ${i}` }], ['turn.done', {}]]) {
        insert.run(tDirty.id, ++dirtySeq, turnId, type, new Date().toISOString(), JSON.stringify(data));
      }
    }
    db.close();

    browser = await launchBrowser();
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'light' });
    try {
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(String(error)));
      await openUi(page, daemon);

      const assertCleanRuler = async (expectedCount, label) => {
        await page.waitForFunction(
          want => document.querySelectorAll('.turn-ruler').length === 1
            && document.querySelectorAll('.turn-ruler .tick').length === want
            && document.querySelectorAll('.turn-ruler .tick.active').length === 1,
          expectedCount,
          { timeout: 10_000 },
        );
        const layout = await page.evaluate(() => {
          const rulers = document.querySelectorAll('.turn-ruler');
          const tracks = document.querySelectorAll('.ruler-track');
          const ticks = [...document.querySelectorAll('.turn-ruler .tick')];
          const active = document.querySelectorAll('.turn-ruler .tick.active');
          const tops = ticks.map(el => el.getBoundingClientRect().top).sort((a, b) => a - b);
          const gaps = [];
          for (let i = 1; i < tops.length; i++) gaps.push(Math.round((tops[i] - tops[i - 1]) * 10) / 10);
          return {
            rulerCount: rulers.length,
            trackCount: tracks.length,
            tickCount: ticks.length,
            activeCount: active.length,
            gaps,
          };
        });
        assert.equal(layout.rulerCount, 1, `${label}: exactly one .turn-ruler`);
        assert.equal(layout.trackCount, 1, `${label}: exactly one .ruler-track`);
        assert.ok(layout.tickCount <= 48, `${label}: tick count <= MAX_VISIBLE(48)`);
        assert.equal(layout.tickCount, expectedCount, `${label}: expected ${expectedCount} ticks`);
        assert.equal(layout.activeCount, 1, `${label}: at most and exactly one active tick`);
        for (const gap of layout.gaps) {
          assert.ok(Math.abs(gap - 10) < 0.5, `${label}: adjacent tick gap must stay 10px, got ${gap}`);
        }
      };

      // Switch across 3 threads whose leaked rulers previously overlapped into a dense barcode + 3 active ticks.
      await page.locator('.thread-item', { hasText: 'Session Alpha' }).click();
      await page.locator('[data-turn="alpha-turn-39"]').waitFor();
      await assertCleanRuler(39, 'Session Alpha');

      await page.locator('.thread-item', { hasText: 'Session Beta' }).click();
      await page.locator('[data-turn="beta-turn-38"]').waitFor();
      await assertCleanRuler(38, 'Session Beta');

      await page.locator('.thread-item', { hasText: 'Session Gamma' }).click();
      await page.locator('[data-turn="gamma-turn-52"]').waitFor();
      await assertCleanRuler(48, 'Session Gamma (> MAX_VISIBLE)');

      // Stream a live turn to completion on the >48-turn thread and confirm no extra ticks or highlights appear.
      await page.locator('.composer textarea').click();
      await page.keyboard.type('follow-up check');
      await page.keyboard.press('Enter');
      await page.getByText('hi there follow-up check').waitFor({ timeout: 15_000 });
      await assertCleanRuler(48, 'Session Gamma after streaming turn.done');

      // Switch to thread with null (5), empty (4), and duplicate (4 -> 1) turn_ids in storage: 54 - 5 - 4 - 3 = 42 unique ticks.
      await page.locator('.thread-item', { hasText: 'Session Dirty' }).click();
      await page.locator('[data-turn="dirty-turn-54"]').waitFor();
      await assertCleanRuler(42, 'Session Dirty');

      // Rapid switching back and forth must not accumulate leaked rulers.
      for (let i = 0; i < 3; i++) {
        await page.locator('.thread-item', { hasText: 'Session Alpha' }).click();
        await page.waitForTimeout(80);
        await page.locator('.thread-item', { hasText: 'Session Gamma' }).click();
        await page.waitForTimeout(80);
      }
      await page.locator('[data-turn="gamma-turn-52"]').waitFor();
      await assertCleanRuler(48, 'Session Gamma after rapid switches');

      // Leaving to an empty new thread must unmount TurnRuler completely.
      await startNewThread(page);
      await page.locator('.empty').waitFor();
      await page.waitForFunction(() => document.querySelectorAll('.turn-ruler').length === 0);
      assert.equal(await page.locator('.turn-ruler').count(), 0);
      assert.equal(await page.locator('.turn-ruler .tick').count(), 0);
      assert.deepEqual(errors, []);
    } finally {
      await context.close();
    }
  } finally {
    await browser?.close();
    await daemon.stop();
  }
});
