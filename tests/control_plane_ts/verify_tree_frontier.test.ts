import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import test from "node:test";
import {
  INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION,
  LOOPX_VERIFY_TREE_PACK,
  VERIFY_TREE_FRONTIER_SCHEMA_VERSION,
  evaluateVerifyTreeDrift,
  projectVerifyTreeFrontier,
  projectVerifyTreeFrontierFromRuntime,
  type DomainVerifyTreePack,
  type ExternalPackBindingResult,
} from "../../loopx/control_plane/verify_tree/index.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";

function makeCustomDomainPack(overrides?: {
  sys2Maturity?: "planned_gap" | "qualified_on_main";
}): DomainVerifyTreePack {
  const sys2Maturity = overrides?.sys2Maturity ?? "planned_gap";
  const dummyLeaf = (id: string) => ({
    id,
    runner: "cli_blackbox" as const,
    path: `tests/${id}.test.ts`,
    lifecycle: "active" as const,
    writeBoundaryIsolated: true,
    summary: `Leaf ${id}`,
  });
  return {
    packId: "byoc-vertical-rsi-pack",
    packVersion: "0.1.0",
    zeroEgressRequired: true,
    rfcPair: ["docs/domain-rfc.md", "docs/domain-rfc.zh-CN.md"],
    rootOutcome: {
      kind: "root_outcome",
      id: "L0",
      statement: "Deliver verified domain optimization within zero-egress boundaries.",
      metaInvariants: [
        { id: "M1", title: "Behavior-Before-Efficiency", rule: "Mandatory behavior gates precede efficiency." },
        { id: "M2", title: "Subtraction", rule: "Remove superseded shims." },
        { id: "M3", title: "Write-Boundary Isolation", rule: "Adjudicating packs stay outside solver scope." },
      ],
      domainIds: ["DOM-1"],
    },
    domains: [
      { kind: "domain", id: "DOM-1", title: "Vertical Optimization", journeyIds: ["J01", "J02"], benchmarkIds: ["B01"] },
    ],
    systemInvariants: [
      {
        kind: "system_invariant",
        id: "SYS-1",
        title: "Zero-Egress Sandbox",
        ownerContract: "domain/sandbox_guard.ts",
        maturity: "qualified_on_main",
        predicateSummary: "No outbound network traffic under zero-egress mode.",
        counterexample: "Helper opens external socket during run.",
        leafBindings: [dummyLeaf("leaf-sys-1")],
      },
      {
        kind: "system_invariant",
        id: "SYS-2",
        title: "Deterministic Replay Fence",
        ownerContract: "domain/replay_fence.ts",
        maturity: sys2Maturity,
        predicateSummary: "Replays preserve exact seed and state hash.",
        counterexample: "Wall-clock drift changes candidate ranking.",
        leafBindings: [dummyLeaf("leaf-sys-2")],
      },
    ],
    subsystemBranches: [],
    journeys: [
      {
        kind: "journey",
        id: "J01",
        domainId: "DOM-1",
        title: "Isolated Local Run",
        maturity: "planned_gap",
        productInvariants: ["Runs locally with zero egress"],
        requiresSystemInvariants: ["SYS-1"],
        counterexample: "Run fails without internet.",
        leafBindings: [dummyLeaf("leaf-j01")],
      },
      {
        kind: "journey",
        id: "J02",
        domainId: "DOM-1",
        title: "Deterministic Multi-Arm Comparison",
        maturity: "planned_gap",
        productInvariants: ["Matches exact replay seed"],
        requiresSystemInvariants: ["SYS-1", "SYS-2"],
        counterexample: "Arm order flips across runs.",
        leafBindings: [dummyLeaf("leaf-j02")],
      },
    ],
    benchmarks: [
      {
        kind: "benchmark",
        id: "B01",
        domainId: "DOM-1",
        tier: "tier2_tier3_long_horizon_rsi",
        title: "Paired Uplift Benchmark",
        maturity: "planned_gap",
        failureModesCovered: ["proxy_inversion"],
        requiresSystemInvariants: ["SYS-1", "SYS-2"],
        counterexample: "Efficiency claimed while replay fence fails.",
        leafBindings: [dummyLeaf("leaf-b01")],
        efficiencyGate: {
          metricSummary: "Delta J > 0 under <5% overhead",
          maxControlPlaneTaxRatio: 0.05,
          requirePairedCausalUplift: true,
          hardPrerequisiteIds: ["SYS-2"],
          onPrerequisiteFailure: "diagnostic_only",
        },
      },
    ],
  };
}

test("VerifyTreeFrontier enforces M1 Behavior-Before-Efficiency ranking on arbitrary BYOC domain packs", () => {
  const blocked = projectVerifyTreeFrontier({
    pack: makeCustomDomainPack({ sys2Maturity: "planned_gap" }),
    trigger: "autonomous_replan",
  });

  assert.equal(blocked.schema_version, VERIFY_TREE_FRONTIER_SCHEMA_VERSION);
  assert.equal(blocked.pack_id, "byoc-vertical-rsi-pack");
  assert.equal(blocked.zero_egress_required, true);
  assert.equal(blocked.authority_mode, "adjudicated_consumer");
  assert.equal(blocked.m1_behavior_before_efficiency_active, true);
  assert.deepEqual(
    blocked.gap_frontier.map((item) => [item.node_id, item.m1_priority_rank, item.m1_unblocked]),
    [
      ["SYS-2", 1, true],
      ["J01", 2, true],
      ["J02", 4, false],
      ["B01", 5, false],
    ],
  );
  assert.deepEqual(blocked.gap_frontier[3]!.blocking_prerequisite_ids, ["SYS-2"]);
  assert.equal(blocked.gap_frontier[0]!.dependent_journey_count, 2);

  // Once SYS-2 qualifies on main, J02 and B01 unblock cleanly under M1.
  const unblocked = projectVerifyTreeFrontier({
    pack: makeCustomDomainPack({ sys2Maturity: "qualified_on_main" }),
    trigger: "explicit_query",
  });
  assert.equal(unblocked.incident_obligation, null);
  assert.deepEqual(
    unblocked.gap_frontier.map((item) => [item.node_id, item.m1_priority_rank, item.m1_unblocked]),
    [
      ["J01", 2, true],
      ["J02", 2, true],
      ["B01", 3, true],
    ],
  );
});

test("VerifyTreeFrontier enforces M3 role separation and incident control-plane-first obligations", () => {
  const externalPacks: ExternalPackBindingResult[] = [
    {
      pack_id: "private-l3-pack",
      repository: "private-org/private-trees",
      tier: "L3_private_eval",
      mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
      pinned_revision: "a".repeat(40),
      manifest_sha256: "b".repeat(64),
      status: "passed",
      actual_revision: "a".repeat(40),
      actual_manifest_sha256: "b".repeat(64),
      suite_count: 0,
      detail: "Verified mounted external pack at /secret/local/path/that/must/not/leak",
    },
  ];

  // Default consumer lane is fail-closed: cannot mutate adjudicating packs.
  const consumer = projectVerifyTreeFrontier({
    pack: makeCustomDomainPack(),
    externalPackResults: externalPacks,
    trigger: "workspace_guard_stall",
    incidentContext: { touched_contracts: ["domain/replay_fence.ts"] },
  });
  assert.equal(consumer.authority_mode, "adjudicated_consumer");
  assert.ok(consumer.incident_obligation);
  assert.equal(consumer.incident_obligation.schema_version, INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION);
  assert.equal(consumer.incident_obligation.diagnose_layer_first, "control_plane_before_agent_prose");
  assert.equal(consumer.incident_obligation.can_mutate_adjudicating_packs, false);
  assert.deepEqual(consumer.incident_obligation.candidate_invariant_ids, ["SYS-2"]);
  assert.equal(consumer.external_pack_health[0]!.empty_pack_gap, true);
  assert.equal(consumer.external_pack_health[0]!.maintainer_action_eligible, false);
  // Strict public-safe projection: detail/local paths are never copied into frontier output.
  assert.ok(!JSON.stringify(consumer).includes("/secret/local/path"));

  // Explicit pack_maintainer lane gains pack mutation eligibility while keeping control-plane-first rule.
  const maintainer = projectVerifyTreeFrontier({
    pack: makeCustomDomainPack(),
    externalPackResults: externalPacks,
    authorityMode: "pack_maintainer",
    trigger: "self_repair",
  });
  assert.equal(maintainer.authority_mode, "pack_maintainer");
  assert.equal(maintainer.incident_obligation!.can_mutate_adjudicating_packs, true);
  assert.equal(maintainer.external_pack_health[0]!.maintainer_action_eligible, true);
});

test("VerifyTreeFrontier runtime handler rejects invalid modes/triggers/bounds fail-closed", () => {
  const snapshot = projectVerifyTreeFrontierFromRuntime({
    trigger: "empty_runnable_frontier",
    max_items: 4,
  });
  assert.equal(snapshot.schema_version, VERIFY_TREE_FRONTIER_SCHEMA_VERSION);
  assert.equal(snapshot.pack_id, LOOPX_VERIFY_TREE_PACK.packId);
  assert.ok(Number(snapshot.returned_gap_count) <= 4);

  assert.throws(
    () => projectVerifyTreeFrontierFromRuntime({ authority_mode: "superuser" }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "invalid_verify_tree_authority_mode",
  );
  assert.throws(
    () => projectVerifyTreeFrontierFromRuntime({ trigger: "unknown_trigger" }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "invalid_verify_tree_guidance_trigger",
  );
  assert.throws(
    () => projectVerifyTreeFrontierFromRuntime({ max_items: 0 }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "invalid_verify_tree_frontier_max_items",
  );
});

test("drift_guard fails closed on empty mounted L3 pack and frontier surfaces empty_pack_gap", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-empty-ext-pack-"));
  try {
    const manifestDir = path.join(tmpDir, "packs", "empty-l3");
    fs.mkdirSync(manifestDir, { recursive: true });
    const manifestPath = path.join(manifestDir, "manifest.json");
    const manifestBody = JSON.stringify(
      {
        schema_version: "domain_verify_tree_pack_manifest_v1",
        pack_id: "empty-l3",
        tier: "L3_private_eval",
        suites: [],
      },
      null,
      2,
    );
    fs.writeFileSync(manifestPath, manifestBody, "utf8");
    const manifestSha = crypto.createHash("sha256").update(manifestBody).digest("hex");

    execFileSync("git", ["init"], { cwd: tmpDir, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: tmpDir, stdio: "ignore" });
    execFileSync("git", ["config", "user.name", "Test"], { cwd: tmpDir, stdio: "ignore" });
    execFileSync("git", ["add", "."], { cwd: tmpDir, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "init"], { cwd: tmpDir, stdio: "ignore" });
    const rev = execFileSync("git", ["rev-parse", "HEAD"], { cwd: tmpDir, encoding: "utf8" }).trim();

    const pack: DomainVerifyTreePack = {
      ...makeCustomDomainPack(),
      externalPackBindings: [
        {
          pack_id: "empty-l3",
          repository: "org/private-trees",
          pinned_revision: rev,
          manifest_sha256: manifestSha,
          tier: "L3_private_eval",
          mount_env_var: "TEST_EMPTY_VT_MOUNT",
          manifest_path: "packs/empty-l3/manifest.json",
        },
      ],
    };

    const report = evaluateVerifyTreeDrift({
      pack,
      checkRepoFilesystem: false,
      env: { TEST_EMPTY_VT_MOUNT: tmpDir },
    });
    assert.equal(report.ok, false);
    assert.equal(report.externalPackBindings[0]!.status, "failed");
    assert.ok(
      report.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH" && f.severity === "error",
      ),
    );

    const frontier = projectVerifyTreeFrontier({
      pack,
      externalPackResults: [
        { ...report.externalPackBindings[0]!, suite_count: 0 },
      ],
      authorityMode: "pack_maintainer",
      trigger: "self_repair",
    });
    assert.equal(frontier.external_pack_health[0]!.empty_pack_gap, true);
    assert.equal(frontier.external_pack_health[0]!.maintainer_action_eligible, true);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
