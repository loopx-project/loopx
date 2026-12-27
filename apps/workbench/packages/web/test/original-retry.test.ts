import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { OriginalConversations, resolveLatestErrorRetryAction } from '../src/components/OriginalConversations';
import { ManagedHandoffOwner } from '../src/components/ManagedExecutorHandoff';
import { t } from '../src/i18n';
import { isOarResumeCwdErrorCode, type ManagerMessage } from '../src/loopx/manager';

const textOf = (node: ReactTestInstance | string): string =>
  typeof node === 'string' ? node : node.children.map(textOf).join('');

const img = {
  name: 'diagram.png',
  data_url: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
};

test('resolveLatestErrorRetryAction routes native, human text, attachment, empty, and unmatched errors accurately', () => {
  const err = (turnId: string | null, id = 'e1'): ManagerMessage => ({
    id, role: 'error', text: 'boom', createdAt: null, turnId,
  });

  // Automated managed advancement turn.
  const nativeError = err('t-native');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u1', role: 'user', origin: 'native_loopx', text: 'Advance one task', createdAt: null, turnId: 't-native' },
    nativeError,
  ], nativeError), { kind: 'advance' });

  // Human owner text instruction (origin stripped by parseManagerHistory).
  const humanError = err('t-human');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u2', role: 'user', text: 'Follow Option C.\nKeep rollback note.', createdAt: null, turnId: 't-human' },
    humanError,
  ], humanError), { kind: 'instruct', text: 'Follow Option C.\nKeep rollback note.' });

  // Human instruction with images fails closed without dropping attachments.
  const imgError = err('t-img');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u3', role: 'user', text: 'Check this chart', images: [img], createdAt: null, turnId: 't-img' },
    imgError,
  ], imgError), { kind: 'blocked', reason: 'attachments' });

  // Image-only turn fails closed without sending empty text or advancing.
  const imgOnlyError = err('t-img-only');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u4', role: 'user', text: '', images: [img], createdAt: null, turnId: 't-img-only' },
    imgOnlyError,
  ], imgOnlyError), { kind: 'blocked', reason: 'attachments' });

  // Upload attachments also fail closed.
  const uploadError = err('t-upload');
  assert.deepEqual(resolveLatestErrorRetryAction([
    {
      id: 'u5', role: 'user', text: 'Review file', createdAt: null, turnId: 't-upload',
      uploads: [{ id: 'a'.repeat(24), name: 'spec.txt', mime_type: 'text/plain', size: 12, download_url: '/api/chat/sessions/s/uploads/' + 'a'.repeat(24) }],
    },
    uploadError,
  ], uploadError), { kind: 'blocked', reason: 'attachments' });

  // Whitespace-only human message fails closed instead of sending blank text or advancing.
  const emptyError = err('t-empty');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u6', role: 'user', text: '   ', createdAt: null, turnId: 't-empty' },
    emptyError,
  ], emptyError), { kind: 'blocked', reason: 'empty' });

  // Unmatched / paged history or null turnId falls back to advance.
  const orphanError = err('t-older-page');
  assert.deepEqual(resolveLatestErrorRetryAction([orphanError], orphanError), { kind: 'advance' });
  const untaggedError = err(null);
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u7', role: 'user', text: 'Untagged', createdAt: null, turnId: null },
    untaggedError,
  ], untaggedError), { kind: 'advance' });

  // Cancelled queued user row is ignored so it cannot be retried.
  const cancelledError = err('t-cancel');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u8', role: 'user', text: 'Cancelled', queueInputCancelled: true, createdAt: null, turnId: 't-cancel' },
    cancelledError,
  ], cancelledError), { kind: 'advance' });

  // Hidden attachment marker (e.g. input_images: false) fails closed without dropping attachments.
  const hiddenAttError = err('t-hidden-att');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u9', role: 'user', text: 'Review attached', hasAttachments: true, createdAt: null, turnId: 't-hidden-att' },
    hiddenAttError,
  ], hiddenAttError), { kind: 'blocked', reason: 'attachments' });

  // Steered native_loopx turn still routes to advance, never retrying the mid-turn steer alone.
  const nativeSteeredError = err('t-native-steer');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u10', role: 'user', origin: 'native_loopx', text: 'Advance one task', createdAt: null, turnId: 't-native-steer' },
    { id: 'steer-abc', role: 'user', text: 'Also check edge case', createdAt: null, turnId: 't-native-steer' },
    nativeSteeredError,
  ], nativeSteeredError), { kind: 'advance' });

  // Human prompt with images + text-only steer stays blocked on attachments.
  const imgSteeredError = err('t-img-steer');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u11', role: 'user', text: 'Check diagram', images: [img], createdAt: null, turnId: 't-img-steer' },
    { id: 'steer-def', role: 'user', text: 'Focus on header', createdAt: null, turnId: 't-img-steer' },
    imgSteeredError,
  ], imgSteeredError), { kind: 'blocked', reason: 'attachments' });

  // Human text prompt + text steer fails closed instead of dropping the original prompt.
  const humanSteeredError = err('t-human-steer');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'u12', role: 'user', text: 'Start Option C', createdAt: null, turnId: 't-human-steer' },
    { id: 'steer-ghi', role: 'user', text: 'And include rollback notes', createdAt: null, turnId: 't-human-steer' },
    humanSteeredError,
  ], humanSteeredError), { kind: 'blocked', reason: 'steered' });

  // Sole steer- or clientIngressId message (e.g. paged history) fails closed cleanly.
  const soleSteerError = err('t-sole-steer');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'steer-only', role: 'user', text: 'Tail steer', createdAt: null, turnId: 't-sole-steer' },
    soleSteerError,
  ], soleSteerError), { kind: 'blocked', reason: 'steered' });
  const soleIngressError = err('t-sole-ingress');
  assert.deepEqual(resolveLatestErrorRetryAction([
    { id: 'm-ingress', role: 'user', text: 'Tail steer', clientIngressId: 'ing-1', createdAt: null, turnId: 't-sole-ingress' },
    soleIngressError,
  ], soleIngressError), { kind: 'blocked', reason: 'steered' });
});

async function mountConversation(ctx: TestContext, options: {
  messages: Array<Record<string, unknown>>;
  available?: boolean;
  controlError?: boolean;
  permissionMode?: 'workspace_write' | 'read_only' | 'unrestricted_explicit';
  activeTurnId?: string | null;
  holdPost?: boolean;
  inputImages?: boolean;
  postError?: string;
  handoffOwner?: boolean;
  sessionAgentId?: string;
  sessionStatus?: string;
  lastErrorCode?: string | null;
  capabilities?: Array<Record<string, unknown>>;
  models?: Array<{ id: string; label: string; efforts?: string[] }>;
}) {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  if (!oldDocument) {
    Object.defineProperty(globalThis, 'document', {
      configurable: true,
      value: { addEventListener() {}, removeEventListener() {} },
    });
  }
  Object.assign(globalThis, { React });

  const nativePosts: Array<Record<string, unknown>> = [];
  const handoffPosts: Array<Record<string, unknown>> = [];
  let releasePost: (() => void) | undefined;
  let postGate: Promise<void> | undefined;
  const executor = options.sessionAgentId ?? 'codex';
  const defaultPermission = executor === 'codex' ? 'workspace_write' : 'unrestricted_explicit';
  const session = {
    session_id: 's1', goal_id: 'g1', managed_agent_id: 'reviewer', agent_id: executor,
    executor_endpoint_id: executor, goal_instance_id: 'inst-1', channel_id: 'agent.reviewer',
    session_mode: 'managed_runtime', status: options.sessionStatus ?? 'ready', updated_at: '2026-12-20T00:00:00Z',
    last_error_code: options.lastErrorCode, transcript_revision: 'r1', input_images: options.inputImages ?? true,
    active_turn_id: options.activeTurnId ?? null,
    managed_permission: {
      required_mode: options.permissionMode ?? defaultPermission,
      adapter_mode: options.permissionMode ?? defaultPermission,
    },
  };
  const prefix = '/api/loopx/api/chat/sessions';
  const nativePath = `${prefix}/s1/native-turn`;
  const handoffPath = `${prefix}/s1/managed-handoff`;
  const encoder = new TextEncoder();

  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = new URL(String(input), location.href);
    const path = url.pathname;
    if (init?.method === 'POST' && path === handoffPath) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      handoffPosts.push(body);
      return Response.json({
        ok: true,
        session: {
          ...session,
          status: 'ready',
          agent_id: body.executor,
          executor_endpoint_id: body.executor,
          agent_model_id: body.agent_model_id,
          agent_reasoning_effort: body.agent_reasoning_effort,
          updated_at: '2026-12-20T00:00:01Z',
          managed_permission: { required_mode: body.if_permission_mode, adapter_mode: body.if_permission_mode },
        },
      });
    }
    if (path.endsWith('/chat/capabilities')) {
      const adapters = options.capabilities ?? [
        {
          agent_id: 'codex', display_name: 'Codex', source: 'builtin', adapter_kind: 'codex_app_server',
          available: true, trust_scope: 'read_only', managed_session_supported: true,
          managed_handoff_supported: true, managed_handoff_permission: 'workspace_write',
          managed_handoff_permissions: ['workspace_write'], tool_calls: true,
        },
        {
          agent_id: 'agy-cli', display_name: 'Antigravity CLI', source: 'builtin_oar',
          adapter_kind: 'oar_runtime', oar_runtime_id: 'antigravity', available: false,
          unavailable_reason: 'oar_read_only_unavailable', managed_unrestricted_available: true,
          trust_scope: 'unrestricted_native', managed_session_supported: true,
          managed_handoff_supported: true, managed_handoff_permission: 'unrestricted_explicit',
          managed_handoff_permissions: ['unrestricted_explicit'], tool_calls: true,
        },
      ];
      return Response.json({ ok: true, adapters });
    }
    if (path.startsWith('/api/agents/') && path.endsWith('/models') || path.includes('/model-options')) {
      const models = options.models ?? [{ id: 'gpt-test', label: 'GPT Test', efforts: ['high'] }];
      return Response.json(path.includes('/model-options')
        ? { ok: true, supported: true, model: { options: models.map(m => ({ value: m.id, label: m.label, reasoning_efforts: m.efforts ?? [] })) } }
        : models);
    }
    if (init?.method === 'POST' && path === nativePath) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      nativePosts.push(body);
      if (options.holdPost && postGate) await postGate;
      if (options.postError) {
        return Response.json({ ok: false, error: options.postError }, { status: 409 });
      }
      if ('message' in body) {
        return Response.json({
          ok: true,
          session_id: 's1',
          turn_id: `retry-${nativePosts.length}`,
          client_turn_id: `managed.input.${String(body.operation_id)}`,
          status: 'running',
          created: true,
        }, { status: 202 });
      }
      return Response.json({
        ok: true,
        session_id: 's1',
        created: true,
        turn: {
          turn_id: `advance-${nativePosts.length}`,
          session_id: 's1',
          status: 'running',
          client_turn_id: `managed.${String(body.operation_id)}`,
          origin: 'native_loopx',
          loopx_execution: true,
        },
      }, { status: 202 });
    }
    if (path === nativePath && init?.method !== 'POST') {
      if (options.controlError) throw new Error('inspect failed');
      return Response.json({
        ok: true, session_id: 's1', managed_agent_id: 'reviewer', registered_agents: ['reviewer'],
        available: options.available ?? true, continue_goal: false, reply_routes: [], turn: null,
      });
    }
    if (path.includes('/turns/') && path.endsWith('/events')) {
      if (path.includes('/running-turn/')) {
        return new Response(new ReadableStream<Uint8Array>({
          start(controller) {
            init?.signal?.addEventListener('abort', () => {
              try { controller.close(); } catch {}
            }, { once: true });
          },
        }), { headers: { 'Content-Type': 'text/event-stream' } });
      }
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(`id: 1\nevent: answer.delta\ndata: ${JSON.stringify({ payload: { text: 'Retried ok' } })}\n\n`));
          controller.enqueue(encoder.encode(`id: 2\nevent: turn.completed\ndata: ${JSON.stringify({ payload: { response: { message: 'Retried ok' } } })}\n\n`));
          controller.close();
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path === prefix) {
      return Response.json({
        ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g1',
        managed_agent_id: 'reviewer', goal_instance_id: 'inst-1', sessions: [session],
      });
    }
    if (path === `${prefix}/s1`) {
      return Response.json({
        ok: true, schema_version: 'loopx_chat_store_v1', session,
        messages: options.messages,
        active_turn: options.activeTurnId ? { turn_id: options.activeTurnId, status: 'running' } : null,
      });
    }
    return Response.json({ ok: true, turns: [], observation: null });
  });

  if (options.holdPost) {
    postGate = new Promise<void>(resolve => { releasePost = resolve; });
  }

  let ui!: ReturnType<typeof create>;
  const flush = async () => {
    await act(async () => {
      await new Promise<void>(resolve => setImmediate(resolve));
      await new Promise<void>(resolve => setImmediate(resolve));
    });
  };
  const conversation = React.createElement(OriginalConversations, {
    goalId: 'g1', agents: ['reviewer'], token: 'tok', directReader: true, active: true,
  });
  await act(async () => {
    ui = create(options.handoffOwner
      ? React.createElement(ManagedHandoffOwner.Provider, { value: true }, conversation)
      : conversation);
  });
  ctx.after(() => {
    act(() => ui.unmount());
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
    if (!oldDocument) Reflect.deleteProperty(globalThis, 'document');
  });
  await flush();
  await flush();
  return { ui, nativePosts, handoffPosts, flush, releasePost: () => releasePost?.() };
}

test('failed human text instruction retries via instruct even when control.available is false', async ctx => {
  const h = await mountConversation(ctx, {
    available: false,
    messages: [
      { role: 'error', text: 'Old error', message_id: 'e-old', turn_id: 't-old' },
      { role: 'user', text: 'Proceed with Option C', origin: 'web', message_id: 'u-1', turn_id: 't-human' },
      { role: 'error', text: 'Provider timeout', message_id: 'e-1', turn_id: 't-human' },
    ],
  });
  assert.equal(h.ui.root.findAllByProps({ className: 'original-prior-error' }).length, 1);
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  const retry = card.findAllByType('button').find(b => b.children.includes(t('common.retry')));
  assert.ok(retry, 'Retry button stays available for instruct even when auto-advance is unavailable');
  await act(async () => { retry!.props.onClick(); });
  await h.flush();
  assert.equal(h.nativePosts.length, 1);
  assert.equal(h.nativePosts[0]!.message, 'Proceed with Option C');
  assert.equal(typeof h.nativePosts[0]!.operation_id, 'string');
  assert.equal(h.nativePosts[0]!.if_executor_id, 'codex');
  assert.equal(h.nativePosts[0]!.if_permission_mode, 'workspace_write');
  assert.equal(h.nativePosts[0]!.goal_instance_id, 'inst-1');
});

test('failed human text instruction stays retryable when control inspection fails', async ctx => {
  const h = await mountConversation(ctx, {
    controlError: true,
    messages: [
      { role: 'user', text: 'Continue Option C', origin: 'web', message_id: 'u-1', turn_id: 't-human' },
      { role: 'error', text: 'Timeout', message_id: 'e-1', turn_id: 't-human' },
    ],
  });
  const retry = h.ui.root.findByProps({ className: 'original-fail-card' }).findByType('button');
  await act(async () => { retry.props.onClick(); });
  await h.flush();
  assert.equal(h.nativePosts.length, 1);
  assert.equal(h.nativePosts[0]!.message, 'Continue Option C');
});

test('failed native_loopx turn retries via advance without sending a human message', async ctx => {
  const h = await mountConversation(ctx, {
    available: true,
    messages: [
      { role: 'user', text: 'Advance one LoopX task', origin: 'native_loopx', message_id: 'u-1', turn_id: 't-auto' },
      { role: 'error', text: 'Auto turn failed', message_id: 'e-1', turn_id: 't-auto' },
    ],
  });
  const retry = h.ui.root.findByProps({ className: 'original-fail-card' }).findByType('button');
  await act(async () => { retry.props.onClick(); });
  await h.flush();
  assert.equal(h.nativePosts.length, 1);
  assert.equal('message' in h.nativePosts[0]!, false);
  assert.equal(typeof h.nativePosts[0]!.operation_id, 'string');
});

test('failed human instruction with images fails closed without dropping attachments or advancing', async ctx => {
  const h = await mountConversation(ctx, {
    available: true,
    messages: [
      { role: 'user', text: 'Compare diagram', origin: 'web', attachments: [img], message_id: 'u-1', turn_id: 't-img' },
      { role: 'error', text: 'Upload timeout', message_id: 'e-1', turn_id: 't-img' },
    ],
  });
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(card.findAllByType('button').length, 0, 'does not offer silent resubmit without attachments');
  assert.equal(textOf(card.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(h.nativePosts.length, 0);
});

test('image-only failed human turn fails closed honestly', async ctx => {
  const h = await mountConversation(ctx, {
    available: true,
    messages: [
      { role: 'user', text: '', origin: 'web', attachments: [img], message_id: 'u-1', turn_id: 't-img-only' },
      { role: 'error', text: 'Timeout', message_id: 'e-1', turn_id: 't-img-only' },
    ],
  });
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(card.findAllByType('button').length, 0);
  assert.equal(textOf(card.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(h.nativePosts.length, 0);
});

test('active turn hides Retry cleanly', async ctx => {
  const active = await mountConversation(ctx, {
    activeTurnId: 'running-turn',
    messages: [
      { role: 'user', text: 'Proceed', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-1' },
    ],
  });
  assert.equal(active.ui.root.findByProps({ className: 'original-fail-card' }).findAllByType('button').length, 0);
});

test('read_only permission hides Retry on failed human instruction', async ctx => {
  const readOnly = await mountConversation(ctx, {
    permissionMode: 'read_only',
    messages: [
      { role: 'user', text: 'Proceed', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-1' },
    ],
  });
  assert.equal(readOnly.ui.root.findByProps({ className: 'original-fail-card' }).findAllByType('button').length, 0);
});

test('controlBusy hides Retry immediately while retry request is in flight', async ctx => {
  const held = await mountConversation(ctx, {
    holdPost: true,
    messages: [
      { role: 'user', text: 'Proceed', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-1' },
    ],
  });
  const retryBtn = held.ui.root.findByProps({ className: 'original-fail-card' }).findByType('button');
  await act(async () => { retryBtn.props.onClick(); });
  assert.equal(held.ui.root.findByProps({ className: 'original-fail-card' }).findAllByType('button').length, 0,
    'controlBusy hides Retry immediately while request is in flight');
  assert.equal(held.nativePosts.length, 1);
  held.releasePost();
  await held.flush();
});

test('input_images=false preserves attachment guard for both text+image and image-only turns', async ctx => {
  const withText = await mountConversation(ctx, {
    inputImages: false,
    available: true,
    messages: [
      { role: 'user', text: 'Compare diagram', origin: 'web', attachments: [img], message_id: 'u-1', turn_id: 't-img-off' },
      { role: 'error', text: 'Provider timeout', message_id: 'e-1', turn_id: 't-img-off' },
    ],
  });
  const textCard = withText.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(textCard.findAllByType('button').length, 0);
  assert.equal(textOf(textCard.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(withText.nativePosts.length, 0);
});

test('input_images=false preserves image-only user turn placeholder and does not misroute to advance', async ctx => {
  const imageOnly = await mountConversation(ctx, {
    inputImages: false,
    available: true,
    messages: [
      { role: 'user', text: '', origin: 'web', attachments: [img], message_id: 'u-1', turn_id: 't-img-only-off' },
      { role: 'error', text: 'Provider timeout', message_id: 'e-1', turn_id: 't-img-only-off' },
    ],
  });
  const placeholder = imageOnly.ui.root.findByProps({ className: 'original-attachment-placeholder' });
  assert.equal(textOf(placeholder), t('loopx.original.attachmentPlaceholder'));
  const card = imageOnly.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(card.findAllByType('button').length, 0);
  assert.equal(textOf(card.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(imageOnly.nativePosts.length, 0);
});

test('uploads through readOriginalHistory trigger fail-closed attachment guard even when input_images=false', async ctx => {
  const uploadId = 'a'.repeat(24);
  const h = await mountConversation(ctx, {
    inputImages: false,
    available: true,
    messages: [
      {
        role: 'user', text: 'Summarize spec', origin: 'web', message_id: 'u-1', turn_id: 't-upload',
        uploads: [{ id: uploadId, name: 'spec.txt', mime_type: 'text/plain', size: 12, download_url: `/api/chat/sessions/s1/uploads/${uploadId}` }],
      },
      { role: 'error', text: 'Provider timeout', message_id: 'e-1', turn_id: 't-upload' },
    ],
  });
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(card.findAllByType('button').length, 0);
  assert.equal(textOf(card.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(h.nativePosts.length, 0);
});

test('steered native_loopx turn retries via advance instead of resending the steer', async ctx => {
  const h = await mountConversation(ctx, {
    available: true,
    messages: [
      { role: 'user', text: 'Advance one task', origin: 'native_loopx', message_id: 'u-auto', turn_id: 't-auto' },
      { role: 'user', text: 'Also check edge case', origin: 'web', message_id: 'steer-1', turn_id: 't-auto' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-auto' },
    ],
  });
  const retry = h.ui.root.findByProps({ className: 'original-fail-card' }).findByType('button');
  await act(async () => { retry.props.onClick(); });
  await h.flush();
  assert.equal(h.nativePosts.length, 1);
  assert.equal('message' in h.nativePosts[0]!, false);
});

test('steered human text turn hides Retry instead of dropping the original prompt', async ctx => {
  const h = await mountConversation(ctx, {
    available: true,
    messages: [
      { role: 'user', text: 'Proceed with Option C', origin: 'web', message_id: 'u-1', turn_id: 't-human' },
      { role: 'user', text: 'Also include risks', origin: 'web', message_id: 'steer-2', turn_id: 't-human' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-human' },
    ],
  });
  assert.equal(h.ui.root.findByProps({ className: 'original-fail-card' }).findAllByType('button').length, 0);
  assert.equal(h.nativePosts.length, 0);
});

test('steered human image turn with text-only steer stays blocked on attachments', async ctx => {
  const h = await mountConversation(ctx, {
    inputImages: false,
    available: true,
    messages: [
      { role: 'user', text: 'Review image', origin: 'web', attachments: [img], message_id: 'u-1', turn_id: 't-img' },
      { role: 'user', text: 'Focus on footer', origin: 'web', message_id: 'steer-3', turn_id: 't-img' },
      { role: 'error', text: 'Failed', message_id: 'e-1', turn_id: 't-img' },
    ],
  });
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(card.findAllByType('button').length, 0);
  assert.equal(textOf(card.findByProps({ className: 'original-fail-hint' })), t('loopx.original.retryNeedsAttachments'));
  assert.equal(h.nativePosts.length, 0);
});

test('failed sendManagedInstruction surfaces controlError alert', async ctx => {
  const h = await mountConversation(ctx, {
    available: false,
    postError: 'Session permission changed',
    messages: [
      { role: 'user', text: 'Proceed with Option C', origin: 'web', message_id: 'u-1', turn_id: 't-human' },
      { role: 'error', text: 'Timeout', message_id: 'e-1', turn_id: 't-human' },
    ],
  });
  const retry = h.ui.root.findByProps({ className: 'original-fail-card' }).findByType('button');
  await act(async () => { retry.props.onClick(); });
  await h.flush();
  assert.equal(h.nativePosts.length, 1);
  const alerts = h.ui.root.findAllByProps({ role: 'alert' }).map(textOf);
  assert.ok(alerts.includes('Session permission changed'), `expected controlError alert in ${JSON.stringify(alerts)}`);
});

test('typed oar_resume_cwd_mismatch hides dead-end retry, opens review dialog on in-place target without silent transfer, and works on resume_failed status', async ctx => {
  assert.equal(isOarResumeCwdErrorCode('oar_resume_cwd_mismatch'), true);
  assert.equal(isOarResumeCwdErrorCode('oar_resume_cwd_unlisted'), true);
  assert.equal(isOarResumeCwdErrorCode('oar_resume_cwd_unverified'), true);
  assert.equal(isOarResumeCwdErrorCode('resume_failed'), false);

  const h = await mountConversation(ctx, {
    handoffOwner: true,
    sessionAgentId: 'agy-cli',
    sessionStatus: 'resume_failed',
    messages: [
      { role: 'user', text: 'Check PR merge status', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      {
        role: 'error',
        error_code: 'oar_resume_cwd_mismatch',
        text: 'Raw English fallback must be replaced by localized copy.',
        message_id: 'e-1',
        turn_id: 't-1',
      },
    ],
  });
  const card = h.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(textOf(card.findByProps({ className: 'goal-failure' })), t('loopx.original.resumeCwdMismatch'));
  assert.equal(card.findAllByType('button').some(b => textOf(b).includes(t('common.retry'))), false);
  const handoffBtn = card.findAllByType('button').find(b => String(b.props['data-resume-handoff']) === 'true');
  assert.ok(handoffBtn, 'expected Handoff action button on resume_cwd mismatch card');
  assert.ok(textOf(handoffBtn!).includes(t('actions.handoffContinue')));

  await act(async () => { handoffBtn!.props.onClick(); });
  await h.flush();
  // Must open the explicit confirmation dialog rather than silently switching executors.
  assert.equal(h.handoffPosts.length, 0);
  const dialog = h.ui.root.findByProps({ role: 'dialog' });
  const inPlaceOption = dialog.findAllByType('button').find(b => b.props['aria-pressed'] === true);
  assert.ok(inPlaceOption && textOf(inPlaceOption).includes('Antigravity CLI'),
    `expected in-place executor pre-selected, got ${inPlaceOption ? textOf(inPlaceOption) : 'none'}`);
});

test('typed oar_resume_cwd_unverified offers both Handoff and Retry, while untyped prose never misclassifies', async ctx => {
  const unverified = await mountConversation(ctx, {
    handoffOwner: true,
    sessionAgentId: 'agy-cli',
    messages: [
      { role: 'user', text: 'Check PR merge status', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      { role: 'error', error_code: 'oar_resume_cwd_unverified', text: 'raw', message_id: 'e-1', turn_id: 't-1' },
    ],
  });
  const unverifiedCard = unverified.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(textOf(unverifiedCard.findByProps({ className: 'goal-failure' })), t('loopx.original.resumeCwdUnverified'));
  assert.ok(unverifiedCard.findAllByType('button').some(b => String(b.props['data-resume-handoff']) === 'true'));
  assert.ok(unverifiedCard.findAllByType('button').some(b => textOf(b) === t('common.retry')));

  // Untyped English prose must NOT trigger resume-cwd classification in the frontend.
  const prose = await mountConversation(ctx, {
    handoffOwner: true,
    sessionAgentId: 'agy-cli',
    messages: [
      { role: 'user', text: 'Check PR merge status', origin: 'web', message_id: 'u-1', turn_id: 't-1' },
      {
        role: 'error',
        text: 'The previous Agent conversation could not be restored. saved directory',
        message_id: 'e-1',
        turn_id: 't-1',
      },
    ],
  });
  const proseCard = prose.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(proseCard.findAllByType('button').some(b => String(b.props['data-resume-handoff']) === 'true'), false);
  assert.ok(proseCard.findAllByType('button').some(b => textOf(b) === t('common.retry')));
});

test('legacy resume failure retains retry and handoff without inventing a directory mismatch', async ctx => {
  const messages = [
    { role: 'user', text: 'Review changes', message_id: 'u', turn_id: 'turn' },
    { role: 'error', text: 'Recovery failed', message_id: 'e', turn_id: 'turn' },
  ];
  const options = { handoffOwner: true, sessionAgentId: 'agy-cli', messages };
  const legacy = await mountConversation(ctx, { ...options, lastErrorCode: 'resume_failed' });
  const card = legacy.ui.root.findByProps({ className: 'original-fail-card' });
  assert.equal(textOf(card.findByProps({ className: 'goal-failure' })), 'Recovery failed');
  assert.ok(card.findAllByType('button').some(b => b.props['data-resume-handoff']));
  assert.ok(card.findAllByType('button').some(b => textOf(b) === t('common.retry')));
  const recovered = await mountConversation(ctx, {
    ...options, lastErrorCode: null, sessionStatus: 'ready',
    messages: [messages[0], { ...messages[1], error_code: 'oar_resume_cwd_mismatch' }],
  });
  const buttons = recovered.ui.root.findByProps({ className: 'original-fail-card' }).findAllByType('button');
  assert.ok(!buttons.some(b => b.props['data-resume-handoff']));
  assert.ok(buttons.some(b => textOf(b) === t('common.retry')));
  assert.equal(recovered.nativePosts.length + recovered.handoffPosts.length, 0);
});
