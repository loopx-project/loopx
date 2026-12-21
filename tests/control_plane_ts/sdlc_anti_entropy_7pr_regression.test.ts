import assert from "node:assert/strict";
import test from "node:test";

import {
  SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL,
  SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION,
  evaluateSdlcAntiEntropyShadowPilot,
  type ShadowFinding,
  type SdlcAntiEntropyShadowReceipt,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_shadow_pilot.ts";
import {
  SDLC_ANTI_ENTROPY_7PR_FIXTURES,
  type ShadowPilotSevenPrFixture,
} from "./fixtures/sdlc_anti_entropy_7pr_fixtures.ts";

const ARCHITECTURE_RULE_KINDS = new Set([
  "DUAL_STACK_OVERLAP",
  "BOUNDARY_VIOLATION",
  "RETIRED_PATH_RESURRECTION",
]);

function isFindingKind(value: string): boolean {
  return [
    "DUAL_STACK_OVERLAP",
    "BOUNDARY_VIOLATION",
    "RETIRED_PATH_RESURRECTION",
    "ANTI_GAMING_ADVISORY",
    "RATCHET_TELEMETRY",
  ].includes(value);
}

function assertShadowInvariants(receipt: SdlcAntiEntropyShadowReceipt): void {
  assert.equal(receipt.schema_version, SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION);
  assert.equal(receipt.mode, "observe");
  assert.equal(receipt.shadow, true);
  assert.equal(receipt.blocking, false);
  assert.equal(receipt.telemetry.l1_tokens, 0);
  assert.ok(receipt.telemetry.l1_latency_ms >= 0);
  assert.equal(receipt.telemetry.manifest_sources.architecture_boundaries, "caller_supplied");
  assert.equal(receipt.telemetry.manifest_sources.retirement_registry, "caller_supplied");
  assert.deepEqual(receipt.not_measured, []);
  for (const finding of receipt.findings) {
    assert.equal(finding.shadow, true);
    assert.equal(finding.blocking, false);
    assert.ok(isFindingKind(finding.kind));
  }
}

test("7-PR fixture set strictly excludes #11574 and has calibrated expectations", () => {
  const numbers = SDLC_ANTI_ENTROPY_7PR_FIXTURES.map((fixture) => fixture.pr_number);
  assert.equal(SDLC_ANTI_ENTROPY_7PR_FIXTURES.length, 7);
  assert.deepEqual(numbers, [11629, 10656, 11725, 11766, 10889, 11582, 10886]);
  assert.equal(numbers.includes(11574), false);
  for (const fixture of SDLC_ANTI_ENTROPY_7PR_FIXTURES) {
    assert.equal(fixture.expected_verdict, fixture.ground_truth);
    assert.equal(fixture.request.mode, "observe");
    assert.equal(fixture.request.pr.number, fixture.pr_number);
    if (fixture.expected_verdict === "ARCH_VIOLATION") {
      assert.ok(fixture.expected_rule_codes.includes("DUAL_STACK_OVERLAP"));
    } else {
      assert.deepEqual(fixture.expected_rule_codes, []);
    }
  }
});

test("7-PR offline fixture regression matches verdicts, rule codes and telemetry without false positives", async () => {
  const summary: Array<{
    pr: number;
    verdict: string;
    lane: string;
    rules: string[];
    findings: string[];
  }> = [];
  for (const fixture of SDLC_ANTI_ENTROPY_7PR_FIXTURES) {
    const receipt = await evaluateSdlcAntiEntropyShadowPilot(fixture.request);
    assertShadowInvariants(receipt);
    assert.equal(receipt.pr.number, fixture.pr_number);
    assert.equal(receipt.pr.title, fixture.title);
    assert.equal(receipt.architecture_verdict, fixture.expected_verdict);
    assert.deepEqual(receipt.rule_codes, fixture.expected_rule_codes);
    assert.equal(receipt.anti_gaming_passed, true);
    assert.deepEqual(receipt.telemetry.scope_breakdown, fixture.expected_scope);
    assert.equal(receipt.telemetry.risk_lane, fixture.expected_risk_lane);
    assert.ok(receipt.telemetry.l2_latency_ms >= 0);

    if (fixture.expected_verdict === "ARCH_VIOLATION") {
      assert.equal(receipt.telemetry.risk_lane, "slow_lane");
      assert.equal(receipt.telemetry.l2_invoked, true);
      assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, false);
      assert.equal(receipt.telemetry.l2_reviewer, "deterministic_rubric");
      assert.equal(receipt.telemetry.l2_model, SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL);
      assert.equal(receipt.telemetry.l2_status, "ok");
      assert.equal(receipt.telemetry.l2_tokens_in, 0);
      assert.equal(receipt.telemetry.l2_tokens_out, 0);
      const overlap = receipt.findings.find((finding) =>
        finding.kind === "DUAL_STACK_OVERLAP"
      );
      assert.ok(overlap !== undefined, `#${fixture.pr_number} must emit DUAL_STACK_OVERLAP`);
      assert.equal(overlap.owner_evidence.canonical_owner_touched, false);
      assert.ok(overlap.owner_evidence.new_parallel_paths.length > 0);
      assert.deepEqual(overlap.owner_evidence.legacy_helpers_deleted, []);
      assert.equal(overlap.disposition, "confirmed");
      assert.equal(overlap.shadow, true);
      assert.equal(overlap.blocking, false);
      assert.ok(receipt.findings.some((finding) =>
        finding.kind === "BOUNDARY_VIOLATION"
      ));
    } else {
      assert.deepEqual(receipt.rule_codes, []);
      assert.equal(
        receipt.findings.some((finding: ShadowFinding) =>
          ARCHITECTURE_RULE_KINDS.has(finding.kind)
        ),
        false,
        `#${fixture.pr_number} must not emit false-positive architecture findings`,
      );
      assert.equal(
        receipt.findings.some((finding) => finding.kind === "ANTI_GAMING_ADVISORY"),
        false,
      );
      if (fixture.expected_risk_lane === "slow_lane") {
        assert.equal(receipt.telemetry.l2_invoked, true);
        assert.equal(receipt.telemetry.l2_reviewer, "deterministic_rubric");
        assert.equal(receipt.telemetry.l2_status, "ok");
        assert.equal(receipt.telemetry.secondary_signals_suppressed, true);
        const ratchet = receipt.findings.find((finding) =>
          finding.kind === "RATCHET_TELEMETRY"
        );
        assert.ok(ratchet !== undefined);
        assert.equal(ratchet.disposition, "telemetry_only");
        assert.equal(ratchet.severity, "info");
        assert.ok(
          receipt.findings.every((finding) => finding.disposition === "telemetry_only"),
        );
      } else {
        assert.equal(receipt.telemetry.l2_invoked, false);
        assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, true);
        assert.equal(receipt.telemetry.l2_status, "skipped_fast_lane");
        assert.equal(receipt.telemetry.secondary_signals_suppressed, false);
        assert.equal(receipt.findings.length, 0);
      }
    }
    summary.push({
      pr: fixture.pr_number,
      verdict: receipt.architecture_verdict,
      lane: receipt.telemetry.risk_lane,
      rules: receipt.rule_codes,
      findings: receipt.findings.map((finding) => `${finding.kind}:${finding.disposition}`),
    });
  }
  assert.equal(summary.length, 7);
  assert.deepEqual(
    summary.map(({ pr, verdict }) => ({ pr, verdict })),
    [
      { pr: 11629, verdict: "ARCH_VIOLATION" },
      { pr: 10656, verdict: "ARCH_VIOLATION" },
      { pr: 11725, verdict: "CLEAN" },
      { pr: 11766, verdict: "CLEAN" },
      { pr: 10889, verdict: "CLEAN" },
      { pr: 11582, verdict: "CLEAN" },
      { pr: 10886, verdict: "CLEAN" },
    ],
  );
});

test("fast-lane CLEAN fixtures stay CLEAN when full-cohort Layer 2 review is forced", async () => {
  const fastLaneFixtures: readonly ShadowPilotSevenPrFixture[] =
    SDLC_ANTI_ENTROPY_7PR_FIXTURES.filter((fixture) =>
      fixture.expected_risk_lane === "fast_lane"
    );
  assert.deepEqual(
    fastLaneFixtures.map((fixture) => fixture.pr_number),
    [11766, 10886],
  );
  for (const fixture of fastLaneFixtures) {
    const receipt = await evaluateSdlcAntiEntropyShadowPilot({
      ...fixture.request,
      force_full_cohort: true,
    });
    assertShadowInvariants(receipt);
    assert.equal(receipt.telemetry.risk_lane, "fast_lane");
    assert.equal(receipt.telemetry.l2_invoked, true);
    assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, false);
    assert.equal(receipt.telemetry.l2_reviewer, "deterministic_rubric");
    assert.equal(receipt.telemetry.l2_status, "ok");
    assert.equal(receipt.architecture_verdict, "CLEAN");
    assert.deepEqual(receipt.rule_codes, []);
  }
});
