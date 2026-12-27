import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { AutoTitleSettings, ExtensionViewProps } from '@calli/extension-api/web';
import { AutoTitleView } from '../../ext-autotitle/src/AutoTitleView.tsx';

(globalThis as unknown as { React: typeof React }).React = React;

const nodeText = (node: unknown): string => {
  if (node == null || typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join('');
  if (typeof node === 'object' && 'children' in node) {
    return (((node as { children?: unknown[] }).children) ?? []).map(nodeText).join('');
  }
  return '';
};

const flush = async () => {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
};

function setup(initialRules = 'old') {
  let saved: AutoTitleSettings = {
    agent: 'codex',
    model: null,
    rules: initialRules,
    trigger: 'finished',
    again: false,
    goalTitles: false,
  };
  let failNextSave = false;
  const calls: string[] = [];

  const host = {
    locale: () => 'en' as const,
    agents: () => [{ id: 'codex', label: 'Codex', available: true, permissionModes: ['ask'] }],
    threads: {
      snapshot: () => [{ id: 'th-1', title: 'Recent thread', updatedAt: '2026-12-27T00:00:00Z' }],
      subscribe: () => () => {},
    },
    ui: {
      Popover: ({ trigger }: { trigger: React.ReactNode }) => React.createElement('div', null, trigger),
      PopoverOption: ({ children }: { children: React.ReactNode }) => React.createElement('div', null, children),
      AgentMark: ({ agentId }: { agentId: string }) => React.createElement('span', null, agentId),
      EmptyState: ({ text }: { text: string }) => React.createElement('div', null, text),
      Icon: () => null,
    },
    autotitle: {
      load: async () => ({
        settings: { ...saved },
        status: { last: null, error: null },
        pass: null,
        defaultRules: 'default',
      }),
      models: async () => [{ id: 'gpt-6', label: 'GPT-6' }],
      save: async (patch: Partial<AutoTitleSettings>) => {
        calls.push(`save:${patch.rules ?? ''}`);
        if (failNextSave) {
          failNextSave = false;
          throw new Error('save rejected');
        }
        saved = { ...saved, ...patch };
        return { ...saved };
      },
      preview: async () => {
        calls.push(`preview:${saved.rules}`);
        return { title: `Result for ${saved.rules}` };
      },
      organize: async () => ({ queued: 0 }),
    },
  } as unknown as ExtensionViewProps['host'];

  let renderer!: ReactTestRenderer;
  act(() => { renderer = create(React.createElement(AutoTitleView, { host })); });

  const tryButton = (): ReactTestInstance =>
    renderer.root.findAllByType('button').find(b => b.props.className === 'autotitle-button primary' && nodeText(b).trim() === 'Try it')!;
  const rulesBox = (): ReactTestInstance => renderer.root.findByType('textarea');
  const resultStatus = () => renderer.root.findAll(n => n.props?.className === 'autotitle-result');
  const saveError = () => renderer.root.findAll(n => n.props?.['data-testid'] === 'autotitle-save-error');
  const retryButton = () => saveError()[0]?.findByType('button');

  return {
    renderer,
    calls,
    setFailNextSave: (value: boolean) => { failNextSave = value; },
    tryButton,
    rulesBox,
    resultStatus,
    saveError,
    retryButton,
    unmount: () => act(() => renderer.unmount()),
  };
}

test('failed rules save during trial skips preview, clears stale result, keeps retry hint, and leaves button retryable', async () => {
  const h = setup('old');
  try {
    await flush();

    // First verify direct preview when rules are unchanged.
    await act(async () => { h.tryButton().props.onClick(); });
    await flush();
    assert.deepEqual(h.calls, ['preview:old']);
    assert.equal(h.resultStatus().length, 1);
    assert.match(nodeText(h.resultStatus()[0]), /Result for old/);

    // Edit rules and make save fail; trial must abort before calling preview.
    act(() => { h.rulesBox().props.onChange({ target: { value: 'new' } }); });
    h.setFailNextSave(true);
    await act(async () => { h.tryButton().props.onClick(); });
    await flush();

    assert.deepEqual(h.calls, ['preview:old', 'save:new'], 'failed save must not call preview with stale rules');
    assert.equal(h.resultStatus().length, 0, 'no stale preview result stays rendered');
    assert.equal(h.saveError().length, 1, 'save error and retry control remain visible');
    assert.equal(h.tryButton().props.disabled, false, 'trial button returns to retryable state');

    // Retry via the save error link, then preview runs with the newly saved rules directly.
    await act(async () => { h.retryButton()!.props.onClick(); });
    await flush();
    assert.equal(h.saveError().length, 0);
    await act(async () => { h.tryButton().props.onClick(); });
    await flush();

    assert.deepEqual(h.calls, ['preview:old', 'save:new', 'save:new', 'preview:new']);
    assert.equal(h.resultStatus().length, 1);
    assert.match(nodeText(h.resultStatus()[0]), /Result for new/);
  } finally {
    h.unmount();
  }
});

test('retrying trial directly after a failed rules save persists new rules and previews them', async () => {
  const h = setup('old');
  try {
    await flush();
    act(() => { h.rulesBox().props.onChange({ target: { value: 'updated' } }); });
    h.setFailNextSave(true);

    await act(async () => { h.tryButton().props.onClick(); });
    await flush();
    assert.deepEqual(h.calls, ['save:updated']);
    assert.equal(h.saveError().length, 1);
    assert.equal(h.tryButton().props.disabled, false);

    // Next click on Try saves successfully and previews the updated rules.
    await act(async () => { h.tryButton().props.onClick(); });
    await flush();
    assert.deepEqual(h.calls, ['save:updated', 'save:updated', 'preview:updated']);
    assert.equal(h.saveError().length, 0);
    assert.equal(h.resultStatus().length, 1);
    assert.match(nodeText(h.resultStatus()[0]), /Result for updated/);
  } finally {
    h.unmount();
  }
});
