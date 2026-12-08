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

test('StewardMemorySettings renders dual switches, recall telemetry, and generic Owner standing preferences without domain specialization', async () => {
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
    preferencesDirectory: 'viking://user/steward/peers/steward-demo/memories/preferences/owner/',
    preferences: [],
    omittedTopics: [],
    lastRecall: null,
    recentRecalls: [],
    sessionSync: {
      activeSessions: 1,
      memoryTypes: ['profile', 'entities', 'events'],
      lastSyncedAt: '2026-12-08T08:00:00Z',
      lastArchivedAt: null,
    },
  };

  let savedSettingsCalls = 0;
  const upsertedTopics: string[] = [];
  const deletedTopics: string[] = [];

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
        lastRecall: next.enabled
          ? {
              at: '2026-12-08T08:01:00Z',
              sessionId: 'thread-demo',
              ownerFiles: 1,
              senderFiles: 0,
              search: 'hits',
              hits: [{ uri: 'viking://user/steward/memories/events/hit.md', category: 'events', score: 0.84 }],
              latencyMs: 42,
            }
          : null,
      };
      return view;
    },
    saveStewardMemoryPreference: async (topic: string, content: string) => {
      upsertedTopics.push(topic);
      view = {
        ...view,
        preferences: [
          ...view.preferences.filter(p => p.topic !== topic),
          { topic, topicFile: `${topic}.md`, content, updatedAt: '2026-12-08T08:00:00Z' },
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

  const initialText = collectText(renderer.toJSON());
  assert.ok(initialText.includes('OpenViking'));
  assert.equal(initialText.includes('19340'), false);

  // Flip master enabled switch and save -> reveals auto_recall switch, recall telemetry, and session extraction policy.
  const switchesBefore = renderer.root.findAllByType('button').filter(el => el.props.role === 'switch');
  assert.equal(switchesBefore.length, 1);
  await act(async () => {
    switchesBefore[0].props.onClick();
    await tick();
  });
  const switchesAfter = renderer.root.findAllByType('button').filter(el => el.props.role === 'switch');
  assert.equal(switchesAfter.length, 2);

  const saveSettingsBtn = renderer.root.findAllByType('button').find(
    b => b.props.className === 'primary' && !b.props.disabled,
  );
  assert.ok(saveSettingsBtn);
  await act(async () => {
    saveSettingsBtn.props.onClick();
    await tick();
  });
  assert.equal(savedSettingsCalls, 1);
  const enabledText = collectText(renderer.toJSON());
  assert.ok(enabledText.includes('0.5.0'));
  assert.ok(enabledText.includes('profile · entities · events'));
  assert.ok(enabledText.includes('viking://user/steward/memories/events/hit.md'));
  assert.ok(enabledText.includes('84'));

  // Add a generic standing preference (arbitrary topic, zero forced prefix).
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
    topicInput.props.onChange({ target: { value: 'pr-monitor-strategy-and-mergeability' } });
    textarea.props.onChange({ target: { value: 'Prioritize mergeable PRs and lead with direct links.' } });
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
  assert.deepEqual(upsertedTopics, ['pr-monitor-strategy-and-mergeability']);
  assert.ok(collectText(renderer.toJSON()).includes('pr-monitor-strategy-and-mergeability'));

  // Delete preference removes it cleanly.
  const deleteBtn = renderer.root.findAllByType('button').find(
    b => collectText(b.props.children) === t('stewardMemory.delete'),
  );
  assert.ok(deleteBtn);
  await act(async () => {
    deleteBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(deletedTopics, ['pr-monitor-strategy-and-mergeability']);
  assert.equal(view.preferences.length, 0);

  await act(async () => {
    renderer.unmount();
  });
});
