import { spawnSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { legacyDashboardRelpath } from "../../examples/legacy-dashboard-paths.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = resolve(HERE, "../..");

export function buildDashboardCoverageSteps(repoRoot = REPO_ROOT) {
  const dashboardRel = legacyDashboardRelpath(repoRoot);
  const dashboardDir = resolve(repoRoot, dashboardRel);
  const agentFamilyOut = `${dashboardRel}/node_modules/.cache/loopx-agent-family`;
  const decisionResearchOut = `${dashboardRel}/node_modules/.cache/loopx-decision-research-coverage`;

  return [
    {
      name: "compile-agent-family",
      cwd: repoRoot,
      command: "tsc",
      args: [
        "--ignoreConfig",
        "--target",
        "ES2022",
        "--module",
        "ES2022",
        "--moduleResolution",
        "Bundler",
        "--skipLibCheck",
        "--strict",
        "--sourceMap",
        "--inlineSources",
        "--outDir",
        agentFamilyOut,
        `${dashboardRel}/src/features/personal-workspace/agent-family.ts`,
      ],
    },
    {
      name: "build-decision-research-coverage-ssr",
      cwd: dashboardDir,
      command: "npx",
      args: [
        "vite",
        "build",
        "--ssr",
        "smoke/decision-research-surface-coverage.tsx",
        "--outDir",
        "node_modules/.cache/loopx-decision-research-coverage",
        "--emptyOutDir",
        "--sourcemap",
      ],
    },
    {
      name: "run-c8-dashboard-coverage",
      cwd: repoRoot,
      command: "c8",
      args: [
        "--exclude-node-modules=false",
        `--include=${agentFamilyOut}/agent-family.js`,
        `--include=${decisionResearchOut}/decision-research-surface-coverage.js`,
        "--reporter=lcov",
        "--reporter=text",
        "--reports-dir=coverage/dashboard",
        "node",
        `${dashboardRel}/smoke/dashboard-coverage-runner.mjs`,
      ],
    },
  ];
}

function main() {
  for (const step of buildDashboardCoverageSteps(REPO_ROOT)) {
    const result = spawnSync(step.command, step.args, {
      cwd: step.cwd,
      stdio: "inherit",
      shell: process.platform === "win32",
    });
    if (result.error) {
      throw result.error;
    }
    if (result.status !== 0) {
      process.exit(result.status ?? 1);
    }
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
