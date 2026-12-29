import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import type { Stats } from 'node:fs';
import { lstat, open, type FileHandle } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { Transform } from 'node:stream';
import { join } from 'node:path';
import { createZstdDecompress } from 'node:zlib';
import type { EventType, StoredEvent } from '../events.js';
import { clearSessionFileCache, findSessionFileWithStatus, type SessionFileLookup } from './session-location.js';
import { sanitizeSubagentLabel, type ObservedHostSubagent, type ObservedHostSubagentStatus } from '../subagent-tool.js';
import type { SubagentHistory } from './types.js';

const MAX_CODEX_HISTORY_EVENTS = 400;
const MAX_CODEX_TEXT_CHARS = 32_000;
const MAX_CODEX_TOOL_OUTPUT_CHARS = 12_000;
const MAX_CODEX_TOOL_ARG_CHARS = 4_000;
const MAX_DECOMPRESSED_ROLLOUT_BYTES = 128 * 1024 * 1024;

export const CODEX_SESSION_ID = /^[A-Za-z0-9_-]{4,128}$/;

export function matchesCodexRolloutName(name: string, id: string): boolean {
  return name.startsWith('rollout-') && (name.endsWith(`-${id}.jsonl`) || name.endsWith(`-${id}.jsonl.zst`));
}

export async function locateCodexRolloutFile(configDir: string, sessionId: string): Promise<SessionFileLookup> {
  const live = await findSessionFileWithStatus(join(configDir, 'sessions'), sessionId, 3, matchesCodexRolloutName);
  if (live.path) return live;
  const archived = await findSessionFileWithStatus(join(configDir, 'archived_sessions'), sessionId, 3, matchesCodexRolloutName);
  if (archived.path) return archived;
  return {
    path: null,
    truncated: live.truncated || archived.truncated,
    rejectedSymlink: live.rejectedSymlink || archived.rejectedSymlink,
  };
}
const CODEX_CHILD_ID = /^[A-Za-z0-9._:-]{6,128}$/;
const CODEX_CALL_ID = /^[A-Za-z0-9._:-]{1,256}$/;
const MAX_CACHE_ENTRIES = 128;
const MAX_LIVE_ROWS = 128;
const MAX_ROLLOUT_LINE_BYTES = 1024 * 1024;
const MAX_PENDING_CALLS = 512;
const MAX_TRACKED_ROWS = 2048;

type CodexCollabAction = 'spawn' | 'followup' | 'wait' | 'close' | 'list';
interface CodexAgentState {
  status: ObservedHostSubagentStatus | null;
  role?: string;
  typeName?: string;
}

export interface NormalizedCodexCollabItem {
  action: CodexCollabAction;
  tool: string;
  callId?: string;
  senderThreadId?: string;
  senderPresent: boolean;
  receivers: string[];
  agentsStates: Record<string, CodexAgentState>;
  role?: string;
  typeName?: string;
  failed: boolean;
  explicitStatus: ObservedHostSubagentStatus | null;
  inProgress?: boolean;
}

const TOOL_MAP: Record<string, { action: CodexCollabAction; canonical: string }> = {
  spawn_agent: { action: 'spawn', canonical: 'spawn_agent' }, spawnAgent: { action: 'spawn', canonical: 'spawn_agent' },
  send_input: { action: 'followup', canonical: 'send_input' }, sendInput: { action: 'followup', canonical: 'send_input' },
  resume_agent: { action: 'followup', canonical: 'resume_agent' }, resumeAgent: { action: 'followup', canonical: 'resume_agent' },
  send_message: { action: 'followup', canonical: 'send_message' }, sendMessage: { action: 'followup', canonical: 'send_message' },
  followup_task: { action: 'followup', canonical: 'followup_task' }, followupTask: { action: 'followup', canonical: 'followup_task' },
  wait: { action: 'wait', canonical: 'wait' }, wait_agent: { action: 'wait', canonical: 'wait' }, waitAgent: { action: 'wait', canonical: 'wait' },
  close_agent: { action: 'close', canonical: 'close_agent' }, closeAgent: { action: 'close', canonical: 'close_agent' },
  interrupt_agent: { action: 'close', canonical: 'interrupt_agent' }, interruptAgent: { action: 'close', canonical: 'interrupt_agent' },
  list_agents: { action: 'list', canonical: 'list_agents' }, listAgents: { action: 'list', canonical: 'list_agents' },
};

function object(value: unknown): Record<string, any> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, any> : null;
}

function collabItemOf(payload: Record<string, any>): Record<string, any> {
  const nested = object(payload.item);
  if (!nested) return payload;
  return {
    ...nested,
    type: nested.type ?? payload.type,
    senderThreadId: nested.senderThreadId ?? nested.sender_thread_id ?? payload.senderThreadId ?? payload.sender_thread_id,
  };
}

function validId(value: unknown): value is string {
  return typeof value === 'string' && CODEX_CHILD_ID.test(value);
}

function safeCallId(value: unknown): string | undefined {
  return typeof value === 'string' && CODEX_CALL_ID.test(value) ? value : undefined;
}

function safeTimestamp(value: unknown): string | undefined {
  if (typeof value !== 'string') return;
  const millis = Date.parse(value);
  return Number.isFinite(millis) ? new Date(millis).toISOString() : undefined;
}

function toolOf(value: unknown): { action: CodexCollabAction; canonical: string } | undefined {
  if (typeof value !== 'string') return;
  const name = value.replace(/^functions\./, '');
  return TOOL_MAP[name];
}

function nativeToolOf(type: string): { action: CodexCollabAction; canonical: string } | undefined {
  const names: Record<string, string> = {
    collab_agent_spawn: 'spawn_agent', collab_agent_interaction: 'send_input',
    collab_waiting: 'wait', collab_close: 'close_agent',
  };
  const prefix = Object.keys(names).find(name => type === `${name}_begin` || type === `${name}_end`);
  return prefix ? toolOf(names[prefix]) : undefined;
}

export function mapCodexSubagentStatus(raw: unknown): ObservedHostSubagentStatus | null {
  if (typeof raw === 'string') {
    switch (raw.replace(/[\s-]/g, '_').toLowerCase()) {
      case 'completed': return 'completed';
      case 'errored': case 'failed': case 'error': return 'failed';
      case 'shutdown': case 'closed': case 'notfound': case 'not_found': case 'interrupted':
      case 'cancelled': case 'canceled': return 'cancelled';
      case 'running': case 'pendinginit': case 'pending_init': case 'in_progress': case 'inprogress': return 'running';
      default: return null;
    }
  }
  const row = object(raw);
  if (!row) return null;
  if (typeof row.status === 'string') return mapCodexSubagentStatus(row.status);
  const tagged = ['completed', 'errored', 'failed', 'shutdown', 'closed', 'not_found', 'notFound', 'interrupted',
    'running', 'pending_init', 'pendingInit'].find(key => Object.prototype.hasOwnProperty.call(row, key));
  return tagged ? mapCodexSubagentStatus(tagged) : null;
}

function stateRecord(raw: unknown): Record<string, CodexAgentState> {
  const source = object(raw);
  if (!source) return {};
  const states: Record<string, CodexAgentState> = {};
  for (const [id, value] of Object.entries(source).slice(0, 256)) {
    if (!validId(id)) continue;
    const row = object(value);
    const status = mapCodexSubagentStatus(value);
    if (!status && !row) continue;
    const role = sanitizeSubagentLabel(row?.role ?? row?.nickname, 80);
    const typeName = sanitizeSubagentLabel(row?.agentType ?? row?.agent_type ?? row?.typeName ?? row?.type_name, 40);
    states[id] = { status, ...(role ? { role } : {}), ...(typeName ? { typeName } : {}) };
  }
  return states;
}

function statusMapFromObject(raw: unknown): Record<string, CodexAgentState> {
  const row = object(raw);
  if (!row || mapCodexSubagentStatus(row) !== null) return {};
  return stateRecord(row);
}

function validReceivers(raw: unknown): string[] {
  const values = Array.isArray(raw) ? raw : typeof raw === 'string' ? [raw] : [];
  return [...new Set(values.filter(validId))].slice(0, 128);
}

/** Parse either Codex app-server collab items or rollout-native collab event payloads. */
export function normalizeCodexCollabItem(item: unknown): NormalizedCodexCollabItem | null {
  const row = object(item);
  if (!row) return null;
  const sourceType = typeof row.type === 'string' ? row.type : '';
  const isToolItem = sourceType === 'collabAgentToolCall' || sourceType === 'collab_tool_call';
  const nativeTool = !isToolItem ? nativeToolOf(sourceType) : undefined;
  if (!isToolItem && !nativeTool) return null;
  const mapping = toolOf(row.tool ?? row.name) ?? nativeTool;
  if (!mapping) return null;
  const input = object(row.input) ?? object(parseJsonValue(row.arguments)) ?? object(row.args) ?? {};
  const output = outputObject(row.output);
  const senderRaw = row.senderThreadId ?? row.sender_thread_id;
  const senderPresent = senderRaw !== undefined && senderRaw !== null;
  const senderThreadId = validId(senderRaw) ? senderRaw : undefined;
  const outputId = output.conversationId ?? output.conversation_id ?? output.agentId ?? output.agent_id ?? output.threadId ?? output.thread_id;
  const receivers = [...new Set(validReceivers(row.receiverThreadIds ?? row.receiver_thread_ids)
    .concat(validReceivers(row.newThreadId ?? row.new_thread_id))
    .concat(validReceivers(row.receiverThreadId ?? row.receiver_thread_id))
    .concat(validReceivers(input.receiverThreadIds ?? input.receiver_thread_ids))
    .concat(validReceivers(input.receiverThreadId ?? input.receiver_thread_id))
    .concat(validReceivers(input.ids ?? input.agent_ids ?? input.agentIds ?? input.thread_ids ?? input.threadIds))
    .concat(validReceivers(input.id ?? input.agent_id ?? input.agentId ?? input.thread_id ?? input.threadId))
    .concat(validReceivers(output.receiverThreadIds ?? output.receiver_thread_ids))
    .concat(validReceivers(outputId)))].slice(0, 128);
  const outputStatusMap = statusMapFromObject(output.status);
  const agentsStates = {
    ...stateRecord(row.agentsStates ?? row.agents_states),
    ...stateRecord(output.agentsStates ?? output.agents_states),
    ...stateRecord(row.statuses ?? output.statuses),
    ...outputStatusMap,
  };
  const role = sanitizeSubagentLabel(row.role ?? row.nickname ?? row.agentNickname ?? row.agent_nickname ?? row.agentRole ?? row.agent_role
    ?? input.role ?? input.nickname ?? input.agentRole ?? input.agent_role, 80);
  const typeName = sanitizeSubagentLabel(row.agentType ?? row.agent_type ?? input.agentType ?? input.agent_type ?? input.typeName, 40);
  const statusRaw = row.agentStatus ?? row.agent_status ?? output.agentStatus ?? output.agent_status
    ?? (typeof row.status === 'string'
      ? !['completed', 'in_progress', 'inprogress'].includes(row.status.toLowerCase()) ? row.status : undefined
      : row.status);
  const explicitStatus = mapCodexSubagentStatus(statusRaw);
  const statusText = String(row.status ?? (typeof output.status === 'string' ? output.status : '')).toLowerCase();
  const inProgress = ['in_progress', 'inprogress'].includes(String(row.status ?? '').toLowerCase());
  const failed = explicitStatus === 'failed' || row.error != null || output.error != null ||
    (mapping.action === 'spawn' && ['failed', 'errored', 'error'].includes(statusText));
  return {
    action: mapping.action, tool: mapping.canonical,
    ...(safeCallId(row.callId ?? row.call_id ?? row.toolCallId ?? row.tool_call_id ?? row.id)
      ? { callId: safeCallId(row.callId ?? row.call_id ?? row.toolCallId ?? row.tool_call_id ?? row.id) } : {}),
    ...(senderThreadId ? { senderThreadId } : {}), senderPresent,
    receivers: [...new Set(receivers)], agentsStates, ...(role ? { role } : {}), ...(typeName ? { typeName } : {}),
    failed, explicitStatus, inProgress,
  };
}

function safeStateOutput(states: Record<string, CodexAgentState>) {
  return Object.fromEntries(Object.entries(states).map(([id, state]) => [id, {
    ...(state.status ? { status: state.status } : {}), ...(state.role ? { role: state.role } : {}),
    ...(state.typeName ? { agentType: state.typeName } : {}),
  }]));
}

/** Prompt-free tool event used by both live notifications and replayed Codex history. */
export function projectCodexCollabStart(item: unknown) {
  const parsed = normalizeCodexCollabItem(item);
  if (!parsed) return null;
  const id = parsed.callId ?? parsed.receivers[0];
  if (!id) return null;
  const input = {
    ...(parsed.role ? { Role: parsed.role } : {}),
    ...(parsed.typeName ? { TypeName: parsed.typeName } : {}),
  };
  return {
    type: 'tool.start' as const,
    data: { id, title: parsed.tool, kind: 'other', status: 'in_progress', tool: parsed.tool,
      ...(Object.keys(input).length ? { input } : {}) },
  };
}

/** Prompt-free tool result; only validated child ids, state labels and lifecycle status survive. */
export function projectCodexCollabEnd(item: unknown) {
  const parsed = normalizeCodexCollabItem(item);
  if (!parsed || parsed.inProgress) return null;
  const id = parsed.callId ?? parsed.receivers[0];
  if (!id) return null;
  const output = {
    ...(parsed.receivers.length ? { receiverThreadIds: parsed.receivers } : {}),
    ...(Object.keys(parsed.agentsStates).length ? { agentsStates: safeStateOutput(parsed.agentsStates) } : {}),
  };
  return {
    type: 'tool.end' as const,
    data: { id, tool: parsed.tool, status: parsed.failed ? 'failed' : parsed.explicitStatus === 'cancelled' ? 'cancelled' : 'completed',
      ...(Object.keys(output).length ? { output } : {}) },
  };
}

function setStatus(row: ObservedHostSubagent, status: ObservedHostSubagentStatus, timestamp?: string) {
  row.status = status;
  if (timestamp) row.updatedAt = timestamp;
}

function mergeLabel(row: ObservedHostSubagent, state?: CodexAgentState, role?: string, typeName?: string) {
  const safeRole = sanitizeSubagentLabel(role, 80) ?? sanitizeSubagentLabel(state?.role, 80);
  const safeTypeName = sanitizeSubagentLabel(typeName, 40) ?? sanitizeSubagentLabel(state?.typeName, 40);
  if (safeRole) row.role = safeRole;
  if (safeTypeName) row.typeName = safeTypeName;
}

function rowFor(rows: Map<string, ObservedHostSubagent>, childId: string): ObservedHostSubagent | undefined {
  return rows.get(childId) ?? [...rows.values()].find(row => row.conversationId === childId);
}

function promotePending(rows: Map<string, ObservedHostSubagent>, callId: string | undefined, childId: string) {
  if (callId) {
    const pending = rows.get(callId) ?? [...rows.values()].find(row => row.callId === callId && !row.conversationId);
    if (pending) {
      for (const [key, row] of rows) if (row === pending) rows.delete(key);
      pending.conversationId = childId;
      rows.set(childId, pending);
      return pending;
    }
  }
  return rowFor(rows, childId);
}

function upsertChild(rows: Map<string, ObservedHostSubagent>, childId: string, parsed: NormalizedCodexCollabItem,
  status: ObservedHostSubagentStatus, timestamp?: string): ObservedHostSubagent {
  const row = promotePending(rows, parsed.callId, childId) ?? {
    callId: parsed.callId ?? childId,
    conversationId: childId,
    status,
  };
  row.conversationId = childId;
  if (timestamp && !row.startedAt) row.startedAt = timestamp;
  mergeLabel(row, parsed.agentsStates[childId], parsed.role, parsed.typeName);
  setStatus(row, status, timestamp);
  rows.set(childId, row);
  boundRows(rows);
  return row;
}

function boundRows(rows: Map<string, ObservedHostSubagent>, max = MAX_TRACKED_ROWS) {
  while (rows.size > max) {
    const terminal = [...rows].find(([, row]) => row.status !== 'running');
    rows.delete((terminal ?? rows.entries().next().value!)[0]);
  }
}

function stateTargets(parsed: NormalizedCodexCollabItem): string[] {
  return Object.keys(parsed.agentsStates).filter(validId);
}

/** Shared, deterministic transition engine for app-server notifications and rollout records. */
function applyCodexCollabItem(rows: Map<string, ObservedHostSubagent>, parsed: NormalizedCodexCollabItem,
  phase: 'started' | 'completed', timestamp?: string) {
  const states = parsed.agentsStates;
  const targets = [...new Set([...parsed.receivers, ...stateTargets(parsed)])];
  if (parsed.action === 'spawn') {
    const ids = parsed.receivers.length ? parsed.receivers : parsed.callId ? [parsed.callId] : [];
    for (const id of ids) {
      const child = parsed.receivers.includes(id) && validId(id) ? id : undefined;
      if (!child) {
        if (phase === 'started' || phase === 'completed') {
          const prior = rows.get(id);
          const row = prior ?? { callId: parsed.callId ?? id, status: 'running' as const };
          mergeLabel(row, undefined, parsed.role, parsed.typeName);
          setStatus(row, phase === 'started' ? 'running' : parsed.failed ? 'failed' : parsed.explicitStatus ?? 'running', timestamp);
          if (timestamp && !row.startedAt) row.startedAt = timestamp;
          rows.set(id, row);
          boundRows(rows);
        }
        continue;
      }
      const childStatus = phase === 'started' ? 'running'
        : parsed.failed ? 'failed' : parsed.explicitStatus ?? states[child]?.status ?? 'running';
      upsertChild(rows, child, parsed, childStatus, timestamp);
    }
    return;
  }

  if (parsed.action === 'wait' || parsed.action === 'list') {
    for (const child of stateTargets(parsed)) {
      const state = states[child]!;
      if (!state.status) {
        const existing = rowFor(rows, child);
        if (existing) mergeLabel(existing, state);
        continue;
      }
      upsertChild(rows, child, parsed, state.status, timestamp);
    }
    return;
  }

  if (parsed.action === 'close') {
    for (const child of targets) {
      const explicit = states[child]?.status;
      if (phase === 'started' && !explicit) continue;
      upsertChild(rows, child, parsed, explicit ?? 'cancelled', timestamp);
    }
    return;
  }

  if (parsed.action === 'followup') {
    for (const child of targets) {
      const existing = rowFor(rows, child);
      const status = parsed.failed ? (states[child]?.status ?? existing?.status ?? 'failed') : (states[child]?.status ?? 'running');
      upsertChild(rows, child, parsed, status, timestamp);
    }
  }
}

export class CodexLiveSubagentStore {
  private readonly sessions = new Map<string, Map<string, ObservedHostSubagent>>();

  recordItem(sessionId: string, item: unknown, phase: 'started' | 'completed', timestamp = new Date().toISOString()): void {
    if (typeof sessionId !== 'string' || !sessionId) return;
    const raw = object(item);
    if (raw?.type !== 'collabAgentToolCall' && raw?.type !== 'collab_tool_call') return;
    const parsed = normalizeCodexCollabItem(item);
    if (!parsed || parsed.senderPresent && parsed.senderThreadId !== sessionId) return;
    let rows = this.sessions.get(sessionId);
    if (!rows) rows = new Map();
    this.sessions.delete(sessionId);
    this.sessions.set(sessionId, rows);
    applyCodexCollabItem(rows, parsed, phase, safeTimestamp(timestamp));
    boundRows(rows, MAX_LIVE_ROWS);
    while (this.sessions.size > MAX_CACHE_ENTRIES) this.sessions.delete(this.sessions.keys().next().value!);
  }

  snapshot(sessionId: string): ObservedHostSubagent[] {
    const rows = this.sessions.get(sessionId);
    if (!rows) return [];
    this.sessions.delete(sessionId);
    this.sessions.set(sessionId, rows);
    return [...rows.values()].map(row => ({ ...row }));
  }
}

function boundedLineTransform(maxTotalBytes?: number) {
  let lineBytes = 0;
  let totalBytes = 0;
  let dropping = false;
  return new Transform({
    transform(chunk: Buffer, _encoding, callback) {
      totalBytes += chunk.length;
      if (maxTotalBytes !== undefined && totalBytes > maxTotalBytes) {
        callback(new Error('rollout_decompression_limit'));
        return;
      }
      let offset = 0;
      while (offset < chunk.length) {
        const newline = chunk.indexOf(0x0a, offset);
        const end = newline < 0 ? chunk.length : newline + 1;
        const length = end - offset;
        if (dropping) {
          if (newline >= 0) { this.push(Buffer.from('\n')); dropping = false; lineBytes = 0; }
        } else if (lineBytes + length <= MAX_ROLLOUT_LINE_BYTES) {
          this.push(chunk.subarray(offset, end));
          if (newline >= 0) lineBytes = 0;
          else lineBytes += length;
        } else {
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

// Task paths are parent-local lifecycle evidence, never thread IDs or display labels.
type RolloutRow = ObservedHostSubagent & { taskKey?: string };

function taskKey(name: unknown): string | undefined {
  if (typeof name !== 'string' || name.length > 512 || !/^\/root(?:\/[a-z0-9_-]+)+$/.test(name)) return;
  return createHash('sha256').update(name).digest('hex');
}

function uniqueTask(rows: Map<string, RolloutRow>, key?: string) {
  if (!key) return;
  let match: RolloutRow | undefined;
  for (const row of rows.values()) {
    if (row.taskKey !== key) continue;
    if (match) return; // A reused path alone cannot disambiguate two calls.
    match = row;
  }
  return match;
}

interface PendingToolCall {
  targetKey?: string;
  item: Record<string, unknown> & { callId: string };
}

function parseJsonValue(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const text = value.trim();
  if (text.startsWith('{') || text.startsWith('[')) {
    try { return JSON.parse(text); } catch { return value; }
  }
  return value;
}

function outputObject(value: unknown): Record<string, any> {
  const direct = object(parseJsonValue(value));
  const source = direct?.content ?? direct?.output ?? value;
  const texts = Array.isArray(source) ? source.flatMap(item => {
    const row = object(item);
    return row && typeof row.text === 'string' ? [row.text] : [];
  }) : typeof source === 'string' && source !== value ? [source] : [];
  for (const text of texts) {
    const parsed = object(parseJsonValue(text));
    if (parsed) return { ...direct, ...parsed };
  }
  const out: Record<string, any> = { ...direct };
  const combined = texts.join('\n').slice(0, MAX_ROLLOUT_LINE_BYTES);
  for (const [key, valueText] of combined.matchAll(/\b(agent_id|agentId|thread_id|threadId|conversation_id|conversationId|nickname|role|agent_type|status)\s*[:=]\s*["']?([A-Za-z0-9._:-]{1,128})/g)) {
    out[key] = valueText;
  }
  return out;
}

function itemFromToolOutput(pending: PendingToolCall, outputValue: unknown, callId: string, payloadStatus?: unknown) {
  const output = outputObject(outputValue);
  const receiverRaw = output.receiverThreadIds ?? output.receiver_thread_ids;
  const oneId = output.agent_id ?? output.agentId ?? output.thread_id ?? output.threadId ?? output.conversation_id ?? output.conversationId;
  const receivers = validReceivers(receiverRaw ?? pending.item.receiver_thread_ids ?? pending.item.receiverThreadIds);
  if (validId(oneId) && !receivers.includes(oneId)) receivers.unshift(oneId);
  const outputStatusMap = statusMapFromObject(output.status);
  const outputStatus = Object.keys(outputStatusMap).length ? null : mapCodexSubagentStatus(output.status ?? output.state ?? output);
  const taggedStates = outputStatus && receivers.length
    ? Object.fromEntries(receivers.map(id => [id, output])) : {};
  const textBlocks = Array.isArray(outputValue) ? outputValue.flatMap(item => {
    const row = object(item);
    return row && typeof row.text === 'string' ? [row.text] : [];
  }) : typeof outputValue === 'string' ? [outputValue] : [];
  const failed = output.error != null || output.isError === true || output.success === false || outputStatus === 'failed' ||
    ['failed', 'errored', 'error'].includes(String(payloadStatus ?? '').toLowerCase()) ||
    (typeof output.status === 'string' && ['failed', 'errored', 'error'].includes(output.status.toLowerCase())) ||
    textBlocks.some(text => /^\s*(?:error|failed|(?:collab )?spawn failed)\b/i.test(text));
  const rawStates = object(output.agentsStates ?? output.agents_states);
  const states = { ...taggedStates, ...outputStatusMap, ...(rawStates ?? {}) };
  return {
    type: 'collab_tool_call', tool: pending.item.tool, callId,
    taskKey: taskKey(output.task_name),
    agents: Array.isArray(output.agents) ? output.agents.slice(0, 256) : [],
    ...(pending.item.sender_thread_id ? { sender_thread_id: pending.item.sender_thread_id } : {}),
    ...(receivers.length ? { receiver_thread_ids: receivers } : {}),
    ...(Object.keys(states).length ? { agents_states: states } : {}),
    ...(output.statuses ? { statuses: output.statuses } : {}),
    role: output.role ?? output.nickname ?? pending.item.role,
    agent_type: output.agent_type ?? output.agentType ?? pending.item.agent_type,
    ...(failed ? { error: true, status: 'failed' } : {}),
  };
}

function toolCallItem(payload: Record<string, any>): PendingToolCall | null {
  const mapping = toolOf(payload.name);
  const callId = safeCallId(payload.call_id ?? payload.callId ?? payload.tool_call_id ?? payload.toolCallId ?? payload.id);
  if (!mapping || !callId) return null;
  const sender = payload.sender_thread_id ?? payload.senderThreadId;
  if (sender != null && !validId(sender)) return null;
  const args = object(parseJsonValue(payload.arguments ?? payload.args)) ?? {};
  const receivers = [...new Set(validReceivers(args.receiver_thread_ids ?? args.receiverThreadIds)
    .concat(validReceivers(args.receiver_thread_id ?? args.receiverThreadId))
    .concat(validReceivers(args.ids ?? args.agent_ids ?? args.agentIds ?? args.thread_ids ?? args.threadIds))
    .concat(validReceivers(args.id ?? args.agent_id ?? args.agentId ?? args.thread_id ?? args.threadId)))].slice(0, 128);
  const item = {
    type: 'collab_tool_call', tool: payload.name, callId,
    ...(sender ? { sender_thread_id: sender } : {}),
    ...(receivers.length ? { receiver_thread_ids: receivers } : {}),
    role: sanitizeSubagentLabel(args.role ?? args.nickname ?? args.agent_role ?? args.agentRole, 80),
    agent_type: sanitizeSubagentLabel(args.agent_type ?? args.agentType ?? args.typeName, 40),
  };
  const target = args.target;
  const targetKey = mapping.canonical === 'followup_task' && typeof target === 'string'
    ? taskKey(target.startsWith('/') ? target : `/root/${target}`) : undefined;
  return { item, targetKey };
}

function applyNotificationText(rows: Map<string, ObservedHostSubagent>, text: unknown, timestamp?: string) {
  if (typeof text !== 'string') return;
  for (const match of text.slice(0, MAX_ROLLOUT_LINE_BYTES).matchAll(/<subagent_notification>\s*([\s\S]*?)\s*<\/subagent_notification>/g)) {
    let notice: Record<string, any> | null;
    try { notice = object(JSON.parse(match[1]!)); } catch { continue; }
    const id = notice?.agent_id ?? notice?.agentId;
    const status = mapCodexSubagentStatus(notice?.status);
    if (!validId(id) || !status) continue;
    const row = rowFor(rows, id);
    if (row) setStatus(row, status, timestamp);
  }
}

function timestampOf(record: Record<string, any>, payload: Record<string, any>): string | undefined {
  return safeTimestamp(record.timestamp ?? payload.timestamp ?? record.ts);
}

interface RolloutSnapshot {
  file: Stats;
  boundary: string | null;
  rows: Map<string, RolloutRow>;
  pending: Map<string, PendingToolCall>;
}

// Codex appends JSONL. Retain only lifecycle data and short hashes, never
// transcript text. Rotation, a changed header/tail or a split record needs
// a new projection. A growing file must not move the end of a running scan.
async function boundaryAt(file: FileHandle, size: number): Promise<string | null> {
  if (!size) return null;
  const length = Math.min(size, 16 * 1024);
  const bytes = Buffer.alloc(length);
  const digest = createHash('sha256');
  for (const offset of new Set([0, size - length])) {
    if ((await file.read(bytes, 0, length, offset)).bytesRead !== length) return null;
    digest.update(bytes);
  }
  return bytes[length - 1] === 10 ? digest.digest('hex') : null;
}

function sameFile(a: Stats, b: Stats) {
  return b.isFile() && a.dev === b.dev && a.ino === b.ino && a.birthtimeMs === b.birthtimeMs;
}

async function readSnapshot(path: string, sessionId: string, file: Stats, previous?: RolloutSnapshot) {
  const compressed = path.endsWith('.zst');
  if (compressed && file.size === 0) return null;
  const handle = await open(path, 'r');
  try {
    if (!sameFile(file, await handle.stat())) return null;
    const base = !compressed && previous?.boundary && sameFile(previous.file, file) && previous.file.size < file.size
      && previous.file.mtimeMs <= file.mtimeMs && previous.boundary === await boundaryAt(handle, previous.file.size)
      ? previous : undefined;
    const next: RolloutSnapshot = {
      file, boundary: compressed ? null : await boundaryAt(handle, file.size),
      rows: new Map(), pending: new Map(base?.pending),
    };
    if (base) for (const [id, row] of base.rows) next.rows.set(id, { ...row });
    if (file.size && !await parseRollout(handle, sessionId, base?.file.size ?? 0, next, compressed)) return null;
    const latest = await lstat(path);
    if (!sameFile(file, latest) || latest.size < file.size
      || (latest.size === file.size && latest.mtimeMs !== file.mtimeMs)) return null;
    return next;
  } finally { await handle.close(); }
}

async function parseRollout(
  handle: FileHandle,
  sessionId: string,
  start: number,
  snapshot: RolloutSnapshot,
  compressed: boolean,
) {
  rolloutParseCount++;
  const { rows, pending, file } = snapshot;
  rolloutBytes += file.size - start;
  const source = handle.createReadStream({ start, end: file.size - 1, highWaterMark: 256 * 1024, autoClose: false });
  const zstd = compressed ? createZstdDecompress() : null;
  const bounded = boundedLineTransform(compressed ? MAX_DECOMPRESSED_ROLLOUT_BYTES : undefined);
  if (zstd) {
    source.pipe(zstd).pipe(bounded);
    source.on('error', error => { zstd.destroy(error); bounded.destroy(error); });
    zstd.on('error', error => bounded.destroy(error));
  } else {
    source.pipe(bounded);
    source.on('error', error => bounded.destroy(error));
  }
  const lines = createInterface({ input: bounded, crlfDelay: Infinity });
  let wrongSession = false;
  try {
    for await (const line of lines) {
      let record: Record<string, any> | null;
      try { record = object(JSON.parse(line)); } catch { continue; }
      if (!record) continue;
      const payload = object(record.payload) ?? {};
      const timestamp = timestampOf(record, payload);
      if (record.type === 'session_meta') {
        const id = payload.id;
        if (typeof id === 'string' && id.length > 0 && id !== sessionId) { wrongSession = true; break; }
      }
      if (record.type === 'response_item') {
        if (payload.type === 'collab_tool_call' || payload.type === 'collabAgentToolCall') {
          const item = collabItemOf(payload);
          const normalized = normalizeCodexCollabItem(item);
          if (normalized && (!normalized.senderPresent || normalized.senderThreadId === sessionId)) {
            const phase = payload.phase === 'completed' || payload.phase === 'end' || payload.status !== undefined ? 'completed' : 'started';
            applyCodexCollabItem(rows, normalized, phase, timestamp);
          }
        } else if (payload.type === 'function_call' || payload.type === 'custom_tool_call') {
          const call = toolCallItem(payload);
          if (call) {
            const { callId } = call.item;
            const normalized = normalizeCodexCollabItem(call.item);
            if (!normalized || (normalized.senderPresent && normalized.senderThreadId !== sessionId)) continue;
            if (pending.has(callId) || rows.has(callId)) continue;
            if (normalized.action === 'spawn' && [...rows.values()].some(row => row.callId === callId)) continue;
            pending.set(callId, call);
            while (pending.size > MAX_PENDING_CALLS) pending.delete(pending.keys().next().value!);
            applyCodexCollabItem(rows, normalized, 'started', timestamp);
          }
        } else if (payload.type === 'function_call_output' || payload.type === 'custom_tool_call_output') {
          const callId = safeCallId(payload.call_id ?? payload.callId);
          const call = callId ? pending.get(callId) : undefined;
          if (call && callId) {
            pending.delete(callId);
            const item = itemFromToolOutput(call, payload.output ?? payload.content, callId, payload.status);
            const normalized = normalizeCodexCollabItem(item);
            if (!normalized) continue;
            applyCodexCollabItem(rows, normalized, 'completed', timestamp);
            if (normalized.failed) continue;
            if (normalized.action === 'spawn' && item.taskKey) {
              const row = rows.get(normalized.receivers[0] ?? callId);
              if (row) row.taskKey = item.taskKey;
            } else if (normalized.action === 'list') {
              for (const agent of item.agents) {
                const row = uniqueTask(rows, taskKey(agent?.agent_name));
                const status = mapCodexSubagentStatus(agent?.agent_status);
                if (row && status) setStatus(row, status, timestamp);
              }
            } else if (call.targetKey && !normalized.receivers.length && (payload.output === '' || payload.status === 'completed')) {
              const row = uniqueTask(rows, call.targetKey);
              if (row) setStatus(row, 'running', timestamp);
            }
          }
        } else if (payload.type === 'agent_message') {
          // Only the host envelope on an agent_message can close this named task.
          // A message, quote or tool result containing the same text cannot.
          const { author, recipient, content } = payload;
          const key = taskKey(author);
          if (!key || recipient !== author.slice(0, author.lastIndexOf('/'))) continue;
          const first = Array.isArray(content) && content[0];
          if (first?.type === 'input_text' && typeof first.text === 'string' &&
            first.text.startsWith(`Message Type: FINAL_ANSWER\nTask name: ${recipient}\nSender: ${author}\nPayload:\n`)) {
            const row = uniqueTask(rows, key);
            if (row) setStatus(row, 'completed', timestamp);
          }
        } else if (payload.type === 'message' && Array.isArray(payload.content)) {
          for (const part of payload.content.slice(0, 64)) {
            const block = object(part);
            if (block && typeof block.text === 'string') applyNotificationText(rows, block.text, timestamp);
          }
        } else if (typeof payload.message === 'string') applyNotificationText(rows, payload.message, timestamp);
      }
      if (record.type === 'event_msg') {
        const type = typeof payload.type === 'string' ? payload.type : '';
        if (type === 'collab_tool_call' || type === 'collabAgentToolCall') {
          const item = collabItemOf(payload);
          const normalized = normalizeCodexCollabItem(item);
          const phase = payload.phase === 'completed' || payload.phase === 'end' || payload.status !== undefined ? 'completed' : 'started';
          if (normalized && (!normalized.senderPresent || normalized.senderThreadId === sessionId)) applyCodexCollabItem(rows, normalized, phase, timestamp);
        } else if (nativeToolOf(type)) {
          const item = { ...payload, type };
          const normalized = normalizeCodexCollabItem(item);
          const senderRaw = payload.sender_thread_id ?? payload.senderThreadId;
          const senderPresent = senderRaw !== undefined && senderRaw !== null;
          if (normalized && (!senderPresent || normalized.senderThreadId === sessionId)) {
            applyCodexCollabItem(rows, normalized, type.endsWith('_end') ? 'completed' : 'started', timestamp);
          }
        }
        applyNotificationText(rows, payload.user_message, timestamp);
        applyNotificationText(rows, payload.message, timestamp);
      }
    }
  } finally {
    lines.close();
    source.unpipe();
    zstd?.unpipe();
    source.destroy();
    zstd?.destroy();
    bounded.destroy();
  }
  return !wrongSession && source.bytesRead === file.size - start;
}

function resultRows(rows: ObservedHostSubagent[]): ObservedHostSubagent[] {
  const running = rows.filter(row => row.status === 'running');
  const terminal = rows.filter(row => row.status !== 'running')
    .sort((a, b) => (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0)).slice(0, 16);
  return [...running, ...terminal].sort((a, b) => Number(b.status === 'running') - Number(a.status === 'running') ||
    (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0));
}

function redactCodexSubagentRow(row: ObservedHostSubagent): ObservedHostSubagent | null {
  if (!safeCallId(row.callId) || !['running', 'completed', 'failed', 'cancelled'].includes(row.status)) return null;
  const conversationId = validId(row.conversationId) ? row.conversationId : undefined;
  const startedAt = safeTimestamp(row.startedAt);
  const updatedAt = safeTimestamp(row.updatedAt);
  const role = sanitizeSubagentLabel(row.role, 80);
  const typeName = sanitizeSubagentLabel(row.typeName, 40);
  return {
    callId: row.callId,
    ...(conversationId ? { conversationId } : {}),
    ...(role ? { role } : {}),
    ...(typeName ? { typeName } : {}),
    status: row.status,
    ...(startedAt ? { startedAt } : {}),
    ...(updatedAt ? { updatedAt } : {}),
  };
}

function redactedRows(rows: ObservedHostSubagent[]): ObservedHostSubagent[] {
  return resultRows(rows).flatMap(row => {
    const redacted = redactCodexSubagentRow(row);
    return redacted ? [redacted] : [];
  });
}

function earlier(a?: string, b?: string): string | undefined {
  if (!a) return b;
  if (!b) return a;
  return Date.parse(a) <= Date.parse(b) ? a : b;
}

/** Merge restart-safe disk state with the newest live snapshot, then expose only redacted rows. */
export function mergeObservedCodexSubagents(diskRows: readonly ObservedHostSubagent[], liveRows: readonly ObservedHostSubagent[]): ObservedHostSubagent[] {
  const merged = new Map<string, ObservedHostSubagent>();
  const richer = (a?: string, b?: string) => !a ? b : !b ? a : b.length > a.length ? b : a;
  const add = (source: readonly ObservedHostSubagent[], live: boolean) => {
    for (const raw of source) {
      const row = redactedRows([raw])[0];
      if (!row) continue;
      const key = row.conversationId ?? row.callId;
      let previousKey: string | undefined = merged.has(key) ? key : undefined;
      let previous = previousKey ? merged.get(previousKey) : undefined;
      if (!previous) {
        for (const [candidateKey, candidate] of merged) {
          if (candidate.callId === row.callId || Boolean(candidate.conversationId && row.conversationId && candidate.conversationId === row.conversationId)) {
            previousKey = candidateKey;
            previous = candidate;
            break;
          }
        }
      }
      if (!previous) { merged.set(key, row); continue; }
      if (previousKey && previousKey !== key) merged.delete(previousKey);
      const previousAt = Date.parse(previous.updatedAt ?? '') || 0;
      const currentAt = Date.parse(row.updatedAt ?? '') || 0;
      const chooseCurrent = currentAt > previousAt || currentAt === previousAt && live;
      merged.set(key, {
        ...previous, ...row,
        callId: previous.callId || row.callId,
        ...(row.conversationId ?? previous.conversationId ? { conversationId: row.conversationId ?? previous.conversationId } : {}),
        ...(richer(previous.role, row.role) ? { role: richer(previous.role, row.role) } : {}),
        ...(richer(previous.typeName, row.typeName) ? { typeName: richer(previous.typeName, row.typeName) } : {}),
        status: chooseCurrent ? row.status : previous.status,
        startedAt: earlier(previous.startedAt, row.startedAt),
        updatedAt: chooseCurrent ? row.updatedAt ?? previous.updatedAt : previous.updatedAt ?? row.updatedAt,
      });
    }
  };
  add(diskRows, false);
  add(liveRows, true);
  return redactedRows([...merged.values()]);
}

const rolloutCache = new Map<string, RolloutSnapshot>();
const inFlight = new Map<string, Promise<RolloutSnapshot | null>>();
let rolloutParseCount = 0;
let rolloutBytes = 0;

async function loadCodexRolloutRows(
  configDir: string,
  sessionId: string,
  prelocated?: SessionFileLookup,
): Promise<ObservedHostSubagent[] | null> {
  if (typeof sessionId !== 'string' || sessionId === '.' || sessionId === '..' || !CODEX_SESSION_ID.test(sessionId)) return null;
  const located = prelocated ?? await locateCodexRolloutFile(configDir, sessionId);
  if (!located.path) {
    // Reject symlinks and truncated/unreadable directory scans fail-closed,
    // while treating a cleanly absent rollout (e.g. pruned or not yet written) as no disk rows.
    return located.rejectedSymlink || located.truncated ? null : [];
  }
  const rolloutPath = located.path;
  try {
    const stat = await lstat(rolloutPath);
    if (!stat.isFile()) return null;
    const scope = `${sessionId}\0${rolloutPath}`;
    let cached = rolloutCache.get(scope);
    if (!cached || !sameFile(cached.file, stat) || cached.file.mtimeMs !== stat.mtimeMs || cached.file.size !== stat.size) {
      const key = `${scope}\0${stat.dev}:${stat.ino}:${stat.mtimeMs}:${stat.size}`;
      let pending = inFlight.get(key);
      if (!pending) { pending = readSnapshot(rolloutPath, sessionId, stat, cached); inFlight.set(key, pending); }
      let result;
      try { result = await pending; }
      finally { if (inFlight.get(key) === pending) inFlight.delete(key); }
      if (!result) return null;
      if (rolloutCache.get(scope) !== cached) return [...result.rows.values()];
      cached = result;
    }
    rolloutCache.delete(scope);
    rolloutCache.set(scope, cached);
    while (rolloutCache.size > MAX_CACHE_ENTRIES) rolloutCache.delete(rolloutCache.keys().next().value!);
    return [...cached.rows.values()];
  } catch {
    return null;
  }
}

/** Read-only observation of Codex's native rollout; it never reads or opens hub.db. */
export async function observeCodexSubagentsFromDisk(
  configDir: string,
  sessionId: string,
  prelocated?: SessionFileLookup,
): Promise<ObservedHostSubagent[] | null> {
  const rows = await loadCodexRolloutRows(configDir, sessionId, prelocated);
  return rows ? redactedRows(rows) : null;
}

/** Read-only ownership lookup across all recorded Codex rollout subagents (no 16-terminal cap). */
export async function findCodexSubagentFromDisk(
  configDir: string,
  sessionId: string,
  conversationId: string,
  prelocated?: SessionFileLookup,
): Promise<ObservedHostSubagent | null> {
  if (!validId(conversationId)) return null;
  const rows = await loadCodexRolloutRows(configDir, sessionId, prelocated);
  if (!rows) return null;
  const match = rows.find(row => row.conversationId === conversationId);
  return match ? redactCodexSubagentRow(match) : null;
}

export function clearCodexSubagentObserverCache() {
  rolloutCache.clear();
  inFlight.clear();
  clearSessionFileCache();
  rolloutParseCount = 0;
  rolloutBytes = 0;
}

export function codexSubagentObserverCacheStats() {
  return { entries: rolloutCache.size, parses: rolloutParseCount, bytes: rolloutBytes };
}

function clampCodexText(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n…`;
}

function codexToolKind(name: string): string {
  const lower = name.toLowerCase();
  if (lower.includes('shell') || lower.includes('exec') || lower.includes('command')) return 'execute';
  if (lower.includes('read') || lower.includes('view') || lower.includes('list')) return 'read';
  if (lower.includes('edit') || lower.includes('write') || lower.includes('patch')) return 'edit';
  if (lower.includes('search') || lower.includes('grep') || lower.includes('find')) return 'search';
  return 'other';
}

function codexMessageText(content: unknown): string {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  const parts: string[] = [];
  for (const part of content.slice(0, 64)) {
    const block = object(part);
    if (!block) continue;
    if (typeof block.text === 'string' && block.text) parts.push(block.text);
  }
  return parts.join('\n').trim();
}

function codexOutputText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return codexMessageText(value);
  const obj = object(value);
  if (obj) {
    if (typeof obj.output === 'string') return obj.output;
    if (typeof obj.text === 'string') return obj.text;
    try { return JSON.stringify(obj); } catch { return ''; }
  }
  return '';
}

/** Read-only, bounded transcript preview from a Codex subagent's rollout JSONL. */
export async function readCodexSubagentHistory(
  configDir: string,
  conversationId: string,
  opts: { threadId?: string; maxEvents?: number; running?: boolean } = {},
): Promise<SubagentHistory> {
  if (
    typeof conversationId !== 'string'
    || !conversationId
    || conversationId === '.'
    || conversationId === '..'
    || conversationId.includes('..')
    || /[\\/\0]/.test(conversationId)
    || !CODEX_CHILD_ID.test(conversationId)
  ) {
    return { events: [], truncated: false, unavailable: 'invalid_id' };
  }
  const located = await locateCodexRolloutFile(configDir, conversationId);
  const rolloutPath = located.path;
  if (!rolloutPath) return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  try {
    const st = await lstat(rolloutPath);
    if (!st.isFile()) return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  } catch {
    return { events: [], truncated: false, unavailable: 'transcript_not_found' };
  }

  const maxEvents = Math.max(1, Math.min(1000, opts.maxEvents ?? MAX_CODEX_HISTORY_EVENTS));
  const threadId = opts.threadId ?? conversationId;
  // Bounded ring buffer: cap retained events in memory during streaming parse.
  const ring = new Array<StoredEvent | undefined>(maxEvents);
  let ringHead = 0;
  let ringCount = 0;
  let totalEvents = 0;
  let turnIndex = 0;
  let currentTurnId: string | null = null;
  let lastTs = new Date(0).toISOString();
  let lastAssistantText = '';
  let sawEventMsgUser = false;
  let wrongSession = false;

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
    lastAssistantText = '';
  };

  const startTurn = (text: string, ts: string) => {
    closeTurn(ts);
    turnIndex++;
    currentTurnId = `subagent-turn-${turnIndex}`;
    lastAssistantText = '';
    push('turn.started', { text: clampCodexText(text, MAX_CODEX_TEXT_CHARS), imported: true }, ts);
  };

  const emitAssistant = (text: string, ts: string) => {
    const trimmed = text.trim();
    if (!trimmed || trimmed === lastAssistantText) return;
    if (!currentTurnId) startTurn('', ts);
    lastAssistantText = trimmed;
    push('message.delta', { text: clampCodexText(trimmed, MAX_CODEX_TEXT_CHARS) }, ts);
  };

  const compressed = rolloutPath.endsWith('.zst');
  const source = createReadStream(rolloutPath, { highWaterMark: 64 * 1024 });
  const zstd = compressed ? createZstdDecompress() : null;
  const bounded = boundedLineTransform(compressed ? MAX_DECOMPRESSED_ROLLOUT_BYTES : undefined);
  if (zstd) {
    source.pipe(zstd).pipe(bounded);
    source.on('error', error => { zstd.destroy(error); bounded.destroy(error); });
    zstd.on('error', error => bounded.destroy(error));
  } else {
    source.pipe(bounded);
    source.on('error', error => bounded.destroy(error));
  }
  const lines = createInterface({ input: bounded, crlfDelay: Infinity });
  try {
    for await (const line of lines) {
      if (!line.trim()) continue;
      let record: Record<string, any> | null;
      try { record = object(JSON.parse(line)); } catch { continue; }
      if (!record) continue;
      const payload = object(record.payload) ?? {};
      const ts = timestampOf(record, payload) ?? lastTs;
      lastTs = ts;

      if (record.type === 'session_meta') {
        const id = payload.id;
        if (typeof id === 'string' && id.length > 0 && id !== conversationId) {
          wrongSession = true;
          break;
        }
        continue;
      }

      if (record.type === 'event_msg') {
        const type = typeof payload.type === 'string' ? payload.type : '';
        if (type === 'user_message' && typeof payload.message === 'string' && payload.message.trim()) {
          sawEventMsgUser = true;
          startTurn(payload.message, ts);
        } else if (type === 'agent_message' && typeof payload.message === 'string') {
          emitAssistant(payload.message, ts);
        } else if ((type === 'agent_reasoning' || type === 'reasoning') && typeof (payload.text ?? payload.message) === 'string') {
          const text = String(payload.text ?? payload.message).trim();
          if (text) {
            if (!currentTurnId) startTurn('', ts);
            push('reasoning.delta', { text: clampCodexText(text, MAX_CODEX_TEXT_CHARS) }, ts);
          }
        } else if (type === 'task_complete' || type === 'turn_complete') {
          closeTurn(ts);
        }
        continue;
      }

      if (record.type === 'response_item') {
        const type = typeof payload.type === 'string' ? payload.type : '';
        if (type === 'message') {
          const text = codexMessageText(payload.content);
          if (payload.role === 'assistant') {
            emitAssistant(text, ts);
          } else if (payload.role === 'user' && !sawEventMsgUser && !currentTurnId && text) {
            startTurn(text, ts);
          }
        } else if (type === 'reasoning') {
          const summary = codexMessageText(payload.summary);
          if (summary) {
            if (!currentTurnId) startTurn('', ts);
            push('reasoning.delta', { text: clampCodexText(summary, MAX_CODEX_TEXT_CHARS) }, ts);
          }
        } else if (type === 'function_call' || type === 'custom_tool_call') {
          const name = typeof payload.name === 'string' && payload.name ? payload.name : 'tool';
          const callId = safeCallId(payload.call_id ?? payload.callId ?? payload.id) ?? `codex-call-${totalEvents}`;
          if (!currentTurnId) startTurn('', ts);
          const parsedArgs = parseJsonValue(payload.arguments ?? payload.args);
          let input: Record<string, unknown> | string | undefined;
          let cmdTitle = '';
          if (typeof parsedArgs === 'string') {
            input = clampCodexText(parsedArgs, MAX_CODEX_TOOL_ARG_CHARS);
          } else {
            const obj = object(parsedArgs);
            if (obj) {
              const rawCmd = typeof obj.cmd === 'string' ? obj.cmd : typeof obj.command === 'string' ? obj.command : '';
              if (rawCmd.trim()) cmdTitle = rawCmd.trim().split('\n')[0]!.slice(0, 120);
              try {
                const serialized = JSON.stringify(obj);
                input = serialized.length <= MAX_CODEX_TOOL_ARG_CHARS
                  ? obj
                  : clampCodexText(serialized, MAX_CODEX_TOOL_ARG_CHARS);
              } catch {
                input = '[object]';
              }
            }
          }
          const kind = codexToolKind(name);
          push('tool.start', {
            id: callId,
            title: kind === 'execute' && cmdTitle ? cmdTitle : name,
            kind,
            status: 'in_progress',
            tool: name,
            ...(input !== undefined ? { input } : {}),
            content: [],
          }, ts);
        } else if (type === 'function_call_output' || type === 'custom_tool_call_output') {
          const callId = safeCallId(payload.call_id ?? payload.callId);
          if (!callId) continue;
          const output = codexOutputText(payload.output ?? payload.content);
          const statusRaw = String(payload.status ?? '').toLowerCase();
          const status = ['failed', 'error', 'errored'].includes(statusRaw)
            ? 'failed'
            : ['cancelled', 'canceled'].includes(statusRaw)
              ? 'cancelled'
              : 'completed';
          push('tool.end', {
            id: callId,
            status,
            ...(output ? { output: clampCodexText(output, MAX_CODEX_TOOL_OUTPUT_CHARS) } : {}),
          }, ts);
        }
      }
    }
  } catch {
    return { events: [], truncated: false, unavailable: 'transcript_unreadable' };
  } finally {
    lines.close();
    source.unpipe();
    zstd?.unpipe();
    source.destroy();
    zstd?.destroy();
    bounded.destroy();
  }

  if (wrongSession) return { events: [], truncated: false, unavailable: 'session_mismatch' };
  if (!opts.running && currentTurnId) closeTurn(lastTs);

  const truncated = totalEvents > maxEvents;
  const ordered: StoredEvent[] = [];
  for (let i = 0; i < ringCount; i++) {
    const ev = ring[(ringHead + i) % maxEvents];
    if (ev) ordered.push(ev);
  }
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
