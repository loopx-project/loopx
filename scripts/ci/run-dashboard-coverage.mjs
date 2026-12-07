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

const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = resolve(HERE, "../..");
const REPO_RELATIVE_IMPORT_RE = /^(?:\.\.\/)+(loopx|examples)\/(.+)$/;

function toPosixRelative(fromDir, targetPath) {
  return relative(fromDir, targetPath).split(sep).join("/");
}

export function resolveDashboardCoverageDir(
  repoRoot = REPO_ROOT,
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

export function createRepoRootAnchorPlugin(dashboardDir, repoRoot = REPO_ROOT) {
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

export function buildDashboardCoverageSteps(
  repoRoot = REPO_ROOT,
  explicitDir = process.env.LOOPX_DASHBOARD_DIR,
) {
  const resolvedRoot = resolve(repoRoot);
  const { absDir: dashboardDir, relDir: dashboardRel } =
    resolveDashboardCoverageDir(resolvedRoot, explicitDir);
  const agentFamilyOut = `${dashboardRel}/node_modules/.cache/loopx-agent-family`;
  const decisionResearchOut = `${dashboardRel}/node_modules/.cache/loopx-decision-research-coverage`;

  return [
    {
      name: "compile-agent-family",
      cwd: resolvedRoot,
      command: "tsc",
      nodeScript: resolve(resolvedRoot, "node_modules/typescript/bin/tsc"),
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
      viteBuild: {
        dashboardDir,
        repoRoot: resolvedRoot,
        ssr: "smoke/decision-research-surface-coverage.tsx",
        outDir: "node_modules/.cache/loopx-decision-research-coverage",
      },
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
      cwd: resolvedRoot,
      command: "c8",
      nodeScript: resolve(resolvedRoot, "node_modules/c8/bin/c8.js"),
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

export async function runDashboardCoverage({
  repoRoot = REPO_ROOT,
  explicitDir = process.env.LOOPX_DASHBOARD_DIR,
} = {}) {
  for (const step of buildDashboardCoverageSteps(repoRoot, explicitDir)) {
    if (step.viteBuild) {
      const { dashboardDir, repoRoot: resolvedRoot, ssr, outDir } = step.viteBuild;
      const viteEntry = resolve(
        dashboardDir,
        "node_modules/vite/dist/node/index.js",
      );
      if (!existsSync(viteEntry)) {
        throw new Error(`Dashboard Vite dependency is missing: ${viteEntry}`);
      }
      const vite = await import(pathToFileURL(viteEntry).href);
      await vite.build({
        root: dashboardDir,
        configFile: resolve(dashboardDir, "vite.config.ts"),
        plugins: [createRepoRootAnchorPlugin(dashboardDir, resolvedRoot)],
        build: {
          ssr,
          outDir,
          emptyOutDir: true,
          sourcemap: true,
        },
      });
      continue;
    }

    const useNodeScript = step.nodeScript && existsSync(step.nodeScript);
    const executable = useNodeScript ? process.execPath : step.command;
    const args = useNodeScript ? [step.nodeScript, ...step.args] : step.args;
    const result = spawnSync(executable, args, {
      cwd: step.cwd,
      env: process.env,
      stdio: "inherit",
      shell: !useNodeScript && process.platform === "win32",
    });
    if (result.error) {
      throw result.error;
    }
    if ((result.status ?? 1) !== 0) {
      process.exit(result.status ?? 1);
    }
  }
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url))
) {
  await runDashboardCoverage();
}
