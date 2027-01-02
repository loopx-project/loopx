/** Independent execution-admission invariants run unchanged on every store. */
import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import {executeCanonicalTaskLeaseAcquire as acquire, leaseAcquireOperationId, type CanonicalTaskLeaseAcquireInput} from "../../loopx/control_plane/coordination/task_lease_acquire.ts";
import {executeCanonicalTaskLeaseLifecycle as mutate} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
import {executeCoordinationTodoClaim} from "../../loopx/control_plane/coordination/todo_claim.ts";
import type {AuthorityStoreConformanceFactory} from "./authority_store_conformance.ts";
import {productionScaleLeaseAcquisitionFixture} from "./production_scale_coordination_fixture.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import {evaluateCanonicalTaskLeaseProof} from "../../loopx/control_plane/coordination/task_lease_proof.ts";
import {prepareCoordinationProjectionCommit} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {continuationRead} from "../../loopx/control_plane/coordination/continuation_adoption.ts";
import {updateGoalObjective} from "../../loopx/control_plane/goals/acceptance_authority.ts";
import {goalObjectiveWorkDigest, readGoalObjective} from "../../loopx/control_plane/goals/goal_objective.ts";

async function loaded(store: AuthorityStore) {
  const result = await store.loadAuthority();
  assert.equal(result.status, "loaded");
  if (result.status !== "loaded") throw new Error("missing fixture authority");
  return result;
}

export function registerLeaseAcquisitionConformance(provider: string, factory: AuthorityStoreConformanceFactory) {
  async function setup(t: test.TestContext, schema: "native" | "legacy" = "native",
    change?: (projection: JsonObject, target: string, conflict: string) => void) {
    const {store, contender} = await factory(t);
    const fixture = productionScaleLeaseAcquisitionFixture("goal-a", schema);
    const projection = fixture.projection as JsonObject;
    change?.(projection, fixture.target, fixture.acquisition.conflict_todo_id);
    const seed = authorityProjectionFixture("goal-a", projection.todos as JsonObject[], projection.leases as JsonObject[], schema,
      {handoff_mode: projection.handoff_mode});
    assert.equal((await store.commitAuthority({expected_provider_revision: null, operation_id: "admission-seed",
      next_projection: seed, events: [], receipts: []})).status, "applied");
    const request: CanonicalTaskLeaseAcquireInput = {goal_id: "goal-a", todo_id: fixture.target, owner: "agent-a",
      idempotency_key: fixture.acquisition.execution_key, expected_version: 0,
      ttl_seconds: fixture.acquisition.ttl_seconds, write_scopes: fixture.acquisition.write_scopes,
      registered_agents: fixture.registered_agents, now: new Date(fixture.scenario.now)};
    return {store, contender, request, seed, fixture};
  }

  test(`${provider}: an objective revision preserves in-flight recovery but holds new execution until own adoption`, async t => {
    const {store, contender, request} = await setup(t);
    const started = await acquire(store, request);
    assert.equal(started.status, "applied");
    const before = await loaded(store);
    const common = {goal_id: request.goal_id, registered_agents: request.registered_agents,
      source_objective: {registry_objective: "Bootstrap the service"}};
    assert.equal((await updateGoalObjective(store, {...common, operation: "revise-objective", actor_agent_id: null,
      operation_id: "revise-current-objective", expected_provider_revision: before.provider_revision,
      document: {objective: "Maintain and recover the service", reason: "The bootstrap milestone is complete", source_ref: "owner:direction"}})).status, "applied");
    const replay = await acquire(contender, request);
    assert.deepEqual(replay.original_receipt, started.original_receipt, "revision does not revoke the in-flight execution's recovery proof");
    assert.equal((await mutate(store, {...request, operation: "renew", expected_version: 1})).status, "applied");
    const released = await mutate(store, {...request, operation: "release", expected_version: 2, ttl_seconds: null});
    assert.equal(released.status, "applied");
    const releasedVersion = Number((released.lease as JsonObject).version);
    const next = {...request, idempotency_key: "new-execution", expected_version: releasedVersion};
    const held = await acquire(contender, next);
    assert.equal(held.reason_code, "goal_objective_review_required");
    assert.ok(request.ttl_seconds !== null);
    const claim = await executeCoordinationTodoClaim(contender, {goal_id: request.goal_id, todo_id: request.todo_id,
      claimed_by: request.owner, actor_agent_id: request.owner, expected_role: "agent", registered_agents: request.registered_agents,
      operation_id: "claim-after-revision", dry_run: false, now: request.now,
      lease_request: {idempotency_key: "new-claim", expected_version: releasedVersion, ttl_seconds: request.ttl_seconds}});
    assert.equal(claim.reason_code, "goal_objective_review_required");
    const pending = await loaded(store), revision = readGoalObjective(pending.head)!.revisions.at(-1)!;
    assert.equal((await updateGoalObjective(store, {...common, operation: "adopt-objective", actor_agent_id: request.owner,
      operation_id: "adopt-current-objective", expected_provider_revision: pending.provider_revision,
      document: {revision: revision.revision, digest: revision.digest, work_digest: goalObjectiveWorkDigest(pending.head, request.owner),
        review_summary: "Reviewed existing work; this Todo remains the next delivery."}})).status, "applied");
    assert.equal((await acquire(contender, next)).status, "applied", "one peer can continue without waiting for the whole team");
  });

  for (const schema of ["native", "legacy"] as const) {
    test(`${provider} ${schema} User action history cannot grant execution and exact release remains available`, async t => {
      const {store, contender, request} = await setup(t, schema);
      const first = await acquire(store, request);
      assert.equal(first.status, "applied");
      const renewal = {...request, operation: "renew" as const, expected_version: 1};
      const renewed = await mutate(store, renewal);
      assert.equal(renewed.status, "applied");
      const before = await loaded(store);
      const prior = (before.head.todos as JsonObject[]).find(row => row.todo_id === request.todo_id)!;
      // Model retained old authority without using today's mutation owner to
      // manufacture the invalid history. Its receipts remain immutable facts.
      const action: JsonObject = {...prior, role: "user", task_class: "user_action", bound_agent: "agent-a"};
      delete action.claimed_by;
      if (schema === "legacy") action.source_section = "User Todo";
      assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
        expected_provider_revision: before.provider_revision, operation_id: "retained-user-action-history",
        projection: before.head, mutations: [{kind: "todo_upsert", todo: action, clear_fields: ["claimed_by"]}]}))).status, "applied");
      const retained = await loaded(store);
      const replay = await acquire(contender, request);
      assert.equal(replay.reason_code, "todo_not_executable");
      assert.deepEqual(replay.original_receipt, first.original_receipt);
      assert.equal(evaluateCanonicalTaskLeaseProof({todo: action, lease: renewed.lease as JsonObject,
        handoff_mode: "hard_lease", actor_agent_id: "agent-a", registered_agents: request.registered_agents,
        lease_idempotency_key: request.idempotency_key, lease_expected_version: 2, now: request.now}).code,
      "todo_not_executable");
      const historicalRenewal = await mutate(contender, renewal);
      assert.equal(historicalRenewal.status, "replayed");
      assert.deepEqual(historicalRenewal.original_receipt, renewed.original_receipt);
      assert.equal((await mutate(store, {...renewal, expected_version: 2})).reason_code, "todo_not_executable");
      assert.equal((await mutate(store, {...request, operation: "transfer", expected_version: 2,
        new_owner: "agent-b", new_idempotency_key: "action-transfer"})).reason_code, "todo_not_executable");
      assert.deepEqual(await loaded(store), retained);
      const release = {...request, operation: "release" as const, expected_version: 2,
        registered_agents: [], ttl_seconds: null};
      const released = await mutate(store, release);
      assert.equal(released.status, "applied");
      assert.equal((released.lease as JsonObject).status, "released");
      assert.equal((released.lease as JsonObject).version, 2);
      const afterRelease = await loaded(store);
      assert.equal((await mutate(contender, release)).status, "replayed");
      assert.deepEqual(await loaded(store), afterRelease);
    });
    test(`${provider} ${schema} completion wait fences acquire and atomic claim, then archived completion releases the wait`, async t => {
      const {store, contender, request, fixture} = await setup(t, schema, (p, target, prerequisite) => {
        (p.todos as JsonObject[]).find(row => row.todo_id === target)!.resume_when = `todo_done:${prerequisite}`;
      });
      const before = await loaded(store);
      assert.equal((await acquire(store, request)).reason_code, "todo_dependency_pending");
      const claim = {goal_id: request.goal_id, todo_id: request.todo_id,
        claimed_by: request.owner, actor_agent_id: request.owner, expected_role: "agent" as const,
        registered_agents: request.registered_agents, operation_id: "waiting-atomic-claim",
        lease_request: {idempotency_key: "waiting-atomic", expected_version: 0, ttl_seconds: 600},
        dry_run: false, now: request.now};
      assert.equal((await executeCoordinationTodoClaim(store, claim)).reason_code, "todo_dependency_pending");
      assert.deepEqual(await loaded(store), before);
      const prerequisite = (before.head.todos as JsonObject[]).find(row => row.todo_id === fixture.acquisition.conflict_todo_id)!;
      const done = {...prerequisite, status: "done", done: true, archive_state: "archive"};
      assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
        expected_provider_revision: before.provider_revision, operation_id: "prerequisite-archived-complete",
        projection: before.head, mutations: [{kind: "todo_upsert", todo: done}]}))).status, "applied");
      assert.equal((await acquire(contender, request)).status, "applied");
    });
    test(`${provider} ${schema} acquire, current-proof replay, handover and new execution`, async t => {
      const {store, contender, request, seed} = await setup(t, schema);
      const first = await acquire(store, request);
      assert.equal(first.status, "applied", JSON.stringify(first));
      assert.deepEqual(first.lease, {schema_version: "task_lease_v0", goal_id: "goal-a", todo_id: request.todo_id,
        owner: "agent-a", idempotency_key: "acquire-a", version: 1, lease_epoch: 1, status: "active",
        write_scopes: ["lease-admission/**"], acquire_ttl_seconds: 600,
        acquired_at: "2026-09-13T10:05:00Z", updated_at: "2026-09-13T10:05:00Z", expires_at: "2026-09-13T10:15:00Z"});
      const after = await loaded(contender);
      const replay = await acquire(contender, request);
      assert.equal(replay.status, "replayed"); assert.deepEqual(replay.lease, first.lease);
      assert.deepEqual(replay.original_receipt, first.original_receipt);
      assert.deepEqual(await loaded(store), after);
      const maintenance = {goal_id: request.goal_id, todo_id: request.todo_id, owner: request.owner,
        idempotency_key: request.idempotency_key, expected_version: 1, ttl_seconds: 600,
        registered_agents: request.registered_agents, now: new Date("2026-09-13T10:06:00Z")};
      const renewed = await mutate(store, {...maintenance, operation: "renew"});
      assert.equal(renewed.status, "applied");
      const current = await acquire(contender, request);
      assert.equal(current.status, "replayed"); assert.deepEqual(current.lease, renewed.lease);
      assert.deepEqual(current.original_receipt, first.original_receipt);
      const transferred = await mutate(store, {...maintenance, operation: "transfer", expected_version: 2,
        new_owner: "agent-b", new_idempotency_key: "receiver-b"});
      assert.equal(transferred.status, "applied");
      const beforeStale = await loaded(store);
      assert.equal((await acquire(contender, request)).reason_code, "idempotency_key_reuse");
      assert.deepEqual(await loaded(store), beforeStale);
      const released = await mutate(store, {...maintenance, operation: "release", owner: "agent-b",
        idempotency_key: "receiver-b", expected_version: 3, ttl_seconds: null});
      assert.equal(released.status, "applied");
      const next = await acquire(contender, {...request, owner: "agent-b", idempotency_key: "acquire-b", expected_version: 3});
      assert.equal(next.status, "applied");
      assert.equal((next.lease as JsonObject).version, 4); assert.equal((next.lease as JsonObject).lease_epoch, 3);
      const final = await loaded(store);
      assert.equal(final.cursor, "6"); assert.deepEqual(final.head.todos, seed.todos);
      assert.deepEqual((final.head.leases as JsonObject[]).filter(l => l.todo_id !== request.todo_id), seed.leases);
    });
  }

  for (const waitKind of ["completion", "future_date"] as const) test(`${provider} retained acquisition receipt and renewal lose current authority after a new ${waitKind} wait`, async t => {
    const {store, contender, request, fixture} = await setup(t);
    const first = await acquire(store, request);
    assert.equal(first.status, "applied");
    const renewal = {...request, operation: "renew" as const, expected_version: 1};
    assert.equal((await mutate(store, renewal)).status, "applied");
    const head = await loaded(store);
    const todo = (head.head.todos as JsonObject[]).find(row => row.todo_id === request.todo_id)!;
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      expected_provider_revision: head.provider_revision, operation_id: `new-${waitKind}-wait`,
      projection: head.head, mutations: [{kind: "todo_upsert", todo: {...todo,
        resume_when: waitKind === "completion"
          ? `todo_done:${fixture.acquisition.conflict_todo_id}`
          : "resume_at:2026-09-13T10:05:00.001Z"}}]}))).status, "applied");
    const waiting = await loaded(store);
    const replay = await acquire(contender, request);
    assert.equal(replay.reason_code, "todo_dependency_pending");
    assert.deepEqual(replay.original_receipt, first.original_receipt);
    assert.equal((await mutate(store, renewal)).reason_code, "todo_dependency_pending");
    assert.equal((await mutate(store, {...request, operation: "renew", expected_version: 2})).reason_code,
      "todo_dependency_pending");
    assert.equal((await mutate(store, {...request, operation: "transfer", expected_version: 2,
      new_owner: "agent-b", new_idempotency_key: "waiting-transfer"})).reason_code, "todo_dependency_pending");
    assert.deepEqual(await loaded(store), waiting);
    assert.equal((await mutate(store, {...request, operation: "release", expected_version: 2,
      ttl_seconds: null})).status, "applied");
  });

  for (const waitKind of ["completion", "future_date"] as const) test(`${provider} continuation proof follows the current ${waitKind} wait`, async t => {
    const {store, request, fixture} = await setup(t);
    const currentRequest = {...request, now: new Date()};
    const first = await acquire(store, currentRequest);
    assert.equal(first.status, "applied");
    const execution = (head: JsonObject) => continuationRead(head, {goal_id: request.goal_id,
      agent_id: request.owner, registered_agents: request.registered_agents,
      proof: {idempotency_key: request.idempotency_key, expected_version: 1}}).execution(request.todo_id);
    const before = await loaded(store);
    assert.equal(execution(before.head).allowed, true);
    const todo = (before.head.todos as JsonObject[]).find(row => row.todo_id === request.todo_id)!;
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      expected_provider_revision: before.provider_revision, operation_id: `continuation-add-${waitKind}-wait`,
      projection: before.head, mutations: [{kind: "todo_upsert", todo: {...todo,
        resume_when: waitKind === "completion"
          ? `todo_done:${fixture.acquisition.conflict_todo_id}`
          : "resume_at:2099-01-01T00:00:00Z"}}]}))).status, "applied");
    const waiting = await loaded(store);
    assert.deepEqual(execution(waiting.head), {allowed: false, reason_code: "todo_dependency_pending"});
  });

  test(`${provider} lost acquire response recovers once and changed intent stays rejected`, async t => {
    const {store, contender, request} = await setup(t);
    let commits = 0;
    const transport: AuthorityStore = {storeIdentity: () => store.storeIdentity(), loadAuthority: () => store.loadAuthority(),
      scanCommitted: (...a) => store.scanCommitted(...a), readReceipt: id => store.readReceipt(id),
      commitAuthority: async commit => {commits++; assert.equal((await store.commitAuthority(commit)).status, "applied"); throw new Error("lost response");}};
    const recovered = await acquire(transport, request);
    assert.equal(recovered.status, "recovered"); assert.equal(commits, 1);
    const after = await loaded(contender);
    for (const changed of [{ttl_seconds: 900}, {write_scopes: ["different/**"]}, {expected_version: 1}]) {
      assert.equal((await acquire(contender, {...request, ...changed})).reason_code, "coordination_operation_identity_mismatch");
      assert.deepEqual(await loaded(store), after);
    }
  });

  test(`${provider} competing acquisitions cannot grant two overlapping executions`, async t => {
    const {store, contender, request} = await setup(t);
    const loser = await acquire(store, request, async () => {
      const winner = await acquire(contender, {...request, owner: "agent-b", idempotency_key: "winner-b"});
      assert.equal(winner.status, "applied");
    });
    assert.equal(loser.status, "conflict");
    const current = await loaded(store);
    assert.equal(current.cursor, "2");
    assert.equal((current.head.leases as JsonObject[]).find(l => l.todo_id === request.todo_id)!.owner, "agent-b");
    assert.equal((await acquire(store, {...request, expected_version: null})).reason_code, "todo_lease_conflict");
    assert.deepEqual(await loaded(store), current);
  });

  for (const dimension of ["live", "archived", "excluded", "claim", "deregistered", "expired"] as const) {
    test(`${provider} complete scope scan adjudicates ${dimension} same-checkout holder beyond display limits`, async t => {
      const checkout = {host: "1".repeat(64), common_directory: "2".repeat(64),
        worktree: "3".repeat(64), repository: "git:github.com/team/a"};
      const {store, request, fixture} = await setup(t, "native", (p, target, conflict) => {
        (p.todos as JsonObject[]).find(r => r.todo_id === target)!.task_repository = checkout.repository;
        const todo = (p.todos as JsonObject[]).find(r => r.todo_id === conflict)!;
        const lease = (p.leases as JsonObject[]).find(r => r.todo_id === conflict)!;
        lease.write_scopes = ["lease-admission/shared/**"];
        lease.write_workspace = checkout;
        lease.write_repository = checkout.repository;
        if (dimension === "archived") todo.archive_state = "archive";
        if (dimension === "excluded") todo.excluded_agents = ["agent-b"];
        if (dimension === "claim") todo.claimed_by = "agent-a";
        if (dimension === "deregistered") lease.owner = "unregistered-agent";
        if (dimension === "expired") lease.expires_at = "2026-09-13T10:00:00Z";
      });
      const before = await loaded(store);
      const result = await acquire(store, {...request, write_workspace: checkout});
      if (dimension === "live") {
        assert.equal(result.reason_code, "workspace_lease_conflict");
        assert.equal((result.conflicts as JsonObject[])[0]!.todo_id, fixture.acquisition.conflict_todo_id);
        assert.deepEqual(await loaded(store), before);
      } else assert.equal(result.status, "applied", JSON.stringify(result));
    });
  }

  for (const [dimension, code] of [["mode", "handoff_mode_forbids_lease"], ["archive", "todo_not_found"],
    ["done", "todo_not_open"], ["claim", "owner_conflicts_with_claim"], ["excluded", "owner_excluded_from_todo"]] as const) {
    test(`${provider} acquisition rejects ${dimension} with no receipt or mutation`, async t => {
      const {store, request} = await setup(t, "native", (p, target) => {
        const todo = (p.todos as JsonObject[]).find(r => r.todo_id === target)!;
        if (dimension === "mode") p.handoff_mode = "soft_claim";
        if (dimension === "archive") todo.archive_state = "archive";
        if (dimension === "done") {todo.status = "done"; todo.done = true;}
        if (dimension === "claim") todo.claimed_by = "agent-b";
        if (dimension === "excluded") todo.excluded_agents = ["agent-a"];
      });
      const before = await loaded(store);
      assert.equal((await acquire(store, request)).reason_code, code);
      assert.deepEqual(await loaded(store), before);
    });
  }

  for (const reason of ["expired", "ineffective"] as const) {
    test(`${provider} ${reason} execution is replaced with a new version and epoch`, async t => {
      const {store, request} = await setup(t);
      assert.equal((await acquire(store, request)).status, "applied");
      const takeover = {...request, owner: "agent-b", idempotency_key: "next-b", expected_version: 1,
        now: new Date(reason === "expired" ? "2026-09-14T10:05:00Z" : "2026-09-13T10:06:00Z"),
        registered_agents: reason === "ineffective" ? ["agent-b"] : request.registered_agents};
      const next = await acquire(store, takeover);
      assert.equal(next.status, "applied");
      assert.equal((next.lease as JsonObject).version, 2); assert.equal((next.lease as JsonObject).lease_epoch, 2);
      assert.equal((await acquire(store, {...request, now: takeover.now})).reason_code, "idempotency_key_reuse");
    });
  }

  test(`${provider} atomic Todo claim uses the same archived-holder conflict rule`, async t => {
    const {store, request} = await setup(t, "native", (p, target, conflict) => {
      const todo = (p.todos as JsonObject[]).find(r => r.todo_id === target)!;
      todo.required_write_scopes = ["lease-admission/**"];
      (p.todos as JsonObject[]).find(r => r.todo_id === conflict)!.archive_state = "archive";
      (p.leases as JsonObject[]).find(r => r.todo_id === conflict)!.write_scopes = ["lease-admission/shared/**"];
    });
    const result = await executeCoordinationTodoClaim(store, {goal_id: request.goal_id, todo_id: request.todo_id,
      claimed_by: request.owner, actor_agent_id: request.owner, expected_role: "agent", registered_agents: request.registered_agents,
      operation_id: "claim-acquire", lease_request: {idempotency_key: request.idempotency_key, expected_version: 0, ttl_seconds: 600},
      dry_run: false, now: request.now});
    assert.equal(result.status, "applied", JSON.stringify(result));
    assert.equal((result.lease as JsonObject).version, 1);
  });

  for (const [kind, repository, frozen] of [
    ["different", "git:github.com/team/a", "git:github.com/team/b"],
    ["same", "git:github.com/team/a", "git:github.com/team/a"],
    ["case-alias", "git:github.com/Team/A", "git:github.com/team/a"],
    ["legacy-holder", "git:github.com/team/a", null],
    ["unknown-requester", null, "git:github.com/team/b"],
  ] as const) {
    test(`${provider} repository namespace ${kind} acquires without per-path write_scope_conflict`, async t => {
      const {store, request} = await setup(t, "native", (p, target, conflict) => {
        (p.todos as JsonObject[]).find(r => r.todo_id === target)!.task_repository = repository;
        (p.todos as JsonObject[]).find(r => r.todo_id === conflict)!.task_repository = "git:github.com/team/b";
        const holder = (p.leases as JsonObject[]).find(r => r.todo_id === conflict)!;
        holder.write_scopes = ["lease-admission/shared/**"];
        if (frozen !== null) holder.write_repository = frozen;
      });
      const result = await acquire(store, request);
      assert.equal(result.status, "applied", JSON.stringify(result));
      if (repository !== null) {
        assert.equal((result.lease as JsonObject).write_repository, repository);
      } else {
        assert.equal((result.lease as JsonObject).write_repository, undefined);
      }
    });
  }

  test(`${provider} independent repositories acquire same paths and preserve frozen lineage`, async t => {
    const {store, contender, request, fixture} = await setup(t, "native", (p, target, conflict) => {
      p.leases = [];
      (p.todos as JsonObject[]).find(r => r.todo_id === target)!.task_repository = "https://github.com/team/a.git";
      const other = (p.todos as JsonObject[]).find(r => r.todo_id === conflict)!;
      other.task_repository = "git:github.com/team/b"; other.claimed_by = null;
      other.required_write_scopes = ["tests/**"];
    });
    const first = await acquire(store, {...request, write_scopes: ["tests/**"]});
    assert.equal(first.status, "applied", JSON.stringify(first));
    assert.equal((first.lease as JsonObject).write_repository, "git:github.com/team/a");
    const second = await executeCoordinationTodoClaim(contender, {goal_id: request.goal_id,
      todo_id: fixture.acquisition.conflict_todo_id, claimed_by: "agent-b", actor_agent_id: "agent-b",
      expected_role: "agent", registered_agents: request.registered_agents, operation_id: "second-repository-claim",
      lease_request: {idempotency_key: "repository-b", expected_version: 0, ttl_seconds: 600}, dry_run: false, now: request.now});
    assert.equal(second.status, "applied", JSON.stringify(second));
    assert.equal((second.lease as JsonObject).write_repository, "git:github.com/team/b");
    assert.deepEqual((second.lease as JsonObject).write_scopes, []);
    const maintenance = {...request, operation: "renew" as const, expected_version: 1};
    const renewed = await mutate(store, maintenance);
    assert.equal(renewed.status, "applied");
    const replay = await acquire(contender, {...request, write_scopes: ["tests/**"]});
    assert.equal(replay.status, "replayed"); assert.deepEqual(replay.original_receipt, first.original_receipt);
    assert.deepEqual(replay.lease, renewed.lease);
    const transfer = await mutate(store, {...maintenance, operation: "transfer", expected_version: 2,
      new_owner: "agent-b", new_idempotency_key: "transferred-a"});
    assert.equal(transfer.status, "applied");
    const release = await mutate(store, {...maintenance, operation: "release", owner: "agent-b",
      idempotency_key: "transferred-a", expected_version: 3, ttl_seconds: null});
    assert.equal(release.status, "applied");
    for (const result of [renewed, transfer, release]) assert.equal((result.lease as JsonObject).write_repository, "git:github.com/team/a");
    const head = await loaded(store);
    assert.equal((head.head.leases as JsonObject[]).filter(r => r.status === "active").length, 1);
  });

  for (const [original, observed] of [["turn-a", "turn-b"], ["turn-a", undefined], [undefined, "turn-b"]]) {
    test(`${provider} acquisition replay rejects Turn binding drift from ${original} to ${observed}`, async t => {
      const {store, contender, request} = await setup(t, "native", (p, target) => {
        p.todos = (p.todos as JsonObject[]).filter(todo => todo.todo_id === target);
        p.leases = [];
      });
      const command = {...request, ...(original === undefined ? {} : {bound_turn_instance_id: original})};
      const id = leaseAcquireOperationId(command);
      let decided: JsonObject | undefined;
      const first = await acquire(store, command, async next => { decided = structuredClone(next); });
      assert.equal(first.status, "applied");
      const granted = await loaded(contender);
      const row = (head: JsonObject) => (head.leases as JsonObject[]).find(l => l.todo_id === request.todo_id)!;
      const lease = row(granted.head);
      assert.equal(lease.version, 1);
      assert.equal(lease.lease_epoch, 1);
      assert.equal(lease.bound_turn_instance_id, original);
      assert.deepEqual(lease, decided);
      assert.deepEqual(lease, first.lease);
      const receipt = await contender.readReceipt(id);
      if (receipt.status !== "found") assert.fail("missing acquisition receipt");
      assert.equal(receipt.cursor, granted.cursor);
      assert.equal(receipt.provider_revision, granted.provider_revision);
      assert.deepEqual(receipt.receipts, [first.original_receipt]);
      assert.equal(receipt.receipts[0]!.operation_id, id);
      assert.deepEqual((receipt.receipts[0]!.result as JsonObject).lease, lease);

      const renewal = await mutate(store, {...request, operation: "renew", expected_version: 1});
      assert.equal(renewal.status, "applied");
      const renewed = await loaded(contender);
      const current = {...lease, version: 2};
      assert.deepEqual(row(renewed.head), current);
      const match = await acquire(contender, command);
      assert.equal(match.status, "replayed");
      assert.deepEqual(match.lease, current);

      // Inject only a binding disagreement in the retained head, keeping the grant intact.
      const drift: JsonObject = {...current};
      if (observed === undefined) delete drift.bound_turn_instance_id;
      else drift.bound_turn_instance_id = observed;
      assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
        expected_provider_revision: renewed.provider_revision, operation_id: "synthetic-turn-drift",
        projection: renewed.head, mutations: [{kind: "lease_upsert", lease: drift}]}))).status, "applied");
      const before = await loaded(contender);
      assert.deepEqual(row(before.head), drift);
      const replay = await acquire(contender, command);
      assert.equal(replay.status, "failed");
      assert.equal(replay.reason_code, "idempotency_key_reuse");
      assert.match(String(replay.reason), /Turn binding/);
      assert.match(String(replay.reason), /reconcile/i);
      assert.equal(replay.lease, undefined);
      assert.deepEqual(replay.original_receipt, first.original_receipt);
      assert.deepEqual(await loaded(store), before);
      assert.deepEqual(await store.readReceipt(id), receipt);
      const history = await store.scanCommitted(null, 5);
      if (history.status !== "page") assert.fail("missing lease history");
      assert.equal(history.has_more, false);
      assert.deepEqual(history.transactions.flatMap(tx => tx.receipts).filter(r => r.operation_id === id), receipt.receipts);
    });
  }

  test(`${provider} repository drift rejects current proof and renewal without rewriting receipt`, async t => {
    const {store, contender, request} = await setup(t, "native", (p, target) => {
      (p.todos as JsonObject[]).find(r => r.todo_id === target)!.task_repository = "git:github.com/team/a";
    });
    const first = await acquire(store, request);
    assert.equal(first.status, "applied");
    const head = await loaded(store), next = structuredClone(head.head);
    const todo = (next.todos as JsonObject[]).find(r => r.todo_id === request.todo_id)!;
    todo.task_repository = "git:github.com/team/b";
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      expected_provider_revision: head.provider_revision, operation_id: "synthetic-repository-drift",
      projection: head.head, mutations: [{kind: "todo_upsert", todo}]}))).status, "applied");
    const before = await loaded(store);
    const replay = await acquire(contender, request);
    assert.equal(replay.reason_code, "lease_repository_divergence", JSON.stringify(replay));
    assert.deepEqual(replay.original_receipt, first.original_receipt);
    assert.equal(evaluateCanonicalTaskLeaseProof({todo, lease: first.lease as JsonObject,
      handoff_mode: "hard_lease", actor_agent_id: request.owner, registered_agents: request.registered_agents,
      lease_idempotency_key: request.idempotency_key, lease_expected_version: 1, now: request.now}).code, "lease_repository_divergence");
    assert.equal((await mutate(store, {...request, operation: "renew", expected_version: 1})).reason_code, "lease_repository_divergence");
    assert.deepEqual(await loaded(store), before);
    // Cleanup still uses the exact holder/key/version, not the current repository.
    const released = await mutate(store, {...request, operation: "release", expected_version: 1, ttl_seconds: null});
    assert.equal(released.status, "applied");
    assert.equal((released.lease as JsonObject).version, 1);
    const recovered = await acquire(contender, {...request, idempotency_key: "repository-recovered", expected_version: 1});
    assert.equal(recovered.status, "applied", JSON.stringify(recovered));
    assert.equal((recovered.lease as JsonObject).write_repository, "git:github.com/team/b");
    assert.equal(evaluateCanonicalTaskLeaseProof({todo, lease: recovered.lease as JsonObject,
      handoff_mode: "hard_lease", actor_agent_id: request.owner, registered_agents: request.registered_agents,
      lease_idempotency_key: "repository-recovered", lease_expected_version: 2, now: request.now}).code, "terminal_fence_verified");
    assert.equal((await acquire(store, request)).reason_code, "idempotency_key_reuse");
    assert.deepEqual((await acquire(store, request)).original_receipt, first.original_receipt);
  });

  test(`${provider} malformed frozen repository fails closed with no mutation`, async t => {
    const {store, request} = await setup(t, "native", (p, _target, conflict) => {
      (p.leases as JsonObject[]).find(r => r.todo_id === conflict)!.write_repository = "https://github.com/team/b.git";
    });
    const before = await loaded(store);
    assert.equal((await acquire(store, request)).reason_code, "invalid_canonical_acquire_state");
    assert.deepEqual(await loaded(store), before);
  });
}
