import assert from "node:assert/strict";
import {mkdtemp, readFile, rm, unlink, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {
  orderLegacyQueuedMessages,
  projectPendingQueuedUserMessage,
} from "../../loopx/capabilities/manager_context/chat_history_projection.ts";
import {
  createQueuedTurn,
  mutateQueuedInput,
  queuedTurns,
  recoverQueuedTurnInputUnlocked,
  settleExpiredQueuedTurns,
} from "../../loopx/control_plane/chat/chat_ingress_queue_store.ts";
import {
  appendMessage,
  claimNextQueuedTurn,
  createSession,
  readMessages,
  releaseActiveTurn,
} from "../../loopx/control_plane/chat/chat_session_store.ts";
import {chatStorePaths, eventPath, messagesPath, turnPath} from "../../loopx/control_plane/chat/chat_store_io.ts";
import {
  QUEUE_STEERING_SCHEMA,
  QUEUED_CHAT_CLAIM_ACTIONS,
  QUEUED_CHAT_INPUT_RECOVERY_ACTIONS,
  planQueuedChatClaim,
  planQueuedChatInputRecovery,
  planQueuedChatSteerTranscript,
} from "../../loopx/control_plane/turn_driver/chat_queue_steering.ts";

type Row = {message_id: string; role: string; turn_id: string | null; origin?: string};

function applyOrder(rows: Row[]): string[] {
  const result = orderLegacyQueuedMessages({rows});
  if (result.changed === false) return rows.map(row => row.message_id);
  assert.equal(result.changed, true);
  assert.ok(Array.isArray(result.order));
  return (result.order as number[]).map(index => rows[index].message_id);
}

test("orderLegacyQueuedMessages preserves clean transcripts and reorders interleaved legacy logs", () => {
  const clean: Row[] = [
    {message_id: "u1", role: "user", turn_id: "t1"},
    {message_id: "a1", role: "agent", turn_id: "t1"},
    {message_id: "u2", role: "user", turn_id: "t2"},
    {message_id: "a2", role: "agent", turn_id: "t2"},
  ];
  assert.deepEqual(orderLegacyQueuedMessages({rows: clean}), {changed: false});
  assert.deepEqual(orderLegacyQueuedMessages({rows: []}), {changed: false});

  assert.deepEqual(
    applyOrder([
      {message_id: "u1", role: "user", turn_id: "t1"},
      {message_id: "u2", role: "user", turn_id: "t2"},
      {message_id: "a1", role: "agent", turn_id: "t1"},
      {message_id: "a2", role: "agent", turn_id: "t2"},
    ]),
    ["u1", "a1", "u2", "a2"],
  );

  assert.deepEqual(
    applyOrder([
      {message_id: "u1", role: "user", turn_id: "t1"},
      {message_id: "u2", role: "user", turn_id: "t2"},
      {message_id: "u3", role: "user", turn_id: "t3"},
      {message_id: "a1", role: "agent", turn_id: "t1"},
      {message_id: "a2", role: "agent", turn_id: "t2"},
      {message_id: "a3", role: "agent", turn_id: "t3"},
    ]),
    ["u1", "a1", "u2", "a2", "u3", "a3"],
  );

  // Mid-turn steer stays inside T1; non-turn notices stay anchored.
  assert.deepEqual(
    applyOrder([
      {message_id: "n0", role: "agent", turn_id: null},
      {message_id: "u1", role: "user", turn_id: "t1"},
      {message_id: "u2", role: "user", turn_id: "t2"},
      {message_id: "s1", role: "user", turn_id: "t1"},
      {message_id: "a1", role: "agent", turn_id: "t1"},
      {message_id: "a2", role: "agent", turn_id: "t2"},
    ]),
    ["n0", "u1", "s1", "a1", "u2", "a2"],
  );

  // Error reply anchors T1; contiguous secondary primary reply extends the anchor.
  assert.deepEqual(
    applyOrder([
      {message_id: "u1", role: "user", turn_id: "t1"},
      {message_id: "u2", role: "user", turn_id: "t2"},
      {message_id: "a1", role: "agent", turn_id: "t1"},
      {message_id: "e1", role: "error", turn_id: "t1"},
      {message_id: "a2", role: "agent", turn_id: "t2"},
    ]),
    ["u1", "a1", "e1", "u2", "a2"],
  );

  // Late manager_followup and settled.<turn_id> do not pull T2 past them.
  assert.deepEqual(
    orderLegacyQueuedMessages({
      rows: [
        {message_id: "u1", role: "user", turn_id: "t1"},
        {message_id: "a1", role: "agent", turn_id: "t1"},
        {message_id: "u2", role: "user", turn_id: "t2"},
        {message_id: "a2", role: "agent", turn_id: "t2"},
        {message_id: "f1", role: "agent", turn_id: "t1", origin: "manager_followup"},
        {message_id: "settled.t1", role: "agent", turn_id: "t1", origin: "native_loopx"},
      ],
    }),
    {changed: false},
  );

  // Out-of-order [u1, u2, a2, a1] must not self-invert u2 past its own reply a2.
  assert.deepEqual(
    orderLegacyQueuedMessages({
      rows: [
        {message_id: "u1", role: "user", turn_id: "t1"},
        {message_id: "u2", role: "user", turn_id: "t2"},
        {message_id: "a2", role: "agent", turn_id: "t2"},
        {message_id: "a1", role: "agent", turn_id: "t1"},
      ],
    }),
    {changed: false},
  );

  // Orphan agent row before overlapping users still detects overlap.
  assert.deepEqual(
    applyOrder([
      {message_id: "a0", role: "agent", turn_id: "t0"},
      {message_id: "u1", role: "user", turn_id: "t1"},
      {message_id: "u2", role: "user", turn_id: "t2"},
      {message_id: "a1", role: "agent", turn_id: "t1"},
      {message_id: "a2", role: "agent", turn_id: "t2"},
    ]),
    ["a0", "u1", "a1", "u2", "a2"],
  );

  assert.throws(() => orderLegacyQueuedMessages({rows: "not-an-array"}), /rows must be an array/);
});

test("projectPendingQueuedUserMessage enforces acceptance, cancel, existing-user, and compact flags", () => {
  const base = {
    turn_id: "t2",
    status: "queued",
    has_acceptance: false,
    queue_mutation_action: null,
    has_user_row: false,
    origin: "web",
    attachments_valid_nonempty: true,
    uploads_valid_nonempty: true,
    input_revision: 2,
  };
  assert.deepEqual(projectPendingQueuedUserMessage(base), {
    emit: true,
    message_id: "queue.t2",
    include_origin: true,
    include_attachments: true,
    include_uploads: true,
    queue_input_revision: 2,
  });

  for (const hidden of [
    {...base, turn_id: ""},
    {...base, status: "running"},
    {...base, has_acceptance: true},
    {...base, queue_mutation_action: "cancel"},
    {...base, has_user_row: true},
    {...base, attachments_valid: false},
  ]) {
    assert.deepEqual(projectPendingQueuedUserMessage(hidden), {emit: false});
  }

  assert.deepEqual(
    projectPendingQueuedUserMessage({
      ...base,
      origin: "",
      input_revision: 0,
      attachments_valid_nonempty: false,
      uploads_valid_nonempty: false,
    }),
    {
      emit: true,
      message_id: "queue.t2",
      include_origin: false,
      include_attachments: false,
      include_uploads: false,
      queue_input_revision: null,
    },
  );
});

test("planQueuedChatClaim enforces lock-time status, reservations, mutation, and goal instance", () => {
  const valid = {
    turn_id: "t2",
    status: "queued",
    goal_instance_id: "gi-1",
    mutation: null,
    reservation: null,
  };
  assert.deepEqual(planQueuedChatClaim({active_turn_id: null, turn: valid, admitted_goal_instance_id: "gi-1"}), {
    action: "claim",
  });
  assert.deepEqual(planQueuedChatClaim({active_turn_id: null, turn: null}), {
    action: "skip",
    reason: "not_queued",
  });
  assert.deepEqual(planQueuedChatClaim({active_turn_id: "t2", turn: valid}), {
    action: "skip",
    reason: "not_queued",
  });
  assert.deepEqual(planQueuedChatClaim({active_turn_id: null, turn: {...valid, status: "interrupted"}}), {
    action: "skip",
    reason: "not_queued",
  });
  assert.deepEqual(
    planQueuedChatClaim({
      active_turn_id: null,
      turn: {
        ...valid,
        mutation: {action: "cancel", expected_revision: 0, operation_id: "c1", input_revision: 1},
      },
    }),
    {
      action: "recover_mutation",
      receipt: {action: "cancel", expected_revision: 0, operation_id: "c1", input_revision: 1},
    },
  );
  assert.deepEqual(
    planQueuedChatClaim({
      active_turn_id: null,
      turn: {
        ...valid,
        reservation: {
          schema_version: QUEUE_STEERING_SCHEMA,
          status: "pending",
          client_ingress_id: "i1",
          target_turn_id: "t1",
          operation_id: "op1",
        },
      },
    }),
    {action: "skip", reason: "steering_in_progress"},
  );
  assert.deepEqual(
    planQueuedChatClaim({active_turn_id: null, turn: valid, admitted_goal_instance_id: "gi-other"}),
    {action: "reject", error_code: "goal_instance_mismatch"},
  );
  for (const badMutation of [
    {},
    {operation_id: "bad/id", action: "cancel", expected_revision: 0, input_revision: 1},
    {operation_id: "ok-1", action: "edit", expected_revision: 0, input_revision: 1, message: "   "},
    {operation_id: "ok-2", action: "cancel", expected_revision: 0, input_revision: 1, message: "extra"},
    {operation_id: "ok-3", action: "cancel", expected_revision: 0, input_revision: 1, extra: true},
  ]) {
    const plan = planQueuedChatClaim({active_turn_id: null, turn: {...valid, mutation: badMutation}});
    assert.equal(plan.action, "quarantine_mutation");
    assert.equal(plan.error_code, "queued_turn_mutation_invalid");
  }
  assert.deepEqual(QUEUED_CHAT_CLAIM_ACTIONS, [
    "claim",
    "recover_mutation",
    "quarantine_mutation",
    "skip",
    "reject",
  ]);
  assert.deepEqual(QUEUED_CHAT_INPUT_RECOVERY_ACTIONS, [
    "noop",
    "append_event",
    "append_and_publish",
    "quarantine_attachments",
    "message_conflict",
    "reject",
  ]);
});

test("planQueuedChatInputRecovery owns deferred materialization, digest conflicts, and attachment quarantine", () => {
  const digests = (overrides: Record<string, string> = {}) => ({
    role: "sha256:role",
    text: "sha256:text",
    turn_id: "sha256:t2",
    origin: "sha256:web",
    attachments: "sha256:att",
    uploads: "sha256:up",
    goal_draft: "sha256:null",
    git_changes: "sha256:null",
    ...overrides,
  });
  const turn = {
    turn_id: "t2",
    has_acceptance: false,
    attachments_valid: true,
    has_uploads_nonempty: true,
    input_revision: 2,
    expected_field_digests: digests(),
  };
  assert.equal(
    planQueuedChatInputRecovery({turn: {...turn, has_acceptance: true}, has_queued_event: false, append_message: true, user_inputs: []}).action,
    "reject",
  );
  assert.deepEqual(
    planQueuedChatInputRecovery({turn, has_queued_event: true, append_message: false, user_inputs: []}),
    {action: "noop"},
  );
  assert.deepEqual(
    planQueuedChatInputRecovery({turn, has_queued_event: false, append_message: false, user_inputs: []}),
    {action: "append_event"},
  );
  assert.deepEqual(
    planQueuedChatInputRecovery({
      turn: {...turn, attachments_valid: false},
      has_queued_event: false,
      append_message: false,
      user_inputs: [],
    }),
    {
      action: "quarantine_attachments",
      error_code: "queued_turn_attachments_invalid",
      error: "queued Turn attachments must be null or a list of objects",
    },
  );
  assert.deepEqual(
    planQueuedChatInputRecovery({turn, has_queued_event: true, append_message: true, user_inputs: []}),
    {
      action: "append_and_publish",
      message_id: "queue.t2",
      include_uploads: true,
      queue_input_revision: 2,
      append_event: false,
    },
  );
  assert.deepEqual(
    planQueuedChatInputRecovery({
      turn,
      has_queued_event: true,
      append_message: true,
      user_inputs: [{message_id: "queue.t2", field_digests: digests({text: "sha256:stale"})}],
    }),
    {action: "message_conflict", message_id: "queue.t2", field: "text"},
  );
  // Already-published non-queue.<tid> row (e.g. accept_managed_turn display_message) does not conflict when turn.queued exists.
  assert.deepEqual(
    planQueuedChatInputRecovery({
      turn,
      has_queued_event: true,
      append_message: true,
      user_inputs: [{message_id: "random-uuid", field_digests: digests({text: "sha256:display"})}],
    }),
    {action: "noop", append_event: false},
  );
  // Missing turn.queued keeps strict replay conflict check even for non-queue.<tid> rows.
  assert.deepEqual(
    planQueuedChatInputRecovery({
      turn,
      has_queued_event: false,
      append_message: true,
      user_inputs: [{message_id: "random-uuid", field_digests: digests({text: "sha256:conflict"})}],
    }),
    {action: "message_conflict", message_id: "queue.t2", field: "text"},
  );
  // Legacy matching malformed dict attachment replays cleanly when turn.queued is missing.
  assert.deepEqual(
    planQueuedChatInputRecovery({
      turn: {...turn, attachments_valid: false},
      has_queued_event: false,
      append_message: true,
      user_inputs: [{message_id: "legacy-id", field_digests: digests()}],
    }),
    {action: "noop", append_event: true},
  );
  assert.equal(
    planQueuedChatInputRecovery({
      turn,
      has_queued_event: false,
      append_message: true,
      user_inputs: [{message_id: "a"}, {message_id: "b"}],
    }).action,
    "reject",
  );
});

test("planQueuedChatSteerTranscript distinguishes deferred, retry, and legacy queued rows", () => {
  assert.deepEqual(
    planQueuedChatSteerTranscript({queued_turn_id: null, steering_message_id: "steer-1", messages: []}),
    {append_message: true, include_message_id: true},
  );
  assert.deepEqual(
    planQueuedChatSteerTranscript({queued_turn_id: "t2", steering_message_id: "steer-1", messages: []}),
    {append_message: true, include_message_id: true},
  );
  assert.deepEqual(
    planQueuedChatSteerTranscript({
      queued_turn_id: "t2",
      steering_message_id: "steer-1",
      messages: [{turn_id: "t2", role: "user", message_id: "steer-1"}],
    }),
    {append_message: true, include_message_id: true},
  );
  assert.deepEqual(
    planQueuedChatSteerTranscript({
      queued_turn_id: "t2",
      steering_message_id: "steer-1",
      messages: [{turn_id: "t2", role: "user", message_id: "legacy.t2"}],
    }),
    {append_message: false, include_message_id: false},
  );
});

test("TS chat store defers queued user writes until claim, materializes edits, and skips cancels", async () => {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-queued-order-ts-"));
  try {
    const createdSession = await createSession({
      runtime_root: runtimeRoot,
      goal_id: "goal-order",
      agent_id: "codex",
      adapter_kind: "codex_app_server",
      upstream_thread_id: "thread-order-ts",
    });
    const sessionId = String((createdSession.session as Record<string, unknown>).session_id);

    // 1. Enqueue + edit stays out of messages.jsonl until claimed.
    const q1 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "q1",
      message: "Draft queued",
      origin: "web",
      max_pending: 20,
    });
    const q1Id = String((q1.turn as Record<string, unknown>).turn_id);
    assert.deepEqual((await readMessages({runtime_root: runtimeRoot, session_id: sessionId, strict: true})).messages, []);

    const editRes = await mutateQueuedInput({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      turn_id: q1Id,
      request: {
        action: "edit",
        expected_revision: 0,
        operation_id: "edit-1",
        message: "Confirmed queued",
      },
    });
    assert.equal((editRes.result as Record<string, unknown>).status, "applied");
    assert.deepEqual((await readMessages({runtime_root: runtimeRoot, session_id: sessionId, strict: true})).messages, []);

    const claimed1 = await claimNextQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      host_claim_id: "host-1",
    });
    assert.equal((claimed1.turn as Record<string, unknown>).turn_id, q1Id);
    const msgsAfterClaim = (await readMessages({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      strict: true,
    })).messages as Array<Record<string, unknown>>;
    assert.equal(msgsAfterClaim.length, 1);
    assert.equal(msgsAfterClaim[0].message_id, `queue.${q1Id}`);
    assert.equal(msgsAfterClaim[0].text, "Confirmed queued");
    assert.equal(msgsAfterClaim[0].queue_input_revision, 1);

    // 2. Release q1, enqueue q2, and race cancel vs claim.
    await releaseActiveTurn({runtime_root: runtimeRoot, session_id: sessionId, turn_id: q1Id});
    const q2 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "q2",
      message: "Race cancel",
      origin: "web",
      max_pending: 20,
    });
    const q2Id = String((q2.turn as Record<string, unknown>).turn_id);
    const [cancelOutcome, claimOutcome] = await Promise.all([
      mutateQueuedInput({
        runtime_root: runtimeRoot,
        session_id: sessionId,
        turn_id: q2Id,
        request: {action: "cancel", expected_revision: 0, operation_id: "cancel-1"},
      }).then(
        res => ({ok: true as const, res}),
        err => ({ok: false as const, err}),
      ),
      claimNextQueuedTurn({
        runtime_root: runtimeRoot,
        session_id: sessionId,
        host_claim_id: "host-2",
      }),
    ]);
    const msgsAfterRace = (await readMessages({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      strict: true,
    })).messages as Array<Record<string, unknown>>;
    const q2Rows = msgsAfterRace.filter(row => row.turn_id === q2Id);
    if (cancelOutcome.ok) {
      assert.equal(claimOutcome.turn, null);
      assert.equal(q2Rows.length, 0);
    } else {
      assert.equal(
        cancelOutcome.err instanceof Error ? cancelOutcome.err.message : String(cancelOutcome.err),
        "queue_turn_already_started",
      );
      assert.equal((claimOutcome.turn as Record<string, unknown>).turn_id, q2Id);
      assert.equal(q2Rows.length, 1);
      assert.equal(q2Rows[0].message_id, `queue.${q2Id}`);
    }
  } finally {
    await rm(runtimeRoot, {recursive: true, force: true});
  }
});

test("TS chat store preserves legacy queue_edit_history, null fields, fast path, large payload, and crash recovery", async () => {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-queued-order-regress-"));
  const paths = chatStorePaths(runtimeRoot);
  try {
    const createdSession = await createSession({
      runtime_root: runtimeRoot,
      goal_id: "goal-regress",
      agent_id: "codex",
      adapter_kind: "codex_app_server",
      upstream_thread_id: "thread-regress",
    });
    const sessionId = String((createdSession.session as Record<string, unknown>).session_id);

    // 1. Legacy pre-written user row edited via mutateQueuedInput keeps queue_edit_history.
    const legacy = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "legacy-edit",
      message: "Legacy original",
      origin: "web",
      max_pending: 20,
    });
    const legacyId = String((legacy.turn as Record<string, unknown>).turn_id);
    await appendMessage({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      role: "user",
      turn_id: legacyId,
      text: "Legacy original",
      origin: "web",
      message_id: `queue.${legacyId}`,
    });
    const legacyEdit = await mutateQueuedInput({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      turn_id: legacyId,
      request: {
        action: "edit",
        expected_revision: 0,
        operation_id: "legacy-op-1",
        message: "Legacy edited",
      },
    });
    assert.equal((legacyEdit.result as Record<string, unknown>).status, "applied");
    const legacyMsgs = (await readMessages({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      strict: true,
    })).messages as Array<Record<string, unknown>>;
    assert.equal(legacyMsgs[0].text, "Legacy edited");
    assert.equal(legacyMsgs[0].queue_input_revision, 1);
    assert.deepEqual(legacyMsgs[0].queue_edit_history, [
      {text: "Legacy original", input_revision: 0, operation_id: "legacy-op-1"},
    ]);

    // 2. hasQueuedEvent && !appendMessage fast path skips attachment validation
    //    while still rejecting incomplete managed acceptance.
    await assert.rejects(
      () =>
        recoverQueuedTurnInputUnlocked(
          paths,
          sessionId,
          {turn_id: legacyId, _acceptance: {}, attachments: "invalid"},
          undefined,
          {appendMessage: false},
        ),
      /managed Turn acceptance must finish before queue dispatch/,
    );
    await recoverQueuedTurnInputUnlocked(
      paths,
      sessionId,
      {turn_id: legacyId, attachments: "invalid"},
      undefined,
      {appendMessage: false},
    );

    // 3. First append_and_publish with explicit message: null / origin: null
    //    writes text: "" and omits origin (never literal "null"), and handles
    //    a >8 MiB base64 attachment in-process.
    const largePayload = `data:image/png;base64,${Buffer.alloc(6_800_000, 0x89).toString("base64")}`;
    assert.ok(largePayload.length > 8 * 1024 * 1024);
    const nullTurnId = "null-field-turn";
    const nullEPath = eventPath(paths, sessionId, nullTurnId);
    await recoverQueuedTurnInputUnlocked(paths, sessionId, {
      turn_id: nullTurnId,
      message: null,
      origin: null,
      attachments: [{id: "big", name: "big.png", mime_type: "image/png", data_url: largePayload}],
      input_revision: 2,
    });
    const afterNullMsgs = (await readMessages({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      strict: true,
    })).messages as Array<Record<string, unknown>>;
    const nullRow = afterNullMsgs.find(row => row.turn_id === nullTurnId);
    assert.ok(nullRow);
    assert.equal(nullRow.text, "");
    assert.equal("origin" in nullRow, false);
    assert.equal(nullRow.queue_input_revision, 2);
    assert.equal((nullRow.attachments as Array<Record<string, unknown>>)[0].data_url, largePayload);
    const nullEvents = (await readFile(nullEPath, "utf8")).trim().split("\n").map(line => JSON.parse(line));
    assert.equal(nullEvents.filter(ev => ev.kind === "turn.queued").length, 1);

    // 4. git_changes: {} normalizes equal to omitted git_changes on replay (#12439).
    const gcTurnId = "git-changes-turn";
    await appendMessage({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      role: "user",
      turn_id: gcTurnId,
      text: "Same text",
      origin: "web",
      message_id: `queue.${gcTurnId}`,
      git_changes: {},
    });
    await recoverQueuedTurnInputUnlocked(paths, sessionId, {
      turn_id: gcTurnId,
      message: "Same text",
      origin: "web",
    });

    // 5. Post-crash missing turn.queued with conflicting user row rejects before claim,
    //    and corrupt event/message JSONL stays untouched.
    const crashTurn = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "crash-conflict",
      message: "Expected",
      origin: "web",
      max_pending: 20,
    });
    const crashId = String((crashTurn.turn as Record<string, unknown>).turn_id);
    const crashEPath = eventPath(paths, sessionId, crashId);
    await unlink(crashEPath);
    await appendMessage({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      role: "user",
      turn_id: crashId,
      text: "Conflicting",
      origin: "web",
    });
    await assert.rejects(
      () => recoverQueuedTurnInputUnlocked(paths, sessionId, crashTurn.turn as Record<string, unknown>),
      /conflicts with existing message payload field: text/,
    );
    await writeFile(crashEPath, '{"incomplete":', "utf8");
    await assert.rejects(
      () => recoverQueuedTurnInputUnlocked(paths, sessionId, crashTurn.turn as Record<string, unknown>),
    );
    assert.equal(await readFile(crashEPath, "utf8"), '{"incomplete":');

    // Verify legacy turn file still exists and messagesPath is untouched by failed recovery.
    assert.ok((await readFile(turnPath(paths, sessionId, crashId), "utf8")).includes("Expected"));
    assert.ok((await readFile(messagesPath(paths, sessionId), "utf8")).includes("Conflicting"));
  } finally {
    await rm(runtimeRoot, {recursive: true, force: true});
  }
});

test("claimNextQueuedTurn auto-recovers crash-orphaned _queue_mutation receipts without deadlock or retry", async () => {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-orphan-mutation-"));
  const paths = chatStorePaths(runtimeRoot);
  try {
    const createdSession = await createSession({
      runtime_root: runtimeRoot,
      goal_id: "goal-orphan",
      agent_id: "codex",
      adapter_kind: "codex_app_server",
      upstream_thread_id: "thread-orphan",
    });
    const sessionId = String((createdSession.session as Record<string, unknown>).session_id);

    // 1. Orphaned cancel on head unblocks subsequent turn without retrying operation_id.
    const c1 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "orphan-cancel-1",
      message: "Should cancel",
      origin: "web",
      max_pending: 20,
    });
    const c1Id = String((c1.turn as Record<string, unknown>).turn_id);
    const c2 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "after-cancel-2",
      message: "Should run next",
      origin: "web",
      max_pending: 20,
    });
    const c2Id = String((c2.turn as Record<string, unknown>).turn_id);
    const c1Path = turnPath(paths, sessionId, c1Id);
    const c1Raw = JSON.parse(await readFile(c1Path, "utf8")) as Record<string, unknown>;
    c1Raw._queue_mutation = {
      operation_id: "orphan-cancel-op",
      action: "cancel",
      expected_revision: 0,
      input_revision: 1,
    };
    await writeFile(c1Path, JSON.stringify(c1Raw), "utf8");

    const claimedC2 = await claimNextQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      host_claim_id: "host-c2",
    });
    assert.equal((claimedC2.turn as Record<string, unknown>).turn_id, c2Id);
    const c1After = JSON.parse(await readFile(c1Path, "utf8")) as Record<string, unknown>;
    assert.equal(c1After.status, "interrupted");
    assert.equal("_queue_mutation" in c1After, false);
    assert.equal(c1After.input_revision, 1);
    assert.deepEqual(c1After._queue_operations, [
      {operation_id: "orphan-cancel-op", action: "cancel", expected_revision: 0, input_revision: 1},
    ]);
    const c1Events = (await readFile(eventPath(paths, sessionId, c1Id), "utf8"))
      .trim()
      .split("\n")
      .map(line => JSON.parse(line));
    assert.equal(
      c1Events.filter(ev => ev.kind === "turn.interrupted" && ev.payload?.operation_id === "orphan-cancel-op").length,
      1,
    );
    const msgsAfterCancel = (await readMessages({runtime_root: runtimeRoot, session_id: sessionId, strict: true}))
      .messages as Array<Record<string, unknown>>;
    assert.deepEqual(msgsAfterCancel.map(row => row.turn_id), [c2Id]);

    // Retrying the same operation_id afterwards replays idempotently.
    const replayCancel = await mutateQueuedInput({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      turn_id: c1Id,
      request: {operation_id: "orphan-cancel-op", action: "cancel", expected_revision: 0},
    });
    assert.equal((replayCancel.result as Record<string, unknown>).status, "applied");
    await releaseActiveTurn({runtime_root: runtimeRoot, session_id: sessionId, turn_id: c2Id});

    // 2. Orphaned edit on legacy head (pre-written messages.jsonl row) preserves FIFO order and edit history.
    const e1 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "orphan-edit-1",
      message: "Original head",
      origin: "web",
      max_pending: 20,
    });
    const e1Id = String((e1.turn as Record<string, unknown>).turn_id);
    await appendMessage({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      role: "user",
      turn_id: e1Id,
      text: "Original head",
      origin: "web",
      message_id: `queue.${e1Id}`,
    });
    const e2 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "after-edit-2",
      message: "Second turn",
      origin: "web",
      max_pending: 20,
    });
    const e2Id = String((e2.turn as Record<string, unknown>).turn_id);
    const e1Path = turnPath(paths, sessionId, e1Id);
    const e1Raw = JSON.parse(await readFile(e1Path, "utf8")) as Record<string, unknown>;
    e1Raw._queue_mutation = {
      operation_id: "orphan-edit-op",
      action: "edit",
      expected_revision: 0,
      input_revision: 1,
      message: "Edited head",
    };
    await writeFile(e1Path, JSON.stringify(e1Raw), "utf8");

    const claimedE1 = await claimNextQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      host_claim_id: "host-e1",
    });
    assert.equal((claimedE1.turn as Record<string, unknown>).turn_id, e1Id);
    assert.equal((claimedE1.turn as Record<string, unknown>).message, "Edited head");
    assert.equal((claimedE1.turn as Record<string, unknown>).input_revision, 1);
    assert.equal("_queue_mutation" in (claimedE1.turn as Record<string, unknown>), false);
    const msgsAfterEdit = (await readMessages({runtime_root: runtimeRoot, session_id: sessionId, strict: true}))
      .messages as Array<Record<string, unknown>>;
    const e1Msg = msgsAfterEdit.find(row => row.turn_id === e1Id);
    assert.ok(e1Msg);
    assert.equal(e1Msg.text, "Edited head");
    assert.equal(e1Msg.queue_input_revision, 1);
    assert.deepEqual(e1Msg.queue_edit_history, [
      {text: "Original head", input_revision: 0, operation_id: "orphan-edit-op"},
    ]);
    await releaseActiveTurn({runtime_root: runtimeRoot, session_id: sessionId, turn_id: e1Id});

    // 3. Orphaned edit on an expired turn finalizes the edit, expires it, and advances to e2.
    const x1 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "orphan-expired-edit",
      message: "Will expire",
      origin: "web",
      max_pending: 20,
    });
    const x1Id = String((x1.turn as Record<string, unknown>).turn_id);
    const x1Path = turnPath(paths, sessionId, x1Id);
    const x1Raw = JSON.parse(await readFile(x1Path, "utf8")) as Record<string, unknown>;
    x1Raw.created_at = "2020-01-01T00:00:00.000Z";
    x1Raw.expires_at = "2020-01-01T00:01:00.000Z";
    x1Raw._queue_mutation = {
      operation_id: "orphan-expired-edit-op",
      action: "edit",
      expected_revision: 0,
      input_revision: 1,
      message: "Edited then expired",
    };
    await writeFile(x1Path, JSON.stringify(x1Raw), "utf8");

    const claimedE2 = await claimNextQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      host_claim_id: "host-e2",
    });
    assert.equal((claimedE2.turn as Record<string, unknown>).turn_id, e2Id);
    const x1After = JSON.parse(await readFile(x1Path, "utf8")) as Record<string, unknown>;
    assert.equal(x1After.status, "timed_out");
    assert.equal(x1After.error_code, "session_queue_expired");
    assert.equal(x1After.message, "Edited then expired");
    assert.equal("_queue_mutation" in x1After, false);
    await releaseActiveTurn({runtime_root: runtimeRoot, session_id: sessionId, turn_id: e2Id});

    // 4. Empty object attachment [{}] is quarantined instead of claimed.
    const badAtt = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "empty-att",
      message: "Empty attachment object",
      origin: "web",
      max_pending: 20,
    });
    const badAttId = String((badAtt.turn as Record<string, unknown>).turn_id);
    const badAttPath = turnPath(paths, sessionId, badAttId);
    const badAttRaw = JSON.parse(await readFile(badAttPath, "utf8")) as Record<string, unknown>;
    badAttRaw.attachments = [{}];
    await writeFile(badAttPath, JSON.stringify(badAttRaw), "utf8");
    const badClaim = await claimNextQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      turn_id: badAttId,
      host_claim_id: "host-bad",
    });
    assert.equal(badClaim.turn, null);
    assert.equal(badClaim.status, "quarantined");
    const badAfter = JSON.parse(await readFile(badAttPath, "utf8")) as Record<string, unknown>;
    assert.equal(badAfter.status, "failed");
    assert.equal(badAfter.error_code, "queued_turn_attachments_invalid");

    // 5. Corrupt or inconsistent _queue_mutation receipts are quarantined (while strict list still throws)
    //    and include_recovery wakes consumers for mutation turns but not steering-only turns.
    const corruptCases: Array<{
      label: string;
      mutation: Record<string, unknown>;
      expectedCode: string;
      strictRejects: boolean;
    }> = [
      {label: "empty", mutation: {}, expectedCode: "queued_turn_mutation_invalid", strictRejects: true},
      {
        label: "bad-op-id",
        mutation: {operation_id: "bad/id", action: "cancel", expected_revision: 0, input_revision: 1},
        expectedCode: "queued_turn_mutation_invalid",
        strictRejects: true,
      },
      {
        label: "blank-edit",
        mutation: {operation_id: "blank-1", action: "edit", expected_revision: 0, input_revision: 1, message: "   "},
        expectedCode: "queued_turn_mutation_invalid",
        strictRejects: true,
      },
      {
        label: "stale-rev",
        mutation: {operation_id: "stale-1", action: "cancel", expected_revision: 3, input_revision: 4},
        expectedCode: "queue_input_revision_conflict",
        strictRejects: false,
      },
    ];
    for (const tc of corruptCases) {
      const bad = await createQueuedTurn({
        runtime_root: runtimeRoot,
        session_id: sessionId,
        client_turn_id: `corrupt-${tc.label}`,
        message: `Bad ${tc.label}`,
        origin: "web",
        max_pending: 20,
      });
      const badId = String((bad.turn as Record<string, unknown>).turn_id);
      const badPath = turnPath(paths, sessionId, badId);
      const badRaw = JSON.parse(await readFile(badPath, "utf8")) as Record<string, unknown>;
      badRaw._queue_mutation = tc.mutation;
      await writeFile(badPath, JSON.stringify(badRaw), "utf8");

      if (tc.strictRejects) {
        await assert.rejects(() =>
          queuedTurns({runtime_root: runtimeRoot, session_id: sessionId, strict: true, include_reserved: true}),
        );
      }
      const recovery = await queuedTurns({runtime_root: runtimeRoot, session_id: sessionId, include_recovery: true});
      assert.ok((recovery.turns as Array<Record<string, unknown>>).some(t => t.turn_id === badId));

      const healthy = await createQueuedTurn({
        runtime_root: runtimeRoot,
        session_id: sessionId,
        client_turn_id: `healthy-after-${tc.label}`,
        message: `Healthy after ${tc.label}`,
        origin: "web",
        max_pending: 20,
      });
      const healthyId = String((healthy.turn as Record<string, unknown>).turn_id);
      const claimedHealthy = await claimNextQueuedTurn({
        runtime_root: runtimeRoot,
        session_id: sessionId,
        host_claim_id: `host-${tc.label}`,
      });
      assert.equal((claimedHealthy.turn as Record<string, unknown>).turn_id, healthyId);
      const quarantinedAfter = JSON.parse(await readFile(badPath, "utf8")) as Record<string, unknown>;
      assert.equal(quarantinedAfter.status, "failed");
      assert.equal(quarantinedAfter.error_code, tc.expectedCode);
      assert.equal("_queue_mutation" in quarantinedAfter, false);
      const qEvents = (await readFile(eventPath(paths, sessionId, badId), "utf8"))
        .trim()
        .split("\n")
        .map(line => JSON.parse(line));
      assert.ok(qEvents.some(ev => ev.kind === "turn.failed" && ev.payload?.error_code === tc.expectedCode));
      await releaseActiveTurn({runtime_root: runtimeRoot, session_id: sessionId, turn_id: healthyId});
    }

    // 6. Steering-only queued turn is excluded from include_recovery.
    const steerOnly = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "steer-only",
      message: "Steered",
      origin: "web",
      max_pending: 20,
    });
    const steerOnlyId = String((steerOnly.turn as Record<string, unknown>).turn_id);
    const steerOnlyPath = turnPath(paths, sessionId, steerOnlyId);
    const steerRaw = JSON.parse(await readFile(steerOnlyPath, "utf8")) as Record<string, unknown>;
    steerRaw._queue_steering = {
      schema_version: QUEUE_STEERING_SCHEMA,
      status: "pending",
      client_ingress_id: "ing-1",
      target_turn_id: "active-1",
      operation_id: "op-1",
    };
    await writeFile(steerOnlyPath, JSON.stringify(steerRaw), "utf8");
    const steerRecovery = await queuedTurns({runtime_root: runtimeRoot, session_id: sessionId, include_recovery: true});
    assert.deepEqual(steerRecovery.turns, []);
    steerRaw.status = "completed";
    await writeFile(steerOnlyPath, JSON.stringify(steerRaw), "utf8");

    // 7. settleExpiredQueuedTurns(recover_mutations=true) preserves FIFO for orphaned edits and skips cancels/corrupt.
    const s1 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "settle-edit-1",
      message: "Before edit",
      origin: "web",
      max_pending: 20,
    });
    const s1Id = String((s1.turn as Record<string, unknown>).turn_id);
    const s2 = await createQueuedTurn({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      client_turn_id: "settle-next-2",
      message: "Second item",
      origin: "web",
      max_pending: 20,
    });
    const s2Id = String((s2.turn as Record<string, unknown>).turn_id);
    const s1Path = turnPath(paths, sessionId, s1Id);
    const s1Raw = JSON.parse(await readFile(s1Path, "utf8")) as Record<string, unknown>;
    s1Raw._queue_mutation = {
      operation_id: "settle-edit-op",
      action: "edit",
      expected_revision: 0,
      input_revision: 1,
      message: "After edit",
    };
    await writeFile(s1Path, JSON.stringify(s1Raw), "utf8");
    const settled = await settleExpiredQueuedTurns({
      runtime_root: runtimeRoot,
      session_id: sessionId,
      recover_mutations: true,
    });
    const settledTurns = settled.turns as Array<Record<string, unknown>>;
    assert.deepEqual(settledTurns.map(t => t.turn_id), [s1Id, s2Id]);
    assert.equal(settledTurns[0].message, "After edit");
    assert.equal(settledTurns[0].input_revision, 1);

    // 8. recoverQueuedTurnInputUnlocked with origin: null replays cleanly against a row omitting origin.
    const nullReplayTurnId = "null-origin-replay";
    await recoverQueuedTurnInputUnlocked(paths, sessionId, {
      turn_id: nullReplayTurnId,
      message: "Null origin body",
      origin: null,
    });
    await recoverQueuedTurnInputUnlocked(paths, sessionId, {
      turn_id: nullReplayTurnId,
      message: "Null origin body",
      origin: null,
    });
    const nullReplayRows = ((await readMessages({runtime_root: runtimeRoot, session_id: sessionId, strict: true}))
      .messages as Array<Record<string, unknown>>).filter(r => r.turn_id === nullReplayTurnId);
    assert.equal(nullReplayRows.length, 1);
    assert.equal("origin" in nullReplayRows[0], false);
  } finally {
    await rm(runtimeRoot, {recursive: true, force: true});
  }
});
