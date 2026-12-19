import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { FeishuSettings, FeishuStatus, LarkChannelSettings, LarkChannelStatus, PushSettings } from '../src/api.js';
import type { LarkBridgeConnection, LarkBridgeSnapshot, LarkListenerStatus } from '../src/loopx/lark-bridge.js';
import {
  addQuickTriggerPhrase,
  addTopicChat,
  canonicalLarkSurface,
  DEFAULT_QUICK_TRIGGER_PHRASES,
  deriveUnifiedLarkStatus,
  detectLarkEventBusConflicts,
  detectUnpinnedLarkProfiles,
  isValidLarkProfile,
  isUnpinnedLarkProfile,
  isValidTopicChatId,
  normalizeQuickTriggers,
  quickTriggerPhraseIssue,
  removeQuickTriggerPhrase,
  topicChatIssue,
  withQuickTriggersEnabled,
} from '../src/feishu-unified.js';

const feishuSettings = (patch: Partial<FeishuSettings> = {}): FeishuSettings => ({
  enabled: false, agent: 'pi', cwd: '/demo', owner: 'ou_demo', echoWeb: false, ...patch,
});
const feishuStatus = (patch: Partial<FeishuStatus> = {}): FeishuStatus => ({
  cli: true, configured: true, botReady: true, realtime: 'live', reason: null, pendingOwner: null,
  setup: { state: 'idle', kind: null, url: null, reason: null }, records: [], dropped: 0, ...patch,
});
const larkSettings = (patch: Partial<LarkChannelSettings> = {}): LarkChannelSettings => ({
  enabled: true, people: [], chats: [], intervalMin: 30, ...patch,
});
const larkStatus = (patch: Partial<LarkChannelStatus> = {}): LarkChannelStatus => ({
  cli: true, loggedIn: true, lastRunAt: null, nextRunAt: null, lastError: null, lastSignals: 0, ...patch,
});
const pushSettings = (patch: Partial<PushSettings> = {}): PushSettings => ({
  enabled: true, recipient: 'ou_demo', baseUrl: '', waiting: true, failure: true, notice: false, scheduled: false, ...patch,
});

function bridge(appRef: string, listenerStatus: LarkListenerStatus = 'listening'): LarkBridgeSnapshot {
  return {
    revision: 1,
    appStewardBindingId: null,
    connections: [{ bindingId: `bind-${appRef}`, appRef, listenerStatus } as unknown as LarkBridgeConnection],
    stopRecoveries: [],
    goalConnections: [],
    goalConnectionsError: null,
  };
}

test('no evidence means no warning strip, while the three roles remain available', () => {
  const status = deriveUnifiedLarkStatus();
  assert.deepEqual(status.findings, []);
  assert.equal(status.showHealthStrip, false);
  assert.equal(status.busyElsewhere, false);
  assert.deepEqual(status.roles.map(role => role.id), ['bridge', 'bot', 'signals']);
  assert.equal(status.summary.bridge.active, false);
  assert.equal(status.summary.bot.quickTriggerCount, 0);
  assert.equal(status.summary.signals.topicChatCount, 0);
});

test('two active bot surfaces sharing an appId are one deterministic same-app finding', () => {
  const diagnostics = {
    surfaces: [
      { surface: 'workbench-feishu', appId: 'cli_shared', identityMode: 'bot', leaseState: 'live' },
      { surface: 'core-bridge', appId: 'cli_shared', identityMode: 'bot', leaseState: 'live' },
    ],
  };
  const status = deriveUnifiedLarkStatus({ diagnostics });
  assert.equal(status.showHealthStrip, true);
  assert.equal(status.conflicts.length, 1);
  assert.equal(status.conflicts[0]?.code, 'same-app-conflict');
  assert.equal(status.conflicts[0]?.matchedBy, 'appId');
  assert.deepEqual(status.conflicts[0]?.surfaces, ['bridge', 'bot']);
  assert.equal(status.conflicts[0]?.appId, 'cli_shared');

  const reversed = deriveUnifiedLarkStatus({
    diagnostics: { surfaces: [...diagnostics.surfaces].reverse() },
  });
  assert.deepEqual(reversed.findings, status.findings, 'input order does not change the reading');
});

test('a shared profile detects Core appRef against Workbench FeishuChat even without appIds', () => {
  const status = deriveUnifiedLarkStatus({
    bridge: bridge('shared-profile'),
    feishuSettings: feishuSettings({ enabled: true, profile: 'shared-profile' }),
    feishuStatus: feishuStatus({ realtime: 'connecting' }),
  });
  const conflict = status.findings.find(finding => finding.code === 'same-app-conflict');
  assert.ok(conflict);
  assert.equal(conflict.matchedBy, 'profile');
  assert.deepEqual(conflict.surfaces, ['bridge', 'bot']);
});

test('profiles omitted by diagnostics stay unknown and never count as a shared identity', () => {
  const status = deriveUnifiedLarkStatus({
    diagnostics: {
      surfaces: [
        { owner: 'consumer-a', identity: 'bot', active: true },
        { owner: 'consumer-b', identity: 'bot', active: true },
      ],
    },
  });
  assert.deepEqual(status.findings, []);
});

test("'default', 'DEFAULT' and '' all describe the same inherited CLI profile", () => {
  assert.equal(isUnpinnedLarkProfile('default'), true);
  assert.equal(isUnpinnedLarkProfile(' DeFaUlT '), true);
  assert.equal(isUnpinnedLarkProfile('managed-bot'), false);

  const fromDiagnostics = deriveUnifiedLarkStatus({
    diagnostics: {
      surfaces: [
        { surface: 'core-bridge', profile: 'DEFAULT', identity: 'bot', leaseState: 'live' },
        { surface: 'workbench-lark-events', profile: '', identity: 'bot', leaseState: 'live', eventKeys: ['im.message.receive_v1'] },
      ],
    },
  });
  assert.equal(fromDiagnostics.conflicts.length, 1);
  assert.equal(fromDiagnostics.conflicts[0]?.matchedBy, 'profile');
  assert.equal(fromDiagnostics.conflicts[0]?.profile, 'DEFAULT', 'display text is preserved');

  const fromSettings = deriveUnifiedLarkStatus({
    bridge: bridge('default'),
    larkSettings: larkSettings({ profile: '', events: ['im.message.receive_v1'] }),
    larkStatus: larkStatus({ realtime: 'live' }),
  });
  assert.equal(fromSettings.conflicts.length, 1, "Core appRef 'default' matches Lark settings ''");
});

test('explicit conflicts retain their profile and appId for the health strip', () => {
  const fromConflictList = deriveUnifiedLarkStatus({
    diagnostics: {
      conflicts: [{
        owner: 'core-lark-bridge', conflictWith: 'workbench-feishu-chat',
        profile: 'core-default', appId: 'cli_explicit', identity: 'bot',
      }],
    },
  });
  assert.equal(fromConflictList.conflicts[0]?.profile, 'core-default');
  assert.equal(fromConflictList.conflicts[0]?.appId, 'cli_explicit');

  const fromLease = deriveUnifiedLarkStatus({
    diagnostics: {
      leases: [{
        owner: 'workbench-lark-events', conflictWith: 'core-lark-bridge',
        profile: 'default', appId: 'cli_lease', identity: 'bot', eventKeys: ['im.message.receive_v1'],
      }],
    },
  });
  assert.equal(fromLease.conflicts[0]?.profile, 'default');
  assert.equal(fromLease.conflicts[0]?.appId, 'cli_lease');
});

test('diagnostics.profiles supplies effective profiles without warning for disabled surfaces', () => {
  const named = deriveUnifiedLarkStatus({
    pushSettings: pushSettings({ profile: '' }),
    larkSettings: larkSettings({ profile: '' }),
    diagnostics: {
      profiles: [
        { owner: 'workbench-push', profile: 'managed-push' },
        { owner: 'workbench-lark-events', profile: 'managed-signals' },
      ],
    },
  });
  assert.deepEqual(named.warnings, [], 'an environment/effective profile is not treated as inherited');

  const defaults = deriveUnifiedLarkStatus({
    pushSettings: pushSettings(),
    larkSettings: larkSettings(),
    diagnostics: {
      profiles: [
        { owner: 'workbench-push', profile: 'DEFAULT' },
        { owner: 'workbench-lark-events', profile: 'default' },
      ],
    },
  });
  assert.deepEqual(defaults.warnings.map(finding => finding.surfaces[0]).sort(), ['push', 'signals']);

  const disabledUnknown = deriveUnifiedLarkStatus({
    diagnostics: { profiles: [{ owner: 'workbench-push', profile: 'default' }] },
  });
  assert.deepEqual(disabledUnknown.warnings, [], 'profiles alone does not prove Push is enabled');
  const enabledByDiagnostics = deriveUnifiedLarkStatus({
    diagnostics: { profiles: [{ owner: 'workbench-push', profile: 'default', enabled: true }] },
  });
  assert.equal(enabledByDiagnostics.warnings.length, 1);
});

test('LarkEvents joins the bus comparison only when enabled and subscribed to im.message.receive_v1', () => {
  const withoutIm = deriveUnifiedLarkStatus({
    bridge: bridge('signal-profile'),
    larkSettings: larkSettings({ profile: 'signal-profile', events: ['vc.note.generated_v1'] }),
  });
  assert.equal(withoutIm.findings.some(f => f.code === 'same-app-conflict'), false);

  const withIm = deriveUnifiedLarkStatus({
    bridge: bridge('signal-profile'),
    larkSettings: larkSettings({ profile: 'signal-profile', events: ['im.message.receive_v1'] }),
    larkStatus: larkStatus({ realtime: 'live' }),
  });
  assert.equal(withIm.findings.length, 1);
  assert.deepEqual(withIm.findings[0]?.surfaces, ['bridge', 'signals']);

  const disabled = deriveUnifiedLarkStatus({
    bridge: bridge('signal-profile'),
    larkSettings: larkSettings({ enabled: false, profile: 'signal-profile', events: ['im.message.receive_v1'] }),
  });
  assert.equal(disabled.findings.some(f => f.code === 'same-app-conflict'), false);
});

test('busy-elsewhere from either bot channel or diagnostics keeps the strip visible', () => {
  const feishuBusy = deriveUnifiedLarkStatus({
    feishuSettings: feishuSettings({ enabled: true }),
    feishuStatus: feishuStatus({ realtime: 'busy-elsewhere' }),
  });
  assert.equal(feishuBusy.busyElsewhere, true);
  assert.equal(feishuBusy.findings[0]?.code, 'busy-elsewhere');
  assert.deepEqual(feishuBusy.findings[0]?.surfaces, ['bot']);

  const larkBusy = deriveUnifiedLarkStatus({
    larkSettings: larkSettings({ enabled: false }),
    larkStatus: larkStatus({ realtime: 'busy-elsewhere' }),
  });
  assert.equal(larkBusy.busyElsewhere, true);
  assert.deepEqual(larkBusy.findings[0]?.surfaces, ['signals']);

  const diagnosticBusy = deriveUnifiedLarkStatus({
    diagnostics: { surfaces: [{ surface: 'core-bridge', realtime_status: 'busy-elsewhere' }] },
  });
  assert.equal(diagnosticBusy.busyElsewhere, true);
  assert.deepEqual(diagnosticBusy.findings[0]?.surfaces, ['bridge']);
});

test('enabled Push and Personal Signals warn only while their profile is empty', () => {
  const both = deriveUnifiedLarkStatus({
    pushSettings: pushSettings(),
    larkSettings: larkSettings({ profile: '  ' }),
  });
  assert.deepEqual(both.warnings.map(f => f.surfaces[0]), ['signals', 'push']);
  assert.equal(both.showHealthStrip, true);

  const pinned = deriveUnifiedLarkStatus({
    pushSettings: pushSettings({ profile: 'push-bot' }),
    larkSettings: larkSettings({ profile: 'signal-user' }),
  });
  assert.deepEqual(pinned.warnings, []);

  const disabled = deriveUnifiedLarkStatus({
    pushSettings: pushSettings({ enabled: false }),
    larkSettings: larkSettings({ enabled: false }),
  });
  assert.deepEqual(disabled.warnings, []);
});

test('diagnostic legacy-default evidence can warn without a settings payload', () => {
  const status = deriveUnifiedLarkStatus({
    diagnostics: { surfaces: [{ surface: 'push', enabled: true, profile: '', legacyDefault: true }] },
  });
  assert.equal(status.warnings.length, 1);
  assert.equal(status.warnings[0]?.surfaces[0], 'push');
});

test('explicit diagnostics conflicts survive missing app ids and snake_case fields', () => {
  const status = deriveUnifiedLarkStatus({
    diagnostics: {
      conflicts: [{ owner: 'core-lark-bridge', conflict_with: 'workbench-feishu', identity: 'bot' }],
    },
  });
  assert.equal(status.conflicts.length, 1);
  assert.equal(status.conflicts[0]?.matchedBy, 'explicit');
  assert.deepEqual(status.conflicts[0]?.surfaces, ['bridge', 'bot']);
  assert.equal(canonicalLarkSurface('core:cli_demo'), 'bridge');
});

test('the role summary carries quick-trigger and topic counts without inventing absent values', () => {
  const status = deriveUnifiedLarkStatus({
    bridge: bridge('cli_demo'),
    feishuSettings: feishuSettings({
      enabled: true,
      quickTriggers: { enabled: true, phrases: ['我看看', '炼化一下'] },
      topicChats: [{ chatId: 'oc_demo', name: 'Demo', requireMention: true }],
    }),
    feishuStatus: feishuStatus({ configured: true }),
    larkSettings: larkSettings({ enabled: false }),
  });
  assert.equal(status.summary.bridge.configured, true);
  assert.equal(status.summary.bridge.active, true);
  assert.equal(status.summary.bot.enabled, true);
  assert.equal(status.summary.bot.configured, true);
  assert.equal(status.summary.bot.quickTriggersEnabled, true);
  assert.equal(status.summary.bot.quickTriggerCount, 2);
  assert.equal(status.summary.bot.topicChatCount, 1);
  assert.equal(status.summary.signals.enabled, false);
});

test('convenience selectors split event-bus conflicts from profile warnings', () => {
  const input = {
    pushSettings: pushSettings(),
    feishuSettings: feishuSettings({ enabled: true }),
    feishuStatus: feishuStatus({ realtime: 'busy-elsewhere' }),
  };
  assert.equal(detectLarkEventBusConflicts(input).every(f => f.kind === 'event-bus'), true);
  assert.equal(detectUnpinnedLarkProfiles(input).every(f => f.kind === 'profile'), true);
});

test('profile validation accepts empty inheritance and the daemon profile grammar', () => {
  assert.equal(isValidLarkProfile(undefined), true);
  assert.equal(isValidLarkProfile(''), true);
  assert.equal(isValidLarkProfile('  '), true);
  assert.equal(isValidLarkProfile('bot-a.test_1'), true);
  assert.equal(isValidLarkProfile('a'.repeat(100)), true);
  assert.equal(isValidLarkProfile('-bot'), false);
  assert.equal(isValidLarkProfile('bot name'), false);
  assert.equal(isValidLarkProfile('bot/profile'), false);
  assert.equal(isValidLarkProfile('a'.repeat(101)), false);
});

test('quick-trigger drafts default once, preserve edits, and reject empty or duplicate phrases', () => {
  const enabled = withQuickTriggersEnabled(undefined, true);
  assert.equal(enabled.enabled, true);
  assert.deepEqual(enabled.phrases, DEFAULT_QUICK_TRIGGER_PHRASES);
  assert.deepEqual(normalizeQuickTriggers({ enabled: true, phrases: [' a ', 'a', '', 'b'] }), { enabled: true, phrases: ['a', 'b'] });
  assert.equal(withQuickTriggersEnabled({ enabled: false, phrases: ['mine'] }, true).phrases[0], 'mine');
  assert.equal(withQuickTriggersEnabled(enabled, false).enabled, false);

  assert.equal(quickTriggerPhraseIssue(enabled.phrases, '  '), 'empty');
  assert.equal(quickTriggerPhraseIssue(enabled.phrases, '我看看'), 'duplicate');
  assert.equal(quickTriggerPhraseIssue(enabled.phrases, ' 我看看 '), 'duplicate');
  assert.equal(quickTriggerPhraseIssue(enabled.phrases, 'x'.repeat(65)), 'too-long');
  assert.equal(addQuickTriggerPhrase(enabled.phrases, '我看看'), null);
  assert.deepEqual(addQuickTriggerPhrase(enabled.phrases, ' 新短语 '), [...enabled.phrases, '新短语']);
  assert.deepEqual(removeQuickTriggerPhrase(enabled.phrases, '我看看'), ['炼化一下']);
});

test('topic chat drafts validate ids, names, duplicates and the list bound', () => {
  const chats = [{ chatId: 'oc_one', name: 'One' }];
  assert.equal(isValidTopicChatId('oc_one'), true);
  assert.equal(isValidTopicChatId('has space'), false);
  assert.equal(isValidTopicChatId(''), false);
  assert.equal(topicChatIssue(chats, 'oc_one'), 'duplicate');
  assert.equal(topicChatIssue(chats, 'bad id'), 'invalid-chat-id');
  assert.equal(topicChatIssue(chats, 'oc_two', 'x'.repeat(101)), 'name-too-long');
  assert.deepEqual(addTopicChat(chats, { chatId: ' oc_two ', name: ' Two ', requireMention: true }), [
    ...chats,
    { chatId: 'oc_two', name: 'Two', requireMention: true },
  ]);
  assert.equal(addTopicChat(chats, { chatId: 'bad id' }), null);
});
