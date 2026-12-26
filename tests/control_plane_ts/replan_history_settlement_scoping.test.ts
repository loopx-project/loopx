/** Window scoping and short-circuit invariants for projectSettledReplanHistory. */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { appendFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { settlementIdentity } from "../../loopx/control_plane/effect_program.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import { SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA } from "../../loopx/control_plane/quota/side_effect_free_turn_archival_record.ts";
import { requireJsonObject } from "../../loopx/control_plane/runtime_decode.ts";
import { projectSettledReplanHistory } from "../../loopx/control_plane/work_items/replan_history_settlement.ts";

const GOAL_ID = "goal-scoping";
const AGENT_ID = "agent-a";
const TODO_ID = "todo_scoping";

async function createSettledTurnFixture(
  turns: readonly string[],
  {
    corruptRollout = false,
    corruptIndex = false,
    malformedPreparedLeaseTurns = [],
    progress = false,
  }: {
    corruptRollout?: boolean;
    corruptIndex?: boolean;
    malformedPreparedLeaseTurns?: readonly string[];
    progress?: boolean;
  } = {},
): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), "replan-history-scoping-"));
  const goalDir = join(root, "goals", GOAL_ID);
  const runsDir = join(goalDir, "runs");
  await mkdir(runsDir, { recursive: true });
  const rolloutLines: string[] = [];
  const indexLines: string[] = [];
  const malformedLeaseSet = new Set(malformedPreparedLeaseTurns);
  for (const turnId of turns) {
    const id = settlementIdentity({
      goal_id: GOAL_ID,
      agent_id: AGENT_ID,
      todo_id: TODO_ID,
      turn_instance_id: turnId,
    });
    const shouldRunDetails: Record<string, unknown> = {
      todo_id: TODO_ID,
      settlement_effect_id: id.effect_id,
    };
    if (malformedLeaseSet.has(turnId)) {
      shouldRunDetails.prepared_lease_required = false;
    }
    rolloutLines.push(
      JSON.stringify({
        schema_version: "loopx_rollout_event_v0",
        event_id: `should-run-${turnId}`,
        event_kind: "quota_should_run",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: turnId,
        details: shouldRunDetails,
      }),
      JSON.stringify({
        schema_version: "loopx_rollout_event_v0",
        event_id: `refresh-${turnId}`,
        event_kind: "refresh_state",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: turnId,
        details: { todo_id: TODO_ID, settlement_effect_id: id.effect_id },
      }),
      JSON.stringify({
        schema_version: "loopx_rollout_event_v0",
        event_id: `spend-${turnId}`,
        event_kind: "quota_spend",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: turnId,
        details: { settlement_effect_id: id.effect_id },
      }),
      ...(progress ? [] : [JSON.stringify({
        schema_version: "loopx_rollout_event_v0",
        event_id: `complete-${turnId}`,
        event_kind: "todo_complete",
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        run_id: turnId,
        details: { settlement_effect_id: id.effect_id, no_followup: false },
      })]),
    );
    indexLines.push(
      JSON.stringify({
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        todo_id: TODO_ID,
        turn_instance_id: turnId,
        classification: "state_refreshed",
        delivery_outcome: "outcome_progress",
        ...(progress ? {vision_checkpoint: {
          schema_version: "vision_checkpoint_v0", agent_id: AGENT_ID, satisfied: true,
          delivery_boundary: "in_flight_continuation", triggers: [{kind: "in_flight_continuation", todo_id: TODO_ID}],
        }} : {}),
        settlement_identity: id,
      }),
      JSON.stringify({
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        todo_id: TODO_ID,
        turn_instance_id: turnId,
        classification: "quota_slot_spent",
        settlement_identity: id,
      }),
    );
  }
  if (corruptRollout) {
    rolloutLines.push("{not-json");
  }
  if (corruptIndex) {
    indexLines.push("{not-json");
  }
  await writeFile(
    join(goalDir, "rollout-event-log.jsonl"),
    rolloutLines.map((l) => l + "\n").join(""),
  );
  await writeFile(
    join(runsDir, "index.jsonl"),
    indexLines.map((l) => l + "\n").join(""),
  );
  return root;
}

function makeRunRow(
  turnId: string,
  n: number,
  {
    ack = false,
    progress = false,
    agent = AGENT_ID,
  }: { ack?: boolean; progress?: boolean; agent?: string } = {},
) {
  return {
    agent_id: agent,
    public_agent_id: agent,
    monitor_agent_id: agent,
    turn_id: turnId,
    classification: "state_refreshed",
    generated_at: `2026-11-29T00:00:${String(n).padStart(2, "0")}Z`,
    observed_at: n,
    accepted_ack: ack,
    progress: progress
      ? {
          schema_version: "typed_progress_observation_v0",
          result_class: "unchanged",
          fingerprint: "same-fingerprint",
        }
      : null,
    monitor: {},
  };
}

function makeRequest(
  root: string,
  runs: readonly Record<string, unknown>[],
  options: {
    operation?: string;
    agentId?: string | null;
    periodicThreshold?: number;
    tolerate?: boolean | undefined;
  } = {},
) {
  const {
    operation = "all",
    agentId = AGENT_ID,
    periodicThreshold = 2,
  } = options;
  const hasTolerate = Object.hasOwn(options, "tolerate");
  const tolerate = hasTolerate ? options.tolerate : true;
  return {
    schema_version: "replan_history_request_v0",
    operation,
    agent_id: agentId,
    monitor_agent_id: AGENT_ID,
    neutral_classifications: [],
    stall_threshold: 2,
    periodic_threshold: periodicThreshold,
    monitor_threshold: 6,
    streak_threshold: 5,
    monitor_schema: "dead_monitor_repeat_v0",
    todos: { monitors: [], advancements: [], resume: null },
    settlement_source: {
      runtime_root: root,
      goal_id: GOAL_ID,
      ...(tolerate === undefined ? {} : { tolerate_malformed_history: tolerate }),
    },
    runs,
  };
}

function assertMalformedSettlementState(err: unknown): boolean {
  assert.ok(err instanceof EffectRuntimeRequestError, `expected EffectRuntimeRequestError, got ${String(err)}`);
  assert.equal(err.code, "malformed_settlement_state");
  assert.match(err.message, /settlement readback line \d+ is malformed/);
  return true;
}

function assertMalformedTurnReadinessRequirement(err: unknown): boolean {
  assert.ok(err instanceof EffectRuntimeRequestError, `expected EffectRuntimeRequestError, got ${String(err)}`);
  assert.equal(err.code, "malformed_settlement_state");
  assert.match(err.message, /Turn readiness requirement is malformed/);
  return true;
}

test("non-periodic and fired progress paths skip rollout/index IO under tolerant mode", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2"], {
    corruptRollout: true,
    corruptIndex: true,
  });
  try {
    const runs = [
      makeRunRow("t-2", 2, { progress: true }),
      makeRunRow("t-1", 1, { progress: true }),
    ];
    for (const operation of ["progress", "all"]) {
      const res = await projectSettledReplanHistory(
        makeRequest(root, runs, { operation, tolerate: true }),
      );
      const trigger = requireJsonObject(res.trigger, "trigger");
      assert.equal(trigger.kind, "typed_progress_repeat");
      assert.equal(trigger.run_count, 2);
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("post-ACK window scoping prevents reading old pre-ACK turns under tolerant mode", async () => {
  const root = await createSettledTurnFixture(["t-old-1", "t-old-2", "t-new-1"], {
    corruptIndex: true,
  });
  try {
    // Only 1 run after ACK while periodic_threshold=2 -> cannot trigger and
    // skips reading the corrupted runs/index.jsonl in tolerant mode.
    const runs = [
      makeRunRow("t-new-1", 4),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];
    const below = await projectSettledReplanHistory(
      makeRequest(root, runs, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(below.trigger, null);

    // Same post-ACK window still respects strict mode and rejects corrupted index/log.
    await assert.rejects(
      projectSettledReplanHistory(
        makeRequest(root, runs, { operation: "periodic", periodicThreshold: 2, tolerate: false }),
      ),
      assertMalformedSettlementState,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("strict mode preserves malformed rollout/peer errors and triggers exact periodic_review_due", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2"]);
  try {
    const runs = [makeRunRow("t-2", 2), makeRunRow("t-1", 1)];
    const ok = await projectSettledReplanHistory(
      makeRequest(root, runs, { operation: "periodic", periodicThreshold: 2, tolerate: false }),
    );
    const trigger = requireJsonObject(ok.trigger, "trigger");
    assert.equal(trigger.kind, "periodic_review_due");
    assert.equal(trigger.single_todo_id, TODO_ID);
    assert.equal(trigger.run_count, 2);

    // Malformed rollout event must still fail in strict mode even on prePeriodicDone=true.
    await appendFile(
      join(root, "goals", GOAL_ID, "rollout-event-log.jsonl"),
      "{broken-line\n",
    );
    await assert.rejects(
      projectSettledReplanHistory(
        makeRequest(root, [
          makeRunRow("t-2", 2, { progress: true }),
          makeRunRow("t-1", 1, { progress: true }),
        ], { operation: "progress", tolerate: false }),
      ),
      assertMalformedSettlementState,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("strict mode rejects corrupted run index on all early-return branches while tolerant mode keeps fast path", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2"], {
    corruptRollout: false,
    corruptIndex: true,
  });
  try {
    const progressRuns = [
      makeRunRow("t-2", 2, { progress: true }),
      makeRunRow("t-1", 1, { progress: true }),
    ];
    const postAckEmptyRuns = [
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    const postAckUnadmittedRuns = [
      makeRunRow("t-unadmitted", 4),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];

    // Strict mode (both explicit false and omitted default) MUST reject the
    // corrupted runs/index.jsonl on all three early-return branches:
    // 1. operation="progress"
    // 2. operation="all" with pre-periodic progress hit
    // 3. operation="periodic" with empty post-ACK window (and unadmitted post-ACK window)
    for (const tolerate of [false, undefined] as const) {
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, progressRuns, { operation: "progress", tolerate }),
        ),
        assertMalformedSettlementState,
        `strict (tolerate=${String(tolerate)}) progress must reject malformed run index`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, progressRuns, { operation: "all", tolerate }),
        ),
        assertMalformedSettlementState,
        `strict (tolerate=${String(tolerate)}) all early-exit must reject malformed run index`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, postAckEmptyRuns, { operation: "periodic", periodicThreshold: 2, tolerate }),
        ),
        assertMalformedSettlementState,
        `strict (tolerate=${String(tolerate)}) post-ACK empty periodic must reject malformed run index`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, postAckUnadmittedRuns, { operation: "periodic", periodicThreshold: 2, tolerate }),
        ),
        assertMalformedSettlementState,
        `strict (tolerate=${String(tolerate)}) unadmitted post-ACK periodic must reject malformed run index`,
      );
    }

    // Tolerant mode on the exact same corrupted fixture preserves all early-return speedups.
    const tolerantProgress = await projectSettledReplanHistory(
      makeRequest(root, progressRuns, { operation: "progress", tolerate: true }),
    );
    assert.equal(requireJsonObject(tolerantProgress.trigger, "trigger").kind, "typed_progress_repeat");
    assert.equal(requireJsonObject(tolerantProgress.trigger, "trigger").run_count, 2);

    const tolerantAll = await projectSettledReplanHistory(
      makeRequest(root, progressRuns, { operation: "all", tolerate: true }),
    );
    assert.equal(requireJsonObject(tolerantAll.trigger, "trigger").kind, "typed_progress_repeat");
    assert.equal(requireJsonObject(tolerantAll.trigger, "trigger").run_count, 2);

    const tolerantPostAckEmpty = await projectSettledReplanHistory(
      makeRequest(root, postAckEmptyRuns, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(tolerantPostAckEmpty.trigger, null);

    const tolerantPostAckUnadmitted = await projectSettledReplanHistory(
      makeRequest(root, postAckUnadmittedRuns, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(tolerantPostAckUnadmitted.trigger, null);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("strict mode succeeds with exact triggers on clean run index across all early-return branches", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2"]);
  try {
    const progressRuns = [
      makeRunRow("t-2", 2, { progress: true }),
      makeRunRow("t-1", 1, { progress: true }),
    ];
    const postAckEmptyRuns = [
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];

    for (const operation of ["progress", "all"] as const) {
      const res = await projectSettledReplanHistory(
        makeRequest(root, progressRuns, { operation, tolerate: false }),
      );
      const trigger = requireJsonObject(res.trigger, "trigger");
      assert.equal(trigger.kind, "typed_progress_repeat");
      assert.equal(trigger.run_count, 2);
    }

    const periodicEmpty = await projectSettledReplanHistory(
      makeRequest(root, postAckEmptyRuns, { operation: "periodic", periodicThreshold: 2, tolerate: false }),
    );
    assert.equal(periodicEmpty.trigger, null);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("strict mode preserves per-turn settlement readback validation on prepared_lease_required=false across all paths while tolerant keeps fast path", async () => {
  const root = await createSettledTurnFixture(["t-old-1", "t-old-2", "t-new-1", "t-new-2"], {
    malformedPreparedLeaseTurns: ["t-old-1"],
  });
  try {
    const progressRuns = [
      makeRunRow("t-old-2", 2, { progress: true }),
      makeRunRow("t-old-1", 1, { progress: true }),
    ];
    const postAckEmptyRuns = [
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];
    const postAckSettledWithMalformedPreAckRuns = [
      makeRunRow("t-new-2", 5),
      makeRunRow("t-new-1", 4),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];

    // Under strict mode (both explicit false and omitted default), a valid-JSON
    // matching admission receipt with prepared_lease_required=false MUST fail
    // with malformed_settlement_state ("Turn readiness requirement is malformed")
    // across progress, all (with pre-periodic progress hit), post-ACK-empty
    // periodic, AND post-ACK-populated periodic (pre-ACK row still validated).
    for (const tolerate of [false, undefined] as const) {
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, progressRuns, { operation: "progress", tolerate }),
        ),
        assertMalformedTurnReadinessRequirement,
        `strict (tolerate=${String(tolerate)}) progress must validate per-turn admission receipt`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, progressRuns, { operation: "all", tolerate }),
        ),
        assertMalformedTurnReadinessRequirement,
        `strict (tolerate=${String(tolerate)}) all early-exit must validate per-turn admission receipt`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, postAckEmptyRuns, { operation: "periodic", periodicThreshold: 2, tolerate }),
        ),
        assertMalformedTurnReadinessRequirement,
        `strict (tolerate=${String(tolerate)}) post-ACK-empty periodic must validate per-turn admission receipt`,
      );
      await assert.rejects(
        projectSettledReplanHistory(
          makeRequest(root, postAckSettledWithMalformedPreAckRuns, {
            operation: "periodic",
            periodicThreshold: 2,
            tolerate,
          }),
        ),
        assertMalformedTurnReadinessRequirement,
        `strict (tolerate=${String(tolerate)}) periodic with malformed pre-ACK turn must validate full scoped history`,
      );
    }

    // Under tolerant mode on the exact same fixture, fast-path early returns and
    // post-ACK window scoping still skip the pre-ACK / pre-periodic malformed receipt.
    const tolerantProgress = await projectSettledReplanHistory(
      makeRequest(root, progressRuns, { operation: "progress", tolerate: true }),
    );
    assert.equal(requireJsonObject(tolerantProgress.trigger, "trigger").kind, "typed_progress_repeat");
    assert.equal(requireJsonObject(tolerantProgress.trigger, "trigger").run_count, 2);

    const tolerantAll = await projectSettledReplanHistory(
      makeRequest(root, progressRuns, { operation: "all", tolerate: true }),
    );
    assert.equal(requireJsonObject(tolerantAll.trigger, "trigger").kind, "typed_progress_repeat");
    assert.equal(requireJsonObject(tolerantAll.trigger, "trigger").run_count, 2);

    const tolerantPostAckEmpty = await projectSettledReplanHistory(
      makeRequest(root, postAckEmptyRuns, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(tolerantPostAckEmpty.trigger, null);

    const tolerantPostAckPopulated = await projectSettledReplanHistory(
      makeRequest(root, postAckSettledWithMalformedPreAckRuns, {
        operation: "periodic",
        periodicThreshold: 2,
        tolerate: true,
      }),
    );
    const tolerantPeriodicTrigger = requireJsonObject(tolerantPostAckPopulated.trigger, "trigger");
    assert.equal(tolerantPeriodicTrigger.kind, "periodic_review_due");
    assert.equal(tolerantPeriodicTrigger.run_count, 2);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("clean settled histories trigger identically across progress, periodic, and all in strict and tolerant modes", async () => {
  const root = await createSettledTurnFixture(["t-old-1", "t-old-2", "t-new-1", "t-new-2"]);
  try {
    const progressRuns = [
      makeRunRow("t-new-2", 5, { progress: true }),
      makeRunRow("t-new-1", 4, { progress: true }),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];
    const postAckBelowThresholdRuns = [
      makeRunRow("t-new-1", 4),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];
    const postAckAtThresholdRuns = [
      makeRunRow("t-new-2", 5),
      makeRunRow("t-new-1", 4),
      makeRunRow("t-ack", 3, { ack: true }),
      makeRunRow("t-old-2", 2),
      makeRunRow("t-old-1", 1),
    ];

    const scenarios: readonly {
      name: string;
      operation: string;
      runs: readonly Record<string, unknown>[];
      expectedKind: string | null;
    }[] = [
      { name: "progress", operation: "progress", runs: progressRuns, expectedKind: "typed_progress_repeat" },
      { name: "all-progress", operation: "all", runs: progressRuns, expectedKind: "typed_progress_repeat" },
      { name: "periodic-below-post-ack", operation: "periodic", runs: postAckBelowThresholdRuns, expectedKind: null },
      { name: "all-below-post-ack", operation: "all", runs: postAckBelowThresholdRuns, expectedKind: null },
      { name: "periodic-at-post-ack", operation: "periodic", runs: postAckAtThresholdRuns, expectedKind: "periodic_review_due" },
      { name: "all-periodic-at-post-ack", operation: "all", runs: postAckAtThresholdRuns, expectedKind: "periodic_review_due" },
    ];

    for (const scenario of scenarios) {
      const strictFalse = await projectSettledReplanHistory(
        makeRequest(root, scenario.runs, {
          operation: scenario.operation,
          periodicThreshold: 2,
          tolerate: false,
        }),
      );
      const strictDefault = await projectSettledReplanHistory(
        makeRequest(root, scenario.runs, {
          operation: scenario.operation,
          periodicThreshold: 2,
          tolerate: undefined,
        }),
      );
      const tolerant = await projectSettledReplanHistory(
        makeRequest(root, scenario.runs, {
          operation: scenario.operation,
          periodicThreshold: 2,
          tolerate: true,
        }),
      );

      assert.deepEqual(strictFalse, tolerant, `${scenario.name}: strict(false) vs tolerant mismatch`);
      assert.deepEqual(strictDefault, tolerant, `${scenario.name}: strict(default) vs tolerant mismatch`);
      if (scenario.expectedKind === null) {
        assert.equal(strictFalse.trigger, null, `${scenario.name}: expected null trigger`);
      } else {
        assert.equal(
          requireJsonObject(strictFalse.trigger, "trigger").kind,
          scenario.expectedKind,
          `${scenario.name}: expected ${scenario.expectedKind}`,
        );
      }
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("excludes side-effect-free Turn archivals from periodic settled-work counts", async () => {
  const archivedTurns = ["t-arch-1", "t-arch-2"];
  const root = await createSettledTurnFixture(["t-real-1", "t-real-2"]);
  try {
    const extraRolloutLines: string[] = [];
    const extraIndexLines: string[] = [];
    const archivedRuns: Record<string, unknown>[] = [];
    archivedTurns.forEach((turnId, idx) => {
      const id = settlementIdentity({
        goal_id: GOAL_ID,
        agent_id: AGENT_ID,
        todo_id: TODO_ID,
        turn_instance_id: turnId,
      });
      const observedAt = `2026-12-01T00:00:0${idx + 1}Z`;
      const archival = {
        schema_version: SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA,
        effect_id: id.effect_id,
        binding_kind: "todo",
        binding_id: TODO_ID,
        source: "turn_settlement",
        observed_at: observedAt,
        original_receipt_event_id: `should-run-${turnId}`,
        trigger: "explicit_archive",
        observation_fingerprint: createHash("sha256").update(turnId).digest("hex").slice(0, 16),
      };
      extraRolloutLines.push(
        JSON.stringify({
          schema_version: "loopx_rollout_event_v0",
          event_id: `should-run-${turnId}`,
          event_kind: "quota_should_run",
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          run_id: turnId,
          details: { todo_id: TODO_ID, settlement_effect_id: id.effect_id },
        }),
        JSON.stringify({
          schema_version: "loopx_rollout_event_v0",
          event_id: `refresh-${turnId}`,
          event_kind: "refresh_state",
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          run_id: turnId,
          details: { settlement_effect_id: id.effect_id, side_effect_free_turn_archival: archival },
        }),
      );
      extraIndexLines.push(
        JSON.stringify({
          generated_at: observedAt,
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          todo_id: TODO_ID,
          turn_instance_id: turnId,
          classification: "side_effect_free_turn_archived",
          delivery_outcome: "outcome_gap",
          delivery_batch_scale: "single_surface",
          delivery_boundary: "semantic_closeout",
          settlement_identity: id,
          blocked_retry: archival,
          side_effect_free_turn_archival: archival,
        }),
      );
      archivedRuns.unshift({
        agent_id: AGENT_ID,
        public_agent_id: AGENT_ID,
        monitor_agent_id: AGENT_ID,
        turn_id: turnId,
        classification: "side_effect_free_turn_archived",
        generated_at: observedAt,
        observed_at: idx + 10,
        accepted_ack: false,
        progress: null,
        monitor: {},
      });
    });
    await appendFile(
      join(root, "goals", GOAL_ID, "rollout-event-log.jsonl"),
      extraRolloutLines.map((l) => l + "\n").join(""),
    );
    await appendFile(
      join(root, "goals", GOAL_ID, "runs", "index.jsonl"),
      extraIndexLines.map((l) => l + "\n").join(""),
    );

    const archivedStrict = await projectSettledReplanHistory(
      makeRequest(root, archivedRuns, { operation: "periodic", periodicThreshold: 2, tolerate: false }),
    );
    const archivedTolerant = await projectSettledReplanHistory(
      makeRequest(root, archivedRuns, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(archivedStrict.trigger, null);
    assert.equal(archivedTolerant.trigger, null);

    // Control: genuine settled work Turns still trigger periodic_review_due.
    const realRuns = [
      makeRunRow("t-real-2", 2),
      makeRunRow("t-real-1", 1),
    ];
    const realStrict = await projectSettledReplanHistory(
      makeRequest(root, realRuns, { operation: "periodic", periodicThreshold: 2, tolerate: false }),
    );
    const realTolerant = await projectSettledReplanHistory(
      makeRequest(root, realRuns, { operation: "periodic", periodicThreshold: 2, tolerate: true }),
    );
    assert.equal(requireJsonObject(realStrict.trigger, "trigger").kind, "periodic_review_due");
    assert.equal(requireJsonObject(realTolerant.trigger, "trigger").kind, "periodic_review_due");
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("legacy managed progress hints cannot shorten Quota replan cadence", async () => {
  const end = "last-qualified-attempt";
  const root = await createSettledTurnFixture(["earlier", end], {progress: true});
  try {
    const id = settlementIdentity({goal_id: GOAL_ID, agent_id: AGENT_ID, todo_id: TODO_ID, turn_instance_id: end});
    const witness = {turn_instance_id: end, todo_id: TODO_ID, effect_id: id.effect_id};
    const runs = [makeRunRow(end, 3), makeRunRow("earlier", 2)];
    for (const tolerate of [true, false]) {
      const req = makeRequest(root, runs, {tolerate, periodicThreshold: 6});
      const project = async (overrides = {}) => (await projectSettledReplanHistory({
        ...req, bounded_progress: [witness], ...overrides,
      })).trigger;
      assert.equal(await project(), null);
      const due = requireJsonObject(await project({periodic_threshold: 2}), "replan");
      assert.equal(due.kind, "periodic_review_due");
      assert.equal(due.run_count, 2);
      assert.equal(due.threshold, 2);
      assert.equal(Object.hasOwn(due, "todo_id"), false);
      assert.equal(await project({bounded_progress: []}), null);
      for (const patch of [{turn_instance_id: "missing"}, {todo_id: "other"}, {effect_id: "other"}]) {
        assert.equal(await project({bounded_progress: [{...witness, ...patch}]}), null);
      }
      assert.equal(await project({runs: [makeRunRow("ack", 4, {ack: true}), ...runs]}), null);
      assert.equal(await project({agent_id: "peer"}), null);
      assert.equal(await project({operation: "progress"}), null);
      assert.equal(await project({settlement_source: undefined}), null);
      assert.deepEqual(await project({runs: [makeRunRow("ack", 5, {agent: "peer", ack: true}), ...runs]}), null);
      const older = settlementIdentity({goal_id: GOAL_ID, agent_id: AGENT_ID, todo_id: TODO_ID, turn_instance_id: "earlier"});
      const both = [{...witness, turn_instance_id: "earlier", effect_id: older.effect_id}, witness];
      assert.equal(await project({bounded_progress: both}), null);
      assert.equal(await project({bounded_progress: both, runs: [makeRunRow("ack", 4, {ack: true}), ...runs]}), null);
      const stalled = requireJsonObject(await project({
        runs: [makeRunRow(end, 3, {progress: true}), makeRunRow("earlier", 2, {progress: true})],
      }), "stall");
      assert.equal(stalled.kind, "typed_progress_repeat");
      const legacy = {settlement_source: {...req.settlement_source, checkpoints_only: true}};
      assert.equal(await project(legacy), null);
      const unbound = [makeRunRow("unbound", 4), runs[0]];
      assert.equal(await project({...legacy, runs: unbound, bounded_progress: [{...witness, turn_instance_id: "unbound"}]}), null);
      // Public-run cadence counts unbound records. An inapplicable proof cannot switch its units.
      const prior = {runs: unbound, periodic_threshold: 2, bounded_progress: []};
      assert.deepEqual(await project({...legacy, ...prior}), await project({...prior, settlement_source: undefined}));
      assert.equal(await project(prior), null);
    }
    const index = join(root, "goals", GOAL_ID, "runs", "index.jsonl");
    await writeFile(index, "");
    assert.equal((await projectSettledReplanHistory({
      ...makeRequest(root, runs, {periodicThreshold: 6}), bounded_progress: [witness],
    })).trigger, null, "a session alone is not a settlement");
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("tolerant and strict settlement modes agree on multi-window single-Todo streak counts", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2", "t-3", "t-4"]);
  try {
    const runs = [
      makeRunRow("t-4", 5),
      makeRunRow("t-3", 4),
      makeRunRow("ack-1", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    for (const tolerate of [true, false]) {
      const res = await projectSettledReplanHistory(
        makeRequest(root, runs, { operation: "periodic", periodicThreshold: 2, tolerate }),
      );
      const trigger = requireJsonObject(res.trigger, "trigger");
      assert.equal(trigger.kind, "periodic_review_due");
      assert.equal(trigger.single_todo_id, TODO_ID);
      assert.equal(trigger.run_count, 2);
      assert.equal(trigger.single_todo_consecutive_turns, 4);
      assert.equal(trigger.single_todo_review_windows, 2);
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("tolerant and strict settlement modes preserve multi-window streak across a settled todo-less autonomous replan ACK", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2", "t-3", "t-4"]);
  try {
    const replanTurn = "replan-todoless-1";
    const replanId = settlementIdentity({
      goal_id: GOAL_ID,
      agent_id: AGENT_ID,
      todo_id: null,
      replan_obligation_id: "replan-ob-1",
      turn_instance_id: replanTurn,
    });
    const goalDir = join(root, "goals", GOAL_ID);
    await appendFile(
      join(goalDir, "rollout-event-log.jsonl"),
      [
        JSON.stringify({
          schema_version: "loopx_rollout_event_v0",
          event_id: `should-run-${replanTurn}`,
          event_kind: "quota_should_run",
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          run_id: replanTurn,
          details: {
            todo_id: null,
            replan_obligation_id: "replan-ob-1",
            settlement_effect_id: replanId.effect_id,
          },
        }),
        JSON.stringify({
          schema_version: "loopx_rollout_event_v0",
          event_id: `refresh-${replanTurn}`,
          event_kind: "refresh_state",
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          run_id: replanTurn,
          details: {
            todo_id: null,
            replan_obligation_id: "replan-ob-1",
            settlement_effect_id: replanId.effect_id,
          },
        }),
        JSON.stringify({
          schema_version: "loopx_rollout_event_v0",
          event_id: `spend-${replanTurn}`,
          event_kind: "quota_spend",
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          run_id: replanTurn,
          details: { settlement_effect_id: replanId.effect_id },
        }),
      ].join("\n") + "\n",
    );
    await appendFile(
      join(goalDir, "runs", "index.jsonl"),
      [
        JSON.stringify({
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          todo_id: null,
          replan_obligation_id: "replan-ob-1",
          turn_instance_id: replanTurn,
          classification: "replan_required",
          delivery_outcome: "outcome_progress",
          settlement_identity: replanId,
        }),
        JSON.stringify({
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          todo_id: null,
          replan_obligation_id: "replan-ob-1",
          turn_instance_id: replanTurn,
          classification: "quota_slot_spent",
          settlement_identity: replanId,
        }),
      ].join("\n") + "\n",
    );

    const runs = [
      makeRunRow("t-4", 5),
      makeRunRow("t-3", 4),
      { ...makeRunRow(replanTurn, 3, { ack: true }), classification: "replan_required" },
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    for (const tolerate of [true, false]) {
      const res = await projectSettledReplanHistory(
        makeRequest(root, runs, { operation: "periodic", periodicThreshold: 2, tolerate }),
      );
      const trigger = requireJsonObject(res.trigger, "trigger");
      assert.equal(trigger.kind, "periodic_review_due");
      assert.equal(trigger.single_todo_id, TODO_ID);
      assert.equal(trigger.run_count, 2);
      assert.equal(trigger.single_todo_consecutive_turns, 4);
      assert.equal(trigger.single_todo_review_windows, 2);
    }

    // Negative control: a settled todo-less NON-ACK turn still fails closed and breaks the streak.
    const nonAckRuns = [
      makeRunRow("t-4", 5),
      makeRunRow("t-3", 4),
      { ...makeRunRow(replanTurn, 3, { ack: false }), classification: "state_refreshed" },
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    for (const tolerate of [true, false]) {
      const res = await projectSettledReplanHistory(
        makeRequest(root, nonAckRuns, { operation: "periodic", periodicThreshold: 2, tolerate }),
      );
      const trigger = requireJsonObject(res.trigger, "trigger");
      assert.equal(trigger.kind, "periodic_review_due");
      assert.equal(trigger.single_todo_id, TODO_ID);
      assert.equal(trigger.single_todo_consecutive_turns, undefined);
      assert.equal(trigger.single_todo_review_windows, undefined);
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("tolerant and strict modes agree on multi-window streaks when only internal lane attribution is present", async () => {
  const root = await createSettledTurnFixture(["t-1", "t-2", "t-3", "t-4"]);
  try {
    // Unspecified request.agent_id and omitted public_agent_id on recent rows, while
    // internal agent_id resolves uniquely to AGENT_ID (e.g., via monitor_target.agent_id).
    const resolvedOnlyRuns = [
      { ...makeRunRow("t-4", 5), public_agent_id: null },
      { ...makeRunRow("t-3", 4), public_agent_id: null },
      makeRunRow("ack-1", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    for (const agentId of [null, AGENT_ID]) {
      const tolerant = await projectSettledReplanHistory(
        makeRequest(root, resolvedOnlyRuns, {
          operation: "periodic",
          agentId,
          periodicThreshold: 2,
          tolerate: true,
        }),
      );
      const strict = await projectSettledReplanHistory(
        makeRequest(root, resolvedOnlyRuns, {
          operation: "periodic",
          agentId,
          periodicThreshold: 2,
          tolerate: false,
        }),
      );
      assert.deepEqual(tolerant, strict);
      const trigger = requireJsonObject(tolerant.trigger, "trigger");
      assert.equal(trigger.kind, "periodic_review_due");
      assert.equal(trigger.agent_id, null);
      assert.equal(trigger.single_todo_id, TODO_ID);
      assert.equal(trigger.run_count, 2);
      assert.equal(trigger.single_todo_consecutive_turns, 4);
      assert.equal(trigger.single_todo_review_windows, 2);
    }

    // Negative control: mixed internal agents in the current window with unspecified
    // request.agent_id must never backfill across agents in either mode.
    const mixedRuns = [
      { ...makeRunRow("t-4", 6), public_agent_id: null },
      { ...makeRunRow("t-3", 5), public_agent_id: null },
      { ...makeRunRow("peer-note", 4, { agent: "peer" }), public_agent_id: null },
      makeRunRow("ack-1", 3, { ack: true }),
      makeRunRow("t-2", 2),
      makeRunRow("t-1", 1),
    ];
    const mixedTolerant = await projectSettledReplanHistory(
      makeRequest(root, mixedRuns, {
        operation: "periodic",
        agentId: null,
        periodicThreshold: 2,
        tolerate: true,
      }),
    );
    const mixedStrict = await projectSettledReplanHistory(
      makeRequest(root, mixedRuns, {
        operation: "periodic",
        agentId: null,
        periodicThreshold: 2,
        tolerate: false,
      }),
    );
    assert.deepEqual(mixedTolerant, mixedStrict);
    const mixedTrigger = requireJsonObject(mixedTolerant.trigger, "trigger");
    assert.equal(mixedTrigger.kind, "periodic_review_due");
    assert.equal(mixedTrigger.agent_id, null);
    assert.equal(mixedTrigger.single_todo_id, undefined);
    assert.equal(mixedTrigger.single_todo_consecutive_turns, undefined);
    assert.equal(mixedTrigger.single_todo_review_windows, undefined);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
