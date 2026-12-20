// Route numbers and chronological ranks are local to a drain. The selector
// receives neither provider identities nor message bodies and grants no rights.
type Candidate = readonly [rank: number, joinedRoute: number | null, replyAllowed: boolean];

export function selectRoutedInboxPage(
  { rows, limit }: { rows: readonly Candidate[]; limit: number },
): number[] {
  if (!Number.isSafeInteger(limit) || limit < 1) throw new RangeError("Expected a positive page size");
  const chronological = (a: number, b: number) => rows[a]![0] - rows[b]![0];
  const priority: number[] = [];
  const waiting = new Map<number, number[]>();
  rows.forEach(([, route, allowed], index) => {
    if (route === null || allowed === true) {
      priority.push(index);
    } else {
      const queue = waiting.get(route);
      if (queue) queue.push(index);
      else waiting.set(route, [index]);
    }
  });

  const selected = priority.sort(chronological).slice(0, limit);
  if (selected.length === limit) return selected;
  // Take one per observing group per round, starting with the oldest head.
  let queues = [...waiting.values()].map(q => q.sort(chronological));
  queues.sort((a, b) => chronological(a[0]!, b[0]!));
  for (let round = 0; queues.length && selected.length < limit; round++) {
    for (const queue of queues) {
      selected.push(queue[round]!);
      if (selected.length === limit) break;
    }
    queues = queues.filter(q => q.length > round + 1);
  }
  return selected.sort(chronological);
}
