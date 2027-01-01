import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  evaluateVerifyTreeDrift,
  LOOPX_VERIFY_TREE_PACK,
  TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST,
  type DomainVerifyTreePack,
  type VerifierLeafBinding,
} from "../../loopx/control_plane/verify_tree/index.ts";

function buildSyntheticRepoFromPack(pack: DomainVerifyTreePack): string {
  const root = mkdtempSync(path.join(os.tmpdir(), "verify-tree-drift-"));
  const touch = (rel: string, content = "# synthetic\n"): void => {
    const abs = path.join(root, rel);
    mkdirSync(path.dirname(abs), { recursive: true });
    writeFileSync(abs, content, "utf-8");
  };

  const allIds = [
    ...pack.journeys.map((j) => j.id),
    ...pack.benchmarks.map((b) => b.id),
    ...pack.systemInvariants.map((s) => s.id),
    ...pack.subsystemBranches.map((s) => s.id),
  ].join(" ");

  for (const rfcRel of pack.rfcPair) {
    touch(rfcRel, `# RFC\n\nCanonical IDs: ${allIds}\n`);
  }

  const visitNodes = [
    ...pack.systemInvariants,
    ...pack.subsystemBranches,
    ...pack.journeys,
    ...pack.benchmarks,
  ];
  for (const node of visitNodes) {
    for (const leaf of node.leafBindings) {
      if (leaf.lifecycle === "active") {
        touch(leaf.path, "# active verifier\n");
      }
    }
    if ("ledgerRefs" in node && node.ledgerRefs) {
      for (const ledger of node.ledgerRefs) {
        if (ledger.lifecycle === "active") {
          touch(ledger.englishPath, "# ledger en\n");
          touch(ledger.chinesePath, "# ledger zh\n");
        }
      }
    }
  }
  return root;
}

test("live repository passes VerifyTree TypeScript spine and anti-drift guard in unmounted public contributor mode", () => {
  const report = evaluateVerifyTreeDrift({
    env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: "" },
  });
  assert.equal(report.ok, true, JSON.stringify(report.findings, null, 2));
  assert.equal(report.findings.length, 0);
  assert.equal(report.packId, "loopx-self-host");
  assert.ok(report.activeLeafCount >= 32);
  assert.equal(report.externalPackBindings.length, 1);
  assert.equal(
    report.externalPackBindings[0]?.status,
    "skipped_unmounted_public_contributor",
  );
  assert.equal(report.externalPackBindings[0]?.pack_id, "loopx-core-deep");
  assert.equal(report.externalPackBindings[0]?.pinned_revision, undefined);
  assert.equal(report.externalPackBindings[0]?.manifest_sha256, undefined);
  assert.deepEqual(
    (LOOPX_VERIFY_TREE_PACK.relatedOpenPrWatches ?? [])
      .map((w) => w.prNumber)
      .sort((a, b) => a - b),
    [],
  );
});

test("kernel plan only executes active system bindings and separates prototypes from parity", () => {
  const root = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    const guard = fileURLToPath(new URL("../../loopx/control_plane/verify_tree/drift_guard.ts", import.meta.url));
    const plan = () => spawnSync(process.execPath, [guard, "--kernel-plan", "--repo-root", root], {
      encoding: "utf8", env: { ...process.env, LOOPX_PRIVATE_VERIFY_TREES_DIR: "" },
    });
    writeFileSync(path.join(root, "regression/host.py"), "raise AssertionError()");
    const valid = plan();
    assert.equal(valid.status, 0, valid.stderr);
    const steps = JSON.parse(valid.stdout) as { argv: string[]; bindingClass?: string }[];
    const classes = (path: string) => steps.filter(s => s.argv.includes(path)).map(s => s.bindingClass);
    assert.deepEqual(classes("regression/LifetimeParity.mjs"), ["spec_prototype"]);
    assert.deepEqual(classes("regression/RecoveryParity.mjs"), ["production_parity"]);
    assert.deepEqual(classes("regression.WriterFenceParity"), ["production_parity"]);
    assert.deepEqual(classes("regression/OperationDeliveryJournalRoute.lean"), ["spec_prototype"]);
    assert.ok(!valid.stdout.includes("host.py") && !valid.stdout.includes("regression.host"));
    for (const name of ["Orphan.lean", "OrphanParity.mjs", "OrphanParity.py"]) {
      const file = path.join(root, "regression", name);
      writeFileSync(file, "");
      const invalid = plan();
      assert.equal(invalid.status, 1);
      assert.equal(invalid.stdout, "");
      assert.ok(invalid.stderr.includes("ORPHAN_VERIFY_TREE_TEST") && invalid.stderr.includes(name));
      rmSync(file);
    }
    rmSync(path.join(root, "regression/AcceptanceDeadlines.lean"));
    const missing = plan();
    assert.equal(missing.status, 1);
    assert.match(missing.stderr, /MISSING_ACTIVE_FILE/);
    assert.equal(missing.stdout, "");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("pending, journey-only, duplicate or disconnected kernel evidence cannot cover a model", () => {
  const pack = LOOPX_VERIFY_TREE_PACK;
  const root = buildSyntheticRepoFromPack(pack);
  const target = "regression/OperationDeliveryJournalRoute.lean"; // also an active journey leaf
  try {
    const change = (replace: (leaf: VerifierLeafBinding) => VerifierLeafBinding[]) =>
      evaluateVerifyTreeDrift({
        repoRoot: root, env: {},
        pack: {
          ...pack,
          systemInvariants: pack.systemInvariants.map(node => ({
            ...node, leafBindings: node.leafBindings.flatMap(leaf => leaf.path === target ? replace(leaf) : [leaf]),
          })),
        },
      }).findings.some(f => f.code === "ORPHAN_VERIFY_TREE_TEST" && f.subject === target);
    assert.ok(change(() => []));
    assert.ok(change(leaf => [{ ...leaf, lifecycle: "pending_pr_reservation" }]));
    assert.ok(change(leaf => [leaf, leaf]));
    assert.ok(change(leaf => [{ ...leaf, kernel: { bindingClass: "production_parity" } }]));
    const plan = pack.systemInvariants.flatMap(n => n.leafBindings).find(l => l.path === "regression/PlanParity.mjs");
    assert.deepEqual(plan?.kernel?.models, ["regression/AcceptanceDeadlines.lean", "regression/ReplanObligations.lean"]);
    const missing = evaluateVerifyTreeDrift({
      repoRoot: root, env: {},
      pack: { ...pack, systemInvariants: pack.systemInvariants.map(node => ({
        ...node, leafBindings: node.leafBindings.filter(leaf => leaf.path !== "regression/ReplanObligations.lean"),
      })) },
    });
    for (const name of ["PlanParity.mjs", "ReplanGuardParity.mjs"]) {
      assert.ok(missing.findings.some(f => f.subject === "regression/" + name));
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("canonical pack binds the 12 active leaves for SYS-4, J01/02/04/05/07/10, and B02", () => {
  const nodesById = new Map(
    [
      ...LOOPX_VERIFY_TREE_PACK.systemInvariants,
      ...LOOPX_VERIFY_TREE_PACK.journeys,
      ...LOOPX_VERIFY_TREE_PACK.benchmarks,
    ].map((node) => [node.id, node]),
  );
  const expectedLeaves: Array<{
    nodeId: string;
    id: string;
    runner: VerifierLeafBinding["runner"];
    path: string;
  }> = [
    {
      nodeId: "SYS-4",
      id: "leaf-verifier-gate-same-ref-fold",
      runner: "pytest_release_invariant",
      path: "tests/control_plane/test_semantic_unit_fold_hooks.py",
    },
    {
      nodeId: "J01",
      id: "leaf-dashboard-loopback-daemon-reuse-probe",
      runner: "pytest_release_invariant",
      path: "tests/test_dashboard_command.py",
    },
    {
      nodeId: "J02",
      id: "leaf-chat-stop-fence-preparation",
      runner: "pytest_release_invariant",
      path: "tests/test_chat_queue_preparation.py",
    },
    {
      nodeId: "J04",
      id: "leaf-j04-chat-conversation-stop-bindings",
      runner: "pytest_release_invariant",
      path: "tests/test_chat_conversation_bindings.py",
    },
    {
      nodeId: "J04",
      id: "leaf-steward-fast-slow-lane-isolation",
      runner: "pytest_release_invariant",
      path: "tests/test_steward_topic_lanes.py",
    },
    {
      nodeId: "J05",
      id: "leaf-explore-comparison-provenance",
      runner: "pytest_release_invariant",
      path: "tests/control_plane/test_explore_measurements.py",
    },
    {
      nodeId: "J07",
      id: "leaf-lark-group-coaddress-dedup",
      runner: "pytest_release_invariant",
      path: "tests/extensions/test_lark_group_coaddress.py",
    },
    {
      nodeId: "J10",
      id: "leaf-j10-continuous-monitor-zero-spend",
      runner: "pytest_release_invariant",
      path: "tests/control_plane/test_monitor_observation_admission.py",
    },
    {
      nodeId: "J10",
      id: "leaf-j10-bounded-window-revision-pinned-chat",
      runner: "pytest_release_invariant",
      path: "tests/test_chat_manager_inspection.py",
    },
    {
      nodeId: "J10",
      id: "leaf-j10-bounded-window-revision-pinned-report",
      runner: "pytest_release_invariant",
      path: "tests/test_manager_report_source.py",
    },
    {
      nodeId: "J10",
      id: "leaf-j10-circuit-breaker-fail-closed",
      runner: "pytest_release_invariant",
      path: "tests/control_plane/test_delegation_dag_circuit_breaker.py",
    },
    {
      nodeId: "B02",
      id: "leaf-b02-quantitative-research-operators",
      runner: "tsc",
      path: "tests/control_plane_ts/quantitative_research_operators.test.ts",
    },
  ];

  for (const expected of expectedLeaves) {
    const node = nodesById.get(expected.nodeId);
    assert.ok(node, `${expected.nodeId} must exist in LOOPX_VERIFY_TREE_PACK`);
    const leaf = node.leafBindings.find((candidate) => candidate.id === expected.id);
    assert.ok(leaf, `${expected.nodeId} must bind ${expected.id}`);
    assert.equal(leaf.runner, expected.runner);
    assert.equal(leaf.path, expected.path);
    assert.equal(leaf.lifecycle, "active");
    assert.equal(leaf.writeBoundaryIsolated, true);
    assert.equal(
      leaf.transitionalPythonBridge,
      undefined,
      `${expected.id} is outside tests/verify_tree/ and must not carry transitionalPythonBridge`,
    );
  }

  const repoRoot = path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    "../..",
  );
  // Pin the two named J02 stop-fence regressions inside the broader queue preparation suite.
  const stopSource = readFileSync(
    path.join(repoRoot, "tests/test_chat_queue_preparation.py"),
    "utf-8",
  );
  assert.ok(
    stopSource.includes("def test_stop_wins_over_late_preparation_failure("),
    "J02 target file must still define test_stop_wins_over_late_preparation_failure",
  );
  assert.ok(
    stopSource.includes("def test_http_stop_retains_fence_until_late_worker_acknowledges("),
    "J02 target file must still define test_http_stop_retains_fence_until_late_worker_acknowledges",
  );
});

test("pending PR reservation auto-promotes cleanly on merge without false-positive failure", () => {
  const reservedPath = "tests/verify_tree/test_reserved_wave_contract_tree.py";
  const packWithReservation: DomainVerifyTreePack = {
    ...LOOPX_VERIFY_TREE_PACK,
    journeys: LOOPX_VERIFY_TREE_PACK.journeys.map((journey) =>
      journey.id === "J09"
        ? {
            ...journey,
            leafBindings: [
              ...journey.leafBindings,
              {
                id: "leaf-reserved-wave-contract",
                runner: "cli_blackbox",
                path: reservedPath,
                lifecycle: "pending_pr_reservation",
                reservedByPr: 10999,
                transitionalPythonBridge: true,
                writeBoundaryIsolated: true,
                summary: "Synthetic pending PR reservation for auto-promotion test",
              },
            ],
          }
        : journey,
    ),
  };
  const allowlist = new Set([
    ...TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST,
    reservedPath,
  ]);
  const tempRepo = buildSyntheticRepoFromPack(packWithReservation);
  try {
    const beforeMerge = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: packWithReservation,
      allowedPythonVerifyTreePaths: allowlist,
      env: {},
    });
    assert.equal(beforeMerge.ok, true, JSON.stringify(beforeMerge.findings, null, 2));
    assert.deepEqual(beforeMerge.autoPromotedReservationPaths, []);

    const abs = path.join(tempRepo, reservedPath);
    mkdirSync(path.dirname(abs), { recursive: true });
    writeFileSync(abs, "# merged reserved PR suite\n", "utf-8");

    const afterMerge = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: packWithReservation,
      allowedPythonVerifyTreePaths: allowlist,
      env: {},
    });
    assert.equal(afterMerge.ok, true, JSON.stringify(afterMerge.findings, null, 2));
    assert.deepEqual(afterMerge.autoPromotedReservationPaths, [reservedPath]);
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});

test("orphan tests/verify_tree/*.py and orphan/unmirrored ledgers fail closed", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    writeFileSync(
      path.join(tempRepo, "tests/verify_tree/test_rogue_unmapped_tree.py"),
      "# rogue\n",
      "utf-8",
    );
    writeFileSync(
      path.join(
        tempRepo,
        "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-07-unmapped-entry.md",
      ),
      "# rogue ledger\n",
      "utf-8",
    );

    const report = evaluateVerifyTreeDrift({ repoRoot: tempRepo });
    assert.equal(report.ok, false);
    const codes = new Set(report.findings.map((f) => f.code));
    assert.ok(codes.has("ORPHAN_VERIFY_TREE_TEST"));
    assert.ok(codes.has("UNALLOWLISTED_PYTHON_BRIDGE"));
    assert.ok(codes.has("ORPHAN_LEDGER_FILE"));
    assert.ok(codes.has("LEDGER_MIRROR_MISMATCH"));
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});

test("bilingual RFC canonical node ID drift fails closed when a mirror omits J*/B*/SYS-*/S* IDs", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    writeFileSync(
      path.join(tempRepo, "docs/architecture/rfcs/verify-tree-v0.zh-CN.md"),
      "# 中文版\n\nOnly partial IDs: J01 SYS-1 B01 S1\n",
      "utf-8",
    );
    const report = evaluateVerifyTreeDrift({ repoRoot: tempRepo });
    assert.equal(report.ok, false);
    const drift = report.findings.find((f) => f.code === "RFC_CANONICAL_ID_DRIFT");
    assert.ok(drift);
    assert.ok(drift.message.includes("J07"));
    assert.ok(drift.message.includes("B02"));
    assert.ok(drift.message.includes("SYS-8"));
    assert.ok(drift.message.includes("S6"));
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});

test("DAG integrity, M1 EfficiencyGateSpec prerequisite floor, M3 write-boundary isolation, and BYOC packs are enforced", () => {
  const validByocPack: DomainVerifyTreePack = {
    packId: "quant-alpha-byoc",
    packVersion: "1.0.0",
    zeroEgressRequired: true,
    rfcPair: ["spec/verify.md", "spec/verify.zh-CN.md"],
    rootOutcome: {
      kind: "root_outcome",
      id: "L0-QUANT",
      statement: "Out-of-sample Sharpe uplift under strict drawdown and zero-egress compliance.",
      metaInvariants: LOOPX_VERIFY_TREE_PACK.rootOutcome.metaInvariants,
      domainIds: ["DOM-QUANT"],
    },
    domains: [
      {
        kind: "domain",
        id: "DOM-QUANT",
        title: "Quantitative Research RSI",
        journeyIds: ["JQ-01"],
        benchmarkIds: ["BQ-01"],
      },
    ],
    systemInvariants: [
      {
        kind: "system_invariant",
        id: "SYS-NO-LOOKAHEAD",
        title: "Point-in-time feature causality",
        ownerContract: "byoc://oracles/pit_audit",
        maturity: "qualified_on_main",
        predicateSummary: "Zero future timestamp leakage into alpha signals.",
        counterexample: "Close-of-day corporate action timestamp leaks into T-0 open execution.",
        leafBindings: [
          {
            id: "leaf-pit-oracle",
            runner: "out_of_tree_oracle",
            path: "oracles/pit_oracle.py",
            lifecycle: "active",
            writeBoundaryIsolated: true,
            summary: "Out-of-tree point-in-time causality verifier",
          },
        ],
      },
    ],
    subsystemBranches: [],
    journeys: [
      {
        kind: "journey",
        id: "JQ-01",
        domainId: "DOM-QUANT",
        title: "Autonomous factor discovery under held-out walk-forward Oracle",
        maturity: "qualified_on_main",
        productInvariants: ["Walk-forward fold isolation"],
        requiresSystemInvariants: ["SYS-NO-LOOKAHEAD"],
        counterexample: "In-sample overfitting collapses on held-out regime window.",
        leafBindings: [
          {
            id: "leaf-walk-forward-oracle",
            runner: "out_of_tree_oracle",
            path: "oracles/walk_forward.py",
            lifecycle: "active",
            writeBoundaryIsolated: true,
            summary: "Held-out walk-forward Oracle",
          },
        ],
      },
    ],
    benchmarks: [
      {
        kind: "benchmark",
        id: "BQ-01",
        domainId: "DOM-QUANT",
        tier: "tier2_tier3_long_horizon_rsi",
        title: "Paired counterfactual walk-forward uplift",
        maturity: "qualified_on_main",
        failureModesCovered: ["Proxy IC rank inversion vs net-of-cost walk-forward Oracle"],
        requiresSystemInvariants: ["SYS-NO-LOOKAHEAD"],
        counterexample: "Fast IC proxy rises while net-of-turnover Sharpe falls.",
        leafBindings: [
          {
            id: "leaf-bq-oracle",
            runner: "out_of_tree_oracle",
            path: "oracles/bq_eval.py",
            lifecycle: "active",
            writeBoundaryIsolated: true,
            summary: "Paired counterfactual evaluator",
          },
        ],
        efficiencyGate: {
          metricSummary: "Net-of-cost walk-forward uplift per GPU-hour",
          maxControlPlaneTaxRatio: 0.05,
          requirePairedCausalUplift: true,
          hardPrerequisiteIds: ["SYS-NO-LOOKAHEAD"],
          onPrerequisiteFailure: "diagnostic_only",
        },
      },
    ],
  };

  const cleanByoc = evaluateVerifyTreeDrift({
    pack: validByocPack,
    checkRepoFilesystem: false,
  });
  assert.equal(cleanByoc.ok, true, JSON.stringify(cleanByoc.findings, null, 2));

  const brokenPack: DomainVerifyTreePack = {
    ...validByocPack,
    benchmarks: [
      {
        ...validByocPack.benchmarks[0],
        requiresSystemInvariants: ["SYS-MISSING"],
        leafBindings: [
          {
            ...validByocPack.benchmarks[0].leafBindings[0],
            writeBoundaryIsolated: false,
          },
        ],
        efficiencyGate: {
          metricSummary: "Unchecked speedup",
          hardPrerequisiteIds: [],
          onPrerequisiteFailure: "diagnostic_only",
        },
      },
    ],
  };
  const brokenReport = evaluateVerifyTreeDrift({
    pack: brokenPack,
    checkRepoFilesystem: false,
  });
  assert.equal(brokenReport.ok, false);
  const brokenCodes = new Set(brokenReport.findings.map((f) => f.code));
  assert.ok(brokenCodes.has("BROKEN_NODE_REF"));
  assert.ok(brokenCodes.has("WRITE_BOUNDARY_VIOLATION"));
  assert.ok(brokenCodes.has("INVALID_EFFICIENCY_GATE"));
});

test("open-PR drift radar distinguishes mapped reservations, watched invariant PRs, and unmapped drift risks", () => {
  const reservedPath = "tests/verify_tree/test_reserved_open_pr_suite.py";
  const packWithReservation: DomainVerifyTreePack = {
    ...LOOPX_VERIFY_TREE_PACK,
    relatedOpenPrWatches: [
      {
        prNumber: 10997,
        title: "Synthetic watched invariant PR",
        targetNodeIds: ["J02", "B01", "SYS-5"],
        rationale: "Synthetic watch entry for radar classification test.",
      },
    ],
    journeys: LOOPX_VERIFY_TREE_PACK.journeys.map((journey) =>
      journey.id === "J09"
        ? {
            ...journey,
            leafBindings: [
              ...journey.leafBindings,
              {
                id: "leaf-reserved-open-pr-suite",
                runner: "cli_blackbox",
                path: reservedPath,
                lifecycle: "pending_pr_reservation",
                reservedByPr: 10998,
                transitionalPythonBridge: true,
                writeBoundaryIsolated: true,
                summary: "Synthetic pending PR reservation for radar test",
              },
            ],
          }
        : journey,
    ),
  };
  const tempRepo = buildSyntheticRepoFromPack(packWithReservation);
  try {
    const report = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: packWithReservation,
      env: {},
      failOnUnmappedOpenPrs: true,
      openPullRequests: [
        {
          number: 10998,
          title: "Reserved open VerifyTree PR",
          files: [reservedPath],
        },
        {
          number: 10997,
          title: "Synthetic watched invariant PR",
          files: ["docs/architecture/rfcs/loopx-overall-roadmap-v0.md"],
        },
        {
          number: 99999,
          title: "Unregistered surprise VerifyTree file",
          files: ["tests/verify_tree/test_unregistered_surprise.py"],
        },
      ],
    });
    assert.equal(report.ok, false);
    const byPr = new Map(report.openPrRadar.map((r) => [r.prNumber, r]));
    assert.equal(byPr.get(10998)?.classification, "mapped_reservation");
    assert.equal(byPr.get(10997)?.classification, "mapped_watch");
    assert.equal(byPr.get(99999)?.classification, "unmapped_drift_risk");
    assert.ok(
      report.findings.some((f) => f.code === "UNMAPPED_OPEN_PR_VERIFY_TREE"),
    );
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});

test("default LOOPX_VERIFY_TREE_PACK open-PR radar omits merged historical watches (#10247, #10249, #10259) and closed snapshots", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    const report = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      env: {},
      failOnUnmappedOpenPrs: true,
      openPullRequests: [
        {
          number: 10247,
          title: "Quota claim_required Turn settlement after completion",
          files: ["loopx/control_plane/turn_driver/settlement.ts"],
        },
        {
          number: 10249,
          title: "Host resource-headroom probe and recovery capture pruning",
          files: ["loopx/control_plane/host/headroom.ts"],
        },
        {
          number: 10259,
          title: "Coordination registered-agent closeout on goal-wide User action under hard_lease",
          files: ["loopx/control_plane/coordination/todo_lifecycle_decision.ts"],
        },
        {
          number: 10261,
          title: "Merged/closed historical watch should not appear in radar",
          files: ["docs/architecture/rfcs/loopx-overall-roadmap-v0.md"],
        },
        {
          number: 10270,
          title: "Merged/closed historical DSH watch should not appear in radar",
          files: ["loopx/control_plane/context_delivery.ts"],
        },
        {
          number: 9548,
          title: "Closed historical pagination watch should not appear in radar",
          files: ["regression/StewardPrSignalPagination.lean"],
        },
      ],
    });
    assert.equal(report.ok, true, JSON.stringify(report.findings, null, 2));
    const byPr = new Map(report.openPrRadar.map((r) => [r.prNumber, r]));
    assert.deepEqual([...byPr.keys()].sort((a, b) => a - b), []);
    assert.equal(byPr.has(10261), false);
    assert.equal(byPr.has(10270), false);
    assert.equal(byPr.has(9548), false);
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});

test("shared missing leaf with active and pending lifecycles fails in both traversal orders", () => {
  const sharedPath = "tests/control_plane/missing_shared_leaf.py";
  const activeLeaf: VerifierLeafBinding = {
    id: "leaf-shared-order-check",
    runner: "pytest_release_invariant",
    path: sharedPath,
    lifecycle: "active",
    writeBoundaryIsolated: true,
    summary: "Active shared verification obligation",
  };
  const pendingLeaf: VerifierLeafBinding = {
    ...activeLeaf,
    lifecycle: "pending_pr_reservation",
    reservedByPr: 10997,
  };

  const runOrder = (first: VerifierLeafBinding, second: VerifierLeafBinding) => {
    const pack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [],
      journeys: LOOPX_VERIFY_TREE_PACK.journeys.map((j) => {
        if (j.id === "J01") {
          return { ...j, leafBindings: [...j.leafBindings, first] };
        }
        if (j.id === "J02") {
          return { ...j, leafBindings: [...j.leafBindings, second] };
        }
        return j;
      }),
    };
    const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
    try {
      return evaluateVerifyTreeDrift({
        repoRoot: tempRepo,
        pack,
        env: {},
      });
    } finally {
      rmSync(tempRepo, { recursive: true, force: true });
    }
  };

  const activeThenPending = runOrder(activeLeaf, pendingLeaf);
  const pendingThenActive = runOrder(pendingLeaf, activeLeaf);

  for (const report of [activeThenPending, pendingThenActive]) {
    assert.equal(report.ok, false);
    const codes = new Set(report.findings.map((f) => f.code));
    assert.ok(codes.has("MISSING_ACTIVE_FILE"), JSON.stringify(report.findings));
    assert.ok(
      codes.has("CONFLICTING_LEAF_LIFECYCLE"),
      JSON.stringify(report.findings),
    );
  }
});

test("externalPackBindings supports unmounted, mounted+unpinned (valid & corrupt), and mounted+pinned (match & mismatch)", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  const extDir = mkdtempSync(path.join(os.tmpdir(), "verify-tree-ext-pack-"));
  const emptySuitesDir = mkdtempSync(
    path.join(os.tmpdir(), "verify-tree-ext-empty-suites-"),
  );
  const missingSuiteDir = mkdtempSync(
    path.join(os.tmpdir(), "verify-tree-ext-missing-suite-"),
  );
  const initExtGit = (dir: string): string => {
    execFileSync("git", ["init"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "ci@example.com"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["config", "user.name", "CI"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["add", "."], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "init private pack"], {
      cwd: dir,
      stdio: "ignore",
    });
    return execFileSync("git", ["rev-parse", "HEAD"], {
      cwd: dir,
      encoding: "utf-8",
    }).trim();
  };
  try {
    const suiteRel = "suites/test_private_l2_suite.py";
    const packDir = path.join(extDir, "packs/loopx-core-deep");
    mkdirSync(path.join(packDir, "suites"), { recursive: true });
    const suiteContent = "# private L2 suite\n";
    writeFileSync(path.join(packDir, suiteRel), suiteContent, "utf-8");
    const suiteSha = createHash("sha256").update(suiteContent).digest("hex");

    const manifestContent = JSON.stringify(
      {
        schema_version: "domain_verify_tree_pack_manifest_v2",
        pack_id: "loopx-core-deep",
        tier: "L2_private_deep",
        suite_discovery: { dir: "suites", pattern: "test_*.py" },
      },
      null,
      2,
    );
    const manifestPath = path.join(packDir, "manifest.json");
    writeFileSync(manifestPath, manifestContent, "utf-8");
    const rawManifestSha = createHash("sha256").update(manifestContent).digest("hex");
    const manifestSha = createHash("sha256")
      .update(
        `domain_verify_tree_pack_manifest_v2\nmanifest\t${rawManifestSha}\nsuite\t${suiteRel}\t${suiteSha}\n`,
      )
      .digest("hex");
    const headRev = initExtGit(extDir);

    const unpinnedPack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };

    // 1. Unmounted public contributor
    const unmounted = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: "" },
    });
    assert.equal(unmounted.ok, true, JSON.stringify(unmounted.findings));
    assert.equal(
      unmounted.externalPackBindings[0]?.status,
      "skipped_unmounted_public_contributor",
    );
    assert.equal(unmounted.externalPackBindings[0]?.pinned_revision, undefined);
    assert.equal(unmounted.externalPackBindings[0]?.manifest_sha256, undefined);

    // 2. Mounted + unpinned (valid checkout, manifest, and suites)
    const mountedUnpinnedPass = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: extDir },
    });
    assert.equal(
      mountedUnpinnedPass.ok,
      true,
      JSON.stringify(mountedUnpinnedPass.findings),
    );
    assert.equal(mountedUnpinnedPass.externalPackBindings[0]?.status, "passed");
    assert.equal(
      mountedUnpinnedPass.externalPackBindings[0]?.pinned_revision,
      undefined,
    );
    assert.equal(
      mountedUnpinnedPass.externalPackBindings[0]?.manifest_sha256,
      undefined,
    );
    assert.equal(
      mountedUnpinnedPass.externalPackBindings[0]?.actual_revision,
      headRev,
    );
    assert.equal(
      mountedUnpinnedPass.externalPackBindings[0]?.actual_manifest_sha256,
      manifestSha,
    );
    assert.equal(mountedUnpinnedPass.externalPackBindings[0]?.suite_count, 1);

    // 2b. Mounted + unpinned (empty suites dir fails closed)
    const emptyPackDir = path.join(emptySuitesDir, "packs/loopx-core-deep");
    mkdirSync(path.join(emptyPackDir, "suites"), { recursive: true });
    writeFileSync(
      path.join(emptyPackDir, "manifest.json"),
      JSON.stringify({
        schema_version: "domain_verify_tree_pack_manifest_v2",
        pack_id: "loopx-core-deep",
        tier: "L2_private_deep",
        suite_discovery: { dir: "suites", pattern: "test_*.py" },
      }),
      "utf-8",
    );
    initExtGit(emptySuitesDir);
    const emptySuitesFail = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: emptySuitesDir },
    });
    assert.equal(emptySuitesFail.ok, false);
    assert.equal(emptySuitesFail.externalPackBindings[0]?.status, "failed");
    assert.ok(
      emptySuitesFail.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 2c. Mounted + unpinned (missing discovery dir fails closed)
    const missingPackDir = path.join(missingSuiteDir, "packs/loopx-core-deep");
    mkdirSync(missingPackDir, { recursive: true });
    writeFileSync(
      path.join(missingPackDir, "manifest.json"),
      JSON.stringify({
        schema_version: "domain_verify_tree_pack_manifest_v2",
        pack_id: "loopx-core-deep",
        tier: "L2_private_deep",
        suite_discovery: { dir: "suites", pattern: "test_*.py" },
      }),
      "utf-8",
    );
    initExtGit(missingSuiteDir);
    const missingSuiteFail = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: missingSuiteDir },
    });
    assert.equal(missingSuiteFail.ok, false);
    assert.equal(missingSuiteFail.externalPackBindings[0]?.status, "failed");
    assert.ok(
      missingSuiteFail.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 3. Mounted + explicitly pinned (matching revision & manifest SHA-256)
    const pinnedPack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          pinned_revision: headRev,
          manifest_sha256: manifestSha,
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };
    const mountedPass = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: pinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: extDir },
    });
    assert.equal(mountedPass.ok, true, JSON.stringify(mountedPass.findings));
    assert.equal(mountedPass.externalPackBindings[0]?.status, "passed");
    assert.equal(mountedPass.externalPackBindings[0]?.pinned_revision, headRev);
    assert.equal(
      mountedPass.externalPackBindings[0]?.manifest_sha256,
      manifestSha,
    );
    assert.equal(mountedPass.externalPackBindings[0]?.actual_revision, headRev);
    assert.equal(
      mountedPass.externalPackBindings[0]?.actual_manifest_sha256,
      manifestSha,
    );

    // 4. Mounted + explicitly pinned (mismatched revision / SHA-256 fails closed)
    const badRevPack: DomainVerifyTreePack = {
      ...pinnedPack,
      externalPackBindings: [
        {
          ...pinnedPack.externalPackBindings![0]!,
          pinned_revision: "0000000000000000000000000000000000000000",
        },
      ],
    };
    const revMismatch = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: badRevPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: extDir },
    });
    assert.equal(revMismatch.ok, false);
    assert.equal(revMismatch.externalPackBindings[0]?.status, "failed");
    assert.ok(
      revMismatch.findings.some((f) => f.code === "EXTERNAL_PACK_REVISION_MISMATCH"),
    );

    const badHashPack: DomainVerifyTreePack = {
      ...pinnedPack,
      externalPackBindings: [
        {
          ...pinnedPack.externalPackBindings![0]!,
          manifest_sha256: "f".repeat(64),
        },
      ],
    };
    const hashMismatch = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: badHashPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: extDir },
    });
    assert.equal(hashMismatch.ok, false);
    assert.equal(hashMismatch.externalPackBindings[0]?.status, "failed");
    assert.ok(
      hashMismatch.findings.some((f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH"),
    );
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
    rmSync(extDir, { recursive: true, force: true });
    rmSync(emptySuitesDir, { recursive: true, force: true });
    rmSync(missingSuiteDir, { recursive: true, force: true });
  }
});

test("externalPackBindings returns structured EXTERNAL_PACK_MOUNT_ERROR when manifest or suite is a directory or invalid JSON", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  const dirManifestMount = mkdtempSync(
    path.join(os.tmpdir(), "verify-tree-ext-dir-manifest-"),
  );
  const badJsonMount = mkdtempSync(
    path.join(os.tmpdir(), "verify-tree-ext-bad-json-"),
  );
  const dirSuiteMount = mkdtempSync(
    path.join(os.tmpdir(), "verify-tree-ext-dir-suite-"),
  );

  const initGitRepo = (dir: string): string => {
    execFileSync("git", ["init"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "ci@example.com"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["config", "user.name", "CI"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["add", "."], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "init mount fixture"], {
      cwd: dir,
      stdio: "ignore",
    });
    return execFileSync("git", ["rev-parse", "HEAD"], {
      cwd: dir,
      encoding: "utf-8",
    }).trim();
  };

  try {
    // 1. manifest.json exists on disk as a directory (EISDIR / non-file).
    const manifestDirPath = path.join(
      dirManifestMount,
      "packs/loopx-core-deep/manifest.json",
    );
    mkdirSync(manifestDirPath, { recursive: true });
    writeFileSync(path.join(manifestDirPath, ".keep"), "keep\n", "utf-8");
    const dirManifestRev = initGitRepo(dirManifestMount);
    const dirManifestPack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          pinned_revision: dirManifestRev,
          manifest_sha256: "a".repeat(64),
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };
    const dirManifestReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: dirManifestPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: dirManifestMount },
    });
    assert.equal(dirManifestReport.ok, false);
    assert.equal(dirManifestReport.packId, "loopx-self-host");
    assert.ok(dirManifestReport.activeLeafCount >= 14);
    assert.equal(dirManifestReport.externalPackBindings[0]?.status, "failed");
    assert.ok(
      dirManifestReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR",
      ),
      JSON.stringify(dirManifestReport.findings),
    );

    // 2. manifest.json exists as a regular file with invalid JSON.
    const badJsonPackDir = path.join(badJsonMount, "packs/loopx-core-deep");
    mkdirSync(badJsonPackDir, { recursive: true });
    const badJsonContent = "{ not valid json";
    writeFileSync(
      path.join(badJsonPackDir, "manifest.json"),
      badJsonContent,
      "utf-8",
    );
    const badJsonSha = createHash("sha256").update(badJsonContent).digest("hex");
    const badJsonRev = initGitRepo(badJsonMount);
    const badJsonPack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          pinned_revision: badJsonRev,
          manifest_sha256: badJsonSha,
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };
    const badJsonReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: badJsonPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: badJsonMount },
    });
    assert.equal(badJsonReport.ok, false);
    assert.equal(badJsonReport.externalPackBindings[0]?.status, "failed");
    assert.ok(
      badJsonReport.findings.some((f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR"),
      JSON.stringify(badJsonReport.findings),
    );

    // 3. Invalid discovery directory (points to regular file) or invalid artifact
    const dirSuitePackDir = path.join(dirSuiteMount, "packs/loopx-core-deep");
    const suiteRel = "suites/test_private_l2_suite.py";
    mkdirSync(path.join(dirSuitePackDir, suiteRel), { recursive: true });
    writeFileSync(
      path.join(dirSuitePackDir, suiteRel, ".keep"),
      "keep\n",
      "utf-8",
    );
    const dirSuiteManifest = JSON.stringify(
      {
        schema_version: "domain_verify_tree_pack_manifest_v2",
        pack_id: "loopx-core-deep",
        tier: "L2_private_deep",
        suite_discovery: { dir: "suites", pattern: "test_*.py" },
        artifacts: [{ path: suiteRel, sha256: "b".repeat(64) }],
      },
      null,
      2,
    );
    writeFileSync(
      path.join(dirSuitePackDir, "manifest.json"),
      dirSuiteManifest,
      "utf-8",
    );
    const dirSuiteManifestSha = createHash("sha256")
      .update(dirSuiteManifest)
      .digest("hex");
    const dirSuiteRev = initGitRepo(dirSuiteMount);
    const dirSuitePack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          pinned_revision: dirSuiteRev,
          manifest_sha256: dirSuiteManifestSha,
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };
    const dirSuiteReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: dirSuitePack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: dirSuiteMount },
    });
    assert.equal(dirSuiteReport.ok, false);
    assert.equal(dirSuiteReport.externalPackBindings[0]?.status, "failed");
    assert.ok(
      dirSuiteReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR" && f.subject === suiteRel,
      ),
      JSON.stringify(dirSuiteReport.findings),
    );
    assert.equal(
      dirSuiteReport.findings.some((f) => f.message.includes("not valid JSON")),
      false,
      JSON.stringify(dirSuiteReport.findings),
    );

    // 4. Offline CLI --json retains complete structured JSON report when manifest.json is a directory.
    const driftGuardCli = path.resolve(
      path.dirname(fileURLToPath(import.meta.url)),
      "../../loopx/control_plane/verify_tree/drift_guard.ts",
    );
    const cliRun = spawnSync(
      process.execPath,
      [
        "--no-warnings",
        "--experimental-strip-types",
        driftGuardCli,
        "--repo-root",
        tempRepo,
        "--offline",
        "--json",
      ],
      {
        encoding: "utf-8",
        env: {
          ...process.env,
          LOOPX_PRIVATE_VERIFY_TREES_DIR: dirManifestMount,
        },
      },
    );
    assert.equal(cliRun.status, 1, cliRun.stderr);
    assert.ok(cliRun.stdout.trim().length > 0, "CLI --json stdout must not be empty");
    const parsedCliReport = JSON.parse(cliRun.stdout) as {
      ok: boolean;
      packId: string;
      activeLeafCount: number;
      externalPackBindings: { status: string }[];
      findings: { code: string }[];
    };
    assert.equal(parsedCliReport.ok, false);
    assert.equal(parsedCliReport.packId, "loopx-self-host");
    assert.ok(parsedCliReport.activeLeafCount >= 14);
    assert.equal(parsedCliReport.externalPackBindings[0]?.status, "failed");
    assert.ok(
      parsedCliReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR",
      ),
      JSON.stringify(parsedCliReport.findings),
    );
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
    rmSync(dirManifestMount, { recursive: true, force: true });
    rmSync(badJsonMount, { recursive: true, force: true });
    rmSync(dirSuiteMount, { recursive: true, force: true });
  }
});

test("externalPackBindings enforces v2 directory discovery, canonical digest pin, and rejects v1", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  const createdDirs: string[] = [];

  const initGit = (dir: string): string => {
    execFileSync("git", ["init"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "ci@example.com"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["config", "user.name", "CI"], {
      cwd: dir,
      stdio: "ignore",
    });
    execFileSync("git", ["add", "."], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "init v2 mount fixture"], {
      cwd: dir,
      stdio: "ignore",
    });
    return execFileSync("git", ["rev-parse", "HEAD"], {
      cwd: dir,
      encoding: "utf-8",
    }).trim();
  };

  const baseManifest = {
    schema_version: "domain_verify_tree_pack_manifest_v2",
    pack_id: "loopx-core-deep",
    tier: "L2_private_deep",
    suite_discovery: { dir: "suites", pattern: "test_*.py" },
  };
  const unpinnedPack: DomainVerifyTreePack = {
    ...LOOPX_VERIFY_TREE_PACK,
    externalPackBindings: [
      {
        pack_id: "loopx-core-deep",
        repository: "loopx-project/loopx-verify-trees",
        tier: "L2_private_deep",
        mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
        manifest_path: "packs/loopx-core-deep/manifest.json",
      },
    ],
  };

  try {
    // 1. Valid v2 discovery + canonical pin + invalidation on suite mutation
    const v2Dir = mkdtempSync(path.join(os.tmpdir(), "verify-tree-ext-v2-"));
    createdDirs.push(v2Dir);
    const v2PackDir = path.join(v2Dir, "packs/loopx-core-deep");
    mkdirSync(path.join(v2PackDir, "suites"), { recursive: true });
    const suitePath = path.join(v2PackDir, "suites/test_alpha_tree.py");
    writeFileSync(suitePath, "def test_alpha():\n    assert True\n", "utf-8");
    writeFileSync(
      path.join(v2PackDir, "suites/_helper.py"),
      "HELPER = 1\n",
      "utf-8",
    );
    const rawManifest = JSON.stringify(baseManifest, null, 2);
    writeFileSync(path.join(v2PackDir, "manifest.json"), rawManifest, "utf-8");
    const rawManifestSha = createHash("sha256")
      .update(rawManifest)
      .digest("hex");
    const v2Rev = initGit(v2Dir);

    const unpinnedReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Dir },
    });
    assert.equal(
      unpinnedReport.ok,
      true,
      JSON.stringify(unpinnedReport.findings),
    );
    assert.equal(unpinnedReport.externalPackBindings[0]?.status, "passed");
    assert.equal(unpinnedReport.externalPackBindings[0]?.suite_count, 1);
    const canonicalDigest =
      unpinnedReport.externalPackBindings[0]?.actual_manifest_sha256;
    assert.ok(canonicalDigest && canonicalDigest !== rawManifestSha);

    const pinnedPack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          pinned_revision: v2Rev,
          manifest_sha256: canonicalDigest,
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };
    const pinnedPass = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: pinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Dir },
    });
    assert.equal(pinnedPass.ok, true, JSON.stringify(pinnedPass.findings));

    writeFileSync(suitePath, "def test_alpha():\n    assert 1 == 1\n", "utf-8");
    const pinnedAfterEdit = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: pinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Dir },
    });
    assert.equal(pinnedAfterEdit.ok, false);
    assert.ok(
      pinnedAfterEdit.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 2. Reject suites array on v2
    const v2WithSuites = mkdtempSync(
      path.join(os.tmpdir(), "verify-tree-ext-v2-suites-"),
    );
    createdDirs.push(v2WithSuites);
    const wsPack = path.join(v2WithSuites, "packs/loopx-core-deep");
    mkdirSync(path.join(wsPack, "suites"), { recursive: true });
    writeFileSync(path.join(wsPack, "suites/test_a.py"), "# a\n", "utf-8");
    writeFileSync(
      path.join(wsPack, "manifest.json"),
      JSON.stringify({ ...baseManifest, suites: [] }),
      "utf-8",
    );
    initGit(v2WithSuites);
    const wsReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2WithSuites },
    });
    assert.equal(wsReport.ok, false);
    assert.ok(
      wsReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 3. Reject empty discovery dir when allow_empty is false
    const v2Empty = mkdtempSync(
      path.join(os.tmpdir(), "verify-tree-ext-v2-empty-"),
    );
    createdDirs.push(v2Empty);
    const emptyPack = path.join(v2Empty, "packs/loopx-core-deep");
    mkdirSync(path.join(emptyPack, "suites"), { recursive: true });
    writeFileSync(
      path.join(emptyPack, "manifest.json"),
      JSON.stringify(baseManifest),
      "utf-8",
    );
    initGit(v2Empty);
    const emptyReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Empty },
    });
    assert.equal(emptyReport.ok, false);
    assert.ok(
      emptyReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 4. Reject unmatched .py file
    const v2Unmatched = mkdtempSync(
      path.join(os.tmpdir(), "verify-tree-ext-v2-unmatched-"),
    );
    createdDirs.push(v2Unmatched);
    const unmatchedPack = path.join(v2Unmatched, "packs/loopx-core-deep");
    mkdirSync(path.join(unmatchedPack, "suites"), { recursive: true });
    writeFileSync(path.join(unmatchedPack, "suites/test_a.py"), "# a\n", "utf-8");
    writeFileSync(
      path.join(unmatchedPack, "suites/orphan_file.py"),
      "# bad\n",
      "utf-8",
    );
    writeFileSync(
      path.join(unmatchedPack, "manifest.json"),
      JSON.stringify(baseManifest),
      "utf-8",
    );
    initGit(v2Unmatched);
    const unmatchedReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Unmatched },
    });
    assert.equal(unmatchedReport.ok, false);
    assert.ok(
      unmatchedReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );

    // 5. Reject symlink escape
    const v2Escape = mkdtempSync(
      path.join(os.tmpdir(), "verify-tree-ext-v2-escape-"),
    );
    createdDirs.push(v2Escape);
    const escapePack = path.join(v2Escape, "packs/loopx-core-deep");
    mkdirSync(path.join(escapePack, "suites"), { recursive: true });
    writeFileSync(path.join(escapePack, "suites/test_a.py"), "# a\n", "utf-8");
    writeFileSync(
      path.join(escapePack, "manifest.json"),
      JSON.stringify(baseManifest),
      "utf-8",
    );
    const outsideFile = path.join(v2Empty, "outside_secret.py");
    writeFileSync(outsideFile, "# outside\n", "utf-8");
    symlinkSync(outsideFile, path.join(escapePack, "suites/test_escape.py"));
    execFileSync("git", ["init"], { cwd: v2Escape, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "ci@example.com"], {
      cwd: v2Escape,
      stdio: "ignore",
    });
    execFileSync("git", ["config", "user.name", "CI"], {
      cwd: v2Escape,
      stdio: "ignore",
    });
    execFileSync("git", ["add", "packs/loopx-core-deep/manifest.json"], {
      cwd: v2Escape,
      stdio: "ignore",
    });
    execFileSync("git", ["commit", "-m", "escape fixture"], {
      cwd: v2Escape,
      stdio: "ignore",
    });
    const escapeReport = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: v2Escape },
    });
    assert.equal(escapeReport.ok, false);
    assert.ok(
      escapeReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR",
      ),
    );

    // 6. Reject legacy v1 manifests
    const legacyV1Dir = mkdtempSync(
      path.join(os.tmpdir(), "verify-tree-ext-v1-legacy-"),
    );
    createdDirs.push(legacyV1Dir);
    const v1Pack = path.join(legacyV1Dir, "packs/loopx-core-deep");
    mkdirSync(path.join(v1Pack, "suites"), { recursive: true });
    writeFileSync(path.join(v1Pack, "suites/test_a.py"), "# a\n", "utf-8");
    writeFileSync(
      path.join(v1Pack, "manifest.json"),
      JSON.stringify({
        schema_version: "domain_verify_tree_pack_manifest_v1",
        pack_id: "loopx-core-deep",
        tier: "L2_private_deep",
        suites: [{ id: "a", path: "suites/test_a.py" }],
      }),
      "utf-8",
    );
    initGit(legacyV1Dir);
    const v1Report = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      pack: unpinnedPack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: legacyV1Dir },
    });
    assert.equal(v1Report.ok, false);
    assert.equal(v1Report.externalPackBindings[0]?.status, "failed");
    assert.ok(
      v1Report.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MANIFEST_MISMATCH",
      ),
    );
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
    for (const dir of createdDirs) {
      rmSync(dir, { recursive: true, force: true });
    }
  }
});
