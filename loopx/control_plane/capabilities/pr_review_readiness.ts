/** Caller-declared authority assigns review work, never GitHub privileges.
 * Only the repository facts are durable across callers and requests. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireInteger, requireBoolean, requireJsonObject, requireNonEmptyString, requireStringLiteral} from "../runtime_decode.ts";

function authorization(request: JsonObject) {
  return requireStringLiteral(request.self_merge_delegation, ["yes", "no", "unknown"], "self_merge_delegation");
}

const policyHolds = new Set([
  "github_review_decision_not_approved", "repository_merge_state_blocked",
  "status_checks_failed", "status_checks_incomplete", "status_checks_missing", "status_checks_pending",
]);

export function qualifyMergeReadiness(request: JsonObject): JsonObject {
  const facts = requireJsonObject(request.material_state, "material_state");
  const expected = requireNonEmptyString(request.expected_exact_head, "expected_exact_head");
  const delegated = authorization(request);
  const review = requireJsonObject(facts.review_conclusion, "review_conclusion");
  const checks = requireJsonObject(facts.checks, "checks");
  const counts = requireJsonObject(checks.counts, "counts");
  const threads = requireJsonObject(facts.review_threads, "review_threads");
  const wait = requireBoolean(facts.wait_for_ci, "wait_for_ci");
  const approved = review.valid === true && review.verdict === "APPROVE";
  const reapproval = facts.review_decision === "CHANGES_REQUESTED" || facts.review_decision === "DISMISSED"
    || review.state === "CHANGES_REQUESTED" || review.state === "DISMISSED" || review.reapproval_required === true;
  // A formal opinion stays primary without erasing a qualified author review.
  const paired = delegated === "yes" && facts.review_decision === "REVIEW_REQUIRED"
    && review.state === "APPROVED" && review.author_owned_commented_approval === true;
  const fallback = !reapproval && request.author_owned === true && approved && (review.state === "COMMENTED" || paired);
  const blocked: string[] = [];
  if (facts.state !== "OPEN") blocked.push("pull_request_not_open");
  if (facts.is_draft) blocked.push("draft_pull_request");
  if (facts.exact_head !== expected) blocked.push("remote_head_mismatch");
  if (reapproval) blocked.push("fresh_exact_head_approval_required");
  if (review.valid !== true) blocked.push("current_head_review_missing_or_invalid");
  else if (!approved) blocked.push("current_head_conclusion_not_approval");
  if (facts.review_decision !== "APPROVED" && !fallback) blocked.push("github_review_decision_not_approved");
  if (wait) {
    if (typeof checks.total !== "number" || checks.total <= 0) blocked.push("status_checks_missing");
    else {
      if (counts.failure) blocked.push("status_checks_failed");
      if (counts.pending) blocked.push("status_checks_pending");
      if (counts.success !== checks.total) blocked.push("status_checks_incomplete");
    }
  }
  if (threads.complete !== true || typeof threads.unresolved_count !== "number" || threads.unresolved_count < 0) {
    blocked.push("review_threads_incomplete");
  } else if (threads.unresolved_count > 0) blocked.push("unresolved_review_threads");

  const state = facts.merge_state;
  const behind = state === "BEHIND" && facts.mergeability === "MERGEABLE";
  if (facts.mergeability === "CONFLICTING" || state === "DIRTY" || state === "DRAFT") {
    blocked.push("merge_state_requires_update");
  } else if (!state || state === "UNKNOWN" || (state === "BEHIND" && !behind)) {
    blocked.push("merge_state_unverified");
  } else if (state === "BLOCKED" && wait && !fallback) blocked.push("repository_merge_state_blocked");
  if (facts.pr_body_visual_evidence) {
    const visual = requireJsonObject(facts.pr_body_visual_evidence, "pr_body_visual_evidence");
    if (visual.required === true && visual.status === "missing") blocked.push("missing_ui_visual_evidence_in_pr_body");
  }
  if (facts.review_profile_status && review.valid === true) {
    const profile = requireJsonObject(facts.review_profile_status, "review_profile_status");
    if (profile.active_profile_digest && profile.prior_review_matches_profile !== true) {
      blocked.push(profile.observed_profile_binding_status === "bound" && profile.observed_profile_digest
        && profile.observed_profile_digest !== profile.active_profile_digest
        ? "review_profile_digest_stale" : "review_profile_digest_missing_or_invalid");
    }
  }
  const bypass = behind || (paired && fallback) || ((fallback || !wait) && state === "BLOCKED");
  // Only reviewer assignment can yield to delegation. Keep even overridable
  // policy holds visible and never infer separate admin authority.
  const needsReview = blocked.includes("current_head_review_missing_or_invalid");
  const otherBlocker = blocked.some(reason => reason !== "current_head_review_missing_or_invalid"
    && reason !== "github_review_decision_not_approved" && reason !== "repository_merge_state_blocked");
  let next: string;
  if (otherBlocker) next = "resolve_blockers";
  else if (delegated === "unknown") next = "verify_existing_authorization";
  else if (delegated === "no") next = "follow_repository_policy";
  else if (needsReview) next = "self_review";
  else if (bypass || blocked.length) next = "verify_admin_bypass_authority";
  else next = "self_merge_after_validation";
  return {
    ready: blocked.length === 0, blocking_reasons: blocked,
    author_owned_commented_approval: fallback, admin_bypass_required: bypass,
    admin_bypass_overrides_this_gate: blocked.every(reason => policyHolds.has(reason)),
    self_merge_delegation: delegated, next_action: next,
  };
}

/** A caller attests existing delegation for one checkout. This only assigns
 * the review. Neither this request nor the result is an approval record. */
export function qualifyPremerge(request: JsonObject): JsonObject {
  const executed = requireBoolean(request.execute, "execute");
  const changed = requireBoolean(request.changed, "changed");
  const direct = requireInteger(request.direct_failures, "direct_failures");
  const runs = requireInteger(request.run_failures, "run_failures");
  const holds = requireInteger(request.manual_holds, "manual_holds");
  if (Math.min(direct, runs, holds) < 0) throw new EffectRuntimeRequestError("negative premerge count");
  const head = request.self_review_head;
  if (head != null && (typeof head !== "string" || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(head))) {
    throw new EffectRuntimeRequestError("expected full self-review commit");
  }
  const verified = executed && changed && !direct && !runs;
  const selfReview = verified && head != null && authorization(request) === "yes";
  let status: string;
  if (direct || runs) status = "failed";
  else if (!changed) status = "no_changes";
  else if (holds) status = selfReview ? "self_review_required" : "manual_review_required";
  else status = executed ? "passed" : "preview_only";
  return {
    status, automated_checks_passed: verified, merge_gate_passed: status === "passed",
    self_merge_allowed: false, self_merge_validation_passed: status === "passed",
    self_merge_authority: {
      granted: false, reason: "repository_policy_required",
      next_gate: "apply repository policy and exact-head merge readiness",
    },
    ...(selfReview ? {self_review_head: head} : {}),
    direct_failure_count: direct, run_failure_count: runs, manual_hold_count: holds,
  };
}
