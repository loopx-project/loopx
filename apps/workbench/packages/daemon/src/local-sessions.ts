import { stat } from 'node:fs/promises';
import type { AgentAdapter, AgentSessionSummary } from './adapters/types.js';
import { isWithinWorkdirs, tooWide } from './workdirs.js';
import {
  isInternalManagerSession,
  isManagedManagerWorkspace,
  setInternalManagerSession,
  type SessionEnricher,
  type SessionLoopx,
} from './session-enrich.js';
import { sanitizeSessionTitle } from './session-title.js';

/** A conversation an agent on this machine already has, that is not a thread here yet. */
export interface ExternalSession {
  /** The instance id, as threads store it. */
  agent: string;
  sessionId: string;
  cwd: string;
  title: string;
  /** ISO time of the last activity, when the agent says. */
  updatedAt: string | null;
  /** Which front end started it (the agent's app or its terminal client), when the session file says. */
  origin?: 'app' | 'cli' | null;
  /** Set when the session belongs to a LoopX Goal. */
  loopx?: SessionLoopx;
}

export interface LocalSessionPage {
  sessions: ExternalSession[];
  /** Read `?cursor=` with this for the next page; null at the end. */
  nextCursor: string | null;
  /** When the last scan finished; null before the first one. */
  scannedAt: string | null;
}

export interface LocalSessionsDeps {
  adapters: Map<string, AgentAdapter>;
  /** Where threads may work now. A session elsewhere is still listed, since importing it adds its
   *  directory; only one in a directory too wide to add (a home directory itself) needs to be in here. */
  workdirs: () => string[];
  /** Directories whose sessions (and those below them) are not listed: the person's way to keep a
   *  project out of the list. Every other directory on the machine is listed. */
  hidden?: () => string[];
  /** Every thread's agent session, sessionId → instance id, read once per page call: a session
   *  that is a thread anywhere is not external. */
  importedSessions: () => Map<string, string>;
  /** Upstream host session ids already owned by Core managed_runtime sessions; suppressed from
   *  ordinary local chat lists so Core employees never leak into `对话`. */
  coreManagedSessions?: () => ReadonlySet<string>;
  /** The instances live: hidden ones are left out, and `store` names the session store each one's
   *  sessions live in (same adapter, same account env): one store is asked once, so a session
   *  never appears under two instances. */
  instances: () => Array<{ id: string; hidden: boolean; store: string }>;
  /** Reads each session's file for where it came from and which Goal it is on. */
  enricher?: SessionEnricher;
  /** Whether every session is listed (the default), or only LoopX ones. */
  listAll?: () => boolean;
  /** A scan finished: the place to import and bind what it found. */
  onScanned?: () => void | Promise<void>;
  /** Overridable for tests. */
  now?: () => number;
}

/**
 * Claude Code leaves a one-line session behind for every `claude -p /usage` the hub runs to read
 * plan quota (until the probe asked it not to). Nobody wants to continue one, so they are not listed.
 */
export function isProbeSession(title: string): boolean {
  return title.trim() === '/usage';
}

/**
 * Whether a session in `cwd` is offered for import, the one rule both session lists share: not in
 * a hidden directory, and either in a workdir already or in one importing could add (a home
 * directory or the root itself never can). Whether the directory still exists is checked apart.
 */
export function offeredSessionDir(cwd: string, workdirs: string[], hidden: string[]): boolean {
  return !!cwd && !(hidden.length && isWithinWorkdirs(cwd, hidden)) && (isWithinWorkdirs(cwd, workdirs) || !tooWide(cwd));
}

/** A request kicks a scan when the last one is older than this. Asking an agent costs a process,
 *  so a page that stays open rescans every few minutes, not every poll. */
const FRESH_MS = 5 * 60_000;
/** Stores asked at once: each is a process for the ACP agents, and two is plenty for a list. */
const SCAN_CONCURRENCY = 2;
/** Hard cap per agent, so one enormous config directory cannot pin the scan or the memory. */
const MAX_PER_AGENT = 2000;

/**
 * Lists the conversations every agent on this machine already has, in one scan the page reads
 * from — asking an agent costs a process, so a scan runs once after startup and then only when a
 * request finds the list stale. Only the outline is kept (agent, session id, directory, title,
 * last activity); the past turns are read by the existing import only when one is opened.
 * Every directory on the machine is listed, as the agents' own pickers do: the allowed workdirs
 * bound where a thread may work, not what can be found, and importing a session from elsewhere
 * adds its directory then. Sessions in hidden or removed directories, in a home directory or the
 * root that no workdir covers, or already a thread here, are left out; the newest MAX_PER_AGENT of each store bound the rest. Together with machine-usage.ts this is the one subsystem that reads what the agents
 * on this machine have been doing; `LOOPX_WORKBENCH_LOCAL_SCAN=off` stands both down.
 */
export class LocalSessions {
  private readonly cache = new Map<string, { at: number; sessions: ExternalSession[] }>();
  private readonly deps: LocalSessionsDeps;
  private readonly enabled: boolean;
  private scanning: Promise<void> | null = null;
  private timer: NodeJS.Timeout | null = null;

  constructor(deps: LocalSessionsDeps, opts: { enabled?: boolean } = {}) {
    this.deps = deps;
    this.enabled = opts.enabled !== false;
  }

  isEnabled(): boolean {
    return this.enabled;
  }

  lastScannedAt(): string | null {
    let newest: number | null = null;
    for (const { at } of this.cache.values()) {
      if (newest === null || at > newest) newest = at;
    }
    return newest === null ? null : new Date(newest).toISOString();
  }

  /** The one scan after startup; there is no timer — requests keep the list fresh. */
  start(): void {
    if (!this.enabled) return;
    void this.scan().catch(() => undefined); // one agent failing is not the hub's failure
    // New conversations keep arriving while nobody has the page open; they are found on this cadence.
    const timer = setInterval(() => void this.scan().catch(() => undefined), FRESH_MS);
    timer.unref?.();
    this.timer = timer;
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  /** A visible page asks for this: fresh enough does nothing, stale kicks one scan (async). */
  ensureFresh(): void {
    if (!this.enabled) return;
    const now = this.deps.now?.() ?? Date.now();
    let newest = 0;
    for (const { at } of this.cache.values()) newest = Math.max(newest, at);
    if (!this.cache.size || now - newest > FRESH_MS) void this.scan().catch(() => undefined);
  }

  /** One pass over every session store. Concurrent calls share the one pass. */
  scan(): Promise<void> {
    this.scanning ??= this.doScan().finally(() => { this.scanning = null; });
    return this.scanning;
  }

  private async doScan(): Promise<void> {
    if (!this.enabled) return;
    const now = this.deps.now?.() ?? Date.now();
    const workdirs = this.deps.workdirs();
    const hidden = this.deps.hidden?.() ?? [];
    const listable = new Map<string, boolean>();
    const managerWorkspaces = new Map<string, boolean>();
    const ok = async (cwd: string): Promise<boolean> => {
      let listed = listable.get(cwd);
      if (listed === undefined) {
        // A session whose directory has since been removed, or that could never become a workdir,
        // cannot be continued here, so it is not listed.
        listed = offeredSessionDir(cwd, workdirs, hidden) && (await isDirectory(cwd));
        listable.set(cwd, listed);
      }
      return listed;
    };
    const isManagerDir = async (cwd: string): Promise<boolean> => {
      let matched = managerWorkspaces.get(cwd);
      if (matched === undefined) {
        matched = await isManagedManagerWorkspace(cwd);
        managerWorkspaces.set(cwd, matched);
      }
      return matched;
    };

    // One representative per store: instances of one adapter that share the store's env list the
    // same sessions, and hidden instances are nobody's representative.
    const byStore = new Map<string, { id: string; list: () => Promise<AgentSessionSummary[]> }>();
    for (const instance of this.deps.instances()) {
      if (instance.hidden) continue;
      const adapter = this.deps.adapters.get(instance.id);
      if (!adapter?.capabilities.history || !adapter.listSessions) continue;
      if (!byStore.has(instance.store)) byStore.set(instance.store, { id: instance.id, list: adapter.listSessions.bind(adapter) });
    }
    const queue = [...byStore.values()];
    const asked = new Set(queue.map((entry) => entry.id));
    // Entries from stores nobody represents any more would list sessions forever.
    for (const id of [...this.cache.keys()]) if (!asked.has(id)) this.cache.delete(id);

    const worker = async (): Promise<void> => {
      for (;;) {
        const next = queue.shift();
        if (!next) return;
        const { id, list } = next;
        let sessions: ExternalSession[];
        try {
          sessions = [];
          for (const s of await list()) {
            if (!isProbeSession(s.title) && (await ok(s.cwd))) {
              const entry: ExternalSession = {
                agent: id,
                sessionId: s.id,
                cwd: s.cwd,
                title: sanitizeSessionTitle(s.title),
                updatedAt: s.updatedAt,
              };
              if (await isManagerDir(s.cwd)) setInternalManagerSession(entry, true);
              sessions.push(entry);
            }
          }
          sessions.sort((a, b) => (b.updatedAt ?? '').localeCompare(a.updatedAt ?? ''));
          sessions.length = Math.min(sessions.length, MAX_PER_AGENT);
          const adapter = this.deps.adapters.get(id);
          if (this.deps.enricher && adapter) await this.deps.enricher.enrich(id, adapter, sessions).catch(() => undefined);
          for (const session of sessions) {
            session.title = sanitizeSessionTitle(session.title, {
              goalTitle: session.loopx?.goalTitle,
              goalId: session.loopx?.goalId,
            });
          }
        } catch {
          continue; // this agent cannot answer right now; its last list stands
        }
        this.cache.set(id, { at: now, sessions });
        // One agent that answers slowly must not hold back what another has already found.
        void this.afterScan();
      }
    };
    await Promise.all(Array.from({ length: Math.min(SCAN_CONCURRENCY, queue.length) }, () => worker()));
    await this.afterScan();
  }

  private afterScan(): Promise<void> {
    return Promise.resolve(this.deps.onScanned?.()).catch((err) => console.warn(`local sessions: importing LoopX conversations failed: ${err instanceof Error ? err.message : err}`));
  }

  /** Every session the last scan found, including those that are threads here. */
  all(): ExternalSession[] {
    return [...this.cache.values()].flatMap((entry) => entry.sessions);
  }

  /** What the last scan knows of one session (ids are unique across agents), whether or not it is a thread here. */
  find(sessionId: string): ExternalSession | undefined {
    for (const { sessions } of this.cache.values()) {
      const found = sessions.find((s) => s.sessionId === sessionId);
      if (found) return found;
    }
    return undefined;
  }

  /**
   * A page of sessions that are not threads here, newest first. `cursor` is the previous page's
   * `nextCursor`: `<updatedAt>|<agent>/<sessionId>` of its last row (dated rows first; ones
   * without a date come last, with an empty date part). Sessions sharing a timestamp are told
   * apart by their id, so a page boundary never repeats or skips one.
   */
  page(limitRaw: unknown, cursorRaw: unknown): LocalSessionPage {
    const limit = Number.isFinite(Number(limitRaw)) ? Math.min(Math.max(Number(limitRaw), 1), 500) : 100;
    const cursor = typeof cursorRaw === 'string' && cursorRaw ? cursorRaw : null;
    const owners = this.deps.importedSessions();
    const coreManaged = this.deps.coreManagedSessions?.();
    const listAll = this.deps.listAll?.() ?? true;
    const all: ExternalSession[] = [];
    let scannedAt: string | null = null;
    for (const { at, sessions } of this.cache.values()) {
      if (scannedAt === null || at > Date.parse(scannedAt)) scannedAt = new Date(at).toISOString();
      for (const session of sessions) {
        if (owners.has(session.sessionId) || coreManaged?.has(session.sessionId) || isInternalManagerSession(session)) continue;
        if (listAll || session.loopx) all.push(session);
      }
    }
    const key = (s: ExternalSession) => `${s.updatedAt ?? ''}|${s.agent}/${s.sessionId}`;
    // Distinct session ids can collate equally. Keep the cursor order strict in that case.
    const compare = (a: string, b: string) => a.localeCompare(b) || (a < b ? -1 : a > b ? 1 : 0);
    all.sort((a, b) => compare(key(b), key(a)));
    let start = 0;
    if (cursor !== null) {
      // Importing the last row removes it from the list. Resume strictly after its key.
      start = all.findIndex((s) => compare(key(s), cursor) < 0);
      if (start < 0) return { sessions: [], nextCursor: null, scannedAt };
    }
    const rows = all.slice(start, start + limit);
    const nextCursor = start + limit < all.length && rows.length ? key(rows.at(-1)!) : null;
    return { sessions: rows, nextCursor, scannedAt };
  }
}

async function isDirectory(path: string): Promise<boolean> {
  try {
    return (await stat(path)).isDirectory();
  } catch {
    return false;
  }
}
