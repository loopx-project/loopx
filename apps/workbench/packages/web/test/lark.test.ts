import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, LarkChannelSettings, MatterSignal } from '../src/api.js';
import { larkHealth, larkSourceState, meetingEventCoverage, POST_MEETING_EVENTS, realtimeLine, signalDestination, withPostMeetingEvents } from '../src/lark.js';
import { isValidLarkProfile, isUnpinnedLarkProfile } from '../src/feishu-unified.js';
import { t } from '../src/i18n/index.js';
import { AssistantSettingsPage } from '../src/components/AssistantSettingsPage';

const channel = { enabled: true, people: [], chats: [], intervalMin: 30 };
const status = { cli: true, loggedIn: true, lastRunAt: null, nextRunAt: null, lastError: null, lastSignals: 0 };

test('the channel reads as off, missing, logged out, failing or fine', () => {
  assert.equal(larkHealth(null, null), 'off');
  assert.equal(larkHealth({ ...channel, enabled: false }, status), 'off');
  assert.equal(larkHealth(channel, null), 'off');
  assert.equal(larkHealth(channel, { ...status, cli: false }), 'no-cli');
  assert.equal(larkHealth(channel, { ...status, loggedIn: false }), 'no-login');
  assert.equal(larkHealth(channel, { ...status, lastError: 'cli_timeout' }), 'failed');
  assert.equal(larkHealth(channel, { ...status, lastError: 'cli_missing' }), 'no-cli');
  assert.equal(larkHealth(channel, { ...status, lastError: 'lark_auth_failed' }), 'no-login');
  assert.equal(larkHealth(channel, { ...status, lastError: 'personal agent is not configured' }), 'no-agent');
  assert.equal(larkHealth(channel, status), 'ok');
});

test('the realtime line is quiet when live, warns when events are not coming in, and is absent while it settles', () => {
  assert.deepEqual(realtimeLine('live'), { text: '实时', warn: false });
  assert.deepEqual(realtimeLine('busy-elsewhere'), { text: '事件通道被其他机器占用，10 分钟自动重试', warn: true });
  assert.deepEqual(realtimeLine('console-off'), { text: '飞书后台未开启所需事件', warn: true });
  assert.deepEqual(realtimeLine('unavailable'), { text: 'lark-cli 未登录或缺失', warn: true });
  assert.deepEqual(realtimeLine('error'), { text: '实时通道出错，自动重连中', warn: true });
  assert.equal(realtimeLine('connecting'), null);
  assert.equal(realtimeLine('off'), null);
  assert.equal(realtimeLine(undefined), null, 'an older hub says nothing about it');
});

test('source loading, unknown and failure remain distinct without changing health null semantics', () => {
  assert.equal(larkSourceState(null, null, true, ''), 'loading');
  assert.equal(larkSourceState(null, null, false, ''), 'unknown');
  assert.equal(larkSourceState(channel, null, false, ''), 'unknown');
  assert.equal(larkSourceState(channel, status, false, 'network failed'), 'load-failed');
  assert.equal(larkSourceState({ ...channel, enabled: false }, status, false, ''), 'off');
  assert.equal(larkSourceState({ ...channel, enabled: false }, null, false, ''), 'off');
  assert.equal(larkSourceState(channel, status, false, ''), 'ready');
  assert.equal(larkHealth(channel, null), 'off');
});

test('meeting coverage counts the three exact event keys, not duplicates or unrelated events', () => {
  assert.deepEqual(POST_MEETING_EVENTS, ['vc.meeting.participant_meeting_ended_v1', 'vc.note.generated_v1', 'minutes.minute.generated_v1']);
  assert.equal(meetingEventCoverage(undefined), 'unknown');
  assert.equal(meetingEventCoverage([]), 'none');
  assert.equal(meetingEventCoverage(['im.message.receive_v1', 'vc.note.generated_v1.extra']), 'none');
  assert.equal(meetingEventCoverage([POST_MEETING_EVENTS[0], POST_MEETING_EVENTS[0]]), 'partial');
  assert.equal(meetingEventCoverage(POST_MEETING_EVENTS.slice(0, 2)), 'partial');
  assert.equal(meetingEventCoverage([...POST_MEETING_EVENTS, 'im.message.receive_v1']), 'all');
});

test('meeting settings edits preserve other keys and the global switch, without replacing unknown lists', () => {
  const other = ['im.message.receive_v1', 'fictional.other_v1', 'fictional.other_v1'];
  const initial = { ...channel, enabled: false, events: [other[0], POST_MEETING_EVENTS[1], ...other.slice(1)] };
  const enabled = withPostMeetingEvents(initial, true);
  assert.equal(enabled.enabled, false, 'configuring events never turns the source on');
  assert.deepEqual(enabled.events, [...initial.events, POST_MEETING_EVENTS[0], POST_MEETING_EVENTS[2]]);
  assert.deepEqual(initial.events, [other[0], POST_MEETING_EVENTS[1], ...other.slice(1)], 'the draft is not mutated');
  assert.equal(withPostMeetingEvents(enabled, true), enabled);
  const disabled = withPostMeetingEvents(enabled, false);
  assert.deepEqual(disabled.events, other);
  assert.equal(disabled.enabled, false);
  assert.equal(withPostMeetingEvents(disabled, false), disabled);
  assert.deepEqual(withPostMeetingEvents({ ...channel, events: [] }, true).events, POST_MEETING_EVENTS);
  assert.equal(withPostMeetingEvents(channel, true), channel, 'a missing list stays missing');
  assert.equal(withPostMeetingEvents(channel, false), channel);
  assert.equal(Object.hasOwn(channel, 'events'), false);
});

test('a signal says where it went, and why it was filtered', () => {
  const mixed: MatterSignal['disposition'] = { outcome: 'unconfirmed', deliveries: [{ matterId: 'one', threadId: 'worker' }],
    workerStates: [{ matterId: 'two', threadId: 'worker', state: 'unconfirmed' }] };
  assert.equal(signalDestination(mixed, 'two'), '工作对话投递待核对');
  assert.equal(signalDestination(mixed, 'one'), '已直投给工作对话');
  assert.equal(signalDestination({ outcome: 'queued' }), '已在工作对话排队');
  assert.equal(signalDestination({ outcome: 'withdrawn', workerStates: [{ matterId: 'two', state: 'withdrawn' }] }, 'two'), '已撤回投递');
  assert.equal(signalDestination({ outcome: 'withdrawn' }), '已撤回');
  assert.equal(signalDestination({ outcome: 'unconfirmed' }), '待核对助手的处理结果');
  assert.equal(signalDestination({ outcome: 'router', pending: true }), '等待助手处理');
  assert.equal(signalDestination({ outcome: 'delivered' }), '已直投给工作对话');
  assert.equal(signalDestination({ outcome: 'router', reason: 'legacy-seen' }), '送了助手');
  assert.equal(signalDestination({ outcome: 'filtered', reason: 'not-a-request' }), '被过滤：不是在找你');
  assert.equal(signalDestination({ outcome: 'filtered', reason: 'bot-message' }), '被过滤：bot-message', 'a reason this client has no words for still shows');
  assert.equal(signalDestination({ outcome: 'filtered' }), '被过滤');
});

test('an explicit profile survives event edits and validates like the daemon profile grammar', () => {
  const pinned = { ...channel, profile: 'signal-bot' };
  assert.equal(withPostMeetingEvents(pinned, true).profile, 'signal-bot');
  assert.equal(withPostMeetingEvents(pinned, false).profile, 'signal-bot');
  assert.equal(isValidLarkProfile(pinned.profile), true);
  assert.equal(isValidLarkProfile('bad/profile'), false);
  // An older settings payload has no profile; that means inherit, not an invalid value.
  assert.equal(isValidLarkProfile(undefined), true);
});

test('a busy event bus remains a warning next to the new explicit profile guidance', () => {
  assert.deepEqual(realtimeLine('busy-elsewhere'), { text: '事件通道被其他机器占用，10 分钟自动重试', warn: true });
  assert.equal(isUnpinnedLarkProfile(undefined), true);
  assert.equal(isUnpinnedLarkProfile('signal-bot'), false);
});

function settingsText(node: ReactTestInstance | string): string {
  return typeof node === 'string' ? node : node.children.map(settingsText).join('');
}
const settingsTick = () => new Promise<void>(resolve => setImmediate(resolve));

test('Assistant Lark settings cannot save an invalid profile, then save a valid binding', async () => {
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const initial: LarkChannelSettings = { ...channel, profile: '' };
  let saves = 0;
  const savedPayloads: LarkChannelSettings[] = [];
  const api = {
    larkChannel: async () => initial,
    larkStatus: async () => ({ ...status }),
    saveLarkChannel: async (next: LarkChannelSettings) => { saves++; savedPayloads.push(next); return next; },
  } as unknown as Api;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(AssistantSettingsPage, {
        api, agents: [], path: 'assistant/lark', onNavigate: () => {}, onSave: () => {},
      }));
      await settingsTick(); await settingsTick();
    });
    const root = renderer!.root;
    const profileInput = () => root.findByProps({ 'aria-label': t('lark.profile') });
    const saveButton = () => root.findAllByType('button').find(button => settingsText(button) === t('personal.save'))!;

    await act(async () => { profileInput().props.onChange({ target: { value: 'bad profile' } }); });
    assert.equal(profileInput().props['aria-invalid'], true);
    assert.equal(saveButton().props.disabled, true, 'the parent Save button is disabled');
    await act(async () => {
      saveButton().props.onClick();
      await settingsTick();
    });
    assert.equal(saves, 0, 'the save guard returns before calling the daemon');

    await act(async () => { profileInput().props.onChange({ target: { value: 'signal-bot' } }); });
    assert.equal(profileInput().props['aria-invalid'], false);
    assert.equal(saveButton().props.disabled, false);
    await act(async () => {
      saveButton().props.onClick();
      await settingsTick(); await settingsTick();
    });
    assert.equal(saves, 1);
    const saved = savedPayloads.at(-1);
    assert.ok(saved);
    assert.equal(saved.profile, 'signal-bot');
  } finally {
    await act(async () => { renderer?.unmount(); });
  }
});
