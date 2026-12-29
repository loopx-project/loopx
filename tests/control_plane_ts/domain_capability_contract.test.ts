import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { improvementContextProvider } from "../../loopx/control_plane/capabilities/goal_capability_organization.ts";
import {
  BUILTIN_CORE_DOMAIN_PACK_ID,
  BUILTIN_CORE_DOMAIN_PACK_VERSION,
  BUILTIN_DOMAIN_CAPABILITIES,
  BUILTIN_DOMAIN_CAPABILITY_REGISTRY,
  BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS,
  DOMAIN_CAPABILITY_CATALOG_SCHEMA_VERSION,
  DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION,
  DOMAIN_FRONTSTAGE_PROJECTION_SCHEMA_VERSION,
  DOMAIN_TRANSITION_BATCH_SCHEMA_VERSION,
  ISSUE_FIX_DOMAIN_CAPABILITY,
  assertNonEscalatingCapabilityOutput,
  createDomainCapabilityRegistry,
  type DomainCapabilityDefinition,
  type DomainFrontstageProjection,
  type DomainTransitionProposalBatch,
} from "../../loopx/control_plane/domain_pack/index.ts";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { evaluateGoalAgentContext } from "../../loopx/control_plane/goal_agent_context.ts";

test("BUILTIN_DOMAIN_CAPABILITY_REGISTRY converges 6 real capabilities and synthesizes a valid DomainPackManifest", () => {
  const ids = BUILTIN_DOMAIN_CAPABILITY_REGISTRY.capabilityIds();
  assert.deepEqual(ids, [
    "issue_fix",
    "pr_review_queue",
    "material_lifecycle",
    "explore_scientific",
    "periodic_report",
    "goal_capability_organization",
  ]);
  assert.equal(BUILTIN_DOMAIN_CAPABILITY_REGISTRY.opcodes().length, 18);
  assert.equal(BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS.length, 23);
  assert.deepEqual(BUILTIN_DOMAIN_CAPABILITY_REGISTRY.contextProviders(), [
    improvementContextProvider,
  ]);
  const runtimeHandlers = createEffectRuntimeHandlers({
    fingerprint: "registry-method-parity",
    requestShutdown: () => undefined,
  });
  for (const method of BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS) {
    assert.equal(
      runtimeHandlers.has(method),
      true,
      `createEffectRuntimeHandlers missing built-in capability method '${method}'`,
    );
  }

  const manifestResult = BUILTIN_DOMAIN_CAPABILITY_REGISTRY.synthesizePackManifest({
    pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
    pack_version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
    title: "LoopX Built-In Core Domain Capability Pack",
  });
  assert.equal(manifestResult.ok, true);
  assert.deepEqual(manifestResult.violations, []);
  assert.ok(manifestResult.manifest !== null);
  assert.equal(manifestResult.manifest.capabilities.length, 6);
  assert.equal(manifestResult.manifest.authority_policy.grants_goal_authority, false);
  assert.equal(manifestResult.manifest.authority_policy.grants_merge_authority, false);

  const exploreSummary = BUILTIN_DOMAIN_CAPABILITY_REGISTRY.summaries().find(
    (s) => s.capability_id === "explore_scientific",
  );
  assert.ok(exploreSummary !== undefined);
  assert.equal(exploreSummary.schema_version, DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION);
  assert.deepEqual(exploreSummary.scientific_operator_ids, [
    "scoped_yardstick_fidelity",
    "counterfactual_continuation",
    "checkpoint_ratchet",
    "evolutionary_population",
    "trajectory_plateau",
    "budgeted_continuation",
  ]);
  assert.deepEqual(exploreSummary.acceptance_tree_binding, {
    gate_prerequisite_policy: "m1_behavior_before_efficiency",
    metric_ratchet_policy: "incumbent_monotonic_ratchet",
    owner_gate_on_relaxation: true,
  });
});

test("DomainCapabilityRegistry enforces fail-closed definition invariants and non-escalating outputs", () => {
  // 1. Duplicate capability_id rejected
  assert.throws(
    () =>
      createDomainCapabilityRegistry([
        ISSUE_FIX_DOMAIN_CAPABILITY,
        ISSUE_FIX_DOMAIN_CAPABILITY,
      ]),
    /duplicate DomainCapability 'issue_fix'/,
  );

  // 2. Duplicate opcode across capabilities rejected
  const duplicateOpcodeCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "issue_fix_clone",
  };
  assert.throws(
    () =>
      createDomainCapabilityRegistry([
        ISSUE_FIX_DOMAIN_CAPABILITY,
        duplicateOpcodeCap,
      ]),
    /duplicate opcode 'capabilities\.issue_fix\.monitor_reconciliation\.plan'/,
  );

  // 3. suggest_only ceiling cannot declare write side effects
  const illegalWriteCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "illegal_suggest_writer",
    autonomy_ceiling: "suggest_only",
    side_effect: "external_gated",
  };
  assert.throws(
    () => createDomainCapabilityRegistry([illegalWriteCap]),
    /with autonomy_ceiling=suggest_only must declare side_effect=read_only/,
  );

  // 4. Microkernel fields forbidden inside DomainState stable_key_fields
  const kernelFieldLeakCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "kernel_leak_cap",
    domain_state: {
      stream_ids: ["prs"],
      stable_key_fields: ["todo_id"],
      idempotency_fingerprint_field: "fp",
    },
  };
  assert.throws(
    () => createDomainCapabilityRegistry([kernelFieldLeakCap]),
    /cannot duplicate kernel\/private field 'todo_id'/,
  );

  // 5. Path traversal entrypoint rejected
  const traversalCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "traversal_cap",
    entrypoint: "../outside/secret.ts",
  };
  assert.throws(
    () => createDomainCapabilityRegistry([traversalCap]),
    /must be a safe repository-relative path/,
  );

  // 6. AcceptanceTree relaxation without Owner Gate rejected
  const relaxedTreeCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "relaxed_tree_cap",
    acceptance_tree_binding: {
      gate_prerequisite_policy: "boolean_gates_only",
      metric_ratchet_policy: "not_applicable",
      owner_gate_on_relaxation: false as unknown as true,
    },
  };
  assert.throws(
    () => createDomainCapabilityRegistry([relaxedTreeCap]),
    /owner_gate_on_relaxation=true/,
  );

  // 7. Non-escalation check catches smuggled kernel authority keys recursively
  for (const smuggled of [
    { nested: { should_run: true } },
    { items: [{ lease_granted: "lease_1" }] },
    { gate_override: true },
    { admin_bypass: true },
    { execution_authorized: true },
    { grants_merge_authority: true },
    { grants_goal_authority: true },
  ]) {
    assert.throws(
      () => assertNonEscalatingCapabilityOutput(smuggled, "test_cap"),
      /attempted to emit forbidden kernel authority key|attempted to escalate/,
    );
  }
});

test("DomainCapabilityRegistry rejects machine-private local_path leaks in frontstage projections", async () => {
  const leakyCap: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "leaky_frontstage",
    operations: [
      {
        opcode: "test.leaky_frontstage.noop",
        side_effect: "read_only",
        summary: "No-op test operation",
        handler: () => ({ ok: true }),
      },
    ],
    project_frontstage: () => ({
      status_label: "bad",
      headline: "Leaky projection",
      metrics: {
        nested: { local_path: "/private/machine/checkout" } as unknown as string,
      },
      highlights: ["bad"],
    }),
  };
  const reg = createDomainCapabilityRegistry([leakyCap]);
  await assert.rejects(
    reg.projectFrontstage("leaky_frontstage", {}),
    /frontstage projection leaked machine-private local_path/,
  );
});

test("Cordis-inspired activateScope keeps missing-inject capabilities quietly inactive and disposes LIFO", async () => {
  const events: string[] = [];
  const capA: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_a",
    inject: {
      runtime_capabilities: ["cap_runtime_a"],
      scientific_operators: [],
      context_phases: [],
    },
    operations: [
      {
        opcode: "test.cap_a.run",
        side_effect: "read_only",
        summary: "Cap A",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:a");
      return () => {
        events.push("dispose:a");
      };
    },
  };
  const capB: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_b",
    inject: {
      runtime_capabilities: ["cap_runtime_b"],
      scientific_operators: [],
      context_phases: [],
    },
    operations: [
      {
        opcode: "test.cap_b.run",
        side_effect: "read_only",
        summary: "Cap B",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:b");
      return async () => {
        events.push("dispose:b");
      };
    },
  };
  const capMissing: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_missing",
    inject: {
      runtime_capabilities: ["external_evidence_poll"],
      scientific_operators: [],
      context_phases: [],
    },
    operations: [
      {
        opcode: "test.cap_missing.run",
        side_effect: "read_only",
        summary: "Cap Missing",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:missing");
      return () => {
        events.push("dispose:missing");
      };
    },
  };

  const registry = createDomainCapabilityRegistry([capA, capB, capMissing]);
  const scope = registry.activateScope({
    available_runtime_capabilities: ["cap_runtime_a", "cap_runtime_b"],
  });
  assert.deepEqual(scope.active_capability_ids, ["cap_a", "cap_b"]);
  assert.deepEqual(scope.inactive, [
    {
      capability_id: "cap_missing",
      reason: "missing_runtime_capability",
      missing_capabilities: ["external_evidence_poll"],
    },
  ]);
  assert.deepEqual(events, ["activate:a", "activate:b"]);
  assert.equal(scope.disposed(), false);

  await scope.dispose();
  assert.equal(scope.disposed(), true);
  // Deterministic LIFO teardown, and idempotent on repeated dispose()
  assert.deepEqual(events, ["activate:a", "activate:b", "dispose:b", "dispose:a"]);
  await scope.dispose();
  assert.deepEqual(events, ["activate:a", "activate:b", "dispose:b", "dispose:a"]);
});

test("Effect runtime dispatches unified domain_capability.*, domain_pack.manifest.*, and migrated capability opcodes", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "domain-capability-test",
    requestShutdown: () => undefined,
  });

  // 1. Catalog endpoint
  const catalog = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_capability.catalog",
    { pack_id: BUILTIN_CORE_DOMAIN_PACK_ID },
  )) as Record<string, unknown>;
  assert.equal(catalog.schema_version, DOMAIN_CAPABILITY_CATALOG_SCHEMA_VERSION);
  assert.equal(catalog.capability_count, BUILTIN_DOMAIN_CAPABILITIES.length);

  // 2. DomainPack manifest validate & qualify via persistent Effect runtime (retiring cold-spawn CLI)
  const synthesized = BUILTIN_DOMAIN_CAPABILITY_REGISTRY.synthesizePackManifest({
    pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
    pack_version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
    title: "Synthesized Pack",
  });
  assert.ok(synthesized.manifest !== null);
  const validated = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.manifest.validate",
    { manifest: synthesized.manifest },
  )) as Record<string, unknown>;
  assert.equal(validated.ok, true);
  assert.equal(validated.manifest_digest, synthesized.manifest_digest);

  const qualified = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.manifest.qualify",
    {
      manifest: synthesized.manifest,
      env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
      byoc_guard: {
        ready: true,
        reason: "loopback_only",
        telemetry_suppressed: true,
      },
      mounted_verify_tree_packs: [
        {
          pack_id: "loopx-self-host",
          status: "mounted_verified",
        },
      ],
      available_capabilities: BUILTIN_DOMAIN_CAPABILITY_REGISTRY.capabilityIds(),
    },
  )) as Record<string, unknown>;
  assert.equal(qualified.qualified, true);
  assert.equal(qualified.zero_egress_enforced, true);
  assert.equal(qualified.verify_tree_status, "verified");
  assert.deepEqual(qualified.violations, []);

  // 3. issue_fix transition proposal + read-only frontstage projection
  const issueFixObs = {
    schema_version: "loopx_issue_fix_monitor_plan_result_v0",
    active_bucket_count: 1,
    active_member_count: 2,
    next_due_at: "2026-12-12T04:00:00Z",
    cadence: "15m",
    steps: [
      {
        operation: "add",
        target_key: "issue-fix-pr-monitor:org/repo:review_and_checks",
        action_kind: "issue_fix_pr_state_watch",
        text: "Watch 2 open PRs in org/repo (review_and_checks)",
        metadata: {
          cadence: "15m",
          result_hash: "sha256:abc",
        },
      },
    ],
  };
  const issueTransitions = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_capability.propose_transitions",
    { capability_id: "issue_fix", observation: issueFixObs },
  )) as Record<string, unknown>;
  assert.equal(issueTransitions.schema_version, DOMAIN_TRANSITION_BATCH_SCHEMA_VERSION);
  assert.equal(issueTransitions.grants_execution_authority, false);
  assert.deepEqual(issueTransitions.proposals, [
    {
      proposal_kind: "continuous_monitor",
      target_key: "issue-fix-pr-monitor:org/repo:review_and_checks",
      action_kind: "issue_fix_pr_state_watch",
      monitor_operation: "add",
      cadence: "15m",
      result_hash: "sha256:abc",
      material_change: true,
      summary: "Watch 2 open PRs in org/repo (review_and_checks)",
    },
  ]);

  const issueFrontstage = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_capability.project_frontstage",
    { capability_id: "issue_fix", observation: issueFixObs },
  )) as Record<string, unknown>;
  assert.equal(issueFrontstage.schema_version, DOMAIN_FRONTSTAGE_PROJECTION_SCHEMA_VERSION);
  assert.equal(issueFrontstage.writes_source_state, false);
  assert.equal(issueFrontstage.creates_parallel_state_machine, false);
  assert.equal(issueFrontstage.status_label, "monitoring");

  // 4. pr_review_queue transition proposals across hold vs clear
  const prHoldTransitions = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_capability.propose_transitions",
    {
      capability_id: "pr_review_queue",
      observation: {
        schema_version: "pull_request_review_approval_closeout_v0",
        repository: "org/repo",
        exact_head: "deadbeef",
        status: "hold",
        blocking_review_count: 1,
        hold_reasons: ["changes_requested_on_exact_head"],
      },
    },
  )) as Record<string, unknown>;
  assert.equal(
    ((prHoldTransitions.proposals as Array<Record<string, unknown>>)[0])?.proposal_kind,
    "user_gate",
  );

  // 5. explore_scientific checkpoint ratchet + methodology catalog opcode
  const exploreTransitions = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_capability.propose_transitions",
    {
      capability_id: "explore_scientific",
      observation: {
        schema_version: "checkpoint_ratchet_decision_v0",
        node_id: "metric_p95_latency",
        ratchet_disposition: "restore_incumbent_and_fork_session",
        ratchet_trigger: "severe_regression_from_incumbent",
        plateau_status: "regressing",
        should_fork_session: true,
        recommended_meta_action: "branch_from_incumbent",
        incumbent_checkpoint: { authoritative_value: 0.91 },
        dead_end_ledger: { entries: [{ dead_end_id: "de_1" }] },
      },
    },
  )) as Record<string, unknown>;
  assert.deepEqual(exploreTransitions.proposals, [
    {
      proposal_kind: "advancement_task",
      target_key: "explore-ratchet:metric_p95_latency:fork",
      action_kind: "explore_counterfactual_fork",
      summary:
        "Ratchet trigger 'severe_regression_from_incumbent' (restore_incumbent_and_fork_session) on node metric_p95_latency: pivot mechanism from confirmed incumbent checkpoint.",
      required_write_scopes: [],
      required_capabilities: [],
    },
  ]);

  const operatorCatalog = (await dispatchEffectRuntimeMethod(
    handlers,
    "methodology.operators.catalog",
    {},
  )) as Record<string, unknown>;
  assert.ok(Array.isArray(operatorCatalog.operators));

  // 6. AgentContextProvider wiring via evaluateGoalAgentContext
  const agentCtx = evaluateGoalAgentContext({
    phase: "before_plan",
    scope: { goal_id: "goal_test", agent_id: "architect" },
    capability_improvement: {
      mode: "bounded",
      discovery_budget_minutes: 5,
      max_trials: 1,
    },
  });
  assert.ok(agentCtx !== null);
  assert.equal(agentCtx.authority, "guidance_only");
  const contributions = agentCtx.contributions as Array<Record<string, unknown>>;
  assert.equal(
    contributions.some((c) => c.capability_id === "goal_capability_organization"),
    true,
  );
});

test("material proposals and projections agree for ranking requests and returned plans", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "domain-material-ranking",
    requestShutdown: () => undefined,
  });
  const dispatch = (method: string, observation: Record<string, unknown>) =>
    dispatchEffectRuntimeMethod(handlers, method, { capability_id: "material_lifecycle", observation });
  const propose = "domain_capability.propose_transitions";
  const project = "domain_capability.project_frontstage";
  for (const aligned of [false, true]) {
    const request = {
      ordered_material_refs: aligned ? ["quick", "deep"] : ["deep", "quick"],
      top_window_size: 2,
      annotations: [
        { material_ref: "deep", horizon_wave: "imminent_gate", effort_band: "deep_monograph" },
        { material_ref: "quick", horizon_wave: "imminent_gate", effort_band: "quick_slice" },
      ],
    };
    const plan = await dispatchEffectRuntimeMethod(
      handlers, "material_lifecycle.plan_wave_rerank", request,
    ) as Record<string, unknown>;
    assert.deepEqual(plan.reordered_material_refs, ["quick", "deep"]);
    assert.equal(plan.no_change, aligned);
    for (const observation of [request, plan]) {
      const batch = await dispatch(propose, observation) as DomainTransitionProposalBatch;
      assert.equal(batch.grants_execution_authority, false);
      assert.deepEqual(batch.proposals.map(p => p.proposal_kind), [aligned ? "no_followup" : "user_gate"]);
      const view = await dispatch(project, observation) as DomainFrontstageProjection;
      assert.equal(view.writes_source_state, false);
      assert.equal(view.status_label, aligned ? "aligned" : "rerank_proposed");
      assert.deepEqual(view.metrics, { total_items: 2, moved_count: aligned ? 0 : 2 });
    }
    for (const method of [propose, project]) {
      for (const invalid of [
        { moves: undefined }, { reordered_material_refs: undefined }, { no_change: !aligned },
      ]) {
        await assert.rejects(dispatch(method, { ...plan, ...invalid }), /material plan/);
      }
    }
  }
});

test("activateScope validates members up front and rolls back started hooks in LIFO order on failure", () => {
  const events: string[] = [];
  const capA: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_a",
    inject: { runtime_capabilities: [], scientific_operators: [], context_phases: [] },
    operations: [
      {
        opcode: "test.rollback.cap_a",
        side_effect: "read_only",
        summary: "Cap A",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:a");
      return () => {
        events.push("dispose:a");
      };
    },
  };
  const capB: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_b",
    inject: { runtime_capabilities: [], scientific_operators: [], context_phases: [] },
    operations: [
      {
        opcode: "test.rollback.cap_b",
        side_effect: "read_only",
        summary: "Cap B",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:b");
      return () => {
        events.push("dispose:b");
      };
    },
  };
  const capFail: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_fail",
    inject: { runtime_capabilities: [], scientific_operators: [], context_phases: [] },
    operations: [
      {
        opcode: "test.rollback.cap_fail",
        side_effect: "read_only",
        summary: "Cap Fail",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:fail");
      throw new Error("activation_boom");
    },
  };

  const registry = createDomainCapabilityRegistry([capA, capB, capFail]);

  // 1. Unknown member fails before any hook starts
  assert.throws(
    () =>
      registry.activateScope({
        capability_ids: ["cap_a", "unknown_cap"],
        available_runtime_capabilities: [],
      }),
    /unknown DomainCapability 'unknown_cap'/,
  );
  assert.deepEqual(events, []);

  // 2. Duplicate member fails before any hook starts
  assert.throws(
    () =>
      registry.activateScope({
        capability_ids: ["cap_a", "cap_a"],
        available_runtime_capabilities: [],
      }),
    /duplicate capability_id 'cap_a' in activateScope/,
  );
  assert.deepEqual(events, []);

  // 3. Failure in later hook rolls back started hooks in LIFO order and rethrows activation error
  assert.throws(
    () =>
      registry.activateScope({
        capability_ids: ["cap_a", "cap_b", "cap_fail"],
        available_runtime_capabilities: [],
      }),
    /activation_boom/,
  );
  assert.deepEqual(events, [
    "activate:a",
    "activate:b",
    "activate:fail",
    "dispose:b",
    "dispose:a",
  ]);

  // 4. Rollback error still runs remaining earlier cleanups and preserves both errors in AggregateError
  const rollbackEvents: string[] = [];
  const capARollback: DomainCapabilityDefinition = {
    ...capA,
    on_activate_scope: () => {
      rollbackEvents.push("activate:a");
      return () => {
        rollbackEvents.push("dispose:a");
      };
    },
  };
  const capBThrowCleanup: DomainCapabilityDefinition = {
    ...capB,
    on_activate_scope: () => {
      rollbackEvents.push("activate:b");
      return () => {
        rollbackEvents.push("dispose:b:throw");
        throw new Error("rollback_boom");
      };
    },
  };
  const capFailRollback: DomainCapabilityDefinition = {
    ...capFail,
    on_activate_scope: () => {
      rollbackEvents.push("activate:fail");
      throw new Error("activation_boom");
    },
  };
  const registryWithRollbackError = createDomainCapabilityRegistry([
    capARollback,
    capBThrowCleanup,
    capFailRollback,
  ]);
  assert.throws(
    () =>
      registryWithRollbackError.activateScope({
        capability_ids: ["cap_a", "cap_b", "cap_fail"],
        available_runtime_capabilities: [],
      }),
    (err: unknown) => {
      assert.ok(err instanceof AggregateError);
      assert.equal(err.errors.length, 2);
      assert.match(String(err.errors[0]), /activation_boom/);
      assert.match(String(err.errors[1]), /rollback_boom/);
      return true;
    },
  );
  assert.deepEqual(rollbackEvents, [
    "activate:a",
    "activate:b",
    "activate:fail",
    "dispose:b:throw",
    "dispose:a",
  ]);
});

test("dispose attempts all LIFO cleanups, shares failure across concurrent calls, and keeps disposed()=false on error", async () => {
  const events: string[] = [];
  let releaseB!: () => void;
  const waitB = new Promise<void>((resolve) => {
    releaseB = resolve;
  });

  const capA: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_a",
    inject: { runtime_capabilities: [], scientific_operators: [], context_phases: [] },
    operations: [
      {
        opcode: "test.dispose.cap_a",
        side_effect: "read_only",
        summary: "Cap A",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:a");
      return async () => {
        events.push("dispose:a");
      };
    },
  };
  const capB: DomainCapabilityDefinition = {
    ...ISSUE_FIX_DOMAIN_CAPABILITY,
    capability_id: "cap_b",
    inject: { runtime_capabilities: [], scientific_operators: [], context_phases: [] },
    operations: [
      {
        opcode: "test.dispose.cap_b",
        side_effect: "read_only",
        summary: "Cap B",
        handler: () => ({ ok: true }),
      },
    ],
    on_activate_scope: () => {
      events.push("activate:b");
      return async () => {
        events.push("dispose:b:start");
        await waitB;
        events.push("dispose:b:fail");
        throw new Error("dispose_b_boom");
      };
    },
  };

  const registry = createDomainCapabilityRegistry([capA, capB]);
  const scope = registry.activateScope({ available_runtime_capabilities: [] });
  assert.equal(scope.disposed(), false);

  const p1 = scope.dispose();
  const p2 = scope.dispose();
  releaseB();

  const [r1, r2] = await Promise.allSettled([p1, p2]);
  assert.equal(r1.status, "rejected");
  assert.equal(r2.status, "rejected");
  assert.match(String(r1.reason), /dispose_b_boom/);
  assert.strictEqual(r1.reason, r2.reason);
  assert.equal(scope.disposed(), false);
  // cap_a was still cleaned up even though cap_b failed, and neither cleanup ran twice
  assert.deepEqual(events, [
    "activate:a",
    "activate:b",
    "dispose:b:start",
    "dispose:b:fail",
    "dispose:a",
  ]);

  // Repeated call after failed dispose preserves failure without re-running cleanups
  await assert.rejects(() => scope.dispose(), /dispose_b_boom/);
  assert.equal(scope.disposed(), false);
  assert.deepEqual(events, [
    "activate:a",
    "activate:b",
    "dispose:b:start",
    "dispose:b:fail",
    "dispose:a",
  ]);

  // Multiple teardown errors are preserved in AggregateError
  const multiEvents: string[] = [];
  const capAFail: DomainCapabilityDefinition = {
    ...capA,
    on_activate_scope: () => () => {
      multiEvents.push("dispose:a:fail");
      throw new Error("dispose_a_boom");
    },
  };
  const capBFail: DomainCapabilityDefinition = {
    ...capB,
    on_activate_scope: () => () => {
      multiEvents.push("dispose:b:fail");
      throw new Error("dispose_b_boom_2");
    },
  };
  const multiScope = createDomainCapabilityRegistry([capAFail, capBFail]).activateScope({
    available_runtime_capabilities: [],
  });
  await assert.rejects(
    () => multiScope.dispose(),
    (err: unknown) => {
      assert.ok(err instanceof AggregateError);
      assert.equal(err.errors.length, 2);
      assert.match(String(err.errors[0]), /dispose_b_boom_2/);
      assert.match(String(err.errors[1]), /dispose_a_boom/);
      return true;
    },
  );
  assert.equal(multiScope.disposed(), false);
  assert.deepEqual(multiEvents, ["dispose:b:fail", "dispose:a:fail"]);
});

test("ordinary cold-path reads preserve lazy-loading boundaries without importing unrelated built-ins", () => {
  const repoRoot = fileURLToPath(new URL("../..", import.meta.url));
  const probeScript = `
    import module from "node:module";
    const loaded = new Set();
    module.registerHooks({
      load(url, context, nextLoad) {
        if (url.includes("/loopx/control_plane/")) {
          loaded.add(url.split("/loopx/control_plane/")[1]);
        }
        return nextLoad(url, context);
      },
    });
    const mode = process.argv[1];
    const { createEffectRuntimeHandlers, dispatchEffectRuntimeMethod } = await import(
      "./loopx/control_plane/effect_runtime_handlers.ts"
    );
    const handlers = createEffectRuntimeHandlers({
      fingerprint: "cold-path-probe",
      requestShutdown: () => undefined,
    });
    const initLoaded = [...loaded].sort();
    loaded.clear();
    if (mode === "before_plan_disabled") {
      await dispatchEffectRuntimeMethod(handlers, "capability_hook.agent_context.project", {
        phase: "before_plan",
        scope: { goal_id: "goal_cold", agent_id: "architect" },
        capability_improvement: { mode: "off" },
      });
    } else if (mode === "pr_review_configuration") {
      await dispatchEffectRuntimeMethod(handlers, "capabilities.pr_review.configuration", {
        action: "resolve",
        registered_agents: ["antigravity"],
      });
    } else if (mode === "domain_capability_catalog") {
      await dispatchEffectRuntimeMethod(handlers, "domain_capability.catalog", {});
    }
    console.log(JSON.stringify({ initLoaded, callLoaded: [...loaded].sort() }));
  `;

  const runProbe = (mode: string): { initLoaded: string[]; callLoaded: string[] } => {
    const stdout = execFileSync(
      process.execPath,
      ["--input-type=module", "-e", probeScript, mode],
      { cwd: repoRoot, encoding: "utf8" },
    );
    return JSON.parse(stdout) as { initLoaded: string[]; callLoaded: string[] };
  };

  const unrelatedBuiltins = [
    "domain_pack/builtin_capabilities.ts",
    "capabilities/issue_fix_monitor_reconciliation.ts",
    "capabilities/periodic_report_progress.ts",
    "capabilities/counterfactual_continuation.ts",
    "capabilities/material_wave_ranking.ts",
    "capabilities/checkpoint_ratchet.ts",
  ];

  // 1. Handler init + disabled before_plan context read
  const beforePlan = runProbe("before_plan_disabled");
  assert.equal(beforePlan.initLoaded.includes("domain_pack/capability_contract.ts"), false);
  assert.equal(beforePlan.initLoaded.includes("domain_pack/manifest.ts"), false);
  assert.equal(beforePlan.initLoaded.includes("domain_pack/builtin_capabilities.ts"), false);
  for (const mod of [...unrelatedBuiltins, "capabilities/pr_review_order.ts"]) {
    assert.equal(
      beforePlan.callLoaded.includes(mod),
      false,
      `before_plan disabled read should not load ${mod}`,
    );
  }

  // 2. First PR review configuration read loads only pr_review_order.ts, zero unrelated built-ins
  const prReview = runProbe("pr_review_configuration");
  assert.equal(prReview.callLoaded.includes("capabilities/pr_review_order.ts"), true);
  for (const mod of unrelatedBuiltins) {
    assert.equal(
      prReview.callLoaded.includes(mod),
      false,
      `capabilities.pr_review.configuration should not load ${mod}`,
    );
  }

  // 3. domain_capability.catalog loads registry metadata without eagerly importing capability engines
  const catalog = runProbe("domain_capability_catalog");
  assert.equal(catalog.callLoaded.includes("domain_pack/builtin_capabilities.ts"), true);
  for (const mod of [
    "capabilities/issue_fix_monitor_reconciliation.ts",
    "capabilities/periodic_report_progress.ts",
    "capabilities/counterfactual_continuation.ts",
    "capabilities/material_wave_ranking.ts",
    "capabilities/pr_review_order.ts",
    "capabilities/checkpoint_ratchet.ts",
  ]) {
    assert.equal(
      catalog.callLoaded.includes(mod),
      false,
      `domain_capability.catalog should not eagerly load ${mod}`,
    );
  }
});

test("rejects operation side-effect escalation, undeclared scientific operator opcodes, and non-scalar frontstage metrics", async () => {
  assert.throws(
    () =>
      createDomainCapabilityRegistry([
        {
          ...ISSUE_FIX_DOMAIN_CAPABILITY,
          capability_id: "escalating_op_cap",
          autonomy_ceiling: "suggest_only",
          side_effect: "read_only",
          operations: [
            {
              opcode: "test.escalate.write",
              side_effect: "workspace_write",
              summary: "Exceeds read_only ceiling",
              handler: () => ({ ok: true }),
            },
          ],
        },
      ]),
    /exceeds capability ceiling/i,
  );

  assert.throws(
    () =>
      createDomainCapabilityRegistry([
        {
          ...ISSUE_FIX_DOMAIN_CAPABILITY,
          capability_id: "dangling_sci_op_cap",
          scientific_operators: [
            {
              operator_id: "checkpoint_ratchet",
              opcode: "test.undeclared.opcode",
              output_schema_version: "test_v0",
              summary: "Points to an undeclared opcode",
            },
          ],
        },
      ]),
    /references undeclared opcode/i,
  );

  const badFrontstageRegistry = createDomainCapabilityRegistry([
    {
      ...ISSUE_FIX_DOMAIN_CAPABILITY,
      capability_id: "bad_frontstage_metrics_cap",
      operations: [
        {
          opcode: "test.bad_frontstage.noop",
          side_effect: "read_only",
          summary: "Noop",
          handler: () => ({ ok: true }),
        },
      ],
      project_frontstage: () => ({
        status_label: "active",
        headline: "Non-scalar metric should fail closed",
        metrics: { nested: { secret: "nope" } as unknown as string },
        highlights: ["one"],
      }),
    },
  ]);
  await assert.rejects(
    () => badFrontstageRegistry.projectFrontstage("bad_frontstage_metrics_cap", {}),
    /must be a scalar/i,
  );
});

test("issue_fix preserves the bucket action from creation through completion and reopening", async () => {
  const {planIssueFixMonitorReconciliation: plan} = await import(
    "../../loopx/control_plane/capabilities/issue_fix_monitor_reconciliation.ts"
  );
  const target_key = "github-pr-state-example--repo-checks-pending";
  const action_kind = "issue_fix_pr_state_checks_pending_monitor";
  const request = {
    schema_version: "loopx_issue_fix_monitor_plan_request_v0",
    generated_at: "2030-01-01T01:00:00Z", cadence: "30m",
    ledger_rows: [{grouped_monitor_projection: {
      materialize_nonempty_bucket_monitor: true, target_key, action_kind,
      member_key: "example/repo#1", state_bucket: "checks_pending", repository: "example/repo",
    }}],
    todos: [],
  };
  const todo = {target_key, action_kind, role: "agent", task_class: "continuous_monitor",
    todo_id: "todo_monitor", status: "open"};
  const propose = BUILTIN_DOMAIN_CAPABILITY_REGISTRY.proposeTransitions.bind(
    BUILTIN_DOMAIN_CAPABILITY_REGISTRY, "issue_fix",
  );
  const [created] = (await propose(request)).proposals;
  assert.equal(created.proposal_kind, "continuous_monitor");
  assert.equal(created.action_kind, action_kind);
  const current = {...todo, result_hash: created.result_hash, cadence: request.cadence,
    next_due_at: "2030-01-01T01:30:00Z"};
  for (const [operation, input] of Object.entries({
    observe: {...request, todos: [todo]},
    unchanged: {...request, todos: [current]},
    complete: {...request, todos: [current], ledger_rows: []},
    reactivate: {...request, todos: [{...current, status: "done", completed_at: "2030-01-01T00:00:00Z"}]},
  })) {
    for (const observation of [input, plan(input)]) {
      const batch = await propose(observation);
      assert.equal(batch.grants_execution_authority, false);
      const [proposal] = batch.proposals;
      assert.equal(proposal.proposal_kind, "continuous_monitor");
      assert.equal(proposal.monitor_operation, operation);
      assert.equal(proposal.target_key, target_key);
      assert.equal(proposal.action_kind, action_kind);
    }
  }
  await assert.rejects(propose({
    schema_version: "loopx_issue_fix_monitor_plan_result_v0",
    steps: [{operation: "unchanged", target_key, todo_id: todo.todo_id}],
  }), /action_kind/);
});
