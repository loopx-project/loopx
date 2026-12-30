import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {FileAuthorityStore} from "../loopx/control_plane/coordination/file_authority_store.ts";
import {executeCoordinationTodoTerminalLifecycle as execute} from "../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {authorityProjectionFixture} from "../tests/control_plane_ts/authority_projection_fixture.ts";

const model = readFileSync(new URL("./ReplanParity.lean", import.meta.url), "utf8");
const checks = [];
const subset = mask => [0, 1, 2].filter(v => mask & (1 << v));
const id = v => "todo_" + v;
let indirect = 0;

// Compare the terminal preview before any write. Unrelated rejections invalidate the observation.
async function decisions(rows, proposals) {
  const root = await mkdtemp(join(tmpdir(), "replan-parity-"));
  try {
    const goal = "replan";
    const store = new FileAuthorityStore(root, goal);
    const todos = rows.map((links, v) => ({todo_id: id(v), role: "agent", archive_state: "active",
      text: "Review item " + v, status: v ? "done" : "open", done: v !== 0, claimed_by: "agent-a", ...links}));
    const seed = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: authorityProjectionFixture(goal, todos), receipts: [], events: []});
    assert.equal(seed.status, "applied");
    const blocked = [];
    for (const proposal of proposals) {
      const result = await execute(store, {goal_id: goal, todo_id: id(0), command: "complete",
        expected_role: "agent", actor_agent_id: "agent-a", registered_agents: ["agent-a"],
        operation_identity: {kind: "explicit", operation_id: "check-link"}, lifecycle_grants: [],
        authority_reason: null, decision_outcome: null, lease_idempotency_key: null, lease_expected_version: null,
        allow_user_gate_auto_acquire: false, requested_no_followup: false, requested_completion_turn_key: null,
        requested_completion_identity_source: null, linked_successor_todo_ids: proposal.map(id), successor_intents: [],
        note: null, evidence: "Reviewed work", reason: null, clear_claim: false, validation_declaration: null,
        validation_receipt: null, completion_policy_request: null, dry_run: true, now: new Date("2026-09-27T00:00:00Z")});
      if (result.status !== "planned") {
        assert.equal(result.reason_code, "todo_successor_cycle", JSON.stringify(result));
        assert.equal(result.status, "failed");
      }
      blocked.push(result.status !== "planned");
    }
    assert.equal((await store.loadAuthority()).provider_revision, seed.provider_revision);
    return blocked;
  } finally { await rm(root, {recursive: true, force: true}); }
}

// All prior edges from two other nodes, including loops, and all proposed links.
const choices = Array.from({length: 8}, (_, i) => subset(i));
for (let mask = 0; mask < 64; mask++) {
  const graph = [[], subset(mask), subset(mask >> 3)];
  const rows = graph.map(edges => ({successor_todo_ids: edges.map(id)}));
  const blocked = await decisions(rows, choices);
  for (const [choice, links] of choices.entries()) {
    if (blocked[choice] && !links.includes(0)) indirect++;
    checks.push(`example : List.any ${JSON.stringify(links)} (reaches ${JSON.stringify(graph)} 0 3) = ${blocked[choice]} := by decide`);
  }
}
assert.equal(checks.length, 512);
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open ReplanParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
const chain = [{}];
for (let i = 1; i <= 10000; i++) chain.push({superseded_by: id(i + 1)});
chain.push({});
assert.deepEqual(await decisions(chain, [[1]]), [false]);
chain[10001] = {successor_todo_ids: [id(1), id(0)]};
assert.deepEqual(await decisions(chain, [[1]]), [true]);
console.log(`${checks.length} successor decisions matched Lean, ${indirect} indirect returns missed by self-only checks`);
