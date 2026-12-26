import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { transactChatStore } from "../../loopx/control_plane/chat/chat_store_handler.ts";
import {
  ASYNC_SUBAGENT_LIST_SCHEMA_VERSION,
  ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN,
  ASYNC_SUBAGENT_MAX_DEPTH,
  ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN,
  ASYNC_SUBAGENT_MAX_LIST_ITEMS,
  ASYNC_SUBAGENT_MAX_MESSAGE_CHARS,
  ASYNC_SUBAGENT_META_SCHEMA_VERSION,
  ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION,
  evaluateAsyncSubagentCallbackPlan,
  evaluateAsyncSubagentSpawnPlan,
  projectAsyncSubagentList,
  projectPublicAsyncSubagentMeta,
  validateAsyncSubagentMeta,
} from "../../loopx/control_plane/collaboration/async_subagent.ts";
import { isStrippedOarSecretKey, oarProcessEnvironment } from "../../loopx/control_plane/oar/runtime_loader.ts";
import { buildLoopxSessionOptions } from "../../loopx/control_plane/oar/session_policy.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";

test("spawn plan creates cross-model child metadata and inherits defaults", () => {
  const plan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "parent-123",
    parent_turn_id: "turn-1",
    goal_id: "goal-alpha",
    parent_agent_id: "agy-cli",
    parent_depth: 0,
    active_child_count: 1,
    role: "Security Reviewer",
    prompt: "Audit the auth boundary",
    agent_id: "codex",
    model: "o3",
    reasoning_effort: "high",
    workspace_path: "/tmp/repo",
  });

  assert.equal(plan.schema_version, ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION);
  assert.equal(plan.depth, 1);
  assert.equal(plan.child_channel_id, `subagent.${plan.child_id}`);
  assert.equal(plan.agent_id, "codex");
  assert.equal(plan.model, "o3");
  assert.equal(plan.reasoning_effort, "high");
  assert.equal(plan.callback_mode, "auto_wake");
  assert.equal(plan.async_subagent_meta.parent_session_id, "parent-123");
  assert.equal(plan.async_subagent_meta.parent_turn_id, "turn-1");
  assert.equal(plan.async_subagent_meta.callback_state, "pending");

  const inherited = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "parent-123",
    parent_agent_id: "agy-cli",
    parent_depth: 1,
    active_child_count: 0,
    role: "Helper",
    prompt: "Summarize tests",
  });
  assert.equal(inherited.agent_id, "agy-cli");
  assert.equal(inherited.depth, 2);
});

test("spawn plan enforces max depth, max concurrency, and allowlisted agents", () => {
  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: ASYNC_SUBAGENT_MAX_DEPTH,
        active_child_count: 0,
        role: "Too Deep",
        prompt: "Recurse",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "max_depth_exceeded",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN,
        role: "Overflow",
        prompt: "Too many",
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "max_active_children_exceeded",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: 0,
        global_active_child_count: ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN,
        role: "Global Overflow",
        prompt: "Too many globally",
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "max_global_active_children_exceeded",
  );

  // "scripted" is no longer allowed in production spawn plans.
  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "scripted",
        parent_depth: 0,
        active_child_count: 0,
        role: "Scripted",
        prompt: "Run",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "unsupported_agent",
  );

  const readOnlyPlan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "p1",
    parent_agent_id: "codex",
    parent_permission_mode: "read_only",
    parent_depth: 0,
    active_child_count: 0,
    role: "RO Child",
    prompt: "Inspect",
  });
  assert.equal(readOnlyPlan.permission_mode, "read_only");
  assert.equal(readOnlyPlan.async_subagent_meta.permission_mode, "read_only");

  const unrestrictedPlan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "p1",
    parent_agent_id: "codex",
    parent_permission_mode: "unrestricted_explicit",
    parent_depth: 0,
    active_child_count: 0,
    role: "RW Child",
    prompt: "Fix",
  });
  assert.equal(unrestrictedPlan.permission_mode, "unrestricted_explicit");

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "unknown-agent",
        parent_depth: 0,
        active_child_count: 0,
        role: "Bad Agent",
        prompt: "Run",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "unsupported_agent",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: 0,
        role: "   ",
        prompt: "Run",
      }),
    EffectRuntimeRequestError,
  );
});

test("callback plan is idempotent, respects passive/unavailable parent, and bounds message size", () => {
  const already = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "All good",
    parent_status: "idle",
    existing_callback_state: "delivered",
  });
  assert.deepEqual(already, { action: "noop_already_settled", callback_state: "delivered" });

  const passive = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "Done",
    parent_status: "idle",
    callback_mode: "passive",
    existing_callback_state: "pending",
  });
  assert.deepEqual(passive, { action: "skip", reason: "passive_mode" });

  const closedParent = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "Done",
    parent_status: "closed",
    existing_callback_state: "pending",
  });
  assert.deepEqual(closedParent, { action: "skip", reason: "parent_unavailable" });

  const busy = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-9",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    model: "o3",
    child_status: "failed",
    error_code: "timeout",
    child_summary: "X".repeat(10_000),
    parent_status: "busy",
    existing_callback_state: "pending",
  });
  assert.equal(busy.action, "deliver");
  if (busy.action === "deliver") {
    assert.equal(busy.delivery_mode, "enqueue");
    assert.equal(busy.callback_id, "subagent_cb_child-1_turn-9");
    assert.equal(busy.client_ingress_id, busy.callback_id);
    assert.ok(busy.message.startsWith("[LoopX Subagent Result]\n"));
    assert.ok(busy.message.includes("Error: timeout"));
    assert.ok(busy.message.length <= ASYNC_SUBAGENT_MAX_MESSAGE_CHARS);
  }

  const cancelled = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-2",
    child_turn_id: "turn-2",
    parent_session_id: "parent-1",
    role: "Worker",
    agent_id: "agy-cli",
    child_status: "interrupted",
    child_summary: "",
    parent_status: "idle",
    existing_callback_state: "pending",
  });
  assert.equal(cancelled.action, "deliver");
  if (cancelled.action === "deliver") {
    assert.equal(cancelled.delivery_mode, "start_immediately");
    assert.ok(cancelled.message.includes("Status: cancelled"));
  }
});

test("list projection filters by parent, sorts active first, and caps at 32 items", () => {
  const items = Array.from({ length: 40 }, (_, index) => ({
    session_id: `child-${index}`,
    status: "ready",
    active_turn_id: index === 3 ? "t-3" : null,
    agent_id: "codex",
    requested_agent_model_id: "o3",
    created_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    updated_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    last_activity_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    async_subagent: {
      parent_session_id: index === 0 ? "other-parent" : "parent-1",
      role: `Role ${index}`,
      depth: 1,
      callback_mode: "auto_wake",
      callback_state: index === 3 ? "pending" : "delivered",
    },
    latest_turn: {
      turn_id: `t-${index}`,
      status: index === 3 ? "running" : "completed",
      error_code: null,
    },
  }));

  const result = projectAsyncSubagentList({ parent_session_id: "parent-1", items });
  assert.equal(result.schema_version, ASYNC_SUBAGENT_LIST_SCHEMA_VERSION);
  assert.equal(result.total_count, 39);
  assert.equal(result.active_count, 1);
  assert.equal(result.truncated, true);
  assert.equal(result.subagents.length, ASYNC_SUBAGENT_MAX_LIST_ITEMS);
  assert.equal(result.subagents[0]?.child_session_id, "child-3");
  assert.equal(result.subagents[0]?.status, "running");
  assert.equal(result.subagents[1]?.child_session_id, "child-39");
});

test("public meta projection allowlists safe fields and drops internal metadata", () => {
  const projected = projectPublicAsyncSubagentMeta({
    schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
    parent_session_id: "secret-parent",
    parent_turn_id: "secret-parent-turn",
    role: "Reviewer",
    depth: 1,
    permission_mode: "unrestricted_explicit",
    callback_mode: "auto_wake",
    callback_state: "delivered",
    callback_reason: null,
    callback_turn_id: "cb-turn-1",
    delivered_at: "2026-12-26T00:00:00Z",
    workspace_path: "/private/repo/path",
    requested_agent_id: "claude",
    callback_summary: "sensitive summary text",
    callback_summary_turn_id: "t-1",
    callback_revision: 3,
    settled_callback_turn_ids: ["t-1"],
    extra_secret: "nope",
  });
  assert.deepEqual(projected, {
    schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
    role: "Reviewer",
    depth: 1,
    callback_mode: "auto_wake",
    callback_state: "delivered",
    callback_reason: null,
    callback_turn_id: "cb-turn-1",
    delivered_at: "2026-12-26T00:00:00Z",
  });
  assert.equal(projectPublicAsyncSubagentMeta(null), null);
});

test("validateAsyncSubagentMeta enforces closed schema and multi-turn callback plan respects turn_already_settled", () => {
  const valid = validateAsyncSubagentMeta({
    schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
    parent_session_id: "parent-1",
    parent_turn_id: null,
    role: "Checker",
    depth: 1,
    permission_mode: "read_only",
    callback_mode: "auto_wake",
    callback_state: "pending",
    callback_reason: null,
    callback_turn_id: null,
    delivered_at: null,
    workspace_path: "/tmp/repo",
    requested_agent_id: "codex",
    callback_revision: 0,
    settled_callback_turn_ids: [],
  });
  assert.equal(valid.role, "Checker");

  assert.throws(
    () =>
      validateAsyncSubagentMeta({
        ...valid,
        unexpected_key: "boom",
      }),
    /unsupported async_subagent fields/,
  );
  assert.throws(
    () =>
      validateAsyncSubagentMeta({
        ...valid,
        workspace_path: "relative/path",
      }),
    /absolute path/,
  );
  assert.throws(
    () =>
      validateAsyncSubagentMeta({
        ...valid,
        depth: ASYNC_SUBAGENT_MAX_DEPTH + 1,
      }),
    /depth/,
  );

  const nextTurn = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-2",
    parent_session_id: "parent-1",
    role: "Checker",
    agent_id: "codex",
    child_status: "completed",
    child_summary: `${"Z".repeat(5_000)}\x00tail`,
    parent_status: "idle",
    existing_callback_state: "delivered",
    turn_already_settled: false,
  });
  assert.equal(nextTurn.action, "deliver");
  if (nextTurn.action === "deliver") {
    assert.ok(!nextTurn.callback_summary.includes("\x00"));
    assert.ok(nextTurn.callback_summary.length <= ASYNC_SUBAGENT_MAX_MESSAGE_CHARS);
  }

  // P2 #4: UTF-16 surrogate-pair safe truncation never emits lone high/low surrogates.
  const emojiPlan = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-emoji",
    child_turn_id: "turn-emoji",
    parent_session_id: "parent-1",
    role: `${"😀".repeat(80)}`,
    agent_id: "codex",
    child_status: "completed",
    child_summary: `${"x".repeat(1)}${"😀".repeat(2_200)}`,
    parent_status: "idle",
    existing_callback_state: "pending",
  });
  assert.equal(emojiPlan.action, "deliver");
  if (emojiPlan.action === "deliver") {
    const loneSurrogate = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
    assert.equal(loneSurrogate.test(emojiPlan.callback_summary), false);
    assert.equal(loneSurrogate.test(emojiPlan.message), false);
  }

  // P0 #1: LOOPX_SUBAGENT_TOKEN is NOT stripped when explicitly provided in overrides,
  // while ambient process.env / snapshot LOOPX_SUBAGENT_TOKEN is nulled when omitted.
  assert.equal(isStrippedOarSecretKey("LOOPX_SUBAGENT_TOKEN"), false);
  const prevTok = process.env.LOOPX_SUBAGENT_TOKEN;
  process.env.LOOPX_SUBAGENT_TOKEN = "ambient-stale-token";
  try {
    const strippedProc = oarProcessEnvironment({ PATH: "/bin", LOOPX_SUBAGENT_TOKEN: "snap-stale" });
    assert.equal(strippedProc.LOOPX_SUBAGENT_TOKEN, null);
    const preservedProc = oarProcessEnvironment(
      { PATH: "/bin" },
      { LOOPX_SUBAGENT_TOKEN: "minted-override" },
    );
    assert.equal(preservedProc.LOOPX_SUBAGENT_TOKEN, "minted-override");

    const fakeRuntime = { id: "codex" } as Parameters<typeof buildLoopxSessionOptions>[0];
    const strippedOpts = buildLoopxSessionOptions(fakeRuntime, {
      cwd: "/tmp",
      permissionMode: "read_only",
      env: strippedProc,
    });
    assert.equal(strippedOpts.sessionOptions.env?.LOOPX_SUBAGENT_TOKEN, null);
    const preservedOpts = buildLoopxSessionOptions(fakeRuntime, {
      cwd: "/tmp",
      permissionMode: "read_only",
      env: preservedProc,
    });
    assert.equal(preservedOpts.sessionOptions.env?.LOOPX_SUBAGENT_TOKEN, "minted-override");
  } finally {
    if (prevTok === undefined) delete process.env.LOOPX_SUBAGENT_TOKEN;
    else process.env.LOOPX_SUBAGENT_TOKEN = prevTok;
  }

  assert.throws(
    () =>
      validateAsyncSubagentMeta({
        ...valid,
        settled_callback_watermark: "no-separator",
      }),
    /settled_callback_watermark/,
  );
  assert.equal(
    "settled_callback_watermark" in
      (projectPublicAsyncSubagentMeta({
        ...valid,
        settled_callback_watermark: "2026-12-26T00:00:00Z|turn-1",
      }) as JsonObject),
    false,
  );

  const dupTurn = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-2",
    parent_session_id: "parent-1",
    role: "Checker",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "turn 2 ok",
    parent_status: "idle",
    existing_callback_state: "delivered",
    turn_already_settled: true,
  });
  assert.deepEqual(dupTurn, { action: "noop_already_settled", callback_state: "delivered" });
});

test("chat store isolates async_subagent creation, strips public projection, and enforces callback CAS", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-subagent-store-"));
  try {
    const meta = {
      schema_version: ASYNC_SUBAGENT_META_SCHEMA_VERSION,
      parent_session_id: "parent-1",
      parent_turn_id: null,
      role: "Auditor",
      depth: 1,
      permission_mode: "read_only",
      callback_mode: "auto_wake",
      callback_state: "pending",
      callback_reason: null,
      callback_turn_id: null,
      delivered_at: null,
      workspace_path: "/tmp/private-ws",
      requested_agent_id: "codex",
      callback_summary: "internal summary",
    };

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.create",
          runtime_root: root,
          session_id: "child-generic",
          goal_id: "g-1",
          agent_id: "codex",
          adapter_kind: "codex_app_server",
          upstream_thread_id: "t-1",
          channel_id: "subagent.child-generic",
          async_subagent: meta,
        }),
      /internal async subagent spawn/,
    );

    const createdRes = await transactChatStore({
      op: "session.create_async_subagent",
      runtime_root: root,
      session_id: "child-ok",
      goal_id: "g-1",
      agent_id: "codex",
      adapter_kind: "codex_app_server",
      upstream_thread_id: "t-ok",
      channel_id: "subagent.child-ok",
      async_subagent: meta,
    });
    const created = createdRes.session as JsonObject;
    assert.equal(created.session_id, "child-ok");

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update",
          runtime_root: root,
          session_id: "child-ok",
          changes: { async_subagent: meta },
        }),
      /unsupported chat session fields/,
    );

    const pub = (
      await transactChatStore({
        op: "session.public",
        runtime_root: root,
        session: created,
      })
    ).session as JsonObject;
    const pubSub = pub.async_subagent as JsonObject;
    assert.equal(pubSub.role, "Auditor");
    assert.equal("workspace_path" in pubSub, false);
    assert.equal("callback_summary" in pubSub, false);
    assert.equal("parent_session_id" in pubSub, false);
    assert.equal("permission_mode" in pubSub, false);
    assert.equal("requested_agent_id" in pubSub, false);

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update_async_subagent_callback",
          runtime_root: root,
          session_id: "child-ok",
          changes: { role: "Hijacked" },
        }),
      /unsupported async_subagent callback fields/,
    );

    const updatedRes = await transactChatStore({
      op: "session.update_async_subagent_callback",
      runtime_root: root,
      session_id: "child-ok",
      expected_callback_state: "pending",
      expected_callback_revision: 0,
      add_settled_turn_id: "turn-1",
      changes: {
        callback_state: "delivered",
        callback_turn_id: "cb-1",
        delivered_at: "2026-12-26T00:00:00Z",
      },
    });
    const updatedMeta = (updatedRes.session as JsonObject).async_subagent as JsonObject;
    assert.equal(updatedMeta.callback_revision, 1);
    assert.equal(updatedMeta.callback_state, "delivered");
    assert.deepEqual(updatedMeta.settled_callback_turn_ids, ["turn-1"]);

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update_async_subagent_callback",
          runtime_root: root,
          session_id: "child-ok",
          expected_callback_state: "delivered",
          expected_callback_revision: 0,
          changes: { callback_summary: "stale" },
        }),
      /callback_revision changed/,
    );

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update_async_subagent_callback",
          runtime_root: root,
          session_id: "child-ok",
          expected_callback_state: "delivered",
          expected_callback_revision: 1,
          changes: { callback_state: "pending" },
        }),
      /cannot transition/,
    );

    // P2 #3: >64 settled turns advance settled_callback_watermark monotonically.
    let currentRev = 1;
    for (let i = 2; i <= 66; i++) {
      const turnId = `turn-${String(i).padStart(3, "0")}`;
      const res = await transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: "child-ok",
        client_turn_id: `ct-${turnId}`,
        message: `msg ${i}`,
        origin: "subagent_spawn",
      });
      const realTurnId = (res.turn as JsonObject).turn_id as string;
      await transactChatStore({
        op: "turn.update",
        runtime_root: root,
        session_id: "child-ok",
        turn_id: realTurnId,
        expected_statuses: ["queued"],
        changes: {
          status: "completed",
          completed_at: `2026-12-26T00:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}.000Z`,
        },
      });
      const upd = await transactChatStore({
        op: "session.update_async_subagent_callback",
        runtime_root: root,
        session_id: "child-ok",
        expected_callback_state: "delivered",
        expected_callback_revision: currentRev,
        add_settled_turn_id: realTurnId,
        changes: {},
      });
      currentRev = ((upd.session as JsonObject).async_subagent as JsonObject).callback_revision as number;
    }
    const afterLoad = (await transactChatStore({ op: "session.load", runtime_root: root, session_id: "child-ok" }))
      .session as JsonObject;
    const afterMeta = afterLoad.async_subagent as JsonObject;
    assert.equal((afterMeta.settled_callback_turn_ids as string[]).length, 64);
    assert.equal(typeof afterMeta.settled_callback_watermark, "string");
    assert.ok((afterMeta.settled_callback_watermark as string).includes("|"));

    // P1 #3: actually evict mixed ISO-8601 precision turns (..00Z then ..00.999Z),
    // verify empty-timestamp turn never advances watermark, and verify earlier unsettled turn blocks advance.
    const wmRoot = await mkdtemp(join(tmpdir(), "loopx-subagent-wm-"));
    try {
      const wmCreated = await transactChatStore({
        op: "session.create_async_subagent",
        runtime_root: wmRoot,
        session_id: "child-wm",
        goal_id: "g-1",
        agent_id: "codex",
        adapter_kind: "codex_app_server",
        upstream_thread_id: "t-wm",
        channel_id: "subagent.child-wm",
        async_subagent: meta,
      });
      let wmRev = ((wmCreated.session as JsonObject).async_subagent as JsonObject).callback_revision as number;
      const wmTurn = async (cid: string, completedAt: string, clearAllTs = false): Promise<string> => {
        const cr = await transactChatStore({
          op: "queue.create",
          runtime_root: wmRoot,
          session_id: "child-wm",
          client_turn_id: cid,
          message: cid,
          origin: "subagent_spawn",
        });
        const tid = (cr.turn as JsonObject).turn_id as string;
        await transactChatStore({
          op: "turn.update",
          runtime_root: wmRoot,
          session_id: "child-wm",
          turn_id: tid,
          expected_statuses: ["queued"],
          changes: {
            status: "completed",
            completed_at: completedAt,
          },
        });
        if (clearAllTs) {
          const tPath = join(wmRoot, "chat", "sessions", "child-wm", "turns", `${tid}.json`);
          const doc = JSON.parse(await readFile(tPath, "utf8")) as JsonObject;
          doc.completed_at = "";
          doc.last_activity_at = "";
          doc.created_at = "";
          await writeFile(tPath, JSON.stringify(doc), "utf8");
        }
        return tid;
      };
      const wmSettle = async (tid: string): Promise<JsonObject> => {
        const res = await transactChatStore({
          op: "session.update_async_subagent_callback",
          runtime_root: wmRoot,
          session_id: "child-wm",
          expected_callback_state: "pending",
          expected_callback_revision: wmRev,
          add_settled_turn_id: tid,
          changes: {},
        });
        const metaOut = (res.session as JsonObject).async_subagent as JsonObject;
        wmRev = metaOut.callback_revision as number;
        return metaOut;
      };

      // (a) Empty-timestamp turn evicted first must NOT set watermark.
      const emptyTsId = await wmTurn("wm-empty", "", true);
      await wmSettle(emptyTsId);
      // (b) Whole-second turn evicted second sets watermark to ..00Z.
      const wholeId = await wmTurn("wm-whole", "2026-12-26T10:00:00Z");
      await wmSettle(wholeId);
      // (c) Millisecond turn evicted third MUST advance watermark to ..00.999Z (lexically < ..00Z!).
      const msId = await wmTurn("wm-ms", "2026-12-26T10:00:00.999Z");
      await wmSettle(msId);
      // (d) Unsettled turn earlier than a later turn blocks watermark from jumping past it.
      await wmTurn("wm-unsettled-early", "2026-12-26T10:00:01.000Z");
      const laterId = await wmTurn("wm-later", "2026-12-26T10:00:02.000Z");
      await wmSettle(laterId);

      // Push 64 filler turns (total settled = 68 -> evicts emptyTs, whole, ms, later).
      let lastWmMeta: JsonObject = {};
      for (let i = 0; i < 64; i++) {
        const fid = await wmTurn(
          `wm-fill-${i}`,
          `2026-12-26T10:01:${String(i % 60).padStart(2, "0")}.${String(i).padStart(3, "0")}Z`,
        );
        lastWmMeta = await wmSettle(fid);
      }
      assert.equal((lastWmMeta.settled_callback_turn_ids as string[]).length, 64);
      // Watermark MUST equal ..00.999Z|<msId>: advanced past ..00Z, NOT set by emptyTs,
      // and NOT jumped past the unsettled turn at 10:00:01.000Z!
      assert.equal(lastWmMeta.settled_callback_watermark, `2026-12-26T10:00:00.999Z|${msId}`);
    } finally {
      await rm(wmRoot, { recursive: true, force: true });
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
