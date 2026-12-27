import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, type VideoRef } from '../src/api.js';
import { ThreadView } from '../src/components/ThreadView.js';
import type { Item } from '../src/timeline.js';

const video: VideoRef = { id: 'video-id', name: 'demo.mp4', mimeType: 'video/mp4', size: 12 };
const file: VideoRef = { id: 'file-id', name: 'brief.txt', mimeType: 'text/plain', size: 16 };
const image = { id: 'image-id', mimeType: 'image/png' };

async function editor(ctx: TestContext, input: Partial<Extract<Item, { kind: 'user' }>> = {}) {
  const bodies: Array<Record<string, unknown>> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    assert.equal(url, '/api/threads/thread/turns/turn/edit');
    assert.equal(init?.method, 'POST');
    bodies.push(JSON.parse(String(init?.body)));
    return Response.json({ turnId: 'replacement', revision: 9 });
  });
  const api = new Api('test-token');
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(<ThreadView items={[{ kind: 'user', key: 'message', turnId: 'turn', text: 'original', images: [image], videos: [video, file], ...input }]} roots={[]} loadImage={async () => new Blob()} loadFile={async () => new Blob()} revision={7} onEdit={async (turn, body) => { await api.editTurn('thread', turn, body); }} />);
  });
  ctx.after(() => act(() => ui.unmount()));
  const button = (name: string) => ui.root.findAllByType('button').find(node => String(node.props.className).split(' ').includes(name))!;
  const open = () => act(() => button('message-edit-btn').props.onClick());
  const change = (text: string) => act(() => ui.root.findByType('textarea').props.onChange({ target: { value: text, style: {}, scrollHeight: 20 } }));
  const remove = (id: string) => act(() => ui.root.findAllByType('button').find(node => node.props.className === 'message-edit-file' && node.props.title.includes(id))!.props.onClick());
  const send = () => act(async () => { await button('primary').props.onClick(); });
  await open();
  return { bodies, ui, button, open, change, remove, send };
}

test('editing text submits the existing video and file IDs as well as image IDs', async ctx => {
  const { bodies, change, send } = await editor(ctx);
  await change('corrected instructions');
  await send();
  assert.equal(bodies.length, 1);
  const { requestId, ...body } = bodies[0];
  assert.ok(requestId);
  assert.deepEqual(body, { text: 'corrected instructions', images: ['image-id'], videos: ['video-id', 'file-id'], revision: 7 });
});

test('removing a file is deliberate, and cancel/reopen restores the original attachment selection', async ctx => {
  const { bodies, button, open, remove, send } = await editor(ctx);
  await remove('brief.txt');
  await act(() => button('ghost').props.onClick());
  assert.equal(bodies.length, 0);
  await open();
  await remove('demo.mp4');
  await send();
  assert.deepEqual(bodies[0].videos, ['file-id']);
  assert.deepEqual(bodies[0].images, ['image-id']);
});

test('file-only edits can send a retained file, but neither button nor shortcut sends an entirely empty edit', async ctx => {
  const { bodies, ui, button, change, remove, send } = await editor(ctx, { text: '', images: [], videos: [file] });
  assert.equal(button('primary').props.disabled, false);
  await remove('brief.txt');
  assert.equal(button('primary').props.disabled, true);
  await act(async () => ui.root.findByType('textarea').props.onKeyDown({ key: 'Enter', ctrlKey: true, nativeEvent: { isComposing: false }, preventDefault() {} }));
  assert.equal(bodies.length, 0);
  await change('text-only replacement');
  await send();
  assert.deepEqual(bodies[0].videos, []);
});

test('pure-image edits still require text and retain the image without implicit files', async ctx => {
  const { bodies, change, send, button } = await editor(ctx, { images: [image], videos: undefined });
  await change('');
  assert.equal(button('primary').props.disabled, true); // preserve the existing pure-image edit constraint
  await send();
  assert.equal(bodies.length, 0);
  await change('revised image caption');
  await send();
  assert.equal(bodies.length, 1);
  assert.deepEqual(bodies[0].images, ['image-id']);
  assert.deepEqual(bodies[0].videos, []);
});


test('removing an existing image still works and produces a text-only replacement', async ctx => {
  const { bodies, ui, send } = await editor(ctx, { videos: undefined });
  await act(() => ui.root.findByProps({ className: 'message-edit-image' }).props.onClick());
  await send();
  assert.deepEqual(bodies[0].images, []);
  assert.deepEqual(bodies[0].videos, []);
  assert.equal(bodies[0].text, 'original');
});

test('a retained file is sufficient for an attachment-only replacement', async ctx => {
  const { bodies, change, send } = await editor(ctx, { images: [], videos: [file] });
  await change('   ');
  await send();
  assert.deepEqual(bodies[0].videos, ['file-id']);
  assert.equal(String(bodies[0].text).trim(), '');
});

test('editing text in a message without attachments does not add any', async ctx => {
  const { bodies, change, send } = await editor(ctx, { images: [], videos: undefined });
  await change('new text');
  await send();
  assert.deepEqual(bodies[0].images, []);
  assert.deepEqual(bodies[0].videos, []);
});
