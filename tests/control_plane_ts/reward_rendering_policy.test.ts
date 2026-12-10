import test from "node:test";
import assert from "node:assert/strict";

import {
  buildActiveStateEntry,
  buildRewardCoordination,
  compactRewardLesson,
  describeActiveStateEffect,
  describeRunOverlayEffect,
  insertProgressLedgerEntry,
  publicSafeTextGuidance,
  renderRewardMarkdown,
  updateFrontmatterTimestamp,
} from "../../loopx/control_plane/runtime/reward_rendering_policy.ts";

test("publicSafeTextGuidance routes by normalized label", () => {
  assert.match(publicSafeTextGuidance({ label: "recommended-action" }), /validate_local_control_text/);
  assert.match(publicSafeTextGuidance({ label: "todo_summary" }), /todo alias/);
  assert.match(publicSafeTextGuidance({ label: "evidence_ref" }), /evidence pointer/);
  assert.match(publicSafeTextGuidance({ label: "reason_summary" }), /public-safe summary/);
});

test("compactRewardLesson validates kind, summary, iterables, and preserves validation ordering", () => {
  const kinds = ["benchmark_protocol", "operating_rule", "priority", "route", "safety_boundary"];
  const scopeFields = ["todo_id", "target_scopes", "decision_scope"];

  const badKind = compactRewardLesson({
    lesson: { kind: "unknown", summary: "x" },
    lesson_kinds: kinds,
    structured_scope_fields: scopeFields,
  });
  assert.equal(badKind.payload, null);
  assert.equal(badKind.steps[0]?.kind, "error");
  assert.match(badKind.steps[0]?.message ?? "", /lesson kind must be one of/);

  const badAvoidAfterSummary = compactRewardLesson({
    lesson: { kind: "route", summary: "Keep summary first", avoid: { __invalid_iterable__: true } },
    lesson_kinds: kinds,
    structured_scope_fields: scopeFields,
  });
  assert.equal(badAvoidAfterSummary.payload, null);
  assert.deepEqual(
    badAvoidAfterSummary.steps.map((step) => step.kind),
    ["validate", "error"],
  );
  assert.equal(badAvoidAfterSummary.steps[0]?.label, "lesson summary");
  assert.match(badAvoidAfterSummary.steps[1]?.message ?? "", /lesson avoid must be iterable/);

  const valid = compactRewardLesson({
    lesson: {
      kind: "route",
      summary: "Prefer narrow verification.",
      avoid: "unscoped retries",
      prefer: ["exact selector", "exact selector", " "],
      todo_id: "todo_123",
      target_scopes: ["s1", "s1", "s2"],
      decision_scope: { lane: "reward", empty: "" },
    },
    lesson_kinds: kinds,
    structured_scope_fields: scopeFields,
  });
  assert.deepEqual(valid.payload, {
    schema_version: "human_reward_lesson_v0",
    kind: "route",
    summary: "Prefer narrow verification.",
    avoid: ["unscoped retries"],
    prefer: ["exact selector"],
    todo_id: "todo_123",
    target_scopes: ["s1", "s2"],
    decision_scope: { lane: "reward" },
  });
  assert.equal(valid.steps.every((step) => step.kind === "validate"), true);
});

test("coordination, frontmatter, progress ledger, and markdown rendering match Python parity", () => {
  const coordination = buildRewardCoordination({
    goal_id: "g-1",
    selected_run: { generated_at: "2026-10-02T00:00:00Z" },
    reward: {
      reward: "positive",
      decision: "continue",
      reason_summary: "Looks good",
      follow_up: "Keep going",
      lesson: { kind: "route", summary: "Narrow first" },
    },
    dry_run: true,
  });
  assert.match(coordination.active_state_summary, /dry-run：将记录目标 `g-1`/);
  assert.match(coordination.active_state_summary, /lesson\[route\]: Narrow first/);
  assert.equal(
    coordination.project_agent_visibility.lesson_role,
    "route_warning_only_not_write_control",
  );

  const entry = buildActiveStateEntry({
    reward: { recorded_at: "2026-10-02T00:05:00Z" },
    active_state_summary: coordination.active_state_summary,
    project_agent_visibility: coordination.project_agent_visibility,
    fallback_recorded_at: "fallback",
  });
  assert.match(entry, /^- 2026-10-02T00:05:00Z:/);
  assert.match(entry, /project_agent_visibility: `loopx history --goal-id g-1 --limit 3`/);

  const updatedFm = updateFrontmatterTimestamp({
    text: "---\ntitle: demo\nupdated_at: old\n---\n\n# Body\n",
    updated_at: "2026-10-02T01:00:00Z",
  });
  assert.match(updatedFm, /updated_at: 2026-10-02T01:00:00Z/);

  const inserted = insertProgressLedgerEntry({
    text: "---\ntitle: demo\n---\n\n## Progress Ledger\n\n- existing\n",
    entry: "- new entry",
    updated_at: "2026-10-02T01:00:00Z",
  });
  assert.equal(inserted.inserted, true);
  assert.match(inserted.text, /updated_at: 2026-10-02T01:00:00Z/);
  assert.match(inserted.text, /## Progress Ledger\n\n- new entry\n\n- existing\n/);

  const deduped = insertProgressLedgerEntry({
    text: inserted.text,
    entry: "- new entry",
    updated_at: "2026-10-02T02:00:00Z",
  });
  assert.equal(deduped.inserted, false);

  assert.match(describeActiveStateEffect({ state_update: {}, dry_run: false }), /未请求/);
  assert.match(
    describeRunOverlayEffect({ appended: true, dry_run: false, index_path: "index.jsonl" }),
    /已追加 human_reward overlay 到 `index.jsonl`/,
  );

  const markdown = renderRewardMarkdown({
    payload: {
      ok: true,
      goal_id: "g-1",
      index_path: "goals/g-1/runs/index.jsonl",
      appended: false,
      dry_run: true,
      selected_run: { generated_at: "2026-10-02T00:00:00Z", classification: "c2" },
      human_reward: {
        recorded_at: "2026-10-02T00:05:00Z",
        actor_kind: "owner",
        decision: "continue",
        reward: "positive",
        reason_summary: "Looks good",
        lesson: { kind: "route", summary: "Narrow first", prefer: ["exact selector"] },
      },
      active_state_summary: coordination.active_state_summary,
      project_agent_visibility: coordination.project_agent_visibility,
    },
  });
  assert.match(markdown, /- ok: `True`/);
  assert.match(markdown, /- artifacts: `None\/None`/);
  assert.match(markdown, /- lesson_kind: `route`/);
  assert.match(markdown, /- lesson_prefer: exact selector/);
});
