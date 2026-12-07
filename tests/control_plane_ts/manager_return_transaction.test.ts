import { createHash } from "node:crypto";
import { once } from "node:events";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import test from "node:test";
import { appendFile, mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { RETURN_DELIVERY_TRANSACTION, transactManagerReturnDelivery } from "../../loopx/control_plane/collaboration/return_delivery.ts";

import {enrollReturnWitness, returnWitnessPath} from "../../loopx/control_plane/collaboration/return_recovery.ts";

const id = "a".repeat(64);
const conclusionMessageId = "handoff." + createHash("sha256").update(`["${id}", "conclusion"]`).digest("hex");
const now = "2026-01-02T03:04:05.123456+00:00";
const ref = { goal_id: "research", goal_instance_id: "ginst_" + "b".repeat(32) };
const attempt = { schema_version: "manager_return_delivery_attempt_v0", provider: "lark",
  message_ref: "om_result", intent_digest: "sha256:" + "c".repeat(64),
  provider_receipt: "sha256:" + "d".repeat(64) };

async function fixture(exact: boolean, external = false, sourceId = "source:original") {
  const root = await mkdtemp(join(tmpdir(), "loopx-return-transaction-"));
  const folder = join(root, ".local", "manager-context");
  const entry: JsonObject = { request_id: id, goal_id: "research", agent_id: "worker", source_id: sourceId,
    ...(exact ? { goal_ref: ref } : {}) };
  const route = { ...entry, session_id: "session", client_turn_id: "original", channel_id: external ? "manager.external.fixture" : "manager" };
  const reply = { ...entry, decision: "adopt", phase: "conclusion", text: "Independent findings." };
  const entryPath = join(folder, "entries", "e".repeat(64), id + ".json");
  const statePath = join(folder, "replies", id, "conclusion.delivery.json");
  async function put(path: string, body: unknown) {
    await mkdir(join(path, ".."), { recursive: true });
    await writeFile(path, JSON.stringify(body));
  }
  await put(entryPath, entry);
  await put(join(folder, "roundtrips", id + ".json"), route);
  await put(join(folder, "replies", id, "conclusion.json"), reply);
  const facts: JsonObject = { entry, entry_path: entryPath, route,
    session: { session_id: "session", goal_id: "loopx-manager", channel_id: route.channel_id, status: "open" },
    turn: { turn_id: "turn", client_turn_id: "original", status: "completed" },
    grant: { source_id: entry.source_id, targets: [{ goal_id: entry.goal_id, agent_id: entry.agent_id }] },
    scope: { profile_id: exact ? "source_session_v1" : null,
      caller_goal_ref: exact ? ref : null, current_goal_ref: exact ? ref : null },
    initial_delivery: { request: entry, route, authorized_source_id: entry.source_id,
      turn: { client_turn_id: "original", status: "completed" } } };
  const command = { schema_version: RETURN_DELIVERY_TRANSACTION, runtime_root: root, request_id: id,
    result_key: "conclusion", exact, now, facts };
  return { root, folder, entryPath, statePath, facts, command, put,
    state: async () => JSON.parse(await readFile(statePath, "utf8")),
    run: (phase: string, fields: JsonObject = {}) => transactManagerReturnDelivery({ ...command, phase, ...fields }),
    close: () => rm(root, { recursive: true, force: true }) };
}

for (const exact of [false, true]) {
  test(`private return settles once and retains the original message identity (${exact})`, async () => {
    const f = await fixture(exact);
    try {
      const plan = await f.run("prepare");
      assert.equal(plan.action, "private");
      assert.match(String(plan.message_id), /^handoff\.[a-f0-9]{64}$/);
      const settled = await f.run("settle", { ...plan, outcome: { kind: "private" } });
      assert.equal(settled.processed, 1);
      assert.equal((await f.state()).status, "delivered");
      const bytes = await readFile(f.statePath);
      assert.equal((await f.run("prepare")).action, "skip");
      assert.deepEqual(await readFile(f.statePath), bytes);
    } finally { await f.close(); }
  });

  test(`a local transcript cannot confirm an external terminal return (${exact})`, async () => {
    const f = await fixture(exact, true);
    try {
      await f.put(f.statePath, {status: "delivered", delivered_at: now, ...(exact ? {goal_ref: ref} : {})});
      const damaged = await readFile(f.statePath);
      const plan = await f.run("prepare");
      assert.equal(plan.action, "skip");
      const attempted = await f.run("settle", {private_readback: {message_id: conclusionMessageId,
        turn_id: "turn", role: "agent", origin: "manager_followup", created_at: now}});
      assert.equal(attempted.processed, 0);
      assert.deepEqual(await readFile(f.statePath), damaged);
    } finally { await f.close(); }
  });

  test(`provider acceptance survives response loss and resumes by verification (${exact})`, async () => {
    const f = await fixture(exact, true);
    try {
      const plan = await f.run("prepare");
      assert.equal(plan.action, "send");
      await f.run("attempt", { ...plan, attempt });
      const resumed = await f.run("prepare", { now: "2026-01-02T03:06:05.123456+00:00" });
      assert.equal(resumed.action, "verify");
      assert.deepEqual(resumed.attempt, attempt);
      assert.equal((await f.state()).unverified_since, now);
      await f.run("settle", { ...resumed, now: "2026-01-02T03:06:05.123456+00:00", outcome: { kind: "verified",
        verification: { verification_performed: true, reply_verified: true } } });
      assert.equal((await f.state()).status, "delivered");
      assert.equal((await f.state()).provider_receipt, attempt.provider_receipt);
      assert.equal((await f.state()).unverified_since, undefined);
      assert.equal((await f.run("prepare")).action, "skip");
    } finally { await f.close(); }
  });

  test(`an accepted write without a locator is terminal and retains its evidence (${exact})`, async () => {
    const f = await fixture(exact, true);
    try {
      const plan = await f.run("prepare");
      const locatorless = { ...attempt, message_ref: null };
      const saved = await f.run("attempt", { ...plan, attempt: locatorless });
      await f.run("settle", { ...saved, outcome: { kind: "sent", external_write_performed: true } });
      assert.equal((await f.state()).status, "explicit_unverified");
      assert.deepEqual((await f.state()).attempt, locatorless);
      assert.equal((await f.run("prepare")).action, "skip");
    } finally { await f.close(); }
  });

  test(`corrupt delivery evidence and changed source bytes cannot be overwritten (${exact})`, async () => {
    const f = await fixture(exact);
    try {
      await writeFile(f.statePath, "{broken");
      assert.equal((await f.run("prepare")).action, "skip");
      assert.equal(await readFile(f.statePath, "utf8"), "{broken");
      await f.put(f.statePath, { status: "unknown_delivery_state" });
      assert.equal((await f.run("prepare")).action, "skip");
      assert.deepEqual(await f.state(), { status: "unknown_delivery_state" });
      await rm(f.statePath);
      await f.put(f.entryPath, { ...(f.facts.entry as JsonObject), source_id: "another-source" });
      assert.equal((await f.run("prepare")).action, "skip");
      if (exact) await assert.rejects(readFile(f.statePath));
      else assert.equal((await f.state()).status, "retry_pending");
    } finally { await f.close(); }
  });

  test(`a malformed saved attempt never supplies an external verification address (${exact})`, async () => {
    const f = await fixture(exact, true);
    try {
      const corrupt = { ...attempt, intent_digest: "not-a-digest" };
      await f.put(f.statePath, { status: "verification_required", attempt: corrupt });
      const plan = await f.run("prepare");
      assert.equal(plan.action, "verify");
      assert.equal(plan.attempt, null);
      await f.run("settle", { ...plan, outcome: { kind: "locator_unavailable" } });
      assert.equal((await f.state()).status, "explicit_unverified");
      assert.deepEqual((await f.state()).attempt, corrupt);
      assert.equal((await f.state()).unverified_since, null);
    } finally { await f.close(); }
  });
}

test("concurrent exact admission is single flight and stale settlement cannot overwrite a checkpoint", async () => {
  const f = await fixture(true, true);
  try {
    const plans = await Promise.all([f.run("prepare"), f.run("prepare")]);
    assert.equal(plans.filter(plan => plan.action === "send").length, 1);
    const plan = plans.find(plan => plan.action === "send")!;
    await f.run("attempt", { ...plan, attempt });
    const bytes = await readFile(f.statePath);
    await assert.rejects(f.run("settle", { ...plan, outcome: { kind: "sent", reply_verified: true } }), /state changed/);
    assert.deepEqual(await readFile(f.statePath), bytes);
  } finally { await f.close(); }
});

for (const [stop, expectedAction, expectedStatus, expectedEffects] of [
  ["before-prepare", "send", "delivered", 1],
  ["after-dispatch", "skip", "explicit_unverified", 0],
  ["after-effect", "skip", "explicit_unverified", 1],
  ["after-locator", "verify", "delivered", 1],
  ["after-settle", "skip", "delivered", 1],
] as const) {
  test(`another process recovers the exact return after worker exit at ${stop}`, async () => {
    const f = await fixture(true, true);
    try {
      const receiver = join(f.root, "receiver.jsonl");
      await writeFile(receiver, "");
      const worker = fileURLToPath(new URL("./manager_return_crash_worker.ts", import.meta.url));
      const exited = spawnSync(process.execPath, ["--no-warnings", "--experimental-strip-types", worker], {
        input: JSON.stringify({command: f.command, receiver, attempt, stop}), encoding: "utf8", timeout: 15000,
      });
      assert.equal(exited.status, 83, exited.stderr || String(exited.error));
      const recovery = {now: "2026-01-03T03:04:05Z"};
      const plan = await f.run("prepare", recovery);
      assert.equal(plan.action, expectedAction);
      if (plan.action === "send") {
        const dispatched = await f.run("dispatch", {...plan, ...recovery});
        await appendFile(receiver, attempt.message_ref + "\n");
        const saved = await f.run("attempt", {...dispatched, ...recovery, attempt});
        await f.run("settle", {...saved, ...recovery, outcome: {kind: "sent", external_write_performed: true,
          reply_verified: true, idempotency_key: attempt.provider_receipt}});
      } else if (plan.action === "verify") {
        const effects = (await readFile(receiver, "utf8")).trim().split("\n");
        const locator = (plan.attempt as JsonObject).message_ref;
        await f.run("settle", {...plan, ...recovery, outcome: {kind: "verified", verification: {
          verification_performed: true, reply_verified: effects.length === 1 && effects[0] === locator,
        }}});
      }
      assert.equal((await f.state()).status, expectedStatus);
      assert.equal((await f.run("prepare", recovery)).action, "skip");
      assert.deepEqual((await readFile(receiver, "utf8")).split("\n").filter(Boolean),
        Array(expectedEffects).fill(attempt.message_ref));
    } finally { await f.close(); }
  });
}

test("a legacy transaction cannot rewrite a saved exact attempt", async () => {
  const f = await fixture(true, true);
  try {
    const plan = await f.run("prepare");
    const saved = await f.run("attempt", { ...plan, attempt });
    const before = await readFile(f.statePath);
    const legacy = { exact: false, now: "2026-01-02T03:06:05.123456+00:00",
      facts: { error: "return_source_unavailable" } };
    const scanned = await f.run("scan", { ...legacy, candidates: [{ request_id: id, result_key: "conclusion" }] });
    assert.deepEqual(scanned.candidates, []);
    const skipped = await f.run("prepare", legacy);
    assert.equal(skipped.action, "skip");
    assert.equal(skipped.processed, 0);
    await assert.rejects(f.run("attempt", { ...saved, ...legacy, attempt }), /exact delivery profile/);
    assert.deepEqual(await readFile(f.statePath), before);
    const recovery = await f.run("prepare", { now: legacy.now });
    assert.equal(recovery.action, "verify");
    assert.deepEqual(recovery.attempt, attempt);
  } finally { await f.close(); }
});

test("exact dispatch and replay require the same live admission and preserve late receipts", async () => {
  const f = await fixture(true, true);
  try {
    const plan = await f.run("prepare");
    const deadline = "2026-01-02T03:05:05.123456Z";
    await assert.rejects(f.run("dispatch", {...plan, now: "2026-01-02T03:04:05.123455Z"}), /outside admission window/);
    await assert.rejects(f.run("dispatch", {...plan, replay: true}), /checkpoint mismatch/);
    await assert.rejects(f.run("dispatch", {...plan, token: "foreign"}), /admission changed/);
    const sent = await f.run("dispatch", {...plan, now: "2026-01-02T03:05:05.123455Z"});
    const bytes = await readFile(f.statePath);
    await assert.rejects(f.run("dispatch", plan), /state changed/);
    await assert.rejects(f.run("dispatch", sent), /checkpoint mismatch/);
    await f.run("dispatch", {...sent, replay: true, now: "2026-01-02T03:05:05.123455Z"});
    await assert.rejects(f.run("dispatch", {...sent, replay: true, now: deadline}), /outside admission window/);
    assert.deepEqual(await readFile(f.statePath), bytes);
    const saved = await f.run("attempt", {...sent, attempt, now: deadline});
    assert.deepEqual((await f.state()).attempt, attempt);
    await assert.rejects(f.run("dispatch", {...saved, replay: true}), /unavailable/);
  } finally { await f.close(); }
});

test("a terminalized admission denies the old worker's deferred dispatch", async () => {
  const f = await fixture(true, true);
  try {
    const old = await f.run("prepare");
    const takeover = {now: "2026-01-02T03:06:05.123456Z"};
    assert.equal((await f.run("prepare", takeover)).action, "skip");
    const bytes = await readFile(f.statePath);
    await assert.rejects(f.run("dispatch", {...old, ...takeover}), /dispatch already closed/);
    assert.deepEqual(await readFile(f.statePath), bytes);
  } finally { await f.close(); }
});

test("an ambiguous expired external admission never dispatches another send", async () => {
  const f = await fixture(true, true);
  try {
    assert.equal((await f.run("prepare")).action, "send");
    const admitted = await f.state();
    const scanned = await f.run("scan", { candidates: [{ request_id: id, result_key: "conclusion" }] });
    assert.deepEqual(scanned.candidates, []);
    assert.equal((await f.run("prepare")).action, "skip");
    assert.deepEqual(await f.state(), admitted);
    assert.equal((await f.run("prepare", { now: "2026-01-02T03:06:05.123456+00:00" })).action, "skip");
    assert.equal((await f.state()).status, "explicit_unverified");
    assert.equal((await f.state()).error, "provider_delivery_unverified");
  } finally { await f.close(); }
});

const deadlineCases = [
  {label: "offset before", now: "2026-01-02T04:00:00+01:00", deadline: "2026-01-02T03:30:00+00:00", due: false},
  {label: "offset due", now: "2026-01-02T03:30:00Z", deadline: "2026-01-02T04:00:00+01:00", due: true},
  {label: "microsecond before", now: "2026-01-02T03:30:00Z", deadline: "2026-01-02T03:30:00.000001+00:00", due: false},
  {label: "fraction precision before", now: "2026-01-02T03:30:00.1Z", deadline: "2026-01-02T03:30:00.100001+00:00", due: false},
  {label: "equal instant", now: "2026-01-02T03:30:00+01:00", deadline: "2026-01-02T02:30:00Z", due: true},
  {label: "offset seconds due", now: "2026-01-02T03:30:00.123457Z", deadline: "2026-01-02T04:30:30.123456+01:00:30", due: true},
];

for (const clock of deadlineCases) {
  for (const exact of [false, true]) {
    test(`return retry clock uses instants: ${clock.label} (${exact})`, async () => {
      const f = await fixture(exact, true);
      try {
        await f.put(f.statePath, {status: "retry_pending", retry_at: clock.deadline});
        const bytes = await readFile(f.statePath);
        const scanned = await f.run("scan", {now: clock.now,
          candidates: [{request_id: id, result_key: "conclusion"}]});
        assert.deepEqual(scanned.candidates, clock.due ? [{request_id: id, result_key: "conclusion"}] : []);
        assert.equal(scanned.unavailable_count, 0);
        assert.deepEqual(await readFile(f.statePath), bytes);
        assert.equal((await f.run("prepare", {now: clock.now})).action, clock.due ? "send" : "skip");
        if (!clock.due) assert.deepEqual(await readFile(f.statePath), bytes);
      } finally { await f.close(); }
    });
  }

  test(`return admission clock retains the original attempt: ${clock.label}`, async () => {
    const f = await fixture(true, true);
    try {
      await f.put(f.statePath, {status: "admitted", goal_ref: ref, attempt,
        admission: {token: "prior-send", prior_status: "verification_required", expires_at: clock.deadline}});
      const bytes = await readFile(f.statePath);
      const scanned = await f.run("scan", {now: clock.now,
        candidates: [{request_id: id, result_key: "conclusion"}]});
      assert.deepEqual(scanned.candidates, clock.due ? [{request_id: id, result_key: "conclusion"}] : []);
      assert.deepEqual(await readFile(f.statePath), bytes);
      const plan = await f.run("prepare", {now: clock.now});
      assert.equal(plan.action, clock.due ? "verify" : "skip");
      if (clock.due) {
        assert.deepEqual(plan.attempt, attempt);
        await f.run("settle", {...plan, now: clock.now, outcome: {kind: "verified",
          verification: {verification_performed: true, reply_verified: true}}});
        assert.equal((await f.state()).status, "delivered");
        assert.equal((await f.state()).provider_receipt, attempt.provider_receipt);
      } else {
        assert.deepEqual(await readFile(f.statePath), bytes);
      }
    } finally { await f.close(); }
  });
}

for (const field of ["retry_at", "expires_at"]) {
  for (const malformed of ["not-a-clock", "2026-02-30T03:04:05Z", 42, {}]) {
    test(`return clock damage is unavailable without rewriting ${field}: ${JSON.stringify(malformed)}`, async () => {
      const f = await fixture(true, true);
      try {
        await f.put(f.statePath, field === "retry_at"
          ? {status: "retry_pending", retry_at: malformed}
          : {status: "admitted", admission: {expires_at: malformed}, attempt});
        const bytes = await readFile(f.statePath);
        const scanned = await f.run("scan", {candidates: [{request_id: id, result_key: "conclusion"}]});
        assert.deepEqual(scanned.candidates, []);
        assert.equal(scanned.unavailable_count, 1);
        assert.equal((await f.run("prepare")).action, "skip");
        assert.deepEqual(await readFile(f.statePath), bytes);
      } finally { await f.close(); }
    });
  }
}

test("return clock admission rechecks a due scan after another writer defers it", async () => {
  const f = await fixture(true, true);
  try {
    const candidates = [{request_id: id, result_key: "conclusion"}];
    await f.put(f.statePath, {status: "retry_pending", retry_at: "2026-01-02T03:00:00Z"});
    assert.deepEqual((await f.run("scan", {candidates})).candidates, candidates);
    await f.put(f.statePath, {status: "retry_pending", retry_at: "2026-01-02T04:04:05.123457+01:00"});
    const bytes = await readFile(f.statePath);
    assert.equal((await f.run("prepare")).action, "skip");
    assert.deepEqual(await readFile(f.statePath), bytes);
  } finally { await f.close(); }
});

test("invalid transaction addresses and phases refuse before changing evidence", async () => {
  const f = await fixture(false);
  try {
    for (const fields of [{ request_id: "../escape" }, { result_key: "../escape" },
      { schema_version: "unsupported" }, { phase: "unknown" }, { now: "not-a-clock" }]) {
      await assert.rejects(transactManagerReturnDelivery({ ...f.command, phase: "prepare", ...fields }));
    }
    await assert.rejects(readFile(f.statePath));
  } finally { await f.close(); }
});

test("scan skips terminal and corrupt records but locked admission rechecks every hint", async () => {
  const f = await fixture(false);
  const scan = (candidates = [{ request_id: id, result_key: "conclusion" }]) =>
    transactManagerReturnDelivery({ ...f.command, phase: "scan", candidates });
  try {
    assert.deepEqual((await scan()).candidates, [{ request_id: id, result_key: "conclusion" }]);
    await f.put(f.statePath, { status: "delivered", message_id: conclusionMessageId });
    assert.deepEqual((await scan()).candidates, []);
    assert.equal((await f.run("prepare")).action, "skip");
    await writeFile(f.statePath, "{broken");
    const unreadable = await scan();
    assert.deepEqual(unreadable.candidates, []);
    assert.equal(unreadable.unavailable_count, 1);
    assert.equal(await readFile(f.statePath, "utf8"), "{broken");
    await assert.rejects(scan(Array(129).fill({ request_id: id, result_key: "conclusion" })), /at most 128/);
    await assert.rejects(transactManagerReturnDelivery({ ...f.command, phase: "scan", schema_version: "old", candidates: [] }));
  } finally { await f.close(); }
});

test("provider exception after a locatorless checkpoint cannot become a retry", async () => {
  const f = await fixture(false, true);
  try {
    const plan = await f.run("prepare");
    const saved = await f.run("attempt", { ...plan, attempt: { ...attempt, message_ref: null } });
    await f.run("settle", { ...saved, outcome: { kind: "error" } });
    assert.equal((await f.state()).status, "explicit_unverified");
    assert.equal((await f.state()).error, "provider_locator_unavailable");
    assert.equal((await f.run("prepare")).action, "skip");
  } finally { await f.close(); }
});

test("scan isolates malformed addresses while retaining transaction envelope validation", async () => {
  const f = await fixture(false);
  try {
    const result = await f.run("scan", {candidates: [
      {request_id: "!orphan", result_key: "conclusion"}, null,
      {request_id: id, result_key: "../escape"}, {request_id: id, result_key: "conclusion"},
    ]});
    assert.deepEqual(result.candidates, [{request_id: id, result_key: "conclusion"}]);
    assert.equal(result.unavailable_count, 3);
    await assert.rejects(f.run("scan", {runtime_root: "relative", candidates: [
      {request_id: id, result_key: "conclusion"},
    ]}), /absolute/);
    await assert.rejects(readFile(f.statePath));
  } finally { await f.close(); }
});

for (const missing of ["session", "turn"]) {
  test(`accepted legacy attempt terminates when the original ${missing} is absent`, async () => {
    const f = await fixture(false, true);
    try {
      await f.put(f.statePath, {status: "verification_required", attempt});
      const facts = {...f.facts, [missing]: null};
      assert.equal((await f.run("prepare", {facts})).action, "skip");
      assert.equal((await f.state()).status, "explicit_unverified");
      assert.equal((await f.state()).error, "original_route_unavailable");
      assert.deepEqual((await f.state()).attempt, attempt);
      assert.equal((await f.run("prepare", {facts})).processed, 0);
    } finally { await f.close(); }
  });
}

test("exact verifier failure retains its provider diagnostic and accepted attempt", async () => {
  const f = await fixture(true, true);
  try {
    const plan = await f.run("prepare");
    await f.run("attempt", {...plan, attempt});
    const resumed = await f.run("prepare", {now: "2026-01-02T03:06:05.123456+00:00"});
    await f.run("settle", {...resumed, now: "2026-01-02T03:06:05.123456+00:00",
      outcome: {kind: "verification_error", blocker: null}});
    assert.equal((await f.state()).status, "retry_pending");
    assert.equal((await f.state()).error, "provider_verification_unavailable");
    assert.deepEqual((await f.state()).attempt, attempt);
    assert.equal((await f.run("prepare", {now: "2026-01-02T03:08:05.123456+00:00"})).action, "verify");
  } finally { await f.close(); }
});

test("invalid UTF-8 and unexpected BOMs cannot become a repaired receipt or delivery instruction", async () => {
  const f = await fixture(false);
  try {
    for (const bytes of [Buffer.from([0x7b, 0x22, 0xff, 0x22, 0x7d]), Buffer.from('\ufeff{"status":"queued"}')]) {
      await writeFile(f.statePath, bytes);
      assert.equal((await f.run("prepare")).action, "skip");
      assert.deepEqual(await readFile(f.statePath), bytes);
    }
  } finally { await f.close(); }
});

test("a surrogate result cannot be silently replaced while hashing or delivering", async () => {
  const f = await fixture(false);
  try {
    const path = join(f.folder, "replies", id, "conclusion.json");
    const reply = JSON.parse(await readFile(path, "utf8"));
    await f.put(path, { ...reply, text: "An incomplete character: \ud800" });
    const bytes = await readFile(path);
    assert.equal((await f.run("prepare")).action, "skip");
    assert.deepEqual(await readFile(path), bytes);
  } finally { await f.close(); }
});


for (const [clock, retry] of [
  ["2026-01-02T03:04:05.123456", "2026-01-02T03:04:15.123456"],
  ["2026-01-02T23:59:55+08:00", "2026-01-03T00:00:05+08:00"],
  ["2026-01-02T03:04:05.123456+08:00:30", "2026-01-02T03:04:15.123456+08:00:30"],
]) {
  test(`retry retains the Python clock's offset and fractional precision (${clock})`, async () => {
    const f = await fixture(false, true);
    try {
      const plan = await f.run("prepare", { now: clock });
      await f.run("settle", { ...plan, now: clock, outcome: { kind: "sender_unavailable" } });
      assert.equal((await f.state()).retry_at, retry);
    } finally { await f.close(); }
  });
}

for (const exact of [false, true]) {
  for (const accepted of [false, true]) {
    test(`initial receipt conflict preserves its cause and original return (${exact}, accepted=${accepted})`, async () => {
      const f = await fixture(exact, true);
      try {
        if (accepted) {
          const plan = await f.run("prepare");
          await f.run("attempt", { ...plan, attempt });
        }
        const sourcePaths = [
          f.entryPath, join(f.folder, "roundtrips", id + ".json"),
          join(f.folder, "replies", id, "conclusion.json"),
        ];
        const original = await Promise.all(sourcePaths.map(path => readFile(path)));
        const before = accepted ? await readFile(f.statePath) : null;
        const initial = f.facts.initial_delivery as JsonObject;
        const conflicting = { ...f.facts, initial_delivery: { ...initial,
          turn: { ...(initial.turn as JsonObject), context_handoff_receipt: {
            request_id: "f".repeat(64), goal_id: "research", agent_id: "another-worker",
          } },
        } };
        const result = await f.run("prepare", { facts: conflicting,
          now: "2026-01-02T03:06:05.123456+00:00" });
        assert.equal(result.action, "skip", "a different receiver's receipt cannot authorize a return");
        if (exact) {
          assert.equal(result.source_unavailable, true);
          if (before) assert.deepEqual(await readFile(f.statePath), before);
          else await assert.rejects(readFile(f.statePath));
        } else {
          const held = await f.state();
          assert.equal(held.error, "initial_delivery_receipt_unavailable");
          assert.equal(held.status, accepted ? "explicit_unverified" : "retry_pending");
          if (accepted) {
            assert.deepEqual(held.attempt, attempt, "an accepted write is never reset into a fresh send");
            assert.equal((await f.run("prepare", { now: "2026-01-03T03:06:05Z" })).processed, 0);
            assert.deepEqual(await f.state(), held);
          } else {
            const bytes = await readFile(f.statePath);
            assert.equal((await f.run("prepare", { now: "2026-01-02T03:06:06Z" })).processed, 0);
            assert.deepEqual(await readFile(f.statePath), bytes, "unchanged source honors the original backoff");
            const restored = { ...f.facts, initial_delivery: { ...initial,
              turn: { ...(initial.turn as JsonObject), context_handoff_receipt: initial.request },
            } };
            const plan = await f.run("prepare", { facts: restored, now: "2026-01-02T03:06:16Z" });
            assert.equal(plan.action, "send");
            await f.run("settle", { ...plan, facts: restored, now: "2026-01-02T03:06:16Z",
              outcome: { kind: "sent", reply_verified: true, idempotency_key: attempt.provider_receipt } });
            assert.equal((await f.state()).message_id, plan.message_id);
            assert.equal((await f.run("prepare", { facts: restored, now: "2026-01-03T03:06:16Z" })).processed, 0);
          }
        }
        const retained = await Promise.all(sourcePaths.map(path => readFile(path)));
        assert.deepEqual(retained, original, "diagnosis never rewrites the request, source route or result");
      } finally { await f.close(); }
    });
  }
}

test("scan emits terminal_candidates strictly for immutable terminal states", async () => {
  for (const exact of [false, true]) {
    for (const status of ["delivered", "superseded", "explicit_unverified"]) {
      const f = await fixture(exact, true);
      try {
        await f.put(f.statePath, { status, ...(status === "delivered" ? { message_id: conclusionMessageId } : {}),
          ...(exact ? { goal_ref: ref } : {}) });
        const result = await f.run("scan", { candidates: [{ request_id: id, result_key: "conclusion" }] });
        assert.deepEqual(result.candidates, []);
        assert.deepEqual(result.terminal_candidates, [{ request_id: id, result_key: "conclusion" }]);
      } finally { await f.close(); }
    }
    for (const [label, body] of [
      ["absent", null],
      ["queued", { status: "queued" }],
      ["retry_future", { status: "retry_pending", retry_at: "2026-01-02T04:04:05+00:00" }],
      ["admitted_future", { status: "admitted", ...(exact ? { goal_ref: ref } : {}), admission: { expires_at: "2026-01-02T04:04:05+00:00" } }],
      ["verification_required", { status: "verification_required", attempt }],
    ] as const) {
      const f = await fixture(exact, true);
      try {
        if (body !== null) await f.put(f.statePath, body);
        const result = await f.run("scan", { candidates: [{ request_id: id, result_key: "conclusion" }] });
        assert.deepEqual(result.terminal_candidates, [], `${exact}:${label} must stay uncached`);
      } finally { await f.close(); }
    }
  }
});

test("scan gates chained follow-ups on predecessor readiness without caching blocked rows as terminal", async () => {
  const followKey = "conclusion-00000001";
  const followPath = (folder: string) => join(folder, "replies", id, `${followKey}.json`);
  const followPayload = { request_id: id, goal_id: "research", agent_id: "worker",
    source_id: "source:original", decision: "adopt", phase: "conclusion",
    result_key: followKey, previous_result_key: "conclusion", update_id: "u1",
    text: "Updated findings." };

  for (const state of [null, { status: "retry_pending", retry_at: "2026-01-02T04:04:05+00:00" }]) {
    const f = await fixture(false, true);
    try {
      await f.put(followPath(f.folder), followPayload);
      if (state) await f.put(f.statePath, state);
      const blocked = await f.run("scan", { candidates: [{ request_id: id, result_key: followKey }] });
      assert.deepEqual(blocked.candidates, []);
      assert.deepEqual(blocked.terminal_candidates, []);
      await f.put(f.statePath, { status: "delivered" });
      const ready = await f.run("scan", { candidates: [{ request_id: id, result_key: followKey }] });
      assert.deepEqual(ready.candidates, [{ request_id: id, result_key: followKey }]);
      assert.deepEqual(ready.terminal_candidates, []);
    } finally { await f.close(); }
  }

  for (const invalidFollow of ["{broken", JSON.stringify({ ...followPayload, previous_result_key: "../escape" })]) {
    const f = await fixture(false, true);
    try {
      await writeFile(followPath(f.folder), invalidFollow);
      const result = await f.run("scan", { candidates: [{ request_id: id, result_key: followKey }] });
      assert.deepEqual(result.candidates, [{ request_id: id, result_key: followKey }]);
      assert.deepEqual(result.terminal_candidates, []);
    } finally { await f.close(); }
  }
});

test("a legacy external dispatch fences stale senders and survives a revoked grant", async () => {
  const f = await fixture(false, true);
  try {
    const first = await f.run("prepare");
    const stale = await f.run("prepare");
    const revoked = { ...f.facts, grant: { targets: [] } };
    await assert.rejects(f.run("dispatch", { ...first, facts: revoked }), /dispatch is unavailable/);
    const saved = await f.run("dispatch", first);
    assert.equal((await f.state()).status, "verification_required");
    await assert.rejects(f.run("dispatch", stale), /state changed/);
    await assert.rejects(f.run("attempt", { ...stale, attempt }), /state changed/);
    assert.equal((await f.run("prepare")).action, "verify");
    assert.equal((await f.run("prepare", { facts: revoked })).action, "skip");
    assert.equal((await f.state()).status, "explicit_unverified");
    assert.equal((await f.run("prepare")).action, "skip");
    await f.run("settle", { ...saved, outcome: { kind: "error" } });
    assert.equal((await f.state()).error, "provider_locator_unavailable");
  } finally { await f.close(); }
});

for (const exact of [false, true]) {
  test(`only a known refusal permits retry after dispatch (exact=${exact})`, async () => {
    for (const refused of [false, true]) {
      const f = await fixture(exact, true);
      try {
        const saved = await f.run("dispatch", await f.run("prepare"));
        await f.run("settle", { ...saved, outcome: refused
          ? { kind: "sent", external_write_performed: false } : { kind: "error" } });
        assert.equal((await f.state()).status, refused ? "retry_pending" : "explicit_unverified");
        const after = await f.run("prepare", { now: "2026-01-03T03:04:05Z" });
        assert.equal(after.action, refused ? "send" : "skip");
      } finally { await f.close(); }
    }
  });
}

test("an expired historical admission cannot establish when provider uncertainty began", async () => {
  const f = await fixture(true, true);
  try {
    await f.run("prepare");
    const old = await f.state();
    delete old.admission.dispatch_started;
    await f.put(f.statePath, old);
    await f.run("prepare", {now: "2026-01-02T03:10:00Z"});
    const recovered = await f.state();
    assert.equal(recovered.status, "explicit_unverified");
    assert.equal(recovered.unverified_since, null);
  } finally { await f.close(); }
});

test("a restored admission cannot reuse its token after the surviving checkpoint advanced", async () => {
  const f = await fixture(true, true);
  const witnessDirectory = await mkdtemp(join(tmpdir(), "loopx-return-recovery-"));
  try {
    const replyPath = join(f.folder, "replies", id, "conclusion.json");
    const result = JSON.parse(await readFile(replyPath, "utf8"));
    const args = {...f.command, witness_directory: witnessDirectory, result, route: f.facts.route};
    const enrolled = await enrollReturnWitness(args);
    await f.put(replyPath, {...result, return_witness_id: enrolled.id});
    const run = (phase: string, fields: JsonObject = {}) => f.run(phase, {...fields, witness_directory: witnessDirectory});
    const first = await run("prepare");
    const before = await f.state();
    const dispatched = await run("dispatch", first);
    await run("settle", {...dispatched, outcome: {kind: "sent", external_write_performed: false}});
    const next = await run("prepare", {now: "2026-01-02T03:14:05Z"});
    assert.notEqual(first.token, next.token);
    const witnessPath = await returnWitnessPath(args);
    const head = await readFile(witnessPath);
    await f.put(f.statePath, before);
    await assert.rejects(run("dispatch", first), /state changed/);
    assert.deepEqual(await readFile(witnessPath), head);
    assert.equal((await f.state()).admission.token, next.token);
    assert.deepEqual(await enrollReturnWitness({...args, runtime_root: join(f.root, "relocated")}), enrolled);
    assert.equal(await returnWitnessPath({...args, runtime_root: join(f.root, "relocated")}), witnessPath);
    await assert.rejects(enrollReturnWitness({...args, result: {...result, text: "different"}}));
    await assert.rejects(enrollReturnWitness({...args, witness_directory: f.root}));
    await assert.rejects(enrollReturnWitness({...args, runtime_root: join(witnessDirectory, id.slice(0, 2))}));
    // The runtime contains a newer receipt than the presented witness. Neither can authorize a POST.
    await f.put(f.statePath, {...before, return_witness_revision: 99});
    assert.equal((await run("prepare")).action, "skip");
    assert.equal((await f.state()).error, "return_recovery_evidence_unavailable");
    const candidates = [{request_id: id, result_key: "conclusion"}];
    assert.deepEqual((await run("scan", {candidates})).candidates, []);
    assert.deepEqual((await run("scan", {candidates, now: "2026-01-02T03:09:05.123456Z"})).candidates, candidates);
    assert.deepEqual(await readFile(witnessPath), head);
  } finally {
    await f.close();
    await rm(witnessDirectory, {recursive: true, force: true});
  }
});

test("the expired untouched owner cannot dispatch after another process receives a fresh token", {timeout: 20000}, async () => {
  const f = await fixture(true, true, "lark:om_original");
  const directory = await mkdtemp(join(tmpdir(), "loopx-process-takeover-proof-"));
  const args = {witness_directory: directory, dispatch_protocol: "checkpoint_before_effect_v1"};
  const receiver = join(directory, "receiver.jsonl");
  const worker = fileURLToPath(new URL("./manager_return_crash_worker.ts", import.meta.url));
  const child = spawn(process.execPath, ["--no-warnings", "--experimental-strip-types", worker], {stdio:["pipe","pipe","pipe","ipc"]});
  const exited = once(child, "exit");
  try {
    const replyPath = join(f.folder, "replies", id, "conclusion.json");
    const result = JSON.parse(await readFile(replyPath, "utf8"));
    const enrolled = await enrollReturnWitness({...f.command, ...args, result, route:f.facts.route});
    await f.put(replyPath, {...result, return_witness_id:enrolled.id});
    await writeFile(receiver, "");
    const ready = Promise.race([once(child, "message"), exited.then(() => { throw Error("worker exited before admission"); })]);
    assert.ok(child.stdin, "worker stdin must be piped");
    child.stdin.end(JSON.stringify({command:{...f.command, ...args}, receiver, attempt, stop:"pause-before-dispatch"}));
    const [old] = await ready as [JsonObject];
    assert.equal(old.dispatch_protocol, args.dispatch_protocol);
    const original = await readFile(f.statePath);
    const atDeadline = {...args, now:"2026-01-02T03:05:05.123456Z"};
    assert.equal((await f.run("prepare", {...args, now:"2026-01-02T03:05:05.123455Z"})).action, "skip");
    assert.equal((await f.run("prepare", {...atDeadline, facts:{...f.facts, grant:{source_id:"revoked", targets:[]}}})).action, "skip");
    assert.deepEqual(await readFile(f.statePath), original);
    const next = await f.run("prepare", atDeadline);
    assert.equal(next.action, "send");
    assert.notEqual(next.token, old.token);
    const nextState = await readFile(f.statePath);
    child.send("resume");
    assert.equal((await exited)[0], 84);
    await assert.rejects(f.run("attempt", {...args, ...old, attempt}), /state changed/);
    await assert.rejects(f.run("settle", {...args, ...old, outcome:{kind:"error"}}), /state changed/);
    assert.deepEqual(await readFile(f.statePath), nextState);
    assert.equal(await readFile(receiver, "utf8"), "");
    const started = await f.run("dispatch", {...atDeadline, ...next});
    await appendFile(receiver, "original effect\n");
    const saved = await f.run("attempt", {...atDeadline, ...started, attempt});
    await f.run("settle", {...atDeadline, ...saved, outcome:{kind:"sent", external_write_performed:true, reply_verified:true,
      idempotency_key:attempt.provider_receipt}});
    assert.equal((await f.state()).status, "delivered");
    assert.equal(await readFile(receiver, "utf8"), "original effect\n");
  } finally {
    if (child.exitCode === null && child.signalCode === null) { child.kill(); await exited; }
    await f.close(); await rm(directory, {recursive:true, force:true});
  }
});
