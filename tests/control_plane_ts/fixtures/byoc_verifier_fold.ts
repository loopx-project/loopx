// The operator supplies a verdict. A separate Core completion is required to fold.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import {
  buildSemanticUnitFoldSwap, recordSemanticUnitAnchor,
} from "../../../loopx/control_plane/quota/stage_then_swap.ts";
import type {
  VerifiedScopeEvidence, VerifierScopeReceipt,
} from "../../../loopx/control_plane/turn_driver/verifier_hook_contract.ts";
import { recommendVerifiedClose } from "./verifier_hook_contract.ts";

const digest = (bytes: string | Buffer) => createHash("sha256").update(bytes).digest("hex");
const input = readFileSync(0);
const result = JSON.parse(input.toString("utf8"));
const verdictDigest = digest(input);
const identity = {
  goal_id: "offline", todo_id: "allocation", parent_epoch_ref: "parent", child_scope_ref: "allocation-check",
  candidate_sha: result.candidate_sha, acceptance_digest: digest("shape + store_binding + allocation"),
  verifier_version: "example-v0",
};

const evidence = new Map<string, VerifiedScopeEvidence>();
function register(ref: string, role: VerifiedScopeEvidence["role"]): string {
  evidence.set(ref, {ref, role, identity});
  return ref;
}
const receiptRef = "verdict:" + verdictDigest;
const base = {
  identity, source_ref: register("source:" + result.candidate_sha, "source"),
  oracle_evidence_ref: register(receiptRef, "oracle_evidence"), falsification_refs: [],
};
const failedChecks = Object.keys(result.checks).filter(key => result.checks[key] === "failed");
const receipt: VerifierScopeReceipt = result.accepted
  ? {...base, verdict: "passed", summary_ref: register("summary:" + verdictDigest, "summary")}
  : {...base, verdict: "failed", counterexample_ref: register("check:" + failedChecks.join(","), "counterexample")};
const request = {identity, receipt_ref: receiptRef, overlap: "low" as const, open_obligations: false};
const reader = {
  readReceipt: (ref: string) => ref === receiptRef ? receipt : undefined,
  readEvidence: (ref: string) => evidence.get(ref),
};
const close = recommendVerifiedClose(request, reader);
const stale = recommendVerifiedClose({...request, identity: {...identity, verifier_version: "different"}}, reader);
assert.deepEqual(stale, {action: "KeepRaw"});
assert.deepEqual(recommendVerifiedClose(request, {...reader, readEvidence: () => undefined}), {action: "KeepRaw"});

const scope = {
  todo_id: identity.todo_id, turn_instance_id: "fixture-turn",
  context_epoch: identity.parent_epoch_ref, prefix_digest: process.argv[2],
};
const anchor = recordSemanticUnitAnchor({...scope, anchor_step_index: 2, anchor_surface_seq: 2});
const foldInputs = {
  ...scope, enabled: true, anchor, now_step_index: 8, now_surface_seq: 8,
  baseline_tokens: 1024, replacement_tokens: 100, tokenizer: {name: "tiktoken", encoding: "o200k_base"},
};
const counterexample = close.action === "KeepRaw" ? close.counterexample_ref : undefined;
const withoutCompletion = buildSemanticUnitFoldSwap({
  ...foldInputs, completion_receipt: null, failure_facts: counterexample ? [counterexample] : [],
});
assert.equal(withoutCompletion.operator, "KeepRaw");
const completion = {
  todo_id: identity.todo_id, completion_receipt_id: "fixture-completion", exit_code: 0, sha256: verdictDigest,
  source_ref: {path: "verdict.json", sha256: verdictDigest}, failure_facts: [], open_obligations: [],
};
const fold = close.action === "FoldToReceipt"
  ? buildSemanticUnitFoldSwap({...foldInputs, completion_receipt: completion})
  : withoutCompletion;
console.log(JSON.stringify({
  fold, counterexample: counterexample ?? null,
}));
