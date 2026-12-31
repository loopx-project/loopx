import {
  conversationIdOf,
  isAsyncSubagentHost,
  isSubagentSpawnTool,
  normalizeSubagentToolName,
  sanitizeSubagentLabel,
  type ObservedHostSubagent,
  type ObservedHostSubagentStatus,
} from '../../../daemon/src/subagent-tool';
import { t } from '../i18n';
import type { DispatchedAgentEntry, DispatchedAgentState } from './goal-dispatch-activity';
import type { ManagerWorkStep } from './manager-steps';
import type { OriginalConversation } from './original-conversations';

export interface SubagentTurnWindow {
  startedAt?: string | null;
  endedAt?: string | null;
}

export interface ParsedSubagentStepMeta {
  toolName: string;
  role?: string;
  model?: string;
  typeName?: string;
  conversationId?: string;
}

export type InlineSubagentStatus = ObservedHostSubagentStatus | 'launched';

export interface ManagedSessionSubagentsResponse {
  bySession: Record<string, ObservedHostSubagent[]>;
  observedSessionIds: string[];
  sessionMeta: Record<string, { goalId: string | null; managedAgentId: string | null }>;
  complete?: boolean;
}

export type ManagedSubagentsStatus = 'idle' | 'ok' | 'incomplete' | 'error';

export const MAX_MANAGED_SUBAGENT_RETRIES = 4;
export const MANAGED_SUBAGENT_RETRY_BASE_MS = 3_000;
export const MANAGED_SUBAGENT_RETRY_MAX_MS = 30_000;

export function managedSubagentRetryDelayMs(failures: number): number {
  if (failures <= 0) return MANAGED_SUBAGENT_RETRY_BASE_MS;
  return Math.min(
    MANAGED_SUBAGENT_RETRY_MAX_MS,
    MANAGED_SUBAGENT_RETRY_BASE_MS * (2 ** Math.min(failures - 1, 4)),
  );
}

const ASYNC_MANAGED_IDS = new Set(['agy', 'agy-cli', 'antigravity', 'codex', 'codex-cli']);

function isAsyncIdentifier(value: string | null | undefined): boolean {
  const normalized = value?.trim().toLowerCase() ?? '';
  if (!normalized) return false;
  return ASYNC_MANAGED_IDS.has(normalized) || isAsyncSubagentHost(normalized);
}

/** True when a LoopX managed session runs on an async subagent host (Antigravity / Codex). */
export function isAsyncSubagentManagedSession(
  session: Pick<OriginalConversation, 'agentId' | 'executorId'> | null | undefined,
): boolean {
  if (!session) return false;
  return isAsyncIdentifier(session.executorId) || isAsyncIdentifier(session.agentId);
}

/** Extract the final tool segment from a TurnStep title (e.g. "ns · default_api:invoke_subagent" -> "invoke_subagent"). */
export function stepToolName(title: string): string {
  const dotParts = title.trim().split(/\s*·\s*/);
  const segment = (dotParts[dotParts.length - 1] ?? title).trim();
  const slashIdx = segment.lastIndexOf('/');
  const afterSlash = slashIdx >= 0 ? segment.slice(slashIdx + 1) : segment;
  const colonIdx = afterSlash.lastIndexOf(':');
  return (colonIdx >= 0 ? afterSlash.slice(colonIdx + 1) : afterSlash).trim();
}

export function isSubagentSpawnStep(step: Pick<ManagerWorkStep, 'kind' | 'title'>): boolean {
  if (step.kind !== 'tool') return false;
  return isSubagentSpawnTool(normalizeSubagentToolName(step.title));
}

function cleanModelLabel(value: unknown): string | undefined {
  const label = sanitizeSubagentLabel(value, 64);
  if (!label) return undefined;
  if (label.length > 64 || /\n/.test(label)) return undefined;
  return label;
}

function applyField(out: ParsedSubagentStepMeta, rawKey: string, rawValue: unknown): void {
  const key = rawKey.trim().toLowerCase().replace(/[^a-z0-9]/g, '');
  if (key === 'role' || key === 'nickname') {
    const role = sanitizeSubagentLabel(rawValue, 80);
    if (role && !out.role) out.role = role;
  } else if (key === 'model') {
    const model = cleanModelLabel(rawValue);
    if (model && !out.model) out.model = model;
  } else if (key === 'typename' || key === 'agenttype' || key === 'subagenttype') {
    const typeName = sanitizeSubagentLabel(rawValue, 40);
    if (typeName && !out.typeName) out.typeName = typeName;
  } else if (key === 'conversationid' || key === 'agentid') {
    const id = conversationIdOf({ conversationId: rawValue });
    if (id && !out.conversationId) out.conversationId = id;
  }
}

/**
 * Extract compact, prompt-free display metadata from an `invoke_subagent` ManagerWorkStep.
 * Deliberately ignores Prompt/prompt/message fields so raw instructions never leak into cards.
 */
export function parseSubagentStepDetail(step: Pick<ManagerWorkStep, 'title' | 'detail'>): ParsedSubagentStepMeta {
  const meta: ParsedSubagentStepMeta = { toolName: stepToolName(step.title) };
  const detail = step.detail?.trim() ?? '';
  if (!detail) return meta;

  if (detail.startsWith('{') && detail.endsWith('}')) {
    try {
      const parsed = JSON.parse(detail) as Record<string, unknown>;
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        for (const [key, value] of Object.entries(parsed)) {
          applyField(meta, key, value);
        }
        return meta;
      }
    } catch {
      // Fall through to line/pair parsing.
    }
  }

  const segments = detail.split(/\r?\n|\s+·\s+/).map(s => s.trim()).filter(Boolean);
  for (const segment of segments) {
    const match = /^([A-Za-z][A-Za-z0-9_ -]{0,32})\s*[:=]\s*(.+)$/.exec(segment);
    if (!match) continue;
    const rawValue = match[2]!.trim().replace(/^["']|["']$/g, '');
    applyField(meta, match[1]!, rawValue);
  }
  if (!meta.conversationId) {
    const foundId = conversationIdOf(detail);
    if (foundId) meta.conversationId = foundId;
  }
  return meta;
}

function normalizeMatchKey(value: string | undefined): string {
  return (value ?? '').trim().toLowerCase().replace(/\s+/g, ' ');
}

const TURN_WINDOW_PRE_MS = 10_000;
const TURN_WINDOW_POST_MS = 30_000;

function rowInTurnWindow(row: ObservedHostSubagent, window?: SubagentTurnWindow): boolean {
  if (!window) return true;
  const rowMs = Date.parse(row.startedAt ?? '');
  if (!Number.isFinite(rowMs)) return true;
  const startMs = Date.parse(window.startedAt ?? '');
  const endMs = Date.parse(window.endedAt ?? '');
  if (Number.isFinite(startMs) && rowMs < startMs - TURN_WINDOW_PRE_MS) return false;
  if (Number.isFinite(endMs) && rowMs > endMs + TURN_WINDOW_POST_MS) return false;
  return true;
}

/**
 * Match inline `invoke_subagent` steps to daemon-observed host subagents:
 * 1. Exact `conversationId` match (when present in step detail).
 * 2. Exact `callId` match (`step.id === row.callId`).
 * 3. Safe unique-role fallback ONLY when exactly one unmatched step and one
 *    unmatched observed row (within the optional turn window) share the exact
 *    normalized role (and compatible typeName).
 */
export function matchSubagentSteps(
  steps: readonly Pick<ManagerWorkStep, 'id' | 'kind' | 'title' | 'detail'>[],
  observedRows: readonly ObservedHostSubagent[] = [],
  turnWindow?: SubagentTurnWindow,
): Map<string, ObservedHostSubagent> {
  const matched = new Map<string, ObservedHostSubagent>();
  if (!observedRows.length) return matched;
  const spawnSteps = steps.filter(isSubagentSpawnStep);
  if (!spawnSteps.length) return matched;

  const parsedByStep = new Map(spawnSteps.map(step => [step.id, parseSubagentStepDetail(step)]));
  const usedRows = new Set<number>();

  // 1. Exact conversationId match.
  for (const step of spawnSteps) {
    const convId = parsedByStep.get(step.id)?.conversationId;
    if (!convId) continue;
    const rowIdx = observedRows.findIndex((row, i) => !usedRows.has(i) && row.conversationId === convId);
    if (rowIdx >= 0) {
      matched.set(step.id, observedRows[rowIdx]!);
      usedRows.add(rowIdx);
    }
  }

  // 2. Exact callId match.
  for (const step of spawnSteps) {
    if (matched.has(step.id)) continue;
    const rowIdx = observedRows.findIndex((row, i) => !usedRows.has(i) && row.callId === step.id);
    if (rowIdx >= 0) {
      matched.set(step.id, observedRows[rowIdx]!);
      usedRows.add(rowIdx);
    }
  }

  // 3. Unique unmatched role fallback (prevents cross-matching duplicate sibling roles
  //    and never rebinds a step that already carries a resolved conversationId).
  const unmatchedSteps = spawnSteps.filter(
    step => !matched.has(step.id) && !parsedByStep.get(step.id)?.conversationId,
  );
  const stepRoleCounts = new Map<string, number>();
  for (const step of unmatchedSteps) {
    const roleKey = normalizeMatchKey(parsedByStep.get(step.id)?.role);
    if (!roleKey) continue;
    stepRoleCounts.set(roleKey, (stepRoleCounts.get(roleKey) ?? 0) + 1);
  }
  const rowRoleCounts = new Map<string, number>();
  observedRows.forEach((row, i) => {
    if (usedRows.has(i) || !rowInTurnWindow(row, turnWindow)) return;
    const roleKey = normalizeMatchKey(row.role);
    if (!roleKey) return;
    rowRoleCounts.set(roleKey, (rowRoleCounts.get(roleKey) ?? 0) + 1);
  });

  for (const step of unmatchedSteps) {
    const parsed = parsedByStep.get(step.id)!;
    const roleKey = normalizeMatchKey(parsed.role);
    if (!roleKey || stepRoleCounts.get(roleKey) !== 1 || rowRoleCounts.get(roleKey) !== 1) continue;
    const typeKey = normalizeMatchKey(parsed.typeName);
    const rowIdx = observedRows.findIndex((row, i) => {
      if (usedRows.has(i) || !rowInTurnWindow(row, turnWindow)) return false;
      if (normalizeMatchKey(row.role) !== roleKey) return false;
      const rowType = normalizeMatchKey(row.typeName);
      return !typeKey || !rowType || typeKey === rowType;
    });
    if (rowIdx >= 0) {
      matched.set(step.id, observedRows[rowIdx]!);
      usedRows.add(rowIdx);
    }
  }

  return matched;
}

/** Honest status for an inline subagent card — never fabricates completion when unobserved. */
export function resolveInlineSubagentStatus(
  step: Pick<ManagerWorkStep, 'state'>,
  observed: ObservedHostSubagent | undefined,
): InlineSubagentStatus {
  if (observed) return observed.status;
  if (step.state === 'failed') return 'failed';
  return 'launched';
}

/** Convert an inline subagent step + optional observed row into a SubagentPeek-compatible entry. */
export function buildInlineSubagentEntry(
  goalId: string,
  coreSessionId: string,
  step: Pick<ManagerWorkStep, 'id' | 'title' | 'detail' | 'state'>,
  observed?: ObservedHostSubagent,
): DispatchedAgentEntry {
  const parsed = parseSubagentStepDetail(step);
  const status = resolveInlineSubagentStatus(step, observed);
  const state: DispatchedAgentState = status === 'launched' ? 'dispatched' : status;
  const role = sanitizeSubagentLabel(observed?.role ?? parsed.role, 80) ?? null;
  const typeName = sanitizeSubagentLabel(observed?.typeName ?? parsed.typeName, 40) ?? null;
  const conversationId = observed?.conversationId ?? parsed.conversationId ?? null;
  const displayName = role || typeName || parsed.toolName || t('loopx.subagentCard.defaultRole');
  const live = state === 'running' || state === 'dispatched';
  return {
    id: `managed:${coreSessionId}:${conversationId ?? observed?.callId ?? step.id}`,
    goalId,
    agentId: observed?.callId ?? step.id,
    displayName,
    role,
    hostSurface: null,
    source: 'host_subagent',
    state,
    active: live,
    live,
    summary: null,
    updatedAt: observed?.updatedAt ?? observed?.startedAt ?? null,
    conversationId,
    requestId: null,
    parentThreadId: null,
    parentSessionId: coreSessionId,
    parentAgentId: null,
    target: {
      kind: 'host_subagent',
      threadId: coreSessionId,
      conversationId,
      source: 'managed_session',
    },
  };
}

/** Project daemon-observed managed session subagents by Goal ID for the Loop sidebar. */
export function buildManagedSubagentEntries(
  response: ManagedSessionSubagentsResponse | undefined,
  sessions: readonly OriginalConversation[],
): Map<string, DispatchedAgentEntry[]> {
  const out = new Map<string, DispatchedAgentEntry[]>();
  if (!response) return out;
  const byId = new Map(sessions.map(session => [session.sessionId, session]));
  for (const [coreSessionId, rows] of Object.entries(response.bySession)) {
    const meta = response.sessionMeta?.[coreSessionId];
    const session = byId.get(coreSessionId);
    const goalId = meta?.goalId ?? session?.goalId;
    if (!goalId || !rows.length) continue;
    const parentAgentId = meta?.managedAgentId ?? session?.agentId ?? null;
    const list = out.get(goalId) ?? [];
    for (const row of rows) {
      const role = sanitizeSubagentLabel(row.role, 80) ?? null;
      const typeName = sanitizeSubagentLabel(row.typeName, 40) ?? null;
      const conversationId = row.conversationId ?? null;
      const displayName = role || typeName || t('loopx.subagentCard.defaultRole');
      const live = row.status === 'running';
      list.push({
        id: `managed:${coreSessionId}:${conversationId ?? row.callId}`,
        goalId,
        agentId: row.callId,
        displayName,
        role,
        hostSurface: null,
        source: 'host_subagent',
        state: row.status,
        active: live,
        live,
        summary: null,
        updatedAt: row.updatedAt ?? row.startedAt ?? null,
        conversationId,
        requestId: null,
        parentThreadId: null,
        parentSessionId: coreSessionId,
        parentAgentId,
        target: {
          kind: 'host_subagent',
          threadId: coreSessionId,
          conversationId,
          source: 'managed_session',
        },
      });
    }
    out.set(goalId, list);
  }
  return out;
}

type DedupeableSubagentRow = Pick<DispatchedAgentEntry, 'conversationId' | 'agentId' | 'id' | 'parentSessionId' | 'parentThreadId' | 'target'> & {
  callId?: string | null;
};

function parentScopeOf(row: Pick<DedupeableSubagentRow, 'parentSessionId' | 'parentThreadId' | 'target'>): string {
  const session = row.parentSessionId?.trim();
  if (session) return session;
  const thread = row.parentThreadId?.trim();
  if (thread) return thread;
  if (row.target?.kind === 'host_subagent') {
    const targetId = row.target.threadId?.trim();
    if (targetId) return targetId;
  }
  return '';
}

function dedupeKeysOf(row: DedupeableSubagentRow): { convKey: string | null; callKey: string | null; idKey: string | null } {
  const conv = row.conversationId?.trim();
  const call = row.callId?.trim() || row.agentId?.trim() || '';
  const id = row.id.trim();
  const scope = parentScopeOf(row);
  return {
    convKey: conv ? `conv:${conv}` : null,
    callKey: call ? `call:${scope}:${call}` : null,
    idKey: id ? `id:${scope}:${id}` : null,
  };
}

/** Dedupe key preferring global conversationId, then parent-scoped callId/agentId, then parent-scoped entry id. */
export function hostSubagentDedupeKey(row: DedupeableSubagentRow): string {
  const { convKey, callKey, idKey } = dedupeKeysOf(row);
  return convKey ?? callKey ?? idKey ?? 'id:';
}

/**
 * Merge thread-observed and managed-session subagents without cross-session collisions,
 * empty-string fallthrough bugs, or duplicate call-only + conversationId rows.
 */
export function mergeHostSubagentsByGoal(
  threadSubagentsByGoal: ReadonlyMap<string, readonly DispatchedAgentEntry[]>,
  managedSubagentsByGoal: ReadonlyMap<string, readonly DispatchedAgentEntry[]>,
): Map<string, DispatchedAgentEntry[]> {
  const merged = new Map<string, DispatchedAgentEntry[]>();
  for (const [goalId, rows] of threadSubagentsByGoal) {
    merged.set(goalId, [...rows]);
  }
  for (const [goalId, managedRows] of managedSubagentsByGoal) {
    const existing = merged.get(goalId) ?? [];
    const next: DispatchedAgentEntry[] = [];
    const byConv = new Map<string, number>();
    const byCall = new Map<string, number>();
    const byId = new Map<string, number>();
    const registerKeys = (idx: number, keys: ReturnType<typeof dedupeKeysOf>) => {
      if (keys.convKey) byConv.set(keys.convKey, idx);
      if (keys.callKey) byCall.set(keys.callKey, idx);
      if (!keys.convKey && !keys.callKey && keys.idKey) byId.set(keys.idKey, idx);
    };
    const insert = (row: DispatchedAgentEntry) => {
      const keys = dedupeKeysOf(row);
      const byCallIdx = keys.callKey ? byCall.get(keys.callKey) : undefined;
      // Multi-receiver spawns can share callId with distinct conversationIds; only match via
      // callKey when at least one side lacks a conversationId.
      const callMatchIdx = byCallIdx !== undefined
        && (!keys.convKey || !dedupeKeysOf(next[byCallIdx]!).convKey)
        ? byCallIdx
        : undefined;
      const matchIdx = (keys.convKey ? byConv.get(keys.convKey) : undefined)
        ?? callMatchIdx
        ?? (!keys.convKey && !keys.callKey && keys.idKey ? byId.get(keys.idKey) : undefined);
      if (matchIdx === undefined) {
        const idx = next.length;
        next.push(row);
        registerKeys(idx, keys);
        return;
      }
      const current = next[matchIdx]!;
      const currentKeys = dedupeKeysOf(current);
      if (!currentKeys.convKey && keys.convKey) {
        next[matchIdx] = row;
      }
      registerKeys(matchIdx, currentKeys);
      registerKeys(matchIdx, keys);
    };
    for (const row of existing) insert(row);
    for (const row of managedRows) insert(row);
    merged.set(goalId, next);
  }
  return merged;
}
