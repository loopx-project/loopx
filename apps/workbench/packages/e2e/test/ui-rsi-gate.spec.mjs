import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, openUi, api, launchBrowser, repoRoot } from '../harness.mjs';
import {
  RSI_MATRIX,
  attachRuntimeErrorGuard,
  assertNoHorizontalOverflow,
  assertControlsInViewport,
  assertZeroHorizontalJump,
  assertScrollableMenuLastItemVisible,
} from '../ui-rsi-gate.mjs';

let daemon;
let browser;
let core;
const shotsDir = process.env.LOOPX_WORKBENCH_E2E_SHOTS_DIR;

before(async () => {
  core = createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/status.json') {
      const goals = [{
        id: 'rsi-active-goal',
        display_name: 'RSI active goal',
        goal_objective: 'Keep progress clear without layout jitter.',
        status: 'active_state_agent_todo',
        activation_state: 'active',
      }];
      res.end(JSON.stringify({
        served_at: new Date().toISOString(),
        run_history: { goals },
        attention_queue: {
          items: [{
            goal_id: 'rsi-active-goal',
            status: 'active_state_agent_todo',
            activation_state: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
          }],
        },
      }));
    } else if (url.pathname === '/api/actions') {
      res.end(JSON.stringify({ proposals: [] }));
    } else {
      res.end(JSON.stringify({ ok: true, items: [] }));
    }
  });
  await new Promise((resolve) => core.listen(0, '127.0.0.1', resolve));

  daemon = await startDaemon({
    LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${core.address().port}`,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({
      agents: [{
        id: 'codex',
        adapter: 'codex',
        command: [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-codex.mjs')],
      }],
    }),
  });
  browser = await launchBrowser();
  if (shotsDir) mkdirSync(shotsDir, { recursive: true });
});

after(async () => {
  await browser?.close();
  await daemon?.stop();
  core?.closeAllConnections?.();
  await new Promise((resolve) => (core ? core.close(resolve) : resolve()));
});

async function createThread(title) {
  const response = await api(daemon, '/api/threads', {
    method: 'POST',
    body: JSON.stringify({ agent: 'codex', cwd: daemon.workdir, title, permissionMode: 'full_access' }),
  });
  assert.equal(response.status, 201);
  return response.json();
}

test('UI RSI mechanical gate: Send Message composer stays steady across 390/1280 light/dark and two-state toggles', { timeout: 180000 }, async () => {
  const commands = Array.from({ length: 24 }, (_, i) => ({
    name: `rsi-cmd-${String(i + 1).padStart(2, '0')}`,
    description: `RSI gate command ${i + 1}`,
    kind: 'command',
  }));

  for (const cell of RSI_MATRIX) {
    const thread = await createThread(`RSI Composer ${cell.name}`);
    const context = await browser.newContext({
      viewport: { width: cell.width, height: cell.height },
      isMobile: cell.mobile,
      hasTouch: cell.mobile,
      colorScheme: cell.colorScheme,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const guard = attachRuntimeErrorGuard(page);

    try {
      await page.route('**/api/agents/*/commands*', (route) => route.fulfill({ json: commands }));
      // Seed one completed turn so context usage ring (.usage) and model picker render when expanded.
      const turnRes = await api(daemon, `/api/threads/${thread.id}/turns`, {
        method: 'POST',
        body: JSON.stringify({ text: 'hello' }),
      });
      assert.ok(turnRes.ok);
      let finished = false;
      for (let i = 0; i < 100; i++) {
        const current = await (await api(daemon, `/api/threads/${thread.id}`)).json();
        if (current.status !== 'running') {
          finished = true;
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      assert.equal(finished, true, `${cell.name}: fixture turn did not finish within 10s`);

      await openUi(page, daemon);
      await page.addStyleTag({ content: '*,*::before,*::after{transition:none!important;animation:none!important}' });

      if (cell.mobile) await page.getByRole('button', { name: '打开对话列表', exact: true }).click();
      await page.locator('.sidebar').getByTestId('sidebar-seg-chat').click();
      await page.locator('.sidebar .thread-item', { hasText: thread.title }).click();

      const textarea = page.locator('.composer textarea');
      await textarea.waitFor({ state: 'visible' });
      const plusBtn = '[data-testid="composer-plus-btn"]';
      await page.locator(plusBtn).waitFor({ state: 'visible' });

      // State 1 (collapsed / resting): zero overflow and resting composer controls stay in viewport.
      await assertNoHorizontalOverflow(page, `${cell.name} composer-collapsed`);
      await assertControlsInViewport(
        page,
        [
          { selector: '.composer textarea', label: 'composer-textarea' },
          { selector: plusBtn, label: 'composer-plus' },
        ],
        `${cell.name} composer-collapsed`,
      );

      // State transition: collapsed -> expanded single-line draft (zero horizontal jump is enforced
      // on multiline <-> single-line resize below; collapsed <-> expanded padding alignment is tracked separately).
      await textarea.fill('单行草稿');
      await page.locator('.composer .model-control-trigger').waitFor({ state: 'visible' });
      await page.locator('.composer .usage').waitFor({ state: 'visible' });

      const expandedTargets = [
        { selector: '.composer textarea', label: 'composer-textarea' },
        { selector: plusBtn, label: 'composer-plus' },
        { selector: '.composer .usage', label: 'composer-usage' },
        { selector: '.composer .model-control-trigger', label: 'composer-model' },
      ];
      const barSiblingTargets = [
        { selector: plusBtn, label: 'composer-plus' },
        { selector: '.composer .usage', label: 'composer-usage' },
        { selector: '.composer .model-control-trigger', label: 'composer-model' },
      ];
      await assertNoHorizontalOverflow(page, `${cell.name} composer-expanded-single`);
      await assertControlsInViewport(page, expandedTargets, `${cell.name} composer-expanded-single`);
      await assertControlsInViewport(page, barSiblingTargets, `${cell.name} composer-bar-siblings`, 1, { checkOverlap: true });

      // State transition: single-line draft -> multi-line draft without horizontal jump on bar controls.
      const expandedBarControls = [
        plusBtn,
        '.composer .usage',
        '.composer .model-control-trigger',
      ];
      await assertZeroHorizontalJump(
        page,
        expandedBarControls,
        async () => {
          await textarea.fill('第一行草稿内容\n第二行草稿内容\n第三行草稿内容\n第四行草稿内容');
          await page.waitForFunction(() => (document.querySelector('.composer textarea')?.value.split('\n').length ?? 0) === 4);
        },
        `${cell.name} draft-expand-multiline`,
      );
      await assertNoHorizontalOverflow(page, `${cell.name} composer-expanded-multiline`);
      await assertControlsInViewport(page, expandedTargets, `${cell.name} composer-expanded-multiline`);

      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `rsi-composer-${cell.name}.png`), animations: 'disabled' });
      }

      // Popover toggle 1: model picker open -> fits viewport -> close.
      await page.locator('.model-control-trigger').click();
      const modelPanel = page.locator('.model-control-panel');
      await modelPanel.waitFor({ state: 'visible' });
      await assertNoHorizontalOverflow(page, `${cell.name} model-panel-open`);
      await assertControlsInViewport(
        page,
        [{ selector: '.model-control-panel', label: 'model-control-panel' }],
        `${cell.name} model-panel-open`,
      );
      await page.keyboard.press('Escape');
      await modelPanel.waitFor({ state: 'detached' });

      // Popover toggle 2: composer add menu -> scrollable .command-menu bottom visibility -> close.
      await page.locator(plusBtn).click();
      const addMenu = page.locator('.composer-add-menu');
      await addMenu.waitFor({ state: 'visible' });
      await assertNoHorizontalOverflow(page, `${cell.name} add-menu-open`);
      await assertControlsInViewport(
        page,
        [{ selector: '.composer-add-menu', label: 'composer-add-menu' }],
        `${cell.name} add-menu-open`,
      );
      await addMenu.getByRole('menuitem', { name: /^操作/ }).click();
      const commandMenu = page.locator('.command-menu');
      await commandMenu.waitFor({ state: 'visible' });
      await commandMenu.getByText('/rsi-cmd-24', { exact: false }).waitFor({ state: 'attached' });
      await assertNoHorizontalOverflow(page, `${cell.name} command-menu-open`);
      await assertControlsInViewport(
        page,
        [{ selector: '.command-menu', label: 'command-menu' }],
        `${cell.name} command-menu-open`,
      );
      await assertScrollableMenuLastItemVisible(
        page,
        '.command-menu',
        '[role="option"], [role="menuitem"]',
        `${cell.name} command-menu-bottom`,
        { expectedLastText: '/rsi-cmd-24' },
      );

      // Real-browser negative control (once on phone-light): hiding the actual final DOM option directly
      // or via an opaque-0 ancestor container must fail both exported visibility checks instead of passing
      // or silently falling back to an earlier item.
      if (cell.name === 'phone-light') {
        await page.evaluate(() => {
          const el = [...document.querySelectorAll('.command-menu [role="option"], .command-menu [role="menuitem"]')].at(-1);
          if (el instanceof HTMLElement) el.setAttribute('data-rsi-last-option', 'true');
        });
        for (const hiddenStyle of [
          { prop: 'display', value: 'none' },
          { prop: 'visibility', value: 'hidden' },
          { prop: 'opacity', value: '0' },
        ]) {
          await page.evaluate(({ prop, value }) => {
            const el = document.querySelector('[data-rsi-last-option="true"]');
            if (el instanceof HTMLElement) el.style[prop] = value;
          }, hiddenStyle);
          await assert.rejects(
            () => assertScrollableMenuLastItemVisible(
              page,
              '.command-menu',
              '[role="option"], [role="menuitem"]',
              `${cell.name} command-menu-hidden-negative-${hiddenStyle.prop}`,
              { expectedLastText: '/rsi-cmd-24' },
            ),
            /hidden by computed style|degenerate/,
          );
          if (hiddenStyle.prop === 'opacity') {
            await assert.rejects(
              () => assertControlsInViewport(
                page,
                [{ selector: '[data-rsi-last-option="true"]', label: 'command-menu-last-option' }],
                `${cell.name} command-menu-last-opacity-negative`,
              ),
              /hidden by computed style/,
            );
          }
          await page.evaluate(({ prop }) => {
            const el = document.querySelector('[data-rsi-last-option="true"]');
            if (el instanceof HTMLElement) el.style[prop] = '';
          }, hiddenStyle);
        }

        // Ancestor opacity: 0 negative control: keep the button's own opacity at 1 while its container is 0.
        await page.evaluate(() => {
          const menu = document.querySelector('.command-menu');
          const ancestor = menu?.parentElement && menu.parentElement !== document.body && menu.parentElement !== document.documentElement
            ? menu.parentElement
            : menu;
          if (ancestor instanceof HTMLElement) {
            ancestor.setAttribute('data-rsi-opacity-ancestor', 'true');
            ancestor.style.opacity = '0';
          }
        });
        await assert.rejects(
          () => assertControlsInViewport(
            page,
            [{ selector: '[data-rsi-last-option="true"]', label: 'command-menu-last-option' }],
            `${cell.name} command-menu-ancestor-opacity-negative`,
          ),
          /hidden by computed style/,
        );
        await assert.rejects(
          () => assertScrollableMenuLastItemVisible(
            page,
            '.command-menu',
            '[role="option"], [role="menuitem"]',
            `${cell.name} command-menu-ancestor-opacity-last-negative`,
            { expectedLastText: '/rsi-cmd-24' },
          ),
          /hidden by computed style/,
        );
        await page.evaluate(() => {
          const ancestor = document.querySelector('[data-rsi-opacity-ancestor="true"]');
          if (ancestor instanceof HTMLElement) {
            ancestor.style.opacity = '';
            ancestor.removeAttribute('data-rsi-opacity-ancestor');
          }
        });

        // Restoring ancestor opacity passes both checks cleanly, while mismatched text is still rejected.
        await assertControlsInViewport(
          page,
          [{ selector: '[data-rsi-last-option="true"]', label: 'command-menu-last-option' }],
          `${cell.name} command-menu-last-restored`,
        );
        await assertScrollableMenuLastItemVisible(
          page,
          '.command-menu',
          '[role="option"], [role="menuitem"]',
          `${cell.name} command-menu-restored`,
          { expectedLastText: '/rsi-cmd-24' },
        );
        await assert.rejects(
          () => assertScrollableMenuLastItemVisible(
            page,
            '.command-menu',
            '[role="option"], [role="menuitem"]',
            `${cell.name} command-menu-text-mismatch-negative`,
            { expectedLastText: '/rsi-cmd-99' },
          ),
          /\/rsi-cmd-99/,
        );
        await page.evaluate(() => {
          document.querySelector('[data-rsi-last-option="true"]')?.removeAttribute('data-rsi-last-option');
        });
      }

      await page.keyboard.press('Escape');
      await commandMenu.waitFor({ state: 'detached' });

      // State transition: multi-line -> single-line collapse keeps bar controls horizontally steady.
      await assertZeroHorizontalJump(
        page,
        expandedBarControls,
        async () => {
          await textarea.fill('单行草稿');
          await page.waitForFunction(() => document.querySelector('.composer textarea')?.value === '单行草稿');
        },
        `${cell.name} draft-collapse-to-single`,
      );

      // State transition: expanded -> resting empty composer stays overflow-free and inside viewport.
      await textarea.fill('');
      await page.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur());
      await page.waitForFunction(() => document.querySelector('.composer textarea')?.value === '');
      await assertNoHorizontalOverflow(page, `${cell.name} composer-recollapsed`);
      await assertControlsInViewport(
        page,
        [
          { selector: '.composer textarea', label: 'composer-textarea' },
          { selector: plusBtn, label: 'composer-plus' },
        ],
        `${cell.name} composer-recollapsed`,
      );

      guard.assertClean(`${cell.name} composer-gate`);
    } finally {
      guard.detach();
      await context.close();
    }
  }
});

test('UI RSI mechanical gate: Watch Progress sidebar drawer and Loop/Chat tabs stay steady across 390/1280 light/dark', { timeout: 180000 }, async () => {
  const thread = await createThread('RSI Progress Thread');

  for (const cell of RSI_MATRIX) {
    const context = await browser.newContext({
      viewport: { width: cell.width, height: cell.height },
      isMobile: cell.mobile,
      hasTouch: cell.mobile,
      colorScheme: cell.colorScheme,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const guard = attachRuntimeErrorGuard(page);

    try {
      await openUi(page, daemon);
      await page.addStyleTag({ content: '*,*::before,*::after{transition:none!important;animation:none!important}' });

      if (cell.mobile) {
        const openDrawer = page.getByRole('button', { name: '打开对话列表', exact: true });
        await openDrawer.waitFor({ state: 'visible' });
        await assertNoHorizontalOverflow(page, `${cell.name} sidebar-closed`);
        await assertControlsInViewport(
          page,
          [{ selector: '.topbar', label: 'topbar' }],
          `${cell.name} sidebar-closed`,
        );
        await openDrawer.click();
        await page.locator('.app.drawer-open').waitFor({ state: 'visible' });
        await page.locator('.sidebar-inner').waitFor({ state: 'visible' });
      }

      const loopTab = page.locator('.sidebar').getByTestId('sidebar-seg-loop');
      const chatTab = page.locator('.sidebar').getByTestId('sidebar-seg-chat');
      await loopTab.waitFor({ state: 'visible' });
      await chatTab.waitFor({ state: 'visible' });

      const sidebarControls = [
        { selector: '[data-testid="sidebar-seg-loop"]', label: 'sidebar-seg-loop' },
        { selector: '[data-testid="sidebar-seg-chat"]', label: 'sidebar-seg-chat' },
      ];
      await assertNoHorizontalOverflow(page, `${cell.name} sidebar-loop-tab`);
      await assertControlsInViewport(page, sidebarControls, `${cell.name} sidebar-loop-tab`, 1, { checkOverlap: true });

      // Switch Loop -> Chat -> Loop without horizontal shift on the segmented controls.
      await assertZeroHorizontalJump(
        page,
        ['[data-testid="sidebar-seg-loop"]', '[data-testid="sidebar-seg-chat"]'],
        async () => {
          await chatTab.click();
          await page.locator('.sidebar .thread-item', { hasText: thread.title }).waitFor({ state: 'visible' });
        },
        `${cell.name} switch-loop-to-chat`,
      );
      await assertNoHorizontalOverflow(page, `${cell.name} sidebar-chat-tab`);

      if (shotsDir) {
        await page.screenshot({ path: join(shotsDir, `rsi-sidebar-${cell.name}.png`), animations: 'disabled' });
      }

      await assertZeroHorizontalJump(
        page,
        ['[data-testid="sidebar-seg-loop"]', '[data-testid="sidebar-seg-chat"]'],
        async () => {
          await loopTab.click();
        },
        `${cell.name} switch-chat-to-loop`,
      );
      await assertNoHorizontalOverflow(page, `${cell.name} sidebar-back-to-loop`);

      if (cell.mobile) {
        // Dismiss mobile drawer via real navigation and assert `.drawer-open` clears cleanly.
        await chatTab.click();
        await page.locator('.sidebar .thread-item', { hasText: thread.title }).click();
        await page.locator('.app.drawer-open').waitFor({ state: 'detached' });
        await assertNoHorizontalOverflow(page, `${cell.name} sidebar-reclosed`);
        await assertControlsInViewport(
          page,
          [{ selector: '.topbar', label: 'topbar' }],
          `${cell.name} sidebar-reclosed`,
        );
      }

      guard.assertClean(`${cell.name} watch-progress-gate`);
    } finally {
      guard.detach();
      await context.close();
    }
  }
});
