import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { appendFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import type { AddressInfo } from 'node:net';
import { AttachmentStore } from '../src/attachments.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import type { EventType } from '../src/events.js';
import {
  FeishuChat,
  cardActionOf,
  extractImageKey,
  extractPostContent,
  inboundOf,
  parseSlashCommand,
  recalledMessageIdOf,
  sentMessageId,
  type FeishuChatOptions,
} from '../src/feishu-chat.js';
import { FEISHU_CARD_MAX_BYTES, cardByteLength, type FeishuCardPayload } from '../src/feishu-chat-cards.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

type Call = { args: string[]; input: string; cwd?: string; pid: number; credentials: string[] };
const pause = (ms = 20) => new Promise<void>(resolvePause => setTimeout(resolvePause, ms));
const wait = async (predicate: () => boolean | Promise<boolean>, label = 'condition', timeoutMs = 8000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await pause();
  }
  throw new Error(`Timed out waiting for ${label}`);
};
const alive = (pid: number) => { try { process.kill(pid, 0); return true; } catch { return false; } };
const flag = (call: Call, name: string) => {
  const idx = call.args.indexOf(name);
  return idx >= 0 ? call.args[idx + 1] : undefined;
};
const event = (id: string, content = 'hello', extra: Record<string, unknown> = {}) => ({
  message_id: id,
  chat_id: 'oc_private',
  chat_type: 'p2p',
  sender_id: 'ou_owner',
  sender_type: 'user',
  message_type: 'text',
  content,
  ...extra,
});
const cardAction = (
  messageId: string,
  actionValue: Record<string, unknown>,
  extra: Record<string, unknown> = {},
) => ({
  type: 'card.action.trigger',
  event_id: `ev_${Math.random().toString(36).slice(2, 10)}`,
  operator_id: 'ou_owner',
  message_id: messageId,
  chat_id: 'oc_private',
  token: 'tok_fixture_1',
  action_tag: 'button',
  action_value: JSON.stringify(actionValue),
  ...extra,
});
const idleSetup = { state: 'idle', url: null, reason: null, kind: null };
const createUrl = 'https://example.invalid/authorize?fixture=loopx-workbench';
const loginUrl = 'https://example.invalid/authorize?fixture=login';

function parseCard(call: Call): FeishuCardPayload {
  return JSON.parse(call.input) as FeishuCardPayload;
}

function parsePatchCard(call: Call): FeishuCardPayload {
  const body = JSON.parse(call.input) as { content: string };
  return JSON.parse(body.content) as FeishuCardPayload;
}

function parseUpdateCard(call: Call): FeishuCardPayload {
  const body = JSON.parse(call.input) as { token: string; card: FeishuCardPayload };
  return body.card;
}

function cardText(card: FeishuCardPayload): string {
  const out: string[] = [];
  if (card.header?.title?.content) out.push(card.header.title.content);
  if (card.header?.subtitle?.content) out.push(card.header.subtitle.content);
  for (const tag of card.header?.text_tag_list ?? []) out.push(tag.text.content);
  const walk = (els: readonly Record<string, unknown>[]) => {
    for (const el of els) {
      if (el.tag === 'markdown' && typeof el.content === 'string') out.push(el.content);
      if (Array.isArray(el.elements)) walk(el.elements as Record<string, unknown>[]);
      if (Array.isArray(el.columns)) walk(el.columns as Record<string, unknown>[]);
    }
  };
  walk(card.body.elements);
  return out.join('\n');
}

function replyText(call: Call): string {
  if (flag(call, '--msg-type') === 'interactive') return cardText(parseCard(call));
  return call.input;
}

function botMessageIdFor(call: Call): string {
  const key = flag(call, '--idempotency-key') ?? '';
  return `om_${createHash('sha1').update(key).digest('hex').slice(0, 20)}`;
}

async function setup(config: Record<string, unknown> = {}, options: FeishuChatOptions = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-feishu-'));
  const log = join(dir, 'calls.ndjson');
  const configFile = join(dir, 'config.json');
  const script = join(dir, 'events.ndjson');
  writeFileSync(log, '');
  writeFileSync(script, '');
  writeFileSync(configFile, JSON.stringify(config));
  const store = new Store(dir);
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, resolve('test/fixtures/fake-acp.mjs')])]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([dir], join(dir, 'dirs')), new AttachmentStore(dir));
  const chat = new FeishuChat(store, manager, {
    executable: resolve('test/fixtures/fake-lark-feishu.mjs'),
    timeoutMs: 1500,
    retryMs: 20,
    setupTimeoutMs: 3000,
    ...options,
    env: {
      ...process.env,
      FAKE_LARK_LOG: log,
      FAKE_LARK_CONFIG: configFile,
      FAKE_LARK_EVENTS: script,
      LOOPX_WORKBENCH_TOKEN: 'fixture-secret',
      LOOPX_WORKBENCH_TOOLS_KEY: 'fixture-secret',
      LOOCHAT_TOKEN: 'fixture-secret',
      LOOCHAT_TOOLS_KEY: 'fixture-secret',
      LOOCHAT_UNKNOWN: 'fixture-secret',
    },
  });
  const calls = (): Call[] => readFileSync(log, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line));
  const replies = () => calls().filter(call => call.args[3] === '+messages-reply');
  const patches = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'PATCH');
  const cardUpdates = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && call.args[4] === '/open-apis/interactive/v1/card/update');
  const settings = (extra: Record<string, unknown> = {}) => chat.putSettings({ enabled: true, agent: 'claude', cwd: dir, owner: 'ou_owner', ...extra });
  const deliver = (...events: unknown[]) => appendFileSync(script, events.map(row => typeof row === 'string' ? row : JSON.stringify(row)).join('\n') + '\n');
  const changeConfig = (extra: Record<string, unknown>) => writeFileSync(configFile, JSON.stringify({ ...JSON.parse(readFileSync(configFile, 'utf8')), ...extra }));
  const emitted = (threadId: string, type: EventType, data: Record<string, unknown> = {}, turnId = 'fixture-turn') => (manager as any).emitThreadEvent(threadId, turnId, type, data);
  const sent = async (count: number) => wait(async () => (await chat.status()).records.filter(row => row.direction === 'out' && row.result === 'sent').length >= count, `${count} sent replies`);
  return {
    dir, store, manager, chat, calls, replies, patches, cardUpdates, settings, deliver, changeConfig, emitted, sent,
    async close() {
      chat.dispose();
      await manager.shutdown();
      await wait(() => calls().every(call => !alive(call.pid)), 'fixture children to exit');
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('inboundOf parses text, post rich text, image, recall, cardAction, and slash commands cleanly', () => {
  const text = '  原样\n第二行\t\n';
  assert.deepEqual(inboundOf(event('om_flat', text, { reply_to: 'om_reply' })), {
    messageId: 'om_flat', chatId: 'oc_private', text, sender: 'ou_owner', parent: 'om_reply',
  });
  const raw = {
    event: {
      sender: { sender_id: { open_id: 'ou_owner' }, sender_type: 'user' },
      message: {
        message_id: 'om_raw', chat_id: 'oc_private', chat_type: 'p2p', message_type: 'text',
        content: JSON.stringify({ text }), parent_id: 'om_parent', root_id: 'om_root',
      },
    },
  };
  assert.deepEqual(inboundOf(raw), { messageId: 'om_raw', chatId: 'oc_private', text, sender: 'ou_owner', parent: 'om_parent' });
  assert.equal(inboundOf(event('om_json', '{"text":"literal JSON from the user"}'))?.text, '{"text":"literal JSON from the user"}');
  assert.equal(inboundOf(event('om_rooted', 'x', { root_id: 'om_root' }))?.parent, 'om_root');

  // Post rich text (raw JSON + pre-rendered) and image messages.
  const rawPost = JSON.stringify({
    zh_cn: {
      title: '排查截图',
      content: [[{ tag: 'text', text: '请看这张图' }, { tag: 'img', image_key: 'img_v3_post1' }]],
    },
  });
  const postInbound = inboundOf(event('om_post', rawPost, { message_type: 'post' }));
  assert.equal(postInbound?.text, '排查截图\n请看这张图');
  assert.deepEqual(postInbound?.images, ['img_v3_post1']);

  assert.deepEqual(extractPostContent('看看这里\n![shot](img_v3_md1)\n谢谢'), {
    text: '看看这里\n\n谢谢',
    imageKeys: ['img_v3_md1'],
    hasUnsupportedMedia: false,
  });
  assert.equal(extractImageKey('{"image_key":"img_v3_abc"}'), 'img_v3_abc');
  assert.equal(extractImageKey('[image: img_v3_xyz]'), 'img_v3_xyz');
  assert.equal(extractImageKey('{"image_key":"../escape"}'), null);

  const imgInbound = inboundOf(event('om_img', '{"image_key":"img_v3_single"}', { message_type: 'image' }));
  assert.deepEqual(imgInbound?.images, ['img_v3_single']);
  assert.equal(imgInbound?.unsupportedType, undefined);

  const audioInbound = inboundOf(event('om_audio', '{"file_key":"file_1"}', { message_type: 'audio' }));
  assert.equal(audioInbound?.unsupportedType, 'audio');

  assert.deepEqual(parseSlashCommand('／NEW  第一行\n  第二行'), { cmd: '/new', rest: '第一行\n  第二行' });
  assert.equal(parseSlashCommand('普通消息'), null);
  assert.equal(recalledMessageIdOf({ type: 'im.message.recalled_v1', message_id: 'om_rec1' }), 'om_rec1');
  assert.equal(recalledMessageIdOf({ header: { event_type: 'im.message.recalled_v1' }, event: { message_id: 'om_rec2' } }), 'om_rec2');

  const act = cardActionOf(cardAction('om_card1', { a: 'approval', id: 'ap1', opt: 'allow' }));
  assert.equal(act?.operatorId, 'ou_owner');
  assert.equal(act?.messageId, 'om_card1');
  assert.equal(act?.actionValue.a, 'approval');

  for (const value of [
    null, [], {}, event('invalid'), event('om_bad', 'x', { sender_id: null }),
    event('om_bad', 'x', { chat_id: null }), event('om_group', 'x', { chat_type: 'group' }),
    event('om_bot', 'x', { sender_type: 'app' }),
  ]) {
    assert.equal(inboundOf(value), null);
  }
});

test('sentMessageId accepts supported envelopes and rejects invalid or over-deep values', () => {
  assert.equal(sentMessageId('{"message_id":"om_direct"}'), 'om_direct');
  assert.equal(sentMessageId('{"data":{"result":{"message_id":"om_nested"}}}'), 'om_nested');
  for (const value of [
    'broken', 'null', '[]', '{"data":{"message_id":"not-a-message"}}',
    '{"data":{"id":"om_other"}}', '{"a":{"b":{"c":{"d":{"e":{"message_id":"om_deep"}}}}}}',
  ]) {
    assert.equal(sentMessageId(value), null);
  }
});

test('continuous conversation routes direct messages to active thread, preserves formatting, and quote-reply switches back', async () => {
  const h = await setup();
  try {
    h.settings();
    const text = '  第一行\n    第二行\n\t第三行  \n';
    const normalized = '第一行\n    第二行\n\t第三行';
    h.deliver(event('om_first', text));
    await h.sent(1);
    const thread1 = h.store.listThreads()[0];
    assert.equal(h.store.listThreads().length, 1);
    assert.equal(h.chat.getActiveThreadId(), thread1.id);
    assert.equal(h.store.listEventsOfType(thread1.id, 'turn.started')[0].data.text, normalized);

    const first = h.replies()[0];
    assert.equal(flag(first, '--message-id'), 'om_first');
    assert.equal(flag(first, '--msg-type'), 'interactive');
    assert.equal(flag(first, '--as'), 'bot');
    assert.match(flag(first, '--idempotency-key')!, /^[a-f0-9]{40}$/);
    assert.equal(parseCard(first).header?.template, 'green');
    assert.ok(replyText(first).includes(`echo:${normalized}`));
    assert.ok(!replyText(first).includes('thinking'));
    assert.ok(!replyText(first).includes('a.txt'));

    const botId1 = botMessageIdFor(first);
    assert.equal(h.store.feishuThreadOf(botId1), thread1.id);

    // Direct message without quote automatically continues thread1!
    const followup = '{"text":"继续这件事"}';
    h.deliver(event('om_followup', followup));
    await h.sent(2);
    assert.equal(h.store.listThreads().length, 1);
    assert.deepEqual(h.store.listEventsOfType(thread1.id, 'turn.started').map(row => row.data.text), [normalized, followup]);
    assert.ok(replyText(h.replies()[1]).includes(`echo:${followup}`));

    // `/new <首句>` opens a brand-new thread and binds it as active.
    h.deliver(event('om_new', '/new 另外一件事'));
    await h.sent(3);
    assert.equal(h.store.listThreads().length, 2);
    const thread2 = h.store.listThreads().find(t => t.id !== thread1.id)!;
    assert.equal(h.chat.getActiveThreadId(), thread2.id);
    assert.equal(h.store.listEventsOfType(thread2.id, 'turn.started')[0].data.text, '另外一件事');

    // Quoting a message from thread1 routes back to thread1 AND updates active thread to thread1.
    h.deliver(event('om_back_quote', '回到第一个话题', { reply_to: botId1 }));
    await h.sent(4);
    assert.equal(h.chat.getActiveThreadId(), thread1.id);
    assert.equal(h.store.listEventsOfType(thread1.id, 'turn.started').at(-1)?.data.text, '回到第一个话题');

    // Next unquoted message now stays in thread1.
    h.deliver(event('om_stay_t1', '继续话题一'));
    await h.sent(5);
    assert.equal(h.store.listEventsOfType(thread1.id, 'turn.started').at(-1)?.data.text, '继续话题一');

    // Matches web normalization on the same input text.
    const webThread = await h.manager.createThread({ agent: 'claude', cwd: h.dir });
    const server = createHttpServer({ manager: h.manager, token: 'web-fixture', version: 'test', webDir: null });
    await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
    try {
      const response = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/threads/${webThread.id}/turns`, {
        method: 'POST',
        headers: { Authorization: 'Bearer web-fixture', 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      assert.equal(response.status, 202);
      await wait(() => h.store.listEventsOfType(webThread.id, 'turn.done').length === 1, 'same text sent through the web API');
      assert.equal(h.store.listEventsOfType(webThread.id, 'turn.started')[0].data.text, h.store.listEventsOfType(thread1.id, 'turn.started')[0].data.text);
    } finally {
      await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    }

    assert.ok(h.calls().every(call => call.args[0] === '--profile' && call.args[1] === 'loopx-workbench' && call.credentials.length === 0));
    assert.ok(h.calls().some(call => call.args.slice(2, 5).join(' ') === 'im reactions create'));
  } finally {
    await h.close();
  }
});

test('slash commands (/new, /list, /use, /status, /help, /stop) control sessions without leaking to the model', async () => {
  const h = await setup();
  try {
    h.settings();
    // /help
    h.deliver(event('om_help', '/help'));
    await h.sent(1);
    assert.match(replyText(h.replies()[0]), /\/new/);
    assert.match(replyText(h.replies()[0]), /\/use/);
    assert.equal(h.store.listThreads().length, 0);

    // Create thread A, then bare /new clears active binding, next plain message creates thread B.
    h.deliver(event('om_a', '话题A'));
    await h.sent(2);
    const threadA = h.store.listThreads()[0];
    assert.equal(h.chat.getActiveThreadId(), threadA.id);

    h.deliver(event('om_new_bare', '/new'));
    await h.sent(3);
    assert.equal(h.chat.getActiveThreadId(), null);
    assert.match(replyText(h.replies()[2]), /新对话/);

    h.deliver(event('om_b', '话题B'));
    await h.sent(4);
    assert.equal(h.store.listThreads().length, 2);
    const threadB = h.store.listThreads().find(t => t.id !== threadA.id)!;
    assert.equal(h.chat.getActiveThreadId(), threadB.id);

    // /list shows both threads and marks [当前].
    h.deliver(event('om_list', '/list'));
    await h.sent(5);
    const listText = replyText(h.replies()[4]);
    assert.match(listText, /话题A/);
    assert.match(listText, /话题B/);
    assert.match(listText, /\[当前\]/);

    // /use by index switches to threadA (index 2 since threadB is newest).
    h.deliver(event('om_use_idx', '/use 2'));
    await h.sent(6);
    assert.equal(h.chat.getActiveThreadId(), threadA.id);
    assert.match(replyText(h.replies()[5]), /已切换当前会话/);

    // /use by threadId prefix switches back to threadB.
    h.deliver(event('om_use_prefix', `/use ${threadB.id.slice(0, 8)}`));
    await h.sent(7);
    assert.equal(h.chat.getActiveThreadId(), threadB.id);

    // /status displays active thread title, agent and state.
    h.deliver(event('om_status', '/status'));
    await h.sent(8);
    const statusText = replyText(h.replies()[7]);
    assert.match(statusText, /话题B/);
    assert.match(statusText, /claude/);

    // /stop cancels a running slow turn.
    h.deliver(event('om_slow', 'slow task'));
    await wait(() => h.manager.threadView(threadB.id).status === 'running', 'slow turn running');
    h.deliver(event('om_stop', '/stop'));
    await wait(() => h.manager.threadView(threadB.id).status !== 'running', 'slow turn cancelled');
    await wait(() => h.replies().some(r => flag(r, '--message-id') === 'om_stop'), 'stop command reply');
    const stopReply = h.replies().find(r => flag(r, '--message-id') === 'om_stop')!;
    assert.match(replyText(stopReply), /已停止/);

    // Agent-native slash command like /compact still passes through to the agent.
    h.deliver(event('om_compact', '/compact'));
    await wait(() => h.replies().some(r => flag(r, '--message-id') === 'om_compact'), 'compact reply');
    const compactReply = h.replies().find(r => flag(r, '--message-id') === 'om_compact')!;
    assert.match(replyText(compactReply), /上下文压缩完成/);

    // Archiving the active thread automatically clears binding so next direct message opens a new thread.
    await h.manager.updateThread(threadB.id, { archived: true });
    assert.equal(h.chat.getActiveThreadId(), null);
    h.deliver(event('om_after_archive', '归档后自动开新会话'));
    await wait(() => h.replies().some(r => flag(r, '--message-id') === 'om_after_archive'), 'reply after archive');
    assert.equal(h.store.listThreads().length, 2); // threadA + new threadC (threadB is archived)
    assert.notEqual(h.chat.getActiveThreadId(), threadA.id);
    assert.notEqual(h.chat.getActiveThreadId(), threadB.id);
  } finally {
    await h.close();
  }
});

test('progress card patch failure falls back to posting final answer card without dropping reply', async () => {
  const h = await setup({ patchFail: true }, { progressDelayMs: 60, progressThrottleMs: 120 });
  try {
    h.settings();
    h.deliver(event('om_patch_fail', 'slow task'));
    await wait(() => h.replies().some(r => flag(r, '--message-id') === 'om_patch_fail'), 'initial progress card');
    const thread = h.store.listThreads()[0];
    await h.manager.cancelTurn(thread.id);
    await wait(() => h.replies().filter(r => flag(r, '--message-id') === 'om_patch_fail').length >= 2, 'fallback final reply');
    const finalCall = h.replies().filter(r => flag(r, '--message-id') === 'om_patch_fail').at(-1)!;
    assert.equal(parseCard(finalCall).header?.template, 'grey');
    assert.match(replyText(finalCall), /已停止/);
  } finally {
    await h.close();
  }
});

test('card callback token failure falls back to PATCH message and numbered text answers work for questions', async () => {
  const h = await setup({ cardUpdateFail: true });
  try {
    h.settings();
    h.deliver(event('om_tok_fb', 'approve install'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    const approval = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    const apprReply = h.replies()[0];
    const cardMsgId = botMessageIdFor(apprReply);

    h.deliver(cardAction(cardMsgId, { a: 'approval', id: String(approval.data.approvalId), opt: 'allow' }));
    await h.sent(2);
    // Token update failed -> automatically fell back to PATCH /open-apis/im/v1/messages/<cardMsgId>.
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId}`), 'PATCH fallback after token error');
    const patched = parsePatchCard(h.patches().find(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId}`)!);
    assert.equal(patched.header?.text_tag_list?.[0].text.content, '已批准');

    // Question answered by quoting numbered option "2".
    h.deliver(event('om_q_num', 'plan-question'));
    await h.sent(3);
    const qReply = h.replies().find(r => flag(r, '--message-id') === 'om_q_num')!;
    const qMsgId = botMessageIdFor(qReply);
    h.deliver(event('om_q_num_ans', '2', { reply_to: qMsgId }));
    await h.sent(4);
    const finalQ = h.replies().filter(r => flag(r, '--message-id') === 'om_q_num').at(-1)!;
    assert.ok(replyText(finalQ).includes('先做桌面'));

    // deliverRecoveredAnswer sends a semantic Card 2.0 reply.
    await h.chat.deliverRecoveredAnswer(thread.id, 'om_q_num', 'recover:1', '已恢复回答 contact@example.com');
    const rec = h.replies().at(-1)!;
    assert.equal(flag(rec, '--msg-type'), 'interactive');
    assert.ok(replyText(rec).includes('已恢复回答 [email]'));
  } finally {
    await h.close();
  }
});

test('live progress card throttles in-place updates for slow turns and finalizes into answer card cleanly', async () => {
  const h = await setup({}, { progressDelayMs: 60, progressThrottleMs: 120 });
  try {
    h.settings();
    // 1. Slow turn triggers blue progress card -> throttled PATCH updates -> final green answer card on SAME message_id.
    h.deliver(event('om_long_run', 'slow build'));
    await wait(() => h.replies().some(r => flag(r, '--message-id') === 'om_long_run'), 'initial progress card');
    const progressCall = h.replies().find(r => flag(r, '--message-id') === 'om_long_run')!;
    const progressCard = parseCard(progressCall);
    assert.equal(progressCard.header?.template, 'blue');
    assert.match(progressCard.header?.title.content ?? '', /^正在处理 · /);
    const progressMsgId = botMessageIdFor(progressCall);

    const thread = h.store.listThreads()[0];
    const turnId = h.manager.activeTurnId(thread.id)!;

    // Rapid burst of tool/reasoning/delta events must throttle and never leak private reasoning or tool output.
    h.emitted(thread.id, 'reasoning.delta', { text: 'SECRET_REASONING_TEXT' }, turnId);
    h.emitted(thread.id, 'tool.start', { id: 'tc1', title: '检查依赖', kind: 'read' }, turnId);
    h.emitted(thread.id, 'tool.end', { id: 'tc1', output: 'SECRET_TOOL_OUTPUT' }, turnId);
    h.emitted(thread.id, 'tool.start', { id: 'tc2', title: '运行单测', kind: 'execute' }, turnId);
    await wait(
      () => h.patches().some(p => cardText(parsePatchCard(p)).includes('检查依赖')),
      'throttled in-place progress update carrying tool steps',
    );
    // Burst of 4 events inside one throttle window collapses into at most 2 patches.
    assert.ok(h.patches().length <= 2, `expected throttled patches, got ${h.patches().length}`);
    const progressPatch = parsePatchCard(h.patches().at(-1)!);
    assert.equal(progressPatch.header?.template, 'blue');
    assert.ok(cardText(progressPatch).includes('检查依赖'));
    assert.ok(cardText(progressPatch).includes('运行单测'));
    assert.ok(!cardText(progressPatch).includes('SECRET_REASONING_TEXT'));
    assert.ok(!cardText(progressPatch).includes('SECRET_TOOL_OUTPUT'));
    // Still only ONE reply message sent for om_long_run (no duplicate chat spam).
    assert.equal(h.replies().filter(r => flag(r, '--message-id') === 'om_long_run').length, 1);

    // Finish turn: same progressMsgId is updated in place into the final card (cancelled when stopped).
    await h.manager.cancelTurn(thread.id);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${progressMsgId}` && parsePatchCard(p).header?.template === 'grey'), 'in-place finalization');
    assert.equal(h.replies().filter(r => flag(r, '--message-id') === 'om_long_run').length, 1);
  } finally {
    await h.close();
  }
});

test('fast turns under progressDelayMs skip progress card and post a single final answer card', async () => {
  const h = await setup({}, { progressDelayMs: 5_000 });
  try {
    h.settings();
    h.deliver(event('om_fast', 'quick ping'));
    await h.sent(1);
    assert.equal(h.replies().length, 1);
    assert.equal(h.patches().length, 0);
    assert.equal(parseCard(h.replies()[0]).header?.template, 'green');
    assert.ok(replyText(h.replies()[0]).includes('echo:quick ping'));
  } finally {
    await h.close();
  }
});

test('approval card supports 1-click callback (with non-owner rejection and double-click idempotency) and text fallback', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_appr_cb', 'approve install'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    const approvalEv = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    const approvalId = String(approvalEv.data.approvalId);
    const apprReply = h.replies()[0];
    const apprCard = parseCard(apprReply);
    assert.equal(apprCard.header?.template, 'orange');
    assert.ok(cardText(apprCard).includes('npm install lodash'));
    const cardMsgId = botMessageIdFor(apprReply);

    // Non-owner button click MUST be rejected without resolving approval.
    h.deliver(cardAction(cardMsgId, { a: 'approval', id: approvalId, opt: 'allow' }, { operator_id: 'ou_stranger' }));
    await wait(async () => (await h.chat.status()).records.some(r => r.reason === 'not_owner'), 'non-owner callback rejected');
    assert.equal(h.manager.listPendingApprovals().length, 1);

    // Owner clicks "批准本次" twice rapidly -> resolved once, card updated via callback API, turn completes.
    const click = cardAction(cardMsgId, { a: 'approval', id: approvalId, opt: 'allow' });
    h.deliver(click, { ...click, event_id: 'ev_double_click' });
    await h.sent(2);
    await wait(() => h.cardUpdates().length === 1, 'card updated once via callback token');
    const updatedCard = parseUpdateCard(h.cardUpdates()[0]);
    assert.equal(updatedCard.header?.template, 'green');
    assert.equal(updatedCard.header?.text_tag_list?.[0].text.content, '已批准');
    assert.ok(!JSON.stringify(updatedCard).includes('"type":"callback"'));
    const finalReply = h.replies().find(
      r => flag(r, '--idempotency-key') !== flag(apprReply, '--idempotency-key') && flag(r, '--message-id') === 'om_appr_cb',
    )!;
    assert.ok(replyText(finalReply).includes('approved:allow'));

    // Text fallback: quote an approval card with `/deny` (works even without card callbacks).
    h.deliver(event('om_appr_txt', 'approve lockfile'));
    await h.sent(3);
    const apprReply2 = h.replies().find(r => flag(r, '--message-id') === 'om_appr_txt')!;
    const cardMsgId2 = botMessageIdFor(apprReply2);
    h.deliver(event('om_deny_txt', '/deny', { reply_to: cardMsgId2 }));
    await h.sent(4);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId2}`), 'approval card patched after text deny');
    const settledDeny = parsePatchCard(h.patches().find(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId2}`)!);
    assert.equal(settledDeny.header?.text_tag_list?.[0].text.content, '已拒绝');
    const finalReply2 = h.replies().filter(r => flag(r, '--message-id') === 'om_appr_txt').at(-1)!;
    assert.ok(replyText(finalReply2).includes('approved:reject'));
  } finally {
    await h.close();
  }
});

test('question cards support companion custom-field single-card model via 1-click button, quote text, and form submit', async () => {
  const h = await setup();
  try {
    h.settings();
    // 1. Single question answered by quoting card with custom free text (populates companion customFieldId).
    h.deliver(event('om_q_custom', 'plan-question'));
    await h.sent(1);
    const qReply1 = h.replies()[0];
    const qCard1 = parseCard(qReply1);
    assert.equal(qCard1.header?.template, 'orange');
    assert.ok(cardText(qCard1).includes('优先支持哪一端'));
    assert.ok(qReply1.input.includes('"cf":"question_0_custom"'));
    const qMsgId1 = botMessageIdFor(qReply1);

    h.deliver(event('om_q_custom_ans', '先做飞书端', { reply_to: qMsgId1 }));
    await h.sent(2);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${qMsgId1}`), 'question card settled');
    const finalQ1 = h.replies().filter(r => flag(r, '--message-id') === 'om_q_custom').at(-1)!;
    assert.ok(replyText(finalQ1).includes('question_0_custom'));
    assert.ok(replyText(finalQ1).includes('先做飞书端'));

    // 2. Single question answered by 1-click option button callback.
    h.deliver(event('om_q_btn', 'plan-question'));
    await h.sent(3);
    const thread = h.store.listThreads()[0];
    const inputEv2 = h.store.listEventsOfType(thread.id, 'input.request').at(-1)!;
    const qReply2 = h.replies().find(r => flag(r, '--message-id') === 'om_q_btn')!;
    const qMsgId2 = botMessageIdFor(qReply2);
    h.deliver(cardAction(qMsgId2, { a: 'input_opt', id: String(inputEv2.data.inputId), q: 'question_0', v: '先做桌面' }));
    await h.sent(4);
    const finalQ2 = h.replies().filter(r => flag(r, '--message-id') === 'om_q_btn').at(-1)!;
    assert.ok(replyText(finalQ2).includes('先做桌面'));

    // 3. Multi-question card answered via Card 2.0 form submission (mixing enum + companion custom field).
    h.deliver(event('om_q_form', 'form-steps'));
    await h.sent(5);
    const inputEv3 = h.store.listEventsOfType(thread.id, 'input.request').at(-1)!;
    const qReply3 = h.replies().find(r => flag(r, '--message-id') === 'om_q_form')!;
    const qMsgId3 = botMessageIdFor(qReply3);
    h.deliver(cardAction(
      qMsgId3,
      { a: 'input_form', id: String(inputEv3.data.inputId) },
      { form_value: JSON.stringify({ q_0: '桌面和手机', c_1: '录屏即可' }) },
    ));
    await h.sent(6);
    const finalQ3 = h.replies().filter(r => flag(r, '--message-id') === 'om_q_form').at(-1)!;
    assert.ok(replyText(finalQ3).includes('桌面和手机'));
    assert.ok(replyText(finalQ3).includes('录屏即可'));
  } finally {
    await h.close();
  }
});

test('resolving an approval or question on the web automatically closes the Feishu card in place', async () => {
  const h = await setup();
  try {
    h.settings();
    // Approval resolved on web -> Feishu card updated to 已在网页端处理.
    h.deliver(event('om_web_appr', 'approve install'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    const approval = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    const apprMsgId = botMessageIdFor(h.replies()[0]);

    assert.equal(h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' }), true);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${apprMsgId}`), 'web approval sync patch');
    const webSettledAppr = parsePatchCard(h.patches().find(p => p.args[4] === `/open-apis/im/v1/messages/${apprMsgId}`)!);
    assert.equal(webSettledAppr.header?.text_tag_list?.[0].text.content, '已在网页端处理');
    assert.ok(!JSON.stringify(webSettledAppr).includes('"type":"callback"'));
    await h.sent(2);

    // Late quote reply to the already-closed card receives a clear notice instead of starting a turn with "1".
    h.deliver(event('om_late_quote', '1', { reply_to: apprMsgId }));
    await h.sent(3);
    const lateReply = h.replies().find(r => flag(r, '--message-id') === 'om_late_quote')!;
    assert.match(replyText(lateReply), /已处理|网页端/);
    assert.equal(h.store.listEventsOfType(thread.id, 'turn.started').length, 1);

    // Question resolved on web -> Feishu card updated to 已在网页端处理.
    h.deliver(event('om_web_q', 'plan-question'));
    await h.sent(4);
    const input = h.store.listEventsOfType(thread.id, 'input.request')[0];
    const qMsgId = botMessageIdFor(h.replies().find(r => flag(r, '--message-id') === 'om_web_q')!);
    assert.equal(h.manager.inputs.answer(String(input.data.inputId), { answers: { question_0: ['桌面和手机'] } }, true), true);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${qMsgId}`), 'web question sync patch');
    const webSettledQ = parsePatchCard(h.patches().find(p => p.args[4] === `/open-apis/im/v1/messages/${qMsgId}`)!);
    assert.equal(webSettledQ.header?.text_tag_list?.[0].text.content, '已在网页端处理');
    await h.sent(5);
  } finally {
    await h.close();
  }
});

test('interactive card rejection automatically falls back to masked Markdown; 230028 sends content-free card', async () => {
  const h = await setup({ cardReject: true });
  try {
    h.settings();
    h.deliver(event('om_fb', 'contact ops@example.com'));
    await h.sent(1);
    const allReplies = h.replies();
    assert.equal(allReplies.length, 2);
    assert.equal(flag(allReplies[0], '--msg-type'), 'interactive');
    assert.equal(flag(allReplies[1], '--markdown'), '-');
    assert.ok(allReplies[1].input.includes('echo:contact [email]'));
    assert.ok(!allReplies[1].input.includes('ops@example.com'));
  } finally {
    await h.close();
  }

  const s = await setup({ sensitiveReject: true });
  try {
    s.settings();
    s.store.saveHubSetting('push', { baseUrl: 'https://example.invalid' });
    s.deliver(event('om_230028', 'check secret'));
    await s.sent(1);
    const last = s.replies().at(-1)!;
    assert.equal(flag(last, '--msg-type'), 'interactive');
    assert.match(replyText(last), /受限提示/);
    assert.ok(last.input.includes('https://example.invalid/#/thread/'));
  } finally {
    await s.close();
  }
});

test('rich-text post and image inbound messages download images and preserve strict per-sender serial order', async () => {
  const h = await setup({ downloadDelays: { img_v3_slow: 220 } });
  try {
    h.settings();
    // First message is an image with slow download; second message is fast plain text right behind it.
    h.deliver(
      event('om_img_1', JSON.stringify({ image_key: 'img_v3_slow' }), { message_type: 'image' }),
      event('om_txt_2', '第二条文字'),
    );
    await h.sent(2);
    const thread = h.store.listThreads()[0];
    assert.equal(h.store.listThreads().length, 1);
    const turns = h.store.listEventsOfType(thread.id, 'turn.started');
    assert.equal(turns.length, 2);
    // Strict FIFO order: image turn MUST start before the text message that arrived right behind it!
    assert.equal((turns[0].data.images as unknown[]).length, 1);
    assert.equal(turns[1].data.text, '第二条文字');

    // Agent received the downloaded PNG image on the first turn in strict FIFO order.
    const imgTurnDeltas = h.store.listEventsOfType(thread.id, 'message.delta')
      .filter(e => e.turnId === turns[0].turnId)
      .map(e => String(e.data.text ?? ''))
      .join('');
    assert.ok(imgTurnDeltas.includes('images:1:image/png;'));
    const imgReply = h.replies().find(r => flag(r, '--message-id') === 'om_img_1')!;
    assert.equal(parseCard(imgReply).header?.template, 'green');

    // Rich-text post carrying both text and an embedded image key.
    const postPayload = JSON.stringify({
      zh_cn: {
        title: '报错说明',
        content: [[{ tag: 'text', text: '见下方截图' }, { tag: 'img', image_key: 'img_v3_post' }]],
      },
    });
    h.deliver(event('om_post_img', postPayload, { message_type: 'post' }));
    await h.sent(3);
    const postTurn = h.store.listEventsOfType(thread.id, 'turn.started').at(-1)!;
    assert.equal((postTurn.data.images as unknown[]).length, 1);
    const postTurnDeltas = h.store.listEventsOfType(thread.id, 'message.delta')
      .filter(e => e.turnId === postTurn.turnId)
      .map(e => String(e.data.text ?? ''))
      .join('');
    assert.ok(postTurnDeltas.includes('images:1:image/png;'));
    const postReply = h.replies().find(r => flag(r, '--message-id') === 'om_post_img')!;
    assert.ok(replyText(postReply).includes('报错说明'));
    assert.ok(replyText(postReply).includes('见下方截图'));
  } finally {
    await h.close();
  }
});

test('recalled message cancels a queued turn before it starts', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_hold', 'approve hold'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];

    h.deliver(event('om_to_recall', '不应该被执行'));
    await wait(() => h.manager.threadView(thread.id).queued.length === 1, 'message queued');

    h.deliver({ type: 'im.message.recalled_v1', message_id: 'om_to_recall' });
    await wait(() => h.manager.threadView(thread.id).queued.length === 0, 'queued turn removed by recall');

    const approval = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    assert.equal(h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' }), true);
    await h.sent(2);
    await pause(120);
    assert.deepEqual(h.store.listEventsOfType(thread.id, 'turn.started').map(e => e.data.text), ['approve hold']);
  } finally {
    await h.close();
  }
});

test('unsupported attachment replies with clear hint; group, bot, and stranger messages stay rejected', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(
      event('om_stranger', 'x', { sender_id: 'ou_stranger' }),
      event('om_group', 'x', { chat_type: 'group' }),
      event('om_bot', 'x', { sender_type: 'app' }),
      event('om_audio', '{"file_key":"file_1"}', { message_type: 'audio' }),
      event('om_empty', '  \n'),
    );
    await wait(async () => (await h.chat.status()).dropped === 3, 'rejected private messages to be recorded');
    await h.sent(1);
    const records = (await h.chat.status()).records;
    assert.equal(records.find(row => row.key === 'om_stranger')?.reason, 'not_owner');
    for (const id of ['om_group', 'om_bot']) assert.equal(records.find(row => row.key === id), undefined);
    for (const id of ['om_audio', 'om_empty']) assert.equal(records.find(row => row.key === id)?.reason, 'unsupported');
    assert.equal(h.store.listThreads().length, 0);
    // Clear hint replied for unsupported audio attachment, none for stranger or empty.
    assert.equal(h.replies().length, 1);
    assert.equal(flag(h.replies()[0], '--message-id'), 'om_audio');
    assert.match(replyText(h.replies()[0]), /暂不支持.*语音/);
  } finally {
    await h.close();
  }
});

test('first contact without an owner only proposes pendingOwner; explicit binding enables later messages', async () => {
  const h = await setup();
  try {
    h.settings({ owner: '' });
    h.deliver(event('om_unbound'));
    await wait(async () => (await h.chat.status()).pendingOwner === 'ou_owner', 'pending owner');
    assert.equal(h.chat.getSettings().owner, '');
    assert.equal(h.store.listThreads().length, 0);
    assert.equal((await h.chat.status()).records.find(r => r.direction === 'in')?.reason, 'owner_missing');
    await h.sent(1);
    assert.equal(flag(h.replies()[0], '--message-id'), 'om_unbound');
    assert.match(h.replies()[0].input, /绑定/);
    assert.equal(h.store.listThreads().length, 0);

    h.deliver(event('om_unbound'), event('om_unbound_again'));
    await wait(async () => (await h.chat.status()).records.some(row => row.key === 'om_unbound_again'), 'second unbound contact');
    assert.equal(h.replies().length, 1);
    assert.equal(h.store.listThreads().length, 0);

    h.chat.putSettings({ owner: 'ou_owner' });
    assert.equal((await h.chat.status()).pendingOwner, null);
    h.deliver(event('om_unbound'), event('om_bound'));
    await h.sent(2);
    assert.equal(h.store.listThreads().length, 1);
    assert.equal(flag(h.replies()[1], '--message-id'), 'om_bound');
  } finally {
    await h.close();
  }
});

test('duplicate message IDs stay claimed after reopening the store', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_duplicate'), event('om_duplicate'));
    await h.sent(1);
    h.deliver(event('om_duplicate'));
    await pause(150);
    assert.equal(h.replies().length, 1);
    assert.equal(h.store.listThreads().length, 1);
    assert.equal(h.store.feishuSeen('om_duplicate'), false);
    h.chat.dispose();
    const reopened = new Store(h.dir);
    try {
      assert.equal(reopened.feishuSeen('om_duplicate'), false);
      assert.equal(reopened.feishuThreadOf('om_duplicate'), h.store.listThreads()[0].id);
    } finally {
      reopened.close();
    }
  } finally {
    await h.close();
  }
});

test('busy thread queues each Feishu message and answers each original message once', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_busy', 'approve first'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    h.deliver(event('om_queue1', '  queued one\n', { reply_to: 'om_busy' }), event('om_queue2', 'queued two', { reply_to: 'om_busy' }));
    await wait(() => h.manager.threadView(thread.id).queued.length === 2, 'two queued turns');
    const approval = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    assert.equal(h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' }), true);
    await h.sent(4);
    const finals = h.replies().filter(call => parseCard(call).header?.template === 'green');
    assert.deepEqual(finals.map(call => flag(call, '--message-id')).sort(), ['om_busy', 'om_queue1', 'om_queue2']);
    assert.ok(replyText(finals.find(call => flag(call, '--message-id') === 'om_busy')!).includes('approved:allow'));
    assert.ok(replyText(finals.find(call => flag(call, '--message-id') === 'om_queue1')!).includes('echo:queued one'));
    assert.equal(h.store.listEventsOfType(thread.id, 'turn.started')[1].data.text, 'queued one');
    assert.ok(replyText(finals.find(call => flag(call, '--message-id') === 'om_queue2')!).includes('echo:queued two'));
  } finally {
    await h.close();
  }
});

test('web turn ahead of a queued Feishu message cannot consume its reply target', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_seed'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    await h.manager.startTurn(thread.id, { text: 'approve web' });
    await wait(() => h.store.listEventsOfType(thread.id, 'approval.request').length === 1, 'web approval');
    h.deliver(event('om_after_web', 'after web', { reply_to: 'om_seed' }));
    await wait(() => h.manager.threadView(thread.id).queued.length === 1, 'Feishu turn behind web');
    const approval = h.store.listEventsOfType(thread.id, 'approval.request')[0];
    h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' });
    await h.sent(2);
    await wait(() => h.manager.getThread(thread.id).status !== 'running' && h.manager.threadView(thread.id).queued.length === 0);
    assert.equal(h.replies().length, 2);
    assert.ok(replyText(h.replies()[1]).includes('echo:after web'));
    assert.equal(flag(h.replies()[1], '--message-id'), 'om_after_web');
  } finally {
    await h.close();
  }
});

test('failed turns send an error card; repeated approval requests for the same approvalId only notify once', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_failure', 'flaky'));
    await h.sent(1);
    assert.equal(parseCard(h.replies()[0]).header?.template, 'red');
    assert.match(replyText(h.replies()[0]), /这一轮没跑完/);
    assert.equal(flag(h.replies()[0], '--message-id'), 'om_failure');

    h.deliver(event('om_approval', '/new approve'));
    await h.sent(2);
    const threadId = h.store.feishuThreadOf('om_approval')!;
    const approval = h.store.listEventsOfType(threadId, 'approval.request')[0];
    h.emitted(threadId, 'approval.request', { ...approval.data, title: 'duplicate title must not resend' }, approval.turnId!);
    await pause(150);
    const waiting = h.replies().filter(call => parseCard(call).header?.template === 'orange');
    assert.equal(waiting.length, 1);
    assert.ok(!replyText(waiting[0]).includes('duplicate title must not resend'));
  } finally {
    await h.close();
  }
});

for (const echoWeb of [false, true]) {
  test(`web answers in linked threads obey echoWeb=${echoWeb}`, async () => {
    const h = await setup();
    try {
      h.settings({ echoWeb });
      h.deliver(event('om_linked'));
      await h.sent(1);
      const thread = h.store.listThreads()[0];
      await h.manager.startTurn(thread.id, { text: 'from web' });
      await wait(() => h.store.listEventsOfType(thread.id, 'turn.done').length === 2, 'web turn to finish');
      if (echoWeb) {
        await h.sent(2);
        assert.ok(replyText(h.replies()[1]).includes('echo:from web'));
      } else {
        await pause(100);
        assert.equal(h.replies().length, 1);
      }
      const unrelated = await h.manager.createThread({ agent: 'claude', cwd: h.dir });
      await h.manager.startTurn(unrelated.id, { text: 'unrelated' });
      await wait(() => h.store.listEventsOfType(unrelated.id, 'turn.done').length === 1);
      await pause(100);
      assert.equal(h.replies().length, echoWeb ? 2 : 1);
    } finally {
      await h.close();
    }
  });
}

test('long answers stay within 28 KB card budget with a link, while reasoning and tool output stay private', async () => {
  const h = await setup();
  try {
    h.settings({ echoWeb: true });
    h.store.saveHubSetting('push', { baseUrl: 'https://example.invalid' });
    h.deliver(event('om_long'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    h.emitted(thread.id, 'turn.started', { text: 'long answer' });
    h.emitted(thread.id, 'reasoning.delta', { text: 'private reasoning' });
    h.emitted(thread.id, 'tool.end', { output: 'private tool output' });
    h.emitted(thread.id, 'message.delta', { messageId: 'long-answer', role: 'assistant', text: '字'.repeat(20_100) });
    h.emitted(thread.id, 'turn.done');
    await h.sent(2);
    const rawCard = h.replies()[1];
    const parsed = parseCard(rawCard);
    assert.ok(cardByteLength(parsed) <= FEISHU_CARD_MAX_BYTES);
    assert.ok(rawCard.input.includes(`https://example.invalid/#/thread/${thread.id}`));
    assert.ok(!rawCard.input.includes('private'));
  } finally {
    await h.close();
  }
});

for (const mode of ['replyFail', 'replyTimeout']) {
  test(`${mode} retries twice with a stable key and records a sanitized failure`, async () => {
    const h = await setup({ [mode]: true }, { timeoutMs: mode === 'replyTimeout' ? 250 : 1000 });
    try {
      h.settings();
      h.deliver(event('om_retry'));
      await wait(() => h.replies().length === 3, 'three attempts');
      await wait(() => h.replies().every(call => !alive(call.pid)), 'reply processes to exit');
      const records = (await h.chat.status()).records.filter(row => row.direction === 'out');
      assert.equal(records.length, 1);
      assert.equal(records[0].result, 'failed');
      assert.equal(records[0].reason, mode === 'replyTimeout' ? 'timeout' : 'cli_failed');
      assert.equal(new Set(h.replies().map(call => flag(call, '--idempotency-key'))).size, 1);
      assert.ok(h.replies().every(call => replyText(call).includes('echo:hello') && flag(call, '--message-id') === 'om_retry'));
    } finally {
      await h.close();
    }
  });
}

test('a transient reply failure succeeds on the third attempt with one record', async () => {
  const h = await setup({ replyFailures: 2 });
  try {
    h.settings();
    h.deliver(event('om_transient'));
    await h.sent(1);
    assert.equal(h.replies().length, 3);
    assert.equal(new Set(h.replies().map(call => flag(call, '--idempotency-key'))).size, 1);
    const records = (await h.chat.status()).records.filter(row => row.direction === 'out');
    assert.equal(records.length, 1);
    assert.equal(records[0].reason, null);
  } finally {
    await h.close();
  }
});

test('unsupported card.action.trigger consumer does not degrade primary message realtime status', async () => {
  const h = await setup({ cardConsumerUnsupported: true });
  try {
    h.settings();
    await wait(async () => (await h.chat.status()).realtime === 'live', 'live status despite unsupported card consumer');
    h.deliver(event('om_still_works', 'hello without card callbacks'));
    await h.sent(1);
    assert.equal((await h.chat.status()).realtime, 'live');
    assert.ok(replyText(h.replies()[0]).includes('echo:hello without card callbacks'));
  } finally {
    await h.close();
  }
});

for (const mode of ['console-off', 'busy-elsewhere', 'unavailable'] as const) {
  test(`event connection reports ${mode} without handling messages`, async () => {
    const h = await setup({ mode }, { retryMs: 60_000 });
    try {
      h.settings();
      h.deliver(event('om_offline'));
      await wait(async () => (await h.chat.status()).realtime === mode, mode);
      assert.equal(h.store.listThreads().length, 0);
      assert.equal(h.replies().length, 0);
      h.chat.putSettings({ enabled: false });
      assert.equal((await h.chat.status()).realtime, 'off');
    } finally {
      await h.close();
    }
  });
}

test('identity distinguishes missing CLI, unconfigured profile and an unavailable bot', async () => {
  const h = await setup({}, { executable: '/nonexistent/fixture-lark-cli' });
  try {
    const status = await h.chat.status();
    assert.equal(status.cli, false);
    assert.equal(status.reason, 'cli_missing');
  } finally {
    await h.close();
  }
  const j = await setup({ configured: false });
  try {
    let status = await j.chat.status();
    assert.equal(status.cli, true);
    assert.equal(status.configured, false);
    j.changeConfig({ configured: true, ready: false });
    status = await j.chat.status();
    assert.equal(status.configured, true);
    assert.equal(status.botReady, false);
    assert.equal(status.reason, 'bot_not_ready');
  } finally {
    await j.close();
  }
});

test('QR setup returns a URL, adopts the authorized user and refuses replacing a configured bot', async () => {
  const h = await setup({ configured: false, setupWait: true, openId: 'ou_authorized' });
  try {
    assert.deepEqual((await h.chat.status()).setup, idleSetup);
    const waiting = await h.chat.startSetup();
    assert.deepEqual(waiting.setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    await h.chat.startSetup();
    assert.equal(h.calls().filter(call => call.args[0] === 'config').length, 1);
    h.changeConfig({ setupFinish: true });
    await wait(async () => (await h.chat.status()).setup.state === 'done', 'setup completion');
    assert.equal(h.chat.getSettings().owner, 'ou_authorized');
    assert.equal((await h.chat.status()).configured, true);
    assert.deepEqual((await h.chat.status()).setup, { state: 'done', url: null, reason: null, kind: 'create' });
    await assert.rejects(h.chat.startSetup(), (error: any) => error.status === 409);
    assert.ok(h.calls().every(call => call.credentials.length === 0 && (call.args.join(' ') === 'config init --new --name loopx-workbench' || call.args[0] === '--profile' && call.args[1] === 'loopx-workbench')));
  } finally {
    await h.close();
  }
});

test('QR setup cancels, handles failure and preserves an existing owner', async () => {
  const h = await setup({ configured: false, setupWait: true });
  try {
    await h.chat.startSetup();
    const child = h.calls().find(call => call.args[0] === 'config')!;
    assert.ok(alive(child.pid));
    assert.deepEqual((await h.chat.cancelSetup()).setup, idleSetup);
    await wait(() => !alive(child.pid));
    assert.equal((await h.chat.status()).configured, false);
    h.changeConfig({ setupWait: false, setupExit: 1 });
    await h.chat.startSetup();
    await wait(async () => (await h.chat.status()).setup.state === 'failed');
    assert.deepEqual((await h.chat.status()).setup, { state: 'failed', url: null, reason: 'cli_failed', kind: 'create' });
    h.chat.putSettings({ owner: 'ou_existing' });
    h.changeConfig({ setupExit: 0 });
    await h.chat.startSetup();
    await wait(async () => (await h.chat.status()).setup.state === 'done');
    assert.equal(h.chat.getSettings().owner, 'ou_existing');
  } finally {
    await h.close();
  }
});

for (const owner of ['', 'ou_previous']) {
  test(`QR login confirms the user and ${owner ? 'replaces' : 'initializes'} the owner`, async () => {
    const h = await setup({ userAvailable: false, loginWait: true, loginOpenId: 'ou_logged_in' });
    try {
      h.chat.putSettings({ owner, agent: 'claude', cwd: h.dir, echoWeb: true });
      const before = h.chat.getSettings();
      assert.deepEqual((await h.chat.status()).setup, idleSetup);
      const waiting = await h.chat.startLogin();
      assert.deepEqual(waiting.setup, { state: 'waiting', url: loginUrl, reason: null, kind: 'login' });
      assert.equal(h.chat.getSettings().owner, owner);
      assert.deepEqual((await h.chat.startLogin()).setup, waiting.setup);
      assert.deepEqual((await h.chat.startSetup()).setup, waiting.setup);
      const logins = h.calls().filter(call => call.args[3] === 'login');
      assert.equal(logins.length, 1);
      assert.deepEqual(logins[0].args, ['--profile', 'loopx-workbench', 'auth', 'login', '--domain', 'im']);
      assert.ok(alive(logins[0].pid));
      h.changeConfig({ loginFinish: true });
      await wait(async () => (await h.chat.status()).setup.state === 'done', 'login completion');
      assert.deepEqual((await h.chat.status()).setup, { state: 'done', url: null, reason: null, kind: 'login' });
      assert.deepEqual(h.chat.getSettings(), { ...before, owner: 'ou_logged_in' });
      assert.equal(h.store.hubSetting<any>('feishu', {}).owner, 'ou_logged_in');
      assert.ok(h.calls().every(call => call.credentials.length === 0 && call.args[0] === '--profile' && call.args[1] === 'loopx-workbench'));
      await wait(() => !alive(logins[0].pid), 'login child to exit');
    } finally {
      await h.close();
    }
  });
}

test('QR login cancels without changing the owner or user credentials', async () => {
  const h = await setup({ userAvailable: false, loginWait: true });
  try {
    h.chat.putSettings({ owner: 'ou_previous' });
    await h.chat.startLogin();
    const child = h.calls().find(call => call.args[3] === 'login')!;
    assert.ok(alive(child.pid));
    assert.deepEqual((await h.chat.cancelSetup()).setup, idleSetup);
    await wait(() => !alive(child.pid));
    assert.deepEqual((await h.chat.status()).setup, idleSetup);
    assert.equal(h.chat.getSettings().owner, 'ou_previous');
    assert.equal(JSON.parse(readFileSync(join(h.dir, 'config.json'), 'utf8')).userAvailable, false);
  } finally {
    await h.close();
  }
});

for (const config of [{ loginExit: 7 }, { loginNoUser: true }]) {
  test(`QR login failure ${JSON.stringify(config)} keeps the previous owner`, async () => {
    const h = await setup({ userAvailable: false, loginDelayMs: 150, ...config });
    try {
      h.chat.putSettings({ owner: 'ou_previous' });
      await h.chat.startLogin();
      await wait(async () => (await h.chat.status()).setup.state === 'failed', 'failed login');
      assert.deepEqual((await h.chat.status()).setup, { state: 'failed', url: null, reason: 'cli_failed', kind: 'login' });
      assert.equal(h.chat.getSettings().owner, 'ou_previous');
      assert.equal(h.store.listThreads().length, 0);
    } finally {
      await h.close();
    }
  });
}

test('QR login requires a configured bot and an installed CLI', async () => {
  for (const options of [{}, { executable: '/nonexistent/fixture-lark-cli' }]) {
    const h = await setup({ configured: false }, options);
    try {
      await assert.rejects(h.chat.startLogin(), (error: any) => error.status === 409);
      assert.deepEqual((await h.chat.status()).setup, idleSetup);
      assert.equal(h.calls().filter(call => call.args[3] === 'login').length, 0);
    } finally {
      await h.close();
    }
  }
});

test('dispose terminates a waiting QR login without changing the owner', async () => {
  const h = await setup({ userAvailable: false, loginWait: true });
  try {
    await h.chat.startLogin();
    const child = h.calls().find(call => call.args[3] === 'login')!;
    h.chat.dispose();
    await wait(() => !alive(child.pid));
    assert.equal(h.chat.getSettings().owner, '');
  } finally {
    await h.close();
  }
});

test('dispose stops the consumers, setup and in-flight sends and prevents reconnects', async () => {
  const h = await setup({ configured: false, setupWait: true, replyTimeout: true });
  try {
    h.settings();
    assert.deepEqual((await h.chat.startSetup()).setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    await wait(async () => (await h.chat.status()).realtime === 'live');
    h.deliver(event('om_dispose'));
    await wait(() => h.replies().length === 1);
    const pids = h.calls().map(call => call.pid);
    h.chat.dispose();
    await wait(() => pids.every(pid => !alive(pid)), 'all CLI subprocesses to stop');
    const count = h.calls().length;
    await pause(150);
    assert.equal(h.calls().length, count);
    h.deliver(event('om_after_dispose'));
    await pause(100);
    assert.equal(h.store.listThreads().length, 1);
  } finally {
    await h.close();
  }
});

test('HTTP settings/status/setup/login/test routes enforce authentication, validation and response contracts', async () => {
  const h = await setup({ configured: false, setupWait: true, userAvailable: false, loginWait: true, loginOpenId: 'ou_http_login' });
  const server = createHttpServer({ manager: h.manager, feishu: h.chat, token: 'feishu-fixture', version: 'test', webDir: null });
  await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/feishu/`;
  const api = (path: string, method = 'GET', body?: unknown) => fetch(base + path, {
    method,
    headers: { Authorization: 'Bearer feishu-fixture', 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  try {
    assert.equal((await fetch(base + 'settings')).status, 401);
    assert.deepEqual(await (await api('settings')).json(), { enabled: false, agent: '', cwd: '', owner: '', echoWeb: false });
    assert.equal((await fetch(base + 'login', { method: 'POST' })).status, 401);
    assert.equal((await api('login', 'POST')).status, 409);
    for (const body of [{ enabled: 'yes' }, { echoWeb: 1 }, { owner: 'bad-id' }, { agent: 'missing' }, { cwd: 'relative' }, { enabled: true }]) {
      assert.equal((await api('settings', 'PUT', body)).status, 400);
    }
    const saved = await api('settings', 'PUT', { agent: 'claude', cwd: h.dir, owner: 'ou_owner', echoWeb: true });
    assert.equal(saved.status, 200);
    assert.equal((await saved.json()).echoWeb, true);
    assert.equal(h.store.hubSetting<any>('feishu', {}).owner, 'ou_owner');

    const start = await api('setup', 'POST');
    assert.equal(start.status, 200);
    assert.deepEqual((await start.json()).setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    assert.deepEqual((await (await api('login', 'POST')).json()).setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    assert.equal(h.calls().filter(call => call.args[3] === 'login').length, 0);

    const cancel = await api('setup', 'DELETE');
    assert.equal(cancel.status, 200);
    assert.deepEqual((await cancel.json()).setup, idleSetup);
    h.changeConfig({ configured: true });
    assert.equal((await api('setup', 'POST')).status, 409);

    const login = await api('login', 'POST');
    assert.equal(login.status, 200);
    assert.deepEqual((await login.json()).setup, { state: 'waiting', url: loginUrl, reason: null, kind: 'login' });
    assert.equal((await api('login', 'POST')).status, 200);
    assert.equal(h.calls().filter(call => call.args[3] === 'login').length, 1);
    assert.deepEqual((await (await api('setup', 'DELETE')).json()).setup, idleSetup);
    assert.equal((await (await api('settings')).json()).owner, 'ou_owner');

    await api('login', 'POST');
    h.changeConfig({ loginFinish: true });
    await wait(async () => (await (await api('status')).json()).setup.state === 'done', 'HTTP login completion');
    assert.deepEqual((await (await api('status')).json()).setup, { state: 'done', url: null, reason: null, kind: 'login' });
    assert.equal((await (await api('settings')).json()).owner, 'ou_http_login');

    const sent = await api('test', 'POST');
    assert.equal(sent.status, 202);
    assert.equal((await sent.json()).result, 'sent');
    assert.equal((await api('test', 'POST')).status, 202);

    const status = await (await api('status')).json();
    for (const key of ['cli', 'configured', 'botReady', 'reason', 'realtime', 'setup', 'pendingOwner', 'records', 'dropped']) {
      assert.ok(key in status, key);
    }
    assert.equal(status.records.length, 2);
    assert.equal((await (await api('status?summary=true')).json()).records.length, 1);
    const send = h.calls().find(call => call.args[3] === '+messages-send')!;
    assert.equal(flag(send, '--user-id'), 'ou_http_login');
    assert.match(send.input, /飞书对话已连通/);
  } finally {
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    await h.close();
  }
});

test('HTTP login reports 409 when lark-cli is missing', async () => {
  const h = await setup({}, { executable: '/nonexistent/fixture-lark-cli' });
  const server = createHttpServer({ manager: h.manager, feishu: h.chat, token: 'feishu-fixture', version: 'test', webDir: null });
  await new Promise<void>(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
  try {
    const response = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/feishu/login`, {
      method: 'POST',
      headers: { Authorization: 'Bearer feishu-fixture' },
    });
    assert.equal(response.status, 409);
    assert.equal((await response.json()).error, 'lark-cli is not installed');
    assert.deepEqual((await h.chat.status()).setup, idleSetup);
  } finally {
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    await h.close();
  }
});

test('oversized inbound text is rejected instead of being silently truncated', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver('not json', '{broken', event('om_oversized', 'x'.repeat(8001)));
    await wait(async () => (await h.chat.status()).records.some(row => row.key === 'om_oversized'));
    const record = (await h.chat.status()).records.find(row => row.key === 'om_oversized')!;
    assert.equal(record.result, 'dropped');
    assert.equal(record.reason, 'unsupported');
    assert.equal(h.store.listThreads().length, 0);
    assert.equal(h.replies().length, 0);
    h.deliver(event('om_after_bad', 'still connected'));
    await h.sent(1);
    assert.ok(replyText(h.replies()[0]).includes('echo:still connected'));
  } finally {
    await h.close();
  }
});

test('echoWeb skips imported, terminal, control, background and quiet turns', async () => {
  const h = await setup();
  try {
    h.settings({ echoWeb: true });
    h.deliver(event('om_origin'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    for (const [index, origin] of [{ imported: true }, { fromTerminal: true }, { control: true }, { background: true }, { quiet: true }].entries()) {
      const turnId = `excluded-${index}`;
      h.emitted(thread.id, 'turn.started', origin, turnId);
      h.emitted(thread.id, 'message.delta', { text: 'must stay local' }, turnId);
      h.emitted(thread.id, 'turn.done', origin, turnId);
    }
    await pause(150);
    assert.equal(h.replies().length, 1);
  } finally {
    await h.close();
  }
});

test('manual connection test without an owner records owner_missing and never sends', async () => {
  const h = await setup();
  try {
    const result = await h.chat.test();
    assert.equal(result.result, 'failed');
    assert.equal(result.reason, 'owner_missing');
    assert.equal(h.calls().filter(call => call.args[3] === '+messages-send').length, 0);
  } finally {
    await h.close();
  }
});

test('QR setup timeout terminates its process and clears the authorization link', async () => {
  const h = await setup({ configured: false, setupWait: true }, { setupTimeoutMs: 350 });
  try {
    assert.deepEqual((await h.chat.startSetup()).setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    await wait(async () => (await h.chat.status()).setup.state === 'failed', 'setup timeout');
    assert.deepEqual((await h.chat.status()).setup, { state: 'failed', url: null, reason: 'cli_failed', kind: 'create' });
    const child = h.calls().find(call => call.args[0] === 'config')!;
    await wait(() => !alive(child.pid));
    assert.equal((await h.chat.status()).configured, false);
  } finally {
    await h.close();
  }
});
