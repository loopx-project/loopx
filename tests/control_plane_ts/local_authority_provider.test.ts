import assert from "node:assert/strict";
import { mkdir, mkdtemp, readdir, readFile, rm, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import test from "node:test";
import {
  openLocalAuthorityStore,
  openLocalAuthorityStoreHandle,
  selectLocalSqliteAuthority,
} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { createRequire } from "node:module";
import { createHash } from "node:crypto";
import { authorityStoreCommitFixture } from "./authority_store_conformance.ts";
import * as mutations from "../../loopx/control_plane/coordination/local_authority_runtime.ts";
import * as reads from "../../loopx/control_plane/coordination/local_authority_read.ts";
const runtime = {...mutations, ...reads};
import { qualifiedShadow, promotionRequest, engageFence, engageCanonicalRoute } from "./local_promotion_fixture.ts";
import {
  engageLegacyCoordinationWriterFence,
  loadLegacyCoordinationWriterFence,
  legacyCoordinationWriterFencePath,
} from "../../loopx/control_plane/coordination/legacy_writer_fence.ts";
import {acknowledgeLocalCoordinationTodoArchive, archiveLocalCoordinationTodos} from "../../loopx/control_plane/coordination/local_authority_runtime.ts";

for (const [fault, source, reason] of [
  ["database_missing", "sqlite_v0", "local_authority_provider_missing"],
  ["database_corrupt", "sqlite_v0", "local_authority_provider_open_failed"],
  ["database_identity", "sqlite_v0", "local_authority_provider_identity_mismatch"],
  ["database_metadata", "sqlite_v0", "local_authority_provider_open_failed"],
  ["selector_unavailable", null, "local_authority_selector_unavailable"],
  ["selector_corrupt", null, "local_authority_selector_invalid"],
  ["selector_wrong_goal", null, "local_authority_selector_invalid"],
  ["selector_missing", null, "local_authority_selector_missing"],
] as const) {
  test(`selected provider ${fault} has accurate failure across runtime entrypoints and no fallback`, async t => {
    const directory = await root(t);
    await writeFile(join(directory, "registry.json"), "{}");
    await writeFile(join(directory, "ACTIVE_GOAL_STATE.md"), "# Synthetic source\n");
    await selectLocalSqliteAuthority(directory, "goal-a", true);
    const store = await openLocalAuthorityStore(directory, "goal-a");
    assert.ok(store instanceof SqliteAuthorityStore);
    const identity = await store.storeIdentity();
    assert.equal(identity.status, "available"); if (identity.status !== "available") return;
    const promotion = promotionRequest(directory, {}, "file:synthetic:1");
    await engageFence(promotion);
    const markerName = (await readdir(join(directory, "authority"))).find(name => name.startsWith("provider-"))!;
    const marker = join(directory, "authority", markerName);
    if (fault === "database_missing") await rename(store.path, store.path + ".saved");
    if (fault === "database_corrupt") await writeFile(store.path, "not a SQLite database");
    if (fault === "database_identity" || fault === "database_metadata") {
      const {DatabaseSync} = createRequire(import.meta.url)("node:sqlite");
      const db = new DatabaseSync(store.path);
      db.prepare("UPDATE metadata SET store_identity=?").run(fault === "database_identity" ? "sqlite:" + "0".repeat(32) : "invalid-identity");
      db.close();
    }
    if (fault === "selector_unavailable") { await rm(marker); await mkdir(marker); }
    if (fault === "selector_corrupt") await writeFile(marker, "{");
    if (fault === "selector_wrong_goal") {
      const config = JSON.parse(await readFile(marker, "utf8"));
      await writeFile(marker, JSON.stringify({...config, goal_id: "another-goal"}));
    }
    if (fault === "selector_missing") await rm(marker);
    const bytes = async (path: string) => readFile(path).catch(error => {
      if (error.code === "ENOENT") return null;
      if (error.code === "EISDIR" || error.code === "EPERM") return "unreadable";
      throw error;
    });
    const before = await Promise.all([bytes(store.path), bytes(marker)]);
    await assert.rejects(openLocalAuthorityStore(directory, "goal-a"), {reasonCode: reason, sourceAuthority: source});
    for (const dryRun of [false, true]) {
      for (const [name, invoke] of providerCalls(directory, `${identity.store_identity}:1`, dryRun)) {
        const result: Record<string, unknown> = await invoke();
        assert.equal(result.status, "failed", name);
        assert.equal(result.source_authority, source, name);
        assert.equal(result.reason_code, reason, name);
        assert.equal(result.legacy_fallback_used, false, name);
        assert.equal(result.decision_read_from_provider, false, name);
        if (name === "promoteLocalCoordinationAuthority") assert.equal(result.legacy_writer_fenced, false);
        if (fault === "database_metadata") assert.equal(result.provider_reason_code, "provider_protocol_violation");
        if (fault === "database_identity") assert.equal(result.provider_reason_code, undefined);
        assert.deepEqual(await Promise.all([bytes(store.path), bytes(marker)]), before, name);
      }
    }
    // Even an existing fence cannot be claimed as verified if opening fails
    // first. Its independent existence does not replace this call's readback.
    const fenced = await loadLegacyCoordinationWriterFence(directory, "goal-a");
    assert.equal(fenced.status, "loaded");
    const failedPromotion = await runtime.promoteLocalCoordinationAuthority(promotion);
    assert.equal(failedPromotion.reason_code, reason);
    assert.equal(failedPromotion.legacy_writer_fenced, false);
    assert.deepEqual(await loadLegacyCoordinationWriterFence(directory, "goal-a"), fenced);

    assert.deepEqual(await Promise.all([bytes(store.path), bytes(marker)]), before);
    assert.equal((await readdir(join(directory, "authority"))).includes("file-v0"), false);
  });
}

// Valid transport to each owning runtime entrypoint; failed opening must be
// independent of dry-run, command family, and the caller's requested mutation.
function providerCalls(directory: string, revision: string, dryRun: boolean) {
  const updateInput = {runtime_root: directory, goal_id: "goal-a", todo_id: "todo-a", role: "agent",
    operation_id: "open-failure", dry_run: dryRun,
    registered_agents: ["agent-a"], actor_agent_id: "agent-a", claimed_by: "agent-a",
    observed_at: "2026-09-08T01:00:00Z", clear_fields: [], patch: {text: "Correction"}};
  // Legacy update requests must reach provider opening without v2-only fields.
  const input = {...updateInput, expected_provider_revision: revision,
    lifecycle_grants: [], successor_intents: [], linked_successor_todo_ids: []};
  // Current transports must reach the same provider boundary with a valid
  // witness; keep it out of legacy requests, which intentionally reject it.
  const witnessed = {...input, registry_source: {path: join(directory, "registry.json"),
    sha256: createHash("sha256").update("{}").digest("hex")}};
  const sourceBound = {...witnessed, expected_registry_sha256: witnessed.registry_source.sha256};
  type Entrypoint = {[K in keyof typeof runtime]: typeof runtime[K] extends
    (value: unknown) => Promise<unknown> ? K : never}[keyof typeof runtime];
  // A new exported runtime action must deliberately enter this failure matrix.
  const requests = {
    observeLocalCoordinationOwnership: [{...input, schema_version: "loopx_local_ownership_observation_request_v0"}],
    listLocalCoordinationTodos: [{...input, schema_version: runtime.LOCAL_COORDINATION_TODO_LIST_REQUEST_SCHEMA}],
    readLocalCoordinationTodo: [{...input, schema_version: runtime.LOCAL_COORDINATION_TODO_READ_REQUEST_SCHEMA}],
    readLocalCoordinationOperationReceipt: [{
      runtime_root: directory,
      goal_id: "goal-a",
      schema_version: "loopx_local_coordination_operation_receipt_request_v0",
      operation_id: "open-failure",
    }],
    readLocalCoordinationTodoSource: [{
      runtime_root: directory,
      goal_id: "goal-a",
      schema_version: "loopx_local_coordination_todo_source_request_v0",
      source: {source_authority: "file_v0", store_identity: "file:synthetic",
        provider_revision: revision, cursor: "1"},
    }],
    readLocalCoordinationTodoCommitCurrent: [
      {
        runtime_root: directory,
        goal_id: "goal-a",
        schema_version: "loopx_local_coordination_todo_commit_current_request_v0",
        todo_id: "todo-a",
        provider_revision: revision,
        cursor: "1",
      },
      {
        runtime_root: directory,
        goal_id: "goal-a",
        schema_version: "loopx_local_coordination_todo_commit_current_request_v0",
        todo_id: "todo-a",
        provider_revision: revision,
        cursor: "1",
        fields: ["next_due_at"],
      },
    ],
    createLocalCoordinationTodo: [
      // Only reviewed create carries a revision; older wires must reach opening
      // without a v2-only field that would reject the transport first.
      {...updateInput, schema_version: runtime.LOCAL_COORDINATION_TODO_CREATE_REQUEST_SCHEMA, todo: {}},
      {...updateInput, registry_source: witnessed.registry_source,
        schema_version: runtime.LOCAL_COORDINATION_TODO_CREATE_WITNESSED_REQUEST_SCHEMA, todo: {}},
      {...witnessed, schema_version: runtime.LOCAL_COORDINATION_TODO_CREATE_REVIEWED_REQUEST_SCHEMA, todo: {}},
      {...sourceBound, schema_version: "loopx_local_coordination_todo_create_request_v3", todo: {}}],
    claimLocalCoordinationTodo: [
      {...input, schema_version: runtime.LOCAL_COORDINATION_TODO_CLAIM_REQUEST_SCHEMA},
      {...witnessed, schema_version: runtime.LOCAL_COORDINATION_TODO_CLAIM_WITNESSED_REQUEST_SCHEMA},
      {...sourceBound, schema_version: "loopx_local_coordination_todo_claim_request_v3", manage_execution: true}],
    updateLocalCoordinationTodo: [
      {...updateInput, schema_version: "loopx_local_coordination_todo_update_request_v0"},
      {...updateInput, schema_version: "loopx_local_coordination_todo_update_request_v1", planning_intent: {status: "blocked"}},
      {...witnessed, schema_version: "loopx_local_coordination_todo_update_request_v2"}],
    terminalLifecycleLocalCoordinationTodo: [
      (() => {
        const {operation_id, ...terminal} = witnessed;
        return {...terminal, schema_version: runtime.LOCAL_COORDINATION_TODO_TERMINAL_LIFECYCLE_REQUEST_SCHEMA,
          command: "complete", operation_identity: {kind: "explicit", operation_id}};
      })()],
    archiveLocalCoordinationTodos: [{...input, schema_version: runtime.LOCAL_COORDINATION_TODO_ARCHIVE_REQUEST_SCHEMA, max_active_done: 0}],
    acknowledgeLocalCoordinationTodoArchive: [{...input, schema_version: runtime.LOCAL_COORDINATION_TODO_ARCHIVE_ACK_REQUEST_SCHEMA}],
    executeReviewedCoordinationPromotion: [{
      schema_version:"loopx_reviewed_coordination_promotion_operation_v0",action:"recover",
      runtime_root:directory,goal_id:"goal-a",execute:!dryRun,
      reviewed_plan:{schema_version:"loopx_reviewed_coordination_promotion_v0",
        promotion_plan_sha256:runtime.localCoordinationPromotionPlanSha256(promotionRequest(directory,{},"file:synthetic:1")),
        request:promotionRequest(directory,{},"file:synthetic:1")},
    }],
    promoteLocalCoordinationAuthority: [promotionRequest(directory, {}, "file:synthetic:1")],
    reviewLocalCoordinationAuthorityPromotion: [{
      schema_version: runtime.LOCAL_COORDINATION_PROMOTION_REVIEW_REQUEST_SCHEMA,
      runtime_root: directory,
      goal_id: "goal-a",
      operation_id: "promote:goal-a:reviewed",
      projection: {},
      source_snapshot: {
        state_path: join(directory, "ACTIVE_GOAL_STATE.md"),
        registered_runtime_root: directory,
        registered_state_path: join(directory, "ACTIVE_GOAL_STATE.md"),
        state_bytes_sha256: `sha256:${"0".repeat(64)}`,
        lease_inventory: [],
        projection_sha256: `sha256:${"0".repeat(64)}`,
        evidence_files: [],
      },
      minimum_operations: 1,
      required_event_kinds: [],
      execute: !dryRun,
    }],
    pollLocalCoordinationMonitor: [
      {...input, schema_version: "loopx_coordination_monitor_poll_request_v0", observation: {}, intent: {}},
      {...witnessed, schema_version: "loopx_coordination_monitor_poll_request_v2", observation: {}, intent: {}}],
    continueLocalTodo: [{...input, schema_version: "loopx_local_coordination_todo_continuation_request_v0",
      todo_id: "todo-a", agent_id: "agent-a", session_id: "session-1", action: "inspect",
      registered_agents: ["agent-a", "agent-b"]}],
  } satisfies Record<Entrypoint, unknown[]>;
  return Object.entries(requests).flatMap(([name, values]) => values.map(value =>
    [name, () => runtime[name as Entrypoint](value)] as const));
}

async function root(t: test.TestContext) {
  const path = await mkdtemp(join(tmpdir(), "provider-selection-"));
  t.after(() => rm(path, {recursive: true, force: true}));
  return path;
}

test("SQLite opt-in is persistent and default-off with a read-only preview", async t => {
  const directory = await root(t);
  assert.ok(await openLocalAuthorityStore(directory, "goal") instanceof FileAuthorityStore);
  assert.deepEqual(await selectLocalSqliteAuthority(directory, "goal", false),
    {ok: true, provider: "sqlite", executed: false, changed: false});
  assert.equal((await readdir(directory, {recursive: true})).some(path => path.endsWith(".sqlite")), false);
  assert.equal((await selectLocalSqliteAuthority(directory, "goal", true)).changed, true);
  const store = await openLocalAuthorityStore(directory, "goal");
  assert.ok(store instanceof SqliteAuthorityStore);
  const bytes = await readFile(store.path);
  await store.storeIdentity(); await store.loadAuthority();
  assert.deepEqual(await readFile(store.path), bytes);
  assert.equal((await selectLocalSqliteAuthority(directory, "goal", true)).changed, false);
  assert.ok(await openLocalAuthorityStore(directory, "another-goal") instanceof FileAuthorityStore);
});

test("the default local handle is explicit and carries provider metadata", async t => {
  const directory = await root(t);
  const handle = await openLocalAuthorityStoreHandle(directory, "goal");
  assert.equal(handle.provider, "file");
  assert.equal(handle.sourceAuthority, "file_v0");
  assert.ok(handle.store instanceof FileAuthorityStore);
});

test("a PostgreSQL selector is a service-owned, identity-fenced switch", async t => {
  const directory = await root(t);
  const storeIdentity = `postgresql:${"a".repeat(32)}`;
  const marker = join(directory, "authority", `provider-${createHash("sha256").update("goal").digest("hex")}.json`);
  await mkdir(join(directory, "authority"), {recursive: true});
  await writeFile(marker, JSON.stringify({
    schema_version: "loopx_local_authority_provider_v0",
    provider: "postgresql",
    goal_id: "goal",
    tenant_id: "tenant-a",
    store_identity: storeIdentity,
  }));
  const store = {
    providerKind: "postgresql" as const,
    storeIdentity: async () => ({status: "available" as const, store_identity: storeIdentity}),
    loadAuthority: async () => ({status: "missing" as const}),
    commitAuthority: async () => ({status: "failed" as const, reason_code: "unused", reason: "unused"}),
    readReceipt: async () => ({status: "missing" as const}),
    scanCommitted: async () => ({status: "page" as const, transactions: [], next_cursor: null, has_more: false}),
  };
  const handle = await openLocalAuthorityStoreHandle(directory, "goal", {
    openPostgresqlStore: selection => {
      assert.equal(selection.tenant_id, "tenant-a");
      assert.equal(selection.store_identity, storeIdentity);
      return store;
    },
  });
  assert.equal(handle.provider, "postgresql");
  assert.equal(handle.sourceAuthority, "postgresql_v0");
  assert.equal(handle.store, store);
  await engageCanonicalRoute(directory, "goal");
  const listed = await runtime.listLocalCoordinationTodos({
    schema_version: runtime.LOCAL_COORDINATION_TODO_LIST_REQUEST_SCHEMA,
    runtime_root: directory,
    goal_id: "goal",
  }, {openPostgresqlStore: () => store});
  assert.equal(listed.status, "missing");
  assert.equal(listed.source_authority, "postgresql_v0");
  assert.equal(listed.decision_read_from_provider, true);
  await assert.rejects(
    openLocalAuthorityStore(directory, "goal"),
    {reasonCode: "local_authority_provider_unavailable", sourceAuthority: "postgresql_v0"},
  );
});

test("a PostgreSQL selector cannot accept a factory for another provider", async t => {
  const directory = await root(t);
  const marker = join(directory, "authority", `provider-${createHash("sha256").update("goal").digest("hex")}.json`);
  await mkdir(join(directory, "authority"), {recursive: true});
  await writeFile(marker, JSON.stringify({
    schema_version: "loopx_local_authority_provider_v0",
    provider: "postgresql",
    goal_id: "goal",
    tenant_id: "tenant-a",
    store_identity: `postgresql:${"a".repeat(32)}`,
  }));
  const fileStore = new FileAuthorityStore(join(directory, "wrong"), "goal");
  await assert.rejects(
    openLocalAuthorityStoreHandle(directory, "goal", {openPostgresqlStore: () => fileStore}),
    {reasonCode: "local_authority_provider_identity_mismatch", sourceAuthority: "postgresql_v0"},
  );
});

test("provider selectors reject undeclared credential-shaped fields", async t => {
  const directory = await root(t);
  const marker = join(directory, "authority", `provider-${createHash("sha256").update("goal").digest("hex")}.json`);
  await mkdir(join(directory, "authority"), {recursive: true});
  await writeFile(marker, JSON.stringify({
    schema_version: "loopx_local_authority_provider_v0",
    provider: "postgresql",
    goal_id: "goal",
    tenant_id: "tenant-a",
    store_identity: `postgresql:${"a".repeat(32)}`,
    connection_string: "must-not-be-persisted",
  }));
  await assert.rejects(openLocalAuthorityStoreHandle(directory, "goal"), {
    reasonCode: "local_authority_selector_invalid",
    sourceAuthority: null,
  });
});

test("SQLite selection cannot replace existing canonical authority", async t => {
  const directory = await root(t);
  const store = await openLocalAuthorityStore(directory, "goal");
  assert.equal((await store.commitAuthority(authorityStoreCommitFixture(null, "first", 1, 1))).status, "applied");
  await assert.rejects(selectLocalSqliteAuthority(directory, "goal", true), /cannot replace/);
  assert.ok(await openLocalAuthorityStore(directory, "goal") instanceof FileAuthorityStore);
});

test("Lost database or selector never causes fallback or lineage recreation", async t => {
  const directory = await root(t);
  await selectLocalSqliteAuthority(directory, "goal", true);
  const store = await openLocalAuthorityStore(directory, "goal");
  assert.ok(store instanceof SqliteAuthorityStore);
  await rename(store.path, store.path + ".saved");
  await assert.rejects(openLocalAuthorityStore(directory, "goal"), /database is missing/);
  assert.equal((await store.commitAuthority(authorityStoreCommitFixture(null, "bad", 1, 1))).status, "failed");
  await rename(store.path + ".saved", store.path);
  const marker = (await readdir(join(directory, "authority"))).find(name => name.startsWith("provider-"))!;
  await rm(join(directory, "authority", marker));
  await assert.rejects(openLocalAuthorityStore(directory, "goal"), /selector is missing/);
});

// Opening must not remove the per-operation lineage fence.
test("opened SQLite store rejects lineage replacement before its next operation", async t => {
  const directory = await root(t);
  await selectLocalSqliteAuthority(directory, "goal", true);
  const store = await openLocalAuthorityStore(directory, "goal");
  assert.ok(store instanceof SqliteAuthorityStore);
  const {DatabaseSync} = createRequire(import.meta.url)("node:sqlite");
  const db = new DatabaseSync(store.path);
  db.prepare("UPDATE metadata SET store_identity=?").run("sqlite:" + "0".repeat(32));
  db.close();
  const before = await readFile(store.path);
  assert.equal((await store.loadAuthority()).status, "failed");
  assert.equal((await store.commitAuthority(authorityStoreCommitFixture(null, "replacement", 1, 1))).status, "failed");
  assert.deepEqual(await readFile(store.path), before);
});


test("SQLite archive acknowledgement retires the accepted attempt without changing authority", async t => {
  const directory = await root(t);
  await selectLocalSqliteAuthority(directory, "goal", true);
  const store = await openLocalAuthorityStore(directory, "goal");
  const {canonicalAuthoritySha256} = await import("../../loopx/control_plane/coordination/authority_store_codec.ts");
  const {TODO_CANONICAL_READ_RECORD_FIELDS, TODO_CANONICAL_READ_RECORD_SCHEMA} =
    await import("../../loopx/control_plane/coordination/coordination_projection.ts");
  const todos = [{schema_version: "todo_item_v0", todo_id: "done-a", role: "agent",
    status: "done", done: true, text: "Completed task", archive_state: "active", source_section: "Agent Todo"}];
  const projection = {goal_id: "goal", handoff_mode: "soft_claim", todos, leases: [],
    todo_read_model: {schema_version: TODO_CANONICAL_READ_RECORD_SCHEMA, todo_count: 1,
      records_sha256: canonicalAuthoritySha256(todos), contract_fields: [...TODO_CANONICAL_READ_RECORD_FIELDS]}};
  const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
    events: [], receipts: [], next_projection: projection});
  assert.equal(seed.status, "applied"); if (seed.status !== "applied") return;
  const statePath = join(directory, "ACTIVE_GOAL_STATE.md");
  await writeFile(statePath, "# Synthetic archive source\n");
  const fenced = await engageLegacyCoordinationWriterFence({
    schema_version: "loopx_legacy_coordination_writer_fence_engage_request_v0",
    runtime_root: directory,
    goal_id: "goal",
    state_path: statePath,
    fence: {
      schema_version: "loopx_legacy_coordination_writer_fence_v0",
      state: "engaged",
      goal_id: "goal",
      fence_id: "archive-fixture",
      source_version: "state:1",
      source_projection_sha256: canonicalAuthoritySha256(projection),
      expected_shadow_provider_revision: seed.provider_revision,
    },
  });
  assert.equal(fenced.status, "applied");
  const archived = await archiveLocalCoordinationTodos({
    schema_version: "loopx_local_coordination_todo_archive_request_v0", runtime_root: directory,
    goal_id: "goal", role: "agent", max_active_done: 0, operation_id: "archive-a",
    expected_provider_revision: seed.provider_revision, dry_run: false, observed_at: "2026-09-08T01:00:00Z"});
  assert.equal(archived.status, "applied", JSON.stringify(archived));
  assert.deepEqual(archived.moved_todo_ids, ["done-a"]);
  const before = await store.loadAuthority();
  const request = {schema_version: "loopx_local_coordination_todo_archive_ack_request_v0",
    runtime_root: directory, goal_id: "goal", role: "agent", operation_id: "archive-a"};
  assert.equal((await acknowledgeLocalCoordinationTodoArchive(request)).status, "acknowledged");
  assert.equal((await acknowledgeLocalCoordinationTodoArchive(request)).status, "no_change");
  assert.deepEqual(await store.loadAuthority(), before);
  assert.equal((await readdir(join(directory, "authority"))).includes("file-v0"), false);
});


for (const provider of ["file", "sqlite"] as const) {
  for (const phase of ["fence_missing", "fence_corrupt", "fence_mismatch", "shadow_missing",
    "shadow_invalid", "qualification", "replay", "receipt_missing", "lineage_mismatch"] as const) {
    test(`${provider} promotion evidence follows verified state at ${phase}`, async t => {
      const directory = await root(t);
      if (provider === "sqlite") await selectLocalSqliteAuthority(directory, "goal-a", true);
      const canonical = await openLocalAuthorityStore(directory, "goal-a");
      const shadow = await qualifiedShadow(directory, "hard_lease");
      const shadowStore = new FileAuthorityStore(join(directory, "authority-shadow", "file-v0"), "goal-a");
      const canonicalAuthority = provider === "sqlite" ? "sqlite_v0" : "file_v0";
      const request = promotionRequest(
        directory,
        shadow.projection,
        shadow.providerRevision,
        canonicalAuthority,
      );
      if (phase === "shadow_invalid") {
        // A valid store row can still contain an invalid domain projection.
        const projection = {...shadow.projection, goal_id: "different-goal"};
        const committed = await shadowStore.commitAuthority({operation_id: "invalid-domain",
          expected_provider_revision: shadow.providerRevision, next_projection: projection, receipts: [], events: []});
        assert.equal(committed.status, "applied"); if (committed.status !== "applied") return;
        Object.assign(request, promotionRequest(
          directory,
          projection,
          committed.provider_revision,
          canonicalAuthority,
        ));
      }
      if (phase === "qualification") {
        // An otherwise valid fenced source has only one verified mutation.
        request.minimum_operations = 2;
        request.writer_fence.promotion_plan_sha256 = runtime.localCoordinationPromotionPlanSha256(request);
      }
      if (phase !== "fence_missing") await engageFence(request);
      const fencePath = legacyCoordinationWriterFencePath(directory, "goal-a");
      if (phase === "fence_corrupt") await writeFile(fencePath, "{");
      if (phase === "fence_mismatch") {
        await writeFile(fencePath, JSON.stringify({...request.writer_fence, fence_id: "different-fence"}));
      }
      if (phase === "shadow_missing") await rm(join(directory, "authority-shadow", "file-v0"), {recursive: true});
      if (["replay", "receipt_missing", "lineage_mismatch"].includes(phase)) {
        // Seed an already-committed qualification fixture; this does not grant
        // permission for a new cutover through the current qualification gate.
        const receipt = {schema_version: runtime.LOCAL_COORDINATION_PROMOTION_RECEIPT_SCHEMA,
          operation_id: request.operation_id, goal_id: request.goal_id,
          source_shadow_provider_revision: request.expected_shadow_provider_revision,
          source_projection_sha256: request.expected_shadow_projection_sha256,
          writer_fence_id: request.writer_fence.fence_id,
          source_version: request.writer_fence.source_version,
          promotion_plan_sha256: request.writer_fence.promotion_plan_sha256};
        const seeded = await canonical.commitAuthority({operation_id: phase === "receipt_missing" ? "other-operation" : request.operation_id,
          expected_provider_revision: null, next_projection: phase === "lineage_mismatch" ?
            {...shadow.projection, extra: "different snapshot"} : shadow.projection,
          receipts: phase === "receipt_missing" ? [] : [receipt], events: []});
        assert.equal(seeded.status, "applied");
      }
      const before = await canonical.loadAuthority();
      const fenceBefore = await loadLegacyCoordinationWriterFence(directory, "goal-a");
      const result = await runtime.promoteLocalCoordinationAuthority(request);
      const verified = !["fence_missing", "fence_corrupt", "fence_mismatch"].includes(phase);
      assert.equal(result.legacy_writer_fenced, verified, JSON.stringify(result));
      assert.equal(result.legacy_fallback_used, false);
      assert.equal(result.status, phase === "replay" ? "replayed" : "failed", JSON.stringify(result));
      const reasons = {fence_missing: "local_authority_writer_fence_not_verified",
        fence_corrupt: "legacy_writer_fence_read_failed", fence_mismatch: "local_authority_writer_fence_not_verified",
        shadow_missing: "local_authority_shadow_missing", shadow_invalid: "local_authority_promotion_unavailable",
        qualification: "local_authority_shadow_not_qualified", receipt_missing: "local_authority_promotion_receipt_missing",
        lineage_mismatch: "local_authority_promotion_lineage_mismatch"};
      if (phase !== "replay") assert.equal(result.reason_code, reasons[phase]);
      else assert.equal(result.canonical_authority, provider === "sqlite" ? "sqlite_v0" : "file_v0");
      assert.deepEqual(await canonical.loadAuthority(), before);
      assert.deepEqual(await loadLegacyCoordinationWriterFence(directory, "goal-a"), fenceBefore);
      if (provider === "sqlite") assert.equal((await readdir(join(directory, "authority"))).includes("file-v0"), false);
    });
  }
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider} readLocalCoordinationTodoCommitCurrent scopes ownership to watched fields`, async t => {
    const directory = await root(t);
    const goalId = "goal-field-scope";
    if (provider === "sqlite") await selectLocalSqliteAuthority(directory, goalId, true);
    await engageCanonicalRoute(directory, goalId);
    const store = await openLocalAuthorityStore(directory, goalId);
    const {canonicalAuthoritySha256} = await import("../../loopx/control_plane/coordination/authority_store_codec.ts");
    const {TODO_CANONICAL_READ_RECORD_FIELDS, TODO_CANONICAL_READ_RECORD_SCHEMA} =
      await import("../../loopx/control_plane/coordination/coordination_projection.ts");
    const {executeCoordinationTodoUpdate} = await import("../../loopx/control_plane/coordination/todo_update.ts");

    const initialDue = "2099-02-01T06:00:00Z";
    const advancedDue = "2026-12-11T09:00:00Z";
    const rescheduledDue = "2099-05-01T10:00:00Z";
    const todos = [
      {
        schema_version: "todo_item_v0",
        todo_id: "mon-a",
        role: "agent",
        status: "open",
        done: false,
        text: "Watch primary signal",
        archive_state: "active",
        source_section: "Agent Todo",
        task_class: "continuous_monitor",
        claimed_by: "agent-a",
        target_key: "sig-a",
        cadence: "6h",
        next_due_at: initialDue,
        watch_only: "true",
      },
      {
        schema_version: "todo_item_v0",
        todo_id: "mon-b",
        role: "agent",
        status: "open",
        done: false,
        text: "Watch sibling signal",
        archive_state: "active",
        source_section: "Agent Todo",
        task_class: "continuous_monitor",
        claimed_by: "agent-a",
        target_key: "sig-b",
        cadence: "12h",
        next_due_at: "2099-03-01T06:00:00Z",
        watch_only: "true",
      },
    ];
    const projection = {
      goal_id: goalId,
      handoff_mode: "soft_claim",
      todos,
      leases: [],
      todo_read_model: {
        schema_version: TODO_CANONICAL_READ_RECORD_SCHEMA,
        todo_count: todos.length,
        records_sha256: canonicalAuthoritySha256(todos),
        contract_fields: [...TODO_CANONICAL_READ_RECORD_FIELDS],
      },
    };
    const seed = await store.commitAuthority({
      operation_id: "seed-monitors",
      expected_provider_revision: null,
      events: [],
      receipts: [],
      next_projection: projection,
    });
    assert.equal(seed.status, "applied");
    if (seed.status !== "applied") return;

    const update = (
      todoId: string,
      operationId: string,
      patch: Record<string, unknown>,
      planningIntent: Record<string, unknown> = {},
    ) => executeCoordinationTodoUpdate(store, {
      goal_id: goalId,
      todo_id: todoId,
      expected_role: null,
      actor_agent_id: "agent-a",
      registered_agents: ["agent-a"],
      operation_id: operationId,
      patch,
      clear_fields: [],
      planning_intent: planningIntent,
      dry_run: false,
      now: new Date("2026-12-11T09:00:00Z"),
    });

    const check = (
      anchor: {provider_revision: unknown; cursor: unknown; operation_id?: string},
      fields?: readonly string[],
    ) => runtime.readLocalCoordinationTodoCommitCurrent({
      schema_version: "loopx_local_coordination_todo_commit_current_request_v0",
      runtime_root: directory,
      goal_id: goalId,
      todo_id: "mon-a",
      provider_revision: anchor.provider_revision,
      cursor: anchor.cursor,
      ...(anchor.operation_id ? {operation_id: anchor.operation_id} : {}),
      ...(fields === undefined ? {} : {fields}),
    });

    // 1. Advance mon-a next_due_at, then apply a note-only edit on mon-a and reschedule mon-b.
    const advance1 = await update("mon-a", "advance-1", {}, {monitor_metadata: {next_due_at: advancedDue}});
    assert.equal(advance1.status, "applied", JSON.stringify(advance1));
    assert.deepEqual((advance1.original_receipt as Record<string, unknown>).written_fields, ["next_due_at"]);

    const noteOnly = await update("mon-a", "note-only-1", {note: "Owner verified context"});
    assert.equal(noteOnly.status, "applied", JSON.stringify(noteOnly));
    assert.deepEqual((noteOnly.original_receipt as Record<string, unknown>).written_fields, ["note"]);

    const siblingReschedule = await update("mon-b", "sibling-resched-1", {}, {monitor_metadata: {next_due_at: "2099-04-01T08:00:00Z"}});
    assert.equal(siblingReschedule.status, "applied", JSON.stringify(siblingReschedule));

    // Whole-Todo check still sees note-only edit as superseding mon-a.
    const wholeTodoCheck = await check({
      provider_revision: advance1.provider_revision,
      cursor: advance1.cursor,
      operation_id: "advance-1",
    });
    assert.equal(wholeTodoCheck.status, "superseded", JSON.stringify(wholeTodoCheck));

    // Field-scoped check for next_due_at sees mon-a next_due_at as still current with latest revision!
    const dueOnlyCheck = await check({
      provider_revision: advance1.provider_revision,
      cursor: advance1.cursor,
      operation_id: "advance-1",
    }, ["next_due_at"]);
    assert.equal(dueOnlyCheck.status, "current", JSON.stringify(dueOnlyCheck));
    assert.equal(dueOnlyCheck.provider_revision, siblingReschedule.provider_revision);
    assert.equal(dueOnlyCheck.cursor, siblingReschedule.cursor);

    // 2. Same-timestamp explicit next_due_at rewrite (single commit, changed=false) supersedes next_due_at.
    const sameTsRewrite = await update("mon-a", "same-ts-rewrite-1", {}, {monitor_metadata: {next_due_at: advancedDue}});
    assert.equal(sameTsRewrite.status, "no_change", JSON.stringify(sameTsRewrite));
    assert.deepEqual((sameTsRewrite.original_receipt as Record<string, unknown>).written_fields, ["next_due_at"]);

    const afterSameTs = await check({
      provider_revision: advance1.provider_revision,
      cursor: advance1.cursor,
      operation_id: "advance-1",
    }, ["next_due_at"]);
    assert.equal(afterSameTs.status, "superseded", JSON.stringify(afterSameTs));
    assert.equal(afterSameTs.superseded_by_operation_id, "same-ts-rewrite-1");

    // 3. Combined note + same-timestamp next_due_at rewrite (changed=true) also supersedes next_due_at.
    const advance2 = await update("mon-a", "advance-2", {}, {monitor_metadata: {next_due_at: initialDue}});
    assert.equal(advance2.status, "applied", JSON.stringify(advance2));
    const noteAndSameTs = await update(
      "mon-a",
      "note-and-same-ts-2",
      {note: "Note plus explicit due takeover"},
      {monitor_metadata: {next_due_at: initialDue}},
    );
    assert.equal(noteAndSameTs.status, "applied", JSON.stringify(noteAndSameTs));
    assert.deepEqual(
      (noteAndSameTs.original_receipt as Record<string, unknown>).written_fields,
      ["next_due_at", "note"],
    );
    const afterNoteAndSameTs = await check({
      provider_revision: advance2.provider_revision,
      cursor: advance2.cursor,
      operation_id: "advance-2",
    }, ["next_due_at"]);
    assert.equal(afterNoteAndSameTs.status, "superseded", JSON.stringify(afterNoteAndSameTs));
    assert.equal(afterNoteAndSameTs.superseded_by_operation_id, "note-and-same-ts-2");

    // 4. Explicit reschedule to a different timestamp supersedes next_due_at.
    const advance3 = await update("mon-a", "advance-3", {}, {monitor_metadata: {next_due_at: advancedDue}});
    assert.equal(advance3.status, "applied", JSON.stringify(advance3));
    const resched = await update("mon-a", "resched-3", {}, {monitor_metadata: {next_due_at: rescheduledDue}});
    assert.equal(resched.status, "applied", JSON.stringify(resched));
    const afterResched = await check({
      provider_revision: advance3.provider_revision,
      cursor: advance3.cursor,
      operation_id: "advance-3",
    }, ["next_due_at"]);
    assert.equal(afterResched.status, "superseded", JSON.stringify(afterResched));

    // 5. Legacy update receipt lacking written_fields fails closed (superseded).
    const advance4 = await update("mon-a", "advance-4", {}, {monitor_metadata: {next_due_at: advancedDue}});
    assert.equal(advance4.status, "applied", JSON.stringify(advance4));
    const currentHead = await store.loadAuthority();
    assert.equal(currentHead.status, "loaded");
    if (currentHead.status !== "loaded") return;
    const legacyReceiptCommit = await store.commitAuthority({
      operation_id: "legacy-update-no-fields",
      expected_provider_revision: currentHead.provider_revision,
      next_projection: currentHead.head,
      events: [],
      receipts: [{
        schema_version: "loopx_coordination_todo_update_receipt_v0",
        operation_id: "legacy-update-no-fields",
        goal_id: goalId,
        todo_id: "mon-a",
        request_sha256: "0".repeat(64),
        changed: false,
      }],
    });
    assert.equal(legacyReceiptCommit.status, "applied");
    const afterLegacy = await check({
      provider_revision: advance4.provider_revision,
      cursor: advance4.cursor,
      operation_id: "advance-4",
    }, ["next_due_at"]);
    assert.equal(afterLegacy.status, "superseded", JSON.stringify(afterLegacy));

    // 6. Invalid fields inputs fail closed with unavailable.
    for (const invalidFields of [[], ["not_a_real_field"], ["next_due_at", "next_due_at"]]) {
      const bad = await check({
        provider_revision: advance4.provider_revision,
        cursor: advance4.cursor,
        operation_id: "advance-4",
      }, invalidFields);
      assert.equal(bad.status, "unavailable", JSON.stringify(bad));
      assert.equal(bad.reason_code, "todo_commit_check_request_invalid");
    }
  });

  test(`${provider} readLocalCoordinationTodoCommitCurrent checks claim and transfer_claim receipt fields`, async t => {
    const directory = await root(t);
    const {canonicalAuthoritySha256} = await import("../../loopx/control_plane/coordination/authority_store_codec.ts");
    const {TODO_CANONICAL_READ_RECORD_FIELDS, TODO_CANONICAL_READ_RECORD_SCHEMA} =
      await import("../../loopx/control_plane/coordination/coordination_projection.ts");
    const {executeCoordinationTodoUpdate} = await import("../../loopx/control_plane/coordination/todo_update.ts");
    const {executeCoordinationTodoClaim} = await import("../../loopx/control_plane/coordination/todo_claim.ts");
    const {executeCanonicalTaskLeaseAcquire} = await import("../../loopx/control_plane/coordination/task_lease_acquire.ts");
    const {executeCanonicalTaskLeaseLifecycle} = await import("../../loopx/control_plane/coordination/task_lease_lifecycle.ts");

    const sameSecond = new Date("2026-12-11T09:00:00Z");
    const initialDue = "2099-02-01T06:00:00Z";
    const advancedDue = "2026-12-11T09:00:00Z";
    const registered = ["agent-a", "agent-b"];
    const todos = [
      {
        schema_version: "todo_item_v0", todo_id: "todo_adv_claim", role: "agent",
        status: "open", done: false, text: "Advance replan successor across claims",
        archive_state: "active", source_section: "Agent Todo",
        task_class: "advancement_task", action_kind: "implement", target_key: "sig-adv",
      },
      {
        schema_version: "todo_item_v0", todo_id: "todo_mon_claim", role: "agent",
        status: "open", done: false, text: "Watch signal across claims",
        archive_state: "active", source_section: "Agent Todo",
        task_class: "continuous_monitor", target_key: "sig-claim",
        cadence: "6h", next_due_at: initialDue, watch_only: "true",
      },
    ];
    const seedGoal = async (goalId: string, handoffMode: string, seedTodos: Record<string, unknown>[]) => {
      if (provider === "sqlite") await selectLocalSqliteAuthority(directory, goalId, true);
      await engageCanonicalRoute(directory, goalId);
      const s = await openLocalAuthorityStore(directory, goalId);
      const seeded = await s.commitAuthority({
        operation_id: `seed-${goalId}`, expected_provider_revision: null, events: [], receipts: [],
        next_projection: {
          goal_id: goalId, handoff_mode: handoffMode, todos: seedTodos, leases: [],
          todo_read_model: {
            schema_version: TODO_CANONICAL_READ_RECORD_SCHEMA,
            todo_count: seedTodos.length,
            records_sha256: canonicalAuthoritySha256(seedTodos),
            contract_fields: [...TODO_CANONICAL_READ_RECORD_FIELDS],
          },
        },
      });
      assert.equal(seeded.status, "applied");
      return s;
    };
    const goalId = "goal-claim-field-scope";
    const store = await seedGoal(goalId, "soft_claim", todos);

    const updateDue = (operationId: string, nextDueAt: string, actor = "agent-a") =>
      executeCoordinationTodoUpdate(store, {
        goal_id: goalId, todo_id: "todo_mon_claim", expected_role: null, actor_agent_id: actor,
        registered_agents: registered, operation_id: operationId, patch: {}, clear_fields: [],
        planning_intent: {monitor_metadata: {next_due_at: nextDueAt}}, dry_run: false, now: sameSecond,
      });
    const claim = (todoId: string, operationId: string, replanObligationId?: string) =>
      executeCoordinationTodoClaim(store, {
        goal_id: goalId, todo_id: todoId, expected_role: "agent", claimed_by: "agent-b",
        actor_agent_id: "agent-b", registered_agents: registered, operation_id: operationId,
        ...(replanObligationId ? {replan_obligation_id: replanObligationId} : {}),
        dry_run: false, now: sameSecond,
      });
    const check = (
      anchor: Record<string, unknown>,
      operationId: string,
      fields?: readonly string[],
      todoId = "todo_mon_claim",
      targetGoalId = goalId,
    ) => runtime.readLocalCoordinationTodoCommitCurrent({
      schema_version: "loopx_local_coordination_todo_commit_current_request_v0",
      runtime_root: directory, goal_id: targetGoalId, todo_id: todoId,
      provider_revision: anchor.provider_revision, cursor: anchor.cursor, operation_id: operationId,
      ...(fields === undefined ? {} : {fields}),
    });

    // 1. Real todo_claim changing owner preserves unwatched next_due_at currency,
    //    while superseding claimed_by and same-second updated_at.
    const adv1 = await updateDue("claim-adv-1", advancedDue, "agent-a");
    assert.equal(adv1.status, "applied", JSON.stringify(adv1));
    const claimReassign = await claim("todo_mon_claim", "claim-reassign-1");
    assert.equal(claimReassign.status, "applied", JSON.stringify(claimReassign));

    assert.equal((await check(adv1, "claim-adv-1")).status, "superseded");
    const dueAfterClaim = await check(adv1, "claim-adv-1", ["next_due_at"]);
    assert.equal(dueAfterClaim.status, "current", JSON.stringify(dueAfterClaim));
    assert.equal(dueAfterClaim.provider_revision, claimReassign.provider_revision);
    assert.equal(dueAfterClaim.cursor, claimReassign.cursor);
    assert.equal((await check(adv1, "claim-adv-1", ["claimed_by"])).status, "superseded");
    assert.equal((await check(adv1, "claim-adv-1", ["updated_at"])).status, "superseded");

    // 2. No-op same-owner claim (changed=false) keeps next_due_at and updated_at current,
    //    while superseding claimed_by; a claim targeting replan_obligation_id supersedes it.
    const adv2 = await updateDue("claim-adv-2", initialDue, "agent-b");
    assert.equal(adv2.status, "applied", JSON.stringify(adv2));
    const noopClaim = await claim("todo_mon_claim", "claim-noop-1");
    assert.equal(noopClaim.status, "no_change", JSON.stringify(noopClaim));
    assert.equal((await check(adv2, "claim-adv-2", ["next_due_at"])).status, "current");
    assert.equal((await check(adv2, "claim-adv-2", ["updated_at"])).status, "current");
    assert.equal((await check(adv2, "claim-adv-2", ["claimed_by"])).status, "superseded");

    const obligationId = "replan-0123456789abcdef";
    assert.equal((await claim("todo_adv_claim", "claim-set-replan-1", obligationId)).status, "applied");
    const advNote = await executeCoordinationTodoUpdate(store, {
      goal_id: goalId, todo_id: "todo_adv_claim", expected_role: null, actor_agent_id: "agent-b",
      registered_agents: registered, operation_id: "adv-note-1", patch: {note: "Successor note"},
      clear_fields: [], dry_run: false, now: sameSecond,
    });
    assert.equal(advNote.status, "applied", JSON.stringify(advNote));
    assert.equal((await claim("todo_adv_claim", "claim-noop-replan-1", obligationId)).status, "no_change");
    assert.equal((await check(advNote, "adv-note-1", ["note"], "todo_adv_claim")).status, "current");
    assert.equal((await check(advNote, "adv-note-1", ["updated_at"], "todo_adv_claim")).status, "current");
    assert.equal((await check(advNote, "adv-note-1", ["replan_obligation_id"], "todo_adv_claim")).status, "superseded");

    // 3. Malformed/legacy claim receipt without result object fails closed.
    const adv3 = await updateDue("claim-adv-3", advancedDue, "agent-b");
    assert.equal(adv3.status, "applied", JSON.stringify(adv3));
    const headBeforeLegacy = await store.loadAuthority();
    assert.equal(headBeforeLegacy.status, "loaded");
    if (headBeforeLegacy.status !== "loaded") return;
    const legacyClaimCommit = await store.commitAuthority({
      operation_id: "legacy-claim-no-result",
      expected_provider_revision: headBeforeLegacy.provider_revision,
      next_projection: headBeforeLegacy.head,
      events: [],
      receipts: [{
        schema_version: "loopx_coordination_todo_claim_receipt_v0",
        operation_id: "legacy-claim-no-result", goal_id: goalId,
        todo_id: "todo_mon_claim", request_sha256: "0".repeat(64),
      }],
    });
    assert.equal(legacyClaimCommit.status, "applied");
    assert.equal((await check(adv3, "claim-adv-3", ["next_due_at"])).status, "superseded");

    // 4. Real transfer_claim under hard_lease keeps next_due_at current,
    //    while superseding claimed_by, same-second updated_at, and same-actor last_actor_agent_id.
    const hlGoalId = "goal-transfer-claim-scope";
    const hlStore = await seedGoal(hlGoalId, "hard_lease", [{...todos[1], claimed_by: "agent-a"}]);
    const leaseAcq = await executeCanonicalTaskLeaseAcquire(hlStore, {
      goal_id: hlGoalId, todo_id: "todo_mon_claim", owner: "agent-a", idempotency_key: "hl-key-a",
      expected_version: 0, ttl_seconds: 600, write_scopes: [], registered_agents: registered, now: sameSecond,
    });
    assert.equal(leaseAcq.status, "applied", JSON.stringify(leaseAcq));
    const hlAdv = await executeCoordinationTodoUpdate(hlStore, {
      goal_id: hlGoalId, todo_id: "todo_mon_claim", expected_role: null, actor_agent_id: "agent-a",
      registered_agents: registered, operation_id: "hl-adv-1", patch: {}, clear_fields: [],
      planning_intent: {monitor_metadata: {next_due_at: advancedDue}},
      lease_idempotency_key: "hl-key-a", lease_expected_version: 1, dry_run: false, now: sameSecond,
    });
    assert.equal(hlAdv.status, "applied", JSON.stringify(hlAdv));
    const transferred = await executeCanonicalTaskLeaseLifecycle(hlStore, {
      operation: "transfer", goal_id: hlGoalId, todo_id: "todo_mon_claim",
      owner: "agent-a", idempotency_key: "hl-key-a", expected_version: 1, ttl_seconds: 600,
      new_owner: "agent-b", new_idempotency_key: "hl-key-b", transfer_claim: true,
      expected_provider_revision: String(hlAdv.provider_revision),
      registered_agents: registered, now: sameSecond,
    });
    assert.equal(transferred.status, "applied", JSON.stringify(transferred));

    const hlDue = await check(hlAdv, "hl-adv-1", ["next_due_at"], "todo_mon_claim", hlGoalId);
    assert.equal(hlDue.status, "current", JSON.stringify(hlDue));
    assert.equal(hlDue.provider_revision, transferred.provider_revision);
    assert.equal((await check(hlAdv, "hl-adv-1", ["claimed_by"], "todo_mon_claim", hlGoalId)).status, "superseded");
    assert.equal((await check(hlAdv, "hl-adv-1", ["updated_at"], "todo_mon_claim", hlGoalId)).status, "superseded");
    assert.equal((await check(hlAdv, "hl-adv-1", ["last_actor_agent_id"], "todo_mon_claim", hlGoalId)).status, "superseded");

    // 5. Unknown receipt schema mimicking transfer_claim fails closed.
    const hlHead = await hlStore.loadAuthority();
    assert.equal(hlHead.status, "loaded");
    if (hlHead.status !== "loaded") return;
    const unknownTransfer = await hlStore.commitAuthority({
      operation_id: "unknown-transfer-schema",
      expected_provider_revision: hlHead.provider_revision,
      next_projection: hlHead.head,
      events: [],
      receipts: [{
        schema_version: "unknown_receipt_v0", operation_id: "unknown-transfer-schema",
        goal_id: hlGoalId, result: {transfer_claim: true, todo_id: "todo_mon_claim", todo_changed: false},
      }],
    });
    assert.equal(unknownTransfer.status, "applied");
    assert.equal((await check(hlAdv, "hl-adv-1", ["next_due_at"], "todo_mon_claim", hlGoalId)).status, "superseded");
  });
}
