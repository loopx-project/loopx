import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi } from '../harness.mjs';
const f = JSON.parse(await readFile(process.argv[2], 'utf8'));
let hub, browser;
try {
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: f.core });
  browser = await launchBrowser();
  const width = f.width;
  const page = await browser.newPage({ viewport: { width, height: 844 }, colorScheme: width === 390 ? 'dark' : 'light' });
  page.setDefaultTimeout(15000);
  await openUi(page, hub);
  const read = async () => (await fetch(f.core + '/fixture/input')).json();
  const openOriginal = async () => {
    const row = page.locator(`[data-testid="sidebar-original-row"][data-agent-id="${f.agent}"]`);
    await row.waitFor({ state: 'attached' });
    if (!await row.isVisible()) await page.locator('.menu-btn').click();
    await row.click();
    await page.locator('[data-original-load-earlier]').waitFor();
    await page.locator('[data-original-queue]').waitFor();
    if (width === 390) {
      const summary = page.locator('[data-queue-summary]');
      await summary.waitFor();
      if (await summary.getAttribute('aria-expanded') === 'false') await summary.click();
    }
  };
  await page.goto(`${hub.base}/#/goals`);
  await openOriginal();
  const entry = page.locator(`[data-queue-turn="${f.first}"]`);
  const edit = entry.locator('[data-queue-edit]');
  const editor = entry.locator('[data-queue-edit-input]');
  const cancel = entry.locator('[data-queue-edit-cancel]');
  const save = entry.locator('[data-queue-save]');
  assert.ok(!(await page.locator('ol').innerText()).includes('END OF ORIGINAL'), 'input is outside loaded tail');
  await edit.focus(); await page.keyboard.press('Enter');
  await page.waitForFunction(text => document.querySelector('[data-queue-edit-input]')?.value === text, f.text);
  assert.equal(await editor.inputValue(), f.text);
  assert.ok(await editor.evaluate(el => el === document.activeElement));
  assert.equal((await read()).posts.length, 0, 'opening editor does not write');
  await editor.scrollIntoViewIfNeeded();
  await editor.press('Control+End');
  if (width === 390) {
    await page.mouse.move(360, 400);
    await page.mouse.wheel(0, 600);
    await page.waitForFunction(() => {
      const el = document.querySelector('[data-queue-edit-input]');
      const r = el?.getBoundingClientRect();
      return r && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el;
    });
  }
  assert.ok(await editor.evaluate(el => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el; }), 'editor is visible, not hidden behind the composer');
  if (process.env.LOOPX_QUEUE_SHOTS) {
    await mkdir(process.env.LOOPX_QUEUE_SHOTS, { recursive: true });
    await page.screenshot({ path: join(process.env.LOOPX_QUEUE_SHOTS, `queue-${width}.png`) });
  }
  await cancel.click();
  assert.equal((await read()).posts.length, 0);

  // Pause the exact history response, then leave the reader before releasing it.
  let release, arrived;
  const held = new Promise(resolve => { release = resolve; });
  const started = new Promise(resolve => { arrived = resolve; });
  const selector = `**/sessions/${f.session}?*turn_id=${f.first}*`;
  const delay = async route => {
    const response = await route.fetch(); arrived(); await held;
    await route.fulfill({ response }).catch(() => {}); // The old reader may already have aborted.
  };
  await page.route(selector, delay, { times: 1 });
  await edit.click(); await started;
  assert.ok(await save.isDisabled());
  await page.goto(`${hub.base}/#/goals`);
  release(); await page.unroute(selector, delay);
  await openOriginal();
  assert.equal(await editor.count(), 0, 'a stale read cannot reopen editing');
  assert.equal((await read()).posts.length, 0);

  // A transient read failure leaves the original input untouched and no save action enabled.
  await page.route(selector, route => route.fulfill({ status: 503, body: '{}' }), { times: 1 });
  await edit.click(); await entry.getByRole('alert').waitFor();
  assert.ok(await save.isDisabled());
  assert.equal((await read()).turn.message, f.text);
  await cancel.click(); await edit.click();
  await page.waitForFunction(text => document.querySelector('[data-queue-edit-input]')?.value === text, f.text);
  await editor.fill(f.text + ' Updated ending.');
  await editor.press('Control+Enter');
  await editor.waitFor({ state: 'detached' });
  const result = await read();
  assert.equal(result.turn.message, f.text + ' Updated ending.');
  assert.equal(result.posts.length, 1, 'one explicit save, never a replay');
  assert.equal(result.turn.input_revision, 1);
  await edit.click();
  await page.waitForFunction(text => document.querySelector('[data-queue-edit-input]')?.value === text, f.text + ' Updated ending.');
  assert.equal((await read()).posts.length, 1, 'reopening reads the saved full input');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  console.log(JSON.stringify({ width, completeInput: true, writes: result.posts.length }));
} finally {
  await browser?.close();
  await hub?.stop();
}
