import assert from "node:assert/strict";
import {
  DEFAULT_MAX_DELEGATION_HOP_DEPTH,
  DELEGATION_DAG_GUARD_SCHEMA_VERSION,
  evaluateDelegationDagGuard,
  normalizeCollaborationRequest,
  normalizeCollaborationSourceContext,
  planCollaborationRequestPublication,
} from "../../loopx/control_plane/collaboration/semantic_request.ts";

const target = { goal_id: "allocation", agent_id: "reviewer" };
const brief = {
  schema_version: "collaboration_brief_v0", purpose: "Review the allocation",
  context: "Proportional rounding was rejected. Preserve the reserve.",
  constraints: ["No real orders"], inputs: [{ ref: "outputs/plan.json", description: "Candidate plan" }],
  acceptance: ["Budget and shared stock hold"], return_requirement: "Return independent findings",
};
assert.deepEqual(normalizeCollaborationRequest(target), target);
assert.deepEqual(normalizeCollaborationRequest({ ...target, brief }), { ...target, brief });
assert.deepEqual(normalizeCollaborationRequest({ ...target, brief, execution_binding_id: "review" }),
  {...target, brief, execution_binding_id: "review"});
assert.throws(() => normalizeCollaborationRequest({...target, execution_binding_id: "review"}));
assert.throws(() => normalizeCollaborationRequest({...target, brief, execution_binding_id: "../escape"}));
for (const request of [
  { ...target, priority: "P0" }, { ...target, agent_id: "../reviewer" },
  { ...target, brief: { ...brief, acceptance: [] } },
  { ...target, brief: { ...brief, authority: "owner" } },
  { ...target, brief: { ...brief, inputs: [{ ref: "../secrets", description: "Outside" }] } },
  { ...target, brief: { ...brief, inputs: [{ ref: "file:///secret", description: "Outside" }] } },
  { ...target, brief: { ...brief, inputs: [{ ref: "inputs/a", description: "Input", sha256: "unverified" }] } },
  { ...target, brief: { ...brief, context: "字".repeat(6000) } },
]) assert.throws(() => normalizeCollaborationRequest(request));
console.log("semantic collaboration contract passed");

const dependency = {ref: "accepted.json", description: "Use the accepted source", sha256: "a".repeat(64),
  delegation: {operation_id: "source-1", ref: "result.json", relation: "uses"}};
assert.deepEqual(normalizeCollaborationRequest({...target, brief: {...brief, inputs: [dependency]}}).brief,
  {...brief, inputs: [dependency]});
for (const patch of [{sha256: undefined}, {delegation: {...dependency.delegation, relation: "adopted"}},
  {delegation: {...dependency.delegation, operation_id: "../other"}},
  {delegation: {...dependency.delegation, ref: "/private/other"}},
  {delegation: {...dependency.delegation, agent_id: "different-requester"}}]) {
  assert.throws(() => normalizeCollaborationRequest({...target, brief: {...brief, inputs: [{...dependency, ...patch}]}}));
}

// Source text uses the same budget for every caller; Unicode characters are
// counted consistently with Python, while encoded bytes protect record reads.
for (const source_message of [" x \n", "x".repeat(32000), "字".repeat(32000), "😀".repeat(24000)]) {
  assert.deepEqual(normalizeCollaborationSourceContext({source_message}), {source_message});
}
for (const source_message of [" ", "x".repeat(32001), "😀".repeat(26000), "\u0000".repeat(17000)]) {
  assert.throws(() => normalizeCollaborationSourceContext({source_message}), /source_message|source context exceeds/);
}

// Only generated guidance and exact entry metadata can differ on replay.
// Semantic context, source, recipient, lifetime and selected route stay bound.
for (const peer of [false, true]) {
  const request = {...target, brief, request_id: "a".repeat(64), source_id: "source-1",
    instruction: "Current generated guide", goal_ref: {goal_id: target.goal_id, goal_instance_id: "ginst_" + "b".repeat(32)},
    ...(peer ? {source_kind: "peer", source_agent_id: "builder", inherited_context: {message: "original context"}} : {})};
  const operation = {...request, instruction: "Original guide"};
  const entry = {...operation, delivered_at: "2026-01-01T00:00:00Z", ...(!peer ? {source_channel: "manager"} : {})};
  const params = {request, operation: peer ? operation : null, entry};
  const before = structuredClone(params);
  assert.deepEqual(planCollaborationRequestPublication(params).entry, entry);
  assert.equal(planCollaborationRequestPublication(params).replayed, true);
  assert.deepEqual(params, before);
  if (peer) {
    assert.deepEqual(planCollaborationRequestPublication({...params, entry: null}), {
      replayed: false, operation, entry: operation,
    });
  }
  for (const change of [
    {source_id: "another-source"}, {agent_id: "another-peer"},
    {goal_ref: {...request.goal_ref, goal_instance_id: "ginst_" + "c".repeat(32)}},
    {brief: {...brief, context: "New request"}}, {host_route: {thread_id: "new-thread"}},
    {unexpected: "extra source field"}, ...(peer ? [{inherited_context: {message: "changed parent"}}] : []),
  ]) {
    assert.throws(() => planCollaborationRequestPublication({...params, request: {...request, ...change}}), /identity conflict/);
  }
  if (peer) {
    assert.throws(() => planCollaborationRequestPublication({...params, entry: {...entry, source_channel: "manager"}}), /identity conflict/);
    assert.throws(() => planCollaborationRequestPublication({...params, operation: {...operation, delivered_at: entry.delivered_at}}), /identity conflict/);
  }
}

// Transitive delegation DAG cycle & max_hop_depth circuit breaker.
assert.deepEqual(
  evaluateDelegationDagGuard({
    source_agent_id: "builder",
    target_agent_id: "reviewer",
    ancestor_hops: [],
  }),
  {
    schema_version: DELEGATION_DAG_GUARD_SCHEMA_VERSION,
    admitted: true,
    hop_depth: 1,
    max_hop_depth: DEFAULT_MAX_DELEGATION_HOP_DEPTH,
    agent_chain: ["builder", "reviewer"],
    request_chain: [],
  },
);

// Direct self-loop A -> A fails closed.
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "builder",
    target_agent_id: "builder",
    ancestor_hops: [],
  }),
  /different receiving Agent/,
);

// 2-hop cycle A -> B -> A fails closed.
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "reviewer",
    target_agent_id: "builder",
    ancestor_hops: [
      {
        request_id: "req-1",
        source_kind: "peer",
        source_agent_id: "builder",
        agent_id: "reviewer",
        parent_request_id: null,
      },
    ],
  }),
  /delegation DAG cycle detected: builder -> reviewer -> builder/,
);

// 3-hop cycle A -> B -> C -> A fails closed.
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "analyst",
    target_agent_id: "builder",
    ancestor_hops: [
      {
        request_id: "req-2",
        source_kind: "peer",
        source_agent_id: "reviewer",
        agent_id: "analyst",
        parent_request_id: "req-1",
      },
      {
        request_id: "req-1",
        source_kind: "peer",
        source_agent_id: "builder",
        agent_id: "reviewer",
        parent_request_id: null,
      },
    ],
  }),
  /delegation DAG cycle detected: builder -> reviewer -> analyst -> builder/,
);

// Manager-originated root (hop 0) -> builder -> reviewer -> analyst -> builder fails closed.
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "analyst",
    target_agent_id: "builder",
    ancestor_hops: [
      {
        request_id: "req-2",
        source_kind: "peer",
        source_agent_id: "reviewer",
        agent_id: "analyst",
        parent_request_id: "req-1",
      },
      {
        request_id: "req-1",
        source_kind: "peer",
        source_agent_id: "builder",
        agent_id: "reviewer",
        parent_request_id: "req-0",
      },
      {
        request_id: "req-0",
        source_kind: null,
        source_agent_id: null,
        agent_id: "builder",
        parent_request_id: null,
      },
    ],
  }),
  /delegation DAG cycle detected: builder -> reviewer -> analyst -> builder/,
);

// Default max_hop_depth (4) admits hop 4 and trips at hop 5.
const hop3Ancestors = [
  { request_id: "req-3", source_kind: "peer", source_agent_id: "agent-c", agent_id: "agent-d", parent_request_id: "req-2" },
  { request_id: "req-2", source_kind: "peer", source_agent_id: "agent-b", agent_id: "agent-c", parent_request_id: "req-1" },
  { request_id: "req-1", source_kind: "peer", source_agent_id: "agent-a", agent_id: "agent-b", parent_request_id: null },
];
assert.deepEqual(
  evaluateDelegationDagGuard({
    source_agent_id: "agent-d",
    target_agent_id: "agent-e",
    ancestor_hops: hop3Ancestors,
  }),
  {
    schema_version: DELEGATION_DAG_GUARD_SCHEMA_VERSION,
    admitted: true,
    hop_depth: 4,
    max_hop_depth: 4,
    agent_chain: ["agent-a", "agent-b", "agent-c", "agent-d", "agent-e"],
    request_chain: ["req-1", "req-2", "req-3"],
  },
);
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "agent-e",
    target_agent_id: "agent-f",
    ancestor_hops: [
      { request_id: "req-4", source_kind: "peer", source_agent_id: "agent-d", agent_id: "agent-e", parent_request_id: "req-3" },
      ...hop3Ancestors,
    ],
  }),
  /delegation hop depth 5 exceeds max_hop_depth 4/,
);

// Custom max_hop_depth bounds and fail-closed invalid config / disconnected lineage.
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "agent-c",
    target_agent_id: "agent-d",
    ancestor_hops: hop3Ancestors.slice(1),
    max_hop_depth: 2,
  }),
  /delegation hop depth 3 exceeds max_hop_depth 2/,
);
for (const badMax of [0, -1, 17, 1.5, "2", true]) {
  assert.throws(
    () => evaluateDelegationDagGuard({
      source_agent_id: "builder",
      target_agent_id: "reviewer",
      ancestor_hops: [],
      max_hop_depth: badMax,
    }),
    /max_hop_depth must be an integer/,
  );
}
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "wrong-caller",
    target_agent_id: "analyst",
    ancestor_hops: [
      { request_id: "req-1", source_kind: "peer", source_agent_id: "builder", agent_id: "reviewer", parent_request_id: null },
    ],
  }),
  /caller must match parent request recipient/,
);
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "analyst",
    target_agent_id: "agent-d",
    ancestor_hops: [
      { request_id: "req-2", source_kind: "peer", source_agent_id: "reviewer", agent_id: "analyst", parent_request_id: "req-other" },
      { request_id: "req-1", source_kind: "peer", source_agent_id: "builder", agent_id: "reviewer", parent_request_id: null },
    ],
  }),
  /lineage is disconnected/,
);

// Tightened max_hop_depth allows already_committed replay recovery while rejecting new operations and cycles.
const hop1Ancestor = [
  { request_id: "req-1", source_kind: "peer", source_agent_id: "agent-a", agent_id: "agent-b", parent_request_id: null },
];
assert.deepEqual(
  evaluateDelegationDagGuard({
    source_agent_id: "agent-b",
    target_agent_id: "agent-c",
    ancestor_hops: hop1Ancestor,
    max_hop_depth: 1,
    already_committed: true,
  }),
  {
    schema_version: DELEGATION_DAG_GUARD_SCHEMA_VERSION,
    admitted: true,
    hop_depth: 2,
    max_hop_depth: 1,
    agent_chain: ["agent-a", "agent-b", "agent-c"],
    request_chain: ["req-1"],
  },
);
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "agent-b",
    target_agent_id: "agent-c",
    ancestor_hops: hop1Ancestor,
    max_hop_depth: 1,
    already_committed: false,
  }),
  /delegation hop depth 2 exceeds max_hop_depth 1/,
);
assert.throws(
  () => evaluateDelegationDagGuard({
    source_agent_id: "agent-b",
    target_agent_id: "agent-a",
    ancestor_hops: hop1Ancestor,
    max_hop_depth: 1,
    already_committed: true,
  }),
  /delegation DAG cycle detected: agent-a -> agent-b -> agent-a/,
);
for (const badFlag of ["true", 1, {}]) {
  assert.throws(
    () => evaluateDelegationDagGuard({
      source_agent_id: "agent-b",
      target_agent_id: "agent-c",
      ancestor_hops: hop1Ancestor,
      max_hop_depth: 1,
      already_committed: badFlag,
    }),
    /already_committed must be a boolean/,
  );
}
console.log("delegation DAG circuit breaker contract passed");
