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

test("7-PR fixtures carry pinned public commit metadata and real per-file stats", () => {
  const pinned: Record<number, { base: string; head: string; files: number; additions: number; deletions: number }> = {
    11629: {
      base: "743d360e35cbeda751fbcb2cf799e74db786af3f",
      head: "eaa7062e213ef31438ef07ea7c420b3b78f0751e",
      files: 47,
      additions: 8433,
      deletions: 406,
    },
    10656: {
      base: "711d12fac976a35dc43469e7f1edce56fd9200bc",
      head: "be860e4aac7c3246875b42dffe860468ca46b651",
      files: 8,
      additions: 6206,
      deletions: 340,
    },
    11725: {
      base: "d99c8343b0d2cf15fe4c03eb7b19e91e1ffae4f4",
      head: "9001d833fb155e3afa1feba1f8473dd8895b0800",
      files: 28,
      additions: 477,
      deletions: 210,
    },
    11766: {
      base: "0d7bf3f42c61c783be3b4cd0cba2a414259bf3ec",
      head: "de4dca6873649b94e4d572f2dfe5c9da6ec052e7",
      files: 8,
      additions: 293,
      deletions: 212,
    },
    10889: {
      base: "750cbbb6160f4f0e17df24f4595ec52e2419a8fe",
      head: "9c86e24d1eaaf0ff00f3c9b52cb146b5a80624b2",
      files: 5,
      additions: 1187,
      deletions: 6,
    },
    11582: {
      base: "db80f4cc9f5b1656ff57cf0dd00b251aa325f09d",
      head: "ce13b2bec8cf0a0d2ed108a3e2e41691d6def4ba",
      files: 5,
      additions: 505,
      deletions: 4,
    },
    10886: {
      base: "750cbbb6160f4f0e17df24f4595ec52e2419a8fe",
      head: "888692ba3ba8816da1eb3e71c7c5d48d63617f91",
      files: 9,
      additions: 93,
      deletions: 24,
    },
  };
  for (const fixture of SDLC_ANTI_ENTROPY_7PR_FIXTURES) {
    const expected = pinned[fixture.pr_number];
    assert.ok(expected !== undefined);
    assert.equal(fixture.metadata.repository, "loopx-project/loopx");
    assert.equal(fixture.metadata.number, fixture.pr_number);
    assert.equal(fixture.metadata.base_sha, expected.base);
    assert.equal(fixture.metadata.head_sha, expected.head);
    assert.match(fixture.metadata.base_sha, /^[0-9a-f]{40}$/);
    assert.match(fixture.metadata.head_sha, /^[0-9a-f]{40}$/);
    assert.equal(fixture.request.pr.number, fixture.metadata.number);
    assert.equal(fixture.request.pr.title, fixture.title);
    assert.equal(fixture.request.pr.state, fixture.metadata.state);
    assert.equal(fixture.request.pr.repository, fixture.metadata.repository);
    assert.equal(fixture.request.files.length, expected.files);
    const additions = fixture.request.files.reduce(
      (total, file) => total + file.additions,
      0,
    );
    const deletions = fixture.request.files.reduce(
      (total, file) => total + file.deletions,
      0,
    );
    assert.equal(additions, expected.additions);
    assert.equal(deletions, expected.deletions);
    assert.deepEqual(fixture.expected_scope.whole_pr, {
      files: expected.files,
      additions: expected.additions,
      deletions: expected.deletions,
      net: expected.additions - expected.deletions,
    });
    for (const file of fixture.request.files) {
      assert.ok(file.path.startsWith("./") === false);
      assert.ok(file.additions >= 0 && file.deletions >= 0);
      assert.ok(file.added_lines === undefined || file.added_lines.length > 0);
      assert.ok(file.deleted_lines === undefined || file.deleted_lines.length > 0);
    }
  }
  const byPr = new Map(
    SDLC_ANTI_ENTROPY_7PR_FIXTURES.map((fixture) => [fixture.pr_number, fixture]),
  );
  const inboxReactions = byPr.get(10886)?.request.files.find((file) =>
    file.path === "tests/extensions/test_lark_inbox_reactions.py"
  );
  assert.equal(inboxReactions?.additions, 37);
  assert.equal(inboxReactions?.deletions, 5);
  assert.ok(
    inboxReactions?.added_lines?.includes(
      "def test_default_policy_retains_received_reaction_through_processing_and_completion(",
    ),
  );
  const inboxReply = byPr.get(11766)?.request.files.find((file) =>
    file.path === "loopx/extensions/lark/inbox_reply.py"
  );
  assert.equal(inboxReply?.additions, 94);
  assert.equal(inboxReply?.deletions, 191);
  assert.ok(
    inboxReply?.deleted_lines?.includes(
      "def _private_root_readback_matches(message: Mapping[str, Any], chat_id: str) -> bool | None:",
    ),
  );
  const privateApi = byPr.get(11725)?.request.files.find((file) =>
    file.path === "loopx/extensions/lark/private_conversation_api.py"
  );
  assert.equal(privateApi?.additions, 0);
  assert.equal(privateApi?.deletions, 12);
  assert.equal(privateApi?.added_lines, undefined);
  const ingress = byPr.get(11582)?.request.files.find((file) =>
    file.path === "loopx/chat/ingress.py"
  );
  assert.equal(ingress?.additions, 5);
  assert.equal(ingress?.deletions, 0);
  const serialized = JSON.stringify(
    SDLC_ANTI_ENTROPY_7PR_FIXTURES.map((fixture) => fixture.request.files),
  );
  assert.equal(serialized.includes("legacy_hop_"), false);
  assert.equal(/assert\s+[A-Za-z0-9_]+_\d+\s*==\s*expected_\d+/.test(serialized), false);
  assert.equal(serialized.includes("test_generic_default_retains_received_reaction"), false);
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
