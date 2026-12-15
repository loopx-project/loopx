import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {existsSync} from "node:fs";
import {mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import test from "node:test";

import {settlementIdentity, settlementIdentityPayload, type JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {acquireFileMutationLock, releaseFileMutationLock} from "../../loopx/control_plane/effect_runtime_io.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {shadowMaintenanceLockPath} from "../../loopx/control_plane/coordination/shadow_management.ts";
import {goalRolloutEventLogPath} from "../../loopx/control_plane/rollout_receipt_log.ts";
import {readQuotaSettlement} from "../../loopx/control_plane/quota/settlement_readback.ts";
import {
  SIDE_EFFECT_FREE_ARCHIVAL_COMMIT_SCHEMA,
  commitSideEffectFreeTurnArchival,
} from "../../loopx/control_plane/quota/side_effect_free_turn_archival.ts";
import {
  PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_REQUEST_SCHEMA,
  preflightPriorHostTurnCloseout,
} from "../../loopx/control_plane/quota/unsettled_host_turn_recovery.ts";

const GOAL = "goal-archival";
const AGENT = "agent-a";
const PEER = "agent-b";

async function setupLegacyFixture(events: JsonObject[], runs: JsonObject[] = []) {
  const root = await mkdtemp(join(tmpdir(), "loopx-archival-ts-"));
  const project = join(root, "project");
  const goalRoot = join(root, "goals", GOAL);
  const runsRoot = join(goalRoot, "runs");
  const loopxDir = join(project, ".loopx");
  await mkdir(runsRoot, {recursive: true});
  await mkdir(loopxDir, {recursive: true});

  const registryPath = join(loopxDir, "registry.json");
  const registryPayload: JsonObject = {
    common_runtime_root: root,
    goals: [{
      id: GOAL,
      title: "Archival Fixture",
      repo: project,
      status: "active",
      coordination: {registered_agents: [AGENT, PEER]},
    }],
  };
  const registryRaw = JSON.stringify(registryPayload, null, 2);
  await writeFile(registryPath, registryRaw, "utf8");
  const registrySha = createHash("sha256").update(registryRaw, "utf8").digest("hex");

  const eventLog = goalRolloutEventLogPath(root, GOAL);
  await mkdir(dirname(eventLog), {recursive: true});
  await writeFile(
    eventLog,
    events.length ? events.map((ev) => JSON.stringify(ev)).join("\n") + "\n" : "",
    "utf8",
  );
  const indexPath = join(runsRoot, "index.jsonl");
  await writeFile(
    indexPath,
    runs.length ? runs.map((row) => JSON.stringify(row)).join("\n") + "\n" : "",
    "utf8",
  );

  async function invokeArchival(params: {
    todoId?: string;
    replanObligationId?: string;
    turnInstanceId: string;
    trigger: "auto_stale_turn" | "explicit_archive";
    observedAt?: string;
    dryRun?: boolean;
  }) {
    const identity = settlementIdentity({
      goal_id: GOAL,
      agent_id: AGENT,
      ...(params.todoId ? {todo_id: params.todoId} : {}),
      ...(params.replanObligationId ? {replan_obligation_id: params.replanObligationId} : {}),
      turn_instance_id: params.turnInstanceId,
    });
    const maintenanceLock = shadowMaintenanceLockPath(root, GOAL);
    const lockTargets = [maintenanceLock, eventLog, indexPath, registryPath];
    const acquired = [];
    for (const target of lockTargets) {
      const claim = await acquireFileMutationLock(target);
      acquired.push({target, claim});
    }
    try {
      return await commitSideEffectFreeTurnArchival({
        schema_version: SIDE_EFFECT_FREE_ARCHIVAL_COMMIT_SCHEMA,
        archive_unsettled_turn: true,
        dry_run: params.dryRun ?? false,
        runtime_root: root,
        identity: settlementIdentityPayload(identity),
        registry_source: {
          path: registryPath,
          sha256: registrySha,
          payload: registryPayload,
          lifetime_sources: [],
        },
        locks: acquired.map(({target, claim}) => ({
          target,
          pid: process.pid,
          token: claim.token,
        })),
        trigger: params.trigger,
        observed_at: params.observedAt ?? "2026-12-10T10:00:00.000000+00:00",
      });
    } finally {
      for (const {target, claim} of [...acquired].reverse()) {
        await releaseFileMutationLock(target, claim.token, null, true);
      }
    }
  }

  return {
    root,
    project,
    goalRoot,
    runsRoot,
    indexPath,
    eventLog,
    registryPath,
    invokeArchival,
    preflight: (observedAt?: string) => preflightPriorHostTurnCloseout({
      schema_version: PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_REQUEST_SCHEMA,
      runtime_root: root, goal_id: GOAL, agent_id: AGENT, exclude_turn_instance_id: "current",
      ...(observedAt === undefined ? {} : {observed_at: observedAt}),
    }),
    close: () => rm(root, {recursive: true, force: true}),
  };
}

function todoReceipt(turn: string, todoId: string, recordedAt = "2026-12-10T01:00:00Z"): JsonObject {
  const id = settlementIdentity({goal_id: GOAL, agent_id: AGENT, todo_id: todoId, turn_instance_id: turn});
  return {
    schema_version: "loopx_rollout_event_v0",
    event_id: `ev-${turn}`,
    event_kind: "quota_should_run",
    goal_id: GOAL,
    agent_id: AGENT,
    todo_id: todoId,
    run_id: turn,
    recorded_at: recordedAt,
    status: "normal_run",
    details: {
      todo_id: todoId,
      settlement_effect_id: id.effect_id,
      closeout_required: true,
    },
  };
}

test("explicit archival closes side-effect-free todo and replan Turns idempotently without debit", async () => {
  const replanId = `replan-${"a".repeat(16)}`;
  const replanIdentity = settlementIdentity({
    goal_id: GOAL, agent_id: AGENT, replan_obligation_id: replanId, turn_instance_id: "turn-replan",
  });
  const fx = await setupLegacyFixture([
    todoReceipt("turn-todo", "todo_alpha"),
    {
      schema_version: "loopx_rollout_event_v0",
      event_id: "ev-turn-replan",
      event_kind: "quota_should_run",
      goal_id: GOAL,
      agent_id: AGENT,
      run_id: "turn-replan",
      recorded_at: "2026-12-10T02:00:00Z",
      status: "autonomous_replan_required",
      details: {
        replan_obligation_id: replanId,
        semantic_replan_obligation_id: replanId,
        settlement_effect_id: replanIdentity.effect_id,
        closeout_required: true,
      },
    },
  ]);
  try {
    const pre = await fx.preflight();
    assert.equal(pre.status, "candidate");
    assert.deepEqual(pre.archival_eligibility, {
      side_effect_free: true,
      prior_recorded_at: "2026-12-10T02:00:00Z",
    });

    const preview = await fx.invokeArchival({
      replanObligationId: replanId,
      turnInstanceId: "turn-replan",
      trigger: "explicit_archive",
      dryRun: true,
    });
    assert.equal(preview.ok, true);
    assert.equal(preview.dry_run, true);
    assert.equal(preview.appended, false);
    assert.equal(preview.would_close_without_spend, true);
    assert.equal((await readFile(fx.indexPath, "utf8")).trim(), "");

    const firstReplan = await fx.invokeArchival({
      replanObligationId: replanId,
      turnInstanceId: "turn-replan",
      trigger: "explicit_archive",
    });
    assert.equal(firstReplan.ok, true);
    assert.equal(firstReplan.appended, true);
    assert.equal(firstReplan.idempotent_replay, false);
    assert.equal(firstReplan.replay_phase, "settled");
    assert.equal((firstReplan.settlement_progress as JsonObject).closeout_kind, "typed_blocked_writeback_no_spend");
    assert.equal(existsSync(String(firstReplan.json_path)), true);
    assert.equal(existsSync(String(firstReplan.markdown_path)), true);

    const replayReplan = await fx.invokeArchival({
      replanObligationId: replanId,
      turnInstanceId: "turn-replan",
      trigger: "explicit_archive",
    });
    assert.equal(replayReplan.ok, true);
    assert.equal(replayReplan.appended, false);
    assert.equal(replayReplan.idempotent_replay, true);

    // Next candidate is now turn-todo; archive it too.
    const nextPre = await fx.preflight();
    assert.equal((nextPre.candidate as JsonObject).prior_turn_instance_id, "turn-todo");

    const firstTodo = await fx.invokeArchival({
      todoId: "todo_alpha",
      turnInstanceId: "turn-todo",
      trigger: "explicit_archive",
    });
    assert.equal(firstTodo.ok, true);
    assert.equal(firstTodo.appended, true);
    assert.equal(firstTodo.replay_phase, "settled");

    const cleared = await fx.preflight();
    assert.equal(cleared.status, "none");
  } finally {
    await fx.close();
  }
});

test("auto_stale_turn enforces 4h (TTL + 1h) staleness threshold and rejects side-effectful Turns", async () => {
  const freshFx = await setupLegacyFixture([
    todoReceipt("turn-fresh", "todo_alpha", "2026-12-10T09:50:00Z"),
  ]);
  try {
    const turn = {todoId: "todo_alpha", turnInstanceId: "turn-fresh", trigger: "auto_stale_turn" as const};
    const atExpiry = "2026-12-10T21:50:00.000000+08:00";
    const preflight = async (observedAt: string) => {
      const result = await freshFx.preflight(observedAt);
      return (result.archival_eligibility as JsonObject).auto_stale_turn;
    };
    assert.equal(await preflight("2026-12-10T13:50:00"), undefined);
    for (const observedAt of ["2026-12-10T10:00:00Z", "2026-12-10T12:50:02Z", "2026-12-10T13:49:59.999999Z"]) {
      assert.equal(await preflight(observedAt), false);
      await assert.rejects(() => freshFx.invokeArchival({...turn, observedAt}), /active cooldown window/);
    }
    assert.equal(await preflight(atExpiry), true);
    // A clock rollback after preflight must still block the locked commit.
    await assert.rejects(() => freshFx.invokeArchival({...turn, observedAt: "2026-12-10T13:49:59Z"}), /active cooldown window/);
    const staleAccepted = await freshFx.invokeArchival({...turn, observedAt: atExpiry});
    assert.equal(staleAccepted.ok, true);
    assert.equal(staleAccepted.replay_phase, "settled");
  } finally {
    await freshFx.close();
  }

  // Writeback present -> reject archival so owed quota spend cannot be erased.
  const id = settlementIdentity({goal_id: GOAL, agent_id: AGENT, todo_id: "todo_alpha", turn_instance_id: "turn-paid"});
  const writebackFx = await setupLegacyFixture(
    [
      todoReceipt("turn-paid", "todo_alpha"),
      {
        schema_version: "loopx_rollout_event_v0",
        event_id: "ev-wb",
        event_kind: "refresh_state",
        goal_id: GOAL,
        agent_id: AGENT,
        run_id: "turn-paid",
        details: {settlement_effect_id: id.effect_id},
      },
    ],
    [{
      classification: "validated_progress",
      delivery_outcome: "outcome_progress",
      goal_id: GOAL,
      agent_id: AGENT,
      todo_id: "todo_alpha",
      turn_instance_id: "turn-paid",
      settlement_identity: settlementIdentityPayload(id),
    }],
  );
  try {
    const pre = await writebackFx.preflight("2026-12-12T09:50:00Z");
    assert.equal((pre.archival_eligibility as JsonObject).side_effect_free, false);
    assert.equal((pre.archival_eligibility as JsonObject).auto_stale_turn, false);
    await assert.rejects(
      () => writebackFx.invokeArchival({
        todoId: "todo_alpha",
        turnInstanceId: "turn-paid",
        trigger: "explicit_archive",
      }),
      /existing writeback, spend, completion, or supersede effects/,
    );
  } finally {
    await writebackFx.close();
  }
});

test("archival rejects active dispatch journals, foreign active leases, and tampered rows", async () => {
  // Only a verified stop proves a recorded dispatch left no pending effects.
  const dispatchId = settlementIdentity({
    goal_id: GOAL, agent_id: AGENT, todo_id: "todo_alpha", turn_instance_id: "turn-dispatch",
  });
  const dispatchDigest = "a".repeat(64);
  const dispatchKey = `sha256:${dispatchDigest}`;
  const receipt = todoReceipt("turn-dispatch", "todo_alpha");
  const dispatchFx = await setupLegacyFixture([
    {...receipt, details: {...receipt.details as JsonObject, host_dispatch_turn_key: dispatchKey}},
    {...receipt, event_id: "ev-later-guard"},
  ]);
  try {
    const turnsDir = join(dispatchFx.root, "goals", GOAL, "turns");
    await mkdir(turnsDir, {recursive: true});
    const turn = {todoId: "todo_alpha", turnInstanceId: "turn-dispatch"};
    const check = async (eligible = false) => {
      const pre = await dispatchFx.preflight("2026-12-10T10:00:00Z");
      assert.equal(pre.status, "candidate");
      assert.equal((pre.archival_eligibility as JsonObject).side_effect_free, eligible);
      assert.equal((pre.archival_eligibility as JsonObject).auto_stale_turn, eligible);
    };
    await assert.rejects(() => dispatchFx.invokeArchival({...turn, trigger: "auto_stale_turn"}), /verify.*dispatch journal/);
    await check();
    const path = join(turnsDir, `${dispatchDigest}.json`);
    const journal = {
      schema_version: "loopx_turn_journal_v0",
      goal_id: GOAL,
      turn_key: dispatchKey,
      status: "in_progress",
      completed_phases: ["host_execute"],
      plan: {
        turn_envelope: {
          goal_id: GOAL,
          agent_id: AGENT,
          action: {selected_todo: {todo_id: "todo_alpha"}},
          boundary: {available_capabilities: []},
        },
        transaction: {
          turn_key: dispatchKey,
          turn_instance_id: "turn-dispatch",
          settlement_plan: {
            schema_version: "quota_settlement_plan_v1",
            identity: settlementIdentityPayload(dispatchId),
          },
        },
      },
    };
    await writeFile(path, JSON.stringify(journal));
    await check();
    await assert.rejects(() => dispatchFx.invokeArchival({...turn, trigger: "explicit_archive"}), /active unstopped dispatch journal/);
    journal.status = "stopped";
    journal.completed_phases.push("typed_result", "validation");
    await writeFile(path, JSON.stringify(journal));
    await check(true);

    // A positive preflight is not authority to commit after journal loss.
    await writeFile(path, "{");
    await assert.rejects(() => dispatchFx.invokeArchival({...turn, trigger: "explicit_archive"}), /verify.*dispatch journal/);
    await check();
    assert.equal(await readFile(dispatchFx.indexPath, "utf8"), "");
    await writeFile(path, JSON.stringify(journal));
    assert.equal((await dispatchFx.invokeArchival({...turn, trigger: "auto_stale_turn"})).replay_phase, "settled");
  } finally {
    await dispatchFx.close();
  }

  // 2. Foreign active hard_lease blocks archival.
  const leaseFx = await setupLegacyFixture([todoReceipt("turn-lease", "todo_alpha")]);
  try {
    const authDir = join(leaseFx.root, "authority");
    const fileDir = join(authDir, "file-v0");
    await mkdir(fileDir, {recursive: true});
    const store = new FileAuthorityStore(fileDir, GOAL);
    const idResult = await store.storeIdentity();
    assert.equal(idResult.status, "available");
    const commitResult = await store.commitAuthority({
      expected_provider_revision: null,
      operation_id: "seed-foreign-lease",
      events: [],
      next_projection: {
        schema_version: "loopx_coordination_authority_v0",
        goal_id: GOAL,
        handoff_mode: "hard_lease",
        todos: [{
          todo_id: "todo_alpha", role: "agent", status: "open", done: false,
          archive_state: "active", task_class: "advancement_task", claimed_by: PEER,
        }],
        leases: [{
          schema_version: "task_lease_v0",
          goal_id: GOAL,
          todo_id: "todo_alpha",
          owner: PEER,
          status: "active",
          version: 1,
          lease_epoch: 1,
          idempotency_key: "foreign-key",
          acquired_at: "2026-12-10T09:55:00Z",
          updated_at: "2026-12-10T09:55:00Z",
          expires_at: "2099-01-01T00:00:00Z",
        }],
      },
      receipts: [],
    });
    assert.equal(commitResult.status, "applied");
    const markerDigest = createHash("sha256").update(GOAL).digest("hex");
    await writeFile(join(authDir, `provider-${markerDigest}.json`), JSON.stringify({
      schema_version: "loopx_local_authority_provider_v0",
      provider: "file",
      goal_id: GOAL,
      store_identity: idResult.store_identity,
    }), "utf8");
    await assert.rejects(
      () => leaseFx.invokeArchival({
        todoId: "todo_alpha",
        turnInstanceId: "turn-lease",
        trigger: "explicit_archive",
      }),
      /another agent holds an active task lease/,
    );
  } finally {
    await leaseFx.close();
  }

  // 3. Tampered index row fails closed on settlement readback.
  const tamperFx = await setupLegacyFixture([todoReceipt("turn-tamper", "todo_alpha")]);
  try {
    const committed = await tamperFx.invokeArchival({
      todoId: "todo_alpha",
      turnInstanceId: "turn-tamper",
      trigger: "explicit_archive",
    });
    assert.equal(committed.replay_phase, "settled");
    const rawRow = JSON.parse((await readFile(tamperFx.indexPath, "utf8")).trim()) as JsonObject;
    (rawRow.side_effect_free_turn_archival as JsonObject).trigger = "auto_stale_turn";
    await writeFile(tamperFx.indexPath, JSON.stringify(rawRow) + "\n", "utf8");
    await assert.rejects(
      () => readQuotaSettlement({
        schema_version: "loopx_quota_settlement_readback_request_v0",
        runtime_root: tamperFx.root,
        goal_id: GOAL,
        agent_id: AGENT,
        todo_id: "todo_alpha",
        turn_instance_id: "turn-tamper",
        infer_turn_instance_id: false,
        allow_unbound_binding: false,
      }),
      /archival receipt differs from original admission/,
    );
  } finally {
    await tamperFx.close();
  }
});

test("a different Goal instance's dispatch cannot veto an otherwise clean legacy Turn", async () => {
  const current = todoReceipt("shared-turn", "todo_current");
  const fixture = await setupLegacyFixture([
    {...current, event_id: "retired-dispatch",
      goal_ref: {goal_id: GOAL, goal_instance_id: "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
      details: {...current.details as JsonObject, host_dispatch_turn_key: "sha256:" + "a".repeat(64)}},
    current,
  ]);
  try {
    const guard = await fixture.preflight("2026-12-10T10:00:00Z");
    assert.equal((guard.archival_eligibility as JsonObject).auto_stale_turn, true);
    const result = await fixture.invokeArchival({
      turnInstanceId: "shared-turn", todoId: "todo_current", trigger: "explicit_archive",
    });
    assert.equal(result.appended, true);
    assert.equal(result.replay_phase, "settled");
  } finally {
    await fixture.close();
  }
});
