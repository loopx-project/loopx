import assert from "node:assert/strict";
import test from "node:test";
import { createHash } from "node:crypto";
import { taskCheckedOutputs } from "../../loopx/control_plane/collaboration/checked_output.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { planReceiverActions, planCollaborationResult, collaborationResultDeliveryReady, collaborationResultText, resultAttachmentRefs, returnMessageId } from "../../loopx/control_plane/collaboration/result_publication.ts";

const request = { request_id: "a".repeat(64), goal_id: "delivery", agent_id: "worker", source_id: "chat:original" };
const initial = { ...request, phase: "conclusion", text: "Waiting for review.", decision: "adopt" };
function observation(key: string, receipt: JsonObject): JsonObject {
  const { text, ...value } = receipt;
  return { key, value, text_chars: Array.from(String(text)).length, text_sha256: createHash("sha256").update(String(text)).digest("hex") };
}
const input = { request, phase: "conclusion", text: "Review finished.", decision: "adopt", update_id: "review-finished", results: [observation("conclusion", initial)] };

test("a managed task can append only to the partial result it actually read", () => {
  const remaining_work = {summary: "Compare the other input.", resume_when: "The second file is ready."};
  const scope = {request_id: request.request_id, inbox_state: "awaiting_conclusion", recorded_decision: "adopt"};
  const proposal = {request_id: request.request_id, phase: "conclusion", reply_text: input.text};
  const actions = (row: JsonObject, overrides: JsonObject) => (planReceiverActions({
    delivered: [row], actions: [{...proposal, ...overrides}],
  }).actions as JsonObject[])[0];
  assert.deepEqual(actions(scope, {remaining_work}), {...proposal, remaining_work});
  const partial = {...scope, latest_result_key: "conclusion", remaining_work};
  const action = actions(partial, {});
  assert.equal(action.expected_previous_result_key, "conclusion");
  for (const change of [
    {update_id: "forged"}, {expected_previous_result_key: "conclusion"}, {remaining_work: {}},
    {remaining_work: {...remaining_work, resume_when: "x".repeat(601)}}, {remaining_work, phase: "decision"},
  ]) assert.throws(() => actions(partial, change));
  assert.throws(() => actions({...scope, recorded_decision: "defer"}, {remaining_work}));
  const first = {...initial, remaining_work};
  const supplied = {...input, results: [observation("conclusion", first)], update_id: null,
    expected_previous_result_key: action.expected_previous_result_key};
  const subsequent = planCollaborationResult(supplied);
  assert.equal(subsequent.result_key, "conclusion-00000001");
  const second = subsequent.value as JsonObject;
  assert.equal(second.previous_result_key, "conclusion");
  assert.equal(planCollaborationResult({...supplied, text: first.text, remaining_work}).replay, true);
  assert.throws(() => planCollaborationResult({...supplied, update_id: "forged"}));
  assert.throws(() => planCollaborationResult({...supplied, results: input.results}));
  assert.throws(() => planCollaborationResult({...supplied, results: [
    ...supplied.results, observation(String(subsequent.result_key), second),
  ]}));
});

test("new results use reader paragraphs while immutable legacy returns keep their original format", () => {
  const text = "本地测试更快，正式结果却更差。费用未知，不能据此宣称改进。\n\n" + "完整证据与反例。\n".repeat(700);
  const remaining_work = {summary: "仍需核验实际采用的版本。", resume_when: "取得原始验收证据后继续；不重复付费评测。"};
  const source = {...input, text, remaining_work, update_id: null, results: []};
  const plan = planCollaborationResult(source);
  const value = plan.value as JsonObject;
  assert.equal(value.return_format_version, 2);
  assert.equal(value.text, text.trim());
  assert.deepEqual(value.remaining_work, remaining_work);
  assert.equal(collaborationResultText(value), `${text.trim()}\n\n${remaining_work.summary}\n\n${remaining_work.resume_when}`);
  const replay = planCollaborationResult({...source, results: [observation("conclusion", value)]});
  assert.deepEqual(replay.value, value);
  const legacy = {...value};
  delete legacy.return_format_version;
  const original = collaborationResultText(legacy);
  assert.equal(original, `${text.trim()}\n\n仍需完成 / Remaining work: ${remaining_work.summary}\n继续条件 / Continue when: ${remaining_work.resume_when}`);
  assert.deepEqual(planCollaborationResult({...source, results: [observation("conclusion", legacy)]}).value, legacy);
  assert.equal(collaborationResultText(legacy), original);
  assert.throws(() => planCollaborationResult({...source,
    results: [observation("conclusion", {...value, return_format_version: 999})]}), /return format/);
});

test("provider identity follows the immutable result key and preserves unkeyed publications", () => {
  const source = {...input, update_id: null, results: []};
  const first = planCollaborationResult(source).value as JsonObject;
  assert.equal(first.provider_delivery_id, returnMessageId(request.request_id, "conclusion"));
  const historical = {...first};
  delete historical.provider_delivery_id;
  const original = observation("conclusion", historical);
  assert.deepEqual(planCollaborationResult({...source, results: [original]}).value, historical);
  const later = planCollaborationResult({...input, results: [original]});
  const update = later.value as JsonObject;
  assert.equal(update.provider_delivery_id, returnMessageId(request.request_id, String(later.result_key)));
  assert.notEqual(update.provider_delivery_id, first.provider_delivery_id);
  assert.throws(() => planCollaborationResult({...source, results: [
    observation("conclusion", {...historical, provider_delivery_id: update.provider_delivery_id}),
  ]}), /provider delivery identity conflict/);
});

for (const symbol of ["证", "😀"]) {
  test(`the selected return format owns the 20000-character budget (${symbol})`, () => {
    const remaining_work = {summary: "实际采用尚未核验。", resume_when: "取得原始证据后继续。"};
    const readerSuffix = `\n\n${remaining_work.summary}\n\n${remaining_work.resume_when}`;
    const text = symbol.repeat(20000 - [...readerSuffix].length);
    const source = {...input, text, remaining_work, update_id: null, results: []};
    const plan = planCollaborationResult(source);
    const value = plan.value as JsonObject;
    assert.equal(collaborationResultText(value), text + readerSuffix);
    assert.equal([...collaborationResultText(value)].length, 20000);
    assert.deepEqual(planCollaborationResult({...source, results: [observation("conclusion", value)]}).value, value);
    assert.throws(() => planCollaborationResult({...source, text: text + symbol}), /result budget/);

    // The immutable old format still pays for its actual labels. Replaying a
    // legacy result must not silently adopt the shorter renderer's allowance.
    const legacySuffix = `\n\n仍需完成 / Remaining work: ${remaining_work.summary}\n继续条件 / Continue when: ${remaining_work.resume_when}`;
    const legacyText = symbol.repeat(20000 - [...legacySuffix].length);
    const legacy = {...initial, text: legacyText, remaining_work};
    const replay = planCollaborationResult({...source, text: legacyText, results: [observation("conclusion", legacy)]});
    assert.equal(collaborationResultText(replay.value as JsonObject), legacyText + legacySuffix);
    assert.equal([...collaborationResultText(replay.value as JsonObject)].length, 20000);
    assert.throws(() => planCollaborationResult({...source,
      results: [observation("conclusion", {...legacy, text})]}), /result budget/);
  });
}

test("legacy original revision is an optional result selector, not request control", () => {
  const legacy = {...request, schema_version: "loopx_manager_context_entry_v1"};
  for (const phase of ["decision", "conclusion"]) {
    const source = {...input, request: legacy, phase, update_id: null, results: []};
    const expected = planCollaborationResult(source);
    const explicit = planCollaborationResult({...source, request_revision: 1});
    assert.deepEqual(explicit, expected);
    const value = explicit.value as JsonObject;
    assert.equal(Object.hasOwn(value, "request_revision"), false);
    assert.equal(Object.hasOwn(value, "request_revision_digest"), false);
    assert.equal(planCollaborationResult({...source, request_revision: 1,
      results: [observation(phase, value)]}).replay, true);
    assert.equal(planCollaborationResult({...source,
      results: [observation(phase, value)]}).replay, true);
  }
});

test("legacy revision selection cannot create corrections or bypass immutable results", () => {
  const source = {...input, request: {...request, schema_version: "loopx_manager_context_entry_v1"},
    request_revision: 1};
  for (const request_revision of [0, 2, -1, 1.5, "1", true, {}]) {
    assert.throws(() => planCollaborationResult({...source, request_revision}), /original result revision 1/);
  }
  assert.equal(planCollaborationResult(source).result_key, "conclusion-00000001");
  assert.throws(() => planCollaborationResult({...source, update_id: null}), /conflicting/);
  assert.throws(() => planCollaborationResult({...source, results: []}), /initial conclusion/);
  assert.throws(() => planCollaborationResult({...source,
    request: {...source.request, request_control: {}}}), /exact-instance/);
});

test("a later result appends without replacing the initial conclusion", () => {
  const plan = planCollaborationResult(input);
  assert.equal(plan.result_key, "conclusion-00000001");
  assert.equal(plan.replay, false);
  const value = plan.value as JsonObject;
  assert.equal(value.previous_result_key, "conclusion");
  assert.equal(value.update_id, "review-finished");
  assert.deepEqual(input.results[0], observation("conclusion", initial));
  const replay = planCollaborationResult({ ...input, results: [...input.results, observation(String(plan.result_key), value)] });
  assert.equal(replay.result_key, plan.result_key);
  assert.equal(replay.replay, true);
  assert.throws(() => planCollaborationResult({ ...input, text: "Different fact", results: [...input.results, observation(String(plan.result_key), value)] }), /conflicting/);
});

test("ordinary publication retains immutable phases and rejects invalid update ancestry", () => {
  assert.throws(() => planCollaborationResult({ ...input, update_id: null }), /conflicting/);
  assert.throws(() => planCollaborationResult({ ...input, results: [] }), /initial conclusion/);
  assert.throws(() => planCollaborationResult({ ...input, phase: "decision" }), /conclusion/);
  assert.throws(() => planCollaborationResult({ ...input, update_id: "../escape" }), /update id/);
  assert.throws(() => planCollaborationResult({ ...input, results: [...input.results, ...input.results] }), /duplicate/);
  const plan = planCollaborationResult(input);
  for (const patch of [{ source_id: "another" }, { previous_result_key: "decision" }]) {
    assert.throws(() => planCollaborationResult({ ...input, results: [...input.results, observation(String(plan.result_key), { ...(plan.value as JsonObject), ...patch })] }), /identity|chain/);
  }
});

test("stored result digests retain the bare lowercase SHA-256 boundary", () => {
  for (const digest of [null, 42, "", "a".repeat(63), "a".repeat(65), "A".repeat(64), "g".repeat(64), `sha256:${"a".repeat(64)}`]) {
    assert.throws(() => planCollaborationResult({ ...input,
      results: [{ ...input.results[0], text_sha256: digest }] }), /identity or content conflict/);
  }
  assert.equal(planCollaborationResult(input).result_key, "conclusion-00000001");
});

test("later delivery waits for verified predecessors, including exact update identity", () => {
  const initialUpdate = { previous_result_key: "conclusion" };
  for (const status of ["queued", "retry_pending", "verification_required", "explicit_unverified", "superseded"]) {
    assert.equal(collaborationResultDeliveryReady({ result: initialUpdate, previous_delivery: { status } }).ready, false);
  }
  assert.equal(collaborationResultDeliveryReady({ result: initialUpdate, previous_delivery: { status: "delivered" } }).ready, true);
  const next = { previous_result_key: "conclusion-00000001" };
  assert.equal(collaborationResultDeliveryReady({ result: next, previous_delivery: { status: "delivered" } }).ready, false);
  assert.equal(collaborationResultDeliveryReady({ result: next, previous_delivery: { status: "delivered", result_key: next.previous_result_key } }).ready, true);
  assert.equal(collaborationResultDeliveryReady({ result: {}, previous_delivery: null }).ready, true);
});

test("explicit result files participate in immutable retry identity", () => {
  const attachment = {ref: "reports/output.pdf", name: "output.pdf", size: 12, sha256: "a".repeat(64)};
  const source = {...input, update_id: null, results: [], attachments: [attachment]};
  const plan = planCollaborationResult(source);
  const replay = {...source, results: [observation("conclusion", plan.value as JsonObject)]};
  assert.equal(planCollaborationResult(replay).replay, true);
  for (const attachments of [[], [{...attachment, sha256: "b".repeat(64)}], [{...attachment, size: 13}]]) {
    assert.throws(() => planCollaborationResult({...replay, attachments}), /conflicting/);
  }
  for (const ref of ["/private/report", "../outside", "link/../outside", "https://example.test/file", "C:\\file"])
    assert.throws(() => resultAttachmentRefs({refs: [ref]}), /relative workspace/);
  assert.throws(() => resultAttachmentRefs({refs: ["report", "report"]}), /duplicate/);
  assert.throws(() => resultAttachmentRefs({refs: ["report"], workspace_current: false}), /instance changed/);
  assert.throws(() => resultAttachmentRefs({refs: ["a", "b", "c", "d", "e"]}), /four/);
  for (const patch of [{size: 0}, {size: 30 * 1024 * 1024 + 1}, {name: "another.pdf"}, {sha256: "A".repeat(64)}]) {
    assert.throws(() => planCollaborationResult({...source, attachments: [{...attachment, ...patch}]}), /attachment/);
  }
});

test("a reported remainder is bounded immutable result scope, not a completion switch", () => {
  const remaining_work = {summary: "Qualify the installed repair", resume_when: "The isolated package is available"};
  const source = {...input, update_id: null, results: [], remaining_work};
  const plan = planCollaborationResult(source);
  const replay = {...source, results: [observation("conclusion", plan.value as JsonObject)]};
  assert.equal(planCollaborationResult(replay).replay, true);
  assert.deepEqual((plan.value as JsonObject).remaining_work, remaining_work);
  for (const change of [null, {...remaining_work, summary: "Everything done"}, {...remaining_work, resume_when: "Now"}]) {
    assert.throws(() => planCollaborationResult({...replay, remaining_work: change}), /conflicting/);
  }
  for (const invalid of [{summary: "Only a summary"}, {...remaining_work, owner: "another-agent"},
    {...remaining_work, summary: " "}, {...remaining_work, resume_when: "😀".repeat(601)},
    {...remaining_work, summary: "\ud800"}]) {
    assert.throws(() => planCollaborationResult({...source, remaining_work: invalid}), /remaining work/);
  }
  assert.throws(() => planCollaborationResult({...source, phase: "decision"}), /conclusion/);
  assert.throws(() => planCollaborationResult({...source, text: "x".repeat(20000)}), /result budget/);
  const final = planCollaborationResult({...input, results: replay.results});
  assert.equal(Object.hasOwn(final.value as JsonObject, "remaining_work"), false);
  assert.deepEqual((replay.results[0].value as JsonObject).remaining_work, remaining_work);
});

test("a managed peer answer needs the supplied result and this work Turn's read token", () => {
  const receipt = {request_id: "d".repeat(64), result_key: "conclusion-00000002", read_token: "e".repeat(64)};
  const disposition = {...receipt, disposition: "accepted"};
  const input = {delivered: [], todo_id: "work", peer_returns: [receipt], actions: [disposition]};
  assert.deepEqual(planReceiverActions(input), {actions: [disposition]});
  for (const change of [
    {todo_id: null}, {peer_returns: []}, {peer_returns: [receipt, receipt]},
    {actions: [disposition, disposition]},
    ...[{request_id: "wrong"}, {disposition: "adopt"}, {read_token: "0".repeat(64)}, {read_token: null},
      {result_key: "conclusion"}, {todo_id: "other"}, {decision: "reject"}, {reply_text: "Do not send"}]
      .map(change => ({actions: [{...disposition, ...change}]})),
  ]) assert.throws(() => planReceiverActions({...input, ...change}));
});

test("current work and explicitly named work share one link plan after settlement", () => {
  const request_id = request.request_id;
  const row = {request_id, inbox_state: "awaiting_conclusion", recorded_decision: "adopt"};
  const current = {link_current_todo: true};
  const named = {related_todo_ids: ["todo_abc"]};
  const plan = (fields: JsonObject, changes: JsonObject = {}) => planReceiverActions({
    actions: [{request_id, ...fields}], delivered: [row], committed: true, ...changes,
  });
  const expected = {actions: [{request_id, ...named}]};
  assert.deepEqual(plan(current, {todo_id: "todo_abc"}), expected);
  assert.deepEqual(plan(named), expected);
  const full = {related_todo_ids: Array.from({length: 16}, (_, i) => "todo_task" + i)};
  assert.deepEqual(plan(full), {actions: [{request_id, ...full}]});
  assert.throws(() => plan(current));
  assert.throws(() => plan({...current, ...named}, {todo_id: "todo_abc"}));
  for (const fields of [current, named]) {
    for (const changes of [
      {committed: false}, {committed: undefined}, {committed: "true"},
      {delivered: [{...row, request_revision: 1}]}, {delivered: [{...row, recorded_decision: "defer"}]},
    ]) assert.throws(() => plan(fields, {todo_id: "todo_abc", ...changes}));
  }
});

test("a checked output belongs to one adopted peer conclusion and the named completion", () => {
  const peer = {...request, source_id: "peer:original", source_kind: "peer", source_agent_id: "reader"};
  const checked_output = {todo_id: "todo_export", operation_id: "complete-1", criterion_id: "order",
    ref: "final.txt", sha256: "a".repeat(64)};
  const report = {schema_version: "loopx_completion_result_v0", todo_id: "todo_export", producer_agent_id: "worker",
    completion_operation_id: "complete-1", sha256: checked_output.sha256,
    acceptance_contract_revision: 1, acceptance_contract_digest: "b".repeat(64)};
  const todo = {todo_id: "todo_export", claimed_by: "worker", last_actor_agent_id: "worker", status: "done",
    done: true, completion_result: report};
  const evidence = {source_digest: "c".repeat(64), checked_at: "2026-01-01T00:00:00Z",
    output_versions: [{ref: "final.txt", sha256: checked_output.sha256}]};
  const verification = {operation_id: "complete-1", todo_id: null, contract_digest: report.acceptance_contract_digest,
    contract_revision: 1, results: [{criterion_id: "order", passed: true, oracle_evidence: evidence}]};
  const contract = {status: "accepted", digest: report.acceptance_contract_digest, revision: 1, verification,
    criteria: [{id: "order", oracle: {state: "current"}}]};
  const output_basis = {todo, criterion_ids: ["order"], goal_acceptance_contract: contract};
  const args = {request: peer, phase: "conclusion", text: "Review it", decision: "adopt", results: [],
    checked_output, output_basis};
  const saved = planCollaborationResult(args).value as JsonObject;
  const citation = saved.checked_output as JsonObject;
  const basis = {todo_id: todo.todo_id, citations: [{producer: "worker", citation}], basis: output_basis};
  const summary = {state: "current", checked_at: evidence.checked_at, ref: "final.txt", sha256: "a".repeat(64), criterion_id: "order"};
  assert.deepEqual(taskCheckedOutputs(basis), {items: [summary]});
  assert.throws(() => taskCheckedOutputs({...basis, todo_id: "todo_other"}));
  for (const state of ["stale", "unavailable", "recorded"]) {
    const observed = {...contract, criteria: [{id: "order", oracle: {state}}]};
    assert.deepEqual(taskCheckedOutputs({...basis, basis: {...output_basis, goal_acceptance_contract: observed}}),
      {items: [{...summary, state: state === "stale" ? "stale" : "unavailable"}]});
  }
  for (const patch of [{basis: null}, {citations: [{producer: "other", citation}]},
    {basis: {...output_basis, criterion_ids: []}},
    {citations: [{producer: "worker", citation: {...citation, source_digest: "f".repeat(64)}}]},
    {basis: {...output_basis, goal_acceptance_contract: {...contract, verification: {...verification, operation_id: "new"}}}}]) {
    assert.deepEqual(taskCheckedOutputs({...basis, ...patch}), {items: [{...summary, state: "unavailable"}]});
  }
  const replay = {...args, results: [observation("conclusion", saved)], output_basis: undefined};
  assert.deepEqual(planCollaborationResult(replay).value, saved);
  for (const patch of [{operation_id: "complete-2"}, {todo_id: "todo_other"}, {ref: "other.txt"},
    {criterion_id: "missing"}, {sha256: "0".repeat(64)}]) {
    for (const trial of [args, replay]) {
      assert.throws(() => planCollaborationResult({...trial, checked_output: {...checked_output, ...patch}}));
    }
  }
  for (const override of [{request}, {decision: "reject"}, {phase: "decision"}, {output_basis: undefined},
    {remaining_work: {summary: "Draft", resume_when: "Later"}},
    {output_basis: {...output_basis, criterion_ids: ["other"]}},
    {output_basis: {...output_basis, todo: {...todo, claimed_by: "other"}}},
    {output_basis: {...output_basis, todo: {...todo, completion_result: {...report, sha256: "f".repeat(64)}}}},
    ...[{status: "stale"}, {revision: 2}, {verification: {...verification, operation_id: "other"}},
      {criteria: [{id: "order", oracle: {state: "unavailable"}}]}].map(change => ({
      output_basis: {...output_basis, goal_acceptance_contract: {...contract, ...change}},
    }))]) assert.throws(() => planCollaborationResult({...args, ...override}));
  const updated = planCollaborationResult({...replay, output_basis, update_id: "second"}).value as JsonObject;
  assert.notDeepEqual(updated.checked_output, saved.checked_output);
  for (const patch of [{checked_output: updated.checked_output}, {text: "Different"},
    {checked_output: {...saved.checked_output as JsonObject, extra: "private"}}]) {
    assert.throws(() => planCollaborationResult({...replay, results: [observation("conclusion", {...saved, ...patch})]}));
  }
});

test("planReceiverActions reports static public-safe diagnostic codes without leaking private text", () => {
  const rid = request.request_id;
  const pendingRow = {request_id: rid, inbox_state: "pending", recorded_decision: null};
  const adoptedRow = {request_id: rid, inbox_state: "awaiting_conclusion", recorded_decision: "adopt"};
  const secretToken = "PRIVATE_DO_NOT_LEAK_TOKEN";

  const reply = {request_id: rid, phase: "conclusion", reply_text: "ok"};
  const cases: [JsonObject, JsonObject[], string][] = [
    [adoptedRow, [{...reply, reply_text: secretToken + "x".repeat(2000)}], "reply_text_exceeds_max_chars"],
    [pendingRow, [{request_id: rid, decision: "adopt", reason: secretToken + "y".repeat(2000)}], "reason_exceeds_max_chars"],
    [adoptedRow, [{...reply, decision: "adopt", reason: secretToken}], "unexpected_decision_for_assessed_request"],
    [adoptedRow, [{...reply, unexpected_key: secretToken}], "unknown_action_field"],
    [adoptedRow, Array(5).fill(reply), "too_many_actions"],
    [adoptedRow, [{...reply, remaining_work: {summary: secretToken}}], "invalid_remaining_work"],
  ];
  for (const [row, actions, code] of cases) {
    assert.throws(() => planReceiverActions({delivered: [row], actions}), {code, message: `invalid receiver action: ${code}`});
  }
});

const repository = "example/widget", head = "a".repeat(40);
const submit = {repository, head, pr: 42};
const submitted = {url: "https://github.com/example/widget/pull/42", head, pr: 42, ref: "main",
  state: "open", draft: false, merged: false};
const build = {request: {...request, brief: {repository_delivery: repository}},
  phase: "conclusion", text: "Local build passed.", decision: "adopt", results: []};

test("only observed matching reviewable head or adoption discharges repository work", () => {
  const params = {...build, repository_delivery: submit};
  assert.deepEqual(planCollaborationResult(params), {repository_lookup: {repository, pr: 42}});
  const verify = (basis: JsonObject, claim: JsonObject = submit) =>
    planCollaborationResult({...params, repository_delivery: claim, repository_observation: basis}).value as JsonObject;
  for (const change of [{head: "b".repeat(40)}, {ref: "release"}, {pr: 45}, {draft: true}, {state: "closed"},
      {url: "https://github.com/other/widget/pull/42"}, {merged: null}]) {
    const result = verify({...submitted, ...change});
    assert.ok(result.remaining_work);
    assert.doesNotMatch(collaborationResultText(result), /待评审/);
  }
  assert.ok(verify({}).remaining_work);
  assert.ok(verify(submitted, {...submit, repository: "other/widget"}).remaining_work);
  assert.throws(() => verify(submitted, {...submit, verified: "review"}));
  assert.throws(() => verify(submitted, {no_change: "skip"}));
  assert.throws(() => verify(submitted, {...submit, repository: "owner/.."}));
  const result = verify(submitted);
  assert.equal(result.remaining_work, undefined);
  assert.match(collaborationResultText(result), /待评审.*运行版采用需单独核实/);
  const merged = verify({...submitted, state: "closed", merged: true});
  assert.equal(merged.remaining_work, undefined);
  assert.match(collaborationResultText(merged), /主线已采用/);
  const main = {ref: "main", head, url: "https://github.com/example/widget/commit/" + head};
  assert.equal(verify(main, {repository, head}).remaining_work, undefined);
  assert.ok(verify({...main, head: "b".repeat(40)}, {repository, head}).remaining_work);
  const work = {summary: "Check installation", resume_when: "After upgrade"};
  assert.deepEqual((planCollaborationResult({...params, remaining_work: work,
    repository_observation: submitted}).value as JsonObject).remaining_work, work);
  const replay = {...params, results: [observation("conclusion", result)]};
  assert.equal(planCollaborationResult(replay).replay, true);
  assert.throws(() => planCollaborationResult({...replay, repository_delivery: {...submit, pr: 99}}));
  const damaged = {...result, repository_delivery: {...result.repository_delivery as JsonObject,
    observed: {...submitted, state: "closed"}}};
  assert.throws(() => planCollaborationResult({...params, results: [observation("conclusion", damaged)]}));
});

test("a managed update retains the submission step and a bounded private patch handoff", () => {
  const patch = {paths: ["src/app.ts", "test/app.ts"], base: head, patch_sha256: "b".repeat(64),
    tests: "Build passed", blocker: "Push denied", next_action: "Author retries after access returns"};
  const action = {request_id: request.request_id, phase: "conclusion", reply_text: build.text, repository_delivery: patch};
  const delivered = [{request_id: request.request_id, inbox_state: "awaiting_conclusion", recorded_decision: "adopt"}];
  const actions = planReceiverActions({actions: [action], delivered}).actions as JsonObject[];
  assert.deepEqual(actions[0].repository_delivery, patch);
  const source = {...build, repository_delivery: actions[0].repository_delivery};
  const first = planCollaborationResult(source).value as JsonObject;
  const rendered = collaborationResultText(first);
  for (const item of Object.values(patch).flat()) assert.ok(rendered.includes(item));
  assert.match(String((first.remaining_work as JsonObject).summary), /受阻/);
  for (const change of [{paths: ["../escape"]}, {tests: ""}, {patch_sha256: "bad"}, {next_action: null}]) {
    assert.throws(() => planCollaborationResult({...source, repository_delivery: {...patch, ...change}}));
  }
  const update = {...source, expected_previous_result_key: "conclusion", results: [observation("conclusion", first)]};
  assert.equal(planCollaborationResult(update).replay, true);
  const later = planCollaborationResult({...update, repository_delivery: submit, repository_observation: submitted});
  assert.equal(later.result_key, "conclusion-00000001");
  assert.equal((later.value as JsonObject).remaining_work, undefined);
  const unfinished = planCollaborationResult({...build, repository_delivery: {unfinished: "Tests pending"}}).value as JsonObject;
  assert.match(collaborationResultText(unfinished), /修改未完成/);
});

test("work scope follows the typed brief and adoption, never PR words in a request or reply", () => {
  for (const decision of ["defer", "reject", "no_change"]) {
    assert.equal((planCollaborationResult({...build, decision}).value as JsonObject).remaining_work, undefined);
  }
  for (const purpose of ["Explain this PR", "Read-only review", "Private changes", "Local only", "No changes"]) {
    const source = {...build, request: {...request, brief: {purpose}}};
    assert.equal((planCollaborationResult(source).value as JsonObject).remaining_work, undefined);
    assert.throws(() => planCollaborationResult({...source, repository_delivery: submit}));
  }
  assert.ok((planCollaborationResult({...build, text: submitted.url + " " + head}).value as JsonObject).remaining_work);
});
