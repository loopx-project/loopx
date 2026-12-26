import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  evaluateGoalAcceptanceObservationPolicy,
  formatPythonGeneralNumber,
  GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA,
  GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA,
  GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION,
  OBSERVATION_LIMIT,
  projectGoalAcceptanceObservation,
  selectStalledMetric,
} from "../../loopx/control_plane/goals/acceptance_observation_policy.ts";
import {
  evaluateGoalArtifactLifecyclePolicy,
  GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA,
  GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA,
  GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  PHASE_CLOSED,
  PHASE_CLOSING,
  PHASE_QUALIFYING,
  PHASE_STARTING,
  PHASE_WAITING_OWNER,
  projectGoalArtifactLifecycle,
} from "../../loopx/control_plane/goals/artifact_lifecycle_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

function baseAcceptanceFacts(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    goal_id: "demo-goal",
    has_item: true,
    has_runs: false,
    has_semantic_contexts: false,
    has_agents: false,
    todo_projection_gap: false,
    stale_latest_run_warning: false,
    run_lifecycle_entries: [],
    legacy_lifecycle_flags: [],
    agent_gaps: [],
    user_gate_todos: [],
    operator_gate_candidate: {
      waiting_on: null,
      owner: null,
      reason: null,
      evidence_required: null,
    },
    next_action: null,
    turn_guidance: null,
    ...overrides,
  };
}

test("formatPythonGeneralNumber matches Python :g general float formatting including exact midpoints", () => {
  const cases: [number, string][] = [
    [0, "0"],
    [-0, "-0"],
    [1, "1"],
    [1.5, "1.5"],
    [40, "40"],
    [15.5, "15.5"],
    [10.03125, "10.0312"],
    [-10.03125, "-10.0312"],
    [100.0625, "100.062"],
    [-100.0625, "-100.062"],
    [100.1875, "100.188"],
    [-100.1875, "-100.188"],
    [0.0001, "0.0001"],
    [0.00009999995, "0.0001"],
    [0.00001, "1e-05"],
    [1_000_000, "1e+06"],
    [123456.7, "123457"],
    [999999.5, "1e+06"],
    [999999.9, "1e+06"],
    [-0.125, "-0.125"],
  ];
  for (const [value, expected] of cases) {
    assert.equal(formatPythonGeneralNumber(value), expected, `value=${value}`);
  }
});

test("acceptance observation deduplicates lifecycle flags, applies guard precedence, and never claims completion", () => {
  const obs = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      has_runs: true,
      has_agents: true,
      todo_projection_gap: true,
      stale_latest_run_warning: true,
      run_lifecycle_entries: [
        {
          lifecycle_flags: ["refreshed", "unknown_flag", "operator_approved"],
          observed_at: "2026-09-01T00:00:00+00:00",
          run_id: "run-1",
        },
        {
          lifecycle_flags: ["refreshed", "run_recorded"],
          observed_at: "2026-09-02T00:00:00+00:00",
          run_id: null,
        },
      ],
      legacy_lifecycle_flags: ["operator_approved", "connected"],
      agent_gaps: [
        {
          raw_kind: "vision_acceptance_gap",
          kind: "vision_acceptance_gap",
          owner: "agent-a",
          patch_has_replan_trigger_summary: true,
          patch_replan_trigger_summary: "Patch trigger wins",
          gap_replan_trigger_summary: "Gap trigger fallback",
          patch_acceptance_summary: "Patch acceptance",
          gap_acceptance_summary: "Gap acceptance",
          observed_at: "2026-09-01T00:00:00+00:00",
          source: "latest_agent_vision",
          reason_code: "verification_missing",
        },
        {
          raw_kind: "vision_successor_required",
          kind: "vision_successor_required",
          owner: "agent-b",
          patch_has_replan_trigger_summary: true,
          patch_replan_trigger_summary: "Ignored for non-vision gap",
          gap_replan_trigger_summary: "Establish successor vision",
          patch_acceptance_summary: "Ignored",
          gap_acceptance_summary: "Next bounded vision",
          observed_at: null,
          source: null,
        },
      ],
      user_gate_todos: [
        {
          status: "open",
          todo_id: "todo_open",
          blocks_agent: "agent-a",
          reason: "Approve release",
          evidence_required: "Signed checklist",
          decision_scope: "public_claim:goal:demo-goal",
        },
        {
          status: "deferred",
          todo_id: "todo_deferred",
          blocks_agent: "agent-b",
          reason: "Deferred",
          evidence_required: null,
          decision_scope: null,
        },
      ],
      operator_gate_candidate: {
        waiting_on: "controller",
        owner: "ops",
        reason: "Suppressed because user_gate exists",
        evidence_required: "None",
      },
      next_action: "Review verification",
    }),
  );

  assert.equal(obs.schema_version, GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION);
  assert.equal(obs.read_only, true);
  assert.equal(obs.acceptance_assessed, false);
  assert.equal(obs.coverage, "partial");
  assert.deepEqual(obs.missing_sources, ["todo_projection", "current_run"]);
  assert.equal(obs.truncated, false);
  assert.deepEqual(
    (obs.historical_progress as Array<Record<string, unknown>>).map((row) => [
      row.kind,
      row.source,
      row.evidence_refs,
    ]),
    [
      ["refreshed", "run_history", ["run-1"]],
      ["operator_approved", "run_history", ["run-1"]],
      ["run_recorded", "run_history", []],
      ["connected", "legacy_lifecycle_flags", []],
    ],
  );
  const gaps = obs.acceptance_gaps as Array<Record<string, unknown>>;
  assert.equal(gaps.length, 2);
  assert.equal(gaps[0].reason, "Patch trigger wins");
  assert.equal(gaps[0].evidence_required, "Patch acceptance");
  assert.equal(gaps[0].reason_code, "verification_missing");
  assert.equal(gaps[1].reason, "Establish successor vision");
  assert.equal(gaps[1].evidence_required, "Next bounded vision");
  assert.equal(gaps[1].source, "latest_agent_vision");
  assert.equal("reason_code" in gaps[1], false);

  const guards = obs.guards as Array<Record<string, unknown>>;
  assert.equal(guards.length, 1);
  assert.equal(guards[0].kind, "user_gate");
  assert.equal(guards[0].todo_id, "todo_open");
  assert.equal(obs.next_action, "Review verification");
  assert.equal(obs.next_action_source, "attention_queue");
});

test("acceptance observation emits operator_gate fallback, unavailable coverage, and truncation at 12", () => {
  const unavailable = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({ has_item: false }),
  );
  assert.equal(unavailable.coverage, "unavailable");
  assert.deepEqual(unavailable.missing_sources, [
    "attention_queue",
    "agent_vision",
  ]);
  assert.equal(unavailable.next_action_source, null);

  const opGate = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      operator_gate_candidate: {
        waiting_on: "user_or_controller",
        owner: "controller-owner",
        reason: "Approve rollout",
        evidence_required: "Approval receipt",
      },
    }),
  );
  assert.deepEqual(opGate.guards, [
    {
      kind: "operator_gate",
      todo_id: null,
      blocks_agent: null,
      owner: "controller-owner",
      reason: "Approve rollout",
      evidence_required: "Approval receipt",
      decision_scope: null,
    },
  ]);

  const manyGaps = Array.from({ length: 15 }, (_, idx) => ({
    raw_kind: "vision_acceptance_gap",
    kind: "vision_acceptance_gap",
    owner: `agent-${idx}`,
    patch_has_replan_trigger_summary: false,
    patch_replan_trigger_summary: null,
    gap_replan_trigger_summary: `gap-${idx}`,
    patch_acceptance_summary: `evidence-${idx}`,
    gap_acceptance_summary: null,
    observed_at: null,
    source: "latest_agent_vision",
  }));
  const truncated = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({ has_agents: true, agent_gaps: manyGaps }),
  );
  assert.equal(truncated.truncated, true);
  assert.equal(
    (truncated.acceptance_gaps as unknown[]).length,
    OBSERVATION_LIMIT,
  );
});

test("acceptance observation handles all four AcceptanceTree turn_guidance branches and permutation invariance", () => {
  // 1. blocked_m1_prerequisite (normal & unsafe)
  const m1 = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      turn_guidance: {
        kind: "blocked_m1_prerequisite",
        failing_gate_ids_text: "gate.build, gate.lint",
        failing_gate_ids_unsafe: false,
      },
    }),
  );
  const m1Gap = (m1.acceptance_gaps as Array<Record<string, unknown>>)[0];
  assert.equal(m1Gap.kind, "acceptance_tree_m1_gate_failed");
  assert.equal(m1Gap.reason_code, "prerequisite_gate_failed");
  assert.match(String(m1Gap.reason), /gate\.build, gate\.lint/);

  const m1Unsafe = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      turn_guidance: {
        kind: "blocked_m1_prerequisite",
        failing_gate_ids_text: null,
        failing_gate_ids_unsafe: true,
      },
    }),
  );
  assert.equal(
    (m1Unsafe.acceptance_gaps as Array<Record<string, unknown>>)[0].reason,
    null,
  );

  // 2. noise_limited_micro_gains
  const noise = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      turn_guidance: {
        kind: "noise_limited_micro_gains",
        first_noise_probe_candidate_ref: "cand-n2",
      },
    }),
  );
  const noiseGap = (noise.acceptance_gaps as Array<Record<string, unknown>>)[0];
  assert.equal(noiseGap.kind, "acceptance_tree_noise_limited_gain");
  assert.equal(
    noiseGap.reason_code,
    "paired_abba_repeat_verification_recommended",
  );
  assert.match(String(noiseGap.reason), /cand-n2/);

  // 3. stalled_l4_branching binds authoritatively to selected_metric_id, fails closed
  //    on ambiguous/unsupported guidance, and formats exact midpoint work windows via :g
  const metricInfeasible = {
    id: "metric.a",
    primary: true,
    best_candidate_ref: "sample-1",
    plateau_reason: "step_decay_or_non_advancing",
    dead_end_exclusions: ["a-1"],
    budget_feasibility: {
      status: "deadline_infeasible",
      remaining_work_window_minutes: 10.03125,
      recommended_action: "retain_verified_checkpoint_budget_exhausted",
    },
  };
  const metricBranch = {
    id: "metric.b",
    primary: false,
    best_candidate_ref: "sample-2",
    plateau_reason: "token_roi_collapsed",
    dead_end_exclusions: ["b-1", "b-2"],
    budget_feasibility: {
      status: "feasible",
      remaining_work_window_minutes: 40,
      recommended_action: "branch_counterfactual_architecture_from_best_checkpoint",
    },
  };
  for (const rows of [
    [metricInfeasible, metricBranch],
    [metricBranch, metricInfeasible],
  ]) {
    const selectedRetain = projectGoalAcceptanceObservation(
      baseAcceptanceFacts({
        turn_guidance: {
          kind: "stalled_l4_branching",
          selected_metric_id: "metric.a",
          recommended_action: "retain_verified_checkpoint_budget_exhausted",
          stalled_metrics: rows,
        },
      }),
    );
    const retainGap = (
      selectedRetain.acceptance_gaps as Array<Record<string, unknown>>
    )[0];
    assert.equal(retainGap.reason_code, "l4_branching_budget_infeasible");
    assert.match(String(retainGap.resolution_hint), /sample-1/);
    assert.match(String(retainGap.resolution_hint), /remaining work window: 10\.0312m/);
    assert.doesNotMatch(String(retainGap.resolution_hint), /sample-2/);

    const legacyBranch = projectGoalAcceptanceObservation(
      baseAcceptanceFacts({
        turn_guidance: {
          kind: "stalled_l4_branching",
          recommended_action: "branch_counterfactual_architecture_from_best_checkpoint",
          stalled_metrics: rows,
        },
      }),
    );
    const branchGap = (
      legacyBranch.acceptance_gaps as Array<Record<string, unknown>>
    )[0];
    assert.equal(branchGap.reason_code, "l4_counterfactual_branching_recommended");
    assert.match(String(branchGap.reason), /Token-ROI/);
    assert.match(String(branchGap.resolution_hint), /sample-2/);
    assert.doesNotMatch(String(branchGap.resolution_hint), /sample-1/);
  }

  const probeObs = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      turn_guidance: {
        kind: "stalled_l4_branching",
        selected_metric_id: "metric.probe",
        recommended_action: "probe_counterfactual_mechanism_before_switching",
        stalled_metrics: [
          {
            id: "metric.probe",
            best_candidate_ref: "sample-probe",
            plateau_reason: "token_roi_collapsed",
            dead_end_exclusions: ["p-1"],
            budget_feasibility: {
              status: "feasible",
              recommended_action: "probe_counterfactual_mechanism_before_switching",
            },
          },
        ],
      },
    }),
  );
  const probeGap = (probeObs.acceptance_gaps as Array<Record<string, unknown>>)[0];
  assert.equal(probeGap.reason_code, "l4_bounded_probe_recommended");
  assert.match(String(probeGap.resolution_hint), /sample-probe/);

  for (const [windowMinutes, expectedSuffix] of [
    [10.03125, "10.0312m"],
    [100.0625, "100.062m"],
    [100.1875, "100.188m"],
    [1.5, "1.5m"],
  ] as const) {
    const retain = projectGoalAcceptanceObservation(
      baseAcceptanceFacts({
        turn_guidance: {
          kind: "stalled_l4_branching",
          selected_metric_id: "metric.a",
          recommended_action: "retain_verified_checkpoint_budget_exhausted",
          stalled_metrics: [
            {
              ...metricInfeasible,
              budget_feasibility: {
                ...metricInfeasible.budget_feasibility,
                remaining_work_window_minutes: windowMinutes,
              },
            },
          ],
        },
      }),
    );
    const gap = (retain.acceptance_gaps as Array<Record<string, unknown>>)[0];
    assert.equal(gap.reason_code, "l4_branching_budget_infeasible");
    assert.ok(
      String(gap.resolution_hint).includes(`remaining work window: ${expectedSuffix}`),
      `expected ${expectedSuffix} in ${String(gap.resolution_hint)}`,
    );
  }

  // Fail-closed on missing/null/duplicate/unsupported stalled_l4_branching guidance
  for (const badGuidance of [
    {
      kind: "stalled_l4_branching",
      selected_metric_id: "absent",
      recommended_action: "retain_verified_checkpoint_budget_exhausted",
      stalled_metrics: [metricInfeasible, metricBranch],
    },
    {
      kind: "stalled_l4_branching",
      selected_metric_id: null,
      recommended_action: "retain_verified_checkpoint_budget_exhausted",
      stalled_metrics: [metricInfeasible],
    },
    {
      kind: "stalled_l4_branching",
      selected_metric_id: "metric.a",
      recommended_action: "probe_counterfactual_mechanism_before_switching",
      stalled_metrics: [metricInfeasible],
    },
    {
      kind: "stalled_l4_branching",
      selected_metric_id: "metric.a",
      recommended_action: "retain_verified_checkpoint_budget_exhausted",
      stalled_metrics: [metricInfeasible, metricInfeasible],
    },
    {
      kind: "stalled_l4_branching",
      recommended_action: "retain_verified_checkpoint_budget_exhausted",
      stalled_metrics: [metricInfeasible, { ...metricInfeasible, id: "metric.other" }],
    },
  ]) {
    const failedClosed = projectGoalAcceptanceObservation(
      baseAcceptanceFacts({ turn_guidance: badGuidance }),
    );
    const gap = (
      failedClosed.acceptance_gaps as Array<Record<string, unknown>>
    )[0];
    assert.equal(gap.kind, "acceptance_tree_l4_stall");
    assert.equal(gap.reason_code, "stalled_metric_selection_unavailable");
    assert.match(String(gap.resolution_hint), /inspect/);
    assert.doesNotMatch(String(gap.resolution_hint), /sample-/);
  }

  // 4. awaiting_owner_gate (normal & unsafe)
  const ownerGate = projectGoalAcceptanceObservation(
    baseAcceptanceFacts({
      turn_guidance: {
        kind: "awaiting_owner_gate",
        pending_owner_gate: {
          requested_by_agent_id: "agent-a",
          gate_id_text: "gate-relax-1",
          gate_id_unsafe: false,
        },
      },
    }),
  );
  const guard = (ownerGate.guards as Array<Record<string, unknown>>)[0];
  assert.equal(guard.kind, "acceptance_tree_owner_gate");
  assert.equal(guard.blocks_agent, "agent-a");
  assert.match(String(guard.reason), /gate-relax-1/);
});

test("artifact lifecycle derives milestones, guards, all five phases, and in-process acceptance composition", () => {
  // Starting (no milestones, open_count=0)
  const starting = projectGoalArtifactLifecycle({
    goal_id: "g-start",
    goal_status: "active",
    agent_open_count: 0,
    agent_id: null,
    milestone_runs: [{ delivery_outcome: "surface_only", evidence_ref: "r0" }],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    acceptance_facts: baseAcceptanceFacts({ goal_id: "g-start" }),
  });
  assert.equal(
    starting.schema_version,
    GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  );
  assert.equal(starting.lifecycle_phase, PHASE_STARTING);
  assert.deepEqual(starting.milestones, []);
  assert.deepEqual(starting.next_transitions, []);

  // Waiting owner via in-process acceptance observation user_gate
  const waiting = projectGoalArtifactLifecycle({
    goal_id: "g-wait",
    goal_status: "active",
    agent_open_count: 0,
    agent_id: null,
    milestone_runs: [
      {
        delivery_outcome: "outcome_progress",
        evidence_ref: "run-1",
        recommended_action: "Ship feature",
      },
    ],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    acceptance_facts: baseAcceptanceFacts({
      goal_id: "g-wait",
      user_gate_todos: [
        {
          status: "open",
          todo_id: "todo_owner",
          blocks_agent: "agent-a",
          reason: "Approve",
          evidence_required: "Approval",
          decision_scope: "release:goal:g-wait",
        },
      ],
    }),
  });
  assert.equal(waiting.lifecycle_phase, PHASE_WAITING_OWNER);
  assert.deepEqual(waiting.guards, [
    {
      id: "todo_owner",
      kind: "owner_decision",
      blocked: true,
      owner: "user",
      decision_scope: "release:goal:g-wait",
      evidence_required: true,
      blocks_agent: "agent-a",
    },
  ]);
  assert.deepEqual(waiting.next_transitions, [
    {
      target_phase: PHASE_WAITING_OWNER,
      precondition: "resolve the open owner decision",
      reason_codes: ["guard_open"],
    },
  ]);

  // Qualifying on unreached outcome_gap milestone
  const gapOnly = projectGoalArtifactLifecycle({
    goal_id: "g-gap",
    goal_status: "active",
    agent_open_count: 0,
    agent_id: null,
    milestone_runs: [{ delivery_outcome: "outcome_gap", evidence_ref: null }],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    acceptance_facts: baseAcceptanceFacts({ goal_id: "g-gap" }),
  });
  assert.equal(gapOnly.lifecycle_phase, PHASE_QUALIFYING);
  assert.deepEqual(gapOnly.milestones, [
    {
      id: "outcome_gap",
      label: "outcome_gap",
      reached: false,
      reached_evidence_refs: [],
      source: "evidence",
    },
  ]);
  assert.deepEqual(gapOnly.next_transitions, [
    {
      target_phase: PHASE_QUALIFYING,
      precondition: "reach the unreached acceptance milestones with evidence",
      reason_codes: ["milestone_unreached"],
    },
  ]);

  // Closing never emits terminal transition even with counterfactual complete precomputed observation
  const closing = projectGoalArtifactLifecycle({
    goal_id: "g-close",
    goal_status: "active",
    agent_open_count: 0,
    agent_id: null,
    milestone_runs: [
      { delivery_outcome: "primary_goal_outcome", evidence_ref: "proof-1" },
    ],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    precomputed_observation: {
      acceptance_assessed: true,
      coverage: "complete",
      guards: [],
      acceptance_gaps: [],
      missing_sources: [],
    },
  });
  assert.equal(closing.lifecycle_phase, PHASE_CLOSING);
  assert.deepEqual(closing.next_transitions, [
    {
      target_phase: PHASE_CLOSING,
      precondition: "verify the declared acceptance with its existing owner",
      reason_codes: ["no_open_agent_work", "acceptance_unverified"],
    },
  ]);

  // Closed
  const closed = projectGoalArtifactLifecycle({
    goal_id: "g-closed",
    goal_status: "retired",
    agent_open_count: 0,
    agent_id: null,
    milestone_runs: [],
    explicit_acceptance_gaps: null,
    work_lane: "advancement_task",
    work_next_action: "Ignored when closed",
    work_must_attempt: true,
    acceptance_facts: baseAcceptanceFacts({ goal_id: "g-closed" }),
  });
  assert.equal(closed.lifecycle_phase, PHASE_CLOSED);
  assert.deepEqual(closed.next_transitions, []);
});

test("both policy RPC handlers support O(1) project_batch and fail closed on invalid envelopes", async () => {
  const obsBatch = (await dispatchEffectRuntimeMethod(
    handlers,
    "goal.acceptance_observation.project",
    {
      schema_version: GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA,
      operation: "project_batch",
      goals: [
        baseAcceptanceFacts({ goal_id: "g1" }),
        baseAcceptanceFacts({ goal_id: "g2", has_item: false }),
      ],
    },
  )) as Record<string, unknown>;
  assert.equal(
    obsBatch.schema_version,
    GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA,
  );
  const obsList = obsBatch.observations as Array<Record<string, unknown>>;
  assert.deepEqual(
    obsList.map((o) => [o.goal_id, o.coverage]),
    [
      ["g1", "partial"],
      ["g2", "unavailable"],
    ],
  );

  const lcBatch = (await dispatchEffectRuntimeMethod(
    handlers,
    "goal.artifact_lifecycle.project",
    {
      schema_version: GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA,
      operation: "project_batch",
      goals: [
        {
          goal_id: "g1",
          goal_status: "active",
          agent_open_count: 0,
          agent_id: null,
          milestone_runs: [
            { delivery_outcome: "outcome_progress", evidence_ref: "r1" },
          ],
          explicit_acceptance_gaps: null,
          work_lane: null,
          work_next_action: null,
          work_must_attempt: false,
          acceptance_facts: baseAcceptanceFacts({ goal_id: "g1" }),
        },
        {
          goal_id: "g2",
          goal_status: "closed",
          agent_open_count: 2,
          agent_id: null,
          milestone_runs: [],
          explicit_acceptance_gaps: null,
          work_lane: null,
          work_next_action: null,
          work_must_attempt: false,
          acceptance_facts: baseAcceptanceFacts({ goal_id: "g2" }),
        },
      ],
    },
  )) as Record<string, unknown>;
  assert.equal(
    lcBatch.schema_version,
    GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA,
  );
  const projList = lcBatch.projections as Array<Record<string, unknown>>;
  assert.deepEqual(
    projList.map((p) => [p.goal_id, p.lifecycle_phase]),
    [
      ["g1", PHASE_CLOSING],
      ["g2", PHASE_CLOSED],
    ],
  );

  // Fail-closed checks
  assert.throws(
    () =>
      evaluateGoalAcceptanceObservationPolicy({
        schema_version: "wrong",
        operation: "project",
        goal: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateGoalAcceptanceObservationPolicy({
        schema_version: GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA,
        operation: "project_batch",
        goals: "not-an-array",
      }),
    /goals must be an array/,
  );
  assert.throws(
    () =>
      evaluateGoalArtifactLifecyclePolicy({
        schema_version: "wrong",
        operation: "project",
        goal: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateGoalArtifactLifecyclePolicy({
        schema_version: GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA,
        operation: "project",
        goal: { goal_id: "missing-obs" },
      }),
    /acceptance_facts or precomputed_observation/,
  );
});

test("whole-tree Python whitespace parity: U+FEFF is content while U+0085 and U+001C..U+001F strip", () => {
  // 1. Artifact lifecycle delivery_outcome: U+FEFF prefix must NOT create a milestone;
  //    U+0085 (NEL) and U+001C..U+001F (Python whitespace) MUST strip identically to str.strip().
  const bomOutcome = projectGoalArtifactLifecycle({
    goal_id: "g-bom-outcome",
    goal_status: "active",
    agent_open_count: 1,
    agent_id: null,
    milestone_runs: [
      { delivery_outcome: "\ufeffprimary_goal_outcome", evidence_ref: "r1" },
    ],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    acceptance_facts: baseAcceptanceFacts({ goal_id: "g-bom-outcome" }),
  });
  assert.deepEqual(bomOutcome.milestones, []);
  assert.equal(bomOutcome.lifecycle_phase, PHASE_QUALIFYING);

  for (const ws of ["\u0085", "\u001c", "\u001d", "\u001e", "\u001f"]) {
    const pyWsOutcome = projectGoalArtifactLifecycle({
      goal_id: "g-pyws-outcome",
      goal_status: "active",
      agent_open_count: 1,
      agent_id: null,
      milestone_runs: [
        { delivery_outcome: `${ws}primary_goal_outcome${ws}`, evidence_ref: "r1" },
      ],
      explicit_acceptance_gaps: null,
      work_lane: null,
      work_next_action: null,
      work_must_attempt: false,
      acceptance_facts: baseAcceptanceFacts({ goal_id: "g-pyws-outcome" }),
    });
    assert.equal((pyWsOutcome.milestones as Array<Record<string, unknown>>).length, 1);
    assert.equal(
      (pyWsOutcome.milestones as Array<Record<string, unknown>>)[0].reached,
      true,
    );
    assert.deepEqual(
      (pyWsOutcome.milestones as Array<Record<string, unknown>>)[0].reached_evidence_refs,
      ["r1"],
    );
  }

  // 2. Artifact lifecycle goal_status: U+FEFF-prefixed "closed" stays qualifying;
  //    U+0085 and U+001F-prefixed "closed" become PHASE_CLOSED.
  const bomClosed = projectGoalArtifactLifecycle({
    goal_id: "g-bom-closed",
    goal_status: "\ufeffclosed",
    agent_open_count: 1,
    agent_id: null,
    milestone_runs: [],
    explicit_acceptance_gaps: null,
    work_lane: null,
    work_next_action: null,
    work_must_attempt: false,
    acceptance_facts: baseAcceptanceFacts({ goal_id: "g-bom-closed" }),
  });
  assert.equal(bomClosed.lifecycle_phase, PHASE_QUALIFYING);

  for (const ws of ["\u0085", "\u001f"]) {
    const pyWsClosed = projectGoalArtifactLifecycle({
      goal_id: "g-pyws-closed",
      goal_status: `${ws}closed${ws}`,
      agent_open_count: 1,
      agent_id: null,
      milestone_runs: [],
      explicit_acceptance_gaps: null,
      work_lane: null,
      work_next_action: null,
      work_must_attempt: false,
      acceptance_facts: baseAcceptanceFacts({ goal_id: "g-pyws-closed" }),
    });
    assert.equal(pyWsClosed.lifecycle_phase, PHASE_CLOSED);
  }

  // 3. Acceptance observation selectStalledMetric: U+FEFF is non-blank content,
  //    U+0085 / U+001C are blank (fail closed), and padded IDs do not match unpadded rows.
  const action = "retain_verified_checkpoint_budget_exhausted";
  const bomMetric = selectStalledMetric({
    selected_metric_id: "\ufeff",
    recommended_action: action,
    stalled_metrics: [{ id: "\ufeff", budget_feasibility: { recommended_action: action } }],
  });
  assert.ok(bomMetric !== null);
  assert.equal(bomMetric.action, action);

  for (const ws of ["\u0085", "\u001c"]) {
    assert.equal(
      selectStalledMetric({
        selected_metric_id: ws,
        recommended_action: action,
        stalled_metrics: [{ id: ws, budget_feasibility: { recommended_action: action } }],
      }),
      null,
    );
  }
  assert.equal(
    selectStalledMetric({
      selected_metric_id: " metric-1 ",
      recommended_action: action,
      stalled_metrics: [{ id: "metric-1", budget_feasibility: { recommended_action: action } }],
    }),
    null,
  );
});
