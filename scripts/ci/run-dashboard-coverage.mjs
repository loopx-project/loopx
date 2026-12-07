#!/usr/bin/env node
/**
 * Compile and measure legacy Dashboard unit coverage across both original
 * (`apps/presentation/dashboard`) and relocated (`deprecated/dashboard`) layouts.
 */

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, isAbsolute, relative, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { legacyDashboardRelpath } from "../../examples/legacy-dashboard-paths.mjs";

const REPO_RELATIVE_IMPORT_RE = /^(?:\.\.\/)+(loopx|examples)\/(.+)$/;

function toPosixRelative(fromDir, targetPath) {
  return relative(fromDir, targetPath).split(sep).join("/");
}

export function resolveDashboardCoverageDir(
  repoRoot,
  explicitDir = process.env.LOOPX_DASHBOARD_DIR,
) {
  const resolvedRoot = resolve(repoRoot);
  const trimmed = typeof explicitDir === "string" ? explicitDir.trim() : "";
  if (trimmed) {
    const absDir = resolve(resolvedRoot, trimmed);
    const relDir = toPosixRelative(resolvedRoot, absDir);
    if (!relDir || relDir.startsWith("..") || isAbsolute(relDir)) {
      throw new Error(
        `LOOPX_DASHBOARD_DIR must stay inside the repository root: ${trimmed}`,
      );
    }
    if (!existsSync(resolve(absDir, "package.json"))) {
      throw new Error(
        `LOOPX_DASHBOARD_DIR does not contain package.json: ${relDir}`,
      );
    }
    return { absDir, relDir };
  }
  const relDir = legacyDashboardRelpath(resolvedRoot);
  const absDir = resolve(resolvedRoot, relDir);
  if (!existsSync(resolve(absDir, "package.json"))) {
    throw new Error(
      `Resolved legacy dashboard directory does not contain package.json: ${relDir}`,
    );
  }
  return { absDir, relDir };
}

export function createRepoRootAnchorPlugin(dashboardDir, repoRoot) {
  const resolvedDashboard = resolve(dashboardDir);
  const resolvedRoot = resolve(repoRoot);
  return {
    name: "loopx-coverage-anchor-repo-root-modules",
    enforce: "pre",
    async resolveId(source, importer, options) {
      if (!importer || typeof source !== "string") return null;
      const match = REPO_RELATIVE_IMPORT_RE.exec(source);
      if (!match) return null;
      const cleanImporter = importer.split("?")[0];
      const relToDashboard = relative(resolvedDashboard, resolve(cleanImporter));
      if (relToDashboard.startsWith("..") || isAbsolute(relToDashboard)) {
        return null;
      }
      const target = resolve(resolvedRoot, match[1], match[2]);
      if (!existsSync(target)) return null;
      let relativeTarget = toPosixRelative(dirname(resolve(cleanImporter)), target);
      if (!relativeTarget.startsWith(".")) {
        relativeTarget = `./${relativeTarget}`;
      }
      if (relativeTarget === source) return null;
      return this.resolve(relativeTarget, importer, {
        ...options,
        skipSelf: true,
      });
    },
  };
}

export function buildDashboardCoveragePlan(
  repoRoot,
  explicitDir = process.env.LOOPX_DASHBOARD_DIR,
) {
  const resolvedRoot = resolve(repoRoot);
  const { absDir: dashboardDir, relDir: dashboardRelDir } =
    resolveDashboardCoverageDir(resolvedRoot, explicitDir);
  return {
    repoRoot: resolvedRoot,
    dashboardDir,
    dashboardRelDir,
    agentFamilyEntry: `${dashboardRelDir}/src/features/personal-workspace/agent-family.ts`,
    agentFamilyOutDir: `${dashboardRelDir}/node_modules/.cache/loopx-agent-family`,
    agentFamilyCompiled: `${dashboardRelDir}/node_modules/.cache/loopx-agent-family/agent-family.js`,
    decisionResearchEntry: "smoke/decision-research-surface-coverage.tsx",
    decisionResearchOutDir: "node_modules/.cache/loopx-decision-research-coverage",
    decisionResearchCompiled: `${dashboardRelDir}/node_modules/.cache/loopx-decision-research-coverage/decision-research-surface-coverage.js`,
    coverageRunner: `${dashboardRelDir}/smoke/dashboard-coverage-runner.mjs`,
    reportsDir: "coverage/dashboard",
  };
}

function runNodeTool(scriptPath, args, cwd) {
  if (!existsSync(scriptPath)) {
    throw new Error(`Required coverage tool is missing: ${scriptPath}`);
  }
  const result = spawnSync(process.execPath, [scriptPath, ...args], {
    cwd,
    env: process.env,
    stdio: "inherit",
  });
  if (result.error) throw result.error;
  if ((result.status ?? 1) !== 0) {
    process.exit(result.status ?? 1);
  }
}

export async function runDashboardCoverage({
  repoRoot = fileURLToPath(new URL("../..", import.meta.url)),
  explicitDir = process.env.LOOPX_DASHBOARD_DIR,
} = {}) {
  const plan = buildDashboardCoveragePlan(repoRoot, explicitDir);

  runNodeTool(
    resolve(plan.repoRoot, "node_modules/typescript/bin/tsc"),
    [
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
      plan.agentFamilyOutDir,
      plan.agentFamilyEntry,
    ],
    plan.repoRoot,
  );

  const viteEntry = resolve(
    plan.dashboardDir,
    "node_modules/vite/dist/node/index.js",
  );
  if (!existsSync(viteEntry)) {
    throw new Error(`Dashboard Vite dependency is missing: ${viteEntry}`);
  }
  const vite = await import(pathToFileURL(viteEntry).href);
  await vite.build({
    root: plan.dashboardDir,
    configFile: resolve(plan.dashboardDir, "vite.config.ts"),
    plugins: [createRepoRootAnchorPlugin(plan.dashboardDir, plan.repoRoot)],
    build: {
      ssr: plan.decisionResearchEntry,
      outDir: plan.decisionResearchOutDir,
      emptyOutDir: true,
      sourcemap: true,
    },
  });

  runNodeTool(
    resolve(plan.repoRoot, "node_modules/c8/bin/c8.js"),
    [
      "--exclude-node-modules=false",
      `--include=${plan.agentFamilyCompiled}`,
      `--include=${plan.decisionResearchCompiled}`,
      "--reporter=lcov",
      "--reporter=text",
      `--reports-dir=${plan.reportsDir}`,
      process.execPath,
      plan.coverageRunner,
    ],
    plan.repoRoot,
  );
}

const isMain =
  process.argv[1] !== undefined &&
  resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url));

if (isMain) {
  await runDashboardCoverage();
}
