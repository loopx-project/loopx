import { lstat, open } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, normalize } from 'node:path';
import type { AgentAdapter } from './adapters/types.js';
import { goalClues, lastGoal, readSessionEnds } from './session-classify.js';
import { sanitizeSessionTitle } from './session-title.js';

/** What makes a native session a LoopX Goal session, and how that was found out. */
export interface SessionLoopx {
  goalId: string;
  /** The Goal's name; the id itself when the core does not give one. */
  goalTitle: string;
  /** The core has no such Goal any more: the session is still listed, but nothing is bound. */
  missing?: boolean;
  /** A partially loaded store may predate a replacement. Wait for a fresh instance check. */
  instanceUnverified?: boolean;
  /** `core`: the core's external-session bindings say so; `content`: the session's own text does; `workbench`: started here. */
  basis: 'core' | 'content' | 'workbench';
  /** The finer cause: the host surface the core recorded, or the text shape (`bootstrap`, `activation`), or `launch`/`join`. */
  source: string;
  /** Every Goal the text named, oldest first, when more than one. */
  goals?: string[];
  /** Registered named Goal agent id when established by Core bindings or host bridge state. */
  agentId?: string;
}

const LOOPX_CLEARED = Symbol('sessionLoopxCleared');
const INTERNAL_MANAGER_SESSION = Symbol('internalManagerSession');

/** Whether a scan positively established that `session` carries no LoopX Goal clue (full transcript read or manager workspace). */
export function isSessionLoopxCleared(session: object): boolean {
  return Boolean((session as Record<symbol, unknown>)[LOOPX_CLEARED]);
}

function setSessionLoopxCleared(session: object, cleared: boolean): void {
  if (cleared) {
    Object.defineProperty(session, LOOPX_CLEARED, { value: true, configurable: true, enumerable: false });
  } else {
    delete (session as Record<symbol, unknown>)[LOOPX_CLEARED];
  }
}

/** Whether `session` originated inside a verified Core internal `manager-workspaces` directory. */
export function isInternalManagerSession(session: object): boolean {
  return Boolean((session as Record<symbol, unknown>)[INTERNAL_MANAGER_SESSION]);
}

export function setInternalManagerSession(session: object, internal: boolean): void {
  if (internal) {
    Object.defineProperty(session, INTERNAL_MANAGER_SESSION, { value: true, configurable: true, enumerable: false });
  } else {
    delete (session as Record<symbol, unknown>)[INTERNAL_MANAGER_SESSION];
  }
}

/** Match the workspace created by Core's manager_workspace, including its generated ownership marker. */
export async function isManagedManagerWorkspace(cwd: string): Promise<boolean> {
  if (!isAbsolute(cwd)) return false;
  const workspace = normalize(cwd).replace(/[\\/]$/, '');
  const parent = dirname(workspace);
  if (basename(parent) !== 'manager-workspaces' || basename(dirname(parent)) !== 'chat' ||
      !/^[0-9a-f]{24}$/.test(basename(workspace))) return false;
  const header = '# LoopX managed manager instructions';
  try {
    const instructions = join(workspace, 'AGENTS.md');
    const skill = join(workspace, '.agents', 'skills', 'loopx-manager', 'SKILL.md');
    if (!(await lstat(workspace)).isDirectory() || !(await lstat(instructions)).isFile() || !(await lstat(skill)).isFile()) return false;
    const handle = await open(instructions, 'r');
    try {
      const bytes = Buffer.alloc(header.length + 2);
      const { bytesRead } = await handle.read(bytes, 0, bytes.length, 0);
      const first = bytes.subarray(0, bytesRead).toString('utf8');
      return first.startsWith(header + '\n') || first.startsWith(header + '\r\n');
    } finally {
      await handle.close();
    }
  } catch {
    return false;
  }
}

/** The things this needs from the LoopX adapter, so the scan never depends on how it asks the core. */
export interface LoopxLookup {
  /** The core's bindings by host session id. Throws when the core cannot be asked. */
  bindings(): Promise<Map<string, { goalId: string; goalTitle: string | null; hostSurface: string; agentId?: string | null }>>;
  /** Upstream host session ids already owned by Core managed_runtime sessions (never auto-imported). */
  managedUpstreamIds?(): Promise<ReadonlySet<string>> | ReadonlySet<string>;
  /** The Goal's name, `'missing'` when the core has no such Goal, null when it could not be asked. */
  goal(goalId: string): Promise<{ title: string } | 'missing' | null>;
}

interface Read {
  updatedAt: string | null;
  origin: 'app' | 'cli' | null;
  clue: { goalId: string; kind: 'bootstrap' | 'activation'; all: string[]; agentId?: string } | null;
  coreSessionIds: string[];
  cleared: boolean;
  managerWorkspace: boolean;
}

/**
 * Works out, for each listed session, where it came from and which Goal (if any) it belongs to.
 * The files are read once per change of the session's last-activity time; the core's answers are
 * read on every pass, because a Goal is deleted or bound independently of the session file.
 */
export class SessionEnricher {
  private readonly reads = new Map<string, Read>();

  constructor(private readonly loopx: LoopxLookup | null, private readonly concurrency = 4) {}

  async enrich(agent: string, adapter: AgentAdapter, sessions: Array<{ sessionId: string; cwd: string; title?: string; updatedAt: string | null; origin?: 'app' | 'cli' | null; loopx?: SessionLoopx }>): Promise<void> {
    const pending = sessions.filter((s) => this.reads.get(`${agent}/${s.sessionId}`)?.updatedAt !== s.updatedAt || !this.reads.has(`${agent}/${s.sessionId}`));
    const queue = [...pending];
    await Promise.all(Array.from({ length: Math.min(this.concurrency, queue.length) }, async () => {
      for (let next = queue.shift(); next; next = queue.shift()) {
        this.reads.set(`${agent}/${next.sessionId}`, await this.read(adapter, next));
      }
    }));

    let core: Awaited<ReturnType<LoopxLookup['bindings']>> | null = null;
    if (this.loopx) core = await this.loopx.bindings().catch(() => null);
    let managedUpstream: ReadonlySet<string> = new Set();
    if (this.loopx?.managedUpstreamIds) {
      managedUpstream = await Promise.resolve(this.loopx.managedUpstreamIds()).catch(() => new Set<string>());
    }
    const titles = new Map<string, Awaited<ReturnType<LoopxLookup['goal']>>>();
    const goal = async (goalId: string) => {
      if (!titles.has(goalId)) titles.set(goalId, await this.loopx!.goal(goalId).catch(() => null));
      return titles.get(goalId)!;
    };
    for (const session of sessions) {
      const read = this.reads.get(`${agent}/${session.sessionId}`);
      session.origin = read?.origin ?? null;
      delete session.loopx;
      setSessionLoopxCleared(session, false);
      setInternalManagerSession(session, Boolean(read?.managerWorkspace));
      if (!this.loopx) {
        if (typeof session.title === 'string') session.title = sanitizeSessionTitle(session.title);
        continue;
      }
      // Core-owned managed_runtime upstream sessions belong exclusively to Core;
      // never tag them for Workbench auto-import (would create a dual writer).
      const lookupIds = [session.sessionId, ...(read?.coreSessionIds ?? [])];
      if (lookupIds.some((id) => managedUpstream.has(id))) continue;
      let bound: { goalId: string; goalTitle: string | null; hostSurface: string; agentId?: string | null } | undefined;
      for (const id of lookupIds) {
        bound = core?.get(id);
        if (bound) break;
      }
      const clue = read?.clue ?? null;
      const goalId = bound?.goalId ?? clue?.goalId;
      if (!goalId) {
        if (read?.cleared) setSessionLoopxCleared(session, true);
        if (typeof session.title === 'string') session.title = sanitizeSessionTitle(session.title);
        continue;
      }
      const found = await goal(goalId);
      // A core that cannot be asked proves nothing about the Goal, so the session is left plain until it can.
      if (found === null && !bound) {
        if (typeof session.title === 'string') session.title = sanitizeSessionTitle(session.title, { goalId });
        continue;
      }
      const missing = found === 'missing';
      const namedAgentId = (typeof bound?.agentId === 'string' && bound.agentId.trim())
        ? bound.agentId.trim()
        : (typeof clue?.agentId === 'string' && clue.agentId.trim() ? clue.agentId.trim() : undefined);
      session.loopx = {
        goalId,
        goalTitle: (found && found !== 'missing' ? found.title : bound?.goalTitle) || goalId,
        ...(missing ? { missing: true } : {}),
        basis: bound ? 'core' : 'content',
        source: bound ? bound.hostSurface : clue!.kind,
        ...(!bound && clue!.all.length > 1 ? { goals: clue!.all } : {}),
        ...(namedAgentId ? { agentId: namedAgentId } : {}),
      };
      if (typeof session.title === 'string') {
        session.title = sanitizeSessionTitle(session.title, {
          goalTitle: session.loopx.goalTitle,
          goalId: session.loopx.goalId,
        });
      }
    }
    // A session that is no longer listed would be read again if it came back; one that is gone is forgotten.
    const listed = new Set(sessions.map((s) => `${agent}/${s.sessionId}`));
    for (const key of this.reads.keys()) if (key.startsWith(`${agent}/`) && !listed.has(key)) this.reads.delete(key);
  }

  private async read(adapter: AgentAdapter, session: { sessionId: string; cwd: string; updatedAt: string | null }): Promise<Read> {
    const managerWorkspace = await isManagedManagerWorkspace(session.cwd);
    const none: Read = { updatedAt: session.updatedAt, origin: null, clue: null, coreSessionIds: [], cleared: managerWorkspace, managerWorkspace };
    try {
      const location = await adapter.sessionLocation?.(session.sessionId, session.cwd);
      const coreSessionIds = Array.isArray(location?.coreSessionIds)
        ? location.coreSessionIds.filter((id): id is string => typeof id === 'string' && id.trim().length > 0)
        : [];
      const locationOrigin = location?.origin ?? null;
      const bridgeHint = location?.loopxGoalHint && !managerWorkspace
        ? {
            goalId: location.loopxGoalHint.goalId,
            kind: location.loopxGoalHint.kind,
            all: [location.loopxGoalHint.goalId],
            ...(location.loopxGoalHint.agentId ? { agentId: location.loopxGoalHint.agentId } : {}),
          }
        : null;
      if (!location?.sessionPath) {
        return { ...none, origin: locationOrigin, coreSessionIds, clue: bridgeHint, cleared: managerWorkspace && !bridgeHint };
      }
      const ends = await readSessionEnds(location.sessionPath);
      if (!ends) return { ...none, origin: locationOrigin, coreSessionIds, clue: bridgeHint, cleared: false };
      const origin = adapter.sessionOrigin?.(ends.firstLine) ?? locationOrigin;
      if (managerWorkspace) return { ...none, origin, coreSessionIds };
      const { clues, understood } = goalClues(ends.text);
      const clue = lastGoal(clues) ?? bridgeHint;
      return { ...none, origin, coreSessionIds, clue, cleared: ends.complete && understood && clue === null };
    } catch {
      return none;
    }
  }
}
