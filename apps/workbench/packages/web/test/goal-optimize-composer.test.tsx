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

const codexMention = { id: 'codex', kind: 'agent' as const, label: 'codex' };
const statusCommand = { name: 'status', description: 'Show status', kind: 'command' as const };
const pngBytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13]);

/** Minimal Image/FileReader/URL stubs so a real file-pick runs through prepareImage in node tests. */
function installImageStubs(): () => void {
  const prevImage = Object.getOwnPropertyDescriptor(globalThis, 'Image');
  const prevReader = Object.getOwnPropertyDescriptor(globalThis, 'FileReader');
  const prevCreate = URL.createObjectURL;
  const prevRevoke = URL.revokeObjectURL;
  class StubImage {
    naturalWidth = 120;
    naturalHeight = 80;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    set src(_url: string) { this.onload?.(); }
  }
  class StubFileReader {
    result = '';
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    async readAsDataURL(blob: Blob) {
      const buffer = Buffer.from(await blob.arrayBuffer());
      this.result = `data:${blob.type};base64,${buffer.toString('base64')}`;
      this.onload?.();
    }
  }
  Object.defineProperty(globalThis, 'Image', { value: StubImage, configurable: true });
  Object.defineProperty(globalThis, 'FileReader', { value: StubFileReader, configurable: true });
  URL.createObjectURL = () => 'blob:goal-optimize-test-shot';
  URL.revokeObjectURL = () => {};
  return () => {
    if (prevImage) Object.defineProperty(globalThis, 'Image', prevImage);
    else Reflect.deleteProperty(globalThis, 'Image');
    if (prevReader) Object.defineProperty(globalThis, 'FileReader', prevReader);
    else Reflect.deleteProperty(globalThis, 'FileReader');
    URL.createObjectURL = prevCreate;
    URL.revokeObjectURL = prevRevoke;
  };
}

interface ScopeProbe {
  renderer: ReactTestRenderer;
  sent: any[][];
  api: { goalDraft: (input: any, signal?: AbortSignal) => Promise<GoalDraftResult> };
  signal: { current?: AbortSignal };
  typeAt: (value: string) => Promise<void>;
  updateGoal: (goalOptimize: any) => Promise<void>;
  flush: () => Promise<void>;
  unmount: () => Promise<void>;
}

async function mountScopeProbe(initialCwd: string, onSend: (...args: any[]) => void): Promise<ScopeProbe> {
  const restoreGlobals = setupGlobals();
  const restoreImages = installImageStubs();
  const d = deferredLike<GoalDraftResult>();
  const signal: { current?: AbortSignal } = { current: undefined };
  const api = { goalDraft: (_input: any, sig?: AbortSignal) => { signal.current = sig; return d.promise; } };
  const sent: any[][] = [];
  let renderer!: ReactTestRenderer;
  const props = () => ({
    ...baseProps(async (...args: any[]) => { sent.push(args); await onSend(...args); }),
    commands: [statusCommand],
    mentionOptions: [codexMention],
  });
  await act(async () => {
    renderer = create(React.createElement(Composer, { ...props(), goalOptimize: { api, cwd: initialCwd } }), {
      createNodeMock: () => ({ style: {}, focus() {}, scrollTo() {}, scrollIntoView() {}, querySelector: () => ({ scrollIntoView() {} }), contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
    });
  });
  const flush = () => act(async () => { await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r)); });
  const typeAt = async (value: string) => {
    await act(async () => {
      renderer.root.findByType('textarea').props.onChange({ target: { value, selectionStart: value.length, selectionEnd: value.length } });
    });
  };
  const updateGoal = async (next: any) => {
    await act(async () => { renderer.update(React.createElement(Composer, { ...props(), goalOptimize: next })); });
  };
  return {
    renderer, sent, api, signal, typeAt, updateGoal, flush,
    unmount: async () => {
      await act(async () => renderer.unmount());
      restoreImages();
      restoreGlobals();
      await act(async () => d.resolve(result));
    },
  };
}

/**
 * The P1 regression: a cwd change / prop removal must not detach the draft identity. Content added
 * through state-only paths (slash-command pick, @mention pick, image pick) must still land in
 * draftRef and reach onSend with exact text/mentions/images, while the transition cancels the
 * in-flight optimization and removes the stale strip.
 */
async function assertScopeTransitionKeepsDraft(kind: 'cold-start' | 'cwd-switch' | 'off'): Promise<void> {
  const probe = await mountScopeProbe(kind === 'cold-start' ? '' : '/tmp/project-a', () => Promise.resolve());
  try {
    const root = () => probe.renderer.root;
    await probe.typeAt(request);
    const optimizeBtn = () => root().findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await act(async () => { optimizeBtn().props.onClick(); });
    await probe.flush();
    assert.ok(probe.signal.current, `${kind}: optimization started`);

    const nextGoal = kind === 'cold-start'
      ? { api: probe.api, cwd: '/tmp/project-a' }
      : kind === 'cwd-switch'
        ? { api: probe.api, cwd: '/tmp/project-b' }
        : undefined;
    await probe.updateGoal(nextGoal);
    assert.equal(probe.signal.current!.aborted, true, `${kind}: transition aborts the in-flight request`);
    assert.equal(root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, `${kind}: stale strip dismissed`);

    // Clear the long request, then exercise each state-only content path AFTER the transition.
    await probe.typeAt('');
    await probe.typeAt('/stat');
    await probe.flush();
    const statusRow = root().findAll(n => n.type === 'button' && n.props.className?.includes?.('command-item'))
      .find(n => nodeText(n).includes('status'));
    assert.ok(statusRow, `${kind}: /status row visible`);
    await act(async () => { statusRow.props.onClick(); });
    assert.equal(root().findByType('textarea').props.value, '/status ');

    await probe.typeAt('/status @codex');
    await probe.flush();
    const mentionRow = root().findAll(n => n.props.role === 'option' && n.props.className?.includes?.('pop-item'))
      .find(n => nodeText(n).includes('codex'));
    assert.ok(mentionRow, `${kind}: @codex mention row visible`);
    await act(async () => { mentionRow.props.onClick(); });
    await probe.flush();

    const file = new File([pngBytes], 'shot.png', { type: 'image/png' });
    const fileInput = root().findAll(n => n.type === 'input' && n.props.type === 'file')[0];
    await act(async () => { fileInput.props.onChange({ target: { files: [file], value: '' } }); });
    await probe.flush();

    const sendBtn = root().findByProps({ className: 'send-btn' });
    await act(async () => { sendBtn.props.onClick({ preventDefault() {} }); });
    await probe.flush();

    assert.equal(probe.sent.length, 1, `${kind}: exactly one send`);
    const [text, images, mentions] = probe.sent[0];
    assert.equal(String(text).trim(), '/status', `${kind}: exact slash text survives (got ${JSON.stringify(text)})`);
    assert.equal(images.length, 1, `${kind}: image not dropped`);
    assert.equal(images[0].name, 'shot.png');
    assert.equal(mentions.length, 1, `${kind}: mention not dropped`);
    assert.equal(mentions[0].id, 'codex');
  } finally {
    await probe.unmount();
  }
}

test('R3-P1: cold-start cwd load (\'\' -> \'/tmp/project-a\') keeps slash/mention/image and cancels optimize', async () => {
  await assertScopeTransitionKeepsDraft('cold-start');
});

test('R3-P1: cwd switch (\'/tmp/project-a\' -> \'/tmp/project-b\') keeps slash/mention/image and cancels optimize', async () => {
  await assertScopeTransitionKeepsDraft('cwd-switch');
});

test('R3-P1: goalOptimize toggled off keeps slash/mention/image and dismisses the strip', async () => {
  await assertScopeTransitionKeepsDraft('off');
});

function docEscape(init: Record<string, unknown> = {}) {
  const event = new Event('keydown');
  Object.assign(event, { key: 'Escape', isComposing: false, keyCode: 0, ...init });
  return event;
}

test('R3-P2#2: document Escape from the ✨ button / strip cancels loading, closes the strip and refocuses the textarea', async () => {
  const restore = setupGlobals();
  const d = deferredLike<GoalDraftResult>();
  let abortSignal: AbortSignal | undefined;
  const api = { goalDraft: (_i: any, signal?: AbortSignal) => { abortSignal = signal; return d.promise; } };
  const focusCalls: string[] = [];
  let renderer!: ReactTestRenderer;
  try {
    await act(async () => {
      renderer = create(
        React.createElement(Composer, { ...baseProps(async () => {}), commands: [statusCommand], goalOptimize: { api, cwd: '/tmp/project-a' } }),
        {
          createNodeMock: (element: any) => element.type === 'textarea'
            ? { style: {}, focus: () => focusCalls.push('textarea'), scrollTo() {}, scrollIntoView() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }
            : { style: {}, focus() {}, scrollTo() {}, scrollIntoView() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) },
        },
      );
    });
    const root = () => renderer.root;
    const flush = () => act(async () => { await new Promise(r => setImmediate(r)); });
    const trigger = () => root().findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await act(async () => { root().findByType('textarea').props.onChange({ target: { value: request } }); });
    await act(async () => { trigger().props.onClick(); });
    await flush();
    assert.equal(abortSignal?.aborted, false, 'loading started');

    // Focus is on the ✨ button in the real browser: the textarea handler never sees this Escape.
    await act(async () => { document.dispatchEvent(docEscape()); });
    assert.equal(abortSignal!.aborted, true, 'document Escape cancels the in-flight request');
    assert.equal(root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'loading surface closes');
    assert.ok(focusCalls.includes('textarea'), 'focus returns to the textarea');
    await act(async () => d.resolve(result));

    // Ready strip: Escape dispatched while a strip button holds focus (same document path).
    await act(async () => { trigger().props.onClick(); });
    await flush();
    await flush();
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0], 'strip ready');
    const callsBefore = focusCalls.length;
    // IME composition must be ignored by the document handler.
    await act(async () => { document.dispatchEvent(docEscape({ isComposing: true, keyCode: 229 })); });
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0], 'IME Escape leaves the strip');
    assert.equal(focusCalls.length, callsBefore, 'IME Escape does not refocus');
    await act(async () => { document.dispatchEvent(docEscape()); });
    assert.equal(root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'plain document Escape closes the strip');
    assert.ok(focusCalls.length > callsBefore, 'plain Escape refocuses the textarea');

    // A higher-priority open slash menu owns Escape: the optimize strip must yield.
    await act(async () => { trigger().props.onClick(); });
    await flush();
    await flush();
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0], 'strip ready again');
    await act(async () => { root().findByType('textarea').props.onChange({ target: { value: '/sta', selectionStart: 4, selectionEnd: 4 } }); });
    await flush();
    assert.ok(root().findAll(n => n.props.className?.includes?.('command-item')).length > 0, 'slash menu open');
    await act(async () => { document.dispatchEvent(docEscape()); });
    assert.ok(root().findAll(n => n.props.className === 'goal-optimize-strip')[0], 'open slash menu makes optimize Escape yield');
  } finally {
    await act(async () => renderer.unmount());
    restore();
  }
});

test('R3-P2#3: re-optimizing while a fill-undo chip exists keeps a single layer (undoCount 0) and no stack', async () => {
  const h = await mountOptimizedComposer(async () => {});
  try {
    await h.runOptimize();
    await h.clickButton(t('goalOptimize.fill'));
    assert.equal(h.renderer.root.findAll(n => n.props.className === 'goal-fill-undo').length, 1, 'one undo chip after fill');
    // Re-run optimization on the filled text: run() clears fillUndo and the phase gate hides it.
    const btn = h.renderer.root.findAll(n => n.props.className?.includes?.('goal-optimize-btn'))[0];
    await h.clickNode(btn);
    await act(async () => { await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r)); });
    const undoCount = h.renderer.root.findAll(n => n.props.className === 'goal-fill-undo').length;
    assert.equal(undoCount, 0, 'strictly single layer: no undo chip stacked under the new strip');
    assert.ok(h.findByClass('goal-optimize-strip'), 'the fresh strip is shown on its own');
  } finally { await h.unmount(); }
});

test('Composer: forwards selected agent and model into goalDraft and renders model attribution', async () => {
  const seen: any[] = [];
  const h = await mountOptimizedComposer(async () => {}, {
    goalOptimize: {
      api: {
        goalDraft: async (input: any) => {
          seen.push(input);
          return { ...result, generatedBy: 'model', agent: 'agy-cli', model: 'gemini-4-neon' };
        },
      },
      cwd: '/tmp/demo-project',
      agent: 'agy-cli',
      model: 'gemini-4-neon',
    },
  });
  try {
    await h.runOptimize();
    assert.equal(seen.length, 1);
    assert.equal(seen[0].agent, 'agy-cli');
    assert.equal(seen[0].model, 'gemini-4-neon');
    const strip = h.findByClass('goal-optimize-strip');
    assert.ok(strip);
    assert.ok(nodeText(strip).includes(t('goalOptimize.aiByTag', 'gemini-4-neon')));
  } finally { await h.unmount(); }
});

function deferredLike<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
