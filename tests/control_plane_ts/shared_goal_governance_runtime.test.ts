import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import {
  readGoalAmendmentProposalJournalRuntime,
  readSharedGoalAlignmentRuntime,
  readSharedGoalWorkSourceRuntime,
  submitGoalAmendmentProposalRuntime,
} from "../../loopx/control_plane/goals/shared_goal_governance_runtime.ts";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import { coordinationTodoReadModel } from "../../loopx/control_plane/coordination/coordination_projection.ts";
import { engageCanonicalRoute } from "./local_promotion_fixture.ts";

function setupFixture(promoted = true) {
  const dir = mkdtempSync(join(tmpdir(), "shared-goal-gov-"));
  const project = join(dir, "project");
  const runtime = join(dir, "runtime");
  const loopxDir = join(project, ".loopx");
  const registryPath = join(loopxDir, "registry.json");
  const statePath = join(loopxDir, "goals", "goal-gov", "ACTIVE_GOAL_STATE.md");
  mkdirSync(join(loopxDir, "goals", "goal-gov"), { recursive: true });
  mkdirSync(runtime, { recursive: true });
  writeFileSync(statePath, "---\nstatus: active\nupdated_at: 2026-09-01T00:00:00Z\n---\n", "utf8");
  writeFileSync(
    registryPath,
    JSON.stringify({
      schema_version: "loopx_registry_v0",
      common_runtime_root: runtime,
      goals: [
        {
          id: "goal-gov",
          status: "active",
          state_file: ".loopx/goals/goal-gov/ACTIVE_GOAL_STATE.md",
          coordination: { registered_agents: ["agent-a", "agent-b"] },
        },
      ],
    }),
    "utf8",
  );

  return {
    dir,
    project,
    runtime,
    registryPath,
    statePath,
    async initCanonical() {
      if (!promoted) return;
      const storeDir = join(runtime, "authority", "file-v0");
      const store = new FileAuthorityStore(storeDir, "goal-gov");
      const todos = [
        {
          schema_version: "todo_domain_record_v0",
          todo_id: "todo_work_a",
          role: "agent",
          status: "open",
          done: false,
          text: "Task A",
          task_class: "advancement_task",
          archive_state: "active",
          claimed_by: "agent-a",
        },
        {
          schema_version: "todo_domain_record_v0",
          todo_id: "todo_work_b",
          role: "agent",
          status: "open",
          done: false,
          text: "Task B",
          task_class: "advancement_task",
          archive_state: "active",
        },
      ];
      const readModel = coordinationTodoReadModel(
        todos as never,
        "loopx_todo_domain_read_record_v0",
      );
      const committed = await store.commitAuthority({
        operation_id: "init-gov",
        expected_provider_revision: null,
        events: [],
        receipts: [],
        next_projection: {
          goal_id: "goal-gov",
          handoff_mode: "soft_claim",
          todos,
          leases: [],
          todo_read_model: readModel,
        } as never,
      });
      assert.equal(committed.status, "applied", JSON.stringify(committed));
      await engageCanonicalRoute(runtime, "goal-gov");
    },
  };
}

test("unpromoted goal returns canonical_authority_required cleanly", async () => {
  const fixture = setupFixture(false);
  try {
    const result = await readSharedGoalAlignmentRuntime({
      goal_id: "goal-gov",
      agent_id: "agent-a",
      project: fixture.project,
      registry_path: fixture.registryPath,
      runtime_root: fixture.runtime,
    });
    assert.equal(result.ok, false);
    assert.equal(result.reason_code, "canonical_authority_required");

    const workResult = await readSharedGoalWorkSourceRuntime({
      goal_id: "goal-gov",
      runtime_root: fixture.runtime,
    });
    assert.equal(workResult.ok, false);
    assert.equal(workResult.reason_code, "canonical_authority_required");
  } finally {
    rmSync(fixture.dir, { recursive: true, force: true });
  }
});

test("promoted alignment + amendment submission, idempotent replay, and conflict rejection", async () => {
  const fixture = setupFixture(true);
  try {
    await fixture.initCanonical();
    // Corrupt/overwrite Markdown state_file to prove canonical snapshot ignores legacy display.
    writeFileSync(fixture.statePath, "---\nstatus: completed\n---\ngarbage markdown", "utf8");

    const align = await readSharedGoalAlignmentRuntime({
      goal_id: "goal-gov",
      agent_id: "agent-a",
      project: fixture.project,
      registry_path: fixture.registryPath,
      runtime_root: fixture.runtime,
    });
    assert.equal(align.ok, true);
    const projection = align.projection as Record<string, unknown>;
    assert.equal(projection.schema_version, "shared_goal_alignment_v0");
    const sourceBasis = projection.source_basis as Record<string, unknown>;
    assert.match(String(sourceBasis.source_basis_digest), /^sha256:[0-9a-f]{64}$/u);

    const obligationId = "replan-fe2d75e84da47ac3";
    const openReplanObligations = [
      {
        schema_version: "autonomous_replan_obligation_v0",
        obligation_id: obligationId,
        goal_id: "goal-gov",
        required: true,
        bound_agent_ids: ["agent-a"],
      },
    ];
    const proposal = {
      schema_version: "goal_amendment_proposal_v0",
      proposal_id: "gap_001",
      goal_id: "goal-gov",
      proposer_agent_id: "agent-a",
      amendment_class: "shared_work_graph",
      base_revision_basis: "canonical_todo_snapshot",
      base_state_event_basis_sequence: 0,
      base_source_basis_digest: sourceBasis.source_basis_digest,
      retained: ["todo_work_a stays claimed by agent-a"],
      changed: ["Prioritize todo_work_b after todo_work_a"],
      stopped: [],
      evidence_refs: ["evidence:todo_work_a"],
      affected_todo_ids: ["todo_work_b"],
      replan_obligation_id: obligationId,
    };

    const submit1 = await submitGoalAmendmentProposalRuntime({
      proposal,
      project: fixture.project,
      registry_path: fixture.registryPath,
      runtime_root: fixture.runtime,
      open_replan_obligations: openReplanObligations,
    });
    assert.equal(submit1.ok, true);
    const admission1 = submit1.admission as Record<string, unknown>;
    assert.equal(admission1.admission, "admitted");
    assert.equal(admission1.journal_append_sequence, 1);
    assert.match(String(admission1.proposal_digest), /^sha256:[0-9a-f]{64}$/u);

    // Idempotent replay preserves sequence and recorded row.
    const submitReplay = await submitGoalAmendmentProposalRuntime({
      proposal,
      project: fixture.project,
      registry_path: fixture.registryPath,
      runtime_root: fixture.runtime,
      open_replan_obligations: openReplanObligations,
    });
    const replayAdmission = submitReplay.admission as Record<string, unknown>;
    assert.equal(replayAdmission.journal_append_sequence, 1);
    assert.equal(replayAdmission.proposal_digest, admission1.proposal_digest);
    assert.equal(replayAdmission.recorded_at, admission1.recorded_at);

    // Journal readback returns 1 row.
    const journal = await readGoalAmendmentProposalJournalRuntime({
      runtime_root: fixture.runtime,
      goal_id: "goal-gov",
    });
    assert.equal(journal.ok, true);
    assert.equal((journal.rows as unknown[]).length, 1);

    // Work source runtime read returns the same 2 canonical work items without Python round-trips.
    const workSource = await readSharedGoalWorkSourceRuntime({
      runtime_root: fixture.runtime,
      goal_id: "goal-gov",
    });
    assert.equal(workSource.ok, true);
    assert.equal((workSource.items as unknown[]).length, 2);

    // Conflicting payload with same proposal_id must reject.
    await assert.rejects(
      () =>
        submitGoalAmendmentProposalRuntime({
          proposal: { ...proposal, changed: ["Mutated change"] },
          project: fixture.project,
          registry_path: fixture.registryPath,
          runtime_root: fixture.runtime,
          open_replan_obligations: openReplanObligations,
        }),
      /conflicting proposal_id/u,
    );
  } finally {
    rmSync(fixture.dir, { recursive: true, force: true });
  }
});

test("readSharedGoalWorkSourceRuntime projects agent work items identically when user Todos and standing decisions exist", async () => {
  const baseline = setupFixture(true);
  const withUser = setupFixture(false);
  try {
    await baseline.initCanonical();
    const store = new FileAuthorityStore(join(withUser.runtime, "authority", "file-v0"), "goal-gov");
    const todos = [
      {
        schema_version: "todo_domain_record_v0",
        todo_id: "todo_user_decision_1",
        role: "user",
        status: "open",
        done: false,
        text: "Owner standing decision unrelated to agent work items",
        task_class: "user_gate",
        archive_state: "active",
        decision_scope: "merge_policy",
        decision_outcome: "approve",
      },
      {
        schema_version: "todo_domain_record_v0",
        todo_id: "todo_work_a",
        role: "agent",
        status: "open",
        done: false,
        text: "Task A",
        task_class: "advancement_task",
        archive_state: "active",
        claimed_by: "agent-a",
      },
      {
        schema_version: "todo_domain_record_v0",
        todo_id: "todo_work_b",
        role: "agent",
        status: "open",
        done: false,
        text: "Task B",
        task_class: "advancement_task",
        archive_state: "active",
      },
    ];
    const committed = await store.commitAuthority({
      operation_id: "init-gov-with-user",
      expected_provider_revision: null,
      events: [],
      receipts: [],
      next_projection: {
        goal_id: "goal-gov",
        handoff_mode: "soft_claim",
        todos,
        leases: [],
        todo_read_model: coordinationTodoReadModel(
          todos as never,
          "loopx_todo_domain_read_record_v0",
        ),
      } as never,
    });
    assert.equal(committed.status, "applied", JSON.stringify(committed));
    await engageCanonicalRoute(withUser.runtime, "goal-gov");

    const baseWork = await readSharedGoalWorkSourceRuntime({
      runtime_root: baseline.runtime,
      goal_id: "goal-gov",
    });
    const userWork = await readSharedGoalWorkSourceRuntime({
      runtime_root: withUser.runtime,
      goal_id: "goal-gov",
    });
    assert.equal(baseWork.ok, true);
    assert.equal(userWork.ok, true);
    assert.deepEqual(userWork.items, baseWork.items);
  } finally {
    rmSync(baseline.dir, { recursive: true, force: true });
    rmSync(withUser.dir, { recursive: true, force: true });
  }
});

test("readSharedGoalAlignmentRuntime anchors relative common_runtime_root and runtime_root to registry project root", async () => {
  const dir = mkdtempSync(join(tmpdir(), "shared-goal-gov-rel-"));
  const project = join(dir, "project");
  const runtimeRel = ".loopx-runtime";
  const runtime = join(project, runtimeRel);
  const loopxDir = join(project, ".loopx");
  const registryPath = join(loopxDir, "registry.json");
  const statePath = join(loopxDir, "goals", "goal-rel", "ACTIVE_GOAL_STATE.md");
  mkdirSync(join(loopxDir, "goals", "goal-rel"), { recursive: true });
  mkdirSync(runtime, { recursive: true });
  writeFileSync(statePath, "---\nstatus: active\nupdated_at: 2026-09-01T00:00:00Z\n---\n", "utf8");
  writeFileSync(
    registryPath,
    JSON.stringify({
      schema_version: "loopx_registry_v0",
      common_runtime_root: runtimeRel,
      goals: [
        {
          id: "goal-rel",
          status: "active",
          state_file: ".loopx/goals/goal-rel/ACTIVE_GOAL_STATE.md",
          coordination: { registered_agents: ["agent-a"] },
        },
      ],
    }),
    "utf8",
  );
  try {
    const store = new FileAuthorityStore(join(runtime, "authority", "file-v0"), "goal-rel");
    const todos = [
      {
        schema_version: "todo_domain_record_v0",
        todo_id: "todo_rel_a",
        role: "agent",
        status: "open",
        done: false,
        text: "Relative root task",
        task_class: "advancement_task",
        archive_state: "active",
        claimed_by: "agent-a",
      },
    ];
    const committed = await store.commitAuthority({
      operation_id: "init-rel",
      expected_provider_revision: null,
      events: [],
      receipts: [],
      next_projection: {
        goal_id: "goal-rel",
        handoff_mode: "soft_claim",
        todos,
        leases: [],
        todo_read_model: coordinationTodoReadModel(
          todos as never,
          "loopx_todo_domain_read_record_v0",
        ),
      } as never,
    });
    assert.equal(committed.status, "applied", JSON.stringify(committed));
    await engageCanonicalRoute(runtime, "goal-rel");

    // 1) Relative common_runtime_root from registry resolves against project root.
    const fromRegistry = await readSharedGoalAlignmentRuntime({
      goal_id: "goal-rel",
      agent_id: "agent-a",
      project,
      registry_path: registryPath,
    });
    assert.equal(fromRegistry.ok, true);

    // 2) Explicit relative runtime_root override also resolves against registry project root.
    const fromOverride = await readSharedGoalAlignmentRuntime({
      goal_id: "goal-rel",
      agent_id: "agent-a",
      project,
      registry_path: registryPath,
      runtime_root: runtimeRel,
    });
    assert.equal(fromOverride.ok, true);

    // 3) Blank explicit runtime_root, blank registry_path, and traversal goal_id fail closed.
    await assert.rejects(
      () =>
        readSharedGoalAlignmentRuntime({
          goal_id: "goal-rel",
          agent_id: "agent-a",
          project,
          registry_path: registryPath,
          runtime_root: "   ",
        }),
      /runtime_root must be a non-empty path/u,
    );
    await assert.rejects(
      () =>
        readSharedGoalAlignmentRuntime({
          goal_id: "goal-rel",
          agent_id: "agent-a",
          project,
          registry_path: "   ",
        }),
      /registry_path must be a non-empty path/u,
    );
    await assert.rejects(
      () =>
        readSharedGoalAlignmentRuntime({
          goal_id: "../escape",
          agent_id: "agent-a",
          project,
          registry_path: registryPath,
        }),
      /single path segment/u,
    );

    // 4) Non-string or blank common_runtime_root fails closed instead of returning missing-root.
    for (const badRoot of ["", "   ", 12345, ["bad"]]) {
      writeFileSync(
        registryPath,
        JSON.stringify({
          schema_version: "loopx_registry_v0",
          common_runtime_root: badRoot,
          goals: [
            {
              id: "goal-rel",
              status: "active",
              state_file: ".loopx/goals/goal-rel/ACTIVE_GOAL_STATE.md",
              coordination: { registered_agents: ["agent-a"] },
            },
          ],
        }),
        "utf8",
      );
      await assert.rejects(
        () =>
          readSharedGoalAlignmentRuntime({
            goal_id: "goal-rel",
            agent_id: "agent-a",
            project,
            registry_path: registryPath,
          }),
        /common_runtime_root must be a non-empty string/u,
      );
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
