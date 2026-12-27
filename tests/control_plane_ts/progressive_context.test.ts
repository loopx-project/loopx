import assert from "node:assert/strict";
import test from "node:test";
import {visionAuthoringContract} from "../../loopx/control_plane/goals/vision_checkpoint.ts";
import {exploreResultWritebackAffordance} from "../../loopx/control_plane/capabilities/explore_context_delivery.ts";
import {contextReadSectionDigests, initialContextReadPointers, inlineNormalWorkOpening, pendingInboxSettlementSelectors,
  prepareProgressiveContextDelivery, progressiveContextPlan} from "../../loopx/control_plane/quota/progressive_context.ts";
import {evaluateTurnEnvelope} from "../../loopx/control_plane/quota/turn_envelope.ts";
import {evaluateGoalAgentContext} from "../../loopx/control_plane/goal_agent_context.ts";
import {validateTurnContextContribution} from "../../loopx/control_plane/turn_driver/capability_context.ts";
import {expandCliVisionAuditForRead, referenceExploreGuidance}
  from "../../loopx/control_plane/quota/turn_envelope_references.ts";
import {FULL_OUTCOME_READ_GUIDANCE, PROGRESSIVE_OUTCOME_READ_GUIDANCE} from "../../loopx/control_plane/work_items/interaction_contract.ts";

const outcome = {id: "o", objective: "Keep all requirements.", revision: 1, owner_agent_id: "a", todo_ids: ["t"],
  sources: [{ref: "original", summary: "Supporting history."}], requirements: [{id: "r", description: "Final stop.",
    status: "unverified", planning_satisfied: false, agent_review: {id: "r", conclusion: "unmet", note: "Why it failed.",
      evidence_refs: ["negative"], basis_current: false, independently_verified: false}}]};
const source = {source: "goal_acceptance", reason: "Adopt the current objective. " + FULL_OUTCOME_READ_GUIDANCE,
  content: {status: "loaded", goal_acceptance_contract: {outcome_requirements: {
    schema_version: "loopx_goal_outcomes_v0", outcomes: [outcome]}}}};

test("initial navigation carries only validated context for the bound Todo", () => {
  const identity = {goal_id: "fixture-goal", agent_id: "agent-a", todo_id: "todo-a",
    effect_id: "fixture-effect", turn_instance_id: "fixture-turn"};
  const agent = {agent_id: identity.agent_id, registered: true};
  const result = {
    context_fields: {fixture_advice: {guidance: ["Check the validation result."]}},
    instructions: ["Advisory only."], result_fields: {}, readback: {fixture_status: {ok: true}},
  };
  const context = {
    schema_version: "loopx_turn_envelope_v1", ok: true, should_run: true,
    goal_id: identity.goal_id, agent_identity: agent, effective_action: "normal_run", normal_delivery_allowed: true,
    selected_todo: {todo_id: identity.todo_id, text: "Verify the artifact."},
    scheduler_hint: {action: "run_now", app_automation: {host_action: "none"}},
    heartbeat_receipt: {turn_instance_id: identity.turn_instance_id, status: "committed", settlement_identity: identity},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0", mode: "bounded_delivery",
      user_channel: {action_required: false, notify: "DONT_NOTIFY"},
      agent_channel: {delivery_allowed: true, must_attempt: true, quiet_noop_allowed: false, required_reads: [],
        work_context: {complete: true, selected_todo_text_verified: true, selected_todo_ref: "selected_todo"}},
      cli_channel: {
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: [
          {kind: "durable_writeback", owner: "agent", semantic_closeout_command_template: "settle the original Turn"},
        ]},
        execution_preparation: {state: "ready", todo_id: identity.todo_id},
      },
    },
    ...result.readback,
  };
  const contributionFor = (source: typeof context) => validateTurnContextContribution({
    source: {...source, agent_id: agent.agent_id}, result,
    registration: {capability_id: "fixture-context", hook_id: "fixture.context", readback_slots: ["fixture_status"],
      max_result_bytes: 4096},
  });
  const contribution = contributionFor(context);
  const admitted = {...context, turn_context_contributions: [contribution]};
  const path = "/turn_context_contributions/";
  const contributionPointers = (value: Record<string, unknown>) =>
    initialContextReadPointers(value, []).filter(pointer => pointer.startsWith(path));

  assert.deepEqual(contributionPointers(admitted),
    [path + "0/context_fields", path + "0/instructions"]);
  assert.ok(inlineNormalWorkOpening(context, {}));
  assert.equal(inlineNormalWorkOpening(admitted, {}), undefined);
  const scope = {goal_id: identity.goal_id, agent_id: identity.agent_id, todo_id: identity.todo_id};
  const guidance = evaluateGoalAgentContext({phase: "before_plan", scope,
    capability_improvement: {mode: "bounded", max_trials: 0}});
  assert.ok(guidance);
  const withGuidance = {...context, interaction_contract: {...context.interaction_contract, agent_context: guidance}};
  const address = "/interaction_contract/agent_context";
  const planning = (packet: Record<string, unknown>) =>
    initialContextReadPointers(packet, []).filter(path => path === address);
  assert.deepEqual(planning(context), []);
  assert.deepEqual(planning(withGuidance), [address]);
  const both = {...withGuidance, turn_context_contributions: [contributionFor(withGuidance)]};
  assert.deepEqual(contributionPointers(both), contributionPointers(admitted));
  assert.deepEqual(planning(both), [address]);
  assert.equal(inlineNormalWorkOpening(withGuidance, {}), undefined);
  for (const mismatch of [{phase: "after_delegate_result"}, {authority: "other"},
    {scope: {...scope, todo_id: "other"}}, {scope: {...scope, agent_id: "other"}}, {scope: {...scope, goal_id: "other"}}])
    assert.deepEqual(planning({...context, interaction_contract: {...context.interaction_contract,
      agent_context: {...guidance, ...mismatch}}}), []);
  for (const altered of [
    {...withGuidance, should_run: false},
    {...withGuidance, normal_delivery_allowed: false},
    {...withGuidance, goal_id: "other"},
    {...withGuidance, agent_identity: {...agent, agent_id: "other"}},
    {...withGuidance, selected_todo: {todo_id: "other"}},
    {...withGuidance, heartbeat_receipt: {...context.heartbeat_receipt, settlement_binding_owed: true}},
    {...withGuidance, interaction_contract: {...withGuidance.interaction_contract,
      cli_channel: {...context.interaction_contract.cli_channel, selection_required: true}}},
  ]) assert.deepEqual(planning(altered), []);
  const staged = {...both, effective_action: "autonomous_replan_required", normal_delivery_allowed: false,
    replan_action_packet: {schema_version: "replan_action_packet_v0", decision: "replan_required", review: "read review"},
    interaction_contract: {...both.interaction_contract,
      agent_channel: {...context.interaction_contract.agent_channel, delivery_allowed: false},
      cli_channel: {spend_allowed_now: false, settlement_identity: identity}}};
  assert.deepEqual(planning(staged), [address]);
  assert.deepEqual(contributionPointers(staged), []);
  assert.deepEqual(planning({...staged, replan_action_packet: {...staged.replan_action_packet, settlement_only: true}}), []);
  assert.deepEqual(planning({...staged, heartbeat_receipt: {...context.heartbeat_receipt,
    settlement_identity: {...identity, effect_id: "other"}}}), []);
  for (const unbound of [
    context,
    {...admitted, normal_delivery_allowed: false},
    {...admitted, selected_todo: {todo_id: "todo-b"}},
    {...admitted, agent_identity: {...agent, agent_id: "agent-b"}},
    {...admitted, heartbeat_receipt: {...context.heartbeat_receipt, settlement_binding_owed: true}},
    {...admitted, heartbeat_receipt: {...context.heartbeat_receipt, settlement_identity: {...identity, effect_id: "other"}}},
    {...admitted, fixture_status: {ok: false}},
    {...admitted, turn_context_contributions: [{...contribution, basis_digest: "damaged"}]},
  ]) assert.deepEqual(contributionPointers(unbound), []);
});

test("observed opening reuses the verified CLI audit view without consuming a reference as text", () => {
  const identity = {goal_id: "goal", agent_id: "agent", todo_id: "todo", effect_id: "next-effect"};
  const auditAddress = ["interaction_contract", "cli_channel", "vision_continuation_audit"];
  const auditPointer = "/" + auditAddress.join("/");
  const audit = {
    required: true, recommended_action: "Verify current closeout evidence.",
    required_before_closeout: ["Scope verification"],
    vision_gap_judge: {done: false, decision: "continue", reason: "Read evidence from the current verified source. ".repeat(32)},
  };
  const context = {
    schema_version: "loopx_turn_envelope_v1", effective_action: "normal_run", ok: true,
    goal_id: "goal", agent_id: "agent", registry: "registry", runtime_root: "runtime",
    normal_delivery_allowed: true, selected_todo: {todo_id: "todo"}, heartbeat_receipt: {settlement_identity: identity},
    vision_continuation_audit: {schema_version: "vision_continuation_audit_v0", ...audit, acceptance_gaps: []},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0", agent_channel: {delivery_allowed: true},
      cli_channel: {
        execution_preparation: {state: "ready", todo_id: "todo"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity,
          ordered_steps: [{kind: "durable_writeback", owner: "agent", precondition: "Verify delivery."}]},
        vision_continuation_audit: {
          projection_ref: "$.vision_continuation_audit", projection_view: "cli_channel", required: true,
        },
      },
    },
  };
  const {interaction_contract: contract} = context;
  const shown = {...context, interaction_contract: {...contract, cli_channel: {...contract.cli_channel,
    vision_continuation_audit: audit}}};
  const consumed = contextReadSectionDigests({context: shown}, [auditAddress]);

  function observed(value: typeof context, consumed_pointers: Record<string, unknown>) {
    const request = {context: value, consumed_pointers, observe_first_read: true, include_initial_read_plan: true,
      scope: {goal_id: "goal", agent_id: "agent", session_id: "session", context_epoch: "epoch"},
      capture_id: "cap", surface: "complete_turn", native_projection: {path: "projection.json", sha256: "a".repeat(64)}};
    const result = prepareProgressiveContextDelivery(request, [], ["ok", "goal_id", "effective_action"]);
    const edits = result.changes as {path: string[]; value?: unknown}[];
    const observed = edits.filter(edit => edit.path[0] === "observed_first_read" && edit.path[1] === "reused");
    const record = observed.find(edit => edit.path.length === 2)?.value as Record<string, unknown> | undefined;
    return observed.find(edit => edit.path[2] === auditPointer)?.value ?? record?.[auditPointer];
  }
  const before = structuredClone(context);
  assert.equal(observed(context, {}), undefined);
  assert.equal(observed(context, consumed), consumed[auditPointer]);
  assert.deepEqual(context, before);

  const changed = structuredClone(context);
  changed.vision_continuation_audit.recommended_action = "Apply the fresh approval condition.";
  assert.equal(observed(changed, consumed), undefined);
  const wrong = structuredClone(context);
  wrong.interaction_contract.cli_channel.vision_continuation_audit.projection_ref = "$.other_audit";
  assert.equal(observed(wrong, consumed), undefined);
});

test("initial navigation keeps unknown supporting-index obligations whole", () => {
  const known = {coverage_confirmed: false, read_before_dependent_work: true,
    pointers: ["/supporting/evidence"], source: {path: "complete.json", sha256: "fixture-digest"}};
  const base = "/context_details/unread_context_index";
  for (const index of [{...known, future_obligation: "Preserve the newly required stop."},
    {...known, coverage_confirmed: true}, {...known, read_before_dependent_work: false},
    {...known, pointers: [42]}, {...known, source: null}, {...known, source_blocks: [42]}]) {
    const context = {interaction_contract: {schema_version: "loopx_interaction_contract_v0"},
      context_details: {instruction: "Read applicable supporting evidence before dependent work.", unread_context_index: index}};
    const before = structuredClone(context);
    assert.ok(initialContextReadPointers(context, []).includes(base));
    assert.deepEqual(context, before);
  }
  assert.ok(initialContextReadPointers({interaction_contract: {schema_version: "loopx_interaction_contract_v0"},
    context_details: {unread_context_index: known}}, []).includes(base));
  assert.deepEqual(initialContextReadPointers({interaction_contract: {schema_version: "loopx_interaction_contract_v0"}}, []), []);
  for (const index of [known, {...known, source_blocks: ["/supporting/source/content"]}]) {
    const pointers = initialContextReadPointers({interaction_contract: {schema_version: "loopx_interaction_contract_v0"},
      context_details: {instruction: "Read applicable evidence before dependent work.", unread_context_index: index}}, []);
    assert.ok(pointers.includes(`${base}/source`));
    assert.ok(pointers.includes(`${base}/read_before_dependent_work`));
    assert.ok(pointers.includes("/context_details/instruction"));
    assert.ok(!pointers.includes(base), "address inventories remain reachable without crowding out current obligations");
  }
});

test("initial outcome ids carry only verified supporting-material addresses", () => {
  const base = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes";
  const context = {interaction_contract: {schema_version: "loopx_interaction_contract_v0",
    agent_channel: {work_context: {sources: [{...source, content: {goal_acceptance_contract: {
      outcome_requirements: {schema_version: "loopx_goal_outcomes_v0", outcomes: [
        {id: "canonical", supporting_material_pointer: base + "/0"},
        {id: "alternate", supporting_material_pointer: "/actual/source"},
        {supporting_material_pointer: base + "/2"},
      ]}}}}]}}},
    context_details: {path: "complete.json", sha256: "fixture-digest", outcome_support_from_id: true,
      instruction: "Derive the outcome address from the selected id.",
      unread_context_index: {coverage_confirmed: false, read_before_dependent_work: true, pointers: [base + "/0/sources"],
        source: {path: "complete.json", sha256: "fixture-digest"}}}};
  const canonicalAlias = base + "/0/supporting_material_pointer";
  const before = structuredClone(context);
  const first = initialContextReadPointers(context, []);
  assert.ok(first.includes(base + "/0/id") && !first.includes(canonicalAlias));
  assert.ok(first.includes(base + "/1/supporting_material_pointer"), "preserve an explicit different address");
  assert.ok(first.includes(base + "/2/supporting_material_pointer"), "a missing id cannot carry the address");
  assert.ok(first.includes("/context_details/instruction"));
  assert.deepEqual(context, before, "the captured aliases still exist");
  for (const changed of [{...context.context_details, outcome_support_from_id: undefined},
    {...context.context_details, path: "different.json"}, {...context.context_details, sha256: "different-digest"},
    {...context.context_details, instruction: undefined}, {...context.context_details,
      unread_context_index: {...context.context_details.unread_context_index, future_obligation: true}}]) {
    assert.ok(initialContextReadPointers({...context, context_details: changed}, []).includes(canonicalAlias));
  }
});

test("only supporting materials move; cumulative obligations and merged source guidance survive", () => {
  const payload = {ok: true, interaction_contract: {agent_channel: {work_context: {complete: true, sources: [source]}}}};
  const before = structuredClone(payload);
  const plan = progressiveContextPlan({payload, surface: "quota_packet"});
  const parent = ["interaction_contract", "agent_channel", "work_context", "sources", 0,
    "content", "goal_acceptance_contract", "outcome_requirements", "outcomes", 0];
  assert.deepEqual(plan.deferred, [
    {path: [...parent, "sources"], parent, index_key: "supporting_material_pointer"},
    {path: [...parent, "requirements", 0, "agent_review", "note"], parent, index_key: "supporting_material_pointer"},
    {path: [...parent, "requirements", 0, "agent_review", "evidence_refs"], parent, index_key: "supporting_material_pointer"},
  ]);
  assert.deepEqual(plan.instructions, [{path: ["interaction_contract", "agent_channel", "work_context", "sources", 0, "reason"],
    value: "Adopt the current objective. " + PROGRESSIVE_OUTCOME_READ_GUIDANCE}]);
  assert.deepEqual(payload, before);
  assert.deepEqual(progressiveContextPlan({payload, surface: "turn_envelope"}), {deferred: [], instructions: []});
});

test("ownership transfers keep declaration and review attribution in the required view", () => {
  const review = outcome.requirements[0].agent_review;
  const transferred = (declarer: unknown, reviewer: unknown) => ({
    ...outcome, declaration_owner_agent_id: declarer, requirements: [{...outcome.requirements[0],
      agent_review: {...review, recorded_for_agent_id: reviewer}}],
  });
  const plan = (row: unknown) => {
    const outcome_requirements = {schema_version: "loopx_goal_outcomes_v0", outcomes: [row]};
    const content = {...source.content, goal_acceptance_contract: {outcome_requirements}};
    const work_context = {sources: [{...source, content}]};
    return progressiveContextPlan({surface: "quota_packet", payload: {
      ok: true, interaction_contract: {agent_channel: {work_context}}}});
  };
  const legacy = plan(outcome);
  assert.equal((legacy.deferred as unknown[]).length, 3);
  for (const reviewer of ["prior-owner", outcome.owner_agent_id, "another:reviewer"]) {
    assert.deepEqual(plan(transferred("prior-owner", reviewer)), legacy);
  }
  for (const malformed of ["", "owner/path", "owner\n", "a".repeat(129), null, {}]) {
    assert.deepEqual(plan(transferred(malformed, "prior-reviewer")).deferred, []);
    assert.deepEqual(plan(transferred("prior-owner", malformed)).deferred, []);
  }
  assert.deepEqual(plan({...transferred("prior-owner", "prior-reviewer"), future_stop: true}).deferred, []);
});

test("unknown and failed source semantics remain whole rather than becoming guessed requirements", () => {
  for (const changed of [{...source, content: {...source.content, ok: false}},
    {...source, content: {...source.content, status: "failed"}}, {...source, source: "unregistered"}]) {
    assert.deepEqual(progressiveContextPlan({surface: "quota_packet", payload: {ok: true,
      interaction_contract: {agent_channel: {work_context: {sources: [changed]}}}}}), {deferred: [], instructions: []});
  }
  const custom = {...source, reason: "Unknown independently required instruction."};
  const plan = progressiveContextPlan({surface: "quota_packet", payload: {ok: true,
    interaction_contract: {agent_channel: {work_context: {sources: [custom]}}}}});
  assert.deepEqual(plan.instructions, []);
  assert.deepEqual(plan.deferred, []);
});

test("selected Todo append proofs require an exact current-source prefix", () => {
  const note = "Keep the complete acceptance evidence. ".repeat(40);
  const context = (value: string, source = "provider") => ({
    goal_id: "goal", registry: "registry", runtime_root: "runtime",
    selected_todo: {todo_id: "todo"},
    interaction_contract: {agent_channel: {work_context: {
      selected_todo_text_verified: true,
      sources: [{source: "selected_todo", content: {ok: true, matched: true, ambiguous: false,
        source, todo: {todo_id: "todo", note: value},
        authority_read: {decision_read_from_provider: true, legacy_fallback_used: false,
          source_authority: "provider"}}}]}}},
  });
  const path = ["interaction_contract", "agent_channel", "work_context", "sources", 0,
    "content", "todo", "note"];
  const address = "/interaction_contract/agent_channel/work_context/sources/0/content/todo/note";
  const section = (value: string, consumed?: string, append?: {pointer: string; prefix_bytes: number},
      source = "provider"): string | undefined => contextReadSectionDigests({context: context(value, source),
    ...(consumed === undefined ? {} : {consumed_pointers: {[address]: consumed}}),
    ...(append === undefined ? {} : {observed_text_append: append})},
    consumed === undefined ? [path] : [])[address] as string | undefined;

  const original = section(note)!;
  assert.match(original, /^\d+:[a-f0-9]{64}$/);
  assert.equal(original.split(":")[0], String(Buffer.byteLength(note)));
  const suffix = "Appended requirement.";
  const appended = note + suffix;
  const current = section(appended, original,
    {pointer: address, prefix_bytes: Buffer.byteLength(note)});
  assert.match(current!, /^\d+:[a-f0-9]{64}$/);
  assert.deepEqual(section(appended, original,
    {pointer: address, prefix_bytes: Buffer.byteLength(note) - 1}), undefined);
  assert.equal(section(`Replacement. ${note}`, original,
    {pointer: address, prefix_bytes: Buffer.byteLength(note)}), undefined);
  assert.equal(section(appended, original,
    {pointer: address, prefix_bytes: Buffer.byteLength(note)}, "other-provider"), undefined);

  const legacy = original.slice(original.indexOf(":") + 1);
  assert.match(section(note, legacy)!, /^\d+:[a-f0-9]{64}$/);
  assert.equal(section(appended, legacy,
    {pointer: address, prefix_bytes: Buffer.byteLength(note)}), undefined);
});

test("ready opening reuses only observed acceptance guidance on its bound source", () => {
  const parent = ["interaction_contract", "agent_channel", "work_context", "sources", 0];
  const path = [...parent, "reason"], address = "/" + path.join("/");
  const identity = {schema_version: "quota_settlement_identity_v0", goal_id: "goal", agent_id: "agent",
    todo_id: "work", turn_instance_id: "turn", effect_id: "effect"};
  const guidance = "Use the complete current acceptance and preserve every requirement. ".repeat(28);
  const source = {
    source: "goal_acceptance", reason: guidance, command: "loopx goal-acceptance inspect --goal-id goal",
    ordering: "before_work",
    content: {status: "loaded", source_authority: "sqlite_v0", provider_revision: "provider:1",
      read_complete: true, decision_read_from_provider: true, legacy_fallback_used: false},
  };
  const payload = {
    ok: true, goal_id: identity.goal_id, agent_id: identity.agent_id, registry: "fixture-registry",
    runtime_root: "fixture-runtime", should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    selected_todo: {todo_id: identity.todo_id}, heartbeat_receipt: {settlement_identity: identity},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      user_channel: {notify: "DONT_NOTIFY", action_required: false},
      agent_channel: {delivery_allowed: true, required_reads: [] as {source: string; command: string}[],
        work_context: {sources: [source]}},
      cli_channel: {
        execution_preparation: {state: "ready", todo_id: identity.todo_id},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: []},
      },
    },
  };
  const capture = contextReadSectionDigests({context: payload}, [parent]);
  assert.match(String(capture[address]), /^[0-9a-f]{64}$/);
  const seen = {[address]: capture[address]};
  const proof = (context: typeof payload) => contextReadSectionDigests({context, consumed_pointers: seen}, [])[address];
  const current = structuredClone(payload);
  const row = current.interaction_contract.agent_channel.work_context.sources[0];
  row.content.provider_revision = "provider:2";
  assert.equal(proof(current), capture[address], "a current provider revision is not standing guidance");
  const input = {
    scope: {goal_id: "goal", agent_id: "agent", session_id: "session", context_epoch: "epoch"},
    capture_id: "current", surface: "quota_packet", context: current, include_initial_read_plan: true,
    observe_first_read: true, consumed_pointers: seen,
    native_projection: {progressive_enabled: false, initial_read_output_bytes: 10000},
  };
  const result = prepareProgressiveContextDelivery(input, [], ["ok", "goal_id", "effective_action"]) as {
    changes: {path: (string | number)[]; value?: unknown}[];
  };
  const observed = result.changes.find(edit => edit.path.join("/") === "observed_first_read/reused");
  assert.deepEqual(observed?.value, seen);
  assert.ok(initialContextReadPointers(current, []).includes("/" + [...parent, "content", "provider_revision"].join("/")));
  const off = prepareProgressiveContextDelivery({...input, observe_first_read: false}, [], ["ok"]) as typeof result;
  assert.ok(!off.changes.some(edit => edit.path[0] === "observed_first_read"));

  for (const patch of [
    {reason: guidance + "Observe the new stop before work."},
    {command: "loopx goal-acceptance inspect --goal-id different-goal"},
    {ordering: "after_work"},
    {content: {...row.content, source_authority: "file_v0"}},
    {content: {...row.content, read_complete: false}},
    {content: {...row.content, status: "failed"}},
    {content: {...row.content, legacy_fallback_used: true}},
  ]) {
    const changed = structuredClone(current);
    Object.assign(changed.interaction_contract.agent_channel.work_context.sources[0], patch);
    assert.equal(proof(changed), undefined);
    assert.ok(initialContextReadPointers(changed, []).includes(address));
  }
  const pending = structuredClone(current);
  pending.interaction_contract.agent_channel.required_reads = [
    {source: "goal_acceptance", command: "read current full acceptance"},
  ];
  assert.equal(proof(pending), undefined);
  const duplicate = structuredClone(current);
  duplicate.interaction_contract.agent_channel.work_context.sources.push(source);
  assert.equal(proof(duplicate), undefined);
  assert.equal(proof({...current, ok: false}), undefined);
  assert.equal(proof({...current, should_run: false}), undefined);
  assert.equal(proof({...current, interaction_contract: {...current.interaction_contract,
    user_channel: {notify: "NOTIFY", action_required: true}}}), undefined);
  assert.equal(proof({...current, effective_action: "autonomous_replan_required"}), undefined);
  assert.equal(proof({...current, runtime_root: "different-runtime"}), undefined);
});

test("ready native work keeps current Todo requirements in the opening", () => {
  const text = "Preserve the exact validation and stop requirements. ".repeat(60);
  const taskId = "todo-1";
  const identity = {effect_id: "effect-1", goal_id: "goal-1", agent_id: "agent-1", todo_id: taskId};
  const context = {
    ok: true, should_run: true, goal_id: identity.goal_id, agent_id: identity.agent_id, registry: "registry", runtime_root: "runtime",
    goal_ref: {goal_id: identity.goal_id, goal_instance_id: "ginst_" + "a".repeat(32)},
    effective_action: "normal_run", normal_delivery_allowed: true,
    selected_todo: {todo_id: taskId}, heartbeat_receipt: {settlement_identity: identity},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      user_channel: {action_required: false},
      agent_channel: {delivery_allowed: true, work_context: {selected_todo_text_verified: true, sources: [{
        source: "selected_todo", content: {ok: true, matched: true, ambiguous: false,
          source: "provider", todo: {todo_id: taskId, text},
          authority_read: {decision_read_from_provider: true, legacy_fallback_used: false,
            source_authority: "provider", provider_revision: "rev-1"}},
      }]}},
      cli_channel: {
        execution_preparation: {state: "ready", todo_id: taskId, lease_epoch: 1},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: []},
      },
    },
  };
  const path = ["interaction_contract", "agent_channel", "work_context", "sources", 0, "content", "todo", "text"];
  const address = "/" + path.join("/");
  const {goal_ref, ...legacy} = context;
  const recreated = {...context, goal_ref: {...goal_ref, goal_instance_id: "ginst_" + "b".repeat(32)}};
  for (const current of [legacy, context, recreated]) {
    assert.ok(initialContextReadPointers(current, []).includes(address));
    const seen = contextReadSectionDigests({context: current}, [path]);
    const {changes} = prepareProgressiveContextDelivery({
      scope: {goal_id: "goal-1", agent_id: "agent-1", session_id: "session-1", context_epoch: "epoch-1"},
      capture_id: "capture-2", surface: "quota_packet", context: current,
      include_initial_read_plan: true, observe_first_read: true, consumed_pointers: seen,
      native_projection: {path: "capture.json", sha256: "a".repeat(64)},
    }, [], ["ok", "effective_action", "selected_todo"]) as {
      changes: {path: (string | number)[]}[];
    };
    assert.ok(!changes.some(edit => edit.path[0] === "observed_first_read"));
  }
});

test("exact repeated Todo rows preserve membership without collapsing distinct evidence or revisions", () => {
  const row = {schema_version: "todo_item_v0", todo_id: "same-title", text: "Shared title.",
    note: "Keep this complete final constraint. ".repeat(20), content_revision: "revision:one",
    claimed_by: "peer", resume_condition: {schema_version: "todo_resume_condition_v0", satisfied: false}};
  const revised = {...row, content_revision: "revision:two", note: "Contrary evidence requires reconsideration."};
  const summary = {schema_version: "todo_summary_v0", first_open_items: [row, revised],
    backlog_items: [row, revised, {...row, claimed_by: "other"}]};
  const payload = {ok: true, agent_todo_summary: summary};
  const before = structuredClone(payload);
  const plan = progressiveContextPlan({surface: "quota_packet", payload});
  assert.deepEqual(plan.references, [
    {path: ["agent_todo_summary", "backlog_items", 0], from: ["agent_todo_summary", "first_open_items", 0],
      value: {todo_id: row.todo_id, context_ref: "/agent_todo_summary/first_open_items/0"}},
    {path: ["agent_todo_summary", "backlog_items", 1], from: ["agent_todo_summary", "first_open_items", 1],
      value: {todo_id: row.todo_id, context_ref: "/agent_todo_summary/first_open_items/1"}},
  ]);
  assert.deepEqual(plan.deferred, []);
  assert.deepEqual(payload, before);
  const pendingSource = {...source, content: {...source.content, read_complete: false}};
  const pendingPlan = progressiveContextPlan({surface: "quota_packet", payload: {...payload,
    interaction_contract: {agent_channel: {work_context: {sources: [pendingSource]},
      required_reads: [{source: "goal_acceptance", reason: FULL_OUTCOME_READ_GUIDANCE}]}}}});
  assert.deepEqual(pendingPlan.deferred, []);
  assert.deepEqual((pendingPlan.instructions as {path: unknown}[]).map(row => row.path), [["context_reference_instruction"]]);
  for (const unknown of [{...row, new_obligation: "Keep inline."}, {...row, schema_version: "future"},
    {...row, resume_monitor_generation: 2 ** 60}, {...row, resume_monitor_generation: 1.25}]) {
    const view = {ok: true, agent_todo_summary: {...summary, first_open_items: [unknown], backlog_items: [unknown]}};
    assert.equal(progressiveContextPlan({surface: "quota_packet", payload: view}).references, undefined);
  }
  assert.equal(progressiveContextPlan({surface: "quota_packet", payload: {...payload,
    contract_binding: {signature: "signed"}}}).references, undefined);
});

test("registered claim-scope rows reuse exact literals without changing membership or counts", () => {
  const row = {schema_version: "todo_item_v0", todo_id: "peer-work", claimed_by: "peer",
    text: "Preserve the complete peer constraints. ".repeat(16), content_revision: "one"};
  const revised = {...row, content_revision: "two", note: "Keep new evidence."};
  const scope = {schema_version: "agent_claim_scope_v0", other_agent_claimed_open_count: 7,
    other_agent_claimed_items: [revised, row], blocked_claimed_open_count: 7,
    blocked_claimed_items: [row, {...row, claimed_by: "another-peer"}],
    future_items: [row]};
  const payload = {ok: true, agent_todo_summary: {schema_version: "todo_summary_v0",
    claimed_by_others_items: [row, revised], claim_scope: scope}};
  const before = structuredClone(payload);
  const plan = progressiveContextPlan({surface: "quota_packet", payload});
  const literal = (index: number) => ["agent_todo_summary", "claimed_by_others_items", index];
  const reference = (lane: string, index: number, owner: number) => ({
    path: ["agent_todo_summary", "claim_scope", lane, index], from: literal(owner),
    value: {todo_id: row.todo_id, context_ref: "/agent_todo_summary/claimed_by_others_items/" + owner},
  });
  assert.deepEqual(plan.references, [reference("other_agent_claimed_items", 0, 1),
    reference("other_agent_claimed_items", 1, 0), reference("blocked_claimed_items", 0, 0)]);
  assert.deepEqual(plan.deferred, []);
  assert.deepEqual(payload, before);
  for (const changed of [{...scope, schema_version: "future_scope"}, {...scope, schema_version: undefined}]) {
    const future = {...payload, agent_todo_summary: {...payload.agent_todo_summary, claim_scope: changed}};
    assert.equal(progressiveContextPlan({surface: "quota_packet", payload: future}).references, undefined);
  }
  for (const changed of [{...row, future_obligation: "Keep inline."},
    {...row, resume_monitor_generation: 1.25}, {...row, schema_version: "future_item"}]) {
    const unknown = {...payload, agent_todo_summary: {...payload.agent_todo_summary,
      claim_scope: {...scope, other_agent_claimed_items: [changed], blocked_claimed_items: []}}};
    assert.equal(progressiveContextPlan({surface: "quota_packet", payload: unknown}).references, undefined);
  }
});

test("first read keeps decision rules and preserves nonstandard Vision obligations whole", () => {
  const base = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0/vision_authoring";
  for (const replan of [true, false]) {
    const schema = visionAuthoringContract(replan);
    const required = {kind: "durable_writeback", precondition: "Verify current evidence first.", vision_authoring: schema};
    const context = {interaction_contract: {schema_version: "loopx_interaction_contract_v0", cli_channel: {
      settlement_plan: {schema_version: "quota_settlement_plan_v1", ordered_steps: [required]},
    }}};
    const pointers = initialContextReadPointers(context, []);
    assert.ok(pointers.includes(base + "/rule"));
    assert.equal(pointers.includes(base + "/continuation_review"), Object.hasOwn(schema, "continuation_review"));
    assert.ok(!pointers.includes(base));
    required.vision_authoring = {...schema, new_stop: "Keep this changed policy visible."};
    assert.ok(initialContextReadPointers(context, []).includes(base));
  }
});

test("staged replan opening includes only a settled Codex scheduler action", () => {
  const idle = {host_surface: "codex_app", host_action: "none",
    host_action_contract: "skip_automation_update_when_apply_needed_false",
    stateful_backoff: {schema_version: "app_automation_stateful_backoff_v0", apply_needed: false, ack_needed: false}};
  const current = {ok: true, should_run: true, schema_version: "loopx_turn_envelope_v1",
    effective_action: "autonomous_replan_required",
    replan_action_packet: {schema_version: "replan_action_packet_v0", decision: "replan_required", review: "read original review"},
    interaction_contract: {schema_version: "loopx_interaction_contract_v0"}};
  const address = "/scheduler_hint/app_automation/host_action";
  const read = (app: object, overrides = {}) => initialContextReadPointers({
    ...current, ...overrides, scheduler_hint: {app_automation: app},
  }, []);
  const projected = read(idle);
  assert.deepEqual(projected.filter(path => path.startsWith("/scheduler_hint")), [address]);
  assert.ok(projected.includes("/replan_action_packet/review"));
  for (const app of [{...idle, host_action: "update_current_heartbeat_rrule"},
    {...idle, host_action: "ack_observed_rrule_without_update"}, {...idle, host_surface: "other"},
    {...idle, host_action_contract: "future_contract"}, {...idle, ack_hint: {}}, {...idle, failure_hint: {}},
    {...idle, fallback_hint: {}}, {...idle, stateful_backoff: {...idle.stateful_backoff, ack_needed: true}}])
    assert.ok(!read(app).includes(address));
  assert.ok(!read(idle, {should_run: false}).includes(address));
  assert.ok(!read(idle, {effective_action: "normal_run"}).includes(address));
});

test("ready work defers exact settlement authoring to the original capture", () => {
  const identity = {goal_id: "g", agent_id: "a", todo_id: "t", turn_instance_id: "turn", effect_id: "effect"};
  const vision = visionAuthoringContract(false);
  const explore = exploreResultWritebackAffordance();
  const step = {kind: "durable_writeback", owner: "agent", precondition: "Verify current evidence first.",
    command_template: "refresh this Turn", semantic_closeout_command_template: "settle this Turn with a Vision",
    vision_authoring: vision, optional_attachments: [explore]};
  const payload = {ok: true, effective_action: "normal_run", normal_delivery_allowed: true,
    registry: "registry.json", runtime_root: "runtime",
    goal_id: "g", selected_todo: {todo_id: "t", required_capabilities: [] as string[]},
    heartbeat_receipt: {status: "committed", closeout_required: true, turn_instance_id: "turn", settlement_identity: identity},
    interaction_contract: {user_channel: {action_required: false}, agent_channel: {delivery_allowed: true},
      cli_channel: {execution_preparation: {state: "ready", todo_id: "t"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: [step]}}}};
  const channel = payload.interaction_contract.agent_channel;
  const observed = {host_action: "ack_observed_rrule_without_update",
    host_action_contract: "quota_scheduler_ack_from_matching_host_observation",
    ack_hint: {schema_version: "app_automation_scheduler_ack_hint_v0", after: "matching_host_rrule_observed",
      route_binding: {registry_bound: true, runtime_root_bound: true, turn_instance_bound: true},
      execute: true, no_spend: true, args: {...identity, host_match_observed: true}}};
  const pending = {...payload, scheduler_hint: {app_automation: observed}, interaction_contract: {
    ...payload.interaction_contract, agent_channel: {...channel, required_reads: [
      {kind: "operator_inbox", capability_id: "manager-context", ordering: "before_work",
        source: "turn_start_capability_hook", hook_id: "manager.context_inbox", command: "read inbox"}]}}};
  const detailRoot = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0";
  const steady = {host_surface: "codex_app", host_action: "none",
    host_action_contract: "skip_automation_update_when_apply_needed_false",
    stateful_backoff: {schema_version: "app_automation_stateful_backoff_v0", apply_needed: false, ack_needed: false}};
  const hostAction = "/scheduler_hint/app_automation/host_action";
  const ackFields = [hostAction, "/scheduler_hint/app_automation/ack_hint"];
  const visionField = detailRoot + "/vision_authoring";
  const attachmentField = detailRoot + "/optional_attachments";
  const pendingCli = pending.interaction_contract.cli_channel;
  for (const [app, schedulerFields] of [[observed, ackFields], [steady, [hostAction]]] as const) {
    const current = {...pending, scheduler_hint: {app_automation: app}};
    assert.deepEqual(pendingInboxSettlementSelectors(current), [visionField, ...schedulerFields]);
    for (const optional_attachments of [[{...explore, required: true}], [{...explore, future_obligation: "Read before use."}]]) {
      const otherStep = {...step, optional_attachments};
      const other = {...current, interaction_contract: {...current.interaction_contract, cli_channel: {
        ...pendingCli, settlement_plan: {...pendingCli.settlement_plan, ordered_steps: [otherStep]},
      }}};
      assert.deepEqual(pendingInboxSettlementSelectors(other), [visionField, attachmentField, ...schedulerFields]);
    }
  }
  for (const app of [{...steady, host_surface: "other"}, {...steady, ack_hint: observed.ack_hint},
    {...steady, stateful_backoff: {...steady.stateful_backoff, apply_needed: true}},
    {...steady, stateful_backoff: {...steady.stateful_backoff, ack_needed: true}}])
    assert.equal(pendingInboxSettlementSelectors({...pending, scheduler_hint: {app_automation: app}}), undefined);
  for (const changed of [payload, {...pending, autonomous_replan_obligation: {}},
    {...pending, interaction_contract: payload.interaction_contract},
    {...pending, selected_todo: {todo_id: "different"}},
    {...pending, scheduler_hint: {app_automation: {...observed, host_action: "update_current_heartbeat_rrule"}}},
    {...pending, scheduler_hint: {app_automation: {...observed, ack_hint: {...observed.ack_hint,
      args: {...observed.ack_hint.args, turn_instance_id: "previous"}}}}}])
    assert.equal(pendingInboxSettlementSelectors(changed), undefined);
  const before = structuredClone(payload);
  const path = ["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps", 0];
  const view = progressiveContextPlan({surface: "quota_packet", payload}) as {
    deferred: {path: (string | number)[]; read_instruction?: string}[];
    instructions: {path: (string | number)[]; value: unknown}[];
  };
  assert.deepEqual(view.deferred.map(row => row.path), [[...path, "vision_authoring"], [...path, "optional_attachments"]]);
  assert.deepEqual(view.instructions[0].value, {schema_version: vision.schema_version, rule: vision.rule,
    continuation_review: vision.continuation_review,
    supporting_material_pointer: "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0/vision_authoring"});
  assert.deepEqual(view.instructions[1].value, [{capability_id: "explore", required: false, option: explore.option,
    inline_option: explore.inline_option, inline_field: explore.inline_field, attachment_schema: explore.attachment_schema,
    path_delta_attachment_schema: explore.path_delta_attachment_schema,
    supporting_material_pointer: "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0/optional_attachments"}]);
  assert.ok(view.deferred.every(row => row.read_instruction?.includes("context_details")));
  assert.deepEqual(payload, before);

  for (const changed of [
    {...payload, normal_delivery_allowed: false},
    {...payload, heartbeat_receipt: {...payload.heartbeat_receipt, settlement_identity: {...identity, effect_id: "other"}}},
    {...payload, autonomous_replan_obligation: {kind: "review"}},
  ]) assert.deepEqual(progressiveContextPlan({surface: "quota_packet", payload: changed}).deferred, []);
  const cli = payload.interaction_contract.cli_channel;
  const future = {...payload, interaction_contract: {...payload.interaction_contract, cli_channel: {...cli,
    settlement_plan: {...cli.settlement_plan, ordered_steps: [{...step, vision_authoring: {...vision, future_stop: "wait"}}]}}}};
  assert.deepEqual(progressiveContextPlan({surface: "quota_packet", payload: future}).deferred, []);
  const research = {...payload, selected_todo: {...payload.selected_todo, required_capabilities: ["explore"]}};
  const researchView = progressiveContextPlan({surface: "quota_packet", payload: research}) as typeof view;
  assert.deepEqual(researchView.deferred.map(row => row.path), [[...path, "vision_authoring"]]);
  const shared = referenceExploreGuidance({...payload, interaction_contract: {...payload.interaction_contract,
    agent_channel: {...payload.interaction_contract.agent_channel, work_context: {sources: [{
      kind: "explore_turn_context",
      content: {ok: true, graph_enabled: true, graph: {result_writeback_guidance: explore.guidance}},
    }]}}}});
  const sharedView = progressiveContextPlan({surface: "quota_packet", payload: shared}) as typeof view;
  assert.deepEqual(sharedView.deferred.map(row => row.path), [[...path, "vision_authoring"]]);
  assert.deepEqual(progressiveContextPlan({
    surface: "quota_packet", payload: shared, include_vision_detail: true,
  }).deferred, []);

  const completeBase = {
    ok: true, goal_id: "goal-1", agent_id: "agent-1", agent_identity: {agent_id: "agent-1"},
    should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    decision: "run", recommended_action: "advance", reason: "Ready.", state: "eligible", status: "ok",
    waiting_on: null, open_count: 1, action_required: true, requires_user_action: false,
    execution_obligation: {must_attempt_work: true},
    work_lane_contract: {schema_version: "work_lane_contract_v0", must_attempt_work: true},
    goal_boundary: {rule: "stay_in_scope_or_stop", write_scope: []},
    selected_todo: {todo_id: "todo-1", status: "open", text: "Ship fix.", required_capabilities: []},
    heartbeat_receipt: {turn_instance_id: "turn-1", status: "committed", settlement_identity: identity},
    user_todo_summary: {open_count: 0, all_open_count: 0},
    agent_lane_next_action: {next_step: "Ship fix.", next_action_basis: "todo"},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0", mode: "bounded_delivery",
      user_channel: {notify: "DONT_NOTIFY", action_required: false},
      agent_channel: {delivery_allowed: true, must_attempt: true, quiet_noop_allowed: false,
        primary_action: "Ship fix.", required_reads: [],
        work_context: {instruction: "Read required sources.", sources: [{
          source: "selected_todo", content: {todo: {todo_id: "todo-1", text: "Ship fix."}},
        }]}},
      cli_channel: {spend_allowed_now: false, spend_after_validation: true,
        spend_policy: "spend once after validated writeback", next_cli_actions: ["settle"],
        execution_preparation: {state: "ready", todo_id: "todo-1"},
        settlement_plan: {schema_version: "quota_settlement_plan_v1", identity, ordered_steps: [step]}},
    },
  };
  const offComposed = evaluateTurnEnvelope({
    operation: "compose_complete", payload: completeBase, scheduler_execution_args: "--codex-app",
    include_vision_detail: true,
  });
  assert.equal((offComposed.contract_binding as Record<string, unknown>).include_vision_detail, undefined);

  const explicitComposed = evaluateTurnEnvelope({
    operation: "compose_complete", payload: completeBase, scheduler_execution_args: "--codex-app",
    include_vision_detail: true, explicit_vision_detail: true,
  });
  assert.equal((explicitComposed.contract_binding as Record<string, unknown>).include_vision_detail, true);
  const attached = evaluateTurnEnvelope({
    operation: "attach_complete_turn_context", payload: explicitComposed,
    context_additions: {turn_context_contributions: []},
  });
  assert.equal((attached.contract_binding as Record<string, unknown>).include_vision_detail, true);
  const selected = evaluateTurnEnvelope({
    operation: "context_select", context: attached, initial_read: true, normal_work_initial_read: true,
  });
  const authoringPointer = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0/vision_authoring";
  assert.ok((selected.selections as {pointer: string}[]).some(row =>
    authoringPointer === row.pointer || authoringPointer.startsWith(row.pointer + "/")));
  assert.equal((selected.selections as {pointer: string}[]).some(row =>
    row.pointer.startsWith(authoringPointer + "/")), false);
  assert.throws(() => evaluateTurnEnvelope({
    operation: "complete_consumer",
    payload: {...attached, contract_binding: {...(attached.contract_binding as object), include_vision_detail: "yes"}},
  }), /include_vision_detail/);
});

test("bounded ready opening discloses omitted suggested outcome parents before dependent work", () => {
  const identity = {schema_version: "quota_settlement_identity_v0", effect_id: "effect-1",
    goal_id: "goal-1", agent_id: "agent-1", todo_id: "todo-1", turn_instance_id: "turn-1"};
  const makeOutcome = (id: string, description: string) => ({
    id, objective: `Verify ${id}.`, revision: 1, owner_agent_id: "agent-1", todo_ids: ["todo-1"],
    sources: [{ref: `${id}:evidence`, summary: "Supporting evidence. ".repeat(120)}],
    requirements: [{id: `${id}-req`, description, status: "unverified", planning_satisfied: false}],
  });
  const baseContext = {
    ok: true, goal_id: "goal-1", agent_id: "agent-1", agent_identity: {agent_id: "agent-1"},
    should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    selected_todo: {todo_id: "todo-1"}, heartbeat_receipt: {settlement_identity: identity},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      agent_channel: {delivery_allowed: true, work_context: {sources: [{
        source: "goal_acceptance",
        reason: FULL_OUTCOME_READ_GUIDANCE,
        content: {
          status: "loaded", ok: true, read_complete: true, decision_read_from_provider: true,
          legacy_fallback_used: false, provider_revision: "rev-1",
          goal_acceptance_contract: {goal_objective: {objective: "Keep the revised goal", revision: 3}, outcome_requirements: {
            schema_version: "loopx_goal_outcomes_v0", current_lifetime: true, revision: 3,
            outcomes: [
              makeOutcome("first", "Retain complete requirement A. ".repeat(260)),
              {...makeOutcome("second", "Retain complete requirement B. ".repeat(260)), declaration_owner_agent_id: "original-agent"},
              ...Array.from({length: 6}, (_, index) => ({
                ...makeOutcome(`history-${index}`, "Keep historical criteria available."),
                owner_agent_id: "peer",
                todo_ids: [`peer-work-${index}`],
              })),
            ],
          }},
          outcome_context: {
            schema_version: "outcome_context_navigation_v1", goal_id: "goal-1", agent_id: "agent-1",
            todo_id: "todo-1", outcome_revision: 3, provider_revision: "rev-1",
            coverage_complete: true, suggested_outcome_ids: ["first", "second"],
          },
        },
      }]}},
      cli_channel: {
        execution_preparation: {state: "ready", todo_id: "todo-1"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: []},
      },
    },
  };
  const prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes";
  const readInitialPlan = (budget: number, captureId: string) => {
    const request = {
      scope: {goal_id: "goal-1", agent_id: "agent-1", session_id: "session-1", context_epoch: "epoch-1"},
      capture_id: captureId, surface: "quota_packet",
      context: baseContext, include_initial_read_plan: true,
      native_projection: {
        path: "projection.json", sha256: "a".repeat(64), initial_read_output_bytes: budget,
        command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "a".repeat(64) + " --select '<pointer>'",
      },
    };
    const {changes} = prepareProgressiveContextDelivery(request, [], ["ok", "goal_id", "effective_action"]) as {
      changes: {path: (string | number)[]; from?: (string | number)[]; value?: unknown; remove?: true}[];
    };
    const applied: Record<string, unknown> = structuredClone(request);
    const get = (root: unknown, path: (string | number)[]) =>
      path.reduce<unknown>((node, key) => (node as Record<string | number, unknown>)[key], root);
    for (const edit of changes) {
      const parent = get(applied, edit.path.slice(0, -1)) as Record<string | number, unknown>;
      const key = edit.path.at(-1)!;
      if (edit.remove) delete parent[key];
      else parent[key] = structuredClone(edit.from ? get(request, edit.from) : edit.value);
    }
    return applied.initial_read_plan as {
      opening: {selections: {pointer: string}[]};
      plan: {selections: {pointer: string}[]};
      deferred_suggested_outcomes?: string[];
      opening_context_instruction?: string;
    };
  };
  const initialPlan = readInitialPlan(12000, "cap-1");
  const pointers = initialPlan.plan.selections.map(row => row.pointer);
  const opening = initialPlan.opening.selections.map(row => row.pointer);
  assert.ok(opening.some(path => path.endsWith("/goal_objective") || path.endsWith("/goal_objective/objective")));
  assert.ok(!opening.some(path => path.includes("/outcome_requirements")));
  assert.ok(!pointers.includes(prefix + "/0") && !pointers.includes(prefix + "/1"));
  assert.ok(pointers.includes(prefix + "/0/id") && pointers.includes(prefix + "/0/objective") && pointers.includes(prefix + "/0/revision"));
  assert.ok(pointers.includes(prefix + "/1/id") && pointers.includes(prefix + "/1/objective") && pointers.includes(prefix + "/1/revision"));
  assert.deepEqual(initialPlan.deferred_suggested_outcomes, [prefix + "/0", prefix + "/1"]);
  assert.ok(typeof initialPlan.opening_context_instruction === "string");
  assert.ok(!initialPlan.opening_context_instruction.includes("retain complete requirements"));
  assert.ok(initialPlan.opening_context_instruction.includes("Before dependent work"));
  assert.ok(!initialPlan.opening_context_instruction.includes(prefix));
  assert.ok(initialPlan.opening_context_instruction.includes("recovery.command"));
  assert.ok(initialPlan.opening_context_instruction.includes("remove /id"));
  assert.ok(initialPlan.opening_context_instruction.includes("Historical non-selected outcome requirements remain in this capture"));

  const largerPlan = readInitialPlan(64000, "cap-2");
  const largerPointers = largerPlan.plan.selections.map(row => row.pointer);
  assert.ok(largerPointers.includes(prefix + "/0") && largerPointers.includes(prefix + "/1"));
  assert.equal(largerPlan.deferred_suggested_outcomes, undefined);
  assert.equal(largerPlan.opening_context_instruction, undefined);

  // Deferred outcome parent reuse must stay bound to the current GoalRef,
  // registry route, runtime root, and authority provider across both backends.
  const outcome0Path = ["interaction_contract", "agent_channel", "work_context", "sources", 0, "content",
    "goal_acceptance_contract", "outcome_requirements", "outcomes", 0];
  const parent0 = prefix + "/0";
  for (const [initialAuthority, alternateAuthority] of [["file", "sqlite"], ["sqlite", "file"]] as const) {
    const scopedContext = structuredClone({
      ...baseContext,
      registry: "/fixture/registry-a.json",
      runtime_root: "/fixture/runtime-a",
      goal_ref: {goal_id: "goal-1", goal_instance_id: "ginst_" + "a".repeat(32)},
    });
    const scopedSource = scopedContext.interaction_contract.agent_channel.work_context.sources[0];
    Object.assign(scopedSource, {command: "loopx goal-acceptance inspect --goal-id goal-1"});
    Object.assign(scopedSource.content, {source_authority: initialAuthority});
    const coldRequest = {
      scope: {goal_id: "goal-1", agent_id: "agent-1", session_id: "session-1", context_epoch: "epoch-1"},
      capture_id: "cap-cold", surface: "quota_packet", context: scopedContext,
      include_initial_read_plan: true,
      native_projection: {
        path: "projection.json", sha256: "a".repeat(64), initial_read_output_bytes: 12000,
        command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "a".repeat(64) + " --select '<pointer>'",
      },
    };
    const coldResult = prepareProgressiveContextDelivery(coldRequest, [], ["ok", "goal_id", "effective_action"]) as {
      changes: {path: (string | number)[]; from?: (string | number)[]; value?: unknown; remove?: true}[];
    };
    const projected: Record<string, unknown> = structuredClone(coldRequest);
    const getNode = (root: unknown, path: (string | number)[]) =>
      path.reduce<unknown>((node, key) => (node as Record<string | number, unknown>)[key], root);
    for (const edit of coldResult.changes) {
      const parent = getNode(projected, edit.path.slice(0, -1)) as Record<string | number, unknown>;
      const key = edit.path.at(-1)!;
      if (edit.remove) delete parent[key];
      else parent[key] = structuredClone(edit.from ? getNode(coldRequest, edit.from) : edit.value);
    }
    const seen = contextReadSectionDigests({context: projected.context as Record<string, unknown>}, [outcome0Path]);
    assert.equal(typeof seen[parent0], "string");

    const observedReused = (candidate: typeof scopedContext) => {
      const result = prepareProgressiveContextDelivery({
        scope: {goal_id: "goal-1", agent_id: "agent-1", session_id: "session-1", context_epoch: "epoch-1"},
        capture_id: "cap-observed", surface: "quota_packet", context: candidate,
        include_initial_read_plan: true, observe_first_read: true, consumed_pointers: seen,
        native_projection: {
          path: "projection.json", sha256: "a".repeat(64), initial_read_output_bytes: 12000,
          command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "a".repeat(64) + " --select '<pointer>'",
        },
      }, [], ["ok", "goal_id", "effective_action"]) as {
        changes: {path: (string | number)[]; value?: unknown}[];
      };
      const edit = result.changes.find(row => row.path.join("/") === "observed_first_read/reused");
      return (edit?.value as Record<string, string> | undefined) ?? {};
    };

    assert.equal(observedReused(scopedContext)[parent0], seen[parent0]);
    for (const mutate of [
      (copy: typeof scopedContext) => { copy.goal_ref = {goal_id: "goal-1", goal_instance_id: "ginst_" + "b".repeat(32)}; },
      (copy: typeof scopedContext) => { copy.registry = "/fixture/registry-b.json"; },
      (copy: typeof scopedContext) => { copy.runtime_root = "/fixture/runtime-b"; },
      (copy: typeof scopedContext) => {
        Object.assign(copy.interaction_contract.agent_channel.work_context.sources[0].content,
          {source_authority: alternateAuthority});
      },
      (copy: typeof scopedContext) => {
        Object.assign(copy.interaction_contract.agent_channel.work_context.sources[0],
          {command: "loopx goal-acceptance inspect --goal-id goal-other"});
      },
    ]) {
      const alternate = structuredClone(scopedContext);
      mutate(alternate);
      assert.equal(observedReused(alternate)[parent0], undefined);
    }
  }
});

test("progressiveContextPlan defers large unscoped historical requirements and deduplicates blocked_priority_fallback", () => {
  const makeOutcome = (id: string, todoId: string) => ({
    id, objective: `Deliver ${id}.`, revision: 2, owner_agent_id: "a1", todo_ids: [todoId],
    sources: [{ref: `${id}:doc`, summary: "Supporting evidence summary. ".repeat(25)}],
    requirements: [{
      id: `${id}-req`, description: `Acceptance criterion for ${id}. `.repeat(20), status: "unverified", planning_satisfied: false,
      agent_review: {
        id: `${id}-req`, conclusion: "met", note: "Detailed agent review note. ".repeat(15), evidence_refs: [`ev:${id}`],
        basis_current: true, independently_verified: false,
      },
    }],
  });
  const outcomes = [
    makeOutcome("o-cur", "todo-cur"),
    makeOutcome("o-gap", "todo-gap"),
    makeOutcome("o-sug", "todo-sug"),
    ...Array.from({length: 5}, (_, idx) => makeOutcome(`o-hist-${idx}`, `todo-hist-${idx}`)),
  ];
  Object.assign(outcomes[0], {owner_registration_missing: true});
  Object.assign(outcomes[3], {owner_registration_missing: true});
  Object.assign(outcomes[4], {owner_registration_missing: "true"});
  Object.assign(outcomes[5], {owner_registration_missing: false});
  Object.assign(outcomes[6], {future_owner_gate: true});
  outcomes.push({...makeOutcome("o-unlinked", "no-link"), todo_ids: []});
  const fallback = {reason: "blocked by open prerequisite", priority_todo_id: "todo-cur", guidance: "Inspect dependency first. ".repeat(20)};
  const payload = {
    ok: true, goal_id: "goal-unscoped", agent_id: "a1",
    selected_todo: {todo_id: "todo-cur"},
    goal_frontier_projection: {acceptance_gaps: [{outcome_id: "o-gap"}]},
    blocked_priority_fallback: fallback,
    heartbeat_recommendation: {action: "retry", blocked_priority_fallback: structuredClone(fallback)},
    planning_horizon: {core_goal: {acceptance_contract: {outcome_requirements: {
      schema_version: "loopx_goal_outcomes_v0", outcomes: structuredClone(outcomes),
    }}}},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      agent_channel: {
        required_reads: [{source: "goal_acceptance", reason: "Check acceptance. " + FULL_OUTCOME_READ_GUIDANCE}],
        work_context: {sources: [{
          source: "goal_acceptance",
          reason: "Adopt goal objective. " + FULL_OUTCOME_READ_GUIDANCE,
          content: {
            status: "loaded", ok: true, read_complete: true,
            provider_revision: "current", decision_read_from_provider: true, legacy_fallback_used: false,
            outcome_context: {schema_version: "outcome_context_navigation_v1", goal_id: "goal-unscoped",
              agent_id: "a1", todo_id: "todo-cur", outcome_revision: 1, provider_revision: "current",
              coverage_complete: true, suggested_outcome_ids: ["o-sug"]},
            goal_acceptance_contract: {outcome_requirements: {
              schema_version: "loopx_goal_outcomes_v0", current_lifetime: true, revision: 1, outcomes: structuredClone(outcomes),
            }},
          },
        }]},
      },
    },
  };

  const plan = progressiveContextPlan({payload, surface: "quota_packet"}) as {
    deferred: {path: (string | number)[]; parent: (string | number)[]; index_key: string}[];
    instructions: {path: (string | number)[]; value: unknown}[];
    references?: {path: (string | number)[]; from: (string | number)[]; value: unknown}[];
  };

  const wcDeferredPaths = plan.deferred
    .filter(item => item.path[0] === "interaction_contract")
    .map(item => item.path.slice(-2).join("/"));
  assert.ok(wcDeferredPaths.includes("3/requirements"), "historical non-active outcomes defer requirements");
  for (const index of [4, 5, 6]) {
    assert.ok(!wcDeferredPaths.some(path => path.startsWith(index + "/")), "unknown owner facts stay inline");
  }
  assert.ok(wcDeferredPaths.includes("7/requirements"));
  assert.ok(!wcDeferredPaths.includes("0/requirements"), "selected_todo outcome keeps requirements inline");
  assert.ok(!wcDeferredPaths.includes("1/requirements"), "gap outcome keeps requirements inline");
  assert.ok(!wcDeferredPaths.includes("2/requirements"), "suggested outcome keeps requirements inline");
  assert.ok(!wcDeferredPaths.includes("8/requirements"), "unlinked work can still carry current constraints");
  assert.ok(wcDeferredPaths.includes("8/sources"), "unlinked evidence remains selectable");
  const stale = structuredClone(payload);
  stale.interaction_contract.agent_channel.work_context.sources[0].content.provider_revision = "newer";
  const stalePlan = progressiveContextPlan({payload: stale, surface: "quota_packet"}) as typeof plan;
  assert.ok(!stalePlan.deferred.some(item => item.path[0] === "interaction_contract" && item.path.at(-1) === "requirements"),
    "a stale relationship cannot hide required criteria in the captured source");
  const phDeferredPaths = plan.deferred
    .filter(item => item.path[0] === "planning_horizon")
    .map(item => item.path.slice(-2).join("/"));
  assert.ok(!phDeferredPaths.includes("0/requirements"));
  assert.ok(!phDeferredPaths.includes("1/requirements"));
  assert.ok(phDeferredPaths.includes("2/requirements") && phDeferredPaths.includes("7/requirements"));

  const reasonUpdate = plan.instructions.find(inst => inst.path.at(-1) === "reason");
  assert.ok(typeof reasonUpdate?.value === "string");
  assert.ok(!reasonUpdate.value.includes("cumulative outcome requirements"));
  assert.ok(reasonUpdate.value.includes("Use the opening's recovery hints for omitted applicable requirements"));
  assert.ok(!reasonUpdate.value.includes("outcomes retain complete requirements here"));
  assert.ok(reasonUpdate.value.includes("Historical non-selected outcome requirements remain in context_details"));

  // Autonomous replan obligation carriers retain full requirements inline for all outcomes.
  const replanPlan = progressiveContextPlan({
    payload: {
      ok: true,
      effective_action: "autonomous_replan_required",
      autonomous_replan_obligation: {replan_context: {core_goal: {acceptance_contract: {
        outcome_requirements: {schema_version: "loopx_goal_outcomes_v0", outcomes: structuredClone(outcomes)},
      }}}},
    },
    surface: "quota_packet",
  }) as {deferred: {path: (string | number)[]}[]};
  assert.equal(replanPlan.deferred.some(item => item.path.at(-1) === "requirements"), false);

  // Full evaluateTurnEnvelope context_delivery applies blocked_priority_fallback context_ref when equal,
  // leaves unequal fallbacks intact, and moves historical requirements cleanly.
  const {changes} = evaluateTurnEnvelope({
    operation: "context_delivery",
    scope: {goal_id: "goal-unscoped", agent_id: "a1", session_id: "s1", context_epoch: "e1"},
    capture_id: "cap-unscoped",
    surface: "quota_packet",
    context: payload,
    native_projection: {
      path: "projection.json", sha256: "b".repeat(64),
      command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "b".repeat(64) + " --select '<pointer>'",
    },
  }) as {changes: {path: (string | number)[]; from?: (string | number)[]; value?: unknown; remove?: true}[]};
  assert.ok(changes.some(edit => edit.path.join("/") === "context/heartbeat_recommendation/blocked_priority_fallback"
    && (edit.value as {context_ref?: string} | undefined)?.context_ref === "/blocked_priority_fallback"));
  assert.ok(changes.some(edit =>
    edit.path.join("/") === "context/planning_horizon/core_goal/acceptance_contract/outcome_requirements/outcomes/3/requirements"
    && edit.remove === true));

  const {changes: unequalChanges} = evaluateTurnEnvelope({
    operation: "context_delivery",
    scope: {goal_id: "goal-unscoped", agent_id: "a1", session_id: "s1", context_epoch: "e1"},
    capture_id: "cap-unscoped",
    surface: "quota_packet",
    context: {
      ...payload,
      heartbeat_recommendation: {action: "retry", blocked_priority_fallback: {...fallback, priority_todo_id: "other"}},
    },
    native_projection: {
      path: "projection.json", sha256: "b".repeat(64),
      command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "b".repeat(64) + " --select '<pointer>'",
    },
  }) as {changes: {path: (string | number)[]}[]};
  assert.equal(unequalChanges.some(edit =>
    edit.path.join("/") === "context/heartbeat_recommendation/blocked_priority_fallback"), false);

  // Explicit include_goal_acceptance_detail keeps historical requirements inline directly.
  const explicitPlan = progressiveContextPlan({payload, surface: "quota_packet", include_goal_acceptance_detail: true}) as {
    deferred: {path: (string | number)[]}[];
  };
  assert.equal(explicitPlan.deferred.some(item => item.path.at(-1) === "requirements"), false);
  const {changes: explicitChanges} = evaluateTurnEnvelope({
    operation: "context_delivery",
    scope: {goal_id: "goal-unscoped", agent_id: "a1", session_id: "s1", context_epoch: "e1"},
    capture_id: "cap-unscoped",
    surface: "quota_packet",
    context: payload,
    include_goal_acceptance_detail: true,
    native_projection: {
      path: "projection.json", sha256: "b".repeat(64),
      command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "b".repeat(64) + " --select '<pointer>'",
    },
  }) as {changes: {path: (string | number)[]; remove?: true}[]};
  assert.equal(explicitChanges.some(edit => edit.path[0] === "context" && edit.path.at(-1) === "requirements" && edit.remove === true), false);
});

test("explicit include_agent_todos_detail preserves full fallback mirror across delivery surfaces", () => {
  const fallback = {
    schema_version: "blocked_priority_fallback_v0",
    kind: "blocked_priority_fallback",
    notify_user: true,
    reason: "Higher-priority work is blocked while fallback continues. ".repeat(12),
    blocked_items: [{todo_id: "todo-blocked", status: "blocked"}],
    selected_executable: {todo_id: "todo-fallback", text: "Continue executable fallback."},
  };
  const makeOutcome = (id: string) => ({
    id,
    objective: `Deliver ${id}.`,
    revision: 2,
    owner_agent_id: "a1",
    todo_ids: ["todo-other"],
    sources: [{ref: `${id}:doc`, summary: "Supporting evidence summary. ".repeat(25)}],
    requirements: [{
      id: `${id}-req`,
      description: `Acceptance criterion for ${id}. `.repeat(20),
      status: "unverified",
      planning_satisfied: false,
    }],
  });
  const payload = {
    ok: true,
    goal_id: "goal-fallback",
    selected_todo: {todo_id: "todo-fallback"},
    blocked_priority_fallback: fallback,
    heartbeat_recommendation: {action: "retry", blocked_priority_fallback: structuredClone(fallback)},
    planning_horizon: {
      core_goal: {
        acceptance_contract: {
          outcome_requirements: {
            schema_version: "loopx_goal_outcomes_v0",
            outcomes: Array.from({length: 7}, (_, i) => makeOutcome(`o-${i}`)),
          },
        },
      },
    },
  };
  const nativeProjection = {
    path: "projection.json",
    sha256: "f".repeat(64),
    command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "f".repeat(64) + " --select '<pointer>'",
  };
  const baseDelivery = {
    operation: "context_delivery",
    scope: {goal_id: "goal-fallback", agent_id: "a1", session_id: "s1", context_epoch: "e1"},
    capture_id: "cap-fallback",
    surface: "quota_packet",
    context: payload,
    native_projection: nativeProjection,
  };

  // Ordinary context delivery continues deduplicating confirmed-equal fallback mirrors.
  const ordinary = evaluateTurnEnvelope(baseDelivery) as {
    changes: {path: (string | number)[]; value?: unknown}[];
  };
  assert.ok(ordinary.changes.some(edit => edit.path.join("/") === "context/heartbeat_recommendation/blocked_priority_fallback"
    && (edit.value as {context_ref?: string} | undefined)?.context_ref === "/blocked_priority_fallback"));

  // Explicit include_agent_todos_detail retains the complete fallback mirror even when other fields project.
  for (const request of [
    {...baseDelivery, include_agent_todos_detail: true},
    {
      operation: "progressive_context_delivery",
      surface: "quota_packet",
      context: payload,
      native_projection: nativeProjection,
      include_agent_todos_detail: true,
    },
  ]) {
    const explicit = evaluateTurnEnvelope(request) as {
      changes: {path: (string | number)[]; value?: unknown}[];
    };
    assert.ok(explicit.changes.some(edit => edit.path.join("/") === "projected" && edit.value === true));
    assert.equal(explicit.changes.some(edit =>
      edit.path.join("/") === "context/heartbeat_recommendation/blocked_priority_fallback"), false);
  }

  assert.throws(
    () => evaluateTurnEnvelope({...baseDelivery, include_agent_todos_detail: "yes"}),
    /include_agent_todos_detail/,
  );
  assert.throws(
    () => progressiveContextPlan({payload, surface: "quota_packet", include_agent_todos_detail: 1}),
    /include_agent_todos_detail/,
  );
});

test("initial read omits redundant summary_only outcome rows when container read commands exist", () => {
  const identity = {schema_version: "quota_settlement_identity_v0", effect_id: "eff-1",
    goal_id: "goal-scoped", agent_id: "agent-1", todo_id: "todo-1", turn_instance_id: "turn-1"};
  const summaryRow = (idx: number) => ({
    id: `out-${idx}`,
    owner_agent_id: "peer-1",
    basis_digest: "sha256:" + "c".repeat(64),
    revision: 2,
    todo_count: 1,
    summary_only: true,
    capture_read_command: `loopx quota context-read --select /deferred_settlement_details/goal_acceptance/outcome_requirements/outcomes/${idx}`,
    cold_read_command: "loopx goal-acceptance inspect --goal-id goal-scoped",
    read_modes: "capture_read_command=immutable admission baseline; cold_read_command=live workspace inspect",
  });
  const scopedContext = {
    ok: true, goal_id: "goal-scoped", agent_id: "agent-1", agent_identity: {agent_id: "agent-1"},
    should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    selected_todo: {todo_id: "todo-1"}, heartbeat_receipt: {settlement_identity: identity},
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      agent_channel: {delivery_allowed: true, work_context: {sources: [{
        source: "goal_acceptance",
        reason: FULL_OUTCOME_READ_GUIDANCE,
        content: {
          status: "loaded", ok: true, read_complete: true, decision_read_from_provider: true,
          legacy_fallback_used: false, provider_revision: "rev-scoped",
          goal_acceptance_contract: {outcome_requirements: {
            schema_version: "loopx_goal_outcomes_v0", current_lifetime: true, revision: 9, outcome_revision: 9,
            projection_mode: "turn_scoped_v0", full_outcome_count: 9, inline_outcome_count: 1, compacted_outcome_count: 8,
            full_outcomes_sha256: "sha256:" + "d".repeat(64),
            capture_read_command: "loopx quota context-read --select /deferred_settlement_details/goal_acceptance",
            cold_read_command: "loopx goal-acceptance inspect --goal-id goal-scoped",
            cold_read_instruction: "Use --include-detail goal_acceptance or cold_read_command.",
            outcomes: [
              {
                id: "out-0", objective: "Active objective.", revision: 9, owner_agent_id: "agent-1", todo_ids: ["todo-1"],
                sources: [{ref: "spec:0", summary: "Active provenance"}],
                requirements: [{id: "req-0", description: "Active requirement.", status: "unverified", planning_satisfied: false}],
              },
              ...Array.from({length: 8}, (_, i) => summaryRow(i + 1)),
            ],
          }},
          outcome_context: {
            schema_version: "outcome_context_navigation_v1", goal_id: "goal-scoped", agent_id: "agent-1",
            todo_id: "todo-1", outcome_revision: 9, provider_revision: "rev-scoped",
            coverage_complete: true, suggested_outcome_ids: ["out-0"],
          },
        },
      }]}},
      cli_channel: {
        execution_preparation: {state: "ready", todo_id: "todo-1"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: []},
      },
    },
  };
  const prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes";
  const request = {
    scope: {goal_id: "goal-scoped", agent_id: "agent-1", session_id: "sess-1", context_epoch: "ep-1"},
    capture_id: "cap-scoped", surface: "quota_packet",
    context: scopedContext, include_initial_read_plan: true,
    native_projection: {
      path: "projection.json", sha256: "e".repeat(64), initial_read_output_bytes: 12000,
      command_template: "loopx --format json quota context-read --capture-file projection.json --capture-sha256 " + "e".repeat(64) + " --select '<pointer>'",
    },
  };
  const {changes} = prepareProgressiveContextDelivery(request, [], ["ok", "goal_id"]) as {
    changes: {path: (string | number)[]; from?: (string | number)[]; value?: unknown; remove?: true}[];
  };
  const applied = structuredClone(request) as Record<string, unknown>;
  const get = (root: unknown, path: (string | number)[]) =>
    path.reduce<unknown>((node, key) => (node as Record<string | number, unknown>)[key], root);
  for (const edit of changes) {
    const parent = get(applied, edit.path.slice(0, -1)) as Record<string | number, unknown>;
    const key = edit.path.at(-1)!;
    if (edit.remove) delete parent[key];
    else parent[key] = structuredClone(edit.from ? get(request, edit.from) : edit.value);
  }
  const initialSelections = ((applied.initial_read_plan as {plan: {selections: {pointer: string}[]}}).plan.selections)
    .map(sel => sel.pointer);
  const reqBase = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements";
  assert.ok(initialSelections.includes(reqBase + "/capture_read_command"));
  assert.ok(initialSelections.includes(reqBase + "/cold_read_command"));
  assert.ok(initialSelections.includes(prefix + "/0"));
  assert.equal(initialSelections.some(p => p.startsWith(prefix + "/1")), false);
  assert.equal(initialSelections.some(p => p.startsWith(prefix + "/8")), false);

  // Delivered required-context projection still preserves per-row #9395 commands and read_modes verbatim.
  const deliveredSummaryRow = (get(applied, ["context", "interaction_contract", "agent_channel", "work_context", "sources", 0,
    "content", "goal_acceptance_contract", "outcome_requirements", "outcomes", 1]) as Record<string, unknown>);
  assert.equal(deliveredSummaryRow.summary_only, true);
  assert.ok(typeof deliveredSummaryRow.capture_read_command === "string");
  assert.ok(typeof deliveredSummaryRow.cold_read_command === "string");
  assert.ok(typeof deliveredSummaryRow.read_modes === "string");

  // Boundary <= 6 outcomes retains summary_only rows in initial read selections.
  const smallContext = structuredClone(scopedContext);
  const smallReqs = (smallContext.interaction_contract.agent_channel.work_context.sources[0].content
    .goal_acceptance_contract.outcome_requirements as {outcomes: unknown[]; full_outcome_count: number; compacted_outcome_count: number});
  smallReqs.outcomes = smallReqs.outcomes.slice(0, 6);
  smallReqs.full_outcome_count = 6;
  smallReqs.compacted_outcome_count = 5;
  const smallPointers = initialContextReadPointers(smallContext, []);
  assert.ok(smallPointers.includes(prefix + "/1/capture_read_command"));
});

test("progressiveContextPlan handles agent_review basis_digest, defers large manager agenda items and non-explore graph bloat", () => {
  const mkOutcome = (id: string, todoId: string, owner: string, note: string) => ({
    id, objective: `Deliver ${id}.`, revision: 2, owner_agent_id: owner, todo_ids: [todoId],
    sources: [{ref: `src:${id}`, summary: "Historical source provenance."}],
    requirements: [{
      id: "req-1",
      description: `Requirement for ${id}. ` + "Detailed criteria. ".repeat(12),
      status: "unverified",
      planning_satisfied: false,
      agent_review: {
        id: "req-1", conclusion: "unmet", note, evidence_refs: [`ev:${id}`],
        basis_digest: "sha256:" + "b".repeat(64), basis_current: false, independently_verified: false,
      },
    }],
  });
  const outcomes = [
    mkOutcome("out-active", "todo-active", "agent-a", "Active agent review detail."),
    mkOutcome("out-other", "todo-other", "peer-b", "Inactive peer review detail."),
    ...Array.from({length: 7}, (_, idx) => mkOutcome(`out-hist-${idx}`, `todo-h-${idx}`, "peer-c", "Historical detail.")),
  ];
  const longPurpose = "Coordinate cross-module review handoff without losing request scope. ".repeat(4);
  const largeItems = Array.from({length: 8}, (_, idx) => ({
    request_id: String(idx).repeat(64).slice(0, 64),
    direction: "incoming",
    request_revision: 1,
    agent_id: "agent-a",
    purpose: longPurpose,
    purpose_truncated: false,
    receipt_state: "pending",
    decision: null,
    step: "assess_request",
  }));
  const managerRead = {
    source: "turn_start_capability_hook",
    kind: "operator_inbox",
    capability_id: "manager-context",
    hook_id: "manager.context_inbox",
    ordering: "before_work",
    command: "loopx manager-inbox read --goal-id g1 --agent-id agent-a",
  };
  const managerSource = {
    ...managerRead,
    content: {
      ok: true,
      read_complete: false,
      unfinished_delegations: {
        count_unit: "request",
        items: largeItems,
        incoming_count: largeItems.length,
        outgoing_count: 0,
        omitted_count: 0,
        return_attention: {count: 0, items: [], omitted_count: 0},
        scan_complete: true,
        unavailable_count: 0,
        observed_at: "2026-11-27T00:00:00Z",
        read_command: managerRead.command,
        instruction: "Reconcile unfinished requests before proceeding.",
      },
    },
  };
  const largeGuidance = "Explore writeback guidance. ".repeat(60);
  const largeResults = Array.from({length: 3}, (_, idx) => ({
    finding_id: `f-${idx}`, node_id: "n-1", finding: `Finding ${idx}`, status: "confirmed",
    summary: "Detailed finding narrative. ".repeat(20),
  }));
  const largeFeedback = Array.from({length: 4}, (_, idx) => ({
    node_id: `n-${idx}`, metric: "latency", unit: "ms", higher_is_better: false,
    comparison_scope: "s1", best: {value: 10 + idx}, latest: {value: 11 + idx, measurement: {evidence_ref: `ev-${idx}`}},
    note: "Comparable profile details. ".repeat(12),
  }));
  const exploreSource = {
    source: "turn_start_capability_hook",
    kind: "explore_turn_context",
    capability_id: "explore",
    hook_id: "explore.turn_context",
    ordering: "before_work",
    command: "loopx explore turn-context --goal-id g1 --agent-id agent-a",
    content: {
      ok: true,
      goal_id: "g1",
      agent_id: "agent-a",
      graph_enabled: true,
      graph: {
        counts: {nodes: 3, findings: 3},
        guidance: "Check existing evidence.",
        recent_nodes: [{node_id: "n-1", title: "Node 1", status: "exploring"}],
        recent_findings: [{finding_id: "f-0", node_id: "n-1", title: "Finding 0", status: "confirmed"}],
        writeback_results: largeResults,
        result_page: {total: 3, offset: 0, limit: 3, remaining: 0, revision: "r1"},
        measurement_feedback: largeFeedback,
        measurement_guidance: "Compare only matching scopes.",
        measurement_feedback_page: {total: 4, offset: 0, limit: 3, remaining: 1, revision: "r1"},
        result_writeback_guidance: largeGuidance,
        record_node_template: "loopx explore node --title <title>",
        record_finding_template: "loopx explore finding --node <id>",
      },
    },
  };
  const payload = {
    ok: true,
    goal_id: "g1",
    agent_id: "agent-a",
    effective_action: "unsettled_host_turn_recovery",
    normal_delivery_allowed: false,
    selected_todo: {todo_id: "todo-active", required_capabilities: [] as string[]},
    planning_horizon: {
      core_goal: {
        acceptance_contract: {
          outcome_requirements: {schema_version: "loopx_goal_outcomes_v0", current_lifetime: true, outcomes},
        },
      },
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      agent_channel: {
        required_reads: [managerRead],
        work_context: {sources: [managerSource, exploreSource]},
      },
    },
  };

  const plan = progressiveContextPlan({payload, surface: "quota_packet"});
  const deferredPointers = (plan.deferred as {path: (string | number)[]}[]).map(
    entry => "/" + entry.path.map(k => String(k)).join("/"),
  );
  // Active outcome preserves requirements while deferring review note/evidence_refs; inactive outcomes defer requirements even with basis_digest.
  assert.ok(deferredPointers.includes("/planning_horizon/core_goal/acceptance_contract/outcome_requirements/outcomes/0/requirements/0/agent_review/note"));
  assert.ok(deferredPointers.includes("/planning_horizon/core_goal/acceptance_contract/outcome_requirements/outcomes/1/requirements"));
  assert.ok(!deferredPointers.includes("/planning_horizon/core_goal/acceptance_contract/outcome_requirements/outcomes/0/requirements"));
  // Manager unfinished_delegations.items deferred on recovery when in required_reads.
  assert.ok(deferredPointers.includes("/interaction_contract/agent_channel/work_context/sources/0/content/unfinished_delegations/items"));
  // Non-explore turn defers large graph writeback_results, measurement_feedback, and authoring boilerplate.
  assert.ok(deferredPointers.includes("/interaction_contract/agent_channel/work_context/sources/1/content/graph/writeback_results"));
  assert.ok(deferredPointers.includes("/interaction_contract/agent_channel/work_context/sources/1/content/graph/measurement_feedback"));
  assert.ok(deferredPointers.includes("/interaction_contract/agent_channel/work_context/sources/1/content/graph/result_writeback_guidance"));
  assert.ok(initialContextReadPointers(payload, ["ok", "goal_id"]).includes(
    "/interaction_contract/agent_channel/work_context/sources/0/content/unfinished_delegations/incoming_count",
  ));

  // The native opening is selected from the projected view, after the rows moved.
  const agendaPath = "/interaction_contract/agent_channel/work_context/sources/0/content/unfinished_delegations";
  const attention = {count: 1, omitted_count: 0, items: [{
    step: "consume_peer_result", request_id: "returned", unconsumed_return_count: 1, returns: [{consumed: false}],
  }]};
  const {items: _items, ...summary} = managerSource.content.unfinished_delegations;
  const compact = {...summary, supporting_material_pointer: agendaPath, return_attention: attention};
  const source = {path: "complete.json", sha256: "pinned-source"};
  const details = {...source, instruction: "Read the pinned source before dependent work.",
    unread_context_index: {source, pointers: [agendaPath + "/items"], coverage_confirmed: false, read_before_dependent_work: true}};
  function opening(agenda: Record<string, unknown>, contextDetails: typeof details | null = details) {
    const channel = payload.interaction_contract.agent_channel;
    return initialContextReadPointers({...payload, context_details: contextDetails ?? undefined, interaction_contract: {
      ...payload.interaction_contract, agent_channel: {...channel, work_context: {sources: [
        {...managerSource, content: {...managerSource.content, unfinished_delegations: agenda}}, exploreSource,
      ]}},
    }}, ["ok", "goal_id"]);
  }
  const first = opening(compact);
  const cue = first.indexOf(agendaPath + "/return_attention");
  assert.ok(cue >= 0 && cue < first.indexOf(agendaPath + "/incoming_count"));
  assert.ok(first.includes("/interaction_contract/agent_channel/required_reads") && !first.includes(agendaPath));
  assert.ok(opening(compact, null).includes(agendaPath));
  const incomingAttention = {count: 2, omitted_count: 1, items: [{
    request_id: "incoming-1", request_revision: 1, step: "assess_request", decision: null, source_agent_id: "steward",
  }]};
  const incomingOnly = opening({
    ...summary, supporting_material_pointer: agendaPath,
    incoming_attention: incomingAttention,
    return_attention: {count: 0, items: [], omitted_count: 0},
  });
  const incomingCue = incomingOnly.indexOf(agendaPath + "/incoming_attention");
  assert.ok(incomingCue >= 0 && incomingCue < incomingOnly.indexOf(agendaPath + "/incoming_count"));
  assert.ok(!incomingOnly.includes(agendaPath + "/return_attention") && !incomingOnly.includes(agendaPath));
  const bothCues = opening({...compact, incoming_attention: incomingAttention});
  assert.ok(bothCues.indexOf(agendaPath + "/incoming_attention") >= 0);
  assert.ok(bothCues.indexOf(agendaPath + "/return_attention") >= 0);
  for (const changed of [
    {...compact, supporting_material_pointer: agendaPath + "/other"},
    {...compact, incoming_count: -1}, {...compact, future_gate: true},
    {...compact, return_attention: {...attention, future_gate: true}},
    {...compact, incoming_attention: {...incomingAttention, future_gate: true}},
    {...compact, incoming_attention: {...incomingAttention, count: 99}},
  ]) assert.ok(opening(changed).includes(agendaPath));
  assert.ok(opening(compact, {...details, sha256: "other-source"}).includes(agendaPath));
  assert.ok(opening(compact, {...details, unread_context_index: {
    ...details.unread_context_index, pointers: ["/unrelated/items"],
  }}).includes(agendaPath));

  const agendaCommand = "/interaction_contract/agent_channel/work_context/sources/0/command";
  assert.ok(!first.includes(agendaCommand));
  const changedRead = opening({...compact, read_command: "loopx manager-inbox read --different-route"});
  assert.ok(changedRead.includes(agendaPath) && changedRead.includes(agendaCommand));

  // When selected_todo explicitly requires explore, keep Explore graph history & templates inline.
  const exploreTurn = structuredClone(payload);
  exploreTurn.selected_todo = {todo_id: "todo-active", required_capabilities: ["explore"]};
  const explorePlan = progressiveContextPlan({payload: exploreTurn, surface: "quota_packet"});
  const exploreDeferred = (explorePlan.deferred as {path: (string | number)[]}[]).map(
    entry => "/" + entry.path.map(k => String(k)).join("/"),
  );
  assert.equal(exploreDeferred.some(ptr => ptr.includes("/content/graph/")), false);

  // Small manager agenda (< 2048 B) stays inline.
  const smallPayload = structuredClone(payload);
  const smallUnfinished = (smallPayload.interaction_contract.agent_channel.work_context.sources[0].content as typeof managerSource.content).unfinished_delegations;
  smallUnfinished.items = [largeItems[0]];
  smallUnfinished.incoming_count = 1;
  const smallPlan = progressiveContextPlan({payload: smallPayload, surface: "quota_packet"});
  const smallDeferred = (smallPlan.deferred as {path: (string | number)[]}[]).map(
    entry => "/" + entry.path.map(k => String(k)).join("/"),
  );
  assert.equal(smallDeferred.some(ptr => ptr.includes("unfinished_delegations")), false);
});

test("ready work reuses only an observed Vision judge and keeps its current controls", () => {
  const identity = {goal_id: "goal", todo_id: "work", agent_id: "worker", effect_id: "receipt"};
  const judge = {done: false, decision: "continue", reason: "Acceptance evidence is incomplete.",
    agent_judge_instruction: "Check every required outcome before making a claim. ".repeat(22),
    evidence_read_instruction: "Verify the current source before relying on a result. ".repeat(14),
    registry_read_instruction: "Open the registered evidence through its owner. ".repeat(13),
    done_only_when: ["All requirements have been independently verified."],
    continue_when: ["An applicable requirement still lacks evidence."], otherwise: "continue"};
  const audit = {required: true, required_before_closeout: ["Review the acceptance evidence."],
    recommended_action: "Check the current missing evidence.", vision_gap_judge: judge};
  const context = {
    schema_version: "loopx_turn_envelope_v1", ok: true, should_run: true,
    goal_id: "goal", agent_identity: {agent_id: "worker"}, registry: "registry.json", runtime_root: "runtime",
    selected_todo: {todo_id: "work"}, effective_action: "normal_run", normal_delivery_allowed: true,
    heartbeat_receipt: {settlement_identity: identity},
    interaction_contract: {schema_version: "loopx_interaction_contract_v0", mode: "bounded_delivery",
      user_channel: {action_required: false}, agent_channel: {delivery_allowed: true, work_context: {sources: []}},
      cli_channel: {execution_preparation: {state: "ready", todo_id: "work"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: []},
        vision_continuation_audit: audit}},
  };
  const path = ["interaction_contract", "cli_channel", "vision_continuation_audit"];
  const address = "/" + [...path, "vision_gap_judge"].join("/");
  const seen = contextReadSectionDigests({context}, [path]);
  assert.match(String(seen[address]), /^[a-f0-9]{64}$/);

  const observed = (current: Record<string, unknown>, proof: Record<string, unknown>, visionDetail = false) => {
    const {changes} = prepareProgressiveContextDelivery({
      scope: {goal_id: "goal", agent_id: "worker", session_id: "session", context_epoch: "epoch"},
      capture_id: "current", surface: "quota_packet", context: current, observe_first_read: true,
      native_projection: {path: "projection.json", sha256: "a".repeat(64),
        command_template: "loopx --format json quota context-read --select '<pointer>'"},
      consumed_pointers: proof, include_vision_detail: visionDetail,
    }, [], ["effective_action"], undefined, undefined, undefined, expandCliVisionAuditForRead) as {
      changes: {path: (string | number)[]; value: unknown}[];
    };
    const writes = changes.filter(change => change.path[0] === "observed_first_read");
    if (!writes.length) return undefined;
    return {
      reused: writes.find(change => change.path.join("/") === "observed_first_read/reused")?.value,
      pointers: writes.filter(change => change.path[1] === "selections" && change.path[3] === "pointer")
        .map(change => change.value),
    };
  };
  const before = structuredClone(context);
  assert.equal(observed(context, {}), undefined);
  assert.equal(observed(context, {[address]: "0".repeat(64)}), undefined);
  const warm = observed(context, seen);
  assert.deepEqual(warm?.reused, {[address]: seen[address]});
  for (const key of ["done", "decision", "reason"])
    assert.ok(warm?.pointers.includes(address + "/" + key));
  for (const key of ["required", "required_before_closeout", "recommended_action"])
    assert.ok(warm?.pointers.includes("/" + [...path, key].join("/")));
  assert.ok(warm?.pointers.every(pointer => typeof pointer === "string" && pointer !== address && !pointer.includes("judge_instruction")));
  assert.deepEqual(context, before, "explicit recovery keeps the complete audit");

  const withAudit = (value: typeof audit) => ({...context, interaction_contract: {...context.interaction_contract,
    cli_channel: {...context.interaction_contract.cli_channel, vision_continuation_audit: value}}});
  assert.equal(observed(withAudit({...audit, vision_gap_judge: {...judge, reason: "A requirement changed."}}), seen), undefined);
  assert.equal(observed(withAudit({...audit, vision_gap_judge: {...judge, registry_read_instruction: "See the new owner."}}), seen), undefined);
  const unknown = {...judge, unknown_obligation: "Check the new source."};
  const unknownContext = withAudit({...audit, vision_gap_judge: unknown});
  const unknownSeen = contextReadSectionDigests({context: unknownContext}, [path]);
  assert.equal(unknownSeen[address], undefined);
  assert.equal(observed(unknownContext, seen), undefined);
  assert.equal(observed({...context, registry: "another.json"}, seen), undefined);
  assert.equal(observed({...context, replan_action_packet: {active: true}}, seen), undefined);
  assert.equal(observed(context, seen, true), undefined);

  const alias = {projection_ref: "$.vision_continuation_audit", projection_view: "cli_channel", required: true};
  const linked = {...context, vision_continuation_audit: {schema_version: "vision_continuation_audit_v0", ...audit},
    interaction_contract: {...context.interaction_contract, cli_channel: {...context.interaction_contract.cli_channel,
      vision_continuation_audit: alias}}};
  assert.deepEqual(observed(linked, seen), warm);
  assert.deepEqual(linked.interaction_contract.cli_channel.vision_continuation_audit, alias);
  assert.throws(() => observed({...linked, vision_continuation_audit: {}}, seen), /complete inline root owner/);
});

test("inline work preserves the current scoped step and omits its server-owned basis", () => {
  const identity = {todo_id: "check", agent_id: "worker", effect_id: "effect"};
  const selected = {todo_id: "check", text: "Qualify delivery."};
  const context = {schema_version: "loopx_turn_envelope_v1", ok: true, should_run: true,
    effective_action: "normal_run", normal_delivery_allowed: true, selected_todo: selected,
    heartbeat_receipt: {settlement_identity: identity},
    scheduler_hint: {action: "run_now", app_automation: {host_action: "none"}},
    interaction_contract: {schema_version: "loopx_interaction_contract_v0", mode: "bounded_delivery",
      user_channel: {action_required: false},
      agent_channel: {delivery_allowed: true, must_attempt: true, required_reads: [],
        work_context: {complete: true, selected_todo_text_verified: true, selected_todo_ref: "selected_todo"}},
      cli_channel: {execution_preparation: {state: "ready", todo_id: "check"},
        settlement_plan: {schema_version: "quota_settlement_plan_v2", identity, ordered_steps: [
          {kind: "durable_writeback", owner: "agent", semantic_closeout_command_template: "settle this turn"},
        ]}}}};
  const original = inlineNormalWorkOpening(context, {});
  assert.ok(original);
  const lane = {todo_id: "check", agent_id: "worker", next_step: "Verify the repaired export.",
    next_action_basis: `sha256:${"a".repeat(64)}`};
  const open = (row: Record<string, unknown>) => inlineNormalWorkOpening({...context, agent_lane_next_action: row}, {});
  const result = open(lane);
  assert.deepEqual(result?.work_opening, {effective_action: "normal_run", reason: undefined,
    selected_todo: selected, settlement_identity: identity, settlement_command: "settle this turn",
    next_step: lane.next_step});
  const work = result?.work_opening as Record<string, unknown>;
  const bytes = (value: unknown) => Buffer.byteLength(JSON.stringify(value), "utf8");
  assert.equal(bytes({...work, next_action_basis: lane.next_action_basis}) - bytes(work), 94);
  const selectedPaths = initialContextReadPointers({...context, agent_lane_next_action: lane}, []);
  assert.ok(selectedPaths.includes("/agent_lane_next_action/next_step"));
  assert.ok(!selectedPaths.includes("/agent_lane_next_action/next_action_basis"));
  for (const change of [{todo_id: "other"}, {agent_id: "peer"}, {next_step: " "}, {next_step: true}, {next_step: "字".repeat(800)}])
    assert.equal(open({...lane, ...change}), undefined);
});
