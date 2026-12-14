import { existsSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

export const REACTIVE_HOURLY_LIMIT = 6;
export const REACTIVE_MIN_INTERVAL_MS = 60_000;
export const REACTIVE_WINDOW_MS = 3_600_000;

function withReactiveState<T>(dataDir: string, operation: (db: DatabaseSync) => T): T {
  const dir = join(dataDir, 'goal-surfaces');
  mkdirSync(dir, { recursive: true });
  const db = new DatabaseSync(join(dir, 'reactive.db'));
  try {
    db.exec(`
      BEGIN IMMEDIATE;
      CREATE TABLE IF NOT EXISTS grants (goal TEXT PRIMARY KEY, agent TEXT NOT NULL, model TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS attempts (goal TEXT NOT NULL, at INTEGER NOT NULL, PRIMARY KEY (goal, at));
    `);
    const result = operation(db);
    db.exec('COMMIT');
    return result;
  } finally {
    db.close();
  }
}

// Overrides describe the latest writer of each stage. Only explicit opt-in grants authority
// for the whole Goal, and a new grant never resets its budget.
export function authorizeReactivePair<T>(dataDir: string, goalId: string, agent: string, model: string, save: () => T): T {
  return withReactiveState(dataDir, db => {
    db.prepare('INSERT OR REPLACE INTO grants VALUES (?, ?, ?)').run(goalId, agent, model);
    return save();
  });
}

/** Read the local reactive budget without creating or migrating its database. */
export function readReactiveGovernance(dataDir: string, goalId: string, now: number): {
  hourlyUsed: number;
  authorizedPair: { agent: string; model: string } | null;
} {
  const file = join(dataDir, 'goal-surfaces', 'reactive.db');
  if (!existsSync(file)) return { hourlyUsed: 0, authorizedPair: null };
  let db: DatabaseSync | undefined;
  try {
    db = new DatabaseSync(file, { readOnly: true });
    const pair = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId) as
      { agent: string; model: string } | undefined;
    const result = db.prepare('SELECT COUNT(*) AS total FROM attempts WHERE goal = ? AND at > ?').get(goalId, now - REACTIVE_WINDOW_MS) as
      { total: number };
    return { hourlyUsed: Number(result.total) || 0, authorizedPair: pair ? { agent: pair.agent, model: pair.model } : null };
  } catch {
    return { hourlyUsed: 0, authorizedPair: null };
  } finally {
    db?.close();
  }
}

// Reserve before dispatch so a failed answer or a process exit cannot refund a call.
export function reserveReactiveAttempt(dataDir: string, goalId: string, agent: string, model: string, now: number,
  userGenerated: boolean) {
  return withReactiveState(dataDir, db => {
    const grant = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId);
    // A previously enabled store can recover a manual choice, never an old automatic fallback.
    if (!grant && userGenerated) db.prepare('INSERT INTO grants VALUES (?, ?, ?)').run(goalId, agent, model);
    else if (grant?.agent !== agent || grant.model !== model) return 'reactive_authorization_changed';
    db.prepare('DELETE FROM attempts WHERE at <= ?').run(now - REACTIVE_WINDOW_MS);
    const attempts = db.prepare('SELECT at FROM attempts WHERE goal = ? ORDER BY at').all(goalId);
    if (attempts.length >= REACTIVE_HOURLY_LIMIT || attempts.some(row => now - Number(row.at) < REACTIVE_MIN_INTERVAL_MS)) return 'limited';
    db.prepare('INSERT INTO attempts VALUES (?, ?)').run(goalId, now);
    return 'reserved';
  });
}
