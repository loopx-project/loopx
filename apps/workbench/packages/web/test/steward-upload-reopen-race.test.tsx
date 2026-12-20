import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { ReactElement } from 'react';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 8) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

function machineConfig() {
  return {
    schema_version: 'steward_executor_machine_defaults_v1',
    executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
    selection_policy: 'preferred', eligible_endpoints: [],
    endpoint_models: { codex: { model: 'gpt-5.4', reasoning_effort: 'high' } },
  };
}

interface H {
  renderer: ReactTestRenderer;
  uploadPosts: { session: string; name: string; signal?: AbortSignal | null }[];
  gates: Array<(r: Response) => void>;
}

async function mount(fetchImpl: typeof fetch, defer: boolean): Promise<H> {
  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  globalThis.fetch = fetchImpl;
  const h: H = { renderer: null as never, uploadPosts: [], gates: [] };
  function Root() {
    const editor = useStewardDraft('tok');
    return React.createElement(StewardConversation, {
      token: 'tok', failure: null, deferSessionOpen: defer, surface: null, onRefreshSurface() {}, editor,
    });
  }
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(React.createElement(Root), {
      createNodeMock: (element: ReactElement) => {
        const props = element.props as { type?: string };
        if (element.type === 'input' && props.type === 'file') return { click() {} };
        return null;
      },
    });
    await flush(10);
  });
  h.renderer = renderer;
  return h;
}

function fileInput(renderer: ReactTestRenderer) {
  return renderer.root.findAllByProps({ type: 'file' }).find(node => !node.props.accept)!;
}

function textOf(node: unknown): string {
  if (node == null) return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  const candidate = node as { children?: unknown };
  return candidate.children ? textOf(candidate.children) : '';
}

async function addFile(renderer: ReactTestRenderer, name: string) {
  const file = new File([name], name, { type: 'text/plain' });
  await act(async () => {
    fileInput(renderer).props.onChange({ target: { files: [file], value: '' } });
    await flush();
  });
}

async function addFiles(renderer: ReactTestRenderer, names: string[]) {
  const files = names.map(name => new File([name], name, { type: 'text/plain' }));
  await act(async () => {
    fileInput(renderer).props.onChange({ target: { files, value: '' } });
    await flush();
  });
}

function baseFetch(h: H, opts: { gateUploads?: boolean; gateNames?: string[]; failNames?: string[]; profile?: { value: 'restricted' | 'trusted_owner' } } = {}) {
  const stored = machineConfig();
  return async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: { runtime: { runtime_profile: opts.profile?.value ?? 'restricted' }, channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] } },
        adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true }],
      });
    }
    if (path === '/api/loopx/api/chat/sessions' && method === 'POST') return json({ session_id: 's1' });
    if (/\/api\/chat\/sessions\/s1$/.test(path)) return json({ session: { session_id: 's1', channel_id: 'manager', executor_endpoint_id: 'codex' }, messages: [] });
    const uploadMatch = /\/api\/chat\/sessions\/(s1)\/uploads$/.exec(path);
    if (uploadMatch && method === 'POST') {
      const name = (init?.body as File)?.name ?? 'upload.bin';
      h.uploadPosts.push({ session: uploadMatch[1]!, name, signal: init?.signal });
      if (opts.failNames?.includes(name)) {
        return json({ error: 'upload failed on purpose' }, { status: 500 });
      }
      if (opts.gateUploads || opts.gateNames?.includes(name)) {
        return new Promise<Response>(resolve => h.gates.push(resolve));
      }
      const id = 'a'.repeat(32);
      return json({ ok: true, upload: { id, name, mime_type: 'text/plain', size: 5, download_url: `/api/chat/sessions/s1/uploads/${id}` } }, { status: 201 });
    }
    if (path.endsWith('/machine-configuration/preview')) return json({ plan_revision: 'plan-1', current_revision: 'rev-1' });
    if (path.endsWith('/machine-configuration/apply')) {
      Object.assign(stored, body.namespace_configuration);
      const ns = body.namespace_configuration as { runtime_profile?: 'restricted' | 'trusted_owner' };
      if (ns?.runtime_profile && opts.profile) opts.profile.value = ns.runtime_profile;
      return json({ transaction_id: 'tx-1' });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      return json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } }, capability_catalog: { capabilities: [] } });
    }
    if (/\/turns$/.test(path) && method === 'POST') return json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' }, { status: 202 });
    if (path.endsWith('/events')) return new Response(new ReadableStream({ start(c) { c.close(); } }), { headers: { 'Content-Type': 'text/event-stream' } });
    return json({ error: `unexpected ${method} ${path}` }, { status: 404 });
  };
}

async function waitFor(predicate: () => boolean, attempts = 80) {
  for (let i = 0; i < attempts; i++) {
    if (predicate()) return;
    await tick();
  }
  assert.ok(predicate(), 'condition not reached');
}

test('deferred first send uploads each file exactly once despite the session-binding effect', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: H = { renderer: null as never, uploadPosts: [], gates: [] };
  const renderer = (await mount(baseFetch(h, { gateUploads: true }), true)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    // In deferred mode the composer is available before any session exists.
    await addFile(renderer, 'once.txt');
    assert.equal(h.uploadPosts.length, 0, 'no upload before a session exists');
    const textarea = renderer.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'hello' } }); await flush(); });
    const form = renderer.root.findByType('form');
    await act(async () => { form.props.onSubmit({ preventDefault() {} }); await flush(12); });
    // The first send opened s1 and started the upload; the session effect must not start a twin.
    await waitFor(() => h.uploadPosts.some(u => u.name === 'once.txt'));
    await act(async () => { await flush(12); });
    assert.deepEqual(h.uploadPosts.map(u => u.name), ['once.txt'], 'exactly one POST /uploads for the file');
    assert.equal(h.uploadPosts.length, 1);
    // Release the gated upload and let the send settle.
    await act(async () => { h.gates.forEach(g => g(json({ ok: true, upload: { id: 'a'.repeat(32), name: 'once.txt', mime_type: 'text/plain', size: 5, download_url: '/x' } }, { status: 201 }))); await flush(12); });
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('an aborted uploading row resets to pending and re-uploads when the same session reopens', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: H = { renderer: null as never, uploadPosts: [], gates: [] };
  const profile = { value: 'restricted' as 'restricted' | 'trusted_owner' };
  const renderer = (await mount(baseFetch(h, { gateUploads: true, profile }), false)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitFor(() => renderer.root.findAllByType('textarea')[0]?.props.disabled === false);
    await addFile(renderer, 'slow.txt');
    await waitFor(() => h.uploadPosts.some(u => u.name === 'slow.txt'));
    const firstSignal = h.uploadPosts[0]!.signal;
    assert.equal(firstSignal?.aborted, false);
    assert.equal(h.uploadPosts.length, 1);

    // Switch to trusted via the shield: the write flips the mock profile, the readback
    // converges, and the handler tears down (s1 -> null) then reopens the same s1.
    const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
    await act(async () => { trigger.props.onClick(); await flush(10); });
    await act(async () => { renderer.root.findByProps({ 'data-steward-tier': 'trusted_owner' }).props.onClick(); await flush(); });
    const confirmBtn = renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' });
    await act(async () => { confirmBtn.props.onClick(); await flush(20); });

    // The in-flight upload for the old binding was aborted.
    await waitFor(() => Boolean(firstSignal?.aborted), 40);
    // Reopening s1 picked the reset row back up and issued a fresh upload POST.
    await waitFor(() => h.uploadPosts.filter(u => u.name === 'slow.txt').length >= 2, 80);
    assert.deepEqual(h.uploadPosts.map(u => u.session), ['s1', 's1'], 'both uploads target the same reopened session');
    assert.notEqual(h.uploadPosts[0]!.signal, h.uploadPosts[1]!.signal, 'a fresh controller is used for the retry');

    // Release both gated uploads; the retry settles and the row becomes ready.
    await act(async () => {
      h.gates.forEach(g => g(json({ ok: true, upload: { id: 'b'.repeat(32), name: 'slow.txt', mime_type: 'text/plain', size: 5, download_url: '/x' } }, { status: 201 })));
      await flush(16);
    });
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('reopen keeps an error attachment row and its retry button while another row re-uploads', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: H = { renderer: null as never, uploadPosts: [], gates: [] };
  const profile = { value: 'restricted' as 'restricted' | 'trusted_owner' };
  const renderer = (await mount(baseFetch(h, { gateUploads: true, failNames: ['bad.txt'], profile }), false)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitFor(() => renderer.root.findAllByType('textarea')[0]?.props.disabled === false);
    // bad.txt fails terminal: it must settle into the error state with a retry action.
    await addFile(renderer, 'bad.txt');
    await waitFor(() => renderer.root.findAllByProps({ className: 'steward-file-retry' }).length > 0);
    const badRetry = () => renderer.root.findAllByProps({ className: 'steward-file-retry' })
      .find(btn => String(btn.props['aria-label'] ?? '').includes('bad.txt'));
    await waitFor(() => Boolean(badRetry()));
    assert.equal(badRetry()!.props.disabled, undefined);
    // slow.txt stays gated (uploading) across the reopen.
    await addFile(renderer, 'slow.txt');
    await waitFor(() => h.uploadPosts.some(u => u.name === 'slow.txt'));

    // Shield switch reopens s1 (s1 -> null -> s1).
    const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
    await act(async () => { trigger.props.onClick(); await flush(10); });
    await act(async () => { renderer.root.findByProps({ 'data-steward-tier': 'trusted_owner' }).props.onClick(); await flush(); });
    const confirmBtn = renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' });
    await act(async () => { confirmBtn.props.onClick(); await flush(20); });

    // slow.txt re-uploads after the reopen; bad.txt is never reset to stuck pending.
    await waitFor(() => h.uploadPosts.filter(u => u.name === 'slow.txt').length >= 2, 80);
    await act(async () => { await flush(10); });
    const retryAfter = badRetry();
    assert.ok(retryAfter, 'bad.txt retry button survives reopen');
    const badChip = renderer.root.findAllByProps({ className: 'steward-file-chip is-draft status-error' })
      .find(node => textOf(node).includes('bad.txt'));
    assert.ok(badChip, 'bad.txt chip retains the status-error class');
    assert.ok(JSON.stringify(renderer.toJSON()).includes(t('loopx.stewardUploadFailed')), 'error copy remains visible');
    assert.equal(h.uploadPosts.filter(u => u.name === 'bad.txt').length, 1,
      'the terminal error row is not silently re-POSTed by the binding effect');

    await act(async () => {
      h.gates.forEach(g => g(json({ ok: true, upload: { id: 'c'.repeat(32), name: 'slow.txt', mime_type: 'text/plain', size: 5, download_url: '/x' } }, { status: 201 })));
      await flush(12);
    });
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('deferred multi-file send posts each upload exactly once even when a fast file completes first', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: H = { renderer: null as never, uploadPosts: [], gates: [] };
  // big.bin stays gated; small.txt resolves immediately and becomes ready before the
  // send loop reaches it.
  const renderer = (await mount(baseFetch(h, { gateNames: ['big.bin'] }), true)).renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await addFiles(renderer, ['big.bin', 'small.txt']);
    assert.equal(h.uploadPosts.length, 0, 'no upload before the deferred session opens');
    const textarea = renderer.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'send both files' } }); await flush(); });
    const form = renderer.root.findByType('form');
    await act(async () => { form.props.onSubmit({ preventDefault() {} }); await flush(12); });

    await waitFor(() => h.uploadPosts.some(u => u.name === 'big.bin'));
    await waitFor(() => h.uploadPosts.some(u => u.name === 'small.txt'));
    // small.txt is fast: its first POST already settled before big is released.
    await act(async () => { await flush(12); });
    assert.deepEqual(h.uploadPosts.map(u => u.name).sort(), ['big.bin', 'small.txt'],
      'binding effect started exactly one POST per file');

    // Release big.bin; the send loop then reaches the already-ready small.txt row and
    // must reuse its receipt instead of issuing a second POST.
    await act(async () => { h.gates.forEach(g => g(json({ ok: true, upload: { id: 'd'.repeat(32), name: 'big.bin', mime_type: 'application/octet-stream', size: 7, download_url: `/api/chat/sessions/s1/uploads/${'d'.repeat(32)}` } }, { status: 201 }))); await flush(16); });
    await act(async () => { await flush(12); });

    const counts = new Map<string, number>();
    for (const post of h.uploadPosts) counts.set(post.name, (counts.get(post.name) ?? 0) + 1);
    assert.equal(counts.get('big.bin'), 1, 'big.bin receives exactly one POST /uploads');
    assert.equal(counts.get('small.txt'), 1, 'small.txt receives exactly one POST /uploads (fast receipt reused)');
    assert.equal(h.uploadPosts.length, 2, 'no duplicate upload for any file');
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});
