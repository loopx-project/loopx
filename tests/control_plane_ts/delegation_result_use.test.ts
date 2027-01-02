import test from "node:test";
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtempSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {recordDelegationAdoption} from "../../loopx/control_plane/collaboration/delegation.ts";
import {qualifyDelegationResultUse} from "../../loopx/control_plane/collaboration/delegation_result_use.ts";

const hash = "a".repeat(64);
const input = (operation_id: string) => ({operation_id, ref: "output.json", sha256: hash,
  input_ref: "source.json", input_available: true});
const node = (operation_id: string, inputs: ReturnType<typeof input>[] = []) => ({operation_id,
  accepted: true, artifacts: [{ref: "output.json", sha256: hash}], inputs});

test("a consumer cannot reuse accepted output with unavailable declared ancestry", () => {
  const nodes = [node("source"), node("middle", [{...input("source"), input_available: false}]),
    node("consumer", [input("middle")])];
  const result = qualifyDelegationResultUse({roots: [input("consumer")], nodes});
  assert.equal(result.state, "unavailable");
  assert.equal(result.reason, "input_unavailable");
  assert.equal(result.blocking_operation_id, "middle");
  assert.equal(result.blocking_input_ref, "source.json");
  const receiver = qualifyDelegationResultUse({roots: [{...input("source"), input_available: false}], nodes: []});
  assert.equal(receiver.blocking_operation_id, undefined, "A receiver input failure must not blame the source execution");
  assert.equal(receiver.blocking_input_ref, "source.json");
  assert.deepEqual(result.path, ["consumer", "middle"]);
  assert.equal(qualifyDelegationResultUse({roots: [input("consumer")], nodes: nodes.map(row =>
    row.operation_id === "middle" ? node("middle", [input("source")]) : row)}).state, "current");
});

test("missing source, wrong version and cycles are unavailable; siblings cannot hide them", () => {
  assert.equal(qualifyDelegationResultUse({roots: [input("missing")], nodes: []}).reason, "source_unavailable");
  assert.equal(qualifyDelegationResultUse({roots: [{...input("source"), sha256: "b".repeat(64)}],
    nodes: [node("source")]}).reason, "source_version_changed");
  assert.equal(qualifyDelegationResultUse({roots: [input("a")],
    nodes: [node("a", [input("b")]), node("b", [input("a")])]}).reason, "dependency_cycle");
  assert.equal(qualifyDelegationResultUse({roots: [input("source"), input("missing")],
    nodes: [node("source")]}).state, "unavailable");
});

test("incomplete collection is never acceptance, and a diamond verifies each source once", () => {
  assert.equal(qualifyDelegationResultUse({roots: [input("source")], nodes: [],
    truncated: true}).reason, "verification_budget_exhausted");
  const result = qualifyDelegationResultUse({roots: [input("left"), input("right")],
    nodes: [node("source"), node("left", [input("source")]), node("right", [input("source")])]});
  assert.equal(result.state, "current");
  assert.equal(result.checked_operation_count, 3);
  assert.throws(() => qualifyDelegationResultUse({roots: [input("source")],
    nodes: [node("source"), node("source")]}), /duplicate/);
});

// The first source reaches the same ancestor directly and through a chain.
function sharedAncestry(levels: number, shortcutFirst: boolean, shortcutTo = levels - 1) {
  const ids = Array.from({length: levels}, (_, i) => `op-${i + 1}`);
  const nodes = ids.map((id, i) => node(id, i + 1 < levels ? [input(ids[i + 1])] : []));
  const shortcut = {...input(ids[shortcutTo - 1]), input_ref: "shortcut.json"};
  if (shortcutFirst) nodes[0].inputs.unshift(shortcut);
  else nodes[0].inputs.push(shortcut);
  return {roots: [input(ids[0])], nodes, truncated: false};
}

test("all delegation paths must fit the depth budget regardless of shared source order", () => {
  const cases = [16, 17].flatMap(levels => [3, levels - 1].flatMap(shortcutTo =>
    [false, true].map(shortcutFirst => {
      const graph = sharedAncestry(levels, shortcutFirst, shortcutTo);
      const short = 1 + (levels - shortcutTo + 1);
      const paths = shortcutFirst ? [short, levels] : [levels, short];
      return {levels, paths, graph, result: qualifyDelegationResultUse(graph)};
    })));
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = readFileSync(new URL("../../regression/DelegationRevision.lean", import.meta.url), "utf8");
    const checks = cases.map(({paths, result}) =>
      `example : withinDepth 16 [${paths}] = ${result.state === "current"} := by decide`);
    execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: [model, "open DelegationRevision", ...checks].join("\n"),
      timeout: 60000, stdio: ["pipe", "inherit", "inherit"],
    });
  }
  for (const {levels, paths, graph, result} of cases) {
    if (levels === 16) {
      assert.deepEqual(result, {state: "current", checked_operation_count: 16});
    } else {
      assert.equal(result.state, "unavailable", `path lengths ${paths}`);
      assert.equal(result.reason, "verification_budget_exhausted");
      assert.equal(result.blocking_operation_id, "op-17");
      assert.deepEqual(result.path, graph.nodes.map(row => row.operation_id));
    }
  }
});

test("rechecking a historical adoption preserves the receipt but requires bounded ancestry", t => {
  // Synthetic host observations. Reopen the accepted consumer and the source's
  // saved receipt independently, as a requester would after a reconnect.
  const root = mkdtempSync(join(tmpdir(), "delegation-depth-"));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  for (const levels of [16, 17]) {
    const graph = sharedAncestry(levels, true);
    const consumer = {operation_id: "consumer", request_id: "request", agent_id: "reviewer",
      todo_id: "task", status: "accepted", artifacts: [{ref: "review.json", sha256: "b".repeat(64)}]};
    const source = {operation_id: "op-1", status: "accepted", artifacts: graph.nodes[0].artifacts};
    const receipt = {consumer_operation_id: "consumer", consumer_request_id: "request",
      consumer_agent_id: "reviewer", consumer_todo_id: "task",
      source_artifacts: source.artifacts, consumer_artifacts: consumer.artifacts};
    const consumerFile = join(root, `consumer-${levels}.json`);
    const sourceFile = join(root, `source-${levels}.json`);
    writeFileSync(consumerFile, JSON.stringify({consumer, graph}));
    writeFileSync(sourceFile, JSON.stringify({...source, adoptions: [receipt]}));
    const saved = JSON.parse(readFileSync(consumerFile, "utf8"));
    const decision = qualifyDelegationResultUse(saved.graph);
    const [edge] = saved.graph.roots;
    const recheck = () => recordDelegationAdoption({
      source: JSON.parse(readFileSync(sourceFile, "utf8")), consumer: saved.consumer,
      inputs: [{ref: edge.input_ref, sha256: edge.sha256,
        delegation: {operation_id: edge.operation_id, ref: edge.ref, relation: "uses"}}],
      inputs_current: decision.state === "current",
    });
    if (levels === 16) assert.deepEqual(recheck(), receipt);
    else assert.throws(recheck, /exact current uses input/);
    assert.deepEqual(JSON.parse(readFileSync(consumerFile, "utf8")), {consumer, graph});
    assert.deepEqual(JSON.parse(readFileSync(sourceFile, "utf8")), {...source, adoptions: [receipt]});
  }
});

test("collection deadline and depth cannot become current; existing long IDs remain valid", () => {
  const id = "a".repeat(160);
  assert.equal(qualifyDelegationResultUse({roots: [input(id)], nodes: [node(id)]}).state, "current");
  assert.equal(qualifyDelegationResultUse({roots: [input("a")], nodes: [node("a")],
    truncated: true}).reason, "verification_budget_exhausted");
  const nodes = Array.from({length: 17}, (_, i) => node(`op-${i}`, i < 16 ? [input(`op-${i + 1}`)] : []));
  assert.equal(qualifyDelegationResultUse({roots: [input("op-0")], nodes}).reason, "verification_budget_exhausted");
});
