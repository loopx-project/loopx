import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseManagerHistory } from '../src/loopx/manager.js';
import { readOriginalHistory } from '../src/loopx/original-conversations.js';

const target = { sessionId: 's', goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null };
const session = { session_id: 's', session_mode: 'managed_runtime', goal_id: 'goal', goal_instance_id: 'one',
  channel_id: 'agent.reader', managed_agent_id: 'reader', status: 'active', agent_id: 'codex' };
const image = { name: 'map.png', data_url: 'data:image/png;base64,AQID' };

test('only explicit session support shows the image control and recovers image-only history', async ctx => {
  const messages = [
    { role: 'user', message_id: 'one', text: '', attachments: [image] },
    { role: 'user', text: '', attachments: [{ data_url: 'https://example.invalid/image.png' }] },
    { role: 'user', text: '', attachments: [{ data_url: 'data:image/svg+xml;base64,AQID' }] },
    { role: 'agent', text: '', attachments: [image] },
  ];
  assert.deepEqual(parseManagerHistory(messages), []);
  let enabled = false;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => Response.json(url.includes('?') ?
    { ...session, ok: true, schema_version: 'loopx_chat_session_list_v1', sessions: [session] } :
    { ok: true, schema_version: 'loopx_chat_store_v1', messages,
      session: { ...session, ...(enabled ? { steering_images: true } : {}) } }));
  const read = () => readOriginalHistory(target, undefined, new AbortController().signal);
  assert.equal((await read())?.imagesEnabled, false);
  enabled = true;
  const result = await read();
  assert.equal(result?.imagesEnabled, true);
  assert.equal(result?.messages.length, 1);
  assert.deepEqual(result?.messages[0]?.images, [image]);
});

test('image-only steering pins an uncertain retry to the original turn across reloads', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer.js');
  const store = new Map<string, string>();
  const stubs = {
    React, sessionStorage: {
      getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, text: string) => store.set(key, text),
      removeItem: (key: string) => store.delete(key),
    },
    Image: class {
      naturalWidth = 1;
      naturalHeight = 1;
      onload?: () => void;
      set src(_url: string) { this.onload?.(); }
    },
    FileReader: class {
      result = '';
      onload?: () => void;
      async readAsDataURL(file: File) {
        this.result = 'data:' + file.type + ';base64,' + Buffer.from(await file.arrayBuffer()).toString('base64');
        this.onload?.();
      }
    },
  };
  for (const [key, value] of Object.entries(stubs)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => previous ? Object.defineProperty(globalThis, key, previous) : Reflect.deleteProperty(globalThis, key));
  }
  const sent: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    sent.push({ url, body });
    return Response.json({ ok: true, session_id: 's', turn_id: sent.length === 1 ? 'wrong' : 'first',
      status: 'delivered', created: false, client_ingress_id: body.client_ingress_id });
  });
  let ui!: ReturnType<typeof create>;
  const open = async (turnId: string, imagesEnabled = true) => {
    await act(async () => {
      ui = create(React.createElement(OriginalConversationComposer, {
        target, imagesEnabled, onHistory: () => {}, activeTurn: { turnId, status: 'running', eventsPath: '/events', startedAt: null },
      }));
    });
  };
  const close = async () => { await act(async () => ui.unmount()); };
  const file = (...bytes: number[]) => new File([new Uint8Array(bytes)], 'map.png', { type: 'image/png' });
  const paste = async (input: File) => {
    await act(async () => {
      ui.root.findByType('textarea').props.onPaste({ clipboardData: { files: [input] }, preventDefault() {} });
    });
  };
  const send = async () => {
    await act(async () => {
      ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
      await new Promise<void>(resolve => setImmediate(resolve));
    });
  };
  await open('first', false);
  assert.equal(ui.root.findAllByType('input').length, 0);
  await close();
  await open('first');
  await paste(file(1, 2, 3));
  await send();
  assert.equal(sent.length, 1);
  assert.equal(sent[0]!.body.message, '');
  assert.deepEqual(sent[0]!.body.attachments, [image]);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.equal(store.size, 1);
  assert.ok(!Array.from(store.values())[0]!.includes('data:image'));
  await close();
  await open('next');
  await send();
  await paste(file(3, 2, 1));
  await send();
  assert.equal(sent.length, 1, 'no caption-only retry or changed bytes');
  await act(async () => ui.root.findByProps({ className: 'attachment-remove' }).props.onClick());
  await paste(file(1, 2, 3));
  await send();
  assert.match(sent[0]!.url, /\/turns\/first\/steer$/);
  assert.deepEqual(sent[1], sent[0]);
  assert.equal(store.size, 0);
  assert.equal(ui.root.findAllByType('img').length, 0);
  await close();
});
