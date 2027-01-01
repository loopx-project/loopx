/** PR-review-owned read model. Finding resolution and GitHub write authority
 * cannot be inferred from an approval, commit age, or this candidate list. */
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";

// GitHub owns these input states; closeout statuses are local to this read model.
type ReviewState = "PENDING" | "COMMENTED" | "APPROVED" | "CHANGES_REQUESTED" | "DISMISSED";
type CommentProvenance = "reply_only" | "inline_root" | "unknown";
type Opinion = {
  id: number;
  login: string;
  state: ReviewState;
  head: string;
  time: number;
  submittedTimeMs?: number | null;
  reviewerDeclaration?: string;
};
type Review = Opinion & {submittedAt: string | null; url: string};
type ProviderOpinion = Opinion & {source: JsonObject; conclusion: JsonObject};
const states = new Set<ReviewState>(["PENDING", "COMMENTED", "APPROVED", "CHANGES_REQUESTED", "DISMISSED"]);
const commentProvenances = new Set<CommentProvenance>(["reply_only", "inline_root", "unknown"]);
// GitHub associations, not a reviewer-name allowlist or evidence of approval.
const repositoryReviewers = new Set(["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"]);
function fail(message: string): never { throw new EffectRuntimeRequestError(message); }
function oid(value: unknown): string {
  const result = requireNonEmptyString(value, "review commit").toLowerCase();
  return /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(result) ? result : fail("review commit must be a full SHA");
}

function normalizedReviewerDeclaration(value: unknown): string {
  return typeof value === "string" ? value.trim().toLowerCase() : "";
}

export function declaredAuthorReviewDisposition(
  state: unknown, verdict: unknown, isAuthor: boolean, declaration: unknown,
): "preserve_objection" | "dismiss_record_only" | null {
  if (!isAuthor || !normalizedReviewerDeclaration(declaration)) return null;
  if (state === "DISMISSED") return "dismiss_record_only";
  return state === "COMMENTED" && verdict === "REQUEST_CHANGES" ? "preserve_objection" : null;
}

export function projectDeclaredAuthorReviewDispositions(input: unknown): JsonObject {
  const request = requireJsonObject(input, "declared author review dispositions");
  if (!Array.isArray(request.reviews)) return fail("reviews must be an array");
  const dispositions = request.reviews.map(value => {
    const review = requireJsonObject(value, "qualified review");
    return declaredAuthorReviewDisposition(
      review.state, review.verdict, review.is_author === true, review.declaration,
    );
  });
  return {dispositions};
}

export function parseHeadCommitTime(
  value: unknown,
  pullRequest?: JsonObject,
  head?: string,
): number {
  if (typeof value === "string") {
    const parsed = parseIsoTimestamp(value);
    if (parsed !== null) return parsed.getTime();
  }
  if (pullRequest) {
    if (typeof pullRequest.headCommitCommittedAt === "string") {
      const parsed = parseIsoTimestamp(pullRequest.headCommitCommittedAt);
      if (parsed !== null) return parsed.getTime();
    }
    if (Array.isArray(pullRequest.commits) && head) {
      for (const entry of pullRequest.commits) {
        if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
        const commit = entry as JsonObject;
        const commitOid = typeof commit.oid === "string" ? commit.oid.trim().toLowerCase() : "";
        if (commitOid === head && typeof commit.committedDate === "string") {
          const parsed = parseIsoTimestamp(commit.committedDate);
          if (parsed !== null) return parsed.getTime();
        }
      }
    }
  }
  return Number.NEGATIVE_INFINITY;
}

function coversHeadCommit(
  rowHead: string,
  submittedTimeMs: number | null,
  head: string,
  headCommitTime: number,
): boolean {
  if (rowHead !== head) return false;
  if (!Number.isFinite(headCommitTime)) return true;
  return submittedTimeMs !== null && submittedTimeMs >= headCommitTime;
}

export function headBindingExplicitlyBindsCurrentHead(value: unknown): boolean | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const binding = value as JsonObject;
  if (binding.source !== "review_body_visible_text") return false;
  return binding.exact_head_mentioned === true;
}

function conclusionExplicitlyBindsHead(conclusion: JsonObject): boolean {
  const reasons = Array.isArray(conclusion.invalid_reasons)
    ? conclusion.invalid_reasons.filter((item): item is string => typeof item === "string")
    : [];
  if (reasons.includes("review_not_bound_to_current_head")) {
    return false;
  }
  const explicitBinding = headBindingExplicitlyBindsCurrentHead(conclusion.head_binding);
  if (explicitBinding !== null) {
    return explicitBinding;
  }
  return conclusion.valid === true;
}

/** Explicit COMMENTED REQUEST_CHANGES objection from a non-author reviewer
 * or a reviewer carrying a non-empty reviewer declaration (e.g. shared-account
 * peer), even when the body omits full bilingual review formatting.
 * When commit-time / head-binding qualification is known, a short objection
 * submitted before headCommitTime without explicitly binding the current head
 * retains historical attribution rather than blocking the current head.
 * Never weakens APPROVE qualification and ignores ordinary comments without
 * an explicit REQUEST_CHANGES verdict. */
export function isCommentedRequestChangesObjection(params: {
  state: string;
  verdict: unknown;
  isPrAuthor: boolean;
  reviewerDeclaration?: unknown;
  coversHeadCommit?: boolean;
  explicitlyBindsHead?: boolean;
}): boolean {
  const hasReviewerDeclaration = normalizedReviewerDeclaration(params.reviewerDeclaration) !== "";
  if (
    params.state.trim().toUpperCase() !== "COMMENTED"
    || params.verdict !== "REQUEST_CHANGES"
    || (params.isPrAuthor && !hasReviewerDeclaration)
  ) {
    return false;
  }
  if (params.coversHeadCommit === false && params.explicitlyBindsHead !== true) {
    return false;
  }
  return true;
}

function isEffectiveCommentedOpinion(
  row: Opinion,
  author: string | null,
  conclusion: JsonObject,
  head: string,
  headCommitTime: number,
): {effective: boolean; isRequestChangesObjection: boolean} {
  if (row.state !== "COMMENTED") {
    return {effective: false, isRequestChangesObjection: false};
  }
  const isPrAuthor = row.login.toLowerCase() === author;
  const verdict = String(conclusion.verdict ?? "");
  const authorFallback = isPrAuthor
    && conclusion.valid === true
    && (verdict === "APPROVE" || verdict === "REQUEST_CHANGES");
  const commentedObjection = row.head === head && isCommentedRequestChangesObjection({
    state: row.state,
    verdict: conclusion.verdict,
    isPrAuthor,
    reviewerDeclaration: row.reviewerDeclaration || conclusion.reviewer_declaration,
    coversHeadCommit: coversHeadCommit(row.head, row.submittedTimeMs ?? null, head, headCommitTime),
    explicitlyBindsHead: conclusionExplicitlyBindsHead(conclusion),
  });
  return {
    effective: authorFallback || commentedObjection,
    isRequestChangesObjection: commentedObjection || (authorFallback && verdict === "REQUEST_CHANGES"),
  };
}

/** A submitted formal opinion retires only that reviewer's prior formal opinion
 * and matching actor opinion. Ordinary comments and pending reviews cannot
 * retire an earned conclusion, while qualified current-head COMMENTED
 * REQUEST_CHANGES objections remain active per reviewer. For a shared PR
 * author account, a declaration identifies provenance rather than an
 * individual reviewer, so keep each qualified objection by review record. */
function effectiveOpinions<T extends Opinion>(reviews: readonly T[], author: string | null,
  conclusions: ReadonlyMap<number, JsonObject>, head: string, headCommitTime: number) {
  const latest = new Map<string, T>();
  for (const row of [...reviews].sort((a, b) => a.time - b.time || a.id - b.id)) {
    if (row.state === "PENDING") continue;
    const conclusion = conclusions.get(row.id)!;
    const login = row.login.toLowerCase();
    const declaration = normalizedReviewerDeclaration(
      row.reviewerDeclaration || conclusion.reviewer_declaration,
    );
    const disposition = declaredAuthorReviewDisposition(row.state, conclusion.verdict, login === author, declaration);
    if (disposition === "dismiss_record_only") continue;
    const actorKey = `${login}\0${declaration}`;
    if (row.state === "COMMENTED") {
      const {effective} = isEffectiveCommentedOpinion(row, author, conclusion, head, headCommitTime);
      if (!effective) continue;
      if (disposition === "preserve_objection") {
        latest.set(`${actorKey}\0objection\0${row.id}`, row);
        continue;
      }
      // Preserve an active formal CHANGES_REQUESTED review by the same actor
      // so a later COMMENTED review cannot silently hide a dismissible GitHub blocker.
      if (latest.get(actorKey)?.state === "CHANGES_REQUESTED") {
        latest.set(`${actorKey}\0commented`, row);
      } else {
        latest.set(actorKey, row);
      }
      continue;
    }
    for (const [key, existing] of latest.entries()) {
      if (existing.login.toLowerCase() === login && existing.state !== "COMMENTED") {
        latest.delete(key);
      }
    }
    latest.delete(`${actorKey}\0commented`);
    latest.set(actorKey, row);
  }
  const effective = [...latest.values()].sort((a, b) => b.time - a.time || b.id - a.id);
  // A later author review can cover another model, but it cannot replace the
  // formal approval needed at merge. Both callers retain all live objections.
  const approvals = effective.filter(row => row.head === head
    && conclusions.get(row.id)!.valid === true && conclusions.get(row.id)!.verdict === "APPROVE");
  const authorApproval = approvals.find(row => row.state === "COMMENTED" && row.login.toLowerCase() === author);
  const approval = approvals.find(row => row.state === "APPROVED" && row.login
    && row.login.toLowerCase() !== author && coversHeadCommit(row.head, row.submittedTimeMs ?? null, head, headCommitTime))
    ?? authorApproval;
  return {effective, approval, authorApproval};
}

/** Submitted review activity establishes account-level evidence. Model coverage
 * also requires a qualified conclusion. Comments here are formal review events;
 * inline thread replies and issue comments do not establish or retire activity.
 * Dismissal retires only that actor. */
function independentReviewEvidence(reviews: readonly ProviderOpinion[],
  complete: boolean, author: string | null, head: string, includeCoverage: boolean,
  headCommitTime: number, reviewerFamily: string | null, opinion: ProviderOpinion,
  hasEffectiveDissent: boolean): JsonObject {
  if (!complete || !author) return {};
  const latest = new Map<string, ProviderOpinion>();
  const submitted: ProviderOpinion[] | null = includeCoverage ? [] : null;
  const seen = new Set<number>();
  for (const row of reviews) {
    const source = row.source;
    const id = source.review_id;
    if (typeof id !== "number" || !Number.isSafeInteger(id) || id <= 0 || seen.has(id)
      || !row.login || row.login !== row.login.trim()) return {};
    seen.add(id);
    if (row.state === "PENDING") continue;
    const submittedAt = typeof source.submitted_at === "string" ? parseIsoTimestamp(source.submitted_at) : null;
    if (!submittedAt || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(row.head)) return {};
    const rawProvenance = source.comment_provenance;
    if (rawProvenance !== undefined
      && (typeof rawProvenance !== "string" || !commentProvenances.has(rawProvenance as CommentProvenance))) {
      return {};
    }
    const provenance = rawProvenance as CommentProvenance | undefined;
    if (provenance === "inline_root" && source.thread_reply_only === true) return {};
    if (provenance === "reply_only" && source.thread_reply_only === false) return {};
    // GraphQL thread-reply wrappers have no verified formal or inline-root review activity
    // and must never establish or retire coverage. Unknown provenance on the current head
    // cannot certify coverage; unknown provenance on an older head fails closed if newer.
    if (
      row.state === "COMMENTED"
      && row.conclusion.valid !== true
      && (
        provenance === "reply_only"
        || (provenance === undefined && source.thread_reply_only === true)
        || (provenance === "unknown" && row.head === head)
      )
    ) {
      continue;
    }
    const candidate = {...row, id, time: submittedAt.getTime()};
    submitted?.push(candidate);
    const previous = latest.get(row.login);
    if (!previous || candidate.time > previous.time || candidate.time === previous.time && id > previous.id) {
      latest.set(row.login, candidate);
    }
  }
  // GitHub can reassign an existing review's reported commit after a force push.
  // A review that predates the reported commit cannot establish current coverage.
  const coversHead = (row: ProviderOpinion) => row.head === head && row.time >= headCommitTime;
  const repositoryReviewer = (row: ProviderOpinion) => row.login !== author && row.source.is_bot === false
    && typeof row.source.association === "string" && repositoryReviewers.has(row.source.association)
    && typeof row.source.url === "string" && Boolean(row.source.url.trim());
  const qualifies = (row: ProviderOpinion) => repositoryReviewer(row) && coversHead(row) && row.state !== "DISMISSED";
  const currentOpinions = [...latest.values()];
  const active = currentOpinions.filter(qualifies).sort((a, b) => b.time - a.time || b.id - a.id);
  const selected = active[0];
  const evidence: JsonObject = {};
  if (selected) evidence.independent_review = {
    reviewer: selected.login, association: selected.source.association,
    state: selected.state, head_oid: head, review_id: selected.id, url: selected.source.url,
    submitted_at: selected.source.submitted_at, source_complete: true,
    grants_approval: false, grants_merge_authority: false,
  };
  // A previous opinion can identify evidence for a comparison, never current coverage.
  if (!selected && !hasEffectiveDissent) {
    const prior = currentOpinions.filter(row => repositoryReviewer(row)
      && row.state === "APPROVED" && row.head !== head)
      .sort((a, b) => b.time - a.time || b.id - a.id)[0];
    if (prior) evidence.prior_approval_for_comparison = {
      head_oid: prior.head, review_id: prior.id, submitted_at: prior.source.submitted_at,
      url: prior.source.url,
    };
  }
  if (submitted) {
    const logins = new Set(active.map(row => row.login));
    const coverage = new Map<string, {
      formalState?: ReviewState;
      formalReviewIds: number[];
      commentedReviewIds: Map<string, number>;
    }>();
    let authorReview: ProviderOpinion | undefined;
    // Keep the latest qualified comment for each attributable family.
    // Process oldest first so an opinion change retires the prior coverage.
    for (const row of submitted.sort((a, b) => a.time - b.time || a.id - b.id)) {
      if (row.login === author && reviewerFamily !== null) {
        if (row.state === "DISMISSED") authorReview = undefined;
        else if (row.state === "COMMENTED" && row.conclusion.valid === true
          && row.source.review_model_family === reviewerFamily
          && row.source.review_model_declaration_source === "runtime_reported") {
          // A shared author account can establish model coverage without
          // establishing independent GitHub approval.
          authorReview = coversHead(row) ? row : undefined;
        }
      }
      if (!logins.has(row.login)) continue;
      if (!coversHead(row) || row.state === "DISMISSED") {
        coverage.delete(row.login);
        continue;
      }
      const formal = row.state !== "COMMENTED";
      let account = coverage.get(row.login);
      if (!account || (formal && account.formalState !== undefined && account.formalState !== row.state)) {
        account = {formalReviewIds: [], commentedReviewIds: new Map()};
        coverage.set(row.login, account);
      }
      if (formal) account.formalState = row.state;
      if (!qualifies(row)) continue;
      if (formal && row.conclusion.valid === true) {
        account.formalReviewIds.push(row.id);
      } else if (!formal && (row.conclusion.valid === true || row.source.review_body_valid === true)) {
        const family = row.source.review_model_family;
        if (typeof family === "string" && family) {
          account.commentedReviewIds.set(family, row.id);
        }
      }
    }
    evidence.independent_review_activity_ids = active.map(row => row.id);
    const coverageIds = [...coverage.values()].flatMap(
      ({formalReviewIds, commentedReviewIds}) => [...formalReviewIds, ...commentedReviewIds.values()],
    );
    evidence.independent_coverage_review_ids = coverageIds;
    if (reviewerFamily !== null) {
      const qualifiedIds = new Set(coverageIds);
      evidence.model_family_approved = authorReview?.conclusion.verdict === "APPROVE" || submitted.some(row =>
        qualifiedIds.has(row.id) && row.source.review_model_family === reviewerFamily
        && row.conclusion.verdict === "APPROVE");
      // Only the selected objection can suppress repeat work. An older
      // matching review must not mask a newer objection from another actor.
      const opinionId = opinion.source.review_id;
      evidence.model_family_dissent = opinion.conclusion.valid === true
        && opinion.conclusion.verdict === "REQUEST_CHANGES"
        && opinion.source.review_model_family === reviewerFamily
        && typeof opinionId === "number" && (opinionId === authorReview?.id || qualifiedIds.has(opinionId));
    }
  }
  if (author) {
    const authorApprovedFamilies = new Set<string>();
    const authorApprovalIds: number[] = [];
    for (const row of reviews) {
      if (row.state === "PENDING") continue;
      const submittedAt = typeof row.source.submitted_at === "string"
        ? parseIsoTimestamp(row.source.submitted_at)
        : null;
      const rowTime = submittedAt ? submittedAt.getTime() : row.time;
      if (row.login !== author || row.head !== head || rowTime < headCommitTime) continue;
      if (row.state === "DISMISSED") {
        authorApprovedFamilies.clear();
        authorApprovalIds.length = 0;
        continue;
      }
      if (row.state === "COMMENTED" && row.conclusion.valid === true && row.conclusion.verdict === "APPROVE") {
        const fam = typeof row.source.review_model_family === "string" && row.source.review_model_family
          ? row.source.review_model_family
          : "unattributed";
        authorApprovedFamilies.add(fam);
        if (typeof row.source.review_id === "number") {
          authorApprovalIds.push(row.source.review_id);
        }
      }
    }
    if (authorApprovedFamilies.size > 0) {
      evidence.author_exact_head_approved_families = [...authorApprovedFamilies].sort();
      evidence.author_exact_head_approval_review_ids = authorApprovalIds;
    }
  }
  return evidence;
}

// A new head, a dismissal or another reviewer's vote can change GitHub's
// aggregate without closing the original reviewer's objection. Only a later
// formal approval of this head by that reviewer establishes re-review.
function requiresReapproval(reviews: readonly ProviderOpinion[], author: string | null,
  head: string, headCommitTime: number): boolean {
  const approvals = new Map<string, number>();
  for (const row of reviews) {
    const time = row.submittedTimeMs;
    if (row.state === "APPROVED" && author && row.login && row.login !== author
      && time != null && coversHeadCommit(row.head, time, head, headCommitTime)
      && row.conclusion.valid === true && row.conclusion.verdict === "APPROVE") {
      approvals.set(row.login, Math.max(approvals.get(row.login) ?? -Infinity, time));
    }
  }
  return reviews.some(row => (row.state === "CHANGES_REQUESTED" || row.state === "DISMISSED")
    && (row.submittedTimeMs == null || (approvals.get(row.login) ?? -Infinity) <= row.submittedTimeMs));
}

/** Bodies are qualified by the adapter; history precedence has one typed owner.
 * Queue indices are local positions, never GitHub review identifiers. */
export function selectPrReviewConclusion(value: unknown): JsonObject {
  const request = requireJsonObject(value, "review conclusion selection");
  if (!Array.isArray(request.reviews) || !request.reviews.length) return fail("review history must be nonempty");
  const history = request.reviews;
  const conclusions = new Map<number, JsonObject>();
  const reviews = history.map((value, index) => {
    const row = requireJsonObject(value, "review opinion");
    const state = row.state as ReviewState;
    if (!states.has(state)) return fail("unknown GitHub review state");
    if (typeof row.time !== "number" || !Number.isFinite(row.time)) return fail("review time must be finite");
    if (typeof row.head !== "string" || typeof row.login !== "string") return fail("review identity must be strings");
    // The adapter supplies newest-first rows; equal-time ties retain its order.
    const id = history.length - index;
    const conclusion = requireJsonObject(row.conclusion, "qualified review conclusion");
    conclusions.set(id, conclusion);
    const reviewerDeclaration = normalizedReviewerDeclaration(
      row.reviewer_declaration ?? conclusion.reviewer_declaration,
    );
    const rawSubmittedAt = typeof row.submitted_at === "string"
      ? row.submitted_at
      : typeof conclusion.submitted_at === "string"
        ? conclusion.submitted_at
        : null;
    const submittedTimeMs = rawSubmittedAt !== null ? parseIsoTimestamp(rawSubmittedAt)?.getTime() ?? null : null;
    return {id, login: row.login.toLowerCase(), state, head: row.head.toLowerCase(), time: row.time,
      submittedTimeMs, reviewerDeclaration, source: row, conclusion};
  });
  const author = typeof request.author === "string" ? request.author.toLowerCase() : null;
  const head = requireNonEmptyString(request.head, "current head").toLowerCase();
  const headCommitTime = parseHeadCommitTime(request.head_committed_at);
  const {effective, approval, authorApproval} = effectiveOpinions(reviews, author, conclusions, head, headCommitTime);
  // Unformatted dissent remains dissent. A different reviewer's later approval
  // cannot erase it; complete closeout still reconciles blockers on older heads.
  const requestsChanges = (row: ProviderOpinion) => row.state === "CHANGES_REQUESTED"
    || isEffectiveCommentedOpinion(row, author, conclusions.get(row.id)!, head, headCommitTime).isRequestChangesObjection
    || (conclusions.get(row.id)!.valid === true && conclusions.get(row.id)!.verdict === "REQUEST_CHANGES");
  const selected = effective.find(row => row.head === head && requestsChanges(row))
    ?? approval
    ?? effective[0] ?? reviews[0];
  const reviewerFamily = typeof request.reviewer_model_family === "string" && request.reviewer_model_family
    ? request.reviewer_model_family : null;
  const complete = request.reviews_complete === true;
  const {model_family_approved: modelApproved, model_family_dissent: modelDissent, ...evidence} = independentReviewEvidence(
    reviews, complete, author, head, request.include_independent_coverage === true, headCommitTime, reviewerFamily, selected,
    effective.some(requestsChanges));
  // Dissent settles this review attempt without satisfying approval coverage.
  const crossModelReviewNeeded = reviewerFamily !== null && complete && modelApproved !== true && modelDissent !== true
    && (conclusions.get(selected.id)!.valid === true || evidence.independent_review !== undefined);
  return {index: history.length - selected.id, ...evidence,
    ...(authorApproval && selected === approval && selected.state === "APPROVED"
      ? {author_owned_commented_approval: true} : {}),
    ...(requiresReapproval(reviews, author, head, headCommitTime) ? {reapproval_required: true} : {}),
    ...(crossModelReviewNeeded ? {cross_model_review_needed: true} : {})};
}

export function planPrReviewApprovalCloseout(value: unknown): JsonObject {
  const request = requireJsonObject(value, "approval closeout");
  const exact = requireNonEmptyString(request.expected_exact_head, "expected_exact_head");
  const match = /^([1-9][0-9]*)@([a-f0-9]{40}|[a-f0-9]{64})$/.exec(exact);
  if (!match) return fail("approval closeout requires NUMBER@full_HEAD_OID");
  const pr = requireJsonObject(request.pull_request, "pull_request");
  const holds: string[] = [];
  if (pr.number !== Number(match[1])) holds.push("pull_request_identity_changed");
  if (pr.state !== "OPEN") holds.push("pull_request_not_open");
  if (pr.headRefOid !== match[2] || request.readback_head !== match[2]) holds.push("head_changed");
  if (request.reviews_complete !== true) holds.push("review_source_incomplete");
  if (!Array.isArray(request.reviews)) return fail("reviews must be a complete array");
  const seen = new Set<number>();
  const reviews: Review[] = request.reviews.map(value => {
    const row = requireJsonObject(value, "review");
    const id = row.id;
    if (typeof id !== "number" || !Number.isSafeInteger(id) || id <= 0 || seen.has(id)) {
      return fail("review id must be unique and positive");
    }
    seen.add(id);
    const login = requireNonEmptyString(requireJsonObject(row.user, "review user").login, "reviewer login");
    const state = row.state as ReviewState;
    if (!states.has(state)) return fail("unknown GitHub review state");
    // Pending reviews have no submitted_at and cannot clear a submitted opinion.
    const parsed = state === "PENDING" ? new Date(0) : parseIsoTimestamp(requireNonEmptyString(row.submitted_at, "submitted_at"));
    if (parsed === null) return fail("submitted_at must be an ISO timestamp");
    const time = parsed.getTime();
    return {id, login, state, head: oid(row.commit_id), time,
      submittedTimeMs: state === "PENDING" ? null : time,
      reviewerDeclaration: normalizedReviewerDeclaration(row.reviewer_declaration),
      submittedAt: state === "PENDING" ? null : String(row.submitted_at),
      url: requireNonEmptyString(row.html_url, "review URL")};
  });
  if (!Array.isArray(request.review_conclusions)) return fail("review_conclusions must be a complete array");
  const reviewsById = new Map(reviews.map(review => [review.id, review]));
  const conclusions = new Map<number, JsonObject>();
  for (const value of request.review_conclusions) {
    const row = requireJsonObject(value, "review conclusion");
    const id = row.review_id;
    if (typeof id !== "number" || !seen.has(id) || conclusions.has(id)) {
      return fail("review conclusion must bind one unique review id");
    }
    const review = reviewsById.get(id)!;
    if (row.valid === true && (row.state !== review.state || row.reviewer !== review.login)) {
      return fail("review conclusion identity does not match history");
    }
    conclusions.set(id, row);
  }
  if (conclusions.size !== reviews.length) return fail("review conclusions are incomplete");
  const author = typeof pr.author === "object" && pr.author !== null
    ? requireNonEmptyString(requireJsonObject(pr.author, "PR author").login, "PR author login").toLowerCase() : null;
  const headCommitTime = parseHeadCommitTime(request.head_committed_at, pr, match[2]);
  const {effective, approval: approvalReview} = effectiveOpinions(reviews, author, conclusions, match[2], headCommitTime);
  if (!approvalReview) holds.push("exact_head_approval_missing");
  const isBlocker = (row: Review) => row.state === "CHANGES_REQUESTED"
    || (row.head === match[2]
      && isEffectiveCommentedOpinion(row, author, conclusions.get(row.id)!, match[2], headCommitTime)
        .isRequestChangesObjection);
  const blockers = effective.filter(isBlocker)
    .sort((a, b) => a.id - b.id).map(row => ({review_id: row.id, reviewer: row.login,
      review_head: row.head, review_url: row.url, on_approved_head: row.head === match[2]}));
  const hasFormalBlocker = effective.some(row => row.state === "CHANGES_REQUESTED");
  if (request.reviews_complete === true && !hasFormalBlocker && pr.reviewDecision === "CHANGES_REQUESTED") {
    holds.push("aggregate_review_decision_conflict");
  }
  return {schema_version: "pull_request_review_approval_closeout_v0",
    repository: requireNonEmptyString(request.repository, "repository"), exact_head: exact,
    status: holds.length ? "hold" : blockers.length ? "verification_required" : "clear",
    hold_reasons: holds, blocking_reviews: blockers,
    observed_review_decision: pr.reviewDecision ?? null,
    approval_snapshot: {reviewer: approvalReview?.login ?? null, review_id: approvalReview?.id ?? null,
      state: approvalReview?.state ?? null,
      submitted_at: approvalReview?.submittedAt ?? null},
    dismissal_authorized: false, merge_authorized: false, github_write_performed: false};
}

const FAST_LANE_MAX_CHANGED_FILES = 10;
const FAST_LANE_MAX_NET_ADDITIONS = 500;
const FAST_LANE_MAX_DELETIONS = 300;
const ARCHITECTURE_BLOAT_MIN_ADDITIONS = 1500;
const ARCHITECTURE_BLOAT_MAX_DEL_ADD_RATIO = 0.15;

const REDLINE_PATH_PREFIXES = [
  "loopx/control_plane/quota/",
  "loopx/control_plane/scheduler/",
  "loopx/control_plane/coordination/",
  "loopx/control_plane/turn_driver/",
  "loopx/control_plane/collaboration/turn_context",
  "loopx/control_plane/projects/registry_codec",
  ".github/loopx-review-profile",
];

const REDLINE_PATH_SUBSTRINGS = [
  "schema",
  "sqlite",
  "migration",
  "authority",
  "permission",
  "public_safety",
  "public_boundary",
  "loop_controller.ts",
  "turn_journal",
  "file_lock.py",
  "loopx/contract.py",
];

function isRedlineReviewPath(rawPath: string): boolean {
  const norm = rawPath.trim().replaceAll("\\", "/").toLowerCase();
  if (!norm) return false;
  if (REDLINE_PATH_PREFIXES.some(prefix => norm.startsWith(prefix))) return true;
  return REDLINE_PATH_SUBSTRINGS.some(token => norm.includes(token));
}

function stripQuotedAndCodeEscalationRegions(raw: string): string {
  const withoutFences = raw
    .replace(/```[\s\S]*?```/g, "\n")
    .replace(/~~~[\s\S]*?~~~/g, "\n");
  return withoutFences
    .split(/\r?\n/)
    .filter(line => !/^\s*>/.test(line))
    .map(line => line.replace(/`[^`]*`/g, ""))
    .join("\n");
}

export function parseReviewEscalationMarker(texts: readonly unknown[]): "gpt" | "maintainer" | null {
  const pattern = /(?:^|\n)\s*(?:[-*#]\s*)?(?:\*\*)?Review-Escalation(?:\*\*)?\s*:\s*(gpt|openai|maintainer|human)(?![A-Za-z0-9_-])/i;
  let found: "gpt" | "maintainer" | null = null;
  for (const item of texts) {
    if (typeof item !== "string" || !item.trim()) continue;
    const cleaned = stripQuotedAndCodeEscalationRegions(item);
    if (!cleaned.trim()) continue;
    const match = pattern.exec(cleaned);
    if (!match) continue;
    const target = match[1].toLowerCase();
    if (target === "maintainer" || target === "human") return "maintainer";
    found = "gpt";
  }
  return found;
}

export type AntiEntropyReviewChecklistItem = {
  id: string;
  label: string;
  instruction: string;
};

/** RFC #11747 §5.2/§5.5(4): opt-in slow-lane semantic architecture review checklist. */
export const SLOW_LANE_ANTI_ENTROPY_REVIEW_CHECKLIST: readonly AntiEntropyReviewChecklistItem[] = [
  {
    id: "cross_stack_duplicate_implementation",
    label: "Cross-stack duplicate implementation",
    instruction: "Before approving, search the repository outside the changed files—including other "
      + "language stacks and shared packages—for an existing owner of the same behavior. If this "
      + "change adds or retains a parallel implementation without an owner-backed convergence reason, "
      + "report a FINDING citing both the new and existing paths; otherwise record PASS with the "
      + "owner/path evidence you checked.",
  },
  {
    id: "single_authority_source",
    label: "Single authority source",
    instruction: "Search for state, policy, schema, constants, or protocol definitions mirrored or "
      + "derived between stacks or packages instead of one authoritative source. Report any copy that "
      + "can drift as a FINDING with both locations, or record PASS with the authoritative owner evidence.",
  },
  {
    id: "delete_first",
    label: "Delete-First",
    instruction: "When behavior is replaced or moved, inspect the full diff for the superseded "
      + "implementation and any compatibility shim or fallback left behind. Report a FINDING with "
      + "file:line if the old implementation is retained without a deletion or retirement reason, or "
      + "record PASS listing the deleted symbols or confirming no replacement.",
  },
  {
    id: "temporary_directory_ttl",
    label: "Temporary directory TTL",
    instruction: "Search the diff for temporary or cache directories, temp-file helpers, lock "
      + "directories, and persisted local state. Verify each has an explicit owner, cleanup path, and "
      + "bounded TTL; report a FINDING with file:line if unmanaged, or record PASS with the searched "
      + "paths/evidence (or state that none were introduced).",
  },
];

/** Opt-in only: defaults off so existing fast/slow lane output stays unchanged.
 * Even when enabled, fast_lane receives no checklist items. */
export function antiEntropySemanticReviewChecklist(
  riskLane: "fast_lane" | "slow_lane",
  enabled = false,
): AntiEntropyReviewChecklistItem[] {
  if (!enabled || riskLane !== "slow_lane") return [];
  return SLOW_LANE_ANTI_ENTROPY_REVIEW_CHECKLIST.map(item => ({...item}));
}

type OverlapObservationStatus = "observed" | "incomplete_queue" | "unobserved_target_query";
const OVERLAP_OBSERVATION_STATUSES = new Set<OverlapObservationStatus>([
  "observed",
  "incomplete_queue",
  "unobserved_target_query",
]);

const CHANGE_WINDOW_PREFLIGHT_SCHEMA_VERSION = "pr_review_change_window_preflight_v0";
const CHANGE_WINDOW_PREFLIGHT_MAX_PEERS = 10;
type ChangeWindowPeerState = "OPEN" | "CLOSED" | "MERGED";
type ChangeWindowPreflightReason = "file_overlap_with_open_pr" | "pending_base_overlap"
  | "same_scope_duplicate_open_pr" | "file_overlap_with_recent_pr";
type ChangeWindowPreflightPeer = {
  number: number | null; title: string | null; peer_state: ChangeWindowPeerState;
  overlapping_modules: string[]; overlapping_files: string[]; overlapping_symbols: string[];
  pending_base_pr: boolean; pending_base_overlap: boolean;
  same_scope_duplicate: boolean; within_recent_window: boolean;
};

type ParsedChangeWindowPreflight = { peers: ChangeWindowPreflightPeer[]; recentWindowHours: number | null };

function parseChangeWindowPreflight(value: unknown): ParsedChangeWindowPreflight | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = value as JsonObject;
  const hours = raw.recent_window_hours;
  const stringList = (entry: unknown) =>
    Array.isArray(entry) && entry.every(item => typeof item === "string" && item.trim() !== "");
  if (raw.schema_version !== CHANGE_WINDOW_PREFLIGHT_SCHEMA_VERSION || raw.shadow !== true
      || (raw.blocking !== undefined && raw.blocking !== false) || !Array.isArray(raw.peers)
      || (hours !== undefined && (typeof hours !== "number" || !Number.isFinite(hours) || hours < 0))) return null;
  const peers: ChangeWindowPreflightPeer[] = [];
  for (const peer of raw.peers) {
    if (!peer || typeof peer !== "object" || Array.isArray(peer)) return null;
    const row = peer as JsonObject;
    if (typeof row.number !== "number" || !Number.isSafeInteger(row.number) || row.number <= 0
        || typeof row.title !== "string"
        || (row.peer_state !== "OPEN" && row.peer_state !== "CLOSED" && row.peer_state !== "MERGED")
        || !stringList(row.overlapping_modules) || !stringList(row.overlapping_files)
        || !stringList(row.overlapping_symbols) || typeof row.pending_base_pr !== "boolean"
        || typeof row.pending_base_overlap !== "boolean"
        || typeof row.same_scope_duplicate !== "boolean" || typeof row.within_recent_window !== "boolean") return null;
    peers.push({number: row.number, title: row.title.trim() || null, peer_state: row.peer_state,
      overlapping_modules: (row.overlapping_modules as string[]).map(item => item.trim()),
      overlapping_files: (row.overlapping_files as string[]).map(item => item.trim()),
      overlapping_symbols: (row.overlapping_symbols as string[]).map(item => item.trim()),
      pending_base_pr: row.pending_base_pr, pending_base_overlap: row.pending_base_overlap,
      same_scope_duplicate: row.same_scope_duplicate, within_recent_window: row.within_recent_window});
  }
  return {peers, recentWindowHours: typeof hours === "number" ? hours : null};
}

function changeWindowPreflightReasons(peers: readonly ChangeWindowPreflightPeer[]): ChangeWindowPreflightReason[] {
  const hasOverlap = (peer: ChangeWindowPreflightPeer) =>
    peer.overlapping_files.length > 0
    || (peer.peer_state === "OPEN" && peer.overlapping_modules.length > 0
        && peer.overlapping_symbols.length > 0);
  const openPeers = peers.filter(peer => peer.peer_state === "OPEN");
  const reasons: ChangeWindowPreflightReason[] = [];
  if (openPeers.some(hasOverlap)) reasons.push("file_overlap_with_open_pr");
  if (openPeers.some(peer => peer.pending_base_pr && peer.pending_base_overlap)) {
    reasons.push("pending_base_overlap");
  }
  if (openPeers.some(peer => peer.same_scope_duplicate)) reasons.push("same_scope_duplicate_open_pr");
  if (peers.some(peer => peer.peer_state !== "OPEN" && peer.within_recent_window && hasOverlap(peer))) {
    reasons.push("file_overlap_with_recent_pr");
  }
  return reasons;
}

/** Single TypeScript authority for PR review fast-lane vs redline slow-lane routing. */
export function classifyPrReviewRiskLane(value: unknown): JsonObject {
  const request = requireJsonObject(value, "PR review risk-lane request");
  const changedFiles = typeof request.changed_files === "number" && Number.isFinite(request.changed_files)
    ? Math.max(0, Math.trunc(request.changed_files))
    : 0;
  const additions = typeof request.additions === "number" && Number.isFinite(request.additions)
    ? Math.max(0, Math.trunc(request.additions))
    : 0;
  const deletions = typeof request.deletions === "number" && Number.isFinite(request.deletions)
    ? Math.max(0, Math.trunc(request.deletions))
    : 0;
  const paths = Array.isArray(request.paths)
    ? request.paths.filter((p): p is string => typeof p === "string" && p.trim() !== "")
    : [];
  const previousPaths = Array.isArray(request.previous_paths)
    ? request.previous_paths.filter((p): p is string => typeof p === "string" && p.trim() !== "")
    : [];
  const allPaths = Array.from(new Set([...paths, ...previousPaths]));
  const overlaps = (Array.isArray(request.in_flight_overlaps) ? request.in_flight_overlaps : [])
    .filter(row => !row || typeof row !== "object" || Array.isArray(row)
      || (row as JsonObject).peer_state === undefined
      || (row as JsonObject).peer_state === "OPEN");
  const rawOverlapStatus = request.overlap_observation_status;
  const overlapObservationStatus: OverlapObservationStatus =
    typeof rawOverlapStatus === "string" && OVERLAP_OBSERVATION_STATUSES.has(rawOverlapStatus as OverlapObservationStatus)
      ? (rawOverlapStatus as OverlapObservationStatus)
      : "observed";
  const escalationTexts = Array.isArray(request.escalation_texts) ? request.escalation_texts : [];
  const antiEntropyReview = request.anti_entropy_review === true;
  const preflight = parseChangeWindowPreflight(request.change_window_preflight);
  const preflightPeers = preflight ? preflight.peers : [];
  const preflightReasons = changeWindowPreflightReasons(preflightPeers);
  const recentWindowHours = preflight ? preflight.recentWindowHours : null;

  const netAdditions = additions - deletions;
  const delAddRatio = additions > 0 ? Number((deletions / additions).toFixed(4)) : 1;
  const architectureBloat = additions > ARCHITECTURE_BLOAT_MIN_ADDITIONS
    && delAddRatio < ARCHITECTURE_BLOAT_MAX_DEL_ADD_RATIO;
  const redlinePaths = allPaths.filter(isRedlineReviewPath);
  const explicitEscalation = parseReviewEscalationMarker(escalationTexts);
  const inFlightCollision = overlaps.length > 0;

  const reasons: string[] = [];
  if (changedFiles > FAST_LANE_MAX_CHANGED_FILES) reasons.push("exceeds_fast_lane_file_limit");
  if (netAdditions > FAST_LANE_MAX_NET_ADDITIONS) reasons.push("exceeds_fast_lane_net_additions");
  if (deletions > FAST_LANE_MAX_DELETIONS) reasons.push("exceeds_fast_lane_deletions");
  if (redlinePaths.length > 0) reasons.push("touches_redline_surface");
  if (architectureBloat) reasons.push("architecture_bloat_pure_additive");
  if (explicitEscalation !== null) reasons.push(`explicit_review_escalation_${explicitEscalation}`);

  const advisoryReasons: string[] = [];
  if (inFlightCollision) advisoryReasons.push("in_flight_module_collision");
  // Shadow-only in slice 1A: never changes risk_lane or the fast/slow thresholds.
  for (const reason of preflightReasons) advisoryReasons.push(reason);

  const fastLaneEligible = reasons.length === 0;
  const riskLane = fastLaneEligible ? "fast_lane" : "slow_lane";
  const escalationTarget = explicitEscalation === "maintainer"
    ? "maintainer"
    : fastLaneEligible
      ? "cross_seat_fast_lane"
      : "gpt";

  return {
    schema_version: "pr_review_risk_lane_v0",
    risk_lane: riskLane,
    fast_lane_eligible: fastLaneEligible,
    escalation_target: escalationTarget,
    explicit_escalation: explicitEscalation,
    touches_redline_surface: redlinePaths.length > 0,
    redline_paths: redlinePaths.slice(0, 10),
    architecture_bloat: architectureBloat,
    in_flight_collision: inFlightCollision,
    overlap_observation_status: overlapObservationStatus,
    changed_files: changedFiles,
    additions,
    deletions,
    net_additions: netAdditions,
    del_add_ratio: delAddRatio,
    reasons,
    advisory_reasons: advisoryReasons,
    ...(preflight
      ? {
        change_window_preflight: {
          schema_version: CHANGE_WINDOW_PREFLIGHT_SCHEMA_VERSION,
          shadow: true,
          blocking: false,
          reasons: preflightReasons,
          peer_count: preflightPeers.length,
          peers: preflightPeers.slice(0, CHANGE_WINDOW_PREFLIGHT_MAX_PEERS),
          ...(recentWindowHours !== null ? {recent_window_hours: recentWindowHours} : {}),
        },
      }
      : {}),
    ...(antiEntropyReview && riskLane === "slow_lane"
      ? { anti_entropy_review_checklist: antiEntropySemanticReviewChecklist(riskLane, true) }
      : {}),
  };
}
