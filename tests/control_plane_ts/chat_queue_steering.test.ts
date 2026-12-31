import assert from "node:assert/strict";
import test from "node:test";
import {planChatSteeringReadback, planNativeMentionIngress, planQueuedChatMutation, planQueuedChatReorder, planQueuedChatSteering, selectQueuedChatTurns, QUEUE_STEERING_SCHEMA} from "../../loopx/control_plane/turn_driver/chat_queue_steering.ts";

function facts() {
  return {phase: "prepare", session: {status: "busy", active_turn_id: "active"}, active_status: "running",
    turn: {turn_id: "queued", status: "queued", origin: "web", attachment_count: 0, reservation: null as null | object},
    request: {client_ingress_id: "native-op", operation_id: "op", target_turn_id: "active"},
    receipt: null as null | object, receipt_message_matches: true};
}
const held = {schema_version: QUEUE_STEERING_SCHEMA, status: "pending", client_ingress_id: "native-op", operation_id: "op", target_turn_id: "active"};
const receipt = {status: "delivered", expected_turn_id: "active", active_turn_id: "active", mode: "live_steering"};

test("native readback requires the saved client ID and its original thread, Turn and full text", () => {
  const native = {local_turn_id: "active", thread_id: "thread", turn_id: "native-turn", client_message_id: "message-id"};
  const original = {...receipt, status: "failed", message: "Line one.\nLine two.", native_steering: native};
  const input = {receipt: original, session_thread_id: "thread", adapter_thread_id: "thread",
    turn: {turn_id: "active", upstream_turn_id: "native-turn"}};
  const entry = {turnId: "native-turn", item: {type: "userMessage", clientId: "message-id",
    content: [{type: "text", text: original.message}]}};
  assert.equal(planChatSteeringReadback(input).action, "read");
  assert.equal(planChatSteeringReadback({...input, items: [entry], inventory_complete: true}).action, "confirmed");
  assert.equal(planChatSteeringReadback({...input, items: [entry], inventory_complete: false}).action, "unresolved");
  for (const change of [
    {session_thread_id: "new-thread"}, {adapter_thread_id: "new-thread"},
    {turn: {...input.turn, turn_id: "new-turn"}},
    {turn: {...input.turn, upstream_turn_id: "new-native-turn"}},
    {receipt: {...original, expected_turn_id: "new-turn"}},
    {receipt: {...original, native_steering: null}},
    {receipt: {...original, native_steering: {...native, client_message_id: ""}}},
  ]) assert.equal(planChatSteeringReadback({...input, ...change, items: [entry], inventory_complete: true}).action, "unresolved");
  for (const items of [[], [entry, entry], [{...entry, turnId: "another-turn"}],
    [{...entry, item: {...entry.item, clientId: "another-id"}}],
    [{...entry, item: {...entry.item, content: [{type: "text", text: "Different input"}]}}],
    [{...entry, item: {...entry.item, content: [...entry.item.content, {type: "text", text: "Extra"}]}}],
  ]) assert.equal(planChatSteeringReadback({...input, items, inventory_complete: true}).action, "unresolved");
});

for (const kind of ["oar_runtime", "antigravity_ls"]) test(`${kind} confirmation binds host, session, turn, ingress and landing`, () => {
  for (const [landed, deliveryMode] of [["steered", "mid_turn_steer"], ["queued", "queued_next_turn"]] as const) {
    const native = {
      adapter_kind: kind,
      session_id: "sess-oar-1",
      client_ingress_id: "ingress-oar-1",
      local_turn_id: "active",
      thread_id: "native-agy-1",
      turn_id: "oar-turn-1",
      client_message_id: "loopx-steer-expected",
      landed,
      delivery_mode: deliveryMode,
    };
    const pendingReceipt = {
      client_ingress_id: "ingress-oar-1",
      mode: "live_steering",
      status: "pending",
      expected_turn_id: "active",
      error_code: null,
      message: "Adjust plan.",
      native_steering: native,
    };
    const input = {
      receipt: pendingReceipt,
      session_id: "sess-oar-1",
      session_adapter_kind: kind,
      expected_client_message_id: "loopx-steer-expected",
      session_thread_id: "native-agy-1",
      adapter_thread_id: "native-agy-1",
      turn: {turn_id: "active", upstream_turn_id: "oar-turn-1"},
    };
    if (kind === "antigravity_ls" && landed === "queued") {
      assert.equal(planChatSteeringReadback(input).action, "unresolved");
      continue;
    }
    assert.deepEqual(planChatSteeringReadback(input), {
      action: "confirmed",
      landed,
      delivery_mode: deliveryMode,
    });

    for (const change of [
      {session_adapter_kind: "codex_app_server"},
      {session_id: "sess-other"},
      {expected_client_message_id: "loopx-steer-other"},
      {session_thread_id: "other-thread"},
      {adapter_thread_id: "other-thread"},
      {turn: {turn_id: "other-turn", upstream_turn_id: "oar-turn-1"}},
      {turn: {turn_id: "active", upstream_turn_id: "oar-turn-other"}},
      {receipt: {...pendingReceipt, status: "failed", error_code: "live_steering_rejected"}},
      {receipt: {...pendingReceipt, error_code: "live_steering_rejected"}},
      {receipt: {...pendingReceipt, native_steering: {...native, landed: undefined, delivery_mode: undefined}}},
      {receipt: {...pendingReceipt, native_steering: {...native, delivery_mode: landed === "steered" ? "queued_next_turn" : "mid_turn_steer"}}},
      {receipt: {...pendingReceipt, native_steering: {...native, adapter_kind: "codex_app_server"}}},
      {receipt: {...pendingReceipt, native_steering: {...native, session_id: "sess-other"}}},
      {receipt: {...pendingReceipt, native_steering: {...native, client_ingress_id: "ingress-other"}}},
      {receipt: {...pendingReceipt, native_steering: {...native, client_message_id: "loopx-steer-other"}}},
    ]) {
      assert.equal(planChatSteeringReadback({...input, ...change}).action, "unresolved");
    }
  }
});

test("input changes require the exact unclaimed web input revision, without native steering", () => {
  const f = facts();
  const request = {action: "edit", expected_revision: 0, operation_id: "edit-1", message: "Corrected input"};
  const input = {...f, request};
  assert.equal(planQueuedChatMutation(input).action, "apply");
  for (const status of ["starting", "running", "completed", "failed", "interrupted"]) {
    assert.equal(planQueuedChatMutation({...input, turn: {...input.turn, status}}).error_code, "queue_turn_already_started");
  }
  assert.equal(planQueuedChatMutation({...input, turn: {...input.turn, input_revision: 1}}).error_code, "queue_input_revision_conflict");
  for (const extra of [{origin: "external"}, {origin: "peer"}, {has_collaboration_request: true}, {has_external_agent_target: true}, {loopx_execution: true}, {loopx_execution: true, is_owner_instruction: false}, {has_acceptance: true}]) {
    assert.equal(planQueuedChatMutation({...input, turn: {...input.turn, ...extra}}).error_code, "queue_mutation_source_unavailable");
  }
  assert.equal(planQueuedChatMutation({...input, turn: {...input.turn, reservation: held}}).error_code, "queue_steering_in_progress");
  assert.throws(() => planQueuedChatMutation({...input, request: {...request, message: " "}}));
  assert.throws(() => planQueuedChatMutation({...input, request: {...request, action: "cancel"}}));
});

test("managed owner_instruction web turns allow edit, cancel, and steer while other loopx_execution turns stay blocked", () => {
  const f = facts();
  const sid = "0123456789abcdef0123456789abcdef";
  const workspace = "/tmp/loopx-goal-ws";
  const ownerSession = {
    ...f.session,
    session_id: sid,
    session_mode: "managed_runtime",
    goal_id: "goal-a",
    goal_instance_id: "inst-1",
    managed_agent_id: "writer",
    channel_id: "agent.writer",
    managed_workspace_path: workspace,
    agent_id: "codex",
    executor_endpoint_id: "codex",
    adapter_kind: "codex_app_server",
    upstream_mode: "chat",
    managed_permission_mode: "workspace_write",
  };
  const ownerRequest = {
    operation: "native_turn",
    host: "codex-app-server",
    work_kind: "owner_instruction",
    turn_instance_id: "managed-session.op-1",
    todo_id: null,
    validation_command: null,
    executor_id: "codex",
    permission_mode: "workspace_write",
    actor: {
      schema_version: "loopx_managed_session_actor_v0",
      goal_id: "goal-a",
      goal_instance_id: "inst-1",
      agent_id: "writer",
      session_id: sid,
      workspace_path: workspace,
    },
  };
  const ownerTurn = {
    ...f.turn,
    session_id: sid,
    client_turn_id: "managed.input.op-1",
    origin: "web",
    loopx_execution: true,
    is_owner_instruction: true,
    loopx_request: ownerRequest,
  };
  const advanceTurn = {...f.turn, turn_id: "advance", origin: "web", loopx_execution: true, is_owner_instruction: false};
  const scheduledTurn = {...f.turn, turn_id: "scheduled", origin: "web", loopx_execution: true};
  const externalOwnerTurn = {...ownerTurn, turn_id: "ext-owner", origin: "external"};
  const collabOwnerTurn = {...ownerTurn, turn_id: "collab-owner", has_collaboration_request: true};
  const targetOwnerTurn = {...ownerTurn, turn_id: "target-owner", has_external_agent_target: true};
  const acceptedOwnerTurn = {...ownerTurn, turn_id: "accepted-owner", has_acceptance: true};

  const selected = selectQueuedChatTurns({
    turns: [ownerTurn, advanceTurn, scheduledTurn, externalOwnerTurn, collabOwnerTurn, targetOwnerTurn, acceptedOwnerTurn],
    include_reserved: true,
  });
  assert.deepEqual(selected.turn_ids, ["queued", "advance", "scheduled", "ext-owner", "collab-owner", "target-owner", "accepted-owner"]);
  assert.deepEqual(selected.input_mutation_allowed_ids, ["queued"]);

  assert.equal(planQueuedChatMutation({
    ...f, session: ownerSession, turn: ownerTurn,
    request: {action: "edit", expected_revision: 0, operation_id: "owner-edit", message: "Updated instruction"},
  }).action, "apply");
  assert.equal(planQueuedChatMutation({
    ...f, session: ownerSession, turn: ownerTurn,
    request: {action: "cancel", expected_revision: 0, operation_id: "owner-cancel"},
  }).action, "apply");
  assert.equal(planQueuedChatReorder({
    session: ownerSession,
    turns: [ownerTurn, {...f.turn, turn_id: "plain-web"}],
    request: {turn_ids: ["plain-web", "queued"]},
  }).action, "apply");
  assert.equal(planQueuedChatReorder({
    session: ownerSession,
    turns: [advanceTurn, {...f.turn, turn_id: "plain-web"}],
    request: {turn_ids: ["plain-web", "advance"]},
  }).error_code, "queue_mutation_source_unavailable");
  assert.equal(planQueuedChatSteering({...f, session: ownerSession, turn: ownerTurn}).action, "dispatch");

  // OAR managed owner_instruction uses upstream_mode=default and unrestricted_explicit.
  const oarSession = {
    ...ownerSession,
    agent_id: "agy-cli",
    executor_endpoint_id: "agy-cli",
    adapter_kind: "oar_runtime",
    upstream_mode: "default",
    managed_permission_mode: "unrestricted_explicit",
  };
  const oarTurn = {
    ...ownerTurn,
    loopx_request: {
      ...ownerRequest,
      host: "oar",
      executor_id: "agy-cli",
      permission_mode: "unrestricted_explicit",
    },
  };
  assert.equal(planQueuedChatSteering({...f, session: oarSession, turn: oarTurn}).action, "dispatch");
  assert.deepEqual(
    planQueuedChatSteering({...f, session: {...oarSession, upstream_mode: "chat"}, turn: oarTurn}),
    {action: "reject", error_code: "queue_steering_source_unavailable"},
  );

  // Canonical admission binding drifts fail closed on steer dispatch.
  assert.deepEqual(
    planQueuedChatSteering({...f, session: f.session, turn: ownerTurn}),
    {action: "reject", error_code: "queue_steering_source_unavailable"},
  );
  for (const [label, sessionPatch, turnPatch] of [
    ["workspace-drift", {}, {loopx_request: {...ownerRequest, actor: {...ownerRequest.actor, workspace_path: "/tmp/other"}}}],
    ["workspace-non-canonical", {managed_workspace_path: "/tmp/loopx-goal-ws/."}, {loopx_request: {...ownerRequest, actor: {...ownerRequest.actor, workspace_path: "/tmp/loopx-goal-ws/."}}}],
    ["workspace-root", {managed_workspace_path: "/"}, {loopx_request: {...ownerRequest, actor: {...ownerRequest.actor, workspace_path: "/"}}}],
    ["worktree-drift", {managed_worktree: "/tmp/wt-other"}, {}],
    ["worktree-null", {managed_worktree: null}, {}],
    ["loopx-tools-enabled", {loopx_tools: true}, {}],
    ["loopx-mode-enabled", {loopx_mode: {enabled: true}}, {}],
    ["upstream-mode-goal", {upstream_mode: "goal"}, {}],
    ["upstream-mode-default-on-codex", {upstream_mode: "default"}, {}],
    ["request-extra-key", {}, {loopx_request: {...ownerRequest, extra_key: "unexpected"}}],
    ["actor-extra-key", {}, {loopx_request: {...ownerRequest, actor: {...ownerRequest.actor, extra_key: "unexpected"}}}],
    ["collaboration-request-object", {}, {collaboration_request: {id: "collab-1"}}],
    ["collaboration-request-null", {}, {collaboration_request: null}],
    ["client-turn-id-mismatch", {}, {client_turn_id: "managed.input.other"}],
    ["turn-session-id-mismatch", {}, {session_id: "fedcba9876543210fedcba9876543210"}],
    ["channel-id-drift", {channel_id: "agent.other"}, {}],
    ["goal-instance-drift", {goal_instance_id: "inst-2"}, {}],
    ["permission-mode-drift", {managed_permission_mode: "unrestricted_explicit"}, {}],
    ["permission-mode-null", {managed_permission_mode: null}, {}],
    ["permission-mode-unknown", {managed_permission_mode: "unknown"}, {loopx_request: {...ownerRequest, permission_mode: "unknown"}}],
    ["missing-loopx-request", {}, {loopx_request: undefined}],
    ["project-context-set", {project_context: {kind: "project_workspace"}}, {}],
    ["steward-context-set", {steward_context: {kind: "bound_steward"}}, {}],
  ] as Array<[string, Record<string, unknown>, Record<string, unknown>]>) {
    assert.deepEqual(
      planQueuedChatSteering({
        ...f,
        session: {...ownerSession, ...sessionPatch},
        turn: {...ownerTurn, ...turnPatch},
      }),
      {action: "reject", error_code: "queue_steering_source_unavailable"},
      label,
    );
  }

  for (const blocked of [advanceTurn, scheduledTurn, externalOwnerTurn]) {
    assert.deepEqual(
      planQueuedChatMutation({
        ...f, turn: blocked,
        request: {action: "edit", expected_revision: 0, operation_id: "blocked-edit", message: "No"},
      }),
      {action: "reject", error_code: "queue_mutation_source_unavailable"},
    );
    assert.deepEqual(
      planQueuedChatMutation({
        ...f, turn: blocked,
        request: {action: "cancel", expected_revision: 0, operation_id: "blocked-cancel"},
      }),
      {action: "reject", error_code: "queue_mutation_source_unavailable"},
    );
    assert.deepEqual(
      planQueuedChatSteering({...f, session: ownerSession, turn: blocked}),
      {action: "reject", error_code: "queue_steering_source_unavailable"},
    );
  }

  // Closed sessions report no mutable queue items.
  assert.deepEqual(
    selectQueuedChatTurns({turns: [ownerTurn], include_reserved: true, session_status: "closed"}),
    {turn_ids: ["queued"], input_mutation_allowed_ids: []},
  );

  // Reserved rows (pending steering or unfinished input mutation) stay visible when
  // include_reserved is true, but are excluded from input_mutation_allowed_ids to match
  // planQueuedChatMutation; a released (failed) steering reservation remains mutable.
  const pendingMutation = {action: "edit", expected_revision: 0, operation_id: "edit-pending", input_revision: 1, message: "Pending"};
  const failedReservation = {...held, status: "failed", error_code: "live_steering_turn_mismatch"};
  for (const base of [
    {...f.turn, origin: "web"},
    ownerTurn,
  ]) {
    const withPendingSteer = {...base, turn_id: "pending-steer", reservation: held};
    const withPendingMutation = {...base, turn_id: "pending-mut", mutation: pendingMutation};
    const withFailedSteer = {...base, turn_id: "failed-steer", reservation: failedReservation};
    assert.deepEqual(
      selectQueuedChatTurns({
        turns: [withPendingSteer, withPendingMutation, withFailedSteer],
        include_reserved: true,
      }),
      {
        turn_ids: ["pending-steer", "pending-mut", "failed-steer"],
        input_mutation_allowed_ids: ["failed-steer"],
      },
    );
    assert.deepEqual(
      selectQueuedChatTurns({
        turns: [withPendingSteer, withPendingMutation, withFailedSteer],
      }),
      {
        turn_ids: ["failed-steer"],
        input_mutation_allowed_ids: ["failed-steer"],
      },
    );
  }

  // Strict boolean fail-closed: malformed non-boolean flags are never treated as false/allowed.
  for (const bad of ["true", 1, null, {}]) {
    for (const patch of [
      {loopx_execution: bad},
      {has_collaboration_request: bad},
      {has_external_agent_target: bad},
      {has_acceptance: bad},
      {loopx_execution: true, is_owner_instruction: bad},
    ]) {
      const malformed = {...f.turn, origin: "web", ...patch};
      assert.deepEqual(
        selectQueuedChatTurns({turns: [malformed], include_reserved: true}).input_mutation_allowed_ids,
        [],
      );
      assert.deepEqual(
        planQueuedChatMutation({
          ...f, turn: malformed,
          request: {action: "edit", expected_revision: 0, operation_id: "bad-bool", message: "No"},
        }),
        {action: "reject", error_code: "queue_mutation_source_unavailable"},
      );
    }
    for (const patch of [
      {loopx_execution: bad},
      {has_collaboration_request: bad},
      {has_external_agent_target: bad},
      {loopx_execution: true, is_owner_instruction: bad},
    ]) {
      const malformed = {...f.turn, origin: "web", ...patch};
      assert.deepEqual(
        planQueuedChatSteering({...f, turn: malformed}),
        {action: "reject", error_code: "queue_steering_source_unavailable"},
      );
    }
  }
});

test("partial input writes exclude both FIFO and steering; exact retries finish or replay", () => {
  const f = facts();
  const request = {action: "cancel", expected_revision: 0, operation_id: "cancel-1"};
  const pending = { ...request, input_revision: 1 };
  const turn = {...f.turn, mutation: pending};
  assert.deepEqual(selectQueuedChatTurns({turns: [turn]}).turn_ids, []);
  assert.deepEqual(selectQueuedChatTurns({turns: [turn], include_reserved: true}).turn_ids, ["queued"]);
  assert.deepEqual(selectQueuedChatTurns({turns: [{...turn, expires_at: "2020-01-01T00:00:00Z"}],
    capacity_at: "2026-01-01T00:00:00Z", include_reserved: true}).turn_ids, ["queued"]);
  const steering = planQueuedChatSteering({...f, turn});
  assert.equal("error_code" in steering ? steering.error_code : undefined, "queue_mutation_in_progress");
  assert.equal(planQueuedChatMutation({...f, turn, request}).action, "apply");
  assert.equal(planQueuedChatMutation({...f, turn, request: {...request, operation_id: "different"}}).error_code, "queue_mutation_in_progress");
  const ended = {...f.turn, status: "interrupted", input_revision: 1, operations: [pending]};
  assert.equal(planQueuedChatMutation({...f, turn: ended, request}).action, "replay");
  assert.equal(planQueuedChatMutation({...f, turn: ended, request: {...request, expected_revision: 1}}).error_code, "queue_mutation_identity_conflict");
});

test("queue input actions are literal strings in requests and stored receipts", () => {
  const f = facts();
  const request = {action: "cancel", expected_revision: 0, operation_id: "strict-input"};
  for (const action of [null, false, 0, {}, [], ["edit"], ["cancel"], [["edit"]], {toString: "edit"}, "unknown"]) {
    assert.throws(() => planQueuedChatMutation({...f, request: {...request, action}}), /Invalid queue input request/);
    const invalid = {...request, action, input_revision: 1};
    assert.throws(() => selectQueuedChatTurns({turns: [{...f.turn, mutation: invalid}], include_reserved: true}),
      /Invalid queue input receipt/);
    for (const extra of [{mutation: invalid}, {operations: [invalid]}]) {
      assert.throws(() => planQueuedChatMutation({...f, request, turn: {...f.turn, ...extra}}),
        /Invalid queue input receipt/);
    }
  }
});

test("queued steering requires an unclaimed original and exact live target", () => {
  const f = facts(); assert.equal(planQueuedChatSteering(f).action, "dispatch");
  for (const status of ["starting", "running", "interrupting", "completed", "failed"]) {
    assert.equal(planQueuedChatSteering({...f, turn: {...f.turn, status}}).action, "reject");
  }
  assert.equal(planQueuedChatSteering({...f, session: {...f.session, active_turn_id: "queued"}}).action, "reject");
  assert.equal(planQueuedChatSteering({...f, session: {...f.session, status: "closed"}}).action, "reject");
  assert.deepEqual(planQueuedChatSteering({...f, turn: {...f.turn, attachment_count: 1}}), {action: "reject", error_code: "queue_steering_attachments_unavailable"});
  for (const change of [{origin: "peer"}, {has_collaboration_request: true}, {has_external_agent_target: true}, {loopx_execution: true}]) {
    assert.deepEqual(planQueuedChatSteering({...f, turn: {...f.turn, ...change}}), {action: "reject", error_code: "queue_steering_source_unavailable"});
  }
});

test("steering cannot drop an unverified queued attachment or import an external image", () => {
  const input = facts();
  const turn = { ...input.turn, attachment_count: 2, validated_web_images: 2 };
  assert.equal(planQueuedChatSteering({ ...input, turn }).action, "dispatch");
  assert.equal(planQueuedChatSteering({ ...input, turn: { ...turn, origin: "external" } }).action, "reject");
  assert.equal(planQueuedChatSteering({ ...input, turn: { ...turn, validated_web_images: 1 } }).action, "reject");
  assert.equal(planQueuedChatSteering({ ...input, turn, session: { ...input.session, web_origin_only: true } }).action, "reject");
});

test("uncertain delivery never dispatches again or becomes eligible FIFO work", () => {
  const f = facts(); f.turn.reservation = held;
  for (const state of ["pending", "failed"]) {
    assert.equal(planQueuedChatSteering({...f, receipt: {...receipt, status: state}}).action, "unresolved");
  }
  assert.deepEqual(planQueuedChatSteering({...f, request: {...f.request, client_ingress_id: "other"}}), {action: "reject", error_code: "queue_steering_in_progress"});
  const turns = [{turn_id: "queued", status: "queued", reservation: held}];
  assert.deepEqual(selectQueuedChatTurns({turns}).turn_ids, []);
  assert.deepEqual(selectQueuedChatTurns({turns, include_reserved: true}).turn_ids, ["queued"]);
  const expired = {...turns[0], expires_at: "2025-01-01T00:00:00Z"};
  assert.deepEqual(selectQueuedChatTurns({turns: [expired], include_reserved: true, capacity_at: "2026-01-01T00:00:00Z"}).turn_ids, ["queued"]);
  assert.deepEqual(selectQueuedChatTurns({turns: [{...expired, reservation: null}], include_reserved: true, capacity_at: "2026-01-01T00:00:00Z"}).turn_ids, []);
});

test("the private Steward App can steer only its own queued text", () => {
  const f = facts();
  const session = {...f.session, web_origin_only: true};
  assert.equal(planQueuedChatSteering({...f, session}).action, "dispatch");
  for (const origin of ["external", "lark", "peer"]) {
    const turn = {...f.turn, origin};
    assert.deepEqual(planQueuedChatSteering({...f, session, turn}),
      {action: "reject", error_code: "queue_steering_source_unavailable"});
  }
  assert.equal(planQueuedChatSteering({...f, turn: {...f.turn, origin: "external"}}).action, "dispatch");
});

test("acknowledgement recovers after target completion while proven rejection restores queue", () => {
  const f = facts(); f.turn.reservation = held;
  assert.equal(planQueuedChatSteering({...f, session: {status: "ready", active_turn_id: null}, receipt}).action, "complete");
  assert.equal(planQueuedChatSteering({...f, receipt: {...receipt, expected_turn_id: "other"}}).action, "reject");
  assert.equal(planQueuedChatSteering({...f, receipt_message_matches: false, receipt}).action, "reject");
  assert.equal(planQueuedChatSteering({...f, receipt: {...receipt, status: "failed", error_code: "live_steering_turn_mismatch"}}).action, "release");
  assert.equal(planQueuedChatSteering({...f, session: {status: "ready", active_turn_id: null}}).action, "release");
  assert.equal(planQueuedChatSteering({...f, phase: "settle"}).action, "release");
});

test("native mention admission preserves the observed target and prior ingress", () => {
  const input = {mentioned: true, binding_matches: true, text_only: true, may_deliver_new: true,
    target_turn_id: "first", receipt_message_matches: true};
  assert.deepEqual(planNativeMentionIngress({...input, mentioned: false}), {action: "configured"});
  assert.deepEqual(planNativeMentionIngress(input), {action: "steer", target_turn_id: "first"});
  assert.deepEqual(planNativeMentionIngress({...input, target_turn_id: null}), {action: "enqueue"});
  assert.deepEqual(planNativeMentionIngress({...input, may_deliver_new: false, target_turn_id: "later"}),
    {action: "unresolved"});
  assert.deepEqual(planNativeMentionIngress({...input, queued_turn_exists: true}), {action: "enqueue"});
  assert.equal(planNativeMentionIngress({...input, binding_matches: false}).action, "reject");
  assert.equal(planNativeMentionIngress({...input, text_only: false}).error_code, "queue_steering_attachments_unavailable");
  const receipt = {mode: "live_steering", status: "delivered", expected_turn_id: "first", active_turn_id: "first"};
  assert.deepEqual(planNativeMentionIngress({...input, receipt, may_deliver_new: false, target_turn_id: "later"}),
    {action: "delivered", target_turn_id: "first"});
  for (const uncertain of [{...receipt, status: "pending"}, {...receipt, active_turn_id: "later"},
    {...receipt, status: "failed", error_code: "live_steering_rejected"}]) {
    assert.deepEqual(planNativeMentionIngress({...input, receipt: uncertain}), {action: "unresolved"});
  }
  assert.deepEqual(planNativeMentionIngress({...input, receipt, receipt_message_matches: false}), {action: "unresolved"});
  assert.equal(planNativeMentionIngress({...input, receipt: {...receipt, status: "failed",
    error_code: "live_steering_turn_mismatch"}}).action, "reject");
  assert.equal(planNativeMentionIngress({...input, receipt: {mode: "session_queue"}}).action, "enqueue");
});

test("non-steerable native mentions fall back to FIFO session_queue while keeping fail-closed fences", () => {
  const input = {
    mentioned: true,
    binding_matches: true,
    live_steering_supported: false,
    queue_attachments_supported: true,
    text_only: true,
    may_deliver_new: true,
    target_turn_id: "running-turn-1",
    receipt_message_matches: true,
  };
  assert.deepEqual(planNativeMentionIngress(input), {action: "enqueue"});
  assert.deepEqual(planNativeMentionIngress({...input, target_turn_id: null}), {action: "enqueue"});
  assert.deepEqual(planNativeMentionIngress({...input, text_only: false}), {action: "enqueue"});
  assert.deepEqual(
    planNativeMentionIngress({...input, text_only: false, queue_attachments_supported: false}),
    {action: "reject", error_code: "queue_steering_attachments_unavailable"},
  );
  assert.deepEqual(
    planNativeMentionIngress({...input, binding_matches: false}),
    {action: "reject", error_code: "live_steering_session_not_attached"},
  );
  assert.deepEqual(
    planNativeMentionIngress({...input, may_deliver_new: false, queued_turn_exists: false}),
    {action: "unresolved"},
  );
  assert.deepEqual(
    planNativeMentionIngress({...input, may_deliver_new: false, queued_turn_exists: true}),
    {action: "enqueue"},
  );
  assert.deepEqual(
    planNativeMentionIngress({...input, receipt: {mode: "session_queue"}}),
    {action: "enqueue"},
  );
  assert.deepEqual(
    planNativeMentionIngress({
      ...input,
      receipt: {mode: "live_steering", status: "failed", error_code: "live_steering_session_not_attached"},
    }),
    {action: "reject", error_code: "live_steering_session_not_attached"},
  );
});

test("queued chat reorder validates membership, preserves concurrent arrivals, and blocks active steering/mutations", () => {
  const session = {status: "busy", active_turn_id: "active"};
  const turns = [
    {turn_id: "q-1", status: "queued", origin: "web", reservation: null, mutation: null},
    {turn_id: "q-2", status: "queued", origin: "web", reservation: null, mutation: null},
    {turn_id: "q-3", status: "queued", origin: "web", reservation: null, mutation: null},
  ];
  assert.deepEqual(
    planQueuedChatReorder({session, turns, request: {turn_ids: ["q-3", "q-1", "q-2"]}}),
    {action: "apply", turn_ids: ["q-3", "q-1", "q-2"]},
  );
  // Concurrent arrival q-3 not in request is preserved at the tail.
  assert.deepEqual(
    planQueuedChatReorder({session, turns, request: {turn_ids: ["q-2", "q-1"]}}),
    {action: "apply", turn_ids: ["q-2", "q-1", "q-3"]},
  );
  assert.deepEqual(
    planQueuedChatReorder({session: {status: "closed", active_turn_id: null}, turns, request: {turn_ids: ["q-2", "q-1"]}}),
    {action: "reject", error_code: "session_closed"},
  );
  assert.deepEqual(
    planQueuedChatReorder({session, turns, request: {turn_ids: ["missing", "q-1"]}}),
    {action: "reject", error_code: "queue_turn_already_started"},
  );
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{...turns[0], reservation: held}, turns[1]],
      request: {turn_ids: ["q-2", "q-1"]},
    }),
    {action: "reject", error_code: "queue_steering_in_progress"},
  );
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{...turns[0], mutation: {operation_id: "op", action: "cancel", expected_revision: 0, input_revision: 1}}, turns[1]],
      request: {turn_ids: ["q-2", "q-1"]},
    }),
    {action: "reject", error_code: "queue_mutation_in_progress"},
  );
  // Non-web origins and non-mutable turn flags cannot be reordered by web clients.
  for (const extra of [
    {origin: "external"},
    {origin: "lark"},
    {origin: "peer"},
    {origin: "native_loopx"},
    {has_collaboration_request: true},
    {has_external_agent_target: true},
    {loopx_execution: true},
    {has_acceptance: true},
  ]) {
    assert.deepEqual(
      planQueuedChatReorder({
        session,
        turns: [{...turns[0], ...extra}, turns[1]],
        request: {turn_ids: ["q-2", "q-1"]},
      }),
      {action: "reject", error_code: "queue_mutation_source_unavailable"},
    );
  }
  // Concurrent non-web arrival not in request.turn_ids is preserved untouched at the tail.
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [turns[0], turns[1], {turn_id: "lark-3", status: "queued", origin: "lark", reservation: null, mutation: null}],
      request: {turn_ids: ["q-2", "q-1"]},
    }),
    {action: "apply", turn_ids: ["q-2", "q-1", "lark-3"]},
  );
  // Omitting a protected head turn (origIndex < maxRequestedIndex) must NOT push it behind requested turns.
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{turn_id: "lark-1", status: "queued", origin: "lark", reservation: null, mutation: null}, turns[1], turns[2]],
      request: {turn_ids: ["q-2"]},
    }),
    {action: "reject", error_code: "queue_mutation_source_unavailable"},
  );
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{...turns[0], reservation: held}, turns[1], turns[2]],
      request: {turn_ids: ["q-2"]},
    }),
    {action: "reject", error_code: "queue_steering_in_progress"},
  );
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{...turns[0], mutation: {operation_id: "op", action: "edit", expected_revision: 0, input_revision: 1, message: "x"}}, turns[1], turns[2]],
      request: {turn_ids: ["q-2"]},
    }),
    {action: "reject", error_code: "queue_mutation_in_progress"},
  );
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{...turns[0], has_acceptance: true}, turns[1], turns[2]],
      request: {turn_ids: ["q-2"]},
    }),
    {action: "reject", error_code: "queue_mutation_source_unavailable"},
  );
  // Displaced non-web head with pending steering reports queue_steering_in_progress.
  assert.deepEqual(
    planQueuedChatReorder({
      session,
      turns: [{turn_id: "lark-1", status: "queued", origin: "lark", reservation: held, mutation: null}, turns[1]],
      request: {turn_ids: ["q-2"]},
    }),
    {action: "reject", error_code: "queue_steering_in_progress"},
  );
  assert.throws(() => planQueuedChatReorder({session, turns, request: {turn_ids: []}}));
  assert.throws(() => planQueuedChatReorder({session, turns, request: {turn_ids: ["q-1", "q-1"]}}));
});
