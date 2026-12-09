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

interface PendingRequest {
  readonly request: ReplayRequest;
  readonly keys: readonly string[];
  readonly arrival: number;
  hits: number;
}

interface Priority {
  readonly pending: PendingRequest;
  readonly hits: number;
}

function precedes(left: Priority, right: Priority): boolean {
  return left.hits > right.hits || (left.hits === right.hits && left.pending.arrival < right.pending.arrival);
}

class RequestQueue {
  private readonly heap: Priority[] = [];

  push(pending: PendingRequest): void {
    const entry = { pending, hits: pending.hits };
    let index = this.heap.length;
    this.heap.push(entry);
    while (index > 0) {
      const parent = Math.floor((index - 1) / 2);
      if (!precedes(entry, this.heap[parent]!)) break;
      this.heap[index] = this.heap[parent]!;
      index = parent;
    }
    this.heap[index] = entry;
  }

  pop(): Priority | undefined {
    const first = this.heap[0];
    const last = this.heap.pop();
    if (last === undefined || this.heap.length === 0) return first;
    let index = 0;
    while (2 * index + 1 < this.heap.length) {
      const left = 2 * index + 1;
      const right = left + 1;
      const child = right < this.heap.length && precedes(this.heap[right]!, this.heap[left]!) ? right : left;
      if (!precedes(this.heap[child]!, last)) break;
      this.heap[index] = this.heap[child]!;
      index = child;
    }
    this.heap[index] = last;
    return first;
  }
}

function replayBatch(batch: readonly ReplayRequest[], size: number, resident: Set<string>, trace: ReplayStep[]): void {
  const ready = new RequestQueue();
  const waiting = new Map<string, PendingRequest[]>();

  function enqueue(pending: PendingRequest): void {
    // Residency only grows. A request's priority can improve only when its
    // first missing block arrives, so each pending request has one subscription.
    while (pending.hits < pending.keys.length && resident.has(pending.keys[pending.hits]!)) pending.hits++;
    const missing = pending.keys[pending.hits];
    if (missing !== undefined) {
      let requests = waiting.get(missing);
      if (requests === undefined) {
        requests = [];
        waiting.set(missing, requests);
      }
      requests.push(pending);
    }
    ready.push(pending);
  }

  batch.forEach((request, arrival) => enqueue({ request, arrival, keys: blockKeys(request.tokens, size), hits: 0 }));
  for (let entry = ready.pop(); entry !== undefined; entry = ready.pop()) {
    const { pending, hits } = entry;
    // A promotion leaves the cheaper, old priority in the heap until it is popped.
    if (hits !== pending.hits) continue;
    const reusedTokens = hits * size;
    trace.push({ id: pending.request.id, reusedTokens, computedTokens: pending.request.tokens.length - reusedTokens });

    const promoted: PendingRequest[] = [];
    for (const key of pending.keys.slice(hits)) {
      resident.add(key);
      for (const waiter of waiting.get(key) ?? []) {
        if (waiter !== pending) promoted.push(waiter);
      }
      waiting.delete(key);
    }
    for (const waiter of promoted) enqueue(waiter);
  }
}

/** Serve the highest-reuse request first within each arrival batch. */
export function replayPrefixCache(workload: ReplayWorkload): ReplayStep[] {
  const size = workload.blockSize;
  if (!Number.isSafeInteger(size) || size < 1) throw new RangeError("Block size must be a positive integer.");
  const resident = new Set<string>();
  const trace: ReplayStep[] = [];

  for (const batch of workload.batches) replayBatch(batch, size, resident, trace);
  return trace;
}
