import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  BLOCKED_TRANSITION_NOTICE_KIND,
  BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
  BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
  BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION,
  blockedTransitionNoticeIdentity,
  buildBlockedTransitionNotice,
  evaluateBlockedTransitionNoticePolicy,
  NOTICE_DELIVERY_PENDING,
  renderBlockedPriorityFallbackOwnerReason,
  renderBlockedTransitionNoticeOwnerReason,
  RESPONSIBLE_AGENT,
  RESPONSIBLE_EXTERNAL,
  RESPONSIBLE_OWNER,
} from "../../loopx/control_plane/quota/blocked_transition_notice_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

test("blocked transition notice classifies responsible parties, recovery descriptions, and deterministic revisions", () => {
  const agentNotice = buildBlockedTransitionNotice(
    {
      todo_id: "todo_aaaaaaaaaaaa",
      text: "[P0] Validate deliverable",
      status: "blocked",
      role: "agent",
      task_class: "advancement_task",
      reason: "Input missing",
    },
    "[P1] Independent docs",
    true,
  );
  assert.ok(agentNotice);
  assert.equal(agentNotice.schema_version, BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION);
  assert.equal(agentNotice.kind, BLOCKED_TRANSITION_NOTICE_KIND);
  assert.equal(agentNotice.responsible_party, RESPONSIBLE_AGENT);
  assert.equal(agentNotice.owner_must_act, false);
  assert.equal(agentNotice.owner_must_know, true);
  assert.equal(
    (agentNotice.delivery as Record<string, unknown>).state,
    NOTICE_DELIVERY_PENDING,
  );
  assert.match(String(agentNotice.blocker_revision), /^sha256:[0-9a-f]{64}$/);
  assert.match(String(agentNotice.next_action), /Independent docs/);

  const ownerNotice = buildBlockedTransitionNotice(
    {
      todo_id: "todo_owner_1",
      text: "Approve rollout",
      status: "blocked",
      role: "user",
      task_class: "user_gate",
      reason: "Needs owner sign-off",
    },
    "",
    false,
  );
  assert.ok(ownerNotice);
  assert.equal(ownerNotice.responsible_party, RESPONSIBLE_OWNER);
  assert.equal(ownerNotice.owner_must_act, true);
  assert.match(String(ownerNotice.next_action), /one concrete question/);
  assert.match(
    String(ownerNotice.impact),
    /Execution and fallback availability have not been assessed/,
  );

  const externalNotice = buildBlockedTransitionNotice(
    {
      todo_id: "todo_ext_1",
      text: "Wait for upstream PR",
      status: "open",
      role: "agent",
      task_class: "advancement_task",
      normalized_resume_when: "pr_merged:acme/loopx#4543",
      resume_ready_is_false: true,
      resume_ready_label: "false",
    },
    "",
    true,
  );
  assert.ok(externalNotice);
  assert.equal(externalNotice.responsible_party, RESPONSIBLE_EXTERNAL);
  assert.equal(
    (externalNotice.recovery_condition as Record<string, unknown>).description,
    "pull request acme/loopx#4543 must merge",
  );
  assert.deepEqual(externalNotice.evidence, [
    "status=open",
    "resume_when=pr_merged:acme/loopx#4543",
    "resume_ready=false",
  ]);

  // Open non-pending item earns no notice
  assert.equal(
    buildBlockedTransitionNotice({
      todo_id: "todo_open_1",
      text: "Ready work",
      status: "open",
      normalized_resume_when: "resume_at:2030-01-01T00:00:00Z",
      resume_ready_is_false: false,
    }),
    null,
  );

  // Text-hash identity fallback when todo_id is empty
  assert.match(
    String(blockedTransitionNoticeIdentity("", "Unidentified blocker")),
    /^text:[0-9a-f]{16}$/,
  );
  assert.equal(blockedTransitionNoticeIdentity("", ""), null);
});

test("owner reason renders one notice or falls back to prose", () => {
  const notice = buildBlockedTransitionNotice({
    todo_id: "todo_a",
    text: "Deliver API",
    status: "blocked",
    reason: "Waiting on schema",
  });
  assert.ok(notice);
  const rendered = renderBlockedTransitionNoticeOwnerReason(notice);
  assert.ok(rendered);
  assert.match(rendered, /'Deliver API' is blocked: Waiting on schema\./);

  assert.equal(
    renderBlockedPriorityFallbackOwnerReason({
      reason: "legacy fallback reason",
      blocked_transition_notices: [notice],
    }),
    rendered,
  );
  assert.equal(
    renderBlockedPriorityFallbackOwnerReason({
      reason: "legacy fallback reason",
      blocked_transition_notices: [],
    }),
    "legacy fallback reason",
  );
});

test("quota.blocked_transition_notice.project handler reconciles batch collect and fails closed", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "quota.blocked_transition_notice.project",
    {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
      operation: "collect",
      fallback_notices: [
        {
          blocker_identity: "todo:todo_stale",
          blocker_revision: "sha256:old",
          superseded_by: null,
        },
        {
          blocker_identity: "todo:todo_kept",
          blocker_revision: "sha256:kept",
          superseded_by: null,
        },
      ],
      selected_executable_text: "Fallback work",
      fallback_assessed: true,
      observed_items: [
        {
          todo_id: "todo_stale",
          text: "No longer blocked",
          status: "open",
        },
        {
          todo_id: "todo_new",
          text: "Newly blocked item",
          status: "blocked",
          reason: "CI red",
        },
      ],
    },
  )) as Record<string, unknown>;

  assert.equal(
    response.schema_version,
    BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
  );
  assert.deepEqual(response.item_identities, ["todo:todo_stale", "todo:todo_new"]);
  const notices = response.notices as Array<Record<string, unknown>>;
  assert.deepEqual(
    notices.map((row) => row.blocker_identity),
    ["todo:todo_kept", "todo:todo_new"],
  );

  assert.throws(
    () =>
      evaluateBlockedTransitionNoticePolicy({
        schema_version: "wrong_v0",
        operation: "build",
        item: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateBlockedTransitionNoticePolicy({
        schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
        operation: "collect",
        observed_items: "bad",
      }),
    /observed_items must be an array/,
  );
});
