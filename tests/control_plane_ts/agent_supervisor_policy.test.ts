import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_SUPERVISED_PEER_ALERTS,
  MAX_SUPERVISOR_OBSERVATION_PEERS,
  MAX_SUPERVISOR_OBSERVATION_WARNINGS,
  MAX_SUPERVISOR_PROMPT_LISTED_PEERS,
  PEER_SUPERVISOR_SCHEMA_VERSION,
  SUPERVISED_PEER_ALERTS_SCHEMA_VERSION,
  SUPERVISOR_OBSERVATION_COMPACTION_SCHEMA_VERSION,
  SUPERVISOR_CONTRACT_SCHEMA_VERSION,
  SUPERVISOR_DECISION_SCHEMA_VERSION,
  SUPERVISOR_OBSERVATION_SCHEMA_VERSION,
  buildPeerSupervisorContract,
  buildSupervisorObservationPacket,
  buildSupervisorPrompt,
  evaluateSupervisorPolicy,
  normalizePeerSupervisor,
  normalizeSupervisorDecision,
  peerSupervisorForGoal,
  projectSupervisedPeerAlerts,
  renderSupervisorObservationMarkdown,
  renderSupervisorPromptMarkdown,
} from "../../loopx/control_plane/agents/supervisor_policy.ts";

test("normalizePeerSupervisor and peerSupervisorForGoal enforce registration and self-supervision bounds", () => {
  assert.equal(normalizePeerSupervisor(null, ["agent-a", "agent-b"]), null);
  assert.equal(normalizePeerSupervisor({}, ["agent-a", "agent-b"]), null);
  assert.equal(normalizePeerSupervisor({enabled: false, agent_id: "agent-a"}, ["agent-a", "agent-b"]), null);

  const normalized = normalizePeerSupervisor(
    {agent_id: "Agent-A"},
    ["agent-a", "agent-b", "agent-c"],
  );
  assert.deepEqual(normalized, {
    schema_version: PEER_SUPERVISOR_SCHEMA_VERSION,
    enabled: true,
    agent_id: "agent-a",
    supervised_agents: ["agent-b", "agent-c"],
    execution_mode: "proposal_only",
  });

  const fromGoal = peerSupervisorForGoal({
    coordination: {
      registered_agents: ["agent-a", "agent-b"],
      supervisor: {agent_id: "agent-a"},
    },
  });
  assert.equal(fromGoal?.agent_id, "agent-a");

  assert.throws(
    () => normalizePeerSupervisor({agent_id: "agent-a", supervised_agents: ["agent-a"]}, ["agent-a", "agent-b"]),
    /cannot supervise its own/,
  );
  assert.throws(
    () => normalizePeerSupervisor({agent_id: "ghost"}, ["agent-a", "agent-b"]),
    /is not registered/,
  );
});

test("supervisor contract, observation packet, decision validation, prompt, and markdown render", () => {
  const supervisor = {
    agent_id: "agent-a",
    supervised_agents: ["agent-b", "agent-c"],
  };
  const contract = buildPeerSupervisorContract("goal-sup", supervisor);
  assert.equal(contract.schema_version, SUPERVISOR_CONTRACT_SCHEMA_VERSION);
  assert.equal(contract.supervisor_authority, "proposal_only");

  const observation = buildSupervisorObservationPacket(
    "goal-sup",
    supervisor,
    {
      ok: true,
      attention_queue: {
        items: [{goal_id: "goal-sup", status: "active", waiting_on: "none", user_todos: {open: 1}}],
      },
      agent_management_projection: {
        generated_at: "2026-10-01T00:00:00Z",
        agents: [
          {
            agent_id: "agent-b",
            state: "executing",
            current_todo: {todo_id: "todo_b1"},
            evidence_refs: ["ref:1"],
          },
        ],
      },
    },
    {
      "agent-b": {
        ok: true,
        ledger_count: 2,
        matched_count: 2,
        ledger: [{event_id: "ev_1", recorded_at: "2026-10-01T00:00:00Z"}],
      },
    },
  );
  assert.equal(observation.schema_version, SUPERVISOR_OBSERVATION_SCHEMA_VERSION);
  assert.equal(observation.decision_input_complete, false);
  assert.deepEqual(observation.warnings, [
    "missing_agent_status:agent-c",
    "missing_evidence_log:agent-c",
  ]);
  const obsMd = renderSupervisorObservationMarkdown(observation);
  assert.match(obsMd, /- decision_input_complete: `False`/);
  assert.match(obsMd, /- `agent-b` state=`executing` todo=`todo_b1` evidence=`2`/);

  const handoff = normalizeSupervisorDecision(
    {
      decision_id: "dec-1",
      kind: "handoff",
      source_agent_id: "agent-b",
      target_agent_id: "agent-c",
      state_ref: "rollout_event:ev_1",
      reason_codes: ["stale_lane"],
      evidence_refs: ["rollout_event:ev_1"],
    },
    supervisor,
  );
  assert.equal(handoff.schema_version, SUPERVISOR_DECISION_SCHEMA_VERSION);
  assert.deepEqual(handoff.required_host_capabilities, [
    "session_state_fork",
    "workspace_state_transfer",
  ]);
  assert.throws(
    () => normalizeSupervisorDecision(
      {
        decision_id: "dec-2",
        kind: "handoff",
        source_agent_id: "agent-b",
        target_agent_id: "agent-b",
        state_ref: "ref",
        reason_codes: ["r"],
        evidence_refs: ["e"],
      },
      supervisor,
    ),
    /must differ/,
  );

  const prompt = buildSupervisorPrompt("goal-sup", "docs/ACTIVE_STATE.md", supervisor);
  assert.equal(prompt.ok, true);
  assert.match(String(prompt.task_body), /supervisor-observe --goal-id goal-sup --agent-id agent-a/);
  const promptMd = renderSupervisorPromptMarkdown(prompt);
  assert.match(promptMd, /- supervised_agents: `agent-b, agent-c`/);

  const routed = evaluateSupervisorPolicy({
    operation: "normalize_supervisor_decision",
    raw: {decision_id: "dec-obs", kind: "observe", reason_codes: ["ok"], evidence_refs: ["ev:1"]},
    supervisor,
  });
  assert.equal((routed.result as Record<string, unknown>).kind, "observe");
});

test("projectSupervisedPeerAlerts detects peer failure signals and enforces O(1) packet bounds at 50+ peers", () => {
  const smallSupervisor = {
    enabled: true,
    agent_id: "supervisor-a",
    supervised_agents: ["worker-1", "worker-2"],
  };
  assert.equal(
    projectSupervisedPeerAlerts(smallSupervisor, "worker-1", {}, [
      {agent_id: "worker-1", status: "failed", result_kind: "writeback_failed"},
    ]),
    null,
  );
  assert.equal(
    projectSupervisedPeerAlerts(smallSupervisor, "supervisor-a", {}, [
      {agent_id: "worker-1", classification: "bounded_progress", delivery_outcome: "outcome_progress"},
    ]),
    null,
  );
  // Free-form classification text on a successful writeback must never trigger failure alerts.
  assert.equal(
    projectSupervisedPeerAlerts(smallSupervisor, "supervisor-a", {}, [
      {agent_id: "worker-1", classification: "recovered_from_writeback_failed", delivery_outcome: "outcome_progress"},
      {agent_id: "worker-1", classification: "resolved_todo_lease_conflict", delivery_outcome: "outcome_progress"},
    ]),
    null,
  );
  // Newer durable recovery truncates an earlier writeback_failed Turn journal; a later failure re-wakes.
  assert.equal(
    projectSupervisedPeerAlerts(smallSupervisor, "supervisor-a", {}, [
      {agent_id: "worker-1", status: "failed", result_kind: "writeback_failed", _source: "turn_journal", _recorded_at_ms: Date.parse("2026-12-11T10:00:00Z")},
      {agent_id: "worker-1", classification: "bounded_progress", delivery_outcome: "outcome_progress", generated_at: "2026-12-11T10:05:00Z"},
    ]),
    null,
  );
  const failedAgain = projectSupervisedPeerAlerts(smallSupervisor, "supervisor-a", {}, [
    {agent_id: "worker-1", status: "failed", result_kind: "writeback_failed", _source: "turn_journal", _recorded_at_ms: Date.parse("2026-12-11T10:10:00Z")},
    {agent_id: "worker-1", status: "failed", result_kind: "writeback_failed", _source: "turn_journal", _recorded_at_ms: Date.parse("2026-12-11T10:00:00Z")},
    {agent_id: "worker-1", classification: "bounded_progress", delivery_outcome: "outcome_progress", generated_at: "2026-12-11T10:05:00Z"},
  ]);
  assert.ok(failedAgain);
  assert.deepEqual(failedAgain.alerts, [
    {agent_id: "worker-1", reason_code: "peer_writeback_rejected", consecutive_failures: 1},
  ]);

  const consecutive = projectSupervisedPeerAlerts(smallSupervisor, "supervisor-a", {}, [
    {agent_id: "worker-1", classification: "quota_slot_spent"},
    {agent_id: "worker-1", status: "failed", result_kind: "host_failure"},
    {agent_id: "worker-1", classification: "quota_slot_spent"},
    {agent_id: "worker-1", status: "failed", result_kind: "host_failure"},
    {agent_id: "worker-1", classification: "bounded_progress", delivery_outcome: "outcome_progress"},
  ]);
  assert.ok(consecutive);
  assert.equal(consecutive.schema_version, SUPERVISED_PEER_ALERTS_SCHEMA_VERSION);
  assert.equal(consecutive.alert_count, 1);
  assert.equal(consecutive.truncated_count, 0);
  assert.deepEqual(consecutive.alerts, [
    {agent_id: "worker-1", reason_code: "peer_consecutive_failures", consecutive_failures: 2},
  ]);

  const manyPeers = Array.from({length: 50}, (_, index) => `peer-${String(index + 1).padStart(2, "0")}`);
  const largeSupervisor = {
    enabled: true,
    agent_id: "supervisor-a",
    supervised_agents: manyPeers,
  };
  const failingRuns = manyPeers.flatMap((peerId) => [
    {agent_id: peerId, status: "failed", result_kind: "writeback_failed"},
    {agent_id: peerId, status: "failed", result_kind: "host_failure"},
  ]);
  const bounded = projectSupervisedPeerAlerts(largeSupervisor, "supervisor-a", {}, failingRuns);
  assert.ok(bounded);
  assert.equal(bounded.alert_count, 50);
  assert.equal((bounded.alerts as unknown[]).length, MAX_SUPERVISED_PEER_ALERTS);
  assert.equal(bounded.truncated_count, 50 - MAX_SUPERVISED_PEER_ALERTS);
  assert.ok(
    JSON.stringify(bounded).length < 400,
    `expected O(1) compact payload < 400 bytes, got ${JSON.stringify(bounded).length}`,
  );
});

test("buildSupervisorObservationPacket and prompt markdown enforce O(1) bounds and prioritize distressed peers at 50 peers", () => {
  const peers = Array.from({length: 50}, (_, index) => `peer-${String(index).padStart(2, "0")}`);
  const supervisor = {agent_id: "supervisor-0", supervised_agents: peers};
  const agents = peers.map((peerId, index) => {
    if (index === 42) {
      return {
        agent_id: peerId,
        state: "blocked",
        current_todo: {todo_id: "todo-blocked-42", title: "Unblock critical gate"},
        stale_claim_hint: "lease expired",
      };
    }
    if (index === 47) {
      return {
        agent_id: peerId,
        state: "failed",
        current_todo: {todo_id: "todo-failed-47", title: "Recover crashed worker"},
      };
    }
    if (index === 30) {
      return {
        agent_id: peerId,
        state: "executing",
        current_todo: {todo_id: "todo-active-30", title: "Active delivery"},
        execution: {
          lane: "released",
          managed_session_active_goal_ids: ["goal-large-fleet"],
          managed_session_id: "secret-session-id-30",
          lane_holder: {host: "private-host-01", pid: 99991},
        },
      };
    }
    return {agent_id: peerId, state: "ready"};
  });
  const evidenceLogs: Record<string, {ok: boolean; ledger_count: number; matched_count: number; truncated: boolean; ledger: Array<Record<string, unknown>>}> = {};
  for (const peerId of peers) {
    evidenceLogs[peerId] = {
      ok: true,
      ledger_count: 1,
      matched_count: 1,
      truncated: false,
      ledger: [{recorded_at: "2026-12-12T10:00:00Z", summary: `healthy-${peerId}`}],
    };
  }
  evidenceLogs["peer-49"] = {ok: false, ledger_count: 0, matched_count: 0, truncated: false, ledger: []};

  const packet = buildSupervisorObservationPacket(
    "goal-large-fleet",
    supervisor,
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-large-fleet", status: "active", waiting_on: "none"}]},
      agent_management_projection: {generated_at: "2026-12-12T10:00:00Z", agents},
    },
    evidenceLogs,
  );

  const visiblePeers = packet.peers as Array<Record<string, unknown>>;
  assert.equal(visiblePeers.length, MAX_SUPERVISOR_OBSERVATION_PEERS);
  const visibleIds = visiblePeers.map((row) => row.agent_id);
  assert.deepEqual(visibleIds.slice(0, 4), ["peer-42", "peer-47", "peer-49", "peer-30"]);
  const fleet = packet.peer_fleet_summary as Record<string, unknown>;
  assert.equal(fleet.total_supervised_count, 50);
  assert.equal(fleet.visible_peer_count, MAX_SUPERVISOR_OBSERVATION_PEERS);
  assert.equal(fleet.omitted_peer_count, 50 - MAX_SUPERVISOR_OBSERVATION_PEERS);
  assert.equal(fleet.distressed_peer_count, 3);
  assert.equal(fleet.active_execution_peer_count, 1);
  assert.equal(fleet.managed_session_active_count, 1);
  assert.equal(fleet.no_active_execution_observed, false);
  assert.equal(fleet.observation_consistency, "best_effort_per_peer_scan");
  assert.equal("safe_for_host_restart" in fleet, false);
  assert.equal(fleet.truncated, true);
  const peer30 = visiblePeers.find((row) => row.agent_id === "peer-30");
  assert.deepEqual(peer30?.execution, {lane: "released", active: true, managed_session_active: true});
  const serializedPacket = JSON.stringify(packet);
  assert.ok(!serializedPacket.includes("private-host-01"), "host metadata must not leak into observation packet");
  assert.ok(!serializedPacket.includes("secret-session-id-30"), "session id must not leak into observation packet");
  const compaction = packet.payload_compaction as Record<string, unknown>;
  assert.equal(compaction.schema_version, SUPERVISOR_OBSERVATION_COMPACTION_SCHEMA_VERSION);
  assert.equal(compaction.omitted_peer_count, 42);
  assert.equal(packet.decision_input_complete, false);

  const serializedBytes = JSON.stringify(packet).length;
  assert.ok(serializedBytes < 12_000, `expected O(1) supervisor observation packet at 50 peers, got ${serializedBytes} bytes`);

  const renderedObs = renderSupervisorObservationMarkdown(packet);
  assert.match(renderedObs, /\+42` additional peer\(s\) omitted/);

  const promptPayload = buildSupervisorPrompt("goal-large-fleet", "ACTIVE_GOAL_STATE.md", supervisor);
  const renderedPrompt = renderSupervisorPromptMarkdown(promptPayload);
  assert.match(
    renderedPrompt,
    new RegExp(`\\(\\+${50 - MAX_SUPERVISOR_PROMPT_LISTED_PEERS} more\\)`),
  );

  const missingAll = buildSupervisorObservationPacket("goal-large-fleet", supervisor, {ok: true}, {});
  assert.equal((missingAll.warnings as unknown[]).length, MAX_SUPERVISOR_OBSERVATION_WARNINGS);
  assert.equal(missingAll.decision_input_complete, false);
  assert.ok(((missingAll.payload_compaction as Record<string, unknown>).omitted_warning_count as number) > 50);
  const missingFleet = missingAll.peer_fleet_summary as Record<string, unknown>;
  assert.equal(missingFleet.active_execution_peer_count, 0);
  assert.equal(missingFleet.unknown_liveness_peer_count, 50);
  assert.equal(missingFleet.no_active_execution_observed, false);
  assert.equal(missingFleet.observation_consistency, "best_effort_per_peer_scan");
  assert.equal("safe_for_host_restart" in missingFleet, false);
});

test("buildSupervisorObservationPacket preserves observed peers and separates off-page rows from truly missing peers on paginated projections", () => {
  const peers = Array.from({length: 50}, (_, index) => `agent-${String(index + 1).padStart(2, "0")}`);
  const supervisor = {agent_id: "agent-00", supervised_agents: peers};
  // Simulate a single 24-row management projection page covering agent-00..agent-24
  // where agent-05 is genuinely missing inside the loaded page and agent-25..agent-50 are off-page.
  const loadedAgents: Array<Record<string, unknown>> = [{agent_id: "agent-00", state: "ready"}];
  for (let index = 1; index <= 24; index += 1) {
    if (index === 5) continue;
    const agentId = `agent-${String(index).padStart(2, "0")}`;
    loadedAgents.push(
      index === 12
        ? {agent_id: agentId, state: "executing", current_todo: {todo_id: "todo-12", title: "Active peer"}}
        : {agent_id: agentId, state: "ready"},
    );
  }
  const evidenceLogs: Record<string, {ok: boolean; ledger_count: number; matched_count: number; truncated: boolean; ledger: Array<Record<string, unknown>>}> = {};
  for (const peerId of peers) {
    evidenceLogs[peerId] = {ok: true, ledger_count: 1, matched_count: 1, truncated: false, ledger: []};
  }

  const packet = buildSupervisorObservationPacket(
    "goal-paginated",
    supervisor,
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-paginated", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-12T10:00:00Z",
        source_summary: {registered_agent_count: 51, projected_agent_count: loadedAgents.length},
        agents: loadedAgents,
      },
    },
    evidenceLogs,
  );

  const visiblePeers = packet.peers as Array<Record<string, unknown>>;
  assert.equal(visiblePeers.length, MAX_SUPERVISOR_OBSERVATION_PEERS);
  // agent-05 is genuinely missing within the loaded page (tier 0), agent-12 is active (tier 1),
  // and the remaining 6 slots stay populated by observed ready peers — zero off-page placeholders.
  assert.equal(visiblePeers[0].agent_id, "agent-05");
  assert.equal(visiblePeers[0].state, "unknown");
  assert.equal(visiblePeers[1].agent_id, "agent-12");
  assert.equal(visiblePeers[1].state, "executing");
  assert.ok(
    visiblePeers.slice(1).every((row) => row.state !== "unknown" && row.state !== "not_loaded"),
    `expected observed peers to retain visible slots, got ${JSON.stringify(visiblePeers.map((r) => [r.agent_id, r.state]))}`,
  );
  const fleet = packet.peer_fleet_summary as Record<string, unknown>;
  assert.equal(fleet.total_supervised_count, 50);
  assert.equal(fleet.visible_peer_count, MAX_SUPERVISOR_OBSERVATION_PEERS);
  assert.equal(fleet.omitted_peer_count, 42);
  assert.equal(fleet.distressed_peer_count, 1);
  assert.equal(fleet.unloaded_peer_count, 26);
  assert.equal(fleet.next_cursor, "agent-24");
  const warnings = packet.warnings as string[];
  assert.ok(warnings.includes("missing_agent_status:agent-05"));
  assert.ok(warnings.includes("projection_page_truncated:26:after=agent-24"));
  assert.ok(!warnings.includes("missing_agent_status:agent-25"));
  const compaction = packet.payload_compaction as Record<string, unknown>;
  const digest0 = compaction.peer_order_digest as string;
  assert.equal(typeof digest0, "string");
  assert.equal(digest0.length, 16);
  assert.equal(
    compaction.full_detail_cold_path,
    `supervisor-observe --goal-id goal-paginated --agent-id agent-00 --peer-offset 8 --peer-order-digest ${digest0}`,
  );
  assert.equal(compaction.peer_offset, 0);
  assert.equal(compaction.next_peer_offset, 8);
  assert.equal(compaction.has_more_peers, true);

  // Second page advances offset while keeping the exact same supervisor scope and O(1) slice size.
  const page2 = buildSupervisorObservationPacket("goal-paginated", supervisor, {
    ok: true,
    attention_queue: {items: [{goal_id: "goal-paginated", status: "active", waiting_on: "none"}]},
    agent_management_projection: {
      generated_at: "2026-12-13T00:00:00Z",
      source_summary: {registered_agent_count: 51, projected_agent_count: 24},
      agents: loadedAgents,
    },
  }, evidenceLogs, 8, digest0);
  assert.equal((page2.peers as unknown[]).length, MAX_SUPERVISOR_OBSERVATION_PEERS);
  const page2Compaction = page2.payload_compaction as Record<string, unknown>;
  assert.equal(page2Compaction.peer_offset, 8);
  assert.equal(page2Compaction.next_peer_offset, 16);
  assert.equal(
    page2Compaction.full_detail_cold_path,
    `supervisor-observe --goal-id goal-paginated --agent-id agent-00 --peer-offset 16 --peer-order-digest ${digest0}`,
  );

  // Missing or mismatched peer_order_digest when peer_offset > 0 must fail closed and require restart from offset 0.
  assert.throws(
    () => buildSupervisorObservationPacket("goal-paginated", supervisor, {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-paginated", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-13T00:00:00Z",
        source_summary: {registered_agent_count: 51, projected_agent_count: 24},
        agents: loadedAgents,
      },
    }, evidenceLogs, 8),
    /peer_order_digest is required/,
  );
  assert.throws(
    () => buildSupervisorObservationPacket("goal-paginated", supervisor, {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-paginated", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-13T00:00:00Z",
        source_summary: {registered_agent_count: 51, projected_agent_count: 24},
        agents: loadedAgents,
      },
    }, evidenceLogs, 8, "0000000000000000"),
    /peer_order_changed/,
  );
});

test("buildSupervisorObservationPacket counts live lane and delegation_worker_active peers as active and blocks restart", () => {
  const supervisor = {agent_id: "supervisor-0", supervised_agents: ["peer-live", "peer-deleg", "peer-idle"]};
  const logs = {
    "peer-live": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
    "peer-deleg": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
    "peer-idle": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
  };
  const packet = buildSupervisorObservationPacket(
    "goal-liveness",
    supervisor,
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-liveness", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-13T00:00:00Z",
        agents: [
          {agent_id: "peer-live", state: "executing", execution: {lane: "live"}},
          {agent_id: "peer-deleg", state: "executing", execution: {lane: "absent", delegation_worker_active: true}},
          {agent_id: "peer-idle", state: "registered", execution: {lane: "absent"}},
        ],
      },
    },
    logs,
  );
  const fleet = packet.peer_fleet_summary as Record<string, unknown>;
  assert.equal(fleet.active_execution_peer_count, 2);
  assert.equal(fleet.managed_session_active_count, 0);
  assert.equal(fleet.no_active_execution_observed, false);
  assert.equal("safe_for_host_restart" in fleet, false);
  const peers = packet.peers as Array<Record<string, unknown>>;
  assert.deepEqual(peers.find((r) => r.agent_id === "peer-live")?.execution, {
    lane: "live",
    active: true,
    managed_session_active: false,
  });
  assert.deepEqual(peers.find((r) => r.agent_id === "peer-deleg")?.execution, {
    lane: "absent",
    active: true,
    managed_session_active: false,
    delegation_worker_active: true,
  });

  // Unknown liveness (unreadable / foreign_host lane) keeps active_execution_peer_count factual (0)
  // while keeping no_active_execution_observed false and withholding host restart advice.
  const unknownPkt = buildSupervisorObservationPacket(
    "goal-liveness-unknown",
    {agent_id: "supervisor-0", supervised_agents: ["peer-unreadable", "peer-idle"]},
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-liveness-unknown", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-13T00:00:00Z",
        agents: [
          {agent_id: "peer-unreadable", state: "unknown", execution: {lane: "unreadable"}},
          {agent_id: "peer-idle", state: "registered", execution: {lane: "absent"}},
        ],
      },
    },
    {
      "peer-unreadable": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
      "peer-idle": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
    },
  );
  const unknownFleet = unknownPkt.peer_fleet_summary as Record<string, unknown>;
  assert.equal(unknownFleet.active_execution_peer_count, 0);
  assert.equal(unknownFleet.unknown_liveness_peer_count, 1);
  assert.equal(unknownFleet.no_active_execution_observed, false);
  assert.equal("safe_for_host_restart" in unknownFleet, false);

  // Unobserved execution (missing, null, or empty object without lane) must count as unknown
  // before applying display defaults, while an explicit observed idle lane remains safe.
  const unobservedPkt = buildSupervisorObservationPacket(
    "goal-liveness-unobserved",
    {agent_id: "supervisor-0", supervised_agents: ["peer-missing", "peer-null", "peer-empty", "peer-idle"]},
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-liveness-unobserved", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-14T00:00:00Z",
        agents: [
          {agent_id: "peer-missing", state: "registered"},
          {agent_id: "peer-null", state: "registered", execution: null},
          {agent_id: "peer-empty", state: "registered", execution: {}},
          {agent_id: "peer-idle", state: "registered", execution: {lane: "absent"}},
        ],
      },
    },
    {
      "peer-missing": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
      "peer-null": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
      "peer-empty": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
      "peer-idle": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []},
    },
  );
  const unobservedFleet = unobservedPkt.peer_fleet_summary as Record<string, unknown>;
  assert.equal(unobservedFleet.active_execution_peer_count, 0);
  assert.equal(unobservedFleet.unknown_liveness_peer_count, 3);
  assert.equal(unobservedFleet.no_active_execution_observed, false);
  assert.equal("safe_for_host_restart" in unobservedFleet, false);

  const idleOnlyPkt = buildSupervisorObservationPacket(
    "goal-liveness-idle",
    {agent_id: "supervisor-0", supervised_agents: ["peer-idle"]},
    {
      ok: true,
      attention_queue: {items: [{goal_id: "goal-liveness-idle", status: "active", waiting_on: "none"}]},
      agent_management_projection: {
        generated_at: "2026-12-14T00:00:00Z",
        agents: [{agent_id: "peer-idle", state: "registered", execution: {lane: "absent"}}],
      },
    },
    {"peer-idle": {ok: true, ledger_count: 0, matched_count: 0, truncated: false, ledger: []}},
  );
  const idleOnlyFleet = idleOnlyPkt.peer_fleet_summary as Record<string, unknown>;
  assert.equal(idleOnlyFleet.active_execution_peer_count, 0);
  assert.equal(idleOnlyFleet.unknown_liveness_peer_count, 0);
  assert.equal(idleOnlyFleet.no_active_execution_observed, true);
  assert.equal(idleOnlyFleet.observation_consistency, "best_effort_per_peer_scan");
  assert.equal("safe_for_host_restart" in idleOnlyFleet, false);
});
