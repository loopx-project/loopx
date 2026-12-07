#!/usr/bin/env node
/**
 * Anchor legacy dashboard TypeScript typechecking, Vite builds, and Chat bundle
 * launching strictly to the enclosing LoopX repository root, regardless of
 * whether the dashboard lives at `apps/presentation/dashboard` (depth 3) or
 * `deprecated/dashboard` (depth 2).
 */

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_RELATIVE_IMPORT_RE = /^(?:\.\.\/)+(loopx|examples)\/(.+)$/;

function isLoopxRepoRoot(candidate) {
  return (
    existsSync(path.join(candidate, "pyproject.toml")) &&
    existsSync(path.join(candidate, "loopx", "control_plane"))
  );
}

export function findLoopxRepoRoot(startDir) {
  const explicit = (process.env.LOOPX_REPO_ROOT ?? "").trim();
  if (explicit) {
    const resolved = path.resolve(explicit);
    if (isLoopxRepoRoot(resolved)) return resolved;
  }
  let current = path.resolve(startDir);
  while (true) {
    if (isLoopxRepoRoot(current)) return current;
    const parent = path.dirname(current);
    if (parent === current) {
      throw new Error(
        `Unable to locate LoopX repository root above ${path.resolve(startDir)}`,
      );
    }
    current = parent;
  }
}

export function rewriteRepoAnchoredSpecifier(
  specifier,
  importerFile,
  dashboardDir,
  repoRoot,
) {
  if (typeof specifier !== "string" || typeof importerFile !== "string") {
    return null;
  }
  const match = REPO_RELATIVE_IMPORT_RE.exec(specifier);
  if (!match) return null;

  const resolvedDashboard = path.resolve(dashboardDir);
  const resolvedImporter = path.resolve(importerFile);
  const relToDashboard = path.relative(resolvedDashboard, resolvedImporter);
  if (relToDashboard.startsWith("..") || path.isAbsolute(relToDashboard)) {
    return null;
  }

  const target = path.resolve(repoRoot, match[1], match[2]);
  let relativeTarget = path
    .relative(path.dirname(resolvedImporter), target)
    .split(path.sep)
    .join("/");
  if (!relativeTarget.startsWith(".")) {
    relativeTarget = `./${relativeTarget}`;
  }
  return relativeTarget;
}

export function createRepoRootVitePlugin(dashboardDir) {
  const resolvedDashboard = path.resolve(dashboardDir);
  const repoRoot = findLoopxRepoRoot(resolvedDashboard);
  return {
    name: "loopx-anchor-repo-root-modules",
    enforce: "pre",
    async resolveId(source, importer, options) {
      if (!importer) return null;
      const cleanImporter = importer.split("?")[0];
      const rewritten = rewriteRepoAnchoredSpecifier(
        source,
        cleanImporter,
        resolvedDashboard,
        repoRoot,
      );
      if (!rewritten || rewritten === source) return null;
      return this.resolve(rewritten, importer, {
        ...options,
        skipSelf: true,
      });
    },
  };
}

async function runAnchoredTypecheck(dashboardDir) {
  const tsModule = await import("typescript");
  const ts = tsModule.default ?? tsModule;
  const resolvedDashboard = path.resolve(dashboardDir);
  const repoRoot = findLoopxRepoRoot(resolvedDashboard);
  const tsconfigPath = path.join(resolvedDashboard, "tsconfig.json");

  const readResult = ts.readConfigFile(tsconfigPath, ts.sys.readFile);
  if (readResult.error) {
    process.stderr.write(
      ts.formatDiagnosticsWithColorAndContext([readResult.error], {
        getCurrentDirectory: () => resolvedDashboard,
        getCanonicalFileName: (name) => name,
        getNewLine: () => "\n",
      }),
    );
    return 1;
  }

  const configObject = structuredClone(readResult.config);
  if (Array.isArray(configObject.include)) {
    configObject.include = configObject.include.map((entry) => {
      if (typeof entry !== "string") return entry;
      const match = REPO_RELATIVE_IMPORT_RE.exec(entry);
      if (!match) return entry;
      return path
        .relative(resolvedDashboard, path.resolve(repoRoot, match[1], match[2]))
        .split(path.sep)
        .join("/");
    });
  }

  const parsed = ts.parseJsonConfigFileContent(
    configObject,
    ts.sys,
    resolvedDashboard,
    { noEmit: true },
    tsconfigPath,
  );
  if (parsed.errors.length > 0) {
    process.stderr.write(
      ts.formatDiagnosticsWithColorAndContext(parsed.errors, {
        getCurrentDirectory: () => resolvedDashboard,
        getCanonicalFileName: (name) => name,
        getNewLine: () => "\n",
      }),
    );
    return 1;
  }

  const host = ts.createCompilerHost(parsed.options, true);
  const resolutionCache = ts.createModuleResolutionCache(
    resolvedDashboard,
    host.getCanonicalFileName.bind(host),
    parsed.options,
  );

  host.resolveModuleNameLiterals = (
    moduleLiterals,
    containingFile,
    redirectedReference,
    compilerOptions,
    _containingSourceFile,
    reusedNames,
  ) =>
    moduleLiterals.map((literal) => {
      const rewritten =
        rewriteRepoAnchoredSpecifier(
          literal.text,
          containingFile,
          resolvedDashboard,
          repoRoot,
        ) ?? literal.text;
      return ts.resolveModuleName(
        rewritten,
        containingFile,
        compilerOptions,
        host,
        resolutionCache,
        redirectedReference,
      );
    });

  const program = ts.createProgram({
    rootNames: parsed.fileNames,
    options: parsed.options,
    host,
  });
  const diagnostics = ts.getPreEmitDiagnostics(program);
  if (diagnostics.length > 0) {
    process.stderr.write(
      ts.formatDiagnosticsWithColorAndContext(diagnostics, {
        getCurrentDirectory: () => resolvedDashboard,
        getCanonicalFileName: (name) => name,
        getNewLine: () => "\n",
      }),
    );
    return 1;
  }
  return 0;
}

function runBuildChatLauncher(dashboardDir, extraArgs) {
  const repoRoot = findLoopxRepoRoot(dashboardDir);
  const launcher = path.join(repoRoot, "scripts", "chat_bundle_launcher.mjs");
  const result = spawnSync(process.execPath, [launcher, ...extraArgs], {
    cwd: dashboardDir,
    env: { ...process.env, LOOPX_REPO_ROOT: repoRoot },
    stdio: "inherit",
  });
  return result.status ?? 1;
}

const isMain =
  process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isMain) {
  const dashboardDir = path.dirname(fileURLToPath(import.meta.url));
  const command = process.argv[2];
  if (command === "typecheck") {
    process.exitCode = await runAnchoredTypecheck(dashboardDir);
  } else if (command === "build-chat") {
    process.exitCode = runBuildChatLauncher(dashboardDir, process.argv.slice(3));
  } else {
    process.stderr.write("Usage: node repo-root-anchor.mjs <typecheck|build-chat>\n");
    process.exitCode = 2;
  }
}
