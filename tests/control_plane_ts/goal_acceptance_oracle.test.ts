import assert from "node:assert/strict";
import test from "node:test";
import {normalizeGoalAcceptanceDocument, normalizeAcceptanceResults} from "../../loopx/control_plane/goals/acceptance_contract.ts";
import {acceptanceOracleBasis, conflictingOracleVersions, validateOracleResults, observeAcceptanceOracles} from "../../loopx/control_plane/goals/acceptance_oracle.ts";
const document = () => normalizeGoalAcceptanceDocument({scope: {kind: "selected_work", todo_ids: ["todo_work"]}, objective: "Compare exact output with its expected input", non_goals: [], bindings: [{todo_id: "todo_work", criterion_ids: ["check"]}], criteria: [{id: "check", description: "Owner supplied checker", validation_argv: ["python3", "check.py"], validation_timeout_seconds: 5, validation_files: [{path: "check.py", sha256: "a".repeat(64)}], oracle: {kind: "owner_pinned_oracle", source_id: "owner-checker", input_refs: ["input.txt"], output_refs: ["output.txt"]}}]});
test("oracle requires a pinned invoked source and distinct explicit artifact roles", () => {
  for (const change of [
    {validation_files: []}, {validation_argv: ["python3", "-c", "pass"]},
    {validation_argv: ["check.py"]},
    {validation_argv: ["/usr/bin/true", "check.py"]},
    {validation_argv: ["/usr/bin/cat", "check.py"]},
    {validation_argv: ["not-python3", "check.py"]},
    {validation_argv: ["tools/python3", "check.py"]},
    {validation_argv: ["python3", "--", "check.py"]},
    {validation_argv: ["python3", "-c", "pass"], validation_files: [{path: "-c", sha256: "a".repeat(64)}]},
    {oracle: {kind: "owner_pinned_oracle", source_id: "owner-checker", input_refs: ["output.txt"], output_refs: ["output.txt"]}},
    {oracle: {kind: "owner_pinned_oracle", source_id: "owner-checker", input_refs: [], output_refs: ["../output.txt"]}},
  ]) {
    const doc = document();
    assert.throws(() => normalizeGoalAcceptanceDocument({...doc, criteria: [{...doc.criteria[0], ...change}]}));
  }
});
test("oracle admits explicit Python script forms and pinned direct executables", () => {
  const doc = document(), criterion = doc.criteria[0];
  for (const executable of ["python", "python3", "/opt/runtime/bin/python3.13", "C:\\Python313\\python.exe"]) {
    assert.doesNotThrow(() => normalizeGoalAcceptanceDocument({...doc, criteria: [{...criterion, validation_argv: [executable, "check.py", "--script-argument"]}]}));
  }
  assert.doesNotThrow(() => normalizeGoalAcceptanceDocument({...doc, criteria: [{...criterion,
    validation_argv: ["checks/verify"], validation_files: [{path: "checks/verify", sha256: "a".repeat(64)}]}]}));
});
test("LoopX runtime Python accepts only an immediate pinned .py script", () => {
  const doc = document(), criterion = doc.criteria[0];
  const configure = (validation_argv: string[]) =>
    normalizeGoalAcceptanceDocument({...doc, criteria: [{...criterion, validation_argv}]});
  assert.deepEqual(configure(["loopx:python", "check.py"]).criteria[0].validation_argv, ["loopx:python", "check.py"]);
  for (const invalid of [["loopx:python", "unpinned.py"], ["loopx:python", "-c", "pass"],
    ["loopx:python", "check.py", "--script-argument"]]) {
    assert.throws(() => configure(invalid), /oracle requires a pinned relative executable/);
  }
});
test("ordinary criteria keep their command and canonical shape outside oracle invocation rules", () => {
  const doc = document(), {oracle: _oracle, ...criterion} = doc.criteria[0];
  const ordinary = {...doc, criteria: [{...criterion, validation_argv: ["/usr/bin/true", "check.py"]}]};
  assert.deepEqual(normalizeGoalAcceptanceDocument(ordinary), ordinary);
});
test("success cannot be supplied without the exact configured oracle and checked refs", () => {
  const criterion = document().criteria[0];
  const evidence = {source_id: "owner-checker", source_digest: acceptanceOracleBasis(criterion), checked_at: "2026-01-01T00:00:00Z",
    input_versions: [{ref: "input.txt", sha256: "b".repeat(64)}], output_versions: [{ref: "output.txt", sha256: "c".repeat(64)}]};
  const result = {criterion_id: "check", passed: true, exit_code: 0};
  assert.throws(() => validateOracleResults([criterion], [result]));
  for (const patch of [{source_id: "self-asserted-worker"}, {source_digest: "d".repeat(64)}, {output_versions: []}]) {
    assert.throws(() => validateOracleResults([criterion], [{...result, oracle_evidence: {...evidence, ...patch}}]));
  }
  const results = normalizeAcceptanceResults([{...result, oracle_evidence: evidence}]);
  assert.doesNotThrow(() => validateOracleResults([criterion], results));
  assert.throws(() => validateOracleResults([{...criterion, oracle: undefined}], results));
  const contract = {enabled: true, criteria: [{id: "check", oracle: {state: "recorded"}}], verification: {results}};
  assert.equal((observeAcceptanceOracles({contract, observations: []}).criteria as any[])[0].oracle.state, "unavailable");
  for (const facts of [
    {source_current: false, ...evidence},
    {source_current: true, ...evidence, output_versions: [{ref: "output.txt", sha256: "d".repeat(64)}]},
  ]) assert.equal((observeAcceptanceOracles({contract, observations: [{criterion_id: "check", available: true, ...facts}]}).criteria as any[])[0].oracle.state, "stale");
  assert.equal((observeAcceptanceOracles({contract, observations: [{criterion_id: "check", available: true, source_current: true, ...evidence}]}).criteria as any[])[0].oracle.state, "current");
});

test("a shared file keeps one version even when one check consumes another's output", () => {
  const file = {ref: "data/profile", sha256: "a".repeat(64)};
  const other = {...file, sha256: "b".repeat(64)};
  const evidence = (input_versions: typeof file[], output_versions: typeof file[]) =>
    ({oracle_evidence: {input_versions, output_versions}});
  const producer = evidence([], [file]);
  const consumer = evidence([other], [{...other, ref: "result"}]);
  assert.equal(conflictingOracleVersions([producer, consumer]), true);
  assert.equal(conflictingOracleVersions([consumer, producer]), true);
  assert.equal(conflictingOracleVersions([consumer, evidence([file], [])]), true);
  assert.equal(conflictingOracleVersions([producer, {}, evidence([file], [{...other, ref: "result"}])]), false);
});
