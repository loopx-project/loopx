import { readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { ThreadManager } from '../../threads.js';
import { isWithinWorkdirs } from '../../workdirs.js';
import type { LoopxBinding, LoopxBindings } from './binding.js';
import { handoffFailure, requireHandoff } from './handoff-core.js';
import { nativeSource, querySession, sessionIndex, type SessionIndex, type SessionQuery } from './session-reader.js';
import type { LoopxDeps } from './service.js';

export function nativeHost(binding: Pick<LoopxBinding, 'basis' | 'source'>) {
  return binding.basis === 'core' && (binding.source === 'agy' || binding.source === 'codex-app') ? binding.source : null;
}

/** Pi keeps its ordinary local history and queue until ownership actually changes. */
export function handoffHost(binding: Pick<LoopxBinding, 'basis' | 'source'>) {
  return binding.basis === 'core' && binding.source === 'pi' ? 'pi' : nativeHost(binding);
}

/** Codex Desktop owns its live automation cache. Never patch a mirror behind its back.
 * Follow the same current/legacy store order as Core's codex_automation_database. */
export function codexWakeStopped(home: string, threadId: string): boolean {
  let db: DatabaseSync | undefined;
  try {
    for (const name of ['codex.db', 'codex-dev.db']) {
      const path = join(home, 'sqlite', name);
      if (!statSync(path, { throwIfNoEntry: false })) continue;
      db = new DatabaseSync(path, { readOnly: true });
      return !db.prepare("SELECT 1 FROM automations WHERE target_thread_id = ? AND (status IS NULL OR upper(status) <> 'PAUSED') LIMIT 1").get(threadId);
    }
    const mirrors = join(home, 'automations');
    return !statSync(mirrors, { throwIfNoEntry: false }) || readdirSync(mirrors).length === 0;
  } catch { return false; }
  finally { db?.close(); }
}

/** The client selects a local thread. Only its own adapter may locate the host transcript. */
export async function locateSession(deps: LoopxDeps, manager: ThreadManager, binding: LoopxBinding | null, id: string) {
  const thread = manager.getThread(id);
  const adapter = deps.adapters.get(thread.agent);
  const sessionId = thread.agentSessionId;
  const host = binding && handoffHost(binding);
  requireHandoff(binding && sessionId && adapter?.sessionLocation && isWithinWorkdirs(thread.cwd, deps.dirs.all()), 'binding');
  requireHandoff(host === 'agy' && adapter.id === 'agy' || host === 'codex-app' && adapter.id === 'codex'
    || host === 'pi' && adapter.id === 'pi', 'binding');
  const location = await adapter.sessionLocation(sessionId, thread.cwd);
  requireHandoff(location.sessionPath, 'original');
  const pi = host === 'pi' ? location.pausedGoal : undefined;
  if (host === 'pi' && binding.handoff?.phase !== 'completed') {
    requireHandoff(pi && pi.goalId === binding.goalId && (!binding.managedAgentId || pi.agentId === binding.managedAgentId), 'host_wake');
  }
  return { thread, binding, host, sessionId, pi, path: location.sessionPath, home: location.configDir } as const;
}

export class AttachedSessions {
  // No text cache. Keep only a few open sessions' offsets, and share work across concurrent readers.
  private indexes = new Map<string, Promise<SessionIndex>>();

  constructor(private readonly deps: LoopxDeps, private readonly bindings: LoopxBindings) {}

  async read(manager: ThreadManager, id: string, input: SessionQuery & { revision?: string }) {
    try {
      requireHandoff(input && ['locate', 'timeline', 'search', 'read_slice'].includes(input.operation)
        && Object.keys(input).every(k => ['operation', 'revision', 'before', 'text', 'event', 'offset'].includes(k)), 'selection');
      const { binding, sessionId, host, path } = await locateSession(this.deps, manager, this.bindings.get(id), id);
      requireHandoff(host !== 'pi' || binding.handoff?.phase === 'completed', 'binding');
      const source = await nativeSource({
        goalId: binding.goalId, goalInstanceId: binding.goalInstanceId,
        agentId: binding.handoff?.source.agentId ?? binding.managedAgentId ?? '', host, sessionId,
      }, path);
      requireHandoff(!input.revision || input.revision === source.revision, 'changed');
      let index = this.indexes.get(source.revision);
      if (!index) {
        const oldest = this.indexes.keys().next().value;
        if (oldest && this.indexes.size >= 4) this.indexes.delete(oldest);
        index = sessionIndex(source);
        this.indexes.set(source.revision, index);
        index.catch(() => this.indexes.delete(source.revision));
      }
      const result = await querySession(await index, input);
      requireHandoff(manager.getThread(id).agentSessionId === sessionId && (await nativeSource(source, path)).revision === source.revision, 'changed');
      return result;
    } catch (err) { throw handoffFailure(err); }
  }
}
