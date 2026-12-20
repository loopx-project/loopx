import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ReactElement } from 'react';
import {
  parseManagerHistory, sendManagerTurn, uploadStewardFile, type ChatUpload,
} from '../src/loopx/manager.js';

const upload: ChatUpload = {
  id: 'a'.repeat(32), name: 'requirements.txt', mime_type: 'text/plain', size: 18,
  download_url: `/api/chat/sessions/s1/uploads/${'a'.repeat(32)}`,
};

test('history keeps uploads only for the selected Steward session and drops forged URLs', () => {
  const row = {
    message_id: 'm1', role: 'user', text: '', created_at: null,
    uploads: [upload, { ...upload, id: 'b'.repeat(32), download_url: 'https://example.invalid/steal' }],
  };
  assert.equal(parseManagerHistory([row]).length, 0);
  const messages = parseManagerHistory([row], { uploadSessionId: 's1' });
  assert.equal(messages.length, 1);
  assert.deepEqual(messages[0]?.uploads, [upload]);
});

test('sendManagerTurn includes validated upload ids and permits an empty text body', async t => {
  let body: Record<string, unknown> = {};
  t.mock.method(globalThis, 'fetch', async (_input: RequestInfo | URL, init?: RequestInit) => {
    body = JSON.parse(String(init?.body));
    return new Response(JSON.stringify({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' }), {
      status: 202, headers: { 'Content-Type': 'application/json' },
    });
  });
  const result = await sendManagerTurn('tok', 's1', '', 'client-1', undefined, { uploads: [upload.id] });
  assert.equal(result.turnId, 't1');
  assert.equal(body.message, '');
  assert.deepEqual(body.uploads, [upload.id]);
});

test('uploadStewardFile sends raw bytes, encoded filename and content type', async t => {
  let headers = new Headers();
  let body: BodyInit | null | undefined;
  t.mock.method(globalThis, 'fetch', async (_input: RequestInfo | URL, init?: RequestInit) => {
    headers = new Headers(init?.headers);
    body = init?.body;
    return new Response(JSON.stringify({ ok: true, upload }), {
      status: 201, headers: { 'Content-Type': 'application/json' },
    });
  });
  const file = new File(['hello'], 'hello.txt', { type: 'text/plain' });
  const accepted = await uploadStewardFile('tok', 's1', file);
  assert.deepEqual(accepted, upload);
  assert.equal(headers.get('X-Filename'), encodeURIComponent('hello.txt'));
  assert.equal(headers.get('Content-Type'), 'text/plain');
  assert.equal(headers.get('Authorization'), 'Bearer tok');
  assert.equal(body, file);
});

test('steward + menu uses the canonical anchored rows and closes before opening image or file pickers', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  const { t } = await import('../src/i18n');
  const { openStewardPlus } = await import('./popover-test-utils');
  const clicks: string[] = [];
  function Harness() {
    const editor = useStewardDraft('tok');
    return React.createElement(StewardConversation, {
      token: 'tok', failure: null, deferSessionOpen: true, surface: null, onRefreshSurface() {}, editor,
    });
  }
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(Harness), {
      createNodeMock: (element: ReactElement) => {
        const props = element.props as { type?: string; accept?: string };
        if (element.type === 'input' && props.type === 'file') {
          return { click: () => clicks.push(props.accept ?? '') };
        }
        return null;
      },
    });
  });
  ctx.after(() => act(() => ui.unmount()));

  await openStewardPlus(ui);
  const menu = ui.root.findAllByProps({ role: 'menu' })
    .find(node => node.props['aria-label'] === t('loopx.stewardAdd'))!;
  assert.match(menu.props.className, /pop-panel anchored-pop/);
  const labels = menu.findAllByProps({ className: 'pop-item-label' }).map(node => node.children.join(''));
  assert.deepEqual(labels, [t('loopx.stewardAddImage'), t('loopx.stewardUploadFile')]);

  await act(async () => {
    menu.findAllByProps({ role: 'menuitem' })[0]!.props.onClick();
  });
  assert.deepEqual(clicks, ['image/*']);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-plus-btn' }).props['aria-expanded'], false);

  await openStewardPlus(ui);
  const reopened = ui.root.findAllByProps({ role: 'menu' })
    .find(node => node.props['aria-label'] === t('loopx.stewardAdd'))!;
  await act(async () => { reopened.findAllByProps({ role: 'menuitem' })[1]!.props.onClick(); });
  assert.deepEqual(clicks, ['image/*', '']);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-plus-btn' }).props['aria-expanded'], false);
});

test('upload replies must identify the exact stored object in the sending session', async t => {
  for (const invalid of [
    { ...upload, download_url: upload.download_url.replace('/s1/', '/s2/') },
    { ...upload, id: 'b'.repeat(32) },
    { ...upload, size: -1 },
  ]) {
    const stub = t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({ upload: invalid })));
    await assert.rejects(uploadStewardFile('tok', 's1', new File(['x'], 'x.txt')), { status: 502 });
    stub.mock.restore();
  }
});

test('a file-only message with a full-length Unicode name and a structured MIME survives reload', async ctx => {
  const { readManagerSessionSnapshot } = await import('../src/loopx/manager');
  const valid = { ...upload, name: '🌈'.repeat(176) + '.txt', mime_type: 'application/vnd.demo!v2' };
  const foreign = { ...upload, download_url: upload.download_url.replace('/s1/', '/s2/') };
  ctx.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({
    session: { session_id: 's1' }, messages: [{ role: 'user', text: '', uploads: [valid, foreign] }],
  })));
  const snapshot = await readManagerSessionSnapshot('tok', 's1');
  assert.deepEqual(snapshot.messages[0]?.uploads, [valid]);
});

for (const deferred of [false, true]) test('file-only submission keeps the next draft, deferred=' + deferred, async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { StewardPage } = await import('../src/components/StewardPage');
  const json = (row: unknown) => new Response(JSON.stringify(row));
  const posted: { message: string; uploads: string[]; client_turn_id: string }[] = [];
  let accept!: (value: Response) => void;
  let uploads = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string, init: RequestInit) => {
    const path = new URL(input, 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 's1' });
    if (path.endsWith('/sessions/s1')) return json({ session: { session_id: 's1' }, messages: [] });
    if (path.endsWith('/uploads')) {
      const file = init.body as File;
      const id = (++uploads).toString().repeat(32);
      return json({ upload: { ...upload, id, name: file.name, download_url: '/api/chat/sessions/s1/uploads/' + id } });
    }
    if (path.endsWith('/turns')) {
      posted.push(JSON.parse(String(init.body)));
      return new Promise<Response>(resolve => { accept = resolve; });
    }
    if (path.endsWith('/events')) return new Response('');
    return json({});
  });
  const view = (unavailable = false, token = 'owner') => React.createElement(StewardPage, {
    token, unavailable: unavailable && 'offline', failure: null, deferSessionOpen: deferred,
    surface: null, onRefreshSurface() {},
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(view()); });
  ctx.after(() => act(() => ui.unmount()));
  const add = (name: string) => act(async () => {
    const input = ui.root.findAllByProps({ type: 'file' }).find(node => !node.props.accept)!;
    input.props.onChange({ target: { files: [new File(['example'], name)], value: '' } });
  });
  const send = () => act(async () => { ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });
  const names = () => ui.root.findAllByProps({ className: 'steward-file-chips' })
    .flatMap(row => row.findAllByProps({ className: 'steward-file-name' }).map(item => item.children.join('')));
  await add('first.txt');
  assert.equal(uploads, deferred ? 0 : 1);
  await send();
  assert.equal(uploads, 1);
  assert.deepEqual(posted[0]?.uploads, ['1'.repeat(32)]);
  assert.equal(posted[0]?.message, '');
  await add('later.txt');
  await act(async () => { accept(json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' })); });
  assert.deepEqual(names(), ['later.txt']);
  await act(async () => ui.update(view(true)));
  await act(async () => ui.update(view()));
  assert.deepEqual(names(), ['later.txt']);
  await act(async () => ui.update(view(false, 'other')));
  assert.deepEqual(names(), []);
});

test('a hidden sender cancels its upload and a late receipt cannot replace the retry', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { StewardPage } = await import('../src/components/StewardPage');
  const requests: { signal: AbortSignal; resolve: (response: Response) => void }[] = [];
  const turns: { uploads: string[]; client_turn_id: string }[] = [];
  let session = 's1';
  const json = (body: unknown) => new Response(JSON.stringify(body));
  const receipt = (id: string) => json({ upload: { ...upload, id, download_url: '/api/chat/sessions/' + session + '/uploads/' + id } });
  ctx.mock.method(globalThis, 'fetch', async (input: string, init: RequestInit) => {
    const path = new URL(input, 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: session });
    if (path.endsWith('/sessions/' + session)) return json({ session: { session_id: session }, messages: [] });
    if (path.endsWith('/uploads')) return new Promise<Response>(resolve => {
      requests.push({ signal: init.signal!, resolve });
    });
    if (path.endsWith('/turns')) {
      turns.push(JSON.parse(String(init.body)));
      return new Response('', { status: 502 });
    }
    return json({});
  });
  const view = (hidden = false) => React.createElement(StewardPage, {
    token: 'same-owner', unavailable: hidden && 'offline', failure: null, surface: null, onRefreshSurface() {},
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(view()); });
  ctx.after(() => act(() => ui.unmount()));
  const send = () => act(async () => { ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });
  const reopen = async () => {
    await act(async () => ui.update(view(true)));
    await act(async () => ui.update(view()));
  };
  await act(async () => {
    const input = ui.root.findAllByProps({ type: 'file' }).find(node => !node.props.accept)!;
    input.props.onChange({ target: { files: [new File(['content'], 'doc.txt')], value: '' } });
  });
  await reopen();
  assert.equal(requests[0]!.signal.aborted, true);
  assert.equal(requests.length, 2);
  await act(async () => requests[1]!.resolve(new Response('', { status: 403 })));
  await send();
  assert.equal(turns.length, 0);
  await act(async () => { ui.root.findByProps({ className: 'steward-file-retry' }).props.onClick(); });
  await act(async () => requests[2]!.resolve(receipt('b'.repeat(32))));
  await act(async () => requests[0]!.resolve(receipt('a'.repeat(32))));
  await send();
  await reopen();
  await send();
  assert.equal(requests.length, 3, 'same session reuses the confirmed receipt');
  assert.deepEqual(turns[0]?.uploads, ['b'.repeat(32)]);
  assert.equal(turns.length, 2);
  assert.deepEqual(turns[1], turns[0], 'unknown outcome reuses the client turn ID and attachments');
  session = 's2';
  await reopen();
  assert.equal(requests.length, 4);
  await act(async () => requests[3]!.resolve(receipt('c'.repeat(32))));
  await send();
  assert.deepEqual(turns[2]?.uploads, ['c'.repeat(32)]);
  assert.notEqual(turns[2]?.client_turn_id, turns[0]?.client_turn_id);
});
