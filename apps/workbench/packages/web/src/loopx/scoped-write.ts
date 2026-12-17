/** Ephemeral operation occupancy only: no readback, credentials or authority are persisted. */
type WriteListener = (owner: symbol | null) => void;
const pendingWrites = new Map<string, symbol>();
const writeListeners = new Map<string, Set<WriteListener>>();
export function scopedWritePending(scope: string): boolean { return pendingWrites.has(scope); }
export function observeScopedWrite(scope: string, listener: WriteListener): () => void {
  let listeners = writeListeners.get(scope);
  if (!listeners) { listeners = new Set(); writeListeners.set(scope, listeners); }
  listeners.add(listener);
  listener(pendingWrites.get(scope) ?? null);
  return () => {
    listeners.delete(listener);
    if (!listeners.size) writeListeners.delete(scope);
  };
}
/** The owner lasts through POST and its independent GET, even without observers.
 * Completion only invalidates other views; it never distributes readback data.
 * Rejection (including ambiguous transport loss) also requires a fresh read.
 */
export async function runScopedWrite<T>(scope: string, owner: symbol, write: () => Promise<T>): Promise<T> {
  if (pendingWrites.has(scope)) throw new Error('A confirmed write is pending. Reload after it settles.');
  pendingWrites.set(scope, owner);
  for (const listener of writeListeners.get(scope) ?? []) listener(owner);
  try { return await write(); }
  finally {
    if (pendingWrites.get(scope) === owner) {
      pendingWrites.delete(scope);
      for (const listener of writeListeners.get(scope) ?? []) listener(null);
    }
  }
}
