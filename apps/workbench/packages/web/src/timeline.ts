/**
 * Turns the daemon's event log into the items the thread view renders.
 * Pure: no React, no I/O, so it can be unit-tested directly.
 */
import type { ContextReference } from './context-references';
import { diffStats } from './diff';
import { IMAGE_FILE, relativePath } from './paths';
import type { ChildTaskReport, ChildTaskReportEntry, ChildTaskReportStatus, TurnChannel, TurnPart, VideoRef } from './api';
import { formatDate, formatList, t } from './i18n';
import { withVoiceItems, type VoiceTranscript } from './voice-timeline';

export interface StoredEvent {
  threadId: string;
  seq: number;
  turnId: string | null;
  type: string;
  ts: string;
  data: Record<string, any>;
}

export interface DetailRef { turnId: string; id: number; version: number }

/** One edited region of a file, as the agent reported it, with its line counts. */
export interface FileDiff {
  path: string;
  oldText: string | null;
  newText: string;
  added: number;
  removed: number;
}

export interface Step {
  liveVersion?: number;
  detail?: DetailRef;
  files?: Array<{ path: string; added: number; removed: number; detail: DetailRef }>;
  id: string;
  title: string;
  kind: string;
  status: string;
  input?: unknown;
  output?: string;
  diffs: FileDiff[];
  /** When the agent started and finished this call, from the event log's timestamps. */
  startedAt?: string;
  endedAt?: string;
}

export interface ImageRef {
  id: string;
  mimeType: string;
}

/** Everything a turn did to one file. */
export interface FileChange {
  details?: DetailRef[];
  path: string;
  added: number;
  removed: number;
  diffs: FileDiff[];
}

/** One task in the agent's own to-do list for a turn. */
export interface PlanEntry {
  content: string;
  /** pending | in_progress | completed */
  status: string;
}

/** How full the agent's context window is, as it last reported. */
export interface Usage {
  used: number;
  size: number;
  cost?: { amount: number; currency: string };
}

/** One model request's token accounting, as the agent reported it (the daemon's UsageSample, mirrored). */
export interface UsageSample {
  /** request: one model call; update: a native counter delta that stands for the latest call;
   *  session: a session-cumulative total projected from OAR (not one request). */
  scope: 'request' | 'update' | 'session';
  model?: string;
  input?: number;
  output?: number;
  total?: number;
  cacheRead?: number;
  cacheWrite?: number;
  reasoning?: number;
}

export interface ApprovalOption {
  optionId: string;
  name: string;
  kind: string;
}

/** One stretch of the agent's thinking, between two things it did or said. */
export interface Thought {
  updates?: Array<{ seq: number; text: string }>;
  detail?: DetailRef;
  key: string;
  text: string;
  startedAt: string;
  endedAt: string;
}

/** What a turn's work is made of, in the order it happened. */
export type WorkEntry =
  | { kind: 'thought'; thought: Thought }
  | { kind: 'step'; step: Step }
  | { kind: 'compaction'; key: string; id: string; status: string; automatic?: boolean }
  /** Something the agent said on the way, before going on to do more. */
  | { kind: 'note'; key: string; text: string };

/** A turn another agent of the team started: who sent it and what it is, apart from its text. */
export interface CoordinationNote {
  /** The sender's name in the team; empty when the turn does not say. */
  from: string;
  kind: 'result' | 'task';
  failed: boolean;
}

/**
 * Splits what the daemon shows for a delivered message ("来自 NAME 的结果", a blank line, then the
 * text) into who and what. Text in any other shape is kept whole.
 */
export function coordinationNote(shown: string): { note: CoordinationNote; text: string } {
  const m = /^来自 (.+?) 的(结果|任务)(?:\n\n([\s\S]*))?$/.exec(shown);
  if (!m) return { note: { from: '', kind: 'result', failed: false }, text: shown };
  const kind = m[2] === '结果' ? 'result' : 'task';
  // Only a result opens with how the turn went; a task's first line is the sender's own words.
  const state = kind === 'result' ? /^状态：(失败|本轮已返回，仍需验收)(?:\n|$)/.exec(m[3] ?? '') : null;
  return { note: { from: m[1], kind, failed: state?.[1] === '失败' }, text: (m[3] ?? '').slice(state?.[0].length ?? 0).trim() };
}

/** The opening of a delivered message as plain words, for the folded card: Markdown marks taken off. */
export function deliveredPreview(text: string): string {
  return text
    .split('\n')
    .map((line) => line.replace(/^\s*(#{1,6}|[-*+>]|\d+\.)\s+/, '').replace(/[*_`]/g, '').trim())
    // The report's own bookkeeping — tables, rules, the [进度] line — is not its words.
    .filter((line) => line && !line.startsWith('|') && !/^[-=]+$/.test(line) && !line.startsWith('[进度]'))
    .slice(0, 3)
    .join(' ')
    .slice(0, 200);
}

/** The state a member ends its report with, in the team protocol the last line carries. */
export type DeliveredState = 'progress' | 'review' | 'need' | 'failed' | null;

/**
 * The `[进度] 进行中|待验收|需要你：…` line the team's report protocol puts at the very end. Only
 * the last line that says anything counts, so words quoted in the middle of a report stay words.
 */
export function progressState(text: string): Exclude<DeliveredState, 'failed'> {
  const lines = text.split('\n');
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i].trim();
    if (!line) continue;
    const m = /^\[进度\]\s*(进行中|待验收|需要你)(?:\s*[：:]|$)/.exec(line);
    return m ? (m[1] === '进行中' ? 'progress' : m[1] === '待验收' ? 'review' : 'need') : null;
  }
  return null;
}

/** A line of Markdown as the plain words it says: links keep their text, marks and quotes go. */
const plainWords = (line: string) => line
  .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
  .replace(/^\s*(#{1,6}|[-*+>]|\d+\.)\s+/, '')
  .replace(/[*_`]/g, '')
  .trim();

/**
 * What a delivered message opens with, as one plain line for the row it folds into: the first
 * sentence of its body, the report protocol's `[进度]` line left out. Empty when nothing says.
 */
export function firstSentence(text: string): string {
  const lines = text.split('\n').map(plainWords);
  const usable = lines.filter((line) => line && !line.startsWith('|') && !/^[-=]+$/.test(line) && !line.startsWith('[进度]'));
  if (!usable.length) return '';
  let out = '';
  // A sentence that hands over with a colon is not done saying what it means: the next line's
  // opening is spliced on, list marks and all the rest already gone, until one of them lands.
  for (const line of usable) {
    const cut = line.search(/[。！？]/);
    const piece = cut >= 0 ? line.slice(0, cut + 1) : line;
    out = out ? `${out} ${piece}` : piece;
    if (!/[：:]$/.test(out)) break;
  }
  return out.slice(0, 200);
}

/**
 * The body without the report protocol's `[进度]` line: the row's dot and word already say what it
 * said, so the person reading the message itself does not read the bookkeeping twice.
 */
export function withoutProgress(text: string): string {
  return text
    .split('\n')
    .filter((line) => !/^\s*[*_`>-]*\s*\[进度\]\s*(进行中|待验收|需要你)(?:\s*[：:\-—]|$)/.test(line))
    .join('\n')
    .trim();
}

export type { ChildTaskReport, ChildTaskReportEntry, ChildTaskReportStatus, TurnChannel, TurnPart };

/** Exact sentinel the Main Conversation agent outputs to silently digest a routine child-task report. */
export const CHILD_TASK_REPORT_SILENT_SENTINEL = 'NO_REPLY';

export function isExactChildTaskSilentReply(text: string): boolean {
  return text.trim() === CHILD_TASK_REPORT_SILENT_SENTINEL;
}

/**
 * True while streamed text on a typed child-task-report turn could still turn out to be exact `NO_REPLY`.
 * Prevents the UI from briefly flashing `N` / `NO` / `NO_REPLY` before hiding a silent turn.
 */
export function isPendingChildTaskSilentPrefix(text: string): boolean {
  const trimmedStart = text.trimStart();
  if (trimmedStart.length === 0) return true;
  if (trimmedStart.length <= CHILD_TASK_REPORT_SILENT_SENTINEL.length) {
    return CHILD_TASK_REPORT_SILENT_SENTINEL.startsWith(trimmedStart);
  }
  return trimmedStart.trimEnd() === CHILD_TASK_REPORT_SILENT_SENTINEL;
}

function normalizeChildTaskReportStatus(raw: unknown): ChildTaskReportStatus {
  if (raw === 'completed' || raw === 'idle' || raw === 'failed' || raw === 'needs_user') return raw;
  return 'idle';
}

export function parseChildTaskReport(raw: unknown): ChildTaskReport | null {
  if (!raw || typeof raw !== 'object') return null;
  const record = raw as Record<string, unknown>;
  const rawItems = Array.isArray(record.items) ? record.items : [];
  const items: ChildTaskReportEntry[] = [];
  for (const entry of rawItems) {
    if (!entry || typeof entry !== 'object') continue;
    const item = entry as Record<string, unknown>;
    const taskId = typeof item.taskId === 'string' && item.taskId.trim() ? item.taskId.trim() : '';
    const title = typeof item.title === 'string' && item.title.trim() ? item.title.trim() : taskId;
    if (!title) continue;
    items.push({
      taskId: taskId || title,
      title,
      status: normalizeChildTaskReportStatus(item.status),
      ...(typeof item.reason === 'string' && item.reason ? { reason: item.reason } : {}),
      ...(typeof item.threadId === 'string' && item.threadId ? { threadId: item.threadId } : {}),
    });
  }
  const count = typeof record.count === 'number' && Number.isFinite(record.count) && record.count >= 0
    ? Math.max(Math.trunc(record.count), items.length)
    : items.length;
  if (count === 0 && items.length === 0) return null;
  return { count, items };
}

const LEGACY_CHILD_TASK_REPORT_ENVELOPE_RE =
  /<loopx-context\s+kind=["']child-task-report["']\s*>([\s\S]*?)<\/loopx-context>/i;

/**
 * Reconstruct typed `ChildTaskReport` metadata for legacy daemon-originated child-task-report turns
 * persisted before `ev.data.childTaskReport` was introduced. Strictly requires `userOrigin === 'hub'`
 * and `hiddenPrompt === true` plus the exact `<loopx-context kind="child-task-report">` protocol
 * envelope so ordinary human messages are never misclassified.
 */
export function parseLegacyChildTaskReport(data: Record<string, any> | null | undefined): ChildTaskReport | null {
  if (!data || data.userOrigin !== 'hub' || data.hiddenPrompt !== true || typeof data.text !== 'string') {
    return null;
  }
  const match = LEGACY_CHILD_TASK_REPORT_ENVELOPE_RE.exec(data.text);
  if (!match) return null;

  const body = match[1] ?? '';
  const blocks = body.split(/\r?\n(?=\[\d+\]\s+)/).slice(1);
  const items: ChildTaskReportEntry[] = [];
  for (let i = 0; i < blocks.length; i += 1) {
    const block = blocks[i]!;
    const headingTitle = /^\[\d+\][^「\r\n]*「([^」\r\n]+)」/.exec(block)?.[1]?.trim() ?? '';
    const taskId = /^- taskId:\s*(.+)$/m.exec(block)?.[1]?.trim() ?? '';
    const title = /^- title:\s*(.+)$/m.exec(block)?.[1]?.trim() || headingTitle || taskId;
    const rawStatus = /^- status:\s*([a-z_]+)/m.exec(block)?.[1]?.trim() ?? 'idle';
    const threadId = /^- threadId:\s*(.+)$/m.exec(block)?.[1]?.trim() || '';
    if (!title) continue;
    items.push({
      taskId: taskId || `legacy-child-report-${i + 1}`,
      title,
      status: normalizeChildTaskReportStatus(rawStatus),
      ...(threadId ? { threadId } : {}),
    });
  }
  if (items.length > 0) {
    return { count: items.length, items };
  }

  return { count: 1, items: [] };
}

export function childTaskReportStatusLabel(status: ChildTaskReportStatus): string {
  switch (status) {
    case 'completed': return t('view.childTaskReportStatus.completed');
    case 'failed': return t('view.childTaskReportStatus.failed');
    case 'needs_user': return t('view.childTaskReportStatus.needs_user');
    default: return t('view.childTaskReportStatus.idle');
  }
}

export function childTaskReportSummary(report: ChildTaskReport): string {
  const { items, count } = report;
  if (items.length === 1) {
    const only = items[0]!;
    return `${t('view.childTaskReportTag')} · ${only.title} · ${childTaskReportStatusLabel(only.status)}`;
  }
  if (items.length > 1) {
    const shown = items.slice(0, 2).map((entry) => entry.title).join(t('view.childTaskReportSep'));
    const extra = items.length > 2 ? ` ${t('view.childTaskReportMore', items.length - 2)}` : '';
    return `${t('view.childTaskReportMulti', count)} · ${shown}${extra}`;
  }
  return count > 1 ? t('view.childTaskReportMulti', count) : t('view.childTaskReportTag');
}

function turnPart(raw: unknown): TurnPart | null {
  if (!raw || typeof raw !== 'object') return null;
  const { kind, text, count } = raw as Record<string, unknown>;
  if (kind === 'person') return typeof text === 'string' ? { kind, text } : null;
  if (kind === 'lark' || kind === 'worker' || kind === 'meeting-prep') return { kind, count: typeof count === 'number' && Number.isFinite(count) ? count : 0 };
  return null;
}

export function turnChannel(raw: unknown): TurnChannel | null {
  if (!raw || typeof raw !== 'object') return null;
  const { kind, count, parts: rawParts } = raw as Record<string, unknown>;
  if (typeof kind !== 'string' || !kind) return null;
  const parts = Array.isArray(rawParts) ? rawParts.map(turnPart).filter((part): part is TurnPart => part !== null) : [];
  // A batch that cannot say what it holds is shown as a plain message, so a person's words never turn into a quiet line.
  if (kind === 'mixed' && !parts.length) return null;
  return { kind, count: typeof count === 'number' && Number.isFinite(count) ? count : 0, ...(parts.length ? { parts } : {}) };
}

/** The quiet line for what a channel brought; null for a channel this client has no words for. */
export function channelLabel(kind: string, count: number): string | null {
  if (kind === 'lark') return t('view.channelLark', count);
  if (kind === 'worker') return t('view.channelWorker', count);
  if (kind === 'meeting-prep') return t('view.channelMeetingPrep', count);
  return null;
}

/** What a channel turn shows, in order: a person's words stay words, the rest are quiet lines. */
export function channelRows(channel: TurnChannel, text: string): Array<{ kind: 'person' | 'note'; text: string }> {
  if (channel.parts) return channel.parts.map(part => part.kind === 'person' ? { kind: 'person', text: part.text } : { kind: 'note', text: channelLabel(part.kind, part.count) ?? '' });
  return [{ kind: 'note', text: channelLabel(channel.kind, channel.count) ?? text }];
}

export type Item =
  | { kind: 'handover-summary'; key: string; turnId: string; target: string; done: boolean; version: number }
  | { kind: 'notice'; key: string; turnId: string; text: string; confirmation: boolean;
      /** A Goal permission auto-refusal: the timeline says what was blocked and how to allow it. */
      readonlyRefusal?: boolean; permission?: string }
  | { kind: 'model-switch'; key: string; turnId: string; model: string; previous: string; reason: string }
  | { kind: 'quota-resume'; key: string; turnId: string | null; resetsAt?: string }
  | { kind: 'turn-retry'; key: string; turnId: string | null; attempt: number; max: number }
  | { kind: 'proposal'; key: string; turnId: string; id: string; text: string; done: boolean }
  /**
   * A question or plan approval the agent asked. `ended` on a cancelled answer means the turn ran
   * out under it (stopped, failed), not that the user chose to leave it unanswered.
   */
  | { kind: 'input'; key: string; turnId: string; inputId: string; title: string; inputKind?: string; plan?: string; questions: import('./api').UserQuestion[]; answer: import('./api').UserInputAnswer | { cancelled: true; ended: true } | null; auto?: boolean }
  | { kind: 'voice-recap'; key: string; turnId: null; sessionId: string; seconds: number; count: number }
  | { kind: 'user'; steered?: boolean; voice?: boolean; background?: boolean; streaming?: boolean; optimistic?: boolean; handoverCollapsed?: boolean; workMode?: string; key: string; turnId: string; text: string; images: ImageRef[]; videos?: VideoRef[]; fromTerminal?: boolean; scheduled?: boolean; coordination?: CoordinationNote; channel?: TurnChannel; childTaskReport?: ChildTaskReport; at?: string }
  /** The turn's answer: the text after everything the agent did. */
  | { kind: 'assistant'; key: string; turnId: string; text: string; done: boolean }
  /**
   * Everything a turn did on the way to its answer, as one block: thinking, tool calls and the
   * remarks in between, in order. Open while the turn runs, folded to one line once it is done.
   */
  | {
      kind: 'work';
      deferred?: DetailRef;
      liveEvents?: StoredEvent[];
      count?: number;
      files?: Array<{ path: string; added: number; removed: number; detail: DetailRef }>;
      key: string;
      turnId: string;
      entries: WorkEntry[];
      /** The tool calls among the entries, for counting and for the files they changed. */
      steps: Step[];
      /** From the turn's start to its end; until it ends, to the last thing that happened. */
      startedAt: string;
      endedAt: string | null;
      replyAt?: string;
      /** Precomputed local image paths observed in this work block (for collapsed history folds). */
      images?: string[];
      done: boolean;
      /** False for turns imported from the agent's history: their events were all written at once. */
      timed: boolean;
      /** The user stopped the turn: it reads "You stopped after Ns", like Codex. */
      stopped?: boolean;
    }
  /** A turn the user stopped before it did anything worth a work block. */
  | { kind: 'stopped'; key: string; turnId: string; startedAt: string; endedAt: string; timed: boolean }
  /** Only shown until the active turn produces its first visible output. */
  | { kind: 'waiting'; key: string; turnId: string; startedAt: string; phase: 'preparing' | 'response' }
  | {
      kind: 'approval';
      key: string;
      turnId: string;
      approvalId: string;
      title: string;
      options: ApprovalOption[];
      decision: { optionId: string } | { cancelled: true } | null;
      /** What is about to be written, when the agent says. */
      diffs: FileDiff[];
      /** The shell command about to run, when the request is for one. */
      command: string | null;
    }
  /** The agent's task list for a turn. Later updates replace the entries in place. */
  | { kind: 'plan'; key: string; turnId: string; entries: PlanEntry[]; done: boolean }
  /** Files a turn changed, shown once after everything else in the turn. */
  | { kind: 'changes'; key: string; turnId: string; files: FileChange[]; added: number; removed: number }
  /** The row under a finished answer. `text` is what "copy" copies; `at` is when the turn ended, where the hub saw it end. */
  | { kind: 'actions'; key: string; turnId: string; text: string; at?: string }
  /** `planExhausted`: the agent's account ran out of usage, so another agent can be asked to take over. */
  | { kind: 'error'; key: string; turnId: string | null; message: string; summary?: string; planExhausted?: boolean; /** Raw provider text, rendered only when details are opened. */ detail?: string }
  /** Where a fork begins: above it is the conversation it was copied from, below it its own. `branch` when it got a worktree. */
  | { kind: 'fork'; key: string; turnId: null; branch?: string };

/**
 * What to show for a failed turn. Failures the daemon marks with a code get an explanation and a
 * way out; anything else is shown as the agent reported it.
 */
export function errorText(data: Record<string, any>): string {
  if (data.code === 'interrupted') return t('timeline.error.interrupted');
  if (data.code === 'plan_exhausted') return t('timeline.error.planExhausted', String(data.message ?? '').replace(/^Internal error:\s*/, ''));
  if (data.code === 'permission_refused') {
    return t('timeline.error.permissionRefused', Array.isArray(data.refused) && data.refused.length ? formatList(data.refused.map(String)) : '');
  }
  return String(data.message ?? 'error');
}

/** Presentation only: provider-neutral hints never decide whether a turn should be retried. */
export function errorSummary(data: Record<string, any>): string {
  if (data.code === 'plan_exhausted') return t('timeline.error.planExhaustedTitle');
  if (data.code === 'permission_refused') return t('timeline.error.permissionTitle');
  if (data.code === 'interrupted') return t('timeline.error.interruptedTitle');
  const text = String(data.message ?? '');
  // Require a status label or a leading status, rather than mistaking a path or model number for HTTP.
  const status = text.match(/\b(?:http|status|code|error)(?:\s+code)?["':=\s(]*([45]\d{2})\b/i)?.[1]
    ?? text.match(/^\s*([45]\d{2})\b/)?.[1];
  let summary = t('timeline.error.failedTitle');
  if (!/\b(?:disk|storage)\b/i.test(text) && /insufficient_quota|quota (?:exceeded|exhausted)|exhausted your quota|usage limit|insufficient (?:credits|balance)|credit balance.*too low/i.test(text)) summary = t('timeline.error.planExhaustedTitle');
  else if (status === '401' || status === '403' || /unauthorized|invalid[_ ]api[_ ]key|authentication[_ ](?:error|failed)/i.test(text)) summary = t('timeline.error.authTitle');
  else if (/context_length_exceeded|maximum context length|context (?:window|length).*(?:exceed|limit)/i.test(text)) summary = t('timeline.error.contextTitle');
  else if (status === '429' || /rate[_ -]?limit|too many requests/i.test(text)) summary = t('timeline.error.rateTitle');
  else if (status === '503' || status === '529' || /no capacity|overloaded|service unavailable/i.test(text)) summary = t('timeline.error.busyTitle');
  else if (status?.startsWith('5')) summary = t('timeline.error.serviceTitle');
  else if (/timed? ?out|timeout|ECONNRESET|ECONNREFUSED|fetch failed|socket hang up|connection (?:reset|lost)|network error/i.test(text)) summary = t('timeline.error.connectionTitle');
  return status ? t('timeline.error.withStatus', summary, status) : summary;
}

export interface Timeline {
  items: Item[];
  lastSeq: number;
  /** A turn has started and not yet finished (turn.done or turn.error). */
  running: boolean;
  /** An approval is waiting for the user. */
  awaitingApproval: boolean;
  /** The latest context usage the agent reported, if it reports any. */
  usage: Usage | null;
  /** The latest per-request token sample the agent reported, if it reports any. */
  lastSample: UsageSample | null;
}

/**
 * Text a user picked out of a message, quoted into the text they send. The quote rides along as
 * ordinary Markdown block-quote lines, so the agent, the terminal and every copy of the thread
 * see the same thing with no storage of our own.
 */
export function withQuote(quote: string, body: string): string {
  const quoted = quote
    .trim()
    .split('\n')
    .map((line) => `> ${line}`.trimEnd())
    .join('\n');
  const rest = body.trim();
  return rest ? `${quoted}\n\n${rest}` : quoted;
}

/** An image quoted out of the conversation to refer to in the next message. */
export type NoteImage =
  | { kind: 'file'; path: string }
  | { kind: 'attachment'; id: string }
  | { kind: 'url'; url: string };

const ATTACHMENT_IMAGE = /^attachment:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i;

export function formatNoteImage(image: NoteImage): string {
  return image.kind === 'attachment' ? `attachment:${image.id}` : image.kind === 'url' ? image.url : image.path;
}

export function parseNoteImage(raw: string): NoteImage | undefined {
  const value = raw.trim();
  if (!value) return undefined;
  const att = ATTACHMENT_IMAGE.exec(value);
  if (att) return { kind: 'attachment', id: att[1] };
  if (/^https?:\/\//i.test(value)) return { kind: 'url', url: value };
  return { kind: 'file', path: value };
}

export function noteImageKey(image: NoteImage): string {
  return `${image.kind}:${formatNoteImage(image)}`;
}

export function noteImageLabel(image: NoteImage, fallback = 'image'): string {
  if (image.kind === 'attachment') return fallback;
  if (image.kind === 'url') {
    try {
      const last = new URL(image.url).pathname.split('/').filter(Boolean).pop();
      return last ? decodeURIComponent(last) : fallback;
    } catch {
      return fallback;
    }
  }
  return image.path.split(/[\\/]/).pop()?.trim() || fallback;
}

/** A passage or image picked out of the conversation to talk about, with what the user says about it. */
export interface Note {
  quote: string;
  /** Optional: a passage or image can go along on its own. */
  comment: string;
  /** The thread-relative path the passage was picked out of, when it is a file's text. Parsed by
   * the agent as the 文件： line, so the note can be found in the file without line numbers. */
  file?: string;
  /** An image quoted out of the conversation, serialised as the 图片： line. */
  image?: NoteImage;
  /** 1-based indices into the message's attached images bound to this note, serialised as 附图：图片 X. */
  attachedImages?: number[];
  /** The earlier conversation of a handover chain the passage was picked out of. The agent cannot
   * see that one, so the note says where to read it; the person sees the note as any other. */
  source?: NoteSource;
  /** The visible note owns this permission; it is not kept as an unrelated hidden attachment. */
  reference?: ContextReference;
}

/** Where a passage came from: the earlier part of a handover chain, or (`elsewhere`) another thread. */
export interface NoteSource { threadId: string; turnId: string; elsewhere?: boolean }

const NOTE_HEAD = /^\[注释 (\d+)\]$/;
const NOTE_FILE = '文件：';
const NOTE_IMAGE = '图片：';
const NOTE_ATTACHED = '附图：';
const NOTE_ATTACHED_ITEM = /^图片\s*([1-9]\d*)$/;
const MAX_ATTACHED_IMAGE_INDEX = 9999;
const NOTE_COMMENT = '评论：';
const NOTE_ELSEWHERE = '另一个会话';
const NOTE_SOURCE_LINE = /^来源：(交接前的会话|另一个会话)，原文和上下文用 (?:loopx-context|loochat|calli) history (\S+) --turn (\S+) 读$/;
const sourceLine = (source: NoteSource) => `来源：${source.elsewhere ? NOTE_ELSEWHERE : '交接前的会话'}，原文和上下文用 loopx-context history ${source.threadId} --turn ${source.turnId} 读`;

function normalizeAttachedImages(indices?: readonly number[]): number[] | undefined {
  if (!indices?.length) return undefined;
  const unique = [...new Set(indices.filter((n) => Number.isSafeInteger(n) && n >= 1 && n <= MAX_ATTACHED_IMAGE_INDEX))].sort((a, b) => a - b);
  return unique.length ? unique : undefined;
}

export function formatNoteAttachedImages(indices: readonly number[]): string {
  return indices.map((n) => `图片 ${n}`).join('、');
}

export function parseNoteAttachedImages(raw: string): number[] | undefined {
  const parts = raw.split(/[、,，]/).map((part) => part.trim());
  if (!parts.length || parts.some((part) => !part)) return undefined;
  const indices: number[] = [];
  const seen = new Set<number>();
  for (const part of parts) {
    const match = NOTE_ATTACHED_ITEM.exec(part);
    if (!match) return undefined;
    const value = Number(match[1]);
    if (!Number.isSafeInteger(value) || value < 1 || value > MAX_ATTACHED_IMAGE_INDEX || seen.has(value)) {
      return undefined;
    }
    seen.add(value);
    indices.push(value);
  }
  return indices.sort((a, b) => a - b);
}

/**
 * A message with numbered notes in front, in plain text any agent reads and can refer back to
 * ("注释 2"):
 *
 *   [注释 1]
 *   文件：writing/题目.md
 *   图片：docs/metrics/overview-q4.png
 *   附图：图片 1、图片 2
 *   来源：交接前的会话，原文和上下文用 loopx-context history THREAD --turn TURN 读
 *   > the passage
 *   评论：what the user says about it
 *
 *   the message itself
 */
export function withNotes(notes: Note[], body: string): string {
  const blocks = notes.map((note, i) => {
    const trimmed = note.quote.trim();
    const quoted = trimmed
      ? trimmed
          .split('\n')
          .map((line) => `> ${line}`.trimEnd())
          .join('\n')
      : '';
    const comment = note.comment.trim().replace(/\s*\n\s*/g, ' ');
    const attachedImages = normalizeAttachedImages(note.attachedImages);
    return [
      `[注释 ${i + 1}]`,
      ...(note.file ? [NOTE_FILE + note.file] : []),
      ...(note.image ? [NOTE_IMAGE + formatNoteImage(note.image)] : []),
      ...(attachedImages ? [NOTE_ATTACHED + formatNoteAttachedImages(attachedImages)] : []),
      ...(note.source ? [sourceLine(note.source)] : []),
      ...(quoted ? [quoted] : []),
      ...(comment ? [NOTE_COMMENT + comment] : []),
    ].join('\n');
  });
  const rest = body.trim();
  return [...blocks, ...(rest ? [rest] : [])].join('\n\n');
}

/** The notes at the start of a sent message, split back out to draw as a chip above the bubble. */
export function splitNotes(text: string): { notes: Note[]; body: string } {
  const lines = text.split('\n');
  const notes: Note[] = [];
  let i = 0;
  let end = 0;
  while (i < lines.length) {
    while (i < lines.length && !lines[i].trim()) i += 1;
    if (i >= lines.length || !NOTE_HEAD.test(lines[i].trim())) break;
    i += 1;
    let file: string | undefined;
    if (i < lines.length && lines[i].startsWith(NOTE_FILE)) file = lines[i++].slice(NOTE_FILE.length).trim() || undefined;
    let image: NoteImage | undefined;
    if (i < lines.length && lines[i].startsWith(NOTE_IMAGE)) image = parseNoteImage(lines[i++].slice(NOTE_IMAGE.length));
    let attachedImages: number[] | undefined;
    if (i < lines.length && lines[i].startsWith(NOTE_ATTACHED)) attachedImages = parseNoteAttachedImages(lines[i++].slice(NOTE_ATTACHED.length));
    const found = i < lines.length ? NOTE_SOURCE_LINE.exec(lines[i]) : null;
    if (found) i += 1;
    const quoted: string[] = [];
    while (i < lines.length && lines[i].startsWith('>')) quoted.push(lines[i++].replace(/^>\s?/, ''));
    let comment = '';
    if (i < lines.length && lines[i].startsWith(NOTE_COMMENT)) comment = lines[i++].slice(NOTE_COMMENT.length).trim();
    notes.push({ quote: quoted.join('\n').trim(), comment, ...(file ? { file } : {}), ...(image ? { image } : {}), ...(attachedImages ? { attachedImages } : {}), ...(found ? { source: { threadId: found[2], turnId: found[3], ...(found[1] === NOTE_ELSEWHERE ? { elsewhere: true } : {}) } } : {}) });
    end = i;
  }
  if (notes.length === 0) return { notes, body: text };
  return { notes, body: lines.slice(end).join('\n').replace(/^\n+/, '') };
}

/** The leading block-quote lines of a sent message, split back out to draw above the bubble. */
export function splitUserQuote(text: string): { quote: string | null; body: string } {
  const lines = text.split('\n');
  let end = 0;
  while (end < lines.length && lines[end].startsWith('>')) end += 1;
  if (end === 0) return { quote: null, body: text };
  const quote = lines
    .slice(0, end)
    .map((line) => line.replace(/^>\s?/, ''))
    .join('\n')
    .trim();
  const body = lines.slice(end).join('\n').replace(/^\n+/, '');
  return { quote: quote || null, body };
}

// The timeline is rebuilt on every new event. Line counts are the costly part, and the raw
// diff objects in the event log never change, so each one is measured only once.
const diffCache = new WeakMap<object, FileDiff>();

export function diffsOf(content: unknown): FileDiff[] {
  if (!Array.isArray(content)) return [];
  const out: FileDiff[] = [];
  for (const part of content) {
    if (!part || typeof part !== 'object' || (part as any).type !== 'diff') continue;
    let diff = diffCache.get(part);
    if (!diff) {
      const raw = part as { path?: unknown; oldText?: unknown; newText?: unknown };
      const oldText = typeof raw.oldText === 'string' ? raw.oldText : null;
      const newText = typeof raw.newText === 'string' ? raw.newText : '';
      diff = { path: String(raw.path ?? ''), oldText, newText, ...diffStats(oldText, newText) };
      diffCache.set(part, diff);
    }
    out.push(diff);
  }
  return out;
}

/** The readable text in a tool's content, leaving out diffs (those are shown as diffs). */
function textOfContent(content: unknown): string {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content
    .map((part: any) => {
      if (part?.type === 'diff') return '';
      if (part?.type === 'content' && part.content?.type === 'text') return String(part.content.text);
      if (part?.type === 'text' && typeof part.text === 'string') return part.text;
      return '';
    })
    .filter(Boolean)
    .join('\n');
}

function outputText(output: unknown): string {
  if (output === undefined || output === null || output === '') return '';
  return typeof output === 'string' ? output : JSON.stringify(output, null, 2);
}

function applyToolData(step: Step, data: Record<string, any>): void {
  if (data.detail) step.detail = data.detail;
  if (data.files) step.files = data.files;
  if (data.status) step.status = String(data.status);
  if (data.title) step.title = String(data.title);
  // A call that surfaced while its input still streamed is named by a later event.
  if (data.kind) step.kind = String(data.kind);
  if (data.input && typeof data.input === 'object' && Object.keys(data.input).length) step.input = data.input;
  const diffs = diffsOf(data.content);
  if (diffs.length) { step.diffs = diffs; step.files = undefined; }
  const text = outputText(data.output) || textOfContent(data.content);
  if (text) step.output = text;
}

export function buildTimeline(events: StoredEvent[], speech: readonly VoiceTranscript[] = []): Timeline {
  const items: Item[] = [];
  // Finished turns, with the time each ended. Turns the hub only copied in (imported history,
  // turns synced from the terminal) ended at some earlier time it never saw: those have none.
  const finished = new Map<string, string | undefined>();
  // Turns the user stopped. What they said so far stays on screen, but there is no answer to copy
  // or fork from: the agent may not have kept the turn at all.
  const stopped = new Set<string>();
  const imported = new Set<string>();
  const childReportTurns = new Set<string>();
  const silentTurns = new Set<string>();
  let lastSeq = 0;
  let running = false;
  let usage: Usage | null = null;
  let lastSample: UsageSample | null = null;
  let lastReplyAt: string | undefined;
  let waiting: Extract<Item, { kind: 'waiting' }> | null = null;

  type Work = Extract<Item, { kind: 'work' }>;
  type Answer = Extract<Item, { kind: 'assistant' }>;
  type Plan = Extract<Item, { kind: 'plan' }>;

  // The turn that has started and not ended yet, with the items of it that are still being written.
  const open: { turn: string | null; startedAt: string; work: Work | null; answer: Answer | null; plan: Plan | null } = {
    turn: null,
    startedAt: '',
    work: null,
    answer: null,
    plan: null,
  };

  /**
   * The work block of the open turn, made on first use. Text the agent has said so far turns out
   * to have been a remark on the way, not the answer, so it moves into the block as a note: the
   * block reads top-down in the order things happened, and the answer is what comes after it all.
   */
  const workBlock = (key: string, ts: string): Work => {
    const turnId = open.turn ?? '';
    const { answer } = open;
    if (!open.work) {
      open.work = { kind: 'work', key, turnId, entries: [], steps: [], startedAt: open.startedAt || ts, endedAt: null, done: false, timed: !imported.has(turnId) };
      // Before the remark if there is one, so the note keeps its place on screen.
      const at = answer ? items.indexOf(answer) : -1;
      if (at >= 0) items.splice(at, 0, open.work);
      else items.push(open.work);
    }
    if (answer) {
      if (answer.text.trim()) open.work.entries.push({ kind: 'note', key: answer.key, text: answer.text });
      items.splice(items.indexOf(answer), 1);
      open.answer = null;
    }
    open.work.endedAt = ts;
    return open.work;
  };

  /** Ends the open turn's items. A turn that ended gets its duration; one that was cut off keeps its last sign of life. */
  const closeTurn = (endedAt?: string, keepNotes = false) => {
    const { answer, plan } = open;
    // A card that asked the user something ended the block above it, so a turn can hold several
    // work blocks. All of them are finished here; only the last can hand its closing remark over
    // as the answer. Blocks with no turn at all came from events that arrived after their turn
    // had already ended (two daemons once wrote overlapping): they are closed too, or they would
    // read as working forever.
    const works = items.filter((it): it is Work => it.kind === 'work' && (it.turnId === open.turn || (open.turn === null && it.turnId === '' && !it.done)));
    for (const work of works) {
      work.done = true;
      for (const entry of work.entries) {
        if (entry.kind === 'compaction' && entry.status === 'in_progress') entry.status = 'interrupted';
      }
      if (endedAt) work.endedAt = endedAt;
    }
    const last = works.at(-1);
    if (last && !answer && !last.stopped && !keepNotes) {
      // A turn whose last act was a tool call still said something: its last remark is the answer.
      const noteAt = last.entries.map((e) => e.kind).lastIndexOf('note');
      if (noteAt >= 0) {
        const [note] = last.entries.splice(noteAt, 1);
        if (note.kind === 'note') items.splice(items.indexOf(last) + 1, 0, { kind: 'assistant', key: note.key, turnId: last.turnId, text: note.text, done: true });
      }
    }
    for (const item of items) if (item.turnId === open.turn) {
      if (item.kind === 'proposal') item.done = true;
      if (item.kind === 'input' && !item.answer) item.answer = { cancelled: true, ended: true };
    }
    if (answer) answer.done = true;
    if (plan) plan.done = true;
    open.turn = null;
    open.work = null;
    open.answer = null;
    open.plan = null;
    // Not the last turn's start: a block made by events that arrive later must not inherit it,
    // or its timer would count from a turn that is already over.
    open.startedAt = '';
  };

  for (const ev of events) {
    lastSeq = Math.max(lastSeq, ev.seq);
    const key = `e${ev.seq}`;
    const turn = ev.turnId ?? '';
    if (ev.type === 'turn.error') {
      const summary = items.find(i => i.kind === 'handover-summary' && i.turnId === turn);
      if (summary?.kind === 'handover-summary') { summary.done = true; summary.version = ev.seq; }
    }
    if (ev.type === 'history.handover') {
      closeTurn();
      const existing = items.find(i => i.kind === 'handover-summary' && i.turnId === turn);
      const marker: Item = { kind: 'handover-summary', key: `handover-${turn}`, turnId: turn, target: String(ev.data.target), done: Boolean(ev.data.done), version: Number(ev.data.version) };
      if (existing) Object.assign(existing, marker); else items.push(marker);
      running = !marker.done;
      continue;
    }
    if (ev.type === 'agent.notice') {
      items.push({ kind: 'notice', key, turnId: turn, text: String(ev.data.text ?? ''), confirmation: Boolean(ev.data.confirmation),
        ...(ev.data.readonlyRefusal === true ? { readonlyRefusal: true, ...(typeof ev.data.permission === 'string' ? { permission: ev.data.permission } : {}) } : {}) });
      continue;
    }
    if (ev.type === 'handover.model') { items.push({ kind: 'model-switch', key, turnId: turn, model: String(ev.data.model ?? ''), previous: String(ev.data.previous ?? ''), reason: String(ev.data.reason ?? 'near') }); continue; }
    if (ev.type === 'handover.resume') { items.push({ kind: 'quota-resume', key, turnId: turn, ...(ev.data.resetsAt ? { resetsAt: String(ev.data.resetsAt) } : {}) }); continue; }
    if (ev.type === 'turn.retry') { items.push({ kind: 'turn-retry', key, turnId: turn, attempt: Number(ev.data.attempt ?? 1) || 1, max: Number(ev.data.max ?? 1) || 1 }); continue; }
    // Keep complete events received after a historical snapshot. They also hydrate deferred
    // entries when expanded, including updates for tools whose starts predate this connection.
    if (ev.type === 'tool.update' || ev.type === 'tool.end') {
      for (const item of items) if (item.kind === 'work' && item.turnId === turn && item.deferred && ev.seq > item.deferred.version) {
        (item.liveEvents ??= []).push(ev);
      }
    } else if (open.work?.deferred && ev.seq > open.work.deferred.version
      && ['tool.start', 'reasoning.delta', 'message.delta', 'message.replace', 'context.compaction', 'turn.done', 'turn.error'].includes(ev.type)) {
      (open.work.liveEvents ??= []).push(ev);
    }

    switch (ev.type) {
      case 'turn.steered': {
        if (open.turn === turn) {
          if (open.answer) open.answer.done = true;
          open.answer = null;
          open.work = null;
        }
        items.push({ kind: 'user', key, turnId: turn, text: String(ev.data.text ?? ''), images: Array.isArray(ev.data.images) ? ev.data.images : [], at: ev.ts, steered: true });
        break;
      }
      case 'turn.started': {
        // A turn the agent started itself begins with its own output, so there is nothing to wait for.
        waiting = ev.data.imported || ev.data.fromTerminal || ev.data.source === 'background' ? null : {
          kind: 'waiting', key: `${key}-waiting`, turnId: turn, startedAt: ev.ts, phase: 'preparing',
        };
        // A turn that never got its ending (the daemon died under it) ends where the next begins,
        // or it would read as working for the rest of the thread. So does a block left by events
        // that arrived after their turn's ending with no turn open.
        if (open.turn !== null || open.work !== null) closeTurn();
        open.turn = turn;
        open.startedAt = ev.ts;
        running = true;
        if (ev.data.imported) imported.add(turn);
        const shown = String(ev.data.displayText ?? ev.data.text ?? '');
        const delivered = ev.data.coordination ? coordinationNote(shown) : null;
        const childTaskReport = parseChildTaskReport(ev.data.childTaskReport) ?? parseLegacyChildTaskReport(ev.data);
        if (childTaskReport && turn) childReportTurns.add(turn);
        items.push({
          kind: 'user',
          ...(ev.data.voiceSummary ? { handoverCollapsed: true } : {}),
          ...(ev.data.handoverCollapsed === true ? { handoverCollapsed: true } : {}),
          workMode: ev.data.workMode,
          key,
          turnId: turn,
          text: delivered ? delivered.text : shown,
          images: Array.isArray(ev.data.images) ? ev.data.images : [],
          ...(Array.isArray(ev.data.videos) && ev.data.videos.length ? { videos: ev.data.videos } : {}),
          ...(ev.data.fromTerminal ? { fromTerminal: true } : {}),
          ...(ev.data.scheduled ? { scheduled: true } : {}),
          ...(ev.data.optimistic ? { optimistic: true } : {}),
          ...(ev.data.source === 'background' ? { background: true } : {}),
          ...(delivered ? { coordination: delivered.note } : {}),
          ...(turnChannel(ev.data.channel) ? { channel: turnChannel(ev.data.channel)! } : {}),
          ...(childTaskReport ? { childTaskReport } : {}),
          ...(ev.ts ? { at: ev.ts } : {}),
        });
        break;
      }

      case 'message.delta':
        if (!open.answer) {
          open.answer = { kind: 'assistant', key, turnId: turn, text: '', done: false };
          items.push(open.answer);
        }
        open.answer.text += String(ev.data.text ?? '');
        lastReplyAt = ev.ts;
        break;

      case 'message.replace': {
        const { previous, text } = ev.data;
        if (typeof previous !== 'string' || !previous || typeof text !== 'string') break;
        const replace = (target: { text: string }) => {
          if (!target.text.endsWith(previous)) return false;
          target.text = target.text.slice(0, -previous.length) + text;
          return true;
        };
        if (open.answer?.turnId === turn && replace(open.answer)) {
          lastReplyAt = ev.ts;
          break;
        }
        for (const item of [...items].reverse()) {
          if (item.turnId !== turn || item.kind !== 'work') continue;
          const note = [...item.entries].reverse().find(entry => entry.kind === 'note' && entry.text.endsWith(previous));
          if (note?.kind === 'note') { replace(note); break; }
        }
        break;
      }

      case 'plan.updated': {
        const entries: PlanEntry[] = (Array.isArray(ev.data.entries) ? ev.data.entries : [])
          .filter((e: any) => e && typeof e.content === 'string' && e.content.trim())
          .map((e: any) => ({ content: String(e.content), status: String(e.status ?? 'pending') }));
        if (!open.plan) {
          if (entries.length === 0) break;
          open.plan = { kind: 'plan', key, turnId: turn, entries, done: false };
          items.push(open.plan);
        } else {
          open.plan.entries = entries;
        }
        break;
      }

      case 'usage.updated':
        if (typeof ev.data.size === 'number' && Number.isFinite(ev.data.size) && ev.data.size > 0) {
          // An explicit unknown reading invalidates the previous measurement, e.g. after compaction.
          if (ev.data.used === null) usage = null;
          else if (typeof ev.data.used === 'number' && Number.isFinite(ev.data.used) && ev.data.used >= 0) {
            usage = { used: ev.data.used, size: ev.data.size, ...(ev.data.cost ? { cost: ev.data.cost } : {}) };
          }
        }
        break;

      case 'usage.sample': {
        // The composition of the latest model request. Request samples are one call each; update
        // samples are native counter deltas that stand for the latest call. Turn samples summarize
        // a whole turn and never pose as one request, so they are left out.
        if (ev.data.scope !== 'request' && ev.data.scope !== 'update') break;
        const count = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : undefined);
        const input = count(ev.data.input);
        const output = count(ev.data.output);
        const cacheRead = count(ev.data.cacheRead);
        const cacheWrite = count(ev.data.cacheWrite);
        const reasoning = count(ev.data.reasoning);
        if (input === undefined && output === undefined && cacheRead === undefined && cacheWrite === undefined && reasoning === undefined) break;
        lastSample = {
          scope: ev.data.scope,
          ...(typeof ev.data.model === 'string' && ev.data.model ? { model: ev.data.model } : {}),
          ...(input !== undefined ? { input } : {}),
          ...(output !== undefined ? { output } : {}),
          ...(count(ev.data.total) !== undefined ? { total: count(ev.data.total)! } : {}),
          ...(cacheRead !== undefined ? { cacheRead } : {}),
          ...(cacheWrite !== undefined ? { cacheWrite } : {}),
          ...(reasoning !== undefined ? { reasoning } : {}),
        };
        break;
      }

      case 'turn.phase':
        if (waiting && waiting.turnId === turn) {
          waiting.phase = ['session_ready', 'prompt_sent', 'model_request', 'model_queue'].includes(ev.data.phase) ? 'response' : 'preparing';
        }
        break;

      case 'reasoning.delta': {
        const block = workBlock(key, ev.ts);
        const last = block.entries.at(-1);
        // Thinking carries on in the same stretch until the agent does or says something.
        if (last?.kind === 'thought') {
          last.thought.text += String(ev.data.text ?? '');
          last.thought.endedAt = ev.ts;
          if (last.thought.detail && ev.seq > last.thought.detail.version) (last.thought.updates ??= []).push({ seq: ev.seq, text: String(ev.data.text ?? '') });
        } else {
          block.entries.push({ kind: 'thought', thought: { key, text: String(ev.data.text ?? ''), startedAt: ev.ts, endedAt: ev.ts } });
        }
        break;
      }

      case 'history.work': {
        const block = workBlock(key, ev.ts);
        block.deferred = { turnId: turn, id: ev.seq, version: ev.data.version };
        block.count = ev.data.count;
        block.files = ev.data.files;
        if (Array.isArray(ev.data.images) && ev.data.images.length) block.images = ev.data.images;
        block.liveEvents = [...(ev.data.liveEvents ?? [])];
        // A deferred stretch that no turn ending ever closes — events that arrived after their
        // turn's ending — still knows how long it ran; the placeholder carries its last timestamp.
        if (typeof ev.data.endedAt === 'string') block.endedAt = ev.data.endedAt;
        break;
      }

      case 'history.thought': {
        const block = workBlock(`e${ev.data.id}`, ev.data.startedAt);
        const thoughtKey = `e${ev.data.id}`;
        const existing = block.entries.find(e => e.kind === 'thought' && e.thought.key === thoughtKey);
        const thought: Thought = { key: thoughtKey, text: ev.data.text, startedAt: ev.data.startedAt, endedAt: ev.data.endedAt, detail: ev.data.detail };
        if (existing?.kind === 'thought') existing.thought = thought;
        else block.entries.push({ kind: 'thought', thought });
        break;
      }

      case 'context.compaction': {
        if (typeof ev.data.id !== 'string' || !ev.data.id) break;
        const existing = open.work?.turnId === turn
          ? open.work.entries.find((entry) => entry.kind === 'compaction' && entry.id === ev.data.id) : undefined;
        if (existing?.kind === 'compaction') {
          // Replayed or enriched terminal updates keep their original place; a late start
          // must not turn a completed operation back into a spinner.
          if (ev.data.status && (existing.status === 'in_progress' || ev.data.status !== 'in_progress')) existing.status = ev.data.status;
          if (typeof ev.data.automatic === 'boolean') existing.automatic = ev.data.automatic;
        } else if (ev.data.status) {
          workBlock(key, ev.ts).entries.push({ kind: 'compaction', key, id: ev.data.id, status: ev.data.status,
            ...(typeof ev.data.automatic === 'boolean' ? { automatic: ev.data.automatic } : {}) });
        }
        break;
      }

      case 'history.tool.start':
      case 'tool.start': {
        const block = workBlock(key, ev.ts);
        if (block.count !== undefined && ev.type === 'tool.start') block.count++;
        const step: Step = {
          id: String(ev.data.id),
          title: String(ev.data.title ?? ''),
          kind: String(ev.data.kind ?? 'other'),
          status: String(ev.data.status ?? 'in_progress'),
          input: ev.data.input,
          diffs: [],
          startedAt: ev.ts,
          endedAt: ev.data.endedAt,
          detail: ev.data.detail,
          files: ev.data.files,
        };
        applyToolData(step, { content: ev.data.content });
        block.entries.push({ kind: 'step', step });
        block.steps.push(step);
        break;
      }

      case 'tool.update':
      case 'history.tool.update':
      case 'history.tool.end':
      case 'tool.end': {
        // A result goes to the row its call started in. The call may have started in a block above
        // a card that asked the user something, so every block of the turn is searched, newest
        // first. A result whose call is not here updates nothing.
        let work: Work | undefined;
        let step: Step | undefined;
        for (let i = items.length - 1; i >= 0; i--) {
          const it = items[i];
          // A block with no turn came from events that arrived after their turn's ending; while no
          // turn is open, such a turn's results still belong there.
          if (it.kind !== 'work' || (it.turnId !== turn && !(open.turn === null && it.turnId === ''))) continue;
          step = it.steps.find((s) => s.id === String(ev.data.id));
          if (step) { work = it; break; }
        }
        if (!work || !step) break;
        applyToolData(step, ev.data);
        if (ev.type === 'tool.update' || ev.type === 'tool.end') step.liveVersion = ev.seq;
        if (ev.type === 'tool.end' || ev.type === 'history.tool.end') step.endedAt = ev.ts;
        work.endedAt = ev.ts;
        break;
      }

      case 'plan.delta':
      case 'plan.completed': {
        const id = String(ev.data.id ?? 'plan');
        let proposal = items.find((it): it is Extract<Item, { kind: 'proposal' }> => it.kind === 'proposal' && it.turnId === turn && it.id === id);
        if (!proposal) {
          // The card stands where the turn has got to; what the agent does after it goes below.
          open.work = null;
          open.answer = null;
          proposal = { kind: 'proposal', key, turnId: turn, id, text: '', done: false };
          items.push(proposal);
        }
        if (ev.type === 'plan.completed') { proposal.text = String(ev.data.text ?? ''); proposal.done = true; }
        else proposal.text += String(ev.data.text ?? '');
        break;
      }
      case 'input.request':
        // The question interrupts the turn's flow: work that goes on after it lands below it.
        open.work = null;
        open.answer = null;
        // An answered-in-advance request (full access approves a plan itself) arrives with the
        // decision attached: recorded, never asked.
        items.push({ kind: 'input', key, turnId: turn, inputId: String(ev.data.inputId), title: ev.data.title, inputKind: ev.data.kind, plan: ev.data.plan, questions: ev.data.questions ?? [], answer: (ev.data.auto as import('./api').UserInputAnswer | undefined) ?? null, ...(ev.data.auto ? { auto: true } : {}) });
        break;
      case 'input.resolved':
        for (const it of items) if (it.kind === 'input' && it.inputId === ev.data.inputId) {
          // `reason: 'ended'`: the turn ran out under the question, not that the user skipped it.
          it.answer = ev.data.reason === 'ended' ? { cancelled: true, ended: true } : ev.data.answer;
        }
        break;

      case 'approval.request': {
        const toolCall = (ev.data.toolCall ?? {}) as { content?: unknown; rawInput?: { command?: unknown } };
        // Like a question: what the agent does once it is granted goes below the card.
        open.work = null;
        open.answer = null;
        items.push({
          kind: 'approval',
          key,
          turnId: turn,
          approvalId: String(ev.data.approvalId),
          title: String(ev.data.title ?? 'Permission requested'),
          options: (ev.data.options ?? []) as ApprovalOption[],
          decision: null,
          diffs: diffsOf(toolCall.content),
          command: typeof toolCall.rawInput?.command === 'string' ? toolCall.rawInput.command : null,
        });
        break;
      }

      case 'approval.resolved': {
        const id = String(ev.data.approvalId);
        for (const it of items) {
          if (it.kind === 'approval' && it.approvalId === id) it.decision = ev.data.decision ?? null;
        }
        break;
      }

      case 'turn.done': {
        const isChildReport = Boolean(turn && childReportTurns.has(turn));
        if (ev.data.stopReason === 'cancelled') {
          stopped.add(turn);
          if (open.work) open.work.stopped = true;
          else {
            const line: Item = { kind: 'stopped', key, turnId: turn, startedAt: open.startedAt || ev.ts, endedAt: ev.ts, timed: !imported.has(turn) };
            // Above whatever the agent had said, where a work block would stand.
            const at = open.answer ? items.indexOf(open.answer) : -1;
            if (at >= 0) items.splice(at, 0, line);
            else items.push(line);
          }
        }
        const hasBlockingOrNotes = isChildReport && items.some((it) => {
          if (it.turnId !== turn) return false;
          if (it.kind === 'approval' || it.kind === 'input' || it.kind === 'proposal' || it.kind === 'notice' || it.kind === 'error') return true;
          if (it.kind === 'work') return it.entries.some((entry) => entry.kind === 'note' && entry.text.trim() !== '');
          return false;
        });
        const isSilentDigest = isChildReport
          && ev.data.stopReason !== 'cancelled'
          && !hasBlockingOrNotes
          && (ev.data.silent === true || (open.answer !== null && isExactChildTaskSilentReply(open.answer.text)));
        closeTurn(ev.ts, Boolean(ev.data.workDetail));
        if (isSilentDigest) silentTurns.add(turn);
        else finished.set(turn, ev.data.imported || ev.data.fromTerminal ? undefined : ev.ts);
        running = false;
        break;
      }

      case 'voice.summary.error':
        items.push({ kind: 'error', key, turnId: null, message: t('voice.summaryFailed') });
        break;

      case 'turn.error':
        closeTurn(ev.ts, Boolean(ev.data.workDetail));
        items.push({ kind: 'error', key, turnId: turn, message: errorText(ev.data), summary: errorSummary(ev.data), detail: String(ev.data.message ?? ''), ...(ev.data.code === 'plan_exhausted' ? { planExhausted: true } : {}) });
        running = false;
        break;

      case 'thread.updated': {
        // Most of these are settings changing, which the thread view does not show. The one a fork
        // ends its copied history with marks where the copy starts going its own way.
        if (typeof ev.data.forkedFrom !== 'string') break;
        const branch = (ev.data.worktree as { branch?: unknown } | undefined)?.branch;
        items.push({ kind: 'fork', key, turnId: null, ...(typeof branch === 'string' ? { branch } : {}) });
        break;
      }

      default:
        break; // thread.created: not rendered in the thread view
    }
  }

  // Closing a turn ends activity, not proof that its tools completed. Project this after
  // all updates so a late tool.end keeps its real result and timestamp.
  for (const item of items) if (item.kind === 'work' && item.done) {
    for (const step of item.steps) if (stepActive(step)) step.status = 'interrupted';
  }

  // While a typed child-task-report turn is still streaming and has only empty/NO_REPLY-prefix text
  // (no confirmed non-sentinel output or interactive request), hold the turn off-screen so silent
  // NO_REPLY digestion never flickers a strip, spinner, or partial "NO_REPLY" text.
  let suppressedActiveTurn: string | null = null;
  if (running && open.turn && childReportTurns.has(open.turn)) {
    const activeTurn = open.turn;
    const hasConfirmedVisibleOutput = items.some((it) => {
      if (it.turnId !== activeTurn) return false;
      if (it.kind === 'approval' || it.kind === 'input' || it.kind === 'proposal' || it.kind === 'notice' || it.kind === 'error') return true;
      if (it.kind === 'work') return it.entries.some((entry) => entry.kind === 'note' && entry.text.trim() !== '');
      if (it.kind === 'assistant') return !isPendingChildTaskSilentPrefix(it.text);
      return false;
    });
    if (!hasConfirmedVisibleOutput) suppressedActiveTurn = activeTurn;
  }

  const visibleItems = silentTurns.size > 0 || suppressedActiveTurn !== null
    ? items.filter((it) => !it.turnId || (!silentTurns.has(it.turnId) && it.turnId !== suppressedActiveTurn))
    : items;

  // Acknowledgements and usage do not count as output; tool/approval/history rows do.
  if (
    running &&
    waiting &&
    !silentTurns.has(waiting.turnId) &&
    waiting.turnId !== suppressedActiveTurn &&
    !visibleItems.some(it => it.turnId === waiting!.turnId && it.kind !== 'user')
  ) {
    visibleItems.push(waiting);
  }
  const withSummaries = addTurnSummaries(visibleItems, finished, stopped);
  const awaitingApproval = running && visibleItems.some((it) => (it.kind === 'approval' && it.decision === null) || (it.kind === 'input' && it.answer === null));
  if (open.work && open.answer?.turnId === open.work.turnId && open.answer.text.trim() && !awaitingApproval) {
    open.work.replyAt = lastReplyAt;
  }
  return {
    items: withVoiceItems(withSummaries, events, speech),
    lastSeq,
    running,
    awaitingApproval,
    usage,
    lastSample,
  };
}

// Rounded before picking the unit, so 999 600 reads 1.0M rather than 1000k.
const compactTokens = (n: number) => (Math.round(n / 1000) >= 1000 ? `${(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : String(n));

/** What the context meter shows: a whole percentage, whether it is getting full, and the detail behind it. */
export function usageSummary(usage: Usage): { percent: number; high: boolean; detail: string } {
  const percent = Math.min(100, Math.max(0, Math.round((usage.used / usage.size) * 100)));
  const cost = usage.cost && usage.cost.amount > 0 ? ` · ${usage.cost.currency === 'USD' ? '$' : `${usage.cost.currency} `}${usage.cost.amount.toFixed(2)}` : '';
  return { percent, high: percent >= 80, detail: t('timeline.contextUsed', compactTokens(usage.used), compactTokens(usage.size)) + cost };
}

const MAX_IMAGE_PATHS = 16;

/**
 * Local image files an answer points at: Markdown images, and paths written out in the text.
 * Web addresses are left alone. Whether a file really exists and is an image is for the daemon to say.
 */
export function imagePathsIn(text: string, roots: string[] = []): string[] {
  return imagePlaces(text, roots).map((place) => place.path);
}

/** The same files, each with where in the text it is first named, so its picture can follow that passage. */
export function imagePlaces(text: string, roots: string[] = []): Array<{ path: string; at: number }> {
  const found: Array<{ path: string; at: number }> = [];
  const seen = new Set<string>();
  const add = (raw: string, at: number, encoded = false) => {
    let path = raw.replace(/^file:\/\//, '');
    if (encoded || path !== raw) {
      try {
        path = decodeURIComponent(path); // an address, so a space in the name was written as %20
      } catch {
        // Not encoded after all.
      }
    }
    if (/^[a-z][a-z0-9+.-]*:/i.test(path) || path.startsWith('//')) return; // http:, data:, …
    // The same returned artifact is often linked absolutely and named relatively in the prose.
    const key = relativePath(path, roots).replace(/^(?:\.\/)+/, '');
    if (!IMAGE_FILE.test(path) || seen.has(key) || found.length >= MAX_IMAGE_PATHS) return;
    seen.add(key);
    found.push({ path, at });
  };
  // Links are blanked out rather than cut, so what follows keeps its place in the text; the blank
  // is no space, so a word on either side still does not count as standing alone.
  const rest = text.replace(/!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\\\s()]|\([^()\s]*\))+))(?:\s+"[^"\n]*")?\s*\)/g, (match: string, angle: string | undefined, plain: string, at: number) => {
    add((angle ?? plain).replace(/\\([\\()[\]<> ])/g, '$1'), at, true);
    return '\u0000'.repeat(match.length);
  });
  // A path stands on its own: after a space, a quote, a bracket or CJK punctuation, never mid-word or inside a URL.
  for (const m of rest.matchAll(/(?<=^|[\s`'"(（：，。])((?:file:\/\/)?[\p{L}\p{N}_@%+.~\-/]+\.(?:png|jpe?g|gif|webp|svg))(?=$|[\s`'")）：，。,;；!?]|[.:](?:\s|$))/gimu)) {
    add(m[1], m.index!);
  }
  return found.sort((a, b) => a.at - b.at);
}

/** Add file counts discovered on an explicit work expansion without changing the view layout. */
export function hydrateHistoryFiles(items: Item[], files: Map<string, NonNullable<Extract<Item, { kind: 'work' }>['files']>>): Item[] {
  if (!files.size) return items;
  const finished = new Map<string, string | undefined>();
  const stopped = new Set<string>();
  for (const item of items) {
    if (item.kind === 'actions') finished.set(item.turnId, item.at);
    if (item.kind === 'work' && item.done) {
      if (!finished.has(item.turnId)) finished.set(item.turnId, item.timed ? item.endedAt ?? undefined : undefined);
      if (item.stopped) stopped.add(item.turnId);
    }
  }
  return addTurnSummaries(items.filter(i => i.kind !== 'actions' && i.kind !== 'changes').map(i => {
    if (i.kind !== 'work' || !files.has(`${i.turnId}:${i.key}`)) return i;
    const shown = new Set(i.steps.map(step => step.id));
    const local = new Set((i.liveEvents ?? []).filter(e => e.type === 'tool.start' && shown.has(String(e.data.id))).map(e => e.seq));
    return { ...i, files: files.get(`${i.turnId}:${i.key}`)!.filter(file => !local.has(file.detail.id)) };
  }), finished, stopped);
}

/**
 * Appends, once a turn has finished, the files it changed and the action row for its answer.
 * A turn still running gets neither: its live steps are the story on screen. Turns never overlap
 * in a thread, so a turn ends where the next user item begins.
 */
function addTurnSummaries(items: Item[], finished: Map<string, string | undefined>, stopped: Set<string>): Item[] {
  const out: Item[] = [];
  let turnItems: Item[] = [];

  const flush = () => {
    if (turnItems.length === 0) return;
    const turnId = (turnItems[0] as { turnId: string }).turnId;
    out.push(...turnItems);

    // Only edits that went through count; a refused or failed edit changed nothing.
    const files = new Map<string, FileChange>();
    const addSummary = (summary: { path: string; added: number; removed: number; detail: DetailRef }) => {
      const file = files.get(summary.path) ?? { path: summary.path, added: 0, removed: 0, diffs: [], details: [] };
      file.added += summary.added;
      file.removed += summary.removed;
      file.details ??= [];
      if (!file.details.some(d => d.id === summary.detail.id)) file.details.push(summary.detail);
      files.set(file.path, file);
    };
    for (const it of turnItems) {
      if (it.kind !== 'work') continue;
      for (const file of it.files ?? []) addSummary(file);
      for (const step of it.steps) {
        if (step.status !== 'completed') continue;
        for (const file of step.files ?? []) addSummary(file);
        for (const diff of step.diffs) {
          const file = files.get(diff.path) ?? { path: diff.path, added: 0, removed: 0, diffs: [] };
          file.added += diff.added;
          file.removed += diff.removed;
          file.diffs.push(diff);
          files.set(diff.path, file);
        }
      }
    }
    // The summary belongs to the finished turn, not to the work in flight: while the turn runs,
    // the live steps are the story, and a card of totals would read as an ending it has not had.
    if (files.size > 0 && finished.has(turnId)) {
      const list = [...files.values()];
      out.push({
        kind: 'changes',
        key: `changes-${turnId}`,
        turnId,
        files: list,
        added: list.reduce((n, f) => n + f.added, 0),
        removed: list.reduce((n, f) => n + f.removed, 0),
      });
    }

    if (finished.has(turnId) && !stopped.has(turnId)) {
      const answers = turnItems.filter((it): it is Extract<Item, { kind: 'assistant' | 'proposal' }> => (it.kind === 'assistant' || it.kind === 'proposal') && it.text.trim() !== '');
      const last = answers[answers.length - 1];
      const at = finished.get(turnId);
      if (last) out.push({ kind: 'actions', key: `actions-${turnId}`, turnId, text: last.text, ...(at ? { at } : {}) });
    }
    turnItems = [];
  };

  for (const it of items) {
    // A fork's mark stands between turns: after everything of the turn before it, summaries included.
    // Steered guidance belongs to the active turn and must not split its final summary in two.
    const sameTurnSteer = it.kind === 'user' && it.steered && turnItems.length > 0
      && (turnItems[0] as { turnId?: string }).turnId === it.turnId;
    if ((it.kind === 'user' && !sameTurnSteer) || it.kind === 'fork') flush();
    if (it.kind === 'fork') out.push(it);
    else turnItems.push(it);
  }
  flush();
  return out;
}

/**
 * When a turn ended, as short as it can be said: the time alone today, the date with it earlier
 * this year, and the year too before that.
 */
export function clockLabel(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const time = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) return time;
  const thisYear = d.getFullYear() === now.getFullYear();
  return `${formatDate(d, { ...(thisYear ? {} : { year: 'numeric' }), month: 'short', day: 'numeric' })} ${time}`;
}

/** Round before splitting units, so carries never leave a "60s" or "60m" remainder. */
function wholeDurationLabel(seconds: number): string {
  if (!Number.isFinite(seconds)) return '';
  const secs = Math.max(0, Math.round(seconds));
  if (secs < 60) return t('duration.seconds', secs);
  if (secs < 3600) return t('duration.minutes', Math.floor(secs / 60), secs % 60);
  return t('duration.hours', Math.floor(secs / 3600), Math.floor(secs % 3600 / 60), secs % 60);
}

/** Time between the first and last event of a work group, for the "worked for X" label. */
export function durationLabel(startedAt: string, endedAt: string | null): string {
  if (!endedAt) return '';
  return wholeDurationLabel((Date.parse(endedAt) - Date.parse(startedAt)) / 1000);
}

// Allow short gaps between streamed chunks. Silence only changes the label, never turn ownership.
export function workWaitDuration(work: Extract<Item, { kind: 'work' }>, now: string, busy: boolean): string {
  if (!work.timed || busy || !work.replyAt) return '';
  const seconds = (Date.parse(now) - Date.parse(work.replyAt)) / 1000;
  return seconds >= 15 ? wholeDurationLabel(seconds) : '';
}

/** A tool call's own duration. Short calls keep one decimal, so instant calls do not all read "0s". */
export function stepDurationLabel(startedAt?: string, endedAt?: string): string {
  if (!startedAt || !endedAt) return '';
  return stepElapsedLabel(Date.parse(endedAt) - Date.parse(startedAt));
}

export function stepElapsedLabel(milliseconds: number): string {
  const secs = Math.max(0, milliseconds / 1000);
  if (secs < 10) return t('duration.seconds', secs.toFixed(1));
  return wholeDurationLabel(secs);
}

/** The tool kinds the adapters report that have a verb. `other` gets none: the title already speaks. */
const STEP_VERBS = ['execute', 'read', 'edit', 'write', 'create', 'delete', 'fetch', 'search', 'move', 'switch'] as const;
const hasVerb = (kind: string): kind is (typeof STEP_VERBS)[number] => (STEP_VERBS as readonly string[]).includes(kind);

/** `cd <dir> && …` at the start of a command: where it ran, which the row's detail still shows. */
const LEADING_CD = /^cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*(?:&&|;)\s*(?=\S)/;

/** The fixed title Claude Code's bridge gives the plan-exit tool call, whatever was planned. */
const EXITED_PLAN_TITLE = 'Exited Plan Mode';

/** The step's one line, verb first: "Ran npm test". A command is named by what it runs, not by the
 *  directory it first steps into; the bridge's fixed plan-exit title says itself in the thread's
 *  own language instead of the one Claude Code ships in. */
export function stepTitle(step: Step): string {
  if (step.title === EXITED_PLAN_TITLE) return t('step.exitedPlanMode');
  const title = step.kind === 'execute' ? step.title.replace(LEADING_CD, '') : step.title;
  return hasVerb(step.kind) ? t(`step.${step.kind}`, title) : title;
}

/** The command a step ran, when its input names one. */
export function stepCommand(step: Pick<Step, 'kind' | 'input'>): string | null {
  const command = (step.input as { command?: unknown } | undefined)?.command;
  return step.kind === 'execute' && typeof command === 'string' && command.trim() ? command : null;
}

/** A row shows timing; failure belongs to the tool's expanded detail, not the conversation. */
export function stepStatusLabel(step: Step): string {
  if (stepActive(step)) return t('step.running');
  return stepDurationLabel(step.startedAt, step.endedAt) || (step.status === 'completed' ? t('step.done') : t('step.ended'));
}

/** A call that has started and not come back yet. */
export const stepActive = (step: Step) => step.status === 'in_progress' || step.status === 'pending';

/** Only adjacent tools share a disclosure. Every other event keeps its place. */
export type WorkSection =
  | Exclude<WorkEntry, { kind: 'step' }>
  | { kind: 'run'; key: string; steps: Step[] };

export function compactionLabel(entry: Extract<WorkEntry, { kind: 'compaction' }>): string {
  switch (entry.status) {
    case 'in_progress': return t('compaction.in_progress');
    case 'completed': return entry.automatic ? t('compaction.automatic') : t('compaction.completed');
    case 'failed': return t('compaction.failed');
    case 'cancelled': return t('compaction.cancelled');
    case 'skipped': return t('compaction.skipped');
    default: return t('compaction.unfinished');
  }
}

export function workSections(entries: WorkEntry[]): WorkSection[] {
  const out: WorkSection[] = [];
  for (const entry of entries) {
    if (entry.kind !== 'step') {
      out.push(entry);
      continue;
    }
    let run = out[out.length - 1];
    if (run?.kind !== 'run') {
      run = { kind: 'run', key: `run-${entry.step.id}`, steps: [] };
      out.push(run);
    }
    run.steps.push(entry.step);
  }
  return out;
}

const entryIdentity = (entry: WorkEntry): string =>
  entry.kind === 'step' ? `s:${entry.step.id}` : entry.kind === 'thought' ? `t:${entry.thought.key}` : `${entry.kind}:${entry.key}`;

/** Keep any local note folded from a pre-snapshot answer that a stale work snapshot omitted. */
export function mergeWorkEntries(loaded: WorkEntry[], local: WorkEntry[]): WorkEntry[] {
  const missing = local.filter((e) => e.kind === 'note' && !loaded.some((x) => x.kind === 'note' && x.key === e.key));
  if (!missing.length) return loaded;
  const out = [...loaded];
  for (const note of missing) {
    const next = local.slice(local.indexOf(note) + 1).find((e) => e.kind !== 'note');
    const nextId = next ? entryIdentity(next) : null;
    const at = nextId ? out.findIndex((x) => entryIdentity(x) === nextId) : -1;
    if (at >= 0) out.splice(at, 0, note);
    else out.push(note);
  }
  return out;
}

/** Rebuild the work rows already received live while the lazy historical detail is loading. */
export function liveWorkFromEvents(item: Extract<Item, { kind: 'work' }>): Extract<Item, { kind: 'work' }> | undefined {
  const live = item.liveEvents ?? [];
  if (!live.length) return undefined;
  const first = live.reduce((n, event) => Math.min(n, event.seq), Number.POSITIVE_INFINITY);
  const started: StoredEvent = {
    threadId: live[0]?.threadId ?? '',
    turnId: item.turnId,
    seq: Number.isFinite(first) ? first - 1 : 0,
    type: 'turn.started',
    ts: item.startedAt,
    data: { text: '' },
  };
  const events = live.some(event => event.type === 'turn.started') ? live : [started, ...live];
  return buildTimeline([...events].sort((a, b) => a.seq - b.seq)).items.find((it): it is Extract<Item, { kind: 'work' }> => it.kind === 'work');
}

/** The kinds of call a summary counts apart, in the order it names them. Anything else is "a tool". */
const RUN_GROUPS: Array<{ kinds: string[]; say: (n: number) => string }> = [
  { kinds: ['read'], say: (n) => t('run.read', n) },
  { kinds: ['search'], say: (n) => t('run.search', n) },
  { kinds: ['fetch'], say: (n) => t('run.fetch', n) },
  { kinds: ['edit', 'write'], say: (n) => t('run.edit', n) },
  // Core reports file-change operations without a full set of path identities.
  { kinds: ['file_change'], say: (n) => t('run.fileChanges', n) },
  { kinds: ['create'], say: (n) => t('run.create', n) },
  { kinds: ['delete'], say: (n) => t('run.delete', n) },
  { kinds: ['move'], say: (n) => t('run.move', n) },
  { kinds: ['execute'], say: (n) => t('run.execute', n) },
];

/**
 * A stretch of tool calls in one line: "Explored 2 files, searched 1 time". Also which kind of call
 * there was most of (for the row's icon). Each call keeps its result in its own detail.
 */
export function runSummary(steps: Step[]): { text: string; kind: string } {
  const parts: string[] = [];
  let lead = { kind: 'other', count: 0 };
  const count = (kind: string, n: number, say: (n: number) => string) => {
    if (n === 0) return;
    parts.push(say(n));
    if (n > lead.count) lead = { kind, count: n };
  };
  const known = new Set(RUN_GROUPS.flatMap((g) => g.kinds));
  for (const group of RUN_GROUPS) {
    const calls = steps.filter((s) => group.kinds.includes(s.kind));
    const kind = group.kinds[0];
    if (kind === 'edit') {
      // Three edits to one file changed one file. A call that does not say what it wrote counts as one.
      const files = new Set(calls.flatMap((s) => (s.diffs.length ? s.diffs.map((d) => d.path) : [`call:${s.id}`])));
      count(kind, files.size, group.say);
    } else {
      count(kind === 'file_change' ? 'edit' : kind, calls.length, group.say);
    }
  }
  count('other', steps.filter((s) => !known.has(s.kind)).length, (n) => t('run.other', n));
  return { text: parts.length ? t('run.summary', parts) : '', kind: lead.kind };
}

/** Thinking text the model wrote as one stream is shown as short paragraphs. */
const ABBREV_END = /(?:e\.g|i\.e|etc|vs|Fig|Eq|No)\.$/i;

/**
 * Splits a thinking stream into readable paragraphs. Paragraph breaks the model did write are
 * kept; sentences that were concatenated without a space ("codebase.Let me") are split apart so
 * the stream does not read as one jammed line. Common abbreviations are left alone.
 */
export function splitThinking(text: string): string[] {
  const out: string[] = [];
  for (const paragraph of text.split(/\n{2,}/)) {
    const trimmed = paragraph.replace(/\s+/g, ' ').trim();
    if (!trimmed) continue;
    const sentences: string[] = [];
    let start = 0;
    for (let i = 0; i < trimmed.length; i++) {
      const ch = trimmed[i];
      if (ch !== '.' && ch !== '。' && ch !== '！' && ch !== '？' && ch !== '!' && ch !== '?') continue;
      const after = trimmed[i + 1];
      // A sentence ends where the next word starts a fresh one: a capital, a digit or CJK. Quotes
      // and brackets let ".)Next" style endings through.
      if (!after || !/[A-Z0-9\u4e00-\u9fff""'(（]/.test(after)) continue;
      const soFar = trimmed.slice(start, i + 1);
      if (ABBREV_END.test(soFar.trimEnd())) continue;
      sentences.push(soFar.trim());
      start = i + 1;
    }
    sentences.push(trimmed.slice(start).trim());
    out.push(...sentences.filter(Boolean));
  }
  return out;
}

/** Items of one turn, in order. A turn starts at its user item; stray items share the '' group. */
export interface TurnGroup {
  turnId: string;
  items: Item[];
}

/** Groups a timeline into turns, for the "render only the recent turns" collapse. */
export function groupByTurn(items: Item[]): TurnGroup[] {
  const groups: TurnGroup[] = [];
  for (const it of items) {
    const last = groups[groups.length - 1];
    if (it.kind === 'user' || it.kind === 'handover-summary' || !last) groups.push({ turnId: it.turnId ?? '', items: [it] });
    else last.items.push(it);
  }
  return groups;
}

/** What the ruler's preview popup shows for one turn: the question and how the answer starts. */
export interface TurnPreview {
  question: string;
  answer: string;
}

/** Previews keyed by turn id, built from the same items the ruler marks. */
export function turnPreviews(items: Item[]): Map<string, TurnPreview> {
  const out = new Map<string, TurnPreview>();
  for (const group of groupByTurn(items)) {
    const question = group.items.find((it): it is Extract<Item, { kind: 'user' }> => it.kind === 'user');
    if (!question) continue;
    const answer = group.items
      .filter((it): it is Extract<Item, { kind: 'assistant' }> => it.kind === 'assistant')
      .map((it) => it.text.trim())
      .filter(Boolean)
      .join('\n')
      .slice(0, 140);
    out.set(group.turnId, {
      question: question.childTaskReport ? childTaskReportSummary(question.childTaskReport) : question.text.trim(),
      answer,
    });
  }
  return out;
}

/**
 * Whether a work block is followed by later output from the same turn (e.g. a streamed answer,
 * proposal, plan or subsequent work block). Once later output exists, the trailing thought inside
 * this work block is already over and must not stay labelled "Thinking".
 */
export function workHasFollowingOutput(list: readonly Item[], index: number, turnId: string): boolean {
  if (!turnId) return false;
  for (let i = index + 1; i < list.length; i++) {
    const it = list[i];
    if (it.turnId !== turnId) continue;
    if (it.kind === 'assistant' && it.text.trim()) return true;
    if (it.kind === 'proposal' || it.kind === 'plan' || it.kind === 'work') return true;
  }
  return false;
}

/** The conversation as Markdown, for "copy conversation". Tool output is left out; file changes are listed. */
export function toMarkdown(title: string, items: Item[]): string {
  const parts: string[] = [`# ${title}`];
  for (const it of items) {
    switch (it.kind) {
      case 'user': {
        if (it.childTaskReport) {
          parts.push(`> ${childTaskReportSummary(it.childTaskReport)}`);
          break;
        }
        const images = it.images.length ? `\n\n${t('markdown.images', it.images.length)}` : '';
        parts.push(`## ${t('markdown.you')}\n\n${it.text}${images}`.trimEnd());
        break;
      }
      case 'proposal':
      case 'assistant':
        if (it.text.trim()) parts.push(it.text.trim());
        break;
      case 'changes':
        parts.push(
          [`**${t('markdown.changed', it.files.length)}** (+${it.added} −${it.removed})`, ...it.files.map((f) => `- \`${f.path}\` +${f.added} −${f.removed}`)].join('\n'),
        );
        break;
      case 'error':
        parts.push(`> ${t('markdown.error', it.message)}`);
        break;
      default:
        break;
    }
  }
  return parts.join('\n\n') + '\n';
}
