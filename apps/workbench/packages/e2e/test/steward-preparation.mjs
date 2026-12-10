/** Real Core, packaged UI and isolated daemon/relay; no real Feishu service or model. */
import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi, linkDaemon } from '../harness.mjs';

const { origin, bindingId, sessionId, remote, width } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(`${origin}/fixture/inspect`)).json();
const hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: remote ? 'http://127.0.0.1:9' : origin });
let node, browser;
try {
  let machine;
  if (remote) {
    node = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: origin });
    machine = await linkDaemon(hub, node, 'fixture-node');
  }
  browser = await launchBrowser();
  const page = await browser.newPage({ viewport: { width, height: 844 }, colorScheme: 'light' });
  await openUi(page, hub);
  const choose = async name => {
    const tab = page.getByRole('tab', { includeHidden: true }).filter({ hasText: name });
    await tab.waitFor({ state: 'attached' });
    if (!await tab.isVisible()) await page.locator('.menu-btn').click();
    await tab.click();
  };
  if (remote) await choose('fixture-node');
  const paths = [];
  page.on('request', req => { if (req.url().includes('/private-conversations')) paths.push(new URL(req.url()).pathname); });
  const settings = async () => {
    await page.goto(`${hub.base}/#/settings/feishu-integrations`);
    await page.locator(`[data-bridge-binding="${bindingId}"]`).waitFor();
  };
  await settings();
  const trigger = page.getByTestId(`steward-prepare-${bindingId}`);
  const dialog = page.getByRole('dialog', { name: '准备管家', exact: true });
  const confirm = dialog.getByRole('button', { name: '确认准备管家', exact: true });
  const close = dialog.getByRole('button', { name: '关闭', exact: true });
  const shots = process.env.LOOPX_PREPARE_SHOTS;
  const capture = async label => {
    if (!shots || (remote && width === 1280)) return;
    await mkdir(shots, { recursive: true });
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme });
      await page.screenshot({ path: join(shots, `${label}-${width}-${colorScheme}.png`), animations: 'disabled' });
    }
  };
  if (process.env.LOOPX_PREPARE_BASELINE) {
    assert.equal(await trigger.count(), 0, 'baseline has no identity preparation entry');
    assert.equal((await inspect()).goals.length, 0);
    await capture('before');
    console.log('Baseline: existing connection visible, no preparation entry, no Goal writes.');
  } else if (!sessionId) {
    await trigger.click(); await dialog.getByRole('alert').waitFor();
    assert.equal(await confirm.count(), 0, 'Core could not select a unique original conversation');
    assert.equal((await inspect()).goals.length, 0);
    assert.equal((await inspect()).posts.filter(p => p.execute).length, 0);
    console.log('Missing original conversation: refused, zero apply, zero Goals.');
  } else {
    await trigger.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
    await dialog.getByText(sessionId, { exact: true }).waitFor();
    await dialog.getByText('仅为现有私聊准备 Goal 和 Agent 身份。不会调用模型、发送消息或启用通知、巡检、战报排程。').waitFor();
    assert.equal((await inspect()).goals.length, 0);
    await capture('preview');
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'dialog contents fit narrow width');
    const box = await confirm.boundingBox();
    assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.y + box.height <= 844);
    await page.keyboard.press('Escape'); await dialog.waitFor({ state: 'hidden' });
    assert.ok(await trigger.evaluate(el => el === document.activeElement), 'cancel restores trigger focus');
    assert.equal((await inspect()).posts.filter(p => p.execute).length, 0, 'cancel never applies');

    // A normal concurrent edit of the same binding invalidates the old Core plan.
    await trigger.click(); await confirm.waitFor();
    await fetch(`${origin}/fixture/change-scope`, { method: 'POST' });
    await confirm.click();
    await dialog.getByRole('alert').waitFor();
    assert.equal((await inspect()).goals.length, 0, 'stale plan did not prepare');
    assert.equal(await confirm.count(), 0, 'stale confirmation removed');
    await close.click();

    // Closing while the preview is pending must not open a late confirmation or steal focus.
    let release, reached;
    const arrived = new Promise(resolve => { reached = resolve; });
    const hold = new Promise(resolve => { release = resolve; });
    const pattern = '**/private-conversations/managed-steward';
    const delayed = async route => {
      const response = await route.fetch(); reached(); await hold;
      await route.fulfill({ response }).catch(() => {});
    };
    await page.route(pattern, delayed);
    await trigger.click(); await arrived;
    await close.click();
    if (remote) {
      await page.goto(`${hub.base}/#/machines`);
      await choose('本机');
    }
    const focusAfterClose = await page.evaluateHandle(() => document.activeElement);
    release(); await page.unroute(pattern, delayed);
    await page.waitForTimeout(150);
    assert.equal(await dialog.count(), 0);
    assert.ok(await focusAfterClose.evaluate(el => el === document.activeElement), 'late preview cannot move focus');
    if (remote) {
      const writesBefore = (await inspect()).posts.filter(p => p.execute).length;
      await page.goto(`${hub.base}/#/settings/feishu-integrations`);
      assert.equal(await trigger.count(), 0, 'unavailable local Core never borrows the remote binding');
      assert.equal((await inspect()).posts.filter(p => p.execute).length, writesBefore);
      await page.goto(`${hub.base}/#/machines`); await choose('fixture-node'); await settings();
    }

    // The remote case loses only the committed response, then verifies the original actor by GET.
    let releaseWrite, applied = false, readbackMode = 'unavailable', recoveryReads = 0;
    if (remote && width === 390) await page.route('**/private-conversations', async route => {
      if (!applied || route.request().method() !== 'GET') return route.continue();
      recoveryReads++;
      if (readbackMode === 'unavailable') {
        await route.fulfill({ status: 503, json: { error: 'Synthetic readback unavailable' } });
      } else {
        const response = await route.fetch();
        const json = await response.json();
        if (readbackMode !== 'match') {
          // Synthetic readback fault only; the real Core's persisted identity is unchanged.
          const row = json.connections.find(row => row.binding_id === bindingId);
          row.managed_steward[readbackMode] = 'different-synthetic-identity';
        }
        await route.fulfill({ response, json });
      }
    });
    if (remote) await page.route(pattern, async route => {
      if (route.request().postDataJSON().execute) {
        const response = await route.fetch();
        applied = true;
        if (width === 1280) {
          await new Promise(resolve => { releaseWrite = resolve; });
          await route.fulfill({ response }).catch(() => {});
        } else await route.abort('failed');
      }
      else await route.continue();
    });
    await trigger.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
    for (let i = 0; i < 3 && !await confirm.evaluate(el => el === document.activeElement); i++) await page.keyboard.press('Tab');
    assert.ok(await confirm.evaluate(el => el === document.activeElement), 'natural forward Tab reaches explicit confirmation');
    const beforeApply = (await inspect()).posts.filter(p => p.execute).length;
    if (remote && width === 390) await confirm.evaluate(button => { button.click(); button.click(); });
    else await page.keyboard.press('Enter');
    if (remote && width === 390) {
      await dialog.getByText('尚未验证准备结果。请重新核对原连接；不会自动重试写入。', { exact: true }).waitFor();
      assert.equal(await confirm.count(), 0);
      assert.equal((await inspect()).posts.filter(p => p.execute).length, beforeApply + 1);
      await dialog.getByText(sessionId, { exact: true }).waitFor();
      const recheck = dialog.getByRole('button', { name: '重新核对', exact: true });
      for (const mismatch of ['goal_id', 'agent_id', 'session_id']) {
        readbackMode = mismatch;
        const beforeReads = recoveryReads;
        await recheck.evaluate(button => { button.click(); button.click(); });
        await recheck.waitFor();
        assert.equal(recoveryReads, beforeReads + 1, 'repeated clicks admit only one pending GET');
        assert.equal(await dialog.getByRole('alert').count(), 1, 'mismatched identity remains unverified');
        assert.equal(await dialog.getByText('Core 已确认原始会话与管家身份。', { exact: true }).count(), 0);
        assert.equal(await confirm.count(), 0);
        assert.equal((await inspect()).posts.filter(p => p.execute).length, beforeApply + 1, 'rechecking never repeats the POST');
      }
      readbackMode = 'match';
      await recheck.click();
    }
    await dialog.getByText('Core 已确认原始会话与管家身份。', { exact: true }).waitFor();
    releaseWrite?.();
    assert.equal(await dialog.getByRole('alert').count(), 0, 'matching authoritative readback clears the obsolete POST transport alert');
    if (shots && remote && width === 1280) {
      await mkdir(shots, { recursive: true });
      await page.screenshot({ path: join(shots, 'relay-timeout-verified.png'), animations: 'disabled' });
    }
    const after = await inspect();
    assert.equal(after.posts.filter(p => p.execute).length, beforeApply + 1, 'one explicit confirmation, one write');
    assert.equal(after.goals.length, 1);
    await dialog.getByText(`steward-agent-${bindingId}`, { exact: true }).waitFor();
    await dialog.getByText(sessionId, { exact: true }).waitFor();
    await capture('prepared');
    await close.click(); await settings();
    await trigger.click();
    await dialog.getByText('Core 已确认原始会话与管家身份。', { exact: true }).waitFor();
    assert.equal(await confirm.count(), 0, 'reopening reads persisted identity without another apply');
    assert.equal((await inspect()).posts.filter(p => p.execute).length, beforeApply + 1);
    if (remote) assert.ok(paths.filter(p => p.includes('/managed-steward')).every(p => p.startsWith(`/api/hosts/${machine.id}/proxy/`)));
    console.log(JSON.stringify({ width, remote, goal: after.goals[0].id, appliedRequests: beforeApply + 1,
      checked: 'preview/cancel, stale plan, late preview, keyboard, explicit apply, same actor readback, reopen' }));
  }
} finally {
  await browser?.close(); await node?.stop(); await hub.stop();
}
