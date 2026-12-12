/** Single-authority in-process TypeScript runtime for shared Goal alignment
 * (Stage 1) and governed Goal amendment proposal admission/retention (Stage 2).
 *
 * Reads the canonical Todo/lease authority at most once per call without touching
 * legacy Markdown displays or bouncing intermediate state through Python.
 */
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, isAbsolute, join, resolve } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { appendJsonLine, withFileMutationLock } from "../effect_runtime_io.ts";
import { requireJsonObject } from "../runtime_decode.ts";
import { canonicalAuthoritySha256 } from "../coordination/authority_store_codec.ts";
import { listLocalCoordinationTodos } from "../coordination/local_authority_read.ts";
import { compactPythonWhitespace, normalizeTodoAgent } from "../coordination/todo_agents.ts";
import { legacyTodoPriority } from "../todos/priority.ts";
import { projectCanonicalTodoFields } from "../todos/read_projection.ts";
import {
  admitGoalAmendmentProposal,
  GOAL_AMENDMENT_PROPOSAL_REQUEST_SCHEMA_VERSION,
} from "./goal_amendment_proposal.ts";
import {
  MAX_COMPACT_WORK_TITLE_CHARS,
  projectSiblingPeerWorkSnapshot,
  SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES,
  SHARED_GOAL_SIBLING_PEER_WORK_MAX_ITEMS,
} from "./peer_coordination.ts";
import {
  projectSharedGoalAlignment,
  SHARED_GOAL_ALIGNMENT_REQUEST_SCHEMA_VERSION,
} from "./shared_goal_alignment.ts";

const DEFAULT_REGISTRY_RELATIVE_PATH = join(".loopx", "registry.json");
const AMENDMENT_PROPOSAL_JOURNAL_DIRNAME = "amendment-proposals";
const AMENDMENT_PROPOSAL_JOURNAL_BASENAME = "journal.jsonl";

const WORK_ITEM_COPY_FIELDS = [
  "todo_id",
  "status",
  "done",
  "task_class",
  "archive_state",
  "claimed_by",
  "bound_agent",
  "resume_when",
  "resume_ready",
  "action_kind",
  "task_domain",
  "task_repository",
  "target_key",
  "required_write_scopes",
  "completion_validation_required",
  "title",
  "text",
] as const;

interface SharedGoalSnapshot {
  readonly goalId: string;
  readonly workItems: JsonObject[];
  readonly sourceBasis: JsonObject;
  readonly derivedBasis: JsonObject;
  readonly observedAt: string;
  readonly runtimeRoot: string;
  readonly registeredAgents: string[];
}

function expandHome(rawPath: string): string {
  if (rawPath === "~") return homedir();
  if (rawPath.startsWith("~/")) return join(homedir(), rawPath.slice(2));
  return rawPath;
}

function validateGoalIdPathSegment(rawGoalId: unknown): string {
  const value = String(rawGoalId ?? "").trim();
  if (!value) {
    throw new EffectRuntimeRequestError("goal id is required");
  }
  if (value === "." || value === ".." || value.includes("/") || value.includes("\\")) {
    throw new EffectRuntimeRequestError("goal id must be a single path segment");
  }
  if (basename(value) !== value) {
    throw new EffectRuntimeRequestError("goal id must not include path traversal");
  }
  return value;
}

function tryNormalizeTodoAgent(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") {
    return null;
  }
  const candidate = compactPythonWhitespace(String(value)).toLowerCase().replaceAll(" ", "-");
  if (!candidate || !/^[a-z][a-z0-9_.:@-]{0,79}$/u.test(candidate)) {
    return null;
  }
  return candidate;
}

function normalizeRegisteredAgentsFromGoal(goal: JsonObject): string[] {
  const candidates: unknown[] = [];
  if (typeof goal.coordination === "object" && goal.coordination !== null && !Array.isArray(goal.coordination)) {
    candidates.push((goal.coordination as JsonObject).registered_agents);
  }
  candidates.push(goal.registered_agents);
  if (typeof goal.spawn_policy === "object" && goal.spawn_policy !== null && !Array.isArray(goal.spawn_policy)) {
    candidates.push((goal.spawn_policy as JsonObject).registered_agents);
  }
  const seen = new Set<string>();
  for (const candidate of candidates) {
    if (candidate === null || candidate === undefined) continue;
    const list = Array.isArray(candidate) ? candidate : [candidate];
    for (let item of list) {
      if (typeof item === "object" && item !== null && !Array.isArray(item)) {
        const obj = item as JsonObject;
        item = obj.id ?? obj.agent_id ?? obj.name;
      }
      const normalized = tryNormalizeTodoAgent(item);
      if (normalized) seen.add(normalized);
    }
  }
  return [...seen];
}

function canonicalLanePriority(source: JsonObject): string | null {
  const raw = typeof source.priority === "string" ? source.priority.trim().toUpperCase() : "";
  if (raw === "P0" || raw === "P1" || raw === "P2" || raw === "P3" || raw === "P4") {
    return raw;
  }
  const parsed = legacyTodoPriority(String(source.text ?? "")).priority;
  return parsed === "P0" || parsed === "P1" || parsed === "P2" || parsed === "P3" || parsed === "P4"
    ? parsed
    : null;
}

function normalizeExcludedAgents(value: unknown): string[] {
  if (value === null || value === undefined) return [];
  const items = Array.isArray(value)
    ? value
    : typeof value === "string"
      ? value.split(",")
      : [value];
  const seen = new Set<string>();
  for (const item of items) {
    const normalized = tryNormalizeTodoAgent(item);
    if (normalized) seen.add(normalized);
  }
  return [...seen].sort();
}

async function readRegistryObject(registryPath: string): Promise<JsonObject> {
  let raw: string;
  try {
    raw = await readFile(registryPath, "utf8");
  } catch {
    throw new EffectRuntimeRequestError(`goal registry is unreadable: ${registryPath}`);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new EffectRuntimeRequestError(`goal registry is unreadable: ${registryPath}`);
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new EffectRuntimeRequestError(`goal registry is unreadable: ${registryPath}`);
  }
  return parsed as JsonObject;
}

function findRegisteredGoal(registryPayload: JsonObject, goalId: string): JsonObject {
  const goals = Array.isArray(registryPayload.goals) ? registryPayload.goals : [];
  for (const candidate of goals) {
    if (typeof candidate === "object" && candidate !== null && !Array.isArray(candidate)) {
      const goal = candidate as JsonObject;
      if (String(goal.id ?? "") === goalId) {
        return goal;
      }
    }
  }
  throw new EffectRuntimeRequestError(`goal is not registered: ${goalId}`);
}

function resolveRuntimeRoot(explicitRoot: unknown, registryPayload: JsonObject): string | null {
  if (typeof explicitRoot === "string" && explicitRoot.trim()) {
    return expandHome(explicitRoot.trim());
  }
  const configured = typeof registryPayload.common_runtime_root === "string"
    ? registryPayload.common_runtime_root.trim()
    : "";
  return configured ? expandHome(configured) : null;
}

function resolveStateFilePath(projectPath: string, goal: JsonObject): string | null {
  const raw = typeof goal.state_file === "string" ? goal.state_file : "";
  if (!raw) return null;
  const expanded = expandHome(raw);
  return isAbsolute(expanded) ? expanded : resolve(projectPath, expanded);
}

interface CanonicalWorkItemsResult {
  readonly workItems: JsonObject[];
  readonly todoBasis: JsonObject;
  readonly observedAt: string;
}

async function loadCanonicalWorkItems(
  runtimeRoot: string,
  goalId: string,
): Promise<CanonicalWorkItemsResult | JsonObject> {
  const canonical = await listLocalCoordinationTodos({
    schema_version: "loopx_local_coordination_todo_list_request_v0",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    include_leases: true,
  });
  if (canonical.status !== "loaded") {
    return {
      ok: false,
      status: canonical.status ?? "failed",
      reason_code: canonical.reason_code ?? "local_authority_todo_list_unavailable",
      error: canonical.reason ?? "canonical Todo authority is unavailable",
      ...canonical,
    };
  }

  const nowSeconds = Date.now() / 1000;
  const observedAt = new Date(nowSeconds * 1000).toISOString();
  const projectedFields = await projectCanonicalTodoFields({
    kind: "query",
    query: { role: "agent" },
    include_acceptance: false,
    todos: canonical.todos as JsonObject[],
    rollout_events: [],
    observed_at: nowSeconds,
    evaluated_at: observedAt,
  });
  const fields = (projectedFields.fields ?? {}) as JsonObject;
  const agentTodos = (typeof fields.agent_todos === "object" && fields.agent_todos !== null
    ? fields.agent_todos
    : {}) as JsonObject;
  const summaryItems = Array.isArray(agentTodos.items) ? (agentTodos.items as JsonObject[]) : [];
  const rawLeases = Array.isArray(canonical.leases) ? (canonical.leases as JsonObject[]) : [];
  const leasesByTodoId = new Map<string, JsonObject>();
  for (const lease of rawLeases) {
    const todoId = typeof lease.todo_id === "string" ? lease.todo_id : "";
    if (todoId) leasesByTodoId.set(todoId, lease);
  }

  const workItems: JsonObject[] = [];
  for (const source of summaryItems) {
    const item: JsonObject = {};
    for (const key of WORK_ITEM_COPY_FIELDS) {
      item[key] = source[key] === undefined ? null : source[key];
    }
    item.priority = canonicalLanePriority(source);
    item.excluded_agents = normalizeExcludedAgents(source.excluded_agents);
    const todoId = typeof item.todo_id === "string" ? item.todo_id : "";
    item.lease = todoId && source.claimed_by ? (leasesByTodoId.get(todoId) ?? null) : null;
    workItems.push(item);
  }

  const todoReadModel = (canonical.todo_read_model ?? {}) as JsonObject;
  const todoBasis: JsonObject = {
    source_authority: canonical.source_authority ?? null,
    provider_revision: canonical.provider_revision ?? null,
    records_sha256: todoReadModel.records_sha256 ?? null,
  };
  return { workItems, todoBasis, observedAt };
}

function isCanonicalWorkItemsFailure(
  value: CanonicalWorkItemsResult | JsonObject,
): value is JsonObject {
  return "ok" in value && value.ok === false;
}

async function loadSharedGoalSnapshot(params: {
  goalId: string;
  actorAgentId: string;
  projectPath: string;
  registryPath: string;
  runtimeRootOverride: string | null;
  missingRuntimeRootMessage: string;
}): Promise<SharedGoalSnapshot | JsonObject> {
  const registryPayload = await readRegistryObject(params.registryPath);
  const goal = findRegisteredGoal(registryPayload, params.goalId);
  const registeredAgents = normalizeRegisteredAgentsFromGoal(goal);
  if (!registeredAgents.includes(params.actorAgentId)) {
    throw new EffectRuntimeRequestError(
      `agent is not registered for goal ${params.goalId}: ${params.actorAgentId}`,
    );
  }
  if (resolveStateFilePath(params.projectPath, goal) === null) {
    throw new EffectRuntimeRequestError(`goal state file is missing for ${params.goalId}`);
  }
  const effectiveRuntimeRoot = resolveRuntimeRoot(params.runtimeRootOverride, registryPayload);
  if (!effectiveRuntimeRoot) {
    throw new EffectRuntimeRequestError(params.missingRuntimeRootMessage);
  }

  const workResult = await loadCanonicalWorkItems(effectiveRuntimeRoot, params.goalId);
  if (isCanonicalWorkItemsFailure(workResult)) {
    return workResult;
  }
  const { workItems, todoBasis, observedAt } = workResult;
  const goalStatus = String(goal.status ?? "").trim() || null;
  const revisionBasis = "canonical_todo_snapshot";
  const sourceBasisDigest = "sha256:" + canonicalAuthoritySha256({
    goal_id: params.goalId,
    goal_status: goalStatus,
    registered_agents: [...registeredAgents].sort(),
    revision_basis: revisionBasis,
    last_append_sequence: null,
    source_checksum: null,
    state_updated_at: null,
    todo_basis: todoBasis,
  });
  const sourceBasis: JsonObject = {
    state_event_basis_sequence: 0,
    source_basis_digest: sourceBasisDigest,
    revision_basis: revisionBasis,
    state_updated_at: null,
    todo_basis: todoBasis,
  };
  const derivedBasis: JsonObject = {
    state_event_basis_sequence: 0,
    revision_basis: revisionBasis,
    source_basis_digest: sourceBasisDigest,
  };

  return {
    goalId: params.goalId,
    workItems,
    sourceBasis,
    derivedBasis,
    observedAt,
    runtimeRoot: effectiveRuntimeRoot,
    registeredAgents,
  };
}

function isSnapshotFailure(value: SharedGoalSnapshot | JsonObject): value is JsonObject {
  return "ok" in value && value.ok === false;
}

function amendmentProposalJournalPath(runtimeRoot: string, goalId: string): string {
  const safeGoalId = validateGoalIdPathSegment(goalId);
  return join(
    runtimeRoot,
    "goals",
    safeGoalId,
    AMENDMENT_PROPOSAL_JOURNAL_DIRNAME,
    AMENDMENT_PROPOSAL_JOURNAL_BASENAME,
  );
}

async function readProposalJournalRows(journalPath: string): Promise<JsonObject[]> {
  let text: string;
  try {
    text = await readFile(journalPath, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return [];
    throw error;
  }
  const rows: JsonObject[] = [];
  const lines = text.split(/\r?\n/u);
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index]!;
    if (!line.trim()) continue;
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch (error) {
      throw new EffectRuntimeRequestError(
        `invalid proposal journal JSONL at line ${index + 1}: ${error instanceof Error ? error.message : String(error)}`,
      );
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      throw new EffectRuntimeRequestError(`invalid proposal journal row at line ${index + 1}`);
    }
    rows.push(parsed as JsonObject);
  }
  return rows;
}

/**
 * Stage 1 end-to-end read-only entrypoint executed strictly in-process inside
 * TypeScript without passing intermediate Todo snapshots back through Python.
 */
export async function readSharedGoalAlignmentRuntime(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "shared goal alignment read request");
  const goalId = String(input.goal_id ?? "").trim();
  if (!goalId) {
    throw new EffectRuntimeRequestError("goal_id must be a non-empty registered goal id");
  }
  let agentId: string;
  try {
    agentId = normalizeTodoAgent(input.agent_id, "agent_id");
  } catch {
    throw new EffectRuntimeRequestError("agent_id must be a public-safe agent id");
  }
  const projectRaw = typeof input.project === "string" ? input.project.trim() : "";
  if (!projectRaw) {
    throw new EffectRuntimeRequestError("project must be a non-empty path");
  }
  const projectPath = expandHome(projectRaw);
  const explicitRegistry = typeof input.registry_path === "string" && input.registry_path.trim()
    ? expandHome(input.registry_path.trim())
    : join(projectPath, DEFAULT_REGISTRY_RELATIVE_PATH);
  const runtimeRootOverride = typeof input.runtime_root === "string" && input.runtime_root.trim()
    ? input.runtime_root.trim()
    : null;

  const snapshot = await loadSharedGoalSnapshot({
    goalId,
    actorAgentId: agentId,
    projectPath,
    registryPath: explicitRegistry,
    runtimeRootOverride,
    missingRuntimeRootMessage: "canonical work reads require a runtime root",
  });
  if (isSnapshotFailure(snapshot)) return snapshot;

  const result = projectSharedGoalAlignment({
    schema_version: SHARED_GOAL_ALIGNMENT_REQUEST_SCHEMA_VERSION,
    goal_id: snapshot.goalId,
    agent_id: agentId,
    source_basis: snapshot.sourceBasis,
    frontier_basis: {
      based_on_state_event_sequence: null,
      basis_source: "unbound",
      last_agent_event_id: null,
    },
    work_items: snapshot.workItems,
    observed_at: snapshot.observedAt,
    open_lane_replan_obligation_required: Boolean(input.open_lane_replan_obligation_required),
    include_titles: Boolean(input.include_titles),
  });
  return { ok: true, projection: result };
}

/**
 * Stage 2 end-to-end proposal admission and durable journal append using one
 * single canonical Todo snapshot for both derived basis and causal inventory.
 */
export async function submitGoalAmendmentProposalRuntime(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "goal amendment proposal submit request");
  const proposal = requireJsonObject(input.proposal, "proposal");
  const proposalGoalIdRaw = String(proposal.goal_id ?? "").trim();
  if (!proposalGoalIdRaw) {
    throw new EffectRuntimeRequestError("proposal.goal_id must be a non-empty registered goal id");
  }
  const safeGoalId = validateGoalIdPathSegment(proposalGoalIdRaw);
  let proposerAgentId: string;
  try {
    proposerAgentId = normalizeTodoAgent(proposal.proposer_agent_id, "proposal.proposer_agent_id");
  } catch {
    throw new EffectRuntimeRequestError("proposal.proposer_agent_id must be a public-safe agent id");
  }
  const projectRaw = typeof input.project === "string" ? input.project.trim() : "";
  if (!projectRaw) {
    throw new EffectRuntimeRequestError("project must be a non-empty path");
  }
  const projectPath = expandHome(projectRaw);
  const explicitRegistry = typeof input.registry_path === "string" && input.registry_path.trim()
    ? expandHome(input.registry_path.trim())
    : join(projectPath, DEFAULT_REGISTRY_RELATIVE_PATH);
  const runtimeRootOverride = typeof input.runtime_root === "string" && input.runtime_root.trim()
    ? input.runtime_root.trim()
    : null;

  const snapshot = await loadSharedGoalSnapshot({
    goalId: safeGoalId,
    actorAgentId: proposerAgentId,
    projectPath,
    registryPath: explicitRegistry,
    runtimeRootOverride,
    missingRuntimeRootMessage:
      "proposal admission requires a runtime root (registry common_runtime_root or an explicit runtime_root)",
  });
  if (isSnapshotFailure(snapshot)) return snapshot;

  // Stage 1 invariant exercised in-process against the same single snapshot.
  const alignment = projectSharedGoalAlignment({
    schema_version: SHARED_GOAL_ALIGNMENT_REQUEST_SCHEMA_VERSION,
    goal_id: snapshot.goalId,
    agent_id: proposerAgentId,
    source_basis: snapshot.sourceBasis,
    frontier_basis: {
      based_on_state_event_sequence: null,
      basis_source: "unbound",
      last_agent_event_id: null,
    },
    work_items: snapshot.workItems,
    observed_at: snapshot.observedAt,
    open_lane_replan_obligation_required: Boolean(input.open_lane_replan_obligation_required),
  });
  const alignmentBasis = alignment.source_basis as JsonObject;
  const openReplanObligations = Array.isArray(input.open_replan_obligations)
    ? input.open_replan_obligations
    : [];

  const admission = admitGoalAmendmentProposal({
    schema_version: GOAL_AMENDMENT_PROPOSAL_REQUEST_SCHEMA_VERSION,
    proposal,
    derived_basis: {
      state_event_basis_sequence: alignmentBasis.state_event_basis_sequence,
      revision_basis: alignmentBasis.revision_basis,
      source_basis_digest: alignmentBasis.source_basis_digest,
    },
    open_replan_obligations: openReplanObligations,
    work_items: snapshot.workItems,
    observed_at: snapshot.observedAt,
  });

  const journalPath = amendmentProposalJournalPath(snapshot.runtimeRoot, safeGoalId);
  const record = await withFileMutationLock(journalPath, async () => {
    const rows = await readProposalJournalRows(journalPath);
    for (const row of rows) {
      if (row.proposal_id !== admission.proposal_id) continue;
      if (row.proposal_digest !== admission.proposal_digest) {
        throw new EffectRuntimeRequestError(
          `conflicting proposal_id already retained with different content: ${admission.proposal_id}`,
        );
      }
      return { ...row };
    }
    const appended: JsonObject = {
      ...admission,
      recorded_at: new Date().toISOString(),
      journal_append_sequence: rows.length + 1,
    };
    await appendJsonLine(journalPath, appended);
    return appended;
  });

  return { ok: true, admission: record };
}

/** Read canonical shared work items directly inside TypeScript without Python intermediaries. */
export async function readSharedGoalWorkSourceRuntime(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "shared goal work source read request");
  const safeGoalId = validateGoalIdPathSegment(input.goal_id);
  const runtimeRootRaw = typeof input.runtime_root === "string" ? input.runtime_root.trim() : "";
  if (!runtimeRootRaw) {
    throw new EffectRuntimeRequestError("canonical work reads require a runtime root");
  }
  const workResult = await loadCanonicalWorkItems(expandHome(runtimeRootRaw), safeGoalId);
  if (isCanonicalWorkItemsFailure(workResult)) {
    return workResult;
  }
  return {
    ok: true,
    goal_id: safeGoalId,
    items: workResult.workItems,
    canonical_basis: workResult.todoBasis,
    observed_at: workResult.observedAt,
  };
}

const DISABLED_COORDINATION_TOKENS = new Set(["0", "false", "off", "disabled", "no"]);

function goalPeerCoordinationDisabled(goal: JsonObject): boolean {
  if (typeof goal.coordination !== "object" || goal.coordination === null || Array.isArray(goal.coordination)) {
    return false;
  }
  const setting = (goal.coordination as JsonObject).peer_coordination_digest;
  if (setting === false) return true;
  if (typeof setting === "string" && DISABLED_COORDINATION_TOKENS.has(setting.trim().toLowerCase())) {
    return true;
  }
  return false;
}

/**
 * Single-authority TypeScript projection of bounded sibling-claimed open work
 * (`shared_goal_sibling_peer_work_v0`) for multi-agent steering ingress and
 * collaboration inbox signals. Short-circuits with zero Todo authority I/O on
 * single-agent Goals.
 */
export async function projectSharedGoalSiblingPeerWorkRuntime(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "shared goal sibling peer work request");
  const safeGoalId = validateGoalIdPathSegment(input.goal_id);
  const callerAgent = tryNormalizeTodoAgent(input.agent_id);
  if (!callerAgent) {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const registryRaw = typeof input.registry_path === "string" ? input.registry_path.trim() : "";
  if (!registryRaw) {
    throw new EffectRuntimeRequestError("registry_path is required");
  }
  const registryPayload = await readRegistryObject(expandHome(registryRaw));
  let goal: JsonObject;
  try {
    goal = findRegisteredGoal(registryPayload, safeGoalId);
  } catch {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const registeredAgents = normalizeRegisteredAgentsFromGoal(goal);
  if (registeredAgents.length < 2 || !registeredAgents.includes(callerAgent)) {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  if (input.respect_digest_disable !== false && goalPeerCoordinationDisabled(goal)) {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const runtimeRootOverride = typeof input.runtime_root === "string" && input.runtime_root.trim()
    ? input.runtime_root.trim()
    : null;
  const effectiveRuntimeRoot = resolveRuntimeRoot(runtimeRootOverride, registryPayload);
  if (!effectiveRuntimeRoot) {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const maxItems = typeof input.max_items === "number" && Number.isFinite(input.max_items)
    ? Math.trunc(input.max_items)
    : SHARED_GOAL_SIBLING_PEER_WORK_MAX_ITEMS;
  if (maxItems <= 0) {
    return { ok: true, projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const maxTitleChars = typeof input.max_title_chars === "number" && Number.isFinite(input.max_title_chars)
    ? Math.max(16, Math.trunc(input.max_title_chars))
    : MAX_COMPACT_WORK_TITLE_CHARS;
  const maxGuidanceBytes = typeof input.max_bytes === "number" && Number.isFinite(input.max_bytes)
    ? Math.max(160, Math.trunc(input.max_bytes))
    : SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES;
  const seenBasisDigest = typeof input.seen_basis_digest === "string" && input.seen_basis_digest.trim()
    ? input.seen_basis_digest.trim()
    : null;

  const workResult = await loadCanonicalWorkItems(effectiveRuntimeRoot, safeGoalId);
  if (isCanonicalWorkItemsFailure(workResult)) {
    return workResult;
  }
  const snapshot = projectSiblingPeerWorkSnapshot({
    goalId: safeGoalId,
    agentId: callerAgent,
    registeredAgents,
    workItems: workResult.workItems,
    observedAt: workResult.observedAt,
    maxItems,
    maxTitleChars,
    maxGuidanceBytes,
    seenBasisDigest,
  });
  return {
    ok: true,
    projection: snapshot.projection,
    suppressed_unchanged: snapshot.suppressed_unchanged,
    basis_digest: snapshot.basis_digest,
  };
}

/** Read retained Stage 2 admission rows in append order. */
export async function readGoalAmendmentProposalJournalRuntime(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "goal amendment proposal journal read request");
  const runtimeRootRaw = typeof input.runtime_root === "string" ? input.runtime_root.trim() : "";
  if (!runtimeRootRaw) {
    throw new EffectRuntimeRequestError("runtime_root is required");
  }
  const safeGoalId = validateGoalIdPathSegment(input.goal_id);
  const journalPath = amendmentProposalJournalPath(expandHome(runtimeRootRaw), safeGoalId);
  const rows = await readProposalJournalRows(journalPath);
  return { ok: true, rows };
}
