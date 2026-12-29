/**
 * Unified TypeScript DomainCapability contract (`loopx_domain_capability_contract_v0`)
 * over LoopX's 10% State Microkernel, converged directly with `DomainPackManifest`
 * (`loopx_domain_pack_manifest_v0`).
 *
 * Implements the four standard domain-capability facets:
 * 1. Compact, public-safe `DomainState` stream & stable-key boundary specification
 * 2. Non-escalating `KernelTransitionProposal` translation into the 4 microkernel primitives
 *    (`advancement_task`, `continuous_monitor`, `user_gate`, `no_followup`)
 * 3. Declarative mounting of `AcceptanceTree` (`GateNode` M1 + `MetricNode` ratchet)
 *    and the four non-neuroscientific methodology operators
 * 4. Read-only frontstage projection (`writes_source_state: false`) & bounded
 *    `AgentContextProvider` contributions
 *
 * Adopts Cordis-inspired declarative `inject` dependency vectors and LIFO disposable
 * activation scopes while strictly forbidding shared mutable kernel `Context` access
 * and external Core dependencies (`SYS-1`..`SYS-6`).
 */

import {
  AGENT_CONTEXT_PHASES,
  type AgentContextPhase,
  type AgentContextProvider,
} from "../agent_context.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import {
  DOMAIN_PACK_CAPABILITY_KINDS,
  DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
  DOMAIN_PACK_SIDE_EFFECT_MODES,
  EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
  findForbiddenLocalPathKey,
  isSafeRelativeEntrypoint,
  qualifyDomainPackExecution,
  validateDomainPackManifest,
  type DomainPackAuthorityPolicy,
  type DomainPackByocPolicy,
  type DomainPackCapabilityDecl,
  type DomainPackCapabilityKind,
  type DomainPackExternalEventLedgerPolicy,
  type DomainPackManifestValidationResult,
  type DomainPackQualificationInput,
  type DomainPackQualificationReceipt,
  type DomainPackSideEffectMode,
  type DomainPackVerifyTreeBinding,
} from "./manifest.ts";

export const DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION =
  "loopx_domain_capability_contract_v0" as const;
export const DOMAIN_CAPABILITY_CATALOG_SCHEMA_VERSION =
  "loopx_domain_capability_catalog_v0" as const;
export const DOMAIN_TRANSITION_BATCH_SCHEMA_VERSION =
  "loopx_domain_transition_batch_v0" as const;
export const DOMAIN_FRONTSTAGE_PROJECTION_SCHEMA_VERSION =
  "loopx_domain_frontstage_projection_v0" as const;

export type DomainCapabilityAutonomyCeiling =
  | "suggest_only"
  | "advisory"
  | "delivery";

const AUTONOMY_CEILINGS: ReadonlySet<string> = new Set([
  "suggest_only",
  "advisory",
  "delivery",
]);

const SIDE_EFFECT_RANK: Readonly<Record<DomainPackSideEffectMode, number>> = {
  read_only: 0,
  workspace_write: 1,
  external_gated: 2,
};

/**
 * Canonical non-neuroscientific methodology operators (+ companion stage operators)
 * mountable by a DomainCapability over `AcceptanceTree` and `Explore` findings.
 */
export type ScientificOperatorId =
  | "scoped_yardstick_fidelity"
  | "counterfactual_continuation"
  | "checkpoint_ratchet"
  | "evolutionary_population"
  | "trajectory_plateau"
  | "budgeted_continuation";

const KNOWN_SCIENTIFIC_OPERATORS: ReadonlySet<string> = new Set([
  "scoped_yardstick_fidelity",
  "counterfactual_continuation",
  "checkpoint_ratchet",
  "evolutionary_population",
  "trajectory_plateau",
  "budgeted_continuation",
]);

/**
 * Kernel authority fields that no DomainCapability operation, DomainState row,
 * or transition proposal may ever mint or override (`SYS-1`..`SYS-4`).
 */
export const FORBIDDEN_KERNEL_AUTHORITY_KEYS: ReadonlySet<string> = new Set([
  "should_run",
  "normal_delivery_allowed",
  "lease_granted",
  "lease_epoch",
  "gate_override",
  "admin_bypass",
  "execution_authorized",
]);

/**
 * Private/raw payload and kernel-ownership fields excluded from compact `DomainState`.
 */
export const BASELINE_FORBIDDEN_DOMAIN_STATE_FIELDS: readonly string[] = [
  "api_key",
  "claimed_by",
  "credential",
  "credentials",
  "lease_epoch",
  "local_path",
  "password",
  "private_locator",
  "quota_allowance",
  "raw_content",
  "raw_log",
  "raw_provider_payload",
  "secret",
  "task_lease",
  "todo_id",
  "turn_instance_id",
];

const IDENTIFIER_RE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/i;
const SCOPED_KEY_RE = /^[a-z0-9][a-z0-9_.:/@#-]{0,191}$/i;
const SEMVER_RE = /^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-z0-9.-]+)?$/i;
const MAX_TRANSITION_PROPOSALS = 64;
const MAX_FRONTSTAGE_BYTES = 16_384;

export interface DomainCapabilityInjectSpec {
  readonly runtime_capabilities: readonly string[];
  readonly scientific_operators: readonly ScientificOperatorId[];
  readonly context_phases: readonly AgentContextPhase[];
}

export interface DomainStateStreamSpec {
  readonly stream_ids: readonly string[];
  readonly stable_key_fields: readonly string[];
  readonly idempotency_fingerprint_field: string | null;
  readonly additional_forbidden_fields?: readonly string[];
}

export interface DomainScientificOperatorBinding {
  readonly operator_id: ScientificOperatorId;
  readonly opcode: string;
  readonly output_schema_version: string;
  readonly summary: string;
}

export interface DomainAcceptanceTreeBinding {
  readonly gate_prerequisite_policy:
    | "m1_behavior_before_efficiency"
    | "boolean_gates_only"
    | "advisory_only";
  readonly metric_ratchet_policy:
    | "incumbent_monotonic_ratchet"
    | "not_applicable";
  readonly owner_gate_on_relaxation: true;
}

export interface AdvancementTaskProposal {
  readonly proposal_kind: "advancement_task";
  readonly target_key: string;
  readonly action_kind: string;
  readonly summary: string;
  readonly required_write_scopes: readonly string[];
  readonly required_capabilities: readonly string[];
}

export interface ContinuousMonitorProposal {
  readonly proposal_kind: "continuous_monitor";
  readonly target_key: string;
  readonly action_kind: string;
  readonly monitor_operation:
    | "add"
    | "observe"
    | "reactivate"
    | "complete"
    | "unchanged";
  readonly cadence: string | null;
  readonly result_hash: string | null;
  readonly material_change: boolean;
  readonly summary: string;
}

export interface UserGateProposal {
  readonly proposal_kind: "user_gate";
  readonly decision_scope: string;
  readonly blocking_reason: string;
  readonly verification_check: string;
}

export interface NoFollowupProposal {
  readonly proposal_kind: "no_followup";
  readonly reason_code: string;
  readonly evidence_summary: string;
}

export type KernelTransitionProposal =
  | AdvancementTaskProposal
  | ContinuousMonitorProposal
  | UserGateProposal
  | NoFollowupProposal;

export interface DomainTransitionProposalBatch {
  readonly schema_version: typeof DOMAIN_TRANSITION_BATCH_SCHEMA_VERSION;
  readonly capability_id: string;
  readonly pack_id: string;
  readonly proposals: readonly KernelTransitionProposal[];
  readonly grants_goal_authority: false;
  readonly grants_merge_authority: false;
  readonly grants_execution_authority: false;
}

export interface DomainFrontstageProjection {
  readonly schema_version: typeof DOMAIN_FRONTSTAGE_PROJECTION_SCHEMA_VERSION;
  readonly capability_id: string;
  readonly pack_id: string;
  readonly status_label: string;
  readonly headline: string;
  readonly metrics: Readonly<Record<string, string | number | boolean | null>>;
  readonly highlights: readonly string[];
  readonly writes_source_state: false;
  readonly creates_parallel_state_machine: false;
  readonly external_reads_performed: false;
  readonly external_writes_performed: false;
}

export type DomainCapabilityOperationHandler = (
  params: JsonObject,
) => unknown | Promise<unknown>;

export interface DomainCapabilityOperation {
  readonly opcode: string;
  readonly side_effect: DomainPackSideEffectMode;
  readonly summary: string;
  readonly handler: DomainCapabilityOperationHandler;
}

export interface DomainCapabilityDefinition {
  readonly capability_id: string;
  readonly pack_id: string;
  readonly version: string;
  readonly title: string;
  readonly kind: DomainPackCapabilityKind;
  readonly entrypoint: string;
  readonly autonomy_ceiling: DomainCapabilityAutonomyCeiling;
  readonly side_effect: DomainPackSideEffectMode;
  readonly requires_network: boolean;
  readonly inject: DomainCapabilityInjectSpec;
  readonly domain_state: DomainStateStreamSpec;
  readonly operations: readonly DomainCapabilityOperation[];
  readonly scientific_operators?: readonly DomainScientificOperatorBinding[];
  readonly acceptance_tree_binding?: DomainAcceptanceTreeBinding;
  readonly context_providers?: readonly AgentContextProvider[];
  readonly propose_transitions: (
    observation: JsonObject,
  ) => readonly KernelTransitionProposal[] | Promise<readonly KernelTransitionProposal[]>;
  readonly project_frontstage: (
    observation: JsonObject,
  ) =>
    | Omit<
        DomainFrontstageProjection,
        | "schema_version"
        | "capability_id"
        | "pack_id"
        | "writes_source_state"
        | "creates_parallel_state_machine"
        | "external_reads_performed"
        | "external_writes_performed"
      >
    | Promise<
        Omit<
          DomainFrontstageProjection,
          | "schema_version"
          | "capability_id"
          | "pack_id"
          | "writes_source_state"
          | "creates_parallel_state_machine"
          | "external_reads_performed"
          | "external_writes_performed"
        >
      >;
  readonly on_activate_scope?: () => (() => void | Promise<void>) | void;
}

export interface DomainCapabilitySummary {
  readonly schema_version: typeof DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION;
  readonly capability_id: string;
  readonly pack_id: string;
  readonly version: string;
  readonly title: string;
  readonly kind: DomainPackCapabilityKind;
  readonly entrypoint: string;
  readonly autonomy_ceiling: DomainCapabilityAutonomyCeiling;
  readonly side_effect: DomainPackSideEffectMode;
  readonly requires_network: boolean;
  readonly inject: DomainCapabilityInjectSpec;
  readonly domain_state: {
    readonly stream_ids: readonly string[];
    readonly stable_key_fields: readonly string[];
    readonly idempotency_fingerprint_field: string | null;
    readonly forbidden_fields: readonly string[];
  };
  readonly opcodes: readonly string[];
  readonly scientific_operator_ids: readonly ScientificOperatorId[];
  readonly acceptance_tree_binding: DomainAcceptanceTreeBinding | null;
  readonly context_hook_ids: readonly string[];
  readonly grants_goal_authority: false;
  readonly grants_merge_authority: false;
}

export interface DomainCapabilityScopeActivation {
  readonly active_capability_ids: readonly string[];
  readonly inactive: ReadonlyArray<{
    readonly capability_id: string;
    readonly reason: "missing_runtime_capability";
    readonly missing_capabilities: readonly string[];
  }>;
  readonly disposed: () => boolean;
  readonly dispose: () => Promise<void>;
}

function fail(message: string, code = "domain_capability_contract_violation"): never {
  throw new EffectRuntimeRequestError(message, code);
}

function requireIdentifier(value: unknown, label: string): string {
  const text = requireNonEmptyString(value, label).trim();
  if (!IDENTIFIER_RE.test(text)) {
    fail(`${label} must match ${IDENTIFIER_RE.source}`);
  }
  return text;
}

function requireScopedKey(value: unknown, label: string): string {
  const text = requireNonEmptyString(value, label).trim();
  if (!SCOPED_KEY_RE.test(text) || text.includes("..") || text.includes("//")) {
    fail(`${label} must be a safe public scoped key without path traversal or URLs`);
  }
  return text;
}

/**
 * Recursively verifies that a capability operation return value or transition batch
 * never smuggles kernel authority overrides (`SYS-1`..`SYS-4`) or positive authority grants.
 */
export function assertNonEscalatingCapabilityOutput(
  value: unknown,
  contextLabel: string,
  depth = 0,
): void {
  if (depth > 16) {
    fail(`${contextLabel} exceeds maximum output nesting depth (16)`);
  }
  if (value === null || value === undefined || typeof value !== "object") {
    return;
  }
  if (Array.isArray(value)) {
    for (let index = 0; index < value.length; index += 1) {
      assertNonEscalatingCapabilityOutput(
        value[index],
        `${contextLabel}[${String(index)}]`,
        depth + 1,
      );
    }
    return;
  }
  const record = value as Record<string, unknown>;
  for (const [key, child] of Object.entries(record)) {
    if (FORBIDDEN_KERNEL_AUTHORITY_KEYS.has(key) && child !== false) {
      fail(
        `${contextLabel} attempted to emit forbidden kernel authority key '${key}'`,
        "domain_capability_authority_escalation",
      );
    }
    if (
      (key === "grants_goal_authority" ||
        key === "grants_merge_authority" ||
        key === "grants_execution_authority" ||
        key === "merge_authorized" ||
        key === "dismissal_authorized") &&
      child !== false
    ) {
      fail(
        `${contextLabel} attempted to escalate '${key}' to non-false`,
        "domain_capability_authority_escalation",
      );
    }
    assertNonEscalatingCapabilityOutput(
      child,
      `${contextLabel}.${key}`,
      depth + 1,
    );
  }
}

function validateProposal(
  proposal: KernelTransitionProposal,
  capabilityId: string,
  index: number,
): KernelTransitionProposal {
  const label = `${capabilityId}.proposals[${String(index)}]`;
  if (!proposal || typeof proposal !== "object" || Array.isArray(proposal)) {
    fail(`${label} must be an object`);
  }
  assertNonEscalatingCapabilityOutput(proposal, label);
  switch (proposal.proposal_kind) {
    case "advancement_task": {
      const targetKey = requireScopedKey(proposal.target_key, `${label}.target_key`);
      const actionKind = requireIdentifier(proposal.action_kind, `${label}.action_kind`);
      const summary = requireNonEmptyString(proposal.summary, `${label}.summary`).trim();
      if (!Array.isArray(proposal.required_write_scopes)) {
        fail(`${label}.required_write_scopes must be an array`);
      }
      if (!Array.isArray(proposal.required_capabilities)) {
        fail(`${label}.required_capabilities must be an array`);
      }
      return {
        proposal_kind: "advancement_task",
        target_key: targetKey,
        action_kind: actionKind,
        summary,
        required_write_scopes: proposal.required_write_scopes.map((s, idx) =>
          requireNonEmptyString(s, `${label}.required_write_scopes[${String(idx)}]`).trim(),
        ),
        required_capabilities: proposal.required_capabilities.map((c, idx) =>
          requireIdentifier(c, `${label}.required_capabilities[${String(idx)}]`),
        ),
      };
    }
    case "continuous_monitor": {
      const targetKey = requireScopedKey(proposal.target_key, `${label}.target_key`);
      const actionKind = requireIdentifier(proposal.action_kind, `${label}.action_kind`);
      const validOps = new Set([
        "add",
        "observe",
        "reactivate",
        "complete",
        "unchanged",
      ]);
      if (!validOps.has(proposal.monitor_operation)) {
        fail(`${label}.monitor_operation is invalid`);
      }
      if (typeof proposal.material_change !== "boolean") {
        fail(`${label}.material_change must be a boolean`);
      }
      return {
        proposal_kind: "continuous_monitor",
        target_key: targetKey,
        action_kind: actionKind,
        monitor_operation: proposal.monitor_operation,
        cadence:
          proposal.cadence === null
            ? null
            : requireNonEmptyString(proposal.cadence, `${label}.cadence`).trim(),
        result_hash:
          proposal.result_hash === null
            ? null
            : requireIdentifier(proposal.result_hash, `${label}.result_hash`),
        material_change: proposal.material_change,
        summary: requireNonEmptyString(proposal.summary, `${label}.summary`).trim(),
      };
    }
    case "user_gate": {
      return {
        proposal_kind: "user_gate",
        decision_scope: requireScopedKey(
          proposal.decision_scope,
          `${label}.decision_scope`,
        ),
        blocking_reason: requireNonEmptyString(
          proposal.blocking_reason,
          `${label}.blocking_reason`,
        ).trim(),
        verification_check: requireNonEmptyString(
          proposal.verification_check,
          `${label}.verification_check`,
        ).trim(),
      };
    }
    case "no_followup": {
      return {
        proposal_kind: "no_followup",
        reason_code: requireIdentifier(proposal.reason_code, `${label}.reason_code`),
        evidence_summary: requireNonEmptyString(
          proposal.evidence_summary,
          `${label}.evidence_summary`,
        ).trim(),
      };
    }
    default:
      return fail(`${label}.proposal_kind is unsupported`);
  }
}

export function validateDomainCapabilityDefinition(
  definition: DomainCapabilityDefinition,
): DomainCapabilityDefinition {
  const capId = requireIdentifier(definition.capability_id, "capability_id");
  requireIdentifier(definition.pack_id, `${capId}.pack_id`);
  if (!SEMVER_RE.test(definition.version.trim())) {
    fail(`${capId}.version must be a semantic version string`);
  }
  const title = requireNonEmptyString(definition.title, `${capId}.title`).trim();
  if (title.length > 160 || /https?:\/\//i.test(title)) {
    fail(`${capId}.title must be <= 160 chars without URLs`);
  }
  if (!(DOMAIN_PACK_CAPABILITY_KINDS as readonly string[]).includes(definition.kind)) {
    fail(`${capId}.kind must be a valid DomainPackCapabilityKind`);
  }
  if (!isSafeRelativeEntrypoint(definition.entrypoint)) {
    fail(`${capId}.entrypoint must be a safe repository-relative path`);
  }
  if (!AUTONOMY_CEILINGS.has(definition.autonomy_ceiling)) {
    fail(`${capId}.autonomy_ceiling must be suggest_only, advisory, or delivery`);
  }
  if (
    !(DOMAIN_PACK_SIDE_EFFECT_MODES as readonly string[]).includes(
      definition.side_effect,
    )
  ) {
    fail(`${capId}.side_effect must be a valid DomainPackSideEffectMode`);
  }
  if (
    definition.autonomy_ceiling === "suggest_only" &&
    definition.side_effect !== "read_only"
  ) {
    fail(`${capId} with autonomy_ceiling=suggest_only must declare side_effect=read_only`);
  }
  if (typeof definition.requires_network !== "boolean") {
    fail(`${capId}.requires_network must be a boolean`);
  }

  for (const rc of definition.inject.runtime_capabilities) {
    requireIdentifier(rc, `${capId}.inject.runtime_capabilities`);
  }
  for (const opId of definition.inject.scientific_operators) {
    if (!KNOWN_SCIENTIFIC_OPERATORS.has(opId)) {
      fail(`${capId}.inject.scientific_operators contains unknown operator '${String(opId)}'`);
    }
  }
  for (const phase of definition.inject.context_phases) {
    if (!(AGENT_CONTEXT_PHASES as readonly string[]).includes(phase)) {
      fail(`${capId}.inject.context_phases contains invalid phase '${String(phase)}'`);
    }
  }

  if (
    !Array.isArray(definition.domain_state.stream_ids) ||
    definition.domain_state.stream_ids.length === 0
  ) {
    fail(`${capId}.domain_state.stream_ids must be non-empty`);
  }
  for (const streamId of definition.domain_state.stream_ids) {
    requireIdentifier(streamId, `${capId}.domain_state.stream_ids`);
  }
  if (
    !Array.isArray(definition.domain_state.stable_key_fields) ||
    definition.domain_state.stable_key_fields.length === 0
  ) {
    fail(`${capId}.domain_state.stable_key_fields must be non-empty`);
  }
  for (const keyField of definition.domain_state.stable_key_fields) {
    const cleanKey = requireIdentifier(
      keyField,
      `${capId}.domain_state.stable_key_fields`,
    );
    if (
      BASELINE_FORBIDDEN_DOMAIN_STATE_FIELDS.includes(cleanKey) ||
      FORBIDDEN_KERNEL_AUTHORITY_KEYS.has(cleanKey)
    ) {
      fail(
        `${capId}.domain_state.stable_key_fields cannot duplicate kernel/private field '${cleanKey}'`,
      );
    }
  }

  if (!Array.isArray(definition.operations) || definition.operations.length === 0) {
    fail(`${capId}.operations must declare at least one bounded operation`);
  }
  const seenOpcodes = new Set<string>();
  for (const op of definition.operations) {
    const opcode = requireIdentifier(op.opcode, `${capId}.operations.opcode`);
    if (seenOpcodes.has(opcode)) {
      fail(`${capId}.operations declares duplicate opcode '${opcode}'`);
    }
    seenOpcodes.add(opcode);
    if (
      !(DOMAIN_PACK_SIDE_EFFECT_MODES as readonly string[]).includes(op.side_effect)
    ) {
      fail(`${capId}.operations[${opcode}].side_effect is invalid`);
    }
    const opSideEffect = op.side_effect as DomainPackSideEffectMode;
    const capSideEffect = definition.side_effect as DomainPackSideEffectMode;
    if (SIDE_EFFECT_RANK[opSideEffect] > SIDE_EFFECT_RANK[capSideEffect]) {
      fail(
        `${capId}.operations[${opcode}].side_effect '${opSideEffect}' exceeds capability ceiling '${capSideEffect}'`,
        "domain_capability_authority_escalation",
      );
    }
    if (typeof op.handler !== "function") {
      fail(`${capId}.operations[${opcode}].handler must be a function`);
    }
  }

  if (definition.scientific_operators) {
    const seenSci = new Set<string>();
    for (const binding of definition.scientific_operators) {
      if (!KNOWN_SCIENTIFIC_OPERATORS.has(binding.operator_id)) {
        fail(`${capId}.scientific_operators contains unknown '${String(binding.operator_id)}'`);
      }
      if (seenSci.has(binding.operator_id)) {
        fail(`${capId}.scientific_operators duplicates '${binding.operator_id}'`);
      }
      seenSci.add(binding.operator_id);
      const boundOpcode = requireIdentifier(
        binding.opcode,
        `${capId}.scientific_operators.opcode`,
      );
      if (!seenOpcodes.has(boundOpcode)) {
        fail(
          `${capId}.scientific_operators[${binding.operator_id}] references undeclared opcode '${boundOpcode}'`,
        );
      }
      requireIdentifier(
        binding.output_schema_version,
        `${capId}.scientific_operators.output_schema_version`,
      );
    }
  }

  if (definition.acceptance_tree_binding) {
    if (definition.acceptance_tree_binding.owner_gate_on_relaxation !== true) {
      fail(`${capId}.acceptance_tree_binding must enforce owner_gate_on_relaxation=true`);
    }
  }

  return definition;
}

export interface SynthesizeDomainPackManifestOptions {
  readonly pack_id: string;
  readonly pack_version: string;
  readonly title: string;
  readonly verify_tree_pack?: DomainPackVerifyTreeBinding;
  readonly external_event_ledger?: DomainPackExternalEventLedgerPolicy;
  readonly byoc_policy?: DomainPackByocPolicy;
  readonly authority_policy?: DomainPackAuthorityPolicy;
}

export class DomainCapabilityRegistry {
  readonly #byId = new Map<string, DomainCapabilityDefinition>();
  readonly #byOpcode = new Map<
    string,
    { capability: DomainCapabilityDefinition; operation: DomainCapabilityOperation }
  >();

  constructor(definitions: readonly DomainCapabilityDefinition[]) {
    for (const raw of definitions) {
      const validated = validateDomainCapabilityDefinition(raw);
      if (this.#byId.has(validated.capability_id)) {
        fail(`duplicate DomainCapability '${validated.capability_id}'`);
      }
      for (const op of validated.operations) {
        const prior = this.#byOpcode.get(op.opcode);
        if (prior) {
          fail(
            `duplicate opcode '${op.opcode}' between '${prior.capability.capability_id}' and '${validated.capability_id}'`,
          );
        }
      }
      this.#byId.set(validated.capability_id, validated);
      for (const op of validated.operations) {
        this.#byOpcode.set(op.opcode, { capability: validated, operation: op });
      }
    }
  }

  capabilityIds(): string[] {
    return [...this.#byId.keys()];
  }

  opcodes(): string[] {
    return [...this.#byOpcode.keys()];
  }

  get(capabilityId: string): DomainCapabilityDefinition {
    const found = this.#byId.get(capabilityId.trim());
    if (!found) {
      fail(`unknown DomainCapability '${capabilityId}'`, "unknown_domain_capability");
    }
    return found;
  }

  summaries(packIdFilter?: string): DomainCapabilitySummary[] {
    const items: DomainCapabilitySummary[] = [];
    for (const def of this.#byId.values()) {
      if (packIdFilter && def.pack_id !== packIdFilter) continue;
      const forbiddenSet = new Set<string>([
        ...BASELINE_FORBIDDEN_DOMAIN_STATE_FIELDS,
        ...(def.domain_state.additional_forbidden_fields ?? []),
      ]);
      items.push({
        schema_version: DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION,
        capability_id: def.capability_id,
        pack_id: def.pack_id,
        version: def.version,
        title: def.title,
        kind: def.kind,
        entrypoint: def.entrypoint,
        autonomy_ceiling: def.autonomy_ceiling,
        side_effect: def.side_effect,
        requires_network: def.requires_network,
        inject: {
          runtime_capabilities: [...def.inject.runtime_capabilities],
          scientific_operators: [...def.inject.scientific_operators],
          context_phases: [...def.inject.context_phases],
        },
        domain_state: {
          stream_ids: [...def.domain_state.stream_ids],
          stable_key_fields: [...def.domain_state.stable_key_fields],
          idempotency_fingerprint_field:
            def.domain_state.idempotency_fingerprint_field,
          forbidden_fields: [...forbiddenSet].sort(),
        },
        opcodes: def.operations.map((op) => op.opcode),
        scientific_operator_ids: (def.scientific_operators ?? []).map(
          (op) => op.operator_id,
        ),
        acceptance_tree_binding: def.acceptance_tree_binding ?? null,
        context_hook_ids: (def.context_providers ?? []).map((p) => p.hookId),
        grants_goal_authority: false,
        grants_merge_authority: false,
      });
    }
    return items;
  }

  contextProviders(): AgentContextProvider[] {
    const providers: AgentContextProvider[] = [];
    for (const def of this.#byId.values()) {
      if (def.context_providers) {
        providers.push(...def.context_providers);
      }
    }
    return providers;
  }

  synthesizePackCapabilities(packId?: string): DomainPackCapabilityDecl[] {
    const decls: DomainPackCapabilityDecl[] = [];
    for (const def of this.#byId.values()) {
      if (packId !== undefined && def.pack_id !== packId) continue;
      decls.push({
        capability_id: def.capability_id,
        kind: def.kind,
        entrypoint: def.entrypoint,
        side_effect: def.side_effect,
        requires_network: def.requires_network,
      });
    }
    return decls;
  }

  synthesizePackManifest(
    options: SynthesizeDomainPackManifestOptions,
  ): DomainPackManifestValidationResult {
    const capabilities = this.synthesizePackCapabilities(options.pack_id);
    const hasExternalGated = capabilities.some(
      (c) => c.side_effect === "external_gated",
    );
    const requiresNetwork = capabilities.some((c) => c.requires_network);
    const rawManifest = {
      schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
      pack_id: options.pack_id,
      pack_version: options.pack_version,
      title: options.title,
      capabilities,
      verify_tree_pack: options.verify_tree_pack ?? {
        pack_id: "loopx-self-host",
        tiers: ["L0_core", "L1_public"],
        manifest_sha256: null,
        pinned_revision: null,
        optional_for_public_contributors: false,
      },
      external_event_ledger: options.external_event_ledger ?? {
        enabled: true,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: true,
        zero_egress_required: !requiresNetwork,
      },
      byoc_policy: options.byoc_policy ?? {
        zero_egress_required: !requiresNetwork,
        network_policy: requiresNetwork ? "scoped_allowlist" : "zero_egress",
        allowed_hosts: [],
        require_telemetry_suppressed: true,
      },
      authority_policy: options.authority_policy ?? {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes: hasExternalGated || true,
      },
    };
    return validateDomainPackManifest(rawManifest);
  }

  async invokeOperation(opcode: string, params: JsonObject): Promise<unknown> {
    const bound = this.#byOpcode.get(opcode);
    if (!bound) {
      fail(`unsupported DomainCapability opcode '${opcode}'`, "unsupported_method");
    }
    const output = await bound.operation.handler(params);
    assertNonEscalatingCapabilityOutput(
      output,
      `${bound.capability.capability_id}:${opcode}`,
    );
    return output;
  }

  async proposeTransitions(
    capabilityId: string,
    observation: JsonObject,
  ): Promise<DomainTransitionProposalBatch> {
    const def = this.get(capabilityId);
    const rawProposals = await def.propose_transitions(observation);
    if (!Array.isArray(rawProposals)) {
      fail(`${def.capability_id}.propose_transitions must return an array`);
    }
    if (rawProposals.length > MAX_TRANSITION_PROPOSALS) {
      fail(
        `${def.capability_id}.propose_transitions exceeds limit (${String(MAX_TRANSITION_PROPOSALS)})`,
      );
    }
    const proposals = rawProposals.map((item, idx) =>
      validateProposal(item, def.capability_id, idx),
    );
    const batch: DomainTransitionProposalBatch = {
      schema_version: DOMAIN_TRANSITION_BATCH_SCHEMA_VERSION,
      capability_id: def.capability_id,
      pack_id: def.pack_id,
      proposals,
      grants_goal_authority: false,
      grants_merge_authority: false,
      grants_execution_authority: false,
    };
    assertNonEscalatingCapabilityOutput(batch, `${def.capability_id}.transition_batch`);
    return batch;
  }

  async projectFrontstage(
    capabilityId: string,
    observation: JsonObject,
  ): Promise<DomainFrontstageProjection> {
    const def = this.get(capabilityId);
    const body = await def.project_frontstage(observation);
    const localLeak = findForbiddenLocalPathKey(
      body,
      `${def.capability_id}.frontstage`,
    );
    if (localLeak) {
      fail(
        `${def.capability_id} frontstage projection leaked machine-private local_path at ${localLeak}`,
        "private_local_path_leaked",
      );
    }
    const rawMetrics = requireJsonObject(
      body.metrics,
      `${def.capability_id}.frontstage.metrics`,
    );
    const validatedMetrics: Record<string, string | number | boolean | null> = {};
    for (const [metricKey, metricVal] of Object.entries(rawMetrics)) {
      if (
        metricVal !== null &&
        typeof metricVal !== "string" &&
        typeof metricVal !== "number" &&
        typeof metricVal !== "boolean"
      ) {
        fail(
          `${def.capability_id}.frontstage.metrics.${metricKey} must be a scalar string, number, boolean, or null`,
        );
      }
      validatedMetrics[metricKey] = metricVal;
    }
    if (!Array.isArray(body.highlights)) {
      fail(`${def.capability_id}.frontstage.highlights must be an array`);
    }
    const projection: DomainFrontstageProjection = {
      schema_version: DOMAIN_FRONTSTAGE_PROJECTION_SCHEMA_VERSION,
      capability_id: def.capability_id,
      pack_id: def.pack_id,
      status_label: requireNonEmptyString(
        body.status_label,
        `${def.capability_id}.frontstage.status_label`,
      ).trim(),
      headline: requireNonEmptyString(
        body.headline,
        `${def.capability_id}.frontstage.headline`,
      ).trim(),
      metrics: validatedMetrics,
      highlights: body.highlights.map((item, idx) =>
        requireNonEmptyString(
          item,
          `${def.capability_id}.frontstage.highlights[${String(idx)}]`,
        ).trim(),
      ),
      writes_source_state: false,
      creates_parallel_state_machine: false,
      external_reads_performed: false,
      external_writes_performed: false,
    };
    if (Buffer.byteLength(JSON.stringify(projection), "utf8") > MAX_FRONTSTAGE_BYTES) {
      fail(`${def.capability_id} frontstage projection exceeds ${String(MAX_FRONTSTAGE_BYTES)} bytes`);
    }
    assertNonEscalatingCapabilityOutput(
      projection,
      `${def.capability_id}.frontstage`,
    );
    return projection;
  }

  /**
   * Cordis-inspired declarative `inject` check & LIFO disposable activation scope.
   * Capabilities missing declared `inject.runtime_capabilities` remain quietly
   * inactive without throwing or registering partial side effects.
   *
   * Resolves and validates all requested members before starting any hook, rolls
   * back already-registered cleanups in LIFO order if activation throws, attempts
   * every cleanup during disposal while sharing in-flight/settled results across
   * concurrent `dispose()` calls, and only marks `disposed() === true` once every
   * cleanup succeeds.
   */
  activateScope(input: {
    readonly capability_ids?: readonly string[];
    readonly available_runtime_capabilities: readonly string[];
  }): DomainCapabilityScopeActivation {
    const available = new Set(input.available_runtime_capabilities);
    const requestedIds = input.capability_ids ?? this.capabilityIds();
    const resolvedDefs: DomainCapabilityDefinition[] = [];
    const seenIds = new Set<string>();
    const inactive: Array<{
      readonly capability_id: string;
      readonly reason: "missing_runtime_capability";
      readonly missing_capabilities: readonly string[];
    }> = [];

    for (const id of requestedIds) {
      const def = this.get(id);
      if (seenIds.has(def.capability_id)) {
        fail(`duplicate capability_id '${def.capability_id}' in activateScope`);
      }
      seenIds.add(def.capability_id);
      const missing = def.inject.runtime_capabilities.filter(
        (req) => !available.has(req),
      );
      if (missing.length > 0) {
        inactive.push({
          capability_id: def.capability_id,
          reason: "missing_runtime_capability",
          missing_capabilities: missing,
        });
        continue;
      }
      resolvedDefs.push(def);
    }

    const activeIds: string[] = [];
    const teardowns: Array<() => void | Promise<void>> = [];

    for (const def of resolvedDefs) {
      try {
        const cleanup = def.on_activate_scope?.();
        activeIds.push(def.capability_id);
        if (typeof cleanup === "function") {
          teardowns.push(cleanup);
        }
      } catch (activationError) {
        const rollbackErrors: unknown[] = [];
        const rollbackLifo = (startIdx: number): void => {
          for (let idx = startIdx; idx >= 0; idx -= 1) {
            const fn = teardowns[idx];
            if (!fn) continue;
            try {
              const res = fn();
              if (res && typeof (res as PromiseLike<void>).then === "function") {
                void Promise.resolve(res).then(
                  () => rollbackLifo(idx - 1),
                  () => rollbackLifo(idx - 1),
                );
                return;
              }
            } catch (rollbackErr) {
              rollbackErrors.push(rollbackErr);
            }
          }
        };
        rollbackLifo(teardowns.length - 1);
        if (rollbackErrors.length > 0) {
          throw new AggregateError(
            [activationError, ...rollbackErrors],
            `DomainCapability scope activation failed and ${String(rollbackErrors.length)} rollback cleanup(s) threw`,
          );
        }
        throw activationError;
      }
    }

    let isDisposed = false;
    let disposePromise: Promise<void> | null = null;
    return {
      active_capability_ids: activeIds,
      inactive,
      disposed: () => isDisposed,
      dispose: () => {
        if (disposePromise !== null) {
          return disposePromise;
        }
        disposePromise = (async () => {
          const errors: unknown[] = [];
          for (let idx = teardowns.length - 1; idx >= 0; idx -= 1) {
            const fn = teardowns[idx];
            if (!fn) continue;
            try {
              await fn();
            } catch (err) {
              errors.push(err);
            }
          }
          if (errors.length > 0) {
            throw errors.length === 1
              ? errors[0]
              : new AggregateError(
                  errors,
                  `DomainCapability scope disposal failed with ${String(errors.length)} cleanup error(s)`,
                );
          }
          isDisposed = true;
        })();
        return disposePromise;
      },
    };
  }
}

export function createDomainCapabilityRegistry(
  definitions: readonly DomainCapabilityDefinition[],
): DomainCapabilityRegistry {
  return new DomainCapabilityRegistry(definitions);
}

/**
 * Generates `effect_runtime` handler entries for every operation declared in the
 * `DomainCapabilityRegistry`, plus the unified `domain_capability.*` and
 * `domain_pack.manifest.*` endpoints.
 */
export function createEffectHandlersFromDomainCapabilities(
  registry: DomainCapabilityRegistry,
): Array<[string, (params: JsonObject) => unknown | Promise<unknown>]> {
  const entries: Array<[string, (params: JsonObject) => unknown | Promise<unknown>]> =
    [];

  for (const opcode of registry.opcodes()) {
    entries.push([
      opcode,
      (params: JsonObject) => registry.invokeOperation(opcode, params),
    ]);
  }

  entries.push([
    "domain_capability.catalog",
    (params: JsonObject) => {
      const packId =
        typeof params.pack_id === "string" && params.pack_id.trim()
          ? params.pack_id.trim()
          : undefined;
      const summaries = registry.summaries(packId);
      return {
        schema_version: DOMAIN_CAPABILITY_CATALOG_SCHEMA_VERSION,
        capability_count: summaries.length,
        capabilities: summaries,
      };
    },
  ]);

  entries.push([
    "domain_capability.propose_transitions",
    (params: JsonObject) => {
      const capabilityId = requireNonEmptyString(
        params.capability_id,
        "capability_id",
      );
      const observation = requireJsonObject(params.observation, "observation");
      return registry.proposeTransitions(capabilityId, observation);
    },
  ]);

  entries.push([
    "domain_capability.project_frontstage",
    (params: JsonObject) => {
      const capabilityId = requireNonEmptyString(
        params.capability_id,
        "capability_id",
      );
      const observation = requireJsonObject(params.observation, "observation");
      return registry.projectFrontstage(capabilityId, observation);
    },
  ]);

  entries.push([
    "domain_pack.manifest.validate",
    (params: JsonObject): DomainPackManifestValidationResult => {
      const raw = Object.hasOwn(params, "manifest") ? params.manifest : params;
      return validateDomainPackManifest(raw);
    },
  ]);

  entries.push([
    "domain_pack.manifest.qualify",
    (params: JsonObject): DomainPackQualificationReceipt =>
      qualifyDomainPackExecution(
        params as unknown as DomainPackQualificationInput,
      ),
  ]);

  return entries;
}

/**
 * Canonical Effect runtime method table owned by the built-in DomainCapability
 * registry. Kept free of heavy capability imports so `effect_runtime_handlers.ts`
 * can bind every opcode via `lazyHandler` with zero cold-start module bloat.
 */
export const BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS: readonly string[] = [
  "capabilities.issue_fix.monitor_reconciliation.plan",
  "capabilities.pr_review.configuration",
  "capabilities.pr_review.order",
  "capabilities.pr_review.conclusion.select",
  "capabilities.pr_review.approval_closeout.plan",
  "capabilities.pr_review.risk_lane.classify",
  "material_lifecycle.plan_wave_rerank",
  "explore.yardstick_fidelity.evaluate",
  "explore.budgeted_continuation.evaluate",
  "explore.counterfactual_continuation.evaluate",
  "explore.evolutionary_population.evaluate",
  "explore.trajectory_plateau.evaluate",
  "explore.checkpoint_ratchet.evaluate",
  "methodology.operators.catalog",
  "methodology.operator.verify_output",
  "capabilities.periodic_report.progress.select",
  "capabilities.periodic_report.approval_retry.select",
  "capabilities.goal_capability_organization.plan",
  "domain_capability.catalog",
  "domain_capability.propose_transitions",
  "domain_capability.project_frontstage",
  "domain_pack.manifest.validate",
  "domain_pack.manifest.qualify",
];
