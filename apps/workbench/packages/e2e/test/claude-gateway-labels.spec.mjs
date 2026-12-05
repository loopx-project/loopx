import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { startDaemon, api, launchBrowser, repoRoot } from '../harness.mjs';
import { modelGateway } from '../../daemon/test/fixtures/model-gateway.mjs';

let gateway, configDir, daemon, browser;
before(async () => {
  gateway = await modelGateway();
  gateway.state.models = [
    { id: 'bridge/GLM-5.4', display_name: 'GLM-5.4' },
    { id: 'code/GLM-5.4', display_name: 'GLM-5.4' },
    { id: 'relay/opensource/deepseek-flash', display_name: 'DeepSeek Flash' },
    { id: 'auto/GLM-5.4', display_name: 'GLM-5.4' },
  ];
  configDir = mkdtempSync(join(tmpdir(), 'loochat-gateway-labels-e2e-'));
  writeFileSync(join(configDir, 'settings.json'), JSON.stringify({
    env: { ANTHROPIC_BASE_URL: gateway.url, CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '1' },
    model: 'bridge/GLM-5.4',
  }));
  daemon = await startDaemon({ LOOCHAT_AGENTS_JSON: JSON.stringify({ agents: [{
    id: 'claude', adapter: 'claude', label: 'Claude Gateway',
    command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-acp.mjs')],
    env: { CLAUDE_CONFIG_DIR: configDir },
  }] }) });
  console.log(`Gateway label test daemon PID: ${daemon.pid}`);
  browser = await launchBrowser();
});
after(async () => {
  await browser?.close();
  await daemon?.stop();
  await gateway?.close();
  if (configDir) rmSync(configDir, { recursive: true, force: true });
});

for (const mobile of [false, true]) for (const theme of ['light', 'dark']) {
  test(`gateway model sources remain distinct, ${mobile ? 'phone' : 'desktop'} ${theme}`, async () => {
    const saved = await api(daemon, '/api/draft-model-preferences', { method: 'PATCH',
      body: JSON.stringify({ agent: 'claude', model: 'bridge/GLM-5.4', effort: 'low' }) });
    assert.equal(saved.status, 200);
    const context = await browser.newContext({ viewport: mobile ? { width: 390, height: 844 } : { width: 1400, height: 900 },
      isMobile: mobile, hasTouch: mobile, colorScheme: theme });
    try {
      await context.addInitScript(({ token, theme }) => {
        localStorage.setItem('calli.token', token);
        localStorage.setItem('calli_onboard_dismissed', '1');
        localStorage.setItem('calli.theme', theme);
      }, { token: daemon.token, theme });
      const page = await context.newPage();
      page.setDefaultTimeout(10000);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.goto(daemon.base);
      const trigger = page.locator('.model-control-trigger');
      await trigger.filter({ has: page.locator('.model-trigger-gauge') }).waitFor();
      await page.waitForFunction(() => document.querySelector('.model-control-trigger')?.getAttribute('aria-label')?.includes('bridge / GLM-5.4'));
      await trigger.click();
      await page.getByRole('button', { name: /切换模型/ }).click();
      const panel = page.locator('.model-control-panel');
      assert.deepEqual(await panel.locator('.pop-item-label').allTextContents(), [
        '默认', 'bridge / GLM-5.4', 'code / GLM-5.4', 'relay / DeepSeek Flash',
      ]);
      if (process.env.LOOCHAT_E2E_SHOTS_DIR) {
        mkdirSync(process.env.LOOCHAT_E2E_SHOTS_DIR, { recursive: true });
        await page.screenshot({ path: join(process.env.LOOCHAT_E2E_SHOTS_DIR, `gateway-labels-${mobile ? 'phone' : 'desktop'}-${theme}.png`) });
      }
      await page.getByRole('menuitemradio', { name: 'code / GLM-5.4', exact: true }).click();
      await page.waitForFunction(() => document.querySelector('.model-control-trigger')?.getAttribute('aria-label')?.includes('code / GLM-5.4'));
      const preferences = await (await api(daemon, '/api/draft-model-preferences')).json();
      assert.equal(preferences.claude.model, 'code/GLM-5.4', 'selection persists the original routing ID, not the label');
      const models = await (await api(daemon, '/api/agents/claude/models')).json();
      assert.deepEqual(models.map(m => m.id), ['bridge/GLM-5.4', 'code/GLM-5.4', 'relay/opensource/deepseek-flash']);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });
}
