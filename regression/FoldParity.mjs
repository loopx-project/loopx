import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {buildSemanticUnitFoldSwap, recordSemanticUnitAnchor} from "../loopx/control_plane/quota/stage_then_swap.ts";
import {computeCoveredExploratoryDigests, computeTurnParentPrefixDigest, partitionForCoveredFoldSpan} from "../loopx/control_plane/turn_driver/semantic_unit_fold_core.ts";
import {buildSettlementFoldEvalRequest, planNextTurnSemanticUnitFoldProjection} from "../loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts";
import {evaluateSemanticUnitVerifierGate, validateReplayedSemanticUnitVerifierGate} from "../loopx/control_plane/turn_driver/verifier_hook_contract.ts";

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
const labelOf = item => {
  const key = JSON.stringify(item);
  if (!labels.has(key)) labels.set(key, labels.size);
  return labels.get(key);
};
function entries(request) {
  return "[" + request.exploratory_context.map(item =>
    `⟨${Number(item.todo_id === todo_id)}, ${item.replaced_by_semantic_unit_fold === true}, ${labelOf(item)}⟩`
  ).join(", ") + "]";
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

// Contiguous 2-item covered-span & post-settlement suffix conservation parity.
const priorMarker = {todo_id, replaced_by_semantic_unit_fold: true, completion_receipt_id: "r0", source_ref: {path: "r0.json", sha256: "0".repeat(64)}};
const [ancestorItem, covered1, covered2] = [{todo_id: "other", output: "anc-1"}, {todo_id, step: 1, output: "s1 ".repeat(400)}, {todo_id, step: 2, output: "s2 ".repeat(400)}];
const [lateSameTodo, unboundLater] = [{todo_id, step: 3, output: "late-same"}, {todo_id: "later", output: "unbound-later"}];
const savedSpanReq = {parent_prefix: "criteria", exploratory_context: [priorMarker, ancestorItem, covered1, covered2]};
const spanPrefix = computeTurnParentPrefixDigest({request: savedSpanReq, goalId: scope.goal_id, agentId: scope.agent_id, contextEpoch: scope.context_epoch, ignoreExploratoryTodoId: todo_id});
const spanAnchor = recordSemanticUnitAnchor({todo_id, turn_instance_id: "turn-span", context_epoch: scope.context_epoch, prefix_digest: spanPrefix, anchor_step_index: 1, anchor_surface_seq: 1});
const makeSpanEval = (incoming = null, extra = {}) => ({
  ...buildSettlementFoldEvalRequest({
    ...scope, todo_id, turn_instance_id: "turn-span", context_epoch: scope.context_epoch, prefix_digest: spanPrefix,
    anchor: spanAnchor, receipt_id: "receipt-span", journal: {request: savedSpanReq, semantic_unit_fold: incoming},
    source_ref: {path: "span.json", sha256: "b".repeat(64)},
    fold_cfg: {enabled: true, now_step_index: 3, now_surface_seq: 4, context_epoch: scope.context_epoch, tokenizer: {name: "tiktoken", encoding: "o200k_base"}, baseline_tokens: 1800, replacement_tokens: 120, ...extra},
  }).fold_eval_req, anchor: spanAnchor,
});
const spanFold = buildSemanticUnitFoldSwap(makeSpanEval());
assert.equal(spanFold.operator, "FoldToReceipt");
const spanCovered = computeCoveredExploratoryDigests({request: savedSpanReq, todoId: todo_id, recordedBaseline: null});
assert.equal(spanCovered.length, 2);
const latestSpanFold = {...spanFold, covered_exploratory_digests: spanCovered};
const projectSpanReq = (items, extraCfg = {}) => planNextTurnSemanticUnitFoldProjection({
  ...scope, request: {parent_prefix: "criteria", exploratory_context: items}, latest_fold: latestSpanFold, fold_cfg: {replace_exploratory_context: true, ...extraCfg},
});
const exactLive = [priorMarker, ancestorItem, covered1, covered2, lateSameTodo, unboundLater];
const exactProj = projectSpanReq(exactLive);
assert.equal(exactProj.decision, "evaluate_prompt_gate");
assert.deepEqual(exactProj.next_exploratory_context, [priorMarker, ancestorItem, lateSameTodo, unboundLater, exactProj.fold_marker]);
const [savedSpanEntries, covIds, markerId] = [entries(savedSpanReq), [labelOf(covered1), labelOf(covered2)], labelOf(exactProj.fold_marker)];
for (const [items, reason] of [
  [exactLive, null],
  [[priorMarker, {...ancestorItem, output: "mut"}, covered1, covered2, lateSameTodo, unboundLater], "prefix_digest_mismatch"],
  [[{...priorMarker, completion_receipt_id: "mut"}, ancestorItem, covered1, covered2, lateSameTodo, unboundLater], "prefix_digest_mismatch"],
  [[priorMarker, ancestorItem, {...covered1, output: "mut"}, covered2, lateSameTodo, unboundLater], "source_digest_mismatch"],
  [[priorMarker, ancestorItem, covered1, {...covered2, output: "mut"}, lateSameTodo, unboundLater], "source_digest_mismatch"],
  [[priorMarker, ancestorItem, covered1], "source_digest_mismatch"],
  [[priorMarker, ancestorItem, covered1, {todo_id: "mid", output: "interleaved"}, covered2, lateSameTodo, unboundLater], "source_digest_mismatch"],
]) {
  const req = {parent_prefix: "criteria", exploratory_context: items};
  assert.equal(partitionForCoveredFoldSpan(req, todo_id, spanCovered).scopeMismatch, reason === "source_digest_mismatch");
  const proj = projectSpanReq(items);
  assert.equal(reason === null ? proj.decision : proj.fold_payload.fallback_reason, reason ?? "evaluate_prompt_gate");
  const obs = reason === null ? `some (${entries({exploratory_context: proj.next_exploratory_context})})` : "none";
  checks.push(`example : projectSpan 1 ${savedSpanEntries} ${entries(req)} [${covIds}] ${markerId} = ${obs} := by decide`);
}

// 32-item failure_facts budget cap check (32 prior + 1 new -> KeepRaw).
const cap33 = buildSemanticUnitFoldSwap(makeSpanEval({...delivered, preserved_open_obligations: [], preserved_failure_facts: Array.from({length: 32}, (_, i) => `fail-${i}`)}, {failure_facts: ["fail-32"]}));
assert.equal(cap33.operator, "KeepRaw");
assert.equal(cap33.fallback_reason, "failure_facts_budget_exceeded");

// VerifiedClose 7-field scope contract & basis-mutation replay parity with real disk evidence.
const vgDir = mkdtempSync(join(tmpdir(), "fold-vg-"));
try {
  const refs = {receipt: "./receipt.json", oracle: "./oracle.json", source: "./source.json", summary: "./summary.json"};
  for (const rel of Object.values(refs)) writeFileSync(join(vgDir, rel), "{}");
  const baseId = {goal_id: scope.goal_id, todo_id, parent_epoch_ref: scope.context_epoch, child_scope_ref: "child-1", candidate_sha: "sha256:" + "1".repeat(64), acceptance_digest: "3".repeat(64), verifier_version: "v1"};
  const muts = [["goal_id", "goal-2"], ["todo_id", "todo-2"], ["parent_epoch_ref", "epoch-2"], ["child_scope_ref", "child-2"], ["candidate_sha", "sha256:" + "2".repeat(64)], ["acceptance_digest", "4".repeat(64)], ["verifier_version", "v2"]];
  const lScope = id => `⟨${muts.map(([k]) => (id[k] === baseId[k] ? 1 : 2)).join(", ")}⟩`;
  const mkGate = ({reqId = baseId, recId = reqId, evIds = {}, open = false, overlap = "low"} = {}) => ({
    enabled: true, evidence_base_dir: vgDir,
    request: {identity: reqId, receipt_ref: refs.receipt, open_obligations: open, overlap},
    receipt: {identity: recId, verdict: "passed", oracle_evidence_ref: refs.oracle, source_ref: refs.source, summary_ref: refs.summary, falsification_refs: []},
    evidence_records: [["oracle", "oracle_evidence"], ["source", "source"], ["summary", "summary"]].map(([k, role]) => ({ref: refs[k], role, identity: evIds[k] ?? reqId})),
  });
  const checkClose = (opts = {}, readable = true) => {
    const ev = evaluateSemanticUnitVerifierGate(mkGate(opts), {todo_id, context_epoch: scope.context_epoch, goal_id: scope.goal_id, has_open_obligations: false});
    const ok = ev.recommendation?.action === "FoldToReceipt";
    const [oId, sId, mId] = [opts.evIds?.oracle ?? baseId, opts.evIds?.source ?? baseId, opts.evIds?.summary ?? baseId];
    checks.push(`example : admitClose ${lScope(baseId)} ${lScope(opts.recId ?? baseId)} true ${Boolean(opts.open)} ${(opts.overlap ?? "low") === "low"} ⟨true, ${lScope(oId)}, true⟩ ⟨true, ${lScope(sId)}, true⟩ ⟨true, ${lScope(mId)}, ${readable}⟩ = ${ok} := by decide`);
    return ev.recommendation.action;
  };
  assert.equal(checkClose(), "FoldToReceipt");
  const committedVgFold = buildSemanticUnitFoldSwap(makeSpanEval(null, {verifier_gate: mkGate()}));
  assert.equal(committedVgFold.operator, "FoldToReceipt");
  for (const [k, v] of muts) {
    assert.equal(checkClose({recId: {...baseId, [k]: v}}), "KeepRaw");
    for (const role of ["oracle", "source", "summary"]) assert.equal(checkClose({evIds: {[role]: {...baseId, [k]: v}}}), "KeepRaw");
  }
  assert.equal(checkClose({open: true}), "KeepRaw");
  assert.equal(checkClose({overlap: "high"}), "KeepRaw");
  unlinkSync(join(vgDir, refs.summary));
  assert.equal(checkClose({}, false), "KeepRaw");
  writeFileSync(join(vgDir, refs.summary), "{}");

  const succId = {...baseId, todo_id: "todo-2", acceptance_digest: "4".repeat(64)};
  for (const mode of ["same_scope_replay", "next_turn_projection"]) {
    const nextTurn = mode === "next_turn_projection";
    const checkReplay = (reqId, {epoch = scope.context_epoch, open = false, readable = true} = {}) => {
      const res = validateReplayedSemanticUnitVerifierGate({cached_fold: committedVgFold, verifier_gate: mkGate({reqId}), mode, context: {todo_id, context_epoch: epoch, goal_id: scope.goal_id, has_open_obligations: open}});
      checks.push(`example : admitReplay ${nextTurn} 1 ${reqId.todo_id === todo_id ? 1 : 2} ${epoch === scope.context_epoch} ${reqId.acceptance_digest === baseId.acceptance_digest} ${open} ${readable} = ${res.valid} := by decide`);
      return res.valid;
    };
    assert.equal(checkReplay(baseId), true);
    assert.equal(checkReplay({...baseId, acceptance_digest: "4".repeat(64)}), false);
    assert.equal(checkReplay(baseId, {epoch: "epoch-2"}), false);
    assert.equal(checkReplay(baseId, {open: true}), false);
    assert.equal(checkReplay(succId), nextTurn);
    unlinkSync(join(vgDir, refs.summary));
    assert.equal(checkReplay(baseId, {readable: false}), false);
    assert.equal(checkReplay(succId, {readable: false}), false);
    writeFileSync(join(vgDir, refs.summary), "{}");
  }
  assert.equal(planNextTurnSemanticUnitFoldProjection({
    ...scope, request: savedSpanReq, latest_fold: {...committedVgFold, covered_exploratory_digests: spanCovered},
    fold_cfg: {replace_exploratory_context: true, verifier_gate: {enabled: true, request: {identity: succId}}},
  }).decision, "evaluate_prompt_gate");
} finally {
  rmSync(vgDir, {recursive: true, force: true});
}

const model = readFileSync("regression/FoldParity.lean", "utf8");
const verify = rows => execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open FoldParity", ...rows].join("\n"), encoding: "utf8", timeout: 60000,
});
verify(checks);
const badControls = [
  "projectSpan 1 [⟨1, false, 1⟩, ⟨1, false, 2⟩] [⟨1, false, 1⟩, ⟨0, false, 9⟩, ⟨1, false, 2⟩] [1, 2] 3 = some [⟨0, false, 9⟩, ⟨1, true, 3⟩]",
  "admitClose ⟨1,1,1,1,1,1,1⟩ ⟨1,1,1,1,1,1,1⟩ true true true ⟨true, ⟨1,1,1,1,1,1,1⟩, true⟩ ⟨true, ⟨1,1,1,1,1,1,1⟩, true⟩ ⟨true, ⟨1,1,1,1,1,1,1⟩, true⟩ = true",
  "admitReplay true 1 1 true false false true = true",
  "admitReplay true 1 2 true true false false = true",
];
for (const wrong of badControls) {
  assert.throws(() => verify([`example : ${wrong} := by decide`]), e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${checks.length} fold observations and rejected ${badControls.length} negative controls.`);
