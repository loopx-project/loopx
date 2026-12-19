import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ApiError, type Api, type FeishuSettings, type PushHeld, type PushHeldList, type PushRecord, type PushSettings } from '../src/api';
import { t } from '../src/i18n';
import {
  applyNotificationPreset,
  buildPushSettingsSavePayload,
  detectNotificationPreset,
  isValidClockTime,
  isValidLarkProfileDraft,
  normalizeQuietHours,
  quietHoursIsValid,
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

const byTestId = (root: ReactTestRenderer['root'], id: string) => root.findAll((n) => n.props['data-testid'] === id);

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

test('presets apply cleanly, and a save sends quiet hours only when they were edited, without inventing a time zone', () => {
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

  const quiet = applyNotificationPreset(legacyBase, 'quiet_steward');
  assert.equal(quiet.enabled, true);
  assert.equal(quiet.waiting, true);
  assert.equal(quiet.failure, true);
  assert.equal(quiet.notice, false);
  assert.equal(quiet.scheduled, false);
  assert.equal(quiet.quietHours?.enabled, true);
  assert.equal(quiet.quietHours?.start, '23:00');
  assert.equal(quiet.quietHours?.end, '08:30');
  // The daemon reads the hours in its own time zone until someone chooses one; the page never picks the browser's.
  assert.equal('timeZone' in quiet.quietHours!, false);
  assert.equal(quiet.recipient, 'ou_demo');
  assert.equal(quiet.baseUrl, 'https://demo.example');
  assert.equal(detectNotificationPreset(quiet), 'quiet_steward');

  // Even when an older daemon strips quietHours, quiet_steward still detects cleanly
  const { quietHours: _stripped, ...legacyQuiet } = quiet;
  assert.equal(detectNotificationPreset(legacyQuiet), 'quiet_steward');

  const realtime = applyNotificationPreset(quiet, 'all_realtime');
  assert.equal(realtime.enabled, true);
  assert.equal(realtime.notice, true);
  assert.equal(realtime.scheduled, true);
  assert.equal(realtime.quietHours?.enabled, false);
  assert.equal(detectNotificationPreset(realtime), 'all_realtime');

  const webOnly = applyNotificationPreset(realtime, 'web_only');
  assert.equal(webOnly.enabled, false);
  assert.equal(webOnly.quietHours?.enabled, false);
  assert.equal(detectNotificationPreset(webOnly), 'web_only');

  // Validation & normalization
  assert.equal(isValidClockTime('23:00'), true);
  assert.equal(isValidClockTime('08:30'), true);
  assert.equal(isValidClockTime('24:00'), false);
  assert.equal(isValidClockTime('bad'), false);
  assert.deepEqual(normalizeQuietHours({ enabled: true, start: 'invalid', end: '07:15' }), { enabled: true, start: '23:00', end: '07:15' });
  // What the daemon sent comes back as it was: its time zone and its urgent-push rule.
  assert.deepEqual(normalizeQuietHours({ enabled: true, start: '22:00', end: '07:00', timeZone: 'Europe/Berlin', allowP0: false }), {
    enabled: true,
    start: '22:00',
    end: '07:00',
    timeZone: 'Europe/Berlin',
    allowP0: false,
  });
  assert.equal(quietHoursIsValid({ enabled: false, start: '23:00', end: '23:00' }), true);
  assert.equal(quietHoursIsValid({ enabled: true, start: '23:00', end: '23:00' }), false);
  assert.equal(quietHoursIsValid({ enabled: true, start: '23:00', end: '08:30' }), true);

  // An edit that did not touch quiet hours leaves the stored schedule alone, time zone included.
  const savedByDaemon: PushSettings = {
    ...realtime,
    quietHours: { enabled: true, start: '22:00', end: '07:00', timeZone: 'Europe/Berlin' },
  };
  const untouched = buildPushSettingsSavePayload({ ...savedByDaemon, scheduled: false }, false);
  assert.equal('quietHours' in untouched, false);
  assert.equal(untouched.scheduled, false);

  // An edited schedule is sent whole, as the daemon sent it.
  const edited = buildPushSettingsSavePayload(savedByDaemon, true);
  assert.deepEqual(edited.quietHours, { enabled: true, start: '22:00', end: '07:00', timeZone: 'Europe/Berlin' });

  // Untouched legacy settings omit quietHours in the PUT payload; a daemon without them ignores the field.
  assert.equal('quietHours' in buildPushSettingsSavePayload(legacyBase, false), false);
  assert.equal('profile' in buildPushSettingsSavePayload(legacyBase, false), false);
  assert.equal(isValidLarkProfileDraft(undefined), true);
  assert.equal(isValidLarkProfileDraft('  '), true);
  assert.equal(isValidLarkProfileDraft('loopx-ops.bot_1'), true);
  assert.equal(isValidLarkProfileDraft('--bad-flag'), false);
  assert.equal(buildPushSettingsSavePayload({ ...legacyBase, profile: '  ops-push  ' }, false).profile, 'ops-push');
  const firstQuiet = buildPushSettingsSavePayload(quiet, true);
  assert.equal(firstQuiet.quietHours?.enabled, true);
  assert.equal('timeZone' in firstQuiet.quietHours!, false);
});

/** The shape `GET /api/push/held` returns from the daemon that stores quiet hours: newest first, `count` included released ones. */
const HELD: PushHeldList = {
  count: 2,
  held: [
    { key: 'h-2', at: '2026-12-08T16:00:00Z', kind: 'notice', threadId: 'th-1', title: 'Nightly digest held', summary: '16:00 通知你 · Nightly digest held', released: false },
    { key: 'h-1', at: '2026-12-08T01:30:00Z', kind: 'question', threadId: 'th-2', title: 'Release checklist', summary: '01:30 等你回答 · Release checklist', released: true },
  ],
};

/** Records as the daemon writes them: a held push is `queued` with a `held_*` reason, never a `held` result. */
const RECORDS: PushRecord[] = [
  { key: 'r-3', at: '2026-12-08T16:00:00Z', kind: 'notice', title: 'Nightly digest held', result: 'queued', reason: 'held_quiet_hours' },
  { key: 'r-2', at: '2026-12-08T15:00:00Z', kind: 'notice', title: 'Cleared one', result: 'dropped', reason: 'held_cleared' },
  { key: 'r-1', at: '2026-12-08T14:00:00Z', kind: 'scheduled', title: 'Merged one', result: 'queued', reason: 'coalesced' },
];

test('NotificationsSettings: honest empty state, quiet hours on an old daemon, and the held list read from its own endpoint', async () => {
  const savedFetch = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let navigatedTo = '';
  const savedPayloads: PushSettings[] = [];
  let storedPush: PushSettings = {
    enabled: false,
    recipient: 'ou_demo',
    baseUrl: '',
    waiting: true,
    failure: true,
    notice: true,
    scheduled: false,
  };
  /** `false` is a daemon without quiet hours: it drops the field on save and has no held list. */
  let daemonStoresQuietHours = false;
  let held: PushHeldList | 'missing' = 'missing';
  const heldCalls: string[] = [];

  const fakeApi = {
    pushSettings: async () => ({ ...storedPush }),
    savePushSettings: async (next: PushSettings) => {
      savedPayloads.push(next);
      const { quietHours, ...rest } = next;
      // Like the daemon: a save that sends quietHours replaces that part, one that omits it keeps what was stored.
      const kept = storedPush.quietHours;
      storedPush = daemonStoresQuietHours
        ? { ...rest, ...(quietHours ? { quietHours } : kept ? { quietHours: kept } : {}) }
        : { ...rest };
      return { ...storedPush };
    },
    pushStatus: async () => ({
      cli: true,
      botReady: true,
      recipient: 'ou_demo',
      reason: null,
      records: RECORDS,
      dropped: 1,
    }),
    testPush: async () => ({ key: 't1', at: '2026-12-08T16:00:00Z', kind: 'test', title: 'Test', result: 'queued' as const, reason: null }),
    pushHeld: async (): Promise<PushHeldList> => {
      heldCalls.push('GET');
      // `Api` turns the daemon's plain 404 into this: the message is the upgrade hint, the status is what tells the two apart.
      if (held === 'missing') throw new ApiError('not found', {}, 404);
      return held;
    },
    clearPushHeld: async (): Promise<PushHeldList> => {
      heldCalls.push('DELETE');
      held = { held: [], count: 0 };
      return held;
    },
    feishuSettings: async (): Promise<FeishuSettings> => ({ enabled: false, agent: 'pi', cwd: '/demo', owner: 'ou_owner', echoWeb: false }),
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

    const mount = async () => {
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
      return renderer!.root;
    };

    let root = await mount();

    // All 4 orthogonal groups exist
    for (const group of ['browser', 'steward', 'goals', 'push']) {
      assert.equal(root.findAll((n) => n.props['data-settings-group'] === group).length, 1, `group ${group}`);
    }

    // No steward binding: the page says what it needs and that it cannot create it, and offers no way to a form that cannot either.
    const stewardGroup = root.find((n) => n.props['data-settings-group'] === 'steward');
    assert.ok(textOf(stewardGroup).includes(t('notifications.stewardNotConnected')));
    assert.equal(byTestId(root, 'notifications-steward-empty').length, 1);
    const stewardButtons = stewardGroup.findAllByType('button').map(textOf);
    assert.equal(stewardButtons.includes(t('notifications.manageStewardBridge')), false);
    assert.equal(
      stewardButtons.some((label) => label.includes('飞书集成')),
      false,
      `no path to the workspace connect form from the empty state: ${JSON.stringify(stewardButtons)}`,
    );

    // A daemon without quiet hours answers 404 for the held list: the section stays away and nothing is reported as an error.
    assert.equal(byTestId(root, 'push-held-section').length, 0);
    assert.equal(root.findAll((n) => n.props.role === 'alert').length, 0);
    assert.deepEqual(heldCalls, ['GET']);
    // Its records still read correctly: a held push is waiting, not failed.
    await act(async () => {
      root.findAllByType('button').find((b) => textOf(b).startsWith(t('push.recent')))!.props.onClick();
      await tick();
    });
    const recent = textOf(root.findAll((n) => n.type === 'div' && n.props.className === 'push-records')[0]!);
    assert.ok(recent.includes(`待发送 · ${t('push.reason.quietHours')}`), recent);
    assert.ok(recent.includes(t('push.reason.heldCleared')), recent);
    assert.ok(recent.includes(`待发送 · ${t('push.reason.coalesced')}`), recent);
    assert.equal(recent.includes('发送失败'), false, recent);

    // Apply "Quiet Steward" and save against the old daemon: the rest is saved, and the page says quiet hours were not.
    await act(async () => {
      root.find((n) => n.props['data-push-preset'] === 'quiet_steward').props.onClick();
      await tick();
    });
    assert.equal(root.find((n) => n.props['data-push-preset'] === 'quiet_steward').props['aria-pressed'], true);
    await act(async () => {
      root.findAllByType('button').find((b) => textOf(b) === t('personal.save'))!.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(savedPayloads.length, 1);
    assert.equal(savedPayloads[0]?.enabled, true);
    assert.equal(savedPayloads[0]?.notice, false);
    assert.equal(savedPayloads[0]?.quietHours?.enabled, true);
    assert.equal('timeZone' in savedPayloads[0]!.quietHours!, false);
    assert.ok(textOf(root).includes(t('push.quietHoursUnsupported')));
    renderer!.unmount();

    // The daemon that stores quiet hours: the preset is highlighted with every switch and quiet hours itself on.
    daemonStoresQuietHours = true;
    storedPush = { ...storedPush, quietHours: { enabled: true, start: '23:00', end: '08:30' } };
    held = HELD;
    root = await mount();
    assert.equal(root.find((n) => n.props['data-push-preset'] === 'quiet_steward').props['aria-pressed'], true);
    assert.equal(root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.quietHours.title')).props['aria-checked'], true);
    assert.equal(root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.notice')).props['aria-checked'], false);
    assert.equal(root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.scheduled')).props['aria-checked'], false);

    // Moving one unrelated switch does not write the schedule back.
    await act(async () => {
      root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.failure')).props.onClick();
      await tick();
      root.findAllByType('button').find((b) => textOf(b) === t('personal.save'))!.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(savedPayloads.length, 2);
    assert.equal('quietHours' in savedPayloads[1]!, false);

    // The held list comes from `GET /api/push/held`, with the daemon's own fields.
    const heldSection = byTestId(root, 'push-held-section')[0]!;
    assert.ok(textOf(heldSection).includes(t('push.heldTitle', 2)));
    await act(async () => {
      heldSection.findAllByType('button').find((b) => textOf(b).includes(t('push.heldTitle', 2)))!.props.onClick();
      await tick();
    });
    const heldText = textOf(byTestId(root, 'push-held-section')[0]!);
    assert.ok(heldText.includes('Nightly digest held'));
    assert.ok(heldText.includes('16:00 通知你 · Nightly digest held'));
    assert.ok(heldText.includes('Release checklist'));
    assert.equal(heldText.split(t('push.reason.quietHours')).length - 1, 1, 'one push still waits for quiet hours to end');
    assert.equal(heldText.split(t('push.heldReleased')).length - 1, 1, 'one was already carried by the digest');

    // Clearing forgets the list; what waited there is not sent after all.
    await act(async () => {
      byTestId(root, 'push-held-clear')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(heldCalls, ['GET', 'GET', 'GET', 'DELETE']);
    const cleared = byTestId(root, 'push-held-section')[0]!;
    assert.ok(textOf(cleared).includes(t('push.heldLabel')));
    assert.ok(textOf(cleared).includes(t('push.heldEmpty')));
    assert.equal(byTestId(root, 'push-held-clear').length, 0);
    assert.equal(root.findAll((n) => n.props.role === 'alert').length, 0);

    // Start and end at the same minute is refused before anything is sent.
    const quietHoursSwitch = root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.quietHours.title'));
    assert.equal(quietHoursSwitch.props['aria-checked'], true);
    const startInput = root.find((n) => n.type === 'input' && n.props.id?.endsWith('-qh-start'));
    assert.equal(startInput.props.value, '23:00');
    await act(async () => {
      startInput.props.onChange({ target: { value: '08:30' } });
      await tick();
    });
    assert.equal(byTestId(root, 'push-quiet-hours-invalid').length, 1);
    assert.equal(
      root.findAllByType('button').find((b) => textOf(b) === t('personal.save'))!.props.disabled,
      true,
    );
    assert.equal(savedPayloads.length, 2);
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});

test('Send a test and Save explain one Daemon the same way: quiet hours it did not keep are said, and the test is still queued', async () => {
  const savedFetch = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let storedPush: PushSettings = {
    enabled: false,
    recipient: 'ou_demo',
    baseUrl: '',
    waiting: true,
    failure: true,
    notice: true,
    scheduled: false,
  };
  /** `true` is a daemon that stores quiet hours. */
  let daemonStoresQuietHours = false;
  const savedPayloads: PushSettings[] = [];
  /** How many saves had been answered each time a test push was asked for. */
  const testsAfterSaves: number[] = [];

  const fakeApi = {
    pushSettings: async () => ({ ...storedPush }),
    savePushSettings: async (next: PushSettings) => {
      savedPayloads.push(next);
      const { quietHours, ...rest } = next;
      storedPush = daemonStoresQuietHours ? { ...rest, quietHours } : rest;
      return { ...storedPush };
    },
    pushStatus: async () => ({ cli: true, botReady: true, recipient: 'ou_demo', reason: null, records: [], dropped: 0 }),
    testPush: async () => {
      testsAfterSaves.push(savedPayloads.length);
      return { key: 't1', at: '2026-12-08T16:00:00Z', kind: 'test', title: 'Test', result: 'queued' as const, reason: null };
    },
    pushHeld: async (): Promise<PushHeldList> => {
      // Only a daemon without quiet hours answers 404 for the held list.
      if (!daemonStoresQuietHours) throw new ApiError('not found', {}, 404);
      return { held: [], count: 0 };
    },
    feishuSettings: async (): Promise<FeishuSettings> => ({ enabled: false, agent: 'pi', cwd: '/demo', owner: 'ou_owner', echoWeb: false }),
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

    const mount = async () => {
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
            onNavigate: () => {},
          }),
        );
        await tick();
        await tick();
      });
      return renderer!.root;
    };
    const press = async (control: ReactTestInstance) => {
      await act(async () => {
        control.props.onClick();
        await tick();
        await tick();
      });
    };
    type Root = ReactTestRenderer['root'];
    const preset = (root: Root, id: string) => root.find((n) => n.props['data-push-preset'] === id);
    const button = (root: Root, label: string) => root.findAllByType('button').find((b) => textOf(b) === label)!;
    const quietHoursNotes = (root: Root) => byTestId(root, 'push-quiet-hours-notice').map(textOf);
    const queuedResults = (root: Root) => root.findAll((n) => n.props.className === 'push-test-result').map(textOf);
    const quietHoursSwitch = (root: Root) =>
      root.find((n) => n.props.role === 'switch' && n.props['aria-label'] === t('push.quietHours.title'));

    let root = await mount();

    // Quiet Steward asked for quiet hours. Send a test saved that draft first, and the daemon
    // answered without them: said here as Save says it, and the test is still queued.
    await press(preset(root, 'quiet_steward'));
    await press(button(root, t('push.test')));
    assert.deepEqual(testsAfterSaves, [1], 'one test, asked for once the draft was saved');
    assert.deepEqual(savedPayloads[0]?.quietHours, { enabled: true, start: '23:00', end: '08:30' });
    assert.deepEqual(quietHoursNotes(root), [t('push.quietHoursUnsupported')]);
    assert.deepEqual(queuedResults(root), [t('push.testQueued')]);
    assert.equal(quietHoursSwitch(root).props['aria-checked'], false);
    assert.equal(preset(root, 'quiet_steward').props['aria-pressed'], true);
    assert.equal(root.findAll((n) => n.props.role === 'alert').length, 0);

    // Save on the same daemon: the same note. The queued result stays.
    await press(preset(root, 'quiet_steward'));
    await press(button(root, t('personal.save')));
    assert.equal(savedPayloads[1]?.quietHours?.enabled, true);
    assert.deepEqual(quietHoursNotes(root), [t('push.quietHoursUnsupported')]);
    assert.deepEqual(queuedResults(root), [t('push.testQueued')]);

    // A draft that asks for no quiet hours has nothing to explain.
    await press(preset(root, 'all_realtime'));
    await press(button(root, t('push.test')));
    assert.equal('quietHours' in savedPayloads[2]!, false);
    assert.deepEqual(quietHoursNotes(root), []);
    assert.deepEqual(queuedResults(root), [t('push.testQueued')]);

    // The daemon that stores quiet hours keeps them, and nothing is said against it.
    renderer!.unmount();
    daemonStoresQuietHours = true;
    root = await mount();
    await press(preset(root, 'quiet_steward'));
    await press(button(root, t('push.test')));
    assert.equal(savedPayloads[3]?.quietHours?.enabled, true);
    assert.deepEqual(quietHoursNotes(root), []);
    assert.deepEqual(queuedResults(root), [t('push.testQueued')]);
    assert.equal(quietHoursSwitch(root).props['aria-checked'], true);
    assert.equal(root.findAll((n) => n.props.role === 'alert').length, 0);
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});

test('FeishuIntegrationsSettings renders 3 orthogonal groups: bridge status without write controls, and the signal capture entry', async () => {
  const savedFetch = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const navigated: string[] = [];

  const fakeApi = {
    feishuSettings: async (): Promise<FeishuSettings> => ({ enabled: false, agent: 'pi', cwd: '/demo', owner: '', echoWeb: false }),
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
        return Response.json({
          ok: true,
          revision: 1,
          app_steward_binding_id: 'bind-steward',
          connections: [{
            binding_id: 'bind-steward',
            app_ref: 'demo-steward-bot',
            context_kind: 'steward',
            project_ref: 'proj-demo',
            project_title: 'Demo Workspace',
            context_available: true,
            executor_endpoint_id: 'codex',
            grant: 'portfolio_read',
            audience: 'owner',
            group_count: 0,
            goal_count: 1,
            listener_status: 'listening',
            pending_count: 0,
            recovery_count: 0,
            owner_attention: {
              available: true,
              enabled: false,
              revision: 1,
              last_checked_at: 1765180000,
              error_code: null,
              pending_count: 0,
              unconfirmed_count: 0,
              failed_count: 0,
            },
            managed_steward: {
              available: true,
              prepared: true,
              scheduling_enabled: false,
              execution_available: true,
              goal_active: true,
              goal_id: 'steward-demo',
              agent_id: 'steward',
              monitor: {
                todo_id: 'todo_mon_1',
                status: 'paused',
                cadence_minutes: 60,
                next_due_at: '2026-12-09T02:00:00Z',
                last_checked_at: '2026-12-08T08:00:00Z',
              },
              report: {
                available: true,
                configured: true,
                enabled: true,
                schedule: {
                  schema_version: 'periodic_report_schedule_v0',
                  schedule_id: 'steward-report',
                  timezone: 'Asia/Shanghai',
                  rrule: 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0',
                },
                next_due_at: '2026-12-14T01:00:00Z',
                delivery_status: 'delivered',
              },
            },
          }],
          stop_recoveries: [],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections')) {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.includes('/api/chat/lark/apps')) return Response.json({ ok: true, apps: [] });
      if (url.endsWith('/api/loopx/api/chat/projects')) return Response.json({ ok: true, projects: [] });
      if (url.endsWith('/api/loopx/api/chat/capabilities')) {
        return Response.json({ ok: true, adapters: [], lark_cli: { available: true } });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(
        React.createElement(FeishuIntegrationsSettings, {
          hostId: null,
          api: fakeApi,
          agents: [],
          token: 'tok',
          failed: false,
          focusSection: 'bridge',
          subview: null,
          onNavigate: (p) => {
            navigated.push(p);
          },
        }),
      );
      await tick();
      await tick();
    });

    const root = renderer!.root;
    for (const group of ['bridge', 'bot', 'signals']) {
      assert.equal(root.findAll((n) => n.props['data-settings-group'] === group).length, 1, `group ${group}`);
    }
    assert.equal(textOf(byTestId(root, 'feishu-group-badge-bridge')[0]!), t('feishuIntegrations.badge.bridge'));
    assert.equal(textOf(byTestId(root, 'feishu-group-badge-bot')[0]!), t('feishuIntegrations.badge.bot'));
    assert.equal(textOf(byTestId(root, 'feishu-group-badge-signals')[0]!), t('feishuIntegrations.badge.signals'));

    // The bridge page states how notifications stand. The controls that change them are on the Notifications page.
    const bridge = root.find((n) => n.props['data-settings-group'] === 'bridge');
    const summary = textOf(byTestId(bridge, 'steward-notify-summary-bind-steward')[0]!);
    assert.ok(summary.includes(t('loopx.bridge.stripOwnerNotifyOff')), summary);
    assert.ok(summary.includes(t('loopx.bridge.stewardMonitorPaused')), summary);
    // A weekly schedule reads as a weekday, not as its rule code.
    assert.ok(summary.includes(`${t('loopx.bridge.reportControl.label')} · ${t('loopx.bridge.reportControl.day.MO')} 09:00 (Asia/Shanghai)`), summary);
    assert.equal(summary.includes('MO 09:00'), false, summary);
    // A paused monitor keeps its old due time in Core; the page does not call it the next wakeup.
    assert.equal(summary.includes(t('loopx.bridge.nextWakeup', 'x').slice(0, 4)), false, summary);
    assert.equal(bridge.findAll((n) => n.props.role === 'switch').length, 0);
    assert.equal(bridge.findAll((n) => String(n.props['data-testid'] ?? '').startsWith('steward-monitor-controls-')).length, 0);
    assert.equal(bridge.findAll((n) => String(n.props['data-testid'] ?? '').startsWith('steward-report-controls-')).length, 0);
    assert.equal(bridge.findAllByType('input').filter((n) => n.props.type === 'number').length, 0);
    byTestId(bridge, 'steward-manage-notify-bind-steward')[0]!.props.onClick();
    assert.deepEqual(navigated, ['notifications/steward']);

    const openSignalsBtn = root.findAllByType('button').find((b) => textOf(b) === t('feishuIntegrations.signals.open'));
    assert.ok(openSignalsBtn);
    openSignalsBtn.props.onClick();
    assert.equal(navigated[1], 'assistant/lark');
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});
