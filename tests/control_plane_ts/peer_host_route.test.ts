import assert from "node:assert/strict";
import test from "node:test";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  evaluateManagedRuntimePeerSessions,
  selectObservedPeerHostRoute,
} from "../../loopx/control_plane/collaboration/peer_route_selection.ts";

const archived = { state: "archived" };
const idle = { state: "idle" };
const open = { state: "turn_open" };
const unknown = { state: "unavailable", reason: "thread_not_found" };
const resolved = (index: number) => ({ status: "resolved", reason: null, selected_index: index });
const ambiguous = { status: "ambiguous", reason: "multiple_binding_candidates", selected_index: null };
const absent = { status: "unavailable", reason: "host_thread_archived", selected_index: null };

test("one readable task survives only positively archived alternatives, in either order", () => {
  for (const [observations, expected] of [
    [[idle], resolved(0)], [[open], resolved(0)], [[archived], absent],
    [[archived, idle], resolved(1)], [[open, archived], resolved(0)],
    [[archived, archived, open], resolved(2)], [[archived, archived], absent],
    [[idle, open], ambiguous], [[unknown, idle], ambiguous],
    [[idle, archived, unknown], ambiguous], [[unknown, unknown], ambiguous],
    [[archived, unknown], { status: "unavailable", reason: "thread_not_found", selected_index: null }],
  ] as const) {
    assert.deepEqual(selectObservedPeerHostRoute({ observations: [...observations] }), expected);
  }
});

test("unsupported, failed and withheld alternatives retain uncertainty", () => {
  for (const reason of ["host_observer_unavailable", "host_observation_failed", "route_candidate_withheld",
    "store_unavailable", "record_unrecognized", "no_turn_marker", "unsupported_host"]) {
    const unavailable = { state: "unavailable", reason };
    assert.deepEqual(selectObservedPeerHostRoute({ observations: [idle, unavailable] }), ambiguous);
    assert.deepEqual(selectObservedPeerHostRoute({ observations: [archived, unavailable] }), {
      status: "unavailable", reason, selected_index: null,
    });
  }
});

test("malformed or over-budget observations cannot choose a route", () => {
  for (const observations of [[], Array(33).fill(archived), [{ state: "ready" }],
    [{ state: "unavailable" }], [{ state: "unavailable", reason: "assume_archived" }]]) {
    assert.throws(() => selectObservedPeerHostRoute({ observations }));
  }
  assert.deepEqual(selectObservedPeerHostRoute({ observations: [...Array(31).fill(archived), idle] }), resolved(31));
});

test("evaluateManagedRuntimePeerSessions classifies lifecycle, goal_instance_id isolation, and runtime details", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => undefined,
  });
  const baseSession = {
    schema_version: "loopx_chat_session_state_v1",
    session_mode: "managed_runtime",
    goal_id: "goal-a",
    goal_instance_id: "ginst-1",
    managed_agent_id: "reviewer",
    status: "ready",
    active_turn_id: null,
    continue_goal: true,
    updated_at: "2026-12-19T06:00:00Z",
    last_activity_at: "2026-12-19T06:00:00Z",
    adapter_kind: "oar_runtime",
    executor_endpoint_id: "agy-cli",
    agent_model_id: "gemini-4-carbon",
    agent_reasoning_effort: "high",
  };
  const params = {
    profile_id: "source_session_v1",
    goals: [
      {
        goal_id: "goal-a",
        goal_instance_id: "ginst-1",
        registered_agents: ["reviewer", "builder", "broken"],
      },
    ],
    sessions: [
      { ...baseSession, session_id: "sess-ready", updated_at: "2026-12-19T06:00:00Z", continue_goal: false },
      { ...baseSession, session_id: "sess-ready", updated_at: "2026-12-19T07:00:00Z", continue_goal: true },
      { ...baseSession, session_id: "sess-closed", status: "closed" },
      { ...baseSession, session_id: "sess-busy", managed_agent_id: "builder", status: "busy", active_turn_id: "turn-1" },
      { ...baseSession, session_id: "sess-broken", managed_agent_id: "broken", status: "resume_failed" },
      { ...baseSession, session_id: "sess-stale-instance", goal_instance_id: "ginst-old" },
      { ...baseSession, session_id: "sess-missing-instance", goal_instance_id: null },
      { ...baseSession, session_id: "sess-unknown", session_mode: "unknown" },
      { ...baseSession, session_id: "sess-null", session_mode: null },
      { ...baseSession, session_id: "sess-empty", session_mode: "" },
      { ...baseSession, session_id: "sess-attached", session_mode: "attached_host" },
      { ...baseSession, session_id: "sess-unregistered", managed_agent_id: "outsider" },
      { ...baseSession, session_id: "sess-general-chat", managed_agent_id: null },
    ],
  };

  const direct = evaluateManagedRuntimePeerSessions(params);
  const dispatched = await dispatchEffectRuntimeMethod(
    handlers,
    "collaboration.peer_host_route.managed_sessions",
    params,
  );
  assert.deepEqual(dispatched, direct);
  assert.deepEqual(direct.active_bindings, [
    { goal_id: "goal-a", agent_id: "broken", host_surface: "managed_runtime", thread_id: "sess-broken" },
    { goal_id: "goal-a", agent_id: "builder", host_surface: "managed_runtime", thread_id: "sess-busy" },
    { goal_id: "goal-a", agent_id: "reviewer", host_surface: "managed_runtime", thread_id: "sess-ready" },
  ]);
  assert.deepEqual(direct.archived_bindings, [
    { goal_id: "goal-a", agent_id: "reviewer", host_surface: "managed_runtime", thread_id: "sess-closed" },
  ]);

  const byThread = new Map(
    (direct.sessions as Array<Record<string, unknown>>).map((row) => [row.thread_id, row]),
  );
  assert.deepEqual(byThread.get("sess-ready")?.activity, {
    state: "idle",
    last_event_at: "2026-12-19T06:00:00Z",
  });
  assert.equal((byThread.get("sess-ready")?.runtime_detail as Record<string, unknown>).continue_goal, true);
  assert.deepEqual(byThread.get("sess-busy")?.activity, {
    state: "turn_open",
    last_event_at: "2026-12-19T06:00:00Z",
  });
  assert.deepEqual(byThread.get("sess-broken")?.activity, {
    state: "unknown",
    reason: "record_unrecognized",
    last_event_at: "2026-12-19T06:00:00Z",
  });
  assert.deepEqual(byThread.get("sess-closed")?.activity, {
    state: "archived",
    last_event_at: "2026-12-19T06:00:00Z",
  });
});
