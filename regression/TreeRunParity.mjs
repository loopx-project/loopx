import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {matchesTreeRunPlan} from "../loopx/control_plane/goals/acceptance_authority.ts";

const model = readFileSync(new URL("./TreeRunParity.lean", import.meta.url), "utf8");
const checks = [];
const states = [];
for (const cold of [true, false]) {
  for (const digest of [0, 1]) {
    for (const revision of cold ? [1] : [1, 2, 3]) {
      for (const [index, life] of [null, "ginst_" + "a".repeat(32), "ginst_" + "b".repeat(32)].entries()) {
        states.push({life, cold, digest, revision, lean: `⟨${index}, ${cold}, ${digest}, ${revision}⟩`});
      }
    }
  }
}
const hash = id => String(id).repeat(64);
for (const current of states) {
  const tree = {digest: hash(current.digest), revision: current.revision};
  for (const plan of states) {
    const doc = {
      expected_goal_instance_id: plan.life,
      auto_bootstrap: plan.cold, expected_tree_digest: hash(plan.digest), expected_tree_revision: plan.revision,
    };
    const accepted = matchesTreeRunPlan(doc, tree, current.cold, current.life);
    checks.push(`example : admit ${plan.lean} ${current.lean} = ${accepted} := by decide`);
    for (const key of Object.keys(doc)) {
      const partial = {...doc};
      delete partial[key];
      assert.equal(matchesTreeRunPlan(partial, tree, current.cold, current.life), false);
    }
  }
}
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open TreeRunParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
console.log(`Lean checked ${checks.length} tree admission pairs`);
