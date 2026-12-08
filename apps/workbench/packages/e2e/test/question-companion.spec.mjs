import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, repoRoot } from '../harness.mjs';

let daemon, browser;
const shots = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;
before(async () => {
  daemon = await startDaemon({ LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'claude', adapter: 'claude', command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-acp.mjs')] }] }) });
  browser = await launchBrowser();
  if (shots) mkdirSync(shots, { recursive: true });
});
after(async () => { await browser?.close(); await daemon?.stop(); });

async function ask(page, title, message, mobile) {
  const response = await api(daemon, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'claude', title, cwd: daemon.workdir, workMode: 'execute', permissionMode: 'full_access' }) });
  assert.equal(response.status, 201);
  const thread = await response.json();
  await openUi(page, daemon);
  if (mobile) await page.locator('.menu-btn').click();
  await page.locator('.thread-title', { hasText: title }).first().click();
  await page.locator('.composer textarea').fill(message);
  await page.getByRole('button', { name: '发送', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: '智能体提问' });
  await sheet.waitFor();
  return { thread, sheet };
}
async function responseContent(page, thread) {
  await page.getByText(/answer:/).first().waitFor();
  const events = await (await api(daemon, `/api/threads/${thread.id}/events`)).json();
  const body = events.filter(e => e.type === 'message.delta').map(e => e.data.text ?? '').join('');
  const match = body.match(/answer:(\{.*?\});mode:/s);
  assert.ok(match, body);
  return JSON.parse(match[1]);
}
async function capture(page, name) {
  if (shots) await page.screenshot({ path: join(shots, name + '.png'), animations: 'disabled' });
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
}

test('ACP choices and custom text share one card across desktop/phone and light/dark', { timeout: 180000 }, async () => {
  for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
    const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1400, height: 900 }, isMobile: mobile, hasTouch: mobile, colorScheme });
    const device = mobile ? 'phone' : 'desktop';
    try {
      const page = await context.newPage();
      const { thread, sheet } = await ask(page, `两题 ${device} ${colorScheme}`, 'form-steps', mobile);
      assert.equal(await sheet.locator('.sheet-count').innerText(), '1/2');
      assert.doesNotMatch(await sheet.innerText(), /Other|Type your/);
      await sheet.locator('.sheet-input').waitFor();
      await capture(page, `${device}-${colorScheme}-first`);
      await sheet.getByRole('radio', { name: '桌面和手机', exact: true }).click();
      await sheet.getByText('要不要截图', { exact: true }).waitFor();
      assert.equal(await sheet.locator('.sheet-count').innerText(), '2/2');
      await capture(page, `${device}-${colorScheme}-second`);
      await sheet.getByRole('radio', { name: '不用截图', exact: true }).click();
      await sheet.waitFor({ state: 'detached' });
      assert.deepEqual(await responseContent(page, thread), { action: 'accept', content: { question_0: '桌面和手机', question_1: '不用截图' } });
      assert.doesNotMatch(await page.locator('.trace-line').innerText(), /Other|Type your/);

      const custom = await ask(page, `自定义 ${device} ${colorScheme}`, 'plan-question', mobile);
      await custom.sheet.locator('.sheet-input').fill('优先支持平板');
      await capture(page, `${device}-${colorScheme}-custom`);
      await custom.sheet.locator('.sheet-input').press('Enter');
      await custom.sheet.waitFor({ state: 'detached' });
      assert.deepEqual(await responseContent(page, custom.thread), { action: 'accept', content: { question_0_custom: '优先支持平板' } });
      assert.match(await page.locator('.trace-line').innerText(), /优先支持平板/);
      await page.reload();
      if (mobile) await page.locator('.menu-btn').click();
      await page.locator('.thread-title', { hasText: `自定义 ${device} ${colorScheme}` }).first().click();
      await page.locator('.trace-line', { hasText: '优先支持平板' }).waitFor();
      assert.equal(await page.locator('.action-sheet').count(), 0);
      await capture(page, `${device}-${colorScheme}-history`);
    } finally { await context.close(); }
  }
});

test('multi-select keeps enum picks and custom text separate; independent text remains another question', { timeout: 90000 }, async () => {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  try {
    const page = await context.newPage();
    const { thread, sheet } = await ask(page, '多选与独立备注', 'form-multiple', false);
    assert.equal(await sheet.locator('.sheet-count').innerText(), '1/2');
    await sheet.getByRole('checkbox', { name: '单元测试', exact: true }).click();
    await sheet.getByRole('checkbox', { name: '构建', exact: true }).click();
    await sheet.locator('.sheet-input').fill('补充端到端验证');
    await capture(page, 'desktop-multiple');
    await sheet.locator('.sheet-input').press('Enter');
    await sheet.getByText('独立备注', { exact: true }).last().waitFor();
    assert.equal(await sheet.locator('.sheet-count').innerText(), '2/2');
    await sheet.locator('.sheet-input').fill('保留现有能力');
    await sheet.locator('.sheet-input').press('Enter');
    await sheet.waitFor({ state: 'detached' });
    assert.deepEqual(await responseContent(page, thread), { action: 'accept', content: { checks: ['unit', 'build'], checks_custom: '补充端到端验证', notes: '保留现有能力' } });
  } finally { await context.close(); }
});
