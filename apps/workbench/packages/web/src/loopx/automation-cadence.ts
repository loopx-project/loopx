import type { Thread } from '../api';
import { getLoopxHostId, loopxApiPath } from './host-url';

/** Goal-only projection of the existing quota owner. No scheduler or admission decisions here. */
export interface GoalCadence {
  hostId: string | null; goalId: string; revision: number; minutes: number | null;
}
interface Change {
  goal_id: string; agent_id: null; automation_id: null; min_interval_minutes: number;
  expected_revision: number; owner_reference: string; approve_reduction: boolean;
}
export interface CadencePreview { read: GoalCadence; change: Change; previewRevision: string }
const object = (v: unknown): Record<string, unknown> | null => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : null;
const integer = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
export function parseGoalCadence(data: unknown, goalId: string, hostId: string | null): GoalCadence {
  const d = object(data);
  if (!d || d.ok !== true || d.schema_version !== 'chat_automation_cadence_v0' || d.goal_id !== goalId
    || d.agent_id !== null || d.automation_id !== null || !integer(d.configuration_revision)
    || !integer(d.min_interval_minutes) || d.min_interval_minutes > 525600 || !Array.isArray(d.sources)
    || d.sources.length > 1) throw new Error('Invalid Goal interval readback');
  const rule = d.sources.length ? object(d.sources[0]) : null;
  if (d.sources.length && (!rule || rule.agent_id !== null || rule.automation_id !== null
    || rule.min_interval_minutes !== d.min_interval_minutes || !integer(rule.revision)
    || rule.revision > d.configuration_revision)) throw new Error('Invalid Goal interval source');
  if ((!rule && d.min_interval_minutes !== 0) || d.enabled !== (d.min_interval_minutes > 0)) throw new Error('Invalid Goal interval state');
  return { hostId, goalId, revision: d.configuration_revision, minutes: rule ? d.min_interval_minutes : null };
}
async function request(token: string | undefined, read: Pick<GoalCadence, 'hostId' | 'goalId'>, suffix: string, body?: object) {
  if (getLoopxHostId() !== read.hostId) throw new Error('Selected machine changed. Reload the original target.');
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/automation-cadence${suffix}`, read.hostId), {
    method: body ? 'POST' : 'GET', signal: AbortSignal.timeout(20_000),
    headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const data = object(await response.json());
  if (getLoopxHostId() !== read.hostId) throw new Error('Selected machine changed. Reload the original target.');
  if (!response.ok || !data || data.ok !== true) throw new Error(typeof data?.error === 'string' ? data.error : `HTTP ${response.status}`);
  return data;
}
export async function readGoalCadence(token: string | undefined, goalId: string, hostId: string | null): Promise<GoalCadence> {
  return parseGoalCadence(await request(token, { goalId, hostId }, `?goal_id=${encodeURIComponent(goalId)}`), goalId, hostId);
}
export async function previewGoalCadence(token: string | undefined, read: GoalCadence, minutes: number, approveReduction: boolean): Promise<CadencePreview> {
  if (!integer(minutes) || minutes > 525600 || (minutes < (read.minutes ?? 0) && !approveReduction)) throw new Error('Confirm any reduction before previewing.');
  const change: Change = { goal_id: read.goalId, agent_id: null, automation_id: null, min_interval_minutes: minutes,
    expected_revision: read.revision, owner_reference: 'Owner-confirmed Workbench Goal interval', approve_reduction: approveReduction };
  const data = await request(token, read, '/preview', change);
  const proposed = parseGoalCadence(data, read.goalId, read.hostId);
  if (data.written !== false || proposed.revision !== read.revision + 1 || proposed.minutes !== minutes
    || typeof data.preview_revision !== 'string' || !data.preview_revision) throw new Error('Interval preview did not match. Reload before editing.');
  return { read, change, previewRevision: data.preview_revision };
}
export async function applyGoalCadence(token: string | undefined, plan: CadencePreview): Promise<GoalCadence> {
  const data = await request(token, plan.read, '/apply', { ...plan.change, preview_revision: plan.previewRevision });
  const applied = parseGoalCadence(data, plan.read.goalId, plan.read.hostId);
  if (data.written !== true || data.readback_verified !== true || applied.revision !== plan.read.revision + 1
    || applied.minutes !== plan.change.min_interval_minutes) throw new Error('Write not verified. Reload before editing.');
  const current = await readGoalCadence(token, plan.read.goalId, plan.read.hostId);
  if (current.revision !== applied.revision || current.minutes !== applied.minutes) throw new Error('Interval changed during readback. Reload before editing.');
  return current;
}

/** Only the daemon's existing binding, in the explicitly selected machine's list. */
export function isWritableCadenceThread(thread: Thread | undefined, goalId: string): thread is Thread {
  return !!thread && !thread.archivedAt && !thread.loopxInfo?.missing
    && thread.loopx?.goalId === goalId
    && (thread.loopx.permission === 'workspace_auto' || thread.loopx.permission === 'full_access');
}

/** Per-page operation ownership, not a read cache or an authorization grant.
 * Keep only an opaque pending marker across view unmounts. Authentication, actual
 * host and explicitly selected binding all participate; API object identity does
 * not, since switching away and back can recreate it. Nothing is persisted.
 */
export function cadenceWriteScope(token: string | undefined, hostId: string | null, goalId: string, threadId: string | null | undefined): string {
  return JSON.stringify([token ?? null, hostId, goalId, threadId ?? null]);
}
type WriteListener = (owner: symbol | null) => void;
const pendingWrites = new Map<string, symbol>();
const writeListeners = new Map<string, Set<WriteListener>>();
export function cadenceWritePending(scope: string): boolean { return pendingWrites.has(scope); }
export function observeCadenceWrite(scope: string, listener: WriteListener): () => void {
  let listeners = writeListeners.get(scope);
  if (!listeners) { listeners = new Set(); writeListeners.set(scope, listeners); }
  listeners.add(listener);
  listener(pendingWrites.get(scope) ?? null);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) writeListeners.delete(scope);
  };
}
/** The owner lasts through POST and its independent GET, even without observers.
 * Completion only invalidates other views; it never distributes readback data.
 * Rejection (including ambiguous transport loss) also requires a fresh read.
 */
export async function runCadenceWrite<T>(scope: string, owner: symbol, write: () => Promise<T>): Promise<T> {
  if (pendingWrites.has(scope)) throw new Error('A confirmed interval write is pending. Reload after it settles.');
  pendingWrites.set(scope, owner);
  for (const listener of writeListeners.get(scope) ?? []) listener(owner);
  try { return await write(); }
  finally {
    if (pendingWrites.get(scope) === owner) {
      pendingWrites.delete(scope);
      for (const listener of writeListeners.get(scope) ?? []) listener(null);
    }
  }
}
