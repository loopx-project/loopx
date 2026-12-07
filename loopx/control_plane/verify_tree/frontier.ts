import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { LOOPX_VERIFY_TREE_PACK } from "./pack_loopx.ts";
import { evaluateVerifyTreeDrift } from "./drift_guard.ts";
import {
  INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION,
  VERIFY_TREE_AUTHORITY_MODES,
  VERIFY_TREE_FRONTIER_SCHEMA_VERSION,
  VERIFY_TREE_GUIDANCE_TRIGGERS,
  type DomainVerifyTreePack,
  type ExternalPackBindingResult,
  type ExternalPackFrontierHealth,
  type IncidentVerifyTreeObligation,
  type VerifyTreeAuthorityMode,
  type VerifyTreeFrontierItem,
  type VerifyTreeFrontierSnapshot,
  type VerifyTreeGuidanceTrigger,
  type VerifyTreeMaturity,
} from "./types.ts";

export const DEFAULT_FRONTIER_MAX_ITEMS = 8;
export const MAX_FRONTIER_ITEMS = 32;

const MATURITY_ORDER: Record<VerifyTreeMaturity, number> = {
  planned_gap: 0,
  candidate_in_review: 1,
  qualified_on_main: 2,
};

const MAINTAINER_CLOSURE_STEPS: readonly string[] = [
  "audit_owning_system_invariant_before_agent_prose",
  "pin_counterexample_in_public_and_mounted_verify_tree",
  "repair_single_ts_owner_contract",
  "verify_mounted_pack_attestation_without_private_leak",
];

const CONSUMER_CLOSURE_STEPS: readonly string[] = [
  "audit_owning_system_invariant_before_agent_prose",
  "pin_counterexample_in_public_unit_or_contract_test",
  "repair_single_ts_owner_contract",
  "request_opaque_attestation_check_without_reading_held_out_sources",
];

export interface VerifyTreeIncidentContext {
  readonly touched_contracts?: readonly string[];
  readonly candidate_node_ids?: readonly string[];
}

export interface ProjectVerifyTreeFrontierOptions {
  readonly pack?: DomainVerifyTreePack;
  readonly externalPackResults?: readonly ExternalPackBindingResult[];
  readonly authorityMode?: VerifyTreeAuthorityMode;
  readonly trigger?: VerifyTreeGuidanceTrigger;
  readonly maxItems?: number;
  readonly incidentContext?: VerifyTreeIncidentContext;
}

function normalizeAuthorityMode(value: unknown): VerifyTreeAuthorityMode {
  if (value === undefined || value === null || value === "") {
    return "adjudicated_consumer";
  }
  if (
    typeof value === "string" &&
    (VERIFY_TREE_AUTHORITY_MODES as readonly string[]).includes(value)
  ) {
    return value as VerifyTreeAuthorityMode;
  }
  throw new EffectRuntimeRequestError(
    `authority_mode must be one of: ${VERIFY_TREE_AUTHORITY_MODES.join(", ")}`,
    "invalid_verify_tree_authority_mode",
  );
}

function normalizeTrigger(value: unknown): VerifyTreeGuidanceTrigger {
  if (value === undefined || value === null || value === "") {
    return "explicit_query";
  }
  if (
    typeof value === "string" &&
    (VERIFY_TREE_GUIDANCE_TRIGGERS as readonly string[]).includes(value)
  ) {
    return value as VerifyTreeGuidanceTrigger;
  }
  throw new EffectRuntimeRequestError(
    `trigger must be one of: ${VERIFY_TREE_GUIDANCE_TRIGGERS.join(", ")}`,
    "invalid_verify_tree_guidance_trigger",
  );
}

function normalizeMaxItems(value: unknown): number {
  if (value === undefined || value === null) return DEFAULT_FRONTIER_MAX_ITEMS;
  if (
    typeof value !== "number" ||
    !Number.isSafeInteger(value) ||
    value < 1 ||
    value > MAX_FRONTIER_ITEMS
  ) {
    throw new EffectRuntimeRequestError(
      `max_items must be an integer between 1 and ${String(MAX_FRONTIER_ITEMS)}`,
      "invalid_verify_tree_frontier_max_items",
    );
  }
  return value;
}

function buildMaturityById(
  pack: DomainVerifyTreePack,
): ReadonlyMap<string, VerifyTreeMaturity> {
  const map = new Map<string, VerifyTreeMaturity>();
  for (const inv of pack.systemInvariants) map.set(inv.id, inv.maturity);
  for (const sub of pack.subsystemBranches) map.set(sub.id, sub.maturity);
  for (const journey of pack.journeys) map.set(journey.id, journey.maturity);
  for (const bench of pack.benchmarks) map.set(bench.id, bench.maturity);
  return map;
}

function countSystemInvariantDependents(
  pack: DomainVerifyTreePack,
): ReadonlyMap<string, number> {
  const counts = new Map<string, number>();
  for (const inv of pack.systemInvariants) counts.set(inv.id, 0);
  const bump = (ids: readonly string[]) => {
    for (const id of ids) counts.set(id, (counts.get(id) ?? 0) + 1);
  };
  for (const journey of pack.journeys) bump(journey.requiresSystemInvariants);
  for (const sub of pack.subsystemBranches) bump(sub.requiresSystemInvariants);
  for (const bench of pack.benchmarks) bump(bench.requiresSystemInvariants);
  return counts;
}

function findUnqualifiedPrerequisites(
  prerequisiteIds: readonly string[],
  maturityById: ReadonlyMap<string, VerifyTreeMaturity>,
): readonly string[] {
  const seen = new Set<string>();
  const blocking: string[] = [];
  for (const id of prerequisiteIds) {
    if (seen.has(id)) continue;
    seen.add(id);
    if (maturityById.get(id) !== "qualified_on_main") {
      blocking.push(id);
    }
  }
  return blocking;
}

function resolveCandidateInvariantIds(
  pack: DomainVerifyTreePack,
  incidentContext: VerifyTreeIncidentContext | undefined,
  gapFrontier: readonly VerifyTreeFrontierItem[],
): readonly string[] {
  const validIds = new Set<string>([
    ...pack.systemInvariants.map((n) => n.id),
    ...pack.subsystemBranches.map((n) => n.id),
    ...pack.journeys.map((n) => n.id),
  ]);
  const selected = new Set<string>();

  for (const explicitId of incidentContext?.candidate_node_ids ?? []) {
    if (validIds.has(explicitId)) selected.add(explicitId);
  }

  const touchedContracts = (incidentContext?.touched_contracts ?? [])
    .map((entry) => entry.trim().replace(/\\/g, "/"))
    .filter(Boolean);
  if (touchedContracts.length > 0) {
    for (const inv of pack.systemInvariants) {
      const owner = inv.ownerContract.replace(/\\/g, "/");
      if (touchedContracts.some((path) => path === owner || path.endsWith(`/${owner}`) || owner.endsWith(`/${path}`))) {
        selected.add(inv.id);
      }
    }
    for (const sub of pack.subsystemBranches) {
      const owner = sub.ownerContract.replace(/\\/g, "/");
      if (touchedContracts.some((path) => path === owner || path.endsWith(`/${owner}`) || owner.endsWith(`/${path}`))) {
        selected.add(sub.id);
      }
    }
  }

  if (selected.size === 0) {
    for (const item of gapFrontier) {
      if (item.kind === "system_invariant") {
        selected.add(item.node_id);
        if (selected.size >= 3) break;
      }
    }
  }
  return [...selected].sort();
}

/**
 * Pure, domain-neutral projection of the actionable VerifyTree frontier for any
 * mounted `DomainVerifyTreePack` (LoopX self-hosting or external BYOC vertical pack).
 *
 * Enforces:
 * - Global Meta-Invariant M1 (Behavior-Before-Efficiency): unqualified System Invariants
 *   rank above product journeys, and benchmarks remain blocked until their hard prerequisites
 *   reach `qualified_on_main`.
 * - Global Meta-Invariant M3 (Hard Write-Boundary Isolation): defaults fail-closed to
 *   `adjudicated_consumer` (`can_mutate_adjudicating_packs = false`) unless the caller
 *   holds explicit `pack_maintainer` authority.
 * - Strict Public/Private Boundary: projects only public-safe external pack status
 *   (pack_id, tier, status, suite_count, empty_pack_gap) with zero private paths or suite names.
 */
export function projectVerifyTreeFrontier(
  options: ProjectVerifyTreeFrontierOptions = {},
): VerifyTreeFrontierSnapshot {
  const pack = options.pack ?? LOOPX_VERIFY_TREE_PACK;
  const authorityMode = normalizeAuthorityMode(options.authorityMode);
  const trigger = normalizeTrigger(options.trigger);
  const maxItems = normalizeMaxItems(options.maxItems);

  const maturityById = buildMaturityById(pack);
  const dependentCounts = countSystemInvariantDependents(pack);
  const candidates: VerifyTreeFrontierItem[] = [];

  for (const inv of pack.systemInvariants) {
    if (inv.maturity === "qualified_on_main") continue;
    candidates.push({
      node_id: inv.id,
      kind: "system_invariant",
      title: inv.title,
      maturity: inv.maturity,
      owner_contract: inv.ownerContract,
      counterexample: inv.counterexample,
      m1_priority_rank: 1,
      m1_unblocked: true,
      blocking_prerequisite_ids: [],
      dependent_journey_count: dependentCounts.get(inv.id) ?? 0,
    });
  }

  for (const sub of pack.subsystemBranches) {
    if (sub.maturity === "qualified_on_main") continue;
    const blocking = findUnqualifiedPrerequisites(
      [...sub.requiresSystemInvariants, ...(sub.efficiencyGate?.hardPrerequisiteIds ?? [])],
      maturityById,
    );
    const unblocked = blocking.length === 0;
    candidates.push({
      node_id: sub.id,
      kind: "subsystem_branch",
      title: sub.title,
      maturity: sub.maturity,
      owner_contract: sub.ownerContract,
      counterexample: sub.counterexample,
      m1_priority_rank: unblocked ? 2 : 4,
      m1_unblocked: unblocked,
      blocking_prerequisite_ids: blocking,
      dependent_journey_count: sub.parentJourneyIds.length,
    });
  }

  for (const journey of pack.journeys) {
    if (journey.maturity === "qualified_on_main") continue;
    const blocking = findUnqualifiedPrerequisites(
      [...journey.requiresSystemInvariants, ...(journey.efficiencyGate?.hardPrerequisiteIds ?? [])],
      maturityById,
    );
    const unblocked = blocking.length === 0;
    candidates.push({
      node_id: journey.id,
      kind: "journey",
      title: journey.title,
      maturity: journey.maturity,
      owner_contract: null,
      counterexample: journey.counterexample,
      m1_priority_rank: unblocked ? 2 : 4,
      m1_unblocked: unblocked,
      blocking_prerequisite_ids: blocking,
      dependent_journey_count: 0,
    });
  }

  for (const bench of pack.benchmarks) {
    if (bench.maturity === "qualified_on_main") continue;
    const blocking = findUnqualifiedPrerequisites(
      [...bench.requiresSystemInvariants, ...bench.efficiencyGate.hardPrerequisiteIds],
      maturityById,
    );
    const unblocked = blocking.length === 0;
    candidates.push({
      node_id: bench.id,
      kind: "benchmark",
      title: bench.title,
      maturity: bench.maturity,
      owner_contract: null,
      counterexample: bench.counterexample,
      m1_priority_rank: unblocked ? 3 : 5,
      m1_unblocked: unblocked,
      blocking_prerequisite_ids: blocking,
      dependent_journey_count: 0,
    });
  }

  candidates.sort((a, b) => {
    if (a.m1_priority_rank !== b.m1_priority_rank) {
      return a.m1_priority_rank - b.m1_priority_rank;
    }
    const maturityDelta = MATURITY_ORDER[a.maturity] - MATURITY_ORDER[b.maturity];
    if (maturityDelta !== 0) return maturityDelta;
    if (a.dependent_journey_count !== b.dependent_journey_count) {
      return b.dependent_journey_count - a.dependent_journey_count;
    }
    return a.node_id.localeCompare(b.node_id);
  });

  const externalPackHealth: ExternalPackFrontierHealth[] = (
    options.externalPackResults ?? []
  ).map((result) => ({
    pack_id: result.pack_id,
    tier: result.tier,
    status: result.status,
    suite_count: typeof result.suite_count === "number" ? result.suite_count : null,
    empty_pack_gap: result.suite_count === 0,
    maintainer_action_eligible: authorityMode === "pack_maintainer",
  }));

  const returnedFrontier = candidates.slice(0, maxItems);
  const canMutateAdjudicatingPacks = authorityMode === "pack_maintainer";
  const incidentObligation: IncidentVerifyTreeObligation | null =
    trigger === "explicit_query"
      ? null
      : {
          schema_version: INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION,
          trigger,
          diagnose_layer_first: "control_plane_before_agent_prose",
          write_boundary_mode: authorityMode,
          can_mutate_adjudicating_packs: canMutateAdjudicatingPacks,
          candidate_invariant_ids: resolveCandidateInvariantIds(
            pack,
            options.incidentContext,
            candidates,
          ),
          required_closure_steps: canMutateAdjudicatingPacks
            ? MAINTAINER_CLOSURE_STEPS
            : CONSUMER_CLOSURE_STEPS,
        };

  return {
    schema_version: VERIFY_TREE_FRONTIER_SCHEMA_VERSION,
    pack_id: pack.packId,
    pack_version: pack.packVersion,
    zero_egress_required: pack.zeroEgressRequired,
    authority_mode: authorityMode,
    trigger,
    m1_behavior_before_efficiency_active: candidates.some(
      (item) => item.kind === "system_invariant" || !item.m1_unblocked,
    ),
    total_gap_count: candidates.length,
    returned_gap_count: returnedFrontier.length,
    gap_frontier: returnedFrontier,
    external_pack_health: externalPackHealth,
    incident_obligation: incidentObligation,
  };
}

function optionalStringArray(value: unknown, label: string): readonly string[] | undefined {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) {
    throw new EffectRuntimeRequestError(
      `${label} must be an array of strings`,
      "invalid_verify_tree_frontier_request",
    );
  }
  return value as string[];
}

/**
 * Effect-runtime handler entry for `"verify_tree.frontier.project"`.
 * Resolves mounted external pack health (when `inspect_external_packs` is true)
 * through `evaluateVerifyTreeDrift` without leaking any private paths or suite names.
 */
export function projectVerifyTreeFrontierFromRuntime(
  params: JsonObject,
): JsonObject {
  const authorityMode = normalizeAuthorityMode(params.authority_mode);
  const trigger = normalizeTrigger(params.trigger);
  const maxItems = normalizeMaxItems(params.max_items);
  const inspectExternal = params.inspect_external_packs === true;
  const repoRoot =
    typeof params.repo_root === "string" && params.repo_root.trim()
      ? params.repo_root.trim()
      : undefined;
  const touchedContracts = optionalStringArray(
    params.touched_contracts,
    "touched_contracts",
  );
  const candidateNodeIds = optionalStringArray(
    params.candidate_node_ids,
    "candidate_node_ids",
  );

  let externalPackResults: readonly ExternalPackBindingResult[] = [];
  if (inspectExternal) {
    const drift = evaluateVerifyTreeDrift({
      pack: LOOPX_VERIFY_TREE_PACK,
      checkRepoFilesystem: false,
      repoRoot,
      env: process.env,
    });
    externalPackResults = drift.externalPackBindings;
  }

  return projectVerifyTreeFrontier({
    pack: LOOPX_VERIFY_TREE_PACK,
    externalPackResults,
    authorityMode,
    trigger,
    maxItems,
    incidentContext:
      touchedContracts || candidateNodeIds
        ? {
            touched_contracts: touchedContracts,
            candidate_node_ids: candidateNodeIds,
          }
        : undefined,
  }) as unknown as JsonObject;
}
