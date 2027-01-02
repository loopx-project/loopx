import { lstatSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import type { HandoffCheckpoint } from './handoff-core.js';
import type { PermissionMode } from '../types.js';

/** What a Goal conversation may do. Only an explicit user selection grants full access. */
export const LOOPX_PERMISSIONS = ['read_only', 'workspace_auto', 'full_access'] as const;
export type LoopxPermission = (typeof LOOPX_PERMISSIONS)[number];

export function isLoopxPermission(value: unknown): value is LoopxPermission {
  return LOOPX_PERMISSIONS.some(permission => permission === value);
}

export function exceedsGoalPermission(requested: LoopxPermission, ceiling: LoopxPermission): boolean {
  return LOOPX_PERMISSIONS.indexOf(requested) > LOOPX_PERMISSIONS.indexOf(ceiling);
}

/** Core reviews the Goal workspace. The Workbench binding owns the conversation sandbox. */
const CORE_PERMISSION: Record<LoopxPermission, string> = { read_only: 'read_only', workspace_auto: 'workspace_write_on_confirmation', full_access: 'workspace_write_on_confirmation' };
export const corePermission = (p: LoopxPermission): string => CORE_PERMISSION[p];
export const fromCorePermission = (p: unknown): LoopxPermission | null =>
  p === CORE_PERMISSION.workspace_auto ? 'workspace_auto' : p === CORE_PERMISSION.read_only ? 'read_only' : null;

export interface GoalTitle {
  title: string;
  instance?: string;
}

/**
 * The part of a thread that makes it a LoopX Goal conversation. A thread without a binding is an
 * ordinary conversation and runs exactly as it does in Calli: nothing else in the daemon knows what
 * a Goal is.
 */
export interface LoopxBinding {
  goalId: string;
  /** Core executor endpoint. The registered member may have a different identity. */
  goalAgentId: string;
  /** The core's address of this Agent's conversation channel, kept so a thread can be matched to its Goal. */
  managedAgentId: string | null;
  goalInstanceId: string | null;
  /** The Goal's registered project root, which is also the thread's working directory. */
  workspace: string;
  permission: LoopxPermission;
  /** Older imported sessions keep their native mode until the user changes this binding. */
  permissionChangedAt?: string;
  /** The creation proposal that made this Goal; a retried launch finds its thread again by it. */
  proposalId?: string;
  /** The Goal's name as last read from the core, for lists that cannot ask the core per row. */
  goalTitle?: string;
  /** The core no longer has this Goal. The binding stays, so the conversation keeps its record. */
  goalMissing?: boolean;
  /** How the thread came to be bound: here (`workbench`), through the core's external-session bindings, or by its own text. */
  basis?: 'core' | 'content' | 'workbench';
  source?: string;
  /** A handoff is a pointer to one managed receiver. The original thread remains readable. */
  handoff?: HandoffCheckpoint;
  /** A newly created Goal has no retired source. Its only writer is Core, even after a lost reply. */
  managedLaunch?: { sessionId?: string; confirmed?: boolean };
  canHandoff?: boolean;
  /** Only on live views. Retained checkpoints never hold a service restart. */
  handoffInProgress?: boolean;
  nativeHistory?: boolean;
  /** Read projection only. Null means absent from a complete Core attachment scan. */
  attachedAgentId?: string | null;
}

/** A handoff keeps the registered member even when the executor changes. */
export function managedReceiver(binding: LoopxBinding) {
  const { handoff, managedLaunch, managedAgentId, goalId, goalInstanceId } = binding;
  if (handoff) {
    const { source, sessionId, phase } = handoff;
    if (phase !== 'completed' || !sessionId || !source?.agentId || source.goalId !== goalId
      // A native import has no instance until handoff pins it. An existing pin must agree.
      || (goalInstanceId != null && source.goalInstanceId !== goalInstanceId)
      || (managedAgentId && source.agentId !== managedAgentId)
      || (managedLaunch?.sessionId && managedLaunch.sessionId !== sessionId)) return null;
    return { source, sessionId };
  }
  return managedLaunch?.sessionId && managedAgentId
    ? { source: { goalId, goalInstanceId, agentId: managedAgentId }, sessionId: managedLaunch.sessionId } : null;
}

/** Bindings live in their own file, so removing this adapter leaves the thread store untouched. */
export class LoopxBindings {
  private map = new Map<string, LoopxBinding>();
  private generation = Symbol();
  /** Never write a scan back over a file that could not be fully loaded. */
  readonly degraded: boolean = false;

  /** Changes only when the replacement map becomes visible, including a same-size rebind. */
  get revision(): symbol { return this.generation; }

  constructor(private readonly file: string) {
    try {
      // A dangling link is an existing store, not a new profile.
      if (!lstatSync(file, { throwIfNoEntry: false })) return;
      const raw: unknown = JSON.parse(readFileSync(file, 'utf8'));
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        this.degraded = true;
        return;
      }
      for (const [id, binding] of Object.entries(raw)) {
        if (isBinding(binding)) this.map.set(id, binding);
        else this.degraded = true;
      }
    } catch {
      this.degraded = true;
    }
  }

  get(threadId: string): LoopxBinding | null {
    return this.map.get(threadId) ?? null;
  }

  entries(): Array<[string, LoopxBinding]> {
    return [...this.map];
  }

  threadsOf(goalId: string): string[] {
    return [...this.map].filter(([, b]) => b.goalId === goalId).map(([id]) => id);
  }

  /** An unscoped reader must not borrow a sibling's transcript or model. */
  only(goalId: string) {
    const ids = this.threadsOf(goalId);
    return ids.length === 1 ? { threadId: ids[0], binding: this.map.get(ids[0])! } : undefined;
  }

  /** Never let insertion order pick a new conversation's authority or receiver. */
  joinDefaults(goalId: string) {
    const matches = [...this.map.values()].filter(b => b.goalId === goalId && !b.goalMissing);
    const first = matches[0];
    if (!first || matches.some(b => b.goalInstanceId !== first.goalInstanceId || b.workspace !== first.workspace)) {
      return undefined;
    }
    const permission = matches.reduce((level, b) =>
      exceedsGoalPermission(level, b.permission) ? b.permission : level, first.permission);
    const sameGoalAgent = matches.every(b => b.goalAgentId === first.goalAgentId);
    const sameAgent = sameGoalAgent && matches.every(b => b.managedAgentId === first.managedAgentId);
    return { workspace: first.workspace, goalInstanceId: first.goalInstanceId, permission,
      goalAgentId: sameGoalAgent ? first.goalAgentId : null,
      managedAgentId: sameAgent ? first.managedAgentId : null };
  }

  /** Publish a directory refresh as one change, even if the file was only partially loaded. */
  syncTitles(titles: ReadonlyMap<string, GoalTitle>): string[] {
    const changed: string[] = [];
    let next: Map<string, LoopxBinding> | undefined;
    for (const [id, binding] of this.map) {
      // A directory or rename receipt can arrive before a scan detects ID reuse.
      const update = titles.get(binding.goalId);
      if (!update || binding.goalMissing || binding.goalTitle === update.title) continue;
      if (binding.goalInstanceId && binding.goalInstanceId !== update.instance) continue;
      next ??= new Map(this.map);
      next.set(id, { ...binding, goalTitle: update.title });
      changed.push(id);
    }
    if (next) this.observe(next);
    return changed;
  }

  /** A read must not rewrite a partial file and lose another thread's rejected row. */
  private observe(next: Map<string, LoopxBinding>): void {
    if (!this.degraded) return this.save(next);
    this.publish(next);
  }

  private publish(next: Map<string, LoopxBinding>): void {
    this.map = next;
    this.generation = Symbol();
  }

  observeGoal(threadId: string, title: string | null): boolean {
    const binding = this.map.get(threadId);
    if (!binding || (title === null ? binding.goalMissing : !binding.goalMissing && binding.goalTitle === title)) return false;
    const next = { ...binding };
    if (title === null) next.goalMissing = true;
    else {
      delete next.goalMissing;
      next.goalTitle = title;
    }
    this.observe(new Map(this.map).set(threadId, next));
    return true;
  }

  byProposal(proposalId: string): string | null {
    for (const [id, b] of this.map) if (b.proposalId === proposalId) return id;
    return null;
  }

  update(threadId: string, patch: Partial<LoopxBinding>): void {
    const b = this.map.get(threadId);
    if (!b) return;
    const next = { ...b, ...patch };
    for (const k of Object.keys(next) as (keyof LoopxBinding)[]) if (next[k] === undefined) delete next[k];
    this.set(threadId, next);
  }

  set(threadId: string, binding: LoopxBinding): void {
    const next = new Map(this.map).set(threadId, binding);
    this.save(next);
  }

  delete(threadId: string): void {
    const next = new Map(this.map);
    if (next.delete(threadId)) this.save(next);
  }

  private save(next: Map<string, LoopxBinding>): void {
    mkdirSync(dirname(this.file), { recursive: true });
    const tmp = `${this.file}.tmp`;
    writeFileSync(tmp, JSON.stringify(Object.fromEntries(next), null, 1));
    renameSync(tmp, this.file);
    this.publish(next);
  }
}

export function isBinding(value: unknown): value is LoopxBinding {
  const b = value as Partial<LoopxBinding> | null;
  return !!b && typeof b.goalId === 'string' && typeof b.goalAgentId === 'string' && typeof b.workspace === 'string'
    && isLoopxPermission(b.permission);
}

/**
 * The LoopX agent a workbench agent stands for, by adapter kind: the endpoints in the core's chat
 * catalog. The hub runs the conversation itself (open_session=false), so the core only needs the
 * endpoint registered, not live. Anything else cannot start a Goal conversation.
 */
const GOAL_AGENTS: Record<string, string> = {
  codex: 'codex',
  claude: 'claude-code',
  agy: 'agy-cli',
  dsh: 'dsh',
  pi: 'pi',
  opencode: 'opencode',
};
export function goalAgentFor(adapterId: string): string | null {
  return GOAL_AGENTS[adapterId] ?? null;
}

/** What permissionAvailable needs to know of an adapter. */
export interface GoalAdapter { id: string; capabilities: { permissionModes: readonly PermissionMode[] } }

/**
 * Which permissions an agent can hold a Goal under. Writing is open to every Goal agent, so the work
 * gets done: Codex keeps it inside the workspace with its sandbox, the others are only told to. Read
 * only needs an agent that asks before it acts (its asks are refused), so one that cannot ask is
 * offered writing alone rather than a read-only it would not keep.
 */
export function permissionAvailable(adapter: GoalAdapter, permission: LoopxPermission): { ok: boolean; reason?: string } {
  if (permission === 'full_access') return adapter.capabilities.permissionModes.includes('full_access')
    ? { ok: true } : { ok: false, reason: 'full_access_unavailable' };
  if (permission === 'workspace_auto') return { ok: true };
  if (adapter.id === 'codex' || adapter.capabilities.permissionModes.includes('ask')) return { ok: true };
  return { ok: false, reason: 'read_only_unavailable' };
}

export const goalSocketUnavailable = (adapterId: string, permission: LoopxPermission): boolean =>
  process.platform === 'linux' && adapterId === 'codex' && permission !== 'full_access';

/** Whether this agent's writing is held to the workspace by a sandbox (Codex), or only by what it is told. */
export const workspaceSandboxed = (adapterId: string): boolean => adapterId === 'codex';

/** The permission a Goal conversation's thread is created with; Codex's own sandbox policy takes over in the session. */
export function goalThreadMode(adapter: GoalAdapter, permission: LoopxPermission): PermissionMode | undefined {
  const modes = adapter.capabilities.permissionModes;
  if (permission === 'full_access') return 'full_access';
  if (adapter.id === 'codex' || permission === 'read_only') return 'ask';
  // Its asks would be refused, so a writing Goal agent runs without asking.
  return modes.includes('full_access') ? 'full_access' : modes.includes('auto_edit') ? 'auto_edit' : undefined;
}
