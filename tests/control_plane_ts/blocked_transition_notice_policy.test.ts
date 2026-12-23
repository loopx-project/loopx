import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import test from "node:test";

import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {
  BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
  BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
  blockedPriorityFallbackOwnerReason,
  blockedTransitionNoticeIdentity,
  blockedTransitionNoticeOwnerReason,
  buildBlockedTransitionNotice,
  collectBlockedTransitionNotices,
  evaluateBlockedTransitionNoticePolicy,
} from "../../loopx/control_plane/quota/blocked_transition_notice_policy.ts";

const BLOCKED_TODO_ID = "todo_aaaaaaaaaaaa";
const FALLBACK_TODO_ID = "todo_bbbbbbbbbbbb";

function agentBlocker(extra: JsonObject = {}): JsonObject {
  return {
    todo_id: BLOCKED_TODO_ID,
    text: "[P0] Validate the primary deliverable",
    status: "blocked",
    task_class: "advancement_task",
    reason: "Required input has not arrived",
    ...extra,
  };
}

function fallbackTodo(extra: JsonObject = {}): JsonObject {
  return {
    todo_id: FALLBACK_TODO_ID,
    text: "[P1] Prepare independent documentation",
    status: "open",
    task_class: "advancement_task",
    ...extra,
  };
}

test("blockedTransitionNoticeIdentity prefers todo_id and falls back to hashed text", () => {
  assert.equal(blockedTransitionNoticeIdentity(null), null);
  assert.equal(blockedTransitionNoticeIdentity({}), null);
  assert.equal(
    blockedTransitionNoticeIdentity({todo_id: " todo_abc123 ", text: "Ignored"}),
    "todo:todo_abc123",
  );
  const text = "Wait for   external fixture";
  const expected = createHash("sha256")
    .update("Wait for external fixture", "utf8")
    .digest("hex")
    .slice(0, 16);
  assert.equal(blockedTransitionNoticeIdentity({text}), `text:${expected}`);
});

test("buildBlockedTransitionNotice separates owner_must_know from owner_must_act and pins canonical digest", () => {
  const notice = buildBlockedTransitionNotice(agentBlocker({claimed_by: "agent-a", priority: "P0"}), {
    selectedExecutable: fallbackTodo(),
  });
  assert.ok(notice);
  assert.equal(notice.schema_version, "blocked_transition_notice_v0");
  assert.equal(notice.kind, "blocked_transition_notice");
  assert.equal(notice.blocker_identity, `todo:${BLOCKED_TODO_ID}`);
  assert.equal(notice.responsible_party, "agent");
  assert.equal(notice.owner_must_know, true);
  assert.equal(notice.owner_must_act, false);
  assert.deepEqual(notice.evidence, [
    "status=blocked",
    "reason=Required input has not arrived",
    "claimed_by=agent-a",
  ]);
  assert.match(String(notice.impact), /Prepare independent documentation/);
  assert.match(String(notice.next_action), /^No owner action is required: the agent keeps the fallback/);
  assert.deepEqual(notice.delivery, {
    state: "pending",
    surface: null,
    delivered_at: null,
    readback_verified_at: null,
  });

  // Independently verify the exact canonical SHA-256 digest over sorted keys.
  const expectedCanonicalJson = JSON.stringify({
    blocker_identity: `todo:${BLOCKED_TODO_ID}`,
    cause: "Required input has not arrived",
    evidence: [
      "status=blocked",
      "reason=Required input has not arrived",
      "claimed_by=agent-a",
    ],
    owner_must_act: false,
    recovery_condition: {
      description: "the recorded blocker must clear: Required input has not arrived",
      kind: "status_blocked",
      resume_when: null,
      satisfied: false,
    },
    responsible_party: "agent",
    superseded_by: null,
  });
  const expectedDigest = `sha256:${createHash("sha256").update(expectedCanonicalJson, "utf8").digest("hex")}`;
  assert.equal(notice.blocker_revision, expectedDigest);
});

test("buildBlockedTransitionNotice classifies owner gates and all resume_when kinds accurately", () => {
  const ownerGate = buildBlockedTransitionNotice(
    {
      todo_id: BLOCKED_TODO_ID,
      text: "[P0] Confirm rollout",
      status: "blocked",
      task_class: "user_gate",
      role: "user",
      reason: "Needs owner confirmation",
    },
    {selectedExecutable: fallbackTodo(), fallbackAssessed: false},
  );
  assert.ok(ownerGate);
  assert.equal(ownerGate.responsible_party, "owner");
  assert.equal(ownerGate.owner_must_act, true);
  assert.match(String(ownerGate.next_action), /Ask the owner one concrete question/);
  assert.match(String(ownerGate.impact), /Execution and fallback availability have not been assessed/);

  const resumeCases: Array<{
    resume_when: string;
    expectedKind: string;
    expectedParty: string;
    expectedSnippet: string;
  }> = [
    {
      resume_when: "todo_done:todo_dep123",
      expectedKind: "todo_done",
      expectedParty: "agent",
      expectedSnippet: "todo todo_dep123 must reach done",
    },
    {
      resume_when: "pr_merged:acme/loopx#4543",
      expectedKind: "pr_merged",
      expectedParty: "external_dependency",
      expectedSnippet: "pull request acme/loopx#4543 must merge",
    },
    {
      resume_when: "capacity_available:benchmark_runner",
      expectedKind: "capacity_available",
      expectedParty: "external_dependency",
      expectedSnippet: "a runtime with the required capability must become available",
    },
    {
      resume_when: "monitor_changed:todo_mon123",
      expectedKind: "monitor_changed",
      expectedParty: "agent",
      expectedSnippet: "monitor todo_mon123 must report a material change",
    },
    {
      resume_when: "resume_at:2030-01-01T00:00:00Z",
      expectedKind: "resume_at",
      expectedParty: "agent",
      expectedSnippet: "the scheduled resume time 2030-01-01T00:00:00Z must arrive",
    },
  ];
  for (const tc of resumeCases) {
    const notice = buildBlockedTransitionNotice(
      {
        todo_id: BLOCKED_TODO_ID,
        text: "Waiting task",
        status: "open",
        task_class: "advancement_task",
        resume_when: tc.resume_when,
        resume_ready: false,
      },
      {selectedExecutable: fallbackTodo()},
    );
    assert.ok(notice, `expected notice for ${tc.resume_when}`);
    const recovery = notice.recovery_condition as JsonObject;
    assert.equal(recovery.kind, tc.expectedKind);
    assert.equal(notice.responsible_party, tc.expectedParty);
    assert.match(String(notice.impact), new RegExp(tc.expectedSnippet));
  }

  // Non-blocked item whose resume condition is already satisfied earns no notice.
  assert.equal(
    buildBlockedTransitionNotice({
      todo_id: BLOCKED_TODO_ID,
      text: "Ready task",
      status: "open",
      resume_when: "pr_merged:acme/loopx#4543",
      resume_ready: true,
    }),
    null,
  );

  // Blocked item with resume_when and omitted resume_ready preserves Python str(None).lower() == "none".
  const blockedWithoutReady = buildBlockedTransitionNotice({
    todo_id: BLOCKED_TODO_ID,
    text: "Blocked with wait",
    status: "blocked",
    resume_when: "todo_done:todo_dep123",
  });
  assert.ok(blockedWithoutReady);
  assert.ok((blockedWithoutReady.evidence as string[]).includes("resume_ready=none"));

  // Historical custom resume_when tokens accepted by COORDINATION_STATE_CONTRACT retain parity.
  const customWait = buildBlockedTransitionNotice({
    todo_id: BLOCKED_TODO_ID,
    text: "Waiting on custom token",
    status: "open",
    resume_when: "other:foo/bar",
    resume_ready: false,
  });
  assert.ok(customWait);
  assert.equal((customWait.recovery_condition as JsonObject).kind, "other");
  assert.equal((customWait.recovery_condition as JsonObject).resume_when, "other:foo/bar");

  // Unassessed non-owner blocker uses assessment next_action wording.
  const unassessed = buildBlockedTransitionNotice(agentBlocker(), {fallbackAssessed: false});
  assert.ok(unassessed);
  assert.equal(
    unassessed.next_action,
    "No owner action is required by this blocker. The agent should assess " +
      "independent work while waiting for the recovery condition.",
  );
});

test("owner reason renderers prefer typed notices over legacy fallback prose", () => {
  const notice = buildBlockedTransitionNotice(agentBlocker(), {
    selectedExecutable: fallbackTodo(),
  });
  assert.ok(notice);
  const direct = blockedTransitionNoticeOwnerReason(notice);
  assert.ok(direct);
  assert.match(direct, /^'\[P0\] Validate the primary deliverable' is blocked: Required input has not arrived\./);
  assert.equal(
    blockedPriorityFallbackOwnerReason({
      blocked_transition_notices: [notice],
      reason: "generic legacy prose",
    }),
    direct,
  );
  assert.equal(
    blockedPriorityFallbackOwnerReason({reason: "generic legacy prose"}),
    "generic legacy prose",
  );
  assert.equal(blockedTransitionNoticeOwnerReason({}), null);
  assert.equal(blockedPriorityFallbackOwnerReason(null), null);
});

test("collectBlockedTransitionNotices supersedes, clears resolved blockers, and preserves identity alignment", () => {
  const staleNotice = buildBlockedTransitionNotice(agentBlocker({reason: "Old cause"}), {
    selectedExecutable: fallbackTodo(),
  });
  const resolvedNotice = buildBlockedTransitionNotice(
    agentBlocker({todo_id: "todo_resolved1", text: "Was blocked", reason: "Old"}),
  );
  const retainedNotice = buildBlockedTransitionNotice(
    agentBlocker({todo_id: "todo_retained1", text: "Still tracked elsewhere"}),
  );
  assert.ok(staleNotice && resolvedNotice && retainedNotice);

  const collected = collectBlockedTransitionNotices({
    existingNotices: [
      staleNotice,
      resolvedNotice,
      retainedNotice,
      {blocker_identity: "todo:bad_missing_rev"},
      {...retainedNotice, blocker_identity: "todo:superseded_old", superseded_by: "todo_new"},
    ],
    observedItems: [
      agentBlocker({reason: "Updated cause"}),
      {todo_id: "todo_resolved1", text: "Now open", status: "open"},
      {},
      agentBlocker({todo_id: "todo_superseded1", superseded_by: "todo_replacement"}),
    ],
    selectedExecutable: fallbackTodo(),
    fallbackAssessed: true,
  });

  assert.deepEqual(collected.observed_identities, [
    `todo:${BLOCKED_TODO_ID}`,
    "todo:todo_resolved1",
    null,
    "todo:todo_superseded1",
  ]);
  const byId = new Map(collected.notices.map((row) => [String(row.blocker_identity), row]));
  assert.deepEqual([...byId.keys()].sort(), [`todo:${BLOCKED_TODO_ID}`, "todo:todo_retained1"]);
  assert.equal(byId.get(`todo:${BLOCKED_TODO_ID}`)?.cause, "Updated cause");
});

test("evaluateBlockedTransitionNoticePolicy fails closed on schema/operation errors and is registered in runtime", async () => {
  assert.throws(
    () => evaluateBlockedTransitionNoticePolicy({schema_version: "wrong", operation: "identity"}),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateBlockedTransitionNoticePolicy({
        schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateBlockedTransitionNoticePolicy({
        schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
        operation: "build",
        item: agentBlocker(),
        fallback_assessed: "yes",
      }),
    EffectRuntimeRequestError,
  );

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => undefined,
  });
  const handler = handlers.get("quota.blocked_transition_notice.evaluate");
  assert.ok(handler, "quota.blocked_transition_notice.evaluate must be registered");
  const result = (await handler({
    schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
    operation: "build",
    item: agentBlocker(),
    selected_executable: fallbackTodo(),
  })) as JsonObject;
  assert.equal(result.schema_version, BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA);
  assert.equal((result.notice as JsonObject).blocker_identity, `todo:${BLOCKED_TODO_ID}`);
});
