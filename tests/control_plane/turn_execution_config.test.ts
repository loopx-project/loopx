import assert from "node:assert/strict";
import test from "node:test";

import {
  EFFECTIVE_LAUNCH_CONFIG_SCHEMA,
  TURN_EXECUTION_CONFIG_SCHEMA,
  projectEffectiveLaunchConfiguration,
  projectResearchModeContextSlot,
  resolveTurnExecutionConfig,
} from "../../loopx/control_plane/turn_driver/turn_execution_config.ts";

test("resolveTurnExecutionConfig defaults strictly off with zero active capabilities", () => {
  const res = resolveTurnExecutionConfig({});
  assert.equal(res.schema_version, TURN_EXECUTION_CONFIG_SCHEMA);
  assert.equal(res.active, false);
  assert.equal(res.fold_mode, "off");
  assert.equal(res.fold_source, "default");
  assert.equal(res.semantic_unit_fold, null);
  assert.equal(res.research_mode_enabled, false);
  assert.equal(res.research_mode_source, "default");
  assert.equal(res.research_mode, null);
});

test("resolveTurnExecutionConfig merges Goal policy and lets CLI explicitly override on or off", () => {
  const goalPolicy = {
    turn_execution: {
      fold_mode: "high_watermark",
      semantic_unit_fold: {
        high_watermark_ratio: 0.7,
        min_net_savings_tokens: 256,
      },
      research_mode: {
        enabled: true,
        node_id: "node:research_main",
        profiles_path: "/private/abs/profiles.json",
        eval_cmd: ["python3", "scripts/eval.py", "--secret-arg"],
        eval_timeout_seconds: 45,
        min_stall_steps: 3,
      },
    },
  };

  const inherited = resolveTurnExecutionConfig({goal_policy: goalPolicy});
  assert.equal(inherited.active, true);
  assert.equal(inherited.fold_mode, "high_watermark");
  assert.equal(inherited.fold_source, "goal_policy");
  assert.equal((inherited.semantic_unit_fold as Record<string, unknown>).high_watermark_ratio, 0.7);
  assert.equal((inherited.semantic_unit_fold as Record<string, unknown>).min_net_savings_tokens, 256);
  assert.equal(inherited.research_mode_enabled, true);
  assert.equal(inherited.research_mode_source, "goal_policy");

  // Public-safe projection must never leak raw local paths or eval argv text.
  const proj = inherited.projection as Record<string, Record<string, unknown>>;
  assert.equal(proj.research_mode.has_profiles_path, true);
  assert.equal(proj.research_mode.has_eval_cmd, true);
  assert.equal(proj.research_mode.eval_cmd_argc, 3);
  assert.equal(JSON.stringify(proj).includes("/private/abs/profiles.json"), false);
  assert.equal(JSON.stringify(proj).includes("--secret-arg"), false);

  // Explicit CLI off overrides Goal policy.
  const overriddenOff = resolveTurnExecutionConfig({
    goal_policy: goalPolicy,
    cli_fold_mode: "off",
    cli_research_mode: false,
  });
  assert.equal(overriddenOff.active, false);
  assert.equal(overriddenOff.fold_mode, "off");
  assert.equal(overriddenOff.fold_source, "cli");
  assert.equal(overriddenOff.research_mode_enabled, false);
  assert.equal(overriddenOff.research_mode_source, "cli");
});

const VALID_PROFILE = {
  metric: "score",
  unit: "points",
  higher_is_better: true,
  comparison_scope: "scope:demo_val",
  input_revision: "rev:v1",
  evaluation_ref: "eval:probe_v1",
};

test("resolveTurnExecutionConfig fails closed on invalid fold_mode, empty eval_cmd, or missing profile", () => {
  assert.throws(
    () => resolveTurnExecutionConfig({cli_fold_mode: "always_on"}),
    /fold_mode must be one of off, high_watermark/,
  );
  assert.throws(
    () => resolveTurnExecutionConfig({cli_research_mode: true}),
    /requires either profiles_path or an inline authoritative metric profile/,
  );
  assert.throws(
    () =>
      resolveTurnExecutionConfig({
        cli_research_mode_json: {
          enabled: true,
          authoritative: VALID_PROFILE,
          eval_cmd: [],
        },
      }),
    /eval_cmd must be a non-empty argv array/,
  );
  assert.throws(
    () =>
      resolveTurnExecutionConfig({
        cli_research_mode_json: {
          enabled: true,
          authoritative: VALID_PROFILE,
          settle_trigger: "every_tool_call",
        },
      }),
    /settle_trigger must be one of/,
  );
});

test("projectResearchModeContextSlot bounds prompt markdown and caps dead_end_ledger at 12", () => {
  const longMarkdown = `# Counterfactual Fork\n${"x".repeat(5000)}`;
  const entries = Array.from({length: 20}, (_, idx) => ({
    checkpoint_id: `cp:${idx}`,
    todo_id: `todo_${idx}`,
    trigger: "verification_gate_failed",
    verification_passed: false,
    candidate_authoritative_value: null,
    restored_authoritative_value: 80.5,
    mechanism_family: `fam_${idx}`,
  }));

  const projected = projectResearchModeContextSlot({
    pending_fork: {
      status: "staged_for_next_turn",
      node_id: "node:checkpoint_ratchet",
      source_turn_key: "turn_abc",
      checkpoint_id: "cp:todo_2:abcd",
      ratchet_trigger: "verification_gate_failed",
      ratchet_disposition: "restore_incumbent_and_fork_session",
      workspace_restored: true,
      restored_tree_oid: "a".repeat(40),
      counterfactual_fork_brief: {
        anchor_checkpoint_id: "cp:todo_1:0000",
        anchor_authoritative_value: 80.5,
        dead_end_count: 20,
        prompt_markdown: longMarkdown,
      },
      dead_end_ledger_entries: entries,
    },
  });

  assert.equal(projected.active, true);
  const slot = projected.slot as Record<string, unknown>;
  assert.equal((slot.dead_end_ledger as unknown[]).length, 12);
  assert.equal((slot.prompt_markdown as string).length <= 3200, true);
  assert.equal((slot.prompt_markdown as string).endsWith("...[bounded H2 brief]"), true);
});

test("long-horizon fold policy survives CLI overrides and preserves explicit off", () => {
  const goal_policy = {turn_execution: {workload_class: "long_horizon", fold_mode: "high_watermark"}};
  const resolve = (cli_semantic_unit_fold: Record<string, unknown>, policy: object = goal_policy) =>
    resolveTurnExecutionConfig({goal_policy: policy, cli_semantic_unit_fold}).semantic_unit_fold as
      Record<string, unknown> | null;
  const early = {min_net_savings_tokens: 1, cold_prefill_amortization_tokens: 0};
  assert.equal(resolve({...early, enabled: false}), null);
  assert.equal(resolve({mode: "off", ...early}), null);
  assert.throws(() => resolve({...early, workload_class: "routine_smoke"}), /min_net_savings_tokens/);
  assert.throws(() => resolve({...early, debug_allow_early_fold: "true"}), /debug_allow_early_fold/);
  assert.throws(() => resolve({cold_prefill_amortization_tokens: 0}), /cold_prefill_amortization_tokens/);
  assert.equal(resolve({...early, debug_allow_early_fold: true})?.min_net_savings_tokens, 1);
  assert.equal(resolve({min_net_savings_tokens: 4096})?.min_net_savings_tokens, 4096);
  assert.equal(resolve({min_net_savings_tokens: 8192})?.min_net_savings_tokens, 8192);
  const inherited = {semantic_unit_fold: {enabled: true, workload_class: "long_horizon"}};
  assert.equal(resolve({workload_class: "routine_smoke"}, inherited)?.min_net_savings_tokens, 4096);
  assert.equal(resolve({enabled: true, ...early}, {})?.cold_prefill_amortization_tokens, 0);
});

test("epoch resets inherit the long budget independently of activation and Todo debug settings", () => {
  const goal_policy = {turn_execution: {workload_class: "long_horizon"}};
  const epoch = {enabled: true, workload_class: "routine_smoke"};
  const resolved = resolveTurnExecutionConfig({goal_policy, epoch_prefetch: epoch});
  assert.deepEqual(resolved.epoch_prefetch, {...epoch, workload_class: "long_horizon"});
  assert.equal(epoch.workload_class, "routine_smoke");
  assert.equal(resolved.semantic_unit_fold, null);
  assert.equal(resolved.active, false);
  assert.deepEqual(resolved.projection, resolveTurnExecutionConfig({}).projection);
  assert.equal(resolveTurnExecutionConfig({goal_policy}).epoch_prefetch, undefined);
  const early = {...epoch, min_net_savings_tokens: 4095};
  const disabled = {...early, enabled: false};
  assert.deepEqual(resolveTurnExecutionConfig({goal_policy, epoch_prefetch: disabled}).epoch_prefetch, disabled);
  assert.deepEqual(resolveTurnExecutionConfig({epoch_prefetch: early}).epoch_prefetch, early);

  const cli_semantic_unit_fold = {enabled: true, workload_class: "long_horizon", debug_allow_early_fold: true};
  const resolve = (epoch_prefetch: Record<string, unknown>) =>
    resolveTurnExecutionConfig({cli_semantic_unit_fold, epoch_prefetch});
  assert.throws(() => resolve(early), /min_net_savings_tokens/);
  assert.throws(() => resolve({...epoch, cold_prefill_amortization_tokens: 0}), /cold_prefill_amortization_tokens/);
  assert.throws(() => resolve({...early, debug_allow_early_fold: "true"}), /debug_allow_early_fold/);
  const debug = {...early, debug_allow_early_fold: true};
  assert.deepEqual(resolve(debug).epoch_prefetch, {...debug, workload_class: "long_horizon"});
});

test("managed Goal continuation protects active folds and epochs without opting either in", () => {
  const managed = {managed_goal_continuation: true};
  const ordinary = {enabled: true, workload_class: "routine_smoke"};
  assert.deepEqual(resolveTurnExecutionConfig(managed), resolveTurnExecutionConfig({}));
  const off = resolveTurnExecutionConfig({
    ...managed, cli_fold_mode: "off", goal_policy: {semantic_unit_fold: {...ordinary, min_net_savings_tokens: 1}},
  });
  assert.equal(off.semantic_unit_fold, null);
  const result = resolveTurnExecutionConfig({...managed, cli_semantic_unit_fold: ordinary});
  const fold = result.semantic_unit_fold as Record<string, unknown>;
  assert.equal(fold.min_net_savings_tokens, 4096);
  assert.equal(result.epoch_prefetch, undefined);
  const epoch = resolveTurnExecutionConfig({...managed, epoch_prefetch: ordinary});
  assert.deepEqual(epoch.epoch_prefetch, {...ordinary, workload_class: "long_horizon"});
  assert.equal(epoch.semantic_unit_fold, null);
  const early = {...ordinary, cold_prefill_amortization_tokens: 0};
  assert.throws(() => resolveTurnExecutionConfig({...managed, epoch_prefetch: early}), /cold_prefill_amortization_tokens/);
  const debug = {...early, debug_allow_early_fold: true};
  assert.deepEqual(resolveTurnExecutionConfig({...managed, epoch_prefetch: debug}).epoch_prefetch,
    {...debug, workload_class: "long_horizon"});
});

test("projectEffectiveLaunchConfiguration binds startup fingerprint, Fold tier vs KeepRaw, and Git vs non-Git isolation", () => {
  const fp = "a1b2c3d4".repeat(8);
  const folded = projectEffectiveLaunchConfiguration({
    role_launch_fingerprint: fp,
    host_capabilities: {
      host_id: "codex-cli",
      integration_tier: "orchestrated_app",
      supported_capabilities: ["fold_and_prefetch", "session_fork"],
    },
    turn_execution_config: {
      fold: { enabled: true, mode: "high_watermark", source: "goal_policy", high_watermark_ratio: 0.8, high_watermark_tokens: null },
    },
    workspace_is_git_repo: true,
  });
  assert.equal(folded.schema_version, EFFECTIVE_LAUNCH_CONFIG_SCHEMA);
  assert.equal(folded.startup_fingerprint, fp);
  assert.equal(folded.startup_fingerprint_short, fp.slice(0, 12));
  assert.deepEqual(folded.fold, {
    configured_mode: "high_watermark",
    effective_mode: "high_watermark",
    source: "goal_policy",
    host_id: "codex-cli",
    host_tier: "orchestrated_app",
    host_supports_fold: true,
    keep_raw_fallback: false,
    fallback_reason: null,
    high_watermark_ratio: 0.8,
    high_watermark_tokens: null,
  });
  assert.deepEqual(folded.workspace_isolation, {
    mode: "git_worktree",
    rollback_safe: true,
    non_git_degraded: false,
  });

  const unsupported = projectEffectiveLaunchConfiguration({
    role_launch_fingerprint: fp,
    host_capabilities: {
      host_id: "generic-cli",
      integration_tier: "boundary_cli",
      supported_capabilities: [],
    },
    turn_execution_config: { fold: { enabled: true, mode: "high_watermark", source: "cli" } },
    workspace_is_git_repo: false,
  });
  assert.equal((unsupported.fold as Record<string, unknown>).effective_mode, "keep_raw");
  assert.equal((unsupported.fold as Record<string, unknown>).keep_raw_fallback, true);
  assert.equal((unsupported.fold as Record<string, unknown>).fallback_reason, "host_unsupported");
  assert.deepEqual(unsupported.workspace_isolation, {
    mode: "non_git_degraded",
    rollback_safe: false,
    non_git_degraded: true,
  });

  const disabled = projectEffectiveLaunchConfiguration({
    role_launch_fingerprint: null,
    host_capabilities: { host_id: "codex-cli", integration_tier: "boundary_cli", supported_capabilities: ["fold_and_prefetch"] },
    turn_execution_config: { fold: { enabled: false, mode: "off", source: "default" } },
    workspace_is_git_repo: true,
  });
  assert.equal(disabled.startup_fingerprint, null);
  assert.equal(disabled.startup_fingerprint_short, null);
  assert.equal((disabled.fold as Record<string, unknown>).fallback_reason, "fold_disabled");

  assert.throws(() => projectEffectiveLaunchConfiguration({ role_launch_fingerprint: "short", workspace_is_git_repo: true }));
  assert.throws(() => projectEffectiveLaunchConfiguration({ role_launch_fingerprint: fp, workspace_is_git_repo: "yes" as unknown as boolean }));
});
