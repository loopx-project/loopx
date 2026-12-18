import { getLoopxHostId } from './host-url';
import { createGoalTodoOneClick } from './tasks';
import { t } from '../i18n';
import {
  OriginalTaskDeclined,
  originalTaskTurn,
  readManagedDirectory,
  type OriginalConversation,
} from './original-conversations';

export interface InlineDispatchBinding {
  goalId?: string | null;
  managedAgentId?: string | null;
  goalInstanceId?: string | null;
  permission?: string | null;
  managedLaunch?: { sessionId?: string | null } | null;
  handoff?: { phase?: string | null; sessionId?: string | null } | null;
}

export type InlineDispatchErrorCode =
  | 'no_goal'
  | 'no_agent'
  | 'read_only'
  | 'text_too_long'
  | 'no_session'
  | 'ambiguous_session'
  | 'instance_changed'
  | 'todo_missing'
  | 'start_unavailable'
  | 'host_changed';

export class InlineDispatchError extends Error {
  constructor(readonly code: InlineDispatchErrorCode) {
    super(code);
    this.name = 'InlineDispatchError';
  }
}

export function inlineDispatchErrorMessage(cause: unknown): string {
  const code = cause instanceof InlineDispatchError ? cause.code : null;
  if (code === 'host_changed') return t('dispatch.error.hostChanged');
  if (code === 'text_too_long') return t('dispatch.error.textTooLong');
  if (code === 'no_agent' || code === 'no_goal') return t('dispatch.error.noAgent');
  if (code === 'read_only') return t('dispatch.error.readOnly');
  if (code === 'no_session' || code === 'ambiguous_session') return t('dispatch.error.session');
  if (code === 'instance_changed') return t('dispatch.error.instance');
  if (code === 'start_unavailable') return t('dispatch.error.startUnavailable');
  if (cause instanceof Error && cause.message.trim()) return cause.message;
  return t('dispatch.error.generic');
}

/** The local thread's explicit Core receiver, when a completed handoff or launch recorded one. */
export function explicitCoreSessionId(binding: InlineDispatchBinding): string | null {
  const handoff = binding.handoff;
  if (handoff?.phase === 'completed' && handoff.sessionId?.trim()) return handoff.sessionId.trim();
  return binding.managedLaunch?.sessionId?.trim() || null;
}

export function canDispatchInline(binding: InlineDispatchBinding | null | undefined): boolean {
  return Boolean(binding?.goalId && binding?.managedAgentId && binding.permission !== 'read_only');
}

/**
 * Resolve the exact member conversation to advance. A local Workbench thread does not carry a
 * verified Core session id, so an unmarked thread is accepted only when the Goal has exactly one
 * live member Session. Multiple candidates require an explicit launch/handoff pointer.
 */
export function selectInlineDispatchTarget(
  rows: readonly OriginalConversation[],
  directoryInstance: string | null,
  binding: InlineDispatchBinding,
): OriginalConversation {
  if (binding.goalInstanceId && directoryInstance && binding.goalInstanceId !== directoryInstance) {
    throw new InlineDispatchError('instance_changed');
  }
  const explicit = explicitCoreSessionId(binding);
  if (explicit) {
    const target = rows.find(row => row.sessionId === explicit);
    if (!target) throw new InlineDispatchError('no_session');
    if (binding.goalInstanceId && target.instance && binding.goalInstanceId !== target.instance) {
      throw new InlineDispatchError('instance_changed');
    }
    return target;
  }
  if (rows.length === 1) return rows[0]!;
  if (rows.length === 0) throw new InlineDispatchError('no_session');
  throw new InlineDispatchError('ambiguous_session');
}

interface PendingAttempt {
  text: string;
  todo: string;
  operation: string;
}

function pendingKey(hostId: string | null, target: OriginalConversation): string {
  return JSON.stringify([
    'loopx.inlineDispatch', hostId, target.goalId, target.agentId, target.instance, target.sessionId,
  ]);
}

const MAX_PENDING_PER_CONVERSATION = 8;

function validPending(value: Partial<PendingAttempt> | undefined | null): PendingAttempt | null {
  if (!value || typeof value.text !== 'string' || !value.text
    || typeof value.todo !== 'string' || !value.todo
    || typeof value.operation !== 'string' || !/^[\w.:-]{1,100}$/.test(value.operation)) return null;
  return { text: value.text, todo: value.todo, operation: value.operation };
}

function parsePending(raw: string): PendingAttempt[] {
  const value: unknown = JSON.parse(raw);
  // Accept the original single-object record as well as the current per-conversation list.
  const rows = Array.isArray(value) ? value
    : value && typeof value === 'object' && Array.isArray((value as { attempts?: unknown }).attempts)
      ? (value as { attempts: unknown[] }).attempts : [value];
  return rows.map(row => validPending(row as Partial<PendingAttempt>)).filter((row): row is PendingAttempt => row !== null);
}

// A blocked or full sessionStorage must not make an uncertain native-turn response create a second
// Todo when the user retries in this page. Keep the fallback per Storage object so separate browser
// contexts do not inherit attempts; reload recovery still depends on sessionStorage.
interface PendingMemory {
  attempts: Map<string, PendingAttempt[]>;
  /** Keys whose newest rows could not be persisted and must be read from memory. */
  dirtyKeys: Set<string>;
}
const memoryPending = new WeakMap<object, PendingMemory>();
const unavailableStorageMemory: PendingMemory = { attempts: new Map(), dirtyKeys: new Set() };
function memoryForStorage(storage: object): PendingMemory {
  let memory = memoryPending.get(storage);
  if (!memory) {
    memory = { attempts: new Map(), dirtyKeys: new Set() };
    memoryPending.set(storage, memory);
  }
  return memory;
}
function currentMemory(): PendingMemory {
  // Even reading the global getter can throw SecurityError in hardened browser configurations.
  try { return memoryForStorage(sessionStorage); } catch { return unavailableStorageMemory; }
}

function findPending(rows: readonly PendingAttempt[] | undefined, text: string): PendingAttempt | null {
  if (!rows) return null;
  for (let index = rows.length - 1; index >= 0; index--) {
    if (rows[index]!.text === text) return rows[index]!;
  }
  return null;
}

function readAllPending(key: string): PendingAttempt[] {
  const memory = currentMemory();
  // A failed write leaves newer rows in memory even when getItem still returns the older value.
  // Once a later write for this key succeeds, storage becomes authoritative again.
  if (!memory.dirtyKeys.has(key)) {
    try {
      const raw = sessionStorage.getItem(key);
      if (raw) {
        const rows = parsePending(raw);
        memory.attempts.set(key, rows);
        return rows;
      }
      memory.attempts.delete(key);
      return [];
    } catch {
      // Unreadable storage: use this page's last known rows below.
    }
  }
  return memory.attempts.get(key) ?? [];
}

function readPending(key: string, text: string): PendingAttempt | null {
  return findPending(readAllPending(key), text);
}

function persistPending(key: string, rows: PendingAttempt[]): void {
  const memory = currentMemory();
  const bounded = rows.slice(-MAX_PENDING_PER_CONVERSATION);
  if (bounded.length) memory.attempts.set(key, bounded);
  else memory.attempts.delete(key);
  try {
    if (bounded.length) sessionStorage.setItem(key, JSON.stringify(bounded));
    else sessionStorage.removeItem(key);
    memory.dirtyKeys.delete(key);
  } catch {
    memory.dirtyKeys.add(key);
  }
}

function savePending(key: string, attempt: PendingAttempt): void {
  const rows = readAllPending(key).filter(row => row.operation !== attempt.operation);
  rows.push(attempt);
  persistPending(key, rows);
}

function clearPending(key: string, operation: string): void {
  persistPending(key, readAllPending(key).filter(row => row.operation !== operation));
}

function newOperationId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `wb-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export interface InlineDispatchResult {
  todoId: string;
  turnId: string;
  status: string;
  /** The verified member conversation the task turn went to, so a caller can open it. */
  target: OriginalConversation;
}

/**
 * Create and assign one Todo, then submit its task turn on the current verified member Session.
 * The same operation id is retained until Core acknowledges the turn, so an uncertain response
 * can be reconciled without creating a second Todo or operation.
 */
export async function dispatchInlineTask(input: {
  token: string | undefined;
  binding: InlineDispatchBinding;
  text: string;
  signal: AbortSignal;
}): Promise<InlineDispatchResult> {
  const { token, binding, signal } = input;
  const goalId = binding.goalId?.trim();
  const agentId = binding.managedAgentId?.trim();
  if (!goalId) throw new InlineDispatchError('no_goal');
  if (!agentId) throw new InlineDispatchError('no_agent');
  if (binding.permission === 'read_only') throw new InlineDispatchError('read_only');
  const text = input.text.trim();
  if (!text || Array.from(text).length > 400) throw new InlineDispatchError('text_too_long');

  // One dispatch belongs to the machine it started on. Its requests name that machine, or are checked
  // against it in the step right before a write, so switching machines cancels the rest of the dispatch.
  const hostId = getLoopxHostId();
  const checkHost = () => {
    if (getLoopxHostId() !== hostId) throw new InlineDispatchError('host_changed');
  };

  try {
    const explicit = explicitCoreSessionId(binding);
    const directory = await readManagedDirectory(
      goalId, agentId, token, signal, hostId, explicit ?? undefined, binding.goalInstanceId ?? undefined,
    );
    const target = selectInlineDispatchTarget(directory.rows, directory.instance, binding);
    const key = pendingKey(hostId, target);
    let attempt = readPending(key, text);

    if (!attempt) {
      // The Todo request binds to the same machine itself, and stops between its two writes on a switch.
      checkHost();
      const created = await createGoalTodoOneClick(token, {
        goalId, text, role: 'agent', claimedBy: agentId,
      }, signal);
      const todoId = created.todo?.todoId;
      if (!todoId) throw new InlineDispatchError('todo_missing');
      attempt = { text, todo: todoId, operation: newOperationId() };
      savePending(key, attempt);
    }

    checkHost();
    const receipt = await originalTaskTurn(
      target, token, signal, { todo: attempt.todo, operation: attempt.operation }, true,
      () => { checkHost(); savePending(key, attempt); },
    );
    // The final response may arrive after the user switched machines. Do not clear the recovery
    // record or report success for a dispatch whose initiating host is no longer selected.
    checkHost();
    if (!receipt?.turnId) throw new InlineDispatchError('start_unavailable');
    clearPending(key, attempt.operation);
    return {
      todoId: attempt.todo,
      turnId: receipt.turnId,
      status: receipt.status,
      target,
    };
  } catch (error) {
    // Whatever a request reported, a dispatch that outlived its machine ended with that change.
    checkHost();
    if (error instanceof InlineDispatchError) throw error;
    if (error instanceof OriginalTaskDeclined) throw new InlineDispatchError('start_unavailable');
    throw error;
  }
}
