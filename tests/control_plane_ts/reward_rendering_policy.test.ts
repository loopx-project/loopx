import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  buildActiveStateEntry,
  buildRewardCoordination,
  compactReward,
  compactScopeValue,
  describeActiveStateEffect,
  describeRunOverlayEffect,
  evaluateRewardRenderingPolicy,
  insertProgressLedgerEntry,
  renderRewardMarkdown,
  REWARD_RENDERING_POLICY_REQUEST_SCHEMA,
  REWARD_RENDERING_POLICY_RESULT_SCHEMA,
  updateFrontmatterTimestamp,
} from "../../loopx/control_plane/runtime/reward_rendering_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

test("compactReward validates reward/lesson values, deduplicates lists, and caps lengths", () => {
  const compacted = compactReward({
    recorded_at: "2026-10-01T00:00:00Z",
    decision: "continue",
    reward: "positive",
    reason_summary: "Targeted verification succeeded",
    follow_up: "Keep narrow tests",
    structured_scope_fields: ["todo_id", "capability_ids"],
    lesson: {
      kind: "route",
      summary: "Prefer focused verification",
      avoid: ["a", "a", "b", "c", "d", "e", "f"],
      prefer: "narrow checks",
      todo_id: " todo_1 ",
      capability_ids: ["cap1", "cap1", "cap2"],
    },
  });

  assert.equal(compacted.reward, "positive");
  assert.equal(compacted.follow_up, "Keep narrow tests");
  const lesson = compacted.lesson as Record<string, unknown>;
  assert.equal(lesson.schema_version, "human_reward_lesson_v0");
  assert.deepEqual(lesson.avoid, ["a", "b", "c", "d", "e"]);
  assert.deepEqual(lesson.prefer, ["narrow checks"]);
  assert.equal(lesson.todo_id, "todo_1");
  assert.deepEqual(lesson.capability_ids, ["cap1", "cap2"]);

  assert.throws(
    () =>
      compactReward({
        decision: "continue",
        reward: "invalid",
        reason_summary: "bad",
      }),
    /reward must be one of/,
  );
});

test("frontmatter update, Progress Ledger insertion, coordination, and Markdown rendering match Python formatting", () => {
  const initial = "---\nstatus: active\nupdated_at: 2026-01-01\n---\n\n# Goal\n\n## Progress Ledger\n\n- existing\n";
  const updated = updateFrontmatterTimestamp(initial, "2026-10-01T00:00:00+00:00");
  assert.match(updated, /updated_at: 2026-10-01T00:00:00\+00:00/);

  const coordination = buildRewardCoordination({
    goal_id: "g-1",
    selected_run: { generated_at: "2026-10-01T00:00:00Z" },
    reward: {
      reward: "positive",
      decision: "continue",
      reason_summary: "Clean pass",
      lesson: { kind: "route", summary: "Use targeted route" },
    },
    dry_run: false,
  });
  assert.match(String(coordination.active_state_summary), /已记录目标 `g-1`/);
  assert.equal(
    (coordination.project_agent_visibility as Record<string, unknown>).lesson_role,
    "route_warning_only_not_write_control",
  );

  const entry = buildActiveStateEntry({
    reward: { recorded_at: "2026-10-01T00:00:00Z" },
    active_state_summary: String(coordination.active_state_summary),
    project_agent_visibility: coordination.project_agent_visibility,
  });
  const firstInsert = insertProgressLedgerEntry(initial, entry, "2026-10-01T00:00:00Z");
  assert.equal(firstInsert.inserted, true);
  assert.match(firstInsert.text, /## Progress Ledger\n\n- 2026-10-01T00:00:00Z:/);

  const secondInsert = insertProgressLedgerEntry(
    firstInsert.text,
    entry,
    "2026-10-01T00:00:00Z",
  );
  assert.equal(secondInsert.inserted, false);

  assert.match(
    describeActiveStateEffect({ requested: true, written: true, state_file: "ACTIVE.md" }, false),
    /已把摘要写入 `ACTIVE\.md`/,
  );
  assert.match(
    describeRunOverlayEffect(true, false, "index.jsonl"),
    /已追加 human_reward overlay 到 `index\.jsonl`/,
  );

  const markdown = renderRewardMarkdown({
    ok: true,
    goal_id: "g-1",
    index_path: "index.jsonl",
    appended: true,
    dry_run: false,
    selected_run: {
      generated_at: "2026-10-01T00:00:00Z",
      classification: "c1",
      json_exists: true,
      markdown_exists: false,
    },
    human_reward: {
      recorded_at: "2026-10-01T00:00:00Z",
      actor_kind: "owner",
      decision: "continue",
      reward: "positive",
      reason_summary: "Clean pass",
    },
    active_state_update: {
      requested: true,
      state_file: "ACTIVE.md",
      would_write: true,
      written: true,
      already_present: false,
    },
    project_agent_visibility: coordination.project_agent_visibility,
  });
  assert.match(markdown, /- ok: `True`/);
  assert.match(markdown, /- artifacts: `True\/False`/);
  assert.match(markdown, /- dry_run: `False`/);
});

test("runtime.reward_rendering.project handler dispatches and fails closed", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.reward_rendering.project",
    {
      schema_version: REWARD_RENDERING_POLICY_REQUEST_SCHEMA,
      operation: "describe_run_overlay_effect",
      appended: false,
      dry_run: true,
      index_path: "runs/index.jsonl",
    },
  )) as Record<string, unknown>;
  assert.equal(response.schema_version, REWARD_RENDERING_POLICY_RESULT_SCHEMA);
  assert.equal(response.description, "预览：不会写 `runs/index.jsonl`");

  assert.deepEqual(
    compactScopeValue(["a", "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"]),
    ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"],
  );
  const scopeResp = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.reward_rendering.project",
    {
      schema_version: REWARD_RENDERING_POLICY_REQUEST_SCHEMA,
      operation: "compact_reward_lesson_scope_value",
      value: { lane: " reward ", empty: "" },
    },
  )) as Record<string, unknown>;
  assert.deepEqual(scopeResp.value, { lane: "reward" });

  assert.throws(
    () =>
      evaluateRewardRenderingPolicy({
        schema_version: "wrong_v0",
        operation: "render_reward_markdown",
        payload: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateRewardRenderingPolicy({
        schema_version: REWARD_RENDERING_POLICY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    /unsupported reward rendering operation/,
  );
});
