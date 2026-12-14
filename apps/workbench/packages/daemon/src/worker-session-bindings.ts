import { createHash, randomUUID } from 'node:crypto';
import type { Store } from './store.js';
import type { StewardTaskRecord } from './steward-dispatch.js';

export interface DispatchBinding {
  binding_ref: string;
  session_generation: string;
  request_id: string;
  request_revision: string;
  turn_id: string;
  attempt_id: string;
  observed_at: string;
  workspace_ref: string;
  provider_model: string | null;
}

const digest = (parts: unknown[]) => createHash('sha256').update(JSON.stringify(parts)).digest('hex');

// This is a Workbench dispatch admission, never a reconstructed Core attempt.
// The queue carries beforeStart through to the actual launch. An aborted admission
// cannot be discovered without its matching turn.started event.
export function dispatchAdmission(store: Store, task: StewardTaskRecord, threadId: string,
  prompt: string, lifetime: string | null) {
  const revision = digest([task.id, task.objective, task.doneWhen, prompt]);
  return (turnId: string) => {
    try {
      store.db.exec(`CREATE TABLE IF NOT EXISTS worker_session_dispatches (
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL, request_id TEXT NOT NULL REFERENCES steward_tasks(id) ON DELETE CASCADE,
        workspace_ref TEXT NOT NULL, provider_model TEXT, lifetime TEXT, request_revision TEXT NOT NULL, session_generation TEXT NOT NULL,
        attempt_id TEXT NOT NULL, binding_ref TEXT NOT NULL UNIQUE, PRIMARY KEY(thread_id, turn_id)
      )`);
      const thread = store.getThread(threadId);
      if (!thread) return;
      const attempt = randomUUID();
      // An unassigned native session has a fresh launch epoch. Never expose the native ID.
      const generation = digest([threadId, thread.agent, thread.agentSessionId ?? attempt]);
      store.db.prepare('INSERT INTO worker_session_dispatches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
        .run(threadId, turnId, task.id, digest([thread.cwd]), thread.model, lifetime, revision, generation, attempt, 'bind_' + randomUUID());
    } catch {
      // Optional diagnostics must not interrupt dispatch. Missing records stay partial.
    }
  };
}

export function admittedBindings(store: Store, threadId: string, maxSeq: number | undefined,
  scope: { goalId?: string; parent?: string; lifetime?: string | null },
  selector: { bindingRef?: string; sessionGeneration?: string; requestId?: string; requestRevision?: string; turnId?: string; attemptId?: string }) {
  if (!store.db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_session_dispatches'").get()) return [];
  const { goalId, parent, lifetime } = scope;
  const { bindingRef, requestId, sessionGeneration, turnId, attemptId, requestRevision } = selector;
  return store.db.prepare(`SELECT d.binding_ref, d.session_generation, d.request_id, d.request_revision,
      d.turn_id, d.attempt_id, e.ts AS observed_at, d.workspace_ref, d.provider_model
    FROM worker_session_dispatches d JOIN steward_tasks t ON t.id=d.request_id AND t.thread_id=d.thread_id
    JOIN events e ON e.thread_id=d.thread_id AND e.turn_id=d.turn_id AND e.type='turn.started'
    WHERE d.thread_id=:thread AND e.seq<=:ceiling AND (:ref IS NULL OR d.binding_ref=:ref)
      AND (:goal IS NULL OR t.parent_goal_id=:goal)
      AND (:parent IS NULL OR (t.parent_thread_id=:parent AND d.lifetime IS :lifetime))
      AND (:request IS NULL OR t.id=:request OR t.client_request_id=:request)
      AND (:generation IS NULL OR d.session_generation=:generation)
      AND (:turn IS NULL OR d.turn_id=:turn)
      AND (:attempt IS NULL OR d.attempt_id=:attempt)
      AND (:revision IS NULL OR d.request_revision=:revision)
    ORDER BY e.seq DESC LIMIT 51`).all({
      thread: threadId, ceiling: maxSeq ?? Number.MAX_SAFE_INTEGER, ref: bindingRef ?? null,
      goal: goalId ?? null, parent: parent ?? null, lifetime: lifetime ?? null,
      request: requestId ?? null, generation: sessionGeneration ?? null, turn: turnId ?? null,
      attempt: attemptId ?? null, revision: requestRevision ?? null,
    }) as unknown as DispatchBinding[];
}
