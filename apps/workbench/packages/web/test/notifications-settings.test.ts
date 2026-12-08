import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, FeishuSettings, PushSettings, PushStatus } from '../src/api';
import { t } from '../src/i18n';
import {
  applyNotificationPreset,
  buildPushSettingsSavePayload,
  detectNotificationPreset,
  extractHeldPushSummary,
  isValidClockTime,
  normalizeQuietHours,
} from '../src/notifications-config';
import { resolveSettingsParentPath, resolveSettingsRoute } from '../src/settings-routes';
import { NotificationsSettings } from '../src/components/NotificationsSettings';
import { FeishuIntegrationsSettings } from '../src/components/FeishuIntegrationsSettings';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

test('resolveSettingsRoute maps all legacy notification and Feishu paths with 100% compatibility', () => {
  assert.deepEqual(resolveSettingsRoute('push'), {
    entryId: 'notifications',
    canonicalPath: 'notifications/push',
    focusSection: 'push',
    subview: null,
    isLegacyAlias: true,
  });
  assert.deepEqual(resolveSettingsRoute('loopx-notify'), {
    entryId: 'notifications',
    canonicalPath: 'notifications/goals',
    focusSection: 'goals',
    subview: null,
    isLegacyAlias: true,
  });
  assert.deepEqual(resolveSettingsRoute('loopx-lark-bridge'), {
    entryId: 'feishu-integrations',
    canonicalPath: 'feishu-integrations/bridge',
    focusSection: 'bridge',
    subview: null,
    isLegacyAlias: true,
  });
  assert.deepEqual(resolveSettingsRoute('feishu'), {
    entryId: 'feishu-integrations',
    canonicalPath: 'feishu-integrations/bot',
    focusSection: 'bot',
    subview: null,
    isLegacyAlias: true,
  });
  assert.deepEqual(resolveSettingsRoute('assistant/lark'), {
    entryId: 'feishu-integrations',
    canonicalPath: 'assistant/lark',
    focusSection: 'signals',
    subview: 'assistant-lark',
    isLegacyAlias: false,
  });
  assert.deepEqual(resolveSettingsRoute('notifications/steward'), {
    entryId: 'notifications',
    canonicalPath: 'notifications/steward',
    focusSection: 'steward',
    subview: null,
    isLegacyAlias: false,
  });

  // Back navigation: section anchors behave as root detail views; assistant/lark returns to feishu-integrations
  assert.equal(resolveSettingsParentPath('notifications/push'), null);
  assert.equal(resolveSettingsParentPath('feishu-integrations/bridge'), null);
  assert.equal(resolveSettingsParentPath('assistant/lark'), 'feishu-integrations');
  assert.equal(resolveSettingsParentPath('quota/claude'), 'quota');
});

test('notification presets, quiet hours normalization, and old-daemon payload compatibility', () => {
  const legacyBase: PushSettings = {
    enabled: false,
    recipient: 'ou_demo',
    baseUrl: 'https://demo.example',
    waiting: true,
    failure: true,
    notice: true,
    scheduled: false,
  };

  assert.equal(detectNotificationPreset(legacyBase), 'web_only');

  const quiet = applyNotificationPreset(legacyBase, 'quiet_steward', { timeZone: 'Asia/Shanghai' });
  assert.equal(quiet.enabled, true);
  assert.equal(quiet.waiting, true);
  assert.equal(quiet.failure, true);
  assert.equal(quiet.notice, false);
  assert.equal(quiet.scheduled, false);
  assert.equal(quiet.quietHours?.enabled, true);
  assert.equal(quiet.quietHours?.start, '23:00');
  assert.equal(quiet.quietHours?.end, '08:30');
  assert.equal(quiet.recipient, 'ou_demo');
  assert.equal(quiet.baseUrl, 'https://demo.example');
  assert.equal(detectNotificationPreset(quiet), 'quiet_steward');

  // Even when an older daemon strips quietHours, quiet_steward still detects cleanly
  const { quietHours: _stripped, ...legacyQuiet } = quiet;
  assert.equal(detectNotificationPreset(legacyQuiet), 'quiet_steward');

  const realtime = applyNotificationPreset(quiet, 'all_realtime', { timeZone: 'Asia/Shanghai' });
  assert.equal(realtime.enabled, true);
  assert.equal(realtime.notice, true);
  assert.equal(realtime.scheduled, true);
  assert.equal(realtime.quietHours?.enabled, false);
  assert.equal(detectNotificationPreset(realtime), 'all_realtime');

  const webOnly = applyNotificationPreset(realtime, 'web_only');
  assert.equal(webOnly.enabled, false);
  assert.equal(detectNotificationPreset(webOnly), 'web_only');

  // Validation & normalization
  assert.equal(isValidClockTime('23:00'), true);
  assert.equal(isValidClockTime('08:30'), true);
  assert.equal(isValidClockTime('24:00'), false);
  assert.equal(isValidClockTime('bad'), false);
  const normalized = normalizeQuietHours({ enabled: true, start: 'invalid', end: '07:15' }, 'UTC');
  assert.deepEqual(normalized, { enabled: true, start: '23:00', end: '07:15', timeZone: 'UTC' });

  // Untouched legacy settings omit quietHours in PUT payload
  const legacyPayload = buildPushSettingsSavePayload(legacyBase, false, false);
  assert.equal('quietHours' in legacyPayload, false);

  // Touched quietHours includes normalized quietHours in PUT payload
  const touchedPayload = buildPushSettingsSavePayload(quiet, false, true);
  assert.equal(touchedPayload.quietHours?.enabled, true);
});

test('extractHeldPushSummary hides held UI on legacy daemons and surfaces held alerts when supported', () => {
  const legacyStatus: PushStatus = {
    cli: true,
    botReady: true,
    recipient: 'ou_demo',
    reason: null,
    records: [],
    dropped: 0,
  };
  assert.deepEqual(extractHeldPushSummary(legacyStatus), { supported: false, count: 0, items: [] });

  const upgradedStatus: PushStatus = {
    ...legacyStatus,
    heldCount: 1,
    held: [
      {
        key: 'k-1',
        at: '2026-12-08T15:00:00Z',
        kind: 'notice',
        title: 'Nightly summary',
        reason: 'quiet_hours',
      },
    ],
  };
  const extracted = extractHeldPushSummary(upgradedStatus);
  assert.equal(extracted.supported, true);
  assert.equal(extracted.count, 1);
  assert.equal(extracted.items[0]?.title, 'Nightly summary');
});

test('NotificationsSettings renders 4 groups, Feishu dedup status, quietHours old-daemon fallback, and Held visibility', async () => {
  const savedFetch = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let navigatedTo = '';
  let savedPayloads: PushSettings[] = [];
  let daemonSupportsHeld = false;
  let daemonEchoesQuietHours = false;
  let feishuEnabled = true;

  let storedPush: PushSettings = {
    enabled: false,
    recipient: 'ou_demo',
    baseUrl: '',
    waiting: true,
    failure: true,
    notice: true,
    scheduled: false,
  };

  const fakeApi = {
    pushSettings: async () => ({ ...storedPush }),
    savePushSettings: async (next: PushSettings) => {
      savedPayloads.push(next);
      if (daemonEchoesQuietHours) {
        storedPush = { ...next };
      } else {
        const { quietHours: _ignored, ...rest } = next;
        storedPush = { ...rest };
      }
      return { ...storedPush };
    },
    pushStatus: async () => ({
      cli: true,
      botReady: true,
      recipient: 'ou_demo',
      reason: null,
      records: [],
      dropped: 0,
      ...(daemonSupportsHeld
        ? {
            heldCount: 1,
            held: [{ key: 'h1', at: '2026-12-08T16:00:00Z', kind: 'notice', title: 'Digest held', reason: 'quiet_hours' }],
          }
        : {}),
    }),
    testPush: async () => ({ key: 't1', at: '2026-12-08T16:00:00Z', kind: 'test', title: 'Test', result: 'queued' as const, reason: null }),
    feishuSettings: async (): Promise<FeishuSettings> => ({
      enabled: feishuEnabled,
      agent: 'pi',
      cwd: '/demo',
      owner: 'ou_owner',
      echoWeb: false,
    }),
  } as unknown as Api;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return Response.json({ ok: true, revision: 1, app_steward_binding_id: null, connections: [], stop_recoveries: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections')) {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/goal-channel/targets')) {
        return Response.json({ ok: true, targets: [] });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(
        React.createElement(NotificationsSettings, {
          api: fakeApi,
          token: 'tok',
          goals: [],
          notifications: [],
          failed: false,
          onChanged: () => {},
          focusSection: 'push',
          onNavigate: (p) => {
            navigatedTo = p;
          },
        }),
      );
      await tick();
      await tick();
    });

    const root = renderer!.root;
    // All 4 orthogonal groups exist
    for (const group of ['browser', 'steward', 'goals', 'push']) {
      assert.equal(root.findAll((n) => n.props['data-settings-group'] === group).length, 1, `group ${group}`);
    }
    // Steward not connected CTA routes to feishu-integrations/bridge
    const connectStewardBtn = root
      .findAllByType('button')
      .find((b) => textOf(b) === t('notifications.connectStewardBridge'));
    assert.ok(connectStewardBtn);
    connectStewardBtn.props.onClick();
    assert.equal(navigatedTo, 'feishu-integrations/bridge');

    // Feishu chat active 1-line status is shown
    assert.equal(root.findAll((n) => n.props['data-testid'] === 'push-feishu-dedup-note').length, 1);

    // Held section is silently hidden when backend omits held/heldCount
    assert.equal(root.findAll((n) => n.props['data-testid'] === 'push-held-section').length, 0);

    // Apply "Quiet Steward" preset and save against old daemon (does not crash; surfaces honest notice)
    const quietBtn = root.find((n) => n.props['data-push-preset'] === 'quiet_steward');
    await act(async () => {
      quietBtn.props.onClick();
      await tick();
    });
    const saveBtn = root.findAllByType('button').find((b) => textOf(b) === t('personal.save'));
    assert.ok(saveBtn);
    await act(async () => {
      saveBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(savedPayloads.length, 1);
    assert.equal(savedPayloads[0]?.enabled, true);
    assert.equal(savedPayloads[0]?.notice, false);
    assert.equal(savedPayloads[0]?.quietHours?.enabled, true);
    assert.ok(textOf(root).includes(t('push.quietHoursUnsupported')));
    renderer!.unmount();

    // Now test upgraded daemon with held alerts and feishu chat off
    daemonSupportsHeld = true;
    daemonEchoesQuietHours = true;
    feishuEnabled = false;
    await act(async () => {
      renderer = create(
        React.createElement(NotificationsSettings, {
          api: fakeApi,
          token: 'tok',
          goals: [],
          notifications: [],
          failed: false,
          onChanged: () => {},
          focusSection: null,
          onNavigate: () => {},
        }),
      );
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAll((n) => n.props['data-testid'] === 'push-feishu-dedup-note').length, 0);
    assert.equal(renderer!.root.findAll((n) => n.props['data-testid'] === 'push-held-section').length, 1);
    assert.ok(textOf(renderer!.root).includes(t('push.heldTitle', 1)));
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});

test('FeishuIntegrationsSettings renders 3 orthogonal groups and navigates to assistant/lark signal capture', async () => {
  const savedFetch = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let navigated = '';

  const fakeApi = {
    feishuSettings: async (): Promise<FeishuSettings> => ({
      enabled: false,
      agent: 'pi',
      cwd: '/demo',
      owner: '',
      echoWeb: false,
    }),
    feishuStatus: async () => ({
      cli: true,
      configured: false,
      botReady: false,
      realtime: 'off' as const,
      reason: 'bot_not_ready',
      pendingOwner: null,
      setup: { state: 'idle' as const, kind: null, url: null, reason: null },
      records: [],
      dropped: 0,
    }),
    workdirs: async () => ({ workdirs: ['/demo'] }),
  } as unknown as Api;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return Response.json({ ok: true, revision: 1, app_steward_binding_id: null, connections: [], stop_recoveries: [] });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections')) {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.includes('/api/chat/lark/apps')) return Response.json({ ok: true, apps: [] });
      if (url.endsWith('/api/loopx/api/chat/projects')) return Response.json({ ok: true, projects: [] });
      if (url.endsWith('/api/loopx/api/chat/capabilities')) return Response.json({ ok: true, adapters: [], lark_cli: { available: true } });
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(
        React.createElement(FeishuIntegrationsSettings, {
          api: fakeApi,
          agents: [],
          token: 'tok',
          failed: false,
          focusSection: 'bridge',
          subview: null,
          onNavigate: (p) => {
            navigated = p;
          },
          onClose: () => {},
        }),
      );
      await tick();
      await tick();
    });

    const root = renderer!.root;
    for (const group of ['bridge', 'bot', 'signals']) {
      assert.equal(root.findAll((n) => n.props['data-settings-group'] === group).length, 1, `group ${group}`);
    }
    assert.ok(textOf(root).includes(t('feishuIntegrations.signals.note')));
    const openSignalsBtn = root.findAllByType('button').find((b) => textOf(b) === t('feishuIntegrations.signals.open'));
    assert.ok(openSignalsBtn);
    openSignalsBtn.props.onClick();
    assert.equal(navigated, 'assistant/lark');
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});
