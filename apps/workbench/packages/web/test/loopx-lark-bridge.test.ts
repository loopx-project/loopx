import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import {
  applyStewardMonitor,
  applyStewardReport,
  connectLarkBridge,
  disconnectLarkBridge,
  fetchLarkBridgeSnapshot,
  formatStewardReportScheduleText,
  isBridgeListenerLive,
  LarkBridgeError,
  previewStewardMonitor,
  previewStewardReport,
  setStewardOwnerNotifications,
  configureLarkStewardPresets,
  isStewardMonitorCadence,
  parsePrivateConnections,
  readBridgeDiagnostics,
  type LarkBridgeSnapshot,
} from '../src/loopx/lark-bridge';
import { LoopxLarkBridgeSettings } from '../src/components/LoopxLarkBridgeSettings';
import { NotificationsSettings } from '../src/components/NotificationsSettings';
import { StewardOverview } from '../src/components/StewardOverview';
import { StewardLarkNotifyControls } from '../src/components/StewardLarkNotifyControls';
import { ApiError, type Api } from '../src/api';
import { formatDateTime, t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

test('standard Steward monitors keep native settings and distinguish legacy and unavailable state', () => {
  const connection = (managedSteward: object) => parsePrivateConnections({ revision: 1, connections: [{
    binding_id: 'steward', app_ref: 'bot', project_ref: 'steward', context_kind: 'steward',
    managed_steward: managedSteward,
  }] }).connections[0]!.managedSteward!;

  const monitor = { todo_id: 'legacy', status: 'open', cadence_minutes: 45 };
  assert.equal(connection({ monitor }).presets, null);
  assert.equal(connection({ monitor }).monitor?.cadenceMinutes, 45);
  assert.deepEqual(connection({ monitor, presets: [] }).presets, []);

  const presets = connection({ monitor, presets: [
    { preset_id: 'steward-portfolio-watch', default_enabled: true, status: 'open', enabled: true,
      default_cadence_minutes: 300, cadence_minutes: 10080, available: true, todo_id: 'portfolio' },
    { preset_id: 'steward-delegation-followthrough', status: 'unconfigured', enabled: false },
    { preset_id: 'steward-stalled-pr-followthrough', available: false,
      skipped_reason: 'no_authorized_github_repositories' },
    { preset_id: 'unrecognized-custom-monitor', default_cadence_minutes: 30 },
  ] }).presets!;
  assert.deepEqual(presets.map(row => row.defaultCadenceMinutes), [300, 720, 1440]);
  assert.equal(presets[0]!.cadenceMinutes, 10080);
  assert.equal(presets[1]!.available, null);
  assert.equal(presets[2]!.available, false);
  assert.equal(presets[2]!.skippedReason, 'no_authorized_github_repositories');
  assert.deepEqual([29, 30, 10080, 10081, 30.5, '60'].map(isStewardMonitorCadence), [false, true, true, false, false, false]);
});

test('saving Steward presets applies only the previewed settings and verifies the original binding', async () => {
  const saved = globalThis.fetch;
  const posts: unknown[] = [];
  let scenario: 'normal' | 'skip' | 'wrong-readback' | 'unexpected-mutation' = 'normal';
  const delegation = 'steward-delegation-followthrough';
  const portfolio = 'steward-portfolio-watch';
  const settings = [
    { id: delegation, enabled: true, cadenceMinutes: 720 },
    { id: portfolio, enabled: false },
  ] as const;
  const input = { bindingId: 'binding', goalId: 'goal', settings: [...settings] };
  const expectedBody = {
    binding_id: 'binding', operation: 'enable', presets: [
      { preset_id: delegation, enabled: true, cadence_minutes: 720 },
      { preset_id: portfolio, enabled: false },
    ],
  };

  try {
    globalThis.fetch = async (request, init) => {
      const url = String(request);
      if (url.endsWith('/managed-steward/monitor') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        posts.push(body);
        if (body.execute === true) return Response.json({ ok: true, applied: true });
        return Response.json({ ok: true, applied: false, plan: {
          plan_id: 'original-preview', actor: { goal_id: 'goal' }, presets: [
            { preset_id: delegation, planned_action: scenario === 'skip' ? 'skip' : 'enable', cadence_minutes: 720 },
            { preset_id: portfolio, planned_action: 'pause' },
            { preset_id: 'steward-stalled-pr-followthrough',
              planned_action: scenario === 'unexpected-mutation' ? 'pause' : 'keep' },
          ],
        } });
      }
      if (url.endsWith('/api/chat/lark/private-conversations')) return Response.json({ revision: 2, connections: [{
        binding_id: scenario === 'wrong-readback' ? 'different-binding' : 'binding',
        app_ref: 'bot', project_ref: 'steward', managed_steward: { goal_id: 'goal', presets: [
          { preset_id: delegation, enabled: true, cadence_minutes: 720 },
          { preset_id: portfolio, enabled: false },
          { preset_id: 'steward-stalled-pr-followthrough', enabled: true, cadence_minutes: 1440 },
        ] },
      }] });
      if (url.endsWith('/api/chat/lark/connections')) return Response.json({ connections: [] });
      throw new Error(`unexpected ${url}`);
    };

    const snapshot = await configureLarkStewardPresets('tok', input);
    assert.deepEqual(posts, [expectedBody, { ...expectedBody, plan_id: 'original-preview', execute: true }]);
    assert.equal(snapshot.connections[0]!.managedSteward?.presets?.[2]?.cadenceMinutes, 1440);

    posts.length = 0;
    scenario = 'skip';
    await assert.rejects(() => configureLarkStewardPresets('tok', input),
      (error: unknown) => error instanceof LarkBridgeError && !error.maybeApplied);
    assert.deepEqual(posts, [expectedBody]);

    posts.length = 0;
    scenario = 'unexpected-mutation';
    await assert.rejects(() => configureLarkStewardPresets('tok', input),
      (error: unknown) => error instanceof LarkBridgeError && !error.maybeApplied);
    assert.deepEqual(posts, [expectedBody]);

    posts.length = 0;
    scenario = 'wrong-readback';
    await assert.rejects(() => configureLarkStewardPresets('tok', input),
      (error: unknown) => error instanceof LarkBridgeError && error.maybeApplied);
    assert.equal(posts.length, 2);
  } finally {
    globalThis.fetch = saved;
  }
});

test('the Steward settings dialog suggests defaults only before the first configuration', async () => {
  const savedFetch = globalThis.fetch;
  const savedDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    addEventListener() {}, removeEventListener() {},
  } });
  let renderer: ReactTestRenderer | undefined;
  let configured = false;
  try {
    globalThis.fetch = async (request) => {
      const url = String(request);
      if (url.endsWith('/api/chat/lark/connections')) return Response.json({ connections: [] });
      if (url.endsWith('/api/chat/lark/private-conversations')) return Response.json({
        revision: 1, app_steward_binding_id: 'steward', connections: [{
          binding_id: 'steward', app_ref: 'bot', project_ref: 'steward',
          context_kind: 'steward', audience: 'owner', context_available: true, managed_steward: {
            available: true, prepared: true, goal_active: true, goal_id: 'goal', presets: [
              'steward-portfolio-watch', 'steward-delegation-followthrough', 'steward-stalled-pr-followthrough',
            ].map((preset_id, index) => {
              const saved = configured && index !== 1;
              return {
                preset_id, available: true, enabled: saved, default_enabled: true,
                status: saved ? 'open' : 'unconfigured', todo_id: saved ? `preset-${index}` : null,
              };
            }),
          },
        }],
      });
      throw new Error(`unexpected ${url}`);
    };
    const mountControls = async () => {
      const snapshot = await fetchLarkBridgeSnapshot('tok');
      await act(async () => {
        renderer = create(React.createElement(StewardLarkNotifyControls, {
          conn: snapshot.connections[0]!, revision: snapshot.revision!, token: 'tok', busy: false,
          onBusy: () => {}, onReload: () => {}, onSnapshot: () => {},
        }));
      });
    };
    await mountControls();
    const button = (label: string) => renderer!.root.findAllByType('button').find(row => textOf(row) === label)!;
    await act(async () => button(t('loopx.bridge.configurePresets')).props.onClick());
    const inputs = (type: string) => renderer!.root.findAllByType('input').filter(el => el.props.type === type);
    assert.deepEqual(inputs('checkbox').map(el => el.props.checked), [true, true, true]);
    assert.deepEqual(inputs('number').map(el => el.props.value), ['120', '720', '1440']);
    await act(async () => inputs('checkbox')[1]!.props.onChange({ target: { checked: false } }));
    assert.deepEqual(inputs('checkbox').map(el => el.props.checked), [true, false, true]);
    assert.equal(inputs('number')[1]!.props.disabled, true);
    await act(async () => inputs('number')[0]!.props.onChange({ target: { value: '10081' } }));
    assert.equal(button(t('loopx.bridge.savePresets')).props.disabled, true);
    await act(async () => inputs('number')[0]!.props.onChange({ target: { value: '10080' } }));
    assert.equal(button(t('loopx.bridge.savePresets')).props.disabled, false);

    await act(async () => renderer!.unmount());
    configured = true;
    await mountControls();
    await act(async () => button(t('loopx.bridge.configurePresets')).props.onClick());
    assert.deepEqual(inputs('checkbox').map(el => el.props.checked), [true, false, true]);
    assert.equal(button(t('loopx.bridge.savePresets')).props.disabled, true);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    if (savedDocument) Object.defineProperty(globalThis, 'document', savedDocument);
    else Reflect.deleteProperty(globalThis, 'document');
  }
});

test('lark-bridge client reads private + goal connections, handles missing lark-cli, and verifies mutations by readback', async () => {
  const saved = globalThis.fetch;
  let connected = false;
  let postCount = 0;

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';

      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
        return Response.json({
          ok: true,
          revision: connected ? 2 : 1,
          app_steward_binding_id: null,
          connections: connected
            ? [{
                binding_id: 'bind-1',
                app_ref: 'team-bot',
                context_kind: 'project',
                project_ref: 'proj-1',
                project_title: 'loopx',
                context_available: true,
                executor_endpoint_id: 'codex',
                grant: 'workspace_write',
                audience: 'owner',
                group_count: 0,
                goal_count: 0,
                listener_status: 'listening',
                pending_count: 0,
                recovery_count: 0,
              }]
            : [],
          stop_recoveries: [],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
        return Response.json(
          { ok: false, error_code: 'lark_cli_not_installed', error: 'lark-cli missing' },
          { status: 503 },
        );
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations?response=minimal') && method === 'POST') {
        postCount++;
        connected = true;
        return Response.json({ ok: true });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations?response=minimal') && method === 'DELETE') {
        connected = false;
        return Response.json({ ok: true });
      }
      throw new Error(`unexpected ${method} ${url}`);
    };

    const initial = await fetchLarkBridgeSnapshot('tok');
    assert.equal(initial.revision, 1);
    assert.equal(initial.connections.length, 0);
    assert.equal(initial.goalConnectionsError?.code, 'lark_cli_not_installed');

    const afterConnect = await connectLarkBridge('tok', {
      appRef: 'team-bot',
      projectRef: 'proj-1',
      executorEndpointId: 'codex',
      projectGrant: 'workspace_write',
    });
    assert.equal(postCount, 1);
    assert.equal(afterConnect.connections.length, 1);
    assert.equal(isBridgeListenerLive(afterConnect.connections[0]!.listenerStatus), true);
    assert.equal(isBridgeListenerLive('unknown'), false);

    const afterDisconnect = await disconnectLarkBridge('tok', 'bind-1', afterConnect.revision);
    assert.equal(afterDisconnect.connections.length, 0);
  } finally {
    globalThis.fetch = saved;
  }
});

test('connectLarkBridge reports unconfirmed readback without automatic retry', async () => {
  const saved = globalThis.fetch;
  let posts = 0;
  try {
    globalThis.fetch = async (_input, init) => {
      if ((init?.method ?? 'GET') === 'POST') {
        posts++;
        return Response.json({ ok: true });
      }
      return Response.json({ ok: true, revision: 3, app_steward_binding_id: null, connections: [], stop_recoveries: [] });
    };
    await assert.rejects(
      () => connectLarkBridge('tok', {
        appRef: 'team-bot',
        projectRef: 'proj-1',
        executorEndpointId: 'codex',
        projectGrant: 'workspace_read',
      }),
      /bridge_readback_unconfirmed|could not be confirmed/i,
    );
    assert.equal(posts, 1);
  } finally {
    globalThis.fetch = saved;
  }
});

test('LoopxLarkBridgeSettings renders steward + goal connections, inline disconnect, and unavailable Core state', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let disconnected = false;

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
        return Response.json({
          ok: true,
          revision: disconnected ? 8 : 7,
          app_steward_binding_id: disconnected ? null : 'bind-steward',
          connections: disconnected
            ? []
            : [{
                binding_id: 'bind-steward',
                app_ref: 'team-steward',
                context_kind: 'steward',
                project_ref: 'proj-team',
                project_title: 'Team Steward',
                context_available: true,
                executor_endpoint_id: 'codex',
                grant: 'workspace_write',
                audience: 'owner',
                group_count: 1,
                goal_count: 2,
                listener_status: 'listening',
                pending_count: 0,
                recovery_count: 0,
                managed_steward: {
                  available: true,
                  prepared: true,
                  scheduling_enabled: true,
                  goal_active: true,
                  goal_id: 'steward-agent-1',
                  agent_id: 'steward',
                  monitor: {
                    todo_id: 'todo_mon_1',
                    status: 'open',
                    cadence_minutes: 360,
                    next_due_at: '2026-12-05T06:00:00Z',
                    last_checked_at: '2026-12-05T00:00:00Z',
                  },
                },
              }],
          stop_recoveries: [],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
        return Response.json({
          ok: true,
          connections: [{
            connection_id: 'gc-1',
            app_ref: 'team-bot',
            app_label: 'Team Bot',
            chat_name: 'Digital Employee Sync',
            enabled: true,
            goal_id: 'goal-1',
            goal_title: 'Workbench Delivery',
            agent_id: 'codex',
            conversation_kind: 'goal',
            session_bound: true,
            ingress_mode: 'session_queue',
            reply_mode: 'topic_reply',
            topic_name: 'Topic',
            topic_setup_required: false,
            reply_ready: true,
            listener_status: 'listening',
            event_count: 4,
            replied_count: 4,
          }],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations?response=minimal') && method === 'DELETE') {
        disconnected = true;
        return Response.json({ ok: true });
      }
      if (url.includes('/api/chat/lark/apps')) {
        return Response.json({ ok: true, apps: [{ app_ref: 'team-bot', label: 'Team Bot', brand: 'feishu', active: true, ready: true }] });
      }
      if (url.endsWith('/api/loopx/api/chat/projects')) {
        return Response.json({ ok: true, projects: [{ project_ref: 'proj-team', title: 'Team Steward', grant: 'workspace_write' }] });
      }
      if (url.endsWith('/api/loopx/api/chat/capabilities')) {
        return Response.json({ ok: true, adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true }], lark_cli: { available: true } });
      }
      throw new Error(`unexpected ${method} ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false, onManageNotify: () => {} }));
      await tick();
      await tick();
    });

    const renderedText = textOf(renderer!.root);
    assert.ok(renderedText.includes('Team Steward'));
    assert.ok(renderedText.includes('Digital Employee Sync'));
    assert.ok(renderedText.includes(t('loopx.bridge.stewardMonitor', '6h')));
    assert.ok(renderedText.includes(t('loopx.bridge.replyReady')));

    const disconnectBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.bridge.disconnect'));
    assert.ok(disconnectBtn);
    await act(async () => {
      disconnectBtn.props.onClick();
      await tick();
    });
    const confirmBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.bridge.disconnectConfirmBtn'));
    assert.ok(confirmBtn);
    await act(async () => {
      confirmBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.empty')));
    renderer!.unmount();

    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: true, onManageNotify: () => {} }));
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.coreDown')));
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('disconnectLarkBridge fails closed on missing connections or truncated JSON and retains last known UI state', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;

  const existingRow = {
    binding_id: 'bind-1',
    app_ref: 'team-bot',
    context_kind: 'project',
    project_ref: 'proj-1',
    project_title: 'LoopX Core',
    context_available: true,
    executor_endpoint_id: 'codex',
    grant: 'workspace_write',
    audience: 'owner',
    group_count: 0,
    goal_count: 1,
    listener_status: 'listening',
    pending_count: 0,
    recovery_count: 0,
  };

  try {
    // 1. Valid readback still containing binding -> bridge_disconnect_unconfirmed (maybeApplied=true)
    let deleteCount = 0;
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (method === 'DELETE') {
        deleteCount++;
        return Response.json({ ok: true });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return Response.json({ ok: true, revision: 2, app_steward_binding_id: null, connections: [existingRow], stop_recoveries: [] });
      }
      return Response.json({ ok: true, connections: [] });
    };
    await assert.rejects(
      () => disconnectLarkBridge('tok', 'bind-1', 1),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'bridge_disconnect_unconfirmed' && err.maybeApplied === true,
    );
    assert.equal(deleteCount, 1);

    // 2. HTTP 200 with valid revision but missing connections array -> bridge_invalid_readback (must NOT confirm disconnect)
    deleteCount = 0;
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (method === 'DELETE') {
        deleteCount++;
        return Response.json({ ok: true });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return Response.json({ ok: true, revision: 2, app_steward_binding_id: null });
      }
      return Response.json({ ok: true, connections: [] });
    };
    await assert.rejects(
      () => disconnectLarkBridge('tok', 'bind-1', 1),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'bridge_invalid_readback' && err.maybeApplied === true,
    );
    assert.equal(deleteCount, 1);

    // 3. HTTP 200 with truncated JSON body -> bridge_invalid_response (must NOT confirm disconnect)
    deleteCount = 0;
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (method === 'DELETE') {
        deleteCount++;
        return Response.json({ ok: true });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return new Response('{"ok":true,"revision":2,"connections":[', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return Response.json({ ok: true, connections: [] });
    };
    await assert.rejects(
      () => disconnectLarkBridge('tok', 'bind-1', 1),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'bridge_invalid_response' && err.maybeApplied === true,
    );
    assert.equal(deleteCount, 1);

    // 4. Component readback failure retains previously visible connection and displays error without clearing to empty state
    let readCount = 0;
    let uiDeleteCount = 0;
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
        readCount++;
        if (readCount === 1) {
          return Response.json({ ok: true, revision: 5, app_steward_binding_id: null, connections: [existingRow], stop_recoveries: [] });
        }
        return Response.json({ ok: true, revision: 6, app_steward_binding_id: null });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations?response=minimal') && method === 'DELETE') {
        uiDeleteCount++;
        return Response.json({ ok: true });
      }
      if (url.includes('/api/chat/lark/apps')) return Response.json({ ok: true, apps: [] });
      if (url.endsWith('/api/loopx/api/chat/projects')) return Response.json({ ok: true, projects: [] });
      if (url.endsWith('/api/loopx/api/chat/capabilities')) return Response.json({ ok: true, adapters: [], lark_cli: { available: true } });
      throw new Error(`unexpected ${method} ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false, onManageNotify: () => {} }));
      await tick();
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes('LoopX Core'));

    const disconnectBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.bridge.disconnect'));
    assert.ok(disconnectBtn);
    await act(async () => {
      disconnectBtn.props.onClick();
      await tick();
    });
    const confirmBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.bridge.disconnectConfirmBtn'));
    assert.ok(confirmBtn);
    await act(async () => {
      confirmBtn.props.onClick();
      await tick();
      await tick();
    });

    const afterText = textOf(renderer!.root);
    assert.equal(uiDeleteCount, 1);
    assert.ok(afterText.includes('LoopX Core'), 'last known connection must remain visible on readback failure');
    assert.ok(!afterText.includes(t('loopx.bridge.empty')), 'UI must not fall back to empty state on incomplete readback');
    assert.ok(afterText.includes('incomplete Lark Bridge settings response'), 'UI must surface readback failure error');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});


const SAMPLE_PLAN_ID = 'a'.repeat(64);
const BINDING = 'a1b2c3d4e5f6a1b2c3d4e5f6';
const DAILY_SCHEDULE = {
  schema_version: 'periodic_report_schedule_v0',
  schedule_id: 'steward-report',
  timezone: 'Asia/Shanghai',
  rrule: 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0',
};

function byTestId(node: ReactTestInstance, id: string): ReactTestInstance[] {
  return node.findAll((n) => n.props['data-testid'] === id);
}

function findButton(node: ReactTestInstance, label: string): ReactTestInstance {
  const button = node.findAllByType('button').find((b) => textOf(b) === label);
  assert.ok(button, `no button "${label}"`);
  return button;
}

/**
 * Core's steward endpoints as Core answers them: a bare 400 for every refused notification change,
 * no route readiness anywhere, and a monitor that keeps its due time after it is paused.
 */
function stewardCore() {
  const state = {
    ownerEnabled: false,
    ownerRevision: 2,
    ownerRefuse400: false,
    ownerPosts: 0,
    prepared: true,
    monitorEnabled: false,
    monitorCadence: 60,
    monitorBodies: [] as Array<Record<string, unknown>>,
    reportEnabled: false,
    reportConfigured: true,
    reportSchedule: DAILY_SCHEDULE as Record<string, unknown>,
    reportPending409: false,
    reportStopUnconfirmed: false,
    reportRefusesCancel: false,
    reportBodies: [] as Array<Record<string, unknown>>,
  };
  const payload = () => ({
    ok: true,
    revision: 9,
    app_steward_binding_id: BINDING,
    connections: [{
      binding_id: BINDING,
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
        last_checked_at: 1765180000,
        error_code: null,
        pending_count: 1,
        unconfirmed_count: 0,
        failed_count: 0,
        source_coverage: { goal_count: 2, read_goal_count: 2, unavailable_goal_count: 0 },
        source_failures: [],
      },
      managed_steward: {
        available: true,
        prepared: state.prepared,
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
    }],
    stop_recoveries: [],
  });
  let reads = 0;
  const fetch = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
      reads++;
      return Response.json(payload());
    }
    if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
      return Response.json({ ok: true, connections: [] });
    }
    if (url.endsWith('/api/loopx/api/chat/goal-channel/targets')) {
      return Response.json({ ok: true, targets: [] });
    }
    if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/owner-notifications') && method === 'POST') {
      state.ownerPosts++;
      if (state.ownerRefuse400) {
        return Response.json(
          { ok: false, error: 'Notification settings could not be changed. Refresh the connection and verify the original private Chat.' },
          { status: 400 },
        );
      }
      state.ownerEnabled = body.enabled === true;
      state.ownerRevision += 1;
      return Response.json(payload());
    }
    if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/managed-steward/monitor') && method === 'POST') {
      state.monitorBodies.push(body);
      if (body.execute === false) {
        return Response.json({ ok: true, applied: false, plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: SAMPLE_PLAN_ID } });
      }
      state.monitorEnabled = body.operation === 'enable';
      if (typeof body.cadence_minutes === 'number') state.monitorCadence = body.cadence_minutes;
      return Response.json({ ok: true, applied: true, plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: SAMPLE_PLAN_ID } });
    }
    if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/managed-steward/report') && method === 'POST') {
      state.reportBodies.push(body);
      if (state.reportPending409) {
        return Response.json(
          { ok: false, error_code: 'managed_steward_report_pending', error: 'The frozen report still awaits verified delivery.' },
          { status: 409 },
        );
      }
      if (body.execute === false) {
        return Response.json({ ok: true, applied: false, plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: SAMPLE_PLAN_ID } });
      }
      let stopStatus: string | undefined;
      if (body.operation === 'cancel' && !state.reportRefusesCancel) {
        state.reportEnabled = false;
        state.reportConfigured = false;
      }
      if (body.operation === 'cancel' && state.reportStopUnconfirmed) stopStatus = 'unconfirmed';
      if (body.operation === 'enable') {
        state.reportEnabled = true;
        state.reportConfigured = true;
        if (body.schedule) state.reportSchedule = body.schedule as Record<string, unknown>;
      }
      return Response.json({
        ok: true,
        applied: true,
        ...(stopStatus ? { stop_status: stopStatus } : {}),
        plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: SAMPLE_PLAN_ID },
      });
    }
    throw new Error(`unexpected ${method} ${url}`);
  };
  return { state, fetch, reads: () => reads };
}

test('steward writes go preview then apply with Core readback and are never retried; a cancel with an unconfirmed stop still hands back its snapshot', async () => {
  const saved = globalThis.fetch;
  const core = stewardCore();
  try {
    globalThis.fetch = core.fetch;

    // 1. owner_attention as Core sends it: no route readiness, so none is invented
    const snap = await fetchLarkBridgeSnapshot('tok');
    const attn = snap.connections[0]!.ownerAttention!;
    assert.equal(attn.available, true);
    assert.equal(attn.enabled, false);
    assert.equal(attn.revision, 2);
    assert.equal(attn.pendingCount, 1);
    assert.equal(attn.failedCount, 0);
    assert.equal(attn.sourceCoverage?.goalCount, 2);
    assert.equal('routeReady' in attn, false);

    // 2. Owner notifications: one POST, confirmed by the revision that comes back
    const afterOwner = await setStewardOwnerNotifications('tok', { bindingId: BINDING, bindingRevision: 9, revision: 2, enabled: true });
    assert.equal(core.state.ownerPosts, 1);
    assert.equal(afterOwner.connections[0]!.ownerAttention?.enabled, true);
    assert.equal(afterOwner.connections[0]!.ownerAttention?.revision, 3);

    // 3. Monitor: what is not valid never reaches Core; apply carries the plan the preview returned
    await assert.rejects(
      () => previewStewardMonitor('tok', { bindingId: BINDING, operation: 'enable', cadenceMinutes: 10 }),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'invalid_cadence_minutes',
    );
    assert.equal(core.state.monitorBodies.length, 0);
    const monitorPreview = await previewStewardMonitor('tok', { bindingId: BINDING, operation: 'enable', cadenceMinutes: 120 });
    await assert.rejects(
      () => applyStewardMonitor('tok', { bindingId: BINDING, operation: 'enable', cadenceMinutes: 120, planId: 'not-a-plan' }),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'invalid_plan_id',
    );
    assert.equal(core.state.monitorBodies.length, 1, 'an apply without a verified plan sends nothing');
    const afterMonitor = await applyStewardMonitor('tok', {
      bindingId: BINDING,
      operation: 'enable',
      cadenceMinutes: 120,
      planId: monitorPreview.planId,
    });
    assert.deepEqual(core.state.monitorBodies.map((body) => body.execute), [false, true]);
    assert.equal(core.state.monitorBodies[1]!.plan_id, SAMPLE_PLAN_ID);
    assert.equal(afterMonitor.snapshot.connections[0]!.managedSteward?.monitor?.cadenceMinutes, 120);

    // 4. Report: 409 managed_steward_report_pending is surfaced once, without a retry
    core.state.reportPending409 = true;
    await assert.rejects(
      () => previewStewardReport('tok', { bindingId: BINDING, operation: 'enable', schedule: DAILY_SCHEDULE }),
      (err: unknown) => err instanceof LarkBridgeError && err.status === 409 && err.code === 'managed_steward_report_pending',
    );
    assert.equal(core.state.reportBodies.length, 1);
    core.state.reportPending409 = false;
    const reportPreview = await previewStewardReport('tok', { bindingId: BINDING, operation: 'enable', schedule: DAILY_SCHEDULE });
    const afterReport = await applyStewardReport('tok', {
      bindingId: BINDING,
      operation: 'enable',
      schedule: DAILY_SCHEDULE,
      planId: reportPreview.planId,
    });
    assert.equal(afterReport.stopUnconfirmed, false);
    assert.equal(afterReport.snapshot.connections[0]!.managedSteward?.report?.enabled, true);

    // 5. A cancel whose run has not confirmed it stopped still cancelled the plan: the snapshot shows that
    core.state.reportStopUnconfirmed = true;
    const cancelPreview = await previewStewardReport('tok', { bindingId: BINDING, operation: 'cancel' });
    const afterCancel = await applyStewardReport('tok', { bindingId: BINDING, operation: 'cancel', planId: cancelPreview.planId });
    assert.equal(afterCancel.applied, true);
    assert.equal(afterCancel.stopStatus, 'unconfirmed');
    assert.equal(afterCancel.stopUnconfirmed, true);
    assert.equal(afterCancel.snapshot.connections[0]!.managedSteward?.report?.enabled, false);

    // 6. Readback that does not show the change is still refused, open stop or not
    core.state.reportEnabled = true;
    core.state.reportConfigured = true;
    core.state.reportRefusesCancel = true;
    await assert.rejects(
      () => applyStewardReport('tok', { bindingId: BINDING, operation: 'cancel', planId: cancelPreview.planId }),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'steward_report_readback_unconfirmed',
    );
    assert.equal(core.state.reportBodies.filter((body) => body.execute === true).length, 3, 'three applies, one per call');

    // 7. A schedule line names the weekday in the words on screen when the page asks for it
    const weekly = { ...DAILY_SCHEDULE, rrule: 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0' };
    assert.equal(formatStewardReportScheduleText(weekly), 'MO 09:00 (Asia/Shanghai)');
    assert.equal(formatStewardReportScheduleText(weekly, (day) => (day === 'MO' ? '周一' : day)), '周一 09:00 (Asia/Shanghai)');
  } finally {
    globalThis.fetch = saved;
  }
});

test('owner notification recovery, read-only legacy monitors and unconfirmed report stops on Notifications', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const core = stewardCore();
  let renderer: ReactTestRenderer | undefined;
  const navigated: string[] = [];

  // A daemon without quiet hours, so the push group stays out of the way of this test.
  const fakeApi = {
    pushSettings: async () => ({ enabled: false, recipient: 'ou_demo', baseUrl: '', waiting: true, failure: true, notice: true, scheduled: false }),
    savePushSettings: async (next: unknown) => next,
    pushStatus: async () => ({ cli: true, botReady: true, recipient: 'ou_demo', reason: null, records: [], dropped: 0 }),
    // No quiet hours on this daemon: its held list is a 404, which the page takes as absent.
    pushHeld: async () => {
      throw new ApiError('not found', {}, 404);
    },
    feishuSettings: async () => ({ enabled: false, agent: 'pi', cwd: '/demo', owner: 'ou_owner', echoWeb: false }),
  } as unknown as Api;

  const settle = async () => {
    await tick();
    await tick();
    await tick();
  };

  try {
    globalThis.fetch = core.fetch;
    await act(async () => {
      renderer = create(
        React.createElement(NotificationsSettings, {
          api: fakeApi,
          token: 'tok',
          goals: [],
          notifications: [],
          failed: false,
          onChanged: () => {},
          focusSection: 'steward',
          onNavigate: (path: string) => navigated.push(path),
        }),
      );
      await settle();
    });
    const root = renderer!.root;
    const ownerSwitch = () =>
      root.find((n) => n.type === 'button' && n.props.role === 'switch' && n.props['aria-label'] === t('loopx.bridge.ownerNotify.switchAria', 'Demo Workspace'));
    const health = () => textOf(byTestId(root, `steward-owner-notify-${BINDING}`)[0]!);

    // Core's 400 is the same for a stale revision, a changed binding and a missing private-chat route.
    // The page does not claim to know which: it says the change was refused and reads the connection again.
    core.state.ownerRefuse400 = true;
    const readsBefore = core.reads();
    assert.equal(ownerSwitch().props['aria-checked'], false);
    await act(async () => {
      ownerSwitch().props.onClick();
      await settle();
    });
    assert.equal(core.state.ownerPosts, 1, 'a refused change is not retried');
    assert.equal(core.reads(), readsBefore + 1, 'the connection is read again after Core refuses');
    assert.equal(ownerSwitch().props['aria-checked'], false);
    assert.ok(health().includes(t('loopx.bridge.ownerNotify.enableRefused')), health());
    assert.ok(textOf(root).includes('Notification settings could not be changed'), "Core's own reason stays on screen");

    // The next attempt lands, and the hint leaves with it
    core.state.ownerRefuse400 = false;
    await act(async () => {
      ownerSwitch().props.onClick();
      await settle();
    });
    assert.equal(core.state.ownerPosts, 2);
    assert.equal(ownerSwitch().props['aria-checked'], true);
    assert.equal(health().includes(t('loopx.bridge.ownerNotify.enableRefused')), false, health());

    const monitorPanel = byTestId(root, `steward-monitor-controls-${BINDING}`)[0]!;
    assert.ok(textOf(monitorPanel).includes(t('loopx.bridge.stewardMonitorPaused')));
    assert.equal(monitorPanel.findAllByType('input').length, 0);
    assert.equal(monitorPanel.findAllByType('button').length, 0);
    assert.equal(core.state.monitorBodies.length, 0);

    // A weekly report is confirmed as a weekday, not as its rule code
    await act(async () => {
      findButton(root, t('loopx.bridge.reportControl.configure')).props.onClick();
      await tick();
    });
    await act(async () => {
      root.find((n) => n.type === 'select' && String(n.props.id ?? '').endsWith('-rep-freq')).props.onChange({ target: { value: 'WEEKLY' } });
      await tick();
    });
    await act(async () => {
      findButton(root, t('loopx.bridge.reportControl.enable')).props.onClick();
      await settle();
    });
    const reportConfirm = byTestId(root, 'steward-report-confirm')[0]!;
    const monday = `${t('loopx.bridge.reportControl.day.MO')} 09:00 (Asia/Shanghai)`;
    assert.ok(textOf(reportConfirm).includes(t('loopx.bridge.reportControl.confirmEnable', monday)), textOf(reportConfirm));
    assert.equal(textOf(reportConfirm).includes('MO 09:00'), false, textOf(reportConfirm));
    await act(async () => {
      findButton(reportConfirm, t('loopx.bridge.previewConfirm')).props.onClick();
      await settle();
    });
    assert.equal(core.state.reportEnabled, true);
    assert.equal(core.state.reportBodies.at(-1)!.execute, true);
    assert.equal((core.state.reportBodies.at(-1)!.schedule as { rrule: string }).rrule, 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0');
    const reportHead = () => textOf(byTestId(root, `steward-report-controls-${BINDING}`)[0]!.find((n) => n.props.className === 'steward-control-title-group'));
    assert.ok(reportHead().includes(monday), reportHead());

    // A cancel whose run has not confirmed it stopped is still a cancelled plan: the page adopts that first, then says what is open
    core.state.reportStopUnconfirmed = true;
    await act(async () => {
      findButton(root, t('loopx.bridge.reportControl.cancel')).props.onClick();
      await settle();
    });
    await act(async () => {
      findButton(byTestId(root, 'steward-report-confirm')[0]!, t('loopx.bridge.previewConfirm')).props.onClick();
      await settle();
    });
    assert.equal(core.state.reportEnabled, false);
    assert.equal(byTestId(root, 'steward-report-confirm').length, 0, 'the confirmation closes once the plan is cancelled');
    assert.ok(reportHead().includes(t('loopx.bridge.reportControl.notEnabled')), reportHead());
    assert.equal(textOf(byTestId(root, 'steward-report-notice')[0]!), t('loopx.bridge.reportControl.stopUnconfirmed'));
    assert.equal(root.findAll((n) => n.props.role === 'alert').length, 0, 'an applied cancel is not an error');

    // A binding whose steward identity is not prepared says so instead of hiding its schedule controls
    core.state.prepared = false;
    await act(async () => {
      findButton(root, t('loopx.bridge.refresh')).props.onClick();
      await settle();
    });
    const stateLine = byTestId(root, `steward-schedule-state-${BINDING}`);
    assert.equal(stateLine.length, 1);
    assert.equal(textOf(stateLine[0]!), t('loopx.bridge.stewardNotPrepared'));
    assert.equal(byTestId(root, `steward-monitor-controls-${BINDING}`).length, 0);
    assert.equal(byTestId(root, `steward-report-controls-${BINDING}`).length, 0);
    assert.equal(ownerSwitch().props.disabled, false, 'automatic notifications do not wait for the prepared identity');

    // With a steward binding to look at, the bridge page is one step away
    byTestId(root, 'notifications-manage-bridge')[0]!.props.onClick();
    assert.deepEqual(navigated, ['feishu-integrations/bridge']);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('the bridge page states how a steward binding stands and points at its notifications; a paused monitor has no next wakeup', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const core = stewardCore();
  let renderer: ReactTestRenderer | undefined;
  const navigated: string[] = [];

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.includes('/api/chat/lark/apps')) return Response.json({ ok: true, apps: [] });
      if (url.endsWith('/api/loopx/api/chat/projects')) return Response.json({ ok: true, projects: [] });
      if (url.endsWith('/api/loopx/api/chat/capabilities')) return Response.json({ ok: true, adapters: [], lark_cli: { available: true } });
      return core.fetch(input, init);
    };
    const mount = async () => {
      await act(async () => {
        renderer = create(
          React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false, onManageNotify: () => navigated.push('notifications/steward') }),
        );
        await tick();
        await tick();
      });
      return renderer!.root;
    };

    core.state.ownerEnabled = true;
    core.state.monitorEnabled = true;
    let root = await mount();
    const summary = () => textOf(byTestId(root, `steward-notify-summary-${BINDING}`)[0]!);
    assert.ok(summary().includes(t('loopx.bridge.stripOwnerNotifyOn')), summary());
    assert.ok(summary().includes(t('loopx.bridge.stewardMonitor', '1h')), summary());
    assert.ok(summary().includes(t('loopx.bridge.nextWakeup', formatDateTime('2026-12-09T02:00:00Z'))), summary());
    assert.ok(summary().includes(`${t('loopx.bridge.reportControl.label')} · ${t('loopx.bridge.reportControl.paused')}`), summary());
    // The writes live on the Notifications page: nothing here can change a notification setting.
    assert.equal(root.findAll((n) => n.props.role === 'switch').length, 0);
    assert.equal(root.findAllByType('input').length, 0);
    assert.equal(root.findAll((n) => String(n.props['data-testid'] ?? '').startsWith('steward-monitor-controls-')).length, 0);
    assert.equal(root.findAll((n) => String(n.props['data-testid'] ?? '').startsWith('steward-report-controls-')).length, 0);
    byTestId(root, `steward-manage-notify-${BINDING}`)[0]!.props.onClick();
    assert.deepEqual(navigated, ['notifications/steward']);
    renderer!.unmount();

    // Paused: Core still returns the monitor's due time; the page does not call it the next wakeup.
    core.state.monitorEnabled = false;
    root = await mount();
    assert.equal(summary().includes(t('loopx.bridge.stewardMonitorPaused')), true, summary());
    assert.equal(summary().includes(t('loopx.bridge.nextWakeup', 'x').slice(0, 4)), false, summary());
    renderer!.unmount();

    // Not prepared: the reason is on the row, and the notifications it can still change are one step away.
    core.state.prepared = false;
    root = await mount();
    assert.ok(summary().includes(t('loopx.bridge.stewardNotPrepared')), summary());
    byTestId(root, `steward-manage-notify-${BINDING}`)[0]!.props.onClick();
    assert.deepEqual(navigated, ['notifications/steward', 'notifications/steward']);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('StewardOverview bridge strip links to notifications and shows only the next active wakeup', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const core = stewardCore();

  try {
    globalThis.fetch = core.fetch;
    core.state.ownerEnabled = true;
    let opened = '';
    const render = async (snap: LarkBridgeSnapshot) => {
      await act(async () => {
        const view = React.createElement(StewardOverview, {
          token: 'tok',
          goals: [],
          attention: [],
          failure: null,
          loading: false,
          onChanged: () => {},
          onRetry: () => {},
          threads: [],
          onOpenThread: () => {},
          defaultAgent: 'codex',
          bridgeSnap: snap,
          onOpenLarkBridge: () => {},
          onOpenStewardNotify: () => {
            opened = 'notifications/steward';
          },
        });
        if (renderer) renderer.update(view);
        else renderer = create(view);
        await tick();
      });
      return textOf(renderer!.root.findByProps({ 'data-testid': 'steward-bridge-strip' }));
    };
    const paused = await fetchLarkBridgeSnapshot('tok');
    for (const invalid of [42, '  ', false]) {
      assert.throws(() => parsePrivateConnections({ revision: 1, connections: [], app_steward_binding_id: invalid }));
    }
    const stale = await render({ ...paused, appStewardBindingId: 'missing' });
    assert.equal(stale.includes(t('loopx.bridge.stripOwnerNotifyOn')), false);
    assert.equal(byTestId(renderer!.root, 'steward-bridge-owner-notify').length, 0);
    const legacyPaused = await render(paused);
    const notifyChip = renderer!.root.find((n) => n.props['data-testid'] === 'steward-bridge-owner-notify');
    assert.ok(textOf(notifyChip).includes(t('loopx.bridge.stripOwnerNotifyOn')));
    notifyChip.props.onClick();
    assert.equal(opened, 'notifications/steward');
    // The mock monitor is paused and still carries a due time: the strip says nothing about a next wakeup.
    const wakeup = t('loopx.bridge.nextWakeup', 'x').slice(0, 4);
    assert.equal(legacyPaused.includes(wakeup), false);

    core.state.monitorEnabled = true;
    const running = await fetchLarkBridgeSnapshot('tok');
    const legacyTime = t('loopx.bridge.nextWakeup', formatDateTime('2026-12-09T02:00:00Z'));
    assert.ok((await render(running)).includes(legacyTime));

    const upcoming = '2026-12-09T03:00:00Z';
    const native = parsePrivateConnections({ revision: running.revision, connections: [{
      binding_id: BINDING, app_ref: 'bot', project_ref: 'steward',
      managed_steward: {
        available: true, prepared: true, goal_active: true, scheduling_enabled: true,
        monitor: { todo_id: 'portfolio', status: 'blocked', next_due_at: '2026-12-09T02:00:00Z' },
        presets: [
          { preset_id: 'steward-portfolio-watch', available: true, enabled: false,
            status: 'blocked', next_due_at: '2026-12-09T02:00:00Z' },
          { preset_id: 'steward-stalled-pr-followthrough', available: true, enabled: true,
            status: 'open', next_due_at: '2026-12-09T04:00:00Z' },
          { preset_id: 'steward-delegation-followthrough', available: true, enabled: true,
            status: 'open', next_due_at: upcoming },
        ],
      },
    }] }).connections[0]!.managedSteward!;
    const [connection, ...others] = running.connections;
    const withSteward = (managedSteward: typeof native) => ({
      ...running,
      connections: [{ ...connection!, managedSteward }, ...others],
    });
    const mixed = await render(withSteward(native));
    assert.ok(mixed.includes(t('loopx.bridge.nextWakeup', formatDateTime(upcoming))), mixed);
    assert.equal(mixed.includes(legacyTime), false, mixed);
    const inactive = await render(withSteward({ ...native, goalActive: false }));
    assert.equal(inactive.includes(wakeup), false, inactive);
    const empty = await render(withSteward({ ...native, presets: [] }));
    assert.equal(empty.includes(wakeup), false, empty);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('private model switch preserves the grant and requires both saved selections on the same workspace', async () => {
  const saved = globalThis.fetch;
  const connection = { binding_id: 'original', app_ref: 'assistant', project_ref: 'notes', context_kind: 'project',
    audience: 'owner', context_available: true, grant: 'workspace_write', agent_targets: [] as unknown[],
    executor_endpoint_id: 'runtime', executor_model: 'new', executor_reasoning_effort: 'high' };
  let revision = 3;
  const input = { appRef: 'assistant', projectRef: 'notes', projectGrant: 'workspace_write' as const,
    executorEndpointId: 'runtime', change: { bindingId: 'original', revision, model: 'new', effort: 'high', hostId: null } };
  const writes: unknown[] = [];
  try {
    globalThis.fetch = async (path, init) => {
      if (init?.method === 'POST') {
        writes.push(JSON.parse(String(init.body)));
        return Response.json({ ok: true });
      }
      assert.match(String(path), /private-conversations\?view=settings$/);
      return Response.json({ revision, connections: [connection] });
    };
    revision++;
    await assert.rejects(connectLarkBridge('tok', input));
    revision--;
    connection.agent_targets.push({ target_ref: 'keep' });
    await assert.rejects(connectLarkBridge('tok', input));
    connection.agent_targets = [];
    connection.audience = 'group';
    await assert.rejects(connectLarkBridge('tok', input));
    assert.equal(writes.length, 0);
    connection.audience = 'owner';
    connection.executor_reasoning_effort = 'low';
    await assert.rejects(connectLarkBridge('tok', input), { code: 'bridge_readback_unconfirmed' });
    assert.deepEqual(writes, [{ binding_id: 'original', revision, app_ref: 'assistant', project_ref: 'notes', project_grant: 'workspace_write',
      context_kind: 'project', executor_endpoint_id: 'runtime', executor_model: 'new', executor_reasoning_effort: 'high' }]);
    connection.executor_reasoning_effort = 'high';
    const next = await connectLarkBridge('tok', input);
    assert.equal(next.connections[0].executorModel, 'new');
    assert.equal(next.connections[0].executorEffort, 'high');

    const requests: string[] = [];
    globalThis.fetch = async (_path, init) => {
      requests.push(init?.method ?? 'GET');
      return init?.method === 'POST'
        ? Response.json({ error_code: 'conversation_binding_conflict' }, { status: 409 })
        : Response.json({ revision, connections: [connection] });
    };
    await assert.rejects(connectLarkBridge('tok', input), {
      status: 409, code: 'conversation_binding_conflict', message: t('loopx.bridge.modelStale'), maybeApplied: false,
    });
    assert.deepEqual(requests, ['GET', 'POST']);
  } finally { globalThis.fetch = saved; }
});

test('Steward preferences reject a stale preview and preserve the fallback model and policy', async () => {
  const { readStewardModel, saveStewardModel } = await import('../src/loopx/executor-model');
  const saved = globalThis.fetch;
  const initial = { schema_version: 'steward_executor_machine_defaults_v1', executor_endpoint: 'first',
    selection_policy: 'flexible', eligible_endpoints: ['first', 'second'],
    endpoint_models: { first: { model: 'old', reasoning_effort: 'medium' } } };
  let config = initial, revision = 'newer', writes = 0;
  try {
    globalThis.fetch = async (path, init) => {
      assert.match(String(path), /hosts\/remote\/proxy\/loopx\/api\/chat\/machine-configuration/);
      if (String(path).endsWith('/preview')) return Response.json({ current_revision: revision, plan_revision: 'plan' });
      if (String(path).endsWith('/apply')) {
        const body = JSON.parse(String(init?.body));
        assert.equal(body.expected_plan_revision, 'plan');
        assert.equal(body.namespace, 'steward_executor');
        writes++;
        config = body.namespace_configuration;
        return Response.json({ transaction_id: 'receipt' });
      }
      return Response.json({ revision: 'first', machine_configuration: { namespaces: { steward_executor: config } } });
    };
    const source = await readStewardModel('tok', 'remote');
    const choice = { endpoint: 'second', model: 'new', effort: 'high' };
    await assert.rejects(saveStewardModel('tok', source, choice));
    assert.equal(writes, 0);
    revision = 'first';
    const after = await saveStewardModel('tok', source, choice);
    assert.equal(writes, 1);
    assert.deepEqual(after.config, { ...initial, executor_endpoint: 'second', executor_model: 'new', executor_reasoning_effort: 'high',
      endpoint_models: { ...initial.endpoint_models, second: { model: 'new', reasoning_effort: 'high' } } });
  } finally { globalThis.fetch = saved; }
});

for (const result of ['matching', 'wrong revision', 'wrong binding']) {
test(`project model and Goal groups survive slow, stale diagnostics followed by ${result} readback`, async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let finish!: (value: Response) => void;
  const diagnostics = new Promise<Response>(resolve => { finish = resolve; });
  let verify!: (value: Response) => void;
  const current = new Promise<Response>(resolve => { verify = resolve; });
  let checked = 0;
  const connection = { binding_id: 'notes', app_ref: 'assistant', project_ref: 'notes', project_title: 'Notes',
    context_kind: 'project', audience: 'owner', context_available: true, grant: 'workspace_read', agent_targets: [],
    executor_endpoint_id: 'runtime', executor_model: 'saved-model', executor_reasoning_effort: 'high' };
  try {
    globalThis.fetch = async (path, init) => {
      assert.equal(init?.method ?? 'GET', 'GET');
      if (String(path).endsWith('?view=settings')) return Response.json({ revision: 8, connections: [connection] });
      if (String(path).endsWith('/private-conversations')) return diagnostics;
      if (String(path).endsWith('?view=diagnostics&revision=8')) { checked++; return current; }
      return Response.json({ connections: [{ connection_id: 'group', goal_id: 'delivery',
        goal_title: 'Delivery', chat_name: 'Team updates', listener_status: 'listening' }] });
    };
    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: undefined, failed: false, onManageNotify: () => {} }));
      await tick();
    });
    assert.match(textOf(renderer!.root), /saved-model · high/);
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.checking')));
    await act(async () => {
      finish(Response.json({ revision: 7, connections: [{ ...connection, executor_model: 'obsolete' }] }));
      await tick();
    });
    assert.match(textOf(renderer!.root), /saved-model · high/);
    assert.doesNotMatch(textOf(renderer!.root), /obsolete/);
    assert.match(textOf(renderer!.root), /Team updates/);
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.checking')));
    assert.equal(checked, 1);
    await act(async () => {
      verify(Response.json({ revision: result === 'wrong revision' ? 7 : 8,
        connections: [{ binding_id: result === 'wrong binding' ? 'other' : 'notes', listener_status: 'listening' }] }));
      await tick();
    });
    assert.match(textOf(renderer!.root), /Team updates/);
    assert.match(textOf(renderer!.root), /saved-model · high/);
    assert.equal(textOf(renderer!.root).includes(t('loopx.bridge.checking')), result !== 'matching');
    if (result !== 'matching') assert.ok(renderer!.root.findAllByProps({ role: 'alert' }).length);
  } finally { renderer?.unmount(); globalThis.fetch = saved; }
});
}

test('Steward settings load independently of any Lark integration', async () => {
  const { StewardSettings } = await import('../src/components/ExecutorModelEditor');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const calls: string[] = [];
  try {
    globalThis.fetch = async url => {
      const route = String(url).split('/').at(-1)!;
      calls.push(route);
      if (route === 'capabilities') return Response.json({ adapters: [{ available: true, agent_id: 'local', display_name: 'Local' }] });
      if (route === 'machine-configuration') return Response.json({ revision: 'current', machine_configuration: {
        namespaces: { steward_executor: { executor_endpoint: 'local', executor_model: 'model', executor_reasoning_effort: 'high' } },
      } });
      if (route === 'agent-model-options') return Response.json({ agent_id: 'local', supported: true, model: {
        options: [{ value: 'model', label: 'Available model', reasoning_efforts: ['high'] }],
      } });
      throw new Error('unexpected request');
    };
    await act(async () => {
      renderer = create(React.createElement(StewardSettings, { hostId: null, onNavigate() {} }));
      await tick();
    });
    assert.deepEqual(calls.sort(), ['agent-model-options', 'capabilities', 'machine-configuration']);
    assert.match(textOf(renderer!.root), /Available model/);
    assert.match(textOf(renderer!.root), /high/);
    assert.equal(textOf(renderer!.root).includes(t('actions.save')), false);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('refresh inside the project editor reloads a replaced binding without writing the old selection', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let revision = 1;
  let writes = 0;
  try {
    globalThis.fetch = async (path, init) => {
      if (String(path).endsWith('/capabilities')) return Response.json({ adapters: [] });
      if (init?.method === 'POST') writes++;
      if (String(path).includes('/private-conversations')) return Response.json({ revision, connections: [{
        binding_id: 'binding-' + revision, app_ref: 'assistant', project_ref: 'notes', project_title: 'Notes',
        context_kind: 'project', audience: 'owner', context_available: true, grant: 'workspace_read', agent_targets: [],
        executor_endpoint_id: 'local', executor_model: 'model-' + revision, executor_reasoning_effort: 'high',
      }] });
      return Response.json({ connections: [] });
    };
    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: undefined, failed: false, onManageNotify: () => {} }));
      await tick();
    });
    const root = renderer!.root;
    await act(async () => { findButton(root, t('pickers.modelAndEffort')).props.onClick(); await tick(); });
    const editor = root.findByProps({ className: 'bridge-model-editor' });
    assert.match(textOf(root), /model-1/);
    revision++;
    await act(async () => { findButton(editor, t('loopx.bridge.refresh')).props.onClick(); await tick(); });
    assert.match(textOf(root), /model-2/);
    assert.doesNotMatch(textOf(root), /model-1/);
    assert.equal(writes, 0);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('parsePrivateConnections and readBridgeDiagnostics project secret-free stewardVoice diagnostics on Steward bindings only', async () => {
  const saved = globalThis.fetch;
  try {
    const settingsOnly = parsePrivateConnections({
      revision: 7,
      app_steward_binding_id: 'bind-steward',
      connections: [
        {
          binding_id: 'bind-steward',
          app_ref: 'personal-steward',
          context_kind: 'steward',
          project_ref: 'proj-steward',
          project_title: 'Steward Workspace',
          context_available: true,
          executor_endpoint_id: 'codex',
          grant: 'portfolio_read',
          audience: 'owner',
        },
        {
          binding_id: 'bind-project',
          app_ref: 'personal-assistant',
          context_kind: 'project',
          project_ref: 'proj-notes',
          project_title: 'Notes',
          context_available: true,
          executor_endpoint_id: 'codex',
          grant: 'workspace_read',
          audience: 'owner',
        },
      ],
    });
    assert.equal(settingsOnly.connections[0]!.stewardVoice, null);
    assert.equal(settingsOnly.connections[1]!.stewardVoice, null);

    globalThis.fetch = async (path) => {
      assert.match(String(path), /private-conversations\?view=diagnostics&revision=7$/);
      return Response.json({
        ok: true,
        revision: 7,
        connections: [
          {
            binding_id: 'bind-steward',
            listener_status: 'listening',
            pending_count: 0,
            recovery_count: 0,
            steward_voice: {
              enabled: true,
              provider: 'doubao',
              profile_matched: true,
              credential_configured: true,
              ready: true,
            },
          },
          {
            binding_id: 'bind-project',
            listener_status: 'listening',
            pending_count: 0,
            recovery_count: 0,
          },
        ],
        stop_recoveries: [],
      });
    };

    const merged = await readBridgeDiagnostics('tok', settingsOnly);
    assert.deepEqual(merged.connections[0]!.stewardVoice, {
      enabled: true,
      provider: 'doubao',
      profileMatched: true,
      credentialConfigured: true,
      ready: true,
    });
    assert.equal(merged.connections[1]!.stewardVoice, null);
  } finally {
    globalThis.fetch = saved;
  }
});
