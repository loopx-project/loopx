import { createHash } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { normalizeTodoAgent } from "../coordination/todo_agents.ts";
import { optionalNonEmptyString, requireBoolean, requireJsonObject } from "../runtime_decode.ts";
import { normalizeTodoRepository } from "../todos/work_requirements.ts";
import {
  comparisonWriteScopes,
  schedulingScopePairOverlaps,
  schedulingScopeRoot,
} from "../work_items/task_lease_acquire_decision.ts";
import { leaseWriteRepository } from "../work_items/task_lease_repository.ts";
import { normalizeWriteScopes } from "../work_items/write_scope_codec.ts";
import {
  compactPublicWorkTitle,
  evaluatePeerItemLeaseActive,
  MAX_COMPACT_WORK_TITLE_CHARS,
} from "./shared_goal_work.ts";

export { compactPublicWorkTitle, MAX_COMPACT_WORK_TITLE_CHARS };

export const MAX_PEER_FRONTIER_ITEMS = 12;
export const MAX_COLLABORATION_OPPORTUNITIES = 8;
export const SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA_VERSION = "shared_goal_sibling_peer_work_v0";
export const SHARED_GOAL_SIBLING_PEER_WORK_MAX_ITEMS = 4;
export const SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES = 600;
export const SHARED_GOAL_SIBLING_PEER_SIGNAL_MAX_BYTES = 240;

export const COLLABORATION_OPPORTUNITY_KINDS = [
  "shared_target_collision_risk",
  "peer_verification_needed",
  "peer_unleased_lane_attention",
  "shared_domain_synergy",
] as const;

export const COLLABORATION_ADVISORY_ACTIONS = [
  "deconflict_before_edit",
  "offer_independent_verification",
  "inspect_peer_status_before_duplicating",
  "align_with_peer_deliverable",
] as const;

export type CollaborationOpportunityKind = (typeof COLLABORATION_OPPORTUNITY_KINDS)[number];
export type CollaborationAdvisoryAction = (typeof COLLABORATION_ADVISORY_ACTIONS)[number];

const TODO_ID_PATTERN = /^todo_[a-z0-9_-]{3,64}$/;
const PRIORITY_RANK: Record<string, number> = { P0: 0, P1: 1, P2: 2, P3: 3, P4: 4 };
const VERIFIER_ACTION_KINDS = new Set(["verify", "review", "benchmark", "evaluate", "audit"]);
const OPPORTUNITY_KIND_RANK: Record<CollaborationOpportunityKind, number> = {
  shared_target_collision_risk: 0,
  peer_verification_needed: 1,
  peer_unleased_lane_attention: 2,
  shared_domain_synergy: 3,
};

export interface CallerLaneSummary extends JsonObject {
  todo_id: string;
  priority: string | null;
  action_kind: string | null;
  task_domain: string | null;
  task_repository: string | null;
  target_key: string | null;
  required_write_scopes: string[];
  completion_validation_required: boolean;
  lease_active: boolean | null;
}

export interface PeerFrontierItem extends CallerLaneSummary {
  agent_id: string;
  compact_title?: string | null;
}

export interface CollaborationOpportunity extends JsonObject {
  opportunity_id: string;
  kind: CollaborationOpportunityKind;
  peer_agent_id: string;
  peer_todo_id: string;
  caller_todo_id: string | null;
  matched_on: string[];
  advisory_action: CollaborationAdvisoryAction;
  grants_authority: false;
}

export interface PeerCoordinationProjection {
  peer_frontiers: PeerFrontierItem[];
  collaboration_opportunities: CollaborationOpportunity[];
}

function optionalLowerToken(value: unknown, label: string): string | null {
  const token = optionalNonEmptyString(value, label);
  return token === null ? null : token.trim().toLowerCase() || null;
}

function optionalPriority(value: unknown, label: string): string | null {
  const token = optionalNonEmptyString(value, label);
  if (token === null) return null;
  const upper = token.trim().toUpperCase();
  if (!(upper in PRIORITY_RANK)) {
    throw new EffectRuntimeRequestError(`${label} must be P0..P4 or null`);
  }
  return upper;
}

function optionalLeaseActive(value: unknown, label: string): boolean | null {
  if (value === null || value === undefined) return null;
  return requireBoolean(value, label);
}

function decodeLaneBase(value: unknown, label: string): CallerLaneSummary {
  const raw = requireJsonObject(value, label);
  const todoId = (optionalNonEmptyString(raw.todo_id, `${label}.todo_id`) ?? "").trim().toLowerCase();
  if (!TODO_ID_PATTERN.test(todoId)) {
    throw new EffectRuntimeRequestError(`${label}.todo_id must be a valid Todo id`);
  }
  return {
    todo_id: todoId,
    priority: optionalPriority(raw.priority, `${label}.priority`),
    action_kind: optionalLowerToken(raw.action_kind, `${label}.action_kind`),
    task_domain: optionalLowerToken(raw.task_domain, `${label}.task_domain`),
    task_repository: normalizeTodoRepository(raw.task_repository, `${label}.task_repository`),
    target_key: optionalNonEmptyString(raw.target_key, `${label}.target_key`),
    required_write_scopes: normalizeWriteScopes(raw.required_write_scopes ?? []),
    completion_validation_required: raw.completion_validation_required === undefined
      ? false
      : requireBoolean(raw.completion_validation_required, `${label}.completion_validation_required`),
    lease_active: optionalLeaseActive(raw.lease_active, `${label}.lease_active`),
  };
}

export function decodeCallerLanes(value: unknown): CallerLaneSummary[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new EffectRuntimeRequestError("shared_goal_alignment.caller_lanes must be an array");
  return value.map((item, idx) => decodeLaneBase(item, `shared_goal_alignment.caller_lanes[${idx}]`));
}

export function decodePeerFrontiers(value: unknown): PeerFrontierItem[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new EffectRuntimeRequestError("shared_goal_alignment.peer_frontiers must be an array");
  return value.map((item, idx) => {
    const label = `shared_goal_alignment.peer_frontiers[${idx}]`;
    const base = decodeLaneBase(item, label);
    const raw = item as Record<string, unknown>;
    let agentId: string;
    try {
      agentId = normalizeTodoAgent(raw.agent_id, `${label}.agent_id`);
    } catch {
      throw new EffectRuntimeRequestError(`${label}.agent_id must be a public-safe agent id`);
    }
    const decoded: PeerFrontierItem = { ...base, agent_id: agentId };
    if ("compact_title" in raw && raw.compact_title !== undefined) {
      decoded.compact_title = raw.compact_title === null
        ? null
        : compactPublicWorkTitle(
          optionalNonEmptyString(raw.compact_title, `${label}.compact_title`),
        );
    }
    return decoded;
  });
}

function priorityRank(priority: string | null): number {
  return priority !== null && priority in PRIORITY_RANK ? PRIORITY_RANK[priority] : 50;
}

function buildOpportunityId(
  kind: CollaborationOpportunityKind,
  peerAgentId: string,
  peerTodoId: string,
  callerTodoId: string | null,
  matchedOn: readonly string[],
): string {
  const payload = JSON.stringify([kind, peerAgentId, peerTodoId, callerTodoId ?? "", ...matchedOn]);
  return `opp_${createHash("sha256").update(payload, "utf8").digest("hex").slice(0, 16)}`;
}

function precomputedScopesOverlap(left: readonly string[], right: readonly string[]): boolean {
  if (left.length === 0 || right.length === 0) return false;
  return left.some((first) => right.some((second) => schedulingScopePairOverlaps(first, second)));
}

interface IndexedCaller {
  readonly idx: number;
  readonly lane: CallerLaneSummary;
  readonly repoLower: string | null;
  readonly isVerifier: boolean;
  readonly scopes: readonly string[];
  readonly scopeRoots: readonly string[][];
}

interface IndexedPeer {
  readonly lane: PeerFrontierItem;
  readonly priorityRank: number;
  readonly repoLower: string | null;
  readonly scopes: readonly string[];
  readonly scopeRoots: readonly string[][];
}

interface ScopeTrieNode {
  exactOrPrefix: IndexedCaller[];
  descendants: IndexedCaller[];
  children: Map<string, ScopeTrieNode>;
}

function createScopeTrieNode(): ScopeTrieNode {
  return { exactOrPrefix: [], descendants: [], children: new Map() };
}

function splitScopeRootSegments(scope: string): string[] {
  if (scope === "*" || scope === "**" || scope === "./" || scope === ".") return [];
  const root = schedulingScopeRoot(scope);
  return root && root !== "." ? root.split("/") : [];
}

function pushToMapArray<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const existing = map.get(key);
  if (existing !== undefined) existing.push(value);
  else map.set(key, [value]);
}

function buildCallerIndex(sortedCallers: readonly CallerLaneSummary[]) {
  const byRepo = new Map<string, IndexedCaller[]>();
  const globalRepoCallers: IndexedCaller[] = [];
  const byTarget = new Map<string, IndexedCaller[]>();
  const byDomain = new Map<string, IndexedCaller[]>();
  const verifiers: IndexedCaller[] = [];
  const scopeTrie = createScopeTrieNode();
  const globalScopeCallers: IndexedCaller[] = [];

  const callers: IndexedCaller[] = sortedCallers.map((lane, idx) => {
    const repoLower = leaseWriteRepository(lane.task_repository)?.toLowerCase() ?? null;
    const scopes = lane.required_write_scopes.length > 0
      ? comparisonWriteScopes(lane.required_write_scopes)
      : [];
    const scopeRoots = scopes.map(splitScopeRootSegments);
    const entry: IndexedCaller = {
      idx,
      lane,
      repoLower,
      isVerifier: Boolean(lane.action_kind && VERIFIER_ACTION_KINDS.has(lane.action_kind)),
      scopes,
      scopeRoots,
    };
    if (repoLower === null) globalRepoCallers.push(entry);
    else pushToMapArray(byRepo, repoLower, entry);
    if (lane.target_key) pushToMapArray(byTarget, lane.target_key, entry);
    if (lane.task_domain) pushToMapArray(byDomain, lane.task_domain, entry);
    if (entry.isVerifier) verifiers.push(entry);
    if (scopes.length > 0) {
      let addedGlobal = false;
      for (const parts of scopeRoots) {
        if (parts.length === 0) {
          if (!addedGlobal) {
            globalScopeCallers.push(entry);
            addedGlobal = true;
          }
          continue;
        }
        let node = scopeTrie;
        for (const seg of parts) {
          node.descendants.push(entry);
          let child = node.children.get(seg);
          if (child === undefined) {
            child = createScopeTrieNode();
            node.children.set(seg, child);
          }
          node = child;
        }
        node.exactOrPrefix.push(entry);
      }
    }
    return entry;
  });

  return { callers, byRepo, globalRepoCallers, byTarget, byDomain, verifiers, scopeTrie, globalScopeCallers };
}

function repoCompatible(callerRepoLower: string | null, peerRepoLower: string | null): boolean {
  return callerRepoLower === null || peerRepoLower === null || callerRepoLower === peerRepoLower;
}

function scopeCandidateCallers(
  index: ReturnType<typeof buildCallerIndex>,
  peer: IndexedPeer,
): IndexedCaller[] {
  if (peer.scopes.length === 0) return [];
  const seen = new Set<IndexedCaller>();
  const add = (list: readonly IndexedCaller[]) => {
    for (const c of list) {
      if (repoCompatible(c.repoLower, peer.repoLower)) seen.add(c);
    }
  };
  add(index.globalScopeCallers);
  for (const parts of peer.scopeRoots) {
    if (parts.length === 0) {
      // Rootless wildcard peer can overlap every caller that declares a scope.
      return index.callers.filter((c) => c.scopes.length > 0 && repoCompatible(c.repoLower, peer.repoLower));
    }
    let node: ScopeTrieNode | undefined = index.scopeTrie;
    for (const seg of parts) {
      if (node === undefined) break;
      add(node.exactOrPrefix);
      node = node.children.get(seg);
    }
    if (node !== undefined) {
      add(node.exactOrPrefix);
      add(node.descendants);
    }
  }
  return [...seen];
}

function compareBuiltOpportunities(
  a: CollaborationOpportunity,
  b: CollaborationOpportunity,
  peerRankByTodo: ReadonlyMap<string, number>,
): number {
  return OPPORTUNITY_KIND_RANK[a.kind] - OPPORTUNITY_KIND_RANK[b.kind]
    || (peerRankByTodo.get(a.peer_todo_id) ?? 50) - (peerRankByTodo.get(b.peer_todo_id) ?? 50)
    || a.peer_todo_id.localeCompare(b.peer_todo_id)
    || (a.caller_todo_id ?? "").localeCompare(b.caller_todo_id ?? "")
    || a.opportunity_id.localeCompare(b.opportunity_id);
}

function collectBoundedOpportunities(
  peersInOppOrder: readonly IndexedPeer[],
  index: ReturnType<typeof buildCallerIndex>,
  peerRankByTodo: ReadonlyMap<string, number>,
  limit: number,
): CollaborationOpportunity[] {
  const winners: CollaborationOpportunity[] = [];
  const kindsInRankOrder: readonly CollaborationOpportunityKind[] = [
    "shared_target_collision_risk",
    "peer_verification_needed",
    "peer_unleased_lane_attention",
    "shared_domain_synergy",
  ];

  for (const kind of kindsInRankOrder) {
    const remaining = limit - winners.length;
    if (remaining <= 0) break;

    const bucket: CollaborationOpportunity[] = [];
    const seenInBucket = new Set<string>();
    let cutoff: { rank: number; todoId: string } | null = null;

    for (const peer of peersInOppOrder) {
      if (cutoff !== null && (peer.priorityRank > cutoff.rank || peer.lane.todo_id !== cutoff.todoId)) {
        break;
      }

      if (kind === "peer_verification_needed" && !peer.lane.completion_validation_required) continue;
      if (kind === "peer_unleased_lane_attention"
        && (peer.lane.lease_active !== false || (peer.lane.priority !== "P0" && peer.lane.priority !== "P1"))) continue;
      if (kind === "shared_domain_synergy" && !peer.lane.task_domain) continue;

      let candidateCallers: IndexedCaller[];
      if (kind === "shared_target_collision_risk") {
        const merged = new Set<IndexedCaller>();
        if (peer.lane.target_key) {
          for (const c of index.byTarget.get(peer.lane.target_key) ?? []) {
            if (repoCompatible(c.repoLower, peer.repoLower)) merged.add(c);
          }
        }
        for (const c of scopeCandidateCallers(index, peer)) {
          merged.add(c);
        }
        candidateCallers = [...merged].sort((a, b) => a.idx - b.idx);
      } else if (kind === "peer_verification_needed") {
        const merged = new Set<IndexedCaller>();
        for (const c of index.verifiers) {
          if (repoCompatible(c.repoLower, peer.repoLower)) merged.add(c);
        }
        if (peer.lane.task_domain) {
          for (const c of index.byDomain.get(peer.lane.task_domain) ?? []) {
            if (repoCompatible(c.repoLower, peer.repoLower)) merged.add(c);
          }
        }
        if (peer.repoLower !== null) {
          for (const c of index.byRepo.get(peer.repoLower) ?? []) {
            merged.add(c);
          }
        }
        candidateCallers = [...merged].sort((a, b) => a.idx - b.idx);
      } else if (kind === "peer_unleased_lane_attention") {
        const merged = new Set<IndexedCaller>();
        if (peer.lane.target_key) {
          for (const c of index.byTarget.get(peer.lane.target_key) ?? []) {
            if (repoCompatible(c.repoLower, peer.repoLower)) merged.add(c);
          }
        }
        if (peer.lane.task_domain) {
          for (const c of index.byDomain.get(peer.lane.task_domain) ?? []) {
            if (repoCompatible(c.repoLower, peer.repoLower)) merged.add(c);
          }
        }
        candidateCallers = [...merged].sort((a, b) => a.idx - b.idx);
      } else {
        candidateCallers = [];
        for (const c of index.byDomain.get(peer.lane.task_domain!) ?? []) {
          if (repoCompatible(c.repoLower, peer.repoLower)) candidateCallers.push(c);
        }
      }

      for (const caller of candidateCallers) {
        const dedupKey = `${peer.lane.agent_id}|${peer.lane.todo_id}|${caller.lane.todo_id}`;
        if (seenInBucket.has(dedupKey)) continue;

        const sameTarget = Boolean(
          caller.lane.target_key && peer.lane.target_key && caller.lane.target_key === peer.lane.target_key,
        );
        const sameDomain = Boolean(
          caller.lane.task_domain && peer.lane.task_domain && caller.lane.task_domain === peer.lane.task_domain,
        );
        const sameRepo = Boolean(caller.repoLower && peer.repoLower && caller.repoLower === peer.repoLower);

        if (kind === "shared_target_collision_risk") {
          const signals: string[] = [];
          if (sameTarget) signals.push("target_key");
          if (precomputedScopesOverlap(caller.scopes, peer.scopes)) signals.push("required_write_scopes");
          if (signals.length === 0) continue;
          seenInBucket.add(dedupKey);
          bucket.push(buildOpportunity(kind, "deconflict_before_edit", peer.lane, caller.lane.todo_id, signals));
        } else if (kind === "peer_verification_needed") {
          if (!(caller.isVerifier || sameDomain || sameRepo)) continue;
          const signals = ["completion_validation_required"];
          if (caller.isVerifier) signals.push("caller_verifier_action_kind");
          if (sameDomain) signals.push("task_domain");
          if (sameRepo) signals.push("task_repository");
          seenInBucket.add(dedupKey);
          bucket.push(buildOpportunity(kind, "offer_independent_verification", peer.lane, caller.lane.todo_id, signals));
        } else if (kind === "peer_unleased_lane_attention") {
          if (!(sameTarget || sameDomain)) continue;
          const signals = ["lease_inactive"];
          if (sameTarget) signals.push("target_key");
          if (sameDomain) signals.push("task_domain");
          seenInBucket.add(dedupKey);
          bucket.push(buildOpportunity(kind, "inspect_peer_status_before_duplicating", peer.lane, caller.lane.todo_id, signals));
        } else {
          if (sameTarget || precomputedScopesOverlap(caller.scopes, peer.scopes)) continue;
          const signals = ["task_domain"];
          if (sameRepo) signals.push("task_repository");
          seenInBucket.add(dedupKey);
          bucket.push(buildOpportunity(kind, "align_with_peer_deliverable", peer.lane, caller.lane.todo_id, signals));
        }
      }

      if (bucket.length >= remaining && cutoff === null) {
        cutoff = { rank: peer.priorityRank, todoId: peer.lane.todo_id };
      }
    }

    if (bucket.length > 0) {
      bucket.sort((a, b) => compareBuiltOpportunities(a, b, peerRankByTodo));
      winners.push(...bucket.slice(0, remaining));
    }
  }
  return winners;
}

function buildOpportunity(
  kind: CollaborationOpportunityKind,
  advisoryAction: CollaborationAdvisoryAction,
  peer: PeerFrontierItem,
  callerTodoId: string | null,
  matchedOn: string[],
): CollaborationOpportunity {
  return {
    opportunity_id: buildOpportunityId(kind, peer.agent_id, peer.todo_id, callerTodoId, matchedOn),
    kind,
    peer_agent_id: peer.agent_id,
    peer_todo_id: peer.todo_id,
    caller_todo_id: callerTodoId,
    matched_on: matchedOn,
    advisory_action: advisoryAction,
    grants_authority: false,
  };
}

/** Deterministically project bounded same-Goal peer frontiers and coordination opportunities. */
export function projectPeerCoordination(
  callerLanes: readonly CallerLaneSummary[],
  peerLanes: readonly PeerFrontierItem[],
): PeerCoordinationProjection {
  const sortedCallers = [...callerLanes].sort((a, b) => a.todo_id.localeCompare(b.todo_id));
  const sortedPeers = [...peerLanes].sort(
    (a, b) => priorityRank(a.priority) - priorityRank(b.priority)
      || a.agent_id.localeCompare(b.agent_id)
      || a.todo_id.localeCompare(b.todo_id),
  );
  const peerRankByTodo = new Map<string, number>();
  for (const lane of sortedPeers) {
    peerRankByTodo.set(lane.todo_id, priorityRank(lane.priority));
  }
  const indexedPeers: IndexedPeer[] = sortedPeers.map((lane) => {
    const repoLower = leaseWriteRepository(lane.task_repository)?.toLowerCase() ?? null;
    const scopes = lane.required_write_scopes.length > 0
      ? comparisonWriteScopes(lane.required_write_scopes)
      : [];
    return {
      lane,
      priorityRank: peerRankByTodo.get(lane.todo_id) ?? 50,
      repoLower,
      scopes,
      scopeRoots: scopes.map(splitScopeRootSegments),
    };
  });
  const peersInOppOrder = [...indexedPeers].sort(
    (a, b) => a.priorityRank - b.priorityRank
      || a.lane.todo_id.localeCompare(b.lane.todo_id)
      || a.lane.agent_id.localeCompare(b.lane.agent_id),
  );

  if (sortedCallers.length === 0) {
    const rawOpps: CollaborationOpportunity[] = [];
    const seen = new Set<string>();
    const addIdleBucket = (kind: "peer_verification_needed" | "peer_unleased_lane_attention") => {
      let cutoff: { rank: number; todoId: string } | null = null;
      const needed = MAX_COLLABORATION_OPPORTUNITIES - rawOpps.length;
      if (needed <= 0) return;
      let added = 0;
      for (const peer of peersInOppOrder) {
        if (cutoff !== null && (peer.priorityRank > cutoff.rank || peer.lane.todo_id !== cutoff.todoId)) break;
        if (kind === "peer_verification_needed" && peer.lane.completion_validation_required) {
          const key = `${kind}|${peer.lane.agent_id}|${peer.lane.todo_id}`;
          if (!seen.has(key)) {
            seen.add(key);
            rawOpps.push(buildOpportunity(
              kind,
              "offer_independent_verification",
              peer.lane,
              null,
              ["completion_validation_required", "idle_caller_discovery"],
            ));
            added += 1;
          }
        } else if (kind === "peer_unleased_lane_attention"
          && peer.lane.lease_active === false && (peer.lane.priority === "P0" || peer.lane.priority === "P1")) {
          const key = `${kind}|${peer.lane.agent_id}|${peer.lane.todo_id}`;
          if (!seen.has(key)) {
            seen.add(key);
            rawOpps.push(buildOpportunity(
              kind,
              "inspect_peer_status_before_duplicating",
              peer.lane,
              null,
              ["lease_inactive", "idle_caller_discovery"],
            ));
            added += 1;
          }
        }
        if (added >= needed && cutoff === null) {
          cutoff = { rank: peer.priorityRank, todoId: peer.lane.todo_id };
        }
      }
    };
    addIdleBucket("peer_verification_needed");
    addIdleBucket("peer_unleased_lane_attention");
    rawOpps.sort((a, b) => compareBuiltOpportunities(a, b, peerRankByTodo));
    return {
      peer_frontiers: sortedPeers.slice(0, MAX_PEER_FRONTIER_ITEMS),
      collaboration_opportunities: rawOpps.slice(0, MAX_COLLABORATION_OPPORTUNITIES),
    };
  }

  const callerIndex = buildCallerIndex(sortedCallers);
  const built = collectBoundedOpportunities(
    peersInOppOrder,
    callerIndex,
    peerRankByTodo,
    MAX_COLLABORATION_OPPORTUNITIES,
  );
  return {
    peer_frontiers: sortedPeers.slice(0, MAX_PEER_FRONTIER_ITEMS),
    collaboration_opportunities: built.slice(0, MAX_COLLABORATION_OPPORTUNITIES),
  };
}

export interface SiblingPeerWorkItem extends JsonObject {
  todo_id: string;
  priority: string;
  claimed_by: string;
  lease_active: boolean | null;
  target_key: string | null;
  title: string;
}

export interface SharedGoalSiblingPeerWorkProjection extends JsonObject {
  schema_version: typeof SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA_VERSION;
  goal_id: string;
  agent_id: string;
  read_only: true;
  grants_authority: false;
  basis_digest: string;
  registered_peer_count: number;
  sibling_peer_count: number;
  total_sibling_open_todos: number;
  leased_sibling_todo_count: number;
  items: SiblingPeerWorkItem[];
  omitted_count: number;
  pull_command: string;
  rendered_guidance: string;
  rendered_signal: string;
}

export interface SiblingPeerWorkSnapshotResult extends JsonObject {
  projection: SharedGoalSiblingPeerWorkProjection | null;
  suppressed_unchanged: boolean;
  basis_digest: string | null;
}

function truncateUtf8Safe(text: string, maxBytes: number): string {
  if (Buffer.byteLength(text, "utf8") <= maxBytes) return text;
  const suffix = "...";
  const suffixBytes = Buffer.byteLength(suffix, "utf8");
  const budget = Math.max(0, maxBytes - suffixBytes);
  const out: string[] = [];
  let used = 0;
  for (const ch of Array.from(text)) {
    const chBytes = Buffer.byteLength(ch, "utf8");
    if (used + chBytes > budget) break;
    out.push(ch);
    used += chBytes;
  }
  return out.join("").trimEnd() + (maxBytes >= suffixBytes ? suffix : "");
}

export function renderSiblingPeerWorkGuidance(
  projection: {
    goal_id?: unknown;
    agent_id?: unknown;
    sibling_peer_count?: unknown;
    total_sibling_open_todos?: unknown;
    items?: unknown;
    pull_command?: unknown;
  } | null,
  options?: { maxBytes?: number },
): string {
  const maxBytes = options?.maxBytes === undefined
    ? SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    : Math.trunc(options.maxBytes);
  if (!projection || typeof projection !== "object" || maxBytes < 160) {
    return "";
  }
  const items = Array.isArray(projection.items) ? projection.items : [];
  if (items.length === 0) return "";
  const goalId = typeof projection.goal_id === "string" ? projection.goal_id.trim() : "";
  const agentId = typeof projection.agent_id === "string" ? projection.agent_id.trim() : "";
  const totalOpen = typeof projection.total_sibling_open_todos === "number" && projection.total_sibling_open_todos > 0
    ? Math.trunc(projection.total_sibling_open_todos)
    : items.length;
  const peerCount = typeof projection.sibling_peer_count === "number" && projection.sibling_peer_count > 0
    ? Math.trunc(projection.sibling_peer_count)
    : 1;
  const pullCommand = typeof projection.pull_command === "string" && projection.pull_command.trim()
    ? projection.pull_command.trim()
    : (goalId && agentId
      ? `loopx shared-goal-alignment --goal-id ${goalId} --agent-id ${agentId} --include-titles`
      : (goalId ? `loopx todo list --goal-id ${goalId} --role agent --status open` : ""));

  const header =
    "Shared-Goal sibling peers own open Todos (read-only; avoid duplicating sibling-claimed work—coordinate via Todo notes/handoff):";

  const makeFooter = (omitted: number, compact: boolean = false): string => {
    if (omitted <= 0) return "";
    if (!compact && pullCommand) {
      return `- (+${omitted} more across ${peerCount} peers; inspect via \`${pullCommand}\`)`;
    }
    return `- (+${omitted} more across ${peerCount} peers)`;
  };

  const lines: string[] = [header];
  let included = 0;
  for (const rawRow of items) {
    if (!rawRow || typeof rawRow !== "object") continue;
    const row = rawRow as Record<string, unknown>;
    const todoId = typeof row.todo_id === "string" ? row.todo_id.trim() : "";
    const owner = typeof row.claimed_by === "string" ? row.claimed_by.trim() : "";
    const priority = typeof row.priority === "string" && row.priority.trim() ? row.priority.trim() : "P2";
    const title = typeof row.title === "string" ? row.title.trim() : "";
    if (!todoId || !owner) continue;
    const leaseTag = row.lease_active === true ? " leased" : "";
    const bullet = title
      ? `- \`${todoId}\` [${priority}] ${owner}${leaseTag}: ${title}`
      : `- \`${todoId}\` [${priority}] ${owner}${leaseTag}`;
    const remaining = Math.max(0, totalOpen - (included + 1));
    const candidateLines = [...lines, bullet];
    const foot = makeFooter(remaining, true);
    if (foot) candidateLines.push(foot);
    if (Buffer.byteLength(candidateLines.join("\n"), "utf8") > maxBytes) {
      if (included === 0) {
        // Ensure at least one truncated item fits when titles are long.
        const reserveFooter = makeFooter(remaining, true);
        const reserveBytes = Buffer.byteLength(header + "\n", "utf8")
          + (reserveFooter ? Buffer.byteLength("\n" + reserveFooter, "utf8") : 0);
        if (maxBytes - reserveBytes >= 32) {
          lines.push(truncateUtf8Safe(bullet, maxBytes - reserveBytes));
          included += 1;
        }
      }
      break;
    }
    lines.push(bullet);
    included += 1;
  }

  if (included === 0) return "";

  const finalOmitted = Math.max(0, totalOpen - included);
  const fullFoot = makeFooter(finalOmitted, false);
  if (fullFoot) {
    if (Buffer.byteLength([...lines, fullFoot].join("\n"), "utf8") <= maxBytes) {
      lines.push(fullFoot);
    } else {
      const shortFoot = makeFooter(finalOmitted, true);
      if (shortFoot && Buffer.byteLength([...lines, shortFoot].join("\n"), "utf8") <= maxBytes) {
        lines.push(shortFoot);
      }
    }
  }
  return truncateUtf8Safe(lines.join("\n"), maxBytes);
}

export function renderSiblingPeerWorkSignal(
  projection: {
    goal_id?: unknown;
    agent_id?: unknown;
    sibling_peer_count?: unknown;
    total_sibling_open_todos?: unknown;
    leased_sibling_todo_count?: unknown;
    pull_command?: unknown;
  } | null,
  options?: { maxBytes?: number },
): string {
  const maxBytes = options?.maxBytes === undefined
    ? SHARED_GOAL_SIBLING_PEER_SIGNAL_MAX_BYTES
    : Math.trunc(options.maxBytes);
  if (!projection || typeof projection !== "object" || maxBytes < 80) {
    return "";
  }
  const totalOpen = typeof projection.total_sibling_open_todos === "number"
    ? Math.trunc(projection.total_sibling_open_todos)
    : 0;
  if (totalOpen <= 0) return "";
  const peerCount = typeof projection.sibling_peer_count === "number" && projection.sibling_peer_count > 0
    ? Math.trunc(projection.sibling_peer_count)
    : 1;
  const leasedCount = typeof projection.leased_sibling_todo_count === "number" && projection.leased_sibling_todo_count >= 0
    ? Math.trunc(projection.leased_sibling_todo_count)
    : 0;
  const goalId = typeof projection.goal_id === "string" ? projection.goal_id.trim() : "";
  const agentId = typeof projection.agent_id === "string" ? projection.agent_id.trim() : "";
  const pullCommand = typeof projection.pull_command === "string" && projection.pull_command.trim()
    ? projection.pull_command.trim()
    : (goalId && agentId
      ? `loopx shared-goal-alignment --goal-id ${goalId} --agent-id ${agentId} --include-titles`
      : "loopx shared-goal-alignment --include-titles");
  const full =
    `Shared-Goal peer activity: ${totalOpen} open Todo(s) across ${peerCount} peer(s) `
    + `(${leasedCount} leased); pull \`${pullCommand}\` before duplicating.`;
  if (Buffer.byteLength(full, "utf8") <= maxBytes) {
    return full;
  }
  const compact =
    `Shared-Goal peer activity: ${totalOpen} open Todo(s) (${leasedCount} leased); pull \`loopx shared-goal-alignment --include-titles\` before duplicating.`;
  return truncateUtf8Safe(compact, maxBytes);
}

export function projectSiblingPeerWorkSnapshot(params: {
  goalId: string;
  agentId: string;
  registeredAgents: readonly string[];
  workItems: readonly JsonObject[];
  observedAt: string;
  maxItems?: number;
  maxTitleChars?: number;
  maxGuidanceBytes?: number;
  seenBasisDigest?: string | null;
}): SiblingPeerWorkSnapshotResult {
  const goalId = params.goalId.trim();
  let callerAgent: string;
  try {
    callerAgent = normalizeTodoAgent(params.agentId, "sibling_peer_work.agent_id");
  } catch {
    return { projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const uniqueRegistered: string[] = [];
  const seenAgents = new Set<string>();
  for (const rawAgent of params.registeredAgents) {
    try {
      const norm = normalizeTodoAgent(rawAgent, "registered_agent");
      if (!seenAgents.has(norm)) {
        seenAgents.add(norm);
        uniqueRegistered.push(norm);
      }
    } catch {
      // Ignore malformed non-canonical entries.
    }
  }
  const maxItems = params.maxItems === undefined
    ? SHARED_GOAL_SIBLING_PEER_WORK_MAX_ITEMS
    : Math.trunc(params.maxItems);
  if (!goalId || maxItems <= 0 || uniqueRegistered.length < 2 || !seenAgents.has(callerAgent)) {
    return { projection: null, suppressed_unchanged: false, basis_digest: null };
  }
  const parsedTime = Date.parse(params.observedAt);
  const now = Number.isFinite(parsedTime) ? new Date(parsedTime) : new Date();
  const maxTitleChars = params.maxTitleChars === undefined
    ? MAX_COMPACT_WORK_TITLE_CHARS
    : Math.max(16, Math.trunc(params.maxTitleChars));
  const maxGuidanceBytes = params.maxGuidanceBytes === undefined
    ? SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    : Math.max(160, Math.trunc(params.maxGuidanceBytes));

  const candidates: SiblingPeerWorkItem[] = [];
  const siblingPeersWithWork = new Set<string>();
  const seenTodoIds = new Set<string>();
  for (const item of params.workItems) {
    if (!item || typeof item !== "object") continue;
    const rawId = typeof item.todo_id === "string" ? item.todo_id.trim().toLowerCase() : "";
    if (!rawId || !TODO_ID_PATTERN.test(rawId) || seenTodoIds.has(rawId)) continue;
    seenTodoIds.add(rawId);
    const status = typeof item.status === "string" && item.status.trim() ? item.status.trim() : "open";
    if (
      status !== "open"
      || item.done === true
      || item.archive_state === "archive"
      || (item.resume_when && item.resume_ready !== true)
    ) {
      continue;
    }
    const taskClass = typeof item.task_class === "string" ? item.task_class.trim().toLowerCase() : "";
    if (taskClass === "continuous_monitor") continue;
    let owner: string;
    try {
      owner = normalizeTodoAgent(item.claimed_by, "claimed_by");
    } catch {
      continue;
    }
    if (!owner || owner === callerAgent) continue;
    siblingPeersWithWork.add(owner);
    const rawPriority = typeof item.priority === "string" ? item.priority.trim().toUpperCase() : "";
    const priority = rawPriority in PRIORITY_RANK ? rawPriority : "P2";
    const leaseActive = evaluatePeerItemLeaseActive(item, now);
    const targetKey = typeof item.target_key === "string" && item.target_key.trim()
      ? item.target_key.trim()
      : null;
    const compactTitle = compactPublicWorkTitle(item.title ?? item.text ?? "", maxTitleChars) ?? "";
    candidates.push({
      todo_id: rawId,
      priority,
      claimed_by: owner,
      lease_active: leaseActive,
      target_key: targetKey,
      title: compactTitle,
    });
  }

  if (candidates.length === 0) {
    return { projection: null, suppressed_unchanged: false, basis_digest: null };
  }

  candidates.sort(
    (a, b) =>
      (a.lease_active === true ? 0 : 1) - (b.lease_active === true ? 0 : 1)
      || (PRIORITY_RANK[a.priority] ?? 99) - (PRIORITY_RANK[b.priority] ?? 99)
      || a.todo_id.localeCompare(b.todo_id),
  );

  const basisPayload = JSON.stringify(
    candidates.map((c) => [c.todo_id, c.claimed_by, c.priority, c.lease_active, c.title]),
  );
  const basisDigest = `sha256:${createHash("sha256").update(basisPayload, "utf8").digest("hex")}`;

  const seenBasis = typeof params.seenBasisDigest === "string" ? params.seenBasisDigest.trim() : "";
  if (seenBasis && seenBasis === basisDigest) {
    return { projection: null, suppressed_unchanged: true, basis_digest: basisDigest };
  }

  const leasedCount = candidates.filter((c) => c.lease_active === true).length;
  const selected = candidates.slice(0, maxItems);
  const pullCommand =
    `loopx shared-goal-alignment --goal-id ${goalId} --agent-id ${callerAgent} --include-titles`;

  const draft = {
    schema_version: SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA_VERSION,
    goal_id: goalId,
    agent_id: callerAgent,
    read_only: true as const,
    grants_authority: false as const,
    basis_digest: basisDigest,
    registered_peer_count: Math.max(0, uniqueRegistered.length - 1),
    sibling_peer_count: siblingPeersWithWork.size,
    total_sibling_open_todos: candidates.length,
    leased_sibling_todo_count: leasedCount,
    items: selected,
    omitted_count: Math.max(0, candidates.length - selected.length),
    pull_command: pullCommand,
  };
  const projection: SharedGoalSiblingPeerWorkProjection = {
    ...draft,
    rendered_guidance: renderSiblingPeerWorkGuidance(draft, { maxBytes: maxGuidanceBytes }),
    rendered_signal: renderSiblingPeerWorkSignal(draft),
  };
  return { projection, suppressed_unchanged: false, basis_digest: basisDigest };
}
