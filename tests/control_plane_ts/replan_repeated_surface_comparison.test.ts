import assert from "node:assert/strict";
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {settlementIdentityPayload, type JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {projectReplanContext} from "../../loopx/control_plane/work_items/replan_context.ts";
import {
  normalizeStrideDecision,
  strideControlContract,
  strideReviewMismatch,
} from "../../loopx/control_plane/work_items/stride_policy.ts";

const GOAL_ID = "example-goal";
const AGENT_ID = "agent-a";

function makeCommittedWorkRow(
  runtimeRoot: string,
  todoId: string,
  minute: number,
  keyChar: string,
  workEvidence: string[],
): JsonObject {
  const generatedAt = new Date(Date.UTC(2026, 11, 24, 1, minute, 0)).toISOString();
  const turnInstanceId = `turn-${todoId}-${minute}`;
  const digest = keyChar.repeat(64);
  const turnKey = `sha256:${digest}`;
  const identity = settlementIdentityPayload({
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    todo_id: todoId,
    turn_instance_id: turnInstanceId,
  });
  const turnsDir = join(runtimeRoot, "goals", GOAL_ID, "turns");
  mkdirSync(turnsDir, {recursive: true});
  writeFileSync(
    join(turnsDir, `${digest}.json`),
    JSON.stringify({
      schema_version: "loopx_turn_journal_v0",
      turn_key: turnKey,
      goal_id: GOAL_ID,
      status: "committed",
      host: {executable: "built-in", kind: "codex-app-server"},
      completed_phases: ["host_execute", "typed_result", "validation", "durable_writeback", "quota_spend", "scheduler_apply", "scheduler_ack"],
      host_attempt_count: 1,
      result_kind: "validated_completion",
      task_validation: {status: "passed"},
      receipt: {
        ok: true,
        schema_version: "loopx_turn_receipt_validation_v0",
        turn_key: turnKey,
        settlement_effect_id: identity.effect_id,
        result_kind: "validated_completion",
        completed_phases: ["host_execute", "typed_result", "validation", "durable_writeback", "quota_spend", "scheduler_apply", "scheduler_ack"],
        status: "committed",
      },
      host_result: {
        schema_version: "loopx_turn_result_v0",
        turn_key: turnKey,
        result_kind: "validated_completion",
        delivery_outcome: "outcome_progress",
        work_evidence: workEvidence,
        validation_evidence: ["pytest -q tests/test_rewrite_contracts.py passed"],
      },
      plan: {
        turn_envelope: {
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          action: {selected_todo: {todo_id: todoId}},
        },
        transaction: {
          turn_key: turnKey,
          turn_instance_id: turnInstanceId,
          settlement_plan: {
            schema_version: "quota_settlement_plan_v1",
            identity,
          },
        },
      },
    }),
    "utf-8",
  );
  return {
    generated_at: generatedAt,
    observed_at: Math.floor(Date.parse(generatedAt) / 1000),
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    todo_id: todoId,
    classification: "bugfix_delivery",
    delivery_outcome: "outcome_progress",
    delivery_batch_scale: "single_surface",
    health_check: `Committed repair ${minute}`,
    progress_observation: null,
    _source_facts: {
      ...identity,
      history_position: minute,
      turn_journal_key: turnKey,
      settlement_identity: identity,
      quota_spend_commit: null,
    },
  };
}

function buildContext(runtimeRoot: string, rows: JsonObject[]): JsonObject {
  const times = rows.map(row => String(row.generated_at)).sort();
  return projectReplanContext({
    operation: "project",
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    settlement_runtime_root: runtimeRoot,
    obligation: {
      obligation_id: "replan-aaaaaaaaaaaaaaaa",
      triggers: [
        {
          kind: "periodic_review_due",
          agent_id: AGENT_ID,
          oldest_counted_generated_at: times[0],
          latest_generated_at: times[times.length - 1],
        },
      ],
    },
    from_full_index: true,
    rows,
    goal_facts: {goal_id: GOAL_ID},
  });
}

test("work_comparison projects repeated_surfaces only for >=2 distinct Todos touching the same repo-relative file", () => {
  const runtimeRoot = mkdtempSync(join(tmpdir(), "loopx-repeated-surface-"));
  try {
    const context = buildContext(runtimeRoot, [
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_111111111111111111111111",
        1,
        "1",
        [
          "Updated configs/templates/rewrite_v3.txt with clause A and https://example.com/org/repo/blob/main/configs/ignored.txt",
          "Added test in tests/test_rewrite_contracts.py and logged .local/notes/daily-triage.md and tmp/scratch/out.json",
        ],
      ),
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_222222222222222222222222",
        2,
        "2",
        [
          "Patched configs/templates/rewrite_v3.txt for clause B; linked https://example.com/org/repo/blob/main/configs/ignored.txt",
          "Extended tests/test_rewrite_contracts.py and appended .local/notes/daily-triage.md and tmp/scratch/out.json",
        ],
      ),
    ]);

    const comparison = context.work_comparison as JsonObject;
    assert.ok(comparison, "work_comparison should be present for two distinct Todos");
    const repeated = comparison.repeated_surfaces as JsonObject[];
    assert.ok(Array.isArray(repeated), "repeated_surfaces should be projected");
    assert.deepEqual(
      repeated.map(item => item.surface),
      ["configs/templates/rewrite_v3.txt", "tests/test_rewrite_contracts.py"],
    );
    for (const row of repeated) {
      assert.equal((row.todo_ids as string[]).length, 2);
      assert.equal((row.evidence_refs as string[]).length, 2);
    }
  } finally {
    rmSync(runtimeRoot, {recursive: true, force: true});
  }
});

test("work_comparison omits repeated_surfaces for disjoint files, single-Todo repeats, URLs, absolute and .local paths", () => {
  const runtimeRoot = mkdtempSync(join(tmpdir(), "loopx-repeated-surface-neg-"));
  try {
    const singleTodoContext = buildContext(runtimeRoot, [
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_333333333333333333333333",
        1,
        "3",
        ["Edited src/shared/parser.py and .local/notes/triage.md"],
      ),
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_333333333333333333333333",
        2,
        "4",
        ["Follow-up edit to src/shared/parser.py and .local/notes/triage.md"],
      ),
    ]);
    const singleComparison = singleTodoContext.work_comparison as JsonObject;
    assert.ok(singleComparison);
    assert.equal("repeated_surfaces" in singleComparison, false);

    const disjointContext = buildContext(runtimeRoot, [
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_444444444444444444444444",
        3,
        "5",
        ["Edited src/alpha/handler.py and .local/notes/triage.md and https://example.com/a/b/c.py"],
      ),
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_555555555555555555555555",
        4,
        "6",
        ["Edited src/beta/router.py and .local/notes/triage.md and https://example.com/a/b/c.py"],
      ),
    ]);
    const disjointComparison = disjointContext.work_comparison as JsonObject;
    assert.ok(disjointComparison);
    assert.equal("repeated_surfaces" in disjointComparison, false);

    const control = strideControlContract(disjointContext, "replan-aaaaaaaaaaaaaaaa");
    assert.equal("repeated_surfaces" in control, false);
    assert.equal((control.required_fields as string[]).includes("comparison_review"), false);
  } finally {
    rmSync(runtimeRoot, {recursive: true, force: true});
  }
});

test("stride comparison_review is required iff repeated_surfaces is projected and validates cited surfaces fail-closed", () => {
  const runtimeRoot = mkdtempSync(join(tmpdir(), "loopx-repeated-surface-stride-"));
  try {
    const context = buildContext(runtimeRoot, [
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_666666666666666666666666",
        1,
        "7",
        ["Patched src/pipeline/rules.yaml to fix case 1"],
      ),
      makeCommittedWorkRow(
        runtimeRoot,
        "todo_777777777777777777777777",
        2,
        "8",
        ["Patched src/pipeline/rules.yaml to fix case 2"],
      ),
    ]);

    const control = strideControlContract(context, "replan-aaaaaaaaaaaaaaaa");
    assert.equal((control.required_fields as string[]).includes("comparison_review"), true);
    const compact = control.compact_authoring as JsonObject;
    assert.equal((compact.required_fields as string[]).includes("comparison_review"), true);

    const baseDecision = {
      schema_version: "stride_decision_v3",
      reference_context_id: context.context_id,
      reference_obligation_id: "replan-aaaaaaaaaaaaaaaa",
      basis: "uncertain_evidence",
      action: "verify",
      axes: {
        work_slice: "Run distinguishing variant check.",
        route_distance: "Compare structural parser against rule patches.",
        validation_scope: "Test unseen variant plus negative control.",
      },
      next_probe: {
        scope: "Compare rule patch vs structural fix on variant and control.",
        minimum_evidence: "Both outcomes and distinguishing mutation result.",
      },
    };

    // Missing comparison_review fails closed.
    const [withoutReview] = normalizeStrideDecision(baseDecision);
    assert.match(
      String(strideReviewMismatch(withoutReview!, context)),
      /Comparison review is required/,
    );

    // Example placeholder fails closed.
    const [placeholderReview] = normalizeStrideDecision({
      ...baseDecision,
      comparison_review: {
        disposition: "unrelated",
        surfaces: ["src/pipeline/rules.yaml"],
        reason: "Example only: copy pasted scaffold.",
      },
    });
    assert.match(
      String(strideReviewMismatch(placeholderReview!, context)),
      /replace the example placeholder/,
    );

    // Unprojected surface fails closed.
    const [wrongSurfaceReview] = normalizeStrideDecision({
      ...baseDecision,
      comparison_review: {
        disposition: "shared_mechanism_hypothesis",
        surfaces: ["src/other/file.py"],
        reason: "Fabricated surface not in repeated_surfaces.",
      },
    });
    assert.match(
      String(strideReviewMismatch(wrongSurfaceReview!, context)),
      /cite projected repeated surfaces/,
    );

    // Both legitimate "unrelated" and "shared_mechanism_hypothesis" pass cleanly.
    for (const disposition of ["unrelated", "shared_mechanism_hypothesis", "distinguishing_check_planned", "deferred"]) {
      const [validReview] = normalizeStrideDecision({
        ...baseDecision,
        comparison_review: {
          disposition,
          surfaces: ["src/pipeline/rules.yaml"],
          reason: "Evaluated repeated edits on rules.yaml with explicit falsifiable rationale.",
        },
      });
      assert.equal(strideReviewMismatch(validReview!, context), null, disposition);
    }
  } finally {
    rmSync(runtimeRoot, {recursive: true, force: true});
  }
});
