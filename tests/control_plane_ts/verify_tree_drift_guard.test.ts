import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import {
  evaluateVerifyTreeDrift,
  LOOPX_VERIFY_TREE_PACK,
  type DomainVerifyTreePack,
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

test("live repository passes VerifyTree TypeScript spine and anti-drift guard", () => {
  const report = evaluateVerifyTreeDrift();
  assert.equal(report.ok, true, JSON.stringify(report.findings, null, 2));
  assert.equal(report.findings.length, 0);
  assert.equal(report.packId, "loopx-self-host");
  assert.ok(report.activeLeafCount >= 9);
});

test("pending PR reservation (#10276) auto-promotes cleanly on merge without false-positive failure", () => {
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    const beforeMerge = evaluateVerifyTreeDrift({ repoRoot: tempRepo });
    assert.equal(beforeMerge.ok, true);
    assert.deepEqual(beforeMerge.autoPromotedReservationPaths, []);

    const pr10276Path = "tests/verify_tree/test_nextgen_steward_contract_tree.py";
    const abs = path.join(tempRepo, pr10276Path);
    mkdirSync(path.dirname(abs), { recursive: true });
    writeFileSync(abs, "# merged PR #10276 suite\n", "utf-8");

    const afterMerge = evaluateVerifyTreeDrift({ repoRoot: tempRepo });
    assert.equal(afterMerge.ok, true, JSON.stringify(afterMerge.findings, null, 2));
    assert.deepEqual(afterMerge.autoPromotedReservationPaths, [pr10276Path]);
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
  const tempRepo = buildSyntheticRepoFromPack(LOOPX_VERIFY_TREE_PACK);
  try {
    const report = evaluateVerifyTreeDrift({
      repoRoot: tempRepo,
      failOnUnmappedOpenPrs: true,
      openPullRequests: [
        {
          number: 10276,
          title: "Wave 2 Steward black-box VerifyTree",
          files: ["tests/verify_tree/test_nextgen_steward_contract_tree.py"],
        },
        {
          number: 10261,
          title: "Sync history-working-set delivery status on main",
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
    assert.equal(byPr.get(10276)?.classification, "mapped_reservation");
    assert.equal(byPr.get(10261)?.classification, "mapped_watch");
    assert.equal(byPr.get(99999)?.classification, "unmapped_drift_risk");
    assert.ok(
      report.findings.some((f) => f.code === "UNMAPPED_OPEN_PR_VERIFY_TREE"),
    );
  } finally {
    rmSync(tempRepo, { recursive: true, force: true });
  }
});
