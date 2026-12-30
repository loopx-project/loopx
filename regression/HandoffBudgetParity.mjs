import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {updateNativeContextLifecycle} from "../loopx/control_plane/quota/native_context_lifecycle.ts";

// Synthetic bodies have no blank lines. Observe the wire text independently
// from the structured hook metadata, with lengths in JS UTF-16 code units.
const model = readFileSync(new URL("./HandoffBudget.lean", import.meta.url), "utf8");
const cases = [];
const rows = pairs => JSON.stringify(pairs).replaceAll(/\[(\d+),(\d+)\]/g, "($1,$2)");
const event = {session_id: "s", cwd: "/repo", hook_event_name: "PreCompact"};
for (const rotate of [false, true]) {
  for (const count of [1, 2, 3, 4, 6]) {
    for (const size of [8, 990, 1004, 1350, 1800, 2100]) {
      const semantic_unit_folds = {};
      for (let i = 0; i < count; ++i) {
        const padded = size === 2100 && i === count - 4;
        const facts = padded ? Array.from({length: 4}, (_, j) => j + "a".repeat(229)) : [];
        semantic_unit_folds[i] = {
          operator: "FoldToReceipt", todo_id: String(i), preserved_open_obligations: facts,
          replacement_text: `R${i}|` + (padded ? " ".repeat(size) + JSON.stringify(facts) : "🌱".repeat(size / 2)),
        };
      }
      const state = {...event, semantic_unit_folds, context_epoch: "a", candidate: rotate ? {} : null};
      const result = updateNativeContextLifecycle({event, state, new_epoch: "b"});
      const {additional_context, folds} = result.compaction_fold_handoff;
      const [title, ...parts] = additional_context.split("\n\n");
      const input = folds.map(f => [Number(f.todo_id), f.replacement_text.length]);
      const observed = parts.map(text => [Number(/^R(\d+)\|/.exec(text)[1]), text.length]);
      const room = 4096 - title.length - 2 * folds.length;
      const fits = input.reduce((n, [, len]) => n + len, 0) <= room;
      assert.equal(folds.length, Math.min(count, 4));
      assert.ok(title.length <= 600 && additional_context.length <= 4096);
      for (const [i, row] of folds.entries()) {
        if (fits || row.replacement_text.length <= Math.floor(room / folds.length)) {
          assert.ok(parts[i] === row.replacement_text, `fit row changed at count=${count}, size=${size}, row=${i}`);
        }
      }
      cases.push(`example : accepts ${room} ${rows(input)} ${rows(observed)} = true := by decide`);
    }
  }
}
function check(examples) {
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: model + "\nopen HandoffBudget\n" + examples.join("\n"), encoding: "utf8", timeout: 60000,
  });
}
check(cases);
for (const bad of [
  "10 [(0,8),(1,8)] [(0,1)]",
  "10 [(0,8),(1,8)] [(0,6),(1,4)]",
  "10 [(0,8),(1,8)] [(1,5),(0,5)]",
  "4016 [(0,989),(1,1800),(2,1800),(3,1800)] [(0,71),(1,1004),(2,1004),(3,1004)]",
]) {
  assert.throws(() => check([`example : accepts ${bad} = true := by decide`]),
    e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${cases.length} handoffs and rejected four negative controls.`);
