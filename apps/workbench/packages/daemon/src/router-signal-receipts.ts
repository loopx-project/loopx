import { createHash } from 'node:crypto';
import { closeSync, fsyncSync, lstatSync, mkdirSync, openSync } from 'node:fs';
import { dirname, join } from 'node:path';
import type { DatabaseSync } from 'node:sqlite';
import { renamedPath } from './config.js';

/** Only the channel can attach these to an input; JSON sent to the public turns endpoint cannot. */
export const routerSignalKeys = Symbol('Router signal keys');

type DeliveryState = 'queued' | 'started' | 'withdrawn';
const interruptedTurn = "(type='turn.error' OR (type='turn.done' AND json_extract(data,'$.stopReason')='cancelled'))";
const unsettledReceipt = "state='started' AND todo_id IS NULL AND todo_withdrawn=0";
const workerIn = (state: 'queued' | 'unconfirmed') => `EXISTS (SELECT 1 FROM json_each(disposition,'$.workerStates') w WHERE json_extract(w.value,'$.state')='${state}')`;
const workerQueued = workerIn('queued');
const workerHeld = workerIn('unconfirmed');
const workerPending = `json(CASE WHEN ${workerQueued} THEN 'true' ELSE 'false' END)`;
const routedSignal = `(json_extract(disposition,'$.outcome') IN ('router','delivered','queued') OR ${workerHeld})`;
const holdSignal = `'$.outcome','unconfirmed','$.reason','router-turn-interrupted','$.pending',${workerPending}`;
const withdrawnOutcome = `CASE WHEN ${workerHeld} THEN 'unconfirmed' WHEN json_array_length(disposition,'$.deliveries') > 0 THEN 'delivered'
  WHEN ${workerQueued} THEN 'queued' ELSE 'withdrawn' END`;

interface RouterIntake {
  scope: string;
  threadId?: string;
  turnId?: string;
  notice?: object[];
}

export interface RouterReceipt {
  threadId: string;
  turnId: string;
  state: DeliveryState;
  todoId: string | null;
  todoIntent: string | null;
  todoWithdrawn: number;
}

export function routerSourceRef(key: string): string {
  return createHash('sha256').update(key).digest('hex');
}

// Kept beside the collector cursor, independently of a restored hub database. The empty marker
// means an attempt may have begun; only the receiver can prove the turn or its business result.
const witnessDir = (directory: string) => renamedPath(join(directory, '.loopx-workbench', 'router-receipts'), join(directory, '.loochat', 'router-receipts'));

export function routerAttemptExists(directory: string, key: string): boolean {
  const ref = routerSourceRef(key);
  for (const dir of [join(directory, '.loopx-workbench', 'router-receipts'), join(directory, '.loochat', 'router-receipts')]) {
    try { lstatSync(join(dir, ref)); return true; }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error; }
  }
  return false;
}

function syncDirectory(path: string): void {
  if (process.platform === 'win32') return;
  const descriptor = openSync(path, 'r');
  try { fsyncSync(descriptor); } finally { closeSync(descriptor); }
}

function witnessAttempts(directory: string, keys: readonly string[], withdrawing = false): void {
  const root = witnessDir(directory);
  const metaDir = dirname(root);
  for (const [parent, child] of [[directory, metaDir], [metaDir, root]]) {
    try { mkdirSync(child, { mode: 0o700 }); syncDirectory(parent); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST' || !lstatSync(child).isDirectory()) throw error;
    }
  }
  for (const key of keys) {
    try {
      const descriptor = openSync(join(root, routerSourceRef(key)), 'wx', 0o600);
      try { fsyncSync(descriptor); } finally { closeSync(descriptor); }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
      if (!withdrawing) throw new RouterSignalConflict(key);
    }
  }
  syncDirectory(root);
}

export class RouterSignalConflict extends Error {
  constructor(readonly key: string) { super('Router delivery already belongs to an earlier request'); }
}

/** The receiving Router owns these rows. Restoring a collector cursor or signal archive does not erase them. */
export class RouterSignalReceipts {
  constructor(private readonly db: DatabaseSync) {
    db.exec(`CREATE TABLE IF NOT EXISTS router_signal_receipts (
      signal_key TEXT PRIMARY KEY, thread_id TEXT NOT NULL, turn_id TEXT NOT NULL,
      state TEXT NOT NULL, todo_id TEXT, todo_intent TEXT, todo_withdrawn INTEGER NOT NULL DEFAULT 0
    ); CREATE INDEX IF NOT EXISTS router_signal_turn ON router_signal_receipts(thread_id,turn_id);
      CREATE INDEX IF NOT EXISTS router_signal_todo ON router_signal_receipts(todo_id) WHERE todo_id IS NOT NULL`);
  }

  read(key: string): RouterReceipt | undefined {
    return this.db.prepare(`SELECT thread_id AS threadId, turn_id AS turnId, state, todo_id AS todoId, todo_intent AS todoIntent, todo_withdrawn AS todoWithdrawn
      FROM router_signal_receipts WHERE signal_key = ?`).get(key) as unknown as RouterReceipt | undefined;
  }

  intake(key: string): RouterIntake | undefined {
    const row = this.db.prepare('SELECT router_intake FROM signals WHERE key=?').get(key);
    return typeof row?.router_intake === 'string' ? JSON.parse(row.router_intake) : undefined;
  }

  keepNotice(key: string, lines: object[]): void {
    this.db.prepare("UPDATE signals SET router_intake=json_insert(router_intake,'$.notice',json(?)) WHERE key=?")
      .run(JSON.stringify(lines), key);
  }

  /** Called inside the same transaction as turn.started, or before exposing a volatile queue entry. */
  record(keys: readonly string[], threadId: string, turnId: string, state: 'queued' | 'started', directory: string): void {
    const bind = this.db.prepare(`INSERT INTO router_signal_receipts (signal_key, thread_id, turn_id, state)
      VALUES (?, ?, ?, ?) ON CONFLICT(signal_key) DO UPDATE SET turn_id=excluded.turn_id, state=excluded.state
      WHERE router_signal_receipts.state='queued' AND router_signal_receipts.thread_id=excluded.thread_id`);
    const checkpoint = this.db.prepare(`UPDATE signals SET router_intake=json_set(router_intake,'$.threadId',?,'$.turnId',?),
      disposition=json_set(disposition,'$.pending',json(CASE WHEN ${workerQueued} THEN 'true' ELSE ? END)) WHERE key=?`);
    for (const key of keys) {
      if (!bind.run(key, threadId, turnId, state).changes) throw new RouterSignalConflict(key);
      checkpoint.run(threadId, turnId, state === 'queued' ? 'true' : 'false', key);
    }
    if (state === 'started') {
      for (const key of keys) if (routerAttemptExists(directory, key)) throw new RouterSignalConflict(key);
      witnessAttempts(directory, keys);
    }
  }

  waiting(threadId: string): string[] {
    return this.db.prepare("SELECT signal_key FROM router_signal_receipts WHERE state='queued' AND thread_id=?")
      .all(threadId).map(row => String(row.signal_key));
  }

  withdraw(keys: readonly string[], threadId: string, directory: string, queueId?: string): void {
    const cancel = this.db.prepare("UPDATE router_signal_receipts SET state='withdrawn' WHERE signal_key=? AND thread_id=? AND state='queued' AND (? IS NULL OR turn_id=?)");
    const withdrawn = keys.filter(key => cancel.run(key, threadId, queueId ?? null, queueId ?? null).changes);
    if (withdrawn.length) {
      witnessAttempts(directory, withdrawn, true);
      const archive = this.db.prepare(`UPDATE signals SET disposition=json_set(json_remove(disposition,'$.reason'),
        '$.outcome',${withdrawnOutcome},'$.pending',${workerPending},'$.threadId',COALESCE(json_extract(disposition,'$.deliveries[0].threadId'),?)) WHERE key=?`);
      for (const key of withdrawn) archive.run(threadId, key);
    }
  }

  move(keys: readonly string[], from: string, to: string, queueId: string): void {
    const move = this.db.prepare("UPDATE router_signal_receipts SET thread_id=? WHERE signal_key=? AND thread_id=? AND state='queued' AND turn_id=?");
    const checkpoint = this.db.prepare("UPDATE signals SET router_intake=json_set(router_intake,'$.threadId',?) WHERE key=? AND json_extract(router_intake,'$.threadId')=? AND json_extract(router_intake,'$.turnId')=?");
    for (const key of keys) {
      if (move.run(to, key, from, queueId).changes) checkpoint.run(to, key, from, queueId);
    }
  }

  hasTurn(key: string, receipt: Pick<RouterReceipt, 'threadId' | 'turnId'>): boolean {
    return !!this.db.prepare(`SELECT 1 FROM events WHERE thread_id=? AND turn_id=? AND type='turn.started'
      AND EXISTS (SELECT 1 FROM json_each(data,'$.routerSignalRefs') WHERE value=?) LIMIT 1`)
      .get(receipt.threadId, receipt.turnId, routerSourceRef(key));
  }

  interrupted(receipt: RouterReceipt): boolean {
    return !!this.db.prepare(`SELECT 1 FROM events WHERE thread_id=? AND turn_id=? AND ${interruptedTurn} LIMIT 1`)
      .get(receipt.threadId, receipt.turnId);
  }

  markInterrupted(threadId: string, turnId: string): void {
    this.db.prepare(`UPDATE signals SET disposition=json_set(disposition,${holdSignal},'$.threadId',?)
      WHERE key IN (SELECT signal_key FROM router_signal_receipts WHERE thread_id=? AND turn_id=? AND ${unsettledReceipt})
      AND ${routedSignal}`).run(threadId, threadId, turnId);
  }

  /** Repair archives written before cancelled terminal events updated their Router disposition. */
  recoverInterrupted(): void {
    this.db.exec(`UPDATE signals AS s SET disposition=json_set(s.disposition,${holdSignal},'$.threadId',r.thread_id)
      FROM router_signal_receipts AS r WHERE s.key=r.signal_key AND ${unsettledReceipt} AND ${routedSignal}
      AND EXISTS (SELECT 1 FROM events WHERE thread_id=r.thread_id AND turn_id=r.turn_id AND ${interruptedTurn})`);
  }

  /** A partially restored receipt index can be repaired only from the original structured turn. */
  restoreStarted(key: string, threadId: string, turnId: string, todoId: string | null): RouterReceipt | undefined {
    if (this.hasTurn(key, { threadId, turnId })) this.db.prepare(`INSERT OR IGNORE INTO router_signal_receipts(signal_key,thread_id,turn_id,state,todo_id)
      VALUES (?,?,?,'started',?)`).run(key, threadId, turnId, todoId);
    return this.read(key);
  }

  sourceProposals(ref: string, router: string): string[] {
    const rows = this.db.prepare(`SELECT DISTINCT t.id FROM todos t JOIN todo_proposals p ON p.todo_id=t.id
      WHERE json_valid(t.source) AND json_extract(t.source,'$.ref')=? AND json_extract(t.source,'$.type') IN ('lark-message','lark-flag')
      AND t.parent_id IS NULL AND t.owner='me' AND json_extract(p.data,'$.kind')='add' AND json_extract(p.data,'$.threadId')=?
      LIMIT 2`).all(ref, router);
    return rows.map(row => String(row.id));
  }

  withdrewProposal(todoId: string): void {
    const changed = this.db.prepare('UPDATE router_signal_receipts SET todo_withdrawn=1 WHERE todo_id=?').run(todoId);
    if (changed.changes) this.db.prepare(`UPDATE signals SET disposition=json_set(
      CASE WHEN ${workerHeld} THEN json_remove(disposition,'$.reason') ELSE json_set(disposition,'$.reason','original-proposal-withdrawn') END,
      '$.outcome',${withdrawnOutcome},'$.pending',${workerPending})
      WHERE key IN (SELECT signal_key FROM router_signal_receipts WHERE todo_id=?)`).run(todoId);
  }

  saveProposal(key: string, todoId: string, intent: string): void {
    if (!this.db.prepare("UPDATE router_signal_receipts SET todo_id=?,todo_intent=? WHERE signal_key=? AND state='started' AND todo_id IS NULL")
      .run(todoId, intent, key).changes) throw new RouterSignalConflict(key);
  }
}
