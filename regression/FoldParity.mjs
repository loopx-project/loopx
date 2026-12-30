import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {buildSemanticUnitFoldSwap, recordSemanticUnitAnchor} from "../loopx/control_plane/quota/stage_then_swap.ts";
import {computeCoveredExploratoryDigests, computeTurnParentPrefixDigest} from "../loopx/control_plane/turn_driver/semantic_unit_fold_core.ts";
import {buildSettlementFoldEvalRequest, planNextTurnSemanticUnitFoldProjection} from "../loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts";

const scope = {goal_id: "goal", agent_id: "worker", context_epoch: "epoch"};
const todo_id = "todo";
const checks = [];
function stage(ancestors, turn, delivered) {
  const prior = delivered?.preserved_open_obligations ?? [];
  const request = {parent_prefix: "criteria", exploratory_context: [
    ...ancestors, {todo_id, output: "work ".repeat(1000)},
  ]};
  const prefix_digest = computeTurnParentPrefixDigest({
    request, goalId: scope.goal_id, agentId: scope.agent_id,
    contextEpoch: scope.context_epoch, ignoreExploratoryTodoId: todo_id,
  });
  const identity = {todo_id, turn_instance_id: `turn-${turn}`, context_epoch: scope.context_epoch, prefix_digest};
  const anchor = recordSemanticUnitAnchor({...identity, anchor_step_index: 1, anchor_surface_seq: 1});
  const prepare = (incoming, extra = {}) => buildSettlementFoldEvalRequest({
    ...scope, ...identity, anchor, receipt_id: `receipt-${turn}`,
    journal: {request, semantic_unit_fold: incoming ?? null},
    source_ref: {path: "result.json", sha256: "a".repeat(64)},
    fold_cfg: {
      enabled: true, now_step_index: 3, now_surface_seq: 4, context_epoch: scope.context_epoch,
      tokenizer: {name: "tiktoken", encoding: "o200k_base"}, baseline_tokens: 1800, replacement_tokens: 120,
      open_obligations: [`check-${turn}`], ...extra,
    },
  }).fold_eval_req;
  const evaluate = payload => buildSemanticUnitFoldSwap({...payload, anchor});
  const prepared = prepare(delivered);
  const fold = evaluate(prepared);
  if (turn === 2) {
    for (let mask = 0; mask < 16; mask++) {
      const [sameEpoch, committed, replayed, receipt] = [1, 2, 4, 8].map(bit => Boolean(mask & bit));
      const isolated = evaluate(prepare({
        ...delivered, context_epoch: sameEpoch ? scope.context_epoch : "other",
        status: committed ? "committed" : "pending", replayed, operator: receipt ? "FoldToReceipt" : "KeepRaw",
      }));
      const ids = isolated.preserved_open_obligations.map(fact => Number(fact.slice("check-".length)));
      checks.push(`example : forward ${sameEpoch} ${committed} ${replayed} ${receipt} [1] [2] = [${ids}] := by decide`);
    }
    const explicit = {...prepared.completion_receipt, open_obligations: ["extra", "check-1"]};
    const combined = evaluate(prepare(delivered, {completion_receipt: explicit}));
    assert.deepEqual(combined.preserved_open_obligations, ["extra", "check-1", "check-2"]);
  }
  if (prior.length === 64) {
    assert.equal(fold.operator, "KeepRaw");
    assert.equal(fold.fallback_reason, "open_obligations_budget_exceeded");
    assert.deepEqual(fold.preserved_open_obligations, [...prior, `check-${turn}`]);
    return;
  }
  assert.equal(fold.operator, "FoldToReceipt", fold.fallback_reason);
  const latest_fold = {...fold, covered_exploratory_digests:
    computeCoveredExploratoryDigests({request, todoId: todo_id, recordedBaseline: null})};
  const project = input => planNextTurnSemanticUnitFoldProjection({
    ...scope, request: input, latest_fold, fold_cfg: {replace_exploratory_context: true},
  });
  const result = project(request);
  assert.equal(result.decision, "evaluate_prompt_gate", result.fold_payload?.fallback_reason);
  assert.deepEqual(result.projected_fold.preserved_open_obligations, [...prior, `check-${turn}`]);
  return {request, project, result};
}

// Assign labels from the actual input, independently of the production digest.
const labels = new Map();
function entries(request) {
  return "[" + request.exploratory_context.map(item => {
    const key = JSON.stringify(item);
    if (!labels.has(key)) labels.set(key, labels.size);
    return `⟨${Number(item.todo_id === todo_id)}, ${item.replaced_by_semantic_unit_fold === true}, ${labels.get(key)}⟩`;
  }).join(", ") + "]";
}

let ancestors = [];
let delivered;
for (let turn = 1; turn <= 5; turn++) {
  const {request, project, result} = stage(ancestors, turn, delivered);
  const saved = entries(request);
  // Change each ancestor individually, the covered output, or only a suffix.
  for (let i = 0; i <= request.exploratory_context.length; i++) {
    const live = structuredClone(request);
    const items = live.exploratory_context;
    if (i === items.length) items.push({todo_id: "later", output: "new"});
    else if (items[i].replaced_by_semantic_unit_fold) items[i].completion_receipt_id = "changed";
    else items[i].output = "changed";
    const sameSource = i !== ancestors.length;
    const replay = project(live);
    const allowed = replay.decision === "evaluate_prompt_gate";
    if (!allowed) {
      assert.equal(replay.decision, "keep_raw");
      assert.equal(replay.fold_payload.preserves_raw_state, true);
      assert.equal(replay.fold_payload.fallback_reason, sameSource ? "prefix_digest_mismatch" : "source_digest_mismatch");
    }
    checks.push(`example : eligible 1 ${saved} ${entries(live)} ${sameSource} = ${allowed} := by decide`);
  }
  ancestors = [...result.next_exploratory_context, {todo_id: "other", output: `evidence-${turn}`}];
  delivered = result.projected_fold;
  const ids = delivered.preserved_open_obligations.map(fact => Number(fact.slice("check-".length)));
  checks.push(`example : carry (List.range' 1 ${turn - 1}) [${turn}] = [${ids}] := by decide`);
}
stage([], 65, {...delivered, preserved_open_obligations: Array.from({length: 64}, (_, i) => `check-${i + 1}`)});
const model = readFileSync("regression/FoldParity.lean", "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open FoldParity", ...checks].join("\n"), timeout: 60000, stdio: ["pipe", "inherit", "inherit"],
});
console.log(`Lean checked ${checks.length} fold observations.`);
