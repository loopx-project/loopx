import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { api, launchBrowser, openUi, repoRoot, startDaemon } from '../harness.mjs';

let daemon, browser;
const shots = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;
before(async () => {
  const command = [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-agy.mjs')];
  daemon = await startDaemon({ LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify([{ id: 'agy', adapter: 'agy', command }]) });
  console.log(`ACP lifecycle daemon PID: ${daemon.pid}`);
  browser = await launchBrowser();
  if (shots) mkdirSync(shots, { recursive: true });
});

after(async () => { await browser?.close(); await daemon?.stop(); });

async function start(threadId, text = 'Review fixture metadata') {
  const turn = await api(daemon, `/api/threads/${threadId}/turns`, {
    method: 'POST', body: JSON.stringify({ text }),
  });
  assert.equal(turn.status, 202);
  return turn.json();
}

for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
  test(`ACP completion dismisses its approval on ${mobile ? 'phone' : 'desktop'} in ${colorScheme}`, { timeout: 45000 }, async () => {
    const variant = `${mobile ? 'phone' : 'desktop'}-${colorScheme}`;
    const cwd = join(daemon.workdir, variant);
    mkdirSync(cwd);
    const title = `ACP 生命周期 ${variant}`;
    const created = await api(daemon, '/api/threads', {
      method: 'POST', body: JSON.stringify({ agent: 'agy', cwd, title, permissionMode: 'ask' }),
    });
    assert.equal(created.status, 201);
    const thread = await created.json();
    const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1400, height: 900 },
      isMobile: mobile, hasTouch: mobile, colorScheme });
    try {
      const page = await context.newPage();
      await openUi(page, daemon);
      if (mobile) await page.locator('.menu-btn').click();
      await page.locator('.thread-title', { hasText: title }).first().click();
      const approval = page.getByRole('dialog', { name: '权限审批' });
      const stop = page.getByRole('button', { name: '停止', exact: true });
      await start(thread.id);
      await approval.getByRole('button', { name: '允许这一次', exact: true }).waitFor();
      if (shots) await page.screenshot({ path: join(shots, `acp-pending-${variant}.png`), animations: 'disabled' });

      const marker = join(cwd, 'fixture-approval-step');
      writeFileSync(`${marker}.tmp`, 'complete');
      renameSync(`${marker}.tmp`, marker);
      await approval.waitFor({ state: 'detached' });
      await stop.waitFor({ state: 'hidden' });
      await page.getByText('审批已取消 · Review fixture metadata', { exact: true }).waitFor();
      if (shots) await page.screenshot({ path: join(shots, `acp-ended-${variant}.png`), animations: 'disabled' });

      const { turnId } = await start(thread.id, 'Review fixture metadata (partial)');
      const allow = approval.getByRole('button', { name: '允许这一次', exact: true });
      await allow.waitFor();
      writeFileSync(`${marker}.tmp`, 'partial-progress');
      renameSync(`${marker}.tmp`, marker);
      const eventsPath = `/api/threads/${thread.id}/events`;
      await page.waitForFunction(async ({ eventsPath, token, turnId }) => {
        const response = await fetch(eventsPath, { headers: { Authorization: `Bearer ${token}` } });
        return response.ok && (await response.json()).some(event => event.type === 'tool.update' && event.turnId === turnId);
      }, { eventsPath, token: daemon.token, turnId }, { polling: 100, timeout: 10_000 });
      if (shots) await page.screenshot({ path: join(shots, `acp-partial-progress-${variant}.png`), animations: 'disabled' });
      await allow.click();
      await approval.waitFor({ state: 'detached' });
      await stop.waitFor({ state: 'hidden' });
      const events = await (await api(daemon, eventsPath)).json();
      const opened = events.filter(event => event.type === 'approval.request');
      const settled = events.filter(event => event.type === 'approval.resolved');
      assert.equal(opened.length, 2);
      assert.notEqual(opened[0].data.approvalId, opened[1].data.approvalId);
      assert.deepEqual(settled.map(event => event.data.approvalId), opened.map(event => event.data.approvalId));
      assert.deepEqual(settled.map(event => event.data.decision), [{ cancelled: true }, { optionId: 'allow' }]);
    } finally { await context.close(); }
  });
}
