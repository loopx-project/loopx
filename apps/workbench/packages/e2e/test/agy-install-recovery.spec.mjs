import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { api, launchBrowser, openUi, startDaemon } from '../harness.mjs';

for (const helper of [true, false]) {
  test(`missing Antigravity CLI prepares a safe draft with ${helper ? 'an available agent' : 'no available agent'}`,
    { timeout: 45_000, skip: process.platform === 'win32' }, async () => {
      const root = mkdtempSync(join(tmpdir(), 'workbench-agy-install-'));
      const home = join(root, 'home');
      const workdir = join(root, 'workspace');
      const bin = join(root, 'agy-fixture');
      const fakeAgy = fileURLToPath(new URL('../../daemon/test/fixtures/fake-agy.mjs', import.meta.url));
      mkdirSync(home);
      const agents = [
        ...(helper ? [{ id: 'pi', adapter: 'pi', label: 'pi', command: ['fake-pi'] }] : []),
        { id: 'agy-local', adapter: 'agy', label: 'Antigravity', command: [bin] },
      ];
      let hub;
      let browser;
      try {
        hub = await startDaemon({ HOME: home, CODEX_HOME: join(home, '.codex') }, { workdir, agents });
        browser = await launchBrowser();
        const response = await api(hub, '/api/threads', {
          method: 'POST', body: JSON.stringify({ agent: 'agy-local', cwd: workdir, title: 'Antigravity conversation' }),
        });
        assert.equal(response.status, 201);
        const original = await response.json();
        const page = await browser.newPage();
        await page.addInitScript(() => localStorage.setItem('calli_onboard_dismissed', '1'));
        await openUi(page, hub);
        await page.evaluate(id => { location.hash = `#/thread/${id}`; }, original.id);
        const fill = page.getByRole('button', { name: '填入对话框', exact: true });
        await fill.waitFor();
        let modelCalls = 0;
        page.on('request', request => {
          if (request.url().includes('/api/agents/agy-local/models')) modelCalls++;
        });
        await page.evaluate(async () => {
          window.dispatchEvent(new Event('focus'));
          document.dispatchEvent(new Event('visibilitychange'));
          await new Promise(resolve => requestAnimationFrame(resolve));
        });
        assert.equal(modelCalls, 0);
        assert.equal(await page.locator('.banner[role="alert"]').count(), 0);
        const retry = page.getByRole('button', { name: '重新检测', exact: true });
        await retry.click();
        await page.getByText('仍然找不到 agy，请检查安装位置和 PATH。', { exact: true }).waitFor();
        await fill.click();
        await page.waitForFunction(() => document.querySelector('textarea:focus')?.value.includes('agy --version'));
        const input = page.locator('.composer textarea');
        assert.match(await input.inputValue(), /https:\/\/antigravity\.google\/cli\/install\.sh/);
        const list = async () => (await api(hub, '/api/threads')).json();
        assert.deepEqual((await list()).map(thread => thread.id), [original.id]);
        if (helper) {
          await input.fill('Check the synthetic draft route.');
          await page.getByRole('button', { name: '发送', exact: true }).click();
          await page.waitForFunction(async ({ token, id }) => {
            const response = await fetch('/api/threads', { headers: { Authorization: `Bearer ${token}` } });
            return (await response.json()).some(thread => thread.id !== id && thread.status === 'idle');
          }, { token: hub.token, id: original.id });
          const routed = (await list()).find(thread => thread.id !== original.id);
          assert.equal(routed.agent, 'pi');
          assert.equal(routed.cwd, original.cwd);
        } else {
          assert.equal(await page.getByRole('button', { name: '发送', exact: true }).isDisabled(), true);
          await page.getByRole('button', { name: '复制命令', exact: true }).waitFor();
        }
        writeFileSync(bin, `#!/bin/sh\nexec "${process.execPath}" "${fakeAgy}" "$@"\n`, { mode: 0o700 });
        await retry.click();
        await page.locator(`.thread-row.active[data-thread-id="${original.id}"]`).waitFor();
        await page.locator('.agent-install-recovery').waitFor({ state: 'detached' });
      } finally {
        await browser?.close();
        await hub?.stop();
        rmSync(root, { recursive: true, force: true });
      }
    });
}
