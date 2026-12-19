import { execFile, spawn, type ChildProcess } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { isAbsolute, join, resolve, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { mergeQuestionCompanions, questionAnswerValues } from './adapters/questions.js';
import type { ApprovalDecision, PermissionOption, UserQuestion } from './adapters/types.js';
import { MAX_IMAGE_BYTES, MAX_IMAGES, sniffImageType } from './attachments.js';
import { larkProcess } from './channels/lark.js';
import { turnAnswer } from './coordination.js';
import { HttpError } from './errors.js';
import type { StoredEvent } from './events.js';
import {
  FeishuParityLedger,
  formatGoalAwareThreadTitle,
  formatGoalContextNote,
  resolveMirrorTarget,
  summarizeWebInputResolution,
} from './feishu-parity.js';
import {
  DmChatRegistry,
  TopicThreadStore,
  authorizeCardActionChat,
  composeQuickTriggerPrompt,
  evaluateGroupInbound,
  groupInboundOf,
  matchQuickTrigger,
  parseQuotedMessageContext,
  QuickThreadRegistry,
  resolveQuickTriggers,
  resolveTopicChats,
  validateQuickTriggersInput,
  validateTopicChatsInput,
  type FeishuQuickTriggerSettings,
  type FeishuTopicChat,
  type GroupInbound,
  type GroupInboundDecision,
  type QuotedMessageContext,
} from './feishu-triggers.js';
import {
  approvalOptionLabel,
  buildAnswerCard,
  buildApprovalCard,
  buildHelpCard,
  buildInputCard,
  buildNoticeCard,
  buildProgressCard,
  buildProgressSettledCard,
  buildResolvedApprovalCard,
  buildResolvedInputCard,
  buildSensitiveFallbackCard,
  buildStatusCard,
  buildStopConfirmCard,
  buildThreadListCard,
  clipRunes,
  maskFeishuEmails,
  maskFeishuSecrets,
  oneLine,
  type RenderedFeishuCard,
  type ThreadListItem,
} from './feishu-chat-cards.js';
import { turnOrigin, turnOutcome } from './lifecycle.js';
import type { OwnerCardUrlSigner } from './card-auth.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';

/** Talking to LoopX from Feishu: one private chat with a bot of its own, continuous sessions, live cards and interactive approvals. */
export interface FeishuSettings {
  enabled: boolean;
  agent: string;
  cwd: string;
  /** The only Feishu user (open_id) whose messages are heard. */
  owner: string;
  /** Also send back turns that were started on the web, in threads that began in Feishu. */
  echoWeb: boolean;
  /** Opt-in phrase shortcuts that spawn an isolated conversation. Off unless explicitly enabled. */
  quickTriggers?: FeishuQuickTriggerSettings;
  /** Owner-approved group chats where each topic is bound to its own Workbench thread. Empty means DM-only. */
  topicChats?: FeishuTopicChat[];
}
export type FeishuRealtime = 'off' | 'connecting' | 'live' | 'console-off' | 'busy-elsewhere' | 'unavailable' | 'error';
export interface FeishuRecord {
  key: string;
  at: string;
  direction: 'in' | 'out';
  threadId: string | null;
  title: string;
  result: 'received' | 'sent' | 'failed' | 'dropped';
  reason: string | null;
}
/** `create` makes the bot; `login` signs the person in once, which is how their own open_id becomes known. */
export interface FeishuSetup { state: 'idle' | 'waiting' | 'done' | 'failed'; url: string | null; reason: string | null; kind: 'create' | 'login' | null }

/** The bot gets its own lark-cli profile so it never shares an app (and its event connection) with another tool. */
export const FEISHU_PROFILE = 'loopx-workbench';
const ACTIVE_THREAD_SETTING_KEY = 'feishu.activeThread';
const defaults: FeishuSettings = { enabled: false, agent: '', cwd: '', owner: '', echoWeb: false };
const MAX_INBOUND = 8_000;
const SETUP_TIMEOUT_MS = 10 * 60_000;
const DEFAULT_PROGRESS_DELAY_MS = 2_000;
const DEFAULT_PROGRESS_THROTTLE_MS = 3_500;
const RECENT_CLOSED_TTL_MS = 10 * 60_000;
const MAX_BOUNDED_CACHE = 500;
const MESSAGE_ID_RE = /^om_[\w-]+$/;
const SAFE_RESOURCE_KEY_RE = /^[A-Za-z0-9_-]{2,128}$/;
/** How long one message waits for the message it quotes before it goes on without that. */
const DEFAULT_LOOKUP_TIMEOUT_MS = 5_000;
const object = (v: unknown): Record<string, any> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {};

export interface FeishuChatOptions {
  executable?: string;
  env?: NodeJS.ProcessEnv;
  timeoutMs?: number;
  retryMs?: number;
  setupTimeoutMs?: number;
  progressDelayMs?: number;
  progressThrottleMs?: number;
  lookupTimeoutMs?: number;
  now?: () => number;
  /** Signs thread links only after the target has been confirmed as the owner's p2p DM. */
  signOwnerUrl?: OwnerCardUrlSigner;
  /** A waiting or failure notice this chat was to deliver, but could not: another channel may say it. */
  onCarryFailed?: (ev: StoredEvent) => void;
}

export interface Inbound {
  messageId: string;
  chatId: string;
  text: string;
  sender: string;
  parent: string | null;
  images?: string[];
  messageType?: string;
  unsupportedType?: string;
  /** Attachments of a rich-text message that could not be read while its words and images could. */
  partialUnsupported?: string;
}

export interface CardActionEvent {
  eventId: string;
  operatorId: string;
  messageId: string;
  chatId: string;
  /** Present when the callback envelope supplies a recognized chat type; absent on older flat CLI events. */
  chatType?: 'p2p' | 'group';
  token: string;
  actionTag: string;
  actionName: string;
  actionValue: Record<string, unknown>;
  formValue: Record<string, unknown>;
  inputValue: string;
  option: string;
  options: string[];
  actionId: string;
}

type RunErrorKind = 'cli_missing' | 'timeout' | 'sensitive_rejected' | 'card_rejected' | 'cli_failed';

class CliRunError extends Error {
  constructor(readonly kind: RunErrorKind) {
    super(kind === 'card_rejected' || kind === 'sensitive_rejected' ? 'cli_failed' : kind);
  }
}

interface TurnProgress {
  turnId: string;
  threadId: string;
  targetMessageId: string;
  title: string;
  startedAt: number;
  phase: 'starting' | 'thinking' | 'tool' | 'responding' | 'waiting';
  toolCount: number;
  recentSteps: string[];
  progressMessageId: string | null;
  delayTimer: NodeJS.Timeout | null;
  throttleTimer: NodeJS.Timeout | null;
  lastUpdateAt: number;
  dirty: boolean;
  ownerDm: boolean;
  ended: boolean;
  sending: Promise<void>;
}

interface TrackedApprovalCard {
  approvalId: string;
  threadId: string;
  turnId: string;
  threadTitle: string;
  title: string;
  options: PermissionOption[];
  cardMessageId: string | null;
  sending: Promise<void>;
  /** The card was created for a confirmed owner p2p target. */
  ownerDm: boolean;
  resolvedLocally: boolean;
  closed: boolean;
  at: number;
}

interface TrackedInputCard {
  inputId: string;
  threadId: string;
  turnId: string;
  threadTitle: string;
  title: string;
  kind: 'question' | 'plan';
  plan?: string;
  questions: UserQuestion[];
  cardMessageId: string | null;
  sending: Promise<void>;
  /** The card was created for a confirmed owner p2p target. */
  ownerDm: boolean;
  resolvedLocally: boolean;
  closed: boolean;
  at: number;
}

interface RecentlyClosedCard {
  kind: 'approval' | 'input';
  threadId: string;
  label: string;
  at: number;
}

const UNSUPPORTED_TYPE_LABELS: Record<string, string> = {
  audio: '语音',
  video: '视频',
  media: '视频/媒体',
  file: '文件附件',
  sticker: '表情包',
  share_chat: '群名片',
  share_user: '用户名片',
  merge_forward: '合并转发消息',
  interactive: '卡片消息',
  location: '位置',
};

function trimBoundedSet(set: Set<string>, limit = MAX_BOUNDED_CACHE): void {
  while (set.size > limit) {
    const first = set.values().next().value;
    if (first === undefined) break;
    set.delete(first);
  }
}

function trimBoundedMap<T>(map: Map<string, T>, limit = MAX_BOUNDED_CACHE): void {
  while (map.size > limit) {
    const first = map.keys().next().value;
    if (first === undefined) break;
    map.delete(first);
  }
}

/** Pull the first message_id out of a send response, whichever envelope the CLI wrapped it in. */
export function sentMessageId(output: string): string | null {
  let value: unknown;
  try { value = JSON.parse(output); } catch { return null; }
  const walk = (v: unknown, depth: number): string | null => {
    if (depth > 4) return null;
    const o = object(v);
    if (typeof o.message_id === 'string' && o.message_id.startsWith('om_')) return o.message_id;
    for (const child of Object.values(o)) { const found = walk(child, depth + 1); if (found) return found; }
    return null;
  };
  return walk(value, 0);
}

/** Whether `lark-cli event schema im.message.receive_v1 --json` says its lines name the message a reply quotes. */
export function eventSchemaNamesQuote(output: string): boolean {
  try {
    const properties = object(object(object(JSON.parse(output)).resolved_output_schema).properties);
    return ['reply_to', 'parent_id', 'root_id'].some(key => properties[key] !== undefined && properties[key] !== false);
  } catch {
    return false;
  }
}

/** What a message lookup says about the message a reply quotes: its id, or that there is none. */
export type QuotedLookup = { quoted: string | null } | 'unknown';
type QuoteTarget = { kind: 'bound'; threadId: string } | { kind: 'none' | 'unknown' | 'gone' };

interface GroupCommandScope {
  topicKey: string;
  threadId: string | null;
  rootMessageId: string;
  bindThread: (threadId: string) => void;
  clearThread: () => void;
}

interface TopicCardContext {
  chatId: string;
  topicKey: string;
  rootMessageId: string;
}

/**
 * Reads a `GET /open-apis/im/v1/messages/<id>` answer in either envelope. `unknown` is for an answer
 * that says nothing about that message: the message may still quote one, and acting on the active
 * conversation in its place could stop or approve the wrong work.
 */
export function quotedLookupOf(output: string): QuotedLookup {
  let value: unknown;
  try { value = JSON.parse(output); } catch { return 'unknown'; }
  let foundRecord = false;
  const walk = (v: unknown, depth: number): string | null => {
    if (depth > 5 || !v || typeof v !== 'object') return null;
    if (Array.isArray(v)) {
      for (const item of v.slice(0, 20)) { const found = walk(item, depth + 1); if (found) return found; }
      return null;
    }
    const o = v as Record<string, unknown>;
    if (typeof o.message_id === 'string' && MESSAGE_ID_RE.test(o.message_id)) foundRecord = true;
    for (const key of ['reply_to', 'upper_message_id', 'parent_id', 'root_id']) {
      if (typeof o[key] === 'string' && MESSAGE_ID_RE.test(o[key])) return o[key];
    }
    for (const child of Object.values(o)) { const found = walk(child, depth + 1); if (found) return found; }
    return null;
  };
  if (object(value).ok === false) return 'unknown';
  const quoted = walk(value, 0);
  return quoted || foundRecord ? { quoted } : 'unknown';
}

/** The message a reply quotes, when the lookup could tell. */
export function quotedMessageIdOf(output: string): string | null {
  const lookup = quotedLookupOf(output);
  return lookup === 'unknown' ? null : lookup.quoted;
}

function addSafeImageKey(list: string[], key: unknown): void {
  if (typeof key !== 'string') return;
  const trimmed = key.trim();
  if (!SAFE_RESOURCE_KEY_RE.test(trimmed)) return;
  if (!list.includes(trimmed)) list.push(trimmed);
}

const RENDERED_ATTACHMENT_RE = /\[(?:media|file|video|voice)\b|<(?:file|video|audio)\b/i;

/** Extracts text and embedded image keys from either raw Feishu `post` JSON or pre-rendered CLI text. */
export function extractPostContent(raw: string): { text: string; imageKeys: string[]; hasUnsupportedMedia: boolean } {
  const imageKeys: string[] = [];
  let hasUnsupportedMedia = false;
  const trimmed = raw.trim();

  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed);
      const root = object(parsed);
      const localized = Array.isArray(root.content)
        ? root
        : object(root.zh_cn ?? root.en_us ?? root.ja_jp ?? Object.values(root).find(v => Array.isArray(object(v).content)));
      if (Array.isArray(localized.content)) {
        const lines: string[] = [];
        if (typeof localized.title === 'string' && localized.title.trim()) {
          lines.push(localized.title.trim());
        }
        for (const para of localized.content) {
          if (!Array.isArray(para)) continue;
          const parts: string[] = [];
          for (const node of para) {
            const el = object(node);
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
              addSafeImageKey(imageKeys, el.image_key);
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
      // Fall through to pre-rendered post text parsing.
    }
  }

  // Pre-rendered post text from CLI may embed markdown image links or [image: img_xxx] placeholders.
  let text = raw;
  text = text.replace(/!\[[^\]]*\]\((img_[\w-]+)\)/g, (_, key: string) => {
    addSafeImageKey(imageKeys, key);
    return '';
  });
  text = text.replace(/\[(?:image|img)\s*:\s*(img_[\w-]+)\]/gi, (_, key: string) => {
    addSafeImageKey(imageKeys, key);
    return '';
  });
  text = text.replace(/<img\s+[^>]*key=["']?(img_[\w-]+)["']?[^>]*\/?>/gi, (_, key: string) => {
    addSafeImageKey(imageKeys, key);
    return '';
  });
  // A rendered video, voice or file attachment, such as `[Media: file_xxx]`, `[File]` or `<video key="..."/>`.
  if (RENDERED_ATTACHMENT_RE.test(raw)) hasUnsupportedMedia = true;
  return { text: text.trim(), imageKeys, hasUnsupportedMedia };
}

/** Extracts an image_key from raw Feishu image JSON or pre-rendered CLI content. */
export function extractImageKey(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('{')) {
    try {
      const parsed = object(JSON.parse(trimmed));
      if (typeof parsed.image_key === 'string' && SAFE_RESOURCE_KEY_RE.test(parsed.image_key.trim())) {
        return parsed.image_key.trim();
      }
      return null;
    } catch {
      // Fall through.
    }
  }
  const mdMatch = /!\[[^\]]*\]\((img_[\w-]+)\)/.exec(trimmed);
  if (mdMatch && SAFE_RESOURCE_KEY_RE.test(mdMatch[1])) return mdMatch[1];
  const bracketMatch = /\[(?:image|img)\s*:\s*(img_[\w-]+)\]/i.exec(trimmed);
  if (bracketMatch && SAFE_RESOURCE_KEY_RE.test(bracketMatch[1])) return bracketMatch[1];
  const bareMatch = /\b(img_[\w-]+)\b/.exec(trimmed);
  if (bareMatch && SAFE_RESOURCE_KEY_RE.test(bareMatch[1])) return bareMatch[1];
  return null;
}

function parseJsonObject(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw !== 'string' || !raw.trim()) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Record<string, unknown> : {};
  } catch {
    return {};
  }
}

/** Parses a `card.action.trigger` event from flat CLI output or raw Feishu callback envelope. */
export function cardActionOf(line: unknown): CardActionEvent | null {
  const row = object(line);
  const header = object(row.header);
  const eventType = row.type ?? header.event_type;
  if (eventType !== 'card.action.trigger') return null;

  const ev = object(row.event);
  const hasRaw = Object.keys(ev).length > 0;
  const operatorId = hasRaw
    ? String(object(ev.operator).open_id ?? '')
    : String(row.operator_id ?? '');
  const messageId = hasRaw
    ? String(object(ev.context).open_message_id ?? '')
    : String(row.message_id ?? '');
  const context = hasRaw ? object(ev.context) : {};
  const chatId = hasRaw
    ? String(context.open_chat_id ?? '')
    : String(row.chat_id ?? '');
  const rawChatType = hasRaw
    ? (context.chat_type ?? ev.chat_type)
    : (row.chat_type ?? row.chatType);
  const chatTypeValue = typeof rawChatType === 'string' ? rawChatType.toLowerCase() : '';
  const chatType = chatTypeValue === 'p2p' || chatTypeValue === 'group' ? chatTypeValue : undefined;
  if (!MESSAGE_ID_RE.test(messageId) || !operatorId) return null;

  const rawAction = hasRaw ? object(ev.action) : row;
  const actionTag = String(hasRaw ? (rawAction.tag ?? '') : (row.action_tag ?? ''));
  const actionName = String(hasRaw ? (rawAction.name ?? '') : (row.action_name ?? ''));
  const actionValue = parseJsonObject(hasRaw ? rawAction.value : row.action_value);
  const formValue = parseJsonObject(hasRaw ? rawAction.form_value : row.form_value);
  const inputValue = typeof (hasRaw ? rawAction.input_value : row.input_value) === 'string'
    ? String(hasRaw ? rawAction.input_value : row.input_value)
    : '';
  const option = typeof rawAction.option === 'string' ? rawAction.option : '';
  const optionsRaw = rawAction.options;
  const options = Array.isArray(optionsRaw)
    ? optionsRaw.map(String).filter(Boolean)
    : typeof optionsRaw === 'string' && optionsRaw.trim()
      ? optionsRaw.split(',').map(s => s.trim()).filter(Boolean)
      : [];
  const token = String(hasRaw ? (ev.token ?? '') : (row.token ?? ''));
  const eventId = String(header.event_id ?? row.event_id ?? '');
  const fingerprint = JSON.stringify({
    actionTag,
    actionName,
    actionValue,
    formValue,
    inputValue,
    option,
    options,
  });
  const actionId = createHash('sha1').update(fingerprint).digest('hex').slice(0, 16);
  return {
    eventId,
    operatorId,
    messageId,
    chatId,
    ...(chatType ? { chatType } : {}),
    token,
    actionTag,
    actionName,
    actionValue,
    formValue,
    inputValue,
    option,
    options,
    actionId,
  };
}

/** Splits a leading `/command` (or full-width `／command`) while preserving internal whitespace in `rest`. */
export function parseSlashCommand(text: string): { cmd: string; rest: string } | null {
  const leadingTrimmed = text.replace(/^[\s\u3000]+/, '');
  const normalized = leadingTrimmed.startsWith('／') ? `/${leadingTrimmed.slice(1)}` : leadingTrimmed;
  if (!normalized.startsWith('/')) return null;
  const match = /^(\/[^\s\u3000]+)(?:[\s\u3000]+([\s\S]*))?$/.exec(normalized);
  if (!match) return null;
  return { cmd: match[1].toLowerCase(), rest: (match[2] ?? '').trim() };
}

/** One incoming event line to a message we may act on; null for anything else. */
export function inboundOf(line: unknown): Inbound | null {
  const row = object(line);
  const header = object(row.header);
  const eventType = row.type ?? header.event_type;
  if (eventType && eventType !== 'im.message.receive_v1') return null;

  const event = object(row.event);
  const m = Object.keys(event).length
    ? { ...object(event.message), sender_id: object(event.sender).sender_id?.open_id, sender_type: object(event.sender).sender_type }
    : row;
  const messageId = m.message_id ?? m.id;
  const sender = typeof m.sender_id === 'string' ? m.sender_id : object(m.sender_id).open_id;
  if (typeof messageId !== 'string' || !MESSAGE_ID_RE.test(messageId) || typeof m.chat_id !== 'string' || typeof sender !== 'string') return null;
  if (m.chat_type !== 'p2p' || (m.sender_type !== undefined && m.sender_type !== 'user')) return null;
  const parent = [m.reply_to, m.parent_id, m.root_id].find(v => typeof v === 'string' && v.startsWith('om_')) ?? null;
  const kind = typeof (m.message_type ?? m.msg_type) === 'string' ? String(m.message_type ?? m.msg_type) : undefined;
  const rawContent = typeof m.content === 'string' ? m.content : '';

  if (kind === 'image') {
    const key = extractImageKey(rawContent);
    if (!key) {
      return { messageId, chatId: m.chat_id, sender, parent, text: '', messageType: 'image', unsupportedType: 'image' };
    }
    return { messageId, chatId: m.chat_id, sender, parent, text: '', messageType: 'image', images: [key] };
  }

  if (kind === 'post') {
    const extracted = extractPostContent(rawContent);
    if (!extracted.text && extracted.imageKeys.length === 0 && extracted.hasUnsupportedMedia) {
      return { messageId, chatId: m.chat_id, sender, parent, text: '', messageType: 'post', unsupportedType: 'media' };
    }
    return {
      messageId,
      chatId: m.chat_id,
      sender,
      parent,
      text: extracted.text,
      messageType: 'post',
      ...(extracted.imageKeys.length ? { images: extracted.imageKeys } : {}),
      // The words and images still go through; the person is told what did not.
      ...(extracted.hasUnsupportedMedia ? { partialUnsupported: '视频或文件' } : {}),
    };
  }

  if (kind !== undefined && kind !== 'text') {
    return { messageId, chatId: m.chat_id, sender, parent, text: '', messageType: kind, unsupportedType: kind };
  }

  let text = rawContent;
  // Only a raw envelope carries its words inside JSON; rendered content is the person's own text, braces and all.
  if (Object.keys(event).length && kind === 'text' && text.trimStart().startsWith('{')) {
    try { const inner = JSON.parse(text); text = typeof inner.text === 'string' ? inner.text : text; } catch { /* already plain text */ }
  }
  return { messageId, chatId: m.chat_id, sender, parent, text };
}

function matchApprovalText(
  text: string,
  options: readonly PermissionOption[],
  explicitQuoted: boolean,
): { decision: ApprovalDecision; label: string; outcome: 'approved' | 'denied' | 'cancelled' } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith('／') ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  const findKind = (...kinds: string[]) => options.find(opt => kinds.includes((opt.kind || '').toLowerCase()));

  if (/^\/?(?:deny|reject|拒绝)$/.test(normalized) || (explicitQuoted && /^(?:不同意|取消|no|n|0)$/.test(normalized)) || normalized === '0') {
    const reject = findKind('reject_once', 'reject_always');
    if (reject) return { decision: { optionId: reject.optionId }, label: approvalOptionLabel(reject), outcome: 'denied' };
    return { decision: { cancelled: true }, label: '拒绝', outcome: 'denied' };
  }

  if (/^\/?(?:approve|allow)\s+always$/.test(normalized) || /^(?:允许同类|始终允许|总是允许|always)$/.test(normalized)) {
    const always = findKind('allow_always') ?? findKind('allow_once');
    if (always) return { decision: { optionId: always.optionId }, label: approvalOptionLabel(always), outcome: 'approved' };
  }

  if (/^\/?(?:approve|allow|同意|批准)$/.test(normalized)
    || /^(?:同意|批准|允许|批准本次)$/.test(normalized)
    || (explicitQuoted && /^(?:ok|yes|y)$/.test(normalized))) {
    const allow = findKind('allow_once') ?? findKind('allow_always') ?? options[0];
    if (allow) return { decision: { optionId: allow.optionId }, label: approvalOptionLabel(allow), outcome: 'approved' };
  }

  if (/^\d+$/.test(normalized)) {
    const idx = Number(normalized) - 1;
    if (idx >= 0 && idx < options.length) {
      const opt = options[idx];
      const outcome = (opt.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
      return { decision: { optionId: opt.optionId }, label: approvalOptionLabel(opt), outcome };
    }
  }

  if (explicitQuoted) {
    const exact = options.find(opt =>
      approvalOptionLabel(opt).toLowerCase() === normalized
      || (opt.name || '').trim().toLowerCase() === normalized
      || opt.optionId.toLowerCase() === normalized,
    );
    if (exact) {
      const outcome = (exact.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
      return { decision: { optionId: exact.optionId }, label: approvalOptionLabel(exact), outcome };
    }
  }
  return null;
}

function matchSingleQuestionText(
  q: UserQuestion,
  rawText: string,
  allowFreeText: boolean,
): { selected: string[]; custom?: string; summary: string } | { error: string } | null {
  const text = rawText.trim();
  if (!text) return null;

  const findOption = (token: string) => {
    const t = token.trim();
    if (!t) return null;
    if (/^\d+$/.test(t)) {
      const idx = Number(t) - 1;
      if (idx >= 0 && idx < q.options.length) return q.options[idx];
    }
    const low = t.toLowerCase();
    return q.options.find(opt => opt.label.trim().toLowerCase() === low || opt.value.trim().toLowerCase() === low) ?? null;
  };

  if (q.options.length > 0) {
    if (q.multiple) {
      const tokens = text.split(/[,，、\s]+/).map(s => s.trim()).filter(Boolean);
      const matched = tokens.map(findOption);
      if (tokens.length > 0 && matched.every(Boolean)) {
        const opts = matched as Array<{ value: string; label: string }>;
        return {
          selected: [...new Set(opts.map(o => o.value))],
          summary: opts.map(o => o.label).join('、'),
        };
      }
    } else {
      const matched = findOption(text);
      if (matched) return { selected: [matched.value], summary: matched.label };
    }
  }

  if (allowFreeText && (q.freeText || q.customFieldId || q.options.length === 0)) {
    return { selected: [], custom: text, summary: text };
  }
  if (allowFreeText && q.options.length > 0) {
    return { error: `未匹配到选项，请回复 1-${q.options.length} 之间的序号或选项名称。` };
  }
  return null;
}

function parseInputTextReply(
  text: string,
  questions: readonly UserQuestion[],
  explicitQuoted: boolean,
): { answers: Record<string, string[]>; summary: string } | { cancelled: true } | { error: string } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith('／') ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  if (explicitQuoted && (normalized === '/cancel' || normalized === '取消')) {
    return { cancelled: true };
  }
  if (questions.length === 0) return null;

  if (questions.length === 1) {
    const q = questions[0];
    const allowFreeText = explicitQuoted || q.options.length === 0;
    const res = matchSingleQuestionText(q, trimmed, allowFreeText);
    if (!res) return null;
    if ('error' in res) return res;
    const answers: Record<string, string[]> = {};
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) {
      if (q.customFieldId) answers[q.customFieldId] = [res.custom];
      else answers[q.id] = [res.custom];
    }
    return { answers, summary: res.summary };
  }

  if (!explicitQuoted) return null;
  const lines = trimmed.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (lines.length !== questions.length) {
    return { error: `共有 ${questions.length} 个问题，请按行回复 ${questions.length} 行答案（每行填序号或文字），或直接点击卡片提交。` };
  }
  const answers: Record<string, string[]> = {};
  const summaries: string[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
    const res = matchSingleQuestionText(q, lines[i], true);
    if (!res || 'error' in res) {
      return { error: `第 ${i + 1} 题回答无效：${res && 'error' in res ? res.error : '请检查格式'}` };
    }
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) {
      if (q.customFieldId) answers[q.customFieldId] = [res.custom];
      else answers[q.id] = [res.custom];
    }
    summaries.push(`${i + 1}. ${res.summary}`);
  }
  return { answers, summary: summaries.join('；') };
}

/** What a Card 2.0 form collected, question by question, submitted the way the web sheet submits it. */
function formPicks(questions: readonly UserQuestion[], form: Record<string, unknown>): Array<{ values: Record<string, string[]>; summary: string }> {
  return questions.map((question, idx) => {
    const rawSel = form[`q_${idx}`];
    const selected = Array.isArray(rawSel)
      ? rawSel.map(String).map(s => s.trim()).filter(Boolean)
      : typeof rawSel === 'string' && rawSel.trim()
        ? (question.multiple ? rawSel.split(',').map(s => s.trim()).filter(Boolean) : [rawSel.trim()])
        : [];
    const text = typeof form[`c_${idx}`] === 'string' ? String(form[`c_${idx}`]).trim() : '';
    const values = questionAnswerValues(question, selected, text);
    const labels = Object.values(values).flat().map(value => question.options.find(o => o.value === value)?.label ?? value);
    return { values, summary: labels.length > 0 ? (questions.length > 1 ? `${idx + 1}. ${labels.join('、')}` : labels.join('、')) : '' };
  });
}

export class FeishuChat {
  private readonly off: () => void;
  private readonly records: FeishuRecord[] = [];
  /** Feishu messages not yet picked up by a turn, per thread (fallback matcher when beforeStart is absent). */
  private readonly awaiting = new Map<string, Array<{ id: string; text: string }>>();
  /** Queued turns started from Feishu, keyed by inbound message, so a stop forgets the ones it clears. */
  private readonly queuedByMessage = new Map<string, { threadId: string; queuedId: string }>();
  /** Whether the CLI's receive lines name the message a reply quotes; before lark-cli 1.0.69 they do not. */
  private quoteProbe: Promise<'native' | 'lookup'> | null = null;
  /** Turn -> the Feishu message it answers, bound when the turn starts; a turn started on the web never matches. */
  private readonly bound = new Map<string, string>();
  /** Per-turn real-time progress state for in-place status card updates and finalization. */
  private readonly progress = new Map<string, TurnProgress>();
  /** Active pending approval cards tracked by approvalId. */
  private readonly approvalCards = new Map<string, TrackedApprovalCard>();
  /** Active pending input/question cards tracked by inputId. */
  private readonly inputCards = new Map<string, TrackedInputCard>();
  /** Reverse lookup from sent card message_id to pending approval/input card. */
  private readonly cardIndex = new Map<string, { kind: 'approval' | 'input'; id: string }>();
  /** Recently settled cards so late text replies receive a clear "already handled" message instead of leaking. */
  private readonly recentlyClosed = new Map<string, RecentlyClosedCard>();
  /** Dedup sets for approval/input notifications and card action idempotency. */
  private readonly notifiedApprovals = new Set<string>();
  private readonly notifiedInputs = new Set<string>();
  private readonly handledCardActions = new Map<string, number>();
  /** Cross-surface settlement, restart-safe result mirror keys and topic/DM routing state. */
  private readonly parity: FeishuParityLedger;
  private readonly topicThreads: TopicThreadStore;
  private readonly quickThreads: QuickThreadRegistry;
  private readonly dmChats: DmChatRegistry;
  /** For messages in opted-in groups: their chat, and whether replies use Feishu's thread API. */
  private readonly groupReplyContext = new Map<string, string>();
  /** Quick-trigger messages get the same final DONE reaction without changing ordinary DM behavior. */
  private readonly quickReactions = new Set<string>();
  /** Sent list cards keep their topic destination even when no thread was bound when /list ran. */
  private readonly topicCardContexts = new Map<string, TopicCardContext>();
  private botOpenId: string | null = null;
  /** Clicks on one card, handled one after another. */
  private readonly cardActions = new Map<string, Promise<void>>();
  /** Per-sender serial processing queue guaranteeing inbound order across async downloads and commands. */
  private readonly senderQueues = new Map<string, Promise<unknown>>();
  /** Snapshot of thread IDs returned by the most recent `/list` command for deterministic `/use <N>` indexing. */
  private lastListedThreads: string[] = [];

  private dropped = 0;
  private realtime: FeishuRealtime = 'off';
  private pendingOwner: string | null = null;
  private readonly hinted = new Set<string>();
  private setup: FeishuSetup = { state: 'idle', url: null, reason: null, kind: null };
  private setupChild: ChildProcess | null = null;
  private consumer: ChildProcess | null = null;
  private cardConsumer: ChildProcess | null = null;
  private cardConsumerDisabled = false;
  private cardRetryTimer: NodeJS.Timeout | null = null;
  private cardAttempts = 0;
  private consumerGeneration = 0;
  private retryTimer: NodeJS.Timeout | null = null;
  private attempts = 0;
  private stopped = false;
  private readonly abort = new AbortController();
  private signature = '';
  /** Chat/message ids observed on accepted owner p2p inbound events during this process. */
  private readonly ownerDmChats = new Set<string>();
  private readonly ownerDmMessages = new Set<string>();

  constructor(private readonly store: Store, private readonly manager: ThreadManager, private readonly options: FeishuChatOptions = {}) {
    this.parity = new FeishuParityLedger(store);
    this.topicThreads = new TopicThreadStore(store);
    this.quickThreads = new QuickThreadRegistry(store);
    this.dmChats = new DmChatRegistry(store);
    this.off = manager.subscribe(e => this.onEvent(e));
  }

  private now(): number { return this.options.now?.() ?? Date.now(); }
  private progressDelayMs(): number { return this.options.progressDelayMs ?? DEFAULT_PROGRESS_DELAY_MS; }
  private progressThrottleMs(): number { return this.options.progressThrottleMs ?? DEFAULT_PROGRESS_THROTTLE_MS; }

  // --- settings & active thread ---

  getSettings(): FeishuSettings {
    const stored = this.store.hubSetting<Partial<FeishuSettings>>('feishu', {});
    const next: FeishuSettings = { ...defaults, ...stored };
    const hasQuick = Object.prototype.hasOwnProperty.call(stored, 'quickTriggers') && stored.quickTriggers !== undefined;
    const hasTopics = Object.prototype.hasOwnProperty.call(stored, 'topicChats') && stored.topicChats !== undefined;
    next.quickTriggers = resolveQuickTriggers(stored);
    next.topicChats = resolveTopicChats(stored);
    // Keep the historical settings JSON exactly unchanged until the new opt-in fields are used.
    // Direct property access still sees their safe defaults, and JSON/HTTP omits non-enumerable values.
    if (!hasQuick) Object.defineProperty(next, 'quickTriggers', { value: next.quickTriggers, enumerable: false, configurable: true, writable: true });
    if (!hasTopics) Object.defineProperty(next, 'topicChats', { value: next.topicChats, enumerable: false, configurable: true, writable: true });
    return next;
  }

  putSettings(input: Record<string, unknown>): FeishuSettings {
    const next = this.getSettings();
    for (const key of ['enabled', 'echoWeb'] as const) {
      if (input[key] !== undefined) {
        if (typeof input[key] !== 'boolean') throw new HttpError(400, `${key} must be a boolean`);
        next[key] = input[key];
      }
    }
    for (const key of ['agent', 'cwd', 'owner'] as const) {
      if (input[key] !== undefined) {
        if (typeof input[key] !== 'string' || input[key].length > 2000) throw new HttpError(400, `${key} must be a string`);
        next[key] = input[key].trim();
      }
    }
    if (input.quickTriggers !== undefined) {
      next.quickTriggers = validateQuickTriggersInput(input.quickTriggers, next.quickTriggers);
      Object.defineProperty(next, 'quickTriggers', { value: next.quickTriggers, enumerable: true, configurable: true, writable: true });
    }
    if (input.topicChats !== undefined) {
      next.topicChats = validateTopicChatsInput(input.topicChats);
      Object.defineProperty(next, 'topicChats', { value: next.topicChats, enumerable: true, configurable: true, writable: true });
    }
    if (next.owner && !/^ou_[\w-]+$/.test(next.owner)) throw new HttpError(400, 'invalid owner');
    if (next.agent && !this.manager.hasAgent(next.agent)) throw new HttpError(400, `unknown agent: ${next.agent}`);
    if (next.cwd && !isAbsolute(next.cwd)) throw new HttpError(400, 'cwd must be an absolute path');
    if (next.enabled && (!next.agent || !next.cwd)) throw new HttpError(400, 'choose an agent and a directory first');
    if (next.owner && next.owner === this.pendingOwner) this.pendingOwner = null;
    this.store.saveHubSetting('feishu', next);
    void this.configure();
    return next;
  }

  getActiveThreadId(): string | null {
    const saved = this.store.hubSetting<{ threadId?: string | null }>(ACTIVE_THREAD_SETTING_KEY, {}).threadId ?? null;
    if (!saved) return null;
    const thread = this.store.getThread(saved);
    if (!thread || thread.archivedAt) {
      this.store.saveHubSetting(ACTIVE_THREAD_SETTING_KEY, { threadId: null });
      return null;
    }
    return saved;
  }

  private setActiveThreadId(threadId: string | null): void {
    this.store.saveHubSetting(ACTIVE_THREAD_SETTING_KEY, { threadId });
  }

  // --- lark-cli ---

  private process() { return larkProcess({ executable: this.options.executable, env: this.options.env }); }

  /** Never expose CLI output or execFile error messages: either may contain credentials. */
  private run(args: string[], input = '', opts: { cwd?: string; timeoutMs?: number } = {}): Promise<string> {
    const { executable, env } = this.process();
    return new Promise((resolveRun, rejectRun) => {
      const child = execFile(
        executable,
        ['--profile', FEISHU_PROFILE, ...args],
        {
          env,
          ...(opts.cwd ? { cwd: opts.cwd } : {}),
          timeout: opts.timeoutMs ?? this.options.timeoutMs ?? 15000,
          killSignal: 'SIGKILL',
          maxBuffer: 1024 * 1024,
          signal: this.abort.signal,
        },
        (error, stdout, stderr) => {
          if (error) {
            // The CLI prints an error as indented JSON, one field per line; read it as a single line.
            const combined = `${stdout ?? ''}\n${stderr ?? ''}`.replace(/\s+/g, ' ');
            if ((error as NodeJS.ErrnoException).code === 'ENOENT') rejectRun(new CliRunError('cli_missing'));
            else if (error.killed) rejectRun(new CliRunError('timeout'));
            else if (/230028|EMAIL_ADDRESS/i.test(combined)) rejectRun(new CliRunError('sensitive_rejected'));
            else if (/unknown flag|unsupported.*interactive|invalid.*(?:card|content|param|msg_type)|200621|230001|230025|230099|card.*reject/i.test(combined)) rejectRun(new CliRunError('card_rejected'));
            else rejectRun(new CliRunError('cli_failed'));
          } else {
            resolveRun(stdout);
          }
        },
      );
      child.stdin?.on('error', () => {});
      child.stdin?.end(input);
    });
  }

  /**
   * Calls one OpenAPI path through `lark-cli api`, with the request body on stdin.
   * `--data -` reads stdin on every CLI version this daemon runs with, where the typed
   * `im +messages-reply --content -` and `--markdown -` do not before lark-cli 1.0.97.
   */
  private api(
    method: 'GET' | 'POST' | 'PATCH',
    path: string,
    body?: Record<string, unknown>,
    params?: Record<string, unknown>,
    opts: { timeoutMs?: number } = {},
  ): Promise<string> {
    const args = ['api', method, path];
    if (params) args.push('--params', JSON.stringify(params));
    args.push('--as', 'bot');
    if (body) args.push('--data', '-');
    return this.run(args, body ? JSON.stringify(body) : '', opts);
  }

  /** Rich text the way `lark-cli im +messages-reply --markdown` wraps it. */
  private markdownPost(markdown: string): string {
    return JSON.stringify({ zh_cn: { content: [[{ tag: 'md', text: markdown }]] } });
  }

  /** Answers one Feishu message; `uuid` is the idempotency key, the field the typed shortcut fills from `--idempotency-key`. */
  private reply(to: string, msgType: 'interactive' | 'post', content: string, uuid: string, inThread = this.groupReplyContext.has(to)): Promise<string> {
    if (!MESSAGE_ID_RE.test(to)) return Promise.reject(new CliRunError('cli_failed'));
    return this.api('POST', `/open-apis/im/v1/messages/${to}/reply`, {
      msg_type: msgType,
      content,
      uuid,
      ...(inThread ? { reply_in_thread: true } : {}),
    });
  }

  private markGroupReply(messageId: string, chatId: string): void {
    if (!messageId || !chatId) return;
    this.groupReplyContext.set(messageId, chatId);
    trimBoundedMap(this.groupReplyContext, 2_000);
  }

  /**
   * Propagates topic reply context, persists the sent-message/thread link, and remembers owner DM
   * replies so later cards can be signed. `to` is the inbound message being answered.
   */
  private rememberSentMessage(to: string, sentId: string | null, threadId: string | null = null): void {
    if (!sentId) return;
    const groupChatId = this.groupReplyContext.get(to);
    if (groupChatId) this.markGroupReply(sentId, groupChatId);
    const ownerDm = this.isOwnerDmTarget(to);
    if (threadId) {
      this.store.feishuLink(sentId, this.linkChatIdOf(to), threadId, this.store.feishuRecipientOf(to));
    }
    if (ownerDm) {
      this.ownerDmMessages.add(sentId);
      trimBoundedSet(this.ownerDmMessages);
    }
  }

  private prepareReplyContext(to: string, threadId: string | null): void {
    if (this.groupReplyContext.has(to) || !threadId) return;
    const topic = this.topicThreads.findEnrolledByThreadId(threadId, this.getSettings());
    if (!topic) return;
    // A thread can have both DM and topic history. Only a message known to belong to this topic,
    // or the topic root itself, may opt the reply into Feishu's thread API.
    if (to === topic.rootMessageId || this.feishuChatOf(to) === topic.chatId) {
      this.markGroupReply(to, topic.chatId);
    }
  }

  private linkChatIdOf(to: string): string | null {
    return this.groupReplyContext.get(to) ?? this.feishuChatOf(to);
  }

  private rememberTopicCardContext(messageId: string, context: TopicCardContext): void {
    if (!messageId) return;
    this.topicCardContexts.set(messageId, context);
    trimBoundedMap(this.topicCardContexts, 500);
  }

  private feishuChatOf(messageId: string): string | null {
    if (!messageId) return null;
    try {
      this.store.feishuThreadOf(messageId);
      const row = this.store.db.prepare('SELECT chat_id FROM feishu_links WHERE message_id = ?').get(messageId) as { chat_id?: string | null } | undefined;
      return typeof row?.chat_id === 'string' ? row.chat_id : null;
    } catch {
      return null;
    }
  }

  private async identity(): Promise<{ cli: boolean; configured: boolean; botReady: boolean; botOpenId: string; user: string; reason: string | null }> {
    try {
      const value = JSON.parse(await this.run(['auth', 'status']));
      const configured = typeof value.appId === 'string' && value.appId !== '';
      const bot = value.identities?.bot;
      const botReady = configured && bot?.available === true && bot?.verified !== false;
      const user = value.identities?.user;
      return {
        cli: true, configured, botReady,
        botOpenId: typeof bot?.openId === 'string' ? bot.openId : '',
        user: user?.available === true && typeof user.openId === 'string' ? user.openId : '',
        reason: !configured ? null : botReady ? null : 'bot_not_ready',
      };
    } catch (e) {
      const reason = e instanceof SyntaxError ? 'invalid_status' : (e as Error).message;
      // A profile that does not exist yet answers with an error: the CLI is there, the bot is not.
      return { cli: reason !== 'cli_missing', configured: false, botReady: false, botOpenId: '', user: '', reason: reason === 'cli_failed' ? null : reason };
    }
  }

  async status(summary = false) {
    const id = await this.identity();
    return {
      cli: id.cli, configured: id.configured, botReady: id.botReady, reason: id.reason,
      realtime: this.realtime, setup: { ...this.setup }, pendingOwner: this.pendingOwner,
      records: (summary ? this.records.slice(0, 1) : this.records).map(r => ({ ...r })), dropped: this.dropped,
    };
  }

  // --- creating the bot ---

  /** `lark-cli config init --new` blocks until someone approves it in Feishu; its first URL is the way in. */
  async startSetup() {
    if (this.setupChild) return this.status();
    const id = await this.identity();
    if (!id.cli) throw new HttpError(409, 'lark-cli is not installed');
    if (id.configured) throw new HttpError(409, 'the bot already exists');
    return this.runSetup('create');
  }
  /** Signing in once tells us who the person is; their open_id then needs no typing. */
  async startLogin() {
    if (this.setupChild) return this.status();
    const id = await this.identity();
    if (!id.cli) throw new HttpError(409, 'lark-cli is not installed');
    if (!id.configured) throw new HttpError(409, 'create the bot first');
    return this.runSetup('login');
  }
  private async runSetup(kind: 'create' | 'login') {
    const { executable, env } = this.process();
    this.setup = { state: 'waiting', url: null, reason: null, kind };
    const args = kind === 'create' ? ['config', 'init', '--new', '--name', FEISHU_PROFILE] : ['--profile', FEISHU_PROFILE, 'auth', 'login', '--domain', 'im'];
    const child = spawn(executable, args, { env, stdio: ['ignore', 'pipe', 'pipe'] });
    this.setupChild = child;
    let text = '';
    const take = (chunk: Buffer) => {
      text = (text + String(chunk)).slice(-16_000);
      if (!this.setup.url) {
        const url = /https:\/\/[^\s"'<>　]+/.exec(text)?.[0].replace(/[).,，。]+$/, '');
        if (url) this.setup = { ...this.setup, url };
      }
    };
    child.stdout!.on('data', take); child.stderr!.on('data', take);
    const timer = setTimeout(() => child.kill('SIGTERM'), this.options.setupTimeoutMs ?? SETUP_TIMEOUT_MS);
    timer.unref();
    child.on('error', e => { this.setupChild = null; clearTimeout(timer); this.setup = { state: 'failed', url: null, reason: (e as NodeJS.ErrnoException).code === 'ENOENT' ? 'cli_missing' : 'cli_failed', kind }; });
    child.on('close', code => {
      clearTimeout(timer);
      const cancelled = this.setupChild !== child;
      this.setupChild = null;
      if (cancelled || this.stopped) return;
      if (code !== 0) { this.setup = { state: 'failed', url: null, reason: 'cli_failed', kind }; return; }
      void this.identity().then(after => {
        if (!after.configured || kind === 'login' && !after.user) { this.setup = { state: 'failed', url: null, reason: 'cli_failed', kind }; return; }
        // The person who approved is the one the bot should listen to; signing in again is a deliberate change of owner.
        const settings = this.getSettings();
        if (after.user && (!settings.owner || kind === 'login')) this.store.saveHubSetting('feishu', { ...settings, owner: after.user });
        this.setup = { state: 'done', url: null, reason: null, kind };
        void this.configure();
      });
    });
    // The URL shows up a moment after launch; give the first status something to show.
    for (let i = 0; i < 20 && !this.setup.url && this.setupChild === child; i++) await new Promise(r => setTimeout(r, 100));
    return this.status();
  }
  async cancelSetup() {
    const child = this.setupChild;
    this.setupChild = null;
    child?.kill('SIGTERM');
    if (this.setup.state === 'waiting') this.setup = { state: 'idle', url: null, reason: null, kind: null };
    return this.status();
  }

  // --- receiving ---

  /** Start or stop the connection to match the settings; safe to call after any change. */
  async configure(): Promise<void> {
    if (this.stopped) return;
    const settings = this.getSettings();
    const signature = JSON.stringify([settings.enabled]);
    if (!settings.enabled) { this.stopConsumer(); this.realtime = 'off'; this.signature = ''; return; }
    if (this.consumer || this.retryTimer || signature === this.signature && this.realtime === 'unavailable') return;
    this.signature = signature;
    this.connect();
  }
  private setRealtime(next: FeishuRealtime) { if (!this.stopped) this.realtime = next; }
  private connect(): void {
    if (this.stopped || !this.getSettings().enabled) return;
    this.setRealtime('connecting');
    this.cardConsumerDisabled = false;
    this.launch(true);
  }
  private retry(): void {
    if (this.stopped || this.retryTimer || !this.getSettings().enabled) return;
    const slow = ['busy-elsewhere', 'console-off', 'unavailable'].includes(this.realtime);
    const delay = slow ? 300_000 : Math.min(300_000, 5000 * 2 ** Math.min(this.attempts++, 6));
    this.retryTimer = setTimeout(() => { this.retryTimer = null; this.connect(); }, this.options.retryMs ?? delay);
    this.retryTimer.unref();
  }
  private killChild(child: ChildProcess | null): void {
    if (!child) return;
    child.kill('SIGTERM');
    const t = setTimeout(() => child.kill('SIGKILL'), 2000);
    t.unref();
    child.once('close', () => clearTimeout(t));
  }
  private stopCardConsumer(): void {
    if (this.cardRetryTimer) clearTimeout(this.cardRetryTimer);
    this.cardRetryTimer = null;
    const child = this.cardConsumer;
    this.cardConsumer = null;
    this.killChild(child);
  }
  private stopConsumer(): void {
    this.consumerGeneration++;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = null;
    const child = this.consumer;
    this.consumer = null;
    this.killChild(child);
    this.stopCardConsumer();
  }

  private handleEventLine(value: unknown): void {
    const cardAction = cardActionOf(value);
    if (cardAction) {
      // A failure here reaches no one unless it is recorded: the person only sees a button that did nothing.
      this.handleCardAction(cardAction);
      return;
    }
    const message = inboundOf(value);
    const group = message ? null : groupInboundOf(value);
    const inbound = message ?? group;
    if (inbound) {
      const prev = this.senderQueues.get(inbound.sender) ?? Promise.resolve();
      // receive() reports its own failures; this covers a message that never got that far.
      const next = prev.catch(() => undefined).then(() => this.receive(inbound, group ?? undefined)).catch(() => {
        this.record(inbound.messageId, 'in', null, '', 'failed', 'failed');
      });
      this.senderQueues.set(inbound.sender, next);
      void next.finally(() => {
        if (this.senderQueues.get(inbound.sender) === next) this.senderQueues.delete(inbound.sender);
      });
    }
  }

  private launchCardConsumer(generation: number): void {
    if (this.stopped || this.cardConsumer || this.cardConsumerDisabled || !this.getSettings().enabled) return;
    if (generation !== this.consumerGeneration) return;
    const { executable, env } = this.process();
    const child = spawn(executable, ['--profile', FEISHU_PROFILE, 'event', 'consume', 'card.action.trigger', '--as', 'bot'], {
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    this.cardConsumer = child;
    const current = () => generation === this.consumerGeneration && !this.stopped;
    let diagnostics = '';
    child.stderr!.on('data', chunk => {
      diagnostics = (diagnostics + String(chunk)).slice(-8_000);
      if (/\bready\b/i.test(diagnostics)) this.cardAttempts = 0;
    });
    createInterface({ input: child.stdout!, crlfDelay: Infinity }).on('line', line => {
      if (!current() || !line.trimStart().startsWith('{')) return;
      let value: unknown;
      try { value = JSON.parse(line); } catch { return; }
      this.cardAttempts = 0;
      this.handleEventLine(value);
    });
    child.on('error', () => {
      if (current()) this.cardConsumerDisabled = true;
    });
    child.on('close', code => {
      if (!current()) return;
      if (this.cardConsumer === child) this.cardConsumer = null;
      // Do not degrade primary message reception when card callback subscription is unavailable.
      if (code === 2 || /unknown EventKey|unsupported|console_event_published|not subscribed/i.test(diagnostics)) {
        this.cardConsumerDisabled = true;
        return;
      }
      if (this.cardRetryTimer || !this.getSettings().enabled) return;
      const delay = Math.min(300_000, 5000 * 2 ** Math.min(this.cardAttempts++, 6));
      this.cardRetryTimer = setTimeout(() => {
        this.cardRetryTimer = null;
        this.launchCardConsumer(generation);
      }, this.options.retryMs ?? delay);
      this.cardRetryTimer.unref();
    });
  }

  private launch(preflight: boolean): void {
    const { executable, env } = this.process();
    const generation = ++this.consumerGeneration;
    const child = spawn(executable, ['--profile', FEISHU_PROFILE, 'event', 'consume', 'im.message.receive_v1', '--as', 'bot', ...(preflight ? ['--dry-run'] : [])],
      { env, stdio: ['pipe', 'pipe', 'pipe'], ...(preflight ? { timeout: 20_000 } : {}) });
    this.consumer = child;
    // Each connection asks again, so a probe that failed once is not final.
    if (!preflight) { this.quoteProbe = null; void this.quoteProbeOnce(); }
    const current = () => generation === this.consumerGeneration && !this.stopped;
    let output = '', diagnostics = '';
    const becomeLive = () => {
      if (this.realtime === 'connecting') this.setRealtime('live');
      this.attempts = 0;
      if (!preflight) this.launchCardConsumer(generation);
    };
    const diagnose = (text: string) => {
      if (!current()) return;
      if (/another event bus is already connected/i.test(text)) { this.setRealtime('busy-elsewhere'); child.kill('SIGTERM'); }
      else if (/console_event_published[^\n]*(?:blocked|missing|not.ok)|event types not subscribed|subscribe.*event.*console/i.test(text)) this.setRealtime('console-off');
      else if (/not logged in|credentials.*(?:missing|unavailable)|login required/i.test(text)) this.setRealtime('unavailable');
      else if (!preflight && /\bready\b/i.test(text) && this.realtime === 'connecting') becomeLive();
    };
    child.stderr!.on('data', chunk => { diagnostics = (diagnostics + String(chunk)).slice(-16_000); diagnose(diagnostics); });
    if (preflight) child.stdout!.on('data', chunk => { output = (output + String(chunk)).slice(-128_000); diagnose(output); });
    else {
      createInterface({ input: child.stdout!, crlfDelay: Infinity }).on('line', line => {
        if (!current() || !line.trimStart().startsWith('{')) return;
        let value: unknown;
        try { value = JSON.parse(line); } catch { return; }
        becomeLive();
        this.handleEventLine(value);
      });
    }
    child.on('error', error => { if (current()) this.setRealtime((error as NodeJS.ErrnoException).code === 'ENOENT' ? 'unavailable' : 'error'); });
    child.on('close', code => {
      if (!current()) return;
      this.consumer = null;
      this.stopCardConsumer();
      if (preflight && output.trimStart().startsWith('{')) {
        try {
          const decision = object(object(JSON.parse(output).data).decision);
          const conditions: Array<Record<string, unknown>> = Array.isArray(decision.preconditions) ? decision.preconditions : [];
          if (conditions.some(c => c.name === 'console_event_published' && c.status !== 'ok')) this.setRealtime('console-off');
          else if (conditions.some(c => c.name === 'credentials_available' && c.status !== 'ok')) this.setRealtime('unavailable');
          else if (code === 0 && decision.status === 'ready') { this.launch(false); return; }
          else this.setRealtime('error');
        } catch { this.setRealtime('error'); }
      } else if (!['busy-elsewhere', 'console-off', 'unavailable'].includes(this.realtime)) this.setRealtime('error');
      this.retry();
    });
  }

  private record(key: string, direction: FeishuRecord['direction'], threadId: string | null, title: string, result: FeishuRecord['result'], reason: string | null = null): FeishuRecord {
    const record: FeishuRecord = { key, at: new Date(this.now()).toISOString(), direction, threadId, title, result, reason };
    this.records.unshift(record); this.records.splice(20);
    if (result === 'dropped') this.dropped++;
    return record;
  }

  /** Asks the CLI once per connection whether its receive lines name the message a reply quotes. */
  private quoteProbeOnce(): Promise<'native' | 'lookup'> {
    if (!this.quoteProbe) {
      this.quoteProbe = this.run(['event', 'schema', 'im.message.receive_v1', '--json'])
        .then(out => eventSchemaNamesQuote(out) ? 'native' as const : 'lookup' as const, () => 'lookup' as const);
    }
    return this.quoteProbe;
  }

  /**
   * The message a reply quotes, for CLIs whose receive lines leave it out. One lookup per message at
   * most, cut short when it hangs. A lookup that fails leaves the question open: the message may still
   * quote one, which callers must not mistake for "nothing is quoted".
   */
  private async quotedMessageOf(messageId: string): Promise<QuotedLookup> {
    if (await this.quoteProbeOnce() === 'native') return { quoted: null };
    try {
      return quotedLookupOf(await this.api('GET', `/open-apis/im/v1/messages/${messageId}`, undefined, undefined, { timeoutMs: this.options.lookupTimeoutMs ?? DEFAULT_LOOKUP_TIMEOUT_MS }));
    } catch {
      return 'unknown';
    }
  }

  /** Downloads Feishu image resources into a temporary directory and validates them via magic-byte sniffing. */
  private async downloadImages(messageId: string, imageKeys: readonly string[]): Promise<Array<{ data: string }>> {
    if (imageKeys.length === 0) return [];
    const limited = imageKeys.slice(0, MAX_IMAGES);
    const dir = mkdtempSync(join(tmpdir(), 'loopx-feishu-img-'));
    try {
      const results: Array<{ data: string }> = [];
      for (let i = 0; i < limited.length; i++) {
        const key = limited[i];
        const rel = `./img_${i}_${key.slice(0, 24)}`;
        const stdout = await this.run(
          ['im', '+messages-resources-download', '--message-id', messageId, '--file-key', key, '--type', 'image', '--output', rel, '--as', 'bot'],
          '',
          { cwd: dir },
        );
        let savedPath: string | null = null;
        try {
          const parsed = object(JSON.parse(stdout));
          const candidate = object(parsed.data).saved_path ?? parsed.saved_path;
          if (typeof candidate === 'string' && candidate.trim()) {
            const resolved = resolve(dir, candidate.trim());
            // A sibling directory whose name merely starts with ours is not inside it.
            if (resolved.startsWith(`${resolve(dir)}${sep}`)) savedPath = resolved;
          }
        } catch {
          // Non-JSON output; inspect downloaded file directly in temp dir.
        }
        if (!savedPath) {
          const direct = join(dir, rel.slice(2));
          try { statSync(direct); savedPath = direct; } catch {
            const match = readdirSync(dir).find(name => name.startsWith(`img_${i}_`));
            if (match) savedPath = join(dir, match);
          }
        }
        if (!savedPath) throw new HttpError(502, '图片下载失败');
        const bytes = readFileSync(savedPath);
        if (bytes.length === 0 || bytes.length > MAX_IMAGE_BYTES) throw new HttpError(413, '图片大小超出限制');
        if (!sniffImageType(bytes)) throw new HttpError(400, '图片格式不支持（仅支持 PNG/JPEG/GIF/WebP）');
        results.push({ data: bytes.toString('base64') });
      }
      return results;
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }

  private async handleSlashCommand(
    cmd: string,
    rest: string,
    message: Inbound,
    settings: FeishuSettings,
    quoted: QuoteTarget,
    groupScope?: GroupCommandScope,
  ): Promise<{ handled: boolean; forceNew?: boolean; overrideText?: string; dropped?: string }> {
    // A quote of an archived or deleted thread is not redirected to the active thread.
    if (quoted.kind === 'gone') {
      await this.refuseGoneQuote(message, true);
      return { handled: true, dropped: 'quoted_thread_gone' };
    }
    // Group commands must never inherit the DM-only ticket opt-in, even when they name a thread
    // that also has private history.
    const ownerDm = this.isOwnerDmTarget(message.messageId);
    const scopedActiveId = groupScope ? groupScope.threadId : this.getActiveThreadId();
    const targetThreadId = quoted.kind === 'bound' ? quoted.threadId : scopedActiveId;

    if (cmd === '/help' || cmd === '/帮助') {
      await this.replyCard(message.messageId, buildHelpCard(), `${message.messageId}:cmd:help`, null, 'LoopX');
      return { handled: true };
    }

    if (cmd === '/new' || cmd === '/新对话') {
      if (!rest) {
        if (groupScope) groupScope.clearThread();
        else this.setActiveThreadId(null);
        await this.replyCard(
          message.messageId,
          buildNoticeCard({
            title: groupScope ? '已开启新的话题会话模式' : '已开启新对话模式',
            body: groupScope
              ? '已解除当前话题与会话的绑定，下一条消息将在这个话题中创建全新 Workbench 会话。'
              : '已解除当前活跃会话绑定，下一条消息将创建全新对话。',
            level: 'info',
            tag: '新对话',
          }),
          `${message.messageId}:cmd:new`,
          groupScope?.threadId ?? null,
          '新对话',
        );
        return { handled: true };
      }
      return { handled: false, forceNew: true, overrideText: rest };
    }

    if (cmd === '/stop' || cmd === '/cancel' || cmd === '/停止') {
      if (!targetThreadId) {
        await this.replyCard(
          message.messageId,
          buildNoticeCard({ title: '没有活跃会话', body: '当前没有绑定可停止的会话。', level: 'info' }),
          `${message.messageId}:cmd:stop`,
          null,
          'LoopX',
        );
        return { handled: true };
      }
      const view = this.manager.threadView(targetThreadId);
      const isBusy = view.status === 'running' || view.queued.length > 0 || view.waiting;
      // The message may quote a conversation other than this one. Nothing stops until that is known:
      // the person is told, and this one stops only from the button meant for it.
      if (quoted.kind === 'unknown') {
        if (isBusy) {
          await this.replyCard(
            message.messageId,
            buildStopConfirmCard({
              threadId: targetThreadId,
              title: view.title,
              running: view.status === 'running' || view.waiting,
              queued: view.queued.length,
              threadUrl: this.threadUrl(targetThreadId, ownerDm) ?? undefined,
            }),
            `${message.messageId}:cmd:stop:confirm`,
            targetThreadId,
            view.title,
          );
        } else {
          await this.replyCard(
            message.messageId,
            buildNoticeCard({
              title: '没能确认要停止的会话',
              body: `这条命令可能引用了一条消息，但暂时查不到它属于哪个会话。当前会话「${view.title}」没有在运行，没有停止任何会话。要停止别的会话，请稍后重新发送这条命令。`,
              level: 'info',
            }),
            `${message.messageId}:cmd:stop:unknown`,
            targetThreadId,
            view.title,
          );
        }
        return { handled: true, dropped: 'quote_target_unknown' };
      }
      if (!isBusy) {
        await this.replyCard(
          message.messageId,
          buildNoticeCard({ title: '当前未在运行', body: `会话「${view.title}」当前处于空闲状态，无需停止。`, level: 'info', threadUrl: this.threadUrl(targetThreadId, ownerDm) ?? undefined }),
          `${message.messageId}:cmd:stop`,
          targetThreadId,
          view.title,
        );
        return { handled: true };
      }
      const { dropped } = await this.manager.cancelTurn(targetThreadId);
      this.forgetQueued(targetThreadId);
      // The cleared messages were handed back, not sent: say which ones, so nothing seems lost.
      const cleared = dropped.length > 0
        ? `，并清空 ${dropped.length} 条排队消息：${dropped.slice(0, 5).map(text => `「${clipRunes(oneLine(text), 40)}」`).join('、')}${dropped.length > 5 ? ' 等' : ''}。这些消息没有发给智能体，需要的话请重新发送`
        : '';
      await this.replyCard(
        message.messageId,
        buildNoticeCard({
          title: '已停止当前轮次',
          body: `已中止「${view.title}」的当前轮次${cleared}。`,
          level: 'neutral',
          tag: '已停止',
          threadUrl: this.threadUrl(targetThreadId, ownerDm) ?? undefined,
        }),
        `${message.messageId}:cmd:stop`,
        targetThreadId,
        view.title,
      );
      return { handled: true };
    }

    if (cmd === '/list' || cmd === '/threads' || cmd === '/列表' || cmd === '/对话') {
      const activeId = groupScope ? groupScope.threadId : this.getActiveThreadId();
      const threads = this.manager
        .listThreads()
        .slice()
        .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt))
        .slice(0, 10);
      this.lastListedThreads = threads.map(t => t.id);
      const items: ThreadListItem[] = threads.map((t, i) => ({
        index: i + 1,
        id: t.id,
        title: formatGoalAwareThreadTitle(t),
        agent: t.agent,
        status: t.status,
        waitingReason: t.waitingReason,
        queuedCount: t.queued.length,
        active: t.id === activeId,
      }));
      const listCardMessageId = await this.replyCard(message.messageId, buildThreadListCard(items), `${message.messageId}:cmd:list`, activeId, '最近会话');
      if (groupScope && listCardMessageId) {
        this.rememberTopicCardContext(listCardMessageId, {
          chatId: message.chatId,
          topicKey: groupScope.topicKey,
          rootMessageId: groupScope.rootMessageId,
        });
      }
      return { handled: true };
    }

    if (cmd === '/use' || cmd === '/切换') {
      if (!rest) {
        await this.replyCard(
          message.messageId,
          buildNoticeCard({ title: '请指定要切换的会话', body: '用法：`/use <序号>` 或 `/use <会话ID前缀>`。发送 `/list` 查看最近会话列表。', level: 'info' }),
          `${message.messageId}:cmd:use`,
          null,
          'LoopX',
        );
        return { handled: true };
      }
      const threads = this.manager
        .listThreads()
        .slice()
        .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
      let chosen = null;
      if (/^\d+$/.test(rest)) {
        const idx = Number(rest) - 1;
        const listIds = this.lastListedThreads.length > 0 ? this.lastListedThreads : threads.map(t => t.id);
        const candidateId = idx >= 0 && idx < listIds.length ? listIds[idx] : null;
        if (candidateId) chosen = threads.find(t => t.id === candidateId) ?? null;
      } else {
        const prefix = rest.toLowerCase();
        const exact = threads.find(t => t.id.toLowerCase() === prefix);
        if (exact) {
          chosen = exact;
        } else {
          const matches = threads.filter(t => t.id.toLowerCase().startsWith(prefix));
          if (matches.length === 1) chosen = matches[0];
          else if (matches.length > 1) {
            await this.replyCard(
              message.messageId,
              buildNoticeCard({ title: '匹配到多个会话', body: `前缀 \`${rest}\` 匹配到 ${matches.length} 个会话，请提供更长前缀或先发 \`/list\` 按序号切换。`, level: 'action' }),
              `${message.messageId}:cmd:use`,
              null,
              'LoopX',
            );
            return { handled: true };
          }
        }
      }
      if (!chosen) {
        await this.replyCard(
          message.messageId,
          buildNoticeCard({ title: '未找到会话', body: `未找到序号或 ID 为 \`${rest}\` 的活跃会话。发送 \`/list\` 查看可用列表。`, level: 'action' }),
          `${message.messageId}:cmd:use`,
          null,
          'LoopX',
        );
        return { handled: true };
      }
      if (groupScope) groupScope.bindThread(chosen.id);
      else this.setActiveThreadId(chosen.id);
      this.store.feishuLink(message.messageId, message.chatId, chosen.id, message.sender);
      const goalNote = formatGoalContextNote(chosen);
      const displayTitle = formatGoalAwareThreadTitle(chosen);
      await this.replyCard(
        message.messageId,
        buildNoticeCard({
          title: groupScope ? '已切换当前话题的会话' : '已切换当前会话',
          body: `后续消息将发往：**${displayTitle}**（\`${chosen.id.slice(0, 8)}\` · ${chosen.agent}）。${goalNote ? `\n${goalNote}` : ''}`,
          level: 'done',
          tag: '已切换',
          threadUrl: this.threadUrl(chosen.id, ownerDm) ?? undefined,
        }),
        `${message.messageId}:cmd:use`,
        chosen.id,
        chosen.title,
      );
      return { handled: true };
    }

    if (cmd === '/status' || cmd === '/状态') {
      if (!targetThreadId) {
        await this.replyCard(
          message.messageId,
          buildStatusCard({ activeThread: null, defaultAgent: settings.agent }),
          `${message.messageId}:cmd:status`,
          null,
          'LoopX',
        );
        return { handled: true };
      }
      const view = this.manager.threadView(targetThreadId);
      const pendingApprovals = this.manager.listPendingApprovals().filter(a => a.threadId === targetThreadId).length;
      const pendingInputs = this.manager.inputs.listPending().filter(i => i.threadId === targetThreadId).length;
      await this.replyCard(
        message.messageId,
        buildStatusCard({
          activeThread: {
            id: view.id,
            title: view.title,
            agent: view.agent,
            status: view.status,
            waitingReason: view.waitingReason,
            queuedCount: view.queued.length,
            pendingApprovals,
            pendingInputs,
            threadUrl: this.threadUrl(view.id, ownerDm) ?? undefined,
          },
          defaultAgent: settings.agent,
        }),
        `${message.messageId}:cmd:status`,
        view.id,
        view.title,
      );
      return { handled: true };
    }

    if (cmd === '/approve' || cmd === '/allow' || cmd === '/同意' || cmd === '/批准'
      || cmd === '/deny' || cmd === '/reject' || cmd === '/拒绝') {
      const resolved = await this.tryResolveInteractionByText(message, quoted, true);
      if (resolved) return { handled: true, dropped: resolved.dropped };
      await this.replyCard(
        message.messageId,
        buildNoticeCard({ title: '没有待处理审批', body: '当前活跃会话没有待处理的审批请求。', level: 'info' }),
        `${message.messageId}:cmd:approve`,
        targetThreadId,
        'LoopX',
      );
      return { handled: true };
    }

    // Unknown slash commands (such as agent-native /compact or /review) pass through to the agent.
    return { handled: false };
  }

  /**
   * Attempts to resolve a pending approval or user-input question from a plain text / quote reply.
   * Returns what became of the message when it was consumed as an interaction response: handled, or
   * held because its own target could not be checked.
   */
  private async tryResolveInteractionByText(
    message: Inbound,
    quoted: QuoteTarget,
    explicitCommand = false,
    groupScope?: { threadId: string | null },
  ): Promise<{ handled: true; dropped?: string } | null> {
    const text = message.text.trim();
    if (!text) return null;
    const ownerDm = this.isOwnerDmTarget(message.messageId);
    this.pruneRecentlyClosed();

    // 1. Direct quote reply to a tracked or recently closed approval/input card.
    if (message.parent) {
      const closed = this.recentlyClosed.get(message.parent);
      if (closed) {
        const kindLabel = closed.kind === 'approval' ? '审批' : '提问';
        await this.replyCard(
          message.messageId,
          buildNoticeCard({ title: `${kindLabel}已处理`, body: `该${kindLabel}${closed.label}，无需重复回复。`, level: 'neutral' }),
          `${message.messageId}:closed`,
          closed.threadId,
          'LoopX',
        );
        return { handled: true };
      }

      const ref = this.cardIndex.get(message.parent);
      if (ref?.kind === 'approval') {
        const tracked = this.approvalCards.get(ref.id);
        if (!tracked || tracked.closed) {
          await this.replyCard(
            message.messageId,
            buildNoticeCard({ title: '审批已处理', body: '该审批已在网页端处理或已结束。', level: 'neutral' }),
            `${message.messageId}:approval:gone`,
            tracked?.threadId ?? null,
            'LoopX',
          );
          return { handled: true };
        }
        const matched = matchApprovalText(text, tracked.options, true);
        if (!matched) {
          await this.replyCard(
            message.messageId,
            buildNoticeCard({ title: '未识别审批指令', body: '请回复 `/approve`（同意）、`/deny`（拒绝）或选项序号。', level: 'action' }),
            `${message.messageId}:approval:invalid`,
            tracked.threadId,
            tracked.threadTitle,
          );
          return { handled: true };
        }
        await this.completeApproval(tracked, matched.decision, matched.outcome, matched.label, message.messageId, undefined, ownerDm);
        return { handled: true };
      }

      if (ref?.kind === 'input') {
        const tracked = this.inputCards.get(ref.id);
        if (!tracked || tracked.closed) {
          await this.replyCard(
            message.messageId,
            buildNoticeCard({ title: '提问已处理', body: '该提问已在网页端处理或已结束。', level: 'neutral' }),
            `${message.messageId}:input:gone`,
            tracked?.threadId ?? null,
            'LoopX',
          );
          return { handled: true };
        }
        const parsed = parseInputTextReply(text, tracked.questions, true);
        if (!parsed) return null;
        if ('error' in parsed) {
          await this.replyCard(
            message.messageId,
            buildNoticeCard({ title: '回答格式提示', body: parsed.error, level: 'action' }),
            `${message.messageId}:input:invalid`,
            tracked.threadId,
            tracked.threadTitle,
          );
          return { handled: true };
        }
        await this.completeInput(
          tracked,
          'cancelled' in parsed ? { cancelled: true } : { answers: parsed.answers },
          'cancelled' in parsed ? 'cancelled' : 'answered',
          'cancelled' in parsed ? undefined : parsed.summary,
          message.messageId,
          undefined,
          ownerDm,
        );
        return { handled: true };
      }
    }

    // 2. Unquoted reply in the active (or quoted-thread) session when waiting on an approval or question.
    // A quote of an archived or deleted thread must not land on the active thread's pending items.
    if (quoted.kind === 'gone') return null;
    if (explicitCommand && quoted.kind === 'unknown') {
      await this.holdUnverifiedQuote(message, 'decision');
      return { handled: true, dropped: 'quote_target_unknown' };
    }
    const scopeThreadId = groupScope
      ? groupScope.threadId
      : quoted.kind === 'bound' ? quoted.threadId : this.getActiveThreadId();
    if (!scopeThreadId) return null;

    const pendingApproval = [...this.approvalCards.values()]
      .filter(c => !c.closed && c.threadId === scopeThreadId)
      .sort((a, b) => b.at - a.at)[0];
    if (pendingApproval) {
      const matched = matchApprovalText(text, pendingApproval.options, explicitCommand);
      if (matched) {
        // This message may be answering a card of another conversation: it is not let at this one's.
        if (quoted.kind === 'unknown') {
          await this.holdUnverifiedQuote(message, 'approval');
          return { handled: true, dropped: 'quote_target_unknown' };
        }
        await this.completeApproval(pendingApproval, matched.decision, matched.outcome, matched.label, message.messageId, undefined, ownerDm);
        return { handled: true };
      }
    }

    // Fallback when approval exists in ThreadManager even if its card wasn't tracked locally (e.g. web-started turn).
    if (explicitCommand) {
      const liveApproval = this.manager.listPendingApprovals().filter(a => a.threadId === scopeThreadId).at(-1);
      if (liveApproval) {
        const matched = matchApprovalText(text, liveApproval.options, true);
        if (matched) {
          const ok = this.resolveApproval(liveApproval.approvalId, matched.decision);
          await this.replyCard(
            message.messageId,
            buildNoticeCard({
              title: ok ? (matched.outcome === 'approved' ? '已批准' : '已拒绝') : '审批已处理',
              body: ok ? `已处理「${liveApproval.title}」（${matched.label}）。` : '该审批已在其他端处理或已结束。',
              level: ok && matched.outcome === 'approved' ? 'done' : 'neutral',
            }),
            `${message.messageId}:approval:live`,
            scopeThreadId,
            this.store.getThread(scopeThreadId)?.title ?? '',
          );
          return { handled: true };
        }
      }
    }

    if (!explicitCommand) {
      const pendingInput = [...this.inputCards.values()]
        .filter(c => !c.closed && c.threadId === scopeThreadId)
        .sort((a, b) => b.at - a.at)[0];
      if (pendingInput) {
        const parsed = parseInputTextReply(text, pendingInput.questions, false);
        if (parsed && !('error' in parsed)) {
          if (quoted.kind === 'unknown') {
            await this.holdUnverifiedQuote(message, 'input');
            return { handled: true, dropped: 'quote_target_unknown' };
          }
          await this.completeInput(
            pendingInput,
            'cancelled' in parsed ? { cancelled: true } : { answers: parsed.answers },
            'cancelled' in parsed ? 'cancelled' : 'answered',
            'cancelled' in parsed ? undefined : parsed.summary,
            message.messageId,
            undefined,
            ownerDm,
          );
          return { handled: true };
        }
      }
    }
    return null;
  }

  private async completeApproval(
    tracked: TrackedApprovalCard,
    decision: ApprovalDecision,
    outcome: 'approved' | 'denied' | 'cancelled',
    label: string,
    replyMessageId?: string,
    callbackToken?: string,
    ownerDm = false,
  ): Promise<void> {
    tracked.resolvedLocally = true;
    const ok = this.resolveApproval(tracked.approvalId, decision);
    tracked.closed = true;
    this.approvalCards.delete(tracked.approvalId);
    const resolvedOutcome = ok ? outcome : 'web';
    this.parity.markSettled({
      kind: 'approval',
      id: tracked.approvalId,
      threadId: tracked.threadId,
      cardMessageId: tracked.cardMessageId,
      source: ok ? 'lark' : 'web',
      outcome: resolvedOutcome,
      label: ok ? label : '已在网页端处理',
      settledAt: this.now(),
    });
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.parity.attachCardMessage('approval', tracked.approvalId, tracked.cardMessageId);
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, 'approval', tracked.threadId, ok ? `已${outcome === 'approved' ? '批准' : '拒绝'}` : '已在网页端处理');
      const updated = buildResolvedApprovalCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        outcome: resolvedOutcome,
        chosenLabel: ok ? label : undefined,
        threadUrl: this.threadUrl(tracked.threadId, ownerDm) ?? undefined,
      });
      await this.updateCard(tracked.cardMessageId, updated, callbackToken);
    }
    if (replyMessageId) {
      void this.react(replyMessageId, 'DONE');
      if (!ok) {
        await this.replyCard(
          replyMessageId,
          buildNoticeCard({ title: '审批已处理', body: '该审批已在网页端处理或已结束。', level: 'neutral' }),
          `${replyMessageId}:approval:stale`,
          tracked.threadId,
          tracked.threadTitle,
        );
      }
    }
  }

  /**
   * Settles one question. Resolves false when the answer was rejected: the question then stays
   * pending, and the reason is said where the answer was given.
   */
  private async completeInput(
    tracked: TrackedInputCard,
    body: { answers: Record<string, string[]> } | { cancelled: true },
    outcome: 'answered' | 'cancelled',
    summary?: string,
    replyMessageId?: string,
    callbackToken?: string,
    ownerDm = false,
  ): Promise<boolean> {
    // Marked first: accepting the answer announces `input.resolved` at once, and that must not read as the web.
    tracked.resolvedLocally = true;
    let ok = false;
    try {
      ok = this.manager.inputs.answer(tracked.inputId, body, true);
    } catch (e) {
      tracked.resolvedLocally = false;
      await this.rejectInput(tracked, e instanceof HttpError ? e.message : '提交回答失败', replyMessageId, callbackToken, ownerDm);
      return false;
    }
    tracked.closed = true;
    this.inputCards.delete(tracked.inputId);
    const resolvedOutcome = ok ? outcome : 'web';
    this.parity.markSettled({
      kind: 'input',
      id: tracked.inputId,
      threadId: tracked.threadId,
      cardMessageId: tracked.cardMessageId,
      source: ok ? 'lark' : 'web',
      outcome: resolvedOutcome,
      label: ok ? (summary ?? (outcome === 'cancelled' ? '已取消' : '已回答')) : '已在网页端处理',
      settledAt: this.now(),
    });
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.parity.attachCardMessage('input', tracked.inputId, tracked.cardMessageId);
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, 'input', tracked.threadId, ok ? (outcome === 'answered' ? '已回答' : '已取消') : '已在网页端处理');
      const updated = buildResolvedInputCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title || tracked.questions[0]?.question || '待回答问题',
        outcome: resolvedOutcome,
        answerSummary: ok ? summary : undefined,
        threadUrl: this.threadUrl(tracked.threadId, ownerDm) ?? undefined,
      });
      await this.updateCard(tracked.cardMessageId, updated, callbackToken);
    }
    if (replyMessageId) {
      void this.react(replyMessageId, 'DONE');
      if (!ok) {
        await this.replyCard(
          replyMessageId,
          buildNoticeCard({ title: '提问已处理', body: '该提问已在网页端处理或已结束。', level: 'neutral' }),
          `${replyMessageId}:input:stale`,
          tracked.threadId,
          tracked.threadTitle,
        );
      }
    }
    return true;
  }

  /**
   * A rejected answer leaves its question pending. A text reply is answered with the reason; a card
   * submission returns to the same card, which stays answerable and carries the reason.
   */
  private async rejectInput(tracked: TrackedInputCard, reason: string, replyMessageId?: string, callbackToken?: string, ownerDm = false): Promise<void> {
    if (replyMessageId) {
      await this.replyCard(
        replyMessageId,
        buildNoticeCard({ title: '无法提交回答', body: reason, level: 'action' }),
        `${replyMessageId}:input:err`,
        tracked.threadId,
        tracked.threadTitle,
      );
      return;
    }
    if (!tracked.cardMessageId || tracked.closed) return;
    await this.updateCard(
      tracked.cardMessageId,
      buildInputCard({
        inputId: tracked.inputId,
        threadId: tracked.threadId,
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        kind: tracked.kind,
        plan: tracked.plan,
        questions: tracked.questions,
        error: reason,
        threadUrl: this.threadUrl(tracked.threadId, ownerDm) ?? undefined,
      }),
      callbackToken,
    );
  }

  private handleCardAction(action: CardActionEvent): void {
    if (this.stopped) return;
    const settings = this.getSettings();
    if (!settings.enabled) return;
    if (!settings.owner || action.operatorId !== settings.owner) {
      this.record(action.eventId || `${action.messageId}:${action.actionId}`, 'in', null, '', 'dropped', 'not_owner');
      return;
    }
    const authorization = authorizeCardActionChat(
      { operatorId: action.operatorId, chatId: action.chatId, ...(action.chatType ? { chatType: action.chatType } : {}) },
      settings,
      this.dmChats.load(),
    );
    if (!authorization.allowed) {
      this.record(action.eventId || `${action.messageId}:${action.actionId}`, 'in', null, '', 'dropped', authorization.reason);
      return;
    }
    // Clicks on one card are taken one after another: a second one that arrives while the first is still
    // being handled waits its turn instead of being lost.
    const previous = this.cardActions.get(action.messageId) ?? Promise.resolve();
    const next = previous.catch(() => undefined).then(() => this.settleCardAction(action, authorization.scope));
    this.cardActions.set(action.messageId, next);
    // A failure here reaches no one unless it is recorded: the person only sees a button that did nothing.
    void next.catch(() => {
      this.record(action.eventId || `${action.messageId}:${action.actionId}`, 'in', null, '', 'failed', 'failed');
    }).finally(() => {
      if (this.cardActions.get(action.messageId) === next) this.cardActions.delete(action.messageId);
    });
  }

  private async settleCardAction(action: CardActionEvent, scope?: 'dm' | 'topic_group'): Promise<void> {
    if (this.stopped) return;
    // Direct callers from older tests may omit scope; explicit group callbacks can never degrade to DM.
    const effectiveScope = scope ?? (action.chatType === 'group' ? 'topic_group' : 'dm');
    const ownerDm = effectiveScope === 'dm' && this.isOwnerDmAction(action);
    const value = action.actionValue;
    let kind = typeof value.a === 'string' ? value.a : '';
    let targetId = typeof value.id === 'string' ? value.id : '';

    // Form submissions in Card 2.0 may omit button `value`; recover the pending input card via messageId.
    if (!kind && action.messageId) {
      const ref = this.cardIndex.get(action.messageId);
      if (ref?.kind === 'input') {
        targetId = ref.id;
        kind = action.actionName === 'submit_custom' || 'custom_text' in action.formValue ? 'input_custom' : 'input_form';
      }
    }

    const parityKind = kind === 'approval' ? 'approval' : kind.startsWith('input') ? 'input' : 'other';
    const claim = this.parity.checkCardAction({
      kind: parityKind,
      targetId,
      messageId: action.messageId,
      actionId: action.actionId,
      eventId: action.eventId || undefined,
    });
    if (claim.status !== 'proceed') return;
    const dedupKey = `${action.messageId}:${action.actionId}`;
    if (this.handledCardActions.has(dedupKey)) return;

    if (kind === 'approval' && targetId) {
      const optId = typeof value.opt === 'string' ? value.opt : '';
      const tracked = this.approvalCards.get(targetId);
      this.markCardActionHandled(dedupKey, action, parityKind, targetId);
      if (!tracked || tracked.closed) {
        const live = this.manager.listPendingApprovals().find(a => a.approvalId === targetId);
        if (!live) {
          const closed = this.recentlyClosed.get(action.messageId);
          this.parity.markSettled({
            kind: 'approval', id: targetId, threadId: closed?.threadId ?? '',
            cardMessageId: action.messageId, source: 'lark', outcome: 'web',
            label: closed?.label ?? '已处理', settledAt: this.now(),
          });
          // A card that already shows how its approval ended is left as it is: pressing an old button changes nothing.
          if (!closed) {
            await this.updateCard(
              action.messageId,
              buildResolvedApprovalCard({ threadTitle: '会话', title: '审批操作', outcome: 'web' }),
              action.token,
            );
          }
          return;
        }
        const decision: ApprovalDecision = optId === '__cancel__' ? { cancelled: true } : { optionId: optId };
        const ok = this.resolveApproval(targetId, decision);
        const opt = live.options.find(o => o.optionId === optId);
        const outcome = !ok ? 'web' : optId === '__cancel__' ? 'cancelled' : (opt?.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
        this.parity.markSettled({
          kind: 'approval', id: targetId, threadId: live.threadId, cardMessageId: action.messageId,
          source: ok ? 'lark' : 'web', outcome, label: opt ? approvalOptionLabel(opt) : '已处理', settledAt: this.now(),
        });
        await this.updateCard(
          action.messageId,
          buildResolvedApprovalCard({
            threadTitle: this.store.getThread(live.threadId)?.title ?? '会话',
            title: live.title,
            outcome,
            chosenLabel: opt ? approvalOptionLabel(opt) : undefined,
            threadUrl: this.threadUrl(live.threadId, ownerDm) ?? undefined,
          }),
          action.token,
        );
        return;
      }
      const opt = tracked.options.find(o => o.optionId === optId);
      const decision: ApprovalDecision = optId === '__cancel__' ? { cancelled: true } : { optionId: optId };
      const outcome = optId === '__cancel__' ? 'cancelled' : (opt?.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
      await this.completeApproval(tracked, decision, outcome, opt ? approvalOptionLabel(opt) : optId, undefined, action.token, ownerDm);
      return;
    }

    // From here on a question is only settled by an answer the manager accepts. Each click is
    // remembered once it settled, so a rejected one can be corrected and sent again.
    const settledInput = async (tracked: TrackedInputCard, answer: { answers: Record<string, string[]> } | { cancelled: true }, outcome: 'answered' | 'cancelled', summary?: string) => {
      if (await this.completeInput(tracked, answer, outcome, summary, undefined, action.token, ownerDm)) this.markCardActionHandled(dedupKey, action, parityKind, targetId);
    };
    const goneInput = async () => {
      this.markCardActionHandled(dedupKey, action, parityKind, targetId);
      const closed = this.recentlyClosed.get(action.messageId);
      this.parity.markSettled({
        kind: 'input', id: targetId || action.messageId, threadId: closed?.threadId ?? '',
        cardMessageId: action.messageId, source: 'lark', outcome: 'web',
        label: closed?.label ?? '已处理', settledAt: this.now(),
      });
      // A card that already shows how its question ended is left as it is.
      if (closed) return;
      await this.updateCard(
        action.messageId,
        buildResolvedInputCard({ threadTitle: '会话', title: '提问', outcome: 'web' }),
        action.token,
      );
    };

    if (kind === 'input_opt' && targetId) {
      const qId = typeof value.q === 'string' ? value.q : '';
      const optValue = typeof value.v === 'string' ? value.v : '';
      const tracked = this.inputCards.get(targetId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return;
      }
      const q = tracked.questions.find(item => item.id === qId) ?? tracked.questions[0];
      if (!q) return;
      const label = q.options.find(o => o.value === optValue)?.label ?? optValue;
      await settledInput(tracked, { answers: { [q.id]: [optValue] } }, 'answered', label);
      return;
    }

    if (kind === 'input_custom' && targetId) {
      const tracked = this.inputCards.get(targetId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return;
      }
      const customText = String(action.formValue.custom_text ?? action.inputValue ?? '').trim();
      const q = tracked.questions.find(item => item.id === value.q) ?? tracked.questions[0];
      if (!q) return;
      const cf = (typeof value.cf === 'string' && value.cf) ? value.cf : (q.customFieldId ?? '');
      // Words left empty go to the manager as an empty answer: a required question is then named on this card.
      await settledInput(tracked, { answers: customText ? { [cf || q.id]: [customText] } : {} }, 'answered', customText || undefined);
      return;
    }

    if (kind === 'input_form' && targetId) {
      const tracked = this.inputCards.get(targetId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return;
      }
      const picks = formPicks(tracked.questions, action.formValue);
      const answers = Object.assign({}, ...picks.map(pick => pick.values)) as Record<string, string[]>;
      // An empty form is the manager's to judge too: a required question then reports back on this card.
      await settledInput(tracked, { answers }, 'answered', picks.map(pick => pick.summary).filter(Boolean).join('；'));
      return;
    }

    if (kind === 'input_cancel' && targetId) {
      const tracked = this.inputCards.get(targetId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return;
      }
      await settledInput(tracked, { cancelled: true }, 'cancelled');
      return;
    }

    if (kind === 'stop' && typeof value.tid === 'string' && value.tid) {
      this.markCardActionHandled(dedupKey, action, parityKind, targetId);
      try { await this.manager.cancelTurn(value.tid); this.forgetQueued(value.tid); } catch { /* already idle or removed */ }
      return;
    }

    if (kind === 'use_thread' && typeof value.tid === 'string' && value.tid) {
      this.markCardActionHandled(dedupKey, action, parityKind, targetId);
      const liveId = this.liveThreadId(value.tid);
      if (liveId) {
        let switchedTopic = false;
        if (scope === 'topic_group') {
          // A /list card sent while the topic was unbound has no feishu_links row. Its in-memory
          // destination is therefore the authoritative context and lets the first click bind it.
          const cardContext = this.topicCardContexts.get(action.messageId);
          let context: TopicCardContext | null = cardContext?.chatId === action.chatId ? cardContext : null;
          if (!context) {
            const currentThreadId = this.store.feishuThreadOf(action.messageId);
            const binding = currentThreadId
              ? this.topicThreads.list().reverse().find(item => item.threadId === currentThreadId && item.chatId === action.chatId)
              : null;
            if (binding) {
              context = { chatId: binding.chatId, topicKey: binding.topicKey, rootMessageId: binding.rootMessageId };
            }
          }
          if (context) {
            this.topicThreads.set({
              chatId: context.chatId,
              topicKey: context.topicKey,
              threadId: liveId,
              rootMessageId: context.rootMessageId,
              inThread: true,
            });
            switchedTopic = true;
          }
        }
        if (scope === 'dm') this.setActiveThreadId(liveId);
        const thread = this.store.getThread(liveId);
        if (thread && scope === 'topic_group' && !switchedTopic) {
          const rendered = buildNoticeCard({
            title: '没能确认当前话题',
            body: '这张列表卡片已缺少可恢复的话题上下文，没有切换任何会话。请在当前话题中发送 `/use <会话ID>` 后重试。',
            level: 'action',
            tag: '需要重新指定',
          });
          const updated = await this.updateCard(action.messageId, rendered, action.token);
          if (!updated) {
            this.markGroupReply(action.messageId, action.chatId);
            await this.replyCard(action.messageId, rendered, `${action.messageId}:use:unresolved`, null, 'LoopX');
          }
          return;
        }
        if (thread) {
          const displayTitle = formatGoalAwareThreadTitle(thread);
          await this.updateCard(
            action.messageId,
            buildNoticeCard({
              title: scope === 'topic_group' ? '已切换当前话题的会话' : '已切换当前会话',
              body: `当前飞书聊天已切换到：**${displayTitle}**（\`${thread.id.slice(0, 8)}\`）。`,
              level: 'done',
              tag: '已切换',
              threadUrl: this.threadUrl(thread.id, ownerDm) ?? undefined,
            }),
            action.token,
          );
        }
      }
    }
  }

  private markCardActionHandled(
    key: string,
    action?: CardActionEvent,
    kind: 'approval' | 'input' | 'other' = 'other',
    targetId = '',
  ): void {
    this.handledCardActions.set(key, this.now());
    trimBoundedMap(this.handledCardActions);
    if (action) {
      this.parity.markActionHandled({
        kind,
        targetId,
        messageId: action.messageId,
        actionId: action.actionId,
        eventId: action.eventId || undefined,
      }, this.now());
    }
  }

  private recordRecentlyClosed(messageId: string, kind: 'approval' | 'input', threadId: string, label: string): void {
    this.recentlyClosed.set(messageId, { kind, threadId, label, at: this.now() });
    trimBoundedMap(this.recentlyClosed, 200);
  }

  private pruneRecentlyClosed(): void {
    const cutoff = this.now() - RECENT_CLOSED_TTL_MS;
    for (const [id, entry] of this.recentlyClosed) {
      if (entry.at < cutoff) this.recentlyClosed.delete(id);
    }
  }

  private liveThreadId(threadId: string | null): string | null {
    if (!threadId) return null;
    const thread = this.store.getThread(threadId);
    return thread && !thread.archivedAt ? thread.id : null;
  }

  private quotedThread(lookup: QuotedLookup): QuoteTarget {
    if (lookup === 'unknown') return { kind: 'unknown' };
    if (!lookup.quoted) return { kind: 'none' };
    const linked = this.store.feishuThreadOf(lookup.quoted);
    if (!linked) return { kind: 'unknown' };
    return this.liveThreadId(linked) ? { kind: 'bound', threadId: linked } : { kind: 'gone' };
  }

  /** Resolving can throw when the thread vanished underneath; that counts as already handled. */
  private resolveApproval(approvalId: string, decision: ApprovalDecision): boolean {
    try { return this.manager.resolveApproval(approvalId, decision); } catch { return false; }
  }

  /** A stop hands the waiting messages back; none of them may be answered to a later turn with the same words. */
  private forgetQueued(threadId: string): void {
    const dropped = new Set<string>();
    for (const [messageId, queued] of this.queuedByMessage) {
      if (queued.threadId === threadId) {
        this.queuedByMessage.delete(messageId);
        dropped.add(messageId);
      }
    }
    const rest = (this.awaiting.get(threadId) ?? []).filter(m => !dropped.has(m.id));
    if (rest.length) this.awaiting.set(threadId, rest); else this.awaiting.delete(threadId);
  }

  /** A quote of an archived or deleted thread is refused where it landed, not redirected to the active thread. */
  /**
   * A message that may quote the card of another conversation is not let at this conversation's
   * waiting approval or question. It changes nothing, and the person is told how to go on.
   */
  private async holdUnverifiedQuote(message: Inbound, waiting: 'approval' | 'input' | 'decision'): Promise<void> {
    const active = this.getActiveThreadId();
    const what = waiting === 'input' ? '提问' : '审批';
    const decision = waiting === 'decision';
    const body = decision
      ? '这条命令可能引用了一条审批卡片，但暂时查不到它属于哪个会话。为避免批错，命令没有执行，没有任何审批被处理。请稍后重新发送，或直接点审批卡片上的按钮。'
      : `这条消息可以回答当前的${what}，但它可能引用了别的会话的卡片，而暂时查不到。为避免答错，没有提交，这条${what}仍在等待。请稍后重新发送，或直接点卡片上的按钮。`;
    await this.replyCard(
      message.messageId,
      buildNoticeCard({ title: decision ? '没能确认要处理的审批' : '没能确认这条回答指向哪里', body, level: 'action' }),
      `${message.messageId}:quote:unknown`,
      active,
      (active && this.store.getThread(active)?.title) || 'LoopX',
    );
  }

  private async refuseGoneQuote(message: Inbound, command: boolean): Promise<void> {
    const body = command
      ? '这条引用指向的会话已归档或已删除，命令没有执行。不引用任何消息直接发送命令，即可作用于当前会话。'
      : '这条引用指向的会话已归档或已删除，消息没有发送。不引用任何消息直接发送，会续接当前会话；`/new` 可以开启新对话。';
    await this.replyCard(
      message.messageId,
      buildNoticeCard({ title: '引用的会话已不可用', body, level: 'action' }),
      `${message.messageId}:quote:gone`,
      null,
      'LoopX',
    );
  }

  private react(messageId: string, emojiType: string): Promise<void> {
    return this.run([
      'im', 'reactions', 'create',
      '--params', JSON.stringify({ message_id: messageId }),
      '--data', JSON.stringify({ reaction_type: { emoji_type: emojiType } }),
      '--as', 'bot',
    ]).then(() => undefined, () => undefined);
  }

  private async ensureBotOpenId(): Promise<string | undefined> {
    if (this.botOpenId !== null) return this.botOpenId || undefined;
    const identity = await this.identity();
    this.botOpenId = identity.botOpenId || '';
    return this.botOpenId || undefined;
  }

  /** Fetches the message a quick-trigger owner message quotes, for structured prompt context. */
  private async quotedContextOf(messageId: string): Promise<QuotedMessageContext | null> {
    if (!MESSAGE_ID_RE.test(messageId)) return null;
    try {
      const output = await this.api(
        'GET',
        `/open-apis/im/v1/messages/${messageId}`,
        undefined,
        undefined,
        { timeoutMs: this.options.lookupTimeoutMs ?? DEFAULT_LOOKUP_TIMEOUT_MS },
      );
      return parseQuotedMessageContext(output, messageId);
    } catch {
      return null;
    }
  }

  private async handleTopicControl(
    action: 'opt_in' | 'opt_out',
    group: GroupInbound,
    settings: FeishuSettings,
  ): Promise<void> {
    const chats = resolveTopicChats(settings);
    const next = chats.filter(chat => chat.chatId !== group.chatId);
    if (action === 'opt_in') next.push({ chatId: group.chatId });
    this.putSettings({ topicChats: next });
    this.markGroupReply(group.messageId, group.chatId);
    const enabled = action === 'opt_in';
    await this.replyCard(
      group.messageId,
      buildNoticeCard({
        title: enabled ? '话题群已接入' : '话题群已关闭',
        body: enabled
          ? '当前群已加入白名单。每个话题会绑定独立的 Workbench 会话；非主人消息不会被处理。需要 @ 机器人时可在设置中开启 mention 校验。'
          : '当前群已移出白名单。此后群消息和卡片操作都会被忽略，私信会话不受影响。',
        level: enabled ? 'done' : 'neutral',
        tag: enabled ? '已开启' : '已关闭',
      }),
      `${group.messageId}:topics:${action}`,
      null,
      'LoopX',
    );
  }

  /** The text of a message becomes a turn as it is: nothing about Feishu is added to what the agent reads. */
  private async receive(inbound: Inbound, group?: GroupInbound): Promise<void> {
    if (this.stopped) return;
    // Also support direct callers/tests that pass the parsed group event as the only argument.
    if (!group && (inbound as GroupInbound).chatType === 'group') group = inbound as GroupInbound;
    const settings = this.getSettings();
    let decision: GroupInboundDecision | null = null;

    // Group authorization happens before dedupe/seen writes, records, reactions or replies.
    if (group) {
      const enrolled = resolveTopicChats(settings).find(chat => chat.chatId === group.chatId);
      if (enrolled?.requireMention === true && group.sender === settings.owner && settings.owner) {
        await this.ensureBotOpenId();
      }
      decision = evaluateGroupInbound(group, settings, this.botOpenId || undefined);
      if (decision.action === 'drop') return;
      this.markGroupReply(group.messageId, group.chatId);
    }

    if (!this.store.feishuSeen(inbound.messageId)) return;

    if (decision?.action === 'opt_in' || decision?.action === 'opt_out') {
      try {
        await this.handleTopicControl(decision.action, group!, settings);
      } catch (e) {
        this.record(inbound.messageId, 'in', null, '', 'failed', e instanceof HttpError ? e.message : 'failed');
      }
      return;
    }

    if (!settings.owner) {
      // An unpaired bot stays silent in groups; the DM pairing hint is unchanged.
      if (group) return;
      this.pendingOwner = inbound.sender;
      this.record(inbound.messageId, 'in', null, '', 'dropped', 'owner_missing');
      // Say once why nothing happened, so the person knows where to go next.
      if (!this.hinted.has(inbound.sender)) {
        this.hinted.add(inbound.sender);
        await this.replyMarkdown(
          inbound.messageId,
          '[LoopX] 还没有绑定主人。请回到 LoopX 的「飞书」设置页，点「绑定这个账号」，再发一次。',
          `${inbound.messageId}:hint`,
          null,
          '',
        );
      }
      return;
    }
    if (inbound.sender !== settings.owner) {
      this.record(inbound.messageId, 'in', null, '', 'dropped', 'not_owner');
      return;
    }
    if (!group) {
      this.dmChats.record(inbound.chatId);
      // Only an accepted owner p2p inbound may make later cards eligible for ct1. tickets.
      this.rememberOwnerDmInbound(inbound);
    }

    const acceptedTopic = decision?.action === 'accept' ? decision : null;
    if (group && !acceptedTopic) return;
    if (acceptedTopic) inbound = { ...inbound, text: acceptedTopic.cleanedText };

    if (inbound.unsupportedType) {
      this.record(inbound.messageId, 'in', null, '', 'dropped', 'unsupported');
      // An image the CLI rendered without its key cannot be downloaded. That is not "images are unsupported".
      const body = inbound.unsupportedType === 'image'
        ? '这条图片消息没有带上可读取的图片标识，没能读出来。请重新发送这张图片。'
        : `目前暂不支持处理「${UNSUPPORTED_TYPE_LABELS[inbound.unsupportedType] ?? inbound.unsupportedType}」消息，请发送纯文本、富文本或图片。`;
      await this.replyCard(
        inbound.messageId,
        buildNoticeCard({ title: '暂不支持此类消息', body, level: 'action', tag: '格式提示' }),
        `${inbound.messageId}:unsupported`,
        null,
        'LoopX',
      );
      return;
    }

    let text = inbound.text;
    const imageKeys = inbound.images ?? [];
    // The words reach the agent exactly as written, so one too long is refused rather than cut.
    if ((!text.trim() && imageKeys.length === 0) || text.length > MAX_INBOUND) {
      this.record(inbound.messageId, 'in', null, '', 'dropped', 'unsupported');
      return;
    }

    // A video or file inside a rich-text message cannot be read; its words and images still go through.
    if (inbound.partialUnsupported) {
      await this.replyCard(
        inbound.messageId,
        buildNoticeCard({
          title: '部分内容没有处理',
          body: `这条富文本里的${inbound.partialUnsupported}附件读不了，本次只处理了其中的文字和图片。`,
          level: 'info',
          tag: '格式提示',
        }),
        `${inbound.messageId}:partial`,
        null,
        'LoopX',
      );
    }

    // lark-cli before 1.0.69 leaves the quoted message out of the event line: ask for it before anything routes on it.
    const lookup = inbound.parent ? { quoted: inbound.parent } : await this.quotedMessageOf(inbound.messageId);
    const message = { ...inbound, parent: lookup === 'unknown' ? null : lookup.quoted };

    let topicThreadId: string | null = null;
    let topicRootMessageId = group?.rootId ?? group?.messageId ?? '';
    let topicKey: string | null = null;
    let inQuickReplyChain = false;
    if (group && acceptedTopic) {
      topicKey = acceptedTopic.topicKey;
      const existing = this.topicThreads.get(group.chatId, topicKey);
      let liveThreadId = existing ? this.liveThreadId(existing.threadId) : null;
      // A reply inside a quick-trigger spawn is message-chain scoped and takes precedence over
      // the topic's long-lived main binding, even when root_id/thread_id are present.
      if (group.parent) {
        const parentThreadId = this.liveThreadId(this.store.feishuThreadOf(group.parent));
        if (parentThreadId && this.quickThreads.has(parentThreadId)) {
          liveThreadId = parentThreadId;
          inQuickReplyChain = true;
        }
      }
      // Older/flat reply events may only name their immediate parent. A linked parent still keeps
      // the conversation in the same topic even when root_id/thread_id are absent.
      if (!liveThreadId && !group.feishuThreadId && !group.rootId && group.parent) {
        liveThreadId = this.liveThreadId(this.store.feishuThreadOf(group.parent));
      }
      topicThreadId = liveThreadId;
      topicRootMessageId = existing?.rootMessageId || group.rootId || (liveThreadId && group.parent ? group.parent : group.messageId);
    }
    const hadExistingTopicBinding = Boolean(topicThreadId);

    // Group routing is always scoped by the topic binding. A quoted DM message can never redirect
    // a group turn into the owner's private active conversation.
    const quoted: QuoteTarget = group
      ? topicThreadId ? { kind: 'bound', threadId: topicThreadId } : { kind: 'none' }
      : this.quotedThread(lookup);

    const groupScope: GroupCommandScope | undefined = group && acceptedTopic && topicKey ? {
      topicKey,
      get threadId() { return topicThreadId; },
      rootMessageId: topicRootMessageId || group.messageId,
      bindThread: (threadId: string) => {
        topicThreadId = threadId;
        this.topicThreads.set({
          chatId: group.chatId,
          topicKey: topicKey!,
          threadId,
          rootMessageId: topicRootMessageId,
          inThread: true,
        });
      },
      clearThread: () => {
        topicThreadId = null;
        this.topicThreads.delete(group.chatId, topicKey!);
      },
    } : undefined;

    let threadId: string | null = null;
    let title = text.trim().replace(/\s+/g, ' ').slice(0, 40) || '图片消息';
    const quick = imageKeys.length === 0 ? matchQuickTrigger(text, settings) : { matched: false as const };
    if (quick.matched) {
      const quotedContext = message.parent ? await this.quotedContextOf(message.parent) : null;
      const composed = composeQuickTriggerPrompt(quick.phrase, quick.restText, quotedContext);
      text = composed.prompt;
      title = composed.title;
    }
    let keepDmActive = quick.matched && !group;

    // Commands and interaction replies run inside the same guard as the turn: a failure in either
    // is recorded and answered, not lost with the queue.
    try {
      let forceNew = quick.matched;
      if (!quick.matched && imageKeys.length === 0) {
        const slash = parseSlashCommand(text);
        if (slash) {
          const res = await this.handleSlashCommand(slash.cmd, slash.rest, message, settings, quoted, groupScope);
          if (res.handled) {
            const recordThread = group ? topicThreadId : this.getActiveThreadId();
            this.record(message.messageId, 'in', recordThread, slash.cmd, res.dropped ? 'dropped' : 'received', res.dropped);
            return;
          }
          if (res.forceNew) forceNew = true;
          if (res.overrideText !== undefined) text = res.overrideText;
          title = text.trim().replace(/\s+/g, ' ').slice(0, 40) || '图片消息';
        }

        const replied = forceNew ? null : await this.tryResolveInteractionByText(
          message,
          quoted,
          false,
          groupScope ? { threadId: topicThreadId } : undefined,
        );
        if (replied) {
          const recordThread = group ? topicThreadId : this.getActiveThreadId();
          this.record(message.messageId, 'in', recordThread, text.trim().slice(0, 40), replied.dropped ? 'dropped' : 'received', replied.dropped);
          return;
        }
      }

      if (!forceNew) {
        if (group) {
          if (topicThreadId) threadId = topicThreadId;
        } else {
          // 1. A quote routes back to the quoted message's thread and makes that thread active again.
          if (quoted.kind === 'gone') {
            this.record(message.messageId, 'in', null, '', 'dropped', 'quoted_thread_gone');
            await this.refuseGoneQuote(message, false);
            return;
          }
          // 2. A direct message continues the active thread.
          threadId = quoted.kind === 'bound' ? quoted.threadId : this.getActiveThreadId();
        }
      }
      if (!group && threadId && this.quickThreads.has(threadId)) keepDmActive = true;

      void this.react(message.messageId, 'OnIt');
      const images = imageKeys.length > 0 ? await this.downloadImages(message.messageId, imageKeys) : [];

      if (!threadId) {
        if (!settings.agent || !settings.cwd) throw new HttpError(400, 'owner_missing');
        const created = await this.manager.createThread({ agent: settings.agent, cwd: settings.cwd, title });
        threadId = created.id;
      } else {
        title = this.store.getThread(threadId)?.title ?? title;
      }

      const preserveTopicBinding = inQuickReplyChain || (quick.matched && hadExistingTopicBinding);
      if (group && acceptedTopic && topicKey && !preserveTopicBinding) {
        topicThreadId = threadId;
        this.topicThreads.set({
          chatId: group.chatId,
          topicKey,
          threadId,
          rootMessageId: topicRootMessageId || group.messageId,
          inThread: true,
        });
      }
      // Quick-trigger spawns are message/reply-chain scoped. In DM they also deliberately leave
      // the active conversation untouched; group traffic never touches the DM active pointer.
      if (quick.matched) this.quickThreads.remember(threadId, message.messageId);
      if (quick.matched) {
        this.quickReactions.add(message.messageId);
        trimBoundedSet(this.quickReactions);
      }
      if (!group && !keepDmActive) this.setActiveThreadId(threadId);
      this.store.feishuLink(message.messageId, message.chatId, threadId, message.sender);
      this.record(message.messageId, 'in', threadId, title, 'received');

      const list = this.awaiting.get(threadId) ?? [];
      list.push({ id: message.messageId, text: text.trim() });
      this.awaiting.set(threadId, list);

      const started = await this.manager.startTurn(
        threadId,
        { text, ...(images.length ? { images } : {}), queue: true },
        undefined,
        false,
        undefined,
        turnId => this.bindTurn(turnId, message.messageId, threadId!),
      );
      if ('queued' in started && started.queued) {
        this.queuedByMessage.set(message.messageId, { threadId, queuedId: started.id });
      }
    } catch (e) {
      const reason = e instanceof HttpError ? e.message : 'failed';
      this.record(message.messageId, 'in', threadId, title, 'failed', reason);
      if (threadId) this.unawait(threadId, message.messageId);
      // An error's own text is not shown: it can carry paths and command lines. The record keeps the kind.
      await this.replyCard(
        message.messageId,
        buildNoticeCard({
          title: '没能处理这条消息',
          body: reason === 'failed' ? '处理这条消息时出错，消息没有发给智能体。请稍后重新发送。' : `原因：${reason}`,
          level: 'error',
          tag: '失败',
        }),
        `${message.messageId}:error`,
        threadId,
        title,
      );
    }
  }

  // --- answering & live progress ---

  private baseUrl(): string { return this.store.hubSetting<{ baseUrl?: string }>('push', {}).baseUrl ?? ''; }

  private rememberOwnerDmInbound(message: Inbound): void {
    if (message.chatId) { this.ownerDmChats.add(message.chatId); trimBoundedSet(this.ownerDmChats); }
    this.ownerDmMessages.add(message.messageId);
    trimBoundedSet(this.ownerDmMessages);
  }

  /** True when this chat has positive evidence of being an owner topic-group route. */
  private isKnownGroupChat(chatId: string): boolean {
    if (!chatId) return false;
    if (resolveTopicChats(this.getSettings()).some(chat => chat.chatId === chatId)) return true;
    if (this.topicThreads.list().some(binding => binding.chatId === chatId)) return true;
    for (const context of this.topicCardContexts.values()) {
      if (context.chatId === chatId) return true;
    }
    for (const knownChatId of this.groupReplyContext.values()) {
      if (knownChatId === chatId) return true;
    }
    return false;
  }

  private isOwnerDmTarget(messageId: string | null): boolean {
    if (!messageId) return false;
    // Group evidence wins over any recipient/owner fallback. This also covers a thread with both
    // DM and topic history and a daemon restart whose in-memory caches are gone.
    if (this.groupReplyContext.has(messageId)) return false;
    if (this.ownerDmMessages.has(messageId)) return true;
    const owner = this.getSettings().owner;
    if (!owner || this.store.feishuRecipientOf(messageId) !== owner) return false;
    const chatId = this.store.feishuChatOf(messageId);
    if (chatId) {
      if (this.isKnownGroupChat(chatId)) return false;
      // Topic groups persist the same owner recipient as DMs, so recipient alone is not proof.
      // New DM inbounds are recorded before any card is sent; unknown chat ids fail closed.
      return this.ownerDmChats.has(chatId) || this.dmChats.load().has(chatId);
    }
    // Legacy pre-topic DM rows may have no chat id but were still owner-addressed.
    return true;
  }

  private isOwnerDmAction(action: CardActionEvent): boolean {
    if (action.chatType === 'p2p') return true;
    // Never infer DM from a missing or explicitly non-p2p type once a group is indicated.
    if (action.chatType) return false;
    if (!action.chatId) return false;
    if (this.isKnownGroupChat(action.chatId)) return false;
    if (this.ownerDmChats.has(action.chatId) || this.dmChats.load().has(action.chatId)) return true;
    // After a restart the original card row still carries its verified p2p chat and recipient.
    const originalChat = this.store.feishuChatOf(action.messageId);
    return originalChat === action.chatId && this.isOwnerDmTarget(action.messageId);
  }

  private threadUrl(threadId: string, ownerDm = false): string | null {
    const base = this.baseUrl().trim();
    if (!base) return null;
    const openUrl = `${base}/#/thread/${encodeURIComponent(threadId)}`;
    return ownerDm ? this.options.signOwnerUrl?.(openUrl, base) ?? openUrl : openUrl;
  }

  private unawait(threadId: string, id: string): void {
    const rest = (this.awaiting.get(threadId) ?? []).filter(m => m.id !== id);
    if (rest.length) this.awaiting.set(threadId, rest); else this.awaiting.delete(threadId);
  }

  private bindTurn(turnId: string, messageId: string, threadId: string): void {
    this.bound.set(turnId, messageId);
    this.queuedByMessage.delete(messageId);
    this.unawait(threadId, messageId);
  }

  private startProgressTracking(turnId: string, threadId: string, targetMessageId: string): void {
    if (this.progress.has(turnId)) return;
    const title = this.store.getThread(threadId)?.title ?? '对话';
    const state: TurnProgress = {
      turnId,
      threadId,
      targetMessageId,
      title,
      startedAt: this.now(),
      phase: 'starting',
      toolCount: 0,
      recentSteps: [],
      progressMessageId: null,
      delayTimer: null,
      throttleTimer: null,
      lastUpdateAt: 0,
      dirty: false,
      ownerDm: this.isOwnerDmTarget(targetMessageId),
      ended: false,
      sending: Promise.resolve(),
    };
    const delay = this.progressDelayMs();
    state.delayTimer = setTimeout(() => {
      state.delayTimer = null;
      if (state.ended || this.stopped || state.phase === 'waiting') return;
      this.enqueueProgressUpdate(state, true);
    }, delay);
    state.delayTimer.unref();
    this.progress.set(turnId, state);
  }

  private scheduleProgressUpdate(state: TurnProgress): void {
    if (state.ended || this.stopped) return;
    state.dirty = true;
    // Wait until the initial delay timer creates the progress card so fast turns stay single-card.
    if (!state.progressMessageId) {
      if (!state.delayTimer && state.phase !== 'waiting') {
        const elapsed = this.now() - state.startedAt;
        const remaining = Math.max(0, this.progressDelayMs() - elapsed);
        state.delayTimer = setTimeout(() => {
          state.delayTimer = null;
          if (state.ended || this.stopped || state.phase === 'waiting') return;
          this.enqueueProgressUpdate(state, true);
        }, remaining);
        state.delayTimer.unref();
      }
      return;
    }
    if (state.throttleTimer) return;
    const elapsed = this.now() - state.lastUpdateAt;
    const wait = Math.max(0, this.progressThrottleMs() - elapsed);
    state.throttleTimer = setTimeout(() => {
      state.throttleTimer = null;
      if (state.ended || this.stopped || !state.dirty) return;
      this.enqueueProgressUpdate(state, false);
    }, wait);
    state.throttleTimer.unref();
  }

  private enqueueProgressUpdate(state: TurnProgress, createIfMissing: boolean): void {
    state.sending = state.sending.catch(() => undefined).then(async () => {
      if (state.ended || this.stopped) return;
      state.dirty = false;
      state.lastUpdateAt = this.now();
      const rendered = buildProgressCard({
        title: this.store.getThread(state.threadId)?.title ?? state.title,
        phase: state.phase,
        toolCount: state.toolCount,
        recentSteps: state.recentSteps,
        elapsedMs: Math.max(0, this.now() - state.startedAt),
        threadId: state.threadId,
        threadUrl: this.threadUrl(state.threadId, state.ownerDm) ?? undefined,
      });
      if (!state.progressMessageId) {
        if (!createIfMissing) return;
        const sentId = await this.sendInteractiveCardOnly(
          state.targetMessageId,
          rendered,
          `${state.threadId}:${state.turnId}:progress`,
          state.threadId,
        );
        if (sentId) {
          state.progressMessageId = sentId;
          if (state.dirty && !state.ended) this.scheduleProgressUpdate(state);
        }
      } else {
        await this.updateCard(state.progressMessageId, rendered);
      }
    });
  }

  private stopProgressTimers(state: TurnProgress): void {
    if (state.delayTimer) clearTimeout(state.delayTimer);
    if (state.throttleTimer) clearTimeout(state.throttleTimer);
    state.delayTimer = null;
    state.throttleTimer = null;
  }

  private closeTurnPendingCards(threadId: string, turnId: string): void {
    for (const tracked of [...this.approvalCards.values()]) {
      if (tracked.threadId === threadId && tracked.turnId === turnId && !tracked.closed) {
        this.closeTrackedApproval(tracked, 'ended');
      }
    }
    for (const tracked of [...this.inputCards.values()]) {
      if (tracked.threadId === threadId && tracked.turnId === turnId && !tracked.closed) {
        this.closeTrackedInput(tracked, 'ended');
      }
    }
  }

  private closeTrackedApproval(tracked: TrackedApprovalCard, outcome: 'web' | 'ended', chosenLabel?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.approvalCards.delete(tracked.approvalId);
    if (tracked.resolvedLocally) return;
    const label = outcome === 'ended' ? '已结束' : '已在网页端处理';
    this.parity.markSettled({
      kind: 'approval',
      id: tracked.approvalId,
      threadId: tracked.threadId,
      cardMessageId: tracked.cardMessageId,
      source: outcome === 'ended' ? 'ended' : 'web',
      outcome,
      label: chosenLabel ? `${label}：${chosenLabel}` : label,
      settledAt: this.now(),
    });
    if (tracked.cardMessageId) this.parity.attachCardMessage('approval', tracked.approvalId, tracked.cardMessageId);
    void tracked.sending.catch(() => undefined).then(async () => {
      if (this.stopped || !tracked.cardMessageId) return;
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, 'approval', tracked.threadId, label);
      const rendered = buildResolvedApprovalCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        outcome,
        chosenLabel,
        threadUrl: this.threadUrl(tracked.threadId, tracked.ownerDm) ?? undefined,
      });
      await this.updateCard(tracked.cardMessageId, rendered);
    });
  }

  private closeTrackedInput(tracked: TrackedInputCard, outcome: 'web' | 'ended', answerSummary?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.inputCards.delete(tracked.inputId);
    if (tracked.resolvedLocally) return;
    const label = outcome === 'ended' ? '已结束' : '已在网页端处理';
    this.parity.markSettled({
      kind: 'input',
      id: tracked.inputId,
      threadId: tracked.threadId,
      cardMessageId: tracked.cardMessageId,
      source: outcome === 'ended' ? 'ended' : 'web',
      outcome,
      label: answerSummary ? `${label}：${answerSummary}` : label,
      settledAt: this.now(),
    });
    if (tracked.cardMessageId) this.parity.attachCardMessage('input', tracked.inputId, tracked.cardMessageId);
    void tracked.sending.catch(() => undefined).then(async () => {
      if (this.stopped || !tracked.cardMessageId) return;
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, 'input', tracked.threadId, label);
      const rendered = buildResolvedInputCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        outcome,
        answerSummary,
        threadUrl: this.threadUrl(tracked.threadId, tracked.ownerDm) ?? undefined,
      });
      await this.updateCard(tracked.cardMessageId, rendered);
    });
  }

  private onEvent(ev: StoredEvent): void {
    if (!ev.threadId || this.stopped) return;
    const threadId = ev.threadId;

    if (ev.type === 'turn.started' && ev.turnId) {
      let target = this.bound.get(ev.turnId);
      if (!target) {
        // Fallback match for turns started without beforeStart (such as tests or recovery hooks). A message
        // still queued in the manager binds when its own turn starts, so the same words are not taken from it.
        const asked = String(ev.data.displayText ?? ev.data.text ?? '').trim();
        const match = this.awaiting.get(threadId)?.find(m => m.text === asked && !this.queuedByMessage.has(m.id));
        if (match) {
          this.bindTurn(ev.turnId, match.id, threadId);
          target = match.id;
        }
      }
      if (target && this.getSettings().enabled && !ev.data.background && ev.data.silent !== true) {
        const origin = turnOrigin({ data: ev.data });
        if (!origin.imported && !origin.fromTerminal && !origin.control) {
          this.startProgressTracking(ev.turnId, threadId, target);
        }
      }
      return;
    }

    if (ev.type === 'approval.resolved') {
      const approvalId = String(ev.data.approvalId ?? '');
      const tracked = this.approvalCards.get(approvalId);
      if (tracked && !tracked.resolvedLocally) {
        const decision = object(ev.data.decision);
        const opt = typeof decision.optionId === 'string'
          ? tracked.options.find(o => o.optionId === decision.optionId)
          : undefined;
        const outcome = decision.cancelled ? 'ended' : 'web';
        this.closeTrackedApproval(tracked, outcome, opt ? approvalOptionLabel(opt) : undefined);
      }
      const prog = ev.turnId ? this.progress.get(ev.turnId) : undefined;
      if (prog && !prog.ended && prog.phase === 'waiting') {
        prog.phase = 'thinking';
        this.scheduleProgressUpdate(prog);
      }
      return;
    }

    if (ev.type === 'input.resolved') {
      const inputId = String(ev.data.inputId ?? '');
      const tracked = this.inputCards.get(inputId);
      if (tracked && !tracked.resolvedLocally) {
        const resolution = summarizeWebInputResolution(ev.data, tracked.questions);
        this.closeTrackedInput(tracked, resolution.outcome, resolution.answerSummary);
      }
      const prog = ev.turnId ? this.progress.get(ev.turnId) : undefined;
      if (prog && !prog.ended && prog.phase === 'waiting') {
        prog.phase = 'thinking';
        this.scheduleProgressUpdate(prog);
      }
      return;
    }

    // Track live progress milestones (strictly safe metadata only — never reasoning text or tool output).
    if (ev.turnId && (ev.type === 'tool.start' || ev.type === 'tool.end' || ev.type === 'reasoning.delta' || ev.type === 'message.delta')) {
      const prog = this.progress.get(ev.turnId);
      if (prog && !prog.ended) {
        if (ev.type === 'reasoning.delta') {
          if (prog.phase === 'starting') prog.phase = 'thinking';
          this.scheduleProgressUpdate(prog);
        } else if (ev.type === 'tool.start') {
          prog.phase = 'tool';
          prog.toolCount += 1;
          // A tool title can be its command line, so it is masked like the approval card's.
          const stepTitle = typeof ev.data.title === 'string' && ev.data.title.trim()
            ? oneLine(maskFeishuSecrets(maskFeishuEmails(ev.data.title))).slice(0, 50)
            : typeof ev.data.kind === 'string' && ev.data.kind.trim()
              ? `执行 ${ev.data.kind.trim()}`
              : `步骤 #${prog.toolCount}`;
          prog.recentSteps.push(stepTitle);
          if (prog.recentSteps.length > 4) prog.recentSteps.splice(0, prog.recentSteps.length - 4);
          this.scheduleProgressUpdate(prog);
        } else if (ev.type === 'tool.end') {
          this.scheduleProgressUpdate(prog);
        } else if (ev.type === 'message.delta') {
          prog.phase = 'responding';
          this.scheduleProgressUpdate(prog);
        }
      }
      return;
    }

    if (!this.getSettings().enabled) return;
    const end = turnOutcome(ev);
    const waiting = ev.type === 'approval.request' || ev.type === 'input.request';
    if (!end && !waiting) return;

    const started = ev.turnId ? this.store.listEventsOfType(threadId, 'turn.started').find(e => e.turnId === ev.turnId) : undefined;
    if (started?.data.background || ev.data.silent === true) return;
    const origin = turnOrigin(started ?? { data: ev.data });
    if (origin.imported || origin.fromTerminal || origin.control || ev.data.imported || ev.data.fromTerminal || end?.imported || end?.fromTerminal) return;
    const target = this.targetOf(threadId, ev.turnId, Boolean(ev.data.quiet));
    if (!target) return;

    const thread = this.store.getThread(threadId);
    const title = thread?.title ?? '';
    const ownerDm = this.isOwnerDmTarget(target);

    if (ev.type === 'approval.request') {
      const approvalId = String(ev.data.approvalId ?? '');
      const dedupKey = approvalId || `${threadId}:${ev.turnId}:approval`;
      if (this.notifiedApprovals.has(dedupKey)) return;
      this.notifiedApprovals.add(dedupKey);
      trimBoundedSet(this.notifiedApprovals);

      const options: PermissionOption[] = Array.isArray(ev.data.options)
        ? (ev.data.options as PermissionOption[])
        : [];
      const reqTitle = typeof ev.data.title === 'string' && ev.data.title.trim() ? ev.data.title : '待确认操作';
      const toolCall = ev.data.toolCall && typeof ev.data.toolCall === 'object'
        ? ev.data.toolCall as Record<string, unknown>
        : undefined;

      const prog = ev.turnId ? this.progress.get(ev.turnId) : undefined;
      if (prog && !prog.ended) {
        prog.phase = 'waiting';
        this.scheduleProgressUpdate(prog);
      }

      const rendered = buildApprovalCard({
        approvalId,
        threadId,
        threadTitle: title,
        title: reqTitle,
        toolCall,
        options,
        threadUrl: this.threadUrl(threadId, ownerDm) ?? undefined,
      });

      const tracked: TrackedApprovalCard = {
        approvalId,
        threadId,
        turnId: ev.turnId ?? '',
        threadTitle: title,
        title: reqTitle,
        options,
        cardMessageId: null,
        sending: Promise.resolve(),
        ownerDm,
        resolvedLocally: false,
        closed: false,
        at: this.now(),
      };
      if (approvalId) this.approvalCards.set(approvalId, tracked);

      tracked.sending = this.replyCard(target, rendered, `${threadId}:${ev.seq}`, threadId, title).then(sentId => {
        if (sentId) {
          tracked.cardMessageId = sentId;
          this.parity.attachCardMessage('approval', approvalId, sentId);
          if (!tracked.closed && approvalId) this.cardIndex.set(sentId, { kind: 'approval', id: approvalId });
        } else {
          this.options.onCarryFailed?.(ev);
        }
      });
      return;
    }

    if (ev.type === 'input.request') {
      if (ev.data.auto) return;
      const inputId = String(ev.data.inputId ?? '');
      const dedupKey = inputId || `${threadId}:${ev.turnId}:input`;
      if (this.notifiedInputs.has(dedupKey)) return;
      this.notifiedInputs.add(dedupKey);
      trimBoundedSet(this.notifiedInputs);

      const rawQuestions = Array.isArray(ev.data.questions) ? (ev.data.questions as UserQuestion[]) : [];
      const questions = mergeQuestionCompanions(rawQuestions, true);
      const reqTitle = typeof ev.data.title === 'string' ? ev.data.title : '';
      const kind: 'question' | 'plan' = ev.data.kind === 'plan' ? 'plan' : 'question';
      const plan = typeof ev.data.plan === 'string' ? ev.data.plan : undefined;

      const prog = ev.turnId ? this.progress.get(ev.turnId) : undefined;
      if (prog && !prog.ended) {
        prog.phase = 'waiting';
        this.scheduleProgressUpdate(prog);
      }

      const rendered = buildInputCard({
        inputId,
        threadId,
        threadTitle: title,
        title: reqTitle,
        kind,
        plan,
        questions,
        threadUrl: this.threadUrl(threadId, ownerDm) ?? undefined,
      });

      const tracked: TrackedInputCard = {
        inputId,
        threadId,
        turnId: ev.turnId ?? '',
        threadTitle: title,
        title: reqTitle,
        kind,
        plan,
        questions,
        cardMessageId: null,
        sending: Promise.resolve(),
        ownerDm,
        resolvedLocally: false,
        closed: false,
        at: this.now(),
      };
      if (inputId) this.inputCards.set(inputId, tracked);

      tracked.sending = this.replyCard(target, rendered, `${threadId}:${ev.seq}`, threadId, title).then(sentId => {
        if (sentId) {
          tracked.cardMessageId = sentId;
          this.parity.attachCardMessage('input', inputId, sentId);
          if (!tracked.closed && inputId) this.cardIndex.set(sentId, { kind: 'input', id: inputId });
        } else {
          this.options.onCarryFailed?.(ev);
        }
      });
      return;
    }

    if (!end) return;
    const boundTarget = ev.turnId ? this.bound.get(ev.turnId) : undefined;
    const initiatedInLark = Boolean(boundTarget);
    if (boundTarget && this.quickReactions.delete(boundTarget)) void this.react(boundTarget, 'DONE');
    if (ev.turnId) {
      this.bound.delete(ev.turnId);
      this.closeTurnPendingCards(threadId, ev.turnId);
    }

    const prog = ev.turnId ? this.progress.get(ev.turnId) : undefined;
    if (prog) {
      this.progress.delete(ev.turnId!);
      prog.ended = true;
      this.stopProgressTimers(prog);
    }

    const answer = end.outcome === 'ok'
      ? turnAnswer(this.store.listEvents(threadId, 0, -1), ev.turnId ?? null, Number.MAX_SAFE_INTEGER)
      : '';
    const rendered = buildAnswerCard({
      title: title || 'LoopX',
      answer,
      outcome: end.outcome,
      errorMessage: (end.outcome === 'error' || end.outcome === 'interrupted') && end.message ? String(end.message) : undefined,
      threadUrl: this.threadUrl(threadId, ownerDm) ?? undefined,
      durationMs: prog ? Math.max(0, this.now() - prog.startedAt) : undefined,
      agentLabel: thread?.agent,
      toolCount: prog?.toolCount,
    });

    const mirrorKey = initiatedInLark
      ? null
      : FeishuParityLedger.mirrorKey(threadId, ev.turnId, ev.seq);
    // The persisted ledger makes a replayed web turn a no-op even after a daemon restart.
    if (mirrorKey && !this.parity.beginMirror(mirrorKey)) return;

    const finalize = async () => {
      let delivered = false;
      try {
        if (prog) {
          await prog.sending.catch(() => undefined);
          if (prog.progressMessageId) {
            const updated = await this.updateCard(prog.progressMessageId, rendered);
            if (updated) {
              delivered = true;
              this.record(`${threadId}:${ev.seq}`, 'out', threadId, title, 'sent');
              return;
            }
          }
        }
        const sent = await this.replyCard(target, rendered, `${threadId}:${ev.seq}`, threadId, title);
        delivered = sent !== null;
        // The answer could not replace the progress card. It went out as a message of its own, so
        // settle that card: it must not keep saying the turn is still running.
        if (prog?.progressMessageId) {
          await this.updateCard(prog.progressMessageId, buildProgressSettledCard({
            title: prog.title,
            answered: sent !== null,
            threadUrl: this.threadUrl(threadId, ownerDm) ?? undefined,
          }));
        }
        if (!sent) this.options.onCarryFailed?.(ev);
      } finally {
        if (mirrorKey) this.parity.finishMirror(mirrorKey, delivered);
      }
    };
    void finalize();
  }

  /** The recipient of the message this chat will reply to. Older links may have no known recipient. */
  coveringRecipient(event: { threadId: string; turnId: string | null; news: 'waiting' | 'failure'; quiet: boolean }): string | null {
    if (this.stopped || !this.getSettings().enabled || this.realtime !== 'live') return null;
    const target = this.targetOf(event.threadId, event.turnId, event.quiet);
    return target ? this.store.feishuRecipientOf(target) : null;
  }

  /** The Feishu message a waiting or finished turn is answered to; null for a turn this chat does not carry. */
  private targetOf(threadId: string, turnId: string | null, quiet: boolean): string | null {
    const bound = turnId ? this.bound.get(turnId) : undefined;
    if (bound) return bound;
    const settings = this.getSettings();
    const topic = this.topicThreads.findEnrolledByThreadId(threadId, settings);
    const last = this.store.feishuLastOf(threadId);
    // A thread switched into a topic may have older DM links. Never answer a web turn in that DM
    // when the thread is currently bound to an opted-in group topic.
    const topicLast = topic && last && this.feishuChatOf(last) !== topic.chatId ? null : last;
    const mirror = resolveMirrorTarget({
      quiet,
      echoWeb: settings.echoWeb,
      lastLinkedMessageId: topic ? topicLast : last,
      enrolledTopicRootMessageId: topic ? (topic.rootMessageId || last) : null,
    });
    if (!mirror) return null;
    if (mirror.isTopicMirror && topic) this.markGroupReply(mirror.targetMessageId, topic.chatId);
    return mirror.targetMessageId;
  }

  /** Sends an interactive card without fallback (used for ephemeral progress placeholders). */
  private async sendInteractiveCardOnly(
    to: string,
    rendered: RenderedFeishuCard,
    key: string,
    threadId: string | null,
  ): Promise<string | null> {
    this.prepareReplyContext(to, threadId);
    const idempotency = createHash('sha1').update(key).digest('hex').slice(0, 40);
    try {
      const sent = sentMessageId(await this.reply(to, 'interactive', rendered.cardJson, idempotency));
      if (sent) this.rememberSentMessage(to, sent, threadId);
      return sent;
    } catch {
      return null;
    }
  }

  /** Updates an already-sent interactive card in place (via callback token when available, else PATCH message). */
  private async updateCard(messageId: string, rendered: RenderedFeishuCard, callbackToken?: string): Promise<boolean> {
    if (!MESSAGE_ID_RE.test(messageId) || this.stopped) return false;
    if (callbackToken) {
      try {
        await this.api('POST', '/open-apis/interactive/v1/card/update', { token: callbackToken, card: rendered.card });
        return true;
      } catch {
        // Token may be expired or exhausted; fall through to message PATCH.
      }
    }
    try {
      await this.api('PATCH', `/open-apis/im/v1/messages/${messageId}`, { content: rendered.cardJson });
      return true;
    } catch {
      return false;
    }
  }

  /**
   * Sends a semantic Card 2.0 reply with deterministic retries and automatic fallback to masked
   * rich text whenever the CLI or Feishu platform rejects the interactive card.
   */
  private async replyCard(
    to: string,
    rendered: RenderedFeishuCard,
    key: string,
    threadId: string | null,
    title: string,
  ): Promise<string | null> {
    this.prepareReplyContext(to, threadId);
    const record = this.record(key, 'out', threadId, title, 'failed');
    const idempotency = createHash('sha1').update(key).digest('hex').slice(0, 40);
    let lastKind: RunErrorKind = 'cli_failed';

    for (let attempt = 0; attempt < 3 && !this.stopped; attempt++) {
      try {
        const sent = sentMessageId(await this.reply(to, 'interactive', rendered.cardJson, idempotency));
        if (sent) this.rememberSentMessage(to, sent, threadId);
        record.result = 'sent';
        record.reason = null;
        return sent;
      } catch (e) {
        const err = e instanceof CliRunError ? e : new CliRunError('cli_failed');
        lastKind = err.kind;
        record.reason = err.message;
        if (err.kind === 'sensitive_rejected') {
          const safe = buildSensitiveFallbackCard(threadId ? (this.threadUrl(threadId, this.isOwnerDmTarget(to)) ?? undefined) : undefined);
          const safeKey = createHash('sha1').update(`${key}:safe`).digest('hex').slice(0, 40);
          try {
            const sent = sentMessageId(await this.reply(to, 'interactive', safe.cardJson, safeKey));
            if (sent) this.rememberSentMessage(to, sent, threadId);
            record.result = 'sent';
            record.reason = null;
            return sent;
          } catch {
            // Fall through to masked rich-text fallback below.
            break;
          }
        }
        if (err.kind === 'card_rejected' || err.kind === 'cli_missing') break;
        if (attempt < 2) {
          await new Promise(r => { const t = setTimeout(r, (this.options.retryMs ?? 1000) * (attempt + 1)); t.unref(); });
        }
      }
    }

    // Automatic rich-text fallback when interactive card delivery is rejected or unsupported (skip on timeout/missing CLI).
    if (!this.stopped && (lastKind === 'card_rejected' || lastKind === 'sensitive_rejected')) {
      const mdKey = createHash('sha1').update(`${key}:md`).digest('hex').slice(0, 40);
      try {
        const sent = sentMessageId(await this.reply(to, 'post', this.markdownPost(maskFeishuEmails(rendered.fallbackMarkdown)), mdKey));
        if (sent) this.rememberSentMessage(to, sent, threadId);
        record.result = 'sent';
        record.reason = null;
        return sent;
      } catch (e) {
        record.reason = (e as Error).message;
      }
    }
    return null;
  }

  /** Plain masked rich-text reply with retry (used for lightweight pre-binding hints). */
  private async replyMarkdown(to: string, body: string, key: string, threadId: string | null, title: string): Promise<string | null> {
    this.prepareReplyContext(to, threadId);
    const record = this.record(key, 'out', threadId, title, 'failed');
    const idempotency = createHash('sha1').update(key).digest('hex').slice(0, 40);
    const content = this.markdownPost(maskFeishuEmails(body));
    for (let attempt = 0; attempt < 3 && !this.stopped; attempt++) {
      try {
        const sent = sentMessageId(await this.reply(to, 'post', content, idempotency));
        if (sent) this.rememberSentMessage(to, sent, threadId);
        record.result = 'sent'; record.reason = null;
        return sent;
      } catch (e) {
        record.reason = (e as Error).message;
        if (attempt < 2) await new Promise(r => { const t = setTimeout(r, (this.options.retryMs ?? 1000) * (attempt + 1)); t.unref(); });
      }
    }
    return null;
  }

  /** Bind an automatic reply-recovery turn to the original Feishu message after daemon restart. */
  bindRecoveredTurn(turnId: string, messageId: string): void {
    if (!turnId || !messageId) return;
    this.bound.set(turnId, messageId);
  }

  /** Deliver an upstream-adopted answer directly to the original Feishu thread with idempotency. */
  async deliverRecoveredAnswer(threadId: string, messageId: string, key: string, answer: string): Promise<void> {
    if (this.stopped || !this.getSettings().enabled || !messageId || !answer.trim()) return;
    const thread = this.store.getThread(threadId);
    const title = thread?.title ?? '';
    const rendered = buildAnswerCard({
      title: title || 'LoopX',
      answer,
      outcome: 'ok',
      threadUrl: this.threadUrl(threadId, this.isOwnerDmTarget(messageId)) ?? undefined,
      agentLabel: thread?.agent,
    });
    await this.replyCard(messageId, rendered, key, threadId, title);
  }

  /** Send the owner a line, so a person can see the path works before relying on it. */
  async test(): Promise<FeishuRecord> {
    const owner = this.getSettings().owner;
    const record = this.record(randomUUID(), 'out', null, 'LoopX', 'failed', owner ? null : 'owner_missing');
    if (!owner) return record;
    try {
      await this.api('POST', '/open-apis/im/v1/messages', {
        receive_id: owner,
        msg_type: 'text',
        content: JSON.stringify({ text: '[LoopX] 飞书对话已连通。直接发消息给我即可开始一个新对话。' }),
        uuid: record.key.slice(0, 50),
      }, { receive_id_type: 'open_id' });
      record.result = 'sent';
    } catch (e) { record.reason = (e as Error).message; }
    return record;
  }

  dispose(): void {
    this.stopped = true;
    this.off();
    this.stopConsumer();
    for (const prog of this.progress.values()) this.stopProgressTimers(prog);
    this.progress.clear();
    this.setupChild?.kill('SIGTERM'); this.setupChild = null;
    this.abort.abort();
  }
}
