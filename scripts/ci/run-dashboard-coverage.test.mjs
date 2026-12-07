import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve } from "node:path";
import { test } from "node:test";

import { buildDashboardCoverageSteps } from "./run-dashboard-coverage.mjs";

test("dashboard coverage steps resolve legacy apps/presentation/dashboard layout", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-cov-runner-legacy-"));
  try {
    const dir = resolve(root, "apps/presentation/dashboard");
    await mkdir(dir, { recursive: true });
    await writeFile(resolve(dir, "package.json"), "{}\n");

    const steps = buildDashboardCoverageSteps(root);
    assert.equal(steps.length, 3);
    assert.equal(steps[0].cwd, root);
    assert.ok(steps[0].args.includes("apps/presentation/dashboard/src/features/personal-workspace/agent-family.ts"));
    assert.equal(steps[1].cwd, dir);
    assert.ok(steps[2].args.includes("apps/presentation/dashboard/smoke/dashboard-coverage-runner.mjs"));
    assert.ok(
      steps[2].args.includes(
        "--include=apps/presentation/dashboard/node_modules/.cache/loopx-agent-family/agent-family.js",
      ),
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("dashboard coverage steps prefer deprecated/dashboard once moved", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-cov-runner-deprecated-"));
  try {
    const dir = resolve(root, "deprecated/dashboard");
    await mkdir(dir, { recursive: true });
    await writeFile(resolve(dir, "package.json"), "{}\n");

    const steps = buildDashboardCoverageSteps(root);
    assert.equal(steps.length, 3);
    assert.equal(steps[0].cwd, root);
    assert.ok(steps[0].args.includes("deprecated/dashboard/src/features/personal-workspace/agent-family.ts"));
    assert.equal(steps[1].cwd, dir);
    assert.ok(steps[2].args.includes("deprecated/dashboard/smoke/dashboard-coverage-runner.mjs"));
    assert.ok(
      steps[2].args.includes(
        "--include=deprecated/dashboard/node_modules/.cache/loopx-agent-family/agent-family.js",
      ),
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
