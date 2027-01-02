import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFile, writeFile, rm, symlink} from "node:fs/promises";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {commitLocalAuthorityShadowEntry} from "../../loopx/control_plane/coordination/local_authority_shadow.ts";
import {deliverShadowEntry} from "../../loopx/control_plane/coordination/shadow_entry_delivery.ts";
import {
  classifyMarkerlessSourceEvidence, observeMarkerlessSourceDigest,
  type MarkerlessSourceEvidenceObservation, type MarkerlessSourceEvidenceVerdict,
} from "../../loopx/control_plane/coordination/shadow_entry_evidence.ts";
import {outboxEntryFileName} from "../../loopx/control_plane/coordination/local_authority_shadow_outbox.ts";
import {fixture, pendingEntry, projection, settleFiles, sha, todo, entrySelection as selection} from "./shadow_file_fixture.ts";

const GOAL_A = {
  goal_id: "goal-a",
  goal_instance_id: "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
};
const GOAL_B = {
  goal_id: "goal-a",
  goal_instance_id: "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
};

function entryPath(r: JsonObject, phase: "prepared" | "committed" = "prepared"): string {
  return join(String(r.runtime_root), "authority-shadow", "outbox", String(r.goal_id), String(r.partition),
    outboxEntryFileName(Number(r.seq), String(r.entry_id), phase));
}

test("delivery derives marked commits and replays exact receipts after cleanup", async t => {
  const f = await fixture(t);
  const request = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]});
  const r = selection(request);
  const first = await deliverShadowEntry(r);
  assert.equal(first.outcome, "delivered");
  assert.equal(first.resolution, "committed");
  assert.equal(first.partition_digest, request.partition_digest);
  await settleFiles(f, request, first);
  const replay = await deliverShadowEntry(r);
  assert.equal(replay.outcome, "replayed");
  assert.equal(replay.resolution, first.resolution);
  assert.equal(replay.partition_digest, first.partition_digest);
  assert.equal(replay.provider_revision, first.provider_revision);
  assert.equal((await deliverShadowEntry({...r, prepared_sha256: sha("changed")})).reason_code, "outbox_receipt_mismatch");
});

test("exact delivery rejects an entry after the Goal alias is recreated", async t => {
  const f = await fixture(t, GOAL_A);
  const request = await pendingEntry(
    f,
    1,
    {handoff_mode: "hard_lease", todos: [todo()]},
  );
  const before = await f.store.loadAuthority();
  const rejected = await deliverShadowEntry({
    ...selection(request),
    goal_ref: GOAL_B,
  });
  assert.equal(rejected.outcome, "failed");
  assert.equal(rejected.reason_code, "stale_goal_instance");
  assert.deepEqual(await f.store.loadAuthority(), before);

  const delivered = await deliverShadowEntry(selection(request));
  assert.equal(delivered.outcome, "delivered");
});

for (const state of ["committed", "abandoned", "foreign"] as const) {
  test(`markerless Todo chooses ${state} from locked source bytes`, async t => {
    const f = await fixture(t);
    const old = await readFile(f.statePath);
    const request = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]}, {marker: false});
    if (state === "abandoned") await writeFile(f.statePath, old);
    if (state === "foreign") await writeFile(f.statePath, "Unrecorded primary state");
    const r = selection(request), before = await f.store.loadAuthority();
    const result = await deliverShadowEntry(r);
    if (state === "foreign") {
      assert.equal(result.reason_code, "source_transaction_unproved");
      assert.deepEqual(await f.store.loadAuthority(), before);
      return;
    }
    assert.equal(result.outcome, "delivered");
    assert.equal(result.resolution, state === "committed" ? "committed_proven_by_readback" : "abandoned");
    assert.equal(result.no_op, state === "abandoned");
    assert.equal(result.partition_digest, state === "abandoned" ? null : request.partition_digest);
    const loaded = await f.store.loadAuthority();
    assert.equal(loaded.status, "loaded");
    if (loaded.status === "loaded") assert.equal((loaded.head.todos as unknown[]).length, state === "committed" ? 1 : 0);
    const replay = await deliverShadowEntry(r);
    assert.equal(replay.outcome, "replayed");
    assert.equal(replay.resolution, result.resolution);
  });
}

test("later A→B→A evidence cannot turn a missing marker into abandonment", async t => {
  const f = await fixture(t), old = await readFile(f.statePath);
  const first = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]}, {marker: false});
  await pendingEntry(f, 2, {handoff_mode: "hard_lease", todos: []});
  await writeFile(f.statePath, old);
  const before = await f.store.loadAuthority();
  assert.equal((await deliverShadowEntry(selection(first))).reason_code, "source_transaction_unproved");
  assert.deepEqual(await f.store.loadAuthority(), before);
});

for (const field of ["resolution", "partition_projection", "partition_digest", "source_path"]) {
  test(`caller cannot supply ${field}`, async t => {
    const f = await fixture(t);
    const request = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]});
    const before = await f.store.loadAuthority();
    await assert.rejects(deliverShadowEntry({...selection(request), [field]: "invented"}), /shadow_entry_selection_invalid/);
    assert.deepEqual(await f.store.loadAuthority(), before);
  });
}

for (const changed of ["prepared", "marker", "symlink", "stale_lineage"] as const) {
  test(`changed ${changed} is rejected without a candidate commit`, async t => {
    if (changed === "symlink" && process.platform === "win32") {
      t.skip("file symlink creation needs Windows host privileges");
      return;
    }
    const f = await fixture(t);
    const request = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]});
    const r = selection(request), before = await f.store.loadAuthority();
    if (changed === "prepared" || changed === "marker") {
      const path = entryPath(r, changed === "marker" ? "committed" : "prepared");
      await writeFile(path, Buffer.concat([await readFile(path), Buffer.from("\n")]));
    } else if (changed === "symlink") {
      const path = entryPath(r), other = join(f.root, "aliased.json");
      await writeFile(other, await readFile(path)); await rm(path); await symlink(other, path);
    } else r.capture_lineage_id = "another-generation";
    const result = await deliverShadowEntry(r);
    assert.equal(result.outcome, "failed");
    assert.deepEqual(await f.store.loadAuthority(), before);
  });
}

test("concurrent selectors get one commit and the same derived resolution", async t => {
  const f = await fixture(t);
  const r = selection(await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]}, {marker: false}));
  const results = await Promise.all([deliverShadowEntry(r), deliverShadowEntry(r)]);
  assert.deepEqual(results.map(r => r.outcome).sort(), ["delivered", "replayed"]);
  assert.ok(results.every(r => r.resolution === "committed_proven_by_readback" && typeof r.partition_digest === "string"));
});

test("malformed UTF-8 is not silently repaired before JSON validation", async t => {
  const f = await fixture(t);
  const r = selection(await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]}));
  const bytes = await readFile(entryPath(r));
  const at = bytes.indexOf("Qualify");
  assert.ok(at > 0);
  bytes[at] = 0xff; // Buffer.toString would replace this inside an otherwise valid JSON string.
  await writeFile(entryPath(r), bytes);
  r.prepared_sha256 = sha(bytes);
  const before = await f.store.loadAuthority();
  assert.equal((await deliverShadowEntry(r)).outcome, "failed");
  assert.deepEqual(await f.store.loadAuthority(), before);
});

test("retained receipt replay validates the complete lineage, not only its id", async t => {
  const f = await fixture(t);
  const request = await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]});
  const r = selection(request), first = await deliverShadowEntry(r);
  assert.equal(first.outcome, "delivered");
  await settleFiles(f, request, first);
  // A real unrelated candidate commit has no capture-source receipt and breaks lineage.
  const head = await f.store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") return;
  await f.store.commitAuthority({expected_provider_revision: head.provider_revision, operation_id: "foreign-write",
    next_projection: head.head, receipts: [], events: []});
  assert.equal((await deliverShadowEntry(r)).outcome, "failed");
});

test("markerless recovery holds the primary lock through the real candidate commit", async t => {
  const {acquireFileMutationLock} = await import("../../loopx/control_plane/effect_runtime_io.ts");
  const f = await fixture(t);
  const r = selection(await pendingEntry(f, 1, {handoff_mode: "hard_lease", todos: [todo()]}, {marker: false}));
  const commit = f.store.commitAuthority.bind(f.store);
  let observed = false;
  f.store.commitAuthority = async request => {
    await assert.rejects(acquireFileMutationLock(f.statePath, process.pid, 0), {code: "mutation_lock_timeout"});
    observed = true;
    return await commit(request);
  };
  assert.equal((await deliverShadowEntry(r, {openStore: () => f.store})).outcome, "delivered");
  assert.equal(observed, true);
});

test("duplicate lease identities reject before candidate delivery", async t => {
  const f = await fixture(t);
  const lease = {schema_version: "task_lease_v0", goal_id: "goal-a", todo_id: "todo_one", owner: "agent-a",
    version: 1, lease_epoch: 1, status: "active", updated_at: "2026-09-06T00:00:00Z"};
  const r = selection(await pendingEntry(f, 1, {leases: [lease, lease]}, {partition: "leases"}));
  const before = await f.store.loadAuthority();
  assert.equal((await deliverShadowEntry(r)).reason_code, "source_lease_identity_mismatch");
  assert.deepEqual(await f.store.loadAuthority(), before);
});

const policies = ["derive_from_source", "assert_recorded"] as const;
const witnesses: (MarkerlessSourceEvidenceObservation & {verdict: MarkerlessSourceEvidenceVerdict})[] = [];

test("markerless evidence covers all 64 policy, claim, tail and digest combinations", () => {
  const a = sha("A"), b = sha("B"), c = sha("C");
  assert.equal(observeMarkerlessSourceDigest(null, null, null), "ambiguous_equal_digests");
  assert.equal(observeMarkerlessSourceDigest(c, a, a), "ambiguous_equal_digests");
  assert.equal(observeMarkerlessSourceDigest(null, null, a), "distinct_matches_next");
  assert.equal(observeMarkerlessSourceDigest(null, a, null), "distinct_matches_previous");
  assert.equal(observeMarkerlessSourceDigest(null, b, a), "matches_neither");
  const samples = [
    [b, b, a, "distinct_matches_next", "committed_proven_by_readback"],
    [a, b, a, "distinct_matches_previous", "abandoned"],
    [a, a, a, "ambiguous_equal_digests", "unproved"],
    [c, b, a, "matches_neither", "unproved"],
  ] as const;
  for (const policy of policies) {
    for (const recorded of ["committed", "committed_proven_by_readback", "abandoned", "unproved"] as const) {
      for (const outbox_tail of ["clean", "later_or_foreign"] as const) {
        for (const [observed, next, previous, relation, proven] of samples) {
          const digest_relation = observeMarkerlessSourceDigest(observed, next, previous);
          assert.equal(digest_relation, relation);
          const observation = {policy, recorded, outbox_tail, digest_relation};
          const verdict = classifyMarkerlessSourceEvidence(observation);
          const rejected = outbox_tail !== "clean" || (policy === "assert_recorded" && recorded !== proven);
          assert.equal(verdict, rejected ? "unproved" : proven, JSON.stringify(observation));
          witnesses.push({...observation, verdict});
        }
      }
    }
  }
  assert.equal(witnesses.length, 64);
});

async function evidenceStore(t: test.TestContext, file: FileAuthorityStore, sqlite: boolean) {
  if (!sqlite) {
    const open = () => new FileAuthorityStore(file.directory, "goal-a", {existingOnly: true});
    return {openStore: open, reopen: open};
  }

  // Managed bootstrap only issues File bindings. Copy its one real transaction
  // into SQLite and translate just those two opaque bootstrap tokens at openStore.
  // All independent observations below read directly from the native provider.
  const directory = join(file.directory, "..", "sqlite-v0");
  const db = new SqliteAuthorityStore(directory, "goal-a");
  const closeHandles = () => { closeSqliteAuthorityHandles(db.path); };
  t.after(closeHandles);
  const binding = await file.storeIdentity();
  const page = await file.scanCommitted(null, 2);
  assert.equal(binding.status, "available");
  assert.equal(page.status, "page");
  assert.equal(page.transactions.length, 1);
  const [bootstrap] = page.transactions;
  const seed = await db.commitAuthority({expected_provider_revision: null, operation_id: bootstrap.operation_id,
    next_projection: bootstrap.projection, events: bootstrap.events, receipts: bootstrap.receipts});
  assert.equal(seed.status, "applied");
  const seedRevision = seed.provider_revision;
  const identity = await db.storeIdentity();
  assert.equal(identity.status, "available");
  const reopen = () => {
    closeHandles();
    return new SqliteAuthorityStore(directory, "goal-a", {existingOnly: true, expectedIdentity: identity.store_identity});
  };
  function openStore(): AuthorityStore {
    const store = reopen();
    const translate = <T extends {provider_revision: string}>(row: T) =>
      row.provider_revision === seedRevision ? {...row, provider_revision: bootstrap.provider_revision} : row;
    return {
      async storeIdentity() {
        assert.deepEqual(await store.storeIdentity(), identity);
        return binding;
      },
      async loadAuthority() {
        const loaded = await store.loadAuthority();
        return loaded.status === "loaded" ? translate(loaded) : loaded;
      },
      async scanCommitted(after, limit) {
        const scan = await store.scanCommitted(after, limit);
        return scan.status === "page" ? {...scan, transactions: scan.transactions.map(translate)} : scan;
      },
      readReceipt: id => store.readReceipt(id),
      commitAuthority: command => store.commitAuthority(command.expected_provider_revision === bootstrap.provider_revision
        ? {...command, expected_provider_revision: seedRevision} : command),
    };
  }
  return {openStore, reopen};
}

async function observeStore(store: AuthorityStore, id: string) {
  const identity = await store.storeIdentity();
  const head = await store.loadAuthority();
  const receipt = await store.readReceipt(id);
  const scan = await store.scanCommitted(null, 10);
  assert.equal(identity.status, "available");
  assert.equal(head.status, "loaded");
  assert.equal(scan.status, "page");
  assert.equal(scan.has_more, false);
  return {identity, head, receipt, transactions: scan.transactions};
}

const scenarios = [
  ["ambiguous_equal_digests", "committed_proven_by_readback", "clean"],
  ["ambiguous_equal_digests", "abandoned", "clean"],
  ["distinct_matches_previous", "abandoned", "later_or_foreign"],
  ["distinct_matches_next", "committed_proven_by_readback", "clean"],
  ["distinct_matches_previous", "abandoned", "clean"],
] as const;

for (const provider of ["file", "sqlite"]) {
  for (const policy of policies) {
    for (const [relation, claim, outbox_tail] of scenarios) {
      test(`markerless ${provider} ${policy} ${relation} ${claim} ${outbox_tail} across reopen`, async t => {
        const f = await fixture(t);
        const {openStore, reopen} = await evidenceStore(t, f.store, provider === "sqlite");
        const equal = relation === "ambiguous_equal_digests", later = outbox_tail === "later_or_foreign";
        const abandoned = claim === "abandoned";
        const part = {handoff_mode: "hard_lease", todos: [todo()]};
        // Arrange A using the fixture writer's actual bytes for the returning write.
        if (later) await writeFile(f.statePath, "primary transaction todos:2\n");
        if (equal) await writeFile(f.statePath, "primary transaction todos:1\n");
        const previous = await readFile(f.statePath);
        const request = await pendingEntry(f, 1, part, {marker: false, resolution: claim});
        const selected = selection(request);
        const id = String(selected.entry_id);
        const prepared = JSON.parse(await readFile(entryPath(selected), "utf8"));
        if (later) {
          // Write B and prove that the next prepared transaction takes B back to A.
          await writeFile(f.statePath, "primary transaction todos:1\n");
          const second = await pendingEntry(f, 2, {handoff_mode: "hard_lease", todos: []}, {previousPartitionProjection: part});
          const tail = JSON.parse(await readFile(entryPath(selection(second)), "utf8"));
          assert.equal(tail.seq, 2);
          assert.equal(tail.source.previous_bytes_digest, prepared.source.bytes_digest);
          assert.equal(tail.source.bytes_digest, sha(previous));
        }
        const observed = sha(await readFile(f.statePath));
        assert.equal(prepared.source.previous_bytes_digest, sha(previous));
        assert.equal(prepared.source.bytes_digest === sha(previous), equal);
        assert.equal(observed, abandoned ? sha(previous) : prepared.source.bytes_digest);
        const digest_relation = observeMarkerlessSourceDigest(observed, prepared.source.bytes_digest, sha(previous));
        assert.equal(digest_relation, relation);
        // recordedRequest supplies this provisional resolution for every markerless selection.
        const recorded = policy === "derive_from_source" ? "committed_proven_by_readback" : claim;
        const observation = {policy, recorded, outbox_tail, digest_relation} satisfies MarkerlessSourceEvidenceObservation;
        const invoke = () => policy === "derive_from_source"
          ? deliverShadowEntry(selected, {openStore}) : commitLocalAuthorityShadowEntry(request, {openStore});
        const before = await observeStore(reopen(), id);
        assert.equal(before.receipt.status, "missing");
        assert.equal(before.transactions.length, 1);
        const result = await invoke();
        const after = await observeStore(reopen(), id);
        if (equal || later) {
          assert.equal(result.outcome, "failed");
          assert.equal(result.reason_code, "source_transaction_unproved");
          assert.deepEqual(after, before);
          witnesses.push({...observation, verdict: "unproved"});
          return;
        }
        assert.equal(result.outcome, "delivered", String(result.reason_code));
        assert.equal(result.no_op, abandoned);
        assert.deepEqual(after.identity, before.identity);
        assert.equal(after.transactions.length, 2);
        assert.deepEqual(after.transactions[0], before.transactions[0]);
        const row = after.transactions[1];
        assert.equal(row.operation_id, id);
        assert.equal(row.cursor, "2");
        assert.equal(result.cursor, row.cursor);
        assert.equal(row.provider_revision, result.provider_revision);
        assert.deepEqual(after.head, {status: "loaded", cursor: row.cursor, provider_revision: row.provider_revision,
          head: row.projection});
        assert.deepEqual(after.head.head, abandoned ? before.head.head : {
          ...before.head.head, ...projection(part.todos),
          partitions: {todos: {seq: 1, partition_digest: request.partition_digest}, leases: null},
        });
        assert.deepEqual(after.receipt, {status: "found", cursor: row.cursor, provider_revision: row.provider_revision,
          receipts: row.receipts});
        assert.equal(row.receipts.length, 1);
        const [receipt] = row.receipts;
        assert.equal(receipt.entry_id, id);
        assert.equal(receipt.prepared_sha256, selected.prepared_sha256);
        assert.equal(receipt.resolution, claim);
        assert.equal(receipt.no_op, abandoned);
        assert.equal(receipt.partition_digest, request.partition_digest);
        if (policy === "derive_from_source") {
          assert.equal(result.resolution, receipt.resolution);
          assert.equal(result.partition_digest, receipt.partition_digest);
        }
        witnesses.push({...observation, verdict: receipt.resolution});
        const replay = await invoke();
        assert.equal(replay.outcome, "replayed");
        for (const key of ["entry_id", "cursor", "provider_revision", "no_op", "resolution", "partition_digest"])
          assert.equal(replay[key], result[key]);
        assert.deepEqual(await observeStore(reopen(), id), after);
      });
    }
  }
}

test("Lean agrees with all markerless decision and reopened store witnesses", async t => {
  const model = await readFile(new URL("../models/shadow_entry_evidence/ShadowEntryEvidence.lean", import.meta.url), "utf8");
  const ctor = (value: string) => "." + value.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase());
  const examples = witnesses.map(({policy, recorded, outbox_tail, digest_relation, verdict}) => {
    const args = [policy, recorded, outbox_tail, digest_relation].map(ctor).join(" ");
    return `example : classify ${args} = ${ctor(verdict)} := by decide`;
  });
  const result = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"], {
    input: [model, "open ShadowEntryEvidence", ...examples].join("\n"), encoding: "utf8",
  });
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(result.error);
  assert.equal(examples.length, 64 + 2 * policies.length * scenarios.length);
  assert.equal(result.status, 0, result.stdout + result.stderr);
});
