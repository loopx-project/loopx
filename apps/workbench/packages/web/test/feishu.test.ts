import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { feishuLine, feishuLoginPending, feishuReason, feishuResult, feishuSetupCopy } from '../src/feishu.js';
import { Api, type FeishuSettings, type FeishuStatus } from '../src/api.js';
import { t } from '../src/i18n/index.js';
import { FeishuSettingsDialog } from '../src/components/FeishuSettingsDialog';
import { FeishuIntegrationsSettings } from '../src/components/FeishuIntegrationsSettings';

const status = (patch: Partial<FeishuStatus> = {}): FeishuStatus => ({
  cli: true, configured: true, botReady: true, realtime: 'live', reason: null, pendingOwner: null,
  setup: { state: 'idle', kind: null, url: null, reason: null },
  records: [], dropped: 0, ...patch,
});

test('the line beside the switch: quiet while messages can arrive, a warning when a person can fix something', () => {
  assert.equal(feishuLine(null), null, 'nothing known yet, not a zero reading');
  assert.deepEqual(feishuLine(status({ cli: false })), { text: '找不到 lark-cli', warn: true });
  assert.deepEqual(feishuLine(status({ botReady: false })), { text: '机器人尚未就绪', warn: true });
  // The daemon's own reason says the same thing even when the flags have not caught up.
  assert.deepEqual(feishuLine(status({ cli: true, reason: 'cli_missing' })), { text: '找不到 lark-cli', warn: true });
  assert.deepEqual(feishuLine(status({ botReady: true, reason: 'bot_not_ready' })), { text: '机器人尚未就绪', warn: true });
  assert.deepEqual(feishuLine(status()), { text: '已连接', warn: false });
  assert.deepEqual(feishuLine(status({ realtime: 'connecting' })), { text: '连接中', warn: false });
  assert.deepEqual(feishuLine(status({ realtime: 'off' })), { text: '未连接', warn: false });
  assert.deepEqual(feishuLine(status({ realtime: 'console-off' })), { text: '需要在开放平台开启事件订阅', warn: true });
  assert.deepEqual(feishuLine(status({ realtime: 'busy-elsewhere' })), { text: '收消息连接被其他机器占用，稍后自动重试', warn: true });
  assert.deepEqual(feishuLine(status({ realtime: 'unavailable' })), { text: '收消息连接不可用，稍后自动重试', warn: true });
  assert.deepEqual(feishuLine(status({ realtime: 'error' })), { text: '收消息连接出错，自动重连中', warn: true });
});

test('a realtime value a newer daemon might send is neither off nor zero: the line just stays blank', () => {
  assert.equal(feishuLine(status({ realtime: 'paused' as FeishuStatus['realtime'] })), null);
});

test('reason codes become words; an unknown code passes through instead of hiding', () => {
  assert.equal(feishuReason(null), null);
  assert.equal(feishuReason(''), null);
  assert.equal(feishuReason('cli_missing'), '找不到 lark-cli');
  assert.equal(feishuReason('bot_not_ready'), '机器人尚未就绪');
  assert.equal(feishuReason('timeout'), '等待超时');
  assert.equal(feishuReason('owner_missing'), '尚未绑定主人');
  assert.equal(feishuReason('cli_failed'), 'lark-cli 出错');
  assert.equal(feishuReason('not_owner'), '非主人发送，已忽略');
  assert.equal(feishuReason('rate_limit'), '发送太频繁');
  assert.equal(feishuReason('console_off'), '开放平台未开启事件订阅');
  assert.equal(feishuReason('unsupported'), '不支持的消息类型');
  assert.equal(feishuReason('new_code'), 'new_code');
});

test('a record outcome reads as one short word', () => {
  assert.equal(feishuResult('received'), '已收到');
  assert.equal(feishuResult('sent'), '已发出');
  assert.equal(feishuResult('failed'), '失败');
  assert.equal(feishuResult('dropped'), '已丢弃');
});

test('pairing copy follows the kind: the sign-in never speaks of creating a bot', () => {
  const create = feishuSetupCopy('create');
  const login = feishuSetupCopy('login');
  assert.ok(create.hint.includes('创建'), 'the create pane introduces the bot');
  assert.ok(!login.hint.includes('创建'), 'the sign-in pane never says create');
  assert.ok(login.hint.includes('身份'));
  assert.equal(login.waiting, '在飞书里打开下面的链接并同意登录，完成后自动填入你的账号。');
  assert.equal(login.failed, '登录失败');
  assert.equal(login.failed !== create.failed, true);
  assert.equal(feishuSetupCopy(null).waiting, create.waiting, 'a missing kind reads as the original bot creation');
  assert.equal(feishuSetupCopy(undefined).failed, create.failed);
});

test('a sign-in panel is up only while the login is out or failed', () => {
  assert.equal(feishuLoginPending(null), false);
  assert.equal(feishuLoginPending(status()), false, 'idle setup is no panel');
  assert.equal(feishuLoginPending(status({ setup: { state: 'waiting', kind: 'login', url: 'u', reason: null } })), true);
  assert.equal(feishuLoginPending(status({ setup: { state: 'failed', kind: 'login', url: null, reason: 'timeout' } })), true);
  assert.equal(feishuLoginPending(status({ setup: { state: 'done', kind: 'login', url: null, reason: null } })), false);
  assert.equal(feishuLoginPending(status({ setup: { state: 'waiting', kind: 'create', url: 'u', reason: null } })), false, 'a bot creation belongs to the unconfigured page');
});

test('the optional Lark diagnostics read falls back to null on 404, passes a snapshot through, and still reports other failures', async () => {
  const savedFetch = globalThis.fetch;
  let status = 404;
  try {
    globalThis.fetch = async () => new Response(JSON.stringify(status === 200
      ? { surfaces: [{ surface: 'push', profile: 'bot' }] }
      : { error: status === 404 ? 'not found' : 'unavailable' }), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
    const api = new Api('tok');
    assert.equal(await api.larkDiagnostics(), null, 'an older daemon without the endpoint reads as unavailable');
    status = 200;
    assert.deepEqual(await api.larkDiagnostics(), { surfaces: [{ surface: 'push', profile: 'bot' }] });
    status = 500;
    await assert.rejects(() => api.larkDiagnostics(), /unavailable/);
  } finally {
    globalThis.fetch = savedFetch;
  }
});

function nodeText(node: ReactTestInstance | string): string {
  return typeof node === 'string' ? node : node.children.map(nodeText).join('');
}
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

test('quick-trigger and topic-group edits stay in the bot draft and save as additive settings', async () => {
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const savedPayloads: FeishuSettings[] = [];
  let stripPolicies = false;
  const initial: FeishuSettings = { enabled: true, agent: 'pi', cwd: '/demo', owner: 'ou_demo', echoWeb: false };
  const api = {
    feishuSettings: async () => initial,
    feishuStatus: async () => status(),
    workdirs: async () => ({ workdirs: ['/demo'] }),
    saveFeishuSettings: async (next: FeishuSettings) => {
      savedPayloads.push(next);
      if (!stripPolicies) return next;
      const { quickTriggers: _quick, topicChats: _topics, ...legacy } = next;
      return legacy;
    },
  } as unknown as Api;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(FeishuSettingsDialog, { api, agents: [] }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    const quick = root.findByProps({ 'data-testid': 'feishu-quick-triggers' });
    const quickSwitch = quick.findAllByType('button').find(button => button.props.role === 'switch')!;
    await act(async () => { quickSwitch.props.onClick(); });
    assert.equal(quickSwitch.props['aria-checked'], true);
    const refreshedSwitch = quick.findAllByType('button').find(button => button.props.role === 'switch')!;
    assert.equal(refreshedSwitch.props['aria-checked'], true);
    const phraseInput = quick.findByProps({ 'aria-label': t('feishu.quickTriggers.placeholder') });
    await act(async () => { phraseInput.props.onChange({ target: { value: '新短语' } }); });
    const addPhrase = quick.findAllByType('button').find(button => nodeText(button).includes(t('feishu.quickTriggers.add')))!;
    await act(async () => { addPhrase.props.onClick(); });
    assert.ok(nodeText(quick).includes('我看看'));
    assert.ok(nodeText(quick).includes('炼化一下'));
    assert.ok(nodeText(quick).includes('新短语'));

    const topics = root.findByProps({ 'data-testid': 'feishu-topic-chats' });
    const chatInput = topics.findByProps({ 'aria-label': t('feishu.topicChats.chatId') });
    const nameInput = topics.findByProps({ 'aria-label': t('feishu.topicChats.name') });
    await act(async () => {
      chatInput.props.onChange({ target: { value: 'oc_demo' } });
      nameInput.props.onChange({ target: { value: 'Demo group' } });
    });
    const addTopic = topics.findAllByType('button').find(button => nodeText(button).includes(t('feishu.topicChats.add')))!;
    await act(async () => { addTopic.props.onClick(); });
    const row = root.findByProps({ 'data-topic-chat': 'oc_demo' });
    const mentionSwitch = row.findAllByType('button').find(button => button.props.role === 'switch')!;
    await act(async () => { mentionSwitch.props.onClick(); });
    assert.equal(row.props['data-topic-chat'], 'oc_demo');

    const saveButton = root.findAllByType('button').find(button => nodeText(button) === t('personal.save'))!;
    await act(async () => {
      saveButton.props.onClick();
      await tick(); await tick(); await tick();
    });
    const saved = savedPayloads.at(-1);
    assert.ok(saved);
    assert.equal(saved.quickTriggers?.enabled, true);
    assert.deepEqual(saved.quickTriggers?.phrases, ['我看看', '炼化一下', '新短语']);
    assert.equal(saved.topicChats?.length, 1);
    assert.equal(saved.topicChats?.[0]?.chatId, 'oc_demo');
    assert.equal(saved.topicChats?.[0]?.name, 'Demo group');
    assert.equal(saved.topicChats?.[0]?.requireMention, true);

    // A mixed/old daemon that drops the new fields is named honestly and disables the dead controls.
    stripPolicies = true;
    await act(async () => {
      saveButton.props.onClick();
      await tick(); await tick(); await tick();
    });
    assert.ok(root.findAll(node => node.props.role === 'status').some(node => nodeText(node).includes(t('feishu.policyUnsupported'))));
  } finally {
    await act(async () => { renderer?.unmount(); });
  }
});

test('the unified page shows actionable health findings only while evidence warrants them', async () => {
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  let healthy = false;
  const navigated: string[] = [];
  const api = {
    feishuSettings: async () => ({ enabled: true, agent: 'pi', cwd: '/demo', owner: 'ou_demo', echoWeb: false }),
    feishuStatus: async () => status(),
    workdirs: async () => ({ workdirs: ['/demo'] }),
    pushSettings: async () => ({
      enabled: true, recipient: 'ou_demo', baseUrl: '', waiting: true, failure: true, notice: false, scheduled: false,
      ...(healthy ? { profile: 'push-bot' } : {}),
    }),
    larkChannel: async () => ({ enabled: false, people: [], chats: [], intervalMin: 30 }),
    larkStatus: async () => ({ cli: true, loggedIn: true, lastRunAt: null, nextRunAt: null, lastError: null, lastSignals: 0 }),
    larkDiagnostics: async () => healthy ? null : {
      surfaces: [
        { surface: 'core-bridge', appId: 'cli_shared', identityMode: 'bot', leaseState: 'live' },
        { surface: 'workbench-feishu', appId: 'cli_shared', identityMode: 'bot', leaseState: 'live' },
      ],
    },
  } as unknown as Api;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(FeishuIntegrationsSettings, {
        api, agents: [], token: undefined, hostId: null, failed: true, focusSection: null, subview: null,
        onNavigate: (path: string) => navigated.push(path),
      }));
      await tick(); await tick(); await tick();
    });
    const root = renderer!.root;
    const strip = () => root.findAllByProps({ 'data-testid': 'feishu-health-strip' });
    assert.equal(strip().length, 1);
    assert.equal(strip()[0]!.findAllByType('li').length, 2, 'same-App conflict and unpinned push');
    const openPush = root.findAllByType('button').find(button => nodeText(button) === t('feishuIntegrations.health.openPush'))!;
    await act(async () => { openPush.props.onClick(); });
    assert.deepEqual(navigated, ['notifications/push']);
    const reviewBot = root.findAllByType('button').find(button => nodeText(button) === t('feishuIntegrations.health.reviewBot'))!;
    await act(async () => { reviewBot.props.onClick(); });
    const botGroup = root.find(node => node.props['data-settings-group'] === 'bot');
    assert.ok(String(botGroup.props.className).includes('is-focused'));

    healthy = true;
    const recheck = root.findAllByType('button').find(button => nodeText(button) === t('feishuIntegrations.health.recheck'))!;
    await act(async () => {
      recheck.props.onClick();
      await tick(); await tick(); await tick();
    });
    assert.equal(strip().length, 0, 'a healthy page keeps the strip absent');
  } finally {
    await act(async () => { renderer?.unmount(); });
  }
});

test('quick-trigger and topic editors disable while a bot save is in flight', async () => {
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const initial: FeishuSettings = {
    enabled: true, agent: 'pi', cwd: '/demo', owner: 'ou_demo', echoWeb: false,
    quickTriggers: { enabled: true, phrases: ['我看看'] },
    topicChats: [{ chatId: 'oc_demo', name: 'Demo Group', requireMention: false }],
  };
  let resolveSave!: (next: FeishuSettings) => void;
  const saveGate = new Promise<FeishuSettings>(resolve => { resolveSave = resolve; });
  const api = {
    feishuSettings: async () => initial,
    feishuStatus: async () => status(),
    workdirs: async () => ({ workdirs: ['/demo'] }),
    saveFeishuSettings: () => saveGate,
  } as unknown as Api;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(FeishuSettingsDialog, { api, agents: [] }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    const saveButton = () => root.findAllByType('button').find(button => nodeText(button) === t('personal.save'))!;
    await act(async () => {
      saveButton().props.onClick();
      await tick();
    });

    const quick = root.findByProps({ 'data-testid': 'feishu-quick-triggers' });
    const topics = root.findByProps({ 'data-testid': 'feishu-topic-chats' });
    assert.equal(quick.findAllByType('button').every(button => button.props.disabled === true), true);
    assert.equal(quick.findAllByType('input').every(input => input.props.disabled === true), true);
    assert.equal(topics.findAllByType('input').every(input => input.props.disabled === true), true);
    assert.equal(topics.findAllByType('button').every(button => button.props.disabled === true), true, 'mention, remove and add all wait for the save');

    await act(async () => {
      resolveSave(initial);
      await saveGate;
      await tick(); await tick(); await tick();
    });
    const quickSwitch = quick.findAllByType('button').find(button => button.props.role === 'switch')!;
    assert.equal(quickSwitch.props.disabled, false);
    assert.equal(quick.findByProps({ 'aria-label': t('feishu.quickTriggers.placeholder') }).props.disabled, false);
    const row = root.findByProps({ 'data-topic-chat': 'oc_demo' });
    assert.equal(row.findAllByType('button').every(button => button.props.disabled === false), true);
  } finally {
    resolveSave(initial);
    await act(async () => {
      await tick();
      renderer?.unmount();
    });
  }
});
