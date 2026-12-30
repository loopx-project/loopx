import assert from "node:assert/strict";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import { createEffectRuntimeHandlers } from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  SDLC_ANTI_ENTROPY_SHADOW_SCHEMA_VERSION,
  evaluateSdlcAntiEntropyShadowPilot,
  type ShadowDetector,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_shadow_pilot.ts";
import { classifyPrReviewRiskLane } from "../../loopx/control_plane/capabilities/pr_review_approval_closeout.ts";

test("rejects enforce mode fail-closed (observe-only invariant)", () => {
  assert.throws(
    () =>
      evaluateSdlcAntiEntropyShadowPilot({
        mode: "enforce",
        files: [{ path: "docs/readme.md", additions: 1, deletions: 0 }],
      }),
    EffectRuntimeRequestError,
  );
});

test("rejects invalid file payloads fail-closed", () => {
  assert.throws(
    () => evaluateSdlcAntiEntropyShadowPilot({ files: "not-an-array" }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateSdlcAntiEntropyShadowPilot({
        files: [{ path: "src/a.ts", additions: -1, deletions: 0 }],
      }),
    EffectRuntimeRequestError,
  );
  for (const file of [
    { path: "lib/plain.py" },
    { path: "lib/plain.py", additions: 1 },
    { path: "lib/plain.py", deletions: 0 },
  ]) {
    assert.throws(
      () => evaluateSdlcAntiEntropyShadowPilot({ files: [file] }),
      EffectRuntimeRequestError,
    );
  }
});

test("splits whole_pr, production_only, test_only, docs_only, and other_only scopes", () => {
  const verdict = evaluateSdlcAntiEntropyShadowPilot({
    files: [
      { path: "./loopx/util.py", additions: 10, deletions: 2 },
      { path: "tests/test_util.py", additions: 25, deletions: 0 },
      { path: "docs/guide.md", additions: 5, deletions: 1 },
      { path: "assets/logo.svg", additions: 2, deletions: 0 },
    ],
  });

  assert.equal(verdict.schema_version, SDLC_ANTI_ENTROPY_SHADOW_SCHEMA_VERSION);
  assert.equal(verdict.mode, "observe");
  assert.equal(verdict.shadow, true);
  assert.equal(verdict.blocking, false);

  const scope = verdict.diff_scope as Record<string, Record<string, number>>;
  assert.deepEqual(scope.whole_pr, { files: 4, additions: 42, deletions: 3, net_additions: 39 });
  assert.deepEqual(scope.production_only, { files: 1, additions: 10, deletions: 2, net_additions: 8 });
  assert.deepEqual(scope.test_only, { files: 1, additions: 25, deletions: 0, net_additions: 25 });
  assert.deepEqual(scope.docs_only, { files: 1, additions: 5, deletions: 1, net_additions: 4 });
  assert.deepEqual(scope.other_only, { files: 1, additions: 2, deletions: 0, net_additions: 2 });

  const notMeasured = verdict.not_measured as string[];
  assert.ok(notMeasured.includes("architecture_boundaries_manifest"));
  assert.ok(notMeasured.includes("retirement_registry_manifest"));
  assert.ok(notMeasured.includes("python_oracle_evidence"));
  assert.ok(notMeasured.includes("semantic_reviewer"));

  const telemetry = verdict.telemetry as Record<string, unknown>;
  assert.equal("l1_latency_ms" in telemetry, false);
});

test("forwards overlap_observation_status so unobserved queries are not reported as observed", () => {
  const verdict = evaluateSdlcAntiEntropyShadowPilot({
    files: [{ path: "docs/a.md", additions: 1, deletions: 0 }],
    overlap_observation_status: "unobserved_target_query",
  });
  const riskLane = verdict.risk_lane as Record<string, unknown>;
  assert.equal(riskLane.overlap_observation_status, "unobserved_target_query");
});

test("P2 regression: rename out of redline path routes to slow_lane without double-counting files", () => {
  const verdict = evaluateSdlcAntiEntropyShadowPilot({
    files: [
      {
        path: "lib/plain.py",
        previous_path: "loopx/control_plane/permission_policy.py",
        additions: 1,
        deletions: 1,
        status: "renamed",
      },
    ],
  });

  const riskLane = verdict.risk_lane as Record<string, unknown>;
  assert.equal(riskLane.risk_lane, "slow_lane");
  assert.equal(riskLane.touches_redline_surface, true);
  assert.equal(riskLane.changed_files, 1);
  assert.equal(verdict.blocking, false);

  const telemetry = verdict.telemetry as Record<string, unknown>;
  assert.equal(telemetry.l1_tokens, 0);
  assert.equal(telemetry.model_review_skipped_for_fast_lane, false);
});

test("ordinary rename stays fast_lane and canonical classifyPrReviewRiskLane honors previous_paths", () => {
  const shadow = evaluateSdlcAntiEntropyShadowPilot({
    files: [
      {
        path: "lib/renamed_plain.py",
        previous_path: "lib/old_plain.py",
        additions: 1,
        deletions: 1,
        status: "renamed",
      },
    ],
  });
  const shadowLane = shadow.risk_lane as Record<string, unknown>;
  assert.equal(shadowLane.risk_lane, "fast_lane");
  assert.equal(shadowLane.changed_files, 1);

  const direct = classifyPrReviewRiskLane({
    changed_files: 1,
    additions: 1,
    deletions: 1,
    paths: ["lib/plain.py"],
    previous_paths: ["loopx/control_plane/permission_policy.py"],
  });
  assert.equal(direct.risk_lane, "slow_lane");
  assert.equal(direct.touches_redline_surface, true);
  assert.equal(direct.changed_files, 1);
});

test("fault-isolated detector errors never crash evaluation and record not_measured", () => {
  const crashingDetector: ShadowDetector = {
    id: "crashing_probe",
    run: () => {
      throw new Error("boom");
    },
  };
  const verdict = evaluateSdlcAntiEntropyShadowPilot(
    { files: [{ path: "docs/a.md", additions: 1, deletions: 0 }] },
    [crashingDetector],
  );
  assert.equal(verdict.blocking, false);
  assert.equal(verdict.verdict, "NOT_MEASURED");
  const errors = verdict.detector_errors as Array<Record<string, unknown>>;
  assert.equal(errors.length, 1);
  assert.equal(errors[0].detector_id, "crashing_probe");
  assert.ok((verdict.not_measured as string[]).includes("detector:crashing_probe"));
});

test("verdict distinguishes advisory findings from a clean run", () => {
  const clean = evaluateSdlcAntiEntropyShadowPilot({
    files: [{ path: "docs/a.md", additions: 1, deletions: 0 }],
  });
  assert.equal(clean.verdict, "CLEAN");

  const advisoryDetector: ShadowDetector = {
    id: "advisory_probe",
    run: () => [{
      rule_id: "advisory_rule",
      category: "docs",
      severity: "advisory",
      blocking: false,
      message: "advisory finding",
    }],
  };
  const withFindings = evaluateSdlcAntiEntropyShadowPilot(
    { files: [{ path: "docs/a.md", additions: 1, deletions: 0 }] },
    [advisoryDetector],
  );
  assert.equal(withFindings.verdict, "ADVISORY_FINDINGS");
  assert.equal(withFindings.blocking, false);
});

test("handler is lazily registered in effect_runtime_handlers", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fp",
    requestShutdown: () => {},
  });
  const handler = handlers.get("capabilities.sdlc.anti_entropy.shadow_pilot.evaluate");
  assert.ok(handler, "shadow pilot handler must be registered");
  const result = (await handler({
    files: [{ path: "docs/note.md", additions: 2, deletions: 0 }],
  })) as Record<string, unknown>;
  assert.equal(result.schema_version, SDLC_ANTI_ENTROPY_SHADOW_SCHEMA_VERSION);
  assert.equal(result.blocking, false);
});
