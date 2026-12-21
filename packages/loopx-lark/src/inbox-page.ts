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

type RouteUrgency = {
  pending_count: number;
  direct_question_count: number;
  direct_mention_count: number;
  reply_to_bot_count: number;
  attention_required_count: number;
  material_review_count: number;
  material_attachment_count: number;
  material_review_due: boolean;
  material_review_drain_limit: number;
};

// Joined chats contribute to visibility, never to the configured material
// queue. Live authorization for an outbound reply stays with the caller.
export function routedInboxCounts({ configured, joinedPending, deferMaterial }: {
  configured: readonly RouteUrgency[];
  joinedPending: number;
  deferMaterial: boolean;
}) {
  const due = configured.filter(route => route.material_review_due === true);
  const total = (read: (route: RouteUrgency) => number) =>
    configured.reduce((count, route) => count + read(route), 0);
  return {
    pending_count: joinedPending + total(route => route.pending_count),
    direct_question_count: total(route => route.direct_question_count),
    direct_mention_count: total(route => route.direct_mention_count),
    reply_to_bot_count: total(route => route.reply_to_bot_count),
    attention_required_count: total(route => route.attention_required_count),
    material_review_count: total(route => route.material_review_count),
    material_attachment_count: total(route => route.material_attachment_count),
    material_review_due: !deferMaterial && due.length > 0,
    material_review_drain_limit: due.length
      ? Math.min(...due.map(route => route.material_review_drain_limit))
      : 20,
  };
}

// Scheduling hints only. The worker still verifies the original journal,
// source and provider state before sending or admitting recovery.
type PrivateReceipt = readonly [
  triage: boolean, started: boolean, attempted: boolean, verified: boolean,
  missingReceipt: boolean, images: boolean, imagesDelivered: boolean, futureRetry: boolean,
];

export function privateDeliveryHints(rows: readonly PrivateReceipt[]) {
  return rows.map(([triage, started, attempted, verified, missingReceipt, images, imagesDelivered, futureRetry]) => {
    const receiptUnknown = !triage && started && !attempted && !verified && missingReceipt;
    // A retry deadline for images must never delay an unverified body.
    const imageFollowup = images && verified;
    return { receiptUnknown, imageFollowup, wait: imageFollowup && !imagesDelivered && futureRetry };
  });
}

type MaterialObservation = readonly [
  review: string | null, reviewAck: boolean, reply: string | null, replyAck: boolean, finalAnswer: boolean,
];

// Positions belong to this captured page only. Even a missing route keeps
// its slot. A receipt and its acknowledgement must come from the same read.
export function materialReviewReceipts(input: {
  rows: readonly MaterialObservation[];
  ack_routes_verified: boolean;
}) {
  const { rows } = input;
  if (!Array.isArray(rows) || rows.length > 100) throw new RangeError("Invalid material review page");
  const receipts = rows.map(([review, reviewAck, reply, replyAck, finalAnswer]: MaterialObservation) => {
    const answered = reply === "sent_verified" && finalAnswer === true;
    if (review === "committed" && (reviewAck === true || !answered || replyAck !== true)) {
      return { receipt_kind: "material_review", acknowledged: reviewAck === true };
    }
    return answered ? { receipt_kind: "reply", acknowledged: replyAck === true } : null;
  });
  const settled = receipts.filter(row => row?.acknowledged === true).length;
  return {
    receipts,
    // An empty recovery list permits a new reply. Unknown evidence must never authorize it.
    recovery_available: input.ack_routes_verified === true && rows.length > 0 && rows.every(
      ([review, reviewAck, reply, replyAck]: MaterialObservation, index) =>
        receipts[index] !== null
        || (review === "pending" && reviewAck === false && reply === "pending" && replyAck === false),
    ),
    verification: {
      schema_version: "lark_material_review_page_verification_v0",
      ok: rows.length > 0 && settled === rows.length,
      item_count: rows.length, settled_count: settled, write_performed: false,
    },
  };
}
