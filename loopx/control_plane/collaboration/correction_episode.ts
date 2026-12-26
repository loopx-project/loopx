/**
 * Single-authority pure TypeScript projector for L1 correction episodes across
 * Team execution (`todo/returns`) and Original conversation (`request-inventory`
 * + `request-control`).
 *
 * Invariants preserved on every projection:
 * - Delivery, independent exact-version verification, and requester adoption
 *   remain strictly separate facts; delivery or reply prose never certifies
 *   verification or adoption.
 * - A stale verification (`checked_output.state === "stale"`) or a reply bound
 *   to an older request revision (`replyRevision < currentRevision`) flags
 *   `staleVersionBlocksAdoption = true` and refuses to present the episode as
 *   eligible for clean adoption until re-verified on the exact current revision.
 * - Read-only / non-owner contexts disable all mutating interventions.
 *
 * Zero Node-only imports so both control-plane tests and Workbench Web consume
 * the exact same owner.
 */
import type { RequestAmendmentOutcome } from "./request_control_contract.ts";

export const L1_CORRECTION_EPISODE_SCHEMA = "loopx_l1_correction_episode_v0";

export type EpisodeChallengeState = "initial" | "challenged" | "cancelled" | "unknown";
export type EpisodeRevisionState = "awaiting" | "initial_returned" | "revised_returned" | "stale_reply" | "cancelled";
export type EpisodeVerificationState = "verified_current" | "stale_version" | "unavailable" | "unverified";
export type EpisodeAdoptionState = "adopted" | "rejected" | "pending_decision" | "blocked_stale" | "cancelled" | "unknown";

export interface CheckedOutputSummary {
  ref: string;
  criterion: string;
  sha256: string;
  checkedAt: string;
  state: "current" | "stale" | "unavailable";
}

export interface EpisodeReplyInput {
  key: string;
  isDecision: boolean;
  revision: number | null;
  status: string | null;
  disposition: string | null;
  createdAt: string | null;
  check?: CheckedOutputSummary | null;
  error?: string | null;
}

export interface TaskReturnEpisodeInput {
  id: string;
  requester: string | null;
  receiver: string;
  revision: number | null;
  delivery: string | null;
  read: string | null;
  decision: string | null;
  evidenceCount: number | null;
  warning: boolean;
  totalReplies: number;
  results: readonly EpisodeReplyInput[];
}

export interface ConversationRequestEpisodeInput {
  requestId: string;
  goalId: string;
  goalInstanceId?: string | null;
  agentId: string;
  sourceSessionId: string;
  sourceTurnId: string;
  unfinished: boolean;
  controlState: string | null;
  requestRevision: number | null;
  readStatus: string;
  decision: string;
  decisionReason?: string | null;
  sourceQuestion: string;
  purpose?: string | null;
  warnings: readonly string[];
  linkedTodoCount: number;
  evidenceCount: number;
  lastEventAt: string | null;
  returns: ReadonlyArray<{
    phase: string;
    status: string;
    requestRevision?: number | null;
    error?: string | null;
    disposition?: string | null;
    check?: CheckedOutputSummary | null;
  }>;
  activeReservationOperationId?: string | null;
  hasCancellation?: boolean;
  latestTerminalOutcome?: RequestAmendmentOutcome | null;
}

export interface EpisodeAuthorityOptions {
  localOwner: boolean;
  readOnly: boolean;
  canDiscuss?: boolean;
  hasControlRoute?: boolean;
}

export interface L1CorrectionEpisode {
  schemaVersion: typeof L1_CORRECTION_EPISODE_SCHEMA;
  surface: "team_task_return" | "original_conversation";
  requestId: string;
  shortId: string;
  requester: string | null;
  receiver: string;
  goalId: string | null;
  currentRevision: number;
  latestReplyRevision: number | null;
  latestReplyKey: string | null;
  latestReplyStatus: string | null;
  supersededReplyCount: number;
  challenge: {
    state: EpisodeChallengeState;
    decision: string | null;
    reason: string | null;
    purpose: string | null;
  };
  revision: {
    state: EpisodeRevisionState;
    currentRevision: number;
    latestReplyRevision: number | null;
    matchesCurrent: boolean;
    supersededCount: number;
  };
  verification: {
    state: EpisodeVerificationState;
    check: CheckedOutputSummary | null;
    exactVersionBound: boolean;
  };
  adoption: {
    state: EpisodeAdoptionState;
    disposition: "accepted" | "rejected" | null;
    blockedByStaleVersion: boolean;
    canAdoptCleanly: boolean;
  };
  interventions: {
    canDiscussInPlace: boolean;
    canReviseRequest: boolean;
    canCancelRequest: boolean;
    canRecoverEffect: boolean;
  };
  hasWarnings: boolean;
  evidenceCount: number;
}

function normalizePositiveRevision(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function normalizeDisposition(value: string | null | undefined): "accepted" | "rejected" | null {
  return value === "accepted" || value === "rejected" ? value : null;
}

function deriveVerification(
  latestConclusion: { revision: number | null; check?: CheckedOutputSummary | null } | null,
  currentRevision: number,
  replyMatchesCurrent: boolean,
): L1CorrectionEpisode["verification"] {
  if (!latestConclusion) {
    return { state: "unverified", check: null, exactVersionBound: false };
  }
  const check = latestConclusion.check ?? null;
  if (latestConclusion.revision !== null && latestConclusion.revision < currentRevision) {
    return { state: "stale_version", check, exactVersionBound: false };
  }
  if (!check) {
    return { state: "unverified", check: null, exactVersionBound: false };
  }
  if (check.state === "stale") {
    return { state: "stale_version", check, exactVersionBound: false };
  }
  if (check.state === "unavailable") {
    return { state: "unavailable", check, exactVersionBound: false };
  }
  if (check.state === "current" && replyMatchesCurrent) {
    return { state: "verified_current", check, exactVersionBound: true };
  }
  return { state: "stale_version", check, exactVersionBound: false };
}

function deriveAdoption(
  cancelled: boolean,
  latestConclusion: { status: string | null; disposition: "accepted" | "rejected" | null } | null,
  verification: L1CorrectionEpisode["verification"],
): L1CorrectionEpisode["adoption"] {
  const disposition = latestConclusion?.disposition ?? null;
  const delivered = latestConclusion?.status === "delivered";
  const blockedByStaleVersion = verification.state === "stale_version";
  if (cancelled) {
    return {
      state: "cancelled",
      disposition,
      blockedByStaleVersion,
      canAdoptCleanly: false,
    };
  }
  if (blockedByStaleVersion) {
    return {
      state: "blocked_stale",
      disposition,
      blockedByStaleVersion: true,
      canAdoptCleanly: false,
    };
  }
  if (delivered && disposition === "accepted") {
    return {
      state: "adopted",
      disposition,
      blockedByStaleVersion: false,
      canAdoptCleanly: verification.exactVersionBound,
    };
  }
  if (delivered && disposition === "rejected") {
    return {
      state: "rejected",
      disposition,
      blockedByStaleVersion: false,
      canAdoptCleanly: false,
    };
  }
  if (latestConclusion && delivered) {
    return {
      state: "pending_decision",
      disposition: null,
      blockedByStaleVersion: false,
      canAdoptCleanly: verification.exactVersionBound,
    };
  }
  return {
    state: "unknown",
    disposition: null,
    blockedByStaleVersion: false,
    canAdoptCleanly: false,
  };
}

export function projectTaskReturnEpisode(
  row: TaskReturnEpisodeInput,
  options: EpisodeAuthorityOptions,
): L1CorrectionEpisode {
  const conclusionReplies = row.results.filter(entry => !entry.isDecision);
  const latestConclusion = conclusionReplies.at(-1) ?? null;
  const maxReplyRevision = row.results.reduce<number>(
    (highest, entry) => Math.max(highest, normalizePositiveRevision(entry.revision) ?? 0),
    0,
  );
  const currentRevision = Math.max(normalizePositiveRevision(row.revision) ?? 1, maxReplyRevision, 1);
  const latestReplyRevision = normalizePositiveRevision(latestConclusion?.revision);
  const replyMatchesCurrent = latestConclusion !== null
    && (latestReplyRevision === null || latestReplyRevision === currentRevision);
  const supersededReplyCount = conclusionReplies.filter(
    entry => entry.status === "superseded"
      || (normalizePositiveRevision(entry.revision) !== null
        && (normalizePositiveRevision(entry.revision) as number) < currentRevision),
  ).length;

  const hadRejectedReply = conclusionReplies.some(
    entry => entry.status === "delivered" && normalizeDisposition(entry.disposition) === "rejected",
  );
  const challengeState: EpisodeChallengeState =
    currentRevision > 1 || hadRejectedReply || row.decision === "reject" || row.decision === "defer"
      ? "challenged"
      : row.decision === "adopt" || row.decision === "no_change"
        ? "initial"
        : "unknown";

  const revisionState: EpisodeRevisionState = !latestConclusion
    ? "awaiting"
    : !replyMatchesCurrent
      ? "stale_reply"
      : currentRevision > 1
        ? "revised_returned"
        : "initial_returned";

  const verification = deriveVerification(
    latestConclusion ? { revision: latestReplyRevision, check: latestConclusion.check } : null,
    currentRevision,
    replyMatchesCurrent,
  );
  const adoption = deriveAdoption(
    false,
    latestConclusion
      ? { status: latestConclusion.status, disposition: normalizeDisposition(latestConclusion.disposition) }
      : null,
    verification,
  );

  const writable = options.localOwner && !options.readOnly;
  return {
    schemaVersion: L1_CORRECTION_EPISODE_SCHEMA,
    surface: "team_task_return",
    requestId: row.id,
    shortId: row.id.slice(0, 8),
    requester: row.requester,
    receiver: row.receiver,
    goalId: null,
    currentRevision,
    latestReplyRevision,
    latestReplyKey: latestConclusion?.key ?? null,
    latestReplyStatus: latestConclusion?.status ?? null,
    supersededReplyCount,
    challenge: {
      state: challengeState,
      decision: row.decision,
      reason: null,
      purpose: null,
    },
    revision: {
      state: revisionState,
      currentRevision,
      latestReplyRevision,
      matchesCurrent: replyMatchesCurrent,
      supersededCount: supersededReplyCount,
    },
    verification,
    adoption,
    interventions: {
      canDiscussInPlace: writable && options.canDiscuss === true,
      canReviseRequest: false,
      canCancelRequest: false,
      canRecoverEffect: false,
    },
    hasWarnings: row.warning,
    evidenceCount: row.evidenceCount ?? 0,
  };
}

export function projectConversationRequestEpisode(
  row: ConversationRequestEpisodeInput,
  options: EpisodeAuthorityOptions,
): L1CorrectionEpisode {
  const cancelled = row.controlState === "cancelled" || row.hasCancellation === true;
  const conclusions = row.returns.filter(entry => entry.phase === "conclusion");
  const latestConclusion = conclusions.at(-1) ?? null;
  const maxReplyRevision = row.returns.reduce<number>(
    (highest, entry) => Math.max(highest, normalizePositiveRevision(entry.requestRevision) ?? 0),
    0,
  );
  const currentRevision = Math.max(normalizePositiveRevision(row.requestRevision) ?? 1, maxReplyRevision, 1);
  const latestReplyRevision = normalizePositiveRevision(latestConclusion?.requestRevision);
  const replyMatchesCurrent = latestConclusion !== null
    && (latestReplyRevision === null || latestReplyRevision === currentRevision);
  const supersededReplyCount = conclusions.filter(
    entry => entry.status === "superseded"
      || (normalizePositiveRevision(entry.requestRevision) !== null
        && (normalizePositiveRevision(entry.requestRevision) as number) < currentRevision),
  ).length;

  const hadRejectedReply = conclusions.some(
    entry => entry.status === "delivered" && normalizeDisposition(entry.disposition) === "rejected",
  );
  const challengeState: EpisodeChallengeState = cancelled
    ? "cancelled"
    : currentRevision > 1 || hadRejectedReply || row.decision === "reject" || row.decision === "defer"
      ? "challenged"
      : row.decision === "adopt" || row.decision === "no_change"
        ? "initial"
        : "unknown";

  const revisionState: EpisodeRevisionState = cancelled
    ? "cancelled"
    : !latestConclusion
      ? "awaiting"
      : !replyMatchesCurrent
        ? "stale_reply"
        : currentRevision > 1
          ? "revised_returned"
          : "initial_returned";

  const verification = deriveVerification(
    latestConclusion ? { revision: latestReplyRevision, check: latestConclusion.check ?? null } : null,
    currentRevision,
    replyMatchesCurrent,
  );
  const adoption = deriveAdoption(
    cancelled,
    latestConclusion
      ? { status: latestConclusion.status, disposition: normalizeDisposition(latestConclusion.disposition) }
      : null,
    verification,
  );

  const writable = options.localOwner && !options.readOnly;
  const canControl = writable && options.hasControlRoute === true;
  return {
    schemaVersion: L1_CORRECTION_EPISODE_SCHEMA,
    surface: "original_conversation",
    requestId: row.requestId,
    shortId: row.requestId.slice(0, 8),
    requester: null,
    receiver: row.agentId,
    goalId: row.goalId,
    currentRevision,
    latestReplyRevision,
    latestReplyKey: null,
    latestReplyStatus: latestConclusion?.status ?? null,
    supersededReplyCount,
    challenge: {
      state: challengeState,
      decision: row.decision,
      reason: row.decisionReason ?? null,
      purpose: row.purpose ?? (row.sourceQuestion.trim() || null),
    },
    revision: {
      state: revisionState,
      currentRevision,
      latestReplyRevision,
      matchesCurrent: replyMatchesCurrent,
      supersededCount: supersededReplyCount,
    },
    verification,
    adoption,
    interventions: {
      canDiscussInPlace: writable && options.canDiscuss === true && !cancelled,
      canReviseRequest: canControl && !cancelled,
      canCancelRequest: canControl && !cancelled,
      canRecoverEffect: canControl && Boolean(row.activeReservationOperationId),
    },
    hasWarnings: row.warnings.length > 0
      || row.returns.some(entry => Boolean(entry.error)),
    evidenceCount: row.evidenceCount,
  };
}

/**
 * Build a concise, public-safe in-place follow-up prompt bound to the exact
 * episode identity and observed verification state. Never fabricates acceptance
 * on a stale or unverified reply.
 */
export function buildEpisodeInterventionDraft(
  episode: L1CorrectionEpisode,
  intent: "challenge" | "verify_and_adopt",
): string {
  const header = intent === "challenge"
    ? `[L1 Challenge / Revision] request=${episode.shortId} rev=v${episode.currentRevision} receiver=${episode.receiver}`
    : episode.adoption.blockedByStaleVersion
      ? `[L1 Re-Verify Before Adoption] request=${episode.shortId} rev=v${episode.currentRevision} receiver=${episode.receiver}`
      : `[L1 Adoption Review] request=${episode.shortId} rev=v${episode.currentRevision} receiver=${episode.receiver}`;
  const lines = [header];
  if (episode.verification.check) {
    const check = episode.verification.check;
    lines.push(
      `verification=${episode.verification.state} file=${check.ref} criterion=${check.criterion} sha256=${check.sha256.slice(0, 12)}`,
    );
  } else {
    lines.push(`verification=${episode.verification.state}`);
  }
  lines.push(`adoption=${episode.adoption.state}`);
  if (episode.adoption.blockedByStaleVersion) {
    lines.push("action=reverify_exact_current_revision_before_adoption");
  } else if (intent === "challenge") {
    lines.push("action=challenge_and_request_revision");
  } else {
    lines.push("action=confirm_in_place_adoption_or_reject");
  }
  return lines.join("\n");
}
