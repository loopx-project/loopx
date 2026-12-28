import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {successorPathReturnsTo} from "../loopx/control_plane/coordination/todo_successor_derivation.ts";

const model = readFileSync(new URL("./ReplanParity.lean", import.meta.url), "utf8");
const checks = [];
const subset = mask => [0, 1, 2].filter(v => mask & (1 << v));
let indirect = 0;
// All prior edges from two other nodes, including loops, and all proposed links.
for (let mask = 0; mask < 64; mask++) {
  const graph = [[], subset(mask), subset(mask >> 3)];
  const rows = new Map(graph.map((edges, v) => [String(v), {successor_todo_ids: edges.map(String)}]));
  for (let choice = 0; choice < 8; choice++) {
    const links = subset(choice);
    const blocked = successorPathReturnsTo("0", links.map(String), rows);
    if (blocked && !links.includes(0)) indirect++;
    checks.push(`example : List.any ${JSON.stringify(links)} (reaches ${JSON.stringify(graph)} 0 3) = ${blocked} := by decide`);
  }
}
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open ReplanParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
const chain = new Map();
for (let i = 1; i <= 10000; i++) chain.set(String(i), {superseded_by: String(i + 1)});
assert.equal(successorPathReturnsTo("0", ["1"], chain), false);
chain.set("10001", {successor_todo_ids: ["1", "0"]});
assert.equal(successorPathReturnsTo("0", ["1"], chain), true);
console.log(`${checks.length} successor decisions matched Lean, ${indirect} indirect returns missed by self-only checks`);
