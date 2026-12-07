/**
 * Before the rename to LoopX Workbench this app kept its keys under `rah.`, `rah_`, `rah:`,
 * `limi.`, `loochat.` and `loochat-`. Each one is copied once to its current name, unless that is
 * set already, so the saved token, drafts and preferences carry over. The old keys stay, for a
 * version from before to read. Imported before anything else, since some modules read their keys
 * when they load.
 */
const LEGACY_PREFIXES: [string, string][] = [['rah.', 'calli.'], ['rah_', 'calli_'], ['rah:', 'calli:'], ['limi.', 'calli.']];
const DONE_LEGACY = 'calli.storageMigrated';
const WORKBENCH_PREFIXES: [string, string][] = [['loochat.', 'loopx-workbench.'], ['loochat-', 'loopx-workbench-']];
const DONE_WORKBENCH = 'loopx-workbench.storageMigrated';

function migrateOnce(storage: Storage, doneKey: string, prefixes: readonly [string, string][]): void {
  // Only once: a key removed since, like the token on signing out, must not come back.
  if (storage.getItem(doneKey)) return;
  const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i)).filter((k): k is string => k !== null);
  for (const key of keys) {
    const prefix = prefixes.find(([from]) => key.startsWith(from));
    if (!prefix) continue;
    const next = prefix[1] + key.slice(prefix[0].length);
    const value = storage.getItem(key);
    if (value !== null && storage.getItem(next) === null) storage.setItem(next, value);
  }
  storage.setItem(doneKey, '1');
}

export function migrateStorage(storage: Storage): void {
  migrateOnce(storage, DONE_LEGACY, LEGACY_PREFIXES);
  migrateOnce(storage, DONE_WORKBENCH, WORKBENCH_PREFIXES);
}

try { migrateStorage(localStorage); } catch { /* storage unavailable: nothing to carry over */ }
