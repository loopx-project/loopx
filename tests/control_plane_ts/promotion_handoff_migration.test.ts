import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFile} from "node:fs/promises";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {HANDOFF_MODES} from "../../loopx/control_plane/coordination/handoff_mode_policy.ts";
import {
  classifyHandoffPolicyLeaseMigration as classify,
  type HandoffPolicyLeaseMigrationObservation as Observation,
  type HandoffPolicyLeaseStatus,
} from "../../loopx/control_plane/coordination/handoff_policy_migration.ts";
import {
  planPromotionHandoffMigration,
} from "../../loopx/control_plane/coordination/promotion_handoff_migration.ts";
import {projection, todo} from "./shadow_file_fixture.ts";

const agents = ["agent-a", "agent-b"];
const observedAt = new Date("2026-09-21T12:00:00Z");

function claimedTodo(index: number, owner = "agent-a"): JsonObject {
  return {
    ...todo(`todo_${String(index).padStart(2, "0")}`),
    claimed_by: owner,
    required_write_scopes: ["src/**"],
  };
}

function activeLease(todoId: string, owner = "agent-a"): JsonObject {
  return {
    schema_version: "task_lease_v0",
    goal_id: "goal-a",
    todo_id: todoId,
    owner,
    idempotency_key: `turn:${todoId}`,
    write_scopes: ["src/**"],
    acquire_ttl_seconds: 2700,
    version: 2,
    lease_epoch: 3,
    status: "active",
    acquired_at: "2026-09-21T11:30:00Z",
    updated_at: "2026-09-21T11:30:00Z",
    expires_at: "2026-09-21T12:30:00Z",
  };
}

test("explicit legacy to hard_lease migration preserves fifty claims without inventing leases", () => {
  const todos = Array.from({length: 50}, (_, index) => claimedTodo(index));
  const plan = planPromotionHandoffMigration(
    projection(todos, [], "legacy"),
    "goal-a",
    "hard_lease",
    agents,
    observedAt,
  );
  assert.equal(plan.ready, true, JSON.stringify(plan));
  assert.equal(plan.previous_mode, "legacy");
  assert.equal(plan.target_mode, "hard_lease");
  assert.equal(plan.preserved_claims.length, 50);
  assert.equal(plan.lease_dispositions.length, 0);
  assert.equal(plan.target_projection.handoff_mode, "hard_lease");
  assert.ok(plan.preserved_claims.every(
    (claim) => claim.disposition === "preserved_assignment_requires_lease",
  ));
});

test("preserve canonicalizes each existing mode without changing ownership policy", () => {
  for (const mode of ["legacy", "soft_claim", "hard_lease"] as const) {
    const head = projection([claimedTodo(1)], [], mode);
    const plan = planPromotionHandoffMigration(head, "goal-a", "preserve", agents, observedAt);
    assert.equal(plan.ready, true, JSON.stringify(plan));
    assert.equal(plan.target_mode, mode);
    assert.equal(plan.changed, false);
    assert.equal(plan.target_projection, head);
  }
});

test("safe active same-owner lease is retained with its fencing identity", () => {
  const lease = activeLease("todo_01");
  const plan = planPromotionHandoffMigration(
    projection([claimedTodo(1)], [lease], "legacy"),
    "goal-a",
    "hard_lease",
    agents,
    observedAt,
  );
  assert.equal(plan.ready, true, JSON.stringify(plan));
  assert.deepEqual(plan.lease_dispositions, [{
    todo_id: "todo_01",
    owner: "agent-a",
    status: "active",
    active: true,
    version: 2,
    lease_epoch: 3,
    disposition: "preserved_active",
  }]);
});

test("keep-mode rejects an active lease that contradicts soft_claim semantics", () => {
  const plan = planPromotionHandoffMigration(
    projection([claimedTodo(1)], [activeLease("todo_01")], "soft_claim"),
    "goal-a",
    "preserve",
    agents,
    observedAt,
  );
  assert.equal(plan.ready, false);
  assert.equal(plan.conflicts[0]?.kind, "active_lease_incompatible_with_soft_claim");
});

test("active lease owner or scope mismatch fails the reviewed migration", () => {
  for (const lease of [
    activeLease("todo_01", "agent-b"),
    {...activeLease("todo_01"), write_scopes: ["docs/**"]},
  ]) {
    const plan = planPromotionHandoffMigration(
      projection([claimedTodo(1)], [lease], "legacy"),
      "goal-a",
      "hard_lease",
      agents,
      observedAt,
    );
    assert.equal(plan.ready, false);
    assert.equal(plan.conflicts[0]?.kind, "active_lease_not_safe_to_preserve");
  }
});

test("migration preserves standalone lease scopes without equating requirements to its grant", () => {
  for (const requiredScopes of [[], ["src/**"]]) {
    const item = {...claimedTodo(1), required_write_scopes: requiredScopes};
    const lease: JsonObject = {...activeLease("todo_01"), write_scopes: ["docs/**", "src/**"]};
    const source = projection([item], [lease], "legacy");
    const plan = planPromotionHandoffMigration(source, "goal-a", "hard_lease", agents, observedAt);
    assert.equal(plan.ready, true, JSON.stringify(plan));
    assert.deepEqual(plan.target_projection, {...source, handoff_mode: "hard_lease"});
    assert.equal(plan.lease_dispositions[0]?.version, lease.version);
    assert.equal(plan.lease_dispositions[0]?.lease_epoch, lease.lease_epoch);
  }
});

test("expired but unreleased execution cannot lose its fence in a soft migration", () => {
  const lease = {...activeLease("todo_01"), expires_at: observedAt.toISOString()};
  const source = projection([claimedTodo(1)], [lease], "soft_claim");
  const plan = planPromotionHandoffMigration(source, "goal-a", "preserve", agents, observedAt);
  assert.equal(plan.ready, false);
  assert.equal(plan.conflicts[0]?.reason_code, "active_lease_incompatible_with_soft_claim");
  assert.deepEqual(source.leases, [lease]);
});

test("explicit migration fails before fencing when a live claim owner is unregistered", () => {
  const plan = planPromotionHandoffMigration(
    projection([claimedTodo(1, "agent-c")], [], "legacy"),
    "goal-a",
    "hard_lease",
    agents,
    observedAt,
  );
  assert.equal(plan.ready, false);
  assert.deepEqual(plan.conflicts, [{
    kind: "claim_owner_not_registered",
    reason_code: "claim_owner_not_registered",
    todo_id: "todo_01",
    claimed_by: "agent-c",
  }]);
});

test("explicit migration rejects unsupported downgrade strategies", () => {
  assert.throws(
    () => planPromotionHandoffMigration(
      projection([claimedTodo(1)], [activeLease("todo_01")], "hard_lease"),
      "goal-a",
      "soft_claim",
      agents,
      observedAt,
    ),
    /handoff_mode_migration/,
  );
});

function* observations(): Generator<Observation> {
  const flags = [false, true];
  const statuses: HandoffPolicyLeaseStatus[] = ["active", "released"];
  for (const validate_ownership of flags)
    for (const target_mode of HANDOFF_MODES)
      for (const lease_status of statuses)
        for (const lease_time_active of flags)
          for (const owner_eligible of flags)
            for (const scope_match of flags)
              for (const repository_match of flags)
                yield {validate_ownership, target_mode, lease_status, lease_time_active,
                  owner_eligible, scope_match, repository_match};
}

test("handoff migration covers all 192 lease observations including saved v0 plans", () => {
  const rows = [...observations()];
  assert.equal(new Set(rows.map(row => JSON.stringify(row))).size, 192);
  for (const row of rows) {
    const fenced = row.validate_ownership && row.lease_status === "active";
    const unsafe = row.lease_time_active && (!row.owner_eligible || !row.scope_match || !row.repository_match);
    const conflict_kind = !fenced ? null : row.target_mode === "soft_claim"
      ? "active_lease_incompatible_with_soft_claim" : unsafe ? "active_lease_not_safe_to_preserve" : null;
    const disposition = conflict_kind ? "conflict" : row.lease_status === "released"
      ? "preserved_released" : row.lease_time_active ? "preserved_active" : "preserved_expired";
    assert.deepEqual(classify(row), {disposition, conflict_kind}, JSON.stringify(row));
  }
});

const frozen = "git:example.org/team/project";
const other = "git:example.org/team/other";
const matched = {...claimedTodo(1), task_repository: "git:example.org/Team/Project"};
const diverged = {...claimedTodo(1), task_repository: other};

function* reviewedLeases() {
  for (const [item, owner, scope, reason] of [
    [undefined, "agent-a", true, "todo_not_found"],
    [diverged, "agent-a", true, "lease_repository_divergence"],
    [claimedTodo(1), "agent-a", true, "lease_repository_divergence"],
    [matched, "agent-a", true, null],
    [diverged, "agent-b", false, "owner_conflicts_with_claim"],
    [diverged, "agent-a", false, "lease_repository_divergence"],
    [matched, "agent-a", false, "active_lease_scope_mismatch"],
  ] as const) {
    const lease = {...activeLease("todo_01", owner), write_repository: frozen, write_scopes: scope ? ["src/**"] : []};
    const head = projection(item ? [item] : [], [lease], "legacy");
    const plan = planPromotionHandoffMigration(head, "goal-a", "hard_lease", agents, observedAt);
    const row: Observation = {validate_ownership: true, target_mode: plan.target_mode, lease_status: "active",
      lease_time_active: true, owner_eligible: !!item && owner === "agent-a",
      scope_match: !!item && scope, repository_match: item === matched};
    yield {plan, row, owner, reason};
  }
}

test("active leases require a Todo and matching frozen repository, with owner then repository then scope precedence", () => {
  for (const {plan, row, owner, reason} of reviewedLeases()) {
    assert.equal(plan.ready, reason === null);
    assert.equal(plan.reason_code, reason ?? undefined);
    assert.deepEqual(plan.conflicts, reason === null ? [] : [{
      kind: "active_lease_not_safe_to_preserve", todo_id: "todo_01", owner, reason_code: reason,
      scope_match: row.scope_match, repository_match: row.repository_match,
    }]);
    assert.equal(plan.lease_dispositions[0]?.disposition, reason === null ? "preserved_active" : "conflict");
  }
  const head = projection([diverged], [{...activeLease("todo_01"), write_repository: frozen}]);
  const saved = planPromotionHandoffMigration(head, "goal-a", "require_existing_hard_lease", [], observedAt);
  assert.equal(saved.ready, true);
  assert.equal(saved.lease_dispositions[0]?.disposition, "preserved_active");
});

test("an orphan does not hide other lease verdicts or relax the canonical graph check", () => {
  const orphan = activeLease("todo_missing");
  const active = activeLease("todo_01");
  const plan = (leases: JsonObject[]) =>
    planPromotionHandoffMigration(projection([matched], leases), "goal-a", "hard_lease", agents, observedAt);
  const mixed = plan([active, orphan]);
  assert.deepEqual(mixed.lease_dispositions.map(row => row.disposition), ["preserved_active", "conflict"]);
  assert.equal(mixed.reason_code, "todo_not_found");
  assert.equal(mixed.conflicts[0]?.scope_match, false);
  assert.throws(() => plan([active, active]), /duplicate lease/);
  assert.throws(() => plan([{...orphan, status: "released"}]), /unknown todo/);
  assert.throws(() => plan([{...orphan, lease_epoch: 0}]), /lease epoch/);
});

test("Lean agrees with all 192 migration decisions and observed promotion verdicts", async t => {
  const model = await readFile(new URL("../models/handoff_policy_migration/HandoffPolicyMigration.lean", import.meta.url), "utf8");
  const checks = [model, "open HandoffPolicyMigration"];
  function witness(o: Observation, disposition: unknown, kind: unknown) {
    const fields = [o.validate_ownership, `.${o.target_mode}`, `.${o.lease_status}`, o.lease_time_active,
      o.owner_eligible, o.scope_match, o.repository_match];
    const conflict = kind === null ? "none" : `some .${kind}`;
    checks.push(`example : classify ⟨${fields.join(", ")}⟩ = ⟨.${disposition}, ${conflict}⟩ := by rfl`);
  }
  for (const row of observations()) {
    const verdict = classify(row);
    witness(row, verdict.disposition, verdict.conflict_kind);
  }
  for (const {row, plan} of reviewedLeases()) {
    witness(row, plan.lease_dispositions[0]?.disposition, plan.conflicts[0]?.kind ?? null);
  }
  const result = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
    {input: checks.join("\n") + "\n", encoding: "utf8", timeout: 60000});
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ENOENT") return t.skip("Lean is not installed");
  if (result.error) throw result.error;
  assert.equal(result.status, 0, result.stdout + result.stderr);
});
