import assert from "node:assert/strict";
import test from "node:test";
import {normalizeStrideDecision, strideControlContract, strideReviewMismatch} from "../../loopx/control_plane/work_items/stride_policy.ts";
import {buildVisionCheckpoint, VISION_REFRESH_REQUEST_SCHEMA} from "../../loopx/control_plane/goals/vision_checkpoint.ts";
import {projectReplanSemantics} from "../../loopx/control_plane/work_items/replan_semantics.ts";

const contextId = "replan-context-" + "a".repeat(24);
const decisionReviewTriggers = ["periodic_review_due", "typed_progress_repeat",
  "no_progress_streak", "repeated_action_loop", "external_progress_review_drift"];
const proposal = {schema_version: "stride_decision_v2", strategy_version: "evidence_conditioned_v1",
  reference_context_id: contextId, reference_obligation_id: "replan-" + "a".repeat(16), basis: "unexplained_gap", action: "switch", axes: {
    work_slice: {plan: "Build the complete alternate engine and compare it with the incumbent.", reason: "A partial component cannot test the end-to-end explanation."},
    route_distance: {plan: "Replace greedy selection with joint search; keep the objective fixed.", reason: "The gap may come from interactions greedy selection cannot capture."},
    validation_scope: {plan: "Run both engines on the same held-out inputs and compare full costs.", reason: "Existing independent coverage distinguishes the mechanisms."}}, next_probe: {
    scope: "Compare a bounded alternative route.", prediction: "The alternative explains the remaining gap.",
    adoption_criterion: "Retain an attributable validated gain.", cost_bound: "One complete experiment before expanding.", minimum_evidence: "An executed alternative and a controlled attributable comparison."}};
const packet = {schema_version: "goal_vision_replan_contract_v0", agent_id: "agent-a",
  vision_patch: {acceptance_summary: "Applicable evidence leaves a goal gap."}, path_delta: {
    schema_version: "goal_path_delta_v0", outcome: "replan", prior_assumption: "Local tuning could close the gap.",
    observed_reality: "Evidence leaves that explanation unresolved.", changed: ["Test an alternative mechanism."],
    evidence_refs: ["evidence:review"]}, stride_decision: proposal};
const request = {schema_version: VISION_REFRESH_REQUEST_SCHEMA, phase: "prepare", goal_id: "goal-a",
  agent_id: "agent-a", merge_patch: false, existing_agent_vision: null,
  require_path_delta_for_durable_change: false, agent_vision_packet: packet};

test("an absent recorded decision roundtrips without satisfying an enabled stride review", () => {
  for (const value of [undefined, null]) {
    const vision = buildVisionCheckpoint({...request,
      agent_vision_packet: {...packet, stride_decision: value}}).agent_vision as Record<string, unknown>;
    assert.equal(Object.hasOwn(vision, "stride_decision"), false);
    for (const kind of ["vision_acceptance_gap", ...decisionReviewTriggers]) {
      const obligation = {obligation_id: proposal.reference_obligation_id,
        triggers: [{kind}], replan_context: {
          stride_strategy: "evidence_conditioned_v1", context_id: contextId}};
      const observation_delta = {delta_kinds: ["new_surface"], evidence_novel: true};
      const missing = projectReplanSemantics({operation: "qualify", obligation,
        observation_delta, agent_vision: vision});
      assert.equal(missing.accepted, false, kind);
      assert.equal(missing.reason_code, "stride_decision_required", kind);
      assert.equal(projectReplanSemantics({operation: "qualify", obligation: {
        ...obligation, replan_context: {stride_strategy: "off", context_id: contextId}},
        observation_delta, agent_vision: vision}).reason_code, "stride_decision_required", kind);
    }
  }
  for (const value of [false, 0, "", [], {}]) {
    assert.throws(() => buildVisionCheckpoint({...request,
      agent_vision_packet: {...packet, stride_decision: value}}));
  }
});

test("previous-outcome claims need subsequent evidence; old comparison evidence remains usable", () => {
  const previous = "replan-decision-" + "b".repeat(24);
  const context = {evidence: [{evidence_ref: "evidence:before"}, {evidence_ref: "evidence:after"}],
    decision_followthrough: {previous_decision: {evidence_ref: previous},
      observations: [{evidence_ref: "evidence:after"}]}};
  const review = {reference_decision_ref: previous, adoption: "executed", information_gain: "new_evidence",
    goal_gain: "flat", evidence_refs: ["evidence:before"], lesson: "The complete comparison did not improve the objective."};
  const decision = {...proposal, previous_review: review};
  assert.match(String(strideReviewMismatch(decision, context)), /subsequent/);
  assert.equal(strideReviewMismatch({...decision, previous_review: {...review,
    evidence_refs: ["evidence:before", "evidence:after"]}}, context), null);
  const allUnknown = {...decision, previous_review: {...review,
    adoption: "unknown", information_gain: "unknown", goal_gain: "unknown", evidence_refs: []}};
  assert.match(String(strideReviewMismatch(allUnknown, context)),
    /cannot leave adoption, information_gain and goal_gain all unknown/);
  assert.equal(strideReviewMismatch(allUnknown, {...context,
    decision_followthrough: {previous_decision: {evidence_ref: previous}, observations: []}}), null);
});

test("another Todo's activity cannot establish execution or benefit of the declared experiment", () => {
  const previous = "replan-decision-" + "b".repeat(24);
  const context = {decision_followthrough: {previous_decision: {evidence_ref: previous},
    observations: [{evidence_ref: "evidence:other"}, {evidence_ref: "evidence:experiment"}],
    planned_work: [{todo_id: "todo-experiment", current: {status: "done"},
      observation_refs: ["evidence:experiment"]}]}};
  const review = {reference_decision_ref: previous, adoption: "executed", information_gain: "new_evidence",
    goal_gain: "improved", evidence_refs: ["evidence:other"], lesson: "An unrelated task completed."};
  const mismatch = String(strideReviewMismatch({...proposal, previous_review: review}, context));
  assert.match(mismatch, /declared work/);
  assert.match(mismatch, /reference_decision_ref/);
  assert.match(mismatch, /"unknown" for adoption and goal_gain/);
  assert.equal(strideReviewMismatch({...proposal, previous_review: {...review,
    adoption: "not_executed", goal_gain: "unknown"}}, context), null);
  // Negative experiments may complete; neither a score threshold nor success is required.
  assert.equal(strideReviewMismatch({...proposal, previous_review: {...review,
    goal_gain: "regressed", evidence_refs: ["evidence:experiment"]}}, context), null);
  const allUnknown = {...proposal, previous_review: {...review,
    adoption: "unknown", information_gain: "unknown", goal_gain: "unknown", evidence_refs: []}};
  assert.match(String(strideReviewMismatch(allUnknown, context)),
    /cannot leave adoption, information_gain and goal_gain all unknown/);
  assert.equal(strideReviewMismatch(allUnknown, {decision_followthrough: {
    previous_decision: {evidence_ref: previous, todo_id: "todo-experiment"},
    observations: [{evidence_ref: "evidence:other", todo_id: "todo-other"}],
    planned_work: [{todo_id: "todo-experiment", current: {status: "open"}, observation_refs: []}]}}), null);
});

test("a delivered Todo-less work-lane observation resolves the review", () => {
  const previous = "replan-decision-" + "b".repeat(24);
  // Managed inbox work-lane turns deliver observations with no linked Todo.
  const context = {decision_followthrough: {previous_decision: {evidence_ref: previous, todo_id: "todo-retained"},
    observations: [{evidence_ref: "evidence:inbox"}],
    periodic_retention: {todo_ids: ["todo-retained"]}}};
  const review = {reference_decision_ref: previous, adoption: "not_executed", information_gain: "unknown",
    goal_gain: "unknown", evidence_refs: ["evidence:inbox"], lesson: "The inbox lane consumed the window."};
  const decision = {...proposal, previous_review: review};
  // The control plane delivered this observation; citing it must not wedge
  // the session with a self-contradicting resolution demand.
  assert.equal(strideReviewMismatch(decision, context), null);
});

test("Explore review keeps bare lowercase digest revisions and unavailable null distinct", () => {
  const explore = {disposition: "deferred", considered_refs: [], reason: "Scoped later."};
  for (const revision of ["0123456789abcdef".repeat(4), null]) {
    const decision = normalizeStrideDecision({...proposal, explore_review: {...explore, revision}})[0]!;
    assert.equal((decision.explore_review as Record<string, unknown>).revision, revision);
  }
  for (const revision of ["A".repeat(64), "a".repeat(63), "a".repeat(65), "g".repeat(64),
      "sha256:" + "a".repeat(64)]) {
    assert.throws(() => normalizeStrideDecision({...proposal, explore_review: {...explore, revision}}),
      /explore_review requires a delivered revision/);
  }
});

test("each authored review list advertises and enforces its own three-reference bound", () => {
  const control = strideControlContract({stride_strategy: "evidence_conditioned_v1"})!;
  assert.equal(control.review_reference_limit, 3);
  const evidence = ["evidence:first", "evidence:second", "evidence:third"];
  const review = {reference_decision_ref: "replan-decision-" + "b".repeat(24), adoption: "unknown",
    information_gain: "unknown", goal_gain: "unknown", lesson: "Interpret three observations together.",
    evidence_refs: evidence};
  const explore = {revision: "a".repeat(64), disposition: "used", considered_refs: evidence, reason: "Compared three findings."};
  const decision = {...proposal, previous_review: review, explore_review: explore};
  assert.deepEqual(normalizeStrideDecision(decision)[0]!.previous_review, review);
  for (const extra of ["evidence:fourth", "evidence:first"]) {
    const refs = extra === "evidence:first" ? [extra, extra] : [...evidence, extra];
    assert.throws(() => normalizeStrideDecision({...decision, previous_review: {...review, evidence_refs: refs}}),
      /previous_review\.evidence_refs requires at most 3 distinct/);
    assert.throws(() => normalizeStrideDecision({...decision, explore_review: {...explore, considered_refs: refs}}),
      /explore_review\.considered_refs requires at most 3 distinct/);
  }
});

test("concrete independent plans retain action choice and fit the shared vision budget", () => {
  for (const basis of ["unexplained_gap", "uncertain_evidence", "supported_progress"]) {
    const decision = normalizeStrideDecision({...proposal, basis})[0]!;
    assert.deepEqual(decision.axes, proposal.axes);
    assert.equal(decision.action, "switch");
  }
  assert.equal(strideControlContract({stride_strategy: "off"}).strategy_version, "evidence_conditioned_v1");
  const contract = strideControlContract({stride_strategy: "evidence_conditioned_v1"});
  assert.deepEqual(contract.actions, ["grow", "switch", "verify"]);
  assert.equal(Object.hasOwn(contract, "adjustments"), false);
  const prepared = buildVisionCheckpoint(request);
  const decision = (prepared.agent_vision as Record<string, unknown>).stride_decision as Record<string, unknown>;
  assert.deepEqual(decision.axes, proposal.axes);
  const budget = (prepared.agent_vision as Record<string, unknown>).vision_budget as Record<string, unknown>;
  assert.ok(Number(budget.total_usage) < 1800);
});

test("goal-value questions are enabled review input, not persisted decisions or extra admission gates", () => {
  assert.equal(strideControlContract({stride_strategy: "off"}).strategy_version, "evidence_conditioned_v1");
  const contract = strideControlContract({stride_strategy: "evidence_conditioned_v1"}, proposal.reference_obligation_id);
  assert.deepEqual(Object.keys(contract.decision_value_review as object),
    ["work_slice", "route_distance", "validation_scope"]);
  const validation = (contract.decision_value_review as Record<string, string>).validation_scope;
  const work = (contract.decision_value_review as Record<string, string>).work_slice;
  const route = (contract.decision_value_review as Record<string, string>).route_distance;
  // These clauses are Agent-consumed behavior, not machine classification of
  // a failed check. Keep both decision value and the authority boundary visible.
  assert.match(validation, /identify its source and protected goal/);
  assert.match(validation, /compare the incumbent under the same relevant control/);
  assert.match(validation, /measure or bound the effect on the goal/);
  assert.match(validation, /finite diagnosis that can decide grow or switch/);
  assert.match(validation, /explicit rationale and retained counterevidence/);
  assert.match(validation, /cannot turn an earlier failure into a pass, relax an original constraint or override a frozen study criterion/);
  assert.match(validation, /readiness for an authorized informative evaluation/);
  assert.match(validation, /evidence sufficient to replace the incumbent/);
  assert.match(validation, /budget, feedback and permission limits/);
  assert.match(work, /first deliverable.*later gain/);
  assert.match(work, /recovering an avoidable initial quality deficit/);
  assert.match(route, /retained best artifact/);
  assert.match(route, /subsequent work actually implements/);
  assert.match(route, /generate a small set of genuinely different explanations or approaches/);
  assert.match(route, /representation, decomposition, search method or information source/);
  assert.match(route, /Contrast their predictions and full costs/);
  assert.match(route, /parameter variants of the same mechanism are not independent alternatives/);
  assert.match(route, /Missing feedback is a wait or evidence gap/);
  assert.match(validation, /artifact version, input conditions/);
  assert.match(validation, /feedback became available/);
  assert.match(validation, /not proof of restoration or continued execution/);
  // All existing legal choices remain valid without answering a new field.
  for (const action of ["grow", "switch", "verify"]) {
    const decision = normalizeStrideDecision({...proposal, action})[0]!;
    assert.equal(decision.action, action);
    assert.equal(Object.hasOwn(decision, "decision_value_review"), false);
  }
  // Copying read-only advice into a proposal cannot become new authority/state.
  assert.throws(() => normalizeStrideDecision({...proposal,
    decision_value_review: contract.decision_value_review}), /unsupported fields/);
});

test("invalid, ambiguous, oversized and misplaced control proposals fail authoring", () => {
  for (const patch of [{basis: "plateau_from_elapsed_time"}, {strategy_version: "future_v2"}, {strategy_version: undefined},
    {axes: {work_slice: "shrink", route_distance: "grow", validation_scope: "grow"}},
    {action: "shrink"}, {action: "hold"}, {action: "continue"}, {action: undefined}, {axis_reasons: {}},
    {axes: {...proposal.axes, work_slice: {plan: "", reason: "Incomplete scope."}}},
    {axes: {...proposal.axes, route_distance: {plan: "x".repeat(121), reason: "Oversized."}}},
    {axes: {...proposal.axes, validation_scope: {plan: "Full comparison.", reason: "x".repeat(97)}}},
    {axes: {...proposal.axes, work_slice: {...proposal.axes.work_slice, adjustment: "shrink"}}}, {next_probe: {...proposal.next_probe, minimum_evidence: ""}},
    {next_probe: {...proposal.next_probe, scope: "x".repeat(121)}}, {reference_context_id: "missing"},
    {permission: "execute_anything"}, {next_probe: {...proposal.next_probe, cost_bound: ""}}]) {
    assert.throws(() => buildVisionCheckpoint({...request, agent_vision_packet: {
      ...packet, stride_decision: {...proposal, ...patch}}}));
  }
  assert.throws(() => buildVisionCheckpoint({...request, agent_vision_packet: {
    ...packet, vision_patch: {...packet.vision_patch, stride_decision: proposal}, stride_decision: undefined}}), /agent_vision.stride_decision/);
  assert.throws(() => buildVisionCheckpoint({...request, agent_vision_packet: {
    ...packet, stride_decision: {...proposal, next_probe: {...proposal.next_probe, scope: "/Users/private-owner/file"}}}}), /private/);
});

test("an accepted schema and vector do not authorize work or certify gain; stale references cannot discharge a path review", () => {
  const vision = buildVisionCheckpoint(request).agent_vision;
  const obligation = {obligation_id: "replan-" + "a".repeat(16), triggers: [{kind: "vision_acceptance_gap"}],
    replan_context: {stride_strategy: "evidence_conditioned_v1", context_id: contextId}};
  assert.equal(projectReplanSemantics({operation: "qualify", obligation, agent_vision: vision}).accepted, true);
  const stale = projectReplanSemantics({operation: "qualify", obligation: {...obligation, obligation_id: "replan-" + "b".repeat(16)}, agent_vision: vision});
  // A changed live context from shared-pool churn cannot steal the admitted obligation.
  assert.equal(projectReplanSemantics({operation: "qualify", obligation: {...obligation,
    replan_context: {...obligation.replan_context, context_id: "replan-context-" + "b".repeat(24)}}, agent_vision: vision}).accepted, true);
  const legacyVision = {...packet, stride_decision: undefined};
  const missing = projectReplanSemantics({operation: "qualify", obligation, agent_vision: legacyVision});
  assert.equal(missing.accepted, false);
  assert.equal(missing.reason_code, "stride_decision_required");
  assert.equal(projectReplanSemantics({operation: "qualify", obligation: {...obligation,
    replan_context: {stride_strategy: "off", context_id: contextId}}, agent_vision: legacyVision}).reason_code, "stride_decision_required");
  assert.equal(stale.accepted, false);
  assert.equal(stale.reason_code, "stride_reference_obligation_mismatch");
  assert.equal(projectReplanSemantics({operation: "qualify", obligation, stride_decision: proposal}).accepted, false);
});

for (const kind of decisionReviewTriggers) test(`${kind} records stride even when progress, a successor or a blocker is the exit`, () => {
  const obligation = {obligation_id: proposal.reference_obligation_id,
    triggers: [{kind}],
    replan_context: {stride_strategy: "evidence_conditioned_v1", context_id: contextId}};
  const authored = buildVisionCheckpoint(request).agent_vision as Record<string, unknown>;
  const withoutDecision = {...authored, stride_decision: undefined};
  for (const outcome of ["new_surface", "new_runnable_successor", "new_concrete_blocker"]) {
    const observation_delta = {delta_kinds: [outcome], evidence_novel: true};
    const refused = projectReplanSemantics({operation: "qualify", obligation,
      observation_delta, agent_vision: withoutDecision});
    assert.equal(refused.accepted, false, outcome);
    assert.equal(refused.reason_code, "stride_decision_required", outcome);
    assert.equal(projectReplanSemantics({operation: "qualify", obligation,
      observation_delta, agent_vision: authored}).accepted, true, outcome);
    assert.equal(projectReplanSemantics({operation: "qualify", obligation: {...obligation,
      replan_context: {stride_strategy: "off", context_id: contextId}}, observation_delta}).reason_code, "stride_decision_required", outcome);
  }
  const stale = projectReplanSemantics({operation: "qualify", obligation,
    observation_delta: {delta_kinds: ["new_concrete_blocker"]},
    agent_vision: {...authored, stride_decision: {...proposal,
      reference_obligation_id: "replan-" + "b".repeat(16)}}});
  assert.equal(stale.accepted, false);
  assert.equal(stale.reason_code, "stride_reference_obligation_mismatch");
  const foreignContext = projectReplanSemantics({operation: "qualify", obligation,
    observation_delta: {delta_kinds: ["new_concrete_blocker"]},
    agent_vision: {...authored, stride_decision: {...proposal,
      reference_context_id: "replan-context-" + "b".repeat(24)}}});
  assert.equal(foreignContext.accepted, false);
  assert.equal(foreignContext.reason_code, "stride_review_basis_mismatch");
  const recovery = foreignContext.context_recovery as {
    replan_context: Record<string, unknown>;
    stride_control: Record<string, unknown>;
    received_context_id: unknown;
  };
  assert.deepEqual(recovery.replan_context, obligation.replan_context);
  assert.equal(recovery.stride_control.reference_context_id, contextId);
  assert.equal(recovery.received_context_id, "replan-context-" + "b".repeat(24));
  assert.equal(stale.context_recovery, undefined);
  // Returning the current facts must not alias or mutate the authority input.
  recovery.replan_context.context_id = "changed-by-consumer";
  assert.equal(obligation.replan_context.context_id, contextId);
  const bareDecision = projectReplanSemantics({operation: "qualify", obligation,
    observation_delta: {delta_kinds: ["new_concrete_blocker"]},
    agent_vision: {stride_decision: proposal}});
  assert.equal(bareDecision.accepted, false);
  assert.equal(bareDecision.reason_code, "stride_path_evidence_required");
});

for (const kind of decisionReviewTriggers) test(`${kind} can record a terminal decision without manufacturing a continuing path`, () => {
  const terminalPacket = {...packet,
    state: "no_followup", path_delta: {...packet.path_delta, outcome: "stop"}};
  const terminal = buildVisionCheckpoint({...request,
    agent_vision_packet: terminalPacket}).agent_vision as Record<string, unknown>;
  const obligation = {obligation_id: proposal.reference_obligation_id,
    triggers: [{kind}],
    replan_context: {stride_strategy: "evidence_conditioned_v1", context_id: contextId}};
  const observation_delta = {delta_kinds: ["coverage_backed_no_followup"]};
  assert.equal(projectReplanSemantics({operation: "qualify", obligation, observation_delta,
    agent_vision: {...terminal, stride_decision: undefined}}).accepted, false);
  assert.equal(projectReplanSemantics({operation: "qualify", obligation, observation_delta,
    agent_vision: terminal}).accepted, true);
});

for (const kind of decisionReviewTriggers) test(`${kind} cannot be silently settled by a successor Todo transition`, () => {
  const obligation = {obligation_id: proposal.reference_obligation_id,
    triggers: [{kind}]};
  const semantic_delta = {schema_version: "replan_semantic_delta_v0", accepted: true,
    obligation_id: proposal.reference_obligation_id, successor_todo_id: "todo_successor",
    outcomes: ["new_runnable_successor"], satisfying_outcomes: ["new_runnable_successor"]};
  const ack = {schema_version: "autonomous_replan_ack_v0", recorded: true,
    source: "todo_replan_successor_transition", semantic_delta};
  const candidate = {obligation, ack};
  assert.deepEqual(projectReplanSemantics({operation: "transition_eligibility", obligation,
    stride_strategy: "evidence_conditioned_v1"}), {allowed: false});
  const transition = {operation: "turn_transition", guard_scoped: true,
    selected_obligation_id: proposal.reference_obligation_id,
    transition_candidates: [candidate]};
  assert.equal(projectReplanSemantics({...transition, stride_strategy: "evidence_conditioned_v1"}).semantic_delta, null);
  assert.equal(projectReplanSemantics({...transition, stride_strategy: "off"}).semantic_delta, null);
  const bound = projectReplanSemantics({operation: "receipt_bound_obligation", guard_scoped: true,
    selected_obligation_id: proposal.reference_obligation_id, current_obligation: obligation,
    transition_candidates: [candidate], replay_phase: "open", stride_strategy: "evidence_conditioned_v1"});
  assert.equal((bound.obligation as Record<string, unknown>).resolution_mode, undefined);
});

for (const kind of decisionReviewTriggers) test(`${kind} can retain useful work through an evidenced decision without inventing progress`, () => {
  const obligation = {obligation_id: proposal.reference_obligation_id, triggers: [{kind}],
    replan_context: {stride_strategy: "evidence_conditioned_v1", context_id: contextId}};
  const requirements = projectReplanSemantics({operation: "requirements", obligation});
  assert.ok((requirements.required_any_of as string[]).includes("fresh_vision_path_outcome"));
  assert.ok(((requirements.writeback_contract as Record<string, unknown>).required_fields as string[])
    .includes("agent_vision.stride_decision"));
  for (const action of ["grow", "switch", "verify"]) {
    const vision = buildVisionCheckpoint({...request, agent_vision_packet: {...packet,
      path_delta: {...packet.path_delta, outcome: "continue"},
      stride_decision: {...proposal, action}}}).agent_vision;
    const result = projectReplanSemantics({operation: "qualify", obligation, agent_vision: vision});
    assert.equal(result.accepted, true, action);
    assert.deepEqual(result.satisfying_outcomes, ["fresh_vision_path_outcome"]);
  }
});

test("all three actions preserve independently planned complete work and validation", () => {
  const axes = {...proposal.axes,
    work_slice: {plan: "Finish the expanded engine and paired independent repetitions.", reason: "The complete experiment is needed to resolve uncertainty."},
    validation_scope: {plan: "Add independent replicates sufficient to distinguish the uncertain effect.", reason: "A single noisy result cannot support adoption."}};
  for (const action of ["grow", "switch", "verify"]) {
    const decision = normalizeStrideDecision({...proposal, basis: "uncertain_evidence", action, axes})[0]!;
    assert.deepEqual(decision.axes, axes);
    assert.equal(decision.action, action);
  }
});

test("Explore evidence and previous adoption are bound without inferring gain or granting authority", async () => {
  const {projectStrideExploreBasis, strideReviewMismatch} = await import("../../loopx/control_plane/work_items/stride_policy.ts");
  const basis = projectStrideExploreBasis({ok: true, goal_id: "goal-a", agent_id: "agent-a",
    graph_enabled: true, harness_enabled: true,
    graph: {writeback_results: [{finding_id: "finding-negative", node_id: "question-route", status: "refuted"}],
      result_page: {remaining: 4, revision: "b".repeat(64)}},
    harness: {selected_branches: [{todo_id: "todo-route", selection_status: "selected", actionable_open: true}]}}, "goal-a", "agent-a")!;
  const previous = "replan-decision-" + "b".repeat(24);
  const context = {stride_strategy: "evidence_conditioned_v1", explore_basis: basis,
    decision_followthrough: {previous_decision: {evidence_ref: previous}, observations: [{evidence_ref: "evidence:executed"}]}};
  const reviewed = {...proposal, previous_review: {reference_decision_ref: previous,
    adoption: "executed", information_gain: "new_evidence", goal_gain: "unknown", evidence_refs: ["evidence:executed"],
    lesson: "Execution gave new scoped evidence; target benefit remains unmeasured."},
    explore_review: {revision: basis.revision, disposition: "deferred", considered_refs: ["finding-negative"],
      reason: "Refutation covers different inputs; test the changed mechanism."}};
  const decision = normalizeStrideDecision(reviewed)[0]!;
  assert.equal(strideReviewMismatch(decision, context), null);
  assert.equal((decision.previous_review as Record<string, unknown>).goal_gain, "unknown");
  assert.match(String(strideReviewMismatch({...decision, previous_review: undefined}, context)), /previous/);
  assert.match(String(strideReviewMismatch({...decision, previous_review: {...reviewed.previous_review,
    reference_decision_ref: "replan-decision-" + "c".repeat(24)}}, context)), /previous/);
  assert.match(String(strideReviewMismatch({...decision, previous_review: {...reviewed.previous_review,
    evidence_refs: ["evidence:invented"]}}, context)), /undelivered/);
  assert.match(String(strideReviewMismatch({...decision, explore_review: {...reviewed.explore_review,
    revision: "c".repeat(64)}}, context)), /revision/);
  assert.match(String(strideReviewMismatch({...decision, explore_review: {...reviewed.explore_review,
    considered_refs: ["finding-foreign"]}}, context)), /foreign/);
  assert.equal((basis.result_page as Record<string, unknown>).remaining, 4); // Omitted evidence is not an empty graph.
  const measuredBasis = projectStrideExploreBasis({ok: true, goal_id: "goal-a", agent_id: "agent-a",
    graph_enabled: true, harness_enabled: true,
    graph: {writeback_results: [{finding_id: "finding-negative", node_id: "question-route", status: "refuted"}],
      measurement_feedback: [{node_id: "question-route", metric: "quality", unit: "points", higher_is_better: true,
        best: {finding_id: "finding-negative", candidate_ref: "candidate:b", evidence_ref: "result:b", value: 20},
        latest: {finding_id: "finding-negative", measurement: {metric: "quality", unit: "points", higher_is_better: true,
          candidate_ref: "candidate:b", evidence_ref: "result:b", value: 20}}, improvement: 10}],
      omitted_measurement_feedback: 1,
      measurement_feedback_page: {total: 4, offset: 0, limit: 3, remaining: 1, revision: "b".repeat(64),
        next_command: ["loopx", "explore", "turn-context", "--result-offset", "3", "--result-revision", "b".repeat(64)]},
      work_yardsticks: [{todo_id: "todo-route", node_id: "question-route", source_finding_id: "finding-negative",
        comparison_candidate_ref: "candidate:b", proxy_order_reversed: true}],
      omitted_work_yardsticks: 2,
      result_page: {remaining: 4, revision: "b".repeat(64)}},
    harness: {selected_branches: [{todo_id: "todo-route", selection_status: "selected", actionable_open: true}]}}, "goal-a", "agent-a")!;
  assert.equal(measuredBasis.revision, basis.revision);
  const feedback = measuredBasis.measurement_feedback as Record<string, unknown>[];
  const feedbackPage = measuredBasis.measurement_feedback_page as {remaining: unknown; next_command: string[]};
  assert.equal(feedback[0].improvement, 10);
  assert.deepEqual(feedback[0].latest, {candidate_ref: "candidate:b", value: 20});
  assert.deepEqual(feedback[0].best, {candidate_ref: "candidate:b", value: 20});
  assert.equal(feedbackPage.remaining, 1);
  assert.equal(feedbackPage.next_command.at(-1), "b".repeat(64));
  assert.equal(measuredBasis.omitted_measurement_feedback, 1);
  assert.equal((measuredBasis.work_yardsticks as Record<string, unknown>[])[0].proxy_order_reversed, true);
  assert.equal(measuredBasis.omitted_work_yardsticks, 2);
  assert.throws(() => projectStrideExploreBasis({ok: true, goal_id: "foreign", agent_id: "agent-a"}, "goal-a", "agent-a"), /scope/);
  const unavailable = projectStrideExploreBasis({ok: false, goal_id: "goal-a", agent_id: "agent-a"}, "goal-a", "agent-a")!;
  const unknown = normalizeStrideDecision({...proposal, explore_review: {revision: null, disposition: "unavailable",
    considered_refs: [], reason: "Source unavailable; no applicability or utility inference."}})[0]!;
  assert.equal(strideReviewMismatch(unknown, {explore_basis: unavailable}), null);
  assert.match(String(strideReviewMismatch(decision, {explore_basis: unavailable})), /undelivered|revision/);
  for (const disposition of ["no_applicable_evidence", "unavailable"] as const) {
    const emptyExplore = normalizeStrideDecision({...proposal, explore_review: {revision: null, disposition,
      considered_refs: [], reason: "No Explore sources were delivered."}})[0]!;
    assert.equal(strideReviewMismatch(emptyExplore, {}), null, disposition);
    const qualified = projectReplanSemantics({
      operation: "qualify",
      obligation: {
        obligation_id: proposal.reference_obligation_id,
        triggers: [{kind: "periodic_review_due"}],
        replan_context: {stride_strategy: "evidence_conditioned_v1", context_id: contextId},
      },
      agent_vision: buildVisionCheckpoint({...request, agent_vision_packet: {...packet, stride_decision: emptyExplore}}).agent_vision,
    });
    assert.equal(qualified.accepted, true, disposition);
  }
  const deferredWithoutBasis = normalizeStrideDecision({...proposal, explore_review: {revision: null, disposition: "deferred",
    considered_refs: [], reason: "Deferred without delivered basis."}})[0]!;
  assert.match(String(strideReviewMismatch(deferredWithoutBasis, {})), /delivered scoped basis/);
  assert.match(String(strideReviewMismatch({...decision, previous_review: undefined}, {})), /delivered scoped basis/);
});

test("recorded fixed-vector decisions remain readable but cannot be newly authored", async () => {
  const {normalizeRecordedStrideDecision} = await import("../../loopx/control_plane/work_items/stride_policy.ts");
  const {action, axes, ...legacy} = proposal;
  const {minimum_evidence, ...oldProbe} = legacy.next_probe;
  const recorded = {...legacy, schema_version: "stride_decision_v1", next_probe: oldProbe};
  assert.equal((normalizeRecordedStrideDecision(recorded)?.axes as Record<string, unknown> | undefined)?.work_slice, "shrink");
  assert.equal((normalizeStrideDecision(recorded)[0]?.axes as Record<string, unknown> | undefined)?.work_slice, "shrink");
  const oldVision = {...packet, stride_decision: recorded};
  assert.equal(projectReplanSemantics({operation: "qualify", obligation: {obligation_id: proposal.reference_obligation_id,
    triggers: [{kind: "vision_acceptance_gap"}], replan_context: {stride_strategy: "evidence_conditioned_v1"}}, agent_vision: oldVision}).accepted, false);
  assert.equal(projectReplanSemantics({operation: "qualify", obligation: {obligation_id: proposal.reference_obligation_id,
    triggers: [{kind: "vision_acceptance_gap"}], replan_context: {stride_strategy: "off"}}, agent_vision: oldVision}).reason_code, "stride_decision_required");
  assert.throws(() => normalizeRecordedStrideDecision({...recorded, axes: {work_slice: "grow"}}), /historical/);
});

test("unrelated shared-pool churn keeps the evidence basis; changed scoped evidence does not", async () => {
  const {projectStrideExploreBasis} = await import("../../loopx/control_plane/work_items/stride_policy.ts");
  const source = {ok: true, goal_id: "goal-a", agent_id: "agent-a", graph_enabled: true, harness_enabled: true,
    graph: {writeback_results: [{finding_id: "finding-route", node_id: "route", status: "tentative", summary: "Inputs A only."}]},
    harness: {candidate_count: 1, selected_branches: []}};
  const first = projectStrideExploreBasis(source, "goal-a", "agent-a")!;
  assert.equal(projectStrideExploreBasis({...source, harness: {...source.harness, candidate_count: 100}}, "goal-a", "agent-a")!.revision, first.revision);
  assert.notEqual(projectStrideExploreBasis({...source, graph: {writeback_results: [
    {...source.graph.writeback_results[0], summary: "Different inputs and evidence."}]}}, "goal-a", "agent-a")!.revision, first.revision);
});


test("historical off-mode probes preserve normalized text and its reported budget", () => {
  const expected = {scope: "One complete experiment.", prediction: "Distinguish the remaining explanations.",
    adoption_criterion: "Retain a validated gain.", cost_bound: "One bounded comparison."};
  const historical = {schema_version: "stride_decision_v1", strategy_version: proposal.strategy_version,
    reference_context_id: proposal.reference_context_id, reference_obligation_id: proposal.reference_obligation_id,
    basis: "unexplained_gap", next_probe: Object.fromEntries(Object.entries(expected)
      .map(([key, value]) => [key, " ".repeat(4000) + value + " ".repeat(4000)]))};
  const [normalized, usage] = normalizeStrideDecision(historical);
  assert.deepEqual(normalized!.next_probe, expected);
  for (const [key, value] of Object.entries(expected)) assert.equal(usage[`stride_decision.next_probe.${key}`], value.length);
  const authored = buildVisionCheckpoint({...request, agent_vision_packet: {...packet, stride_decision: historical}});
  assert.deepEqual((authored.agent_vision as Record<string, unknown>).stride_decision, normalized);
});


test("independent v1 records preserve their values but cannot satisfy a current enabled review", () => {
  const {action, ...base} = proposal;
  const historical = {...base, schema_version: "stride_decision_v1",
    axes: {work_slice: "shrink", route_distance: "grow", validation_scope: "hold"},
    axis_reasons: {work_slice: "Old rationale.", route_distance: "Old route rationale.", validation_scope: "Old coverage rationale."}};
  assert.deepEqual(normalizeStrideDecision(historical)[0], historical);
  const obligation = {obligation_id: proposal.reference_obligation_id, triggers: [{kind: "vision_acceptance_gap"}],
    replan_context: {stride_strategy: "evidence_conditioned_v1"}};
  assert.equal(projectReplanSemantics({operation: "qualify", obligation,
    agent_vision: {...packet, stride_decision: historical}}).reason_code, "stride_decision_required");
  assert.equal(projectReplanSemantics({operation: "qualify", obligation: {...obligation,
    replan_context: {stride_strategy: "off"}}, agent_vision: {...packet, stride_decision: historical}}).reason_code, "stride_decision_required");
  assert.throws(() => normalizeStrideDecision({...historical, action: "verify"}), /unsupported/);
  const withReviews = {...proposal,
    previous_review: {reference_decision_ref: "replan-decision-" + "b".repeat(24), adoption: "executed",
      information_gain: "new_evidence", goal_gain: "flat", evidence_refs: ["evidence:executed"],
      lesson: "The completed alternative did not improve the target; retain scoped evidence."},
    explore_review: {revision: "c".repeat(64), disposition: "used", considered_refs: ["finding-route"],
      reason: "The comparison covers this assumption; do not repeat unchanged inputs."}};
  const prepared = buildVisionCheckpoint({...request, agent_vision_packet: {...packet, stride_decision: withReviews}});
  const budget = (prepared.agent_vision as Record<string, unknown>).vision_budget as Record<string, unknown>;
  assert.ok(Number(budget.total_usage) < 1800);
});

// Shared review guidance does not enable the opt-in stride proposal contract.
test("shared replan guidance retains stride-off isolation and bounded enabled authoring", () => {
  const requirements = (strategy: string) => projectReplanSemantics({operation: "requirements",
    obligation: {obligation_id: proposal.reference_obligation_id, triggers: [{kind: "periodic_review_due"}],
      replan_context: {stride_strategy: strategy, context_id: contextId}}});
  const off = requirements("off");
  const enabled = requirements("evidence_conditioned_v1");
  assert.deepEqual(off, enabled);
  assert.ok((off.planning_guidance as string[]).length > 0);
  assert.ok(((off.writeback_contract as Record<string, unknown>).required_fields as string[])
    .includes("agent_vision.stride_decision"));
  assert.ok(((enabled.writeback_contract as Record<string, unknown>).required_fields as string[])
    .includes("agent_vision.stride_decision"));
  const contract = strideControlContract({stride_strategy: "evidence_conditioned_v1", context_id: contextId}, proposal.reference_obligation_id)!;
  assert.deepEqual(enabled.stride_control, contract);
  const example = contract.minimal_example as Record<string, unknown>;
  assert.equal(normalizeStrideDecision(example)[0]!.action, "verify");
  const prepared = buildVisionCheckpoint({...request, agent_vision_packet: {...packet, stride_decision: example}});
  assert.ok(Number(((prepared.agent_vision as Record<string, unknown>).vision_budget as Record<string, unknown>).total_usage) < 1800);
});

test("fresh Vision authoring advertises the stride decision its validator requires", () => {
  for (const kind of ["required_agent_vision_missing", "vision_acceptance_gap"]) {
    for (const strategy of ["off", "evidence_conditioned_v1"]) {
      const obligation = {obligation_id: proposal.reference_obligation_id, triggers: [{kind}],
        replan_context: {stride_strategy: strategy, context_id: contextId}};
      const requirements = projectReplanSemantics({operation: "requirements", obligation});
      const fields = (requirements.writeback_contract as {required_fields: string[]}).required_fields;
      const {stride_decision, ...vision} = packet;
      const without = projectReplanSemantics({operation: "qualify", obligation, agent_vision: vision});
      const withDecision = projectReplanSemantics({operation: "qualify", obligation,
        agent_vision: {...vision, stride_decision}});
      assert.equal(fields.includes("agent_vision.stride_decision"), without.reason_code === "stride_decision_required", kind);
      assert.equal(withDecision.accepted, true, kind);
    }
  }
});

test("all decision codecs reject non-string reference identities without coercion", () => {
  const {minimum_evidence: _, ...probe} = proposal.next_probe;
  const fixed = {...proposal, schema_version: "stride_decision_v1", next_probe: probe};
  delete (fixed as Record<string, unknown>).action;
  delete (fixed as Record<string, unknown>).axes;
  const independent = {...proposal, schema_version: "stride_decision_v1",
    axes: {work_slice: "grow", route_distance: "hold", validation_scope: "grow"},
    axis_reasons: {work_slice: "Complete work.", route_distance: "Keep method.", validation_scope: "Check outcomes."}};
  delete (independent as Record<string, unknown>).action;
  for (const base of [proposal, fixed, independent]) {
    for (const field of ["reference_context_id", "reference_obligation_id"] as const) {
      for (const malformed of [[base[field]], {value: base[field]}]) {
        assert.throws(() => normalizeStrideDecision({...base, [field]: malformed}), /string/);
      }
    }
  }
  for (const axes of [null, false, {work_slice: "shrink", route_distance: "grow", validation_scope: "shrink", extra: "hold"}]) {
    assert.throws(() => normalizeStrideDecision({...fixed, axes}));
  }
  const previous = {reference_decision_ref: "replan-decision-" + "c".repeat(24), adoption: "unknown",
    information_gain: "unknown", goal_gain: "unknown", evidence_refs: [], lesson: "Unknown."};
  const explore = {revision: "d".repeat(64), disposition: "deferred", considered_refs: [], reason: "Scoped later."};
  for (const wrap of [(v: string) => [v], (v: string) => ({value: v})]) {
    assert.throws(() => normalizeStrideDecision({...proposal, previous_review: {...previous, reference_decision_ref: wrap(previous.reference_decision_ref)}}), /string/);
    assert.throws(() => normalizeStrideDecision({...proposal, explore_review: {...explore, revision: wrap(explore.revision)}}), /string/);
  }
  const initialContract = strideControlContract({stride_strategy: "evidence_conditioned_v1", context_id: contextId}, proposal.reference_obligation_id)!;
  assert.equal(initialContract.previous_decision_ref, null);
  assert.equal(initialContract.explore_basis, null);
  assert.match(String(initialContract.rule), /Omit previous_review when stride_control\.previous_decision_ref is null/);
  assert.match(String(initialContract.rule), /When stride_control\.explore_basis is null, omit explore_review or report no_applicable_evidence or unavailable/);
  assert.match(String(initialContract.rule), /post-decision evidence \(decision_followthrough or scoped history\)\..*All three unknowns are valid only when no attributable bound-Todo history exists/);
});

test("stride_decision_v3 provides lightweight always-on default stride without weakening governance", () => {
  const contract = strideControlContract(
    {stride_strategy: "evidence_conditioned_v1", context_id: contextId},
    proposal.reference_obligation_id,
  )!;
  assert.equal(contract.compact_schema, "stride_decision_v3");
  assert.match(String(contract.rule), /compact_authoring \(stride_decision_v3: string axes, 2-field next_probe\)/);
  const compactAuthoring = contract.compact_authoring as Record<string, unknown>;
  assert.equal(compactAuthoring.schema_version, "stride_decision_v3");
  assert.deepEqual(compactAuthoring.required_fields, [
    "schema_version", "reference_context_id", "reference_obligation_id",
    "basis", "action", "axes", "next_probe",
  ]);
  assert.equal(compactAuthoring.axis_limit, 160);
  assert.deepEqual(compactAuthoring.required_probe_fields, ["scope", "minimum_evidence"]);
  const compactFromContract = compactAuthoring.minimal_example as Record<string, unknown>;
  assert.equal(compactFromContract.schema_version, "stride_decision_v3");
  assert.equal(Object.hasOwn(compactFromContract, "strategy_version"), false);
  assert.ok(
    JSON.stringify(compactFromContract).length < JSON.stringify(contract.minimal_example).length,
    "compact_authoring.minimal_example must be materially lighter than stride_decision_v2 minimal_example",
  );
  const [normalizedContractExample] = normalizeStrideDecision(compactFromContract);
  assert.equal(normalizedContractExample?.schema_version, "stride_decision_v3");
  assert.equal(normalizedContractExample?.strategy_version, "evidence_conditioned_v1");

  const followContract = strideControlContract(
    {
      stride_strategy: "evidence_conditioned_v1",
      context_id: contextId,
      decision_followthrough: {previous_decision: {evidence_ref: "replan-decision-" + "a".repeat(24)}},
      explore_basis: {availability: "available", revision: "b".repeat(64)},
    },
    proposal.reference_obligation_id,
  )!;
  const followCompact = followContract.compact_authoring as Record<string, unknown>;
  assert.ok((followCompact.required_fields as string[]).includes("previous_review"));
  assert.ok((followCompact.required_fields as string[]).includes("explore_review"));
  const followCompactExample = followCompact.minimal_example as Record<string, unknown>;
  assert.ok(followCompactExample.previous_review);
  assert.ok(followCompactExample.explore_review);

  const compactDecision = {
    schema_version: "stride_decision_v3",
    reference_context_id: contextId,
    reference_obligation_id: proposal.reference_obligation_id,
    basis: "supported_progress",
    action: "grow",
    axes: {
      work_slice: "Ship implementation and parity tests in one bounded slice.",
      route_distance: "Keep current control-plane owner; no competing bottleneck.",
      validation_scope: "Run unit, parity, and maintainability ratchet checks.",
    },
    next_probe: {
      scope: "Verify end-to-end delivery under real canonical state.",
      minimum_evidence: "Passing parity tests and verified writeback receipt.",
    },
  };
  assert.ok(
    JSON.stringify(compactDecision).length < JSON.stringify(contract.minimal_example).length,
    "stride_decision_v3 must be materially lighter than stride_decision_v2 minimal_example",
  );

  const [normalized, usage] = normalizeStrideDecision(compactDecision);
  assert.ok(normalized);
  assert.equal(normalized.schema_version, "stride_decision_v3");
  assert.equal(normalized.strategy_version, "evidence_conditioned_v1");
  assert.equal(Object.keys(normalized.next_probe as object).length, 2);
  assert.ok(usage["stride_decision.axes.work_slice"] > 0);

  const checkpoint = buildVisionCheckpoint({
    ...request,
    agent_vision_packet: {...packet, stride_decision: compactDecision},
  });
  const vision = checkpoint.agent_vision as Record<string, unknown>;
  const budget = vision.vision_budget as Record<string, unknown>;
  const limits = budget.field_limits as Record<string, number>;
  assert.equal(limits["stride_decision.axes.work_slice"], 160);
  assert.equal(limits["stride_decision.next_probe.scope"], 120);
  assert.equal(limits["stride_decision.next_probe.minimum_evidence"], 120);
  assert.equal(Object.hasOwn(limits, "stride_decision.next_probe.cost_bound"), false);

  const qualified = projectReplanSemantics({
    operation: "qualify",
    obligation: {
      obligation_id: proposal.reference_obligation_id,
      replan_context: {context_id: contextId},
      triggers: [{kind: "periodic_review_due"}],
    },
    agent_vision: vision,
  });
  assert.equal(qualified.accepted, true);
  assert.deepEqual(qualified.satisfying_outcomes, ["fresh_vision_path_outcome"]);

  // Optional next_probe fields remain supported and validated when provided.
  const enriched = normalizeStrideDecision({
    ...compactDecision,
    next_probe: {...compactDecision.next_probe, cost_bound: "One bounded run."},
  })[0]!;
  assert.equal((enriched.next_probe as Record<string, unknown>).cost_bound, "One bounded run.");

  // Rubber-stamp direction tokens, missing minimum_evidence, invalid strategy_version,
  // private text, and misplaced stride_decision_v3 all fail closed.
  for (const invalid of [
    {axes: {...compactDecision.axes, work_slice: "grow"}},
    {axes: {...compactDecision.axes, route_distance: "hold"}},
    {axes: {...compactDecision.axes, validation_scope: "shrink"}},
    {axes: {...compactDecision.axes, work_slice: "x".repeat(161)}},
    {next_probe: {scope: "Only scope without evidence."}},
    {strategy_version: "off"},
    {next_probe: {...compactDecision.next_probe, scope: "/Users/private-owner/file"}},
  ]) {
    assert.throws(() => buildVisionCheckpoint({
      ...request,
      agent_vision_packet: {...packet, stride_decision: {...compactDecision, ...invalid}},
    }));
  }
  assert.throws(() => buildVisionCheckpoint({
    ...request,
    agent_vision_packet: {
      ...packet,
      vision_patch: {...packet.vision_patch, stride_decision: compactDecision},
      stride_decision: undefined,
    },
  }), /agent_vision\.stride_decision/);
});
