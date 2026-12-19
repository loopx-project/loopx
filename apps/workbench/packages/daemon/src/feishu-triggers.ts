import { HttpError } from './errors.js';
import type { Store } from './store.js';

export const DEFAULT_QUICK_TRIGGER_PHRASES = ['我看看', '炼化一下'] as const;
export const MAX_QUICK_TRIGGER_PHRASES = 20;
export const MAX_QUICK_TRIGGER_PHRASE_LEN = 64;
export const MAX_TOPIC_CHATS = 50;
export const MAX_TOPIC_THREAD_BINDINGS = 500;
export const MAX_DM_CHATS = 50;
export const TOPIC_THREADS_SETTING_KEY = 'feishu.topicThreads';
export const TOPIC_THREAD_META_SETTING_KEY = 'feishu.topicThreadMeta';
export const DM_CHATS_SETTING_KEY = 'feishu.dmChats';
export const QUICK_THREADS_SETTING_KEY = 'feishu.quickThreads';

const MESSAGE_ID_RE = /^om_[\w-]+$/;
const SAFE_CHAT_ID_RE = /^[^\s\x00-\x1f\x7f]+$/u;
const SAFE_RESOURCE_KEY_RE = /^[A-Za-z0-9_-]{2,128}$/;
const RENDERED_ATTACHMENT_RE = /\[(?:media|file|video|voice)\b|<(?:file|video|audio)\b/i;
const LEADING_MENTIONS_RE = /^(?:[\s\u3000]*@_user_\d+)+[\s\u3000]*/;
const WORD_CHAR_AFTER_PHRASE_RE = /^[\p{L}\p{N}_]/u;
const LEADING_SEP_RE = /^[\s\u3000\p{P}\p{S}]+/u;

const asObject = (v: unknown): Record<string, any> =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {};

export interface FeishuQuickTriggerSettings {
  enabled: boolean;
  phrases: string[];
}

export interface FeishuTopicChat {
  chatId: string;
  name?: string;
  requireMention?: boolean;
}

export type QuickTriggerMatch =
  | { matched: true; phrase: string; restText: string }
  | { matched: false };

export interface InboundMention {
  key?: string;
  openId?: string;
  name?: string;
}

export interface GroupInbound {
  messageId: string;
  chatId: string;
  chatType: 'group';
  text: string;
  sender: string;
  parent: string | null;
  rootId: string | null;
  feishuThreadId: string | null;
  mentions: InboundMention[];
  images?: string[];
  messageType?: string;
  unsupportedType?: string;
  partialUnsupported?: string;
}

export interface QuotedMessageContext {
  messageId: string;
  text: string;
  senderId?: string;
  senderType?: string;
  msgType?: string;
}

export interface TopicThreadBinding {
  key: string;
  chatId: string;
  topicKey: string;
  threadId: string;
  rootMessageId: string;
  inThread: boolean;
  updatedAt: number;
}

export type GroupInboundDecision =
  | { action: 'drop'; reason: 'not_group' | 'not_owner' | 'group_not_enrolled' | 'mention_required' }
  | { action: 'opt_in'; chatId: string }
  | { action: 'opt_out'; chatId: string }
  | {
      action: 'accept';
      chat: FeishuTopicChat;
      topicKey: string;
      inThread: boolean;
      cleanedText: string;
    };

export type CardActionAuthResult =
  | { allowed: true; scope: 'dm' | 'topic_group' }
  | { allowed: false; reason: 'not_owner' | 'chat_not_allowed' };

/** Returns effective quick-trigger settings with backward-compatible default-off values. */
export function resolveQuickTriggers(
  settings?: { quickTriggers?: FeishuQuickTriggerSettings } | Partial<FeishuQuickTriggerSettings>,
): FeishuQuickTriggerSettings {
  const raw = (settings && 'quickTriggers' in settings ? settings.quickTriggers : undefined)
    ?? (settings && ('enabled' in settings || 'phrases' in settings) ? settings as Partial<FeishuQuickTriggerSettings> : undefined);
  if (!raw) {
    return { enabled: false, phrases: [...DEFAULT_QUICK_TRIGGER_PHRASES] };
  }
  const phrases = Array.isArray(raw.phrases)
    ? raw.phrases.map(p => (typeof p === 'string' ? p.trim() : '')).filter(Boolean)
    : [...DEFAULT_QUICK_TRIGGER_PHRASES];
  return {
    enabled: Boolean(raw.enabled),
    phrases: phrases.length > 0 ? phrases : [...DEFAULT_QUICK_TRIGGER_PHRASES],
  };
}

/** Validates and normalizes `quickTriggers` settings payload for `putSettings`. */
export function validateQuickTriggersInput(
  input: unknown,
  current?: FeishuQuickTriggerSettings,
): FeishuQuickTriggerSettings {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new HttpError(400, 'quickTriggers must be an object');
  }
  const obj = input as Record<string, unknown>;
  const base = resolveQuickTriggers({ quickTriggers: current });
  let enabled = base.enabled;
  if (obj.enabled !== undefined) {
    if (typeof obj.enabled !== 'boolean') {
      throw new HttpError(400, 'quickTriggers.enabled must be a boolean');
    }
    enabled = obj.enabled;
  }

  let phrases = base.phrases;
  if (obj.phrases !== undefined) {
    if (!Array.isArray(obj.phrases)) {
      throw new HttpError(400, 'quickTriggers.phrases must be an array');
    }
    if (obj.phrases.length > MAX_QUICK_TRIGGER_PHRASES) {
      throw new HttpError(400, `quickTriggers.phrases may contain at most ${MAX_QUICK_TRIGGER_PHRASES} entries`);
    }
    const seen = new Set<string>();
    const nextPhrases: string[] = [];
    for (const item of obj.phrases) {
      if (typeof item !== 'string') {
        throw new HttpError(400, 'quickTriggers.phrases entries must be strings');
      }
      const trimmed = item.trim();
      if (!trimmed || trimmed.length > MAX_QUICK_TRIGGER_PHRASE_LEN) {
        throw new HttpError(400, `quickTriggers.phrases entries must be 1-${MAX_QUICK_TRIGGER_PHRASE_LEN} characters`);
      }
      const dedupKey = trimmed.toLowerCase();
      if (!seen.has(dedupKey)) {
        seen.add(dedupKey);
        nextPhrases.push(trimmed);
      }
    }
    phrases = nextPhrases;
  }
  return { enabled, phrases };
}

/** Returns effective enrolled topic chats with backward-compatible empty default. */
export function resolveTopicChats(
  settings?: { topicChats?: readonly FeishuTopicChat[] },
): FeishuTopicChat[] {
  if (!Array.isArray(settings?.topicChats)) return [];
  const out: FeishuTopicChat[] = [];
  for (const value of settings.topicChats) {
    const c = asObject(value);
    if (typeof c.chatId !== 'string') continue;
    const chatId = c.chatId.trim();
    if (!chatId || !SAFE_CHAT_ID_RE.test(chatId) || [...chatId].length > 100) continue;
    out.push({
      chatId,
      ...(typeof c.name === 'string' && c.name.trim() ? { name: c.name.trim() } : {}),
      ...(typeof c.requireMention === 'boolean' ? { requireMention: c.requireMention } : {}),
    });
  }
  return out;
}

/** Validates and deduplicates `topicChats` settings payload for `putSettings`. */
export function validateTopicChatsInput(input: unknown): FeishuTopicChat[] {
  if (!Array.isArray(input)) {
    throw new HttpError(400, 'topicChats must be an array');
  }
  if (input.length > MAX_TOPIC_CHATS) {
    throw new HttpError(400, `topicChats may contain at most ${MAX_TOPIC_CHATS} entries`);
  }
  const byId = new Map<string, FeishuTopicChat>();
  for (const raw of input) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new HttpError(400, 'topicChats entries must be objects');
    }
    const obj = raw as Record<string, unknown>;
    if (typeof obj.chatId !== 'string') {
      throw new HttpError(400, 'topicChats[].chatId must be a string');
    }
    const chatId = obj.chatId.trim();
    if (!chatId || [...chatId].length > 100 || !SAFE_CHAT_ID_RE.test(chatId)) {
      throw new HttpError(400, 'invalid topicChats[].chatId');
    }
    let name: string | undefined;
    if (obj.name !== undefined) {
      if (typeof obj.name !== 'string' || obj.name.trim().length > 100) {
        throw new HttpError(400, 'topicChats[].name must be a string up to 100 characters');
      }
      const trimmedName = obj.name.trim();
      if (trimmedName) name = trimmedName;
    }
    let requireMention: boolean | undefined;
    if (obj.requireMention !== undefined) {
      if (typeof obj.requireMention !== 'boolean') {
        throw new HttpError(400, 'topicChats[].requireMention must be a boolean');
      }
      requireMention = obj.requireMention;
    }
    byId.set(chatId, {
      chatId,
      ...(name !== undefined ? { name } : {}),
      ...(requireMention !== undefined ? { requireMention } : {}),
    });
  }
  return [...byId.values()];
}

/** Strips leading whitespace and leading Feishu `@_user_N` mention placeholders. */
export function stripLeadingMentions(text: string): string {
  return text.replace(LEADING_MENTIONS_RE, '').replace(/^[\s\u3000]+/, '');
}

/**
 * Pure quick-trigger matcher.
 * Strictly returns `{ matched: false }` unless `settings.quickTriggers.enabled === true`.
 * Requires end-of-string, whitespace, or punctuation boundary immediately after the phrase.
 */
export function matchQuickTrigger(
  text: string,
  settings?: { quickTriggers?: FeishuQuickTriggerSettings } | Partial<FeishuQuickTriggerSettings>,
): QuickTriggerMatch {
  const cfg = resolveQuickTriggers(settings);
  if (!cfg.enabled || cfg.phrases.length === 0) return { matched: false };

  const cleaned = stripLeadingMentions(text).trimEnd();
  if (!cleaned) return { matched: false };

  const sortedPhrases = [...cfg.phrases].sort((a, b) => b.length - a.length);
  const lowered = cleaned.toLowerCase();

  for (const phrase of sortedPhrases) {
    if (!phrase) continue;
    if (!lowered.startsWith(phrase.toLowerCase())) continue;
    const after = cleaned.slice(phrase.length);
    if (after.length === 0) {
      return { matched: true, phrase, restText: '' };
    }
    if (WORD_CHAR_AFTER_PHRASE_RE.test(after)) continue;

    const restText = after.replace(LEADING_SEP_RE, '').trim();
    return { matched: true, phrase, restText };
  }

  return { matched: false };
}

function extractInlineTextFromPost(raw: string): { text: string; imageKeys: string[]; hasUnsupportedMedia: boolean } {
  const imageKeys: string[] = [];
  let hasUnsupportedMedia = false;
  const addKey = (key: unknown) => {
    if (typeof key !== 'string') return;
    const trimmed = key.trim();
    if (SAFE_RESOURCE_KEY_RE.test(trimmed) && !imageKeys.includes(trimmed)) imageKeys.push(trimmed);
  };
  const trimmed = raw.trim();
  if (trimmed.startsWith('{')) {
    try {
      const root = asObject(JSON.parse(trimmed));
      const localized = Array.isArray(root.content)
        ? root
        : asObject(root.zh_cn ?? root.en_us ?? root.ja_jp ?? Object.values(root).find(v => Array.isArray(asObject(v).content)));
      if (Array.isArray(localized.content)) {
        const lines: string[] = [];
        if (typeof localized.title === 'string' && localized.title.trim()) lines.push(localized.title.trim());
        for (const para of localized.content) {
          if (!Array.isArray(para)) continue;
          const parts: string[] = [];
          for (const node of para) {
            const el = asObject(node);
            const tag = typeof el.tag === 'string' ? el.tag : '';
            if (tag === 'text' || tag === 'md') {
              if (typeof el.text === 'string') parts.push(el.text);
            } else if (tag === 'a') {
              const label = typeof el.text === 'string' ? el.text.trim() : '';
              const href = typeof el.href === 'string' ? el.href.trim() : '';
              if (label && href && label !== href) parts.push(`[${label}](${href})`);
              else if (label || href) parts.push(label || href);
            } else if (tag === 'at') {
              const name = typeof el.user_name === 'string' && el.user_name.trim() ? el.user_name.trim() : String(el.user_id ?? '');
              if (name) parts.push(`@${name}`);
            } else if (tag === 'code_block') {
              const lang = typeof el.language === 'string' ? el.language.trim() : '';
              const code = typeof el.text === 'string' ? el.text : '';
              if (code) parts.push(`\n\`\`\`${lang}\n${code}\n\`\`\`\n`);
            } else if (tag === 'img') {
              addKey(el.image_key);
            } else if (tag === 'media' || tag === 'file') {
              hasUnsupportedMedia = true;
            }
          }
          const line = parts.join('');
          if (line.trim() || parts.length === 0) lines.push(line);
        }
        return { text: lines.join('\n').trim(), imageKeys, hasUnsupportedMedia };
      }
    } catch {
      // Fall through to rendered text parsing.
    }
  }
  let text = raw;
  text = text.replace(/!\[[^\]]*\]\((img_[\w-]+)\)/g, (_, key: string) => { addKey(key); return ''; });
  text = text.replace(/\[(?:image|img)\s*:\s*(img_[\w-]+)\]/gi, (_, key: string) => { addKey(key); return ''; });
  text = text.replace(/<img\s+[^>]*key=["']?(img_[\w-]+)["']?[^>]*\/?>/gi, (_, key: string) => { addKey(key); return ''; });
  if (RENDERED_ATTACHMENT_RE.test(raw)) hasUnsupportedMedia = true;
  return { text: text.trim(), imageKeys, hasUnsupportedMedia };
}

function extractImageKeyLocal(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('{')) {
    try {
      const parsed = asObject(JSON.parse(trimmed));
      if (typeof parsed.image_key === 'string' && SAFE_RESOURCE_KEY_RE.test(parsed.image_key.trim())) {
        return parsed.image_key.trim();
      }
      return null;
    } catch {
      // Fall through.
    }
  }
  for (const re of [/!\[[^\]]*\]\((img_[\w-]+)\)/, /\[(?:image|img)\s*:\s*(img_[\w-]+)\]/i, /\b(img_[\w-]+)\b/]) {
    const m = re.exec(trimmed);
    if (m && SAFE_RESOURCE_KEY_RE.test(m[1])) return m[1];
  }
  return null;
}

function extractInteractiveCardText(raw: string): string {
  try {
    const parsed = asObject(JSON.parse(raw));
    const chunks: string[] = [];
    const headerTitle = asObject(asObject(parsed.header).title).content;
    if (typeof headerTitle === 'string' && headerTitle.trim()) chunks.push(headerTitle.trim());
    const walk = (nodes: unknown, depth: number) => {
      if (depth > 6 || !Array.isArray(nodes)) return;
      for (const item of nodes) {
        const el = asObject(item);
        if (typeof el.content === 'string' && el.content.trim()) chunks.push(el.content.trim());
        else if (typeof el.text === 'string' && el.text.trim()) chunks.push(el.text.trim());
        else if (typeof asObject(el.text).content === 'string' && asObject(el.text).content.trim()) {
          chunks.push(String(asObject(el.text).content).trim());
        }
        if (Array.isArray(el.elements)) walk(el.elements, depth + 1);
        if (Array.isArray(el.columns)) walk(el.columns, depth + 1);
      }
    };
    walk(asObject(parsed.body).elements ?? parsed.elements, 0);
    return chunks.join('\n').trim();
  } catch {
    return raw.trim();
  }
}

/**
 * Parses `GET /open-apis/im/v1/messages/<id>` response into structured quoted context for quick-trigger prompts.
 */
export function parseQuotedMessageContext(
  output: string,
  fallbackMessageId: string,
): QuotedMessageContext | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(output);
  } catch {
    return null;
  }
  const root = asObject(parsed);
  if (root.ok === false) return null;
  const data = asObject(root.data);
  const single = asObject(data.message ?? data.item ?? root.message ?? root.item);
  const items = Array.isArray(data.items)
    ? data.items
    : Array.isArray(root.items)
      ? root.items
      : Object.keys(single).length > 0
        ? [single]
        : data.message_id
          ? [data]
          : root.message_id
            ? [root]
            : [];
  const item = asObject(items[0]);
  if (Object.keys(item).length === 0) return null;

  const messageId = typeof item.message_id === 'string' && MESSAGE_ID_RE.test(item.message_id)
    ? item.message_id
    : fallbackMessageId;
  const msgType = typeof (item.msg_type ?? item.message_type) === 'string'
    ? String(item.msg_type ?? item.message_type)
    : 'text';
  const rawBody = typeof asObject(item.body).content === 'string'
    ? String(asObject(item.body).content)
    : typeof item.content === 'string'
      ? item.content
      : '';

  let text = '';
  if (msgType === 'text') {
    if (rawBody.trimStart().startsWith('{')) {
      try {
        const inner = asObject(JSON.parse(rawBody));
        text = typeof inner.text === 'string' ? inner.text.trim() : rawBody.trim();
      } catch {
        text = rawBody.trim();
      }
    } else {
      text = rawBody.trim();
    }
  } else if (msgType === 'post') {
    text = extractInlineTextFromPost(rawBody).text;
  } else if (msgType === 'interactive') {
    text = extractInteractiveCardText(rawBody);
  } else {
    text = rawBody.trim();
  }

  const clippedText = text.length > 4_000 ? `${text.slice(0, 4_000)}…` : text;
  const senderObj = asObject(item.sender);
  const senderId = typeof senderObj.id === 'string' && senderObj.id.trim()
    ? senderObj.id.trim()
    : typeof asObject(senderObj.sender_id).open_id === 'string'
      ? String(asObject(senderObj.sender_id).open_id).trim()
      : typeof item.sender_id === 'string' && item.sender_id.trim()
        ? item.sender_id.trim()
        : undefined;
  const senderType = typeof senderObj.sender_type === 'string' && senderObj.sender_type.trim()
    ? senderObj.sender_type.trim()
    : typeof item.sender_type === 'string' && item.sender_type.trim()
      ? item.sender_type.trim()
      : undefined;

  return {
    messageId,
    text: clippedText,
    ...(senderId ? { senderId } : {}),
    ...(senderType ? { senderType } : {}),
    ...(msgType ? { msgType } : {}),
  };
}

/** Composes the prompt & thread title for a quick-trigger spawned conversation. */
export function composeQuickTriggerPrompt(
  phrase: string,
  restText: string,
  quoted: QuotedMessageContext | null,
): { prompt: string; title: string } {
  const instruction = restText ? `${phrase}：${restText}` : phrase;
  if (quoted && (quoted.text || quoted.messageId)) {
    const headerLines = [`消息ID: ${quoted.messageId}`];
    if (quoted.senderId) headerLines.push(`发送者: ${quoted.senderId}`);
    const body = quoted.text ? `\n内容:\n${quoted.text}` : '';
    const prompt = `[引用消息]\n${headerLines.join('\n')}${body}\n\n[指令]\n${instruction}`;
    const hint = restText || quoted.text.replace(/\s+/g, ' ').trim();
    const rawTitle = hint ? `${phrase} · ${hint}` : phrase;
    return { prompt, title: rawTitle.slice(0, 40) };
  }
  return {
    prompt: instruction,
    title: instruction.replace(/\s+/g, ' ').trim().slice(0, 40) || phrase,
  };
}

function parseMentions(raw: unknown): InboundMention[] {
  let list: unknown = raw;
  if (typeof raw === 'string' && raw.trim()) {
    try { list = JSON.parse(raw); } catch { list = []; }
  }
  if (!Array.isArray(list)) return [];
  const out: InboundMention[] = [];
  for (const entry of list) {
    const m = asObject(entry);
    const idObj = asObject(m.id);
    const openId = typeof idObj.open_id === 'string'
      ? idObj.open_id
      : typeof m.open_id === 'string'
        ? m.open_id
        : typeof m.openId === 'string'
          ? m.openId
          : typeof m.id === 'string'
            ? m.id
            : undefined;
    const key = typeof m.key === 'string' ? m.key : undefined;
    const name = typeof m.name === 'string' ? m.name : undefined;
    if (key || openId || name) {
      out.push({
        ...(key ? { key } : {}),
        ...(openId ? { openId } : {}),
        ...(name ? { name } : {}),
      });
    }
  }
  return out;
}

/** Parses a Feishu `chat_type === 'group'` inbound message event (separate from DM `inboundOf`). */
export function groupInboundOf(line: unknown): GroupInbound | null {
  const row = asObject(line);
  const header = asObject(row.header);
  const eventType = row.type ?? header.event_type;
  if (eventType && eventType !== 'im.message.receive_v1') return null;

  const event = asObject(row.event);
  const hasRaw = Object.keys(event).length > 0;
  const m = hasRaw
    ? {
        ...asObject(event.message),
        sender_id: asObject(asObject(event.sender).sender_id).open_id,
        sender_type: asObject(event.sender).sender_type,
      }
    : row;

  const messageId = m.message_id ?? m.id;
  const sender = typeof m.sender_id === 'string' ? m.sender_id : asObject(m.sender_id).open_id;
  if (
    typeof messageId !== 'string'
    || !MESSAGE_ID_RE.test(messageId)
    || typeof m.chat_id !== 'string'
    || !m.chat_id.trim()
    || typeof sender !== 'string'
    || !sender.trim()
  ) {
    return null;
  }
  if (m.chat_type !== 'group') return null;
  if (m.sender_type !== undefined && m.sender_type !== 'user') return null;

  const parent = [m.reply_to, m.parent_id, m.root_id].find(v => typeof v === 'string' && MESSAGE_ID_RE.test(v)) ?? null;
  const rootId = typeof m.root_id === 'string' && MESSAGE_ID_RE.test(m.root_id) ? m.root_id : null;
  const feishuThreadId = typeof m.thread_id === 'string' && m.thread_id.trim() ? m.thread_id.trim() : null;
  const mentions = parseMentions(m.mentions);
  const kind = typeof (m.message_type ?? m.msg_type) === 'string' ? String(m.message_type ?? m.msg_type) : undefined;
  const rawContent = typeof m.content === 'string' ? m.content : '';

  const base = {
    messageId,
    chatId: m.chat_id,
    chatType: 'group' as const,
    sender,
    parent,
    rootId,
    feishuThreadId,
    mentions,
  };

  if (kind === 'image') {
    const key = extractImageKeyLocal(rawContent);
    if (!key) return { ...base, text: '', messageType: 'image', unsupportedType: 'image' };
    return { ...base, text: '', messageType: 'image', images: [key] };
  }

  if (kind === 'post') {
    const extracted = extractInlineTextFromPost(rawContent);
    if (!extracted.text && extracted.imageKeys.length === 0 && extracted.hasUnsupportedMedia) {
      return { ...base, text: '', messageType: 'post', unsupportedType: 'media' };
    }
    return {
      ...base,
      text: extracted.text,
      messageType: 'post',
      ...(extracted.imageKeys.length ? { images: extracted.imageKeys } : {}),
      ...(extracted.hasUnsupportedMedia ? { partialUnsupported: '视频或文件' } : {}),
    };
  }

  if (kind !== undefined && kind !== 'text') {
    return { ...base, text: '', messageType: kind, unsupportedType: kind };
  }

  let text = rawContent;
  if (hasRaw && kind === 'text' && text.trimStart().startsWith('{')) {
    try {
      const inner = JSON.parse(text);
      text = typeof inner.text === 'string' ? inner.text : text;
    } catch {
      // Already plain text.
    }
  }
  return { ...base, text };
}

function parseTopicControlCommand(text: string): 'opt_in' | 'opt_out' | null {
  const cleaned = stripLeadingMentions(text).trim();
  const normalized = cleaned.startsWith('／') ? `/${cleaned.slice(1)}` : cleaned;
  const match = /^(\/[^\s\u3000]+)(?:[\s\u3000]+([\s\S]*))?$/.exec(normalized);
  if (!match) return null;
  const cmd = match[1].toLowerCase();
  const rest = (match[2] ?? '').trim().toLowerCase();
  if (cmd !== '/topics' && cmd !== '/话题群') return null;
  if (!rest || rest === 'on' || rest === '开' || rest === '开启') return 'opt_in';
  if (rest === 'off' || rest === '关' || rest === '关闭') return 'opt_out';
  return null;
}

function hasStructuredBotMention(mentions: readonly InboundMention[], botOpenId?: string): boolean {
  if (mentions.length === 0) return false;
  if (botOpenId) {
    const withOpenId = mentions.filter(m => Boolean(m.openId));
    if (withOpenId.length > 0) {
      return withOpenId.some(m => m.openId === botOpenId);
    }
  }
  return mentions.some(m => Boolean(m.key || m.openId || m.name));
}

/**
 * Strict owner-only opt-in gate for group inbound events.
 * Non-owner messages and unenrolled groups are dropped silently (`action: 'drop'`).
 */
export function evaluateGroupInbound(
  inbound: GroupInbound | Record<string, unknown>,
  settings: { owner: string; topicChats?: readonly FeishuTopicChat[] },
  botOpenId?: string,
): GroupInboundDecision {
  const raw = asObject(inbound);
  const chatType = (inbound as GroupInbound).chatType ?? raw.chat_type;
  if (chatType !== 'group') return { action: 'drop', reason: 'not_group' };

  const rawSender = raw.sender_id;
  const sender = typeof (inbound as GroupInbound).sender === 'string'
    ? (inbound as GroupInbound).sender
    : typeof rawSender === 'string' ? rawSender : asObject(rawSender).open_id;
  const chatId = typeof (inbound as GroupInbound).chatId === 'string'
    ? (inbound as GroupInbound).chatId
    : String(raw.chat_id ?? '');
  const messageId = typeof (inbound as GroupInbound).messageId === 'string'
    ? (inbound as GroupInbound).messageId
    : String(raw.message_id ?? raw.id ?? '');
  const rootId = typeof (inbound as GroupInbound).rootId === 'string'
    ? (inbound as GroupInbound).rootId
    : typeof raw.root_id === 'string' ? raw.root_id : null;
  const feishuThreadId = typeof (inbound as GroupInbound).feishuThreadId === 'string'
    ? (inbound as GroupInbound).feishuThreadId
    : typeof raw.thread_id === 'string' ? raw.thread_id : null;
  let text = typeof (inbound as GroupInbound).text === 'string'
    ? (inbound as GroupInbound).text
    : typeof raw.text === 'string' ? raw.text : typeof raw.content === 'string' ? raw.content : '';
  if (text.trimStart().startsWith('{')) {
    try {
      const content = asObject(JSON.parse(text));
      if (typeof content.text === 'string') text = content.text;
    } catch {
      // Flat CLI rendering may already be literal text.
    }
  }
  const mentions = parseMentions((inbound as GroupInbound).mentions ?? raw.mentions);

  if (!settings.owner || sender !== settings.owner) {
    return { action: 'drop', reason: 'not_owner' };
  }

  const control = parseTopicControlCommand(text);
  if (control === 'opt_in') return { action: 'opt_in', chatId };
  if (control === 'opt_out') return { action: 'opt_out', chatId };

  const enrolled = resolveTopicChats(settings).find(c => c.chatId === chatId);
  if (!enrolled) return { action: 'drop', reason: 'group_not_enrolled' };

  if (enrolled.requireMention === true && !hasStructuredBotMention(mentions, botOpenId)) {
    return { action: 'drop', reason: 'mention_required' };
  }

  const topicKey = feishuThreadId || rootId || messageId;
  // Every accepted group message is answered in its topic. For a new root, `messageId` is the anchor.
  const inThread = true;
  const cleanedText = stripLeadingMentions(text);
  return {
    action: 'accept',
    chat: enrolled,
    topicKey,
    inThread,
    cleanedText,
  };
}

/**
 * Verifies card callback authorization across DM and enrolled topic groups.
 * Rejects non-owner presses and presses originating from unenrolled groups.
 */
export function authorizeCardActionChat(
  action: { operatorId: string; chatId: string; chatType?: 'p2p' | 'group' },
  settings: { owner: string; topicChats?: readonly FeishuTopicChat[] },
  knownDmChats: ReadonlySet<string>,
): CardActionAuthResult {
  if (!settings.owner || action.operatorId !== settings.owner) {
    return { allowed: false, reason: 'not_owner' };
  }
  const chatId = action.chatId.trim();
  if (!chatId) {
    return { allowed: true, scope: 'dm' };
  }
  if (action.chatType === 'p2p') {
    return { allowed: true, scope: 'dm' };
  }
  if (action.chatType !== 'group' && knownDmChats.has(chatId)) {
    return { allowed: true, scope: 'dm' };
  }
  if (resolveTopicChats(settings).some(c => c.chatId === chatId)) {
    return { allowed: true, scope: 'topic_group' };
  }
  return { allowed: false, reason: 'chat_not_allowed' };
}

/** Bounded persisted LRU mapping `${chatId}:${topicKey}` -> Workbench threadId. */
export class TopicThreadStore {
  constructor(
    private readonly store: Store,
    private readonly maxEntries = MAX_TOPIC_THREAD_BINDINGS,
  ) {}

  static makeKey(chatId: string, topicKey: string): string {
    return `${chatId}:${topicKey}`;
  }

  private loadEntries(): TopicThreadBinding[] {
    const saved = this.store.hubSetting<unknown>(TOPIC_THREADS_SETTING_KEY, {});
    const meta = asObject(this.store.hubSetting<unknown>(TOPIC_THREAD_META_SETTING_KEY, {}));
    const rows: unknown[] = Array.isArray(asObject(saved).entries)
      ? asObject(saved).entries as unknown[]
      : Object.entries(asObject(saved)).map(([key, value]) => ({ key, ...(asObject(value)), ...(typeof value === 'string' ? { threadId: value } : {}) }));

    const byKey = new Map<string, TopicThreadBinding>();
    for (const row of rows) {
      const obj = asObject(row);
      const key = typeof obj.key === 'string' ? obj.key : '';
      const threadId = typeof obj.threadId === 'string' ? obj.threadId : '';
      const colon = key.indexOf(':');
      if (!key || colon <= 0 || !threadId) continue;
      const chatId = typeof obj.chatId === 'string' && obj.chatId ? obj.chatId : key.slice(0, colon);
      const topicKey = typeof obj.topicKey === 'string' && obj.topicKey ? obj.topicKey : key.slice(colon + 1);
      const extra = asObject(meta[key]);
      const rootMessageId = typeof obj.rootMessageId === 'string'
        ? obj.rootMessageId
        : typeof extra.rootMessageId === 'string' ? extra.rootMessageId : '';
      const inThread = typeof obj.inThread === 'boolean'
        ? obj.inThread
        : typeof extra.inThread === 'boolean' ? extra.inThread : true;
      const updatedAt = typeof obj.updatedAt === 'number'
        ? obj.updatedAt
        : typeof extra.updatedAt === 'number' ? extra.updatedAt : 0;
      byKey.set(key, { key, chatId, topicKey, threadId, rootMessageId, inThread, updatedAt });
    }
    return [...byKey.values()];
  }

  private saveEntries(entries: TopicThreadBinding[]): void {
    const limit = Math.max(1, this.maxEntries);
    const trimmed = entries.length > limit ? entries.slice(entries.length - limit) : entries;
    const mapping: Record<string, string> = {};
    const meta: Record<string, { rootMessageId: string; inThread: boolean; updatedAt: number }> = {};
    for (const entry of trimmed) {
      mapping[entry.key] = entry.threadId;
      meta[entry.key] = {
        rootMessageId: entry.rootMessageId,
        inThread: entry.inThread,
        updatedAt: entry.updatedAt,
      };
    }
    // The primary setting is the simple bounded map promised by the settings contract.
    this.store.saveHubSetting(TOPIC_THREADS_SETTING_KEY, mapping);
    this.store.saveHubSetting(TOPIC_THREAD_META_SETTING_KEY, meta);
  }

  get(chatId: string, topicKey: string): TopicThreadBinding | null {
    const key = TopicThreadStore.makeKey(chatId, topicKey);
    const entries = this.loadEntries();
    const idx = entries.findIndex(e => e.key === key);
    if (idx < 0) return null;
    const [entry] = entries.splice(idx, 1);
    entries.push(entry);
    this.saveEntries(entries);
    return entry;
  }

  set(
    binding: Omit<TopicThreadBinding, 'key' | 'updatedAt'> & { updatedAt?: number },
  ): TopicThreadBinding {
    const key = TopicThreadStore.makeKey(binding.chatId, binding.topicKey);
    const next: TopicThreadBinding = {
      key,
      chatId: binding.chatId,
      topicKey: binding.topicKey,
      threadId: binding.threadId,
      rootMessageId: binding.rootMessageId,
      inThread: binding.inThread,
      updatedAt: binding.updatedAt ?? Date.now(),
    };
    const entries = this.loadEntries().filter(e => e.key !== key);
    entries.push(next);
    this.saveEntries(entries);
    return next;
  }

  delete(chatId: string, topicKey: string): void {
    const key = TopicThreadStore.makeKey(chatId, topicKey);
    const entries = this.loadEntries().filter(e => e.key !== key);
    this.saveEntries(entries);
  }

  findByThreadId(threadId: string): TopicThreadBinding | null {
    const entries = this.loadEntries();
    for (let i = entries.length - 1; i >= 0; i--) {
      if (entries[i].threadId === threadId) return entries[i];
    }
    return null;
  }

  findEnrolledByThreadId(
    threadId: string,
    settings: { topicChats?: readonly FeishuTopicChat[] },
  ): TopicThreadBinding | null {
    const enrolledIds = new Set(resolveTopicChats(settings).map(c => c.chatId));
    if (enrolledIds.size === 0) return null;
    const entries = this.loadEntries();
    for (let i = entries.length - 1; i >= 0; i--) {
      const item = entries[i];
      if (item.threadId === threadId && enrolledIds.has(item.chatId)) return item;
    }
    return null;
  }

  list(): TopicThreadBinding[] {
    return this.loadEntries();
  }
}

/** Bounded persisted registry of owner DM chat IDs so card callbacks can distinguish DM vs unenrolled groups. */
export class DmChatRegistry {
  constructor(
    private readonly store: Store,
    private readonly maxEntries = MAX_DM_CHATS,
  ) {}

  load(): Set<string> {
    const saved = this.store.hubSetting<{ chatIds?: unknown }>(DM_CHATS_SETTING_KEY, {});
    if (!Array.isArray(saved.chatIds)) return new Set();
    return new Set(saved.chatIds.filter((v): v is string => typeof v === 'string' && v.trim().length > 0));
  }

  record(chatId: string): void {
    const trimmed = chatId.trim();
    if (!trimmed) return;
    const list = [...this.load()].filter(id => id !== trimmed);
    list.push(trimmed);
    const bounded = list.length > this.maxEntries ? list.slice(list.length - this.maxEntries) : list;
    this.store.saveHubSetting(DM_CHATS_SETTING_KEY, { chatIds: bounded });
  }
}

/** Persists DM quick-trigger threads so their reply chains never become the owner's active DM thread. */
export class QuickThreadRegistry {
  constructor(private readonly store: Store, private readonly maxEntries = MAX_TOPIC_THREAD_BINDINGS) {}

  private load(): Record<string, { rootMessageId?: string; at?: number }> {
    const saved = this.store.hubSetting<unknown>(QUICK_THREADS_SETTING_KEY, {});
    return asObject(saved) as Record<string, { rootMessageId?: string; at?: number }>;
  }

  has(threadId: string): boolean {
    return Boolean(threadId && Object.prototype.hasOwnProperty.call(this.load(), threadId));
  }

  remember(threadId: string, rootMessageId: string): void {
    if (!threadId) return;
    const entries = Object.entries(this.load()).filter(([id]) => id !== threadId);
    entries.push([threadId, { rootMessageId, at: Date.now() }]);
    const bounded = entries.length > this.maxEntries ? entries.slice(entries.length - this.maxEntries) : entries;
    this.store.saveHubSetting(QUICK_THREADS_SETTING_KEY, Object.fromEntries(bounded));
  }
}
