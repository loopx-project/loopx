import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ReactElement } from 'react';
import {
  ManagerError, parseManagerHistory, sendManagerTurn, uploadStewardFile, type ChatUpload,
} from '../src/loopx/manager.js';

const upload: ChatUpload = {
  id: 'a'.repeat(32), name: 'requirements.txt', mime_type: 'text/plain', size: 18,
  download_url: `/api/chat/sessions/s1/uploads/${'a'.repeat(32)}`,
};

test('history keeps uploads only when attachment rendering is enabled and drops forged URLs', () => {
  const row = {
    message_id: 'm1', role: 'user', text: '', created_at: null,
    uploads: [upload, { ...upload, id: 'b'.repeat(32), download_url: 'https://example.invalid/steal' }],
  };
  assert.equal(parseManagerHistory([row]).length, 0);
  const messages = parseManagerHistory([row], { includeImages: true });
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
  const result = await sendManagerTurn('tok', 's1', '', 'client-1', undefined, undefined, { uploads: [upload.id] });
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

test('uploadStewardFile preserves the merged Core upload error contract (413/403/404 codes)', async t => {
  // Mirrors loopx/chat/steward_uploads.py + daemon proxy.ts in #11853: the client
  // must surface the exact status/error_code so the UI can classify too-large,
  // owner-gated and missing-session/upload failures consistently.
  const cases = [
    { status: 413, errorCode: 'steward_upload_too_large', body: { ok: false, error: 'upload exceeds the 25MB limit', error_code: 'steward_upload_too_large' } },
    { status: 403, errorCode: 'steward_upload_owner', body: { ok: false, error: 'local-owner Steward access required', error_code: 'steward_upload_owner' } },
    { status: 404, errorCode: 'http_404', body: { ok: false, error: 'upload was not found' } },
  ] as const;
  let index = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    const current = cases[index++]!;
    return new Response(JSON.stringify(current.body), { status: current.status, headers: { 'Content-Type': 'application/json' } });
  });
  for (const expected of cases) {
    await assert.rejects(
      () => uploadStewardFile('tok', 's1', new File(['abc'], 'a.txt', { type: 'text/plain' })),
      (cause: unknown) => cause instanceof ManagerError
        && cause.status === expected.status
        && cause.code === expected.errorCode,
    );
  }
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
