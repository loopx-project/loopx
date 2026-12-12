/**
 * End-to-end verification for the consolidated notification and Feishu settings pages:
 * - Two settings entries ("通知" and "飞书集成"); every legacy route lands on its section
 * - Core steward auto-notifications, periodic monitor and periodic report: preview -> confirm, readback,
 *   a refused write, and a cancel whose run has not confirmed it stopped
 * - Local session push: presets, quiet hours on a Daemon without and with them, Save and Send a test
 *   on the one without, the held list, recent records
 * - StewardOverview bridge strip state and its deep link
 * - 390x844 and 1280x800, light and dark; >=12px type, no horizontal overflow, no scroll container inside a group
 *
 * The Workbench Daemon is the real one from this checkout. Core is a mock that answers like Core does.
 * A push reaches a stand-in Lark CLI and its log, never a real chat.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { startDaemon, launchBrowser, openUi, api } from '../harness.mjs';

const PLAN_ID = 'b'.repeat(64);
const BINDING_ID = 'a1b2c3d4e5f6a1b2c3d4e5f6';
const PORTFOLIO_PRESET = 'steward-portfolio-watch';
const shotDir = process.env.FEISHU_NOTIFY_SHOT_DIR || '';

/** What Core says when it refuses a notification change. Every refusal is this one 400, with no error code. */
const REFUSED_MESSAGE =
  'Notification settings could not be changed. Refresh the connection and verify the original private Chat.';

function startMockCore() {
  const state = {
    revision: 5,
    privateReads: 0,
    ownerEnabled: false,
    ownerRevision: 1,
    ownerRefused: false,
    ownerPosts: 0,
    /** 'ready' | 'unprepared' | 'none': what Core has by way of steward bindings. */
    steward: 'ready',
    monitorEnabled: true,
    monitorCadence: 120,
    monitorPosts: 0,
    reportEnabled: true,
    reportConfigured: true,
    reportPending409: false,
    reportStopUnconfirmed: false,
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
    app_steward_binding_id: state.steward === 'none' ? null : BINDING_ID,
    connections:
      state.steward === 'none'
        ? []
        : [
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
                pending_count: state.ownerEnabled ? 1 : 0,
                unconfirmed_count: 0,
                failed_count: 0,
                source_coverage: { goal_count: 2, read_goal_count: 2, unavailable_goal_count: 0 },
                source_failures: [],
              },
              managed_steward: {
                available: true,
                prepared: state.steward === 'ready',
                scheduling_enabled: state.monitorEnabled,
                execution_available: true,
                goal_active: true,
                goal_id: 'steward-demo',
                agent_id: 'steward',
                presets: [
                  {
                    preset_id: PORTFOLIO_PRESET,
                    enabled: state.monitorEnabled,
                    available: true,
                    default_enabled: true,
                    default_cadence_minutes: 120,
                    status: state.monitorEnabled ? 'open' : 'blocked',
                    cadence_minutes: state.monitorCadence,
                  },
                  { preset_id: 'steward-delegation-followthrough', enabled: true, available: true, status: 'open', cadence_minutes: 720 },
                  { preset_id: 'steward-stalled-pr-followthrough', enabled: true, available: true, status: 'open', cadence_minutes: 1440 },
                ],
                monitor: {
                  todo_id: 'todo_mon_1',
                  status: state.monitorEnabled ? 'open' : 'paused',
                  cadence_minutes: state.monitorCadence,
                  // Core keeps the due time of a paused monitor. It is not a next wakeup.
                  next_due_at: '2026-12-09T02:00:00Z',
                  last_checked_at: '2026-12-08T08:00:00Z',
                },
                report: {
                  available: true,
                  configured: state.reportConfigured,
                  enabled: state.reportEnabled,
                  schedule: state.reportSchedule,
                  next_due_at: state.reportEnabled ? '2026-12-09T01:00:00Z' : null,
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
        state.privateReads += 1;
        res.end(JSON.stringify(privatePayload()));
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations/owner-notifications' && req.method === 'POST') {
        state.ownerPosts += 1;
        if (state.ownerRefused) {
          res.statusCode = 400;
          res.end(JSON.stringify({ ok: false, error: REFUSED_MESSAGE }));
          return;
        }
        state.ownerEnabled = body.enabled === true;
        state.ownerRevision += 1;
        res.end(JSON.stringify(privatePayload()));
        return;
      }
      if (url.pathname === '/api/chat/lark/private-conversations/managed-steward/monitor' && req.method === 'POST') {
        state.monitorPosts += 1;
        assert.deepEqual(body.presets, [{ preset_id: PORTFOLIO_PRESET, enabled: false }]);
        assert.equal(body.binding_id, BINDING_ID);
        if (body.execute !== true) {
          res.end(JSON.stringify({ ok: true, applied: false, plan: {
            schema_version: 'loopx_steward_monitor_plan_v0',
            plan_id: PLAN_ID,
            actor: { goal_id: 'steward-demo' },
            presets: [{ preset_id: PORTFOLIO_PRESET, planned_action: 'pause' }],
          } }));
          return;
        }
        assert.equal(body.plan_id, PLAN_ID);
        state.monitorEnabled = false;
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
        res.end(
          JSON.stringify({
            ok: true,
            applied: true,
            // The plan is cancelled; whether the run it interrupted has stopped is not known yet.
            ...(body.operation === 'cancel' && state.reportStopUnconfirmed ? { stop_status: 'unconfirmed' } : {}),
            plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: PLAN_ID },
          }),
        );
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
        res.end(
          JSON.stringify({ ok: true, apps: [{ app_ref: 'demo-steward-bot', label: 'Demo Steward', brand: 'feishu', active: true, ready: true }] }),
        );
        return;
      }
      if (url.pathname === '/api/chat/projects') {
        res.end(JSON.stringify({ ok: true, projects: [{ project_ref: 'proj-demo', title: 'Demo Workspace', grant: 'workspace_write' }] }));
        return;
      }
      if (url.pathname === '/api/chat/capabilities') {
        res.end(
          JSON.stringify({ ok: true, adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true }], lark_cli: { available: true } }),
        );
        return;
      }
      res.statusCode = 404;
      res.end(JSON.stringify({ ok: false, error: 'not_found' }));
    });
  });

  return { server, state };
}

/**
 * Answers the push endpoints the way the Daemon that stores quiet hours does:
 * `GET /api/push/status` has no held field, `GET /api/push/held` is its own list,
 * and a held push is a `queued` record with a `held_*` reason.
 */
async function answerLikeDaemonWithQuietHours(page) {
  const daemon = {
    settings: {
      enabled: true,
      recipient: 'ou_owner',
      baseUrl: '',
      waiting: true,
      failure: true,
      notice: false,
      scheduled: false,
      quietHours: { enabled: true, start: '23:00', end: '08:30' },
    },
    held: [
      { key: 'held-2', at: '2026-12-08T16:00:00Z', kind: 'notice', threadId: 'th-1', title: 'Nightly digest held', summary: '16:00 通知你 · Nightly digest held', released: false },
      { key: 'held-1', at: '2026-12-08T01:30:00Z', kind: 'question', threadId: 'th-2', title: 'Release Checklist', summary: '01:30 等你回答 · Release Checklist', released: true },
    ],
    records: [
      { key: 'r-3', at: '2026-12-08T16:00:00Z', kind: 'notice', threadId: 'th-1', title: 'Nightly digest held', result: 'queued', reason: 'held_quiet_hours' },
      { key: 'r-2', at: '2026-12-08T15:00:00Z', kind: 'notice', threadId: null, title: 'Cleared one', result: 'dropped', reason: 'held_cleared' },
      { key: 'r-1', at: '2026-12-08T14:00:00Z', kind: 'scheduled', threadId: 'th-1', title: 'Merged one', result: 'queued', reason: 'coalesced' },
    ],
    puts: [],
    heldCalls: [],
  };
  const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/push/settings', async (route) => {
    if (route.request().method() === 'PUT') {
      const next = route.request().postDataJSON();
      daemon.puts.push(next);
      // Like the Daemon: a save that omits quietHours leaves the stored schedule as it is.
      daemon.settings = { ...next, ...(next.quietHours ? {} : daemon.settings.quietHours ? { quietHours: daemon.settings.quietHours } : {}) };
    }
    await json(route, daemon.settings);
  });
  await page.route('**/api/push/status*', (route) =>
    json(route, { cli: true, botReady: true, recipient: 'ou_owner', reason: null, records: daemon.records, dropped: 1 }),
  );
  await page.route('**/api/push/held', async (route) => {
    daemon.heldCalls.push(route.request().method());
    if (route.request().method() === 'DELETE') daemon.held = [];
    await json(route, { held: daemon.held, count: daemon.held.length });
  });
  await page.route('**/api/feishu/settings', (route) =>
    json(route, { enabled: true, agent: 'pi', cwd: '/demo', owner: 'ou_owner', echoWeb: false }),
  );
  return daemon;
}

/** The switches and the highlighted preset, read from the page. */
const readPushState = (region) =>
  region.evaluate((el) => {
    const on = (label) =>
      el.querySelector(`button[role="switch"][aria-label="${label}"]`)?.getAttribute('aria-checked') === 'true';
    return {
      enabled: on('推送到飞书'),
      waiting: on('等你批准、回答或确认'),
      failure: on('一轮失败'),
      notice: on('agent 主动通知'),
      scheduled: on('定时任务跑完'),
      quiet: on('免打扰时段'),
      pressed: [...el.querySelectorAll('[data-push-preset]')]
        .filter((button) => button.getAttribute('aria-pressed') === 'true')
        .map((button) => button.dataset.pushPreset),
    };
  });

/** Which preset the switches add up to, decided here and not by the page. Exactly one preset is each switch setting. */
const presetOf = (s) =>
  !s.enabled
    ? 'web_only'
    : s.waiting && s.failure && !s.notice && !s.scheduled && s.quiet
      ? 'quiet_steward'
      : s.waiting && s.failure && s.notice && s.scheduled && !s.quiet
        ? 'all_realtime'
        : null;

async function expectPresetMatchesSwitches(pushRegion) {
  const state = await readPushState(pushRegion);
  assert.deepEqual(state.pressed, presetOf(state) ? [presetOf(state)] : [], JSON.stringify(state));
  return state;
}

/** What the page says about a save that asked for quiet hours and a Daemon that did not keep them. */
const QUIET_HOURS_UNSUPPORTED = '当前后台版本尚未启用免打扰时段，其余推送设置已保存。';
const TEST_QUEUED = '测试已排队，可展开最近记录查看结果';

/** Quiet Steward as the Daemon without quiet hours keeps it: its four switches, the preset still highlighted. */
const QUIET_STEWARD_WITHOUT_QUIET_HOURS = {
  enabled: true, waiting: true, failure: true, notice: false, scheduled: false, quiet: false, pressed: ['quiet_steward'],
};

/** On screen now: inside the viewport, and not scrolled or clipped out of it. */
const onScreen = (locator) =>
  locator.evaluate((el) => {
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) return false;
    for (let node = el; node; node = node.parentElement) {
      const { overflowY, visibility, display } = getComputedStyle(node);
      if (visibility === 'hidden' || display === 'none') return false;
      if (['auto', 'scroll', 'hidden', 'clip'].includes(overflowY)) {
        const outer = node.getBoundingClientRect();
        if (box.top < outer.top - 1 || box.bottom > outer.bottom + 1) return false;
      }
    }
    return box.top >= 0 && box.bottom <= window.innerHeight && box.left >= 0 && box.right <= window.innerWidth;
  });

/** Type and width of the settings detail pane, and whether any group is a scroll container of its own. */
const readLayout = (page) =>
  page.evaluate(() => {
    const detail = document.querySelector('.settings-detail');
    const minFont = detail
      ? Math.min(
          ...Array.from(detail.querySelectorAll('*'))
            .filter((el) => el.childNodes.length && el.textContent?.trim() && getComputedStyle(el).display !== 'none')
            .map((el) => Number.parseFloat(getComputedStyle(el).fontSize))
            .filter((n) => Number.isFinite(n) && n > 0),
        )
      : 16;
    const box = (selector) => {
      const el = document.querySelector(selector);
      if (!el) return null;
      const style = getComputedStyle(el);
      const scrollers = Array.from(el.querySelectorAll('*'))
        .filter((child) => !child.matches('input, textarea, select'))
        .filter((child) => ['auto', 'scroll'].includes(getComputedStyle(child).overflowY))
        .map((child) => String(child.className));
      return {
        maxHeight: style.maxHeight,
        overflowY: style.overflowY,
        radius: style.borderTopLeftRadius,
        marginTop: style.marginTop,
        scrollers,
      };
    };
    return {
      minFont,
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      push: box('.push-settings.is-embedded'),
      feishu: box('.feishu-settings.is-embedded'),
    };
  });

/** A group inside a settings page is not a sheet: the page scrolls, and only the recent-records list scrolls within it. */
function assertNoInnerScrollContainer(box, name) {
  assert.ok(box, `${name} group is on the page`);
  assert.deepEqual(
    { maxHeight: box.maxHeight, overflowY: box.overflowY, radius: box.radius, marginTop: box.marginTop },
    { maxHeight: 'none', overflowY: 'visible', radius: '0px', marginTop: '0px' },
    `${name} group keeps no height, scrolling, rounding or margin of its own`,
  );
  assert.deepEqual(
    box.scrollers.filter((className) => !className.split(' ').includes('push-records')),
    [],
    `${name} group has no scroll container besides the recent-records list`,
  );
}

test('Notifications and Feishu Integrations work across 390x844 and 1280x800 in light and dark themes', async () => {
  const { server: coreServer, state } = startMockCore();
  await new Promise((resolve) => coreServer.listen(0, '127.0.0.1', resolve));
  const corePort = coreServer.address().port;
  const standIn = mkdtempSync(join(tmpdir(), 'lx-feishu-notify-'));
  const larkConfig = join(standIn, 'lark-config');
  const larkLog = join(standIn, 'lark-log');
  writeFileSync(larkConfig, '{}');
  writeFileSync(larkLog, '');
  const daemon = await startDaemon({
    LOOPX_WORKBENCH_LOOPX_CORE_URL: `http://127.0.0.1:${corePort}`,
    LOOPX_WORKBENCH_LARK_CLI: resolve(import.meta.dirname, '../../daemon/test/fixtures/fake-lark-cli.mjs'),
    FAKE_LARK_CONFIG: larkConfig,
    FAKE_LARK_LOG: larkLog,
  });
  const browser = await launchBrowser();
  if (shotDir) mkdirSync(shotDir, { recursive: true });
  const shot = (page, name) =>
    shotDir ? page.screenshot({ path: join(shotDir, name), animations: 'disabled' }) : Promise.resolve();
  const navigate = (page, hash) => page.evaluate((next) => { location.hash = next; }, hash);

  try {
    let first = true;
    for (const mobile of [false, true]) {
      for (const theme of ['light', 'dark']) {
        const viewport = mobile ? { width: 390, height: 844 } : { width: 1280, height: 800 };
        const context = await browser.newContext({ viewport, isMobile: mobile, hasTouch: mobile, colorScheme: theme });
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        const errors = [];
        page.on('pageerror', (e) => errors.push(e.message));
        const size = `${mobile ? 'mobile' : 'desktop'}-${theme}`;

        await openUi(page, daemon);
        await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });

        // 1. Settings index shows the two entries, not the four old ones
        await navigate(page, '#/settings');
        await page.locator('.settings-nav').waitFor();
        const navLabels = await page.locator('.settings-nav-row').allInnerTexts();
        assert.ok(navLabels.includes('通知'), `expected 通知 in ${JSON.stringify(navLabels)}`);
        assert.ok(navLabels.includes('飞书集成'), `expected 飞书集成 in ${JSON.stringify(navLabels)}`);
        assert.ok(!navLabels.includes('Goal 通知'));
        assert.ok(!navLabels.includes('飞书桥接'));
        if (mobile && theme === 'light') await shot(page, 'after-index-mobile-light.png');

        // 2. Legacy routes land on their section
        await navigate(page, '#/settings/loopx-notify');
        await page.locator('[data-settings-group="goals"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/goals');
        await navigate(page, '#/settings/push');
        await page.locator('[data-settings-group="push"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/push');

        // 3. Notifications: Core steward auto notifications, monitor and report
        await navigate(page, '#/settings/notifications');
        const steward = page.locator('[data-settings-group="steward"]');
        await steward.waitFor();
        await page.locator('[data-settings-group="goals"]').getByText('Release Checklist').waitFor();
        const ownerSwitch = steward.getByRole('switch', { name: 'Demo Workspace · 管家飞书自动提醒', exact: true });
        await ownerSwitch.waitFor();
        const ownerHealth = steward.locator('[data-testid^="steward-owner-notify-"]');

        const layout = await readLayout(page);
        assert.ok(layout.minFont >= 12, `expected font-size >= 12px, got ${layout.minFont}`);
        assert.ok(layout.overflow <= 1, `expected no horizontal overflow, got ${layout.overflow}`);
        assertNoInnerScrollContainer(layout.push, 'push');
        await shot(page, `after-notifications-${size}.png`);

        if (first) {
          // 3a. Core refuses: one 400 for a stale revision, a changed binding or a missing private-chat route alike.
          // The page does not claim to know which. It says the change was refused and reads the connection again.
          state.ownerRefused = true;
          const readsBefore = state.privateReads;
          const postsBefore = state.ownerPosts;
          await ownerSwitch.click();
          await steward.locator('[role="alert"]').filter({ hasText: REFUSED_MESSAGE }).waitFor();
          assert.equal(state.ownerPosts, postsBefore + 1, 'a refused change is not retried');
          await page.waitForFunction(() => document.querySelector('[data-testid^="steward-owner-notify-"]')?.textContent?.includes('未能开启'));
          assert.equal(state.privateReads, readsBefore + 1, 'the connection is read again after Core refuses');
          assert.equal(await ownerSwitch.getAttribute('aria-checked'), 'false');

          // 3b. The next attempt lands, and the hint leaves with it
          state.ownerRefused = false;
          await ownerSwitch.click();
          await page.waitForFunction(
            () => document.querySelector('[data-settings-group="steward"] button[role="switch"]')?.getAttribute('aria-checked') === 'true',
          );
          assert.equal((await ownerHealth.innerText()).includes('未能开启'), false);
          assert.ok((await ownerHealth.innerText()).includes('自动检查中'));

          // 3c. Pause one preset while preserving other monitors and the report.
          const previousMonitorPosts = state.monitorPosts;
          const previousReportPosts = state.reportPosts;
          await page.locator('[data-settings-group="steward"]').getByRole('button', { name: '设置标准巡检', exact: true }).click();
          const monConfirm = page.getByRole('dialog', { name: '设置标准巡检', exact: true });
          await monConfirm.waitFor();
          await monConfirm.getByRole('checkbox', { name: '目标与阻塞守望', exact: true }).uncheck();
          await monConfirm.getByRole('button', { name: '保存巡检设置', exact: true }).click();
          await monConfirm.waitFor({ state: 'detached' });
          assert.equal(state.monitorEnabled, false);
          assert.ok((await steward.innerText()).includes('巡检已暂停'));
          assert.equal(state.monitorPosts, previousMonitorPosts + 2);
          assert.equal(state.reportPosts, previousReportPosts);

          // 3d. Report: 409 managed_steward_report_pending is said once and not retried
          state.reportPending409 = true;
          const reportPostsBefore = state.reportPosts;
          await steward.getByRole('button', { name: '暂停汇报', exact: true }).click();
          await steward.locator('[role="alert"]').filter({ hasText: '本期汇报已冻结' }).waitFor();
          assert.equal(state.reportPosts, reportPostsBefore + 1);
          state.reportPending409 = false;

          // 3e. Report: a cancel whose run has not confirmed it stopped still cancelled the plan.
          // The page shows the cancelled plan first and then says what is still open; it is not an error.
          state.reportStopUnconfirmed = true;
          await steward.getByRole('button', { name: '取消汇报', exact: true }).click();
          const cancelConfirm = page.locator('[data-testid="steward-report-confirm"]');
          await cancelConfirm.waitFor();
          await cancelConfirm.getByRole('button', { name: '确认执行', exact: true }).click();
          await cancelConfirm.waitFor({ state: 'detached' });
          await page.locator('[data-testid="steward-report-notice"]').waitFor();
          assert.equal(state.reportEnabled, false);
          assert.equal(state.reportConfigured, false);
          const reportHead = await steward.locator('[data-testid^="steward-report-controls-"] .steward-control-title-group').innerText();
          assert.ok(reportHead.includes('未启用'), reportHead);
          assert.equal((await steward.locator('[role="alert"]').count()) === 0, true, 'an applied cancel is not an error');
          first = false;
        }

        // 3f. Push against the real Daemon of this checkout, which does not store quiet hours.
        const writes = [];
        page.on('request', (request) => {
          const path = new URL(request.url()).pathname;
          if (path === '/api/push/settings' && request.method() === 'PUT') writes.push('save');
          if (path === '/api/push/test') writes.push('test');
        });
        const notice = page.locator('[data-testid="push-quiet-hours-notice"]');
        const queuedHint = page.locator('.push-test-result');
        /** Reads from where someone who scrolled to the group's last row to reach its buttons would. */
        const toLastRow = (region) => region.evaluate((el) => el.scrollIntoView({ block: 'end' }));
        /** The group has no button held back as busy. */
        const settled = () =>
          page.waitForFunction(() => {
            const region = document.querySelector('.push-settings.is-embedded');
            return !!region && [...region.querySelectorAll('button')].every((button) => !button.disabled);
          });
        /** Leaves the Notifications page and comes back to its push section, so the group starts over. */
        const reopenPush = async () => {
          await navigate(page, '#/settings/general');
          await page.getByRole('region', { name: '常规', exact: true }).waitFor();
          await navigate(page, '#/settings/push');
          await page.locator('[data-settings-group="push"].is-focused').waitFor();
          return page.getByRole('region', { name: '推送', exact: true });
        };

        // Send a test saves the draft first. The Daemon keeps the four switches and drops the
        // schedule: the page says so, as Save does, and still says the test was queued.
        await navigate(page, '#/settings/push');
        await page.locator('[data-settings-group="push"].is-focused').waitFor();
        const viaTest = page.getByRole('region', { name: '推送', exact: true });
        await viaTest.locator('[data-push-preset="quiet_steward"]').click();
        // In the draft every switch, quiet hours included, is the preset.
        assert.deepEqual(await readPushState(viaTest), {
          enabled: true, waiting: true, failure: true, notice: false, scheduled: false, quiet: true, pressed: ['quiet_steward'],
        });
        await toLastRow(viaTest);
        const putViaTest = page.waitForRequest('**/api/push/settings', (request) => request.method() === 'PUT');
        await viaTest.getByRole('button', { name: '发一条测试', exact: true }).click();
        const put = (await putViaTest).postDataJSON();
        await notice.waitFor();
        await queuedHint.waitFor();
        await settled();
        assert.deepEqual(writes, ['save', 'test'], 'the draft is saved first, then one test is asked for');
        // The schedule is sent as edited, with no time zone the page picked on its own.
        assert.deepEqual(put.quietHours, { enabled: true, start: '23:00', end: '08:30' });
        assert.equal(await notice.innerText(), QUIET_HOURS_UNSUPPORTED);
        assert.equal(await queuedHint.innerText(), TEST_QUEUED);
        // Both stay said, each in its own place.
        assert.ok(await onScreen(notice), `the quiet hours note is on screen at ${size}`);
        assert.ok(await onScreen(queuedHint), `the queued result is on screen at ${size}`);
        assert.deepEqual(await readPushState(viaTest), QUIET_STEWARD_WITHOUT_QUIET_HOURS);
        // What the Daemon kept: the switches, and no quiet hours.
        const stored = await (await api(daemon, '/api/push/settings')).json();
        assert.equal('quietHours' in stored, false);
        assert.equal(stored.enabled, true);
        assert.equal(stored.notice, false);
        // It has no held list: the section stays away, and nothing is reported as an error.
        assert.equal(await page.locator('[data-testid="push-held-section"]').count(), 0);
        assert.equal(await viaTest.getByRole('alert').count(), 0);
        await shot(page, `after-push-send-test-${size}.png`);

        // Save reads the same Daemon the same way, and asks for no test.
        const viaSave = await reopenPush();
        await viaSave.locator('[data-push-preset="quiet_steward"]').click();
        await toLastRow(viaSave);
        const putViaSave = page.waitForRequest('**/api/push/settings', (request) => request.method() === 'PUT');
        await viaSave.getByRole('button', { name: '保存', exact: true }).click();
        const putAgain = (await putViaSave).postDataJSON();
        await viaSave.getByRole('status').filter({ hasText: '已保存' }).waitFor();
        await notice.waitFor();
        assert.deepEqual(putAgain.quietHours, { enabled: true, start: '23:00', end: '08:30' });
        assert.equal(await notice.innerText(), QUIET_HOURS_UNSUPPORTED);
        assert.ok(await onScreen(notice), `the quiet hours note is on screen after Save at ${size}`);
        assert.equal(await queuedHint.count(), 0);
        assert.deepEqual(await readPushState(viaSave), QUIET_STEWARD_WITHOUT_QUIET_HOURS);
        assert.deepEqual(writes, ['save', 'test', 'save']);
        assert.equal(await viaSave.getByRole('alert').count(), 0);

        // 3g. Without a steward binding the page says what it needs and that it cannot create it.
        // It offers no way to the workspace form, which cannot create one either.
        state.steward = 'none';
        await navigate(page, '#/settings/general');
        await page.getByRole('region', { name: '常规', exact: true }).waitFor();
        await navigate(page, '#/settings/notifications/steward');
        const emptyState = page.locator('[data-testid="notifications-steward-empty"]');
        await emptyState.waitFor();
        assert.ok((await emptyState.innerText()).includes('Workbench 暂不提供创建入口'));
        // The only control left in the group reads the state again; none leads to the workspace form.
        assert.deepEqual(await steward.getByRole('button').allInnerTexts(), ['刷新']);
        assert.equal(await page.locator('[data-testid="notifications-manage-bridge"]').count(), 0);
        assert.equal(await steward.getByRole('switch').count(), 0);
        await shot(page, `after-notifications-no-steward-${size}.png`);

        // 3h. A binding whose steward identity is not prepared shows the reason, not empty space.
        state.steward = 'unprepared';
        await navigate(page, '#/settings/general');
        await page.getByRole('region', { name: '常规', exact: true }).waitFor();
        await navigate(page, '#/settings/notifications/steward');
        await page.locator('[data-testid^="steward-schedule-state-"]').waitFor();
        assert.ok((await steward.innerText()).includes('管家身份尚未准备'));
        assert.equal(await steward.locator('[data-testid^="steward-monitor-controls-"]').count(), 0);
        assert.equal(await steward.locator('[data-testid^="steward-report-controls-"]').count(), 0);
        assert.equal(await ownerSwitch.count(), 1, 'automatic notifications do not wait for the prepared identity');
        state.steward = 'ready';

        // 4. Legacy Feishu routes and the consolidated page. The bridge group states how notifications
        // stand; the controls that change them are on the Notifications page.
        await navigate(page, '#/settings/loopx-lark-bridge');
        await page.locator('[data-settings-group="bridge"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/feishu-integrations/bridge');
        const bridge = page.locator('[data-settings-group="bridge"]');
        await bridge.locator('.loopx-bridge-row').waitFor();
        await page.locator('[data-settings-group="bot"] .feishu-setup, [data-settings-group="bot"] .personal-switch').first().waitFor();
        const summary = await bridge.locator('[data-testid^="steward-notify-summary-"]').innerText();
        const ownerLabel = state.ownerEnabled ? '管家自动提醒：已开' : '管家自动提醒：已关';
        assert.ok(summary.includes(ownerLabel), summary);
        assert.ok(summary.includes('2 项巡检'), summary);
        // A paused monitor keeps its due time in Core; the page does not call it the next wakeup.
        assert.equal(summary.includes('下次唤醒 未排期'), true, summary);
        // Nothing here changes a notification: no switch, no schedule editor, no number input.
        assert.equal(await bridge.getByRole('switch').count(), 0);
        assert.equal(await bridge.locator('[data-testid^="steward-monitor-controls-"]').count(), 0);
        assert.equal(await bridge.locator('[data-testid^="steward-report-controls-"]').count(), 0);
        assert.equal(await bridge.locator('[data-testid^="steward-owner-notify-"]').count(), 0);
        assert.equal(await bridge.locator('input[type="number"]').count(), 0);
        const botLayout = await readLayout(page);
        assert.ok(botLayout.minFont >= 12, `expected font-size >= 12px, got ${botLayout.minFont}`);
        assert.ok(botLayout.overflow <= 1, `expected no horizontal overflow, got ${botLayout.overflow}`);
        assertNoInnerScrollContainer(botLayout.feishu, 'bot');
        await shot(page, `after-feishu-integrations-${size}.png`);
        await bridge.getByRole('button', { name: '管理通知', exact: true }).click();
        await page.locator('[data-settings-group="steward"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/notifications/steward');
        await ownerSwitch.waitFor();

        // Legacy `#/settings/feishu` lands on the bot group
        await navigate(page, '#/settings/feishu');
        await page.locator('[data-settings-group="bot"].is-focused').waitFor();
        assert.equal(await page.evaluate(() => location.hash), '#/settings/feishu-integrations/bot');

        // `assistant/lark` is a sub-page: Back returns to Feishu integrations
        await page.locator('[data-testid="feishu-signals-entry"]').getByRole('button', { name: '管理信号采集', exact: true }).click();
        await page.waitForFunction(() => location.hash === '#/settings/assistant/lark');
        await page.locator('.settings-topbar').getByRole('button', { name: '返回', exact: true }).click();
        await page.waitForFunction(() => location.hash === '#/settings/feishu-integrations');

        // 5. Phone: an unsaved push edit is guarded on leaving (the real Daemon, no mocks in front of it)
        if (mobile && theme === 'light') {
          await navigate(page, '#/settings/push');
          const push = page.getByRole('region', { name: '推送', exact: true });
          const failToggle = push.getByRole('switch', { name: '一轮失败', exact: true });
          await failToggle.waitFor();
          const beforeChecked = await failToggle.getAttribute('aria-checked');
          await failToggle.click();
          await page.locator('.settings-topbar').getByRole('button', { name: '返回', exact: true }).click();
          const warning = page.getByRole('dialog', { name: '保留这次修改？', exact: true });
          await warning.getByRole('button', { name: '取消', exact: true }).click();
          assert.notEqual(await failToggle.getAttribute('aria-checked'), beforeChecked);
          // Moving that switch alone sends no schedule: the stored quiet hours stay as they are.
          const saved = page.waitForRequest('**/api/push/settings', (request) => request.method() === 'PUT');
          await push.getByRole('button', { name: '保存', exact: true }).click();
          assert.equal('quietHours' in (await saved).postDataJSON(), false);
          await push.getByRole('status').filter({ hasText: '已保存' }).waitFor();
        }

        // 6. Push against the Daemon that stores quiet hours, answered at the page's own HTTP boundary
        const upgraded = await answerLikeDaemonWithQuietHours(page);
        await navigate(page, '#/settings/general');
        await page.getByRole('region', { name: '常规', exact: true }).waitFor();
        await navigate(page, '#/settings/notifications/push');
        const pushRegion = page.getByRole('region', { name: '推送', exact: true });
        await page.locator('[data-testid="push-feishu-dedup-note"]').waitFor();
        // The highlighted preset and the switches are one state, whichever preset is chosen.
        assert.deepEqual(await expectPresetMatchesSwitches(pushRegion), {
          enabled: true, waiting: true, failure: true, notice: false, scheduled: false, quiet: true, pressed: ['quiet_steward'],
        });
        assert.ok((await pushRegion.locator('[data-testid="push-quiet-hours"]').innerText()).includes('23:00 – 08:30'));
        for (const [preset, switches] of [
          ['all_realtime', { enabled: true, waiting: true, failure: true, notice: true, scheduled: true, quiet: false }],
          ['web_only', { enabled: false, waiting: true, failure: true, notice: true, scheduled: true, quiet: false }],
          ['quiet_steward', { enabled: true, waiting: true, failure: true, notice: false, scheduled: false, quiet: true }],
        ]) {
          await pushRegion.locator(`[data-push-preset="${preset}"]`).click();
          assert.deepEqual(await expectPresetMatchesSwitches(pushRegion), { ...switches, pressed: [preset] });
        }

        // Moving one switch off the preset leaves no preset highlighted.
        await pushRegion.getByRole('switch', { name: '一轮失败', exact: true }).click();
        assert.deepEqual((await readPushState(pushRegion)).pressed, []);
        await pushRegion.getByRole('switch', { name: '一轮失败', exact: true }).click();
        await expectPresetMatchesSwitches(pushRegion);

        // Recent records as the Daemon writes them: a held push is waiting, a cleared one was dropped, not failed.
        await pushRegion.getByRole('button', { name: /^最近/ }).click();
        // The list opens on its loading line. The records are read once the first of them is in.
        const recentList = pushRegion.locator('.push-records:not(.push-held-records)');
        await recentList.getByText('待发送 · 免打扰暂存').waitFor();
        const recent = await recentList.innerText();
        assert.ok(recent.includes('待发送 · 免打扰暂存'), recent);
        assert.ok(recent.includes('暂存已清空'), recent);
        assert.ok(recent.includes('待发送 · 已并入汇总'), recent);
        assert.equal(recent.includes('发送失败'), false, recent);

        // The held list is its own endpoint, with the Daemon's fields. Released ones stay listed until cleared.
        const heldSection = pushRegion.locator('[data-testid="push-held-section"]');
        await heldSection.waitFor();
        await heldSection.getByRole('button', { name: /已暂存提醒（2 条）/ }).click();
        await pushRegion.locator('.push-held-records').getByText('Nightly digest held', { exact: true }).waitFor();
        const heldText = await pushRegion.locator('.push-held-records').innerText();
        assert.ok(heldText.includes('16:00 通知你 · Nightly digest held'), heldText);
        assert.equal(heldText.split('免打扰暂存').length - 1, 1, 'one push still waits for quiet hours to end');
        assert.equal(heldText.split('已随汇总发出').length - 1, 1, 'one was already carried by the digest');
        await page.evaluate(() => document.querySelector('[data-testid="push-held-section"]')?.scrollIntoView({ block: 'start' }));
        await shot(page, `after-push-held-${size}.png`);

        // Clearing forgets the list: one DELETE, and what waited there is not sent after all.
        await heldSection.getByRole('button', { name: '清空', exact: true }).click();
        await pushRegion.locator('.push-held-records').getByText('暂无暂存提醒').waitFor();
        assert.deepEqual(upgraded.heldCalls, ['GET', 'GET', 'DELETE']);
        assert.equal(await heldSection.getByRole('button', { name: '清空', exact: true }).count(), 0);
        assert.ok((await heldSection.innerText()).includes('已暂存提醒'));
        assert.equal(await pushRegion.getByRole('alert').count(), 0);

        // Start and end at the same minute is refused on the page, before anything is sent.
        const putsBefore = upgraded.puts.length;
        await pushRegion.locator('input[type="time"]').first().fill('08:30');
        await pushRegion.locator('[data-testid="push-quiet-hours-invalid"]').waitFor();
        assert.equal(await pushRegion.getByRole('button', { name: '保存', exact: true }).isDisabled(), true);
        await pushRegion.locator('input[type="time"]').first().fill('23:00');
        assert.equal(upgraded.puts.length, putsBefore);
        await expectPresetMatchesSwitches(pushRegion);

        // Saving sends the schedule as edited. No time zone is added: the Daemon reads the hours in
        // its own until one is chosen, and this page has no control that chooses one.
        const savedUpgraded = page.waitForRequest('**/api/push/settings', (request) => request.method() === 'PUT');
        await pushRegion.getByRole('button', { name: '保存', exact: true }).click();
        const putUpgraded = (await savedUpgraded).postDataJSON();
        assert.deepEqual(putUpgraded.quietHours, { enabled: true, start: '23:00', end: '08:30' });
        await pushRegion.getByRole('status').filter({ hasText: '已保存' }).waitFor();
        await expectPresetMatchesSwitches(pushRegion);

        await page.evaluate(() => document.querySelector('[data-settings-group="push"]')?.scrollIntoView({ block: 'start' }));
        await shot(page, `after-push-${size}.png`);
        for (const pattern of ['**/api/push/settings', '**/api/push/status*', '**/api/push/held', '**/api/feishu/settings']) await page.unroute(pattern);

        // 7. Steward overview: the bridge strip shows the auto-notification state and opens its settings
        if (!mobile && theme === 'dark') {
          await navigate(page, '#/steward');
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
          // The monitor is paused: the strip names no next wakeup.
          assert.equal((await page.locator('[data-testid="steward-bridge-strip"]').innerText()).includes('下次唤醒'), false);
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
    rmSync(standIn, { recursive: true, force: true });
  }
});
