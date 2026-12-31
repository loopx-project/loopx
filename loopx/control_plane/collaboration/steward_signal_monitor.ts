/** Steward PR signal monitor scope normalization, architecture alerts, and observation hashing. */
import { createHash } from "node:crypto";
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { parseIsoTimestamp, parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  declaredAuthorReviewDisposition,
  headBindingExplicitlyBindsCurrentHead,
  isCommentedRequestChangesObjection,
  parseHeadCommitTime,
} from "../capabilities/pr_review_approval_closeout.ts";
import {
  evaluateDelegationObservation,
  normalizeDelegationFilter,
} from "./steward_monitor_presets.ts";
import { monitorObservation } from "./monitor_observation_hash.ts";

const PR_SIGNAL_VERDICTS = new Set(["APPROVE", "REQUEST_CHANGES", "NONE"]);
const PR_AUTHOR_MODES = new Set(["include", "exclude"]);
const SIGNAL_SCOPE_SCHEMA = "steward_signal_monitor_scope_v0";
const REPO_SLUG_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function normalizeRepositorySlug(value: unknown, label: string): string {
  const slug = requireNonEmptyString(value, label).trim();
  if (!REPO_SLUG_PATTERN.test(slug)) {
    throw new EffectRuntimeRequestError(`invalid ${label}: ${slug}`);
  }
  const [owner, repo] = slug.split("/");
  if (owner === "." || owner === ".." || repo === "." || repo === "..") {
    throw new EffectRuntimeRequestError(`invalid ${label}: ${slug}`);
  }
  return slug;
}

function positiveStalledHours(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} must be a positive finite number`);
  }
  return value;
}

function normalizeVerdictHours(filter: JsonObject): Record<string, number> {
  const field = "min_stalled_hours_by_verdict";
  const hours = requireJsonObject(filter[field], `pr_filter.${field}`);
  const keys = Object.keys(hours).sort();
  if (!keys.length || keys.some(key => !PR_SIGNAL_VERDICTS.has(key))) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} needs at least one supported verdict and no other keys`);
  }
  if (filter.effective_verdicts !== undefined || filter.min_stalled_hours !== undefined) {
    throw new EffectRuntimeRequestError(`pr_filter.${field} replaces effective_verdicts and min_stalled_hours`);
  }
  return Object.fromEntries(keys.map(key => [key, positiveStalledHours(hours[key], `${field}.${key}`)]));
}

function monitoredVerdicts(filter: JsonObject | null): Set<string> | null {
  const hours = jsonObject(filter?.min_stalled_hours_by_verdict);
  if (hours) return new Set(Object.keys(hours));
  return Array.isArray(filter?.effective_verdicts) ? new Set(filter.effective_verdicts.map(String)) : null;
}

export function normalizeStewardSignalMonitorScope(value: unknown): JsonObject | null {
  if (value === undefined || value === null) return null;
  const scope = requireJsonObject(value, "steward monitor signal scope");
  const allowedKeys = new Set([
    "schema_version", "include_portfolio", "include_inbox", "repositories", "pr_filter", "delegation_filter",
  ]);
  for (const key of Object.keys(scope)) {
    if (!allowedKeys.has(key)) {
      throw new EffectRuntimeRequestError(`unsupported signal_scope field: ${key}`);
    }
  }
  if (scope.schema_version !== SIGNAL_SCOPE_SCHEMA) {
    throw new EffectRuntimeRequestError(`signal_scope requires schema_version=${SIGNAL_SCOPE_SCHEMA}`);
  }
  const includePortfolio = scope.include_portfolio === undefined ? true : scope.include_portfolio;
  const includeInbox = scope.include_inbox === undefined ? true : scope.include_inbox;
  if (typeof includePortfolio !== "boolean" || typeof includeInbox !== "boolean") {
    throw new EffectRuntimeRequestError("signal_scope include_portfolio and include_inbox must be booleans");
  }
  let normalizedRepositories: string[] | null = null;
  if (scope.repositories !== undefined && scope.repositories !== null) {
    if (!Array.isArray(scope.repositories) || scope.repositories.length === 0) {
      throw new EffectRuntimeRequestError("signal_scope.repositories must be a non-empty array");
    }
    const slugs = scope.repositories.map((entry) => normalizeRepositorySlug(entry, "signal_scope.repositories[]"));
    normalizedRepositories = [...new Set(slugs)].sort((a, b) => a.localeCompare(b));
  }
  let normalizedFilter: JsonObject | null = null;
  if (scope.pr_filter !== undefined && scope.pr_filter !== null) {
    const rawFilter = requireJsonObject(scope.pr_filter, "PR signal filter");
    const allowedFilterKeys = new Set([
      "exclude_drafts",
      "exclude_conflicting",
      "exclude_architecture_frozen",
      "effective_verdicts",
      "required_approver_declarations",
      "author_mode",
      "authors",
      "min_stalled_hours",
      "min_stalled_hours_by_verdict",
    ]);
    for (const key of Object.keys(rawFilter)) {
      if (!allowedFilterKeys.has(key)) {
        throw new EffectRuntimeRequestError(`unsupported pr_filter field: ${key}`);
      }
    }
    const nextFilter: JsonObject = {};
    for (const boolKey of ["exclude_drafts", "exclude_conflicting", "exclude_architecture_frozen"] as const) {
      if (rawFilter[boolKey] !== undefined) {
        if (typeof rawFilter[boolKey] !== "boolean") {
          throw new EffectRuntimeRequestError(`pr_filter.${boolKey} must be a boolean`);
        }
        nextFilter[boolKey] = rawFilter[boolKey];
      }
    }
    if (rawFilter.required_approver_declarations !== undefined) {
      if (!Array.isArray(rawFilter.required_approver_declarations) || rawFilter.required_approver_declarations.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.required_approver_declarations must be a non-empty array");
      }
      const tokens = rawFilter.required_approver_declarations.map((entry) =>
        requireNonEmptyString(entry, "pr_filter.required_approver_declarations[]").toLowerCase(),
      );
      nextFilter.required_approver_declarations = [...new Set(tokens)].sort();
    }
    if (rawFilter.effective_verdicts !== undefined) {
      if (!Array.isArray(rawFilter.effective_verdicts) || rawFilter.effective_verdicts.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.effective_verdicts must be a non-empty array");
      }
      const verdicts = rawFilter.effective_verdicts.map((item) => {
        if (typeof item !== "string" || !PR_SIGNAL_VERDICTS.has(item)) {
          throw new EffectRuntimeRequestError(`invalid pr_filter.effective_verdicts entry: ${String(item)}`);
        }
        return item;
      });
      nextFilter.effective_verdicts = [...new Set(verdicts)];
    }
    if (rawFilter.author_mode !== undefined || rawFilter.authors !== undefined) {
      if (typeof rawFilter.author_mode !== "string" || !PR_AUTHOR_MODES.has(rawFilter.author_mode)) {
        throw new EffectRuntimeRequestError("pr_filter.author_mode must be include or exclude");
      }
      if (!Array.isArray(rawFilter.authors) || rawFilter.authors.length === 0) {
        throw new EffectRuntimeRequestError("pr_filter.authors must be a non-empty array when author_mode is set");
      }
      const authors = rawFilter.authors.map((entry) => requireNonEmptyString(entry, "pr_filter.authors[]").toLowerCase());
      nextFilter.author_mode = rawFilter.author_mode;
      nextFilter.authors = [...new Set(authors)].sort();
    }
    if (rawFilter.min_stalled_hours_by_verdict !== undefined) {
      nextFilter.min_stalled_hours_by_verdict = normalizeVerdictHours(rawFilter);
    } else if (rawFilter.min_stalled_hours !== undefined) {
      nextFilter.min_stalled_hours = positiveStalledHours(rawFilter.min_stalled_hours, "min_stalled_hours");
    }
    normalizedFilter = nextFilter;
  }
  const normalizedDelegationFilter = scope.delegation_filter !== undefined && scope.delegation_filter !== null
    ? normalizeDelegationFilter(scope.delegation_filter)
    : null;
  return {
    schema_version: SIGNAL_SCOPE_SCHEMA,
    include_portfolio: includePortfolio,
    include_inbox: includeInbox,
    ...(normalizedRepositories !== null ? { repositories: normalizedRepositories } : {}),
    ...(normalizedFilter !== null ? { pr_filter: normalizedFilter } : {}),
    ...(normalizedDelegationFilter !== null ? { delegation_filter: normalizedDelegationFilter } : {}),
  };
}

function prAuthorLogin(item: JsonObject): string {
  const authorObj = jsonObject(item.author);
  const raw = authorObj ? authorObj.login : item.author;
  return typeof raw === "string" ? raw.trim().toLowerCase() : "";
}

// Align with pr_review_approval_closeout.ts repositoryReviewers.
const REPOSITORY_REVIEWER_ASSOCIATIONS = new Set([
  "OWNER",
  "MEMBER",
  "COLLABORATOR",
  "CONTRIBUTOR",
]);

function isDisqualifiedIndependentApprover(review: JsonObject): boolean {
  if (review.author_is_bot === true) return true;
  if (typeof review.author_association === "string" && review.author_association.trim() !== "") {
    return !REPOSITORY_REVIEWER_ASSOCIATIONS.has(review.author_association.trim().toUpperCase());
  }
  return false;
}

function isIndependentRepositoryReview(review: JsonObject): boolean {
  if (review.author_is_pr_author === true || review.author_is_bot === true) return false;
  if (review.independent_review === true) return !isDisqualifiedIndependentApprover(review);
  return (
    typeof review.author_association === "string"
    && REPOSITORY_REVIEWER_ASSOCIATIONS.has(review.author_association.trim().toUpperCase())
  );
}

function parseItemHeadCommitTime(item?: JsonObject): number {
  if (!item) return Number.NEGATIVE_INFINITY;
  const headOid = typeof item.headRefOid === "string" ? item.headRefOid.trim().toLowerCase() : undefined;
  return parseHeadCommitTime(item.head_committed_at, item, headOid);
}

function actionableExactHeadReviewVerdict(
  review: JsonObject,
  headCommitTime: number = Number.NEGATIVE_INFINITY,
): "DISMISSED" | "CONFLICT" | "APPROVE" | "REQUEST_CHANGES" | null {
  const state = String(review.state ?? "").trim().toUpperCase();
  if (state === "DISMISSED") return "DISMISSED";
  const verdict = review.verdict === "APPROVE" || review.verdict === "REQUEST_CHANGES" ? review.verdict : null;
  if (review.valid_verdict_review === true) {
    if (verdict === "APPROVE" && review.author_is_pr_author !== true && isDisqualifiedIndependentApprover(review)) {
      return null;
    }
    return verdict;
  }
  const formal = review.author_is_pr_author === true
    ? null
    : (review.formal_github_verdict === "APPROVE" || review.formal_github_verdict === "REQUEST_CHANGES"
      ? review.formal_github_verdict
      : null);
  if (formal === "APPROVE" && isDisqualifiedIndependentApprover(review)) {
    return null;
  }
  if (formal !== null && verdict !== null && formal !== verdict) return "CONFLICT";
  if (formal !== null) return formal;
  let coversHeadCommit: boolean | undefined;
  if (typeof review.covers_head_commit === "boolean") {
    coversHeadCommit = review.covers_head_commit;
  } else if (Number.isFinite(headCommitTime)) {
    const submittedMs = typeof review.submitted_at === "string"
      ? parseIsoTimestamp(review.submitted_at)?.getTime() ?? null
      : null;
    coversHeadCommit = submittedMs !== null && submittedMs >= headCommitTime;
  }
  const explicitHeadBinding = headBindingExplicitlyBindsCurrentHead(review.head_binding);
  const explicitlyBindsHead = explicitHeadBinding !== null
    ? explicitHeadBinding
    : review.explicitly_binds_head === true;
  if (
    isCommentedRequestChangesObjection({
      state,
      verdict,
      isPrAuthor: review.author_is_pr_author === true,
      reviewerDeclaration: review.reviewer_declaration,
      coversHeadCommit,
      explicitlyBindsHead,
    })
  ) {
    return "REQUEST_CHANGES";
  }
  return null;
}

function classifyApprovalSources(review: JsonObject): string[] {
  const sources = new Set<string>();
  const declaration = String(review.reviewer_declaration ?? "").trim().toLowerCase();
  const independent = isIndependentRepositoryReview(review);
  if (declaration) {
    if (declaration.includes("gpt") || declaration.includes("openai")) {
      sources.add("declared_gpt_openai");
    } else if (declaration.includes("gemini") || declaration.includes("google") || declaration.includes("antigravity")) {
      sources.add("declared_gemini_antigravity");
    } else {
      sources.add("declared_other");
    }
    if (independent) sources.add("independent_review");
    return [...sources].sort();
  }
  if (independent) {
    return ["independent_review"];
  }
  if (review.valid_verdict_review === true) {
    return ["legacy_bilingual_no_declaration"];
  }
  if (review.author_is_pr_author !== true && review.formal_github_verdict === "APPROVE") {
    return ["formal_github_approved_no_declaration"];
  }
  return ["other_approved"];
}

function activeExactHeadReviewMap(
  reviewSummary: JsonObject,
  headCommitTime: number = Number.NEGATIVE_INFINITY,
): { latestByActor: Map<string, { verdict: string; declaration: string; review: JsonObject }>; hasConflict: boolean } {
  const exactReviews = Array.isArray(reviewSummary.exact_head_reviews) ? reviewSummary.exact_head_reviews : [];
  const latestByActor = new Map<string, { verdict: string; declaration: string; review: JsonObject }>();
  const formalVerdictByLogin = new Map<string, string>();
  let hasConflict = reviewSummary.has_review_conflict === true;
  for (const [reviewIndex, entry] of exactReviews.entries()) {
    const review = jsonObject(entry);
    if (!review) continue;
    const actionable = actionableExactHeadReviewVerdict(review, headCommitTime);
    if (actionable === null) continue;
    const loginKey = String(review.author_login ?? "").trim().toLowerCase();
    const declarationKey = String(review.reviewer_declaration ?? "").trim().toLowerCase();
    const actorKey = `${loginKey}\0${declarationKey}`;
    const state = String(review.state ?? "").trim().toUpperCase();
    const isNonAuthor = review.author_is_pr_author !== true;
    const disposition = declaredAuthorReviewDisposition(state, actionable, !isNonAuthor, declarationKey);
    if (actionable === "DISMISSED") {
      if (disposition === "dismiss_record_only") continue;
      latestByActor.delete(actorKey);
      if (isNonAuthor && loginKey) formalVerdictByLogin.delete(loginKey);
    } else if (actionable === "CONFLICT") {
      hasConflict = true;
      latestByActor.set(actorKey, {
        verdict: "REQUEST_CHANGES",
        declaration: String(review.reviewer_declaration ?? "").toLowerCase(),
        review,
      });
      if (isNonAuthor && loginKey && (state === "APPROVED" || state === "CHANGES_REQUESTED")) {
        formalVerdictByLogin.set(loginKey, "REQUEST_CHANGES");
      }
    } else {
      // Align with pr_review_approval_closeout.ts effectiveOpinions:
      // a non-author COMMENTED approval cannot displace that reviewer's
      // still-active formal CHANGES_REQUESTED opinion on the same head.
      if (
        isNonAuthor
        && state === "COMMENTED"
        && actionable === "APPROVE"
        && loginKey
        && formalVerdictByLogin.get(loginKey) === "REQUEST_CHANGES"
      ) {
        continue;
      }
      if (isNonAuthor && loginKey && (state === "APPROVED" || state === "CHANGES_REQUESTED")) {
        formalVerdictByLogin.set(loginKey, actionable);
      }
      // A shared author account and its declaration do not identify the
      // reviewer who could withdraw a different COMMENTED objection.
      const opinionKey = disposition === "preserve_objection"
        ? `${actorKey}\0objection\0${reviewIndex}` : actorKey;
      latestByActor.set(opinionKey, {
        verdict: actionable,
        declaration: String(review.reviewer_declaration ?? "").toLowerCase(),
        review,
      });
    }
  }
  return { latestByActor, hasConflict };
}

function hasActiveRequestChanges(latestByActor: Map<string, { verdict: string; declaration: string; review: JsonObject }>): boolean {
  return Array.from(latestByActor.values()).some((entry) => entry.verdict === "REQUEST_CHANGES");
}

function hasMatchingApprovedReviewerDeclaration(item: JsonObject, requiredTokens: string[]): boolean {
  const reviewSummary = jsonObject(item.review_summary);
  if (!reviewSummary || reviewSummary.effective_verdict !== "APPROVE" || reviewSummary.has_review_conflict === true) {
    return false;
  }
  const { latestByActor, hasConflict } = activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item));
  if (hasConflict || hasActiveRequestChanges(latestByActor)) return false;
  return Array.from(latestByActor.values()).some(
    (entry) => entry.verdict === "APPROVE" && requiredTokens.some((tok) => entry.declaration.includes(tok)),
  );
}

function collectApprovalSources(item: JsonObject): string[] {
  const reviewSummary = jsonObject(item.review_summary);
  if (!reviewSummary || reviewSummary.effective_verdict !== "APPROVE" || reviewSummary.has_review_conflict === true) {
    return [];
  }
  const { latestByActor, hasConflict } = activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item));
  if (hasConflict || hasActiveRequestChanges(latestByActor)) return [];
  const sources = new Set<string>();
  for (const entry of latestByActor.values()) {
    if (entry.verdict === "APPROVE") {
      for (const source of classifyApprovalSources(entry.review)) {
        sources.add(source);
      }
    }
  }
  if (sources.size === 0 && Array.isArray(reviewSummary.approval_sources)) {
    for (const raw of reviewSummary.approval_sources) {
      if (typeof raw === "string" && raw.trim()) sources.add(raw.trim());
    }
  }
  if (sources.size === 0) {
    sources.add("other_approved");
  }
  return [...sources].sort();
}

function itemRepositorySlug(item: JsonObject): string {
  return typeof item.repository === "string" ? item.repository.trim() : "";
}

function compareRepositoryItems(aRaw: unknown, bRaw: unknown): number {
  const a = jsonObject(aRaw);
  const b = jsonObject(bRaw);
  const repoCmp = (a ? itemRepositorySlug(a) : "").localeCompare(b ? itemRepositorySlug(b) : "");
  if (repoCmp !== 0) return repoCmp;
  const aNum = a && typeof a.number === "number" && Number.isInteger(a.number) ? a.number : -1;
  const bNum = b && typeof b.number === "number" && Number.isInteger(b.number) ? b.number : -1;
  if (aNum !== bNum) return aNum - bNum;
  const aHead = a && typeof a.headRefOid === "string" ? a.headRefOid : "";
  const bHead = b && typeof b.headRefOid === "string" ? b.headRefOid : "";
  return aHead.localeCompare(bHead);
}

function isMultiRepositoryObservation(
  signalScope: JsonObject | null,
  repo: JsonObject | null,
  items: readonly unknown[] | null,
): boolean {
  if (Array.isArray(signalScope?.repositories) && signalScope.repositories.length > 1) {
    return true;
  }
  if (Array.isArray(repo?.repositories) && repo.repositories.length > 1) {
    return true;
  }
  if (items !== null) {
    const seen = new Set<string>();
    for (const raw of items) {
      const obj = jsonObject(raw);
      const slug = obj ? itemRepositorySlug(obj) : "";
      if (slug) {
        seen.add(slug);
        if (seen.size > 1) return true;
      }
    }
  }
  return false;
}

function buildApprovalSourceBuckets(items: JsonObject[], qualifyWithRepository: boolean): JsonObject {
  if (!qualifyWithRepository) {
    const buckets = new Map<string, Set<number>>();
    for (const item of items) {
      const prNumber = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
      if (prNumber === null) continue;
      for (const source of collectApprovalSources(item)) {
        let numbers = buckets.get(source);
        if (!numbers) {
          numbers = new Set<number>();
          buckets.set(source, numbers);
        }
        numbers.add(prNumber);
      }
    }
    return Object.fromEntries(
      [...buckets.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([bucket, numbers]) => [bucket, [...numbers].sort((a, b) => a - b)]),
    );
  }
  const buckets = new Map<string, Map<string, { repo: string; number: number }>>();
  for (const item of items) {
    const prNumber = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
    if (prNumber === null) continue;
    const repo = itemRepositorySlug(item);
    const key = repo ? `${repo}#${prNumber}` : `#${prNumber}`;
    for (const source of collectApprovalSources(item)) {
      let entries = buckets.get(source);
      if (!entries) {
        entries = new Map<string, { repo: string; number: number }>();
        buckets.set(source, entries);
      }
      entries.set(key, { repo, number: prNumber });
    }
  }
  return Object.fromEntries(
    [...buckets.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([bucket, entries]) => [
        bucket,
        [...entries.entries()]
          .sort(([, a], [, b]) => a.repo.localeCompare(b.repo) || a.number - b.number)
          .map(([key]) => key),
      ]),
  );
}

function hasIncompleteReviewCoverage(item: JsonObject, reviewSummary: JsonObject | null): boolean {
  return item.reviews_coverage_incomplete === true || reviewSummary?.reviews_coverage_incomplete === true;
}

const MICROS_PER_HOUR = 3_600_000_000n;

function stalledAgeThresholdMicros(hours: number): bigint {
  const [mantissa, exponent = "0"] = hours.toString().split("e");
  const [whole, fraction = ""] = mantissa.split(".");
  const shift = Number(exponent) - fraction.length;
  const micros = BigInt(whole + fraction) * MICROS_PER_HOUR;
  if (shift >= 0) return micros * 10n ** BigInt(shift);
  const divisor = 10n ** BigInt(-shift);
  // Ages are integral microseconds, so a fractional cutoff must round up.
  return (micros + divisor - 1n) / divisor;
}

function classifyStalledBucket(stalledAgeMicros: bigint, authorReplyBypass: boolean): string {
  if (authorReplyBypass) return "awaiting_maintainer_reply";
  if (stalledAgeMicros >= 168n * MICROS_PER_HOUR) return "7d_plus";
  if (stalledAgeMicros >= 72n * MICROS_PER_HOUR) return "72h_plus";
  if (stalledAgeMicros >= 24n * MICROS_PER_HOUR) return "24h_to_72h";
  return "under_24h";
}

const ARCHITECTURE_FREEZE_TAG = "[架构膨胀/撞车冻结]";
const STEWARD_BLOAT_MIN_ADDITIONS = 1500;
const STEWARD_BLOAT_MAX_DEL_ADD_RATIO = 0.15;

function extractPrModuleRoots(item: JsonObject): string[] {
  const roots = new Set<string>();
  const rawFiles: string[] = [];
  for (const field of ["files", "changed_files", "key_files", "module_roots"]) {
    const val = item[field];
    if (!Array.isArray(val)) continue;
    for (const entry of val) {
      if (typeof entry === "string" && entry.trim()) rawFiles.push(entry.trim());
      else if (entry && typeof entry === "object" && typeof (entry as JsonObject).path === "string") {
        rawFiles.push(String((entry as JsonObject).path).trim());
      }
    }
  }
  for (const raw of rawFiles) {
    const norm = raw.replaceAll("\\", "/").replace(/^\/+/, "");
    const parts = norm.split("/");
    if (parts[0] === "packages" && parts.length >= 2 && parts[1] !== "README.md") {
      roots.add(`packages/${parts[1]}`);
    } else if (parts[0] === "apps" && parts[1] === "workbench" && parts[2] === "packages" && parts.length >= 6 && parts[4] === "src") {
      const seg = parts[5];
      if (!seg.includes(".")) roots.add(`apps/workbench/packages/${parts[3]}/src/${seg}`);
    } else if (parts[0] === "loopx" && (parts[1] === "control_plane" || parts[1] === "capabilities" || parts[1] === "extensions") && parts.length >= 3) {
      const seg = parts[2];
      if (!seg.includes(".")) roots.add(`loopx/${parts[1]}/${seg}`);
    }
  }
  return [...roots].sort();
}

export function detectStewardPrArchitectureAlerts(rawItems: readonly unknown[]): {
  alerts: JsonObject[];
  frozenPrKeys: Set<string>;
} {
  const alertsByKey = new Map<string, {
    repository: string;
    number: number;
    headRefOid: string | null;
    additions: number;
    deletions: number;
    del_add_ratio: number;
    reasons: Set<string>;
    overlapping_modules: Set<string>;
    colliding_prs: Set<number>;
  }>();
  const moduleToPrs = new Map<string, Array<{ repo: string; number: number; key: string }>>();

  const parsedItems: Array<{ item: JsonObject; repo: string; number: number; key: string; additions: number; deletions: number }> = [];
  for (const raw of rawItems) {
    const item = jsonObject(raw);
    if (!item || item.isDraft === true) continue;
    const state = typeof item.state === "string" ? item.state.toUpperCase() : "OPEN";
    if (state !== "OPEN") continue;
    const num = typeof item.number === "number" && Number.isInteger(item.number) ? item.number : null;
    if (num === null) continue;
    const repo = itemRepositorySlug(item);
    const key = repo ? `${repo}#${num}` : `#${num}`;
    const scale = jsonObject(item.scale);
    const additions = typeof item.additions === "number" ? item.additions : (typeof scale?.additions === "number" ? scale.additions : 0);
    const deletions = typeof item.deletions === "number" ? item.deletions : (typeof scale?.deletions === "number" ? scale.deletions : 0);
    parsedItems.push({ item, repo, number: num, key, additions, deletions });
    for (const modRoot of extractPrModuleRoots(item)) {
      const scopedMod = repo ? `${repo}:${modRoot}` : modRoot;
      const list = moduleToPrs.get(scopedMod) ?? [];
      list.push({ repo, number: num, key });
      moduleToPrs.set(scopedMod, list);
    }
  }

  function ensureAlert(entry: typeof parsedItems[number]) {
    let record = alertsByKey.get(entry.key);
    if (!record) {
      const ratio = entry.additions > 0 ? Number((entry.deletions / entry.additions).toFixed(4)) : 1;
      record = {
        repository: entry.repo,
        number: entry.number,
        headRefOid: typeof entry.item.headRefOid === "string" ? entry.item.headRefOid
          : (typeof entry.item.head_oid === "string" ? entry.item.head_oid : null),
        additions: entry.additions,
        deletions: entry.deletions,
        del_add_ratio: ratio,
        reasons: new Set<string>(),
        overlapping_modules: new Set<string>(),
        colliding_prs: new Set<number>(),
      };
      alertsByKey.set(entry.key, record);
    }
    return record;
  }

  const byKey = new Map(parsedItems.map(p => [p.key, p]));
  for (const entry of parsedItems) {
    const ratio = entry.additions > 0 ? entry.deletions / entry.additions : 1;
    if (entry.additions > STEWARD_BLOAT_MIN_ADDITIONS && ratio < STEWARD_BLOAT_MAX_DEL_ADD_RATIO) {
      ensureAlert(entry).reasons.add("architecture_bloat_pure_additive");
    }
  }

  for (const [scopedMod, owners] of moduleToPrs.entries()) {
    if (owners.length < 2) continue;
    const modName = scopedMod.includes(":") ? scopedMod.split(":", 2)[1] : scopedMod;
    for (const owner of owners) {
      const entry = byKey.get(owner.key);
      if (!entry) continue;
      const alert = ensureAlert(entry);
      alert.reasons.add("in_flight_module_collision");
      alert.overlapping_modules.add(modName);
      for (const peer of owners) {
        if (peer.number !== owner.number) alert.colliding_prs.add(peer.number);
      }
    }
  }

  const alerts: JsonObject[] = [...alertsByKey.values()]
    .sort((a, b) => a.repository.localeCompare(b.repository) || a.number - b.number)
    .map(rec => ({
      ...(rec.repository ? { repository: rec.repository } : {}),
      number: rec.number,
      headRefOid: rec.headRefOid,
      freeze_tag: ARCHITECTURE_FREEZE_TAG,
      additions: rec.additions,
      deletions: rec.deletions,
      del_add_ratio: rec.del_add_ratio,
      reasons: [...rec.reasons].sort(),
      overlapping_modules: [...rec.overlapping_modules].sort(),
      colliding_pr_numbers: [...rec.colliding_prs].sort((a, b) => a - b),
      recommended_action: "freeze_routine_review_nudge_and_escalate_for_architectural_convergence",
    }));

  return { alerts, frozenPrKeys: new Set(alertsByKey.keys()) };
}

function filterScopedRepositoryItems(
  rawItems: unknown[],
  filter: JsonObject | null,
  observedAtValue: unknown,
  frozenPrKeys: ReadonlySet<string> = new Set(),
): { items: JsonObject[]; observationIncomplete: boolean } {
  const hours = jsonObject(filter?.min_stalled_hours_by_verdict);
  const byVerdict = hours && new Map(Object.entries(hours).map(
    ([verdict, value]) => [verdict, stalledAgeThresholdMicros(Number(value))],
  ));
  const commonThreshold = typeof filter?.min_stalled_hours === "number"
    ? stalledAgeThresholdMicros(filter.min_stalled_hours) : null;
  const usesAge = byVerdict !== null || commonThreshold !== null;
  const observedAtMicros = usesAge && typeof observedAtValue === "string"
    ? parseTodoTimestampMicros(observedAtValue.trim()) : null;
  if (usesAge && observedAtMicros === null) {
    throw new EffectRuntimeRequestError("scoped monitor min_stalled_hours requires a valid observed_at timestamp");
  }
  const effectiveVerdicts = monitoredVerdicts(filter);
  const requiredApprovers = Array.isArray(filter?.required_approver_declarations)
    ? filter.required_approver_declarations.map(String)
    : null;
  const authorMode = typeof filter?.author_mode === "string" ? filter.author_mode : null;
  const authors = Array.isArray(filter?.authors) ? new Set(filter.authors.map(String)) : null;

  const matched: JsonObject[] = [];
  for (const rawItem of rawItems) {
    const item = jsonObject(rawItem);
    if (!item) continue;
    if (filter?.exclude_drafts === true && item.isDraft === true) continue;
    if (filter?.exclude_architecture_frozen === true && typeof item.number === "number") {
      const repoSlug = itemRepositorySlug(item);
      const itemKey = repoSlug ? `${repoSlug}#${item.number}` : `#${item.number}`;
      if (frozenPrKeys.has(itemKey)) continue;
    }
    if (authorMode !== null && authors !== null) {
      const login = prAuthorLogin(item);
      if (authorMode === "include" && (!login || !authors.has(login))) continue;
      if (authorMode === "exclude" && login && authors.has(login)) continue;
    }
    const reviewSummary = jsonObject(item.review_summary);
    if (hasIncompleteReviewCoverage(item, reviewSummary)) {
      return { items: [], observationIncomplete: true };
    }
    const exactReviewState = reviewSummary !== null
      ? activeExactHeadReviewMap(reviewSummary, parseItemHeadCommitTime(item))
      : null;
    const activeExactRequestChanges = exactReviewState !== null
      && (exactReviewState.hasConflict || hasActiveRequestChanges(exactReviewState.latestByActor));
    if (
      filter?.exclude_conflicting === true
      && (
        String(item.mergeable ?? "").toUpperCase() === "CONFLICTING"
        || reviewSummary?.has_review_conflict === true
        || exactReviewState?.hasConflict === true
      )
    ) {
      continue;
    }
    const verdict = activeExactRequestChanges ? "REQUEST_CHANGES" : reviewSummary?.effective_verdict;
    // A missing review observation cannot prove an unreviewed head.
    if (byVerdict && (typeof verdict !== "string" || !PR_SIGNAL_VERDICTS.has(verdict))) {
      return { items: [], observationIncomplete: true };
    }
    const selected = String(verdict ?? "NONE");
    if (effectiveVerdicts && !effectiveVerdicts.has(selected)) continue;
    if (requiredApprovers !== null && !hasMatchingApprovedReviewerDeclaration(item, requiredApprovers)) {
      continue;
    }
    const thresholdMicros = byVerdict?.get(selected) ?? commonThreshold;
    if (thresholdMicros !== null && observedAtMicros !== null) {
      const authorReplied = item.author_replied_after_request_changes === true
        || reviewSummary?.author_replied_after_request_changes === true;
      const hasExplicitStalledSince = Object.prototype.hasOwnProperty.call(item, "stalled_since")
        || (reviewSummary !== null && Object.prototype.hasOwnProperty.call(reviewSummary, "stalled_since"));
      const rawStalledSince = typeof item.stalled_since === "string"
        ? item.stalled_since
        : (typeof reviewSummary?.stalled_since === "string" ? reviewSummary.stalled_since : null);
      if (
        selected === "REQUEST_CHANGES" && rawStalledSince === null
        && (byVerdict !== null || (hasExplicitStalledSince && effectiveVerdicts?.size === 1))
      ) {
        continue;
      }
      // Fail closed when comment pagination did not reach the stalled anchor or a newer
      // author/maintainer reply, so evicted replies cannot drop awaiting_maintainer_reply.
      const commentsCoverageIncomplete = item.comments_coverage_incomplete === true
        || reviewSummary?.comments_coverage_incomplete === true;
      if (commentsCoverageIncomplete) {
        return { items: [], observationIncomplete: true };
      }
      const updatedAt = typeof item.updatedAt === "string" ? item.updatedAt : null;
      const basisIso = byVerdict && selected !== "REQUEST_CHANGES" ? updatedAt : rawStalledSince ?? updatedAt;
      const basisMicros = basisIso === null ? null : parseTodoTimestampMicros(basisIso.trim());
      if (byVerdict && basisMicros === null) return { items: [], observationIncomplete: true };
      const stalledAgeMicros = basisMicros === null ? null : observedAtMicros - basisMicros;
      const authorReplyBypass = authorReplied && authorMode === "exclude"
        && (byVerdict === null || selected === "REQUEST_CHANGES");
      const thresholdMet = stalledAgeMicros !== null && stalledAgeMicros >= thresholdMicros;
      if (!authorReplyBypass && !thresholdMet) {
        continue;
      }
      matched.push({
        ...item,
        stalled_threshold_met: thresholdMet,
        stalled_bucket: classifyStalledBucket(stalledAgeMicros ?? 0n, authorReplyBypass),
      });
    } else {
      matched.push(item);
    }
  }
  return { items: matched, observationIncomplete: false };
}

const PAGINATION_AND_DERIVED_ITEM_FIELDS = [
  "reviews_coverage_incomplete",
] as const;

const PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS = [
  "reviews_coverage_incomplete",
  "approval_sources",
] as const;

const DERIVED_EXACT_HEAD_REVIEW_FIELDS = [
  "author_association",
  "author_is_bot",
  "independent_review",
] as const;

const AGE_FILTER_ITEM_FIELDS = [
  "stalled_since",
  "author_replied_after_request_changes",
  "comments_coverage_incomplete",
  "stalled_threshold_met",
  "stalled_bucket",
] as const;

const AGE_FILTER_REVIEW_SUMMARY_FIELDS = [
  "latest_request_changes_review_id",
  "stalled_since",
  "author_replied_after_request_changes",
  "comments_coverage_incomplete",
] as const;

function omitKeys(obj: JsonObject, keysToOmit: readonly string[]): JsonObject {
  const omit = new Set(keysToOmit);
  return Object.fromEntries(Object.entries(obj).filter(([key]) => !omit.has(key)));
}

function projectReviewSummaryForMaterialHash(
  reviewSummary: JsonObject,
  keysToOmit: readonly string[],
): JsonObject {
  const projected = omitKeys(reviewSummary, keysToOmit);
  if (Array.isArray(projected.exact_head_reviews)) {
    projected.exact_head_reviews = projected.exact_head_reviews.map((entry) => {
      const review = jsonObject(entry);
      return review ? omitKeys(review, DERIVED_EXACT_HEAD_REVIEW_FIELDS) : entry;
    });
  }
  return projected;
}

function projectRepositoryItemForMaterialHash(rawItem: unknown, usesStalledAgeFilter: boolean): unknown {
  const item = jsonObject(rawItem);
  if (!item) return rawItem;
  const reviewSummary = jsonObject(item.review_summary);
  if (usesStalledAgeFilter) {
    const hasStalledSinceClock = typeof item.stalled_since === "string"
      || typeof reviewSummary?.stalled_since === "string";
    const omittedItemFields = hasStalledSinceClock
      ? ["comments_coverage_incomplete", "updatedAt", ...PAGINATION_AND_DERIVED_ITEM_FIELDS]
      : ["comments_coverage_incomplete", ...PAGINATION_AND_DERIVED_ITEM_FIELDS];
    const projectedItem = omitKeys(item, omittedItemFields);
    if (reviewSummary !== null) {
      projectedItem.review_summary = projectReviewSummaryForMaterialHash(reviewSummary, [
        "comments_coverage_incomplete",
        ...PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS,
      ]);
    }
    return projectedItem;
  }
  const projectedItem = omitKeys(item, [...AGE_FILTER_ITEM_FIELDS, ...PAGINATION_AND_DERIVED_ITEM_FIELDS]);
  if (reviewSummary !== null) {
    projectedItem.review_summary = projectReviewSummaryForMaterialHash(reviewSummary, [
      ...AGE_FILTER_REVIEW_SUMMARY_FIELDS,
      ...PAGINATION_AND_DERIVED_REVIEW_SUMMARY_FIELDS,
    ]);
  }
  return projectedItem;
}

/** Combine authorized local portfolio, inbox and optional repository signal
 * snapshots into one deterministic change gate for custom Steward monitors.
 * Unavailable external signal reads fail closed so transient provider errors
 * never overwrite the last verified hash or trigger spurious model wakeups. */
export function observeStewardSignalMonitor(params: JsonObject): JsonObject {
  const previousHash = typeof params.previous_hash === "string" && params.previous_hash
    ? params.previous_hash : null;
  const incompleteObservation: JsonObject = {
    result_hash: previousHash,
    material_change: false,
    observation_incomplete: true,
    own_monitor_bookkeeping_excluded: true,
  };
  const signalScope = normalizeStewardSignalMonitorScope(params.signal_scope);
  const repo = params.repository_snapshot == null ? null : requireJsonObject(params.repository_snapshot, "repository signal");
  if (repo !== null && (repo.status === "unavailable" || repo.truncated === true || !Array.isArray(repo.items))) {
    return incompleteObservation;
  }
  const portfolio = params.portfolio_observation == null ? null
    : requireJsonObject(params.portfolio_observation, "portfolio observation");
  const inboxItems = Array.isArray(params.inbox_items) ? params.inbox_items : [];
  const rawRepoItems = repo === null ? null : (Array.isArray(repo.items) ? repo.items : []);
  if (signalScope === null && rawRepoItems !== null) {
    for (const rawItem of rawRepoItems) {
      const item = jsonObject(rawItem);
      if (item && hasIncompleteReviewCoverage(item, jsonObject(item.review_summary))) {
        return incompleteObservation;
      }
    }
  }
  const prFilter = signalScope === null ? null : jsonObject(signalScope.pr_filter);
  const delegationFilter = signalScope === null ? null : jsonObject(signalScope.delegation_filter);
  const delegationSnapshot = params.delegation_snapshot == null ? null
    : requireJsonObject(params.delegation_snapshot, "delegation signal");
  const delegationEval = delegationFilter !== null
    ? evaluateDelegationObservation(
      delegationSnapshot,
      delegationFilter,
      params.observed_at ?? delegationSnapshot?.observed_at ?? repo?.observed_at,
    )
    : null;
  if (delegationEval?.observationIncomplete) {
    return incompleteObservation;
  }
  const usesStalledAgeFilter = prFilter?.min_stalled_hours !== undefined
    || prFilter?.min_stalled_hours_by_verdict !== undefined;
  const architectureFreeze = rawRepoItems !== null
    ? detectStewardPrArchitectureAlerts(rawRepoItems)
    : { alerts: [] as JsonObject[], frozenPrKeys: new Set<string>() };
  const scopedResult = signalScope !== null && rawRepoItems !== null
    ? filterScopedRepositoryItems(
      rawRepoItems,
      prFilter,
      params.observed_at ?? repo?.observed_at,
      architectureFreeze.frozenPrKeys,
    )
    : null;
  if (scopedResult?.observationIncomplete) {
    return incompleteObservation;
  }
  const multiRepo = isMultiRepositoryObservation(signalScope, repo, rawRepoItems);
  const scopedRepoItems = scopedResult === null
    ? null
    : (multiRepo ? [...scopedResult.items].sort(compareRepositoryItems) : scopedResult.items);
  const baseRepoItems = scopedRepoItems ?? (multiRepo && rawRepoItems !== null ? [...rawRepoItems].sort(compareRepositoryItems) : rawRepoItems);
  const hashedRepoItems = baseRepoItems === null
    ? null
    : baseRepoItems.map((item) => projectRepositoryItemForMaterialHash(item, usesStalledAgeFilter));
  const includePortfolio = signalScope === null ? true : signalScope.include_portfolio === true;
  const includeInbox = signalScope === null ? true : signalScope.include_inbox === true;
  const facts = signalScope === null
    ? {
      portfolio_hash: portfolio?.result_hash ?? null,
      inbox_items: inboxItems,
      repository_items: hashedRepoItems,
    }
    : {
      signal_scope: signalScope,
      portfolio_hash: includePortfolio ? (portfolio?.result_hash ?? null) : null,
      inbox_items: includeInbox ? inboxItems : [],
      repository_items: hashedRepoItems,
      ...(delegationEval !== null ? { delegation_buckets: delegationEval.hashedBuckets } : {}),
    };
  const clocks = new Set(["snapshot_id", "portfolio_snapshot_id", "collected_at",
    "collection_completed_at", "generated_at", "evaluated_at", "age_seconds", "observed_at"]);
  function canonical(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value)
      .filter(([key]) => !clocks.has(key)).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => [key, canonical(item)]));
    return value;
  }
  const effectiveVerdicts = monitoredVerdicts(prFilter);
  const approvalSourceBuckets = scopedRepoItems !== null && effectiveVerdicts?.has("APPROVE")
    ? buildApprovalSourceBuckets(scopedRepoItems, multiRepo)
    : null;
  const resultHash = "sha256:" + createHash("sha256").update(JSON.stringify(canonical(facts))).digest("hex");
  const pureDelegation =
    delegationEval !== null
    && !includePortfolio
    && !includeInbox
    && hashedRepoItems === null;
  // Healthy work and exhausted or owner-gated stalls update the cursor quietly.
  const materialChange = previousHash !== resultHash && (!pureDelegation
    || delegationEval.buckets.newly_concluded.length > 0
    || delegationEval.buckets.stalled_unacknowledged.some(row => row.auto_nudge_eligible)
    || delegationEval.buckets.stalled_in_flight.some(row => row.auto_nudge_eligible));
  return {
    result_hash: resultHash,
    material_change: materialChange,
    observation_incomplete: false,
    own_monitor_bookkeeping_excluded: true,
    ...(scopedRepoItems !== null ? { scoped_repository_items: scopedRepoItems } : {}),
    ...(architectureFreeze.alerts.length > 0 ? { architecture_freeze_alerts: architectureFreeze.alerts } : {}),
    ...(approvalSourceBuckets !== null ? { approval_source_buckets: approvalSourceBuckets } : {}),
    ...(delegationEval !== null ? {
      delegation_buckets: delegationEval.buckets,
      delegation_summary: delegationEval.summary,
    } : {}),
  };
}

/** The local Agent watches its native work, never the private steward portfolio.
 * Complete canonical Todo rows are supplied by the existing native reader.
 * Other watches' clocks/receipts cannot manufacture a work transition. */
