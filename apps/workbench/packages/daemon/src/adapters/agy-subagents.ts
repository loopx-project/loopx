import { lstatSync, createReadStream } from 'node:fs';
import { lstat } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { Transform } from 'node:stream';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import {
  AGY_SESSION_ID,
  agyToolKind,
  agyToolTitle,
  extractAgyUserText,
  findAgyTranscript,
  parseAgyTimestamp,
  stripAgyToolTimestamps,
  unquoteJsonScalar,
} from './agy-history.js';
import type { EventType, StoredEvent } from '../events.js';
import { conversationIdOf, sanitizeSubagentLabel, type ObservedHostSubagent, type ObservedHostSubagentStatus } from '../subagent-tool.js';
import type { SubagentHistory } from './types.js';

const MAX_SUBAGENT_HISTORY_EVENTS = 400;
const MAX_SUBAGENT_TEXT_CHARS = 32_000;
const MAX_SUBAGENT_TOOL_OUTPUT_CHARS = 12_000;
const MAX_SUBAGENT_TOOL_ARG_CHARS = 4_000;

const MAX_TRANSCRIPT_LINE_BYTES = 1024 * 1024;
const MAX_CACHE_ENTRIES = 128;
const MAX_PENDING_TOOLS = 512;
const transcriptCache = new Map<string, { mtimeMs: number; size: number; rows: ObservedHostSubagent[] }>();
const inFlight = new Map<string, Promise<ObservedHostSubagent[]>>();
let transcriptParseCount = 0;

interface SummaryLifecycle {
  status: unknown;
  killed: unknown;
  not_fully_idle: unknown;
  step_count: unknown;
  last_modified_time: unknown;
}

interface TranscriptRecord {
  source?: unknown;
  type?: unknown;
  status?: unknown;
  step_index?: unknown;
  created_at?: unknown;
  content?: unknown;
  error?: unknown;
  tool_calls?: unknown;
}

interface PendingTool {
  name: string;
  args: Record<string, unknown>;
  callId: string;
  startedAt?: string;
}

function boundedLineTransform() {
  let lineBytes = 0;
  let dropping = false;
  return new Transform({
    transform(chunk: Buffer, _encoding, callback) {
      let offset = 0;
      while (offset < chunk.length) {
        const newline = chunk.indexOf(0x0a, offset);
        const end = newline < 0 ? chunk.length : newline + 1;
        const length = end - offset;
        if (dropping) {
          if (newline >= 0) {
            this.push(Buffer.from('\n'));
            dropping = false;
            lineBytes = 0;
          }
        } else if (lineBytes + length <= MAX_TRANSCRIPT_LINE_BYTES) {
          this.push(chunk.subarray(offset, end));
          if (newline >= 0) lineBytes = 0;
          else lineBytes += length;
        } else {
          // Split and discard a pathological record before readline can retain an unbounded line.
          this.push(Buffer.from('\n'));
          lineBytes = 0;
          dropping = newline < 0;
        }
        offset = end;
      }
      callback();
    },
  });
}

function recordObject(value: unknown): TranscriptRecord | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as TranscriptRecord : null;
}

function jsonValue(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const unquoted = unquoteJsonScalar(value);
  const trimmed = unquoted.trim();
  if (trimmed.startsWith('[') || trimmed.startsWith('{')) {
    try { return JSON.parse(trimmed); } catch { return unquoted; }
  }
  return unquoted;
}

function argsObject(value: unknown): Record<string, unknown> {
  const decoded = jsonValue(value);
  return decoded && typeof decoded === 'object' && !Array.isArray(decoded) ? decoded as Record<string, unknown> : {};
}

function argString(args: Record<string, unknown>, key: string): string {
  const value = jsonValue(args[key]);
  return typeof value === 'string' ? value.trim() : '';
}

function argStrings(args: Record<string, unknown>, key: string): string[] {
  const value = jsonValue(args[key]);
  if (Array.isArray(value)) return value.flatMap(item => {
    const decoded = jsonValue(item);
    return typeof decoded === 'string' && decoded.trim() ? [decoded.trim()] : [];
  });
  return typeof value === 'string' && value.trim() ? [value.trim()] : [];
}

function timeOf(value: unknown): string | undefined {
  return parseAgyTimestamp(typeof value === 'string' ? value : null) ?? undefined;
}

function headerTimeOf(text: string, header: 'Created At' | 'Completed At'): string | undefined {
  const escaped = header.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = new RegExp(`^(?:${escaped}):\\s*([^\\r\\n]+)`, 'm').exec(text);
  return match ? timeOf(match[1]) : undefined;
}

function failedRecord(record: TranscriptRecord): boolean {
  const status = String(record.status ?? '').toLowerCase();
  return record.error != null || ['error', 'failed', 'failure'].includes(status);
}

function cancelledRecord(record: TranscriptRecord): boolean {
  return ['cancelled', 'canceled'].includes(String(record.status ?? '').toLowerCase());
}

function isSuccessful(record: TranscriptRecord): boolean {
  return !failedRecord(record) && !cancelledRecord(record);
}

function setStatus(row: ObservedHostSubagent, status: ObservedHostSubagentStatus, updatedAt?: string) {
  row.status = status;
  if (updatedAt) row.updatedAt = updatedAt;
}

function latestByConversation(rows: Map<string, ObservedHostSubagent>, conversationId: string) {
  return [...rows.values()].reverse().find(row => row.conversationId === conversationId);
}

function applySystemMessages(content: string, rows: Map<string, ObservedHostSubagent>) {
  const messages = /\[Message\]\s+timestamp=([^\s]+)\s+sender=([^\s]+)\s+priority=([^\s]+)\s+content=([\s\S]*?)(?=\s*\[Message\]\s+timestamp=|$)/g;
  for (const match of content.matchAll(messages)) {
    const timestamp = timeOf(match[1]);
    const sender = match[2]!;
    const body = match[4]!.trim();
    if (sender === 'system' && body.includes('All your subagents and background tasks have been stopped')) {
      for (const row of rows.values()) if (row.status === 'running') setStatus(row, 'cancelled', timestamp);
      continue;
    }
    if (sender === 'system') {
      const errorId = /with id "([A-Za-z0-9._:-]{6,128})" encountered an error/.exec(body)?.[1];
      const failed = errorId && latestByConversation(rows, errorId);
      if (failed) setStatus(failed, 'failed', timestamp);
      continue;
    }
    if (/^[A-Za-z0-9._:-]{6,128}$/.test(sender)) {
      const completed = latestByConversation(rows, sender);
      if (completed) setStatus(completed, 'completed', timestamp);
    }
  }
}

async function parseTranscript(path: string): Promise<ObservedHostSubagent[]> {
  transcriptParseCount++;
  const rows = new Map<string, ObservedHostSubagent>();
  const pendingTools: PendingTool[] = [];
  const source = createReadStream(path, { highWaterMark: 64 * 1024 });
  const bounded = source.pipe(boundedLineTransform());
  source.on('error', error => bounded.destroy(error));
  const lines = createInterface({ input: bounded, crlfDelay: Infinity });
  try {
    for await (const line of lines) {
      let record: TranscriptRecord | null;
      try { record = recordObject(JSON.parse(line)); } catch { continue; }
      if (!record) continue;
      const sourceName = typeof record.source === 'string' ? record.source : '';
      const type = typeof record.type === 'string' ? record.type : '';
      if (type === 'USER_INPUT' || sourceName === 'USER_EXPLICIT' || sourceName === 'USER') {
        for (const stale of pendingTools) {
          if (stale.name === 'invoke_subagent') {
            const row = rows.get(stale.callId);
            if (row && !row.conversationId && row.status === 'running') rows.delete(stale.callId);
          }
        }
        pendingTools.length = 0;
        continue;
      }
      if (sourceName === 'MODEL' && type === 'PLANNER_RESPONSE') {
        for (const stale of pendingTools) {
          if (stale.name === 'invoke_subagent') {
            const row = rows.get(stale.callId);
            if (row && !row.conversationId && row.status === 'running') rows.delete(stale.callId);
          }
        }
        pendingTools.length = 0;
        if (!Array.isArray(record.tool_calls)) continue;
        const step = Number(record.step_index);
        const stepIndex = Number.isSafeInteger(step) && step >= 0 ? step : 0;
        for (const [callIndex, raw] of record.tool_calls.slice(0, MAX_PENDING_TOOLS).entries()) {
          if (pendingTools.length >= MAX_PENDING_TOOLS) break;
          const call = recordObject(raw) as (TranscriptRecord & { name?: unknown; args?: unknown }) | null;
          if (!call || typeof call.name !== 'string') { pendingTools.push({ name: '', args: {}, callId: `agy-step-${stepIndex}-${callIndex}` }); continue; }
          const args = argsObject(call.args);
          const pending = { name: call.name, args, callId: `agy-step-${stepIndex}-${callIndex}`, startedAt: timeOf(record.created_at) };
          pendingTools.push(pending);
          if (call.name === 'invoke_subagent') {
            const role = sanitizeSubagentLabel(jsonValue(args.Role), 80);
            const typeName = sanitizeSubagentLabel(jsonValue(args.TypeName), 40);
            rows.set(pending.callId, {
              callId: pending.callId,
              ...(role ? { role } : {}),
              ...(typeName ? { typeName } : {}),
              status: 'running',
              ...(pending.startedAt ? { startedAt: pending.startedAt, updatedAt: pending.startedAt } : {}),
            });
          }
        }
        continue;
      }
      if (sourceName === 'MODEL' && type === 'GENERIC' && pendingTools.length) {
        const pending = pendingTools.shift()!;
        const output = typeof record.content === 'string' ? record.content : '';
        const createdAt = headerTimeOf(output, 'Created At') ?? timeOf(record.created_at) ?? pending.startedAt;
        const updatedAt = headerTimeOf(output, 'Completed At') ?? timeOf(record.created_at) ?? createdAt;
        if (pending.name === 'invoke_subagent') {
          const row = rows.get(pending.callId);
          if (row) {
            const conversationId = conversationIdOf(output);
            if (conversationId) row.conversationId = conversationId;
            if (createdAt && !row.startedAt) row.startedAt = createdAt;
            if (failedRecord(record)) setStatus(row, 'failed', updatedAt);
            else if (cancelledRecord(record)) setStatus(row, 'cancelled', updatedAt);
            else setStatus(row, 'running', updatedAt);
          }
        } else if (isSuccessful(record) && pending.name === 'send_message') {
          const recipient = argString(pending.args, 'Recipient');
          const row = latestByConversation(rows, recipient);
          if (row) setStatus(row, 'running', updatedAt);
        } else if (isSuccessful(record) && pending.name === 'manage_subagents') {
          const action = argString(pending.args, 'Action').toLowerCase();
          if (action === 'kill_all') {
            for (const row of rows.values()) if (row.status === 'running') setStatus(row, 'cancelled', updatedAt);
          } else if (action === 'kill') {
            const ids = new Set(argStrings(pending.args, 'ConversationIds'));
            for (const row of rows.values()) if (row.status === 'running' && row.conversationId && ids.has(row.conversationId)) setStatus(row, 'cancelled', updatedAt);
          }
        }
        continue;
      }
      if (sourceName === 'SYSTEM' && type === 'SYSTEM_MESSAGE' && typeof record.content === 'string') {
        applySystemMessages(record.content, rows);
      }
    }
  } finally {
    lines.close();
    source.destroy();
    bounded.destroy();
  }
  return [...rows.values()];
}

function cacheRows(path: string, mtimeMs: number, size: number, rows: ObservedHostSubagent[]) {
  transcriptCache.delete(path);
  transcriptCache.set(path, { mtimeMs, size, rows });
  while (transcriptCache.size > MAX_CACHE_ENTRIES) transcriptCache.delete(transcriptCache.keys().next().value!);
}

function databaseRows(storeDir: string, parentId: string, childIds: string[]): Map<string, SummaryLifecycle> {
  const dbPath = join(storeDir, 'conversation_summaries.db');
  try {
    if (!lstatSync(dbPath).isFile()) return new Map();
    // A WAL commit need not change the main file. Read only the observed children by primary key.
    const db = new DatabaseSync(dbPath, { readOnly: true });
    try {
      const selected = db.prepare(`SELECT conversation_id, status, killed, not_fully_idle, step_count, last_modified_time
        FROM conversation_summaries WHERE parent_conversation_id = ?
          AND conversation_id IN (SELECT value FROM json_each(?))`).all(parentId, JSON.stringify(childIds));
      const rows = new Map<string, SummaryLifecycle>();
      for (const row of selected) {
        if (typeof row.conversation_id === 'string') rows.set(row.conversation_id, row as unknown as SummaryLifecycle);
      }
      return rows;
    } finally { db.close(); }
  } catch {
    return new Map();
  }
}

function dbTimeMs(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value > 1e12 ? value : value * 1000;
  return typeof value === 'string' ? Date.parse(parseAgyTimestamp(value) ?? '') || null : null;
}

async function applySummaryCrossCheck(storeDir: string, parentId: string, rows: ObservedHostSubagent[]) {
  const active = rows.filter(row => row.status === 'running' && row.conversationId);
  if (!active.length) return rows;
  const summaries = databaseRows(storeDir, parentId, active.map(row => row.conversationId!));
  for (const row of active) {
    const summary = summaries.get(row.conversationId!);
    if (!summary) continue;
    const dbAt = dbTimeMs(summary.last_modified_time);
    const rowAt = Date.parse(row.updatedAt ?? row.startedAt ?? '');
    if (dbAt == null || !Number.isFinite(rowAt) || dbAt < rowAt) continue;
    if (Number(summary.killed) === 1) setStatus(row, 'cancelled', timeOf(summary.last_modified_time) ?? row.updatedAt);
    else if (summary.status === 'CASCADE_RUN_STATUS_IDLE' && Number(summary.not_fully_idle) === 0 && Number(summary.step_count) > 0) {
      setStatus(row, 'completed', timeOf(summary.last_modified_time) ?? row.updatedAt);
    }
  }
  return rows;
}

function resultRows(rows: ObservedHostSubagent[]): ObservedHostSubagent[] {
  const running = rows.filter(row => row.status === 'running');
  const terminal = rows.filter(row => row.status !== 'running')
    .sort((a, b) => (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0))
    .slice(0, 16);
  return [...running, ...terminal].sort((a, b) => Number(b.status === 'running') - Number(a.status === 'running') ||
    (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0));
}

function formatAgySubagentRow(row: ObservedHostSubagent): ObservedHostSubagent {
  return {
    callId: row.callId,
    ...(row.conversationId ? { conversationId: row.conversationId } : {}),
    ...(row.role ? { role: row.role } : {}),
    ...(row.typeName ? { typeName: row.typeName } : {}),
    status: row.status,
    ...(row.startedAt ? { startedAt: row.startedAt } : {}),
    ...(row.updatedAt ? { updatedAt: row.updatedAt } : {}),
  };
}

async function loadAgySubagentRows(
  storeDirs: readonly string[],
  sessionId: string,
): Promise<{ storeDir: string; rows: ObservedHostSubagent[] } | null> {
  if (typeof sessionId !== 'string' || !sessionId || sessionId === '.' || sessionId === '..' || !AGY_SESSION_ID.test(sessionId)) return null;
  const found = await findAgyTranscript(storeDirs, sessionId, false);
  if (!found) return null;
  const stat = await lstat(found.transcriptPath);
  if (!stat.isFile()) return null;
  const cached = transcriptCache.get(found.transcriptPath);
  let rows: ObservedHostSubagent[];
  if (cached && cached.mtimeMs === stat.mtimeMs && cached.size === stat.size) {
    transcriptCache.delete(found.transcriptPath);
    transcriptCache.set(found.transcriptPath, cached);
    rows = cached.rows.map(row => ({ ...row }));
  } else {
    const key = `${found.transcriptPath}\0${stat.mtimeMs}\0${stat.size}`;
    let pending = inFlight.get(key);
    if (!pending) {
      pending = parseTranscript(found.transcriptPath);
      inFlight.set(key, pending);
    }
    try { rows = (await pending).map(row => ({ ...row })); }
    finally { if (inFlight.get(key) === pending) inFlight.delete(key); }
    cacheRows(found.transcriptPath, stat.mtimeMs, stat.size, rows.map(row => ({ ...row })));
  }
  return { storeDir: found.storeDir, rows };
}

/** Read-only, bounded projection of Antigravity's native subagent lifecycle for one parent session. */
export async function observeAgySubagents(storeDirs: readonly string[], sessionId: string): Promise<ObservedHostSubagent[]> {
  try {
    const loaded = await loadAgySubagentRows(storeDirs, sessionId);
    if (!loaded) return [];
    await applySummaryCrossCheck(loaded.storeDir, sessionId, loaded.rows);
    return resultRows(loaded.rows).map(formatAgySubagentRow);
  } catch {
    return [];
  }
}

/** Read-only ownership lookup across all recorded subagents of a parent session (no 16-terminal cap). */
export async function findAgySubagent(
  storeDirs: readonly string[],
  sessionId: string,
  conversationId: string,
): Promise<ObservedHostSubagent | null> {
  if (typeof conversationId !== 'string' || !conversationId || conversationId === '.' || conversationId === '..' || !AGY_SESSION_ID.test(conversationId)) {
    return null;
  }
  try {
    const loaded = await loadAgySubagentRows(storeDirs, sessionId);
    if (!loaded) return null;
    const match = loaded.rows.find(row => row.conversationId === conversationId);
    if (!match) return null;
    await applySummaryCrossCheck(loaded.storeDir, sessionId, [match]);
    return formatAgySubagentRow(match);
  } catch {
    return null;
  }
}

export function clearAgySubagentObserverCache() {
  transcriptCache.clear();
  inFlight.clear();
  transcriptParseCount = 0;
}

export function agySubagentObserverCacheStats() {
  return { entries: transcriptCache.size, parses: transcriptParseCount };
}

function clampText(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n…`;
}

function clampToolInput(args: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, raw] of Object.entries(args).slice(0, 32)) {
    const decoded = jsonValue(raw);
    if (typeof decoded === 'string') {
      out[key] = clampText(decoded, MAX_SUBAGENT_TOOL_ARG_CHARS);
    } else if (typeof decoded === 'number' || typeof decoded === 'boolean' || decoded === null) {
      out[key] = decoded;
    } else if (Array.isArray(decoded)) {
      out[key] = decoded.slice(0, 16).map(item => {
        if (typeof item === 'string') return clampText(item, 512);
        if (typeof item === 'number' || typeof item === 'boolean' || item === null) return item;
        try {
          return clampText(JSON.stringify(item), 512);
        } catch {
          return '[object]';
        }
      });
    } else if (decoded && typeof decoded === 'object') {
      try {
        const serialized = JSON.stringify(decoded);
        out[key] = serialized.length <= MAX_SUBAGENT_TOOL_ARG_CHARS
          ? decoded
          : clampText(serialized, MAX_SUBAGENT_TOOL_ARG_CHARS);
      } catch {
        out[key] = '[object]';
      }
    }
  }
  return out;
}

function extractAgySystemMessageText(raw: string): string {
  if (!raw || !raw.trim()) return '';
  const blocks = [...raw.matchAll(/<SYSTEM_MESSAGE>\r?\n?([\s\S]*?)\r?\n?<\/SYSTEM_MESSAGE>/g)].map(m => m[1]!.trim());
  const candidates = blocks.length > 0 ? blocks : [raw.trim()];
  const bodies: string[] = [];
  for (const block of candidates) {
    if (!block || /^\[board\]\s+the latest message is\b/i.test(block)) continue;
    const messages = [...block.matchAll(/\[Message\]\s+timestamp=([^\s]+)\s+sender=([^\s]+)\s+priority=([^\s]+)\s+content=([\s\S]*?)(?=\s*\[Message\]\s+timestamp=|$)/g)];
    if (messages.length > 0) {
      for (const match of messages) {
        const sender = match[2]?.trim() ?? '';
        const body = match[4]?.trim() ?? '';
        if (!body) continue;
        if (sender === 'system' && /^\[(?:swarm|board)\]/i.test(body)) continue;
        bodies.push(body);
      }
    } else {
      bodies.push(block);
    }
  }
  return bodies.join('\n\n').trim();
}

interface PendingHistoryTool {
  silent: boolean;
  id?: string;
  title?: string;
  kind?: string;
}

/**
 * Read-only, bounded transcript projection for one Antigravity subagent conversation.
 * Produces StoredEvent[] directly consumable by Workbench's buildTimeline() + ThreadView.
 */
export async function readAgySubagentHistory(
  storeDirs: readonly string[],
  conversationId: string,
  opts: { threadId?: string; maxEvents?: number; running?: boolean } = {},
): Promise<SubagentHistory> {
  if (
    typeof conversationId !== 'string'
    || !conversationId
    || conversationId === '.'
    || conversationId === '..'
    || conversationId.includes('..')
    || !AGY_SESSION_ID.test(conversationId)
  ) {
    return { events: [], truncated: false, unavailable: 'invalid_id' };
  }
  const found = await findAgyTranscript(storeDirs, conversationId, false);
  if (!found) return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  try {
    const st = await lstat(found.transcriptPath);
    if (!st.isFile()) return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  } catch {
    return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  }

  const maxEvents = Math.max(1, Math.min(1000, opts.maxEvents ?? MAX_SUBAGENT_HISTORY_EVENTS));
  const threadId = opts.threadId ?? conversationId;
  // Bounded ring buffer: retain only the most recent maxEvents during streaming so
  // very long transcripts never grow unboundedly in memory.
  const ring = new Array<StoredEvent | undefined>(maxEvents);
  let ringHead = 0;
  let ringCount = 0;
  let totalEvents = 0;
  let turnIndex = 0;
  let currentTurnId: string | null = null;
  let pendingTools: PendingHistoryTool[] = [];
  let lastTs = new Date(0).toISOString();

  const push = (type: EventType, data: Record<string, unknown>, ts: string) => {
    const ev: StoredEvent = { threadId, seq: 0, turnId: currentTurnId, type, ts, data };
    totalEvents++;
    if (ringCount < maxEvents) {
      ring[(ringHead + ringCount) % maxEvents] = ev;
      ringCount++;
    } else {
      ring[ringHead] = ev;
      ringHead = (ringHead + 1) % maxEvents;
    }
  };

  const closeTurn = (ts: string) => {
    if (!currentTurnId) return;
    push('turn.done', { stopReason: 'end_turn' }, ts);
    currentTurnId = null;
    pendingTools = [];
  };

  const startTurn = (text: string, ts: string) => {
    closeTurn(ts);
    turnIndex++;
    currentTurnId = `subagent-turn-${turnIndex}`;
    pendingTools = [];
    push('turn.started', { text: clampText(text, MAX_SUBAGENT_TEXT_CHARS), imported: true }, ts);
  };

  const source = createReadStream(found.transcriptPath, { highWaterMark: 64 * 1024 });
  const bounded = source.pipe(boundedLineTransform());
  source.on('error', error => bounded.destroy(error));
  const lines = createInterface({ input: bounded, crlfDelay: Infinity });
  try {
    for await (const line of lines) {
      if (!line.trim()) continue;
      let record: (TranscriptRecord & { thinking?: unknown }) | null;
      try { record = recordObject(JSON.parse(line)) as (TranscriptRecord & { thinking?: unknown }) | null; } catch { continue; }
      if (!record) continue;
      const sourceName = typeof record.source === 'string' ? record.source : '';
      const type = typeof record.type === 'string' ? record.type : '';
      const ts = timeOf(record.created_at) ?? lastTs;
      lastTs = ts;

      if (type === 'USER_INPUT' || sourceName === 'USER_EXPLICIT' || sourceName === 'USER') {
        const text = extractAgyUserText(typeof record.content === 'string' ? record.content : '');
        startTurn(text, ts);
        continue;
      }

      if (sourceName === 'SYSTEM' && type === 'SYSTEM_MESSAGE') {
        const raw = typeof record.content === 'string' ? record.content : '';
        const text = extractAgySystemMessageText(raw);
        if (text) startTurn(text, ts);
        continue;
      }

      if (type === 'PLANNER_RESPONSE') {
        if (!currentTurnId) startTurn('', ts);
        pendingTools = [];
        if (typeof record.thinking === 'string' && record.thinking.trim()) {
          push('reasoning.delta', { text: clampText(record.thinking, MAX_SUBAGENT_TEXT_CHARS) }, ts);
        }
        if (typeof record.content === 'string' && record.content) {
          push('message.delta', { text: clampText(record.content, MAX_SUBAGENT_TEXT_CHARS) }, ts);
        }
        if (Array.isArray(record.tool_calls)) {
          const step = Number(record.step_index);
          const stepIndex = Number.isSafeInteger(step) && step >= 0 ? step : 0;
          for (const [callIndex, rawCall] of record.tool_calls.slice(0, MAX_PENDING_TOOLS).entries()) {
            const call = recordObject(rawCall) as (TranscriptRecord & { name?: unknown; args?: unknown }) | null;
            const name = call && typeof call.name === 'string' && call.name ? call.name : 'tool';
            const args = call ? argsObject(call.args) : {};
            if (name === 'update_focus') {
              pendingTools.push({ silent: true });
              continue;
            }
            if (name === 'update_steps') {
              const steps = jsonValue(args.steps);
              if (Array.isArray(steps)) {
                push('plan.updated', {
                  entries: steps.map((s: any) => ({
                    content: unquoteJsonScalar(s?.title) || String(s?.title ?? ''),
                    status: unquoteJsonScalar(s?.status) || String(s?.status ?? 'pending'),
                  })),
                }, ts);
              }
              pendingTools.push({ silent: true });
              continue;
            }
            const id = `agy-step-${stepIndex}-${callIndex}`;
            const kind = agyToolKind(name);
            const title = agyToolTitle(name, args);
            push('tool.start', {
              id,
              title,
              kind,
              status: 'in_progress',
              tool: name,
              input: clampToolInput(args),
              content: [],
            }, ts);
            pendingTools.push({ silent: false, id, title, kind });
          }
        }
        continue;
      }

      if (type === 'GENERIC' && sourceName === 'MODEL') {
        const pending = pendingTools.shift();
        if (!pending || pending.silent || !pending.id) continue;
        const rawContent = typeof record.content === 'string' ? record.content : '';
        const cleaned = rawContent ? stripAgyToolTimestamps(rawContent) : '';
        const errObj = record.error && typeof record.error === 'object' && !Array.isArray(record.error)
          ? record.error as { message?: unknown }
          : null;
        const errMsg = typeof record.error === 'string'
          ? record.error
          : typeof errObj?.message === 'string'
            ? errObj.message
            : '';
        const output = cleaned || errMsg;
        const status = failedRecord(record) ? 'failed' : cancelledRecord(record) ? 'cancelled' : 'completed';
        const endTs = headerTimeOf(rawContent, 'Completed At') ?? ts;
        lastTs = endTs;
        push('tool.end', {
          id: pending.id,
          title: pending.title,
          kind: pending.kind,
          status,
          ...(output ? { output: clampText(output, MAX_SUBAGENT_TOOL_OUTPUT_CHARS) } : {}),
        }, endTs);
        continue;
      }

      if (type === 'CHECKPOINT' && currentTurnId) {
        const step = Number(record.step_index);
        const stepIndex = Number.isSafeInteger(step) && step >= 0 ? step : 0;
        push('context.compaction', { id: `agy-checkpoint-${stepIndex}`, status: 'completed', automatic: true }, ts);
      }
    }
  } catch {
    return { events: [], truncated: false, unavailable: 'transcript_unreadable' };
  } finally {
    lines.close();
    source.destroy();
    bounded.destroy();
  }

  if (!opts.running && currentTurnId) closeTurn(lastTs);

  const truncated = totalEvents > maxEvents;
  const ordered: StoredEvent[] = [];
  for (let i = 0; i < ringCount; i++) {
    const ev = ring[(ringHead + i) % maxEvents];
    if (ev) ordered.push(ev);
  }
  // When truncated mid-tool, drop leading orphan tool.end/tool.update events that lack a matching tool.start.
  let start = 0;
  if (truncated) {
    while (start < ordered.length && (ordered[start]!.type === 'tool.end' || ordered[start]!.type === 'tool.update')) {
      start++;
    }
  }
  const boundedEvents = ordered.slice(start).map((ev, index) => ({
    ...ev,
    seq: index + 1,
  }));
  return { events: boundedEvents, truncated };
}
