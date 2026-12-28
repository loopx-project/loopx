import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";

import { EffectRuntimeConflictError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  acquireFileMutationLock,
  releaseFileMutationLock,
} from "../../loopx/control_plane/effect_runtime_io.ts";
import { commitTurnJournal, confirmTurnJournal } from "../../loopx/control_plane/turn_driver/turn_journal_effects.ts";
import { interpretTurnJournal } from "../../loopx/control_plane/turn_driver/turn_journal.ts";
import { advanceControllerInput, projectControllerInput, queueControllerInput } from "../../loopx/control_plane/turn_driver/controller_input.ts";

const turnKey = `sha256:${"a".repeat(64)}`;
const todoId = "todo_fixture0001";
const instanceA = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const instanceB = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const phases = [
  "host_execute",
  "typed_result",
  "validation",
  "durable_writeback",
  "quota_spend",
  "scheduler_apply",
  "scheduler_ack",
] as const;

function effectId(agentId = "fixture-agent", key = turnKey): string {
  return `fixture-goal:${agentId}:${todoId}:${key}`;
}

function journal(
  status = "in_progress",
  completedPhases: readonly string[] = [],
  agentId = "fixture-agent",
  key = turnKey,
): Record<string, unknown> {
  return {
    schema_version: "loopx_turn_journal_v0",
    goal_id: "fixture-goal",
    turn_key: key,
    status,
    completed_phases: [...completedPhases],
    plan: {
      turn_envelope: {
        goal_id: "fixture-goal",
        agent_id: agentId,
        action: { selected_todo: { todo_id: todoId } },
      },
      transaction: {
        turn_key: key,
        settlement_plan: {
          schema_version: "quota_settlement_plan_v1",
          identity: {
            schema_version: "quota_settlement_identity_v0",
            effect_id: effectId(agentId, key),
            goal_id: "fixture-goal",
            agent_id: agentId,
            todo_id: todoId,
            turn_instance_id: key,
          },
        },
      },
    },
  };
}

function sourceJournal(
  goalInstanceId: string,
  key: string,
  completedPhases: readonly string[] = [],
): Record<string, unknown> {
  const snapshot = journal("in_progress", completedPhases, "fixture-agent", key);
  const plan = snapshot.plan as Record<string, unknown>;
  const goalRef = {
    goal_id: "fixture-goal",
    goal_instance_id: goalInstanceId,
  };
  plan.goal_ref = goalRef;
  (plan.transaction as Record<string, unknown>).goal_ref = goalRef;
  return snapshot;
}

test("sparse journal numbers survive publication, replay and existing guards", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-source-"));
  const path = join(root, "turn.json");
  try {
    const snapshot = {...journal(), source: [1, -0, 2 ** 60], literal: "1.0 and 1152921504606846977"};
    const source_number_tokens = [
      [["source", 0], "1.0"], [["source", 1], "-0.0"], [["source", 2], "1152921504606846977"],
    ];
    const written = await commitTurnJournal({path, journal: snapshot, source_number_tokens, expected_effect_id: effectId()});
    assert.equal(written.appended, true);
    const encoded = await readFile(path, "utf8");
    assert.match(encoded, /1\.0,\n\s+-0\.0,\n\s+1152921504606846977/);
    assert.equal(JSON.parse(encoded).literal, snapshot.literal);
    assert.ok(!encoded.includes("source_number_tokens"));
    const replay = await commitTurnJournal({path, journal: snapshot, source_number_tokens});
    assert.equal(replay.replayed, true);
    assert.equal(replay.operation_id, written.operation_id);
    await assert.rejects(commitTurnJournal({path, journal: journal("committed", phases)}),
      /skip transaction checkpoints/);
    await assert.rejects(commitTurnJournal({path: join(root, "scoped.json"),
      journal: sourceJournal(instanceA, turnKey), source_number_tokens: []}), /require source admission/);
    await assert.rejects(commitTurnJournal({path, journal: snapshot, source_number_tokens, expected_effect_id: "other-effect"}),
      /expected settlement effect/);
    assert.equal(await readFile(path, "utf8"), encoded);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

for (const tokens of [null, {}, [[[], "1"]], [[["missing"], "1"]],
  [[["source"], "2"]], [[["source"], "NaN"]], [[["source"], "01"]],
  [[["source"], "1"], [["source"], "1.0"]], [[["literal"], "1"]],
  [[["rows", "0"], "1.0"]], [[["source"], "-0.0"]]]) {
  test(`journal rejects invalid numeric metadata without writing: ${JSON.stringify(tokens)}`, async () => {
    const root = await mkdtemp(join(tmpdir(), "loopx-journal-invalid-"));
    const path = join(root, "turn.json");
    try {
      await assert.rejects(commitTurnJournal({path,
        journal: {...journal(), source: 1, literal: "1", rows: [1]}, source_number_tokens: tokens}),
      /context source number token/);
      await assert.rejects(readFile(path), {code: "ENOENT"});
    } finally {
      await rm(root, {recursive: true, force: true});
    }
  });
}

test("ordinary object journals retain native bytes and operation identity with no numeric metadata", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-native-"));
  try {
    const snapshot = journal(), path = join(root, "turn.json");
    const initial = await commitTurnJournal({path, journal: snapshot});
    const replay = await commitTurnJournal({path, journal: snapshot, source_number_tokens: []});
    assert.equal(await readFile(path, "utf8"), JSON.stringify(snapshot, null, 2) + "\n");
    assert.equal(replay.operation_id, initial.operation_id);
    assert.equal(replay.replayed, true);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("native role observations stay distinct and append-only in the original Host attempt", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-roles-"));
  const path = join(root, "turn.json");
  try {
    const snapshot = journal();
    const plan = snapshot.plan as Record<string, unknown>;
    const host = {
      kind: "codex-cli", execution_mode: "isolated-headless", codex_role_preview: "a".repeat(64),
    };
    const continuation = {
      ...host, codex_role_native_profile: "b".repeat(64), codex_role_predecessor: "sha256:" + "c".repeat(64),
    };
    plan.host = continuation;
    await assert.rejects(commitTurnJournal({path, journal: snapshot}), /codex_role_observation_invalid/);
    plan.host = {...continuation, codex_role_creation_binding: "d".repeat(64), codex_role_predecessor: snapshot.turn_key};
    await assert.rejects(commitTurnJournal({path, journal: snapshot}), /codex_role_observation_invalid/);
    plan.host = {...continuation, codex_role_creation_binding: "d".repeat(64)};
    snapshot.host_attempt_count = 1;
    const observation = (sessions: Record<string, string>, attempt = 1) => ({
      ...snapshot, codex_role_observation: {attempt, sessions},
    });
    await commitTurnJournal({path, journal: observation({controller: "control"})});
    await assert.rejects(commitTurnJournal({path,
      journal: observation({controller: "control", worker: "control"})}), /codex_role_observation_invalid/);
    await commitTurnJournal({path, journal: observation({controller: "control", worker: "work"})});
    const original = await readFile(path, "utf8");
    await assert.rejects(commitTurnJournal({path, journal: observation({controller: "control"})}), /immutable/);
    await assert.rejects(commitTurnJournal({path,
      journal: observation({controller: "replacement", worker: "work"})}), /immutable/);
    await assert.rejects(commitTurnJournal({path,
      journal: observation({controller: "control", worker: "work"}, 2)}), /codex_role_observation_invalid/);
    assert.equal(await readFile(path, "utf8"), original);
    const both = observation({controller: "control", worker: "work"});
    const delivery = (digest: string, workerDigest?: string) => ({
      ...both, codex_role_observation: {
        ...both.codex_role_observation, controller_input_sha256: digest,
        ...(workerDigest ? {worker_input_sha256: workerDigest} : {}),
      },
    });
    await assert.rejects(commitTurnJournal({path, journal: delivery("unbound")}), /codex_role_observation_invalid/);
    await commitTurnJournal({path, journal: delivery("a".repeat(64))});
    await commitTurnJournal({path, journal: delivery("b".repeat(64))});
    await assert.rejects(commitTurnJournal({path, journal: both}), /Controller delivery can only advance/);
    const observed = delivery("c".repeat(64), "e".repeat(64));
    await commitTurnJournal({path, journal: observed});
    await assert.rejects(commitTurnJournal({path, journal: delivery("c".repeat(64), "f".repeat(64))}),
      /delivery digests must advance together/);
    await assert.rejects(commitTurnJournal({path, journal: delivery("d".repeat(64), "e".repeat(64))}),
      /delivery digests must advance together/);
    const usage = (token_usage: Record<string, unknown>) => ({
      ...observed, codex_role_observation: {...observed.codex_role_observation, token_usage},
    });
    const counters = {input_tokens: 10, output_tokens: 3, cached_input_tokens: 4};
    await assert.rejects(commitTurnJournal({path, journal: usage({other: counters})}), /codex_role_observation_invalid/);
    await assert.rejects(commitTurnJournal({path, journal: usage({controller: {...counters, cached_input_tokens: 11}})}),
      /codex_role_observation_invalid/);
    await assert.rejects(commitTurnJournal({path, journal: usage({controller: {...counters, input_tokens: 2 ** 53}})}),
      /codex_role_observation_invalid/);
    const sealed = usage({controller: counters});
    await commitTurnJournal({path, journal: sealed});
    await assert.rejects(commitTurnJournal({path, journal: {...sealed, codex_role_observation: {
      ...sealed.codex_role_observation, worker_input_sha256: "f".repeat(64),
    }}}), /Final native role usage and session observations are immutable/);
    await assert.rejects(commitTurnJournal({path, journal: usage({controller: {...counters, output_tokens: 4}})}),
      /Final native role usage and session observations are immutable/);
    await assert.rejects(commitTurnJournal({path, journal: observed}), /Final native role usage and session observations are immutable/);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("native calls keep the input identity until that role returns", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-native-call-"));
  const path = join(root, "turn.json");
  try {
    const snapshot = journal();
    (snapshot.plan as Record<string, unknown>).host = {
      kind: "codex-cli", execution_mode: "isolated-headless", codex_role_preview: "a".repeat(64),
    };
    const controller = {sequence: 1, input_sha256: "b".repeat(64), returned: false};
    const worker = {sequence: 1, input_sha256: "c".repeat(64), returned: false};
    const returned = {...controller, returned: true};
    const observation = (native_calls: Record<string, unknown>, sessions: Record<string, string> = {}) => ({
      ...snapshot, host_attempt_count: 1, codex_role_observation: {attempt: 1, sessions, native_calls},
    });
    await assert.rejects(commitTurnJournal({path, journal: observation({controller})}), /new Turn journal/);
    await commitTurnJournal({path, journal: snapshot});
    await commitTurnJournal({path, journal: observation({controller})});
    const confirmed = {controller: "control"};
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: {...controller, input_sha256: "d".repeat(64)},
    }, confirmed)}), /cannot replace or skip/);
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: {...controller, sequence: 2},
    }, confirmed)}), /codex_role_observation_invalid/);
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: returned, worker,
    }, confirmed)}), /previous role's durable return/);
    await commitTurnJournal({path, journal: observation({controller: returned}, confirmed)});
    await commitTurnJournal({path, journal: observation({controller: returned, worker}, confirmed)});
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: returned, worker: {...worker, returned: true},
    }, confirmed)}), /codex_role_observation_invalid/);
    const both = {...confirmed, worker: "work"};
    const workerReturned = {...worker, returned: true};
    const nextController = {...controller, sequence: 2, input_sha256: "d".repeat(64)};
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: nextController, worker: workerReturned,
    }, both)}), /previous role's durable return/);
    await commitTurnJournal({path, journal: observation({controller: returned, worker: workerReturned}, both)});
    await commitTurnJournal({path, journal: observation({
      controller: nextController, worker: workerReturned,
    }, both)});
    const correction = {sequence: 3, input_sha256: "e".repeat(64), returned: false, receipt_correction: true};
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: correction, worker: workerReturned,
    }, both)}), /cannot replace or skip/);
    await commitTurnJournal({path, journal: observation({
      controller: {...nextController, returned: true}, worker: workerReturned,
    }, both)});
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: {sequence: 3, input_sha256: correction.input_sha256, returned: false}, worker: workerReturned,
    }, both)}), /codex_role_observation_invalid/);
    await commitTurnJournal({path, journal: observation({
      controller: correction, worker: workerReturned,
    }, both)});
    await commitTurnJournal({path, journal: observation({
      controller: {...correction, returned: true}, worker: workerReturned,
    }, both)});
    await assert.rejects(commitTurnJournal({path, journal: observation({
      controller: {...correction, sequence: 4}, worker: workerReturned,
    }, both)}), /codex_role_observation_invalid/);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("original Controller inbox preserves legacy, ordering, capacity and exactly-once reservation", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-controller-input-"));
  const path = join(root, "goals", "fixture-goal", "turns", `${turnKey.slice(7)}.json`);
  try {
    const plan = journal();
    (plan.plan as Record<string, unknown>).host = {
      kind: "codex-cli", execution_mode: "isolated-headless", codex_role_preview: "a".repeat(64),
      codex_role_native_profile: "b".repeat(64), codex_role_creation_binding: "c".repeat(64), codex_role_operator_input: true,
    };
    const controller = {sequence: 1, input_sha256: "d".repeat(64), returned: false};
    const worker = {sequence: 1, input_sha256: "e".repeat(64), returned: false};
    const retained = (native_calls: Record<string, unknown>, sessions: Record<string, string>) => ({
      ...plan, host_attempt_count: 1, codex_role_observation: {attempt: 1, sessions, native_calls},
    });
    await commitTurnJournal({path, journal: plan});
    await commitTurnJournal({path, journal: retained({controller}, {})});
    const returned = {...controller, returned: true};
    await commitTurnJournal({path, journal: retained({controller: returned}, {controller: "original"})});
    await commitTurnJournal({path, journal: retained({controller: returned, worker}, {controller: "original", worker: "worker"})});
    const registry = join(root, "registry.json");
    const registryBytes = JSON.stringify({goals: [{id: "fixture-goal"}]});
    await writeFile(registry, registryBytes);
    const submit = {runtime_root: root, turn_key: turnKey, goal_id: "fixture-goal", agent_id: "fixture-agent",
      registry_source: {path: registry, sha256: createHash("sha256").update(registryBytes).digest("hex")},
      controller_session_id: "original", worker_sequence: 1, operation_id: "input-id", text: "Use revision three"};
    await assert.rejects(queueControllerInput({...submit, worker_sequence: 2}), /Worker call changed/);
    const receipts = await Promise.all([queueControllerInput(submit), queueControllerInput(submit)]);
    assert.deepEqual(receipts.map(value => value.replayed).sort(), [false, true]);
    await assert.rejects(queueControllerInput({...submit, text: "conflicting input"}), /different content/);
    const inputPath = join(dirname(path), "controller-input", `${turnKey.slice(7)}.json`);
    const legacy = JSON.stringify({schema_version: "loopx_controller_input_v0", turn_key: turnKey, attempt: 1,
      worker_sequence: 1, operation_id: "input-id", text: "Use revision three", received_at: "2026-12-03T00:00:00Z"});
    await writeFile(inputPath, legacy);
    const execution = {journal_path: path, turn_key: turnKey, worker_sequence: 1};
    const lost = {...submit, controller_execution_lost: true};
    await assert.rejects(queueControllerInput({...lost, operation_id: "after-executor-loss"}), /Worker call changed/);
    assert.equal((await queueControllerInput(lost)).replayed, true);
    assert.equal(await readFile(inputPath, "utf8"), legacy);
    const next = Array.from({length: 4}, (_, index) => ({...submit,
      operation_id: `question-${index}`, text: `Question ${index}`}));
    for (const item of next) assert.equal((await queueControllerInput(item)).replayed, false);
    await assert.rejects(queueControllerInput({...submit, operation_id: "overflow"}), /capacity reached/);
    assert.equal((await projectControllerInput(execution)).has_capacity, false);
    assert.equal((await queueControllerInput(next[3])).replayed, true);
    assert.deepEqual(await advanceControllerInput(execution), {input: {operation_id: "input-id", text: "Use revision three"}});
    // An unconfirmed native call cannot be sent again or let a later item leapfrog it.
    assert.deepEqual(await advanceControllerInput(execution), {input: null});
    await assert.rejects(advanceControllerInput({...execution, operation_id: "other", answer: "wrong"}), /reserved input/);
    await advanceControllerInput({...execution, operation_id: "input-id", answer: "Revision three is pending"});
    await advanceControllerInput({...execution, operation_id: "input-id", answer: "Revision three is pending"});
    await assert.rejects(advanceControllerInput({...execution, operation_id: "input-id", answer: "different"}), /reserved input/);
    const projected = await projectControllerInput(execution);
    assert.deepEqual(projected.input, {operation_id: "input-id", worker_sequence: 1, dispatched: true, answer: "Revision three is pending"});
    assert.equal(projected.has_capacity, true);
    const inputs = projected.inputs as {operation_id: string; text?: string}[];
    assert.deepEqual(inputs.map(input => input.operation_id), [submit.operation_id, ...next.map(item => item.operation_id)]);
    assert.ok(inputs.every(input => input.text === undefined));
    await commitTurnJournal({path, journal: retained({controller: returned, worker: {...worker, returned: true}},
      {controller: "original", worker: "worker"})});
    await assert.rejects(queueControllerInput({...submit, operation_id: "too-late"}), /Worker call changed/);
    for (const item of next) {
      assert.deepEqual(await advanceControllerInput(execution), {input: {operation_id: item.operation_id, text: item.text}});
      await advanceControllerInput({...execution, operation_id: item.operation_id, answer: "Seen"});
    }
    assert.deepEqual(await advanceControllerInput(execution), {input: null});
    assert.equal((await queueControllerInput(submit)).replayed, true);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("numeric source differences are not mistaken for replay or immutable-plan equality", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-number-identity-"));
  try {
    const snapshot = journal(), path = join(root, "turn.json");
    (snapshot.plan as Record<string, unknown>).measurement = 1;
    const initial = await commitTurnJournal({path, journal: snapshot,
      source_number_tokens: [[["plan", "measurement"], "1.0"]]});
    await assert.rejects(commitTurnJournal({path, journal: snapshot}), /plan is immutable/);
    const before = await readFile(path, "utf8");
    assert.match(before, /"measurement": 1\.0/);
    const changed = {...snapshot, measurement: 1};
    const next = await commitTurnJournal({path, journal: changed,
      source_number_tokens: [[["plan", "measurement"], "1.0"], [["measurement"], "1.0"]]});
    assert.equal(next.appended, true);
    assert.notEqual(next.operation_id, initial.operation_id);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("missing raw-number support fails before writing and leaves ordinary objects available", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-number-support-"));
  const descriptor = Object.getOwnPropertyDescriptor(JSON, "rawJSON");
  try {
    Object.defineProperty(JSON, "rawJSON", {value: undefined, configurable: true});
    const path = join(root, "source.json");
    await assert.rejects(commitTurnJournal({path, journal: {...journal(), value: 1},
      source_number_tokens: [[["value"], "1.0"]]}), /requires JSON.rawJSON/);
    await assert.rejects(readFile(path), {code: "ENOENT"});
    assert.equal((await commitTurnJournal({path: join(root, "native.json"), journal: journal()})).ok, true);
  } finally {
    if (descriptor) Object.defineProperty(JSON, "rawJSON", descriptor);
    else Reflect.deleteProperty(JSON, "rawJSON");
    await rm(root, {recursive: true, force: true});
  }
});

function sourceGuardPath(registryPath: string, goalId: string): string {
  const alias = createHash("sha256").update(goalId, "utf8").digest("hex");
  return join(
    dirname(registryPath),
    ".loopx",
    "lifecycle",
    "goal-instance",
    "guards",
    `${alias}.guard`,
  );
}

async function commitSource(
  path: string,
  snapshot: Record<string, unknown>,
  plannedInstanceId: string,
  currentInstanceId = plannedInstanceId,
) {
  const registryPath = join(dirname(path), "project", ".loopx", "registry.json");
  const target = sourceGuardPath(registryPath, "fixture-goal");
  const lock = await acquireFileMutationLock(target);
  try {
    return await commitTurnJournal({
      path,
      journal: snapshot,
      expected_effect_id: effectId(
        "fixture-agent",
        String(snapshot.turn_key),
      ),
      source_admission: {
        schema_version: "loopx_turn_journal_source_admission_v0",
        profile_id: "source_session_v1",
        registry_path: registryPath,
        planned_goal_ref: {
          goal_id: "fixture-goal",
          goal_instance_id: plannedInstanceId,
        },
        authority: {
          kind: "present",
          goal_ref: {
            goal_id: "fixture-goal",
            goal_instance_id: currentInstanceId,
          },
        },
        lock: {
          target,
          pid: process.pid,
          token: lock.token,
        },
      },
    });
  } finally {
    await releaseFileMutationLock(target, lock.token, null, true);
  }
}

async function withJournalPath(
  run: (path: string) => Promise<void>,
): Promise<void> {
  const directory = await mkdtemp(join(tmpdir(), "loopx-ts-journal-"));
  try {
    await run(join(directory, "turn.json"));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

async function commit(path: string, snapshot: Record<string, unknown>) {
  return await commitTurnJournal({
    path,
    journal: snapshot,
    expected_effect_id: effectId(),
  });
}

test("journal checkpoint retry is idempotent and operation-scoped", async () => {
  await withJournalPath(async (path) => {
    const snapshot = journal();
    const first = await commit(path, snapshot);
    const replay = await commit(path, snapshot);

    assert.equal(first.appended, true);
    assert.equal(first.replayed, false);
    assert.equal(replay.appended, false);
    assert.equal(replay.replayed, true);
    assert.equal(first.operation_id, replay.operation_id);
  });
});

test("contradictory settlement binding cannot create or replace a durable journal", async () => {
  await withJournalPath(async (path) => {
    const valid = journal();
    const invalid = structuredClone(valid);
    const plan = invalid.plan as Record<string, unknown>;
    const transaction = plan.transaction as Record<string, unknown>;
    const settlement = transaction.settlement_plan as Record<string, unknown>;
    Object.assign(settlement.identity as object, {
      binding_kind: "autonomous_replan", binding_id: "other-work",
    });

    await assert.rejects(commit(path, invalid), /settlement|identity/i);
    await assert.rejects(readFile(path), { code: "ENOENT" });
    await commit(path, valid);
    const before = await readFile(path, "utf8");
    await assert.rejects(commit(path, invalid), /settlement|identity/i);
    assert.equal(await readFile(path, "utf8"), before);
    assert.equal((await commit(path, valid)).replayed, true);
  });
});

test("exact GoalRef journals require source admission", async () => {
  await withJournalPath(async (path) => {
    const snapshot = sourceJournal(instanceA, turnKey);
    await assert.rejects(
      commitTurnJournal({
        path,
        journal: snapshot,
        expected_effect_id: effectId(),
      }),
      /source admission/,
    );
  });
});

test("source admission must be well formed and hold a live guard", async () => {
  await withJournalPath(async (path) => {
    const snapshot = sourceJournal(instanceA, turnKey);
    await assert.rejects(
      commitTurnJournal({
        path,
        journal: snapshot,
        expected_effect_id: effectId(),
        source_admission: {},
      }),
      /source admission is malformed/,
    );

    const registryPath = join(
      dirname(path),
      "project",
      ".loopx",
      "registry.json",
    );
    const target = sourceGuardPath(registryPath, "fixture-goal");
    const lock = await acquireFileMutationLock(target);
    await releaseFileMutationLock(target, lock.token);
    await assert.rejects(
      commitTurnJournal({
        path,
        journal: snapshot,
        expected_effect_id: effectId(),
        source_admission: {
          schema_version: "loopx_turn_journal_source_admission_v0",
          profile_id: "source_session_v1",
          registry_path: registryPath,
          planned_goal_ref: {
            goal_id: "fixture-goal",
            goal_instance_id: instanceA,
          },
          authority: {
            kind: "present",
            goal_ref: {
              goal_id: "fixture-goal",
              goal_instance_id: instanceA,
            },
          },
          lock: {
            target,
            pid: process.pid,
            token: lock.token,
          },
        },
      }),
      (error: unknown) => {
        assert.ok(error instanceof EffectRuntimeConflictError);
        assert.equal(error.code, "journal_source_admission_expired");
        return true;
      },
    );
    await assert.rejects(readFile(path), { code: "ENOENT" });
  });
});

test("source admission rejects stale Goal A without mutating A or B", async () => {
  const directory = await mkdtemp(join(tmpdir(), "loopx-ts-source-journal-"));
  const aKey = `sha256:${"a".repeat(64)}`;
  const bKey = `sha256:${"b".repeat(64)}`;
  const aPath = join(
    directory,
    "runtime",
    "goals",
    "fixture-goal",
    "turns",
    `${aKey.slice("sha256:".length)}.json`,
  );
  const bPath = join(
    directory,
    "runtime",
    "goals",
    "fixture-goal",
    "turns",
    `${bKey.slice("sha256:".length)}.json`,
  );
  try {
    const initialA = sourceJournal(instanceA, aKey);
    const first = await commitSource(aPath, initialA, instanceA);
    const replay = await commitSource(aPath, initialA, instanceA);
    assert.equal(first.appended, true);
    assert.equal(replay.replayed, true);

    const beforeA = await readFile(aPath, "utf8");
    await assert.rejects(
      commitSource(
        aPath,
        sourceJournal(instanceA, aKey, phases.slice(0, 2)),
        instanceA,
        instanceB,
      ),
      (error: unknown) => {
        assert.ok(error instanceof EffectRuntimeConflictError);
        assert.equal(error.code, "stale_goal_instance");
        return true;
      },
    );
    assert.equal(await readFile(aPath, "utf8"), beforeA);

    const currentB = sourceJournal(instanceB, bKey);
    const committedB = await commitSource(bPath, currentB, instanceB);
    assert.equal(committedB.appended, true);
    assert.deepEqual(JSON.parse(await readFile(bPath, "utf8")), currentB);
    assert.equal(await readFile(aPath, "utf8"), beforeA);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("source journal plan GoalRef copies must agree", async () => {
  await withJournalPath(async (path) => {
    const snapshot = sourceJournal(instanceA, turnKey);
    const plan = snapshot.plan as Record<string, unknown>;
    (plan.transaction as Record<string, unknown>).goal_ref = {
      goal_id: "fixture-goal",
      goal_instance_id: instanceB,
    };
    const inspection = interpretTurnJournal({
      schema_version: "loopx_turn_journal_interpretation_request_v0",
      journal: snapshot,
      goal_id: "fixture-goal",
      agent_id: "fixture-agent",
      turn_key: turnKey,
    });
    assert.ok(
      inspection.violations.includes("goal_ref_binding_mismatch"),
    );
    assert.equal(inspection.journal_consistent, false);
    await assert.rejects(
      commitSource(path, snapshot, instanceA),
      /GoalRef/,
    );
  });
});

test("legacy journals reject source admission without changing their wire", async () => {
  await withJournalPath(async (path) => {
    const snapshot = journal();
    await assert.rejects(
      commitTurnJournal({
        path,
        journal: snapshot,
        expected_effect_id: effectId(),
        source_admission: {},
      }),
      /Legacy Turn journals cannot carry source admission/,
    );
    const committed = await commit(path, snapshot);
    assert.equal(committed.appended, true);
    assert.deepEqual(JSON.parse(await readFile(path, "utf8")), snapshot);
  });
});

test("TS journal owner accepts the complete monotonic transaction", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await commit(path, journal("in_progress", phases.slice(0, 2)));
    await commit(path, journal("in_progress", phases.slice(0, 3)));

    const preparedWriteback = journal("in_progress", phases.slice(0, 3));
    preparedWriteback.effect_attempts = {
      durable_writeback: {
        status: "prepared",
        effect_ref: `${effectId()}#durable_writeback`,
      },
    };
    await commit(path, preparedWriteback);
    await commit(path, journal("in_progress", phases.slice(0, 4)));

    const preparedSpend = journal("in_progress", phases.slice(0, 4));
    preparedSpend.effect_attempts = {
      quota_spend: {
        status: "prepared",
        effect_ref: `${effectId()}#quota_spend`,
      },
    };
    await commit(path, preparedSpend);
    await commit(path, journal("in_progress", phases.slice(0, 5)));
    await commit(path, journal("scheduler_action_required", phases.slice(0, 5)));
    await commit(path, journal("committed", phases));

    assert.equal(JSON.parse(await readFile(path, "utf8")).status, "committed");
  });
});

test("new journals cannot appear after side effects", async () => {
  await withJournalPath(async (path) => {
    await assert.rejects(
      commit(path, journal("in_progress", phases.slice(0, 3))),
      /must begin in progress with no completed phases/,
    );
  });
});

test("completed phases cannot regress", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await commit(path, journal("in_progress", phases.slice(0, 2)));
    await commit(path, journal("in_progress", phases.slice(0, 3)));
    await assert.rejects(
      commit(path, journal("in_progress", phases.slice(0, 2))),
      /completed phases cannot regress or fork/,
    );
  });
});

test("completed phases cannot skip transaction checkpoints", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await assert.rejects(
      commit(path, journal("committed", phases)),
      /cannot skip transaction checkpoints/,
    );
  });
});

test("failed validation may explicitly rewind for host reinvocation", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    const failed = journal("failed", phases.slice(0, 2));
    failed.receipt = { turn_key: turnKey, failed_phase: "validation" };
    await commit(path, failed);
    await commit(path, journal("in_progress", []));

    assert.deepEqual(JSON.parse(await readFile(path, "utf8")).completed_phases, []);
  });
});

test("terminal journal tombstones are immutable", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await commit(path, journal("in_progress", phases.slice(0, 2)));
    await commit(path, journal("in_progress", phases.slice(0, 3)));
    await commit(path, journal("in_progress", phases.slice(0, 4)));
    await commit(path, journal("in_progress", phases.slice(0, 5)));
    await commit(path, journal("committed", phases));
    const changed = journal("committed", phases);
    changed.reason = "late mutation";
    await assert.rejects(commit(path, changed), /tombstones are immutable/);
  });
});

test("transaction plans are immutable within one effect", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    const changed = journal("in_progress", phases.slice(0, 2));
    const plan = changed.plan as Record<string, unknown>;
    plan.host = { kind: "changed-after-start" };
    await assert.rejects(commit(path, changed), /transaction plan is immutable/);
  });
});

test("cross-effect overwrite remains fail-closed", async () => {
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await assert.rejects(
      commitTurnJournal({ path, journal: journal("in_progress", [], "other-agent") }),
      /belongs to another settlement effect/,
    );
  });
});

test("prepared effects must use the settlement identity", async () => {
  await withJournalPath(async (path) => {
    const invalid = journal();
    invalid.effect_attempts = {
      durable_writeback: {
        status: "prepared",
        effect_ref: "another-effect#durable_writeback",
      },
    };
    await assert.rejects(
      commit(path, invalid),
      /prepared effect does not match settlement identity/,
    );
  });
});

test("inspector and writer share prepared-intent rejection and valid controls", async () => {
  const prepared = {status: "prepared", effect_ref: `${effectId()}#durable_writeback`};
  const cases = [
    {attempts: {unknown_provider_step: prepared}, code: "prepared_effect_step_unsupported"},
    {attempts: [], code: "prepared_effect_attempts_invalid"},
    {attempts: null, code: "prepared_effect_attempts_invalid"},
    {attempts: {}, code: "prepared_effect_count_invalid"},
    {attempts: {durable_writeback: prepared, quota_spend: prepared}, code: "prepared_effect_count_invalid"},
    {attempts: {durable_writeback: null}, code: "prepared_effect_identity_invalid"},
    {attempts: {durable_writeback: {...prepared, status: "committed"}}, code: "prepared_effect_identity_invalid"},
    {attempts: {durable_writeback: {...prepared, effect_ref: "foreign#durable_writeback"}}, code: "prepared_effect_identity_invalid"},
    {attempts: {quota_spend: {status: "prepared", effect_ref: `${effectId()}#quota_spend`}}, code: "prepared_effect_phase_invalid"},
  ];
  await withJournalPath(async (path) => {
    await commit(path, journal());
    await commit(path, journal("in_progress", phases.slice(0, 2)));
    await commit(path, journal("in_progress", phases.slice(0, 3)));
    const inspect = (snapshot: Record<string, unknown>) => interpretTurnJournal({
      schema_version: "loopx_turn_journal_interpretation_request_v0",
      journal: snapshot, goal_id: "fixture-goal", agent_id: "fixture-agent", turn_key: turnKey,
    });
    const before = await readFile(path, "utf8");
    for (const {attempts, code} of cases) {
      const invalid = {...journal("in_progress", phases.slice(0, 3)), effect_attempts: attempts};
      const result = inspect(invalid);
      assert.ok(result.violations.includes(code), code);
      assert.equal(result.journal_consistent, false, code);
      assert.equal(result.recovery_decision.can_continue, false, code);
      assert.equal(result.recovery_decision.reinvoke_host, false, code);
      assert.equal(result.recorded_effects.host_invoked, true, code);
      assert.equal(result.recorded_effects.state_written, null, code);
      assert.equal(result.recorded_effects.quota_spent, null, code);
      assert.deepEqual(result.effects, []);
      await assert.rejects(commit(path, invalid), /Turn journal/, code);
      assert.equal(await readFile(path, "utf8"), before, code);
    }
    assert.equal(inspect(journal("in_progress", phases.slice(0, 3))).journal_consistent, true);
    const valid = {...journal("in_progress", phases.slice(0, 3)), effect_attempts: {durable_writeback: prepared}};
    assert.equal(inspect(valid).recovery_decision.reason, "resolve_prepared_effect");
    await commit(path, valid);
    const validCloseout = {...journal("in_progress", phases.slice(0, 5)), effect_attempts: {
      terminal_closeout: {status: "prepared", effect_ref: `${effectId()}#terminal_closeout`},
    }};
    assert.equal(inspect(validCloseout).journal_consistent, true);
    const invalidTerminalStatus = {...validCloseout, status: "committed"};
    assert.ok(inspect(invalidTerminalStatus).violations.includes("prepared_effect_status_invalid"));
    await assert.rejects(commit(path, invalidTerminalStatus), /terminal state cannot retain/);
    const terminalIntent = {...journal("committed", phases), effect_attempts: {
      terminal_closeout: {status: "prepared", effect_ref: `${effectId()}#terminal_closeout`},
    }};
    assert.equal(inspect(terminalIntent).journal_consistent, false);
    await assert.rejects(commit(path, terminalIntent), /prepared effect/);
    assert.equal(inspect(journal("committed", phases)).recovery_decision.action, "return_existing");
  });
});

test("failed snapshots must name the next uncompleted phase", async () => {
  await withJournalPath(async (path) => {
    const invalid = journal("failed", phases.slice(0, 4));
    invalid.receipt = { turn_key: turnKey, failed_phase: "validation" };
    await assert.rejects(
      commit(path, invalid),
      /must name the next uncompleted phase/,
    );
  });
});

test("commitTurnJournal and confirmTurnJournal fail closed on symlinks, directories, and missing confirms", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-journal-symlink-"));
  try {
    const missing = join(root, "missing.json");
    await assert.rejects(
      confirmTurnJournal({ path: missing, journal: journal() }),
      (error: unknown) =>
        error instanceof EffectRuntimeConflictError &&
        error.code === "journal_transition_conflict",
    );

    const dirTarget = join(root, "as-dir.json");
    await mkdir(dirTarget);
    for (const op of [commitTurnJournal, confirmTurnJournal]) {
      await assert.rejects(
        op({ path: dirTarget, journal: journal() }),
        (error: unknown) =>
          error instanceof EffectRuntimeConflictError &&
          error.code === "journal_snapshot_invalid",
      );
    }

    if (process.platform !== "win32") {
      const outside = join(root, "outside.json");
      await writeFile(outside, `${JSON.stringify(journal())}\n`, "utf8");
      const liveLink = join(root, "live-link.json");
      await symlink(outside, liveLink);
      for (const op of [commitTurnJournal, confirmTurnJournal]) {
        await assert.rejects(
          op({ path: liveLink, journal: journal() }),
          (error: unknown) =>
            error instanceof EffectRuntimeConflictError &&
            error.code === "journal_snapshot_invalid",
        );
      }

      const danglingTarget = join(root, "never-created.json");
      const danglingLink = join(root, "dangling-link.json");
      await symlink(danglingTarget, danglingLink);
      for (const op of [commitTurnJournal, confirmTurnJournal]) {
        await assert.rejects(
          op({ path: danglingLink, journal: journal() }),
          (error: unknown) =>
            error instanceof EffectRuntimeConflictError &&
            error.code === "journal_snapshot_invalid",
        );
      }
      await assert.rejects(readFile(danglingTarget), { code: "ENOENT" });
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
