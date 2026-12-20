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
