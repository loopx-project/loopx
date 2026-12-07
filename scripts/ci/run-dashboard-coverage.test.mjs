import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve } from "node:path";
import { test } from "node:test";

import {
  buildDashboardCoveragePlan,
  createRepoRootAnchorPlugin,
  resolveDashboardCoverageDir,
} from "./run-dashboard-coverage.mjs";

test("buildDashboardCoveragePlan resolves original and relocated dashboard paths consistently", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-dashboard-cov-plan-"));
  try {
    const legacy = resolve(root, "apps/presentation/dashboard");
    await mkdir(legacy, { recursive: true });
    await writeFile(resolve(legacy, "package.json"), "{}\n", "utf8");

    const originalPlan = buildDashboardCoveragePlan(root, "");
    assert.equal(originalPlan.dashboardRelDir, "apps/presentation/dashboard");
    assert.equal(
      originalPlan.agentFamilyEntry,
      "apps/presentation/dashboard/src/features/personal-workspace/agent-family.ts",
    );
    assert.equal(
      originalPlan.agentFamilyCompiled,
      "apps/presentation/dashboard/node_modules/.cache/loopx-agent-family/agent-family.js",
    );
    assert.equal(
      originalPlan.decisionResearchCompiled,
      "apps/presentation/dashboard/node_modules/.cache/loopx-decision-research-coverage/decision-research-surface-coverage.js",
    );
    assert.equal(
      originalPlan.coverageRunner,
      "apps/presentation/dashboard/smoke/dashboard-coverage-runner.mjs",
    );
    assert.equal(originalPlan.reportsDir, "coverage/dashboard");

    const relocated = resolve(root, "deprecated/dashboard");
    await mkdir(relocated, { recursive: true });
    await writeFile(resolve(relocated, "package.json"), "{}\n", "utf8");

    const relocatedPlan = buildDashboardCoveragePlan(root, "");
    assert.equal(relocatedPlan.dashboardRelDir, "deprecated/dashboard");
    assert.equal(
      relocatedPlan.agentFamilyEntry,
      "deprecated/dashboard/src/features/personal-workspace/agent-family.ts",
    );
    assert.equal(
      relocatedPlan.agentFamilyCompiled,
      "deprecated/dashboard/node_modules/.cache/loopx-agent-family/agent-family.js",
    );
    assert.equal(
      relocatedPlan.decisionResearchCompiled,
      "deprecated/dashboard/node_modules/.cache/loopx-decision-research-coverage/decision-research-surface-coverage.js",
    );
    assert.equal(
      relocatedPlan.coverageRunner,
      "deprecated/dashboard/smoke/dashboard-coverage-runner.mjs",
    );

    const explicitOriginal = buildDashboardCoveragePlan(
      root,
      "apps/presentation/dashboard",
    );
    assert.equal(explicitOriginal.dashboardRelDir, "apps/presentation/dashboard");

    assert.throws(
      () => resolveDashboardCoverageDir(root, "../outside"),
      /must stay inside the repository root/,
    );
    assert.throws(
      () => resolveDashboardCoverageDir(root, "missing/dashboard"),
      /does not contain package\.json/,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("createRepoRootAnchorPlugin re-anchors relocated depth-3 examples/loopx imports", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-dashboard-cov-anchor-"));
  try {
    const dashboardDir = resolve(root, "deprecated/dashboard");
    const importer = resolve(dashboardDir, "src/data/status.ts");
    await mkdir(resolve(dashboardDir, "src/data"), { recursive: true });
    await mkdir(resolve(root, "examples"), { recursive: true });
    await writeFile(resolve(root, "examples/status.example.json"), "{}\n", "utf8");

    const plugin = createRepoRootAnchorPlugin(dashboardDir, root);
    let captured = null;
    const context = {
      async resolve(specifier) {
        captured = specifier;
        return { id: specifier };
      },
    };

    const rewritten = await plugin.resolveId.call(
      context,
      "../../../../../examples/status.example.json",
      importer,
      {},
    );
    assert.deepEqual(rewritten, { id: "../../../../examples/status.example.json" });
    assert.equal(captured, "../../../../examples/status.example.json");

    const untouched = await plugin.resolveId.call(
      context,
      "../views/decision-research-surface",
      importer,
      {},
    );
    assert.equal(untouched, null);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
