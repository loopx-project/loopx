import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {coordinationTodoReadModel} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {TODO_DOMAIN_READ_RECORD_SCHEMA} from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {executeGoalSuggestions} from "../../loopx/control_plane/work_items/suggestions.ts";

const goalId = "goal-suggestions-parity";
const sampleCandidate = (idx: number, overrides: JsonObject = {}): JsonObject => ({
  proposal_id: `sug_${idx}`, fingerprint: `fp_issue_${idx}`, source_kind: "trajectory_friction",
  evidence_level: "verified", frequency_count: 6, sample_human_turns: 30, title: `Root-cause card ${idx}`,
  problem_summary: "Repeated status checks observed across 30 manual turns.",
  root_cause: "Diagnostics view lacked frozen startup revision.",
  proposed_solution: "Expose frozen runtime revision in Diagnostics.", target_layer: "product_capability",
  draft: {
    kind: "visual_preview",
    visual_preview: {format: "inline_svg_safe", title: "Before vs After", payload: "<svg viewBox=\"0 0 10 10\"><rect width=\"10\" height=\"10\"/></svg>"},
    affected_artifacts: ["apps/workbench/packages/web/src/components/ObservabilityPage.tsx"],
    verification_plan: "Verify Diagnostics renders startup revision across 390px and 1440px.",
    falsification_criterion: "Revert if version polling turns do not drop within 7 days.",
  },
  ...overrides,
});

async function seedStore(provider: "file" | "sqlite"): Promise<{dir: string; store: AuthorityStore}> {
  const dir = await mkdtemp(join(tmpdir(), `suggestions-${provider}-`));
  const store: AuthorityStore = provider === "file" ? new FileAuthorityStore(dir, goalId) : new SqliteAuthorityStore(dir, goalId);
  await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
    goal_id: goalId, todos: [], leases: [], todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
  return {dir, store};
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: dual-surface concurrent approval, adopt-vs-dismiss race, receipt recovery, and coverage math`, async t => {
    const {dir, store} = await seedStore(provider);
    t.after(() => rm(dir, {recursive: true, force: true}));

    const five = [1, 2, 3, 4, 5].map(i => sampleCandidate(i));
    const proposed = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "prop-batch-1", candidates: five});
    assert.equal(proposed.ok, true); assert.equal((proposed.accepted_proposal_ids as string[]).length, 5);

    const overCap = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "prop-over", candidates: [sampleCandidate(6)]});
    assert.equal(overCap.ok, false); assert.equal(overCap.reason_code, "suggestion_active_cap_reached");

    // 1. Concurrent dual-surface approval (Card adopt vs Dreaming approve against same expected_provider_revision)
    const rev1 = String((await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId})).provider_revision);
    const [cardAdopt, dreamingApprove] = await Promise.all([
      executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "op-card-adopt-1", proposal_id: "sug_1", decision: "adopt", expected_provider_revision: rev1, registered_agents: ["agy-cli"], claimed_by: "agy-cli"}),
      executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "op-dream-approve-1", proposal_id: "sug_1", decision: "approve", expected_provider_revision: rev1, registered_agents: ["agy-cli"]}),
    ]);
    const winners = [cardAdopt, dreamingApprove].filter(r => r.ok === true);
    assert.equal(winners.length, 1);
    const todoId = String(winners[0]!.adopted_todo_id);
    assert.equal(winners[0]!.promoted_todo_id, todoId);

    const winnerOp = winners[0] === cardAdopt ? "op-card-adopt-1" : "op-dream-approve-1";
    const receiptLookup = await executeGoalSuggestions(store, {operation: "receipt", goal_id: goalId, receipt_operation_id: winnerOp});
    assert.equal(receiptLookup.ok, true); assert.equal(receiptLookup.status, "found");
    const replay = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: winnerOp, proposal_id: "sug_1", decision: "adopt", registered_agents: ["agy-cli"], ...(winnerOp === "op-card-adopt-1" ? {claimed_by: "agy-cli"} : {})});
    assert.equal(replay.status, "replayed"); assert.equal(replay.adopted_todo_id, todoId);
    const idempotent = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "op-idem-1", proposal_id: "sug_1", decision: "approve"});
    assert.equal(idempotent.status, "no_change"); assert.equal(idempotent.promoted_todo_id, todoId);

    for (const i of [2, 3, 4, 5]) {
      const d = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: `defer-${i}`, proposal_id: `sug_${i}`, decision: "defer"});
      assert.equal(d.ok, true);
    }
    const lockedDefer = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "illegal-adopt-deferred", proposal_id: "sug_2", decision: "adopt"});
    assert.equal(lockedDefer.ok, false); assert.equal(lockedDefer.reason_code, "suggestion_deferred_requires_reopen");

    const metrics = (await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId})).reflect_metrics as JsonObject;
    assert.equal(metrics.adoption_rate, 1); assert.equal(metrics.decision_coverage, 0.2);

    const reopened = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "reopen-2", proposal_id: "sug_2", decision: "reopen"});
    assert.equal(reopened.ok, true);

    // Re-proposing a deferred proposal's fingerprint while deferred opens the new proposal, and reopening
    // the deferred one must fail closed without duplicating the active fingerprint or mutating store state.
    const reproposedSameFp = await executeGoalSuggestions(store, {
      operation: "propose", goal_id: goalId, operation_id: "repropose-fp3",
      candidates: [sampleCandidate(30, {fingerprint: "fp_issue_3"})],
    });
    assert.equal(reproposedSameFp.ok, true);
    assert.deepEqual(reproposedSameFp.accepted_proposal_ids, ["sug_30"]);
    const beforeConflictInspect = await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId});
    const reopenDupFp = await executeGoalSuggestions(store, {
      operation: "decide", goal_id: goalId, operation_id: "reopen-dup-fp3", proposal_id: "sug_3", decision: "reopen",
    });
    assert.equal(reopenDupFp.ok, false);
    assert.equal(reopenDupFp.reason_code, "suggestion_active_fingerprint_conflict");
    const afterConflictInspect = await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId});
    assert.equal(afterConflictInspect.provider_revision, beforeConflictInspect.provider_revision);
    assert.equal(afterConflictInspect.queue_revision, beforeConflictInspect.queue_revision);
    assert.equal(
      (afterConflictInspect.active_proposals as JsonObject[]).filter(p => p.fingerprint === "fp_issue_3").length,
      1,
    );
    assert.equal(
      (afterConflictInspect.proposals as JsonObject[]).find(p => p.proposal_id === "sug_3")?.status,
      "deferred",
    );

    const revBeforeRace = String(afterConflictInspect.provider_revision);
    const dismissed = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "dismiss-2", proposal_id: "sug_2", decision: "reject", reason: "Low priority noise", expected_provider_revision: revBeforeRace});
    assert.equal(dismissed.ok, true);
    const staleAdopt = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "stale-adopt-2", proposal_id: "sug_2", decision: "adopt", expected_provider_revision: revBeforeRace});
    assert.equal(staleAdopt.ok, false); assert.equal(staleAdopt.reason_code, "suggestion_revision_conflict");

    // Raw count increase without exposure doubling stays suppressed; 2x rate lifts while keeping original rejection
    const rawCountTry = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "resurface-raw", candidates: [sampleCandidate(20, {fingerprint: "fp_issue_2", frequency_count: 12, sample_human_turns: null})]});
    assert.deepEqual(rawCountTry.suppressed_proposal_ids, ["sug_20"]);
    const doubledRateTry = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "resurface-doubled", candidates: [sampleCandidate(21, {fingerprint: "fp_issue_2", frequency_count: 12, sample_human_turns: 30})]});
    assert.deepEqual(doubledRateTry.accepted_proposal_ids, ["sug_21"]);

    const loaded = await store.loadAuthority();
    assert.equal(loaded.status, "loaded"); assert.equal((loaded.head.todos as unknown[]).length, 1);
    assert.equal(((loaded.head.suggestion_queue as JsonObject).suppressions as unknown[]).length, 1);
  });

  test(`${provider}: rejects unsafe SVG, private local paths, and reports null metrics on empty denominator`, async t => {
    const {dir, store} = await seedStore(provider);
    t.after(() => rm(dir, {recursive: true, force: true}));
    const empty = await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId});
    assert.equal((empty.reflect_metrics as JsonObject).adoption_rate, null); assert.equal((empty.reflect_metrics as JsonObject).decision_coverage, null);

    for (const [idx, badSvg] of [
      "<svg onload=\"alert(1)\"></svg>",
      "<svg viewBox=\"0 0 10 10\"><rect/onload=\"alert(1)\"/></svg>",
      "<svg viewBox=\"0 0 10 10\"><animate attributeName=\"x\" onbegin=\"alert(1)\"/></svg>",
      "<svg viewBox=\"0 0 10 10\"><a xlink:href=\"&#106;avascript:alert(1)\"><text>x</text></a></svg>",
      "<svg viewBox=\"0 0 10 10\"><use href=\"//evil.example/x\"/></svg>",
      "<svg viewBox=\"0 0 10 10\"><rect width=\"10\" height=\"10\" style=\"background-image: \\75 rl(\\68 ttps:\\2f\\2f evil.example/p)\"/></svg>",
    ].entries()) {
      const xss = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: `xss-${idx}`, candidates: [sampleCandidate(1, {draft: {...(sampleCandidate(1).draft as JsonObject), visual_preview: {format: "inline_svg_safe", title: "XSS", payload: badSvg}}})]});
      assert.equal(xss.ok, false); assert.equal(xss.reason_code, "suggestion_unsafe_svg");
    }

    const leak = await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "leak", candidates: [sampleCandidate(2, {root_cause: "Failed reading " + "/" + "Users/alice/secret/chat.jsonl"})]});
    assert.equal(leak.ok, false); assert.equal(leak.reason_code, "suggestion_redaction_violation");

    // Pre-validate reason on adopt/defer before AuthorityStore commit so unsafe reason never creates split-brain Todos
    await executeGoalSuggestions(store, {operation: "propose", goal_id: goalId, operation_id: "seed-reason-guard", candidates: [sampleCandidate(3)]});
    for (const dec of ["adopt", "defer"] as const) {
      const badReason = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: `bad-reason-${dec}`, proposal_id: "sug_3", decision: dec, reason: "Path " + "/" + "Users/alice/private.txt"});
      assert.equal(badReason.ok, false); assert.equal(badReason.reason_code, "suggestion_redaction_violation");
    }
    const checkAfter = await store.loadAuthority();
    assert.equal(checkAfter.status, "loaded"); assert.equal((checkAfter.head.todos as unknown[]).length, 0);
  });

  test(`${provider}: imports historical Dreaming proposals and promoted_todo_id, and blocks ambiguous mappings`, async t => {
    const {dir, store} = await seedStore(provider);
    t.after(() => rm(dir, {recursive: true, force: true}));

    const imported = {
      corrupt_history_rows: 0,
      proposals: [
        {...sampleCandidate(101, {proposal_id: "dreaming_hist_1", fingerprint: "dreaming.hist_1"}), created_at: "2026-12-26T00:00:00Z"},
        {...sampleCandidate(102, {proposal_id: "dreaming_hist_2", fingerprint: "dreaming.hist_2"}), created_at: "2026-12-26T01:00:00Z"},
      ],
      decisions: [
        {proposal_id: "dreaming_hist_1", decision: "approve", promoted_todo_id: "todo_prior_42", generated_at: "2026-12-26T02:00:00Z"},
      ],
    };

    // Read-only inspect projects imported Dreaming history without mutating AuthorityStore
    const view = await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId, imported_dreaming: imported});
    assert.equal(view.ok, true);
    const p1 = (view.proposals as JsonObject[]).find(p => p.proposal_id === "dreaming_hist_1")!;
    assert.equal(p1.status, "adopted"); assert.equal(p1.adopted_todo_id, "todo_prior_42"); assert.equal(p1.promoted_todo_id, "todo_prior_42");
    assert.equal((view.active_proposals as JsonObject[]).length, 1);

    // Committing a decision on dreaming_hist_2 persists imported Dreaming history atomically
    const decided = await executeGoalSuggestions(store, {operation: "decide", goal_id: goalId, operation_id: "decide-hist-2", proposal_id: "dreaming_hist_2", decision: "dismiss", reason: "Obsolete exploration", imported_dreaming: imported});
    assert.equal(decided.ok, true); assert.equal(decided.proposal_status, "dismissed");

    // Ambiguous mappings fail closed: missing promoted_todo_id, conflicting decisions, corrupt rows, or canonical vs history conflict
    for (const badImport of [
      {...imported, decisions: [{proposal_id: "dreaming_hist_1", decision: "approve", promoted_todo_id: null}]},
      {...imported, decisions: [{proposal_id: "dreaming_hist_1", decision: "approve", promoted_todo_id: "todo_prior_42"}, {proposal_id: "dreaming_hist_1", decision: "approve", promoted_todo_id: "todo_other_99"}]},
      {...imported, corrupt_history_rows: 1},
      {...imported, decisions: [...imported.decisions, {proposal_id: "dreaming_hist_2", decision: "approve", promoted_todo_id: "todo_conflict_88"}]},
    ]) {
      const blocked = await executeGoalSuggestions(store, {operation: "inspect", goal_id: goalId, imported_dreaming: badImport});
      assert.equal(blocked.ok, false); assert.equal(blocked.reason_code, "suggestion_ambiguous_dreaming_import");
    }
  });
}
