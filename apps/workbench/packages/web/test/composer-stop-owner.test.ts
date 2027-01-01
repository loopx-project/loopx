import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Composer } from '../src/components/Composer.js';
import { readDrafts, threadDraftKey, writeDraft } from '../src/drafts.js';

test('Stop returns to its host-qualified owner even through a remount and concurrent send', async () => {
  const globals = ['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame', 'IS_REACT_ACT_ENVIRONMENT'] as const;
  const previous = globals.map(key => Object.getOwnPropertyDescriptor(globalThis, key));
  const data = new Map<string, string>();
  const storage = { getItem: (key: string) => data.get(key) ?? null, setItem: (key: string, value: string) => { data.set(key, value); } };
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), { localStorage: storage, matchMedia: () => Object.assign(new EventTarget(), { matches: false }), setTimeout, clearTimeout }),
    document: new EventTarget(), requestAnimationFrame: () => 0, cancelAnimationFrame() {}, IS_REACT_ACT_ENVIRONMENT: true,
  });
  const owner = threadDraftKey('stop-test-id', 'remote');
  const other = threadDraftKey('stop-test-id', null);
  const mention = { id: 'pi', kind: 'agent' as const, label: 'Pi', task: 'queued task', cwd: '/work' };
  writeDraft(storage, owner, { text: 'first new send', notes: [] });
  writeDraft(storage, other, { text: 'another host', notes: [] });
  let resolveStop!: (result: { dropped: string[]; mentions: typeof mention[] }) => void;
  const stopped = new Promise<{ dropped: string[]; mentions: typeof mention[] }>(resolve => { resolveStop = resolve; });
  let resolveSend!: () => void;
  const sent = new Promise<void>(resolve => { resolveSend = resolve; });
  let payloads: string[] = [];
  const props: ComponentProps<typeof Composer> = {
    draftKey: owner, running: true, placeholder: '',
    onSend: text => { payloads.push(text); return sent; },
    onStop: () => stopped, header: null, left: null, right: null,
    commands: [], actions: [], hiddenCommands: [], onAction() {}, attachBlocked: null, onError() {}, queued: [],
    onRemoveQueued() {}, onEditQueued: async () => ({ text: '', images: [] }), onSendQueuedNow() {}, restore: null, note: null,
  };
  const mock = { createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }) };
  let box: ReactTestRenderer | undefined;
  const text = () => box!.root.findAllByType('textarea')[0].props;
  try {
    await act(async () => { box = create(createElement(Composer, props), mock); });
    await act(async () => { void box!.root.findByProps({ className: 'send-btn stop' }).props.onClick({}); });
    await act(async () => { box!.unmount(); box = create(createElement(Composer, { ...props, running: false, draftKey: other }), mock); });
    assert.equal(text().value, 'another host');
    await act(async () => { box!.update(createElement(Composer, { ...props, running: false })); });
    assert.equal(text().value, 'first new send');
    await act(async () => { void box!.root.findByProps({ className: 'send-btn' }).props.onClick({ preventDefault() {} }); });
    assert.deepEqual(payloads, ['first new send']);
    await act(async () => { text().onChange({ target: { value: 'new follow-up', selectionStart: 13, selectionEnd: 13 } }); });
    await act(async () => { box!.update(createElement(Composer, { ...props, running: false, draftKey: other })); });
    assert.equal(text().value, 'another host');
    await act(async () => { resolveStop({ dropped: ['queued one', 'queued two'], mentions: [mention] }); await stopped; });
    assert.equal(text().value, 'another host');
    const pending = readDrafts(storage)[owner]!;
    assert.equal(pending.text, 'first new send', 'the separate in-flight send marker survives');
    assert.equal(pending.sending?.text, 'first new send');
    assert.equal(pending.followUp?.text, 'queued one\n\nqueued two\n\nnew follow-up');
    assert.deepEqual(pending.followUp?.mentions, [mention]);
    await act(async () => { resolveSend(); await sent; });
    assert.equal(readDrafts(storage)[owner]?.sending, undefined);
    assert.equal(readDrafts(storage)[owner]?.text, 'queued one\n\nqueued two\n\nnew follow-up');
    assert.deepEqual(readDrafts(storage)[owner]?.mentions, [mention]);
    assert.equal(readDrafts(storage)[other]?.text, 'another host');
    await act(async () => { box!.update(createElement(Composer, { ...props, running: false })); });
    assert.equal(text().value, 'queued one\n\nqueued two\n\nnew follow-up');
  } finally {
    await act(async () => box?.unmount());
    globals.forEach((key, index) => { const descriptor = previous[index]; if (descriptor) Object.defineProperty(globalThis, key, descriptor); else Reflect.deleteProperty(globalThis, key); });
  }
});
