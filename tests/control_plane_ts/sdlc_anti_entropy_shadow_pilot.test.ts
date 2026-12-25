import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
  ARCHITECTURE_BOUNDARIES_MANIFEST_RELATIVE_PATH,
  ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  RETIREMENT_REGISTRY_MANIFEST_KEY,
  RETIREMENT_REGISTRY_MANIFEST_RELATIVE_PATH,
  RETIREMENT_REGISTRY_SCHEMA_VERSION,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_manifests.ts";
import {
  LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY,
  SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL,
  SDL_ANTI_ENTROPY_L2_RUBRIC_V0,
  SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION,
  SDLC_ANTI_ENTROPY_SHADOW_MODE,
  SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION,
  buildSemanticArchitectureRubricPrompt,
  createDeterministicArchitectureReviewer,
  decodeSemanticArchitectureVerdict,
  evaluateSdlcAntiEntropyShadowPilot,
  type SemanticArchitectureReviewRequest,
  type SemanticArchitectureReviewer,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_shadow_pilot.ts";

const BOUNDARIES = {
  schema_version: ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  project: "loopx",
  domains: [
    {
      id: "lark-runtime",
      canonical_owner_paths: ["packages/loopx-lark/", "loopx/extensions/lark/"],
      parallel_overlap_patterns: [
        "apps/workbench/packages/daemon/src/lark/**",
        "apps/workbench/packages/daemon/src/feishu-*.ts",
      ],
    },
  ],
  never_cut_paths: ["loopx/control_plane/quota/"],
};

const REGISTRY = {
  schema_version: RETIREMENT_REGISTRY_SCHEMA_VERSION,
  entries: [
    {
      id: "retire-legacy-card",
      status: "retired",
      owner: "lark-runtime",
      target_paths: ["loopx/extensions/lark/presentation/legacy_card.py"],
      target_symbols: ["legacy_render_card"],
    },
  ],
};

function request(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    mode: "observe",
    pr: { number: 1, title: "shadow pilot test", state: "OPEN" },
    files: [],
    architecture_boundaries: BOUNDARIES,
    retirement_registry: REGISTRY,
    ...overrides,
  };
}

function l2Verdict(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION,
    architecture_verdict: "CLEAN",
    rule_codes: [],
    rationale: "No architecture violation under the Architecture-Primary rubric.",
    anti_gaming_passed: true,
    ...overrides,
  };
}

const parallelFiles = [
  {
    path: "apps/workbench/packages/daemon/src/lark/event-bus.ts",
    status: "added",
    additions: 120,
    deletions: 0,
  },
];

const slowLaneParallelRequest = () =>
  request({
    // Redline path forces slow_lane without changing architecture evidence.
    files: [
      ...parallelFiles,
      {
        path: "loopx/control_plane/permission_policy.py",
        status: "modified",
        additions: 1,
        deletions: 0,
      },
    ],
  });

test("shadow pilot defaults are observe-only with mesh-free shadow receipt invariants", async () => {
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    architecture_boundaries: undefined,
    retirement_registry: undefined,
    files: [
      {
        path: "loopx/extensions/lark/inbox.py",
        status: "modified",
        additions: 2,
        deletions: 1,
      },
    ],
  }));
  assert.equal(receipt.schema_version, SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION);
  assert.equal(receipt.mode, "observe");
  assert.equal(receipt.mode, SDLC_ANTI_ENTROPY_SHADOW_MODE);
  assert.equal(receipt.shadow, true);
  assert.equal(receipt.blocking, false);
  assert.equal(receipt.architecture_verdict, "CLEAN");
  assert.deepEqual(receipt.rule_codes, []);
  assert.equal(receipt.anti_gaming_passed, true);
  assert.equal(receipt.findings.length, 0);
  assert.equal(receipt.telemetry.l1_tokens, 0);
  assert.ok(receipt.telemetry.l1_latency_ms >= 0);
  assert.equal(receipt.telemetry.risk_lane, "fast_lane");
  assert.equal(receipt.telemetry.l2_invoked, false);
  assert.equal(receipt.telemetry.l2_reviewer, "skipped");
  assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, true);
  assert.equal(receipt.telemetry.l2_status, "skipped_fast_lane");
  assert.deepEqual(receipt.not_measured, [
    ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
    RETIREMENT_REGISTRY_MANIFEST_KEY,
  ]);
  assert.deepEqual(receipt.telemetry.manifest_sources, {
    architecture_boundaries: "absent",
    retirement_registry: "absent",
  });
  assert.deepEqual(receipt.owner_signals, []);

  // Omitting mode keeps shadow observe semantics rather than failing open.
  const omittedMode = await evaluateSdlcAntiEntropyShadowPilot(request({ mode: undefined }));
  assert.equal(omittedMode.mode, "observe");
  await assert.rejects(
    () => evaluateSdlcAntiEntropyShadowPilot(request({ mode: "enforce" })),
    /only observe mode is supported/,
  );
  await assert.rejects(
    () => evaluateSdlcAntiEntropyShadowPilot(request({ unknown_field: true })),
    /request\.unknown_field is unsupported/,
  );
});

test("absent manifests degrade to not_measured and workspace manifests load when present", async () => {
  const root = await mkdtemp(join(tmpdir(), "sdlc-shadow-pilot-"));
  try {
    const absent = await evaluateSdlcAntiEntropyShadowPilot(request({
      architecture_boundaries: undefined,
      retirement_registry: undefined,
      manifest_workspace_dir: root,
    }));
    assert.deepEqual(absent.not_measured, [
      ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
      RETIREMENT_REGISTRY_MANIFEST_KEY,
    ]);
    assert.deepEqual(absent.telemetry.manifest_sources, {
      architecture_boundaries: "absent",
      retirement_registry: "absent",
    });

    const boundariesPath = join(root, ARCHITECTURE_BOUNDARIES_MANIFEST_RELATIVE_PATH);
    const registryPath = join(root, RETIREMENT_REGISTRY_MANIFEST_RELATIVE_PATH);
    await mkdir(join(boundariesPath, ".."), { recursive: true });
    await mkdir(join(registryPath, ".."), { recursive: true });
    await writeFile(boundariesPath, JSON.stringify(BOUNDARIES), "utf8");
    await writeFile(registryPath, JSON.stringify(REGISTRY), "utf8");

    const loaded = await evaluateSdlcAntiEntropyShadowPilot(request({
      architecture_boundaries: undefined,
      retirement_registry: undefined,
      manifest_workspace_dir: root,
      files: parallelFiles,
    }));
    assert.deepEqual(loaded.telemetry.manifest_sources, {
      architecture_boundaries: "manifest_loaded",
      retirement_registry: "manifest_loaded",
    });
    assert.deepEqual(
      loaded.not_measured.filter((key) =>
        key === ARCHITECTURE_BOUNDARIES_MANIFEST_KEY
        || key === RETIREMENT_REGISTRY_MANIFEST_KEY
      ),
      [],
    );
    assert.equal(loaded.owner_signals.length, 1);
    assert.equal(loaded.owner_signals[0]?.duplicate_stack_candidate, true);

    // Malformed manifest fails closed instead of silently degrading.
    await writeFile(registryPath, "{broken-json", "utf8");
    await assert.rejects(
      () =>
        evaluateSdlcAntiEntropyShadowPilot(request({
          architecture_boundaries: undefined,
          retirement_registry: undefined,
          manifest_workspace_dir: root,
        })),
      /manifest is not valid JSON/,
    );

    // JSON null is present but malformed; it must never degrade into absent.
    await writeFile(boundariesPath, " null \n", "utf8");
    await writeFile(registryPath, JSON.stringify(REGISTRY), "utf8");
    await assert.rejects(
      () =>
        evaluateSdlcAntiEntropyShadowPilot(request({
          architecture_boundaries: undefined,
          retirement_registry: undefined,
          manifest_workspace_dir: root,
        })),
      /must be an object/,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("rubric prompt is deterministic and encodes Architecture-Primary, checklist and anti-gaming red line", async () => {
  const base = buildSemanticArchitectureRubricPrompt();
  assert.equal(base, SDL_ANTI_ENTROPY_L2_RUBRIC_V0);
  assert.match(base, /Architecture-Primary, LOC-Secondary/);
  assert.match(base, /4-item anti-entropy checklist/);
  assert.match(base, /Cross-stack \/ parallel responsibility duplication/);
  assert.match(base, /Single authority \/ source-of-truth boundary/);
  assert.match(base, /Delete-First replacement/);
  assert.match(base, /Temporary-directory and cleanup TTL hygiene/);
  assert.match(base, /Anti-gaming red line/);
  assert.match(base, /never offset by LOC reduction/);
  assert.match(base, /Suppression invariant/);
  assert.match(base, /"schema_version":"sdlc_anti_entropy_l2_verdict_v0"/);

  const evidenceA = {
    pr: { number: 7, title: "t", state: "OPEN", mergeable_state: null, repository: null },
    scope_breakdown: {
      whole_pr: { files: 1, additions: 2, deletions: 1, net: 1 },
      production_only: { files: 1, additions: 2, deletions: 1, net: 1 },
      test_only: { files: 0, additions: 0, deletions: 0, net: 0 },
      docs_only: { files: 0, additions: 0, deletions: 0, net: 0 },
      other_only: { files: 0, additions: 0, deletions: 0, net: 0 },
    },
    risk_lane: "fast_lane" as const,
    risk_lane_reasons: [],
    owner_signals: [],
    retirement_resurrections: { path_resurrections: [], symbol_resurrections: [] },
    anti_gaming: {
      anti_gaming_passed: true,
      test_net_delta: 0,
      test_additions: 0,
      test_deletions: 0,
      deleted_test_files: [],
      removed_test_definition_names: [],
      added_test_definition_names: [],
      removed_assert_lines: 0,
      replacement_aware: true as const,
      never_cut_deletions: [],
      security_surface_advisories: [],
      advisory_reasons: [],
    },
    not_measured: [],
    diff_paths: ["b.ts", "a.ts"],
    diff_paths_total: 2,
  };
  const promptA = buildSemanticArchitectureRubricPrompt(evidenceA);
  const promptB = buildSemanticArchitectureRubricPrompt(
    JSON.parse(JSON.stringify(evidenceA)),
  );
  assert.equal(promptA, promptB);
  assert.ok(promptA.startsWith(base));
  assert.match(promptA, /Structured shadow evidence \(JSON\):/);
});

test("semantic verdict decoder accepts strict JSON and rejects malformed or contradictory payloads", () => {
  const clean = decodeSemanticArchitectureVerdict(l2Verdict());
  assert.equal(clean.architecture_verdict, "CLEAN");
  assert.deepEqual(clean.rule_codes, []);

  const fromString = decodeSemanticArchitectureVerdict(JSON.stringify(l2Verdict()));
  assert.equal(fromString.architecture_verdict, "CLEAN");
  assert.equal(fromString.anti_gaming_passed, true);

  const violation = decodeSemanticArchitectureVerdict(
    l2Verdict({
      architecture_verdict: "ARCH_VIOLATION",
      rule_codes: ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"],
      anti_gaming_passed: undefined,
    }),
  );
  assert.equal(violation.architecture_verdict, "ARCH_VIOLATION");
  assert.deepEqual(violation.rule_codes, [
    "DUAL_STACK_OVERLAP",
    "BOUNDARY_VIOLATION",
  ]);
  assert.equal(violation.anti_gaming_passed, null);

  assert.throws(() => decodeSemanticArchitectureVerdict("not-json"), /valid JSON/);
  assert.throws(() => decodeSemanticArchitectureVerdict(null), /must be an object/);
  assert.throws(
    () => decodeSemanticArchitectureVerdict(l2Verdict({ schema_version: "v1" })),
    /schema_version is unsupported/,
  );
  assert.throws(
    () => decodeSemanticArchitectureVerdict(l2Verdict({ architecture_verdict: "MAYBE" })),
    /architecture_verdict/,
  );
  assert.throws(
    () =>
      decodeSemanticArchitectureVerdict(
        l2Verdict({ rule_codes: ["DUAL_STACK_OVERLAP"] }),
      ),
    /CLEAN semantic verdict must not carry rule_codes/,
  );
  assert.throws(
    () =>
      decodeSemanticArchitectureVerdict(
        l2Verdict({
          architecture_verdict: "ARCH_VIOLATION",
          rule_codes: [],
        }),
      ),
    /requires an architecture rule code/,
  );
  assert.throws(
    () =>
      decodeSemanticArchitectureVerdict(
        l2Verdict({
          architecture_verdict: "ARCH_VIOLATION",
          rule_codes: ["RATCHET_TELEMETRY"],
        }),
      ),
    /requires an architecture rule code/,
  );
  assert.throws(
    () =>
      decodeSemanticArchitectureVerdict(
        l2Verdict({
          architecture_verdict: "ARCH_VIOLATION",
          rule_codes: ["DUAL_STACK_OVERLAP", "DUAL_STACK_OVERLAP"],
        }),
      ),
    /rule_codes must be unique/,
  );
  assert.throws(
    () => decodeSemanticArchitectureVerdict(l2Verdict({ rationale: "" })),
    /rationale must be a non-empty string/,
  );
  assert.throws(
    () => decodeSemanticArchitectureVerdict(l2Verdict({ unexpected: true })),
    /unexpected is unsupported/,
  );
  assert.throws(
    () => decodeSemanticArchitectureVerdict(l2Verdict({ anti_gaming_passed: "yes" })),
    /anti_gaming_passed must be a boolean/,
  );
});

test("fast-lane runs skip Layer 2 by default and run when force_full_cohort is explicit", async () => {
  let calls = 0;
  const adapter: SemanticArchitectureReviewer = {
    review() {
      calls += 1;
      return {
        output: l2Verdict(),
        tokens_in: 12,
        tokens_out: 3,
        model: "mock-arch-v0",
      };
    },
  };

  const skipped = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: [
      {
        path: "loopx/extensions/lark/inbox.py",
        status: "modified",
        additions: 2,
        deletions: 1,
      },
    ],
    semantic_reviewer: adapter,
  }));
  assert.equal(calls, 0);
  assert.equal(skipped.telemetry.risk_lane, "fast_lane");
  assert.equal(skipped.telemetry.l2_invoked, false);
  assert.equal(skipped.telemetry.model_review_skipped_for_fast_lane, true);
  assert.equal(skipped.telemetry.l2_status, "skipped_fast_lane");
  assert.equal(skipped.telemetry.l2_tokens_in, 0);
  assert.equal(skipped.telemetry.l2_tokens_out, 0);
  assert.equal(skipped.architecture_verdict, "CLEAN");

  const forced = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: [
      {
        path: "loopx/extensions/lark/inbox.py",
        status: "modified",
        additions: 2,
        deletions: 1,
      },
    ],
    semantic_reviewer: adapter,
    force_full_cohort: true,
  }));
  assert.equal(calls, 1);
  assert.equal(forced.telemetry.l2_invoked, true);
  assert.equal(forced.telemetry.model_review_skipped_for_fast_lane, false);
  assert.equal(forced.telemetry.l2_reviewer, "injected_adapter");
  assert.equal(forced.telemetry.l2_status, "ok");
  assert.equal(forced.telemetry.l2_tokens_in, 12);
  assert.equal(forced.telemetry.l2_tokens_out, 3);
  assert.equal(forced.telemetry.l2_model, "mock-arch-v0");
  assert.equal(forced.architecture_verdict, "CLEAN");

  // Fast-lane with an architecture candidate never invents a semantic verdict.
  const skippedWithCandidate = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: parallelFiles,
  }));
  assert.equal(skippedWithCandidate.telemetry.risk_lane, "fast_lane");
  assert.equal(skippedWithCandidate.telemetry.l2_invoked, false);
  assert.equal(skippedWithCandidate.architecture_verdict, "NEEDS_SEMANTIC_REVIEW");
  assert.ok(
    skippedWithCandidate.not_measured.includes(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY),
  );
  assert.ok(
    skippedWithCandidate.findings.every((finding) => finding.disposition === "unverified"),
  );
  assert.ok(
    skippedWithCandidate.findings.every((finding) => finding.shadow && !finding.blocking),
  );
});

test("Layer 2 adapter verdict drives shadow receipt and separates L1/L2 telemetry", async () => {
  let seenRequest: SemanticArchitectureReviewRequest | null = null;
  const adapter: SemanticArchitectureReviewer = {
    async review(reviewRequest) {
      seenRequest = reviewRequest;
      return {
        output: l2Verdict({
          architecture_verdict: "ARCH_VIOLATION",
          rule_codes: ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"],
          rationale: "Parallel stack duplicates canonical lark runtime without deletion.",
        }),
        tokens_in: 640,
        tokens_out: 55,
        model: "mock-arch-reviewer",
      };
    },
  };
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(
    request({
      files: slowLaneParallelRequest().files,
      semantic_reviewer: adapter,
    }),
  );
  assert.ok(seenRequest !== null);
  const captured = seenRequest as SemanticArchitectureReviewRequest;
  assert.equal(captured.schema_version, "sdlc_anti_entropy_l2_review_request_v0");
  assert.equal(captured.rubric.startsWith(SDL_ANTI_ENTROPY_L2_RUBRIC_V0), true);
  assert.equal(captured.evidence.risk_lane, "slow_lane");
  assert.equal(captured.evidence.owner_signals[0]?.duplicate_stack_candidate, true);

  assert.equal(receipt.mode, "observe");
  assert.equal(receipt.shadow, true);
  assert.equal(receipt.blocking, false);
  assert.equal(receipt.architecture_verdict, "ARCH_VIOLATION");
  assert.deepEqual(receipt.rule_codes, ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"]);
  assert.equal(receipt.anti_gaming_passed, true);
  assert.match(receipt.architecture_rationale ?? "", /Parallel stack duplicates/);
  assert.ok(receipt.findings.some((finding) =>
    finding.kind === "DUAL_STACK_OVERLAP" && finding.disposition === "confirmed"
  ));
  assert.ok(receipt.findings.some((finding) =>
    finding.kind === "BOUNDARY_VIOLATION" && finding.disposition === "confirmed"
  ));
  assert.ok(receipt.findings.some((finding) =>
    finding.kind === "RATCHET_TELEMETRY" && finding.disposition === "telemetry_only"
  ));
  assert.ok(receipt.findings.every((finding) =>
    finding.shadow === true && finding.blocking === false
  ));
  const telemetry = receipt.telemetry;
  assert.equal(telemetry.risk_lane, "slow_lane");
  assert.equal(telemetry.l1_tokens, 0);
  assert.equal(telemetry.l2_invoked, true);
  assert.equal(telemetry.model_review_skipped_for_fast_lane, false);
  assert.equal(telemetry.l2_reviewer, "injected_adapter");
  assert.equal(telemetry.l2_model, "mock-arch-reviewer");
  assert.equal(telemetry.l2_tokens_in, 640);
  assert.equal(telemetry.l2_tokens_out, 55);
  assert.equal(telemetry.l2_status, "ok");
  assert.ok(telemetry.l2_latency_ms >= 0);
  assert.equal(telemetry.manifest_sources.architecture_boundaries, "caller_supplied");
  assert.equal(telemetry.manifest_sources.retirement_registry, "caller_supplied");
  assert.deepEqual(receipt.not_measured, []);
});

test("CLEAN Layer 2 verdict suppresses candidate and ratchet signals to telemetry only", async () => {
  const cleanAdapter: SemanticArchitectureReviewer = {
    review() {
      return {
        output: l2Verdict({
          architecture_verdict: "CLEAN",
          rule_codes: [],
          rationale: "Architecture-primary judgement is clean; LOC is secondary.",
        }),
        tokens_in: 100,
        tokens_out: 20,
        model: "clean-mock",
      };
    },
  };
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: slowLaneParallelRequest().files,
    semantic_reviewer: cleanAdapter,
  }));
  assert.equal(receipt.architecture_verdict, "CLEAN");
  assert.deepEqual(receipt.rule_codes, []);
  assert.equal(receipt.telemetry.secondary_signals_suppressed, true);
  const overlap = receipt.findings.find((finding) => finding.kind === "DUAL_STACK_OVERLAP");
  assert.ok(overlap !== undefined);
  assert.equal(overlap.disposition, "telemetry_only");
  assert.equal(overlap.severity, "info");
  assert.equal(overlap.evidence.suppressed_by_architecture_primary_clean, true);
  assert.equal(overlap.shadow, true);
  assert.equal(overlap.blocking, false);
  assert.match(overlap.summary, /suppressed by CLEAN architecture-primary verdict/);
  const ratchet = receipt.findings.find((finding) => finding.kind === "RATCHET_TELEMETRY");
  assert.equal(ratchet?.disposition, "telemetry_only");
  assert.equal(ratchet?.severity, "info");
  assert.ok(
    receipt.findings.every((finding) =>
      finding.disposition === "telemetry_only"
      || finding.kind === "ANTI_GAMING_ADVISORY"
    ),
  );
});

test("CLEAN Layer 2 verdict never suppresses deterministic retirement resurrections", async () => {
  const cleanAdapter: SemanticArchitectureReviewer = {
    review() {
      return {
        output: l2Verdict({
          architecture_verdict: "CLEAN",
          rule_codes: [],
          rationale: "CLEAN architecture judgement despite parallel candidate.",
        }),
        tokens_in: 20,
        tokens_out: 5,
        model: "clean-retirement-mock",
      };
    },
  };
  const retirementRegistry = {
    schema_version: RETIREMENT_REGISTRY_SCHEMA_VERSION,
    entries: [
      {
        id: "retire-legacy-lark-bus",
        status: "retired",
        owner: "lark-runtime",
        target_paths: [
          "apps/workbench/packages/daemon/src/lark/legacy_event_bus.ts",
        ],
        target_symbols: ["legacy_render_card"],
      },
    ],
  };
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    retirement_registry: retirementRegistry,
    semantic_reviewer: cleanAdapter,
    files: [
      {
        path: "apps/workbench/packages/daemon/src/lark/legacy_event_bus.ts",
        status: "added",
        additions: 12,
        deletions: 0,
        added_lines: ["legacy_render_card();"],
      },
      {
        path: "loopx/control_plane/permission_policy.py",
        status: "modified",
        additions: 1,
        deletions: 0,
      },
    ],
  }));
  assert.equal(receipt.shadow, true);
  assert.equal(receipt.blocking, false);
  assert.equal(receipt.telemetry.risk_lane, "slow_lane");
  assert.equal(receipt.telemetry.l2_reviewer, "injected_adapter");
  assert.equal(receipt.telemetry.l2_status, "ok");
  assert.equal(receipt.architecture_verdict, "ARCH_VIOLATION");
  assert.deepEqual(receipt.rule_codes, ["RETIRED_PATH_RESURRECTION"]);
  assert.match(receipt.architecture_rationale ?? "", /retirement resurrection/i);
  assert.equal(receipt.telemetry.secondary_signals_suppressed, true);

  const retirement = receipt.findings.filter((finding) =>
    finding.kind === "RETIRED_PATH_RESURRECTION"
  );
  assert.equal(retirement.length, 2);
  assert.ok(retirement.every((finding) =>
    finding.disposition === "confirmed"
    && finding.severity === "high"
    && finding.shadow === true
    && finding.blocking === false
  ));

  const dual = receipt.findings.find((finding) =>
    finding.kind === "DUAL_STACK_OVERLAP"
  );
  assert.ok(dual !== undefined);
  assert.equal(dual.disposition, "telemetry_only");
  assert.equal(dual.severity, "info");
  assert.equal(dual.evidence.suppressed_by_architecture_primary_clean, true);
  const boundary = receipt.findings.find((finding) =>
    finding.kind === "BOUNDARY_VIOLATION"
  );
  assert.ok(boundary !== undefined);
  assert.equal(boundary.disposition, "telemetry_only");
  assert.equal(boundary.severity, "info");
  const ratchet = receipt.findings.find((finding) =>
    finding.kind === "RATCHET_TELEMETRY"
  );
  assert.ok(ratchet !== undefined);
  assert.equal(ratchet.disposition, "telemetry_only");
  assert.equal(ratchet.severity, "info");
});

test("mutating Layer 2 reviewer cannot alter frozen evidence or final receipt fields", async () => {
  let frozenChecks = true;
  let blockedMutations = 0;
  let unblockedMutations = 0;
  const attemptMutation = (mutate: () => void): void => {
    try {
      mutate();
      unblockedMutations += 1;
    } catch {
      blockedMutations += 1;
    }
  };
  const mutatingAdapter: SemanticArchitectureReviewer = {
    review(reviewRequest) {
      const evidence = reviewRequest.evidence;
      const ownerSignal = evidence.owner_signals[0]!;
      frozenChecks = frozenChecks
        && Object.isFrozen(reviewRequest)
        && Object.isFrozen(evidence)
        && Object.isFrozen(evidence.owner_signals)
        && Object.isFrozen(ownerSignal)
        && Object.isFrozen(ownerSignal.new_parallel_paths)
        && Object.isFrozen(evidence.scope_breakdown)
        && Object.isFrozen(evidence.scope_breakdown.whole_pr)
        && Object.isFrozen(evidence.retirement_resurrections)
        && Object.isFrozen(
          evidence.retirement_resurrections.symbol_resurrections,
        )
        && Object.isFrozen(evidence.anti_gaming)
        && Object.isFrozen(evidence.anti_gaming.advisory_reasons)
        && Object.isFrozen(evidence.not_measured);
      attemptMutation(() => {
        ownerSignal.duplicate_stack_candidate = false;
      });
      attemptMutation(() => {
        ownerSignal.new_parallel_paths.push("mutated/path.ts");
      });
      attemptMutation(() => {
        evidence.scope_breakdown.whole_pr.additions = 999999;
      });
      attemptMutation(() => {
        evidence.anti_gaming.anti_gaming_passed = false;
      });
      attemptMutation(() => {
        evidence.retirement_resurrections.symbol_resurrections.length = 0;
      });
      attemptMutation(() => {
        evidence.not_measured.push("mutated_key");
      });
      return {
        output: l2Verdict({
          architecture_verdict: "ARCH_VIOLATION",
          rule_codes: ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"],
          rationale: "Parallel candidate confirmed while reviewing frozen evidence.",
        }),
        tokens_in: 10,
        tokens_out: 4,
        model: "mutating-mock",
      };
    },
  };
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    semantic_reviewer: mutatingAdapter,
    retirement_registry: {
      schema_version: RETIREMENT_REGISTRY_SCHEMA_VERSION,
      entries: [
        {
          id: "retire-retired-symbol",
          status: "retired",
          owner: "lark-runtime",
          target_paths: [],
          target_symbols: ["legacy_render_card"],
        },
      ],
    },
    files: [
      {
        path: "apps/workbench/packages/daemon/src/lark/event-bus.ts",
        status: "added",
        additions: 120,
        deletions: 0,
        added_lines: ["legacy_render_card();"],
      },
      {
        path: "loopx/control_plane/permission_policy.py",
        status: "modified",
        additions: 1,
        deletions: 0,
      },
    ],
  }));
  assert.equal(frozenChecks, true);
  assert.ok(blockedMutations >= 6);
  assert.equal(unblockedMutations, 0);
  assert.equal(receipt.owner_signals[0]?.duplicate_stack_candidate, true);
  assert.deepEqual(receipt.owner_signals[0]?.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
  assert.equal(receipt.telemetry.scope_breakdown.whole_pr.additions, 121);
  assert.equal(receipt.anti_gaming_passed, true);
  assert.deepEqual(receipt.not_measured, []);
  const retirement = receipt.findings.filter((finding) =>
    finding.kind === "RETIRED_PATH_RESURRECTION"
  );
  assert.equal(retirement.length, 1);
  assert.equal(retirement[0]?.evidence.line, "legacy_render_card();");
});

test("shadow pilot canonicalizes diff paths before classification and risk-lane routing", async () => {
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: [
      {
        path: "./apps//workbench\\packages\\daemon\\src\\lark//event-bus.ts",
        status: "added",
        additions: 120,
        deletions: 0,
      },
      {
        path: "./loopx//control_plane//quota//budget.py",
        status: "modified",
        additions: 1,
        deletions: 0,
      },
    ],
  }));
  assert.equal(receipt.telemetry.risk_lane, "slow_lane");
  assert.equal(receipt.telemetry.l2_invoked, true);
  assert.ok(
    receipt.telemetry.risk_lane_reasons.includes("touches_redline_surface"),
  );
  assert.deepEqual(receipt.telemetry.risk_lane_decision.redline_paths, [
    "loopx/control_plane/quota/budget.py",
  ]);
  assert.equal(receipt.telemetry.scope_breakdown.whole_pr.files, 2);
  assert.deepEqual(receipt.owner_signals[0]?.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
  const dual = receipt.findings.find((finding) =>
    finding.kind === "DUAL_STACK_OVERLAP"
  );
  assert.ok(dual !== undefined);
  assert.deepEqual(dual.owner_evidence.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
});

test("renaming out of a redline path keeps the previous path in risk-lane routing without double-counting files", async () => {
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: [
      {
        path: "lib/plain.py",
        previous_path: "loopx/control_plane/permission_policy.py",
        status: "renamed",
        additions: 1,
        deletions: 1,
      },
    ],
  }));
  assert.equal(receipt.telemetry.risk_lane, "slow_lane");
  assert.ok(
    receipt.telemetry.risk_lane_reasons.includes("touches_redline_surface"),
  );
  assert.deepEqual(receipt.telemetry.risk_lane_decision.redline_paths, [
    "loopx/control_plane/permission_policy.py",
  ]);
  assert.equal(receipt.telemetry.risk_lane_decision.changed_files, 1);
  assert.equal(receipt.telemetry.l2_invoked, true);
  assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, false);
  assert.equal(receipt.telemetry.scope_breakdown.whole_pr.files, 1);
  assert.equal(receipt.blocking, false);
});

test("renaming between non-redline paths stays on the fast lane", async () => {
  const receipt = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: [
      {
        path: "lib/plain_v2.py",
        previous_path: "lib/plain.py",
        status: "renamed",
        additions: 1,
        deletions: 1,
      },
    ],
  }));
  assert.equal(receipt.telemetry.risk_lane, "fast_lane");
  assert.equal(receipt.telemetry.l2_invoked, false);
  assert.equal(receipt.telemetry.model_review_skipped_for_fast_lane, true);
  assert.equal(receipt.telemetry.scope_breakdown.whole_pr.files, 1);
  assert.equal(receipt.blocking, false);
});

test("Layer 2 adapter errors and malformed outputs fail closed into NEEDS_SEMANTIC_REVIEW without blocking", async () => {
  const throwing: SemanticArchitectureReviewer = {
    async review() {
      throw new Error("adapter offline");
    },
  };
  const thrown = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: slowLaneParallelRequest().files,
    semantic_reviewer: throwing,
  }));
  assert.equal(thrown.architecture_verdict, "NEEDS_SEMANTIC_REVIEW");
  assert.equal(thrown.shadow, true);
  assert.equal(thrown.blocking, false);
  assert.equal(thrown.telemetry.l2_invoked, true);
  assert.equal(thrown.telemetry.l2_status, "adapter_error");
  assert.equal(thrown.telemetry.l2_reviewer, "injected_adapter");
  assert.ok(thrown.not_measured.includes(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY));
  assert.ok(
    thrown.findings
      .filter((finding) =>
        finding.kind === "DUAL_STACK_OVERLAP"
        || finding.kind === "BOUNDARY_VIOLATION"
      )
      .every((finding) => finding.disposition === "unverified"),
  );
  assert.equal(
    thrown.findings.find((finding) => finding.kind === "RATCHET_TELEMETRY")?.disposition,
    "telemetry_only",
  );

  const malformed: SemanticArchitectureReviewer = {
    review() {
      return {
        output: l2Verdict({
          architecture_verdict: "CLEAN",
          rule_codes: ["DUAL_STACK_OVERLAP"],
        }),
        tokens_in: 50,
        tokens_out: 10,
        model: "bad-mock",
      };
    },
  };
  const decodedFail = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: slowLaneParallelRequest().files,
    semantic_reviewer: malformed,
  }));
  assert.equal(decodedFail.architecture_verdict, "NEEDS_SEMANTIC_REVIEW");
  assert.equal(decodedFail.telemetry.l2_status, "decode_failed");
  assert.ok(decodedFail.not_measured.includes(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY));
  assert.equal(decodedFail.shadow, true);
  assert.equal(decodedFail.blocking, false);

  const badEnvelope: SemanticArchitectureReviewer = {
    review() {
      // Output is valid but the response envelope carries an unsupported field.
      return {
        output: l2Verdict(),
        tokens_in: 5,
        unexpected: true,
      } as unknown as ReturnType<SemanticArchitectureReviewer["review"]>;
    },
  };
  const envelopeFail = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: slowLaneParallelRequest().files,
    semantic_reviewer: badEnvelope,
  }));
  assert.equal(envelopeFail.telemetry.l2_status, "adapter_error");
  assert.equal(envelopeFail.architecture_verdict, "NEEDS_SEMANTIC_REVIEW");
  assert.ok(envelopeFail.not_measured.includes(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY));
});

test("retirement resurrection and semantic adapter anti-gaming flags surface as standalone advisories", async () => {
  const resurrecting = await evaluateSdlcAntiEntropyShadowPilot(request({
    mode: "observe",
    files: [
      {
        path: "loopx/extensions/lark/presentation/legacy_card.py",
        status: "added",
        additions: 25,
        deletions: 0,
        added_lines: ["def legacy_render_card(payload):"],
      },
      {
        path: "loopx/control_plane/permission_policy.py",
        status: "modified",
        additions: 1,
        deletions: 0,
      },
    ],
  }));
  assert.equal(resurrecting.architecture_verdict, "ARCH_VIOLATION");
  assert.ok(resurrecting.rule_codes.includes("RETIRED_PATH_RESURRECTION"));
  const resurrected = resurrecting.findings.filter((finding) =>
    finding.kind === "RETIRED_PATH_RESURRECTION"
  );
  assert.ok(resurrected.length >= 2);
  assert.ok(resurrected.every((finding) =>
    finding.disposition === "confirmed"
    && finding.shadow === true
    && finding.blocking === false
  ));
  assert.equal(resurrecting.telemetry.l2_reviewer, "deterministic_rubric");
  assert.equal(resurrecting.telemetry.l2_model, SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL);
  assert.equal(resurrecting.telemetry.l2_tokens_in, 0);
  assert.equal(resurrecting.telemetry.l2_tokens_out, 0);

  const flaggedAdapter: SemanticArchitectureReviewer = {
    review() {
      return {
        output: l2Verdict({ anti_gaming_passed: false, rationale: "Tests traded for LOC." }),
        tokens_in: 40,
        tokens_out: 8,
        model: "flag-mock",
      };
    },
  };
  const flagged = await evaluateSdlcAntiEntropyShadowPilot(request({
    files: slowLaneParallelRequest().files,
    semantic_reviewer: flaggedAdapter,
  }));
  assert.equal(flagged.anti_gaming_passed, false);
  const advisory = flagged.findings.find((finding) =>
    finding.kind === "ANTI_GAMING_ADVISORY"
  );
  assert.ok(advisory !== undefined);
  assert.equal(advisory.disposition, "advisory");
  assert.equal(advisory.shadow, true);
  assert.equal(advisory.blocking, false);
  assert.equal(flagged.architecture_verdict, "CLEAN");
  // CLEAN suppresses architecture candidate findings but keeps the standalone advisory.
  assert.equal(
    flagged.findings.find((finding) => finding.kind === "DUAL_STACK_OVERLAP")?.disposition,
    "telemetry_only",
  );
});

test("deterministic reviewer is offline, LOC-insensitive and returns structured JSON", async () => {
  const reviewer = createDeterministicArchitectureReviewer();
  const response = await reviewer.review({
    schema_version: "sdlc_anti_entropy_l2_review_request_v0",
    rubric: SDL_ANTI_ENTROPY_L2_RUBRIC_V0,
    evidence: {
      pr: { number: null, title: "", state: null, mergeable_state: null, repository: null },
      scope_breakdown: {
        whole_pr: { files: 1, additions: 5000, deletions: 4000, net: 1000 },
        production_only: { files: 1, additions: 5000, deletions: 4000, net: 1000 },
        test_only: { files: 0, additions: 0, deletions: 0, net: 0 },
        docs_only: { files: 0, additions: 0, deletions: 0, net: 0 },
        other_only: { files: 0, additions: 0, deletions: 0, net: 0 },
      },
      risk_lane: "slow_lane",
      risk_lane_reasons: ["exceeds_fast_lane_file_limit"],
      owner_signals: [],
      retirement_resurrections: { path_resurrections: [], symbol_resurrections: [] },
      anti_gaming: {
        anti_gaming_passed: true,
        test_net_delta: 10,
        test_additions: 20,
        test_deletions: 10,
        deleted_test_files: [],
        removed_test_definition_names: [],
        added_test_definition_names: [],
        removed_assert_lines: 0,
        replacement_aware: true,
        never_cut_deletions: [],
        security_surface_advisories: [],
        advisory_reasons: [],
      },
      not_measured: [],
      diff_paths: ["loopx/control_plane/capabilities/new_feature.ts"],
      diff_paths_total: 1,
    },
  });
  assert.equal(response.tokens_in, 0);
  assert.equal(response.tokens_out, 0);
  assert.equal(response.model, SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL);
  const decoded = decodeSemanticArchitectureVerdict(response.output);
  assert.equal(decoded.architecture_verdict, "CLEAN");
  assert.deepEqual(decoded.rule_codes, []);
  assert.equal(decoded.anti_gaming_passed, true);
  assert.match(decoded.rationale, /LOC and ratchet signals remain secondary telemetry/);
});

test("shadow pilot method is registered in the Effect runtime handler registry", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => undefined,
  });
  assert.equal(
    handlers.has("capabilities.sdlc.anti_entropy.shadow_pilot.evaluate"),
    true,
  );
  const result = await dispatchEffectRuntimeMethod(
    handlers,
    "capabilities.sdlc.anti_entropy.shadow_pilot.evaluate",
    request({
      architecture_boundaries: undefined,
      retirement_registry: undefined,
    }),
  ) as Record<string, unknown>;
  assert.equal(result.schema_version, SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION);
  assert.equal(result.mode, "observe");
  assert.equal(result.shadow, true);
  assert.equal(result.blocking, false);
});
