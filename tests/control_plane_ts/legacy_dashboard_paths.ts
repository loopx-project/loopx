import {existsSync} from "node:fs";
import {join} from "node:path";

export const LEGACY_DASHBOARD_CANDIDATES = [
  "deprecated/dashboard",
  "apps/presentation/dashboard",
] as const;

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
