/** Lease lifecycle current_time must use the calendar-checked ISO codec.
 * Date.parse/new Date roll impossible calendars such as 2026-02-30 and T24:00,
 * and they treat a timezone-less clock as local time. Lease expiry already
 * rejects hour 24 and reads a missing zone as UTC. */
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {mkdtemp, writeFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test, {type TestContext} from "node:test";

import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {engageLegacyCoordinationWriterFence} from
  "../../loopx/control_plane/coordination/legacy_writer_fence.ts";
import {canonicalAuthoritySha256} from
  "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {TASK_LEASE_CANONICAL_RENEW_REQUEST_SCHEMA} from
  "../../loopx/control_plane/coordination/coordination_state_contract.generated.ts";
import {executeTaskLeaseLifecycle} from
  "../../loopx/control_plane/work_items/task_lease_lifecycle.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

async function fixture(t: TestContext) {
  const root = await mkdtemp(join(tmpdir(), "loopx-lease-lifecycle-clock-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const runtime = join(root, "runtime"), goal = "renew-goal", state = join(root, "state.md");
  const store = new FileAuthorityStore(join(runtime, "authority/file-v0"), goal);
  const todo = {todo_id: "todo_renew", role: "agent", status: "open", done: false,
    text: "Renew the canonical lease", archive_state: "active", claimed_by: "agent-a",
    task_class: "advancement_task"};
  const lease = {schema_version: "task_lease_v0", goal_id: goal, todo_id: "todo_renew",
    owner: "agent-a", idempotency_key: "execution-a", version: 1, lease_epoch: 7,
    status: "active", write_scopes: ["src/**"], acquire_ttl_seconds: 600,
    acquired_at: "2026-09-13T10:00:00Z", updated_at: "2026-09-13T10:00:00Z",
    expires_at: "2026-09-13T10:10:00Z"};
  const projection = authorityProjectionFixture(goal, [todo], [lease], "native",
    {handoff_mode: "hard_lease"});
  assert.equal((await store.commitAuthority({expected_provider_revision: null,
    operation_id: "seed", next_projection: projection, events: [], receipts: []})).status,
    "applied");
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("fixture head missing");
  const content = "# Synthetic renewal\n\n## Agent Todo\n";
  await writeFile(state, content);
  assert.equal((await engageLegacyCoordinationWriterFence({
    schema_version: "loopx_legacy_coordination_writer_fence_engage_request_v0",
    runtime_root: runtime, goal_id: goal, state_path: state,
    fence: {schema_version: "loopx_legacy_coordination_writer_fence_v0",
      state: "engaged", goal_id: goal, fence_id: "renew-fixture",
      source_version: "state:1",
      source_projection_sha256: canonicalAuthoritySha256(projection),
      expected_shadow_provider_revision: head.provider_revision}})).status, "applied");
  const request = {schema_version: TASK_LEASE_CANONICAL_RENEW_REQUEST_SCHEMA,
    operation: "renew" as const, runtime_root: runtime, goal_id: goal,
    todo_id: "todo_renew", owner: "agent-a", idempotency_key: "execution-a",
    expected_version: 1, ttl_seconds: 600,
    authority: {handoff_mode: "hard_lease",
      registered_agent_candidates: [["agent-a", "agent-b"]], todos: [todo],
      todo_projection_error: null,
      source_receipts: [{source_id: "state", path: state, state: "file",
        sha256: createHash("sha256").update(content).digest("hex")}]}};
  return {store, request, lease};
}

async function currentLease(store: FileAuthorityStore): Promise<JsonObject> {
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("missing authority head");
  return (head.head.leases as JsonObject[])[0]!;
}

test("an impossible lifecycle clock cannot renew a live lease", async (t) => {
  const {store, request, lease} = await fixture(t);
  for (const current_time of ["2026-02-30T10:05:00Z", "2026-09-13T24:00:00Z"]) {
    const result = await executeTaskLeaseLifecycle({...request, current_time});
    assert.equal(result.ok, false, JSON.stringify(result));
    assert.equal(result.error_code, "invalid_clock", JSON.stringify(result));
    const retained = await currentLease(store);
    assert.equal(retained.version, lease.version);
    assert.equal(retained.expires_at, lease.expires_at);
    assert.equal(retained.status, "active");
  }
});

test("a timezone-less lifecycle clock stays UTC on renew", async (t) => {
  const previousTz = process.env.TZ;
  process.env.TZ = "America/New_York";
  try {
    const {store, request} = await fixture(t);
    const result = await executeTaskLeaseLifecycle({
      ...request, current_time: "2026-09-13T10:05:00",
    });
    assert.equal(result.ok, true, JSON.stringify(result));
    assert.equal(result.renewed, true);
    const renewed = await currentLease(store);
    assert.equal(renewed.version, 2);
    assert.equal(renewed.expires_at, "2026-09-13T10:15:00Z");
  } finally {
    if (previousTz === undefined) delete process.env.TZ;
    else process.env.TZ = previousTz;
  }
});
