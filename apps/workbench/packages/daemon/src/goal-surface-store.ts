import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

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

// Reserve before dispatch so a failed answer or a process exit cannot refund a call.
export function reserveReactiveAttempt(dataDir: string, goalId: string, agent: string, model: string, now: number,
  userGenerated: boolean) {
  return withReactiveState(dataDir, db => {
    const grant = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId);
    // A previously enabled store can recover a manual choice, never an old automatic fallback.
    if (!grant && userGenerated) db.prepare('INSERT INTO grants VALUES (?, ?, ?)').run(goalId, agent, model);
    else if (grant?.agent !== agent || grant.model !== model) return 'reactive_authorization_changed';
    db.prepare('DELETE FROM attempts WHERE at <= ?').run(now - 3_600_000);
    const attempts = db.prepare('SELECT at FROM attempts WHERE goal = ? ORDER BY at').all(goalId);
    if (attempts.length >= 6 || attempts.some(row => now - Number(row.at) < 60_000)) return 'limited';
    db.prepare('INSERT INTO attempts VALUES (?, ?)').run(goalId, now);
    return 'reserved';
  });
}
