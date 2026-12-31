import assert from "node:assert/strict";
import test from "node:test";
import {planInboxAttention} from "../../loopx/control_plane/collaboration/inbox_attention.ts";

const request = {schema_version: "loopx_manager_context_entry_v1", goal_id: "goal", agent_id: "worker",
  request_id: "a".repeat(64), inbox_state: "pending", message: "Check this receipt.",
  brief: {purpose: "Review the change"}, receiver_followthrough: {step: "assess_request"}};
const peer = {request_id: "c".repeat(64), agent_id: "peer", result_key: "progress", text: "Still running.",
  read_token: "1".repeat(64)};
const outgoing = {direction: "outgoing", request_id: peer.request_id, receipt_state: "awaiting_conclusion",
  request_revision: 1, step: "consume_peer_result", returns: [{consumed: false}]};
const agenda = {incoming_count: 1, outgoing_count: 1, planning_request: {request_id: request.request_id}};
const page = {ok: true, items: [request], peer_returns: {items: [peer]}, open_request_summaries: [outgoing],
  unfinished_delegations: agenda};
const first = planInboxAttention({pages: [page], confirmed: []});

test("old messages are optional but the agenda, handoffs and new versions remain required", () => {
  assert.equal(first.current.length, 3);
  assert.equal(first.history.length, 0);
  assert.deepEqual(first.pages, []);
  assert.equal(first.unread_count, 3);
  const more = {...page, items: [{...request, request_id: "b".repeat(64)}], open_request_summaries: [],
    peer_returns: {items: [{...peer, read_token: "2".repeat(64)}]}, operation_handoffs: [{id: "h"}]};
  const next = planInboxAttention({pages: [more, {...page, peer_returns: {items: []}}], confirmed: first.current});
  assert.equal(next.history.length, 3);
  assert.deepEqual(next.earlier, {rows: 3, pending: 1, awaiting_conclusion: 0, peer_returns: 1});
  assert.equal(next.unread_count, 1);
  assert.deepEqual(next.pages[0], {...more, peer_returns: {...more.peer_returns, items: []}});
  assert.deepEqual(next.pages[1], {...page, items: [], peer_returns: {items: []}, open_request_summaries: []});
  assert.deepEqual(next.history.map(entry => entry.pointer).sort(), [
    "/pages/0/peer_returns/items/0", "/pages/1/items/0", "/pages/1/open_request_summaries/0"]);
  assert.equal(JSON.stringify(next).includes("2".repeat(64)), false);
});

test("changes to a brief, revision, follow-through, result or receipt always reopen just that row", () => {
  for (const replacement of [
    {items: [{...request, request_revision: 2}]},
    {items: [{...request, message: "Replace the input."}]},
    {items: [{...request, brief: {...request.brief, constraints: ["Repeat independently."]}}]},
    {items: [{...request, receiver_followthrough: {step: "review_request_work"}}]},
    {items: [{...request, remaining_work: {summary: "Waiting for evidence."}}]},
    {peer_returns: {items: [{...peer, text: "A new result."}]}},
    {peer_returns: {items: [{...peer, result_key: "conclusion"}]}},
    {open_request_summaries: [{...outgoing, returns: [{consumed: true}]}]},
  ]) {
    const next = planInboxAttention({pages: [{...page, ...replacement}], confirmed: first.current});
    assert.equal(next.history.length, 2);
    for (const [key, value] of Object.entries(replacement)) assert.deepEqual(next.pages[0][key], value);
  }
});

test("a read receipt does not reopen a corrected request, but a decision or correction does", () => {
  const revision = {schema_version: "collaboration_request_control_v0", request_id: request.request_id,
    revision: 2, revision_digest: "f".repeat(64), control_version: 1, read_at: null, read_readback: "not_recorded"};
  const controlled = (control: object) => ({...page, items: [{...request, request_revision: 2,
    request_revision_digest: revision.revision_digest, request_control_view: control}]});
  const {current} = planInboxAttention({pages: [controlled(revision)], confirmed: []});
  const seen = {...revision, read_at: "2025-01-02T00:00:00Z", read_readback: "recorded", control_version: 2};
  const changed = (fields: object) =>
    planInboxAttention({pages: [controlled({...seen, ...fields})], confirmed: current}).pages[0]!.items;
  assert.deepEqual(changed({}), []);
  for (const delta of [{brief: {purpose: "New evidence"}}, {assessment: {decision: "defer"}},
    {cancellation: {reason: "Stop"}}, {active_reservation: {id: "other"}}, {read_readback: "unavailable"},
    {terminal_effects: [{status: "committed"}]}, {schema_version: "future"}, {revision: 3}]) {
    assert.deepEqual(changed(delta), controlled({...seen, ...delta}).items);
  }
});

test("making the initial peer result key explicit does not invalidate a confirmed read", () => {
  const original = {request_id: peer.request_id, text: peer.text};
  const pages = (row: object) => [{ok: true, items: [], peer_returns: {items: [row]}}];
  const {current} = planInboxAttention({pages: pages(original), confirmed: []});
  const unread = (result_key: string) => planInboxAttention({confirmed: current,
    pages: pages({...original, result_key, read_token: peer.read_token})}).unread_count;
  assert.equal(unread("conclusion"), 0);
  assert.equal(unread("conclusion-00000001"), 1);
});

test("independent cursors may repeat a request, summary and return without multiplying them", () => {
  const operations = {items: [{id: "another operation"}]};
  const pages = [page, {...page, operations}];
  const cold = planInboxAttention({pages, confirmed: []});
  assert.equal(cold.unread_count, 3);
  assert.deepEqual(cold.pages[0], page);
  assert.deepEqual(cold.pages[1]!.items, []);
  assert.deepEqual(cold.pages[1]!.operations, operations);
  const next = planInboxAttention({pages, confirmed: first.current});
  assert.deepEqual(next.earlier, {rows: 3, pending: 1, awaiting_conclusion: 0, peer_returns: 1});
  assert.deepEqual(next.history.map(row => row.pointer).sort(),
    ["/pages/0/items/0", "/pages/0/open_request_summaries/0", "/pages/0/peer_returns/items/0"]);
  assert.deepEqual(next.pages[1]!.operations, operations);
});

test("warnings and unknown or contradictory versions can never be silenced by a read", () => {
  for (const item of [{...request, warnings: ["conflict"]}, {...request, schema_version: "future"},
    {...request, inbox_state: "receipt_unavailable"}, {...request, request_id: ""},
    {...request, receiver_followthrough: {step: "recover_evidence"}},
    {...request, request_control_view: {active_reservation: {id: "in-flight"}}}]) {
    const pages = [{ok: true, items: [item]}];
    const seed = planInboxAttention({pages, confirmed: []});
    assert.equal(planInboxAttention({pages, confirmed: seed.current}).history.length, 0);
    assert.equal(seed.current.length, 0);
  }
  const conflict = {ok: true, items: [request, {...request, message: "Different source."}]};
  assert.throws(() => planInboxAttention({pages: [conflict], confirmed: first.current}));
  const conflictPeer = {...page, peer_returns: {items: [peer, {...peer, read_token: "2".repeat(64)}]}};
  assert.throws(() => planInboxAttention({pages: [conflictPeer], confirmed: first.current}));
  assert.throws(() => planInboxAttention({pages: [{...page, scan_complete: false}], confirmed: first.current}));
  assert.throws(() => planInboxAttention({pages: [page], confirmed: [null]}));
});

test("native reply commands rotate between reads but must agree within one read", () => {
  const original = {...peer, acknowledge_command: "acknowledge-return --turn-instance-id first"};
  const next = {...peer, acknowledge_command: "acknowledge-return --turn-instance-id next"};
  const plan = (...items: unknown[]) => planInboxAttention({confirmed: first.current,
    pages: [{ok: true, items: [], peer_returns: {items}}]});
  assert.equal(plan(original).history.length, 1);
  assert.equal(plan(next).history.length, 1);
  assert.equal(plan({...next, text: "Correction."}).unread_count, 1);
  assert.throws(() => plan(original, next));
});
