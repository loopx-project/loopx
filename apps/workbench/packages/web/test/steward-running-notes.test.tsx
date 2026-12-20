import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { ReactElement } from 'react';
import type { DraftNote } from '../src/components/Composer';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 10) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

interface EditorLike { notes: DraftNote[]; setNotes: (n: DraftNote[]) => void }
interface H {
  renderer: ReactTestRenderer;
  streams: Map<string, ReadableStreamDefaultController<Uint8Array>>;
  editor: EditorLike | null;
  setToken: (t: string) => void;
  queueSignal: AbortSignal | null;
  resolveQueue: ((r: Response) => void) | null;
}

async function mount(): Promise<H> {
  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  const h: H = { renderer: null as never, streams: new Map(), editor: null, setToken: () => {}, queueSignal: null, resolveQueue: null };
  let tokenState: [string, (t: string) => void] = ['tok', () => {}];
  function Root() {
    const [token, setToken] = React.useState('tok');
    tokenState = [token, setToken];
    const editor = useStewardDraft(token);
    h.editor = editor as unknown as EditorLike;
    h.setToken = (next: string) => tokenState[1](next);
    return React.createElement(StewardConversation, {
      token, failure: null, deferSessionOpen: false, surface: null, onRefreshSurface() {}, editor,
    });
  }
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    if (method === 'POST' && path.endsWith('/api/chat/sessions') && !path.includes('/turns')) {
      return json({ session_id: 's1' });
    }
    if (path.match(/\/sessions\/s1$/)) return json({ session: { session_id: 's1', executor_endpoint_id: 'codex' }, messages: [] });
    if (path.endsWith('/turns') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as { delivery?: string };
      if (body.delivery === 'queue') {
        h.queueSignal = init?.signal ?? null;
        return new Promise<Response>(resolve => { h.resolveQueue = resolve; });
      }
      return json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' });
    }
    const events = /\/turns\/([^/]+)\/events$/.exec(path);
    if (events) {
      return new Response(new ReadableStream({ start(controller) { h.streams.set(events[1]!, controller); } }));
    }
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) return json({ manager: { runtime: { runtime_profile: 'restricted' } }, adapters: [{ agent_id: 'codex', available: true }] });
    return json({});
  }) as typeof fetch;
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

const note = (id: string): DraftNote => ({ id, quote: `quote ${id}`, comment: '' });

async function startFirstTurn(h: H) {
  const textarea = h.renderer.root.findByType('textarea');
  await act(async () => { textarea.props.onChange({ target: { value: 'first' } }); await flush(); });
  await act(async () => { h.renderer.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flush(12); });
  assert.ok(h.streams.has('t1'), 'first turn is streaming');
}

test('queue success removes only submitted note ids and preserves a note added in flight', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h = await mount();
  ctx.after(async () => { await act(async () => h.renderer.unmount()); });
  try {
    await startFirstTurn(h);
    await act(async () => { h.editor!.setNotes([note('n1'), note('n2')]); await flush(); });
    await act(async () => { h.renderer.root.findByType('textarea').props.onChange({ target: { value: 'queued with notes' } }); await flush(); });
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    assert.ok(h.queueSignal, 'queue POST started');
    // A third note is added while the POST is in flight.
    await act(async () => { h.editor!.setNotes([note('n1'), note('n2'), note('n3')]); await flush(); });
    // Resolve the 202 acceptance.
    await act(async () => {
      h.resolveQueue?.(json({ ok: true, turn_id: 'tq-n', status: 'queued', events_url: '/api/chat/sessions/s1/turns/tq-n/events' }, { status: 202 }));
      for (let i = 0; i < 14; i++) await tick();
    });
    assert.deepEqual(h.editor!.notes.map(n => n.id), ['n3'], 'only the submitted notes are removed; the in-flight note survives');
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('a token change aborts the in-flight running send signal', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h = await mount();
  ctx.after(async () => { await act(async () => h.renderer.unmount()); });
  try {
    await startFirstTurn(h);
    await act(async () => { h.renderer.root.findByType('textarea').props.onChange({ target: { value: 'later' } }); await flush(); });
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    assert.ok(h.queueSignal && !h.queueSignal.aborted);
    await act(async () => { h.setToken('tok-2'); await flush(10); });
    assert.equal(h.queueSignal?.aborted, true, 'running send is aborted on token change');
    h.resolveQueue?.(json({ ok: true, turn_id: 'tq-x', events_url: '/e' }, { status: 202 }));
    await act(async () => { await flush(8); });
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});
