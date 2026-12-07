import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  applyDispatchPresetPatch,
  builtinPresetId,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  type DispatchPresetPatch,
  type DispatchPresetSettings,
} from '../../daemon/src/dispatch-presets.js';
import { DispatchPresetDialog, type DispatchPresetSelection } from '../src/components/DispatchPresetDialog.js';
import type { AgentInfo, Api } from '../src/api.js';

const tick = () => new Promise((r) => setTimeout(r, 10));

test('DispatchPresetDialog sorts [thread] -> [global] -> [custom] -> [builtin], saves custom presets, and persists scope on submit', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let currentSettings: DispatchPresetSettings = applyDispatchPresetPatch(EMPTY_DISPATCH_PRESET_SETTINGS, {
    upsertPreset: {
      id: 'preset_custom_1',
      name: 'My Claude Opus',
      agent: 'claude',
      model: 'claude-opus-4',
      effort: 'high',
      permissionMode: 'auto_edit',
    },
    globalDefaultPresetId: 'preset_custom_1',
  });

  const agents: AgentInfo[] = [
    {
      id: 'agy',
      label: 'Agy',
      adapter: 'agy',
      icon: '',
      available: true,
      capabilities: { modelCatalog: true, effortLevels: ['medium', 'high'], permissionModes: ['ask', 'auto_edit'] },
    } as unknown as AgentInfo,
    {
      id: 'claude',
      label: 'Claude Code',
      adapter: 'claude',
      icon: '',
      available: true,
      capabilities: { modelCatalog: true, effortLevels: ['low', 'medium', 'high'], permissionModes: ['ask', 'auto_edit'] },
    } as unknown as AgentInfo,
    {
      id: 'offline',
      label: 'Offline',
      adapter: 'pi',
      icon: '',
      available: false,
      capabilities: { modelCatalog: false, effortLevels: [], permissionModes: [] },
    } as unknown as AgentInfo,
  ];

  const api = {
    models: async (agentId: string) =>
      agentId === 'agy'
        ? [{ id: 'gemini-4-neon', label: 'Gemini 4 Neon', default: true, efforts: ['medium', 'high'] }]
        : [{ id: 'claude-opus-4', label: 'Opus', efforts: ['low', 'medium', 'high'] }],
    patchDispatchPresets: async (patch: DispatchPresetPatch) => {
      currentSettings = applyDispatchPresetPatch(currentSettings, patch);
      return currentSettings;
    },
  } as unknown as Api;

  let submitted: DispatchPresetSelection | null = null;
  let renderer!: ReactTestRenderer;
  const renderDialog = () =>
    createElement(DispatchPresetDialog, {
      api,
      threadId: 'thread-main-1',
      agents,
      settings: currentSettings,
      onSettingsChange: (next) => { currentSettings = next; },
      initialObjective: 'Audit timeline rendering',
      onConfirm: (sel) => { submitted = sel; },
      onClose: () => undefined,
    });

  await act(async () => {
    renderer = create(renderDialog());
    await tick();
  });

  // Global default custom preset is ranked #1 (and selected by default), offline agent is excluded
  let options = renderer.root.findAllByProps({ 'data-testid': 'dispatch-preset-option' });
  assert.equal(options.length, 3);
  assert.equal(options[0]!.props['data-preset-id'], 'preset_custom_1');
  assert.equal(options[0]!.props['data-preset-selected'], 'true');
  assert.ok(options.every((opt) => opt.props['data-preset-id'] !== builtinPresetId('offline')));

  // Select builtin:agy and set scope to 'thread'
  const agyOptionBtn = options
    .find((opt) => opt.props['data-preset-id'] === builtinPresetId('agy'))!
    .findByProps({ role: 'radio' });
  await act(async () => {
    agyOptionBtn.props.onClick();
    renderer.root.findByProps({ 'data-testid': 'dispatch-preset-scope-thread' }).props.onClick();
    await tick();
  });

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'dispatch-preset-submit' }).props.onClick();
    await tick();
  });

  assert.ok(submitted);
  assert.equal((submitted as DispatchPresetSelection).agent, 'agy');
  assert.equal((submitted as DispatchPresetSelection).model, 'gemini-4-neon');
  assert.equal((submitted as DispatchPresetSelection).effort, 'high');
  assert.equal((submitted as DispatchPresetSelection).scope, 'thread');
  assert.equal(currentSettings.threadDefaults['thread-main-1'], builtinPresetId('agy'));
  assert.equal(currentSettings.builtinSnapshots?.[builtinPresetId('agy')]?.model, 'gemini-4-neon');

  // Re-opening dialog pins [本会话] (builtin:agy) 1st and [全局] (preset_custom_1) 2nd!
  await act(async () => {
    renderer.update(renderDialog());
    await tick();
  });
  options = renderer.root.findAllByProps({ 'data-testid': 'dispatch-preset-option' });
  assert.equal(options[0]!.props['data-preset-id'], builtinPresetId('agy'));
  assert.equal(options[1]!.props['data-preset-id'], 'preset_custom_1');
  renderer.unmount();
});
