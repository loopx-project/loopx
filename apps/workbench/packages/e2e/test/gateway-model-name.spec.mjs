import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser } from '../harness.mjs';
import { modelGateway } from '../../daemon/test/fixtures/model-gateway.mjs';

test('Claude gateway picker shows each model ID under its display name, and still selects by that ID', { timeout: 120_000 }, async () => {
  // Every provider is a fake: opening or selecting a model must not run real inference.
  const gateway = await modelGateway();
  let daemon, browser;
  try {
    gateway.state.models = [
      { id: 'claude-gpt-5-6-sol', display_name: 'Gateway GPT 5.6' },
      { id: 'relay/claude-gpt-5-6', display_name: 'Gateway GPT 5.6' },
      { id: 'claude-opus-4-8' },
    ];
    // Do not forward credentials or a live gateway inherited from this session.
    const cleanEnv = Object.fromEntries(Object.keys(process.env)
      .filter(name => /^(ANTHROPIC_|CLAUDE_CODE_|CLAUDE_CONFIG_DIR$)/.test(name)).map(name => [name, '']));
    daemon = await startDaemon({ ...cleanEnv, ANTHROPIC_BASE_URL: gateway.url, ANTHROPIC_MODEL: 'claude-gpt-5-6-sol', CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '1' });
    browser = await launchBrowser();
    const shots = process.env.LOOPX_WORKBENCH_MODEL_NAME_SHOTS;
    if (shots) mkdirSync(shots, { recursive: true });
    for (const phone of [false, true]) {
      const context = await browser.newContext({
        viewport: phone ? { width: 390, height: 844 } : { width: 1280, height: 800 },
        isMobile: phone, hasTouch: phone, colorScheme: 'light',
      });
      try {
        const page = await context.newPage();
        page.setDefaultTimeout(10_000);
        await page.addInitScript(({ token }) => {
          localStorage.setItem('calli.token', token);
          localStorage.setItem('calli.locale', 'zh');
        }, { token: daemon.token });
        await openUi(page, daemon);
        if (phone) await page.locator('.composer textarea').tap();
        await page.locator('.composer .context-btn').first().click();
        await page.getByRole('menuitemradio', { name: /^Claude Code/ }).click();
        await page.locator('.model-control-trigger').click();
        if (await page.locator('.effort-model').count()) await page.locator('.effort-model').click();
        const rows = page.locator('.model-control-panel [role="menuitemradio"]');
        await rows.first().waitFor();
        if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, `${phone ? 'phone' : 'desktop'}-models.png`) });
        // Two rows share one display name, and a model without one gains no second line.
        assert.deepEqual(await rows.allInnerTexts(), [
          '默认\n当前是 Gateway GPT 5.6 · claude-gpt-5-6-sol',
          'Gateway GPT 5.6\nclaude-gpt-5-6-sol',
          'Gateway GPT 5.6\nrelay/claude-gpt-5-6',
          'claude-opus-4-8',
        ]);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), 'the picker does not overflow the viewport');
        // Picking a row sends the plain ID, whichever names the row shows.
        const picked = page.waitForResponse(response => response.request().method() === 'PATCH' && new URL(response.url()).pathname === '/api/draft-model-preferences');
        await rows.nth(2).click();
        assert.equal((await (await picked).json()).model, 'relay/claude-gpt-5-6');
        await page.getByRole('button', { name: /^切换模型，当前 Gateway GPT 5\.6/ }).waitFor();
        if (shots) await page.screenshot({ animations: 'disabled', path: join(shots, `${phone ? 'phone' : 'desktop'}-selected.png`) });
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await daemon?.stop(); await gateway.close(); }
});
