import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {createHash} from "node:crypto";
import test from "node:test";
import {existsSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {DatabaseSync} from "node:sqlite";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {readCollaborationInbox} from "../../loopx/control_plane/collaboration/inbox_read.ts";
import {acquireFileMutationLock, mutationLockOwner, releaseFileMutationLock} from "../../loopx/control_plane/effect_runtime_io.ts";
import {isPeerMailboxBusy, peerMessage, updatePeerReceiver, withPeerMailbox} from "../../loopx/control_plane/collaboration/inbox_sqlite_reader.ts";

const ref = {goal_id: "research", goal_instance_id: "ginst_" + "a".repeat(32)};
// Addresses captured from the shipped Python storage codec, including its spaces.
const targets = {
  legacy: "433a92de158f221e8f912110b3736ae8aca7f605fc96be50019e32311407e69b",
  exact: "f1f1d6040c09e2d54ce7ba2d6ec93659c1bfdf365a2b072bf40d38da0a8e52d8",
};
function fixture(t: test.TestContext, profile: keyof typeof targets = "exact") {
  const root = mkdtempSync(join(tmpdir(), "loopx-inbox-来源-"));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const base = join(root, ".local", "manager-context");
  const folder = join(base, "entries", targets[profile]);
  mkdirSync(folder, {recursive: true});
  const scope = {profile_id: profile === "exact" ? "source_session_v1" : null,
    caller_goal_ref: profile === "exact" ? ref : null, current_goal_ref: profile === "exact" ? ref : null};
  const row = (index: number, extra: JsonObject = {}) => ({
    schema_version: profile === "exact" ? "loopx_manager_context_entry_v2" : "loopx_manager_context_entry_v1",
    goal_id: "research", agent_id: "worker", request_id: index.toString(16).padStart(64, "0"),
    ...(profile === "exact" ? {goal_ref: ref} : {}), source_id: "source:" + index,
    message: "Inspect the current artifact. " + "x".repeat(300) + "PRIVATE_LONG_SOURCE",
    ...extra,
  });
  const publish = (index: number, extra: JsonObject = {}) => {
    const request = row(index, extra);
    writeFileSync(join(folder, request.request_id + ".json"), JSON.stringify(request));
    return request;
  };
  const call = (operation: string, extra: JsonObject = {}) => readCollaborationInbox({runtime_root: root,
    scope, goal_id: "research", agent_id: "worker", operation,
    observed_at: "2026-10-19T00:00:00.000000+00:00", read_command: "loopx manager-inbox read", ...extra});
  return {root, base, folder, row, publish, call, scope};
}
function sourceBytes(folder: string): [string, string][] {
  return readdirSync(folder).sort().map(name => [name, readFileSync(join(folder, name)).toString("hex")]);
}

function deliveredMessage(requestId: string, key: string): JsonObject {
  return {status: "delivered",
    message_id: "handoff." + createHash("sha256").update(`["${requestId}", "${key}"]`).digest("hex")};
}

test("bound Turn-start observes a small scoped Inbox and defers before hydrating a larger one", async t => {
  const f = fixture(t);
  const unrelated = join(f.base, "entries", targets.legacy);
  mkdirSync(unrelated);
  for (let n = 1; n <= 21; n++) writeFileSync(join(unrelated, f.row(n).request_id + ".json"), "unrelated");
  const bounded = {bounded_turn_start: true};
  const empty = await f.call("turn_start", bounded);
  assert.deepEqual((empty.result as JsonObject).items, []);

  for (let n = 1; n <= 20; n++) f.publish(n);
  assert.deepEqual(await f.call("turn_start", bounded), await f.call("turn_start"));

  const late = f.publish(21);
  const before = sourceBytes(f.folder);
  assert.deepEqual(await f.call("turn_start", bounded), {observation_deferred: true});
  assert.deepEqual(sourceBytes(f.folder), before);
  assert.deepEqual(readdirSync(f.base), ["entries"]);
  const opening = (await f.call("receiver_read", {attention_only: true, turn_instance_id: "recovery-turn"})).result as JsonObject;
  assert.equal(opening.has_more, true);
  const second = (await f.call("receiver_read", {attention_only: true, turn_instance_id: "recovery-turn",
    cursor: opening.next_cursor})).result as JsonObject;
  assert.deepEqual((second.items as JsonObject[]).map(item => item.request_id), [late.request_id]);
});

test("the native Inbox claims the guard for its effect without retiring the Python scope", async t => {
  const f = fixture(t);
  f.publish(1);
  const registry_path = join(f.root, "registry.json");
  const target = join(f.root, ".loopx", "lifecycle", "goal-instance", "guards",
    createHash("sha256").update("research").digest("hex") + ".guard");
  const current = await acquireFileMutationLock(target);
  const handoff = {registry_path, target, pid: process.pid, token: current.token};
  await f.call("receiver_read", {goal_lock_witness: handoff});
  assert.equal((await mutationLockOwner(target))?.token, current.token);
  await assert.rejects(acquireFileMutationLock(target, process.pid, 0), /lock/i);
  // A deferral hint can still reach a native receipt-writing continuation.
  // Validate its witness before routing the request.
  await assert.rejects(f.call("receiver_read", {defer_recording: true,
    goal_lock_witness: {...handoff, token: "changed"}}), /Inbox Goal lock changed/);
  await releaseFileMutationLock(target, current.token);
  const before = sourceBytes(join(f.base, "reads"));

  const replacement = await acquireFileMutationLock(target);
  try {
    await assert.rejects(f.call("receiver_read", {goal_lock_witness: handoff}), /Inbox Goal lock changed/);
    assert.equal((await mutationLockOwner(target))?.token, replacement.token);
    assert.deepEqual(sourceBytes(join(f.base, "reads")), before);
  } finally {
    await releaseFileMutationLock(target, replacement.token);
  }
});

test("the native acquirer recovers an abandoned guard only after its claimant exits", async t => {
  const {root} = fixture(t);
  const target = join(root, "goal.guard");
  const current = await acquireFileMutationLock(target);
  const digest = createHash("sha256").update(current.token).digest("hex");
  const claim = `${current.lockPath}.claim.${digest}`;
  const abandonment = `${current.lockPath}.abandoned.${digest}`;
  writeFileSync(abandonment, "");
  writeFileSync(claim, JSON.stringify({pid: process.pid, token: current.token}));
  await assert.rejects(acquireFileMutationLock(target, process.pid, 0), /lock/i);

  writeFileSync(claim, JSON.stringify({pid: 2_147_483_647, token: current.token}));
  const replacement = await acquireFileMutationLock(target, process.pid, 0);
  try {
    assert.notEqual(replacement.token, current.token);
    assert.equal(existsSync(claim), false);
    assert.equal(existsSync(abandonment), false);
  } finally {
    await releaseFileMutationLock(target, replacement.token);
  }
});

for (const profile of ["legacy", "exact"] as const) {
  test(`${profile}: Turn observation retains full counts without writing or exposing long source`, async t => {
    const f = fixture(t, profile);
    for (let n = 1; n <= 128; n++) f.publish(n);
    const before = sourceBytes(f.folder), observed = await f.call("turn_start");
    const page = observed.result as JsonObject;
    assert.equal((page.items as unknown[]).length, 20);
    assert.equal(page.has_more, true);
    const context = (observed.context as JsonObject).unfinished_delegations as JsonObject;
    assert.equal(context.incoming_count, 128);
    assert.equal(context.omitted_count, 108);
    assert.equal(context.scan_complete, true);
    assert.equal(JSON.stringify(context).includes("PRIVATE_LONG_SOURCE"), false);
    assert.deepEqual(sourceBytes(f.folder), before);
    assert.deepEqual(readdirSync(f.base).sort(), ["entries"]);
  });

  test(`${profile}: a completed receiver page records only its supplied requests and replays without adoption`, async t => {
    const f = fixture(t, profile);
    for (let n = 1; n <= 26; n++) f.publish(n);
    const source = sourceBytes(f.folder), first = await f.call("receiver_read");
    assert.equal(first.completed, true);
    assert.equal((first.followthrough as JsonObject[])[0].step, "assess_request");
    const reads = join(f.base, "reads"), before = sourceBytes(reads).filter(([name]) => name.endsWith(".json"));
    assert.equal(before.length, 20);
    for (const [name] of before) assert.equal(JSON.parse(readFileSync(join(reads, name), "utf8")).kind, "receiver_cli_read");
    const repeated = await f.call("receiver_read");
    assert.equal((repeated.result as JsonObject).has_more, true);
    assert.deepEqual(sourceBytes(reads).filter(([name]) => name.endsWith(".json")), before);
    assert.deepEqual(sourceBytes(f.folder), source);
    assert.equal((repeated.context as JsonObject).read_complete, false);
  });
}

test("recording an Inbox read cannot recreate a missing SQLite mailbox", async t => {
  const f = fixture(t);
  f.publish(1);
  const mailbox = join(f.base, "peer-mailbox-v1");
  mkdirSync(mailbox);

  await assert.rejects(f.call("receiver_read"),
    {code: "io_failure", kind: "io_permanent", message: /Peer mailbox database cannot be opened/});
  assert.deepEqual(readdirSync(mailbox), []);
  assert.deepEqual(readdirSync(f.base).sort(), ["entries", "peer-mailbox-v1"]);
});

test("a provisioned Inbox fails when its whole SQLite directory is missing", async t => {
  const f = fixture(t);
  f.publish(1);
  writeFileSync(join(f.base, "peer-mailbox-v1.initialized"), "SQLite peer mailbox initialized\n");

  for (const operation of ["turn_start", "receiver_read"] as const) {
    await assert.rejects(f.call(operation), {
      code: "io_failure", kind: "io_permanent", message: /Restore the existing database/,
    });
  }
  assert.deepEqual(readdirSync(f.base).sort(), ["entries", "peer-mailbox-v1.initialized"]);
});

test("a read-only Inbox restores the committed view after a writer exits with a hot journal", async t => {
  const f = fixture(t), original = f.publish(1);
  const mailbox = join(f.base, "peer-mailbox-v1");
  mkdirSync(mailbox);
  const filename = join(mailbox, "messages.sqlite3");
  const seed = new DatabaseSync(filename);
  try {
    seed.exec(`CREATE TABLE requests (request_id TEXT, receiver_scope TEXT, body TEXT,
                                   receiver_override TEXT, delivered_at TEXT);
      CREATE TABLE crash_pages (body BLOB);
      WITH RECURSIVE pages(i) AS (VALUES (1) UNION ALL SELECT i + 1 FROM pages WHERE i < 120)
        INSERT INTO crash_pages SELECT zeroblob(12000) FROM pages;`);
    seed.prepare("INSERT INTO requests VALUES (?, ?, ?, NULL, NULL)").run(
      original.request_id, targets.exact, JSON.stringify(original));
  } finally { seed.close(); }

  const writer = spawnSync(process.execPath, ["--input-type=module", "--eval", `
    import {DatabaseSync} from "node:sqlite";
    const db = new DatabaseSync(process.argv[1]);
    db.exec("PRAGMA cache_size=6; PRAGMA synchronous=FULL; BEGIN IMMEDIATE;");
    db.exec("UPDATE requests SET body='{}'; UPDATE crash_pages SET body=randomblob(12000);");
    process.exit(17);
  `, filename], {encoding: "utf8", timeout: 15_000});
  assert.equal(writer.status, 17, writer.stderr);
  const ordinaryReader = new DatabaseSync(filename, {readOnly: true});
  try {
    assert.throws(() => ordinaryReader.prepare("PRAGMA user_version").get(), {errcode: 776});
  } finally { ordinaryReader.close(); }

  const entry = join(f.folder, original.request_id + ".json");
  const restored = await withPeerMailbox(f.base, false, async () => {
    assert.throws(() => updatePeerReceiver(entry, {}), /readonly/);
    return peerMessage(entry);
  });
  assert.deepEqual(restored, original);
  assert.equal(existsSync(filename + "-journal"), false);
});

test("an inaccessible SQLite journal reports storage recovery for the existing mailbox", async t => {
  const f = fixture(t), original = f.publish(1);
  const mailbox = join(f.base, "peer-mailbox-v1");
  mkdirSync(mailbox);
  const filename = join(mailbox, "messages.sqlite3");
  const seed = new DatabaseSync(filename);
  try {
    seed.exec("CREATE TABLE requests (request_id TEXT, receiver_scope TEXT, receiver_override TEXT)");
    seed.prepare("INSERT INTO requests VALUES (?, ?, NULL)").run(original.request_id, targets.exact);
  } finally { seed.close(); }

  const journal = filename + "-journal";
  mkdirSync(journal);
  const entry = join(f.folder, original.request_id + ".json");
  const updated = {...original, message: "Inspect the revised artifact."};
  const record = () => withPeerMailbox(f.base, true, async () => updatePeerReceiver(entry, updated));
  await assert.rejects(record(), {
    code: "io_failure", kind: "io_permanent", message: /Check disk space and storage access/,
  });
  rmSync(journal, {recursive: true});

  const readback = new DatabaseSync(filename, {readOnly: true});
  try {
    const stored = () => readback.prepare("SELECT receiver_override FROM requests WHERE request_id=?")
      .get(original.request_id)?.receiver_override;
    assert.equal(stored(), null);
    await record();
    assert.equal(stored(), JSON.stringify(updated));
  } finally { readback.close(); }
});

test("a later damaged entry cannot block the complete current page", async t => {
  const f = fixture(t);
  for (let n = 1; n <= 21; n++) f.publish(n);
  writeFileSync(join(f.folder, "f".repeat(64) + ".json"), "{broken");
  const first = (await f.call("pending")).result as JsonObject;
  assert.equal((first.items as unknown[]).length, 20);
  await assert.rejects(f.call("pending", {cursor: first.next_cursor}), /invalid manager context record/);
  const context = (await f.call("turn_context")).unfinished_delegations as JsonObject;
  assert.equal(context.incoming_count, 21);
  assert.equal(context.unavailable_count, 1);
  assert.equal(context.scan_complete, false);
});

test("named reads never fall back to another page or record unrelated requests", async t => {
  const f = fixture(t), original = f.publish(1), other = f.publish(2);
  const result = await f.call("receiver_read", {request_id: original.request_id});
  assert.equal((result.result as JsonObject).request_id, original.request_id);
  assert.equal((result.result as JsonObject).peer_returns, undefined);
  assert.equal(result.context, undefined);
  assert.deepEqual(readdirSync(join(f.base, "reads")).filter(name => name.endsWith(".json")), [original.request_id + ".json"]);
  await assert.rejects(f.call("receiver_read", {request_id: other.request_id, cursor: "invalid"}), /cannot use inbox cursors/);
  await assert.rejects(f.call("receiver_read", {request_id: "f".repeat(64)}), /not found/);
  assert.deepEqual(readdirSync(join(f.base, "reads")).filter(name => name.endsWith(".json")), [original.request_id + ".json"]);
});

test("a stale Goal instance cannot acknowledge an old request", async t => {
  const f = fixture(t), request = f.publish(1), before = sourceBytes(f.folder);
  await assert.rejects(f.call("record_read", {items: [request], deliveries: [],
    scope: {...f.scope, current_goal_ref: {...ref, goal_instance_id: "ginst_" + "b".repeat(32)}}}), /lifecycle rejected/);
  assert.deepEqual(sourceBytes(f.folder), before);
  assert.deepEqual(readdirSync(f.base), ["entries"]);
});

for (const field of ["goal_id", "agent_id"]) {
  test(`a supplied request cannot change its ${field} while reusing an existing id`, async t => {
    const f = fixture(t, "legacy"), row = f.publish(1);
    await assert.rejects(f.call("record_read", {items: [{...row, [field]: "other"}], deliveries: []}), /scope mismatch/);
    assert.deepEqual(readdirSync(f.base), ["entries"]);
  });
}

test("a late linked Todo defers the entire page without exposing partial local advice", async t => {
  const f = fixture(t), first = f.publish(1), last = f.publish(2);
  mkdirSync(join(f.base, "links"));
  writeFileSync(join(f.base, "links", first.request_id + ".json"), "{");
  writeFileSync(join(f.base, "links", last.request_id + ".json"), JSON.stringify({
    goal_id: last.goal_id, agent_id: last.agent_id, request_id: last.request_id, goal_ref: ref,
    todo_ids: ["todo_linked"], evidence_ids: [],
  }));
  const prepared = await f.call("receiver_read");
  const items = (prepared.result as JsonObject).items as JsonObject[];
  assert.deepEqual(items.map(item => item.request_id), [first.request_id, last.request_id]);
  assert.equal(items[0].warnings, undefined);
  assert.equal(prepared.completed, undefined);
  assert.equal(prepared.followthrough, undefined);
  assert.equal(existsSync(join(f.base, "reads")), false);
});

test("input-provider work defers receipts until finalization", async t => {
  const f = fixture(t), request = f.publish(1, {brief: {inputs: [{ref: "artifact.txt"}]}});
  const prepared = await f.call("receiver_read");
  assert.equal(prepared.completed, undefined);
  assert.deepEqual(readdirSync(f.base), ["entries"]);
  const final = await f.call("record_read", {items: [request], deliveries: prepared.deliveries,
    work_observations: [{kind: "pending", recorded_decision: null, linked_todos: [], evidence_refs: [], evidence_unavailable: false}],
    include_context: true});
  assert.equal((final.followthrough as JsonObject[])[0].step, "assess_request");
  assert.equal(((final.context as JsonObject).unfinished_delegations as JsonObject).incoming_count, 1);
  assert.equal(JSON.parse(readFileSync(join(f.base, "reads", request.request_id + ".json"), "utf8")).kind, "receiver_cli_read");
});

for (const bytes of [Buffer.from("\ufeff{}"), Buffer.from([0xff]), Buffer.alloc(128_001, 32)]) {
  test(`unreadable record bytes remain visible as incomplete evidence (${bytes.length})`, async t => {
    const f = fixture(t), request = f.publish(1);
    writeFileSync(join(f.folder, request.request_id + ".json"), bytes);
    await assert.rejects(f.call("receiver_read"), /manager context record/);
    const context = (await f.call("turn_context")).unfinished_delegations as JsonObject;
    assert.equal(context.unavailable_count, 1);
    assert.equal(context.scan_complete, false);
    assert.deepEqual(readdirSync(f.base), ["entries"]);
  });
}

test("a valid record at the byte limit retains its complete content", async t => {
  const f = fixture(t), request = f.publish(1);
  const path = join(f.folder, request.request_id + ".json");
  const original = readFileSync(path);
  writeFileSync(path, Buffer.concat([original, Buffer.alloc(128_000 - original.length, 32)]));
  const result = (await f.call("pending", {request_id: request.request_id})).result as JsonObject;
  assert.equal((result.items as JsonObject[])[0].message, request.message);
});

test("malformed receipts retain the request and recovery advice", async t => {
  const f = fixture(t), request = f.publish(1);
  mkdirSync(join(f.base, "decisions"));
  writeFileSync(join(f.base, "decisions", request.request_id + ".json"), "{broken");
  const response = await f.call("receiver_read"), item = ((response.result as JsonObject).items as JsonObject[])[0];
  assert.equal(item.inbox_state, "receipt_unavailable");
  assert.equal(item.recorded_decision, null);
  assert.equal((response.followthrough as JsonObject[])[0].step, "recover_evidence");
  assert.equal(readFileSync(join(f.base, "decisions", request.request_id + ".json"), "utf8"), "{broken");
});

test("unreadable source content is incomplete evidence rather than coerced prose", async t => {
  const f = fixture(t);
  f.publish(1, {message: {text: "unreadable"}});
  await assert.rejects(f.call("receiver_read"), /invalid Inbox source content/);
  const context = (await f.call("turn_context")).unfinished_delegations as JsonObject;
  assert.equal(context.scan_complete, false);
  assert.equal(context.unavailable_count, 1);
  assert.deepEqual(context.items, []);
  assert.deepEqual(readdirSync(f.base), ["entries"]);
});

for (const status of [null, ["queued"]]) {
test(`malformed delivery status retains its recovery distinction (${JSON.stringify(status)})`, async t => {
  const f = fixture(t), request = f.publish(1), folder = join(f.base, "replies", request.request_id);
  mkdirSync(folder, {recursive: true});
  mkdirSync(join(f.base, "decisions"));
  const identity = Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref"].map(key => [key, request[key as keyof typeof request]]));
  writeFileSync(join(f.base, "decisions", request.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
  writeFileSync(join(folder, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion", decision: "adopt", text: "Findings"}));
  writeFileSync(join(folder, "conclusion.delivery.json"), JSON.stringify({status}));
  const context = (await f.call("turn_context")).unfinished_delegations as JsonObject;
  const agenda = context.items as JsonObject[];
  if (status === null) {
    assert.equal((agenda[0].returns as JsonObject[])[0].status, "explicit_unverified");
    assert.equal(agenda[0].step, "await_return_delivery");
  } else assert.equal(agenda[0].step, "recover_evidence");
});
}

test("a legal combined Inbox and peer-return page retains content beyond the inline wire budget", async t => {
  const f = fixture(t), message = "x".repeat(50_000), text = "😀".repeat(20_000);
  const operations = join(f.base, "peer-operations", targets.exact);
  const receiver = join(f.base, "entries", "5ab0deb53efce4b1d0cf830afb67ce662e0e9aff3127e2424a4ce768212b5586");
  for (const folder of [operations, receiver, join(f.base, "decisions"), join(f.base, "roundtrips")]) mkdirSync(folder, {recursive: true});
  for (let n = 1; n <= 20; n++) {
    f.publish(n, {message});
    const row = f.row(100 + n, {agent_id: "reviewer", source_kind: "peer", source_agent_id: "worker",
      brief: {schema_version: "collaboration_brief_v0", purpose: "Independent review", context: "Inspect the artifact",
        constraints: [], inputs: [], acceptance: ["Return findings"], return_requirement: "Reply to the requester"}});
    const identity = Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref"].map(key => [key, row[key as keyof typeof row]]));
    writeFileSync(join(receiver, row.request_id + ".json"), JSON.stringify(row));
    writeFileSync(join(operations, row.request_id + ".json"), JSON.stringify(row));
    writeFileSync(join(f.base, "roundtrips", row.request_id + ".json"), JSON.stringify(identity));
    writeFileSync(join(f.base, "decisions", row.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
    const replies = join(f.base, "replies", row.request_id);
    mkdirSync(replies, {recursive: true});
    writeFileSync(join(replies, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion",
      decision: "adopt", text, created_at: "2026-10-19T00:00:00Z"}));
  }
  const observed = await f.call("receiver_read"), page = observed.result as JsonObject;
  assert.equal(observed.completed, true);
  assert.equal(Buffer.byteLength(JSON.stringify(observed)) > 2 * 1024 * 1024, true);
  assert.equal((page.items as JsonObject[]).length, 20);
  assert.equal(((page.peer_returns as JsonObject).items as JsonObject[]).length, 20);
  for (const item of page.items as JsonObject[]) assert.equal(item.message, message);
  for (const item of (page.peer_returns as JsonObject).items as JsonObject[]) assert.equal(item.text, text);
});

test("peer-return transport reads remain pending until a concrete model Turn receives them", async t => {
  const f = fixture(t), operations = join(f.base, "peer-operations", targets.exact);
  const receiver = join(f.base, "entries", "5ab0deb53efce4b1d0cf830afb67ce662e0e9aff3127e2424a4ce768212b5586");
  const row = f.row(101, {agent_id: "reviewer", source_kind: "peer", source_agent_id: "worker",
    brief: {schema_version: "collaboration_brief_v0", purpose: "Independent review", context: "Inspect",
      constraints: [], inputs: [], acceptance: ["Return findings"], return_requirement: "Reply"}});
  const identity = Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref"]
    .map(key => [key, row[key as keyof typeof row]]));
  for (const folder of [operations, receiver, join(f.base, "decisions"), join(f.base, "roundtrips")]) {
    mkdirSync(folder, {recursive: true});
  }
  writeFileSync(join(receiver, row.request_id + ".json"), JSON.stringify(row));
  writeFileSync(join(operations, row.request_id + ".json"), JSON.stringify(row));
  writeFileSync(join(f.base, "roundtrips", row.request_id + ".json"), JSON.stringify(identity));
  writeFileSync(join(f.base, "decisions", row.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
  const replies = join(f.base, "replies", row.request_id);
  mkdirSync(replies, {recursive: true});
  writeFileSync(join(replies, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion",
    decision: "adopt", text: "Checked result", created_at: "2026-10-19T00:00:00Z",
    remaining_work: {summary: "Read the final package", resume_when: "The package becomes available"}}));
  const delivery = join(replies, "conclusion.delivery.json");

  await assert.rejects(f.call("receiver_read", {turn_instance_id: "bad/turn"}), /work Turn identity is invalid/);
  assert.throws(() => readFileSync(delivery), /ENOENT/);
  await f.call("receiver_read");
  const transport = JSON.parse(readFileSync(delivery, "utf8"));
  assert.equal(transport.kind, "requester_cli_read");
  assert.equal(transport.model_turn, undefined);
  const receiverView = (await f.call("pending", {attention_only: true, agent_id: "reviewer"})).result as JsonObject;
  assert.deepEqual(receiverView.items, []);
  assert.equal((receiverView.open_request_summaries as JsonObject[])[0].request_id, row.request_id);
  await f.call("receiver_read", {turn_instance_id: "turn-a"});
  const supplied = readFileSync(delivery);
  assert.deepEqual(JSON.parse(supplied.toString()).model_turn,
    {turn_instance_id: "turn-a", supplied_at: "2026-10-19T00:00:00.000000+00:00"});
  await f.call("receiver_read", {turn_instance_id: "turn-a"});
  assert.deepEqual(readFileSync(delivery), supplied);
  await f.call("receiver_read", {turn_instance_id: "turn-b"});
  assert.equal(JSON.parse(readFileSync(delivery, "utf8")).model_turn.turn_instance_id, "turn-b");
});

test("Task lookup checks the current Goal lifetime and validates the entire link receipt", async t => {
  const f = fixture(t);
  const folder = join(f.base, "links");
  mkdirSync(folder);
  const old = {...ref, goal_instance_id: "ginst_" + "b".repeat(32)};
  const rows = [f.row(1), f.row(2, {goal_ref: old}), f.row(3), f.row(4), f.row(5)];
  for (const [i, row] of rows.entries()) {
    if (i === 4) continue;
    writeFileSync(join(folder, row.request_id + ".json"), JSON.stringify({
      goal_id: row.goal_id, goal_ref: row.goal_ref, request_id: row.request_id,
      agent_id: i === 2 ? "other" : row.agent_id, todo_ids: ["todo_first", "todo_next"],
      evidence_ids: i === 3 ? ["bad"] : [],
    }));
  }
  const before = sourceBytes(folder);
  const match = (id: string) => f.call("receipt_states", {rows, related_todo_id: id});
  assert.deepEqual(await match("todo_next"), {matches: [true, false, false, false, false], unreadable: 2});
  assert.deepEqual(await match("todo_nex"), {matches: rows.map(() => false), unreadable: 2});
  await assert.rejects(match("not-a-task"), /Todo/);
  assert.deepEqual(sourceBytes(folder), before);
});

test("only a matching peer delivery and consumption expose the requester decision to owner status", async t => {
  const f = fixture(t);
  const row = f.row(101, {source_kind: "peer", source_agent_id: "reviewer"});
  const replies = join(f.base, "replies", row.request_id);
  for (const dir of [replies, join(f.base, "decisions"), join(f.base, "roundtrips")]) mkdirSync(dir, {recursive: true});
  const identity = {request_id: row.request_id, goal_id: row.goal_id, agent_id: row.agent_id, source_id: row.source_id, goal_ref: ref};
  writeFileSync(join(f.base, "decisions", row.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
  writeFileSync(join(f.base, "roundtrips", row.request_id + ".json"), JSON.stringify(identity));
  writeFileSync(join(replies, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion",
    text: "Reviewed", decision: "adopt", created_at: "2026-10-19T00:00:00Z"}));
  const delivery = {status: "delivered", kind: "requester_cli_read", request_id: row.request_id,
    result_key: "conclusion", goal_ref: ref, model_turn: {turn_instance_id: "turn-a"}};
  const scope = {request_id: row.request_id, goal_id: row.goal_id, goal_ref: ref, agent_id: "reviewer"};
  const consumed = {...scope, disposition: "accepted", turn_instance_id: "turn-a"};
  async function observe(receipt: JsonObject, sent: JsonObject, owner = true) {
    writeFileSync(join(replies, "conclusion.delivery.json"), JSON.stringify(sent));
    writeFileSync(join(replies, "conclusion.consumed.json"), JSON.stringify(receipt));
    const before = sourceBytes(replies);
    const page = await f.call("receipt_states", {rows: [row], include_agenda: true, include_requester_disposition: owner});
    assert.deepEqual(sourceBytes(replies), before);
    assert.ok(!JSON.stringify(page).includes("turn-a"));
    return (page.return_items as JsonObject[][])[0][0].requester_disposition;
  }
  assert.equal(await observe(consumed, delivery), "accepted");
  assert.equal(await observe(consumed, delivery, false), undefined);
  assert.equal(await observe(scope, delivery), undefined);
  for (const patch of [{agent_id: "other"}, {request_id: "f".repeat(64)}, {goal_ref: {}},
    {result_key: "conclusion-00000001"}, {turn_instance_id: "turn-b"}, {disposition: "deferred"}]) {
    assert.equal(await observe({...consumed, ...patch}, delivery), undefined);
  }
  for (const patch of [{status: "queued"}, {error: "delivery_state_unreadable"}, {kind: "other"},
    {request_id: "f".repeat(64)}, {result_key: "conclusion-00000001"},
    {goal_ref: {}}, {model_turn: null}]) {
    assert.equal(await observe(consumed, {...delivery, ...patch}), undefined);
  }
});

for (const profile of ["legacy", "exact"] as const) {
  test(`${profile}: bound attention uses prior read receipts and preserves exact source reads`, async t => {
    const f = fixture(t, profile);
    const message = "Original evidence 來源 " + "😀".repeat(3000);
    const rows = Array.from({length: 12}, (_, index) => f.publish(index + 1, {message}));
    const [seen, queued, unread, conflictingRead, badDelivery, queuedDecision, unverifiedDecision, unverifiedConclusion, unverifiedFinal, deliveredFinal, queuedFinal, fresh] = rows;
    for (const folder of ["roundtrips", "decisions"]) {
      mkdirSync(join(f.base, folder), {recursive: true});
    }
    for (const row of rows.slice(0, -1)) {
      const {request_id, goal_id, agent_id, source_id} = row;
      const identity = {request_id, goal_id, agent_id, source_id,
        ...(profile === "exact" ? {goal_ref: ref} : {})};
      writeFileSync(join(f.base, "roundtrips", request_id + ".json"), JSON.stringify(identity));
      writeFileSync(join(f.base, "decisions", request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
      if (row !== unread) await f.call("receiver_read", {request_id});
      const interim = row === queuedDecision || row === unverifiedDecision;
      const unverified = row === unverifiedDecision || row === unverifiedConclusion || row === unverifiedFinal;
      const terminal = row === unverifiedFinal || row === deliveredFinal || row === queuedFinal;
      if (!interim && !unverified && !terminal && row !== queued && row !== badDelivery) continue;
      const replies = join(f.base, "replies", request_id);
      const phase = interim ? "decision" : "conclusion";
      mkdirSync(replies, {recursive: true});
      writeFileSync(join(replies, phase + ".json"), JSON.stringify({...identity, phase,
        decision: "adopt", text: "Verified the first check", created_at: "2026-10-19T00:00:00Z",
        ...(interim || terminal ? {} : {remaining_work: {summary: "One check remains", resume_when: "Package ready"}})}));
      if (unverified) writeFileSync(join(replies, phase + ".delivery.json"),
        JSON.stringify({status: "verification_required", error: "provider_delivery_unverified"}));
      if (row === deliveredFinal) writeFileSync(join(replies, "conclusion.delivery.json"),
        JSON.stringify(deliveredMessage(request_id, "conclusion")));
      if (row === badDelivery) writeFileSync(join(replies, phase + ".delivery.json"), "{malformed");
    }
    const inconsistent = join(f.base, "reads", conflictingRead.request_id + ".json");
    const badReceipt = JSON.parse(readFileSync(inconsistent, "utf8"));
    writeFileSync(inconsistent, JSON.stringify({...badReceipt, agent_id: "another-agent"}));
    const seenReceipt = join(f.base, "reads", seen.request_id + ".json");
    const recorded = readFileSync(seenReceipt);
    const baseline = (await f.call("pending", {attention_only: true})).result as JsonObject;
    const finalFolder = join(f.base, "replies", unverifiedFinal.request_id);
    const finalBefore = sourceBytes(finalFolder);
    const bound = (await f.call("receiver_read", {attention_only: true, turn_instance_id: "turn-one"})).result as JsonObject;
    const summaries = bound.open_request_summaries as JsonObject[];
    assert.deepEqual(summaries.map(item => item.request_id), [seen.request_id, queued.request_id, queuedDecision.request_id]);
    assert.equal(summaries[0].decision, "adopt");
    assert.equal(summaries[0].step, "review_request_work");
    assert.equal(summaries[1].pending_return_count, 1);
    assert.equal((summaries[1].returns as JsonObject[])[0].status, "queued");
    assert.deepEqual(summaries[1].remaining_work, {summary: "One check remains", resume_when: "Package ready"});
    const full = bound.items as JsonObject[];
    assert.deepEqual(full.map(item => item.request_id), [unread.request_id, conflictingRead.request_id,
      badDelivery.request_id, unverifiedDecision.request_id, unverifiedConclusion.request_id, unverifiedFinal.request_id,
      fresh.request_id]);
    for (const [row, phase] of [[unverifiedDecision, "decision"], [unverifiedConclusion, "conclusion"], [unverifiedFinal, "conclusion"]] as const) {
      const item = full.find(candidate => candidate.request_id === row.request_id)!;
      assert.equal(item.message, message);
      const [delivery] = item.return_replies as JsonObject[];
      assert.equal(delivery.phase, phase);
      assert.equal(delivery.status, "verification_required");
      assert.match(String(delivery.next_action), /manager-inbox status/);
      const status = (await f.call("receipt_states", {rows: [row], return_statuses_only: true})).return_items as JsonObject[][];
      assert.equal(status[0][0].status, delivery.status);
    }
    const final = full.find(item => item.request_id === unverifiedFinal.request_id)!;
    assert.equal(final.inbox_state, "settled");
    assert.equal(final.remaining_work, undefined);
    assert.match(String(final.next_action), /manager-inbox status/);
    assert.equal((bound.open_request_summaries as JsonObject[]).some(item => item.request_id === deliveredFinal.request_id), false);
    assert.deepEqual(sourceBytes(finalFolder), finalBefore);
    assert.equal((baseline.items as JsonObject[]).length, rows.length - 3);
    const unbound = (await f.call("receiver_read", {attention_only: true})).result as JsonObject;
    assert.equal((unbound.items as JsonObject[]).length, rows.length - 3);
    assert.equal((unbound.items as JsonObject[]).find(item => item.request_id === unverifiedDecision.request_id)!.return_replies, undefined);
    assert.deepEqual(readFileSync(seenReceipt), recorded);
    assert.equal(readFileSync(inconsistent, "utf8"), JSON.stringify({...badReceipt, agent_id: "another-agent"}));
    const exact = (await f.call("receiver_read", {request_id: queued.request_id, turn_instance_id: "turn-one"})).result as JsonObject;
    assert.equal((exact.items as JsonObject[])[0].message, message);
    assert.deepEqual((exact.items as JsonObject[])[0].remaining_work, summaries[1].remaining_work);

    writeFileSync(join(finalFolder, "conclusion.delivery.json"),
      JSON.stringify(deliveredMessage(unverifiedFinal.request_id, "conclusion")));
    writeFileSync(join(f.base, "replies", queuedFinal.request_id, "conclusion.delivery.json"),
      JSON.stringify({status: "verification_required", error: "provider_delivery_unverified"}));
    const freshView = (await f.call("receiver_read", {attention_only: true, turn_instance_id: "turn-two"})).result as JsonObject;
    const freshItems = freshView.items as JsonObject[];
    assert.equal(freshItems.some(item => item.request_id === unverifiedFinal.request_id), false);
    const late = freshItems.find(item => item.request_id === queuedFinal.request_id)!;
    assert.equal(late.inbox_state, "settled");
    assert.equal(late.message, message);
    assert.equal((late.return_replies as JsonObject[])[0].status, "verification_required");
  });
}

test("a large private agenda lets another runtime request finish before the scan completes", async t => {
  const large = fixture(t), other = fixture(t);
  for (let n = 1; n <= 256; n++) large.publish(n);
  let finished = false;
  const scanning = large.call("turn_context").then(context => {finished = true; return context;});
  const independent = await other.call("turn_context");
  assert.equal((independent.unfinished_delegations as JsonObject).incoming_count, 0);
  assert.equal(finished, false);
  assert.equal(((await scanning).unfinished_delegations as JsonObject).incoming_count, 256);
});

for (const profile of ["legacy", "exact"] as const) {
  test(`${profile}: a complete result chain preserves its remainder, delivery and corruption boundaries`, async t => {
    const f = fixture(t, profile), row = f.publish(1);
    const identity = Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref"]
      .filter(key => Object.hasOwn(row, key)).map(key => [key, row[key as keyof typeof row]]));
    const replies = join(f.base, "replies", row.request_id);
    for (const folder of [replies, join(f.base, "decisions"), join(f.base, "roundtrips")]) mkdirSync(folder, {recursive: true});
    writeFileSync(join(f.base, "decisions", row.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
    writeFileSync(join(f.base, "roundtrips", row.request_id + ".json"), JSON.stringify(identity));
    const remaining_work = {summary: "Validate the packaged repair", resume_when: "The isolated package is available"};
    const key = (n: number) => n ? "conclusion-" + String(n).padStart(8, "0") : "conclusion";
    function confirmDelivery(n: number) {
      const hash = createHash("sha256").update(`["${row.request_id}", "${key(n)}"]`).digest("hex");
      writeFileSync(join(replies, key(n) + ".delivery.json"),
        JSON.stringify({status: "delivered", message_id: "handoff." + hash}));
    }
    for (let n = 0; n < 4; n++) {
      writeFileSync(join(replies, key(n) + ".json"), JSON.stringify({...identity, phase: "conclusion", decision: "adopt",
        text: "Recorded evidence " + n + "😀".repeat(2000), remaining_work,
        ...(n ? {result_key: key(n), previous_result_key: key(n - 1), update_id: "evidence-" + n} : {})}));
      confirmDelivery(n);
    }
    const card = await f.call("receipt_states", {rows: [row], include_return_statuses: true});
    const latest = (card.items as JsonObject[])[0];
    assert.equal(latest.latest_result_key, key(3));
    assert.deepEqual(latest.remaining_work, remaining_work);
    const statuses = (card.return_items as JsonObject[][])[0];
    assert.deepEqual(statuses.map(r => r.result_key ?? r.phase), [key(0), key(1), key(2), key(3)]);
    assert.ok(statuses.every(r => r.status === "delivered" && !("text" in r) && !("remaining_work" in r)));
    assert.equal(card.agenda_items, undefined);
    const original = sourceBytes(replies);
    const pending = (await f.call("pending")).result as JsonObject;
    assert.deepEqual((pending.items as JsonObject[])[0].remaining_work, remaining_work);
    const attention = (await f.call("receiver_read", {attention_only: true})).result as JsonObject;
    assert.deepEqual(attention.items, []);
    assert.equal(attention.has_more, false);
    assert.equal((attention.open_request_summaries as JsonObject[])[0].request_id, row.request_id);
    assert.equal(readdirSync(f.base).includes("reads"), false);
    const agenda = (await f.call("turn_context")).unfinished_delegations as JsonObject;
    assert.equal(agenda.incoming_count, 1);
    assert.equal((agenda.items as JsonObject[])[0].step, "review_request_work");
    assert.deepEqual(sourceBytes(replies), original);

    const damaged = join(replies, key(2) + ".json"), bytes = readFileSync(damaged, "utf8");
    const corrupt = JSON.parse(bytes);
    corrupt.previous_result_key = "conclusion";
    writeFileSync(damaged, JSON.stringify(corrupt));
    const failed = (await f.call("pending", {attention_only: true})).result as JsonObject;
    assert.equal((failed.items as JsonObject[])[0].inbox_state, "receipt_unavailable");
    const unavailable = (await f.call("turn_context")).unfinished_delegations as JsonObject;
    assert.equal((unavailable.items as JsonObject[])[0].step, "recover_evidence");
    writeFileSync(damaged, bytes);
    assert.deepEqual(sourceBytes(replies), original);

    writeFileSync(join(replies, key(4) + ".json"), JSON.stringify({...identity, phase: "conclusion", decision: "adopt",
      text: "The requested package passed validation.", result_key: key(4), previous_result_key: key(3), update_id: "validated"}));
    const queued = (await f.call("turn_context")).unfinished_delegations as JsonObject;
    assert.equal((queued.items as JsonObject[])[0].step, "await_return_delivery");
    confirmDelivery(4);
    assert.deepEqual(((await f.call("turn_context")).unfinished_delegations as JsonObject).items, []);
    for (let n = 2; n <= 22; n++) f.publish(n);
    const first = (await f.call("pending", {attention_only: true})).result as JsonObject;
    assert.equal(first.has_more, true);
    await assert.rejects(f.call("pending", {cursor: first.next_cursor}), /pending request cursor scope mismatch/);
    const last = (await f.call("pending", {attention_only: true, cursor: first.next_cursor})).result as JsonObject;
    assert.equal(last.has_more, false);
    assert.equal((last.items as JsonObject[])[0].request_id, f.row(22).request_id);
  });
}

test("attention pagination retains a delivered remainder outside the compact agenda", async t => {
  const f = fixture(t);
  for (let n = 1; n <= 20; n++) f.publish(n);
  const row = f.publish(21);
  const identity = {goal_id: row.goal_id, goal_ref: ref, agent_id: row.agent_id,
    request_id: row.request_id, source_id: row.source_id};
  const replies = join(f.base, "replies", row.request_id);
  for (const folder of [replies, join(f.base, "decisions"), join(f.base, "roundtrips")]) mkdirSync(folder, {recursive: true});
  writeFileSync(join(f.base, "decisions", row.request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
  writeFileSync(join(f.base, "roundtrips", row.request_id + ".json"), JSON.stringify(identity));
  const remaining_work = {summary: "Validate the package", resume_when: "The build is ready"};
  writeFileSync(join(replies, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion",
    decision: "adopt", text: "Source verification passed.", remaining_work}));
  writeFileSync(join(replies, "conclusion.delivery.json"), JSON.stringify(deliveredMessage(row.request_id, "conclusion")));

  const first = await f.call("receiver_read", {attention_only: true});
  const firstPage = first.result as JsonObject, context = first.context as JsonObject;
  assert.equal((firstPage.items as JsonObject[]).length, 20);
  assert.equal(((context.unfinished_delegations as JsonObject).items as JsonObject[])
    .some(item => item.request_id === row.request_id), false);
  assert.deepEqual(firstPage.open_request_summaries, []);
  assert.equal(firstPage.has_more, true);

  const last = (await f.call("receiver_read", {attention_only: true, cursor: firstPage.next_cursor})).result as JsonObject;
  assert.deepEqual(last.items, []);
  assert.equal(last.has_more, false);
  assert.equal(last.next_cursor, null);
  const [summary] = last.open_request_summaries as JsonObject[];
  assert.equal(summary.request_id, row.request_id);
  assert.equal(summary.request_revision, 1);
  assert.equal(summary.step, "review_request_work");
  assert.deepEqual(summary.remaining_work, remaining_work);
  assert.equal(JSON.stringify(summary).includes("PRIVATE_LONG_SOURCE"), false);
  assert.equal(readdirSync(join(f.base, "reads")).includes(row.request_id + ".json"), false);
  const exact = (await f.call("receiver_read", {request_id: row.request_id})).result as JsonObject;
  assert.equal((exact.items as JsonObject[])[0].message, row.message);
});

test("the attention cursor reaches all open sent requests without redelivering a peer result", async t => {
  const f = fixture(t), operations = join(f.base, "peer-operations", targets.exact);
  const receiver = join(f.base, "entries", "5ab0deb53efce4b1d0cf830afb67ce662e0e9aff3127e2424a4ce768212b5586");
  for (const folder of [operations, receiver, join(f.base, "decisions"), join(f.base, "roundtrips")]) {
    mkdirSync(folder, {recursive: true});
  }
  for (let n = 1; n <= 20; n++) f.publish(n);
  const sent = Array.from({length: 22}, (_, n) => f.row(101 + n, {
    agent_id: "reviewer", source_kind: "peer", source_agent_id: "worker",
    brief: {schema_version: "collaboration_brief_v0", purpose: "Independent review",
      context: "PRIVATE_LONG_SOURCE", constraints: [], inputs: [], acceptance: ["Return findings"], return_requirement: "Reply"},
  }));
  for (const row of sent) {
    writeFileSync(join(receiver, row.request_id + ".json"), JSON.stringify(row));
    writeFileSync(join(operations, row.request_id + ".json"), JSON.stringify(row));
  }
  const {request_id, goal_id, agent_id, source_id} = sent[0];
  const identity = {request_id, goal_id, agent_id, source_id, goal_ref: ref};
  writeFileSync(join(f.base, "roundtrips", request_id + ".json"), JSON.stringify(identity));
  writeFileSync(join(f.base, "decisions", request_id + ".json"), JSON.stringify({...identity, decision: "adopt"}));
  const replies = join(f.base, "replies", request_id);
  mkdirSync(replies, {recursive: true});
  writeFileSync(join(replies, "conclusion.json"), JSON.stringify({...identity, phase: "conclusion",
    decision: "adopt", text: "Checked result", created_at: "2026-10-19T00:00:00Z"}));

  const open = (await f.call("receiver_read", {attention_only: true, turn_instance_id: "turn-original"})).result as JsonObject;
  assert.equal((open.items as JsonObject[]).length, 20);
  assert.deepEqual(open.open_request_summaries, []);
  const result = (page: JsonObject) => ((page.peer_returns as JsonObject).items as JsonObject[])[0];
  assert.equal(Object.hasOwn(result(open), "result_key"), false);
  const privateRead = await f.call("receiver_read", {attention_only: true, turn_instance_id: "turn-work",
    private_work_answer: true});
  assert.equal(result(privateRead.result as JsonObject).result_key, "conclusion");
  const originalReceipt = sourceBytes(replies);
  await assert.rejects(f.call("pending", {cursor: open.next_cursor}), /pending request cursor scope mismatch/);
  await assert.rejects(f.call("pending", {attention_only: true, cursor: open.next_cursor, agent_id: "other"}),
    /pending request cursor scope mismatch/);

  const next = await f.call("receiver_read", {attention_only: true, cursor: open.next_cursor, turn_instance_id: "turn-other"});
  assert.equal(next.outgoing_continuation, true);
  const second = next.result as JsonObject;
  assert.equal(second.unavailable_count, 0);
  assert.equal((second.open_request_summaries as JsonObject[]).length, 20);
  assert.equal((second.open_request_summaries as JsonObject[])[0].step, "consume_peer_result");
  assert.deepEqual(second.items, []);
  assert.equal(second.peer_returns, undefined);
  writeFileSync(join(operations, "f".repeat(64) + ".json"), "{malformed");
  const last = (await f.call("receiver_read", {attention_only: true, cursor: second.next_cursor})).result as JsonObject;
  assert.equal(last.has_more, false);
  assert.equal(last.next_cursor, null);
  assert.equal(last.unavailable_count, 1);
  assert.equal(last.peer_returns, undefined);
  const summaries = [...second.open_request_summaries as JsonObject[], ...last.open_request_summaries as JsonObject[]];
  assert.deepEqual(summaries.map(row => row.request_id), sent.map(row => row.request_id));
  assert.ok(summaries.every(row => row.direction === "outgoing" && row.request_revision === 1));
  assert.doesNotMatch(JSON.stringify(summaries), /PRIVATE_LONG_SOURCE|Checked result/);
  assert.deepEqual(sourceBytes(replies), originalReceipt);
});
test("terminal attention page reports unreadable sent requests even without a continuation", async t => {
  const f = fixture(t);
  const operations = join(f.base, "peer-operations", targets.exact);
  mkdirSync(operations, {recursive: true});
  const request = f.row(101, {agent_id: "reviewer", source_kind: "peer", source_agent_id: "worker"});
  writeFileSync(join(operations, request.request_id + ".json"), JSON.stringify(request));
  const before = sourceBytes(operations);

  const ordinary = (await f.call("pending")).result as JsonObject;
  assert.equal(ordinary.unavailable_count, undefined);
  const attention = (await f.call("pending", {attention_only: true})).result as JsonObject;
  assert.deepEqual(attention.items, []);
  assert.deepEqual(attention.open_request_summaries, []);
  assert.equal(attention.next_cursor, null);
  assert.equal(attention.unavailable_count, 1);
  assert.deepEqual(sourceBytes(operations), before);
});

test("reconciliation ages use the first open instant and preserve a backward or missing clock", async t => {
  const f = fixture(t);
  const row = f.publish(1);
  const folder = join(f.base, "replies", row.request_id);
  mkdirSync(folder, {recursive: true});
  writeFileSync(join(folder, "conclusion.json"), JSON.stringify({...row, phase: "conclusion"}));
  const path = join(folder, "conclusion.delivery.json");
  const start = "2026-10-19T00:00:00.000001Z";
  writeFileSync(path, JSON.stringify({status: "explicit_unverified", unverified_since: start}));
  for (const [clock, age, due] of [
    ["00:00:00.000000", null, null], ["00:01:00.000000", 59, false], ["00:01:00.000001", 60, true],
  ] as const) {
    const report = await f.call("reconciliation", {offset: 0, limit: 1, escalate_after_seconds: 60,
      observed_at: "2026-10-19T" + clock + "Z"});
    const [item] = report.rows as JsonObject[];
    assert.equal(item.age_seconds, age);
    assert.equal(item.escalation_due, due);
    assert.equal(item.unverified_since, start);
  }
  for (const corrupt of [{}, {status: {nested: "unsafe"}}, {status: "delivered", goal_ref: {goal_id: "other"}},
    {status: "verification_required", attempt: {message_ref: "untrusted"}}]) {
    writeFileSync(path, JSON.stringify(corrupt));
    const report = await f.call("reconciliation", {offset: 0, limit: 1});
    const [item] = report.rows as JsonObject[];
    assert.equal(item.mode, "manual");
    assert.equal(item.reason, "delivery_state_unreadable");
    assert.equal(item.age_seconds, null);
    assert.equal(item.attempt_evidence, null);
  }
});

test("reconciliation includes historical admissions with unknown dispatch and age", async t => {
  const f = fixture(t);
  const paths: string[] = [];
  for (const [index, fields] of [[1, {}], [2, {dispatch_started: false}]] as const) {
    const row = f.publish(index);
    const folder = join(f.base, "replies", row.request_id);
    mkdirSync(folder, {recursive: true});
    writeFileSync(join(folder, "conclusion.json"), JSON.stringify({...row, phase: "conclusion"}));
    const path = join(folder, "conclusion.delivery.json");
    writeFileSync(path, JSON.stringify({status: "admitted", goal_ref: ref, admission: {token: "retained", ...fields}}));
    paths.push(path);
  }
  const before = paths.map(path => readFileSync(path));
  const report = await f.call("reconciliation", {offset: 0, limit: 2, escalate_after_seconds: 60});
  assert.equal(report.scan_complete, true);
  assert.equal(report.open_count, 1);
  assert.equal(report.unknown_age_count, 1);
  const [item] = report.rows as JsonObject[];
  assert.equal((report.rows as JsonObject[]).length, 1);
  assert.equal(item.request_id, f.row(1).request_id);
  assert.equal(item.mode, "automatic_check");
  assert.equal(item.unverified_since, null);
  assert.equal(item.age_seconds, null);
  assert.equal(item.escalation_due, null);
  assert.deepEqual(paths.map(path => readFileSync(path)), before);
});

test("isPeerMailboxBusy detects base and extended SQLITE_BUSY errors", () => {
  assert.equal(isPeerMailboxBusy(Object.assign(new Error("busy"), {code: "ERR_SQLITE_ERROR", errcode: 5})), true);
  assert.equal(isPeerMailboxBusy(Object.assign(new Error("busy"), {code: "ERR_SQLITE_ERROR", errcode: 261})), true);
  assert.equal(isPeerMailboxBusy(Object.assign(new Error("corrupt"), {code: "ERR_SQLITE_ERROR", errcode: 11})), false);
  assert.equal(isPeerMailboxBusy(new Error("other")), false);
});

test("pending scan yields to the event loop when the 2ms slice elapses below 128 items", async t => {
  const f = fixture(t);
  for (let n = 1; n <= 3; n++) f.publish(n);
  let clock = 0;
  t.mock.method(performance, "now", () => (clock += 3));
  let yielded = false;
  const pending = f.call("pending");
  setImmediate(() => { yielded = true; });
  const page = (await pending).result as JsonObject;
  assert.equal((page.items as JsonObject[]).length, 3);
  assert.equal(yielded, true);
});
