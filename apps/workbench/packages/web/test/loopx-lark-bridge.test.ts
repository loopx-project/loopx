import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import {
  LarkBridgeError,
  connectLarkBridge,
  disconnectLarkBridge,
  fetchLarkBridgeSnapshot,
  isBridgeListenerLive,
} from '../src/loopx/lark-bridge';
import { LoopxLarkBridgeSettings } from '../src/components/LoopxLarkBridgeSettings';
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
