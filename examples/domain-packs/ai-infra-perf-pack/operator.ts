import { createHash } from "node:crypto";

interface ReplayRequest {
  readonly id: string;
  readonly tokens: readonly number[];
}

export interface ReplayWorkload {
  readonly blockSize: number;
  readonly batches: readonly (readonly ReplayRequest[])[];
}

export interface ReplayStep {
  readonly id: string;
  readonly reusedTokens: number;
  readonly computedTokens: number;
}

function blockKeys(tokens: readonly number[], size: number): string[] {
  const keys: string[] = [];
  const block = Buffer.alloc(size * 4);
  let parent: Buffer = Buffer.alloc(0);
  for (let offset = 0; offset + size <= tokens.length; offset += size) {
    for (let index = 0; index < size; index++) {
      block.writeUInt32BE(tokens[offset + index]!, index * 4);
    }
    parent = createHash("sha256").update(parent).update(block).digest();
    keys.push(parent.toString("hex"));
  }
  return keys;
}

function cachedBlocks(keys: readonly string[], resident: ReadonlySet<string>): number {
  const firstMiss = keys.findIndex((key) => !resident.has(key));
  return firstMiss < 0 ? keys.length : firstMiss;
}

/** Serve the highest-reuse request first within each arrival batch. */
export function replayPrefixCache(workload: ReplayWorkload): ReplayStep[] {
  const size = workload.blockSize;
  if (!Number.isSafeInteger(size) || size < 1) throw new RangeError("Block size must be a positive integer.");
  const resident = new Set<string>();
  const trace: ReplayStep[] = [];

  for (const batch of workload.batches) {
    const pending = batch.map((request) => ({ request, keys: blockKeys(request.tokens, size) }));
    while (pending.length > 0) {
      let selected = 0;
      let best = cachedBlocks(pending[0]!.keys, resident);
      for (let index = 1; index < pending.length; index++) {
        const hits = cachedBlocks(pending[index]!.keys, resident);
        if (hits > best) {
          selected = index;
          best = hits;
        }
      }
      const { request, keys } = pending.splice(selected, 1)[0]!;
      const reusedTokens = best * size;
      trace.push({ id: request.id, reusedTokens, computedTokens: request.tokens.length - reusedTokens });
      for (const key of keys) resident.add(key);
    }
  }
  return trace;
}
