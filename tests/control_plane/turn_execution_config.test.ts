import assert from "node:assert/strict";
import test from "node:test";

import {
  TURN_EXECUTION_CONFIG_SCHEMA,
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
