import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { StewardMemorySettings } from '../src/components/StewardMemorySettings.js';
import { t } from '../src/i18n/index.js';
import type { Api, StewardMemorySettings as SettingsValue, StewardMemoryView } from '../src/api.js';

const tick = () => new Promise((r) => setTimeout(r, 10));

function collectText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  const children = (node as { children?: unknown[] }).children;
  return children ? children.map(collectText).join(' ') : '';
}

test('StewardMemorySettings toggles single-authority memory settings and manages Owner delegation preferences', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let view: StewardMemoryView = {
    settings: {
      schema_version: 'steward_memory_machine_defaults_v0',
      enabled: false,
      user_space: 'steward',
      auto_recall: true,
      recall_timeout_seconds: 5,
    },
    health: {
      status: 'disabled',
      configured: true,
      version: null,
      error: null,
    },
    actorPeerId: 'steward-demo',
    preferences: [],
    omittedTopics: [],
  };

  let savedSettingsCalls = 0;
  let upsertedTopics: string[] = [];
  let deletedTopics: string[] = [];

  const api = {
    stewardMemory: async () => view,
    saveStewardMemorySettings: async (next: SettingsValue) => {
      savedSettingsCalls += 1;
      view = {
        ...view,
        settings: next,
        health: next.enabled
          ? { status: 'healthy', configured: true, version: '0.5.0', error: null }
          : { status: 'disabled', configured: true, version: null, error: null },
      };
      return view;
    },
    saveStewardMemoryPreference: async (topic: string, content: string) => {
      upsertedTopics.push(topic);
      view = {
        ...view,
        preferences: [
          ...view.preferences.filter(p => p.topic !== topic),
          {
            topic,
            topicFile: `${topic}.md`,
            content,
            isDelegation: topic.startsWith('delegation-'),
            updatedAt: '2026-12-08T07:00:00Z',
          },
        ],
      };
      return view;
    },
    deleteStewardMemoryPreference: async (topic: string) => {
      deletedTopics.push(topic);
      view = {
        ...view,
        preferences: view.preferences.filter(p => p.topic !== topic),
      };
      return view;
    },
  } as unknown as Api;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(StewardMemorySettings, { api }));
    await tick();
  });

  // Starts disabled with safe health badge.
  const initialText = collectText(renderer.toJSON());
  assert.ok(initialText.includes('OpenViking'));
  assert.equal(initialText.includes('19340'), false);

  // Flip master enabled switch (role="switch") and save -> reveals auto_recall switch & healthy version badge.
  const switchesBefore = renderer.root.findAllByType('button').filter(el => el.props.role === 'switch');
  assert.equal(switchesBefore.length, 1);
  assert.equal(switchesBefore[0].props['aria-checked'], false);
  await act(async () => {
    switchesBefore[0].props.onClick();
    await tick();
  });
  const switchesAfter = renderer.root.findAllByType('button').filter(el => el.props.role === 'switch');
  assert.equal(switchesAfter.length, 2);
  assert.equal(switchesAfter[0].props['aria-checked'], true);
  assert.equal(switchesAfter[1].props['aria-checked'], true);

  const saveSettingsBtn = renderer.root.findAllByType('button').find(
    b => b.props.className === 'primary' && !b.props.disabled,
  );
  assert.ok(saveSettingsBtn);
  await act(async () => {
    saveSettingsBtn.props.onClick();
    await tick();
  });
  assert.equal(savedSettingsCalls, 1);
  assert.equal(view.settings.enabled, true);
  assert.ok(collectText(renderer.toJSON()).includes('0.5.0'));

  // Open add-preference form, save a delegation preference, verify badge renders.
  const addBtn = renderer.root.findAllByType('button').find(b => collectText(b.props.children) === t('stewardMemory.addPreference'));
  assert.ok(addBtn);
  await act(async () => {
    addBtn.props.onClick();
    await tick();
  });
  const topicInput = renderer.root.findAllByType('input').find(el => el.props['aria-label'] === t('stewardMemory.topicLabel'));
  assert.ok(topicInput);
  const textarea = renderer.root.findByType('textarea');
  await act(async () => {
    topicInput.props.onChange({ target: { value: 'delegation-refactoring-and-cleanup' } });
    textarea.props.onChange({ target: { value: 'Delegate cleanup refactors to the architecture seat with net-subtraction gates.' } });
    await tick();
  });
  const savePrefBtn = renderer.root.findAllByType('button').find(
    b => b.props.className === 'primary' && b.props.type === 'button' && !b.props.disabled,
  );
  assert.ok(savePrefBtn);
  await act(async () => {
    savePrefBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(upsertedTopics, ['delegation-refactoring-and-cleanup']);
  const afterAddText = collectText(renderer.toJSON());
  assert.ok(afterAddText.includes('delegation-refactoring-and-cleanup'));
  assert.ok(afterAddText.includes(t('stewardMemory.delegationBadge')));

  // Delete preference removes it.
  const deleteBtn = renderer.root.findAllByType('button').find(
    b => collectText(b.props.children) === t('stewardMemory.delete'),
  );
  assert.ok(deleteBtn);
  await act(async () => {
    deleteBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(deletedTopics, ['delegation-refactoring-and-cleanup']);
  assert.equal(view.preferences.length, 0);

  await act(async () => {
    renderer.unmount();
  });
});
