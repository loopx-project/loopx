import { randomUUID } from 'node:crypto';
import { realpathSync } from 'node:fs';
import { basename } from 'node:path';
import { HttpError } from './errors.js';
import { listProjectDirectories } from './project-directories.js';
import { ContextHistory, integer, shellArgument, type HistorySnapshot } from './context-history.js';
import type { ChainSegment } from './handover.js';
import type { ChildTaskReport } from './events.js';
import { admittedBindings } from './worker-session-bindings.js';
import { autoShortEvidence } from './worker-session-auto-short.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';
import type { LoopxBinding } from './adapters/loopx/binding.js';
import type { GoalContextRetrievalHints } from './adapters/loopx/context.js';
import { queryScopedStewardChildren } from './steward-dispatch.js';
import {
  DisabledSessionRetrievalProvider,
  isWorkerSessionRetrievalEnabled,
  opaqueSessionRef,
  parseSessionRetrievalInput,
  resolveScopedSessionTargets,
  resolveWorkerSessionRetrievalPromptMode,
  WorkbenchSessionRetrievalProvider,
  WorkerSessionRetrieval,
  WORKER_SESSION_SCOPE_SCHEMA,
  type SessionRetrievalPromptMode,
  type WorkerSessionBindingTarget,
  type WorkerSessionRetrievalResponse,
} from './worker-session-retrieval.js';

export interface ContextReference {
  id: string;
  kind: 'thread' | 'directory' | 'message';
  title: string;
  path: string;
  sourceId?: string;
  /** Stable installation identity, not an address or an agent credential. */
  machineId?: string;
  turnId?: string;
  snapshotSeq?: number;
  /** New conversation pointers are live until a read freezes a snapshot. Old references stay fixed. */
  pointer?: boolean;
  segments?: ChainSegment[];
  at: string;
}
const WIRE = /(?:^|\n\n)(?:<loopx-context kind="references">\n([^\n]*)\n<\/loopx-context>|<(?:loochat|calli)-references>\n([^\n]*)\n<\/(?:loochat|calli)-references>)(?=\n\n|$)/g;
export const referenceBody = (text: string) => text
  .replace(WIRE, '')
  .replace(/(?:^|\n\n)(?:<loopx-context kind="reference-reader">[\s\S]*?<\/loopx-context>|<(?:loochat|calli)-reference-reader>[\s\S]*?<\/(?:loochat|calli)-reference-reader>)(?=\n|$)/g, '')
  .trim();

/** Display envelopes carry no authority; every caller supplies an independently validated set. */
export function referenceDisplay(text: string, references: ContextReference[]): string {
  const body = referenceBody(text);
  return references.length ? `<loopx-context kind="references">\n${JSON.stringify(references)}\n</loopx-context>\n\n${body}`.trim() : body;
}

const FAILED_EVENT_SQL = `(
  e.type = 'turn.error'
  OR (
    e.type = 'tool.end'
    AND (
      json_extract(e.data, '$.status') IN ('error', 'failed')
      OR (json_type(e.data, '$.exitCode') IN ('integer', 'real') AND json_extract(e.data, '$.exitCode') != 0)
      OR (json_type(e.data, '$.exit_code') IN ('integer', 'real') AND json_extract(e.data, '$.exit_code') != 0)
    )
  )
)`;

/** Browser attachment metadata and read grants are deliberately separate from prompt text. */
export class ContextReferences {
  readonly history: ContextHistory;
  readonly machineId: string;
  private readonly disabledSessionRetrieval = new WorkerSessionRetrieval(new DisabledSessionRetrievalProvider());
  private sessionRetrieval: WorkerSessionRetrieval | null = null;
  constructor(private store: Store, private manager: ThreadManager) {
    const saved = store.hubSetting<unknown>('contextMachineId', null);
    this.machineId = typeof saved === 'string' && saved ? saved : randomUUID();
    if (saved !== this.machineId) store.saveHubSetting('contextMachineId', this.machineId);
    store.db.exec(`CREATE TABLE IF NOT EXISTS context_references (id TEXT PRIMARY KEY, data TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS context_reference_grants (
        owner TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        reference TEXT NOT NULL REFERENCES context_references(id) ON DELETE CASCADE,
        PRIMARY KEY(owner, reference));`);
    const columns = store.db.prepare('PRAGMA table_info(context_reference_grants)').all() as Array<{ name: string }>;
    if (!columns.some(column => column.name === 'at_seq')) store.db.exec('ALTER TABLE context_reference_grants ADD COLUMN at_seq INTEGER NOT NULL DEFAULT 0');
    store.db.exec(`CREATE TABLE IF NOT EXISTS context_reference_messages (
      reference TEXT PRIMARY KEY REFERENCES context_references(id) ON DELETE CASCADE, text TEXT NOT NULL);`);
    this.history = new ContextHistory(store, manager);
  }

  create(input: Record<string, unknown>): ContextReference {
    const base = { id: randomUUID(), at: new Date().toISOString() };
    let reference: ContextReference;
    if (input.kind === 'message') {
      if (typeof input.text !== 'string' || !input.text.trim() || input.text.length > 2_000_000
        || typeof input.title !== 'string' || input.title.length > 500 || typeof input.path !== 'string' || input.path.length > 4096) throw new HttpError(400, 'expected a message with source title and path');
      // Portable message snapshots never grant access merely because their metadata names a source.
      reference = { ...base, kind: 'message', title: input.title, path: input.path,
        ...(typeof input.sourceId === 'string' ? { sourceId: input.sourceId } : {}),
        ...(typeof input.turnId === 'string' ? { turnId: input.turnId } : {}) };
    } else if (input.kind === 'thread' && typeof input.sourceId === 'string') {
      if (input.portable === true && (typeof input.machineId !== 'string' || !input.machineId)) throw new HttpError(409, 'portable reference has no machine scope; paste the original text instead');
      if (input.machineId !== undefined && input.machineId !== this.machineId) throw new HttpError(409, 'source conversation belongs to another machine; paste the original text instead');
      const source = this.store.getThread(input.sourceId);
      if (!source) throw new HttpError(404, 'source conversation does not exist on this machine; paste the original text instead');
      if (input.turnId !== undefined && (typeof input.turnId !== 'string' || !this.store.db.prepare("SELECT 1 FROM events WHERE thread_id=? AND turn_id=? AND type='turn.started'").get(source.id, input.turnId))) throw new HttpError(404, 'quoted turn does not exist in the source conversation');
      const snapshotSeq = this.store.history.latest(source.id);
      reference = { ...base, kind: 'thread', title: source.title, path: source.cwd, sourceId: source.id, machineId: this.machineId,
        ...(input.pointer === true ? { pointer: true } : { snapshotSeq }),
        ...(typeof input.turnId === 'string' ? { turnId: input.turnId, snapshotSeq, segments: this.manager.handoverChain(source) } : {}) };
    } else if (input.kind === 'directory' && typeof input.path === 'string') {
      const dir = listProjectDirectories(this.manager.allowedWorkdirs, input.path);
      const path = realpathSync(dir.path);
      reference = { ...base, kind: 'directory', title: basename(path) || path, path };
    } else throw new HttpError(400, 'expected a thread or directory reference');
    this.store.transaction(() => {
      this.store.db.prepare('INSERT INTO context_references VALUES (?, ?)').run(reference.id, JSON.stringify(reference));
      if (reference.kind === 'thread' && reference.snapshotSeq !== undefined) this.store.toolHistory.pinSegments(this.segments(reference));
      if (reference.kind === 'message') this.store.db.prepare('INSERT INTO context_reference_messages VALUES (?, ?)').run(reference.id, input.text as string);
    });
    return reference;
  }

  get(id: unknown): ContextReference {
    if (typeof id !== 'string') throw new HttpError(400, 'reference id is required');
    const row = this.store.db.prepare('SELECT data FROM context_references WHERE id=?').get(id) as { data: string } | undefined;
    if (!row) throw new HttpError(404, 'reference no longer exists');
    return JSON.parse(row.data) as ContextReference;
  }

  private check(reference: ContextReference) {
    if (reference.kind === 'message') return;
    if (reference.kind === 'directory') {
      listProjectDirectories(this.manager.allowedWorkdirs, reference.path);
      if (realpathSync(reference.path) !== reference.path) throw new HttpError(409, 'referenced directory has moved');
      return;
    }
    if (!this.store.getThread(reference.sourceId!)) throw new HttpError(404, 'source conversation no longer exists on this machine');
    if (reference.snapshotSeq !== undefined && (this.store.db.prepare("SELECT 1 FROM events WHERE thread_id=? AND seq>? AND type='thread.historyChanged' LIMIT 1").get(reference.sourceId!, reference.snapshotSeq)
      || this.store.history.latest(reference.sourceId!) < reference.snapshotSeq)) throw new HttpError(409, 'referenced history changed; select the conversation again');
  }

  granted(owner: string, id: string): boolean {
    return Boolean(this.store.db.prepare('SELECT 1 FROM context_reference_grants WHERE owner=? AND reference=?').get(owner, id));
  }

  ids(owner: string, through = Number.MAX_SAFE_INTEGER): string[] {
    return (this.store.db.prepare('SELECT reference FROM context_reference_grants WHERE owner=? AND at_seq<=? ORDER BY rowid').all(owner, through) as Array<{ reference: string }>).map(row => row.reference);
  }

  /** Canonical wire is retained for UI recovery, but only the separate human attachment field grants. */
  prepare(owner: string, text: string, fromUser: boolean, handoverFrom?: string, attached?: unknown, inherited: readonly string[] = []): { text: string; displayText: string; references: ContextReference[] } {
    const ids = new Set<unknown>();
    if (attached !== undefined) {
      if (!fromUser) throw new HttpError(403, 'only an authenticated human send can attach references');
      if (!Array.isArray(attached) || attached.length > 12 || attached.some(id => typeof id !== 'string')) throw new HttpError(400, 'references must contain at most 12 reference ids');
      attached.forEach(id => ids.add(id));
    } else {
      for (const match of text.matchAll(WIRE)) {
        let values: unknown;
        try { values = JSON.parse(match[1] ?? match[2] ?? ''); } catch { throw new HttpError(400, 'invalid context references'); }
        if (!Array.isArray(values) || values.length > 12) throw new HttpError(400, 'at most 12 references may be attached');
        for (const value of values) {
          const id = value?.id;
          if (typeof id !== 'string' || !this.granted(owner, id) && !(handoverFrom && inherited.includes(id) && this.granted(handoverFrom, id))) throw new HttpError(403, 'send visible references in the separate attachment field');
          ids.add(id);
        }
      }
    }
    if (ids.size > 12) throw new HttpError(400, 'at most 12 references may be attached');
    const references = [...ids].map(id => {
      const reference = this.get(id);
      this.check(reference);
      // Never trust the clipboard or the display wire for a source title or path.
      const source = reference.kind === 'thread' ? this.store.getThread(reference.sourceId!) : null;
      return source ? { ...reference, title: source.title, path: source.cwd } : reference;
    });
    const body = referenceBody(text);
    const displayText = referenceDisplay(body, references);
    const instructions = references.map(reference => reference.kind === 'directory'
      ? `参考目录 ${JSON.stringify(reference.path)}：只读相关文件，不切换工作目录。`
      : `参考${reference.kind === 'message' ? '消息' : '会话'} ${JSON.stringify(reference.title)}：\`loopx-context references ${reference.id}${reference.kind === 'thread' ? reference.turnId ? ` --turn ${shellArgument(reference.turnId)}` : ' --user-inputs' : ''}\`（只读；按返回的 command 继续）。`);
    return { references, displayText, text: [body, instructions.join('\n')].filter(Boolean).join('\n\n') };
  }

  grant(owner: string, references: ContextReference[]) {
    for (const reference of references) this.store.db.prepare('INSERT OR IGNORE INTO context_reference_grants (owner, reference, at_seq) VALUES (?, ?, ?)').run(owner, reference.id, this.store.history.latest(owner) + 1);
  }

  /** Copy the set once at the handover boundary; later grants on the predecessor are not followed. */
  inherit(source: string, target: string, ids = this.ids(source)) {
    this.grant(target, ids.map(id => this.get(id)));
  }

  private segments(reference: ContextReference): ChainSegment[] {
    if (reference.kind !== 'thread') return [];
    if (reference.segments) return reference.segments;
    if (!reference.pointer) {
      const source = this.manager.getThread(reference.sourceId!);
      return [{ id: source.id, title: source.title, updatedAt: source.updatedAt, archived: Boolean(source.archivedAt), lowerSeq: 0, upperSeq: reference.snapshotSeq! }];
    }
    return this.manager.handoverChain({ id: reference.sourceId! });
  }

  private snapshot(owner: string, reference: ContextReference, input: Record<string, unknown>, scope: string, nested = false): HistorySnapshot {
    if (input.snapshot !== undefined) return this.history.get(owner, scope, input.snapshot);
    if (reference.pointer && reference.snapshotSeq === undefined && (input.before !== undefined || input.cursor !== undefined || integer(input.offset, 0) > 0)) throw new HttpError(400, 'continue with the snapshot and command from the previous response');
    const segments = this.segments(reference);
    const refs = nested || !reference.pointer ? [] : segments.flatMap(segment => this.ids(segment.id, segment.upperSeq ?? this.store.history.latest(segment.id)));
    return this.history.freeze(owner, scope, segments, refs);
  }

  read(owner: string, input: Record<string, unknown>): unknown {
    if (owner === 'operator') throw new HttpError(403, 'references require thread-scoped credentials');
    const root = this.get(input.id);
    if (!this.granted(owner, root.id)) throw new HttpError(403, 'reference is not attached to this conversation');
    this.check(root);
    let reference = root;
    let prefix = `loopx-context references ${root.id}`;
    let scope = `reference:${root.id}`;
    let nested = false;
    if (input.via !== undefined) {
      const parent = this.history.get(owner, scope, input.parentSnapshot);
      if (typeof input.via !== 'string' || !parent.references.includes(input.via)) throw new HttpError(403, 'reference is outside the pointer\'s one-level scope');
      reference = this.get(input.via);
      this.check(reference);
      nested = true;
      scope += `:via:${reference.id}:${parent.id}`;
      prefix += ` --via ${reference.id} --parent-snapshot ${parent.id}`;
    } else if (input.parentSnapshot !== undefined) throw new HttpError(400, '--parent-snapshot requires --via');
    if (reference.kind === 'directory') return reference;
    if (reference.kind === 'message') {
      if (['turn', 'tool', 'tools', 'turns', 'before', 'userInputs', 'input', 'answer', 'cursor', 'segment', 'snapshot'].some(key => input[key] !== undefined)) throw new HttpError(400, 'a message reference only accepts --offset');
      const row = this.store.db.prepare('SELECT text FROM context_reference_messages WHERE reference=?').get(reference.id) as { text: string } | undefined;
      if (!row) throw new HttpError(404, 'message snapshot not found');
      const chars = Array.from(row.text);
      const offset = integer(input.offset, 0, 0, chars.length);
      const nextOffset = offset + 16000 < chars.length ? offset + 16000 : null;
      return { reference, text: chars.slice(offset, offset + 16000).join(''), offset, length: chars.length, nextOffset,
        command: nextOffset === null ? null : `${prefix} --offset ${nextOffset}` };
    }
    const snapshot = this.snapshot(owner, reference, input, scope, nested);
    const result = this.history.read(snapshot, input, prefix);
    return { ...result, reference, ...(!nested ? { references: snapshot.references.map(id => {
      const value = this.get(id);
      return { id, kind: value.kind, title: value.title,
        command: `loopx-context references ${root.id} --via ${id} --parent-snapshot ${snapshot.id}${value.kind === 'thread' ? ' --user-inputs' : ''}` };
    }) } : {}) };
  }

  isSessionRetrievalEnabled(): boolean {
    return isWorkerSessionRetrievalEnabled(this.store);
  }

  sessionRetrievalPromptMode(): SessionRetrievalPromptMode {
    return resolveWorkerSessionRetrievalPromptMode(this.store);
  }

  /**
   * Deterministic zero-model situation detector for `T_gated` prompt admission.
   * Routine turns with no handoff/peer/failed-worker/repeated-failure signal emit zero prompt lines.
   */
  gatedRetrievalHints(owner: string, binding: LoopxBinding): GoalContextRetrievalHints {
    if (!this.isSessionRetrievalEnabled()) return {};
    const peerEligible = Boolean(
      binding.goalInstanceId && !binding.goalMissing && (binding.basis === 'workbench' || binding.basis === 'core'),
    );
    let peers = false;
    let hasOtherThreadRef = false;
    for (const refId of this.ids(owner)) {
      let reference: ContextReference;
      try {
        reference = this.get(refId);
        if (reference.kind !== 'thread' || !reference.sourceId || reference.sourceId === owner) continue;
        this.check(reference);
      } catch {
        continue;
      }
      const sourceThread = this.store.getThread(reference.sourceId);
      if (!sourceThread) continue;
      if (sourceThread.archivedAt) {
        hasOtherThreadRef = true;
        continue;
      }
      const peer = peerEligible ? this.manager.loopx?.binding(reference.sourceId) : null;
      if (
        peerEligible &&
        peer &&
        !peer.goalMissing &&
        peer.goalId === binding.goalId &&
        peer.goalInstanceId === binding.goalInstanceId &&
        (peer.basis === 'workbench' || peer.basis === 'core')
      ) {
        peers = true;
      } else {
        hasOtherThreadRef = true;
      }
    }

    const scopedTaskIds = [
      ...queryScopedStewardChildren(this.store.db, {
        goalId: binding.goalId,
        parentThreadId: owner,
        goalInstanceId: binding.goalInstanceId ?? null,
      }).taskIds,
    ];

    let workers = false;
    if (scopedTaskIds.length > 0) {
      const placeholders = scopedTaskIds.map(() => '?').join(', ');
      workers = Boolean(
        this.store.db
          .prepare(
            `SELECT 1 FROM steward_tasks st
             WHERE st.id IN (${placeholders})
               AND st.thread_id IS NOT NULL AND st.thread_id != ?
               AND (
                 st.status IN ('failed', 'cancelled', 'user_intervened')
                 OR (st.error_message IS NOT NULL AND TRIM(st.error_message) != '')
                 OR EXISTS (
                   SELECT 1 FROM events e
                   WHERE e.thread_id = st.thread_id
                     AND (
                       (st.last_turn_id IS NOT NULL AND e.turn_id = st.last_turn_id)
                       OR (st.last_turn_id IS NULL AND e.ts >= COALESCE(st.started_at, st.created_at))
                     )
                     AND ${FAILED_EVENT_SQL}
                 )
               )
             LIMIT 1`,
          )
          .get(...scopedTaskIds, owner),
      );
    }

    let handover =
      hasOtherThreadRef ||
      this.manager.handoverChain({ id: owner }).some((seg) => seg.id !== owner) ||
      [...this.manager.forkFamilyIds(owner)].some((id) => id !== owner);
    if (!handover && !peers) {
      const repeatedFailures = this.store.db
        .prepare(
          `WITH recent_turns AS (
             SELECT turn_id
             FROM events
             WHERE thread_id = ? AND turn_id IS NOT NULL
             GROUP BY turn_id
             ORDER BY MAX(seq) DESC
             LIMIT 4
           )
           SELECT COUNT(DISTINCT e.turn_id) AS failed_turns
           FROM events e
           JOIN recent_turns rt ON rt.turn_id = e.turn_id
           WHERE e.thread_id = ?
             AND ${FAILED_EVENT_SQL}`,
        )
        .get(owner, owner) as { failed_turns?: number } | undefined;
      handover = (repeatedFailures?.failed_turns ?? 0) >= 2;
    }

    return {
      ...(workers ? { workers: true } : {}),
      ...(peers ? { peers: true } : {}),
      ...(handover ? { handover: true } : {}),
    };
  }

  workerSessionReader?: (owner: string, goalId: string, input: Record<string, unknown>) => WorkerSessionRetrievalResponse;

  /** Automatic reads never widen a direct edge through reference grants or fork-family merging. */
  autoShortRetrieval(owner: string, binding: LoopxBinding, question: string, report?: ChildTaskReport): string[] {
    try {
      const { goalId, goalInstanceId } = binding;
      const current = this.manager.loopx?.binding(owner);
      if (!question.trim() || !goalInstanceId || binding.goalMissing ||
          (binding.basis !== 'workbench' && binding.basis !== 'core') ||
          !this.isSessionRetrievalEnabled() || this.sessionRetrievalPromptMode() !== 'auto_short' ||
          !current || current.goalMissing || current.goalId !== goalId || current.goalInstanceId !== goalInstanceId ||
          current.basis !== binding.basis) return [];
      if (report) {
        const item = report.items.find(i => i.status === 'completed' || i.status === 'idle');
        const read = this.workerSessionReader;
        if (!read || !item?.threadId || item.threadId === owner) return [];
        const scope = { goalId, parentThreadId: owner, goalInstanceId };
        if (!queryScopedStewardChildren(this.store.db, scope).taskIds.has(item.taskId)) return [];
        const task = this.store.db.prepare(`SELECT t.last_turn_id FROM steward_tasks t
          JOIN steward_task_supervision s ON s.task_id=t.id
          WHERE t.id=? AND t.thread_id=? AND t.status='idle'
            AND s.review_status='pending_verification' AND s.last_reviewed_turn_id=t.last_turn_id`)
          .get(item.taskId, item.threadId) as { last_turn_id: string | null } | undefined;
        if (!task?.last_turn_id) return [];
        const rows = admittedBindings(this.store, item.threadId, undefined,
          { goalId, parent: owner, lifetime: goalInstanceId }, { requestId: item.taskId, turnId: task.last_turn_id });
        if (rows.length !== 1 || rows[0].request_id !== item.taskId) return [];
        return autoShortEvidence(question, 'workers', opaqueSessionRef(item.threadId),
          input => read(owner, goalId, { ...input, requestId: item.taskId, bindingRef: rows[0].binding_ref }));
      }

      const thread = this.store.getThread(owner);
      if (!thread) return [];
      const previous = thread.forkedFrom;
      let id = owner;
      let maxSeq: number;
      if (previous && previous !== owner && !this.store.db.prepare(
        "SELECT 1 FROM events WHERE thread_id=? AND type='turn.started' LIMIT 1").get(owner)) {
        const source = this.manager.loopx?.binding(previous);
        if (!source || source.goalMissing || source.goalId !== goalId || source.goalInstanceId !== goalInstanceId ||
            (source.basis !== 'workbench' && source.basis !== 'core')) return [];
        const ceiling = this.forkCeiling(owner, previous);
        if (!ceiling) return [];
        maxSeq = ceiling;
        id = previous;
      } else {
        if (!this.repeatedFailure(owner)) return [];
        maxSeq = this.store.history.latest(owner);
      }
      const sessionRef = opaqueSessionRef(id);
      const target: WorkerSessionBindingTarget = {
        targetAgentId: id, targetName: id, threadId: id, sessionRef,
        role: id === owner ? 'self' : 'handover_ancestor', hostObservedState: this.store.getThread(id)?.status ?? 'idle',
        requestIds: [], todoIds: [], maxSeq,
      };
      return autoShortEvidence(question, 'handover', sessionRef,
        input => this.readScopedSession(owner, parseSessionRetrievalInput(input), [target]));
    } catch {
      // Missing optional ledgers or unavailable history must not block a normal turn.
      return [];
    }
  }

  /** Reuse the same creation boundary for the ordinary fork anchor and the optional evidence. */
  forkCeiling(owner: string, previous: string): number | undefined {
    const edge = this.store.db.prepare(`SELECT data->>'$.forkedFrom' AS source, data->>'$.sourceUpperSeq' AS ceiling
      FROM events WHERE thread_id=? AND type='thread.updated' AND turn_id IS NULL
        AND data->>'$.forkedFrom' IS NOT NULL ORDER BY seq LIMIT 1`).get(owner);
    if (edge?.source !== previous || edge.ceiling == null) return undefined;
    const ceiling = edge.ceiling;
    if (typeof ceiling !== 'number' || !Number.isSafeInteger(ceiling) || ceiling < 0 ||
        this.store.history.latest(previous) < ceiling || this.store.db.prepare(
          "SELECT 1 FROM events WHERE thread_id=? AND seq>? AND type='thread.historyChanged' LIMIT 1"
        ).get(previous, ceiling)) return 0;
    return ceiling;
  }

  private repeatedFailure(owner: string): boolean {
    return Boolean(this.store.db.prepare(`WITH tail AS (
      SELECT seq, turn_id, type, CASE WHEN type IN ('tool.start','tool.end','turn.error') THEN data END AS data
      FROM events WHERE thread_id=? ORDER BY seq DESC LIMIT 256
    ), recent AS (
      SELECT turn_id FROM tail WHERE turn_id IS NOT NULL GROUP BY turn_id ORDER BY MAX(seq) DESC LIMIT 2
    ), failures AS (
      SELECT e.turn_id, e.type,
        COALESCE(e.data->>'$.tool', e.data->>'$.name', s.data->>'$.tool', s.data->>'$.name', s.data->>'$.kind') AS tool,
        COALESCE(e.data->>'$.exitCode', e.data->>'$.exit_code', e.data->>'$.code') AS code
      FROM tail e JOIN recent r ON r.turn_id=e.turn_id
      LEFT JOIN tail s ON e.type='tool.end' AND s.turn_id=e.turn_id
        AND s.type='tool.start' AND s.seq<e.seq AND s.data->>'$.id'=e.data->>'$.id'
      WHERE ${FAILED_EVENT_SQL}
    ) SELECT 1 FROM failures WHERE (type='tool.end' AND trim(tool)!='') OR (type='turn.error' AND code IS NOT NULL)
      GROUP BY type, tool, code HAVING COUNT(DISTINCT turn_id)=2 LIMIT 1`).get(owner));
  }

  private getSessionRetrieval(): WorkerSessionRetrieval {
    if (!this.isSessionRetrievalEnabled()) {
      return this.disabledSessionRetrieval;
    }
    if (!this.sessionRetrieval) {
      this.sessionRetrieval = new WorkerSessionRetrieval(new WorkbenchSessionRetrievalProvider(this.store));
    }
    return this.sessionRetrieval;
  }

  /**
   * High-frequency Agent Handoff / identity-transition session retrieval over existing
   * read-only handover chain, granted thread references, and fork-family bounds.
   * Strictly honors each segment's `upperSeq` ceiling (`maxSeq`) so recipients never see
   * events appended to an ancestor after the handoff boundary.
   */
  retrieveSession(owner: string, input: Record<string, unknown>, peerGoal?: string): WorkerSessionRetrievalResponse {
    const parsed = parseSessionRetrievalInput(input);
    const caller = peerGoal ? this.manager.loopx?.binding(owner) : null;
    const peerAllowed = caller && caller.goalId === peerGoal && caller.goalInstanceId &&
      !caller.goalMissing && (caller.basis === 'workbench' || caller.basis === 'core');
    if (peerGoal && !peerAllowed) parsed.scopeRejectedReason = 'cross_scope_mismatch';
    const chain = peerGoal ? [] : this.manager.handoverChain({ id: owner });

    const targetMap = new Map<string, WorkerSessionBindingTarget>();
    const mergeSegmentTarget = (
      seg: ChainSegment,
      role: string,
      maxSeq: number | undefined,
    ) => {
      const existing = targetMap.get(seg.id);
      if (existing) {
        if (existing.maxSeq !== undefined) {
          existing.maxSeq = maxSeq === undefined ? undefined : Math.max(existing.maxSeq, maxSeq);
        }
        return;
      }
      const th = this.store.getThread(seg.id);
      targetMap.set(seg.id, {
        targetAgentId: seg.id,
        targetName: th?.title || seg.title || seg.id,
        threadId: seg.id,
        sessionRef: opaqueSessionRef(seg.id),
        role,
        hostObservedState: th?.status ?? (seg.archived ? 'archived' : 'idle'),
        requestIds: [],
        todoIds: parsed.todoId ? this.store.threadTodoIds(seg.id) : [],
        ...(maxSeq !== undefined ? { maxSeq } : {}),
      });
    };

    for (const seg of chain) {
      mergeSegmentTarget(seg, seg.id === owner ? 'self' : 'handover_ancestor', seg.upperSeq);
    }

    for (const refId of this.ids(owner)) {
      let reference: ContextReference;
      try {
        reference = this.get(refId);
        if (reference.kind !== 'thread') continue;
        this.check(reference);
      } catch {
        continue;
      }
      for (const seg of this.segments(reference)) {
        if (peerGoal) {
          // A Goal binding is a filter on an actual reference grant. Never
          // inherit the peer's predecessors, fork family or private siblings.
          if (!peerAllowed || seg.id === owner || seg.id !== reference.sourceId || seg.archived || seg.lowerSeq) continue;
          const peer = this.manager.loopx?.binding(seg.id);
          if (!peer || peer.goalMissing || peer.goalId !== peerGoal || peer.goalInstanceId !== caller.goalInstanceId ||
              (peer.basis !== 'workbench' && peer.basis !== 'core')) continue;
          mergeSegmentTarget(seg, 'peer', seg.upperSeq);
        } else {
          mergeSegmentTarget(seg, 'referenced_thread', seg.upperSeq);
        }
      }
    }

    for (const famId of peerGoal ? [] : this.manager.forkFamilyIds(owner)) {
      const famThread = this.store.getThread(famId);
      if (!famThread) continue;
      mergeSegmentTarget(
        {
          id: famThread.id,
          title: famThread.title,
          updatedAt: famThread.updatedAt,
          archived: Boolean(famThread.archivedAt),
          lowerSeq: 0,
        },
        famId === owner ? 'self' : 'fork_peer',
        undefined,
      );
    }

    const nonSelfTargets = [...targetMap.values()].filter((t) => t.threadId !== owner);
    const explicitSelfRequested =
      parsed.target === owner ||
      parsed.sessionRef === opaqueSessionRef(owner);
    const candidateTargets =
      explicitSelfRequested || nonSelfTargets.length === 0
        ? [...targetMap.values()]
        : nonSelfTargets;

    return this.readScopedSession(owner, parsed, candidateTargets, peerGoal);
  }

  private readScopedSession(owner: string, parsed: ReturnType<typeof parseSessionRetrievalInput>,
    candidateTargets: WorkerSessionBindingTarget[], peerGoal?: string) {
    const resolved = resolveScopedSessionTargets(
      candidateTargets,
      parsed,
      (tid) => Boolean(this.store.getThread(tid)),
      this.isSessionRetrievalEnabled() ? { store: this.store } : undefined,
    );

    return this.getSessionRetrieval().execute(
      {
        operation: parsed.operation,
        scope: {
          schema_version: WORKER_SESSION_SCOPE_SCHEMA,
          unit_scope_id: peerGoal ? `goal:${peerGoal}:${owner}` : `handover:${owner}`,
          ...(peerGoal ? { goal_id: peerGoal } : {}),
          caller_agent_id: owner,
          ...(parsed.target ? { target_agent_id: parsed.target } : {}),
          ...(parsed.requestId ? { request_id: parsed.requestId } : {}),
          ...(parsed.todoId ? { todo_id: parsed.todoId } : {}),
          ...(parsed.sessionRef ? { session_ref: parsed.sessionRef } : {}),
        },
        execute: parsed.execute,
        query: parsed.query,
        eventRef: parsed.eventRef,
        facets: parsed.facets,
        limit: parsed.limit,
        offset: parsed.offset,
        maxChars: parsed.maxChars,
      },
      resolved,
    );
  }

  /** Dynamic permission checks share exactly the route shown by the handover outline. */
  async command(owner: string, input: Record<string, unknown>) {
    if (owner === 'operator') throw new HttpError(403, 'history requires thread-scoped credentials');
    this.manager.getThread(owner);
    if (input.op === 'session') {
      if (input.scope !== undefined && input.scope !== 'handover') throw new HttpError(403, 'invalid_session_scope');
      return this.retrieveSession(owner, input);
    }
    const chain = this.manager.handoverChain({ id: owner });
    if (input.op === 'handover') return { threadId: owner, scope: 'self-and-ancestors',
      segments: await Promise.all(chain.map(async segment => ({ ...segment, ...await this.manager.handoverLocation(segment.id),
        command: `loopx-context history ${shellArgument(segment.id)} --user-inputs` }))), missingSource: null };
    if (input.op !== 'history') throw new HttpError(403, 'history credentials are read-only');
    if (typeof input.target !== 'string' || !input.target) throw new HttpError(400, 'thread id is required');
    let segments = chain.filter(segment => segment.id === input.target);
    for (const id of this.ids(owner)) {
      const reference = this.get(id);
      if (reference.kind !== 'thread') continue;
      const allowed = this.segments(reference).filter(segment => segment.id === input.target);
      if (allowed.length) { this.check(reference); segments.push(...allowed); }
    }
    if (!segments.length && this.manager.forkFamilyIds(owner).has(input.target)) {
      const targetThread = this.store.getThread(input.target);
      if (targetThread) {
        segments.push({
          id: targetThread.id,
          title: targetThread.title,
          updatedAt: targetThread.updatedAt,
          archived: Boolean(targetThread.archivedAt),
          lowerSeq: 0,
          upperSeq: this.store.history.latest(targetThread.id),
        });
      }
    }
    if (!segments.length) throw new HttpError(403, 'thread outside handover chain or attached references');
    // Merge overlapping grants, without filling a gap between disjoint authorized stretches.
    segments = segments.sort((a, b) => (a.lowerSeq ?? 0) - (b.lowerSeq ?? 0)).reduce<ChainSegment[]>((out, segment) => {
      const previous = out.at(-1);
      if (previous && (previous.upperSeq ?? 0) >= (segment.lowerSeq ?? 0)) previous.upperSeq = Math.max(previous.upperSeq ?? 0, segment.upperSeq ?? 0);
      else out.push({ ...segment });
      return out;
    }, []);
    const scope = `history:${input.target}`;
    let snapshot: HistorySnapshot;
    if (typeof input.snapshot === 'string' && !/^\d+$/.test(input.snapshot)) snapshot = this.history.get(owner, scope, input.snapshot);
    else {
      if ((input.before !== undefined || input.cursor !== undefined || integer(input.offset, 0) > 0) && input.snapshot === undefined) throw new HttpError(400, 'continuing a read requires --snapshot from the previous response');
      if (input.snapshot !== undefined) {
        const upper = integer(input.snapshot, 0);
        if (upper > Math.max(...segments.map(segment => segment.upperSeq ?? 0))) throw new HttpError(403, 'snapshot exceeds authorized history');
        segments = segments.map(segment => ({ ...segment, upperSeq: Math.min(segment.upperSeq ?? 0, upper) }));
      }
      snapshot = this.history.freeze(owner, scope, segments);
    }
    // Detaching a link invalidates existing tokens instead of making them an authority of their own.
    if (snapshot.segments.some(saved => !segments.some(segment => (segment.lowerSeq ?? 0) <= saved.lowerSeq! && (segment.upperSeq ?? 0) >= saved.upperSeq!))) throw new HttpError(403, 'snapshot is no longer in the authorized chain');
    return this.history.read(snapshot, input, `loopx-context history ${shellArgument(input.target)}`);
  }
}
