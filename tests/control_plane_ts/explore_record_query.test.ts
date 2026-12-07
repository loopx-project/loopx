import assert from "node:assert/strict";
import test from "node:test";
import {
  collectResearchStatuses,
  exportResearchRecords,
  researchRecordSnapshot,
  searchResearchRecords,
  validResearchDate,
  validResearchDateRange,
} from "../../loopx/control_plane/presentation/explore_record_query.ts";
import type { ExploreHistoryEvent } from "../../loopx/control_plane/presentation/explore_history.ts";

function makeEvent(patch: Partial<ExploreHistoryEvent>): ExploreHistoryEvent {
  return {
    schema_version: "loopx_explore_result_event_v0",
    event_id: "evt-1",
    goal_id: "goal-alpha",
    event_kind: "finding",
    result_id: "res-1",
    recorded_at: "2026-12-05T08:00:00Z",
    title: "Baseline arm",
    summary: "Measured latency under steady load",
    status: "confirmed",
    node_kind: "finding",
    blocked_reason: "",
    parent_id: "",
    node_id: "node-1",
    from_node: "",
    to_node: "",
    edge_type: "",
    agent_id: "researcher-1",
    run_id: "run-1",
    evidence_refs: ["ev://bench/001"],
    supersedes: "",
    confidence: 0.9,
    ...patch,
  };
}

test("validResearchDate and validResearchDateRange enforce strict calendar dates and ordering", () => {
  assert.equal(validResearchDate(""), true);
  assert.equal(validResearchDate("2026-12-07"), true);
  assert.equal(validResearchDate("2026-02-29"), false);
  assert.equal(validResearchDate("2026-12-7"), false);
  assert.equal(validResearchDateRange({ from: "2026-12-05", to: "2026-12-07" }), true);
  assert.equal(validResearchDateRange({ from: "2026-12-07", to: "2026-12-05" }), false);
});

test("searchResearchRecords supports literal case-insensitive AND tokens, status, and UTC offset date bounds", () => {
  const events: ExploreHistoryEvent[] = [
    makeEvent({
      event_id: "evt-tz-utc-dec05",
      recorded_at: "2026-12-06T01:30:00+08:00", // 2026-12-05T17:30:00Z
      title: "Cache Warmup Arm",
      summary: "Reduced tail latency by 18%",
      status: "confirmed",
      evidence_refs: ["ev://cache/v2"],
    }),
    makeEvent({
      event_id: "evt-dec07-blocked",
      recorded_at: "2026-12-07T02:00:00Z",
      title: "Sparse Index Arm",
      summary: "Timed out waiting for fixture",
      blocked_reason: "fixture unavailable",
      status: "blocked",
      agent_id: "researcher-2",
    }),
    makeEvent({
      event_id: "evt-bad-offset",
      recorded_at: "2026-12-05T10:00:00+25:00", // invalid timezone offset rejected
      title: "Bad Offset Arm",
      status: "confirmed",
    }),
  ];

  // Literal case-insensitive AND across title + evidence_refs
  const tokenHits = searchResearchRecords(events, "warmup EV://CACHE/V2");
  assert.deepEqual(tokenHits.map(e => e.event_id), ["evt-tz-utc-dec05"]);

  // Status + blocked_reason match
  const blockedHits = searchResearchRecords(events, "fixture", "blocked");
  assert.deepEqual(blockedHits.map(e => e.event_id), ["evt-dec07-blocked"]);

  // UTC calendar day conversion includes +08:00 timestamp landing on 2026-12-05 UTC and excludes invalid offset
  const dec05Hits = searchResearchRecords(events, "", "", undefined, { from: "2026-12-05", to: "2026-12-05" });
  assert.deepEqual(dec05Hits.map(e => e.event_id), ["evt-tz-utc-dec05"]);

  // Invalid date range fails closed to empty array
  assert.deepEqual(
    searchResearchRecords(events, "", "", undefined, { from: "2026-12-08", to: "2026-12-05" }),
    [],
  );

  // Distinct sorted statuses
  assert.deepEqual(collectResearchStatuses(events), ["blocked", "confirmed"]);
});

test("researchRecordSnapshot and exportResearchRecords preserve canonical records and reject Goal mismatch", () => {
  const events: ExploreHistoryEvent[] = [
    makeEvent({ event_id: "evt-1", title: "Arm A", status: "confirmed", recorded_at: "2026-12-05T12:00:00Z" }),
    makeEvent({ event_id: "evt-2", title: "Arm B", status: "refuted", recorded_at: "2026-12-06T12:00:00Z" }),
  ];
  const snapshot = researchRecordSnapshot({
    goalId: "goal-alpha",
    events,
    query: "arm",
    status: "confirmed",
    from: "2026-12-05",
    to: "2026-12-05",
    complete: false,
    stale: true,
    exportedAt: "2026-12-07T08:40:00Z",
  });
  assert.equal(snapshot.goal_id, "goal-alpha");
  assert.equal(snapshot.exported_at, "2026-12-07T08:40:00Z");
  assert.deepEqual(snapshot.filters, { query: "arm", status: "confirmed", from: "2026-12-05", to: "2026-12-05" });
  assert.deepEqual(snapshot.coverage, {
    loaded_records: 2,
    exported_records: 1,
    history_complete: false,
    refresh_failed: true,
  });
  assert.deepEqual(snapshot.records.map(r => r.event_id), ["evt-1"]);

  const json = exportResearchRecords({
    goalId: "goal-alpha",
    events,
    query: "",
    status: "",
    complete: true,
    stale: false,
    exportedAt: "2026-12-07T08:40:00Z",
  });
  assert.equal(json.endsWith("\n"), true);
  assert.equal(JSON.parse(json).records.length, 2);

  // Goal mismatch fails closed
  assert.throws(
    () => researchRecordSnapshot({
      goalId: "goal-alpha",
      events: [makeEvent({ goal_id: "goal-other" })],
      query: "",
      status: "",
      complete: true,
      stale: false,
      exportedAt: "2026-12-07T08:40:00Z",
    }),
    /Goal mismatch/,
  );
});
