import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { api, launchBrowser, openUi, startDaemon } from '../harness.mjs';

const cases = [
  { name: 'default executable with an available helper', helper: true },
  { name: 'default executable without a helper' },
  { name: 'configured executable even after the default CLI becomes available', configured: true },
];

for (const { name, helper, configured } of cases) {
  test(`missing Antigravity CLI recovers the same conversation: ${name}`,
    { timeout: 45_000, skip: process.platform === 'win32' }, async () => {
      const root = mkdtempSync(join(tmpdir(), 'workbench-agy-install-'));
      const home = join(root, 'home');
      const workdir = join(root, 'workspace');
      const defaultBin = join(home, '.local', 'bin', 'agy');
      const bin = configured ? join(root, 'agy-fixture') : defaultBin;
      const fakeAgy = fileURLToPath(new URL('../../daemon/test/fixtures/fake-agy.mjs', import.meta.url));
      const fakePi = fileURLToPath(new URL('../../daemon/test/fixtures/fake-pi.mjs', import.meta.url));
      mkdirSync(dirname(defaultBin), { recursive: true });
      const installFixture = path => writeFileSync(
        path, `#!/bin/sh\nexec "${process.execPath}" "${fakeAgy}" "$@"\n`, { mode: 0o700 },
      );
      const agents = [
        ...(helper ? [{ id: 'pi', adapter: 'pi', label: 'pi', command: [process.execPath, fakePi] }] : []),
        ...(configured ? [{ id: 'agy-default', adapter: 'agy', label: 'Default Antigravity', command: ['agy'] }] : []),
        { id: 'agy-local', adapter: 'agy', label: 'Antigravity', command: [configured ? bin : 'agy'] },
      ];
      let hub;
      let browser;
      try {
        hub = await startDaemon({ HOME: home, CODEX_HOME: join(home, '.codex'), PATH: '/usr/bin:/bin' }, { workdir, agents });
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
        if (configured) {
          await page.locator('.agent-install-recovery code').getByText(bin, { exact: true }).waitFor();
          assert.equal(await page.getByRole('link', { name: '安装说明' }).count(), 0);
        }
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
        const stillMissing = configured ? '仍找不到此实例配置的可执行文件。' : '仍然找不到 agy，请检查安装位置和 PATH。';
        await retry.click();
        await page.getByText(stillMissing, { exact: true }).waitFor();
        await fill.click();
        await page.waitForFunction(marker => document.querySelector('textarea:focus')?.value.includes(marker),
          configured ? bin : 'agy --version');
        const input = page.locator('.composer textarea');
        const draft = await input.inputValue();
        const installUrl = /https:\/\/antigravity\.google\/cli\/install\.sh/;
        if (configured) {
          assert.ok(draft.includes(bin));
          assert.doesNotMatch(draft, installUrl);
        } else {
          assert.match(draft, installUrl);
        }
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
          await page.getByRole('button', { name: configured ? '复制恢复指引' : '复制命令', exact: true }).waitFor();
        }
        if (configured) {
          installFixture(defaultBin);
          const found = await (await api(hub, '/api/agents')).json();
          assert.equal(found.find(agent => agent.id === 'agy-default').available, true);
          assert.equal(found.find(agent => agent.id === 'agy-local').available, false);
          await retry.click();
          await page.getByText(stillMissing, { exact: true }).waitFor();
        }
        installFixture(bin);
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
