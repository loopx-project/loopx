/** Goal-owned improvement intent; never capability enablement or admission. */
import { createHash } from "node:crypto";
import type { AgentContextProvider } from "../agent_context.ts";
import type { JsonObject } from "../effect_program.ts";
import { jsonObject, requireJsonObject } from "../runtime_decode.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";

const DEFAULTS: JsonObject = { mode: "off", discovery_budget_minutes: 5, max_trials: 1 };
const FIELDS = Object.keys(DEFAULTS);
const identifier = (value: unknown): value is string => typeof value === "string"
  && /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$/u.test(value);

export function normalizeImprovementPolicy(value: unknown): JsonObject {
  const input = value == null ? {} : requireJsonObject(value, "capability improvement policy");
  if (Object.keys(input).some(key => !FIELDS.includes(key))) {
    throw new Error("unsupported capability improvement policy field");
  }
  const policy = { ...DEFAULTS, ...input };
  if (typeof policy.mode !== "string" || !["off", "bounded"].includes(policy.mode)) {
    throw new Error("capability improvement mode must be off or bounded");
  }
  for (const [key, min, max] of [["discovery_budget_minutes", 1, 30], ["max_trials", 0, 2]] as const) {
    if (!Number.isInteger(policy[key]) || Number(policy[key]) < min || Number(policy[key]) > max) {
      throw new Error(`capability improvement ${key} must be an integer between ${min} and ${max}`);
    }
  }
  return policy;
}

export function inspectImprovementPolicy(value: unknown): JsonObject {
  try { return normalizeImprovementPolicy(value); }
  catch { return { ...DEFAULTS, configuration_status: "invalid" }; }
}

/** The existing registry transaction owns persistence, previews and CAS. */
export function planImprovementConfiguration(value: unknown): JsonObject {
  const input = requireJsonObject(value, "capability improvement configuration");
  if (input.clear === true && input.patch != null) throw new Error("clear conflicts with improvement settings");
  if (input.clear === true) return { configuration: null };
  const patch = requireJsonObject(input.patch, "capability improvement settings");
  return { configuration: normalizeImprovementPolicy({
    ...normalizeImprovementPolicy(input.current), ...patch,
  }) };
}

/** Bounded caller observations are advice, not proof of execution authority. */
export function planCapabilityImprovement(policyValue: unknown, observationValue: unknown, scopeValue?: unknown): JsonObject {
  const policy = normalizeImprovementPolicy(policyValue);
  const observation = jsonObject(observationValue) ?? {};
  const base: JsonObject = {
    schema_version: "goal_capability_improvement_plan_v0", authority: "advisory_only",
    mode: policy.mode, discovery_budget_minutes: policy.discovery_budget_minutes,
    max_trials: policy.max_trials, execution_authorized: false,
  };
  const none = (reason: string) => ({ ...base, recommendation: "continue_current_work", reason_code: reason });
  if (policy.mode === "off") return none("improvement_off");
  if (!identifier(observation.gap_ref)) return none("no_goal_gap");
  base.gap_ref = observation.gap_ref;
  if (!Array.isArray(observation.candidates) || observation.candidates.length === 0) {
    return { ...base, recommendation: "bounded_discovery", reason_code: "uncovered_goal_gap" };
  }
  if (observation.candidates.length > 8) throw new Error("improvement candidates exceed the bounded input");
  const candidates = observation.candidates.map(item => requireJsonObject(item, "improvement candidate"))
    .filter(item => item.applicable === true && identifier(item.capability_id) && identifier(item.configuration_ref));
  // Catalog order cannot establish which operation supplies the other's inputs.
  // Repeated observations of the same inspection target still give one choice.
  const [direct, ...others] = candidates.filter(item => item.enabled === true);
  if (others.some(item => item.capability_id !== direct.capability_id
    || item.configuration_ref !== direct.configuration_ref)) {
    return none("multiple_direct_capabilities");
  }
  if (direct) return {
    ...base, recommendation: "inspect_direct_capability", reason_code: "existing_enabled_capability",
    capability_id: direct.capability_id, configuration_ref: direct.configuration_ref,
  };
  if (policy.max_trials === 0) return none("trial_budget_zero");
  const scope = jsonObject(scopeValue) ?? {};
  const trials = candidates.filter(trial => trial.enabled === false
    && identifier(trial.effect_ref) && identifier(trial.rollback_ref)).map(trial => {
    // Leave validation in selection order. A malformed later candidate must
    // not discard an earlier independent proposal.
    if (trial.candidate_revision != null && !identifier(trial.candidate_revision)) return undefined;
    // This digest identifies declared trial inputs, not authenticated owner truth.
    // Pin the caller and gap as well as the revision and original-owner references.
    const trialBasis = {
      goal_id: scope.goal_id ?? null, agent_id: scope.agent_id ?? null, todo_id: scope.todo_id ?? null,
      gap_ref: observation.gap_ref,
      capability_id: trial.capability_id, candidate_revision: trial.candidate_revision ?? null,
      configuration_ref: trial.configuration_ref, effect_ref: trial.effect_ref, rollback_ref: trial.rollback_ref,
    };
    const trial_basis_digest = `sha256:${createHash("sha256").update(JSON.stringify(trialBasis)).digest("hex")}`;
    const refs = { capability_id: trial.capability_id, configuration_ref: trial.configuration_ref,
      effect_ref: trial.effect_ref, rollback_ref: trial.rollback_ref, trial_basis_digest };
    return { trial, refs };
  });
  // A catalog candidate and its feedback can arrive in either order. Match
  // copies by the current inputs, never by capability name or a stale digest.
  const observed = new Set(trials.flatMap(row =>
    row?.trial.trial_feedback != null ? [row.refs.trial_basis_digest] : []));
  let reviewed: JsonObject | undefined;
  for (const row of trials) {
    if (!row) throw new Error("capability candidate revision must be a bounded reference");
    const { trial, refs } = row;
    if (trial.trial_feedback != null) {
      const feedback = requireJsonObject(trial.trial_feedback, "capability trial feedback");
      if (!identifier(feedback.outcome_ref) || typeof feedback.trial_basis_digest !== "string"
        || !ENVELOPED_SHA256_PATTERN.test(feedback.trial_basis_digest)
        || typeof feedback.status !== "string" || !["succeeded", "failed", "no_evidence"].includes(feedback.status)) {
        throw new Error("capability trial feedback requires an outcome reference, basis digest and receipt status");
      }
      const stale = feedback.trial_basis_digest !== refs.trial_basis_digest;
      // A result is not utility. Ask the original owner to review successes and
      // stale feedback; do not propose the unchanged failed trial again.
      reviewed ??= { ...base, ...refs, outcome_ref: feedback.outcome_ref,
        recommendation: stale || feedback.status === "succeeded" ? "inspect_trial_outcome" : "continue_current_work",
        reason_code: stale ? "trial_feedback_stale" : feedback.status === "succeeded"
          ? "trial_result_requires_owner_review" : feedback.status === "failed" ? "prior_trial_failed" : "prior_trial_no_evidence" };
      continue;
    }
    if (observed.has(refs.trial_basis_digest)) continue;
    // A receiver cannot recover the selected revision from the digest. Keep
    // it on proposals only, never as a claim about the source of stale feedback.
    return { ...base, ...refs,
      ...(trial.candidate_revision == null ? {} : { candidate_revision: trial.candidate_revision }),
      recommendation: "propose_reversible_trial",
      reason_code: "trial_has_effect_and_rollback_basis" };
  }
  if (reviewed) return reviewed;
  return none("missing_applicability_or_trial_basis");
}

// Goal IDs can repeat across registries. Name the route without copying local paths.
const turnCli = "this Turn's CLI, keeping --registry and --runtime-root when present";

// Shared with read-only replanning even when improvement advice is off.
export const CAPABILITY_DISCOVERY_GUIDANCE =
  `reuse ${turnCli}. Try capability list --outcomes then capability show <id>. ` +
  "Run capability inspect --goal-id <goal> --setting <setting-id> --format json (ID from show, omit to list IDs).";

function planningGuidance(plan: JsonObject, replan: boolean, scope: JsonObject): string[] {
  if (replan && scope.todo_id != null && plan.reason_code === "no_goal_gap") {
    return [
      "Keep working. If evidence shows a missing method, reuse this scope and a stable public-safe ref. " +
        `<turn-cli> means ${turnCli}. Read-only advice grants no authority.`,
      "<turn-cli> agent-context --goal-id <goal> --agent-id <agent> --todo-id <todo> --phase before_plan --capability-planning-trigger replan --capability-gap-ref <gap-ref>",
    ];
  }
  if (plan.recommendation === "bounded_discovery") {
    return [
      `Within budget, ${CAPABILITY_DISCOVERY_GUIDANCE}`,
      "Mark applicable only for the current step with verified inputs. Check enabled state and configuration_ref " +
        "with the owner. If one setting suffices, use its " +
        "effective_configuration.effective_revision. Repeat agent-context with --capability-candidate-json per option. " +
        "Trials need owner admission and current effect/rollback refs. Advice grants no authority.",
    ];
  }
  if (plan.reason_code === "multiple_direct_capabilities") {
    return [
      "Use independent capabilities directly under their owners' rules. For dependent steps, start with the one " +
        "that supplies the missing input. Verify its result, scope and revision before marking the next step applicable. " +
        "If needed, repeat agent-context with only the options that have verified inputs. Advice grants no authority.",
    ];
  }
  return [plan.recommendation === "propose_reversible_trial"
    ? "Require owner admission and current effect/rollback refs. In trial_feedback copy trial_basis_digest and include verified owner status and outcome_ref. Advice only."
    : "Use enabled capabilities directly. Trials need original-owner admission and current effect/rollback refs. Feedback is caller-declared: re-read its owner; success is not utility. Refine failed trials only with changed inputs and fresh feedback. Advice grants no authority; empty/failed advice must not stop useful work."];
}

export const improvementContextProvider: AgentContextProvider = {
  hookId: "goal_capability_organization.before_plan", capabilityId: "goal_capability_organization",
  revision: "v0", phases: ["before_plan"],
  produce(input, config) {
    const policy = normalizeImprovementPolicy(config.policy);
    const observation = jsonObject(input.observations.capability_improvement) ?? {};
    const plan = planCapabilityImprovement(policy, observation, input.scope);
    const replan = observation.trigger === "replan";
    return {
      guidance: planningGuidance(plan, replan, input.scope),
      facts: {
        planning_trigger: replan ? "replan" : "before_plan",
        ...Object.fromEntries(Object.entries(plan).filter(([key]) => ![
          "schema_version", "authority", "mode", "execution_authorized",
        ].includes(key))),
      },
      source_refs: ["goal.control_plane.capability_improvement", "loopx/capabilities/goal_capability_organization/README.md"],
    };
  },
};
