import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { OriginalConversationComposer } from '../src/components/OriginalConversationComposer';

(globalThis as unknown as { React: typeof React }).React = React;
const target = { sessionId: 's', goalId: 'goal', agentId: 'writer', instance: 'one', updatedAt: null };
const session = { session_id: 's', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'one', channel_id: 'agent.writer',
  session_mode: 'managed_runtime', status: 'idle', agent_id: 'codex' };

/** The composer reads its session before a send; a send is accepted at once. */
function core(ctx: TestContext, sent: string[]) {
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      sent.push(JSON.parse(String(init.body)).message);
      return Response.json({ turn_id: `turn-${sent.length}`, events_url: `/api/chat/sessions/s/turns/turn-${sent.length}/events` });
    }
    return Response.json(url.includes('?')
      ? { ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'one', sessions: [session] }
      : { ok: true, schema_version: 'loopx_chat_store_v1', session, messages: [] });
  });
}

async function globals(ctx: TestContext, values: Record<string, unknown>) {
  for (const [key, value] of Object.entries(values)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => previous ? Object.defineProperty(globalThis, key, previous) : Reflect.deleteProperty(globalThis, key));
  }
}

test('Enter sends from a keyboard as in any conversation; Shift+Enter, an IME and a touch keyboard keep the line', async ctx => {
  const sent: string[] = [];
  core(ctx, sent);
  const pointer = { fine: true };
  await globals(ctx, { sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, window: { matchMedia: () => ({ matches: pointer.fine }) } });
  const started: string[] = [];
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, { target, onHistory() {}, onTurnStarted: turn => { started.push(turn.turnId); } }));
  });
  const key = async (pressed: { key: string; shiftKey?: boolean; composing?: boolean }) => {
    const prevented: boolean[] = [];
    await act(async () => {
      ui.root.findByType('textarea').props.onKeyDown({ ...pressed, nativeEvent: { isComposing: Boolean(pressed.composing), keyCode: pressed.composing ? 229 : 13 },
        preventDefault: () => prevented.push(true) });
    });
    return prevented.length;
  };
  const type = async (text: string) => { await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value: text } }); }); };

  await type('first');
  assert.equal(await key({ key: 'Enter', shiftKey: true }), 0, 'Shift+Enter starts a new line');
  assert.equal(await key({ key: 'Enter', composing: true }), 0, 'the Enter that confirms an IME candidate is not a send');
  assert.deepEqual(sent, []);
  assert.equal(await key({ key: 'Enter' }), 1, 'Enter sends instead of inserting a newline');
  assert.deepEqual(sent, ['first']);
  assert.deepEqual(started, ['turn-1']);
  assert.equal(ui.root.findByType('textarea').props.value, '', 'the message leaves the box');

  pointer.fine = false;
  await type('second');
  assert.equal(await key({ key: 'Enter' }), 0, 'a touch keyboard keeps Enter for new lines: the button sends');
  assert.deepEqual(sent, ['first']);
  await act(async () => ui.unmount());
});

test('a picked starter fills the composer or switches it to dispatching; a pending attempt keeps its words', async ctx => {
  core(ctx, []);
  const store = new Map<string, string>();
  await globals(ctx, { sessionStorage: { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, text: string) => store.set(key, text),
    removeItem: (key: string) => store.delete(key) } });
  let ui!: ReturnType<typeof create>;
  const show = async (starter: { text?: string; dispatch?: boolean } | null) => {
    await act(async () => {
      ui = create(React.createElement(OriginalConversationComposer, { target, starter, onHistory() {} }));
    });
  };
  const box = () => ui.root.findByType('textarea');
  const toggles = () => ui.root.findAll(node => node.type === 'button' && String(node.props.className).includes('original-dispatch-toggle'));
  const dispatching = () => toggles()[0]!.props['aria-pressed'];

  await show({ text: 'How is it going?' });
  assert.equal(box().props.value, 'How is it going?');
  assert.equal(dispatching(), false);
  await act(async () => { ui.update(React.createElement(OriginalConversationComposer, { target, starter: { dispatch: true }, onHistory() {} })); });
  assert.equal(dispatching(), true);
  assert.equal(box().props.value, 'How is it going?', 'switching to dispatching keeps the words');
  await act(async () => ui.unmount());

  store.set(JSON.stringify(['loopx.original.send', 'goal', 'one', 'writer', 's']), JSON.stringify({ message: 'kept', id: 'attempt-1', turnId: 'turn-9' }));
  await show({ text: 'new words' });
  assert.equal(box().props.value, 'kept');
  assert.equal(box().props.readOnly, true, 'an attempt waiting for its receipt is not replaced');
  assert.equal(toggles().length, 0, 'and nothing switches it to dispatching meanwhile');
  await act(async () => ui.unmount());
});
