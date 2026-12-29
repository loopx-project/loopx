import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
  CROSS_RUNTIME_IMPL_REVIEW_RESULT_SCHEMA,
  evaluateCrossRuntimeImplReviewPolicy,
} from "../../loopx/control_plane/handoff/cross_runtime_impl_review_policy.ts";

test("build_packet produces deterministic public-safe claude-codex dry-run packet", () => {
  const response = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: true,
    goal_id: "demo-goal",
    requirement: "Implement\u00a0bounded   change\u2028with tests",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  });

  assert.equal(response.schema_version, CROSS_RUNTIME_IMPL_REVIEW_RESULT_SCHEMA);
  const packet = response.packet as Record<string, unknown>;
  assert.equal(packet.ok, true);
  assert.equal(packet.schema_version, "cross_runtime_impl_review_demo_packet_v0");
  assert.equal(packet.preset, "claude-codex");
  assert.equal(packet.dry_run, true);
  assert.equal(packet.writes_state, false);
  assert.equal(packet.launches_runtime, false);
  assert.equal(packet.requirement, "Implement bounded change with tests");
  const todos = packet.planned_todos as Array<Record<string, unknown>>;
  assert.equal(todos.length, 2);
  assert.equal(todos[0]?.todo_key, "implementation");
  assert.equal(todos[1]?.todo_key, "review");
  const commands = packet.commands as Array<Record<string, unknown>>;
  assert.equal(commands.length, 6);
  assert.match(String(commands[0]?.command), /--goal-id demo-goal/);
});

test("build_packet rejects unsupported preset and dry_run=false fail-closed", () => {
  const badPreset = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "other-preset",
    dry_run: true,
    goal_id: "demo-goal",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;

  assert.equal(badPreset.ok, false);
  assert.equal(
    badPreset.error,
    "unsupported preset; supported presets: claude-codex",
  );

  const nonDryRun = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: false,
    goal_id: "demo-goal",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;

  assert.equal(nonDryRun.ok, false);
  assert.equal(
    nonDryRun.error,
    "impl-review demo is dry-run only; pass --dry-run",
  );
});

test("build_packet rejects private paths, secrets, and empty public-safe inputs", () => {
  const privatePath = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: true,
    goal_id: "demo-goal",
    requirement: "read /Users/alice/secret.txt",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;
  assert.equal(privatePath.ok, false);
  assert.match(String(privatePath.error), /requirement contains private/i);

  const secretKey = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: true,
    goal_id: "demo-goal",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "OPENAI_API_KEY=foo pytest",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;
  assert.equal(secretKey.ok, false);
  assert.match(String(secretKey.error), /verifier contains private/i);

  const blankGoalId = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: true,
    goal_id: "\u00a0\u2028",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;
  assert.equal(blankGoalId.ok, false);
  assert.equal(blankGoalId.error, "goal_id must not be empty");
});

test("render_markdown renders both ok and error packets and enforces schema/types", () => {
  const okPacket = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: true,
    goal_id: "demo-goal",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;

  const okMd = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "render_markdown",
    payload: okPacket,
  }).markdown as string;
  assert.match(okMd, /^# Cross-Runtime Impl\/Review Demo Packet/);
  assert.match(okMd, /## Planned Todos/);
  assert.match(okMd, /## Commands/);
  assert.match(okMd, /## Review Verdict/);
  assert.match(okMd, /## Boundary/);
  assert.ok(okMd.endsWith("\n"));

  const errPacket = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "build_packet",
    preset: "claude-codex",
    dry_run: false,
    goal_id: "demo-goal",
    requirement: "ship feature",
    implementer_agent_id: "claude-code-impl",
    reviewer_agent_id: "codex-review",
    verifier: "pytest -q",
    generated_at: "2026-06-30T00:00:00Z",
  }).packet as Record<string, unknown>;
  const errMd = evaluateCrossRuntimeImplReviewPolicy({
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
    operation: "render_markdown",
    payload: errPacket,
  }).markdown as string;
  assert.match(errMd, /- error: impl-review demo is dry-run only; pass --dry-run/);

  assert.throws(
    () =>
      evaluateCrossRuntimeImplReviewPolicy({
        schema_version: CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
        operation: "build_packet",
        preset: "claude-codex",
        dry_run: "false" as unknown as boolean,
        goal_id: "demo-goal",
        requirement: "ship feature",
        implementer_agent_id: "claude-code-impl",
        reviewer_agent_id: "codex-review",
        verifier: "pytest -q",
        generated_at: "2026-06-30T00:00:00Z",
      }),
    EffectRuntimeRequestError,
  );
});
