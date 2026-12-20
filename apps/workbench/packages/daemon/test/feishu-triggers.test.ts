import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { AttachmentStore } from '../src/attachments.js';
import { createOwnerCardUrlSigner } from '../src/card-auth.js';
import {
  FeishuChat,
  cardActionOf,
  inboundOf,
  type FeishuChatOptions,
} from '../src/feishu-chat.js';
import { buildNoticeCard } from '../src/feishu-chat-cards.js';
import {
  TopicThreadStore,
  authorizeCardActionChat,
  composeQuickTriggerPrompt,
  evaluateGroupInbound,
  groupInboundOf,
  matchQuickTrigger,
  parseQuotedMessageContext,
  resolveQuickTriggers,
  validateQuickTriggersInput,
  validateTopicChatsInput,
  type GroupInbound,
} from '../src/feishu-triggers.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const testDir = fileURLToPath(new URL('.', import.meta.url));
const pause = (ms = 20) => new Promise<void>(resolvePause => setTimeout(resolvePause, ms));
const waitFor = async (predicate: () => boolean | Promise<boolean>, label: string, timeoutMs = 8000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await pause();
  }
  throw new Error(`Timed out waiting for ${label}`);
};

function group(extra: Partial<GroupInbound> = {}): GroupInbound {
  return {
    messageId: 'om_group_msg',
    chatId: 'oc_group',
    chatType: 'group',
    text: '你好',
    sender: 'ou_owner',
    parent: null,
    rootId: null,
    feishuThreadId: null,
    mentions: [],
    ...extra,
  };
}

test('quick triggers are default-off, strip leading mentions and require a real phrase boundary', () => {
  assert.deepEqual(resolveQuickTriggers(), { enabled: false, phrases: ['我看看', '炼化一下'] });
  assert.deepEqual(matchQuickTrigger('我看看'), { matched: false });
  assert.deepEqual(matchQuickTrigger('我看看', { quickTriggers: { enabled: false, phrases: ['我看看'] } }), { matched: false });

  const settings = { quickTriggers: { enabled: true, phrases: ['我看看', '炼化一下'] } };
  assert.deepEqual(matchQuickTrigger('  @_user_1   我看看', settings), { matched: true, phrase: '我看看', restText: '' });
  assert.deepEqual(matchQuickTrigger('@_user_1 @_user_2 我看看 这段报错', settings), {
    matched: true, phrase: '我看看', restText: '这段报错',
  });
  assert.deepEqual(matchQuickTrigger('炼化一下：把核心结论提炼出来', settings), {
    matched: true, phrase: '炼化一下', restText: '把核心结论提炼出来',
  });
  assert.deepEqual(matchQuickTrigger('我看看。', settings), { matched: true, phrase: '我看看', restText: '' });
  assert.deepEqual(matchQuickTrigger('我看看#这段报错', settings), { matched: true, phrase: '我看看', restText: '这段报错' });
  assert.deepEqual(matchQuickTrigger('让我看看这段', settings), { matched: false });
  assert.deepEqual(matchQuickTrigger('我看看吧', settings), { matched: false });
  assert.deepEqual(matchQuickTrigger('我看看ing', settings), { matched: false });
  assert.deepEqual(matchQuickTrigger('普通消息', settings), { matched: false });
  assert.deepEqual(matchQuickTrigger('总结 一下', { enabled: true, phrases: ['总结'] }), {
    matched: true, phrase: '总结', restText: '一下',
  });

  const normalized = validateQuickTriggersInput({ enabled: true, phrases: [' 我看看 ', '我看看', '炼化一下'] });
  assert.deepEqual(normalized, { enabled: true, phrases: ['我看看', '炼化一下'] });
  assert.throws(() => validateQuickTriggersInput({ enabled: 'yes' }), /boolean/);
});

test('topic chat validation enforces the cap, IDs and deduplication', () => {
  const fifty = Array.from({ length: 50 }, (_, i) => ({ chatId: `oc_chat_${i}` }));
  assert.equal(validateTopicChatsInput(fifty).length, 50);
  assert.throws(() => validateTopicChatsInput([...fifty, { chatId: 'oc_extra' }]), /at most 50/);
  assert.deepEqual(
    validateTopicChatsInput([
      { chatId: ' oc_one ', name: 'One', requireMention: true },
      { chatId: 'oc_one', name: 'Updated' },
      { chatId: 'oc_two' },
    ]),
    [
      { chatId: 'oc_one', name: 'Updated' },
      { chatId: 'oc_two' },
    ],
  );
  for (const bad of ['', '   ', 'has space', 'x'.repeat(101)]) {
    assert.throws(() => validateTopicChatsInput([{ chatId: bad }]), /chatId/);
  }
  assert.throws(() => validateTopicChatsInput([{ chatId: 'oc_bad', requireMention: 'yes' }]), /boolean/);
});

test('owner-only group gate handles opt-in commands, structured mentions and topic anchors', () => {
  const ownerSettings = { owner: 'ou_owner', topicChats: [] as Array<{ chatId: string; requireMention?: boolean }> };
  assert.deepEqual(evaluateGroupInbound(group({ chatType: 'p2p' as unknown as 'group' }), ownerSettings), { action: 'drop', reason: 'not_group' });
  assert.deepEqual(evaluateGroupInbound(group({ sender: 'ou_stranger' }), ownerSettings), { action: 'drop', reason: 'not_owner' });
  assert.deepEqual(evaluateGroupInbound(group(), { owner: '', topicChats: [] }), { action: 'drop', reason: 'not_owner' });
  assert.deepEqual(evaluateGroupInbound(group(), ownerSettings), { action: 'drop', reason: 'group_not_enrolled' });

  assert.deepEqual(evaluateGroupInbound(group({ text: '@_user_1 /topics' }), ownerSettings), { action: 'opt_in', chatId: 'oc_group' });
  assert.deepEqual(evaluateGroupInbound(group({ text: '／话题群 关' }), ownerSettings), { action: 'opt_out', chatId: 'oc_group' });
  assert.deepEqual(evaluateGroupInbound(group({ text: '/topics off' }), ownerSettings), { action: 'opt_out', chatId: 'oc_group' });

  const enrolled = { owner: 'ou_owner', topicChats: [{ chatId: 'oc_group', requireMention: true }] };
  assert.deepEqual(evaluateGroupInbound(group(), enrolled), { action: 'drop', reason: 'mention_required' });
  assert.deepEqual(evaluateGroupInbound(group({ text: '@_user_1 你好', mentions: [] }), enrolled), { action: 'drop', reason: 'mention_required' });
  const accepted = evaluateGroupInbound(group({
    text: '@_user_1 继续',
    rootId: 'om_root',
    parent: 'om_parent',
    mentions: [{ key: '@_user_1', openId: 'ou_bot' }],
  }), enrolled, 'ou_bot');
  assert.equal(accepted.action, 'accept');
  if (accepted.action === 'accept') {
    assert.equal(accepted.topicKey, 'om_root');
    assert.equal(accepted.inThread, true);
    assert.equal(accepted.cleanedText, '继续');
  }
  const newTopic = evaluateGroupInbound(group({ messageId: 'om_new_root' }), {
    owner: 'ou_owner', topicChats: [{ chatId: 'oc_group' }],
  });
  assert.equal(newTopic.action, 'accept');
  if (newTopic.action === 'accept') assert.equal(newTopic.topicKey, 'om_new_root');

  const dmChats = new Set(['oc_dm']);
  assert.equal(authorizeCardActionChat({ operatorId: 'ou_stranger', chatId: 'oc_dm' }, enrolled, dmChats).allowed, false);
  assert.equal(authorizeCardActionChat({ operatorId: 'ou_owner', chatId: 'oc_other' }, enrolled, dmChats).allowed, false);
  assert.deepEqual(authorizeCardActionChat({ operatorId: 'ou_owner', chatId: 'oc_dm' }, enrolled, dmChats), { allowed: true, scope: 'dm' });
  assert.deepEqual(authorizeCardActionChat({ operatorId: 'ou_owner', chatId: 'oc_group' }, enrolled, dmChats), { allowed: true, scope: 'topic_group' });
});

test('topic binding store persists the direct chat/topic map and enforces bounded LRU order', () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-topic-store-'));
  let store = new Store(dir);
  try {
    const topics = new TopicThreadStore(store, 2);
    topics.set({ chatId: 'oc_a', topicKey: 'om_t1', threadId: 'th_1', rootMessageId: 'om_t1', inThread: true });
    topics.set({ chatId: 'oc_a', topicKey: 'om_t2', threadId: 'th_2', rootMessageId: 'om_t2', inThread: true });
    assert.equal(topics.get('oc_a', 'om_t1')?.threadId, 'th_1');
    topics.set({ chatId: 'oc_a', topicKey: 'om_t3', threadId: 'th_3', rootMessageId: 'om_t3', inThread: true });
    assert.equal(topics.get('oc_a', 'om_t2'), null);
    assert.equal(topics.get('oc_a', 'om_t1')?.threadId, 'th_1');
    assert.equal(topics.findByThreadId('th_3')?.topicKey, 'om_t3');

    const raw = store.hubSetting<Record<string, string>>('feishu.topicThreads', {});
    assert.deepEqual(raw, { 'oc_a:om_t1': 'th_1', 'oc_a:om_t3': 'th_3' });
    assert.equal(topics.findEnrolledByThreadId('th_3', { topicChats: [{ chatId: 'oc_a' }] })?.chatId, 'oc_a');
    assert.equal(topics.findEnrolledByThreadId('th_3', { topicChats: [] }), null);

    store.close();
    store = new Store(dir);
    const reopened = new TopicThreadStore(store, 2);
    assert.equal(reopened.get('oc_a', 'om_t3')?.threadId, 'th_3');
  } finally {
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('quoted message lookup and prompt composition retain message identity, sender and text', () => {
  const output = JSON.stringify({
    ok: true,
    data: {
      items: [{
        message_id: 'om_quoted',
        msg_type: 'text',
        sender: { id: 'ou_owner', sender_type: 'user' },
        body: { content: JSON.stringify({ text: '这段报错需要看一下' }) },
      }],
    },
  });
  const quoted = parseQuotedMessageContext(output, 'om_fallback');
  assert.equal(quoted?.messageId, 'om_quoted');
  assert.equal(quoted?.senderId, 'ou_owner');
  assert.match(quoted?.text ?? '', /这段报错/);
  const composed = composeQuickTriggerPrompt('我看看', '', quoted);
  assert.match(composed.prompt, /\[引用消息\]/);
  assert.match(composed.prompt, /om_quoted/);
  assert.match(composed.prompt, /这段报错/);
  assert.match(composed.prompt, /\[指令\]\n我看看/);
  assert.match(composed.title, /我看看/);
});

// ---- Focused daemon integration with the same fake ACP and lark-cli boundary as feishu-chat.test.ts ----

type Call = { args: string[]; input: string };

async function setup(settings: Record<string, unknown> = {}, chatOptions: Partial<FeishuChatOptions> = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-feishu-triggers-'));
  const log = join(dir, 'calls.ndjson');
  const config = join(dir, 'config.json');
  const events = join(dir, 'events.ndjson');
  writeFileSync(log, '');
  writeFileSync(events, '');
  writeFileSync(config, JSON.stringify({ configured: true }));
  const store = new Store(dir);
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, resolve(testDir, 'fixtures/fake-acp.mjs')])]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([dir], join(dir, 'dirs')), new AttachmentStore(dir));
  store.saveHubSetting('feishu', {
    enabled: true, agent: 'claude', cwd: dir, owner: 'ou_owner', echoWeb: false,
    ...settings,
  });
  const options: FeishuChatOptions = {
    executable: resolve(testDir, 'fixtures/fake-lark-feishu.mjs'),
    timeoutMs: 1500,
    retryMs: 20,
    lookupTimeoutMs: 1000,
    ...chatOptions,
    env: { ...process.env, FAKE_LARK_LOG: log, FAKE_LARK_CONFIG: config, FAKE_LARK_EVENTS: events },
  };
  const chat = new FeishuChat(store, manager, options);
  // These direct receive() tests do not need the event subprocess; make putSettings a no-op reconnect.
  (chat as any).signature = JSON.stringify([true]);
  (chat as any).realtime = 'unavailable';
  const calls = (): Call[] => readFileSync(log, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line));
  const replies = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && /\/messages\/om_[\w-]+\/reply$/.test(call.args[4] ?? ''));
  const replyBodies = () => replies().map(call => JSON.parse(call.input) as { msg_type: string; content: string; reply_in_thread?: boolean; uuid: string });
  const cardUpdates = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && call.args[4] === '/open-apis/interactive/v1/card/update');
  const sentMessageIdOfReply = (call: Call): string => {
    const uuid = String(JSON.parse(call.input).uuid ?? '');
    return `om_${createHash('sha1').update(uuid).digest('hex').slice(0, 20)}`;
  };
  const receiveDm = async (row: unknown) => {
    const inbound = inboundOf(row);
    assert.ok(inbound, 'valid DM fixture');
    await (chat as any).receive(inbound);
  };
  const receiveGroup = async (row: unknown) => {
    const inbound = groupInboundOf(row);
    assert.ok(inbound, 'valid group fixture');
    await (chat as any).receive(inbound);
  };
  const doneCount = (threadId: string) => store.listEventsOfType(threadId, 'turn.done').length;
  const startedTexts = (threadId: string) => store.listEventsOfType(threadId, 'turn.started').map(e => String(e.data.text ?? ''));
  const close = async () => {
    chat.dispose();
    for (const thread of store.listThreads()) {
      try { await manager.cancelTurn(thread.id); } catch { /* idle */ }
    }
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  };
  return { dir, store, manager, chat, calls, replies, replyBodies, cardUpdates, sentMessageIdOfReply, receiveDm, receiveGroup, doneCount, startedTexts, close };
}

const dmEvent = (id: string, text: string, extra: Record<string, unknown> = {}) => ({
  message_id: id, chat_id: 'oc_private', chat_type: 'p2p', sender_id: 'ou_owner', sender_type: 'user',
  message_type: 'text', content: text, ...extra,
});

const groupEvent = (id: string, text: string, extra: Record<string, unknown> = {}) => ({
  message_id: id, chat_id: 'oc_group', chat_type: 'group', sender_id: 'ou_owner', sender_type: 'user',
  message_type: 'text', content: text, ...extra,
});

test('DM quick trigger spawns an isolated quoted thread without taking over activeThreadId, and its reply chain stays isolated', async () => {
  const h = await setup({ quickTriggers: { enabled: true, phrases: ['我看看', '炼化一下'] } });
  try {
    const old = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '旧的活跃会话' });
    h.store.saveHubSetting('feishu.activeThread', { threadId: old.id });

    await h.receiveDm(dmEvent('om_quick', '我看看', { reply_to: 'om_quoted' }));
    await waitFor(() => h.store.listThreads().length === 2, 'quick-spawned thread');
    const fresh = h.store.listThreads().find(thread => thread.id !== old.id)!;
    await waitFor(() => h.doneCount(fresh.id) >= 1, 'quick turn completion');
    await waitFor(() => h.calls().some(call => call.args.includes('reactions') && JSON.stringify(call.args).includes('DONE')), 'quick-trigger DONE reaction');
    assert.equal(h.chat.getActiveThreadId(), old.id, 'quick spawn does not replace the DM active thread');
    const prompt = h.startedTexts(fresh.id)[0];
    assert.match(prompt, /\[引用消息\]/);
    assert.match(prompt, /quoted words/);
    assert.match(prompt, /我看看/);
    assert.equal(h.doneCount(old.id), 0);
    assert.equal(h.replyBodies().every(body => body.reply_in_thread === undefined), true);

    await h.receiveDm(dmEvent('om_quick_follow', '继续追问', { reply_to: 'om_quick' }));
    await waitFor(() => h.doneCount(fresh.id) >= 2, 'reply-chain follow-up');
    assert.equal(h.startedTexts(fresh.id)[1], '继续追问');
    assert.equal(h.chat.getActiveThreadId(), old.id, 'a reply in the quick chain still does not take over the DM active thread');

    await h.receiveDm(dmEvent('om_regular_dm', '普通私信继续'));
    await waitFor(() => h.doneCount(old.id) >= 1, 'regular DM in the preserved active thread');
    assert.equal(h.startedTexts(old.id)[0], '普通私信继续');
    assert.equal(h.chat.getActiveThreadId(), old.id);
  } finally {
    await h.close();
  }
});

test('opted-in group is owner-only, maps a topic to one thread, replies in-thread and mirrors idempotent web results', async () => {
  const h = await setup({ topicChats: [{ chatId: 'oc_group', requireMention: true }] });
  try {
    await h.receiveGroup(groupEvent('om_nonowner', '你好', { sender_id: 'ou_stranger' }));
    assert.equal(h.calls().length, 0, 'non-owner group event causes no CLI work or state change');
    assert.equal(h.store.listThreads().length, 0);

    await h.receiveGroup(groupEvent('om_no_mention', '你好'));
    await pause(100);
    assert.equal(h.replies().length, 0, 'missing structured mention is silently dropped');
    assert.equal(h.store.listThreads().length, 0);

    await h.receiveGroup(groupEvent('om_topic_msg', '@_user_1 开始这个话题', {
      root_id: 'om_root',
      mentions: [{ key: '@_user_1', id: { open_id: 'ou_bot' } }],
    }));
    await waitFor(() => h.store.listThreads().length === 1, 'topic thread');
    const thread = h.store.listThreads()[0];
    await waitFor(() => h.doneCount(thread.id) >= 1, 'first topic turn');
    assert.equal(h.chat.getActiveThreadId(), null, 'group traffic never sets the DM active thread');
    assert.deepEqual(h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {}), {
      'oc_group:om_root': thread.id,
    });
    await waitFor(() => h.replies().length >= 1, 'first topic answer');
    assert.ok(h.replyBodies().length >= 1);
    assert.ok(h.replyBodies().every(body => body.reply_in_thread === true), 'all topic replies use reply_in_thread');

    const repliesBeforeWeb = h.replies().length;
    await h.manager.startTurn(thread.id, { text: 'web initiated result' });
    await waitFor(() => h.doneCount(thread.id) >= 2, 'web turn completion');
    await waitFor(() => h.replies().length >= repliesBeforeWeb + 1, 'web result mirrored into topic');
    const repliesAfterWeb = h.replies().length;
    assert.ok(repliesAfterWeb >= 2, 'web result gets a Lark answer');
    assert.equal(h.chat.getActiveThreadId(), null);

    (h.chat as any).realtime = 'live';
    assert.equal(h.chat.coveringRecipient({ threadId: thread.id, turnId: null, news: 'waiting', quiet: false }), 'ou_owner');

    const webStart = h.store.listEventsOfType(thread.id, 'turn.started').at(-1)!;
    const webDone = h.store.listEventsOfType(thread.id, 'turn.done').at(-1)!;
    (h.manager as any).emitThreadEvent(thread.id, webStart.turnId, 'turn.done', { ...webDone.data });
    await pause(250);
    assert.equal(h.replies().length, repliesAfterWeb, 'replayed web result is not mirrored twice');
  } finally {
    await h.close();
  }
});

test('topic-group card links stay strictly unsigned while owner DM links receive ct1 tickets', async () => {
  const secret = 'topic-vs-dm-card-signing-secret';
  const h = await setup(
    { topicChats: [{ chatId: 'oc_group' }] },
    { signOwnerUrl: createOwnerCardUrlSigner(secret) },
  );
  try {
    h.store.saveHubSetting('push', { baseUrl: 'https://example.invalid' });

    await h.receiveGroup(groupEvent('om_signed_topic_msg', '话题里的任务', { root_id: 'om_signed_topic_root' }));
    await waitFor(() => h.store.listThreads().length === 1, 'topic thread');
    const groupThread = h.store.listThreads()[0];
    await waitFor(() => h.doneCount(groupThread.id) >= 1, 'topic turn completion');
    await waitFor(
      () => h.calls().some(call => call.input.includes(`https://example.invalid/#/thread/${groupThread.id}`)),
      'an unsigned topic thread link',
    );
    const groupTraffic = h.calls().map(call => call.input).join('\n');
    assert.match(groupTraffic, new RegExp(`https://example\\.invalid/#/thread/${groupThread.id}`));
    assert.doesNotMatch(groupTraffic, /auth=ct1\./, 'owner topic-group cards never receive temporary tickets');

    const groupCallCount = h.calls().length;
    await h.receiveDm(dmEvent('om_signed_owner_dm', '私聊里的任务'));
    await waitFor(() => h.store.listThreads().length === 2, 'owner DM thread');
    const dmThread = h.store.listThreads().find(thread => thread.id !== groupThread.id)!;
    await waitFor(() => h.doneCount(dmThread.id) >= 1, 'owner DM turn completion');
    await waitFor(
      () => h.calls().slice(groupCallCount).some(call => call.input.includes('auth=ct1.')),
      'a signed owner DM thread link',
    );
    const dmTraffic = h.calls().slice(groupCallCount).map(call => call.input).join('\n');
    assert.match(dmTraffic, new RegExp(`https://example\\.invalid/#/thread/${dmThread.id}\\?auth=ct1\\.`));
  } finally {
    await h.close();
  }
});

test('owner /topics and /topics off mutate only the current group enrollment and send one confirmation', async () => {
  const h = await setup();
  try {
    await h.receiveGroup(groupEvent('om_topics_on', '/topics'));
    await waitFor(() => h.replies().length === 1, 'opt-in confirmation');
    assert.deepEqual(h.chat.getSettings().topicChats, [{ chatId: 'oc_group' }]);

    await h.receiveGroup(groupEvent('om_topics_off', '/topics off'));
    await waitFor(() => h.replies().length === 2, 'opt-out confirmation');
    assert.deepEqual(h.chat.getSettings().topicChats, []);
    assert.equal(h.store.listThreads().length, 0);
    assert.equal(h.chat.getActiveThreadId(), null);
  } finally {
    await h.close();
  }
});

function clickUseThread(chat: FeishuChat, cardMessageId: string, threadId: string, eventId: string): void {
  const action = cardActionOf({
    type: 'card.action.trigger',
    event_id: eventId,
    operator_id: 'ou_owner',
    message_id: cardMessageId,
    chat_id: 'oc_group',
    chat_type: 'group',
    token: `tok_${eventId}`,
    action_tag: 'button',
    action_value: JSON.stringify({ a: 'use_thread', tid: threadId }),
  });
  assert.ok(action);
  (chat as any).handleCardAction(action);
}

test('use_thread on an unbound-topic /list card binds the remembered topic context in the same process', async () => {
  const h = await setup({ topicChats: [{ chatId: 'oc_group' }] });
  try {
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '列表中可选的会话' });
    await h.receiveGroup(groupEvent('om_list_bind_cmd', '/list', { root_id: 'om_bind_root' }));
    assert.equal(h.replies().length, 1);
    const listCardId = h.sentMessageIdOfReply(h.replies()[0]);
    assert.equal(h.store.feishuThreadOf(listCardId), null, 'the unbound topic list card has no thread link');

    clickUseThread(h.chat, listCardId, thread.id, 'ev_list_bind');
    await waitFor(() => h.cardUpdates().length === 1, 'topic switch card update');
    const updateInput = h.cardUpdates()[0].input;
    assert.match(updateInput, /已切换当前话题的会话/);
    assert.doesNotMatch(updateInput, /没能确认当前话题/);
    assert.equal(h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {})['oc_group:om_bind_root'], thread.id);
    const meta = h.store.hubSetting<Record<string, { rootMessageId: string }>>('feishu.topicThreadMeta', {});
    assert.equal(meta['oc_group:om_bind_root']?.rootMessageId, 'om_bind_root');
    assert.equal(h.chat.getActiveThreadId(), null);
  } finally {
    await h.close();
  }
});

test('use_thread without recoverable topic context asks for /use instead of falsely reporting a switch', async () => {
  const h = await setup({ topicChats: [{ chatId: 'oc_group' }] });
  try {
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '无法自动定位的会话' });
    await h.receiveGroup(groupEvent('om_list_lost_cmd', '/list', { root_id: 'om_lost_root' }));
    const listCardId = h.sentMessageIdOfReply(h.replies()[0]);
    // Simulate a daemon restart: the bounded in-memory card destination is gone, and an unbound
    // topic list card has no feishu_links row from which to reconstruct it.
    (h.chat as any).topicCardContexts.clear();

    clickUseThread(h.chat, listCardId, thread.id, 'ev_list_lost');
    await waitFor(() => h.cardUpdates().length === 1, 'unresolved-topic notice');
    const updateInput = h.cardUpdates()[0].input;
    assert.match(updateInput, /没能确认当前话题/);
    assert.match(updateInput, /\/use <会话ID>/);
    assert.doesNotMatch(updateInput, /已切换当前话题的会话/);
    assert.deepEqual(h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {}), {});
    assert.equal(h.chat.getActiveThreadId(), null);
  } finally {
    await h.close();
  }
});

test('prepareReplyContext never turns a DM target into a topic reply and preserves its DM chat link', async () => {
  const h = await setup({ topicChats: [{ chatId: 'oc_group' }] });
  try {
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '同时有 DM 与话题历史' });
    new TopicThreadStore(h.store).set({
      chatId: 'oc_group', topicKey: 'om_topic_root', threadId: thread.id,
      rootMessageId: 'om_topic_root', inThread: true,
    });
    h.store.feishuLink('om_dm_target', 'oc_private', thread.id, 'ou_owner');

    (h.chat as any).prepareReplyContext('om_dm_target', thread.id);
    assert.equal((h.chat as any).groupReplyContext.has('om_dm_target'), false);

    const rendered = buildNoticeCard({ title: 'DM 路由检查', body: '应保持私信回复', level: 'info' });
    const sent = await (h.chat as any).replyCard('om_dm_target', rendered, 'dm-route-check', thread.id, 'DM 路由检查');
    assert.ok(sent);
    const dmReply = h.replies().find(call => call.args[4] === '/open-apis/im/v1/messages/om_dm_target/reply')!;
    assert.equal(JSON.parse(dmReply.input).reply_in_thread, undefined);
    const row = h.store.db.prepare('SELECT chat_id FROM feishu_links WHERE message_id = ?').get(sent) as { chat_id: string };
    assert.equal(row.chat_id, 'oc_private');

    h.store.feishuLink('om_group_target', 'oc_group', thread.id, 'ou_owner');
    (h.chat as any).prepareReplyContext('om_group_target', thread.id);
    assert.equal((h.chat as any).groupReplyContext.get('om_group_target'), 'oc_group');
    (h.chat as any).prepareReplyContext('om_topic_root', thread.id);
    assert.equal((h.chat as any).groupReplyContext.get('om_topic_root'), 'oc_group');
  } finally {
    await h.close();
  }
});

test('quick trigger in an existing topic preserves the main topic binding while its reply chain stays isolated', async () => {
  const h = await setup({
    quickTriggers: { enabled: true, phrases: ['我看看'] },
    topicChats: [{ chatId: 'oc_group' }],
  });
  try {
    const old = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '原话题主会话' });
    const topics = new TopicThreadStore(h.store);
    topics.set({
      chatId: 'oc_group', topicKey: 'om_existing_root', threadId: old.id,
      rootMessageId: 'om_existing_root', inThread: true,
    });

    await h.receiveGroup(groupEvent('om_quick_existing', '我看看', { root_id: 'om_existing_root' }));
    await waitFor(() => h.store.listThreads().length === 2, 'quick spawned thread in existing topic');
    const fresh = h.store.listThreads().find(thread => thread.id !== old.id)!;
    await waitFor(() => h.doneCount(fresh.id) >= 1, 'first quick topic turn');
    let raw = h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {});
    assert.equal(raw['oc_group:om_existing_root'], old.id, 'quick trigger must not replace the existing topic binding');

    await h.receiveGroup(groupEvent('om_quick_group_follow', '继续这条快捷会话', {
      root_id: 'om_existing_root', reply_to: 'om_quick_existing',
    }));
    await waitFor(() => h.doneCount(fresh.id) >= 2, 'quick-chain follow-up');
    assert.equal(h.startedTexts(fresh.id)[1], '继续这条快捷会话');
    raw = h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {});
    assert.equal(raw['oc_group:om_existing_root'], old.id, 'quick-chain follow-up also preserves the main binding');

    await h.receiveGroup(groupEvent('om_quick_new_topic', '我看看'));
    await waitFor(() => h.store.listThreads().length === 3, 'quick spawn in a new topic root');
    const newest = h.store.listThreads().find(thread => thread.id !== old.id && thread.id !== fresh.id)!;
    await waitFor(() => h.doneCount(newest.id) >= 1, 'new-topic quick turn');
    raw = h.store.hubSetting<Record<string, string>>('feishu.topicThreads', {});
    assert.equal(raw['oc_group:om_existing_root'], old.id);
    assert.equal(raw['oc_group:om_quick_new_topic'], newest.id, 'an unbound new topic still binds its quick-spawned thread');
    assert.equal(h.chat.getActiveThreadId(), null);
  } finally {
    await h.close();
  }
});
