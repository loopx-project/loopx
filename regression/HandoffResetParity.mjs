import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {updateNativeContextLifecycle} from "../loopx/control_plane/quota/native_context_lifecycle.ts";

const binding = {session_id: "session", cwd: "workspace"};
const staged = updateNativeContextLifecycle({
  state: {...binding, context_epoch: "source", candidate: {}, semantic_unit_folds: {
    a: {operator: "FoldToReceipt", todo_id: "a", replacement_text: "Review still owed"},
  }},
  event: {...binding, hook_event_name: "PreCompact"}, new_epoch: "current",
});
const page = staged.compaction_fold_handoff;
assert.equal(page.delivered, false);
const checks = [];
for (const kind of ["failed", "interrupt", "compact", "clear", "startup", "workspace", "session"]) {
  for (const status of ["absent", "staged", "delivered", "retired", "unknownSchema", "conflict"]) {
    let state = structuredClone(staged);
    const handoff = state.compaction_fold_handoff;
    if (status === "absent") delete state.compaction_fold_handoff;
    if (status === "delivered") handoff.delivered = true;
    if (status === "retired") handoff.target_epoch = "retired";
    if (status === "unknownSchema") handoff.schema_version = "unknown";
    if (status === "conflict") handoff.prior_delivered_tokens = [...handoff.covered_tokens];
    const event = {...binding, hook_event_name: "SessionStart", source: "compact"};
    if (kind === "failed") event.hook_event_name = "PostToolUse";
    if (kind === "interrupt") event.hook_event_name = "Interrupt";
    if (kind === "clear" || kind === "startup") event.source = kind;
    if (kind === "workspace") event.cwd = "other";
    if (kind === "session") event.session_id = "other";
    const preserve = ["failed", "interrupt", "compact"].includes(kind);
    const live = status === "staged" || status === "conflict";
    for (let i = 0; i < 3; i++) {
      const next = updateNativeContextLifecycle({
        state: {...state, pending: {}, candidate: {}, consumed_pointers: {"/old": "digest"},
          recovery: {target: {context_epoch: state.context_epoch}}},
        event, new_epoch: `next-${i}`, pages_verified: true,
        pages: [{schema_version: "context_capture_page_v1", ok: false}],
      });
      assert.equal(next.context_epoch, `next-${i}`);
      for (const key of ["pending", "consumed_pointers", "candidate"]) assert.equal(next[key], undefined);
      const carried = next.compaction_fold_handoff;
      if (carried) assert.deepEqual(carried, {...page, target_epoch: next.context_epoch});
      const target = live && (i === 0 || (preserve && status !== "conflict")) ? `(some ${i})` : "none";
      checks.push(`example : waiting (reset ⟨${i}, ${target}, true, ${status === "conflict"}⟩ ${preserve}) = ${!!carried} := by decide`);
      state = next;
    }
  }
}
// Build pending rows through the reducer, then overlap source history with
// the page. Revision 4 deliberately reuses revision 2's replay key.
function journal(ids) {
  return Object.fromEntries(ids.map(id => [`key-${id === 4 ? 2 : id}`, {
    operator: "FoldToReceipt", todo_id: "todo", turn_instance_id: "t",
    completion_receipt_id: String(id), replacement_text: `[due-${id}]`,
  }]));
}
const prepare = ids => updateNativeContextLifecycle({
  state: {...binding, context_epoch: "source", candidate: {}, semantic_unit_folds: journal(ids)},
  event: {...binding, hook_event_name: "PreCompact"}, new_epoch: "current",
});
for (const ids of [[1, 2], [1, 2, 3, 5, 6]]) {
  const initial = prepare(ids);
  const initialPage = initial.compaction_fold_handoff;
  for (const mask of [0, 1, 2, 3, 31]) {
    const prior = ids.filter((_, i) => mask & (1 << i));
    for (const live of [[], [1, 2], [1, 4], [4, 7, 8]]) {
      for (const name of ["Interrupt", "PreCompact"]) {
        const state = structuredClone(initial);
        state.pending = {};
        state.semantic_unit_folds = journal(live);
        state.compaction_fold_handoff.prior_delivered_tokens =
          initialPage.covered_tokens.filter((_, i) => mask & (1 << i));
        const next = updateNativeContextLifecycle({state, event: {...binding, hook_event_name: name}, new_epoch: "next"});
        const result = next.compaction_fold_handoff;
        const shown = result?.folds.map(row => Number(row.completion_receipt_id)) ?? [];
        const text = [...(result?.additional_context ?? "").matchAll(/\[due-(\d+)\]/g)].map(m => Number(m[1]));
        assert.deepEqual(text, shown);
        assert.equal(next.semantic_unit_folds, undefined);
        checks.push(`example : present (reconcile [${ids.slice(-4)}] [${live}] [${prior}] [${ids}]) = [${shown}] := by decide`);
      }
    }
  }
}
// Observe the actual hook text after each reset. A prefix is not a fact.
for (const field of ["open_obligations", "failure_facts"]) {
  for (const [count, size] of [[1, 300], [17, 12], [32, 160]]) {
    const facts = Array.from({length: count}, (_, i) => i + "x".repeat(size) + "-end");
    const rows = journal([1]);
    const row = rows["key-1"];
    row["preserved_" + field] = facts;
    row.replacement_text = "r".repeat(1800) + "\n" + field + ": " + JSON.stringify(facts);
    let state = updateNativeContextLifecycle({
      state: {...binding, context_epoch: "a", candidate: {}, semantic_unit_folds: rows},
      event: {...binding, hook_event_name: "PreCompact"}, new_epoch: "b",
    });
    for (const id of [5, 6, 7]) {
      const live = journal([id]);
      live["key-" + id].replacement_text = "n".repeat(1800);
      state = updateNativeContextLifecycle({
        state: {...state, pending: {}, semantic_unit_folds: live},
        event: {...binding, hook_event_name: "Interrupt"}, new_epoch: "next-" + id,
      });
      const text = state.compaction_fold_handoff.additional_context;
      assert.ok(text.length <= 4096);
      const lines = text.split("\n").filter(s => s.startsWith(field + ": "));
      // A clipped source prefix must be marked before the complete suffix.
      const value = lines.pop().slice(field.length + 2);
      assert.ok(lines.every(s => s.endsWith("...[truncated]")));
      const notice = /^\[(\d+) omitted; consult canonical state\]$/.exec(value);
      const observed = notice ? `.omitted ${notice[1]}`
        : `.whole [${JSON.parse(value).map(s => facts.indexOf(s) + 1)}]`;
      checks.push(`example : faithful [${facts.map((_, i) => i + 1)}] (${observed}) := by unfold faithful; decide`);
    }
  }
}
const spec = readFileSync(new URL("./HandoffReset.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: spec + "\nopen HandoffReset\n" + checks.join("\n"), encoding: "utf8", timeout: 60000,
});
console.log(`Lean checked ${checks.length} native reset observations.`);
