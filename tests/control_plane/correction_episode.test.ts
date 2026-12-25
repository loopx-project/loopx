import assert from "node:assert/strict";
import test from "node:test";
import {
  buildEpisodeInterventionDraft,
  L1_CORRECTION_EPISODE_SCHEMA,
  projectConversationRequestEpisode,
  projectTaskReturnEpisode,
} from "../../loopx/control_plane/collaboration/correction_episode.ts";

const exactSha = "a".repeat(64);
const checkedCurrent = {
  ref: "artifacts/report.json",
  criterion: "schema-v1",
  sha256: exactSha,
  checkedAt: "2026-12-25T08:00:00Z",
  state: "current" as const,
};

test("projects a full challenged -> revised -> verified -> adopted L1 episode", () => {
  const episode = projectTaskReturnEpisode(
    {
      id: "1234567890abcdef".repeat(4),
      requester: "lead",
      receiver: "builder",
      revision: 2,
      delivery: "delivered",
      read: "supplied_to_receiver",
      decision: "adopt",
      evidenceCount: 2,
      warning: false,
      totalReplies: 2,
      results: [
        {
          key: "conclusion-00000001",
          isDecision: false,
          revision: 1,
          status: "delivered",
          disposition: "rejected",
          createdAt: "2026-12-25T07:00:00Z",
          check: { ...checkedCurrent, state: "stale" },
        },
        {
          key: "conclusion-00000002",
          isDecision: false,
          revision: 2,
          status: "delivered",
          disposition: "accepted",
          createdAt: "2026-12-25T08:05:00Z",
          check: checkedCurrent,
        },
      ],
    },
    { localOwner: true, readOnly: false, canDiscuss: true },
  );

  assert.equal(episode.schemaVersion, L1_CORRECTION_EPISODE_SCHEMA);
  assert.equal(episode.challenge.state, "challenged");
  assert.equal(episode.revision.state, "revised_returned");
  assert.equal(episode.revision.currentRevision, 2);
  assert.equal(episode.revision.supersededCount, 1);
  assert.equal(episode.verification.state, "verified_current");
  assert.equal(episode.verification.exactVersionBound, true);
  assert.equal(episode.adoption.state, "adopted");
  assert.equal(episode.adoption.blockedByStaleVersion, false);
  assert.equal(episode.adoption.canAdoptCleanly, true);
  assert.equal(episode.interventions.canDiscussInPlace, true);
});

test("keeps delivery, independent verification, and adoption strictly separate", () => {
  const episode = projectTaskReturnEpisode(
    {
      id: "fedcba9876543210".repeat(4),
      requester: "lead",
      receiver: "reviewer",
      revision: 1,
      delivery: "delivered",
      read: "supplied_to_receiver",
      decision: "adopt",
      evidenceCount: 1,
      warning: false,
      totalReplies: 1,
      results: [
        {
          key: "conclusion-00000001",
          isDecision: false,
          revision: 1,
          status: "delivered",
          disposition: null,
          createdAt: "2026-12-25T08:10:00Z",
          check: null,
        },
      ],
    },
    { localOwner: true, readOnly: false, canDiscuss: true },
  );

  assert.equal(episode.challenge.state, "initial");
  assert.equal(episode.revision.state, "initial_returned");
  assert.equal(episode.verification.state, "unverified");
  assert.equal(episode.verification.exactVersionBound, false);
  assert.equal(episode.adoption.state, "pending_decision");
  assert.equal(episode.adoption.canAdoptCleanly, false);
});

test("blocks adoption when checked_output is stale or reply trails current revision", () => {
  const staleCheck = projectTaskReturnEpisode(
    {
      id: "bbbbbbbbbbbbbbbb".repeat(4),
      requester: "lead",
      receiver: "builder",
      revision: 2,
      delivery: "delivered",
      read: "supplied_to_receiver",
      decision: "adopt",
      evidenceCount: 1,
      warning: false,
      totalReplies: 1,
      results: [
        {
          key: "conclusion-00000001",
          isDecision: false,
          revision: 2,
          status: "delivered",
          disposition: "accepted",
          createdAt: "2026-12-25T08:15:00Z",
          check: { ...checkedCurrent, state: "stale" },
        },
      ],
    },
    { localOwner: true, readOnly: false, canDiscuss: true },
  );
  assert.equal(staleCheck.verification.state, "stale_version");
  assert.equal(staleCheck.adoption.state, "blocked_stale");
  assert.equal(staleCheck.adoption.blockedByStaleVersion, true);
  assert.equal(staleCheck.adoption.canAdoptCleanly, false);
  const draft = buildEpisodeInterventionDraft(staleCheck, "verify_and_adopt");
  assert.match(draft, /L1 Re-Verify Before Adoption/);
  assert.match(draft, /action=reverify_exact_current_revision_before_adoption/);

  const trailingRevision = projectConversationRequestEpisode(
    {
      requestId: "cccccccccccccccc".repeat(4),
      goalId: "demo-goal",
      goalInstanceId: "inst-1",
      agentId: "builder",
      sourceSessionId: "sess-1",
      sourceTurnId: "turn-1",
      unfinished: true,
      controlState: "open",
      requestRevision: 3,
      readStatus: "supplied",
      decision: "adopt",
      sourceQuestion: "Tighten boundary check",
      warnings: [],
      linkedTodoCount: 1,
      evidenceCount: 0,
      lastEventAt: "2026-12-25T08:20:00Z",
      returns: [
        {
          phase: "conclusion",
          status: "delivered",
          requestRevision: 2,
          disposition: "accepted",
          check: checkedCurrent,
        },
      ],
    },
    { localOwner: true, readOnly: false, canDiscuss: true, hasControlRoute: true },
  );
  assert.equal(trailingRevision.revision.state, "stale_reply");
  assert.equal(trailingRevision.verification.state, "stale_version");
  assert.equal(trailingRevision.adoption.state, "blocked_stale");
  assert.equal(trailingRevision.adoption.blockedByStaleVersion, true);
  assert.equal(trailingRevision.interventions.canReviseRequest, true);
  assert.equal(trailingRevision.interventions.canCancelRequest, true);
});

test("enforces read-only, cancelled, and active-reservation intervention boundaries", () => {
  const base = {
    requestId: "dddddddddddddddd".repeat(4),
    goalId: "demo-goal",
    goalInstanceId: "inst-1",
    agentId: "builder",
    sourceSessionId: "sess-1",
    sourceTurnId: "turn-1",
    unfinished: true,
    controlState: "effect_pending",
    requestRevision: 2,
    readStatus: "supplied",
    decision: "defer",
    sourceQuestion: "Revise schema",
    warnings: ["readback_pending"],
    linkedTodoCount: 1,
    evidenceCount: 1,
    lastEventAt: "2026-12-25T08:30:00Z",
    returns: [],
    activeReservationOperationId: "op-123",
  };

  const readOnlyEpisode = projectConversationRequestEpisode(base, {
    localOwner: true,
    readOnly: true,
    canDiscuss: true,
    hasControlRoute: true,
  });
  assert.deepEqual(readOnlyEpisode.interventions, {
    canDiscussInPlace: false,
    canReviseRequest: false,
    canCancelRequest: false,
    canRecoverEffect: false,
  });

  const writablePending = projectConversationRequestEpisode(base, {
    localOwner: true,
    readOnly: false,
    canDiscuss: true,
    hasControlRoute: true,
  });
  assert.equal(writablePending.interventions.canRecoverEffect, true);
  assert.equal(writablePending.interventions.canReviseRequest, true);

  const cancelled = projectConversationRequestEpisode(
    { ...base, controlState: "cancelled", hasCancellation: true, activeReservationOperationId: null },
    { localOwner: true, readOnly: false, canDiscuss: true, hasControlRoute: true },
  );
  assert.equal(cancelled.challenge.state, "cancelled");
  assert.equal(cancelled.revision.state, "cancelled");
  assert.equal(cancelled.adoption.state, "cancelled");
  assert.deepEqual(cancelled.interventions, {
    canDiscussInPlace: false,
    canReviseRequest: false,
    canCancelRequest: false,
    canRecoverEffect: false,
  });
});
