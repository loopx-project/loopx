import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {updateNativeContextLifecycle} from "../loopx/control_plane/quota/native_context_lifecycle.ts";

const model = readFileSync(new URL("./HandoffRotation.lean", import.meta.url), "utf8");
const event = {session_id: "session", cwd: "/repo", hook_event_name: "PreCompact"};
const stage = state => updateNativeContextLifecycle({state, event, new_epoch: "next"});
const receipt = id => ({
  operator: "FoldToReceipt", todo_id: "todo", turn_instance_id: "turn",
  completion_receipt_id: id, replacement_text: `receipt ${id}`,
});
const seen = (page, id) => page?.delivered !== true &&
  Boolean(page?.folds.some(f => f.completion_receipt_id === id));
const checks = [];
// Enumerate acknowledgement schedules. Extra live rows move the first
// receipt from the visible page into prior history without hitting the cap.
for (let width = 0; width <= 4; ++width) {
  for (let bits = 0; bits < 2 ** width; ++bits) {
    const rounds = Array.from({length: width}, (_, i) => Boolean(bits & (1 << i)));
    let state = {...event, context_epoch: "source", semantic_unit_folds: {todo: receipt("a")}};
    const observed = [];
    for (const ack of rounds) {
      state = stage(state);
      const page = state.compaction_fold_handoff;
      observed.push(ack && seen(page, "a"));
      if (ack) page.delivered = true;
      if (ack && !state.semantic_unit_folds.extra) state.semantic_unit_folds.extra = receipt("b");
    }
    const rotated = stage({...state, candidate: {}});
    assert.equal(rotated.context_epoch, "next");
    assert.equal(rotated.semantic_unit_folds, undefined);
    observed.push(seen(rotated.compaction_fold_handoff, "a"));
    checks.push(`example : trace false [${rounds}] = [${observed}] := by decide`);
  }
}

for (const same of [false, true]) {
  for (const prior of [false, true]) {
    for (const covered of [false, true]) {
      for (const delivered of [false, true]) {
        const state = stage({...event, context_epoch: "source", semantic_unit_folds: {todo: receipt("a")}});
        const page = state.compaction_fold_handoff;
        if (prior) page.prior_delivered_tokens = [...page.covered_tokens];
        if (!covered) {
          page.folds = [];
          page.covered_tokens = [];
        }
        if (!same) page.target_epoch = "retired";
        page.delivered = delivered;
        const result = stage({...state, candidate: {}});
        const actual = seen(result.compaction_fold_handoff, "a");
        checks.push(`example : eligible ${same} ${prior} ${covered} ${delivered} = ${actual} := by decide`);
        state.semantic_unit_folds.todo = receipt("revision");
        assert.ok(seen(stage({...state, candidate: {}}).compaction_fold_handoff, "revision"));
      }
    }
  }
}
function verify(rows) {
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: model + "\nopen HandoffRotation\n" + rows.join("\n"), encoding: "utf8", timeout: 60000,
  });
}
verify(checks);
for (const wrong of ["trace false [true] = [true,true]", "trace false [false] = [false,false]"]) {
  assert.throws(() => verify([`example : ${wrong} := by decide`]),
    e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${checks.length} rotation observations and rejected two negative controls.`);
