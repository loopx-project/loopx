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

// Multi-token, multi-epoch schedules against production updateNativeContextLifecycle.
const parseIds = arr => arr.map(t => Number(JSON.parse(t)[1]));
const leanState = st => {
  const ep = Number(st.context_epoch.slice(1));
  const live = Object.values(st.semantic_unit_folds ?? {}).map(f => Number(f.completion_receipt_id));
  const h = st.compaction_fold_handoff;
  if (!h) return `⟨${ep}, [${live}], none⟩`;
  const folds = h.folds.map(f => Number(f.completion_receipt_id));
  return `⟨${ep}, [${live}], some ⟨${Number(h.target_epoch.slice(1))}, [${folds}], [${parseIds(h.covered_tokens)}], [${parseIds(h.prior_delivered_tokens)}], ${h.delivered === true}⟩⟩`;
};
function runSchedule(steps) {
  let st = {session_id: "session", cwd: "/repo", context_epoch: "e0"};
  const leanSteps = [], delivered = [];
  for (const op of steps) {
    const prev = leanState(st);
    let batch = [], lstep;
    if (op.add) {
      lstep = `.addFold ${op.add}`;
      st = updateNativeContextLifecycle({
        state: st, event: {session_id: st.session_id, cwd: st.cwd, hook_event_name: "PostToolUse"},
        semantic_unit_fold: {operator: "FoldToReceipt", todo_id: `k${op.add}`, turn_instance_id: "t", completion_receipt_id: String(op.add), context_epoch: st.context_epoch, replacement_text: `r${op.add}`},
      });
    } else if (op === "preCompact") {
      lstep = ".preCompact";
      st = updateNativeContextLifecycle({state: st, event: {session_id: st.session_id, cwd: st.cwd, hook_event_name: "PreCompact"}, new_epoch: st.context_epoch});
    } else if (op === "ack") {
      lstep = ".ack";
      const p = st.compaction_fold_handoff;
      if (p && p.delivered !== true) { batch = p.folds.map(f => Number(f.completion_receipt_id)); p.delivered = true; }
      delivered.push(...batch);
    } else if (op.rotate) {
      lstep = `.rotate ${op.rotate}`;
      st = updateNativeContextLifecycle({state: {...st, candidate: {}}, event: {session_id: st.session_id, cwd: st.cwd, hook_event_name: "PreCompact"}, new_epoch: `e${op.rotate}`});
    } else if (op.clear) {
      lstep = ".clearSession";
      const ev = op.clear === "foreign"
        ? {session_id: st.session_id, cwd: "/foreign", hook_event_name: "SessionStart", source: "compact"}
        : {session_id: st.session_id, cwd: st.cwd, hook_event_name: "SessionStart", source: op.clear};
      st = updateNativeContextLifecycle({state: {...st, candidate: {}}, event: ev, new_epoch: `e${Number(st.context_epoch.slice(1)) + 1}`});
    }
    leanSteps.push(lstep);
    checks.push(`example : step ${prev} (${lstep}) = (${leanState(st)}, [${batch}]) := by decide`);
  }
  checks.push(`example : run [${leanSteps}] ⟨0, [], none⟩ = (${leanState(st)}, [${delivered}]) := by decide`);
  return {st, delivered};
}

// 1. 6-fold cap eviction & non-resurrection across same-epoch compactions and rotation.
const capPre = runSchedule([{add: 1}, {add: 2}, {add: 3}, {add: 4}, {add: 5}, {add: 6}, "preCompact"]);
assert.equal(capPre.st.compaction_fold_handoff.folds.length, 4);
assert.equal(capPre.st.compaction_fold_handoff.covered_tokens.length, 6);
assert.deepEqual(capPre.st.compaction_fold_handoff.folds.map(f => f.completion_receipt_id), ["3", "4", "5", "6"]);
const capFull = runSchedule([{add: 1}, {add: 2}, {add: 3}, {add: 4}, {add: 5}, {add: 6}, "preCompact", "ack", "ack", {add: 7}, "preCompact", "ack", {rotate: 1}]);
assert.deepEqual(capFull.delivered, [3, 4, 5, 6, 7]);
assert.equal(capFull.st.compaction_fold_handoff, undefined);

// 2. Multi-epoch chain e0 -> e1 -> e2 (plus pending recoverDelivery rotation).
const chain = runSchedule([{add: 1}, {add: 2}, {rotate: 1}, "ack", {add: 3}, {add: 4}, {add: 5}, {add: 6}, {add: 7}, {rotate: 2}, "ack", {rotate: 3}]);
assert.deepEqual(chain.delivered, [1, 2, 4, 5, 6, 7]);
assert.equal(chain.st.compaction_fold_handoff, undefined);
assert.deepEqual(runSchedule([{add: 1}, {add: 2}, "preCompact", {add: 3}, {rotate: 1}, "ack"]).delivered, [1, 2, 3]);

// 3. Session clear / startup / foreign cwd isolation.
for (const kind of ["clear", "startup", "foreign"]) {
  const cleared = runSchedule([{add: 1}, {add: 2}, "preCompact", {add: 3}, {clear: kind}, "ack", "preCompact", {rotate: 2}, "ack"]);
  assert.deepEqual(cleared.delivered, []);
  assert.equal(cleared.st.compaction_fold_handoff, undefined);
}
assert.deepEqual(updateNativeContextLifecycle({state: capPre.st, event: {session_id: "session", cwd: "/foreign", hook_event_name: "PreCompact"}, new_epoch: "e9"}), capPre.st);

verify(checks);
const negatives = [
  "trace false [true] = [true,true]", "trace false [false] = [false,false]",
  "(run [.addFold 1, .addFold 2, .addFold 3, .addFold 4, .addFold 5, .addFold 6, .preCompact, .ack, .addFold 7, .preCompact, .ack] ⟨0, [], none⟩).2 = [3, 4, 5, 6, 1, 7]",
  "(run [.addFold 1, .addFold 2, .addFold 3, .addFold 4, .addFold 5, .preCompact, .ack] ⟨0, [], none⟩).2 = [1, 2, 3, 4, 5]",
  "(run [.addFold 1, .preCompact, .clearSession, .ack] ⟨0, [], none⟩).2 = [1]",
];
for (const wrong of negatives) {
  assert.throws(() => verify([`example : ${wrong} := by decide`]), e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${checks.length} rotation observations and rejected ${negatives.length} negative controls.`);
