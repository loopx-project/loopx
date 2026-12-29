/**
 * Domain-neutral per-turn & replan hygiene triage owner for `blocked` and `deferred` Todos.
 *
 * Prevents long-horizon multi-agent backlogs from silently accumulating:
 * - Unconditioned `blocked` Todos (missing `resume_condition`, unclaimed/empty-reason zombies, or stale > threshold)
 * - Overdue `resume_ready=true` `deferred` Todos (both current-agent wakeable and orphaned other-agent stalls)
 * - Deadlocked, dangling, already-completed, or cyclic `todo_done:` dependency chains
 * - Unconditioned `deferred` Todos that can never wake automatically
 *
 * Counts always reflect the full evaluated source even when `findings` is bounded by `max_findings`.
 * Pure read-only triage: never mutates state or grants write/lease/merge authority.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";

export const TODO_BACKLOG_HYGIENE_SCHEMA_VERSION =
  "todo_backlog_hygiene_v0" as const;

export const TODO_BACKLOG_HYGIENE_FINDING_CODES = [
  "current_agent_overdue_ready_deferred",
  "orphaned_other_agent_ready_deferred",
  "stale_unsatisfied_done_dependency",
  "dependency_cycle_deferred",
  "dangling_dependency_deferred",
  "blocked_dependency_chain_deferred",
  "unconditioned_deferred",
  "unclaimed_unexplained_blocked",
  "stale_unconditioned_blocked",
  "active_unconditioned_blocked",
] as const;
export type TodoBacklogHygieneFindingCode =
  (typeof TODO_BACKLOG_HYGIENE_FINDING_CODES)[number];

export const TODO_BACKLOG_HYGIENE_SEVERITIES = [
  "high",
  "medium",
  "low",
] as const;
export type TodoBacklogHygieneSeverity =
  (typeof TODO_BACKLOG_HYGIENE_SEVERITIES)[number];

export const TODO_BACKLOG_HYGIENE_ACTIONS = [
  "wake_or_reopen_now",
  "reclaim_or_escalate_owner",
  "reopen_completed_dependency",
  "repair_dependency_chain",
  "attach_resume_condition_or_close",
  "triage_zombie_blocked",
] as const;
export type TodoBacklogHygieneAction =
  (typeof TODO_BACKLOG_HYGIENE_ACTIONS)[number];

export interface TodoBacklogHygieneOptions {
  readonly observed_at: string;
  readonly agent_id?: string | null;
  readonly stale_blocked_threshold_hours?: number;
  readonly orphaned_ready_threshold_hours?: number;
  readonly max_findings?: number;
}

export interface TodoBacklogHygieneInput {
  readonly todos: readonly unknown[];
  readonly options: TodoBacklogHygieneOptions;
}

export interface TodoBacklogHygieneFinding {
  readonly todo_id: string;
  readonly status: "blocked" | "deferred";
  readonly claimed_by: string | null;
  readonly priority: string | null;
  readonly finding_code: TodoBacklogHygieneFindingCode;
  readonly severity: TodoBacklogHygieneSeverity;
  readonly recommended_action: TodoBacklogHygieneAction;
  readonly age_hours: number | null;
  readonly overdue_hours: number | null;
  readonly target_todo_id: string | null;
  readonly detail: string;
}

export interface TodoBacklogOwnerSummary {
  readonly owner: string;
  readonly blocked_findings: number;
  readonly deferred_findings: number;
  readonly high_severity_findings: number;
}

export interface TodoBacklogHygieneTotals {
  readonly total_scanned: number;
  readonly blocked_count: number;
  readonly deferred_count: number;
  readonly healthy_waiting_count: number;
  readonly actionable_hygiene_count: number;
  readonly high_severity_count: number;
  readonly requires_replan_triage: boolean;
}

export interface TodoBacklogHygieneReport {
  readonly schema_version: typeof TODO_BACKLOG_HYGIENE_SCHEMA_VERSION;
  readonly observed_at: string;
  readonly agent_id: string | null;
  readonly thresholds: {
    readonly stale_blocked_threshold_hours: number;
    readonly orphaned_ready_threshold_hours: number;
    readonly max_findings: number;
  };
  readonly totals: TodoBacklogHygieneTotals;
  readonly counts_by_finding: Readonly<Record<TodoBacklogHygieneFindingCode, number>>;
  readonly current_agent_overdue_ready_deferred_todo_ids: readonly string[];
  readonly owner_breakdown: readonly TodoBacklogOwnerSummary[];
  readonly findings: readonly TodoBacklogHygieneFinding[];
  readonly truncated_finding_count: number;
  readonly summary_digest: string;
}

export interface TodoBacklogHygieneTriageHint {
  readonly requires_replan_triage: boolean;
  readonly already_triaged: boolean;
  readonly triage_recommended: boolean;
  readonly suppressed_by_digest: boolean;
  readonly summary_digest: string;
  readonly high_severity_count: number;
  readonly actionable_hygiene_count: number;
  readonly top_finding_codes: readonly TodoBacklogHygieneFindingCode[];
  readonly recommended_action: string | null;
}

export interface TodoBacklogHygieneProjection extends TodoBacklogHygieneReport {
  readonly replan_triage_hint: TodoBacklogHygieneTriageHint;
}

export interface TodoBacklogHygieneTriageInput extends TodoBacklogHygieneInput {
  readonly prior_triaged_digests?: readonly string[] | null;
}

interface NormalizedTodoRow {
  readonly todo_id: string;
  readonly status: string;
  readonly claimed_by: string | null;
  readonly priority: string | null;
  readonly reason: string;
  readonly resume_when: string | null;
  readonly resume_ready: boolean | null;
  readonly resume_kind: string | null;
  readonly scheduled_for: string | null;
  readonly target_todo_id: string | null;
  readonly updated_at: string | null;
  readonly created_at: string | null;
}

const DEFAULT_STALE_BLOCKED_HOURS = 72;
const DEFAULT_ORPHANED_READY_HOURS = 24;
const DEFAULT_MAX_FINDINGS = 64;
const MICROS_PER_HOUR = 3_600_000_000;
const SEVERITY_RANK: Readonly<Record<TodoBacklogHygieneSeverity, number>> = {
  high: 0,
  medium: 1,
  low: 2,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  return `{${keys
    .filter((key) => record[key] !== undefined)
    .map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`)
    .join(",")}}`;
}

function sha256Hex(text: string): string {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex");
}

function compareNullableStrings(left: string | null, right: string | null): number {
  if (left === right) return 0;
  if (left === null) return -1;
  if (right === null) return 1;
  return left < right ? -1 : 1;
}

function optionalTrimmedString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function roundHours(microsDelta: bigint): number {
  const hours = Number(microsDelta) / MICROS_PER_HOUR;
  if (!Number.isFinite(hours)) return 0;
  return Math.round(Math.max(0, hours) * 10) / 10;
}

function extractTargetTodoId(
  resumeCondition: Record<string, unknown> | null,
  resumeWhen: string | null,
): string | null {
  if (resumeCondition) {
    const candidate =
      optionalTrimmedString(resumeCondition.target_todo_id) ??
      optionalTrimmedString(resumeCondition.target);
    if (candidate && /^todo_[a-z0-9_-]{3,64}$/i.test(candidate)) {
      return candidate.toLowerCase();
    }
  }
  if (resumeWhen && resumeWhen.toLowerCase().startsWith("todo_done:")) {
    const rest = resumeWhen.slice("todo_done:".length).trim();
    if (/^todo_[a-z0-9_-]{3,64}$/i.test(rest)) {
      return rest.toLowerCase();
    }
  }
  return null;
}

function extractScheduledFor(
  resumeCondition: Record<string, unknown> | null,
  resumeWhen: string | null,
): string | null {
  if (resumeCondition) {
    const scheduled = optionalTrimmedString(resumeCondition.scheduled_for);
    if (scheduled) return scheduled;
  }
  if (resumeWhen && resumeWhen.toLowerCase().startsWith("resume_at:")) {
    const rest = resumeWhen.slice("resume_at:".length).trim();
    return rest || null;
  }
  return null;
}

function extractResumeKind(
  resumeCondition: Record<string, unknown> | null,
  resumeWhen: string | null,
): string | null {
  if (resumeCondition) {
    const kind = optionalTrimmedString(resumeCondition.kind);
    if (kind) return kind.toLowerCase();
  }
  if (resumeWhen) {
    const colon = resumeWhen.indexOf(":");
    if (colon > 0) {
      return resumeWhen.slice(0, colon).trim().toLowerCase();
    }
  }
  return null;
}

function normalizeTodoRow(raw: unknown, fallbackIndex: number): NormalizedTodoRow | null {
  if (!isRecord(raw)) return null;
  const todoId =
    optionalTrimmedString(raw.todo_id)?.toLowerCase() ??
    `todo_unknown_${String(fallbackIndex)}`;
  // The canonical read projection sets done=true for both deferred and done.
  // Use that legacy checkbox only when there is no recognized status.
  const declaredStatus = optionalTrimmedString(raw.status)?.toLowerCase() ?? "";
  const status = ["open", "blocked", "deferred", "done"].includes(declaredStatus)
    ? declaredStatus : raw.done === true ? "done" : "open";
  const claimedBy = optionalTrimmedString(raw.claimed_by);
  const priority = optionalTrimmedString(raw.priority);
  const reason = optionalTrimmedString(raw.reason) ?? "";
  const resumeWhen = optionalTrimmedString(raw.resume_when);
  const resumeReady =
    typeof raw.resume_ready === "boolean" ? raw.resume_ready : null;
  const rc = isRecord(raw.resume_condition) ? raw.resume_condition : null;
  const resumeKind = extractResumeKind(rc, resumeWhen);
  const scheduledFor = extractScheduledFor(rc, resumeWhen);
  const targetTodoId = extractTargetTodoId(rc, resumeWhen);
  const updatedAt = optionalTrimmedString(raw.updated_at);
  const createdAt = optionalTrimmedString(raw.created_at);
  return {
    todo_id: todoId,
    status,
    claimed_by: claimedBy,
    priority,
    reason,
    resume_when: resumeWhen,
    resume_ready: resumeReady,
    resume_kind: resumeKind,
    scheduled_for: scheduledFor,
    target_todo_id: targetTodoId,
    updated_at: updatedAt,
    created_at: createdAt,
  };
}

function detectTodoDoneCycle(
  startId: string,
  byId: ReadonlyMap<string, NormalizedTodoRow>,
): boolean {
  const visited = new Set<string>([startId]);
  let current = byId.get(startId)?.target_todo_id ?? null;
  let hops = 0;
  while (current && hops < 64) {
    if (visited.has(current)) return true;
    visited.add(current);
    const nextRow = byId.get(current);
    if (!nextRow || nextRow.resume_kind !== "todo_done") return false;
    current = nextRow.target_todo_id;
    hops += 1;
  }
  return false;
}

function hasBlockedDependencyAncestor(
  startTargetId: string,
  byId: ReadonlyMap<string, NormalizedTodoRow>,
): string | null {
  const visited = new Set<string>();
  let current: string | null = startTargetId;
  let hops = 0;
  while (current && hops < 32 && !visited.has(current)) {
    visited.add(current);
    const row = byId.get(current);
    if (!row) return null;
    if (row.status === "blocked" && row.resume_kind === null) {
      return row.todo_id;
    }
    if (row.status === "deferred" && row.resume_kind === "todo_done") {
      current = row.target_todo_id;
      hops += 1;
      continue;
    }
    return null;
  }
  return null;
}

function positiveBound(value: unknown, fallback: number, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, Math.floor(value)));
}

export function triageTodoBacklogHygiene(
  input: TodoBacklogHygieneInput,
  includeFinding?: (finding: TodoBacklogHygieneFinding) => boolean,
  onReviewDigest?: (digest: string) => void,
): TodoBacklogHygieneReport {
  const observedAtRaw = optionalTrimmedString(input.options?.observed_at);
  const observedMicros = observedAtRaw ? parseTodoTimestampMicros(observedAtRaw) : null;
  if (!observedAtRaw || observedMicros === null) {
    throw new Error("options.observed_at must be a valid ISO-8601 timestamp");
  }

  const agentId = optionalTrimmedString(input.options?.agent_id);
  const staleBlockedHours = positiveBound(
    input.options?.stale_blocked_threshold_hours,
    DEFAULT_STALE_BLOCKED_HOURS,
    1,
    24 * 365,
  );
  const orphanedReadyHours = positiveBound(
    input.options?.orphaned_ready_threshold_hours,
    DEFAULT_ORPHANED_READY_HOURS,
    1,
    24 * 365,
  );
  const maxFindings = positiveBound(
    input.options?.max_findings,
    DEFAULT_MAX_FINDINGS,
    1,
    512,
  );

  const normalized: NormalizedTodoRow[] = [];
  const byId = new Map<string, NormalizedTodoRow>();
  const rawList = Array.isArray(input.todos) ? input.todos : [];
  for (let index = 0; index < rawList.length; index += 1) {
    const row = normalizeTodoRow(rawList[index], index);
    if (!row) continue;
    normalized.push(row);
    byId.set(row.todo_id, row);
  }

  const countsByFinding: Record<TodoBacklogHygieneFindingCode, number> = {
    current_agent_overdue_ready_deferred: 0,
    orphaned_other_agent_ready_deferred: 0,
    stale_unsatisfied_done_dependency: 0,
    dependency_cycle_deferred: 0,
    dangling_dependency_deferred: 0,
    blocked_dependency_chain_deferred: 0,
    unconditioned_deferred: 0,
    unclaimed_unexplained_blocked: 0,
    stale_unconditioned_blocked: 0,
    active_unconditioned_blocked: 0,
  };

  const ownerMap = new Map<
    string,
    { blocked: number; deferred: number; high: number }
  >();
  const recordOwner = (
    owner: string | null,
    status: "blocked" | "deferred",
    severity: TodoBacklogHygieneSeverity,
  ): void => {
    const key = owner ?? "unclaimed";
    const entry = ownerMap.get(key) ?? { blocked: 0, deferred: 0, high: 0 };
    if (status === "blocked") entry.blocked += 1;
    else entry.deferred += 1;
    if (severity === "high") entry.high += 1;
    ownerMap.set(key, entry);
  };

  let blockedCount = 0;
  let deferredCount = 0;
  let healthyWaitingCount = 0;
  const allFindings: TodoBacklogHygieneFinding[] = [];

  const addFinding = (finding: TodoBacklogHygieneFinding): void => {
    if (includeFinding && !includeFinding(finding)) return;
    allFindings.push(finding);
    countsByFinding[finding.finding_code] += 1;
    recordOwner(finding.claimed_by, finding.status, finding.severity);
  };

  for (const row of normalized) {
    const refTimestamp = row.updated_at ?? row.created_at;
    const refMicros = refTimestamp ? parseTodoTimestampMicros(refTimestamp) : null;
    const ageHours =
      refMicros !== null && observedMicros >= refMicros
        ? roundHours(observedMicros - refMicros)
        : null;

    if (row.status === "blocked") {
      blockedCount += 1;
      const hasResumeCondition = row.resume_kind !== null || row.resume_when !== null;
      if (hasResumeCondition) {
        // Explicit resume_at / structured wait condition exists on blocked Todo.
        const scheduledMicros = row.scheduled_for
          ? parseTodoTimestampMicros(row.scheduled_for)
          : null;
        if (scheduledMicros !== null && scheduledMicros <= observedMicros) {
          const overdueHours = roundHours(observedMicros - scheduledMicros);
          addFinding({
            todo_id: row.todo_id,
            status: "blocked",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "stale_unconditioned_blocked",
            severity: "high",
            recommended_action: "attach_resume_condition_or_close",
            age_hours: ageHours,
            overdue_hours: overdueHours,
            target_todo_id: row.target_todo_id,
            detail: `blocked todo deadline elapsed (${String(overdueHours)}h overdue) without transition`,
          });
        } else {
          healthyWaitingCount += 1;
        }
        continue;
      }

      if (!row.claimed_by && !row.reason) {
        addFinding({
          todo_id: row.todo_id,
          status: "blocked",
          claimed_by: null,
          priority: row.priority,
          finding_code: "unclaimed_unexplained_blocked",
          severity: "high",
          recommended_action: "triage_zombie_blocked",
          age_hours: ageHours,
          overdue_hours: null,
          target_todo_id: null,
          detail: "unclaimed blocked todo has neither reason nor resume_condition",
        });
      } else if (ageHours !== null && ageHours >= staleBlockedHours) {
        addFinding({
          todo_id: row.todo_id,
          status: "blocked",
          claimed_by: row.claimed_by,
          priority: row.priority,
          finding_code: "stale_unconditioned_blocked",
          severity: "high",
          recommended_action: "attach_resume_condition_or_close",
          age_hours: ageHours,
          overdue_hours: null,
          target_todo_id: null,
          detail: `blocked todo without resume_condition is stale (${String(ageHours)}h >= ${String(staleBlockedHours)}h)`,
        });
      } else {
        addFinding({
          todo_id: row.todo_id,
          status: "blocked",
          claimed_by: row.claimed_by,
          priority: row.priority,
          finding_code: "active_unconditioned_blocked",
          severity: "low",
          recommended_action: "attach_resume_condition_or_close",
          age_hours: ageHours,
          overdue_hours: null,
          target_todo_id: null,
          detail: "blocked todo lacks a structured resume_condition for automatic re-evaluation",
        });
      }
      continue;
    }

    if (row.status === "deferred") {
      deferredCount += 1;
      const hasCondition = row.resume_kind !== null || row.resume_when !== null;
      if (!hasCondition) {
        addFinding({
          todo_id: row.todo_id,
          status: "deferred",
          claimed_by: row.claimed_by,
          priority: row.priority,
          finding_code: "unconditioned_deferred",
          severity: "high",
          recommended_action: "attach_resume_condition_or_close",
          age_hours: ageHours,
          overdue_hours: null,
          target_todo_id: null,
          detail: "deferred todo lacks resume_when/resume_condition and cannot wake automatically",
        });
        continue;
      }

      const scheduledMicros = row.scheduled_for
        ? parseTodoTimestampMicros(row.scheduled_for)
        : null;
      const clockDue =
        row.resume_kind === "resume_at" &&
        scheduledMicros !== null &&
        scheduledMicros <= observedMicros;
      const isReady = row.resume_ready === true || clockDue;

      if (isReady) {
        const overdueBase = scheduledMicros ?? refMicros;
        const overdueHours =
          overdueBase !== null && observedMicros >= overdueBase
            ? roundHours(observedMicros - overdueBase)
            : 0;
        const ownedBySelfOrUnclaimed =
          !row.claimed_by || (agentId !== null && row.claimed_by === agentId);
        if (ownedBySelfOrUnclaimed) {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "current_agent_overdue_ready_deferred",
            severity: "high",
            recommended_action: "wake_or_reopen_now",
            age_hours: ageHours,
            overdue_hours: overdueHours,
            target_todo_id: row.target_todo_id,
            detail: `ready deferred todo awaits wake/reopen (${String(overdueHours)}h since ready)`,
          });
        } else if (overdueHours >= orphanedReadyHours) {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "orphaned_other_agent_ready_deferred",
            severity: "high",
            recommended_action: "reclaim_or_escalate_owner",
            age_hours: ageHours,
            overdue_hours: overdueHours,
            target_todo_id: row.target_todo_id,
            detail: `other-agent ready deferred todo overdue (${String(overdueHours)}h >= ${String(orphanedReadyHours)}h)`,
          });
        } else {
          healthyWaitingCount += 1;
        }
        continue;
      }

      if (row.resume_kind === "todo_done") {
        if (!row.target_todo_id || !byId.has(row.target_todo_id)) {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "dangling_dependency_deferred",
            severity: "high",
            recommended_action: "repair_dependency_chain",
            age_hours: ageHours,
            overdue_hours: null,
            target_todo_id: row.target_todo_id,
            detail: "deferred todo_done target is missing from the evaluated goal backlog",
          });
          continue;
        }
        if (detectTodoDoneCycle(row.todo_id, byId)) {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "dependency_cycle_deferred",
            severity: "high",
            recommended_action: "repair_dependency_chain",
            age_hours: ageHours,
            overdue_hours: null,
            target_todo_id: row.target_todo_id,
            detail: "deferred todo_done dependency graph contains a cycle",
          });
          continue;
        }
        const target = byId.get(row.target_todo_id)!;
        if (target.status === "done") {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "stale_unsatisfied_done_dependency",
            severity: "high",
            recommended_action: "reopen_completed_dependency",
            age_hours: ageHours,
            overdue_hours: null,
            target_todo_id: target.todo_id,
            detail: `dependency ${target.todo_id} is already done while dependent remains deferred`,
          });
          continue;
        }
        const blockedAncestor = hasBlockedDependencyAncestor(target.todo_id, byId);
        if (blockedAncestor) {
          addFinding({
            todo_id: row.todo_id,
            status: "deferred",
            claimed_by: row.claimed_by,
            priority: row.priority,
            finding_code: "blocked_dependency_chain_deferred",
            severity: "medium",
            recommended_action: "repair_dependency_chain",
            age_hours: ageHours,
            overdue_hours: null,
            target_todo_id: blockedAncestor,
            detail: `dependency chain leads to unconditioned blocked todo ${blockedAncestor}`,
          });
          continue;
        }
      }

      healthyWaitingCount += 1;
    }
  }

  allFindings.sort((left, right) => {
    const sevDiff = SEVERITY_RANK[left.severity] - SEVERITY_RANK[right.severity];
    if (sevDiff !== 0) return sevDiff;
    const overdueDiff = (right.overdue_hours ?? -1) - (left.overdue_hours ?? -1);
    if (overdueDiff !== 0) return overdueDiff;
    const ageDiff = (right.age_hours ?? -1) - (left.age_hours ?? -1);
    if (ageDiff !== 0) return ageDiff;
    return left.todo_id.localeCompare(right.todo_id);
  });

  const currentAgentOverdueReadyDeferredTodoIds = [
    ...new Set(
      allFindings
        .filter((finding) => finding.finding_code === "current_agent_overdue_ready_deferred")
        .map((finding) => finding.todo_id),
    ),
  ].sort((left, right) => compareNullableStrings(left, right));

  const boundedFindings = allFindings.slice(0, maxFindings);
  const truncatedFindingCount = Math.max(0, allFindings.length - boundedFindings.length);
  const highSeverityCount = allFindings.filter((f) => f.severity === "high").length;

  const ownerBreakdown: TodoBacklogOwnerSummary[] = [...ownerMap.entries()]
    .map(([owner, counts]) => ({
      owner,
      blocked_findings: counts.blocked,
      deferred_findings: counts.deferred,
      high_severity_findings: counts.high,
    }))
    .sort(
      (a, b) =>
        b.high_severity_findings - a.high_severity_findings ||
        b.blocked_findings + b.deferred_findings - (a.blocked_findings + a.deferred_findings) ||
        compareNullableStrings(a.owner, b.owner),
    );

  const reportBody = {
    schema_version: TODO_BACKLOG_HYGIENE_SCHEMA_VERSION,
    observed_at: observedAtRaw,
    agent_id: agentId,
    thresholds: {
      stale_blocked_threshold_hours: staleBlockedHours,
      orphaned_ready_threshold_hours: orphanedReadyHours,
      max_findings: maxFindings,
    },
    totals: {
      total_scanned: normalized.length,
      blocked_count: blockedCount,
      deferred_count: deferredCount,
      healthy_waiting_count: healthyWaitingCount,
      actionable_hygiene_count: allFindings.length,
      high_severity_count: highSeverityCount,
      requires_replan_triage: highSeverityCount > 0,
    },
    counts_by_finding: countsByFinding,
    current_agent_overdue_ready_deferred_todo_ids: currentAgentOverdueReadyDeferredTodoIds,
    owner_breakdown: ownerBreakdown,
    findings: boundedFindings,
    truncated_finding_count: truncatedFindingCount,
  };

  // Content-addressed anti-spin digest: hash the full canonical structural backlog
  // state across ALL findings (excluding wall-clock `observed_at`, elapsed hour
  // counters, display-window truncation `max_findings`/`truncated_finding_count`,
  // and presentation sort order) so an unchanged backlog yields the exact same
  // `summary_digest` across ticks and display windows while any status, owner,
  // dependency, severity, or threshold-crossing transition — including items
  // outside `max_findings` — immediately produces a new digest.
  const canonicalDigestFindings = allFindings
    .map((finding) => ({
      todo_id: finding.todo_id,
      status: finding.status,
      claimed_by: finding.claimed_by,
      priority: finding.priority,
      finding_code: finding.finding_code,
      severity: finding.severity,
      recommended_action: finding.recommended_action,
      target_todo_id: finding.target_todo_id,
    }))
    .sort(
      (left, right) =>
        compareNullableStrings(left.todo_id, right.todo_id) ||
        compareNullableStrings(left.finding_code, right.finding_code) ||
        compareNullableStrings(left.severity, right.severity) ||
        compareNullableStrings(left.status, right.status) ||
        compareNullableStrings(left.claimed_by, right.claimed_by) ||
        compareNullableStrings(left.priority, right.priority) ||
        compareNullableStrings(left.recommended_action, right.recommended_action) ||
        compareNullableStrings(left.target_todo_id, right.target_todo_id),
    );

  const digestBasis = {
    schema_version: TODO_BACKLOG_HYGIENE_SCHEMA_VERSION,
    agent_id: agentId,
    thresholds: {
      stale_blocked_threshold_hours: staleBlockedHours,
      orphaned_ready_threshold_hours: orphanedReadyHours,
    },
    totals: reportBody.totals,
    counts_by_finding: countsByFinding,
    owner_breakdown: ownerBreakdown,
    findings: canonicalDigestFindings,
  };

  if (onReviewDigest) {
    // A healthy wait can change queue totals during another Agent's review.
    // Bind the review to every finding before pagination and keep the full
    // report (including totals) for exact triage acknowledgements.
    const {totals: _totals, ...reviewBasis} = digestBasis;
    onReviewDigest(sha256Hex(canonicalJson(reviewBasis)));
  }
  return {
    ...reportBody,
    summary_digest: sha256Hex(canonicalJson(digestBasis)),
  };
}

export const UNCONDITIONED_BLOCKED_BACKLOG = "unconditioned_blocked_backlog";
const BLOCKED_REVIEW_BATCH_SIZE = 5;
const BLOCKED_REVIEW_REVISION_PREFIX = "blocked.";

/** An opaque bounded set of Todo revisions, in canonical order. The same
 * value binds the candidate batch, guard receipt and accepted checkpoint. */
export function readBlockedReviewRevision(value: unknown): string[] | null {
  if (typeof value !== "string" || !value.startsWith(BLOCKED_REVIEW_REVISION_PREFIX)) return null;
  const revisions = value.slice(BLOCKED_REVIEW_REVISION_PREFIX.length).split(".");
  return revisions.length <= BLOCKED_REVIEW_BATCH_SIZE &&
    revisions.every((revision, index) => /^[a-f0-9]{24}$/.test(revision) &&
      (index === 0 || revisions[index - 1] < revision)) ? revisions : null;
}

/** Read-only evidence for an admitted Agent review, before the display cap. */
export function projectUnconditionedBlockedReview(
  todos: readonly unknown[], agent: string, observedAt: string,
  acknowledged: ReadonlySet<string>, admittedRevision?: string,
) {
  const candidates = new Map<string, Record<string, unknown>>();
  for (const raw of todos) {
    if (!isRecord(raw) || raw.role !== "agent" || raw.task_class !== "advancement_task" ||
        raw.status !== "blocked" || (raw.archive_state != null && raw.archive_state !== "active") ||
        raw.resume_when != null || raw.resume_condition != null ||
        (raw.claimed_by != null && raw.claimed_by !== agent) ||
        (Array.isArray(raw.excluded_agents) && raw.excluded_agents.includes(agent))) continue;
    const todoId = optionalTrimmedString(raw.todo_id);
    if (todoId) candidates.set(todoId.toLowerCase(), raw);
  }
  if (!candidates.size) return null;

  const admitted = admittedRevision === undefined ? null : readBlockedReviewRevision(admittedRevision);
  if (admittedRevision !== undefined && admitted === null) return null;
  const revisions = new Map<string, string>();
  const report = triageTodoBacklogHygiene(
    {todos, options: {agent_id: agent, observed_at: observedAt, max_findings: BLOCKED_REVIEW_BATCH_SIZE}},
    finding => {
      const source = candidates.get(finding.todo_id);
      if (!source || finding.severity !== "high") return false;
      const revision = sha256Hex(canonicalJson({
        todo_id: finding.todo_id, finding_code: finding.finding_code,
        claimed_by: finding.claimed_by, priority: finding.priority,
        updated_at: source.updated_at ?? source.created_at ?? null,
        reason: source.reason ?? null,
      })).slice(0, 24);
      revisions.set(finding.todo_id, revision);
      return admitted ? admitted.includes(revision) : !acknowledged.has(revision);
    },
  );
  if (!report.findings.length) return null;
  const frontierRevision = BLOCKED_REVIEW_REVISION_PREFIX +
    report.findings.map(finding => revisions.get(finding.todo_id)!).sort().join(".");
  if (admittedRevision !== undefined && frontierRevision !== admittedRevision) return null;
  return {
    observed_at: report.observed_at,
    frontier_revision: frontierRevision,
    findings: report.findings,
    truncated_finding_count: report.truncated_finding_count,
    guidance: "Review current Todo and authority before changing lifecycle. This evidence does not reopen, transfer, or archive work.",
  };
}

const TRIAGE_DIGEST_PREFIXES = [
  "backlog-hygiene:",
  "todo-backlog-hygiene:",
] as const;

function normalizeDigestToken(value: unknown): string | null {
  if (typeof value !== "string") return null;
  let candidate = value.trim().toLowerCase();
  for (const prefix of TRIAGE_DIGEST_PREFIXES) {
    if (candidate.startsWith(prefix)) {
      candidate = candidate.slice(prefix.length).trim();
      break;
    }
  }
  return BARE_SHA256_PATTERN.test(candidate) ? candidate : null;
}

function collectDigestsFromAckPayload(
  ack: Record<string, unknown>,
  out: Set<string>,
): void {
  const delta = ack.semantic_delta as Record<string, unknown>;
  for (const raw of [
    ack.todo_backlog_hygiene_digest,
    ack.backlog_hygiene_summary_digest,
    delta.todo_backlog_hygiene_digest,
    delta.backlog_hygiene_summary_digest,
  ]) {
    const digest = normalizeDigestToken(raw);
    if (digest) out.add(digest);
  }
  if (Array.isArray(delta.trigger_checkpoints)) {
    for (const checkpoint of delta.trigger_checkpoints) {
      if (!isRecord(checkpoint)) continue;
      for (const raw of [
        checkpoint.todo_backlog_hygiene_digest,
        checkpoint.backlog_hygiene_summary_digest,
        checkpoint.kind === "todo_backlog_hygiene" ? checkpoint.summary_digest : null,
      ]) {
        const digest = normalizeDigestToken(raw);
        if (digest) out.add(digest);
      }
    }
  }
}

/**
 * Extract already-triaged `todo_backlog_hygiene_v0` summary digests from
 * accepted replan ACKs or evidence-linked Vision paths for anti-spin checks.
 */
export function extractTriagedBacklogHygieneDigests(
  rows: readonly unknown[],
  agentId: string | null = null,
): string[] {
  const agent = optionalTrimmedString(agentId)?.toLowerCase();
  const digests = new Set<string>();
  for (const raw of rows) {
    if (!isRecord(raw)) continue;
    const directAck = isRecord(raw.autonomous_replan_ack)
      ? raw.autonomous_replan_ack
      : null;
    const sourceFacts = isRecord(raw._source_facts) ? raw._source_facts : null;
    const sourceAck =
      sourceFacts && isRecord(sourceFacts.autonomous_replan_ack)
        ? sourceFacts.autonomous_replan_ack
        : null;
    const ack = directAck ?? sourceAck ?? (raw.schema_version === "autonomous_replan_ack_v0" ? raw : null);
    if (!ack || ack.recorded !== true || !isRecord(ack.semantic_delta) || ack.semantic_delta.accepted !== true) continue;
    if (agent && [raw.agent_id, ack.agent_id].some(value => {
      const owner = optionalTrimmedString(value)?.toLowerCase();
      return owner != null && owner !== agent;
    })) continue;
    collectDigestsFromAckPayload(ack, digests);
    const vision = isRecord(raw.agent_vision)
      ? raw.agent_vision
      : sourceFacts && isRecord(sourceFacts.agent_vision)
        ? sourceFacts.agent_vision
        : null;
    const pathDelta = vision && isRecord(vision.path_delta) ? vision.path_delta : null;
    if (pathDelta && Array.isArray(pathDelta.evidence_refs)) {
      for (const ref of pathDelta.evidence_refs) {
        if (typeof ref !== "string") continue;
        const trimmed = ref.trim().toLowerCase();
        if (TRIAGE_DIGEST_PREFIXES.some((prefix) => trimmed.startsWith(prefix))) {
          const digest = normalizeDigestToken(trimmed);
          if (digest) digests.add(digest);
        }
      }
    }
  }
  return [...digests].sort();
}

/**
 * Pure read-only in-process triage projection with `summary_digest` anti-spin.
 *
 * - Healthy or low/medium-only queues always keep `requires_replan_triage=false`
 *   and `replan_triage_hint.triage_recommended=false`.
 * - High-severity backlogs surface `replan_triage_hint.triage_recommended=true`
 *   unless their exact `summary_digest` is already present in `prior_triaged_digests`,
 *   in which case `suppressed_by_digest=true` prevents infinite replan spin loops.
 */
export function projectTodoBacklogHygieneTriage(
  input: TodoBacklogHygieneTriageInput,
  onReviewDigest?: (digest: string) => void,
): TodoBacklogHygieneProjection {
  const report = triageTodoBacklogHygiene({
    todos: input.todos,
    options: input.options,
  }, undefined, onReviewDigest);
  const priorDigests = new Set<string>();
  if (Array.isArray(input.prior_triaged_digests)) {
    for (const raw of input.prior_triaged_digests) {
      const digest = normalizeDigestToken(raw);
      if (digest) priorDigests.add(digest);
    }
  }
  const requiresReplanTriage = report.totals.requires_replan_triage;
  const alreadyTriaged =
    requiresReplanTriage && priorDigests.has(report.summary_digest);
  const triageRecommended = requiresReplanTriage && !alreadyTriaged;
  const topFindingCodes: TodoBacklogHygieneFindingCode[] = [];
  for (const finding of report.findings) {
    if (!topFindingCodes.includes(finding.finding_code)) {
      topFindingCodes.push(finding.finding_code);
      if (topFindingCodes.length >= 5) break;
    }
  }
  const recommendedAction = triageRecommended
    ? "Triage high-severity blocked/deferred Todo backlog findings during replanning (reopen completed dependencies, wake overdue ready deferred items, repair dependency cycles/dangling links, or attach resume conditions/close zombie blocked items) without silently mutating other agents' leases."
    : alreadyTriaged
      ? "Current high-severity Todo backlog hygiene summary_digest was already triaged in an accepted replan; suppress repeated replan spin until the backlog state or findings change."
      : null;

  return {
    ...report,
    replan_triage_hint: {
      requires_replan_triage: requiresReplanTriage,
      already_triaged: alreadyTriaged,
      triage_recommended: triageRecommended,
      suppressed_by_digest: alreadyTriaged,
      summary_digest: report.summary_digest,
      high_severity_count: report.totals.high_severity_count,
      actionable_hygiene_count: report.totals.actionable_hygiene_count,
      top_finding_codes: topFindingCodes,
      recommended_action: recommendedAction,
    },
  };
}

/** Omit only a completed scan with no blocked or deferred work or triage evidence. */
export function isCleanTodoBacklogHygieneProjection(value: unknown): boolean {
  if (!isRecord(value) || value.schema_version !== TODO_BACKLOG_HYGIENE_SCHEMA_VERSION
      || !isRecord(value.totals) || !isRecord(value.replan_triage_hint)) return false;
  const {totals, replan_triage_hint: hint} = value;
  return totals.blocked_count === 0 && totals.deferred_count === 0
    && totals.healthy_waiting_count === 0 && totals.high_severity_count === 0
    && totals.actionable_hygiene_count === 0 && totals.requires_replan_triage === false
    && hint.requires_replan_triage === false && hint.triage_recommended === false
    && hint.suppressed_by_digest === false
    && Array.isArray(value.findings) && value.findings.length === 0
    && (
      value.current_agent_overdue_ready_deferred_todo_ids === undefined
      || (
        Array.isArray(value.current_agent_overdue_ready_deferred_todo_ids)
        && value.current_agent_overdue_ready_deferred_todo_ids.length === 0
      )
    )
    && value.truncated_finding_count === 0;
}

/** Validate a projected `todo_backlog_hygiene_v0` report carried on `replan_context`. */
export function validateTodoBacklogHygieneReport(value: unknown): JsonObject {
  if (!isRecord(value)) {
    throw new EffectRuntimeRequestError("todo_backlog_hygiene must be an object");
  }
  if (value.schema_version !== TODO_BACKLOG_HYGIENE_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      "unsupported todo_backlog_hygiene schema_version",
    );
  }
  if (
    typeof value.observed_at !== "string" ||
    parseTodoTimestampMicros(value.observed_at) === null
  ) {
    throw new EffectRuntimeRequestError(
      "todo_backlog_hygiene.observed_at must be a valid ISO-8601 timestamp",
    );
  }
  if (
    typeof value.summary_digest !== "string" ||
    !BARE_SHA256_PATTERN.test(value.summary_digest)
  ) {
    throw new EffectRuntimeRequestError(
      "todo_backlog_hygiene.summary_digest must be a 64-character sha256 hex digest",
    );
  }
  const totals = isRecord(value.totals) ? value.totals : null;
  if (
    !totals ||
    typeof totals.requires_replan_triage !== "boolean" ||
    !Number.isSafeInteger(totals.high_severity_count) ||
    Number(totals.high_severity_count) < 0 ||
    !Number.isSafeInteger(totals.actionable_hygiene_count) ||
    Number(totals.actionable_hygiene_count) < 0
  ) {
    throw new EffectRuntimeRequestError(
      "todo_backlog_hygiene.totals requires valid counts and requires_replan_triage",
    );
  }
  if (!Array.isArray(value.findings)) {
    throw new EffectRuntimeRequestError(
      "todo_backlog_hygiene.findings must be an array",
    );
  }
  if (
    value.current_agent_overdue_ready_deferred_todo_ids !== undefined &&
    (
      !Array.isArray(value.current_agent_overdue_ready_deferred_todo_ids) ||
      value.current_agent_overdue_ready_deferred_todo_ids.some(
        (item) => typeof item !== "string" || !item.trim(),
      )
    )
  ) {
    throw new EffectRuntimeRequestError(
      "todo_backlog_hygiene.current_agent_overdue_ready_deferred_todo_ids must be a string array",
    );
  }
  if (value.replan_triage_hint !== undefined) {
    const hint = isRecord(value.replan_triage_hint) ? value.replan_triage_hint : null;
    if (
      !hint ||
      typeof hint.requires_replan_triage !== "boolean" ||
      typeof hint.triage_recommended !== "boolean" ||
      typeof hint.suppressed_by_digest !== "boolean" ||
      hint.summary_digest !== value.summary_digest
    ) {
      throw new EffectRuntimeRequestError(
        "todo_backlog_hygiene.replan_triage_hint is malformed",
      );
    }
  }
  return value as JsonObject;
}

function runCli(): number {
  const stdinText = fs.readFileSync(0, "utf8");
  let payload: unknown;
  try {
    payload = JSON.parse(stdinText);
  } catch (error) {
    process.stderr.write(
      JSON.stringify({
        ok: false,
        error: `invalid JSON input: ${error instanceof Error ? error.message : String(error)}`,
      }) + "\n",
    );
    return 2;
  }

  try {
    const report = triageTodoBacklogHygiene(payload as TodoBacklogHygieneInput);
    process.stdout.write(JSON.stringify(report) + "\n");
    return 0;
  } catch (error) {
    process.stderr.write(
      JSON.stringify({
        ok: false,
        error: error instanceof Error ? error.message : String(error),
      }) + "\n",
    );
    return 2;
  }
}

const isMainModule =
  process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isMainModule) {
  process.exitCode = runCli();
}
