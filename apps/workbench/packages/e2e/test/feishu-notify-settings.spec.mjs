/**
 * End-to-end verification for Feishu notification optimization (Track B Web):
 * - Consolidated 2-page Settings architecture ("通知" & "飞书集成") + 100% legacy route redirects
 * - Core steward auto-notifications toggle, monitor/report preview -> confirm, and 409/400 failure readback
 * - Push presets ("安静管家（推荐）" / "全量实时" / "仅网页"), Quiet Hours compatibility, Held viewer, Feishu dedup note
 * - StewardOverview bridge strip displaying steward auto-notify state and deep-linking to settings
 * - Dual viewport (390x844 mobile & 1280x800 desktop) x light/dark themes, >=12px typography, zero overflow
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi } from '../harness.mjs';

const PLAN_ID = 'b'.repeat(64);
const BINDING_ID = 'a1b2c3d4e5f6a1b2c3d4e5f6';
const shotDir = process.env.FEISHU_NOTIFY_SHOT_DIR || '';

function startMockCore() {
  const state = {
    revision: 5,
    ownerEnabled: false,
    ownerRevision: 1,
    ownerFailRoute: false,
    ownerPosts: 0,
    monitorEnabled: true,
    monitorCadence: 60,
    monitorPosts: 0,
    reportEnabled: true,
    reportConfigured: true,
    reportPending409: false,
    reportPosts: 0,
    reportSchedule: {
      schema_version: 'periodic_report_schedule_v0',
      schedule_id: 'steward-report',
      timezone: 'Asia/Shanghai',
      rrule: 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0',
    },
  };

  const privatePayload = () => ({
    ok: true,
    revision: state.revision,
    app_steward_binding_id: BINDING_ID,
    connections: [
      {
        binding_id: BINDING_ID,
        app_ref: 'demo-steward-bot',
        context_kind: 'steward',
        project_ref: 'proj-demo',
        project_title: 'Demo Workspace',
        context_available: true,
        executor_endpoint_id: 'codex',
        grant: 'portfolio_read',
        audience: 'owner',
        group_count: 0,
        goal_count: 2,
        goal_scope: 'all_registered',
        listener_status: 'listening',
        pending_count: 0,
        recovery_count: 0,
        owner_attention: {
          available: true,
          enabled: state.ownerEnabled,
          revision: state.ownerRevision,
          last_checked_at: Math.floor(Date.now() / 1000) - 10,
          error_code: null,
          route_ready: !state.ownerFailRoute,
          pending_count: state.ownerEnabled ? 1 : 0,
          unconfirmed_count: 0,
          failed_count: 0,
          source_coverage: { goal_count: 2, read_goal_count: 2, unavailable_goal_count: 0 },
          source_failures: [],
        },
        managed_steward: {
          available: true,
          prepared: true,
          scheduling_enabled: state.monitorEnabled,
          execution_available: true,
          goal_active: true,
          goal_id: 'steward-demo',
          agent_id: 'steward',
          monitor: {
            todo_id: 'todo_mon_1',
            status: state.monitorEnabled ? 'open' : 'paused',
            cadence_minutes: state.monitorCadence,
            next_due_at: '2026-12-09T02:00:00Z',
            last_checked_at: '2026-12-08T08:00:00Z',
          },
          report: {
            available: true,
            configured: state.reportConfigured,
            enabled: state.reportEnabled,
            schedule: state.reportSchedule,
            next_due_at: '2026-12-09T01:00:00Z',
            delivery_status: 'delivered',
          },
        },
      },
    ],
    stop_recoveries: [],
  });

  const server = createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    res.setHeader('Content-Type', 'application/json');
    let raw = '';
    req.on('data', (chunk) => {
      raw += chunk;
    });
    req.on('end', () => {
      const body = raw ? JSON.parse(raw) : {};
      if (url.pathname === '/status.json') {
        res.end(
          JSON.stringify({
            ok: true,
            served_at: '2026-12-08T08:00:00Z',
            run_history: {
              goals: [
                { id: 'demo-release', display_name: 'Release Checklist', activation_state: 'active', status: 'running' },
                { id: 'demo-docs', display_name: 'Docs Refresh', activation_state: 'active', status: 'running' },
              ],
            },
            goal_channel_notification_projection: {
              goals: [
                {
                  goal_id: 'demo-release',
                  configured: true,
                  enabled: true,
                  human_gate_auto_notify_enabled: true,
                  blocked_notice_auto_notify_enabled: false,
                  target_ref: 'release-group',
                  receipt_count: 4,
                  last_notified_at: '2026-12-08T07:30:00Z',
                },
              ],
            },
            attention_queue: { items: [] },
          }),
        );
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations' && req.method === 'GET') {
        res.end(JSON.stringify(privatePayload()));
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations/owner-notifications' && req.method === 'POST') {
        state.ownerPosts += 1;
        if (state.ownerFailRoute) {
          res.statusCode = 400;
          res.end(
            JSON.stringify({
              ok: false,
              error: 'Notification settings could not be changed. Refresh the connection and verify the original private Chat.',
            }),
          );
          return;
        }
        state.ownerEnabled = body.enabled === true;
        state.ownerRevision += 1;
        res.end(JSON.stringify(privatePayload()));
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations/managed-steward/monitor' && req.method === 'POST') {
        state.monitorPosts += 1;
        if (body.execute === false) {
          res.end(JSON.stringify({ ok: true, applied: false, plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: PLAN_ID } }));
          return;
        }
        state.monitorEnabled = body.operation === 'enable';
        if (typeof body.cadence_minutes === 'number') state.monitorCadence = body.cadence_minutes;
        res.end(JSON.stringify({ ok: true, applied: true, plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: PLAN_ID } }));
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations/managed-steward/report' && req.method === 'POST') {
        state.reportPosts += 1;
        if (state.reportPending409) {
          res.statusCode = 409;
          res.end(
            JSON.stringify({
              ok: false,
              error_code: 'managed_steward_report_pending',
              error: 'The frozen report still awaits verified delivery; finish it before changing its schedule.',
            }),
          );
          return;
        }
        if (body.execute === false) {
          res.end(JSON.stringify({ ok: true, applied: false, plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: PLAN_ID } }));
          return;
        }
        if (body.operation === 'pause') state.reportEnabled = false;
        if (body.operation === 'cancel') {
          state.reportEnabled = false;
          state.reportConfigured = false;
        }
        if (body.operation === 'enable') {
          state.reportEnabled = true;
          state.reportConfigured = true;
          if (body.schedule) state.reportSchedule = body.schedule;
        }
        res.end(JSON.stringify({ ok: true, applied: true, plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: PLAN_ID } }));
        return;
      }
      if (url.pathname === '/api/chat/lark/connections') {
        res.end(JSON.stringify({ ok: true, connections: [] }));
        return;
      }
      if (url.pathname === '/api/chat/goal-channel/targets') {
        res.end(JSON.stringify({ ok: true, targets: [{ target_name: 'release-group' }] }));
        return;
      }
      if (url.pathname === '/api/chat/lark/apps') {
        res.end(JSON.stringify({ ok: true, apps: [{ app_ref: 'demo-steward-bot', label: 'Demo Steward', brand: 'feishu', active: true, ready: true }] }));
        return;
      }
      if (url.pathname === '/api/chat/projects') {
        res.end(JSON.stringify({ ok: true, projects: [{ project_ref: 'proj-demo', title: 'Demo Workspace', grant: 'workspace_write' }] }));
        return;
      }
      if (url.pathname === '/api/chat/capabilities') {
        res.end(JSON.stringify({ ok: true, adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true }], lark_cli: { available: true } }));
        return;
      }
      res.statusCode = 404;
      res.end(JSON.stringify({ ok: false, error: 'not_found' }));
    });
  });

  return { server, state };
}

test('Notifications & Feishu Integrations settings work across 390x844 and 1280x800 in light and dark themes', async () => {
  const { server: coreServer, state } = startMockCore();
  await new Promise((resolve) => coreServer.listen(0, '127.0.0.1', resolve));
  const corePort = coreServer.address().port;
  const daemon = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${corePort}` });
  const browser = await launchBrowser();
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  try {
    for (const mobile of [false, true]) {
      for (const theme of ['light', 'dark']) {
        const viewport = mobile ? { width: 390, height: 844 } : { width: 1280, height: 800 };
        const context = await browser.newContext({
          viewport,
          isMobile: mobile,
          hasTouch: mobile,
          colorScheme: theme,
        });
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        const errors = [];
        page.on('pageerror', (e) => errors.push(e.message));

        await openUi(page, daemon);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });

        // 1. Settings index shows consolidated 2 entries ("通知" & "飞书集成") and NOT the 4 old fragmented entries
        await page.evaluate(() => {
          location.hash = '#/settings';
        });
        await page.locator('.settings-nav').waitFor();
        const navLabels = await page.locator('.settings-nav-row').allInnerTexts();
        assert.ok(navLabels.includes('通知'), `expected 通知 in ${JSON.stringify(navLabels)}`);
        assert.ok(navLabels.includes('飞书集成'), `expected 飞书集成 in ${JSON.stringify(navLabels)}`);
        assert.ok(!navLabels.includes('Goal 通知'));
        assert.ok(!navLabels.includes('飞书桥接'));
        if (shotDir && mobile && theme === 'light') {
          await page.screenshot({ path: join(shotDir, 'after-index-mobile-light.png'), animations: 'disabled' });
        }

        // 2. Legacy routes redirect and highlight the right section
        await page.evaluate(() => {
          location.hash = '#/settings/loopx-notify';
        });
        await page.locator('[data-settings-group="goals"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/goals');

        await page.evaluate(() => {
          location.hash = '#/settings/push';
        });
        await page.locator('[data-settings-group="push"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/push');

        // 3. Notifications page: toggle Core steward auto notifications, verify readback & preset application
        await page.evaluate(() => {
          location.hash = '#/settings/notifications';
        });
        await page.locator('[data-settings-group="steward"]').waitFor();
        await page.locator('[data-settings-group="goals"]').getByText('Release Checklist').waitFor();
        const ownerSwitch = page.getByRole('switch', { name: 'Demo Workspace · 管家飞书自动提醒', exact: true });
        await ownerSwitch.waitFor();

        // Check typography >= 12px and zero horizontal overflow on Notifications
        const notifyLayout = await page.evaluate(() => {
          const detail = document.querySelector('.settings-detail');
          const minFont = detail
            ? Math.min(
                ...Array.from(detail.querySelectorAll('*'))
                  .filter((el) => el.childNodes.length && el.textContent?.trim() && getComputedStyle(el).display !== 'none')
                  .map((el) => Number.parseFloat(getComputedStyle(el).fontSize))
                  .filter((n) => Number.isFinite(n) && n > 0),
              )
            : 16;
          return { minFont, overflow: document.documentElement.scrollWidth - window.innerWidth };
        });
        assert.ok(notifyLayout.minFont >= 12, `expected font-size >= 12px, got ${notifyLayout.minFont}`);
        assert.ok(notifyLayout.overflow <= 1, `expected no horizontal overflow, got ${notifyLayout.overflow}`);

        if (shotDir) {
          await page.screenshot({
            path: join(shotDir, `after-notifications-${mobile ? 'mobile' : 'desktop'}-${theme}.png`),
            animations: 'disabled',
          });
        }

        // Run interactive mutations on desktop-light to exercise every write path once cleanly
        if (!mobile && theme === 'light') {
          // 3a. Failure path first: route missing -> 400 -> keeps switch off, shows route guide, no retry
          state.ownerFailRoute = true;
          const postsBeforeFail = state.ownerPosts;
          await ownerSwitch.click();
          await page.locator('[data-settings-group="steward"] [role="alert"]').waitFor();
          assert.equal(state.ownerPosts, postsBeforeFail + 1, 'no automatic retry on owner-notifications failure');
          assert.equal(await ownerSwitch.getAttribute('aria-checked'), 'false');

          // 3b. Success path: enable steward auto notifications -> readback confirms checked
          state.ownerFailRoute = false;
          await ownerSwitch.click();
          await page.waitForFunction(
            () =>
              document
                .querySelector('[data-settings-group="steward"] button[role="switch"]')
                ?.getAttribute('aria-checked') === 'true',
          );

          // 3c. Periodic monitor preview -> confirm (pause monitor)
          const pauseMonBtn = page.locator('[data-settings-group="steward"]').getByRole('button', { name: '暂停巡检', exact: true });
          await pauseMonBtn.click();
          const monConfirm = page.locator('[data-testid="steward-monitor-confirm"]');
          await monConfirm.waitFor();
          await monConfirm.getByRole('button', { name: '确认执行', exact: true }).click();
          await monConfirm.waitFor({ state: 'detached' });
          assert.equal(state.monitorEnabled, false);

          // 3d. Periodic report 409 managed_steward_report_pending surfaces clear alert without retrying
          state.reportPending409 = true;
          const repPostsBefore = state.reportPosts;
          await page.locator('[data-settings-group="steward"]').getByRole('button', { name: '暂停汇报', exact: true }).click();
          await page
            .locator('[data-settings-group="steward"] [role="alert"]')
            .filter({ hasText: '本期汇报已冻结' })
            .waitFor();
          assert.equal(state.reportPosts, repPostsBefore + 1);
          state.reportPending409 = false;

          // 3e. Push preset ("安静管家（推荐）") + quiet hours save against real Daemon (graceful compatibility!)
          const pushRegion = page.getByRole('region', { name: '推送', exact: true });
          await pushRegion.locator('[data-push-preset="quiet_steward"]').click();
          assert.equal(await pushRegion.getByRole('switch', { name: '免打扰时段', exact: true }).getAttribute('aria-checked'), 'true');
          await pushRegion.getByRole('button', { name: '保存', exact: true }).click();
          await pushRegion.getByRole('status').filter({ hasText: '已保存' }).waitFor();
          await pushRegion.locator('[data-testid="push-quiet-hours-notice"]').waitFor();
          // Held section stays silently hidden on real Daemon without held field
          assert.equal(await page.locator('[data-testid="push-held-section"]').count(), 0);

          // 3f. Upgraded Daemon response with Held Pushes & Feishu chat enabled shows 1-line dedup + Held viewer
          await page.route('**/api/feishu/settings', (route) =>
            route.fulfill({
              status: 200,
              contentType: 'application/json',
              body: JSON.stringify({ enabled: true, agent: 'pi', cwd: daemon.workdir, owner: 'ou_owner', echoWeb: false }),
            }),
          );
          await page.route('**/api/push/status*', (route) =>
            route.fulfill({
              status: 200,
              contentType: 'application/json',
              body: JSON.stringify({
                cli: true,
                botReady: true,
                recipient: 'ou_owner',
                reason: null,
                records: [],
                dropped: 0,
                heldCount: 1,
                held: [
                  {
                    key: 'held-demo-1',
                    at: '2026-12-08T15:30:00Z',
                    kind: 'notice',
                    title: 'Nightly digest held',
                    reason: 'quiet_hours',
                  },
                ],
              }),
            }),
          );
          await page.evaluate(() => {
            location.hash = '#/settings/general';
          });
          await page.getByRole('region', { name: '常规', exact: true }).waitFor();
          await page.evaluate(() => {
            location.hash = '#/settings/notifications/push';
          });
          await page.locator('[data-testid="push-feishu-dedup-note"]').waitFor();
          await page.locator('[data-testid="push-held-section"]').waitFor();
          await page.locator('[data-testid="push-held-section"] button').click();
          await page.locator('.push-held-records').getByText('Nightly digest held').waitFor();
          await page.locator('[data-settings-group="push"]').scrollIntoViewIfNeeded();
          await page.evaluate(() => {
            document.querySelector('[data-settings-group="push"]')?.scrollIntoView({ block: 'start' });
          });
          if (shotDir) {
            await page.screenshot({
              path: join(shotDir, 'after-push-desktop-light.png'),
              animations: 'disabled',
            });
          }
          await page.unroute('**/api/feishu/settings');
          await page.unroute('**/api/push/status*');
        }

        // 4. Legacy Feishu routes & consolidated Feishu Integrations page
        await page.evaluate(() => {
          location.hash = '#/settings/loopx-lark-bridge';
        });
        await page.locator('[data-settings-group="bridge"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/feishu-integrations/bridge');
        await page.locator('[data-settings-group="bridge"] .loopx-bridge-row').waitFor();
        await page.locator('[data-settings-group="bot"] .feishu-setup, [data-settings-group="bot"] .personal-switch').first().waitFor();

        if (shotDir) {
          await page.screenshot({
            path: join(shotDir, `after-feishu-integrations-${mobile ? 'mobile' : 'desktop'}-${theme}.png`),
            animations: 'disabled',
          });
        }

        // Legacy `#/settings/feishu` redirects to bot group
        await page.evaluate(() => {
          location.hash = '#/settings/feishu';
        });
        await page.locator('[data-settings-group="bot"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/feishu-integrations/bot');

        // Direct entry to `assistant/lark` personal signal capture works and Back returns to feishu-integrations
        await page.locator('[data-testid="feishu-signals-entry"]').getByRole('button', { name: '管理信号采集', exact: true }).click();
        await page.waitForFunction(() => location.hash === '#/settings/assistant/lark');
        await page.locator('.settings-topbar').getByRole('button', { name: '返回', exact: true }).click();
        await page.waitForFunction(() => location.hash === '#/settings/feishu-integrations');

        // 5. Mobile legacy `#/settings/push` draft guard & save check (390x844 light)
        if (mobile && theme === 'light') {
          await page.evaluate(() => {
            location.hash = '#/settings/push';
          });
          const push = page.getByRole('region', { name: '推送', exact: true });
          const failToggle = push.getByRole('switch', { name: '一轮失败', exact: true });
          await failToggle.waitFor();
          const beforeChecked = await failToggle.getAttribute('aria-checked');
          await failToggle.click();
          await page.locator('.settings-topbar').getByRole('button', { name: '返回', exact: true }).click();
          const warning = page.getByRole('dialog', { name: '保留这次修改？', exact: true });
          await warning.getByRole('button', { name: '取消', exact: true }).click();
          assert.notEqual(await failToggle.getAttribute('aria-checked'), beforeChecked);
          await push.getByRole('button', { name: '保存', exact: true }).click();
          await push.getByRole('status').filter({ hasText: '已保存' }).waitFor();
        }

        // 6. Steward overview bridge strip displays synced steward auto-notify state and clicks through to notifications/steward
        if (!mobile && theme === 'dark') {
          await page.evaluate(() => {
            location.hash = '#/steward';
          });
          const board = page.locator('[data-testid="steward-board"]');
          if ((await board.count()) === 0) {
            const entry = page.locator('[data-testid="steward-board-entry"]');
            await entry.waitFor({ timeout: 10000 });
            await entry.click();
          }
          await board.waitFor({ timeout: 10000 });
          const ledgerTab = board.locator('[data-board-jump="ledger_monitors"]');
          if (await ledgerTab.count()) await ledgerTab.click();
          const notifyBtn = page.locator('[data-testid="steward-bridge-owner-notify"]');
          await notifyBtn.waitFor({ timeout: 10000 });
          assert.ok((await notifyBtn.innerText()).includes('管家自动提醒：已开'));
          await notifyBtn.click();
          await page.locator('[data-settings-group="steward"].is-focused').waitFor();
          assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/steward');
        }

        assert.deepEqual(errors, []);
        await context.close();
      }
    }
  } finally {
    await browser.close();
    await daemon.stop();
    coreServer.close();
  }
});
