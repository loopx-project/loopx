import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, repoRoot } from '../harness.mjs';

const label = '项目 Advisor / SystemOne 实验交接：换机器恢复与继续操作';
const destination = 'https://docs.example.com/docx/handover';

test('document links open externally without file requests; literal URLs and local files still work in every viewport and theme', { timeout: 120_000 }, async () => {
  let daemon, browser;
  try {
    daemon = await startDaemon({}, { agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] });
    const { Store } = await import(join(repoRoot, 'daemon', 'dist', 'store.js'));
    const localFile = join(daemon.workdir, 'handover.md');
    writeFileSync(localFile, '# Local handover\n\nRestore the code first.\n');
    const store = new Store(daemon.dataDir);
    try {
      store.createThread({ id: 'links', agent: 'pi', cwd: daemon.workdir, title: '链接回归', permissionMode: 'auto_edit', model: null, effort: null });
      store.appendEvent('links', 'reply', 'turn.started', { text: '查看交接文档', imported: true });
      store.appendEvent('links', 'reply', 'message.delta', { text: [
        `交接文档：[${label}](${destination})。`,
        '**https://docs.example.com/run/**（进程）',
        'www.docs.example.com/help，继续。',
        `[本地文件：恢复步骤](${localFile})`,
      ].join('\n\n') });
      store.appendEvent('links', 'reply', 'turn.done', { stopReason: 'end_turn', imported: true });
    } finally { store.close(); }
    browser = await launchBrowser();
    for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 }, isMobile: mobile, hasTouch: mobile, colorScheme });
      try {
        await context.addInitScript(() => localStorage.setItem('calli_onboard_dismissed', '1'));
        // External navigation is real, but its response is local and deterministic.
        await context.route('**://docs.example.com/**', route => route.fulfill({ contentType: 'text/html', body: '<p>Document opened</p>' }));
        const page = await context.newPage();
        const fileRequests = [], errors = [];
        page.on('request', request => {
          if (/\/(?:text|image)\?/.test(request.url())) fileRequests.push(new URL(request.url()).searchParams.get('path'));
        });
        page.on('pageerror', error => errors.push(error.message));
        await openUi(page, daemon);
        await page.goto(`${daemon.base}/#/thread/links`);
        const answer = page.locator('.row.assistant .markdown');
        const link = answer.getByRole('link', { name: label, exact: true });
        await link.waitFor();
        assert.equal(await link.textContent(), label);
        assert.equal(await link.getAttribute('href'), destination);
        assert.equal(await link.getAttribute('target'), '_blank');
        assert.equal(await link.getAttribute('role'), null);
        const originalPage = page.url();
        const popupPromise = page.waitForEvent('popup');
        await link.click();
        const popup = await popupPromise;
        await popup.getByText('Document opened', { exact: true }).waitFor();
        assert.equal(popup.url(), destination);
        assert.equal(await popup.evaluate(() => window.opener === null), true);
        await popup.close();
        assert.equal(page.url(), originalPage);
        assert.deepEqual(fileRequests, [], 'an external document never enters the local-file API');
        assert.equal(await page.locator('.file-link-note').count(), 0);
        assert.equal(await answer.locator('strong a').getAttribute('href'), 'https://docs.example.com/run/');
        assert.equal(await answer.getByRole('link', { name: 'www.docs.example.com/help', exact: true }).getAttribute('href'), 'http://www.docs.example.com/help');
        assert.ok((await answer.textContent()).includes('（进程）'));
        assert.ok(!(await answer.textContent()).includes('**'));
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
          mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
          await page.screenshot({ animations: 'disabled', path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `markdown-links-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        }
        await answer.getByRole('button', { name: '本地文件：恢复步骤', exact: true }).click();
        await page.locator('.files-panel').getByText('Restore the code first.', { exact: false }).waitFor();
        assert.ok(fileRequests.includes(localFile), 'local links still open the file viewer');
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  } finally {
    await browser?.close();
    await daemon?.stop();
  }
});

test('embedded iframe host with opt-in LOOPX_WORKBENCH_FRAME_ANCESTORS receives delegated links while default daemon blocks framing', { timeout: 120_000 }, async () => {
  let daemon, defaultDaemon, browser, hostServer;
  try {
    // Serve the embedding host page from a real loopback HTTP origin (no response-header tampering!).
    let hostHtml = '';
    hostServer = createServer((req, res) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(hostHtml);
    });
    await new Promise(r => hostServer.listen(0, '127.0.0.1', r));
    const hostOrigin = `http://127.0.0.1:${hostServer.address().port}`;
    const hostUrl = `${hostOrigin}/panel`;

    // 1. Real daemon configured with explicit opt-in LOOPX_WORKBENCH_FRAME_ANCESTORS.
    daemon = await startDaemon(
      { LOOPX_WORKBENCH_FRAME_ANCESTORS: hostOrigin },
      { agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] },
    );
    const { Store } = await import(join(repoRoot, 'daemon', 'dist', 'store.js'));
    const localFile = join(daemon.workdir, 'handover.md');
    writeFileSync(localFile, '# Local handover\n\nRestore the code first.\n');
    const store = new Store(daemon.dataDir);
    try {
      store.createThread({ id: 'embedded-links', agent: 'pi', cwd: daemon.workdir, title: '内嵌链接回归', permissionMode: 'auto_edit', model: null, effort: null });
      store.appendEvent('embedded-links', 'reply', 'turn.started', { text: '查看交接文档', imported: true });
      store.appendEvent('embedded-links', 'reply', 'message.delta', { text: [
        `交接文档：[${label}](${destination})。`,
        `[本地文件：恢复步骤](${localFile})`,
      ].join('\n\n') });
      store.appendEvent('embedded-links', 'reply', 'turn.done', { stopReason: 'end_turn', imported: true });
    } finally { store.close(); }

    // Verify real headers from the opted-in daemon (no route interception).
    const optedInRes = await fetch(`${daemon.base}/`);
    assert.equal(optedInRes.headers.get('x-frame-options'), null);
    assert.match(optedInRes.headers.get('content-security-policy') ?? '', new RegExp(`frame-ancestors 'self' ${hostOrigin.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`));

    browser = await launchBrowser();
    const daemonOrigin = new URL(daemon.base).origin;
    const frameSrc = `${daemon.base}/#/thread/embedded-links`;
    const renderHostPage = (src, origin) => `<!doctype html>
      <html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body style="margin:0;height:100vh;overflow:hidden">
        <iframe id="wb" src=${JSON.stringify(src)} sandbox="allow-scripts allow-same-origin" style="border:0;width:100%;height:100%"></iframe>
        <script>
          window.__openedLinks = [];
          window.__embedReady = 0;
          const frame = document.getElementById('wb');
          const origin = ${JSON.stringify(origin)};
          function advertise(openLink = true) {
            frame.contentWindow?.postMessage({ type: 'loopx-workbench:host-capabilities', openLink }, origin);
          }
          window.__setHostOpenLink = advertise;
          frame.addEventListener('load', () => advertise(true));
          window.addEventListener('message', (ev) => {
            if (ev.source !== frame.contentWindow || ev.origin !== origin) return;
            if (ev.data && ev.data.type === 'loopx-workbench:embed-ready') {
              window.__embedReady += 1;
              advertise(true);
            } else if (ev.data && ev.data.type === 'loopx-workbench:open-link') {
              window.__openedLinks.push(ev.data.url);
            }
          });
        </script>
      </body></html>`;
    hostHtml = renderHostPage(frameSrc, daemonOrigin);

    for (const mobile of [false, true]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({
        viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 900 },
        isMobile: mobile,
        hasTouch: mobile,
        colorScheme,
      });
      try {
        await context.addInitScript(() => localStorage.setItem('calli_onboard_dismissed', '1'));
        const page = await context.newPage();
        const consoleErrors = [];
        const pageErrors = [];
        page.on('console', msg => {
          if (msg.type() !== 'error') return;
          const text = msg.text();
          // The standalone test daemon runs without LoopX Core; ignore expected 502 probes from optional Core endpoints.
          if (text.includes('502 (Bad Gateway)')) return;
          consoleErrors.push(text);
        });
        page.on('pageerror', error => pageErrors.push(error.message));

        // Seed authentication on the daemon origin, then mount Workbench inside the real embedded host iframe.
        await openUi(page, daemon);
        await page.goto(hostUrl);
        await page.waitForFunction(() => window.__embedReady > 0);
        const frame = page.frameLocator('#wb');

        const answer = frame.locator('.row.assistant .markdown');
        const link = answer.getByRole('link', { name: label, exact: true });
        await link.waitFor();
        const boxBefore = await link.boundingBox();
        assert.ok(boxBefore && boxBefore.width > 0 && boxBefore.height > 0, 'link is visible inside embedded frame');
        await link.click();

        await page.waitForFunction(expected => window.__openedLinks.includes(expected), destination);
        assert.deepEqual(await page.evaluate(() => window.__openedLinks), [destination]);
        const boxAfter = await link.boundingBox();
        assert.equal(boxAfter?.x, boxBefore.x, 'link does not jump horizontally on click');
        if (process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR) {
          mkdirSync(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, { recursive: true });
          await page.screenshot({ animations: 'disabled', path: join(process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR, `embedded-links-${mobile ? 'phone' : 'desktop'}-${colorScheme}.png`) });
        }

        // Local file link stays inside Workbench and never triggers external host open-link.
        await answer.getByRole('button', { name: '本地文件：恢复步骤', exact: true }).click();
        await frame.locator('.files-panel').getByText('Restore the code first.', { exact: false }).waitFor();
        assert.deepEqual(await page.evaluate(() => window.__openedLinks), [destination]);

        // External links inside stopPropagation() containers delegate via capture phase, while
        // custom-handled links marked data-no-embedded-open run their own handler without delegating.
        const dialogLinkUrl = 'https://docs.example.com/dialog-guide';
        const optOutUrl = 'https://docs.example.com/custom-handled';
        const iframeHandle = await page.locator('#wb').elementHandle();
        const childFrame = await iframeHandle.contentFrame();
        await childFrame.evaluate(({ url, optOut }) => {
          const box = document.createElement('div');
          box.id = 'stop-prop-dialog';
          box.addEventListener('click', ev => ev.stopPropagation());
          const a = document.createElement('a');
          a.id = 'dialog-ext-link';
          a.href = url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.textContent = 'Dialog External Guide';
          box.appendChild(a);

          window.__customClickCount = 0;
          const custom = document.createElement('a');
          custom.id = 'custom-opt-out-link';
          custom.href = optOut;
          custom.target = '_blank';
          custom.setAttribute('data-no-embedded-open', '');
          custom.textContent = 'Custom Opt-Out Link';
          custom.addEventListener('click', ev => {
            ev.preventDefault();
            window.__customClickCount += 1;
          });
          box.appendChild(custom);
          document.getElementById('root')?.appendChild(box);
        }, { url: dialogLinkUrl, optOut: optOutUrl });
        await frame.locator('#dialog-ext-link').click();
        await page.waitForFunction(expected => window.__openedLinks.includes(expected), dialogLinkUrl);
        await frame.locator('#custom-opt-out-link').click();
        assert.equal(await childFrame.evaluate(() => window.__customClickCount), 1);
        assert.deepEqual(await page.evaluate(() => window.__openedLinks), [destination, dialogLinkUrl]);

        assert.deepEqual(consoleErrors, []);
        assert.deepEqual(pageErrors, []);

        // Revoking openLink capability stops delegating subsequent clicks and restores native browser behavior.
        await page.evaluate(() => window.__setHostOpenLink(false));
        await page.waitForTimeout(50);
        await frame.locator('#dialog-ext-link').click();
        await page.waitForTimeout(100);
        assert.deepEqual(await page.evaluate(() => window.__openedLinks), [destination, dialogLinkUrl]);
        assert.deepEqual(pageErrors, []);
      } finally { await context.close(); }
    }

    // 2. Negative test: default daemon (WITHOUT LOOPX_WORKBENCH_FRAME_ANCESTORS) must stay fail-closed.
    defaultDaemon = await startDaemon({ LOOPX_WORKBENCH_FRAME_ANCESTORS: '' }, { agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] });
    const defaultRes = await fetch(`${defaultDaemon.base}/`);
    assert.equal(defaultRes.headers.get('x-frame-options'), 'DENY');
    assert.match(defaultRes.headers.get('content-security-policy') ?? '', /frame-ancestors 'none'/);
    hostHtml = renderHostPage(`${defaultDaemon.base}/`, new URL(defaultDaemon.base).origin);
    const negCtx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    try {
      const negPage = await negCtx.newPage();
      await negPage.goto(hostUrl);
      await negPage.waitForTimeout(800);
      assert.equal(await negPage.evaluate(() => window.__embedReady), 0, 'default daemon must block cross-origin framing');
    } finally { await negCtx.close(); }
  } finally {
    await browser?.close();
    await daemon?.stop();
    await defaultDaemon?.stop();
    await new Promise(r => hostServer?.close(() => r()));
  }
});
