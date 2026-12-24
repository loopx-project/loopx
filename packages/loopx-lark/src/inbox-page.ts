// Route numbers and chronological ranks are local to a drain. The selector
// receives neither provider identities nor message bodies and grants no rights.
type Candidate = readonly [
  rank: number, joinedRoute: number | null, replyAllowed: boolean, request?: RequestFacts | null,
];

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

// Guidance describes how to request permission. Only the live provider can
// authorize a reply. Format just the selected items in the same host call.
type RequestFacts = readonly [readOnly: boolean, proactive: boolean, mentioned: boolean];

function requestGuidance([readOnly, proactive, mentioned]: RequestFacts) {
  const canRequest = !readOnly && (proactive || mentioned);
  const instruction = readOnly
    ? "Read-only alert group: observe for context and settle silently "
      + "via `loopx lark-inbox material-review` or `ack`; never reply or request speak grant."
    : canRequest
      ? "Observe-only joined group: review on turn start and settle silently via `loopx lark-inbox material-review` "
        + "or `ack`; outbound reply requires Owner speak-grant approval."
      : "Observe-only joined group (proactive speak requests disabled): review on turn start and settle silently via "
        + "`loopx lark-inbox material-review` or `ack`; speak-grant requests require an explicit bot mention.";
  return {
    enabled: false,
    outbound_reply_allowed: false,
    speak_request_allowed: canRequest,
    proactive_speak_request_allowed: !readOnly && proactive,
    mention_speak_request_allowed: !readOnly && mentioned,
    instruction,
  };
}

export function projectRoutedInboxPage({ rows, limit }: { rows: readonly Candidate[]; limit: number }) {
  return selectRoutedInboxPage({ rows, limit }).map(index => {
    const facts = rows[index]![3];
    return [index, facts ? requestGuidance(facts) : null] as const;
  });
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

type Coverage = {
  enabled: boolean;
  thread_complete?: boolean;
  oldest_pending_at?: string | null;
  oldest_pending_age_seconds?: number | null;
};

export function projectRoutedInboxUrgency({ configured, joined, deferMaterial }: {
  configured: readonly (RouteUrgency & Coverage & { reply_allowed: boolean; reply_due: boolean })[];
  joined: Coverage & {
    count: number; observed: number; pending: number; withPending: number; authorizedPending: boolean;
  };
  deferMaterial: boolean;
}) {
  const observations = [...configured, joined];
  const times = observations.flatMap(row => row.oldest_pending_at ?? []);
  const ages = observations.flatMap(row => row.oldest_pending_age_seconds ?? []);
  return {
    schema_version: "lark_event_inbox_urgency_v1",
    // A failed read limits coverage. Keep healthy inboxes visible to turn-start sync.
    enabled: observations.every(row => row.enabled === true),
    thread_complete: joined.observed === joined.count && observations.every(row => row.thread_complete === true),
    route_count: configured.length,
    joined_route_count: joined.count,
    joined_routes_with_pending_count: joined.withPending,
    joined_pending_count: joined.pending,
    routes_with_pending_count: joined.withPending + configured.filter(route => route.pending_count > 0).length,
    oldest_pending_at: times.sort()[0] ?? null,
    oldest_pending_age_seconds: ages.length ? Math.max(...ages) : null,
    reply_due: configured.some(route => route.reply_allowed === true && route.reply_due === true)
      || (joined.authorizedPending === true && joined.pending > 0),
    ...routedInboxCounts({ configured, joinedPending: joined.pending, deferMaterial }),
    local_private_content_returned: false,
    chat_ids_returned: false,
    profiles_returned: false,
  };
}

// Local positions only. A one-shot grant can nominate an ambient message
// for idle delivery. The provider must still recheck authority at dispatch.
type MentionFacts = readonly [
  human: boolean | null, contextOnly: boolean, addressed: boolean, singleTarget: boolean,
  verified: boolean, reply: boolean, hasText: boolean, attachments: boolean,
  receivedMs: number | null, approved: boolean,
];

export function selectManagedMentions({ rows, live }: {
  rows: readonly MentionFacts[];
  live: readonly [startedMs: number, nowMs: number] | null;
}): boolean[] {
  return rows.map(([human, context, addressed, single, verified, reply, text, attachments, stamp, approved]) => {
    // Legacy captures can predate sender_type. They are never live steering.
    if (context !== false || !(human === true || (human === null && live === null))) return false;
    const verifiedReply = verified === true && reply === true;
    if (live === null) return addressed === true || verifiedReply || approved === true;
    return text === true && attachments === false
      && (verifiedReply || (addressed === true && single === true))
      && stamp !== null && Number.isSafeInteger(stamp) && live[0] < stamp && stamp <= live[1];
  });
}

// Only the host can establish an unused retry ID, matching delivery binding
// and unchanged event/receipt snapshot. No identity or answer text crosses here.
type IdleAttempt = readonly [
  turn: string, blank: boolean, delivery: string, settled: string | null,
  acknowledged: boolean, verifiedReply: boolean, delivered: boolean,
  readable: boolean, reply: string, processed: boolean,
];

export function selectIdleMentionRetries({ rows }: { rows: readonly IdleAttempt[] }): boolean[] {
  return rows.map(([turn, blank, delivery, settled, ack, verified, sent, readable, reply, processed]) =>
    turn === "timed_out" && blank === true
    && (delivery === "failed_cleaned" || delivery === "pending" || delivery === "cleanup_pending")
    && (settled === null ? delivery !== "cleanup_pending" : settled === "failed_cleaned")
    && ack === false && verified === false && sent === false
    && readable === true && reply === "pending" && processed === false);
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

// A binding can still be pending after the provider verified an answer.
// Recover only its ACK. Unknown or untagged evidence never permits a resend.
type AnswerEvidence = readonly [reply: string | null, ack: boolean | null, final: boolean, attempted: boolean];

export function planManagedAnswers({ rows, hasAnswer }: {
  rows: readonly AnswerEvidence[]; hasAnswer: boolean;
}) {
  return rows.map(([reply, ack, final, attempted]) => {
    if (ack === true) return "already_processed";
    if (ack !== false) return null;
    if (reply === "sent_verified" && final === true) return "delivered";
    if (reply !== "pending") return null;
    // Missing response data must not discard an in-flight delivery.
    if (attempted === true) return hasAnswer === true ? "recover" : null;
    if (attempted !== false) return null;
    return hasAnswer === true ? "send" : "answer_empty";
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
