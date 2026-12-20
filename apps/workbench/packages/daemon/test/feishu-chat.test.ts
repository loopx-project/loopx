import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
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
  eventSchemaNamesQuote,
  extractImageKey,
  extractPostContent,
  inboundOf,
  parseSlashCommand,
  quotedLookupOf,
  quotedMessageIdOf,
  sentMessageId,
  type FeishuChatOptions,
} from '../src/feishu-chat.js';
import { FEISHU_CARD_MAX_BYTES, cardByteLength, type FeishuCardPayload } from '../src/feishu-chat-cards.js';
import { createHttpServer } from '../src/http.js';
import { PushService } from '../src/push.js';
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
// Every outbound message is one `lark-cli api` call whose request body travels on stdin.
type Sent = { to: string; msgType: string; content: string; key: string };
const MESSAGE_PATH_RE = /^\/open-apis\/im\/v1\/messages(?:\/(om_[\w-]+)\/reply)?$/;
/** What a `lark-cli api` call sends, read from the request body the way the Feishu API receives it. */
function sentOf(call: Call): Sent | null {
  const path = call.args[4] ?? '';
  if (call.args[2] !== 'api' || call.args[3] !== 'POST' || !MESSAGE_PATH_RE.test(path)) return null;
  const body = JSON.parse(call.input) as { receive_id?: string; msg_type?: string; content?: string; uuid?: string };
  return { to: MESSAGE_PATH_RE.exec(path)![1] ?? body.receive_id ?? '', msgType: body.msg_type ?? '', content: body.content ?? '', key: body.uuid ?? '' };
}
const to = (call: Call) => sentOf(call)?.to;
const typeOf = (call: Call) => sentOf(call)?.msgType;
const keyOf = (call: Call) => sentOf(call)?.key;
/** The words of a rich-text message, in the shape `lark-cli im +messages-reply --markdown` sends. */
function postText(content: string): string {
  const post = JSON.parse(content) as { zh_cn: { content: Array<Array<{ text?: string }>> } };
  return post.zh_cn.content.flat().map(element => element.text ?? '').join('\n');
}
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
  return JSON.parse(sentOf(call)!.content) as FeishuCardPayload;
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
      if (el.tag === 'table' && Array.isArray(el.rows)) {
        for (const row of el.rows as Array<Record<string, unknown>>) {
          for (const val of Object.values(row)) {
            if (typeof val === 'string' || typeof val === 'number') out.push(String(val));
          }
        }
      }
      if (Array.isArray(el.elements)) walk(el.elements as Record<string, unknown>[]);
      if (Array.isArray(el.columns)) walk(el.columns as Record<string, unknown>[]);
    }
  };
  walk(card.body.elements);
  return out.join('\n');
}

/** The state word a card shows in its header, which is how a person tells what happened to it. */
const tagOf = (card: FeishuCardPayload | undefined): string | undefined => card?.header?.text_tag_list?.[0]?.text.content;

function replyText(call: Call): string {
  const sent = sentOf(call)!;
  if (sent.msgType === 'interactive') return cardText(parseCard(call));
  if (sent.msgType === 'post') return postText(sent.content);
  return (JSON.parse(sent.content) as { text: string }).text;
}

function botMessageIdFor(call: Call): string {
  return `om_${createHash('sha1').update(keyOf(call) ?? '').digest('hex').slice(0, 20)}`;
}

/** The Feishu messages the daemon still holds as waiting for a turn of their own. */
const waitingMessages = (chat: FeishuChat): string[] => {
  const inner = chat as unknown as { awaiting: Map<string, Array<{ id: string }>>; queuedByMessage: Map<string, unknown> };
  return [...[...inner.awaiting.values()].flat().map(m => m.id), ...inner.queuedByMessage.keys()].sort();
};

/** Stands in for a part that fails, the way a closed store would; returns what puts the part back. */
function stub(target: object, name: string, replacement: unknown): () => void {
  const holder = target as Record<string, unknown>;
  const own = Object.prototype.hasOwnProperty.call(holder, name);
  const original = holder[name];
  holder[name] = replacement;
  return () => { if (own) holder[name] = original; else delete holder[name]; };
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
    leaseDir: dir,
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
  const replies = () => calls().filter(call => sentOf(call) !== null);
  const patches = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'PATCH');
  const cardUpdates = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && call.args[4] === '/open-apis/interactive/v1/card/update');
  const lookups = () => calls().filter(call => call.args[2] === 'api' && call.args[3] === 'GET');
  /** Every version of one card the daemon delivered, in order, whichever API path carried it. */
  const cardVersions = (messageId: string): FeishuCardPayload[] => calls().flatMap(call => {
    if (call.args[2] !== 'api' || call.args[3] === 'GET') return [];
    if (call.args[3] === 'PATCH' && call.args[4] === `/open-apis/im/v1/messages/${messageId}`) return [parsePatchCard(call)];
    if (call.args[3] === 'POST' && call.args[4] === '/open-apis/interactive/v1/card/update') return [parseUpdateCard(call)];
    return [];
  });
  const settings = (extra: Record<string, unknown> = {}) => chat.putSettings({ enabled: true, agent: 'claude', cwd: dir, owner: 'ou_owner', ...extra });
  const deliver = (...events: unknown[]) => appendFileSync(script, events.map(row => typeof row === 'string' ? row : JSON.stringify(row)).join('\n') + '\n');
  const changeConfig = (extra: Record<string, unknown>) => writeFileSync(configFile, JSON.stringify({ ...JSON.parse(readFileSync(configFile, 'utf8')), ...extra }));
  const emitted = (threadId: string, type: EventType, data: Record<string, unknown> = {}, turnId = 'fixture-turn') => (manager as any).emitThreadEvent(threadId, turnId, type, data);
  const sent = async (count: number) => wait(async () => (await chat.status()).records.filter(row => row.direction === 'out' && row.result === 'sent').length >= count, `${count} sent replies`);
  return {
    dir, store, manager, chat, calls, replies, patches, cardUpdates, cardVersions, lookups, settings, deliver, changeConfig, emitted, sent,
    async close() {
      chat.dispose();
      await manager.shutdown();
      await wait(() => calls().every(call => !alive(call.pid)), 'fixture children to exit');
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('inboundOf parses text, post rich text, image and cardAction cleanly; quote lookups read either envelope', () => {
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
  // A line without a quote field names no parent: routing must not invent one.
  assert.equal(inboundOf(event('om_plain', 'x'))?.parent, null);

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
  assert.equal(postInbound?.partialUnsupported, undefined);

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

  // The rendered text lark-cli 1.0.65 emits: an image without its key, and attachments inside rich text.
  assert.equal(inboundOf(event('om_img_nokey', '[Image]', { message_type: 'image' }))?.unsupportedType, 'image');
  const mediaPost = inboundOf(event('om_post_media', '看这个录屏\n[Media: file_v3_demo]', { message_type: 'post' }));
  assert.equal(mediaPost?.unsupportedType, undefined);
  assert.equal(mediaPost?.text, '看这个录屏\n[Media: file_v3_demo]');
  assert.equal(mediaPost?.partialUnsupported, '视频或文件');
  assert.equal(inboundOf(event('om_post_file', '<file key="file_v3_a" name="a.zip"/>', { message_type: 'post' }))?.partialUnsupported, '视频或文件');
  for (const rendered of ['[Media]', '[File]', '[Video]', '<video key="file_v3_v"/>', '<audio key="file_v3_a"/>']) {
    assert.equal(extractPostContent(rendered).hasUnsupportedMedia, true, rendered);
  }

  assert.deepEqual(parseSlashCommand('／NEW  第一行\n  第二行'), { cmd: '/new', rest: '第一行\n  第二行' });
  assert.equal(parseSlashCommand('普通消息'), null);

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

test('the quote probe and lookup read what lark-cli prints, and tell "nothing is quoted" from "could not look"', () => {
  const schema = (extra: Record<string, unknown>) => JSON.stringify({ key: 'im.message.receive_v1', resolved_output_schema: { type: 'object', properties: { message_id: { type: 'string' }, ...extra } }, jq_root_path: '.' });
  // 1.0.65 prints no quote field; 1.0.69 adds reply_to and root_id.
  assert.equal(eventSchemaNamesQuote(schema({})), false);
  assert.equal(eventSchemaNamesQuote(schema({ reply_to: { type: 'string' } })), true);
  assert.equal(eventSchemaNamesQuote(schema({ root_id: { type: 'string' } })), true);
  // Text output or an error: unknown, so messages are looked up rather than trusted.
  assert.equal(eventSchemaNamesQuote('Key:         im.message.receive_v1\n\nOutput Schema:\n{\n  "type": "object"'), false);
  assert.equal(eventSchemaNamesQuote('not json'), false);

  const item = (extra: Record<string, unknown>) => JSON.stringify({ ok: true, identity: 'bot', data: { items: [{ message_id: 'om_mine', msg_type: 'text', body: { content: '{"text":"hi"}' }, ...extra }] } });
  assert.equal(quotedMessageIdOf(item({ parent_id: 'om_quoted' })), 'om_quoted');
  assert.equal(quotedMessageIdOf(item({ reply_to: 'om_quoted' })), 'om_quoted');
  // The raw HTTP body, without the CLI envelope, reads the same.
  assert.equal(quotedMessageIdOf(JSON.stringify({ code: 0, msg: 'success', data: { items: [{ message_id: 'om_mine', parent_id: 'om_quoted' }] } })), 'om_quoted');
  for (const output of [item({}), 'not json', '', JSON.stringify({ ok: true, data: { items: [{ message_id: 'om_mine', parent_id: 'not-a-message' }] } })]) {
    assert.equal(quotedMessageIdOf(output), null, output);
  }
  // An answer that names the message and no parent says nothing is quoted. An answer that says nothing
  // about the message leaves the question open: a command may still quote some other conversation.
  assert.deepEqual(quotedLookupOf(item({})), { quoted: null });
  assert.deepEqual(quotedLookupOf(item({ parent_id: '' })), { quoted: null });
  assert.deepEqual(quotedLookupOf(item({ parent_id: 'om_quoted' })), { quoted: 'om_quoted' });
  for (const output of [
    'not json', '',
    JSON.stringify({ ok: true, identity: 'bot', data: { items: [] } }),
    JSON.stringify({ ok: true, identity: 'bot', data: {} }),
    JSON.stringify({ ok: false, identity: 'bot', error: { type: 'api', code: 230002, message: 'message not found or not visible to the bot' } }),
  ]) {
    assert.equal(quotedLookupOf(output), 'unknown', output);
  }
});

test('sentMessageId accepts supported envelopes and rejects invalid or over-deep values', () => {
  assert.equal(sentMessageId('{"message_id":"om_direct"}'), 'om_direct');
  assert.equal(sentMessageId('{"data":{"result":{"message_id":"om_nested"}}}'), 'om_nested');
  // The envelope `lark-cli api` prints around an OpenAPI answer.
  assert.equal(sentMessageId(JSON.stringify({ ok: true, identity: 'bot', data: { message_id: 'om_envelope', chat_id: 'oc_1' } })), 'om_envelope');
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
    assert.equal(to(first), 'om_first');
    assert.equal(typeOf(first), 'interactive');
    assert.equal(flag(first, '--as'), 'bot');
    assert.match(keyOf(first)!, /^[a-f0-9]{40}$/);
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
    // Event lines that name the quoted message are trusted as they are: the CLI is asked once, no message is looked up.
    assert.equal(h.calls().filter(call => call.args.slice(2).join(' ') === 'event schema im.message.receive_v1 --json').length, 1);
    assert.equal(h.lookups().length, 0);
    // Every reply goes through `api`, with its body on stdin: the channel lark-cli 1.0.65 reads.
    for (const reply of h.replies()) {
      assert.equal(reply.args.slice(2, 3).join(' '), 'api');
      assert.equal(flag(reply, '--data'), '-');
      assert.equal(flag(reply, '--as'), 'bot');
      assert.ok(reply.input.length > 0);
    }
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
    await wait(() => h.replies().some(r => to(r) === 'om_stop'), 'stop command reply');
    const stopReply = h.replies().find(r => to(r) === 'om_stop')!;
    assert.match(replyText(stopReply), /已停止/);

    // Agent-native slash command like /compact still passes through to the agent.
    h.deliver(event('om_compact', '/compact'));
    await wait(() => h.replies().some(r => to(r) === 'om_compact'), 'compact reply');
    const compactReply = h.replies().find(r => to(r) === 'om_compact')!;
    assert.match(replyText(compactReply), /上下文压缩完成/);

    // Archiving the active thread automatically clears binding so next direct message opens a new thread.
    await h.manager.updateThread(threadB.id, { archived: true });
    assert.equal(h.chat.getActiveThreadId(), null);
    h.deliver(event('om_after_archive', '归档后自动开新会话'));
    await wait(() => h.replies().some(r => to(r) === 'om_after_archive'), 'reply after archive');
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
    await wait(() => h.replies().some(r => to(r) === 'om_patch_fail'), 'initial progress card');
    const thread = h.store.listThreads()[0];
    await h.manager.cancelTurn(thread.id);
    await wait(() => h.replies().filter(r => to(r) === 'om_patch_fail').length >= 2, 'fallback final reply');
    const finalCall = h.replies().filter(r => to(r) === 'om_patch_fail').at(-1)!;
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
    const qReply = h.replies().find(r => to(r) === 'om_q_num')!;
    const qMsgId = botMessageIdFor(qReply);
    h.deliver(event('om_q_num_ans', '2', { reply_to: qMsgId }));
    await h.sent(4);
    const finalQ = h.replies().filter(r => to(r) === 'om_q_num').at(-1)!;
    assert.ok(replyText(finalQ).includes('先做桌面'));

    // deliverRecoveredAnswer sends a semantic Card 2.0 reply.
    await h.chat.deliverRecoveredAnswer(thread.id, 'om_q_num', 'recover:1', '已恢复回答 contact@example.com');
    const rec = h.replies().at(-1)!;
    assert.equal(typeOf(rec), 'interactive');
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
    await wait(() => h.replies().some(r => to(r) === 'om_long_run'), 'initial progress card');
    const progressCall = h.replies().find(r => to(r) === 'om_long_run')!;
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
    assert.equal(h.replies().filter(r => to(r) === 'om_long_run').length, 1);

    // Finish turn: same progressMsgId is updated in place into the final card (cancelled when stopped).
    await h.manager.cancelTurn(thread.id);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${progressMsgId}` && parsePatchCard(p).header?.template === 'grey'), 'in-place finalization');
    assert.equal(h.replies().filter(r => to(r) === 'om_long_run').length, 1);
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
      r => keyOf(r) !== keyOf(apprReply) && to(r) === 'om_appr_cb',
    )!;
    assert.ok(replyText(finalReply).includes('approved:allow'));

    // Text fallback: quote an approval card with `/deny` (works even without card callbacks).
    h.deliver(event('om_appr_txt', 'approve lockfile'));
    await h.sent(3);
    const apprReply2 = h.replies().find(r => to(r) === 'om_appr_txt')!;
    const cardMsgId2 = botMessageIdFor(apprReply2);
    h.deliver(event('om_deny_txt', '/deny', { reply_to: cardMsgId2 }));
    await h.sent(4);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId2}`), 'approval card patched after text deny');
    const settledDeny = parsePatchCard(h.patches().find(p => p.args[4] === `/open-apis/im/v1/messages/${cardMsgId2}`)!);
    assert.equal(settledDeny.header?.text_tag_list?.[0].text.content, '已拒绝');
    const finalReply2 = h.replies().filter(r => to(r) === 'om_appr_txt').at(-1)!;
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
    assert.ok(sentOf(qReply1)!.content.includes('"cf":"question_0_custom"'));
    const qMsgId1 = botMessageIdFor(qReply1);

    h.deliver(event('om_q_custom_ans', '先做飞书端', { reply_to: qMsgId1 }));
    await h.sent(2);
    await wait(() => h.patches().some(p => p.args[4] === `/open-apis/im/v1/messages/${qMsgId1}`), 'question card settled');
    const finalQ1 = h.replies().filter(r => to(r) === 'om_q_custom').at(-1)!;
    assert.ok(replyText(finalQ1).includes('question_0_custom'));
    assert.ok(replyText(finalQ1).includes('先做飞书端'));

    // 2. Single question answered by 1-click option button callback.
    h.deliver(event('om_q_btn', 'plan-question'));
    await h.sent(3);
    const thread = h.store.listThreads()[0];
    const inputEv2 = h.store.listEventsOfType(thread.id, 'input.request').at(-1)!;
    const qReply2 = h.replies().find(r => to(r) === 'om_q_btn')!;
    const qMsgId2 = botMessageIdFor(qReply2);
    h.deliver(cardAction(qMsgId2, { a: 'input_opt', id: String(inputEv2.data.inputId), q: 'question_0', v: '先做桌面' }));
    await h.sent(4);
    const finalQ2 = h.replies().filter(r => to(r) === 'om_q_btn').at(-1)!;
    assert.ok(replyText(finalQ2).includes('先做桌面'));

    // 3. Multi-question card answered via Card 2.0 form submission (mixing enum + companion custom field).
    h.deliver(event('om_q_form', 'form-steps'));
    await h.sent(5);
    const inputEv3 = h.store.listEventsOfType(thread.id, 'input.request').at(-1)!;
    const qReply3 = h.replies().find(r => to(r) === 'om_q_form')!;
    const qMsgId3 = botMessageIdFor(qReply3);
    h.deliver(cardAction(
      qMsgId3,
      { a: 'input_form', id: String(inputEv3.data.inputId) },
      { form_value: JSON.stringify({ q_0: '桌面和手机', c_1: '录屏即可' }) },
    ));
    await h.sent(6);
    const finalQ3 = h.replies().filter(r => to(r) === 'om_q_form').at(-1)!;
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
    const lateReply = h.replies().find(r => to(r) === 'om_late_quote')!;
    assert.match(replyText(lateReply), /已处理|网页端/);
    assert.equal(h.store.listEventsOfType(thread.id, 'turn.started').length, 1);

    // Question resolved on web -> Feishu card updated to 已在网页端处理.
    h.deliver(event('om_web_q', 'plan-question'));
    await h.sent(4);
    const input = h.store.listEventsOfType(thread.id, 'input.request')[0];
    const qMsgId = botMessageIdFor(h.replies().find(r => to(r) === 'om_web_q')!);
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
    assert.equal(typeOf(allReplies[0]), 'interactive');
    // The fallback is a rich-text message built by the daemon, not a `-` left for a typed flag to read.
    assert.equal(typeOf(allReplies[1]), 'post');
    assert.equal(flag(allReplies[1], '--data'), '-');
    assert.equal(to(allReplies[1]), 'om_fb');
    assert.ok(replyText(allReplies[1]).includes('echo:contact [email]'));
    assert.ok(!allReplies[1].input.includes('ops@example.com'));
    assert.match(keyOf(allReplies[1])!, /^[a-f0-9]{40}$/);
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
    assert.equal(typeOf(last), 'interactive');
    assert.match(replyText(last), /受限提示/);
    assert.ok(sentOf(last)!.content.includes('https://example.invalid/#/thread/'));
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
    const imgReply = h.replies().find(r => to(r) === 'om_img_1')!;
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
    const postReply = h.replies().find(r => to(r) === 'om_post_img')!;
    assert.ok(replyText(postReply).includes('报错说明'));
    assert.ok(replyText(postReply).includes('见下方截图'));
  } finally {
    await h.close();
  }
});

test('CLIs whose receive lines omit the quoted message get it with one lookup before anything routes on it', async () => {
  // lark-cli 1.0.65 prints no reply_to on im.message.receive_v1, so nothing quoted could be told apart from a direct message.
  const h = await setup({ legacyEventSchema: true });
  try {
    h.settings();
    h.deliver(event('om_t1', 'first topic'));
    await h.sent(1);
    const thread1 = h.store.listThreads()[0];
    const answer1 = botMessageIdFor(h.replies()[0]);

    h.deliver(event('om_new', '/new'));
    await h.sent(2);
    h.deliver(event('om_t2', 'second topic'));
    await h.sent(3);
    const thread2 = h.store.listThreads().find(t => t.id !== thread1.id)!;
    assert.equal(h.chat.getActiveThreadId(), thread2.id);
    // Every message was asked about once, as the bot, with nothing on stdin; none of these quotes anything.
    assert.deepEqual(h.lookups().map(call => call.args[4]), [
      '/open-apis/im/v1/messages/om_t1', '/open-apis/im/v1/messages/om_new', '/open-apis/im/v1/messages/om_t2',
    ]);
    assert.equal(flag(h.lookups()[0], '--as'), 'bot');
    assert.equal(flag(h.lookups()[0], '--data'), undefined);

    // The event line still carries no parent: the API says this message quotes the first thread's answer.
    h.changeConfig({ messageParents: { om_back: answer1 } });
    h.deliver(event('om_back', 'back to topic one'));
    await h.sent(4);
    assert.equal(h.chat.getActiveThreadId(), thread1.id);
    assert.equal(h.store.listEventsOfType(thread1.id, 'turn.started').at(-1)?.data.text, 'back to topic one');
    assert.equal(h.store.listEventsOfType(thread2.id, 'turn.started').length, 1);
    assert.equal(h.lookups().at(-1)?.args[4], '/open-apis/im/v1/messages/om_back');

    // An approval card is quoted the same way: `/deny` reaches the approval it names.
    h.deliver(event('om_appr', 'approve install'));
    await h.sent(5);
    const card = h.replies().find(r => to(r) === 'om_appr')!;
    assert.equal(parseCard(card).header?.template, 'orange');
    h.changeConfig({ messageParents: { om_deny: botMessageIdFor(card) } });
    h.deliver(event('om_deny', '/deny'));
    await wait(() => h.cardVersions(botMessageIdFor(card)).some(version => tagOf(version) === '已拒绝'), 'approval card settled by the quoted command');
    assert.equal(h.manager.listPendingApprovals().length, 0);
    await h.sent(6);
    assert.ok(replyText(h.replies().filter(r => to(r) === 'om_appr').at(-1)!).includes('approved:reject'));
  } finally {
    await h.close();
  }
});

for (const mode of ['lookupFail', 'lookupTimeout', 'lookupGarbage']) {
  test(`a quote lookup that fails (${mode}) lets the message go to the active thread, without a failure on record`, async () => {
    const h = await setup({ legacyEventSchema: true, [mode]: true }, mode === 'lookupTimeout' ? { lookupTimeoutMs: 1500 } : {});
    try {
      h.settings();
      h.deliver(event('om_seed', 'first topic'));
      await h.sent(1);
      const thread = h.store.listThreads()[0];
      const answer = botMessageIdFor(h.replies()[0]);
      h.deliver(event('om_new', '/new'));
      await h.sent(2);
      h.deliver(event('om_other', 'other topic'));
      await h.sent(3);
      const other = h.store.listThreads().find(t => t.id !== thread.id)!;

      // The API would name the first thread's answer, if the lookup could answer.
      h.changeConfig({ messageParents: { om_quote: answer } });
      h.deliver(event('om_quote', 'goes to the active thread'));
      await h.sent(4);
      assert.equal(h.store.listEventsOfType(other.id, 'turn.started').at(-1)?.data.text, 'goes to the active thread');
      assert.equal(h.store.listEventsOfType(thread.id, 'turn.started').length, 1);
      assert.equal(h.lookups().length, 4);
      const records = (await h.chat.status()).records;
      assert.equal(records.filter(row => row.result === 'failed').length, 0);
      assert.ok(records.some(row => row.key === 'om_quote' && row.result === 'received'));
      assert.ok(records.every(row => !/230002|message not found/.test(row.reason ?? '')), 'CLI diagnostics stay out of records');

      // What followed is still handled, in order.
      h.deliver(event('om_after', 'still works'));
      await h.sent(5);
      assert.ok(replyText(h.replies().at(-1)!).includes('echo:still works'));
    } finally {
      await h.close();
    }
  });
}

test('a /stop whose quoted conversation cannot be looked up stops nothing, and asks which one to stop', async () => {
  // lark-cli 1.0.65 names no quoted message on the event line. Here the lookup for it times out.
  const h = await setup({ legacyEventSchema: true, lookupTimeout: true }, { lookupTimeoutMs: 1500 });
  try {
    h.settings();
    h.deliver(event('om_a', 'approve hold'));
    await h.sent(1);
    const threadA = h.store.listThreads()[0];
    const cardA = h.replies().find(r => to(r) === 'om_a')!;
    h.deliver(event('om_new', '/new'));
    await h.sent(2);
    h.deliver(event('om_b', 'slow task'));
    await wait(() => h.store.listThreads().length === 2, 'second thread');
    const threadB = h.store.listThreads().find(t => t.id !== threadA.id)!;
    assert.equal(h.chat.getActiveThreadId(), threadB.id);
    await wait(() => h.manager.threadView(threadB.id).status === 'running', 'B running');
    h.deliver(event('om_q', 'queued in B'));
    await wait(() => h.manager.threadView(threadB.id).queued.length === 1, 'one message queued in B');
    const waitingA = () => h.manager.listPendingApprovals().filter(a => a.threadId === threadA.id).length;

    // The owner quotes A's approval card and sends /stop. The lookup that would show that times out:
    // neither conversation is touched, and the reply says so.
    h.deliver(event('om_stop', '/stop'));
    await h.sent(3);
    const ask = parseCard(h.replies().find(r => to(r) === 'om_stop')!);
    assert.equal(ask.header?.title?.content, '没能确认要停止的会话');
    assert.match(cardText(ask), /没有任何会话被停止/);
    assert.ok(JSON.stringify(ask).includes('"a":"stop"'), 'the active conversation can still be stopped, by its own button');
    assert.equal(waitingA(), 1, 'A still waits for its approval');
    assert.equal(h.manager.threadView(threadB.id).status, 'running', 'B keeps running');
    assert.equal(h.manager.threadView(threadB.id).queued.length, 1, 'B keeps its queue');
    assert.ok(!h.replies().some(r => replyText(r).includes('已停止当前轮次')), 'nothing claims a stop');
    assert.equal((await h.chat.status()).records.find(row => row.key === 'om_stop')?.reason, 'quote_target_unknown');

    // The lookup answers again: the same command stops A, the conversation it quotes, and nothing else.
    h.changeConfig({ lookupTimeout: false, messageParents: { om_stop_again: botMessageIdFor(cardA) } });
    h.deliver(event('om_stop_again', '/stop'));
    await h.sent(5);
    assert.equal(waitingA(), 0);
    assert.equal(h.manager.threadView(threadB.id).status, 'running', 'B keeps running');
    assert.equal(h.manager.threadView(threadB.id).queued.length, 1, 'B keeps its queue');
    assert.match(replyText(h.replies().find(r => to(r) === 'om_stop_again')!), /已停止当前轮次/);

    // A /stop that quotes nothing, as the lookup now confirms, stops the active conversation.
    h.deliver(event('om_stop_plain', '/stop'));
    await h.sent(7);
    await wait(() => h.manager.threadView(threadB.id).status !== 'running' && h.manager.threadView(threadB.id).queued.length === 0, 'B stopped');
    const cleared = replyText(h.replies().find(r => to(r) === 'om_stop_plain')!);
    assert.match(cleared, /已停止当前轮次/);
    assert.match(cleared, /「queued in B」/);
  } finally {
    await h.close();
  }
});

for (const source of ['event', 'lookup'] as const) {
  test(`an unmapped quote from the ${source} preserves the active turn, queue and pending input until a stop is confirmed`, async () => {
    const parent = 'om_unmapped';
    const h = await setup(source === 'lookup'
      ? { legacyEventSchema: true, messageParents: { om_stop: parent, om_answer: parent } }
      : {});
    const quote = source === 'event' ? { reply_to: parent } : {};
    try {
      h.settings();
      h.deliver(event('om_question', 'plan-question'));
      await h.sent(1);
      const threadId = h.chat.getActiveThreadId()!;
      const turnId = h.manager.activeTurnId(threadId);
      const inputs = h.manager.inputs.listPending();
      assert.ok(turnId);
      assert.equal(inputs.length, 1);
      assert.equal(inputs[0].turnId, turnId);
      assert.equal(h.store.feishuThreadOf(parent), null);
      h.deliver(event('om_queue', 'follow up later'));
      await wait(() => h.manager.threadView(threadId).queued.length === 1, 'follow-up queued');
      const queue = h.manager.threadView(threadId).queued;
      assert.deepEqual(waitingMessages(h.chat), ['om_queue', 'om_queue']);

      h.deliver(event('om_stop', '/stop', quote));
      await wait(() => h.replies().some(r => to(r) === 'om_stop'), 'stop response');
      const reply = h.replies().find(r => to(r) === 'om_stop')!;
      const card = parseCard(reply);
      assert.equal(card.header?.title?.content, '没能确认要停止的会话');
      const button = card.body.elements.find(el => el.tag === 'button');
      assert.ok(button && Array.isArray(button.behaviors));
      const [callback] = button.behaviors;
      assert.deepEqual(callback.value, { a: 'stop', tid: threadId });

      h.deliver(event('om_answer', '1', quote));
      await wait(() => h.replies().some(r => to(r) === 'om_answer'), 'answer held');
      assert.equal(parseCard(h.replies().find(r => to(r) === 'om_answer')!).header?.title?.content, '没能确认这条回答指向哪里');
      assert.equal(h.manager.activeTurnId(threadId), turnId);
      assert.deepEqual(h.manager.inputs.listPending(), inputs);
      assert.deepEqual(h.manager.threadView(threadId).queued, queue);
      assert.deepEqual(waitingMessages(h.chat), ['om_queue', 'om_queue']);

      h.deliver(cardAction(botMessageIdFor(reply), callback.value));
      await wait(() => h.manager.activeTurnId(threadId) === null, 'confirmed turn stopped');
      await wait(() => waitingMessages(h.chat).length === 0, 'confirmed queue released');
      assert.deepEqual(h.manager.threadView(threadId).queued, []);
      assert.deepEqual(h.manager.inputs.listPending(), []);
    } finally {
      await h.close();
    }
  });
}

test('the conversation named on the stop confirmation stops only when its own button is pressed', async () => {
  // The lookup cannot say whether a message quotes anything, here because the API refuses it.
  const h = await setup({ legacyEventSchema: true, lookupFail: true });
  try {
    h.settings();
    h.deliver(event('om_hold', 'approve hold'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    assert.equal(h.chat.getActiveThreadId(), thread.id);

    // Nothing was quoted, and that cannot be confirmed: the owner is asked, not obeyed.
    h.deliver(event('om_stop', '/stop'));
    await wait(() => h.replies().some(r => to(r) === 'om_stop'), 'stop confirmation');
    const ask = h.replies().find(r => to(r) === 'om_stop')!;
    assert.equal(parseCard(ask).header?.title?.content, '没能确认要停止的会话');
    assert.match(cardText(parseCard(ask)), /当前会话是 \*\*approve hold\*\*/);
    assert.equal(h.manager.listPendingApprovals().length, 1, 'nothing has stopped');

    // The button meant for that conversation stops it.
    h.deliver(cardAction(botMessageIdFor(ask), { a: 'stop', tid: thread.id }, { token: 'tok_confirm' }));
    await wait(() => h.manager.listPendingApprovals().length === 0, 'stopped from the button');
    await wait(() => h.replies().filter(r => to(r) === 'om_hold').some(r =>
      replyText(r).includes('已停止') || h.cardVersions(botMessageIdFor(r)).some(card => cardText(card).includes('已停止'))
    ), 'stopped outcome on the original message');

    // With nothing running, the same command says so and offers no stop.
    await wait(() => h.manager.threadView(thread.id).status !== 'running', 'thread idle');
    h.deliver(event('om_stop_idle', '/stop'));
    await wait(() => h.replies().some(r => to(r) === 'om_stop_idle'), 'idle stop response');
    const idle = parseCard(h.replies().find(r => to(r) === 'om_stop_idle')!);
    assert.equal(idle.header?.title?.content, '没能确认要停止的会话');
    assert.match(cardText(idle), /没有在运行/);
    assert.ok(!JSON.stringify(idle).includes('"a":"stop"'));
  } finally {
    await h.close();
  }
});

test('an approval answer that may quote another conversation is held until its target is known', async () => {
  const h = await setup({ legacyEventSchema: true, lookupFail: true });
  try {
    h.settings();
    h.deliver(event('om_a', 'approve hold'));
    await h.sent(1);
    const threadA = h.store.listThreads()[0];
    const cardA = h.replies().find(r => to(r) === 'om_a')!;
    h.deliver(event('om_new', '/new'));
    await h.sent(2);
    h.deliver(event('om_b', 'approve hold'));
    await h.sent(3);
    const threadB = h.store.listThreads().find(t => t.id !== threadA.id)!;
    assert.equal(h.chat.getActiveThreadId(), threadB.id);
    const pending = (threadId: string) => h.manager.listPendingApprovals().filter(a => a.threadId === threadId).map(a => a.approvalId);
    const approvalsA = pending(threadA.id);
    const approvalsB = pending(threadB.id);
    assert.equal(approvalsA.length, 1);
    assert.equal(approvalsB.length, 1);

    // /deny quoting A's card means A's approval. The lookup that shows the quote fails, so nothing is denied.
    h.deliver(event('om_deny', '/deny'));
    await h.sent(4);
    assert.equal(parseCard(h.replies().find(r => to(r) === 'om_deny')!).header?.title?.content, '没能确认要处理的审批');
    assert.deepEqual(pending(threadA.id), approvalsA);
    assert.deepEqual(pending(threadB.id), approvalsB, "B's approval is not denied in A's place");

    // A typed "1" answers whichever approval its message quotes: held the same way, and not queued either.
    h.deliver(event('om_one', '1'));
    await h.sent(5);
    assert.equal(parseCard(h.replies().find(r => to(r) === 'om_one')!).header?.title?.content, '没能确认这条回答指向哪里');
    assert.deepEqual(pending(threadA.id), approvalsA);
    assert.deepEqual(pending(threadB.id), approvalsB);
    assert.equal(h.manager.threadView(threadB.id).queued.length, 0);

    // An explicit parent without a local binding also leaves both approvals pending.
    for (const [id, text] of [['om_unmapped_deny', '/deny'], ['om_unmapped_one', '1']]) {
      h.deliver(event(id, text, { reply_to: 'om_unmapped' }));
      await wait(async () => (await h.chat.status()).records.some(row => row.key === id), 'approval reply processed');
      assert.equal((await h.chat.status()).records.find(row => row.key === id)?.reason, 'quote_target_unknown');
      assert.deepEqual(pending(threadA.id), approvalsA);
      assert.deepEqual(pending(threadB.id), approvalsB);
    }

    // Words that answer nothing still go to the active conversation.
    h.deliver(event('om_words', 'please continue'));
    await wait(() => h.manager.threadView(threadB.id).queued.length === 1, 'plain message queued in B');

    // The lookup answers again: the same command reaches the approval it quotes.
    h.changeConfig({ lookupFail: false, messageParents: { om_deny_again: botMessageIdFor(cardA) } });
    h.deliver(event('om_deny_again', '/deny'));
    // A slow turn may publish a progress card first and edit that exact reply in place.
    const latestText = (source: string) => {
      const reply = h.replies().filter(r => to(r) === source).at(-1)!;
      const path = `/open-apis/im/v1/messages/${botMessageIdFor(reply)}`;
      const edit = h.patches().filter(call => call.args[4] === path).at(-1);
      return edit ? cardText(parsePatchCard(edit)) : replyText(reply);
    };
    await wait(() => latestText('om_a').includes('approved:reject'), 'A denied');
    assert.deepEqual(pending(threadA.id), [], 'A is denied');
    assert.deepEqual(pending(threadB.id), approvalsB, 'B is untouched');
    assert.doesNotMatch(latestText('om_b'), /approved:reject/);
  } finally {
    await h.close();
  }
});

test('a form submitted with a required question left empty is told so on its own card and stays answerable', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_form', 'slow task'));
    await wait(() => h.store.listThreads().length === 1 && h.manager.activeTurnId(h.store.listThreads()[0].id) !== null, 'slow turn running');
    const thread = h.store.listThreads()[0];
    const turnId = h.manager.activeTurnId(thread.id)!;
    const pending = h.manager.inputs.request(thread.id, turnId, {
      title: '部署前确认',
      kind: 'question',
      questions: [
        { id: 'env', question: '部署到哪个环境？', options: [], freeText: true, required: true },
        { id: 'notify', question: '是否通知？', options: [{ value: 'yes', label: '通知' }, { value: 'no', label: '不通知' }], required: false },
      ],
    });
    await wait(() => h.replies().some(reply => to(reply) === 'om_form' && parseCard(reply).header?.template === 'orange'), 'question card');
    const card = h.replies().find(reply => to(reply) === 'om_form' && parseCard(reply).header?.template === 'orange')!;
    const cardMsgId = botMessageIdFor(card);
    await wait(() => h.store.feishuThreadOf(cardMsgId) === thread.id, 'question card delivery acknowledged');
    const inputId = h.manager.inputs.listPending()[0].inputId;
    const submit = (token: string, formValue: Record<string, unknown>) => cardAction(cardMsgId, { a: 'input_form', id: inputId }, { token, form_value: JSON.stringify(formValue) });
    const rejections = () => h.cardVersions(cardMsgId).filter(version => cardText(version).includes('提交未成功'));

    // Nothing filled in: the card says why, and keeps its form.
    h.deliver(submit('tok_0', {}));
    await wait(() => rejections().length >= 1, 'rejection shown on the card');
    const rejected = rejections()[0];
    assert.match(cardText(rejected), /请回答所有问题/);
    assert.ok(JSON.stringify(rejected).includes('"tag":"form"'));
    assert.equal(h.manager.inputs.listPending().length, 1);
    assert.equal(h.manager.activeTurnId(thread.id), turnId);

    // The optional question alone is not an answer either, and sending the same thing again is not
    // swallowed as a repeated click: each one is answered the same way.
    h.deliver(submit('tok_1', { q_1: 'yes' }));
    await wait(() => rejections().length >= 2, 'second rejection shown');
    h.deliver(submit('tok_2', { q_1: 'yes' }));
    await wait(() => rejections().length >= 3, 'third rejection shown');
    assert.equal(h.manager.inputs.listPending().length, 1);

    // Corrected and sent again: accepted, and the same card settles. It goes from waiting straight to
    // answered: nothing in between says the web handled it.
    h.deliver(submit('tok_3', { c_0: '预发环境', q_1: 'yes' }));
    await wait(() => tagOf(h.cardVersions(cardMsgId).at(-1)) === '已回答', 'card settled');
    assert.deepEqual(JSON.parse(JSON.stringify(await pending)), { answers: { env: ['预发环境'], notify: ['yes'] } });
    assert.deepEqual(h.cardVersions(cardMsgId).map(tagOf), ['待回答', '待回答', '待回答', '已回答']);
    const settled = h.cardVersions(cardMsgId).at(-1)!;
    assert.match(cardText(settled), /预发环境/);
    assert.ok(!JSON.stringify(settled).includes('"tag":"form"'));
    await h.manager.cancelTurn(thread.id);
  } finally {
    await h.close();
  }
});

test('a click that arrives while an earlier one on the same card is still being handled waits its turn, and is not lost', async () => {
  // The platform takes a while over the first click's update.
  const h = await setup({ cardUpdateDelayMs: 400 });
  try {
    h.settings();
    h.deliver(event('om_wait', 'slow task'));
    await wait(() => h.store.listThreads().length === 1 && h.manager.activeTurnId(h.store.listThreads()[0].id) !== null, 'slow turn running');
    const thread = h.store.listThreads()[0];
    const pending = h.manager.inputs.request(thread.id, h.manager.activeTurnId(thread.id)!, {
      title: '先回答一个问题',
      kind: 'question',
      questions: [{ id: 'q', question: '叫什么名字？', options: [], freeText: true, required: true }],
    });
    await wait(() => h.replies().some(reply => to(reply) === 'om_wait' && parseCard(reply).header?.template === 'orange'), 'question card');
    const card = h.replies().find(reply => to(reply) === 'om_wait' && parseCard(reply).header?.template === 'orange')!;
    const cardMsgId = botMessageIdFor(card);
    await wait(() => h.store.feishuThreadOf(cardMsgId) === thread.id, 'question card delivery acknowledged');
    const inputId = h.manager.inputs.listPending()[0].inputId;
    const submit = (token: string, formValue: Record<string, unknown>) => cardAction(cardMsgId, { a: 'input_form', id: inputId }, { token, form_value: JSON.stringify(formValue) });

    // An empty answer, then the real one: both arrive while the first is still being handled.
    h.deliver(submit('tok_wait_1', {}), submit('tok_wait_2', { c_0: '就叫阿远' }));
    await wait(() => tagOf(h.cardVersions(cardMsgId).at(-1)) === '已回答', 'card settled');
    assert.deepEqual(h.cardVersions(cardMsgId).map(tagOf), ['待回答', '已回答']);
    assert.deepEqual(JSON.parse(JSON.stringify(await pending)), { answers: { q: ['就叫阿远'] } });
    await h.manager.cancelTurn(thread.id);
  } finally {
    await h.close();
  }
});

test('a second click on an already settled approval card does not overwrite how it ended', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_twice', 'approve install'));
    await h.sent(1);
    const card = h.replies().find(r => to(r) === 'om_twice')!;
    const cardId = botMessageIdFor(card);
    const approvalId = String(h.store.listEventsOfType(h.store.listThreads()[0].id, 'approval.request')[0].data.approvalId);

    // Reject follows allow at once: the first is still being handled when the second arrives.
    h.deliver(
      cardAction(cardId, { a: 'approval', id: approvalId, opt: 'allow' }, { token: 'tok_twice_1' }),
      cardAction(cardId, { a: 'approval', id: approvalId, opt: 'reject' }, { token: 'tok_twice_2' }),
    );
    await h.sent(2);
    await pause(150);
    assert.deepEqual(h.cardVersions(cardId).map(tagOf), ['已批准']);
    assert.ok(replyText(h.replies().filter(r => to(r) === 'om_twice').at(-1)!).includes('approved:allow'));
  } finally {
    await h.close();
  }
});

test('a single-choice question that also takes typed words submits the words, as the web sheet does', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_pick', 'slow task'));
    await wait(() => h.store.listThreads().length === 1 && h.manager.activeTurnId(h.store.listThreads()[0].id) !== null, 'slow turn running');
    const thread = h.store.listThreads()[0];
    // A native question list: options and free text on one question, with no companion field.
    const pending = h.manager.inputs.request(thread.id, h.manager.activeTurnId(thread.id)!, {
      title: '选一个',
      kind: 'question',
      questions: [{ id: 'pick', question: '选哪一个？', options: ['一', '二', '三', '四', '五'].map(label => ({ value: `opt_${label}`, label: `选项${label}` })), freeText: true, required: true }],
    });
    await wait(() => h.replies().some(reply => to(reply) === 'om_pick' && parseCard(reply).header?.template === 'orange'), 'question card');
    const card = h.replies().find(reply => to(reply) === 'om_pick' && parseCard(reply).header?.template === 'orange')!;
    const cardMsgId = botMessageIdFor(card);
    // Five options do not fit the button layout: one dropdown and one text field serve the same question.
    assert.ok(sentOf(card)!.content.includes('"tag":"select_static"'));
    assert.ok(sentOf(card)!.content.includes('"name":"c_0"'));

    // Picking an option and typing words used to send both, which the shared validator refuses as two answers.
    h.deliver(cardAction(cardMsgId, { a: 'input_form', id: h.manager.inputs.listPending()[0].inputId }, { token: 'tok_pick', form_value: JSON.stringify({ q_0: 'opt_三', c_0: '都不选，先修 bug' }) }));
    await wait(() => tagOf(h.cardVersions(cardMsgId).at(-1)) === '已回答', 'card settled');
    assert.deepEqual(JSON.parse(JSON.stringify(await pending)), { answers: { pick: ['都不选，先修 bug'] } });
    assert.deepEqual(h.cardVersions(cardMsgId).map(tagOf), ['已回答']);
    assert.ok(!cardText(h.cardVersions(cardMsgId).at(-1)!).includes('选项三'));
    await h.manager.cancelTurn(thread.id);
  } finally {
    await h.close();
  }
});

test('a question with a companion field keeps typed words there, as the web sheet does', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_q_both', 'form-steps'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    const inputId = String(h.store.listEventsOfType(thread.id, 'input.request').at(-1)!.data.inputId);
    const card = h.replies().find(r => to(r) === 'om_q_both')!;

    // An option is picked and words are typed for the same question: the words are the answer.
    h.deliver(cardAction(botMessageIdFor(card), { a: 'input_form', id: inputId }, { form_value: JSON.stringify({ q_0: '桌面和手机', c_0: '我都要', c_1: '录屏即可' }) }));
    await h.sent(2);
    const answer = replyText(h.replies().filter(r => to(r) === 'om_q_both').at(-1)!);
    assert.ok(answer.includes('"question_0_custom":"我都要"'));
    assert.ok(answer.includes('"question_1_custom":"录屏即可"'));
    assert.ok(!/"question_0":/.test(answer), 'the option the words replace is not sent too');
  } finally {
    await h.close();
  }
});

test('quoting a message of an archived thread is refused where it landed, not sent to the active thread', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_a', 'topic A'));
    await h.sent(1);
    const threadA = h.store.listThreads()[0];
    const answerA = botMessageIdFor(h.replies()[0]);
    h.deliver(event('om_new', '/new'));
    await h.sent(2);
    h.deliver(event('om_b', 'topic B'));
    await h.sent(3);
    const threadB = h.store.listThreads().find(t => t.id !== threadA.id)!;
    assert.equal(h.chat.getActiveThreadId(), threadB.id);
    await h.manager.updateThread(threadA.id, { archived: true });

    // A plain message quoting the archived thread's answer: refused, and neither thread starts a turn.
    h.deliver(event('om_quote_gone', 'still wants A', { reply_to: answerA }));
    await h.sent(4);
    const refusal = h.replies().find(r => to(r) === 'om_quote_gone')!;
    assert.equal(parseCard(refusal).header?.title?.content, '引用的会话已不可用');
    assert.match(replyText(refusal), /已归档或已删除，消息没有发送/);
    assert.equal(h.store.listEventsOfType(threadA.id, 'turn.started').length, 1);
    assert.equal(h.store.listEventsOfType(threadB.id, 'turn.started').length, 1);
    assert.equal(h.chat.getActiveThreadId(), threadB.id);
    assert.equal((await h.chat.status()).records.find(row => row.key === 'om_quote_gone')?.reason, 'quoted_thread_gone');

    // A command quoted the same way is not run against the active thread either.
    h.deliver(event('om_cmd_gone', '/status', { reply_to: answerA }));
    await h.sent(5);
    assert.match(replyText(h.replies().find(r => to(r) === 'om_cmd_gone')!), /已归档或已删除，命令没有执行/);
    assert.equal(h.chat.getActiveThreadId(), threadB.id);
  } finally {
    await h.close();
  }
});

test('/stop hands the waiting messages back and forgets them, so a later turn with the same words is not answered to them', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_hold', 'approve hold'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    h.deliver(event('om_q1', 'same words'), event('om_q2', 'another one'));
    await wait(() => h.manager.threadView(thread.id).queued.length === 2, 'two messages queued');
    assert.deepEqual(waitingMessages(h.chat), ['om_q1', 'om_q1', 'om_q2', 'om_q2']);

    h.deliver(event('om_stop', '/stop'));
    await wait(() => h.replies().some(r => to(r) === 'om_stop'), 'stop reply');
    const stop = h.replies().find(r => to(r) === 'om_stop')!;
    // The cleared messages are named, and are said never to have reached the agent.
    assert.match(replyText(stop), /「same words」、「another one」/);
    assert.match(replyText(stop), /这些消息没有发给智能体/);
    assert.equal(h.manager.threadView(thread.id).queued.length, 0);
    // Held once as queued and once as waiting for its turn: both are let go with the stop.
    assert.deepEqual(waitingMessages(h.chat), []);
    assert.deepEqual(h.store.listEventsOfType(thread.id, 'turn.started').map(e => e.data.text), ['approve hold']);

    // A turn started on the web with the words of a cleared message is not answered as that message's.
    await wait(() => h.manager.threadView(thread.id).status !== 'running', 'thread idle');
    await h.manager.startTurn(thread.id, { text: 'same words' });
    await wait(() => h.store.listEventsOfType(thread.id, 'turn.done').length >= 2, 'web turn finished');
    await pause(150);
    assert.ok(!h.replies().some(r => to(r) === 'om_q1' || to(r) === 'om_q2'));
    assert.ok(!h.replies().some(r => replyText(r).includes('echo:same words')));
  } finally {
    await h.close();
  }
});

test('a web turn queued ahead of a Feishu message with the same words is not answered to that message', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_hold', 'approve hold'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];
    await h.manager.startTurn(thread.id, { text: 'twin words', queue: true });
    h.deliver(event('om_twin', 'twin words'));
    await wait(() => h.manager.threadView(thread.id).queued.length === 2, 'web turn and Feishu message queued');

    // Let the first turn go: the web turn starts before the Feishu message's own turn.
    assert.equal(h.manager.resolveApproval(h.manager.listPendingApprovals()[0].approvalId, { optionId: 'allow' }), true);
    await wait(() => h.store.listEventsOfType(thread.id, 'turn.started').length === 3, 'all three turns started');
    await wait(() => h.manager.threadView(thread.id).status !== 'running' && h.manager.threadView(thread.id).queued.length === 0, 'thread idle');
    await pause(200);
    // One answer under that message, for its own turn. The web turn's identical answer is not sent here.
    const twinReplies = h.replies().filter(r => to(r) === 'om_twin');
    assert.equal(twinReplies.length, 1);
    assert.ok(replyText(twinReplies[0]).includes('echo:twin words'));
    assert.equal(h.replies().filter(r => to(r) === 'om_hold').length, 2, 'approval card and answer for the first turn');
  } finally {
    await h.close();
  }
});

test('when the answer cannot replace the progress card, it goes out as its own message and the progress card is settled', async () => {
  const h = await setup({ rejectAnswerPatch: true }, { progressDelayMs: 60, progressThrottleMs: 120 });
  try {
    h.settings();
    h.deliver(event('om_settle', 'slow task'));
    await wait(() => h.replies().some(r => to(r) === 'om_settle'), 'progress card');
    const progressId = botMessageIdFor(h.replies().find(r => to(r) === 'om_settle')!);
    const path = `/open-apis/im/v1/messages/${progressId}`;
    const thread = h.store.listThreads()[0];
    await h.manager.cancelTurn(thread.id);
    await wait(() => h.replies().filter(r => to(r) === 'om_settle').length >= 2, 'answer as its own message');
    assert.equal(parseCard(h.replies().filter(r => to(r) === 'om_settle').at(-1)!).header?.template, 'grey');

    // The card that kept saying the turn was running now ends as a pointer to the answer, with nothing left to press.
    const versions = () => h.patches().filter(p => p.args[4] === path).map(parsePatchCard);
    await wait(() => tagOf(versions().at(-1)) === '已结束', 'progress card settled');
    const settled = versions().at(-1)!;
    assert.match(cardText(settled), /回答见下方的消息/);
    assert.ok(!JSON.stringify(settled).includes('"type":"callback"'));
    // No late progress update puts the "still running" card back.
    await pause(200);
    assert.equal(tagOf(versions().at(-1)), '已结束');
  } finally {
    await h.close();
  }
});

test('an image the CLI rendered without its key asks for a resend; an attachment inside rich text is reported while the words go through', async () => {
  const h = await setup();
  try {
    h.settings();
    // lark-cli 1.0.65 renders an image message without its key as `[Image]`.
    h.deliver(event('om_img_nokey', '[Image]', { message_type: 'image' }));
    await h.sent(1);
    const hint = h.replies()[0];
    assert.equal(to(hint), 'om_img_nokey');
    assert.match(replyText(hint), /请重新发送这张图片/);
    assert.ok(!/暂不支持处理「image」/.test(replyText(hint)));
    assert.equal(h.store.listThreads().length, 0);

    // A video in a rich-text message: the notice comes first, then the words are handled as a turn.
    const words = '请看这个录屏 [Media: file_v3_demo]';
    h.deliver(event('om_post_media', words, { message_type: 'post' }));
    await h.sent(3);
    const [notice, answer] = h.replies().filter(r => to(r) === 'om_post_media');
    assert.match(replyText(notice), /视频或文件附件读不了/);
    assert.ok(replyText(answer).includes(`echo:${words}`));
    assert.equal(h.store.listEventsOfType(h.store.listThreads()[0].id, 'turn.started')[0].data.text, words);
  } finally {
    await h.close();
  }
});

test('a command, an interaction or a click that fails is answered and put on record, instead of disappearing', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_seed', 'hello'));
    await h.sent(1);
    const thread = h.store.listThreads()[0];

    // An approval asked on the web has no card here. When resolving it fails, the person is still answered.
    await h.manager.startTurn(thread.id, { text: 'approve web' });
    await wait(() => h.manager.listPendingApprovals().length === 1, 'web approval');
    const unresolve = stub(h.manager, 'resolveApproval', () => { throw new Error('store closed'); });
    h.deliver(event('om_deny', '/deny'));
    await h.sent(2);
    const deny = h.replies().find(r => to(r) === 'om_deny')!;
    assert.equal(parseCard(deny).header?.title?.content, '审批已处理');
    assert.ok(!replyText(deny).includes('store closed'), 'the error text is not forwarded');
    unresolve();
    assert.equal(h.manager.listPendingApprovals().length, 1, 'the approval is still waiting');

    // A command whose handling throws is answered and recorded.
    const unbreak = stub(h.chat, 'handleSlashCommand', () => Promise.reject(new Error('handler exploded')));
    h.deliver(event('om_help', '/help'));
    await h.sent(3);
    const failed = h.replies().find(r => to(r) === 'om_help')!;
    assert.equal(parseCard(failed).header?.title?.content, '没能处理这条消息');
    assert.equal((await h.chat.status()).records.find(row => row.key === 'om_help')?.result, 'failed');
    unbreak();

    // A click that fails after the press is recorded too, so a button that did nothing can be traced.
    h.manager.resolveApproval(h.manager.listPendingApprovals()[0].approvalId, { optionId: 'allow' });
    await wait(() => h.manager.threadView(thread.id).status !== 'running', 'web turn finished');
    h.deliver(event('om_appr', 'approve install'));
    await h.sent(4);
    const card = h.replies().find(r => to(r) === 'om_appr')!;
    assert.equal(parseCard(card).header?.template, 'orange');
    const approvalId = String(h.store.listEventsOfType(thread.id, 'approval.request').at(-1)!.data.approvalId);
    const unupdate = stub(h.chat, 'updateCard', () => Promise.reject(new Error('update exploded')));
    const click = cardAction(botMessageIdFor(card), { a: 'approval', id: approvalId, opt: 'allow' }, { token: 'tok_nb1' });
    h.deliver(click);
    // Named by the click's own event, so it can be told apart from every other record.
    await wait(async () => (await h.chat.status()).records.some(row => row.key === click.event_id && row.direction === 'in' && row.result === 'failed'), 'failed click on record');
    unupdate();
    assert.equal(h.manager.listPendingApprovals().length, 0, 'the approval itself went through');
    await h.sent(5);
  } finally {
    await h.close();
  }
});

test('the fixture keeps to lark-cli 1.0.65: a typed reply never reads the piped body, the raw call does', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-feishu-contract-'));
  try {
    const configFile = join(dir, 'config.json');
    const log = join(dir, 'calls.ndjson');
    writeFileSync(configFile, '{}');
    writeFileSync(log, '');
    const run = (args: string[], input: string) => new Promise<{ code: number; stdout: string; stderr: string }>(done => {
      const child = execFile(
        process.execPath,
        [resolve('test/fixtures/fake-lark-feishu.mjs'), '--profile', 'loopx-workbench', ...args],
        { env: { ...process.env, FAKE_LARK_CONFIG: configFile, FAKE_LARK_LOG: log } },
        (error, stdout, stderr) => done({ code: error ? Number(error.code) : 0, stdout, stderr }),
      );
      child.stdin?.end(input);
    });
    const card = JSON.stringify({ msg_type: 'interactive', content: '{"schema":"2.0","body":{"elements":[]}}', uuid: 'k' });

    // `--content -` is not JSON: the CLI refuses it before sending anything.
    const typed = await run(['im', '+messages-reply', '--message-id', 'om_x', '--msg-type', 'interactive', '--content', '-', '--idempotency-key', 'k'], card);
    assert.equal(typed.code, 2);
    assert.match(typed.stderr, /--content is not valid JSON: -/);
    // `--markdown -` goes through with the dash as its literal text, which is what the person would receive.
    const markdown = await run(['im', '+messages-reply', '--message-id', 'om_x', '--markdown', '-'], card);
    assert.equal(markdown.code, 0);
    assert.equal(JSON.parse(markdown.stdout).data.literal, '-');
    // `api --data -` sends what was piped in, and nothing else reads it.
    const raw = await run(['api', 'POST', '/open-apis/im/v1/messages/om_x/reply', '--as', 'bot', '--data', '-'], card);
    assert.equal(raw.code, 0);
    assert.match(JSON.parse(raw.stdout).data.message_id, /^om_[0-9a-f]{20}$/);
    const piped = await run(['api', 'POST', '/open-apis/im/v1/messages/om_x/reply', '--as', 'bot'], card);
    assert.equal(piped.code, 2);
  } finally {
    rmSync(dir, { recursive: true, force: true });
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
    assert.equal(to(h.replies()[0]), 'om_audio');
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
    assert.equal(to(h.replies()[0]), 'om_unbound');
    assert.match(replyText(h.replies()[0]), /绑定/);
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
    assert.equal(to(h.replies()[1]), 'om_bound');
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
    assert.deepEqual(finals.map(call => to(call)).sort(), ['om_busy', 'om_queue1', 'om_queue2']);
    assert.ok(replyText(finals.find(call => to(call) === 'om_busy')!).includes('approved:allow'));
    assert.ok(replyText(finals.find(call => to(call) === 'om_queue1')!).includes('echo:queued one'));
    assert.equal(h.store.listEventsOfType(thread.id, 'turn.started')[1].data.text, 'queued one');
    assert.ok(replyText(finals.find(call => to(call) === 'om_queue2')!).includes('echo:queued two'));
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
    assert.equal(to(h.replies()[1]), 'om_after_web');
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
    assert.equal(to(h.replies()[0]), 'om_failure');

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
    assert.ok(sentOf(rawCard)!.content.includes(`https://example.invalid/#/thread/${thread.id}`));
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
      assert.equal(new Set(h.replies().map(call => keyOf(call))).size, 1);
      assert.ok(h.replies().every(call => replyText(call).includes('echo:hello') && to(call) === 'om_retry'));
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
    assert.equal(new Set(h.replies().map(call => keyOf(call))).size, 1);
    const records = (await h.chat.status()).records.filter(row => row.direction === 'out');
    assert.equal(records.length, 1);
    assert.equal(records[0].reason, null);
  } finally {
    await h.close();
  }
});

test('a missing App holds both message and card listening until identity recovers', async () => {
  const h = await setup({ configured: false });
  try {
    h.settings();
    await wait(async () => ['live', 'unavailable'].includes((await h.chat.status()).realtime));
    assert.equal(h.calls().some(call => call.args.includes('consume')), false);
    h.changeConfig({ configured: true });
    await wait(async () => (await h.chat.status()).realtime === 'live');
    assert.equal(h.calls().filter(call => call.args.includes('im.message.receive_v1')
      && call.args.includes('consume') && !call.args.includes('--dry-run')).length, 1);
  } finally { await h.close(); }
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
  const h = await setup({}, { executable: resolve('test/fixtures/missing-lark-cli') });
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
  const h = await setup({ configured: false, setupWait: true, openId: 'ou_authorized' }, { retryMs: 60_000 });
  try {
    assert.deepEqual((await h.chat.status()).setup, idleSetup);
    h.settings({ owner: '' });
    await wait(async () => (await h.chat.status()).realtime === 'unavailable');
    const waiting = await h.chat.startSetup();
    assert.deepEqual(waiting.setup, { state: 'waiting', url: createUrl, reason: null, kind: 'create' });
    await h.chat.startSetup();
    assert.equal(h.calls().filter(call => call.args[0] === 'config').length, 1);
    h.changeConfig({ setupFinish: true });
    await wait(async () => (await h.chat.status()).setup.state === 'done', 'setup completion');
    await wait(async () => (await h.chat.status()).realtime === 'live', 'setup wakes the pending consumer');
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
      const [waiting, shared] = await Promise.all([h.chat.startLogin(), h.chat.startLogin()]);
      assert.deepEqual(shared.setup, waiting.setup);
      const calls = h.calls().length;
      assert.deepEqual(waiting.setup, { state: 'waiting', url: loginUrl, reason: null, kind: 'login' });
      assert.equal(h.chat.getSettings().owner, owner);
      assert.deepEqual((await h.chat.startLogin()).setup, waiting.setup);
      assert.deepEqual((await h.chat.startSetup()).setup, waiting.setup);
      assert.equal(h.calls().length, calls, 'reusing the QR does not spawn another identity probe');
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
  for (const options of [{}, { executable: resolve('test/fixtures/missing-lark-cli') }]) {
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
    // The CLI has written the profile but its setup process is still waiting.
    h.changeConfig({ configured: true });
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
    // A direct message is the raw API too: the receiver type is a query parameter, the body names the owner.
    const sends = h.calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && call.args[4] === '/open-apis/im/v1/messages');
    assert.equal(sends.length, 2);
    for (const send of sends) {
      assert.deepEqual(JSON.parse(flag(send, '--params')!), { receive_id_type: 'open_id' });
      assert.equal(flag(send, '--data'), '-');
      const body = JSON.parse(send.input) as { receive_id: string; msg_type: string; content: string; uuid: string };
      assert.equal(body.receive_id, 'ou_http_login');
      assert.equal(body.msg_type, 'text');
      assert.match(body.content, /飞书对话已连通/);
      assert.ok(body.uuid.length > 0);
    }
    assert.equal(new Set(sends.map(send => (JSON.parse(send.input) as { uuid: string }).uuid)).size, 2);
  } finally {
    await new Promise<void>(resolveClose => server.close(() => resolveClose()));
    await h.close();
  }
});

test('HTTP login reports 409 when lark-cli is missing', async () => {
  const h = await setup({}, { executable: resolve('test/fixtures/missing-lark-cli') });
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
    assert.equal(h.calls().filter(call => call.args[3] === 'POST').length, 0);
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

/** A push and the chat, wired the way the daemon wires them: the push subscribes first, and stands back for what the chat announces. */
async function pair(config: Record<string, unknown> = {}, pushOpenId = 'ou_owner') {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-pair-'));
  const chatLog = join(dir, 'chat.ndjson'), chatConfig = join(dir, 'chat.json'), script = join(dir, 'events.ndjson');
  const pushLog = join(dir, 'push-calls'), pushConfig = join(dir, 'push-config');
  writeFileSync(chatLog, ''); writeFileSync(script, ''); writeFileSync(chatConfig, JSON.stringify(config)); writeFileSync(pushLog, ''); writeFileSync(pushConfig, JSON.stringify({ openId: pushOpenId }));
  const store = new Store(dir);
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, resolve('test/fixtures/fake-acp.mjs')])]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([dir], join(dir, 'dirs')), new AttachmentStore(dir));
  const push = new PushService(store, manager, { executable: resolve('test/fixtures/fake-lark-cli.mjs'), timeoutMs: 1000, retryMs: 1,
    env: { ...process.env, FAKE_LARK_LOG: pushLog, FAKE_LARK_CONFIG: pushConfig }, chatRecipient: event => chat.coveringRecipient(event) });
  const chat = new FeishuChat(store, manager, { executable: resolve('test/fixtures/fake-lark-feishu.mjs'), timeoutMs: 1000, retryMs: 20, setupTimeoutMs: 3000,
    env: { ...process.env, FAKE_LARK_LOG: chatLog, FAKE_LARK_CONFIG: chatConfig, FAKE_LARK_EVENTS: script }, onCarryFailed: event => push.coverFailed(event) });
  const chatCalls = (): Call[] => readFileSync(chatLog, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line));
  const replies = () => chatCalls().filter(call => sentOf(call) !== null);
  const pushes = () => readFileSync(pushLog, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line)).filter((call: Call) => call.args[0] === 'im');
  const settings = (extra: Record<string, unknown> = {}) => chat.putSettings({ enabled: true, agent: 'claude', cwd: dir, owner: 'ou_owner', ...extra });
  const deliver = (...events: unknown[]) => appendFileSync(script, events.map(row => typeof row === 'string' ? row : JSON.stringify(row)).join('\n') + '\n');
  const live = () => wait(async () => (await chat.status()).realtime === 'live', 'the chat to go live');
  return { dir, store, manager, push, chat, replies, pushes, settings, deliver, live,
    async close() {
      push.dispose(); chat.dispose(); await manager.shutdown();
      await wait(() => chatCalls().every(call => !alive(call.pid)), 'fixture children to exit');
      store.close(); rmSync(dir, { recursive: true, force: true });
    } };
}
const outcome = (record: { kind: string; result: string; reason: string | null }) => [record.kind, record.result, record.reason];

test('while the chat is live and carries a turn, the push stands back for its waiting and failure news', async () => {
  const h = await pair(); try {
    h.settings(); await h.live(); h.push.putSettings({ enabled: true, baseUrl: 'https://example.invalid' });
    // A turn started from Feishu: the chat answers in the conversation itself.
    h.deliver(event('om_ask', 'approve this')); await wait(() => h.replies().length === 1, 'the waiting notice');
    assert.match(replyText(h.replies()[0]), /等你批准/);
    await h.push.settle();
    assert.deepEqual(outcome((await h.push.status()).records[0]), ['approval', 'dropped', 'covered_by_feishu_chat']);
    assert.equal((await h.push.status()).dropped, 0, 'nothing was lost, so nothing counts as dropped');
    assert.equal(h.pushes().length, 0, 'and nothing was pushed');
    const threadId = h.store.feishuThreadOf('om_ask')!, approval = h.store.listEventsOfType(threadId, 'approval.request')[0];
    // A turn the chat does not carry is the push's alone.
    const alone = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: 'From the web' });
    await h.manager.startTurn(alone.id, { text: 'approve alone' });
    await wait(() => h.pushes().length === 1, 'the push for the uncarried turn');
    assert.match(h.pushes()[0].input, /等你批准 · From the web/); assert.match(h.pushes()[0].input, new RegExp(`/#/thread/${alone.id}`));
    assert.equal(h.chat.coveringRecipient({ threadId: alone.id, turnId: null, news: 'waiting', quiet: false }), null);
    // While the carried turn is still active, the chat covers both its waiting and failure news.
    assert.equal(h.chat.coveringRecipient({ threadId, turnId: String(approval.turnId), news: 'waiting', quiet: false }), 'ou_owner');
    assert.equal(h.chat.coveringRecipient({ threadId, turnId: String(approval.turnId), news: 'failure', quiet: false }), 'ou_owner', 'a failure is always answered');
    // A failure of a carried turn is answered in the chat too.
    h.deliver(event('om_new', '/new')); await wait(() => h.replies().length === 2, 'the new conversation hint');
    h.deliver(event('om_flaky', 'flaky')); await wait(() => h.replies().length === 3, 'the failure notice');
    assert.match(replyText(h.replies()[2]), /这一轮没跑完/);
    await h.push.settle();
    assert.deepEqual(outcome((await h.push.status()).records[0]), ['failure', 'dropped', 'covered_by_feishu_chat']);
    assert.equal(h.pushes().length, 1);
  } finally { await h.close(); }
});

for (const [setting, identity, sends, result, reason] of [
  ['ou_owner', 'ou_oncall', [], 'dropped', 'covered_by_feishu_chat'],
  ['ou_oncall', 'ou_owner', ['ou_oncall'], 'sent', null],
  ['', 'ou_owner', [], 'dropped', 'covered_by_feishu_chat'],
  ['', 'ou_oncall', ['ou_oncall'], 'sent', null],
  ['', '', [], 'failed', 'recipient_missing'],
] as const) {
  test(`approval routing with push setting ${setting || 'unset'} and identity ${identity || 'unknown'}`, async () => {
    const h = await pair({}, identity); try {
      h.settings(); await h.live(); h.push.putSettings({ enabled: true, recipient: setting });
      h.deliver(event('om_route', 'approve this'));
      await wait(() => h.replies().length === 1, 'the chat approval');
      assert.equal(to(h.replies()[0]), 'om_route');
      await h.push.settle();
      assert.deepEqual((await h.push.status()).records.map(outcome), [['approval', result, reason]]);
      assert.deepEqual(h.pushes().map((call: Call) => flag(call, '--user-id')), sends);
    } finally { await h.close(); }
  });
}

test('after an owner change, an echoed failure still replies to the original conversation', async () => {
  const h = await pair(); try {
    h.settings({ echoWeb: true }); await h.live();
    h.deliver(event('om_original'));
    await wait(async () => (await h.chat.status()).records.some(row => row.direction === 'out' && row.result === 'sent'));
    const threadId = h.store.feishuThreadOf('om_original')!;
    h.settings({ echoWeb: true, owner: 'ou_new' });
    for (const [index, recipient] of ['ou_owner', 'ou_new'].entries()) {
      const target = h.store.feishuLastOf(threadId);
      h.push.putSettings({ enabled: true, recipient });
      await h.manager.startTurn(threadId, { text: 'flaky' });
      await wait(async () => (await h.chat.status()).records.filter(row => row.direction === 'out' && row.result === 'sent').length === index + 2);
      assert.equal(to(h.replies()[index + 1]), target);
      await h.push.settle();
      assert.deepEqual(outcome((await h.push.status()).records[0]), ['failure', index ? 'sent' : 'dropped', index ? null : 'covered_by_feishu_chat']);
      assert.deepEqual(h.pushes().map((call: Call) => flag(call, '--user-id')), index ? ['ou_new'] : []);
    }
  } finally { await h.close(); }
});

test('a reply to a legacy Feishu link with unknown recipient leaves the push enabled', async () => {
  const h = await pair(); try {
    const thread = await h.manager.createThread({ agent: 'claude', cwd: h.dir });
    h.store.db.exec('CREATE TABLE feishu_links (message_id TEXT PRIMARY KEY, chat_id TEXT, thread_id TEXT NOT NULL, at INTEGER NOT NULL)');
    h.store.db.prepare('INSERT INTO feishu_links VALUES (?, ?, ?, ?)').run('om_legacy', 'oc_private', thread.id, 1);
    h.settings({ echoWeb: true }); await h.live(); h.push.putSettings({ enabled: true });
    await h.manager.startTurn(thread.id, { text: 'approve this' });
    await wait(() => h.replies().length === 1, 'the chat approval');
    assert.equal(to(h.replies()[0]), 'om_legacy');
    await h.push.settle();
    assert.deepEqual((await h.push.status()).records.map(outcome), [['approval', 'sent', null]]);
    assert.deepEqual(h.pushes().map((call: Call) => flag(call, '--user-id')), ['ou_owner']);
  } finally { await h.close(); }
});

for (const [mode, echoWeb, carried] of [['busy-elsewhere', true, false], [undefined, true, true], [undefined, false, false]] as const) {
  test(`a web turn in a thread that began in Feishu is ${carried ? 'the chat\'s' : 'the push\'s'} (connection ${mode ?? 'live'}, echoWeb ${echoWeb})`, async () => {
    const h = await pair(mode ? { mode } : {}); try {
      h.settings({ echoWeb });
      if (mode) await wait(async () => (await h.chat.status()).realtime === mode, mode); else await h.live();
      h.push.putSettings({ enabled: true });
      const thread = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: 'Began in Feishu' });
      h.store.feishuLink('om_seed', 'oc_private', thread.id, 'ou_owner');
      await h.manager.startTurn(thread.id, { text: 'approve from the web' });
      await wait(() => h.store.listEventsOfType(thread.id, 'approval.request').length === 1, 'the approval');
      // A push the chat stands back from is settled the moment it is heard. One the chat leaves to it goes out in its own time, and is waited for.
      await wait(async () => (await h.push.status()).records[0]?.result === (carried ? 'dropped' : 'sent'), carried ? 'the push to stand back' : 'the push to go out');
      assert.deepEqual(outcome((await h.push.status()).records[0]), ['approval', carried ? 'dropped' : 'sent', carried ? 'covered_by_feishu_chat' : null]);
      // With the connection down the chat may still answer, and the push goes out all the same: said twice beats not said.
      assert.equal(h.pushes().length, carried ? 0 : 1);
    } finally { await h.close(); }
  });
}

test('when the chat cannot deliver the notice it took, the push says it; the turn ending well after that is not news', async () => {
  const h = await pair({ replyFail: true }); try {
    h.settings(); await h.live(); h.push.putSettings({ enabled: true });
    h.deliver(event('om_take', 'approve this'));
    await wait(() => h.pushes().length === 1, 'the push to take over');
    await wait(async () => (await h.push.status()).records[0].result === 'sent', 'the push to go out');
    assert.match(h.pushes()[0].input, /等你批准/);
    assert.deepEqual((await h.push.status()).records.slice(0, 2).map(outcome), [['approval', 'sent', null], ['approval', 'dropped', 'covered_by_feishu_chat']]);
    assert.equal((await h.chat.status()).records.filter(row => row.direction === 'out').every(row => row.result === 'failed'), true);
    // The turn ends, as a turn that failed on the chat's side still does. The chat cannot say that either; it is not news.
    const threadId = h.store.feishuThreadOf('om_take')!, approval = h.store.listEventsOfType(threadId, 'approval.request')[0];
    h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' });
    await wait(() => h.manager.getThread(threadId)?.status !== 'running', 'the turn to finish');
    await wait(async () => (await h.chat.status()).records.filter(row => row.direction === 'out' && row.result === 'failed').length >= 2, 'the chat to give up on the answer too');
    await pause(150);
    assert.equal(h.pushes().length, 1, 'the push is not said again, and the turn ending well is not news');
  } finally { await h.close(); }
});

test('a wait the person settled before the chat gave up on its notice is not news when the push hears of it', async () => {
  // Each of the chat's three attempts runs into its timeout: the word that it gave up comes seconds late.
  const h = await pair({ replyTimeout: true }); try {
    h.settings(); await h.live(); h.push.putSettings({ enabled: true });
    h.deliver(event('om_slow', 'approve this'));
    await wait(() => h.replies().length === 1, 'the chat to try');
    const threadId = h.store.feishuThreadOf('om_slow')!, approval = h.store.listEventsOfType(threadId, 'approval.request')[0];
    h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' });
    await wait(() => h.manager.getThread(threadId)?.status !== 'running', 'the turn to finish');
    await wait(async () => (await h.chat.status()).records.some(row => row.direction === 'out' && row.result === 'failed'), 'the chat to give up');
    await pause(200);
    assert.equal(h.pushes().length, 0, 'nothing is pushed for a wait that is over');
    assert.deepEqual((await h.push.status()).records.map(outcome), [['approval', 'dropped', 'covered_by_feishu_chat']]);
  } finally { await h.close(); }
});

test('a turn is told once in the chat; a later question of the same turn is the push\'s', async () => {
  const h = await pair(); try {
    h.settings(); await h.live(); h.push.putSettings({ enabled: true, baseUrl: 'https://example.invalid' });
    h.deliver(event('om_once', 'approve first')); await wait(() => h.replies().length === 1, 'the waiting notice');
    const threadId = h.store.feishuThreadOf('om_once')!, approval = h.store.listEventsOfType(threadId, 'approval.request')[0], turnId = String(approval.turnId);
    // The same approval heard again is nobody's news.
    (h.manager as any).emitThreadEvent(threadId, turnId, 'approval.request', approval.data); await pause(150);
    assert.equal(h.replies().length, 1); assert.equal(h.pushes().length, 0); assert.equal((await h.push.status()).records.length, 1);
    // It is settled, and the same turn then asks something else: the chat has said its one word for this turn.
    h.manager.resolveApproval(String(approval.data.approvalId), { optionId: 'allow' });
    await wait(() => h.manager.getThread(threadId)?.status !== 'running', 'the turn to finish');
    (h.manager as any).emitThreadEvent(threadId, turnId, 'input.request', { inputId: 'later-question' });
    await wait(() => h.pushes().length === 1, 'the push for the later question');
    assert.match(h.pushes()[0].input, /等你回答/);
    assert.deepEqual(outcome((await h.push.status()).records[0]), ['question', 'sent', null]);
    await pause(150);
    assert.equal(h.replies().filter(call => /等你批准|等你回答/.test(replyText(call))).length, 1, 'the chat does not announce a wait after the turn ended');
  } finally { await h.close(); }
});

test('a queued approval rechecks the current owner and enabled state before writing', async () => {
  const h = await setup();
  try {
    h.settings();
    h.deliver(event('om_queued_owner', 'approve install'));
    await h.sent(1);
    const messageId = botMessageIdFor(h.replies()[0]);
    const id = h.manager.listPendingApprovals()[0].approvalId;
    const click = cardAction(messageId, { a: 'approval', id, opt: 'allow' });
    for (const change of [{ owner: 'ou_new_owner' }, { enabled: false }]) {
      h.settings();
      // Change the SQLite-backed settings between event admission and the queue's next microtask.
      h.chat['handleEventLine'](click);
      h.settings(change);
      await h.chat['cards'].enqueueCardMessageAction(messageId, async () => {});
      assert.deepEqual(h.manager.listPendingApprovals().map(a => a.approvalId), [id]);
      assert.equal(h.cardUpdates().length, 0);
      assert.deepEqual(h.store.hubSetting('feishu.handledCardActions', {}), {});
    }
    h.settings();
    h.deliver(click);
    await h.sent(2);
    assert.equal(h.manager.listPendingApprovals().length, 0);
    assert.deepEqual(h.cardVersions(messageId).map(tagOf), ['已批准']);
  } finally {
    await h.close();
  }
});
