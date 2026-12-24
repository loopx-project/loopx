import assert from "node:assert/strict";
import test from "node:test";
import {selectionInbox} from "../../loopx/control_plane/quota/progressive_context.ts";
import {projectDelegationTurnItems, projectDelegationTurnContext} from "../../loopx/control_plane/collaboration/turn_context.ts";
const request = {request_id: "a".repeat(64), agent_id: "worker", purpose: "Qualify the current artifact"};
const observation = (patch: object = {}) => ({direction: "incoming", request,
  receipt: {kind: "awaiting_conclusion", recorded_decision: "adopt"}, todo_ids: ["todo_artifact"],
  evidence_unavailable: false, results: [], ...patch});
const project = (patch: object = {}) => projectDelegationTurnItems({observations: [observation(patch)]}).items as Array<Record<string, unknown>>;
const settled = {kind: "settled", recorded_decision: "adopt"};
const conclusion = {result_key: "conclusion", request_revision: 1, status: "queued", consumed: false};

test("an already assessed or Todo-linked request remains until actual answer return", () => {
  assert.equal(project()[0].step, "review_request_work");
  assert.deepEqual(project()[0].todo_ids, ["todo_artifact"]);
  assert.equal(project({receipt: {kind: "pending", recorded_decision: null}})[0].step, "assess_request");
  assert.equal(project({receipt: {kind: "awaiting_conclusion", recorded_decision: "defer"}})[0].step, "return_answer");
  for (const status of ["queued", "retry_pending", "verification_required", "explicit_unverified", "admitted"]) {
    assert.equal(project({receipt: settled, results: [{...conclusion, status} ]})[0].step, "await_return_delivery");
  }
  assert.deepEqual(project({receipt: settled, results: [{...conclusion, status: "delivered"}]}), []);
});

test("sent work remains visible before return and until the requester consumes it", () => {
  const peer = {direction: "outgoing", request: {...request, source_kind: "peer"}};
  assert.equal(project(peer)[0].step, "await_peer_result");
  assert.equal(project({...peer, receipt: settled, results: [conclusion]})[0].step, "consume_peer_result");
  assert.equal(project({request: {...request, source_kind: "peer"}, receipt: settled,
    results: [{...conclusion, status: "delivered"} ]})[0].step, "await_peer_consumption");
  assert.deepEqual(project({...peer, receipt: settled,
    results: [{...conclusion, status: "delivered", consumed: true}]}), []);
  assert.equal(project({direction: "outgoing", receipt: settled, results: [conclusion]})[0].step, "await_return_delivery");
  assert.deepEqual(project({direction: "outgoing", receipt: settled,
    results: [{...conclusion, status: "delivered"}]}), []);
});

test("a returned peer result stays in bounded turn attention even beyond the visible agenda", () => {
  const observations = Array.from({length: 21}, (_, index) => ({
    direction: "outgoing",
    request: {...request, request_id: index.toString(16).padStart(64, "0"), source_kind: "peer"},
    receipt: index === 20 ? settled : {kind: "pending", recorded_decision: null},
    todo_ids: [], evidence_unavailable: false,
    results: index === 20 ? [{...conclusion, status: "delivered"}] : [],
  }));
  const batch = projectDelegationTurnItems({observations}) as Record<string, any>;
  assert.equal(batch.items.length, 20);
  assert.equal(batch.items.some((row: Record<string, unknown>) => row.request_id === "14".padStart(64, "0")), false);
  assert.equal(batch.return_attention.count, 1);
  assert.equal(batch.return_attention.items[0].request_id, "14".padStart(64, "0"));
  assert.deepEqual(Object.keys(batch.return_attention.items[0]).sort(), [
    "agent_id", "request_id", "request_revision", "returns", "step", "unconsumed_return_count",
  ]);

  const result = projectDelegationTurnContext({batches: [batch], scan_complete: true, unavailable_count: 0,
    read_command: "loopx manager-inbox read", observed_at: "2026-01-01T00:00:00Z"});
  const attention = (result.unfinished_delegations as Record<string, any>).return_attention;
  assert.equal(attention.count, 1);
  assert.equal(attention.omitted_count, 0);
  assert.equal(attention.items[0].step, "consume_peer_result");
});

test("watchdog agenda retains an assessment from a later batch without changing the ordinary agenda", () => {
  const adopted = Array.from({length: 150}, (_, index) =>
    observation({request: {...request, request_id: index.toString(16).padStart(64, "0")}}));
  const pending = observation({receipt: {kind: "pending", recorded_decision: null}});
  const agenda = (prioritize: boolean) => projectDelegationTurnContext({
    batches: [adopted.slice(0, 128), [...adopted.slice(128), pending]].map(observations =>
      projectDelegationTurnItems({observations, prioritize_assessments: prioritize})),
    scan_complete: true, unavailable_count: 0, prioritize_assessments: prioritize,
    read_command: "loopx manager-inbox read", observed_at: "2026-01-01T00:00:00Z",
  }).unfinished_delegations as {items: {request_id: string; step: string}[]; incoming_count: number};

  const ordinary = agenda(false), watchdog = agenda(true);
  assert.equal(ordinary.items[0].step, "review_request_work");
  assert.equal(ordinary.items.some(row => row.request_id === request.request_id), false);
  assert.equal(watchdog.items[0].request_id, request.request_id);
  assert.equal(watchdog.items[0].step, "assess_request");
  assert.equal(watchdog.items.length, ordinary.items.length);
  assert.equal(watchdog.incoming_count, 151);
});

test("the read-only Turn selector sees Quota attention even when prior deliveries fill the page", () => {
  const read = {kind: "operator_inbox", source: "turn_start_capability_hook", capability_id: "manager-context",
    hook_id: "manager.context_inbox", ordering: "before_work", command: "loopx manager-inbox read --attention-only"};
  const delivered = Array.from({length: 21}, (_, index) => observation({
    request: {...request, source_kind: "peer", request_id: index.toString(16).padStart(64, "0"), purpose: "Already sent"},
    receipt: {...settled, recorded_decision: "adopt"}, results: [{...conclusion, status: "delivered"}],
  }));
  const content = projectDelegationTurnContext({
    batches: [projectDelegationTurnItems({observations: [...delivered, observation()]})],
    scan_complete: true, unavailable_count: 0, read_command: read.command, observed_at: "2026-01-01T00:00:00Z",
  });
  const source = {...read, content};
  const packet = {agent_id: "worker", required_reads: [read], sources: [source]};
  assert.deepEqual(selectionInbox(packet), {incoming_delegations: {items: [
    {request_id: request.request_id, request_revision: 1, step: "review_request_work"},
  ], omitted_count: 0}});
  assert.deepEqual(selectionInbox({...packet, required_reads: []}), {});
  assert.deepEqual(selectionInbox({...packet, agent_id: "another"}), {});
  assert.deepEqual(selectionInbox({...packet, sources: [source, source]}), {});
  assert.deepEqual(selectionInbox({...packet, sources: [{...source, command: "different"}]}), {});
});

test("an original conversation retains its typed address instead of inventing a Goal receiver", () => {
  const recipient = {schema_version: "collaboration_original_conversation_recipient_v0",
    binding_id: "b".repeat(24), session_id: "original-session", identity_sha256: "c".repeat(64)};
  const peer = {direction: "outgoing", request: {request_id: request.request_id,
    source_kind: "peer", source_agent_id: "requester", recipient, purpose: request.purpose}};
  const row = project(peer)[0];
  assert.deepEqual(row.recipient, recipient);
  assert.equal(row.agent_id, undefined);
  assert.equal(row.goal_ref, undefined);
  assert.equal(row.step, "await_peer_result");
  assert.equal(project({...peer, receipt: settled, results: [conclusion]})[0].step, "consume_peer_result");
  assert.throws(() => project({...peer, request: {...peer.request,
    recipient: {...recipient, goal_id: "replacement"}}}), /unsupported|unexpected|invalid/);
});

test("current revisions, cancellation and unavailable receipts retain independent meanings", () => {
  const control = {revision: 2, revision_digest: "sha256:" + "b".repeat(64), brief: {purpose: "Revised requirement"},
    control_state: "active", active_reservation: null};
  const receipt = {kind: "awaiting_conclusion", recorded_decision: "adopt", request_control_view: control};
  const row = project({receipt, results: [{...conclusion, status: "delivered", consumed: true}]})[0];
  assert.equal(row.step, "review_request_work");
  assert.equal(row.purpose, "Revised requirement");
  assert.equal(row.request_revision, 2);
  assert.equal(row.returns, undefined);
  assert.deepEqual(project({receipt: {...receipt, request_control_view: {...control, control_state: "cancelled"}}}), []);
  assert.equal(project({receipt: {...receipt, request_control_view: {...control,
    control_state: "cancelled", active_reservation: {reservation_id: "reserved"}}}})[0].step, "reconcile_reservation");
  assert.equal(project({evidence_unavailable: true})[0].step, "recover_evidence");
  assert.equal(project({receipt: {kind: "receipt_unavailable", recorded_decision: null}})[0].step, "recover_evidence");
});

test("a correction does not consume an earlier peer result", () => {
  const receipt = {...settled, request_control_view: {revision: 2, control_state: "active", active_reservation: null}};
  const peer = {direction: "outgoing", request: {...request, source_kind: "peer"}, receipt,
    results: [{...conclusion, status: "delivered"},
      {...conclusion, result_key: "conclusion-00000001", request_revision: 2, status: "delivered", consumed: true}]};
  const row = project(peer)[0];
  assert.equal(row?.step, "consume_peer_result");
  assert.equal(row.request_revision, 2);
  assert.equal(row.unconsumed_return_count, 1);
  assert.equal((row.returns as Array<Record<string, unknown>>)[0].request_revision, 1);
  assert.deepEqual(project({...peer, results: peer.results.map(result => ({...result, consumed: true}))}), []);
});

test("a new brief retains unresolved original-route delivery without reopening resolved history", () => {
  const receipt = {...settled, request_control_view: {revision: 2, control_state: "active", active_reservation: null}};
  const current = {...conclusion, result_key: "conclusion-00000001", request_revision: 2, status: "delivered"};
  for (const status of ["queued", "retry_pending", "verification_required", "explicit_unverified", "admitted"]) {
    const row = project({receipt, results: [{...conclusion, status}, current]})[0];
    assert.equal(row.step, "await_return_delivery");
    assert.equal(row.pending_return_count, 1);
    assert.equal((row.returns as Array<Record<string, unknown>>)[0].request_revision, 1);
  }
  for (const status of ["delivered", "superseded"]) {
    assert.deepEqual(project({receipt, results: [{...conclusion, status}, current]}), []);
  }
});

test("a reservation keeps a prior peer return visible alongside the delivery conflict", () => {
  const conflict = {...conclusion, request_revision: 2, result_key: "conflicting-return",
    status: "retry_pending", error: "manager_return_payload_conflict"};
  const peerReturn = {...conclusion, status: "delivered"};
  const history = Array.from({length: 3}, (_, index) => ({...conclusion, request_revision: 2,
    result_key: `read-return-${index}`, status: "delivered", consumed: true}));
  const batch = projectDelegationTurnItems({observations: [observation({
    direction: "outgoing",
    request: {...request, source_kind: "peer"},
    receipt: {...settled, request_control_view: {revision: 2, control_state: "effect_pending",
      active_reservation: {reservation_id: "reserved"}}},
    results: [conflict, peerReturn, ...history],
  })]}) as Record<string, any>;
  const [row] = batch.items;
  assert.equal(row.step, "reconcile_reservation");
  assert.equal(row.pending_return_count, 1);
  assert.deepEqual(row.returns.map(({result_key, request_revision, error}: Record<string, unknown>) =>
    [result_key, request_revision, error]), [
    ["conflicting-return", 2, "manager_return_payload_conflict"],
    ["conclusion", 1, undefined],
  ]);
  assert.equal(batch.return_attention.count, 1);
  assert.deepEqual(batch.return_attention.items[0].returns, row.returns);
});

test("a bounded agenda never mistakes omitted or unavailable work for an empty queue", () => {
  const items = Array.from({length: 26}, (_, i) => ({...project()[0], request_id: String(i), direction: i < 23 ? "incoming" : "outgoing"}));
  const result = projectDelegationTurnContext({batches: [{items, incoming_count: 23, outgoing_count: 3,
    return_attention: {count: 0, items: [], omitted_count: 0}}], scan_complete: true, unavailable_count: 0,
    read_command: "loopx manager-inbox read", observed_at: "2026-01-01T00:00:00Z"});
  assert.equal(result.read_complete, false);
  const agenda = result.unfinished_delegations as Record<string, any>;
  assert.equal(agenda.incoming_count, 23);
  assert.equal(agenda.outgoing_count, 3);
  assert.equal(agenda.items.length, 20);
  assert.equal(agenda.items[1].direction, "outgoing");
  assert.equal(agenda.omitted_count, 6);
  assert.deepEqual(agenda.return_attention, {count: 0, items: [], omitted_count: 0});
  assert.equal(agenda.scan_complete, true);
  const unknown = projectDelegationTurnContext({batches: [], scan_complete: true, unavailable_count: 1}).unfinished_delegations as Record<string, unknown>;
  assert.equal(unknown.scan_complete, false);
});

test("return attention aggregation rejects inconsistent bounded counts", () => {
  const item = {request_id: "b".repeat(64), request_revision: 1, step: "consume_peer_result",
    unconsumed_return_count: 1, returns: [{result_key: "conclusion", consumed: false}]};
  const params = {batches: [{items: [], incoming_count: 0, outgoing_count: 1,
    return_attention: {count: 2, items: [item], omitted_count: 0}}], scan_complete: true,
    unavailable_count: 0};
  assert.throws(() => projectDelegationTurnContext(params), /invalid delegation return attention/);
});

test("only independent incoming work reaches planning, including beyond the visible agenda", () => {
  for (const patch of [{}, {direction: "outgoing", todo_ids: []},
    {receipt: {kind: "awaiting_conclusion", recorded_decision: "defer"}, todo_ids: []},
    {evidence_unavailable: true, todo_ids: []}]) {
    assert.equal(projectDelegationTurnItems({observations: [observation(patch)]}).planning_request, undefined);
  }
  const last = {...request, request_id: "b".repeat(64)};
  const observations = [...Array.from({length: 20}, () => observation()), observation({request: last, todo_ids: []})];
  const batch = projectDelegationTurnItems({observations});
  const context = projectDelegationTurnContext({batches: [batch], scan_complete: true, unavailable_count: 0});
  assert.deepEqual((context.unfinished_delegations as Record<string, unknown>).planning_request,
    {agent_id: "worker", request_id: last.request_id, request_revision: 1});
  assert.throws(() => projectDelegationTurnContext({batches: [{...batch, planning_request: {}}]}));
});

test("only a complete, current unsupplied intake may wake an otherwise retained lane", () => {
  const prior = observation({todo_ids: [], receipt: {kind: "pending"}});
  const newer = {...request, request_id: "b".repeat(64)};
  const unsupplied = observation({request: newer, todo_ids: [], unsupplied: true, receipt: {kind: "pending",
    request_control_view: {revision: 3, control_state: "active"}}});
  const batch = (...observations: object[]) => projectDelegationTurnItems({observations});
  const plan = (batches: object[], patch = {}) => {
    const result = projectDelegationTurnContext({batches, scan_complete: true, unavailable_count: 0, ...patch});
    return (result.unfinished_delegations as Record<string, unknown>).planning_request;
  };
  const expected = {agent_id: "worker", request_id: newer.request_id, request_revision: 3};
  for (const batches of [[batch(prior, unsupplied)], [batch(unsupplied, prior)],
    [batch(...Array.from({length: 128}, () => prior)), batch(unsupplied)]]) {
    assert.deepEqual(plan(batches), {...expected, unsupplied: true});
    assert.deepEqual(plan(batches, {unavailable_count: 1}), expected);
    assert.deepEqual(plan(batches, {scan_complete: false}), expected);
  }
  for (const change of [{direction: "outgoing"}, {todo_ids: ["todo_artifact"]}, {evidence_unavailable: true}]) {
    assert.equal(plan([batch({...unsupplied, ...change})]), undefined);
  }
  assert.deepEqual(plan([batch({...unsupplied, unsupplied: false})]), expected);

  // Batch and display boundaries cannot hide a second pending revision.
  const next = {...unsupplied, request: {...request, request_id: "c".repeat(64)}};
  const full = batch(unsupplied, ...Array.from({length: 127}, () => prior));
  for (const batches of [[batch(unsupplied, next)], [full, batch(next)]]) {
    assert.deepEqual(plan(batches), {...expected, unsupplied: true, other_unsupplied: [next.request.request_id + ":3"]});
    assert.deepEqual(plan(batches, {unavailable_count: 1}), expected);
    assert.deepEqual(plan(batches, {scan_complete: false}), expected);
  }
  const peer = {...next, request: {...next.request, agent_id: "other"}};
  assert.throws(() => plan([full, batch(peer)]), /invalid delegation planning batch/);
});

test("waiting requests remain visible while fresh intake takes precedence across batches", () => {
  const remainingWork = {summary: "Verify the second artifact", resume_when: "The requester sends it"};
  const waiting = observation({todo_ids: [], receipt: {kind: "awaiting_conclusion", recorded_decision: "adopt",
    remaining_work: remainingWork}});
  const adopted = observation({todo_ids: [], request: {...request, request_id: "b".repeat(64)}});
  const fresh = observation({todo_ids: [], request: {...request, request_id: "c".repeat(64)},
    receipt: {kind: "pending", recorded_decision: null}});
  const batch = (observations: object[]) => projectDelegationTurnItems({observations});
  const context = (batches: object[]) => projectDelegationTurnContext({batches})
    .unfinished_delegations as Record<string, unknown>;
  const waitingOnly = context([batch([waiting])]);
  assert.equal(waitingOnly.planning_request, undefined);
  assert.deepEqual((waitingOnly.items as Record<string, unknown>[])[0].remaining_work, remainingWork);
  assert.equal((context([batch([adopted])]).planning_request as Record<string, unknown>).request_id,
    adopted.request.request_id);
  const expected = {request_id: fresh.request.request_id, request_revision: 1, agent_id: "worker"};
  assert.deepEqual(context([batch([waiting, adopted, fresh])]).planning_request, expected);
  assert.deepEqual(context([batch([fresh, adopted, waiting])]).planning_request, expected);
  assert.deepEqual(context([batch([waiting, adopted]), batch([fresh])]).planning_request, expected);
  assert.deepEqual(context([batch([fresh]), batch([adopted, waiting])]).planning_request, expected);
});

test("incoming_attention prioritizes assess_request across batches, stays bounded without prose, and rejects inconsistent counts", () => {
  const mkId = (hex: string) => hex.padStart(64, "0");
  const adoptedRows = Array.from({length: 4}, (_, i) => observation({
    request: {...request, request_id: mkId(`a${i + 1}`), purpose: "Long private request body ".repeat(10)},
    receipt: {kind: "awaiting_conclusion", recorded_decision: "adopt"},
  }));
  const freshRow = observation({
    request: {...request, request_id: mkId("f1"), source_agent_id: "steward", purpose: "Fresh steward request"},
    receipt: {kind: "pending", recorded_decision: null},
    todo_ids: ["todo_1"],
  });
  const returnRow = observation({
    request: {...request, request_id: mkId("e1")},
    receipt: {kind: "awaiting_conclusion", recorded_decision: "defer"},
  });
  const batch1 = projectDelegationTurnItems({observations: adoptedRows}) as Record<string, any>;
  const batch2 = projectDelegationTurnItems({observations: [returnRow, freshRow]}) as Record<string, any>;

  assert.equal(batch1.incoming_attention.count, 4);
  assert.equal(batch1.incoming_attention.omitted_count, 0);
  assert.equal(batch1.incoming_attention.items[0].purpose, undefined, "incoming_attention must omit prose");

  const merged = projectDelegationTurnContext({
    batches: [batch1, batch2],
    scan_complete: true,
    unavailable_count: 0,
  }).unfinished_delegations as Record<string, any>;

  assert.equal(merged.incoming_attention.count, 6);
  assert.equal(merged.incoming_attention.items.length, 4);
  assert.equal(merged.incoming_attention.omitted_count, 2);
  assert.equal(merged.incoming_attention.items[0].request_id, mkId("f1"));
  assert.equal(merged.incoming_attention.items[0].step, "assess_request");
  assert.equal(merged.incoming_attention.items[0].decision, null);
  assert.equal(merged.incoming_attention.items[0].source_agent_id, "steward");
  assert.deepEqual(merged.incoming_attention.items[0].todo_ids, ["todo_1"]);
  assert.equal(merged.incoming_attention.items[1].request_id, mkId("e1"));
  assert.equal(merged.incoming_attention.items[1].step, "return_answer");

  assert.throws(() => projectDelegationTurnContext({
    batches: [{
      items: [], incoming_count: 2, outgoing_count: 0,
      incoming_attention: {count: 2, items: [batch2.incoming_attention.items[0]], omitted_count: 0},
      return_attention: {count: 0, items: [], omitted_count: 0},
    }],
    scan_complete: true,
    unavailable_count: 0,
  }), /invalid delegation incoming attention/);
});
