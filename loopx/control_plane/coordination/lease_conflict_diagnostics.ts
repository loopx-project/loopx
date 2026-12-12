/** Authoritative state and copy-pasteable next-step guidance for Todo/lease conflicts.
 * Never exposes a stored lease idempotency_key that the caller did not already supply. */
import type {JsonObject} from "../effect_program.ts";

export interface AuthoritativeLeaseConflictDiagnostics extends JsonObject {
  todo_id: string;
  current_status: string | null;
  lease_owner: string | null;
  lease_version: number | null;
  lease_expires_at: string | null;
  provider_revision: string | null;
  next_action_command: string;
}

export interface TaskLeaseAcquireRequestContext {
  write_scopes: readonly string[];
  write_worktree?: string | null;
  write_workspace_bound?: boolean;
  ttl_seconds?: number | null;
}

export interface LeaseConflictDiagnosticsInput {
  command: "todo_update" | "todo_claim" | "task_lease_acquire" | "task_lease_lifecycle";
  goal_id: string;
  todo_id: string;
  reason_code: string;
  todo?: JsonObject | null;
  lease?: JsonObject | null;
  provider_revision?: string | null;
  now: Date;
  actor_agent_id?: string | null;
  claimed_by?: string | null;
  lease_idempotency_key?: string | null;
  planning_intent?: JsonObject;
  recovery?: JsonObject;
  lifecycle_operation?: "renew" | "transfer" | "release";
  owner?: string | null;
  idempotency_key?: string | null;
  new_owner?: string | null;
  new_idempotency_key?: string | null;
  transfer_claim?: boolean;
  ttl_seconds?: number | null;
  acquire_request_context?: TaskLeaseAcquireRequestContext | null;
  own_conflicting_todo_id?: string | null;
}

function shellQuote(value: string): string {
  if (/^[A-Za-z0-9_@%+=:,./-]+$/u.test(value)) return value;
  return `'${value.replaceAll("'", "'\"'\"'")}'`;
}

function shellJoin(args: readonly string[]): string {
  return args.map(shellQuote).join(" ");
}

function pushCliOption(args: string[], flag: string, value: string): void {
  if (value.startsWith("-")) {
    args.push(`${flag}=${value}`);
  } else {
    args.push(flag, value);
  }
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

function safeVersion(lease: JsonObject | null | undefined): number | null {
  if (!lease) return null;
  return typeof lease.version === "number" && Number.isSafeInteger(lease.version) && lease.version >= 0
    ? lease.version
    : null;
}

export function isLeaseActiveSafe(lease: JsonObject | null | undefined, now: Date): boolean {
  if (!lease || lease.status !== "active" || typeof lease.expires_at !== "string") return false;
  const parsed = Date.parse(lease.expires_at);
  return Number.isFinite(parsed) && parsed > now.valueOf();
}

function buildNextActionCommand(
  input: LeaseConflictDiagnosticsInput,
  leaseOwner: string | null,
  leaseVersion: number | null,
  providerRevision: string | null,
): string {
  const {goal_id, todo_id, reason_code, todo, lease, now} = input;
  const inspectLease = () => shellJoin(["loopx", "task-lease", "inspect", "--goal-id", goal_id, "--todo-id", todo_id]);
  const listTodo = () => shellJoin(["loopx", "todo", "list", "--goal-id", goal_id, "--todo-id", todo_id]);
  const active = isLeaseActiveSafe(lease, now);

  if (input.command === "task_lease_lifecycle") {
    const op = input.lifecycle_operation ?? "renew";
    if (reason_code === "version_mismatch" && leaseVersion !== null &&
        input.owner && input.idempotency_key &&
        leaseOwner === input.owner && lease?.idempotency_key === input.idempotency_key &&
        (op === "release" || active)) {
      const args = ["loopx", "task-lease", op, "--goal-id", goal_id, "--todo-id", todo_id,
        "--owner", input.owner, "--idempotency-key", input.idempotency_key,
        "--expected-version", String(leaseVersion)];
      if (op === "transfer") {
        if (input.new_owner) args.push("--new-owner", input.new_owner);
        if (input.new_idempotency_key) args.push("--new-idempotency-key", input.new_idempotency_key);
        if (input.transfer_claim) args.push("--transfer-claim");
      }
      if (op !== "release" && input.ttl_seconds != null) {
        args.push("--ttl-seconds", String(input.ttl_seconds));
      }
      return shellJoin(args);
    }
    return inspectLease();
  }

  if (input.command === "task_lease_acquire") {
    const requestContext = input.acquire_request_context;
    const owner = nonEmptyString(input.owner);
    const idempotencyKey = nonEmptyString(input.idempotency_key);
    const writeScopes = requestContext && Array.isArray(requestContext.write_scopes)
      && requestContext.write_scopes.every(
        scope => typeof scope === "string" && scope.trim().length > 0 && scope.trim() === scope,
      )
      ? requestContext.write_scopes
      : null;
    const rawWorktreeProvided =
      requestContext?.write_worktree !== undefined && requestContext?.write_worktree !== null;
    const writeWorktree = requestContext ? nonEmptyString(requestContext.write_worktree) : null;
    const invalidWorktreeValue = rawWorktreeProvided && writeWorktree === null;
    const missingBoundWorktree = requestContext?.write_workspace_bound === true && writeWorktree === null;
    const invalidWorktreeWithoutScopes =
      writeWorktree !== null && (writeScopes === null || writeScopes.length === 0);
    const ttlSeconds = requestContext?.ttl_seconds !== undefined
      ? requestContext.ttl_seconds
      : input.ttl_seconds;
    const validTtl = ttlSeconds == null
      || (typeof ttlSeconds === "number" && Number.isSafeInteger(ttlSeconds) && ttlSeconds > 0);
    if (reason_code === "version_mismatch" && leaseVersion !== null && !active &&
        todo?.status === "open" && owner && idempotencyKey &&
        writeScopes !== null && !invalidWorktreeValue && !missingBoundWorktree &&
        !invalidWorktreeWithoutScopes && validTtl) {
      const args = ["loopx", "task-lease", "acquire", "--goal-id", goal_id, "--todo-id", todo_id,
        "--owner", owner, "--idempotency-key", idempotencyKey];
      for (const scope of writeScopes) {
        pushCliOption(args, "--write-scope", scope);
      }
      if (writeWorktree !== null) {
        pushCliOption(args, "--write-worktree", writeWorktree);
      }
      args.push("--expected-version", String(leaseVersion));
      if (ttlSeconds != null) args.push("--ttl-seconds", String(ttlSeconds));
      return shellJoin(args);
    }
    if (input.own_conflicting_todo_id) {
      return shellJoin(["loopx", "task-lease", "inspect", "--goal-id", goal_id,
        "--todo-id", input.own_conflicting_todo_id]);
    }
    return inspectLease();
  }

  if (input.command === "todo_claim") {
    if (reason_code === "provider_revision_mismatch" && providerRevision && todo?.status === "open") {
      const args = ["loopx", "todo", "claim", "--goal-id", goal_id, "--todo-id", todo_id];
      if (input.actor_agent_id) args.push("--agent-id", input.actor_agent_id);
      if (input.claimed_by) args.push("--claimed-by", input.claimed_by);
      return shellJoin(args);
    }
    if (reason_code === "version_mismatch" && leaseVersion !== null && !active &&
        input.actor_agent_id && input.lease_idempotency_key) {
      return shellJoin(["loopx", "todo", "claim", "--goal-id", goal_id, "--todo-id", todo_id,
        "--agent-id", input.actor_agent_id, "--claimed-by", input.claimed_by ?? input.actor_agent_id,
        "--task-lease-idempotency-key", input.lease_idempotency_key,
        "--task-lease-expected-version", String(leaseVersion)]);
    }
    return lease ? inspectLease() : listTodo();
  }

  const foreignActiveHolder = active && leaseOwner !== null && leaseOwner !== input.actor_agent_id;
  if (foreignActiveHolder) {
    return inspectLease();
  }
  if (reason_code === "provider_revision_mismatch") {
    if (providerRevision && todo?.status !== "done" && (!active || leaseOwner === input.actor_agent_id)) {
      const args = ["loopx", "todo", "update", "--goal-id", goal_id, "--todo-id", todo_id];
      if (input.actor_agent_id) args.push("--agent-id", input.actor_agent_id);
      args.push("--update-expected-provider-revision", providerRevision);
      return shellJoin(args);
    }
    return listTodo();
  }
  if (reason_code === "version_mismatch" ||
      reason_code === "version_required" ||
      reason_code === "lease_cas_mismatch" ||
      reason_code === "blocked_lifecycle_active_lease" ||
      reason_code === "deferred_resume_active_lease") {
    return inspectLease();
  }
  if (reason_code === "update_lease_status_transition_unsupported") {
    const intent = input.planning_intent ?? {};
    if (todo?.status === "open" && intent.status === "deferred") {
      const args = ["loopx", "todo", "update", "--goal-id", goal_id, "--todo-id", todo_id];
      if (input.actor_agent_id) args.push("--agent-id", input.actor_agent_id);
      args.push("--status", "deferred",
        "--reason", nonEmptyString(intent.reason) ?? "<reason>",
        "--resume-when", nonEmptyString(intent.resume_when) ?? "<resume-when>");
      return shellJoin(args);
    }
    if (todo?.status === "open" && intent.status === "blocked") {
      const args = ["loopx", "todo", "update", "--goal-id", goal_id, "--todo-id", todo_id];
      if (input.actor_agent_id) args.push("--agent-id", input.actor_agent_id);
      args.push("--status", "blocked", "--reason", nonEmptyString(intent.reason) ?? "<reason>");
      return shellJoin(args);
    }
    return listTodo();
  }
  if ((reason_code === "lease_fence_required" || reason_code === "handoff_mode_requires_lease") &&
      input.recovery?.action === "claim_task" && input.actor_agent_id) {
    return shellJoin(["loopx", "todo", "claim", "--goal-id", goal_id, "--todo-id", todo_id,
      "--agent-id", input.actor_agent_id, "--claimed-by", input.actor_agent_id]);
  }
  if (lease && ["lease_owner_mismatch", "update_owner_mismatch", "lease_fence_required", "lease_not_active"].includes(reason_code)) {
    return inspectLease();
  }
  return listTodo();
}

export function authoritativeLeaseConflictDiagnostics(
  input: LeaseConflictDiagnosticsInput,
): AuthoritativeLeaseConflictDiagnostics {
  const currentStatus = nonEmptyString(input.todo?.status);
  const leaseOwner = nonEmptyString(input.lease?.owner);
  const leaseVersion = safeVersion(input.lease);
  const leaseExpiresAt = nonEmptyString(input.lease?.expires_at);
  const providerRevision = nonEmptyString(input.provider_revision);
  return {
    todo_id: input.todo_id,
    current_status: currentStatus,
    lease_owner: leaseOwner,
    lease_version: leaseVersion,
    lease_expires_at: leaseExpiresAt,
    provider_revision: providerRevision,
    next_action_command: buildNextActionCommand(input, leaseOwner, leaseVersion, providerRevision),
  };
}
