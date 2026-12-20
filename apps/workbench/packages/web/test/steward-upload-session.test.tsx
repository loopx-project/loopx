import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { ReactElement } from 'react';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 8) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

const receipt = (id: string, name: string) => ({
  id, name, mime_type: 'text/plain', size: 5,
  download_url: `/api/chat/sessions/${'s1'}/uploads/${id}`,
});

test('uploadReceiptUsableForSession only reuses a ready receipt bound to the exact session', async () => {
  const { uploadReceiptUsableForSession } = await import('../src/components/StewardConversation');
  assert.equal(uploadReceiptUsableForSession({ status: 'ready', upload: receipt('a'.repeat(32), 'a'), sessionId: 's1' }, 's1'), true);
  assert.equal(uploadReceiptUsableForSession({ status: 'ready', upload: receipt('a'.repeat(32), 'a'), sessionId: 's2' }, 's1'), false);
  assert.equal(uploadReceiptUsableForSession({ status: 'pending', sessionId: 's1' }, 's1'), false);
  assert.equal(uploadReceiptUsableForSession({ status: 'ready', upload: undefined, sessionId: 's1' }, 's1'), false);
  assert.equal(uploadReceiptUsableForSession({ status: 'ready', upload: receipt('a'.repeat(32), 'a'), sessionId: null }, 's1'), false);
});

function machineConfig() {
  return {
    schema_version: 'steward_executor_machine_defaults_v1',
    executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
    selection_policy: 'preferred', eligible_endpoints: [],
    endpoint_models: { codex: { model: 'gpt-5.4', reasoning_effort: 'high' } },
  };
}

interface Harness {
  renderer: ReactTestRenderer;
  uploads: Array<{ session: string; name: string }>;
  sessionPosts: Array<Record<string, unknown>>;
  turnPost: { resolve?: (v: Response) => void; promise: Promise<Response> } | null;
}

async function mountConversation(fetchImpl: typeof fetch): Promise<Harness> {
  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  globalThis.fetch = fetchImpl;
  const uploads: Harness['uploads'] = [];
  const sessionPosts: Harness['sessionPosts'] = [];
  const harness: Harness = { renderer: null as never, uploads, sessionPosts, turnPost: null };
  function HarnessRoot() {
    const editor = useStewardDraft('tok');
    return React.createElement(StewardConversation, {
      token: 'tok', failure: null, deferSessionOpen: false, surface: null, onRefreshSurface() {}, editor,
    });
  }
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(React.createElement(HarnessRoot), {
      createNodeMock: (element: ReactElement) => {
        const props = element.props as { type?: string };
        if (element.type === 'input' && props.type === 'file') return { click() {} };
        return null;
      },
    });
    await flush();
  });
  harness.renderer = renderer;
  return harness;
}

function fileInput(renderer: ReactTestRenderer) {
  const inputs = renderer.root.findAllByProps({ type: 'file' });
  return inputs.find(node => !node.props.accept)!;
}

async function waitForComposer(renderer: ReactTestRenderer) {
  await waitFor(() => {
    const textarea = renderer.root.findAllByType('textarea')[0];
    return Boolean(textarea) && textarea.props.disabled === false;
  });
  await flush(6);
}

async function addFile(renderer: ReactTestRenderer, name: string) {
  const file = new File([name], name, { type: 'text/plain' });
  await act(async () => {
    fileInput(renderer).props.onChange({ target: { files: [file], value: '' } });
    await flush();
  });
}

function makeFetch(h: Harness, opts: { delayTurn?: boolean; mismatchModel?: string } = {}) {
  const stored = machineConfig();
  return async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: { runtime: { runtime_profile: 'restricted' }, channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] } },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: true },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true },
        ],
      });
    }
    if (path === '/api/loopx/api/chat/sessions' && method === 'POST') {
      h.sessionPosts.push(body);
      const id = body.agent_id === 'claude-code' ? 's2' : 's1';
      return json({ session_id: id });
    }
    if (/\/api\/chat\/sessions\/s[12]$/.test(path) || /\/api\/chat\/sessions\/s[12]\?/.test(path)) {
      const id = path.includes('s2') ? 's2' : 's1';
      const session: Record<string, unknown> = { session_id: id, channel_id: 'manager', goal_id: 'loopx-manager', executor_endpoint_id: body.agent_id ?? 'codex' };
      // The target session confirms a different model than the requested gpt-5.4.
      if (id === 's2' && opts.mismatchModel) {
        session.agent_model_id = opts.mismatchModel;
        session.agent_reasoning_effort = 'medium';
        session.requested_agent_model_id = 'gpt-5.4';
        session.requested_agent_reasoning_effort = 'high';
      }
      return json({ session, messages: [] });
    }
    const uploadMatch = /\/api\/chat\/sessions\/(s[12])\/uploads$/.exec(path);
    if (uploadMatch && method === 'POST') {
      const session = uploadMatch[1]!;
      const name = (init?.body as File)?.name ?? 'upload.bin';
      h.uploads.push({ session, name });
      const id = 'a'.repeat(32);
      return json({ ok: true, upload: { ...receipt(id, name), download_url: `/api/chat/sessions/${session}/uploads/${id}` } }, { status: 201 });
    }
    if (path.endsWith('/machine-configuration/preview')) return json({ plan_revision: 'plan-1', current_revision: 'rev-1' });
    if (path.endsWith('/machine-configuration/apply')) { Object.assign(stored, body.namespace_configuration); return json({ transaction_id: 'tx-1' }); }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      return json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } }, capability_catalog: { capabilities: [{ machine_namespace: 'steward_executor', configuration_editor: { fields: [{ key: 'executor_endpoint', options: ['codex', 'claude-code'] }] } }] } });
    }
    if (path.endsWith('/agent-model-options')) {
      const endpoint = String(body.agent_id);
      const models = endpoint === 'claude-code'
        ? [{ value: 'claude-opus-4-6', label: 'Claude Opus', reasoning_efforts: ['low', 'medium', 'high'] }]
        : [{ value: 'gpt-5.4', label: 'GPT-5.4', reasoning_efforts: ['low', 'medium', 'high'] }];
      return json({ agent_id: endpoint, supported: true, model: { options: models } });
    }
    if (/\/turns$/.test(path) && method === 'POST') {
      if (opts.delayTurn && h.turnPost) return h.turnPost.promise;
      return json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' }, { status: 202 });
    }
    if (path.endsWith('/events')) {
      return new Response(new ReadableStream({ start(controller) { controller.close(); } }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    return json({ error: `unexpected ${method} ${path}` }, { status: 404 });
  };
}

test('upload receipt binds to the opened session and re-uploads to the new session after an executor switch', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: Harness = { renderer: null as never, uploads: [], sessionPosts: [], turnPost: null };
  const fetchImpl = makeFetch(h);
  const renderer = (await mountConversation(fetchImpl)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitForComposer(renderer);
    await addFile(renderer, 'rebind.txt');
    await waitFor(() => h.uploads.some(u => u.session === 's1'));
    assert.deepEqual(h.uploads.filter(u => u.name === 'rebind.txt').map(u => u.session), ['s1']);
    // Wait for the picker to hydrate.
    const trigger = await waitForTestId(renderer, 'steward-model-trigger');
    await act(async () => { trigger.props.onClick(); await flush(10); });
    const chip = await waitForTestId(renderer, 'steward-model-executor-claude-code');
    await act(async () => { chip.props.onClick(); await flush(20); });

    // The session reopened on s2 and the retained File re-uploaded there.
    await waitFor(() => h.uploads.some(u => u.session === 's2' && u.name === 'rebind.txt'));
    const s2Posts = h.sessionPosts.filter(p => p.agent_id === 'claude-code');
    assert.ok(s2Posts.length >= 1, 'executor switch opened the new session with explicit endpoint');
    assert.deepEqual(h.uploads.filter(u => u.name === 'rebind.txt').map(u => u.session), ['s1', 's2']);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('send confirmation removes only the submitted ids and keeps a file added mid-flight', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: Harness = { renderer: null as never, uploads: [], sessionPosts: [], turnPost: null };
  let resolveTurn: ((v: Response) => void) | null = null;
  h.turnPost = { promise: new Promise<Response>(resolve => { resolveTurn = resolve; }), resolve: undefined };
  const fetchImpl = makeFetch(h, { delayTurn: true });
  const renderer = (await mountConversation(fetchImpl)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitForComposer(renderer);
    await addFile(renderer, 'sent-a.txt');
    await addFile(renderer, 'sent-b.txt');
    await waitFor(() => h.uploads.filter(u => u.session === 's1').length === 2);
    // Type a message and submit.
    const textarea = renderer.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'hello' } }); await flush(); });
    const form = renderer.root.findByType('form');
    await act(async () => { form.props.onSubmit({ preventDefault() {} }); await flush(10); });
    // The turn POST is held open; add a brand-new file after the send snapshot.
    await addFile(renderer, 'late-c.txt');
    await waitFor(() => h.uploads.some(u => u.name === 'late-c.txt'));
    // Confirm the held turn acceptance.
    await act(async () => {
      resolveTurn?.(json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' }, { status: 202 }));
      await flush(12);
    });
    const chips = renderer.root.findAllByProps({ className: 'steward-file-name' }).map(n => n.children.join(''));
    assert.ok(!chips.includes('sent-a.txt'), `submitted A removed: ${JSON.stringify(chips)}`);
    assert.ok(!chips.includes('sent-b.txt'), `submitted B removed: ${JSON.stringify(chips)}`);
    assert.ok(chips.includes('late-c.txt'), `newly dropped C survives: ${JSON.stringify(chips)}`);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

async function waitFor(predicate: () => boolean, attempts = 60) {
  for (let i = 0; i < attempts; i++) {
    if (predicate()) return;
    await tick();
  }
  assert.ok(predicate(), 'condition not reached');
}

async function waitForTestId(renderer: ReactTestRenderer, id: string) {
  for (let i = 0; i < 60; i++) {
    const found = renderer.root.findAllByProps({ 'data-testid': id })[0];
    if (found) return found;
    await tick();
  }
  assert.fail(`missing testid ${id}`);
}

test('executor switch read-back that keeps a different model surfaces a clear mismatch notice', async ctx => {
  const { t } = await import('../src/i18n');
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: Harness = { renderer: null as never, uploads: [], sessionPosts: [], turnPost: null };
  const fetchImpl = makeFetch(h, { mismatchModel: 'claude-sonnet-4' });
  const renderer = (await mountConversation(fetchImpl)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitForComposer(renderer);
    const trigger = await waitForTestId(renderer, 'steward-model-trigger');
    await act(async () => { trigger.props.onClick(); await flush(10); });
    const chip = await waitForTestId(renderer, 'steward-model-executor-claude-code');
    await act(async () => { chip.props.onClick(); await flush(20); });
    await waitFor(() => {
      const notice = renderer.root.findAllByProps({ className: 'steward-model-notice' })[0];
      return Boolean(notice);
    });
    const noticeText = renderer.root.findByProps({ className: 'steward-model-notice' }).children.join('');
    assert.ok(noticeText.includes('claude-opus-4-6'), noticeText);
    assert.ok(noticeText.includes('claude-sonnet-4'), noticeText);
    assert.equal(noticeText, t('loopx.stewardModel.readbackMismatch', 'claude-opus-4-6', 'claude-sonnet-4'));
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});
