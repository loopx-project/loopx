import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import {
  LarkBridgeError,
  configureStewardMonitor,
  configureStewardReport,
  connectLarkBridge,
  disconnectLarkBridge,
  fetchLarkBridgeSnapshot,
  isBridgeListenerLive,
  setStewardOwnerNotifications,
} from '../src/loopx/lark-bridge';
import { LoopxLarkBridgeSettings } from '../src/components/LoopxLarkBridgeSettings';
import { StewardOverview } from '../src/components/StewardOverview';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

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
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false }));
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
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: true }));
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
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false }));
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

test('setStewardOwnerNotifications, configureStewardMonitor, and configureStewardReport enforce Core readback and never auto-retry', async () => {
  const saved = globalThis.fetch;
  let ownerPosts = 0;
  let monitorBodies: Array<Record<string, unknown>> = [];
  let reportBodies: Array<Record<string, unknown>> = [];
  let ownerEnabled = false;
  let ownerRevision = 2;
  let monitorEnabled = false;
  let monitorCadence = 60;
  let reportEnabled = false;
  let reportPending409 = false;
  let reportStopUnconfirmed = false;

  const makeSnapshot = () => ({
    ok: true,
    revision: 9,
    app_steward_binding_id: 'a1b2c3d4e5f6a1b2c3d4e5f6',
    connections: [{
      binding_id: 'a1b2c3d4e5f6a1b2c3d4e5f6',
      app_ref: 'demo-steward',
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
        enabled: ownerEnabled,
        revision: ownerRevision,
        last_checked_at: 1765180000,
        error_code: null,
        route_ready: true,
        pending_count: 1,
        unconfirmed_count: 0,
        failed_count: 0,
        source_coverage: { goal_count: 2, read_goal_count: 2, unavailable_goal_count: 0 },
        source_failures: [],
      },
      managed_steward: {
        available: true,
        prepared: true,
        scheduling_enabled: monitorEnabled,
        execution_available: true,
        goal_active: true,
        goal_id: 'steward-demo',
        agent_id: 'steward',
        monitor: {
          todo_id: 'todo_mon_1',
          status: monitorEnabled ? 'open' : 'paused',
          cadence_minutes: monitorCadence,
          next_due_at: '2026-12-08T09:00:00Z',
          last_checked_at: '2026-12-08T08:00:00Z',
        },
        report: {
          available: true,
          configured: true,
          enabled: reportEnabled,
          schedule: {
            schema_version: 'periodic_report_schedule_v0',
            schedule_id: 'steward-report',
            timezone: 'Asia/Shanghai',
            rrule: 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0',
          },
          next_due_at: '2026-12-09T01:00:00Z',
          delivery_status: 'delivered',
        },
      },
    }],
    stop_recoveries: [],
  });

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};

      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
        return Response.json(makeSnapshot());
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/owner-notifications') && method === 'POST') {
        ownerPosts++;
        assert.equal(body.binding_id, 'a1b2c3d4e5f6a1b2c3d4e5f6');
        assert.equal(body.binding_revision, 9);
        assert.equal(body.revision, ownerRevision);
        ownerEnabled = body.enabled === true;
        ownerRevision += 1;
        return Response.json(makeSnapshot());
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/managed-steward/monitor') && method === 'POST') {
        monitorBodies.push(body);
        if (body.execute === false) {
          return Response.json({
            ok: true,
            applied: false,
            plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: SAMPLE_PLAN_ID },
          });
        }
        assert.equal(body.plan_id, SAMPLE_PLAN_ID);
        monitorEnabled = body.operation === 'enable';
        if (typeof body.cadence_minutes === 'number') monitorCadence = body.cadence_minutes;
        return Response.json({
          ok: true,
          applied: true,
          plan: { schema_version: 'loopx_steward_monitor_plan_v0', plan_id: SAMPLE_PLAN_ID },
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/managed-steward/report') && method === 'POST') {
        reportBodies.push(body);
        if (reportPending409) {
          return Response.json(
            {
              ok: false,
              error_code: 'managed_steward_report_pending',
              error: 'The frozen report still awaits verified delivery.',
            },
            { status: 409 },
          );
        }
        if (body.execute === false) {
          return Response.json({
            ok: true,
            applied: false,
            plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: SAMPLE_PLAN_ID },
          });
        }
        assert.equal(body.plan_id, SAMPLE_PLAN_ID);
        reportEnabled = body.operation === 'enable';
        return Response.json({
          ok: true,
          applied: true,
          ...(reportStopUnconfirmed ? { stop_status: 'unconfirmed' } : {}),
          plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: SAMPLE_PLAN_ID },
        });
      }
      throw new Error(`unexpected ${method} ${url}`);
    };

    // 1. Parse full ownerAttention fields
    const snap = await fetchLarkBridgeSnapshot('tok');
    const attn = snap.connections[0]?.ownerAttention;
    assert.ok(attn);
    assert.equal(attn.available, true);
    assert.equal(attn.enabled, false);
    assert.equal(attn.revision, 2);
    assert.equal(attn.pendingCount, 1);
    assert.equal(attn.failedCount, 0);
    assert.equal(attn.routeReady, true);
    assert.equal(attn.sourceCoverage?.goalCount, 2);

    // 2. Toggle owner notifications with strict readback verification
    const afterOwner = await setStewardOwnerNotifications('tok', {
      bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6',
      bindingRevision: 9,
      revision: 2,
      enabled: true,
    });
    assert.equal(ownerPosts, 1);
    assert.equal(afterOwner.connections[0]?.ownerAttention?.enabled, true);
    assert.equal(afterOwner.connections[0]?.ownerAttention?.revision, 3);

    // 3. Configure monitor via preview -> apply + readback
    const afterMonitor = await configureStewardMonitor('tok', {
      bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6',
      operation: 'enable',
      cadenceMinutes: 120,
    });
    assert.equal(monitorBodies.length, 2);
    assert.equal(monitorBodies[0]?.execute, false);
    assert.equal(monitorBodies[1]?.execute, true);
    assert.equal(afterMonitor.snapshot.connections[0]?.managedSteward?.schedulingEnabled, true);
    assert.equal(afterMonitor.snapshot.connections[0]?.managedSteward?.monitor?.cadenceMinutes, 120);

    // Rejects invalid cadence before hitting network
    await assert.rejects(
      () => configureStewardMonitor('tok', { bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6', operation: 'enable', cadenceMinutes: 10 }),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'invalid_cadence_minutes',
    );
    assert.equal(monitorBodies.length, 2);

    // 4. Configure report via preview -> apply + readback
    const schedule = {
      schema_version: 'periodic_report_schedule_v0',
      schedule_id: 'steward-report',
      timezone: 'Asia/Shanghai',
      rrule: 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0',
    };
    const afterReport = await configureStewardReport('tok', {
      bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6',
      operation: 'enable',
      schedule,
    });
    assert.equal(reportBodies.length, 2);
    assert.equal(afterReport.snapshot.connections[0]?.managedSteward?.report?.enabled, true);

    // 5. 409 managed_steward_report_pending is surfaced cleanly without retry
    reportPending409 = true;
    const beforePendingCount = reportBodies.length;
    await assert.rejects(
      () => configureStewardReport('tok', { bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6', operation: 'enable', schedule }),
      (err: unknown) => err instanceof LarkBridgeError && err.status === 409 && err.code === 'managed_steward_report_pending',
    );
    assert.equal(reportBodies.length, beforePendingCount + 1, 'must not auto-retry 409 pending error');

    // 6. stop_status === 'unconfirmed' is surfaced explicitly
    reportPending409 = false;
    reportStopUnconfirmed = true;
    await assert.rejects(
      () => configureStewardReport('tok', { bindingId: 'a1b2c3d4e5f6a1b2c3d4e5f6', operation: 'cancel' }),
      (err: unknown) => err instanceof LarkBridgeError && err.code === 'managed_steward_report_stop_unconfirmed',
    );
  } finally {
    globalThis.fetch = saved;
  }
});

test('LoopxLarkBridgeSettings steward controls execute owner-notify toggle, monitor/report preview->confirm, and StewardBridgeStrip sync', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let ownerEnabled = false;
  let ownerRev = 1;
  let reportPending409 = false;
  let ownerCalls = 0;

  const makePrivate = () => ({
    ok: true,
    revision: 4,
    app_steward_binding_id: 'b1b2c3d4e5f6b1b2c3d4e5f6',
    connections: [{
      binding_id: 'b1b2c3d4e5f6b1b2c3d4e5f6',
      app_ref: 'demo-steward-bot',
      context_kind: 'steward',
      project_ref: 'proj-demo',
      project_title: 'Demo Steward',
      context_available: true,
      executor_endpoint_id: 'codex',
      grant: 'portfolio_read',
      audience: 'owner',
      group_count: 0,
      goal_count: 1,
      goal_scope: 'all_registered',
      listener_status: 'listening',
      pending_count: 0,
      recovery_count: 0,
      owner_attention: {
        available: true,
        enabled: ownerEnabled,
        revision: ownerRev,
        last_checked_at: 1765180000,
        error_code: null,
        route_ready: false,
        pending_count: 0,
        unconfirmed_count: 0,
        failed_count: 0,
      },
      managed_steward: {
        available: true,
        prepared: true,
        scheduling_enabled: true,
        execution_available: true,
        goal_active: true,
        goal_id: 'steward-demo',
        agent_id: 'steward',
        monitor: {
          todo_id: 'todo_mon_1',
          status: 'open',
          cadence_minutes: 60,
          next_due_at: '2026-12-08T09:00:00Z',
          last_checked_at: '2026-12-08T08:00:00Z',
        },
        report: {
          available: true,
          configured: true,
          enabled: true,
          schedule: {
            schema_version: 'periodic_report_schedule_v0',
            schedule_id: 'steward-report',
            timezone: 'Asia/Shanghai',
            rrule: 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0',
          },
          next_due_at: '2026-12-09T01:00:00Z',
          delivery_status: 'delivered',
        },
      },
    }],
    stop_recoveries: [],
  });

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations') && method === 'GET') {
        return Response.json(makePrivate());
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections') && method === 'GET') {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/owner-notifications') && method === 'POST') {
        ownerCalls++;
        ownerEnabled = body.enabled === true;
        ownerRev += 1;
        return Response.json(makePrivate());
      }
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations/managed-steward/report') && method === 'POST') {
        if (reportPending409) {
          return Response.json({ ok: false, error_code: 'managed_steward_report_pending', error: 'pending' }, { status: 409 });
        }
        return Response.json({
          ok: true,
          applied: body.execute === true,
          plan: { schema_version: 'loopx_steward_report_plan_v0', plan_id: SAMPLE_PLAN_ID },
        });
      }
      throw new Error(`unexpected ${method} ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(LoopxLarkBridgeSettings, { token: 'tok', failed: false }));
      await tick();
      await tick();
    });

    // Route-not-ready 1-line guidance is displayed when route_ready is false
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.ownerNotify.routeGuide')));

    // Toggle steward auto-notifications switch
    const toggle = renderer!.root.find(
      (n) => n.type === 'button' && n.props.role === 'switch' && n.props['aria-label'] === t('loopx.bridge.ownerNotify.switchAria', 'Demo Steward'),
    );
    assert.equal(toggle.props['aria-checked'], false);
    await act(async () => {
      toggle.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(ownerCalls, 1);
    assert.equal(toggle.props['aria-checked'], true);

    // 409 managed_steward_report_pending renders clear alert on pause/edit
    reportPending409 = true;
    const pauseReportBtn = renderer!.root.findAllByType('button').find((b) => textOf(b) === t('loopx.bridge.reportControl.pause'));
    assert.ok(pauseReportBtn);
    await act(async () => {
      pauseReportBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes(t('loopx.bridge.reportControl.pendingError')));
    renderer!.unmount();

    // StewardOverview bridge strip shows owner auto-notify state and clicks through to settings
    const snap = await fetchLarkBridgeSnapshot('tok');
    let openedStewardNotify = false;
    await act(async () => {
      renderer = create(
        React.createElement(StewardOverview, {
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
            openedStewardNotify = true;
          },
        }),
      );
      await tick();
    });
    const notifyChip = renderer!.root.find((n) => n.props['data-testid'] === 'steward-bridge-owner-notify');
    assert.ok(textOf(notifyChip).includes(t('loopx.bridge.stripOwnerNotifyOn')));
    notifyChip.props.onClick();
    assert.equal(openedStewardNotify, true);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});
