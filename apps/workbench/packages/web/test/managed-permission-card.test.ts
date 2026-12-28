import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ManagedHandoffOwner, ManagedPermissionShield } from '../src/components/ManagedExecutorHandoff';
import type { OriginalConversation } from '../src/loopx/original-conversations';

const source: OriginalConversation = {
  sessionId: 'run', goalId: 'site', agentId: 'writer', instance: 'first', executorId: 'codex',
  status: 'ready', updatedAt: '2025-03-04T13:21:00Z', requiredMode: 'workspace_write',
};

function deferredResponse() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>(done => { resolve = done; });
  return { promise, resolve };
}

async function renderShield(ctx: import('node:test').TestContext, fetchImpl: (input: string | URL, init?: RequestInit) => Promise<Response>) {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => prior
    ? Object.defineProperty(globalThis, 'React', prior)
    : Reflect.deleteProperty(globalThis, 'React'));
  ctx.mock.method(globalThis, 'fetch', fetchImpl);
  const onRead = ctx.mock.fn();
  const onPending = ctx.mock.fn();
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(ManagedHandoffOwner.Provider, { value: true },
      React.createElement(ManagedPermissionShield, {
        source, token: 'test', blocked: false, running: false, onPending, onRead,
      })));
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  ctx.after(() => act(() => ui.unmount()));
  return { ui, onRead, onPending };
}

async function openCard(ui: ReactTestRenderer) {
  const trigger = ui.root.findAllByProps({ 'data-testid': 'managed-permission-trigger' })[0]!;
  await act(async () => { trigger.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  return ui.root.findAll(n => n.type === 'button' && typeof n.props.className === 'string'
    && n.props.className.includes('permission-mode-item'));
}

function permissionSession(mode: string, updatedAt: string) {
  return {
    session_id: 'run', goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer',
    channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'ready',
    agent_id: 'codex', executor_endpoint_id: 'codex', updated_at: updatedAt,
    managed_permission: { required_mode: mode, adapter_mode: null },
  };
}

test('ManagedPermissionCard aborts on unmount and releases onPending(false) exactly once', async ctx => {
  const gate = deferredResponse();
  const signals: AbortSignal[] = [];
  const { ui, onRead, onPending } = await renderShield(ctx, async (_url: string | URL, init?: RequestInit) => {
    signals.push(init!.signal!);
    return gate.promise;
  });

  const rows = await openCard(ui);
  // modes order: read_only, workspace_write, unrestricted_explicit; current is workspace_write.
  await act(async () => { rows[0]!.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  assert.ok(onPending.mock.calls.some(call => call.arguments[0] === true), 'pending asserted on start');
  assert.equal(signals.length, 1);
  assert.equal(signals[0]!.aborted, false);

  await act(async () => { ui.unmount(); });
  const falseCount = onPending.mock.calls.filter(call => call.arguments[0] === false).length;
  assert.equal(falseCount, 1, 'unmount releases the lease exactly once');
  assert.equal(signals[0]!.aborted, true, 'in-flight request is aborted on unmount');

  // Settle the request after unmount: no second release and no read callback.
  await act(async () => {
    gate.resolve(Response.json({ ok: true, session: permissionSession('read_only', '2025-03-04T13:22:00Z') }));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  assert.equal(onPending.mock.calls.filter(call => call.arguments[0] === false).length, falseCount);
  assert.equal(onRead.mock.calls.length, 0, 'unmounted card must not apply the read');
});

test('ManagedPermissionCard failure releases pending and a reopened card can retry successfully', async ctx => {
  let calls = 0;
  const { ui, onRead, onPending } = await renderShield(ctx, async () => {
    calls += 1;
    if (calls === 1) return Response.json({ ok: false }, { status: 500 });
    return Response.json({ ok: true, session: permissionSession('read_only', '2025-03-04T13:22:00Z') });
  });

  const rows = await openCard(ui);
  await act(async () => { rows[0]!.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  assert.equal(calls, 1);
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length >= 1, 'failure is surfaced');
  assert.equal(onPending.mock.calls.filter(call => call.arguments[0] === false).length, 1,
    'failed attempt always releases the pending lease');

  // Close the popover (card unmounts) and reopen with a fresh card; retry succeeds.
  const trigger = ui.root.findAllByProps({ 'data-testid': 'managed-permission-trigger' })[0]!;
  await act(async () => { trigger.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const reopened = await openCard(ui);
  await act(async () => { reopened[0]!.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  assert.equal(calls, 2, 'reopened card retries the request');
  assert.equal(onRead.mock.calls.length, 1, 'successful retry applies the new permission row');
  assert.equal(onRead.mock.calls[0]!.arguments[0].requiredMode, 'read_only');
});

test('OriginalConversations keeps the composer draft across shield permission changes and blocks during handoff', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const source = readFileSync(join(here, '..', 'src', 'components', 'OriginalConversations.tsx'), 'utf8');
  const shieldStart = source.indexOf('<ManagedPermissionShield');
  assert.ok(shieldStart >= 0, 'ManagedPermissionShield is mounted');
  const shield = source.slice(shieldStart, shieldStart + 700);
  assert.match(source, /const controlBusy = handoffPending \|\|/);
  assert.match(shield, /blocked=\{sendLocked \|\| controlBusy \|\| refreshError\}/,
    'handoffPending must block the permission shield');
  assert.match(shield, /handedOff\.current = row;/,
    'shield onRead must mark the route retained so the composer draft/images/notes survive');
});
