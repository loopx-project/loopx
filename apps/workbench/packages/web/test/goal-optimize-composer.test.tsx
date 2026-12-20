import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Composer } from '../src/components/Composer';
import { t } from '../src/i18n';
import type { GoalDraftResult } from '../src/loopx/goal-draft';

type ComposerProps = React.ComponentProps<typeof Composer>;

const request = '帮我每周检查仓库里的失效文档链接并整理修复清单';
const result: GoalDraftResult = {
  title: '每周失效链接巡检',
  objective: '每周检查仓库文档链接，找出失效项并整理修复清单。',
  completion: '产出失效链接清单与逐项验证状态。',
  boundary: '只读检查；发布或删除前先确认。',
  generatedBy: 'rules',
};

const nodeText = (node: any): string => {
  if (node == null || typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join('');
  return (node.children ?? []).map(nodeText).join('');
};

function setupGlobals() {
  const keys = ['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
  const previous = keys.map(key => Object.getOwnPropertyDescriptor(globalThis, key));
  const data = new Map<string, string>();
  const storage = { getItem: (key: string) => data.get(key) ?? null, setItem: (key: string, value: string) => { data.set(key, value); } };
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), { localStorage: storage, matchMedia: () => Object.assign(new EventTarget(), { matches: false }), setTimeout, clearTimeout }),
    document: new EventTarget(), requestAnimationFrame: () => 0, cancelAnimationFrame() {}, IS_REACT_ACT_ENVIRONMENT: true,
  });
  return () => keys.forEach((key, index) => { const descriptor = previous[index]; if (descriptor) Object.defineProperty(globalThis, key, descriptor); else Reflect.deleteProperty(globalThis, key); });
}

function baseProps(onSend: (...args: any[]) => Promise<void>): ComposerProps {
  return {
    draftKey: 'new:main', running: false, placeholder: '', onSend, onStop() {}, header: null, left: null, right: null,
    commands: [], actions: [], hiddenCommands: [], onAction() {}, attachBlocked: null, onError() {}, queued: [], onRemoveQueued() {},
    onEditQueued: async () => ({ text: '', images: [] }), onSendQueuedNow() {}, restore: null, note: null,
  };
}

test('Composer: the ✨ trigger is absent without goalOptimize and wires accept to the send path only on the loop canvas', async () => {
  const restore = setupGlobals();
  const sent: string[] = [];
  const api = { goalDraft: async () => result };
  const props = baseProps(async (text: string) => { sent.push(text); });
  let renderer: ReactTestRenderer | undefined;
  try {
    // Ordinary chat: no goalOptimize prop -> no trigger even with a long draft.
    await act(async () => {
      renderer = create(React.createElement(Composer, { ...props, draftKey: 'ordinary-chat' }), { createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }) });
    });
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: request } }); });
    assert.equal(renderer!.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn')).length, 0, 'ordinary composer has no optimize button');
    await act(async () => renderer!.unmount());

    // Fresh <新 loop> canvas: the prop enables the trigger.
    await act(async () => {
      renderer = create(React.createElement(Composer, { ...props, goalOptimize: { api, cwd: null } }), { createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }) });
    });
    assert.equal(renderer!.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn')).length, 0, 'empty first screen stays clean');
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: 'short' } }); });
    assert.equal(renderer!.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn')).length, 0, '<6 chars stays hidden');
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: request } }); });
    const btn = renderer!.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    assert.ok(btn, '>=6 chars shows the trigger');

    await act(async () => { btn.props.onClick(); });
    await act(async () => { await new Promise(r => setImmediate(r)); });
    const strip = renderer!.root.findAll(n => n.props.className === 'goal-optimize-strip')[0];
    assert.ok(strip, 'the preview strip renders above the composer');
    assert.ok(nodeText(strip).includes(t('goalOptimize.rulesTag')));
    const accept = renderer!.root.findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.accept')))[0];
    await act(async () => { accept.props.onClick(); await new Promise(r => setImmediate(r)); });
    assert.equal(sent.length, 1, 'accept launches through the existing send path');
    assert.ok(sent[0].includes(result.objective));
    assert.ok(sent[0].includes(result.completion));
    assert.ok(sent[0].includes(result.boundary));
    assert.match(sent[0], /目标/);
    assert.equal(renderer!.root.findByType('textarea').props.value, '', 'the send path clears the box as usual');
  } finally {
    await act(async () => renderer?.unmount());
    restore();
  }
});

interface ComposerHarness {
  renderer: ReactTestRenderer;
  restore: () => void;
  setText: (value: string) => Promise<void>;
  runOptimize: () => Promise<void>;
  clickButton: (label: string) => Promise<void>;
  clickNode: (node: any) => Promise<void>;
  buttonByText: (label: string) => any;
  findByClass: (cls: string) => any;
  textarea: () => any;
  keyDown: (key: string, extra?: Record<string, unknown>) => void;
  rerenderGoal: (goalOptimize: any) => Promise<void>;
  unmount: () => Promise<void>;
}

async function mountOptimizedComposer(
  onSend: (...args: any[]) => any,
  opts: { goalOptimize?: any; sendDisabled?: boolean; disabled?: boolean; goalDraft?: (input: any, signal?: AbortSignal) => Promise<GoalDraftResult> } = {},
): Promise<ComposerHarness> {
  const restore = setupGlobals();
  const api = { goalDraft: opts.goalDraft ?? (async () => result) };
  const goalOptimize = opts.goalOptimize ?? { api, cwd: '/tmp/demo-project' };
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      React.createElement(Composer, { ...baseProps(onSend), goalOptimize, sendDisabled: opts.sendDisabled, disabled: opts.disabled }),
      { createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }) },
    );
  });
  const root = () => renderer.root;
  const flush = () => act(async () => { await new Promise(r => setImmediate(r)); });
  const setText = async (value: string) => {
    await act(async () => { root().findByType('textarea').props.onChange({ target: { value } }); });
  };
  const buttonByText = (label: string) =>
    root().findAll(n => n.type === 'button' && nodeText(n).includes(label))[0];
  const clickNode = async (node: any) => { await act(async () => { node.props.onClick(); await flush(); }); };
  const runOptimize = async () => {
    await setText(request);
    const btn = root().findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await clickNode(btn);
    await flush();
  };
  return {
    renderer, restore, setText, runOptimize, clickNode,
    clickButton: async (label: string) => { const b = buttonByText(label); assert.ok(b, `button ${label}`); await clickNode(b); },
    buttonByText,
    findByClass: (cls: string) => root().findAll(n => n.props.className === cls)[0],
    textarea: () => root().findByType('textarea'),
    keyDown: (key: string, extra: Record<string, unknown> = {}) => {
      root().findByType('textarea').props.onKeyDown({
        key,
        preventDefault() {},
        nativeEvent: { isComposing: false, keyCode: 0 },
        ...extra,
      });
    },
    rerenderGoal: async (next: any) => {
      await act(async () => {
        renderer.update(React.createElement(Composer, { ...baseProps(onSend), goalOptimize: next, sendDisabled: opts.sendDisabled, disabled: opts.disabled }));
      });
    },
    unmount: async () => { await act(async () => renderer.unmount()); restore(); },
  };
}

test('P1#1: clearing the box while the strip is open still launches the formatted Goal via accept', async () => {
  const sent: string[] = [];
  const h = await mountOptimizedComposer(async (text: string) => { sent.push(text); });
  try {
    await h.runOptimize();
    assert.ok(h.findByClass('goal-optimize-strip'), 'strip is ready');
    // The user clears the rough text while the preview stays open.
    await h.setText('');
    assert.equal(h.textarea().props.value, '');
    await h.clickButton(t('goalOptimize.accept'));
    assert.equal(sent.length, 1, 'accept launches despite the cleared box');
    assert.ok(sent[0].includes(result.objective));
    assert.ok(sent[0].includes(result.completion));
    assert.ok(sent[0].includes(result.boundary));
    assert.equal(h.textarea().props.value, '', 'the ordinary send path clears the box');
    assert.equal(h.findByClass('goal-optimize-strip'), undefined, 'strip gone after launch');
  } finally { await h.unmount(); }
});

test('P1#1: accept is a no-op while sendDisabled; the strip and draft survive', async () => {
  const sent: string[] = [];
  const h = await mountOptimizedComposer(async (text: string) => { sent.push(text); }, { sendDisabled: true });
  try {
    await h.runOptimize();
    const accept = h.buttonByText(t('goalOptimize.accept'));
    assert.equal(accept.props.disabled, true, 'accept disabled when sendDisabled');
    await h.clickNode(accept);
    assert.equal(sent.length, 0);
    assert.ok(h.findByClass('goal-optimize-strip'), 'strip stays open');
    assert.equal(h.textarea().props.value, request, 'draft not overwritten');
  } finally { await h.unmount(); }
});

test('P1#1: the trigger is disabled while the host send busy/menu busy/disabled gates are set', async () => {
  const h = await mountOptimizedComposer(async () => {}, { disabled: true });
  try {
    await h.setText(request);
    const btn = h.renderer.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    assert.equal(btn.props.disabled, true, 'trigger disabled with composer disabled');
  } finally { await h.unmount(); }
});

test('P1#3: a normal send dismisses the strip and clears the fill-undo chip', async () => {
  const sent: string[] = [];
  const h = await mountOptimizedComposer(async (text: string) => { sent.push(text); });
  try {
    await h.runOptimize();
    await h.clickButton(t('goalOptimize.fill'));
    assert.ok(h.findByClass('goal-fill-undo'), 'fill chip visible');
    assert.equal(h.findByClass('goal-optimize-strip'), undefined);
    const send = h.renderer.root.findAll(n => n.type === 'button' && n.props.className === 'send-btn')[0];
    await h.clickNode(send);
    assert.equal(sent.length, 1, 'the filled Goal sends');
    assert.equal(h.findByClass('goal-fill-undo'), undefined, 'send clears the fill-undo chip');
    assert.equal(h.findByClass('goal-optimize-strip'), undefined);
  } finally { await h.unmount(); }
});

test('P1#3: switching goalOptimize cwd cancels and clears the preview strip', async () => {
  let abortSignal: AbortSignal | undefined;
  const d = deferredLike<GoalDraftResult>();
  const goalA = { api: { goalDraft: (_i: any, signal?: AbortSignal) => { abortSignal = signal; return d.promise; } }, cwd: '/tmp/project-a' };
  const h = await mountOptimizedComposer(async () => {}, { goalOptimize: goalA });
  try {
    await h.setText(request);
    const btn = h.renderer.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await h.clickNode(btn);
    assert.ok(abortSignal, 'request started with signal');
    await h.rerenderGoal({ api: goalA.api, cwd: '/tmp/project-b' });
    assert.equal(abortSignal!.aborted, true, 'cwd switch aborts the in-flight request');
    assert.equal(h.findByClass('goal-optimize-strip'), undefined);
    await act(async () => d.resolve(result));
  } finally { await h.unmount(); }
});

test('P1#3: removing goalOptimize clears the strip and chip', async () => {
  const h = await mountOptimizedComposer(async () => {});
  try {
    await h.runOptimize();
    await h.clickButton(t('goalOptimize.fill'));
    assert.ok(h.findByClass('goal-fill-undo'));
    await h.rerenderGoal(undefined);
    assert.equal(h.findByClass('goal-fill-undo'), undefined);
    assert.equal(h.findByClass('goal-optimize-strip'), undefined);
    assert.equal(h.renderer.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn')).length, 0, 'trigger unmounts without the prop');
  } finally { await h.unmount(); }
});

test('P2#5: Escape dismisses an active optimize strip; IME composition keeps Escape semantics', async () => {
  let escapeCalls = 0;
  const restore = setupGlobals();
  const api = { goalDraft: async () => result };
  let renderer!: ReactTestRenderer;
  try {
    await act(async () => {
      renderer = create(
        React.createElement(Composer, { ...baseProps(async () => {}), goalOptimize: { api, cwd: null }, onEscape: () => { escapeCalls += 1; } }),
        { createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }) },
      );
    });
    const root = () => renderer.root;
    await act(async () => { root().findByType('textarea').props.onChange({ target: { value: request } }); });
    const btn = root().findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await act(async () => { btn.props.onClick(); await new Promise(r => setImmediate(r)); });
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0]);
    // IME composing Escape must be left to the IME: neither optimize dismiss nor host onEscape runs.
    await act(async () => {
      root().findByType('textarea').props.onKeyDown({ key: 'Escape', preventDefault() {}, nativeEvent: { isComposing: true, keyCode: 229 } });
    });
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0], 'IME Escape leaves the strip');
    assert.equal(escapeCalls, 0, 'IME Escape does not trigger host onEscape');
    // Plain Escape dismisses the strip and stops propagation to onEscape.
    await act(async () => {
      root().findByType('textarea').props.onKeyDown({ key: 'Escape', preventDefault() {}, nativeEvent: { isComposing: false, keyCode: 0 } });
    });
    assert.equal(root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'Escape dismisses the strip');
    assert.equal(escapeCalls, 0, 'optimize Escape does not also trigger host onEscape');
  } finally {
    await act(async () => renderer.unmount());
    restore();
  }
});

test('P1#2: Composer fill shows the undo-fill chip and undo restores the exact pre-fill text', async () => {
  const h = await mountOptimizedComposer(async () => {});
  try {
    await h.runOptimize();
    await h.clickButton(t('goalOptimize.fill'));
    const chip = h.findByClass('goal-fill-undo');
    assert.ok(chip, 'chip rendered in the composer');
    assert.ok(nodeText(chip).includes(t('goalOptimize.undoFill')));
    assert.ok((h.textarea().props.value as string).includes(result.objective));
    await h.clickButton(t('goalOptimize.undoFill'));
    assert.equal(h.textarea().props.value, request, 'undo restores exact original');
    assert.equal(h.findByClass('goal-fill-undo'), undefined);
  } finally { await h.unmount(); }
});

function deferredLike<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
