import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { TestContext } from 'node:test';

const target = {
  executorId: 'codex' as const,
  requiredMode: 'workspace_write' as const,
  sessionId: 's',
  goalId: 'goal',
  agentId: 'reader',
  instance: 'one',
  updatedAt: null,
};

type Change = Array<{ id: string; quote: string; comment: string }>;

async function setup(ctx: TestContext) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer.js');

  const session = new Map<string, string>();
  const local = new Map<string, string>();
  const stubs: Record<string, unknown> = {
    sessionStorage: {
      getItem: (key: string) => session.get(key) ?? null,
      setItem: (key: string, value: string) => session.set(key, value),
      removeItem: (key: string) => session.delete(key),
    },
    localStorage: {
      getItem: (key: string) => local.get(key) ?? null,
      setItem: (key: string, value: string) => local.set(key, value),
      removeItem: (key: string) => local.delete(key),
    },
  };
  const previous = new Map<string, PropertyDescriptor | undefined>();
  for (const [key, value] of Object.entries(stubs)) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }
  ctx.after(() => {
    for (const [key, desc] of previous) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else Reflect.deleteProperty(globalThis, key);
    }
  });

  return { React, act, create, OriginalConversationComposer, session };
}

function mockSendAck(ctx: TestContext, behavior: 'ok' | 'fail' = 'ok') {
  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: unknown, init?: RequestInit) => {
    const urlString = String(url);
    if (init?.method === 'POST' && urlString.includes('/native-turn')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push({ url: urlString, body });
      if (behavior === 'fail') {
        return Response.json({ ok: false, error: 'send failed' }, { status: 500 });
      }
      return Response.json({
        ok: true,
        session_id: 's',
        turn_id: 'turn-1',
        status: 'running',
        client_turn_id: 'managed.input.' + body.operation_id,
        events_url: '/api/chat/sessions/s/turns/turn-1/events',
      });
    }
    return Response.json({ ok: true, messages: [] });
  });
  return posts;
}

test('incoming selection note renders a chip, is consumed once per nonce, and reports the note list', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await setup(ctx);
  const consumed: string[] = [];
  const changes: Change[] = [];
  const note = { id: 'note-1', quote: '选中的原文', comment: '我的评论', nonce: 101 };

  let ui!: ReturnType<typeof create>;
  const render = async (next: typeof note | null) => act(async () => {
    const element = React.createElement(OriginalConversationComposer, {
      target, token: 'tok', onHistory: () => {},
      note: next,
      onNoteConsumed: (id: string) => consumed.push(id),
      onNotesChange: (nextNotes: Change) => changes.push(nextNotes.map(n => ({ id: n.id, quote: n.quote, comment: n.comment }))),
    });
    if (ui) ui.update(element);
    else ui = create(element);
  });

  await render(note);
  assert.deepEqual(consumed, ['note-1']);
  assert.deepEqual(changes.at(-1), [{ id: 'note-1', quote: '选中的原文', comment: '我的评论' }]);
  let strip = ui.root.findByProps({ className: 'note-strip' });
  assert.equal(strip.findByProps({ className: 'note-quote' }).children.join(''), '选中的原文');
  assert.equal(strip.findByProps({ className: 'note-comment' }).children.join(''), '我的评论');
  assert.equal(strip.findByProps({ className: 'note-num' }).children.join(''), '1');

  // Same nonce must not consume twice even if the parent re-renders with a fresh callback.
  await render({ ...note });
  assert.deepEqual(consumed, ['note-1']);

  // A new nonce is consumed again.
  await render({ ...note, nonce: 102 });
  assert.deepEqual(consumed, ['note-1', 'note-1']);
  assert.equal(changes.filter(c => c.length === 1).length >= 2, true);

  // Removing the chip reports an empty note list (highlights disappear).
  await act(async () => { strip = ui.root.findByProps({ className: 'note-strip' }); strip.findByProps({ className: 'quote-remove' }).props.onClick(); });
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 0);
  assert.deepEqual(changes.at(-1), []);

  await act(async () => ui.unmount());
});

test('an inactive (hidden) receiver does not consume a note until it becomes active', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await setup(ctx);
  const consumed: string[] = [];
  const changes: number[] = [];
  const note = { id: 'note-hidden', quote: 'hidden passage', comment: '', nonce: 7 };

  let ui!: ReturnType<typeof create>;
  const render = async (active: boolean, next: typeof note | null) => act(async () => {
    const element = React.createElement(OriginalConversationComposer, {
      target, token: 'tok', active, onHistory: () => {},
      note: next,
      onNoteConsumed: (id: string) => consumed.push(id),
      onNotesChange: (nextNotes: unknown[]) => changes.push(nextNotes.length),
    });
    if (ui) ui.update(element);
    else ui = create(element);
  });

  await render(false, note);
  assert.deepEqual(consumed, []);
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 0);

  await render(true, note);
  assert.deepEqual(consumed, ['note-hidden']);
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 1);
  assert.equal(changes.at(-1), 1);

  await act(async () => ui.unmount());
});

test('send composes withNotes for text+note and note-only, enables empty-text submit, and clears on success', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await setup(ctx);
  const posts = mockSendAck(ctx, 'ok');
  const changes: Change[] = [];
  const note = { id: 'note-send', quote: '引用段落', comment: '评论内容', nonce: 201 };

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, token: 'tok', onHistory: () => {}, onTurnStarted: () => {},
      note,
      onNotesChange: (nextNotes: Change) => changes.push(nextNotes.map(n => ({ id: n.id, quote: n.quote, comment: n.comment }))),
    }));
  });

  const textarea = () => ui.root.findByType('textarea');
  const submit = () => act(async () => { await ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });

  // Note-only: submit enabled despite empty textarea.
  const submitBtn = ui.root.findByProps({ type: 'submit' });
  assert.equal(submitBtn.props.disabled, false, 'notes alone enable submit');
  await submit();
  assert.equal(posts.length, 1);
  assert.equal(posts[0]!.body.message, '[注释 1]\n> 引用段落\n评论：评论内容');
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 0);
  assert.deepEqual(changes.at(-1), []);

  // A second note plus body text composes the note block ahead of the body.
  const note2 = { id: 'note-send-2', quote: '第二段', comment: '', nonce: 202 };
  await act(async () => {
    ui.update(React.createElement(OriginalConversationComposer, {
      target, token: 'tok', onHistory: () => {}, onTurnStarted: () => {},
      note: note2,
      onNotesChange: (nextNotes: Change) => changes.push(nextNotes.map(n => ({ id: n.id, quote: n.quote, comment: n.comment }))),
    }));
  });
  await act(async () => { textarea().props.onChange({ target: { value: '请检查这段' } }); });
  await submit();
  assert.equal(posts.length, 2);
  assert.equal(posts[1]!.body.message, '[注释 1]\n> 第二段\n\n请检查这段');
  assert.deepEqual(changes.at(-1), []);

  await act(async () => ui.unmount());
});

test('a failed send keeps the notes (and draft) instead of dropping them', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await setup(ctx);
  mockSendAck(ctx, 'fail');
  const changes: number[] = [];
  const note = { id: 'note-fail', quote: '不能丢的原文', comment: '保留', nonce: 301 };

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, token: 'tok', onHistory: () => {},
      note,
      onNotesChange: (nextNotes: unknown[]) => changes.push(nextNotes.length),
    }));
  });
  await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value: '正文' } }); });
  await act(async () => { await ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });

  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 1, 'note chip survives failure');
  assert.equal(ui.root.findByType('textarea').props.value, '正文', 'draft survives failure');
  assert.equal(changes.at(-1), 1, 'no empty notes notification after a failed send');
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length >= 1);

  await act(async () => ui.unmount());
});

test('switching target.sessionId clears notes and reports []', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await setup(ctx);
  const changes: number[] = [];
  const note = { id: 'note-switch', quote: '会话 A 的注释', comment: '', nonce: 401 };

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, token: 'tok', onHistory: () => {}, note,
      onNotesChange: (nextNotes: unknown[]) => changes.push(nextNotes.length),
    }));
  });
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 1);

  await act(async () => {
    ui.update(React.createElement(OriginalConversationComposer, {
      target: { ...target, sessionId: 's-other' }, token: 'tok', onHistory: () => {}, note: null,
      onNotesChange: (nextNotes: unknown[]) => changes.push(nextNotes.length),
    }));
  });
  assert.equal(ui.root.findAllByProps({ className: 'note-strip' }).length, 0);
  assert.equal(changes.at(-1), 0);

  await act(async () => ui.unmount());
  assert.equal(changes.at(-1), 0, 'unmount also reports empty notes');
});
