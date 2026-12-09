import {existsSync, realpathSync} from "node:fs";
import {registerHooks} from "node:module";
import {isAbsolute, join, relative, resolve} from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";

export const LEGACY_DASHBOARD_CANDIDATES = [
  "deprecated/dashboard",
  "apps/presentation/dashboard",
] as const;

const REPO_RELATIVE_IMPORT_RE = /^(?:\.\.\/)+(loopx|examples)\/(.+)$/;
const registeredRepoRoots = new Set<string>();

function canonicalizePath(targetPath: string): string {
  const resolved = resolve(targetPath);
  return existsSync(resolved) ? realpathSync(resolved) : resolved;
}

function isInsideDirectory(parentDir: string, candidatePath: string): boolean {
  const rel = relative(parentDir, candidatePath);
  return rel !== "" && !rel.startsWith("..") && !isAbsolute(rel);
}

export function legacyDashboardRelpath(repoRoot: string): string {
  for (const candidate of LEGACY_DASHBOARD_CANDIDATES) {
    if (existsSync(join(repoRoot, candidate, "package.json"))) return candidate;
  }
  for (const candidate of LEGACY_DASHBOARD_CANDIDATES) {
    if (existsSync(join(repoRoot, candidate))) return candidate;
  }
  return LEGACY_DASHBOARD_CANDIDATES[LEGACY_DASHBOARD_CANDIDATES.length - 1]!;
}

export function legacyDashboardPath(repoRoot: string, ...parts: string[]): string {
  return join(repoRoot, legacyDashboardRelpath(repoRoot), ...parts);
}

/**
 * Re-anchor depth-dependent `../../../.../(loopx|examples)/...` imports originating
 * from inside the legacy dashboard tree to the enclosing repository root so native
 * Node execution resolves the exact shared module in both `apps/presentation/dashboard`
 * (depth 3) and `deprecated/dashboard` (depth 2).
 */
export function registerLegacyDashboardRepoRootImports(repoRoot: string): void {
  const resolvedRoot = resolve(repoRoot);
  const canonicalRoot = canonicalizePath(resolvedRoot);
  if (registeredRepoRoots.has(canonicalRoot)) return;
  registeredRepoRoots.add(canonicalRoot);

  const dashboardRoots = LEGACY_DASHBOARD_CANDIDATES.flatMap(candidate => {
    const raw = resolve(resolvedRoot, candidate);
    const canonical = resolve(canonicalRoot, candidate);
    return raw === canonical ? [raw] : [raw, canonical];
  });

  registerHooks({
    resolve(specifier, context, nextResolve) {
      const parentURL = context.parentURL;
      if (parentURL?.startsWith("file://")) {
        const match = REPO_RELATIVE_IMPORT_RE.exec(specifier);
        if (match) {
          const parentPath = canonicalizePath(fileURLToPath(parentURL));
          if (dashboardRoots.some(root => isInsideDirectory(root, parentPath))) {
            const target = resolve(resolvedRoot, match[1]!, match[2]!);
            if (existsSync(target)) {
              return nextResolve(pathToFileURL(target).href, context);
            }
          }
        }
      }
      return nextResolve(specifier, context);
    },
  });
}

export async function importLegacyDashboardModule<T = Record<string, unknown>>(
  repoRoot: string,
  ...parts: string[]
): Promise<T> {
  registerLegacyDashboardRepoRootImports(repoRoot);
  return (await import(pathToFileURL(legacyDashboardPath(repoRoot, ...parts)).href)) as T;
}
