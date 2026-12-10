import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser } from '../harness.mjs';

let daemon;
let browser;
before(async () => {
  daemon = await startDaemon();
  browser = await launchBrowser();
  for (const project of ['workspace-alpha', 'workspace-bravo', 'workspace-charlie', 'workspace-delta', 'workspace-echo', 'workspace-foxtrot']) {
    const cwd = join(daemon.workdir, project);
    mkdirSync(cwd);
    const response = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd, title: `${project} conversation with a long repeated title` }) });
    assert.equal(response.status, 201);
  }
});
after(async () => {
  await browser?.close();
  await daemon?.stop();
});

async function swipe(page, cdp, x, y, dx, dy = 0, steps = 8) {
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  for (let step = 1; step <= steps; step++) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x + dx * step / steps, y: y + dy * step / steps }] });
    await page.waitForTimeout(25);
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await page.waitForTimeout(450);
}

for (const theme of ['light', 'dark']) {
  test(`phone workspace strip scrolls without closing the list; normal list and edge swipes still work (${theme})`, async (t) => {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, colorScheme: theme });
    t.after(() => context.close());
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    // Temporary checkout paths are secondary workspaces. Project only the fixture locations
    // as ordinary projects so the shipped primary-chip layout is exercised on every host.
    await page.route('**/api/threads', async route => {
      const response = await route.fetch();
      const threads = await response.json();
      await route.fulfill({ response, json: threads.map(thread => ({
        ...thread, cwd: `/projects/${thread.cwd.split('/').pop()}`, cwdReal: `/projects/${thread.cwd.split('/').pop()}`,
      })) });
    });
    await openUi(page, daemon);
    await page.locator('.menu-btn').tap();
    const drawer = page.locator('.app.drawer-open');
    await drawer.waitFor();
    await page.waitForTimeout(450);
    const track = page.locator('.sidebar-ws-track');
    await track.waitFor();
    assert.equal(await page.locator('.sidebar-ws-block').getAttribute('data-no-list-swipe'), 'true');
    assert.deepEqual(await track.evaluate(el => {
      const style = getComputedStyle(el);
      return { overscroll: style.overscrollBehaviorX, touch: style.touchAction };
    }), { overscroll: 'contain', touch: 'pan-x' });
    const box = await track.boundingBox();
    if (process.env.SWIPE_CAPTURE_DIR) {
      await page.screenshot({ path: join(process.env.SWIPE_CAPTURE_DIR, `sidebar-${theme}-before-swipe.png`) });
    }
    const before = await track.evaluate(el => ({ left: el.scrollLeft, max: el.scrollWidth - el.clientWidth }));
    assert.ok(before.max > 0, 'real project chips overflow at phone width');
    await swipe(page, cdp, box.x + box.width - 20, box.y + box.height / 2, -80);
    assert.equal(await drawer.count(), 1, 'a native left swipe scrolls the strip, not the drawer');
    assert.ok(await track.evaluate(el => el.scrollLeft) > before.left, 'the browser actually scrolls the strip');
    await track.evaluate(el => { el.scrollLeft = el.scrollWidth; });
    await swipe(page, cdp, box.x + box.width - 20, box.y + box.height / 2, -80);
    assert.equal(await drawer.count(), 1, 'the strip stays exempt at its scroll end');
    await track.evaluate(el => { el.scrollLeft = 0; });
    await page.getByTestId('sidebar-ws-all').tap();
    const chip = track.locator('.sidebar-ws-chip').nth(1);
    await chip.tap();
    assert.equal(await chip.getAttribute('aria-pressed'), 'true', 'chips remain tappable');
    await page.getByTestId('sidebar-ws-all').tap();
    const row = await page.locator('.sidebar .thread-row').first().boundingBox();
    const rowStart = { x: row.x + row.width - 40, y: row.y + row.height / 2 };
    assert.ok(await page.evaluate(({ x, y }) => Boolean(document.elementFromPoint(x, y)?.closest('.thread-row')), rowStart));
    // Deliver control swipes before Chromium can cancel touch delivery for native vertical panning.
    // The strip gesture above stays incremental so its real native scrolling is still exercised.
    await swipe(page, cdp, rowStart.x, rowStart.y, -80, 0, 1);
    assert.equal(await drawer.count(), 0, 'a normal row still closes the sidebar');
    // Deliver the full edge movement before Chromium takes over panning the main scroller.
    await swipe(page, cdp, 20, 400, 80, 0, 1);
    assert.equal(await drawer.count(), 1, 'a normal main left-edge swipe still opens the sidebar');
    await swipe(page, cdp, 200, 500, -5, -80);
    assert.equal(await drawer.count(), 1, 'vertical list scrolling does not close the sidebar');
    if (process.env.SWIPE_CAPTURE_DIR) {
      await page.screenshot({ path: join(process.env.SWIPE_CAPTURE_DIR, `sidebar-${theme}.png`) });
    }
    console.log(JSON.stringify({ theme, viewport: '390x844', browser: browser.version(), scrollBefore: before.left, scrollMax: before.max, nativeTouch: true }));
  });
}
